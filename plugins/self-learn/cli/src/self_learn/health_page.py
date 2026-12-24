"""Recorded job and probe observations and seven local dates of completed steward runs."""
from __future__ import annotations

from collections import Counter
from statistics import median
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import attention, attention_packet, decision_page, gitops, places, premise_sweep, premises, report, series, serve
from .ledger import discover_buckets
from .lesson_titles import resolve_title


def _instant(value):
    # A date alone cannot measure hours, even if a parser assigns it midnight.
    if value is None or "T" not in str(value) and " " not in str(value):
        return None
    return attention._dt(value)


def _window_metrics(home: Path, start: date, end: date) -> dict:
    quarter = date.fromordinal(max(1, end.toordinal() - 89))
    log = gitops._git(home, "log", "--reverse", "--format=%aI%x09%s")
    first = {}
    removed: dict[str, list[str]] = {}
    for line in log.stdout.splitlines() if not log.returncode else ():
        stamp, _, subject = line.partition("\t")
        if not report._RESOLUTION_SUBJECT_RE.match(subject):
            continue
        ids = report._LRN_ID_RE.findall(subject)
        verb = subject.split()[1]
        if not ids:
            continue
        resolved = ids[:1]
        if verb == "route" and "supersedes " in subject:
            resolved += report._LRN_ID_RE.findall(subject.partition("supersedes ")[2])
        elif verb == "replace" and not subject.endswith("(pending)"):
            resolved += ids[1:2]
        for rid in resolved:
            first.setdefault(rid, stamp)
        retired = [] if verb in ("route", "reject") else ids[:1]
        if verb == "route" and "supersedes " in subject:
            retired = report._LRN_ID_RE.findall(subject.partition("supersedes ")[2])
        for rid in retired:
            removed.setdefault(rid, []).append(stamp)
    earliest = None
    hours = []
    missing_resolution = missing_capture = cohort = changed = unknown_outcome = undated_placements = 0
    for record in report._walk_records(home):
        placed = _instant((record.routing or {}).get("routed_at"))
        committed = _instant(first.get(record.id))
        decided = min(at for at in (committed, placed) if at) if committed or placed else None
        if decided:
            local_day = decided.astimezone().date().isoformat()
            earliest = min(earliest, local_day) if earliest else local_day
        if record.status in ("routed", "rejected", "superseded"):
            if decided is None:
                missing_resolution += 1
            elif start <= decided.astimezone().date() <= end:
                created = _instant(record.created_at)
                if created and created <= decided:
                    hours.append((decided - created).total_seconds() / 3600)
                else:
                    missing_capture += 1
        if record.routing and not placed:
            undated_placements += 1
        if not placed or not quarter <= placed.astimezone().date() <= end:
            continue
        cohort += 1
        if record.superseded_by:
            # A lesson can be removed, reopened and placed again: only a
            # removal after the placement being counted ends that placement.
            at = next((at for at in map(_instant, removed.get(record.id, ())) if at and at >= placed), None)
            if at:
                changed += int(at.astimezone().date() <= end)
            elif end == date.today():
                changed += 1
            else:
                unknown_outcome += 1
    return {
        "earliest": earliest,
        "triage": dict(start=str(start), end=str(end), hours=round(median(hours), 1) if hours else None,
                       pairs=len(hours), missing_capture=missing_capture, undated=missing_resolution,
                       reason=None if hours else "No dated capture and resolution pair in this week."),
        "replacement": dict(start=str(quarter), end=str(end), eligible=cohort, known=cohort - unknown_outcome,
                            undated=undated_placements, replaced=changed if not unknown_outcome else None,
                            percent=round(100 * changed / cohort, 1) if cohort and not unknown_outcome else None,
                            reason=("No dated placements in this cohort." if not cohort else
                                    "A replacement or retirement has no date." if unknown_outcome else None)),
    }


