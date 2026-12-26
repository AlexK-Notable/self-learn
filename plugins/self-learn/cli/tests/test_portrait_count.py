"""How many lines the model of the user holds, and what becomes of one that ends (S-253).

What would hurt: a model that only ever grows; a line that goes without a reason
the person can read, or takes what spoke against it along; a true line told to
the agents as no longer held; or a put-back that costs a second line."""

from __future__ import annotations

import json

import pytest

from self_learn import user_model
from self_learn.portrait import challenge, discuss, distil, misses, moments, page, view
from test_portrait import ACTS, home, model, seed  # noqa: F401  (home is a fixture)
from test_portrait_challenge import case, later
from test_portrait_fit import add, held
from test_portrait_misses import WHY as LEARNED, left, line, lines, missed, rethink, ruled, ruling  # noqa: F401  (line is a fixture)
from test_portrait_misses_guards import draft
from test_portrait_seams import stored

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


def joined(home, line, into):  # noqa: F811
    """*line* as it is stored once it was brought together with *into*, for a reason."""
    def end(found):
        entry = user_model._find(found, line)[1]
        user_model.lapsed(entry, f"consolidated-into:{into}")
        entry["joined_because"] = WHY

    user_model.revise(home, end, by="distiller", message="seed")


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
    # A look at the past is not told what came of using the model.
    assert "(one moment)" in told(home, "2026-01-31") and "gone by" not in told(home, "2026-01-31")


def test_a_line_that_is_theirs_is_not_offered(home):  # noqa: F811
    ids = seed(home)
    mine, other = add(home, ids[0], title="You sew"), add(home, ids[0], title="You sew by hand")
    page.answer(home, mine, verdict="right")
    text = told(home)
    assert f"- {mine}" not in text and text.split("came up: ")[1] == other


def test_two_lines_with_one_id_are_told_by_the_id(home):  # noqa: F811
    """No writer makes these, and every reader takes them: what stands under the id last counts for both."""
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, *ids[:3], title="You stitch", confirmed_at="2026-01-01")
    user_model.revise(home, lambda c: user_model._find(c, b)[1].update(id=a), by="distiller", message="seed")
    assert "rest on little" not in told(home) and told(home).split("came up: ")[1] == f"{a}, {a}"


def test_the_number_never_changes_what_is_asked(home, monkeypatch):  # noqa: F811
    for i in seed(home):
        add(home, i, title=f"You bind {i}")
    asked = []
    for aim in (3, 4, 50):
        monkeypatch.setattr(distil, "BELIEFS", aim)
        asked.append(told(home).replace(f"about {aim})", ""))
    assert asked[0] == asked[1] == asked[2] and "You bind" in asked[0]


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
    done = distil.distil(home)
    assert [held(home, i)["status"] for i in entries] == ["CURRENT"] * 4
    assert {k: done[k] for k in ("principles", "beliefs", "dropped", "joined", "evidence", "argued")} == dict.fromkeys(
        ("principles", "beliefs", "dropped", "joined", "evidence", "argued"), 0)  # the job stores it and the CLI prints it


