"""A principle the person rewords keeps its place and its evidence."""

import json

import pytest

from self_learn import statements, user_model
from self_learn.portrait import discuss, distil, fit, misses, moments, page, view
from support import git
from test_portrait import ACTS, home, model, proposal, seed  # noqa: F401  (home is a fixture)
from test_portrait_challenge import NEW, case, later, night
from test_portrait_count import fold
from test_portrait_discuss import drafted, line
from test_portrait_fit import add, answers, fits, held
from test_portrait_links import P, Q, edit, principle
from test_portrait_misses import WHY, missed, rethink, ruled, ruling, shown
from test_portrait_misses_guards import evidence

MINE = "I mend what broke"


def test_the_order_and_remaining_questions_are_saved_together(home):  # noqa: F811
    a, b, c, d = seed(home)
    q = principle(home, Q)
    p = principle(home, P, yields_to=[q], limits="Except toys.", moments=[a, b], against=[a, c, d])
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
    assert fit.refresh(home, only={new})["phrased"] == 1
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


def test_fit_can_move_inherited_moments_but_never_add_one(home, own, monkeypatch):  # noqa: F811
    a, b, c = moments.load(home).moments
    (extra,) = seed(home, 1, start=8)
    before = held(home, own)
    prompts = model(monkeypatch, answers(fits(own, [a, c, extra], [b])), fits=False)
    done = fit.refresh(home, only={own})
    assert done["judged"] == 3 and done["left"]["moments"] == 0
    assert own in prompts[0] and extra not in prompts[0]
    assert held(home, own) == {**before, "moments": [a, c], "against": [b], "judged": [a, b, c]}


@pytest.fixture
def ordered(home):  # noqa: F811
    seed(home)
    ids = [principle(home, title) for title in (P, Q, "You sew by hand")]
    doc = {"order": ids, "order_kept": ids}
    user_model.revise(home, lambda _: None, by="human", message="order",
                      also=lambda _: {view.portrait_path(home): json.dumps(doc)})
    return ids


def check_order(home, expected):  # noqa: F811
    assert [e["id"] for e in page.data(home)["principles"]] == expected
    doc = view.portrait(home)
    assert doc["order"] == doc["order_kept"] == expected


@pytest.mark.parametrize("drop,twice", [(False, False), (True, False), (False, True), (True, True)])
def test_put_back_keeps_their_order_among_several(home, ordered, monkeypatch, drop, twice):  # noqa: F811
    p, q, r = ordered
    new = page.answer(home, p, words=MINE)["entry"]
    if twice:
        new = page.answer(home, new, words="I mend books")["entry"]
    check_order(home, [new, q, r])
    if drop:
        page.answer(home, new, verdict="not-me")
    page.restore(home, p)
    expected = ordered if drop else [new, p, q, r]
    assert [e["id"] for e in page.data(home)["principles"]] == expected
    doc = view.portrait(home)
    assert doc["order"] == doc["order_kept"] == [new, p, q, r]
    wrong = [q, p, r] if drop else [new, q, p, r]
    prompts = model(monkeypatch, rethink(order=wrong), rethink(order=expected))
    distil.distil(home)
    assert "they chose this order" in prompts[1]
    assert view.portrait(home)["order"] == expected
    assert view.portrait(home)["order_kept"] == [new, p, q, r]


def test_putting_both_wordings_back_keeps_both_places(home, ordered):  # noqa: F811
    p, q, r = ordered
    new = page.answer(home, p, words=MINE)["entry"]
    page.answer(home, new, verdict="not-me")
    page.restore(home, p)
    assert [e["id"] for e in page.data(home)["principles"]] == ordered
    page.restore(home, new)
    check_order(home, [new, p, q, r])


def test_undo_of_the_first_chosen_order_leaves_none_chosen(home, monkeypatch):  # noqa: F811
    seed(home)
    p, q, r = [principle(home, title) for title in (P, Q, "You sew by hand")]
    model(monkeypatch, rethink(order=[p, q, r]), drafted("Yes.", order=[r, p, q]))
    distil.distil(home)
    assert view.portrait(home)["order"] == [p, q, r] and not view.portrait(home).get("order_kept")
    disc = discuss.start(home, "all")["discussion"]
    discuss.say(home, disc, "Sewing comes first")
    discuss.apply(home, disc, 1)
    new = page.answer(home, p, words=MINE)["entry"]
    check_order(home, [r, new, q])
    discuss.undo(home, disc)
    shown_order = [e["id"] for e in page.data(home)["principles"]]
    assert shown_order == [new, q, r] and view.portrait(home)["order_kept"] == []
    prompts = model(monkeypatch, rethink(order=shown_order))
    distil.distil(home)
    assert len(prompts) == 1 and view.portrait(home)["order"] == shown_order


