"""The front of the You section, ``/you``: the few findings self-learn wrote
about the person, one of them open, with the conversation about it inside it
(09 §2.8).

One read, ``user-findings`` (:func:`ledger.user_findings`), and the open
finding's conversation when it has one. The conversation itself goes through
:mod:`you_talk_routes` with ``view=panel``. Putting a finding away, and back,
is ``self-learn user-model put-away``; a refusal answers 409 with the reason.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from . import ledger, routes, you_findings_view, you_links, you_talk_routes, you_view
from .you_routes import _refusal

router = APIRouter()

UNREAD = "Self-learn could not read its findings just now. Reload the page to try again."


def _render(request: Request, name: str, ctx: dict, status_code: int = 200) -> HTMLResponse:
    return routes._render(request, name, ctx, status_code=status_code)


async def _page(request: Request, open_id: str | None = None, *, full: bool = False) -> HTMLResponse:
    home = request.app.state.env.self_learn_home
    ctx = {"front": open_id is None, "talk": you_findings_view.NO_TALK, "unread_talk": False, "gone": False}
    try:
        data = await asyncio.to_thread(ledger.user_findings, home, open_id=open_id)
    except ledger.ReadFailed as exc:
        view = {**you_findings_view.build({}), "state": "unread", "message": UNREAD}
        return _render(request, "you_findings.html", {**ctx, "view": view, "why": str(exc)}, status_code=503)
    view = you_findings_view.build(data)
    # Switched off, nothing was looked up: it may well be there.
    ctx["gone"] = open_id is not None and view["open"] is None and view["state"] not in (None, "off")
    if full and view["open"] and not view["open"]["on_page"]:
        view["open"]["came_of"] = you_findings_view.FULL
    if view["open"] and view["open"]["disc"]:
        talk, _error = await you_talk_routes._view(request, view["open"]["disc"])
        # Not readable now: the script asks for it again (data-talk-load).
        ctx.update({"talk": talk} if talk else {"unread_talk": True})
    return _render(request, "you_findings.html", {**ctx, "view": view}, status_code=404 if ctx["gone"] else 200)


def _no_such() -> HTMLResponse:
    return HTMLResponse("No such finding.", status_code=404)


@router.get("/you", response_class=HTMLResponse)
async def you(request: Request) -> HTMLResponse:
    return await _page(request)


@router.get("/you/findings/earlier", response_class=HTMLResponse)
async def earlier(request: Request, before: str | None = None) -> HTMLResponse:
    home = request.app.state.env.self_learn_home
    try:
        data = await asyncio.to_thread(ledger.user_findings, home, view="earlier", before=before or None)
    except ledger.ReadFailed as exc:
        return _render(request, "you_findings_earlier.html", {"view": None, "message": UNREAD, "why": str(exc)}, status_code=503)
    return _render(request, "you_findings_earlier.html", {"view": you_findings_view.earlier(data), "before": before})


@router.get("/you/findings/{finding_id}", response_class=HTMLResponse)
async def finding(request: Request, finding_id: str, back: str | None = None) -> HTMLResponse:
    if not you_view.FINDING_ID.fullmatch(finding_id):
        return _no_such()
    return await _page(request, finding_id, full=back == "full")


async def _move(request: Request, finding_id: str, *flags: str) -> Response:
    """Off the page or back on it; then to the finding's own address, which
    says what came of it wherever it is. Taken back when there was no room for
    it, the address says that too (``?back=full``)."""
    if not you_view.FINDING_ID.fullmatch(finding_id):
        return _no_such()
    result = await request.app.state.runner.run(["user-model", "put-away", finding_id, *flags, "--json"])
    if not result.ok:
        return HTMLResponse(_refusal(result, "Self-learn could not do that."), status_code=409)
    full = "--back" in flags and (result.evidence or {}).get("on_page") is False
    return Response(status_code=200, headers={"HX-Redirect": you_links.finding(finding_id) + ("?back=full" if full else "")})


@router.post("/you/findings/{finding_id}/put-away")
async def put_away(request: Request, finding_id: str) -> Response:
    return await _move(request, finding_id)


@router.post("/you/findings/{finding_id}/back")
async def back(request: Request, finding_id: str) -> Response:
    return await _move(request, finding_id, "--back")
