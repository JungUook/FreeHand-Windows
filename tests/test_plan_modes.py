"""The actual Responses body, tool loop and workers, with entirely local provider replies."""
from __future__ import annotations

import json
import sys
import threading
from types import SimpleNamespace

import pytest

from freehand import control, session
from freehand.runtime import agent, auth, collaboration, plan_modes, providers
from fakes import call, make_session, say

MODEL = plan_modes.ASTRA


def entry(ultra="xhigh", levels=("low", "medium", "high", "xhigh", "max", "ultra", "persistent")):
    return {"slug": MODEL, "supported_reasoning_levels": [{"effort": v} for v in levels],
            "multi_agent_reasoning_effort": ultra,
            "model_messages": {"persistent_instructions": "Keep working.",
                               "persistent_turn_budget": {"instructions": "Budget.", "budget_seconds": 86400,
                                                          "deadline_template": "Until {{ deadline }}.",
                                                          "refresh_interval_seconds": 43200}}}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(plan_modes, "_catalog", None)
    monkeypatch.setattr(auth.Store, "access_token", lambda *args: "offline")
    monkeypatch.setattr(auth, "get_json", lambda *args, **kw: {"models": [entry()]})
    monkeypatch.setattr(providers, "_post", lambda *args: pytest.fail("unexpected model call"))


def runner(tmp_path, mode="persistent", **kwargs):
    run = agent.Agent(make_session(tmp_path, auth.RESOURCE, model=MODEL, auth="chatgpt",
                                   reasoning_effort=mode, max_turns=8, **kwargs))
    run.log_to_stderr = False
    run.start()
    return run


def tool(ns, name, k, **args):
    return dict(call(name, k, **args), namespace=ns)


def response(*items):
    return {"output": list(items), "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 2}}


def test_fast_catalog_is_account_scoped_and_independent_of_effort(monkeypatch):
    cfg = {"model": MODEL, "auth": "chatgpt", "api_base": auth.RESOURCE}
    monkeypatch.setattr(auth.Store, "active", lambda self: {"access_token": "offline"})
    plan_modes.remember("offline", [
        dict(entry(), service_tiers=[{"id": "priority", "name": "Fast"}]),
        {"slug": "legacy", "additional_speed_tiers": ["fast"]},
        {"slug": "other", "service_tiers": [{"id": "ultrafast"}], "additional_speed_tiers": ["fast"]},
        {"slug": "hidden", "visibility": "hide", "service_tiers": [{"id": "priority"}]},
    ])
    assert providers.fast_models(cfg) == [MODEL, "legacy"]
    assert "fast" not in session.model_efforts(cfg)
    assert providers.fast_models(dict(cfg, api_base="https://invalid.example/v1")) == []
    monkeypatch.setattr(auth.Store, "active", lambda self: {"access_token": "other"})
    assert providers.fast_models(cfg) is None


def test_queued_fast_survives_catalog_expiry_then_rechecks_on_send(tmp_path, monkeypatch):
    session.save_setting("auth", "chatgpt")
    session.save_setting("model", MODEL)
    monkeypatch.setattr(auth.Store, "active", lambda self: {"access_token": "offline"})
    plan_modes.remember("offline", [dict(entry(), service_tiers=[{"id": "priority"}])])
    c = control.Controller(session.create(tmp_path, interactive=True), tmp_path)
    try:
        c.busy = True
        c.configure("session_speed", "fast")
        assert c.pending == {"session_speed": "fast"} and "session_speed" not in c.agent.cfg
        c.busy = False
        monkeypatch.setattr(plan_modes, "_catalog", None)
        with monkeypatch.context() as patch:
            patch.setattr(auth, "get_json", lambda *a, **k: pytest.fail("network call under the worker lock"))
            assert c.apply_pending() is None
        assert c.agent.cfg["session_speed"] == "fast"
        status, text = c.agent.submit("check again")
        assert status == "error" and "Fast" in text
    finally:
        c.closed = True


def test_terminal_fast_is_local_and_can_be_reset(tmp_path, monkeypatch):
    import io
    from rich.console import Console
    from freehand import ui

    session.save_setting("model", MODEL)
    session.save_setting("auth", "chatgpt")
    session.save_setting("service_tier", "flex")
    before = session.read_settings()
    monkeypatch.setattr(auth.Store, "active", lambda self: {"access_token": "offline"})
    plan_modes.remember("offline", [dict(entry(), service_tiers=[{"id": "priority"}])])
    output = io.StringIO()
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, console=Console(file=output))
    app.command("/fast")
    assert "Fast" in ui.footer_parts(app.agent)[0]
    app.agent.meta["last_speed"] = {"model": MODEL, "requested": "priority", "tier": "default", "plan": True}
    app.command("/fast status")
    assert "Fast on" in output.getvalue() and "supported" in output.getvalue()
    assert "Sent priority · Returned default · Speed unconfirmed" in output.getvalue()
    app.command("/fast")
    assert providers.request_tier(app.agent.cfg, True) is None
    app.command("/fast reset")
    assert providers.request_tier(app.agent.cfg, True) == "flex"
    assert before == session.read_settings()


