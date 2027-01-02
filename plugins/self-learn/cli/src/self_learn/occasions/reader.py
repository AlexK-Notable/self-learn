"""The nightly reader: which lessons' moments came up in the day's work.

Code decides what is due to be read and checks every answer. An answer is
saved before anything is made of it, so a run cut off in between finishes from
the saved one. Only a crash between the provider's finishing and our saving
makes the next run pay for the same reading again.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from functools import cache, cached_property
from pathlib import Path
from typing import Any

from .. import domain, hosts, settings, usage, worker
from ..accounts import prices, route
from ..index import fts5
from ..index.store import _sections
from ..ledger import Bucket
from ..mining import flags, tools
from ..mining.engine import _VERSION_RE
from ..primitives import chrono
from ..reader_prompt import PIECE, PLACED, PROJECT, STILL_OPEN
from ..records import Record
from ..scan import redact
from . import READER_OPENING, answers, call
from .answers import Tally, ask_all, check_items, label, occasion
from .pieces import Piece
from .shortlist import Lists
from .store import Store

#: A piece's keyword score is the mean of its best few lessons'.
BEST = 5
SITUATION_MAX = 330
ASKS_MAX = 250
METHOD = "occasions-method.md"
_LONG_AGO = datetime.min.replace(tzinfo=timezone.utc)


def _when(piece: Piece) -> datetime:
    return chrono.to_dt(piece.at) or _LONG_AGO


def _newest_first(pieces: Sequence[Piece]) -> list[Piece]:
    return sorted(pieces, key=lambda p: (_when(p), p.id), reverse=True)


# ------------------------------------------------------------------ lessons


class Lessons:
    """The lessons in use, and which of them speak to a piece of work."""

    def __init__(self, home: Path) -> None:
        unread: list[str] = []
        self.records: dict[str, Record] = {}
        self.buckets: dict[str, Bucket] = {}
        for rid, (bucket, record) in sorted(tools.load_records(home, unread).items()):
            if domain.is_canon_live(record):
                self.records[rid], self.buckets[rid] = record, bucket
        #: In the ledger, but not to be read at the moment: not the same as retired.
        self.unreadable = {Path(name).stem for name in unread} - self.records.keys()
        self.projects = hosts.load_hosts(home).projects
        self._scopes: dict[str | None, frozenset[str]] = {}
        self.placed = {rid: chrono.to_dt((r.routing or {}).get("routed_at")) for rid, r in self.records.items()}

    @cached_property
    def shared(self) -> tuple[str, ...]:
        """The lessons that can come up in any project."""
        return tuple(rid for rid, bucket in self.buckets.items() if bucket.scope != "project")

    @cached_property
    def of_project(self) -> dict[str, list[str]]:
        """A registered project's own lessons, by its bucket. Of one that is
        no longer registered nobody can say where it applies."""
        known = {hosts.slug_for(path) for path in self.projects}
        out: dict[str, list[str]] = {}
        for rid, bucket in self.buckets.items():
            if bucket.scope == "project" and bucket.name in known:
                out.setdefault(bucket.name, []).append(rid)
        return out

    def scope(self, cwd: str | None) -> frozenset[str]:
        """The projects, by bucket, that work done in *cwd* belongs to."""
        if cwd not in self._scopes:
            place = Path(cwd or "/nonexistent")
            self._scopes[cwd] = frozenset(
                name for name, ids in self.of_project.items()
                if flags._in_scope(self.buckets[ids[0]], place, self.projects, ()))
        return self._scopes[cwd]

    def _listed(self, piece: Piece) -> frozenset[str]:
        """The lessons a call lists for it, whenever they were placed."""
        return frozenset([*self.shared, *(rid for name in self.scope(piece.cwd) for rid in self.of_project[name])])

    def placed_after(self, piece: Piece) -> frozenset[str]:
        """The listed lessons that cannot have come up in it: they came later."""
        at = _when(piece)
        return frozenset(rid for rid in self._listed(piece) if (placed := self.placed[rid]) is not None and placed > at)

    def for_piece(self, piece: Piece) -> frozenset[str]:
        """What could have come up in it."""
        return self._listed(piece) - self.placed_after(piece)

    def situation(self, rid: str) -> str:
        record = self.records[rid]
        sections = _sections(record.body)
        names = ("Trigger",) if record.type == "behavior" else ("Fact", "Context")
        return "\n".join(filter(None, (sections.get(name, "") for name in names)))

    def row(self, rid: str) -> str:
        """One lesson as a call lists it: its situation and what it asks for."""
        record = self.records[rid]
        sections = _sections(record.body)
        first, second = ("Trigger", "Instruction") if record.type == "behavior" else ("Fact", "Context")
        bucket = self.buckets[rid]
        about = f" (skill {bucket.name})" if bucket.scope == "skill" else ""
        parts = [f"[{rid}]{about} {first}: {tools.clip(sections.get(first, ''), SITUATION_MAX)}"]
        if sections.get(second):
            parts.append(f"{second}: {tools.clip(sections[second], ASKS_MAX)}")
        return " | ".join(parts)


# --------------------------------------------------------- what is due to read


def _scores(lessons: Lessons, pieces: Sequence[Piece], corpus: Sequence[Piece]) -> dict[str, float]:
    """How much each piece sounds like the lessons it could be about: word
    scores as `mining.flags` makes them (a lesson against itself is 1), the
    mean of the best few. All the month's work gives the words their weight."""
    best: dict[str, list[float]] = {piece.id: [] for piece in pieces}
    can = {piece.id: lessons.scope(piece.cwd) for piece in pieces}
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(fts5.FTS_DDL)
        conn.executemany("INSERT INTO lessons_fts VALUES (?, ?)", ((p.id, p.text) for p in corpus))
        for rid in lessons.records:
            query = redact(lessons.situation(rid))[0]
            conn.execute("INSERT INTO lessons_fts VALUES ('query', ?)", (query,))
            found = dict(fts5.search(conn, query))
            conn.execute("DELETE FROM lessons_fts WHERE id = 'query'")
            own = found.pop("query", 0)
            if own >= 0:
                continue
            bucket = lessons.buckets[rid]
            for key, score in found.items():
                if key in best and (bucket.scope != "project" or bucket.name in can[key]):
                    best[key].append(min(1.0, score / own))
    finally:
        conn.close()
    return {key: sum(sorted(found, reverse=True)[:BEST]) / BEST for key, found in best.items()}


