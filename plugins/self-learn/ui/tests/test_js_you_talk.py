"""The conversation script in a browser: on its own page, and mounted inside
another one (``SelfLearnTalk.mount``), one after the other. A real server with a
made-up model and the fake turn runner. Everything here is invented."""

from __future__ import annotations

import asyncio
import copy
import json
import re
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn

from browser_page import PATIENCE, events_in, stop_clock, stream_up, until, watch_stream
from conftest import _browser_or_sentinel
from self_learn_ui import ledger
from self_learn_ui.app import create_app
from self_learn_ui.ask_runner import FakeAskRunner
from self_learn_ui.env import EnvConfig
from self_learn_ui.runner import FakeRunner, RunResult
from self_learn_ui.sse import AppEventHub

import you_fixture
from test_you_talk import DISCUSSION

expect = pytest.importorskip("playwright.sync_api").expect
pytestmark = pytest.mark.js

TOKEN = "js-you-talk-token"
#: What the page at /you is drawn from, as both packages have it.
FINDINGS = json.loads((Path(__file__).resolve().parents[4] / "docs/specs/self-learn/fixtures/user-findings.json").read_text())
#: Two findings and the conversation about each.
ONE, TWO = ("find-00000001", "disc-00000001"), ("find-00000002", "disc-00000002")


def _findings(home, *, open_id=None, view="page", before=None) -> dict:
    """The example; only its own open finding is open in it."""
    data = copy.deepcopy(FINDINGS[view])
    if open_id not in (None, FINDINGS["page"]["open"]["id"]):
        data["open"] = None
    return data


def _empty(disc: str, finding: str) -> dict:
    return {"id": disc, "about": {"kind": "finding", "ref": finding, "text": "A finding."},
            "started": "2026-12-26T10:00:00Z", "said": [], "draft": None, "outcomes": None, "can_undo": False}


class Verbs(FakeRunner):
    """``discuss start`` finds a finding's one conversation by its ref."""

    async def run(self, argv: list[str]) -> RunResult:
        self.calls.append(list(argv))
        ref = next((a.removeprefix("--ref=") for a in argv if a.startswith("--ref=")), None)
        disc = {f: d for f, d in (ONE, TWO)}.get(ref or "", DISCUSSION["id"])
        return RunResult(0, stdout=json.dumps({"discussion": disc, "message": "Done."}))


@pytest.fixture
def world(tmp_path, monkeypatch):
    talks = {DISCUSSION["id"]: copy.deepcopy(DISCUSSION), ONE[1]: _empty(ONE[1], ONE[0]), TWO[1]: _empty(TWO[1], TWO[0])}
    monkeypatch.setattr(ledger, "user_discussion", lambda home, disc: copy.deepcopy(talks[disc]))
    monkeypatch.setattr(ledger, "user_model", lambda home: you_fixture.user_model())
    monkeypatch.setattr(ledger, "user_findings", _findings)
    home = tmp_path / "home"
    home.mkdir()
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    env = EnvConfig(self_learn_home=home, ui_port=port, ui_browser=None, pane_model="m",
                    pane_budget_usd=1.0, pane_max_turns=5, pane_engine="sdk")
    hub = AppEventHub()
    ask = FakeAskRunner(publish=hub.publish_nowait, hold=True)
    ask.command_script = [{"ev": "done", "text": ""}]
    app = create_app(env=env, token=TOKEN, runner=Verbs(), app_hub=hub, start_watcher=False, ask_runner=ask)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    loop = asyncio.new_event_loop()

    def serve() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(server.serve(sockets=[listener]))

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    until = time.monotonic() + 15
    while not server.started:
        assert time.monotonic() < until, "in-process uvicorn never started"
        time.sleep(0.02)

    def run(coro):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(PATIENCE)

    async def end(key: str) -> None:
        ask.release(key)
        await ask.wait(key)

    def publish(event: dict) -> None:
        loop.call_soon_threadsafe(hub.publish_nowait, event)

    def answer(disc: str, text: str, said: str) -> None:
        """The turn ends: what was said and the reply are in the ledger."""
        talks[disc]["said"] += [{"at": "2026-12-26T10:01:00Z", "who": "you", "text": said, "problem": None},
                                {"at": "2026-12-26T10:01:20Z", "who": "agent", "text": text, "problem": None}]
        run(end(f"talk:{disc}"))

    try:
        yield SimpleNamespace(url=f"http://127.0.0.1:{port}", app=app, ask=ask, talks=talks, answer=answer,
                              release=lambda key: run(end(key)), publish=publish, run=run)
    finally:
        for task in list(ask._release):  # noqa: SLF001 - nothing may hold the server open
            loop.call_soon_threadsafe(ask.release, task)
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture(scope="module")
def browser(_browser_gate):
    yield from _browser_or_sentinel(_browser_gate)


#: Counts the page's requests on their way: one is over when what the page does
#: with its answer is done, and has asked for whatever it asks for next.
FLYING = """(() => { window.flying = 0; const real = window.fetch;
  window.fetch = async (...what) => {
    window.flying += 1;
    try {
      const answer = await real(...what), text = await answer.text();
      answer.text = async () => text;
      answer.json = async () => JSON.parse(text);
      return answer;
    } finally {
      const turn = new MessageChannel();
      turn.port1.onmessage = () => { window.flying -= 1; };
      turn.port2.postMessage(0);
    }
  }; })()"""


@pytest.fixture
def page(browser, world):
    """A page whose time stands still: its clocks (a look every four seconds, a
    second try after three, "Yes, empty it" for five) ring in ``_pass`` only."""
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    pg = context.new_page()
    pg.errors = []
    pg.held = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    watch_stream(pg)
    pg.add_init_script(FLYING)
    stop_clock(pg)
    pg.goto(f"{world.url}/?token={TOKEN}")
    try:
        yield pg
        assert pg.errors == []
    finally:
        context.close()


def _quiet(page) -> None:
    """Every answer the test does not hold back has come and been dealt with."""
    until(page, lambda: page.evaluate("window.flying") == sum(h.back for h in page.held), "a request never ended")


def _pass(page, seconds: float, true=None) -> None:
    """So many seconds go by for the page, each answer let in as it comes; or
    fewer, when what they are to bring is *true* before."""
    for _ in range(round(seconds * 2)):
        _quiet(page)
        if true and true():
            return
        page.clock.run_for(500)
    _quiet(page)
    assert true is None or true(), f"not within {seconds} s of the page's time"


