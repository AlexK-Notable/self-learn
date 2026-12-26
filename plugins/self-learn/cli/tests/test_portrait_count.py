"""How many lines the model of the user holds, and bringing two together (S-253).

What would hurt: a model that only ever grows; a line that goes without a reason
the person can read, or takes what spoke against it along; a true line told to
the agents as no longer held; or a put-back that costs a second line."""

from __future__ import annotations

import json

import pytest

from self_learn import user_model
from self_learn.portrait import challenge, discuss, distil, fit, misses, moments, page, view, voice
from test_portrait import ACTS, S1, home, model, seed  # noqa: F401  (home is a fixture)
from test_portrait_challenge import case, later
from test_portrait_fit import add, held
from test_portrait_misses import WHY as LEARNED, left, line, lines, missed, rethink, ruled, ruling, shown  # noqa: F401  (line is a fixture)
from test_portrait_misses_guards import draft
from test_portrait_seams import stored

WHY = "Both say that you want a book to last."
BOTH = {"do": "belief", "key": "both", "title": "You want books to last", "because": "You said so.", "about": "quality", **ACTS}


@pytest.fixture(autouse=True)
def merging(monkeypatch):
    """It ships off (`test_merging_ships_off`); most of this file is about what it does when on."""
    ships = distil.MERGING
    monkeypatch.setattr(distil, "MERGING", True)
    return ships


def state(home):  # noqa: F811
    return user_model.show(home)["containers"], moments.load(home).moments


def told(home, upto=None):  # noqa: F811
    """What a rethink is told about how many lines there are."""
    text = distil._prompt(home, *state(home), upto)
    return text.split("HOW MANY LINES STAND")[1].split("\n\n")[0]


def faults(home, *changes, hold=()):  # noqa: F811
    return " ".join(distil.check(rethink(changes=changes), *state(home), hold=set(hold)))


def fold(line, into, why=WHY):
    return {"do": "drop", "id": line, "into": into, "why": why}


def reworded(home, old, title="You sew by hand"):  # noqa: F811
    """The line that a rethink writes in place of *old*."""
    distil._apply(home, rethink(changes=[{**BOTH, "title": title, "moments": held(home, old)["moments"], "replaces": [old]}]),
                  state(home)[1], "2026")
    return held(home, old)["changed_condition"].removeprefix("consolidated-into:")


# --------------------------------------------------------------- what it is told


def test_a_rethink_is_told_how_many_stand_and_which_rest_on_little(home, monkeypatch):  # noqa: F811
    monkeypatch.setattr(distil, "BELIEFS", 2)
    a, b, c, d = seed(home)
    known_for = add(home, a, b, c, title="You sew")
    thin = add(home, d, title="You wax the thread")
    twin = add(home, a, b, title="You sew by hand")
    missed(home, went_by=[known_for])
    text = told(home)
    assert "3 beliefs" in text and "about 2" in text
    assert f"- {thin} You wax the thread (one moment)" in text and f"- {twin} You sew by hand (two moments)" in text
    assert f"- {known_for} " not in text
    assert text.split("came up: ")[1].split("\n")[0] == f"{thin}, {twin}"
    assert f"- {twin}: 2 of its 2 moments also stand behind {known_for}" in text
    # A look at the past is not told what came of using the model.
    assert "(one moment)" in told(home, "2026-01-31") and "gone by" not in told(home, "2026-01-31")


def test_a_line_that_is_theirs_is_not_offered(home):  # noqa: F811
    ids = seed(home)
    mine, other = add(home, ids[0], title="You sew"), add(home, ids[0], title="You sew by hand")
    page.answer(home, mine, verdict="right")
    text = told(home)
    assert f"- {mine}" not in text and f"came up: {other}\n" in text and f"- {other}: 1 of its 1 moments also stand behind {mine}" in text


def test_lines_that_share_evidence_are_told_by_the_smaller_one(home):  # noqa: F811
    ids = seed(home, 8)
    mine, wide = add(home, *ids[:2], title="You sew"), add(home, *ids[:6], title="You want books to last")
    page.answer(home, mine, verdict="right")
    assert f"- {mine}: 2 of its 2 moments also stand behind {wide} ({mine} is theirs and stays)" in told(home)
    other = add(home, ids[5], ids[6], title="You stitch")
    assert f"- {other}: 1 of its 2 moments also stand behind {wide}\n" in told(home) + "\n"
    draft(home, wide, days=20)
    assert "also stand behind" not in told(home)  # nothing can go into a line they are changing, nor can it go


def test_the_number_never_changes_what_is_asked(home, monkeypatch):  # noqa: F811
    for i in seed(home):
        add(home, i, title=f"You bind {i}")
    asked = []
    for aim in (3, 4, 50):
        monkeypatch.setattr(distil, "BELIEFS", aim)
        asked.append(told(home).replace(f"about {aim})", ""))
    assert asked[0] == asked[1] == asked[2] and "most clearly say the same" in asked[0]
    assert "in the person's own words" in distil.JOIN


def test_what_went_by_a_line_counts_for_the_one_that_took_its_place(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    a, b = add(home, *ids[:3], title="You sew"), add(home, *ids[1:], title="You stitch")
    missed(home, went_by=[a])
    assert told(home).split("came up: ")[1].split("\n")[0] == b
    model(monkeypatch, rethink(changes=[{**BOTH, "moments": ids, "replaces": [a, b], "why": WHY}]))
    distil.distil(home)
    assert "1 beliefs" in told(home) and "came up" not in told(home)


def test_more_lines_than_the_aim_are_never_taken_away_by_count(home, monkeypatch):  # noqa: F811
    monkeypatch.setattr(distil, "BELIEFS", 1)
    entries = [add(home, i, title=f"You bind {i}") for i in seed(home)]
    model(monkeypatch, rethink())
    distil.distil(home)
    assert [held(home, i)["status"] for i in entries] == ["CURRENT"] * 4


# --------------------------------------------------------------- one into another


@pytest.mark.parametrize("confirmed", [False, True])
def test_a_line_goes_into_one_that_says_it_already(home, monkeypatch, confirmed):  # noqa: F811
    ids = seed(home, 6)
    wide = add(home, *ids[:3], title="You want books to last", **ACTS)
    narrow = add(home, ids[2], ids[3], against=[ids[4]], title="You sew an atlas")
    if confirmed:
        page.answer(home, wide, verdict="right")
    model(monkeypatch, rethink(changes=[fold(narrow, wide)]))
    done = distil.distil(home)
    assert done["joined"] == 1 and done["dropped"] == 0
    stands, gone = held(home, wide), held(home, narrow)
    # Its evidence goes along, each moment on the side it was on.
    assert (stands["status"], stands["moments"], stands["against"]) == ("CURRENT", ids[:4], [ids[4]])
    assert (gone["status"], gone["changed_condition"]) == ("LAPSED", f"consolidated-into:{wide}")
    assert (lines(home)[narrow]["dropped_because"], lines(home)[narrow]["went_into"]["id"]) == (WHY, wide)
    # It is still true: the agents are not told to stop acting on it, nor a rethink that the person replaced it.
    assert "You sew an atlas" not in view.for_agents(home)
    assert "THE PERSON REPLACED THESE" not in distil._prompt(home, *state(home), None)


def test_a_line_goes_only_into_one_that_stays(home):  # noqa: F811
    ids = seed(home)
    a, b, c = (add(home, i, title=f"You bind {i}") for i in ids[:3])
    assert not faults(home, fold(a, b))
    assert "no such entry um-ffff" in faults(home, fold(a, "um-ffff"))
    assert "no such entry" in faults(home, fold(a, [b]))
    assert "into itself" in faults(home, fold(a, a))
    assert "goes away in the same answer" in faults(home, fold(a, b), fold(b, c))
    assert "stays as it is" in faults(home, fold(a, b), hold=[b])
    assert "say why" in faults(home, fold(a, b, why=""))
    page.answer(home, a, verdict="right")
    assert "wrote or confirmed it" in faults(home, fold(a, b))


def test_a_line_stays_when_the_one_it_was_to_go_into_went_meanwhile(home):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, ids[1], title="You stitch")
    _containers, known = state(home)
    page.answer(home, b, verdict="not-me")
    distil._apply(home, rethink(changes=[fold(a, b)]), known, "2026")
    assert held(home, a)["status"] == "CURRENT"
    c = add(home, ids[2], title="You wax the thread")  # and when the same answer ends it first, even unchecked
    distil._apply(home, rethink(changes=[{"do": "drop", "id": c, "why": WHY}, fold(a, c)]), known, "2026")
    assert (held(home, a)["status"], held(home, c)["status"]) == ("CURRENT", "LAPSED")


