"""The "You" page: one read and its user-model verbs. (Talking a part of it
through, with a draft, is test_you_talk.py.)"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from self_learn_ui import ledger, you_links, you_view
from self_learn_ui.models import CliRead
from self_learn_ui.runner import FakeRunner, RunResult

import you_fixture
from test_inbox import HX, Reads, _doc, make_client

FINDINGS = Path(__file__).resolve().parents[4] / "docs/specs/self-learn/fixtures/user-findings.json"
TRICKY = '-- don\'t "always"\nask me <b>twice</b>'


@pytest.fixture
def world(tmp_path, monkeypatch):
    state = {"model": you_fixture.user_model()}
    monkeypatch.setattr(ledger, "user_model", lambda home: state["model"])
    monkeypatch.setattr(ledger, "user_findings", lambda home, **kw: json.loads(FINDINGS.read_text())["page"])
    runner = FakeRunner(RunResult(0, stdout=json.dumps(
        {"entry": "um-a101", "standing": "confirmed", "message": "Noted from the verb."})))
    client, runner, ask, _hub = make_client(tmp_path, monkeypatch, Reads(_doc()), runner=runner, enter=True)
    return client, runner, ask, state


ASKED = you_view.part_key(you_fixture.USER_MODEL["unsure"][0]["text"])
QUESTION = f"/you/model/questions?open={ASKED}"
PARAGRAPH = f"/you/model/portrait?open={you_view.part_key(you_fixture.USER_MODEL['portrait']['paragraphs'][0])}"
#: Today's acts, and the page of each.
PAGES = ("/you/model", "/you/model/um-a101", "/you/model/um-d401", PARAGRAPH, QUESTION,
         "/you/model/predictions?case=mo-00000042", "/you/model/changed")


def test_the_pages_read_to_the_person_and_start_nothing(world):
    client, runner, ask, _ = world
    text = client.get("/you/model").text
    nav = text.split('aria-label="Pages">')[1].split("</nav>")[0]
    assert 'href="/you" aria-current="page">You</a>' in nav
    assert "So far that is 214 conversations, read through" in text
    # Principles in order, the higher one winning.
    order = [text.index(b["title"]) for b in you_fixture.PRINCIPLES]
    assert order == sorted(order) and "the one higher up usually wins" in text
    one = client.get("/you/model/um-a101").text
    assert "Except when frost is forecast, because wet leaves freeze." in one
    assert "You picked “Before breakfast”." in one and "You sounded tired." in one
    # A read without the two sides still says how many, and shows the latest.
    # The fixture's moments are in 2026, and a date outside the current year is shown with its year.
    year = "" if datetime.now().year == 2026 else " 2026"
    assert f"7 moments fit this. 3 of them can be shown, from Mon 6 Jul{year} to Tue 4 Aug{year}." in one and f"1 moment goes against it, on Wed 17 Jun{year}." in one
    assert '<svg class="pie"' not in one and "4 of the 8 moments can be shown" in one
    assert "this gives way to" in client.get("/you/model/um-a102").text
    # Nothing nags: no counts of what has not been looked at.
    for page in PAGES:
        for nag in ("unreviewed", "waiting on you", "needs your review", "yours to do"):
            assert nag not in client.get(page).text.lower(), page
    assert runner.calls == [] and ask.command_calls == []


def test_every_act_is_on_its_page(world):
    """What each control does when it is pressed is test_js_you_model.py."""
    client, runner, _ask, state = world
    state["model"]["argued"] = [{"id": "chal-0a1b2c3d", "kind": "entry", "was": "You sand everything twice.",
                                 "now": "You sand once and oil.", "new": "um-a101"}]
    state["model"]["foresight"]["recent"][1]["moment"] = "mo-00000042"
    pages = {at: client.get(at) for at in PAGES}
    assert all(page.status_code == 200 for page in pages.values())
    acts = {at: sorted(set(re.findall(r'hx-post="([^"]+)"', page.text))) for at, page in pages.items()}
    assert acts == {
        "/you/model": ["/you/talk", "/you/talk/start"],
        "/you/model/um-a101": ["/you/belief/um-a101/answer", "/you/talk/start"],
        "/you/model/um-d401": ["/you/belief/um-d401/restore"],
        PARAGRAPH: ["/you/talk/start"],
        QUESTION: ["/you/talk/start", f"/you/unsure/{ASKED}/tell"],
        "/you/model/predictions?case=mo-00000042": ["/you/talk/start"],
        "/you/model/changed": ["/you/argued/chal-0a1b2c3d/back", "/you/argued/chal-0a1b2c3d/fair", "/you/talk/start"],
    }


def test_every_address_has_its_page_and_old_links_are_passed_on(world):
    client, *_ = world
    # Both pages that once held everything pass on the links kept from then, and they are two pages now.
    front, index = client.get("/you"), client.get("/you/model")
    assert front.status_code == index.status_code == 200
    assert json.loads(FINDINGS.read_text())["page"]["open"]["headline"] in front.text and "Everything self-learn has concluded about you</h1>" in index.text
    assert [page.text.count("/static/you-forward.js") for page in (front, index, client.get("/you/model/portrait"))] == [1, 1, 0]
    for at in (you_links.conclusion("um-a101"), *(you_links.part(name) for name in you_links.PARTS)):
        assert client.get(at, follow_redirects=False).status_code == 200, at
    assert all(client.get(at.partition("#")[0]).status_code == 200 for at in you_links.LEGACY.values())
    assert client.get("/you/model/anything-else", follow_redirects=False).status_code == 404


def test_a_belief_brought_together_with_another_is_not_called_disbelieved(world):
    client, _runner, _ask, state = world
    joined = {**state["model"]["dropped"][0], "id": "um-d409", "title": "You water before work.", "lapsed_at": "2026-12-10",
              "dropped_because": "Both say that you water early.", "joined": True, "went_into": {"id": "um-a101", "title": "You would rather water at dawn"}}
    state["model"]["dropped"].insert(0, joined)
    mine, other = (client.get(f"/you/model/{i}").text for i in ("um-d409", "um-d401"))
    assert "brought this together with another conclusion. What came of that is “You would rather water at dawn”." in mine and "Both say that you water early." in mine
    assert "stopped concluding this" not in mine and "stopped concluding this" in other
    assert "Put it back" in mine and "brought this together with another conclusion." in client.get("/you/model/dropped").text


def test_what_beliefs_became_is_named_only_while_it_stands(world):
    client, _runner, _ask, state = world
    state["model"]["dropped"].insert(0, {
        **state["model"]["dropped"][0], "id": "um-d409", "title": "You water before work.", "lapsed_at": "2026-12-10",
        "dropped_because": "Both say that you water early.", "joined": True, "went_into": None})
    for mine in (client.get("/you/model/um-d409").text, client.get("/you/model/dropped").text):
        assert "Self-learn has dropped what came of that since." in mine and "Both say that you water early." in mine
        assert "What came of that is" not in mine


def test_a_settled_line_that_changed_is_shown_with_its_case_and_can_go_back(world):
    client, runner, _ask, state = world
    assert "No changes are waiting for your word" in client.get("/you/model/changed").text
    assert "Waiting for your word" not in client.get("/you/model").text
    state["model"]["argued"] = [
        {"id": "chal-0a1b2c3d", "kind": "entry", "since": "2026-12-01", "was": "You sand everything twice.",
         "now": "You sand once and oil.", "new": "um-a101", "limits": None, "why": "Seven pieces since, one pass each.",
         "argument": "Since spring you stop after one pass.", "for_keeping": "They were all small pieces.",
         "moments": [{"id": "mo-1", "at": "2026-12-09T10:00:00Z", "quote": "one pass is plenty", "situation": "A shelf."}]},
        {"id": "not-an-id", "was": "Never shown."}]
    assert "Waiting for your word" in client.get("/you/model").text
    text = client.get("/you/model/changed").text
    part = text.split('aria-label="The change"')[1].split("</section>")[0]
    for words in ("You sand everything twice.", "You sand once and oil.", "Seven pieces since", "They were all small pieces.",
                  "one pass is plenty"):
        assert words in part
    assert "You still have the last word." in text
    assert "Never shown." not in text
    for word, argv in (("fair", ["user-model", "answer", "chal-0a1b2c3d", "--verdict", "right", "--json"]),
                       ("back", ["user-model", "restore", "chal-0a1b2c3d", "--json"])):
        assert f'/you/argued/chal-0a1b2c3d/{word}' in part
        runner.queue_result(RunResult(0, stdout=json.dumps({"message": "Put back, as you had it. “You sand once” stands too."})))
        waiting, state["model"]["argued"] = state["model"]["argued"], []
        answered = client.post(f"/you/argued/chal-0a1b2c3d/{word}", data={"title": "You sand everything twice."}, headers=HX)
        assert runner.calls[-1] == argv and "HX-Refresh" not in answered.headers
        # What the act did, in the verb's words, about which one; and nothing else waits.
        assert "About “You sand everything twice.”: Put back, as you had it. “You sand once” stands too." in answered.text
        assert "No changes are waiting for your word" in answered.text and "Nothing you settled has been changed" not in answered.text
        state["model"]["argued"] = waiting
    calls = len(runner.calls)
    assert client.post("/you/argued/um-a101/back", headers=HX).status_code == 404 and len(runner.calls) == calls


def test_empty_and_unreadable(world, monkeypatch):
    client, *_ = world
    monkeypatch.setattr(ledger, "user_model", lambda home: {"state": "empty", "portrait": None})
    empty = client.get("/you/model")
    assert empty.status_code == 200
    assert "Self-learn has not read your conversations yet. Self-learn tries every night" in empty.text
    for name in you_links.PARTS:
        assert client.get(you_links.part(name)).status_code == 200, name

    def broken(home):
        raise ledger.ReadFailed("no read named user-model")

    monkeypatch.setattr(ledger, "user_model", broken)
    failed = client.get("/you/model")
    assert failed.status_code == 503
    assert 'role="alert"' in failed.text and '<a href="/you/model">Try again</a>' in failed.text
    # What went wrong is for the log; the page tried again is the one they asked for.
    assert "no read named user-model" not in failed.text and '<a href="/you/model/questions?open=x&amp;y=1">Try again</a>' in client.get("/you/model/questions?open=x&y=1").text


@pytest.mark.parametrize("data", [
    {}, [], "nope", {"state": "ok", "portrait": {"paragraphs": 3}, "reading": [1],
                     "principles": "x", "groups": [None, {"items": "x"}], "talk": [None, 4]},
    {"state": "ok", "future_field": {"anything": True},
     "principles": [{"title": 5}, "x", {"title": "Kept without an id", "id": "not an id; rm -rf",
                                         "moments": "nope", "used": [1], "yields_to": {"a": 1},
                                         "standing": "promoted", "more_moments": "lots"}],
     "groups": [{"label": None, "items": [{"title": "A newer belief", "id": "um-ffff",
                                           "moments": [{"mood": "ecstatic", "quote": "hi", "at": 7}]}]}],
     "unsure": [{"text": "A doubt", "beliefs": "x", "moments": [{}]}],
     "foresight": {"total": "30", "same": 1}, "talk": [{"question": "Q?", "about": "um-zz zz"}]},
])
def test_any_shape_degrades_and_never_fails(world, monkeypatch, data):
    client, *_ = world
    monkeypatch.setattr(ledger, "user_model", lambda home: data)
    page = client.get("/you/model")
    assert page.status_code == 200, page.text[-400:]
    for name in you_links.PARTS:
        assert client.get(you_links.part(name)).status_code == 200, name
    if isinstance(data, dict) and data.get("future_field"):
        assert "Kept without an id" in page.text and "rm -rf" not in page.text
        kept = page.text.split("Kept without an id")[1].split("</li>")[0]
        assert "href" not in kept
        assert "Other things" in page.text and "A newer belief" in client.get("/you/model?open=subject-1").text
        assert "hi" in client.get("/you/model/um-ffff").text
        assert "A doubt" in client.get("/you/model/questions").text
        assert "has not predicted any of your choices yet" in client.get("/you/model/predictions").text


def test_every_string_is_escaped(world):
    client, _, _, state = world
    nasty = "<script>alert(1)</script>"
    first = state["model"]["principles"][0]
    first["title"] = nasty
    first["moments"][0]["quote"] = "<b>bold</b> & \"quoted\""
    state["model"]["portrait"]["paragraphs"] = [nasty]
    state["model"]["talk"][0]["answer"] = nasty
    pages = {at: client.get(at).text for at in ("/you/model", "/you/model/um-a101", "/you/model/portrait", "/you/model/conversations?open=1")}
    for at, text in pages.items():
        assert nasty not in text and "<b>bold</b>" not in text, at
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text, at
    assert "&lt;b&gt;bold&lt;/b&gt; &amp; &#34;quoted&#34;" in pages["/you/model/um-a101"]


def test_belief_verbs_take_text_as_one_argument(world):
    client, runner, *_ = world
    right = client.post("/you/belief/um-a101/answer", data={"verdict": "right"}, headers=HX)
    client.post("/you/belief/um-a101/answer", data={"verdict": "not-me"}, headers=HX)
    client.post("/you/belief/um-a101/answer", data={"words": TRICKY}, headers=HX)
    client.post("/you/belief/um-d401/restore", headers=HX)
    assert runner.calls == [
        ["user-model", "answer", "um-a101", "--verdict", "right", "--json"],
        ["user-model", "answer", "um-a101", "--verdict", "not-me", "--json"],
        ["user-model", "answer", "um-a101", f"--words={TRICKY.strip()}", "--json"],
        ["user-model", "restore", "um-d401", "--json"],
    ]
    # The conclusion is rendered again in place, with the verb's own words.
    assert right.status_code == 200 and "HX-Retarget" not in right.headers
    assert right.text.lstrip().startswith("<section") and you_fixture.PRINCIPLES[0]["title"] in right.text
    assert "Noted from the verb." in right.text


def test_an_act_moves_the_belief_and_offers_undo(world):
    client, runner, _, state = world
    model = state["model"]
    gone = model["principles"].pop(3)
    model["dropped"].insert(0, gone)
    runner.queue_result(RunResult(0, stdout=json.dumps(
        {"entry": "um-a104", "standing": "dropped", "message": "It has stopped believing this."})))
    out = client.post("/you/belief/um-a104/answer",
                      data={"verdict": "not-me", "title": gone["title"]}, headers=HX).text
    assert "It has stopped believing this." in out and gone["title"] in out
    assert 'hx-post="/you/belief/um-a104/restore"' in out and ">Undo</button>" in out
    model["dropped"].pop(0)
    model["principles"].insert(3, gone)
    runner.queue_result(RunResult(0, stdout=json.dumps({"entry": "um-a104", "message": "Back again."})))
    back = client.post("/you/belief/um-a104/restore", headers=HX).text
    assert "Back again." in back and 'data-you-act="not-me"' in back and ">Undo<" not in back


@pytest.mark.parametrize("visible", [True, False])
def test_undo_a_reword_names_exactly_the_wording_the_verb_made(world, visible):
    client, runner, _, state = world
    old, new = state["model"]["principles"][0], "um-c820"
    if visible:
        state["model"]["principles"][0] = {**old, "id": new, "title": "I collect jars."}
    runner.queue_result(RunResult(0, stdout=json.dumps({"entry": new, "standing": "yours"})))
    out = client.post("/you/belief/um-a101/answer", data={"words": "I collect jars", "title": old["title"]}, headers=HX)
    undo = re.search(r'<form hx-post="/you/belief/um-a101/restore".*?</form>', out.text, re.S)
    assert undo and ">Undo</button>" in undo.group(0) and out.text.count("/you/belief/um-a101/restore") == 1
    assert f'name="undo_reword" value="{new}"' in undo.group(0)
    # What is undone is the new wording, so the one that comes back is the one it names.
    assert f'name="title" value="{old["title"]}"' in undo.group(0)
    # Refused, it says so where the Undo stands: the old conclusion is not on the page.
    runner.queue_result(RunResult(1, stderr="Please reload."))
    result = client.post("/you/belief/um-a101/restore", data={"undo_reword": new}, headers=HX)
    assert runner.calls[-1] == ["user-model", "restore", "um-a101", "--undo-reword", new, "--json"]
    assert "Please reload." in result.text and f'id="{result.headers["HX-Retarget"][1:]}"' in out.text


def test_a_refusal_keeps_the_form_and_its_text(world):
    client, runner, *_ = world
    runner.queue_result(RunResult(2, stderr="warming up\nIt is rewriting its notes just now; try again in a minute.\n"))
    out = client.post("/you/belief/um-b206/answer", data={"words": TRICKY}, headers=HX)
    assert out.status_code == 200
    assert out.headers["HX-Retarget"] == "#said-um-b206" and out.headers["HX-Reswap"] == "innerHTML"
    assert "It is rewriting its notes just now; try again in a minute." in out.text
    assert "<textarea" not in out.text and "<form" not in out.text
    # Nothing typed goes to the verb when there is nothing to send.
    calls = len(runner.calls)
    blank = client.post("/you/belief/um-b206/answer", data={"words": "   "}, headers=HX)
    assert blank.headers["HX-Retarget"] == "#said-um-b206" and "Write something first." in blank.text
    assert len(runner.calls) == calls
    assert client.post("/you/belief/rm -rf/answer", data={"verdict": "right"}, headers=HX).status_code == 404
    assert len(runner.calls) == calls


def test_telling_from_the_box_and_from_a_doubt(world):
    client, runner, *_ = world
    runner.queue_result(RunResult(0, stdout=json.dumps({"entry": "um-e502", "message": "Kept, in your words."})))
    told = client.post("/you/talk", data={"words": TRICKY}, headers=HX).text
    assert runner.calls[-1] == ["user-model", "tell", f"--words={TRICKY.strip()}", "--json"]
    assert "Kept, in your words." in told
    assert 'data-draft-done="talk"' in told and "<textarea" not in told
    runner.queue_result(RunResult(1, stderr="That is already what it believes.\n"))
    refused = client.post("/you/talk", data={"words": "again"}, headers=HX)
    assert refused.headers["HX-Retarget"] == "#you-talk-said"
    assert "That is already what it believes." in refused.text and "data-draft-done" not in refused.text
    said = client.post(f"/you/unsure/{ASKED}/tell", data={"words": "-this week", "reads": ASKED[5:]}, headers=HX)
    assert runner.calls[-1] == ["user-model", "tell", "--words=-this week", "--json"]
    assert f'data-draft-done="unsure-{ASKED}"' in said.text and "HX-Retarget" not in said.headers


ONE_ANSWER_CLI = r'''
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write(json.dumps(args) + "\n")
if os.environ.get("FAKE_MODE") == "refuse":
    print("starting", file=sys.stderr)
    print("It has not read any conversations yet.", file=sys.stderr)
    sys.exit(2)
if os.environ.get("FAKE_MODE") == "stream":
    for event in ({"ev": "delta", "text": "From your "}, {"ev": "drafting"},
                  {"ev": "done", "text": "From your harvests.", "moved": True}):
        print(json.dumps(event), flush=True)
    sys.exit(0)
print(json.dumps({"answer": "From your harvests in July."}))
'''


@pytest.mark.parametrize("mode", ["ok", "refuse", "stream"])
def test_the_real_runner_runs_one_command_and_relays_its_answer(tmp_path, mode):
    import asyncio
    import os
    import sys

    from self_learn_ui.ask_runner import RealAskRunner

    script = tmp_path / "fake_self_learn.py"
    script.write_text(ONE_ANSWER_CLI, encoding="utf-8")
    env = {**os.environ, "FAKE_LOG": str(tmp_path / "fake.log"), "FAKE_MODE": mode}
    events: list[dict] = []
    argv = ["user-model", "ask", "--question=-why \"dawn\"?\nreally", "--json"]

    async def go():
        runner = RealAskRunner(home=tmp_path / "home", publish=events.append,
                               argv_prefix=[sys.executable, str(script)], env=env, ask_timeout=30)
        assert await runner.start_command("you-ask", argv, message="why", stream=mode == "stream",
                                          channel="talk" if mode == "stream" else "command") is None
        await asyncio.wait_for(runner._tasks["you-ask"], timeout=15)  # noqa: SLF001
        return runner.summary_view("you-ask")

    view = asyncio.run(go())
    assert json.loads((tmp_path / "fake.log").read_text()) == argv
    assert view["running"] is False and view["message"] == "why"
    if mode == "ok":
        assert view["result"] == {"ev": "done", "text": "From your harvests in July.",
                                  "data": {"answer": "From your harvests in July."}}
    elif mode == "stream":
        # Each line is relayed as it comes, under the conversation's channel.
        assert [e["ev"] for e in events] == ["delta", "drafting", "done", "end"]
        assert view["result"]["moved"] is True and view["drafting"] is True
        assert view["text"] == "From your harvests."
    else:
        assert view["result"]["ev"] == "error"
        assert view["result"]["message"] == "It has not read any conversations yet."
    kind = "talk" if mode == "stream" else "command"
    assert events[-1]["ev"] == "end" and all(e["type"] == kind for e in events)


@pytest.mark.parametrize(("entry", "offered"), [("um-c820", True), (None, False), ("um-a101", False), ("not an id", False)])
def test_no_undo_without_a_new_wording(world, entry, offered):
    client, runner, *_ = world
    runner.queue_result(RunResult(0, stdout=json.dumps({"entry": entry, "standing": "yours", "message": "Wording saved."})))
    out = client.post("/you/belief/um-a101/answer", data={"words": "I collect jars"}, headers=HX)
    assert out.status_code == 200 and "Wording saved." in out.text
    assert (">Undo</button>" in out.text) is offered and ("/you/belief/um-a101/restore" in out.text) is offered


@pytest.mark.parametrize("wording", ["um-c820-extra", "", "um-a101"])
def test_invalid_undo_wording_never_reaches_the_verb(world, wording):
    client, runner, *_ = world
    before = list(runner.calls)
    out = client.post("/you/belief/um-a101/restore", data={"undo_reword": wording}, headers=HX)
    assert out.status_code == 400 and "Unknown wording." in out.text
    assert runner.calls == before
    client.post("/you/belief/um-a101/restore", data={"undo_reword": "um-c820"}, headers=HX)
    assert runner.calls == [*before, ["user-model", "restore", "um-a101", "--undo-reword", "um-c820", "--json"]]


def test_the_findings_read_is_asked_for_by_view(tmp_path, monkeypatch):
    example = json.loads((Path(__file__).resolve().parents[4] / "docs/specs/self-learn/fixtures/user-findings.json").read_text())
    asked = []

    def read(home, name, args=None):
        asked.append((name, args))
        return CliRead(data=example.get(args["view"]))

    monkeypatch.setattr(ledger, "_read", read)
    assert ledger.user_findings(tmp_path)["open"]["id"] == "find-7c1e0a42"
    ledger.user_findings(tmp_path, open_id="find-22bb33cc")
    assert ledger.user_findings(tmp_path, view="earlier", before="x")["rows"][0]["state"] == "settled"
    assert asked == [("user-findings", {"view": "page"}), ("user-findings", {"view": "page", "open": "find-22bb33cc"}),
                     ("user-findings", {"view": "earlier", "before": "x"})]
    monkeypatch.setattr(ledger, "_read", lambda *a, **k: CliRead(data={"findings": []}))
    with pytest.raises(ledger.ReadFailed):
        ledger.user_findings(tmp_path)
