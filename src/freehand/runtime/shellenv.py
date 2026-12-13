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
    CORE_ENV.update({"SYSTEMROOT", "COMSPEC", "WINDIR", "USERPROFILE", "TEMP", "TMP", "PATHEXT", "USERNAME",
                     "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE",
                     "PROGRAMFILES(X86)", "PROGRAMW6432", "HOME"})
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
        out = {k: v for k, v in env.items() if (k.upper() if os.name == "nt" else k) in CORE_ENV}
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
            if os.name == "nt":
                out = {name: val for name, val in out.items() if name.upper() != k.upper()}
            out[k] = str(v)
    return out


def search_dirs() -> list[Path]:
    # Explicit PATH entries only. Both CreateProcess and some shutil.which versions consult the working directory.
    cwd = Path.cwd()
    roots = []
    for entry in os.get_exec_path():
        directory = Path(entry.strip('"'))
        if directory.is_absolute() and not directory.drive.startswith("\\"):
            directory = Path(os.path.abspath(directory))
            if directory != cwd and directory not in roots:
                roots.append(directory)
    return roots


def which(name: str) -> str | None:
    if os.name != "nt":
        return shutil.which(name)
    path = Path(name)
    if path.is_absolute():
        return name if not path.drive.startswith("\\") and path.is_file() else None
    if path.name != name:
        return None
    for directory in search_dirs():
        for suffix in (("",) if path.suffix else (".exe", ".com", ".cmd", ".bat")):
            candidate = directory / (name + suffix)
            if candidate.is_file():
                return str(candidate)
    return None


def git_executable() -> str:
    if os.name != "nt":
        return "git"
    return which("git.exe") or str(Path(os.environ["ProgramFiles"]) / "Git/cmd/git.exe")


def shell_path() -> str | None:
    if os.name != "nt":
        return shutil.which("bash") or shutil.which("sh")
    override = os.environ.get("FREEHAND_BASH")
    if override:
        return which(override) if Path(override).is_absolute() else None
    # System32/bash.exe enters WSL, with different paths and a different Python installation.
    git = which("git.exe")
    roots = [Path(git).resolve().parent.parent] if git and Path(git).parent.name.lower() in ("bin", "cmd") else []
    roots += [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git",
              Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs" / "Git"]
    for root in roots:
        candidate = root / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    for entry in search_dirs():
        if entry.name.lower() not in ("system32", "windowsapps"):
            candidate = entry / "bash.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def launch(argv: list[str], **kwargs: Any) -> subprocess.Popen:
    if os.name == "nt":
        return winprocess.launch(argv, **kwargs)
    return subprocess.Popen(argv, start_new_session=True, **kwargs)


def kill_group(proc: subprocess.Popen, *, gentle: bool = False) -> None:
    if os.name == "nt":
        if hasattr(proc, "_freehand_job"):
            winprocess.kill(proc)
        else:
            proc.kill()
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


def bash_path(path: Path) -> str:
    if os.name == "nt" and len(path.drive) == 2 and path.is_absolute():
        return "/" + path.drive[0].lower() + path.as_posix()[2:]
    return path.as_posix()


def decode_output(data: bytes) -> str:
    """Native Windows programs can write OEM bytes alongside UTF-8 from Bash and Python."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        if os.name != "nt":
            return data.decode("utf-8", "replace")
    lines = []
    for line in data.splitlines(keepends=True):
        try:
            lines.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            text = line.decode("utf-8", "replace")
            try:
                native = line.decode("oem")
            except UnicodeDecodeError:
                native = text
            # CP949 pairs can form an accidental two-byte UTF-8 sequence between invalid lead/trail bytes.
            valid = [ord(c) for c in text if not c.isascii() and c != "\ufffd"]
            ambiguous = len(valid) == 1 and valid[0] < 0x800 and text.count("\ufffd") >= 2
            lines.append(text if valid and not ambiguous else native)
    return "".join(lines)


def bash(command: str, cwd: Any, stdout: Any, env: dict[str, str] | None = None, *,
         input_data: bytes = b"", stderr: Any = subprocess.STDOUT) -> subprocess.Popen:
    shell = shell_path()
    if not shell:
        raise FileNotFoundError("Install Git for Windows or set FREEHAND_BASH to the full path of bash.exe."
                                if os.name == "nt" else "No bash or sh on PATH")
    if os.name == "nt":
        env = dict(os.environ if env is None else env)
        keys = {key.upper(): key for key in env}
        for key, value in (("CHERE_INVOKING", "1"), ("MSYS2_PATH_TYPE", "inherit"),
                           ("LANG", "C.UTF-8"), ("PYTHONUTF8", "1")):
            if key not in keys:
                env[key] = value
        # Git for Windows' bin/bash sets up the tool paths even without a login. Read personal login
        # files every time they exist, including when the user adds one in the middle of a session.
        home = Path(env.get(keys.get("HOME", "")) or env.get(keys.get("USERPROFILE", "")) or Path.home())
        profiles = (".bash_profile", ".bash_login", ".profile", ".bashrc")
        login = bool(os.environ.get("FREEHAND_BASH") or Path(shell).parent.parent.name.lower() == "usr"
                     or any((home / name).is_file() for name in profiles))
        shim = bash_path(Path(__file__).resolve().parent / "bin")
        # MSYS reparses backslashes and can silently truncate a long argument at ~8K. A private, delete-on-close
        # handle transports the bytes instead. Keep stdin empty for commands and $0/line numbers as in bash -c.
        # Ordinary tools such as rg check the type of stdin. Hooks get only the JSON tail, never the command.
        bootstrap = ('if ! type -P python3 >/dev/null || [[ $(type -P python3) == */WindowsApps/* ]]; then '
                     'export PATH="$1:$PATH"; fi; shift; IFS= read -r -d "" _fh_command <&9 || :; '
                     'exec 0' + ('< <(cat <&9)' if input_data else '</dev/null') + ' 9<&-; eval "$_fh_command"')
        # A profile may read stdin. Reserve a descriptor before starting the login shell and leave stdin at EOF.
        if login:
            argv = [shell, "-c", 'exec "$BASH" -lc "$1" bash "$2" 9<&0 </dev/null', "bash", bootstrap, shim]
        else:
            argv = [shell, "-c", "exec 9<&0 </dev/null; " + bootstrap, "bash", shim]
        if "\0" in command:
            raise ValueError("embedded null byte")
        with tempfile.TemporaryFile() as script:
            script.write(command.replace("\r\n", "\n").encode("utf-8"))
            if input_data:
                # A hook's JSON body follows a NUL delimiter, never part of the command being evaluated.
                script.write(b"\0" + input_data)
            script.seek(0)
            return launch(argv, cwd=cwd, stdout=stdout, stderr=stderr, stdin=script, env=winprocess.spelling(env))
    return launch([shell, "-lc", command], cwd=cwd, stdout=stdout, stderr=subprocess.STDOUT,
                  stdin=subprocess.DEVNULL, env=env)
