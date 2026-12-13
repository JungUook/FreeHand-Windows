"""Removal helpers for application data and snapshot restore."""
from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path
from uuid import uuid4


def _retry_readonly(function, path, error):
    if (os.name != "nt" or function not in (os.remove, os.unlink) or not isinstance(error[1], PermissionError)
            or os.path.islink(path) or not os.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY):
        raise error[1]
    os.chmod(path, stat.S_IWRITE)
    function(path)


def remove(path: Path, *, marker: str = "") -> None:
    if path.is_symlink() or not path.is_dir():
        try:
            path.unlink(missing_ok=True)
        except PermissionError as exc:
            _retry_readonly(os.unlink, path, (None, exc))
    elif os.name == "nt" and os.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        path.rmdir()
    elif marker:
        for entry in path.iterdir():
            if entry.name != marker:
                remove(entry)
        remove(path / marker)
        path.rmdir()
    else:
        shutil.rmtree(path, onerror=_retry_readonly)


def discard(path: Path) -> None:
    """Rename before traversing so an open output file cannot cost a session its metadata."""
    if os.name != "nt":
        shutil.rmtree(path)
        return
    staging = path.parent.parent / "deleting" / uuid4().hex
    from freehand.runtime.filelock import private_directory
    private_directory(staging.parent)
    try:
        os.rename(path, staging)
    except PermissionError as exc:
        raise RuntimeError("Still in use. Close background commands and try again.") from exc
    remove(staging)
