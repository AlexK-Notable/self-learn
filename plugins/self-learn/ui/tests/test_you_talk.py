"""Talking a part of the "You" page through (``/you/talk/<disc-…>``, S-254):
opening from every part of the page, the reply and the prediction in the
background, the draft as before and after, and apply / undo. Everything
here is invented."""

from __future__ import annotations

import copy
import html
import json
import re

import pytest

from self_learn_ui import ledger, you_talk_view
from self_learn_ui.runner import FakeRunner, RunResult

import you_fixture
from test_inbox import HX, Reads, _doc, make_client

DISC = "disc-0a1b2c3d"
PRINCIPLE = you_fixture.PRINCIPLES[0]
ORDER_BEFORE = [{"title": t} for t in ("Small and certain", "Check the real thing", "Plain words", "Decide and say so")]

DISCUSSION = {
    "id": DISC,
    "about": {"kind": "entry", "ref": PRINCIPLE["id"], "text": PRINCIPLE["title"]},
    "started": "2026-12-14T21:00:00Z",
    "said": [
        {"at": "2026-12-14T21:01:00Z", "who": "you", "text": "This is two things.\n\nOne is about bugs.", "problem": None},
        {"at": "2026-12-14T21:01:20Z", "who": "agent", "text": "Then let me hold them apart.", "problem": None},
    ],
    "draft": {"n": 3, "summary": "It would hold this as two things.", "fits": True, "cards": [
        {"kind": "split", "before": [{"id": PRINCIPLE["id"], "title": PRINCIPLE["title"], "because": "b", "limits": None}],
         "after": [{"title": "You want the narrow fix for a known bug.", "because": "From the reviews.", "limits": None,
                    "principle": True, "moments": 2},
                   {"title": "You want the cause found when a fix keeps coming back.", "because": "From the parser.",
                    "limits": "Except late at night.", "principle": True, "moments": 1}]},
        {"kind": "order", "before": ORDER_BEFORE,
         "after": [ORDER_BEFORE[0], ORDER_BEFORE[3], ORDER_BEFORE[1], ORDER_BEFORE[2]]},
    ]},
    "outcomes": {"note": "Mostly the same.", "examples": [
        {"source": None, "date": None, "situation": "A typo in your own notes.", "now": "Fix it.",
         "then": "Fix it.", "effect": "same"},
        {"source": "case-1a2b3c4d", "date": "2026-12-10", "situation": "A failing nightly check.",
         "now": "Patch it again.", "then": "Look for the cause first.", "effect": "changes"},
        {"source": None, "date": None, "situation": "Someone else's project at night.", "now": "Leave a note.",
         "then": "Rewrite their module.", "effect": "too far"},
    ]},
    "can_undo": False,
}


@pytest.fixture
def world(tmp_path, monkeypatch):
    state = {"talk": copy.deepcopy(DISCUSSION), "model": you_fixture.user_model()}
    monkeypatch.setattr(ledger, "user_discussion", lambda home, disc: state["talk"])
    monkeypatch.setattr(ledger, "user_model", lambda home: state["model"])
    runner = FakeRunner(RunResult(0, stdout=json.dumps({"discussion": DISC, "resumed": False})))
    client, runner, ask, _hub = make_client(tmp_path, monkeypatch, Reads(_doc()), runner=runner, enter=True)
    return client, runner, ask, state


