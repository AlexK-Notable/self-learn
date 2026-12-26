"""Mix owner actions with rethinks, including actions after answer validation."""

import json
import random

import pytest

from self_learn.portrait import discuss, distil, page, view
from test_portrait import home, model  # noqa: F401
from test_portrait_challenge import case, later, night
from test_portrait_links import principle
from test_portrait_order import ordered, shown  # noqa: F401
from test_portrait_put_back import apply
from test_portrait_replace import became, chosen, instead, keep, state, write  # noqa: F401


def test_chosen_order_survives_put_backs_and_stale_answers(home, ordered, monkeypatch):
    rng = random.Random(611)
    p, q, r = ordered
    loose = principle(home, "You collect postcards")
    keep(home, order=[p, loose, q, r], order_kept=ordered)
    expected = [p, loose, q, r]
    hidden = set()

    def check(fixed=None):
        doc = json.loads(view.portrait_path(home).read_text())
        assert doc["order"] == expected
        assert doc["order_kept"] == (expected if fixed is None else fixed)
        entries = state(home)[0]["F"]
        assert {e["id"] for e in entries} == set(expected)
        assert {e["id"] for e in entries if e["status"] == "LAPSED"} == hidden
        assert shown(home) == [i for i in expected if i not in hidden]

    # A stale answer moves the loose neighbor ahead of a fixed one and
    # leaves out the perspective just confirmed while the job was away.
    check(ordered)
    page.answer(home, q, verdict="right")
    check(ordered)
    write(home, {"do": "drop", "id": q, "why": "You sold the stamps."}, order=[loose, p, r])
    expected = [loose, p, q, r]
    check(ordered)
    expected = [p, loose, q, r]
    apply(home, monkeypatch, order=expected)
    check()
    actions = ["case", "move", "undo draft", "undo reword", "reword", "drop", "confirm", "put back"]
    for round_no in range(2):
        rng.shuffle(actions)
        for step, action in enumerate(actions):
            answer = shown(home)
            target = rng.choice(answer)
            if action in ("case", "drop"):
                page.answer(home, target, verdict="not-me")
                hidden.add(target)
                check()
                if action == "case":
                    ids = later(home, 6, 50 + round_no * 10, year=str(2097 + round_no))
                    model(monkeypatch, night(None, case(target, ids), order=shown(home)),
                          {"verdict": "changes", "why": "You patched six times."})
                    assert distil.distil(home)["argued"] == 1
                    new = became(home, target)["id"]
                    expected.insert(expected.index(target), new)
                    check()
                    page.restore(home, page.data(home)["argued"][0]["id"])
                    hidden.add(new)
                    check()
                page.restore(home, target)
                hidden.remove(target)
            elif action == "put back" and hidden:
                target = rng.choice([i for i in expected if i in hidden])
                page.restore(home, target)
                hidden.remove(target)
            elif action in ("reword", "undo reword"):
                new = page.answer(home, target, words=f"You collect pottery from shelf {round_no + 1}, box {step}")["entry"]
                hidden.add(target)
                expected.insert(expected.index(target), new)
                check()
                if action == "undo reword":
                    page.restore(home, target, undo_reword=new)
                    hidden.remove(target)
                    hidden.add(new)
            elif action in ("move", "undo draft"):
                # Each visible row carries the hidden rows up to the next visible row.
                before = expected[:]
                groups = [[]]
                for i in before:
                    if i not in hidden:
                        groups.append([])
                    groups[-1].append(i)
                moved = rng.sample(answer, len(answer))
                if moved == answer:
                    moved.reverse()
                disc = apply(home, monkeypatch, order=moved)
                expected = groups[0] + [i for j in moved for i in groups[answer.index(j) + 1]]
                check()
                if action == "undo draft":
                    discuss.undo(home, disc)
                    expected = before
            else:
                page.answer(home, target, verdict="right")
            check()
            # The job was already out. Its old ordering must not undo the move.
            write(home, order=answer)
            check()


@pytest.mark.parametrize("earlier_file", [False, True])
def test_mixed_joins_moves_and_undo_from_an_unfixed_order(home, chosen, monkeypatch, earlier_file):
    rng = random.Random(612 + earlier_file)
    a, b, c, ids = chosen
    start = [a, b, c, principle(home, "You compare materials")]
    rng.shuffle(start)
    p, q, r, s = start
    keep(home, order=start, order_kept=[])
    all_ids = set(start)

    def check(visible, *, chosen=True):
        doc = json.loads(view.portrait_path(home).read_text())
        assert len(doc["order"]) == len(all_ids) and set(doc["order"]) == all_ids
        assert doc["order_kept"] == (doc["order"] if chosen else [])
        entries = state(home)[0]["F"]
        assert {e["id"] for e in entries} == all_ids
        assert {e["id"] for e in entries if e["status"] == "CURRENT"} == set(visible)
        assert shown(home) == visible

    check(start, chosen=False)
    replacement = page.answer(home, q, words="You inspect the edges")["entry"]
    all_ids.add(replacement)
    check([p, replacement, r, s], chosen=False)
    moved = rng.sample([p, r, s], 3) + [replacement]
    disc = apply(home, monkeypatch, order=moved)
    check(moved)
    page.restore(home, q, undo_reword=replacement)
    moved[-1] = q
    check(moved)
    write(home, order=[q, *moved[:-1]])
    check(moved)
    discuss.undo(home, disc)
    check(start, chosen=False)

    # Join non-neighbors with a line between them. Move the join past both
    # survivors, then have the next night put the join into different words.
    first, left, third, right = start[::-1]
    apply(home, monkeypatch, order=start[::-1])
    check(start[::-1])
    sources = rng.sample([first, third], 2)
    write(home, instead(*sources, do="principle", moments=ids), order=["new", left, right])
    joined = became(home, first)["id"]
    all_ids.add(joined)
    check([joined, left, right])
    apply(home, monkeypatch, order=[left, right, joined])
    check([left, right, joined])
    if earlier_file:
        # An earlier writer left one hidden source between the survivors.
        old = [left, third, right, joined, first, replacement]
        keep(home, order=old, order_kept=old)
        check([left, right, joined])
    write(home, instead(joined, do="principle", moments=ids, title="You mend worn books"),
          order=[left, right, "new"])
    later_words = became(home, joined)["id"]
    all_ids.add(later_words)
    check([left, right, later_words])
    returned = set()
    for source in rng.sample(sources, 2):
        page.restore(home, source)
        returned.add(source)
        sequence = [left, third, right, later_words, first] if earlier_file else [left, right, later_words, first, third]
        visible = [i for i in sequence if i not in sources or i in returned]
        check(visible)
        write(home, order=visible[::-1])
        check(visible)
