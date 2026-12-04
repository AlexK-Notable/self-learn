"""Weekly archive and compatibility entry points for the dated reader."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import inbox_routes, ledger, routes

router = APIRouter()


@router.get("/weekly-reports", response_class=HTMLResponse)
def weekly_reports(request: Request) -> HTMLResponse:
    routes._note_reload(request)
    report = routes._read(
        request, ("weekly-report", None), lambda: ledger.weekly_report(routes._home(request)),
        keep=lambda r: r.read and r.text is not None,
    )
    # A successful transport can still report a file read error. The
    # legacy weekly-report wire format distinguishes absence in words.
    empty = report.read and report.error == "no weekly report has been written yet"
    failed = not report.read or (report.text is None and not empty)
    return routes._render(request, "foundation_directory.html", {
        "kind": "weekly-reports", "dates": report.dates, "latest": report.text is not None,
        "error": report.error or ("The report is unavailable." if failed else None), "failed": failed,
    }, status_code=503 if failed else 200)


@router.get("/overseer-report", response_class=HTMLResponse)
@router.get("/overseer-report/{date}", response_class=HTMLResponse)
async def overseer_report(request: Request, date: str | None = None) -> HTMLResponse:
    return await inbox_routes.overseer_report(request, date)
