"""The findings on the "You" page, each with its conversation inside it
(``/you``, ``you_findings_routes``). The read is the example both packages share,
``docs/specs/self-learn/fixtures/user-findings.json``. Everything here is invented."""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from self_learn_ui import ledger, you_findings_view
from self_learn_ui.runner import FakeRunner, RunResult

from test_inbox import HX, Reads, _doc, make_client
from browser_page import events_in, settled, stream_up
from test_js_you_talk import ONE, browser, page, world  # noqa: F401 - the server and the browser

expect = pytest.importorskip("playwright.sync_api").expect

EXAMPLE = json.loads((Path(__file__).resolve().parents[4] / "docs/specs/self-learn/fixtures/user-findings.json").read_text())
FINDING = EXAMPLE["page"]["open"]["id"]
STATES = {
    "off": "Learning about you is switched off, so self-learn writes no findings.",
    "failed": "Self-learn could not write or check findings on 8 December. The model was unavailable.",
    "waiting": "Self-learn has not written any findings yet.",
    "nothing": "Self-learn looked on 8 December and found nothing worth telling you.",
}
#: Also ``nothing``, with ``has_earlier``: what was written has all left the page.
GONE = "No finding is on the page now."
EVERYTHING = "Everything self-learn has concluded about you"
APPLY_ONLY = "What you write here is saved with this finding, and only pressing Apply changes what agents do."
#: What was said about a finding before the test begins.
SAID = [{"at": "2026-12-26T10:01:00Z", "who": "you", "text": "The beans went out in April.\n\nNothing came of it.", "problem": None},
        {"at": "2026-12-26T10:01:20Z", "who": "agent", "text": "Then the nights were warmer than I had put down.", "problem": None}]


def _none(state: str, message: str, **more) -> dict:
    return {"version": 1, "state": state, "message": message, "notice": None, "last_run": None, "findings": [], "open": None, **more}


@pytest.fixture
def front(tmp_path, monkeypatch):
    """The page without a browser: the client, the verbs, and what the read answers."""
    state = copy.deepcopy(EXAMPLE)
    state["asked"] = []

    def read(home, *, open_id=None, view="page", before=None):
        state["asked"].append((view, open_id, before))
        if isinstance(state[view], Exception):
            raise state[view]
        return copy.deepcopy(state[view])

    monkeypatch.setattr(ledger, "user_findings", read)
    state["talk"] = {"id": "disc-0a1b2c3d", "about": {"kind": "finding", "ref": FINDING, "text": "A finding."}, "started": None,
                     "said": copy.deepcopy(SAID), "draft": None, "outcomes": None, "can_undo": False}

    def discussion(home, disc):
        if isinstance(state["talk"], Exception):
            raise state["talk"]
        return copy.deepcopy(state["talk"])

    monkeypatch.setattr(ledger, "user_discussion", discussion)
    runner = FakeRunner(RunResult(0, stdout=json.dumps({"id": FINDING, "on_page": False, "message": "Done."})))
    client, runner, _ask, _hub = make_client(tmp_path, monkeypatch, Reads(_doc()), runner=runner, enter=True)
    return client, runner, state


# --------------------------------------------------------- what the page says


@pytest.mark.parametrize("name", STATES)
def test_each_state_says_its_own_sentence(front, name):
    client, _runner, state = front
    state["page"] = _none(name, STATES[name])
    answer = client.get("/you")
    assert answer.status_code == 200 and STATES[name] in answer.text
    assert [s for s in STATES.values() if s in answer.text] == [STATES[name]]
    assert EVERYTHING in answer.text and "data-finding=" not in answer.text and "/static/you-forward.js" in answer.text
    assert (f'<p role="alert">{STATES[name]}</p>' in answer.text) == (name == "failed")
    # Nothing leads to earlier findings where there are none.
    assert ('href="/you/findings/earlier"' in answer.text) == (name in ("off", "failed"))
    # The sentence speaks for itself.
    assert "worth telling you" not in answer.text.replace(STATES[name], "") and "after it has" not in answer.text


def test_when_none_is_left_the_earlier_ones_are_a_step_away(front):
    client, _runner, state = front
    state["page"] = _none("nothing", GONE, has_earlier=True)
    text = client.get("/you").text
    assert GONE in text and 'href="/you/findings/earlier"' in text


def test_a_date_that_is_not_known_is_never_made_up(front):
    client, _runner, state = front
    row = state["earlier"]["rows"][0]
    left, written = you_findings_view.day(row["ended_at"]), you_findings_view.day(row["at"])
    assert f'<p class="find-when">{left}</p>' in client.get("/you/findings/earlier").text
    row["ended_at"] = None
    assert f'<p class="find-when">Written {written}</p>' in client.get("/you/findings/earlier").text
    assert f"Self-learn wrote these findings on {written}." in client.get("/you").text
    for finding in (*state["page"]["findings"], state["page"]["open"]):
        finding["at"] = None
    text = client.get("/you").text
    assert "Self-learn wrote these findings." in text and "None" not in text.replace("None speaks", "")


def test_findings_that_stand_show_with_what_went_wrong_since(front):
    client, _runner, state = front
    state["page"]["notice"] = STATES["failed"]
    text = client.get("/you").text
    assert STATES["failed"] in text and state["page"]["open"]["headline"] in text and EVERYTHING in text
    assert state["page"]["findings"][1]["headline"] in text


def test_only_the_open_finding_is_in_the_page_and_each_has_its_address(front):
    client, _runner, state = front
    text = client.get(f"/you/findings/{FINDING}").text
    assert state["asked"][-1] == ("page", FINDING, None)
    assert text.count("data-finding=") == 1 and 'href="/you/findings/find-22bb33cc"' in text
    state["page"]["open"] = None
    gone = client.get("/you/findings/find-00000000")
    assert gone.status_code == 404 and "Self-learn has no finding at this address." in gone.text and EVERYTHING in gone.text
    # The page's own state is said beside it, and does not hide that it is not there.
    state["page"] = _none("nothing", GONE, has_earlier=True)
    gone = client.get("/you/findings/find-00000000")
    assert gone.status_code == 404 and "Self-learn has no finding at this address." in gone.text and GONE in gone.text
    # Switched off, nothing is looked up: it may well be there.
    state["page"] = _none("off", STATES["off"])
    off = client.get("/you/findings/find-00000000")
    assert off.status_code == 200 and STATES["off"] in off.text and "at this address" not in off.text
    asked = len(state["asked"])
    assert client.get("/you/findings/find-xyz").status_code == 404 and len(state["asked"]) == asked
    state["page"] = ledger.ReadFailed("the host did not answer")
    failed = client.get("/you")
    assert failed.status_code == 503 and "Self-learn could not read its findings just now." in failed.text


