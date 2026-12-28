"""Native Windows checks. All model traffic stays on a scripted loopback endpoint."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from fakes import FakeResponses, call, say
from freehand import inputs, session, workbench
from freehand.runtime import shellenv
from freehand.snapshots import Snapshots

pytestmark = pytest.mark.skipif(os.name != "nt", reason="native Windows behavior")


def test_git_bash_unicode_script_and_workdir(tmp_path):
    work = tmp_path / "한글 작업 공간"
    work.mkdir()
    assert Path(shellenv.shell_path()).parent.name.lower() != "system32"
    command = "#" + ("글" * 34000) + "\r\npython3 -c \"print('테스트')\" > '출력 값.txt'\r\ncat '출력 값.txt'"
    assert inputs.run_shell(command, work) == (0, "테스트\n")
    assert (work / "출력 값.txt").is_file()


def test_cancel_kills_background_descendants(tmp_path):
    from repl_driver import wait_until
    beat = tmp_path / "heartbeat"
    command = "(for i in {1..50}; do echo x >> heartbeat; sleep .2; done) & wait"
    proc = shellenv.bash(command, tmp_path, subprocess.PIPE)
    try:
        wait_until(lambda: beat.exists() and beat.stat().st_size >= 4)
    finally:
        inputs.stop_shell(proc)
    assert proc.poll() is not None
    size = beat.stat().st_size
    time.sleep(1)
    assert size == beat.stat().st_size


def test_private_data_and_line_endings(tmp_path, isolated_home):
    directory = session.create(tmp_path, interactive=True)
    notes = tmp_path / "파일.txt"
    notes.write_bytes(b"one\r\ntwo\n")
    snaps = Snapshots(directory, tmp_path)
    commit = snaps.checkpoint("test")
    assert commit
    assert snaps._git("ls-tree", "-r", "--name-only", commit).splitlines() == [notes.name]
    assert subprocess.check_output(["git", f"--git-dir={snaps.git_dir}", "show", f"{commit}:{notes.name}"]) \
        == notes.read_bytes()
    assert session.trash(directory).is_dir() and not directory.exists()


def test_session_replacement_while_another_window_reads(tmp_path):
    import json
    import threading
    path = tmp_path / "세션.json"
    session._atomic_write_json(path, ["old"])
    with path.open("rb") as reader:
        release = threading.Timer(2, reader.close)
        release.start()
        try:
            session._atomic_write_json(path, ["new"])
        finally:
            release.join()
    assert json.loads(path.read_bytes()) == ["new"]
    assert list(tmp_path.iterdir()) == [path]


def test_native_paths_and_editor_quoting(monkeypatch):
    from freehand.tui import editor_command
    from freehand.windows_tools import native_path
    assert native_path("/e/폴더/file.txt") == "e:/폴더/file.txt"
    assert native_path("/C:/Users/me/file.md") == "C:/Users/me/file.md"
    argv, _ = workbench.parse_mcp(r'"C:\App Files\server.exe" C:\code\server.py "a b"', "")
    assert argv == [r"C:\App Files\server.exe", r"C:\code\server.py", "a b"]
    monkeypatch.setenv("VISUAL", r'"C:\App Files\editor.exe" --wait')
    assert editor_command("a b", "") == [r"C:\App Files\editor.exe", "--wait", "a b"]


def test_native_cli_through_conpty(tmp_path):
    from winpty import PtyProcess
    work = tmp_path / "프로젝트"
    work.mkdir()
    srv = FakeResponses([[call("bash", 1, command="printf done > output.txt")], [say("Windows-OK")]])
    session.write_settings({"api_base": srv.url, "api_key_env": "OFFLINE_MODEL", "theme": "dark",
                            "model": "offline", "session_titles": "off"})
    session.set_trust(work, True)
    exe = os.environ.get("FREEHAND_TEST_CLI")
    argv = [exe] if exe else [sys.executable, "-m", "freehand"]
    term = PtyProcess.spawn(argv, cwd=str(work), env=dict(os.environ, OFFLINE_MODEL="offline"))
    term.fileobj.settimeout(.2)

    def wait_for(needle):
        end = time.monotonic() + 20
        text = ""
        while time.monotonic() < end:
            try:
                part = term.read(32768)
            except TimeoutError:
                continue
            except EOFError:
                break
            text += part
            if "\x1b[6n" in part:
                term.write("\x1b[1;1R")
            if needle in text:
                return
        pytest.fail(f"Did not see {needle!r} in ConPTY (process alive: {term.isalive()})")

    try:
        wait_for("Ask anything")
        term.write("hello\r")
        wait_for("Windows-OK")
        assert (work / "output.txt").read_text() == "done"
        term.write("/quit\r")
        wait_for("Session saved")
        from repl_driver import wait_until
        wait_until(lambda: not term.isalive(), what="the terminal to finish saving the session")
        assert term.wait() == 0
    finally:
        term.close(force=True)
        srv.close()


def test_private_home_acl(isolated_home):
    from freehand.runtime import auth
    from platform_files import grant_users
    grant_users(isolated_home.parent)
    assert not auth.fcntl.private_access(isolated_home.parent, writes_only=True)
    assert auth.home() == isolated_home
    script = ("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
              "$acl = [IO.Directory]::GetAccessControl($env:FREEHAND_HOME); "
              "$acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]) | "
              "ForEach-Object { $_.IdentityReference.Value }")
    output = subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script])
    user, *grants = output.decode("ascii").splitlines()
    assert set(grants) == {user, "S-1-3-4", "S-1-5-18", "S-1-5-32-544"}


def test_cli_json_resume_and_export(tmp_path):
    import json
    work = tmp_path / "한글 경로"
    work.mkdir()
    exe = os.environ.get("FREEHAND_TEST_CLI")
    argv = [exe] if exe else [sys.executable, "-m", "freehand"]
    payload = "한글" * 6000 + r"\\test"
    command = f"cat > result.txt <<'EOF'\n{payload}\nEOF\nenv python3 -c 'print(42)' >> result.txt"
    srv = FakeResponses([[call("bash", 1, command=command)], [say("첫 응답")], [say("두 번째")]])
    session.write_settings({"api_base": srv.url, "api_key_env": "OFFLINE_MODEL",
                            "model": "offline", "session_titles": "off"})

    def run(*args):
        env = dict(os.environ, OFFLINE_MODEL="offline")
        env.pop("PYTHONUTF8", None)
        result = subprocess.run([*argv, *args], cwd=work, env=env, capture_output=True, timeout=45)
        assert result.returncode == 0
        return result.stdout.decode("utf-8")

    try:
        output = run("--json", "-p", "첫 번째")
        assert json.loads(output.splitlines()[-1])["type"] == "result"
        assert "첫 응답" in output
        assert (work / "result.txt").read_text(encoding="utf-8").strip() == payload + "\n42"
        assert "두 번째" in run("-c", "-p", "다음")
        sessions = session.for_cwd(work, interactive_only=False)
        assert len(sessions) == 1
        run("sessions", "export", sessions[0]["id"], "-o", "결과.html")
        html = (work / "결과.html").read_text(encoding="utf-8")
        assert "첫 응답" in html and "두 번째" in html
    finally:
        srv.close()


@pytest.mark.parametrize("length", [8150, 8250, 12000, 20000, 31000, 40000])
def test_command_survives_msys_argument_limits(tmp_path, length):
    data = "a" * length
    rc, text = inputs.run_shell("printf '%s' '" + data + "'", tmp_path, max_chars=50000)
    assert rc == 0 and text == data


def test_heredoc_and_concurrent_shells(tmp_path, monkeypatch):
    import tempfile
    from concurrent.futures import ThreadPoolExecutor
    temp = tmp_path / "임시 폴더"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))

    def write(n):
        text = "한글" * 6000 + str(n)
        assert inputs.run_shell(f"cat > {n} <<'EOF'\n{text}\nEOF", tmp_path) == (0, "")
        assert (tmp_path / str(n)).read_bytes() == (text + "\n").encode()

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(write, range(3)))
    assert not list(temp.iterdir())


@pytest.mark.parametrize("command", [
    r"printf '%s\n' 'a\\b'",
    r"sed 's/\\/\//g' <<< 'a\b\c'",
    r"grep -c 'foo\\.bar' <<< 'foo\.bar'",
    r"""python -c 'import re; print(re.sub(r"\\.", "!", "a.b"))'""",
    r"""printf '%s\n' 'json: {"k": "v\\n"}'""",
    r"""echo 'x' | awk '{ print "a\\tb" }'""",
])
def test_script_and_command_have_identical_quoting(tmp_path, command):
    script = tmp_path / "reference.sh"
    script.write_bytes(command.encode())
    result = subprocess.run([shellenv.shell_path(), script.as_posix()], cwd=tmp_path, capture_output=True, check=True)
    assert inputs.run_shell(command, tmp_path) == (0, result.stdout.decode().replace("\r\n", "\n"))


def test_indirect_python3_even_when_a_store_alias_is_first(tmp_path, monkeypatch):
    stub = tmp_path / "WindowsApps"
    stub.mkdir()
    (stub / "python3").write_bytes(b"#!/bin/sh\nexit 49\n")
    monkeypatch.setenv("PATH", os.pathsep.join([str(stub), str(Path(sys.executable).parent), os.environ["PATH"]]))
    script = tmp_path / "indirect"
    script.write_bytes(b"#!/usr/bin/env python3\nprint(42)\n")
    command = """set -e
