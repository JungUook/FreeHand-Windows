"""Windows process groups for commands. A normal exit deliberately leaves background jobs running."""
from __future__ import annotations

import ctypes
import nt
import subprocess
import weakref
from ctypes import wintypes
from typing import Any

kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.CreateJobObjectW.restype = kernel.OpenThread.restype = kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel.ResumeThread.restype = wintypes.DWORD
INVALID = wintypes.HANDLE(-1).value


def spelling(env: dict[str, str]) -> dict[str, str]:
    # os.environ uppercases keys on Windows. Bash is case-sensitive, so restore native spellings by name only.
    names = {name.upper(): name for name in nt.environ}
    # MSYS converts PATH itself. A session or hook can also set a new value with explicit spelling.
    for key in ("ProgramData", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "SystemRoot", "SystemDrive",
                "CommonProgramFiles", "ComSpec"):
        if names.get(key.upper(), key.upper()) == key.upper():
            names[key.upper()] = key
    names["PATH"] = "PATH"
    return {names.get(k, k): value for k, value in env.items()}


class ThreadEntry(ctypes.Structure):
    _fields_ = [(key, wintypes.DWORD) for key in ("size", "usage", "id", "pid", "base", "delta", "flags")]


def resume(pid: int) -> None:
    # Popen closes its primary thread handle. Reopen it only after job assignment, before any child can escape.
    snapshot = wintypes.HANDLE(kernel.CreateToolhelp32Snapshot(4, 0))  # TH32CS_SNAPTHREAD
    if snapshot.value == INVALID:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ThreadEntry(ctypes.sizeof(ThreadEntry))
        more = kernel.Thread32First(snapshot, ctypes.byref(entry))
        while more:
            if entry.pid == pid:
                thread = wintypes.HANDLE(kernel.OpenThread(2, False, entry.id))  # THREAD_SUSPEND_RESUME
                if not thread:
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    if kernel.ResumeThread(thread) == 0xffffffff:
                        raise ctypes.WinError(ctypes.get_last_error())
                finally:
                    kernel.CloseHandle(thread)
                return
            more = kernel.Thread32Next(snapshot, ctypes.byref(entry))
        raise ProcessLookupError(pid)
    finally:
        kernel.CloseHandle(snapshot)


def allow_daemon(job: wintypes.HANDLE) -> None:
    # Permit explicit CREATE_BREAKAWAY_FROM_JOB for the persistent MCP service. Other children stay in the job.
    class Limits(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                    ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("active", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Limits), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    limits = Extended()
    limits.basic.flags = 0x800  # JOB_OBJECT_LIMIT_BREAKAWAY_OK
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())


def launch(argv: list[str], **kwargs: Any) -> subprocess.Popen:
    job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    proc = None
    try:
        allow_daemon(job)
        # CREATE_SUSPENDED | CREATE_NO_WINDOW prevents races and flashing console windows from desktop commands.
        proc = subprocess.Popen(argv, creationflags=4 | subprocess.CREATE_NO_WINDOW, **kwargs)
        if not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle))):
            raise ctypes.WinError(ctypes.get_last_error())
        resume(proc.pid)
    except BaseException:
        kernel.CloseHandle(job)
        if proc is not None:
            proc.kill()
            proc.wait()
        raise
    proc._freehand_job = job
    weakref.finalize(proc, kernel.CloseHandle, job)
    return proc


def kill(proc: subprocess.Popen) -> None:
    if not kernel.TerminateJobObject(proc._freehand_job, 1):
        raise ctypes.WinError(ctypes.get_last_error())