# --------------------------------------------------------------- two into a new one


def test_two_lines_become_one_with_a_reason_and_all_that_speaks_against_them(home, monkeypatch):  # noqa: F811
    ids = seed(home, 6)
    a, b = add(home, ids[0], ids[1], against=[ids[4]], title="You sew"), add(home, ids[2], against=[ids[5]], title="You stitch")
    joined = {**BOTH, "moments": [ids[3]], "replaces": [a, b]}
    assert "say why" in faults(home, joined)
    assert "names an id" in faults(home, {**joined, "why": f"Both are {a}."})
    assert "say why" not in faults(home, {**joined, "replaces": [a]})
    model(monkeypatch, rethink(changes=[{**joined, "why": WHY}]))
    assert distil.distil(home)["joined"] == 2
    (new,) = [e for e in held(home).values() if e["status"] == "CURRENT"]
    assert set(new["moments"]) == set(ids[:4]) and new["against"] == [ids[4], ids[5]]
    assert new.get("rewrote") is None  # so that putting one of them back never ends it
    assert [(lines(home)[i]["dropped_because"], lines(home)[i]["went_into"]["title"]) for i in (a, b)] == [(WHY, BOTH["title"])] * 2


@pytest.mark.parametrize("into", ["a new line", "a standing line"])
def test_putting_one_back_costs_no_other_line(home, monkeypatch, into):  # noqa: F811
    ids = seed(home)
    a, b = add(home, *ids[:2], title="You sew"), add(home, *ids[2:], title="You stitch", **ACTS)
    model(monkeypatch, rethink(changes=[fold(a, b) if into == "a standing line" else
                                        {**BOTH, "moments": ids, "replaces": [a, b], "why": WHY}]))
    distil.distil(home)
    (stood,) = [i for i, e in held(home).items() if e["status"] == "CURRENT"]
    page.restore(home, a)
    assert held(home, stood)["status"] == held(home, a)["status"] == "CURRENT"
    assert held(home, a).get("joined_because") is None and not discuss.held_entries(home)


# ------------------------------------------------------- what the owner must not lose


@pytest.mark.parametrize("days", [1, 20])
def test_a_draft_of_theirs_never_loses_the_line_it_is_about(home, days):  # noqa: F811
    ids = seed(home)
    a, b = add(home, *ids[:2], title="You sew"), add(home, *ids[2:], title="You stitch")
    draft(home, a, days=days)
    (talk,) = [d["id"] for d in discuss.recent(home)]
    containers, known = state(home)
    assert "stays as it is" in faults(home, {**BOTH, "moments": ids, "replaces": [a, b], "why": WHY}, hold=distil._pinned(home)[1])
    for change in (fold(a, b), fold(b, a), {"do": "evidence", "id": a, "moments": [ids[3]]}, {"do": "drop", "id": a, "why": WHY}):
        proposed = rethink(changes=[change])
        assert "stays as it is" in " ".join(distil.check(proposed, containers, known, *distil._pinned(home)))
        distil._apply(home, proposed, known, "2026")  # even unchecked
        assert {i: (e["status"], e["moments"]) for i, e in held(home).items()} == {a: ("CURRENT", ids[:2]), b: ("CURRENT", ids[2:])}
    assert discuss.data(home, talk)["draft"]["fits"]
    assert f"(leave them as they are)\n- {a}" in distil._prompt(home, containers, known, None)
    assert next(i for i in lines(home).values() if i["id"] == a)["draft_hold"]["held"]


def test_a_line_in_an_old_draft_is_not_argued_against_by_the_rethink(home):  # noqa: F811
    a = add(home, *seed(home), title="You sew")
    page.answer(home, a, verdict="right")
    assert a in challenge._stands(home, state(home)[0])
    draft(home, a, days=20)
    assert a not in challenge._stands(home, state(home)[0])


def as_it_was(home, *entries):  # noqa: F811
    """Whether exactly *entries* stand, with the evidence each had."""
    return {i: (e["moments"], e.get("against") or []) for i, e in held(home).items() if e["status"] == "CURRENT"} == {
        i: (list(mine), list(against)) for i, mine, against in entries}


@pytest.mark.parametrize("meanwhile", ["confirmed", "in a draft", "dropped"])
def test_a_merge_is_made_of_all_its_lines_or_not_at_all(home, meanwhile):  # noqa: F811
    ids = seed(home, 6)
    a, b = add(home, *ids[:2], title="You sew"), add(home, *ids[2:4], against=[ids[4]], title="You stitch")
    merge = rethink(changes=[{**BOTH, "moments": [ids[5]], "replaces": [a, b], "why": WHY}])
    containers, known = state(home)
    assert distil.check(merge, containers, known) == []
    draft(home, a, days=0) if meanwhile == "in a draft" else page.answer(home, a, verdict="right" if meanwhile == "confirmed" else "not-me")
    distil._apply(home, merge, known, "2026")
    assert as_it_was(home, *([] if meanwhile == "dropped" else [(a, ids[:2], [])]), (b, ids[2:4], [ids[4]]))


def test_a_line_ends_once_in_an_answer(home):  # noqa: F811
    ids = seed(home)
    a, b, c, d = (add(home, i, title=f"You bind {i}") for i in ids)
    merge, drop = {**BOTH, "moments": ids, "replaces": [a, b], "why": WHY}, {"do": "drop", "id": a, "why": WHY}
    assert not faults(home, merge, fold(c, d))
    for other in ({**merge, "key": "more", "title": "You like thread", "replaces": [a, c]}, fold(a, c), drop):
        assert f"{a}: more than one change ends it" in faults(home, merge, other)
    assert f"{a}: more than one change ends it" in faults(home, fold(a, b), fold(a, c))


