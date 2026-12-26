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

from self_learn_ui import ledger, routes, you_talk_view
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
    page = client.get("/you/model").text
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


FINDING = "find-7c1e0a42"


def test_a_finding_opens_its_conversation_where_it_stands(world):
    client, runner, ask, state = world
    ask.hold = True
    state["talk"]["about"] = {"kind": "finding", "ref": FINDING, "text": "The steward kept going."}
    start = {"about": "finding", "ref": FINDING, "stay": "1"}
    opened = client.post("/you/talk/start?view=panel", data={**start, "words": "-is that so?"}, headers=HX)
    assert runner.calls[-1] == ["user-model", "discuss", "start", "--about", "finding", f"--ref={FINDING}", "--json"]
    assert opened.status_code == 200 and "HX-Redirect" not in opened.headers
    assert opened.headers["X-Self-Learn-Talk"] == DISC
    assert ask.command_calls[-1][1][-2:] == ["--words=-is that so?", "--stream"]
    # The answer is the conversation itself, not a page around it.
    for name in ("log", "draft", "outcomes"):
        assert f'data-talk-region="{name}"' in opened.text
    assert "<html" not in opened.text and "-is that so?" in opened.text
    # Refused words are still theirs, and the page now knows the conversation.
    refused = client.post("/you/talk/start?view=panel", data={**start, "words": "more"}, headers=HX)
    assert refused.status_code == 409 and refused.headers["X-Self-Learn-Talk"] == DISC
    assert refused.text == "Self-learn is still answering. Send this when the answer is in."
    runner.queue_result(RunResult(1, stderr="That finding is not there.\n"))
    gone = client.post("/you/talk/start?view=panel", data=start, headers=HX)
    assert gone.status_code == 409 and gone.text == "That finding is not there." and "HX-Retarget" not in gone.headers
    assert "X-Self-Learn-Talk" not in gone.headers
    calls = len(runner.calls)
    for ref in ("find-7C1E0A42", "find-7c1e0a4", "um-a101", "--about=all"):
        assert client.post("/you/talk/start", data={**start, "ref": ref}, headers=HX).status_code == 400
    assert len(runner.calls) == calls
    # On its own page it leads back to the finding.
    page = client.get(f"/you/talk/{DISC}").text
    assert "About this finding" in page
    assert _ways_back(page) == [f"/you/findings/{FINDING}"] * 2


def _ways_back(page: str) -> list[str]:
    """Where "Your page" and "See it on your page" lead."""
    return [page.split(before)[1].split('"')[0] for before in ('<p class="talk-back"><a href="', 'class="talk-about-link" href="')]


@pytest.mark.parametrize(("about", "there"), [
    ({"kind": "entry", "ref": PRINCIPLE["id"]}, f"/you/model/{PRINCIPLE['id']}"), ({"kind": "portrait", "ref": "1"}, "/you/model/portrait"),
    ({"kind": "unsure", "ref": "0"}, "/you/model/questions"), ({"kind": "guess", "ref": "mo-00000042"}, "/you/model/predictions"),
    ({"kind": "all"}, "/you/model/portrait")])
def test_a_conversation_leads_back_to_what_it_is_about(world, about, there):
    client, _runner, _ask, state = world
    state["talk"]["about"] = {**about, "text": "x"}
    assert _ways_back(client.get(f"/you/talk/{DISC}").text) == ["/you/model", there]
    assert client.get(there, follow_redirects=False).status_code == 302


REWRITTEN = "Self-learn has rewritten this finding since you opened it. Look at it as it is now before you send this."


