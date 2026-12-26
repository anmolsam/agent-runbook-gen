"""Stable text and machine projections of a runbook. Rendering never runs a step."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable
from typing import Any

from .models import DecisionNode, Record, RunbookDiff, Step
from .validator import analyze_runbook

_BACKTICK = chr(96)
_SECTIONS = (
    "Service and safety",
    "Pre-flight checks",
    "Decision tree",
    "Diagnosis and mitigation",
    "Rollback",
    "Verification gates",
    "Escalation policy",
)


def render_json(value: object) -> str:
    """Canonical project JSON with sorted keys, UTF-8 text and no insignificant spaces."""
    data = value.to_dict() if isinstance(value, Record) else value
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _text(value: str) -> str:
    escaped = html.escape(value, quote=False)
    return re.sub(r"([\\\[\]*_~|`])", r"\\\1", escaped)


def _code(value: str) -> str:
    runs = re.findall(r"`+", value)
    delimiter = _BACKTICK * (1 + max(map(len, runs), default=0))
    return (
        f"{delimiter} {value} {delimiter}"
        if runs or value.startswith(" ") or value.endswith(" ")
        else f"{delimiter}{value}{delimiter}"
    )


def _links(ids: Iterable[str]) -> str:
    return " → ".join(f"[{_code(key)}](#step-{key})" for key in ids) or "None specified"


def _step_lines(step: Step) -> list[str]:
    access = "read-only" if step.read_only else "mutating"
    timeout = f"{step.timeout_s}s" if step.timeout_s is not None else "missing timeout"
    lines = [
        f'<a id="step-{step.id}"></a>',
        "",
        f"- [ ] **[{step.risk_level.upper()}]** {_code(step.id)} · {step.phase} · {access} · {timeout}",
        f"  - {_text(step.description)}",
    ]
    if step.requires_confirmation:
        lines.append("  - **Stop for explicit operator confirmation before proceeding.**")
    if step.command is not None:
        lines.append(f"  - **Command** {_code(step.command)}")
    else:
        label = "Manual check" if step.read_only else "Manual action"
        lines.append(f"  - **{label}** Record the operator's result.")
    lines.append(f"  - **Expect** {_text(step.expected_output)}")
    if step.verification_gate_ids:
        lines.append(f"  - **Verify** {_links(step.verification_gate_ids)}")
    if step.rollback_step_id:
        lines.append(f"  - **On failed verification** {_links([step.rollback_step_id])}")
    lines.append("")
    return lines


def _decision_lines(node: DecisionNode) -> list[str]:
    miss = f"[{_code(node.on_miss)}](#mode-{node.on_miss})" if node.on_miss else "Escalate"
    lines = [
        f'<a id="mode-{node.id}"></a>',
        "",
        f"### {_text(node.name)} ({_code(node.id)})",
        "",
        "- **Match any symptom** " + " or ".join(_code(s) for s in node.symptoms),
        f"- **If matched** {_links(node.step_ids)}",
        f"- **Before closure** {_links(node.verification_gate_ids)}",
        f"- **Otherwise** {miss}",
    ]
    if node.incident_count:
        mean = f"{node.mttr_s:g}s" if node.mttr_s is not None else "unknown"
        noun = "incident" if node.incident_count == 1 else "incidents"
        lines.append(f"- **History** {node.incident_count} {noun}, mean recovery time {mean}")
    lines.extend(f"- **Warning** {_text(warning)}" for warning in node.warnings)
    lines.extend(f"- **Past cause** {_text(cause)}" for cause in node.root_causes)
    if node.remediation_hints:
        lines.append("- **Past resolutions for review only**")
        lines.extend(f"  - {_code(hint)}" for hint in node.remediation_hints)
    return [*lines, ""]


def render_markdown(runbook: object) -> str:
    book, report = analyze_runbook(runbook)
    service = book.service
    lines = [f"# Runbook for {_text(service.name)}", ""]
    if not report.valid:
        lines.extend(["> **Invalid runbook. Stop and resolve validation errors before use.**", ""])
    lines.extend(["## Table of contents", ""])
    lines.extend(f"- [{heading}](#{heading.lower().replace(' ', '-')})" for heading in _SECTIONS)
    lines.extend(
        [
            "",
            f"## {_SECTIONS[0]}",
            "",
            f"- **Tier** {_text(service.tier) or 'Unspecified'}",
            f"- **SLO** {_text(service.slo) or 'Unspecified'}",
            "- **Dependencies** " + (", ".join(map(_code, service.dependencies)) or "None listed"),
            "- **Health endpoints** "
            + (", ".join(map(_code, service.health_endpoints)) or "None listed"),
            "- **Blast radius** " + (", ".join(map(_code, book.blast_radius)) or "Unspecified"),
            "",
            "### Guardrails",
            "",
        ]
    )
    lines.extend(f"- [ ] {_text(rule)}" for rule in book.guardrails)
    lines.extend(["", f"## {_SECTIONS[1]}", ""])
    steps = {step.id: step for step in book.steps}
    for check in book.preflight_checks:
        if check in steps:
            lines.extend(_step_lines(steps[check]))
        else:
            lines.extend([f"- **Missing step** {_code(check)}", ""])
    lines.extend(
        [
            f"## {_SECTIONS[2]}",
            "",
            "Start at the first decision. Follow one matching procedure in order. Escalate if none match.",
            "",
        ]
    )
    for node in book.decision_tree:
        lines.extend(_decision_lines(node))
    for heading, phases, rule in (
        (
            _SECTIONS[3],
            {"diagnosis", "mitigation"},
            "Use only the steps linked from the selected branch. Stop if diagnosis is inconclusive.",
        ),
        (
            _SECTIONS[4],
            {"rollback"},
            "Use only the linked rollback after a failed change. Verify the result and escalate.",
        ),
        (
            _SECTIONS[5],
            {"verification"},
            "Check after each linked action and before closure. A timeout or unexpected result is a failure.",
        ),
    ):
        lines.extend([f"## {heading}", "", rule, ""])
        for step in book.steps:
            if step.phase in phases:
                lines.extend(_step_lines(step))
    lines.extend(
        [
            f"## {_SECTIONS[6]}",
            "",
            "Escalate on an unmatched symptom, blocked guardrail or failed procedure. Delays start at incident declaration.",
            "",
        ]
    )
    for entry in book.escalation_policy:
        lines.append(f"- **After {entry.after_s}s** {_text(entry.role)} · {_code(entry.contact)}")
    return "\n".join(lines).rstrip() + "\n"


def agent_plan(runbook: object) -> dict[str, Any]:
    """Project a validated runbook into an executable graph, omitting historical text."""
    book, report = analyze_runbook(runbook)
    if not report.valid:
        issue = report.errors[0]
        raise ValueError(
            f"Cannot emit an invalid plan ({issue.code} at {issue.location}). {issue.message}"
        )
    steps = {}
    for step in book.steps:
        item = step.to_dict()
        del item["id"]
        if not step.verification_gate_ids:
            del item["verification_gate_ids"]
        if step.rollback_step_id is None:
            del item["rollback_step_id"]
        steps[step.id] = item
    return {
        "format": "agent-runbook-plan/v1",
        "service": book.service.to_dict(),
        "guardrails": list(book.guardrails),
        "blast_radius": list(book.blast_radius),
        "preflight_checks": list(book.preflight_checks),
        "entry": book.decision_tree[0].id,
        "decision_tree": {
            node.id: {
                "symptoms": list(node.symptoms),
                "step_ids": list(node.step_ids),
                "verification_gate_ids": list(node.verification_gate_ids),
                "on_miss": node.on_miss,
            }
            for node in book.decision_tree
        },
        "steps": steps,
        "verification_gates": list(book.verification_gates),
        "on_no_match": "escalate",
        "on_failure": "stop_and_escalate",
        "on_failed_change": "rollback_then_escalate",
        "escalation_policy": [entry.to_dict() for entry in book.escalation_policy],
    }


def render_agent_plan(runbook: object) -> str:
    return render_json(agent_plan(runbook))


def _diff_value(value: object) -> str:
    return _code(value if isinstance(value, str) and value else render_json(value))


def render_diff_markdown(diff: RunbookDiff) -> str:
    lines = ["# Runbook diff", ""]
    if not diff.has_changes:
        return "# Runbook diff\n\nNo changes.\n"
    changed = []
    for step in diff.changed_steps:
        details = [
            f"  - {_code(field)} · {_diff_value(change.before)} → {_diff_value(change.after)}"
            for field, change in step.changes.items()
        ]
        changed.append("\n".join([_code(step.step_id), *details]))
    sections = (
        ("Added steps", [_code(key) for key in diff.added_steps]),
        ("Removed steps", [_code(key) for key in diff.removed_steps]),
        ("Changed steps", changed),
        (
            "Risk escalations",
            [
                f"{_code(risk.step_id)} · **{risk.before.upper()} → {risk.after.upper()}**"
                for risk in diff.risk_escalations
            ],
        ),
        ("Changed sections", [_code(key) for key in diff.changes]),
        ("Breaking changes", [_text(message) for message in diff.breaking_changes]),
    )
    for title, items in sections:
        lines.extend([f"## {title}", ""])
        lines.extend(f"- {item}" for item in items or ["None"])
        lines.append("")
    return "\n".join(lines)
