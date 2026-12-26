"""What a new line that takes the place of others may not lose (S-280).

Each test starts from a sequence the reviewer of the change found. What would
hurt: a moment that changes sides without anybody having judged it, evidence or
an exception that goes with nobody told, and a history that is not what happened."""

from __future__ import annotations

import json

import pytest

from self_learn import user_model
from self_learn.portrait import distil, fit, foresight, misses, moments, page, places, view
from test_portrait import ACTS, home, model, seed  # noqa: F401  (home is a fixture)
from test_portrait_fit import add, held
from test_portrait_links import edit, principle
from test_portrait_misses import WHY as LEARNED, left, line, lines, missed, rethink, ruled, ruling  # noqa: F401  (line is a fixture)
from test_portrait_misses_guards import evidence, meanwhile

WHY = "Both say that you want a book to last."
NEW = {"do": "belief", "key": "new", "title": "You want books to last", "because": "You said so.", "about": "quality", **ACTS}
COUNTS = pytest.mark.parametrize("several", [False, True], ids=["one", "several"])


def state(home):  # noqa: F811
    return user_model.show(home)["containers"], moments.load(home).moments


def faults(home, *changes, **kw):  # noqa: F811
    return " ".join(distil.check(rethink(changes=changes, **kw), *state(home), view.portrait(home)))


def write(home, *changes, known=None, **kw):  # noqa: F811
    """What a rethink does with *changes*, with no call left to look at the evidence again."""
    return distil._apply(home, rethink(changes=changes, **kw), known or state(home)[1], "2026")


def instead(*old, **extra):
    return {**NEW, "replaces": list(old), **({"why": WHY} if len(old) > 1 else {}), **extra}


def became(home, old):  # noqa: F811
    return held(home, user_model.went_into(held(home, old)))


def sides(entry):
    return entry["moments"], entry.get("against") or []


def changed(i, *changes):
    return ruling(ruled(i, "changed", LEARNED, changes=list(changes)))


# ------------------------------------------------- 1: what was found, and kept for want of another


@COUNTS
@pytest.mark.parametrize("found", ["against", "neither"])
@pytest.mark.parametrize("names_it", [False, True])
def test_a_verdict_that_waited_for_other_support_holds_in_the_same_words(home, several, found, names_it):  # noqa: F811
    m, n, x, _ = seed(home)
    old, other = add(home, m, title="You sew", unfit_kept=f"{m} {found}"), add(home, x, title="You stitch")
    change = instead(*([old, other] if several else [old]), title="you sew", moments=[n, m] if names_it else [n])
    assert not faults(home, change)
    write(home, change)
    new, rest = became(home, old), [x] if several else []
    assert sides(new) == ([n, *rest], [m] if found == "against" else []) and m in new["judged"]
    assert user_model.taken_off(new) == ([m] if found == "neither" else []) and not new.get("unfit_kept")


def test_a_verdict_about_other_words_does_not_hold(home):  # noqa: F811
    m, n, *_ = seed(home)
    old = add(home, m, title="You sew", unfit_kept=f"{m} against")
    write(home, instead(old, moments=[n]))
    assert sides(became(home, old)) == ([n, m], []) and not became(home, old).get("judged")


def test_a_verdict_goes_on_waiting_while_nothing_else_speaks_for_the_line(home, monkeypatch):  # noqa: F811
    m, n, *_ = seed(home)
    old = add(home, m, title="You sew", unfit_kept=f"{m} against", **ACTS)
    write(home, instead(old, title="You sew", moments=[m]))
    new = became(home, old)
    assert sides(new) == ([m], []) and new["unfit_kept"] == f"{m} against"
    write(home, evidence(new["id"], n, side="moments"))
    model(monkeypatch)
    fit.refresh(home, only={new["id"]})
    assert sides(held(home, new["id"])) == ([n], [m])


# ------------------------------------------------- 2: a moment on both sides


@pytest.mark.parametrize("has, side", [("against", "moments"), ("moments", "against")])
def test_evidence_never_puts_a_moment_on_the_other_side_too(home, monkeypatch, line, has, side):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    entry = add(home, *seed(home, 1, start=20), *([i] if has == "moments" else []), against=[i] if has == "against" else [], title="You tape", **ACTS)
    before = sides(held(home, entry))
    write(home, evidence(entry, i, side=side))
    assert sides(held(home, entry)) == before
    prompts = model(monkeypatch, changed(i, evidence(entry, i, side=side)), ruling(ruled(i)))
    misses.look(home)
    assert "stands on both sides" in prompts[1] and sides(held(home, entry)) == before
    assert len([b for b in lines(home) if b == entry]) == 1 and lines(home)[entry]["evidence"]["held"] == len(before[0])


