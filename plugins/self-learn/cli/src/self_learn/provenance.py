"""Who wrote a turn recorded as typed (2026-10-19; spec 02-schema.md
§"Transcript refs", role rule 10).

Claude Code records text another program types into a session's terminal
exactly like text the person typed: ``origin.kind == "human"``,
``promptSource == "typed"``. Herdr types an orchestrating agent's brief into
a worker's pane that way (a long text arrives inside the
``<pasted_content …>`` wrapper of a bracketed paste, which the person's own
pastes carry too). Read as the person's words, such a brief becomes a lesson
or a "ruling" the person never made.

A turn :func:`refs.role_of` would call ``user`` is written by an agent when
one of three signs holds (:func:`agent_written`):

1. **Tagged.** Its whole text -- after at most one ``<pasted_content>``
   wrapper -- is one ``<agent-message>…</agent-message>`` element, or one
   element herdr-core's ``hc`` writes (:func:`is_tagged`,
   :func:`is_hc_delivered`). Agents tag what they send through herdr since
   2026-10-19. ``hc`` (2026-11-22, W-397) wraps a send whose sender is an
   agent's terminal in ``<hc from="t1 lead">…</hc>``, a template launch's
   first message in ``<hc from="…" reach="…">…</hc>``, and its own notes
   to a parent in ``<hc>…</hc>``. hc adds the element when the sending
   command runs inside a terminal whose program reported an agent status,
   a nested shell there included, so the person's own ``!hc send …`` from
   a Claude Code pane is wrapped too: when the caller passes the sends, an
   hc element whose inner text such a ``!`` command in another session sent
   (:meth:`SentIndex.person_sent`) stays the person's, unless that inner
   text is itself tagged (the person relayed an agent's message). A person who pastes
   an agent's message, or two hc deliveries, and writes beside it is not
   tagged: their own words are in the turn.
2. **An accepted suggestion.** ``promptSource == "suggestion_accepted"``:
   Claude Code's own suggested prompt, accepted with one keystroke.
3. **Sent.** Another session made a tool call whose text mentions herdr
   or runs ``hc send`` / ``hc run`` (:func:`is_send_call`) at most
   :data:`SEND_WINDOW_SECS` before the turn (and at most
   :data:`SEND_SKEW_SECS` after it), and that text holds the turn's whole
   text (:meth:`SentIndex.sender_of`). This covers untagged history. A
   turn shorter than :data:`SHORT_CHARS` after :func:`fold` must sit in
   the call as one quoted argument, so ``1`` or ``yes`` never matches a
   pane id or a stray word. Measured 2026-10-19 over every transcript on
   the maintainer's machine: 195 of 2,684 typed turns matched; a prototype
   found 178 of its matches within 30 seconds of the send and none later
   than 400 seconds, and a six-hour window found no more.

Senders are read from Claude Code, Codex, Hermes, agy and pi. JSONL
files are cached by path, file identity, size and timestamps, including the fingerprints of
referenced brief files. Hermes reads are cached against both the database
and its WAL, since WAL changes need not change the database file. A listener on
new code can start a separate ``provenance warm`` command to rebuild its
saved JSONL index. The command does not open the Hermes database.

Packet context labels are display evidence from live stores. The service refuses
changes it observes when checking a transcript descriptor before and after a
parse, a brief fingerprint, or database and WAL stamps around a query. These
checks take place at different times. A warm label can differ from a fresh
reader's during a rewrite or database lock, and a directory rotated away and
back between checks can escape detection. Mining uses the full reader.

Literal file substitutions in a herdr or hc text argument are read only when the
file has neither an mtime nor a ctime later than the send. No shell is executed or variables expanded.
"""

from __future__ import annotations

import bisect
import contextlib
import contextvars
import dataclasses
import functools
import hashlib
import json
import re
import math
import os
import shlex
import sqlite3
import stat
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Iterable, Iterator, Sequence

from .primitives import fsops, names

__all__ = [
    "AGENT_CLOSE",
    "AGENT_OPEN",
    "SEND_SKEW_SECS",
    "SEND_WINDOW_SECS",
    "SHORT_CHARS",
    "Send",
    "SentIndex",
    "agent_written",
    "fold",
    "is_hc_delivered",
    "is_send_call",
    "is_tagged",
    "sender_dirs",
    "sweep",
    "unwrap_paste",
]

AGENT_OPEN = "<agent-message>"
AGENT_CLOSE = "</agent-message>"
HC_CLOSE = "</hc>"
#: How long before a turn a send may have been made (module docstring, sign 3).
SEND_WINDOW_SECS = 30 * 60
#: How long after a turn a send may be stamped: the sender's row and the
#: receiver's row are written by two processes on one machine.
SEND_SKEW_SECS = 5
#: Folded turns shorter than this must appear in the send as one quoted argument.
SHORT_CHARS = 40
#: Claude Code's ``promptSource`` for a suggested prompt the person accepted.
SUGGESTION_ACCEPTED = "suggestion_accepted"

_PASTE = re.compile(r"\A\s*<pasted_content\b[^>]*>\n?(.*?)\n?</pasted_content\b[^>]*>\s*\Z", re.S)
_ESCAPED_SPACE = re.compile(r"\\[nrt]")
_DROPPED = re.compile(r"[\\\"'`]")
_WS = re.compile(r"\s+")
_HERDR = b"herdr"
#: The opening tag hc writes: ``<hc>``, or ``<hc`` with ``name="value"``
#: attributes only (0.1.22 writes ``from`` and ``reach``).
_HC_OPEN = r'<hc(?:\s+[A-Za-z_][\w.-]*="[^"\n]*")*\s*>'
_HC_OPEN_AT_START = re.compile(_HC_OPEN)
_HC_TAGS = re.compile(_HC_OPEN + "|" + re.escape(HC_CLOSE))
#: Backtick code (a fence, or a span on one line): a tag quoted there is prose.
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
#: A close followed later by an opening tag may be the boundary between two
#: elements with the person's words between them; when the inner text holds
#: one anywhere, no tag is treated as prose.
_CLOSE_THEN_OPEN = re.compile(re.escape(HC_CLOSE) + r".*?" + _HC_OPEN, re.S)
#: A call of herdr-core's CLI that hands text to a terminal: the word ``hc``
#: (not part of a longer word or file name; after an escaped newline or tab
#: when the call is stored JSON-escaped), optionally ``--json``, then
#: ``send`` or ``run``; or the same words as an argv list (``"hc", "send"``,
#: quotes JSON-escaped or not).
_HC_CALL_PAT = (r"(?:(?<![\w.-])|(?<=\\[nt]))hc(?:\s+--json)?\s+(?:send|run)\b"
                r'|\\?"(?:[^"\s\\]*/)?hc\\?"\s*,\s*\\?"(?:--json\\?"\s*,\s*\\?")?(?:send|run)\\?"')
_HC_CALL = re.compile(_HC_CALL_PAT)
_HC_CALL_BYTES = re.compile(_HC_CALL_PAT.encode())
#: What every match of :data:`_HC_CALL_PAT` holds: ``hc`` followed by
#: whitespace (the command form) or by a closing quote, JSON-escaped or not
#: (the argv form). The sweep tests each transcript line for this first:
#: it starts with a literal, so the search is a byte scan, while the full
#: pattern can begin at any quote and ran at 40 MB/s against 1 GB/s
#: (2026-11-23: a sweep of 9.35 GB took 233 s, not 9 s, and every inbox
#: packet timed out).
_HC_CALL_GATE = re.compile(rb'hc(?:\s|\\?"|\\[nrt])')
#: The command form as its bytes are stored when the whitespace after ``hc``
#: was a tab or a newline: JSON writes those as ``\t`` and ``\n``, which no
#: ``\s`` matches. The decoded text decides whether the row is a send; this
#: only keeps such a line from being dropped unread (review of S-163).
_HC_CALL_ESCAPED = re.compile(rb"hc(?:\s|\\[nrt])+(?:--json(?:\s|\\[nrt])+)?(?:send|run)\b")
_CODEX_CALLS = ("function_call", "custom_tool_call", "local_shell_call")
#: How a short sent text is quoted: shell quotes, or a JSON-escaped double quote.
_QUOTES = ('"', "'", '\\"')


