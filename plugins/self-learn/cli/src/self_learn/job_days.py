"""What each of the service's jobs did on each local day (the ``job-days``
read, 02 §3a.10b), and the one field every job's records share for it: which
model answered (:func:`models`).

A day's answer is put together from what the jobs already leave behind, each
source read once:

- the host's journal of finished jobs (``serve.journal.jsonl``): that a job
  ran, when, and what it said at the end. The only source for the premise
  check, the maintenance job and the host policy;
- the jobs' own journals in the cache: counts, and why a run failed;
- the steward's and the overseer's committed run records (``cases/runs/``):
  they go back furthest, and hold what the steward decided.

The journals are cache files: some are trimmed, all can be deleted. So a day
nothing is known of is ``no-record``, never "did not run", and ``earliest``
says from which day on the sources say anything about a job.

A run belongs to the local day it finished, or, when it never finished, the
day it began. Dry runs and previews are left out. Nothing here quotes a
transcript, a lesson, an exception or a model's failure output: a reason is a
short category, or a sentence self-learn's own code wrote whole.
"""

from __future__ import annotations

import io
import json
import re
import sys
import tarfile
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .primitives import chrono

#: The jobs, by the names the host's journal gives them, in a night's order.
JOBS = ("mine", "worker", "hosts", "premises", "maintenance", "user-model", "occasions", "steward", "overseer", "titles")

#: What a day, or one run, came to.
RAN, FAILED, UNFINISHED = "ran", "failed", "unfinished"
HELD, SKIPPED, NO_RECORD = "held", "skipped", "no-record"
#: The states of a run that started its work.
_TRIED = frozenset({RAN, FAILED, UNFINISHED})

#: A job started with nothing to do, switched off, or already running.
_SKIPS = frozenset({"idle", "disabled", "busy", "too-soon"})
#: Endings of the steward and the overseer that `attention._JOB_FAILURES` does
#: not name; "refused" is a run none of whose decisions was carried out.
_RUN_FAILURES = frozenset({"refused", "timed-out", "closed", "week-closed", "runaway"})
#: The overseer journals each step of a run; these rows are how one ended.
_OVERSEER_ENDS = _RUN_FAILURES | {
    "applied", "partial", "a-incomplete", "failed", "stopped", "disabled", "held-week-done",
    "held-environment", "due-check-error",
}

#: The mine's reasons that its code writes whole, by how they open. Its other
#: rows can hold an exception's text.
_MINE_REASONS = ("every model call failed", "could not save the checked answers", "sender evidence is incomplete")

#: The You page's job, by the names its calls carry in the journal. The other
#: names there (`talk-`, `discuss-`, `outcomes-`) are conversations.
_LEARNING_CALLS = ("read-", "guess-", "compare-", "distil-", "case-", "links-", "findings-")

#: What Claude Code writes in place of a model on a message it made itself.
_NOT_A_MODEL = "<synthetic>"


# ------------------------------------------------- which model answered


def models(asked: str, *outcomes: Any) -> dict[str, Any]:
    """The field a row about a model call gains: ``{"models": {asked,
    answered}}``, ``answered`` being the distinct ids the replies named, in
    the order seen. Empty when no reply named one."""
    answered = list(dict.fromkeys(
        name for outcome in outcomes for name in getattr(outcome, "assistant_models", None) or ()
        if isinstance(name, str) and name and name != _NOT_A_MODEL
    ))
    return {"models": {"asked": asked, "answered": answered}} if answered else {}


# ------------------------------------------------------------------ runs


