"""Bringing in, once, what the older journals still say (S-NEXT-usage).

Only what ended before this database began is taken, and each source only
once, so nothing is counted twice; :func:`from_journals` is one transaction
for all of them. One source speaks for each job's costs. A call is given the
run it was made in: by the run's id where the row has one, else by the time.
Where no known run holds it, only its cost is added to a total for its day
(``period_totals``): a run is never made up for it.

:func:`from_session_copies` is a step of its own that nothing needs. It adds
the tokens of steward, worker and overseer sessions no journal gives a cost
for, from the kept copies of their transcripts. Of each line it looks at the
kind, the time and, in an answer, the message's id, model and token counts.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import job_days, transcript_lines
from ..primitives import chrono, names
from . import db, record, shape
from .context import STEPS

__all__ = ["AlreadyDone", "from_journals", "from_session_copies"]

_ENDINGS = {job_days.RAN: "ok", job_days.FAILED: "failed", job_days.UNFINISHED: "partial", job_days.HELD: "held",
            job_days.SKIPPED: "idle"}
#: Jobs of which each call was a run of its own, started by a command.
_ALONE = frozenset({"analyst", "summaries", "ask", "login"})
#: The sessions whose cost a journal of their job's own gives already.
_ELSEWHERE = frozenset({"lesson-titles", "portrait", "occasions", "summaries"})
_LOGS = {"worker": "worker.draft", "worker-repair": "worker.repair", "steward": "steward.decide",
         "miner-reader": "mine.read-digest", "analyst": "analyst"}
_PHASES = {"phase-a": "overseer.first-look", "phase-s": "overseer.find-skills", "phase-b": "overseer.second-look"}


class AlreadyDone(Exception):
    """This was brought in before."""


def _ident(*parts: object) -> str:
    return hashlib.md5("|".join(map(str, parts)).encode(), usedforsecurity=False).hexdigest()


def _dollars(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


class _Import:
    """The rows being gathered, and what became of each source's."""

    def __init__(self, home: Path, before: datetime, sources: tuple[str, ...]) -> None:
        self.cache, self.before = names.home_cache_for(names.cache_root(), home), before
        self.ids = {name: shape.SOURCES.index(name) + 1 for name in sources}
        self.read: Counter[str] = Counter()
        self.added: Counter[str] = Counter()
        self.left: dict[str, Counter[str]] = {name: Counter() for name in sources}
        self.rows: list[db.Row] = []
        self.runs: dict[str, list[tuple[job_days._Run, str]]] = {}
        self._spans: dict[str, tuple[job_days._Spans, dict[int, str]]] = {}
        self.totals: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.phases: dict[object, str] = {}

    # ------------------------------------------------------- the sources

    def lines(self, source: str, name: str) -> Iterator[dict[str, Any]]:
        """Each object of a journal, whatever of it can be read."""
        try:
            text = (self.cache / name).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return
        for line in filter(str.strip, text.split("\n")):
            self.read[source] += 1
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            if isinstance(row, dict):
                yield row
            else:
                self.left[source]["unreadable"] += 1

    def later(self, source: str, at: datetime | None) -> bool:
        """Whether a row is not to be taken for when it ended."""
        if at is not None and at < self.before:
            return False
        self.left[source]["unreadable" if at is None else "after"] += 1
        return True

    def overseers(self, rows: Iterable[dict[str, Any]]) -> None:
        """Learn which step of the weekly check each session was."""
        for row in rows:
            said = row.get("session")
            if isinstance(said, dict):
                self.phases[said.get("session_id")] = _PHASES.get(str(said.get("phase")), "unknown")

    # ---------------------------------------------------------- the rows

    def run(self, source: str, job: str, run: job_days._Run, starter: str, *, own_id: str | None = None) -> str | None:
        if self.later(source, run.at):
            return None
        start = run.start or run.at
        assert start is not None
        ended = run.end if run.state != job_days.UNFINISHED or run.end else None
        ident = _ident("run", job, db.stamp(start), own_id or run.id)
        self.rows.append(("runs", {
            "id": ident, "job": job, "own_id": own_id or run.id, "started_by": starter,
            "work_date": start.astimezone().date().isoformat(), "started_at": db.stamp(start),
            "ended_at": db.stamp(ended) if ended else None, "ending": _ENDINGS[run.state] if ended else None,
            "import_id": self.ids[source]}))
        self.runs.setdefault(job, []).append((run, ident))
        self.added[source] += 1
        return ident

    def during(self, job: str, at: datetime) -> str | None:
        """The run of *job* that was going on at *at*."""
        if job not in self._spans:
            runs = self.runs.get(job, [])
            self._spans[job] = job_days._Spans([r for r, _ in runs]), {id(r): ident for r, ident in runs}
        spans, idents = self._spans[job]
        held = spans.holding(at)
        return idents[id(held)] if held else None

    def named(self, job: str, own_id: object) -> str | None:
        """The last attempt at the run of *job* with this id of its own."""
        return next((ident for run, ident in reversed(self.runs.get(job, [])) if own_id and run.id == own_id), None)

    def call(self, source: str, step: str, end: datetime, *, key: object, cost: float | None, run_id: str | None = None,
             job: str | None = None, start: datetime | None = None, secs: object = None, payer: str = "unknown", attempt: object = 1,
             request: object = None, asked: object = None, answered: Iterable[str] = (), ok: bool = True, failure: str | None = None,
             tokens: dict[str, int | None] | None = None, whole: bool = False, models: list[dict[str, Any]] | None = None,
             **more: Any) -> None:
        """One session. *tokens* are those of all its models together; *whole*:
        nothing is missing from them. *models*: what each used, where known."""
        job = job or STEPS[step].job
        took = float(secs) if isinstance(secs, (int, float)) else None
        begin = start or (end - timedelta(seconds=took) if took is not None else end)
        run_id = run_id or self.during(job, end)
        if run_id is None and job in _ALONE:
            alone = job_days._Run(job_days.RAN if ok else job_days.FAILED, begin, end)
            run_id = self.run(source, job, alone, "unknown", own_id=None)
            self.added[source] -= 1  # the row it came from is counted below
        if models is None:
            usd, listed = record.estimated(asked if isinstance(asked, str) else None, tokens, turns=1) if whole and tokens else (None, None)
            first = {**(tokens or {}), "estimated_usd": usd, "price_list": listed}
            models = [{"model": name, **(first if slot == 0 else {})}
                      for slot, name in enumerate(list(answered) or ([asked] if tokens else []))]
        guesses = [m["estimated_usd"] for m in models if m.get("estimated_usd") is not None]
        if run_id is None:
            if cost is None and not tokens:
                self.left[source]["nothing-known"] += 1
                return
            self.total(source, job, step, payer, end.astimezone().replace(hour=0, minute=0, second=0, microsecond=0),
                       timedelta(days=1), cost, (tokens or {}).get("input_tokens"), sum(guesses) if guesses else None)
            return
        ident = _ident("call", source, key)
        self.rows.append(("calls", {
            "id": ident, "run_id": run_id, "job": job, "step": step, "kind": "session",
            "request_id": _ident("request", source, request if request is not None else key), "attempt": attempt, "model_asked": asked,
            "payer": payer, "started_at": db.stamp(begin), "ended_at": db.stamp(end),
            "duration_ms": round(took * 1000) if took is not None else None, "ending": "answered" if ok else "failed",
            "failure": failure, "resumed": False, "reported_usd": cost, "cost_known": "none" if cost is None else "complete",
            "tokens_known": "none" if not tokens else "complete" if whole else "partial", "usage_from": "journal", "covers": 1,
            "import_id": self.ids[source], **more}))
        self.rows += [("call_models", {"call_id": ident, "slot": slot, "role": "answer", **m}) for slot, m in enumerate(models)]
        self.added[source] += 1

    def total(self, source: str, job: str, step: str, payer: str, start: datetime, length: timedelta, usd: float | None,
              tokens: int | None, estimate: float | None = None, *, calls: int | None = 1, end: datetime | None = None) -> None:
        """Add to what is known only as a sum."""
        here = self.totals.setdefault((source, job, step, payer, start), {
            "id": _ident("total", source, job, step, payer, start), "job": job, "step": step, "payer": payer,
            "period_start": db.stamp(start), "period_end": db.stamp(end or start + length), "reported_usd": None,
            "estimated_usd": None, "input_tokens": None, "covers": 0, "import_id": self.ids[source]})
        for name, more in (("reported_usd", usd), ("estimated_usd", estimate), ("input_tokens", tokens)):
            if more is not None:
                here[name] = (here[name] or 0) + more
        here["covers"] = None if calls is None or here["covers"] is None else here["covers"] + calls
        self.added[source] += 1

    # ------------------------------------------------------------ the end

    def finish(self, add: Any) -> dict[str, Any]:
        now = db.stamp()
        said = {}
        for source, number in self.ids.items():
            left = self.left[source]
            said[source] = {"read": self.read[source], "added": self.added[source], "left": dict(left)}
            add([("imports", {"id": number, "source": source, "imported_at": now, "before": db.stamp(self.before),
                              "rows_read": self.read[source], "rows_added": self.added[source], "rows_left": left.total(),
                              "left_because": left.most_common(1)[0][0] if left else None})])
        add(self.rows)
        add([("period_totals", row) for row in self.totals.values()])
        return said