def unwrap_paste(text: str) -> str:
    """``text`` without one ``<pasted_content …>…</pasted_content …>``
    wrapper around all of it; ``text`` itself when it has none."""
    m = _PASTE.match(text)
    return m.group(1) if m else text


def is_tagged(text: str) -> bool:
    """Sign 1: the whole text, after at most one paste wrapper, is one
    ``<agent-message>`` element or one element hc wrote
    (:func:`is_hc_delivered`)."""
    body = unwrap_paste(text).strip()
    return (
        body.startswith(AGENT_OPEN)
        and body.endswith(AGENT_CLOSE)
        and body.count(AGENT_OPEN) == 1
    ) or _is_hc_element(body)


def is_hc_delivered(text: str) -> bool:
    """The whole text, after at most one paste wrapper, is one element
    herdr-core's ``hc`` wrote, whatever it holds (02 §3a.6 rule 10,
    "delivered by hc")."""
    return _is_hc_element(unwrap_paste(text).strip())


def _is_hc_element(body: str) -> bool:
    """``body`` opens with an hc tag that only its final ``</hc>`` closes.
    Nested hc tags balance; tags inside backtick code are prose and are not
    counted, unless a close is followed anywhere by an opening tag (then every
    tag counts). Two elements with words between them close the first one
    early."""
    first = _HC_OPEN_AT_START.match(body)
    if first is None or not body.endswith(HC_CLOSE) or len(body) < first.end() + len(HC_CLOSE):
        return False
    end = len(body) - len(HC_CLOSE)
    inner = body[first.end():end]
    if _CLOSE_THEN_OPEN.search(inner) is None:
        inner = _CODE.sub(lambda m: " " * len(m.group(0)), inner)
    depth = 1
    for tag in _HC_TAGS.finditer(inner):
        depth += -1 if tag.group(0) == HC_CLOSE else 1
        if depth == 0:
            return False
    return depth == 1


def _hc_inner(text: str) -> str | None:
    """What an hc element holds, without its outer tags; None when ``text``
    is not one (:func:`is_hc_delivered`)."""
    body = unwrap_paste(text).strip()
    first = _HC_OPEN_AT_START.match(body)
    if first is None or not _is_hc_element(body):
        return None
    return body[first.end():len(body) - len(HC_CLOSE)]


def is_send_call(text: str) -> bool:
    """A tool call's text hands text to another terminal: it mentions
    herdr, or runs ``hc send`` or ``hc run`` (sign 3)."""
    return "herdr" in text or _HC_CALL.search(text) is not None


def fold(text: str) -> str:
    """The text with what shell and JSON quoting change taken out: escaped
    newlines and tabs become spaces, backslashes, quotes and backticks are
    dropped, and whitespace runs become one space. A sent text and the turn
    it became fold to the same string."""
    return _WS.sub(" ", _DROPPED.sub("", _ESCAPED_SPACE.sub(" ", text))).strip()


def _epoch(ts: object) -> float | None:
    if not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


@dataclass(frozen=True)
class Send:
    """One tool call that sends (:func:`is_send_call`): when, from which session, its text."""

    at: float
    session: str
    raw: str
    folded: str
    cwd: str | None = None
    file_text: bool = False
    command: str | None = None
    #: A command the person ran themselves (a Claude Code ``!`` command),
    #: never an agent's send: only :meth:`SentIndex.person_sent` reads it.
    by_person: bool = False


class SentIndex:
    """Sends in time order (sign 3).

    ``unread`` names each sender source the sweep could not read (a brief
    file, a transcript, a folder it could not list, the Hermes database)
    with a plain reason. ``complete`` is False while any is unread, unless
    the caller has decided to go on without them (:meth:`tolerate`)."""

    def __init__(self, sends: Iterable[Send] = (), *, complete: bool = True,
                 unread: dict[str, str] | None = None) -> None:
        self.unread: dict[str, str] = dict(unread or {})
        self.complete = complete and not self.unread
        self._sends = sorted(sends, key=lambda s: s.at)
        self._times = [s.at for s in self._sends]

    def tolerate(self, sources: Iterable[str]) -> None:
        """Count the sweep complete when every unread source is one of
        ``sources``: the caller goes on without them (the miner does so for
        a source unreadable on several runs in a row, and says so)."""
        if self.unread and set(self.unread) <= set(sources):
            self.complete = True

    def __len__(self) -> int:
        return len(self._sends)

    def sender_of(self, text: str, at: float | None, session: str | None) -> Send | None:
        """The latest send from a session other than ``session``, made at
        most :data:`SEND_WINDOW_SECS` before ``at``, that holds ``text``
        (module docstring, sign 3); None when there is none or ``at`` is
        unknown. Commands the person ran themselves are never senders."""
        return self._find(unwrap_paste(text).strip(), at, session, by_person=False)

    def person_sent(self, text: str, at: float | None, session: str | None) -> Send | None:
        """The latest command the person ran themselves in a session other
        than ``session`` (a Claude Code ``!`` command), in the same window,
        that holds ``text`` by the same rules as :meth:`sender_of`."""
        return self._find(text.strip(), at, session, by_person=True)

    def _find(self, body: str, at: float | None, session: str | None, *, by_person: bool) -> Send | None:
        if at is None:
            return None
        folded = fold(body)
        if not folded:
            return None
        short = len(folded) < SHORT_CHARS
        lo = bisect.bisect_left(self._times, at - SEND_WINDOW_SECS)
        hi = bisect.bisect_right(self._times, at + SEND_SKEW_SECS)
        for send in reversed(self._sends[lo:hi]):
            if send.by_person != by_person or send.session == session or folded not in send.folded:
                continue
            if send.file_text and folded != send.folded:
                continue
            if short and not send.file_text and not any(q + body + q in send.raw for q in _QUOTES):
                continue
            return send
        return None


def agent_written(entry: dict, text: str, sent: SentIndex | None = None) -> bool:
    """True when the typed turn ``entry``, whose text is ``text``, was
    written by an agent (module docstring: signs 1-3; sign 3, and the
    person's own hc sends, only when ``sent`` is given)."""
    if entry.get("promptSource") == SUGGESTION_ACCEPTED:
        return True
    tagged = is_tagged(text)
    if sent is None or not len(sent):
        return tagged
    ts = entry.get("timestamp")
    att = entry.get("attachment")
    if ts is None and isinstance(att, dict):
        ts = att.get("timestamp")
    at = _epoch(ts)
    session = entry.get("sessionId")
    session = session if isinstance(session, str) else None
    if tagged:
        inner = _hc_inner(text)
        # An agent's tagged text the person relayed with ``!hc send`` stays the agent's.
        return inner is None or is_tagged(inner) or sent.person_sent(inner, at, session) is None
    return sent.sender_of(text, at, session) is not None


# ------------------------------------------------------------ the sweep


# The service shares its process with nightly jobs. These limits are per packet.
SWEEP_BYTES = 384 << 20
SWEEP_FILES = 32
QUOTE_BYTES = 144 << 20
HERMES_BYTES = 8 << 20
MAX_ROW_BYTES = 32 << 20
SAVED_INDEX_BYTES = 64 << 20
SEND_COUNT = 8192
SEND_CHARS = 32 << 20


