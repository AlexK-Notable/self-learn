"""``self-learn usage status`` and ``doctor usage``: whether the usage
database is being filled, and what is missing from it. The first also adds
what waits to be added; ``doctor`` only reads."""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import settings
from ..primitives import chrono, names
from . import db, schema
from .context import JOBS

__all__ = ["bring_in", "doctor_rows", "render", "status"]

_TABLES = ("runs", "calls", "call_models", "limit_checks", "plan_windows", "period_totals", "imports", "gaps")


def status(home: Path) -> dict[str, Any]:
    """What is in the file. ``state``: ``none``, ``ok`` or ``unreadable``."""
    place = db.folder(home)
    waiting = db.waiting(home)
    copy = place / "usage.snapshot.sqlite3"
    out: dict[str, Any] = {
        "retired_jobs": [] if settings.worker_enabled(home) else ["worker"],
        "path": str(db.path(home)), "state": "none", "version": None, "waiting": len(waiting),
        "waiting_since": db.stamp(datetime.fromtimestamp(int(waiting[0][:20]) / 1e9, timezone.utc)) if waiting else None,
        "copied_at": db.stamp(datetime.fromtimestamp(copy.stat().st_mtime, timezone.utc)) if copy.exists() else None,
    }
    out["vanished"] = not db.path(home).exists() and (place / "began").exists()
    if not db.path(home).exists():
        return out
    try:
        with closing(db.read_only(home)) as base:
            out["version"] = base.execute("PRAGMA user_version").fetchone()[0]
            out["since"] = db.began_at(base)
            out["rows"] = {t: base.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in _TABLES}
            out["jobs"] = {job: {"runs": runs, "calls": calls, "last": last} for job, runs, calls, last in base.execute(
                "SELECT job, count(*), (SELECT count(*) FROM calls c WHERE c.job = r.job), max(started_at) "
                "FROM runs r GROUP BY job ORDER BY job")}
            out["gaps"] = [dict(zip(("reason", "times", "runs_lost", "calls_lost", "other_lost", "last_at"), row)) for row in base.execute(
                "SELECT reason, count(*), sum(runs_lost), sum(calls_lost), sum(other_lost), max(last_at) FROM gaps GROUP BY reason")]
            out["left_out"] = dict(base.execute("SELECT column_name, times FROM refused_values ORDER BY column_name"))
            # What the doctor still speaks of: a value left out once, long ago, is not a warning for ever.
            week_ago = db.stamp(datetime.now(timezone.utc) - timedelta(days=7))
            out["left_out_lately"] = dict(base.execute(
                "SELECT column_name, last_at FROM refused_values WHERE last_at >= ? ORDER BY column_name", (week_ago,)))
            day_ago = db.stamp(datetime.now(timezone.utc) - timedelta(days=1))
            out["never_ended"] = base.execute(
                "SELECT count(*) FROM calls WHERE ended_at IS NULL AND started_at < ?", (day_ago,)).fetchone()[0]
            out["unnamed"] = base.execute(
                "SELECT count(*) FROM calls WHERE import_id IS NULL AND (step = 'unknown' OR payer = 'unknown')").fetchone()[0]
            out["not_recorded"] = _not_recorded(home, base, out["since"])
        out["state"] = "ok"
    except sqlite3.Error as exc:
        out.update(state="unreadable", error=type(exc).__name__)
    return out


def _not_recorded(home: Path, base: sqlite3.Connection, since: str) -> dict[str, int]:
    """The background service's jobs of the last week that left no run here."""
    from .. import serve

    began = max(datetime.fromisoformat(since.replace("Z", "+00:00")).timestamp(), time.time() - 7 * 86400)
    known: dict[str, list[float]] = {}
    for job, at in base.execute("SELECT job, unixepoch(started_at, 'subsec') FROM runs"):
        known.setdefault(job, []).append(at)
    drafting = settings.worker_enabled(home)
    gone: Counter[str] = Counter()
    try:
        lines = (names.home_cache_for(names.cache_root(), home) / serve.SERVE_JOURNAL_FILENAME).read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    for line in lines:
        try:
            row = json.loads(line)
            job, at = row["job"], chrono.to_dt(row["started_at"]) if isinstance(row["started_at"], str) else row["started_at"]
        except (ValueError, KeyError, TypeError):
            continue
        at = at.timestamp() if isinstance(at, datetime) else at
        if row.get("status") != "job-finished" or job not in JOBS or not isinstance(at, (int, float)) or at < began:
            continue
        if job == "worker" and not drafting:
            continue
        if not any(abs(at - seen) < 10 for seen in known.get(job, ())):
            gone[job] += 1
    return dict(gone)


