"""Everything self-learn has concluded about the person (``/you/model/…``), why,
and where they can argue with it. Short pages, each with an address of its own
(:mod:`you_links`): the index, one conclusion, and one page for each other part.

One read, ``user-model`` (:func:`ledger.user_model`: the host service
first, then ``self-learn read user-model``), shaped by :mod:`you_view` and
laid out by :mod:`you_model_view`.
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
import logging
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse

from . import ledger, routes, you_links, you_model_view, you_view
from .inbox_routes import CONFIDENCE_WORDS
from .runner import RunResult

router = APIRouter()
log = logging.getLogger(__name__)

#: Longer than this is refused before any verb runs.
MAX_WORDS = 4000
TOO_LONG = f"That is longer than {MAX_WORDS:,} characters; say it in fewer words."
#: When a verb printed no message of its own.
DONE_WORDS = {
    "right": "Noted. Self-learn goes on using this, now as something you agreed with.",
    "not-me": "Self-learn no longer concludes this.",
    "words": "Self-learn now uses your wording.",
    "restore": "Self-learn concludes this again.",
    "undo": "Self-learn restored the previous wording.",
    "tell": "Noted. Self-learn uses this from now on.",
    "fair": "Noted. What self-learn concluded in its place stands, now as something you agreed with.",
    "back": "What you had settled stands again.",
}
#: What a question or a paragraph that is no longer there, or reads differently, says to
#: who wrote about it as it was. Nothing is sent.
MOVED = {
    "unsure": "Self-learn has changed this question since you opened the page, so nothing was sent. Your words are still here. "
              "Reload the page to see the questions as they are now.",
    "portrait": "Self-learn has rewritten this paragraph since you opened the page, so no conversation was started. "
                "Reload the page to see the paragraphs as they are now.",
}
#: Two of them read the same and have no id, or the list is damaged: nothing is sent.
UNSURE = {
    "unsure": "Self-learn cannot tell these questions apart yet. Your words could go to the wrong one, so nothing was sent.",
    "portrait": "Self-learn cannot tell these paragraphs apart yet. The conversation could be about the wrong one, so none was started.",
}
UNREAD = "Self-learn could not look up what you are answering just now, so nothing was sent. Try again in a moment."


def _home(request: Request):
    return request.app.state.env.self_learn_home


async def _view(request: Request) -> tuple[dict | None, str | None]:
    try:
        data = await asyncio.to_thread(ledger.user_model, _home(request))
    except ledger.ReadFailed as exc:
        log.warning("the user-model read failed: %s", exc)
        return None, str(exc)
    return you_view.build(data), None


async def placed(request: Request, about: str, key: str, mark: str | None) -> tuple[str | None, str | None]:
    """Where the question or paragraph they answered stands now (`you_view.place`),
    or why nothing is sent."""
    view, _error = await _view(request)
    if view is None:
        return None, UNREAD
    place, sure = you_view.place(view, about, key, mark)
    return place, None if place is not None else MOVED[about] if sure else UNSURE[about]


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


# --------------------------------------------------------------- the pages


async def _page(request: Request, name: str, template: str, make) -> HTMLResponse:
    """One page of the model: *make* lays it out from the view (None: there is
    no such thing). *name* is its part, for the line at the top."""
    view, error = await _view(request)
    page = make(view) if view is not None else None
    missing = view is not None and page is None
    again = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    ctx = {"view": view, "read_error": error, "page": page, "part": name, "parts": you_model_view.nav(view),
           "picked": bool(request.query_params.get("open")) and bool((page or {}).get("open")), "again": again, "confidence_words": CONFIDENCE_WORDS}
    return _render(request, "you_model.html" if error or missing else template, ctx, status_code=503 if error else 404 if missing else 200)


@router.get("/you/model", response_class=HTMLResponse)
async def model(request: Request, chosen: str | None = Query(None, alias="open"), at: str | None = None) -> HTMLResponse:
    return await _page(request, "conclusions", "you_model_index.html", lambda v: you_model_view.index(v, chosen, at))


@router.get("/you/model/portrait", response_class=HTMLResponse)
async def portrait(request: Request, chosen: str | None = Query(None, alias="open")) -> HTMLResponse:
    return await _page(request, "portrait", "you_model_portrait.html", lambda v: you_model_view.portrait(v, chosen))


@router.get("/you/model/questions", response_class=HTMLResponse)
async def questions(request: Request, chosen: str | None = Query(None, alias="open")) -> HTMLResponse:
    return await _page(request, "questions", "you_model_questions.html", lambda v: you_model_view.questions(v, chosen))


@router.get("/you/model/predictions", response_class=HTMLResponse)
async def predictions(request: Request, result: str | None = None, case: str | None = None, at: str | None = None) -> HTMLResponse:
    return await _page(request, "predictions", "you_model_predictions.html",
                       lambda v: {"f": you_model_view.predictions(v, result, case, at)})


@router.get("/you/model/told", response_class=HTMLResponse)
async def told(request: Request, at: str | None = None) -> HTMLResponse:
    return await _page(request, "told", "you_model_told.html", lambda v: {"rows": v["yours"], "at": at})


@router.get("/you/model/dropped", response_class=HTMLResponse)
async def dropped(request: Request, at: str | None = None) -> HTMLResponse:
    return await _page(request, "dropped", "you_model_dropped.html", lambda v: you_model_view.dropped(v, at))


@router.get("/you/model/changed", response_class=HTMLResponse)
async def changed(request: Request, chosen: str | None = Query(None, alias="open")) -> HTMLResponse:
    return await _page(request, "changed", "you_model_changed.html", lambda v: you_model_view.argued(v, chosen))


@router.get("/you/model/conversations", response_class=HTMLResponse)
async def conversations(request: Request, chosen: str | None = Query(None, alias="open")) -> HTMLResponse:
    return await _page(request, "conversations", "you_model_conversations.html", lambda v: you_model_view.conversations(v, chosen))


@router.get("/you/model/{entry_id}", response_class=HTMLResponse)
async def conclusion(request: Request, entry_id: str, side: str | None = None, show: str | None = None,
                     case: str | None = None, at: str | None = None, file: str | None = None,
                     source: str | None = Query(None, alias="from")) -> HTMLResponse:
    """One conclusion, or a perspective, or one that was dropped."""
    told = await _told(request, case) if show == "decisions" and case else None

    def make(view: dict) -> dict | None:
        _where, found = you_view.find(view, entry_id)
        return None if found is None else you_model_view.conclusion(
            view, found, side=side, show=show, case=case, at=at, source=source, told=told, file=file == "1")

    return await _page(request, "conclusions", "you_model_conclusion.html", make)


async def _told(request: Request, case: str) -> dict | None:
    """What the agent wrote about one of its decisions; None when that cannot be read."""
    from .decision_routes import _case

    return (await _case(request, case, None))[0]


# ------------------------------------------------------------- on a conclusion


async def _after(request: Request, *, old_id: str, new_id: str | None,
                 message: str, undo: str | None, title: str | None, sent: str | None = None,
                 undone: str | None = None) -> HTMLResponse:
    """The conclusion again, as it stands now, with what the act did. In other
    words it is another one, and the page's address follows it. *sent* are the
    words that were taken, so that what was written since is kept; *undone* is
    the wording that was taken back, and what was written under it is kept too."""
    view, _error = await _view(request)
    _kind, found = you_view.find(view, new_id or old_id) if view is not None else (None, None)
    after = {"message": message, "undo": undo, "old_id": old_id, "title": (title or "").strip()[:300] or None, "sent": sent,
             "called": _called(title, view),
             "new_id": new_id, "undone": undone, "unread": view is None}
    page = None
    if view is not None and found is not None:
        asked = parse_qs(urlsplit(request.headers.get("HX-Current-URL", "")).query)
        page = you_model_view.conclusion(view, found, source=(asked.get("from") or [None])[0])
    response = _render(request, "partials/you_model_one.html", {"view": view, "page": page, "after": after, "confidence_words": CONFIDENCE_WORDS})
    if page is not None:
        response.headers["HX-Replace-Url"] = page["here"]
    return response


def _called(title: str | None, view: dict | None) -> str | None:
    """What an act was about, posted as it was written, for reading."""
    return you_view.in_words((title or "").strip()[:300], view["titles"] if view else {}) or None


def _new_id(result: RunResult) -> str | None:
    entry = (result.evidence or {}).get("entry")
    if isinstance(entry, dict):
        entry = entry.get("id")
    return entry if isinstance(entry, str) and you_view.BELIEF_ID.fullmatch(entry) else None


@router.post("/you/belief/{belief_id}/answer", response_class=HTMLResponse)
async def answer(request: Request, belief_id: str, verdict: str | None = Form(None),
                 words: str | None = Form(None), title: str | None = Form(None)) -> HTMLResponse:
    if not you_view.BELIEF_ID.fullmatch(belief_id):
        return HTMLResponse("No such conclusion.", status_code=404)
    said_at, text = f"#said-{belief_id}", None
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
        return _refused_at(request, said_at, _refusal(result, "Self-learn could not record that."))
    new_id = _new_id(result) if done == "words" else None
    if new_id == belief_id:  # no other wording came of it
        new_id = None
    return await _after(request, old_id=belief_id, new_id=new_id, message=_said(result, done),
                        undo=belief_id if done == "not-me" or new_id else None, title=title, sent=text)


@router.post("/you/belief/{belief_id}/restore", response_class=HTMLResponse)
async def restore(request: Request, belief_id: str, title: str | None = Form(None),
                  undo_reword: str | None = Form(None)) -> HTMLResponse:
    """A dropped conclusion back; or, with *undo_reword*, the wording that was
    just written in its place taken back again, and nothing else."""
    if not you_view.BELIEF_ID.fullmatch(belief_id):
        return HTMLResponse("No such conclusion.", status_code=404)
    # An empty field arrives as None. Without the flag the verb would keep both wordings.
    if "undo_reword" in await request.form() and (
            undo_reword is None or undo_reword == belief_id or not you_view.BELIEF_ID.fullmatch(undo_reword)):
        return HTMLResponse("Unknown wording.", status_code=400)
    flags = ["--undo-reword", undo_reword] if undo_reword else []
    result = await request.app.state.runner.run(["user-model", "restore", belief_id, *flags, "--json"])
    if not result.ok:
        return _refused_at(request, f"#said-{belief_id}", _refusal(
            result, "Self-learn could not undo your rewording." if undo_reword else "Self-learn could not put that back."))
    return await _after(request, old_id=belief_id, new_id=None, message=_said(result, "undo" if undo_reword else "restore"),
                        undo=None, title=title, undone=undo_reword)


@router.post("/you/argued/{case_id}/{word}", response_class=HTMLResponse)
async def argued(request: Request, case_id: str, word: str, title: str | None = Form(None)) -> HTMLResponse:
    """Their word on something they had settled that a case has changed:
    ``fair``, or ``back`` to what they had. The page's body is drawn again, with
    what the act did, then the next change if one waits."""
    if not you_view.ARGUED_ID.fullmatch(case_id) or word not in ("fair", "back"):
        return HTMLResponse("No such change.", status_code=404)
    result = await request.app.state.runner.run(
        ["user-model", "answer", case_id, "--verdict", "right", "--json"] if word == "fair"
        else ["user-model", "restore", case_id, "--json"])
    if not result.ok:
        return _refused_at(request, f"#said-{case_id}", _refusal(result, "Self-learn could not record that."))
    view, _error = await _view(request)
    after = {"message": _said(result, word), "called": _called(title, view)}
    response = _render(request, "partials/you_model_changed.html", {
        "view": view, "page": you_model_view.argued(view, None) if view is not None else None, "after": after, "picked": False})
    response.headers["HX-Replace-Url"] = you_links.part("changed")
    return response


# ------------------------------------------------------------ telling, asking


@router.post("/you/talk", response_class=HTMLResponse)
async def talk(request: Request, words: str | None = Form(None)) -> HTMLResponse:
    """Telling self-learn something from the box on the index: kept at once, in the
    person's words. (Talking it over from the same box opens a
    conversation: ``/you/talk/start``.)"""
    said_at = "#you-talk-said"
    text, problem = _words(words)
    if problem:
        return _refused_at(request, said_at, problem)
    result = await request.app.state.runner.run(["user-model", "tell", f"--words={text}", "--json"])
    if not result.ok:
        return _refused_at(request, said_at, _refusal(result, "Self-learn could not record that."))
    return _render(request, "partials/you_said.html", {
        "told": _said(result, "tell"), "done_key": "talk", "done_was": text})


@router.post("/you/unsure/{key}/tell", response_class=HTMLResponse)
async def unsure_tell(request: Request, key: str, words: str | None = Form(None), reads: str | None = Form(None)) -> HTMLResponse:
    """Saying something about an open question: told, in the person's own words,
    like the box on the index. *key* names the question and *reads* is how it
    read to them; when it is gone or reads differently nothing is sent."""
    if not you_view.PART_KEY.fullmatch(key):
        return HTMLResponse("No such question.", status_code=404)
    said_at = "#unsure-said"
    text, problem = _words(words)
    if problem is None:
        _place, problem = await placed(request, "unsure", key, reads)
    if problem:
        return _refused_at(request, said_at, problem)
    result = await request.app.state.runner.run(["user-model", "tell", f"--words={text}", "--json"])
    if not result.ok:
        return _refused_at(request, said_at, _refusal(result, "Self-learn could not record that."))
    return _render(request, "partials/you_said.html", {
        "told": _said(result, "tell"), "done_key": f"unsure-{key}", "done_was": text})