@dataclass
class _Run:
    state: str
    start: datetime | None
    end: datetime | None = None
    reason: str | None = None
    #: the job's own id of the run, when it has one
    id: str | None = None
    #: counts, named as the answer names them; one nobody recorded is absent
    counts: dict[str, int] = field(default_factory=dict)
    decided: dict[str, int] | None = None
    models: list[dict] = field(default_factory=list)
    #: the last sign of a run neither whose start nor whose end is known
    seen: datetime | None = None
    #: it took up again what an earlier attempt at the same run left
    resumed: bool = False
    #: calls made outside the host, in nobody knows how many passes
    loose: bool = False

    @property
    def at(self) -> datetime | None:
        return self.end or self.start or self.seen

    @property
    def day(self) -> str | None:
        return _day(self.at)

    def add(self, name: str, value: object) -> None:
        if isinstance(value, int) and not isinstance(value, bool):
            self.counts[name] = self.counts.get(name, 0) + value

    def fail(self, reason: str | None) -> None:
        self.state, self.reason = FAILED, reason

    def answered(self, row: dict) -> None:
        """Keep the row's ``models``, one entry per model asked for."""
        value = row.get("models")
        if not isinstance(value, dict) or not isinstance(value.get("answered"), list):
            return
        _merge_models(self.models, [value])


def _merge_models(into: list[dict], more: Iterable[dict]) -> None:
    for value in more:
        kept = next((m for m in into if m["asked"] == value.get("asked")), None)
        if kept is None:
            kept = {"asked": value.get("asked"), "answered": []}
            into.append(kept)
        kept["answered"] += [m for m in value["answered"] if m not in kept["answered"]]


def _day(at: datetime | None) -> str | None:
    return at.astimezone().date().isoformat() if at else None


def _epoch(value: object) -> datetime | None:
    return datetime.fromtimestamp(value, timezone.utc) if isinstance(value, (int, float)) else None


def _word(value: object) -> str | None:
    """*value* when it is one of the code's own words, never a sentence."""
    return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,40}", value) else None


def _raised(status: str, text: object) -> str:
    """*status* with the type of the exception that *text* opens with, and
    nothing of its message."""
    kind = re.match(r"[A-Za-z_]\w*(?=:)", str(text or ""))
    return f"{status} ({kind[0]})" if kind else status


def _hold(cause: object) -> str:
    """Why the model could not be called: the step that mends it, in the
    code's own words, never the message the call failed with."""
    from .invocation import failure_class

    fix = failure_class.hold_fix(cause if isinstance(cause, str) else None)
    return "the model could not be called" + (f": {fix}" if fix else "")


def _reason(job: str, row: dict, word: str | None) -> str | None:
    """Why a run ended as *word* says. A journal's own sentence is passed on
    only from the writers known to write it whole."""
    status, reason = row.get("status"), row.get("reason")
    if status == "crashed":
        return _raised("crashed", row.get("error"))
    if status == "due-check-error":
        return _raised("due check failed", reason)
    if status == "held-environment":
        return _hold(row.get("cause"))
    if job in ("user-model", "occasions") and isinstance(reason, str):
        return reason  # `serve._run_user_model_job`, `occasions.job._ending`: our own sentences
    if job == "mine" and isinstance(reason, str):
        if reason.startswith(_MINE_REASONS):
            return reason.split(" (", 1)[0]
        return "crashed" if reason.startswith("crashed:") else word
    if word is None:
        return None
    phase, kind = _word(row.get("phase")), _word(row.get("failure_class") or row.get("failure"))
    return (f"phase {phase} " if phase else "") + word + (f" ({kind})" if kind else "")


def _state(status: object, ok: object = True) -> str:
    """What a job's own word for how it ended comes to."""
    from . import attention

    word = str(status or "")
    if ok is False:
        return FAILED
    if word.startswith("held") or word == "due-check-error":
        return HELD  # the job never started: something outside it must change first
    if word in _SKIPS:
        return SKIPPED
    if word in attention._JOB_FAILURES or word in _RUN_FAILURES:
        return FAILED
    if word == "partial":
        return UNFINISHED
    return RAN


def _ended(job: str, row: dict, start: datetime | None, end: datetime | None, *, ok: object = True,
           word: object = None) -> _Run:
    word = word if word is not None else row.get("status")
    state = _state(word, ok)
    return _Run(state, start, end, None if state == RAN else _reason(job, row, _word(word)))


# --------------------------------------------------------- the host's journal


