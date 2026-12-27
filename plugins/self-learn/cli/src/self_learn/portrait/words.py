"""What the person typed, oldest first, with what they were answering.

Who wrote a turn is :func:`refs.role_of`'s answer (rule 10: an agent's brief
typed into a terminal is the agent's). A multiple-choice answer is two
things kept apart: the words typed into it, which are the person's, and the
option clicked, whose wording an agent chose. This module only reads."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from .. import ask, miner, provenance, refs, statements
from . import moments

#: What is shown of one long turn, and of the agent messages it answers.
TURN_CHARS = 4000
BEFORE_CHARS = 8000
#: The most a question form may take. The longest there was took 2,619.
FORM_CHARS = 12_000
#: How much of a conversation :func:`leading_up` goes back over.
LEAD_CHARS = 24_000

_PASTED = re.compile(r"<pasted_content\b[^>]*>\n?(.*?)\n?</pasted_content\b[^>]*>", re.S)
_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
#: What stands in a turn without having been typed there.
_NOT_TYPED = re.compile(f"{_REMINDER.pattern}|<pasted_content\\b[^>]*>.*?</pasted_content\\b[^>]*>", re.S)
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
    typed: tuple[str, ...] = ()  #: each unbroken stretch of their typing, whole; only these can be quoted
    omitted: bool = False

    @property
    def ref(self) -> str:
        return f"transcript:{self.session}#L{self.line}"


def _clip(text: str, cap: int, *, tail: int | None = None, include_mark: bool = False) -> str:
    if len(text) <= cap:
        return text
    tail = cap // 4 if tail is None else tail
    if not include_mark:
        return f"{text[:cap - tail]}\n[... {len(text) - cap} characters left out ...]\n{text[-tail:]}"
    # The mark takes space too.
    omitted = len(text) - cap
    while True:
        mark = f"\n[... {omitted} characters left out ...]\n"
        if len(text) - cap + len(mark) == omitted:
            break
        omitted = len(text) - cap + len(mark)
    return text[:cap - tail - len(mark)] + mark + text[-tail:]


def _own_words(text: str) -> str:
    """*text* without what was pasted into it or added by a program."""
    def pasted(m: re.Match[str]) -> str:
        inside = " ".join(m.group(1).split()).replace("[", "(").replace("]", ")")
        return f"[pasted: {inside[:160]}{'...' if len(inside) > 160 else ''}]"

    text = _PASTED.sub(pasted, _REMINDER.sub("", text)).strip()
    return "" if text.startswith(_NOT_WORDS) else text


def _typing(text: str) -> tuple[str, tuple[str, ...]]:
    """What *text* shows, and the stretches of it that were typed."""
    shown = _own_words(text)
    return ask.redact(shown), tuple(ask.redact(t) for t in _NOT_TYPED.split(text) if t.strip()) if shown else ()


def _said(row: dict) -> str:
    """The agent's own words in one of its rows. A message ends with what it
    asks, so a very long one keeps more of its end."""
    text = "\n".join(str(b.get("text", "")) for b in refs._blocks(row) if b.get("type") == "text")  # noqa: SLF001
    return _clip(ask.redact(text.strip()), BEFORE_CHARS, tail=BEFORE_CHARS * 3 // 4, include_mark=True)


def _calls(row: dict) -> dict[str, dict]:
    """The question forms an agent's row puts to the person, by call."""
    return {b["id"]: b["input"] for b in refs._blocks(row)  # noqa: SLF001
            if b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion"
            and isinstance(b.get("id"), str) and isinstance(b.get("input"), dict)}


