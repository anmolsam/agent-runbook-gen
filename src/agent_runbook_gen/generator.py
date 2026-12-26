"""Compile a service manifest into an offline decision tree and step registry."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from .models import DecisionNode, Incident, Runbook, Service, Step
from .schema import Manifest, SchemaError, StepSpec, parse_incidents, parse_manifest, parse_runbook

_DEFAULTS = {
    "preflight": (30, "Complete the readiness check", "All prerequisites are satisfied."),
    "diagnosis": (30, "Collect diagnostic evidence", "Evidence is available for symptom review."),
    "mitigation": (
        120,
        "Apply the mitigation",
        "The operation completes within the approved scope.",
    ),
    "rollback": (120, "Restore the previous state", "The previous state is restored."),
    "verification": (60, "Check recovery", "The check succeeds and the symptom has cleared."),
}


def _steps(
    specs: tuple[StepSpec, ...],
    phase: str,
    prefix: str,
    gates: tuple[str, ...] = (),
) -> tuple[Step, ...]:
    timeout, description, expected = _DEFAULTS[phase]
    steps = []
    for i, spec in enumerate(specs, 1):
        read_only = (
            spec.read_only
            if spec.read_only is not None
            else phase not in {"mitigation", "rollback"}
        )
        risk = spec.risk_level or ("low" if read_only else "medium")
        checks = spec.verification_gate_ids
        if checks is None:
            checks = gates if not read_only or risk in {"high", "critical"} else ()
        steps.append(
            Step(
                id=spec.id or f"{prefix}{phase}-{i}",
                phase=phase,
                description=spec.description or description,
                command=spec.command,
                timeout_s=spec.timeout_s or timeout,
                read_only=read_only,
                expected_output=spec.expected_output or expected,
                risk_level=risk,
                requires_confirmation=spec.requires_confirmation,
                rollback_step_id=spec.rollback_step_id,
                verification_gate_ids=checks,
            )
        )
    return tuple(steps)


def _manual(step_id: str, phase: str, description: str, expected: str) -> Step:
    return Step(
        id=step_id,
        phase=phase,
        description=description,
        command=None,
        timeout_s=_DEFAULTS[phase][0],
        read_only=True,
        expected_output=expected,
        risk_level="low",
    )


def _preflight(manifest: Manifest) -> tuple[Step, ...]:
    service = manifest.service
    checks = [
        _manual(
            "preflight-scope",
            "preflight",
            f"Confirm the incident, target environment and scope for {service.name}.",
            "An incident owner has confirmed the affected targets and blast radius.",
        ),
        _manual(
            "preflight-safety",
            "preflight",
            "Review guardrails, active changes, access and recovery options.",
            "No conflicting change is active and required approvals can be obtained.",
        ),
    ]
    for i, dependency in enumerate(service.dependencies, 1):
        checks.append(
            _manual(
                f"preflight-dependency-{i}",
                "preflight",
                f"Check upstream status for {dependency}.",
                "Dependency impact is known and its owner has been identified.",
            )
        )
    for i, endpoint in enumerate(service.health_endpoints, 1):
        checks.append(
            _manual(
                f"preflight-health-{i}",
                "preflight",
                f"Record the baseline response from {endpoint}.",
                "The response and observed latency are recorded for comparison.",
            )
        )
    return (*checks, *_steps(manifest.preflight_checks, "preflight", "custom-"))


def _recovery(service: Service) -> tuple[Step, ...]:
    if not service.slo.strip() and not service.health_endpoints:
        return ()
    criteria = ["The triggering symptom has cleared"]
    if service.slo.strip():
        criteria.append(f"the service meets its SLO ({service.slo})")
    if service.health_endpoints:
        criteria.append(f"health checks pass ({', '.join(service.health_endpoints)})")
    return (
        _manual(
            "verify-recovery",
            "verification",
            f"Confirm recovery of {service.name}.",
            " and ".join(criteria) + ".",
        ),
    )


def _link(nodes: list[DecisionNode]) -> tuple[DecisionNode, ...]:
    return tuple(
        replace(node, on_miss=nodes[i + 1].id if i + 1 < len(nodes) else None)
        for i, node in enumerate(nodes)
    )


def generate_runbook(manifest: object, incidents: object | None = None) -> Runbook:
    """Synthesize a reproducible runbook without probing services or running commands."""
    spec = manifest if isinstance(manifest, Manifest) else parse_manifest(manifest)
    preflight = _preflight(spec)
    gates = (
        _recovery(spec.service)
        if spec.verification_gates is None
        else _steps(spec.verification_gates, "verification", "service-")
    )
    global_ids = tuple(step.id for step in gates)
    triage = _steps(spec.triage_commands, "diagnosis", "service-", global_ids)
    steps = [*preflight, *triage]
    checks = list(gates)
    nodes = []
    for mode in spec.failure_modes:
        prefix = f"{mode.id}-"
        local = _steps(mode.verification_gates, "verification", prefix)
        checks.extend(local)
        gate_ids = (*global_ids, *(s.id for s in local))
        diagnosis = _steps(mode.triage_commands, "diagnosis", prefix, gate_ids)
        if not triage and not diagnosis:
            diagnosis = (
                _manual(
                    f"{prefix}diagnosis-1",
                    "diagnosis",
                    f"Correlate logs and metrics with {mode.name}.",
                    "Evidence confirms the failure mode before any change.",
                ),
            )
        actions = _steps(mode.mitigation_steps, "mitigation", prefix, gate_ids)
        rollbacks = _steps(mode.rollback_steps, "rollback", prefix, gate_ids)
        if len(rollbacks) == 1 and sum(not step.read_only for step in actions) == 1:
            actions = tuple(
                replace(step, rollback_step_id=rollbacks[0].id)
                if not step.read_only and step.rollback_step_id is None
                else step
                for step in actions
            )
        steps.extend((*diagnosis, *actions, *rollbacks))
        nodes.append(
            DecisionNode(
                id=mode.id,
                name=mode.name,
                symptoms=mode.symptoms,
                step_ids=tuple(s.id for s in (*triage, *diagnosis, *actions)),
                verification_gate_ids=gate_ids,
            )
        )
    steps.extend(checks)
    seen: set[str] = set()
    for step in steps:
        if step.id in seen:
            raise SchemaError(f"Duplicate step ID {step.id!r}. Assign distinct explicit IDs.")
        seen.add(step.id)
    runbook = Runbook(
        service=spec.service,
        guardrails=spec.guardrails,
        blast_radius=spec.blast_radius,
        preflight_checks=tuple(step.id for step in preflight),
        decision_tree=_link(nodes),
        steps=tuple(steps),
        verification_gates=tuple(step.id for step in checks),
        escalation_policy=tuple(sorted(spec.escalation_policy, key=lambda e: e.after_s)),
    )
    return runbook if incidents is None else enrich_from_incidents(runbook, incidents)


def _normalized(text: str) -> str:
    return " ".join(text.casefold().split())


def _decision_order(book: Runbook) -> list[DecisionNode]:
    remaining = {node.id: node for node in book.decision_tree}
    if not remaining or len(remaining) != len(book.decision_tree):
        raise SchemaError("Enrichment requires a non-empty decision tree with unique IDs")
    current: str | None = book.decision_tree[0].id
    ordered = []
    while current is not None:
        node = remaining.pop(current, None)
        if node is None:
            raise SchemaError(f"Missing or cyclic decision link to {current!r}")
        ordered.append(node)
        current = node.on_miss
    if remaining:
        raise SchemaError("Cannot reorder unreachable decision nodes")
    return ordered


def enrich_from_incidents(runbook: object, incidents: object) -> Runbook:
    """Replace history from a snapshot. Evidence never creates executable steps."""
    book = parse_runbook(runbook)
    history: dict[str, list[Incident]] = defaultdict(list)
    for incident in parse_incidents(incidents):
        history[_normalized(incident.symptom)].append(incident)
    ranked = []
    for node in _decision_order(book):
        symptoms = dict.fromkeys(_normalized(symptom) for symptom in node.symptoms)
        matches = [record for key in symptoms for record in history.get(key, [])]
        count = len(matches)
        mean = sum(record.mttr_s for record in matches) / count if count else None
        warnings = (
            (f"Recurring pattern across {count} incidents. Review the previous resolutions.",)
            if count > 1
            else ()
        )
        ranked.append(
            replace(
                node,
                incident_count=count,
                mttr_s=mean,
                root_causes=tuple(dict.fromkeys(record.root_cause for record in matches)),
                remediation_hints=tuple(
                    dict.fromkeys(hint for record in matches for hint in record.resolution_steps)
                ),
                warnings=warnings,
            )
        )
    ranked.sort(key=lambda node: (-node.incident_count, -(node.mttr_s or 0)))
    return replace(book, decision_tree=_link(ranked))
