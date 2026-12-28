"""Reasoning efforts per model and service, from the catalog's reasoning_options; no inference calls."""
from __future__ import annotations

import pytest

from freehand import cli, connections, modelmetadata, session, ui
from freehand.runtime import agent, auth, providers
from fakes import call, make_session, meta, say, transcript
from test_provider_conformance import _dummy_agent
import test_workbench as wb

client = wb.client
KIMI = "https://api.moonshot.ai/v1"
ASTRA = "gpt-6.3-astra"


@pytest.mark.parametrize("tokens, rates", [(272000, (8, .40, 10, 40)), (272001, (16, .80, 20, 60))])
def test_astra_estimate_changes_above_the_long_context_threshold(tmp_path, tokens, rates):
    run = agent.Agent(make_session(tmp_path, auth.RESOURCE, model=ASTRA, pricing_per_token=None))
    run.start()
    run.account({"usage": {"input_tokens": tokens, "output_tokens": 500,
                           "input_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 2000}}})
    plain, cached, write, output = rates
    expected = ((tokens - 3000) * plain + 1000 * cached + 2000 * write + 500 * output) / 1e6
    assert run.meta["cost_known"] and run.meta["cost_usd"] == pytest.approx(expected)
    assert session.context_window(ASTRA) == 1050000


@pytest.mark.parametrize("effort", ["xhigh", "max", "persistent"])
def test_astra_cli_and_connection_choices(tmp_path, monkeypatch, effort):
    seen = []

    def run_print(task, cwd, overrides, *args, **kwargs):
        seen.append(session.new_config(cwd, interactive=False, overrides=overrides))
        return 0

    monkeypatch.setattr(cli, "run_print", run_print)
    assert cli.main(["--model", ASTRA, "--effort", effort, "-p", "hi"]) == 0
    assert seen[0]["reasoning_effort"] == effort
    session.save_setting("model", ASTRA)
    assert connections.overview()["items"][0]["efforts"] == ["low", "medium", "high", "xhigh", "max", "persistent"]
    assert session.fit_effort("none", session.model_efforts(seen[0])) == "low"


def test_persistent_is_opt_in_and_limited_to_openai_responses(client, monkeypatch):
    session.save_setting("model", ASTRA)
    sid = wb.create(client)
    url = f"/api/sessions/{sid}/config"
    pick = {"key": "reasoning_effort", "value": "persistent"}
    assert client.request(url, pick)[0] == 200
    assert session.read_settings()["reasoning_effort"] == "persistent"
    changed = client.request(url, {"key": "model", "value": "gpt-6.2-astra"})[1]["state"]
    assert changed["reasoning_effort"] == "high" and "persistent" not in changed["efforts"]
    assert client.request(url, pick)[0] == 409
    assert session.read_settings().get("reasoning_effort") != "persistent"
    monkeypatch.setattr(cli, "run_print", lambda *a, **kw: pytest.fail("must not make a request"))
    assert cli.main(["--model", "gpt-6.2-astra", "--effort", "persistent", "-p", "hi"]) == 2
    assert "persistent" not in session.model_efforts({"provider": providers.CHAT, "api_base": auth.RESOURCE}, ASTRA)
    assert "persistent" not in session.model_efforts({"api_base": "https://gateway.example/v1"}, ASTRA)
    assert session.fit_effort("persistent", []) == "high"


@pytest.mark.parametrize("mode", ["chatgpt", "auto"])
@pytest.mark.parametrize("effort", ["ultra", "persistent"])
def test_chatgpt_sign_in_offers_plan_modes(tmp_path, monkeypatch, mode, effort):
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(auth.Store, "access_token", lambda *a: pytest.fail("must not refresh from the picker"))
    session.save_setting("model", ASTRA)
    session.save_setting("auth", mode)
    cfg = session.new_config(tmp_path, interactive=True)
    assert agent.plan_signs(cfg)
    levels = ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"]
    assert session.model_efforts(cfg) == connections.overview()["items"][0]["efforts"] == levels
    assert session.model_efforts({**cfg, "auth": "api_key"}) == [*levels[:5], "persistent"]
    assert session.model_efforts(cfg, "gpt-6.2-sol")[-1] == "ultra"
    seen = []
    monkeypatch.setattr(cli, "run_print", lambda task, cwd, opts, *a, **kw: seen.append(opts) or 0)
    assert cli.main(["--model", ASTRA, "--effort", effort, "-p", "hi"]) == 0
    assert seen[0]["reasoning_effort"] == effort
    session.save_setting("reasoning_effort", effort)
    assert session.new_config(tmp_path, interactive=True)["reasoning_effort"] == effort


def test_persistent_respects_explicit_api_key_selection_with_an_existing_sign_in(tmp_path, monkeypatch):
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(auth.Store, "set_api_key", lambda *a: None)
    monkeypatch.setattr(cli, "read_secret", lambda *a: "unused")
    assert cli.main(["login", "openai", "--default"]) == 0
    cfg = session.new_config(tmp_path, interactive=True, overrides={"model": ASTRA})
    assert cfg["auth"] == "api_key" and not agent.plan_signs(cfg)
    assert "persistent" in session.model_efforts(cfg)


def test_picker_follows_auto_credentials_and_rejects_stale_ultra(client, monkeypatch):
    session.save_setting("model", ASTRA)
    before = client.request("/api/state")[1]
    assert before["model_modes"][ASTRA] == ["persistent"]
    sid = wb.create(client)
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    after = client.request("/api/state")[1]
    assert after["model_modes"][ASTRA] == ["ultra", "persistent"]
    assert after["models_scope"] != before["models_scope"]
    url = f"/api/sessions/{sid}/config"
    for mode in ("persistent", "ultra"):
        assert client.request(url, {"key": "reasoning_effort", "value": mode})[0] == 200
        assert wb.post(client, "advanced", values={"model_options": {ASTRA: {"reasoning_effort": mode}}})[0] == 200
    monkeypatch.setattr(auth.Store, "has_login", lambda self: False)
    status, error = client.request(url, {"key": "reasoning_effort", "value": "ultra"})
    assert status == 409 and "ChatGPT" in str(error)
    assert wb.post(client, "advanced", values={"model_options": {ASTRA: {"reasoning_effort": "ultra"}}})[0] == 400
    assert client.request(url, {"key": "reasoning_effort", "value": "max"})[0] == 200


def test_ultra_checks_actual_credential(tmp_path, monkeypatch):
    h = make_session(tmp_path, auth.RESOURCE, model=ASTRA, reasoning_effort="ultra")
    run = agent.Agent(h)
    run.start()
    monkeypatch.setattr(run, "credentials", lambda refresh: (None, "api_key"))
    monkeypatch.setattr(run.provider, "send", lambda *a: pytest.fail("must not send with key credentials"))
    with pytest.raises(agent.ModelError, match="ChatGPT"):
        run.call_model()


def test_persistent_replays_timing_phase_and_encrypted_reasoning_without_fixed_effort():
    api = providers.Responses()
    a = _dummy_agent(ASTRA, effort="persistent")
    with pytest.raises(providers.plan_modes.Unavailable, match="clock"):
        api.body(a, True)
    assert providers.stall_timeout(a) == 86400 and providers.response_timeout(a) == 300
    timing = [{"type": "reasoning_deadline", "id": "rd_1", "deadline": "2027-01-01T00:00:00Z", "reason": "activated"},
              {"type": "current_time_reminder", "id": "ctr_1", "current_time": "2026-12-31T00:01:00Z"},
              {"type": "clock_call", "id": "cc_1", "call_id": "tick"},
              {"type": "clock_call_output", "id": "cco_1", "call_id": "tick", "output": "2026-12-31T00:02:00Z"}]
    output = [*timing, {"type": "reasoning", "id": "r", "encrypted_content": "opaque"},
              {**say("Checking"), "phase": "commentary"}, call("bash", 1, command="echo ok")]
    items, calls, _ = api.digest({"output": output})
    assert len(calls) == 1 and calls[0]["name"] == "bash"
    a.items = [*items, api.tool_result(calls[0]["call_id"], "ok")]
    for _ in range(2):
        body = api.body(a, False)
        assert body["reasoning"] == {"experimental": {"persistent": {"deadline": "24h"}}}
        assert body["tools"] == [*a.tools, {"type": "clock"}] and len(a.tools) == 1
        assert body["store"] is False and body["include"] == ["reasoning.encrypted_content"]
        assert body["input"][:4] == timing
        assert body["input"][4]["encrypted_content"] == "opaque"
        assert body["input"][5]["phase"] == "commentary"
    a.cfg["reasoning_effort"] = "max"
    assert providers.stall_timeout(a) == 300 * providers.KEEPALIVE_GRACE
    fixed = api.body(a, False)
    assert fixed["reasoning"] == {"effort": "max"} and fixed["tools"] == a.tools
    assert fixed["input"][0]["type"] == "reasoning" and a.items[:4] == timing
    assert api.body(a, True) == fixed


def test_persistent_deadline_stops_without_retry_or_tool_execution(tmp_path, monkeypatch):
    h = make_session(tmp_path, auth.RESOURCE, model=ASTRA, reasoning_effort="persistent", max_turns=2)
    run = agent.Agent(h)
    replies = []

    def expired():
        replies.append(1)
        return {"status": "incomplete", "incomplete_details": {"reason": "reasoning_deadline_exceeded"},
                "output": [say("Partial answer"), call("bash", 1, command="echo unused")]}

    monkeypatch.setattr(run, "call_model", expired)
    assert run.run() == 1
    assert len(replies) == 1 and "deadline" in meta(h)["finish_summary"].lower()
    assert meta(h)["tool_calls"] == 0 and not providers.Responses().open_calls(transcript(h))
    assert any(it.get("role") == "assistant" for it in transcript(h))


def test_persistent_advanced_validation_checks_actual_endpoint_and_model(client):
    options = {ASTRA: {"reasoning_effort": "persistent"}}
    assert wb.post(client, "advanced", values={"model_options": options})[0] == 200
    assert wb.post(client, "advanced", values={"provider": providers.CHAT})[0] == 400
    assert wb.post(client, "connection", name="Other", config={
        "model": ASTRA, "api_base": "https://other.example/v1", "reasoning_effort": "persistent"})[0] == 400


def use_kimi(model="kimi-k3.1-pro", effort=None):
    for key, value in {"provider": "openai-chat", "api_base": KIMI, "api_key_env": "MOONSHOT_API_KEY",
                       "model": model, "reasoning_effort": effort}.items():
        if value is not None:
            session.save_setting(key, value)


@pytest.mark.parametrize("options, levels", [
    ([{"type": "effort", "values": ["low", "high", "max"]}], "low high max"),
    ([{"type": "toggle"}], "none high"),                            # off, and on at the default level
    ([{"type": "toggle"}, {"type": "effort", "values": ["max", "minimal", "high"]}], "none high max"),
    ([{"type": "effort", "values": ["max", "none", "low"]}], "none low max"),
    ([], ""),                                                       # thinks, but cannot be set
    ([{"type": "budget_tokens", "min": 1024}], None),               # no Freehand setting for a budget
    (None, None), ("toggle", None), ([{"type": "effort", "values": "low"}], None)])
def test_catalog_reasoning_options_become_freehand_levels(options, levels):
    assert modelmetadata.effort_levels(options) == levels


def test_levels_are_kept_per_service_and_looked_up_by_the_api_host():
    def entry(*options):
        return {"reasoning_options": list(options)}
    effort = lambda *values: {"type": "effort", "values": list(values)}         # noqa: E731
    catalog = {"moonshotai": {"api": KIMI, "models": {"kimi-k3": entry(effort("low", "high", "max"))}},
               "resale": {"api": "https://resale.example/v1", "models": {"kimi-k3": entry({"type": "toggle"})}},
               "anthropic": {"models": {"claude-x": entry(effort("low", "max"))}},
               "google-vertex": {"models": {"claude-x@default": entry()}},
               "twins-a": {"api": "https://twins.example/a", "models": {"m": entry(effort("low", "high"))}},
               "twins-b": {"api": "https://twins.example/b", "models": {"m": entry(effort("high", "max"))}},
               "budget": {"api": "https://budget.example", "models": {"m": entry({"type": "budget_tokens"})}},
               "broken": None}
    table = modelmetadata.build_efforts(catalog)
    assert table == {"api.moonshot.ai": {"kimi-k3": "low high max"}, "resale.example": {"kimi-k3": "none high"},
                     "anthropic": {"claude-x": "low max"}, "google-vertex": {"claude-x@default": ""},
                     "twins.example": {"m": "high"}}                # one host, two providers: what both accept

    def look(base, model):
        return modelmetadata.efforts([table], base, model)
    assert look(KIMI, "kimi-k3") == ["low", "high", "max"]
    assert look("https://resale.example/v1", "moonshotai/kimi-k3") == ["none", "high"]
    assert look("https://api.anthropic.com", "claude-x") == ["low", "max"]          # a provider without an address
    assert look("https://aiplatform.googleapis.com/v1/projects/p/locations/global", "claude-x") == []
    assert look("http://127.0.0.1:4000/v1", "kimi-k3") is None                       # a gateway: not known
    assert look("", "kimi-k3") is None and look(KIMI, "") is None
    assert modelmetadata.clean_efforts({"h": {"m": "low max", "bad": "loud", "n": 3}, "x": []}) == {"h": {"m": "low max"}}


def test_the_bundled_snapshot_has_the_levels_the_services_document():
    def look(base, model):
        return modelmetadata.efforts([modelmetadata.bundled_efforts()], base, model)
    assert look(KIMI, "kimi-k3.1-pro") == ["low", "high", "max"]
    assert look("https://open.bigmodel.cn/api/paas/v4", "glm-5.2") == ["none", "high", "max"]
    assert look("https://api.minimax.io/v1", "MiniMax-M3") == ["none", "high"]
    assert look("https://api.minimax.cn/v1", "MiniMax-M4") == ["low", "medium", "high", "xhigh", "max"]


@pytest.mark.parametrize("effort, offered, fitted", [
    ("medium", ["low", "high", "max"], "high"),                     # a tie goes to the higher level
    ("xhigh", ["low", "high", "max"], "max"),
    ("low", ["none", "high"], "high"),                              # never off in place of a level
    ("none", ["low", "high", "max"], "low"),
    ("max", ["none", "low", "medium", "high", "xhigh"], "xhigh"),
    ("high", ["low", "high"], "high"),
    ("high", [], "high")])                                          # cannot be set: left as it is
def test_an_effort_a_model_does_not_take_becomes_the_nearest_it_does(effort, offered, fitted):
    assert session.fit_effort(effort, offered) == fitted


def test_new_sessions_and_model_switches_get_an_effort_the_model_takes(tmp_path):
    use_kimi(effort="medium")
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["reasoning_effort"] == "high" and session.model_efforts(cfg) == ["low", "high", "max"]
    assert session.model_changes({**cfg, "reasoning_effort": "xhigh"}, "kimi-k3.1-pro")["reasoning_effort"] == "max"
    assert "reasoning_effort" not in session.model_changes(cfg, "kimi-k2.7-code")     # set by the model
    assert session.model_efforts(cfg, "kimi-k2.7-code") == []
    assert session.model_efforts({**cfg, "api_base": "http://127.0.0.1:4000/v1"}) == list(ui.EFFORTS)


def test_catalog_sync_stores_the_levels_and_a_model_list_refresh_keeps_them(monkeypatch):
    catalog = {"svc": {"api": "https://svc.example/v1", "models": {"m": {
        "limit": {"context": 1000, "output": 100}, "reasoning_options": [{"type": "toggle"}]}}}}
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: catalog)
    assert session.sync_catalog() == 1
    assert session.model_efforts({"api_base": "https://svc.example/v1"}, "m") == ["none", "high"]
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: {"data": [{"id": "m"}]})
    session.refresh_models("token", "https://svc.example/v1", providers.CHAT)
    assert session.model_efforts({"api_base": "https://svc.example/v1"}, "m") == ["none", "high"]


def test_a_model_list_reads_the_synced_levels_once_however_many_models_it_has(tmp_path, monkeypatch):
    catalog = {"svc": {"api": "https://svc.example/v1", "models": {"m": {
        "limit": {"context": 1000, "output": 100}, "reasoning_options": [{"type": "toggle"}]}}}}
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: catalog)
    assert session.sync_catalog() == 1
    for key, value in {"provider": "openai-chat", "api_base": "https://svc.example/v1", "model": "m"}.items():
        session.save_setting(key, value)
    cfg = session.new_config(tmp_path, interactive=True)
    names = ["m", *(f"other-{i}" for i in range(50))]
    monkeypatch.setattr(ui, "models_now", lambda cfg: names)
    reads, read = [], session.models_cache
    monkeypatch.setattr(session, "models_cache", lambda: reads.append(1) or read())
    efforts = ui.models_reply(cfg)["efforts"]
    # The synced catalog is megabytes: parsed again for every listed model, it held the picker up for seconds.
    assert len(reads) == 1
    assert efforts["m"] == ["none", "high"] and efforts["other-0"] == list(ui.EFFORTS)
    assert efforts == {name: session.model_efforts(cfg, name) for name in names}


