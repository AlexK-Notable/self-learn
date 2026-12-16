"""Talking the model through (S-254, 02 §3a.15).

What would hurt: the model moving before they apply, applying something other
than what is on their screen, a night that quietly takes back what they
settled, an undo that takes more than its own change, or words lost because
no reply came."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from self_learn import cli, settings, user_model
from self_learn.portrait import call, discuss, distil, page, view
from test_portrait import home, model, proposal, seed  # noqa: F401  (home is a fixture)


@pytest.fixture
def learned(home, monkeypatch):  # noqa: F811
    """A model with one principle and two paragraphs; returns (home, entry id, moment ids)."""
    ids = seed(home)
    model(monkeypatch, proposal(ids, portrait=["You fix things once.", "You like linen."]))
    distil.distil(home)
    return home, page.data(home)["principles"][0]["id"], ids


def drafted(reply, **draft):
    return f"{reply}\n{discuss.MARK}\n" + json.dumps({"summary": "It would change.", **draft})


def line(key, source, title, moments=(), **extra):
    return {"key": key, "from": source, "kind": "principle", "title": title, "because": "You said so.",
            "limits": None, "about": "quality", "moments": list(moments), "against": [], **extra}


def split(entry, ids):
    return {"entries": [line("a", [entry], "You rebind books", ids[:2]), line("b", [entry], "You patch toys", ids[2:])],
            "portrait": [{"was": "You like linen.", "now": "You like linen, for books."}],
            "settled": [{"text": "Does it hold for toys?", "answer": "No, toys get patched."}]}


def standing(home):
    return [p["title"] for p in page.data(home)["principles"]]


def test_the_draft_moves_with_the_talk_and_the_model_does_not(learned, monkeypatch):
    home, entry, ids = learned
    disc = discuss.start(home, "entry", entry)["discussion"]
    before = user_model.show(home), view.portrait(home)
    prompts = model(monkeypatch, "What was different about the toys?", drafted("Two things, then.", **split(entry, ids)),
                    f"Fair enough.\n{discuss.MARK}\nnull")
    assert discuss.say(home, disc, "toys I just patch")["draft"] is None
    assert "bind it properly 1" in prompts[0] and "toys I just patch" in prompts[0]
    said = discuss.say(home, disc, "yes, two things")
    assert said["reply"] == "Two things, then." and said["draft"] == 1
    shown = discuss.data(home, disc)
    assert [c["kind"] for c in shown["draft"]["cards"]] == ["split", "portrait", "settle"]
    assert [a["title"] for a in shown["draft"]["cards"][0]["after"]] == ["You rebind books", "You patch toys"]
    discuss.say(home, disc, "no, leave it")
    assert discuss.data(home, disc)["draft"] is None
    assert (user_model.show(home), view.portrait(home)) == before
    assert discuss.start(home, "entry", entry) == {"discussion": disc, "resumed": True}


def test_applying_makes_it_theirs_and_undo_puts_it_back(learned, monkeypatch):
    home, entry, ids = learned
    disc = discuss.start(home, "entry", entry)["discussion"]
    before = view.portrait(home)
    model(monkeypatch, drafted("Split.", **split(entry, ids)))
    discuss.say(home, disc, "two things")
    discuss.apply(home, disc, 1)
    assert standing(home) == ["You rebind books", "You patch toys"]
    assert {p["standing"] for p in page.data(home)["principles"]} == {"confirmed"}
    assert view.portrait(home)["portrait"] == ["You fix things once.", "You like linen, for books."]
    assert view.portrait(home)["unsure"] == []
    assert "You patch toys" in view.for_agents(home)
    shown = discuss.data(home, disc)
    assert shown["draft"] is None and shown["can_undo"]
    with pytest.raises(discuss.Stale, match="already applied"):
        discuss.apply(home, disc, 1)

    discuss.undo(home, disc)
    assert standing(home) == ["Would rather fix the cause"] and view.portrait(home) == before
    shown = discuss.data(home, disc)
    assert shown["draft"]["n"] == 1 and shown["draft"]["fits"] and not shown["can_undo"]
    discuss.apply(home, disc, 1)
    assert standing(home) == ["You rebind books", "You patch toys"]


def test_only_the_draft_on_screen_can_be_applied(learned, monkeypatch):
    home, entry, _ids = learned
    disc = discuss.start(home, "all")["discussion"]
    model(monkeypatch, drafted("A.", entries=[line("a", [entry], "First wording")]),
          drafted("B.", entries=[line("a", [entry], "Second wording")]))
    discuss.say(home, disc, "one")
    discuss.say(home, disc, "two")
    with pytest.raises(discuss.Stale, match="moved on"):
        discuss.apply(home, disc, 1)
    page.answer(home, entry, verdict="not me")
    assert not discuss.data(home, disc)["draft"]["fits"]
    with pytest.raises(discuss.Stale, match="has changed"):
        discuss.apply(home, disc, 2)
    assert standing(home) == []


def test_undo_takes_back_only_its_own_change(learned, monkeypatch):
    home, entry, ids = learned
    first, second = discuss.start(home, "entry", entry)["discussion"], discuss.start(home, "portrait", "0")["discussion"]
    model(monkeypatch, drafted("Split.", **split(entry, ids)),
          drafted("Yes.", portrait=[{"was": "You fix things once.", "now": "You fix things for good."}],
                  entries=[line("n", [], "You label jars")]))
    discuss.say(home, first, "two things")
    discuss.apply(home, first, 1)
    discuss.say(home, second, "for good, not once")
    discuss.apply(home, second, 1)
    discuss.undo(home, first)
    doc = view.portrait(home)
    assert doc["portrait"] == ["You fix things for good.", "You like linen."]
    assert doc["kept"] == ["You fix things for good."] and [u["text"] for u in doc["unsure"]] == ["Does it hold for toys?"]
    assert sorted(standing(home)) == ["Would rather fix the cause", "You label jars"]


def test_the_night_keeps_what_they_settled(learned, monkeypatch):
    home, entry, ids = learned
    disc = discuss.start(home, "entry", entry)["discussion"]
    model(monkeypatch, drafted("Split.", **split(entry, ids)))
    discuss.say(home, disc, "toys are another matter")
    discuss.apply(home, disc, 1)
    mine = [p["id"] for p in page.data(home)["principles"]]
    night = {"changes": [], "order": mine, "unsure": [{"text": "Does it hold for toys?"}, {"text": "And maps?"}]}
    prompts = model(monkeypatch, {**night, "portrait": ["You are someone else."]},
                    {**night, "portrait": ["You like linen, for books.", "You sew."]})
    distil.distil(home)
    assert "toys are another matter" in prompts[0] and "must keep this paragraph" in prompts[1]
    doc = view.portrait(home)
    assert doc["portrait"] == ["You like linen, for books.", "You sew."] and doc["kept"] == ["You like linen, for books."]
    assert [u["text"] for u in doc["unsure"]] == ["And maps?"]


def test_what_they_let_go_stays_gone_and_their_order_holds(learned, monkeypatch):
    home, entry, ids = learned
    disc = discuss.start(home, "all")["discussion"]
    model(monkeypatch, drafted("New ones.", entries=[line("x", [], "You sew"), line("y", [], "You label")],
                               drop=[{"id": entry, "why": "it was one evening"}], order=["y", "x"]))
    discuss.say(home, disc, "drop that")
    discuss.apply(home, disc, 1)
    assert standing(home) == ["You label", "You sew"]
    label, sew = (p["id"] for p in page.data(home)["principles"])
    again = {"changes": [{**proposal(ids)["changes"][0]}], "portrait": ["P."], "unsure": []}
    prompts = model(monkeypatch, {**again, "order": [sew, label, "root"]}, {**again, "order": [label, sew, "root"]})
    distil.distil(home)
    assert "Would rather fix the cause" in prompts[0].split("THIS IS NOT THEM")[1]
    assert "keep it" in prompts[1]
    assert standing(home) == ["You label", "You sew"]


def test_words_survive_a_reply_that_never_came(learned, monkeypatch):
    home, entry, _ids = learned
    disc = discuss.start(home, "entry", entry)["discussion"]
    model(monkeypatch, SimpleNamespace(ok=False, stdout="", stderr="down", error="down", timed_out=False, cost_usd=0), "Here now.")
    with pytest.raises(call.CallFailed):
        discuss.say(home, disc, "toys I just patch")
    assert [s["text"] for s in discuss.data(home, disc)["said"]] == ["toys I just patch"]
    discuss.say(home, disc, "toys I just patch")
    assert [s["text"] for s in discuss.data(home, disc)["said"]] == ["toys I just patch", "Here now."]


def test_a_faulty_draft_goes_back_once_and_then_leaves_the_draft_alone(learned, monkeypatch):
    home, entry, _ids = learned
    disc = discuss.start(home, "entry", entry)["discussion"]
    bad = {"entries": [line("a", ["um-ffff"], "Nope")]}
    prompts = model(monkeypatch, drafted("Moved.", **bad), {"entries": [line("a", [entry], "Better")]},
                    drafted("Moved.", **bad), bad)
    assert discuss.say(home, disc, "one")["draft"] == 1
    assert "no such um-ffff" in prompts[1]
    said = discuss.say(home, disc, "two")
    assert said["problem"] and discuss.data(home, disc)["draft"]["n"] == 1


def test_the_outcomes_belong_to_one_draft_and_invented_ones_say_so(learned, monkeypatch):
    home, entry, _ids = learned
    disc = discuss.start(home, "entry", entry)["discussion"]
    told = {"situation": "A toy breaks.", "now": "It rebuilds it.", "then": "It patches it.", "effect": "changes"}
    prompts = model(monkeypatch, drafted("A.", entries=[line("a", [entry], "You patch toys")], order=["a"]),
          {"examples": [{**told, "from": "case-made-up"}, {**told, "effect": "too far"}, {"situation": "half"}], "note": "Toys only."},
          drafted("B.", entries=[line("a", [entry], "You patch most toys")]))
    with pytest.raises(page.PageError, match="no draft"):
        discuss.outcomes(home, disc)
    discuss.say(home, disc, "toys")
    assert [c["kind"] for c in discuss.data(home, disc)["draft"]["cards"]] == ["reword"]  # an order that moves nothing
    got = discuss.outcomes(home, disc)
    assert [(x["source"], x["effect"]) for x in got["examples"]] == [(None, "changes"), (None, "too far")]
    assert discuss.outcomes(home, disc) == got  # kept, not asked for again
    assert discuss.data(home, disc)["outcomes"]["note"] == "Toys only."
    discuss.say(home, disc, "most")
    assert "(too far) A toy breaks." in prompts[2]
    assert discuss.data(home, disc)["outcomes"] is None


def test_the_reply_streams_without_the_draft():
    sent = []
    reply = discuss._Reply(sent.append)
    for bit in ("Two things, ", "then.", "\n===DR", "AFT===\n{\"sec", "ret\": 1}"):
        reply({"ev": "delta", "text": bit})
    assert "".join(e["text"] for e in sent) == "Two things, then.\n"


def test_only_the_person_talks_and_applies(learned, monkeypatch, capsys):
    home, entry, _ids = learned
    disc = discuss.start(home, "entry", entry)["discussion"]
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.setattr(settings, "agent_caller", lambda: True)
    for step in (["start", "--about", "all"], ["say", disc, "--words", "x"], ["apply", disc, "--draft", "1"],
                 ["undo", disc], ["clear", disc]):
        assert cli.main(["user-model", "discuss", *step]) != 0
        assert "Only the person" in capsys.readouterr().err
    assert len((discuss.folder(home) / f"{disc}.jsonl").read_text().splitlines()) == 1


def test_the_command_streams_a_turn(learned, monkeypatch, capsys):
    home, entry, _ids = learned
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    assert cli.main(["user-model", "discuss", "start", "--about", "entry", "--ref", entry, "--json"]) == 0
    disc = json.loads(capsys.readouterr().out)["discussion"]
    model(monkeypatch, drafted("A.", entries=[line("a", [entry], "You patch toys")]))
    assert cli.main(["user-model", "discuss", "say", disc, "--words", "toys", "--stream"]) == 0
    done = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert done["ev"] == "done" and done["text"] == "A." and done["draft"] == 1
    assert cli.main(["user-model", "discuss", "apply", disc, "--draft", "1"]) == 0
    assert standing(home) == ["You patch toys"]
