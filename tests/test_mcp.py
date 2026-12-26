from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_runbook_gen import Runbook, __version__, render_markdown
from agent_runbook_gen.mcp_server import handle_request, serve


def _request(method: str, identifier: int | str = 0, **params: object) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": identifier, "method": method, "params": params}


def _rpc(data: object) -> dict[str, Any]:
    result = handle_request(data)
    assert result is not None
    assert result["jsonrpc"] == "2.0"
    return result


def test_real_stdio_session(book: Runbook) -> None:
    document = book.to_dict()
    frames = [
        _request(
            "initialize",
            1,
            protocolVersion="2025-11-25",
            capabilities={},
            clientInfo={"name": "test", "version": "1"},
        ),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        _request("tools/list", 2),
        _request(
            "tools/call", "validate", name="validate_runbook", arguments={"runbook": document}
        ),
        _request("tools/call", "render", name="render_markdown", arguments={"runbook": document}),
        _request(
            "tools/call", "diff", name="diff_runbooks", arguments={"old": document, "new": document}
        ),
        _request("ping", 0),
    ]
    process = subprocess.run(
        [sys.executable, "-m", "agent_runbook_gen", "mcp"],
        input="".join(json.dumps(frame) + "\n" for frame in frames),
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert not process.stderr
    responses = [json.loads(line) for line in process.stdout.splitlines()]
    assert [item["id"] for item in responses] == [1, 2, "validate", "render", "diff", 0]
    init, listing, validation, rendering, difference, pong = [item["result"] for item in responses]
    assert init["serverInfo"] == {"name": "agent-runbook-gen", "version": __version__}
    assert init["protocolVersion"] == "2025-11-25"
    assert init["capabilities"] == {"tools": {"listChanged": False}}
    tools = listing["tools"]
    assert {item["name"] for item in tools} == {
        "validate_runbook",
        "render_markdown",
        "diff_runbooks",
    }
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"]
        assert not tool["annotations"]["destructiveHint"]
        assert not tool["annotations"]["openWorldHint"]
        assert tool["inputSchema"]["type"] == "object"
        assert tool["inputSchema"]["additionalProperties"] is False
        expected = ["old", "new"] if tool["name"] == "diff_runbooks" else ["runbook"]
        assert tool["inputSchema"]["required"] == expected
        assert sorted(tool["inputSchema"]["properties"]) == sorted(expected)
    for result in (validation, rendering, difference):
        assert not result["isError"]
        assert result["content"][0]["type"] == "text"
    assert validation["structuredContent"]["valid"]
    assert validation["structuredContent"]["completeness_score"] == 100
    assert json.loads(validation["content"][0]["text"]) == validation["structuredContent"]
    assert rendering["content"][0]["text"] == render_markdown(book)
    assert difference["structuredContent"]["changed_steps"] == []
    assert difference["structuredContent"]["breaking_changes"] == []
    assert json.loads(difference["content"][0]["text"]) == difference["structuredContent"]
    assert pong == {}


def test_protocol_negotiation_and_notifications() -> None:
    for version in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
        response = _rpc(_request("initialize", protocolVersion=version))
        assert response["result"]["protocolVersion"] == version
    assert (
        _rpc(_request("initialize", protocolVersion="unknown"))["result"]["protocolVersion"]
        == "2025-11-25"
    )
    assert handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert handle_request({"jsonrpc": "2.0", "method": "unknown"}) is None


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ([], -32600),
        (None, -32600),
        ({}, -32600),
        ({"id": 1, "method": "ping"}, -32600),
        ({"jsonrpc": "2.0", "id": 1}, -32600),
        ({"jsonrpc": "2.0", "id": True, "method": "ping"}, -32600),
        ({"jsonrpc": "2.0", "id": [], "method": "ping"}, -32600),
        ({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": []}, -32602),
        (_request("resources/read"), -32601),
        (_request("tools/call", name="generate_runbook"), -32602),
        (_request("tools/call", name=["validate_runbook"]), -32602),
        (_request("tools/call", name="diff_runbooks", arguments={"old": {}}), -32602),
        (_request("tools/call", name="validate_runbook", arguments={"runbook": "file"}), -32602),
        (
            _request(
                "tools/call", name="validate_runbook", arguments={"runbook": {}, "path": "extra"}
            ),
            -32602,
        ),
    ],
)
def test_invalid_requests(message: object, code: int) -> None:
    reply = _rpc(message)
    assert reply["error"]["code"] == code
    assert "result" not in reply


def test_protocol_and_tool_failures_are_distinct() -> None:
    request = _request("tools/call", name="render_markdown", arguments={"runbook": {}})
    reply = _rpc(request)["result"]
    assert reply["isError"]
    assert "required" in reply["content"][0]["text"]
    report = _rpc(_request("tools/call", name="validate_runbook", arguments={"runbook": {}}))[
        "result"
    ]
    assert not report["isError"]
    assert not report["structuredContent"]["valid"]


def test_bad_frames_do_not_poison_the_stream() -> None:
    source = io.BytesIO(
        b'{bad\n\xff\n{"id":1,"id":2}\n'
        + b"x" * (9 * 1024 * 1024 + 1)
        + b'\n{"jsonrpc":"2.0","method":"ping","id":"last"}'
    )
    output = io.BytesIO()
    serve(source, output)
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    assert len(replies) == 5
    assert [r["error"]["code"] for r in replies[:-1]] == [-32700, -32700, -32700, -32600]
    assert replies[-1] == {"id": "last", "jsonrpc": "2.0", "result": {}}
    assert output.getvalue().endswith(b"\n")


def test_tool_inputs_are_inert(tmp_path: Path, document: dict[str, Any]) -> None:
    marker = tmp_path / "side-effect"
    document["steps"][0]["command"] = f"touch {marker}"
    for name in ("render_markdown", "validate_runbook"):
        reply = _rpc(_request("tools/call", name=name, arguments={"runbook": document}))
        assert "result" in reply
    result = _rpc(
        _request("tools/call", name="diff_runbooks", arguments={"old": document, "new": document})
    )
    assert "result" in result
    assert not marker.exists()
