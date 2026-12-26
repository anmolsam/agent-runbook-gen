"""Command-line frontend for the offline runbook engine."""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import tempfile
import threading
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from types import FrameType
from typing import NoReturn

from . import __version__
from .differ import diff_runbooks
from .generator import enrich_from_incidents, generate_runbook
from .models import Runbook, ValidationReport
from .renderer import render_agent_plan, render_diff_markdown, render_json, render_markdown
from .schema import loads_json, parse_runbook, sample_manifest
from .validator import validate_runbook


def _stop(signum: int, frame: FrameType | None) -> NoReturn:
    raise SystemExit(128 + signum)


def install_signal_handlers() -> None:
    """Override ignored signals inherited from background shells, even on blocking reads."""
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-runbook-gen",
        description="Build and audit operational runbooks offline. Use - for stdin or stdout.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    sample = sub.add_parser("init-sample", help="write a starter JSON manifest")
    sample.add_argument("path", nargs="?", help="destination (default stdout)")
    sample.add_argument("--force", action="store_true", help="replace an existing sample file")
    generate = sub.add_parser("generate", help="compile a manifest into a runbook")
    generate.add_argument("manifest", help="JSON manifest")
    generate.add_argument("--incidents", help="JSON incident history")
    validate = sub.add_parser("validate", help="report static errors and completeness")
    validate.add_argument("runbook", help="canonical runbook JSON")
    diff = sub.add_parser("diff", help="compare two canonical runbooks")
    diff.add_argument("old")
    diff.add_argument("new")
    diff.add_argument("--fail-on-breaking", action="store_true", help="exit 1 on breaking changes")
    render = sub.add_parser("render", help="render an existing canonical runbook")
    render.add_argument("runbook", help="canonical runbook JSON")
    sub.add_parser("mcp", help="serve three read-only MCP tools over stdio")
    for command in (sample, generate, validate, diff, render):
        command.add_argument("-o", "--output", "--out", help="destination (default stdout)")
    for command, formats in (
        (generate, ("json", "markdown", "plan")),
        (render, ("markdown", "json", "plan")),
        (validate, ("text", "json")),
        (diff, ("markdown", "json")),
    ):
        output_format = command.add_mutually_exclusive_group()
        output_format.add_argument(
            "-f", "--format", choices=formats, default=formats[0], help=f"default {formats[0]}"
        )
        output_format.add_argument(
            "--json", action="store_const", const="json", dest="format", help="emit JSON"
        )
    return parser


def _read(path: str) -> object:
    if path != "-":
        return loads_json(Path(path).read_bytes())
    # Return to Python between pipe reads to dispatch pending signals.
    chunks = bytearray()
    while chunk := os.read(sys.stdin.fileno(), 16 * 1024):
        chunks.extend(chunk)
    return loads_json(bytes(chunks))


def _write(text: str, path: str | None, *, replace: bool = True) -> None:
    data = (text.rstrip("\n") + "\n").encode("utf-8")
    if not path or path == "-":
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        return
    target = Path(path)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            if replace:
                os.replace(temporary, target)
            else:
                os.link(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def _report_text(report: ValidationReport) -> str:
    status = "VALID" if report.valid else "INVALID"
    lines = [f"{status} · Completeness {report.completeness_score}/100"]
    lines.extend(
        f"{issue.severity.upper()} [{issue.code}] {issue.location} - {issue.message}"
        for issue in report.issues
    )
    return "\n".join(lines)


def _render(book: Runbook, output_format: str) -> str:
    if output_format == "markdown":
        return render_markdown(book)
    if output_format == "plan":
        return render_agent_plan(book)
    return render_json(book)


def _run(args: argparse.Namespace) -> int:
    if args.command == "mcp":
        from .mcp_server import serve

        serve(sys.stdin.buffer, sys.stdout.buffer)
        return 0
    if args.command == "init-sample":
        if args.path and args.output:
            raise ValueError("Choose one sample destination")
        _write(
            json.dumps(sample_manifest(), indent=2), args.path or args.output, replace=args.force
        )
        return 0
    if args.command == "validate":
        report = validate_runbook(_read(args.runbook))
        _write(render_json(report) if args.format == "json" else _report_text(report), args.output)
        return 0 if report.valid else 1
    if args.command == "diff":
        if args.old == args.new == "-":
            raise ValueError("Only one diff input can use stdin")
        diff = diff_runbooks(_read(args.old), _read(args.new))
        _write(
            render_json(diff) if args.format == "json" else render_diff_markdown(diff), args.output
        )
        return 1 if args.fail_on_breaking and diff.breaking_changes else 0
    if args.command == "generate":
        if args.manifest == args.incidents == "-":
            raise ValueError("Only one generation input can use stdin")
        book = generate_runbook(_read(args.manifest))
        if args.incidents:
            book = enrich_from_incidents(book, _read(args.incidents))
    else:
        book = parse_runbook(_read(args.runbook))
    _write(_render(book, args.format), args.output)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    install_signal_handlers()
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except BrokenPipeError:
        with suppress(BrokenPipeError):
            sys.stdout.close()
        return 1
    except FileExistsError:
        print("Sample exists. Use --force to replace it.", file=sys.stderr)
    except (ValueError, OSError) as exc:
        print(f"agent-runbook-gen error - {exc}", file=sys.stderr)
    return 2