def _host_runs(rows: list[dict]) -> tuple[dict[str, list[_Run]], str | None]:
    """The runs the host finished, by job, and the first day it says so of."""
    runs: dict[str, list[_Run]] = {}
    crashes: dict[str, tuple[datetime | None, dict]] = {}
    since: str | None = None

    def alone(job: str) -> None:
        # From before the host journalled each finished job, or cut off there.
        at, row = crashes.pop(job)
        runs.setdefault(job, []).append(_ended(job, row, None, at, ok=False))

    for row in rows:
        job = row.get("job")
        if job not in JOBS:
            continue
        if row.get("status") == "crashed":
            if job in crashes:
                alone(job)
            crashes[job] = chrono.to_dt(row.get("at")), row
        elif row.get("status") == "job-finished":
            start, end = _epoch(row.get("started_at")), _epoch(row.get("finished_at"))
            # The host writes a crash and, right after it, the finished row.
            crash = crashes.get(job)
            if crash and not (row.get("ok") is False and _within(crash[0], start, end)):
                alone(job)
            crashes.pop(job, None)
            why = crash[1] if crash and row.get("ok") is False else row
            run = _ended(job, why, start, end, ok=row.get("ok"), word=row.get("result") or "")
            runs.setdefault(job, []).append(run)
            if run.day:
                since = min(since or run.day, run.day)
    for job in list(crashes):
        alone(job)
    return runs, since


#: The journals' clocks stop at whole seconds, and a crash is written just
#: after the job's last instant is taken.
_BEFORE, _AFTER = timedelta(seconds=1), timedelta(seconds=3)
#: No attempt lasts this long: an older one without an end was cut off, and a
#: later crash is not its own.
_LONGEST = timedelta(days=1)


def _within(at: datetime | None, start: datetime | None, end: datetime | None) -> bool:
    return bool(at and start and end and start - _BEFORE <= at <= end + _AFTER)


class _Spans:
    """Which of the host's runs an instant falls in. The host runs one job
    at a time, so at most one of a job's runs holds it."""

    def __init__(self, runs: list[_Run]) -> None:
        self.runs = sorted((r for r in runs if r.start and r.end), key=lambda r: r.start)  # type: ignore[arg-type,return-value]
        self.starts = [r.start - _BEFORE for r in self.runs if r.start]

    def holding(self, at: datetime | None) -> _Run | None:
        index = bisect_right(self.starts, at) - 1 if at else -1
        run = self.runs[index] if index >= 0 else None
        return run if run and _within(at, run.start, run.end) else None


def _join(host: list[_Run], own: list[_Run]) -> list[_Run]:
    """One list of the runs the host saw and the runs the job itself wrote
    down. The job's own account says more and wins; the host's adds the exact
    times, a crash the job could not write, and the runs only it saw."""
    spans = _Spans(host)
    inside: dict[int, list[_Run]] = {}
    for run in own:
        seen = spans.holding(run.at)
        if seen:
            inside.setdefault(id(seen), []).append(run)
    out = list(own)
    for seen in host:
        mine = inside.get(id(seen))
        if not mine:
            out.append(seen)
            continue
        if len(mine) == 1:
            mine[0].start, mine[0].end = seen.start, seen.end
        if seen.state == FAILED and not any(r.state == FAILED for r in mine):
            mine[-1].fail(seen.reason)
    return out


# ------------------------------------------------------ the jobs' own journals


def _mine_runs(rows: list[dict]) -> list[_Run]:
    out = []
    for row in rows:
        start, secs = chrono.to_dt(row.get("ts")), row.get("duration_secs")
        if row.get("dry_run") or not start or not row.get("status"):
            continue
        run = _ended("mine", row, start, start + timedelta(seconds=secs) if isinstance(secs, (int, float)) else None)
        run.add("sessions", row.get("sessions_called", row.get("sessions_scanned")))
        run.add("new_lessons", row.get("landed"))
        run.add("seen_again", row.get("recurrences"))
        run.answered(row)
        out.append(run)
    return out


