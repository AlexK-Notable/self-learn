"""History rows, untrimmed nightly manifests and the freeze-checked reason on demand."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from datetime import date, timedelta
from collections import Counter
from pathlib import Path

from . import attention, attention_packet as packet, cases, grant_uses, hosts, page_slice, series


def manifest(home: Path, run_id: str) -> dict:
    path = home / "cases" / "runs" / f"{run_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("run_id", run_id) != run_id:
        raise ValueError("invalid run record")
    return data


def nightly_run(home: Path, run_id: str, *, case_id: str | None, offset: int, limit: int,
                reasons: bool = False) -> dict:
    data = manifest(home, run_id)
    if data.get("actor") != "steward" or not data.get("completed_at"):
        raise ValueError("no completed nightly review for this run")
    if not isinstance(data.get("cases"), dict):
        raise ValueError("the run did not record its cases")
    rows, counts, other = packet.run_case_rows(home, data)
    if case_id:
        index = next((i for i, row in enumerate(rows) if row["case"] == case_id), None)
        if index is None:
            raise ValueError("the case does not belong to this run")
        offset = index // limit * limit
    visible = rows[offset:offset + limit]
    packet.title_run_rows(home, visible, metadata=True)
    # The whole reason means reading each visible case again, so a page asks for it.
    words = {r["case"]: _decision_words(home, r["case"])[1] for r in visible} if reasons else {}
    return {"run_id": run_id, "day": attention._local_day(data["completed_at"]), "total": len(rows),
            "outcomes": {**counts, "unknown": other}, "offset": offset,
            "next": offset + limit if offset + limit < len(rows) else None,
            "rows": [dict(case_id=r["case"], lesson_ids=r["lesson_ids"], display_title=r["title"],
                          title_revision=r.get("title_revision"), title_origin=r.get("title_origin"),
                          verb=r["verb"], group=r["group"] or "unknown", not_done=r["not_done"],
                          reason_excerpt=r["reason"],
                          **({key: words[r["case"]].get(key) for key in ("question", "confidence", "because")}
                             if reasons else {}))
                     for r in visible]}


def _decision_words(home: Path, case_id: str) -> tuple[cases.CaseView | None, dict]:
    """The freeze-checked case and what it says was decided, or no case and
    why it could not be read."""
    try:
        view = cases.show(home, case_id, evidence_only=False)
    except Exception as exc:
        return None, {"error": packet.redact_text(str(exc))}
    decision = view.sections.get("Decision")
    def line(section, key):
        value = packet._line_value(section, key)
        return packet.redact_text(value) if value else None
    # The case writer places the whole reason between these two fields.
    # A second paragraph belongs to the owner's explanation too.
    because = re.search(r"^- because: (.*?)(?=^- confidence:|\Z)", decision or "", re.M | re.S)
    reason = packet.redact_text(because[1].strip()) if because else None
    outcome = view.frontmatter.get("outcome")
    return view, {"outcome": outcome if isinstance(outcome, str) and outcome else None,
                  "question": line(view.sections.get("Identity and scope"), "question"),
                  "verb": line(decision, "verb"), "confidence": line(decision, "confidence"),
                  "because": packet.plain_reason(reason)}


def case_reason(home: Path, case_id: str) -> dict:
    view, words = _decision_words(home, case_id)
    if view is None:
        return {"id": case_id, **words}
    return {"id": case_id, **words,
            "excerpt": packet.redact_text("\n\n".join(f"## {k}\n{v}" for k, v in view.sections.items()))}


def _registrations(home, ctx):
    """Only observations already dated by the registration tracker."""
    try:
        known = json.loads(attention._registration_snapshot_path(home).read_text("utf-8"))["known"]
    except FileNotFoundError:
        return
    registry = hosts.load_hosts(home)
    current = [("project", p) for p in registry.projects]
    if registry.skills_root:
        current.append(("skills-root", registry.skills_root))
    granted = {str((r.get("args") or [""])[0]) for r in ctx.grant_uses if r.get("verb") == "host add"}
    for kind, path in current:
        at = known.get(f"{kind}:{path}")
        if not at or str(path) in granted or hosts.host_mode(home, path, registration=kind) != "plain":
            continue
        yield attention._new_item("decided.registration", f"{path}@{at}", since=at,
                                  title=f"{path} is now registered as a plain {kind} host")


def _tampered_items(home: Path, paths):
    # cases.list_cases() rebuilds its disk index when stale. Project only the
    # rows needed here, using the same freeze check without writing an index.
    for path in paths:
        row = cases._index_row(path, home)
        if row["parked_for"] == "overseer" and not row["superseded_by"] and not row["frozen_ok"]:
            cid = row["case"]
            yield attention._new_item("conflict.case-tampered", cid,
                                      title="A parked case file was edited by hand after it was decided",
                                      since=row["opened_at"], refs=[cid, *row["records"]])


def report_packet_items(home: Path, item_id: str) -> list[dict]:
    ctx = attention._Ctx(home, attention.cache_dir(home), attention._now(), True, [], [], [], [], [])
    match = next((r for r in attention._src_runs(home, ctx) if r["id"] == item_id and
                  r["kind"] in ("decided.steward-run", "decided.overseer-run")), None)
    if not match:
        return []
    wanted = attention._class_overrides(home).get(match["kind"])
    if wanted:
        match = attention._apply_override(match, wanted)
    if not match:
        return []
    paths = []
    for ref in match.get("refs", []):
        if cases.CASE_ID_RE.fullmatch(ref):
            try:
                paths.append(cases._case_path_for_id(home, ref))
            except cases.CaseError:
                continue
    return [match, *attention._src_holds(home, ctx), *_tampered_items(home, paths)]


def _history_items(home, start):
    # The Inbox collector also observes new registrations and reads a conversation
    # per item. The directory needs only source events, display class and seen times.
    ctx = attention._Ctx(home, attention.cache_dir(home), attention._now(),
                         start <= str(date.today() - timedelta(days=attention.DECIDED_WINDOW_DAYS - 1)),
                         attention._statements(home), attention._choices(home), attention._outcomes(home),
                         attention._withdrawn(home), grant_uses.read(home))
    ctx.holds = attention._src_holds(home, ctx)
    items = [*ctx.holds, *_registrations(home, ctx)]
    for source in (attention._src_asks, attention._src_withdrawn, attention._src_runs,
                   attention._src_grant_uses, attention._src_skills, attention._src_notices,
                   attention._src_ledger_paths, attention._src_broken):
        items.extend(source(home, ctx))
    overrides = attention._class_overrides(home)
    if overrides.get("host.commit-refused") == "decided":
        items.extend(attention._src_host_refusals(home, ctx))
    if overrides.get("conflict.case-tampered") == "decided":
        items.extend(_tampered_items(home, (home / "cases").glob("*/case-*.md")))
    seen = attention._read_seen(home)
    for item in items:
        wanted = overrides.get(item["kind"])
        if wanted and not item["kind"].startswith("ask."):
            item = attention._apply_override(item, wanted)
        if item and item["class"] == "decided":
            item["seen"] = item["id"] in seen and seen[item["id"]] >= str(item.get("updated_at") or "")
            yield item


def decisions(home: Path, *, start: str, end: str, day: str | None, kind: str | None,
              cursor: str | None, limit: int, outcomes: bool = False) -> dict:
    from .inbox_page import archive_headers
    rows = {}
    runs = set()
    for item in _history_items(home, start):
        at, source = item["updated_at"], item["source"]
        when = attention._local_day(at)
        if item["kind"] == "decided.overseer-run":
            runs.add(source["run"])
        if not when or not start <= when <= end:
            continue
        rows[item["id"]] = dict(item_id=item["id"], kind=item["kind"], subject=item["subject"],
                                at=at, day=when, actor=source["by"], title=item["title"], run_id=source["run"],
                                case_id=item.get("_case"), lesson_id=item.get("_lesson"),
                                report_date=source["report"] if item["kind"] == "decided.overseer-run" else None,
                                seen=item["seen"], available_actions=["workspace"],
                                lesson_title=item.get("lesson_title"), **(item.get("lesson_title") or {}))
    for entry in archive_headers(home, start=start, end=end):
        if entry["run_id"] and entry["run_id"] in runs:
            continue
        when = entry["date"]
        rows["report:" + when] = dict(item_id=None, kind="weekly-report", subject=when, at=when, day=when,
                                       actor=None, title=when, run_id=entry["run_id"], case_id=None,
                                       lesson_id=None, report_date=when, seen=None, available_actions=["report"])
    ordered = sorted(rows.values(), key=lambda r: (r["day"], r["at"] or "", r["item_id"] or r["subject"]),
                     reverse=True)
    days = Counter(r["day"] for r in ordered)
    kinds = sorted({r["kind"] for r in ordered})
    selected_day = day or next(iter(days), None)
    filtered = [r for r in ordered if (selected_day == "all" or r["day"] == selected_day)
                and (not kind or r["kind"] == kind)]
    selection = {"from": start, "to": end, "day": selected_day, "kind": kind}
    counted = {}
    if outcomes:  # reads every case file
        counted["by_outcome"] = dict(Counter(
            series._GROUP_OF.get(outcome, "unknown") for opened, _, outcome in series._cases(home)
            if start <= opened.astimezone().date().isoformat() <= end))
    visible, after, restarted = page_slice.page(home, filtered, selection, cursor, limit,
                                                keys=[(r["kind"], r["item_id"] or r["subject"]) for r in filtered])
    return {"range": {"from": start, "to": end}, "day": selected_day, "kinds": kinds,
            "days": [dict(date=d, total=n) for d, n in days.items()], "rows": visible,
            "by_kind": dict(Counter(r["kind"] for r in ordered)), **counted,
            "matching": len(filtered), "next_cursor": after, "restarted": restarted}


def lesson_links(home: Path, ids: set[str], *, rechecks: bool = False) -> dict[str, dict]:
    from . import gitops
    from .report import ledger_head
    if not ids:
        return {}
    head = ledger_head(home)
    status = (gitops._git(home, "--no-optional-locks", "-c", "core.fsmonitor=false",
                          "status", "--porcelain", "--", "cases", "overseer") if head else None)
    if head and status and status.returncode == 0 and not status.stdout.strip():
        index = _committed_links(home, head)
    else:
        index = _link_index(home)
    links = {}
    for rid in ids:
        entry = index.get(rid, {})
        placement = entry.get("placement")
        if placement:
            run, cid = placement
            reason = case_reason(home, cid) if rechecks else {}
            placement = None if reason.get("error") else dict(
                run_id=run, case_id=cid, reason_excerpt=(reason.get("because") or "")[:240] or None)
        links[rid] = dict(placement=placement, rechecks=entry.get("rechecks", []) if rechecks else [])
    return links


@lru_cache(maxsize=2)
def _committed_links(home: Path, head: str) -> dict:
    return _link_index(home)


def _link_index(home: Path) -> dict:
    links: dict[str, dict] = {}
    latest: dict[str, tuple] = {}
    for path in sorted((home / "cases" / "runs").glob("*.json")):
        try:
            data = manifest(home, path.stem)
        except (OSError, ValueError):
            continue
        recipes = data.get("cases")
        for cid, recipe in recipes.items() if isinstance(recipes, dict) else ():
            if not isinstance(recipe, dict) or not cases.CASE_ID_RE.fullmatch(cid):
                continue
            result = recipe.get("result")
            if not isinstance(result, dict):
                continue
            for row in result.get("items") or []:
                if not isinstance(row, dict) or row.get("verb") != "route" or row.get("state") != "applied":
                    continue
                rid = row.get("id")
                if isinstance(rid, str):
                    stamp = (str(data.get("completed_at") or data.get("progress_at") or ""), path.stem, cid)
                    if rid not in latest or stamp > latest[rid]:
                        latest[rid] = stamp
        # Older receipts can name the lesson on a run effect while the
        # recipe carries only its phase. Require exactly one verified route
        # case for that effect, in this run, before linking its reason.
        effects = data.get("attention_effects") or []
        # S-245: the routes the inbox shows an item for -- a line every
        # session loads, a rules file's or a project's line, or a hook.
        from . import effects as effects_mod

        lookup = effects_mod.file_lookup(home)
        routed = {e["lesson"] for e in effects if isinstance(e, dict) and e.get("verb") == "route"
                  and isinstance(e.get("lesson"), str)
                  and (e.get("always_loaded") or e.get("hook_activated")
                       or effects_mod.row_some_sessions(home, e, lookup))}
        wanted = routed
        if wanted and isinstance(recipes, dict):
            candidates = {}
            for cid, recipe in recipes.items():
                if not cases.CASE_ID_RE.fullmatch(cid) or packet._not_done(recipe):
                    continue
                try:
                    case = cases.show(home, cid, evidence_only=False)
                except (cases.CaseError, OSError, ValueError):
                    continue
                if case.frontmatter.get("outcome") == "route":
                    for rid in wanted.intersection(case.frontmatter.get("records") or []):
                        candidates.setdefault(rid, []).append(cid)
            for rid, matches in candidates.items():
                if len(matches) == 1:
                    stamp = (str(data.get("completed_at") or ""), path.stem, matches[0])
                    if rid not in latest or stamp > latest[rid]:
                        latest[rid] = stamp
        if data.get("actor") != "overseer" or data.get("status") not in ("closed", "complete"):
            continue
        day = data.get("date") or data.get("week")
        if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            continue
        if not (home / "overseer" / f"{day}-report.md").is_file():
            continue
        for f in data.get("findings") or []:
            if not isinstance(f, dict) or f.get("kind") != "examined":
                continue
            direct = f.get("lesson")
            if isinstance(direct, str):
                links.setdefault(direct, {}).setdefault("rechecks", []).append(dict(date=day, run_id=path.stem, anchor=f.get("anchor"),
                                                       case_id=None))
            cid = f.get("case")
            if not isinstance(cid, str) or not cases.CASE_ID_RE.fullmatch(cid):
                continue
            try:
                view = cases.show(home, cid, evidence_only=True)
            except Exception:
                continue
            for rid in set(view.frontmatter.get("records") or []) - {direct}:
                links.setdefault(rid, {}).setdefault("rechecks", []).append(dict(date=day, run_id=path.stem, anchor=f.get("anchor"), case_id=cid))
    for rid, (_, run, cid) in latest.items():
        links.setdefault(rid, {})["placement"] = (run, cid)
    return links


def record_links(home: Path, record) -> dict:
    refs = [{"kind": key, "value": entry[key]} for entry in record.evidence
            for key in ("origin", "session", "ref") if isinstance(entry.get(key), str)]
    return {**lesson_links(home, {record.id}, rechecks=True)[record.id], "source_refs": refs}
