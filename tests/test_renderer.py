import json
import re
from dataclasses import replace
from typing import Any

import pytest

from agent_runbook_gen import (
    Runbook,
    agent_plan,
    render_agent_plan,
    render_json,
    render_markdown,
)


def test_markdown_links_checklists_and_risk_labels(book: Runbook) -> None:
    text = render_markdown(book)
    assert text == render_markdown(book.to_dict())
    assert text.startswith("# Runbook for task-worker\n")
    assert text.endswith("\n")
    assert not text.endswith("\n\n")
    assert "## Table of contents" in text
    assert "- [Pre-flight checks](#pre-flight-checks)" in text
    assert text.index("## Pre-flight checks") < text.index("## Decision tree")
    assert text.index("## Decision tree") < text.index("## Diagnosis and mitigation")
    assert text.index("## Rollback") < text.index("## Verification gates")
    assert text.count("- [ ]") == len(book.steps) + len(book.guardrails)
    assert "**[HIGH]**" in text
    assert "**[LOW]**" in text
    assert "90s" in text
    assert "Queue age above 60 seconds" in text
    assert "Stop for explicit operator confirmation" in text
    assert "After 600s" in text
    assert "#incident-command" in text
    assert "Invalid runbook" not in text
    anchors = re.findall(r'<a id="([^"]+)"></a>', text)
    assert len(anchors) == len(set(anchors)) == len(book.steps) + len(book.decision_tree)
    headings = {
        heading.lower().replace(" ", "-") for heading in re.findall(r"^## (.+)$", text, re.M)
    }
    assert set(re.findall(r"\]\(#([^)]+)\)", text)) <= set(anchors) | headings
    for step in book.steps:
        assert f"step-{step.id}" in anchors
        if step.command:
            assert step.command in text


def test_markdown_treats_data_as_text(book: Runbook) -> None:
    tick = chr(96)
    command = f"inspect {tick}queue{tick} {tick}{tick}key{tick}{tick}"
    custom = replace(
        book,
        service=replace(book.service, name="<b>service</b>"),
        guardrails=("No [links](https://example.test) <script>",),
        steps=(*book.steps[:-1], replace(book.steps[-1], command=command)),
    )
    text = render_markdown(custom)
    assert "<b>" not in text
    assert "<script>" not in text
    assert r"\[links\](https://example.test)" in text
    assert "&lt;script&gt;" in text
    assert f"{tick * 3} {command} {tick * 3}" in text


def test_invalid_runbooks_are_identified_but_never_exported_as_plans(
    document: dict[str, Any],
) -> None:
    document["preflight_checks"][0] = "unknown"
    text = render_markdown(document)
    assert "Invalid runbook" in text
    assert "Missing step" in text
    with pytest.raises(ValueError, match="unknown_step"):
        render_agent_plan(document)


def test_canonical_json_is_sorted_lossless_and_utf8(book: Runbook) -> None:
    international = replace(book, service=replace(book.service, name="Café"))
    text = render_json(international)
    assert text == render_json(international.to_dict())
    assert "Café" in text
    assert "\n" not in text
    assert json.loads(text) == international.to_dict()
    assert text == json.dumps(
        international.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    with pytest.raises(ValueError):
        render_json({"invalid": float("nan")})


def test_agent_plan_contains_executable_graph_and_safety_contract(book: Runbook) -> None:
    text = render_agent_plan(book)
    plan = json.loads(text)
    assert plan == agent_plan(book.to_dict())
    assert len(text) < len(render_json(book))
    assert plan["format"] == "agent-runbook-plan/v1"
    assert plan["entry"] == book.decision_tree[0].id
    assert plan["on_no_match"] == "escalate"
    assert plan["on_failure"] == "stop_and_escalate"
    assert plan["on_failed_change"] == "rollback_then_escalate"
    assert plan["guardrails"] == list(book.guardrails)
    assert plan["blast_radius"] == list(book.blast_radius)
    assert plan["preflight_checks"] == list(book.preflight_checks)
    assert plan["escalation_policy"] == [e.to_dict() for e in book.escalation_policy]
    assert set(plan["steps"]) == {step.id for step in book.steps}
    assert set(plan["decision_tree"]) == {node.id for node in book.decision_tree}
    branch = plan["decision_tree"][plan["entry"]]
    assert branch["on_miss"] == "gateway-timeouts"
    assert branch["step_ids"] == list(book.decision_tree[0].step_ids)
    assert "restore-capacity" not in branch["step_ids"]
    action = plan["steps"][branch["step_ids"][-1]]
    assert action["timeout_s"] == 90
    assert action["requires_confirmation"]
    assert not action["read_only"]
    assert action["risk_level"] == "high"
    assert action["rollback_step_id"] == "restore-capacity"
    assert plan["steps"][action["rollback_step_id"]]["phase"] == "rollback"
    assert action["verification_gate_ids"] == ["check-recovery"]
    assert plan["steps"][action["verification_gate_ids"][0]]["read_only"]


def test_programmatic_record_ids_are_checked_before_rendering(book: Runbook) -> None:
    malformed = replace(
        book, steps=(*book.steps[:-1], replace(book.steps[-1], id='bad"><img src="x'))
    )
    with pytest.raises(ValueError, match="id"):
        render_markdown(malformed)


def test_node_anchor_cannot_collide_with_a_section(book: Runbook) -> None:
    first, second = book.decision_tree
    custom = replace(book, decision_tree=(replace(first, id="tree"), second))
    text = render_markdown(custom)
    assert 'id="decision-tree"' not in text
    assert "](#decision-tree)" in text