@pytest.mark.parametrize("step", ["start", "say"])
def test_words_written_under_one_version_are_not_sent_to_the_next(world, monkeypatch, step):
    client, runner, ask, state = world
    ask.hold = True
    state["talk"]["about"] = {"kind": "finding", "ref": FINDING, "text": "x"}
    asked, now = [], {"version": 2}

    def findings(home, *, open_id=None, **_):
        asked.append(open_id)
        if isinstance(now["version"], Exception):
            raise now["version"]
        return {"state": "ok", "open": now["version"] and {"id": open_id, "version": now["version"]}}

    monkeypatch.setattr(ledger, "user_findings", findings)
    path = "/you/talk/start?view=panel" if step == "start" else f"/you/talk/{DISC}/say?view=panel"
    data = {"about": "finding", "ref": FINDING, "stay": "1", "words": "I see"} if step == "start" else {"words": "I see"}

    def send(**more) -> int:
        """The answer; and where it was taken, the turn is over again."""
        answer = client.post(path, data={**data, **more}, headers=HX)
        if answer.status_code == 200:
            assert ask.command_calls[-1][1][-2:] == ["--words=I see", "--stream"]
            client.portal.call(ask.stop, f"talk:{DISC}")
            client.portal.call(ask.wait, f"talk:{DISC}")
        else:
            assert answer.text == REWRITTEN
        return answer.status_code

    assert send(version="1") == 409 and asked == [FINDING]
    assert ask.command_calls == [] and runner.calls == []
    assert send(version="2") == 200
    # Nobody said which, or nobody can tell which it is now: as before.
    asked.clear()
    assert send() == 200 and asked == []
    for now["version"] in (None, ledger.ReadFailed("no read named user-findings")):
        assert send(version="1") == 200
    # Only a finding has versions.
    now["version"] = 2
    asked.clear()
    state["talk"]["about"] = {"kind": "entry", "ref": PRINCIPLE["id"], "text": "x"}
    if step == "start":
        data.update(about="entry", ref=PRINCIPLE["id"])
    assert send(version="1") == 200 and asked == []


@pytest.mark.parametrize(("stay", "words"), [("1", "I see"), ("1", None), (None, "I see"), (None, None)])
@pytest.mark.parametrize("when", ["before", "while it opens"])
def test_a_start_under_an_older_version_is_refused(world, monkeypatch, stay, words, when):
    """Also when the finding is rewritten between the look at it and the
    opening, which is what the conversation is then about."""
    client, runner, ask, state = world
    now = {"version": 5 if when == "before" else 4}
    monkeypatch.setattr(ledger, "user_findings", lambda home, *, open_id=None, **_: {"open": {"id": open_id, "version": now["version"]}})
    real = runner.run

    async def opens(argv):
        now["version"] = 5
        state["talk"].update(about={"kind": "finding", "ref": FINDING, "text": "x"}, version=5)
        return await real(argv)

    monkeypatch.setattr(runner, "run", opens)
    data = {"about": "finding", "ref": FINDING, "version": "4", "at": "#here", **({"stay": stay} if stay else {}),
            **({"words": words} if words else {})}
    answer = client.post("/you/talk/start?view=panel", data=data, headers=HX)
    assert answer.status_code == 409 and REWRITTEN in answer.text and ask.command_calls == []
    assert "HX-Redirect" not in answer.headers
    assert (answer.headers.get("HX-Retarget") == "#here") is (stay is None)
    assert (answer.headers.get("X-Self-Learn-Talk") == DISC) is (stay == "1" and when != "before")
    assert len(runner.calls) == (when != "before")
    # Under the version it now has, it goes.
    went = client.post("/you/talk/start?view=panel", data={**data, "version": "5"}, headers=HX)
    assert went.status_code == 200 and len(ask.command_calls) == bool(words)


def test_first_words_wait_when_nobody_can_tell_what_was_opened(world, monkeypatch):
    client, _runner, ask, _state = world
    monkeypatch.setattr(ledger, "user_findings", lambda home, *, open_id=None, **_: {"open": {"id": open_id, "version": 4}})
    monkeypatch.setattr(ledger, "user_discussion", lambda home, disc: (_ for _ in ()).throw(ledger.ReadFailed("busy")))
    answer = client.post("/you/talk/start?view=panel", headers=HX, data={
        "about": "finding", "ref": FINDING, "stay": "1", "version": "4", "words": "I see"})
    assert answer.status_code == 409 and "could not read" in answer.text and ask.command_calls == []
    assert answer.headers["X-Self-Learn-Talk"] == DISC