def test_every_part_of_the_page_opens_a_conversation(world):
    client, runner, ask, state = world
    model = state["model"]
    model["foresight"]["recent"][1]["moment"] = "mo-00000042"
    model["discussions"] = [
        {"id": "disc-11111111", "about": {"kind": "portrait", "ref": "1", "text": "x"}, "at": "2026-12-15T10:00:00Z", "state": "talk"},
        {"id": DISC, "about": {"kind": "entry", "ref": PRINCIPLE["id"], "text": PRINCIPLE["title"]},
         "at": "2026-12-14T21:00:00Z", "state": "draft"},
    ]
    page = client.get("/you").text
    # One way in from each part, each carrying what it is about.
    opens = [json.loads(html.unescape(v)) for v in re.findall(r"hx-vals='([^']*)'", page)]
    pairs = {(o["about"], o.get("ref")) for o in opens}
    assert {("entry", "um-a102"), ("portrait", "2"), ("unsure", "0"), ("guess", "mo-00000042"), ("all", None)} <= pairs
    assert len([o for o in opens if o["about"] == "portrait"]) == len(model["portrait"]["paragraphs"])
    assert '"about": "all"' in page and "Ask it about this" not in page
    # An open conversation is picked up, not started again; the unfinished draft is listed first.
    belief = page.split('id="belief-um-a101"')[1].split('id="said-um-a101"')[0]
    assert "Back to your conversation" in belief
    recent = page.split('class="talk-recent-list"')[1].split("</ul>")[0]
    assert recent.index(f"/you/talk/{DISC}") < recent.index("/you/talk/disc-11111111")
    assert "Changes not applied yet" in recent

    opened = client.post("/you/talk/start", data={"about": "portrait", "ref": "2", "at": "#portrait-said"}, headers=HX)
    assert runner.calls[-1] == ["user-model", "discuss", "start", "--about", "portrait", "--ref=2", "--json"]
    assert opened.headers["HX-Redirect"] == f"/you/talk/{DISC}"
    client.post("/you/talk/start", data={"about": "all", "words": "-why so careful?"}, headers=HX)
    assert runner.calls[-1] == ["user-model", "discuss", "start", "--about", "all", "--json"]
    # Words from the box are the first message, one argument, in the background.
    assert ask.command_calls[-1] == (f"talk:{DISC}", ["user-model", "discuss", "say", DISC,
                                                       "--words=-why so careful?", "--stream"])
    calls = len(runner.calls)
    for bad in ({"about": "entry", "ref": "--about=all"}, {"about": "guess", "ref": "um-a101"},
                {"about": "portrait"}, {"about": "everything"}):
        assert client.post("/you/talk/start", data=bad, headers=HX).status_code == 400
    assert len(runner.calls) == calls
    runner.queue_result(RunResult(1, stderr="That part of the page has changed. Reload it.\n"))
    refused = client.post("/you/talk/start", data={"about": "unsure", "ref": "0", "at": "#unsure-1-said"}, headers=HX)
    assert refused.headers["HX-Retarget"] == "#unsure-1-said" and "That part of the page has changed" in refused.text


def test_the_conversation_shows_its_draft_and_what_it_would_do(world):
    client, *_ = world
    text = client.get(f"/you/talk/{DISC}").text
    assert PRINCIPLE["title"] in text and "This is two things." in text and "Then let me hold them apart." in text
    assert text.count("Nothing here changes anything until you apply it.") == 1
    # The split becomes two, numbered; the order shows only what moved.
    split = text.split("change-card draft-split")[1].split("</li>\n<li")[0]
    assert "Split into two" in split and split.count('class="draft-n"') == 2
    order = text.split("change-card draft-order")[1].split("</ol>")[0]
    assert "Moves up from 4th to 2nd" in order and order.count("<li>") == 1
    # Too far first; a made-up example says so; a real one carries its day.
    outcomes = text.split('id="talk-outcomes"')[1]
    assert outcomes.index("Goes too far") < outcomes.index("Would change") < outcomes.index("Stays the same")
    assert outcomes.count("A made-up example") == 2 and "From Thu 10 Dec" in outcomes
    assert 'data-state="ready"' in outcomes and outcomes.count("data-take") == 3
    assert 'data-talk-post="apply" data-draft-n="3"' in text