def _likeliest_first(lessons: Lessons, pieces: Sequence[Piece], corpus: Sequence[Piece]) -> list[Piece]:
    """The order for a night with more work than its calls can read: the work
    of sessions a person typed in, then of the rest what sounds most like a
    lesson. *pieces* come newest first, and stay so wherever that does not decide."""
    rest = [p for p in pieces if p.kind != "typed"]
    scores = _scores(lessons, rest, corpus)
    return [p for p in pieces if p.kind == "typed"] + sorted(rest, key=lambda p: -scores[p.id])


def rank(home: Path, store: Store, now: datetime) -> dict[str, int]:
    """Settle what is due to be read, with code only: every new piece of work,
    whoever did it. What nobody read within ``occasions.wait_days`` is
    given up: it counts as due and missed."""
    kept = timedelta(days=settings.resolve_int(home, "occasions.wait_days"))
    due = [p.id for p in store.pieces(states=["new"])]
    # Until S-309 the half of agents' own work that sounded least like a lesson was
    # marked skipped for good. What of it could still be read in time is due after all.
    back = [p.id for p in store.pieces(states=["skipped"]) if _when(p) >= now - kept]
    with store.db:
        store.db.executemany("UPDATE pieces SET state='waiting', changed=? WHERE id=? AND state IN ('new','skipped')",
                             [(chrono.now_iso(now), key) for key in due + back])
    held = store.pieces(states=["waiting", "failed"])
    old = [p.id for p in held if _when(p) < now - kept]
    usage.limit("occasions.wait_days", max(((now - _when(p)) / timedelta(days=1) for p in held), default=0), left=len(old),
                left_as="dropped", home=home)
    store.set_state(old, "expired", now=now)
    return {"due": len(due), "back": len(back), "expired": len(old)}


# ------------------------------------------------------------------ the calls


def _method() -> str:
    return (worker.package_skill_refs() / METHOD).read_text(encoding="utf-8")


def rules() -> str:
    """What counts as a moment and how it went: the weekly search's judge goes by the same."""
    method = _method()
    return method[method.index("## What counts"):method.index("## What to report")].strip()


