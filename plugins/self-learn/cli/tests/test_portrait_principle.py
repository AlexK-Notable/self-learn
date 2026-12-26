"""A principle the person rewords keeps its place and its evidence."""

import json

import pytest

from self_learn import statements, user_model
from self_learn.portrait import distil, fit, misses, moments, page, view
from support import git
from test_portrait import ACTS, home, model, seed  # noqa: F401  (home is a fixture)
from test_portrait_challenge import NEW, case, later, night
from test_portrait_count import fold
from test_portrait_fit import add, answers, fits, held
from test_portrait_links import P, Q, edit, principle
from test_portrait_misses import WHY, missed, rethink, ruled, ruling, shown
from test_portrait_misses_guards import evidence

MINE = "I mend what broke"


def test_the_order_and_remaining_questions_are_saved_together(home):  # noqa: F811
    a, b, c, d = seed(home)
    q = principle(home, Q)
    p = principle(home, P, yields_to=[q], limits="Except toys.", moments=[a, b], against=[c, d])
    other = add(home, title=MINE + ".", judged=[b, d])
    page.answer(home, other, verdict="not-me")
    incoming = add(home, yields_to=[p])
    keep = {"text": "What about cloth?", "beliefs": [q], "misses": [a]}
    closed = {"text": "What about toys?", "beliefs": [p], "misses": [b]}
    doc = {"order": [p, q], "order_kept": [p, q], "unsure": [keep, closed], "portrait": ["You like linen."]}
    user_model.revise(home, lambda _: None, by="human", message="order",
                      also=lambda _: {view.portrait_path(home): json.dumps(doc)})
    new = page.answer(home, p, words=MINE)["entry"]
    assert view.portrait(home) == {**doc, "order": [new, q], "order_kept": [new, q], "unsure": [keep]}
    assert {"user-model.md", "user-portrait.json"} <= set(git(home, "show", "--name-only", "--format=", "HEAD").stdout.split())
    rows = held(home)
    assert user_model.went_into(rows[p]) == new and rows[incoming]["yields_to"] == [new]
    mine = rows[new]
    assert (mine["about"], mine["limits"], mine["yields_to"]) == ("quality", "Except toys.", [q])
    assert (mine["moments"], mine["against"], user_model.taken_off(mine)) == ([a], [c], [b, d])
    assert (mine["source"], mine["recorded_by"], mine["ref"]) == ("own-words", "human", statements.list_statements(home)[-1]["id"])
    assert user_model.vouched(mine) and "provisional" not in mine


def test_a_won_case_against_the_new_words_still_writes_a_principle(home, monkeypatch):  # noqa: F811
    p, q = principle(home, P), principle(home, Q)
    new = page.answer(home, p, words=MINE)["entry"]
    assert [e["id"] for e in page.data(home)["principles"]] == [new, q]  # even before the first explicit order
    assert view.portrait(home)["order"] == [new, q]
    model(monkeypatch, answers({"id": new, **ACTS}))
    assert fit.refresh(home, only={new})["calls"] == 0
    ids = later(home, 6, 50)
    prompts = model(monkeypatch, night(new, case(new, ids), order=[new, q]), {"verdict": "changes", "why": "Six times since."})
    assert distil.distil(home)["argued"] == 1
    assert new in prompts[0].split("WHAT THEY SETTLED")[1]
    assert f"PRINCIPLES IN THEIR OWN WORDS (do not add evidence to these)\n- {new}" in prompts[0]
    won, second = page.data(home)["principles"]
    assert (won["title"], won["standing"], second["id"]) == (NEW["title"], "unreviewed", q)
    assert view.portrait(home)["order"] == [won["id"], q] and user_model.went_into(held(home, new)) == won["id"]


@pytest.mark.parametrize("change", ["replaced", "restored", "title"])
def test_the_principle_changed_before_the_lock(home, monkeypatch, change):  # noqa: F811
    old, say = principle(home, P), page._say

    def meanwhile(*args):
        statement = say(*args)
        monkeypatch.setattr(page, "_say", say)
        if change == "replaced":
            page.answer(home, old, words=MINE)
        elif change == "restored":
            page.answer(home, old, verdict="not-me")
            page.restore(home, old)
        else:
            edit(home, old, title=MINE)
        return statement

    monkeypatch.setattr(page, "_say", meanwhile)
    with pytest.raises(page.PageError, match="Reload"):
        page.answer(home, old, words="I fix books")
    assert [e["title"] for e in page.data(home)["principles"]] == [P if change == "restored" else MINE]
    if change != "replaced":
        return
    before = git(home, "rev-parse", "HEAD").stdout
    with pytest.raises(page.PageError, match="Reload"):
        page.answer(home, old, words="I fix books")
    assert git(home, "rev-parse", "HEAD").stdout == before


def test_rewording_a_conclusion_still_goes_to_a(home):  # noqa: F811
    a, b = seed(home, 2)
    p = principle(home, P)
    old = add(home, a, against=[b], limits="Except toys.", yields_to=[p])
    new = page.answer(home, old, words=MINE)["entry"]
    containers = user_model.show(home)["containers"]
    (own,) = containers["A"]
    assert (own["id"], own["about"], own["moments"]) == (new, "quality", [a])
    assert user_model.vouched(own) and user_model.went_into(held(home, old)) == new
    assert not any(own.get(key) for key in ("limits", "against", "yields_to"))
    assert [e["id"] for e in containers["F"]] == [p] and view.portrait(home) == {}


@pytest.fixture
def own(home):  # noqa: F811
    """Seed the new shape independently so a broken writer cannot mask a broken guard."""
    a, b, c = seed(home, 3)
    return principle(home, MINE, source="own-words", recorded_by="human", moments=[a, b], against=[c], **ACTS)


@pytest.mark.parametrize("merge", [False, True])
def test_rethink_refuses_even_at_write_time(home, own, monkeypatch, merge):  # noqa: F811
    monkeypatch.setattr(distil, "MERGING", merge)
    (more,) = seed(home, 1, start=8)
    other = add(home, more)
    before = held(home)
    change = fold(other, own) if merge else evidence(own, more)
    plan = rethink(order=[own], changes=[change])
    known = moments.load(home).moments
    wrong = distil.check(plan, user_model.show(home)["containers"], known)
    distil._apply(home, plan, known, "2026")
    assert held(home) == before
    assert len(wrong) == 1 and own in wrong[0] and ("own words" if merge else "evidence included") in wrong[0]


def test_a_missed_prediction_cannot_add_evidence(home, own, monkeypatch):  # noqa: F811
    (i,) = missed(home, went_by=[own])
    before = held(home, own)
    prompts = model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[evidence(own, i)])), ruling(ruled(i)))
    misses.look(home)
    assert held(home, own) == before and shown(home, i)["kind"] == "kept"
    assert "this line is theirs" in prompts[0] and "you may add evidence to it" not in prompts[0]
    assert "evidence included" in prompts[1]


def test_fit_cannot_move_inherited_moments_or_leave_them_queued(home, own, monkeypatch):  # noqa: F811
    a, b, c = moments.load(home).moments
    other = principle(home, Q, moments=[a, b], against=[c], **ACTS)
    page.answer(home, other, verdict="right")
    before = held(home, own)
    prompts = model(monkeypatch, answers(*(fits(i, [a, c], [b]) for i in (own, other))), fits=False)
    done = fit.refresh(home, only={own, other})
    assert held(home, other)["against"] == [b] and other in prompts[0]
    assert held(home, own) == before and own not in prompts[0]
    assert done["judged"] == 3 and done["left"]["moments"] == 0
