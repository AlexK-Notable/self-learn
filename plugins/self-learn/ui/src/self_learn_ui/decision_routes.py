"""Browse decided events and read one bounded page of a steward review."""
from __future__ import annotations

import asyncio
import re
from datetime import date, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from self_learn.primitives.chrono import calendar_days

from . import inbox_routes, ledger, routes

router = APIRouter()

RUN_ID = re.compile(r"(?:run-)?[0-9a-f]{6,32}")
CASE_ID = re.compile(r"case-[0-9a-f]{8}")
ITEM_ID = re.compile(r"att-[0-9a-f]{12}")
NIGHTLY = "decided.steward-run"
KINDS = {
    NIGHTLY: "Nightly review",
    "decided.overseer-run": "Weekly report",
    "weekly-report": "Archived weekly report",
    "decided.always-loaded": "Always-loaded change",
    "decided.instruction-line": "Rules or project file change",
    "decided.hook-activated": "Hook enabled",
    "decided.registration": "Registration",
    "decided.skill": "Skill change",
    "decided.notice": "Notice",
    "decided.grant-use": "Permission used",
    "decided.withdrawn": "Withdrawn",
    "decided.reading": "Reading change",
    "decided.ask-default": "Default answer",
    "decided.approved-done": "Approved work finished",
    "decided.ledger-paths": "Ledger path change",
    "host.commit-refused": "Project refused a commit",
}


def decision_url(**params) -> str:
    query = urlencode({key: value for key, value in params.items() if value is not None})
    return "/decisions" + ("?" + query if query else "")


def case_url(case_id: str, not_done: str | None = None) -> str:
    return f"/inbox/case/{case_id}" + ("?" + urlencode({"not_done": not_done}) if not_done else "")


def day_words(day: str) -> str:
    from .rendering import calendar_words
    return calendar_words(day)


def kind_words(kind: str) -> str:
    return KINDS.get(kind) or kind.removeprefix("decided.").replace("-", " ").replace(".", " / ").capitalize()


async def _case(request: Request, case_id: str, not_done: str | None,
                recorded_verb: str | None = None) -> tuple[dict | None, str | None, int]:
    if not CASE_ID.fullmatch(case_id):
        return None, "no such case", 404
    try:
        view = await asyncio.to_thread(ledger.case_reason, inbox_routes._home(request), case_id)
    except ledger.ReadFailed as exc:
        return None, str(exc), 503
    if not isinstance(view, dict) or not view.get("id"):
        return None, "The case response is incomplete.", 503
    if view.get("error") or view["id"] != case_id:
        return None, view.get("error") or "The reader returned a different case.", 404
    return {**view, "verb": view.get("outcome") or recorded_verb or view.get("verb"),
            "not_done": not_done if not_done in inbox_routes.NOT_DONE_WORDS else None}, None, 200


@router.get("/inbox/case/{case_id}", response_class=HTMLResponse)
async def inbox_case(request: Request, case_id: str, not_done: str | None = None) -> HTMLResponse:
    case, error, status = await _case(request, case_id, not_done)
    return inbox_routes._render(request, "partials/workspace_case.html", {
        "case": case, "case_error": error,
        "case_retry": case_url(case_id, not_done) if status == 503 else None,
    }, status_code=200 if request.headers.get("HX-Request") == "true" else status)


async def _night(request: Request, run: str, case: str | None = None,
                 offset: int | None = None) -> dict:
    if not RUN_ID.fullmatch(run) or (case and not CASE_ID.fullmatch(case)):
        raise ledger.ReadFailed("This review or decision link is invalid.")
    night = await asyncio.to_thread(ledger.nightly_run, inbox_routes._home(request),
                                    run, case_id=case, cursor=None if case else offset)
    if (not isinstance(night, dict) or night.get("run_id") != run
            or not isinstance(night.get("day"), str) or not isinstance(night.get("rows"), list)
            or not isinstance(night.get("offset"), int) or not isinstance(night.get("total"), int)
            or not isinstance(night.get("outcomes"), dict)
            or any(not isinstance(row, dict) or not isinstance(row.get("case_id"), str)
                   for row in night["rows"]) or (offset and not case and not night["rows"])):
        raise ledger.ReadFailed("This group of decisions is unavailable.")
    try:
        date.fromisoformat(night["day"])
    except ValueError as exc:
        raise ledger.ReadFailed("The review date is unreadable.") from exc
    if case:
        child = next((row for row in night["rows"] if row["case_id"] == case), None)
        if child is None:
            raise ledger.ReadFailed("This case does not belong to the returned group.")
        reason, error, _ = await _case(request, case, child.get("not_done"), child.get("verb"))
        night = {**night, "selected_case": case, "reason": reason, "case_error": error}
    return night


def _review_context(run: str, night: dict | None, error: str | None = None) -> dict:
    return {
        "night": night, "night_error": error, "night_id": run,
        "decision_url": decision_url, "case_url": case_url,
        "group_words": {**inbox_routes.RUN_GROUP_WORDS,
                        "no": "Turned down or retired", "unknown": "Outcome unknown"},
        "not_done_words": inbox_routes.NOT_DONE_WORDS,
        "not_done_fallback": inbox_routes.NOT_DONE_FALLBACK,
        "verb_words": inbox_routes.VERB_WORDS,
        "confidence_words": inbox_routes.CONFIDENCE_WORDS,
    }


@router.get("/decisions/run/{run_id}", response_class=HTMLResponse)
async def decision_run(request: Request, run_id: str, offset: int | None = None) -> HTMLResponse:
    try:
        night = await _night(request, run_id, offset=offset)
    except ledger.ReadFailed as exc:
        return routes._render(request, "partials/decision_night.html", _review_context(run_id, None, str(exc)))
    return routes._render(request, "partials/decision_night.html", _review_context(run_id, night))