def test_the_reply_and_the_prediction_share_the_two_turns(world):
    client, runner, ask, state = world
    ask.hold = True
    state["talk"]["outcomes"] = None
    # A draft without its effects: the page sees "pending" and asks once.
    assert 'data-state="pending"' in client.get(f"/you/talk/{DISC}/parts").text
    out = client.post(f"/you/talk/{DISC}/outcomes", data={"draft": 3}, headers=HX).text
    assert ask.command_calls == [(f"outcomes:{DISC}", ["user-model", "discuss", "outcomes", DISC, "--json"])]
    assert 'data-state="running"' in out
    # The draft moves on: the running prediction is for an older one, so it
    # is not shown as this draft's, and asking again replaces it.
    state["talk"]["draft"]["n"] = 4
    assert 'data-state="pending"' in client.get(f"/you/talk/{DISC}/parts").text
    client.post(f"/you/talk/{DISC}/outcomes", data={"draft": 4}, headers=HX)
    assert ask.stops == [f"outcomes:{DISC}"] and len(ask.command_calls) == 2
    # Another turn elsewhere fills the second place: the reply still goes,
    # and this conversation's prediction gives way to it.
    assert ask.refusal("elsewhere") is None
    client.portal.call(ask.start_command, "elsewhere", ["x"])
    said = client.post(f"/you/talk/{DISC}/say", data={"words": "And another thing"}, headers=HX)
    assert said.status_code == 200 and ask.command_calls[-1][0] == f"talk:{DISC}"
    assert ask.stops[-1] == f"outcomes:{DISC}" and runner.calls == []
    assert "And another thing" in said.text and "data-running" in said.text
    # While it answers, another message is refused and nothing starts.
    again = client.post(f"/you/talk/{DISC}/say", data={"words": "wait"}, headers=HX)
    assert again.status_code == 409 and "still answering" in again.text
    assert sum(1 for k, _ in ask.command_calls if k == f"talk:{DISC}") == 1


def test_a_reply_that_never_came_is_sent_again_word_for_word(world):
    client, _runner, ask, state = world
    state["talk"]["said"].append({"at": "2026-12-14T21:05:00Z", "who": "you", "text": "--and twice", "problem": None})
    page = client.get(f"/you/talk/{DISC}").text
    assert "No reply came to this." in page and "data-talk-retry" in page and "--and twice" in page
    client.post(f"/you/talk/{DISC}/retry", headers=HX)
    assert ask.command_calls[-1] == (f"talk:{DISC}", ["user-model", "discuss", "say", DISC,
                                                       "--words=--and twice", "--stream"])


def test_apply_takes_the_draft_on_screen_and_offers_undo(world):
    client, runner, _ask, state = world
    runner.queue_result(RunResult(1, stderr="The draft has moved on since then. Look at it again before you apply it.\n"))
    refused = client.post(f"/you/talk/{DISC}/apply", data={"draft": 2}, headers=HX).text
    assert runner.calls[-1] == ["user-model", "discuss", "apply", DISC, "--draft=2", "--json"]
    assert "The draft has moved on since then." in refused and 'data-draft-n="3"' in refused
    runner.queue_result(RunResult(0, stdout=json.dumps({"message": "Applied. The agents go by this from now on."})))
    applied_talk = copy.deepcopy(state["talk"])
    applied_talk.update(draft=None, outcomes=None, can_undo=True, applied=[
        {"kind": "reword", "before": [], "after": [{"title": "You sand twice, then oil."}]}])
    applied = client.post(f"/you/talk/{DISC}/apply", data={"draft": 3}, headers=HX)
    state["talk"] = applied_talk
    text = applied.text
    assert runner.calls[-1][-2] == "--draft=3"
    assert "Applied. The agents go by this from now on." in text and "What it holds now" in text
    assert "You want the cause found when a fix keeps coming back." in text
    assert 'data-talk-post="undo"' in text and 'href="/you"' in text
    reloaded = client.get(f"/you/talk/{DISC}").text
    assert "What you applied from this conversation is in use." in reloaded and "Undo it" in reloaded
    assert "You sand twice, then oil." in reloaded
    runner.queue_result(RunResult(0, stdout=json.dumps({"message": "Undone. It is as it was before."})))
    client.post(f"/you/talk/{DISC}/undo", headers=HX)
    assert runner.calls[-1] == ["user-model", "discuss", "undo", DISC, "--json"]


def test_a_conversation_that_is_not_there(world, monkeypatch):
    client, *_ = world

    def gone(home, disc):
        raise ledger.ReadFailed("That conversation is no longer there.")

    monkeypatch.setattr(ledger, "user_discussion", gone)
    page = client.get(f"/you/talk/{DISC}")
    assert page.status_code == 404 and "This conversation isn’t there any more." in page.text
    assert '<a href="/you">Back to your page</a>' in page.text
    assert client.get("/you/talk/disc-nothex!").status_code == 404


def test_an_order_change_names_only_what_moved():
    before = [{"title": t} for t in "ABCDE"]
    after = [{"title": t} for t in ("A", "D", "B", "C", "N", "E")]
    assert [(m["title"], m["from"], m["to"]) for m in you_talk_view.moves(before, after)] == [
        ("D", 4, 2), ("N", None, 5)]
