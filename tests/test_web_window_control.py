"""Window-control choices in a real browser, with all native actions and providers replaced offline."""
from __future__ import annotations

import threading

import pytest

from fakes import FakeResponses, say
from freehand import window_control
import test_web_e2e as e2e

chrome_page = e2e.chrome_page


@pytest.fixture()
def controls(tmp_path, chrome_page, monkeypatch):
    actions, replies = [], {}

    def post(self, action, data):
        actions.append((action, data))
        if action == "windows":
            return {"windows": [{"title": "Test editor", "id": "choice"}]}
        if action == "skydive-status":
            return {"available": replies.get("available", True)}
        if action == "start":
            return {"id": "task"}
        if action == "status":
            return {"state": "approval", "model": "gpt-6.1-terra", "inputs": 0, "retries": 0,
                    "pending": {"id": "one", "control": "Edit", "step": {"action": "type", "text": "hello"}}}
        if action == "preview":
            return {"image": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
                    "+M/wHwAF/gL+Xs2+bwAAAABJRU5ErkJggg=="}
        if action == "skydive-open":
            if replies.get("failure"):
                raise window_control.WindowError("Windows rejected the request.")
            if "gate" in replies:
                replies["gate"].wait(8)
            return {"requested": True}
        return {}

    monkeypatch.setattr(window_control, "SUPPORTED", True)
    monkeypatch.setattr(window_control.WindowControl, "post", post)
    page = chrome_page
    page.call("Page.addScriptToEvaluateOnNewDocument", {
        "source": "Object.defineProperty(navigator, 'language', {value: 'en-US', configurable: true})",
    })
    httpd = e2e._serve_page(tmp_path, FakeResponses([]), page)
    try:
        page.wait_for("$('window-control').offsetWidth > 0")
        page.eval("window.control = selector => dialog.querySelector(selector)")
        yield page, actions, replies
        assert not page.exceptions
    finally:
        if "gate" in replies:
            replies["gate"].set()
        httpd.shutdown()
        httpd.server_close()


def draft(page):
    page.eval("$('window-control').click()")
    page.wait_for("control('.window-picker select')?.options.length === 2")
    page.eval("""
        control('select').value = 'choice';
        control('textarea').value = 'private task';
        control('textarea').dispatchEvent(new Event('input'));
    """)


def test_terra_monitor_options_are_opt_in(controls):
    page, actions, _ = controls
    page.set_viewport(360, 680)
    draft(page)
    assert page.eval("control('.terra-options').hidden")
    page.eval("control('[data-engine=terra]').click(); control('.terra-loop').click()")
    assert page.eval("control('.terra-minutes').offsetWidth > 0 && dialog.scrollWidth <= dialog.clientWidth")
    page.eval("control('.terra-observers').value = '2'; control('.window-start').click()")
    page.wait_for("control('.window-approve').offsetWidth > 0")
    assert page.eval("control('.terra-loop').disabled && control('.terra-observers').disabled")
    page.eval("dialog.close()")
    assert [d['options'] for a, d in actions if a == 'start'] == [
        {"loop": True, "minutes": 5, "rounds": 30, "interval": 5, "calls": 90, "observers": 2}]


def test_loop_manager_and_commands(tmp_path, chrome_page):
    page = chrome_page
    srv = FakeResponses([[say("first")], [say("one")], [say("GOAL_VERIFIED: confirmed")]])
    httpd = e2e._serve_page(tmp_path, srv, page)
    hub = httpd.RequestHandlerClass.hub
    try:
        page.set_viewport(360, 690)
        page.eval("window.control = selector => dialog.querySelector(selector); $('tasks').click()")
        page.wait_for("control('.task-start')?.offsetWidth > 0")
        assert page.eval("dialog.scrollWidth <= dialog.clientWidth && dialog.offsetWidth <= innerWidth")
        page.eval("control('.task-prompt').value = 'check'; control('.task-start').click()")
        page.wait_for("control('.task-stop')?.offsetWidth > 0")
        c = hub.controllers[page.eval("view.session")]
        page.wait_for("control('.task-overview').textContent.includes('1/6') && "
                      "control('.task-overview').textContent.includes('1/60')")
        page.eval("control('.task-stop').click()")
        page.wait_for("!control('.task-start').disabled")
        assert not c.busy
        page.eval("control('[data-tab=agents]').click(); control('.task-slots').value='0'; "
                  "control('.task-save').click()")
        page.wait_for("view.state && !view.state.busy && control('.task-feedback').innerText.length > 0")
        assert c.agent.cfg['agent_slots'] == 0
        page.eval("control('[data-tab=mail]').click()")
        assert page.eval("control('.task-peer').offsetWidth > 0 && control('.task-send').hidden")
        page.eval("dialog.close()")
        page.wait_for("!dialog.open")
        page.eval("setInput('/goal verify'); void send()")
        page.wait_for("view.state?.cycle?.reason?.includes('verified')", timeout=15)
        assert c.last_cycle["round"] == 2 and not page.exceptions
    finally:
        for c in hub.controllers.values():
            c.interrupt()
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_terra_preserves_the_window_approval_boundary(controls):
    page, actions, _ = controls
    draft(page)
    page.wait_for("!control('.skydive-open').disabled")
    assert page.eval("control('.window-engines [aria-pressed=true]').dataset.engine") == "codex"
    assert "Codex CLI" in page.eval("control('.window-login').textContent")
    page.eval("control('[data-engine=terra]').click()")
    assert "FreeHand" in page.eval("control('.window-login').textContent")
    assert "F8" in page.eval("dialog.innerText")
    page.eval("control('.window-start').click(); control('.window-start').click(); control('.skydive-open').click()")
    page.wait_for("control('.window-approve').offsetWidth > 0 && control('.window-preview img').offsetWidth > 0")
    assert page.eval("control('.skydive-open').disabled && control('[data-engine=codex]').disabled")
    page.eval("control('.skydive-open').click(); control('.window-approve').click()")
    page.wait_for("control('.window-preview').hidden")
    page.eval("dialog.close()")
    page.wait_for("!control('textarea').value")
    assert [data for action, data in actions if action == "start"] == [
        {"window": "choice", "goal": "private task", "engine": "terra"}]
    assert ("approve", {"id": "task", "approval": "one"}) in actions
    assert not any(action == "skydive-open" for action, _ in actions)