def _form(questions: Any) -> str:
    """A question form as the person saw it. An option left out is a choice
    nobody knows they had, so one too long to show has its longest texts cut,
    each with a mark, and keeps every question and option."""
    def text(cap: int) -> str:
        lines: list[str] = []
        for q in questions if isinstance(questions, list) else ():
            if not isinstance(q, dict) or not isinstance(q.get("question"), str):
                continue
            lines.append(_clip(q["question"], cap) + (" (more than one can be picked)" if q.get("multiSelect") is True else ""))
            lines += ["- " + ": ".join(_clip(o[k], cap) for k in ("label", "description", "preview")
                                       if isinstance(o.get(k), str) and o[k])
                      for o in q.get("options") or [] if isinstance(o, dict)]
        return ask.redact("\n".join(lines))

    form = ""
    for cap in (FORM_CHARS, 4000, 2000, 1000, 500, 200, 80):
        form = text(cap)
        if len(_indented(form)) <= FORM_CHARS:
            return form
    return _clip(form, FORM_CHARS // 6)  # a line for every letter, each indented


def _indented(text: str) -> str:
    return "\n".join("    " + x for x in text.splitlines())


def _clicked(answer: str, question: dict) -> list[str]:
    """The labels in a recorded answer. Read as `statements._free_answer`
    reads what is left after them, so nothing typed is taken for a click."""
    labels = [o["label"] for o in question.get("options") or [] if o["label"]]
    names = {}
    for label in labels:
        for name in (label, statements._displayed_label(label)):  # noqa: SLF001
            names.setdefault(name, label)
            names.setdefault(json.dumps(name, ensure_ascii=False), label)
    if question.get("multiSelect") is not True:
        return [names[answer]] if answer in names else []
    ways: list[tuple[int, list[str]]] = [(0, [])]
    seen: set[int] = set()
    best: tuple[int, list[str]] = (len(answer) + 1, [])
    while ways:
        offset, taken = ways.pop()
        if offset in seen:
            continue
        seen.add(offset)
        rest = answer[offset:]
        if rest in names:
            return [*taken, names[rest]]
        ways += [(offset + len(n) + 2, [*taken, names[n]]) for n in names if rest.startswith(n + ", ")]
        best = min(best, (len(rest), taken), key=lambda way: way[0])
    return best[1]


class _Row(NamedTuple):
    entry: dict | None   #: None for what is no part of the talk, such as tool output
    follows: int | None  #: the row before it in the conversation
    sure: bool           #: whether the transcript says so, or it is only the row above


class _Talk:
    """One transcript, given row by row. Each row names the one it follows; a
    stretch the person took back by rewinding stays in the file, above what
    they said instead, and only these names tell the two apart."""

    def __init__(self, session: str, sent: provenance.SentIndex) -> None:
        self.session, self.sent = session, sent
        self.rows: list[_Row] = []
        self.places: dict[str, int] = {}
        self.calls: dict[str, dict] = {}
        self.sdk = False

    def before(self, entry: dict) -> tuple[int | None, bool]:
        """The row *entry* follows, and whether that is certain."""
        named = entry.get("parentUuid") or entry.get("logicalParentUuid")
        if isinstance(named, str) and named in self.places:
            return self.places[named], True
        if not named and "parentUuid" in entry and entry.get("subtype") != "compact_boundary":
            return None, True  # it opens the conversation
        return (len(self.rows) - 1, False) if self.rows else (None, True)

    def add(self, entry: dict) -> None:
        kind = entry.get("type")
        if kind not in ("assistant", "user", "attachment", "system"):
            return
        self.sdk = self.sdk or refs.is_sdk(entry)
        kept = False
        if kind == "assistant" and refs.role_of(entry) == "assistant":
            calls = _calls(entry)
            self.calls.update(calls)
            kept = bool(calls or _said(entry))
        elif kind in ("user", "attachment"):
            kept = (not any(b.get("type") == "tool_result" for b in refs._blocks(entry))  # noqa: SLF001
                    or self.answered(entry) is not None)
        row = _Row(entry if kept else None, *self.before(entry))
        if isinstance(entry.get("uuid"), str):
            self.places[entry["uuid"]] = len(self.rows)
        self.rows.append(row)

    def answered(self, entry: dict) -> tuple[dict, dict] | None:
        """The agent's call and the result, when *entry* is the person's
        answer to a question form: the same proof as for their statements
        (`statements._typed_answer_contains`)."""
        result = entry.get("toolUseResult")
        if (not isinstance(result, dict) or "afkTimeoutMs" in result or self.sdk or refs.is_sdk(entry)
                or entry.get("promptSource") == "system"):
            return None
        for block in refs._blocks(entry):  # noqa: SLF001
            if block.get("type") != "tool_result" or block.get("is_error"):
                continue
            call = self.calls.get(str(block.get("tool_use_id")))
            if call is None or any(k in call for k in ("answers", "annotations", "response", "followUp")):
                continue
            asked = statements._question_signature(call.get("questions"))  # noqa: SLF001
            if asked and asked == statements._question_signature(result.get("questions")):  # noqa: SLF001
                return call, result
        return None

    def reply(self, entry: dict) -> tuple[str, tuple[str, ...], str | None, str]:
        """What the person said in *entry*: as shown, the stretches they typed,
        what they clicked, and the form they were answering."""
        role = refs.role_of(entry, sent=self.sent)
        if role == "user":
            return *_typing(refs._raw_text(entry)), None, ""  # noqa: SLF001
        found = self.answered(entry) if role == "tool_result" else None
        if found is None:
            return "", (), None, ""
        call, result = found
        answers, notes = ({**v} if isinstance(v := result.get(k), dict) else {} for k in ("answers", "annotations"))
        said: list[str] = []
        picked: list[str] = []
        for question in call["questions"]:
            asked = question["question"]
            answer = answers.get(asked)
            if isinstance(answer, str) and answer:
                said.append(statements._free_answer(answer, question))  # noqa: SLF001
                if chosen := _clicked(answer, question):
                    others = [o["label"] for o in question.get("options") or [] if o["label"] not in chosen]
                    picked.append(f"{', '.join(chosen)[:600]} (asked: {asked[:300]}"
                                  + (f"; not chosen: {' / '.join(others)[:300]}" if others else "") + ")")
            note = notes.get(asked)
            if isinstance(note, dict) and isinstance(note.get("notes"), str):
                said.append(note["notes"])
        if isinstance(result.get("response"), str):
            said.append(result["response"])
        whose = {**entry, "sessionId": entry.get("sessionId") or self.session}
        fields = [_typing(t) for t in said if t and t not in ("(notes only)", "(Image attached)", "__other__")
                  and not provenance.agent_written(whose, t, self.sent)]
        return ("\n".join(shown for shown, _typed in fields if shown), tuple(t for _shown, typed in fields for t in typed),
                ask.redact(" | ".join(picked))[:4000] or None, _form(call["questions"]))

    def facing(self, at: int | None, reply: str) -> tuple[str, str, bool]:
        """Agent messages back to the previous reply, and the open form."""
        form = ""
        messages: list[str] = []
        follow_up = False
        while at is not None:
            entry, at, _sure = self.rows[at]
            if entry is None:
                continue
            if entry.get("type") != "assistant":
                shown, _typed, picked, _asked = self.reply(entry)
                if shown or picked:
                    if messages:
                        break
                    # A follow-up can still answer the same report, but
                    # the previous reply already closed any earlier form.
                    follow_up = True
                continue
            if not follow_up and not form and not messages:
                form = "\n".join(_form(call.get("questions")) for call in _calls(entry).values())
            if text := _said(entry):
                messages.append(text)

        # Usually everything fits. Under pressure favour a report the reply
        # names, then substantial messages over short progress notes.
        terms = set(re.findall(r"\w{4,}", reply.casefold()))

        def priority(i: int) -> tuple[int, int]:
            shared = terms.intersection(re.findall(r"\w{4,}", messages[i].casefold()))
            return len(shared), len(messages[i])

        if not messages:
            return "", form, False
        older = sorted(range(1, len(messages)), key=priority, reverse=True)
        before, dropped = _fit(messages, [0, *older], BEFORE_CHARS)
        return before, form, follow_up or bool(dropped)


def _fit(parts: list[str], priority: list[int], limit: int) -> tuple[str, set[int]]:
    """Keep the newest words and give the best earlier report the
    remaining space, even if it needs a cut. Restore conversation order."""
    kept = {}
    room = limit
    for rank, i in enumerate(priority):
        if len(parts[i]) <= room:
            kept[i] = parts[i]
        elif rank < 2 and room >= 100:
            kept[i] = _clip(parts[i], room, include_mark=True)
        else:
            continue
        room -= len(kept[i]) + 2
    return "\n\n".join(kept[i] for i in sorted(kept, reverse=True)), set(priority) - kept.keys()


def _session_turns(path: Path, sent: provenance.SentIndex, after: str, until: str,
                   scheduled: frozenset[str]) -> Iterator[Turn]:
    talk = _Talk(path.stem, sent)
    first = True
    with path.open("rb") as stream:
        for number, raw in enumerate(stream, 1):
            entry = refs._entry(raw.decode("utf-8", errors="replace"))  # noqa: SLF001
            if entry is None:
                continue
            place, _sure = talk.before(entry)
            talk.add(entry)
            if entry.get("type") not in ("user", "attachment"):
                continue
            if first and entry.get("type") == "user" and not refs.is_compact_provenance_note(entry):
                opening = refs._raw_text(entry)  # noqa: SLF001
                if opening.strip():
                    first = False
                    if (miner._is_self_prompt(opening)  # noqa: SLF001
                            or miner._is_skipped_scheduled_job(opening, scheduled)):  # noqa: SLF001
                        return  # self-learn's own agent, or a scheduled job
            at, uuid = entry.get("timestamp"), entry.get("uuid")
            if not isinstance(at, str) or not after < at <= until or not isinstance(uuid, str):
                continue
            shown, typed, picked, asked = talk.reply(entry)
            if not (shown or picked):
                continue
            before, form, omitted = talk.facing(place, shown or picked or "")
            cwd = entry.get("cwd")
            project = Path(cwd).name if isinstance(cwd, str) and cwd else path.parent.name
            yield Turn(uuid, path.stem, number, at, ask.redact(project), _clip(shown, TURN_CHARS), picked, before,
                       asked or form, typed, omitted)


class Lost(Exception):
    """The transcript does not say what a reply follows."""


def _files_of(root: Path, session: str) -> list[Path]:
    """The transcripts of *session*. Raises when part of *root* cannot be
    looked into: a file nobody could look for is not gone."""
    found = []
    with os.scandir(root) as folders:
        for folder in folders:
            path = Path(folder.path) / f"{session}.jsonl"
            try:
                path.stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            found.append(path)
    if os.name == "nt" and found:
        from ..mining import discovery

        return discovery.named_session_files(root, session)
    return sorted(found)


def leading_up(home: Path, moment: dict, sent: provenance.SentIndex) -> str | None:
    """The conversation as it stood when the agent had last spoken before the
    reply *moment* came from: nothing of the reply, nor of anything later. ""
    when the agent had said nothing; None when the transcript is gone. One that
    is there and cannot be read raises, and so does one that does not say what
    the reply follows (:class:`Lost`).

    What they typed after the agent's last words is part of the reply and is
    left out with it."""
    session, reply = moments.session_of(moment), moment.get("uuid")
    for path in _files_of(miner.transcripts_root(home), session) if session and reply else ():
        talk = _Talk(session, sent)
        with path.open("rb") as stream:
            for raw in stream:
                row = refs._entry(raw.decode("utf-8", errors="replace"))  # noqa: SLF001
                if row is not None and row.get("uuid") == reply:
                    return _lead(talk, *talk.before(row))
                if row is not None:
                    talk.add(row)
    return None


EXCERPT = "Only the saved excerpt is available. Do not infer what was left unsaid from it."


def replies(home: Path, cases: Iterable[dict]) -> dict[str, str]:
    """Reopen each conversation once, only for judges who may see the answer.
    Use the reader's authorship, paste and form rules. Keep no extra ledger copy."""
    groups: dict[str, dict[str, list[dict]]] = {}
    result = {}
    for m in cases:
        session = moments.session_of(m)
        result[m["id"]] = EXCERPT
        if isinstance(m.get("uuid"), str) and re.fullmatch(r"[\w.-]+", session):
            groups.setdefault(session, {}).setdefault(m["uuid"], []).append(m)
    root = miner.transcripts_root(home)
    if not groups or not root.is_dir():
        return result
    sent = refs.sent_index([root])
    for session, wanted in groups.items():
        try:
            for path in _files_of(root, session):
                talk = _Talk(session, sent)
                with path.open("rb") as stream:
                    for raw in stream:
                        row = refs._entry(raw.decode("utf-8", errors="replace"))  # noqa: SLF001
                        if row is None:
                            continue
                        talk.add(row)
                        uid = row.get("uuid")
                        if not isinstance(uid, str) or uid not in wanted:
                            continue
                        shown, _typed, picked, _asked = talk.reply(row)
                        if shown or picked:
                            text = json.dumps(_clip(shown, TURN_CHARS), ensure_ascii=False)
                            for m in wanted.pop(uid):
                                result[m["id"]] = "Their reply: " + text if shown else ""
                        if not wanted:
                            break
                if not wanted:
                    break
        except OSError:
            continue
    return result


def _lead(talk: _Talk, at: int | None, sure: bool) -> str:
    parts: list[str] = []
    priority: list[int] = []
    reports: list[int] = []
    reached_owner = False
    while at is not None and sure:
        entry, at, sure = talk.rows[at]
        if entry is None:
            continue
        said: list[tuple[str, str]] = []
        owner = False
        if entry.get("type") == "assistant":
            said = [("The agent", _said(entry))] + [
                ("The agent asked, with these options", _form(call.get("questions"))) for call in _calls(entry).values()]
        elif parts:
            shown, _typed, picked, _asked = talk.reply(entry)
            owner = bool(shown or picked)
            said = [("The person clicked", picked or ""), ("The person", _clip(shown, TURN_CHARS))]
            if not (shown or picked) and refs.role_of(entry, sent=talk.sent) == "agent":
                said = [("Another agent", _clip(_typing(refs._raw_text(entry))[0], TURN_CHARS))]  # noqa: SLF001
        piece = "\n\n".join(f"{who}: {json.dumps(text, ensure_ascii=False)}" for who, text in said if text)
        if piece:
            if parts and not reached_owner and entry.get("type") == "assistant":
                reports.append(len(parts))
            if owner:
                # The first answer to an earlier turn can be a very
                # short recommendation, followed by many progress notes.
                if reports:
                    reached_owner = True
                priority[-1] = min(priority[-1], 2)
            report = len(piece) >= 800 or "?" in piece
            priority.append(0 if not parts else 1 if owner else 2 if report else 3)
            parts.append(_clip(piece, LEAD_CHARS, include_mark=True))
    if not parts and not sure:
        raise Lost
    if sum(len(p) + 2 for p in parts) <= LEAD_CHARS + 2:
        return "\n\n".join(reversed(parts))
    # Even many long personal turns must leave the recommendation and
    # the final question together. Reserve room for the omission counts.
    limit = LEAD_CHARS - 100
    if reports:
        # In the latest exchange prefer a substantial report over the
        # updates on either side. Also keep a short first recommendation
        # if it fits alongside the report within one message allowance.
        best = min(reports, key=lambda i: (priority[i], -len(parts[i])))
        first = reports[-1]
        reserve = min(len(parts[best]), BEFORE_CHARS)
        priority[best] = 0
        if first != best and reserve + 2 + len(parts[first]) <= BEFORE_CHARS:
            reserve += 2 + len(parts[first])
            priority[first] = 0
        parts[0] = _clip(parts[0], limit - reserve - 2, include_mark=True)
    text, dropped = _fit(parts, sorted(range(len(parts)), key=priority.__getitem__), limit)
    if not dropped:
        return text
    personal = sum(priority[i] == 1 for i in dropped)
    return f"[{personal} personal messages left out, {len(dropped) - personal} agent messages left out]\n\n{text}"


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
        cost = len(_shown(0, turn)) + len(turn.project) + 40
        if not out or (room < cost and out[-1][-1].at != turn.at):
            out.append([])
            room = size
        out[-1].append(turn)
        room -= cost
    return out


def _shown(n: int, turn: Turn) -> str:
    parts = [f"T{n} {turn.at[:16].replace('T', ' ')} UTC",
             f"  the agent had said: {json.dumps(turn.before, ensure_ascii=False)}" if turn.before
             else "  (no earlier agent message is shown)"]
    if turn.omitted:
        parts.append("  (some intervening messages left out)")
    if turn.asked:
        parts.append(f"  the agent had asked, with these options:\n{_indented(turn.asked)}")
    if turn.picked:
        parts.append(f"  they clicked: {turn.picked}")
    if turn.text:
        parts.append(f"  they typed:\n{_indented(turn.text)}")
    return "\n".join(parts)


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
            parts.append(_shown(n, turn))
    return "\n".join(parts)


def holds(turn: Turn, quote: Any) -> bool:
    """Whether *quote* is the person's own typing in *turn* (spaces aside):
    inside one stretch of it, never across something that was pasted there."""
    said = " ".join(quote.split()) if isinstance(quote, str) else ""
    return bool(said) and any(said in " ".join(t.split()) for t in turn.typed)
