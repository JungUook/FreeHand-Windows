"""User terminal over ConPTY. Read its byte stream directly so a split UTF-8 character survives a pipe read."""
from __future__ import annotations

import codecs
import ctypes as ct
import importlib.util
import msvcrt
import os
import subprocess
import threading
from contextlib import ExitStack
from ctypes import wintypes as wt
from pathlib import Path
from typing import Callable

from freehand.runtime import shellenv, winprocess

kernel = ct.WinDLL("kernel32", use_last_error=True)
PIPE_NOWAIT = 1


def _console_api():
    # pywinpty ships the updated ConPTY host beside the package. The inbox host on some Windows
    # builds drops the high surrogate of a non-BMP input character. Keep the native fallback for older installs.
    spec = importlib.util.find_spec("winpty")
    if spec and spec.origin:
        package = Path(spec.origin).parent
        if (package / "OpenConsole.exe").is_file():
            try:
                lib = ct.WinDLL(str(package / "conpty.dll"), use_last_error=True)
                return lib.ConptyCreatePseudoConsole, lib.ConptyResizePseudoConsole, lib.ConptyClosePseudoConsole
            except (OSError, AttributeError):
                pass
    return kernel.CreatePseudoConsole, kernel.ResizePseudoConsole, kernel.ClosePseudoConsole


_create_console, _resize_console, _close_console = _console_api()


class Startup(ct.Structure):
    # STARTUPINFOEXW contains an inline STARTUPINFOW followed by its attribute list.
    _fields_ = [("size", wt.DWORD), ("reserved", wt.LPWSTR), ("desktop", wt.LPWSTR), ("title", wt.LPWSTR),
                ("geometry", wt.DWORD * 7), ("flags", wt.DWORD),
                ("show", wt.WORD), ("reserved_size", wt.WORD),
                ("reserved_data", wt.LPVOID), ("stdin", wt.HANDLE), ("stdout", wt.HANDLE), ("stderr", wt.HANDLE),
                ("attributes", wt.LPVOID)]


class Process(ct.Structure):
    _fields_ = [("process", wt.HANDLE), ("thread", wt.HANDLE), ("pid", wt.DWORD), ("tid", wt.DWORD)]


def check(ok: int) -> None:
    if not ok:
        raise ct.WinError(ct.get_last_error())


def nonblocking_input(fd: int) -> None:
    # Anonymous pipes are byte-mode named pipes on Windows, including before os.set_blocking supported them.
    handle = wt.HANDLE(msvcrt.get_osfhandle(fd))
    check(kernel.SetNamedPipeHandleState(handle, ct.byref(wt.DWORD(PIPE_NOWAIT)), None, None))


def spawn(exe: str, cwd: Path, env: dict[str, str], console: wt.HANDLE, job: wt.HANDLE) -> wt.HANDLE:
    size = ct.c_size_t()
    kernel.InitializeProcThreadAttributeList(None, 1, 0, ct.byref(size))
    attrs = ct.create_string_buffer(size.value)
    check(kernel.InitializeProcThreadAttributeList(attrs, 1, 0, ct.byref(size)))
    try:
        check(kernel.UpdateProcThreadAttribute(attrs, 0, 0x20016, console, ct.sizeof(console), None, None))
        startup = Startup(size=ct.sizeof(Startup), attributes=ct.addressof(attrs))
        # Null standard handles let ConPTY supply them even if the desktop service has redirected its own.
        startup.flags = subprocess.STARTF_USESTDHANDLES
        info = Process()
        args = [exe, "--login", "-i"] if Path(exe).stem.lower() == "bash" else [exe]
        command = ct.create_unicode_buffer(subprocess.list2cmdline(args))
        block = ct.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(winprocess.spelling(env).items())))
        # Start suspended so a launcher cannot create the interactive shell before job assignment.
        check(kernel.CreateProcessW(exe, command, None, None, False, 0x80404, block, str(cwd),
                                    ct.byref(startup), ct.byref(info)))
        process, thread = wt.HANDLE(info.process), wt.HANDLE(info.thread)
        try:
            check(kernel.AssignProcessToJobObject(job, process))
            check(kernel.ResumeThread(thread) != -1)
            return process
        except BaseException:
            kernel.TerminateProcess(process, 1)
            kernel.CloseHandle(process)
            raise
        finally:
            kernel.CloseHandle(thread)
    finally:
        kernel.DeleteProcThreadAttributeList(attrs)


