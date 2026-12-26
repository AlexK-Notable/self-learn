"""The file older jobs see, and what comes back when the person changes their mind."""

import json

import pytest

from self_learn import statements
from self_learn.portrait import discuss, distil, links, page, places, view
from test_portrait import home, model  # noqa: F401
from test_portrait_challenge import case, later, night
from test_portrait_discuss import drafted, line
from test_portrait_fit import add, held
from test_portrait_links import edit, principle
from test_portrait_misses import rethink
from test_portrait_order import ordered, shown  # noqa: F401
from test_portrait_replace import became, chosen, instead, keep, state, write  # noqa: F401


def apply(home, monkeypatch, **draft):
    disc = discuss.start(home, "all")["discussion"]
    model(monkeypatch, drafted("Yes.", **draft))
    reply = discuss.say(home, disc, "Put those first")
    discuss.apply(home, disc, reply["draft"])
    return disc


def fixed(home):
    return places.ids(view.portrait(home)["order"], fixed=True)


def test_save_ids_for_a_job_already_running(home, ordered, monkeypatch):
    apply(home, monkeypatch, order=ordered[::-1])
    doc = json.loads(view.portrait_path(home).read_text())
    assert doc["order"] == doc["order_kept"] == ordered[::-1]


@pytest.mark.parametrize("drop", [False, True])
def test_undo_order_when_both_wordings_have_places(home, ordered, monkeypatch, drop):
    p, q, r = ordered
    keep(home, order=ordered)
    disc = apply(home, monkeypatch, order=[r, p, q])
    new = page.answer(home, p, words="You collect atlases")["entry"]
    if drop:
        page.answer(home, new, verdict="not-me")
    page.restore(home, p)
    assert shown(home) == [r, *([] if drop else [new]), p, q]
    discuss.undo(home, disc)
    # The later wording keeps its slot while the three known rows change back.
    assert shown(home) == [p, *([] if drop else [new]), q, r]
    assert fixed(home) == []


def test_turning_down_a_won_case_twice_keeps_the_original_place(home, ordered, monkeypatch):
    p, q, r = ordered
    page.answer(home, p, verdict="not-me")
    model(monkeypatch, night(None, case(p, later(home, 6, 50)), order=[q, r]),
          {"verdict": "changes", "why": "You patched six times."})
    assert distil.distil(home)["argued"] == 1
    new = became(home, p)["id"]
    assert shown(home) == [new, q, r] and new in fixed(home)
    page.restore(home, page.data(home)["argued"][0]["id"])
    assert shown(home) == [q, r]
    page.restore(home, p)
    assert shown(home) == ordered
    prompts = model(monkeypatch, rethink(order=ordered))
    distil.distil(home)
    assert "THE ORDER THEY CHOSE for these principles, which stays: " + ", ".join(ordered) in prompts[0]
    assert shown(home) == ordered and fixed(home) == [new, p, q, r]


@pytest.mark.parametrize("owner", [True, False])
def test_restore_the_replacement_after_it_was_undone(home, chosen, owner):
    p, q, r, ids = chosen
    if owner:
        new = page.answer(home, p, words="You collect atlases")["entry"]
        page.restore(home, p, undo_reword=new)
    else:
        write(home, instead(p, do="principle", moments=ids), order=["new", q, r])
        new = became(home, p)["id"]
        page.restore(home, p)
    assert shown(home) == [p, q, r] and held(home, new)["status"] == "LAPSED"
    page.restore(home, new)
    assert shown(home) == fixed(home) == [new, p, q, r]


@pytest.mark.parametrize("drop", [True, False])
@pytest.mark.parametrize("reverse", [True, False])
def test_join_keeps_the_two_places_in_either_return_order(home, chosen, drop, reverse):
    p, q, r, ids = chosen
    write(home, instead(p, q, do="principle", moments=ids), order=["new", r])
    new = became(home, p)["id"]
    if drop:
        page.answer(home, new, verdict="not-me")
    for old in ([q, p] if reverse else [p, q]):
        page.restore(home, old)
    assert shown(home) == ([p, q, r] if drop else [new, p, q, r])
    assert fixed(home) == [new, p, q, r]