def test_putting_one_back_costs_no_other_line(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    a, b = add(home, *ids[:2], title="You sew"), add(home, *ids[2:], title="You stitch", **ACTS)
    model(monkeypatch, rethink(changes=[{**BOTH, "moments": ids, "replaces": [a, b], "why": WHY}]))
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
    for change in ({"do": "evidence", "id": a, "moments": [ids[3]]}, {"do": "drop", "id": a, "why": WHY}):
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


# ---------------------------------------------------- what a put-back may end


def test_a_put_back_ends_what_was_only_that_line_in_other_words(home):  # noqa: F811
    a = add(home, *seed(home), title="You sew")
    new = reworded(home, a)
    assert page.restore(home, a)["message"] == "Put back."
    assert (held(home, a)["status"], held(home, new)["status"]) == ("CURRENT", "LAPSED")


SINCE = ["they wrote it", "they confirmed it", "it is in a draft", "an agent put another into it"]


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
    user_model.lapse_entry(home, a, consolidated_into=b, by="overseer")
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
    user_model.lapse_entry(home, c, consolidated_into=made, by="overseer")
    with pytest.raises(page.PageError, match="has changed again since"):
        discuss.undo(home, disc)
    assert held(home, made)["status"] == "CURRENT"


# ------------------------------------------------------- one line for several


def test_one_line_may_replace_several_and_nothing_pushes_for_it(home, monkeypatch, line):  # noqa: F811
    ids = seed(home)
    add(home, *ids, title="You tape", **ACTS)
    twin = add(home, *ids, title="You sew by hand", **ACTS)  # the same evidence, and not pointed out
    doctrines, plain = [distil.DOCTRINE], misses.answer
    monkeypatch.setattr(misses, "answer", lambda home, **k: doctrines.append(k["doctrine"]) or plain(home, **k))
    (i,) = missed(home, went_by=[line])
    prompts = model(monkeypatch, ruling(ruled(i)))
    misses.look(home)
    for text in (prompts[0], distil._prompt(home, *state(home), None)):
        flat = " ".join(text.split())
        assert "Bringing lines together is not asked for" in flat and 'one new line that "replaces" both is fine, with a "why"' in flat
        assert "Do not bring lines together" not in flat and "stay side by side" not in flat and '"into"' not in flat
    assert twin in told(home) and "share" not in told(home) and "also stand behind" not in told(home)
    assert len(doctrines) == 2 and not any("share their evidence" in d or "ring lines together" in d for d in doctrines)


@pytest.mark.parametrize("where", ["the rethink", "a case"])
def test_one_line_for_several_takes_over_what_speaks_for_and_against_them(home, monkeypatch, line, where):  # noqa: F811
    q, m, n, r, x = seed(home, 5, start=20)
    a, b = add(home, q, against=[m], title="You sew", **ACTS), add(home, n, against=[r, m], title="You stitch", **ACTS)
    both = {**BOTH, "moments": [x], "replaces": [a, b]}
    if where == "a case":
        (i,) = missed(home, went_by=[line])
        prompts = model(monkeypatch, changed(i, both), changed(i, {**both, "why": WHY}))
        misses.look(home)
        assert left(home) == [] and {t["did"] for t in stored(home)[-1]["outcome"]["touched"]} == {"wrote", "replaced"}
    else:
        prompts = model(monkeypatch, rethink(changes=[both]), rethink(changes=[{**both, "why": WHY}]))
        distil.distil(home)
        # The evidence check reads each of them against the new words the same night.
        assert all(i in prompts.judged[0] for i in (q, m, n, r, x))
    assert len(prompts) == 2 and "say why" in prompts[1]  # without a reason it goes back once, like a drop
    (new,) = [e for e in held(home).values() if e["title"] == BOTH["title"]]
    assert (new["status"], set(new["moments"]), set(new["against"])) == ("CURRENT", {x, q, n}, {m, r})
    # The person is told of each what it became and why, however long ago, and can have it back.
    for old in (a, b):
        gone = lines(home)[old]
        assert (gone["joined"], gone["went_into"], gone["dropped_because"]) == (True, {"id": new["id"], "title": BOTH["title"]}, WHY)
    page.restore(home, b)
    assert held(home, new["id"])["status"] == held(home, b)["status"] == "CURRENT"


@pytest.mark.parametrize("how", ["the lines differ", "the answer says for", "the answer says against", "the answer says both"])
def test_no_moment_counts_for_and_against_one_line_for_several(home, how):  # noqa: F811
    m, n, x, *_ = seed(home)
    a = add(home, *([n] if how == "the answer says for" else [m, n]), against=[m] if how == "the answer says for" else [], title="You sew")
    b = add(home, n, against=[m] if how == "the lines differ" else [], title="You stitch")
    said = {"the answer says for": {"moments": [x, m]}, "the answer says against": {"against": [m]},
            "the answer says both": {"moments": [x, m], "against": [m]}}.get(how, {})
    change = {**BOTH, "moments": [x], "replaces": [a, b], "why": WHY, **said}
    assert not faults(home, change)
    distil._apply(home, rethink(changes=[change]), state(home)[1], "2026")
    (new,) = [e for e in held(home).values() if e["title"] == BOTH["title"]]
    assert (new["moments"], new["against"]) == ([x, n], [m])


def test_a_case_that_would_turn_a_moment_round_by_the_way_goes_back(home, monkeypatch, line):  # noqa: F811
    m, n = seed(home, 2, start=20)
    twin, (i,) = add(home, n, against=[m], title="You tape", **ACTS), missed(home, went_by=[line])
    both = {**BOTH, "moments": [i, m], "replaces": [line, twin], "why": WHY}
    prompts = model(monkeypatch, changed(i, both), changed(i, {**both, "moments": [i]}))
    misses.look(home)
    assert "speak against it or a line it replaces" in prompts[1] and left(home) == []
    new = held(home, user_model.went_into(held(home, twin)))
    assert m in new["against"] and m not in new["moments"]


def test_lines_are_not_replaced_by_one_that_nothing_would_speak_for(home):  # noqa: F811
    m, n, *_ = seed(home)
    a, b = add(home, m, against=[n], title="You sew"), add(home, n, against=[m], title="You stitch")
    change = {**BOTH, "moments": [m], "replaces": [a, b], "why": WHY}
    before = state(home)
    assert "rests on no moment" in faults(home, change) and f"no support for it: {m}" in faults(home, change)
    distil._apply(home, rethink(changes=[change]), before[1], "2026")  # even unchecked
    assert state(home) == before


def test_a_principle_for_several_needs_three_that_do_not_speak_against_them(home):  # noqa: F811
    m, n, x, y = seed(home)
    a, b = add(home, n, against=[m], title="You sew"), add(home, n, title="You stitch")
    change = {**BOTH, "do": "principle", "moments": [m, n, x], "replaces": [a, b], "why": WHY}
    assert "needs three moments" in " ".join(distil.check(rethink(changes=[change], order=["both"]), *state(home)))
    assert not distil.check(rethink(changes=[{**change, "moments": [m, n, x, y]}], order=["both"]), *state(home))
    assert not distil.check(rethink(changes=[{**change, "replaces": [b]}], order=["both"]), *state(home))  # one line put in other words may answer it


def test_only_a_finding_about_those_very_words_keeps_a_moment_off(home):  # noqa: F811
    """What the evidence check found stays found, and the new line says so."""
    m, n, x, y = seed(home)
    earlier = add(home, x, title=BOTH["title"], judged=[m, x])
    user_model.lapse_entry(home, earlier, changed_condition="You never do.", by="overseer")
    a, b = add(home, n, against=[m], title="You sew"), add(home, y, title="You stitch")
    distil._apply(home, rethink(changes=[{**BOTH, "moments": [x], "replaces": [a, b], "why": WHY}]), state(home)[1], "2026")
    new = held(home, user_model.went_into(held(home, a)))
    assert (new["moments"], new.get("against"), user_model.taken_off(new)) == ([x, n, y], None, [m])


def test_the_reason_for_one_line_in_place_of_several_is_theirs_to_read(home):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, ids[1], title="You stitch")
    both = {**BOTH, "moments": [ids[2]], "replaces": [a, b]}
    assert "say why" in faults(home, both) and "names an id" in faults(home, {**both, "why": f"Both are {a}."})
    assert not faults(home, {**both, "why": WHY}) and not faults(home, {**both, "replaces": [a]})