#: A page of ours with nothing of a conversation on it, and room for one.
ROOM = """() => {
  document.querySelector("main").innerHTML = `<div id="room">
    <div data-talk-region="log" data-talk-load></div><div data-talk-region="draft"></div><div data-talk-region="acts"></div><div data-talk-region="outcomes"></div>
    <div data-talk-form><textarea></textarea><button type="button" data-talk-send>Send</button><p data-talk-line></p></div>
    <div data-talk-announce></div></div>`;
  window.swaps = [];
}"""
MOUNT = """([ref, disc]) => { window.live = SelfLearnTalk.mount(document.getElementById("room"),
  {disc, about: "finding", ref, view: "panel", onSwap: now => window.swaps.push(now)}); }"""


def _room(page, world, stream: bool = True):
    page.goto(world.url + "/you/model")
    if stream:
        stream_up(page, world.publish)
    page.evaluate(ROOM)
    page.add_script_tag(url="/static/you-talk.js")


def test_the_page_of_a_conversation_talks_through_the_same_script(page, world):
    disc = DISCUSSION["id"]
    page.goto(f"{world.url}/you/talk/{disc}")
    stream_up(page, world.publish)
    box = page.locator("#talk-text")
    box.fill("One more thing")
    box.press("Control+Enter")
    expect(page.locator("#talk-log [data-live]")).to_be_visible()
    expect(box).to_have_value("")
    expect(page.locator("#talk-log")).to_contain_text("One more thing")
    # The reply comes in over the app's own event stream.
    world.publish({"type": "talk", "item": f"talk:{disc}", "ev": "delta", "text": "Here is what I "})
    expect(page.locator("[data-live-reply]")).to_have_text("Here is what I ")
    world.answer(disc, "Here is what I think.", "One more thing")
    expect(page.locator("#talk-log .said-it").last).to_contain_text("Here is what I think.")
    expect(page.locator("[data-talk-send]")).to_be_enabled()
    page.get_by_role("button", name="Apply these changes").click()
    expect(page.locator(".talk-applied")).to_contain_text("What self-learn concludes now")
    expect(page.locator(".talk-applied")).to_be_focused()


@pytest.mark.parametrize("went", [True, False])
def test_words_from_the_box_on_the_model_s_page_are_in_the_talk_or_its_box(page, world, monkeypatch, went):
    if not went:
        monkeypatch.setattr(world.ask, "refusal", lambda key: "busy")
    page.goto(world.url + "/you/model")
    page.locator("#you-talk-text").fill("Why so careful?")
    page.locator('[data-you-act="talk-all"]').click()
    page.wait_for_url(f"**/you/talk/{DISCUSSION['id']}")
    expect(page.locator("#talk-text")).to_have_value("" if went else "Why so careful?")
    expect(page.get_by_text("Why so careful?")).to_have_count(1 if went else 0)


def test_an_old_link_to_the_front_leads_to_that_conclusion(page, world, monkeypatch):
    model = you_fixture.user_model()
    model["argued"] = [{"id": "chal-0a1b2c3d", "was": "You sand everything twice.", "now": "You sand once."}]
    monkeypatch.setattr(ledger, "user_model", lambda home: model)
    page.goto(world.url + "/you#belief-um-a102")
    page.wait_for_url("**/you/model/um-a102")
    # Every place the page ever had a link to, by the page that has it now.
    for old, heading in {
            "portrait": "How self-learn describes you", "unsure": "2 things self-learn cannot", "questions": "2 things self-learn cannot",
            "foresight": "Self-learn predicted 30", "predictions": "Self-learn predicted 30", "told": "What you told", "told-fold": "What you told",
            "dropped-fold": "Conclusions self-learn has dropped", "dropped": "Conclusions self-learn has dropped", "argued": "Self-learn changed",
            "changed": "Self-learn changed", "conversations": "Your conversations", "how-you-decide": "How you decide", "noticed": "Through the year",
            "noticed-2": "Beds and paths", "belief-um-a102": you_fixture.PRINCIPLES[1]["title"]}.items():
        for front in ("/you", "/you/model"):  # where it was at first, and where it was after that
            page.goto("about:blank")
            page.goto(f"{world.url}{front}#{old}")
            shown = page.locator("#open-h" if heading in ("How you decide", "Beds and paths", "Through the year") else "h1")
            expect(shown).to_contain_text(heading)
    # A link pressed on the index itself, and one to what is on it.
    page.goto(world.url + "/you/model")
    page.evaluate("location.hash = 'noticed-3'")
    expect(page.locator("#open-h")).to_have_text("Birds and beasts")
    # Where a page stays, its script has run once it is loaded, and leaving is told at once.
    page.add_init_script("window.left = []; navigation.addEventListener('navigate', e => window.left.push(e.destination.url));")
    page.goto(world.url + "/you/model#you-talk-form")
    assert page.evaluate("window.left") == [] and page.url.endswith("/you/model#you-talk-form")
    page.goto("about:blank")
    page.goto(world.url + "/you#you-talk-form")
    page.wait_for_url("**/you/model#you-talk-form")
    expect(page.locator("#you-talk-text")).to_be_visible()
    # What no page ever had stays where it is, on the finding that is open.
    page.goto("about:blank")
    page.goto(world.url + "/you#something-else")
    expect(page.locator("main")).to_contain_text(FINDINGS["page"]["open"]["headline"])
    assert page.evaluate("window.left") == [] and page.url.endswith("/you#something-else")


def test_the_first_words_start_the_conversation_where_the_finding_stands(page, world):
    _room(page, world)
    # Nothing is bound before it is mounted.
    page.locator("#room textarea").fill("Is that so?")
    page.locator("[data-talk-send]").click()
    assert world.app.state.runner.calls == []
    page.locator("#room textarea").fill("")
    page.evaluate(MOUNT, [ONE[0], None])
    page.locator("#room textarea").fill("Is that so?")
    page.locator("[data-talk-send]").click()
    expect(page.locator("#room [data-live]")).to_be_visible()
    assert page.url == world.url + "/you/model"
    assert page.evaluate("window.swaps.at(-1)") == {
        "disc": ONE[1], "regions": ["log", "draft", "acts", "outcomes"], "running": True, "draft": None, "moved": False}
    world.talks[ONE[1]]["draft"] = copy.deepcopy(DISCUSSION["draft"])
    world.answer(ONE[1], "It is.", "Is that so?")
    expect(page.locator("#room .said-it").last).to_contain_text("It is.")
    expect(page.locator("#room [data-talk-post=apply]")).to_be_visible()
    now = page.evaluate("window.swaps.find(s => s.moved)")
    assert now["draft"] == 3 and now["running"] is False
    assert len(_starts(world)) == 1  # the press before it was mounted sent nothing, not even late


