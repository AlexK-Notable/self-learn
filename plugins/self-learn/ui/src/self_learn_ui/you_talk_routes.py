"""Talking the model through (``/you/talk/<disc-…>``, S-254, 02 §3a.15).

A conversation about one part of the "You" page, or all of it. Each act
is one ``self-learn user-model discuss`` step:

- ``start`` (no model call), through the verb runner; the page then moves
  to the conversation's own address;
- ``say`` (a model call that streams, 3 to 20 seconds before the first
  word) and ``outcomes`` (a separate model call, about 15 to 20 seconds)
  run in the background through the ask runner, so nothing waits behind
  them; their events reach the page over the app's event stream (channel
  ``talk``) and the page asks for the conversation again when one ends;
- ``apply``, ``clear`` and ``undo`` (no model call), through the verb runner.

The person's words are one argv element in ``--words=TEXT`` form, as on
the rest of the page. The ask runner allows two turns at once across the
whole UI: a reply and a prediction use both. The reply comes first: when
it cannot start for want of room and this conversation's prediction is
running, the prediction is stopped (the page asks for it again when the
reply is in). A prediction for an older draft is stopped when a newer
one is asked for, so the newest draft is never kept waiting behind it.
"""

from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from . import ledger, routes, you_talk_view, you_view
from .you_routes import _refusal, _words

router = APIRouter()

#: The places on the "You" page a refusal to start is said under.
SAID_AT = re.compile(r"#[a-z0-9-]{1,80}")
NOT_FOUND = "no longer there"


def _home(request: Request):
    return request.app.state.env.self_learn_home


def _asker(request: Request):
    from .inbox_routes import ask_runner

    return ask_runner(request)


def _keys(disc: str) -> tuple[str, str]:
    """The ask runner's keys for this conversation's reply and prediction."""
    return f"talk:{disc}", f"outcomes:{disc}"


def _render(request: Request, name: str, ctx: dict, status_code: int = 200) -> HTMLResponse:
    return routes._render(request, name, ctx, status_code=status_code)


async def _read(request: Request, disc: str) -> tuple[dict | None, str | None]:
    try:
        return await asyncio.to_thread(ledger.user_discussion, _home(request), disc), None
    except ledger.ReadFailed as exc:
        return None, str(exc)


async def _view(request: Request, disc: str) -> tuple[dict | None, str | None]:
    data, error = await _read(request, disc)
    if data is None:
        return None, error
    asker = _asker(request)
    say, predict = _keys(disc)
    return you_talk_view.build(data, asker.summary_view(say), asker.summary_view(predict)), None


async def _parts(request: Request, disc: str, *, flash: dict | None = None,
                 waiting: bool = False, status_code: int = 200) -> HTMLResponse:
    """The conversation's three live regions: what was said, the draft and
    what it would do. The page swaps each by its id."""
    view, error = await _view(request, disc)
    if view is None:
        return HTMLResponse(f'<p class="you-error" role="alert">{_gone(error)}</p>', status_code=409)
    return _render(request, "partials/you_talk_parts.html", {
        "v": view, "flash": flash, "waiting": waiting}, status_code=status_code)


def _gone(error: str | None) -> str:
    if error and NOT_FOUND in error:
        return "This conversation isn’t there any more."
    return "It could not read this conversation just now. Reload the page to try again."


async def _settle(request: Request, key: str) -> None:
    """Wait (briefly) for a stopped turn to finish ending."""
    asker = _asker(request)
    for _ in range(40):
        if not (asker.summary_view(key) or {}).get("running"):
            return
        await asyncio.sleep(0.05)


def _known(disc: str) -> bool:
    return you_view.DISC_ID.fullmatch(disc) is not None


def _no_such() -> HTMLResponse:
    return HTMLResponse("No such conversation.", status_code=404)


# ------------------------------------------------------------------ opening


