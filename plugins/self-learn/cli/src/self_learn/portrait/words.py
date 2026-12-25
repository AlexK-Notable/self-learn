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
from . import moments

#: What is shown of one long turn, and of the agent's message before it. All
#: 670 of those in the five weeks to 2026-12-25 fit whole (the longest had
#: 6,481 characters); at 900, one in four did. It makes a second reading call
#: on 4 days of 33, where there was always one.
TURN_CHARS = 4000
BEFORE_CHARS = 8000
#: How much of a conversation :func:`leading_up` goes back over.
LEAD_CHARS = 24_000

_PASTED = re.compile(r"<pasted_content\b[^>]*>\n?(.*?)\n?</pasted_content\b[^>]*>", re.S)
#: What :func:`_own_words` leaves in place of a paste. A bracket inside the
#: paste becomes a round one, so the first "]" always ends the marker.
_PASTE_MARK = re.compile(r"\[pasted: [^\]]*\]?")
_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_FORM = b'"name":"AskUserQuestion"'
#: What a row that is part of the talk may hold; the bulk of a transcript is tool output.
_TALK = (b'"type":"text"', _FORM, b'"answers"', b"queued_command")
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
    before: str          #: what the agent had just said
    asked: str = ""      #: the question form they were answering, with every option

    @property
    def ref(self) -> str:
        return f"transcript:{self.session}#L{self.line}"


def _clip(text: str, cap: int, *, tail: int | None = None) -> str:
    if len(text) <= cap:
        return text
    tail = cap // 4 if tail is None else tail
    head = cap - tail
    return f"{text[:head]}\n[... {len(text) - head - tail} characters left out ...]\n{text[-tail:]}"


def _own_words(text: str) -> str:
    """*text* without what was pasted into it or added by a program."""
    def pasted(m: re.Match[str]) -> str:
        inside = " ".join(m.group(1).split()).replace("[", "(").replace("]", ")")
        return f"[pasted: {inside[:160]}{'...' if len(inside) > 160 else ''}]"

    text = _PASTED.sub(pasted, _REMINDER.sub("", text)).strip()
    return "" if text.startswith(_NOT_WORDS) else text


