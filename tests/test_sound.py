"""Only synthetic protocol metadata. No connection to Codex, a voice service or a download host."""
from __future__ import annotations

import contextlib
import io
import json
import os
import threading

import pytest

from freehand import sound, sound_codex as rpc
from repl_driver import wait_until
from test_server import Client

REQUEST = dict(action="start", kind="effect", prompt="a wood click", seconds=1)
HEADER = b"RIFF" + bytes(4) + b"WAVE" + bytes(32)


def link(wav=True):
    return dict(type="resource_link", uri="sediment://test", name="sound-1s-000000000abc." + ("wav" if wav else "dat"),
                size=len(HEADER) if wav else 4, mimeType="audio/wav" if wav else "application/octet-stream",
                _meta={"openai/downloadUrl": "https://sdmnt1.oaiusercontent.com/" + ("wav" if wav else "dat")})


class Fake:
    tools = {rpc.GENERATE, rpc.RESULT, rpc.SPEAK, rpc.VOICES}

    def __init__(self):
        self.calls = []

    def call(self, name, **kwargs):
        self.calls.append((name, kwargs))
        return {"content": [link(), link(False)]}

    def voices(self):
        return [{"id": "public", "description": "English"}]

    def open(self, url, timeout):
        reply = io.BytesIO(HEADER if url.endswith("wav") else b"data")
        reply.status = 200
        return reply


@pytest.fixture()
def fake(monkeypatch):
    client = Fake()
    monkeypatch.setattr(sound, "SUPPORTED", True)
    monkeypatch.setattr(sound.Job, "open", lambda job: contextlib.nullcontext(client))
    monkeypatch.setattr(sound, "build_opener", lambda handler: client)
    return client


def test_account_and_tools_checked_before_use(monkeypatch):
    client = rpc.Connection(None, rpc.Job())
    monkeypatch.setattr(client, "send", lambda **kw: None)
    calls = []
    account = {"type": "apiKey"}
    spec = {"name": rpc.GENERATE, "_meta": {"connector_id": "other"}}

    def request(method, **kw):
        calls.append(method)
        if method == "thread/start":
            assert kw["ephemeral"] and kw["sandbox"] == "read-only" and kw["environments"] == []
        if method == "mcpServerStatus/list":
            assert kw["connectorId"] == rpc.CONNECTOR
        return {"account": account, "thread": {"id": "temp"},
                "data": [{"name": "codex_apps", "tools": {rpc.GENERATE: spec, rpc.RESULT: {
                    "name": rpc.RESULT, "_meta": {"connector_id": rpc.CONNECTOR}}}}]}

    monkeypatch.setattr(client, "request", request)
    with pytest.raises(sound.SoundError, match="Sign in"):
        client.connect("empty")
    assert calls == ["initialize", "account/read"]
    account["type"] = "chatgpt"
    with pytest.raises(sound.SoundError, match="unavailable"):
        client.connect("empty")
    spec["_meta"]["connector_id"] = rpc.CONNECTOR
    client.connect("empty")
    with pytest.raises(sound.SoundError):
        client.call("sound.create_voice")
    assert "turn/start" not in calls and "mcpServer/tool/call" not in calls


@pytest.mark.parametrize("change", [{"kind": "other"}, {"kind": "speech"}, {"prompt": "  "}, {"prompt": "a" * 2001},
                                    *[{"seconds": s} for s in (None, False, "1", float("nan"), .05, 1.23, 180.1)]])
def test_invalid_input_never_connects(fake, change):
    with pytest.raises(sound.SoundError):
        sound.Sound().request({**REQUEST, **change})
    assert not fake.calls


@pytest.mark.parametrize("kind", ["effect", "ambience", "music", "speech"])
def test_routing_and_local_storage(fake, kind):
    s = sound.Sound()
    assert s.request(dict(action="check")) == dict(available=True, speech=True)
    assert s.request(dict(action="voices")) == {"voices": fake.voices()}
    assert s.request(dict(REQUEST, kind=kind, voice="public", source_state="ignored"))["state"] == "running"
    wait_until(lambda: not s.busy(), what="Sound job")
    result = s.request(dict(action="status"))
    assert result["state"] == "done"
    assert len(fake.calls) == 1
    name, args = fake.calls[0]
    assert "source_state" not in args and "prompt" not in json.dumps(result)
    if kind == "speech":
        assert name == rpc.SPEAK and args["voice_id"] == "public"
        assert args["transcript"] == [dict(start=0, end=1, text=REQUEST["prompt"])]
        assert args["transcript_mode"] == "transcript"
    else:
        assert name == rpc.GENERATE and set(args) == {"caption", "seconds"}
        assert REQUEST["prompt"] in args["caption"]["description"]
    clip = result["id"]
    path = s.path(clip)
    assert s.wav(clip) == HEADER and path.with_suffix(".dat").read_bytes() == b"data"
    assert sound.Sound().request(dict(action="status"))["clips"] == result["clips"]
    assert REQUEST["prompt"] not in (path.parent / "info.json").read_text()
    for bad in ("..", "../" + clip, str(path), clip.upper() + "x"):
        with pytest.raises(sound.SoundError):
            s.wav(bad)
    os.link(path, path.with_suffix(".link"))
    with pytest.raises(sound.SoundError):
        s.wav(clip)