def test_putting_a_finding_away_and_back(front):
    client, runner, state = front
    away = client.post(f"/you/findings/{FINDING}/put-away", headers=HX)
    assert runner.calls[-1] == ["user-model", "put-away", FINDING, "--json"]
    assert away.headers["HX-Redirect"] == f"/you/findings/{FINDING}"
    state["page"]["open"].update(state="put_away", on_page=False, changed=None, can={"put_away": False, "back": True},
                                 came_of="You put this away on 9 December.")
    text = client.get(f"/you/findings/{FINDING}").text
    assert "You put this away on 9 December." in text and "Take this off the page" not in text
    assert f'data-find-post="/you/findings/{FINDING}/back"' in text
    assert re.search(r'<p class="find-kicker">\s*An earlier finding, written on \d', text)
    # Taken back to a full page it stays off it, and the page says why.
    full = "You took this back, but four other findings are on the page."
    there = client.post(f"/you/findings/{FINDING}/back", headers=HX).headers["HX-Redirect"]
    assert runner.calls[-1] == ["user-model", "put-away", FINDING, "--back", "--json"]
    state["page"]["open"].update(state="standing", came_of="The page is full. You can still read this finding here.")
    assert full in client.get(there).text and full not in client.get(f"/you/findings/{FINDING}").text
    # Back on the page since, or taken back to one with room: nothing to say.
    state["page"]["open"].update(on_page=True, came_of=None)
    assert full not in client.get(there).text
    runner.queue_result(RunResult(0, stdout=json.dumps({"id": FINDING, "on_page": True, "message": "Done."})))
    assert client.post(f"/you/findings/{FINDING}/back", headers=HX).headers["HX-Redirect"] == f"/you/findings/{FINDING}"
    runner.queue_result(RunResult(1, stderr="This finding is already off the page.\n"))
    refused = client.post(f"/you/findings/{FINDING}/put-away", headers=HX)
    assert refused.status_code == 409 and refused.text == "This finding is already off the page."
    calls = len(runner.calls)
    assert client.post("/you/findings/--back/put-away", headers=HX).status_code == 404 and len(runner.calls) == calls


def test_earlier_findings_say_what_came_of_them(front):
    client, _runner, state = front
    state["earlier"]["next"] = "2026-12-10T17:15:00Z/find-22bb33cc"
    text = client.get("/you/findings/earlier").text
    row = state["earlier"]["rows"][0]
    assert row["came_of"] in text and 'href="/you/findings/find-22bb33cc"' in text
    older = re.search(r'href="(/you/findings/earlier\?before=[^"]+)"', text)
    assert older
    client.get(older[1])
    assert state["asked"][-1] == ("earlier", None, state["earlier"]["next"])
    state["earlier"] = {"version": 1, "state": "ok", "rows": [], "next": None}
    assert "No finding has left the page yet." in client.get("/you/findings/earlier").text


def _paths(value, at=()):
    """Every place in *value*, with what stands there."""
    yield at, value
    for key, inner in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        yield from _paths(inner, (*at, key))


def _put(value, at, new):
    value = copy.deepcopy(value)
    inner = value
    for key in at[:-1]:
        inner = inner[key]
    if new is KeyError:
        del inner[at[-1]]
    else:
        inner[at[-1]] = new
    return value


def test_the_evidence_stands_with_the_side_it_was_judged_on(front):
    exhibits = copy.deepcopy(EXAMPLE)["page"]["open"]["exhibits"]

    def shaped(*raw):
        return you_findings_view._exhibits(copy.deepcopy(list(raw)))  # noqa: SLF001

    pie = exhibits[0]
    [x] = shaped(pie)
    assert [bool(s["reading"]) for s in x["slices"]] == [False, True] and x["chosen"] == 1 and x["reading"] is None
    assert [len(s["quotes"]) for s in x["slices"]] == [2, 3]  # the exception is set apart
    # True of every one of them, so nothing in the quotations tells which side it is about.
    pie["reading"]["exceptions"] = []
    [x] = shaped(pie)
    assert x["slices"][1]["reading"]["text"] == pie["reading"]["text"] and not x["slices"][0]["reading"]
    # Not told which side: apart from both, however alike an exception reads.
    pie["reading"].update(side=None, exceptions=[pie["slices"][1]["quotes"][3]])
    [x] = shaped(pie)
    assert not any(s["reading"] for s in x["slices"]) and x["reading"] and [len(s["quotes"]) for s in x["slices"]] == [2, 4]
    # Two that read the same on the same day: only one is the exception.
    same = {"at": "2026-11-06", "text": "Yes.", "picked": False}
    pie["reading"].update(side="against", exceptions=[same])
    pie["slices"][1]["quotes"] = [same, same]
    assert shaped(pie)[0]["slices"][1]["quotes"] == [{"text": "Yes.", "when": you_findings_view.day("2026-11-06"), "picked": False}]


def test_a_case_stands_with_its_own_result_and_every_note_is_kept(front):
    predictions, cases = copy.deepcopy(EXAMPLE)["page"]["open"]["exhibits"][2:]
    cases["note"] = "The frame was mended in May."

    def shaped(*raw):
        return you_findings_view._exhibits(copy.deepcopy(list(raw)))  # noqa: SLF001

    [x] = shaped(predictions, cases)
    assert x["cases_name"] == "One of the 9 times you chose something else"
    assert (x["note"], x["cases_note"]) == (predictions["note"], cases["note"])
    # As many came out the same: the number does not say which.
    predictions["slices"][0]["n"] = 9
    for order in ((predictions, cases), (cases, predictions)):
        [x] = shaped(*order)
        assert x["cases_name"] == "One of the 9 times you chose something else" and x["slices"]
    # The cases are of one result, and the number they come from is not that of its slice.
    assert len(shaped(predictions, {**cases, "of": 28})) == 2
    del cases["result"]
    for order in ((predictions, cases), (cases, predictions)):
        [alone] = [x for x in shaped(*order) if x["cases"]]
        assert len(shaped(*order)) == 2 and not alone["slices"]
        assert alone["cases_name"] is None and alone["cases_note"] == cases["note"]  # nine of what, nobody could tell
    # A pie about something else is not where it belongs.
    cases["result"] = "different"
    other = copy.deepcopy(EXAMPLE)["page"]["open"]["exhibits"][0]
    assert len(shaped(other, cases)) == 2
    for part in ("expected", "did", "now"):
        assert len(shaped(predictions, {**cases, "cases": [{**cases["cases"][0], part: None}]})) == 1
        assert not shaped(predictions, {**cases, "cases": [{**cases["cases"][0], part: None}]})[0]["cases"]


def test_cases_that_stand_alone_are_whole_and_claim_no_number(front):
    client, _runner, state = front
    exhibits = state["page"]["open"]["exhibits"]
    exhibits.insert(0, exhibits.pop())
    assert "One of the 9 times you chose something else" in client.get("/you").text
    del exhibits[0]["result"]
    exhibits[0]["note"] = "The frame was mended in May."
    answer = client.get("/you")
    assert answer.status_code == 200 and "One of the 9" not in answer.text
    assert all(x in answer.text for x in ("A cracked cold frame", "You would mend the pane and plant in it.", "The frame was mended in May."))


def test_a_reading_without_a_side_says_what_it_is_about(front):
    client, _runner, state = front
    reading = state["page"]["open"]["exhibits"][0]["reading"]
    text = client.get("/you").text
    assert "About one of the two sides:" not in text
    assert "Self-learn could not confirm this for the following moment:" in text
    del reading["side"]
    text = client.get("/you").text
    assert re.search(r'About one of the two sides:</p>\s*<p class="ex-reading">' + reading["text"], text)


def test_a_conversation_that_cannot_be_read_is_asked_for_again(front):
    client, _runner, state = front
    state["talk"] = ledger.ReadFailed("the host did not answer")
    text = client.get("/you").text
    assert '<div data-talk-region="log" data-talk-load>' in text and 'data-disc="disc-0a1b2c3d"' in text
    assert state["page"]["open"]["lead"] in text


