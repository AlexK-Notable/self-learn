"""Weekly archive and dated reading pages. All source data comes from ledger adapters."""

from __future__ import annotations

from datetime import date as calendar_date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import inbox_routes, ledger, routes

router = APIRouter()


def _day(value: str) -> bool:
    try:
        return calendar_date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


@router.get("/weekly-reports", response_class=HTMLResponse)
def weekly_reports(request: Request, before: str | None = None) -> HTMLResponse:
    error = None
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
                if not legacy.read or (legacy.error and not dates and
                                       legacy.error != "no weekly report has been written yet"):
                    error, status = legacy.error or "Archive unavailable.", 503
            else:
                error, status = str(exc), 503
    return routes._render(request, "weekly_archive.html", {
        "rows": page.get("rows", []), "older": page.get("next"), "before": before,
        "error": error, "retry": request.url.path + ("?before=" + before if before and _day(before) else ""),
    }, status_code=status)


@router.get("/overseer-report", response_class=HTMLResponse)
@router.get("/overseer-report/{date}", response_class=HTMLResponse)
async def overseer_report(request: Request, date: str | None = None) -> HTMLResponse:
    return await inbox_routes.overseer_report(request, date)
