"""Local MCP transport. Windows 10 1803+ has AF_UNIX in Winsock but not in CPython's address parser."""
from __future__ import annotations

import os
import socket
import tempfile
from pathlib import Path


def socket_parent() -> Path:
    """Allow room for either endpoint name within Winsock's 107-byte path budget."""
    from freehand.runtime import auth, filelock
    temp = Path(tempfile.gettempdir())
    candidates = [temp, auth.home()]
    fallback = None
    if os.getenv("LOCALAPPDATA"):
        fallback = Path(os.environ["LOCALAPPDATA"]) / "Temp" / "fh-sockets"
        candidates.append(fallback)
    for root in candidates:
        if root == fallback and root.parent.is_dir():
            try:
                filelock.private_directory(root)
            except OSError:
                continue
        if not root.is_dir():
            continue
        if len(str(root).encode("utf-8")) > 73:
            short = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetShortPathNameW(str(root), short, len(short))
            if not 0 < length < len(short):
                continue
            root = Path(short.value)
        if len(str(root).encode("utf-8")) <= 73 and filelock.private_access(root, writes_only=True):
            return root
    raise OSError("No private folder for local sockets. Choose a shorter private TEMP or FREEHAND_HOME.")


if os.name == "nt":
    import ctypes
    import select
    import struct

    ws = ctypes.WinDLL("ws2_32")
    ws.accept.restype = ctypes.c_size_t
    AF_UNIX = 1

    class LocalSocket(socket.socket):
        def __init__(self) -> None:
            super().__init__(AF_UNIX, socket.SOCK_STREAM)

        def _address(self, operation, path: str) -> None:
            raw = path.encode("utf-8")
            if not raw or len(raw) >= 108 or b"\0" in raw:
                raise OSError("Invalid local socket path. Choose a shorter TEMP or FREEHAND_HOME.")
            address = struct.pack("H108s", AF_UNIX, raw)
            if operation(ctypes.c_size_t(self.fileno()), address, len(address)) != 0:
                error = ws.WSAGetLastError()
                if operation != ws.connect or error != 10035:  # WSAEWOULDBLOCK
                    raise ctypes.WinError(error)
                _, ready, failed = select.select([], [self], [self], self.gettimeout())
                if failed:
                    raise ctypes.WinError(self.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR))
                if not ready:
                    raise socket.timeout()

        def bind(self, path: str) -> None:
            self._address(ws.bind, path)

        def connect(self, path: str) -> None:
            self._address(ws.connect, path)

        def accept(self) -> tuple[socket.socket, None]:
            if not select.select([self], [], [], self.gettimeout())[0]:
                raise socket.timeout()
            fd = ws.accept(ctypes.c_size_t(self.fileno()), None, None)
            if fd == ctypes.c_size_t(-1).value:
                raise ctypes.WinError(ws.WSAGetLastError())
            peer = socket.socket(AF_UNIX, socket.SOCK_STREAM, fileno=fd)
            # Winsock inherits FIONBIO from a listener with a timeout. Synchronize CPython's view of the handle.
            peer.settimeout(socket.getdefaulttimeout())
            return peer, None
else:
    def LocalSocket() -> socket.socket:
        return socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