# ------------------------------------------------------------- the journals


def _tokens(usage: object) -> dict[str, int | None] | None:
    counts = record._counts(usage) if isinstance(usage, dict) else None
    return counts if counts and any(v is not None for v in counts.values()) else None


def _runs(got: _Import) -> None:
    """Every run. A job with a journal of its own is taken from there; the
    background service's journal says which of them it started."""
    rows = list(got.lines("serve.journal", "serve.journal.jsonl"))
    host, _since = job_days._host_runs(rows)
    miner = [(row, run) for row in got.lines("miner.journal", "miner/journal.jsonl") for run in job_days._mine_runs([row])]
    for row, run in miner:
        run.id = row.get("run_id") if isinstance(row.get("run_id"), str) else None
    stewards = job_days._steward_runs(list(got.lines("steward.journal", "steward/journal.jsonl")))
    weekly = list(got.lines("overseer.journal", "overseer.journal"))
    got.overseers(weekly)
    overseers = job_days._overseer_runs(weekly)
    by_hand = [job_days._Run({"failed": job_days.FAILED, "held": job_days.HELD}.get(str(row.get("status")), job_days.RAN),
                             chrono.to_dt(row.get("at")), chrono.to_dt(row.get("finished_at")))
               for row in got.lines("occasions.runs", "occasions/runs.jsonl") if row.get("by_hand")]
    own = {"mine": ("miner.journal", [run for _row, run in miner]), "steward": ("steward.journal", stewards),
           "overseer": ("overseer.journal", overseers)}
    for job, runs in host.items():
        if job not in own:
            for run in runs:
                got.run("serve.journal", job, run, "host")
    for job, (source, runs) in own.items():
        seen, said = job_days._Spans(host.get(job, [])), set()
        for run in runs:
            by = seen.holding(run.at)
            said.add(id(by))
            got.run(source, job, run, "host" if by else "unknown")
        for run in host.get(job, []):  # one the job itself wrote nothing of
            if id(run) in said:
                got.left["serve.journal"]["said-elsewhere"] += 1
            else:
                got.run("serve.journal", job, run, "host")
    for run in by_hand:
        got.run("occasions.runs", "occasions", run, "person")