def test_each_reason_stands_with_the_change_it_explains(front):
    client, _runner, state = front
    state["talk"]["draft"] = {"n": 1, "summary": None, "fits": True, "cards": [{"kind": "split", "before": [
        {"id": "um-0001", "title": "You sow early.", "because": None, "limits": None}], "after": [
        {"title": "You sow beans early.", "because": "Beans went out in April.", "limits": "Except in frost."},
        {"title": "You sow lemons late.", "because": "Lemons waited until June.", "limits": None}]}]}
    text = client.get("/you").text
    order = ["You sow beans early.", "Except in frost.", "Beans went out in April.", "You sow lemons late.", "Lemons waited until June."]
    assert [text.index(x) for x in order] == sorted(text.index(x) for x in order)


#: Without these there is no finding to show.
NEEDED = ({"open"}, {"open", "id"}, {"open", "headline"})


def test_every_string_is_escaped_and_any_missing_part_is_left_out(front):
    client, _runner, state = front
    #: What stands in the panel whatever else is missing: each part, by what holds it.
    parts = ('<h2 id="find-h">', 'class="find-so"', 'class="find-lead"', 'data-exhibit="0"', 'data-now="settle"',
             'data-talk-region="log"', 'data-talk-region="acts"', "<textarea", "data-talk-send", APPLY_ONLY)
    leaves = {"consequence": 'class="find-so"', "lead": 'class="find-lead"', "exhibits": 'data-exhibit="0"'}
    for view, address in (("page", "/you"), ("earlier", "/you/findings/earlier")):
        whole = copy.deepcopy(state[view])
        seen = 0
        for at, value in list(_paths(whole)):
            if not at:
                continue
            for new in (KeyError, None, 7, ["x"], {"x": 1}):
                state[view] = _put(whole, at, new)
                answer = client.get(address)
                assert answer.status_code == 200, (at, new)
                if view == "earlier":
                    assert "<h1>Earlier findings</h1>" in answer.text and EVERYTHING in answer.text, (at, new)
                elif at[0] != "open" or {*at} not in NEEDED:
                    without = leaves.get(at[1]) if at[0] == "open" and len(at) == 2 else None
                    assert [p for p in parts if p not in answer.text and p != without] == [], (at, new)
            if isinstance(value, str):
                state[view] = _put(whole, at, "<b>sharp</b> \"'&")
                text = client.get(address).text
                assert "<b>sharp" not in text, at
                seen += "&lt;b&gt;sharp" in text
        assert seen >= (25 if view == "page" else 2)  # the strings do reach the page
        state[view] = whole


# ------------------------------------------------------------- in a browser

WORDS = "the seeds from the tall tray came up late and were moved to the bed by the wall before the first frost of the year".split()


