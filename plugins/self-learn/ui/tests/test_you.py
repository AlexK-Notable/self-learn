"""The "You" page: one read and its user-model verbs. (Talking a part of it
through, with a draft, is test_you_talk.py.)"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from self_learn_ui import ledger, you_links, you_view
from self_learn_ui.models import CliRead
from self_learn_ui.runner import FakeRunner, RunResult

import you_fixture
from test_inbox import HX, Reads, _doc, make_client

TRICKY = '-- don\'t "always"\nask me <b>twice</b>'


@pytest.fixture
def world(tmp_path, monkeypatch):
    state = {"model": you_fixture.user_model()}
    monkeypatch.setattr(ledger, "user_model", lambda home: state["model"])
    runner = FakeRunner(RunResult(0, stdout=json.dumps(
        {"entry": "um-a101", "standing": "confirmed", "message": "Noted from the verb."})))
    client, runner, ask, _hub = make_client(tmp_path, monkeypatch, Reads(_doc()), runner=runner, enter=True)
    return client, runner, ask, state


def test_page_reads_as_a_letter_and_starts_nothing(world):
    client, runner, ask, _ = world
    page = client.get("/you/model")
    assert page.status_code == 200
    text = page.text
    nav = text.split('aria-label="Pages">')[1].split("</nav>")[0]
    assert 'href="/you" aria-current="page">You</a>' in nav
    assert "You build things carefully and alone" in text
    assert "From 214 conversations you have had with coding agents, read through" in text
    # Principles in order, each with its limits visible on the closed summary.
    order = [text.index(b["title"]) for b in you_fixture.PRINCIPLES]
    assert order == sorted(order)
    summary = text.split('id="belief-um-a101"')[1].split("</summary>")[0]
    assert "Except when the narrow fix would only hide the real fault." in summary
    assert "You picked “Keep them separate”." in text
    assert "You sounded tired." in text and "You were joking." in text and "You were warm about it." in text
    assert "Times you did the opposite" in text and "What usually wins over it" in text
    assert 'hx-get="/inbox/case/case-1a2b3c4d"' in text
    assert "Before learning from your last 30 decisions, it guessed 22 of them right, 5 partly, and got 3 wrong." in text
    # Misses first.
    assert text.index("It got this one wrong") < text.index("It got this partly right") < text.index("It got this right")
    assert '<details class="you-fold" id="told-fold">' in text and '<details class="you-fold" id="dropped-fold">' in text
    # Nothing nags: no counts of what has not been looked at.
    for nag in ("unreviewed", "waiting on you", "needs your review", "yours to do"):
        assert nag not in text.lower()
    assert runner.calls == [] and ask.command_calls == []


def test_the_page_has_its_own_address_and_every_act_on_it_works(world):
    client, runner, _ask, state = world
    state["model"]["argued"] = [{"id": "chal-0a1b2c3d", "kind": "entry", "was": "You sand everything twice.",
                                 "now": "You sand once and oil.", "new": "um-a101"}]
    page = client.get("/you/model")
    assert page.status_code == 200 and "You build things carefully and alone" in page.text
    # The first address shows the same page, but for the script that passes its old links on.
    first = client.get("/you").text
    assert first.count("/static/you-forward.js") == 1 and "you-forward" not in page.text
    assert re.sub(r"<script defer src=\"/static/you-forward.js\".*?</script>", "", first, flags=re.S) == page.text
    runner._default = RunResult(0, stdout=json.dumps({"discussion": "disc-0a1b2c3d", "message": "Done."}))
    acts = sorted(set(re.findall(r'hx-post="([^"]+)"', page.text)))
    assert {a.split("/")[2] for a in acts} == {"argued", "belief", "talk", "unsure"} and len(acts) > 10
    for act in acts:
        calls = len(runner.calls)
        data = {"about": "all"} if act == "/you/talk/start" else {"words": "In my words"}
        assert client.post(act, data=data, headers=HX).status_code == 200, act
        assert len(runner.calls) == calls + 1, act


def test_every_address_leads_to_its_part_of_the_page(world):
    client, _runner, _ask, state = world
    state["model"]["argued"] = [{"id": "chal-0a1b2c3d", "was": "You sand everything twice.", "now": "You sand once."}]
    page = client.get("/you/model").text
    assert you_links.conclusion("um-a101") == "/you/model/um-a101"
    went = client.get("/you/model/um-a101", follow_redirects=False)
    assert went.status_code == 302 and went.headers["location"] == "/you/model#belief-um-a101"
    for name in you_links.PARTS:
        there = client.get(you_links.part(name), follow_redirects=False).headers["location"]
        anchor = there.removeprefix("/you/model#")
        assert there != anchor and f'id="{anchor}"' in page, name
    assert client.get("/you/model/anything-else", follow_redirects=False).status_code == 404


def test_a_belief_brought_together_with_another_is_not_called_disbelieved(world):
    client, _runner, _ask, state = world
    joined = {**state["model"]["dropped"][0], "id": "um-d409", "title": "You like small patches.", "lapsed_at": "2026-12-10",
              "dropped_because": "Both say that you want changes small.", "joined": True, "went_into": {"id": "um-a101", "title": "You would rather a change be small"}}
    state["model"]["dropped"].insert(0, joined)
    text = client.get("/you/model").text
    mine, other = text.split('id="belief-um-d409"')[1].split('id="belief-um-d401"')
    assert "it brought this together with another belief. What came of that is “You would rather a change be small”." in mine and "Both say that you want changes small." in mine
    assert "It stopped believing this" not in mine and "It stopped believing this" in other
    assert "What it no longer believes" not in text and "Put it back" in mine


def test_what_beliefs_became_is_named_only_while_it_stands(world):
    client, _runner, _ask, state = world
    state["model"]["dropped"].insert(0, {
        **state["model"]["dropped"][0], "id": "um-d409", "title": "You like small patches.", "lapsed_at": "2026-12-10",
        "dropped_because": "Both say that you want changes small.", "joined": True, "went_into": None})
    mine, _other = client.get("/you/model").text.split('id="belief-um-d409"')[1].split('id="belief-um-d401"')
    assert "It has dropped what came of that since." in mine and "Both say that you want changes small." in mine
    assert "What came of that is" not in mine and "It stopped believing this" not in mine


def test_overview_points_at_every_part_and_doubts_keep_their_evidence_folded(world):
    client, *_ = world
    text = client.get("/you/model").text
    # Positive control first: the overview rendered, apart from the site's own nav.
    assert '<nav class="you-toc" aria-label="On this page">' in text
    overview = text.split('aria-label="On this page">')[1].split("</nav>")[0]
    targets = [part.split('"')[0] for part in overview.split('href="#')[1:]]
    assert targets[:3] == ["portrait", "how-you-decide", "noticed"]
    assert {"unsure", "foresight", "told-fold", "dropped-fold"} <= set(targets)
    # Every link lands on an element of the page, one per group of beliefs, in order.
    for target in targets:
        assert f'id="{target}"' in text, target
    groups = [t for t in targets if t.startswith("noticed-")]
    assert groups == [f"noticed-{n}" for n in range(1, len(you_fixture.GROUPS) + 1)]
    for n, group in enumerate(you_fixture.GROUPS, 1):
        assert f'<h3 id="noticed-{n}">{group["label"]}</h3>' in text
    # A doubt's moments sit inside its own fold, not laid open.
    doubt = text.split('class="unsure"')[1].split("</li>")[0]
    fold = doubt.split('<details class="unsure-why">')[1].split("</details>")[0]
    assert "<summary>Where it saw this</summary>" in fold and 'class="moment"' in fold


def test_a_settled_line_that_changed_is_shown_with_its_case_and_can_go_back(world):
    client, runner, _ask, state = world
    assert "It changed something you had settled" not in client.get("/you/model").text
    state["model"]["argued"] = [
        {"id": "chal-0a1b2c3d", "kind": "entry", "since": "2026-12-01", "was": "You sand everything twice.",
         "now": "You sand once and oil.", "new": "um-a101", "limits": None, "why": "Seven pieces since, one pass each.",
         "argument": "Since spring you stop after one pass.", "for_keeping": "They were all small pieces.",
         "moments": [{"id": "mo-1", "at": "2026-12-09T10:00:00Z", "quote": "one pass is plenty", "situation": "A shelf."}]},
        {"id": "not-an-id", "was": "Never shown."}]
    text = client.get("/you/model").text
    part = text.split('id="argued"')[1].split("</section>")[0]
    for words in ("You sand everything twice.", "You sand once and oil.", "Seven pieces since", "They were all small pieces.",
                  "one pass is plenty", "You still have the last word."):
        assert words in part
    assert "Never shown." not in text
    for word, argv in (("fair", ["user-model", "answer", "chal-0a1b2c3d", "--verdict", "right", "--json"]),
                       ("back", ["user-model", "restore", "chal-0a1b2c3d", "--json"])):
        assert f'/you/argued/chal-0a1b2c3d/{word}' in part
        answered = client.post(f"/you/argued/chal-0a1b2c3d/{word}", headers=HX)
        assert answered.headers["HX-Refresh"] == "true" and runner.calls[-1] == argv
    calls = len(runner.calls)
    assert client.post("/you/argued/um-a101/back", headers=HX).status_code == 404 and len(runner.calls) == calls


def test_empty_and_unreadable(world, monkeypatch):
    client, *_ = world
    monkeypatch.setattr(ledger, "user_model", lambda home: {"state": "empty", "portrait": None})
    empty = client.get("/you/model")
    assert empty.status_code == 200
    assert "It hasn’t read your conversations yet. It will on its next nightly run" in empty.text
    assert "How well it knows you" not in empty.text

    def broken(home):
        raise ledger.ReadFailed("no read named user-model")

    monkeypatch.setattr(ledger, "user_model", broken)
    failed = client.get("/you/model")
    assert failed.status_code == 503
    assert 'role="alert"' in failed.text and '<a href="/you/model">Try again</a>' in failed.text
    assert "no read named user-model" in failed.text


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
    if isinstance(data, dict) and data.get("future_field"):
        assert "Kept without an id" in page.text and "A newer belief" in page.text
        kept = page.text.split("Kept without an id")[1].split("</li>")[0]
        assert "data-you-act" not in kept and "rm -rf" not in page.text
        assert "How well it knows you" not in page.text
        assert "Other things" in page.text and "A doubt" in page.text


def test_every_string_is_escaped(world):
    client, _, _, state = world
    nasty = "<script>alert(1)</script>"
    first = state["model"]["principles"][0]
    first["title"] = nasty
    first["moments"][0]["quote"] = "<b>bold</b> & \"quoted\""
    state["model"]["portrait"]["paragraphs"] = [nasty]
    state["model"]["talk"][0]["answer"] = nasty
    text = client.get("/you/model").text
    assert nasty not in text and "<b>bold</b>" not in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert "&lt;b&gt;bold&lt;/b&gt; &amp; &#34;quoted&#34;" in text


def test_belief_verbs_take_text_as_one_argument(world):
    client, runner, *_ = world
    right = client.post("/you/belief/um-a101/answer", data={"verdict": "right", "slot": "principle"}, headers=HX)
    client.post("/you/belief/um-a101/answer", data={"verdict": "not-me", "slot": "principle"}, headers=HX)
    client.post("/you/belief/um-a101/answer", data={"words": TRICKY, "slot": "principle"}, headers=HX)
    client.post("/you/belief/um-d401/restore", data={"slot": "dropped"}, headers=HX)
    assert runner.calls == [
        ["user-model", "answer", "um-a101", "--verdict", "right", "--json"],
        ["user-model", "answer", "um-a101", "--verdict", "not-me", "--json"],
        ["user-model", "answer", "um-a101", f"--words={TRICKY.strip()}", "--json"],
        ["user-model", "restore", "um-d401", "--json"],
    ]
    # The belief is rendered again in place, with the verb's own words.
    assert right.status_code == 200 and "HX-Retarget" not in right.headers
    assert right.text.lstrip().startswith("<li") and 'id="belief-um-a101"' in right.text
    assert "Noted from the verb." in right.text


def test_an_act_moves_the_belief_and_offers_undo(world):
    client, runner, _, state = world
    model = state["model"]
    gone = model["principles"].pop(3)
    model["dropped"].insert(0, gone)
    runner.queue_result(RunResult(0, stdout=json.dumps(
        {"entry": "um-a104", "standing": "dropped", "message": "It has stopped believing this."})))
    out = client.post("/you/belief/um-a104/answer",
                      data={"verdict": "not-me", "slot": "principle", "title": gone["title"]}, headers=HX).text
    assert "It has stopped believing this." in out and gone["title"] in out
    assert 'hx-post="/you/belief/um-a104/restore"' in out and ">Undo</button>" in out
    model["dropped"].pop(0)
    model["principles"].insert(3, gone)
    runner.queue_result(RunResult(0, stdout=json.dumps({"entry": "um-a104", "message": "Back again."})))
    back = client.post("/you/belief/um-a104/restore", data={"slot": "principle"}, headers=HX).text
    assert "Back again." in back and 'data-you-act="not-me"' in back and ">Undo<" not in back


@pytest.mark.parametrize("visible", [True, False])
def test_undo_a_reword_names_exactly_the_wording_the_verb_made(world, visible):
    client, runner, _, state = world
    new = "um-c820"
    if visible:
        state["model"]["principles"][0]["id"] = new
    runner.queue_result(RunResult(0, stdout=json.dumps({"entry": new, "standing": "yours"})))
    out = client.post("/you/belief/um-a101/answer", data={"words": "I collect jars", "slot": "principle"}, headers=HX)
    assert 'hx-post="/you/belief/um-a101/restore"' in out.text and ">Undo</button>" in out.text
    assert f'name="undo_reword" value="{new}"' in out.text
    runner.queue_result(RunResult(1, stderr="Please reload."))
    result = client.post("/you/belief/um-a101/restore", data={"undo_reword": new}, headers=HX)
    assert runner.calls[-1] == ["user-model", "restore", "um-a101", "--undo-reword", new, "--json"]
    assert f'id="{result.headers["HX-Retarget"][1:]}"' in out.text


def test_a_refusal_keeps_the_form_and_its_text(world):
    client, runner, *_ = world
    runner.queue_result(RunResult(2, stderr="warming up\nIt is rewriting its notes just now; try again in a minute.\n"))
    out = client.post("/you/belief/um-b206/answer", data={"words": TRICKY, "slot": "group"}, headers=HX)
    assert out.status_code == 200
    assert out.headers["HX-Retarget"] == "#said-um-b206" and out.headers["HX-Reswap"] == "innerHTML"
    assert "It is rewriting its notes just now; try again in a minute." in out.text
    assert "<textarea" not in out.text and "<form" not in out.text
    # Nothing typed goes to the verb when there is nothing to send.
    calls = len(runner.calls)
    blank = client.post("/you/belief/um-b206/answer", data={"words": "   ", "slot": "group"}, headers=HX)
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
    said = client.post("/you/unsure/2/tell", data={"words": "-this week"}, headers=HX)
    assert runner.calls[-1] == ["user-model", "tell", "--words=-this week", "--json"]
    assert 'data-draft-done="unsure-2"' in said.text and "HX-Retarget" not in said.headers


def test_foresight_in_words():
    assert you_view.foresight_sentence(30, 22, 5, 3) == (
        "Before learning from your last 30 decisions, it guessed 22 of them right, 5 partly, and got 3 wrong.")
    assert you_view.foresight_sentence(30, 22, 0, 8) == (
        "Before learning from your last 30 decisions, it guessed 22 of them right and got 8 wrong.")
    assert you_view.foresight_sentence(4, 4, 0, 0) == (
        "Before learning from your last 4 decisions, it guessed 4 of them right.")
    assert you_view.foresight_sentence(1, 0, 0, 1) == "Before learning from your last decision, it guessed it wrong."
    assert you_view.build({"foresight": {"total": 0, "same": 0}})["foresight"] is None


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
                  {"ev": "done", "text": "From your reviews.", "moved": True}):
        print(json.dumps(event), flush=True)
    sys.exit(0)
print(json.dumps({"answer": "From your November reviews."}))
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
    argv = ["user-model", "ask", "--question=-why \"small\"?\nreally", "--json"]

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
        assert view["result"] == {"ev": "done", "text": "From your November reviews.",
                                  "data": {"answer": "From your November reviews."}}
    elif mode == "stream":
        # Each line is relayed as it comes, under the conversation's channel.
        assert [e["ev"] for e in events] == ["delta", "drafting", "done", "end"]
        assert view["result"]["moved"] is True and view["drafting"] is True
        assert view["text"] == "From your reviews."
    else:
        assert view["result"]["ev"] == "error"
        assert view["result"]["message"] == "It has not read any conversations yet."
    kind = "talk" if mode == "stream" else "command"
    assert events[-1]["ev"] == "end" and all(e["type"] == kind for e in events)


def test_no_undo_without_a_new_wording(world):
    client, runner, *_ = world
    runner.queue_result(RunResult(0, stdout=json.dumps({"standing": "yours", "message": "Wording saved."})))
    out = client.post("/you/belief/um-a101/answer", data={"words": "I collect jars", "slot": "principle"}, headers=HX)
    assert out.status_code == 200 and "Wording saved." in out.text
    assert ">Undo</button>" not in out.text and "/you/belief/um-a101/restore" not in out.text


def test_invalid_undo_wording_never_reaches_the_verb(world):
    client, runner, *_ = world
    before = list(runner.calls)
    out = client.post("/you/belief/um-a101/restore", data={"undo_reword": "um-c820-extra"}, headers=HX)
    assert out.status_code == 400 and "Unknown wording." in out.text
    assert runner.calls == before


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