def test_one_line_in_other_words_leaves_what_spoke_against_the_old_ones(home):  # noqa: F811
    m, n, *_ = seed(home)
    a = add(home, n, against=[m], title="You sew")
    distil._apply(home, rethink(changes=[{**BOTH, "moments": [n], "replaces": [a], "why": WHY}]), state(home)[1], "2026")
    new = held(home, user_model.went_into(held(home, a)))
    assert not new.get("against") and new["rewrote"] == a
    assert (lines(home)[a]["joined"], lines(home)[a]["dropped_because"]) == (False, f"Became: {BOTH['title']}")


def test_one_line_for_several_brings_what_the_case_before_left_out(home, monkeypatch):  # noqa: F811
    """The reviewer's second example."""
    q, m, n, r, p = seed(home, 5)
    a, b, c = add(home, q, against=[m], title="You sew"), add(home, n, title="You tape"), add(home, r, title="You staple")
    distil._apply(home, rethink(), state(home)[1], "2026", "2026")
    i, j = missed(home, went_by=[a, b], n=2)
    model(monkeypatch, ruling(
        ruled(i, "changed", LEARNED, changes=[{**BOTH, "title": "You sew by hand", "moments": [q], "replaces": [a]},
                                              {"do": "evidence", "id": b, "moments": [p]}]),
        ruled(j, "changed", LEARNED, changes=[{**BOTH, "title": "You tape a spine", "moments": [m], "replaces": [b, c], "why": WHY}])))
    before = standing(home)
    assert misses.look(home)["calls"] == 1 and left(home) == []
    (d,) = [e for e in held(home).values() if e["title"] == "You tape a spine"]
    assert d["status"] == "CURRENT" and set(d["moments"]) == {m, n, p, r} and before <= standing(home)


def test_a_line_they_settled_meanwhile_stays_and_the_other_is_replaced(home):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, ids[1], against=[ids[3]], title="You stitch")
    page.answer(home, a, verdict="right")
    change = {**BOTH, "moments": [ids[2]], "replaces": [b, a], "why": WHY}
    assert f"{a}: the person wrote or confirmed it" in faults(home, change)
    distil._apply(home, rethink(changes=[change]), state(home)[1], "2026")
    (new,) = [e for e in held(home).values() if e["title"] == BOTH["title"]]
    assert (held(home, a)["status"], held(home, b)["status"], new["moments"], new["against"]) == ("CURRENT", "LAPSED", [ids[2], ids[1]], [ids[3]])
    page.restore(home, b)  # it was written for more than this one
    assert held(home, new["id"])["status"] == "CURRENT"


