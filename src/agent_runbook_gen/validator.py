"""Static runbook analysis. No command is executed or sent to a shell."""

from __future__ import annotations

import re
from collections.abc import Iterator

from .models import Runbook, Step, ValidationIssue, ValidationReport
from .schema import SchemaError, parse_runbook

# Conservative indicators, not a shell parser. Inspect the whole command, including
# nested invocations, pipelines, SQL strings and commands after shell operators.
_DESTRUCTIVE = re.compile(
    r"""(?ix)
    (?:^|[\s;&|/('"`])(?:rm|rmdir|shred|wipefs|mkfs(?:\.\w+)?|shutdown|reboot|poweroff|kill(?:all)?|pkill)\b
    | \b(?:drop\s+(?:database|schema|table|index|view)|truncate|delete\s+from)\b
    | \b(?:flushall|flushdb|destroy)\b
    | \bgit\s+(?:reset\s+--hard|clean\s+-\w*f)\b
    | \b(?:chmod|chown)\s+-\w*r
    | \|\s*(?:sudo\s+)?(?:ba|z|k)?sh\b
    """
)
_MUTATING = re.compile(
    r"""(?ix)
    \b(?:insert\s+into|update\s+\S+\s+set|alter\s+table)\b
    | (?:^|[\s;&|/('"\x60])(?:touch|chmod|chown|mv|cp|tee)\s
    """
)
_ADMIN = re.compile(r"\b(?:kubectl|oc|helm|docker|podman|aws|gcloud|az)\b", re.I)
_DELETE = re.compile(r"\s(?:delete|remove|purge|uninstall|prune|terminate-instances|rb|rm)\b", re.I)
_DEPLOY = re.compile(r"\b(?:kubectl|oc|helm|terraform|systemctl|docker|podman)\b", re.I)
_WRITE = re.compile(
    r"\s(?:apply|create|edit|install|patch|restart|rollback|scale|set|start|stop|undo|upgrade)\b",
    re.I,
)
_HTTP = re.compile(r"\bcurl\b", re.I)
_REQUEST = re.compile(r"(?:-X\s*|--request[=\s]+)(POST|PUT|DELETE|PATCH)\b", re.I)


def _command_flags(command: str) -> tuple[bool, bool]:
    """Return (destructive, mutating). Scan each shell segment a fixed number of times."""
    if _DESTRUCTIVE.search(command):
        return True, True
    mutating = bool(_MUTATING.search(command))
    for match in re.finditer(r"[^;&|]+", command):
        segment = match.group()
        admin = _ADMIN.search(segment)
        if admin and _DELETE.search(segment, admin.end()):
            return True, True
        if (re.search(r"\bdd\b", segment, re.I) and re.search(r"\bof=", segment, re.I)) or (
            re.search(r"\bfind\b", segment, re.I) and re.search(r"\s-delete\b", segment, re.I)
        ):
            return True, True
        deploy = _DEPLOY.search(segment)
        if deploy and _WRITE.search(segment, deploy.end()):
            mutating = True
        http = _HTTP.search(segment)
        if http:
            for method in _REQUEST.finditer(segment, http.end()):
                if method[1].upper() == "DELETE":
                    return True, True
                mutating = True
    return False, mutating


def _cycles(edges: dict[str, str | None]) -> Iterator[tuple[str, ...]]:
    """Walk every component iteratively, including cycles outside the entry path."""
    done: set[str] = set()
    for start in edges:
        current: str | None = start
        path: dict[str, int] = {}
        while current is not None and current in edges and current not in done:
            if current in path:
                yield (*tuple(path)[path[current] :], current)
                break
            path[current] = len(path)
            current = edges[current]
        done.update(path)