def test_skydive_activation_is_explicit_empty_and_preserves_the_draft(controls):
    page, actions, replies = controls
    draft(page)
    page.wait_for("!control('.skydive-open').disabled")
    assert ("skydive-status", {}) in actions and ("skydive-open", {}) not in actions
    text = page.eval("control('.skydive-info').textContent")
    assert "entire desktop" in text and "Stop in Skydive" in text and "F8" in text
    replies["failure"] = True
    page.eval("control('.skydive-open').click()")
    page.wait_for("control('.skydive-status').textContent.includes('Windows rejected')")
    assert page.eval("!control('.window-start').disabled && !control('.skydive-open').disabled")
    assert page.eval("control('textarea').offsetWidth > 0 && control('.skydive-return').hidden")
    replies["failure"] = False
    replies["gate"] = threading.Event()
    page.eval("control('.skydive-open').click(); control('.skydive-open').click(); control('.window-start').click()")
    assert page.eval("control('.skydive-open').disabled && control('.window-start').disabled")
    assert page.eval("!control('textarea').offsetWidth && !control('select').offsetWidth")
    assert page.eval("getComputedStyle(dialog, '::backdrop').backgroundColor.startsWith('rgb(')")
    replies["gate"].set()
    page.wait_for("control('.skydive-status').textContent.includes('Windows accepted the request')")
    assert page.eval("control('.skydive-open').disabled && control('.window-start').disabled")
    assert page.eval("control('.window-local').hidden && control('.skydive-return').offsetWidth > 0")
    page.eval("control('.window-start').click(); control('.skydive-return').click()")
    assert page.eval("control('textarea').offsetWidth > 0 && !control('.window-start').disabled")
    assert page.eval("control('textarea').value === 'private task' && control('select').value === 'choice'")
    assert [entry for entry in actions if entry[0] != "windows"] == [
        ("skydive-status", {}), ("skydive-open", {}), ("skydive-open", {})]


def test_skydive_pending_request_survives_dialog_reopen_without_a_second_launch(controls):
    page, actions, replies = controls
    replies["gate"] = threading.Event()
    draft(page)
    page.wait_for("!control('.skydive-open').disabled")
    page.eval("control('.skydive-open').click(); dialog.close()")
    page.wait_for("!control('textarea').value")
    draft(page)
    assert page.eval("control('.skydive-open').disabled && control('.window-start').disabled")
    page.eval("control('.skydive-open').click(); control('.window-start').click()")
    replies["gate"].set()
    page.wait_for("control('.skydive-status').textContent.includes('Windows accepted')")
    assert [a for a in actions if a[0] in ('start', 'stop', 'skydive-open')] == [("skydive-open", {})]


def test_skydive_unavailable_in_korean_does_not_block_window_control(controls):
    page, actions, replies = controls
    replies["available"] = False
    page.call("Page.addScriptToEvaluateOnNewDocument", {
        "source": "Object.defineProperty(navigator, 'language', {value: 'ko-KR', configurable: true})",
    })
    page.eval("window.beforeReload = true; location.reload()")
    page.wait_for("!window.beforeReload && document.getElementById('window-control')?.offsetWidth > 0")
    page.set_viewport(350, 650)
    page.eval("window.control = selector => dialog.querySelector(selector)")
    draft(page)
    page.wait_for("control('.skydive-status').textContent.includes('설치하거나 업데이트')")
    assert page.eval("control('.skydive-open').disabled && !control('.window-start').disabled")
    assert page.eval("dialog.scrollWidth <= dialog.clientWidth && dialog.offsetWidth <= innerWidth")
    assert "Skydive의 중지" in page.eval("control('.skydive-info').textContent")
    page.eval("control('.skydive-open').click()")
    assert not any(action in ("start", "stop", "skydive-open") for action, _ in actions)
