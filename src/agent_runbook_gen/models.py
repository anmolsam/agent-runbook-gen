"""Immutable, versioned runbook records. Lists in JSON become tuples in memory."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any

SCHEMA_VERSION = 1
RISK_LEVELS = ("low", "medium", "high", "critical")
PHASES = ("preflight", "diagnosis", "mitigation", "rollback", "verification")


def _plain(value: object) -> object:
    if isinstance(value, Record):
        return value.to_dict()
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


@dataclass(frozen=True, slots=True)
class Record:
    """A record with a detached, JSON-compatible representation."""

    def to_dict(self) -> dict[str, Any]:
        return {field.name: _plain(getattr(self, field.name)) for field in fields(self)}


@dataclass(frozen=True, slots=True)
class Service(Record):
    name: str
    tier: str
    slo: str
    dependencies: tuple[str, ...] = ()
    health_endpoints: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Escalation(Record):
    role: str
    contact: str
    after_s: int = 0


@dataclass(frozen=True, slots=True)
class Step(Record):
    id: str
    phase: str
    description: str
    command: str | None
    timeout_s: int | None
    read_only: bool
    expected_output: str
    risk_level: str
    rollback_step_id: str | None = None
    requires_confirmation: bool = False
    verification_gate_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DecisionNode(Record):
    """A positive match selects a procedure. A miss falls through or escalates."""

    id: str
    name: str
    symptoms: tuple[str, ...]
    step_ids: tuple[str, ...]
    verification_gate_ids: tuple[str, ...]
    on_miss: str | None = None
    incident_count: int = 0
    mttr_s: float | None = None
    root_causes: tuple[str, ...] = ()
    remediation_hints: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Runbook(Record):
    service: Service
    guardrails: tuple[str, ...]
    blast_radius: tuple[str, ...]
    preflight_checks: tuple[str, ...]
    decision_tree: tuple[DecisionNode, ...]
    steps: tuple[Step, ...]
    verification_gates: tuple[str, ...]
    escalation_policy: tuple[Escalation, ...]
    schema_version: int = SCHEMA_VERSION

    @classmethod
    def from_dict(cls, data: object) -> Runbook:
        from .schema import parse_runbook

        return parse_runbook(data)

    @property
    def failure_modes(self) -> tuple[DecisionNode, ...]:
        return self.decision_tree


@dataclass(frozen=True, slots=True)
class Incident(Record):
    symptom: str
    root_cause: str
    resolution_steps: tuple[str, ...]
    mttr_s: int


@dataclass(frozen=True, slots=True)
class ValidationIssue(Record):
    code: str
    location: str
    message: str
    severity: str = "error"


@dataclass(frozen=True, slots=True)
class ValidationReport(Record):
    issues: tuple[ValidationIssue, ...]
    completeness_score: int

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "error")

    @property
    def warnings(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "warning")

    @property
    def valid(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {"valid": self.valid, **Record.to_dict(self)}


@dataclass(frozen=True, slots=True)
class FieldChange(Record):
    before: object
    after: object


@dataclass(frozen=True, slots=True)
class StepChange(Record):
    step_id: str
    changes: dict[str, FieldChange]


@dataclass(frozen=True, slots=True)
class RiskEscalation(Record):
    step_id: str
    before: str
    after: str


@dataclass(frozen=True, slots=True)
class RunbookDiff(Record):
    added_steps: tuple[str, ...]
    removed_steps: tuple[str, ...]
    changed_steps: tuple[StepChange, ...]
    risk_escalations: tuple[RiskEscalation, ...]
    breaking_changes: tuple[str, ...]
    changes: dict[str, FieldChange]

    @property
    def has_changes(self) -> bool:
        return bool(self.added_steps or self.removed_steps or self.changed_steps or self.changes)