def test_no_line_goes_into_one_the_same_answer_argues_against(home, monkeypatch):  # noqa: F811
    a, b = add(home, *seed(home, 2), title="You sew"), add(home, *seed(home, 2, start=5), title="You stitch")
    page.answer(home, b, verdict="right")
    argued = {**rethink(changes=[fold(a, b)]), "cases": [case(b, later(home, 6, 50), instead=None)]}
    assert f"{b} is argued against in the same answer" in " ".join(distil.check(argued, *state(home)))
    assert distil.check({**argued, "changes": []}, *state(home)) == []
    # As it would go wrong: nothing may stand at the end but both, or the one that was heard with all behind it.
    prompts = model(monkeypatch, argued, {**argued, "changes": []}, {"verdict": "stands", "why": "You still do."})
    distil.distil(home)
    assert "argued against in the same answer" in prompts[1]
    assert held(home, a)["status"] == held(home, b)["status"] == "CURRENT"


@pytest.mark.parametrize("first", ["the merge", "the argument"])
def test_a_line_and_an_argument_against_what_it_goes_into_never_meet(home, monkeypatch, line, first):  # noqa: F811
    twin = add(home, *seed(home), title="You tape", **ACTS)
    page.answer(home, twin, verdict="right")
    ids = later(home, 6, 50)
    i, j = missed(home, went_by=[line, twin], n=2)
    said = "Self-learn went by a conclusion you confirmed, and argued against it."
    merge, argue = ruled(i, "changed", LEARNED, changes=[fold(line, twin)]), ruled(j, "asked", said, case=case(twin, ids, instead=None))
    model(monkeypatch, ruling(*[merge, argue][::1 if first == "the merge" else -1]), {"verdict": "changes", "why": "You tape nothing now."})
    assert misses.look(home)["problem"] is None and left(home) == [i]
    assert (held(home, line)["status"], held(home, twin)["status"]) == ("CURRENT", "LAPSED")


def test_a_moment_never_changes_sides_in_a_merge(home):  # noqa: F811
    ids = seed(home, 6)
    a, b = add(home, ids[0], against=[ids[1]], title="You sew"), add(home, ids[2], title="You stitch")
    known = state(home)[1]
    merge = {**BOTH, "moments": [ids[3]], "replaces": [a, b], "why": WHY}
    assert not faults(home, merge)
    for wrong in ({**merge, "moments": [ids[1]]}, {**merge, "against": [ids[0]]}, {**merge, "against": [ids[3]]}):
        assert "both for and against" in faults(home, wrong)
        distil._apply(home, rethink(changes=[wrong]), known, "2026")
        assert as_it_was(home, (a, [ids[0]], [ids[1]]), (b, [ids[2]], []))


@pytest.mark.parametrize("how", ["a new line", "into the one it speaks for", "into the one it speaks against"])
def test_lines_that_a_moment_sets_apart_are_not_brought_together(home, how):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], ids[1], title="You sew"), add(home, ids[2], against=[ids[1]], title="You stitch")
    change = {"a new line": {**BOTH, "moments": [ids[3]], "replaces": [a, b], "why": WHY},
              "into the one it speaks for": fold(b, a), "into the one it speaks against": fold(a, b)}[how]
    assert ids[1] in faults(home, change) and "both for and against" in faults(home, change)
    distil._apply(home, rethink(changes=[change]), state(home)[1], "2026")
    assert as_it_was(home, (a, ids[:2], []), (b, [ids[2]], [ids[1]]))


@pytest.mark.parametrize("theirs", ["moments", "against"])
@pytest.mark.parametrize("found", ["moments", "against", "neither"])
def test_what_a_line_was_found_to_say_about_a_moment_is_never_undone(home, found, theirs):  # noqa: F811
    """*found* of the moment for the line that stands; *theirs*, the side it is on in the other."""
    ids = seed(home)
    sides = {"moments": [ids[0]], "against": []}
    if found != "neither":
        sides[found].append(ids[1])
    into, other = add(home, ids[0], title="You sew"), add(home, ids[2], title="You stitch")

    def link(found_):
        user_model._find(found_, into)[1].update(sides, judged=[ids[1]])
        entry = user_model._find(found_, other)[1]
        entry[theirs] = [*(entry.get(theirs) or []), ids[1]]

    user_model.revise(home, link, by="distiller", message="seed")
    was, before = faults(home, fold(other, into)), state(home)[0]
    assert ("would be lost" in was, "both for and against" in was) == (found == "neither", found not in ("neither", theirs))
    distil._apply(home, rethink(changes=[fold(other, into)]), state(home)[1], "2026")
    if found == theirs:
        assert as_it_was(home, (into, sorted({*sides["moments"], ids[2]}), sides["against"]))
    else:
        assert state(home)[0] == before


@pytest.mark.parametrize("why", ["in their words", "kept as the last one", "not known"])
@pytest.mark.parametrize("how", ["a new line", "a standing line"])
def test_a_merge_that_would_cost_a_moment_is_not_made(home, why, how):  # noqa: F811
    ids = seed(home)
    a = add(home, ids[0], title="You sew", **({"unfit_kept": f"{ids[0]} against"} if why == "kept as the last one" else {}))
    b = page.tell(home, "I stitch")["entry"] if why == "in their words" else add(home, ids[1], title="You stitch")
    known = {i: m for i, m in state(home)[1].items() if why != "not known" or i != ids[0]}
    change = fold(a, b) if how == "a standing line" else {**BOTH, "moments": [ids[2]], "replaces": [a, b], "why": WHY}
    before = state(home)[0]
    assert distil.check(rethink(changes=[change]), before, known)
    distil._apply(home, rethink(changes=[change]), known, "2026")
    assert state(home)[0] == before


# ---------------------------------------------------- what a put-back may end


def test_a_put_back_ends_what_was_only_that_line_in_other_words(home):  # noqa: F811
    a = add(home, *seed(home), title="You sew")
    new = reworded(home, a)
    assert page.restore(home, a)["message"] == "Put back."
    assert (held(home, a)["status"], held(home, new)["status"]) == ("CURRENT", "LAPSED")


SINCE = ["they wrote it", "they confirmed it", "it is in a draft", "an agent put another into it", "a rethink put another into it"]


@pytest.mark.parametrize("since", SINCE)
def test_a_put_back_never_ends_what_is_more_than_that_line(home, since):  # noqa: F811
    ids = seed(home)
    a, c = add(home, *ids[:2], title="You sew"), add(home, *ids[2:], title="You stitch")
    new = page.answer(home, a, words="I sew what I can")["entry"] if since == "they wrote it" else reworded(home, a)
    if since == "they confirmed it":
        page.answer(home, new, verdict="right")
    elif since == "it is in a draft":
        draft(home, new, days=20)
    elif since == "an agent put another into it":
        user_model.lapse_entry(home, c, consolidated_into=new, by="overseer")
    elif since == "a rethink put another into it":
        distil._apply(home, rethink(changes=[fold(c, new)]), state(home)[1], "2026")
    before = held(home, new)
    said = page.restore(home, a)["message"]
    assert before["title"].rstrip(".") in said and "still stands as well" in said
    assert held(home, a)["status"] == "CURRENT" and held(home, new)["status"] == "CURRENT"
    assert held(home, new)["moments"] == before["moments"]
    if since == "it is in a draft":
        (talk,) = [d["id"] for d in discuss.recent(home)]
        assert discuss.data(home, talk)["draft"]["fits"]


