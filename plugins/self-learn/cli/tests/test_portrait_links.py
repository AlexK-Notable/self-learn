"""Tying conclusions to the principles they go with (S-NEXT-perspectives, 02 §3a.19).

What would hurt: a tie that outlives what it was about; the person's choice
undone, moved to a line they never chose, or lost without a word; a stretch
passed off as support; nights spent on what cannot be placed; or a tie that
finds its way into the evidence or into what the agents are told."""

from __future__ import annotations

import json
import re

import pytest

from self_learn import user_model
from self_learn.portrait import challenge, discuss, links, moments, page, view, voice
from test_portrait import home, seed  # noqa: F401  (home is a fixture)
from test_portrait_fit import add, held

NEW = ("perspectives", "unplaced", "tie_notices", "placing")


def principle(home, title, **extra):  # noqa: F811
    return user_model.revise(home, lambda c: user_model.fresh_entry(
        c, "F", title=title, because="So it lasts.", about="quality", ref="x", **extra), by="distiller", message="seed")["id"]


def edit(home, entry, **fields):  # noqa: F811
    """What the nightly rewording does: another text under the same id."""
    user_model.revise(home, lambda c: user_model._find(c, entry)[1].update(fields), by="distiller", message="edit")


def store(home, *rows):  # noqa: F811
    moments.append(home, challenge.path(home), list(rows), subject="ties")


def job(home, of, *to, alone=None, **extra):  # noqa: F811
    """What a night answered about *of*: ``(principle, "supports" | "limits" | "stretch")``."""
    containers = user_model.show(home)["containers"]
    now = {e["id"]: e for c in containers.values() for e in c}
    return {"op": "links", "at": "2026-01-02T03:00:00+00:00", "by": "self-learn", "of": of, "reads": now[of]["title"],
            "mark": links.conclusion_mark(now[of]), "alone": alone,
            "to": [{"id": p, "reads": now[p]["title"], "mark": links.principle_mark(now[p]), "why": "Both are about binding.",
                    **({"how": "limits", "said": False} if how == "limits" else {"how": "supports", "stretch": how == "stretch"})}
                   for p, how in to],
            "among": {e["id"]: links.principle_mark(e) for e in containers["F"] if e["status"] == "CURRENT"}, **extra}


def mine(home, n, of, under, how="supports", cancels=(), why=None):  # noqa: F811
    """The *n*th decision of the person's own."""
    now = held(home)
    return {"op": "placed", "id": f"tie-{n:08x}", "at": "2026-01-03T10:00:00+00:00", "by": "you", "of": of, "reads": now[of]["title"],
            "mark": links.conclusion_mark(now[of]), "under": under, "under_reads": now[under]["title"],
            "under_mark": links.principle_mark(now[under]) if now[under]["status"] == "CURRENT" else None,
            "how": how, "why": why, "cancels": [f"tie-{c:08x}" for c in cancels]}


def shown(home):  # noqa: F811
    """The ties on the page, by the two titles; the reasons of what has none; and what else is told."""
    data, names = page.data(home), {i: e["title"] for i, e in held(home).items()}
    ties = {(names[t["id"]], side, names[p["id"]], t["by"]) for p in data["perspectives"] for side in ("supports", "limits", "stretches")
            for t in p[side]}
    everything = [*data["unplaced"], *data["tie_notices"],
                  *({"text": t[k]} for p in data["perspectives"] for s in ("supports", "limits", "stretches") for t in p[s] for k in ("sentence", "note") if t[k])]
    for told in everything:
        assert told["text"] and voice.faults("it", told["text"]) == [], told
    tied = {t["id"] for p in data["perspectives"] for side in ("supports", "limits", "stretches") for t in p[side]}
    loose = {u["id"] for u in data["unplaced"]}
    standing = {e["id"] for g in data["groups"] for e in g["items"]} | {e["id"] for e in data["yours"]}
    assert not tied & loose and tied | loose == standing  # each conclusion is in one of the two, never in both
    placing = data["placing"]
    assert sum(placing.values()) == len(standing)
    return ties, {names[u["id"]]: u["reason"] for u in data["unplaced"]}, sorted((names[n["id"]], n["reason"]) for n in data["tie_notices"])


