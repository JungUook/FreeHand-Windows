"""Native command lines and desktop utilities."""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import tempfile
from pathlib import Path
from ctypes import wintypes

from freehand.runtime.shellenv import which


def copy_unicode(text: str) -> None:
    """Transfer one CF_UNICODETEXT allocation. The clipboard owns it only after SetClipboardData succeeds."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GlobalAlloc.restype = kernel.GlobalLock.restype = wintypes.HANDLE
    user.CreateWindowExW.restype = user.SetClipboardData.restype = wintypes.HANDLE
    data = text.encode("utf-16le") + b"\0\0"
    memory = wintypes.HANDLE(kernel.GlobalAlloc(2, ctypes.c_size_t(len(data))))  # GMEM_MOVEABLE
    if not memory:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        ptr = kernel.GlobalLock(memory)
        if not ptr:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel.GlobalUnlock(memory)
        # A message-only owner also works when a ConPTY has no visible console window.
        hwnd = wintypes.HWND(user.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, wintypes.HWND(-3),
                                                  None, None, None))
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not user.OpenClipboard(hwnd):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                if not user.EmptyClipboard() or not user.SetClipboardData(13, memory):
                    raise ctypes.WinError(ctypes.get_last_error())
                memory = None
            finally:
                user.CloseClipboard()
        finally:
            user.DestroyWindow(hwnd)
    finally:
        if memory:
            kernel.GlobalFree(memory)


def private_access(path: Path) -> bool | None:
    """Check access rules without reading the file or changing a user-selected directory."""
    from freehand.runtime import filelock
    return filelock.private_access(path)


def split_command(line: str) -> list[str]:
    # shlex would consume the backslashes in unquoted Windows paths.
    parse = ctypes.windll.shell32.CommandLineToArgvW
    parse.restype = ctypes.POINTER(wintypes.LPWSTR)
    argc = ctypes.c_int()
    argv = parse(line.strip(), ctypes.byref(argc))
    if not argv:
        raise ValueError("Invalid Windows command line.")
    try:
        return argv[:argc.value]
    finally:
        ctypes.windll.kernel32.LocalFree(argv)


def remote(raw: str | Path) -> bool:
    # Both slash types are separators in Win32 paths, including UNC and device namespaces.
    value = str(raw).replace("/", "\\")
    # A single leading separator can also enter the native NT namespace. Drive-relative paths depend on
    # hidden per-drive state; only a local absolute drive or an ordinary relative path is suitable here.
    return value.startswith("\\") or bool(re.match(r"^[a-z]:(?!\\)", value, re.I))


def native_path(raw: str) -> str:
    """Git Bash uses /c/... and /tmp/...; file URLs have a leading slash before the drive."""
    if re.match(r"^/[A-Za-z]:/", raw):
        return raw[1:]
    if re.match(r"^/[A-Za-z]/", raw):
        return raw[1] + ":" + raw[2:]
    if raw.startswith("/tmp/"):
        return tempfile.gettempdir() + raw[4:]
    return raw


def helper_env(env: dict[str, str] | None = None) -> dict[str, str]:
    # npm shims invoke bare node through cmd. Never use a project file as the helper's executable.
    child = dict(os.environ if env is None else env)
    child.pop("NODEFAULTCURRENTDIRECTORYINEXEPATH", None)
    child["NoDefaultCurrentDirectoryInExePath"] = "1"
    return child


def open_editor(args: list[str]) -> None:
    # Launch the GUI directly. Passing arbitrary filenames through an editor's .cmd shim would invoke cmd.exe.
    name = args[0]
    product, exe = {"code": ("Microsoft VS Code", "Code.exe"), "cursor": ("Cursor", "Cursor.exe"),
                    "windsurf": ("Windsurf", "Windsurf.exe"), "zed": ("Zed", "Zed.exe")}[name]
    roots = [Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs" / product,
             Path(os.environ.get("ProgramFiles", "C:/Program Files")) / product]
    shim = which(name + ".cmd")
    if shim:
        roots.insert(0, Path(shim).parent.parent)
    program = next((str(root / exe) for root in roots if (root / exe).is_file()), None) or which(exe)
    if not program:
        raise FileNotFoundError(exe)
    subprocess.Popen([program, *args[1:]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, env=helper_env())


def server_command(argv: list[str]) -> list[str]:
    # npm's entry points on Windows are shell scripts. Use Node to keep all MCP arguments literal.
    command = Path(argv[0])
    if command.stem.lower() in ("npm", "npx") and command.suffix.lower() in ("", ".cmd"):
        shim = which(argv[0])
        if shim:
            root = Path(shim).parent
            script = root / "node_modules" / "npm" / "bin" / (command.stem.lower() + "-cli.js")
            node = root / "node.exe"
            if script.is_file():
                return [str(node) if node.is_file() else which("node.exe") or str(node), str(script), *argv[1:]]
    if command.name == argv[0]:
        program = which(argv[0])
        if not program:
            raise FileNotFoundError(argv[0])
        command = Path(program)
    if command.suffix.lower() in (".cmd", ".bat"):
        # Bypass simple literal forwarding shims. Do not try to interpret arbitrary batch instructions.
        with command.open("rb") as stream:
            raw = stream.read(8193).decode("utf-8-sig", "replace").strip()
        if len(raw) <= 8192 and re.fullmatch(r'@?"[^"%\r\n]+\.exe"(?: "[^"%\r\n]*")* %\*', raw, re.I):
            target = split_command(raw.lstrip("@")[:-3])
            if Path(target[0]).is_absolute() and "\ufffd" not in raw:
                return [*target, *argv[1:]]
        # cmd reparses the command string even with shell=False. Refuse ambiguous expansion or redirection.
        if any(re.search(r'["%\r\n]', part) for part in [str(command), *argv[1:]]):
            raise OSError("Batch launcher cannot safely pass these arguments. Configure the executable directly.")
    return [str(command), *argv[1:]]


def command_line(argv: list[str]) -> str | list[str]:
    """Serialize a validated batch invocation for CreateProcessW. All other programs take ordinary argv."""
    if Path(argv[0]).suffix.lower() not in (".cmd", ".bat"):
        return argv
    # list2cmdline targets the C runtime. cmd.exe instead needs quotes even around a path such as R&D.
    # /s removes just the outer pair, leaving the launcher and every argument individually quoted.
    shell = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
    def quote(arg: str) -> str:
        # A shim forwarding %* passes the quotes on to the C runtime. Escape the run before the closing quote.
        trailing = len(arg) - len(arg.rstrip("\\"))
        return '"' + arg + "\\" * trailing + '"'

    quoted = " ".join(quote(arg) for arg in argv)
    return f'"{shell}" /d /v:off /s /c "{quoted}"'
