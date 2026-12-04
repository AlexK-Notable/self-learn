"""Browse decided items using the same attention document as Inbox."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import inbox_routes, routes

router = APIRouter()


@router.get("/decisions", response_class=HTMLResponse)
async def decisions(request: Request) -> HTMLResponse:
    read = await inbox_routes._doc(request)
    error = inbox_routes._unread(read)
    rows = read.data.get("items") if isinstance(read.data, dict) else None
    if not isinstance(rows, list):
        error = error or "The decision list is unavailable."
        rows = []
    decided = sorted((row for row in rows if isinstance(row, dict) and row.get("class") == "decided"),
                     key=inbox_routes.inbox_order)
    return routes._render(request, "foundation_directory.html", {
        "kind": "decisions", "items": decided,
        "error": error,
    }, status_code=503 if error else 200)


@router.get("/inbox/case/{case_id}", response_class=HTMLResponse)
async def inbox_case(request: Request, case_id: str, not_done: str | None = None) -> HTMLResponse:
    return await inbox_routes.inbox_case(request, case_id, not_done)
