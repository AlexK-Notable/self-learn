"""Today reads from the host/CLI boundary and keeps its preview failures local."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse

from . import inbox_routes, ledger, models, routes, today_view as view

router = APIRouter()


def _projection(request: Request, name: str, **args: Any) -> dict | None:
    """Optional lane 3 adapters. None means the older CLI shape is needed."""
    reader = getattr(ledger, name, None)
    if reader is None:
        return None

    def load() -> dict | None:
        try:
            result = reader(routes._home(request), **args)
        except ledger.ReadFailed as exc:
            return {"error": str(exc)}
        if isinstance(result, ledger.CliRead):
            return {"error": result.error} if result.error else view.fields(result.data)
        if result is None or isinstance(result, dict):
            return result
        return {"error": "This summary returned an unreadable answer."}

    return routes._read(
        request, (name, tuple(sorted(args.items()))), load,
        keep=lambda data: isinstance(data, dict) and not data.get("error"),
        ttl=0 if name in ("weekly_archive", "health_detail") else None,
    )


@router.get("/", response_class=HTMLResponse)
def front(request: Request, notice: str | None = None) -> HTMLResponse:
    routes._note_reload(request)
    cache = routes._jobs_line_cache(request)
    now = datetime.now().astimezone()
    reads = routes._gather(
        request, list=lambda: routes._list_read(request),
        status=lambda: routes._status_read(request),
        report=lambda: routes._report_read(request),
        mine=lambda: routes._mine_read(request),
        host=lambda: routes._host_state_read(request),
        library=lambda: _projection(request, "library", view="active", overview=True, limit=1),
        health=lambda: _projection(request, "health_detail"),
    )
    listed, status, report, mine, host = (reads[k] for k in ("list", "status", "report", "mine", "host"))
    model = models.build_front_model(
        listed, status, report, mine, sentinel_mtime=host.sentinel_mtime,
        sentinel_known=host.ok, now=now,
    )
    home = models.build_home_model(
        model, listed, status, report, mine, now=now, proposals=routes._home_proposals(request, listed),
        weekly_off="overseer" in host.switched_off,
    )
    if routes._jobs_line_cache(request) is cache:
        cache["line"] = (time.monotonic(), home.jobs_line)
    report_data = view.fields(report.data) if report.ok else {}
    titles = {
        row["id"]: row["display_title"]
        for row in [*view.rows(report_data.get("routed_live")),
                    *view.rows(report_data.get("recurrence_suspects")),
                    *view.rows(listed.data)]
        if row.get("id") and isinstance(row.get("display_title"), str) and row["display_title"].strip()
    }
    library, health = reads["library"], reads["health"]
    library_error, health_error = view.fields(library).get("error"), view.fields(health).get("error")
    return routes._render(request, "index.html", dict(
        notice=notice, model=model, home=home, today=now,
        jobs_line=home.jobs_line, next_job=host.next_job,
        usage=routes._usage_ctx(report_data), titles=titles,
        places=view.places(None if library_error else library, home, report, status.ok),
        health=view.health_exceptions(None if health_error else health, home),
        health_as_of=view.fields(health).get("as_of"),
        library_error=library_error, health_error=health_error,
        legacy_places=library is None or bool(library_error),
        report_error=report.error, status_error=status.error, queue_error=listed.error,
        placed_text=models.placed_text, days_ago_words=models.days_ago_words,
    ))


@router.get("/home/needs-you", response_class=HTMLResponse)
async def home_needs_you(request: Request) -> HTMLResponse:
    day = datetime.now().astimezone().date()
    attention, decisions = await asyncio.gather(
        inbox_routes._doc(request),
        asyncio.to_thread(_projection, request, "decisions", day="all", limit=50, **{
            "from": (day - timedelta(days=20)).isoformat(), "to": day.isoformat(),
        }),
        return_exceptions=True,
    )
    data = view.fields(attention.data) if isinstance(attention, ledger.CliRead) and attention.ok else {}
    attention_ok = not data.get("error") and data.get("state") != "broken"
    counters = view.fields(data.get("counts")) if attention_ok else {}
    inbox = inbox_routes.inbox_link(attention if isinstance(attention, ledger.CliRead) else None)
    count = inbox["count"] if inbox["label"] != "?" else None
    decision_data = view.fields(decisions)
    if decisions is None:
        recent_ok = isinstance(data.get("items"), list) and attention_ok
    else:
        recent_ok = isinstance(decision_data.get("rows"), list) and not decision_data.get("error")
    recent = view.overnight(decision_data if decisions is not None else None, data) if recent_ok else []
    return routes._render(request, "partials/home_answer_tile.html", dict(
        count=count, approved=view.count(counters.get("approved")),
        inbox=inbox,
        recent=recent, recent_error=not recent_ok,
    ))


@router.get("/home/weekly", response_class=HTMLResponse)  # credential-scan: allow (a route, not a home path)
def home_weekly(request: Request) -> HTMLResponse:
    archive = _projection(request, "weekly_archive", limit=1)
    legacy = None
    if archive is None:
        legacy = routes._read(
            request, ("weekly-report", None), lambda: ledger.weekly_report(routes._home(request)),
            keep=lambda report: report.read and report.text is not None,
        )
    weekly = archive if archive and archive.get("error") else view.weekly(archive, legacy)
    return routes._render(request, "partials/today_weekly.html", {
        "weekly": weekly, "pending_uses": (archive or {}).get("pending_answer_uses", []),
    })


@router.post("/today/answer-notice/{operation}")
async def answer_notice(request: Request, operation: str, key: str = Form(""), client: str = Form("")):
    if (operation not in ("claim", "ack") or not re.fullmatch(r"[0-9a-f]{24}", key)
            or not re.fullmatch(r"[0-9a-f-]{32,36}", client)):
        return JSONResponse({"error": "Invalid notice request."}, status_code=400)
    result = await inbox_routes._run_verb(request, ["attention", "answer-notice", operation, key, client],
                                          publish=False)
    data = inbox_routes._run_json(result)
    if not result.ok or not data:
        return JSONResponse({"error": "Could not read the local notice state."}, status_code=503)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})
