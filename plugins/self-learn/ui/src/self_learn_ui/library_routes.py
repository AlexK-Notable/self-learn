"""Library pages format host reads. Queue and record actions retain their existing routes."""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import ledger, library_view, routes

router = APIRouter()


def _browse(request: Request, scope: str, name: str, notice: str | None = None) -> Response:
    query = request.query_params
    view = query.get("view", "place")
    kind = query.get("kind", "")
    order = query.get("sort", "name")
    path = "/lessons" if request.url.path == "/lessons" else library_view.bucket_url(scope, name)
    queue_url = library_view.bucket_url(scope, name) + "?queue=1"
    cursor = query.get("cursor")
    fragment = bool(cursor and request.headers.get("HX-Request") == "true")
    if view not in {"place", *library_view.VIEWS} or order not in library_view.SORTS:
        return routes._render(request, "bucket.html", dict(error="Unknown lesson filter.", path=path,
                                                           queue_url=queue_url), status_code=400)
    try:
        page = ledger.library(routes._home(request), scope=scope, name=name, view=view,
                              kind=kind or None, cursor=cursor if fragment else None, limit=50)
        ctx = library_view.browse_context(page, scope, name, view, kind, order, path)
    except ledger.ReadFailed as exc:
        ctx = dict(error=str(exc), path=request.url.path, queue_url=queue_url,
                   retry_url=path + ("?" + str(query) if query else ""))
        if fragment:
            return routes._render(request, "partials/library_rows.html", ctx)
        # An htmx filter request swaps the visible retry into the frame.
        code = 200 if request.headers.get("HX-Target") == "library-frame" else 503
        return routes._render(request, "bucket.html", ctx, status_code=code)
    if view == "place" and ctx["selected"] is None:
        missing = "/?notice=not-found"
        if request.headers.get("HX-Request") == "true":
            return Response(headers={"HX-Redirect": missing})
        return RedirectResponse(missing, status_code=303)
    if fragment and not page.get("restarted"):
        return routes._render(request, "partials/library_rows.html", ctx)
    response = routes._render(request, "partials/library_frame.html" if fragment else "bucket.html",
                              {**ctx, "notice": notice})
    if fragment:
        response.headers["HX-Retarget"] = "#library-frame"
        response.headers["HX-Reswap"] = "outerHTML"
    return response


@router.get("/bucket/{scope}/{name}", response_class=HTMLResponse)
def bucket_page(request: Request, scope: str, name: str, notice: str | None = None) -> Response:
    if request.query_params.get("queue") == "1":
        queue = routes.bucket_page(request, scope, name, notice)
        if isinstance(queue, RedirectResponse):
            # A registered folder can exist before its first ledger bucket.
            return _browse(request, scope, name, "queue-empty")
        return queue
    return _browse(request, scope, name, notice)


@router.get("/bucket/{scope}/{name}/later", response_class=HTMLResponse)
def bucket_later(request: Request, scope: str, name: str, empty: int = 0) -> Response:
    return routes.bucket_later(request, scope, name, empty)


@router.get("/record/{record_id}", response_class=HTMLResponse)
def detail_page(
    request: Request, record_id: str, background_tasks: BackgroundTasks, dest: str | None = None
) -> Response:
    return routes.detail_page(request, record_id, background_tasks, dest)


@router.get("/record/{record_id}/wording", response_class=HTMLResponse)
def lesson_wording(request: Request, record_id: str) -> Response:
    page = ledger.record_page(routes._home(request), record_id, queue=False)
    return routes._render(request, "partials/library_wording.html", {
        "record": page.record if page else None,
    })


@router.get("/record/{record_id}/references", response_class=HTMLResponse)
def lesson_references(request: Request, record_id: str) -> Response:
    page = ledger.record_page(routes._home(request), record_id, queue=False)
    return routes._render(request, "partials/library_references.html", {
        "links": page.links if page and page.record else None,
    })


@router.get("/cluster/{scope}/{name}/{cluster_id}", response_class=HTMLResponse)
def cluster_expand(request: Request, scope: str, name: str, cluster_id: str) -> HTMLResponse:
    return routes.cluster_expand(request, scope, name, cluster_id)


@router.get("/lessons", response_class=HTMLResponse)
def lessons(request: Request) -> Response:
    return _browse(request, "user", "user")