def _long(n: int, start: str = "You") -> str:
    """A sentence of exactly *n* characters."""
    text = start + " " + " ".join(WORDS[i % len(WORDS)] for i in range(n // 3))
    return text[:n - 1].rstrip().ljust(n - 1, "a") + "."


#: What went wrong, on two lines.
TWO_LINES = ("Self-learn could not write or check findings on 14 December. The session that checks the findings could not finish "
             "reading through the gardener's planting decisions before the time allowed for the check ran out.")


def _longest() -> dict:
    """The page at every limit the writer keeps (headline 180, consequence 320,
    lead 900, a stored question about 460, a reading 200, a title or phrase 160,
    four exhibits), with more and longer quotations than fit."""
    data = copy.deepcopy(EXAMPLE["page"])
    quotes = [{"at": f"2026-12-{n:02}", "text": _long(1300 if n == 24 else 190, f"On day {n}"), "picked": n % 5 == 0}
              for n in range(24, 5, -1)]
    pie = {"kind": "pie", "name": _long(160), "note": None, "slices": [
        {"key": "for", "n": 21, "words": "times " + _long(160, "you"), "quotes": quotes[:3], "examples": True},
        {"key": "against", "n": 19, "words": "times " + _long(160, "you"), "quotes": quotes, "examples": False}],
        "reading": {"text": _long(230, "In ten of the nineteen"), "side": "against", "exceptions": quotes[10:]}}
    side = {"kind": "one_side", "name": _long(160), "words": "All 19 moments speak for this. None speaks against it.",
            "quotes": quotes, "examples": False, "of": 19, "reading": pie["reading"], "note": None}
    cases = {"kind": "cases", "name": "Three of the 9", "of": 9, "result": "different", "note": None, "cases": [
        {"at": "2026-12-20", "topic": _long(120, "Whether"), "expected": _long(500), "did": _long(500),
         "now": _long(500, "Self-learn"), "changed": False} for _ in range(3)]}
    data["open"].update(headline=_long(180, "The"), consequence=_long(320, "The"), lead=_long(900, "The"),
                        exhibits=[pie, side, EXAMPLE["page"]["open"]["exhibits"][2], cases],
                        settle={"text": _long(460, "Does"), "question": "open"},
                        changed="A moment has changed or come off this conclusion since 8 December.",
                        came_of="On 8 December you applied a change from the conversation about this.")
    data["findings"] = [{**data["findings"][0], "id": f"find-0000000{n}", "headline": _long(180, "The"),
                         "at": f"2026-12-{n + 10}T10:00:00Z"} for n in range(1, 5)]
    data["notice"] = TWO_LINES
    return data


#: One change each: what self-learn holds, and what it would be.
CHANGES = [("You sow beans in May.", "You sow beans as soon as the ground is warm."),
           ("You water in the morning.", "You water in the evening when it is hot."),
           ("You keep every seed.", "You keep the seeds of what did well."),
           ("You dig in autumn.", "You leave the ground alone in autumn."),
           ("You buy no plants.", "You buy the plants that are hard to raise.")]


def _changes(n: int, size: int = 0) -> dict:
    """A draft of *n* changes, each at the length the model may write when *size* is set."""
    text = (lambda most, start: _long(most, start)) if size else (lambda most, start: start)
    return {"n": 7, "summary": text(500, "What this comes to."), "fits": True, "cards": [
        {"kind": "reword", "before": [{"id": f"um-000{i}", "title": text(160, CHANGES[i][0]), "because": None, "limits": text(300, "Except under glass.")}],
         "after": [{"title": text(160, CHANGES[i][1]), "because": text(2000, "Because"), "limits": text(300, "Except in the cold frame."),
                    "principle": False, "moments": 2}]} for i in range(n)]}


@pytest.fixture
def talkable(world, monkeypatch):  # noqa: F811
    """The server with one finding open, which has no conversation yet."""
    world.read = copy.deepcopy(EXAMPLE)
    world.read["page"]["open"].update(id=ONE[0], conversation=None, changed=None)
    world.read["page"]["findings"][0].update(id=ONE[0], talking=False)
    world.reads = 0

    def read(home, *, open_id=None, view="page", before=None):
        world.reads += 1
        return copy.deepcopy(world.read[view])

    monkeypatch.setattr(ledger, "user_findings", read)

    def talked(**changes):
        """The finding has its conversation, with what is given in it."""
        world.talks[ONE[1]].update(said=copy.deepcopy(SAID), **changes)
        world.read["page"]["open"]["conversation"] = {"id": ONE[1], "version": 1, "draft_open": bool(changes.get("draft")),
                                                      "last_said": "2026-12-26T19:00:00Z"}
    world.talked = talked
    return world


#: Taller than one and a half screens, a fold, or something that scrolls or
#: is cut off inside: what is wrong with the page as it stands, or nothing.
WRONG = """() => {
  const main = document.querySelector("main"), seen = e => e.getClientRects().length > 0, wrong = [];
  const tall = document.documentElement.scrollHeight;
  if (tall > 1350) wrong.push("tall: " + tall);
  if (document.documentElement.scrollWidth > innerWidth) wrong.push("wide: " + document.documentElement.scrollWidth);
  if (main.querySelector("details")) wrong.push("a fold");
  for (const e of main.querySelectorAll("*")) {
    if (!seen(e) || e.matches("textarea, svg *")) continue;
    const how = getComputedStyle(e);
    if (/auto|scroll/.test(how.overflowY + how.overflowX)) wrong.push("scrolls: " + e.className);
    if (e.matches("[data-holds]") && e.scrollHeight > e.clientHeight + 1) wrong.push("cut off: " + e.className + " " + e.scrollHeight + ">" + e.clientHeight);
    if (e.matches("[data-holds], .find-panel, .mid-side, .find-say") && e.scrollWidth > e.clientWidth + 1) wrong.push("runs out: " + e.className + " " + e.scrollWidth + ">" + e.clientWidth);
  }
  for (const bar of main.querySelectorAll(".fit-bar")) {  // no words under the stepping buttons
    const top = bar.getBoundingClientRect().top, walk = document.createTreeWalker(bar.parentNode, NodeFilter.SHOW_TEXT);
    if (seen(bar)) while (walk.nextNode()) {
      const at = document.createRange();
      at.selectNodeContents(walk.currentNode);
      if (!bar.contains(walk.currentNode) && walk.currentNode.data.trim()
          && [...at.getClientRects()].some(r => r.bottom > top + 2)) wrong.push("under the buttons: " + walk.currentNode.data.slice(0, 40));
    }
  }
  const panel = main.querySelector(".find-panel"), last = panel && [...panel.children].filter(seen).pop();
  if (last && last.getBoundingClientRect().bottom > panel.getBoundingClientRect().bottom) wrong.push("out of the panel: " + last.className);
  if (!main.querySelector("[data-holds]")) wrong.push("nothing measured");
  return wrong; }"""


#: The left half of the panel's middle, as it is shown.
LEFT = ".side-view.on"


def _sound(pg, what: str):
    settled(pg)
    assert pg.evaluate(WRONG) == [], what


@pytest.mark.js
def test_no_state_is_long_folded_or_scrolls_inside(page, talkable):  # noqa: F811
    talkable.read["page"] = _longest()
    talkable.read["page"]["open"].update(id=ONE[0], conversation=None)
    page.goto(talkable.url + "/you")
    tabs = page.locator("[data-exhibit-tab]")
    expect(tabs).to_have_count(3)  # the predictions and three of them are one
    for n in range(3):
        tabs.nth(n).click()
        slices = page.locator(".ex.on [data-slice]:visible")
        for s in range(max(1, slices.count())):
            if slices.count():
                slices.nth(s).click()
            _sound(page, f"evidence {n}, {s}")
    # What went wrong may take more room still: the panel is lower by as much.
    talkable.read["page"]["notice"] = " ".join([TWO_LINES] * 3)
    page.reload()
    _sound(page, "a long notice")
    talkable.read["page"]["notice"] = TWO_LINES
    # Talking: long messages, five long changes, what they would do, and after Apply.
    said = [{"at": "2026-12-26T10:00:00Z", "who": who, "text": "\n\n".join([_long(990)] * 4), "problem": None} for who in ("you", "agent")] * 3
    outcomes = {"note": _long(300), "examples": [
        {"source": None, "date": None, "situation": _long(400), "now": _long(400), "then": _long(400), "effect": e}
        for e in ("changes", "too far", "same")]}
    talkable.talked(draft=_changes(5, 1), outcomes=outcomes)
    talkable.talks[ONE[1]]["said"] = said
    page.reload()
    for name in ("The evidence", "The change", "What agents would do"):
        page.get_by_role("button", name=name, exact=True).click()
        _sound(page, name)
        for step in range(4):
            on = page.locator(f"{LEFT} .step-on:visible, {LEFT} .fit-step:last-child:visible").last
            assert step or on.get_attribute("aria-disabled") != "true"
            on.click()
            _sound(page, f"{name}, {step}")
    # The box grows to about six lines while they write, and what is there still fits.
    box = page.locator(".find-say textarea")
    low = box.bounding_box()["height"]
    box.fill(_long(4000, "Please"))
    _sound(page, "a long message")
    assert low < 70 and 130 < box.bounding_box()["height"] < 175
    box.fill("")
    page.get_by_role("button", name="The change", exact=True).click()
    page.get_by_role("button", name="Apply all 5 changes").click()
    expect(page.get_by_text("What self-learn holds now")).to_be_visible()
    _sound(page, "applied")
    for name, message in STATES.items():
        talkable.read["page"].update(state=name, message=message, findings=[], open=None, notice=None)
        page.goto(talkable.url + "/you")
        expect(page.get_by_text(message)).to_be_visible()
        settled(page)
        assert page.evaluate("document.documentElement.scrollHeight") <= 1350 and not page.locator("main details").count()
    talkable.read["earlier"]["rows"] = [{**EXAMPLE["earlier"]["rows"][0], "headline": _long(180, "The"),
                                         "came_of": _long(110, "On 9 December")} for _ in range(10)]
    page.goto(talkable.url + "/you/findings/earlier")
    settled(page)
    assert page.evaluate("document.documentElement.scrollHeight") <= 1350 and not page.locator("main details").count()


@pytest.mark.js
def test_a_long_reply_is_read_by_stepping_while_it_comes_and_after(page, talkable):  # noqa: F811
    """The conversation and the stepping work on the same part of the page."""
    page.goto(talkable.url + "/you")
    stream_up(page, talkable.publish)
    settled(page)
    tall = page.evaluate("document.documentElement.scrollHeight")
    page.locator(".find-say textarea").fill("Is that so?")
    page.locator(".find-say textarea").press("Control+Enter")
    log = page.locator(".mid-talk")
    expect(log.locator("[data-live]")).to_be_visible()
    expect(log).to_contain_text("Is that so?")
    assert page.url == talkable.url + "/you"
    parts = [f"Sentence {n} says what was seen on day {n} and why it mattered.\n" for n in range(90)]
    for part in parts:
        talkable.publish({"type": "talk", "item": f"talk:{ONE[1]}", "ev": "delta", "text": part})
    events_in(page, talkable.publish)
    settled(page)
    expect(log.get_by_text("Sentence 89 says")).to_be_visible()  # it stays at the end
    expect(log.get_by_text("Sentence 0 says")).to_be_hidden()
    # Stepped back, it stays where they read, though more comes.
    log.get_by_role("button", name="Earlier").click()
    before = log.inner_text().split("Earlier")[0]
    assert "Sentence 89 says" not in before
    talkable.publish({"type": "talk", "item": f"talk:{ONE[1]}", "ev": "delta", "text": "One more."})
    events_in(page, talkable.publish)
    settled(page)
    assert "One more." in log.text_content()
    assert log.inner_text().split("Earlier")[0] == before
    talkable.answer(ONE[1], "".join(parts), "Is that so?")
    expect(log.locator("[data-live]")).to_have_count(0)
    _sound(page, "the reply is in")
    while log.get_by_role("button", name="Earlier").get_attribute("aria-disabled") != "true":
        log.get_by_role("button", name="Earlier").click()
    seen = []
    while True:
        _sound(page, "a step")
        seen.append(log.inner_text())
        later = log.get_by_role("button", name="Later")
        if later.get_attribute("aria-disabled") == "true":
            break
        later.click()
    assert len(seen) > 2 and "Is that so?" in seen[0]
    flat = " ".join(" ".join(seen).split())
    assert all(part.strip() in flat for part in parts)
    assert page.evaluate("document.documentElement.scrollHeight") == tall


@pytest.mark.js
def test_a_reply_comes_in_while_the_finding_is_withdrawn(page, talkable):  # noqa: F811
    page.goto(talkable.url + "/you")
    headline = talkable.read["page"]["open"]["headline"]
    box = page.locator(".find-say textarea")
    box.fill("Is that so?")
    page.get_by_role("button", name="Send").click()
    expect(page.locator(".mid-talk [data-live]")).to_be_visible()
    box.fill("And another th")
    gone = "A conclusion or perspective has changed or ended since 8 December."
    talkable.read["page"]["findings"].pop(0)
    talkable.read["page"]["open"].update(state="withdrawn", on_page=False, changed=gone, can={"put_away": False, "back": False},
                                         conversation={"id": ONE[1], "version": 1, "draft_open": False, "last_said": None})
    talkable.answer(ONE[1], "It was, until today.", "Is that so?")
    expect(page.locator(".mid-talk")).to_contain_text("It was, until today.")
    expect(page.get_by_text(gone)).to_be_visible()
    expect(page.locator(".find-panel h2").first).to_have_text(headline)
    expect(box).to_have_value("And another th")
    expect(page.locator(".find-heads a")).to_have_count(1)
    expect(page.get_by_text("Take this off the page")).to_have_count(0)


@pytest.mark.js
def test_a_draft_shows_one_change_says_how_many_and_applies_the_one_on_screen(page, talkable):  # noqa: F811
    talkable.talked()
    page.goto(talkable.url + "/you")
    expect(page.get_by_role("button", name="The evidence")).to_have_attribute("aria-pressed", "true")
    page.locator(".find-say textarea").fill("Then change it.")
    page.get_by_role("button", name="Send").click()
    expect(page.locator(".mid-talk [data-live]")).to_be_visible()
    talkable.talks[ONE[1]]["draft"] = _changes(5)
    talkable.answer(ONE[1], "Here are five.", "Then change it.")
    # It moves to the change by itself.
    expect(page.get_by_role("button", name="The change", exact=True)).to_have_attribute("aria-pressed", "true")
    cards = page.locator("[data-view=change] .change-card")
    expect(cards).to_have_count(5)
    expect(page.get_by_text("Change 1 of 5")).to_be_visible()
    settled(page)
    for n in range(5):
        assert [cards.nth(i).is_visible() for i in range(5)] == [i == n for i in range(5)]
        if n < 4:
            page.get_by_role("button", name="Next change", exact=True).click()
    expect(page.get_by_text("Change 5 of 5")).to_be_visible()
    sent = []
    page.on("request", lambda r: sent.append((r.url.split("/you/")[1], r.post_data)) if r.method == "POST" else None)
    # A newer draft in the ledger is not what they are looking at.
    talkable.talks[ONE[1]]["draft"]["n"] = 8
    page.get_by_role("button", name="Apply all 5 changes").click()
    expect(page.get_by_text("Done.", exact=True)).to_be_visible()
    assert (f"talk/{ONE[1]}/apply?view=panel", "draft=7") in sent
    assert talkable.app.state.runner.calls[-1] == ["user-model", "discuss", "apply", ONE[1], "--draft=7", "--json"]


@pytest.mark.js
def test_the_evidence_is_chosen_by_name_and_by_slice(page, talkable):  # noqa: F811
    page.goto(talkable.url + "/you")
    settled(page)
    main = page.locator(".ex.on")
    # The side the reading is about stands first, with its exception apart.
    expect(main.get_by_text("In three of the four you put a tray out the day it sprouted.")).to_be_visible()
    expect(main.get_by_text("They can take the wind.")).to_be_visible()
    expect(main.get_by_text("Not yet, the nights are cold.")).to_be_hidden()
    expect(main.locator(".pie-key button")).to_have_count(2)
    expect(main.locator(".pie-chosen:visible")).to_have_count(0)  # the whole legend stands beside the pie
    main.locator("svg [data-slice='0']").click()
    expect(main.get_by_text("Not yet, the nights are cold.")).to_be_visible()
    expect(main.get_by_text("They can take the wind.")).to_be_hidden()
    main.get_by_role("button", name="4 times you put a tray straight out").click()
    expect(main.get_by_text("You picked “Before lunch or after”")).to_be_visible()
    page.get_by_role("button", name="You label every row before you sow it.").click()
    expect(page.locator(".ex.on").get_by_text("1 of the 7 is quoted here.")).to_be_visible()
    page.get_by_role("button", name="How self-learn's predictions came out").click()
    expect(page.locator(".ex.on").get_by_text("You would mend the pane and plant in it.")).to_be_visible()
    expect(page.locator(".ex.on").get_by_text("All 28 were put into words")).to_be_visible()


@pytest.mark.js
def test_on_a_phone_the_headlines_and_a_finding_are_separate_screens(page, talkable):  # noqa: F811
    page.set_viewport_size({"width": 430, "height": 900})
    page.goto(talkable.url + "/you")
    expect(page.locator(".find-panel")).to_be_hidden()
    page.locator(".find-heads a").first.click()
    page.wait_for_url(f"**/you/findings/{ONE[0]}")
    expect(page.locator(".find-panel")).to_be_visible()
    expect(page.locator(".find-heads")).to_be_hidden()
    settled(page)
    assert page.evaluate("document.documentElement.scrollWidth") <= 430
    page.get_by_role("link", name="All findings").click()
    page.wait_for_url("**/you")


@pytest.mark.js
def test_what_stands_in_the_panel_says_what_it_is(page, talkable):  # noqa: F811
    """The words a person needs, each seen in its place."""
    shown = talkable.read["page"]["open"]
    page.goto(talkable.url + "/you")
    panel = page.locator(".find-panel")
    expect(panel.locator(".find-so")).to_have_text(shown["consequence"])
    expect(panel.locator(".find-lead")).to_have_text(shown["lead"])
    expect(panel.locator(".find-say .find-hint")).to_have_text(APPLY_ONLY)
    expect(panel.locator(".find-hint")).to_be_visible()
    expect(panel.get_by_text("You said They can take the wind.")).to_be_visible()
    expect(panel.get_by_text("Written on")).to_be_hidden()
    # A question that was changed since can no longer be answered here.
    shown["settle"]["question"] = "changed"
    shown.update(on_page=False, came_of="This made way for another finding.")
    page.reload()
    expect(panel.locator(".find-settle")).to_contain_text(
        shown["settle"]["text"] + " Self-learn has changed this question since, so it can no longer be answered here.")
    expect(panel.locator(".find-kicker")).to_contain_text("An earlier finding, written on ")
    # A draft that no longer fits cannot be applied, and says why.
    talkable.talked(draft={**_changes(1), "fits": False})
    page.reload()
    acts = panel.locator(".change-acts")
    expect(acts).to_contain_text("Something this builds on has changed since.")
    expect(acts.get_by_role("button", name="Apply this change")).to_be_disabled()
    talkable.talks[ONE[1]]["draft"]["fits"] = True
    page.reload()
    acts.get_by_role("button", name="Apply this change").click()
    expect(panel.get_by_text("What self-learn holds now")).to_be_visible()
    acts.get_by_role("button", name="Undo", exact=True).click()
    expect(acts.get_by_role("button", name="Undo", exact=True)).to_have_count(0)
    assert talkable.app.state.runner.calls[-1] == ["user-model", "discuss", "undo", ONE[1], "--json"]


@pytest.mark.parametrize(("text", "says"), [
    ("Undone", "You undid it"),
    ("Self-learn took the draft back and kept the current order of perspectives.",) * 2])
def test_the_panel_says_what_an_undo_did(front, text, says):
    client, runner, state = front
    state["talk"]["said"] += [{"at": None, "who": "applied", "text": "Applied"}, {"at": None, "who": "undone", "text": text}]
    runner.queue_result(RunResult(0, stdout=json.dumps({"message": "What the verb says."})))
    answer = client.post(f"/you/talk/{state['talk']['id']}/undo?view=panel", headers=HX).text
    marks = re.findall(r'<li class="said said-mark">([^<]*)</li>', answer)
    assert marks == ["You applied the change", says] and "What the verb says." in answer


REWRITTEN = "Self-learn has rewritten this finding since you opened it."


@pytest.mark.js
def test_words_typed_under_one_question_are_never_sent_under_another(page, talkable):  # noqa: F811
    page.goto(talkable.url + "/you")
    old = copy.deepcopy(talkable.read["page"]["open"])
    box = page.locator(".find-say textarea")
    box.fill("Yes, before June.")
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    new = {"version": 2, "headline": "Now you plant only in June.", "settle": {"text": "Should all trays stay inside until July?", "question": "open"}}
    talkable.read["page"]["open"].update(copy.deepcopy(new))
    talkable.read["page"]["findings"][0].update(version=2, headline=new["headline"])
    page.evaluate("document.dispatchEvent(new CustomEvent('self-learn:refresh', {cancelable: true}))")
    notice = page.locator(".find-stale")
    expect(notice).to_be_visible()
    expect(notice).to_contain_text(REWRITTEN)
    # All of it is still the finding they were reading.
    expect(page.locator(".find-panel h2")).to_have_text(old["headline"])
    expect(page.locator(".find-heads a").first).to_contain_text(old["headline"])
    expect(page.locator(".find-settle")).to_contain_text(old["settle"]["text"])
    page.get_by_role("button", name="Send", exact=True).click()
    box.press("Control+Enter")
    settled(page)
    assert posts == [] and box.input_value() == "Yes, before June."
    notice.get_by_role("button", name="Show the finding as it is now").click()
    expect(page.locator(".find-panel h2")).to_have_text(new["headline"])
    expect(page.locator(".find-settle")).to_contain_text(new["settle"]["text"])
    expect(box).to_have_value("Yes, before June.")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator(".mid-talk [data-live]")).to_be_visible()


def _rewrite(world, headline: str = "Now you plant only in June.") -> str:
    """Self-learn writes the open finding anew."""
    world.read["page"]["open"].update(version=2, headline=headline)
    return headline


def _refresh(page):
    page.evaluate("document.dispatchEvent(new CustomEvent('self-learn:refresh', {cancelable: true}))")


#: Storage as when it is full: every write is refused.
REFUSING = "Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); };"


@pytest.mark.js
def test_words_the_browser_cannot_keep_are_not_left_behind(page, talkable):  # noqa: F811
    page.add_init_script(REFUSING)
    page.goto(talkable.url + "/you")
    here = page.url
    old = talkable.read["page"]["open"]["headline"]
    box, notice = page.locator(".find-say textarea"), page.locator(".find-stale")
    box.fill("The beans went first.")
    new = _rewrite(talkable)
    _refresh(page)
    notice.get_by_role("button", name="Show the finding as it is now").click()
    expect(notice).to_contain_text("This browser could not keep your words. Copy them before you open the finding as it is now.")
    assert "Your words are kept" not in notice.inner_text()
    settled(page)
    assert page.url == here and box.input_value() == "The beans went first."
    expect(page.locator(".find-panel h2")).to_have_text(old)
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    page.get_by_role("button", name="Send", exact=True).click()
    settled(page)
    assert posts == []
    # They have copied them: it opens.
    notice.get_by_role("button", name="I have copied them, show the finding").click()
    expect(page.locator(".find-panel h2")).to_have_text(new)


@pytest.mark.js
def test_what_came_of_taking_it_back_is_said_once(page, talkable):  # noqa: F811
    full = you_findings_view.FULL
    talkable.read["page"]["findings"].pop(0)
    talkable.read["page"]["open"].update(on_page=False, came_of="The page is full. You can still read this finding here.",
                                         can={"put_away": False, "back": False})
    page.goto(f"{talkable.url}/you/findings/{ONE[0]}?back=full")
    notes = page.locator(".find-notes")
    expect(notes).to_have_text(full)
    talkable.read["page"]["open"].update(came_of="You put this away today.", can={"put_away": False, "back": True})
    _refresh(page)
    expect(notes).to_have_text("You put this away today.")
    page.reload()
    expect(notes).to_have_text("You put this away today.")


@pytest.mark.js
@pytest.mark.parametrize("opened", (0, 3, None))
def test_long_headlines_are_stepped_whole_beside_the_panel(page, talkable, opened):  # noqa: F811
    data = talkable.read["page"] = _longest()
    flowers = ("When you bought " + "chrysanthemums, " * 20)[:179] + "."
    for n, finding in enumerate(data["findings"]):
        finding.update(headline=f"{n + 1}. {flowers}"[:180], talking=True)
    data["findings"][0]["id"] = "find-00000009"
    data["notice"] = " ".join([TWO_LINES] * 3)
    if opened is None:
        data["open"] = None  # an address with no finding
    else:
        # The one they talked about has left the page, and a link to it stands below.
        data["open"].update(id=ONE[0] if opened == 0 else data["findings"][3]["id"], on_page=opened == 3)
        talkable.talked()
    page.goto(f"{talkable.url}/you/findings/{data['open']['id'] if data['open'] else 'find-0000dead'}")
    settled(page)
    heads = page.locator(".find-heads a")
    if opened == 3:  # the open one is on the step shown
        expect(heads.nth(3)).to_be_visible()
        page.locator(".find-list .fit-step").first.click()
    seen = set()
    while True:
        settled(page)
        assert page.evaluate("document.documentElement.scrollHeight") <= 1350
        for n in range(4):
            if heads.nth(n).is_visible():
                seen.add(n)
                assert " ".join(heads.nth(n).inner_text().split()).count("chrysanthemums") >= 9  # whole
        expect(page.locator(".find-list").get_by_role("link", name="Everything self-learn has concluded about you")).to_be_visible()
        if opened == 0:
            expect(page.locator(".find-talked a")).to_be_visible()
        on = page.locator(".find-list .fit-step").last
        assert on.is_visible()
        if on.get_attribute("aria-disabled") == "true":
            break
        on.click()
    assert seen == {0, 1, 2, 3}
    page.set_viewport_size({"width": 430, "height": 900})
    page.goto(talkable.url + "/you")
    settled(page)
    assert all(heads.nth(n).is_visible() for n in range(4))


@pytest.mark.js
@pytest.mark.parametrize("width", (1440, 430))
def test_the_first_step_of_a_change_begins_with_its_words(page, talkable, width):  # noqa: F811
    talkable.read["page"] = _longest()
    talkable.read["page"]["open"].update(id=ONE[0], on_page=False)
    talkable.talked(draft=_changes(5, 1), outcomes={"note": _long(300, "All"), "examples": [
        {"source": None, "date": None, "situation": _long(400, "Example"), "now": _long(400), "then": _long(400), "effect": "changes"}] * 2})
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{talkable.url}/you/findings/{ONE[0]}")
    view = page.locator(LEFT)
    expect(view.locator("[data-one-count]")).to_contain_text("Part 1 of ")

    def through():
        """To the last part of this one."""
        on = view.locator(".step-on")
        while on.inner_text() == "Next part" and on.get_attribute("aria-disabled") != "true":
            on.click()

    for n in range(2):
        settled(page)
        expect(view.locator("[data-one-kind]")).to_have_text("Reworded")
        assert view.locator(".side-holds").inner_text().startswith(CHANGES[n][0].rstrip("."))
        # "Now" stands on the conclusion itself, so the two cannot be parted.
        title = view.locator(".change-card.on .change-was .change-title")
        assert title.evaluate("e => getComputedStyle(e, '::before').content") == '"Now"'
        through()
        view.locator(".step-on").click()
    page.get_by_role("button", name="What agents would do", exact=True).click()
    for n in range(2):
        settled(page)
        expect(view.locator("[data-one-kind]")).to_contain_text("Would change")
        assert view.locator(".side-holds").inner_text().startswith("Example")
        through()
        if n == 0:
            view.locator(".step-on").click()


@pytest.mark.js
def test_a_send_that_crossed_with_a_rewriting_is_held_until_they_have_looked(page, talkable):  # noqa: F811
    """Nothing told the page: the server finds another version than the one on it."""
    page.goto(talkable.url + "/you")
    posts = []
    page.on("request", lambda r: posts.append(r.post_data) if r.method == "POST" else None)
    talkable.read["page"]["open"].update(version=2, headline="Now you plant only in June.")
    box = page.locator(".find-say textarea")
    box.fill("Yes, before June.")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator(".find-stale")).to_be_visible()
    expect(page.locator(".find-line")).to_be_empty()
    page.get_by_role("button", name="Send", exact=True).click()
    settled(page)
    assert len(posts) == 1 and "version=1" in posts[0] and box.input_value() == "Yes, before June."
    assert not talkable.app.state.runner.calls  # nothing was begun
    page.get_by_role("button", name="Show the finding as it is now").click()
    expect(page.locator(".find-panel h2")).to_have_text("Now you plant only in June.")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator(".mid-talk [data-live]")).to_be_visible()


