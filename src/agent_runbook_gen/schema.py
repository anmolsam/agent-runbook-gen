"""Strict JSON decoding and the two input boundaries: manifests and runbooks."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields
from typing import NoReturn, TypeVar

from .models import (
    PHASES,
    RISK_LEVELS,
    SCHEMA_VERSION,
    DecisionNode,
    Escalation,
    Incident,
    Runbook,
    Service,
    Step,
)

T = TypeVar("T")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_SERVICE_FIELDS = {"tier", "slo", "dependencies", "health_endpoints"}


class SchemaError(ValueError):
    """The input is not well-formed JSON or violates the document schema."""


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise SchemaError(f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def _invalid_number(token: str) -> NoReturn:
    raise SchemaError(f"Invalid JSON number {token!r}")


def _finite(token: str) -> float:
    number = float(token)
    if not math.isfinite(number):
        _invalid_number(token)
    return number


def _check_depth(value: object, depth: int = 0) -> None:
    if not isinstance(value, (list, dict)):
        return
    if depth >= 64:
        raise SchemaError("JSON nesting exceeds 64 levels")
    for item in value.values() if isinstance(value, dict) else value:
        _check_depth(item, depth + 1)


def loads_json(text: str | bytes) -> object:
    """Decode one UTF-8 JSON document without duplicate keys or non-finite numbers."""
    try:
        if isinstance(text, bytes):
            text = text.decode("utf-8")
        value: object = json.loads(
            text,
            object_pairs_hook=_unique_keys,
            parse_constant=_invalid_number,
            parse_float=_finite,
        )
        _check_depth(value)
        return value
    except SchemaError:
        raise
    except (ValueError, RecursionError) as exc:
        raise SchemaError(f"Invalid JSON ({exc})") from exc


def _object(
    value: object, path: str, allowed: Iterable[str], required: Iterable[str] = ()
) -> dict[str, object]:
    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        raise SchemaError(f"{path} must be an object with string keys")
    unknown = value.keys() - set(allowed)
    if unknown:
        raise SchemaError(f"{path} has unknown field {min(unknown)!r}")
    missing = set(required) - value.keys()
    if missing:
        raise SchemaError(f"{path}.{min(missing)} is required")
    return value


def _text(value: object, path: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or _CONTROL.search(value) or (not empty and not value.strip()):
        raise SchemaError(
            f"{path} must be a {'single-line' if empty else 'non-empty single-line'} string"
        )
    return value


def _identifier(value: object, path: str) -> str:
    name = _text(value, path)
    if not _ID.fullmatch(name):
        raise SchemaError(f"{path} must match {_ID.pattern}")
    return name


def _optional_id(value: object, path: str) -> str | None:
    return None if value is None else _identifier(value, path)


def _choice(value: object, path: str, choices: tuple[str, ...]) -> str:
    choice = _text(value, path)
    if choice not in choices:
        raise SchemaError(f"{path} must be one of {', '.join(choices)}")
    return choice


def _integer(value: object, path: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or abs(value) > 2**53 - 1:
        raise SchemaError(f"{path} must be a JSON safe integer")
    return value


def _nonnegative(value: object, path: str) -> int:
    n = _integer(value, path)
    if n < 0:
        raise SchemaError(f"{path} cannot be negative")
    return n


def _boolean(value: object, path: str) -> bool:
    if not isinstance(value, bool):
        raise SchemaError(f"{path} must be a boolean")
    return value


def _array(
    value: object, path: str, parse: Callable[[object, str], T], *, required: bool = False
) -> tuple[T, ...]:
    if not isinstance(value, (list, tuple)) or (required and not value):
        raise SchemaError(f"{path} must be a {'non-empty ' if required else ''}list")
    return tuple(parse(item, f"{path}[{i}]") for i, item in enumerate(value))


def _service(value: object, path: str) -> Service:
    data = _object(value, path, {"name", *_SERVICE_FIELDS}, {"name"})
    return Service(
        name=_text(data["name"], f"{path}.name"),
        tier=_text(data.get("tier", ""), f"{path}.tier", empty=True),
        slo=_text(data.get("slo", ""), f"{path}.slo", empty=True),
        dependencies=_array(data.get("dependencies", []), f"{path}.dependencies", _text),
        health_endpoints=_array(
            data.get("health_endpoints", []), f"{path}.health_endpoints", _text
        ),
    )


def _escalation(value: object, path: str) -> Escalation:
    data = _object(value, path, {"role", "contact", "after_s"}, {"role", "contact"})
    return Escalation(
        role=_text(data["role"], f"{path}.role"),
        contact=_text(data["contact"], f"{path}.contact"),
        after_s=_nonnegative(data.get("after_s", 0), f"{path}.after_s"),
    )


@dataclass(frozen=True, slots=True)
class StepSpec:
    id: str | None
    description: str | None
    command: str | None
    timeout_s: int | None
    read_only: bool | None
    expected_output: str | None
    risk_level: str | None
    requires_confirmation: bool
    rollback_step_id: str | None
    verification_gate_ids: tuple[str, ...] | None


@dataclass(frozen=True, slots=True)
class FailureMode:
    id: str
    name: str
    symptoms: tuple[str, ...]
    triage_commands: tuple[StepSpec, ...]
    mitigation_steps: tuple[StepSpec, ...]
    rollback_steps: tuple[StepSpec, ...]
    verification_gates: tuple[StepSpec, ...]


@dataclass(frozen=True, slots=True)
class Manifest:
    service: Service
    failure_modes: tuple[FailureMode, ...]
    guardrails: tuple[str, ...]
    blast_radius: tuple[str, ...]
    escalation_policy: tuple[Escalation, ...]
    preflight_checks: tuple[StepSpec, ...]
    triage_commands: tuple[StepSpec, ...]
    verification_gates: tuple[StepSpec, ...] | None


def _spec(value: object, path: str) -> StepSpec:
    if isinstance(value, str):
        value = {"command": value}
    data = _object(value, path, (f.name for f in fields(StepSpec)))
    if "description" not in data and "command" not in data:
        raise SchemaError(f"{path} needs a description or command")
    timeout = _integer(data["timeout_s"], f"{path}.timeout_s") if "timeout_s" in data else None
    if timeout is not None and timeout <= 0:
        raise SchemaError(f"{path}.timeout_s must be positive")
    return StepSpec(
        id=_identifier(data["id"], f"{path}.id") if "id" in data else None,
        description=_text(data["description"], f"{path}.description")
        if "description" in data
        else None,
        command=_text(data["command"], f"{path}.command") if "command" in data else None,
        timeout_s=timeout,
        read_only=_boolean(data["read_only"], f"{path}.read_only") if "read_only" in data else None,
        expected_output=_text(data["expected_output"], f"{path}.expected_output")
        if "expected_output" in data
        else None,
        risk_level=_choice(data["risk_level"], f"{path}.risk_level", RISK_LEVELS)
        if "risk_level" in data
        else None,
        requires_confirmation=_boolean(
            data.get("requires_confirmation", False), f"{path}.requires_confirmation"
        ),
        rollback_step_id=_optional_id(data.get("rollback_step_id"), f"{path}.rollback_step_id"),
        verification_gate_ids=_array(
            data["verification_gate_ids"], f"{path}.verification_gate_ids", _identifier
        )
        if "verification_gate_ids" in data
        else None,
    )


def _mode(value: object, path: str) -> FailureMode:
    data = _object(value, path, (f.name for f in fields(FailureMode)), {"symptoms"})
    name = _text(data.get("name", data.get("id")), f"{path}.name")
    slug = re.sub("[^a-z0-9]+", "-", name.lower()).strip("-")
    return FailureMode(
        id=_identifier(data.get("id", slug), f"{path}.id"),
        name=name,
        symptoms=_array(data["symptoms"], f"{path}.symptoms", _text, required=True),
        triage_commands=_array(data.get("triage_commands", []), f"{path}.triage_commands", _spec),
        mitigation_steps=_array(
            data.get("mitigation_steps", []), f"{path}.mitigation_steps", _spec
        ),
        rollback_steps=_array(data.get("rollback_steps", []), f"{path}.rollback_steps", _spec),
        verification_gates=_array(
            data.get("verification_gates", []), f"{path}.verification_gates", _spec
        ),
    )


def parse_manifest(value: object) -> Manifest:
    """Accept a service object or a short service name with sibling metadata."""
    allowed = {f.name for f in fields(Manifest)} | _SERVICE_FIELDS | {"escalation"}
    data = _object(value, "manifest", allowed, {"service", "failure_modes"})
    service = data["service"]
    if isinstance(service, str):
        service = {"name": service}
    service_fields = _object(service, "service", {"name", *_SERVICE_FIELDS})
    extra = {key: data[key] for key in _SERVICE_FIELDS if key in data}
    duplicates = service_fields.keys() & extra.keys()
    if duplicates:
        raise SchemaError(f"Duplicate service field {min(duplicates)!r}")
    if "escalation" in data and "escalation_policy" in data:
        raise SchemaError("Specify escalation_policy only once")
    modes = _array(data["failure_modes"], "failure_modes", _mode, required=True)
    if len({m.id for m in modes}) != len(modes):
        raise SchemaError("Duplicate failure mode ID. Assign distinct explicit IDs.")
    return Manifest(
        service=_service({**service_fields, **extra}, "service"),
        failure_modes=modes,
        guardrails=_array(data.get("guardrails", []), "guardrails", _text),
        blast_radius=_array(data.get("blast_radius", []), "blast_radius", _text),
        escalation_policy=_array(
            data.get("escalation_policy", data.get("escalation", [])),
            "escalation_policy",
            _escalation,
        ),
        preflight_checks=_array(data.get("preflight_checks", []), "preflight_checks", _spec),
        triage_commands=_array(data.get("triage_commands", []), "triage_commands", _spec),
        verification_gates=_array(data["verification_gates"], "verification_gates", _spec)
        if "verification_gates" in data
        else None,
    )


def _incident(value: object, path: str) -> Incident:
    if isinstance(value, Incident):
        value = value.to_dict()
    keys = {"symptom", "root_cause", "resolution_steps", "mttr_s"}
    data = _object(value, path, keys, keys)
    return Incident(
        symptom=_text(data["symptom"], f"{path}.symptom"),
        root_cause=_text(data["root_cause"], f"{path}.root_cause"),
        resolution_steps=_array(data["resolution_steps"], f"{path}.resolution_steps", _text),
        mttr_s=_nonnegative(data["mttr_s"], f"{path}.mttr_s"),
    )


def parse_incidents(value: object) -> tuple[Incident, ...]:
    if isinstance(value, dict):
        value = _object(value, "history", {"incidents"}, {"incidents"})["incidents"]
    return _array(value, "incidents", _incident)


def _step(value: object, path: str) -> Step:
    data = _object(
        value, path, (f.name for f in fields(Step)), {"id", "phase", "read_only", "risk_level"}
    )
    timeout = data.get("timeout_s")
    command = data.get("command")
    return Step(
        id=_identifier(data["id"], f"{path}.id"),
        phase=_choice(data["phase"], f"{path}.phase", PHASES),
        description=_text(data.get("description", ""), f"{path}.description", empty=True),
        command=_text(command, f"{path}.command") if command is not None else None,
        timeout_s=_integer(timeout, f"{path}.timeout_s") if timeout is not None else None,
        read_only=_boolean(data["read_only"], f"{path}.read_only"),
        expected_output=_text(
            data.get("expected_output", ""), f"{path}.expected_output", empty=True
        ),
        risk_level=_choice(data["risk_level"], f"{path}.risk_level", RISK_LEVELS),
        requires_confirmation=_boolean(
            data.get("requires_confirmation", False), f"{path}.requires_confirmation"
        ),
        rollback_step_id=_optional_id(data.get("rollback_step_id"), f"{path}.rollback_step_id"),
        verification_gate_ids=_array(
            data.get("verification_gate_ids", []), f"{path}.verification_gate_ids", _identifier
        ),
    )


def _node(value: object, path: str) -> DecisionNode:
    data = _object(
        value, path, (f.name for f in fields(DecisionNode)), {"id", "name", "symptoms", "step_ids"}
    )
    mean = data.get("mttr_s")
    if mean is not None and (
        isinstance(mean, bool) or not isinstance(mean, (float, int)) or not 0 <= mean <= 2**53 - 1
    ):
        raise SchemaError(f"{path}.mttr_s must be a finite non-negative number")
    return DecisionNode(
        id=_identifier(data["id"], f"{path}.id"),
        name=_text(data["name"], f"{path}.name"),
        symptoms=_array(data["symptoms"], f"{path}.symptoms", _text),
        step_ids=_array(data["step_ids"], f"{path}.step_ids", _identifier),
        on_miss=_optional_id(data.get("on_miss"), f"{path}.on_miss"),
        verification_gate_ids=_array(
            data.get("verification_gate_ids", []), f"{path}.verification_gate_ids", _identifier
        ),
        incident_count=_nonnegative(data.get("incident_count", 0), f"{path}.incident_count"),
        mttr_s=float(mean) if mean is not None else None,
        root_causes=_array(data.get("root_causes", []), f"{path}.root_causes", _text),
        remediation_hints=_array(
            data.get("remediation_hints", []), f"{path}.remediation_hints", _text
        ),
        warnings=_array(data.get("warnings", []), f"{path}.warnings", _text),
    )


def parse_runbook(value: object) -> Runbook:
    """Decode a canonical runbook, retaining semantic defects for validation."""
    if isinstance(value, Runbook):
        value = value.to_dict()
    data = _object(
        value,
        "runbook",
        (f.name for f in fields(Runbook)),
        {"schema_version", "service", "steps", "decision_tree"},
    )
    version = _integer(data["schema_version"], "schema_version")
    if version != SCHEMA_VERSION:
        raise SchemaError(f"Unsupported runbook schema_version {version}")
    return Runbook(
        schema_version=version,
        service=_service(data["service"], "service"),
        guardrails=_array(data.get("guardrails", []), "guardrails", _text),
        blast_radius=_array(data.get("blast_radius", []), "blast_radius", _text),
        preflight_checks=_array(data.get("preflight_checks", []), "preflight_checks", _identifier),
        decision_tree=_array(data["decision_tree"], "decision_tree", _node),
        steps=_array(data["steps"], "steps", _step),
        verification_gates=_array(
            data.get("verification_gates", []), "verification_gates", _identifier
        ),
        escalation_policy=_array(
            data.get("escalation_policy", []), "escalation_policy", _escalation
        ),
    )


def sample_manifest() -> dict[str, object]:
    """Return a fresh, self-contained example with illustrative commands."""
    return {
        "service": {
            "name": "task-worker",
            "tier": "1",
            "slo": "99.9% of tasks finish within 60 seconds over 30 days",
            "dependencies": ["task-queue", "model-gateway"],
            "health_endpoints": ["https://worker.example.test/ready"],
        },
        "guardrails": [
            "Change one canary pool at a time.",
            "Stop and escalate if duplicate jobs appear.",
        ],
        "blast_radius": ["region:west", "pool:canary"],
        "escalation_policy": [
            {"role": "Service on-call", "contact": "#worker-ops", "after_s": 0},
            {"role": "Incident commander", "contact": "#incident-command", "after_s": 600},
        ],
        "triage_commands": [
            {
                "id": "inspect-pool",
                "command": "workerctl status --pool canary",
                "expected_output": "Pool state, queue age and error counts are available.",
            },
        ],
        "failure_modes": [
            {
                "id": "queue-backlog",
                "name": "Queue backlog",
                "symptoms": ["Queue age above 60 seconds", "Pending tasks increasing"],
                "triage_commands": [
                    {
                        "command": "workerctl capacity --pool canary",
                        "expected_output": "Two workers are saturated and upstream capacity is available.",
                    }
                ],
                "mitigation_steps": [
                    {
                        "id": "scale-canary",
                        "description": "Scale the canary pool from two workers to three.",
                        "command": "workerctl scale --pool canary --from 2 --to 3",
                        "timeout_s": 90,
                        "risk_level": "high",
                        "requires_confirmation": True,
                        "rollback_step_id": "restore-capacity",
                        "expected_output": "Three workers are ready.",
                    }
                ],
                "rollback_steps": [
                    {
                        "id": "restore-capacity",
                        "command": "workerctl scale --pool canary --from 3 --to 2",
                        "requires_confirmation": True,
                        "expected_output": "Two workers are ready.",
                    }
                ],
            },
            {
                "id": "gateway-timeouts",
                "name": "Gateway timeouts",
                "symptoms": ["Model requests timing out"],
                "triage_commands": [
                    {
                        "command": "workerctl gateway status --pool canary",
                        "expected_output": "The primary route is degraded and standby is ready.",
                    }
                ],
                "mitigation_steps": [
                    {
                        "id": "route-standby",
                        "command": "workerctl route --pool canary --to standby",
                        "requires_confirmation": True,
                        "expected_output": "Only the canary pool uses standby.",
                    }
                ],
                "rollback_steps": [
                    {
                        "id": "restore-primary",
                        "command": "workerctl route --pool canary --to primary",
                        "requires_confirmation": True,
                        "expected_output": "The canary uses the primary route.",
                    }
                ],
            },
        ],
        "verification_gates": [
            {
                "id": "check-recovery",
                "description": "Check task completion, latency and duplicate count.",
                "command": "workerctl verify --pool canary --window 5m",
                "timeout_s": 360,
                "expected_output": "Queue age below 60 seconds, no timeouts or duplicate tasks.",
            }
        ],
    }