def _send_chars(send: Send) -> int:
    return len(send.raw) + len(send.folded) + len(send.session) + len(send.cwd or "") + len(send.command or "")


class NotSmall(Exception):
    """The evidence needs the independently killable packet command."""


class SenderScanBudget(NotSmall):
    """More sender files or bytes need parsing than this packet allows."""


@dataclass
class PacketBudget:
    deadline: float
    sweep_bytes: int = 0
    sweep_files: int = 0
    quote_bytes: int = 0
    quote_rows: int = 0
    hermes_bytes: int = 0
    new_sends: int = 0
    new_send_chars: int = 0

    def charge_sends(self, sends: Sequence[Send]) -> None:
        self.new_sends += len(sends)
        self.new_send_chars += sum(_send_chars(s) for s in sends)
        if self.new_sends > SEND_COUNT or self.new_send_chars > SEND_CHARS:
            raise NotSmall("new sender history size")

    def check(self) -> None:
        if time.monotonic() >= self.deadline:
            raise NotSmall("transcript deadline")

    def charge(self, size: int, *, quote: bool) -> None:
        self.check()
        if quote:
            self.quote_bytes += size
            if self.quote_bytes > QUOTE_BYTES:
                raise NotSmall("quoted transcript bytes")
        else:
            self.sweep_files += 1
            self.sweep_bytes += size
            if self.sweep_bytes > SWEEP_BYTES or self.sweep_files > SWEEP_FILES:
                raise SenderScanBudget("sender scan budget")


@contextlib.contextmanager
def packet_file(path: Path, roots: Sequence[Path], budget: PacketBudget, *, quote: bool):
    """Only consume an opened regular file inside one of the resolved stores."""
    budget.check()
    real = path.resolve()
    if not any(real.is_relative_to(root) for root in roots):
        raise NotSmall("outside transcript stores")
    try:
        expected = _path_stat(real)
        if not stat.S_ISREG(expected.st_mode):
            raise NotSmall("special transcript file")
        fd = fsops.open_regular(real, policy="resolved")
    except OSError as exc:
        raise NotSmall("cannot open admitted transcript") from exc
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not _same_transcript(expected, opened):
            raise NotSmall("transcript replaced during open")
        if sys.platform.startswith("linux"):
            target = Path(os.readlink(f"/proc/self/fd/{fd}"))
            if not any(target.is_relative_to(root) for root in roots):
                raise NotSmall("opened transcript outside stores")
        # A renamed containing directory must not redirect the checked open.
        if path.resolve() != real or not _same_transcript(_path_stat(real), opened):
            raise NotSmall("transcript moved during open")
        budget.charge(opened.st_size, quote=quote)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream, opened
            if not _same_transcript(opened, os.fstat(fd)) or not _same_transcript(opened, _path_stat(path)):
                raise NotSmall("transcript changed during read")
    except OSError as exc:
        raise NotSmall("cannot verify transcript") from exc
    finally:
        os.close(fd)


def packet_rows(stream: BinaryIO, size: int, budget: PacketBudget) -> Iterator[bytes]:
    """A growing file or a single enormous row must not bypass admission."""
    remaining = size
    while row := stream.readline(min(remaining, MAX_ROW_BYTES) + 1):
        budget.check()
        remaining -= len(row)
        if remaining < 0 or len(row) > MAX_ROW_BYTES:
            raise NotSmall("growing transcript or oversized row")
        yield row


def sender_dirs(transcript_roots: Sequence[Path]) -> list[Path]:
    """Transcript roots and the other harness stores beside .claude/projects.
    An arbitrary transcripts folder never causes a scan of the user's home.
    """
    out: list[Path] = []
    for root in transcript_roots:
        out.append(root)
        if root.name == "projects" and root.parent.name == ".claude":
            home = root.parent.parent
            out.extend([home / ".codex" / "sessions", home / ".hermes",
                        home / ".gemini" / "antigravity-cli" / "brain",
                        home / ".pi" / "agent" / "sessions"])
    return out


_BASH_INPUT = re.compile(r"\A<bash-input>(.*)</bash-input>\Z", re.S)


def _claude_person_sends(raw: dict, fallback_session: str) -> list[Send]:
    """A ``!`` command the person ran in a Claude Code session (a user row
    whose whole text is ``<bash-input>…</bash-input>``) that sends."""
    message = raw.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    at = _epoch(raw.get("timestamp"))
    if at is None or raw.get("isMeta") or not isinstance(content, str):
        return []
    m = _BASH_INPUT.match(content.strip())
    if m is None or not is_send_call(m.group(1)):
        return []
    session = raw.get("sessionId")
    session = session if isinstance(session, str) else fallback_session
    cmd = m.group(1)
    return [Send(at, session, cmd, fold(cmd), _cwd(raw.get("cwd")), by_person=True)]


def _claude_sends(raw: dict, fallback_session: str) -> list[Send]:
    if raw.get("type") == "user":
        return _claude_person_sends(raw, fallback_session)
    if raw.get("type") != "assistant":
        return []
    at = _epoch(raw.get("timestamp"))
    message = raw.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if at is None or not isinstance(content, list):
        return []
    session = raw.get("sessionId")
    session = session if isinstance(session, str) else fallback_session
    out: list[Send] = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        inp = block.get("input")
        cmd = inp.get("command") if isinstance(inp, dict) else None
        if isinstance(cmd, str) and is_send_call(cmd):
            out.append(Send(at, session, cmd, fold(cmd), _cwd(_object(inp).get("cwd") or raw.get("cwd"))))
    return out


def _codex_sends(raw: dict, session: str, cwd: str | None = None) -> list[Send]:
    payload = raw.get("payload")
    if raw.get("type") != "response_item" or not isinstance(payload, dict):
        return []
    if payload.get("type") not in _CODEX_CALLS:
        return []
    at = _epoch(raw.get("timestamp"))
    body = payload.get("arguments") or payload.get("input") or payload.get("action")
    text = body if isinstance(body, str) else json.dumps(body)
    if at is None or not is_send_call(text):
        return []
    # Preserve the original text for the established inline rule. Decode the
    # command separately for file substitutions; JSON escaping is not shell syntax.
    args = _object(body)
    call_cwd = _cwd(args.get("workdir") or args.get("cwd")) or cwd
    cmd = args.get("cmd") or args.get("command")
    if isinstance(cmd, list) and len(cmd) == 3 and cmd[1] in ("-c", "-lc"):
        cmd = cmd[2]
    command = cmd if isinstance(cmd, str) else text
    return [Send(at, session, text, fold(text), call_cwd, command=command)]


# A bad stored row/store must not interrupt unrelated provenance lookups.
_ROW_ERRORS = (OSError, ValueError, TypeError, AttributeError, LookupError, OverflowError, RecursionError)


def _path_text_ok(value: str) -> bool:
    return "\0" not in value and not any(0xD800 <= ord(c) <= 0xDFFF for c in value)


def _cwd(value: object) -> str | None:
    if isinstance(value, str) and not _path_text_ok(value):
        raise ValueError("invalid stored directory")
    return value if isinstance(value, str) and Path(value).is_absolute() else None


def _checked_sends(sends: list[Send]) -> list[Send]:
    for send in sends:
        if not _path_text_ok(send.raw) or not _path_text_ok(send.command or ""):
            raise ValueError("invalid stored command")
        _cwd(send.cwd)
    return sends


def _object(value: object) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def _pi_sends(raw: dict, session: str, cwd: str | None) -> list[Send]:
    message = _object(raw.get("message"))
    at = _epoch(raw.get("timestamp"))
    if raw.get("type") != "message" or message.get("role") != "assistant" or at is None:
        return []
    out = []
    content = message.get("content")
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict) or block.get("type") != "toolCall" or block.get("name") != "bash":
            continue
        args = _object(block.get("arguments"))
        cmd = args.get("command")
        if isinstance(cmd, str) and is_send_call(cmd):
            out.append(Send(at, session, cmd, fold(cmd), _cwd(args.get("cwd")) or cwd))
    return out