def test_fast_session_rechecks_before_inference_and_keeps_inherited_tier(tmp_path, monkeypatch):
    run = runner(tmp_path, "low", session_speed="fast", service_tier="flex")
    status, text = run.submit("unavailable")
    assert status == "error" and "Fast" in text
    plan_modes.remember("offline", [dict(entry(), service_tiers=[{"id": "priority"}])])
    sent = []

    def post(agent, url, headers, body, reader):
        sent.append(body.get("service_tier"))
        return dict(response(say("ok")), service_tier="default")

    monkeypatch.setattr(providers, "_post", post)
    for speed in ("fast", "standard", "inherit"):
        run.cfg["session_speed"] = speed
        assert run.submit("hello") == ("replied", "ok")
        if speed == "fast":
            assert run.meta["last_speed"] == {"model": MODEL, "requested": "priority", "tier": "default", "plan": True}
        else:
            assert "last_speed" not in run.meta
    assert sent == ["priority", None, "flex"]
    assert run.cfg["service_tier"] == "flex"
    rows = (json.loads(line) for line in (run.log_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines())
    calls = [row for row in rows if row["kind"] == "model_call"]
    assert [row.get("requested_service_tier") for row in calls] == sent
    assert [row["service_tier"] for row in calls] == ["default"] * len(sent)


@pytest.mark.parametrize("mode", ["persistent", "ultra", "low"])
def test_chatgpt_fast_does_not_infer_standard_from_default(tmp_path, monkeypatch, mode):
    run = runner(tmp_path, mode, service_tier="fast")
    events, sent = [], []
    run.observer = lambda kind, data: events.append((kind, data))
    first = [response(tool("clock", "curr_time", 1))] if mode == "persistent" else []
    first.append(response(say("ok")))
    answers = iter([*first, response(say("again"))])

    def post(agent, url, headers, body, reader):
        sent.append(body)
        return dict(next(answers), service_tier="default" if len(sent) <= len(first) else "priority")

    monkeypatch.setattr(providers, "_post", post)
    assert run.submit("hello") == ("replied", "ok")
    assert run.submit("hello again") == ("replied", "again")
    assert not any(kind == "tier_notice" for kind, _ in events)
    assert [data["last_speed"]["tier"] for kind, data in events if kind == "speed_report"] == ["default", "priority"]
    assert all(body["service_tier"] == "priority" for body in sent)
    assert run.cfg["service_tier"] == "fast"


def test_api_key_fast_still_reports_standard_once_per_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    run = agent.Agent(make_session(tmp_path, auth.RESOURCE, auth="api_key", model=MODEL, service_tier="priority"))
    run.start()
    events = []
    run.observer = lambda kind, data: events.append((kind, data))
    answers = iter([response(call("bash", 1, command="echo ok")), response(say("ok"))])

    def post(agent, url, headers, body, reader):
        assert body["service_tier"] == "priority"
        return dict(next(answers), service_tier="default")

    monkeypatch.setattr(providers, "_post", post)
    assert run.submit("hello") == ("replied", "ok")
    assert run.meta["last_speed"]["plan"] is False
    messages = [data["message"] for kind, data in events if kind == "tier_notice"]
    assert len(messages) == 1 and "Standard processing" in messages[0]


def test_plan_tier_stream_rejection_never_retries_or_downgrades(tmp_path, monkeypatch):
    run = runner(tmp_path, service_tier="fast")
    sent = []

    def post(agent, url, headers, body, reader):
        sent.append(body["service_tier"])
        raise providers.StreamFailure(None, '{"error":{"message":"Unsupported service_tier: priority"}}')

    monkeypatch.setattr(providers, "_post", post)
    status, message = run.submit("hello")
    assert status == "error" and "rejected the processing tier" in message
    assert sent == ["priority"]


def test_plan_clock_round_trip_and_mode_switch(tmp_path, monkeypatch):
    run = runner(tmp_path)
    sent = []
    answers = iter([response(tool("clock", "curr_time", 1)), response(say("done")), response(say("normal"))])

    def post(agent, url, headers, body, reader):
        sent.append(body)
        return next(answers)

    monkeypatch.setattr(providers, "_post", post)
    run.items.append({"type": "reasoning_deadline", "deadline": "old"})
    assert run.submit("read time") == ("replied", "done")
    for body in sent:
        assert body["reasoning"] == {"effort": "disabled"}
        assert body["tools"] == [*run.tools, plan_modes.CLOCK]
        assert body["stream"] and not body["store"] and "max_output_tokens" not in body
        assert "reasoning_deadline" not in str(body["input"])
        assert str(body["input"]).count("Keep working.") == 1
    assert sent[0]["input"][:2] == sent[1]["input"][:2]
    assert sent[1]["input"][-4]["namespace"] == "clock"
    result = next(it for it in sent[1]["input"] if it["type"] == "function_call_output")
    assert result["call_id"] == "call_curr_time_1" and result["output"].endswith(" UTC.")
    assert "Keep working." not in str(run.items)
    run.cfg["reasoning_effort"] = "high"
    assert run.submit("again") == ("replied", "normal")
    assert sent[-1]["tools"] == run.tools and sent[-1]["reasoning"] == {"effort": "high"}
    assert "Keep working." not in str(sent[-1]["input"])


def test_renewal_and_new_turn(monkeypatch):
    now = [1000000]
    monkeypatch.setattr(plan_modes, "time", SimpleNamespace(time=lambda: now[0], strftime=plan_modes.time.strftime,
                                                           gmtime=plan_modes.time.gmtime))
    budget = {**entry()["model_messages"]["persistent_turn_budget"], "prompt": ""}
    turn = plan_modes.Turn()
    first = turn.context(budget, str)
    assert plan_modes.utc(now[0] + 86400) in first[0]
    now[0] += 43199
    assert turn.context(budget, str)[0] == first[0]
    now[0] += 1
    assert plan_modes.utc(now[0] + 86400) in turn.context(budget, str)[0]
    now[0] += 60
    assert plan_modes.Turn().context(budget, str)[0] != turn.context(budget, str)[0]
    now[0] += 86400
    with pytest.raises(plan_modes.Unavailable):
        turn.context({**budget, "refresh_interval_seconds": None}, str)


def test_sleep_is_validated_cancellable_and_interruptible(tmp_path, monkeypatch):
    run = runner(tmp_path)
    clock = run.plan_turn.clock
    for value in (0, -1, True, 43200001, "100"):
        assert "invalid" in clock(run, "clock.sleep", {"duration_ms": value})
    assert "Waited" in clock(run, "clock.sleep", {"duration_ms": 1})
    monkeypatch.setattr(run, "_sleep", lambda seconds: run.queue_message("steer"))
    assert "Interrupted" in clock(run, "clock.sleep", {"duration_ms": 30000})
    assert run.take_inbox() == ["steer"]
    run.cancel()
    with pytest.raises(agent.Cancelled):
        clock(run, "clock.sleep", {"duration_ms": 100})


@pytest.mark.parametrize("raw,levels,expected", [
    ("high", ["high", "max", "ultra"], "high"),
    ("ultra", ["low", "max", "ultra"], "max"),
    ("not_available", ["low", "high", "ultra"], "high"),
    (None, ["ultra"], "medium"),
])
def test_ultra_effort_from_catalog(raw, levels, expected):
    plan_modes.remember("offline", [entry(raw, levels)])
    assert plan_modes.resolve("offline", MODEL, "ultra") == expected


@pytest.mark.parametrize("mode", plan_modes.MODES)
def test_account_change_and_missing_capabilities_stop_before_inference(tmp_path, monkeypatch, mode):
    run = runner(tmp_path, mode)
    plan_modes.remember("other", [entry()])
    monkeypatch.setattr(auth, "get_json", lambda *args, **kw: {"models": [entry(levels=["high"])]})
    status, text = run.submit("hello")
    assert status == "error" and "does not enable" in text and mode in text
    assert run.cfg["reasoning_effort"] == mode
    monkeypatch.setattr(auth.Store, "active", lambda self: {"access_token": "offline"})
    assert mode not in session.model_efforts(run.cfg)


def test_bad_catalog_has_no_instructions_or_fallback(tmp_path, monkeypatch):
    row = entry()
    row["model_messages"]["persistent_turn_budget"]["deadline_template"] = None
    plan_modes.remember("offline", [row])
    run = runner(tmp_path)
    assert run.submit("do not fall back")[0] == "error"
    monkeypatch.setattr(auth, "get_json", lambda *a, **k: pytest.fail("no foreign catalog requests"))
    run.cfg["api_base"] = "https://invalid.example/v1"
    assert run.submit("do not forward")[0] == "error"


def test_ultra_runs_concurrently_with_hooks_and_totals(tmp_path, monkeypatch):
    run = runner(tmp_path, "ultra")
    both = threading.Barrier(2, timeout=8)
    seen, hooks, children = [], [], []
    run.pre_bash_hook = lambda cmd: hooks.append(cmd) or "blocked"
    root_sends = iter([
        response(tool("freehand_agents", "spawn_agent", 1, task_name="one", message="first"),
                 tool("freehand_agents", "spawn_agent", 2, task_name="two", message="second")),
        response(tool("freehand_agents", "wait_agent", 3, targets=[], timeout_ms=10000)),
        response(say("combined"))])

    def post(worker, url, headers, body, reader):
        assert body["reasoning"]["effort"] == "xhigh"
        assert "multi_agent" not in body
        if worker is run:
            assert body["tools"][-1]["name"] == "freehand_agents"
            seen.append(body)
            return next(root_sends)
        assert worker.parent is run and worker.cfg["workdir"] == run.cfg["workdir"]
        assert worker.cfg["auth"] == "chatgpt" and body["tools"] == run.tools
        assert run.h != worker.h and str(run.h / "transcript.json") not in worker.prompt
        if worker.meta["turn"] == 1:
            children.append(worker.h)
            assert "<context>" in str(body["input"]) and "private prompt" not in str(body["input"])
            both.wait()
            return response(call("bash", 1, command="should never run"))
        assert "blocked by hook" in str(body["input"])
        return response(say("child answer"))

    monkeypatch.setattr(providers, "_post", post)
    assert run.submit("<context>\nproject\n</context>\n\nprivate prompt") == ("replied", "combined")
    assert len(set(children)) == 2 and hooks == ["should never run"] * 2
    assert str(seen[-1]["input"]).count("child answer") == 2
    assert run.team is None and run.meta["input_tokens"] == 70 and run.meta["model_calls"] == 7
    assert run.meta["last_context_tokens"] == 10 and run.meta["tool_calls"] == 5
    assert not any(t.name.startswith("freehand-one") for t in threading.enumerate())
    replay = [e for e in control.history(run.h) if e["type"] == "tool"]
    assert replay[-1]["name"] == "freehand_agents.wait_agent"
    assert replay[-1]["output"].count("child answer") == 2 and all(e["done"] and e["ok"] for e in replay)


def test_worker_slots_follow_up_and_scope(tmp_path, monkeypatch):
    run = runner(tmp_path, "ultra")
    run.plan_turn.effort = "max"
    group = collaboration.Team(run)
    monkeypatch.setattr(providers, "_post", lambda *args: response(say("ok")))
    try:
        assert "lowercase" in group.call("spawn_agent", {"task_name": "../escape", "message": "x"})
        for n in range(collaboration.LIMIT):
            assert "started" in group.call("spawn_agent", {"task_name": str(n), "message": "task"})
        assert "slots" in group.call("spawn_agent", {"task_name": "extra", "message": "task"})
        assert len(json.loads(group.call("list_agents", {}))) == collaboration.LIMIT
        assert "completed" in group.call("wait_agent", {"targets": [], "timeout_ms": 5000})
        assert "started" in group.call("send_message", {"target": "0", "message": "follow up"})
        assert "completed" in group.call("wait_agent", {"targets": ["0"]})
        assert "follow up" in str(group.workers["0"].agent.items)
        assert "Closed" in group.call("close_agent", {"target": "0"})
        assert "Unknown" in group.call("close_agent", {"target": "0"})
    finally:
        group.shutdown()


def test_cancel_interrupts_running_worker_and_parent_wait(tmp_path, monkeypatch):
    run = runner(tmp_path, "ultra")
    started = threading.Event()
    ended = threading.Event()

    def post(worker, url, headers, body, reader):
        if worker is run:
            return response(tool("freehand_agents", "spawn_agent", 1, task_name="worker", message="work"),
                            tool("freehand_agents", "wait_agent", 2, targets=["worker"], timeout_ms=60000))
        started.set()
        try:
            worker._sleep(30)
        finally:
            ended.set()

    def submit():
        try:
            run.submit("cancel this")
        except agent.Cancelled:
            pass

    monkeypatch.setattr(providers, "_post", post)
    thread = threading.Thread(target=submit)
    thread.start()
    try:
        assert started.wait(5)
        run.cancel()
        thread.join(5)
        assert ended.is_set() and not thread.is_alive() and run.team is None
        assert not run.provider.open_calls(run.items)
    finally:
        run.cancel()
        thread.join(5)


def test_shared_usage_limit_prevents_more_child_and_parent_calls(tmp_path, monkeypatch):
    run = runner(tmp_path, "ultra", max_cost_usd=0.0004)

    def post(worker, url, headers, body, reader):
        assert worker.meta["model_calls"] == 0
        if worker is run:
            return response(tool("freehand_agents", "spawn_agent", 1, task_name="one", message="work"),
                            tool("freehand_agents", "wait_agent", 2, targets=[], timeout_ms=5000))
        return response(call("bash", 1, command="not executed"))

    run.pre_bash_hook = lambda cmd: "blocked"
    monkeypatch.setattr(providers, "_post", post)
    assert run.submit("usage")[0] == "stopped_max_cost"
    assert run.meta["cost_usd"] == pytest.approx(0.0004)
    assert run.meta["model_calls"] == 2


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process tree")
def test_cancel_ultra_kills_workers_windows_job(tmp_path, monkeypatch):
    from freehand.runtime import winprocess
    from repl_driver import wait_until

    run = runner(tmp_path, "ultra")
    run.plan_turn.effort = "xhigh"
    team = run.team = collaboration.Team(run)
    cmd = "sleep 30 & echo $! > worker_started; wait"
    monkeypatch.setattr(providers, "_post", lambda *a: response(call("bash", 1, command=cmd)))
    try:
        team.call("spawn_agent", {"task_name": "shell", "message": "run"})
        wait_until(lambda: (tmp_path / "work" / "worker_started").is_file(), what="worker process")
        worker = team.workers["shell"]
        proc = worker.agent._proc
        assert proc and len(winprocess._members(proc._freehand_job)) >= 2
        run.cancel()
        worker.thread.join(5)
        assert not worker.thread.is_alive() and worker.status == "cancelled"
        assert proc.poll() is not None and not winprocess._members(proc._freehand_job)
    finally:
        team.shutdown()