@pytest.mark.parametrize("ref", [17, None, ["find-7c1e0a42"]])
def test_a_conversation_about_something_that_is_not_text_takes_words(world, ref):
    client, _runner, ask, state = world
    state["talk"]["about"] = {"kind": "finding", "ref": ref, "text": "x"}
    assert client.post(f"/you/talk/{DISC}/say", data={"words": "a", "version": "4"}, headers=HX).status_code == 200
    assert len(ask.command_calls) == 1


def test_only_want_of_room_refuses_a_prediction(world, monkeypatch):
    """409 is what the page sends again for; that nothing could be read is not that."""
    client, _runner, ask, _state = world
    for said, status in (("busy", 503), ("no longer there", 404)):
        monkeypatch.setattr(ledger, "user_discussion", lambda home, disc, said=said: (_ for _ in ()).throw(ledger.ReadFailed(said)))
        assert client.post(f"/you/talk/{DISC}/outcomes", data={"draft": 3}, headers=HX).status_code == status
    assert ask.command_calls == []


def test_a_prediction_without_room_is_never_called_done(world, monkeypatch):
    client, _runner, ask, state = world
    state["talk"]["outcomes"] = None
    monkeypatch.setattr(ask, "refusal", lambda key: "busy")
    seen = client.post(f"/you/talk/{DISC}/outcomes", data={"draft": 3}, headers=HX)
    assert seen.status_code == 200 and 'data-state="waiting"' in seen.text
    reads = []

    def once(home, disc):
        reads.append(disc)
        if len(reads) > 1:
            raise ledger.ReadFailed("busy")
        return state["talk"]

    monkeypatch.setattr(ledger, "user_discussion", once)
    unseen = client.post(f"/you/talk/{DISC}/outcomes", data={"draft": 3}, headers=HX)
    assert unseen.status_code == 409 and ask.command_calls == []
    assert unseen.text == "Two other answers are being written elsewhere just now."


def test_a_start_that_cannot_be_used_starts_nothing(world):
    client, runner, ask, _state = world
    start = {"about": "finding", "ref": FINDING, "stay": "1"}
    long = client.post("/you/talk/start?view=panel", data={**start, "words": "x" * 4001}, headers=HX)
    assert long.status_code == 409 and "4,000 characters" in long.text and runner.calls == []
    for said in ("not json", "[]", "{}", '{"discussion": 7}', '{"discussion": "disc-1 --all"}', '{"discussion": "<i>x</i>"}'):
        runner.queue_result(RunResult(0, stdout=said))
        answer = client.post("/you/talk/start?view=panel", data={**start, "words": "hello"}, headers=HX)
        assert answer.status_code == 409 and answer.text == "Self-learn could not open this conversation.", said
        assert "X-Self-Learn-Talk" not in answer.headers
    assert ask.command_calls == []


def test_a_refusal_is_a_sentence_and_never_markup(world):
    client, runner, *_ = world
    for step, data in (("start", {"about": "finding", "ref": FINDING, "stay": "1"}), (f"{DISC}/say", {"words": " "})):
        runner.queue_result(RunResult(1, stderr="Refused <i>mock</i>\n"))
        answer = client.post(f"/you/talk/{step}?view=panel", data=data, headers=HX)
        assert answer.status_code == 409 and answer.headers["content-type"].startswith("text/plain"), step
    assert client.post("/you/talk/start", data={"about": "all"}, headers=HX).text.count("<i>") == 0