def _agy_sends(raw: dict, session: str) -> list[Send]:
    at = _epoch(raw.get("created_at"))
    if raw.get("type") != "PLANNER_RESPONSE" or at is None:
        return []
    out = []
    calls = raw.get("tool_calls")
    for call in calls if isinstance(calls, list) else []:
        if not isinstance(call, dict) or call.get("name") != "run_command":
            continue
        args = _object(call.get("args"))
        cmd = args.get("CommandLine")
        if isinstance(cmd, str) and is_send_call(cmd):
            out.append(Send(at, session, cmd, fold(cmd), _cwd(args.get("Cwd"))))
    return out


def _read_hermes_sends(path: Path, budget: PacketBudget | None = None) -> list[Send] | None:
    """Read only assistant terminal calls; no inferred session directory."""
    out = []
    text_chars = 0
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            if budget is not None:
                db.set_progress_handler(lambda: int(time.monotonic() >= budget.deadline), 1000)
                pages = db.execute("PRAGMA page_count").fetchone()[0]
                page_size = db.execute("PRAGMA page_size").fetchone()[0]
                if pages * page_size > HERMES_BYTES:
                    raise NotSmall("opened Hermes store size")
            rows = db.execute("SELECT session_id, timestamp, tool_calls FROM messages "
                              "WHERE role='assistant' AND (tool_calls LIKE '%herdr%' OR tool_calls LIKE '%hc%')")
            for session, at, encoded in rows:
                try:
                    if not isinstance(at, (int, float)) or not math.isfinite(at):
                        continue
                    calls = json.loads(encoded)
                    row_sends = []
                    for call in calls if isinstance(calls, list) else []:
                        fn = _object(_object(call).get("function"))
                        args = _object(fn.get("arguments"))
                        cmd = args.get("command")
                        if fn.get("name") == "terminal" and isinstance(cmd, str) and is_send_call(cmd):
                            if budget is not None:
                                text_chars += len(cmd) + len(str(session)) + len(str(args.get("workdir") or ""))
                                if text_chars > HERMES_BYTES or len(out) + len(row_sends) >= 4096:
                                    raise NotSmall("Hermes send history size")
                            row_sends.append(Send(at, "hermes:" + str(session), cmd, fold(cmd),
                                                  _cwd(args.get("workdir"))))
                    out.extend(_checked_sends(row_sends))
                except _ROW_ERRORS:
                    continue
        finally:
            db.close()
    except (sqlite3.Error, *_ROW_ERRORS):
        if budget is not None:
            budget.check()
        return None
    return out


DbStamp = tuple[int, int, int, int, int] | None
_HERMES_CACHE: dict[str, tuple[tuple[DbStamp, DbStamp], tuple[Send, ...]]] = {}


def _db_stamp(path: Path) -> DbStamp:
    try:
        st = _path_stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino, st.st_dev, st.st_ctime_ns


def _hermes_sends(configured: Path, generation: int, budget: PacketBudget | None = None) -> list[Send]:
    """Query the admitted database. A WAL change invalidates even an unchanged main file."""
    path = configured.resolve()
    store = configured.parent.resolve()
    wal = path.with_name(path.name + "-wal")

    def stamps():
        if budget is not None:
            budget.check()
            if not path.is_relative_to(store):
                raise NotSmall("external Hermes store")
            for source in (path, wal, path.with_name(path.name + "-shm")):
                try:
                    mode = source.lstat().st_mode
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(mode):
                    raise NotSmall("special Hermes store")
        try:
            main = _db_stamp(path)
            if budget is not None:
                # Verify the configured name still directly names this target.
                # An indirect alias needs the command to follow its chain.
                linked = configured.is_symlink()
                named = store / (configured.readlink() if linked else configured.name)
                if named != path or (linked and main is None) or _db_stamp(configured) != main:
                    raise NotSmall("Hermes database replaced")
            return main, _db_stamp(wal)
        except OSError:
            if budget is not None:
                raise NotSmall("cannot verify Hermes stamps")
            # An unrestricted read can still query SQLite. Unknown metadata
            # rules out reusing or saving a cached result for this read.
            return None

    stamp = stamps()
    size = sum(fp[1] for fp in stamp or () if fp is not None)
    if budget is not None:
        budget.hermes_bytes += size
        if budget.hermes_bytes > HERMES_BYTES:
            raise NotSmall("Hermes store size")
    key = str(path)
    with _DISK_LOCK:
        hit = _HERMES_CACHE.get(key) if generation == _DISK.generation else None
    if stamp is not None and hit is not None and hit[0] == stamp:
        return list(hit[1])
    found = _read_hermes_sends(path) if budget is None else _read_hermes_sends(path, budget)
    after = stamps()
    if budget is not None and after != stamp:
        raise NotSmall("Hermes database changed during query")
    if found is None:
        if stamp is None or stamp[0] is not None:
            if budget is not None:
                raise NotSmall("could not read Hermes database")
            raise OSError("the Hermes database could not be queried (its layout may have changed, "
                          "or it is locked or damaged)")
        return []
    # A view can repeat text across rows.
    cacheable = (size <= HERMES_BYTES and len(found) <= 4096
                 and sum(map(_send_chars, found)) <= HERMES_BYTES)
    with _DISK_LOCK:
        if cacheable and generation == _DISK.generation and stamp is not None and stamp == after:
            _HERMES_CACHE.clear()  # one small database, even when the command sweeps many stores
            _HERMES_CACHE[key] = (stamp, tuple(found))
    return found


# Only a whole double-quoted substitution in the TEXT argument is eligible.
# Parsing tokens keeps quoted prose, file reads elsewhere in the command, and
# pane IDs from becoming sends. Deliberately not a shell interpreter.
_FILE_ARG = re.compile(r'"\$\((?:cat\s+(?:--\s+)?|<\s*)([^()\n]+)\)"')


def _brief_paths(send: Send) -> list[Path]:
    candidates: dict[str, str] = {}

    source = send.command or send.raw

    def substitute(match: re.Match) -> str:
        quote = None
        escaped = False
        for char in source[:match.start()]:
            if escaped:
                escaped = False
            elif char == "\\" and quote != "'":
                escaped = True
            elif char == quote:
                quote = None
            elif char in ("'", '"') and quote is None:
                quote = char
        if quote is not None or escaped:
            return match.group(0)
        marker = f"__self_learn_file_{len(candidates)}__"
        candidates[marker] = match.group(1)
        return marker

    command = _FILE_ARG.sub(substitute, source)
    if not candidates or "<<" in command or "`" in command:
        return []
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>\n")
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []
    out = []
    segment: list[str] = []
    # Any possible cwd mutation makes relative resolution uncertain, even
    # inside a compound command (e.g. `then cd ...`). False negatives are safe.
    changed_dir = any(t in ("cd", "pushd", "popd", "eval", "source", ".") for t in tokens)
    for token in [*tokens, ";"]:
        if token not in (";", "&&", "||", "|", "&", "\n"):
            segment.append(token)
            continue
        args = segment
        segment = []
        text_arg = _text_argument(args)
        literal = candidates.get(text_arg) if text_arg is not None else None
        if literal is None:
            continue
        try:
            names = shlex.split(literal)
        except ValueError:
            continue
        if len(names) != 1 or any(c in names[0] for c in "$`*?[]~\n;<>&|") or names[0].startswith("-"):
            continue
        if not _path_text_ok(names[0]):
            raise ValueError("invalid stored filename")
        path = Path(names[0])
        if not path.is_absolute():
            if send.cwd is None or changed_dir:
                continue
            cwd = _cwd(send.cwd)
            if cwd is None:
                continue
            path = Path(cwd) / path
        out.append(path)
    return out


