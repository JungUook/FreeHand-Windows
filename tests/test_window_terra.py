"""Exercise the direct plan path with a fake account, synthetic window and offline Responses transport."""
import json
import sys
import threading
from types import SimpleNamespace

import pytest

from freehand import window_codex, window_control, window_terra
from freehand.runtime import auth, providers
from test_window_control import CLICK, Window


def desktop(key="one", steps=None):
    return {"type": "function_call", "name": "desktop", "id": "connection-local", "call_id": key,
            "arguments": json.dumps({"steps": [CLICK] if steps is None else steps})}


def completed(*items):
    return {"status": "completed", "output": list(items)}


DONE = completed({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Done"}]})


@pytest.fixture
def plan(monkeypatch):
    state = SimpleNamespace(login=True, model=True, switched=False, calls=[], replies=[])
    store = SimpleNamespace(has_login=lambda: state.login, access_token=lambda timeout: "fixture",
                            active=lambda: None if state.switched else {"access_token": "fixture", "plan_usage": True})
    monkeypatch.setattr(auth, "Store", lambda: store)

    def models(token, timeout):
        return [{"slug": window_terra.MODEL}] if state.model else []

    monkeypatch.setattr(auth, "list_models", models)
    monkeypatch.setattr(window_codex, "run", lambda *a: pytest.fail("unexpected CLI fallback"))
    monkeypatch.setattr(window_control.Task, "delay", lambda self, delay: self.check())

    def send(connection, url, headers, body, reader):
        assert url == "https://api.openai.com/v1/responses"
        assert headers["Authorization"] == "Bearer fixture"
        assert reader is providers.read_stream
        state.calls.append(body)
        reply = state.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(connection) if callable(reply) else reply

    monkeypatch.setattr(providers, "_post", send)
    return state


def test_selected_window_uses_only_latest_frame_and_preserves_goal_and_tool_pairs(plan, monkeypatch):
    window = Window()
    monkeypatch.setattr(window_control, "SUPPORTED", True)
    monkeypatch.setitem(sys.modules, "freehand.window_native", SimpleNamespace(windows=lambda: [window]))
    service = window_control.WindowControl()
    target = service.post("windows", {})["windows"][0]["id"]
    with pytest.raises(window_control.WindowError, match="engine"):
        service.post("start", {"window": target, "goal": "click", "engine": "arbitrary"})
    plan.replies = [completed(desktop(steps=[])), completed(desktop("two")), DONE]
    start = service.post("start", {"window": target, "goal": "click", "engine": "terra"})
    assert service.task.done.wait(3)
    result = service.post("status", {"id": start["id"]})
    assert result["state"] == "completed" and result["message"] == "Done"
    assert result["retries"] == 1 and result["inputs"] == 1 and window.applied == ["click"]
    assert len(plan.calls) == 3
    for body in plan.calls:
        assert body["model"] == "gpt-6.1-terra" and not body["store"] and body["stream"]
        assert body["instructions"] == window_codex.INSTRUCTIONS
        tool, = body["tools"]
        assert tool["name"] == "desktop" and tool["parameters"] == window_codex.TOOL["inputSchema"]
        assert not body["parallel_tool_calls"]
        assert body["input"][0]["content"][0]["text"] == "click"
        serialized = json.dumps(body)
        assert serialized.count("data:image/png;base64,") == 1
        assert "connection-local" not in serialized and target not in serialized and window.title not in serialized
    assert [it["call_id"] for it in plan.calls[-1]["input"][1:]] == ["one", "one", "two", "two"]
    assert service.task.last is service.task.preview is service.task.disconnect is None


@pytest.mark.parametrize("missing", ["login", "model", "issuer"])
def test_missing_capability_stops_before_capture(plan, missing, monkeypatch):
    if missing == "issuer":
        monkeypatch.setenv("FREEHAND_AUTH_BASE", "https://example.invalid")
    else:
        setattr(plan, missing, False)
    task = window_control.Task(Window(), "terra")
    task.run("try")
    assert task.state == "error" and not plan.calls and not task.window.captures


@pytest.mark.parametrize("reply", [
    completed(desktop(), desktop("two")), completed(dict(desktop(), name="shell")),
    completed(dict(desktop(), arguments="{")), completed(dict(desktop(), status="incomplete")),
    completed({"type": "computer_call", "actions": [CLICK]}), completed(),
    dict(completed(desktop()), status="incomplete"), dict(completed(desktop()), error={"message": "private"}),
    providers.HTTPStatusError(403, "private"), providers.StreamFailure("invalid", "private"),
])
def test_no_action_from_partial_unknown_or_rejected_replies(plan, reply):
    plan.replies = [reply]
    task = window_control.Task(Window(), "terra")
    task.run("test")
    assert task.state == "error" and not task.window.applied and len(plan.calls) == 1
    assert "private" not in task.message and task.last is None


def test_repeated_call_id_never_replays_input(plan):
    plan.replies = [completed(desktop()), completed(desktop())]
    task = window_control.Task(Window(), "terra")
    task.run("test")
    assert task.state == "error" and task.window.applied == ["click"]


def test_sign_out_during_response_stops_input(plan):
    def logout(connection):
        plan.switched = True
        return completed(desktop())

    plan.replies = [logout]
    task = window_control.Task(Window(), "terra")
    task.run("test")
    assert task.state == "error" and not task.window.applied and len(plan.calls) == 1


def test_sign_out_while_reviewing_a_step_prevents_approved_input(plan, monkeypatch):
    task = window_control.Task(Window(), "terra")
    plan.replies = [completed(desktop(steps=[dict(CLICK, risky=True)])), DONE]
    monkeypatch.setattr(task, "confirm", lambda *args: setattr(plan, "switched", True))
    task.run("test")
    assert plan.switched and task.state == "error" and not task.window.applied and len(plan.calls) == 1


def test_stop_while_refreshing_prevents_model_lookup_and_capture(plan, monkeypatch):
    task = window_control.Task(Window(), "terra")
    monkeypatch.setattr(auth.Store(), "access_token", lambda timeout: task.stop())
    monkeypatch.setattr(auth, "list_models", lambda *a, **kw: pytest.fail("lookup after stop"))
    task.run("test")
    assert task.state == "stopped" and not task.window.captures and not plan.calls


def test_account_switch_during_refresh_never_shares_the_goal_or_window(plan, monkeypatch):
    account = {"subject": "first", "plan_usage": True}
    store = auth.Store()

    def refresh(timeout):
        account.update(subject="second", access_token="fixture")
        return "fixture"

    monkeypatch.setattr(store, "active", lambda: account)
    monkeypatch.setattr(store, "access_token", refresh)
    monkeypatch.setattr(auth, "list_models", lambda *a, **kw: pytest.fail("lookup for changed account"))
    task = window_control.Task(Window(), "terra")
    task.run("test")
    assert task.state == "error" and "sign-in changed" in task.message
    assert not task.window.captures and not plan.calls


def test_f8_cancels_transport_and_ignores_late_action(plan):
    cut = threading.Event()

    def slow(connection):
        connection._set_abort(cut.set)
        connection.task.window.hotkey = True
        assert cut.wait(2)
        return completed(desktop())

    plan.replies = [slow]
    task = window_control.Task(Window(), "terra")
    task.run("test")
    assert task.state == "stopped" and cut.is_set() and not task.window.applied
    assert task.disconnect is None and task.window.released.wait(1)


def note(text):
    return completed({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})


def test_read_only_observers_and_single_actuator(plan, monkeypatch):
    barrier = threading.Barrier(2, timeout=4)
    task = window_control.Task(Window(), "terra", dict(loop=True, observers=2, interval=5))
    delays = []
    monkeypatch.setattr(task, "delay", lambda duration: delays.append(duration))

    def observe(connection):
        barrier.wait()
        return note("a harmless cue")

    wait = completed(desktop("first", [{"action": "wait"}]))
    plan.replies = [observe, observe, wait, observe, observe, completed(desktop()), observe, observe, note("DONE: ok")]
    task.run("wait then click")
    assert task.state == "completed" and task.window.applied == ["click"] and 5 in delays
    assert task.calls == 9 and task.checks == 3 and not task.aborts
    observers = [body for body in plan.calls if not body["tools"]]
    assert len(observers) == 6 and all(len(body["input"]) == 1 for body in observers)
    assert all("a harmless cue" not in str(body) for body in observers)
    assert all(str(body["input"]).count("a harmless cue") == 2 for body in plan.calls if body["tools"])


def test_f8_cancels_all_observer_requests(plan):
    task = window_control.Task(Window(), "terra", {"observers": 2})
    barrier = threading.Barrier(2, timeout=4)
    events = [threading.Event(), threading.Event()]

    def block(event):
        def send(conn):
            conn._set_abort(event.set)
            barrier.wait()
            task.window.hotkey = True
            assert event.wait(3)
            return note("ignored")
        return send

    plan.replies = list(map(block, events))
    task.run("test")
    assert task.state == "stopped" and all(e.is_set() for e in events)
    assert not task.window.applied and not task.aborts and len(plan.calls) == 2


def test_no_repeat_or_partial_batch_when_terra_budget_low(plan):
    task = window_control.Task(Window(), "terra", dict(loop=True, observers=2, calls=2))
    task.run("test")
    assert task.state == "error" and not plan.calls
    plan.replies = [completed(desktop("a")), completed(desktop("b"))]
    task = window_control.Task(Window(), "terra", {"loop": True})
    task.run("test")
    assert task.state == "error" and "Repeated input" in task.message and task.window.applied == ["click"]
    plan.replies = [completed(desktop("a"))]
    task = window_control.Task(Window(), "terra", {"observers": 1})
    task.run("test")
    assert task.state == "error" and not task.window.applied


@pytest.mark.parametrize("options", [{"interval": 0}, {"loop": 1}, {"loop": True, "minutes": 31},
                                     {"observers": 4}, {"loop": True, "rounds": False}, {"extra": "bad"}])
def test_invalid_window_loop_options(options):
    with pytest.raises(window_control.WindowError):
        window_control.Task(Window(), "terra", options)
    with pytest.raises(window_control.WindowError):
        window_control.Task(Window(), "codex", options)
