from typing import Any

import pytest

from agent_runbook_gen import (
    Incident,
    Runbook,
    SchemaError,
    enrich_from_incidents,
    generate_runbook,
    parse_incidents,
    render_agent_plan,
    render_markdown,
    validate_runbook,
)


def _history() -> list[Incident]:
    return [
        Incident("Queue age above 60 seconds", "saturated", ("Review capacity",), 900),
        Incident(
            "  MODEL REQUESTS   timing out ",
            "degraded gateway",
            ("Check traffic", "Review failover"),
            60,
        ),
        Incident("Model requests timing out", "bad route", ("Check traffic",), 90),
        Incident("unrelated", "unrelated cause", ("irrelevant advice",), 9999),
    ]


def test_frequency_beats_duration_and_relinks_tree(book: Runbook, manifest: dict[str, Any]) -> None:
    history = _history()
    ranked = enrich_from_incidents(book, history)
    assert ranked == generate_runbook(manifest, {"incidents": [row.to_dict() for row in history]})
    assert ranked.steps == book.steps
    assert ranked.preflight_checks == book.preflight_checks
    assert ranked.escalation_policy == book.escalation_policy
    assert ranked.decision_tree != book.decision_tree
    first, second = ranked.decision_tree
    assert first.id == "gateway-timeouts"
    assert first.on_miss == second.id
    assert second.on_miss is None
    assert first.incident_count == 2
    assert first.mttr_s == 75
    assert first.warnings and "Recurring" in first.warnings[0]
    assert first.remediation_hints == ("Check traffic", "Review failover")
    assert first.root_causes == ("degraded gateway", "bad route")
    assert second.incident_count == 1
    assert second.mttr_s == 900
    assert second.warnings == ()
    assert book.decision_tree[0].incident_count == 0
    assert validate_runbook(ranked).valid
    assert enrich_from_incidents(ranked, history) == ranked
    assert "irrelevant advice" not in render_markdown(ranked)
    assert "Review failover" in render_markdown(ranked)
    assert "Review failover" not in render_agent_plan(ranked)


def test_mttr_breaks_ties_without_reordering_equal_modes(book: Runbook) -> None:
    first, second = book.decision_tree
    incidents = [Incident(first.symptoms[0], "a", (), 1), Incident(second.symptoms[0], "b", (), 3)]
    assert enrich_from_incidents(book, incidents).decision_tree[0].id == second.id
    incidents.append(Incident(first.symptoms[1], "a", (), 2))
    incidents.append(Incident(second.symptoms[0], "b", (), 0))
    tied = enrich_from_incidents(book, incidents)
    assert tied.decision_tree[0].id == first.id
    assert tied.decision_tree[0].mttr_s == tied.decision_tree[1].mttr_s == 1.5
    assert tied.decision_tree[0].root_causes == ("a",)
    assert enrich_from_incidents(book, []) == book
    assert enrich_from_incidents(tied, []) == book


def test_hints_are_inert_even_if_they_look_like_commands(book: Runbook) -> None:
    note = "rm -rf scratch"
    enriched = enrich_from_incidents(
        book, [Incident(book.decision_tree[0].symptoms[0], "cause", (note,), 0)]
    )
    assert enriched.decision_tree[0].mttr_s == 0
    assert note in render_markdown(enriched)
    assert note not in render_agent_plan(enriched)
    assert enriched.steps == book.steps
    assert validate_runbook(enriched).valid


def test_match_is_exact_and_multiple_aliases_do_not_double_count(manifest: dict[str, Any]) -> None:
    manifest["failure_modes"][0]["symptoms"] = ["Long delay", "long DELAY"]
    incidents = [Incident("long", "irrelevant", (), 1), Incident("Long Delay", "lag", (), 2)]
    node = generate_runbook(manifest, incidents).decision_tree[0]
    assert node.incident_count == 1
    assert node.mttr_s == 2
    assert node.root_causes == ("lag",)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("mttr_s", -1),
        ("mttr_s", True),
        ("mttr_s", 1.5),
        ("root_cause", ""),
        ("resolution_steps", "one"),
        ("symptom", None),
    ],
)
def test_invalid_history_is_rejected(key: str, value: object) -> None:
    row = _history()[0].to_dict()
    row[key] = value
    with pytest.raises(SchemaError, match=key):
        parse_incidents([row])


@pytest.mark.parametrize("target", [None, "absent", "queue-backlog"])
def test_enrichment_cannot_silently_repair_routing(book: Runbook, target: str | None) -> None:
    document = book.to_dict()
    document["decision_tree"][0]["on_miss"] = target
    with pytest.raises(SchemaError, match="decision"):
        enrich_from_incidents(document, _history())


def test_tie_order_uses_existing_links(book: Runbook) -> None:
    document = book.to_dict()
    first, last = document["decision_tree"]
    document["decision_tree"].append({**first, "id": "middle", "on_miss": last["id"]})
    first["on_miss"] = "middle"
    updated = enrich_from_incidents(document, [])
    assert [node.id for node in updated.decision_tree] == [first["id"], "middle", last["id"]]


def test_enrichment_requires_unambiguous_decisions(book: Runbook) -> None:
    document = book.to_dict()
    document["decision_tree"].append(document["decision_tree"][0])
    with pytest.raises(SchemaError, match="unique IDs"):
        enrich_from_incidents(document, [])
