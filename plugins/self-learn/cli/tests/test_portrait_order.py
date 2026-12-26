"""One place per perspective and an explicit undo of the person's reword."""

import json

import pytest

from self_learn import cli, settings, statements, user_model
from self_learn.portrait import challenge, discuss, distil, page, view
from support import git
from test_portrait import home, model, seed  # noqa: F401
from test_portrait_discuss import drafted
from test_portrait_fit import add, held
from test_portrait_links import principle
from test_portrait_misses import rethink
from test_portrait_misses_guards import draft
from test_portrait_replace import keep


@pytest.fixture
def ordered(home):  # noqa: F811
    seed(home)
    ids = [principle(home, "You collect " + kind) for kind in ("maps", "stamps", "coins")]
    keep(home, order=ids, order_kept=ids)
    return ids


def shown(home):  # noqa: F811
    return [e["id"] for e in page.data(home)["principles"]]


def stored(home):  # noqa: F811
    doc = json.loads(view.portrait_path(home).read_text())
    assert doc["order"] and all(isinstance(i, str) for i in doc["order"])
    assert doc["order_kept"] == [i for i in doc["order"] if i in doc["order_kept"]]
    return [(i, i in doc["order_kept"]) for i in doc["order"]]


def test_both_put_backs_keep_the_place_and_incoming_link(home):  # noqa: F811
    p = principle(home, "You grow beans")
    q = principle(home, "You grow peas", yields_to=[p])
    r = principle(home, "You grow carrots")
    keep(home, order=[p, q, r], order_kept=[p, q, r])
    n = page.answer(home, p, words="I grow runners")["entry"]
    assert held(home, q)["yields_to"] == [n]
    page.answer(home, n, verdict="not-me")
    page.restore(home, p)
    assert shown(home) == [p, q, r]
    assert page.data(home)["principles"][1]["yields_to"] == [{"id": p, "title": "You grow beans"}]
    assert f"gives way to: {p}" in view.for_agents(home)
    page.restore(home, n)
    assert shown(home) == [n, p, q, r]
    assert stored(home) == [(i, True) for i in [n, p, q, r]]


@pytest.mark.parametrize("confirm", [False, True])
def test_rethink_moves_the_unfixed_neighbor_first(home, ordered, monkeypatch, confirm):  # noqa: F811
    a, n, b = ordered
    x = principle(home, "You collect shells")
    keep(home, order=[a, x, n, b], order_kept=ordered)
    prompts = model(monkeypatch, rethink(order=[x, a, b], changes=[{"do": "drop", "id": n, "why": "You sold the stamps."}]))
    real = distil.answer
    kept = []

    def meanwhile(*args, **kwargs):
        reply = page.answer(home, n, verdict="right") if confirm else page.answer(home, n, words="I collect stamps")
        kept.append(reply["entry"])
        return real(*args, **kwargs)

    monkeypatch.setattr(distil, "answer", meanwhile)
    distil.distil(home)
    assert len(prompts) == 1 and shown(home) == [x, a, kept[0], b]
    assert stored(home) == [(x, False), (a, True), *([] if confirm else [(kept[0], True)]), (n, True), (b, True)]


def test_owner_moves_a_perspective_between_validation_and_write(home, ordered, monkeypatch):  # noqa: F811
    a, n, b = ordered
    disc = discuss.start(home, "all")["discussion"]
    prompts = model(monkeypatch, drafted("Yes.", order=[b, a, n]), rethink(order=ordered))
    discuss.say(home, disc, "Coins first")
    assert shown(home) == ordered
    real = challenge.hear

    def meanwhile(*args, **kwargs):
        discuss.apply(home, disc, 1)
        return real(*args, **kwargs)

    monkeypatch.setattr(challenge, "hear", meanwhile)
    distil.distil(home)
    assert len(prompts) == 2 and shown(home) == [b, a, n]
    assert stored(home) == [(i, True) for i in [b, a, n]]
    assert view.portrait(home)["learned"]


def test_read_old_order_without_writing_then_save_one_order(home, ordered):  # noqa: F811
    a, n, b = ordered
    keep(home, order=[b, n, a], order_kept=[b, a])
    path = view.portrait_path(home)
    before = path.read_bytes()
    assert shown(home) == [b, n, a] and path.read_bytes() == before
    new = page.answer(home, n, words="I collect stamps")["entry"]
    assert stored(home) == [(b, True), (new, False), (n, False), (a, True)]
    assert shown(home) == [b, new, a]


@pytest.mark.parametrize("perspective", [False, True])
@pytest.mark.parametrize("words", ["I collect blue jars", "You collect jars"])
def test_undo_a_reword_restores_the_original_entry(home, words, perspective):  # noqa: F811
    yes, no = seed(home, 2)
    p = principle(home, "You collect bottles")
    fields = dict(against=[no], limits="Only glass.", yields_to=[p])
    old = (principle(home, "You collect jars", moments=[yes], **fields) if perspective
           else add(home, yes, title="You collect jars", **fields))
    q = principle(home, "You collect plates", yields_to=[old])
    order = [q, old, p] if perspective else [q, p]
    keep(home, order=order, order_kept=order)
    before = held(home, old)
    new = page.answer(home, old, words=words)["entry"]
    assert user_model.went_into(held(home, old)) == new and held(home, q)["yields_to"] == [new]
    head = git(home, "rev-parse", "HEAD").stdout
    result = page.restore(home, old, undo_reword=new)
    assert result["entry"] == old and result["standing"] == "unreviewed"
    assert held(home, old) == {**before, "r": before["r"] + 2}
    assert held(home, new)["status"] == "LAPSED" and held(home, q)["yields_to"] == [old]
    assert shown(home) == order and statements.list_statements(home)[-1]["verbatim"] == words
    assert git(home, "rev-parse", "HEAD^").stdout == head


