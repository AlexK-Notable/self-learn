"""A session's standing instructions as a file.

Claude Code takes text to append to its system prompt as an argument or as a
file. An argument is limited: 128 KiB each on Linux, and on Windows 32,767
characters for the whole command line, past which the program does not start
(``WinError 206``, which the SDK reports as "Claude Code not found").
"""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from .primitives import fsops, locks

__all__ = ["ARG_MAX", "BriefFileError", "write"]

#: Longer text than this goes by file. Half of Windows' limit: the other
#: arguments share the line.
ARG_MAX = 16_000
#: Much longer than any session waits before it reads its file.
_KEPT_SECS = 24 * 3600
#: How long a call waits for the others using its folder. Each holds it for
#: one small write and a cleanup.
_WAIT_SECS = 10.0


class BriefFileError(OSError):
    """The file could not be written, so there is nothing to hand over."""


def write(folder: Path, text: str) -> Path:
    """A file in *folder* holding exactly *text*, written anew for every
    call: Claude Code reads it as instructions, so what an earlier call
    left there is never trusted. Calls with the same words share the file.
    One nobody was given for a day goes. One call at a time per folder, in
    any process: a cleanup that found a file expired must not remove it once
    another call has been given it."""
    from .accounts import keys

    if keys.contains(text):
        raise BriefFileError("A held API key occurs in the instructions.")
    data = text.encode()
    path = folder / f"doctrine-{hashlib.sha256(data).hexdigest()[:24]}.md"
    try:
        fsops.ensure_private_parent(folder)
        lock = folder / "doctrine.lock"
        with (locks.open_lock(lock, purpose="private") as handle,
              locks.acquire(handle.fileno(), path=lock, wait=_WAIT_SECS)):
            _refresh(path, data)
            _clean_up(folder, path)
    except OSError as exc:
        raise BriefFileError(f"the session's instructions could not be written to a file: {exc}") from exc
    return path


def _refresh(path: Path, data: bytes) -> None:
    if fsops.is_link(path):
        path.unlink()
    try:
        fsops.private_write(path, data)
    except OSError:
        # Windows may refuse to replace a file another session is reading.
        if fsops.is_link(path) or path.read_bytes() != data:
            raise
        os.utime(path)


def _clean_up(folder: Path, kept: Path) -> None:
    for old in folder.glob("doctrine-*.md"):
        try:
            if old != kept and time.time() - old.lstat().st_mtime > _KEPT_SECS:
                old.unlink()
        except OSError:
            continue  # in use