@pytest.mark.parametrize("theirs", [True, False])
@pytest.mark.parametrize("reason", [True, False])
def test_a_put_back_from_before_this_was_recorded_ends_nothing(home, theirs, reason):  # noqa: F811
    """One line went into one that stood on its own, and nothing on that one says so."""
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, ids[1], title="You stitch", **(
        {"source": "own-words", "recorded_by": "human"} if theirs else {}))

    def end(found):
        entry = user_model._find(found, a)[1]
        user_model.lapsed(entry, f"consolidated-into:{b}")
        entry.update({"joined_because": WHY} if reason else {})

    user_model.revise(home, end, by="distiller", message="seed")
    assert "You stitch" in page.restore(home, a)["message"]
    assert held(home, a)["status"] == held(home, b)["status"] == "CURRENT"


def test_a_line_is_not_put_back_beside_its_double_further_on(home):  # noqa: F811
    ids = seed(home)
    a, b, c = (add(home, i, title=f"You bind {i}") for i in ids[:3])
    distil._apply(home, rethink(changes=[fold(a, b)]), state(home)[1], "2026")
    distil._apply(home, rethink(changes=[{**BOTH, "title": f"You bind {ids[0]}", "moments": ids, "replaces": [b, c], "why": WHY}]),
                  state(home)[1], "2026")
    before = state(home)
    with pytest.raises(page.PageError, match="still stands, in the same words"):
        page.restore(home, a)
    assert state(home) == before


def test_a_line_put_back_never_gives_way_to_itself(home):  # noqa: F811
    ids = seed(home)
    b = add(home, ids[1], title="You stitch")
    a = add(home, ids[0], title="You sew", yields_to=[b])

    def end(found):
        user_model.lapsed(user_model._find(found, a)[1], f"consolidated-into:{b}")
        user_model._find(found, b)[1]["rewrote"] = a

    user_model.revise(home, end, by="distiller", message="seed")
    page.restore(home, a)
    assert held(home, b)["status"] == "LAPSED" and not held(home, a).get("yields_to")


def test_a_draft_is_not_undone_once_another_line_went_into_what_it_made(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    a, c = add(home, *ids[:2], title="You sew"), add(home, *ids[2:], title="You stitch")
    disc = discuss.start(home, "entry", a)["discussion"]
    model(monkeypatch, f"Yes.\n{discuss.MARK}\n" + json.dumps({"summary": "s", "entries": [
        {"key": "a", "from": [a], "kind": "belief", "title": "You sew by hand", "because": "You said so.", "limits": None,
         "about": "quality", "moments": [], "against": []}]}))
    discuss.say(home, disc, "by hand")
    discuss.apply(home, disc, 1)
    assert discuss._undoable(moments.jsonl(discuss._path(home, disc)), state(home)[0])
    (made,) = [i for i, e in held(home).items() if e["title"] == "You sew by hand"]
    distil._apply(home, rethink(changes=[fold(c, made)]), state(home)[1], "2026")
    with pytest.raises(page.PageError, match="has changed again since"):
        discuss.undo(home, disc)
    assert set(held(home, made)["moments"]) == set(ids) and held(home, made)["status"] == "CURRENT"


# ------------------------------------------------------- one moment, one side


@pytest.mark.parametrize("order", [1, -1])
def test_a_line_and_evidence_put_on_the_same_one_agree_about_a_moment(home, order):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], against=[ids[1]], title="You sew"), add(home, ids[2], title="You stitch")
    changes = [fold(a, b), {"do": "evidence", "id": b, "moments": [ids[1]]}][::order]
    assert f"{ids[1]} would stand both for and against it" in faults(home, *changes)
    distil._apply(home, rethink(changes=changes), state(home)[1], "2026")  # even unchecked
    stands = held(home, b)
    assert not set(stands["moments"]) & set(stands.get("against") or [])
    assert ids[1] in [*stands["moments"], *(stands.get("against") or [])]


@pytest.mark.parametrize("sides", ["on both", "on one"])
def test_an_earlier_line_of_that_title_costs_no_moment(home, sides):  # noqa: F811
    ids = seed(home)
    earlier = add(home, ids[2], title=BOTH["title"], judged=[ids[1], ids[2]])
    user_model.lapse_entry(home, earlier, changed_condition="You never do.", by="overseer")
    a = add(home, ids[0], ids[1], title="You sew")
    b = add(home, ids[2], against=[ids[1]] if sides == "on both" else [], title="You stitch")
    merge = {**BOTH, "moments": [ids[3]], "replaces": [a, b], "why": WHY}
    assert ids[1] in faults(home, merge)
    distil._apply(home, rethink(changes=[merge]), state(home)[1], "2026")
    assert as_it_was(home, (a, ids[:2], []), (b, [ids[2]], [ids[1]] if sides == "on both" else []))
    assert not faults(home, {**merge, "title": "You like a book to last"}) or sides == "on both"


# --------------------------------------------------------------- the switch


def test_merging_ships_off(merging):
    assert merging is False


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setattr(distil, "MERGING", False)


def test_with_merging_off_no_session_is_asked_to(home, monkeypatch, off, line):  # noqa: F811
    add(home, *seed(home), title="You tape", **ACTS)
    doctrines, plain = [], misses.answer
    monkeypatch.setattr(misses, "answer", lambda home, **k: doctrines.append(k["doctrine"]) or plain(home, **k))
    (i,) = missed(home, went_by=[line])
    prompts = model(monkeypatch, ruling(ruled(i)))
    misses.look(home)
    prompt = distil._prompt(home, *state(home), None)
    for text in (prompts[0], prompt):
        assert '"into": "um-' not in text and distil.APART in text
    assert "also stand behind" not in prompt
    assert "Bring lines together" not in doctrines[0] and "ringing lines together" not in distil.doctrine()
    monkeypatch.setattr(distil, "MERGING", True)
    assert "Bringing lines together" in distil.doctrine() and "JOINING" not in distil.doctrine()


@pytest.mark.parametrize("why", [{}, {"why": WHY}, {"why": "x" * 600}])
def test_with_merging_off_one_line_for_several_costs_no_night(home, monkeypatch, off, why):  # noqa: F811
    """The reviewer's first example. It is written as it always was: what spoke for them goes along, what spoke against does not."""
    ids = seed(home, 6)
    x, b, c = add(home, ids[0], title="You sew", **ACTS), add(home, ids[1], against=[ids[4]], title="You stitch"), add(home, ids[2], title="You bind")
    prompts = model(monkeypatch, rethink(changes=[{"do": "evidence", "id": x, "moments": [ids[5]]}, {**BOTH, "moments": [ids[3]], "replaces": [b, c], **why}]))
    distil.distil(home)
    (new,) = [e for e in held(home).values() if e["title"] == BOTH["title"]]
    assert len(prompts) == 1 and held(home, x)["moments"] == [ids[0], ids[5]]
    assert (set(new["moments"]), new.get("against") or []) == ({ids[1], ids[2], ids[3]}, [])
    assert {held(home, i)["changed_condition"] for i in (b, c)} == {f"consolidated-into:{new['id']}"}
    assert not any(held(home, i).get("joined_because") for i in (b, c)) and lines(home)[b]["dropped_because"] == f"Became: {BOTH['title']}"
    page.restore(home, b)  # it is more than that one in other words
    assert held(home, new["id"])["status"] == "CURRENT"


