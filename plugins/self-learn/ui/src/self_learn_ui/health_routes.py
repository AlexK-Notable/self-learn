"""Page entry points for health. Legacy renderers keep their existing patch points."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import routes

router = APIRouter()


@router.get("/report", response_class=HTMLResponse)
def report_page(request: Request) -> HTMLResponse:
    return routes.report_page(request)


@router.get("/report/body", response_class=HTMLResponse)
def report_body(request: Request) -> HTMLResponse:
    return routes.report_body(request)