@pytest.mark.parametrize("change", ["evidence", "a new line", "a rewording"])
def test_a_moment_named_on_both_sides_counts_against(home, change):  # noqa: F811
    m, n, *_ = seed(home)
    old = add(home, n, title="You sew")
    named = {"moments": [n, m], "against": [m]}
    write(home, {"do": "evidence", "id": old, **named} if change == "evidence" else {**NEW, **named, "replaces": [old] if change == "a rewording" else []})
    entry = held(home, old) if change == "evidence" else next(e for e in held(home).values() if e["title"] == NEW["title"])
    assert sides(entry) == ([n], [m])


def test_a_rewording_that_names_against_what_was_for_the_old_line(home):  # noqa: F811
    m, n, *_ = seed(home)
    old = add(home, m, n, title="You sew")
    write(home, instead(old, moments=[n], against=[m]))
    assert sides(became(home, old)) == ([n], [m])


# ------------------------------------------------- 3: changes that cannot all be made


def test_evidence_for_a_line_that_the_answer_ends_goes_back(home, monkeypatch):  # noqa: F811
    m, n, x, y = seed(home)
    a, b, c = add(home, m, title="You sew"), add(home, n, title="You stitch"), add(home, x, title="You bind")
    for end in ([instead(a, b, moments=[y])], [instead(a, moments=[y])], [{"do": "drop", "id": a, "why": "You never do."}]):
        for changes in ([evidence(a, y), *end], [*end, evidence(a, y)]):
            assert f"{a}: this answer both ends it and gives it evidence" in faults(home, *changes)
        assert not faults(home, evidence(c, y), *end)
    # As it would go wrong: the first answer loses the evidence with nobody told.
    prompts = model(monkeypatch, rethink(changes=[evidence(a, y), instead(a, b, moments=[m])]), rethink(changes=[instead(a, b, moments=[m], against=[y])]))
    distil.distil(home)
    assert len(prompts) == 2 and sides(became(home, a)) == ([m, n], [y])


def test_a_line_ends_once_in_an_answer(home):  # noqa: F811
    m, n, x, y = seed(home)
    a, b = add(home, m, against=[x], title="You sew"), add(home, n, title="You stitch")
    one, both = instead(a, key="one", title="You sew by hand", moments=[m]), instead(a, b, moments=[y])
    drop = {"do": "drop", "id": a, "why": "You never do."}
    for changes in ([one, both], [both, one], [drop, both], [one, drop], [drop, drop]):
        assert f"{a}: more than one change ends it" in faults(home, *changes)
    assert not faults(home, one, {**drop, "id": b}) and not faults(home, {**one, "replaces": [a, a]})


# ------------------------------------------------- 4: settled while the answer was written


@pytest.mark.parametrize("meantime", ["confirmed", "in a draft", "dropped"])
def test_several_lines_go_together_or_stay(home, monkeypatch, meantime):  # noqa: F811
    from test_portrait_misses_guards import draft

    m, n, x, _ = seed(home)
    a, b = add(home, m, against=[x], title="You sew", **ACTS), add(home, n, title="You stitch", **ACTS)
    answered = distil.answer

    def answer(*args, **kw):
        page.answer(home, a, verdict="right" if meantime == "confirmed" else "not-me") if meantime != "in a draft" else draft(home, a, days=0)
        return answered(*args, **kw)

    monkeypatch.setattr(distil, "answer", answer)
    monkeypatch.setattr(distil, "check", lambda *_a, **_k: [])  # it is settled between the check and the write
    asked = {"text": "Do you bind toys?", "beliefs": ["new"], "moments": []}
    also = {**NEW, "key": "k", "title": "You wax the thread", "moments": [m], "yields_to": ["new"]}
    model(monkeypatch, rethink(changes=[instead(a, b, moments=[x, n]), also], unsure=[asked]))
    done = distil.distil(home)
    assert held(home, b)["status"] == "CURRENT" and sides(held(home, b)) == ([n], [])
    assert NEW["title"] not in [e["title"] for e in held(home).values()]
    (said,) = done["left_out"]
    assert a in said and NEW["title"] in said and "stay" in said
    # The rest of the answer is used, and what named the new line means the ones that stand.
    stand = [i for i in (a, b) if held(home, i)["status"] == "CURRENT"]
    (made,) = [e for e in held(home).values() if e["title"] == also["title"]]
    assert made["yields_to"] == stand and [u["id"] for u in page.data(home)["unsure"][0]["beliefs"]] == stand
    assert not lines(home)[a]["joined"]