def test_with_merging_off_one_line_for_several_brings_what_the_case_before_left_out(home, monkeypatch, off):  # noqa: F811
    """The reviewer's second example."""
    q, m, n, r, p = seed(home, 5)
    a, b, c = add(home, q, against=[m], title="You sew"), add(home, n, title="You tape"), add(home, r, title="You staple")
    distil._apply(home, rethink(), state(home)[1], "2026", "2026")
    i, j = missed(home, went_by=[a, b], n=2)
    model(monkeypatch, ruling(
        ruled(i, "changed", LEARNED, changes=[{**BOTH, "title": "You sew by hand", "moments": [q], "replaces": [a]},
                                              {"do": "evidence", "id": b, "moments": [p]}]),
        ruled(j, "changed", LEARNED, changes=[{**BOTH, "title": "You tape a spine", "moments": [m], "replaces": [b, c]}])))
    before = standing(home)
    assert misses.look(home)["calls"] == 1 and left(home) == []
    (d,) = [e for e in held(home).values() if e["title"] == "You tape a spine"]
    assert d["status"] == "CURRENT" and set(d["moments"]) == {m, n, p, r} and before <= standing(home)


def test_with_merging_off_a_line_they_settled_meanwhile_stays_and_the_other_is_replaced(home, off):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, ids[1], title="You stitch")
    page.answer(home, a, verdict="right")
    distil._apply(home, rethink(changes=[{**BOTH, "moments": [ids[2]], "replaces": [b, a]}]), state(home)[1], "2026")
    (new,) = [e for e in held(home).values() if e["title"] == BOTH["title"]]
    assert (held(home, a)["status"], held(home, b)["status"], new["moments"]) == ("CURRENT", "LAPSED", [ids[2], ids[1]])
    page.restore(home, b)  # it was written for more than this one
    assert held(home, new["id"])["status"] == "CURRENT"


@pytest.mark.parametrize("into", ["another", "itself", "none there", "argued against"])
@pytest.mark.parametrize("where", ["the rethink", "a case"])
def test_with_merging_off_a_drop_into_another_is_a_drop(home, monkeypatch, off, line, where, into):  # noqa: F811
    twin = add(home, *seed(home, 2, start=20), title="You tape", **ACTS)
    if into == "argued against" and where == "a case":
        pytest.skip("a case argues or changes, not both")
    change = fold(line, {"itself": line, "none there": "um-ffff"}.get(into, twin))
    before, (i,) = held(home, twin), missed(home, went_by=[line])
    if where == "a case":
        prompts = model(monkeypatch, changed(i, change))
        misses.look(home)
        assert left(home) == [] and stored(home)[-1]["outcome"]["touched"] == [{"id": line, "did": "dropped"}]
    else:
        proposed = {**rethink(changes=[change]), "cases": [case(twin, later(home, 6, 50), instead=None)] if into == "argued against" else []}
        prompts = [proposed]
        assert not any("argued against in the same answer" in w or "together" in w for w in distil.check(proposed, *state(home)))
        distil._apply(home, proposed, state(home)[1], "2026")
    assert len(prompts) == 1 and (held(home, line)["status"], held(home, line)["changed_condition"]) == ("LAPSED", WHY)
    assert held(home, twin) == before


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("where", ["the rethink", "a case"])
def test_a_new_line_that_gives_way_to_itself_costs_only_that_link(home, monkeypatch, line, where, on):  # noqa: F811
    monkeypatch.setattr(distil, "MERGING", on)
    twin, (extra,) = add(home, *seed(home, 2, start=20), title="You tape", **ACTS), seed(home, 1, start=30)
    changes = [{**BOTH, "moments": [extra], "yields_to": ["both", twin]}, {**BOTH, "key": "k", "title": "You sew", "moments": [extra], "yields_to": ["k"]},
               {"do": "evidence", "id": twin, "moments": [extra]}]
    (i,) = missed(home, went_by=[line])
    prompts = model(monkeypatch, changed(i, *changes) if where == "a case" else rethink(changes=changes))
    misses.look(home) if where == "a case" else distil.distil(home)
    links = {e["title"]: e.get("yields_to") or [] for e in held(home).values()}
    assert len(prompts) == 1 and (links[BOTH["title"]], links["You sew"]) == ([twin], []) and extra in held(home, twin)["moments"]


# ------------------------------------------------- the step that looks at single cases


def standing(home):  # noqa: F811
    """The moments that some conclusion counts today."""
    return {m for e in held(home).values() if e["status"] == "CURRENT" for m in [*(e.get("moments") or []), *(e.get("against") or [])]}


def drop(entry):
    return {"do": "drop", "id": entry, "why": "You never do."}


@pytest.fixture
def pair(home):  # noqa: F811
    """What the reviewer of this started from: one moment that only the first conclusion has."""
    ids = seed(home, 6)
    a, b = add(home, ids[0], against=[ids[1]], title="You sew", **ACTS), add(home, ids[2], title="You tape", **ACTS)
    distil._apply(home, rethink(), state(home)[1], "2026", "2026")
    return a, b, ids


@pytest.mark.parametrize("on", [False, True])
def test_a_batch_without_a_merge_is_made_in_turn(home, monkeypatch, pair, on):  # noqa: F811
    """The first answer leaves the moment out, and the second, about a line the first gave evidence, brings it."""
    monkeypatch.setattr(distil, "MERGING", on)
    a, b, (q, m, _n, p, *_rest) = pair
    i, j = missed(home, went_by=[a, b], n=2)
    model(monkeypatch, ruling(
        ruled(i, "changed", LEARNED, changes=[{**BOTH, "title": "You sew by hand", "moments": [q], "replaces": [a]},
                                              {"do": "evidence", "id": b, "moments": [p]}]),
        ruled(j, "changed", LEARNED, changes=[{**BOTH, "title": "You tape a spine", "moments": [m], "replaces": [b]}])))
    before = standing(home)
    assert misses.look(home)["calls"] == 1 and left(home) == []
    (c,) = [e for e in held(home).values() if e["title"] == "You tape a spine"]
    assert c["status"] == "CURRENT" and {m, p} <= set(c["moments"]) and before <= standing(home)


@pytest.mark.parametrize("on", [False, True])
def test_evidence_and_an_end_of_one_line_are_made_in_turn(home, monkeypatch, pair, on):  # noqa: F811
    monkeypatch.setattr(distil, "MERGING", on)
    _a, b, ids = pair
    i, j = missed(home, went_by=[b], n=2)
    model(monkeypatch, ruling(ruled(i, "changed", LEARNED, changes=[{"do": "evidence", "id": b, "against": [i]}]),
                              ruled(j, "changed", LEARNED, changes=[drop(b)])))
    before = standing(home)
    misses.look(home)
    assert left(home) == [] and held(home, b)["status"] == "LAPSED" and before - {ids[2]} <= standing(home)