@router.post("/you/talk/start")
async def start(request: Request, about: str | None = Form(None), ref: str | None = Form(None),
                words: str | None = Form(None), at: str | None = Form(None)) -> Response:
    """Open a conversation (or pick up the open one about the same thing)
    and go to it. With *words* (the box at the top), they are its first
    message."""
    target = at if at and SAID_AT.fullmatch(at) else "#you-talk-said"
    pattern = {"entry": you_view.BELIEF_ID, "guess": you_view.MOMENT_ID,
               "portrait": re.compile(r"\d{1,3}"), "unsure": re.compile(r"\d{1,3}")}.get(about or "")
    if about not in you_view.TALK_KINDS or (pattern and not (ref and pattern.fullmatch(ref))):
        return HTMLResponse("Unknown conversation.", status_code=400)
    text = None
    if words is not None and words.strip():
        text, problem = _words(words)
        if problem:
            return _refused(request, target, problem)
    result = await request.app.state.runner.run([
        "user-model", "discuss", "start", "--about", about, *([f"--ref={ref}"] if pattern else []), "--json"])
    disc = (result.evidence or {}).get("discussion")
    if not result.ok or not isinstance(disc, str) or not _known(disc):
        return _refused(request, target, _refusal(result, "It could not open that conversation."))
    url = f"/you/talk/{disc}"
    if text is not None:
        # Whether it started or not, the words wait on the conversation's
        # page: in the talk when they went, in its box when they did not.
        await _say(request, disc, text)
        url += "?from=box"
    return Response(status_code=200, headers={"HX-Redirect": url})


def _refused(request: Request, target: str, message: str) -> HTMLResponse:
    response = _render(request, "partials/you_said.html", {"error": message})
    response.headers["HX-Retarget"] = target
    response.headers["HX-Reswap"] = "innerHTML"
    return response


@router.get("/you/talk/{disc}", response_class=HTMLResponse)
async def page(request: Request, disc: str) -> HTMLResponse:
    if not _known(disc):
        return _render(request, "you_talk.html", {"v": None, "gone": _gone(NOT_FOUND)}, status_code=404)
    view, error = await _view(request, disc)
    if view is None:
        return _render(request, "you_talk.html", {"v": None, "gone": _gone(error), "detail": error},
                       status_code=404 if error and NOT_FOUND in error else 503)
    return _render(request, "you_talk.html", {"v": view, "flash": None, "waiting": False})


@router.get("/you/talk/{disc}/parts", response_class=HTMLResponse)
async def parts(request: Request, disc: str) -> HTMLResponse:
    if not _known(disc):
        return _no_such()
    return await _parts(request, disc)


@router.get("/you/talk/{disc}/live")
async def live(request: Request, disc: str) -> JSONResponse:
    """What is running for this conversation, from memory alone (no read):
    the page's fallback when the event stream is down."""
    if not _known(disc):
        return JSONResponse({}, status_code=404)
    asker = _asker(request)
    say, predict = (asker.summary_view(k) or {} for k in _keys(disc))
    return JSONResponse({"say": {"running": bool(say.get("running")), "text": say.get("text") or ""},
                         "outcomes": {"running": bool(predict.get("running"))}})


# ------------------------------------------------------------------- talking


async def _say(request: Request, disc: str, text: str) -> str | None:
    """Start the reply to *text*; the refusal in words, or None."""
    asker = _asker(request)
    say, predict = _keys(disc)
    if (asker.summary_view(say) or {}).get("running"):
        return "It is still answering. Send this when its answer is in."
    if asker.refusal(say) and (asker.summary_view(predict) or {}).get("running"):
        await asker.stop(predict)  # the talk comes first; the page asks for it again
        await _settle(request, predict)
    refused = await asker.start_command(
        say, ["user-model", "discuss", "say", disc, f"--words={text}", "--stream"],
        message=text, stream=True, channel="talk")
    if refused:
        return ("Two other answers are being written elsewhere just now. "
                "Send this again when one of them is done.")
    return None


@router.post("/you/talk/{disc}/say", response_class=HTMLResponse)
async def say(request: Request, disc: str, words: str | None = Form(None)) -> HTMLResponse:
    if not _known(disc):
        return _no_such()
    text, problem = _words(words)
    if problem is None and text is not None:
        problem = await _say(request, disc, text)
    if problem:
        return HTMLResponse(problem, status_code=409)
    return await _parts(request, disc)