@pytest.mark.js
def test_a_refresh_brings_the_notice_the_date_and_where_it_stands_together(page, talkable):  # noqa: F811
    talkable.talked()
    page.goto(talkable.url + "/you")
    headline = talkable.read["page"]["open"]["headline"]
    page.locator(".find-say textarea").fill("Half a tho")
    talkable.read["page"]["notice"] = STATES["failed"]
    talkable.read["page"]["findings"].pop(0)
    talkable.read["page"]["findings"][0]["at"] = "2026-12-20T10:00:00Z"
    talkable.read["page"]["open"].update(state="made_way", on_page=False, came_of="This made way for another finding.",
                                         can={"put_away": False, "back": False})
    page.evaluate("document.dispatchEvent(new CustomEvent('self-learn:refresh', {cancelable: true}))")
    expect(page.locator(".find-notice")).to_have_text(STATES["failed"])
    # A date outside the current year is shown with its year.
    year = "" if datetime.now().year == 2026 else " 2026"
    expect(page.locator(".find-top")).to_contain_text(f"on 20 December{year}.")
    expect(page.locator(".find-kicker")).to_contain_text("An earlier finding, written on ")
    expect(page.locator(".find-notes")).to_contain_text("This made way for another finding.")
    expect(page.locator(".find-stale")).to_be_hidden()
    expect(page.locator(".find-say textarea")).to_have_value("Half a tho")
    # The conversation is still a step away when the panel is not on the screen.
    page.set_viewport_size({"width": 430, "height": 900})
    expect(page.locator(".find-panel")).to_be_hidden()
    page.locator(".find-list").get_by_role("link", name=headline).click()
    page.wait_for_url(f"**/you/findings/{ONE[0]}")
    expect(page.locator(".mid-talk")).to_contain_text(SAID[1]["text"])


