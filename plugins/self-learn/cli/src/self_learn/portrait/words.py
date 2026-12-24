"""What the person typed, oldest first, with what they were answering.

Who wrote a turn is :func:`refs.role_of`'s answer (rule 10: an agent's brief
typed into a terminal is the agent's). A multiple-choice answer is two
things kept apart: the words typed into it, which are the person's, and the
option clicked, whose wording an agent chose. This module only reads."""

from __future__ import annotations

import collections
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import ask, miner, provenance, refs, statements

#: What is shown of one long turn, and of the agent's message before it.
TURN_CHARS = 4000
BEFORE_CHARS = 900

_PASTED = re.compile(r"<pasted_content\b[^>]*>\n?(.*?)\n?</pasted_content\b[^>]*>", re.S)
#: What :func:`_own_words` leaves in place of a paste. A bracket inside the
#: paste becomes a round one, so the first "]" always ends the marker.
_PASTE_MARK = re.compile(r"\[pasted: [^\]]*\]?")
_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_NOT_WORDS = ("[Request interrupted", "<command-", "<local-command", "<bash-")


@dataclass(frozen=True)
class Turn:
    uuid: str
    session: str
    line: int
    at: str
    project: str
    text: str            #: the person's own words; may be empty for a click
    picked: str | None   #: the option(s) they clicked, with the question
    before: str          #: the end of what the agent had just said

    @property
    def ref(self) -> str:
        return f"transcript:{self.session}#L{self.line}"