python3 -c 'print(42)'
env python3 -c 'print(42)'
echo x | xargs -I{} python3 -c 'print(42)'
bash -c "python3 -c 'print(42)'"
./indirect"""
    assert inputs.run_shell(command, tmp_path) == (0, "42\n" * 5)


def test_git_bash_context_login_and_diagnostics(tmp_path, monkeypatch):
    monkeypatch.delenv("SHELL", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    intro = session.environment(tmp_path)
    assert "shell: Git Bash" in intro and "python" in intro
    assert "cwd: /" in intro and "\\" not in intro.splitlines()[0]
    assert inputs.run_shell("echo $0; if read x; then exit 1; fi", tmp_path) == (0, "bash\n")
    (tmp_path / ".bash_profile").write_bytes(b"read -r unused\nexport FHPROFILE=loaded\n")
    cmd = "echo first\necho $FHPROFILE\n#" + "가" * 150000 + "\necho last"
    assert inputs.run_shell(cmd, tmp_path) == (0, "first\nloaded\nlast\n")
    rc, out = inputs.run_shell(":\nno_such_freehand_command", tmp_path)
    assert rc == 127 and "line 2:" in out and ".sh" not in out


def test_shell_policy_preserves_windows_roots_and_does_not_mutate(tmp_path):
    keys = "APPDATA LOCALAPPDATA PROGRAMDATA PROGRAMFILES HOMEDRIVE HOMEPATH SYSTEMDRIVE".split()
    core = shellenv.filter_env(dict(os.environ, UNRELATED_VALUE="test"), {"inherit": "core"})
    assert "UNRELATED_VALUE" not in core
    assert all(core.get(key) == os.environ.get(key) for key in keys)
    before = core.copy()
    assert shellenv.bash("true", tmp_path, subprocess.PIPE, core).wait(10) == 0
    assert core == before
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
    shellenv.kill_group(proc)
    assert proc.wait(5) != 0


def test_console_read_preserves_every_utf8_character_across_read_boundaries(tmp_path):
    from freehand import windows_terminal as win
    # A fixed byte stream makes reads split both three- and four-byte characters independent of pipe timing.
    text = "가🍊" * 10000
    path = tmp_path / "output"
    path.write_bytes(text.encode())
    console = object.__new__(win.Console)
    console.reader = os.open(path, os.O_RDONLY | os.O_BINARY)
    received = []
    console.read(received.append)
    assert "".join(received) == text


def test_console_decodes_split_characters(tmp_path, monkeypatch):
    from freehand import terminals
    from repl_driver import wait_until
    monkeypatch.delenv("FREEHAND_TERMINAL", raising=False)
    term = terminals.Terminal(tmp_path, "check")
    try:
        term.write("echo ready-$((40+2))\n")
        wait_until(lambda: "ready-42" in term.read()["output"])
        # Python 3.10's Windows console writer corrupts a single 180 KB write before ConPTY sees it.
        script = "for _ in range(10): print(chr(44032)*6000, end='', flush=True)"
        term.write(f"""'{Path(sys.executable).as_posix()}' -c "{script}" && echo end-$((6*7))\n""")
        wait_until(lambda: "end-42" in term.read()["output"], timeout=40)
        text = term.read()["output"]
        # ConPTY may repaint rows when scrolling, but must not lose or corrupt their contents.
        assert "\ufffd" not in text and text.count("가") >= 60000
    finally:
        term.close()
    wait_until(lambda: term.process.poll() is not None)


def test_terminal_full_pipe_has_a_deadline_and_can_resume():
    import _winapi
    import msvcrt
    import threading
    from freehand import terminals, windows_terminal as win
    terminal = object.__new__(terminals.Terminal)
    console = terminal.process = object.__new__(win.Console)
    console.exit, console.lock = None, threading.Lock()
    reader, console.writer = os.pipe()
    # If a regression blocks a synchronous write, release this fixture rather than hanging the suite.
    with os.fdopen(reader, "rb", buffering=0) as pipe:
        release = threading.Timer(6, pipe.close)
        release.start()
        try:
            win.nonblocking_input(console.writer)
            start = time.monotonic()
            with pytest.raises(ValueError, match="blocked"):
                terminal.write("x" * 65536)
                terminal.write("x" * 65536)
            assert 1.8 < time.monotonic() - start < 5
            available = _winapi.PeekNamedPipe(msvcrt.get_osfhandle(reader))[0]
            assert available > 0 and pipe.read(available) == b"x" * available
            terminal.write("text\r\n")
            assert _winapi.PeekNamedPipe(msvcrt.get_osfhandle(reader))[0] == 5
            assert pipe.read(10) == b"text\r"
        finally:
            release.cancel()
            release.join()
            os.close(console.writer)


def test_console_decodes_at_every_byte_boundary(monkeypatch):
    from freehand import windows_terminal as win
    from types import SimpleNamespace
    message = "a가나다🍊" * 500
    chunks = iter(bytes([b]) for b in message.encode())
    monkeypatch.setattr(win, "os", SimpleNamespace(read=lambda *_: next(chunks, b""), close=lambda _: None))
    output = []
    win.Console.read(SimpleNamespace(reader=0), output.append)
    assert "".join(output) == message


def test_accepted_socket_waits_for_delayed_data(tmp_path):
    from freehand.local_socket import LocalSocket
    import threading
    import tempfile
    # Use the same short parent as the broker. sockaddr_un allows only 107 UTF-8 bytes.
    directory = tempfile.TemporaryDirectory(prefix="fh-")
    path = str(Path(directory.name) / "t.sock")
    with LocalSocket() as listener, LocalSocket() as client:
        listener.bind(path)
        listener.listen(1)
        listener.settimeout(2)
        client.connect(path)
        peer, _ = listener.accept()
        with peer:
            assert peer.gettimeout() is None
            sender = threading.Timer(.12, client.sendall, args=(b"ok",))
            sender.start()
            try:
                assert peer.recv(2) == b"ok"
            finally:
                sender.join()
    directory.cleanup()


def test_flock_repetition_conversion_and_contention(tmp_path):
    from freehand.runtime import filelock as fl
    path = tmp_path / "lock"
    with path.open("a+") as a, path.open("a+") as b:
        for mode in (fl.LOCK_SH, fl.LOCK_SH, fl.LOCK_EX, fl.LOCK_EX):
            fl.flock(a, mode | fl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            fl.flock(b, fl.LOCK_SH | fl.LOCK_NB)
        fl.flock(a, fl.LOCK_SH)
        fl.flock(b, fl.LOCK_SH | fl.LOCK_NB)
        fl.flock(a, fl.LOCK_UN)
        fl.flock(a, fl.LOCK_UN)
        with pytest.raises(BlockingIOError):
            fl.flock(a, fl.LOCK_EX | fl.LOCK_NB)


def test_failed_save_keeps_original_and_removes_staging(tmp_path, monkeypatch):
    from freehand.runtime import filelock
    dest = tmp_path / "record.json"
    dest.write_text("old")
    ticks = iter([0, 6])
    from types import SimpleNamespace
    monkeypatch.setattr(filelock, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    with dest.open("rb"), pytest.raises(PermissionError):
        session._atomic_write_json(dest, ["new"])
    assert dest.read_text() == "old" and list(tmp_path.iterdir()) == [dest]


def test_tool_lookup_skips_current_directory(tmp_path, monkeypatch):
    from freehand import snapshots, cli, tui, windows_tools
    import shutil
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATH", f".;{tmp_path};relative;{os.environ['PATH']}")
    system = Path(os.environ["SystemRoot"]) / "System32"
    for name in ("git.exe", "bash.exe", "clip.exe", "node.exe", "notepad.exe"):
        shutil.copyfile(system / "whoami.exe", tmp_path / name)
        assert shellenv.which(name) != str(tmp_path / name)
    assert Path(shellenv.git_executable()).is_absolute()
    for git in (session.GIT, snapshots.GIT):
        assert Path(git[0]).is_absolute() and Path(git[0]).parent != tmp_path
    assert Path(shellenv.shell_path()).parent != tmp_path
    run = subprocess.run
    calls = []

    def check(args, **kw):
        exe = Path(args[0])
        assert exe.is_absolute() and exe.parent != tmp_path
        calls.append(exe)
        return run(args, **kw)

    monkeypatch.setattr(subprocess, "run", check)
    for key in ("SSH_CONNECTION", "VISUAL", "EDITOR"):
        monkeypatch.delenv(key, raising=False)
    session.set_trust(tmp_path, True)
    assert session.trust(tmp_path) and session.project_key(tmp_path) == str(tmp_path.resolve())
    assert "git.exe" in inputs.FileIndex(tmp_path).list()
    cli.cmd_doctor(None)
    assert Snapshots(session.create(tmp_path, interactive=True), tmp_path).checkpoint("local tools")
    copied = []
    monkeypatch.setattr(windows_tools, "copy_unicode", copied.append)
    for text in ("변경사항", "완료!", "✓"):
        tui.copy_to_clipboard(text, None)
    assert copied == ["변경사항", "완료!", "✓"]
    assert Path(tui.editor_command("file.txt", "")[0]) == system / "notepad.exe"
    assert Path(session.GIT[0]) in calls


@pytest.mark.parametrize("raw", [r"\\host\share\image.png", r"/\host\share\image.png", r"\/host/share/image.png",
                                 r"file:///\host\share\image.png", "/%5Chost%5Cshare%5Cimage.png",
                                 "file://host/share/image.png", "//host/share/image.png",
                                 r"\\?\UNC\host\share\image.png", r"\\.\C:\image.png"])
def test_remote_paths_rejected_before_filesystem_access(tmp_path, monkeypatch, raw):
    from types import SimpleNamespace
    from freehand import control, server
    controller = SimpleNamespace(agent=SimpleNamespace(cfg={}), cwd=tmp_path, dir=tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("path reached the filesystem")

    with monkeypatch.context() as mp:
        for method in ("resolve", "stat", "is_file"):
            mp.setattr(Path, method, forbidden)
        with pytest.raises(server.ApiError):
            server.linked_file(controller, raw)
        with pytest.raises(server.ApiError):
            control.Controller.image_file(controller, raw)
        if not raw.startswith("file:") and "%" not in raw:
            with pytest.raises(workbench.WorkbenchError):
                workbench.inside(tmp_path, raw)
            with pytest.raises(server.ApiError):
                server.Hub.folder(controller, raw)


def test_session_query_retries_a_sharing_violation(tmp_path, monkeypatch):
    from test_server import Client
    client = Client(tmp_path)
    try:
        session.set_trust(tmp_path, True)
        sid = client.request("/api/sessions", {})[1]["id"]
        original = Path.read_text
        blocked = {"session.json", "meta.json", "messages.json"}

        def busy_once(path, *args, **kwargs):
            if path.name in blocked:
                blocked.remove(path.name)
                raise PermissionError(13, "Permission denied")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", busy_once)
        status, response = client.request("/api/sessions/" + sid)
        assert not blocked and status == 200 and response["state"]["id"] == sid
    finally:
        client.close()


def test_failed_turn_save_returns_to_idle(tmp_path, monkeypatch):
    from freehand.runtime import filelock
    from test_server import Client, wait_until
    client = Client(tmp_path)
    srv = FakeResponses([[say("answer")]])
    try:
        session.save_setting("api_base", srv.url)
        session.set_trust(tmp_path, True)
        sid = client.request("/api/sessions", {})[1]["id"]
        seen = []
        client.events(sid, seen)
        replace = filelock.replace

        def refused(source, target):
            if target.name == "transcript.json":
                raise PermissionError("save failed")
            return replace(source, target)

        monkeypatch.setattr(filelock, "replace", refused)
        assert client.request(f"/api/sessions/{sid}/message", {"text": "hello"})[0] == 200
        wait_until(lambda: any(event["type"] == "idle" for event in seen))
        assert seen[-2]["status"] == "error" and "save failed" in seen[-2]["summary"]
        assert not seen[-1]["state"]["busy"]
    finally:
        srv.close()
        client.close()


def test_overridden_home_does_not_create_default(tmp_path, monkeypatch):
    from freehand.runtime import auth
    profile = tmp_path / "unused profile"
    profile.mkdir()
    monkeypatch.setenv("USERPROFILE", str(profile))
    alternate = tmp_path / "alternate"
    monkeypatch.setenv("FREEHAND_HOME", str(alternate))
    assert auth.home() == alternate
    assert session.create(tmp_path, interactive=True).is_relative_to(alternate)
    assert not (profile / ".freehand").exists()


def test_explicit_usr_bin_bash_gets_standard_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    shell = Path(shellenv.shell_path())
    real = shell.parent.parent / "usr/bin/bash.exe"
    monkeypatch.setenv("FREEHAND_BASH", str(real if real.is_file() else shell))
    command = "set -e; command -v ls grep head >/dev/null; echo works | head -1"
    assert inputs.run_shell(command, tmp_path) == (0, "works\n")


def test_oem_and_bash_output_for_commands_and_hooks(tmp_path):
    from freehand import hooks
    from freehand.runtime.agent import Agent
    word = "한글"
    line = word.encode("oem", "replace")
    native = line.decode("oem", "replace")
    assert shellenv.decode_output("안녕\n".encode() + line) == "안녕\n" + native
    if native == word:
        command = "echo 한글; cmd //c 'echo 한글'"
        assert inputs.run_shell(command, tmp_path) == (0, "한글\n한글\n")
        agent = Agent(tmp_path / "session")
        agent.cfg["workdir"] = str(tmp_path)
        agent.log_to_stderr = False
        assert "한글\n한글\n" in agent.tool_bash({"command": command}, 1)
    import io
    assert hooks._hook_reason(io.BytesIO(line), io.BytesIO()) == native


def test_hook_body_and_refusal_survive_login(tmp_path, monkeypatch):
    from freehand import hooks
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".bash_profile").write_bytes(b"read -r unused\nexport NOTE=loaded\n")
    hook = tmp_path / "check.sh"
    hook.write_bytes(b'#!/bin/sh\ncat > payload.json\nprintf "%s" "$NOTE" >&2\nexit 1\n')
    session.save_setting("hooks", {"pre_bash": ["~/check.sh"]})
    text = "한글 \\ ' " * 3000
    assert hooks.run_event("pre_bash", {"command": text}, cwd=tmp_path, blocking=True) == "loaded"
    import json
    assert json.loads((tmp_path / "payload.json").read_bytes()) == {"command": text, "event": "pre_bash"}
    session.save_setting("hooks", {"pre_bash": ["exit 9"]})
    assert hooks.run_event("pre_bash", {}, cwd=tmp_path, blocking=True) == "hook exited with status 9"


def test_native_variable_spelling_and_override_policy(tmp_path):
    from freehand.runtime import winprocess
    env = shellenv.filter_env({"Path": "a", "ProgramData": "b", "other": "c"},
                              {"inherit": "core", "set": {"PATH": "changed"}})
    assert env == {"ProgramData": "b", "PATH": "changed"}
    assert winprocess.spelling({"PROGRAMDATA": "b"}) == {"ProgramData": "b"}
    assert inputs.run_shell('test -n "$ProgramData"', tmp_path)[0] == 0


def test_busy_trash_never_copies_or_reports_deletion(tmp_path, isolated_home):
    from test_server import Client
    from freehand import server
    client = Client(tmp_path)
    try:
        session.set_trust(tmp_path, True)
        sid = client.request("/api/sessions", {})[1]["id"]
        controller = client.hub.controller(sid)
        seen = []
        controller.emit = seen.append
        original = controller.dir
        with (original / "held.txt").open("wb"):
            with pytest.raises(server.ApiError) as exc:
                client.hub.remove(sid)
            assert exc.value.status == 409
            assert not seen and not controller.closed and client.hub.controller(sid) is controller
            assert (original / "session.json").exists() and not (original / session.TRASHED_AT).exists()
            assert not (isolated_home / "trash" / sid).exists()
        client.hub.remove(sid)
        assert seen == [{"type": "deleted"}] and not original.exists()
    finally:
        client.close()


def test_daemon_start_survives_command_cancel(tmp_path):
    from repl_driver import wait_until
    script = tmp_path / "start.py"
    script.write_bytes(b"""from freehand.mcp import start_daemon
