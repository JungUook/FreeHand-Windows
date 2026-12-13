"""User terminal over Windows ConPTY. The model always uses a separate non-interactive Bash process."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from winpty import PTY, WinptyError

from freehand.runtime import shellenv


class Console:
    def __init__(self, cwd: Path):
        shell = os.environ.get("FREEHAND_TERMINAL") or shellenv.shell_path() or "powershell.exe"
        exe = shutil.which(shell)
        if not exe:
            raise ValueError(f"Cannot find the terminal shell {shell}.")
        self.pty = PTY(100, 30)
        self.bash = Path(exe).stem.lower() == "bash"
        env = dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor", CHERE_INVOKING="1",
                   LANG="C.UTF-8", PYTHONUTF8="1")
        block = "".join(f"{k}={v}\0" for k, v in sorted(env.items())) + "\0"
        self.pty.spawn(exe, cwd=str(cwd), env=block, cmdline=" --login -i" if self.bash else "")

    def poll(self) -> int | None:
        return None if self.pty.isalive() else self.pty.get_exitstatus() or 0

    def read(self, append: Callable[[str], None]) -> None:
        try:
            while not self.pty.iseof():
                data = self.pty.read(blocking=True)
                if data:
                    append(data)
                elif self.poll() is not None:
                    break
        except (OSError, EOFError, RuntimeError, WinptyError):
            pass

    def write(self, text: str) -> None:
        try:
            self.pty.write(text.replace("\r\n", "\r").replace("\n", "\r"))
        except (OSError, EOFError, RuntimeError, WinptyError):
            raise ValueError("This terminal has closed.") from None

    def resize(self, rows: int, cols: int) -> None:
        if self.poll() is None:
            self.pty.set_size(cols, rows)

    def close(self) -> None:
        if self.poll() is None:
            taskkill = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
            subprocess.run([taskkill, "/PID", str(self.pty.pid), "/T", "/F"], capture_output=True,
                           timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
