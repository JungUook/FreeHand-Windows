"""Policy rejections must not turn into another submission via transport compatibility fallbacks."""
from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

from freehand.runtime import providers, wsclient


FLAGGED = "Invalid prompt: your prompt was flagged as potentially violating our usage policy."
REJECTION = {"code": "invalid_prompt", "type": "invalid_request_error", "message": FLAGGED}


@pytest.mark.parametrize("code, body", [
    ("content_policy_violation", None),
    ("invalid_prompt", FLAGGED),
    ("unknown_error", {"error": {"message": FLAGGED}}),
    (None, {"response": {"error": {"code": "safety_violation"}}}),
    (None, {"error": {"type": "content_policy_violation"}}),
    (None, {"error": {"innererror": {"code": "ResponsibleAIPolicyViolation"}}}),
    (None, {"detail": json.dumps({"error": REJECTION})}),
    (None, json.dumps([{"error": "Your request was rejected by our safety system."}])),
])
def test_explicit_policy_signal_wins_over_generic_code(code, body):
    assert providers.policy_blocked(code, body)
    assert providers.policy_code(code, body) == "content_policy_violation"


@pytest.mark.parametrize("code, body", [("invalid_prompt", None), (None, '{"error":{"code":"invalid_prompt"}}'),
                                        (None, {"error": {"message": "Invalid prompt: input must be a string."}})])
def test_invalid_input_is_terminal_without_implying_policy(code, body):
    assert providers.policy_code(code, body) == "invalid_prompt"
    assert not providers.policy_blocked(code, body)


@pytest.mark.parametrize("body", [
    "Invalid prompt_cache_key",
    "The request timed out.",
    "The content policy parameter is unknown.",
    {"error": {"message": "rate limit exceeded"}, "input": FLAGGED},
    json.dumps({"error": {"code": "policy_capacity_unavailable"}, "output": [{"message": FLAGGED}]}),
    {"error": {"code": "invalid_request_error", "message": "missing tool output"}},
])
def test_policy_checks_ignore_content_and_unrelated_errors(body):
    assert providers.policy_code(None, body) is None


def _agent():
    return SimpleNamespace(
        cfg={"model": "fake", "api_base": "https://invalid.example", "prompt_cache_key": False,
             "mid_turn_steering": True},
        steerable=True,
        _on_stream=lambda *args: None,
        sending=lambda *args: None,
        fallback_http=lambda *_: pytest.fail("a rejected prompt must not be submitted again"),
    )


@pytest.mark.parametrize("data", [
    REJECTION,
    {"code": "invalid_prompt", "message": FLAGGED},
    {"type": "response.failed", "response": {"error": REJECTION}},
    {"type": "error", "error": FLAGGED},
    {"type": "response.completed", "response": {"status": "completed", "error": REJECTION}},
    {"type": "response.incomplete", "response": {"status": "incomplete", "error": REJECTION}},
    {"type": "response.incomplete", "response": {"status": "incomplete",
                                                  "incomplete_details": {"reason": "content_filter"}}},
])
def test_responses_and_websockets_share_terminal_outcome(monkeypatch, data):
    lines = io.BytesIO(b"data: " + json.dumps(data).encode() + b"\n\n")
    with pytest.raises(providers.StreamFailure) as sse:
        providers.read_stream(lines)
    assert providers.policy_blocked(sse.value.code, sse.value.body)
    sends = []
    socket = SimpleNamespace(send_json=sends.append, recv_json=iter([data]).__next__, close=lambda: None)
    monkeypatch.setattr(wsclient, "WebSocket", lambda *a, **kw: socket)
    with pytest.raises(providers.StreamFailure) as ws:
        providers.Responses().send_ws(_agent(), "https://invalid.example", {}, {})
    assert providers.policy_blocked(ws.value.code, ws.value.body)
    assert len(sends) == 1


def test_bare_chat_error_is_terminal_before_eof():
    lines = io.BytesIO(b"data: " + json.dumps(REJECTION).encode() + b"\n\n")
    with pytest.raises(providers.StreamFailure) as error:
        providers.Chat().read_stream(lines, _agent())
    assert error.value.code == "invalid_prompt"


@pytest.mark.parametrize("event", [
    {"type": "response.refusal.done", "refusal": "declined"},
    {"type": "response.content_part.done", "part": {"type": "refusal"}},
    {"type": "response.output_item.done", "item": {"type": "message", "content": [{"type": "refusal"}]}},
])
def test_refusal_followed_by_eof_cannot_be_retried(monkeypatch, event):
    lines = io.BytesIO(b"data: " + json.dumps(event).encode() + b"\n\n")
    assert providers.read_stream(lines)["refusal"] == {"type": "refusal"}
    socket = SimpleNamespace(send_json=lambda *_: None, recv_json=iter([event]).__next__, close=lambda: None)
    monkeypatch.setattr(wsclient, "WebSocket", lambda *a, **kw: socket)
    result = providers.Responses().send_ws(_agent(), "https://invalid.example", {}, {})
    assert result["refusal"] == {"type": "refusal"}


