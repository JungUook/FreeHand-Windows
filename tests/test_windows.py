"""Native Windows checks. All model traffic stays on a scripted loopback endpoint."""
from __future__ import annotations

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
    proc = shellenv.bash("(sleep 2; touch survived) & echo ready; wait", tmp_path, subprocess.PIPE)
    assert proc.stdout.readline().strip() == b"ready"
    inputs.stop_shell(proc)
    assert proc.poll() is not None
    time.sleep(2.3)
    assert not (tmp_path / "survived").exists()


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
        release = threading.Timer(.12, reader.close)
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
    # mkdir(0700) on supported CPython restricts new directories to the owner, system and administrators.
    assert auth.home() == isolated_home
    script = ("$acl = [IO.Directory]::GetAccessControl($env:FREEHAND_HOME); "
              "$acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]) | "
              "ForEach-Object { $_.IdentityReference.Value }")
    output = subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script])
    assert set(output.decode("ascii").splitlines()) == {"S-1-3-4", "S-1-5-18", "S-1-5-32-544"}


def test_cli_json_resume_and_export(tmp_path):
    import json
    work = tmp_path / "한글 경로"
    work.mkdir()
    exe = os.environ.get("FREEHAND_TEST_CLI")
    argv = [exe] if exe else [sys.executable, "-m", "freehand"]
    srv = FakeResponses([[call("bash", 1, command="echo 테스트 > result.txt")], [say("첫 응답")], [say("두 번째")]])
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
        assert (work / "result.txt").read_text(encoding="utf-8").strip() == "테스트"
        assert "두 번째" in run("-c", "-p", "다음")
        sessions = session.for_cwd(work, interactive_only=False)
        assert len(sessions) == 1
        run("sessions", "export", sessions[0]["id"], "-o", "결과.html")
        html = (work / "결과.html").read_text(encoding="utf-8")
        assert "첫 응답" in html and "두 번째" in html
    finally:
        srv.close()
