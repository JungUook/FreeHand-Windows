"""Connection tiers in Settings and a separate, capability-checked speed choice per conversation."""
from __future__ import annotations

import json

import pytest

from freehand import modelmetadata, server, session, ui
from freehand.runtime import auth, plan_modes, providers
from fakes import say
from test_plan_modes import entry, response
from test_web_model_settings import choose, click, edit, fill, loaded, open_models, save
from test_web_workbench import start
import test_web_e2e as e2e
import test_workbench as wb

client = wb.client
chrome_page = e2e.chrome_page
TIER = '[data-section=models] select[aria-label="Processing tier"]'


@pytest.fixture(autouse=True)
def offline_models(monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["custom", "other"])


def selected(page):
    return page.eval(f"document.querySelector({json.dumps(TIER)}).value")


@pytest.mark.parametrize("existing", [True, False])
def test_session_fast_picker_and_slash_command(client, chrome_page, monkeypatch, existing):
    page = chrome_page
    session.save_setting("auth", "chatgpt")
    session.save_setting("model", "gpt-6.3-astra")
    session.save_setting("reasoning_effort", "persistent")
    before = session.read_settings()
    monkeypatch.setattr(auth.Store, "active", lambda self: {"access_token": "offline"})
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(auth.Store, "access_token", lambda self, force_refresh=False: "offline")
    monkeypatch.setattr(plan_modes, "_catalog", None)
    row = dict(entry(), service_tiers=[{"id": "priority"}])
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: {"models": [row, {"slug": "custom"}]})
    if existing:
        plan_modes.remember("offline", [row])
        start(page, client, wb.create(client))
    else:
        page.navigate(server.address(client.httpd, client.hub))
        page.wait_for("view.overview?.ready && !view.session")
    page.set_viewport(390, 844)
    page.eval("$('model').click()")
    page.wait_for("!view.modelsLoading && Boolean(document.querySelector('.speeds button'))")
    if not existing:
        page.eval("document.querySelector('[data-speed=check]').click()")
        page.wait_for("Boolean(document.querySelector('[data-speed=on]'))")
    assert page.eval("document.querySelector('.speeds').getBoundingClientRect().bottom <= innerHeight")
    page.eval("document.querySelector('[data-speed=on]').click()")
    page.wait_for("Boolean($('model').querySelector('.speed-tag'))")
    assert page.eval("$('model').querySelector('.speed-tag').textContent") == "Fast selected"
    if not existing:
        assert page.eval("!view.session && view.next.session_speed === 'fast'")
        assert page.eval("ensureSession()")
    sid = page.eval("view.session")
    c = client.hub.controller(sid)
    assert c.agent.cfg["session_speed"] == "fast" and c.agent.cfg["reasoning_effort"] == "persistent"
    assert session.read_settings() == before
    page.eval("$('model').click()")
    page.wait_for("Boolean(document.querySelector('[data-speed=reset]'))")
    assert page.eval("document.querySelector('[data-speed=on]').getAttribute('aria-pressed')") == "true"
    assert page.eval("document.querySelector('.efforts .persistent').getAttribute('aria-pressed')") == "true"
    assert page.eval("document.querySelector('.speed-options').scrollWidth <= "
                     "document.querySelector('.speed-options').clientWidth")
    page.eval("closeMenus()")
    if existing:
        sent = []

        def answer(agent, url, headers, body, reader):
            sent.append(body.get("service_tier"))
            return dict(response(say("done")), service_tier="default")

        monkeypatch.setattr(session, "auto_titles", lambda: False)
        monkeypatch.setattr(providers.Responses, "steerable", lambda self, run: False)
        monkeypatch.setattr(providers, "_post", answer)
        page.eval("input.value = 'hello'; send()")
        page.wait_for("view.state?.model_calls === 1 && !view.state.busy")
        assert sent == ["priority"]
        assert page.eval("$('model').querySelector('.speed-tag').textContent") == "Fast requested"
        assert not page.eval("$('notice').textContent.includes('Standard processing')")
        assert page.eval("$('model').scrollWidth <= $('model').clientWidth")
        page.eval("$('model').click()")
        detail = "Sent priority · ChatGPT returned default · Speed unconfirmed"
        page.wait_for(f"document.querySelector('.speeds')?.textContent.includes({json.dumps(detail)})")
        assert page.eval("document.querySelector('.speeds').getBoundingClientRect().bottom <= innerHeight")
        page.eval("closeMenus()")
        page.eval("input.value = '/fast status'; send()")
        page.wait_for(f"[...document.querySelectorAll('.toast')].some(t => "
                      f"t.textContent.includes({json.dumps(detail)}))")
        assert page.eval("(() => {view.fastModels = null; return speedNow().detail;})()") == detail
        page.eval("view.fastModels = undefined")
    page.eval("input.value = '/fast'; send()")
    page.wait_for("view.state.speed.mode === 'standard' && !$('model').querySelector('.speed-tag')")
    page.eval("input.value = '/fast on'; send()")
    page.wait_for("view.state.speed.mode === 'fast'")
    page.eval("input.value = '/fast reset'; send()")
    page.wait_for("view.state.speed.mode === 'inherit'")
    assert c.agent.meta["model_calls"] == int(existing) and session.read_settings() == before
    page.eval("chooseModel('custom')")
    page.eval("$('model').click()")
    page.wait_for("document.querySelector('[data-speed=on]')?.disabled")
    assert not page.exceptions