def test_a_moment_taken_off_the_other_line_keeps_the_first_one_standing(home, monkeypatch, pair):  # noqa: F811
    a, b, (_q, m, _n, _p, *_rest) = pair
    user_model.revise(home, lambda c: user_model._find(c, b)[1].update(judged=[m]), by="distiller", message="seed")
    i, j = missed(home, went_by=[a, b], n=2)
    before = standing(home)
    prompts = model(monkeypatch, ruling(ruled(i, "changed", LEARNED, changes=[fold(a, b)]),
                                        ruled(j, "changed", LEARNED, changes=[{**BOTH, "moments": [m], "replaces": [b]}])), ruling(ruled(i)))
    misses.look(home)
    assert f"{m} would be lost" in prompts[1] and left(home) == [] and before <= standing(home)
    (c,) = [e for e in held(home).values() if e["title"] == BOTH["title"]]
    assert m in c["moments"] and held(home, a)["status"] == "CURRENT"


@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize("other", ["drops it", "drops the first", "says it better", "adds to it", "gives way to it", "keeps it", "asks about it"])
@pytest.mark.parametrize("how", ["into it", "into a new line"])
def test_only_a_merge_waits_for_another_case(home, monkeypatch, pair, how, other, order):  # noqa: F811
    a, b, ids = pair
    if other == "asks about it":
        page.answer(home, b, verdict="right")
        a, b = (a, b) if how == "into it" else pytest.skip("a line they confirmed does not go into a new one")
    i, j = missed(home, went_by=[a, b], n=2)
    merge = fold(a, b) if how == "into it" else {**BOTH, "moments": [ids[3]], "replaces": [a, b], "why": WHY}
    new = {**BOTH, "title": "You tape a spine", "key": "k", "moments": [ids[4]]}
    says = {"drops it": [drop(b)], "drops the first": [drop(a)], "says it better": [{**new, "replaces": [b]}],
            "adds to it": [{"do": "evidence", "id": b, "moments": [ids[5]]}], "gives way to it": [{**new, "yields_to": [b]}]}
    answer = ruled(j, "changed", LEARNED, changes=says[other]) if other in says else ruled(j, conclusions=[b]) if other == "keeps it" else ruled(
        j, "asked", LEARNED, question={"text": "Do you tape toys?", "beliefs": [b], "moments": []})
    before, named = standing(home), set(ids[:2] if other == "drops the first" else [ids[2]] if other == "drops it" else [])
    model(monkeypatch, ruling(*[ruled(i, "changed", LEARNED, changes=[merge]), answer][::order]))
    done = misses.look(home)  # one call: the merge is not asked about again tonight
    assert left(home) == [i] and (done["calls"], done["left"], done["problem"]) == (1, 1, None)
    assert before - named <= standing(home) and held(home, a)["status"] == ("LAPSED" if other == "drops the first" else "CURRENT")
    assert held(home, b)["status"] == ("LAPSED" if other in ("drops it", "says it better") else "CURRENT")
    assert not any(t["n"] for t in misses._tries(home).values())  # it did not fail, so it has its turn the next night
    model(monkeypatch, ruling(ruled(i)))
    misses.look(home)
    assert left(home) == []


@pytest.mark.parametrize("when", ["the other is asked about again", "the other was written in the first try", "the other could not be written"])
def test_a_merge_waits_for_a_case_that_is_answered_in_another_try(home, monkeypatch, pair, when):  # noqa: F811
    a, b, ids = pair
    i, j = missed(home, went_by=[a, b], n=2)
    merge, other = [fold(a, b)], {"do": "evidence", "id": b, "moments": [ids[5]]}
    if when == "the other was written in the first try":
        first, second, waits = ruling(ruled(i, "changed", LEARNED, changes=[fold(a, b, why="")]), ruled(j, "changed", LEARNED, changes=[other])), changed(i, *merge), i
    else:
        wrong = [{**other, "moments": ["mo-ffffffff"]}] if when == "the other is asked about again" else [other]
        first, second, waits = ruling(ruled(i, "changed", LEARNED, changes=merge), ruled(j, "changed", LEARNED, changes=wrong)), changed(j, drop(b)), i
    if when == "the other could not be written":
        c = add(home, ids[4], title="You staple", **ACTS)
        first["misses"][1]["changes"] = [{"do": "evidence", "id": c, "moments": [ids[5]]}]
        plain, once = misses._store, []

        def store(*args):
            if not once:
                once.append(page.answer(home, c, verdict="right"))
            return plain(*args)

        monkeypatch.setattr(misses, "_store", store)
    before = standing(home)
    model(monkeypatch, first, second)
    misses.look(home)
    assert left(home) == [waits] and held(home, a)["status"] == "CURRENT" and before - {ids[2]} <= standing(home)


def test_a_merge_that_nothing_else_is_about_is_made(home, monkeypatch, pair):  # noqa: F811
    a, b, ids = pair
    c = add(home, ids[4], title="You staple", **ACTS)
    i, j, k = missed(home, went_by=[a, b, c], n=3)
    before = standing(home)
    model(monkeypatch, ruling(ruled(i, "changed", LEARNED, changes=[fold(a, b)]), ruled(j, same_as=i), ruled(k, conclusions=[c])))
    misses.look(home)
    assert left(home) == [] and held(home, a)["changed_condition"] == f"consolidated-into:{b}" and before <= standing(home)


def test_of_two_merges_about_one_line_the_second_waits_and_what_rests_on_it_is_asked_again(home, monkeypatch, pair):  # noqa: F811
    a, b, ids = pair
    c = add(home, ids[4], title="You staple", **ACTS)
    i, j, k = missed(home, went_by=[a, b, c], n=3)
    before = standing(home)
    model(monkeypatch, ruling(ruled(i, "changed", LEARNED, changes=[fold(a, b)]), ruled(j, "changed", LEARNED, changes=[fold(b, c)]),
                              ruled(k, same_as=j)), ruling(ruled(k)))
    misses.look(home)
    assert set(left(home)) <= {i, j} and j in left(home) and before <= standing(home)


def changed(i, *changes):
    return ruling(ruled(i, "changed", LEARNED, changes=list(changes)))


def test_a_look_at_a_case_is_told_how_many_stand_and_to_use_what_is_there(home, monkeypatch, line):  # noqa: F811
    monkeypatch.setattr(distil, "BELIEFS", 7)
    doctrines, plain = [], misses.answer
    monkeypatch.setattr(misses, "answer", lambda home, **k: doctrines.append(k["doctrine"]) or plain(home, **k))
    (i,) = missed(home, went_by=[line])
    prompts = model(monkeypatch, ruling(ruled(i)))
    misses.look(home)
    assert "0 principles (the aim is six to twelve) and 1 beliefs (the aim is about 7)" in prompts[0]
    assert '"into": "um-..."' in prompts[0]
    assert "Write a new line only for what no line says yet" in " ".join(doctrines[0].split("On the cases:")[1].split())


def test_lines_a_case_brings_together_need_a_reason(home, monkeypatch, line):  # noqa: F811
    twin = add(home, *seed(home), title="You tape", **ACTS)
    (i,) = missed(home, went_by=[line])
    both = {**BOTH, "moments": [i], "replaces": [line, twin]}
    prompts = model(monkeypatch, changed(i, both), changed(i, {**both, "why": WHY}))
    misses.look(home)
    assert "say why these lines belong together" in prompts[1].split("COULD NOT BE USED")[1]
    assert left(home) == [] and [lines(home)[e]["dropped_because"] for e in (line, twin)] == [WHY] * 2


