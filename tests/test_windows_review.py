"""Windows regression checks with isolated files, local processes and offline servers."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from freehand import acp, acp_mcp, cli, control, daemon, hooks, mcp, server, session, tui, usercommands
from freehand.runtime import auth, filelock, shellenv
from freehand.snapshots import SnapshotError, Snapshots
from platform_files import assert_private, grant_users

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows process, filesystem and installer contracts")
ROOT = Path(__file__).resolve().parents[1]


def test_batch_launcher_literal_arguments(tmp_path, monkeypatch):
    from freehand.windows_tools import server_command
    script = tmp_path / "args.py"
    script.write_text("import json,sys; print(json.dumps(sys.argv[1:]))")
    shim = tmp_path / "forward.cmd"
    shim.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    args = ["a b", "x&y", "%PATH%", "https://x.invalid/?a=b&c=d", "x&cd.>extra"]
    command = server_command(["forward", *args])
    assert json.loads(subprocess.check_output(command, cwd=tmp_path)) == args
    assert not (tmp_path / "extra").exists()
    monkeypatch.setenv("EDITOR", "forward")
    monkeypatch.delenv("VISUAL", raising=False)
    assert tui.editor_command("a&b", "") == [sys.executable, str(script), "a&b"]
    shim.write_text("@echo off\necho %*")
    with pytest.raises(OSError, match="Batch launcher"):
        server_command(["forward", *args])


def test_shared_home_blocks_hooks_and_trust(tmp_path, isolated_home, capsys):
    isolated_home.mkdir()
    grant_users(isolated_home)
    session.write_settings({"projects": {session.project_key(tmp_path): "trusted"},
                            "hooks": {"pre_bash": ["touch executed"]}})
    assert "writable by other accounts" in capsys.readouterr().err
    assert not filelock.private_access(isolated_home, writes_only=True)
    assert session.trust(tmp_path) is None
    assert "permissions" in hooks.run_event("pre_bash", {}, cwd=tmp_path, blocking=True)
    assert not (tmp_path / "executed").exists()
    directory = session.create(tmp_path, interactive=True)
    for path in (session.settings_path(), directory / "session.json", directory / "config.json"):
        assert_private(path)
    assert session.read_settings()["hooks"]  # No destructive rewrite of existing settings.


def test_utf8_tail_recovery():
    line = "한글 텍스트".encode()
    for data in (line + b" \xff tail\n", line[:-1], line[1:], b"line\n" + line[:-2]):
        assert shellenv.decode_output(data) == data.decode("utf-8", "replace")


def test_native_python_hook(tmp_path):
    script = tmp_path / "allow.py"
    script.write_text("import json,sys; assert json.load(sys.stdin)['event']=='pre_bash'")
    session.save_setting("hooks", {"pre_bash": [f'python "{script}"']})
    assert hooks.run_event("pre_bash", {}, cwd=tmp_path, blocking=True) is None
    session.save_setting("hooks", {"pre_bash": [r"Z:\missing\tool.exe"]})
    assert "could not run" in hooks.run_event("pre_bash", {}, cwd=tmp_path, blocking=True)


def test_busy_purge_and_lock_lifetime(tmp_path, isolated_home):
    d = session.create(tmp_path, interactive=True)
    session._atomic_write_json(d / "messages.json", [{"time": 1, "text": "keep"}])
    lock = filelock.session_path(d)
    assert not lock.parent.exists()
    with (d / "held").open("w"):
        with pytest.raises(RuntimeError, match="in use"):
            session.purge(d)
        assert session.all_sessions()[0]["id"] == d.name
        assert (d / "messages.json").is_file()
    trashed = session.trash(d)
    assert lock.exists()
    with (trashed / "held").open("w"), pytest.raises(RuntimeError, match="in use"):
        session.purge(trashed)
    assert (trashed / "session.json").exists()
    session.purge(trashed)
    assert not lock.exists()
    lock.touch()
    cli.cmd_gc(SimpleNamespace(days=0, dry_run=False))
    assert not lock.exists()


@pytest.fixture
def project(tmp_path, isolated_home):
    work = tmp_path / "project"
    work.mkdir()
    d = session.create(work, interactive=True)
    return work, Snapshots(d, work)


@pytest.mark.parametrize("autocrlf", ["true", "input"])
def test_raw_snapshot_and_merge(project, monkeypatch, autocrlf):
    work, snaps = project
    config = work.parent / ".gitconfig"
    config.write_text("[core]\nautocrlf = " + autocrlf + "\n")
    monkeypatch.setenv("HOME", str(work.parent))
    monkeypatch.setenv("USERPROFILE", str(work.parent))
    (work / ".gitattributes").write_bytes(b"* text=auto\n")
    one, two = work / "one.sh", work / "two.txt"
    one.write_bytes(b"abc\n")
    before = b"abc\r\n2\r\n3\r\n4\r\n5\r\n"
    two.write_bytes(before)
    start = snaps.checkpoint("edit")
    one.write_bytes(b"def\n")
    two.write_bytes(before.replace(b"abc", b"def"))
    snaps.finish(start, snaps.diff(start, max_chars=0)["to"])
    two.write_bytes(two.read_bytes().replace(b"5", b"6"))
    snaps.undo(require_end=True)
    assert one.read_bytes() == b"abc\n"
    assert two.read_bytes() == before.replace(b"5", b"6")


def test_long_preview_and_next_undo(project):
    work, snaps = project
    names = ["a" * 97 + str(i) for i in range(340)]
    for name in names:
        (work / name).write_bytes(b"one")
    first = snaps.checkpoint("first")
    for name in names:
        (work / name).write_bytes(b"two")
    end = snaps.diff(first, paths=names)
    assert len(end["files"]) == 340 and not end["cut"]
    snaps.finish(first, end["to"])
    assert snaps.preview_restore_to(first) and not snaps.disabled
    second = snaps.checkpoint("second")
    assert second
    (work / "notes").write_bytes(b"notes")
    with pytest.raises(SnapshotError, match="no recorded turn end"):
        snaps.undo(require_end=True)
    snaps.finish(second, snaps.diff(second, max_chars=0)["to"])
    assert snaps.undo(require_end=True)[0]["label"] == "second"
    assert not (work / "notes").exists()
    assert snaps.undo(require_end=True)[0]["label"] == "first"
    assert all((work / name).read_bytes() == b"one" for name in names)


def test_initial_add_stall_is_recoverable(project, monkeypatch):
    work, snaps = project
    (work / "input").write_bytes(b"test\r\n")
    with monkeypatch.context() as patch:
        def stall(*args):
            raise subprocess.TimeoutExpired("git add", 1)
        patch.setattr(snaps, "_populate", stall)
        for _ in range(2):
            assert not snaps.checkpoint("slow")
            assert snaps._consecutive_timeouts == 0 and not snaps._permanent_disabled
    assert snaps.checkpoint("retry") and not snaps.disabled


def test_initial_add_renews_timeout_on_progress(project, monkeypatch):
    _, snaps = project
    loose = snaps.git_dir / "objects" / "ab"
    loose.mkdir(parents=True)
    from unittest.mock import MagicMock
    child = MagicMock()
    events = iter([False, True])

    def communicate(timeout):
        if not next(events):
            (loose / "object").touch()
            raise subprocess.TimeoutExpired("git", timeout)
        return "ok", ""

    child.__enter__.return_value = child
    child.communicate.side_effect = communicate
    monkeypatch.setattr(shellenv, "launch", lambda *a, **kw: child)
    assert snaps._populate(["git", "add"], {}).stdout == "ok"
    child.kill.assert_not_called()


def test_gc_readonly_objects_and_missing_marker(project, capsys):
    work, snaps = project
    (work / "a").write_bytes(b"data")
    assert snaps.checkpoint("before")
    (work / "a").unlink()
    work.rmdir()
    store = snaps.git_dir
    args = SimpleNamespace(days=0, dry_run=False)
    with (store / "HEAD").open("rb"):
        assert cli.cmd_gc(args) == 1
        assert (store / "workdir").exists()
        assert "removed snapshots" not in capsys.readouterr().out
    assert cli.cmd_gc(args) == 0 and not store.exists()
    store.mkdir()
    (store / "readonly").touch()
    (store / "readonly").chmod(stat.S_IREAD)
    assert cli.cmd_gc(args) == 0 and not store.exists()


def test_undo_readonly_and_busy_file(project):
    work, snaps = project
    start = snaps.checkpoint("new")
    new = work / "new"
    new.write_bytes(b"output")
    new.chmod(stat.S_IREAD)
    snaps.finish(start, snaps.diff(start)["to"])
    with new.open("rb"), pytest.raises(SnapshotError):
        snaps.undo(require_end=True)
    assert snaps.undo(require_end=True)
    assert not new.exists()


def test_acp_pipe_progress_and_stall():
    script = ("from freehand.acp import Stdio; wire=Stdio(); wire.send({'pad':'x'*12000000}); "
              "wire.done.set(); wire.thread.join(); assert wire.stopped.is_set()")
    data = subprocess.check_output([sys.executable, "-c", script], timeout=45)
    assert data.endswith(b"\n") and json.loads(data) == {"pad": "x" * 12000000}
    with subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE) as proc:
        try:
            assert proc.wait(timeout=15) == 0
        finally:
            proc.kill()


def test_acp_file_and_null(tmp_path):
    argv = [sys.executable, "-m", "freehand", "acp"]
    subprocess.run(argv, stdin=subprocess.DEVNULL, check=True, timeout=15)
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}}
    out = tmp_path / "output"
    with out.open("wb") as stream:
        subprocess.run(argv, input=json.dumps(init).encode() + b"\n", stdout=stream, timeout=15, check=True)
    assert json.loads(out.read_bytes())["result"]["protocolVersion"] == 1


def test_forced_exit_kills_child(tmp_path):
    from repl_driver import wait_until
    child = ("import time,pathlib; f=pathlib.Path('beat'); "
             "exec('for _ in range(80):\\n f.open(\"a\").write(\"x\")\\n time.sleep(.1)')")
    script = ("from freehand.runtime.shellenv import launch; import sys; "
              f"launch([sys.executable,'-c',{child!r}]).wait()")
    with subprocess.Popen([sys.executable, "-c", script], cwd=tmp_path) as proc:
        beat = tmp_path / "beat"
        try:
            wait_until(lambda: beat.exists() and beat.stat().st_size >= 3)
        finally:
            proc.kill()
            proc.wait()
        import time
        size = beat.stat().st_size
        time.sleep(.8)
        assert beat.stat().st_size == size


def test_long_temp_and_stale_socket(tmp_path, monkeypatch):
    from freehand import local_socket
    long = tmp_path / ("a" * 110)
    long.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(long))
    monkeypatch.setenv("FREEHAND_HOME", str(long / "home"))
    assert len(str(local_socket.socket_parent()).encode()) <= 73
    name = mcp._socket_path("test", {"command": "test"})
    with local_socket.LocalSocket() as sock:
        try:
            sock.bind(str(name))
        finally:
            sock.close()
            name.unlink(missing_ok=True)
    first = acp_mcp.socket_directory()
    with (first / ".freehand-acp").open("xb"):
        acp_mcp.socket_directory().rmdir()
        assert first.exists()
    acp_mcp.socket_directory().rmdir()
    assert not first.exists()


def test_failed_socket_reports_reason_and_removes_new_session(tmp_path, monkeypatch, capsys):
    def fail():
        raise OSError("Choose a shorter private TEMP")
    monkeypatch.setattr(acp_mcp, "socket_directory", fail)
    out = []
    rpc = acp.Server(out.append)
    rpc.initialized = True
    msg = {"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": str(tmp_path), "mcpServers": []}}
    rpc.receive(json.dumps(msg).encode())
    assert "shorter private TEMP" in out[-1]["error"]["message"]
    assert "shorter private TEMP" in capsys.readouterr().err
    assert not list(session.sessions_dir().iterdir())


def test_no_double_bind(tmp_path):
    first, _ = server.make_server(tmp_path)
    with first:
        with pytest.raises(OSError):
            server.make_server(tmp_path, first.server_port)
        assert auth.LocalServer.allow_reuse_address is False
        # Simulate two browser windows connecting before serve_forever has been scheduled.
        import contextlib
        import socket
        with contextlib.ExitStack() as stack:
            for _ in range(12):
                stack.enter_context(socket.create_connection(first.server_address, timeout=2))


def test_web_stop_allows_rename(tmp_path, capsys):
    folder = tmp_path / "project"
    folder.mkdir()
    daemon.ensure(folder)
    try:
        folder.rename(tmp_path / "moved")
        assert cli.main(["web", "--stop"]) == 0
        assert "Stopped" in capsys.readouterr().out
        assert not daemon.read_state()
    finally:
        daemon.stop()


def test_missing_bash_keeps_shell_available(tmp_path, monkeypatch):
    from freehand import ui
    monkeypatch.setattr(shellenv, "shell_path", lambda: None)
    ctl = control.Controller(session.create(tmp_path, interactive=True), tmp_path)
    with pytest.raises(control.ControlError, match="Git for Windows"):
        ctl.shell("echo test")
    assert ctl.shell_proc is ctl.shell_cancel is None
    notices = []
    renderer = SimpleNamespace(notice=lambda message, style: notices.append(message))
    app = SimpleNamespace(agent=ctl.agent, cwd=tmp_path, prompt=None, renderer=renderer)
    ui.Interactive.shell(app, "!echo test")
    assert "Git for Windows" in notices[0]


def test_windows_redirected_streams_handle_bom_and_output_lf(monkeypatch):
    import io
    stream = io.TextIOWrapper(io.BytesIO("작업\r\n".encode("utf-8-sig")), encoding="cp1252")
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    err = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdin", stream)
        patch.setattr(sys, "stdout", out)
        patch.setattr(sys, "stderr", err)
        cli.utf8_when_redirected()
    assert stream.read() == "작업\n"
    for destination in (out, err):
        destination.write("완료 ✓\n")
        destination.flush()
        assert destination.buffer.getvalue() == "완료 ✓\n".encode("utf-8")


def test_utf8_bom_config_and_frontmatter(tmp_path):
    path = tmp_path / ".freehand/commands/task.md"
    skill = tmp_path / ".agents/skills/deploy/SKILL.md"
    for target in (path, skill):
        target.parent.mkdir(parents=True)
        target.write_text("---\ndescription: example\n---\nbody", encoding="utf-8-sig")
    session.settings_path().write_text('{"theme":"dark"}', encoding="utf-8-sig")
    assert session.read_settings()["theme"] == "dark"
    assert next(c for c in usercommands.available(tmp_path) if c["name"] == "task")["description"] == "example"
    assert session.skills(tmp_path)[0]["description"] == "example"


def test_reveal_quotes_commas(tmp_path, monkeypatch):
    from unittest.mock import Mock
    file = tmp_path / "a,b.pdf"
    file.touch()
    spawn = Mock()
    monkeypatch.setattr(subprocess, "Popen", spawn)
    # Reveal is dispatched directly to the file manager, independently of the file-open allowlist.
    server.run_file_command(file, "reveal")
    assert spawn.call_args.args[0].endswith(f' /select,"{file}"')
    assert Path(spawn.call_args.kwargs["executable"]) == Path(os.environ["SystemRoot"]) / "explorer.exe"


def test_installer_native_steps_and_docs(tmp_path):
    import shutil
    bin_dir = tmp_path / "홍길동"
    bin_dir.mkdir()
    # Only run the functions from install.ps1, without installing tools or updating the user's PATH.
    source = (ROOT / "install.ps1").read_text().split("foreach ($name")[0]
    source += r"""
