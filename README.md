# agent-runbook-gen

Turn a service manifest into a reviewable incident checklist and a machine-readable recovery plan. Validate references and safeguards, prioritize recurring failures from postmortems, and flag breaking changes before publishing a new runbook.

Python 3.10+ · MIT · Standard library at runtime · No network calls

The CLI and MCP tools **never execute commands**, probe endpoints or contact responders. The generated plan is input for a separate, trusted executor.

## Get started

From the project root, install into an activated virtual environment.

```sh
python -m pip install .
agent-runbook-gen init-sample manifest.json
agent-runbook-gen generate manifest.json -o runbook.json
agent-runbook-gen validate runbook.json
agent-runbook-gen render runbook.json -o runbook.md
agent-runbook-gen render runbook.json --format plan -o plan.json
```

The sample covers a growing task queue and a failing model gateway. It uses a fictional `workerctl` binary and example endpoints. Replace them with reviewed procedures for your service. The generated sample should validate at **100/100**.

Use `python -m agent_runbook_gen` anywhere the CLI is shown. Omit `-o` to write to stdout. Use `-` for one input from stdin. Diagnostics go to stderr.

```sh
agent-runbook-gen init-sample | agent-runbook-gen generate - | agent-runbook-gen validate - --json
```

## CLI

| Command | Inputs | Default output | Options |
| --- | --- | --- | --- |
| `init-sample [PATH]` | None | Indented manifest JSON | `--force` to replace an existing sample |
| `generate MANIFEST` | Manifest JSON | Canonical runbook JSON | `--incidents FILE`, `--format json\|markdown\|plan` |
| `validate RUNBOOK` | Canonical runbook | Findings and score | `--format text\|json` |
| `render RUNBOOK` | Canonical runbook | Markdown checklist | `--format markdown\|json\|plan` |
| `diff OLD NEW` | Two canonical runbooks | Markdown summary | `--format markdown\|json`, `--fail-on-breaking` |
| `mcp` | MCP requests on stdin | MCP responses on stdout | No file arguments |

`-f` abbreviates `--format` and `--json` selects JSON. File-producing commands accept `-o FILE` or `--output FILE`. They write a temporary file alongside the destination, then install the completed result. The parent directory must already exist.

- **0** means success. Validation warnings alone are allowed.
- **1** means validation failed, the requested breaking-change check failed, or the output pipe closed.
- **2** means incorrect usage, invalid input syntax, an I/O error or a rejected plan export.
- **130** and **143** indicate interruption by SIGINT and SIGTERM respectively.

A syntactically valid runbook with semantic errors can be saved as JSON for review. Markdown flags it as invalid. **Plan export refuses any validation error.** Run `validate` as a separate CI gate.

## Write a manifest

This complete example uses a manual mitigation and an explicit rollback. For two executable branches and a shared diagnostic, see `init-sample`.

```json
{
  "service": {
    "name": "dispatch",
    "tier": "1",
    "slo": "99.9% of tasks accepted within 2 seconds",
    "dependencies": ["broker"],
    "health_endpoints": ["https://dispatch.example.test/ready"]
  },
  "guardrails": ["Stop if another deployment is in progress."],
  "blast_radius": ["pool:canary"],
  "failure_modes": [
    {
      "id": "paused",
      "name": "Dispatch paused",
      "symptoms": ["No tasks accepted"],
      "triage_commands": [
        {
          "command": "dispatchctl status --pool canary",
          "expected_output": "The canary is paused and the broker is available."
        }
      ],
      "mitigation_steps": [
        {
          "id": "resume",
          "description": "Resume only the canary pool in the operations console.",
          "timeout_s": 60,
          "risk_level": "high",
          "requires_confirmation": true,
          "expected_output": "The canary begins accepting tasks.",
          "rollback_step_id": "pause"
        }
      ],
      "rollback_steps": [
        {
          "id": "pause",
          "description": "Pause the canary pool again.",
          "requires_confirmation": true,
          "expected_output": "The canary is paused."
        }
      ]
    }
  ],
  "verification_gates": [
    {
      "id": "probe",
      "command": "dispatchctl check --pool canary",
      "expected_output": "The pool is healthy, with no duplicate tasks."
    }
  ],
  "escalation_policy": [
    {"role": "Dispatcher on-call", "contact": "#dispatch-ops", "after_s": 0}
  ]
}
```

### Manifest contract

