"""The real Sound page and HTTP routes, with Codex and the audio device replaced offline."""
from __future__ import annotations

import pytest

from fakes import FakeResponses
from freehand import sound
import test_web_e2e as e2e

chrome_page = e2e.chrome_page
CLIP = "ab" * 16


@pytest.fixture()
def studio(tmp_path, chrome_page, monkeypatch):
    page = chrome_page
    actions, downloads = [], []
    state = {"state": "idle", "message": "", "clips": []}

    def request(self, data):
        actions.append(data)
        if data["action"] == "check":
            return {"available": True, "speech": True}
        if data["action"] == "voices":
            return {"voices": [{"id": "first", "description": "English"},
                               {"id": "second", "description": "Korean <b>natural</b>"}]}
        if data["action"] == "start":
            state.update(state="running")
        if data["action"] == "stop":
            state.update(state="stopped", message="Stopped locally")
        return state

    def wav(self, clip_id):
        downloads.append(clip_id)
        return b"offline fixture"

    monkeypatch.setattr(sound, "SUPPORTED", True)
    monkeypatch.setattr(sound.Sound, "request", request)
    monkeypatch.setattr(sound.Sound, "wav", wav)
    page.call("Page.addScriptToEvaluateOnNewDocument", {
        "source": "Object.defineProperty(navigator, 'language', {value: 'en-US', configurable: true})",
    })
    model = FakeResponses([])
    httpd = e2e._serve_page(tmp_path, model, page)
    try:
        page.wait_for("$('sound-launch').offsetWidth > 0")
        page.eval("""
            window.part = name => dialog.querySelector('.sound-' + name);
            window.edit = (name, value) => {
                const node = part(name);
                node.value = value;
                node.dispatchEvent(new Event(node.tagName === 'SELECT' ? 'change' : 'input'));
            };
        """)
        assert not actions
        yield page, actions, downloads, state
        assert not model.requests and not page.exceptions
    finally:
        httpd.shutdown()
        httpd.server_close()
        model.close()


def test_sound_keeps_drafts_private_and_plays_only_on_request(studio):
    page, actions, downloads, state = studio
    page.eval("setInput('unrelated draft'); $('sound-launch').click()")
    page.wait_for("part('prompt') && dialog.open")
    page.eval("edit('prompt', 'rain'); edit('kind', 'ambience'); edit('seconds', 181)")
    assert page.eval("part('start').disabled")
    page.eval("edit('seconds', 2.5)")
    page.wait_for("!part('start').disabled")
    page.eval("part('start').click(); part('start').click()")
    page.wait_for("!part('stop').hidden")
    assert [a for a in actions if a["action"] == "start"] == [
        {"action": "start", "kind": "ambience", "prompt": "rain", "seconds": 2.5}]
    state.update(state="done", clips=[{"id": CLIP, "seconds": 2.5, "kind": "ambience", "created": 1700000000}])
    page.wait_for("part('preview').offsetWidth > 0")
    assert not downloads
    page.eval("""
        HTMLMediaElement.prototype.play = async function() { window.played = this.src; };
        document.addEventListener('click', event => {
            if (event.target.download) { event.preventDefault(); window.saved = event.target.download; }
        }, true);
        const revoke = URL.revokeObjectURL;
        URL.revokeObjectURL = url => { window.revoked = url; revoke(url); };
        part('preview').click();
    """)
    page.wait_for("window.played?.startsWith('blob:') && !part('save').disabled")
    assert page.eval("dialog.querySelector('audio').controls")
    page.eval("part('save').click()")
    assert page.eval("window.saved") == f"sound-{CLIP}.wav"
    assert downloads == [CLIP]
    page.eval("part('close').click()")
    page.wait_for("!dialog.open && window.revoked === window.played")
    assert page.eval("input.value") == "unrelated draft"


def test_sound_slash_prefill_speech_search_and_stop_after_reopening(studio):
    page, actions, _, _ = studio
    page.set_viewport(360, 680)
    page.eval("setInput('/sound Read this'); keepDraft(); saveDrafts(); send('queue')")
    page.wait_for("part('prompt')?.value === 'Read this' && !part('check').disabled")
    assert not page.eval("input.value || JSON.stringify(localStorage).includes('Read this')")
    page.eval("part('check').click(); edit('kind', 'speech')")
    page.wait_for("part('connection').textContent.includes('available')")
    assert page.eval("part('start').disabled && dialog.scrollWidth <= dialog.clientWidth")
    assert {a["action"] for a in actions} == {"status", "check"}
    page.eval("part('voices').click()")
    page.wait_for("part('voice').options.length === 3")
    page.eval("edit('search', 'kOREAN'); edit('voice', 'second')")
    assert page.eval("part('voice').options.length === 2 && !part('speech').querySelector('b')")
    assert page.eval("dialog.scrollWidth <= dialog.clientWidth && dialog.offsetWidth <= innerWidth")
    page.eval("part('start').click()")
    page.wait_for("!part('stop').hidden")
    assert [a for a in actions if a["action"] == "start"] == [
        {"action": "start", "kind": "speech", "voice": "second", "prompt": "Read this", "seconds": 3}]
    page.eval("part('close').click()")
    page.wait_for("!dialog.open")
    assert all(a["action"] != "stop" for a in actions)
    page.eval("$('sound-launch').click()")
    page.wait_for("part('stop')?.offsetWidth > 0")
    assert page.eval("!part('prompt').value && !part('voice').value")
    page.eval("part('stop').click()")
    page.wait_for("part('status').textContent === 'Stopped locally' && part('stop').hidden")
    assert actions[-1] == {"action": "stop"}


def test_sound_suggestions_and_retry_do_not_post_a_chat_message(studio):
    page, actions, _, _ = studio
    page.eval("""
        setInput('/sou private cue', 4);
        suggest();
        view.popupPick(view.popupItems.find(item => item.key === '/sound'));
    """)
    page.wait_for("dialog.open && part('prompt')?.value === 'private cue' && !part('check').disabled")
    assert not page.eval("input.value")
    page.eval("part('close').click()")
    page.wait_for("!dialog.open")
    page.eval("drawHistory([{type:'user', n:0, text:' /Sound private retry'}, "
              "{type:'turn_end', status:'error', turn:1}]); log.querySelector('.again').click()")
    page.wait_for("dialog.open && part('prompt')?.value === 'private retry' && !part('check').disabled")
    assert actions == [{"action": "status"}, {"action": "status"}]
