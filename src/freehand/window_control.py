"""Local, opt-in window control. No session transcript or screenshot files."""
from __future__ import annotations

import base64
import hashlib
import os
import secrets
import threading
import time

from freehand import window_codex
from freehand.window_codex import ACTIONS, KEYS, STEP, WindowError

SUPPORTED = os.name == "nt"


def validate(args):
    steps = args.get("steps") if isinstance(args, dict) else None
    if not isinstance(steps, list) or len(steps) > 8:
        raise WindowError("Invalid desktop action list.")
    for step in steps:
        if not isinstance(step, dict) or step.keys() - STEP["properties"].keys():
            raise WindowError("Unsupported desktop action.")
        action = step.get("action")
        if action not in ACTIONS or not isinstance(step.get("target", ""), str) or len(step.get("target", "")) > 160:
            raise WindowError("Invalid action or target.")
        if "risky" in step and not isinstance(step["risky"], bool):
            raise WindowError("Unknown risk level.")
        if action in ("click", "scroll"):
            for k in ("x", "y"):
                n = step.get(k)
                if type(n) not in (int, float) or not 0 <= n <= 1000:
                    raise WindowError("The pointer target is outside the selected window.")
        if action == "scroll":
            dy = step.get("dy")
            if type(dy) is not int or not 1 <= abs(dy) <= 8:
                raise WindowError("Invalid scroll distance.")
        if action in ("type", "press"):
            text = step.get("text")
            if not isinstance(text, str) or not text or not text.isprintable() or len(text) > 500:
                raise WindowError("Invalid text. Use a separate step for a key press.")
            if action == "press" and text.lower() not in KEYS:
                raise WindowError("That key or shortcut is not allowed.")
    return steps


class Task:
    def __init__(self, window, engine="codex", options=None):
        self.window = window
        self.engine = engine
        if options is None:
            options = {}
        if not isinstance(options, dict) or (options and engine != "terra"):
            raise WindowError("Window loop options require Terra.")
        limits = {"observers": (0, 3, 0), "interval": (1, 300, 5), "minutes": (1, 30, 3),
                  "rounds": (1, 120, 20), "calls": (1, 300, 60)}
        self.loop = options.get("loop", False)
        if type(self.loop) is not bool or options.keys() - (limits.keys() | {"loop"}):
            raise WindowError("Invalid Terra options.")
        for name, (low, high, default) in limits.items():
            value = options.get(name, default)
            if type(value) is not int or not low <= value <= high:
                raise WindowError(f"{name} must be between {low} and {high}.")
            if not self.loop and name in ("interval", "minutes", "rounds") and value != default:
                raise WindowError("Enable the Terra loop to change duration and interval.")
        self.observers = options.get("observers", 0)
        self.interval = options.get("interval", 5)
        self.seconds = options.get("minutes", 3) * 60
        self.max_rounds = options.get("rounds", 20)
        self.max_calls = options.get("calls", 60)
        self.calls = self.checks = 0
        self.sent = set()
        self.aborts = {}
        self.id = secrets.token_urlsafe(18)
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.armed = threading.Event()
        self.approved = threading.Event()
        self.done = threading.Event()
        self.pending = None
        self.disconnect = None
        self.state = "connecting"
        self.model = self.message = ""
        self.rounds = self.inputs = self.retries = self.empty = 0
        self.last = self.preview = None
        self.started = self.seen = time.monotonic()

    def status(self):
        with self.lock:
            self.seen = time.monotonic()
            return {"id": self.id, "state": self.state, "model": self.model, "message": self.message,
                    "loop": self.loop, "calls": self.calls, "max_calls": self.max_calls,
                    "checks": self.checks, "max_rounds": self.max_rounds, "observers": self.observers,
                    "rounds": self.rounds, "inputs": self.inputs, "retries": self.retries, "pending": self.pending}

    def stop(self, reason=""):
        with self.lock:
            if not self.done.is_set() and not self.cancel.is_set():
                self.cancel.set()
                self.pending = self.preview = None
                self.state, self.message = "stopping", reason

    def check(self):
        if self.cancel.is_set():
            raise WindowError("Stopped.")

    def delay(self, seconds):
        if self.cancel.wait(seconds):
            self.check()

    def watch(self):
        # This must work even while readline() is waiting for Codex or PrintWindow is waiting for an app.
        try:
            self.window.arm_stop()
        except WindowError as exc:
            self.stop(str(exc))
            return
        finally:
            self.armed.set()
        try:
            self._monitor()
        finally:
            self.window.release_stop()

    def _monitor(self):
        while not self.done.wait(.04):
            now = time.monotonic()
            if self.window.stop_requested() or self.window.stop_pressed():
                self.stop("F8 pressed.")
            elif now - self.started > self.seconds:
                self.stop("Window control time limit reached.")
            elif now - self.seen > 15:
                self.stop("The window control panel disconnected.")
            elif self.state in ("thinking", "acting", "waiting") and not self.window.foreground():
                self.stop("The selected window lost focus.")
            if self.cancel.is_set():
                with self.lock:
                    aborts = list(self.aborts.values())
                for abort in aborts:
                    abort()
                disconnect = self.disconnect
                if disconnect:
                    disconnect()
                    return

    def run(self, goal):
        result, state = "", "completed"
        try:
            self.window.prepare()
            threading.Thread(target=self.watch, daemon=True).start()
            if not self.armed.wait(3):
                raise WindowError("Could not enable the F8 stop key.")
            self.check()
            if self.engine == "terra":
                from freehand import window_terra
                result = window_terra.run(self, goal)
            else:
                result = window_codex.run(self, goal)
        except WindowError as exc:
            state, result = "error", str(exc)
        except Exception:  # Raw CLI replies, native errors and image bytes must stay out of diagnostics.
            state, result = "error", "Window control failed. Check your connection and the selected window."
        finally:
            with self.lock:
                self.pending = self.disconnect = None
                self.sent.clear()
                self.aborts.clear()
                self.last = self.preview = None
                if self.cancel.is_set():
                    self.state = "stopped"
                else:
                    self.state, self.message = state, result
                self.done.set()

    def focus(self):
        self.check()
        self.state = "focus"
        if not self.window.foreground():
            self.window.activate()
        until = time.monotonic() + 20
        while not self.window.foreground():
            if time.monotonic() > until:
                raise WindowError("Bring the selected window to the foreground and try again.")
            self.delay(.05)
        self.delay(.25)
        self.state = "acting"

    def frame(self, note):
        self.check()
        self.last = self.window.capture()
        self.check()
        self.state = "thinking"
        return note, "data:image/png;base64," + base64.b64encode(self.last).decode("ascii")

    def first_frame(self):
        self.focus()
        return self.frame("")[1]

    def review(self, key, *, approve=False):
        with self.lock:
            if not self.pending or self.pending["id"] != key or self.cancel.is_set():
                raise WindowError("This action is no longer waiting for approval.")
            if not approve:
                return {"image": "data:image/png;base64," + base64.b64encode(self.preview).decode("ascii")}
            self.pending = self.preview = None
            self.approved.set()

    def confirm(self, step, control, picture):
        self.approved.clear()
        with self.lock:
            self.check()
            self.state = "approval"
            self.preview = picture
            self.pending = {"id": secrets.token_urlsafe(16), "step": step, "control": control}
        while not self.approved.wait(.05):
            self.check()
        self.focus()

    def act(self, args, *, before_input=None):
        self.check()
        self.rounds += 1
        if self.rounds > self.max_rounds:
            raise WindowError(f"Reached the limit of {self.max_rounds} screen checks. Inspect the result.")
        steps = validate(args)
        self.state = "acting"
        if not steps:
            # Some models ask for the next image this way despite minItems. Never replay the last input.
            self.empty += 1
            self.retries += 1
            if self.empty > 3:
                raise WindowError("ChatGPT repeatedly requested no actions. No further input was sent.")
            self.delay(.35 * self.empty)
            return self.frame("No input sent. Fresh image attached. Use wait for a refresh or finish with text.")
        self.empty = 0
        for index, step in enumerate(steps):
            self.check()
            if step["action"] == "wait":
                self.delay(.4)
                continue
            before = self.window.capture()
            if before != self.last and (not index or step["action"] in ("click", "scroll")):
                return self.frame(f"The view changed after {index} steps. Remaining steps skipped. Recheck the image.")
            control, label, safe = self.window.inspect(step)
            if self.loop:
                keys = ("action", "x", "y", "dy", "text")
                signature = (hashlib.sha256(before).digest(), *(step.get(k) for k in keys))
                if signature in self.sent:
                    raise WindowError("Repeated input on the same screen blocked. Inspect the window.")
                self.sent.add(signature)
            if not (safe and step.get("risky") is False and step.get("target", "").strip()):
                self.confirm(step, label, before)
                if before != self.window.capture() or self.window.inspect(step)[0] != control:
                    raise WindowError("The view or control changed during approval. Nothing further was sent.")
            if before_input:
                before_input()
            self.check()
            self.window.apply(step, control, self.check)
            self.inputs += 1
            self.delay(.25)
        return self.frame("Steps completed. Inspect the updated image.")


