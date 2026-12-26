import json
from dataclasses import replace
from typing import Any

import pytest

from agent_runbook_gen import (
    Runbook,
    SchemaError,
    diff_runbooks,
    render_diff_markdown,
    render_json,
)


def test_noop_and_registry_order(book: Runbook) -> None:
    result = diff_runbooks(book.to_dict(), replace(book, steps=book.steps[::-1]))
    assert not result.has_changes
    assert not result.added_steps
    assert not result.removed_steps
    assert not result.changed_steps
    assert not result.risk_escalations
    assert not result.breaking_changes
    assert not result.changes
    assert "No changes" in render_diff_markdown(result)


def test_machine_and_human_diff_agree(book: Runbook, document: dict[str, Any]) -> None:
    document["steps"].pop(0)
    document["steps"].append({**document["steps"][0], "id": "extra"})
    document["steps"].append({**document["steps"][0], "id": "additional"})
    document["steps"][0]["command"] = "status"
    document["steps"][0]["risk_level"] = "critical"
    document["steps"][0]["read_only"] = False
    result = diff_runbooks(book, document)
    assert result.has_changes
    assert result.added_steps == ("additional", "extra")
    assert result.removed_steps == ("preflight-scope",)
    assert len(result.changed_steps) == 1
    change = result.changed_steps[0]
    assert change.step_id == "preflight-safety"
    assert sorted(change.changes) == ["command", "read_only", "risk_level"]
    assert change.changes["command"].before is None
    assert change.changes["command"].after == "status"
    assert change.changes["read_only"].before is True
    assert change.changes["read_only"].after is False
    assert len(result.risk_escalations) == 1
    assert result.risk_escalations[0].before == "low"
    assert result.risk_escalations[0].after == "critical"
    assert any("was removed" in issue for issue in result.breaking_changes)
    assert any("increased risk" in issue for issue in result.breaking_changes)
    assert any("read_only" in issue for issue in result.breaking_changes)
    summary = render_diff_markdown(result)
    for heading in (
        "Added steps",
        "Removed steps",
        "Changed steps",
        "Risk escalations",
        "Breaking changes",
    ):
        assert f"## {heading}" in summary
    assert "LOW → CRITICAL" in summary
    assert "preflight-scope" in summary
    data = json.loads(render_json(result))
    assert data == result.to_dict()
    assert data["changed_steps"][0]["changes"]["risk_level"] == {
        "before": "low",
        "after": "critical",
    }
    assert render_json(diff_runbooks(book, document)) == render_json(result)


def test_downward_risk_and_expected_output_changes_are_visible(
    book: Runbook, document: dict[str, Any]
) -> None:
    target = next(s for s in document["steps"] if s["id"] == "scale-canary")
    target.update(risk_level="medium", expected_output="More specific check")
    result = diff_runbooks(book, document)
    assert not result.risk_escalations
    assert result.changed_steps[0].step_id == "scale-canary"
    assert "expected_output" in result.changed_steps[0].changes
    assert not result.breaking_changes


def test_structural_policy_and_routing_changes(book: Runbook) -> None:
    right = replace(
        book,
        service=replace(book.service, name="other"),
        decision_tree=book.decision_tree[1:],
        preflight_checks=book.preflight_checks[1:],
        verification_gates=(),
        escalation_policy=(),
        guardrails=(),
        blast_radius=("all",),
    )
    diff = diff_runbooks(book, right)
    assert diff.has_changes
    assert not diff.changed_steps
    assert sorted(diff.changes) == [
        "blast_radius",
        "decision_tree",
        "escalation_policy",
        "guardrails",
        "preflight_checks",
        "service",
        "verification_gates",
    ]
    assert diff.changes["guardrails"].after == []
    assert len(diff.breaking_changes) >= 7
    assert "Service identity changed." in diff.breaking_changes
    assert "Decision queue-backlog was removed." in diff.breaking_changes
    assert "Changed sections" in render_diff_markdown(diff)


def test_link_changes_and_shorter_deadline_break_the_contract(
    book: Runbook, document: dict[str, Any]
) -> None:
    target = next(s for s in document["steps"] if s["id"] == "scale-canary")
    target.update(
        rollback_step_id=None, requires_confirmation=False, timeout_s=30, verification_gate_ids=[]
    )
    document["decision_tree"][0]["step_ids"].reverse()
    result = diff_runbooks(book, document)
    assert len(result.breaking_changes) == 2
    for key in ("rollback_step_id", "requires_confirmation", "timeout_s", "verification_gate_ids"):
        assert key in result.breaking_changes[0]
    assert "routing" in result.breaking_changes[1]


@pytest.mark.parametrize("section", ["steps", "decision_tree"])
def test_ambiguous_ids_cannot_be_compared(
    book: Runbook, document: dict[str, Any], section: str
) -> None:
    document[section].append(document[section][0])
    with pytest.raises(SchemaError, match="duplicate"):
        diff_runbooks(book, document)


def test_review_manual_procedure_and_command_replacements(book: Runbook) -> None:
    left = book.steps[0]
    right = replace(left, description="Verify the approved target.")
    gate = replace(book.steps[-1], command="workerctl check --pool canary")
    result = diff_runbooks(book, replace(book, steps=(right, *book.steps[1:-1], gate)))
    assert len(result.breaking_changes) == 2
    assert any("description" in message for message in result.breaking_changes)
    summary = render_diff_markdown(result)
    assert left.description in summary
    assert right.description in summary
    assert book.steps[-1].command and book.steps[-1].command in summary
    assert gate.command and gate.command in summary
