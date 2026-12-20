"""Exercise the same send flow as an ordinary conversation, including the opt-in prompt."""
import threading

import test_jobs
import test_web_e2e as e2e
from fakes import say
from freehand import server, session
from freehand.runtime import plan_modes, providers
from test_plan_modes import entry, response
from test_supervisor import assign

chrome_page = e2e.chrome_page
plan = test_jobs.plan


def test_offer_saved_team_and_open_individual_session(tmp_path, chrome_page, monkeypatch, plan):
    session.set_trust(tmp_path, True)
    session.save_setting("model", plan_modes.ASTRA)
    session.save_setting("auth", "chatgpt")
    plan_modes.remember("offline", [entry()])
    page = chrome_page
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    parents = iter([response(assign()), response(say("verified"))])

    def post(a, *args):
        if a.parent:
            return response(say("individual result"))
        reply = next(parents)
        if reply["output"][0].get("role") == "assistant":
            a._on_stream("response.output_text.delta", {"delta": "verified"})
        return reply

    monkeypatch.setattr(providers, "_post", post)
    monkeypatch.setattr(providers.Responses, "steerable", lambda *args: False)
    try:
        page.navigate(server.address(httpd, hub))
        page.wait_for("Boolean(view.overview && view.overview.version)")
        page.set_viewport(360, 690)
        page.eval("setInput('너는 감독만 하고 3개의 세션을 추가 생성해'); void send()")
        page.wait_for("dialog.open && !!dialog.querySelector('.task-line .ink')")
        page.eval("dialog.querySelector('.task-line button').click()")
        page.wait_for("!dialog.open && input.value.includes('감독만') && !view.sending")
        assert not session.all_sessions()
        page.eval("void send()")
        page.wait_for("dialog.open && !!dialog.querySelector('.task-line .ink')")
        page.eval("dialog.querySelector('.task-line .ink').click()")
        page.wait_for("!view.state?.busy && view.state?.supervisor && $('log').innerText.includes('verified')",
                      timeout=15)
        parent = page.eval("view.session")
        page.eval("$('tasks').click()")
        page.wait_for("dialog.querySelector('.task-slots')?.value === 'supervisor'")
        page.eval("dialog.querySelector('[data-tab=agents]').click()")
        page.wait_for("dialog.querySelectorAll('.task-open').length === 3")
        assert page.eval("dialog.scrollWidth <= dialog.clientWidth && dialog.offsetWidth <= innerWidth")
        page.eval("dialog.querySelector('.task-open').click()")
        page.wait_for("!dialog.open && $('log').innerText.includes('individual result')")
        child = page.eval("view.session")
        assert child != parent and session.info(hub.controller(child).dir)["parent_session"] == parent
        assert not page.eval("view.state.supervisor")
        assert not page.exceptions
    finally:
        for c in hub.controllers.values():
            c.interrupt()
        httpd.shutdown()
        httpd.server_close()
