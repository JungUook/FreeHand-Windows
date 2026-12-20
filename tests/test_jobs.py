"""Isolated, offline worker, scheduler, mailbox and recovery checks."""
import threading
import time

import pytest

from freehand import cycles, jobs, session
from freehand.runtime import auth, plan_modes, providers
from fakes import FakeResponses, say
from repl_driver import wait_until
from test_plan_modes import entry, response, runner, tool
from test_server import Client


@pytest.fixture
def plan(monkeypatch):
    monkeypatch.setattr(plan_modes, "_catalog", None)
    monkeypatch.setattr(auth.Store, "access_token", lambda *args: "offline")
    monkeypatch.setattr(auth.Store, "has_login", lambda *args: True)
    monkeypatch.setattr(auth, "get_json", lambda *args, **kw: {"models": [entry()]})
    monkeypatch.setattr(providers, "_post", lambda *args: pytest.fail("unexpected model call"))


@pytest.mark.parametrize("mode", ["persistent", "low", "ultra"])
def test_agents_independent_of_parent_effort(plan, tmp_path, monkeypatch, mode):
    a = runner(tmp_path, mode, agent_slots=1)
    replies = iter([response(tool("freehand_agents", "spawn_agent", 1, task_name="one", message="toy"),
                             tool("freehand_agents", "spawn_agent", 2, task_name="two", message="toy")),
                    response(tool("freehand_agents", "wait_agent", 3, targets=[], timeout_ms=5000)),
                    response(say("done"))])
    got = []

    def post(agent, url, headers, body, reader):
        names = {t["name"] for t in body["tools"]}
        if agent is a:
            assert "freehand_agents" in names
            assert ("clock" in names) == (mode == "persistent")
            got.append(str(body["input"]))
            return next(replies)
        assert "clock" not in names and "freehand_agents" not in names
        assert body["reasoning"]["effort"] == ("low" if mode == "low" else "xhigh")
        return response(say("toy result"))

    monkeypatch.setattr(providers, "_post", post)
    assert a.submit("test") == ("replied", "done")
    assert "no free slots" in got[-1] and "toy result" in got[-1] and a.meta["model_calls"] == 4
    assert a.team is None


def test_explicit_agents_require_plan_support(plan, monkeypatch, tmp_path):
    a = runner(tmp_path, "low", agent_slots=2)
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: {"models": [entry(levels=("low",))]})
    assert a.submit("test")[0] == "error"


def test_pairwise_mail_from_model_does_not_autorun(plan, tmp_path, monkeypatch):
    room = jobs.Mailroom()
    room.links["a", "b"] = True
    a = runner(tmp_path, "low")
    a.mailbox, b = jobs.Mailbox(room, "a"), jobs.Mailbox(room, "b")
    seen = []
    replies = iter([response(tool("freehand_mail", "send", 1, target="b", message="toy data")),
                    response(say("ok"))])

    def post(agent, url, headers, body, reader):
        seen.append(body)
        return next(replies)

    monkeypatch.setattr(providers, "_post", post)
    assert a.submit("test") == ("replied", "ok")
    assert len(seen) == 2 and "freehand_mail" in str(seen[0]["tools"])
    assert "toy data" in b.context()
    assert "not linked" in a.mailbox.call("send", dict(target="x", message="no"))
    room.remove("a")
    assert not b.context() and not room.messages


@pytest.fixture
def client(tmp_path):
    c = Client(tmp_path)
    session.set_trust(tmp_path, True)
    yield c
    for control in list(c.hub.controllers.values()):
        control.interrupt()
        if control.worker:
            control.worker.join(5)
    c.close()