#: ``hc run`` options that take a value; every other option is a flag.
_HC_RUN_VALUED = frozenset(("--name", "--cwd", "--on", "--label", "--parent", "--timeout"))
#: ``hc send`` options that take a value.
_HC_SEND_VALUED = frozenset(("--if", "--timeout"))


def _text_argument(args: list[str]) -> str | None:
    """The token that carries the sent text in one simple command, or None:
    the TEXT of ``herdr [--session NAME] agent prompt|pane send-text TARGET
    TEXT``, of ``hc [--json] send [OPTIONS] TARGET TEXT``, or the last
    argument of ``hc [--json] run [OPTIONS] PROGRAM … TASK`` when a program
    word comes before it (02 §3a.6 rule 10, file-backed send)."""
    if not args:
        return None
    if args[0] == "herdr":
        rest = args[1:]
        if rest[:1] == ["--session"]:
            rest = rest[2:]
        if len(rest) < 4 or rest[:2] not in (["agent", "prompt"], ["pane", "send-text"]):
            return None
        return rest[3]
    if args[0] != "hc":
        return None
    rest = args[1:]
    if rest[:1] == ["--json"]:
        rest = rest[1:]
    if not rest or rest[0] not in ("send", "run"):
        return None
    verb, rest = rest[0], rest[1:]
    if verb == "send":
        words, i = [], 0
        while i < len(rest):
            word = rest[i]
            i += 2 if word in _HC_SEND_VALUED else 1
            if not word.startswith("--"):
                words.append(word)
        return words[1] if len(words) == 2 else None
    i = 0
    while i < len(rest) and rest[i].startswith("-"):
        i += 2 if rest[i] in _HC_RUN_VALUED else 1
    argv = rest[i:]
    return argv[-1] if len(argv) >= 2 else None


Fingerprint = tuple[int, int, int, int, int, int]


def _path_stat(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
    info = path.stat() if follow_symlinks else path.lstat()
    if os.name == "nt" and stat.S_ISREG(info.st_mode):
        from .primitives._fsops_windows import stat_provenance

        # Windows path stat can report creation time as ctime. Sample the
        # same change time as the open reader, even on a cache hit: a rewrite
        # can keep the inode and size and set mtime back to its old value.
        return stat_provenance(path, follow_symlinks=follow_symlinks)
    return info


def _stat_fingerprint(st: os.stat_result) -> Fingerprint:
    return st.st_mtime_ns, st.st_size, st.st_ctime_ns, st.st_ino, st.st_mode, st.st_dev


def _fingerprint(path: Path) -> Fingerprint | None:
    try:
        return _stat_fingerprint(_path_stat(path))
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None


def _expand_files(sends: Iterable[Send], deps: dict[Path, Fingerprint | None],
                  unread: list[tuple[Path, str]] | None = None, budget: PacketBudget | None = None) -> list[Send]:
    """The text of each FILE the sends named. A file that passed every test
    but could not be opened, read or decoded is appended to ``unread`` with
    the reason: its text is missing for a reason its fingerprint does not
    record (no file handles left, an I/O error), so the next sweep must try
    again."""
    out: list[tuple[Path, Send]] = []
    conflicted: set[Path] = set()

    def incomplete(path: Path, *, changed: bool = False, reason: str = "could not be read") -> None:
        if budget is not None:
            raise NotSmall("changing or unreadable sender brief")
        if changed:
            conflicted.add(path)
        if unread is not None:
            unread.append((path, "changed while it was being read" if changed else reason))

    for send in sends:
        try:
            paths = _brief_paths(send)
        except _ROW_ERRORS:
            continue
        for path in paths:
            if path in conflicted:
                continue
            try:
                before = _fingerprint(path)
            except OSError as exc:
                incomplete(path, reason=_reason(exc))
                continue
            if path in deps and deps[path] != before:
                incomplete(path, changed=True)
                continue
            deps[path] = before  # Missing files are dependencies too.
            if before is None or not stat.S_ISREG(before[4]) or before[0] / 1e9 > send.at or before[2] / 1e9 > send.at:
                continue
            # Bound reads and avoid blocking if a regular file becomes a FIFO.
            if before[1] > 1024 * 1024:
                continue
            if budget is not None:
                budget.charge(before[1], quote=False)
            body = None
            failure = "could not be read"
            try:
                fd = fsops.open_regular(path, policy="provenance")
                with os.fdopen(fd, "rb") as fh:
                    opened = os.fstat(fh.fileno())
                    if _stat_fingerprint(opened) != before:
                        incomplete(path, changed=True)
                        continue
                    limit = 1024 * 1024 if budget is None else before[1]
                    raw = fh.read(limit + 1)
                    if budget is not None and (opened.st_size > limit or len(raw) > limit):
                        raise NotSmall("growing sender brief")
                    body = raw.decode("utf-8").rstrip("\n")
            except (OSError, ValueError) as exc:
                failure = _reason(exc)  # Check the fingerprint even when opening, reading or decoding failed.
            try:
                after = _fingerprint(path)
            except OSError as exc:
                incomplete(path, reason=_reason(exc))
                continue
            if body is None or after != before:
                incomplete(path, changed=after != before, reason=failure)
                continue
            if len(body.encode("utf-8")) > 1024 * 1024:
                continue
            if body.strip():
                expanded = Send(send.at, send.session, body, fold(body), file_text=True, by_person=send.by_person)
                if budget is not None:
                    budget.charge_sends([expanded])
                out.append((path, expanded))
    return [send for path, send in out if path not in conflicted]


_Entry = tuple[tuple[int, int, int, int], int, tuple[Send, ...], dict[Path, Fingerprint | None]]
_CACHE: dict[str, _Entry] = {}

# ------------------------------------------------- the cache kept on disk
#
# The index contains private transcript text and expanded briefs. Only full
# callers in saving() publish it. Bounded readers cache one immutable decoded
# file separately from their parsed RAM entries.

_DISK_VERSION = 1
#: Save during a long sweep at this interval, so a sweep that is cut short
#: (the inbox page stops a packet after 15 s) still leaves its work behind
#: and the next one finishes.
_DISK_SAVE_EVERY_SECS = 5.0
_SEND_FIELDS = {f.name: f for f in dataclasses.fields(Send)}
_SEND_TYPES: dict[str, tuple[type, ...]] = {
    "at": (int, float), "session": (str,), "raw": (str,), "folded": (str,), "cwd": (str, type(None)),
    "file_text": (bool,), "command": (str, type(None)), "by_person": (bool,),
}


class _Disk:
    """The loaded file's entries, where it lives, and whether they changed."""

    def __init__(self) -> None:
        self.path: Path | None = None
        self.entries: dict[str, _Entry] = {}
        self.dirty = False
        self.saved_at = 0.0
        #: `provenance.disk_cache`, as each sweep found it when it began.
        self.enabled = True
        self.generation = 0  # forget, destination change, or switch transition
        self.loaded = False
        self.revision = 0  # entries changed while a save was being encoded


_DISK = _Disk()
# Protect cache decisions and publication; transcript I/O needs neither lock.
_DISK_LOCK = threading.RLock()
_SAVE_LOCK = threading.Lock()
_SAVING: contextvars.ContextVar[int | None] = contextvars.ContextVar("self_learn_provenance_saving", default=None)


@contextlib.contextmanager
def saving() -> Iterator[None]:
    """Checkpoint full sweeps every five seconds and at the outermost exit."""
    if _SAVING.get() is not None:
        yield
        return
    with _DISK_LOCK:
        token = _SAVING.set(_DISK.generation)
    try:
        yield
    finally:
        try:
            if disk_cache_enabled():
                _disk_save(final=True)
        finally:
            _SAVING.reset(token)


def _hash_code() -> str:
    """The hash of this module's source and the interpreter that runs it
    (`shlex`, `json` and `datetime` come from the interpreter). Empty when
    the source cannot be read: unknown code never matches a stored hash."""
    try:
        return hashlib.sha256(Path(__file__).read_bytes() + b"\0" + sys.version.encode()).hexdigest()
    except OSError:
        return ""


#: Taken when the module is imported, not when the file is first used: a
#: long-lived process whose source changed on disk since it started would
#: otherwise file what its old code parsed under the new code's hash.
_CODE_HASH = _hash_code()


def _code_hash() -> str:
    return _CODE_HASH


def disk_cache_enabled() -> bool:
    """The `provenance.disk_cache` setting (config.yaml, the environment, the
    override channel). Off: the file is neither read nor written. A setting
    that cannot be read leaves the file in use, as the default does."""
    try:
        from . import settings
        from .ledger import resolve_home

        value, _source = settings.resolve_setting(resolve_home(), settings.by_name("provenance.disk_cache"))
        return bool(value)
    except Exception:  # noqa: BLE001 - a sweep never fails over a setting
        return True


def _disk_path() -> Path:
    return names.cache_root() / "provenance" / "sends.json"


def _index_header() -> str:
    return '{"version": %d, "code": %s, "files": {' % (_DISK_VERSION, json.dumps(_code_hash()))


def saved_index_usable() -> bool:
    """Check the writer's header without decoding the rows. The reader validates those."""
    if not _code_hash():
        return False
    try:
        header = _index_header().encode("ascii")
        fd = fsops.open_regular(_disk_path(), policy="resolved")
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size < len(header) + 2:
                return False
            prefix = os.read(fd, 256)
            if not prefix.startswith(header):
                return False
            if st.st_size <= len(prefix):
                return isinstance(json.loads(prefix).get("files"), dict)
            return prefix[len(header):].startswith(b'"')
        finally:
            os.close(fd)
    except (OSError, ValueError, RuntimeError):
        return False


def _send_from(row: object) -> Send:
    """A cached send, or ValueError when the row is not exactly one."""
    if not isinstance(row, dict) or set(row) != set(_SEND_FIELDS):
        raise ValueError("not a cached send")
    for name, types in _SEND_TYPES.items():
        value = row[name]
        if not isinstance(value, types) or (isinstance(value, bool) and bool not in types):
            raise ValueError(f"cached send field {name}")
    if not math.isfinite(row["at"]):
        raise ValueError("cached send time")
    return Send(**row)


def _fingerprint_from(row: object) -> Fingerprint | None:
    if row is None:
        return None
    if (not isinstance(row, list) or len(row) != 6
            or not all(isinstance(n, int) and not isinstance(n, bool) for n in row)):
        raise ValueError("not a cached fingerprint")
    return row[0], row[1], row[2], row[3], row[4], row[5]


def _decode_index(raw: bytes) -> dict[str, _Entry]:
    """Reject an incompatible index or any malformed row as a unit."""
    code = _code_hash()
    try:
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("version") != _DISK_VERSION
                or not code or data.get("code") != code or not isinstance(data.get("files"), dict)):
            return {}
        out: dict[str, _Entry] = {}
        for key, row in data["files"].items():
            if not isinstance(row, list) or len(row) != 4:
                raise ValueError("not a cached entry")
            stamp, size, sends, deps = row
            if (not _path_text_ok(key) or not isinstance(stamp, list) or len(stamp) != 4
                    or not all(type(n) is int for n in (*stamp, size))
                    or not isinstance(sends, list) or not isinstance(deps, dict) or not all(map(_path_text_ok, deps))):
                raise ValueError("not a cached entry")
            out[key] = ((stamp[0], stamp[1], stamp[2], stamp[3]), size, tuple(_send_from(s) for s in sends),
                        {Path(p): _fingerprint_from(fp) for p, fp in deps.items()})
        return out
    except _ROW_ERRORS:
        return {}


