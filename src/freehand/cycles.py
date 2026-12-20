"""Bounded interactive work. The same controller owns every iteration, including the idle interval."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from freehand import session
from freehand.runtime import auth, filelock, providers
from freehand.runtime.agent import ModeUnavailable


def number(value: Any, low: int, high: int, label: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} must be between {low} and {high}.")
    return value


def command(mode: str, arg: str) -> dict:
    if mode == "loop":
        m = re.fullmatch(r"(\d{1,5})([smh])\s+(.+)", arg.strip(), re.S)
        if not m:
            raise ValueError("Use /loop 5m task, /loop pause, /loop resume or /loop stop.")
        interval = int(m[1]) * {"s": 1, "m": 60, "h": 3600}[m[2]]
        return dict(mode=mode, text=m[3], interval=interval)
    return dict(mode=mode, text=arg)


def signature(controller: Any) -> str:
    # A scheduled message must not be resumed with a different project, provider, model or user.
    c = controller
    subject = (auth.Store().active() or {}).get("subject") if providers.plan_signs(c.agent.cfg) else None
    digest = hashlib.sha256(json.dumps([str(c.cwd), subject, providers.plan_signs(c.agent.cfg)]).encode())
    for name in ("config.json", "prompt.md"):
        digest.update((c.dir / name).read_bytes())
    return digest.hexdigest()


class Cycle:
    def __init__(self, spec: dict):
        self.id = uuid.uuid4().hex
        self.mode = spec.get("mode")
        text = spec.get("text")
        if self.mode not in ("goal", "loop") or not isinstance(text, str) or not 0 < len(text.strip()) <= 6000:
            raise ValueError("Choose a loop or goal and enter up to 6000 characters.")
        self.text = text.strip()
        self.interval = number(spec.get("interval", 300), 5, 43200, "Interval (seconds)") if self.mode == "loop" else 0
        self.limit = number(spec.get("rounds", 6), 2 if self.mode == "goal" else 1, 100, "Iterations")
        self.minutes = number(spec.get("minutes", min(1440, max(30, self.interval * self.limit // 60 + 5))),
                              1, 1440, "Duration (minutes)")
        self.maximum = number(spec.get("calls", 60), 1, 500, "Model calls")
        self.tokens = 0
        self.token_limit = number(spec.get("tokens", 0), 0, 10000000, "Token limit")
        self.commands: dict[str, tuple[str, int]] = {}
        self.recover = self.mode == "loop" and spec.get("recover") is True
        self.lock = threading.RLock()
        self.paused = threading.Event()
        self.changed = threading.Event()
        self.deadline = time.time() + self.minutes * 60
        self.wake = 0.0
        self.round = self.calls = self.repeats = 0
        self.previous = self.reason = ""
        self.phase = "ready"
        self.path: Path | None = None
        self.owner: Any = None
        self.timer: threading.Timer | None = None
        self.identity = ""

    def bind(self, owner: Any) -> None:
        self.owner = owner
        self.identity = signature(owner)
        if self.recover:
            self.path = auth.home() / "scheduled" / (owner.dir.name + ".json")
        owner.agent.run_budget = self

        def expire():
            with self.lock:
                if self.phase == "ended":
                    return
                self.reason = "Time limit reached."
            # Never interrupt a later, unrelated turn.
            guard = getattr(owner, "lock", None) or owner.queue_lock
            with guard:
                if owner.agent.run_budget is self:
                    owner.interrupt()

        self.timer = threading.Timer(max(0, self.deadline - time.time()), expire)
        self.timer.daemon = True
        self.timer.start()

    def account(self, total: int) -> None:
        with self.lock:
            self.tokens += total
            if self.token_limit and self.tokens >= self.token_limit:
                self.reason = self.reason or "Token limit reached."

    def repeated(self, agent: Any, args: dict) -> bool:
        # Repeating the same check on the next scheduled run is intended. A tight loop within a run is not.
        with self.lock:
            key = agent.meta["session_id"]
            command = str(args.get("command", "")).strip()
            last, count = self.commands.get(key, ("", 0))
            count = count + 1 if last == command else 1
            self.commands[key] = (command, count)
            if count > 3:
                self.reason = "Repeated command limit reached."
            return bool(self.reason)

    def stop_reason(self) -> str:
        with self.lock:
            if not self.reason and self.calls >= self.maximum:
                self.reason = f"Task stopped at the configured limit of {self.maximum} model calls."
            if not self.reason and time.time() >= self.deadline:
                self.reason = "Task time limit reached."
            return self.reason

    def reserve(self) -> None:
        with self.lock:
            if self.stop_reason():
                raise ModeUnavailable(self.reason)
            try:
                current = signature(self.owner)
            except (OSError, ValueError):
                current = None
            if current != self.identity:
                self.reason = "Account or settings changed. Start a new task."
                raise ModeUnavailable(self.reason)
            self.calls += 1

    def snapshot(self) -> dict:
        with self.lock:
            return {"id": self.id, "mode": self.mode, "state": "paused" if self.paused.is_set() else self.phase,
                    "tokens": self.tokens, "token_limit": self.token_limit,
                    "round": self.round, "rounds": self.limit, "calls": self.calls, "maximum": self.maximum,
                    "deadline": self.deadline, "wake": self.wake, "reason": self.reason,
                    "interval": self.interval, "recover": self.recover}

    def checkpoint(self) -> None:
        if not self.path:
            return
        if self.phase != "waiting" or self.paused.is_set() or self.reason:
            self.path.unlink(missing_ok=True)
            return
        spec = dict(mode="loop", text=self.text, interval=self.interval, minutes=self.minutes, rounds=self.limit,
                    calls=self.maximum, tokens=self.token_limit, recover=True)
        session._atomic_write_json(self.path, dict(spec=spec, identity=self.identity, **self.snapshot()))

    def pause(self, value: bool) -> None:
        with self.lock:
            if self.phase == "ended":
                raise ValueError("The task has ended.")
            if value:
                self.paused.set()
            else:
                self.paused.clear()
            self.changed.set()
            self.checkpoint()

    def suspend(self) -> None:
        """Keep only an already persisted wait on server exit. Explicit Stop always removes the receipt."""
        with self.lock:
            if (self.path and self.phase == "waiting" and self.round and not self.reason
                    and not self.paused.is_set() and self.path.is_file()):
                self.path = None
                self.reason = "Waiting for the next server start."
                self.changed.set()

    def cancel(self) -> None:
        with self.lock:
            self.reason = self.reason or "Stopped."
            self.changed.set()
            self.paused.clear()
            try:
                self.checkpoint()
            except OSError:
                self.reason = "Cannot remove schedule. Check the scheduled folder before restarting."

    def finish(self) -> None:
        with self.lock:
            if self.timer:
                self.timer.cancel()
            self.reason = self.reason or "Turn stopped or failed."
            self.phase = "ended"
            self.wake = 0
            self.paused.clear()
            self.owner.agent.run_budget = None
            try:
                self.checkpoint()
            except OSError:
                self.reason = "Cannot remove schedule. Check the scheduled folder before restarting."

    def advance(self, reply: str | None = None) -> str | None:
        """Only an independent, subsequent verification turn may certify the goal."""
        with self.lock:
            if reply is not None and not self.reason:
                answer = reply.strip()
                if answer.startswith("BLOCKED:"):
                    self.reason = "Needs your input."
                elif self.mode == "goal":
                    if self.round > 1 and answer.startswith("GOAL_VERIFIED:") and answer[14:].strip():
                        self.reason = "Goal verified by the model."
                    self.repeats = self.repeats + 1 if answer == self.previous else 0
                    self.previous = answer
                    if self.repeats >= 2:
                        self.reason = "Repeated identical results."
                if self.round >= self.limit or self.calls >= self.maximum:
                    self.reason = self.reason or "Iteration or call limit reached."
                self.wake = time.time() + self.interval
            if self.reason:
                return None
            self.phase = "waiting"
            if self.round:
                self.checkpoint()
        while True:
            with self.lock:
                now = time.time()
                if self.reason or now >= self.deadline or self.owner.stopping:
                    self.reason = self.reason or "Stopped or time limit reached."
                    return None
                if not self.paused.is_set() and now >= self.wake:
                    self.phase = "working"
                    self.wake = 0
                    # Clear the receipt before starting, so an interrupted write is never replayed.
                    self.checkpoint()
                    self.commands.clear()
                    self.round += 1
                    return self.prompt()
                self.changed.clear()
                timeout = min(10, max(.1, self.wake - now)) if not self.paused.is_set() else 10
            self.changed.wait(timeout)

    def prompt(self) -> str:
        guide = ("Perform this scheduled check once. Avoid repeating completed side effects."
                 if self.mode == "loop" else
                 "Work toward the goal. A later turn will verify your evidence." if self.round == 1 else
                 "Recheck the original goal against fresh evidence. If all conditions are met start your reply "
                 "with GOAL_VERIFIED: followed by the evidence. Otherwise continue the work and report progress.")
        return (f"{self.text}\n\n[{self.mode} {self.round}/{self.limit}] {guide} "
                "If blocked or awaiting a user decision start your reply with BLOCKED: and explain. "
                "Never repeat a completed submission or an irreversible action.")


def recover(hub: Any) -> None:
    """Only the background server recovers explicitly opted-in, between-turn waits. No catch-up burst."""
    from freehand.control import ControlError
    for path in (auth.home() / "scheduled").glob("*.json"):
        if not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{6}", path.stem):
            continue
        try:
            data = json.loads(filelock.read_text(path))
            if not isinstance(data, dict) or not isinstance(data.get("spec"), dict):
                continue
            job = Cycle(data["spec"])
            if (not job.recover or data["state"] != "waiting" or data.get("reason")
                    or not time.time() < data["deadline"] <= time.time() + job.minutes * 60):
                continue
            job.round = number(data["round"], 1, job.limit - 1, "Iterations")
            job.calls = number(data["calls"], 0, job.maximum - 1, "Calls")
            job.tokens = number(data.get("tokens", 0), 0, 10**12, "Token usage")
            if job.token_limit and job.tokens >= job.token_limit:
                continue
            job.deadline = data["deadline"]
            job.wake = min(data["wake"], job.deadline)
            if not (session.sessions_dir() / path.stem / "session.json").is_file():
                continue
            c = hub.controller(path.stem)
            if (c.closed or c.busy or c.locked_elsewhere() or session.info(c.dir).get("archived")
                    or signature(c) != data["identity"]):
                continue
            c.start_cycle(job)
        except (OSError, ValueError, KeyError, RuntimeError, TypeError, ControlError):
            continue
