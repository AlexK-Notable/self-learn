"""What self-learn believes about the person (``/you/model``), why, and where
they can argue with it.

One read, ``user-model`` (:func:`ledger.user_model`: the host service
first, then ``self-learn read user-model``), shaped by :mod:`you_view`.
Every act is one ``self-learn user-model`` verb through the app's verb
runner, the person's text always one argv element in ``--flag=TEXT`` form
(so a text that begins with "-" is still a value). Talking a part of the
page through, with a draft of changes, is :mod:`you_talk_routes`.

A refused act answers 200 with the refusal retargeted (``HX-Retarget``) to
the line under the form, so the form and the text typed in it stay as
they were. Nothing here waits on the person: an unreviewed belief is
simply used, and the page counts nothing.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import ledger, routes, you_links, you_view
from .runner import RunResult

router = APIRouter()

SLOTS = ("principle", "group", "yours", "dropped")
#: Longer than this is refused before any verb runs.
MAX_WORDS = 4000
TOO_LONG = f"That is longer than {MAX_WORDS:,} characters; say it in fewer words."
#: When a verb printed no message of its own.
DONE_WORDS = {
    "right": "Noted. It will keep using this, now as something you agreed with.",
    "not-me": "It no longer believes this.",
    "words": "Self-learn now uses your wording.",
    "restore": "It believes this again.",
    "tell": "Noted. It will use this from now on.",
}


def _home(request: Request):
    return request.app.state.env.self_learn_home


async def _view(request: Request) -> tuple[dict | None, str | None]:
    try:
        data = await asyncio.to_thread(ledger.user_model, _home(request))
    except ledger.ReadFailed as exc:
        return None, str(exc)
    return you_view.build(data), None


def _refusal(result: RunResult, fallback: str) -> str:
    lines = [line.strip() for line in (result.stderr or "").splitlines() if line.strip()]
    return lines[-1][:600] if lines else fallback


def _said(result: RunResult, done: str) -> str:
    message = (result.evidence or {}).get("message")
    return message.strip() if isinstance(message, str) and message.strip() else DONE_WORDS[done]


def _words(text: str | None) -> tuple[str | None, str | None]:
    """The person's text, or the reason it cannot be sent."""
    text = (text or "").strip()
    if not text:
        return None, "Write something first."
    if len(text) > MAX_WORDS:
        return None, TOO_LONG
    return text, None


def _render(request: Request, name: str, ctx: dict, status_code: int = 200) -> HTMLResponse:
    return routes._render(request, name, ctx, status_code=status_code)


def _refused_at(request: Request, target: str, message: str) -> HTMLResponse:
    """A refusal said on the line under the form; the form is not touched."""
    response = _render(request, "partials/you_said.html", {"error": message})
    response.headers["HX-Retarget"] = target
    response.headers["HX-Reswap"] = "innerHTML"
    return response


# ---------------------------------------------------------------- the page


async def model_page(request: Request, *, front: bool = False) -> HTMLResponse:
    """The page; *front* when it is served at ``/you`` (`you_findings_routes`)."""
    view, error = await _view(request)
    return _render(request, "you.html", {"view": view, "read_error": error, "front": front},
                   status_code=503 if error else 200)


@router.get("/you/model", response_class=HTMLResponse)
async def model(request: Request) -> HTMLResponse:
    return await model_page(request)


@router.get("/you/model/{where}")
async def part(where: str) -> Response:
    """One part, or one conclusion, by its own address (`you_links`)."""
    if where not in you_links.PARTS and not you_view.BELIEF_ID.fullmatch(where):
        return HTMLResponse("No such page.", status_code=404)
    return RedirectResponse(you_links.on_the_page(where), status_code=302)


# ------------------------------------------------------------- on a belief


def _slot(value: str | None) -> str:
    return value if value in SLOTS else "group"


async def _after(request: Request, *, old_id: str, new_id: str | None, slot: str,
                 message: str, undo: str | None, title: str | None) -> HTMLResponse:
    """The belief again, where it was on the page, as it stands now."""
    view, _error = await _view(request)
    where, found = (None, None)
    if view is not None:
        where, found = you_view.find(view, new_id or old_id)
    return _render(request, "partials/you_belief_after.html", {
        "b": found, "where": where, "slot": slot, "old_id": old_id, "message": message,
        "undo": undo, "undo_reword": new_id, "title": (title or "").strip()[:300] or None,
        "titles": (view or {}).get("titles") or {},
    })


def _new_id(result: RunResult) -> str | None:
    entry = (result.evidence or {}).get("entry")
    if isinstance(entry, dict):
        entry = entry.get("id")
    return entry if isinstance(entry, str) and you_view.BELIEF_ID.fullmatch(entry) else None