def _said(row: dict | None) -> str:
    """The agent's own words in one of its rows. A message ends with what it
    asks, so a very long one keeps more of its end."""
    if row is None or refs.role_of(row) != "assistant":
        return ""
    text = "\n".join(str(b.get("text", "")) for b in refs._blocks(row) if b.get("type") == "text")  # noqa: SLF001
    return _clip(ask.redact(text.strip()), BEFORE_CHARS, tail=BEFORE_CHARS * 3 // 4)


def _form(questions: Any) -> str:
    """A question form as the person saw it: never cut, because an option
    left out is a choice nobody knows they had."""
    lines: list[str] = []
    for q in questions if isinstance(questions, list) else ():
        if not isinstance(q, dict) or not isinstance(q.get("question"), str):
            continue
        lines.append(q["question"] + (" (more than one can be picked)" if q.get("multiSelect") is True else ""))
        lines += ["- " + ": ".join(o[k] for k in ("label", "description", "preview") if isinstance(o.get(k), str) and o[k])
                  for o in q.get("options") or [] if isinstance(o, dict)]
    return ask.redact("\n".join(lines))


def _put(row: dict | None) -> str:
    """The question form an agent's row puts to the person, if it does."""
    if row is None or refs.role_of(row) != "assistant":
        return ""
    return "\n".join(form for b in refs._blocks(row)  # noqa: SLF001
                     if b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion"
                     and (form := _form((b.get("input") or {}).get("questions"))))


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
    form: bytes | None = None  # a question form not answered yet
    first = True
    with path.open("rb") as stream:
        for number, raw in enumerate(stream, 1):
            if b'"type":"assistant"' in raw:
                if b'"type":"text"' in raw:
                    spoken.append(raw)
                    form = None
                if _FORM in raw:
                    form = raw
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
            picked, asked = None, ""
            if role == "user":
                text = _own_words(refs._raw_text(entry))  # noqa: SLF001
                if form is not None:  # they typed instead of picking
                    asked = _put(refs._entry(form.decode("utf-8", errors="replace")))  # noqa: SLF001
            elif role == "tool_result" and b'"answers"' in raw:
                text, picked = _answers(entry, sent, path.stem)
                if text or picked:
                    asked, form = _form(entry["toolUseResult"]["questions"]), None
            else:
                continue
            uuid = entry.get("uuid")
            if not isinstance(uuid, str) or not (text or picked):
                continue
            before = ""
            for said in reversed(spoken):
                before = _said(refs._entry(said.decode("utf-8", errors="replace")))  # noqa: SLF001
                if before:
                    break
            cwd = entry.get("cwd")
            project = Path(cwd).name if isinstance(cwd, str) and cwd else path.parent.name
            yield Turn(uuid, path.stem, number, at, project, _clip(ask.redact(text), TURN_CHARS),
                       ask.redact(picked) if picked else None, before, asked)


def leading_up(home: Path, moment: dict, sent: provenance.SentIndex) -> str | None:
    """The conversation as it stood when the agent had last spoken before the
    reply *moment* came from: nothing of the reply, nor of anything later. ""
    when the agent had said nothing; None when the transcript is gone. One that
    is there and cannot be read raises.

    Each row names the one it follows, so this goes back from the reply. A
    stretch the person took back by rewinding lies earlier in the file and may
    hold the same answer; it is not on that way. What they typed after the
    agent's last words is part of the reply and is left out with it."""
    session, reply = moments.session_of(moment), moment.get("uuid")
    root = miner.transcripts_root(home)
    for path in miner._session_paths(root) if session and reply and root.is_dir() else ():  # noqa: SLF001
        if path.stem != session:
            continue
        follows: list[int | None] = []
        places: dict[Any, int] = {}
        held: list[bytes | None] = []
        try:
            with path.open("rb") as stream:
                for raw in stream:
                    row = refs._entry(raw.decode("utf-8", errors="replace"))  # noqa: SLF001
                    if row is None or not isinstance(row.get("uuid"), str):
                        continue
                    last = len(held) - 1 if held else None
                    parent = row.get("parentUuid") or row.get("logicalParentUuid")
                    before = places.get(parent) if "parentUuid" in row else last
                    if row["uuid"] == reply:
                        return _lead(held, follows, before, sent, session)
                    places[row["uuid"]] = len(held)
                    follows.append(before)
                    held.append(raw if any(mark in raw for mark in _TALK)
                                or (b'"type":"user"' in raw and b'"tool_use_id"' not in raw) else None)
        except FileNotFoundError:
            continue
    return None


def _lead(held: list[bytes | None], follows: list[int | None], at: int | None,
          sent: provenance.SentIndex, session: str) -> str:
    parts: list[str] = []
    room = LEAD_CHARS
    while at is not None and room > 0:
        raw, at = held[at], follows[at]
        row = refs._entry(raw.decode("utf-8", errors="replace")) if raw else None  # noqa: SLF001
        role = refs.role_of(row, sent=sent) if row else ""
        said: list[tuple[str, str]] = []
        if role == "assistant":
            said = [("The agent", _said(row)), ("The agent asked, with these options", _put(row))]
        elif row and parts and role in ("user", "agent"):
            text = _clip(ask.redact(_own_words(refs._raw_text(row))), TURN_CHARS)  # noqa: SLF001
            said = [("The person" if role == "user" else "Another agent", text)]
        elif row and parts and role == "tool_result":
            typed, picked = _answers(row, sent, session)
            said = [("The person clicked", ask.redact(picked or "")), ("The person", ask.redact(typed))]
        for who, text in reversed(said):
            if text:
                parts.append(f"{who}: {json.dumps(text, ensure_ascii=False)}")
                room -= len(parts[-1])
    return "\n\n".join(reversed(parts))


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
        cost = len(turn.text) + len(turn.picked or "") + len(turn.before) + len(turn.asked) + 80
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
            said = turn.before
            parts.append(f"T{n} {turn.at[:16].replace('T', ' ')} UTC")
            parts.append(f"  the agent had said: {json.dumps(said, ensure_ascii=False)}" if said
                         else "  (this opened the conversation)")
            if turn.asked:
                parts.append("  the agent had asked, with these options:\n"
                             + "\n".join("    " + x for x in turn.asked.splitlines()))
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