import sys
start_daemon([sys.executable, '-c', "from pathlib import Path; import time; Path('ready').touch(); "
              "time.sleep(1); Path('finished').touch()"])
""")
    command = f"'{Path(sys.executable).as_posix()}' start.py; sleep 15"
    proc = shellenv.bash(command, tmp_path, subprocess.DEVNULL)
    try:
        wait_until(lambda: (tmp_path / "ready").exists(), timeout=10)
    finally:
        inputs.stop_shell(proc)
    wait_until(lambda: (tmp_path / "finished").exists(), timeout=5)


def test_daemon_retries_when_outer_job_denies_breakaway(monkeypatch):
    from freehand import mcp
    attempts = []

    def spawn(argv, creationflags, **kwargs):
        attempts.append(creationflags)
        if len(attempts) == 1:
            raise PermissionError(13, "Access denied", None, 5)

    monkeypatch.setattr(subprocess, "Popen", spawn)
    mcp.start_daemon(["server"])
    assert attempts == [subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB,
                        subprocess.CREATE_NO_WINDOW]


def test_native_mcp_arguments_and_pairs():
    command = r'python scripts\server.py "a b"'
    pairs = r'VAULT=C:\Users\me\vault CONFIG="C:\some folder\file"'
    assert workbench.parse_mcp(command, pairs) == (
        ["python", r"scripts\server.py", "a b"], {"VAULT": r"C:\Users\me\vault", "CONFIG": r"C:\some folder\file"})


def test_session_spelling_and_both_file_pickers(tmp_path, monkeypatch, capsys):
    from freehand import cli, server
    root = tmp_path / "CaseProject"
    (root / "src").mkdir(parents=True)
    (root / "src" / "match.py").touch()
    d = session.create(root, interactive=True)
    session._atomic_write_json(d / "messages.json", [{"time": time.time(), "text": "hello"}])
    session.set_trust(root, True)
    alias = Path(str(root).swapcase())
    assert session.for_cwd(alias)[0]["id"] == d.name
    assert session.trust(alias)
    monkeypatch.chdir(alias)
    cli.main(["sessions"])
    assert d.name in capsys.readouterr().out
    assert inputs.FileIndex(alias).matches(r"src\match") == ["src/match.py"]
    assert server.Hub(alias).files(alias, r"src\match") == ["src/match.py"]


def test_doctor_to_null_without_utf8_mode(tmp_path):
    env = dict(os.environ)
    env.pop("PYTHONIOENCODING", None)
    env.pop("PYTHONUTF8", None)
    result = subprocess.run([sys.executable, "-X", "utf8=0", "-m", "freehand", "doctor"], cwd=tmp_path,
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
    assert result.returncode in (0, 1) and b"Traceback" not in result.stderr


def test_private_writes_in_an_existing_folder(tmp_path, isolated_home, capsys):
    from freehand import cli, windows_tools
    from freehand.runtime import auth
    isolated_home.mkdir(exist_ok=True)
    icacls = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
    subprocess.run([str(icacls), str(isolated_home), "/grant", "*S-1-5-32-545:(OI)(CI)(RX)"],
                   capture_output=True, check=True)
    auth.Store().save({})
    assert windows_tools.private_access(isolated_home) is False
    assert windows_tools.private_access(isolated_home / "auth.json") is True
    cli.main(["doctor"])
    assert "shared ACL" in capsys.readouterr().out


def test_unicode_clipboard_memory_and_fallback(monkeypatch):
    import ctypes
    from unittest.mock import MagicMock
    from freehand import tui, windows_tools
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    user = MagicMock()
    user.CreateWindowExW.return_value = 1
    user.SetClipboardData.return_value = 1
    dll = ctypes.WinDLL
    kernel = dll("kernel32")
    kernel.GlobalLock.restype = ctypes.c_void_p
    monkeypatch.setattr(windows_tools.ctypes, "WinDLL", lambda name, **kw: user if name == "user32" else kernel)
    for text in ("변경사항", "완료!", "✓"):
        tui.copy_to_clipboard(text, None)
        kind, memory = user.SetClipboardData.call_args.args
        try:
            ptr = kernel.GlobalLock(memory)
            try:
                assert kind == 13 and ctypes.wstring_at(ptr) == text
            finally:
                kernel.GlobalUnlock(memory)
        finally:
            kernel.GlobalFree(memory)
    user.OpenClipboard.return_value = False
    out = MagicMock()
    tui.copy_to_clipboard("a", out)
    out.write_raw.assert_called_once_with("\x1b]52;c;YQ==\x07")


def test_login_exports_cached_for_hooks_and_reloaded(tmp_path, monkeypatch):
    from freehand import hooks
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("FREEHAND_BASH", shellenv.shell_path())
    profile = tmp_path / ".bash_profile"
    profile.write_bytes(b'echo load >> "$HOME/count"\nexec 9>"$HOME/lock"\nexport EXAMPLE=first\n')
    assert inputs.run_shell('echo "$EXAMPLE"; exit 3', tmp_path) == (3, "first\n")
    session.save_setting("hooks", {"pre_bash": ['test "$EXAMPLE" = first']})
    assert hooks.run_event("pre_bash", {}, cwd=tmp_path, blocking=True) is None
    assert (tmp_path / "count").read_text().splitlines() == ["load"]
    profile.write_bytes(b'echo load >> "$HOME/count"\nexport EXAMPLE=second\n')
    assert inputs.run_shell('echo "$EXAMPLE"', tmp_path) == (0, "second\n")
    assert (tmp_path / "count").read_text().splitlines() == ["load", "load"]


def test_login_home_drive_and_private_environment(tmp_path, monkeypatch):
    home = tmp_path / "drive"
    home.mkdir()
    (home / ".bash_profile").write_bytes(b'export SELECTED="drive-$TEST_SESSION"\n')
    (tmp_path / ".bash_profile").write_bytes(b'export SELECTED=profile\n')
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOMEDRIVE", home.drive)
    monkeypatch.setenv("HOMEPATH", str(home)[len(home.drive):])
    for value in ("one", "two"):
        monkeypatch.setenv("TEST_SESSION", value)
        assert inputs.run_shell('echo "$SELECTED"', tmp_path) == (0, f"drive-{value}\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert inputs.run_shell('echo "$SELECTED"', tmp_path) == (0, "profile\n")


def test_hook_dev_stdin_and_exe_argument(tmp_path):
    import json
    from freehand import hooks
    script = tmp_path / "guard.sh"
    script.write_bytes(b'#!/bin/sh\ncat /dev/stdin > event.json\n')
    cmd = f'"{script.as_posix()}" --tool C:/Windows/System32/whoami.exe'
    session.save_setting("hooks", {"pre_bash": [cmd]})
    for text in ("한글", "🍊" * 20000):
        assert hooks.run_event("pre_bash", {"command": text}, cwd=tmp_path, blocking=True) is None
        assert json.loads((tmp_path / "event.json").read_bytes()) == {"event": "pre_bash", "command": text}


def test_sessions_without_programfiles(tmp_path, isolated_home):
    env = {k: os.environ[k] for k in ("SystemRoot", "USERPROFILE", "TEMP", "TMP", "FREEHAND_HOME")}
    env.update(PATH=str(Path(env["SystemRoot"]) / "System32"), PYTHONPATH=str(Path(__file__).parents[1] / "src"))
    result = subprocess.run([sys.executable, "-m", "freehand", "sessions"], env=env, cwd=tmp_path,
                            capture_output=True, timeout=30)
    assert result.returncode == 0 and b"No sessions" in result.stdout


def test_distinct_case_sensitive_projects_do_not_share_trust(tmp_path, monkeypatch):
    from freehand import server
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "case"
    root.mkdir()
    exe = Path(os.environ["SystemRoot"]) / "System32/fsutil.exe"
    subprocess.run([exe, "file", "setCaseSensitiveInfo", root, "enable"], check=True, capture_output=True)
    first, second = root / "Repo", root / "repo"
    for path in (first, second):
        path.mkdir()
    assert not first.samefile(second)
    session.set_trust(first, True)
    assert session.trust(first) is True and session.trust(second) is None
    assert session.folder_key(first) != session.folder_key(second)
    hub = server.Hub(first)
    hub.list_project(str(second), True)
    assert {p["path"] for p in hub.projects(first)} == {str(first), str(second)}


@pytest.mark.parametrize("raw", [r"\??\UNC\nohost\share", "/??/UNC/nohost/share", r"\??\GLOBALROOT\Device",
                                 r"\??\Volume{123}\file", r"\rooted", "D:relative"])
def test_nt_namespace_refused_before_lookup(tmp_path, monkeypatch, raw):
    from freehand import server, windows_tools
    hub = server.Hub(tmp_path)
    assert windows_tools.remote(raw)

    def unexpected(*args, **kwargs):
        pytest.fail("invalid folder reached filesystem")

    with monkeypatch.context() as guard:
        guard.setattr(os.path, "realpath", unexpected)
        guard.setattr(Path, "stat", unexpected)
        with pytest.raises(server.ApiError):
            hub.folder(raw)
        with pytest.raises(workbench.WorkbenchError):
            hub.workbench.place({"folder": raw})
        assert session.folder_key(raw) == raw


def test_terminal_non_bmp_roundtrip_and_bundled_host(tmp_path, monkeypatch):
    import importlib.util
    from freehand import terminals, windows_terminal as win
    from repl_driver import wait_until
    package = Path(importlib.util.find_spec("winpty").origin).parent
    assert (package / "conpty.dll").is_file() and (package / "OpenConsole.exe").is_file()
    assert win._create_console.__name__ == "ConptyCreatePseudoConsole"
    monkeypatch.delenv("FREEHAND_TERMINAL", raising=False)
    term = terminals.Terminal(tmp_path, "emoji")
    try:
        term.write("echo ready-$((40+2))\n")
        wait_until(lambda: "ready-42" in term.read()["output"])
        term.write("printf 'in:%s\\n' 'A🍊B' | od -An -tx1 | tr -d ' \\n'; echo; echo done-$((40+2))\n")
        wait_until(lambda: "done-42" in term.read()["output"])
        assert "in:A🍊B\n".encode().hex() in term.read()["output"]
    finally:
        term.close()
    wait_until(lambda: term.process.poll() is not None)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert win._console_api()[0] is win.kernel.CreatePseudoConsole


def test_settings_and_models_retry_reader_sharing_errors(tmp_path, monkeypatch):
    from freehand import hooks
    from freehand.runtime import auth
    session.save_setting("hooks", {"pre_bash": ["exit 1"]})
    models = auth.home() / "models.json"
    models.write_bytes(b'{"models": {"example": 100}}')
    original = Path.read_text
    attempts = {}

    def read(path, *args, **kwargs):
        if path in (models, session.settings_path()):
            attempts[path] = attempts.get(path, 0) + 1
            if attempts[path] <= 2:
                raise PermissionError("replacing")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    assert hooks.configured("pre_bash")[0]["command"] == "exit 1"
    assert session.models_cache()["models"] == {"example": 100}
    assert min(attempts.values()) == 3
    with monkeypatch.context() as m:
        m.setattr(session.fcntl, "read_text", lambda path: (_ for _ in ()).throw(PermissionError()))
        assert session.models_cache()["models"] == {"example": 100}  # unchanged catalog is still cached
        models.write_bytes(b'{"models": {"new-model": 250}}')
        assert session.models_cache() == {}
        assert "could not load" in hooks.run_event("pre_bash", {}, cwd=tmp_path, blocking=True)
    assert session.models_cache()["models"] == {"new-model": 250}


def test_sidebar_unifies_existing_spellings_and_hidden_entries(tmp_path):
    from freehand import server
    project = tmp_path / "CaseProject"
    project.mkdir()
    alias = tmp_path / "caseproject"
    hub = server.Hub(project)
    for folder in (project, alias):
        directory = session.create(folder, interactive=True)
        info = json.loads((directory / "session.json").read_text(encoding="utf-8"))
        assert info["cwd"] == str(project)
        session._atomic_write_json(directory / "messages.json", [{"time": time.time(), "text": "hi"}])
    # Simulate an older session saved before path canonicalization.
    session._atomic_write_json(directory / "session.json",
                               {**info, "project": str(alias), "cwd": str(alias), "pinned": True})
    hub.list_project(str(alias), True)
    view = hub.overview(alias)
    assert len(view["projects"]) == len(view["pinned"]) == 1
    assert view["projects"][0]["count"] == len(view["sessions"]) == 2
    hub.list_project(str(alias), False)
    assert not hub.overview(None)["projects"] and not hub.overview(None)["pinned"]
    assert len(hub.overview(project)["sessions"]) == 2
    hub.list_project(str(project), True)
    assert len(hub.overview(None)["projects"]) == 1


@pytest.mark.parametrize("mode", ["timeout", "cancel"])
def test_command_cleanup_preserves_responsive_service(tmp_path, monkeypatch, mode):
    from freehand.runtime import winprocess
    from freehand.runtime.agent import Agent
    from repl_driver import wait_until
    (tmp_path / "start.py").write_bytes(b"""from freehand.mcp import start_daemon
