"""Where everything of the You section is. The one place an address of it is
written, for the routes and, as ``you_links``, for the templates.

``/you`` is the front, ``/you/model`` all that self-learn has concluded. Each
part of that has an address of its own below it, which today leads to its place
on the one page (:data:`PARTS`), and stays the same when the part becomes a page."""

from __future__ import annotations

HOME = "/you"
MODEL = "/you/model"

#: Each part's name in its address, and where it is on today's page.
PARTS = {
    "portrait": "portrait",
    "questions": "unsure",
    "predictions": "foresight",
    "told": "told-fold",
    "dropped": "dropped-fold",
    "changed": "argued",
    "conversations": "you-talk-form",
}
#: What links kept from before point at (``/you#unsure``), and the part that is.
#: The browser never sends these, so ``static/you-forward.js`` passes them on.
LEGACY = {
    "portrait": "portrait", "unsure": "questions", "foresight": "predictions",
    "told": "told", "told-fold": "told", "dropped-fold": "dropped", "argued": "changed",
}


def part(name: str) -> str:
    return f"{MODEL}/{name}"


def conclusion(entry_id: str) -> str:
    return f"{MODEL}/{entry_id}"


def on_the_page(where: str) -> str:
    """Where on today's page the address ``/you/model/<where>`` leads: *where*
    is a part's name or a conclusion's id the caller has checked."""
    return f"{MODEL}#{PARTS[where]}" if where in PARTS else f"{MODEL}#belief-{where}"


def finding(finding_id: str) -> str:
    return f"{HOME}/findings/{finding_id}"


def earlier() -> str:
    return f"{HOME}/findings/earlier"


def conversation(disc: str) -> str:
    return f"{HOME}/talk/{disc}"


def about(kind: str, ref: str | None) -> str:
    """Where what a conversation is about can be seen."""
    if kind == "finding" and ref:
        return finding(ref)
    if kind == "entry" and ref:
        return conclusion(ref)
    return part({"unsure": "questions", "guess": "predictions"}.get(kind, "portrait"))