def test_after_unmount_the_first_conversation_changes_nothing_in_the_second(page, world):
    _room(page, world)
    page.evaluate(MOUNT, [ONE[0], ONE[1]])
    box, send = page.locator("#room textarea"), page.locator("[data-talk-send]")
    box.fill("To the first")
    send.click()
    expect(page.locator("#room [data-live]")).to_be_visible()
    # Mounted, the first one's events do reach it.
    delta = "([disc, text]) => document.dispatchEvent(new CustomEvent('self-learn:sse', " \
            "{detail: {type: 'talk', item: 'talk:' + disc, ev: 'delta', text}}))"
    page.evaluate(delta, [ONE[1], "First words."])
    expect(page.locator("#room [data-live-reply]")).to_have_text("First words.")

    page.evaluate("window.live.unmount()")
    page.evaluate(ROOM)
    page.evaluate(MOUNT, [TWO[0], TWO[1]])
    expect(page.locator("#room ol.talk")).to_be_attached()  # its own conversation, asked for on mounting
    page.evaluate("window.swaps = []")
    before = page.evaluate("document.getElementById('room').innerHTML")
    asked = []
    page.on("request", lambda r: asked.append(r.url) if ONE[1] in r.url else None)
    page.evaluate(delta, [ONE[1], "Later words."])
    world.answer(ONE[1], "The first one's answer.", "To the first")
    page.evaluate("disc => document.dispatchEvent(new CustomEvent('self-learn:sse', "
                  "{detail: {type: 'talk', item: 'talk:' + disc, ev: 'end'}}))", ONE[1])
    events_in(page, world.publish)
    # Longer than its fallback clock (4 s), which must have stopped too.
    _pass(page, 5)
    assert page.evaluate("document.getElementById('room').innerHTML") == before
    assert page.evaluate("window.swaps") == [] and asked == []
    # One press sends once, to the second.
    calls = len(world.ask.command_calls)
    box.fill("To the second")
    send.click()
    expect(page.locator("#room [data-live]")).to_be_visible()
    assert [k for k, _ in world.ask.command_calls[calls:]] == [f"talk:{TWO[1]}"]


@pytest.mark.parametrize("disc", [ONE[1], None])
def test_refused_words_stay_through_another_finding_and_go_once_taken(page, world, disc):
    _room(page, world)
    page.evaluate(MOUNT, [ONE[0], disc])
    box, line = page.locator("#room textarea"), page.locator("[data-talk-line]")
    refuse = lambda route: route.fulfill(status=409, content_type="text/html", body="Two other answers are being written.")
    step = "**/you/talk/start*" if disc is None else f"**/{disc}/say*"
    page.route(step, refuse)
    box.fill("Keep this")
    page.locator("[data-talk-send]").click()
    expect(line).to_contain_text("Two other answers are being written.")
    expect(box).to_have_value("Keep this")

    page.evaluate("window.live.unmount()")
    page.evaluate(MOUNT, [TWO[0], TWO[1]])
    expect(box).to_have_value("")
    expect(line).to_have_text("")
    box.fill("For the other")
    page.evaluate("window.live.unmount()")
    page.evaluate(MOUNT, [ONE[0], disc])
    expect(box).to_have_value("Keep this")

    page.unroute(step)
    page.locator("[data-talk-send]").click()
    expect(page.locator("#room [data-live]")).to_be_visible()
    expect(box).to_have_value("")
    page.evaluate("window.live.unmount()")
    page.evaluate(MOUNT, [ONE[0], ONE[1]])
    expect(box).to_have_value("")


def test_words_taken_after_the_finding_was_left_are_not_kept(page, world):
    """The answer to a send comes when another finding is open: the words went,
    so they are not in the box when the first is opened again."""
    _room(page, world)
    page.evaluate(MOUNT, [ONE[0], ONE[1]])
    held = Held(page, f"**/{ONE[1]}/say*")
    page.locator("#room textarea").fill("On its way")
    page.locator("[data-talk-send]").click()
    page.evaluate("window.live.unmount()")
    page.evaluate(MOUNT, [TWO[0], TWO[1]])
    page.locator("#room textarea").fill("Mine")
    held.wait()
    held.give()
    expect(page.locator("#room textarea")).to_have_value("Mine")
    expect(page.locator("#room [data-live]")).to_have_count(0)
    page.evaluate("window.live.unmount()")
    page.evaluate(MOUNT, [ONE[0], ONE[1]])
    expect(page.locator("#room textarea")).to_have_value("")


# ------------------------------------------ late answers, and a panel used again


class Held:
    """Answers kept back until the test lets them go, in the order it likes."""

    def __init__(self, page, pattern: str) -> None:
        self.page, self.routes, self.kept, self.given = page, [], [], 0
        page.held.append(self)
        page.route(pattern, self._keep)

    def _keep(self, route) -> None:
        self.routes.append(route)
        self.kept.append(None)

    @property
    def back(self) -> int:
        return len(self.routes) - self.given

    def wait(self, n: int = 1) -> None:
        until(self.page, lambda: len(self.routes) >= n, f"{n} requests never came")

    def reach(self, i: int = 0) -> None:
        """Let request *i* reach the server; its answer stays back."""
        self.kept[i] = self.routes[i].fetch()

    def give(self, i: int = 0, **answer) -> None:
        """Its own answer, or the one made up here; returns when the page has it."""
        if self.kept[i] is None and not answer:
            self.reach(i)
        self.given += 1
        self.routes[i].fulfill(**answer or {"response": self.kept[i]})
        _quiet(self.page)


def _swap_to(page, finding: str, disc: str | None) -> None:
    """The next finding, in the same elements."""
    page.evaluate("window.live && window.live.unmount()")
    page.evaluate(MOUNT, [finding, disc])


def _box(page):
    return page.locator("#room textarea")


def _press_send(page):
    page.locator("[data-talk-send]").click()


def _starts(world):
    return [c for c in world.app.state.runner.calls if "start" in c]


def _with_draft(world, *discs: str) -> None:
    for disc in discs:
        world.talks[disc].update(draft=copy.deepcopy(DISCUSSION["draft"]), outcomes=copy.deepcopy(DISCUSSION["outcomes"]),
                                 can_undo=True, said=[{"at": "2026-12-26T10:00:00Z", "who": "you", "text": f"Only in {disc}"},
                                                      {"at": "2026-12-26T10:00:09Z", "who": "agent", "text": "Yes."}])