def test_an_act_that_was_taken_is_told_apart_from_one_refused(world, monkeypatch):
    client, runner, ask, _state = world
    ask.hold = True

    def broken(home, disc):
        raise ledger.ReadFailed("busy")

    monkeypatch.setattr(ledger, "user_discussion", broken)
    said = client.post("/you/talk/start?view=panel", data={"about": "finding", "ref": FINDING, "stay": "1", "words": "a"}, headers=HX)
    assert said.status_code == 202 and said.headers["X-Self-Learn-Talk"] == DISC and "has your message" in said.text
    applied = client.post(f"/you/talk/{DISC}/apply", data={"draft": 3}, headers=HX)
    assert applied.status_code == 202 and applied.text.startswith("That is done")
    runner.queue_result(RunResult(1, stderr="The draft has moved on.\n"))
    refused = client.post(f"/you/talk/{DISC}/apply", data={"draft": 3}, headers=HX)
    assert refused.status_code == 409 and refused.text == "The draft has moved on."
    assert client.get(f"/you/talk/{DISC}/parts").status_code == 503


def test_the_other_kinds_still_go_to_the_conversation(world):
    client, *_ = world
    for data in ({"about": "entry", "ref": "um-a101"}, {"about": "all"}, {"about": "finding", "ref": FINDING}):
        went = client.post("/you/talk/start", data=data, headers=HX)
        assert went.headers["HX-Redirect"] == f"/you/talk/{DISC}", data


def test_every_step_can_be_answered_for_a_panel(world, monkeypatch):
    client, _runner, _ask, _state = world
    shown = []
    real = routes._render
    monkeypatch.setattr(routes, "_render", lambda request, name, ctx, **kw: shown.append(name) or real(request, name, ctx, **kw))
    steps = [("GET", "parts", None), ("POST", "say", {"words": "x"}), ("POST", "retry", None), ("POST", "stop", None),
             ("POST", "outcomes", {"draft": 3}), ("POST", "apply", {"draft": 3}), ("POST", "clear", None), ("POST", "undo", None)]
    for query, part in (("", "partials/you_talk_parts.html"), ("?view=panel", "partials/you_panel_parts.html")):
        for method, step, data in steps:
            shown.clear()
            answer = client.request(method, f"/you/talk/{DISC}/{step}{query}", data=data, headers=HX)
            assert answer.status_code == 200 and shown == [part], (step, query)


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
    # The page is told that it was stopped, and may ask for it again.
    assert 'data-state="aside"' in said.text
    # While it answers, another message is refused and nothing starts.
    again = client.post(f"/you/talk/{DISC}/say", data={"words": "wait"}, headers=HX)
    assert again.status_code == 409 and "still answering" in again.text
    assert sum(1 for k, _ in ask.command_calls if k == f"talk:{DISC}") == 1
    client.portal.call(ask.stop, "elsewhere")
    client.portal.call(ask.wait, "elsewhere")
    before = len(ask.command_calls)
    again = client.post(f"/you/talk/{DISC}/outcomes", data={"draft": 4}, headers=HX)
    assert 'data-state="running"' in again.text and len(ask.command_calls) == before + 1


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
    assert 'data-talk-post="undo"' in text and 'href="/you/model" class="talk-back-link"' in text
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
    assert '<a href="/you/model">Back to your page</a>' in page.text
    assert client.get("/you/talk/disc-nothex!").status_code == 404


def test_an_order_change_names_only_what_moved():
    before = [{"title": t} for t in "ABCDE"]
    after = [{"title": t} for t in ("A", "D", "B", "C", "N", "E")]
    assert [(m["title"], m["from"], m["to"]) for m in you_talk_view.moves(before, after)] == [
        ("D", 4, 2), ("N", None, 5)]


def test_conversation_remembers_why_undo_left_the_order_alone(world):
    client, runner, _ask, state = world
    message = "Self-learn kept the later order because the perspectives moved again after this draft."
    state["talk"]["said"].extend([
        {"who": "applied", "text": "Applied"},
        {"who": "undone", "text": message},
    ])
    runner.queue_result(RunResult(0, stdout=json.dumps({"message": message})))
    reply = client.post(f"/you/talk/{DISC}/undo", headers=HX).text
    assert message in reply
    reopened = client.get(f"/you/talk/{DISC}").text
    assert "You applied the draft" in reopened
    assert message in reopened and "You undid it" not in reopened