def test_links_require_explicit_peers_acceptance_and_authentication(client, plan):
    session.save_setting("auth", "chatgpt")
    x, y, z = [client.hub.create(client.hub.cwd) for _ in range(3)]
    y.save_messages([{"items": 0, "text": "example", "time": time.time()}])
    a, b, c = [v.dir.name for v in (x, y, z)]
    path = f"/api/sessions/{a}/jobs"
    link = dict(action="link", peer=b)
    assert client.request(path, link, token=False)[0] == 403
    assert client.request(path, dict(link, peer="../elsewhere"))[0] == 409
    assert client.request(path, dict(link, peer=a))[0] == 409
    assert client.request(path, link)[1]["links"] == {b: False}
    message = dict(action="send", peer=b, message="short note")
    assert client.request(path, dict(message, peer=c))[0] == 409
    msg = client.request(path, message)[1]["messages"][0]
    assert not msg["ready"] and "short note" not in y.agent.mailbox.context()
    approve = dict(action="accept", id=msg["id"])
    assert client.request(path, approve)[0] == 409
    assert client.request(f"/api/sessions/{b}/jobs", approve)[0] == 200
    assert "short note" in y.agent.mailbox.context() and not z.agent.mailbox.context()
    assert not y.busy and not y.agent.meta["model_calls"]
    assert client.request(path, dict(link, action="unlink"))[1]["messages"] == []
    assert not y.agent.mailbox.linked()


@pytest.fixture
def scheduled(client):
    server = FakeResponses([[say("GOAL_VERIFIED: premature")], [say("GOAL_VERIFIED: checked again")]])
    session.save_setting("api_base", server.url)
    c = client.hub.create(client.hub.cwd)
    try:
        yield c, f"/api/sessions/{c.dir.name}/jobs"
    finally:
        c.interrupt()
        if c.worker:
            c.worker.join(5)
        server.close()


def test_goal_always_requires_another_turn(client, scheduled):
    c, path = scheduled
    status, _ = client.request(path, dict(action="start", mode="goal", text="inspect", rounds=3))
    assert status == 200
    c.worker.join(12)
    assert c.last_cycle["round"] == c.last_cycle["calls"] == 2
    assert "verified" in c.last_cycle["reason"] and c.agent.run_budget is None


def test_loop_pause_resume_stop_and_no_overlap(client, scheduled):
    c, path = scheduled
    start = dict(action="start", mode="loop", interval=60, recover=True, text="check")
    assert client.request(path, start)[0] == 200
    wait_until(lambda: c.cycle and c.cycle.phase == "waiting" and c.cycle.path.is_file(), what="scheduled wait")
    receipt = c.cycle.path
    assert client.request(path, start)[0] == 409 and client.hub.busy()
    assert client.request(path, {"action": "pause"})[1]["cycle"]["state"] == "paused"
    assert not receipt.exists()
    assert client.request(path, {"action": "resume"})[1]["cycle"]["state"] == "waiting"
    assert receipt.is_file()
    assert client.request(path, {"action": "stop"})[0] == 200
    c.worker.join(3)
    assert not c.busy and c.last_cycle["calls"] == 1 and not receipt.exists()


def test_resume_only_between_iterations(client, scheduled):
    c, path = scheduled
    spec = dict(mode="loop", interval=60, recover=True, text="check", rounds=2, minutes=5, calls=4)
    receipt = auth.home() / "scheduled" / (c.dir.name + ".json")
    data = dict(spec=spec, identity=cycles.signature(c), state="working", deadline=time.time()+60,
                wake=time.time()-1, round=1, calls=1)
    session._atomic_write_json(receipt, data)
    cycles.recover(client.hub)
    assert not c.busy and not c.worker
    session._atomic_write_json(receipt, dict(data, state="waiting", identity="other"))
    cycles.recover(client.hub)
    assert not c.worker
    session._atomic_write_json(receipt, dict(data, state="waiting"))
    cycles.recover(client.hub)
    c.worker.join(10)
    assert c.last_cycle["calls"] == 2 and c.agent.meta["model_calls"] == 1 and not receipt.exists()