def test_a_title_they_turned_down_meanwhile_leaves_the_line_and_the_question_about_it(home):  # noqa: F811
    m, n, *_ = seed(home)
    a, gone = add(home, m, title="You sew"), add(home, n, title=NEW["title"])
    page.answer(home, gone, verdict="not-me")
    done = write(home, instead(a, moments=[m]), unsure=[{"text": "Do you bind toys?", "beliefs": ["new"], "moments": []}])
    assert held(home, a)["status"] == "CURRENT" and "turned down" in done["left_out"][0]
    assert [u["id"] for u in page.data(home)["unsure"][0]["beliefs"]] == [a]


# ------------------------------------------------- 5: the order they chose


@pytest.fixture
def chosen(home):  # noqa: F811
    ids = seed(home, 6)
    p, q, r = (principle(home, f"You {w} first", moments=ids[:3]) for w in ("plan", "ask", "test"))
    keep(home, order=[p, q, r], order_kept=[p, q, r])
    return p, q, r, ids


def keep(home, **doc):  # noqa: F811
    user_model.revise(home, lambda _c: None, by="human", message="order",
                      also=lambda _n: {view.portrait_path(home): json.dumps({"portrait": ["You fix things once."], **doc})})


@pytest.mark.parametrize("ends", ["the first", "the first two", "the last two"])
def test_a_place_they_chose_passes_to_what_takes_the_line_over(home, chosen, ends):  # noqa: F811
    p, q, r, ids = chosen
    old = {"the first": [p], "the first two": [p, q], "the last two": [q, r]}[ends]
    change = instead(*old, do="principle", moments=ids)
    right = {"the first": ["new", q, r], "the first two": ["new", r], "the last two": [p, "new"]}[ends]
    assert "they chose this order" in faults(home, change, order=right[::-1])
    assert not faults(home, change, order=right)
    write(home, change, order=right)
    new = became(home, old[0])["id"]
    want = [new if i == "new" else i for i in right]
    stored = [p, q, r]
    stored.insert(stored.index(old[0]), new)
    assert places.ids(view.portrait(home)["order"]) == places.ids(view.portrait(home)["order"], fixed=True) == stored
    assert [e["id"] for e in page.data(home)["principles"]] == want
    assert "THE ORDER THEY CHOSE for these principles, which stays: " + ", ".join(want) + "\n" in distil._prompt(home, *state(home), None) + "\n"
    assert "they chose this order" in faults(home, order=want[::-1])  # and so the next night


def test_a_replacement_that_is_not_made_leaves_the_chosen_order(home, chosen):  # noqa: F811
    p, q, r, ids = chosen
    change = instead(p, r, do="principle", moments=ids)
    assert not faults(home, change, order=["new", q])
    page.answer(home, r, verdict="right")  # between the check and the write
    write(home, change, order=["new", q])
    assert places.ids(view.portrait(home)["order"]) == places.ids(view.portrait(home)["order"], fixed=True) == [p, q, r]


def test_a_chosen_order_that_lost_a_line_before_finds_it_again(home, chosen):  # noqa: F811
    """As a rethink left it before: the new line stands, and the order they chose still names the old one."""
    p, q, r, ids = chosen
    write(home, instead(p, do="principle", moments=ids), order=["new", q, r])
    new = became(home, p)["id"]
    keep(home, order=[new, q, r], order_kept=[p, q, r])
    assert f"{new}, {q}, {r}" in distil._prompt(home, *state(home), None).split("THE ORDER THEY CHOSE")[1].split("\n")[0]
    assert "they chose this order" in faults(home, order=[q, new, r])
    write(home, order=[new, q, r])
    assert places.ids(view.portrait(home)["order"], fixed=True) == [new, p, q, r]


def test_a_dropped_principle_keeps_its_place_for_when_it_is_put_back(home, chosen):  # noqa: F811
    p, q, r, _ids = chosen
    write(home, {"do": "drop", "id": p, "why": "You never do."}, order=[q, r])
    assert places.ids(view.portrait(home)["order"], fixed=True) == [p, q, r]