# ------------------------------------------------------------------ the reading

C, P, Q, R = "You rebind", "You fix causes", "You use good tools", "You repair the root"

#: What was stored, what happened since, and what the page then shows: the ties, what has none and why, what else is told.
#: ``c``, ``p`` and ``q`` are the conclusion and two principles; ``r`` is what ``p`` became.
READING = {
    "a support": (lambda h, x: [job(h, x.c, (x.p, "supports"))], None, {(C, "supports", P, "self-learn")}, {}, []),
    "a limit": (lambda h, x: [job(h, x.c, (x.p, "limits"))], None, {(C, "limits", P, "self-learn")}, {}, []),
    "a stretch is never support": (
        lambda h, x: [job(h, x.c, (x.p, "stretch"))], None, {(C, "stretches", P, "self-learn")}, {}, []),
    "alone": (lambda h, x: [job(h, x.c, alone="Nothing here is about binding.")], None, set(), {C: "alone"}, []),
    "never asked about": (lambda h, x: [mine(h, 1, x.c, x.p, "none")], None, set(), {C: "taken_off"}, []),
    "the later answer counts": (
        lambda h, x: [job(h, x.c, (x.p, "supports")), job(h, x.c, (x.q, "limits"))], None, {(C, "limits", Q, "self-learn")}, {}, []),
    "the conclusion was reworded": (
        lambda h, x: [job(h, x.c, (x.p, "supports"))], lambda h, x: edit(h, x.c, title="You sew"), set(), {"You sew": "reworded"}, []),
    "an answer of alone was about other words": (
        lambda h, x: [job(h, x.c, alone="Nothing fits.")], lambda h, x: edit(h, x.c, limits="Except toys."), set(), {C: "reworded"}, []),
    "the principle got a limit, one of two": (
        lambda h, x: [job(h, x.c, (x.p, "limits"), (x.q, "supports"))], lambda h, x: edit(h, x.p, limits="Except toys."),
        {(C, "supports", Q, "self-learn")}, {}, [(C, "reworded")]),
    "only a capital changed": (
        lambda h, x: [job(h, x.c, (x.p, "supports"))], lambda h, x: edit(h, x.p, title="You fix Causes."),
        {(C, "supports", "You fix Causes.", "self-learn")}, {}, []),
    "the principle was dropped": (
        lambda h, x: [job(h, x.c, (x.p, "supports"))], lambda h, x: x.drop(x.p), set(), {C: "perspective_gone"}, []),
    "the principle was dropped, one of two": (
        lambda h, x: [job(h, x.c, (x.p, "supports"), (x.q, "supports"))], lambda h, x: x.drop(x.p),
        {(C, "supports", Q, "self-learn")}, {}, [(C, "perspective_gone")]),
    "a replacement is another line to the job": (
        lambda h, x: [job(h, x.c, (x.p, "supports"))], lambda h, x: x.replace(x.p, R), set(), {C: "reworded"}, []),
    "theirs follows to the one replacement": (
        lambda h, x: [mine(h, 1, x.c, x.p)], lambda h, x: x.replace(x.p, R), {(C, "supports", R, "you")}, {}, []),
    "theirs follows the conclusion too": (
        lambda h, x: [mine(h, 1, x.c, x.p, "limits")], lambda h, x: x.replace(x.c, "You sew"), {("You sew", "limits", P, "you")}, {}, []),
    "theirs sleeps when the principle is dropped": (
        lambda h, x: [mine(h, 1, x.c, x.p)], lambda h, x: x.drop(x.p), set(), {C: "yours_sleeps"}, []),
    "theirs sleeps beside another tie, and says so": (
        lambda h, x: [mine(h, 1, x.c, x.p), job(h, x.c, (x.q, "supports"))], lambda h, x: x.drop(x.p),
        {(C, "supports", Q, "self-learn")}, {}, [(C, "yours_sleeps")]),
    "a placement leaves the job's other ties": (
        lambda h, x: [job(h, x.c, (x.p, "supports")), mine(h, 1, x.c, x.q)], None,
        {(C, "supports", P, "self-learn"), (C, "supports", Q, "you")}, {}, []),
    "a placed pair is as they put it": (
        lambda h, x: [mine(h, 1, x.c, x.p, "limits"), job(h, x.c, (x.p, "supports"))], None, {(C, "limits", P, "you")}, {}, []),
    "a pair they ruled out never shows": (
        lambda h, x: [mine(h, 1, x.c, x.p, "none"), job(h, x.c, (x.p, "supports"), (x.q, "supports"))], None,
        {(C, "supports", Q, "self-learn")}, {}, []),
    "nor under what the principle became": (
        lambda h, x: [mine(h, 1, x.c, x.p, "none"), x.replace(x.p, R), job(h, x.c, (x.r, "supports"))][::2], None, set(), {C: "taken_off"}, []),
    "a cancelled placement stays cancelled": (
        lambda h, x: [mine(h, 1, x.c, x.p), mine(h, 2, x.c, x.q, "none", cancels=[1])], None, set(), {C: "taken_off"}, []),
    "nor does what a changed mind took the place of": (
        lambda h, x: [mine(h, 1, x.c, x.p), mine(h, 2, x.c, x.q, "limits", cancels=[1])], None, {(C, "limits", Q, "you")}, {}, []),
    "two of theirs meet in one line: the later one": (
        lambda h, x: [mine(h, 1, x.c, x.p), mine(h, 2, x.c, x.q, "limits")], lambda h, x: (x.replace(x.p, R), x.join(x.q, x.r)),
        {(C, "limits", R, "you")}, {}, []),
    "a perspective they said in their own words is one no more": (
        lambda h, x: [mine(h, 1, x.c, x.p)], lambda h, x: page.answer(h, x.p, words="You fix what broke"), set(),
        {C: "yours_sleeps", "You fix what broke": "waiting"}, []),
    "the conclusion became a principle": (
        lambda h, x: [mine(h, 1, x.c, x.p)], lambda h, x: x.join(x.c, x.q), set(), {}, [(C, "yours_sleeps")]),
    "a damaged row": (
        lambda h, x: [job(h, x.c, (x.p, "supports")), job(h, x.c, (x.q, "supports"), to=[{"id": x.q}]), job(h, x.c, to="x"),
                      mine(h, 1, x.c, x.p, "none") | {"id": 7}, mine(h, 2, x.c, x.p, "sideways")], None,
        {(C, "supports", P, "self-learn")}, {}, []),
}


