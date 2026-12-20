"""No real account, user windows, or model calls."""
import io
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from freehand import window_codex as codex
from freehand import window_control as wc

CLICK = {"action": "click", "x": 600, "y": 470, "target": "Next page", "risky": False}


class Window:
    title = "Local window"
    focused = safe = True
    hotkey = False
    picture = b"sample"
    control = "button"

    def __init__(self):
        self.applied = []
        self.released = threading.Event()
        self.captures = 0

    def capture(self):
        self.captures += 1
        return self.picture

    def inspect(self, step):
        return self.control, "Native button", self.safe

    def apply(self, step, control, check):
        check()
        self.applied.append(step["action"])

    def prepare(self):
        pass

    def foreground(self):
        return self.focused

    def arm_stop(self):
        pass

    def release_stop(self):
        self.released.set()

    def stop_requested(self):
        return self.hotkey

    def stop_pressed(self):
        return False


@pytest.fixture()
def task(monkeypatch):
    task = wc.Task(Window())
    monkeypatch.setattr(task, "delay", lambda seconds: task.check())
    task.first_frame()
    return task


def test_empty_list_is_a_new_image_with_no_replay_and_a_bounded_budget(task):
    task.act({"steps": [CLICK]})
    task.window.picture = b"new"
    before = task.window.captures
    for _ in range(3):
        text, image = task.act({"steps": []})
        assert "No input sent" in text and image.endswith("bmV3")
    assert task.window.captures == before + 3
    assert task.window.applied == ["click"] and task.retries == 3
    task.act({"steps": [{"action": "wait"}]})
    for _ in range(3):
        task.act({"steps": []})
    with pytest.raises(wc.WindowError, match="repeatedly"):
        task.act({"steps": []})
    assert task.window.applied == ["click"]


@pytest.mark.parametrize("malformed", [
    None, {}, {"steps": None}, {"steps": [CLICK] * 9}, {"steps": [CLICK, {"action": "open"}]},
    {"steps": [dict(CLICK, x=True)]}, {"steps": [dict(CLICK, y=float("nan"))]},
    {"steps": [dict(CLICK, risky="false")]}, {"steps": [dict(CLICK, x=-1)]},
    {"steps": [{"action": "press", "text": "alt+tab"}]}, {"steps": [{"action": "type", "text": "a\r\n"}]},
    {"steps": [{"action": "scroll", "dy": 500, "x": 0, "y": 0}]},
])
def test_validates_whole_batch_before_touching_window(task, malformed):
    with pytest.raises(wc.WindowError):
        task.act(malformed)
    assert not task.window.applied


def test_changing_image_does_not_reuse_coordinates(task):
    task.window.picture = b"different"
    result, _ = task.act({"steps": [CLICK]})
    assert "view changed" in result and not task.window.applied
    task.rounds = 20
    with pytest.raises(wc.WindowError, match="20 screen"):
        task.act({"steps": [CLICK]})


@pytest.mark.parametrize("change", ["approve", "stop", "picture", "control", "hotkey", "focus", "disconnect"])
def test_approval_is_single_use_and_tied_to_the_control(task, monkeypatch, change):
    def simulated(task, goal):
        task.first_frame()
        task.window.safe = False
        return task.act({"steps": [CLICK]})[0]

    monkeypatch.setattr(codex, "run", simulated)
    worker = threading.Thread(target=task.run, args=("advance",), daemon=True)
    worker.start()
    try:
        for _ in range(200):
            if task.status()["pending"]:
                break
            time.sleep(.005)
        pending = task.status()["pending"]
        assert pending and not task.window.applied
        with pytest.raises(wc.WindowError):
            task.review("not-current", approve=True)
        assert task.review(pending["id"])["image"].startswith("data:image/png;base64,")
        if change == "stop":
            task.stop()
        elif change == "hotkey":
            task.window.hotkey = True
        elif change == "disconnect":
            task.seen -= 30
        elif change == "focus":
            task.window.focused = False
            task.state = "thinking"
        else:
            if change == "picture":
                task.window.picture = b"changed"
            if change == "control":
                task.window.control = "different"
            task.review(pending["id"], approve=True)
        assert task.done.wait(3) and task.window.released.wait(2)
        assert task.window.applied == (["click"] if change == "approve" else [])
        with pytest.raises(wc.WindowError):
            task.review(pending["id"], approve=True)
        assert not task.pending and task.last is None and task.preview is None
    finally:
        task.stop()
        worker.join(2)


def test_model_flag_can_require_more_review_but_never_less(task, monkeypatch):
    reviewed = []
    monkeypatch.setattr(task, "confirm", lambda s, control, image: reviewed.append(s["action"]))
    task.act({"steps": [dict(CLICK, risky=True), dict(CLICK, target=""), CLICK]})
    task.window.safe = False
    task.act({"steps": [CLICK]})
    assert reviewed == ["click"] * 3


def fake_server(task, replies):
    proc = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO("".join(json.dumps(x) + "\n" for x in replies)))
    return codex.Codex(proc, task)