# ------------------------------------------------- 6: what the old line gave way to


@COUNTS
@pytest.mark.parametrize("left_out", ["left out", "null"])
def test_a_new_line_gives_way_to_what_the_old_ones_did(home, several, left_out):  # noqa: F811
    m, n, x, _ = seed(home)
    way, dropped = add(home, x, title="You ask first"), add(home, x, title="You plan first")
    b = add(home, n, title="You stitch", yields_to=[way])
    a = add(home, m, title="You sew", yields_to=[b, way, dropped] if several else [way, dropped], **ACTS)
    points = add(home, x, title="You bind", yields_to=[a])
    page.answer(home, dropped, verdict="not-me")
    change = instead(*([a, b] if several else [a]), moments=[m], **({} if left_out == "left out" else {"yields_to": None}))
    write(home, change)
    new = became(home, a)["id"]
    assert held(home, new)["yields_to"] == [way, dropped]  # never itself; a dropped one for when it is put back
    assert [y["id"] for y in lines(home)[new]["yields_to"]] == [way] and held(home, points)["yields_to"] == [new]
    assert f"gives way to: {way}\n" in view.for_agents(home)


def test_a_new_line_that_is_said_to_give_way_to_nothing_does_not(home):  # noqa: F811
    m, n, *_ = seed(home)
    way = add(home, n, title="You ask first")
    a = add(home, m, title="You sew", yields_to=[way])
    write(home, instead(a, moments=[m], yields_to=[]))
    assert not became(home, a).get("yields_to")


def test_a_way_follows_what_the_same_answer_replaces(home):  # noqa: F811
    m, n, x, _ = seed(home)
    way = add(home, n, title="You ask first")
    a = add(home, m, title="You sew", yields_to=[way])
    write(home, instead(way, key="k", title="You ask before all", moments=[n]), instead(a, moments=[m]))
    assert became(home, a)["yields_to"] == [became(home, way)["id"]]


# ------------------------------------------------- 7: evidence the session may not see


@COUNTS
@pytest.mark.parametrize("side", ["moments", "against"])
def test_a_line_with_evidence_still_to_be_guessed_stays(home, monkeypatch, line, several, side):  # noqa: F811
    m, n = seed(home, 2, start=20)
    a, b = add(home, m, title="You tape", **ACTS), add(home, n, title="You staple", **ACTS)
    (ahead,) = seed(home, 1, start=60, call="Glue or sew?")
    edit(home, a, **{side: [*(held(home, a).get(side) or []), ahead]})
    monkeypatch.setattr(foresight, "unlearned", lambda _home: [{"id": ahead}])
    (i,) = missed(home, went_by=[line])
    before = held(home)
    change = instead(*([a, b] if several else [a]), moments=[i])
    prompts = model(monkeypatch, changed(i, change), ruling(ruled(i)))
    misses.look(home)
    assert f"{a} holds evidence that this session was not shown" in prompts[1] and left(home) == [] and held(home) == before
    assert not any(ahead in p for p in prompts)


@pytest.mark.parametrize("hidden", [True, False])
@pytest.mark.parametrize("answer", ["too little for a principle", "no support named", "nothing wrong"])
def test_a_retry_never_names_a_moment_still_to_be_guessed(home, monkeypatch, line, hidden, answer):  # noqa: F811
    """The first two answers go back from the check, the third from the write."""
    (ahead,) = seed(home, 1, start=60, call="Glue or sew?")
    a, b = (add(home, ahead, title=t, unfit_kept=f"{ahead} {f}", **ACTS) for t, f in (("You sew", "neither"), ("You sew.", "against")))
    if hidden:
        monkeypatch.setattr(foresight, "unlearned", lambda _home: [{"id": ahead}])
    (i,), (n,) = missed(home, went_by=[line]), seed(home, 1, start=20)
    before = held(home)
    change = instead(a, b, title="You sew", **{"too little for a principle": {"do": "principle", "moments": [i, n]},
                                               "no support named": {"moments": []}, "nothing wrong": {"moments": [i]}}[answer])
    prompts = model(monkeypatch, changed(i, change), ruling(ruled(i)))
    misses.look(home)
    said = {"too little for a principle": "a principle needs three moments", "no support named": "rests on no moment",
            "nothing wrong": f"{a}, {b} holds evidence that this session was not shown" if hidden else "stay as they are"}[answer]
    assert len(prompts) == 2 and said in prompts[1] and held(home) == before
    assert (f"different things were found about {ahead}" in prompts[1]) is not hidden
    assert not hidden or not any(ahead in p or "different things were found" in p for p in prompts)


