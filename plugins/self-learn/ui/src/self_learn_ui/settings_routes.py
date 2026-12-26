"""Read-only Settings views. The existing row POST stays in routes.py."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import routes, settings_view

router = APIRouter()


@router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request, q: str = "", group: str = "", setting: str | None = None,
) -> HTMLResponse:
    read = settings_view.read_settings(request.app.state.env.self_learn_home)
    rows = []
    error = read.error
    if read.ok:
        if isinstance(read.data, list) and all(
            isinstance(row, dict) and isinstance(row.get("name"), str) for row in read.data
        ):
            rows = read.data
        else:
            error = "Settings are unavailable."
    options = settings_view.class_options()
    if setting is not None:
        if error:
            return HTMLResponse(error, status_code=503)
        row = next((row for row in rows if row.get("name") == setting), None)
        if row is None:
            return HTMLResponse("Setting is no longer available.", status_code=404)
        return routes._render(request, "partials/settings_row.html", {
            "row": settings_view.decorate(row), "class_options": options,
        })

    query = q.strip()
    groups = settings_view.build_groups(rows, query)
    selected = next((g["id"] for g in groups if g["id"] == group),
                    groups[0]["id"] if groups else "")
    return routes._render(request, "settings.html", {
        "groups": groups, "selected": selected, "query": query,
        "shown": sum(g["shown"] for g in groups), "total": len(rows),
        "paid_by": settings_view.paid_by(rows),
        "class_options": options, "settings_error": error,
    })
