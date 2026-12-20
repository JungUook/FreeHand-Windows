"""A saved team must be observable, parallel, resumable and isolated from unrelated conversations."""
import json
import threading

import pytest

import test_jobs
from fakes import call, say
from freehand import control, jobs, session
from freehand.runtime import agent, collaboration, plan_modes, providers
from test_plan_modes import response, tool

plan = test_jobs.plan


@pytest.fixture
def supervisor(plan, tmp_path):
    session.set_trust(tmp_path, True)
    d = session.create(tmp_path, interactive=True, web=True,
                       overrides=dict(model=plan_modes.ASTRA, reasoning_effort="persistent", auth="chatgpt",
                                      max_turns=8, mid_turn_steering="off"))
    c = control.Controller(d, tmp_path)
    try:
        c.configure("agent_slots", "supervisor")
        yield c
    finally:
        c.closed = True


def assign(n=1):
    return tool("freehand_agents", "assign_sessions", n, first="Main\nBuild", second="Reference\nRead",
                third="Images\nReview")


def test_three_saved_sessions_run_together_and_survive_restart(supervisor, monkeypatch):
    parent = supervisor.agent
    rendezvous = threading.Barrier(3, timeout=10)
    attempted = []
    responses = iter([response(assign(), assign(2)), response(say("checked")),
                      response(assign(3)), response(say("again"))])
    results = []

    def post(a, url, headers, body, reader):
        names = {t["name"] for t in body["tools"]}
        if not a.parent:
            assert names == {"freehand_agents", "clock"}
            assert [t["name"] for t in body["tools"][-1]["tools"]] == ["assign_sessions"]
            results.append(str(body["input"]))
            return next(responses)
        assert "bash" in names and "freehand_agents" not in names and "clock" not in names
        assert body["reasoning"]["effort"] == "xhigh"
        assert a.cfg["workdir"] == parent.cfg["workdir"]
        attempted.append((a.h.name, a.meta["model_calls"]))
        rendezvous.wait()
        assert len([s for s in session.all_sessions() if s.get("parent_session") == parent.h.name]) == 3
        return response(say("worker completed"))

    monkeypatch.setattr(providers, "_post", post)
    assert supervisor.state()["supervisor"]
    assert parent.submit("<context>\nshared\n</context>\n\nprivate") == ("replied", "checked")
    assert len(attempted) == 3 and len(set(attempted)) == 3
    ids = {s for s, n in attempted if n == 0}
    assert ids == {w["session"] for w in jobs.summary(supervisor)["workers"]}
    assert results[1].count("worker completed") == 3 and "already delegated" in results[1]
    assert parent.meta["model_calls"] == 5

    reopened = control.Controller(parent.h, supervisor.cwd)
    try:
        assert reopened.state()["supervisor"]
        assert ids == {w["session"] for w in jobs.summary(reopened)["workers"]}
        assert reopened.agent.submit("more") == ("replied", "again")
        assert reopened.agent.meta["model_calls"] == 10
        assert len(attempted) == 6 and ids == {s for s, n in attempted if n == 1}
        for sid in ids:
            child = session.sessions_dir() / sid
            row = session.info(child)
            assert row["parent_session"] == parent.h.name and row["title"].startswith("[")
            assert len(json.loads((child / "messages.json").read_text())) == 2
            items = str(session._transcript_items(child))
            assert "private" not in items and items.count("shared") == 1
            assert json.loads((child / "config.json").read_text())["agent_slots"] == 0
        reopened.configure("agent_slots", 0)
        assert not reopened.state()["supervisor"] and any(t["name"] == "bash" for t in reopened.agent.tools)
        assert "agent_slots" not in session.load_settings()
    finally:
        reopened.closed = True


def test_no_solo_fallback_even_with_forged_command(supervisor, monkeypatch):
    a = supervisor.agent
    called = []
    monkeypatch.setattr(agent.Agent, "tool_bash", lambda *args: called.append(1))
    responses = iter([response(call("bash", 1, command="forbidden")), response(say("finished alone"))])
    monkeypatch.setattr(providers, "_post", lambda *args: next(responses))
    status, text = a.submit("delegate")
    assert status == "error" and "supervisor" in text.lower()
    assert not called and a.meta["bash_calls"] == 0
    assert not a.session_team.saved()
    with pytest.raises(control.ControlError):
        supervisor.configure("agent_slots", "3")


def test_invalid_or_busy_worker_cannot_be_reused(supervisor):
    a = supervisor.agent
    a.plan_turn.effort = "xhigh"
    team = collaboration.Team(a)
    assert "nonempty" in team.call("assign_sessions", dict(first="a", second="b", third=" "))
    assert "distinct" in team.call("assign_sessions", dict(first="a", second="b", third="b"))
    assert not team.workers
    paths = a.session_team.prepare(a, ["main", "refs", "images"])
    with session.locked(paths[1]), pytest.raises(RuntimeError):
        a.session_team.prepare(a, ["one", "two", "three"])
    unrelated = session.create(supervisor.cwd, interactive=True)
    session._atomic_write_json(a.session_team.index, [paths[0].name, unrelated.name, paths[2].name])
    with pytest.raises(ValueError):
        a.session_team.prepare(a, ["one", "two", "three"])
    assert not (unrelated / "messages.json").exists()


def test_archived_worker_blocks_assignment_and_trashed_worker_is_replaced(supervisor):
    a = supervisor.agent
    a.plan_turn.effort = "xhigh"
    briefs = ["main", "refs", "images"]
    paths = a.session_team.prepare(a, briefs)
    meta = paths[0] / "session.json"
    session._atomic_write_json(meta, dict(json.loads(meta.read_text()), archived=True))
    with pytest.raises(ValueError, match="Unarchive"):
        a.session_team.prepare(a, briefs)
    session.trash(paths[0])
    again = a.session_team.prepare(a, briefs)
    assert paths[1:] == again[1:] and paths[0] != again[0]
    config = again[1] / "config.json"
    session._atomic_write_json(config, dict(json.loads(config.read_text()), auth="api_key"))
    with pytest.raises(ValueError, match="connection"):
        a.session_team.prepare(a, briefs)


def test_stop_supervisor_cancels_all_saved_workers(supervisor, monkeypatch):
    a = supervisor.agent
    started = threading.Barrier(4, timeout=8)
    finish = threading.Event()
    replies = []

    def post(worker, *args):
        if worker is a:
            return response(assign())
        started.wait()
        finish.wait(10)
        worker._check_cancel()
        return response(say("unexpected"))

    def invoke():
        try:
            a.submit("delegate")
        except agent.Cancelled:
            replies.append("cancelled")

    monkeypatch.setattr(providers, "_post", post)
    thread = threading.Thread(target=invoke)
    thread.start()
    try:
        started.wait()
        assert len(jobs.summary(supervisor)["workers"]) == 3
    finally:
        a.cancel()
        finish.set()
        thread.join(10)
    assert replies == ["cancelled"] and a.team is None
    assert [row["state"] for row in a.recent_workers] == ["cancelled"] * 3
