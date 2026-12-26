from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from agent_runbook_gen import (
    Runbook,
    __version__,
    generate_runbook,
    render_agent_plan,
    render_json,
    render_markdown,
    sample_manifest,
)
from agent_runbook_gen.cli import main


def _cli(*args: str, stdin: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [sys.executable, "-m", "agent_runbook_gen", *args],
        text=True,
        input=stdin,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == code, (result.stdout, result.stderr)
    assert "Traceback" not in result.stderr
    if code == 0:
        assert result.stderr == ""
    return result


def test_entry_and_subcommand_help() -> None:
    assert _cli("--version").stdout.strip() == f"agent-runbook-gen {__version__}"
    output = _cli("--help").stdout
    for command in ("init-sample", "generate", "validate", "render", "diff", "mcp"):
        assert command in output
        assert "usage:" in _cli(command, "--help").stdout


def test_file_workflow(tmp_path: Path, book: Runbook) -> None:
    source = tmp_path / "manifest.json"
    compiled = tmp_path / "book.json"
    report = tmp_path / "report.json"
    checklist = tmp_path / "book.md"
    plan = tmp_path / "plan.json"
    assert not _cli("init-sample", str(source)).stdout
    assert json.loads(source.read_bytes()) == sample_manifest()
    assert not _cli("generate", str(source), "-o", str(compiled)).stdout
    assert compiled.read_text(encoding="utf-8") == render_json(book) + "\n"
    assert "VALID" in _cli("validate", str(compiled)).stdout
    assert not _cli("validate", str(compiled), "--format", "json", "--out", str(report)).stdout
    assert json.loads(report.read_bytes()) == {
        "valid": True,
        "completeness_score": 100,
        "issues": [],
    }
    assert not _cli("render", str(compiled), "--output", str(checklist)).stdout
    assert checklist.read_text(encoding="utf-8") == render_markdown(book)
    assert not _cli("render", str(compiled), "-f", "plan", "-o", str(plan)).stdout
    assert plan.read_text(encoding="utf-8").strip() == render_agent_plan(book)
    assert "No changes." in _cli("diff", str(compiled), str(compiled), "--fail-on-breaking").stdout


def test_stdin_and_stdout(book: Runbook) -> None:
    manifest = _cli("init-sample").stdout
    assert json.loads(manifest) == sample_manifest()
    compiled = _cli("generate", "-", stdin=manifest).stdout
    assert compiled.strip() == render_json(book)
    assert _cli("generate", "-", "--format", "markdown", stdin=manifest).stdout == render_markdown(
        book
    )
    assert _cli(
        "generate", "-", "--format", "plan", stdin=manifest
    ).stdout.strip() == render_agent_plan(book)
    assert _cli("render", "-", "--json", stdin=compiled).stdout == compiled
    assert json.loads(_cli("validate", "-", "--json", stdin=compiled).stdout)["valid"] is True


def test_history_and_diff_exit_status(tmp_path: Path, book: Runbook) -> None:
    path = tmp_path / "manifest.json"
    _cli("init-sample", "-o", str(path))
    history = [
        {
            "symptom": "Model requests timing out",
            "root_cause": "slow",
            "resolution_steps": ["review limits"],
            "mttr_s": 45,
        }
    ]
    after = _cli("generate", str(path), "--incidents", "-", stdin=json.dumps(history)).stdout
    assert after.strip() == render_json(generate_runbook(sample_manifest(), history))
    assert json.loads(after)["decision_tree"][0]["incident_count"] == 1
    before = tmp_path / "before.json"
    before.write_text(render_json(book), encoding="utf-8")
    result = _cli("diff", str(before), "-", "--json", "--fail-on-breaking", stdin=after, code=1)
    data = json.loads(result.stdout)
    assert data["breaking_changes"]
    assert "decision_tree" in data["changes"]
    assert "Breaking changes" in _cli("diff", str(before), "-", stdin=after).stdout


def test_invalid_runbook_produces_diagnostics_and_preserves_destination(
    tmp_path: Path, document: dict[str, Any]
) -> None:
    document["steps"][0].pop("timeout_s")
    broken = json.dumps(document)
    text = _cli("validate", "-", stdin=broken, code=1).stdout
    assert "INVALID" in text
    assert "missing_timeout" in text
    report = json.loads(_cli("validate", "-", "--json", stdin=broken, code=1).stdout)
    assert not report["valid"]
    assert report["issues"][0]["code"] == "missing_timeout"
    path = tmp_path / "keep.json"
    path.write_bytes(b"original")
    failure = _cli("render", "-", "--format", "plan", "-o", str(path), stdin=broken, code=2)
    assert "invalid plan" in failure.stderr
    assert not failure.stdout
    assert path.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [path]


def test_sample_does_not_clobber_files(tmp_path: Path) -> None:
    path = tmp_path / "sample.json"
    path.write_bytes(b"unchanged")
    assert "--force" in _cli("init-sample", str(path), code=2).stderr
    assert path.read_bytes() == b"unchanged"
    _cli("init-sample", str(path), "--force")
    assert json.loads(path.read_bytes()) == sample_manifest()
    assert sorted(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    ("args", "stdin", "message"),
    [
        (("generate", "-"), "{bad", "Invalid JSON"),
        (("generate", "-"), '{"service":"a","service":"b"}', "Duplicate JSON key"),
        (("generate", "-"), "{}", "is required"),
        (("generate", "-", "--incidents", "-"), "", "stdin"),
        (("diff", "-", "-"), "", "stdin"),
        (("render", "-"), "{}", "is required"),
        (("init-sample", "a", "-o", "b"), "", "one sample destination"),
        (("generate", "-", "-f", "html"), "", "invalid choice"),
        (("validate", "-"), "not JSON", "Invalid JSON"),
    ],
)
def test_errors_are_concise(args: tuple[str, ...], stdin: str, message: str) -> None:
    result = _cli(*args, stdin=stdin, code=2)
    assert message in result.stderr
    assert not result.stdout


def test_missing_files_and_output_directory(tmp_path: Path) -> None:
    absent = tmp_path / "missing" / "source.json"
    assert _cli("generate", str(absent), code=2).stderr
    assert _cli("init-sample", "-o", str(absent), code=2).stderr
    assert not absent.exists()


@pytest.mark.parametrize("command", ["init-sample", "mcp"])
def test_closed_output_pipe_exits_silently(command: str) -> None:
    reader, writer = os.pipe()
    os.close(reader)
    with os.fdopen(writer, "wb") as closed_pipe:
        result = subprocess.run(
            [sys.executable, "-m", "agent_runbook_gen", command],
            input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
            stdout=closed_pipe,
            stderr=subprocess.PIPE,
            timeout=5,
            check=False,
        )
    assert result.returncode == 1
    assert result.stderr == b""


def test_importing_entry_points_does_not_run_a_command(tmp_path: Path) -> None:
    program = "import agent_runbook_gen.__main__, agent_runbook_gen.mcp_server"
    result = subprocess.run(
        [sys.executable, "-c", program, "init-sample", "unwanted.json"],
        cwd=tmp_path,
        input=b"",
        capture_output=True,
        check=True,
        timeout=5,
    )
    assert not result.stdout
    assert not result.stderr
    assert not list(tmp_path.iterdir())


def test_cli_in_a_worker_preserves_application_signal_handlers(tmp_path: Path) -> None:
    path = tmp_path / "from-worker.json"
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(main, ["init-sample", str(path)]).result(timeout=5) == 0
    assert json.loads(path.read_bytes()) == sample_manifest()
    assert before == (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))


def test_null_incident_file_does_not_silently_disable_enrichment(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    _cli("init-sample", str(manifest))
    result = _cli("generate", str(manifest), "--incidents", "-", stdin="null", code=2)
    assert "incidents" in result.stderr
    assert not result.stdout
