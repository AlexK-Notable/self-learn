"""Display projections for Today. All inputs come from ledger reads."""

from __future__ import annotations

from datetime import date
from typing import Any
from urllib.parse import quote, urlencode

from . import ledger, models, place_names
from .rendering import calendar_words


def fields(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def rows(value: object) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def display_title(row: dict, fallback: str) -> str:
    title = row.get("display_title")
    return title if isinstance(title, str) and title.strip() else fallback


def _date(value: object) -> str | None:
    try:
        return date.fromisoformat(value).isoformat() if isinstance(value, str) else None
    except ValueError:
        return None


def places(
    library: dict | None, home: models.HomeModel, report: ledger.CliRead, status_ok: bool,
) -> dict:
    """Adapt library places or the old joined status/report rows."""
    found: list[dict[str, Any]]
    if library is None:
        old = (*home.places_waiting, *home.places_quiet, *home.places_gone)
        found = [
            dict(scope=p.scope, name=p.name, label=p.label, path=p.path, active=p.in_use)
            for p in old
        ]
        buckets = fields(report.data).get("buckets") if report.ok else None
        active = sum(
            count(fields(r.get("counts")).get("routed", 0)) or 0 for r in rows(buckets)
        ) if isinstance(buckets, list) else None
        total = len(found) if status_ok else None
        if not status_ok and isinstance(buckets, list):
            found = [
                dict(scope=r.get("scope"), name=r.get("bucket"), label=r.get("label"),
                     path=r.get("path"), active=count(fields(r.get("counts")).get("routed", 0)))
                for r in rows(buckets)
            ]
            total = len(found)
    else:
        found = [
            dict(scope=r.get("scope"), name=r.get("name"), label=r.get("label"),
                 path=r.get("full_path"), parent=r.get("parent"), active=count(fields(r.get("counts")).get("active")))
            for r in rows(library.get("places"))
        ]
        totals = fields(library.get("totals"))
        active, total = count(totals.get("active")), count(library.get("place_count"))
    scoped = {
        (p["scope"], p["name"]): p for p in found
        if p["scope"] in ("user", "project", "skill") and isinstance(p["name"], str) and p["name"]
    }
    for place in scoped.values():
        if place["scope"] == "project":
            label = place["label"] if isinstance(place["label"], str) and place["label"] else place["name"]
            place["label"] = place_names.short_name(label)
            place["parent_tail"] = place_names.parent_tail(place.get("path") or label, parent=place.get("parent"))
    global_place = scoped.pop(("user", "user"), None)
    if global_place is None:
        global_place = dict(scope="user", name="user", label="Your instructions", href="/lessons",
                            active=0 if active is not None else None)
    busiest = sorted(scoped.values(), key=lambda p: (
        p["active"] is None, -(count(p["active"]) or 0), p["scope"], p["name"],
    ))
    return dict(rows=[global_place, *busiest[:3]], active=active, total=total)


def weekly(archive: dict | None, legacy: ledger.WeeklyReport | None = None) -> dict:
    """Use the compact archive head when served; the legacy read has dates and text."""
    if archive is not None:
        if not isinstance(archive.get("rows"), list):
            return {"error": "The weekly archive could not be read."}
        head = next(iter(rows(archive.get("rows"))), None)
        if head is None:
            return {"empty": True}
        day = _date(head.get("date"))
        if day is None:
            return {"error": "The latest report date could not be read."}
        url = "/overseer-report" if head.get("latest_only") else f"/overseer-report/{day}"
        if head.get("edition") and not head.get("latest_only"):
            url += f"/{head['edition']}"
        return dict(day=day, href=url,
                    headline=head.get("headline"),
                    gist=head.get("gist"), excerpt=head.get("excerpt"), open=count(head.get("open")),
                    answered=count(head.get("answered")), closed=count(head.get("closed")),
                    unknown=count(head.get("unknown")))
    if legacy is None or not legacy.read:
        return {"error": "The weekly report could not be read."}
    if legacy.text is None:
        if legacy.error == "no weekly report has been written yet":
            return {"empty": True}
        return {"error": legacy.error or "The weekly report could not be read."}
    # The legacy reader also supports published reports without a dated file.
    heading = next(iter(legacy.text.splitlines()), "")
    prefix = "# Overseer report — "
    date_text = heading.removeprefix(prefix).removeprefix("week of ").partition(" ")[0]
    day = _date(date_text) if heading.startswith(prefix) else None
    # Latest may survive on its own even when the dated copy is missing.
    href = f"/overseer-report/{day}" if day in legacy.dates else "/overseer-report"
    _, _, remainder = legacy.text.partition("\n## Questions for you\n")
    questions = remainder.partition("\n## ")[0].strip(" \n-*+.")
    return dict(day=day, href=href, legacy_questions=bool(
        questions and questions.casefold() not in {"none", "none this week", "no questions"}
    ))


def overnight(decisions: dict | None, attention: dict) -> list[dict]:
    """Use the dated decisions read, or preserve the old full-item permalinks."""
    recent = []
    for row in rows(attention.get("items") if decisions is None else decisions.get("rows")):
        if decisions is None and row.get("class") != "decided":
            continue
        actor = fields(row.get("source")).get("by") if decisions is None else row.get("actor")
        if actor not in ("steward", "miner") and row.get("kind") != "decided.steward-run":
            continue
        at = row.get("updated_at" if decisions is None else "at")
        instant = models._parse_dt(at) if isinstance(at, str) else None
        item = row.get("id" if decisions is None else "item_id")
        if instant is None or not isinstance(item, str) or not item:
            continue
        local = instant.astimezone()
        href = f"/inbox/{quote(item, safe='')}"
        if decisions is not None:
            target = {"day": local.date().isoformat()}
            run, case = row.get("run_id"), row.get("case_id")
            if run:
                target["run"] = run
            if run and case:
                target["case"] = case
            href = "/decisions?" + urlencode(target)
            if run and case:
                href += "#case-" + quote(case, safe="")
            elif not run:
                href = f"/inbox/{quote(item, safe='')}"
        recent.append(dict(
            href=href, id=item, title=display_title(row, row.get("title") or item),
            day=local.date().isoformat(), time=calendar_words(local.isoformat(), "clock"), instant=local,
        ))
    return sorted(recent, key=lambda r: (r["instant"], r["id"]), reverse=True)[:3]


def health_exceptions(health: dict | None, home: models.HomeModel) -> list[dict]:
    if health is None:
        return [dict(label=j.title, detail=j.detail, at=j.last_run) for j in home.jobs if j.late]
    exceptions = [
        dict(label=j["job"], detail=j["state"], at=j.get("finished_at") or j.get("observed_at") or j.get("expected_at"))
        for j in rows(health.get("jobs")) if j.get("job") and j.get("state") in ("late", "failed", "held")
    ]
    for warning in rows(health.get("warnings")):
        kind = warning.get("kind")
        if kind and kind not in ("job", "jobs", "late", "failed"):
            exceptions.append(dict(label=str(kind).replace("-", " ").capitalize(),
                                   detail=count(warning.get("count")), at=health.get("as_of")))
    return exceptions
