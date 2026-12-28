"""Windows integrated terminal: input backpressure and process handle lifetime."""
import os
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freehand import terminals

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="uses the native Windows console")
if sys.platform == "win32":
    from freehand import windows_terminal as winpty


def input_terminal(handle):
    # Exercise the real paste loop and Console.write without starting a shell.
    pty = winpty.Console.__new__(winpty.Console)
    pty.lock, pty.writer = threading.Lock(), handle
    pty.poll = lambda: None
    term = terminals.Terminal.__new__(terminals.Terminal)
    term.console, term.process = True, pty
    return term


@pytest.mark.parametrize("capacity, partial", [(0, False), (1500, False), (1500, True)])
def test_paste_handles_backpressure_and_times_out_only_when_full(monkeypatch, capacity, partial):
    received = bytearray()
    clock = Mock()
    clock.monotonic.side_effect = lambda: clock.sleep.call_count * 0.01
    monkeypatch.setattr(terminals, "time", clock)

    def write(handle, data, size, count, overlapped):
        # With the same free space each time, an oversized write may return either a short count or zero.
        n = min(size, capacity) if partial or size <= capacity else 0
        count._obj.value = n
        received.extend(data[:n])
        return True

    monkeypatch.setattr(winpty, "kernel", SimpleNamespace(WriteFile=write))
    monkeypatch.setattr(winpty, "msvcrt", SimpleNamespace(get_osfhandle=lambda fd: fd))
    term = input_terminal(42)
    text = "".join(f"{i:05d}终" for i in range(8192))  # 64 KiB, with distinguishable chunks
    if capacity:
        term.write(text)
        assert received == text.encode()
    else:
        with pytest.raises(ValueError, match="Terminal input is blocked"):
            term.write(text)
        assert not received


def test_windows_nonempty_input_pipe_accepts_part_of_a_full_size_paste():
    reader, writer = os.pipe()
    try:
        winpty.nonblocking_input(writer)
        pty = input_terminal(writer).process
        assert pty.write(b"x") == 1
        assert pty.write(b"y" * 65536) > 0
    finally:
        os.close(writer)
        os.close(reader)