Use UTF-8 JSON. Unknown fields, duplicate keys, non-finite numbers, invalid types and nesting beyond 64 levels are rejected. Text fields are single-line. IDs start with an ASCII letter or digit and may also contain `.`, `_` and `-`. Use explicit, stable step IDs when you expect to reorder procedures.

| Field | Meaning |
| --- | --- |
| `service` | Required object with a non-empty `name`. A plain service name with sibling metadata also works. |
| `tier`, `slo` | Strings on the service. Missing values reduce completeness. |
| `dependencies`, `health_endpoints` | Lists of names and endpoints for manual pre-flight checks. |
| `guardrails`, `blast_radius` | Lists of constraints and scope tags. Both are required for state changes. |
| `preflight_checks` | Additional ordered checks after scope, safety, dependency and health checks. |
| `triage_commands` | Read-only diagnostics shared by every branch. |
| `failure_modes` | Required non-empty list. Each mode needs an `id` or `name` and at least one item in `symptoms`. |
| `verification_gates` | Read-only checks used for recovery. Omit to derive a manual check from the SLO or health endpoints. An explicit empty list disables that default. |
| `escalation_policy` | Ordered contacts with `role`, `contact` and optional non-negative `after_s`, measured from incident declaration. Sorted by delay. At least one contact is required for validation. |

Each mode may declare `triage_commands`, `mitigation_steps`, `rollback_steps` and extra `verification_gates`. The compiler prepends shared triage to each branch, supplies a manual diagnosis when no triage is provided and appends branch checks to shared recovery checks. It never derives a shell command from descriptive metadata.

### Steps

A string is a command. For a manual action, use an object with `description` and omit `command`. The compiler supplies an ID from the mode, phase and position when omitted. The ID namespace is shared by all steps.

| Phase | Default timeout | Default access |
| --- | ---: | --- |
| Pre-flight | 30 s | Read-only |
| Diagnosis | 30 s | Read-only |
| Mitigation | 120 s | Mutating |
| Rollback | 120 s | Mutating |
| Verification | 60 s | Read-only |

Use `timeout_s` for a positive integer limit, `read_only` for access, and `expected_output` for a concrete success condition. Risk runs from `low` through `medium`, `high` and `critical`. It defaults to low for reads and medium for writes. High and critical steps require `requires_confirmation: true`. This flag instructs the executor to request approval each time.

Mutating mitigations need a `rollback_step_id`. A single mutation and a single rollback in the same mode are linked automatically. For multiple changes, specify each mapping explicitly. A rollback must restore state and cannot start another rollback. Every mutation, including rollback, and every high or critical risk step needs verification. Override checks with `verification_gate_ids` when an intermediate state needs different criteria. An explicit empty list remains empty so validation can detect missing checks.

## Prioritize from incidents

Save a snapshot of resolved incidents as `incidents.json`. Supply an array or an object with an `incidents` array.

```json
[
  {
    "symptom": "Model requests timing out",
    "root_cause": "Primary route saturated",
    "resolution_steps": ["Check standby capacity", "Review the failover decision"],
    "mttr_s": 300
  },
  {
    "symptom": "Model requests timing out",
    "root_cause": "Primary route saturated",
    "resolution_steps": ["Check standby capacity"],
    "mttr_s": 180
  }
]
```

```sh
agent-runbook-gen generate manifest.json --incidents incidents.json -o ranked.json
agent-runbook-gen diff runbook.json ranked.json
agent-runbook-gen diff runbook.json ranked.json --json -o changes.json
```

The sample's gateway branch now comes first, with two incidents and a mean time to recovery of 240 seconds. Matching uses case folding and whitespace normalization on the full symptom. Unmatched records are ignored. Each record counts at most once per matching mode. `mttr_s` is a non-negative integer number of seconds.

Enrichment replaces the previous snapshot. It ranks by descending count, then descending mean recovery time, keeping the input order on ties. Two or more matches produce a recurring-pattern warning. Root causes and remediation hints are deduplicated in first-seen order within matched symptoms. Treat historical text as advisory. Enrichment never changes executable steps and the plan omits these notes.

## Validate and compare

`validate_runbook` checks IDs, references, reachability, decision and rollback cycles, phase ordering, deadlines, success conditions, confirmation, verification, rollback coverage, escalation and scope. It examines every component, including unreachable cycles. Errors block a plan. Warnings flag incomplete context, such as a missing SLO or a branch without mitigation.

