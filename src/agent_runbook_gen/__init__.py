"""Offline runbook synthesis and static analysis."""

from .differ import diff_runbooks
from .generator import enrich_from_incidents, generate_runbook
from .models import (
    DecisionNode,
    Escalation,
    Incident,
    Runbook,
    RunbookDiff,
    Service,
    Step,
    ValidationIssue,
    ValidationReport,
)
from .renderer import (
    agent_plan,
    render_agent_plan,
    render_diff_markdown,
    render_json,
    render_markdown,
)
from .schema import (
    Manifest,
    SchemaError,
    loads_json,
    parse_incidents,
    parse_manifest,
    parse_runbook,
    sample_manifest,
)
from .validator import validate_runbook

__version__ = "0.1.0"
__all__ = [
    "DecisionNode",
    "Escalation",
    "Incident",
    "Manifest",
    "Runbook",
    "RunbookDiff",
    "SchemaError",
    "Service",
    "Step",
    "ValidationIssue",
    "ValidationReport",
    "agent_plan",
    "diff_runbooks",
    "enrich_from_incidents",
    "generate_runbook",
    "loads_json",
    "parse_incidents",
    "parse_manifest",
    "parse_runbook",
    "render_agent_plan",
    "render_diff_markdown",
    "render_json",
    "render_markdown",
    "sample_manifest",
    "validate_runbook",
]
