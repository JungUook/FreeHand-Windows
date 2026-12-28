"""In-memory offsets, question previews and a bounded recent tail of an append-only session journal."""
from __future__ import annotations

import bisect
import json
import os
import threading
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

PAGE_SIZE = 48
PAGE_TURNS = 32
PAGE_BYTES = 512 * 1024
TAIL_ROWS = 420
VISIBLE = {"user", "assistant", "tool_call", "tool_result", "reasoning", "transcript_edit", "interrupt",
           "changes", "compaction", "compaction_failed", "refusal", "turn_end", "turn_resume", "finish"}


class StalePage(ValueError):
    pass


class Record(NamedTuple):
    offset: int
    size: int
    kind: str
    image: int


class Page(NamedTuple):
    events: list[dict[str, Any]]
    first: int
    images: dict[int, int]  # position in events -> original image offset, including rewound attachments
    before: str | None
    parent: dict[str, Any] | None
    previews: list[dict[str, Any]]


class HistoryIndex:
    def __init__(self, folder: Path):
        self.path = folder / "log" / "journal.jsonl"
        self.lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self.rows: list[Record] = []
        self.starts: list[int] = []
        self.sent: list[int] = []
        self.previews: list[dict[str, Any]] = []
        self.tail: OrderedDict[int, dict[str, Any]] = OrderedDict()
        self.images = self.offset = 0
        self.identity = self.modified = None
        self.version = uuid.uuid4().hex

    def _update(self, file: BinaryIO) -> None:
        from freehand.export import user_text

        stat = os.fstat(file.fileno())
        identity = (stat.st_dev, stat.st_ino)
        if (self.identity != identity or stat.st_size < self.offset
                or (stat.st_size == self.offset and stat.st_mtime_ns != self.modified)):
            self._reset()
        self.identity, self.modified = identity, stat.st_mtime_ns
        file.seek(self.offset)
        while self.offset < stat.st_size:
            raw = file.readline(stat.st_size - self.offset)
            if not raw:
                break
            pos = self.offset
            try:
                event = json.loads(raw)
            except ValueError:
                if not raw.endswith(b"\n"):
                    break  # retry a partial record on the next read
                self.offset += len(raw)
                continue
            self.offset += len(raw)
            while self.tail and self.offset - next(iter(self.tail)) > PAGE_BYTES:
                self.tail.popitem(last=False)
            kind = event.get("kind") if isinstance(event, dict) else None
            if kind == "rewind":
                n = int(event.get("users") or 0)
                if 0 <= n < len(self.starts):
                    del self.sent[bisect.bisect_left(self.sent, self.starts[n]):]
                    while self.tail and next(reversed(self.tail)) >= self.rows[self.starts[n]].offset:
                        self.tail.popitem()
                    del self.rows[self.starts[n]:]
                    del self.starts[n:]
                    del self.previews[n:]
                    self.version = uuid.uuid4().hex
                # Rewound images still occupy their original slots on disk.
                continue
            if not isinstance(kind, str) or kind not in VISIBLE:
                continue
            if kind == "finish" and event.get("status") != "error":
                continue
            image = self.images
            if kind == "user":
                self.images += int(event.get("images") or 0)
                if not event.get("context_only"):
                    self.sent.append(len(self.rows))
                if not event.get("queued") and not event.get("context_only"):
                    self.starts.append(len(self.rows))
                    self.previews.append({"text": user_text(str(event.get("text", "")))[:240],
                                          "at": event.get("ts") or 0})
            self.rows.append(Record(pos, len(raw), kind, image))
            if len(raw) <= PAGE_BYTES:
                self.tail[pos] = event
                if len(self.tail) > TAIL_ROWS:
                    self.tail.popitem(last=False)

    def _read(self, file: BinaryIO, record: Record) -> dict[str, Any]:
        if record.offset in self.tail:
            return self.tail[record.offset]
        file.seek(record.offset)
        return json.loads(file.read(record.size))

    def asked_count(self) -> int | None:
        """Reuse an open page's index, including appends and rewinds. Cold callers can scan just user records."""
        with self.lock:
            if self.identity is None:
                return None
            try:
                with self.path.open("rb") as file:
                    self._update(file)
            except FileNotFoundError:
                self._reset()
            return len(self.starts)

    def image_slots(self, n: int) -> slice | None:
        """Look up one message before a rewind without reading any tool output."""
        with self.lock:
            try:
                with self.path.open("rb") as file:
                    self._update(file)
                    if not 0 <= n < len(self.starts):
                        return None
                    record = self.rows[self.starts[n]]
                    count = int(self._read(file, record).get("images") or 0)
                    return slice(record.image, record.image + count) if count else None
            except FileNotFoundError:
                return None

    def page(self, before: str | None = None, *, sent_only: bool = False) -> Page:
        with self.lock:
            try:
                file = self.path.open("rb")
            except FileNotFoundError:
                self._reset()
                if before is not None:
                    raise StalePage
                return Page([], 0, {}, None, None, [])
            with file:
                self._update(file)
                end = len(self.rows)
                if before is not None:
                    version, _, index = before.partition(".")
                    if version != self.version or not index.isascii() or not index.isdigit() or len(index) > 16:
                        raise StalePage
                    if not 0 < int(index) <= end:
                        raise StalePage
                    end = int(index)
                if sent_only:
                    # One long turn can span hundreds of screenfuls of commands. Recall only actual inputs.
                    stop = bisect.bisect_left(self.sent, end)
                    indices = self.sent[max(0, stop - PAGE_TURNS):stop]
                    events = [self._read(file, self.rows[i]) for i in indices]
                    images = {n: self.rows[i].image for n, i in enumerate(indices) if events[n].get("images")}
                    cursor = f"{self.version}.{indices[0]}" if stop > PAGE_TURNS else None
                    return Page(events, 0, images, cursor, None, [])
                start = max(0, end - PAGE_SIZE)
                # Prefer whole turns. A single Persistent turn may itself span hundreds of calls.
                turn = bisect.bisect_left(self.starts, start)
                stop = bisect.bisect_left(self.starts, end)
                turn = max(turn, stop - PAGE_TURNS)
                if turn < stop:
                    last = self.rows[end - 1]
                    earliest = last.offset + last.size - PAGE_BYTES
                    while turn + 1 < stop and self.rows[self.starts[turn]].offset < earliest:
                        turn += 1
                if turn < stop and (start or turn):
                    start = self.starts[turn]
                # Keep an interruption with the answer it cuts, and a result with its call. Context edits
                # can appear between them. Never absorb a preceding turn just to reach the page size.
                while start and self.rows[start].kind in ("interrupt", "turn_end", "changes"):
                    start -= 1
                if start and self.rows[start].kind in ("tool_result", "transcript_edit", "reasoning"):
                    call = start - 1
                    while call and self.rows[call].kind in ("transcript_edit", "reasoning"):
                        call -= 1
                    if self.rows[call].kind == "tool_call":
                        start = call
                first = bisect.bisect_left(self.starts, start)
                parent = None
                if first and (first == len(self.starts) or self.starts[first] != start):
                    parent = self._read(file, self.rows[self.starts[first - 1]])
                events, images = [], {}
                for record in self.rows[start:end]:
                    event = self._read(file, record)
                    if event.get("kind") == "user" and event.get("images"):
                        images[len(events)] = record.image
                    events.append(event)
                cursor = f"{self.version}.{start}" if start else None
                return Page(events, first, images, cursor, parent, [] if before else self.previews[:first])
