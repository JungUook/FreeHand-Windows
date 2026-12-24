"""Terminal prompt rejections at the request, recovery, compaction and presentation boundaries."""
from __future__ import annotations

import copy
import json
import threading
from types import SimpleNamespace

import pytest

import fakes
from fakes import load_runtime, make_session, say
from freehand import acp, cli, control, session
from freehand.history_pages import HistoryIndex
from freehand.runtime import calltrace, rejections
from test_compaction import agent as compaction_agent
from test_server import Client


FLAGGED = "Invalid prompt: your prompt was flagged as potentially violating our usage policy."
ERROR = {"code": "invalid_prompt", "message": FLAGGED + " private-response-text"}


def make_agent(tmp_path):
    h = make_session(tmp_path, "https://example.invalid/v1", auth="none")
    mod = load_runtime(h)
    agent = mod.Agent(h)
    agent.start()
    agent.log_to_stderr = False
    agent._sleep = lambda _: pytest.fail("must not schedule another attempt")
    return mod, agent


@pytest.mark.parametrize("status", [200, 400, 401, 403, 422, 429, 503])
def test_policy_beats_all_recovery_and_does_not_mutate_history(tmp_path, status, monkeypatch):
    mod, agent = make_agent(tmp_path)
    sends = []
    events = []
    agent.observer = lambda name, data: events.append(name)
    body = json.dumps({"error": dict(ERROR, message=ERROR["message"] + " reasoning image context length exceeded")})

    def send(a, token, kind):
        sends.append(1)
        assert len(sends) == 1
        a.sending({"model": "gpt-6.3-astra", "service_tier": "priority", "input": [
            {"role": "user", "content": [{"type": "input_image"}, {"type": "input_text", "text": "private-prompt"}]},
            {"type": "function_call_output", "output": "private-output"}],
            "instructions": "private-instructions", "tools": [
                {"type": "function", "name": "bash"}, {"type": "namespace", "name": "clock"},
                {"type": "function", "name": "private-tool"}]}, "input")
        if status == 200:
            raise mod.StreamFailure(None, body, 1)
        raise mod._providers.HTTPStatusError(status, body, 1)

    monkeypatch.setattr(agent.provider, "send", send)
    agent.credentials = lambda force_refresh: (None, "chatgpt")
    agent.items = [say("before edit")]
    agent.save_transcript()
    agent.items = [say("after edit")]
    agent.edited_pending = True
    agent.save_transcript(good=False)
    before = copy.deepcopy(agent.items)
    result, message = agent.run_turn(interactive=True)
    assert result == "error" and "policy" in message and "could not be read" not in message
    assert sends == [1] and "retry" not in events and "transport_fallback" not in events
    assert agent.items == before and agent.edited_pending
    data = agent.diagnostic
    assert data["category"] == "policy" and data["code"] == "invalid_prompt" and data["request"] == 1
    assert data["model"] == "gpt-6.3-astra" and data["tools"] == ["bash", "clock"]
    assert data["fast"] and data["images"] == 1 and data["items"] == 2 and data["stage"] == "turn"
    if status == 200:
        assert data["transport"] == "stream" and "status" not in data
    else:
        assert data["transport"] == "http" and data["status"] == status
    reader = calltrace.Reader(calltrace.trace_dir(agent.h))
    assert reader.check(1) and reader.responses[1][0]["diagnostic"] == data
    assert "private-" not in message + json.dumps(data) + json.dumps(reader.responses)
    assert agent._sending is None


