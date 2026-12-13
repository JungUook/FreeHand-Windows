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
import threading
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
    found = which("git.exe")
    if found:
        return found
    installed = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/cmd/git.exe"
    return str(installed) if installed.is_file() else "git"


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


_login_cache: dict[tuple[Any, ...], dict[str, str]] = {}
_login_lock = threading.Lock()


def _bash_home(env: dict[str, str]) -> Path:
    if env.get("HOME"):
        return Path(env["HOME"])
    drive = env.get("HOMEDRIVE", "") + env.get("HOMEPATH", "")
    if drive and Path(drive).is_absolute() and Path(drive).is_dir():
        return Path(drive)
    return Path(env.get("USERPROFILE") or Path.home())


def _profile_stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        info = path.stat()
        return info.st_ino, info.st_size, info.st_mtime_ns
    except FileNotFoundError:
        return None


def _bash_env(shell: str, cwd: Any, env: dict[str, str]) -> dict[str, str]:
    """Run the user's login files independently of command stdin. Reuse only matching exported environments."""
    home = _bash_home({k.upper(): v for k, v in env.items()})
    profiles = (".bash_profile", ".bash_login", ".profile", ".bashrc")
    stamps = tuple(_profile_stamp(home / name) for name in profiles)
    if not (any(stamps) or os.environ.get("FREEHAND_BASH") or Path(shell).parent.parent.name.lower() == "usr"):
        return env
    # Include the caller's filtered environment: a restrictive command must never inherit another session's exports.
    key = (shell, str(home), str(cwd or Path.cwd()), stamps, tuple(sorted(env.items())))
    with _login_lock:
        if key in _login_cache:
            return _login_cache[key].copy()
        # Keep profile output out of the environment and do not expose the session's command to profile fd changes.
        # MSYS may spell the home as /tmp/... and share a different /tmp mount with another shell
        # on the next launch. Resolve the three paths in the shell that produced them, before caching.
        probe = (r'_fh_paths=$(/usr/bin/cygpath -aw -- "${HOME:-.}" "${TEMP:-.}" "${TMP:-.}") || exit 125; '
                 r'builtin printf "\0FH-EXPORTS\0%s\0" "$_fh_paths"; exec /usr/bin/env -0')
        proc = launch([shell, "-lc", probe, "bash"], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            data = proc.communicate(timeout=15)[0]
        except BaseException as exc:
            kill_group(proc)
            proc.wait()
            if isinstance(exc, subprocess.TimeoutExpired):
                raise OSError("Timed out loading the Git Bash login environment.") from None
            raise
        marker, payload = data.partition(b"\0FH-EXPORTS\0")[1:]
        paths, _, fields = payload.partition(b"\0")
        native = paths.decode("utf-8", "replace").splitlines()
        if proc.returncode or not marker or len(native) != 3 or not fields.endswith(b"\0"):
            raise OSError("Git Bash could not load the login environment. Check the shell profile.")
        exported = {}
        for item in fields.split(b"\0"):
            name, sep, value = item.decode("utf-8", "replace").partition("=")
            if sep and name and name not in {"PWD", "OLDPWD", "SHLVL", "_", winprocess.DAEMON_JOB}:
                exported[name] = value
        for name, path in zip(("HOME", "TEMP", "TMP"), native):
            if exported.get(name):
                exported[name] = path
        # A native Windows process requires a semicolon PATH. Restore the shell's colon PATH inside Bash.
        exported["_FH_LOGIN_PATH"] = exported.get("PATH", "")
        exported["PATH"] = env.get("PATH", "")
        if len(_login_cache) >= 8:
            _login_cache.pop(next(iter(_login_cache)))
        _login_cache[key] = exported
        return exported.copy()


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
        env.pop("_FH_LOGIN_PATH", None)
        env = _bash_env(shell, cwd, winprocess.spelling(env))
        shim = bash_path(Path(__file__).resolve().parent / "bin")
        # A short read of the NUL-terminated command must never report an empty command as success.
        bootstrap = ('if [[ -v _FH_LOGIN_PATH ]]; then export PATH="$_FH_LOGIN_PATH"; unset _FH_LOGIN_PATH; fi; '
                     'if ! type -P python3 >/dev/null || [[ $(type -P python3) == */WindowsApps/* ]]; then '
                     'export PATH="$1:$PATH"; fi; shift; IFS= read -r -d "" _fh_command || exit 125; ')
        # Git Bash can reopen a here-string through /dev/stdin. A process substitution pipe is not reopenable.
        if input_data:
            # Bash read issues a syscall per byte on MSYS. Read the single JSON record in bulk, even for 1 MB.
            bootstrap += ('_fh_json=$(/usr/bin/cat) || exit 125; '
                          'exec 0<<<"$_fh_json" || exit 125; unset _fh_json; ')
        else:
            bootstrap += 'exec 0</dev/null || exit 125; '
        argv = [shell, "-c", bootstrap + 'eval "$_fh_command"', "bash", shim]
        if "\0" in command or b"\0" in input_data:
            raise ValueError("embedded null byte")
        with tempfile.TemporaryFile() as script:
            script.write(command.replace("\r\n", "\n").encode("utf-8") + b"\0")
            if input_data:
                script.write(input_data)
            script.seek(0)
            return launch(argv, cwd=cwd, stdout=stdout, stderr=stderr, stdin=script, env=env)
    return launch([shell, "-lc", command], cwd=cwd, stdout=stdout, stderr=subprocess.STDOUT,
                  stdin=subprocess.DEVNULL, env=env)