@pytest.mark.parametrize("disc", [TWO[1], None])
def test_a_panel_used_again_offers_nothing_of_the_one_before(page, world, disc):
    _with_draft(world, *(d for _, d in (ONE, TWO)))
    _room(page, world)
    page.evaluate(MOUNT, list(ONE))
    apply = page.locator("[data-talk-post=apply]")
    expect(apply).to_be_visible()
    held = Held(page, f"**/{TWO[1]}/parts*")
    _swap_to(page, TWO[0], disc)
    room = page.locator("#room")
    expect(room).not_to_contain_text(ONE[1])
    assert page.locator("#room [data-talk-region] button:enabled").count() == 0
    assert page.locator("#room [data-talk-region]").count() == 4
    # Even a button put there by hand does nothing before its parts are in.
    page.evaluate("""() => document.querySelector('[data-talk-region=draft]').insertAdjacentHTML(
      'beforeend', '<button type="button" id="stray" data-talk-post="apply" data-draft-n="3">Apply</button>')""")
    page.locator("#stray").click()
    if disc:
        held.wait()
    _quiet(page)
    assert not [c for c in world.app.state.runner.calls if "apply" in c]
    if disc:
        held.give()
        expect(room).to_contain_text(f"Only in {TWO[1]}")
        apply.click()
        expect(page.locator(".change-done")).to_be_visible()
        assert [c[3] for c in world.app.state.runner.calls if "apply" in c] == [TWO[1]]


def test_a_conversation_that_cannot_be_read_says_so_and_is_asked_for_again(page, world, monkeypatch):
    real = ledger.user_discussion

    def broken(home, disc):
        raise ledger.ReadFailed("busy")

    monkeypatch.setattr(ledger, "user_discussion", broken)
    _with_draft(world, ONE[1])
    _room(page, world)
    page.evaluate(MOUNT, list(ONE))
    line = page.locator("[data-talk-line]")
    expect(line).to_contain_text("could not read this conversation")
    monkeypatch.setattr(ledger, "user_discussion", real)
    _pass(page, 3.5)
    expect(page.locator("#room")).to_contain_text(f"Only in {ONE[1]}")
    expect(line).to_have_text("")


def test_a_text_kept_by_the_page_before_this_one_is_still_in_its_box(page, world):
    disc = DISCUSSION["id"]
    page.evaluate("disc => sessionStorage.setItem('self-learn.you.talk-' + disc, 'Half a thought')", disc)
    page.goto(f"{world.url}/you/talk/{disc}")
    expect(page.locator("#talk-text")).to_have_value("Half a thought")
    # Another conversation about the very same conclusion has a box of its own.
    other = "disc-0000000f"
    world.talks[other] = {**copy.deepcopy(DISCUSSION), "id": other}
    page.goto(f"{world.url}/you/talk/{other}")
    expect(page.locator("#talk-log")).to_contain_text("This is two things.")
    expect(page.locator("#talk-text")).to_have_value("")


@pytest.mark.parametrize("disc", [None, ONE[1]])
@pytest.mark.parametrize("back", ["before", "after"])
def test_coming_back_joins_the_message_still_on_its_way(page, world, disc, back):
    _room(page, world)
    page.evaluate(MOUNT, [ONE[0], disc])
    held = Held(page, "**/you/talk/start*" if disc is None else f"**/{ONE[1]}/say*")
    _box(page).fill("Hi")
    # Pressed twice at once, by hand and by key: it goes once.
    page.evaluate("""() => { const send = document.querySelector('[data-talk-send]'); send.click(); send.click();
      document.querySelector('#room textarea').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', ctrlKey: true, bubbles: true})); }""")
    held.wait()
    _swap_to(page, *TWO)
    _box(page).fill("Hi")  # the same words, for the other
    if back == "after":
        held.give()
        expect(_box(page)).to_have_value("Hi")
        expect(page.locator("[data-talk-send]")).to_be_enabled()
        expect(page.locator("#room [data-live]")).to_have_count(0)
    _swap_to(page, ONE[0], disc)
    if back == "before":
        expect(page.locator("[data-talk-send]")).to_be_disabled()
        _box(page).press("Control+Enter")
        held.give()
    expect(page.locator("#room [data-live]")).to_be_visible()
    expect(page.locator("[data-talk-region=log]")).to_contain_text("Hi")
    expect(_box(page)).to_have_value("")
    assert len(held.routes) == 1 and len(_starts(world)) == (1 if disc is None else 0)
    assert [a for k, a in world.ask.command_calls if k == f"talk:{ONE[1]}"] == [
        ["user-model", "discuss", "say", ONE[1], "--words=Hi", "--stream"]]
    # What was typed for the other is still the other's.
    _swap_to(page, *TWO)
    expect(_box(page)).to_have_value("Hi")


def test_what_is_typed_while_a_message_goes_stays(page, world):
    _room(page, world)
    page.evaluate(MOUNT, [ONE[0], None])
    held = Held(page, "**/you/talk/start*")
    _box(page).fill("First")
    _press_send(page)
    held.wait()
    _box(page).fill("First, and more")
    _swap_to(page, *TWO)
    _swap_to(page, ONE[0], None)
    held.give()
    expect(page.locator("#room [data-live]")).to_be_visible()
    expect(_box(page)).to_have_value("First, and more")
    # Not only in the box: kept, for the next time as well.
    _swap_to(page, *TWO)
    _swap_to(page, *ONE)
    expect(_box(page)).to_have_value("First, and more")


def test_a_slow_first_read_does_not_undo_what_was_sent_after_it(page, world):
    _room(page, world)
    held = Held(page, f"**/{ONE[1]}/parts*")
    page.evaluate(MOUNT, list(ONE))
    held.wait()
    held.reach()  # read while nothing was said yet
    _box(page).fill("Sent")
    _press_send(page)
    expect(page.locator("#room [data-live]")).to_be_visible()
    held.give()
    expect(page.locator("#room [data-live]")).to_be_visible()
    expect(page.locator("[data-talk-region=log]")).to_contain_text("Sent")
    expect(_box(page)).to_have_value("")
    expect(page.locator("[data-talk-line]")).to_have_text("")


def test_a_prediction_asked_for_before_the_talk_went_on_is_not_shown(page, world):
    _with_draft(world, ONE[1])
    world.talks[ONE[1]]["outcomes"] = None
    _room(page, world)
    held = Held(page, f"**/{ONE[1]}/outcomes*")
    page.evaluate(MOUNT, list(ONE))
    held.wait()
    held.reach()
    out = page.locator("[data-talk-region=outcomes]")
    world.talks[ONE[1]].update(draft=None)
    _box(page).fill("Never mind")
    _press_send(page)
    expect(out).to_have_attribute("data-state", "none")
    held.give()
    expect(out).to_have_attribute("data-state", "none")