def test_rethink_cannot_write_back_words_taken_back(home, chosen, monkeypatch):
    p, q, r, ids = chosen
    title = "You sketch first"
    page.tell(home, "You draw on paper")
    new = page.answer(home, p, words=title)["entry"]
    page.restore(home, p, undo_reword=new)
    prompts = model(monkeypatch, rethink(order=["new", q, r], changes=[
        instead(p, do="principle", title=title, moments=ids)]))
    distil.distil(home)
    assert shown(home) == [p, q, r]
    assert title in set.union(*distil._refused(state(home)[0]))
    assert '"You draw on paper"' in prompts[0].split("THINGS THEY SAID THAT WERE WRITTEN DOWN AT THE TIME")[1]
    assert f'"{title}" (answering:' not in prompts[0]
    assert statements.list_statements(home)[-1]["verbatim"] == title


def test_agents_do_not_get_both_instructions_for_the_same_words(home, chosen):
    p, q, _, _ = chosen
    title = held(home, p)["title"]
    new = page.answer(home, p, words=title.upper() + ".")["entry"]
    page.restore(home, p, undo_reword=new)
    page.answer(home, q, verdict="not-me")
    standing, gone = view.for_agents(home).split("NO LONGER HELD")
    assert title in standing and held(home, q)["title"] in gone
    assert title.upper() not in gone
    assert held(home, new)["title"] not in set.union(*distil._refused(state(home)[0]))


@pytest.mark.parametrize("perspective", [False, True])
def test_placement_made_on_new_words_follows_undo(home, perspective):
    p = principle(home, "You collect glass")
    c = add(home, title="You collect jars")
    old = p if perspective else c
    new = page.answer(home, old, words="You collect blue glass")["entry"]
    page.place(home, c if perspective else new, new if perspective else p, words="Blue jars count")
    page.restore(home, old, undo_reword=new)
    now = links.now(home, state(home)[0])
    assert [(t.of, t.under, t.why) for t in now.ties] == [(c, p, "Blue jars count")]
    assert not now.asleep


def test_undo_reopens_question_closed_by_reword_even_after_a_rethink(home, ordered, monkeypatch):
    p, q, r = ordered
    question = {"id": "ask-01234567", "text": "Do charts count?", "beliefs": [p], "misses": ["mo-00000001"]}
    keep(home, order=ordered, unsure=[question])
    new = page.answer(home, p, words="You collect atlases")["entry"]
    assert view.portrait(home)["unsure"] == []
    model(monkeypatch, rethink(order=[new, q, r]))
    distil.distil(home)
    page.restore(home, p, undo_reword=new)
    assert view.portrait(home)["unsure"] == [question]


def test_night_can_still_move_unfixed_rows_after_a_draft(home, ordered, monkeypatch):
    keep(home, order=ordered)
    disc = apply(home, monkeypatch, portrait=[{"was": None, "now": "You like marbles."}])
    model(monkeypatch, {**rethink(order=ordered[::-1]), "portrait": view.portrait(home)["portrait"]})
    distil.distil(home)
    discuss.undo(home, disc)
    assert shown(home) == ordered[::-1] and fixed(home) == []


def test_undo_leaves_a_later_choice_with_the_same_visible_order(home, ordered, monkeypatch):
    keep(home, order=ordered)
    disc = apply(home, monkeypatch, portrait=[{"was": None, "now": "You like marbles."}])
    apply(home, monkeypatch, order=ordered[::-1])
    apply(home, monkeypatch, order=ordered)
    discuss.undo(home, disc)
    assert shown(home) == fixed(home) == ordered


def test_merge_inherits_first_fixed_place_after_an_unfixed_source(home, chosen):
    p, q, r, ids = chosen
    keep(home, order=[p, q, r], order_kept=[q, r])
    write(home, instead(p, r, do="principle", moments=ids), order=[q, "new"])
    new = became(home, p)["id"]
    assert shown(home) == [q, new]
    assert fixed(home) == [q, new, r]
    assert places.ids(view.portrait(home)["order"]) == [p, q, new, r]