@pytest.mark.parametrize("into", ["a new line", "a standing line"])
def test_putting_back_what_a_case_brought_together_costs_no_other_line(home, monkeypatch, line, into):  # noqa: F811
    twin = add(home, *seed(home), title="You tape", **ACTS)
    (i,) = missed(home, went_by=[line])
    model(monkeypatch, changed(i, fold(line, twin) if into == "a standing line" else
                               {**BOTH, "moments": [i], "replaces": [line, twin], "why": WHY}))
    misses.look(home)
    (stood,) = [k for k, e in held(home).items() if e["status"] == "CURRENT"]
    assert stored(home)[-1]["outcome"]["touched"][-1] == {"id": twin if into == "a new line" else line, "did": "replaced", "by": stood}
    page.restore(home, line)
    assert held(home, stood)["status"] == held(home, line)["status"] == "CURRENT"


def test_putting_back_one_of_several_that_were_brought_together_without_a_reason(home):  # noqa: F811
    """As the look at single cases stored it before it had to give one."""
    ids = seed(home)
    a, b, new = (add(home, i, title=f"You bind {i}") for i in ids[:3])
    for old in (a, b):
        user_model.lapse_entry(home, old, consolidated_into=new, by="overseer")
    page.restore(home, a)
    assert held(home, new)["status"] == held(home, a)["status"] == "CURRENT"


def test_putting_back_a_belief_never_costs_the_principle_that_took_its_place(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    old = add(home, ids[0], title="You sew")
    model(monkeypatch, rethink(changes=[{**BOTH, "do": "principle", "moments": ids, "replaces": [old]}], order=["both"]))
    distil.distil(home)
    (principle,) = user_model.show(home)["containers"]["F"]
    page.restore(home, old)
    assert held(home, principle["id"])["status"] == held(home, old)["status"] == "CURRENT"


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("how", ["both without a reason", "reworded, then joined"])
def test_putting_all_of_them_back_in_any_order_leaves_the_one_they_went_into(home, how, order):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, ids[1], title="You stitch")
    into = add(home, ids[2], title="You bind by hand")
    user_model.lapse_entry(home, a, consolidated_into=into, by="overseer")
    if how == "both without a reason":
        user_model.lapse_entry(home, b, consolidated_into=into, by="overseer")
    else:
        distil._apply(home, rethink(changes=[fold(b, into)]), state(home)[1], "2026")
    for n in order:
        page.restore(home, (a, b)[n])
        assert held(home, into)["status"] == "CURRENT"
    assert {held(home, i)["status"] for i in (a, b)} == {"CURRENT"}


def test_a_line_keeps_its_place_through_a_belief_and_a_principle_put_back(home, monkeypatch):  # noqa: F811
    """What a put-back finds out about the other line is still known at the next one."""
    ids = seed(home)
    small = add(home, ids[0], title="You sew")
    model(monkeypatch, rethink(changes=[{**BOTH, "do": "principle", "moments": ids}], order=["both"]))
    distil.distil(home)
    (old,) = user_model.show(home)["containers"]["F"]
    model(monkeypatch, rethink(changes=[{**BOTH, "do": "principle", "key": "new", "title": "You bind to last", "moments": ids, "replaces": [old["id"]]}],
                               order=["new"]))
    distil.distil(home)
    (new,) = [e["id"] for e in user_model.show(home)["containers"]["F"] if e["status"] == "CURRENT"]
    user_model.lapse_entry(home, small, consolidated_into=new, by="overseer")
    for i in (small, old["id"]):
        page.restore(home, i)
        assert held(home, new)["status"] == "CURRENT"


@pytest.mark.parametrize("kept", [True, False])
def test_a_line_that_took_another_in_has_that_in_its_history(home, monkeypatch, line, kept):  # noqa: F811
    twin = add(home, *seed(home, 1, start=20), title="You tape", judged=["mo-00000014"], **ACTS)
    (i,) = missed(home, went_by=[line])
    model(monkeypatch, changed(i, fold(line, twin)))
    misses.look(home)
    went = [m for m in held(home, line)["moments"]]
    assert stored(home)[-1]["outcome"]["touched"] == [
        {"id": twin, "did": "evidence", "moments": went}, {"id": line, "did": "replaced", "by": twin}]
    if not kept:  # the fit check finds that none of it says anything about the other line
        model(monkeypatch, {"conclusions": [{"id": twin, "acting": [], "against": [], "neither": went}]}, fits=False)
        fit.refresh(home, only={twin})
        assert held(home, twin)["moments"] == ["mo-00000014"]
    for put_back in (False, True):
        if put_back:
            page.restore(home, line)
        assert [c["did"] for c in lines(home)[twin]["changed_by"]] == (["evidence"] if kept else [])
        (gone,) = [c for c in shown(home, i)["conclusions"] if c["id"] == line]
        assert gone["did"] == "replaced" and gone["into"] == {"id": twin, "title": "You tape", "standing": "unreviewed"}


def test_a_line_is_not_put_back_beside_its_double(home):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You want books to last"), add(home, ids[1], title="You stitch")
    distil._apply(home, rethink(changes=[{**BOTH, "moments": ids, "replaces": [a, b], "why": WHY}]), state(home)[1], "2026")
    (new,) = [i for i, e in held(home).items() if e["status"] == "CURRENT"]
    before = state(home)
    with pytest.raises(page.PageError, match="still stands, in the same words"):
        page.restore(home, a)
    assert state(home) == before
    page.answer(home, new, words="I want every book to last")  # told apart, it can come back
    page.restore(home, a)
    assert held(home, a)["status"] == "CURRENT"


def test_a_reason_is_checked_as_it_is_kept(home):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You use self-learn"), add(home, ids[1], title="You stitch")
    long = 'You said "' + "a word and " * 44 + 'they like it".'
    assert len(long) > 500 and voice.faults("why", long) == [] and voice.faults("why", long[:500])
    merge = {**BOTH, "moments": ids, "replaces": [a, b]}
    for change in (fold(b, a, why=long), {**merge, "why": long}):
        assert "longer than 500 characters" in faults(home, change)
    distil._apply(home, rethink(changes=[fold(b, a, why="It saves you time.")]), state(home)[1], "2026")
    told = lines(home)[b]  # the title and the reason are told apart, so that the one does not change what the other says
    assert (told["dropped_because"], told["went_into"]) == ("It saves you time.", {"id": a, "title": "You use self-learn"})


def test_what_was_brought_together_stays_on_the_page_however_long_ago(home):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, ids[1], title="You stitch")
    distil._apply(home, rethink(changes=[fold(a, b)]), state(home)[1], "2026")
    user_model.revise(home, lambda c: user_model._find(c, a)[1].update(lapsed_at="2000-01-01"), by="distiller", message="seed")
    for n in range(31):
        page.answer(home, add(home, ids[2], title=f"You bind {n}"), verdict="not-me")
    shown_ = page.data(home)
    assert shown_["dropped"][-1]["id"] == a and len(shown_["dropped"]) == 31 and shown_["dropped_total"] == 32