class World:
    """One conclusion and two principles, and what can happen to them."""

    def __init__(self, home):  # noqa: F811
        self.home, ids = home, seed(home)
        self.c, self.p, self.q = add(home, *ids, title=C), principle(home, P), principle(home, Q)

    def drop(self, entry):
        user_model.lapse_entry(self.home, entry, changed_condition="It did not last.", by="overseer")

    def join(self, entry, into):
        user_model.lapse_entry(self.home, entry, consolidated_into=into, by="overseer")

    def replace(self, entry, title):
        self.r = principle(self.home, title) if entry in (self.p, self.q) else add(self.home, title=title)
        self.join(entry, self.r)


@pytest.mark.parametrize("stored, since, ties, loose, told", READING.values(), ids=READING)
def test_what_counts_is_worked_out_when_it_is_read(home, stored, since, ties, loose, told):  # noqa: F811
    world = World(home)
    store(home, *stored(home, world))
    if since:
        before = challenge.path(home).read_bytes()
        since(home, world)
        assert challenge.path(home).read_bytes() == before  # nobody has to update a tie
    assert shown(home) == (ties, loose, told)


def test_a_choice_of_theirs_says_when_the_words_have_changed_since(home):  # noqa: F811
    x = World(home)
    store(home, mine(home, 1, x.c, x.p, why="Binding is the cause here."), mine(home, 2, x.c, x.q, "limits"))
    (support,), (limit,) = (p[side] for p, side in zip(page.data(home)["perspectives"], ("supports", "limits")))
    assert support["sentence"] == "Binding is the cause here." and support["note"] is None and support["by"] == "you"
    assert limit["said"] is None and limit["sentence"]  # nobody looked whether the principle names it
    edit(home, x.p, limits="Except toys.")
    (support,) = page.data(home)["perspectives"][0]["supports"]
    assert "before" in support["note"]


