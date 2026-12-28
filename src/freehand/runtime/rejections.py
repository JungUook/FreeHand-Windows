"""Small, content-free receipts for rejected requests. Never copy a provider message into a receipt."""
from __future__ import annotations

import re
from typing import Any

TOOLS = ("bash", "clock", "freehand_agents", "freehand_mail", "request_user_input")
MODES = ("none", "disabled", "minimal", "low", "medium", "high", "xhigh", "max", "persistent", "ultra")
MODEL = re.compile(r"(?:gpt-\d+(?:\.\d+)?(?:-(?:astra|sol|terra|luna|codex|mini|nano|pro))?|o[134](?:-mini)?)")
FIELDS = {"category": ("policy", "invalid_prompt"), "code": ("invalid_prompt", "content_policy_violation"),
          "stage": ("turn", "compaction"), "mode": MODES, "transport": ("stream", "http"), "last_tool": TOOLS}


def clean(data: Any) -> dict[str, Any]:
    """Also validate old or locally edited journal records before exposing them to a client."""
    if not isinstance(data, dict) or data.get("category") not in FIELDS["category"]:
        return {}
    out = {k: data[k] for k, values in FIELDS.items() if data.get(k) in values}
    if isinstance(data.get("model"), str) and len(data["model"]) <= 48 and MODEL.fullmatch(data["model"]):
        out["model"] = data["model"]
    for key in ("items", "images", "request", "status", "exit_code"):
        n = data.get(key)
        if type(n) is int and (-2**31 if key == "exit_code" else 0) <= n < 2**32:
            out[key] = n
    if isinstance(data.get("tools"), list):
        out["tools"] = [name for name in TOOLS if name in data["tools"]]
    if isinstance(data.get("fast"), bool):
        out["fast"] = data["fast"]
    return out


def describe(body: dict[str, Any], key: str) -> dict[str, Any]:
    """Inspect the sent shape only on failure. Keep no references to the request or its contents."""
    items = body.get(key) or []
    tools = []
    for tool in body.get("tools") or []:
        if isinstance(tool, dict):
            fn = tool.get("function")
            tools.append(fn.get("name") if isinstance(fn, dict) else tool.get("name") or tool.get("type"))
    images = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        for parts in (item.get("content"), item.get("output")):
            if isinstance(parts, list):
                images += sum(isinstance(p, dict) and p.get("type") in ("input_image", "image", "image_url")
                              for p in parts)
    return dict(items=len(items), images=images, tools=tools, model=body.get("model"),
                fast=body.get("service_tier") in ("fast", "priority", "ultrafast"))


def historical(body: dict[str, Any], key: str) -> dict[str, Any]:
    """Best effort for legacy traces, only on explicit CLI inspection. Do not infer mode from today's config."""
    data = describe(body, key)
    reasoning = body.get("reasoning")
    if isinstance(reasoning, dict):
        data["mode"] = "persistent" if "clock" in data["tools"] else reasoning.get("effort")
    for item in reversed(body.get(key) or []):
        if not isinstance(item, dict) or item.get("role") == "user":
            break
        if item.get("type") == "function_call":
            data["last_tool"] = str(item.get("namespace") or item.get("name")).split(".")[0]
            break
    return data


def message(data: dict[str, Any]) -> str:
    subject = "the summary request" if data.get("stage") == "compaction" else "this request"
    if data["category"] == "policy":
        return (f"The service flagged {subject} for a possible policy violation. "
                "This does not establish an account restriction.")
    return f"The service rejected the input for {subject}. Review the prompt before sending again."


def details(data: dict[str, Any]) -> str:
    """One line for the terminal. Only accepts sanitized diagnostic fields."""
    fields = []
    if "request" in data:
        fields.append(f"request #{data['request']}")
    if data.get("transport") == "http" and "status" in data:
        fields.append(f"HTTP {data['status']}")
    elif data.get("transport") == "stream":
        fields.append("stream error")
    fields.extend(data[k] for k in ("code", "model", "mode") if k in data)
    if data.get("fast"):
        fields.append("Fast requested")
    if data.get("tools"):
        fields.append("tools " + ", ".join(data["tools"]))
    if "items" in data:
        fields.append(f"{data['items']} items, {data.get('images', 0)} images")
    if data.get("last_tool"):
        suffix = f" (exit {data['exit_code']})" if "exit_code" in data else ""
        fields.append("last tool " + data["last_tool"] + suffix)
    return " · ".join(fields)
