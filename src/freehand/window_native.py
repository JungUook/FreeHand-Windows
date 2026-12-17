"""Win32 client-area capture and guarded input for one selected, visible window."""
from __future__ import annotations

import ctypes as ct
import os
import re
import struct
import zlib
from ctypes import wintypes as wt
from dataclasses import dataclass

from freehand.window_codex import KEYS, WindowError

user = ct.WinDLL("user32", use_last_error=True)
gdi = ct.WinDLL("gdi32", use_last_error=True)
for fn in (user.GetForegroundWindow, user.GetAncestor, user.WindowFromPoint, user.SetThreadDpiAwarenessContext,
           gdi.CreateCompatibleDC, gdi.CreateDIBSection, gdi.SelectObject):
    fn.restype = wt.HANDLE
user.WindowFromPoint.argtypes = [wt.POINT]


class GUIInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("flags", wt.DWORD), ("active", wt.HWND), ("focus", wt.HWND),
                ("capture", wt.HWND), ("menu", wt.HWND), ("move", wt.HWND), ("caret", wt.HWND), ("rect", wt.RECT)]


class Mouse(ct.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG), ("data", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("extra", ct.c_size_t)]


class Key(ct.Structure):
    _fields_ = [("vk", wt.WORD), ("scan", wt.WORD), ("flags", wt.DWORD), ("time", wt.DWORD), ("extra", ct.c_size_t)]


class Payload(ct.Union):
    _fields_ = [("mouse", Mouse), ("key", Key)]


class Input(ct.Structure):
    _fields_ = [("kind", wt.DWORD), ("payload", Payload)]


def _send(events):
    batch = (Input * len(events))(*events)
    if user.SendInput(len(events), batch, ct.sizeof(Input)) != len(events):
        raise WindowError("Windows refused input. Check the app's permissions.")


def _chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


def _png(width, height, raw):
    # BGRX from a top-down DIB. Drop the reserved byte and add a PNG filter byte to each row.
    pixels = bytearray(width * height * 3)
    for i in range(3):
        pixels[i::3] = raw[2-i::4]
    if pixels.count(pixels[:3]) == width * height:
        raise WindowError("Windows returned a blank image. Select a different window.")
    stride = width * 3
    rows = b"".join(b"\0" + pixels[i:i+stride] for i in range(0, len(pixels), stride))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(rows, 2))
            + _chunk(b"IEND", b""))


def _print(hwnd, width, height):
    # Never fall back to copying the desktop: overlapping windows can contain unrelated private data.
    dc = wt.HDC(gdi.CreateCompatibleDC(None))
    info = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    ptr = ct.c_void_p()
    bitmap = wt.HBITMAP(gdi.CreateDIBSection(dc, info, 0, ct.byref(ptr), None, 0))
    old = None
    try:
        if not dc or not bitmap or not ptr.value:
            raise WindowError("Could not allocate a window image.")
        old = wt.HANDLE(gdi.SelectObject(dc, bitmap))
        if not old or not user.PrintWindow(hwnd, dc, 3):  # PW_CLIENTONLY | PW_RENDERFULLCONTENT
            raise WindowError("Windows could not capture this window.")
        gdi.GdiFlush()
        raw = ct.string_at(ptr, width * height * 4)
    finally:
        if old:
            gdi.SelectObject(dc, old)
        if bitmap:
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)
    return _png(width, height, raw)


def _identity(hwnd):
    pid = wt.DWORD()
    thread = user.GetWindowThreadProcessId(hwnd, ct.byref(pid))
    name = ct.create_unicode_buffer(256)
    user.GetClassNameW(hwnd, name, len(name))
    return pid.value, thread, name.value


def _navigation_button(control, name):
    # Read only a native button's caption. Never read the contents of a field to identify the target.
    if not re.fullmatch(r"(?:WindowsForms10\.)?BUTTON(?:\..*)?", name, re.I):
        return False
    buf = ct.create_unicode_buffer(48)
    result = ct.c_size_t()
    if not user.SendMessageTimeoutW(control, 13, len(buf), buf, 2, 100, ct.byref(result)):  # WM_GETTEXT
        return False
    return buf.value.strip().casefold() in {"next page", "previous page", "다음 페이지", "이전 페이지"}


def windows():
    found = []

    @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(handle, _):
        hwnd = wt.HWND(handle)
        if user.IsWindowVisible(hwnd) and not user.IsIconic(hwnd) and user.GetAncestor(hwnd, 2) == handle:
            name = ct.create_unicode_buffer(260)
            if user.GetWindowTextW(hwnd, name, len(name)):
                identity = _identity(hwnd)
                if identity[0] not in (0, os.getpid()) and identity[2] not in ("Progman", "Shell_TrayWnd"):
                    found.append(Window(hwnd, identity, name.value))
        return True

    user.EnumWindows(visit, 0)
    return found


