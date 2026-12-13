"""Native command lines and desktop utilities."""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from ctypes import wintypes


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


def native_path(raw: str) -> str:
    """Git Bash uses /c/... and /tmp/...; file URLs have a leading slash before the drive."""
    if re.match(r"^/[A-Za-z]:/", raw):
        return raw[1:]
    if re.match(r"^/[A-Za-z]/", raw):
        return raw[1] + ":" + raw[2:]
    if raw.startswith("/tmp/"):
        return tempfile.gettempdir() + raw[4:]
    return raw


def open_editor(args: list[str]) -> None:
    # Launch the GUI directly. Passing arbitrary filenames through an editor's .cmd shim would invoke cmd.exe.
    name = args[0]
    product, exe = {"code": ("Microsoft VS Code", "Code.exe"), "cursor": ("Cursor", "Cursor.exe"),
                    "windsurf": ("Windsurf", "Windsurf.exe"), "zed": ("Zed", "Zed.exe")}[name]
    roots = [Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs" / product,
             Path(os.environ.get("ProgramFiles", "C:/Program Files")) / product]
    shim = shutil.which(name + ".cmd")
    if shim:
        roots.insert(0, Path(shim).parent.parent)
    program = next((str(root / exe) for root in roots if (root / exe).is_file()), None) or shutil.which(exe)
    if not program:
        raise FileNotFoundError(exe)
    subprocess.Popen([program, *args[1:]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)


def server_command(argv: list[str]) -> list[str]:
    # npm's entry points on Windows are shell scripts. Use Node to keep all MCP arguments literal.
    command = Path(argv[0])
    if command.stem.lower() in ("npm", "npx") and command.suffix.lower() in ("", ".cmd"):
        shim = shutil.which(argv[0])
        if shim:
            root = Path(shim).parent
            script = root / "node_modules" / "npm" / "bin" / (command.stem.lower() + "-cli.js")
            node = root / "node.exe"
            if script.is_file():
                return [str(node) if node.is_file() else "node.exe", str(script), *argv[1:]]
    return argv
