"""Blocked requests in Chromium. All provider traffic goes to the loopback fake."""
from __future__ import annotations

import json

import fakes
import test_web_e2e as e2e
import test_web_timeline as timeline

page = timeline.page
chrome_page = e2e.chrome_page
RECEIPT = "log.querySelector('.prompt-rejection')"


def test_ko_diagnostics_show_the_existing_tool_without_copying_its_contents(page):
    page.set_viewport(360, 680)
    page.eval("Object.defineProperty(navigator, 'language', {value:'ko-KR'})")
    events = [
        {"type": "user", "text": "private question", "n": 0},
        {"type": "tool", "name": "bash", "args": {"command": "echo private command"},
         "output": "private result", "done": True, "ok": True, "status": "exit 0"},
        {"type": "turn_end", "status": "error", "summary": "private service error",
         "diagnostic": {"category": "policy", "request": 7, "stage": "turn", "transport": "stream",
                        "code": "invalid_prompt", "model": "gpt-6.3-astra", "mode": "persistent", "fast": True,
                        "tools": ["bash", "clock", "<img src=x>"], "items": 9, "images": 0, "last_tool": "bash",
                        "exit_code": 0, "error": "private message"}},
    ]
    page.eval(f"drawHistory({json.dumps(events)})")
    assert page.eval(f"{RECEIPT} && !{RECEIPT}.querySelector('details').open")
    assert not page.eval("log.querySelector('.again, .prompt-rejection img') !== null")
    text = page.eval(f"{RECEIPT}.textContent")
    for word in ("정책", "계정 제재", "자동", "요청 진단", "#7", "gpt-6.3-astra", "Persistent", "Fast", "bash · 종료 코드 0"):
        assert word in text
    assert "private" not in text and "<img" not in text
    page.eval(f"{RECEIPT}.querySelector('summary').click()")
    assert page.eval(f"{RECEIPT}.scrollWidth <= {RECEIPT}.clientWidth")
    page.eval(f"{RECEIPT}.querySelector('button').click()")
    assert page.eval("document.activeElement.matches('.step > summary') && document.activeElement.offsetWidth > 0")
    assert page.eval("log.querySelectorAll('[data-kind=tool]').length") == 1
    events[1].update(name="clock.sleep", args={"seconds": 1})
    events[2]["diagnostic"].update(last_tool="clock", exit_code=None)
    page.eval(f"drawHistory({json.dumps(events)})")
    page.eval(f"{RECEIPT}.querySelector('summary').click()")
    page.eval(f"{RECEIPT}.querySelector('button').click()")
    assert page.eval("document.activeElement.matches('.step > summary')")
    events[1].update(name="request_user_input", args={"questions": [{"title": "private question"}]})
    events[2]["diagnostic"].update(last_tool="request_user_input")
    page.eval(f"drawHistory({json.dumps(events)})")
    text = page.eval(f"{RECEIPT}.textContent")
    assert "request_user_input" in text and "private" not in text


def test_replay_rejects_private_fields_and_does_not_link_to_a_previous_turn(page):
    page.eval("Object.defineProperty(navigator, 'language', {value:'en-US'})")
    events = [
        {"type": "user", "text": "Earlier task", "n": 0},
        {"type": "tool", "name": "bash", "args": {"command": "echo sample"}, "ok": True, "done": True},
        {"type": "turn_end", "status": "replied"},
        {"type": "user", "text": "Next task", "n": 1},
        {"type": "finish", "summary": "private response",
         "diagnostic": {"category": "invalid_prompt", "model": "gpt-6-private", "mode": "private",
                        "stage": "compaction", "code": "private", "transport": "http", "status": 400,
                        "request": "private", "last_tool": "bash", "exit_code": "private"}},
    ]
    page.eval(f"drawHistory({json.dumps(events)})")
    text = page.eval(f"{RECEIPT}.textContent")
    assert "invalid" in text and "policy" not in text and "private" not in text
    assert "HTTP 400" in text and "History summary" in text
    assert page.eval(f"!{RECEIPT}.querySelector('button') && !log.querySelector('.again')")
    events[-1] = {"type": "turn_end", "status": "stopped_refusal", "diagnostic": {"category": "policy"}}
    page.eval(f"drawHistory({json.dumps(events)})")
    assert "unavailable" in page.eval(f"{RECEIPT}.textContent")
    assert page.eval(f"!{RECEIPT}.querySelector('details')")


def test_policy_failure_survives_page_reload_and_is_not_resent(tmp_path, chrome_page, monkeypatch):
    def failure(response):
        error = {"code": "invalid_prompt", "type": "invalid_request_error",
                 "message": "Invalid prompt: your prompt was flagged as potentially violating our usage policy. "
                            "Private service detail."}
        yield {"type": "response.failed", "response": {"error": error}}

    monkeypatch.setattr(fakes, "stream_events", failure)
    chrome_page.call("Page.addScriptToEvaluateOnNewDocument", {
        "source": "Object.defineProperty(navigator, 'language', {value: 'en-US'})",
    })
    model = fakes.FakeResponses([[]])
    project = tmp_path / "project"
    project.mkdir()
    httpd = e2e._serve_page(project, model, chrome_page)
    try:
        e2e._type(chrome_page, "a test request")
        e2e._press(chrome_page, "Enter", 13)
        visible = f"view.state && !atWork(view.state) && Boolean({RECEIPT})"
        chrome_page.wait_for(visible, timeout=20)
        before = chrome_page.eval(f"{RECEIPT}.textContent")
        assert "policy" in before and "invalid_prompt" in before
        assert "a test request" not in before and "Private service detail" not in before
        assert chrome_page.eval("!log.querySelector('.again, .retry-status')")
        chrome_page.eval("window.__previous = true; location.reload()")
        chrome_page.wait_for("!window.__previous && typeof view !== 'undefined' && " + visible, timeout=20)
        assert chrome_page.eval(f"{RECEIPT}.textContent") == before
        assert chrome_page.eval("!log.querySelector('.again, .retry-status') && !input.disabled")
        assert len(model.requests) == 1 and not chrome_page.exceptions
    finally:
        httpd.shutdown()
        httpd.server_close()
        model.close()
