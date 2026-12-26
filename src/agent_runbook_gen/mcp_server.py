"""Read-only MCP tools over UTF-8, newline-delimited JSON-RPC 2.0."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from typing import Any, BinaryIO

from . import __version__
from .differ import diff_runbooks
from .renderer import render_json, render_markdown
from .schema import SchemaError, loads_json
from .validator import validate_runbook

_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_MAX_LINE = 8 * 1024 * 1024
_TOOLS = {
    "validate_runbook": ("Check a runbook for static errors and score completeness.", ("runbook",)),
    "render_markdown": ("Render a runbook as an operational checklist.", ("runbook",)),
    "diff_runbooks": ("Compare two runbooks and report breaking changes.", ("old", "new")),
}


def _tool_list() -> list[dict[str, object]]:
    return [
        {
            "name": name,
            "description": description,
            "inputSchema": {
                "type": "object",
                "properties": {
                    key: {"type": "object", "description": "Inline version 1 runbook JSON."}
                    for key in keys
                },
                "required": list(keys),
                "additionalProperties": False,
            },
            "annotations": {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        }
        for name, (description, keys) in _TOOLS.items()
    ]


def _error(identifier: object, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": identifier, "error": {"code": code, "message": message}}


def _call(name: str, args: dict[str, object]) -> dict[str, object]:
    try:
        data = None
        if name == "render_markdown":
            text = render_markdown(args["runbook"])
        else:
            data = (
                validate_runbook(args["runbook"]).to_dict()
                if name == "validate_runbook"
                else diff_runbooks(args["old"], args["new"]).to_dict()
            )
            text = render_json(data)
    except ValueError as exc:
        return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
    result: dict[str, object] = {"isError": False, "content": [{"type": "text", "text": text}]}
    if data is not None:
        result["structuredContent"] = data
    return result


def handle_request(message: object) -> dict[str, Any] | None:
    """Dispatch a single request. Notifications never produce a response."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, -32600, "Invalid Request")
    method = message.get("method")
    if not isinstance(method, str):
        return _error(None, -32600, "Invalid Request")
    if "id" not in message:
        return None
    identifier = message["id"]
    if isinstance(identifier, bool) or not isinstance(identifier, (str, int)):
        return _error(None, -32600, "Invalid request ID")
    params = message.get("params", {})
    if not isinstance(params, dict):
        return _error(identifier, -32602, "Expected object parameters")

    result: dict[str, object]
    if method == "initialize":
        requested = params.get("protocolVersion")
        result = {
            "protocolVersion": requested if requested in _PROTOCOLS else _PROTOCOLS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "agent-runbook-gen", "version": __version__},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": _tool_list()}
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments", {})
        if not isinstance(name, str) or name not in _TOOLS:
            return _error(identifier, -32602, "Unknown tool")
        if (
            not isinstance(args, dict)
            or args.keys() != set(_TOOLS[name][1])
            or not all(isinstance(value, dict) for value in args.values())
        ):
            return _error(
                identifier, -32602, "Expected inline runbook objects matching inputSchema"
            )
        result = _call(name, args)
    else:
        return _error(identifier, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": identifier, "result": result}


def _frames(source: BinaryIO) -> Iterator[bytes | None]:
    # One underlying read at a time keeps signals responsive even mid-frame.
    read = source.read1 if isinstance(source, io.BufferedIOBase) else source.read
    pending = bytearray()
    oversized = False
    while chunk := read(16 * 1024):
        parts = chunk.split(b"\n")
        for i, part in enumerate(parts):
            if not oversized:
                oversized = len(pending) + len(part) > _MAX_LINE
                if not oversized:
                    pending.extend(part)
            if i < len(parts) - 1:
                yield None if oversized else bytes(pending)
                pending.clear()
                oversized = False
    if pending or oversized:
        yield None if oversized else bytes(pending)


def serve(source: BinaryIO, destination: BinaryIO) -> None:
    """Process one bounded frame at a time, resynchronizing after malformed input."""
    result: dict[str, Any] | None
    for line in _frames(source):
        if line is None:
            result = _error(None, -32600, "Message too large")
        else:
            try:
                result = handle_request(loads_json(line))
            except SchemaError:
                result = _error(None, -32700, "Parse error")
        if result is not None:
            encoded = json.dumps(result, separators=(",", ":"), allow_nan=False)
            destination.write(encoded.encode("utf-8") + b"\n")
            destination.flush()


def main() -> int:
    from .cli import main as cli_main

    return cli_main(["mcp"])


if __name__ == "__main__":
    raise SystemExit(main())
