from typing import Any

import pytest

from agent_runbook_gen import (
    SchemaError,
    generate_runbook,
    loads_json,
    parse_incidents,
    parse_manifest,
    parse_runbook,
    validate_runbook,
)


@pytest.mark.parametrize(
    "text",
    [
        '{"a":1,"a":2}',
        '{"nested":{"x":0,"x":1}}',
        '["unterminated',
        "NaN",
        "Infinity",
        "-Infinity",
        "1e999",
        b"\xff",
        "[" * 2000 + "]" * 2000,
    ],
)
def test_strict_json(text: str | bytes) -> None:
    with pytest.raises(SchemaError):
        loads_json(text)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("service", ""),
        ("service", []),
        ("service", {}),
        ("service", {"name": "a\nb"}),
        ("failure_modes", []),
        ("failure_modes", ["bad"]),
        ("failure_modes", None),
        ("failure_modes", [{"name": "empty", "symptoms": []}]),
        ("failure_modes", [{"id": "bad id", "symptoms": ["x"]}]),
        ("failure_modes", [{"name": "duplicate", "symptoms": ["x"]}] * 2),
        ("dependencies", "bad"),
        ("guardrails", [1]),
        ("blast_radius", [" "]),
        ("escalation_policy", [{"role": "on-call"}]),
        ("escalation_policy", [{"role": "on-call", "contact": "ops", "after_s": -1}]),
        ("preflight_checks", [{"command": "x", "timeout_s": 0}]),
        ("triage_commands", [{"command": "x", "timeout_s": True}]),
        ("triage_commands", [{"command": "x", "read_only": "false"}]),
        ("triage_commands", [{"command": "x", "risk_level": "fatal"}]),
        ("triage_commands", [{"command": "x", "requires_confirmation": 1}]),
        ("triage_commands", [{"command": "x", "timeot": 5}]),
        ("triage_commands", [{"command": "x\x00y"}]),
        ("triage_commands", [{}]),
        ("verification_gates", [None]),
        ("unexpected", 10),
    ],
)
def test_malformed_manifest(manifest: dict[str, Any], field: str, value: object) -> None:
    manifest[field] = value
    with pytest.raises(SchemaError):
        generate_runbook(manifest)


def test_conflicting_aliases(manifest: dict[str, Any]) -> None:
    manifest["escalation"] = manifest["escalation_policy"]
    with pytest.raises(SchemaError, match="only once"):
        parse_manifest(manifest)
    del manifest["escalation"]
    manifest["slo"] = "different"
    with pytest.raises(SchemaError, match="Duplicate service field"):
        parse_manifest(manifest)


@pytest.mark.parametrize("value", [None, 3, [], {}, {"schema_version": 1}, {4: "data"}])
def test_invalid_runbook_is_a_report(value: object) -> None:
    with pytest.raises(SchemaError):
        parse_runbook(value)
    report = validate_runbook(value)
    assert not report.valid
    assert report.completeness_score == 0
    assert report.errors[0].code == "invalid_schema"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("phase", "unrecognized"),
        ("risk_level", "maximum"),
        ("read_only", 1),
        ("verification_gate_ids", [1]),
        ("rollback_step_id", ""),
        ("timeout_s", 2.5),
        ("requires_confirmation", "true"),
        ("id", "has spaces"),
        ("extra", False),
    ],
)
def test_canonical_step_types(document: dict[str, Any], field: str, value: object) -> None:
    document["steps"][0][field] = value
    with pytest.raises(SchemaError, match=r"steps\[0\]"):
        parse_runbook(document)
    assert not validate_runbook(document).valid


@pytest.mark.parametrize("version", [True, 2, "1"])
def test_unknown_schema_version(document: dict[str, Any], version: object) -> None:
    document["schema_version"] = version
    with pytest.raises(SchemaError, match="schema_version"):
        parse_runbook(document)


@pytest.mark.parametrize(
    "value", [1, {}, [None], [{"symptom": "lost"}], {"incidents": [], "bad": 0}]
)
def test_history_shapes(value: object) -> None:
    with pytest.raises(SchemaError):
        parse_incidents(value)


@pytest.mark.parametrize("mean", [float("nan"), float("inf"), -1, True, "20"])
def test_bad_mean_is_not_a_valid_duration(document: dict[str, Any], mean: object) -> None:
    document["decision_tree"][0]["mttr_s"] = mean
    with pytest.raises(SchemaError, match="mttr_s"):
        parse_runbook(document)