def test_fast_report_updates_during_a_turn_and_respects_pending_choices(client, chrome_page):
    session.save_setting("auth", "api_key")
    session.save_setting("model", "gpt-6.3-astra")
    session.save_setting("service_tier", "priority")
    sid = wb.create(client)
    c = client.hub.controller(sid)
    page = chrome_page
    start(page, client, sid)
    page.wait_for("view.stream?.readyState === EventSource.OPEN && sessionReady === null")
    tag = "$('model').querySelector('.speed-tag')"
    for tier, expected in [("default", "Fast → Standard"), ("fast", "Fast ✓"), ("auto", "Fast requested"),
                           (None, "Fast requested"), ("priority", "Fast ✓")]:
        last = {"model": "gpt-6.3-astra", "requested": "priority", "plan": False, "tier": tier}
        c.observe("speed_report", {"last_speed": last})
        page.wait_for(f"view.state.last_speed?.tier === {json.dumps(tier)}")
        assert page.eval(f"{tag}.textContent") == expected
    page.eval("view.state.pending = {session_speed:'fast'}; drawModel()")
    assert page.eval(f"{tag}.textContent") == "Fast next turn"
    page.eval("view.state.pending = {}; view.state.model = 'other'; drawModel()")
    assert page.eval(f"{tag}.textContent") == "Fast selected"
    assert not page.exceptions


def test_late_fast_acknowledgement_does_not_undo_a_newer_reset(client, chrome_page):
    page = chrome_page
    session.save_setting("auth", "api_key")
    session.save_setting("model", "gpt-6.3-astra")
    sid = wb.create(client)
    start(page, client, sid)
    page.wait_for("view.stream?.readyState === EventSource.OPEN && sessionReady === null")
    # Deliver Fast over the session stream, but hold its HTTP reply until after a reset in another tab.
    page.eval("""
        window.originalFetch = fetch;
        window.fetch = async (url, options) => {
          const response = await originalFetch(url, options);
          if (String(url).endsWith("/config")) await new Promise(resolve => { window.releaseFast = resolve; });
          return response;
        };
        void (window.fastReply = changeSpeed("on"));
    """)
    page.wait_for("window.releaseFast && view.state.speed.mode === 'fast'")
    assert client.request(f"/api/sessions/{sid}/config", {"key": "session_speed", "value": "inherit"})[0] == 200
    page.wait_for("view.state.speed.mode === 'inherit'")
    page.eval("window.fetch = originalFetch; releaseFast(); fastReply")
    assert page.eval("view.state.speed.mode === 'inherit' && !$('model').querySelector('.speed-tag')")
    assert client.hub.controller(sid).agent.cfg["session_speed"] == "inherit"
    assert not page.exceptions


def test_fast_writes_reach_the_session_in_selection_order(client, chrome_page):
    page = chrome_page
    session.save_setting("auth", "api_key")
    session.save_setting("model", "gpt-6.3-astra")
    sid = wb.create(client)
    start(page, client, sid)
    page.wait_for("view.stream?.readyState === EventSource.OPEN && sessionReady === null")
    page.eval("""
        window.originalFetch = fetch;
        window.writes = [];
        window.fetch = async (url, options) => {
          if (String(url).endsWith("/config")) {
            const value = JSON.parse(options.body).value;
            if (value === "fast") await new Promise(resolve => { window.sendFast = resolve; });
            writes.push(value);
          }
          return originalFetch(url, options);
        };
        void (window.firstChoice = changeSpeed("on"));
    """)
    page.wait_for("Boolean(window.sendFast)")
    page.eval("void (window.lastChoice = changeSpeed('reset'))")
    page.eval("sendFast(); Promise.all([firstChoice, lastChoice])")
    assert page.eval("writes") == ["fast", "inherit"]
    page.wait_for("view.state.speed.mode === 'inherit'")
    assert client.hub.controller(sid).agent.cfg["session_speed"] == "inherit"
    assert not page.exceptions