def test_shared_parent_and_child_call_budget(plan, tmp_path, monkeypatch):
    a = runner(tmp_path, "persistent", agent_slots=2)
    owner = type("Owner", (), dict(agent=a, dir=a.h, cwd=tmp_path, interrupt=a.cancel,
                                    lock=threading.RLock(), stopping=False))()
    job = cycles.Cycle(dict(mode="goal", text="test", calls=2))
    job.bind(owner)
    try:
        def send(worker, *args):
            if worker is a:
                return response(tool("freehand_agents", "spawn_agent", 1, task_name="one", message="test"),
                                tool("freehand_agents", "wait_agent", 2, targets=[], timeout_ms=5000))
            return response(say("child"))

        monkeypatch.setattr(providers, "_post", send)
        assert a.submit(job.advance())[0] == "stopped_task_limit"
        assert job.calls == 2 and "limit" in job.reason
    finally:
        job.finish()


def test_parser_and_limits():
    assert cycles.command("loop", "5m hello") == dict(mode="loop", interval=300, text="hello")
    for spec in [dict(interval=1), dict(minutes=0), dict(rounds=999), dict(calls=False)]:
        with pytest.raises(ValueError):
            cycles.Cycle(dict(mode="loop", text="test", **spec))
    with pytest.raises(ValueError):
        cycles.command("loop", "soon test")


def test_token_cap_repeat_guard_and_stale_stop(client, scheduled):
    c, path = scheduled
    assert client.request(path, dict(action="start", mode="loop", interval=60, text="watch", tokens=1))[0] == 200
    assert client.request(path, dict(action="stop", cycle="old"))[0] == 409
    c.worker.join(10)
    assert c.last_cycle["tokens"] > 0 and c.last_cycle["reason"] == "Token limit reached."
    job = cycles.Cycle(dict(mode="goal", text="work"))
    for _ in range(3):
        assert not job.repeated(c.agent, {"command": "check"})
    assert job.repeated(c.agent, {"command": "check"})
    assert job.reason == "Repeated command limit reached."


def test_worker_pause_resume_stop_without_cancelling_parent(client, plan, monkeypatch):
    from freehand.runtime import collaboration
    session.save_setting("auth", "chatgpt")
    c = client.hub.create(client.hub.cwd)
    path = f"/api/sessions/{c.dir.name}/jobs"
    c.agent.cfg["agent_slots"] = 2
    c.agent.plan_turn.effort = "low"
    team = c.agent.team = collaboration.Team(c.agent)
    started, release = threading.Event(), threading.Event()

    def post(worker, *args):
        started.set()
        release.wait(5)
        return response(say("one"))

    monkeypatch.setattr(providers, "_post", post)
    try:
        team.call("spawn_agent", {"task_name": "small", "message": "test"})
        assert started.wait(3)
        worker = team.workers["small"]
        request = dict(action="worker", name="small", worker=worker.id, op="pause")
        assert client.request(path, dict(request, worker="old"))[0] == 409
        assert client.request(path, request)[1]["workers"][0]["paused"]
        assert not client.request(path, dict(request, op="resume"))[1]["workers"][0]["paused"]
        assert client.request(path, dict(request, op="stop"))[0] == 200
        release.set()
        worker.thread.join(5)
        assert not worker.thread.is_alive() and not c.agent._cancel.is_set()
    finally:
        release.set()
        team.shutdown()
        c.agent.team = None


def test_background_restart_preserves_opted_in_wait_but_explicit_stop_removes_it(client, scheduled):
    c, path = scheduled
    status, _ = client.request(path, dict(action="start", mode="loop", text="test", interval=120, recover=True))
    assert status == 200
    wait_until(lambda: c.cycle and c.cycle.phase == "waiting" and c.cycle.path.is_file(), what="scheduled wait")
    with c.lock:
        receipt = c.cycle.path
        c.cycle.suspend()
        c.interrupt()
    c.worker.join(5)
    assert receipt.is_file()
    cycles.recover(client.hub)
    assert c.busy and c.cycle.round == 1 and c.cycle.calls == 1
    c.interrupt()
    c.worker.join(5)
    assert not receipt.exists()