[Console]::OutputEncoding = [Text.Encoding]::GetEncoding(949)
if ((Get-FreehandToolBin) -ne $env:UV_TOOL_BIN_DIR) { throw 'bin path changed' }
if ([Console]::OutputEncoding.CodePage -ne 949) { throw 'encoding changed' }
$log = Invoke-FreehandBuildStep 'cmd.exe' @('/d', '/c', 'echo progress 1>&2') 2>&1 | Out-String
if ($log -notmatch 'progress') { throw 'missing progress' }
try {
    Invoke-FreehandBuildStep 'cmd.exe' @('/d', '/c', 'exit 7')
    throw 'missed failure'
} catch {
    if ($_.Exception.Message -notmatch 'exit code 7') { throw }
}
"""
    script = tmp_path / "test.ps1"
    script.write_text(source, encoding="utf-8-sig")
    assert shutil.which("uv.exe")
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                   env=dict(os.environ, UV_TOOL_BIN_DIR=str(bin_dir)), check=True, timeout=30)
    for name in ("README.md", "README.ko.md", "docs/windows.ko.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert r"powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1" in text
    assert "uv tool uninstall freehand-ai" in text


def test_local_build_identity():
    import shutil
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed")
    cfg = json.loads(subprocess.check_output([node, "-p", "JSON.stringify(require('./scripts/builder-config'))"],
                                              cwd=ROOT / "desktop"))
    assert (cfg["productName"], cfg["appId"]) == ("Freehand Local", "local.freehand.windows")
    assert cfg["extraMetadata"]["author"]["name"] == "Freehand Local Build"
    assert json.loads((ROOT / "desktop/package.json").read_bytes())["build"]["appId"] == "com.microsoft.freehand"


def test_batch_launcher_and_editor_paths(tmp_path, monkeypatch):
    from freehand.windows_tools import command_line, server_command
    tools = tmp_path / "Tools (x86)" / "R&D"
    tools.mkdir(parents=True)
    shim = tools / "editor.cmd"
    script = tmp_path / "echo.py"
    script.write_text("import json,sys; print(json.dumps(sys.argv[1:]))")
    shim.write_text(f'@echo off\nsetlocal\n"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("VISUAL", "editor --wait")

    def received(argv):
        return json.loads(subprocess.check_output(command_line(argv), cwd=tmp_path))

    for args in ([], ["--root", "C:/notes"], ["a b", "x&y", "x&cd.>extra", "https://x.invalid/?a=b&c=d"],
                 ["--root", "C:\\data\\", "--readonly"], ["D:\\", "E:\\"], ["C:\\R&D\\\\", "next", "", "end"]):
        assert received(server_command(["editor", *args])) == args
    assert not (tmp_path / "extra").exists()
    for folder in ("Kim (work)", "R&D"):
        file = tmp_path / folder / "draft.md"
        file.parent.mkdir()
        file.touch()
        assert received(tui.editor_command(str(file), "")) == ["--wait", str(file)]
    for unsafe in ('bad"name', "%PATH%", "new\nline"):
        with pytest.raises(OSError, match="Batch launcher"):
            tui.editor_command(unsafe, "")


def test_close_during_terminal_startup_releases_workspace(tmp_path, monkeypatch):
    from freehand.terminals import Terminal
    from repl_driver import wait_until

    monkeypatch.delenv("FREEHAND_TERMINAL", raising=False)
    work = tmp_path / "workspace"
    work.mkdir()
    term = Terminal(work, "starting")
    term.close()
    wait_until(lambda: term.process.poll() is not None, timeout=5, what="shell exit after immediate close")
    work.rmdir()


@pytest.mark.parametrize("profile,background", [(False, False), (False, True), (True, False), (True, True)])
def test_cancel_exec_programs(tmp_path, monkeypatch, profile, background):
    import time
    from freehand.runtime import winprocess
    from repl_driver import wait_until

    monkeypatch.setenv("HOME", str(tmp_path))
    if profile:
        (tmp_path / ".bash_profile").write_text("export FROM_LOGIN=yes\n")
    source = ("import os, time, pathlib; pathlib.Path('ready').write_text(os.getenv('FROM_LOGIN','no')); "
              "time.sleep(8); pathlib.Path('late').touch()")
    python = f"""'{Path(sys.executable).as_posix()}' -c "{source}" """
    cmd = "sleep 30 & " + python + ("& wait" if background else "")
    proc = shellenv.bash(cmd, tmp_path, subprocess.DEVNULL)
    try:
        ready = tmp_path / "ready"
        wait_until(lambda: ready.is_file() and ready.stat().st_size > 0, timeout=12)
        assert ready.read_text() == ("yes" if profile else "no")
        assert len(winprocess._members(proc._freehand_job)) >= 3
    finally:
        shellenv.kill_group(proc)
        proc.wait(timeout=4)
    wait_until(lambda: not winprocess._members(proc._freehand_job), timeout=4)
    time.sleep(.1)
    assert not (tmp_path / "late").exists()


def test_timeout_cancels_native_writer(tmp_path):
    import time
    from freehand.runtime.agent import Agent
    agent = Agent(tmp_path / "agent")
    agent.cfg["workdir"] = str(tmp_path)
    script = tmp_path / "worker.py"
    script.write_text("from pathlib import Path\nimport time\nPath('ready').touch()\n"
                      "time.sleep(4)\nPath('late').touch()\n")
    cmd = f"'{Path(sys.executable).as_posix()}' worker.py"
    assert "killed after" in agent.tool_bash({"command": cmd, "timeout_s": 3}, 1)
    assert (tmp_path / "ready").exists()
    time.sleep(3)
    assert not (tmp_path / "late").exists()


def test_command_stdin_and_pathless_search(tmp_path, monkeypatch):
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    (tmp_path / "needle.txt").write_text("findme\n")
    check = ("import ctypes, os; k=ctypes.windll.kernel32; print(k.GetFileType(k.GetStdHandle(-10))); "
             "assert 'NoDefaultCurrentDirectoryInExePath' not in os.environ")
    cmd = f"""'{Path(sys.executable).as_posix()}' -c "{check}" && test -z "$(head -c1 /dev/stdin)" """
    if shellenv.which("rg"):
        cmd += "&& rg -l findme"
    proc = shellenv.bash(cmd, tmp_path, subprocess.PIPE)
    out = proc.communicate(timeout=15)[0].decode().splitlines()
    assert proc.returncode == 0 and out == (["2", "needle.txt"] if shellenv.which("rg") else ["2"])


def test_npm_helpers_ignore_current_folder(tmp_path, monkeypatch):
    from freehand import limits
    project, shims, tools = [tmp_path / name for name in ("project", "npm", "tools")]
    for folder in (project, shims, tools):
        folder.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, [shims, tools, Path(os.environ["SystemRoot"]) / "System32"])))
    marker = tmp_path / "invoked"
    for folder in (project, tools):
        (folder / "node.cmd").write_text(f'@echo {folder.name}>"{marker}"\n')
    for shim in ("codex.cmd", "sample-mcp.cmd"):
        (shims / shim).write_text('@set "_prog=node"\n@"%_prog%" "%~dp0helper.js" %*\n')
    limits.chatgpt()
    assert marker.read_text().strip() == "tools"
    marker.unlink()
    transport = mcp.Stdio({"command": "sample-mcp"})
    try:
        assert transport.proc.wait(timeout=15) == 0
        assert marker.read_text().strip() == "tools"
    finally:
        transport.close()


@pytest.mark.parametrize("event", ["pre_bash", "on_session_start"])
def test_native_hook_uses_path_node_and_keeps_project_cwd(tmp_path, monkeypatch, event):
    project, shims, tools = [tmp_path / name for name in ("project", "npm", "tools")]
    for folder in (project, shims, tools):
        folder.mkdir()
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, [shims, tools, Path(os.environ["SystemRoot"]) / "System32"])))
    monkeypatch.setenv("FREEHAND_TEST_ENV", "preserved")
    (project / "node.cmd").write_bytes(b"@echo wrong>project-node-ran\n")
    (tools / "node.cmd").write_bytes(b"@echo %FREEHAND_TEST_ENV%>path-node-ran\n")
    (shims / "notify-done.cmd").write_bytes(b'@set "_prog=node"\n@"%_prog%" "%~dp0cli.js" %*\n')
    session.save_setting("hooks", {event: [f'notify-done "{tmp_path / "log.txt"}"']})
    assert hooks.run_event(event, {}, cwd=project, blocking=event == "pre_bash") is None
    assert not (project / "project-node-ran").exists()
    assert (project / "path-node-ran").read_text().strip() == "preserved"
    assert "NoDefaultCurrentDirectoryInExePath" not in os.environ


def _share_settings(data):
    session.write_settings(data)
    cfg = session.settings_path()
    program = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
    subprocess.run([program, cfg, "/grant", "*S-1-5-32-545:M"], check=True, capture_output=True)
    assert filelock.private_access(cfg.parent, writes_only=True)
    assert filelock.private_access(cfg, writes_only=True) is False
    return cfg


def test_shared_config_warns_and_blocks_policy_without_running_it(tmp_path):
    cfg = _share_settings({"hooks": {"pre_bash": ["touch executed"], "post_turn": ["touch notified"]},
                           "projects": {"project": "trusted"}, "mcp_servers": {"sample": {}}})
    assert not session.load_settings()
    assert "permissions" in hooks.run_event("pre_bash", {}, cwd=tmp_path, blocking=True)
    assert hooks.run_event("post_turn", {}, cwd=tmp_path) is None
    assert not (tmp_path / "executed").exists() and not (tmp_path / "notified").exists()

    def cli_result(command):
        return subprocess.run([sys.executable, "-m", "freehand", command], cwd=tmp_path,
                              env=dict(os.environ, PYTHONUTF8="1", PYTHONPATH=str(ROOT / "src")),
                              capture_output=True, encoding="utf-8", timeout=30)

    start = cli_result("sessions")
    warning = auth.home_warning(cfg.parent)
    assert "config.json" in warning and "pre_bash" in warning
    assert start.returncode == 0 and warning in start.stderr
    assert server.Hub(tmp_path).settings(tmp_path)["home_warning"] == warning
    report = cli_result("doctor")
    assert report.returncode == 1
    assert any("home " in line and "private Windows ACL" in line for line in report.stdout.splitlines())
    assert any("config.json" in line and "shared ACL" in line for line in report.stdout.splitlines())
    assert filelock.private_access(cfg, writes_only=True) is False
    # A private replacement must work in the same process, without caching the old permission decision.
    session.write_settings({"hooks": {"pre_bash": ["exit 3"]}})
    assert not auth.home_warning(cfg.parent)
    assert hooks.run_event("pre_bash", {}, cwd=tmp_path, blocking=True) == "hook exited with status 3"


def test_shared_config_without_policy_does_not_block_unrelated_commands(tmp_path):
    cfg = _share_settings({"hooks": {"post_turn": ["exit 4"]}})
    assert "config.json" in auth.home_warning(cfg.parent)
    assert hooks.run_event("pre_bash", {}, cwd=tmp_path, blocking=True) is None
    cfg.unlink()
    assert not auth.home_warning(cfg.parent)


def test_shared_config_is_visible_at_web_startup(tmp_path, chrome_binary):
    from test_server import Client
    from test_web_e2e import CDPPage
    cfg = _share_settings({"hooks": {"pre_bash": ["exit 3"]}})
    client = Client(tmp_path / "project")
    try:
        page = CDPPage(chrome_binary)
        try:
            page.navigate(server.address(client.httpd, client.hub))
            page.wait_for("!document.getElementById('notice').hidden && "
                          "document.getElementById('notice').textContent.includes('config.json')")
            assert auth.home_warning(cfg.parent) in page.eval("document.getElementById('notice').textContent")
        finally:
            page.close()
    finally:
        client.close()


def test_private_output_grants_the_signed_in_user_explicitly():
    session.write_settings({"theme": "dark"})
    path = session.settings_path()
    assert_private(path)
    script = ("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
              "[IO.File]::GetAccessControl($env:FH_FILE).GetAccessRules($true,$true,"
              "[Security.Principal.SecurityIdentifier]) | ForEach-Object { $_.IdentityReference.Value }")
    output = subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                     env=dict(os.environ, FH_FILE=str(path)))
    user, *grants = output.decode("ascii").splitlines()
    assert set(grants) == {user, "S-1-3-4", "S-1-5-18", "S-1-5-32-544"}


def test_cached_login_retains_native_temp_for_home_relative_hooks(tmp_path, monkeypatch):
    temporary = tmp_path / "temporary files"
    home = temporary / "test home"
    home.mkdir(parents=True)
    for name in ("TEMP", "TMP"):
        monkeypatch.setenv(name, str(temporary))
    monkeypatch.setenv("HOME", str(home))
    (home / ".bash_profile").write_bytes(b'echo loaded >> "$HOME/logins"\nexport POLICY=active\n')
    (home / "check.sh").write_bytes(b'#!/bin/sh\ncat > payload.json\nprintf "%s" "$POLICY" >&2\nexit 1\n')
    session.save_setting("hooks", {"pre_bash": ["~/check.sh"]})
    for number in (1, 2):
        denial = hooks.run_event("pre_bash", {"turn": number}, cwd=tmp_path, blocking=True)
        assert denial == "active"
        assert json.loads((tmp_path / "payload.json").read_bytes()) == {"event": "pre_bash", "turn": number}
    assert (home / "logins").read_text().splitlines() == ["loaded"]


def test_ctrl_c_at_command_registration_stops_the_whole_job(tmp_path, monkeypatch):
    from freehand.runtime import winprocess
    from freehand.runtime.agent import Agent
    from repl_driver import wait_until

    agent = Agent(tmp_path / "agent")
    agent.cfg["workdir"] = str(tmp_path)
    is_cancelled = agent._cancel.is_set
    launched = []

    def interrupt_during_registration():
        proc = agent._proc
        if proc is None:
            return is_cancelled()
        launched.append(proc)
        wait_until(lambda: (tmp_path / "child").is_file(), what="the background command")
        assert len(winprocess._members(proc._freehand_job)) >= 2
        raise KeyboardInterrupt

    monkeypatch.setattr(agent._cancel, "is_set", interrupt_during_registration)
    try:
        with pytest.raises(KeyboardInterrupt):
            agent.tool_bash({"command": "sleep 30 & echo $! > child; wait"}, 1)
        proc, = launched
        assert agent._proc is None
        assert proc.poll() is not None
        assert not winprocess._members(proc._freehand_job)
    finally:
        for proc in launched:
            if winprocess._members(proc._freehand_job):
                shellenv.kill_group(proc)
                proc.wait(timeout=5)


def test_ctrl_c_while_attaching_job_cleanup_leaves_no_command(tmp_path, monkeypatch):
    from freehand.runtime import winprocess

    started = []

    def interrupt(proc, *args):
        started.append(proc)
        raise KeyboardInterrupt

    monkeypatch.setattr(winprocess, "weakref", SimpleNamespace(finalize=interrupt))
    with pytest.raises(KeyboardInterrupt):
        winprocess.launch([sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path)
    proc, = started
    try:
        assert proc.returncode is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