def _steward_runs(rows: list[dict]) -> list[_Run]:
    """One run per attempt at a steward run: an ``attempt-start`` row, then
    the one row that counts what it decided."""
    out: list[_Run] = []
    going: dict[object, _Run] = {}
    for row in rows:
        status, at, ident = row.get("status"), chrono.to_dt(row.get("ts")), row.get("run_id")
        if row.get("dry_run") or not at:
            continue
        if status == "attempt-start":
            run = _Run(UNFINISHED, at, id=ident)
            going = {ident: run}  # one at a time: an earlier one still open was cut off
            out.append(run)
        elif "decided" in row:
            run = going.pop(ident, None)
            if run is None:
                out.append(run := _Run(UNFINISHED, None, id=ident))
            run.end = at
            run.answered(row)
            left = row.get("unfinished")
            if status == "stopped":
                run.fail("stopped")
            elif row.get("held") and not row["decided"]:
                run.state, run.reason = HELD, _hold(row["held"])
            elif left or row.get("close_out_error") or row.get("stopped"):
                run.reason = _hold(row["held"]) if row.get("held") else (
                    "the ledger refused a decision for now" if row.get("ledger_held") else None)
            elif status == "refused":
                run.fail("refused")
            else:
                run.state = RAN
            run.add("calls", row.get("calls"))
            run.add("failed_calls", row.get("failed_calls"))
            if isinstance(left, list):
                run.add("unfinished", len(left))
        elif status == "crashed":
            run = next((r for r in going.values() if r.start and at - r.start < _LONGEST), None)
            if run is None:
                out.append(run := _Run(FAILED, None))
            run.end = at
            run.fail(_reason("steward", row, None))
            going = {}
        elif ident is None and status in ("idle", "disabled", "stopped", "due-check-error"):
            out.append(_ended("steward", row, at, at))
    return out


def _overseer_runs(rows: list[dict]) -> list[_Run]:
    """One run per attempt: from an ``attempt-start`` row to the last row
    that says how it ended. The rows of a resumed run carry the resumed
    run's id, which its ``attempt-start`` names in ``resume``. The journal
    drops its oldest rows, so an attempt can be known by its later rows
    alone: then its start and how many calls it made are not."""
    out: list[_Run] = []
    attempts: dict[object, _Run] = {}
    last: _Run | None = None
    for row in rows:
        status, at = str(row.get("status") or ""), chrono.to_dt(row.get("at"))
        ident = row.get("resume") or row.get("run")
        if row.get("dry_run") or not at:
            continue
        starts = status in ("attempt-start", "close-out-attempt")
        called = status.endswith("-returned") or status == "transient-retry"
        if status == "crashed":
            if last is None or last.end and last.state != FAILED or last.start and at - last.start >= _LONGEST:
                out.append(last := _Run(FAILED, None))
            last.end = at
            last.fail(last.reason if last.state == FAILED and last.reason else _reason("overseer", row, None))
            continue
        if not starts and status not in _OVERSEER_ENDS and not (called and ident):
            continue
        # A due check that failed belongs to no run: each such row stands alone.
        run = attempts.get(ident) if ident else None
        if starts or run is None:
            run = _Run(UNFINISHED, at if starts else None, id=ident, resumed=bool(row.get("resume")),
                       counts={"calls": 0, "failed_calls": 0} if starts else {})
            out.append(run)
            last = run
            if ident:
                attempts[ident] = run
        run.seen = at
        if called:
            if run.start:
                run.add("calls", 1)
                run.add("failed_calls", int(row.get("ok") is not True))
            run.answered(row)
        elif not starts:
            ended = _ended("overseer", row, at, at)
            # A closing row often only repeats the word: keep what was said.
            if ended.reason == status and run.reason:
                ended.reason = run.reason
            run.state, run.end = ended.state, at
            run.reason = ended.reason if ended.state != RAN else None
    return out