@pytest.mark.js
def test_a_refused_move_says_so_in_its_place_and_can_be_tried_again(page, talkable):  # noqa: F811
    page.goto(talkable.url + "/you")
    answers = [(409, "This finding is already off the page."), (500, "")]
    page.route("**/put-away", lambda route: route.fulfill(status=answers[0][0], content_type="text/plain", body=answers.pop(0)[1]))
    acts = page.locator(".find-acts")
    acts.get_by_role("button", name="Take this off the page").click()
    expect(acts.get_by_role("alert")).to_have_text("This finding is already off the page.")
    expect(page.locator(".find-hint")).to_be_visible()
    acts.get_by_role("button", name="Try again").click()
    expect(acts.get_by_role("alert")).to_have_text("That did not work just now.")
    # And a message that was refused leaves the sentence about Apply where it is.
    page.route("**/you/talk/start*", lambda route: route.fulfill(status=409, content_type="text/plain", body="Two other answers are being written."))
    page.locator(".find-say textarea").fill("Is that so?")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator(".find-line")).to_contain_text("Two other answers are being written.")
    expect(page.locator(".find-hint")).to_be_visible()


def _steps(page, on, most: int = 80):
    """Steps through a part of the page, from where it is to its end."""
    for _ in range(most):
        settled(page)
        yield
        more = on.locator(".step-on:visible, .fit-step:last-child:visible").last
        if not more.count() or more.get_attribute("aria-disabled") == "true":
            return
        more.click()
    raise AssertionError("it never ends")


