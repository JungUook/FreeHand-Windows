"""The paged browser view stays equivalent to the full journal, including rewinds and long turns."""
from __future__ import annotations

import json

import pytest

from freehand import control, export, history_pages
import test_workbench as wb

client = wb.client


def pages(client, sid):
    path = f"/api/sessions/{sid}"
    code, page = client.request(path, headers={"X-Freehand-History": "page"})
    assert code == 200 and "state" in page
    while True:
        assert len(page["history"]) <= history_pages.PAGE_SIZE + 3
        yield page
        if not page["before"]:
            break
        code, page = client.request(path + "/history?before=" + page["before"])
        assert code == 200 and "state" not in page


def test_older_output_is_not_read_on_open_and_cursors_survive_appends(client, monkeypatch):
    sid = wb.create(client)
    c = client.hub.controller(sid)
    journal = c.agent.journal
    journal("user", text="first")
    journal("tool_call", tool="bash", args='{"command":"echo hello"}')
    journal("tool_result", tool="bash", exit_code=0)
    for i in range(150):
        journal("user", text=f"msg {i}")
        journal("assistant", text=f"reply {i}")
        journal("turn_end", status="replied")
    c.mine()
    calls = []
    monkeypatch.setattr(export, "bash_output", lambda e: calls.append(e) or "hello")
    monkeypatch.setattr(export, "_known_calls", lambda d: pytest.fail("loaded the full transcript"))
    stream = pages(client, sid)
    newest = next(stream)
    assert newest["before"] and not calls
    assert newest["history"][-3]["n"] == 150
    journal("user", text="live")
    c.mine()
    chunks = [newest, *stream]
    assert len(calls) == 1
    combined = [event for chunk in reversed(chunks) for event in chunk["history"]]
    assert combined == control.history(c.dir)[:-1]
    assert c.history_page()["history"][-1]["text"] == "live"


def test_rewind_invalidates_cursor_and_keeps_image_positions(client, monkeypatch):
    monkeypatch.setattr(history_pages, "PAGE_SIZE", 7)
    sid = wb.create(client)
    c = client.hub.controller(sid)
    journal = c.agent.journal
    for i in range(15):
        journal("user", text=f"msg {i}")
        journal("assistant", text=f"reply {i}")
    images = c.dir / "images"
    images.mkdir(exist_ok=True)
    for name in ["0001.png", "0002.png"]:
        (images / name).touch()
    journal("user", text="gone", images=1)
    c.mine()
    stale = c.history_page()["before"]
    journal("rewind", users=14)
    journal("user", text="replaced", images=1)
    journal("user", text="queued", queued=True)
    journal("assistant", text="saved")
    c.mine()
    for token in [stale, "invalid", "../bad", stale.split(".")[0] + ".-1"]:
        assert client.request(f"/api/sessions/{sid}/history?before={token}")[0] == 409
    chunks = list(pages(client, sid))
    result = [event for chunk in reversed(chunks) for event in chunk["history"]]
    assert result == control.history(c.dir)
    assert result[-3]["pictures"] == ["0002.png"] and result[-3]["n"] == 14
    assert c.history_index.image_slots(14) == slice(1, 2)
    assert c.history_index.image_slots(13) is None and c.history_index.image_slots(15) is None
    assert result[-2]["queued"] and "n" not in result[-2]


def test_same_timestamp_keeps_attachments_with_their_messages(client, monkeypatch):
    monkeypatch.setattr(history_pages, "PAGE_SIZE", 3)
    sid = wb.create(client)
    c = client.hub.controller(sid)
    journal = c.agent.journal
    images = c.dir / "images"
    images.mkdir(exist_ok=True)
    for i in range(1, 6):
        (images / f"{i:04}.png").touch()
    # The journal rounds to milliseconds. A timestamp need not be unique even within one page.
    journal("user", text="first", images=1, ts=42)
    journal("user", text="plain", ts=42)
    journal("user", text="gone", images=1, ts=42)
    journal("rewind", users=2)
    journal("user", text="replacement", images=2, ts=42)
    journal("user", text="queued", queued=True, images=1, ts=42)
    journal("user", text="last", ts=42)
    c.mine()
    chunks = list(pages(client, sid))
    assert len(chunks) > 1
    paged = [event for chunk in reversed(chunks) for event in chunk["history"]]
    for history in (paged, control.history(c.dir)):
        assert [e["pictures"] for e in history if e["type"] == "user"] == [
            ["0001.png"], [], ["0003.png", "0004.png"], ["0005.png"], []]
    monkeypatch.setattr(export, "_img", lambda path: path.name)
    html = export.export_html(c.dir)
    assert "0002.png" not in html and "0003.png0004.png" in html and "0005.png" in html


@pytest.mark.parametrize("size", [7, 12, 48])
def test_long_single_turn_has_bounded_pages_with_whole_tools(client, monkeypatch, size):
    monkeypatch.setattr(history_pages, "PAGE_SIZE", size)
    sid = wb.create(client)
    c = client.hub.controller(sid)
    journal = c.agent.journal
    journal("user", text="long task")
    for i in range(80):
        journal("model_call", input_tokens=5000)
        journal("tool_call", tool="clock.curr_time", args=json.dumps({"i": i}))
        if i % 5 == 0:
            journal("transcript_edit", when="mid-turn", tokens_before=100, tokens_after_est=80)
        journal("tool_result", tool="clock.curr_time", text=f"time {i}")
        journal("assistant", text=f"step {i}")
    journal("interrupt")
    c.mine()
    chunks = list(pages(client, sid))
    assert chunks[0]["continuation"]["n"] == 0 and chunks[-1]["continuation"] is None
    assert chunks[0]["previews"][0]["text"] == "long task"
    cursor = chunks[0]["older"]
    assert client.request(f"/api/sessions/{sid}?history=sent&before={cursor}") == (
        200, {"sent": ["long task"], "older": None})
    result = [event for chunk in reversed(chunks) for event in chunk["history"]]
    assert result == control.history(c.dir)
    assert result[-2]["cut"]
    assert [event["output"] for event in result if event["type"] == "tool"] == [f"time {i}" for i in range(80)]


def test_incremental_journal_ignores_partial_writes_and_resets_on_replace(tmp_path):
    index = history_pages.HistoryIndex(tmp_path)
    index.path.parent.mkdir()
    index.path.write_bytes(b'{"kind":"user","text":"one"}\ninvalid\n{"kind":"assistant","text":"two')
    assert len(index.page().events) == 1
    with index.path.open("ab") as file:
        file.write(b'"}\n')
    assert len(index.page().events) == 2
    index.path.write_bytes(b'{"kind":"user","text":"new"}\n')
    assert index.page().events == [{"kind": "user", "text": "new"}]
    with index.path.open("ab") as file:
        file.write(b'{"kind":"assistant","text":"last"}')
    assert index.page().events[-1] == {"kind": "assistant", "text": "last"}
