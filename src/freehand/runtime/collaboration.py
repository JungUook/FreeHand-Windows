"""Local, one-level collaboration for an Ultra turn. Only the model chooses whether and what to delegate."""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from typing import Any

try:
    from .plan_modes import function
except ImportError:
    from plan_modes import function

LIMIT = 3
MESSAGE = {"type": "string", "minLength": 1}
TARGET = {"type": "string", "description": "Name returned by spawn_agent."}
TOOLS = {
    "type": "namespace", "name": "freehand_agents", "description": "Coordinate local agents for this turn.",
    "tools": [
        function("spawn_agent", "Start an independent task in parallel. Use a short unique name and a self-contained "
                 "message including scope and constraints. Agents share the working directory.",
                 task_name={"type": "string", "pattern": "^[a-z0-9_]{1,40}$"}, message=MESSAGE),
        function("list_agents", "List agents and their states."),
        function("send_message", "Give a finished agent a follow-up task using its existing context.",
                 target=TARGET, message=MESSAGE),
        function("wait_agent", "Wait for the named agents and return their results. Use an empty list for all agents.",
                 targets={"type": "array", "items": TARGET},
                 timeout_ms={"type": "integer", "minimum": 1, "maximum": 3600000}),
        function("close_agent", "Cancel a running agent or release a finished agent's slot.", target=TARGET),
    ],
}
GUIDANCE = (
    "Ultra mode. Proactively use freehand_agents.spawn_agent for independent parts of complex work when useful. "
    f"Up to {LIMIT} agents can work alongside you. They share your files and workdir, but have their own transcripts "
    "and only see the initial project context and the task you give them. Assign disjoint edits and convey user "
    "constraints. Do not delegate if the user forbids it. Use freehand_agents.wait_agent to collect results and verify "
    "their work before replying. Unfinished agents stop when your turn ends."
)
TOTALS = ("model_calls", "input_tokens", "cached_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens",
          "cost_usd", "model_latency_s", "tool_calls", "bash_calls", "throttle_waits", "throttle_wait_s")


def initial_context(items: list[dict[str, Any]]) -> str:
    for item in items:
        if item.get("role") == "user":
            for part in item.get("content") or []:
                text = part.get("text") if isinstance(part, dict) else None
                if isinstance(text, str) and text.startswith("<context>\n") and "\n</context>\n\n" in text:
                    return text.partition("\n</context>\n\n")[0] + "\n</context>\n\n"
            break
    return ""


class Worker:
    def __init__(self, root: Any, name: str) -> None:
        self.name = name
        self.root = root
        self.thread: threading.Thread | None = None
        self.status = "idle"
        self.stopping = False
        self.result = ""
        self.counted: dict[str, Any] = {}
        child = self.agent = type(root)(root.state_dir / "agents" / uuid.uuid4().hex)
        child.cfg = {**root.cfg, "reasoning_effort": root.plan_turn.effort, "auth": "chatgpt"}
        child.prompt = root.prompt.replace(str(root.h / "transcript.json"), str(child.h / "transcript.json"))
        child.prompt += ("\nYou are an Ultra worker. Complete only the delegated task. Share the working directory "
                         "with the parent and other agents. Report results and changed files to the parent.")
        child.tools_gate = root.tools_gate
        child.pre_bash_hook, child.post_bash_hook = root.pre_bash_hook, root.post_bash_hook
        child.log_to_stderr = False
        child.state_loaded = True
        child.parent = root

    def start(self, message: str) -> None:
        self.root._check_cancel()
        self.status, self.result = "running", ""
        self.thread = threading.Thread(target=self.run, args=(message,), name="freehand-" + self.name)
        self.thread.start()

    def run(self, message: str) -> None:
        try:
            status, reply = self.agent.submit(message, clear_cancel=False)
            self.result = reply
            self.status = "completed" if status == "replied" else status
        except Exception as exc:
            self.status = "cancelled" if self.stopping else "error"
            self.result = f"Agent stopped ({type(exc).__name__})."

    def collect(self) -> None:
        # Only the parent thread merges counters. Never replace its context size or model-call index.
        for key in TOTALS:
            total = self.agent.meta.get(key, 0)
            self.root.meta[key] += total - self.counted.get(key, 0)
            self.counted[key] = total
        if not self.agent.meta["cost_known"]:
            self.root.meta["cost_known"] = False

    def cancel(self) -> None:
        # Agent.interrupted() clears its event before the exception reaches this thread.
        self.stopping = True
        self.agent.cancel()

    def stop(self) -> None:
        if self.thread and self.thread.is_alive():
            self.cancel()
            self.thread.join()
        self.collect()


class Team:
    def __init__(self, root: Any) -> None:
        self.root = root
        self.workers: dict[str, Worker] = {}
        self._lock = threading.Lock()
        self._cost = root.meta["cost_usd"]

    def bill(self, cost: float) -> None:
        # Observe all completed calls even while the parent is blocked waiting for a different agent.
        with self._lock:
            self._cost = round(self._cost + cost, 6)

    def reached(self, limit: float) -> bool:
        with self._lock:
            return self._cost >= limit

    def cancel(self) -> None:
        for worker in self.workers.copy().values():
            worker.cancel()

    def shutdown(self) -> None:
        self.cancel()
        for worker in self.workers.values():
            worker.stop()

    def collect(self) -> None:
        for worker in self.workers.values():
            worker.collect()

    def call(self, name: str, args: dict[str, Any]) -> str:
        self.root._check_cancel()
        self.collect()
        if name in ("spawn_agent", "send_message"):
            message = args.get("message")
            if not isinstance(message, str) or not message.strip():
                return "A nonempty message is required."
            if name == "spawn_agent":
                target = args.get("task_name")
                if not isinstance(target, str) or not re.fullmatch("[a-z0-9_]{1,40}", target):
                    return "Use a short lowercase task name with letters, digits or underscores."
                if target in self.workers or len(self.workers) >= LIMIT:
                    return "Name in use or no free slots. Close a finished agent first."
                worker = self.workers[target] = Worker(self.root, target)
                message = initial_context(self.root.items) + message
            else:
                worker = self.workers.get(str(args.get("target")))
                if not worker or not worker.thread or worker.thread.is_alive():
                    return "Wait for an existing agent to finish first."
            worker.start(message)
            return json.dumps({"agent": worker.name, "status": "started"})
        if name == "list_agents":
            return json.dumps({n: w.status for n, w in self.workers.items()})
        if name == "close_agent":
            worker = self.workers.get(str(args.get("target")))
            if not worker:
                return "Unknown agent."
            worker.stop()
            del self.workers[worker.name]
            return f"Closed {worker.name}."
        if name != "wait_agent":
            return "Unknown collaboration tool."
        names = args.get("targets") or list(self.workers)
        ms = args.get("timeout_ms", 30000)
        if not isinstance(names, list) or any(not isinstance(n, str) or n not in self.workers for n in names):
            return "Specify a list of existing agent names."
        if type(ms) is not int or not 1 <= ms <= 3600000:
            return "timeout_ms must be between 1 and 3600000."
        end = time.monotonic() + ms / 1000
        results = {}
        for n in names:
            worker = self.workers[n]
            thread = worker.thread
            while thread and thread.is_alive() and time.monotonic() < end:
                self.root._check_cancel()
                with self.root._inbox_lock:
                    if self.root._inbox:
                        break
                thread.join(max(0, min(end - time.monotonic(), 0.2)))
            worker.collect()
            results[n] = {"status": worker.status, "result": worker.result[:40000]}
        self.root._check_cancel()
        return json.dumps(results, ensure_ascii=False)