def test_tier_setting_round_trip_clear_and_existing_session_unchanged(client, chrome_page):
    session.save_setting("model", "custom")
    session.save_setting("reasoning_effort", "high")
    sid = wb.create(client)
    agent = client.hub.controller(sid).agent
    before = dict(agent.cfg)
    start(chrome_page, client, sid)
    open_models(chrome_page)
    assert selected(chrome_page) == ""
    choose(chrome_page, "Processing tier", "priority")
    save(chrome_page)
    loaded(chrome_page)
    assert selected(chrome_page) == "priority"
    assert session.read_settings()["service_tier"] == "priority"
    assert session.new_config(client.hub.cwd, interactive=True)["service_tier"] == "priority"
    assert session.read_settings()["model"] == "custom" and session.read_settings()["reasoning_effort"] == "high"
    assert agent.cfg == before and agent.meta["model_calls"] == 0
    choose(chrome_page, "Processing tier", "default")
    save(chrome_page)
    loaded(chrome_page)
    assert session.read_settings()["service_tier"] == "default"
    choose(chrome_page, "Processing tier", "")
    save(chrome_page)
    loaded(chrome_page)
    assert "service_tier" not in session.read_settings() and selected(chrome_page) == ""
    assert agent.cfg == before and not chrome_page.exceptions


def test_model_override_inherits_and_protocol_switch_hides_and_clears_tiers(client, chrome_page):
    session.save_setting("model", "custom")
    session.save_setting("service_tier", "priority")
    session.save_setting("model_options", {"custom": {"service_tier": "flex"}})
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    assert chrome_page.eval("document.querySelector('[aria-label=\"Override service_tier\"]').value") == "flex"
    choose(chrome_page, "Override service_tier", "")
    save(chrome_page)
    loaded(chrome_page)
    assert session.read_settings()["model_options"] == {"custom": {}}
    choose(chrome_page, "Override service_tier", "default")
    save(chrome_page)
    loaded(chrome_page)
    assert session.read_settings()["model_options"]["custom"]["service_tier"] == "default"
    for provider in ("anthropic", "openai-chat"):
        choose(chrome_page, "Protocol", provider)
        assert chrome_page.eval(f"document.querySelector({json.dumps(TIER)}).closest('.card').hidden")
        assert chrome_page.eval("document.querySelector('[aria-label=\"Override service_tier\"]')"
                                ".closest('label').hidden")
    choose(chrome_page, "Authentication", "none")
    fill(chrome_page, "Endpoint", "http://localhost:9000/v1")
    fill(chrome_page, "Default model", "custom")
    save(chrome_page)
    loaded(chrome_page)
    assert "service_tier" not in session.read_settings()
    assert session.read_settings()["model_options"] == {"custom": {}}
    assert not chrome_page.exceptions


def test_unknown_saved_tier_and_failed_save_preserve_draft(client, chrome_page):
    session.save_setting("service_tier", "future-tier")
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    assert selected(chrome_page) == "future-tier"
    fill(chrome_page, "Reasoning effort", "high")
    save(chrome_page)
    loaded(chrome_page)
    assert session.read_settings()["service_tier"] == "future-tier"
    chrome_page.eval("window.originalApi = api; api = async (path, body) => { "
                     "if (path === '/api/workbench/connection') throw new Error('fixture write failed'); "
                     "return originalApi(path, body); }")
    choose(chrome_page, "Processing tier", "priority")
    save(chrome_page)
    chrome_page.wait_for("$('notice').textContent.includes('fixture write failed')")
    assert selected(chrome_page) == "priority" and session.read_settings()["service_tier"] == "future-tier"
    assert not chrome_page.eval(f"document.querySelector({json.dumps(TIER)}).disabled")


