"""The front of the You section, ``/you``. Until the findings have their page it
shows what ``/you/model`` shows."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import you_routes

router = APIRouter()


@router.get("/you", response_class=HTMLResponse)
async def you(request: Request) -> HTMLResponse:
    return await you_routes.model_page(request, front=True)