def _calls(got: _Import) -> None:
    from ..portrait.call import tag_for

    def answered(row: dict[str, Any]) -> list[str]:
        said = row.get("models")
        names_ = said.get("answered") if isinstance(said, dict) else None
        return [n for n in names_ if isinstance(n, str)] if isinstance(names_, list) else []

    for n, row in enumerate(got.lines("titles.journal", "lesson-titles/journal.jsonl")):
        if got.later("titles.journal", at := chrono.to_dt(row.get("at"))):
            continue
        assert at is not None
        outcome, ident = row.get("outcome"), str(row.get("id") or "")
        got.call("titles.journal", "titles.lesson" if ident.startswith("lrn-") else "titles.report", at, key=n,
                 cost=_dollars(row.get("cost_usd")), secs=row.get("duration_secs"), payer="plan", asked=row.get("model"),
                 answered=answered(row), ok=outcome in ("valid", "invalid-title"), items=1,
                 usable=outcome == "valid" if outcome in ("valid", "invalid-title") else None)
    for n, row in enumerate(got.lines("portrait.journal", "portrait/journal.jsonl")):
        if got.later("portrait.journal", at := chrono.to_dt(row.get("at"))):
            continue
        assert at is not None
        tag = tag_for(str(row.get("name") or ""))
        got.call("portrait.journal", tag.step if tag.step in STEPS else "unknown", at, key=n, cost=_dollars(row.get("cost_usd")),
                 job=None if tag.step in STEPS else "user-model", secs=row.get("duration_secs"), payer="plan", asked=row.get("model"),
                 answered=answered(row), ok=row.get("ok") is True)
    for n, row in enumerate(got.lines("occasions.journal", "occasions/journal.jsonl")):
        if got.later("occasions.journal", at := chrono.to_dt(row.get("at"))):
            continue
        assert at is not None
        step = {"reader": "occasions.read", "checker": "occasions.check", "search": "occasions.search"}.get(str(row.get("job")))
        if step is None:
            got.left["occasions.journal"]["unreadable"] += 1
            continue
        got.call("occasions.journal", step, at, key=n, cost=_dollars(row.get("cost_usd")), secs=row.get("duration_secs"),
                 payer={"api": "api-key", "plan": "plan", "subscription": "plan"}.get(str(row.get("route")), "unknown"),
                 asked=row.get("model"), ok=row.get("ok") is True, tokens=_tokens(row.get("usage")), whole=True)
    for n, row in enumerate(got.lines("summaries.journal", "summaries/journal.jsonl")):
        if got.later("summaries.journal", at := chrono.to_dt(row.get("at"))):
            continue
        assert at is not None
        got.call("summaries.journal", "summaries.write", at, key=n, cost=_dollars(row.get("cost_usd")), payer="plan",
                 secs=row.get("duration_secs"), asked=row.get("model"), items=1, usable=row.get("outcome") == "saved",
                 ok=row.get("outcome") in ("saved", "not-saved", "empty", "secret"))


