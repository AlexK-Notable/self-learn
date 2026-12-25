"""A session's standing instructions as a file.

Claude Code takes text to append to its system prompt as an argument or as a
file. An argument is limited: 128 KiB each on Linux, and on Windows 32,767
characters for the whole command line, past which the program does not start
(``WinError 206``, which the SDK reports as "Claude Code not found").
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

from .primitives import fsops

__all__ = ["ARG_MAX", "write"]

#: Longer text than this goes by file. Half of Windows' limit: the other
#: arguments share the line.
ARG_MAX = 16_000


def write(folder: Path, text: str) -> Path:
    """One file in *folder* for the same words, so calls beside each other
    share it. Files a day old go when a new one is written."""
    path = folder / f"doctrine-{hashlib.sha256(text.encode()).hexdigest()[:24]}.md"
    if not path.exists():
        for old in folder.glob("doctrine-*.md"):
            if time.time() - old.stat().st_mtime > 86400:
                old.unlink(missing_ok=True)
        fsops.private_write(path, text)
    return path