def test_only_the_person_can_undo_the_exact_reword(home, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    old = add(home, title="You collect jars")
    new = page.answer(home, old, words="I collect blue jars")["entry"]
    args = ["user-model", "restore", old, "--undo-reword", new, "--json"]
    monkeypatch.setattr(settings, "agent_caller", lambda: True)
    assert cli.main(args) == 1 and "Only the person" in capsys.readouterr().err
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    assert cli.main(args) == 0 and json.loads(capsys.readouterr().out)["entry"] == old
    latest = page.answer(home, old, words="I collect green jars")["entry"]
    head = git(home, "rev-parse", "HEAD").stdout
    with pytest.raises(page.PageError):
        page.restore(home, old, undo_reword=new)
    assert held(home, latest)["status"] == "CURRENT" and git(home, "rev-parse", "HEAD").stdout == head


@pytest.mark.parametrize("since", ["confirmed", "draft", "reworded", "put back", "another source"])
def test_undo_never_retires_a_later_decision(home, since):  # noqa: F811
    old = add(home, title="You collect jars")
    new = page.answer(home, old, words="I collect blue jars")["entry"]
    if since == "confirmed":
        page.answer(home, new, verdict="right")
    elif since == "draft":
        draft(home, new, days=20)
    elif since == "reworded":
        page.answer(home, new, words="I collect green jars")
    elif since == "put back":
        page.restore(home, old)
    else:
        other = add(home, title="You collect vases")
        user_model.lapse_entry(home, other, consolidated_into=new, by="overseer")
    head = git(home, "rev-parse", "HEAD").stdout
    with pytest.raises(page.PageError):
        page.restore(home, old, undo_reword=new)
    assert git(home, "rev-parse", "HEAD").stdout == head


@pytest.mark.parametrize("first", [True, False])
def test_undo_an_old_draft_after_rewording_and_a_new_perspective(home, ordered, monkeypatch, first):  # noqa: F811
    p, q, r = ordered
    keep(home, order=ordered)
    disc = discuss.start(home, "all")["discussion"]
    model(monkeypatch, drafted("Yes.", order=[r, p, q]))
    discuss.say(home, disc, "Coins first")
    discuss.apply(home, disc, 1)
    # An applied draft from the two-list era has two old snapshots.
    path = discuss._path(home, disc)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    applied = rows[-1]
    assert applied["op"] == "applied"
    applied["before"]["portrait"]["order"] = ordered
    applied["after"].update(order=[r, p, q], order_kept=[r, p, q])
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    new = page.answer(home, p, words="I collect maps")["entry"]
    x = principle(home, "You collect stamps from abroad")
    proposed = [x, r, new, q] if first else [r, new, q, x]
    model(monkeypatch, rethink(order=proposed))
    distil.distil(home)
    assert stored(home) == [(j, j != x) for i in proposed for j in ([new, p] if i == new else [i])]
    discuss.undo(home, disc)
    expected = [x, new, q, r] if first else [new, q, r, x]
    assert shown(home) == expected
    assert stored(home) == [(j, False) for i in expected for j in ([new, p] if i == new else [i])]


def test_conclusion_returns_to_the_same_perspective(home):  # noqa: F811
    p = principle(home, "You collect glass")
    c = add(home, title="You collect jars")
    page.place(home, c, p)
    before = page.data(home)["perspectives"]
    assert before[0]["supports"][0]["id"] == c
    new = page.answer(home, c, words="I collect blue jars")["entry"]
    assert page.data(home)["perspectives"][0]["supports"][0]["id"] == new
    page.restore(home, c, undo_reword=new)
    assert page.data(home)["perspectives"] == before


@pytest.mark.parametrize("by", ["owner", "rethink"])
def test_drop_before_first_order_keeps_implicit_position(home, monkeypatch, by):  # noqa: F811
    seed(home)
    p, q, r = [principle(home, "You grow " + crop) for crop in ("peas", "beans", "squash")]
    assert shown(home) == [p, q, r]
    changes = []
    if by == "owner":
        page.answer(home, q, verdict="not-me")
    else:
        changes.append({"do": "drop", "id": q, "why": "You gave away the beans."})
    model(monkeypatch, rethink(order=[p, r], changes=changes))
    distil.distil(home)
    assert shown(home) == [p, r]
    page.restore(home, q)
    assert shown(home) == [p, q, r]
    assert stored(home) == [(i, False) for i in [p, q, r]]


def test_old_lists_can_both_name_the_previous_wording(home, ordered):  # noqa: F811
    p, q, r = ordered
    new = page.answer(home, p, words="I collect maps")["entry"]
    keep(home, order=ordered, order_kept=ordered)
    assert shown(home) == [new, q, r]
    next_wording = page.answer(home, r, words="I collect coins")["entry"]
    assert stored(home) == [(i, True) for i in [new, p, q, next_wording, r]]