@pytest.mark.js
@pytest.mark.parametrize("talking", (False, True))
def test_the_whole_legend_can_be_read_and_the_chosen_row_stands_by_its_slice(page, talkable, talking):  # noqa: F811
    talkable.read["page"] = _longest()
    talkable.read["page"]["open"].update(id=ONE[0], conversation=None)
    if talking:
        talkable.talked()
    page.goto(talkable.url + "/you")
    settled(page)
    shown = page.locator(".ex.on")
    for n in (0, 1):
        words = talkable.read["page"]["open"]["exhibits"][0]["slices"][n]["words"]
        page.locator(".ex.on button[data-slice]").nth(n).evaluate("b => b.click()")
        settled(page)
        first = shown.locator(".fit-step").first
        while first.count() and first.is_visible() and first.get_attribute("aria-disabled") != "true":
            first.click()
        settled(page)
        if not shown.locator("svg.pie").is_visible():  # what it is about, at its longest, has a step of its own
            shown.locator(".fit-step").last.click()
        # The pie, and beside it what the chosen slice is, whole.
        expect(shown.locator("svg.pie")).to_be_visible()
        beside = shown.locator(".pie-chosen:visible, .pie-key [aria-pressed=true]:visible").first
        assert words in " ".join(beside.inner_text().split())
        read = ""
        for _ in _steps(page, shown):
            assert page.evaluate(WRONG) == []
            read += " " + page.evaluate("""() => [...document.querySelectorAll(".ex.on .pie-key li")].map(e => e.innerText).join(" ")""")
        assert words in " ".join(read.split())