def doctrine(lessons: Lessons) -> tuple[str, str]:
    """``(text, method version)``: what every call of a night is told, the
    same bytes for all of them, so that one call's cache serves the others."""
    method = _method()
    found = _VERSION_RE.search(method)
    text = _VERSION_RE.sub("", method).strip()
    rows = "\n".join(map(lessons.row, lessons.shared))
    return f"{text}\n\n## The lessons\n\n{rows}\n", found.group(1) if found else "unversioned"


def _opening(pieces: Sequence[Piece], lessons: Lessons) -> str:
    parts = [READER_OPENING, "Read the pieces below and answer with the JSON object your instructions describe."]
    for name in sorted({name for piece in pieces for name in lessons.scope(piece.cwd)}):
        where = ", ".join(label(n) for n, piece in enumerate(pieces) if name in lessons.scope(piece.cwd))
        parts += [f"\n{PROJECT}{where}", *map(lessons.row, lessons.of_project[name])]
    return "\n".join(parts)


def _prompt(pieces: Sequence[Piece], lessons: Lessons, opening: str | None = None,
            opened: dict[str, list[str]] | None = None) -> str:
    parts = [opening or _opening(pieces, lessons)]
    # The shared list is the same for every call, so what does not hold for these pieces is said here.
    too_late: dict[str, list[str]] = {}
    for n, piece in enumerate(pieces):
        for rid in lessons.placed_after(piece):
            too_late.setdefault(rid, []).append(label(n))
    together: dict[tuple[str, ...], list[str]] = {}
    for rid in sorted(too_late):
        together.setdefault(tuple(too_late[rid]), []).append(rid)
    if together:
        parts.append("\n" + PLACED)
        parts += [f"{', '.join(ids)}: not for {', '.join(where)}" for where, ids in together.items()]
    opened = opened or {}
    has_lists = bool(opened) and any(p.id in opened for p in pieces)
    if has_lists:
        parts.append("\n" + STILL_OPEN)
    for n, piece in enumerate(pieces):
        who = {"typed": "", "worker": ", an agent working alone", "subagent": ", a subagent"}[piece.kind]
        folder = tools.clip(Path(piece.cwd or "").name, 80) or "an unknown folder"
        parts.append(f"\n{PIECE}{label(n)} (in {folder}{who})\n{piece.text}")
        if has_lists:
            which = ", ".join(opened[piece.id]) if piece.id in opened else "every lesson listed for it"
            parts.append(f"--- STILL OPEN for {label(n)}: {which}")
    return "\n".join(parts) + "\n\n=== END OF THE PIECES\nAnswer with the JSON object now."


def _calls(waiting: Sequence[Piece], lessons: Lessons, size: int) -> list[list[Piece]]:
    """Calls of *size* pieces, one project's work together, the projects in
    the order *waiting* first comes to them."""
    groups: dict[frozenset[str], list[Piece]] = {}
    for piece in waiting:
        groups.setdefault(lessons.scope(piece.cwd), []).append(piece)
    ordered = [piece for group in groups.values() for piece in group]
    return [ordered[i:i + size] for i in range(0, len(ordered), size)]


def _land(home: Path, store: Store, saved: dict[str, Any], lessons: Lessons, now: datetime) -> int:
    """Everything that follows from one saved answer. Safe to do twice, and
    done again while a lesson it speaks of cannot be read."""
    pieces = {p.id: p for p in store.pieces(ids=saved["piece_ids"])}
    items = saved["answer"]["items"]
    rows = [occasion(home, pieces[item["piece_id"]], lessons.records[item["lesson"]], item, "reader")
            for item in items if item["piece_id"] in pieces and item["lesson"] in lessons.records]
    added = store.add_occasions(rows, now=now)
    store.set_state(saved["piece_ids"], "read", now=now)
    if not any(item["lesson"] in lessons.unreadable for item in items):
        store.mark_answer_landed(saved["call"])
    return added


def finish(home: Path, store: Store, now: datetime) -> dict[str, int]:
    """Land the answers an earlier run saved and did not get to."""
    lessons = cache(lambda: Lessons(home))  # reading the ledger takes a while, and mostly nothing is left
    return answers.finish(store, "reader", lambda saved: _land(home, store, saved, lessons(), now))


