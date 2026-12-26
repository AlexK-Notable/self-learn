"""Bringing in, once, what the older journals still say (S-291).

Only what ended before recording began is taken, and each source only once, so
nothing is counted twice. The journals are read and sorted first, which can
take a while and holds up nobody; then all of it is added in one transaction.
One source speaks for each job's costs. A call is given the run it was made
in: by the run's id where the row has one, else by the time. Where no known
run holds it, only its cost is added to a total for its day
(``period_totals``): a run is never made up for it.

The journals were written for other readers, so every row is checked before
it is used. One that is not of the expected shape, or says something this
code does not know, is left out and counted; it never stops the others.

:func:`from_session_copies` is a step of its own that nothing needs. It adds
the tokens of steward, worker and overseer sessions no journal gives a cost
for, after the journals, from the kept copies of their transcripts. Of each line it looks at the
kind, the time and, in an answer, the message's id, model and token counts.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import stat
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from itertools import accumulate
from pathlib import Path
from typing import Any

from .. import job_days, transcript_lines
from ..primitives import chrono, locks, names
from . import db, record, shape
from .context import STEPS

__all__ = ["AlreadyDone", "NotYet", "estimate_again", "from_journals", "from_session_copies"]

_ENDINGS = {job_days.RAN: "ok", job_days.FAILED: "failed", job_days.UNFINISHED: "partial", job_days.HELD: "held",
            job_days.SKIPPED: "idle"}
#: Jobs of which each call was a run of its own, started by a command.
_ALONE = frozenset({"analyst", "summaries", "ask", "login"})
#: The sessions whose cost a journal of their job's own gives already.
_ELSEWHERE = frozenset({"lesson-titles", "portrait", "occasions", "summaries"})
_LOGS = {"worker": "worker.draft", "worker-repair": "worker.repair", "steward": "steward.decide",
         "miner-reader": "mine.read-digest", "analyst": "analyst"}
_PHASES = {"phase-a": "overseer.first-look", "phase-s": "overseer.find-skills", "phase-b": "overseer.second-look"}


#: The words the journals end a run with, by the sources that say them. A
#: word that is not here may mean anything, so its row is left out.
_WORDS = frozenset(shape.STATUSES) | {"crashed", "due-check-error"}
#: No row is longer; no job ran for longer than this many seconds.
_LONGEST_LINE, _LONGEST_RUN = 4 * 2**20, 30 * 86400


class AlreadyDone(Exception):
    """This was brought in before."""


class NotYet(Exception):
    """The journals come first: the session copies are held against them."""


def _finite(text: str) -> float:
    if not math.isfinite(value := float(text)):
        raise ValueError("not a number to count with")
    return value


def _no_constant(_text: str) -> float:
    raise ValueError("not a number to count with")


def _parsed(text: str | bytes) -> dict[str, Any] | None:
    """The object in *text*, or None for anything else."""
    try:
        value = json.loads(text, parse_float=_finite, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _time(value: object) -> datetime | None:
    """A time a journal wrote, by text or by the clock's seconds."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        at = datetime.fromtimestamp(value, timezone.utc) if isinstance(value, (int, float)) else chrono.to_dt(value)
        return at if at is not None and 2020 <= at.astimezone(timezone.utc).year <= 2100 else None
    except (ValueError, OverflowError, OSError):
        return None


def _words(row: dict[str, Any], *fields: str) -> bool:
    """Whether each of *fields* is text, or is not there."""
    return all(row.get(f) is None or isinstance(row[f], str) for f in fields)


def _secs(value: object) -> bool:
    return value is None or isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= _LONGEST_RUN


def _session(value: object) -> str | None:
    return value if isinstance(value, str) and shape.RULES["calls"]["claude_session_id"](value) else None