def _disk_read(path: Path) -> dict[str, _Entry]:
    try:
        return _decode_index(path.read_bytes())
    except (FileNotFoundError, NotADirectoryError):
        return {}


@functools.lru_cache(maxsize=1)
def _readonly_entries(path: Path, stamp: Fingerprint, generation: int) -> dict[str, _Entry]:
    """One immutable snapshot. I/O faults escape the memo and are retried next sweep."""
    if not stat.S_ISREG(stamp[4]) or stamp[1] > SAVED_INDEX_BYTES:
        return {}
    with os.fdopen(fsops.open_regular(path, policy="resolved"), "rb") as fh:
        if _stat_fingerprint(os.fstat(fh.fileno())) != stamp:
            raise OSError("saved index replaced before open")
        raw = fh.read(stamp[1] + 1)
        if len(raw) != stamp[1] or _stat_fingerprint(os.fstat(fh.fileno())) != stamp:
            raise OSError("saved index changed during read")
    return _decode_index(raw)


def _disk_entries(path: Path, generation: int) -> dict[str, _Entry] | None:
    """Load the destination bound at sweep start, once on the first RAM miss.
    A later sweep may select another destination while this one is reading.
    Only the still-current generation may install or use the result."""
    with _DISK_LOCK:
        if generation != _DISK.generation:
            return None
        if _DISK.loaded:
            return _DISK.entries
    entries = _disk_read(path)
    with _DISK_LOCK:
        if generation != _DISK.generation:
            return None
        if not _DISK.loaded:
            _DISK.entries, _DISK.loaded = entries, True
            _DISK.saved_at = time.monotonic()
        return _DISK.entries


def _disk_save(*, final: bool) -> None:
    """Serialize this process's writers. Concurrent full-mode processes may
    replace each other's snapshots. Stamps validate every row on reuse, so
    a lost update costs another parse."""
    generation = _SAVING.get()
    if generation is None:
        return
    with _DISK_LOCK:
        if generation != _DISK.generation or not _DISK.dirty or not _DISK.enabled:
            return
        if not final and time.monotonic() - _DISK.saved_at < _DISK_SAVE_EVERY_SECS:
            return
    if not _SAVE_LOCK.acquire(blocking=final):
        return
    try:
        with _DISK_LOCK:
            path = _DISK.path
            if generation != _DISK.generation or not _DISK.dirty or path is None:
                return
            if not final and time.monotonic() - _DISK.saved_at < _DISK_SAVE_EVERY_SECS:
                return
            entries = _DISK.entries.copy()
            revision = _DISK.revision
        _write_snapshot(path, entries, generation, revision, final)
    finally:
        _SAVE_LOCK.release()


def _write_snapshot(path: Path, entries: dict[str, _Entry], generation: int,
                    revision: int, final: bool) -> None:
    tmp = None
    fd: int | None = None
    try:
        fsops.ensure_private_parent(path.parent)
        fd, tmp = fsops.private_temp(path.parent, prefix=_TMP_PREFIX, suffix=_TMP_SUFFIX)
        removed = {k: e for k, e in entries.items() if not os.path.exists(k)} if final else {}
        for key in removed:
            del entries[key]
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fd = None
            fh.write(_index_header())
            separator = ""
            for key, (mtime, size, sends, deps) in entries.items():
                if not _path_text_ok(key) or any(not _path_text_ok(str(p)) for p in deps):
                    continue
                row = [mtime, size, [{k: getattr(s, k) for k in _SEND_FIELDS} for s in sends],
                       {str(p): fp for p, fp in deps.items()}]
                fh.write(separator + json.dumps(key) + ": ")
                fh.write(json.dumps(row))
                separator = ", "
            fh.write("}}")
        with _DISK_LOCK:
            if generation != _DISK.generation:
                return
            fsops.replace_staged(tmp, path)
            tmp = None
            for key, entry in removed.items():
                if _DISK.entries.get(key) is entry:
                    del _DISK.entries[key]
            _DISK.dirty = revision != _DISK.revision
        _drop_stale_temporaries(path.parent)
    except _ROW_ERRORS + (RuntimeError,):
        pass
    finally:
        with _DISK_LOCK:
            if generation == _DISK.generation:
                _DISK.saved_at = time.monotonic()
        if tmp is not None:
            try:
                if fd is not None:
                    os.close(fd)
                os.unlink(tmp)
            except OSError:
                pass