def test_a_prediction_whose_answer_came_too_late_is_read_again(page, world):
    _with_draft(world, ONE[1])
    world.talks[ONE[1]]["outcomes"] = None
    _room(page, world)
    held = Held(page, f"**/{ONE[1]}/outcomes*")
    page.evaluate(MOUNT, list(ONE))
    held.wait()  # not there yet
    _box(page).fill("Go on")
    _press_send(page)
    expect(page.locator("#room [data-live]")).to_be_visible()
    expect(page.locator("[data-talk-region=outcomes]")).to_have_attribute("data-state", "pending")
    held.give()
    # It was taken, only its answer is too old to show: it is read, not sent again.
    expect(page.locator("[data-talk-region=outcomes]")).to_have_attribute("data-state", "running")
    assert len(held.routes) == 1


@pytest.mark.parametrize("disc", [None, ONE[1]])
def test_a_message_taken_when_the_talk_cannot_be_read_is_not_offered_again(page, world, monkeypatch, disc):
    _room(page, world)
    page.evaluate(MOUNT, [ONE[0], disc])
    if disc:
        expect(page.locator("#room ol.talk")).to_be_attached()
    real = ledger.user_discussion

    def broken(home, disc):
        raise ledger.ReadFailed("busy")

    monkeypatch.setattr(ledger, "user_discussion", broken)
    _box(page).fill("accepted")
    _press_send(page)
    line = page.locator("[data-talk-line]")
    expect(line).to_contain_text("Self-learn has your message")
    expect(_box(page)).to_have_value("")
    monkeypatch.setattr(ledger, "user_discussion", real)
    _pass(page, 3.5)
    expect(page.locator("#room [data-live]")).to_be_visible()
    expect(page.locator("[data-talk-region=log]")).to_contain_text("accepted")
    expect(line).to_have_text("")
    assert len([k for k, _ in world.ask.command_calls if k == f"talk:{ONE[1]}"]) == 1


def test_words_do_not_follow_to_another_finding_when_nothing_can_be_stored(page, world):
    _room(page, world)
    page.evaluate("() => { Storage.prototype.setItem = () => { throw new Error('full'); }; }")
    page.evaluate(MOUNT, list(ONE))
    _box(page).fill("Only for the first")
    _swap_to(page, *TWO)
    expect(_box(page)).to_have_value("")
    _swap_to(page, *ONE)
    expect(_box(page)).to_have_value("Only for the first")


COUNT_CLOCKS = """() => { window.clocks = new Set();
      for (const [set, clear] of [['setTimeout', 'clearTimeout'], ['setInterval', 'clearInterval']]) {
        const make = window[set], end = window[clear];
        window[set] = (act, ms, ...rest) => { const id = make((...a) => { if (set === 'setTimeout') clocks.delete(id); act(...a); }, ms, ...rest);
          if (new Error().stack.includes('you-talk.js')) clocks.add(id); return id; };
        window[clear] = id => { clocks.delete(id); end(id); };
      } }"""


def test_the_clocks_of_a_reply_and_of_an_unread_prediction_end_with_it(page, world):
    _with_draft(world, ONE[1])
    world.talks[ONE[1]]["outcomes"] = None
    _room(page, world)
    page.evaluate(COUNT_CLOCKS)
    lost = []
    page.route(f"**/{ONE[1]}/outcomes*", lambda route: (lost.append(1), route.abort()))
    page.route(f"**/{ONE[1]}/parts*", lambda route: route.abort() if lost else route.continue_())
    with page.expect_event("requestfailed", lambda q: "/parts" in q.url):
        page.evaluate(MOUNT, list(ONE))
    _quiet(page)
    assert page.evaluate("clocks.size") == 2  # the fallback, and the next read
    page.route(f"**/{ONE[1]}/say*", lambda route: route.fulfill(status=200, content_type="text/html", body=(
        '<div data-talk-region="log" data-running data-seconds="0"><p data-live><i data-live-reply></i><i data-live-words></i><i data-live-secs></i></p></div>')))
    _box(page).fill("Go on")
    _press_send(page)
    expect(page.locator("#room [data-live]")).to_be_attached()
    page.clock.run_for(1000)
    expect(page.locator("#room [data-live-secs]")).to_have_text("1 s")
    assert page.evaluate("clocks.size") == 3  # and the seconds of the reply
    page.evaluate("window.live.unmount()")
    assert page.evaluate("clocks.size") == 0


def test_no_clock_outlives_the_conversation(page, world):
    _with_draft(world, ONE[1])
    _room(page, world)
    page.evaluate(COUNT_CLOCKS)
    page.evaluate(MOUNT, list(ONE))
    empty = page.locator("[data-talk-post=clear]")
    empty.click()
    expect(empty).to_have_text("Yes, empty it")
    page.evaluate("window.button = document.querySelector('[data-talk-post=clear]')")
    page.locator("[data-take]").first.click()  # said aloud a moment later
    # The fallback, "Yes, empty it", and what is to be said aloud: all still to ring.
    assert page.evaluate("clocks.size") == 3
    page.evaluate("window.live.unmount()")
    assert page.evaluate("clocks.size") == 0
    assert page.evaluate("window.button.textContent") == "Empty the draft"


@pytest.mark.parametrize(("step", "press"), [
    ("stop", "[data-talk-stop]"), ("retry", "[data-talk-retry]"), ("outcomes", "[data-talk-predict]"),
    ("apply", "[data-talk-post=apply]"), ("undo", "[data-talk-post=undo]"), ("parts", None), ("live", None)])