@router.post("/you/talk/{disc}/retry", response_class=HTMLResponse)
async def retry(request: Request, disc: str) -> HTMLResponse:
    """Send their last message again, word for word (the engine knows it
    is the same and does not keep it twice)."""
    if not _known(disc):
        return _no_such()
    view, error = await _view(request, disc)
    if view is None:
        return HTMLResponse(_gone(error), status_code=409)
    said = view["said"]
    if not said or said[-1]["who"] != "you":
        return await _parts(request, disc)
    problem = await _say(request, disc, said[-1]["text"])
    if problem:
        return HTMLResponse(problem, status_code=409)
    return await _parts(request, disc)


@router.post("/you/talk/{disc}/stop", response_class=HTMLResponse)
async def stop(request: Request, disc: str) -> HTMLResponse:
    if not _known(disc):
        return _no_such()
    say, _predict = _keys(disc)
    await _asker(request).stop(say)
    await _settle(request, say)
    return await _parts(request, disc)


@router.post("/you/talk/{disc}/outcomes", response_class=HTMLResponse)
async def predict(request: Request, disc: str, draft: int | None = Form(None)) -> HTMLResponse:
    """Work out what the draft on the page would do, unless that is done
    or under way. A prediction still running for an older draft gives way."""
    if not _known(disc):
        return _no_such()
    view, error = await _view(request, disc)
    if view is None:
        return HTMLResponse(_gone(error), status_code=409)
    if view["outcomes"]["state"] not in ("pending", "failed") or view["draft"]["n"] != draft:
        return await _parts(request, disc)
    asker = _asker(request)
    _say_key, key = _keys(disc)
    if (asker.summary_view(key) or {}).get("running"):
        await asker.stop(key)
        await _settle(request, key)
    refused = await asker.start_command(key, ["user-model", "discuss", "outcomes", disc, "--json"],
                                        message=str(draft), channel="talk")
    return await _parts(request, disc, waiting=refused is not None)


# ------------------------------------------------------------ the draft


@router.post("/you/talk/{disc}/apply", response_class=HTMLResponse)
async def apply(request: Request, disc: str, draft: int | None = Form(None)) -> HTMLResponse:
    """Apply exactly the draft that was on their screen."""
    if not _known(disc):
        return _no_such()
    if draft is None:
        return HTMLResponse("Which draft?", status_code=400)
    before, _error = await _view(request, disc)
    result = await request.app.state.runner.run(
        ["user-model", "discuss", "apply", disc, f"--draft={draft}", "--json"])
    if not result.ok:
        return await _parts(request, disc, flash={
            "error": _refusal(result, "It could not apply the draft.")})
    shown = (before or {}).get("draft")
    now = [a for c in shown["cards"] if c["kind"] != "order" for a in c["after"]] if shown and shown["n"] == draft else []
    order = [c for c in shown["cards"] if c["kind"] == "order"] if shown and shown["n"] == draft else []
    return await _parts(request, disc, flash={
        "applied": _said(result, "Applied. The agents go by this from now on."), "now": now,
        "order": order[0]["moves"] if order else [],
        "gone": [b for c in (shown or {}).get("cards", []) if c["kind"] == "drop" for b in c["before"]]
        if shown and shown["n"] == draft else []})


def _said(result, fallback: str) -> str:
    message = (result.evidence or {}).get("message")
    return message.strip() if isinstance(message, str) and message.strip() else fallback


@router.post("/you/talk/{disc}/clear", response_class=HTMLResponse)
async def clear(request: Request, disc: str) -> HTMLResponse:
    if not _known(disc):
        return _no_such()
    result = await request.app.state.runner.run(["user-model", "discuss", "clear", disc, "--json"])
    if not result.ok:
        return await _parts(request, disc, flash={"error": _refusal(result, "It could not empty the draft.")})
    return await _parts(request, disc, flash={"said": _said(result, "The draft is empty again.")})


@router.post("/you/talk/{disc}/undo", response_class=HTMLResponse)
async def undo(request: Request, disc: str) -> HTMLResponse:
    if not _known(disc):
        return _no_such()
    result = await request.app.state.runner.run(["user-model", "discuss", "undo", disc, "--json"])
    if not result.ok:
        return await _parts(request, disc, flash={"error": _refusal(result, "It could not undo that.")})
    return await _parts(request, disc, flash={"said": _said(result, "Undone. It is as it was before."),
                                              "undone": True})
