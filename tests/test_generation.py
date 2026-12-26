from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from agent_runbook_gen import (
    Runbook,
    SchemaError,
    generate_runbook,
    loads_json,
    parse_manifest,
    parse_runbook,
    render_json,
    sample_manifest,
    validate_runbook,
)


def test_sample_compiles_to_a_complete_graph(book: Runbook) -> None:
    assert book.schema_version == 1
    assert book.service.name == "task-worker"
    assert book.service.tier == "1"
    assert book.service.slo.startswith("99.9%")
    assert book.service.dependencies == ("task-queue", "model-gateway")
    assert book.service.health_endpoints == ("https://worker.example.test/ready",)
    assert book.blast_radius == ("region:west", "pool:canary")
    assert len(book.guardrails) == 2
    assert book.preflight_checks == (
        "preflight-scope",
        "preflight-safety",
        "preflight-dependency-1",
        "preflight-dependency-2",
        "preflight-health-1",
    )
    assert book.verification_gates == ("check-recovery",)
    assert book.escalation_policy[0].role == "Service on-call"
    assert book.escalation_policy[1].after_s == 600
    assert len(book.decision_tree) == 2
    first, second = book.decision_tree
    assert first.on_miss == second.id
    assert second.on_miss is None
    assert first.symptoms[0] == "Queue age above 60 seconds"
    assert first.step_ids == ("inspect-pool", "queue-backlog-diagnosis-1", "scale-canary")
    assert second.step_ids[-1] == "route-standby"
    steps = {s.id: s for s in book.steps}
    assert len(steps) == len(book.steps)
    assert all(s.timeout_s and s.timeout_s > 0 for s in book.steps)
    assert all(s.description and s.expected_output for s in book.steps)
    assert all(steps[key].read_only for key in book.preflight_checks)
    assert all(steps[key].phase == "verification" for key in book.verification_gates)
    assert steps["scale-canary"].risk_level == "high"
    assert steps["scale-canary"].timeout_s == 90
    assert not steps["scale-canary"].read_only
    assert steps["scale-canary"].requires_confirmation
    assert steps["scale-canary"].rollback_step_id == "restore-capacity"
    assert steps["route-standby"].rollback_step_id == "restore-primary"
    for node in book.decision_tree:
        assert all(steps[key].phase in {"diagnosis", "mitigation"} for key in node.step_ids)
        assert node.verification_gate_ids == book.verification_gates
    for step in book.steps:
        if not step.read_only:
            assert step.verification_gate_ids == book.verification_gates
    assert validate_runbook(book).valid


def test_stable_round_trip_and_detached_data(manifest: dict[str, Any], book: Runbook) -> None:
    original = deepcopy(manifest)
    assert generate_runbook(parse_manifest(manifest)) == book
    assert manifest == original == sample_manifest()
    assert generate_runbook(dict(reversed(list(manifest.items())))) == book
    assert parse_runbook(loads_json(render_json(book))) == book
    assert Runbook.from_dict(book.to_dict()) == book
    document = book.to_dict()
    document["steps"][0]["description"] = "Changed"
    document["blast_radius"].clear()
    assert book.steps[0].description != "Changed"
    assert book.blast_radius
    assert manifest == original


def test_short_form_defaults_and_manual_checks() -> None:
    book = generate_runbook(
        {
            "service": "demo",
            "tier": "critical",
            "slo": "99.95% availability",
            "health_endpoints": ["https://demo.example.test/health"],
            "failure_modes": [{"name": "Lost quorum!", "symptoms": ["No leader"]}],
            "escalation": [{"role": "on-call", "contact": "#responders"}],
        }
    )
    assert book.service.name == "demo"
    assert book.failure_modes[0].id == "lost-quorum"
    assert book.failure_modes[0].step_ids == ("lost-quorum-diagnosis-1",)
    assert book.verification_gates == ("verify-recovery",)
    assert all(step.read_only and step.command is None for step in book.steps)
    assert "99.95%" in book.steps[-1].expected_output
    assert "demo.example.test" in book.steps[-1].expected_output
    assert validate_runbook(book).valid
    assert validate_runbook(book).warnings