@router.post("/you/belief/{belief_id}/answer", response_class=HTMLResponse)
async def answer(request: Request, belief_id: str, verdict: str | None = Form(None),
                 words: str | None = Form(None), slot: str | None = Form(None),
                 title: str | None = Form(None)) -> HTMLResponse:
    if not you_view.BELIEF_ID.fullmatch(belief_id):
        return HTMLResponse("No such belief.", status_code=404)
    said_at = f"#said-{belief_id}"
    if verdict in ("right", "not-me"):
        argv = ["user-model", "answer", belief_id, "--verdict", verdict, "--json"]
        done = verdict
    elif verdict is None and words is not None:
        text, problem = _words(words)
        if problem:
            return _refused_at(request, said_at, problem)
        argv = ["user-model", "answer", belief_id, f"--words={text}", "--json"]
        done = "words"
    else:
        return HTMLResponse("Unknown answer.", status_code=400)
    result = await request.app.state.runner.run(argv)
    if not result.ok:
        return _refused_at(request, said_at, _refusal(result, "It could not record that."))
    new_id = _new_id(result) if done == "words" else None
    return await _after(request, old_id=belief_id, new_id=new_id,
                        slot=_slot(slot), message=_said(result, done),
                        undo=belief_id if done == "not-me" or new_id else None, title=title)


@router.post("/you/belief/{belief_id}/restore", response_class=HTMLResponse)
async def restore(request: Request, belief_id: str, slot: str | None = Form(None),
                  title: str | None = Form(None), undo_reword: str | None = Form(None)) -> HTMLResponse:
    if not you_view.BELIEF_ID.fullmatch(belief_id):
        return HTMLResponse("No such belief.", status_code=404)
    if undo_reword is not None and not you_view.BELIEF_ID.fullmatch(undo_reword):
        return HTMLResponse("Unknown wording.", status_code=400)
    flags = ["--undo-reword", undo_reword] if undo_reword else []
    result = await request.app.state.runner.run(["user-model", "restore", belief_id, *flags, "--json"])
    if not result.ok:
        if undo_reword:
            return _refused_at(request, f"#undo-{belief_id}", _refusal(result, "Self-learn could not undo your rewording."))
        return _refused_at(request, f"#said-{belief_id}",
                           _refusal(result, "It could not put that back."))
    return await _after(request, old_id=belief_id, new_id=None, slot=_slot(slot),
                        message=_said(result, "restore"), undo=None, title=title)


@router.post("/you/argued/{case_id}/{word}", response_class=HTMLResponse)
async def argued(request: Request, case_id: str, word: str) -> HTMLResponse:
    """Their word on something they had settled that a case has changed:
    ``fair``, or ``back`` to what they had. The page is read again, since
    the change can touch several parts of it."""
    if not you_view.ARGUED_ID.fullmatch(case_id) or word not in ("fair", "back"):
        return HTMLResponse("No such change.", status_code=404)
    result = await request.app.state.runner.run(
        ["user-model", "answer", case_id, "--verdict", "right", "--json"] if word == "fair"
        else ["user-model", "restore", case_id, "--json"])
    if not result.ok:
        return _refused_at(request, f"#said-{case_id}", _refusal(result, "It could not record that."))
    return HTMLResponse("", headers={"HX-Refresh": "true"})


# ------------------------------------------------------------ telling, asking


@router.post("/you/talk", response_class=HTMLResponse)
async def talk(request: Request, words: str | None = Form(None)) -> HTMLResponse:
    """Telling it something from the box at the top: kept at once, in the
    person's words. (Talking it over from the same box opens a
    conversation: ``/you/talk/start``.)"""
    said_at = "#you-talk-said"
    text, problem = _words(words)
    if problem:
        return _refused_at(request, said_at, problem)
    result = await request.app.state.runner.run(["user-model", "tell", f"--words={text}", "--json"])
    if not result.ok:
        return _refused_at(request, said_at, _refusal(result, "It could not record that."))
    return _render(request, "partials/you_said.html", {
        "told": _said(result, "tell"), "done_key": "talk", "done_was": text})


@router.post("/you/unsure/{n}/tell", response_class=HTMLResponse)
async def unsure_tell(request: Request, n: int, words: str | None = Form(None)) -> HTMLResponse:
    """Saying something about a thing it isn't sure of: told, in the
    person's own words, like the box at the top."""
    said_at = f"#unsure-{n}-said"
    text, problem = _words(words)
    if problem:
        return _refused_at(request, said_at, problem)
    result = await request.app.state.runner.run(["user-model", "tell", f"--words={text}", "--json"])
    if not result.ok:
        return _refused_at(request, said_at, _refusal(result, "It could not record that."))
    return _render(request, "partials/you_said.html", {
        "told": _said(result, "tell"), "done_key": f"unsure-{n}", "done_was": text})
