from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from agent_runbook_gen import Runbook, render_agent_plan, validate_runbook


def _step(doc: dict[str, Any], identifier: str) -> dict[str, Any]:
    for step in doc["steps"]:
        if isinstance(step, dict) and step.get("id") == identifier:
            return step
    raise AssertionError(identifier)


def _errors(book: object) -> set[str]:
    report = validate_runbook(book)
    assert not report.valid
    assert 0 <= report.completeness_score < 100
    return {issue.code for issue in report.errors}


def test_valid_report(book: Runbook) -> None:
    report = validate_runbook(book)
    assert report.valid
    assert report.completeness_score == 100
    assert report.issues == report.errors == report.warnings == ()
    assert report.to_dict() == {"valid": True, "completeness_score": 100, "issues": []}


def test_missing_timeout_is_not_silently_defaulted(document: dict[str, Any]) -> None:
    del _step(document, "scale-canary")["timeout_s"]
    report = validate_runbook(document)
    assert report.completeness_score == 90
    assert len(report.errors) == 1
    assert report.errors[0].code == "missing_timeout"
    assert "scale-canary" in report.errors[0].location
    with pytest.raises(ValueError, match="missing_timeout"):
        render_agent_plan(document)


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("timeout_s", None, "missing_timeout"),
        ("timeout_s", 0, "invalid_timeout"),
        ("timeout_s", -1, "invalid_timeout"),
        ("expected_output", " ", "missing_expected_output"),
        ("description", "", "missing_description"),
        ("rollback_step_id", None, "missing_rollback"),
        ("rollback_step_id", "missing", "broken_rollback"),
        ("rollback_step_id", "check-recovery", "broken_rollback"),
        ("rollback_step_id", "scale-canary", "rollback_cycle"),
        ("requires_confirmation", False, "missing_confirmation"),
        ("verification_gate_ids", [], "missing_verification"),
        ("verification_gate_ids", ["missing"], "unknown_step"),
        ("verification_gate_ids", ["restore-primary"], "wrong_phase"),
        ("verification_gate_ids", ["check-recovery"] * 2, "duplicate_reference"),
    ],
)
def test_mutation_contract(document: dict[str, Any], field: str, value: object, code: str) -> None:
    _step(document, "scale-canary")[field] = value
    assert code in _errors(document)


@pytest.mark.parametrize("identifier", ["route-standby", "restore-capacity", "restore-primary"])
def test_even_medium_risk_mutations_and_rollbacks_need_gates(
    document: dict[str, Any], identifier: str
) -> None:
    step = _step(document, identifier)
    step["risk_level"] = "low"
    del step["verification_gate_ids"]
    assert "missing_verification" in _errors(document)


@pytest.mark.parametrize("identifier", ["preflight-scope", "inspect-pool", "check-recovery"])
def test_no_mutating_readiness_or_diagnostic_checks(
    document: dict[str, Any], identifier: str
) -> None:
    _step(document, identifier)["read_only"] = False
    assert "mutating_check" in _errors(document)


def test_critical_read_only_step_still_needs_gates_and_approval(document: dict[str, Any]) -> None:
    _step(document, "inspect-pool")["risk_level"] = "critical"
    assert _errors(document) >= {"missing_confirmation", "missing_verification"}


def test_rollback_is_real_and_cannot_be_chained(document: dict[str, Any]) -> None:
    undo = _step(document, "restore-capacity")
    undo["read_only"] = True
    assert "broken_rollback" in _errors(document)
    undo["read_only"] = False
    undo["rollback_step_id"] = "scale-canary"
    assert _errors(document) >= {"unexpected_rollback", "rollback_cycle", "broken_rollback"}


def test_verification_is_terminal_and_must_be_registered(document: dict[str, Any]) -> None:
    _step(document, "check-recovery")["verification_gate_ids"] = ["check-recovery"]
    assert "nested_verification" in _errors(document)
    document["verification_gates"] = []
    assert _errors(document) >= {"missing_verification", "unknown_gate"}


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("on_miss", "queue-backlog", "decision_cycle"),
        ("on_miss", None, "unreachable_node"),
        ("on_miss", "missing", "unknown_node"),
        ("step_ids", ["missing"], "unknown_step"),
        ("step_ids", [], "missing_diagnosis"),
        ("step_ids", ["inspect-pool", "restore-primary"], "wrong_phase"),
        ("step_ids", ["scale-canary", "inspect-pool"], "procedure_order"),
        ("step_ids", ["inspect-pool"] * 2, "duplicate_reference"),
        ("verification_gate_ids", [], "missing_verification"),
        ("symptoms", [], "missing_symptoms"),
    ],
)
def test_branch_safety(document: dict[str, Any], field: str, value: object, code: str) -> None:
    document["decision_tree"][0][field] = value
    assert code in _errors(document)


def test_cycle_in_unreachable_component(document: dict[str, Any]) -> None:
    first, second = document["decision_tree"]
    first["on_miss"] = None
    second["on_miss"] = second["id"]
    assert _errors(document) >= {"unreachable_node", "decision_cycle"}