def test_an_answer_that_comes_late_changes_nothing_in_the_next_one(page, world, step, press):
    _with_draft(world, ONE[1], TWO[1])
    if step == "retry":
        world.talks[ONE[1]]["said"].pop()
    if step == "outcomes":
        world.talks[ONE[1]]["outcomes"] = None
        world.ask.command_script = [{"ev": "error", "code": "failed", "message": "no"}]
    _room(page, world)
    if step == "parts":
        held = Held(page, f"**/{ONE[1]}/parts*")
    page.evaluate(MOUNT, list(ONE))
    if step in ("stop", "live"):
        expect(page.locator("#room")).to_contain_text(f"Only in {ONE[1]}")
        _box(page).fill("Go on")
        _press_send(page)
        expect(page.locator("#room [data-live]")).to_be_visible()
    if step == "outcomes":
        key = f"outcomes:{ONE[1]}"
        until(page, lambda: key in world.ask._release)  # noqa: SLF001
        world.release(key)
        expect(page.locator(press)).to_be_visible()
        _quiet(page)
    if step != "parts":
        held = Held(page, f"**/{ONE[1]}/{step}*")
    if press:
        page.locator(press).click()
    if step == "live":
        page.clock.run_for(4000)
    held.wait()
    assert "view=panel" in held.routes[0].request.url
    _swap_to(page, *TWO)
    room = page.locator("#room")
    expect(room).to_contain_text(f"Only in {TWO[1]}")
    _quiet(page)
    _box(page).fill("Typed here")
    page.evaluate("window.swaps = []")
    before = page.evaluate("document.getElementById('room').innerHTML")
    held.give()
    assert page.evaluate("document.getElementById('room').innerHTML") == before
    assert page.evaluate("window.swaps") == []
    expect(_box(page)).to_have_value("Typed here")
    expect(page.locator("[data-talk-send]")).to_be_enabled()


def test_a_late_look_at_one_reply_does_not_write_in_the_reply_of_the_next(page, world):
    _room(page, world)
    page.evaluate(MOUNT, list(ONE))
    live = page.locator("#room [data-live-reply]")
    held = Held(page, f"**/{ONE[1]}/live*")
    _box(page).fill("To one")
    _press_send(page)
    expect(live).to_be_attached()
    page.clock.run_for(4000)
    held.wait()  # the fallback's look
    _swap_to(page, *TWO)
    _box(page).fill("To two")
    _press_send(page)
    expect(live).to_be_attached()
    world.publish({"type": "talk", "item": f"talk:{TWO[1]}", "ev": "delta", "text": "Short."})
    expect(live).to_have_text("Short.")
    asked = []
    page.on("request", lambda r: asked.append(r.url) if ONE[1] in r.url else None)
    held.give(status=200, content_type="application/json", body=json.dumps(
        {"say": {"running": True, "text": "A much longer reply, all of it for the first."}, "outcomes": {"running": False}}))
    expect(live).to_have_text("Short.")
    assert asked == []


def _state(out, state: str):
    return lambda: out.get_attribute("data-state") == state


def _unread_once(world, monkeypatch, after: int):
    """The conversation can be read *after* times, then not once, then again."""
    real, reads = ledger.user_discussion, []

    def read(home, disc):
        reads.append(disc)
        if len(reads) == after + 1:
            raise ledger.ReadFailed("busy")
        return real(home, disc)

    monkeypatch.setattr(ledger, "user_discussion", read)


@pytest.mark.parametrize("room", [False, True], ids=["no-room", "accepted"])
def test_a_prediction_goes_on_when_its_first_answer_could_not_be_read(page, world, monkeypatch, room):
    """On the conversation's own page, with no event stream to help."""
    disc = DISCUSSION["id"]
    world.talks[disc]["outcomes"] = None
    page.route("**/events*", lambda route: route.abort())
    full = [not room]
    monkeypatch.setattr(world.ask, "refusal", lambda key: "busy" if full[0] else None)
    _unread_once(world, monkeypatch, after=2)
    posts, gets = [], []
    page.on("request", lambda r: (posts if r.method == "POST" else gets).append(r.url.split("/")[-1].split("?")[0]))
    page.goto(f"{world.url}/you/talk/{disc}")
    out = page.locator("#talk-outcomes")
    started = lambda: [k for k, _ in world.ask.command_calls if k == f"outcomes:{disc}"]
    if room:
        # Taken: only the read is made again, and then the fallback sees it end.
        _pass(page, 6, _state(out, "running"))
        assert posts.count("outcomes") == 1 and "parts" in gets
        world.talks[disc]["outcomes"] = copy.deepcopy(DISCUSSION["outcomes"])
        world.release(f"outcomes:{disc}")
    else:
        # Not taken: nothing says it was, and it is offered.
        offer = page.get_by_role("button", name=WORK_OUT)
        expect(offer).to_be_visible()
        _quiet(page)
        assert started() == [] and page.get_by_text("That is done").count() == 0
        full[0] = False
        offer.click()
        expect(out).to_have_attribute("data-state", "running")
        assert posts.count("outcomes") == 2
        world.talks[disc]["outcomes"] = copy.deepcopy(DISCUSSION["outcomes"])
        world.release(f"outcomes:{disc}")
    _pass(page, 9, _state(out, "ready"))
    assert len(started()) == 1


# ------------------------------- asking for what a draft would change, once


#: What the page does about a draft it has asked for, by what stands on the page
#: (across) and what it knows of its own request (down).
NEXT = {
    None: {"pending": "read later", "waiting": "offer", "aside": "offer", "failed": "rest", "offered": "rest"},
    "going": {"pending": "rest", "waiting": "rest", "aside": "rest", "failed": "rest", "offered": "rest"},
    "sent": {"pending": "read later", "waiting": "read later", "aside": "read later", "failed": "read later", "offered": "read later"},
    "room": {"pending": "offer", "waiting": "offer", "aside": "offer", "failed": "rest", "offered": "rest"},
    "known": {"pending": "read later", "waiting": "offer", "aside": "offer", "failed": "rest", "offered": "rest"},
    "doubt": {"pending": "read later", "waiting": "offer", "aside": "offer", "failed": "rest", "offered": "rest"},
    "nothing": {"pending": "offer", "waiting": "offer", "aside": "offer", "failed": "rest", "offered": "rest"},
}


def test_what_is_done_next_about_a_prediction(page, world):
    _room(page, world)
    ask = lambda state, asked, known: page.evaluate("a => SelfLearnTalk.next(...a)", [state, asked, known])
    for known, row in NEXT.items():
        for state in ("none", "running", "stale", "ready"):
            assert ask(state, True, known) == ask(state, False, known) == "rest", (state, known)
        for state, what in row.items():
            assert ask(state, True, known) == what, (state, known)
            assert (ask(state, False, known) == "send") is (state == "pending" and known != "going"), (state, known)


#: The button where nothing failed.
WORK_OUT = "Work out what this draft would change"


def _unpredicted(page, world, stream: bool = True):
    """A draft without its effects, not mounted yet: how often the command was
    started, how often the page asked for it, and the region."""
    _with_draft(world, ONE[1])
    world.talks[ONE[1]]["outcomes"] = None
    _room(page, world, stream)
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and "/outcomes" in r.url else None)
    return (lambda: len([k for k, _ in world.ask.command_calls if k == f"outcomes:{ONE[1]}"]), posts,
            page.locator("[data-talk-region=outcomes]"))


