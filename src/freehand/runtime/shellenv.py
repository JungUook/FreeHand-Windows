"""The environment bash commands get (`shell_environment_policy`). Standard library only.

Freehand does not sandbox commands, so this is not a security boundary; it keeps API keys and tokens out of commands
for people who ask for that, so the model does not see them in a command's output by accident.
"""
from __future__ import annotations

import fnmatch
import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

CORE_ENV = {"HOME", "LANG", "LC_ALL", "LC_CTYPE", "LOGNAME", "PATH", "SHELL", "TERM", "TMPDIR", "USER", "TZ",
            "FREEHAND_HOME", "FREEHAND_SESSION"}
if os.name == "nt":
    CORE_ENV.update({"SYSTEMROOT", "COMSPEC", "WINDIR", "USERPROFILE", "TEMP", "TMP", "PATHEXT", "USERNAME"})
    try:
        from . import winprocess
    except ImportError:
        import winprocess
DEFAULT_ENV_EXCLUDES = ("*KEY*", "*SECRET*", "*TOKEN*")


def filter_env(env: dict[str, str], env_policy: dict[str, Any] | None = None) -> dict[str, str]:
    """Subprocess environment filtering according to `shell_environment_policy`.

    Defaults to inherit="all" with ignore_default_excludes=True so user workflows keep working out of the box;
    setting ignore_default_excludes=False drops variables matching *KEY*, *SECRET*, *TOKEN* (case-insensitive).
    """
    if not isinstance(env_policy, dict) or not env_policy:
        return dict(env)
    inherit = str(env_policy.get("inherit") or "all").lower()
    if inherit == "none":
        out: dict[str, str] = {}
    elif inherit == "core":
        out = {k: v for k, v in env.items() if k in CORE_ENV}
    else:
        out = dict(env)
    ignore_defaults = env_policy.get("ignore_default_excludes", True)
    excludes = list(DEFAULT_ENV_EXCLUDES) if ignore_defaults is False else []
    excludes += [str(p) for p in (env_policy.get("exclude") or []) if isinstance(p, str)]
    if excludes:
        pats = [p.upper() for p in excludes]
        out = {k: v for k, v in out.items() if not any(fnmatch.fnmatchcase(k.upper(), p) for p in pats)}
    only = [str(p).upper() for p in (env_policy.get("include_only") or []) if isinstance(p, str)]
    if only:
        out = {k: v for k, v in out.items() if any(fnmatch.fnmatchcase(k.upper(), p) for p in only)}
    for k, v in (env_policy.get("set") or {}).items():
        if isinstance(k, str) and v is not None:
            out[k] = str(v)
    return out


def shell_path() -> str | None:
    if os.name != "nt":
        return shutil.which("bash") or shutil.which("sh")
    override = os.environ.get("FREEHAND_BASH")
    if override:
        return override if Path(override).is_absolute() and Path(override).is_file() else None
    # System32/bash.exe enters WSL, with different paths and a different Python installation.
    git = shutil.which("git.exe")
    roots = [Path(git).resolve().parent.parent] if git else []
    roots += [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git",
              Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs" / "Git"]
    for root in roots:
        candidate = root / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    for entry in os.get_exec_path():
        if entry and Path(entry).is_absolute() and Path(entry).name.lower() not in ("system32", "windowsapps"):
            candidate = Path(entry) / "bash.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def launch(argv: list[str], **kwargs: Any) -> subprocess.Popen:
    if os.name == "nt":
        return winprocess.launch(argv, **kwargs)
    return subprocess.Popen(argv, start_new_session=True, **kwargs)


def kill_group(proc: subprocess.Popen, *, gentle: bool = False) -> None:
    if os.name == "nt":
        winprocess.kill(proc)
    else:
        os.killpg(proc.pid, signal.SIGTERM if gentle else signal.SIGKILL)


def wait(proc: subprocess.Popen, timeout: float) -> int:
    # A long WaitForSingleObject on Windows would defer Python's Ctrl+C handler until the command exited.
    if os.name != "nt":
        return proc.wait(timeout=timeout)
    end = time.monotonic() + timeout
    while True:
        try:
            return proc.wait(timeout=min(.1, max(0, end - time.monotonic())))
        except subprocess.TimeoutExpired:
            if time.monotonic() >= end:
                raise


def bash(command: str, cwd: Any, stdout: Any, env: dict[str, str] | None = None) -> subprocess.Popen:
    shell = shell_path()
    if not shell:
        raise FileNotFoundError("Install Git for Windows or set FREEHAND_BASH to the full path of bash.exe."
                                if os.name == "nt" else "No bash or sh on PATH")
    if os.name == "nt":
        env = dict(os.environ) if env is None else env
        env.setdefault("CHERE_INVOKING", "1")
        env.setdefault("MSYS2_PATH_TYPE", "inherit")
        env.setdefault("LANG", "C.UTF-8")
        env.setdefault("PYTHONUTF8", "1")
        command = command.replace("\r\n", "\n")
        # Git Bash sees the Store's python3 placeholder on many machines with a working python.exe.
        command = ('if ! type -P python3 >/dev/null || [[ $(type -P python3) == */WindowsApps/* ]]; then '
                   'python3() { command python "$@"; }; fi\n' + command)
        # CreateProcessW limits the entire command line to 32K UTF-16 code units. Use a script for large edits.
        if len(subprocess.list2cmdline([shell, "-lc", command]).encode("utf-16le")) >= 64000:
            with tempfile.NamedTemporaryFile(suffix=".sh", delete=False) as script:
                script.write(command.encode("utf-8"))
            try:
                proc = launch([shell, "-l", Path(script.name).as_posix()], cwd=cwd, stdout=stdout,
                              stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
            except BaseException:
                os.unlink(script.name)
                raise
            import threading

            def cleanup() -> None:
                proc.wait()
                Path(script.name).unlink(missing_ok=True)

            threading.Thread(target=cleanup, daemon=True).start()
            return proc
    return launch([shell, "-lc", command], cwd=cwd, stdout=stdout, stderr=subprocess.STDOUT,
                  stdin=subprocess.DEVNULL, env=env)
