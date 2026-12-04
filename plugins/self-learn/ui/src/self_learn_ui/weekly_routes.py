"""Weekly archive and dated reading pages. All source data comes from ledger adapters."""

from __future__ import annotations

import asyncio
import re
from datetime import date as calendar_date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import inbox_routes, ledger, report_view, routes, summary_routes

router = APIRouter()


def _day(value: str) -> bool:
    try:
        return calendar_date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _document(request: Request, date: str | None, edition: int | None = None):
    home = routes._home(request)
    if (date is not None and not _day(date)) or (edition is not None and not 2 <= edition <= 99):
        return ledger.WeeklyReport(None, "no such report")
    if edition is not None:
        return ledger.weekly_report(home, date, detail=True, edition=edition)
    found = ledger.weekly_report(home, date, detail=True)
    if not found.read and "unknown argument detail" in (found.error or ""):
        return ledger.weekly_report(home, date)
    return found


@router.get("/weekly-reports", response_class=HTMLResponse)
def weekly_reports(request: Request, before: str | None = None) -> HTMLResponse:
    error = None
    latest_notice = None
    status = 200
    page: dict = {}
    if before is not None and not _day(before):
        error, status = "Invalid archive date.", 404
    else:
        try:
            page = ledger.weekly_archive(routes._home(request), before=before, limit=12)
            if not isinstance(page.get("rows"), list):
                raise ledger.ReadFailed("The archive did not return its entries.")
        except ledger.ReadFailed as exc:
            if "no read named weekly-archive" in str(exc):
                legacy = ledger.weekly_report(routes._home(request))
                dates = [d for d in legacy.dates if _day(d) and (not before or d < before)]
                page = {"rows": [{"date": d} for d in dates[:12]],
                        "next": dates[11] if len(dates) > 12 else None}
                latest_notice = legacy.error
                if not legacy.read or (legacy.error and
                                       legacy.error != "no weekly report has been written yet"):
                    error, status = legacy.error or "Archive unavailable.", 503
            else:
                error, status = str(exc), 503
    return routes._render(request, "weekly_archive.html", {
        "rows": page.get("rows", []), "older": page.get("next"), "before": before,
        "error": error, "latest_notice": latest_notice, "retry": request.url.path + ("?before=" + before if before and _day(before) else ""),
    }, status_code=status)


def _reader(request: Request, date: str | None, template: str, edition: int | None = None):
    report = _document(request, date, edition)
    status = 200
    if report.text is None:
        if report.read and report.error == "no such report":
            status = 404
        elif not report.read or report.error != "no weekly report has been written yet":
            status = 503
    detail = report.detail or {}
    view = report_view.build(report.text, detail, date) if report.text is not None else None
    reader_url = "/overseer-report" + ("/" + date if date and _day(date) else "")
    if edition:
        reader_url += f"/{edition}"
    canonical = reader_url
    if date is None and view and view["date"] in report.dates:
        canonical = f"/overseer-report/{view['date']}"
        if detail.get("edition"):
            canonical += f"/{detail['edition']}"
    return routes._render(request, template, {
        "edition": detail.get("edition"), "view": view, "date": date, "report_text": report.text, "report_error": report.error,
        "failed": status == 503,
        "reader_url": reader_url, "canonical": canonical,
        "in_short": summary_routes.box_for_report(request, report.text, view["date"] if view else None, detail.get("summary")),
    }, status_code=status)


@router.get("/overseer-report/{date}/{edition:int}", response_class=HTMLResponse)
def numbered_report(request: Request, date: str, edition: int):
    return _reader(request, date, "overseer_report.html", edition)


@router.get("/weekly-reports/{date}/preview", response_class=HTMLResponse)
def weekly_preview(request: Request, date: str) -> HTMLResponse:
    return _reader(request, date, "partials/weekly_preview.html")


@router.get("/overseer-report", response_class=HTMLResponse)
@router.get("/overseer-report/{date}", response_class=HTMLResponse)
async def overseer_report(request: Request, date: str | None = None) -> HTMLResponse:
    return await asyncio.to_thread(_reader, request, date, "overseer_report.html")


@router.get("/weekly-reports/conversation/{item_id}", response_class=HTMLResponse)
def weekly_conversation(request: Request, item_id: str) -> HTMLResponse:
    """Load only on disclosure. The shared Ask and Stop verbs own the conversation."""
    error = None
    ctx: dict = {}
    if not re.fullmatch(r"att-[0-9a-f]{12}", item_id):
        return HTMLResponse("Unknown report workspace.", status_code=404)
    home = routes._home(request)
    try:
        data = ledger.inbox_item(home, item_id, with_list=False, rows=True, packet=True)
        packet = ledger.attention_packet(home, item_id, command=True) if data.packet_by_command else data.packet
        built = packet.data if packet else None
        item = (built or {}).get("item") or {}
        if item.get("id") != item_id or item.get("kind") != "decided.overseer-run":
            raise ledger.ReadFailed((packet and packet.error) or "The report workspace is unavailable.")
        ctx = {**inbox_routes._conversation_ctx(request, item, data.rows),
               "ask": inbox_routes._ask_state(built), "item": item}
    except ledger.ReadFailed as exc:
        error = str(exc)
    return routes._render(request, "partials/weekly_conversation.html",
                          {**ctx, "item_id": item_id, "error": error}, status_code=503 if error else 200)
