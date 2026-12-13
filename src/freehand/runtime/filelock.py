"""Advisory locks on dedicated lock files, including the read-only session probes."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

if os.name != "nt":
    from fcntl import LOCK_EX, LOCK_NB, LOCK_SH, LOCK_UN, flock
else:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    class Overlapped(ctypes.Structure):
        _fields_ = [("internal", ctypes.c_size_t), ("high", ctypes.c_size_t),
                    ("offset", ctypes.c_uint64), ("event", wintypes.HANDLE)]

    def flock(file: Any, flags: int) -> None:
        # Lock beyond EOF so readers can still inspect the file. The OS also releases the lock on close or process exit.
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(file if isinstance(file, int) else file.fileno()))
        offset = Overlapped(offset=1 << 32)
        if flags == LOCK_UN:
            ok = kernel.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(offset))
        else:
            mode = (2 if flags & LOCK_EX else 0) | (1 if flags & LOCK_NB else 0)
            ok = kernel.LockFileEx(handle, mode, 0, 1, 0, ctypes.byref(offset))
        if not ok:
            error = ctypes.get_last_error()
            if error == 33:  # ERROR_LOCK_VIOLATION
                raise BlockingIOError("File is already locked")
            raise ctypes.WinError(error)


def replace(source: Path, target: Path) -> None:
    """Keep writes atomic when another window is briefly reading a session or its settings."""
    deadline = time.monotonic() + 1
    delay = .002
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            # Windows readers normally open without FILE_SHARE_DELETE. Never fall back to truncating the target.
            if getattr(exc, "winerror", None) not in (5, 32) or time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(.05, 2 * delay)


def session_path(directory: Path) -> Path:
    # Windows cannot rename a directory containing an open file, even with FILE_SHARE_DELETE.
    # Keep the lock when a session moves to Trash and do not recreate a missing session to probe it.
    if os.name == "nt" and directory.parent.name == "sessions":
        locks = directory.parent.parent / "locks"
        locks.mkdir(exist_ok=True, mode=0o700)
        return locks / (directory.name + ".lock")
    return directory / ".state" / "session.lock"


__all__ = ["replace", "session_path", "LOCK_EX", "LOCK_NB", "LOCK_SH", "LOCK_UN", "flock"]