def _add_calls(job: str, runs: list[_Run], rows: list[dict]) -> None:
    """The model calls of the title job, of the You page's learning job and of
    the occasions job, counted into the run they were made in. Calls outside
    every run the host saw were made by hand (``title backfill``, ``user-model
    learn``, ``occasions read``): they are kept by the day, and how many passes
    they were is not known. A title pass whose every call failed failed, though
    the host saw it return; the others say themselves how they ended."""
    spans = _Spans(runs)
    loose: dict[str, _Run] = {}
    wrong: dict[int, str] = {}
    for row in rows:
        at = chrono.to_dt(row.get("at"))
        if not at or job == "user-model" and not str(row.get("name") or "").startswith(_LEARNING_CALLS):
            continue
        run = spans.holding(at)
        if run is None:
            run = loose.get(str(_day(at)))
            if run is None:
                loose[str(_day(at))] = run = _Run(RAN, None, loose=True)
                runs.append(run)
            run.end = at
        good = row.get("ok") is True or row.get("outcome") == "valid"
        run.add("calls", 1)
        run.add("failed_calls", int(not good))
        run.answered(row)
        if not good:
            wrong[id(run)] = _word(row.get("outcome")) or "failed"
    for run in runs if job == "titles" else ():
        if run.state == RAN and id(run) in wrong and run.counts["calls"] == run.counts["failed_calls"]:
            run.fail(wrong[id(run)])


def _add_proposals(runs: list[_Run], rows: list[dict]) -> None:
    """The proposals each worker run left for review. The worker writes this
    row only when it has some, so without one the count is not known."""
    spans = _Spans(runs)
    for row in rows:
        at, ids = chrono.to_dt(row.get("ts")), row.get("record_ids")
        if row.get("event") != "proposals" or not at or not isinstance(ids, list):
            continue
        run = spans.holding(at)
        if run is None:
            runs.append(run := _Run(RAN, None, at))
        run.add("proposals", len(ids))


# ------------------------------------------------ the committed run records


def _run_records(home: Path) -> tuple[dict[str, list[dict]], list[str]]:
    """Every committed run record by who ran, and the names of those that do
    not read: all from the one tree HEAD names now, so neither an edit nobody
    committed nor a commit landing meanwhile can mix in."""
    from . import gitops

    records: dict[str, list[dict]] = {"steward": [], "overseer": []}
    unreadable: list[str] = []
    tree = gitops._git(home, "rev-parse", "--verify", "-q", "HEAD:cases/runs")
    if tree.returncode == 1:
        return records, unreadable  # no run was ever committed
    if tree.returncode:
        raise gitops.GitOpsError(f"the committed run records could not be read: git exited {tree.returncode}")
    packed = gitops._git_bytes(home, "archive", "--format=tar", tree.stdout.strip())
    with tarfile.open(fileobj=io.BytesIO(packed)) as files:
        for item in files:
            name = item.name.removesuffix(".json")
            body = files.extractfile(item) if item.isfile() and "/" not in name and name != item.name else None
            if body is None:
                continue
            try:
                data = json.loads(body.read())
            except ValueError:
                data = None
            if not isinstance(data, dict) or data.get("run_id", name) != name:
                unreadable.append(name)
            elif data.get("actor") in records:
                records[data["actor"]].append({**data, "run_id": name})
    return records, unreadable


def _outcomes(record: dict) -> dict[str, int] | None:
    """The run's cases by outcome group, as ``nightly-week`` counts them, but
    from the run record alone: it holds the text of each case it wrote."""
    from . import attention_packet, series

    cases = record.get("cases")
    if not isinstance(cases, dict):
        return None
    counts = dict.fromkeys([*series.OUTCOME_GROUPS, attention_packet.REFUSED_GROUP, "unknown"], 0)
    for case_id, recipe in cases.items():
        if not str(case_id).startswith("case-"):
            continue
        verb = series._FM_RE["outcome"].search(str(recipe.get("case") or "")) if isinstance(recipe, dict) else None
        counts[attention_packet.REFUSED_GROUP if attention_packet._not_done(recipe)
               else series._GROUP_OF.get(verb[1] if verb else "", "unknown")] += 1
    return counts