def _mined(got: _Import) -> None:
    for file in sorted(got.cache.glob("miner/runs/*/run.json")):
        got.read["miner.runs"] += 1
        try:
            run = json.loads(file.read_text(encoding="utf-8"))
            own, start, end = run["run_id"], chrono.to_dt(run["started_at"]), chrono.to_dt(run["finished_at"])
            sessions = [s for s in run["sessions"] if s.get("cost_usd") is not None or s.get("claude_session_id")]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            got.left["miner.runs"]["unreadable"] += 1
            continue
        if got.later("miner.runs", end):
            continue
        assert end is not None
        if not sessions:
            got.left["miner.runs"]["no-call"] += 1
        for n, one in enumerate(sessions):
            tries = one.get("attempts")
            got.call("miner.runs", "mine.read-session", end, start=start, key=f"{own}|{n}", cost=_dollars(one.get("cost_usd")),
                     run_id=got.named("mine", own), secs=one.get("duration_secs"), asked=run.get("model"),
                     ok=one.get("failure_class") is None, tokens=_tokens(one.get("usage_session")), items=1, turns=one.get("turns"),
                     covers=tries if isinstance(tries, int) and tries > 0 else 1, claude_session_id=one.get("claude_session_id"),
                     tool_denials=one.get("charter_denials"), failure_class=one.get("failure_class"))
    for row in got.lines("miner.tasks", "miner/tasks-nights.jsonl"):
        at, cost = chrono.to_dt(row.get("ts")), _dollars(row.get("cost_usd"))
        if got.later("miner.tasks", at):
            continue
        assert at is not None
        if not cost:
            got.left["miner.tasks"]["no-call"] += 1
            continue
        got.total("miner.tasks", "mine", "mine.check-tasks", "unknown",
                  at.astimezone().replace(hour=0, minute=0, second=0, microsecond=0), timedelta(days=1), cost, None, calls=None)


def _logged(got: _Import) -> None:
    """The newest event logs of each kind: one session each, its cost in the
    first line. The file's own time is when it ended."""
    phases = got.phases
    for file in sorted(got.cache.glob("*.tool-events.*.jsonl")):
        got.read["event-logs"] += 1
        try:
            with file.open(encoding="utf-8") as stream:
                row = json.loads(stream.readline())
            at, surface = datetime.fromtimestamp(file.stat().st_mtime, timezone.utc), row["surface"]
            path = (row.get("transcript") or {}).get("path")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            got.left["event-logs"]["unreadable"] += 1
            continue
        if got.later("event-logs", at):
            continue
        group = path.split("/")[2] if isinstance(path, str) and path.count("/") >= 3 else None
        session, resumable = row.get("session_id"), False
        job = "overseer" if surface == "overseer" else None
        if surface == "ask":
            step, resumable = "login.check" if group == "check-login" else "ask.answer", True
        elif surface == "overseer":
            step = phases.get(session, "unknown")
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
        seen = [m for kind, m in row.get("model_observations") or () if kind == "assistant" and isinstance(m, str) and m != "<synthetic>"]
        got.call("event-logs", step, at, key=file.name, job=job, asked=None, answered=list(dict.fromkeys(seen)),
                 run_id=got.named(job or STEPS[step].job, group), cost=None if resumable else cost,
                 session_total_usd=cost, ok=row.get("failure") is None, failure=row.get("failure"), failure_class=row.get("failure_class"),
                 claude_session_id=session, turns=row.get("turns"), tokens=_tokens(row.get("usage_session")))