class WindowControl:
    def __init__(self):
        self.lock = threading.Lock()
        self.task = None
        self.targets = {}
        self.launching = False

    def busy(self):
        return self.launching or bool(self.task and not self.task.done.is_set())

    def close(self):
        with self.lock:
            if self.task:
                self.task.stop()

    def post(self, action, data):
        if not SUPPORTED:
            raise WindowError("Window control is only available on Windows.")
        if action in ("skydive-status", "skydive-open"):
            from freehand import window_skydive

            if data != {}:
                raise WindowError("Skydive does not accept window data or launch parameters.")
            if action == "skydive-status":
                return {"available": window_skydive.available()}
            with self.lock:
                if self.busy():
                    raise WindowError("Finish window control before opening Skydive.")
                self.launching = True
            try:
                if not window_skydive.launch():
                    raise WindowError("Windows could not open Skydive. Check the ChatGPT desktop app.")
                return {"requested": True}
            finally:
                with self.lock:
                    self.launching = False

        with self.lock:
            if action == "windows":
                from freehand.window_native import windows

                self.targets = {secrets.token_urlsafe(16): w for w in windows()}
                return {"windows": [{"id": key, "title": w.title} for key, w in self.targets.items()]}
            if action == "start":
                if self.busy():
                    raise WindowError("Window control is already running.")
                engine = data.get("engine", "codex")
                if engine not in ("codex", "terra"):
                    raise WindowError("Unknown window control engine.")
                window = self.targets.get(str(data.get("window")))
                goal = data.get("goal")
                if not window or not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 3000:
                    raise WindowError("Select a window and enter a goal (up to 3000 characters).")
                self.task = Task(window, engine, data.get("options"))
                self.targets.clear()
                threading.Thread(target=self.task.run, args=(goal.strip(),), daemon=True).start()
            elif not self.task or self.task.id != data.get("id"):
                raise WindowError("This window control task is no longer current.")
            elif action == "stop":
                self.task.stop()
            elif action == "preview":
                return self.task.review(data.get("approval"))
            elif action == "approve":
                self.task.review(data.get("approval"), approve=True)
            elif action != "status":
                raise WindowError("Unknown window control request.")
            return self.task.status()