def test_a_prediction_whose_answers_are_lost_is_started_once(page, world):
    started, posts, out = _unpredicted(page, world)
    world.ask.command_script = [{"ev": "error", "code": "failed", "message": "no"}]
    lost = [False]

    def answer(route):
        lost[0] = lost[0] or "/outcomes" in route.request.url  # from its request on, none arrives
        gone, got = lost[0], route.fetch()
        route.abort() if gone else route.fulfill(response=got)

    page.route(f"**/{ONE[1]}/outcomes*", answer)
    page.route(f"**/{ONE[1]}/parts*", answer)
    page.evaluate(MOUNT, list(ONE))
    until(page, lambda: started() == 1)
    world.release(f"outcomes:{ONE[1]}")
    _pass(page, 6.5)
    expect(out).to_have_attribute("data-state", "pending")
    assert started() == 1 and len(posts) == 1
    lost[0] = False
    again = page.locator("[data-talk-predict]")
    _pass(page, 5, again.is_visible)
    expect(out).to_have_attribute("data-state", "failed")
    _pass(page, 5.5)
    assert started() == 1 and len(posts) == 1
    page.unroute(f"**/{ONE[1]}/outcomes*")
    again.click()
    expect(out).to_have_attribute("data-state", "running")
    assert started() == 2


def test_a_request_that_never_arrived_ends_on_try_again(page, world):
    started, posts, out = _unpredicted(page, world)
    page.route(f"**/{ONE[1]}/outcomes*", lambda route: route.abort())
    page.evaluate(MOUNT, list(ONE))
    again = page.locator("[data-talk-predict]")
    _pass(page, 6, again.is_visible)
    expect(out).not_to_have_attribute("aria-busy", "true")
    _pass(page, 5.5)
    assert started() == 0 and len(posts) == 1
    page.unroute(f"**/{ONE[1]}/outcomes*")
    again.click()
    expect(out).to_have_attribute("data-state", "running")
    assert started() == 1


@pytest.mark.parametrize("by", ["this page", "another tab"])
def test_a_new_draft_is_asked_for_whatever_became_of_the_one_before(page, world, by):
    started, posts, out = _unpredicted(page, world)
    unread = [False]

    def taken(route):
        route.fetch()
        unread[0] = True
        route.fulfill(status=202, content_type="text/plain", body="That is done.")

    page.route(f"**/{ONE[1]}/outcomes*", taken, times=1)
    page.route(f"**/{ONE[1]}/parts*", lambda route: route.abort() if unread[0] else route.continue_())
    with page.expect_event("requestfailed", lambda r: "/parts" in r.url):
        page.evaluate(MOUNT, list(ONE))
    _quiet(page)
    # It ends, and its end brings the examples: the page's own next read is
    # three seconds away, and no time passes.
    unread[0] = False
    world.talks[ONE[1]]["outcomes"] = copy.deepcopy(DISCUSSION["outcomes"])
    world.release(f"outcomes:{ONE[1]}")
    expect(out).to_have_attribute("data-state", "ready")
    if by == "this page":
        _box(page).fill("And now")
        _press_send(page)
        expect(page.locator("#room [data-live]")).to_be_visible()
    world.talks[ONE[1]]["draft"]["n"] = 4
    world.talks[ONE[1]]["outcomes"] = None
    if by == "this page":
        world.answer(ONE[1], "Another draft.", "And now")
    else:
        world.publish({"type": "talk", "item": f"talk:{ONE[1]}", "ev": "end"})
    expect(out).to_have_attribute("data-state", "running")
    expect(out).to_have_attribute("data-draft", "4")
    assert started() == 2 and len(posts) == 2


@pytest.mark.parametrize("opened", ["before", "during"])
def test_a_prediction_stopped_by_a_message_is_offered_again(page, world, opened):
    started, posts, out = _unpredicted(page, world)
    page.evaluate(MOUNT, list(ONE))
    expect(out).to_have_attribute("data-state", "running")
    if opened == "during":  # nothing is remembered of who asked
        _swap_to(page, *TWO)
        _swap_to(page, *ONE)
        expect(out).to_have_attribute("data-state", "running")
    world.run(world.ask.start_command("elsewhere", ["x"]))  # the other place is taken
    _box(page).fill("One thing first")
    _press_send(page)
    expect(page.locator("#room [data-live]")).to_be_visible()
    assert world.ask.stops == [f"outcomes:{ONE[1]}"]
    world.answer(ONE[1], "The same draft.", "One thing first")
    expect(page.locator("#room .said-it").last).to_contain_text("The same draft.")
    expect(out).to_contain_text("set this aside to answer you")
    _pass(page, 5.5)
    assert started() == 1 and len(posts) == 1
    page.get_by_role("button", name=WORK_OUT).click()
    expect(out).to_have_attribute("data-state", "running")
    assert started() == 2 and len(posts) == 2


def _refused_once(page, world, monkeypatch, stream: bool = True):
    """The page asked, and there was no room for it."""
    started, posts, out = _unpredicted(page, world, stream)
    full = [True]
    monkeypatch.setattr(world.ask, "refusal", lambda key: "busy" if full[0] else None)
    page.evaluate(MOUNT, list(ONE))
    until(page, lambda: len(posts) == 1)
    _quiet(page)
    full[0] = False
    return started, posts, out


def _taken_unread(page, world) -> None:
    """The next request is taken, but neither its answer nor the read after it
    can be had; the command itself fails."""
    world.ask.command_script = [{"ev": "error", "code": "failed", "message": "no"}]
    unread = [False]

    def taken(route):
        route.fetch()
        world.release(f"outcomes:{ONE[1]}")
        unread[0] = True
        route.fulfill(status=202, content_type="text/plain", body="That is done.")

    def parts(route):
        if not unread[0]:
            return route.continue_()
        unread[0] = False
        route.fulfill(status=503, content_type="text/plain", body="Not now.")

    page.route(f"**/{ONE[1]}/outcomes*", taken, times=1)
    page.route(f"**/{ONE[1]}/parts*", parts)


