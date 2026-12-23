"""A live MCP process can close stdout before exiting; report it as a transport error."""
from __future__ import annotations

import sys
import time

import pytest

from freehand import mcp


def _closing_server():
    # The Windows venv launcher can keep a second copy of stdout open until the child exits.
    python = sys._base_executable if sys.platform == "win32" else sys.executable
    return mcp.Stdio({"command": python, "args": ["-c", "import os,time; os.close(1); time.sleep(15)"]})


def test_a_server_that_closes_stdout_without_exiting_reports_an_mcp_error():
    transport = _closing_server()
    try:
        with pytest.raises(mcp.McpError, match="closed.*output"):
            transport.receive(1)
        assert transport.proc.poll() is None
    finally:
        transport.proc.terminate()
        transport.close()


def test_a_server_that_closes_stdout_fails_subsequent_receives_immediately():
    transport = _closing_server()
    try:
        with pytest.raises(mcp.McpError, match="closed.*output"):
            transport.receive(5)
        started = time.monotonic()
        with pytest.raises(mcp.McpError, match="closed.*output"):
            transport.receive(5)
        assert time.monotonic() - started < 1.0
        transport.proc.terminate()
        transport.proc.wait(3)
        with pytest.raises(mcp.McpError, match="stopped"):
            transport.receive(1)
    finally:
        transport.proc.terminate()
        transport.close()