@COUNTS
def test_a_moment_that_cannot_be_read_costs_neither_the_line_nor_the_night(home, several):  # noqa: F811
    m, n, x, _ = seed(home)
    a, b, c = add(home, m, "mo-ffffffff", title="You sew"), add(home, n, title="You stitch"), add(home, n, title="You bind")
    before = held(home, a), held(home, b)
    done = write(home, instead(*([a, b] if several else [a]), moments=[x]), evidence(c, x, side="moments"))
    assert (held(home, a), held(home, b)) == before and done["beliefs"] == 0
    assert x in held(home, c)["moments"] and done["evidence"] == 1 and a in done["left_out"][0]


def test_a_look_at_the_past_leaves_what_it_cannot_see_alone(home, monkeypatch):  # noqa: F811
    early, late, late2 = seed(home, 3)
    a, b = add(home, early, late, against=[late2], title="You sew"), add(home, early, title="You stitch")
    model(monkeypatch, rethink(changes=[instead(a, b, moments=[early])]))
    done = distil.distil(home, upto=state(home)[1][early]["at"])
    assert held(home, a)["status"] == held(home, b)["status"] == "CURRENT" and len(done["left_out"]) == 1


# ------------------------------------------------- 8 to 10: the reason, the links and what goes back


@pytest.mark.parametrize("why", ["", "\u200b", "...", " - "])
def test_a_reason_nobody_can_read_is_none(home, why):  # noqa: F811
    m, n, *_ = seed(home)
    a, b = add(home, m, title="You sew"), add(home, n, title="You stitch")
    assert "say why" in faults(home, instead(a, b, moments=[m], why=why))


def test_a_reason_is_kept_whole_or_goes_back(home, monkeypatch):  # noqa: F811
    m, n, *_ = seed(home)
    a, b = add(home, m, title="You sew"), add(home, n, title="You stitch")
    whole = "You said it. " * 38 + "Books."
    assert len(whole) == 500
    prompts = model(monkeypatch, rethink(changes=[instead(a, b, moments=[m], why=whole + "!")]), rethink(changes=[instead(a, b, moments=[m], why=whole)]))
    distil.distil(home)
    assert "longer than 500 characters" in prompts[1] and {lines(home)[i]["dropped_because"] for i in (a, b)} == {whole}
    c = add(home, m, title="You bind")
    assert not faults(home, {"do": "drop", "id": c, "why": whole + "!"})  # a drop is as it was


@pytest.mark.parametrize("dropped", [False, True])
def test_a_case_may_name_a_way_that_its_answer_replaces(home, monkeypatch, line, dropped):  # noqa: F811
    m, n = seed(home, 2, start=20)
    a, b = add(home, m, title="You tape", **ACTS), add(home, n, title="You staple", **ACTS)
    (i,) = missed(home, went_by=[line])
    end = {"do": "drop", "id": a, "why": "You never do."} if dropped else instead(a, b, moments=[i])
    prompts = model(monkeypatch, changed(i, end, {**NEW, "key": "k", "title": "You bind", "moments": [i], "yields_to": [a]}), ruling(ruled(i)))
    misses.look(home)
    if dropped:
        assert "gives way to is not there any more" in prompts[1] and held(home, a)["status"] == "CURRENT"
    else:
        (d,) = [e for e in held(home).values() if e["title"] == "You bind"]
        assert len(prompts) == 1 and left(home) == [] and d["yields_to"] == [became(home, a)["id"]]


@pytest.mark.parametrize("where", ["for", "against"])
def test_a_case_is_told_which_of_the_two_was_wrong(home, monkeypatch, line, where):  # noqa: F811
    off, m = seed(home, 2, start=20)
    user_model.lapse_entry(home, add(home, m, title=NEW["title"], judged=[off, m]), changed_condition="You never do.", by="overseer")
    a, (i,) = add(home, m, title="You tape", **ACTS), missed(home, went_by=[line])
    named = {"moments": [i, off]} if where == "for" else {"moments": [i], "against": [off]}
    prompts = model(monkeypatch, changed(i, instead(a, **named)), ruling(ruled(i)))
    misses.look(home)
    assert "some of its moments were found to say nothing about this line\n" in prompts[1] and "speak against" not in prompts[1].split("COULD NOT BE USED")[1].split("you had answered")[0]
    assert held(home, a)["status"] == "CURRENT"