def test_a_new_session_looks_its_context_window_up_once(tmp_path, monkeypatch):
    looked, lookup = [], session.context_window
    monkeypatch.setattr(session, "context_window", lambda *a, **kw: looked.append(lookup(*a, **kw)) or looked[-1])
    cfg = session.new_config(tmp_path, interactive=True)
    # Each lookup parses the synced catalog: the second one was for a value that was never used.
    assert looked == [cfg["context_window"]]


def test_the_browser_is_offered_and_may_set_only_the_efforts_of_the_model(client, monkeypatch):
    use_kimi(effort="medium")
    assert client.request("/api/state")[1]["efforts"] == ["low", "high", "max"]
    sid = wb.create(client)
    state = client.request(f"/api/sessions/{sid}")[1]["state"]
    assert state["efforts"] == ["low", "high", "max"] and state["reasoning_effort"] == "high"
    status, error = client.request(f"/api/sessions/{sid}/config", {"key": "reasoning_effort", "value": "medium"})
    assert status == 409 and "low, high or max" in str(error)
    assert client.request(f"/api/sessions/{sid}/config", {"key": "reasoning_effort", "value": "max"})[0] == 200
    changed = client.request(f"/api/sessions/{sid}/config", {"key": "model", "value": "kimi-k2.6"})[1]["state"]
    assert changed["efforts"] == ["none", "high"] and changed["reasoning_effort"] == "high"
    monkeypatch.setattr(ui, "list_models", lambda cfg: ["kimi-k3.1-pro", "kimi-k2.7-code"])
    assert client.request(f"/api/sessions/{sid}/models")[1]["efforts"] == {
        "kimi-k3.1-pro": ["low", "high", "max"], "kimi-k2.7-code": []}


