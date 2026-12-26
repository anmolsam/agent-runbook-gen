import json
import os
import shutil
import subprocess
import sys
import sysconfig
from importlib.metadata import distribution
from importlib.resources import files
from pathlib import Path

import agent_runbook_gen
from agent_runbook_gen import (
    Runbook,
    RunbookDiff,
    ValidationReport,
    diff_runbooks,
    generate_runbook,
    sample_manifest,
    validate_runbook,
)


def test_metadata_and_typed_api() -> None:
    package = distribution("agent-runbook-gen")
    assert package.version == agent_runbook_gen.__version__
    assert package.metadata["Requires-Python"] == ">=3.10"
    assert package.metadata["License-Expression"] == "MIT"
    assert all("extra ==" in requirement for requirement in package.requires or [])
    assert files("agent_runbook_gen").joinpath("py.typed").is_file()
    entry = next(point for point in package.entry_points if point.name == "agent-runbook-gen")
    assert entry.group == "console_scripts"
    assert callable(entry.load())
    book: Runbook = generate_runbook(sample_manifest())
    report: ValidationReport = validate_runbook(book)
    comparison: RunbookDiff = diff_runbooks(book, book)
    assert report.valid
    assert not comparison.has_changes


def test_installed_console_script(tmp_path: Path) -> None:
    name = "agent-runbook-gen.exe" if os.name == "nt" else "agent-runbook-gen"
    command = Path(sysconfig.get_path("scripts")) / name
    result = subprocess.run(
        [str(command), "init-sample"],
        cwd=tmp_path,
        timeout=10,
        check=True,
        text=True,
        capture_output=True,
    )
    assert not result.stderr
    assert json.loads(result.stdout) == sample_manifest()


def test_standalone_without_site_packages(tmp_path: Path) -> None:
    package = Path(agent_runbook_gen.__file__).parent
    shutil.copytree(package, tmp_path / package.name, ignore=shutil.ignore_patterns("__pycache__"))
    program = """
import json
import sys
sys.path.insert(0, sys.argv[1])
import agent_runbook_gen as api
from agent_runbook_gen.mcp_server import handle_request
book = api.generate_runbook(api.sample_manifest())
print(api.render_json(api.validate_runbook(book)))
print(api.render_agent_plan(book))
print(api.render_json(api.diff_runbooks(book, book)))
print(json.dumps(handle_request({"jsonrpc": "2.0", "id": 1, "method": "ping"})))
"""
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", program, str(tmp_path)],
        cwd=tmp_path,
        check=True,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert not result.stderr
    validation, plan, diff, ping = [json.loads(line) for line in result.stdout.splitlines()]
    assert validation["valid"]
    assert plan["entry"] == "queue-backlog"
    assert not diff["breaking_changes"]
    assert ping["result"] == {}
