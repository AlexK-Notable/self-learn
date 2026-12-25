"""How many lines the model of the user holds, and bringing two together (S-253).

What would hurt: a model that only ever grows; a line that goes without a reason
the person can read, or takes what spoke against it along; a true line told to
the agents as no longer held; or a put-back that costs a second line."""

from __future__ import annotations

import pytest

from self_learn import user_model
from self_learn.portrait import discuss, distil, moments, page, view
from test_portrait import ACTS, S1, home, model, seed  # noqa: F401  (home is a fixture)
from test_portrait_fit import add, held
from test_portrait_misses import lines, missed, rethink

WHY = "Both say that you want a book to last."
BOTH = {"do": "belief", "key": "both", "title": "You want books to last", "because": "You said so.", "about": "quality", **ACTS}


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
    wide = add(home, *ids[:3], title="You want books to last", judged=[ids[5]], **ACTS)
    narrow = add(home, ids[2], ids[3], ids[5], against=[ids[1], ids[4]], title="You sew an atlas")
    if confirmed:
        page.answer(home, wide, verdict="right")
    model(monkeypatch, rethink(changes=[fold(narrow, wide)]))
    done = distil.distil(home)
    assert done["joined"] == 1 and done["dropped"] == 0
    stands, gone = held(home, wide), held(home, narrow)
    # Its evidence goes along on both sides; what was found to say nothing about the other line does not,
    # nor what stands on the other side there.
    assert (stands["status"], stands["moments"], stands["against"]) == ("CURRENT", ids[:4], [ids[4]])
    assert (gone["status"], gone["changed_condition"]) == ("LAPSED", f"consolidated-into:{wide}")
    assert lines(home)[narrow]["dropped_because"] == f"Became part of: You want books to last. {WHY}"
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
    a, b = add(home, ids[0], ids[1], against=[ids[4]], title="You sew"), add(home, ids[2], against=[ids[0], ids[5]], title="You stitch")
    joined = {**BOTH, "moments": [ids[3]], "replaces": [a, b]}
    assert "say why" in faults(home, joined)
    assert "names an id" in faults(home, {**joined, "why": f"Both are {a}."})
    assert "say why" not in faults(home, {**joined, "replaces": [a]})
    model(monkeypatch, rethink(changes=[{**joined, "why": WHY}]))
    assert distil.distil(home)["joined"] == 2
    (new,) = [e for e in held(home).values() if e["status"] == "CURRENT"]
    assert set(new["moments"]) == set(ids[:4]) and new["against"] == [ids[4], ids[5]]
    assert [lines(home)[i]["dropped_because"] for i in (a, b)] == [f"Became part of: You want books to last. {WHY}"] * 2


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