class _Checks:
    def __init__(self, book: Runbook) -> None:
        self.book = book
        self.steps: dict[str, Step] = {}
        self.gates = set(book.verification_gates)
        self.used: set[str] = set()
        self.issues: list[ValidationIssue] = []

    def issue(self, code: str, location: str, message: str, *, warning: bool = False) -> None:
        self.issues.append(
            ValidationIssue(code, location, message, "warning" if warning else "error")
        )

    def references(self, ids: tuple[str, ...], path: str, phases: set[str]) -> list[Step]:
        result = []
        seen: set[str] = set()
        for ref in ids:
            if ref in seen:
                self.issue("duplicate_reference", path, f"Repeated step {ref!r}.")
                continue
            seen.add(ref)
            step = self.steps.get(ref)
            if step is None:
                self.issue("unknown_step", path, f"Step {ref!r} does not exist.")
            elif step.phase not in phases:
                self.issue(
                    "wrong_phase",
                    path,
                    f"Step {ref!r} must be in phase {' or '.join(sorted(phases))}.",
                )
            else:
                self.used.add(ref)
                result.append(step)
        return result

    def verify_links(self, ids: tuple[str, ...], path: str) -> None:
        for gate in self.references(ids, path, {"verification"}):
            if gate.id not in self.gates:
                self.issue(
                    "unknown_gate",
                    path,
                    f"Gate {gate.id!r} is not registered in verification_gates.",
                )

    def context(self) -> None:
        book = self.book
        for field in ("tier", "slo"):
            if not getattr(book.service, field).strip():
                self.issue(
                    "missing_metadata",
                    f"service.{field}",
                    f"Specify the service {field}.",
                    warning=True,
                )
        mutating = any(not step.read_only for step in book.steps)
        if not book.guardrails:
            self.issue(
                "missing_guardrails",
                "guardrails",
                "Specify operating constraints.",
                warning=not mutating,
            )
        if not book.blast_radius:
            self.issue(
                "missing_blast_radius",
                "blast_radius",
                "Bound the affected resources.",
                warning=not mutating,
            )
        if not book.escalation_policy:
            self.issue(
                "missing_escalation", "escalation_policy", "Provide at least one role and contact."
            )
        delays = [entry.after_s for entry in book.escalation_policy]
        if delays != sorted(delays):
            self.issue(
                "escalation_order", "escalation_policy", "Order escalation contacts by delay."
            )
        if not book.preflight_checks:
            self.issue("missing_preflight", "preflight_checks", "Specify ordered readiness checks.")
        if not book.verification_gates:
            self.issue("missing_verification", "verification_gates", "Register recovery checks.")
        self.references(book.preflight_checks, "preflight_checks", {"preflight"})
        self.references(book.verification_gates, "verification_gates", {"verification"})

    def decisions(self) -> None:
        nodes = self.book.decision_tree
        if not nodes:
            self.issue(
                "missing_decision_tree", "decision_tree", "Provide at least one symptom branch."
            )
            return
        edges: dict[str, str | None] = {}
        for node in nodes:
            path = f"decision_tree[{node.id}]"
            if node.id in edges:
                self.issue("duplicate_node", path, "Decision IDs must be unique.")
            edges[node.id] = node.on_miss
            if not node.symptoms:
                self.issue("missing_symptoms", path, "Provide at least one symptom.")
            procedure = self.references(
                node.step_ids, f"{path}.step_ids", {"diagnosis", "mitigation"}
            )
            phases = [s.phase for s in procedure]
            if "diagnosis" not in phases:
                self.issue("missing_diagnosis", path, "Include a diagnosis before mitigation.")
            if "mitigation" not in phases:
                self.issue("missing_mitigation", path, "No mitigation is documented.", warning=True)
            elif "diagnosis" in phases[phases.index("mitigation") :]:
                self.issue("procedure_order", path, "Complete diagnosis before mitigation.")
            if not node.verification_gate_ids:
                self.issue("missing_verification", path, "Specify the final recovery check.")
            self.verify_links(node.verification_gate_ids, f"{path}.verification_gate_ids")
        for source, target in edges.items():
            if target is not None and target not in edges:
                self.issue(
                    "unknown_node",
                    f"decision_tree[{source}].on_miss",
                    f"Decision {target!r} does not exist.",
                )
        for cycle in _cycles(edges):
            self.issue("decision_cycle", "decision_tree", "Cycle: " + " -> ".join(cycle))
        reachable: set[str] = set()
        current: str | None = nodes[0].id
        while current is not None and current in edges and current not in reachable:
            reachable.add(current)
            current = edges[current]
        for node_id in edges:
            if node_id not in reachable:
                self.issue(
                    "unreachable_node",
                    f"decision_tree[{node_id}]",
                    "No path from the entry decision.",
                )

    def step(self, step: Step) -> None:
        path = f"steps[{step.id}]"
        if step.timeout_s is None:
            self.issue("missing_timeout", path, "Specify timeout_s.")
        elif step.timeout_s <= 0:
            self.issue("invalid_timeout", path, "timeout_s must be positive.")
        if not step.description.strip():
            self.issue("missing_description", path, "Describe the operation.")
        if not step.expected_output.strip():
            self.issue("missing_expected_output", path, "Define an observable success condition.")
        if step.phase in {"preflight", "diagnosis", "verification"} and not step.read_only:
            self.issue("mutating_check", path, f"{step.phase} must be read-only.")

        rollback = self.steps.get(step.rollback_step_id) if step.rollback_step_id else None
        valid_rollback = (
            rollback is not None
            and rollback.phase == "rollback"
            and not rollback.read_only
            and rollback.id != step.id
        )
        if step.rollback_step_id:
            if not valid_rollback:
                self.issue(
                    "broken_rollback",
                    path,
                    f"{step.rollback_step_id!r} must identify a separate state-restoring rollback step.",
                )
            if step.phase != "mitigation" or step.read_only:
                self.issue(
                    "unexpected_rollback", path, "Only a mutating mitigation can initiate rollback."
                )
            self.used.add(step.rollback_step_id)
        elif not step.read_only and step.phase == "mitigation":
            self.issue("missing_rollback", path, "State changes need a rollback step.")

        command = step.command or ""
        dangerous, mutating = _command_flags(command)
        high_risk = step.risk_level in {"high", "critical"}
        if dangerous and (step.read_only or not step.requires_confirmation or not valid_rollback):
            self.issue(
                "dangerous_command",
                path,
                "Destructive commands require write classification, explicit confirmation and a valid rollback.",
            )
        if step.read_only and mutating:
            self.issue("unsafe_read_only", path, "The command appears to change state.")
        if high_risk and not step.requires_confirmation:
            self.issue(
                "missing_confirmation",
                path,
                "High-risk operations need explicit operator confirmation.",
            )
        if (not step.read_only or high_risk or dangerous) and not step.verification_gate_ids:
            self.issue(
                "missing_verification", path, "Attach a verification gate to this operation."
            )
        if step.phase == "verification" and step.verification_gate_ids:
            self.issue("nested_verification", path, "Verification gates must be terminal checks.")
        self.verify_links(step.verification_gate_ids, f"{path}.verification_gate_ids")

    def run(self) -> ValidationReport:
        if not self.book.steps:
            self.issue("missing_steps", "steps", "No steps are defined.")
        for step in self.book.steps:
            if step.id in self.steps:
                self.issue("duplicate_step", f"steps[{step.id}]", "Step IDs must be unique.")
            self.steps[step.id] = step
        self.context()
        self.decisions()
        for step in self.book.steps:
            self.step(step)
        for cycle in _cycles({s.id: s.rollback_step_id for s in self.book.steps}):
            self.issue("rollback_cycle", "steps", "Rollback cycle: " + " -> ".join(cycle))
        for step_id in self.steps:
            if step_id not in self.used:
                self.issue(
                    "unused_step", f"steps[{step_id}]", "This step has no incoming reference."
                )
        penalties = sum(10 if issue.severity == "error" else 3 for issue in self.issues)
        return ValidationReport(tuple(self.issues), max(0, 100 - penalties))


def analyze_runbook(runbook: object) -> tuple[Runbook, ValidationReport]:
    """Decode once for consumers that also need the validated model."""
    book = parse_runbook(runbook)
    return book, _Checks(book).run()


def validate_runbook(runbook: object) -> ValidationReport:
    """Return actionable diagnostics, including for malformed input objects."""
    try:
        return analyze_runbook(runbook)[1]
    except SchemaError as exc:
        return ValidationReport((ValidationIssue("invalid_schema", "runbook", str(exc)),), 0)
