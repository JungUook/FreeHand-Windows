"""In-memory offsets into an append-only session journal. Never cache command output or message bodies."""
from __future__ import annotations

import bisect
import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

PAGE_SIZE = 48
VISIBLE = {"user", "assistant", "tool_call", "tool_result", "reasoning", "transcript_edit", "interrupt",
           "changes", "compaction", "compaction_failed", "refusal", "turn_end"}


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


class HistoryIndex:
    def __init__(self, folder: Path):
        self.path = folder / "log" / "journal.jsonl"
        self.lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self.rows: list[Record] = []
        self.starts: list[int] = []
        self.images = self.offset = 0
        self.identity = self.modified = None
        self.version = uuid.uuid4().hex

    def _update(self, file: BinaryIO) -> None:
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
                if not raw.endswith(b"\n"):  # the writer has not finished this record yet
                    break
                self.offset += len(raw)
                continue
            self.offset += len(raw)
            kind = event.get("kind") if isinstance(event, dict) else None
            if kind == "rewind":
                n = int(event.get("users") or 0)
                if 0 <= n < len(self.starts):
                    del self.rows[self.starts[n]:]
                    del self.starts[n:]
                    self.version = uuid.uuid4().hex
                # Rewound images still occupy their original slots on disk.
                continue
            if not isinstance(kind, str) or kind not in VISIBLE:
                continue
            image = self.images
            if kind == "user":
                self.images += int(event.get("images") or 0)
                if not event.get("queued") and not event.get("context_only"):
                    self.starts.append(len(self.rows))
            self.rows.append(Record(pos, len(raw), kind, image))

    @staticmethod
    def _read(file: BinaryIO, record: Record) -> dict[str, Any]:
        file.seek(record.offset)
        return json.loads(file.read(record.size))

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

    def page(self, before: str | None = None) -> Page:
        with self.lock:
            try:
                file = self.path.open("rb")
            except FileNotFoundError:
                self._reset()
                if before is not None:
                    raise StalePage
                return Page([], 0, {}, None, None)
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
                start = max(0, end - PAGE_SIZE)
                # Prefer whole turns. A single Persistent turn may itself span hundreds of calls.
                turn = bisect.bisect_left(self.starts, start)
                if start and turn < len(self.starts) and self.starts[turn] <= end - PAGE_SIZE // 2:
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
                return Page(events, first, images, cursor, parent)