def test_the_command_line_refuses_an_effort_the_model_does_not_take(tmp_path, monkeypatch, capsys):
    use_kimi()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "run_print", lambda *a, **kw: pytest.fail("must not start a session"))
    assert cli.main(["--effort", "medium", "-p", "hi"]) == 2
    assert "kimi-k3.1-pro takes the reasoning effort low, high, max" in capsys.readouterr().err
    assert cli.main(["--model", "kimi-k2.7-code", "--effort", "high", "-p", "hi"]) == 2
    assert "cannot be set" in capsys.readouterr().err


def test_names_said_for_the_levels():
    assert ui.effort_label("none", ["none", "high"]) == "off" and ui.effort_label("high", ["none", "high"]) == "on"
    assert ui.effort_label("high", ["none", "high", "max"]) == "high"
    assert ui.efforts_text(["low", "high", "max"]) == "low, high or max"


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-haiku-5-5"])
def test_claude_turns_thinking_off_for_none_instead_of_sending_an_effort_it_rejects(model):
    params = providers.Anthropic().params(_dummy_agent(model, "https://api.anthropic.com", effort="none"))
    assert params["thinking"] == {"type": "disabled"} and "output_config" not in params


@pytest.mark.parametrize("effort", ["none", "high"])
def test_mistral_medium_35_cli_accepts_documented_efforts(tmp_path, monkeypatch, effort):
    monkeypatch.chdir(tmp_path)
    captured = []

    def run_print(task, cwd, overrides, *args, **kwargs):
        cfg = session.new_config(cwd, interactive=False, overrides=overrides)
        captured.append(cfg)
        return 0

    monkeypatch.setattr(cli, "run_print", run_print)
    assert cli.main(["--provider", "openai-chat", "--api-base", "https://api.mistral.ai/v1",
                     "--model", "mistral-medium-3.5", "--effort", effort, "-p", "hi"]) == 0
    assert captured[0]["reasoning_effort"] == effort
    assert session.model_efforts(captured[0]) == ["none", "high"]
    agent = _dummy_agent(captured[0]["model"], captured[0]["api_base"], effort=effort)
    assert providers.Chat().body(agent)["reasoning_effort"] == effort


