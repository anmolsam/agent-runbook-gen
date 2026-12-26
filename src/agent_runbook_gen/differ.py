"""Compare runbook contracts by stable identity, independently of registry order."""

from __future__ import annotations

from .models import RISK_LEVELS, FieldChange, RiskEscalation, Runbook, RunbookDiff, Step, StepChange
from .schema import SchemaError, parse_runbook


def _index(book: Runbook) -> dict[str, Step]:
    steps = {step.id: step for step in book.steps}
    if len(steps) != len(book.steps):
        raise SchemaError("Cannot compare duplicate step IDs")
    if len({node.id for node in book.decision_tree}) != len(book.decision_tree):
        raise SchemaError("Cannot compare duplicate decision IDs")
    return steps


def _changes(before: dict[str, object], after: dict[str, object]) -> dict[str, FieldChange]:
    return {
        key: FieldChange(before[key], after[key])
        for key in sorted(before)
        if before[key] != after[key]
    }


def _policy_changes(old: Runbook, new: Runbook) -> list[str]:
    breaks = []
    if old.service.name != new.service.name:
        breaks.append("Service identity changed.")
    if set(old.guardrails) - set(new.guardrails):
        breaks.append("An operating guardrail was removed.")
    if old.blast_radius != new.blast_radius:
        breaks.append("The declared blast radius changed.")
    if set(old.escalation_policy) - set(new.escalation_policy):
        breaks.append("An escalation contact or deadline was removed or changed.")
    if set(old.verification_gates) - set(new.verification_gates):
        breaks.append("A verification gate was removed.")
    if old.preflight_checks != new.preflight_checks:
        breaks.append("The preflight procedure changed.")

    new_nodes = {node.id: node for node in new.decision_tree}
    if (
        old.decision_tree
        and new.decision_tree
        and old.decision_tree[0].id != new.decision_tree[0].id
    ):
        breaks.append("The entry decision changed.")
    for previous in old.decision_tree:
        current = new_nodes.get(previous.id)
        if current is None:
            breaks.append(f"Decision {previous.id} was removed.")
        elif (
            set(previous.symptoms) - set(current.symptoms)
            or previous.step_ids != current.step_ids
            or previous.verification_gate_ids != current.verification_gate_ids
            or (previous.on_miss is not None and previous.on_miss != current.on_miss)
        ):
            breaks.append(f"Decision {previous.id} changed routing, actions or required checks.")
    return breaks


def diff_runbooks(old: object, new: object) -> RunbookDiff:
    """Return a deterministic structural diff. Step registry order has no execution meaning."""
    left, right = parse_runbook(old), parse_runbook(new)
    before, after = _index(left), _index(right)
    added = tuple(sorted(after.keys() - before.keys()))
    removed = tuple(sorted(before.keys() - after.keys()))
    breaking = [f"Step {name} was removed." for name in removed]
    changed = []
    escalations = []
    for name in sorted(before.keys() & after.keys()):
        previous, current = before[name], after[name]
        if previous == current:
            continue
        changes = _changes(previous.to_dict(), current.to_dict())
        changed.append(StepChange(name, changes))
        if RISK_LEVELS.index(previous.risk_level) < RISK_LEVELS.index(current.risk_level):
            escalations.append(RiskEscalation(name, previous.risk_level, current.risk_level))
            breaking.append(
                f"Step {name} increased risk from {previous.risk_level} to {current.risk_level}."
            )
        contract = {
            "phase",
            "command",
            "read_only",
            "requires_confirmation",
            "rollback_step_id",
            "verification_gate_ids",
        }
        changed_contract = contract & changes.keys()
        if previous.command is None and "description" in changes:
            changed_contract.add("description")
        if previous.timeout_s is not None and (
            current.timeout_s is None or current.timeout_s < previous.timeout_s
        ):
            changed_contract.add("timeout_s")
        if changed_contract:
            breaking.append(f"Step {name} changed {', '.join(sorted(changed_contract))}.")
    breaking.extend(_policy_changes(left, right))
    old_fields, new_fields = left.to_dict(), right.to_dict()
    del old_fields["steps"], new_fields["steps"]
    return RunbookDiff(
        added,
        removed,
        tuple(changed),
        tuple(escalations),
        tuple(breaking),
        _changes(old_fields, new_fields),
    )