def split(home, entry, kind, *titles):  # noqa: F811
    """A draft of theirs that puts *titles* in place of *entry*, applied; the conversation, to undo it in."""
    disc = discuss.start(home, "entry", entry)["discussion"]
    entries = [{"key": t, "from": [entry], "kind": kind, "title": t, "because": "Two things.", "limits": None, "about": "quality",
                "moments": [], "against": []} for t in titles]
    discuss._append(home, disc, {"op": "said", "who": "you", "text": "two things"}, {"op": "draft", "n": 1, "draft": {"entries": entries}},
                    subject="seed")
    discuss.apply(home, disc, 1)
    return disc


def test_nobody_chooses_for_them_when_a_line_is_split(home):  # noqa: F811
    x = World(home)
    store(home, mine(home, 1, x.c, x.p), mine(home, 2, x.c, x.q, "none"), job(home, x.c, alone="Nothing else fits."))
    whole = {(C, "supports", P, "you")}
    assert shown(home) == (whole, {}, [])
    disc = split(home, x.p, "principle", "You fix books", "You fix toys")
    assert shown(home) == (set(), {C: "yours_sleeps"}, [])
    (loose,) = page.data(home)["unplaced"]
    assert "“You fix books” and “You fix toys”" in loose["text"] and loose["under"] == x.p
    store(home, mine(home, 3, x.c, held(home, x.p)["changed_condition"].partition(":")[2]))  # they say which
    assert shown(home) == ({(C, "supports", "You fix books", "you")}, {}, [])
    discuss.undo(home, disc)
    assert shown(home) == (whole, {}, [(C, "yours_sleeps")])
    disc = split(home, x.q, "principle", "You use good glue", "You use good thread")
    store(home, job(home, x.c, *((e["id"], "supports") for e in user_model.show(home)["containers"]["F"] if "You use good " in e["title"]
                                 and e["status"] == "CURRENT" and e["id"] != x.q)))
    assert shown(home)[0] == whole  # what they ruled out stays out in both halves
    discuss.undo(home, disc)
    split(home, x.c, "belief", "You rebind books", "You rebind toys")
    assert shown(home)[1] == dict.fromkeys(("You rebind books", "You rebind toys"), "yours_sleeps")


def test_the_page_says_when_a_support_also_speaks_against(home):  # noqa: F811
    ids = seed(home)
    c, p = add(home, *ids[:3], title=C), principle(home, P, against=ids[1:])
    store(home, job(home, c, (p, "supports")))
    assert page.data(home)["perspectives"][0]["supports"][0]["counts_against"] == 2


def test_without_rows_nothing_is_different(home):  # noqa: F811
    x = World(home)
    before, prompt = page.data(home), view.for_agents(home)
    assert [before[k] for k in NEW] == [None, [], [], None]
    model = user_model._doc_path(home).read_bytes()
    store(home, job(home, x.c, (x.p, "supports")), mine(home, 1, x.c, x.q))
    after = page.data(home)
    assert after["perspectives"]  # the rows are read
    assert {k: v for k, v in after.items() if k not in NEW} == {k: v for k, v in before.items() if k not in NEW}
    assert view.for_agents(home) == prompt and user_model._doc_path(home).read_bytes() == model
    assert challenge.rows(home) == []