@pytest.mark.parametrize("confirm", [False, True])
def test_new_principle_in_front_does_not_displace_a_late_answer(home, ordered, monkeypatch, confirm):  # noqa: F811
    p, q, r = ordered
    plan = proposal(list(moments.load(home).moments), order=["root", p, r])
    plan["changes"].append({"do": "drop", "id": q, "why": "You glue toys now."})
    prompts = model(monkeypatch, plan)
    real, answered = distil.answer, []

    def meanwhile(*args, **kwargs):
        result = page.answer(home, q, verdict="right") if confirm else page.answer(home, q, words=MINE)
        answered.append(result["entry"])
        return real(*args, **kwargs)

    monkeypatch.setattr(distil, "answer", meanwhile)
    assert distil.distil(home)["principles"] == 1 and len(prompts) == 1
    first, *rest = page.data(home)["principles"]
    assert first["title"] == plan["changes"][0]["title"]
    assert [e["id"] for e in rest] == view.portrait(home)["order_kept"] == [p, answered[0], r]
    assert view.portrait(home)["order"] == [first["id"], p, answered[0], r]


@pytest.mark.parametrize("change", ["drop", "replace"])
def test_rethink_under_way_cannot_displace_their_new_words(home, ordered, monkeypatch, change):  # noqa: F811
    p, q, r = ordered
    if change == "replace":
        plan = proposal(list(moments.load(home).moments), order=[p, "root", r])
        plan["changes"][0]["replaces"] = [q]
    else:
        plan = rethink(order=[p, r], changes=[{"do": "drop", "id": q, "why": "You glue toys now."}])
    prompts = model(monkeypatch, plan)
    real = distil.answer
    made = []

    def meanwhile(*args, **kwargs):
        made.append(page.answer(home, q, words=MINE)["entry"])
        return real(*args, **kwargs)

    monkeypatch.setattr(distil, "answer", meanwhile)
    distil.distil(home)
    assert len(prompts) == 1 and q in prompts[0]
    check_order(home, [p, made[0], r])


@pytest.mark.parametrize("reorder", [False, True])
def test_undo_of_an_earlier_draft_leaves_the_new_words_in_place(home, ordered, monkeypatch, reorder):  # noqa: F811
    p, q, r = ordered
    disc = discuss.start(home, "entry", q)["discussion"]
    model(monkeypatch, drafted("Yes.", entries=[line("y", [q], "You choose good tools")]))
    discuss.say(home, disc, "Good tools")
    discuss.apply(home, disc, 1)
    y = view.portrait(home)["order"][1]
    assert y != q
    new = page.answer(home, p, words=MINE)["entry"]
    check_order(home, [new, y, r])
    if reorder:
        after = discuss.start(home, "all")["discussion"]
        model(monkeypatch, drafted("Yes.", order=[r, new, y]))
        discuss.say(home, after, "Sewing comes first")
        discuss.apply(home, after, 1)
        check_order(home, [r, new, y])
    discuss.undo(home, disc)
    check_order(home, [r, new, q] if reorder else [new, q, r])


@pytest.mark.parametrize("side", ["against", "neither"])
def test_a_last_moment_kept_only_as_support_follows_its_verdict(home, monkeypatch, side):  # noqa: F811
    (m,) = seed(home, 1)
    old = principle(home, P, moments=[m], **ACTS)
    model(monkeypatch, answers(fits(old, **{side: [m]})), fits=False)
    fit.refresh(home, only={old})
    assert held(home, old)["unfit_kept"] == f"{m} {side}"
    new = page.answer(home, old, words=P.upper() + ".")["entry"]
    row = held(home, new)
    assert row.get("moments", []) == []
    assert row.get("against", []) == ([m] if side == "against" else [])
    assert user_model.taken_off(row) == ([m] if side == "neither" else [])


def test_a_different_title_gets_a_fresh_verdict_even_for_the_last_moment(home, monkeypatch):  # noqa: F811
    (m,) = seed(home, 1)
    old = principle(home, P, moments=[m], unfit_kept=f"{m} against")
    new = page.answer(home, old, words=MINE)["entry"]
    model(monkeypatch, answers({"id": new, **ACTS}), answers(fits(new, against=[m])), fits=False)
    assert fit.refresh(home, only={new})["judged"] == 1
    row = held(home, new)
    assert row["against"] == [m] and not row.get("moments") and not row.get("unfit_kept")


def test_undo_restores_the_places_on_both_sides_of_new_words(home, ordered, monkeypatch):  # noqa: F811
    p, q, r = ordered
    disc = discuss.start(home, "all")["discussion"]
    model(monkeypatch, drafted("Yes.", entries=[line("y", [p, r], "You mend by hand")]))
    discuss.say(home, disc, "Those go together")
    discuss.apply(home, disc, 1)
    new = page.answer(home, q, words=MINE)["entry"]
    assert [e["id"] for e in page.data(home)["principles"]] == [view.portrait(home)["order"][0], new]
    discuss.undo(home, disc)
    check_order(home, [p, new, r])