@pytest.mark.parametrize("effort", ["low", "medium", "xhigh", "max"])
def test_mistral_medium_35_cli_rejects_unsupported_efforts(tmp_path, monkeypatch, capsys, effort):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "run_print", lambda *a, **kw: pytest.fail("must not start a session"))
    assert cli.main(["--provider", "openai-chat", "--api-base", "https://api.mistral.ai/v1",
                     "--model", "mistral-medium-3.5", "--effort", effort, "-p", "hi"]) == 2
    assert "takes the reasoning effort none, high" in capsys.readouterr().err


def test_mistral_medium_35_defaults_fit_without_changing_other_services(tmp_path):
    overrides = {"provider": "openai-chat", "api_base": "https://api.mistral.ai/v1",
                 "model": "mistral-medium-3.5"}
    cfg = session.new_config(tmp_path, interactive=False, overrides=overrides)
    assert cfg["reasoning_effort"] == "high"
    cfg = session.new_config(tmp_path, interactive=False, overrides={**overrides, "reasoning_effort": "none"})
    assert cfg["reasoning_effort"] == "none"
    assert session.model_efforts({**cfg, "api_base": "https://gateway.example/v1"}) == list(ui.EFFORTS)
    assert session.model_efforts({**cfg, "api_base": "https://api.cortecs.ai/v1"}) == []