@dataclass
class Window:
    hwnd: wt.HWND
    identity: tuple
    title: str
    size: tuple = ()

    def prepare(self):
        # The worker thread is short-lived. Do not change DPI awareness for the rest of FreeHand.
        if not user.SetThreadDpiAwarenessContext(wt.HANDLE(-4)):
            raise WindowError("Windows does not support per-monitor DPI for this task.")
        self._validate()
        current = ct.create_unicode_buffer(260)
        user.GetWindowTextW(self.hwnd, current, len(current))
        if current.value != self.title:
            raise WindowError("The selected window changed. Refresh the window list.")

    @staticmethod
    def stop_pressed():
        return bool(user.GetAsyncKeyState(0x77) & 0x8000)  # F8

    @staticmethod
    def arm_stop():
        if not user.RegisterHotKey(None, 1, 0x4000, 0x77):  # MOD_NOREPEAT
            raise WindowError("F8 is already in use. Release that shortcut and try again.")

    @staticmethod
    def stop_requested():
        return bool(user.PeekMessageW(ct.byref(wt.MSG()), None, 0x312, 0x312, 1))  # WM_HOTKEY

    @staticmethod
    def release_stop():
        user.UnregisterHotKey(None, 1)

    def foreground(self):
        return user.GetForegroundWindow() == self.hwnd.value

    def activate(self):
        self._validate()
        user.SetForegroundWindow(self.hwnd)

    def _validate(self):
        if (_identity(self.hwnd) != self.identity or not user.IsWindowVisible(self.hwnd)
                or user.IsIconic(self.hwnd) or not user.IsWindowEnabled(self.hwnd)):
            raise WindowError("The selected window is unavailable.")

    def _guard(self):
        self._validate()
        rect = wt.RECT()
        if not self.foreground() or not user.GetClientRect(self.hwnd, ct.byref(rect)):
            raise WindowError("The selected window lost focus.")
        size = rect.right, rect.bottom
        if self.size and size != self.size:
            raise WindowError("The selected window was resized. Please start again.")
        if min(size) < 16 or rect.right * rect.bottom > 10_000_000:
            raise WindowError("Resize the target window to capture it.")
        self.size = size

    def capture(self):
        self._guard()
        if user.IsHungAppWindow(self.hwnd):
            raise WindowError("The selected app is not responding.")
        picture = _print(self.hwnd, *self.size)
        self._guard()
        return picture

    def _point(self, step):
        w, h = self.size
        point = wt.POINT(round(step["x"] * (w-1) / 1000), round(step["y"] * (h-1) / 1000))
        if not user.ClientToScreen(self.hwnd, ct.byref(point)):
            raise WindowError("The window moved.")
        return point

    def inspect(self, step):
        self._guard()
        info = GUIInfo(ct.sizeof(GUIInfo))
        if (not user.GetGUIThreadInfo(self.identity[1], ct.byref(info)) or info.capture or info.flags & 0x1e
                or info.active != self.hwnd.value):
            raise WindowError("Close any menu or dialog and try again.")
        action = step["action"]
        pointer = action in ("click", "scroll")
        handle = user.WindowFromPoint(self._point(step)) if pointer else info.focus
        control = wt.HWND(handle)
        pid, _, name = _identity(control)
        if not handle or user.GetAncestor(control, 2) != self.hwnd.value or pid != self.identity[0]:
            raise WindowError("Input would reach another window.")
        edit = bool(re.fullmatch(r"(?:WindowsForms10\.)?EDIT(?:\..*)?", name, re.I))
        if edit and user.GetWindowLongW(control, -16) & 0x20:  # ES_PASSWORD
            raise WindowError("Password controls cannot be automated.")
        # Treat custom-rendered controls, submission keys and typing as uncertain even if the model disagrees.
        safe = (action == "scroll" and name.casefold() in ("syslistview32", "systreeview32", "scrollbar")
                or action == "click" and (edit or _navigation_button(control, name))
                or edit and action == "press" and step["text"].lower() in ("left", "right", "home", "end"))
        return (handle, name), name, safe

    def apply(self, step, control, check):
        def guard():
            check()
            if self.stop_pressed() or self.inspect(step)[0] != control:
                raise WindowError("Input stopped because the target changed.")
            if any(user.GetAsyncKeyState(vk) & 0x8000 for vk in (1, 2, 4, 16, 17, 18, 91, 92)):
                raise WindowError("Release mouse buttons and modifier keys before starting.")
            check()

        guard()
        action = step["action"]
        if action in ("click", "scroll"):
            point, actual = self._point(step), wt.POINT()
            if not user.SetCursorPos(point.x, point.y):
                raise WindowError("Could not move the pointer.")
            guard()
            if not user.GetCursorPos(ct.byref(actual)) or (actual.x, actual.y) != (point.x, point.y):
                raise WindowError("Pointer moved before input.")
            if action == "click":
                _send([Input(0, Payload(mouse=Mouse(flags=f))) for f in (2, 4)])
            else:
                _send([Input(0, Payload(mouse=Mouse(data=-120 * step["dy"], flags=0x800)))])
        elif action == "press":
            vk = KEYS[step["text"].lower()]
            _send([Input(1, Payload(key=Key(vk, 0, f))) for f in (0, 2)])
        elif action == "type":
            for char in step["text"]:
                guard()
                units = struct.iter_unpack("<H", char.encode("utf-16-le"))
                _send([Input(1, Payload(key=Key(0, scan, f))) for scan, in units for f in (4, 6)])
