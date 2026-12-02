"""The wire between the host service's read listener and whoever asks it
(S-207, 02 §3a.10b). Light on purpose: a client imports this module and
nothing that gathers.

One request, one answer, one connection. Each is a single line of JSON
ending in a newline, over a Unix stream socket that only this user can
open. The request is ``{"v": 1, "home": "<ledger folder>", "read":
"<name>", "args": {...}}``; the answer is ``{"v": 1, "ok": true, "data":
...}`` or ``{"v": 1, "ok": false, "kind": "<why>", "error": "<one
line>"}``.

A client that gets no usable answer (nobody listening, another version,
a read the listener does not know, a listener serving another ledger)
gets ``None`` from :func:`ask` and does what it did before there was a
listener: it starts the command.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .primitives import names

VERSION = 1
SOCKET_NAME = "reads.sock"
#: One line of request; nothing a page asks for comes near this.
MAX_REQUEST_BYTES = 64 * 1024
#: An answer is a whole report at most (about 300 KB on a 500-lesson ledger).
MAX_ANSWER_BYTES = 32 * 1024 * 1024
CONNECT_TIMEOUT_SECS = 0.5

#: Why an answer is not ok. The first group means "ask the command
#: instead"; ``failed`` and ``no-home`` are the read's own failure, which
#: the command would have reported too.
KIND_UNKNOWN_READ = "unknown-read"
KIND_WRONG_HOME = "wrong-home"
KIND_BAD_REQUEST = "bad-request"
KIND_BUSY = "busy"
#: The listener runs older code than is on disk now (a landing it has not
#: restarted onto yet): the command, started fresh, runs the new code.
KIND_STALE_CODE = "stale-code"
#: The answer is the command's to make, never this service's: an inbox
#: item's packet that exceeds the transcript budget or names files to look at (``look_at``;
#: only the command, which can be stopped after its timeout, opens those).
KIND_COMMAND_ONLY = "command-only"
KIND_FAILED = "failed"
KIND_NO_HOME = "no-home"
_ASK_THE_COMMAND = frozenset({KIND_UNKNOWN_READ, KIND_WRONG_HOME, KIND_BAD_REQUEST, KIND_BUSY,
                              KIND_STALE_CODE, KIND_COMMAND_ONLY})

#: A Unix socket's address holds about 108 bytes; a ledger's cache folder
#: can be deeper than that (a test's always is).
_MAX_ADDRESS_BYTES = 100


@dataclass(frozen=True)
class Answer:
    """A read the listener made: ``data`` when it worked, else ``error``
    (one line, what the command would have printed)."""

    data: Any = None
    error: str | None = None


def socket_path(home: Path | str) -> Path:
    """Where the listener for *home* listens: beside the host service's
    heartbeat, under this ledger's own cache folder."""
    return names.home_cache(home) / SOCKET_NAME


@contextlib.contextmanager
def address(path: Path) -> Iterator[str | None]:
    """An address the socket calls accept for *path*, or ``None`` when
    there is none. A path too long for a socket address is reached through
    an open handle on its folder (``/proc/self/fd/<n>/<name>``), which is
    short whatever the folder's own path is."""
    raw = os.fsencode(str(path))
    if len(raw) <= _MAX_ADDRESS_BYTES:
        yield str(path)
        return
    if not os.path.isdir("/proc/self/fd"):
        yield None
        return
    try:
        fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        yield None
        return
    try:
        yield f"/proc/self/fd/{fd}/{path.name}"
    finally:
        os.close(fd)


def encode(message: dict) -> bytes:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def read_line(sock: socket.socket, limit: int) -> bytes | None:
    """One line from *sock* without its newline; ``None`` when the other
    side closed first or sent more than *limit* bytes."""
    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            return None
        end = chunk.find(b"\n")
        if end >= 0:
            chunks.append(chunk[:end])
            return b"".join(chunks)
        chunks.append(chunk)
        size += len(chunk)
        if size > limit:
            return None


def ask(home: Path | str, read: str, args: dict | None = None, *, timeout: float = 30.0) -> Answer | None:
    """Ask the listener for *home* to make *read*. ``None``: no usable
    answer, start the command instead. Never raises.

    A listener that accepted the request and then did not answer inside
    *timeout* is a failed read, not a reason to start the same work again
    beside it."""
    if not hasattr(socket, "AF_UNIX"):
        return None
    try:
        home_text = str(Path(home).expanduser().resolve())
        request = encode({"v": VERSION, "home": home_text, "read": read, "args": args or {}})
        path = socket_path(home)
    except Exception:  # noqa: BLE001 - whatever is wrong here, the command still works
        return None
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            with address(path) as where:
                if where is None:
                    return None
                sock.settimeout(CONNECT_TIMEOUT_SECS)
                sock.connect(where)
            sock.settimeout(timeout)
            sock.sendall(request)
        except OSError:
            return None
        try:
            line = read_line(sock, MAX_ANSWER_BYTES)
        except TimeoutError:
            return Answer(error=f"the host service did not answer the {read} read within {timeout:.0f}s")
        except OSError:
            return None
    finally:
        with contextlib.suppress(OSError):
            sock.close()
    if line is None:
        return None
    try:
        answer = json.loads(line)
    except ValueError:
        return None
    if not isinstance(answer, dict) or answer.get("v") != VERSION:
        return None
    if answer.get("ok") is True:
        return Answer(data=answer.get("data"))
    if answer.get("kind") in _ASK_THE_COMMAND or answer.get("kind") not in (KIND_FAILED, KIND_NO_HOME):
        return None
    error = answer.get("error")
    return Answer(error=error if isinstance(error, str) and error else f"the {read} read failed")
