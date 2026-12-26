"""An earlier wording may be hidden far from the perspective that replaced it."""

import json

import pytest

from self_learn.portrait import discuss, distil, links, page, view
from test_portrait import home, model  # noqa: F401
from test_portrait_discuss import line
from test_portrait_fit import add, held
from test_portrait_links import principle
from test_portrait_misses import rethink
from test_portrait_order import shown
from test_portrait_put_back import apply, fixed
from test_portrait_replace import became, chosen, instead, keep, state, write  # noqa: F401


def joined_and_moved(home, chosen, monkeypatch):
    p, q, r, ids = chosen
    s = principle(home, "You check the binding")
    keep(home, order=[p, q, r, s], order_kept=[p, q, r, s])
    model(monkeypatch, rethink(changes=[instead(p, r, do="principle", moments=ids)], order=["new", q, s]))
    distil.distil(home)
    m = became(home, p)["id"]
    assert shown(home) == [m, q, s]
    apply(home, monkeypatch, order=[q, s, m])
    assert shown(home) == [q, s, m]
    return p, q, r, s, m, ids


@pytest.mark.parametrize("earlier_file", [False, True])
def test_rethink_uses_the_moved_join_not_an_earlier_source(home, chosen, monkeypatch, earlier_file):
    p, q, r, s, m, ids = joined_and_moved(home, chosen, monkeypatch)
    if earlier_file:  # as saved before hidden sources moved with the join
        stale = [q, r, s, m, p]
        keep(home, order=stale, order_kept=stale)
    change = instead(m, do="principle", moments=ids, title="You repair books to last")
    prompts = model(monkeypatch, rethink(changes=[change], order=[q, s, "new"]))
    distil.distil(home)
    new = became(home, m)["id"]
    assert len(prompts) == 1
    assert shown(home) == [q, s, new]
    assert [i for i in fixed(home) if i in {q, s, new}] == [q, s, new]


def test_a_snapshot_with_no_row_for_the_middle_wording_passes_the_place_on(home, chosen):
    p, q, r, _ = chosen
    middle = page.answer(home, p, words="You plan on paper")["entry"]
    last = page.answer(home, middle, words="You draw a map")["entry"]
    keep(home, order=[p, q, r], order_kept=[p, q, r])
    assert shown(home) == [last, q, r]
    assert fixed(home) == [last, p, q, r]


@pytest.mark.parametrize("same_draft", [False, True])
def test_the_saved_choice_keeps_both_sources_with_the_join(home, chosen, monkeypatch, same_draft):
    if same_draft:
        p, q, r, ids = chosen
        s = principle(home, "You check the binding")
        apply(home, monkeypatch, entries=[line("join", [p, r], "You repair books to last", ids)],
              order=[q, s, "join"])
        m = became(home, p)["id"]
    else:
        p, q, r, s, m, _ = joined_and_moved(home, chosen, monkeypatch)
    doc = json.loads(view.portrait_path(home).read_text())
    assert doc["order"] == doc["order_kept"] == [q, s, m, p, r]
    # Master resolves each hidden source before taking the first occurrence.
    assert list(dict.fromkeys(m if i in (p, r) else i for i in doc["order_kept"])) == [q, s, m]


@pytest.mark.parametrize("route", ["undo", "drop", "night"])
def test_order_chosen_during_a_reword_survives_its_return(home, chosen, monkeypatch, route):
    p, q, r, ids = chosen
    keep(home, order=[p, q, r])
    if route == "night":
        write(home, instead(p, do="principle", moments=ids), order=["new", q, r])
        new = became(home, p)["id"]
    else:
        new = page.answer(home, p, words="You plan on paper")["entry"]
    disc = apply(home, monkeypatch, order=[r, q, new])
    if route == "drop":
        page.answer(home, new, verdict="not-me")
    page.restore(home, p, undo_reword=new if route == "undo" else None)
    assert shown(home) == [r, q, p]
    prompts = model(monkeypatch, rethink(order=[p, r, q]), rethink(order=[r, q, p]))
    distil.distil(home)
    assert len(prompts) == 2 and "they chose this order" in prompts[1]
    assert shown(home) == [r, q, p] and fixed(home) == [r, q, new, p]
    discuss.undo(home, disc)
    assert shown(home) == [p, q, r] and fixed(home) == []
    assert json.loads(view.portrait_path(home).read_text())["order"] == [new, p, q, r]


def test_same_words_undone_are_still_allowed_after_a_later_rethink(home, chosen, monkeypatch):
    p, q, r, ids = chosen
    title = held(home, p)["title"]
    new = page.answer(home, p, words=title.upper() + ".")["entry"]
    page.restore(home, p, undo_reword=new)
    for wording in ("You plan ahead", title):
        change = instead(p, do="principle", moments=ids, title=wording)
        model(monkeypatch, rethink(changes=[change], order=["new", q, r]))
        result = distil.distil(home)
        assert result["principles"] == 1
        p = became(home, p)["id"]
        assert held(home, p)["title"] == wording


def test_distinct_undone_words_are_allowed_while_another_line_says_them(home):
    p = principle(home, "You collect glass")
    title = "You collect blue glass"
    new = page.answer(home, p, words=title)["entry"]
    page.restore(home, p, undo_reword=new)
    assert title in distil._refused(state(home)[0])[1]
    principle(home, title.upper() + ".")
    assert title not in distil._refused(state(home)[0])[1]


def test_placement_does_not_follow_rejected_words(home):
    p = principle(home, "You collect glass")
    c = add(home, title="You collect jars")
    new = page.answer(home, p, words="You collect blue glass")["entry"]
    page.place(home, c, new)
    assert [t.under for t in links.now(home, state(home)[0]).of(c)] == [new]
    page.answer(home, new, verdict="not-me")
    page.restore(home, p)
    now = links.now(home, state(home)[0])
    assert shown(home) == [p]
    assert [(row["under"], about) for row, about in now.asleep] == [(new, [c])]
    assert not now.of(c)


@pytest.mark.parametrize("answered", [False, True])
def test_undo_leaves_an_equivalent_open_or_answered_question_alone(home, chosen, monkeypatch, answered):
    p, q, r, _ = chosen
    question = {"id": "ask-01234567", "text": "Do charts count?", "beliefs": [p], "misses": ["mo-00000001"]}
    keep(home, order=[p, q, r], unsure=[question])
    new = page.answer(home, p, words="You collect atlases")["entry"]
    assert view.portrait(home)["unsure"] == []
    write(home, order=[new, q, r], unsure=[{"text": "Do charts count.", "beliefs": [q]}])
    waiting, = view.portrait(home)["unsure"]
    if answered:
        apply(home, monkeypatch, settled=[{"text": waiting["text"], "answer": "Yes."}])
    page.restore(home, p, undo_reword=new)
    doc = view.portrait(home)
    assert shown(home) == [p, q, r]
    if answered:
        assert doc["settled"][-1]["answer"] == "Yes."
    assert doc["unsure"] == ([] if answered else [waiting])
