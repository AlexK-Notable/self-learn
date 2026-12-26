"""Where everything of the You section is. The one place an address of it is
written, for the routes and, as ``you_links``, for the templates.

``/you`` is the front, ``/you/model`` all that self-learn has concluded, and each
part of that has a page below it (:data:`PARTS`), as every conclusion has."""

from __future__ import annotations

from urllib.parse import urlencode

HOME = "/you"
MODEL = "/you/model"

#: The parts that have a page of their own, by their name in its address.
PARTS = ("portrait", "questions", "predictions", "told", "dropped", "changed", "conversations")
#: Where links kept from when everything was on one page (``/you#unsure``,
#: ``/you/model#unsure``) lead now. The browser never sends that part, so
#: ``static/you-forward.js`` passes them on; it does ``#belief-…`` and
#: ``#noticed-…`` (a subject, by its place) by itself.
LEGACY = {
    **{name: f"{MODEL}/{name}" for name in PARTS},
    "unsure": f"{MODEL}/questions", "foresight": f"{MODEL}/predictions", "told-fold": f"{MODEL}/told",
    "dropped-fold": f"{MODEL}/dropped", "argued": f"{MODEL}/changed", "you-talk-form": f"{MODEL}#you-talk-form",
    "noticed": f"{MODEL}?open=noticed", "how-you-decide": f"{MODEL}?open=perspectives",
}


def part(name: str) -> str:
    return f"{MODEL}/{name}"


def conclusion(entry_id: str) -> str:
    return f"{MODEL}/{entry_id}"


def finding(finding_id: str) -> str:
    return f"{HOME}/findings/{finding_id}"


def earlier() -> str:
    return f"{HOME}/findings/earlier"


def conversation(disc: str) -> str:
    return f"{HOME}/talk/{disc}"


def about(kind: str, ref: str | None, key: str | None = None) -> str:
    """Where what a conversation is about can be seen: a question or a paragraph
    by its *key* (``you_view.part_key``), since another can have its place."""
    if kind == "finding" and ref:
        return finding(ref)
    if kind == "entry" and ref:
        return conclusion(ref)
    if kind == "guess" and ref:
        return part("predictions") + "?" + urlencode({"case": ref})
    if kind in ("unsure", "portrait") and key:
        return part("questions" if kind == "unsure" else "portrait") + "?" + urlencode({"open": key})
    return MODEL
