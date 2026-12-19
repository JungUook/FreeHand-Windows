"""Long conversations open on the latest page. Older work is loaded without replacing streamed nodes."""
from __future__ import annotations

import json

from freehand import server
from test_web_daily import hold_requests
import test_web_e2e as e2e
import test_workbench as wb

client = wb.client
chrome_page = e2e.chrome_page


def long_session(client, count):
    sid = wb.create(client)
    c = client.hub.controller(sid)
    path = c.dir / "log" / "output.txt"
    path.write_text("$ echo sample\n" + "test output\n" * 800)
    with (c.dir / "log" / "journal.jsonl").open("w", encoding="utf-8") as f:
        for i in range(count):
            for event in [
                dict(kind="user", text=f"question {i}"),
                dict(kind="tool_call", tool="bash", args=json.dumps({"command": "echo sample"})),
                dict(kind="tool_result", tool="bash", output=str(path), exit_code=0),
                dict(kind="assistant", text=f"answer {i}\n\n" + "**A paragraph** with a little code " * 12),
                dict(kind="turn_end", status="replied"),
            ]:
                f.write(json.dumps({"ts": 1700000000 + i, **event}) + "\n")
    c.mine()
    return sid


def test_load_older_keeps_anchor_and_finds_the_first_turn(client, chrome_page):
    page = chrome_page
    sid = long_session(client, 144)
    page.navigate(server.address(client.httpd, client.hub))
    page.wait_for("Boolean(view.overview)")
    assert page.eval(f"openSession('{sid}')")
    assert page.eval("log.querySelectorAll('.you').length < 40")
    assert page.eval("log.textContent.includes('answer 143') && !log.textContent.includes('answer 0')")
    page.eval("window.firstNode = log.querySelector('.you'); window.keepAnswer = log.querySelector('.say'); "
              "log.scrollTop = 8; window.startY = firstNode.getBoundingClientRect().top")
    page.wait_for("log.querySelector('.you') !== firstNode")
    assert page.eval("keepAnswer.isConnected && Math.abs(firstNode.getBoundingClientRect().top - startY) < 3")
    page.eval("openFind(); $('findtext').value='answer 0'; $('findtext').dispatchEvent(new Event('input'))")
    page.wait_for("finder.ranges.length === 1 && !log.querySelector('.older-history')")
    assert page.eval("[...log.querySelectorAll('.you')].map(n => +n.dataset.n)") == list(range(144))
    assert page.eval("log.querySelectorAll('.step').length === 144")
    assert not page.exceptions


def test_search_can_fail_and_a_late_page_cannot_overwrite_another_session(client, chrome_page):
    page = chrome_page
    sid, other = long_session(client, 40), wb.create(client)
    page.navigate(server.address(client.httpd, client.hub))
    page.wait_for("Boolean(view.overview)")
    assert page.eval(f"openSession('{sid}')")
    hold_requests(page, "path.includes('history=recent&before=')")
    page.eval("openFind(); $('findtext').value='answer 0'; $('findtext').dispatchEvent(new Event('input'))")
    page.wait_for("held.length === 1")
    page.eval("held[0].reject(new Error('offline'))")
    page.wait_for("$('findcount').textContent.includes('loaded only')")
    page.eval("view.pages.button.click(); void loadOlder()")
    assert page.eval("held.length") == 2
    page.eval("held[1].resume()")
    page.wait_for("held.length === 3 && $('notice').hidden")
    page.eval("closeFind(); window.older = loadOlder(); void loadOlder()")
    assert page.eval("held.length") == 3
    assert page.eval(f"openSession('{other}')")
    page.eval("held[2].resume(); window.older")
    assert page.eval(f"view.session === '{other}' && !log.querySelector('.you') && !view.pages")
    assert not page.exceptions


def test_scroll_through_one_long_turn_while_its_last_command_is_live(client, chrome_page):
    sid = wb.create(client)
    c = client.hub.controller(sid)
    journal = c.agent.journal
    journal("user", text="one long task")
    for i in range(80):
        journal("tool_call", tool="bash", args=json.dumps({"command": f"echo {i}"}))
        journal("tool_result", tool="bash", exit_code=0)
    journal("tool_call", tool="bash", args='{"command":"echo live"}')
    c.mine()
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.wait_for("Boolean(view.overview)")
    assert page.eval(f"openSession('{sid}')")
    page.eval("void api(at('history')).then(data => { drawHistory(data.history, true, data); "
              "window.command = view.tool; window.initialSteps = log.querySelectorAll('.step').length; })")
    page.wait_for("Boolean(window.command)")
    assert page.eval("initialSteps < 30 && view.asked.n === 0 && !log.querySelector('.you')")
    page.eval("log.dispatchEvent(new WheelEvent('wheel', {deltaY:-50}))")
    page.wait_for("log.querySelectorAll('.step').length > initialSteps")
    page.eval("show({type:'tool_output',delta:'still working'})")
    for _ in range(5):
        if not page.eval("Boolean(view.pages)"):
            break
        page.eval("loadOlder()")
    assert page.eval("view.tool === command && command.output.textContent === 'still working'")
    assert page.eval("log.querySelectorAll('.step').length === 81 && log.querySelectorAll('.you').length === 1")
    page.eval("show({type:'tool_end',ok:true,output:'ready'}); show({type:'assistant',text:'finished'}); "
              "show({type:'turn_end',status:'replied'})")
    assert page.eval("!log.querySelector('.turn.live') && log.querySelectorAll('.say.final .foot').length === 1")
    assert page.eval("view.asked.n === 0 && view.sent.join('') === 'one long task'")
    assert not page.exceptions