# ------------------------------------------------- 15 to 17: what the tests had missed


def test_a_moment_that_several_lines_share_is_counted_once(home):  # noqa: F811
    m, n, x, _ = seed(home)
    a, b = add(home, m, n, against=[x], title="You sew"), add(home, m, against=[x], title="You stitch")
    write(home, instead(a, b, moments=[m], against=[x]))
    new = became(home, a)
    assert sides(new) == ([m, n], [x])
    shown = lines(home)[new["id"]]["evidence"]
    assert (shown["held"], shown["opposite"]) == (2, 1)


def test_the_moment_a_line_refers_to_is_one_that_speaks_for_it(home):  # noqa: F811
    off, m, n, _ = seed(home)
    user_model.lapse_entry(home, add(home, m, title=NEW["title"], judged=[off, m]), changed_condition="You never do.", by="overseer")
    a, b = add(home, off, m, title="You sew"), add(home, n, title="You stitch")
    write(home, instead(a, b, moments=[off]))  # unchecked: what the answer names was taken off meanwhile
    new = became(home, a)
    assert sides(new) == ([m, n], []) and new["ref"] == f"moment:{m}"


def test_an_unknown_moment_is_never_written(home):  # noqa: F811
    m, n, *_ = seed(home)
    a, b = add(home, m, title="You sew"), add(home, n, title="You stitch")
    write(home, instead(a, b, moments=[m, "mo-ffffffff"], against=["mo-eeeeeeee"]))
    assert sides(became(home, a)) == ([m, n], [])


def test_a_late_confirmation_leaves_every_line_of_a_case_standing(home, monkeypatch, line):  # noqa: F811
    b, (i,) = add(home, *seed(home), title="You tape", **ACTS), missed(home, went_by=[line])
    prompts = model(monkeypatch, changed(i, instead(line, b, moments=[i])), ruling(ruled(i)))
    meanwhile(monkeypatch, lambda: page.answer(home, b, verdict="right"))
    misses.look(home)
    assert f"{b} changed while you were thinking" in prompts[1]
    assert held(home, line)["status"] == held(home, b)["status"] == "CURRENT" and held(home, b)["confirmed_at"]


# ------------------------------------------------- the recheck: what the fixes themselves got wrong


@COUNTS
@pytest.mark.parametrize("named", [True, False])
def test_what_was_found_to_say_nothing_is_not_made_opposition(home, several, named):  # noqa: F811
    m, n, x, _ = seed(home)
    a, b = add(home, m, title="You sew", unfit_kept=f"{m} neither"), add(home, x, against=[m], title="You stitch")
    write(home, instead(*([a, b] if several else [a]), title="You sew", moments=[n], against=[m] if named else []))
    new = became(home, a)
    assert sides(new) == ([n, *([x] if several else [])], [])
    assert (user_model.taken_off(new), new["judged"]) == ([m], [m])


@pytest.mark.parametrize("found", ["neither", "against"])
def test_a_verdict_that_waits_never_speaks_for_a_line_against_the_answer(home, found):  # noqa: F811
    m, *_ = seed(home)
    a = add(home, m, title="You sew", unfit_kept=f"{m} {found}")
    before = held(home)
    done = write(home, instead(a, title="You sew", moments=[], against=[m]))
    assert held(home) == before and len(done["left_out"]) == 1


#: What two lines in the same words say about the first moment.
FOUND = {"kept as neither": {"unfit_kept": "M neither"}, "kept as against": {"unfit_kept": "M against"},
         "for": {"judged": ["M"]}, "taken off": {"moments": ["N"], "judged": ["M"]}, "against": {"moments": ["N"], "against": ["M"], "judged": ["M"]}}


@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize("one, other", [("kept as neither", "kept as against"), ("kept as against", "for"), ("kept as neither", "for"),
                                        ("kept as against", "taken off"), ("kept as neither", "against"), ("for", "against")])
