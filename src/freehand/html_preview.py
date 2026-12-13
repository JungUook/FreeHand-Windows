"""Read-only web documents on a separate loopback origin, never on the authenticated application origin."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import secrets
import threading
from urllib.parse import quote, unquote, urlsplit


HTML_FILES = {".html", ".htm"}
TYPES = {".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".mjs": "text/javascript; charset=utf-8", ".json": "application/json",
         ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
         ".webp": "image/webp", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".avif": "image/avif",
         ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
         ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg", ".wav": "audio/wav"}
ASSET_MAX = 30_000_000


def _hidden_asset(root: Path, requested: Path, resolved: Path) -> bool:
    # Preserve the ban on aliases to dotfiles (including Windows short names). A visible package link
    # may traverse pnpm's virtual store, but never expose the store by its short name or bypass containment.
    if os.name == "nt":
        import ctypes
        # Expand short names on the requested path before following junctions into the package store.
        buf = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetLongPathNameW(str(requested), buf, len(buf))
        if not 0 < length < len(buf):
            return True
        if any(p.startswith(".") for p in Path(buf.value).relative_to(root).parts):
            return True
    parts = resolved.relative_to(root).parts
    for i, part in enumerate(parts):
        if part.startswith("."):
            if (part == ".pnpm" and i > 0 and parts[i - 1] == "node_modules"
                    and parts[i + 2:i + 3] == ("node_modules",)):
                continue
            return True
    return False


class HTMLPreviews:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.roots: dict[str, Path] = {}
        self.httpd: ThreadingHTTPServer | None = None

    def url(self, path: Path) -> str:
        # Only the authenticated file endpoints mint a grant, after resolving the session's allowed roots.
        with self.lock:
            if self.httpd is None:
                handler = type("DocumentHandler", (PreviewHandler,), {"previews": self})
                from freehand.runtime.auth import LocalServer
                self.httpd = LocalServer(("127.0.0.1", 0), handler)
                self.httpd.daemon_threads = True
                threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": .1}, daemon=True).start()
            root = path.parent
            grant = next((key for key, value in self.roots.items() if value == root), None)
            if grant is None:
                grant = secrets.token_urlsafe(24)
                if len(self.roots) >= 128:
                    self.roots.pop(next(iter(self.roots)))
                self.roots[grant] = root
            return f"http://127.0.0.1:{self.httpd.server_port}/{grant}/{quote(path.name, safe='')}"

    def close(self) -> None:
        with self.lock:
            httpd, self.httpd = self.httpd, None
            self.roots.clear()
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()


class PreviewHandler(BaseHTTPRequestHandler):
    previews: HTMLPreviews

    def log_message(self, *args: object) -> None:
        pass

    def respond(self, status: int, body: bytes, kind: str = "text/plain; charset=utf-8", grant: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        # The opaque sandbox can read its own static assets, including ES modules, but carries no app authority.
        self.send_header("Access-Control-Allow-Origin", "*")
        source = f"http://127.0.0.1:{self.server.server_port}/{grant}/" if grant else "'none'"
        self.send_header("Content-Security-Policy", "sandbox allow-scripts; default-src 'none'; "
                         f"script-src 'unsafe-inline' {source}; style-src 'unsafe-inline' {source}; "
                         f"img-src data: blob: {source}; font-src data: {source}; media-src {source}; "
                         f"connect-src {source}; base-uri 'none'; form-action 'none'; object-src 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            self.respond(403, b"Not a local preview address.")
            return
        try:
            parts = unquote(urlsplit(self.path).path).split("/")
            grant = parts[1] if len(parts) > 2 else ""
            relative = parts[2:]
            with self.previews.lock:
                root = self.previews.roots.get(grant)
            # Hidden folders may hold credentials, not page assets. Recheck symlinks after files change on disk.
            if (root is None or not relative or any(not p or p.startswith(".") or "\\" in p
                                                    or any(ord(c) < 32 for c in p) for p in relative)):
                self.respond(404, b"Preview file not found.")
                return
            if os.name == "nt" and any(":" in part for part in relative):
                self.respond(404, b"Preview file not found.")
                return
            requested = root.joinpath(*relative)
            path = requested.resolve()
            if (root not in path.parents or _hidden_asset(root, requested, path)
                    or path.suffix.lower() not in TYPES or not path.is_file()):
                self.respond(404, b"Preview file not found.")
                return
            with path.open("rb") as stream:
                if path.stat().st_size > ASSET_MAX:
                    self.respond(413, b"This preview asset is too large.")
                    return
                body = stream.read(ASSET_MAX + 1)
            if len(body) > ASSET_MAX:
                self.respond(413, b"This preview asset is too large.")
                return
            self.respond(200, body, TYPES[path.suffix.lower()], grant)
        except (OSError, ValueError, RuntimeError):
            self.respond(404, b"Preview file not found.")