def _embedded(got: _Import, base: Any) -> None:
    """Each month's tally of embedded tokens, less what was recorded live."""
    file = got.cache / "occasions" / "embedding-spend.json"
    if not file.exists():
        return
    from ..occasions import spend

    try:
        months = json.loads(file.read_text(encoding="utf-8"))
        pairs = [(datetime.strptime(m, "%Y-%m").replace(tzinfo=timezone.utc), n) for m, n in months.items() if type(n) is int]
    except (OSError, ValueError, AttributeError, TypeError):
        got.read["occasions.embedding"] += 1
        got.left["occasions.embedding"]["unreadable"] += 1
        return
    for start, tokens in pairs:
        got.read["occasions.embedding"] += 1
        after = (start + timedelta(days=32)).replace(day=1)
        live = base.execute("SELECT coalesce(sum(m.input_tokens), 0) FROM calls c JOIN call_models m ON m.call_id = c.id WHERE "
                            "c.step = 'occasions.embed' AND c.started_at >= ? AND c.started_at < ?", (db.stamp(start), db.stamp(after))).fetchone()[0]
        if start >= got.before or tokens <= live:
            got.left["occasions.embedding"]["after"] += 1
            continue
        got.total("occasions.embedding", "occasions", "occasions.embed", "gemini", start, after - start, None, tokens - live,
                  (tokens - live) * spend._USD_PER_MILLION / 1_000_000, calls=None, end=min(after, got.before))


def _began(base: Any) -> datetime:
    began = chrono.to_dt(base.execute("SELECT min(applied_at) FROM schema_history").fetchone()[0])
    assert began is not None
    return began


def _once(base: Any, sources: tuple[str, ...]) -> None:
    done = {source for source, in base.execute("SELECT source FROM imports")}
    if done & set(sources):
        raise AlreadyDone


def from_journals(home: Path, *, really: bool = True) -> dict[str, Any]:
    """Bring in every journal: ``{source: {read, added, left}}``. Raises
    :class:`AlreadyDone` the second time; an error leaves nothing behind."""
    sources = tuple(s for s in shape.SOURCES if s != "session-copies")
    with db.filling(home, really=really) as (base, add):
        _once(base, sources)
        got = _Import(home, _began(base), sources)
        _runs(got)
        _calls(got)
        _mined(got)
        _logged(got)
        _embedded(got, base)
        return got.finish(add)


# -------------------------------------------------------- the session copies


def _copied(files: Iterable[Path]) -> tuple[dict[str, tuple[str, dict[str, Any]]], list[datetime]]:
    """The model and the counts of each message, the last word on it, and
    the times of the lines."""
    messages: dict[str, tuple[str, dict[str, Any]]] = {}
    times = []
    for file in files:
        for raw in transcript_lines.iter_file(file, errors="replace"):
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(line, dict):
                continue
            if (at := chrono.to_dt(line.get("timestamp"))) is not None:
                times.append(at)
            said = line.get("message") if line.get("type") == "assistant" else None
            if isinstance(said, dict) and isinstance(said.get("usage"), dict) and isinstance(said.get("id"), str) \
                    and isinstance(said.get("model"), str) and said["model"] != "<synthetic>":
                messages[said["id"]] = said["model"], said["usage"]
    return messages, times


def from_session_copies(home: Path, *, really: bool = True) -> dict[str, Any]:
    """The tokens of the steward's, worker's and overseer's kept sessions that
    are not in the database yet. After :func:`from_journals`, whose runs they
    belong to. No cost is known here, only an estimate from the tokens."""
    source = "session-copies"
    with db.filling(home, really=really) as (base, add):
        _once(base, (source,))
        got = _Import(home, _began(base), (source,))
        known = {s for s, in base.execute("SELECT claude_session_id FROM calls WHERE claude_session_id IS NOT NULL")}
        runs = {(job, own): ident for job, own, ident in base.execute(
            "SELECT job, own_id, id FROM runs WHERE own_id IS NOT NULL ORDER BY started_at")}
        for job, ident, start, end in base.execute("SELECT job, id, started_at, ended_at FROM runs WHERE ended_at IS NOT NULL"):
            got.runs.setdefault(job, []).append((job_days._Run(job_days.RAN, chrono.to_dt(start), chrono.to_dt(end)), ident))
        got.overseers(got.lines(source, "overseer.journal"))
        got.read.clear()
        got.left[source].clear()
        for surface, step in (("steward", "steward.decide"), ("worker", "worker.draft"), ("worker-repair", "worker.repair"),
                              ("overseer", "unknown")):
            job = "overseer" if surface == "overseer" else STEPS[step].job
            for file in sorted((got.cache / "sessions" / surface).glob("*/*.jsonl")):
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
                         run_id=runs.get((job, file.parent.name)) or got.during(job, end), secs=(end - min(times)).total_seconds(),
                         tokens={"input_tokens": sum(c["input_tokens"] or 0 for c in sums.values())}, claude_session_id=file.stem)
        return got.finish(add)
