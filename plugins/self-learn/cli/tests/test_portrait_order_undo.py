"""Undo a conversation after a rethink joined two of its perspectives."""

import pytest

from self_learn.portrait import discuss, moments, page
from test_portrait import home  # noqa: F401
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


def test_undo_explains_why_a_later_choice_stands(home, chosen, monkeypatch):
    p, q, r, _ = chosen
    disc = apply(home, monkeypatch, order=[r, p, q])
    apply(home, monkeypatch, order=[q, r, p])
    reply = discuss.undo(home, disc)
    assert shown(home) == [q, r, p]
    assert "order" in reply["message"] and "later" in reply["message"]
    assert "Undone" not in reply["message"]
    assert discuss.data(home, disc)["said"][-1]["text"] == reply["message"]
    assert "kept the later order" in discuss._conversation(moments.jsonl(discuss._path(home, disc)))
