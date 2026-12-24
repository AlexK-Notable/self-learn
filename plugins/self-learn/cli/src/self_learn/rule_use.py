"""The rule-use read. Delivery and hook messages are local observations.
Judgements are a sample of the nightly reader's opinions. A reported
recurrence concerns the problem coming back after placement. None of
these establishes that the rule caused the agent to act as it did.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import always_budget, domain, reachability, rule_evidence, telemetry
from .always_loaded import placement_class
from .compilers import _iso, _reference_block, entry_line
from .ledger import discover_buckets
from .ledger_ops import UNREADABLE_RECORD_ERRORS, record_title
from .places import bucket_places
from .primitives import chrono
from .records import Record, is_replacement


def _reports(record: Record, reports: dict[str, str | None], since: datetime, now: datetime) -> dict:
    """Count by original report time. Decisions copy that time and survive
    loss of the event. As in report.recurrence_suspects, only undecided
    recurrence-suspect nonces are open, never a bare model judgement."""
    totals = {"accepted": 0, "dismissed": 0}
    times = []
    for status, entries in (("accepted", record.recurrences), ("dismissed", record.dismissed_suspects)):
        for entry in entries:
            ref = entry.get("ref")
            if isinstance(ref, str):
                reports.pop(ref, None)
            when = chrono.to_dt(entry.get("ts"))
            if when and since <= when <= now:
                totals[status] += 1
                times.append(chrono.now_iso(when.astimezone(timezone.utc)))
    open_in_window = [at for at in reports.values() if at is not None]
    times.extend(open_in_window)
    return {"reported": len(times), **totals, "open": len(reports),
            "open_in_window": len(open_in_window), "last_at": max(times, default=None)}


def _delivery(counts: rule_evidence.Counts | None, placement: str, reason: str | None) -> dict:
    reached = {"observable": False, "sessions": None, "how": None, "last_at": None}
    triggered = {"observable": False, "sessions": None, "warned": None, "blocked": None, "last_at": None}
    if counts is not None and placement != "reference":
        if placement != "hook" or counts.sessions:
            reached.update(observable=True, sessions=counts.sessions, how=dict(counts.how),
                           last_at=counts.last_at)
        if placement == "hook" and counts.hook_sessions:
            triggered.update(observable=True, sessions=counts.hook_sessions, warned=counts.warned,
                             blocked=counts.blocked, last_at=counts.last_hook_at)
        elif placement in ("rules", "skill-md", "new-skill") and reason != "loads-unconditionally":
            way = "on_demand" if placement == "rules" else "skill"
            triggered.update(observable=True, sessions=counts.how[way], last_at=counts.last_by_way.get(way))
    return {"reached": reached, "set_off": triggered}


def read(home: Path, args: dict) -> dict:
    """One row per live rule. Only judgements follow replacement chains.
    They are a sample of the nightly reader's opinions, including checks
    made without knowing whether the rule reached the session."""
    from . import reads
    from .selfcheck import claude_runtime_dir

    reads._only(args, "days")
    days = reads._number(args, "days", 30, 1, 36500)
    reads._gate(home)
    reads._own_ledger(home)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    since = now - timedelta(days=days)
    buckets = discover_buckets(home)
    places = bucket_places(buckets)
    live: dict[str, Record] = {}
    rows: dict[str, dict] = {}
    successors: dict[str, str] = {}
    for bucket in buckets:
        for path in sorted((bucket.path / "resolved").glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except UNREADABLE_RECORD_ERRORS:
                continue
            if is_replacement(record.superseded_by):
                successors[record.id] = str(record.superseded_by)
            if not domain.is_canon_live(record):
                continue
            live[record.id] = record
            route = record.routing or {}
            dest, variant = route.get("destination"), route.get("variant")
            text = _reference_block(record) if dest == "reference" else entry_line(record)
            rows[record.id] = {
                "id": record.id, "scope": bucket.scope, "bucket": bucket.name,
                "place": places[bucket.scope, bucket.name]["label"], "title": record_title(record),
                "new_skill": route.get("new_skill"),
                "placement": placement_class(record.scope, dest, variant),
                "destination": dest, "variant": variant, "rules_topic": route.get("rules_topic"),
                "placed_by": route.get("by"),
                "routed_at": _iso(route["routed_at"]) if route.get("routed_at") else None,
                "words": None if dest == "hook" else len(text.split()),
                "still_holding": {"last_at": str(record.last_confirmed) if record.last_confirmed else None},
                "reach_by_configuration": None,
            }

    # Configuration has a single public predicate. Include its separate
    # inactive-on-this-machine rows and leave out-of-domain shelves null.
    verdicts = reachability.reachability_rows(home, claude_runtime_dir())
    for verdict in (*verdicts, *getattr(verdicts, "inactive", ())):
        if verdict.record_id in rows:
            rows[verdict.record_id]["reach_by_configuration"] = {
                "state": verdict.state, "reason": verdict.reason}

    judged = {rid: always_budget.Judgements() for rid in live}
    reports: dict[str, dict[str, str | None]] = {rid: {} for rid in live}
    for event in telemetry.read_events(home):
        rid = event.get("record")
        if not isinstance(rid, str) or event["kind"] not in ("recurrence-suspect", "fire"):
            continue
        when = chrono.to_dt(event.get("ts"))
        # Keep undecided reports of any age, but date only those in the window.
        at = chrono.now_iso(when.astimezone(timezone.utc)) if when and since <= when <= now else None
        if event["kind"] == "recurrence-suspect":
            nonce = event.get("nonce")
            if rid in reports and isinstance(nonce, str):
                reports[rid][nonce] = at
        elif at is not None:
            seen: set[str] = set()
            while rid in successors and rid not in seen:
                seen.add(rid)
                rid = successors[rid]
            if rid in judged:
                judged[rid].add(event, at)

    evidence = rule_evidence.window(home, days=days, now=now)
    for rid, row in rows.items():
        reason = (row["reach_by_configuration"] or {}).get("reason")
        row.update(_delivery(evidence.for_lesson(rid), row["placement"], reason))
        row["judged"] = judged[rid].summary()
        row["came_back"] = _reports(live[rid], reports[rid], since, now)
    return {"as_of": chrono.now_iso(now), "window_days": days,
            "look_back": evidence.look_back, "observed_since": evidence.observed_since,
            "observed_sessions": evidence.observed_sessions,
            "unobserved_sessions": evidence.unobserved_sessions, "rows": list(rows.values())}