def test_a_later_case_is_told_where_a_line_went(home, monkeypatch, line):  # noqa: F811
    twin = add(home, *seed(home, 1, start=20), title="You tape", **ACTS)
    (i,) = missed(home, went_by=[line])
    distil._apply(home, rethink(changes=[fold(line, twin)]), state(home)[1], "2026", "2026")
    prompts = model(monkeypatch, ruling(ruled(i)))
    misses.look(home)
    assert f"    brought together with another line then: {WHY} What they became is {twin}." in prompts[0] and "no longer held" not in prompts[0]
    page.answer(home, twin, verdict="not-me")  # and nothing is said to be part of what is gone
    (j,) = missed(home, start=60, went_by=[line])
    prompts = model(monkeypatch, ruling(ruled(j)))
    misses.look(home)
    assert f"then: {WHY} What they became does not stand any more." in prompts[0]
    gone = lines(home)[line]
    assert (gone["joined"], gone["went_into"], gone["dropped_because"]) == (True, None, WHY)


def test_a_case_puts_no_line_into_one_that_changed_meanwhile(home, monkeypatch, line):  # noqa: F811
    twin = add(home, *seed(home), title="You tape", **ACTS)
    (i,) = missed(home, went_by=[line])
    plain = misses._weigh  # the answer is in; before it is stored, the other line is confirmed

    def weigh(*args):
        found = plain(*args)
        page.answer(home, twin, verdict="right") if not held(home, twin).get("confirmed_at") else None
        return found

    monkeypatch.setattr(misses, "_weigh", weigh)
    prompts = model(monkeypatch, changed(i, fold(line, twin)), ruling(ruled(i)))
    misses.look(home)
    assert f"{twin} changed while you were thinking" in prompts[1] and held(home, line)["status"] == "CURRENT"


# ----------------------------------------------------------- what a line gives way to


def gives_way(home, entry):  # noqa: F811
    """As the page has it, by id, and as the agents read it."""
    text = next(p for p in view.for_agents(home).split("\n\n") if f"{entry}@r" in p)
    return [y["id"] for y in lines(home)[entry]["yields_to"]], next((r.split(": ")[1] for r in text.splitlines() if "gives way to" in r), None)


@pytest.mark.parametrize("how", ["reworded", "joined", "into another", "by the overseer", "by the person"])
def test_a_link_follows_the_line_it_names(home, monkeypatch, how):  # noqa: F811
    ids = seed(home)
    old, other = add(home, *ids[:2], title="You sew", **ACTS), add(home, *ids[2:], title="You stitch", **ACTS)
    points = add(home, ids[0], title="You wax the thread", yields_to=[old], **ACTS)
    assert gives_way(home, points) == ([old], old)
    if how == "by the person":
        new = page.answer(home, old, words="I sew what I can")["entry"]
    elif how == "by the overseer":
        user_model.lapse_entry(home, old, consolidated_into=other, by="overseer")
        new = other
    else:
        model(monkeypatch, rethink(changes=[fold(old, other) if how == "into another" else {
            **BOTH, "moments": ids, "replaces": [old] if how == "reworded" else [old, other], "why": WHY}]))
        distil.distil(home)
        new = held(home, old)["changed_condition"].removeprefix("consolidated-into:")
    assert gives_way(home, points) == ([new], new)
    if how == "reworded":  # put back, it takes its links back, unless the other one stays
        page.restore(home, old)
        assert gives_way(home, points) == ([old], old)


def test_a_link_follows_through_several_and_never_to_itself(home):  # noqa: F811
    ids = seed(home)
    a, b, c, d = (add(home, i, title=f"You bind {i}") for i in ids)
    user_model.revise(home, lambda found: [e.update(yields_to=[a, b, d]) for e in found["D"] if e["id"] == c], by="distiller", message="seed")
    user_model.lapse_entry(home, a, consolidated_into=b, by="overseer")
    assert held(home, c)["yields_to"] == [b, d]  # named once, in its place
    user_model.lapse_entry(home, b, consolidated_into=d, by="overseer")
    assert held(home, c)["yields_to"] == [d]
    user_model.lapse_entry(home, d, consolidated_into=c, by="overseer")
    assert held(home, c)["yields_to"] == []


def test_a_link_to_a_line_that_was_dropped_waits_for_it(home):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, ids[1], title="You stitch")
    points = add(home, ids[2], title="You wax the thread", yields_to=[a])
    user_model.lapse_entry(home, a, consolidated_into=b, by="overseer")
    page.answer(home, b, verdict="not-me")
    assert lines(home)[points]["yields_to"] == []
    page.restore(home, b)
    assert [y["id"] for y in lines(home)[points]["yields_to"]] == [b]


@pytest.mark.parametrize("dropped", [False, True])
def test_a_link_follows_what_one_write_ended_together(home, dropped):  # noqa: F811
    ids = seed(home)
    a, b, last = (add(home, i, title=f"You bind {i}") for i in ids[:3])
    points = add(home, ids[3], title="You wax the thread", yields_to=[a])

    def end(found):
        entries = {e["id"]: e for e in found["D"]}
        user_model.lapsed(entries[a], f"consolidated-into:{b}")
        user_model.lapsed(entries[b], "You never do." if dropped else f"consolidated-into:{last}")

    user_model.revise(home, end, by="distiller", message="seed")
    assert held(home, points)["yields_to"] == ([a] if dropped else [last])
    if dropped:  # nothing took its place, so the link is there again when it is
        page.restore(home, a)
        assert held(home, points)["yields_to"] == [a]


@pytest.mark.parametrize("first", ["the line", "the one it gives way to"])
def test_a_link_of_a_dropped_line_is_right_when_all_is_put_back(home, first):  # noqa: F811
    ids = seed(home)
    a = add(home, ids[0], title="You sew")
    points = add(home, ids[2], title="You wax the thread", yields_to=[a])
    page.answer(home, points, verdict="not-me")
    b = reworded(home, a)
    for i in (points, a) if first == "the line" else (a, points):
        page.restore(home, i)
    assert held(home, b)["status"] == "LAPSED" and gives_way(home, points) == ([a], a)


def test_no_agent_is_told_to_give_way_to_a_line_that_was_dropped(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    a = add(home, ids[0], title="You sew")
    points = add(home, ids[2], title="You wax the thread", yields_to=[a], **ACTS)
    page.answer(home, a, verdict="not-me")
    assert held(home, points)["yields_to"] == [a]  # kept, for when it is put back
    assert gives_way(home, points) == ([], None)
    (i,) = missed(home, went_by=[points])
    prompts = model(monkeypatch, ruling(ruled(i)), "Because you said so.")
    misses.look(home)
    page.ask(home, "why?", about=points)
    behind, _ids = discuss._behind(home, {"kind": "entry", "ref": points}, state(home)[1])
    assert "You wax the thread" in behind and all("You wax the thread" in p for p in prompts)
    assert not any("gives way to: " in text for text in (*prompts, behind))
    page.restore(home, a)
    assert gives_way(home, points) == ([a], a)


def test_a_new_line_may_give_way_to_one_that_went_into_another_in_the_same_answer(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    a, b = add(home, *ids[:2], title="You sew"), add(home, *ids[2:], title="You stitch", **ACTS)
    model(monkeypatch, rethink(changes=[fold(a, b), {**BOTH, "moments": ids, "yields_to": [a]}]))
    distil.distil(home)
    (new,) = [e for e in held(home).values() if e["title"] == BOTH["title"]]
    assert new["yields_to"] == [b]