def test_chatgpt_hint_and_mobile_layout(client, chrome_page):
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    choose(chrome_page, "Authentication", "chatgpt")
    choose(chrome_page, "Processing tier", "priority")
    save(chrome_page)
    loaded(chrome_page)
    assert session.read_settings()["auth"] == "chatgpt" and selected(chrome_page) == "priority"
    hint = chrome_page.eval(f"document.querySelector({json.dumps(TIER)}).closest('.card').textContent")
    assert "ChatGPT sends Fast as priority" in hint and "new conversations only" in hint
    assert chrome_page.eval(f"document.querySelector({json.dumps(TIER)}).querySelector('[value=fast]').hidden")
    chrome_page.set_viewport(390, 844)
    assert chrome_page.eval("document.querySelector('.settings-page').scrollWidth "
                            "<= document.querySelector('.settings-page').clientWidth")
    assert not chrome_page.exceptions


def test_saved_fast_and_actual_tier_notice(client, chrome_page):
    session.save_setting("service_tier", "fast")
    sid = wb.create(client)
    start(chrome_page, client, sid)
    # This synthetic event, like a submitted turn, needs the session stream to be listening first.
    chrome_page.wait_for("view.stream?.readyState === EventSource.OPEN && sessionReady === null")
    message = "ChatGPT reported Standard processing for this response."
    client.hub.controller(sid).observe("tier_notice", {"message": message})
    chrome_page.wait_for("!$('notice').hidden && $('notice').textContent.includes('Standard processing')")
    open_models(chrome_page)
    choose(chrome_page, "Authentication", "chatgpt")
    assert selected(chrome_page) == "fast"
    selector = f"document.querySelector({json.dumps(TIER)})"
    assert "sent as priority" in chrome_page.eval(selector + ".selectedOptions[0].textContent")
    assert chrome_page.eval(selector + ".querySelector('[value=priority]').hidden")
    choose(chrome_page, "Processing tier", "default")
    assert not chrome_page.eval(selector + ".querySelector('[value=priority]').hidden")
    assert chrome_page.eval(selector + ".querySelector('[value=fast]').hidden")
    assert not chrome_page.exceptions


def test_tier_control_is_translated_and_can_save_in_chinese(client, chrome_page):
    sid = wb.create(client)
    start(chrome_page, client, sid)
    chrome_page.eval("keep('freehand.appearance', {...recall('freehand.appearance',{}),language:'zh'})")
    start(chrome_page, client, sid)
    chrome_page.eval("void openSettings('account', 'advanced')")
    chrome_page.wait_for("Boolean(document.querySelector('[data-section=models] select[aria-label=处理档位]'))")
    hint = chrome_page.eval("document.querySelector('[aria-label=处理档位]').closest('.card').textContent")
    assert "未指定（跟随服务端）" in hint and "以 priority 发送快速模式" in hint
    chrome_page.eval("(() => {const node = document.querySelector('[aria-label=处理档位]'); "
                     "node.value='priority'; node.dispatchEvent(new Event('change', {bubbles:true}));})()")
    click(chrome_page, "保存")
    chrome_page.wait_for("[...document.querySelectorAll('.toast')].some(n => n.textContent.includes('已保存'))")
    assert session.read_settings()["service_tier"] == "priority" and not chrome_page.exceptions


def test_model_limit_suggestions_do_not_infer_or_scope_the_connection_tier(client, chrome_page, monkeypatch):
    catalog = {"catalog-one": {"context_window": 96000, "max_output_tokens": 12000},
               "catalog-two": {"context_window": 48000, "max_output_tokens": 6000}}
    monkeypatch.setattr(modelmetadata, "bundled", lambda: catalog)
    session.save_setting("model", "custom")
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    edit(chrome_page, "Default model", "catalog-one")
    chrome_page.wait_for("document.querySelector('[aria-label=\"Context window\"]').value === '96000'")
    assert selected(chrome_page) == ""
    choose(chrome_page, "Processing tier", "priority")
    for model in catalog:
        edit(chrome_page, "Default model", model)
        save(chrome_page)
        loaded(chrome_page)
        saved = session.read_settings()
        assert saved["service_tier"] == "priority" and selected(chrome_page) == "priority"
        assert saved["model_options"][model] == catalog[model]
        cfg = session.new_config(client.hub.cwd, interactive=True)
        assert cfg["service_tier"] == "priority" and cfg["context_window"] == catalog[model]["context_window"]
    assert session.read_settings()["model_options"] == catalog and not chrome_page.exceptions
