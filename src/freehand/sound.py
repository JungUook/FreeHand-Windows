"""Explicit, single-job Sound requests. No access to conversations, workspace files or FreeHand credentials."""
from __future__ import annotations

import contextlib
import heapq
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from freehand import safepath
from freehand.runtime import auth, filelock
from freehand.sound_codex import GENERATE, RESULT, SPEAK, VOICES, Job, SoundError, payload

SUPPORTED = os.name == "nt"
KINDS = {"effect": "Sound effect", "ambience": "Ambient soundscape", "music": "Instrumental music",
         "speech": "Clean, natural solo speech, clear and close, without background music."}
MAX_WAV = 116_000_000
ID = re.compile("[0-9a-f]{32}")


def validate(data):
    kind, prompt, seconds, voice = (data.get(key) for key in ("kind", "prompt", "seconds", "voice"))
    if not isinstance(kind, str) or kind not in KINDS:
        raise SoundError("Choose an effect, ambience, music or speech.")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 2000 or "\0" in prompt:
        raise SoundError("Enter 1 to 2000 characters.")
    if type(seconds) not in (float, int) or not .1 <= seconds <= 180 or seconds != round(seconds, 1):
        raise SoundError("Choose 0.1 to 180 seconds in steps of 0.1.")
    if kind == "speech" and (not isinstance(voice, str) or not 1 <= len(voice) <= 256):
        raise SoundError("Choose a voice for speech.")
    return kind, prompt.strip(), seconds, voice


def render(client, job, kind, prompt, seconds, voice):
    args = {"seconds": seconds, "caption": {"description": KINDS[kind]}}
    tool = GENERATE
    if kind == "speech":
        if voice not in {v["id"] for v in client.voices()}:
            raise SoundError("Choose a voice from the current Sound catalog.")
        tool = SPEAK
        args.update(voice_id=voice, transcript_mode="transcript", transcript=[dict(text=prompt, start=0, end=seconds)])
    else:
        args["caption"]["description"] += ". " + prompt
    job.check()
    result = client.call(tool, **args)
    checked_unknown = False
    while True:
        data = payload(result)
        status, task = data.get("status"), data.get("task_id")
        if status in ("failed", "error", "blocked", "cancelled") or data.get("error"):
            raise SoundError("Sound could not complete the clip.")
        if any(p.get("type") == "resource_link" for p in result.get("content", [])):
            return result
        if status == "pending":
            delay = data.get("poll_after_seconds", data.get("retry_after_seconds", 5))
            job.stopped.wait(min(max(1, float(delay)), max(0, job.deadline - time.monotonic())))
        elif status == "unknown" and not checked_unknown:
            checked_unknown = True
        else:
            raise SoundError("Sound did not return a recording. Check the private Sound history in Codex.")
        job.check()
        if not isinstance(task, str) or not task:
            raise SoundError("Sound did not return a usable receipt.")
        result = client.call(RESULT, task_id=task)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise SoundError("Sound returned an unexpected download redirect.")


def download(link, target, job):
    """Keep the short-lived URL in memory. Never open a path supplied by a tool or send it our credentials."""
    job.check()
    wav = target.suffix == ".wav"
    suffix, limit = ("wav", MAX_WAV) if wav else ("(?:dat|latents)", 10 * 1024 * 1024)
    size = link["size"]
    url = link["_meta"]["openai/downloadUrl"]
    parsed = urlsplit(url)
    if (link["type"] != "resource_link" or not link["uri"].startswith("sediment://")
            or type(size) is not int or not 0 < size <= limit
            or parsed.scheme != "https" or not re.fullmatch(r"sdmnt[a-z0-9]+\.oaiusercontent\.com", parsed.netloc)
            or not re.fullmatch(rf"(?:sound|music)-\d{{1,3}}(?:\.\d{{1,2}})?s-[0-9a-f]{{12}}\.{suffix}", link["name"])):
        raise SoundError("Invalid Sound download.")
    with build_opener(NoRedirect()).open(url, timeout=10) as response:
        if response.status != 200:
            raise SoundError("Incomplete Sound download.")
        with os.fdopen(filelock.private_output(target), "wb") as out:
            while size:
                job.check()
                part = response.read1(min(65536, size))
                if not part:
                    raise SoundError("Incomplete Sound download.")
                size -= len(part)
                out.write(part)
            job.check()
            if response.read(1):
                raise SoundError("Oversized Sound download.")


def clip_file(clip_id, name):
    if not isinstance(clip_id, str) or not ID.fullmatch(clip_id):
        raise OSError("Invalid clip")
    root = auth.home()
    path = safepath.check_within(root, root / "sounds" / clip_id / name)
    if safepath.is_link(path) or not path.is_file() or path.stat().st_nlink != 1:
        raise OSError("Missing clip")
    return path