def nightly_week(home: Path, end: date) -> dict:
    if end.toordinal() < 7:
        raise ValueError("A full seven-day window precedes the calendar.")
    start = end - timedelta(days=6)
    days = {str(start + timedelta(days=i)): [] for i in range(7)}
    unfinished = Counter()
    earliest = None
    errors = []
    for path in sorted((home / "cases" / "runs").glob("*.json")):
        try:
            data = decision_page.manifest(home, path.stem)
            day = attention._local_day(data.get("completed_at"))
            if data.get("actor") == "steward" and day:
                earliest = min(earliest, day) if earliest else day
            if data.get("actor") == "steward" and day in days:
                if not isinstance(data.get("cases"), dict):
                    days[day].append(None)
                    continue
                _, counts, other = attention_packet.run_case_rows(home, data)
                days[day].append({**counts, "unknown": other})
            elif data.get("actor") == "steward" and not data.get("completed_at"):
                # The run record is written when a run starts, so a run that
                # died has a start and no completion.
                began = attention._local_day(data.get("started_at"))
                if began:
                    unfinished[began] += 1
                    earliest = min(earliest, began) if earliest else began
        except (ValueError, OSError):
            errors.append(path.stem)
    result = []
    for day, runs in days.items():
        counts = Counter()
        for observed in runs:
            if observed is not None:
                counts.update(observed)
        measured = bool(runs) and None not in runs
        result.append(dict(date=day, runs=len(runs), total=sum(counts.values()) if measured else None,
                           outcomes=dict(counts) if measured else None, unfinished=unfinished[day],
                           state=("recorded" if measured else "unavailable" if runs else
                                  "unfinished" if unfinished[day] else "unavailable" if errors else "no-run")))
    case_counts = {d: Counter() for d in days}
    case_verbs = {d: Counter() for d in days}
    for when, _, outcome in series._cases(home):
        day = when.astimezone().date().isoformat()
        earliest = min(earliest, day) if earliest else day
        if day in days:
            case_verbs[day][outcome] += 1
            group = series._GROUP_OF.get(outcome)
            if group:
                case_counts[day][group] += 1
    metrics = _window_metrics(home, start, end)
    if metrics["earliest"]:
        earliest = min(earliest, metrics["earliest"]) if earliest else metrics["earliest"]
    return {"from": str(start), "to": str(end), "rows": result, "unreadable_runs": errors,
            "earliest": earliest, "metrics": metrics,
            "case_days": [dict(date=day, decided=dict(case_counts[day]), verbs=dict(case_verbs[day]))
                          for day in days],
            "measure": "cases by local completion date of steward run"}


def _check_state(row: dict) -> str:
    if row["state"] == premises.OBS_UNAVAILABLE:
        return "unavailable"
    if row.get("failing") is True or row.get("claim") == premises.CLAIM_CONTRADICTED:
        return "fail"
    if row.get("failing") is False or row.get("claim") == premises.CLAIM_HOLDS:
        return "pass"
    return "unjudged"


def _short(text: object) -> str:
    return attention_packet.redact_text(str(text or ""))[:240]


def _expected(record, premise_id: str, row: dict) -> str | None:
    """What the check expects, in words: a placement check's own claim, or
    the claim the lesson records for this probe. ``None`` when the lesson no
    longer carries the probe this row observed."""
    claim = premise_sweep._PLACEMENT_CLAIMS.get(premise_id)
    if claim is None and record is not None:
        premise = premise_sweep._premise_by_id(record).get(premise_id)
        if premise and premise_sweep._premise_sig(premise) == row.get("psha"):
            claim = premise.get("claim")
    return _short(claim) or None


def _check_details(row: dict, history: list[dict], lesson: tuple | None, labels: dict) -> dict:
    """What a check row adds when a page asks for `details`."""
    bucket, record = lesson or (None, None)
    return dict(
        lesson_title=resolve_title(record)["display_title"] if record is not None else None,
        scope=bucket.scope if bucket else None, bucket=bucket.name if bucket else None,
        place=labels.get((bucket.scope, bucket.name), {}).get("label") if bucket else None,
        kind=row.get("kind"), observed_at=row.get("observed_at"),
        # A placement check that ran has no `reason`; why it failed is its `detail`.
        reason=_short(row.get("reason") or row.get("detail")) or None,
        # Newest first; an older row made under another probe answered another question.
        recent=[dict(at=r.get("observed_at"), state=_check_state(r), observed=_short(r.get("shown") or r.get("reason")))
                for r in reversed(history) if r.get("psha") == row.get("psha")])


def _checks(home: Path, cache: Path, walked: list[tuple], *, details: bool) -> dict:
    sweep = premise_sweep.read_state(cache)
    stamp = sweep.get("last_finished_at")
    out = {"as_of": stamp, "state": "unavailable", "pass": None, "fail": None,
           "unavailable": None, "unjudged": None, "rows": []}
    if not premise_sweep.enabled(home):
        return {**out, "state": "off"}
    if not stamp:
        return out
    rows = []
    lessons = {record.id: (bucket, record) for bucket, record in walked}
    labels = places.bucket_places(discover_buckets(home)) if details else {}
    for (lesson, premise_id), history in sorted(premise_sweep.read_history(cache).items()):
        row = history[-1]
        if row.get("sweep") != stamp:
            continue
        found = lessons.get(lesson)
        rows.append(dict(lesson_id=lesson, label=premise_id,
                         expected=_expected(found[1] if found else None, premise_id, row),
                         observed=_short(row.get("shown") or row.get("reason")), state=_check_state(row),
                         **(_check_details(row, history, found, labels) if details else {})))
    probes, placement = sweep.get("probes"), sweep.get("placement")
    if not isinstance(probes, int) or not isinstance(placement, int) or len(rows) != probes + placement:
        return {**out, "rows": rows}
    counts = Counter(r["state"] for r in rows)
    return {**out, **{k: counts[k] for k in ("pass", "fail", "unavailable", "unjudged")},
            "state": "recorded", "rows": rows}


