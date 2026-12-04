"""Page entry points for settings. Legacy renderers keep their existing patch points."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import routes

router = APIRouter()


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, q: str = "") -> HTMLResponse:
    return routes.settings_page(request, q)