def _recorded_calls(run: _Run, record: dict, *, count: bool) -> None:
    """The steward's model calls, from the attempts its run record keeps,
    counted only where the journal has not counted them."""
    for packet in record.get("packets") or []:
        for attempt in packet.get("attempts") or [] if isinstance(packet, dict) else []:
            for call in (attempt.get("transient_retry"), attempt) if isinstance(attempt, dict) else ():
                if isinstance(call, dict):
                    run.answered(call)
                    if count:
                        run.add("calls", 1)
                        run.add("failed_calls", int(call.get("failure") is not None))


def _nothing_applied(record: dict) -> bool:
    """Whether a completed overseer run carried out nothing and was refused
    something: what its journal calls ``refused``, from the record alone."""
    recipes = record.get("cases")
    rows = [*(record.get("maintenance") or []), *(
        row for recipe in (recipes.values() if isinstance(recipes, dict) else ()) if isinstance(recipe, dict)
        for row in recipe.get("dispositions") or [])]
    states = {row.get("state") for row in rows if isinstance(row, dict)}
    return "refused" in states and "applied" not in states


def _add_record(job: str, runs: list[_Run], record: dict) -> None:
    """Put one committed run record beside what the journal says of the same
    run: the journal has each attempt's times and reason, the record how the
    run ended and what it decided, also where the journal is gone. The record
    does not date its model calls, so they are used only where one day is
    the only one they can belong to.

    The record's `last_attempt_at` is a start too, the first attempt's own (the
    steward's: of its latest batch), so by itself it is no sign of a second
    attempt. One is inferred when it lies after the end the journal shows, or
    so long after the run began that the host can have tried again."""
    from . import miner

    ident = record["run_id"]
    began = chrono.to_dt(record.get("started_at") or record.get("started"))
    resumed = chrono.to_dt(record.get("last_attempt_at")) or began
    again = bool(began and resumed and resumed - began >= timedelta(seconds=miner.ATTEMPT_COOLDOWN_SECS))
    word = record.get("outcome")
    if job == "steward":
        end = chrono.to_dt(record.get("completed_at"))
        state = UNFINISHED if end is None else FAILED if word == "refused" else RAN
    else:
        end = None  # the overseer's record has no time of completion
        state = {"complete": RAN, "closed": FAILED}.get(str(record.get("status")), UNFINISHED)
        if state == RAN and _nothing_applied(record):
            state, word = FAILED, "refused"

    def opened(run: _Run) -> bool:
        """Whether the journal's *run* is the attempt that opened the run."""
        if run.resumed or not began or not run.at:
            return False
        if run.start:
            return _day(began) in (_day(run.start), run.day)
        # Only its last rows are left: the earlier start is its own, unless
        # the run was taken up again in between.
        return run.at - began < _LONGEST and (not again or resumed is None or run.at < resumed)

    own = [r for r in runs if r.id == ident]
    first = next(filter(opened, own), None)
    if began and first is None and (own or again):
        # The journal does not have the attempt that opened the run.
        runs.append(first := _Run(UNFINISHED, began, id=ident))
    run = own[-1] if own else None
    if run and run.end and resumed and resumed > run.end:
        run = None  # nor the one that took it up again after that
    if run is None:
        runs.append(run := _Run(state, resumed if own or again else began or resumed, end, id=ident))
        if state == UNFINISHED and isinstance(record.get("unfinished"), list):
            run.add("unfinished", len(record["unfinished"]))
    elif state == FAILED or state == RAN and run.state == UNFINISHED:
        run.reason = run.reason if run.state == state else None
        run.state, run.end = state, run.end or end
    if run.state == FAILED and run.reason is None:
        run.reason = _word(word) or "closed"
    if job == "overseer":
        # Its calls are all the first attempt's: taking a run up again makes none.
        caller = first or run
        if "calls" not in caller.counts:
            caller.add("calls", record.get("model_calls"))
    else:
        if not again or _day(began) == _day(resumed):
            _recorded_calls(run, record, count=not own)
        if end:
            run.decided = _outcomes(record)