def test_context_and_terminal_receipt_are_scoped_to_one_turn(tmp_path, monkeypatch):
    mod, agent = make_agent(tmp_path)
    count = []

    def send(a, token, kind):
        count.append(1)
        a.sending({"model": "private-deployment", "input": a.items}, "input")
        if len(count) == 1:
            a.journal("tool_result", tool="bash", exit_code=2, output="private-path")
            raise mod.StreamFailure("invalid_prompt", '{"message":"Bad field"}')
        return {"status": "completed", "output": [say("finished")], "usage": {}}

    monkeypatch.setattr(agent.provider, "send", send)
    status, message = agent.submit("A")
    assert status == "error" and "policy" not in message and "rejected" in message
    diag = agent.diagnostic
    assert diag["last_tool"] == "bash" and diag["exit_code"] == 2 and "private" not in json.dumps(diag)
    assert diag["category"] == "invalid_prompt" and "exit 2" in rejections.details(diag)
    assert control.history(agent.h)[-1]["diagnostic"] == diag
    assert len(count) == 1
    assert agent.submit("B") == ("replied", "finished")
    assert agent.receipt() == {} and len(count) == 2


@pytest.mark.parametrize("forced", [False, True])
@pytest.mark.parametrize("rejection", ["policy", "refusal", "filter"])
def test_summary_rejection_does_not_resubmit_original(tmp_path, forced, rejection, monkeypatch):
    a, mod = compaction_agent(tmp_path, compaction={"enabled": not forced})
    original = copy.deepcopy(a.items)
    calls = []

    def send(request, token, kind):
        calls.append(a._compacting)
        if not a._compacting:
            assert forced and len(calls) == 1
            raise mod._providers.HTTPStatusError(400, '{"error":{"code":"context_length_exceeded"}}')
        request.sending({"model": "gpt-6.3-astra", "input": request.items}, "input")
        if rejection == "policy":
            raise mod.StreamFailure("invalid_prompt", json.dumps({"error": ERROR}))
        if rejection == "filter":
            return {"status": "incomplete", "incomplete_details": {"reason": "content_filter"}, "output": []}
        return {"status": "completed", "refusal": {"type": "refusal"}, "output": []}

    monkeypatch.setattr(a.provider, "send", send)
    status, result = a.run_turn(interactive=True)
    assert calls == ([False, True] if forced else [True])
    assert status == "error" and "summary request" in result and "policy" in result
    assert a.diagnostic["stage"] == "compaction" and a.items == original and not a._compacting


@pytest.mark.parametrize("kind", ["turn_end", "finish"])
def test_legacy_history_recognizes_rejection_without_rewriting_journal(tmp_path, kind):
    log = tmp_path / "log"
    log.mkdir()
    path = log / "journal.jsonl"
    message = "example.invalid sent a reply that could not be read: " + FLAGGED + " private-error"
    records = [dict(kind="user", text="start"), dict(kind=kind, status="error", summary=message)]
    raw = "".join(json.dumps(r) + "\n" for r in records).encode()
    path.write_bytes(raw)
    for events in (control.history(tmp_path), control.history(tmp_path, HistoryIndex(tmp_path).page())):
        assert events[-1]["diagnostic"] == {"category": "policy"}
        assert "private-error" not in json.dumps(events) and "could not be read" not in events[-1]["summary"]
    assert path.read_bytes() == raw


def test_tampered_receipt_does_not_expose_unrecognized_fields():
    untrusted = dict(category="policy", code="private", last_tool="private", status="private", items=False,
                     stage="private", model="private", tools=["private", "bash"], prompt="private", mode="private")
    assert rejections.clean(untrusted) == {"category": "policy", "tools": ["bash"]}


def test_acp_reports_refusal_instead_of_retriable_internal_error(tmp_path):
    messages = []
    conv = acp.Conversation(SimpleNamespace(dir=tmp_path, listeners=[]), None, messages.append)
    conv.active = True
    conv.event({"type": "turn_end", "status": "error", "diagnostic": {"category": "policy"},
                "summary": "The service flagged this request."})
    assert conv.status == "stopped_refusal" and not conv.not_sent
    assert "flagged" in str(messages)


