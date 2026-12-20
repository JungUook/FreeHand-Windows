"""Open the installed Skydive entry in Windows AppsFolder without passing any FreeHand data."""
from __future__ import annotations

import ctypes as ct
import os
from ctypes import wintypes as wt

_WINDOWS = os.name == "nt"
_ENTRY = r"shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!Skydive"
_SEE_MASK_INVOKEIDLIST = 0x000C
_SEE_MASK_NOASYNC = 0x0100
_SEE_MASK_FLAG_NO_UI = 0x0400


class _ShellExecuteInfo(ct.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD), ("fMask", wt.ULONG), ("hwnd", wt.HWND), ("lpVerb", wt.LPCWSTR),
        ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR), ("lpDirectory", wt.LPCWSTR), ("nShow", ct.c_int),
        ("hInstApp", wt.HINSTANCE), ("lpIDList", ct.c_void_p), ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY),
        ("dwHotKey", wt.DWORD), ("hIcon", wt.HANDLE), ("hProcess", wt.HANDLE),
    ]


def _libraries():
    # These DLLs must come from System32 even if the server was started in a project folder.
    ole = ct.WinDLL("ole32.dll", winmode=0x800)
    shell = ct.WinDLL("shell32.dll", winmode=0x800)
    ole.CoInitializeEx.argtypes = [ct.c_void_p, wt.DWORD]
    ole.CoInitializeEx.restype = wt.LONG
    ole.CoUninitialize.argtypes = []
    ole.CoUninitialize.restype = None
    ole.CoTaskMemFree.argtypes = [ct.c_void_p]
    ole.CoTaskMemFree.restype = None
    shell.SHParseDisplayName.argtypes = [
        wt.LPCWSTR, ct.c_void_p, ct.POINTER(ct.c_void_p), wt.ULONG, ct.POINTER(wt.ULONG),
    ]
    shell.SHParseDisplayName.restype = wt.LONG
    shell.ShellExecuteExW.argtypes = [ct.POINTER(_ShellExecuteInfo)]
    shell.ShellExecuteExW.restype = wt.BOOL
    return ole, shell


def _request(*, activate: bool) -> bool:
    if not _WINDOWS:
        return False
    try:
        ole, shell = _libraries()
        # Each HTTP request can run on a different thread. Balance both S_OK and S_FALSE on this same thread.
        if ole.CoInitializeEx(None, 2) < 0:  # COINIT_APARTMENTTHREADED
            return False
        item = ct.c_void_p()
        try:
            if shell.SHParseDisplayName(_ENTRY, None, ct.byref(item), 0, None) != 0 or not item:
                return False
            if not activate:
                return True
            # The request thread has no message loop. Finish dispatch before releasing the item, without
            # requesting a process handle or waiting for the application to exit.
            info = _ShellExecuteInfo()
            info.cbSize = ct.sizeof(info)
            info.fMask = _SEE_MASK_INVOKEIDLIST | _SEE_MASK_NOASYNC | _SEE_MASK_FLAG_NO_UI
            info.lpVerb = "open"
            info.lpIDList = item
            info.nShow = 1  # SW_SHOWNORMAL
            return bool(shell.ShellExecuteExW(ct.byref(info)))
        finally:
            if item:
                ole.CoTaskMemFree(item)
            ole.CoUninitialize()
    except (OSError, AttributeError, ct.ArgumentError):
        return False


def available() -> bool:
    """Probe just the registered package entry. No activation or app enumeration."""
    return _request(activate=False)


def launch() -> bool:
    """Whether Windows accepted this activation request. The application controls its own readiness."""
    return _request(activate=True)