The completeness score starts at 100. Each error costs 10 points and each warning costs 3, with a floor of zero. A document that fails schema decoding scores zero. Each issue has a stable `code`, `severity`, `location` and `message`. Always check `valid` independently of the score.

The static command checks recognize common destructive shell, SQL, infrastructure and cluster operations. Destructive commands require write classification, confirmation and a valid rollback. These heuristics can miss custom tools or indirect effects and can flag benign text. Review generated procedures and enforce authorization, scope, deadlines and approvals in the executor.

`diff_runbooks` matches steps by ID and ignores reordering of the step registry. JSON lists added and removed IDs, changed fields with before and after values, risk escalations, changed document sections and breaking changes. The breaking-change policy covers removed steps, risk increases, shorter deadlines, command and access changes, altered safety controls, changed routing or action order, and lost escalation or recovery coverage. Adding a new independent step or editing explanatory text on a command appears in the diff without failing the gate.

## Python API

```python
from agent_runbook_gen import (
    diff_runbooks,
    enrich_from_incidents,
    generate_runbook,
    loads_json,
    parse_runbook,
    render_agent_plan,
    render_diff_markdown,
    render_json,
    render_markdown,
    sample_manifest,
    validate_runbook,
)

book = generate_runbook(sample_manifest())
report = validate_runbook(book)
assert report.valid and report.completeness_score == 100
restored = parse_runbook(loads_json(render_json(book)))
assert restored == book
updated = enrich_from_incidents(restored, [])
summary = render_diff_markdown(diff_runbooks(book, updated))
checklist = render_markdown(updated)
plan_json = render_agent_plan(updated)
```

The library uses immutable runbook dataclasses. `to_dict()` returns detached JSON-compatible data. `Runbook.from_dict` and `parse_runbook` read version 1 documents. Schema violations raise `SchemaError`, a `ValueError` subclass. `validate_runbook` accepts decoded input directly and returns a structured report for schema failures.

### Plan execution contract

Canonical runbook JSON is sorted, compact UTF-8 with ordered arrays, a `schema_version` of 1 and no runtime timestamps. The CLI adds one final newline. `agent_plan(book)` returns a dictionary with `format` set to `agent-runbook-plan/v1`. `render_agent_plan` returns its compact JSON. Plans use keyed step and decision maps. Always follow references instead of iterating over map keys.

1. Review `guardrails` and `blast_radius`. Follow `preflight_checks` in order.
2. Start at `entry` in `decision_tree`. Select the first node matching any observed symptom. On a miss, follow `on_miss`. A null target means escalate.
3. Follow only the selected `step_ids`. Stop on inconclusive diagnosis. A null command requires a manual result. Enforce `timeout_s`, `expected_output`, `read_only` and `requires_confirmation` separately for every step.
4. Check the linked `verification_gate_ids` after each operation. If a change fails, determine whether it took effect before using its linked rollback. Verify the rollback and escalate. Never run rollback as part of the normal path.
5. Require every final branch gate to pass before closing. Stop and follow `escalation_policy` on an unmatched symptom, failed prerequisite, missing approval or unresolved failure.

## Read-only MCP server

Start `agent-runbook-gen mcp` or `python -m agent_runbook_gen.mcp_server`. The server uses [MCP stdio](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) with newline-delimited UTF-8 JSON-RPC 2.0. It supports `initialize`, `notifications/initialized`, `ping`, `tools/list` and `tools/call`. Input frames are limited to 8 MiB. Notifications produce no output. Close stdin to shut down.

| Tool | Inline arguments | Result |
| --- | --- | --- |
| `validate_runbook` | `runbook` | Validation report |
| `render_markdown` | `runbook` | Markdown text |
| `diff_runbooks` | `old`, `new` | Structural diff |

Each argument is a complete runbook object. The server has no path-based or command-execution tools. Reports and diffs are returned as both `structuredContent` and JSON text. Invalid RPC arguments produce a protocol error. A tool that cannot render or compare a document sets `isError`. Validation findings are successful tool results with `valid` set to false.

## Development

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/pytest -q
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/mypy --strict src tests
```

CI exercises the installed package on Python 3.10 through 3.15. The suite covers the public API, real CLI and MCP subprocesses, inherited ignored signals on POSIX, packaging metadata and isolated execution without site packages.

## License

[MIT](LICENSE)
