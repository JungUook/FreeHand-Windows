"""Advisory locks on dedicated lock files, including the read-only session probes."""
from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path
from typing import Any

if os.name != "nt":
    from fcntl import LOCK_EX, LOCK_NB, LOCK_SH, LOCK_UN, flock
else:
    import ctypes
    import functools
    import msvcrt
    from ctypes import wintypes

    LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    security = ctypes.WinDLL("advapi32", use_last_error=True)

    def _sid_string(sid) -> str:
        value = wintypes.LPWSTR()
        if not security.ConvertSidToStringSidW(sid, ctypes.byref(value)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return value.value
        finally:
            kernel.LocalFree(value)

    @functools.lru_cache(maxsize=1)
    def _user_sid() -> str:
        token = wintypes.HANDLE()
        if not security.OpenProcessToken(wintypes.HANDLE(-1), 8, ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = ctypes.create_string_buffer(256)
            if not security.GetTokenInformation(token, 1, info, len(info), ctypes.byref(wintypes.DWORD())):
                raise ctypes.WinError(ctypes.get_last_error())
            return _sid_string(wintypes.LPVOID.from_buffer(info))
        finally:
            kernel.CloseHandle(token)

    class Overlapped(ctypes.Structure):
        _fields_ = [("internal", ctypes.c_size_t), ("high", ctypes.c_size_t),
                    ("offset", ctypes.c_uint64), ("event", wintypes.HANDLE)]

    def flock(file: Any, flags: int) -> None:
        # Lock beyond EOF so readers can still inspect the file. The OS also releases the lock on close or process exit.
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(file if isinstance(file, int) else file.fileno()))
        offset = Overlapped(offset=1 << 32)
        requested = flags & ~LOCK_NB
        if requested not in (LOCK_EX, LOCK_SH, LOCK_UN):
            raise ValueError("invalid lock mode")
        # File objects own their mode. Never cache a raw descriptor number across close/reopen.
        previous = getattr(file, "_freehand_lock", None)
        if previous == requested and requested != LOCK_UN:
            return
        if previous or isinstance(file, int) or requested == LOCK_UN:
            if not kernel.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(offset)):
                error = ctypes.get_last_error()
                if error != 158:  # ERROR_NOT_LOCKED
                    raise ctypes.WinError(error)
            if previous:
                file._freehand_lock = None
        if requested == LOCK_UN:
            return
        mode = (2 if requested == LOCK_EX else 0) | (1 if flags & LOCK_NB else 0)
        if not kernel.LockFileEx(handle, mode, 0, 1, 0, ctypes.byref(offset)):
            error = ctypes.get_last_error()
            if error == 33:  # ERROR_LOCK_VIOLATION
                raise BlockingIOError("File is already locked")
            raise ctypes.WinError(error)
        if not isinstance(file, int):
            file._freehand_lock = requested


@contextlib.contextmanager
def _security_attributes(flags: str):

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("descriptor", wintypes.LPVOID), ("inherit", wintypes.BOOL)]

    descriptor = wintypes.LPVOID()
    # Elevated programs can create files owned by Administrators. Grant the actual user access after elevation ends.
    acl = "D:P" + "".join(f"(A;{flags};FA;;;{sid})" for sid in (_user_sid(), "OW", "SY", "BA"))
    if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(acl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        yield ctypes.byref(attrs)
    finally:
        kernel.LocalFree(descriptor)


def private_directory(path: Path, *, exist_ok: bool = True) -> None:
    """Create with a protected, inheritable ACL, without touching existing directories."""
    if os.name != "nt":
        path.mkdir(parents=True, mode=0o700, exist_ok=exist_ok)
        return
    if not path.parent.is_dir() and path.parent != path:
        private_directory(path.parent)
    with _security_attributes("OICI") as attrs:
        if not kernel.CreateDirectoryW(str(path), attrs):
            error = ctypes.get_last_error()
            if error != 183 or not exist_ok or not path.is_dir():
                raise ctypes.WinError(error)


def private_output(path: Path) -> int:
    """A fresh staging file with no inherited grants, even in an existing shared directory."""
    if os.name != "nt":
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with _security_attributes("") as attrs:
        kernel.CreateFileW.restype = wintypes.HANDLE
        handle = kernel.CreateFileW(str(path), 0x40000000, 0, attrs, 1, 0x80, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise


def private_access(path: Path, *, writes_only: bool = False) -> bool | None:
    """Check the owner and allowed SIDs. Unrecognized grants or unavailable ACLs cannot establish trust."""
    ref, pointer = ctypes.byref, wintypes.LPVOID
    owner, acl, descriptor = pointer(), pointer(), pointer()
    if security.GetNamedSecurityInfoW(str(path), 1, 5, ref(owner), None, ref(acl), None, ref(descriptor)):
        return None
    try:
        if not acl or not owner:
            return False
        allowed = {"S-1-5-18", "S-1-5-32-544", _user_sid()}
        if _sid_string(owner) not in allowed:
            return False
        allowed.add("S-1-3-4")  # OWNER RIGHTS
        count = wintypes.WORD.from_address(acl.value + 4).value
        for index in range(count):
            ace = pointer()
            if not security.GetAce(acl, index, ref(ace)):
                return None
            kind = ctypes.c_ubyte.from_address(ace.value).value
            if kind == 1:  # ACCESS_DENIED_ACE
                continue
            if kind != 0:  # Only ordinary ACCESS_ALLOWED_ACE has a SID at offset 8.
                return None
            mask = wintypes.DWORD.from_address(ace.value + 4).value
            if writes_only and not mask & 0x500D0156:  # generic write/all, delete, ACL, data, attributes, children
                continue
            if _sid_string(pointer(ace.value + 8)) not in allowed:
                return False
        return bool(count)
    except OSError:
        return None
    finally:
        kernel.LocalFree(descriptor)


def read_text(path: Path) -> str:
    """The CRT may map a concurrent MoveFileEx to EACCES with no winerror on open."""
    for delay in (.002, .005, .01, .02, .05, .1, .2):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if os.name != "nt":
                raise
            time.sleep(delay)
    return path.read_text(encoding="utf-8")


def replace(source: Path, target: Path) -> None:
    """Keep writes atomic when another window is briefly reading a session or its settings."""
    deadline = time.monotonic() + 5
    delay = .002
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            # Windows readers normally open without FILE_SHARE_DELETE. Never fall back to truncating the target.
            if getattr(exc, "winerror", None) not in (5, 32) or time.monotonic() >= deadline:
                if os.name == "nt":
                    try:
                        source.unlink(missing_ok=True)
                    except OSError:
                        pass  # Keep the original failure if the scanner also holds the staging file.
                raise
            time.sleep(delay)
            delay = min(.05, 2 * delay)


def session_path(directory: Path) -> Path:
    # Windows cannot rename a directory containing an open file, even with FILE_SHARE_DELETE.
    # Keep the lock when a session moves to Trash and do not recreate a missing session to probe it.
    if os.name == "nt" and directory.parent.name == "sessions":
        locks = directory.parent.parent / "locks"
        return locks / (directory.name + ".lock")
    return directory / ".state" / "session.lock"


__all__ = ["private_access", "private_directory", "private_output", "read_text", "replace", "session_path",
           "LOCK_EX", "LOCK_NB", "LOCK_SH", "LOCK_UN", "flock"]