def _weeks(first: date, last: date, counts: dict[str, int]) -> list[dict]:
    dates = [last - timedelta(days=i) for i in range(calendar_days(first, last) + 1)]
    weeks = []
    for index in range(0, len(dates), 7):
        week = dates[index:index + 7]
        weeks.append({
            "label": f"{day_words(str(week[-1]))} – {day_words(str(week[0]))}",
            "days": [{"date": str(d), "label": day_words(str(d)), "total": counts.get(str(d), 0)} for d in week],
        })
    return weeks


def _includes(start: str | None, end: str | None, day: str) -> bool:
    try:
        last = date.fromisoformat(end) if end else date.today()
        first = date.fromisoformat(start) if start else last - timedelta(days=20)
        return first <= date.fromisoformat(day) <= last
    except ValueError:
        return False


async def _page(request: Request, *, receipt: str | None = None,
                seen_error: str | None = None) -> HTMLResponse:
    args = request.query_params
    start, end, day = (args.get(key) or None for key in ("from", "to", "day"))
    kind, cursor = (args.get(key) or None for key in ("kind", "cursor"))
    run, case = (args.get(key) or None for key in ("run", "case"))
    night, night_error = None, None
    if run:
        try:
            offset = int(args["offset"]) if "offset" in args else None
            night = await _night(request, run, case, offset)
        except (ledger.ReadFailed, ValueError) as exc:
            night_error = str(exc)
    elif case:
        night_error = "This decision link needs its nightly review."
    if night:
        run_day = night["day"]
        if case or day not in ("all", run_day) or kind not in (None, NIGHTLY):
            day, cursor = run_day, None
        if case or kind not in (None, NIGHTLY):
            kind = NIGHTLY
        if not _includes(start, end, run_day):
            start, end, cursor = None, run_day, None

    selection = {"day": day, "kind": kind, "from": start, "to": end}
    location = decision_url(**selection, cursor=cursor, run=run, case=case, offset=args.get("offset"))
    back = location
    if night:
        back += f"#case-{case}" if case else f"#run-{run}"
    context = {
        **_review_context(run or "", night, night_error),
        "return_url": back, "selection": selection, "page_error": None,
        "receipt": receipt, "seen_error": seen_error, "day_words": day_words, "kind_words": kind_words,
        "post_url": location.replace("/decisions", "/decisions/seen", 1),
    }
    try:
        page = await asyncio.to_thread(ledger.decisions, inbox_routes._home(request),
                                       start=start, end=end, day=day, kind=kind, cursor=cursor)
        if (not isinstance(page, dict) or not isinstance(page.get("rows"), list) or not isinstance(page.get("days"), list)
                or not isinstance(page.get("kinds"), list) or not isinstance(page.get("matching"), int)
                or any(not isinstance(r, dict) or not isinstance(r.get("kind"), str) for r in page["rows"])):
            raise ledger.ReadFailed("The decision history is incomplete.")
        first, last = (date.fromisoformat(page["range"][key]) for key in ("from", "to"))
        counts = {row["date"]: row["total"] for row in page["days"]}
        if any(type(total) is not int for total in counts.values()):
            raise ledger.ReadFailed("The decision counts are incomplete.")
        selected = page["day"]
    except (ledger.ReadFailed, ValueError, TypeError, KeyError) as exc:
        return routes._render(request, "decisions.html", {**context, "page_error": str(exc)},
                              status_code=200 if receipt or seen_error else 503)
    selection["day"] = selected
    shown_run = next((r for r in page["rows"] if r.get("run_id") == run and r["kind"] == NIGHTLY), None)
    days = calendar_days(first, last) + 1
    stale = cursor and page.get("restarted")
    if stale:
        page = {**page, "rows": [], "next_cursor": None}
    visible_items = [r for r in page["rows"] if r.get("item_id") and "workspace" in (r.get("available_actions") or [])]
    seen_ids = [r["item_id"] for r in visible_items] if any(r.get("seen") is False for r in visible_items) else []
    response = routes._render(request, "decisions.html", {
        **context, "seen_ids": seen_ids,
        "page": page, "shown_run": shown_run, "days": days, "total": sum(counts.values()),
        "weeks": _weeks(first, last, counts), "current_cursor": cursor,
        "history_url": decision_url(**{"from": str(last - timedelta(days=29)), "to": str(last)}),
        "custom_range": days != 21 or last != date.today(),
    })
    if stale and request.headers.get("HX-Request") == "true":
        response.headers.update({"HX-Retarget": "#decision-pagination", "HX-Reselect": "#decision-pagination",
                                 "HX-Push-Url": "false"})
    return response


@router.get("/decisions", response_class=HTMLResponse)
async def decisions(request: Request) -> HTMLResponse:
    return await _page(request)


@router.post("/decisions/seen", response_class=HTMLResponse)
async def decision_seen(request: Request, item_id: list[str] = Form(...)) -> HTMLResponse:
    if not item_id or any(not ITEM_ID.fullmatch(value) for value in item_id):
        return await _page(request, seen_error="This decision could not be identified.")
    result = await request.app.state.runner.run(
        ["attention", "seen", *dict.fromkeys(item_id)])
    if not result.ok:
        return await _page(request, seen_error=result.stderr.strip() or "Could not mark decisions seen.")
    await inbox_routes._publish_after(request, None)
    return await _page(request, receipt="Decisions marked seen." if len(item_id) > 1 else "Decision marked seen.")