def test_unknown_voice_is_rejected(fake):
    with pytest.raises(sound.SoundError, match="catalog"):
        sound.render(fake, rpc.Job(), "speech", "hello", 1, "unlisted")
    assert not fake.calls


def test_pending_unknown_and_errors_never_resubmit(fake, monkeypatch):
    results = iter(["unknown", "pending", "failed"])
    calls = []

    def call(name, **kw):
        calls.append(name)
        return {"content": [{"type": "text", "text": json.dumps(dict(status=next(results), task_id="one"))}]}

    job = rpc.Job()
    monkeypatch.setattr(job.stopped, "wait", lambda delay: None)
    monkeypatch.setattr(fake, "call", call)
    with pytest.raises(sound.SoundError):
        sound.render(fake, job, *sound.validate(REQUEST))
    assert calls == [rpc.GENERATE, rpc.RESULT, rpc.RESULT]


def test_text_receipt_and_shutdown_during_poll(fake, monkeypatch):
    receipt = {"structuredContent": {}, "content": [
        {"type": "text", "text": "Status: pending\nTask ID: task-1\nPoll after 30 seconds"}]}
    assert rpc.payload(receipt) == {"status": "pending", "task_id": "task-1", "poll_after_seconds": "30"}
    started = threading.Event()

    def submit(name, **kw):
        assert name == rpc.GENERATE
        started.set()
        return receipt

    monkeypatch.setattr(fake, "call", submit)
    service = sound.Sound()
    service.request(REQUEST)
    assert started.wait(2)
    service.close()
    assert not service.busy() and service.request(dict(action="status"))["state"] == "stopped"


def test_partial_download_does_not_publish_truncated_clip(fake, monkeypatch):
    item = link()
    item["size"] += 1
    with pytest.raises(sound.SoundError):
        sound.save({"content": [item]}, "effect", 1, rpc.Job())
    assert not sound.recent()
    clip, warning = sound.save({"content": [link()]}, "effect", 1, rpc.Job())
    assert "WAV" in warning and sound.Sound().wav(clip) == HEADER


@pytest.mark.parametrize("url", ["file:///local", "http://sdmnt1.oaiusercontent.com/wav",
                                 "https://sdmnt1.oaiusercontent.com.example.org", "https://user@127.0.0.1/wav"])
def test_no_arbitrary_downloads(tmp_path, fake, monkeypatch, url):
    item = link()
    item["_meta"]["openai/downloadUrl"] = url
    monkeypatch.setattr(fake, "open", lambda *a, **kw: pytest.fail("must not connect"))
    with pytest.raises(sound.SoundError):
        sound.download(item, tmp_path / "clip.wav", rpc.Job())
    with pytest.raises(sound.SoundError):
        sound.NoRedirect().redirect_request()


def test_download_errors_are_private_and_leave_no_recording(fake, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("private URL")

    monkeypatch.setattr(fake, "open", fail)
    s = sound.Sound()
    s.request(REQUEST)
    wait_until(lambda: not s.busy(), what="rejected download")
    result = s.request(dict(action="status"))
    assert result["state"] == "error" and "private URL" not in json.dumps(result) and not result["clips"]
    assert not list((sound.auth.home() / "sounds").iterdir())


def test_web_protects_audio_and_shutdown(tmp_path, fake, monkeypatch):
    client = Client(tmp_path)
    seen = threading.Event()

    def wait(job):
        seen.set()
        job.stopped.wait(5)
        job.check()

    try:
        assert client.request("/api/sound", REQUEST, token=False)[0] == 403
        assert client.request("/api/sound", REQUEST)[0] == 200
        wait_until(lambda: not client.hub.busy(), what="save")
        _, result = client.request("/api/sound", dict(action="status"))
        route = "/api/sound/" + result["id"] + ".wav"
        assert client.request(route, token=False)[0] == 403
        assert client.request(route, headers={"Origin": "https://example.org"})[0] == 403
        assert client.request("/api/sound/other.wav")[0] == 404
        headers, body = client.raw(route)
        assert headers["Content-Type"] == "audio/wav" and headers["Cache-Control"] == "no-store" and body == HEADER
        monkeypatch.setattr(sound.Job, "open", wait)
        assert client.request("/api/sound", REQUEST)[0] == 200 and seen.wait(2)
        assert client.request("/api/ping")[1]["busy"]
        assert client.request("/api/sound", REQUEST)[0] == 400
        assert client.request("/api/sound", dict(action="stop"))[0] == 200
        wait_until(lambda: not client.hub.busy(), what="stop")
        assert client.request("/api/sound", dict(action="status"))[1]["state"] == "stopped"
    finally:
        client.close()