def test_custom_checks_and_branch_specific_gates(manifest: dict[str, Any]) -> None:
    manifest["preflight_checks"] = ["check status", {"description": "Check audit access"}]
    manifest["failure_modes"][0]["verification_gates"] = ["check pending"]
    manifest["escalation_policy"].reverse()
    book = generate_runbook(manifest)
    assert book.escalation_policy[0].after_s == 0
    assert book.preflight_checks[-2:] == ("custom-preflight-1", "custom-preflight-2")
    assert book.steps[5].command == "check status"
    assert book.steps[6].command is None
    assert book.steps[6].description == "Check audit access"
    assert book.verification_gates == ("check-recovery", "queue-backlog-verification-1")
    assert book.decision_tree[0].verification_gate_ids == book.verification_gates
    assert book.decision_tree[1].verification_gate_ids == ("check-recovery",)
    steps = {s.id: s for s in book.steps}
    assert steps["scale-canary"].verification_gate_ids == book.verification_gates
    assert steps["restore-capacity"].verification_gate_ids == book.verification_gates
    assert validate_runbook(book).valid


def test_no_implicit_rollback_when_pairing_is_ambiguous(manifest: dict[str, Any]) -> None:
    manifest["failure_modes"][1]["mitigation_steps"].append("another change")
    book = generate_runbook(manifest)
    steps = {s.id: s for s in book.steps}
    assert steps["route-standby"].rollback_step_id is None
    assert steps["gateway-timeouts-mitigation-2"].rollback_step_id is None
    assert "missing_rollback" in {e.code for e in validate_runbook(book).errors}


def test_explicit_empty_checks_are_never_filled_in(manifest: dict[str, Any]) -> None:
    manifest["verification_gates"] = []
    book = generate_runbook(manifest)
    assert book.verification_gates == ()
    assert all(not step.verification_gate_ids for step in book.steps)
    assert not validate_runbook(book).valid


def test_explicit_step_gate_override_is_preserved(manifest: dict[str, Any]) -> None:
    manifest["failure_modes"][0]["mitigation_steps"][0]["verification_gate_ids"] = []
    book = generate_runbook(manifest)
    step = next(step for step in book.steps if step.id == "scale-canary")
    assert not step.verification_gate_ids
    assert "missing_verification" in {issue.code for issue in validate_runbook(book).errors}


@pytest.mark.parametrize("collision", ["preflight-scope", "inspect-pool", "check-recovery"])
def test_step_name_collisions(manifest: dict[str, Any], collision: str) -> None:
    manifest["failure_modes"][0]["mitigation_steps"][0]["id"] = collision
    with pytest.raises(SchemaError, match="Duplicate step ID"):
        generate_runbook(manifest)


def test_generated_actions_keep_explicit_ids_when_modes_reordered(
    manifest: dict[str, Any], book: Runbook
) -> None:
    manifest["failure_modes"].reverse()
    reordered = generate_runbook(manifest)
    assert reordered.decision_tree[0].id == book.decision_tree[1].id
    assert {step.id: step for step in reordered.steps} == {step.id: step for step in book.steps}


def test_descriptive_metadata_never_becomes_a_command(manifest: dict[str, Any]) -> None:
    manifest["service"]["health_endpoints"] = ["check && change-state"]
    manifest["service"]["dependencies"] = ["queue | unsafe"]
    book = generate_runbook(manifest)
    assert all(step.command is None for step in book.steps if step.phase == "preflight")
    assert all("unsafe" not in (step.command or "") for step in book.steps)


@pytest.mark.parametrize(
    ("slo", "endpoints", "criteria"),
    [("", [], ""), ("99.95%", [], "99.95%"), ("", ["ready"], "ready")],
)
def test_derived_gate_requires_observable_criteria(
    slo: str, endpoints: list[str], criteria: str
) -> None:
    book = generate_runbook(
        {
            "service": "monitor",
            "slo": slo,
            "health_endpoints": endpoints,
            "failure_modes": [{"id": "slow", "symptoms": ["Slow responses"]}],
            "escalation": [{"role": "responder", "contact": "#monitoring"}],
        }
    )
    if criteria:
        assert book.verification_gates == ("verify-recovery",)
        assert criteria in book.steps[-1].expected_output
        assert validate_runbook(book).valid
    else:
        assert not book.verification_gates
        assert "missing_verification" in {issue.code for issue in validate_runbook(book).errors}