_TMP_PREFIX, _TMP_SUFFIX = ".sends-", ".tmp"
#: A temporary file this old belongs to a save that was killed (the inbox
#: page stops a packet with SIGKILL, which runs no cleanup), never to one
#: still being written.
_TMP_STALE_SECS = 600.0


def _drop_stale_temporaries(folder: Path) -> None:
    """Unlink the temporary files of saves that never finished. Never raises."""
    try:
        now = time.time()
        for name in os.listdir(folder):
            if name.startswith(_TMP_PREFIX) and name.endswith(_TMP_SUFFIX):
                stale = folder / name
                if now - stale.stat().st_mtime > _TMP_STALE_SECS:
                    stale.unlink()
    except _ROW_ERRORS:
        pass


def forget() -> None:
    """Drop every remembered send, in memory (the Hermes store's too) and
    in the file, so the next sweep reads each store anew. Never raises."""
    try:
        path = _disk_path()
    except (OSError, ValueError, RuntimeError):
        path = None
    with _DISK_LOCK:
        _CACHE.clear()
        _HERMES_CACHE.clear()
        _DISK.path, _DISK.entries, _DISK.dirty = path, {}, False
        _DISK.generation += 1
        _DISK.loaded = True
        _readonly_entries.cache_clear()
        if path is not None:
            try:
                path.unlink()
            except (OSError, ValueError):
                pass


def _entry_current(entry: _Entry | None, st: os.stat_result) -> bool:
    try:
        return (entry is not None and entry[0] == (st.st_mtime_ns, st.st_ctime_ns, st.st_dev, st.st_ino) and entry[1] == st.st_size
                and all(_fingerprint(p) == fp for p, fp in entry[3].items()))
    except OSError:
        return False


def _reason(exc: BaseException) -> str:
    """A plain reason for a source the sweep could not read: never the
    source's text, only what kind of failure it was."""
    if isinstance(exc, UnicodeError):
        return "its text is not UTF-8"
    if isinstance(exc, sqlite3.Error):
        return f"the database could not be queried: {str(exc)[:120]}"
    if isinstance(exc, OSError):
        return (exc.strerror or str(exc) or type(exc).__name__)[:120].lower()
    return f"{type(exc).__name__}"


def _same_transcript(a: os.stat_result, b: os.stat_result) -> bool:
    # A same-size rewrite that restores mtime within one filesystem clock
    # tick can leave every field equal on either platform.
    return (os.path.samestat(a, b) and a.st_size == b.st_size
            and a.st_mtime_ns == b.st_mtime_ns and a.st_ctime_ns == b.st_ctime_ns)


def _file_sends(
    path: Path, budget: PacketBudget | None = None, roots: Sequence[Path] = (),
) -> tuple[tuple[Send, ...], dict[Path, Fingerprint | None], list[tuple[Path, str]], os.stat_result | None]:
    codex = path.name.startswith("rollout-")
    agy = path.name == "transcript_full.jsonl"
    pi = ".pi" in path.parts
    session = ("codex:" if codex else "pi:" if pi else "") + path.stem
    if agy:
        session = "agy:" + path.parents[2].name
    cwd = None
    sends: list[Send] = []
    with contextlib.ExitStack() as stack:
        if budget is None:
            fh = stack.enter_context(path.open("rb"))
            opened = os.fstat(fh.fileno())
        else:
            fh, opened = stack.enter_context(packet_file(path, roots, budget, quote=False))
        for line in (fh if budget is None else packet_rows(fh, opened.st_size, budget)):
            # Header/context rows carry cwd, even without a herdr mention.
            if (_HERDR not in line
                    and (_HC_CALL_GATE.search(line) is None
                         or (_HC_CALL_BYTES.search(line) is None and _HC_CALL_ESCAPED.search(line) is None))
                    and not ((codex or pi) and b'"cwd"' in line)):
                continue
            try:
                raw = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(raw, dict):
                continue
            try:
                if codex:
                    if raw.get("type") in ("session_meta", "turn_context"):
                        cwd = None
                        cwd = _cwd(_object(raw.get("payload")).get("cwd"))
                    row_sends = _codex_sends(raw, session, cwd)
                elif agy:
                    row_sends = _agy_sends(raw, session)
                elif pi:
                    if raw.get("type") == "session":
                        cwd = None
                        cwd = _cwd(raw.get("cwd"))
                    row_sends = _pi_sends(raw, session, cwd)
                else:
                    row_sends = _claude_sends(raw, session)
                checked = _checked_sends(row_sends)
                if budget is not None:
                    budget.charge_sends(checked)
                sends.extend(checked)
            except _ROW_ERRORS:
                continue
        stable = budget is not None or _same_transcript(opened, os.fstat(fh.fileno()))
    deps: dict[Path, Fingerprint | None] = {}
    unread: list[tuple[Path, str]] = []
    sends += _expand_files(sends, deps, unread, budget)
    return tuple(sends), deps, unread, opened if stable else None


@dataclass
class _SweepCache:
    generation: int
    path: Path | None
    disk: dict[str, _Entry] | None = None
    files: int = 0
    parsed: int = 0
    #: Each source this sweep could not read, by name, with the reason.
    unread: dict[str, str] = dataclasses.field(default_factory=dict)

    def miss(self, source: Path | str, reason: str) -> None:
        self.unread.setdefault(str(source), reason)

    def sends(self, key: str, st: os.stat_result, budget: PacketBudget | None, roots: Sequence[Path]) -> tuple[Send, ...]:
        with _DISK_LOCK:
            current = self.generation == _DISK.generation
            hit = _CACHE.get(key) if current else None
        self.files += 1
        use_ram = (budget is not None or self.path is None) and _entry_current(hit, st)
        if not use_ram and current and self.path is not None and self.disk is None:
            try:
                if budget is None:
                    self.disk = _disk_entries(self.path, self.generation)
                else:
                    stamp = _stat_fingerprint(_path_stat(self.path, follow_symlinks=False))
                    self.disk = _readonly_entries(self.path, stamp, self.generation)
            except OSError:
                self.disk = None if budget is None else {}
                if budget is None:
                    # An unreadable base is not permission to publish an empty index.
                    _SAVING.set(None)
                    self.path = None
        with _DISK_LOCK:
            kept = self.disk.get(key) if self.disk is not None else None
        entry = hit if use_ram else kept
        if entry is not None and (use_ram or _entry_current(entry, st)):
            with _DISK_LOCK:
                if self.generation == _DISK.generation:
                    return entry[2]

        # Withdraw a stale local parse even if its replacement refuses mid-read.
        with _DISK_LOCK:
            if hit is not None and _CACHE.get(key) is hit:
                del _CACHE[key]
        path = Path(key)
        found, deps, unread, opened = (_file_sends(path) if budget is None else _file_sends(path, budget, roots))
        self.parsed += 1
        try:
            stable = opened is not None and _same_transcript(opened, _path_stat(path))
        except OSError:
            stable = False
        # A transcript still being written is read as it stood: a send
        # explains a delivery only if it was on disk before the delivery,
        # and every delivery being mined was on disk before this sweep
        # began. It is not cached, so the next sweep reads it again.
        for brief, reason in unread:
            self.miss(brief, reason)
        if budget is not None and (not stable or opened is None or not _same_transcript(st, opened)):
            raise NotSmall("sender transcript changed")
        with _DISK_LOCK:
            if self.generation != _DISK.generation:
                return found
            if stable and opened is not None and not unread:
                entry = ((opened.st_mtime_ns, opened.st_ctime_ns, opened.st_dev, opened.st_ino),
                         opened.st_size, found, deps)
                _CACHE[key] = entry
                if budget is None and self.disk is not None:
                    self.disk[key] = entry
                    _DISK.dirty = True
                    _DISK.revision += 1
            elif budget is None and kept is not None and self.disk is not None and self.disk.get(key) is kept:
                del self.disk[key]
                _DISK.dirty = True
                _DISK.revision += 1
        if budget is None:
            _disk_save(final=False)
        return found