def test_findings_that_differ_are_not_chosen_between(home, one, other, order):  # noqa: F811
    m, n, x, y = seed(home)
    ids = []
    for title, what in (("You sew", FOUND[one]), ("You sew.", FOUND[other])):
        ids.append(add(home, m, title=title))
        edit(home, ids[-1], **json.loads(json.dumps(what).replace("M", m).replace("N", n)))
    also, before = add(home, y, title="You bind"), held(home)
    change = instead(*ids[::order], title="You sew", moments=[x])
    assert not faults(home, change)
    done = write(home, change, evidence(also, x, side="moments"))
    assert [held(home, i) for i in ids] == [before[i] for i in ids] and x in held(home, also)["moments"]
    (said,) = done["left_out"]
    assert m in said and all(i in said for i in ids) and "stay" in said


@pytest.mark.parametrize("one, other", [("kept as against", "against"), ("kept as neither", "taken off")])
def test_findings_that_agree_hold(home, one, other):  # noqa: F811
    m, n, x, _ = seed(home)
    a, b = add(home, m, title="You sew"), add(home, m, title="You sew.")
    for i, what in ((a, FOUND[one]), (b, FOUND[other])):
        edit(home, i, **json.loads(json.dumps(what).replace("M", m).replace("N", n)))
    write(home, instead(a, b, title="You sew", moments=[x]))
    new = became(home, a)
    assert sides(new) == ([x, n], [m] if other == "against" else []) and m in new["judged"]


def test_a_moment_that_findings_differ_about_supports_nothing(home):  # noqa: F811
    m, *_ = seed(home)
    a, b = (add(home, m, title=t, unfit_kept=f"{m} {f}") for t, f in (("You sew", "neither"), ("You sew.", "against")))
    for change in (instead(a, b, title="You sew", moments=[m]), instead(b, a, title="You sew", moments=[m])):
        said = faults(home, change)
        assert "rests on no moment" in said and f"different things were found about {m}" in said


@pytest.mark.parametrize("other_support", [True, False])
def test_findings_that_differ_skip_a_sound_change_and_send_back_one_with_no_other_support(home, monkeypatch, other_support):  # noqa: F811
    m, n, y, _ = seed(home)
    a, b = (add(home, m, title=t, unfit_kept=f"{m} {f}", **ACTS) for t, f in (("You sew", "neither"), ("You sew.", "against")))
    c = add(home, n, title="You bind", **ACTS)
    before, more = held(home), evidence(c, y, side="moments")
    prompts = model(monkeypatch, rethink(changes=[instead(a, b, title="You sew", moments=[n] if other_support else [m]), more]), rethink(changes=[more]))
    done = distil.distil(home, calls=0)
    assert [held(home, i) for i in (a, b)] == [before[i] for i in (a, b)] and y in held(home, c)["moments"]
    if other_support:  # the answer is used, without that change
        assert len(prompts) == 1 and m in done["left_out"][0]
    else:  # none of it is, until it is put right
        assert len(prompts) == 2 and "rests on no moment" in prompts[1] and not done.get("left_out")


def test_a_case_is_told_that_the_findings_differ(home, monkeypatch, line):  # noqa: F811
    (m,), (i,) = seed(home, 1, start=20), missed(home, went_by=[line])
    a, b = (add(home, m, title=t, unfit_kept=f"{m} {f}", **ACTS) for t, f in (("You sew", "neither"), ("You sew.", "against")))
    before = held(home)
    prompts = model(monkeypatch, changed(i, instead(a, b, title="You sew", moments=[i])), ruling(ruled(i)))
    misses.look(home)
    assert f"different things were found about {m}" in prompts[1] and left(home) == [] and held(home) == before


@pytest.mark.parametrize("why", ["unreadable", "confirmed"])
@pytest.mark.parametrize("pinned", [True, False])
def test_a_principle_that_stays_costs_nothing_else_and_keeps_its_place(home, chosen, why, pinned):  # noqa: F811
    p, q, r, ids = chosen
    if not pinned:
        keep(home, order=[p, q, r])
    if why == "unreadable":
        edit(home, q, moments=[*ids[:3], "mo-ffffffff"])
    s, t = (instead(old, key=key, title=title, do="principle", moments=ids) for old, key, title in ((p, "s", "You sketch"), (q, "t", "You inquire")))
    changes = [s, t, evidence(r, ids[4], side="moments")]
    assert not faults(home, *changes, order=["s", "t", r])
    if why == "confirmed":
        page.answer(home, q, verdict="right")
    done = write(home, *changes, order=["s", "t", r])
    new = became(home, p)["id"]
    assert places.ids(view.portrait(home)["order"]) == [new, p, q, r] and held(home, q)["status"] == "CURRENT"
    assert places.ids(view.portrait(home)["order"], fixed=True) == ([new, p, q, r] if pinned else [])
    assert ids[4] in held(home, r)["moments"] and len(done["left_out"]) == 1 and q in done["left_out"][0]


