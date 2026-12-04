"""Read-only Health shell, snapshot and week fragments."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import charts, health, ledger, routes

router = APIRouter()


def _week(request: Request) -> int:
    raw = request.query_params.get("week", "")
    return int(raw) if raw.isascii() and raw.isdecimal() and len(raw) <= 6 else 0


def _url(week: int, q: str, show_all: bool, *, anchor: str = "", path: str = "/report") -> str:
    params = {}
    if week:
        params["week"] = str(week)
    if show_all:
        params["all"] = "1"
    if q:
        params["q"] = q
    return path + ("?" + urlencode(params, quote_via=quote) if params else "") + anchor


def _selection(request: Request) -> tuple[int, str, bool]:
    q = request.query_params.get("q", "").strip()
    return _week(request), q, request.query_params.get("all", "") not in ("", "0")


def _detail(request: Request) -> ledger.CliRead | None:
    # Lane 3 owns the host/command fallback. A UI paired with an older read
    # client continues to show the legacy snapshot and all-case history.
    read = getattr(ledger, "health_detail", None)
    return read(routes._home(request)) if read is not None else None


def _week_context(request: Request, series: Any, detail: dict, error: str | None = None) -> dict:
    week, q, show_all = _selection(request)
    window = health.health_week(series, week, detail.get("windows"))
    return {
        "window": window,
        "week_chart": charts.health_week_chart(window["rows"], nightly=window["nightly"]) if window["rows"] else None,
        "week_error": error,
        "previous_url": _url(week + 1, q, show_all, anchor="#nights") if window["earlier"] else None,
        "next_url": _url(week - 1, q, show_all, anchor="#nights") if week else None,
        "latest_url": _url(0, q, show_all, anchor="#nights"),
        "current_url": _url(week, q, show_all, anchor="#nights"),
    }


def _body_context(request: Request, *, cached: bool, filter_only: bool = False) -> dict:
    reads = routes._gather(
        request,
        base=lambda: routes._health_ctx(request, ttl=routes._REPORT_CACHE_TTL if cached else None),
        **({} if filter_only else {"detail": lambda: _detail(request)}),
    )
    ctx = reads["base"]
    detail = reads.get("detail")
    snapshot = health.health_snapshot(
        detail.data if detail is not None and detail.ok else None, ctx["health"]
    )
    week, q, show_all = _selection(request)
    window = {} if filter_only else _week_context(request, ctx["health"]["series"], snapshot)
    return {
        **ctx,
        **window,
        "snapshot": snapshot,
        "snapshot_error": detail.error if detail is not None else None,
        "body_url": _url(week, q, show_all, path="/report/body"),
        "page_url": _url(week, q, show_all),
        "clear_url": _url(week, "", False),
        "all_url": _url(week, q, True),
    }


@router.get("/report", response_class=HTMLResponse)
def report_page(request: Request) -> HTMLResponse:
    """Serve the lazy document, a rule filter, or just the chosen seven dates."""
    routes._note_reload(request)
    week, q, show_all = _selection(request)
    if request.headers.get("HX-History-Restore-Request") == "true":
        return routes._render(request, "report.html", _body_context(request, cached=True))
    if request.headers.get("HX-Request") != "true":
        return routes._render(request, "report.html", {
            "lazy": True, "body_url": _url(week, q, show_all, path="/report/body"),
        })
    target = request.headers.get("HX-Target")
    if target == "nights":
        reads = routes._gather(
            request,
            report=lambda: routes._read(
                request, "report", lambda: ledger.report(routes._home(request)), ttl=routes._REPORT_CACHE_TTL,
            ),
            detail=lambda: _detail(request),
        )
        report = reads["report"]
        series = report.data.get("series") if report.ok and isinstance(report.data, dict) else None
        detail = reads["detail"]
        data = detail.data if detail is not None and detail.ok and isinstance(detail.data, dict) else {}
        ctx = _week_context(request, series, data, report.error)
        response = routes._render(request, "partials/health_week.html", ctx)
        response.headers["HX-Push-Url"] = _url(week, q, show_all, anchor="#nights")
        return response
    response = routes._render(
        request, "report.html", _body_context(request, cached=True, filter_only=target == "health-rules-list"),
    )
    response.headers["HX-Push-Url"] = _url(week, q, show_all)
    return response


@router.get("/report/body", response_class=HTMLResponse)
def report_body(request: Request) -> HTMLResponse:
    return routes._render(request, "partials/health_body.html", _body_context(request, cached=False))