def _waits(found: dict[str, Any]) -> str:
    since = datetime.fromisoformat(found["waiting_since"].replace("Z", "+00:00"))
    hours = max(0, int((datetime.now(timezone.utc) - since).total_seconds() // 3600))
    age = f"{hours // 24} days" if hours >= 48 else f"{hours} hours" if hours else "less than an hour"
    return f"{found['waiting']} files of rows wait to be added, the oldest for {age}"


def doctor_rows(home: Path) -> list[tuple[str, str, str]]:
    """``(verdict, name, detail)`` rows, as the other ``doctor`` verbs give."""
    found = status(home)
    rows = _database_rows(home, found)
    if "worker" in found["retired_jobs"]:
        verdict, name, detail = rows[0]
        rows[0] = (verdict, name, f"{detail}. Worker: {settings.DRAFTING_RETIRED}")
    return rows


def _database_rows(home: Path, found: dict[str, Any]) -> list[tuple[str, str, str]]:
    if found["state"] == "none" and found["vanished"]:
        return [("WARN", "usage", "the usage database is gone, though there was one; the daily copy is in the same folder")]
    if found["state"] == "none" and found["waiting"]:
        return [("OK", "usage", _waits(found) + "; the database is made when they are")]
    if found["state"] == "none":
        return [("OK", "usage", "nothing has been recorded yet")]
    if db.damaged(home):
        more = f"; {_waits(found)}" if found["waiting"] else ""
        return [("WARN", "usage", f"the usage database is damaged: the daily maintenance keeps it under another name and begins a new one{more}")]
    if found["state"] == "unreadable":
        return [("WARN", "usage", f"the usage database cannot be read ({found['error']})")]
    rows = [("OK", "usage", f"{found['rows']['runs']} runs and {found['rows']['calls']} calls since {found['since'][:10]}")]
    if found["version"] > schema.VERSION:
        rows.append(("WARN", "usage", "the file is of a newer version than this self-learn: new rows wait beside it"))
    if found["waiting"]:
        rows.append(("WARN", "usage", _waits(found) + "; the end of any run adds them, once their run is there"))
    for job, times in found["not_recorded"].items():
        rows.append(("WARN", "usage", f"the job {job} ran {times} times in the last week without leaving a row"))
    if found["unnamed"]:
        rows.append(("WARN", "usage", f"{found['unnamed']} calls are of no known step, or nobody knows who pays for them"))
    for gap in found["gaps"]:
        rows.append(("WARN", "usage", f"rows are missing: {gap['reason']}, last on {gap['last_at'][:10]}"))
    if found["left_out_lately"]:
        rows.append(("WARN", "usage", "values of an unexpected shape were left out in the last week, of: " + ", ".join(
            f"{name} ({found['left_out'][name]} in all, last on {last[:10]})" for name, last in found["left_out_lately"].items())))
    return rows


def render(home: Path, *, as_json: bool) -> int:
    from . import imports

    db.drain(home)
    with suppress(Exception):  # the day's upkeep does it too, and says when it cannot
        imports.estimate_again(home)
    found = status(home)
    from ..accounts import display

    found["accounts"] = display.month(home, datetime.now(timezone.utc), counts=True)
    if as_json:
        print(json.dumps(found, indent=2, sort_keys=True))
        return 0 if found["state"] != "unreadable" else 1
    if found["state"] == "ok":
        print(f"{'job':<14}{'runs':>8}{'calls':>8}  last started (UTC)")
        for job, row in found["jobs"].items():
            print(f"{job:<14}{row['runs']:>8}{row['calls']:>8}  {row['last'][:16].replace('T', ' ')}")
        print(f"Daily copy: {(found['copied_at'] or 'none yet')[:16].replace('T', ' ')}")
        print(f"File: {found['path']}")
    print("Accounts this month (UTC)")
    for account, item in found["accounts"].items():
        counts = ("Counts unavailable" if item["answered"] is None else
                  f"{item['answered']} answered, {item['went_on']} went on")
        print(f"{account} — {counts}. {display.estimate(account, item)}")
    for verdict, _name, detail in doctor_rows(home):
        print(f"{verdict}: {detail}", file=sys.stdout if verdict == "OK" else sys.stderr)
    return 0 if found["state"] != "unreadable" else 1


def bring_in(home: Path, *, copies: bool, really: bool, as_json: bool) -> int:
    from . import imports

    if not db.takes_part(home):
        print("usage import: this ledger is not a git repository, so nothing is recorded for it", file=sys.stderr)
        return 1
    try:
        done = (imports.from_session_copies if copies else imports.from_journals)(home, really=really)
    except imports.NotYet:
        print("usage import: bring in the journals first; the session copies are held against them", file=sys.stderr)
        return 1
    except imports.AlreadyDone:
        print("usage import: this was brought in before, so nothing was changed", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 -- a message or a trace could name a file or quote a row
        print(f"usage import: it could not be finished ({type(exc).__name__}), so nothing was added", file=sys.stderr)
        return 1
    months, at_work = done.pop("months", []), done.pop("at_work", False)
    if as_json:
        print(json.dumps({"dry_run": not really, "sources": done, "months_left_out": months, "occasions_at_work": at_work}, indent=2))
        return 0
    print(f"{'source':<22}{'read':>7}{'added':>7}  left out")
    for source, row in done.items():
        print(f"{source:<22}{row['read']:>7}{row['added']:>7}  {', '.join(f'{n} {why}' for why, n in row['left'].items())}")
    if months:
        why = "the job that looks for occasions is going on" if at_work else "what some requests used is not known"
        print(f"Embeddings of these months are left out, because {why}: " + ", ".join(months))
    print("Nothing was saved: this was a dry run." if not really else "Saved.")
    return 0
