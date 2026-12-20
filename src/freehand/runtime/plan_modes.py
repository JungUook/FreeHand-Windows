"""ChatGPT plan modes. Only the official model catalog can supply wire efforts and turn instructions."""
from __future__ import annotations

import hashlib
import time
from typing import Any

try:
    from . import auth
except ImportError:
    import auth

ASTRA = "gpt-6.3-astra"
# For cold pickers only. The authenticated catalog is authoritative before a request is sent.
ULTRA_MODELS = (ASTRA, "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6-astra", "gpt-6-sol")
MODES = ("ultra", "persistent")
FIXED = ("low", "medium", "high", "xhigh", "max")
ULTRA_HELP = "Ultra requires a ChatGPT sign-in and a model offering Ultra. Check Settings > Models."
PERSISTENT_HELP = ("Persistent requires GPT-6.3 Astra on OpenAI Responses. Choose a supported ChatGPT sign-in "
                   "or an OpenAI API key connection with hosted clock support in Settings > Models.")
# One short-lived, in-memory snapshot. Never store model instructions in the shared models.json file.
_catalog: tuple[bytes, float, dict[str, Any]] | None = None


class Unavailable(Exception):
    pass


def _key(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def remember(token: str, models: list[Any]) -> dict[str, Any]:
    global _catalog
    catalog = {}
    for m in models:
        if not isinstance(m, dict) or m.get("visibility", "list") != "list" or not isinstance(m.get("slug"), str):
            continue
        levels = m.get("supported_reasoning_levels")
        if not isinstance(levels, list):
            levels = []
        offered = [v.get("effort") for v in levels if isinstance(v, dict)]
        fixed = [v for v in offered if v in FIXED]
        profile: dict[str, Any] = {}
        tiers = m.get("service_tiers")
        legacy = m.get("additional_speed_tiers")
        if isinstance(tiers, list):
            if any(isinstance(t, dict) and t.get("id") == "priority" for t in tiers):
                profile["fast"] = True
        elif "service_tiers" not in m and isinstance(legacy, list) and "fast" in legacy:
            profile["fast"] = True
        if "ultra" in offered:
            selected = m.get("multi_agent_reasoning_effort")
            profile["ultra"] = selected if selected in fixed else (
                "max" if "max" in fixed else fixed[-1] if fixed else "medium")
        messages = m.get("model_messages")
        if m["slug"] == ASTRA and "persistent" in offered and isinstance(messages, dict):
            budget = messages.get("persistent_turn_budget")
            prompt = messages.get("persistent_instructions") or ""
            if (isinstance(budget, dict) and isinstance(prompt, str)
                    and isinstance(budget.get("instructions"), str)
                    and isinstance(budget.get("deadline_template"), str)
                    and "{{ deadline }}" in budget["deadline_template"]
                    and type(budget.get("budget_seconds")) is int and 0 < budget["budget_seconds"] <= 86400):
                profile["persistent"] = {**budget, "prompt": prompt}
        catalog[m["slug"]] = profile
    _catalog = (_key(token), time.monotonic() + 300, catalog)
    return catalog


def cached(token: str | None) -> dict[str, Any] | None:
    snapshot = _catalog
    if snapshot and token and snapshot[1] > time.monotonic() and snapshot[0] == _key(token):
        return snapshot[2]
    return None


def choices() -> dict[str, list[str]]:
    """For a plan picker only. Never refresh credentials or make a network request while rendering."""
    if _catalog:
        catalog = cached((auth.Store().active() or {}).get("access_token"))
        if catalog is not None:
            return {model: [mode for mode in MODES if mode in entry]
                    for model, entry in catalog.items() if any(mode in entry for mode in MODES)}
    return {model: ["ultra", "persistent"] if model == ASTRA else ["ultra"] for model in ULTRA_MODELS}


def load_catalog(token: str | None) -> dict[str, Any]:
    if not token:
        raise Unavailable("Sign in with ChatGPT to use this mode.")
    catalog = cached(token)
    if catalog is None:
        data = auth.get_json(auth.RESOURCE + "/models", token, timeout=10)
        if not isinstance(data, dict) or not isinstance(data.get("models"), list):
            raise Unavailable("Cannot verify ChatGPT modes. Refresh the model list and try again.")
        catalog = remember(token, data["models"])
    return catalog


def resolve(token: str | None, model: str, mode: str) -> Any:
    catalog = load_catalog(token)
    profile = catalog.get(model, {})
    if mode not in profile:
        if mode == "fast":
            raise Unavailable(f"Fast is unavailable for {model} on this account. Select Standard or change models.")
        raise Unavailable(f"The current ChatGPT model list does not enable {mode} for {model}. "
                          "Refresh the model list or choose another effort.")
    return profile[mode]


def function(name: str, description: str, **arguments: dict[str, Any]) -> dict[str, Any]:
    return {"type": "function", "name": name, "description": description, "strict": False,
            "parameters": {"type": "object", "properties": arguments, "required": list(arguments),
                           "additionalProperties": False}}


CLOCK = {"type": "namespace", "name": "clock", "description": "Read UTC time or wait.",
         "tools": [function("curr_time", "Return the current time in UTC."),
                   function("sleep", "Wait for the requested milliseconds or until new user input arrives.",
                            duration_ms={"type": "integer", "minimum": 1, "maximum": 43200000})]}


def tool_ok(name: str, result: str) -> bool:
    if name.startswith("clock."):
        return result.startswith(("It is ", "Waited ", "Interrupted by "))
    return name.startswith(("freehand_agents.", "freehand_mail.")) and result.startswith(("{", "Closed "))


def utc(stamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(stamp))


class Turn:
    """One user turn, including retries, steering and tool continuations."""
    def __init__(self) -> None:
        self.kind: str | None = None
        self.started: float | None = None
        self.deadline: float | None = None
        self.effort: str | None = None
        self.fast_notice = False

    def context(self, budget: dict[str, Any], note: Any) -> list[dict[str, Any]]:
        now = time.time()
        interval = budget.get("refresh_interval_seconds")
        if self.started is None or (type(interval) is int and interval > 0 and now - self.started >= interval):
            self.started = now
            self.deadline = now + budget["budget_seconds"]
        if self.deadline is None or now >= self.deadline:
            raise Unavailable("The Persistent task deadline has passed.")
        prompt = budget["prompt"].strip().replace("{{ approval_request_channel }}", "")
        prompt = prompt.replace("{{ async_message_tool }}", "a progress message")
        deadline = budget["deadline_template"].replace("{{ deadline }}", utc(self.deadline))
        context = [note(f"<persistent_mode>\n{prompt}\n</persistent_mode>")] if prompt else []
        context.append(note(f"<developer_instructions>{budget['instructions']}</developer_instructions>\n\n{deadline}"))
        context.append(note(f"<current_time_reminder>It is {utc(now)}.</current_time_reminder>"))
        return context

    def clock(self, agent: Any, name: str, args: dict[str, Any]) -> str:
        if name == "clock.curr_time" and not args:
            return f"It is {utc(time.time())}."
        ms = args.get("duration_ms")
        if name != "clock.sleep" or set(args) != {"duration_ms"} or type(ms) is not int or not 1 <= ms <= 43200000:
            return f"{name}: invalid clock request"
        start = time.monotonic()
        end = start + ms / 1000
        while True:
            agent._check_cancel()
            with agent._inbox_lock:
                if agent._inbox:
                    return "Interrupted by new user input."
            remaining = end - time.monotonic()
            if remaining <= 0 or (self.deadline is not None and time.time() >= self.deadline):
                return f"Waited {time.monotonic() - start:.3f} seconds."
            agent._sleep(min(remaining, 0.2))