def test_a_prediction_refused_for_want_of_room_is_the_person_s_to_ask_for(page, world, monkeypatch):
    page.route("**/events*", lambda route: route.abort())
    started, posts, out = _refused_once(page, world, monkeypatch, stream=False)
    _taken_unread(page, world)
    _pass(page, 5.5)
    assert started() == 0 and len(posts) == 1
    expect(out).to_contain_text("Two other answers are being written elsewhere just now.")
    expect(out).not_to_have_attribute("aria-busy", "true")
    page.get_by_role("button", name=WORK_OUT).click()
    # Taken, unread, and failed: only read from here on.
    until(page, lambda: len(posts) == 2)
    _pass(page, 5, _state(out, "failed"))
    expect(page.locator("[data-talk-predict]")).to_have_text("Try again")
    _pass(page, 5.5)
    assert started() == 1 and len(posts) == 2


def test_a_refused_message_starts_no_second_prediction(page, world):
    page.route("**/events*", lambda route: route.abort())
    started, posts, out = _unpredicted(page, world, stream=False)
    _taken_unread(page, world)
    with page.expect_response(lambda a: "/parts" in a.url and a.status == 503):
        page.evaluate(MOUNT, list(ONE))
    _box(page).fill("x" * 25_000)
    _press_send(page)
    expect(page.locator("[data-talk-line]")).to_contain_text("4,000 characters")
    _pass(page, 5, _state(out, "failed"))
    _pass(page, 5.5)
    assert started() == 1 and len(posts) == 1


def test_a_failure_from_another_page_starts_no_second_prediction(page, world, monkeypatch):
    started, posts, out = _refused_once(page, world, monkeypatch)
    world.ask.command_script = [{"ev": "error", "code": "failed", "message": "no"}]
    key = f"outcomes:{ONE[1]}"
    world.run(world.ask.start_command(key, ["x"], message="3", channel="talk"))
    world.release(key)
    expect(out).to_have_attribute("data-state", "failed")
    _pass(page, 5.5)
    assert started() == 1 and len(posts) == 1
    expect(page.locator("[data-talk-predict]")).to_have_text("Try again")


def test_coming_back_to_a_conversation_does_not_ask_for_its_prediction_again(page, world):
    started, posts, out = _unpredicted(page, world)
    page.route(f"**/{ONE[1]}/outcomes*", lambda route: route.abort())
    page.evaluate(MOUNT, list(ONE))
    until(page, lambda: len(posts) == 1)
    _swap_to(page, *TWO)
    _swap_to(page, *ONE)
    _pass(page, 6, page.locator("[data-talk-predict]").is_visible)
    _pass(page, 5.5)
    assert len(posts) == 1


def test_a_start_from_a_button_says_that_the_finding_was_rewritten(page, world, monkeypatch):
    monkeypatch.setattr(ledger, "user_findings", lambda home, open_id=None, **_: {"open": {"id": open_id, "version": 5}})
    page.goto(world.url + "/you/model")
    button = page.locator('[data-you-act="talk-all"]')
    button.evaluate("""(b, ref) => b.setAttribute("hx-vals", JSON.stringify(
      {about: "finding", ref, version: 4, at: "#you-talk-said"}))""", ONE[0])
    page.locator("#you-talk-text").fill("I see")
    button.click()
    expect(page.locator("#you-talk-said")).to_contain_text("has rewritten this finding")
    expect(page.locator("#you-talk-text")).to_have_value("I see")
    assert page.url == world.url + "/you/model" and world.ask.command_calls == []


def test_a_page_that_lost_its_access_stops_asking_and_says_how_to_go_on(page, world, monkeypatch):
    _room(page, world)
    page.evaluate(MOUNT, list(ONE))
    expect(page.locator("#room ol.talk")).to_be_attached()
    monkeypatch.setattr(ledger, "user_discussion", lambda home, disc: (_ for _ in ()).throw(ledger.ReadFailed("busy")))
    _box(page).fill("accepted")
    _press_send(page)
    line = page.locator("[data-talk-line]")
    expect(line).to_contain_text("Self-learn has your message")
    _box(page).fill("A new thought")
    page.context.clear_cookies()
    _pass(page, 3.5)
    expect(line).to_contain_text("from the tray")
    expect(line).to_contain_text("Your last message arrived.")
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/you/talk/" in r.url else None)
    _pass(page, 4.5)
    assert asked == []
    expect(_box(page)).to_have_value("A new thought")
    assert len([k for k, _ in world.ask.command_calls if k == f"talk:{ONE[1]}"]) == 1


@pytest.mark.parametrize("disc", [None, ONE[1]])
def test_a_page_says_which_version_its_words_were_written_under(page, world, disc):
    _room(page, world)
    sent = []
    page.on("request", lambda r: sent.append(r.post_data or "") if r.method == "POST" else None)
    for version, field in ((None, False), (4, True)):
        page.evaluate("""([ref, disc, version]) => { window.live && window.live.unmount();
          window.live = SelfLearnTalk.mount(document.getElementById("room"), {disc, about: "finding", ref, view: "panel", ...(version && {version})}); }""",
                      [ONE[0] if version is None else TWO[0], disc and (disc if version is None else TWO[1]), version])
        _box(page).fill("Words")
        _press_send(page)
        expect(page.locator("#room [data-live]")).to_be_visible()
        assert ("version=4" in sent[-1]) is field and ("version" in sent[-1]) is field


def test_two_panels_on_a_page_share_no_id_and_no_reply(page, world):
    _with_draft(world, ONE[1], TWO[1])
    _room(page, world)
    page.evaluate("""([one, two]) => {
      const room = document.getElementById("room"), other = room.cloneNode(true);
      other.id = "other";
      room.after(other);
      for (const [root, [ref, disc]] of [[room, one], [other, two]]) SelfLearnTalk.mount(root, {disc, about: "finding", ref, view: "panel"});
    }""", [list(ONE), list(TWO)])
    expect(page.locator("#other")).to_contain_text(f"Only in {TWO[1]}")
    expect(page.locator("#room")).to_contain_text(f"Only in {ONE[1]}")
    ids = page.evaluate("[...document.querySelectorAll('main [id]')].map(e => e.id)")
    assert len(ids) == len(set(ids)), ids
    assert page.evaluate("""[...document.querySelectorAll('main [aria-labelledby]')]
      .every(e => document.getElementById(e.getAttribute('aria-labelledby')))""")
    page.locator("#room textarea").fill("To one")
    page.locator("#room [data-talk-send]").click()
    expect(page.locator("#room [data-live]")).to_be_visible()
    world.publish({"type": "talk", "item": f"talk:{ONE[1]}", "ev": "delta", "text": "For one."})
    expect(page.locator("#room [data-live-reply]")).to_have_text("For one.")
    expect(page.locator("#other")).not_to_contain_text("For one.")
