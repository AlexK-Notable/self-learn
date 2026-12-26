"""What undo puts back and what the conversation tells the owner."""

import pytest

from self_learn.portrait import discuss, moments, page
from test_portrait import home, model  # noqa: F401
from test_portrait_discuss import drafted, line
from test_portrait_links import principle
from test_portrait_order import shown, stored
from test_portrait_put_back import apply
from test_portrait_replace import became, chosen, instead, keep, write  # noqa: F401


@pytest.mark.parametrize("put_back", ["", "P", "R", "PR"])
def test_undo_after_a_join_and_put_back(home, chosen, monkeypatch, put_back):
    p, q, r, ids = chosen
    s = principle(home, "You check the binding")
    keep(home, order=[p, q, r, s], order_kept=[p, q, r, s])
    disc = apply(home, monkeypatch, order=[s, p, q, r])
    write(home, instead(p, r, do="principle", moments=ids), order=[s, "new", q])
    m = became(home, p)["id"]
    for key in put_back:
        page.restore(home, {"P": p, "R": r}[key])
    assert shown(home) == [s, m, *([p] if "P" in put_back else []), q, *([r] if "R" in put_back else [])]

    reply = discuss.undo(home, disc)
    assert reply["message"].startswith("Undone")
    assert shown(home) == {"": [m, q, s], "P": [p, q, m, s],
                           "R": [m, q, r, s], "PR": [p, m, q, r, s]}[put_back]
    assert {i for i, fixed in stored(home) if fixed} == {p, q, r, s, m}


def test_undo_leaves_the_join_with_its_remaining_sources_original_mark(home, chosen, monkeypatch):
    p, q, r, ids = chosen
    keep(home, order=[p, q, r], order_kept=[p, q])
    disc = apply(home, monkeypatch, order=[q, p, r])
    write(home, instead(p, r, do="principle", moments=ids), order=[q, "new"])
    m = became(home, p)["id"]
    page.restore(home, p)
    assert stored(home) == [(q, True), (m, True), (p, True), (r, True)]
    discuss.undo(home, disc)
    assert stored(home) == [(p, True), (q, True), (m, False), (r, False)]


def test_undo_reports_a_later_choice_stands(home, chosen, monkeypatch):
    p, q, r, _ = chosen
    disc = apply(home, monkeypatch, order=[r, p, q])
    apply(home, monkeypatch, order=[q, r, p])
    reply = discuss.undo(home, disc)
    assert shown(home) == [q, r, p]
    assert "kept the current order" in reply["message"]
    assert "Undone" not in reply["message"]
    assert discuss.data(home, disc)["said"][-1]["text"] == reply["message"]
    assert "current order of perspectives was kept" in discuss._conversation(moments.jsonl(discuss._path(home, disc)))


@pytest.mark.parametrize("late_clear", [False, True])
def test_clear_and_reply_share_a_number_but_only_the_reply_was_applied(home, chosen, monkeypatch, late_clear):
    p, q, r, _ = chosen
    s = principle(home, "You check the binding")
    keep(home, order=[p, q, r, s], order_kept=[p, q, r, s])
    append = discuss._append
    deferred = []

    def contend(home, disc, *rows, subject):
        if subject == "replied":
            discuss.clear(home, disc)
        if subject == "cleared" and late_clear:
            deferred.extend(rows)
            return
        append(home, disc, *rows, subject=subject)

    with monkeypatch.context() as timing:
        timing.setattr(discuss, "_append", contend)
        disc = apply(home, timing, order=[s, p, q, r])
    if late_clear:
        append(home, disc, *deferred, subject="cleared")
    path = discuss._path(home, disc)
    drafts = discuss._of(moments.jsonl(path), "draft")
    expected = [(1, None), (1, [s, p, q, r])]
    assert [(d["n"], d["draft"] and d["draft"]["order"]) for d in drafts] == (expected[::-1] if late_clear else expected)
    assert shown(home) == [s, p, q, r]
    conversation = discuss.data(home, disc)
    assert conversation["can_undo"] and [c["kind"] for c in conversation["applied"]] == ["order"]
    later = discuss.start(home, "entry", r)["discussion"]
    model(monkeypatch, drafted("Yes.", order=[r, s, q, p]))
    discuss.say(home, later, "Put this one first")
    discuss.apply(home, later, 1)
    assert shown(home) == [r, s, q, p]
    reply = discuss.undo(home, disc)
    assert shown(home) == [r, s, q, p]
    assert reply["message"] == discuss.KEPT_ORDER
    assert moments.jsonl(path)[-1]["kept_later_order"] is True


def test_undo_reports_both_the_returned_perspective_and_the_kept_order(home, chosen, monkeypatch):
    p, q, r, _ = chosen
    s = principle(home, "You check the binding")
    disc = apply(home, monkeypatch, drop=[{"id": r, "why": "Only once."}], order=[s, p, q])
    assert shown(home) == [s, p, q]
    apply(home, monkeypatch, order=[q, s, p])
    reply = discuss.undo(home, disc)
    assert shown(home) == [q, r, s, p]
    assert "Self-learn took the draft back" in reply["message"] and "kept" in reply["message"]
    assert discuss.data(home, disc)["said"][-1]["text"] == reply["message"]


def test_undo_after_an_old_reword_does_not_claim_a_move(home, chosen, monkeypatch):
    p, q, r, _ = chosen
    s = principle(home, "You check the binding")
    disc = apply(home, monkeypatch, order=[s, p, q, r])
    x = page.answer(home, p, words="You plan on paper")["entry"]
    # Before S-283 a reword replaced P in both lists, without retaining a hidden row.
    keep(home, order=[s, x, q, r], order_kept=[s, x, q, r])
    reply = discuss.undo(home, disc)
    assert shown(home) == [s, x, q, r]
    assert reply["message"] == "Self-learn took the draft back and kept the current order of perspectives."


def test_a_draft_that_only_reworded_a_line_has_no_order_to_undo(home, chosen, monkeypatch):
    p, q, r, ids = chosen
    disc = apply(home, monkeypatch, entries=[line("new", [r], "You check the binding", ids)])
    new = became(home, r)["id"]
    apply(home, monkeypatch, order=[new, q, p])
    assert shown(home) == [new, q, p]
    reply = discuss.undo(home, disc)
    assert shown(home) == [r, q, p]
    assert reply["message"].startswith("Undone")
    row = moments.jsonl(discuss._path(home, disc))[-1]
    assert row["op"] == "undone" and "kept_later_order" not in row