# --------------------------------------------------------------------- days


def _iso(at: datetime | None) -> str | None:
    return chrono.now_iso(at.astimezone(timezone.utc)) if at else None


def _cell(runs: list[_Run]) -> dict[str, Any]:
    """One job's day. The last run that started its work says how the day
    ended, and ``failed_runs`` that an earlier one did not; a hold counts
    only on a day without such a run, a skip only when there was no hold."""
    if not runs:
        return {"state": NO_RECORD}
    runs = sorted(runs, key=lambda r: r.at or datetime.min.replace(tzinfo=timezone.utc))
    tried = [r for r in runs if r.state in _TRIED]
    shown = tried or [r for r in runs if r.state == HELD] or runs
    last = shown[-1]
    spans = [(r.end - r.start).total_seconds() if r.start and r.end else None for r in shown]
    known = [s for s in spans if s is not None]
    counted = not any(r.loose for r in shown)
    cell: dict[str, Any] = {
        "state": last.state, "runs": len(tried) if counted else None,
        "failed_runs": sum(r.state == FAILED for r in tried) if counted else None,
        "started_at": _iso(shown[0].start), "finished_at": _iso(last.end),
        "secs": round(sum(known), 1) if len(known) == len(spans) else None, "reason": last.reason,
    }
    counts: Counter[str] = Counter()
    still_open: dict[object, int] = {}
    decided: Counter[str] = Counter()
    answered: list[dict] = []
    for run in shown:
        for name, value in run.counts.items():
            if name == "unfinished":
                still_open[run.id] = value  # a later attempt at the same run says it anew
            else:
                counts[name] += value
        decided.update(run.decided or {})
        _merge_models(answered, run.models)
    cell.update(counts)
    if still_open:
        cell["unfinished"] = sum(still_open.values())
    if any(r.decided is not None for r in shown):
        cell["decided"] = dict(decided)
    if answered:
        cell["models"] = answered
    return cell


def job_days(home: Path, start: date, end: date) -> dict[str, Any]:
    """``{from, to, earliest, days, unreadable_runs}`` for the local days
    *start* to *end*, both included."""
    from . import attention, serve

    cache = attention.cache_dir(home)

    def rows(name: str) -> list[dict]:
        return attention._tail_jsonl(cache / name, sys.maxsize)

    host, since = _host_runs(rows(serve.SERVE_JOURNAL_FILENAME))
    runs = {job: host.get(job, []) for job in JOBS}
    _add_calls("titles", runs["titles"], rows("lesson-titles/journal.jsonl"))
    _add_calls("user-model", runs["user-model"], rows("portrait/journal.jsonl"))
    _add_calls("occasions", runs["occasions"], rows("occasions/journal.jsonl"))
    _add_proposals(runs["worker"], rows("events.jsonl"))
    runs["mine"] = _join(runs["mine"], _mine_runs(rows("miner/journal.jsonl")))
    records, unreadable = _run_records(home)
    for job, own in (("steward", _steward_runs(rows("steward/journal.jsonl"))),
                     ("overseer", _overseer_runs(rows("overseer.journal")))):
        for record in records[job]:
            _add_record(job, own, record)
        runs[job] = _join(runs[job], own)

    by_day: dict[tuple[str, str], list[_Run]] = {}
    earliest: dict[str, str] = {}
    for job in JOBS:
        days = [since] if since else []
        for run in runs[job]:
            day = run.day
            if day:
                days.append(day)
                by_day.setdefault((day, job), []).append(run)
        if days:
            earliest[job] = min(days)
    dates = [str(date.fromordinal(n)) for n in range(start.toordinal(), end.toordinal() + 1)]
    return {
        "from": str(start), "to": str(end), "earliest": earliest,
        "days": [{"date": day, "jobs": {job: _cell(by_day.get((day, job), [])) for job in JOBS}} for day in dates],
        "unreadable_runs": unreadable,
    }
