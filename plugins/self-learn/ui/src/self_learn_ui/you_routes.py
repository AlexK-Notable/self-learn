"""The "You" page (``/you``): what self-learn believes about the person,
why, and where they can argue with it.

One read, ``user-model`` (:func:`ledger.user_model`: the host service
first, then ``self-learn read user-model``), shaped by :mod:`you_view`.
Every act is one ``self-learn user-model`` verb through the app's verb
runner, the person's text always one argv element in ``--flag=TEXT`` form
(so a text that begins with "-" is still a value). A question runs in the
background through the ask runner (it is a model call of up to a couple
of minutes, and a click elsewhere must never wait behind it); the page
asks for its state every second until it ends.

A refused act answers 200 with the refusal retargeted (``HX-Retarget``) to
the line under the form, so the form and the text typed in it stay as
they were. Nothing here waits on the person: an unreviewed belief is
simply used, and the page counts nothing.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from . import ledger, routes, you_view
from .runner import RunResult

router = APIRouter()

#: The ask runner's key for the page's one question at a time.
ASK_KEY = "you-ask"
SLOTS = ("principle", "group", "yours", "dropped")
#: Longer than this is refused before any verb runs.
MAX_WORDS = 4000
TOO_LONG = f"That is longer than {MAX_WORDS:,} characters; say it in fewer words."
#: When a verb printed no message of its own.
DONE_WORDS = {
    "right": "Noted. It will keep using this, now as something you agreed with.",
    "not-me": "It no longer believes this.",
    "words": "It now holds this in your words.",
    "restore": "It believes this again.",
    "tell": "Noted. It will use this from now on.",
}


def _home(request: Request):
    return request.app.state.env.self_learn_home


def _ask_runner(request: Request):
    from .inbox_routes import ask_runner

    return ask_runner(request)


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


def _talk_now(request: Request, *, on_load: bool = False) -> dict:
    """The question box's live line, from the ask runner. On a page load
    only a question still being answered is shown: a finished one is in
    the read's ``talk`` already."""
    view = _ask_runner(request).summary_view(ASK_KEY)
    if view is None:
        return {}
    if view.get("running"):
        return {"running": True, "seconds": view.get("seconds") or 0,
                "question": view.get("message") or ""}
    if on_load:
        return {}
    raw = view.get("result")
    result: dict = raw if isinstance(raw, dict) else {}
    question = view.get("message") or ""
    if result.get("ev") == "done":
        return {"answer": result.get("text") or "It gave no answer.", "question": question,
                "done_was": question}
    if result.get("code") == "interrupted":
        return {"stopped": True, "question": question}
    return {"error": str(result.get("message") or "it could not answer"), "question": question}


@router.get("/you", response_class=HTMLResponse)
async def you(request: Request) -> HTMLResponse:
    view, error = await _view(request)
    return _render(request, "you.html", {
        "view": view, "read_error": error, "talk_now": _talk_now(request, on_load=True),
    }, status_code=503 if error else 200)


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
        "undo": undo, "title": (title or "").strip()[:300] or None,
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
    return await _after(request, old_id=belief_id, new_id=_new_id(result) if done == "words" else None,
                        slot=_slot(slot), message=_said(result, done),
                        undo=belief_id if done != "right" else None, title=title)


@router.post("/you/belief/{belief_id}/restore", response_class=HTMLResponse)
async def restore(request: Request, belief_id: str, slot: str | None = Form(None),
                  title: str | None = Form(None)) -> HTMLResponse:
    if not you_view.BELIEF_ID.fullmatch(belief_id):
        return HTMLResponse("No such belief.", status_code=404)
    result = await request.app.state.runner.run(["user-model", "restore", belief_id, "--json"])
    if not result.ok:
        return _refused_at(request, f"#said-{belief_id}",
                           _refusal(result, "It could not put that back."))
    return await _after(request, old_id=belief_id, new_id=None, slot=_slot(slot),
                        message=_said(result, "restore"), undo=None, title=title)


# ------------------------------------------------------------ telling, asking


@router.post("/you/talk", response_class=HTMLResponse)
async def talk(request: Request, text: str | None = Form(None), do: str | None = Form(None),
               about: str | None = Form(None)) -> HTMLResponse:
    words, problem = _words(text)
    if problem:
        return _render(request, "partials/you_talk_now.html", {"now": {"error": problem}})
    if do == "tell":
        result = await request.app.state.runner.run(
            ["user-model", "tell", f"--words={words}", "--json"])
        if not result.ok:
            return _render(request, "partials/you_talk_now.html", {"now": {
                "error": _refusal(result, "It could not record that.")}})
        return _render(request, "partials/you_talk_now.html", {"now": {
            "told": _said(result, "tell"), "done_was": words}})
    if do != "ask":
        return HTMLResponse("Unknown request.", status_code=400)
    about_id = about if about and you_view.BELIEF_ID.fullmatch(about) else None
    argv = ["user-model", "ask", f"--question={words}",
            *(["--about", about_id] if about_id else []), "--json"]
    refused = await _ask_runner(request).start_command(ASK_KEY, argv, message=words or "")
    if refused is not None:
        return _render(request, "partials/you_talk_now.html", {"now": {"error": refused}})
    return _render(request, "partials/you_talk_now.html", {"now": _talk_now(request)})


@router.get("/you/talk/now", response_class=HTMLResponse)
async def talk_now(request: Request) -> HTMLResponse:
    return _render(request, "partials/you_talk_now.html", {"now": _talk_now(request)})


@router.post("/you/talk/stop", response_class=HTMLResponse)
async def talk_stop(request: Request) -> HTMLResponse:
    runner = _ask_runner(request)
    await runner.stop(ASK_KEY)
    for _ in range(20):  # the turn ends within moments of the stop
        if not (runner.summary_view(ASK_KEY) or {}).get("running"):
            break
        await asyncio.sleep(0.05)
    return _render(request, "partials/you_talk_now.html", {"now": _talk_now(request)})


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