def test_a_principle_that_stays_does_not_pass_the_one_chosen_before_it(home, chosen):  # noqa: F811
    """One they never placed stood before Q, and the answer puts it first: following it would put Q ahead of P."""
    p, q, r, ids = chosen
    loose = principle(home, "You rest first", moments=ids[:3])
    keep(home, order=[p, loose, q, r], order_kept=[p, q, r])
    edit(home, q, moments=[*ids[:3], "mo-ffffffff"])
    t = instead(q, key="t", title="You inquire", do="principle", moments=ids)
    assert not faults(home, t, order=[loose, p, "t", r])
    write(home, t, order=[loose, p, "t", r])
    assert places.ids(view.portrait(home)["order"]) == [loose, p, q, r]


def test_a_principle_that_stays_keeps_the_chosen_order_among_others(home, chosen):  # noqa: F811
    """One they never placed stood first, and the answer puts it last: following it would put P behind Q."""
    p, q, r, ids = chosen
    loose = principle(home, "You rest first", moments=ids[:3])
    keep(home, order=[loose, p, q, r], order_kept=[p, q, r])
    edit(home, p, moments=[*ids[:3], "mo-ffffffff"])
    s, t = (instead(old, key=key, title=title, do="principle", moments=ids) for old, key, title in ((p, "s", "You sketch"), (q, "t", "You inquire")))
    assert not faults(home, s, t, order=["s", "t", r, loose])
    write(home, s, t, order=["s", "t", r, loose])
    new, order = became(home, q)["id"], places.ids(view.portrait(home)["order"])
    assert [i for i in order if i != loose] == [p, new, q, r] and set(order) == {p, new, q, r, loose}


@COUNTS
@pytest.mark.parametrize("found", [None, "against", "neither"])
def test_an_id_nobody_knows_gets_the_ordinary_correction(home, monkeypatch, line, several, found):  # noqa: F811
    x, n = seed(home, 2, start=20)
    a = add(home, *([] if found else [x]), "mo-ffffffff", title="You sew", **({"unfit_kept": f"mo-ffffffff {found}"} if found else {}), **ACTS)
    b = add(home, n, title="You stitch", **ACTS)
    change = instead(*([a, b] if several else [a]), title="You sew", moments=["mo-ffffffff"] if found else [x, "mo-ffffffff"])
    assert "no such moment mo-ffffffff" in faults(home, change)
    (i,), before = missed(home, went_by=[line]), held(home)
    prompts = model(monkeypatch, changed(i, change), ruling(ruled(i)))
    misses.look(home)
    assert "no such moment mo-ffffffff" in prompts[1] and left(home) == [] and held(home) == before


@pytest.mark.parametrize("order", [1, -1])
def test_a_moment_that_two_changes_of_an_answer_put_on_both_sides_counts_against(home, monkeypatch, line, order):  # noqa: F811
    m, n = seed(home, 2, start=20)
    a = add(home, n, title="You sew", **ACTS)
    both = [evidence(a, m, side="moments"), evidence(a, m, side="against")][::order]
    write(home, *both)
    assert sides(held(home, a)) == ([n], [m])
    write(home, evidence(a, n, side="against"))  # what was there before keeps its side
    assert sides(held(home, a)) == ([n], [m])
    b, (i,) = add(home, n, title="You stitch", **ACTS), missed(home, went_by=[line])
    prompts = model(monkeypatch, changed(i, *[{**c, "id": b} for c in both]), ruling(ruled(i)))
    misses.look(home)
    assert "stands on both sides" in prompts[1] and sides(held(home, b)) == ([n], [])


@pytest.mark.parametrize("order", [1, -1])
def test_of_two_findings_that_wait_the_newest_goes_on_waiting(home, order):  # noqa: F811
    m, n, *_ = seed(home)
    a, b = add(home, m, title="You sew", unfit_kept=f"{m} against"), add(home, n, title="You sew.", unfit_kept=f"{n} neither")
    known = moments.load(home).moments
    write(home, instead(*[a, b][::order], title="You sew", moments=[m, n]))
    new = became(home, a)
    assert known[m]["at"] < known[n]["at"]
    assert sides(new) == ([n], [m]) and new["unfit_kept"] == f"{n} neither" and new["judged"] == [m]