@pytest.mark.parametrize("into", ["another", "itself", "none there", "argued against"])
@pytest.mark.parametrize("where", ["the rethink", "a case"])
def test_a_drop_into_another_is_a_drop(home, monkeypatch, line, where, into):  # noqa: F811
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


@pytest.mark.parametrize("where", ["the rethink", "a case"])
def test_a_new_line_that_gives_way_to_itself_costs_only_that_link(home, monkeypatch, line, where):  # noqa: F811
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


def test_a_batch_is_made_in_turn(home, monkeypatch, pair):  # noqa: F811
    """The first answer leaves the moment out, and the second, about a line the first gave evidence, brings it."""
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


def test_evidence_and_an_end_of_one_line_are_made_in_turn(home, monkeypatch, pair):  # noqa: F811
    _a, b, ids = pair
    i, j = missed(home, went_by=[b], n=2)
    model(monkeypatch, ruling(ruled(i, "changed", LEARNED, changes=[{"do": "evidence", "id": b, "against": [i]}]),
                              ruled(j, "changed", LEARNED, changes=[drop(b)])))
    before = standing(home)
    misses.look(home)
    assert left(home) == [] and held(home, b)["status"] == "LAPSED" and before - {ids[2]} <= standing(home)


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
    assert "Write a new line only for what no line says yet" in " ".join(doctrines[0].split("On the cases:")[1].split())


def test_putting_back_what_a_case_brought_together_costs_no_other_line(home, monkeypatch, line):  # noqa: F811
    twin = add(home, *seed(home), title="You tape", **ACTS)
    (i,) = missed(home, went_by=[line])
    model(monkeypatch, changed(i, {**BOTH, "moments": [i], "replaces": [line, twin], "why": WHY}))
    misses.look(home)
    (stood,) = [k for k, e in held(home).items() if e["status"] == "CURRENT"]
    assert stored(home)[-1]["outcome"]["touched"][-1] == {"id": twin, "did": "replaced", "by": stood}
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
def test_putting_all_of_them_back_in_any_order_leaves_the_one_they_went_into(home, order):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, ids[1], title="You stitch")
    into = add(home, ids[2], title="You bind by hand")
    user_model.lapse_entry(home, a, consolidated_into=into, by="overseer")
    user_model.lapse_entry(home, b, consolidated_into=into, by="overseer")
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


def test_what_was_brought_together_stays_on_the_page_however_long_ago(home):  # noqa: F811
    ids = seed(home)
    a, b = add(home, ids[0], title="You sew"), add(home, ids[1], title="You stitch")
    joined(home, a, b)
    user_model.revise(home, lambda c: user_model._find(c, a)[1].update(lapsed_at="2000-01-01"), by="distiller", message="seed")
    for n in range(31):
        page.answer(home, add(home, ids[2], title=f"You bind {n}"), verdict="not-me")
    shown_ = page.data(home)
    assert shown_["dropped"][-1]["id"] == a and len(shown_["dropped"]) == 31 and shown_["dropped_total"] == 32


def test_a_later_case_is_told_where_a_line_went(home, monkeypatch, line):  # noqa: F811
    twin = add(home, *seed(home, 1, start=20), title="You tape", **ACTS)
    (i,) = missed(home, went_by=[line])
    joined(home, line, twin)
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


# ----------------------------------------------------------- what a line gives way to


def gives_way(home, entry):  # noqa: F811
    """As the page has it, by id, and as the agents read it."""
    text = next(p for p in view.for_agents(home).split("\n\n") if f"{entry}@r" in p)
    return [y["id"] for y in lines(home)[entry]["yields_to"]], next((r.split(": ")[1] for r in text.splitlines() if "gives way to" in r), None)


@pytest.mark.parametrize("how", ["reworded", "joined", "by the overseer", "by the person"])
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
        model(monkeypatch, rethink(changes=[{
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


def test_a_new_line_may_give_way_to_one_that_was_replaced_in_the_same_answer(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    a = add(home, *ids[:2], title="You sew")
    model(monkeypatch, rethink(changes=[{**BOTH, "key": "k", "title": "You stitch", "moments": ids, "replaces": [a]}, {**BOTH, "moments": ids, "yields_to": [a]}]))
    distil.distil(home)
    now = {e["title"]: e for e in held(home).values()}
    assert now[BOTH["title"]]["yields_to"] == [now["You stitch"]["id"]]