def _clip(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    head, tail = cap * 3 // 4, cap // 4
    return f"{text[:head]}\n[... {len(text) - head - tail} characters left out ...]\n{text[-tail:]}"


def _own_words(text: str) -> str:
    """*text* without what was pasted into it or added by a program."""
    def pasted(m: re.Match[str]) -> str:
        inside = " ".join(m.group(1).split()).replace("[", "(").replace("]", ")")
        return f"[pasted: {inside[:160]}{'...' if len(inside) > 160 else ''}]"

    text = _PASTED.sub(pasted, _REMINDER.sub("", text)).strip()
    return "" if text.startswith(_NOT_WORDS) else text


def _answers(entry: dict, sent: provenance.SentIndex, session: str) -> tuple[str, str | None]:
    """``(typed words, what was clicked)`` of a multiple-choice answer."""
    result = entry.get("toolUseResult")
    if not isinstance(result, dict) or "afkTimeoutMs" in result or refs.is_sdk(entry):
        return "", None
    answers, questions = result.get("answers"), result.get("questions")
    if not isinstance(answers, dict) or not isinstance(questions, list):
        return "", None
    notes = result.get("annotations")
    typed: list[str] = []
    picked: list[str] = []
    for question in questions:
        if not isinstance(question, dict) or not isinstance(question.get("question"), str):
            continue
        asked = question["question"]
        answer = answers.get(asked)
        options = [o["label"] for o in question.get("options") or []
                   if isinstance(o, dict) and isinstance(o.get("label"), str)]
        if isinstance(answer, str) and answer:
            free = statements._free_answer(answer, question)  # noqa: SLF001
            if free:
                typed.append(free)
            if free != answer:
                chosen = answer.removesuffix(free).rstrip(", ") if free else answer
                others = [o for o in options if o not in chosen]
                picked.append(f"{chosen} (asked: {asked[:300]}"
                              + (f"; not chosen: {' / '.join(others)[:300]}" if others else "") + ")")
        note = notes.get(asked) if isinstance(notes, dict) else None
        if isinstance(note, dict) and isinstance(note.get("notes"), str):
            typed.append(note["notes"])
    if isinstance(result.get("response"), str):
        typed.append(result["response"])
    row = {**entry, "sessionId": entry.get("sessionId") or session}
    words = [t for t in typed if t not in ("(notes only)", "(Image attached)", "__other__")
             and not provenance.agent_written(row, t, sent)]
    return "\n".join(words), " | ".join(picked) or None


def _session_turns(path: Path, sent: provenance.SentIndex, after: str, until: str,
                   scheduled: frozenset[str]) -> Iterator[Turn]:
    spoken: collections.deque[bytes] = collections.deque(maxlen=4)
    first = True
    with path.open("rb") as stream:
        for number, raw in enumerate(stream, 1):
            if b'"type":"assistant"' in raw:
                if b'"type":"text"' in raw:
                    spoken.append(raw)
                continue
            if b'"type":"user"' not in raw and b"queued_command" not in raw:
                continue
            entry = refs._entry(raw.decode("utf-8", errors="replace"))  # noqa: SLF001
            if entry is None:
                continue
            if first and entry.get("type") == "user" and not refs.is_compact_provenance_note(entry):
                opening = refs._raw_text(entry)  # noqa: SLF001
                if opening.strip():
                    first = False
                    if (miner._is_self_prompt(opening)  # noqa: SLF001
                            or miner._is_skipped_scheduled_job(opening, scheduled)):  # noqa: SLF001
                        return  # self-learn's own agent, or a scheduled job
            at = entry.get("timestamp")
            if not isinstance(at, str) or not after < at <= until:
                continue
            role = refs.role_of(entry, sent=sent)
            picked = None
            if role == "user":
                text = _own_words(refs._raw_text(entry))  # noqa: SLF001
            elif role == "tool_result" and b'"answers"' in raw:
                text, picked = _answers(entry, sent, path.stem)
            else:
                continue
            uuid = entry.get("uuid")
            if not isinstance(uuid, str) or not (text or picked):
                continue
            before = ""
            for said in reversed(spoken):
                row = refs._entry(said.decode("utf-8", errors="replace"))  # noqa: SLF001
                if row is not None and refs.role_of(row) == "assistant":
                    before = "\n".join(str(b.get("text", "")) for b in refs._blocks(row)  # noqa: SLF001
                                       if b.get("type") == "text").strip()
                    if before:
                        break
            cwd = entry.get("cwd")
            project = Path(cwd).name if isinstance(cwd, str) and cwd else path.parent.name
            yield Turn(uuid, path.stem, number, at, project, _clip(ask.redact(text), TURN_CHARS),
                       ask.redact(picked) if picked else None,
                       ask.redact(before[-BEFORE_CHARS:]))


def turns(home: Path, *, after: str, until: str, retry: dict[str, str] | None = None,
          reopened: dict[str, str] | None = None) -> list[Turn]:
    """Every turn typed after *after* and up to *until* (ISO UTC), oldest
    first. A resumed or forked session repeats earlier rows with their old
    id and time, so each id is taken once. *retry* carries the earlier
    bookmarks of unreadable paths and is updated with this scan's outcomes.
    Bookmarks for reopened files move to *reopened* until their backlog is handled."""
    root = miner.transcripts_root(home)
    if not root.is_dir():
        return []
    skipped, scheduled = miner.skip_sessions(home), miner.mined_scheduled_jobs(home)
    pending = retry if retry is not None else {}
    unlisted = set(pending)
    oldest = provenance._epoch(after) or 0.0  # noqa: SLF001
    sent = refs.sent_index([root])
    found: dict[str, Turn] = {}
    for path in sorted(miner._session_paths(root)):  # noqa: SLF001
        key = path.relative_to(root).as_posix()
        unlisted.discard(key)
        if path.stem in skipped:
            pending.pop(key, None)
            continue
        try:
            if key not in pending and path.stat().st_mtime < oldest:
                continue
            scanned = list(_session_turns(path, sent, pending.get(key, after), until, scheduled))
        except FileNotFoundError:
            pending.pop(key, None)
            continue
        except OSError:
            pending.setdefault(key, after)
            continue
        bookmark = pending.pop(key, None)
        if bookmark is not None and reopened is not None:
            reopened[key] = bookmark
        for turn in scanned:
            found.setdefault(turn.uuid, turn)
    for key in unlisted:
        pending.pop(key)
    return sorted(found.values(), key=lambda t: (t.at, t.uuid))


def chunks(found: Iterable[Turn], size: int) -> list[list[Turn]]:
    """Runs of turns of about *size* characters, in time order. Turns with
    the same time never split, because the time is the bookmark."""
    out: list[list[Turn]] = []
    room = 0
    for turn in found:
        cost = len(turn.text) + len(turn.picked or "") + len(turn.before) + 80
        if not out or (room < cost and out[-1][-1].at != turn.at):
            out.append([])
            room = size
        out[-1].append(turn)
        room -= cost
    return out


def render(chunk: list[Turn]) -> str:
    """The chunk as a session reads it: by conversation, ``T<n>`` naming a
    turn by its place in *chunk*."""
    by_session: dict[str, list[tuple[int, Turn]]] = {}
    for n, turn in enumerate(chunk, 1):
        by_session.setdefault(turn.session, []).append((n, turn))
    parts = []
    for rows in by_session.values():
        parts.append(f"=== a conversation in {rows[0][1].project} ===")
        for n, turn in rows:
            said = " ".join(turn.before.split())
            parts.append(f"T{n} {turn.at[:16].replace('T', ' ')} UTC")
            parts.append(f"  the agent had said: {json.dumps(said, ensure_ascii=False)}" if said
                         else "  (this opened the conversation)")
            if turn.picked:
                parts.append(f"  they clicked: {turn.picked}")
            if turn.text:
                parts.append("  they typed:\n" + "\n".join("    " + x for x in turn.text.splitlines()))
    return "\n".join(parts)


def holds(turn: Turn, quote: Any) -> bool:
    """Whether *quote* is the person's own typing in *turn* (spaces aside)."""
    if not isinstance(quote, str) or not quote.strip():
        return False
    typed = _PASTE_MARK.sub("\0", " ".join(turn.text.split()))
    return " ".join(quote.split()) in typed