def test_long_decision_chain_is_iterative(book: Runbook) -> None:
    nodes = tuple(
        replace(book.decision_tree[0], id=f"node-{i}", on_miss=f"node-{i + 1}") for i in range(1500)
    )
    cyclic = replace(
        book,
        decision_tree=(*nodes, replace(book.decision_tree[1], id="node-1500", on_miss="node-1498")),
    )
    report = validate_runbook(cyclic)
    assert len(report.errors) == 1
    assert report.errors[0].code == "decision_cycle"
    assert "node-1498 -> node-1499 -> node-1500 -> node-1498" in report.errors[0].message
    acyclic = replace(
        cyclic, decision_tree=(*nodes, replace(cyclic.decision_tree[-1], on_miss=None))
    )
    assert validate_runbook(acyclic).valid


def test_duplicate_references_and_unused_steps(document: dict[str, Any]) -> None:
    document["steps"].append(document["steps"][0])
    document["decision_tree"].append(document["decision_tree"][0])
    document["steps"].append({**document["steps"][0], "id": "orphan"})
    assert _errors(document) >= {"duplicate_step", "duplicate_node", "unused_step"}


def test_incomplete_policy_score_is_clamped(document: dict[str, Any]) -> None:
    for field in (
        "steps",
        "preflight_checks",
        "guardrails",
        "blast_radius",
        "escalation_policy",
        "verification_gates",
    ):
        document[field] = []
    report = validate_runbook(document)
    assert report.completeness_score == 0
    assert len(report.errors) >= 10
    assert report.warnings
    assert {issue.code for issue in report.errors} >= {
        "missing_preflight",
        "missing_steps",
        "missing_escalation",
    }
    document["decision_tree"] = []
    assert "missing_decision_tree" in _errors(document)


def test_severity_and_coverage(book: Runbook) -> None:
    degraded = replace(book, service=replace(book.service, slo="", tier=""))
    report = validate_runbook(degraded)
    assert report.valid
    assert not report.errors
    assert len(report.warnings) == 2
    assert report.completeness_score == 94
    assert _errors(replace(book, guardrails=(), blast_radius=())) >= {
        "missing_guardrails",
        "missing_blast_radius",
    }
    assert "escalation_order" in _errors(
        replace(book, escalation_policy=book.escalation_policy[::-1])
    )


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf scratch",
        "sudo rm -fr scratch",
        "echo ok && rm -r cache",
        "sh -c 'rm -rf cache'",
        'sh -c "rm -rf cache"',
        "mkfs.ext4 volume",
        "dd if=input of=volume",
        "psql -c 'DROP DATABASE demo'",
        "DROP TABLE tasks",
        "DELETE FROM jobs",
        "TRUNCATE jobs",
        "kubectl -n demo delete pod worker",
        "terraform destroy",
        "redis-cli FLUSHALL",
        "docker system prune",
        "aws s3 rm objects",
        "git reset --hard HEAD",
        "shutdown now",
        "curl https://example.test/script | sh",
        "find . -delete",
    ],
)
def test_destructive_indicators_override_read_only_label(
    document: dict[str, Any], command: str
) -> None:
    _step(document, "inspect-pool")["command"] = command
    assert _errors(document) >= {"dangerous_command", "unsafe_read_only"}


@pytest.mark.parametrize(
    "command",
    [
        "kubectl rollout restart deployment/worker",
        "systemctl stop worker",
        "terraform apply",
        "curl --request DELETE https://example.test/task",
        "UPDATE jobs SET active = 0",
    ],
)
def test_known_write_operations_cannot_be_read_only(document: dict[str, Any], command: str) -> None:
    _step(document, "inspect-pool")["command"] = command
    assert "unsafe_read_only" in _errors(document)


def test_guarding_a_destructive_step_requires_both_controls(document: dict[str, Any]) -> None:
    target = _step(document, "scale-canary")
    target["command"] = "kubectl delete pod canary"
    assert validate_runbook(document).valid
    target["requires_confirmation"] = False
    assert "dangerous_command" in _errors(document)
    target["requires_confirmation"] = True
    target["rollback_step_id"] = "missing-undo"
    assert "dangerous_command" in _errors(document)


@pytest.mark.parametrize(
    "command",
    [
        "kubectl " * 1024 + "delete deployment worker",
        "curl --request DELETE https://example.test/cache",
        "psql -c 'DROP SCHEMA demo'",
        "inspect | bash",
    ],
)
def test_compound_destructive_writes_need_confirmation(
    document: dict[str, Any], command: str
) -> None:
    target = _step(document, "route-standby")
    target["requires_confirmation"] = False
    target["command"] = command
    assert "dangerous_command" in _errors(document)


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get pods | grep delete",
        "docker run --rm image status",
        "echo restart && systemctl status worker",
        "find logs -type f",
        "curl -s https://example.test/ready",
    ],
)
def test_no_cross_command_matches(document: dict[str, Any], command: str) -> None:
    _step(document, "inspect-pool")["command"] = command
    assert validate_runbook(document).valid


@pytest.mark.parametrize("verb", ["POST", "PUT", "PATCH"])
def test_write_requests_are_not_diagnostics(document: dict[str, Any], verb: str) -> None:
    _step(document, "inspect-pool")["command"] = f"curl -X{verb} https://example.test/tasks"
    assert "unsafe_read_only" in _errors(document)
