"""Explicit Responses tiers survive configuration and both transports without changing authentication or effort."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler

import pytest

from fake_ws import FakeResponsesWS
from fakes import FakeResponses, load_runtime, make_session, meta, say, send_json
from freehand import session
from freehand.runtime import providers
from test_connections import add, post, state
from test_provider_conformance import _dummy_agent
from test_runtime import serve
import test_workbench as wb

client = wb.client


@pytest.mark.parametrize("plan", [False, True])
@pytest.mark.parametrize("tier", [None, "auto", "default", "priority", "flex", "fast", "scale",
                                 "ultrafast", "future-tier"])
def test_responses_tier_is_explicit_and_independent(plan, tier):
    agent = _dummy_agent("custom-model", effort="high")
    agent.cfg.update(stream=False, max_output_tokens=123, request_extra={"service_tier": "ignored"})
    original = providers.Responses().body(agent, plan)
    assert "service_tier" not in original
    agent.cfg["service_tier"] = tier
    body = providers.Responses().body(agent, plan)
    wire = "priority" if plan and tier == "fast" else tier
    assert body == (original if tier is None else {**original, "service_tier": wire})
    assert agent.cfg["service_tier"] == tier
    assert body["model"] == "custom-model" and body["reasoning"] == {"effort": "high"}
    assert body["store"] is False and body["stream"] is plan
    assert ("max_output_tokens" in body) is not plan


def test_speed_is_conversation_only_and_applies_after_the_current_turn(client):
    session.save_setting("auth", "api_key")
    session.save_setting("model", "gpt-6.3-astra")
    session.save_setting("service_tier", "flex")
    sid = wb.create(client)
    c = client.hub.controller(sid)
    at = f"/api/sessions/{sid}/config"
    before = session.read_settings()
    c.busy = True
    code, reply = client.request(at, {"key": "session_speed", "value": "fast"})
    assert code == 200 and reply["state"]["pending"]["session_speed"] == "fast"
    assert c.agent.cfg.get("session_speed") is None
    c.busy = False
    assert c.apply_pending() is None
    assert providers.request_tier(c.agent.cfg, False) == "priority"
    assert json.loads((c.dir / "config.json").read_text())["session_speed"] == "fast"
    assert session.read_settings() == before
    assert client.hub.controller(wb.create(client)).agent.cfg.get("session_speed") is None
    for value in ("priority", "ultrafast", 1, None, {}):
        assert client.request(at, {"key": "session_speed", "value": value})[0] == 409
    assert client.request(at, {"key": "session_speed", "value": "standard"})[0] == 200
    assert providers.request_tier(c.agent.cfg, False) == "default"
    assert client.request(at, {"key": "session_speed", "value": "inherit"})[0] == 200
    assert providers.request_tier(c.agent.cfg, False) == "flex" and session.read_settings() == before
    c.configure("model", "unsupported")
    assert client.request(at, {"key": "session_speed", "value": "fast"})[0] == 409


def test_other_providers_do_not_take_the_responses_tier():
    agent = _dummy_agent("claude-opus-5-5")
    chat, anthropic = providers.Chat().body(agent), providers.Anthropic().params(agent)
    agent.cfg["service_tier"] = "priority"
    assert providers.Chat().body(agent) == chat
    assert providers.Anthropic().params(agent) == anthropic


@pytest.mark.parametrize("auth", ["api_key", "chatgpt"])
@pytest.mark.parametrize("transport", ["http", "websocket", "fallback"])
@pytest.mark.parametrize("tier", [None, "priority", "fast"])
def test_tier_reaches_the_wire_with_either_credential(tmp_path, monkeypatch, auth, transport, tier):
    if transport == "http":
        srv = FakeResponses([[say("ok")]])
    else:
        srv = FakeResponsesWS([[say("ok")]], refuse=404 if transport == "fallback" else None)
    try:
        h = make_session(tmp_path, srv.url, auth=auth, service_tier=tier, reasoning_effort="high",
                         stream=False, mid_turn_steering=transport != "http", max_output_tokens=123,
                         api_key_env="OPENAI_API_KEY")
        mod = load_runtime(h)
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-api-key")
        monkeypatch.setattr(mod._auth.Store, "access_token", lambda self, force=False: "fixture-plan-token")
        agent = mod.Agent(h)
        agent.start()
        agent.steerable = transport != "http"
        assert agent.submit("hello") == ("replied", "ok")
    finally:
        srv.close()
    requests = srv.requests if transport == "http" else srv.http if transport == "fallback" else srv.creates
    assert len(requests) == 1
    body = requests[0]
    assert ("service_tier" in body) is (tier is not None)
    if tier is not None:
        assert body["service_tier"] == ("priority" if auth == "chatgpt" and tier == "fast" else tier)
    assert body["reasoning"] == {"effort": "high"} and body["model"] == "fake"
    assert ("max_output_tokens" in body) is (auth == "api_key")
    assert body["store"] is False and agent.meta["auth"] == auth
    if transport != "websocket":
        assert body["stream"] is (auth == "chatgpt")
    else:
        assert "stream" not in body


@pytest.mark.parametrize("auth", ["api_key", "chatgpt"])
def test_rejected_tier_does_not_retry_downgrade_or_switch_credentials(tmp_path, monkeypatch, auth):
    requests, headers = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            headers.append(self.headers["Authorization"])
            send_json(self, 400, {"error": {"type": "invalid_request_error", "param": "service_tier",
                                           "message": "service_tier priority is not supported"}})

    srv, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, auth=auth, service_tier="priority", api_key_env="OPENAI_API_KEY")
        mod = load_runtime(h)
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-api-key")
        monkeypatch.setattr(mod._auth.Store, "access_token", lambda self, force=False: "fixture-plan-token")
        assert mod.Agent(h).run() != 0
    finally:
        srv.shutdown()
        srv.server_close()
    assert len(requests) == 1 and requests[0]["service_tier"] == "priority"
    assert headers == ["Bearer " + ("fixture-plan-token" if auth == "chatgpt" else "fixture-api-key")]
    assert json.loads((h / "config.json").read_text())["service_tier"] == "priority"
    assert "service_tier priority is not supported" in meta(h)["finish_summary"]


@pytest.mark.parametrize("default", [None, "priority"])
def test_tier_model_overrides_restore_connection_default(client, default):
    cfg = {"provider": "openai-responses", "model": "custom-a", "service_tier": default,
           "model_options": {"custom-a": {"service_tier": "default"}, "custom-b": {"service_tier": "flex"},
                             "custom-c": {"service_tier": None}}}
    add(client, config=cfg, default=True)
    c = client.hub.controller(wb.create(client))
    assert c.agent.cfg["service_tier"] == "default"
    for model, tier in [("custom-b", "flex"), ("other", default), ("custom-c", default), ("custom-a", "default")]:
        c.configure("model", model)
        assert c.agent.cfg["service_tier"] == tier
    assert c.agent.cfg["model_defaults"]["service_tier"] == default


def test_tier_profiles_and_advanced_clear_do_not_change_existing_session(client):
    cfg = {"provider": "openai-responses", "model": "custom", "service_tier": "priority"}
    a = add(client, "A", cfg, default=True)
    c = client.hub.controller(wb.create(client))
    before = dict(c.agent.cfg)
    b = add(client, "B", {"provider": "openai-responses", "model": "custom"})
    for cid, tier in [(b, None), (a, "priority"), (b, None), (a, "priority")]:
        assert post(client, operation="activate", id=cid)[0] == 200
        assert session.new_config(client.hub.cwd, interactive=True).get("service_tier") == tier
    assert wb.get(client, "advanced")[1]["values"]["service_tier"] == "priority"
    assert wb.post(client, "advanced", values={"service_tier": None})[0] == 200
    assert "service_tier" not in session.read_settings()
    assert "service_tier" not in next(p for p in state(client)["items"] if p["id"] == a)["config"]
    assert c.agent.cfg == before
    for provider in ("anthropic", "openai-chat"):
        session.save_setting("service_tier", "priority")
        assert "service_tier" not in session.new_config(client.hub.cwd, interactive=True,
                                                       overrides={"provider": provider})


@pytest.mark.parametrize("tier", [True, 123, [], {}, "", " priority", "priority\n", "a" * 101])
@pytest.mark.parametrize("override", [False, True])
def test_invalid_tiers_fail_before_saving(client, tier, override):
    setting = {"service_tier": tier}
    values = {"model_options": {"custom": setting}} if override else setting
    before = session.read_settings()
    assert wb.post(client, "advanced", values={"model": "not-saved", **values})[0] == 400
    assert post(client, name="Not saved", config={"provider": "openai-responses", **values})[0] == 400
    assert session.read_settings() == before


def test_future_tier_name_is_not_rewritten(client):
    assert wb.post(client, "advanced", values={"service_tier": "future-tier"})[0] == 200
    assert session.new_config(client.hub.cwd, interactive=False)["service_tier"] == "future-tier"