def test_cli_inspects_old_failed_requests_without_printing_the_request(tmp_path, capsys):
    d = session.create(tmp_path, interactive=True)
    trace = calltrace.Trace(calltrace.trace_dir(d))
    body = {"model": "gpt-6.3-astra", "instructions": "private-instructions", "tools": [{"name": "clock"}],
            "input": [fakes.call("bash", 1, command="private-command"), {"type": "function_call_output",
                       "output": "private-output"}], "reasoning": {"effort": "disabled"}}
    n = trace.request(body, "input", 1)
    trace.response(n, False, code="invalid_prompt", error=json.dumps({"error": ERROR}))
    assert cli.main(["trace", d.name, "--diagnostics"]) == 0
    text = capsys.readouterr().out
    assert "request #1" in text and "policy" in text and "persistent" in text and "last tool bash" in text
    assert "private" not in text and str(tmp_path) not in text
    assert cli.main(["trace", d.name, "--request", "1", "--diagnostics"]) == 2
    assert not capsys.readouterr().out
    trace.blobs.unlink()
    assert cli.main(["trace", d.name, "--diagnostics"]) == 0
    text = capsys.readouterr().out
    assert "invalid_prompt" in text and "request #1" in text and "policy" in text and "private" not in text


def test_cli_diagnostics_streams_metadata_without_reading_new_request_bodies(tmp_path, monkeypatch, capsys):
    d = session.create(tmp_path, interactive=True)
    trace = calltrace.Trace(calltrace.trace_dir(d))
    n = trace.request({"input": ["private prompt"]}, "input", 1)
    trace.response(n, False, diagnostic={"category": "policy", "transport": "http", "status": 403})
    trace.response("private-id", False, diagnostic={"category": "policy", "request": "private"})
    monkeypatch.setattr(calltrace, "Reader", lambda _: pytest.fail("must not load blobs"))
    assert cli.main(["trace", d.name, "--diagnostics"]) == 0
    text = capsys.readouterr().out
    assert "request #1" in text and "HTTP 403" in text and "private" not in text


@pytest.mark.parametrize("mode", ["loop", "goal", "queue"])
def test_rejection_stops_background_work_and_returns_queued_input(tmp_path, monkeypatch, mode):
    received, release = threading.Event(), threading.Event()

    def rejected(response):
        received.set()
        release.wait(10)
        yield {"type": "response.failed", "response": {"error": ERROR}}

    monkeypatch.setattr(fakes, "stream_events", rejected)
    api = fakes.FakeResponses([[]])
    client = Client(tmp_path / "project")
    try:
        session.save_setting("api_base", api.url)
        session.set_trust(client.hub.cwd, True)
        ctl = client.hub.create(client.hub.cwd)
        events = []
        ctl.listeners.append(events.append)
        if mode == "queue":
            assert ctl.send("start") == "started"
            assert received.wait(10)
            assert ctl.send("later", mode="queue") == "queued"
        else:
            opts = {"interval": 60, "recover": True} if mode == "loop" else {"rounds": 3}
            payload = dict(action="start", mode=mode, text="check", **opts)
            assert client.request(f"/api/sessions/{ctl.dir.name}/jobs", payload)[0] == 200
            assert received.wait(10)
            path = ctl.cycle.path
        release.set()
        ctl.worker.join(12)
        assert not ctl.busy and not ctl.cycle and len(api.requests) == 1
        assert not any(e["type"] in ("retry", "transport_fallback") for e in events)
        end = next(e for e in events if e["type"] == "turn_end")
        assert end["diagnostic"]["category"] == "policy"
        if mode == "queue":
            assert any(e["type"] == "returned" and e["texts"] == ["later"] for e in events)
        else:
            assert ctl.last_cycle["calls"] == 1
            if mode == "loop":
                assert path is not None and not path.exists()
            else:
                assert path is None
    finally:
        release.set()
        for ctl in client.hub.controllers.values():
            if ctl.busy:
                ctl.interrupt()
                ctl.worker.join(5)
        client.close()
        api.close()
