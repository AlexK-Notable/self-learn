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


def _detail(request: Request) -> ledger.CliRead:
    try:
        return ledger.CliRead(data=ledger.health_detail(routes._home(request)))
    except ledger.ReadFailed as exc:
        return ledger.CliRead(data=None, error=str(exc))


def _week_context(request: Request, series: Any, error: str | None = None) -> dict:
    week, q, show_all = _selection(request)
    window = health.health_week(series, week)
    nightly_error = None
    if window["end"] and window["end"] >= "0001-01-07":
        try:
            nights = ledger.nightly_week(routes._home(request), end=window["end"])
        except ledger.ReadFailed as exc:
            nightly_error = str(exc)
        else:
            start = nights.get("from")
            if start and nights.get("to") == window["end"]:
                window["metrics"] = nights.get("metrics")
                earliest = nights.get("earliest")
                if earliest:
                    window["earlier"] |= earliest < start
                    if not window["rows"] and earliest <= window["end"]:
                        days = nights.get("case_days") or []
                        if len(days) == 7 and days[0].get("date") == start and days[-1].get("date") == window["end"]:
                            window.update(rows=days, caption=f"{health.calendar_words(start)} – {health.calendar_words(window['end'])}")
            health.apply_nightly_week(window, nights)
    return {
        "window": window,
        "week_chart": charts.health_week_chart(window["rows"], nightly=window["nightly"]) if window["rows"] else None,
        "week_error": error, "nightly_error": nightly_error,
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
    window = {} if filter_only else _week_context(request, ctx["health"]["series"], ctx["report_error"])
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
        report = routes._read(
            request, "report", lambda: ledger.report(routes._home(request)), ttl=routes._REPORT_CACHE_TTL,
        )
        series = report.data.get("series") if report.ok and isinstance(report.data, dict) else None
        ctx = _week_context(request, series, report.error)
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
