"""Direct Sound tool calls on an ephemeral Codex app-server thread. Never start a model turn."""
from __future__ import annotations

import contextlib
import json
import re
import subprocess
import tempfile
import threading
import time

from freehand import __version__, window_codex
from freehand.runtime import shellenv

CONNECTOR = "connector_openai_audiogen"
GENERATE = "sound.generate_audio"
RESULT = "sound.get_audio_result"
VOICES = "sound.list_voices"
SPEAK = "sound.extend_audio"


class SoundError(RuntimeError):
    """Only fixed messages safe for clients. Tool errors may include signed URLs."""


def launch(cwd):
    from freehand.runtime import winprocess
    from freehand.windows_tools import helper_env

    exe = shellenv.which("codex.exe")
    command = [exe] if exe else window_codex.command()
    env = {k: v for k, v in helper_env().items()
           if k == "CODEX_HOME" or not k.startswith(("OPENAI_", "CODEX_", "OPENROUTER_", "GEMINI_"))}
    args = [*command, "app-server", "--stdio", "--forced-login-method", "chatgpt", "-c", 'model_provider="openai"',
            "-c", "mcp_servers={}", "-c", 'web_search="disabled"']
    for feature in ("shell_tool", "unified_exec", "hooks", "multi_agent", "memories"):
        args.extend(["-c", f"features.{feature}=false"])
    return winprocess.launch(args, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, encoding="utf-8")


class Connection(window_codex.Codex):
    def receive(self):
        self.task.check()
        line = self.proc.stdout.readline(2_000_001)
        if not line or len(line) > 2_000_000:
            raise SoundError("Codex disconnected or returned an invalid response. Check your Codex version.")
        return json.loads(line)

    def decline(self, msg):
        if msg.get("id") is not None:
            self.send(id=msg["id"], error={"code": -32601, "message": "Unsupported request"})

    def connect(self, cwd):
        self.request("initialize", clientInfo={"name": "freehand", "title": "FreeHand", "version": __version__},
                     capabilities={"experimentalApi": True})
        self.send(method="initialized", params={})
        account = self.request("account/read", refreshToken=False).get("account")
        if not account or account.get("type") != "chatgpt":
            raise SoundError("Sign in to Codex with ChatGPT to use Sound.")
        thread = self.request("thread/start", modelProvider="openai", cwd=cwd, ephemeral=True,
                              sandbox="read-only", approvalPolicy="never", environments=[])
        self.thread = thread["thread"]["id"]
        result = self.request("mcpServerStatus/list", serverName="codex_apps", connectorId=CONNECTOR,
                              threadId=self.thread, detail="toolsAndAuthOnly")
        self.tools = {key for server in result["data"] if server.get("name") == "codex_apps"
                      for key, spec in server.get("tools", {}).items()
                      if spec.get("_meta", {}).get("connector_id") == CONNECTOR and spec.get("name") == key}
        if not {GENERATE, RESULT} <= self.tools:
            raise SoundError("Sound is unavailable. Check the Sound plugin and your ChatGPT plan in Codex.")

    def call(self, name, **args):
        if name not in self.tools or name not in (GENERATE, RESULT, VOICES, SPEAK):
            raise SoundError("This Sound feature is unavailable in Codex.")
        result = self.request("mcpServer/tool/call", server="codex_apps", threadId=self.thread,
                              tool=name, arguments=args)
        if result.get("isError"):
            raise SoundError("Sound could not complete this request. No new request was submitted automatically.")
        return result

    def voices(self):
        result = self.call(VOICES, source="voicecaster")
        voices = payload(result).get("voices", [])
        return [{"id": item["voice_id"], "description": item["description"]} for item in voices
                if isinstance(item.get("voice_id"), str) and isinstance(item.get("description"), str)]


def payload(result):
    if isinstance(result.get("structuredContent"), dict) and result["structuredContent"]:
        return result["structuredContent"]
    for part in result.get("content", []):
        if part.get("type") == "text":
            with contextlib.suppress(ValueError):
                data = json.loads(part["text"])
                if isinstance(data, dict):
                    return data
            # Some app-server versions deliver the receipt as labeled text instead of JSON.
            text = part["text"]
            status = re.search(r"(?im)^\s*status\s*[:=]\s*(pending|unknown)\b", text)
            task = re.search(r"(?im)^\s*task[ _]id\s*[:=]\s*`?([a-z0-9_-]{1,256})\b", text)
            if status and task:
                delay = re.search(r"(?i)\b(?:poll|retry)[ _](?:after|in)(?:_seconds)?[ :=]+([0-9.]+)", text)
                return {"status": status[1].lower(), "task_id": task[1],
                        "poll_after_seconds": delay[1] if delay else 5}
    return {}


class Job:
    """Own only the transient app-server process and its children, including during blocking RPC reads."""
    def __init__(self):
        self.stopped = threading.Event()
        self.expired = False
        self.deadline = time.monotonic() + 960

    def check(self):
        if self.stopped.is_set():
            raise SoundError("Stopped waiting. A submitted task may still finish in Sound.")
        if self.expired or time.monotonic() >= self.deadline:
            raise SoundError("Sound timed out. Completion could not be confirmed.")

    def watch(self, proc, finished):
        from freehand.runtime import winprocess

        while not finished.wait(.2):
            if self.stopped.is_set() or time.monotonic() >= self.deadline:
                self.expired = True
                winprocess.kill(proc)
                return

    @contextlib.contextmanager
    def open(self):
        from freehand.runtime import winprocess

        self.check()
        try:
            with tempfile.TemporaryDirectory(prefix="freehand-sound-") as cwd, launch(cwd) as proc:
                finished = threading.Event()
                watcher = threading.Thread(target=self.watch, args=(proc, finished), daemon=True)
                watcher.start()
                try:
                    client = Connection(proc, self)
                    client.connect(cwd)
                    yield client
                finally:
                    finished.set()
                    watcher.join()
                    winprocess.kill(proc)
        except SoundError:
            self.check()
            raise
        except Exception:
            self.check()
            raise SoundError("Check your Codex installation, ChatGPT login and Sound plugin.") from None