def test_a_conclusion_cannot_take_a_perspectives_place(home, chosen):
    p, q, r, ids = chosen
    write(home, instead(p, moments=ids), order=[q, r])
    assert became(home, p)["status"] == "CURRENT"
    assert fixed(home) == [p, q, r]
    page.restore(home, p)
    assert shown(home) == [p, q, r]


def test_undo_old_merge_uses_prior_order_in_a_later_move(home, ordered, monkeypatch):
    p, q, r = sorted(ordered, reverse=True)
    keep(home, order=[p, q, r], order_kept=[p, q, r])
    disc = apply(home, monkeypatch, entries=[line("one", [q, p], "You sort collections")])
    new = became(home, p)["id"]
    # A pre-landing snapshot and later move did not retain the source rows.
    keep(home, order=[r, new], order_kept=[r, new])
    discuss.undo(home, disc)
    assert shown(home) == [r, p, q] and fixed(home) == [r, new, p, q]


def test_restoring_whole_old_snapshot_drops_the_separate_marks(home, ordered):
    old = {"order": ordered, "order_kept": [ordered[0]]}
    new = {"order": ordered[::-1], "order_kept": ordered[::-1]}
    now = {"order": places.read(new, {})}
    result, kept = discuss._unapplied(now, old, new, state(home)[0], {})
    assert not kept
    assert places.ids(result["order"], fixed=True) == [ordered[0]]
    assert "order_kept" not in result


@pytest.mark.parametrize("change", ["already gone", "gone", "revision", "title"])
def test_conclusion_reword_checks_before_statement_and_under_lock(home, monkeypatch, change):
    old = add(home, title="You collect jars")
    say = page._say

    def meanwhile(*args):
        statement = say(*args)
        if change == "title":
            edit(home, old, title="You collect pots")
        else:
            page.answer(home, old, verdict="not-me")
            if change == "revision":
                page.restore(home, old)
        return statement

    if change == "already gone":
        page.answer(home, old, verdict="not-me")
    else:
        monkeypatch.setattr(page, "_say", meanwhile)
    with pytest.raises(page.PageError, match="Reload"):
        page.answer(home, old, words="You collect bottles")
    assert len(statements.list_statements(home)) == (0 if change == "already gone" else 1)


def test_a_hidden_middle_wording_does_not_stop_incoming_links(home):
    old = principle(home, "You collect jars")
    other = principle(home, "You collect glass", yields_to=[old])
    middle = page.answer(home, old, words="You collect blue jars")["entry"]
    last = page.answer(home, middle, words="You collect red jars")["entry"]
    assert held(home, other)["yields_to"] == [last]
    page.answer(home, last, verdict="not-me")
    page.restore(home, old)
    assert held(home, other)["yields_to"] == [old]
    assert shown(home) == [old, other]


def test_draft_undo_preserves_a_returned_wordings_prior_mark(home, ordered, monkeypatch):
    p, q, r = ordered
    keep(home, order=ordered, order_kept=[p, q])
    disc = apply(home, monkeypatch, order=[r, p, q])
    new = page.answer(home, p, words="You collect atlases")["entry"]
    page.answer(home, new, verdict="not-me")
    page.restore(home, p)
    discuss.undo(home, disc)
    page.restore(home, new)
    assert shown(home) == [p, new, q, r]
    assert fixed(home) == [p, new, q]


def test_undo_keeps_an_independently_chosen_new_perspective_fixed(home, ordered, monkeypatch):
    p, q, r = ordered
    disc = apply(home, monkeypatch, order=[r, p, q])
    extra = principle(home, "You collect books")
    apply(home, monkeypatch, order=[extra, r, p, q])
    assert fixed(home) == [extra, r, p, q]
    discuss.undo(home, disc)
    assert shown(home) == fixed(home) == [extra, p, q, r]