def test_reject_api_key_login_before_first_capture(task):
    client = fake_server(task, [{"id": 1, "result": {}}, {"id": 2, "result": {"account": {"type": "apiKey"}}}])
    before = task.window.captures
    with pytest.raises(wc.WindowError, match="codex login"):
        client.run("empty", "test")
    assert task.window.captures == before
    assert "turn/start" not in client.proc.stdin.getvalue()


def test_dynamic_tool_replies_are_bound_to_one_turn(task):
    params = {"threadId": "t", "turnId": "u", "tool": "desktop", "arguments": {"steps": [CLICK]}}
    replies = [
        {"id": 1, "result": {}},
        {"id": 2, "result": {"account": {"type": "chatgpt"}}},
        {"id": 3, "result": {"data": [{"model": "hidden", "inputModalities": ["image"], "hidden": True},
                                     {"model": "text", "inputModalities": ["text"]},
                                     {"model": "available", "inputModalities": ["image"]}]}},
        {"id": 4, "result": {"thread": {"id": "t"}}},
        {"id": 5, "result": {"turn": {"id": "u"}}},
        {"id": 6, "method": "item/tool/call", "params": dict(params, turnId="other")},
        {"id": 7, "method": "item/tool/call", "params": dict(params, tool="shell")},
        {"id": 8, "method": "item/tool/call", "params": dict(params, arguments={"steps": []})},
        {"id": 9, "method": "item/tool/call", "params": params},
        {"method": "item/completed", "params": dict(params, item={"type": "agentMessage", "text": "done"})},
        {"method": "turn/completed", "params": {"threadId": "t", "turn": {"id": "u", "status": "completed"}}},
    ]
    client = fake_server(task, replies)
    assert client.run("empty", "test") == "done"
    sent = {m["id"]: m for m in map(json.loads, client.proc.stdin.getvalue().splitlines()) if "id" in m}
    start = sent[4]["params"]
    assert start["model"] == "available" and start["ephemeral"] and start["sandbox"] == "read-only"
    assert start["dynamicTools"] == [codex.TOOL]
    assert "error" in sent[6] and "error" in sent[7]
    assert sent[8]["result"]["contentItems"][1]["type"] == "inputImage"
    assert task.retries == 1 and task.window.applied == ["click"]


def test_window_list_and_task_ownership(monkeypatch):
    monkeypatch.setattr(wc, "SUPPORTED", True)
    monkeypatch.setitem(sys.modules, "freehand.window_native", SimpleNamespace(windows=lambda: [Window()]))
    monkeypatch.setattr(codex, "run", lambda task, goal: task.cancel.wait(3))
    service = wc.WindowControl()
    body = {"goal": "read", "window": "123"}
    try:
        with pytest.raises(wc.WindowError):
            service.post("start", body)
        body["window"] = service.post("windows", {})["windows"][0]["id"]
        started = service.post("start", body)
        assert service.busy()
        with pytest.raises(wc.WindowError):
            service.post("start", body)
        with pytest.raises(wc.WindowError):
            service.post("stop", {"id": "stale"})
        service.post("stop", {"id": started["id"]})
        assert service.task.done.wait(2) and not service.busy()
        assert service.task.state == "stopped"
    finally:
        service.close()


def test_skydive_and_local_control_cannot_start_over_each_other(monkeypatch):
    from freehand import window_skydive

    started, release = threading.Event(), threading.Event()
    service = wc.WindowControl()
    service.targets["test"] = Window()

    def launch():
        started.set()
        return release.wait(5)

    monkeypatch.setattr(wc, "SUPPORTED", True)
    monkeypatch.setattr(window_skydive, "launch", launch)
    task = service.task = wc.Task(Window())
    task.state, task.pending = "approval", {"id": "one"}
    with pytest.raises(wc.WindowError, match="Finish"):
        service.post("skydive-open", {})
    assert task.pending == {"id": "one"} and not started.is_set()
    task.stop()
    with pytest.raises(wc.WindowError, match="Finish"):
        service.post("skydive-open", {})
    task.done.set()
    worker = threading.Thread(target=service.post, args=("skydive-open", {}), daemon=True)
    worker.start()
    try:
        assert started.wait(2) and service.busy()
        with pytest.raises(wc.WindowError, match="Finish"):
            service.post("skydive-open", {})
        with pytest.raises(wc.WindowError, match="running"):
            service.post("start", {"window": "test", "goal": "test"})
    finally:
        release.set()
        worker.join(2)
    assert not service.busy() and service.task is task


@pytest.mark.skipif(os.name != "nt", reason="Windows")
def test_window_image_has_no_alpha_or_desktop_fallback():
    from freehand.window_native import _png
    with pytest.raises(wc.WindowError, match="blank"):
        _png(2, 1, bytes(8))
    image = _png(2, 1, b"\xff\0\0\0\0\0\xff\0")
    assert image.startswith(b"\x89PNG")
    assert _png(2, 1, b"\xff\0\0\xff\0\0\xff\xff") == image