def run(home: Path, store: Store, now: datetime, calls: int | None = None, by_hand: bool = False,
        before_read: Callable[[Lessons, list[list[Piece]]], Lists] | None = None) -> dict[str, Any]:
    """Read what waits, newest first, in at most *calls* calls (default
    ``occasions.calls_per_night``). When more waits than those calls can
    read, the likeliest work goes first (:func:`_likeliest_first`) and the
    rest waits for another night."""
    done = {**Tally().report(), "read": 0, "found": finish(home, store, now)["found"], "dropped": {}}
    size = max(1, settings.resolve_int(home, "occasions.pieces_per_call"))
    limit = settings.resolve_int(home, "occasions.calls_per_night") if calls is None else calls
    untried = _newest_first(store.pieces(states=["waiting"]))
    lessons = Lessons(home)
    if lessons.records and len(untried) > max(0, limit) * size:
        untried = _likeliest_first(lessons, untried, store.pieces())
    # One whose answer could not be used comes after the ones never tried.
    waiting = untried + _newest_first(store.pieces(states=["failed"]))
    if lessons.records:
        batches = -(-len(waiting) // size)
        usage.limit("occasions.calls_per_night", 0, min(batches, limit), left=max(0, len(waiting) - max(0, limit) * size), value=limit,
                    step="occasions.read", home=home)
        usage.limit("occasions.pieces_per_call", 0, min(len(waiting), size), reached=batches > 1, value=size, home=home)
    if waiting and limit > 0 and lessons.records:
        shared, done["method"] = doctrine(lessons)
        run_id, dropped = uuid.uuid4().hex[:8], Counter()
        batches = _calls(waiting[:limit * size], lessons, size)

        lists = before_read(lessons, batches) if before_read else Lists(
            default="the reading was requested by hand" if by_hand else "no program was set")
        list_counts: Counter[str] = Counter()
        reasons: Counter[str] = Counter()

        # The first call already runs alone. Prime later repeated project
        # lists only where the reader can use OpenAI. The router still
        # checks the actual account and its approval afresh on every call.
        openings: dict[int, str] = {}
        first: dict[str, int] = {}
        tier = prices.tier(call.model(home, "occasions"))
        policy = route.policy(home)
        if (len(batches) > 1 and tier and policy.occasions != "subscription" and "openai" in policy.order
                and route.approved(home, "occasions.read", tier, "openai")):
            starts = [_opening(batch, lessons) for batch in batches]
            counts = Counter(starts)
            for n, start in enumerate(starts):
                if counts[start] > 1 and "\n" + PROJECT in start:
                    first.setdefault(start, n)
                    openings[n] = start

        def prefix(n: int) -> str | None:
            return openings.get(n, "") if len(batches) > 1 else None

        def prompt(n: int) -> str:
            return _prompt(batches[n], lessons, prefix(n), lists.opened)

        sending = route.Sending(home, len(batches), run_id, prompt)

        def ask(n: int) -> call.Answer:
            with sending.at(n):
                return call.answer(home, job="reader", name=f"reader-{run_id}-{n}", doctrine=shared,
                                   prompt=prompt(n), by_hand=by_hand, cache_prefix=prefix(n))

        def take(n: int, answer: call.Answer) -> bool:
            pieces = batches[n]
            ids = [p.id for p in pieces]
            items = (answers.whole(answer.text) or {}).get("occasions")
            if not isinstance(items, list):
                store.set_state(ids, "failed", now=now)
                return False
            good, bad = check_items(items, pieces, {p.id: lessons.for_piece(p) for p in pieces}, lessons.placed)
            evidence = lists.evidence(ids, good)
            saved = {"call": f"reader-{run_id}-{n}", "piece_ids": ids,
                     "answer": {"part": "reader", "method": done["method"], "items": good, "dropped": bad,
                                "lists": evidence, "setup": lists.setup}}
            store.save_answer(saved["call"], ids, saved["answer"], now=now)
            done["found"] += _land(home, store, saved, lessons, now)
            done["read"] += len(ids)
            for choice in evidence.values():
                list_counts[choice["kind"]] += 1
                if choice["kind"] == "full":
                    reasons[choice["why"]] += 1
            dropped.update(bad)
            return True

        tally = ask_all(range(len(batches)), ask, take, calls=limit, prime=set(first.values()),
                        parallel=settings.resolve_int(home, "occasions.parallel"))
        done.update(tally.report(), dropped=dict(dropped), lists=dict(list_counts), reasons=dict(reasons))
    done["waiting"] = len(store.pieces(states=["waiting", "failed"]))
    return done
