from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys

import pytest

# A real exec preserves ignored signals, just as a background shell can.
_LAUNCHER = """
import os, signal, sys
signal.signal(signal.SIGINT, signal.SIG_IGN)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
os.execv(sys.executable, [sys.executable, "-m", *sys.argv[1:]])
"""


@pytest.mark.skipif(os.name != "posix", reason="POSIX signal inheritance")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize(
    ("args", "partial"),
    [
        (("agent_runbook_gen", "mcp"), False),
        (("agent_runbook_gen.mcp_server",), False),
        (("agent_runbook_gen", "mcp"), True),
        (("agent_runbook_gen", "generate", "-"), True),
    ],
)
def test_interrupt_inherited_ignored_signal(
    args: tuple[str, ...], partial: bool, signum: int
) -> None:
    with subprocess.Popen(
        [sys.executable, "-c", _LAUNCHER, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        try:
            assert process.stdin is not None
            assert process.stdout is not None
            if partial:
                # Fill the pipe so the program must enter its blocking input read.
                process.stdin.write(b" " * (2 * 1024 * 1024))
                process.stdin.flush()
            else:
                process.stdin.write(b'{"jsonrpc":"2.0","id":0,"method":"ping"}\n')
                process.stdin.flush()
                assert select.select([process.stdout], [], [], 5)[0]
                assert json.loads(process.stdout.readline()) == {
                    "jsonrpc": "2.0",
                    "id": 0,
                    "result": {},
                }
            process.send_signal(signum)
            assert process.wait(timeout=5) == 128 + signum
            assert process.stderr is not None
            assert process.stderr.read() == b""
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