def _session_stats(root: Path, budget: PacketBudget | None = None) -> Iterator[tuple[str, os.stat_result]]:
    """Freeze names in glob order. Yield accessible rows, then report any incomplete listing."""
    failure: OSError | None = None
    paths: list[Path] = []
    if root.name == "brain":
        for child in root.iterdir():
            if budget is not None:
                budget.check()
            path = child / ".system_generated" / "logs" / "transcript_full.jsonl"
            try:
                path.lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as exc:
                failure = exc
            else:
                paths.append(path)
    else:
        directories = [root]
        while directories:
            try:
                with os.scandir(directories.pop()) as entries:
                    for entry in entries:
                        if budget is not None:
                            budget.check()
                        if os.path.normcase(entry.name).endswith(".jsonl"):
                            paths.append(Path(entry.path))
                        if entry.is_dir(follow_symlinks=False):
                            directories.append(Path(entry.path))
            except OSError as exc:
                failure = exc
    if failure is not None:
        if budget is not None:
            raise failure
        # Full readers historically used pathlib. Its treatment of a failed
        # subtree varies by interpreter. Preserve that answer on this rare path,
        # while still marking the enumeration incomplete for the shared cache.
        pattern = "*/.system_generated/logs/transcript_full.jsonl" if root.name == "brain" else "**/*.jsonl"
        paths = list(root.glob(pattern))
    for path in sorted(paths):
        try:
            yield str(path), _path_stat(path)
        except OSError as exc:
            failure = exc
    if failure is not None:
        raise failure


def _begin_sweep(budget: PacketBudget | None = None) -> _SweepCache:
    while True:
        with _DISK_LOCK:
            generation = _DISK.generation
        on = disk_cache_enabled()
        try:
            path = _disk_path()
        except (OSError, ValueError, RuntimeError):
            path = None
        with _DISK_LOCK:
            # A concurrent start or forget won while we read the settings.
            # Sample again before changing the state it just installed.
            if generation != _DISK.generation:
                continue
            if path != _DISK.path or on != _DISK.enabled:
                _CACHE.clear()
                _HERMES_CACHE.clear()
                _readonly_entries.cache_clear()
                _DISK.generation += 1
                _DISK.path, _DISK.entries, _DISK.loaded, _DISK.dirty = path, {}, False, False
                _DISK.enabled = on
            if budget is None and _SAVING.get() is not None:
                _SAVING.set(_DISK.generation)
            disk = _DISK.entries if on and budget is None and _DISK.loaded else None
            return _SweepCache(_DISK.generation, path if on else None, disk)


def sweep(dirs: Iterable[Path], *, budget: PacketBudget | None = None) -> SentIndex:
    """Reuse settled files. Bounded sweeps consult the saved index read-only."""
    return _sweep(dirs, budget, _begin_sweep(budget))


def warm(transcript_roots: Sequence[Path]) -> dict[str, int | float]:
    """One full parse of the stores represented in sends.json, including a cold empty index."""
    started = time.monotonic()
    with saving():
        cache = _begin_sweep()
        if cache.path is None:
            raise ValueError("the provenance disk cache is disabled or unavailable")
        # Load before marking anything dirty. An I/O error leaves the old file intact.
        cache.disk = _disk_entries(cache.path, cache.generation)
        if not saved_index_usable():
            with _DISK_LOCK:
                _DISK.dirty = True
        # Hermes results live only in RAM. Opening its WAL database could write
        # sidecars and would add no rows to the file we are rebuilding.
        _sweep((d for d in sender_dirs(transcript_roots) if d.name != ".hermes"), None, cache)
    if _DISK.dirty or not saved_index_usable():
        raise OSError("could not save the sender index")
    return {"files": cache.files, "parsed": cache.parsed, "elapsed_seconds": time.monotonic() - started}


def _sweep(dirs: Iterable[Path], budget: PacketBudget | None, cache: _SweepCache) -> SentIndex:
    stores = list(dict.fromkeys(dirs))
    roots = [d.resolve() for d in stores] if budget else []
    sends: list[Send] = []
    for d in stores:
        with _DISK_LOCK:
            previous = _CACHE.copy()
        try:
            try:
                directory = stat.S_ISDIR(d.stat().st_mode)
            except (FileNotFoundError, NotADirectoryError):
                directory = False
            if d.name == ".hermes":
                if directory:
                    db_sends = _hermes_sends(d / "state.db", cache.generation, budget)
                    unread: list[tuple[Path, str]] = []
                    sends += db_sends + _expand_files(db_sends, {}, unread, budget=budget)
                    for brief, reason in unread:
                        cache.miss(brief, reason)
                continue
            if directory:
                candidates = _session_stats(d) if budget is None else _session_stats(d, budget)
                for key, st in candidates:
                    previous.pop(key, None)
                    if budget is not None:
                        budget.check()
                        if not stat.S_ISREG(st.st_mode):
                            raise NotSmall("special sender file")
                        real = Path(key).resolve()
                        if not any(real.is_relative_to(root) for root in roots):
                            raise NotSmall("external sender file")
                    try:
                        sends += cache.sends(key, st, budget, roots)
                    except _ROW_ERRORS as exc:
                        if budget is not None:
                            raise NotSmall("cannot verify sender file") from exc
                        cache.miss(key, _reason(exc))
                        continue
        except _ROW_ERRORS as exc:
            if budget is not None:
                raise NotSmall("incomplete sender store listing") from exc
            if d.name == ".hermes":
                cache.miss(d / "state.db", str(exc) if "Hermes database" in str(exc) else _reason(exc))
            else:
                where = getattr(exc, "filename", None)
                cache.miss(where if isinstance(where, (str, Path)) and where else d,
                           "the folder could not be listed: " + _reason(exc))
            continue

        # Scope the previous rows to this root's listing, outside the lock.
        missing = {}
        prefix = os.path.join(os.path.normcase(str(d)), "") if d.is_absolute() else None
        for key, entry in previous.items():
            if prefix is not None and not os.path.normcase(key).startswith(prefix):
                continue
            path = Path(key)
            if not path.is_relative_to(d):
                continue
            if d.name == "brain":
                rel = path.relative_to(d)
                if len(rel.parts) != 4 or not rel.match("*/.system_generated/logs/transcript_full.jsonl"):
                    continue
            missing[key] = entry
        with _DISK_LOCK:
            if cache.generation == _DISK.generation:
                for key, entry in missing.items():
                    if _CACHE.get(key) is entry:
                        del _CACHE[key]
    if budget is None:
        _disk_save(final=False)
    else:
        budget.check()
    return SentIndex(sends, unread=cache.unread)