def test_chat_refusal_before_finish_reason_is_terminal():
    lines = io.BytesIO(b'data: {"choices":[{"delta":{"refusal":"declined"}}]}\n\n')
    assert providers.Chat().read_stream(lines, _agent())["refusal"] == {"type": "refusal"}


def test_quoted_output_is_not_a_policy_signal(monkeypatch):
    output = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": FLAGGED}]}
    events = [{"type": "response.output_text.delta", "delta": FLAGGED},
              {"type": "response.completed", "response": {"status": "completed", "output": [output]}}]
    lines = io.BytesIO(b"".join(b"data: " + json.dumps(d).encode() + b"\n\n" for d in events))
    assert providers.read_stream(lines)["output"] == [output]
    socket = SimpleNamespace(send_json=lambda *_: None, recv_json=iter(events).__next__, close=lambda: None)
    monkeypatch.setattr(wsclient, "WebSocket", lambda *a, **kw: socket)
    assert providers.Responses().send_ws(_agent(), "https://invalid.example", {}, {})["output"] == [output]
    chunk = {"choices": [{"delta": {"content": FLAGGED}, "finish_reason": "stop"}]}
    lines = io.BytesIO(b"data: " + json.dumps(chunk).encode() + b"\n\n")
    assert providers.Chat().read_stream(lines, _agent())["output"]["content"] == FLAGGED


@pytest.mark.parametrize("data", [FLAGGED, json.dumps(FLAGGED), json.dumps(REJECTION)])
def test_sse_error_is_not_a_dropped_connection(data):
    for read in (providers.read_stream, lambda f: providers.Chat().read_stream(f, _agent())):
        with pytest.raises(providers.StreamFailure) as exc:
            read(io.BytesIO(f"event: error\ndata: {data}\n\n".encode()))
        assert providers.policy_blocked(exc.value.code, exc.value.body)


def test_bare_error_in_http_200_is_not_a_dropped_connection():
    with pytest.raises(providers.StreamFailure) as exc:
        providers.check_json_reply(REJECTION, lambda d: False)
    assert providers.policy_blocked(exc.value.code, exc.value.body)


def test_explicit_steering_rejection_stops_the_chain(monkeypatch):
    data = {"type": "response.steer.failed", "error": REJECTION}
    socket = SimpleNamespace(send_json=lambda *_: None, recv_json=iter([data]).__next__, close=lambda: None)
    monkeypatch.setattr(wsclient, "WebSocket", lambda *a, **kw: socket)
    with pytest.raises(providers.StreamFailure) as exc:
        providers.Responses().send_ws(_agent(), "https://invalid.example", {}, {})
    assert exc.value.code == "invalid_prompt"


def test_websocket_upgrade_refusal_cannot_trigger_a_second_request(monkeypatch):
    provider = providers.Responses()
    monkeypatch.setattr(provider, "body", lambda *args: {})

    def refuse(*args):
        raise wsclient.HandshakeError(403, json.dumps({"error": REJECTION}), {})

    monkeypatch.setattr(provider, "send_ws", refuse)
    with pytest.raises(providers.HTTPStatusError) as error:
        provider.send(_agent(), None, "none")
    assert error.value.status == 403


def test_stream_options_workaround_skips_rejected_prompts(monkeypatch):
    chat = providers.Chat()
    monkeypatch.setattr(chat, "body", lambda *args: {"stream_options": {"include_usage": True}})
    sends = []

    def refuse(*args):
        sends.append(True)
        raise providers.HTTPStatusError(400, json.dumps({"error": dict(REJECTION, param="stream_options")}))

    monkeypatch.setattr(providers, "_post", refuse)
    with pytest.raises(providers.HTTPStatusError):
        chat.send(_agent(), None, "none")
    assert sends == [True]


def test_filtered_json_never_exposes_partial_tools():
    data = {"status": "incomplete", "incomplete_details": {"reason": "content_filter"},
            "output": [{"type": "function_call", "name": "bash"}]}
    with pytest.raises(providers.StreamFailure) as error:
        providers.check_json_reply(data, lambda d: True)
    assert providers.policy_blocked(error.value.code, error.value.body) and "bash" not in error.value.body
