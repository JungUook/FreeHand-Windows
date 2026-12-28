"""A completed response must not trap Stop behind snapshot Git, even across two sessions."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import pytest

from freehand import control, session, snapshots
from freehand.runtime import filelock
from fakes import FakeResponses, call, say
from repl_driver import Driver, wait_until


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher with inherited pipes")
def test_timed_out_snapshot_reaps_git_child_holding_both_pipes(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    snaps = snapshots.Snapshots(tmp_path, work)
    # Like git/cmd/git.exe, the launcher waits for another process which inherits both pipes.
    child = ("from pathlib import Path; import time; Path('started').touch(); "
             "time.sleep(3); Path('escaped').touch()")
    script = f"import subprocess,sys; subprocess.run([sys.executable, '-c', {child!r}])"
    monkeypatch.setattr(snapshots, "GIT", (sys.executable, "-c", script))
    monkeypatch.setattr(snapshots, "TIMEOUT_S", 1)
    start = time.monotonic()
    with pytest.raises(snapshots.SnapshotTimeout):
        snaps._git("ls-files")
    assert (work / "started").exists()
    assert time.monotonic() - start < 2.5
    time.sleep(3)
    assert not (work / "escaped").exists()


@pytest.mark.parametrize("failure", [False, True])
def test_stop_after_tool_response_while_checkpoint_pending(tmp_path, monkeypatch, failure):
    work = tmp_path / "work"
    work.mkdir()
    release, entered, replied = threading.Event(), threading.Event(), threading.Event()
    srv = FakeResponses([[say("answer")]])
    try:
        session.save_setting("api_base", srv.url)
        c = control.Controller(session.create(work, interactive=True), work)
        submit = c.agent.submit

        def blocked(label):
            entered.set()
            release.wait(10)

        def finished(*args, **kwargs):
            try:
                if failure:
                    return "error", "rejected"
                return submit(*args, **kwargs)
            finally:
                # A non-shell tool can complete before its checkpoint (a pure text turn is already idle).
                c.agent.meta["tool_calls"] += 1
                replied.set()

        monkeypatch.setattr(c.snaps, "checkpoint", blocked)
        monkeypatch.setattr(c.agent, "submit", finished)
        c.send("ask")
        assert entered.wait(3) and replied.wait(5)
        assert c.changes()["off"] and not release.is_set()
        c.send("follow-up")
        c.send("later", mode="queue")
        c.interrupt()
        c.worker.join(1.5)
        assert not c.busy and not c.stopping
        assert not c.queued and not c.agent.take_pending()
        ends = [e for e in c.buffer if e["type"] == "turn_end"]
        assert len(ends) == 1 and ends[0]["status"] == "interrupted"
        assert ends[0]["give_back"] == ["follow-up", "later"]
        assert len(srv.requests) == (0 if failure else 1)
    finally:
        release.set()
        srv.close()
        if entered.is_set():
            c.worker.join(5)
            c._last_snap.wait(5)
            c.closed = True


def test_terminal_ctrl_c_after_response_releases_the_prompt(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    server = FakeResponses([[say("first")], [say("resumed")]])
    session.save_setting("api_base", server.url)
    driver = Driver(session.create(tmp_path, interactive=True), tmp_path)
    checkpoint = driver.app.snaps.checkpoint

    def blocked(label):
        entered.set()
        release.wait(10)

    try:
        monkeypatch.setattr(driver.app.snaps, "checkpoint", blocked)
        driver.send("hello\r")
        assert entered.wait(5)
        wait_until(lambda: driver.app.agent.meta["model_calls"] == 1, what="response before checkpoint")
        driver.send("\x03")
        driver.wait_idle(2)
        assert not driver.app.stopping and not release.is_set()
        release.set()
        assert driver.app._last_snap.wait(2)
        monkeypatch.setattr(driver.app.snaps, "checkpoint", checkpoint)
        driver.turn("next")
        assert "resumed" in driver.out and len(server.requests) == 2
    finally:
        release.set()
        server.close()
        driver.quit()


def test_two_sessions_can_stop_independently_while_waiting_for_same_store(tmp_path):
    work = tmp_path / "project"
    work.mkdir()
    # A text answer no longer waits for Git. A command *must* wait and stay cancellable.
    server = FakeResponses([[call("bash", i, command="echo forbidden > escaped")] for i in (1, 2)]
                           + [[say("resumed")]])
    controllers = []
    try:
        session.save_setting("api_base", server.url)
        for _ in range(2):
            controllers.append(control.Controller(session.create(work, interactive=True), work))
        first, second = controllers
        repo = first.snaps.git_dir
        assert repo == second.snaps.git_dir
        repo.mkdir(parents=True, exist_ok=True)
        with open(repo / "freehand.lock", "a+") as lock:
            filelock.flock(lock, filelock.LOCK_EX)
            for c in controllers:
                c.send("hello")
                wait_until(lambda: c.agent.meta["tool_calls"] == 1, what="command waiting for checkpoint")
            for c in controllers:
                assert c.busy
                c.interrupt()
                c.worker.join(2)
                assert not c.busy and not c.stopping
                assert c._last_snap.wait(2)
                assert not (repo / "HEAD").exists()
        second.send("resume")
        second.worker.join(10)
        assert not second.busy and second._last_snap.wait(5)
        assert second.snaps.entries()[-1]["end"]
        assert not (work / "escaped").exists()
        assert len(server.requests) == 3
    finally:
        for c in controllers:
            c.closed = True
            c.interrupt()
        server.close()


def test_shared_store_contention_does_not_disable_future_snapshots(tmp_path, monkeypatch):
    work = tmp_path / "project"
    work.mkdir()
    snaps = snapshots.Snapshots(tmp_path, work)
    snaps.git_dir.mkdir(parents=True, exist_ok=True)
    with open(snaps.git_dir / "freehand.lock", "a+") as lock, monkeypatch.context() as patch:
        patch.setattr(snapshots, "TIMEOUT_S", .1)
        filelock.flock(lock, filelock.LOCK_EX)
        for _ in range(2):
            assert snaps.checkpoint("busy") is None
            assert "waiting for another snapshot" in snaps.disabled
    assert snaps.checkpoint("free") and snaps.disabled is None


def test_stop_during_final_diff_releases_repository(tmp_path, monkeypatch):
    work = tmp_path / "project"
    work.mkdir()
    server = FakeResponses([[call("bash", 1, command="echo edit > changed")], [say("answer")]])
    try:
        session.save_setting("api_base", server.url)
        c = control.Controller(session.create(work, interactive=True), work)
        original = c.snaps._run

        def stall(cmd, env, **kwargs):
            # The commit label travels over stdin. Block only the first commit after the tool's edit.
            if "commit" in cmd and (work / "changed").exists() and not (work / "started").exists():
                script = "from pathlib import Path; import time; Path('started').touch(); time.sleep(8)"
                cmd = [sys.executable, "-c", script]
            return original(cmd, env, **kwargs)

        monkeypatch.setattr(c.snaps, "_run", stall)
        c.send("hello")
        wait_until(lambda: (work / "started").exists(), what="final snapshot commit")
        assert (work / "changed").read_text().strip() == "edit"
        assert c.changes()["off"]
        c.interrupt()
        c.worker.join(2)
        assert not c.busy and not c.stopping
        assert not c.snaps.entries()[-1].get("end")
        assert c.snaps.checkpoint("next")
        c.closed = True
    finally:
        server.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows snapshot indexing")
def test_empty_index_can_gain_files_after_many_exclusions(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshots, "LARGE_LIST", 3)
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 100)
    work = tmp_path / "project"
    work.mkdir()
    snaps = snapshots.Snapshots(tmp_path, work)
    for i in range(3):
        (work / f"large-{i}").write_bytes(b"x" * 200)
    start = snaps.checkpoint("only assets")
    assert start and not snaps._git("ls-files")
    (work / "new").touch()
    assert snaps.changes_since(start) == [("A", "new")]


@pytest.mark.skipif(os.name != "nt", reason="Windows snapshot indexing")
def test_large_inventory_keeps_ignores_gitlinks_and_undo(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshots, "LARGE_LIST", 3)
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 100)
    work = tmp_path / "project"
    work.mkdir()
    snaps = snapshots.Snapshots(tmp_path, work)
    (work / ".gitignore").write_text("*.ignored\n")
    (work / "a.ignored").write_text("ignored")
    (work / "node_modules").mkdir()
    (work / "node_modules" / "dependency").touch()
    for name in ["asset [1]", "asset #2", "한글 3"]:
        (work / name).write_bytes(b"x" * 200)
    (work / "main").write_text("initial")
    (work / "old").write_text("old")
    for name in ("lib", "unborn"):
        subprocess.run(["git", "init", "-q", name], cwd=work, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "lib", "--allow-empty"],
                   cwd=work / "lib", check=True)
    start = snaps.checkpoint("initial")
    assert start and snaps.left_out == 3
    assert set(snaps._git("ls-files").splitlines()) == {".gitignore", "lib", "main", "old"}
    (work / "asset [1]").write_text("now small")
    (work / "main").write_text("modified")
    (work / "old").unlink()
    (work / "new").touch()
    (work / "more.ignored").touch()
    assert snaps.changes_since(start) == [("M", "main"), ("A", "new"), ("D", "old")]
    snaps.undo()
    assert (work / "asset [1]").read_text() == "now small"
    assert (work / "main").read_text() == "initial" and (work / "old").is_file()
    assert not (work / "new").exists() and (work / "more.ignored").exists()
