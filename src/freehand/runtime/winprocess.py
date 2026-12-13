"""Windows process groups for commands. A normal exit deliberately leaves background jobs running."""
from __future__ import annotations

import contextlib
import ctypes
import logging
import nt
import os
import subprocess
import time
import uuid
import weakref
from ctypes import wintypes
from typing import Any

kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.CreateJobObjectW.restype = kernel.OpenThread.restype = kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel.OpenProcess.restype = kernel.OpenJobObjectW.restype = wintypes.HANDLE
kernel.ResumeThread.restype = wintypes.DWORD
DAEMON_JOB = "_FREEHAND_MCP_JOB"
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


def set_limits(job: wintypes.HANDLE, *, running: bool) -> None:
    class Limits(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                    ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("active", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Limits), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    limits = Extended()
    # MSYS itself requests breakaway for ordinary programs, so never grant it to a command or terminal.
    limits.basic.flags = 0x2000 if running else 0
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())


class Command(subprocess.Popen):
    _freehand_job = None
    _disarmed = False

    def _finished(self, code):
        if code is not None and self._freehand_job and not self._disarmed:
            set_limits(self._freehand_job, running=False)
            self._disarmed = True
        return code

    def wait(self, timeout=None):
        return self._finished(super().wait(timeout))

    def poll(self):
        return self._finished(super().poll())


def launch(argv: list[str], **kwargs: Any) -> subprocess.Popen:
    job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    handles = contextlib.ExitStack()
    handles.callback(kernel.CloseHandle, job)
    proc = None
    try:
        set_limits(job, running=True)
        # MCP registers its daemon in a nested job. Membership follows its children even after reparenting.
        name = "Freehand-MCP-" + uuid.uuid4().hex
        services = wintypes.HANDLE(kernel.CreateJobObjectW(None, name))
        if not services:
            raise ctypes.WinError(ctypes.get_last_error())
        handles.callback(kernel.CloseHandle, services)
        env = kwargs.get("env")
        kwargs["env"] = {**(os.environ if env is None else env), DAEMON_JOB: name}
        # CREATE_SUSPENDED | CREATE_NO_WINDOW prevents races and flashing console windows from desktop commands.
        proc = Command(argv, creationflags=4 | subprocess.CREATE_NO_WINDOW, **kwargs)
        if not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle))):
            raise ctypes.WinError(ctypes.get_last_error())
        # Arm cleanup before resuming. Ctrl+C can also interrupt the handoff to the caller.
        proc._freehand_job = job
        proc._services = services
        weakref.finalize(proc, handles.close)
        resume(proc.pid)
        return proc
    except BaseException:
        # ExitStack.close is idempotent if the finalizer was already installed.
        handles.close()
        if proc is not None:
            proc._freehand_job = proc._services = None
            proc.kill()
            proc.wait()
        raise


def start_service(argv: list[str], **kwargs: Any) -> subprocess.Popen:
    env = kwargs["env"]
    name = env.pop(DAEMON_JOB, "")
    services = wintypes.HANDLE(kernel.OpenJobObjectW(1, False, name)) if name else None  # JOB_OBJECT_ASSIGN_PROCESS
    if not services:
        return subprocess.Popen(argv, **kwargs)
    proc = None
    try:
        kwargs["creationflags"] |= 4  # CREATE_SUSPENDED
        proc = subprocess.Popen(argv, **kwargs)
        if not kernel.AssignProcessToJobObject(services, wintypes.HANDLE(int(proc._handle))):
            raise ctypes.WinError(ctypes.get_last_error())
        resume(proc.pid)
        return proc
    except BaseException:
        if proc is not None:
            proc.kill()
            proc.wait()
        raise
    finally:
        kernel.CloseHandle(services)


def _members(job: wintypes.HANDLE) -> list[int]:
    count = 32
    while True:
        # JobObjectBasicProcessIdList has two DWORDs followed by pointer-sized process IDs.
        size = 8 + count * ctypes.sizeof(ctypes.c_size_t)
        buf = ctypes.create_string_buffer(size)
        if kernel.QueryInformationJobObject(job, 3, buf, size, None):
            n = wintypes.DWORD.from_buffer(buf, 4).value
            return list((ctypes.c_size_t * n).from_buffer(buf, 8))
        if ctypes.get_last_error() != 234:  # ERROR_MORE_DATA
            raise ctypes.WinError(ctypes.get_last_error())
        count *= 2


def _in_job(process: wintypes.HANDLE, job: wintypes.HANDLE) -> bool:
    result = wintypes.BOOL()
    if not kernel.IsProcessInJob(process, job, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    return bool(result.value)


def _stop_member(pid: int, job: wintypes.HANDLE, services: wintypes.HANDLE, deadline: float) -> bool:
    # Pin the process before checking both jobs. A PID from the snapshot may already have been reused.
    handle = wintypes.HANDLE(kernel.OpenProcess(0x101001, False, pid))  # query, synchronize, terminate
    if not handle:
        return ctypes.get_last_error() == 87  # ERROR_INVALID_PARAMETER for a PID that is already gone
    try:
        if not _in_job(handle, job) or _in_job(handle, services) or kernel.WaitForSingleObject(handle, 0) == 0:
            return True
        # Closing Bash can already be tearing down conhost. TerminateProcess can return ACCESS_DENIED
        # before the process handle is signaled. Keep the wait short so other members also get a turn.
        kernel.TerminateProcess(handle, 1)
        kernel.WaitForSingleObject(handle, max(0, min(50, int((deadline - time.monotonic()) * 1000))))
        return False  # take another snapshot to include children created just before termination
    finally:
        kernel.CloseHandle(handle)


def kill(proc: subprocess.Popen) -> None:
    job, services = proc._freehand_job, proc._services
    deadline = time.monotonic() + 2
    while True:
        try:
            if not _members(services) and kernel.TerminateJobObject(job, 1):
                return
            # Do not let a single inaccessible or exiting process prevent the other commands from stopping.
            done = True
            for pid in _members(job):
                try:
                    if not _stop_member(pid, job, services, deadline):
                        done = False
                except OSError:
                    done = False
            if done:
                return
        except OSError:
            # Never terminate an entire job if the service membership query failed.
            pass
        if time.monotonic() >= deadline:
            break
        time.sleep(.01)
    # A failed query must not leave the caller waiting indefinitely for the shell. Popen owns its handle.
    try:
        proc.kill()
    except OSError:
        pass
    logging.getLogger(__name__).warning("Could not confirm that all command processes stopped (PID %s).", proc.pid)