def _stamp(value):
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    return value if isinstance(value, str) else None


def _held_decisions(rows: list[dict]) -> list[str]:
    """The decisions the ledger refused that a steward run still holds, from
    the journal's *rows*, oldest first. Only a run's summary row (the one with
    `coverage`) carries them, and the same run writes its recompile and push
    rows after it. One night can drive several runs, each with its own
    summary, so the newest summary of every run counts; a run that got its
    decisions applied or parked wrote a later summary without them."""
    latest = {row.get("run_id"): row for row in rows if "coverage" in row and not row.get("dry_run")}
    return [line for row in latest.values() for line in row.get("ledger_held") or []]


def _jobs(cache: Path) -> list[dict]:
    jobs = {}
    notes: dict[str, list[str]] = {}
    sources = (("steward", "steward/journal.jsonl", "ts"), ("overseer", "overseer.journal", "at"),
               ("mine", "miner/journal.jsonl", "ts"))
    for job, filename, field in sources:
        rows = attention._tail_jsonl(cache / filename)
        for row in reversed(rows):
            status, observed = row.get("status"), row.get(field)
            if row.get("dry_run") or not isinstance(status, str) or not observed:
                continue
            state = ("failed" if status in attention._JOB_FAILURES else
                     "held" if status.startswith("held") else "observed")
            jobs[job] = dict(job=job, state=state, result=status, observed_at=observed,
                             expected_at=None, started_at=None, finished_at=None, lateness_secs=None)
            # what the latest run said it is holding or going on without: a
            # decision the ledger refused (steward), a sender source it cannot
            # read (mine)
            held = [*(_held_decisions(rows) if job == "steward" else ()), *(row.get("notices") or [])]
            notes[job] = [line for line in held if isinstance(line, str) and line]
            break
    for row in attention._tail_jsonl(cache / serve.SERVE_JOURNAL_FILENAME):
        job, status = row.get("job"), row.get("status")
        if not isinstance(job, str) or status not in ("job-finished", "crashed"):
            continue
        finish = _stamp(row.get("finished_at") or row.get("at"))
        previous = attention._dt(jobs.get(job, {}).get("observed_at"))
        current = attention._dt(finish)
        if previous and current and previous > current:
            continue
        result = row.get("result")
        failed = status == "crashed" or row.get("ok") is False or result in attention._JOB_FAILURES
        state = "failed" if failed else "held" if str(result).startswith("held") else "finished"
        jobs[job] = dict(job=job, started_at=_stamp(row.get("started_at")), finished_at=finish, observed_at=finish,
                         expected_at=None, lateness_secs=None, result=result, state=state)
    beat = serve.read_heartbeat(cache) or {}
    if isinstance(beat.get("running"), str) and serve.heartbeat_is_fresh(cache):
        job = beat["running"]
        jobs[job] = dict(job=job, state="running", started_at=_stamp(beat.get("running_since")))
    for job, lines in notes.items():
        if lines and job in jobs:
            jobs[job]["notes"] = lines
    return list(jobs.values())


def health_detail(home: Path, *, details: bool = False) -> dict:
    """Jobs, word limits and checks. *details* adds to each check its lesson,
    its place and its last observations, for a page that shows them."""
    cache = attention.cache_dir(home)
    walked = list(report._walk_records_in_buckets(home))
    checks = _checks(home, cache, walked, details=details)
    jobs = _jobs(cache)
    budget, _, _ = report._budget_signal(home)
    used = budget["session_baseline_words"]
    budgets = [dict(label="Session baseline", used=used, limit=report.SESSION_BASELINE_WORDS_ADVISORY,
                    unit="words", lower_bound=budget["totals_are_lower_bound"],
                    state="unavailable" if used is None else "warning" if budget["flagged"] else "measured")]
    for surface in budget["surfaces"]:
        for skill in surface.get("skills", []):
            budgets.append(dict(label=skill["name"], used=skill["description_words"],
                                limit=report.DESCRIPTION_SOFT_MAX_WORDS, unit="words",
                                state="warning" if skill["over_soft_max"] else "measured"))
    warnings = []
    for kind, count in (("budgets", sum(b["state"] == "warning" for b in budgets)),
                        ("jobs", sum(j["state"] == "failed" for j in jobs)),
                        ("checks", checks["fail"])):
        if count:
            warnings.append(dict(kind=kind, count=count, target="#" + kind))
    return dict(as_of=date.today().isoformat(), windows={"nightly_days": 7},
                metrics=report.ledger_metrics(home, records=[record for _, record in walked]),
                budgets=budgets, jobs=jobs, checks=checks, warnings=warnings)
