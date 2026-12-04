"""Page entry points for library. Legacy renderers keep their existing patch points."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import HTMLResponse, Response

from . import routes

router = APIRouter()


@router.get("/bucket/{scope}/{name}", response_class=HTMLResponse)
def bucket_page(request: Request, scope: str, name: str, notice: str | None = None) -> Response:
    return routes.bucket_page(request, scope, name, notice)


@router.get("/bucket/{scope}/{name}/later", response_class=HTMLResponse)
def bucket_later(request: Request, scope: str, name: str, empty: int = 0) -> Response:
    return routes.bucket_later(request, scope, name, empty)


@router.get("/record/{record_id}", response_class=HTMLResponse)
def detail_page(
    request: Request, record_id: str, background_tasks: BackgroundTasks, dest: str | None = None
) -> Response:
    return routes.detail_page(request, record_id, background_tasks, dest)


@router.get("/cluster/{scope}/{name}/{cluster_id}", response_class=HTMLResponse)
def cluster_expand(request: Request, scope: str, name: str, cluster_id: str) -> HTMLResponse:
    return routes.cluster_expand(request, scope, name, cluster_id)


@router.get("/lessons", response_class=HTMLResponse)
def lessons(request: Request) -> Response:
    # Reuse the bucket's cached queue and lazy history even when no lessons
    # are waiting. A missing global bucket is a valid first-run library.
    return routes._render_bucket(request, "user", "user", global_library=True)