import sys
start_daemon([sys.executable, 'worker.py'])
""")
    (tmp_path / "worker.py").write_bytes(b"""from pathlib import Path
import time
Path("ready").touch()
for _ in range(600):
    if Path("stop").exists():
        break
    if Path("ping").exists():
        Path("pong").touch()
    time.sleep(.05)
""")
    command = f'"{Path(sys.executable).as_posix()}" start.py; echo started; sleep 30'
    children = []
    launch = shellenv.bash

    def track(*args, **kwargs):
        children.append(launch(*args, **kwargs))
        return children[-1]

    monkeypatch.setattr(shellenv, "bash", track)
    try:
        if mode == "timeout":
            agent = Agent(tmp_path / "session")
            agent.log_to_stderr = False
            agent.cfg["workdir"] = str(tmp_path)
            result = agent.tool_bash({"command": command, "timeout_s": 6}, 1)
            assert "started" in result and "[killed after 6s timeout]" in result
        else:
            proc = shellenv.bash(command, tmp_path, subprocess.DEVNULL)
            wait_until(lambda: (tmp_path / "ready").exists(), timeout=15)
            shellenv.kill_group(proc)
        proc = children[0]
        proc.wait(timeout=3)
        services = set(winprocess._members(proc._services))
        assert services
        wait_until(lambda: set(winprocess._members(proc._freehand_job)) == services, timeout=3)
        (tmp_path / "ping").touch()
        wait_until(lambda: (tmp_path / "pong").exists(), timeout=3)
    finally:
        (tmp_path / "stop").touch()
        for proc in children:
            if proc.poll() is None:
                shellenv.kill_group(proc)
            proc.wait(timeout=5)
            wait_until(lambda: not winprocess._members(proc._freehand_job), timeout=5)


def test_command_cleanup_rechecks_after_inaccessible_member(monkeypatch):
    from types import SimpleNamespace
    from freehand.runtime import winprocess
    proc = SimpleNamespace(_freehand_job="all", _services="services")
    pending = [1, 2]
    seen = []

    def stop(pid, job, services, deadline):
        seen.append(pid)
        if len(seen) == 1:
            raise PermissionError("exiting console host")
        pending.remove(pid)
        return False

    monkeypatch.setattr(winprocess, "_members", lambda job: pending.copy() if job == "all" else [3])
    monkeypatch.setattr(winprocess, "_stop_member", stop)
    shellenv.kill_group(proc)
    assert seen == [1, 2, 1] and not pending
