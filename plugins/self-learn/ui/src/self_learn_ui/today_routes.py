"""Page entry points for today. Legacy renderers keep their existing patch points."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import routes

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def front(request: Request, notice: str | None = None) -> HTMLResponse:
    return routes.front(request, notice)


@router.get("/home/needs-you", response_class=HTMLResponse)
async def home_needs_you(request: Request) -> HTMLResponse:
    return await routes.home_needs_you(request)