def recent():
    root = auth.home() / "sounds"
    clips = []
    with contextlib.suppress(OSError):
        if safepath.is_link(root):
            return []
        with os.scandir(root) as entries:
            latest = heapq.nlargest(20, ((e.stat(follow_symlinks=False).st_mtime, e.name) for e in entries
                                        if ID.fullmatch(e.name) and e.is_dir(follow_symlinks=False)))
        for _, clip_id in latest:
            with contextlib.suppress(OSError, ValueError, TypeError, KeyError):
                with clip_file(clip_id, "info.json").open("rb") as fp:
                    info = json.loads(fp.read(512))
                if info["kind"] in KINDS and .1 <= info["seconds"] <= 180 and 0 < info["created"] < 1e12:
                    clips.append(dict(id=clip_id, kind=info["kind"], seconds=info["seconds"], created=info["created"]))
    return sorted(clips, key=lambda c: -c["created"])


def save(result, kind, seconds, job):
    links = {item["mimeType"]: item for item in result["content"] if item.get("type") == "resource_link"}
    wav, dat = links.get("audio/wav"), links.get("application/octet-stream")
    if not wav:
        raise SoundError("The Sound recording could not be downloaded.")
    job.check()
    root, clip_id = auth.home(), uuid.uuid4().hex
    folder = safepath.check_within(root, root / "sounds" / clip_id)
    filelock.private_directory(folder.parent)
    if os.name == "nt" and not all(filelock.private_access(d, writes_only=True) for d in (root, folder.parent)):
        raise SoundError("Sound needs a private FreeHand folder. Check permissions with freehand doctor.")
    filelock.private_directory(folder, exist_ok=False)
    try:
        download(wav, folder / "clip.wav", job)
        Sound.path(clip_id)
        saved_dat = False
        if dat and dat["name"].rsplit(".", 1)[0] == wav["name"].rsplit(".", 1)[0]:
            try:
                download(dat, folder / "clip.dat", job)
                saved_dat = True
            except Exception:
                (folder / "clip.dat").unlink(missing_ok=True)
        job.check()
        with os.fdopen(filelock.private_output(folder / "info.json"), "w", encoding="ascii") as out:
            json.dump(dict(kind=kind, seconds=seconds, created=time.time()), out)
        return clip_id, "Saved." if saved_dat else "Saved the WAV. The matching continuation file was unavailable."
    except Exception:
        for name in ("clip.dat", "clip.wav", "info.json"):
            (folder / name).unlink(missing_ok=True)
        folder.rmdir()
        raise SoundError("Could not save the Sound recording. Check your private Sound history in Codex.") from None


class Sound:
    def __init__(self):
        self.lock = threading.Lock()
        self.job = None
        self.state = {"state": "idle", "message": ""}
        self.clips = None
        self.closed = False
        self.worker = None

    @staticmethod
    def path(clip_id) -> Path:
        try:
            path = clip_file(clip_id, "clip.wav")
            with path.open("rb") as source:
                header = source.read(12)
            if header[:4] == b"RIFF" and header[8:] == b"WAVE" and 44 <= path.stat().st_size <= MAX_WAV:
                return path
        except OSError:
            pass
        raise SoundError("Recording unavailable.")

    def wav(self, clip_id):
        try:
            with self.path(clip_id).open("rb") as fp:
                data = fp.read(MAX_WAV + 1)
                if len(data) <= MAX_WAV:
                    return data
        except OSError:
            pass
        raise SoundError("Recording unavailable.")

    def busy(self):
        with self.lock:
            return self.job is not None

    def close(self):
        with self.lock:
            self.closed = True
            if self.job:
                self.job.stopped.set()
            worker = self.worker
        if worker and worker.is_alive():
            worker.join(timeout=3)

    def _run(self, job, params):
        kind, _, seconds, _ = params
        state = dict(state="error", message="Sound could not complete this request.")
        try:
            with job.open() as client:
                result = render(client, job, *params)
            job.check()
            clip_id, message = save(result, kind, seconds, job)
            state = dict(state="done", id=clip_id, message=message)
        except SoundError as exc:
            state["message"] = str(exc)
        except Exception:
            pass  # raw RPC and download exceptions can contain secrets
        finally:
            with self.lock:
                if job.stopped.is_set() and state["state"] != "done":
                    state = dict(state="stopped", message="Stopped waiting. A submitted task may finish in Sound.")
                self.state, self.job, self.clips = state, None, None

    def request(self, data):
        action = data.get("action")
        with self.lock:
            if action in ("status", "stop"):
                if action == "stop" and self.job:
                    self.job.stopped.set()
                if self.clips is None or not self.job:
                    self.clips = recent()
                return dict(self.state, clips=self.clips)
            if not SUPPORTED:
                raise SoundError("Sound is available on Windows with Codex.")
            if action not in ("start", "voices", "check"):
                raise SoundError("Unknown Sound action.")
            if self.job or self.closed:
                raise SoundError("Sound is already in use or closing.")
            if action == "start":
                params = validate(data)
                self.job = Job()
                self.state = dict(state="running", message="Waiting for Codex Sound.")
                self.worker = threading.Thread(target=self._run, args=(self.job, params), daemon=True)
                self.worker.start()
                return dict(self.state, clips=self.clips or [])
            self.job = job = Job()
            job.deadline = time.monotonic() + 90
        try:
            with job.open() as client:
                if action == "check":
                    return {"available": True, "speech": {VOICES, SPEAK} <= client.tools}
                return {"voices": client.voices()}
        finally:
            with self.lock:
                self.job = None