@pytest.mark.js
def test_words_without_a_space_wrap_and_are_read_to_their_end(page, talkable):  # noqa: F811
    talkable.talked()
    link = "https://garden.example/" + "beanrow" * 560 + "THE-END"
    talkable.talks[ONE[1]]["said"] = [{**SAID[0], "text": link}, SAID[1]]
    page.goto(talkable.url + "/you")
    settled(page)
    log = page.locator(".mid-talk")
    back = log.get_by_role("button", name="Earlier")
    while back.get_attribute("aria-disabled") != "true":
        back.click()
    read = ""
    for _ in _steps(page, log):
        assert page.evaluate(WRONG) == []
        read += log.inner_text().replace("\n", "")
    assert "THE-END" in read


@pytest.mark.js
def test_one_row_steps_through_a_change_and_on_to_the_next(page, talkable):  # noqa: F811
    draft = _changes(3)
    draft["cards"][0]["after"][0]["because"] = " ".join(f"Reason {n} is that the ground was warm by then." for n in range(40))
    talkable.talked(draft=draft, outcomes={"note": None, "examples": [
        {"source": None, "date": None, "situation": f"Example {n}.", "now": "Wait.", "then": "Sow.", "effect": "changes"} for n in (1, 2)]})
    page.goto(talkable.url + "/you")
    settled(page)
    row = page.locator(f"{LEFT} .one-at")
    expect(row).to_contain_text("Change 1 of 3 · Part 1 of ")
    assert page.locator(f"{LEFT} .fit-step:visible").count() == 0  # there is one stepper
    expect(page.get_by_role("button", name="Apply all 3 changes")).to_be_visible()
    parts = int(row.locator("[data-one-count]").inner_text().split()[-1])
    seen, named = "", 0
    for n in range(1, parts):
        seen += page.locator(".side-view.on .side-holds").inner_text()
        row.get_by_role("button", name="Next part", exact=True).click()
        expect(row).to_contain_text(f"Change 1 of 3 · Part {n + 1} of {parts}")
        if page.locator(".side-view.on .side-holds").inner_text().startswith("Reason"):
            expect(page.locator(".side-view.on [data-carry-slot]")).to_have_text("After this change, continued")
            named += 1
    seen += page.locator(".side-view.on .side-holds").inner_text()
    assert all(f"Reason {n} is" in seen for n in range(40)) and named > 1
    row.get_by_role("button", name="Next change", exact=True).click()
    expect(row.locator("[data-one-count]")).to_have_text("Change 2 of 3")
    expect(page.get_by_text(CHANGES[1][1])).to_be_visible()
    # Back again: to the end of the one before.
    row.get_by_role("button", name="Previous change", exact=True).click()
    expect(row).to_contain_text(f"Change 1 of 3 · Part {parts} of {parts}")
    row.get_by_role("button", name="Previous part", exact=True).click()
    expect(row).to_contain_text(f"Part {parts - 1} of {parts}")
    page.get_by_role("button", name="What agents would do", exact=True).click()
    expect(row.locator("[data-one-count]")).to_have_text("Example 1 of 2")
    row.get_by_role("button", name="Next example", exact=True).click()
    expect(page.get_by_text("Example 2.", exact=True)).to_be_visible()


@pytest.mark.js
@pytest.mark.parametrize("width", (1440, 430))
def test_what_agents_would_do_is_offered_in_the_panel_when_it_was_not_worked_out(page, talkable, width, monkeypatch):  # noqa: F811
    talkable.talked(draft=_changes(1), outcomes=None)
    full = [True]
    monkeypatch.setattr(talkable.ask, "refusal", lambda key: "busy" if full[0] else None)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{talkable.url}/you/findings/{ONE[0]}")
    page.get_by_role("button", name="What agents would do", exact=True).click()
    out = page.locator("[data-talk-region=outcomes]")
    offer = out.get_by_role("button", name="Work out what this draft would change")
    expect(offer).to_be_visible()
    expect(out.get_by_text("Two other answers are being written elsewhere just now.")).to_be_visible()
    settled(page)  # a phone's page is longer than a screen and a half in every state
    assert [w for w in page.evaluate(WRONG) if width > 430 or not w.startswith("tall")] == []
    full[0] = False
    offer.click()
    expect(out).to_have_attribute("data-state", "running")
    talkable.run(talkable.ask.stop(f"outcomes:{ONE[1]}"))
    expect(out.get_by_text("Self-learn set this aside to answer you.")).to_be_visible()
    expect(offer).to_be_visible()
    # And before the script has run, or without it, the page says the same.
    said = page.request.get(page.url).text()
    assert "Self-learn set this aside to answer you." in said and "has not proposed a change yet" not in said


@pytest.mark.js
def test_every_part_of_a_message_says_who_said_it(page, talkable):  # noqa: F811
    talkable.talked()
    talkable.talks[ONE[1]]["said"] = [{**SAID[i], "text": " ".join(f"{who} sentence {n} is about the beans and the wall." for n in range(60))}
                                      for i, who in enumerate(("Owner", "Agent"))]
    page.goto(talkable.url + "/you")
    settled(page)
    log, slot = page.locator(".mid-talk"), page.locator(".mid-said [data-carry-slot]")
    expect(slot).to_have_text("Self-learn, continued")
    expect(slot).to_be_visible()
    count = log.locator(".fit-bar")
    assert "Conversation, part " in page.evaluate("getComputedStyle(document.querySelector('.mid-said .fit-count'), '::before').content")
    back = log.get_by_role("button", name="Earlier")
    names = {"Owner": "You", "Agent": "Self-learn"}
    for _ in range(20):
        settled(page)
        text = log.inner_text().strip()
        first = next(w for w in text.split() if w in names) if not text.startswith(tuple(names.values())) else None
        expect(slot).to_have_text(f"{names[first]}, continued" if first else "")
        if back.get_attribute("aria-disabled") == "true":
            break
        back.click()
    else:
        raise AssertionError("it never ends")
    assert count.is_visible() and text.startswith("You")


@pytest.mark.js
def test_a_phone_keeps_the_date_and_what_went_wrong_with_the_finding(page, talkable):  # noqa: F811
    talkable.read["page"]["notice"] = STATES["failed"]
    page.set_viewport_size({"width": 430, "height": 900})
    page.goto(f"{talkable.url}/you/findings/{ONE[0]}")
    expect(page.locator(".find-notice")).to_be_visible()
    expect(page.locator(".find-panel .find-kicker")).to_have_text(f"Written on {you_findings_view.day(talkable.read['page']['open']['at'])}")
    expect(page.locator(".find-panel .find-kicker")).to_be_visible()
    expect(page.locator(".find-list")).to_be_hidden()
    # The row of the changes keeps to one line, whatever its buttons say.
    talkable.talked(draft=_changes(5, 1))
    page.reload()
    row = page.locator(f"{LEFT} .one-at")
    expect(row).to_contain_text("Change 1 of 5 · Part 1 of ")
    for _ in range(12):
        settled(page)
        assert row.bounding_box()["height"] < 30 and page.evaluate("document.documentElement.scrollWidth") <= 430
        row.locator(".step-on").click()