def _regular(file: Path, most: int) -> bytes:
    """The start of *file*, never through a link and never of a device."""
    fd = os.open(file, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError("not a file")
        return stream.read(most)


def _ident(*parts: object) -> str:
    return hashlib.md5("|".join(map(str, parts)).encode(), usedforsecurity=False).hexdigest()


def _dollars(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 1e6 else None


class _Import:
    """The rows being gathered, and what became of each source's."""

    def __init__(self, home: Path, before: datetime, sources: tuple[str, ...]) -> None:
        self.cache, self.before = names.home_cache_for(names.cache_root(), home), before
        self.ids = {name: shape.SOURCES.index(name) + 1 for name in sources}
        self.read: Counter[str] = Counter()
        self.added: Counter[str] = Counter()
        self.left: dict[str, Counter[str]] = {name: Counter() for name in sources}
        #: What is to be added, by the source it is from: each whole or not at all.
        self.units: list[tuple[str, list[db.Row]]] = []
        self.runs: dict[str, list[tuple[job_days._Run, str]]] = {}
        self._spans: dict[str, tuple[list[datetime], list[datetime], list[datetime], list[str]]] = {}
        self.totals: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.phases: dict[str, str] = {}
        #: The runs by their job and their own id: one id can be of several nights.
        self.by_id: dict[tuple[str, str], list[tuple[job_days._Run, str]]] = {}
        self.sessions: dict[str, int] = {}
        #: Of each total, the sessions in it that have an estimate for every model.
        self.priced: Counter[str] = Counter()

    # ------------------------------------------------------- the sources

    def lines(self, source: str, name: str) -> Iterator[dict[str, Any]]:
        """Each object of a journal, whatever of it can be read."""
        try:
            text = (self.cache / name).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return
        for line in filter(str.strip, text.split("\n")):
            self.read[source] += 1
            row = _parsed(line) if len(line) <= _LONGEST_LINE else None
            if row is not None:
                yield row
            else:
                self.left[source]["unreadable"] += 1

    @contextmanager
    def each(self, source: str) -> Iterator[None]:
        """Around what is made of one row: whatever is wrong with it, it is
        left out and counted, and the others go on."""
        units, added, left = len(self.units), self.added[source], Counter(self.left[source])
        try:
            yield
        except Exception:  # noqa: BLE001 -- of a journal nothing can be taken for granted
            del self.units[units:]
            self.added[source], self.left[source] = added, left
            left["unreadable"] += 1

    def good(self, source: str, rows: Iterable[dict[str, Any]], check: Callable[[dict[str, Any]], str | None],
             use: Callable[[list[dict[str, Any]]], object]) -> list[dict[str, Any]]:
        """The rows of which *check* says None and that *use*, given one
        alone, can use. What is said of the others is why they are left out."""
        out = []
        for row in rows:
            try:
                if (why := check(row)) is None:
                    use([row])
            except Exception:  # noqa: BLE001 -- as in `each`
                why = "unreadable"
            if why is None:
                out.append(row)
            else:
                self.left[source][why] += 1
        return out

    def later(self, source: str, at: datetime | None) -> bool:
        """Whether a row is not to be taken for when it ended."""
        if at is None or at >= self.before:
            self.left[source]["unreadable" if at is None else "after"] += 1
            return True
        if at.microsecond == 0 and at + timedelta(seconds=1) > self.before:
            # Written in whole seconds: it may have been after the beginning.
            self.left[source]["same-second"] += 1
            return True
        return False

    def overseers(self, rows: Iterable[dict[str, Any]]) -> None:
        """Learn which step of the weekly check each session was."""
        for row in rows:
            said = row.get("session")
            if isinstance(said, dict):
                if (session := _session(said.get("session_id"))) is not None:
                    self.phases[session] = _PHASES.get(str(said.get("phase")), "unknown")

    # ---------------------------------------------------------- the rows

    def run(self, source: str, job: str, run: job_days._Run, starter: str, *, own_id: str | None = None) -> str | None:
        if self.later(source, run.at):
            return None
        start = run.start or run.at
        assert start is not None
        ended = run.end if run.state != job_days.UNFINISHED or run.end else None
        ident = _ident("run", job, db.stamp(start), own_id or run.id)
        self.units.append((source, [("runs", {
            "id": ident, "job": job, "own_id": own_id or run.id, "started_by": starter,
            "work_date": start.astimezone().date().isoformat(), "started_at": db.stamp(start),
            "ended_at": db.stamp(ended) if ended else None, "ending": _ENDINGS[run.state] if ended else None,
            "import_id": self.ids[source]})]))
        self.runs.setdefault(job, []).append((run, ident))
        if isinstance(own := own_id or run.id, str):
            self.by_id.setdefault((job, own), []).append((run, ident))
        self.added[source] += 1
        return ident

    def during(self, job: str, at: datetime) -> str | None:
        """The run of *job* that was going on at *at*, if it can only be one:
        the journals' clocks leave a moment at each end that fits two."""
        if job not in self._spans:
            runs = sorted(((r.start - job_days._BEFORE, r.end + job_days._AFTER, ident)
                           for r, ident in self.runs.get(job, []) if r.start and r.end), key=lambda one: one[0])
            ends = [end for _start, end, _ident in runs]
            self._spans[job] = [s for s, _e, _i in runs], ends, list(accumulate(ends, max)), [i for _s, _e, i in runs]
        starts, ends, latest, idents = self._spans[job]
        found, index = [], bisect_right(starts, at) - 1
        while index >= 0 and latest[index] >= at:
            if ends[index] >= at:
                found.append(idents[index])
            index -= 1
        return found[0] if len(found) == 1 else None

    def whose(self, job: str, own_id: object, at: datetime) -> str | None:
        """The run of *job* with this id of its own. Of several attempts, the
        one going on at *at*, if that is clear. Without a run of that id, by
        the time alone."""
        runs = self.by_id.get((job, own_id), []) if isinstance(own_id, str) else []
        if len(runs) > 1:
            runs = [(run, ident) for run, ident in runs if run.start and run.start - job_days._BEFORE <= at
                    and (run.end is None or at <= run.end + job_days._AFTER)]
            if len(runs) > 1:
                return None
        return runs[0][1] if runs else self.during(job, at)

    def call(self, source: str, step: str, end: datetime, *, key: object, cost: float | None, own_id: object = None,
             job: str | None = None, start: datetime | None = None, secs: object = None, payer: str = "unknown", attempt: object = 1,
             request: object = None, asked: object = None, answered: Iterable[str] = (), ok: bool = True, failure: str | None = None,
             tokens: dict[str, int | None] | None = None, whole: bool = False, models: list[dict[str, Any]] | None = None,
             whole_cost: bool = True, session: str | None = None, **more: Any) -> None:
        """One session. *own_id*: its run's own id, where that is known.
        *tokens* are those of all its models together; *whole*: nothing is
        missing from them. *models*: what each used, where known."""
        job = job or STEPS[step].job
        took = float(secs) if isinstance(secs, (int, float)) and _secs(secs) else None
        begin = start or (end - timedelta(seconds=took) if took is not None else end)
        run_id = self.whose(job, own_id, end)
        if models is None:
            usd, listed = record.estimated(asked if isinstance(asked, str) else None, tokens, turns=1) if whole and tokens else (None, None)
            first = {**(tokens or {}), "estimated_usd": usd, "price_list": listed}
            models = [{"model": name, **(first if slot == 0 else {})}
                      for slot, name in enumerate(list(answered) or ([asked] if tokens else []))]
        if session is not None:
            self.sessions[session] = self.ids[source]
        guesses = [m["estimated_usd"] for m in models if m.get("estimated_usd") is not None]
        if run_id is None and job not in _ALONE:
            if cost is None and not tokens:
                self.left[source]["nothing-known"] += 1
                return
            total = self.total(source, job, step, payer, end.astimezone().replace(hour=0, minute=0, second=0, microsecond=0),
                               timedelta(days=1), cost, (tokens or {}).get("input_tokens"), sum(guesses) if guesses else None)
            self.priced[total] += bool(models) and len(guesses) == len(models)
            return
        ident = _ident("call", source, key)
        row = {
            "id": ident, "job": job, "step": step, "kind": "session",
            "request_id": _ident("request", source, request if request is not None else key), "attempt": attempt, "model_asked": asked,
            "payer": payer, "started_at": db.stamp(begin), "ended_at": db.stamp(end),
            "duration_ms": round(took * 1000) if took is not None else None, "ending": "answered" if ok else "failed",
            "failure": failure, "resumed": False, "reported_usd": cost, "claude_session_id": session,
            "cost_known": "none" if cost is None else "complete" if whole_cost else "partial",
            "tokens_known": "none" if not tokens else "complete" if whole else "partial", "usage_from": "journal", "covers": 1,
            "import_id": self.ids[source], **more}
        unit: list[db.Row] = []
        if run_id is None:
            alone = job_days._Run(job_days.RAN if ok else job_days.FAILED, begin, end)
            run_id = self.run(source, job, alone, "unknown")
            self.added[source] -= 1  # the row it came from is counted below
            unit = self.units.pop()[1]
        unit.append(("calls", {**row, "run_id": run_id}))
        unit += [("call_models", {"call_id": ident, "slot": slot, "role": "answer", **m}) for slot, m in enumerate(models)]
        self.units.append((source, unit))
        self.added[source] += 1

    def total(self, source: str, job: str, step: str, payer: str, start: datetime, length: timedelta, usd: float | None,
              tokens: int | None, estimate: float | None = None, *, calls: int | None = 1, end: datetime | None = None) -> str:
        """Add to what is known only as a sum. The total's id."""
        here = self.totals.setdefault((source, job, step, payer, start), {
            "id": _ident("total", source, job, step, payer, start), "job": job, "step": step, "payer": payer,
            "period_start": db.stamp(start), "period_end": db.stamp(end or start + length), "reported_usd": None,
            "estimated_usd": None, "input_tokens": None, "covers": 0, "import_id": self.ids[source]})
        for name, more in (("reported_usd", usd), ("estimated_usd", estimate), ("input_tokens", tokens)):
            if more is not None:
                here[name] = (here[name] or 0) + more
        here["covers"] = None if calls is None or here["covers"] is None else here["covers"] + calls
        self.added[source] += 1
        return here["id"]

    # ------------------------------------------------------------ the end

    def finish(self, add: Any) -> dict[str, Any]:
        now = db.stamp()

        def say() -> dict[str, Any]:
            said = {}
            for source, number in self.ids.items():
                left = self.left[source]
                said[source] = {"read": self.read[source], "added": self.added[source], "left": dict(left)}
                whole([("imports", {"id": number, "source": source, "imported_at": now, "before": db.stamp(self.before),
                                    "rows_read": self.read[source], "rows_added": self.added[source], "rows_left": left.total(),
                                    "left_because": left.most_common(1)[0][0] if left else None})])
            return said

        def whole(rows: list[db.Row]) -> None:
            if not add(rows):
                raise sqlite3.IntegrityError("a row of the import's own was refused")

        say()  # what is added points at these
        for source, unit in self.units:
            if not add(unit):
                self.added[source] -= 1
                self.left[source]["unreadable"] += 1
        whole([("imported_sessions", {"claude_session_id": s, "import_id": n}) for s, n in self.sessions.items()])
        # A sum of some of its sessions is not the total's estimate: one that is short has none.
        whole([("period_totals", row if self.priced.get(row["id"], row["covers"]) == row["covers"] else {**row, "estimated_usd": None})
               for row in self.totals.values()])
        return say()


# ------------------------------------------------------------- the journals


def _tokens(usage: object) -> dict[str, int | None] | None:
    counts = record._counts(usage) if isinstance(usage, dict) else None
    return counts if counts and any(v is not None for v in counts.values()) else None


def _whole(usage: object) -> bool:
    """Whether every count that is paid for is there."""
    return isinstance(usage, dict) and all(shape.count(usage.get(n)) for n in (
        "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def _of_host(row: dict[str, Any]) -> str | None:
    if not _words(row, "job", "status", "result", "at") or row.get("status") == "job-finished" and (
            _time(row.get("started_at")) is None or _time(row.get("finished_at")) is None or not isinstance(row.get("ok"), bool)
            or isinstance(row["started_at"], str) or isinstance(row["finished_at"], str)):
        return "unreadable"
    return "unknown-status" if row.get("result") not in (None, "", *_WORDS) else None


def _of_miner(row: dict[str, Any]) -> str | None:
    if not _words(row, "ts", "status", "run_id", "reason") or _time(row.get("ts")) is None or not _secs(row.get("duration_secs")):
        return "unreadable"
    return None if row.get("status") in _WORDS else "unknown-status"


def _of_review(row: dict[str, Any]) -> str | None:
    """A row of the steward's or the overseer's journal, which hold many kinds."""
    if not _words(row, "ts", "at", "status", "run_id", "run", "resume") or _time(row.get("ts", row.get("at"))) is None:
        return "unreadable"
    return "unknown-status" if "decided" in row and row.get("status") not in _WORDS else None


def _of_occasions(row: dict[str, Any]) -> str | None:
    if not _words(row, "at", "finished_at", "status") or _time(row.get("at")) is None or _time(row.get("finished_at")) is None:
        return "unreadable"
    return None if row.get("status") in _WORDS else "unknown-status"


def _runs(got: _Import) -> None:
    """Every run. A job with a journal of its own is taken from there; the
    background service's journal says which of them it started."""
    def by_hand_run(row: dict[str, Any]) -> job_days._Run:
        state = {"failed": job_days.FAILED, "held": job_days.HELD, "partial": job_days.UNFINISHED,
                 "idle": job_days.SKIPPED}.get(shape.ending(row["status"], None), job_days.RAN)
        return job_days._Run(state, _time(row["at"]), _time(row["finished_at"]))

    def add(source: str, job: str, run: job_days._Run, starter: str) -> None:
        with got.each(source):
            got.run(source, job, run, starter)

    rows = got.good("serve.journal", got.lines("serve.journal", "serve.journal.jsonl"), _of_host, job_days._host_runs)
    host, _since = job_days._host_runs(rows)
    miner = [(row, run) for row in got.good("miner.journal", got.lines("miner.journal", "miner/journal.jsonl"), _of_miner,
                                                  job_days._mine_runs) for run in job_days._mine_runs([row])]
    for row, run in miner:
        run.id = row.get("run_id") if isinstance(row.get("run_id"), str) else None
    stewards = job_days._steward_runs(got.good("steward.journal", got.lines("steward.journal", "steward/journal.jsonl"), _of_review,
                                                job_days._steward_runs))
    weekly = got.good("overseer.journal", got.lines("overseer.journal", "overseer.journal"), _of_review, job_days._overseer_runs)
    got.overseers(weekly)
    overseers = job_days._overseer_runs(weekly)
    by_hand = [by_hand_run(row) for row in got.good("occasions.runs", got.lines("occasions.runs", "occasions/runs.jsonl"), _of_occasions,
                                                    lambda one: by_hand_run(one[0])) if row.get("by_hand")]
    own = {"mine": ("miner.journal", [run for _row, run in miner]), "steward": ("steward.journal", stewards),
           "overseer": ("overseer.journal", overseers)}
    for job, runs in host.items():
        if job not in own:
            for run in runs:
                add("serve.journal", job, run, "host")
    for job, (source, runs) in own.items():
        seen, said = job_days._Spans(host.get(job, [])), set()
        for run in runs:
            by = seen.holding(run.at)
            said.add(id(by))
            add(source, job, run, "host" if by else "unknown")
        for run in host.get(job, []):  # one the job itself wrote nothing of
            if id(run) in said:
                got.left["serve.journal"]["said-elsewhere"] += 1
            else:
                add("serve.journal", job, run, "host")
    for run in by_hand:
        add("occasions.runs", "occasions", run, "person")


def _calls(got: _Import) -> None:
    from ..portrait.call import tag_for

    def answered(row: dict[str, Any]) -> list[str]:
        said = row.get("models")
        names_ = said.get("answered") if isinstance(said, dict) else None
        return [n for n in names_ if isinstance(n, str)] if isinstance(names_, list) else []

    first: dict[str, tuple[int, datetime]] = {}  # the first try at each title, for the second one to be of the same request
    for n, row in enumerate(got.lines("titles.journal", "lesson-titles/journal.jsonl")):
        with got.each("titles.journal"):
            if got.later("titles.journal", at := _time(row.get("at"))):
                continue
            assert at is not None
            outcome, ident = row.get("outcome"), str(row.get("id") or "")
            again, before = row.get("attempt") == 2, first.pop(ident, None)
            pair = before[0] if again and before and at - before[1] < timedelta(minutes=5) else n
            if not again:
                first[ident] = n, at
            got.call("titles.journal", "titles.lesson" if ident.startswith("lrn-") else "titles.report", at, key=n,
                     request=pair, attempt=2 if again else 1,
                     cost=_dollars(row.get("cost_usd")), secs=row.get("duration_secs"), payer="plan", asked=row.get("model"),
                     answered=answered(row), ok=outcome in ("valid", "invalid-title"), items=1,
                     usable=outcome == "valid" if outcome in ("valid", "invalid-title") else None)
    for n, row in enumerate(got.lines("portrait.journal", "portrait/journal.jsonl")):
        with got.each("portrait.journal"):
            if got.later("portrait.journal", at := _time(row.get("at"))):
                continue
            assert at is not None
            tag = tag_for(str(row.get("name") or ""))
            got.call("portrait.journal", tag.step if tag.step in STEPS else "unknown", at, key=n, cost=_dollars(row.get("cost_usd")),
                     job=None if tag.step in STEPS else "user-model", secs=row.get("duration_secs"), payer="plan", asked=row.get("model"),
                     answered=answered(row), ok=row.get("ok") is True)
    for n, row in enumerate(got.lines("occasions.journal", "occasions/journal.jsonl")):
        with got.each("occasions.journal"):
            if got.later("occasions.journal", at := _time(row.get("at"))):
                continue
            assert at is not None
            step = {"reader": "occasions.read", "checker": "occasions.check", "search": "occasions.search"}.get(str(row.get("job")))
            if step is None:
                got.left["occasions.journal"]["unreadable"] += 1
                continue
            got.call("occasions.journal", step, at, key=n, cost=_dollars(row.get("cost_usd")), secs=row.get("duration_secs"),
                     payer={"api": "api-key", "plan": "plan", "subscription": "plan"}.get(str(row.get("route")), "unknown"),
                     asked=row.get("model"), ok=row.get("ok") is True, tokens=_tokens(row.get("usage")), whole=_whole(row.get("usage")))
    for n, row in enumerate(got.lines("summaries.journal", "summaries/journal.jsonl")):
        with got.each("summaries.journal"):
            if got.later("summaries.journal", at := _time(row.get("at"))):
                continue
            assert at is not None
            got.call("summaries.journal", "summaries.write", at, key=n, cost=_dollars(row.get("cost_usd")), payer="plan",
                     secs=row.get("duration_secs"), asked=row.get("model"), items=1, usable=row.get("outcome") == "saved",
                     ok=row.get("outcome") in ("saved", "not-saved", "empty", "secret"))


def _mined(got: _Import) -> None:
    for file in sorted(got.cache.glob("miner/runs/*/run.json")):
        with got.each("miner.runs"):
            _mined_one(got, file)
    for row in got.lines("miner.tasks", "miner/tasks-nights.jsonl"):
        with got.each("miner.tasks"):
            at, cost = _time(row.get("ts")), _dollars(row.get("cost_usd"))
            if got.later("miner.tasks", at):
                continue
            assert at is not None
            if not cost:
                got.left["miner.tasks"]["no-call"] += 1
                continue
            got.total("miner.tasks", "mine", "mine.check-tasks", "unknown",
                      at.astimezone().replace(hour=0, minute=0, second=0, microsecond=0), timedelta(days=1), cost, None, calls=None)


def _mined_one(got: _Import, file: Path) -> None:
    got.read["miner.runs"] += 1
    try:
        run = _parsed(_regular(file, 64 * 2**20))
    except OSError:
        run = None
    listed = run.get("sessions") if run is not None else None
    if run is None or not isinstance(listed, list) or (end := _time(run.get("finished_at"))) is None or (
            start := _time(run.get("started_at"))) is None:
        got.left["miner.runs"]["unreadable"] += 1
        return
    own = run.get("run_id")
    got.left["miner.runs"]["unreadable"] += sum(not isinstance(s, dict) for s in listed)
    sessions = [s for s in listed if isinstance(s, dict) and (s.get("cost_usd") is not None or s.get("claude_session_id"))]
    if got.later("miner.runs", end):
        return
    if not sessions:
        got.left["miner.runs"]["no-call"] += 1
    for n, one in enumerate(sessions):
        with got.each("miner.runs"):
            tries = one.get("attempts")
            got.call("miner.runs", "mine.read-session", end, start=start, key=f"{own}|{n}", cost=_dollars(one.get("cost_usd")),
                     own_id=own, whole_cost=tries in (None, 0, 1), secs=one.get("duration_secs"), asked=run.get("model"),
                     ok=one.get("failure_class") is None, tokens=_tokens(one.get("usage_session")), items=1, turns=one.get("turns"),
                     covers=tries if isinstance(tries, int) and tries > 0 else 1, session=_session(one.get("claude_session_id")),
                     tool_denials=one.get("charter_denials"), failure_class=one.get("failure_class"))


def _logged(got: _Import) -> None:
    """The newest event logs of each kind: one session each, its cost in the
    first line. The file's own time is when it ended."""
    phases = got.phases
    from ..invocation_sdk.events import event_log_name

    for file in sorted(got.cache.glob(event_log_name("*", "*"))):
        with got.each("event-logs"):
            got.read["event-logs"] += 1
            try:
                row = _parsed(_regular(file, _LONGEST_LINE).split(b"\n", 1)[0])
                at = datetime.fromtimestamp(file.stat().st_mtime, timezone.utc)
            except OSError:
                row = at = None
            if row is None or at is None or not isinstance(surface := row.get("surface"), str) or not _words(row, "failure", "failure_class"):
                got.left["event-logs"]["unreadable"] += 1
                continue
            kept = row.get("transcript")
            path = kept.get("path") if isinstance(kept, dict) else None
            if got.later("event-logs", at):
                continue
            group = path.split("/")[2] if isinstance(path, str) and path.count("/") >= 3 else None
            session, resumable = _session(row.get("session_id")), False
            job = "overseer" if surface == "overseer" else None
            if surface == "ask":
                step, resumable = "login.check" if group == "check-login" else "ask.answer", True
            elif surface == "overseer":
                step = phases.get(session or "", "unknown")
            elif surface == "analyst":  # a script's review ran under this name too
                step, job = "unknown", "analyst"
            else:
                step = _LOGS.get(surface, "")
            if surface == "miner-session" or surface == "ask" and (group is None or group in _ELSEWHERE):
                got.left["event-logs"]["said-elsewhere"] += 1
                continue
            if not step:
                got.left["event-logs"]["unreadable"] += 1
                continue
            cost = _dollars(row.get("cost_usd"))
            noted = row.get("model_observations")
            seen = [m[1] for m in noted if isinstance(m, list) and len(m) == 2 and m[0] == "assistant" and isinstance(m[1], str)
                    and m[1] != "<synthetic>"] if isinstance(noted, list) else []
            got.call("event-logs", step, at, key=file.name, job=job, asked=None, answered=list(dict.fromkeys(seen)),
                     own_id=group, cost=None if resumable else cost,
                     session_total_usd=cost, ok=row.get("failure") is None, failure=row.get("failure"), failure_class=row.get("failure_class"),
                     session=session, turns=row.get("turns"), tokens=_tokens(row.get("usage_session")))


@contextmanager
def _at_rest(lock: Path) -> Iterator[bool]:
    """Keep the job of *lock* from starting for a moment. False: it is going on."""
    if not lock.exists():
        yield True
        return
    with locks.open_lock(lock, purpose="append") as fh:
        try:
            lease = locks.acquire(fh.fileno(), path=lock, wait=0)
        except BlockingIOError:
            yield False
            return
        with lease:
            yield True


def _embedded(got: _Import, base: Any, where: Path) -> tuple[list[str], bool]:
    """Each month's tally of embedded tokens, less what was recorded live, for
    who holds the writer's lock. A request is booked at its most before it is
    sent, and stays so when no count comes back; the tally does not say which
    part is booked. A month in which that shows, or could be while the job
    that books is going on, is left out: the names of those, and whether it
    is. *where*: the ledger, or its copy, whose waiting rows were added."""
    source, folder = "occasions.embedding", got.cache / "occasions"
    if not (folder / "embedding-spend.json").exists():
        return [], False
    from ..occasions import spend

    try:
        with _at_rest(folder / "job.lock") as still:
            months = _parsed(_regular(folder / "embedding-spend.json", _LONGEST_LINE)) or {"": None}
        pairs = [(datetime.strptime(m, "%Y-%m").replace(tzinfo=timezone.utc), n) for m, n in months.items()
                 if type(n) is int and 0 <= n < 2**53]
        booking = any(_regular(lock, 64) not in (b"", spend._DONE) for lock in folder.glob("embedding-spend*.lock"))
    except (OSError, ValueError):
        got.read[source] += 1
        got.left[source]["unreadable"] += 1
        return [], False
    got.left[source]["unreadable"] += len(months) - len(pairs)
    got.read[source] += len(months)
    unsettled = []
    for start, tokens in pairs:
        after = (start + timedelta(days=32)).replace(day=1)
        within = db.stamp(start), db.stamp(after)
        live = base.execute("SELECT coalesce(sum(m.input_tokens), 0) FROM calls c JOIN call_models m ON m.call_id = c.id WHERE "
                            "c.step = 'occasions.embed' AND c.started_at >= ? AND c.started_at < ?", within).fetchone()[0]
        open_ = base.execute("SELECT 1 FROM calls WHERE step = 'occasions.embed' AND tokens_known <> 'complete' AND "
                             "started_at >= ? AND started_at < ? LIMIT 1", within).fetchone()
        if start >= got.before or tokens <= live and not open_:
            got.left[source]["after"] += 1
        elif open_ or after > got.before and (booking or not still or db.waiting(where)):
            got.left[source]["unsettled"] += 1
            unsettled.append(f"{start:%Y-%m}")
        else:
            got.total(source, "occasions", "occasions.embed", "gemini", start, after - start, None, tokens - live,
                      (tokens - live) * spend._USD_PER_MILLION / 1_000_000, calls=None, end=min(after, got.before))
    return unsettled, bool(unsettled) and not still


def _began(base: Any) -> datetime:
    began = chrono.to_dt(db.began_at(base))
    assert began is not None
    return began


def _once(base: Any, sources: tuple[str, ...]) -> None:
    done = {source for source, in base.execute("SELECT source FROM imports")}
    if done & set(sources):
        raise AlreadyDone


def _beginning(home: Path, really: bool, sources: tuple[str, ...]) -> datetime:
    """Since when calls are recorded live. Asked before the journals are
    read, and again when what they say is added."""
    with db.filling(home, really=really) as (base, _add, _where):
        _once(base, sources)
        return _began(base)


def from_journals(home: Path, *, really: bool = True) -> dict[str, Any]:
    """Bring in every journal: ``{source: {read, added, left}}``, and under
    ``months`` those whose embeddings could not be told, ``at_work`` when that
    is for the occasions job going on. Raises :class:`AlreadyDone` the second
    time; an error leaves nothing behind."""
    sources = tuple(s for s in shape.SOURCES if s != "session-copies")
    before = _beginning(home, really, sources)
    for _again in range(5):
        got = _Import(home, before, sources)
        _runs(got)
        _calls(got)
        _mined(got)
        _logged(got)
        with db.filling(home, really=really) as (base, add, where):
            _once(base, sources)
            if really and (before := _began(base)) != got.before:
                continue  # a row that had waited is older than all others: what the journals may say ends there
            months, at_work = _embedded(got, base, where)
            return {**got.finish(add), "months": months, "at_work": at_work}
    raise RuntimeError("the beginning kept moving")


# -------------------------------------------------------- the session copies


def _copied(files: Iterable[Path]) -> tuple[dict[str, tuple[str, dict[str, Any]]], list[datetime]]:
    """The model and the counts of each message, the last word on it, and
    the times of the lines."""
    messages: dict[str, tuple[str, dict[str, Any]]] = {}
    times = []
    for file in files:
        for raw in transcript_lines.iter_file(file, errors="replace"):
            line = _parsed(raw) if len(raw) <= _LONGEST_LINE else None
            if line is None:
                continue
            if (at := _time(line.get("timestamp"))) is not None:
                times.append(at)
            said = line.get("message") if line.get("type") == "assistant" else None
            if isinstance(said, dict) and isinstance(said.get("usage"), dict) and isinstance(said.get("id"), str) \
                    and isinstance(said.get("model"), str) and said["model"] != "<synthetic>":
                messages[said["id"]] = said["model"], said["usage"]
    return messages, times


_COPIES = "session-copies"


def _for_copies(base: Any, home: Path) -> _Import:
    """What the copies are held against: when recording began, and the runs."""
    got = _Import(home, _began(base), (_COPIES,))
    for job, own, ident, start, end in base.execute("SELECT job, own_id, id, started_at, ended_at FROM runs ORDER BY started_at"):
        run = job_days._Run(job_days.RAN, chrono.to_dt(start), chrono.to_dt(end), id=own)
        got.runs.setdefault(job, []).append((run, ident))
        got.by_id.setdefault((job, own), []).append((run, ident))
    return got


def _read_copies(got: _Import, known: set[str]) -> None:
    """Every kept session that is not among *known*, as a call or in a total."""
    source = _COPIES
    got.overseers(got.good(source, got.lines(source, "overseer.journal"), _of_review, job_days._overseer_runs))
    got.read.clear()
    got.left[source].clear()
    for surface, step in (("steward", "steward.decide"), ("worker", "worker.draft"), ("worker-repair", "worker.repair"),
                          ("overseer", "unknown")):
        job = "overseer" if surface == "overseer" else STEPS[step].job
        for file in sorted((got.cache / "sessions" / surface).glob("*/*.jsonl")):
            with got.each(source):
                got.read[source] += 1
                if file.stem in known:
                    got.left[source]["said-elsewhere"] += 1
                    continue
                messages, times = _copied([file, *sorted((file.parent / file.stem / "subagents").glob("agent-*.jsonl"))])
                if got.later(source, max(times, default=None)):
                    continue
                if not messages:
                    got.left[source]["no-call"] += 1
                    continue
                end, sums = max(times), {}
                step = got.phases.get(file.stem, "unknown") if job == "overseer" else step
                for model, usage in messages.values():
                    here = sums.setdefault(model, dict.fromkeys(record._COUNTS))
                    for name, more in record._counts(usage).items():
                        if more is not None:
                            here[name] = (here[name] or 0) + more
                models = []
                for model, counts in sums.items():
                    usd, listed = record.estimated(model, counts, turns=len(messages))
                    models.append({"model": model, **counts, "estimated_usd": usd, "price_list": listed})
                got.call(source, step, end, start=min(times), job=job, key=file.stem, cost=None, models=models,
                         own_id=file.parent.name, secs=(end - min(times)).total_seconds(),
                         tokens={"input_tokens": sum(c["input_tokens"] or 0 for c in sums.values())}, session=_session(file.stem))


def from_session_copies(home: Path, *, really: bool = True) -> dict[str, Any]:
    """The tokens of the steward's, worker's and overseer's kept sessions that
    are not in the database yet. After :func:`from_journals`, whose runs they
    belong to. No cost is known here, only an estimate from the tokens."""
    with db.filling(home, really=really) as (base, _add, _where):
        _once(base, (_COPIES,))
        if not base.execute("SELECT 1 FROM imports").fetchone():
            raise NotYet
        got = _for_copies(base, home)
        known = {s for s, in base.execute("SELECT claude_session_id FROM calls WHERE claude_session_id IS NOT NULL "
                                          "UNION SELECT claude_session_id FROM imported_sessions")}
    _read_copies(got, known)
    with db.filling(home, really=really) as (base, add, _where):
        _once(base, (_COPIES,))
        return got.finish(add)


def _totals_again(home: Path) -> int:
    """The kept sessions that no run could be found for are in the database
    only as a total for their day, without what each model used. A total
    saved before its models had a price is read again from the copies and
    given its estimate, when the copies still say all of what it was made of:
    the same number of sessions and of tokens, every one with an estimate."""
    number = shape.SOURCES.index(_COPIES) + 1
    with closing(db.read_only(home)) as base:
        open_ = {ident: (covers, tokens) for ident, covers, tokens in base.execute(
            "SELECT id, covers, input_tokens FROM period_totals WHERE import_id = ? AND estimated_usd IS NULL AND covers > 0", (number,))}
        if not open_:
            return 0
        got = _for_copies(base, home)
        known = {s for s, in base.execute("SELECT claude_session_id FROM calls WHERE claude_session_id IS NOT NULL UNION "
                                          "SELECT claude_session_id FROM imported_sessions WHERE import_id <> ?", (number,))}
    _read_copies(got, known)
    found = [(row["estimated_usd"], row["id"], number) for row in got.totals.values()
             if open_.get(row["id"]) == (row["covers"], row["input_tokens"]) and got.priced[row["id"]] == row["covers"]]
    if not found:
        return 0
    with db.filling(home) as (base, _add, _where):
        return sum(base.execute("UPDATE period_totals SET estimated_usd = ? WHERE id = ? AND import_id = ? AND estimated_usd IS NULL",
                                row).rowcount for row in found)


def estimate_again(home: Path | str) -> int:
    """Give what was saved with its tokens and without an estimate the one
    the price list knows by now (S-292): each model's part of a call, and the
    totals of the kept sessions. An estimate that is there is never changed,
    and no database is made. How many were given."""
    home = Path(home)
    if not db.path(home).exists():
        return 0
    return record.estimate_again(home) + _totals_again(home)