class Console:
    def __init__(self, cwd: Path):
        shell = os.environ.get("FREEHAND_TERMINAL") or shellenv.shell_path() or str(
            Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        exe = shellenv.which(shell)
        if not exe:
            raise ValueError(f"Cannot find the terminal shell {shell}.")
        env = dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor", CHERE_INVOKING="1",
                   LANG="C.UTF-8", PYTHONUTF8="1")
        self.lock = threading.Lock()
        self.exit: int | None = None
        self.console = wt.HANDLE()
        with ExitStack() as rollback, ExitStack() as child:
            incoming, self.writer = os.pipe()
            child.callback(os.close, incoming)
            rollback.callback(os.close, self.writer)
            nonblocking_input(self.writer)
            self.reader, outgoing = os.pipe()
            child.callback(os.close, outgoing)
            rollback.callback(os.close, self.reader)
            hr = _create_console(100 | (30 << 16), wt.HANDLE(msvcrt.get_osfhandle(incoming)),
                                 wt.HANDLE(msvcrt.get_osfhandle(outgoing)), 0, ct.byref(self.console))
            if hr:
                raise ct.WinError(hr)
            rollback.callback(_close_console, self.console)
            self.job = wt.HANDLE(winprocess.kernel.CreateJobObjectW(None, None))
            check(self.job.value)
            rollback.callback(kernel.CloseHandle, self.job)
            winprocess.set_limits(self.job, running=True)
            self.process = spawn(exe, cwd, env, self.console, self.job)
            rollback.pop_all()
        threading.Thread(target=self._wait, daemon=True, name="freehand-console-exit").start()

    def _wait(self) -> None:
        kernel.WaitForSingleObject(self.process, -1)
        status = wt.DWORD()
        kernel.GetExitCodeProcess(self.process, ct.byref(status))
        with self.lock:
            self.exit = status.value
            kernel.CloseHandle(self.process)
        self.close()

    def poll(self) -> int | None:
        return self.exit

    def read(self, append: Callable[[str], None]) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            while raw := os.read(self.reader, 16384):
                append(decoder.decode(raw))
        except OSError:
            pass
        finally:
            os.close(self.reader)
            if tail := decoder.decode(b"", final=True):
                append(tail)

    def write(self, data: bytes) -> int:
        # Never hold the lifecycle lock while waiting for the terminal to consume a paste.
        with self.lock:
            if self.writer is None:
                raise ValueError("This terminal has closed.")
            writer = wt.HANDLE(msvcrt.get_osfhandle(self.writer))
            written = wt.DWORD()
            # A PIPE_NOWAIT write larger than the pipe's quota can accept zero bytes even on an empty pipe.
            size = min(len(data), 4096)
            while size:
                check(kernel.WriteFile(writer, data, size, ct.byref(written), None))
                if written.value:
                    break
                size //= 2
            return written.value

    def resize(self, rows: int, cols: int) -> None:
        with self.lock:
            if self.writer is not None:
                _resize_console(self.console, cols | (rows << 16))

    def close(self) -> None:
        with self.lock:
            if self.writer is None:
                return
            os.close(self.writer)
            self.writer = None
        # A Git Bash launcher can outlive ClosePseudoConsole during startup and hold the workspace open.
        # Let shells exit normally first. Only a stuck terminal needs the job to stop its descendants.
        _close_console(self.console)
        with self.lock:
            try:
                if self.exit is None:
                    kernel.WaitForSingleObject(self.process, 1000)
            finally:
                # The launcher may exit before its children. Keep kill-on-close armed for those too.
                kernel.CloseHandle(self.job)
