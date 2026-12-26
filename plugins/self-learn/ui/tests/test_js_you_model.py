"""The pages behind the findings in a browser: how tall they are with the longest
contents, that nothing folds or scrolls inside, that all of it can be stepped to,
and that an act and an old link work. A real server, a made-up model."""

from __future__ import annotations

import asyncio
import json
import re
import threading

import pytest

from self_learn_ui import ledger, you_links, you_view
from self_learn_ui.runner import RunResult

import you_fixture
import you_model_fixture as made
from test_js_you_talk import browser, page, world  # noqa: F401 - the server and the browser

expect = pytest.importorskip("playwright.sync_api").expect
pytestmark = pytest.mark.js

#: The tallest a page may be at 1440 x 900 (one and a half screens).
MOST = 1350
STATES = [
    "", "?open=um-a102", "?open=none", "/um-a101", "/um-a101?side=against", "/um-a101?show=decisions",
    "/um-a101?show=decisions&case=case-00000001", "/um-a101?show=decisions&case=case-00000001&file=1",
    "/um-a101?show=predictions", "/um-c400", "/um-d500", "/portrait", f"/portrait?open={you_view.part_key(made.paragraph(7))}", "/questions", "/questions?open=ask-00000002", "/questions?open=ask-00000010",
    "/predictions", "/predictions?result=partly", "/predictions?case=mo-0000091b", "/told", "/dropped", "/changed",
    "/conversations", "/conversations?open=2",
]
INSIDE = """() => { const main = document.querySelector("main");
  const all = [...main.querySelectorAll("*")].filter(e => e.getClientRects().length);
  const scrolls = all.filter(e => /auto|scroll/.test(getComputedStyle(e).overflowY) && e.tagName !== "TEXTAREA");
  const over = [...main.querySelectorAll("[data-fit]")].filter(e => {  // sticks out, or lies under the buttons
    const bar = e.querySelector(":scope > .fit-bar"), end = bar ? bar.getBoundingClientRect().top : e.getBoundingClientRect().bottom + 1;
    return e.scrollHeight > e.clientHeight + 1
      || [...e.querySelectorAll("*")].some(x => !(bar && bar.contains(x)) && x.getClientRects().length && x.getBoundingClientRect().bottom > end); });
  const cut = [...main.querySelectorAll("[data-fit]")].filter(e => e.scrollWidth > e.clientWidth + 1);  // hidden at the side
  return {cut: cut.map(e => e.className), folds: main.querySelectorAll("details").length, scrolls: scrolls.map(e => e.className), over: over.map(e => e.className),
          wide: document.documentElement.scrollWidth > innerWidth, tall: document.documentElement.scrollHeight}; }"""


def _settled(page):  # noqa: F811
    page.evaluate("() => document.fonts.ready.then(() => new Promise(done => requestAnimationFrame(() => setTimeout(done, 80))))")


def _comes_to_rest(page):  # noqa: F811
    """What the page is like once an answer is on it: the stepped parts are measured
    again a moment after a swap, later on a busy machine. It has five seconds to fit,
    and is measured once more after that, so it must also stay so."""
    for _ in range(50):
        seen = page.evaluate(INSIDE)
        if seen["tall"] <= MOST and not seen["over"] and not seen["cut"]:
            break
        page.wait_for_timeout(100)
    page.wait_for_timeout(300)
    return page.evaluate(INSIDE)


@pytest.fixture
def longest(monkeypatch, world):  # noqa: F811
    model = made.full(long=True)
    monkeypatch.setattr(ledger, "user_model", lambda home: model)
    monkeypatch.setattr(ledger, "case_reason", lambda home, case: {
        "id": case, "question": "Where should this go? " * 12, "outcome": "route", "because": "The early sun burns them. " * 100, "excerpt": "# A case\nThe early sun. " * 200})
    return model


@pytest.mark.parametrize("state", STATES)
def test_no_page_is_long_folds_or_scrolls_inside(page, world, longest, state):  # noqa: F811
    page.goto(world.url + you_links.MODEL + state)
    _settled(page)
    seen = page.evaluate(INSIDE)
    assert seen["tall"] <= MOST, seen
    assert (seen["folds"], seen["scrolls"], seen["over"], seen["cut"], seen["wide"]) == (0, [], [], [], False)


@pytest.mark.parametrize("state", STATES)
def test_on_a_phone_nothing_is_cut_off(page, world, longest, state):  # noqa: F811
    page.set_viewport_size({"width": 430, "height": 932})
    page.goto(world.url + you_links.MODEL + state)
    _settled(page)
    seen = page.evaluate(INSIDE)
    assert (seen["folds"], seen["scrolls"], seen["over"], seen["cut"], seen["wide"]) == (0, [], [], [], False)


def test_stepping_shows_every_conclusion_of_the_chosen_perspective(page, world, longest):  # noqa: F811
    page.goto(world.url + you_links.MODEL)
    _settled(page)
    region = page.locator('[data-fit="rows"]')
    later = region.get_by_role("button", name="Next", exact=True)
    seen = set()
    for _ in range(40):
        seen |= {a.get_attribute("href") for a in region.locator("a[data-conclusion]").all() if a.is_visible()}
        if later.get_attribute("aria-disabled") == "true":
            break
        later.click()
    first = longest["perspectives"][0]
    assert {href.partition("?")[0] for href in seen} == {you_links.conclusion(t["id"]) for how in ("supports", "limits", "stretches") for t in first[how]}


def test_what_is_taller_than_its_part_is_read_to_the_end(page, world, longest):  # noqa: F811
    page.goto(world.url + you_links.conclusion("um-a101"))
    _settled(page)
    region = page.locator('[data-fit="said"]')
    later = region.get_by_role("button", name="Next part", exact=True)
    read = ""
    for _ in range(200):
        assert page.evaluate(INSIDE)["over"] == []  # text cut off at the end still counts as text
        read += region.evaluate("e => [...e.children].filter(c => !c.matches('.fit-bar')).map(c => c.innerText).join('')")
        if later.get_attribute("aria-disabled") == "true":
            break
        later.click()
    read = re.sub(r"\s+", "", read)
    said = longest["principles"][0]["acted_on"]["moments"]
    assert len(said) > 1 and made.PATH in said[0]["quote"]
    for text in (said[0]["situation"], said[0]["quote"]):
        assert read.count(re.sub(r"\s+", "", text)) == len(said)


def test_the_chosen_one_is_in_sight_when_its_list_is_stepped(page, world, longest):  # noqa: F811
    last = longest["unsure"][-1]["id"]
    page.goto(f"{world.url}{you_links.part('questions')}?open={last}")
    _settled(page)
    expect(page.locator('[data-fit="list"] .fit-bar')).to_be_visible()
    expect(page.locator('[data-fit="list"] [aria-current]')).to_be_visible()


def test_an_act_answers_on_the_page_and_keeps_what_was_typed_when_refused(page, world):  # noqa: F811
    page.goto(world.url + you_links.conclusion("um-a102"))
    asked = []

    async def refuse(argv):
        asked.append(argv)
        return RunResult(2, stderr="Self-learn is rewriting its notes; try again in a minute.\n")

    world.app.state.runner.run = refuse
    box = page.get_by_label("Put it in your own words")
    box.fill("I dig it over myself.")
    page.get_by_role("button", name="Keep it in my words").click()
    expect(page.locator("#said-um-a102")).to_contain_text("try again in a minute")
    expect(box).to_have_value("I dig it over myself.")
    assert asked == [["user-model", "answer", "um-a102", "--words=I dig it over myself.", "--json"]]

    async def take(argv):
        return RunResult(0, stdout=json.dumps({"entry": "um-a102", "message": "Noted."}))

    world.app.state.runner.run = take
    page.get_by_role("button", name="That’s right").click()
    expect(page.locator("#conclusion")).to_contain_text("Noted.")
    # Drawn anew, it still steps and still answers.
    expect(page.get_by_role("button", name=re.compile("That’s not me"))).to_be_visible()


def test_an_old_link_lands_on_that_conclusion(page, world):  # noqa: F811
    page.goto(world.url + "/you#belief-um-a102")
    page.wait_for_url("**/you/model/um-a102")
    expect(page.locator("h1")).to_contain_text(you_fixture.PRINCIPLES[1]["title"])
    page.goto("about:blank")
    page.goto(world.url + "/you#unsure")
    page.wait_for_url("**/you/model/questions")


#: The first open question, opened.
QUESTION = you_links.part("questions") + "?open=" + you_view.part_key(you_fixture.USER_MODEL["unsure"][0]["text"])


def _calls(world) -> list[list[str]]:
    return world.app.state.runner.calls


def _one(world, page, press, *, verb: list[str], says: str | None = None):  # noqa: F811
    """*press* causes exactly *verb*, and nothing after it."""
    _calls(world).clear()
    press()
    if says:
        expect(page.locator("main")).to_contain_text(says)
    page.wait_for_timeout(150)
    assert _calls(world) == [verb] and world.ask.command_calls == []


def test_each_control_does_its_own_one_thing(page, world, monkeypatch):  # noqa: F811
    model = made.full()
    model["argued"] = [made.argued()]
    monkeypatch.setattr(ledger, "user_model", lambda home: model)
    question, paragraph = model["unsure"][1], model["portrait"]["paragraphs"][1]
    b, other = model["principles"][0], model["principles"][1]
    one, base = you_links.conclusion(b["id"]), ["user-model"]
    asked, told = you_view.part_key(question["text"], question["id"]), you_view.part_key(paragraph)
    about = [*base, "discuss", "start", "--about"]
    done: set[tuple[str, str]] = set()
    # Page, control (by what it says), what is typed first and where, the one call.
    for at, name, typed, verb in [
        ("", "Tell self-learn", ("#you-talk-text", "I water at dawn."), [*base, "tell", "--words=I water at dawn.", "--json"]),
        ("", "Talk it over", None, [*about, "all", "--json"]),
        ("/um-a101", "That’s right", None, [*base, "answer", "um-a101", "--verdict", "right", "--json"]),
        ("/um-a101", "That’s not me", None, [*base, "answer", "um-a101", "--verdict", "not-me", "--json"]),
        ("/um-a101", "Keep it in my words", ("#words-um-a101", "Small and mine."), [*base, "answer", "um-a101", "--words=Small and mine.", "--json"]),
        ("/um-a101", "Talk it through", None, [*about, "entry", "--ref=um-a101", "--json"]),
        ("/um-d401", "Put it back", None, [*base, "restore", "um-d401", "--json"]),
        (f"/questions?open={asked}", "Tell self-learn", ("#unsure-words", "On dry days."), [*base, "tell", "--words=On dry days.", "--json"]),
        (f"/questions?open={asked}", "Talk it through", ("#unsure-words", "Not sent."), [*about, "unsure", "--ref=1", "--json"]),
        (f"/portrait?open={told}", "Talk it through", None, [*about, "portrait", "--ref=1", "--json"]),
        ("/predictions?case=mo-0000091b", "Talk it through", None, [*about, "guess", "--ref=mo-0000091b", "--json"]),
        ("/changed", "That’s fair", None, [*base, "answer", "chal-0a1b2c3d", "--verdict", "right", "--json"]),
        ("/changed", "Put mine back", None, [*base, "restore", "chal-0a1b2c3d", "--json"]),
        ("/changed", "Talk it through", None, [*about, "entry", "--ref=um-a101", "--json"]),
    ]:
        page.goto(world.url + you_links.MODEL + at)
        _settled(page)
        if typed:
            page.locator(typed[0]).fill(typed[1])
        button = page.locator("main").get_by_role("button", name=name, exact=True)
        expect(button).to_have_count(1)
        _one(world, page, button.click, verb=verb, says=None if "discuss" in verb else "Done.")
        done.add((at, name))
        if "discuss" in verb:
            assert "/you/talk/" in page.url
    # Every button there is on those pages was pressed, but for the steps.
    for at in {at for at, _name in done}:
        page.goto(world.url + you_links.MODEL + at)
        _settled(page)
        there = {t.strip() for t in page.locator("main button:not(.fit-step):visible").all_inner_texts()}
        assert there == {name for where, name in done if where == at}, at
    # What an act offers next: taking back a no, and taking back a new wording.
    model["principles"].pop(0)
    model["dropped"].insert(0, b)
    page.goto(world.url + one.replace("um-a101", "um-a102"))
    model["dropped"].insert(0, model["principles"].pop(0))  # as the act will leave it
    page.get_by_role("button", name="That’s not me").click()
    expect(page.get_by_role("button", name="Undo", exact=True)).to_be_visible()
    _one(world, page, page.get_by_role("button", name="Undo", exact=True).click, verb=[*base, "restore", other["id"], "--json"])
    third, taken = model["principles"][0], world.app.state.runner.run

    async def reworded(argv):
        await taken(argv)
        return RunResult(0, stdout=json.dumps({"entry": "um-c820", "message": "Done."}))

    monkeypatch.setattr(world.app.state.runner, "run", reworded)
    page.goto(world.url + you_links.conclusion(third["id"]))
    page.get_by_label("Put it in your own words").fill("My own.")
    page.get_by_role("button", name="Keep it in my words").click()
    expect(page.locator(".one-after button")).to_have_text(["Undo"])
    _one(world, page, page.get_by_role("button", name="Undo", exact=True).click, verb=[*base, "restore", third["id"], "--undo-reword", "um-c820", "--json"])


def test_talking_about_a_question_takes_no_words_with_it(page, world, monkeypatch):  # noqa: F811
    page.goto(world.url + you_links.MODEL)
    page.locator("#you-talk-text").fill("For the index.")
    page.goto(world.url + QUESTION)
    page.locator("#unsure-words").fill("For the question.")
    page.get_by_role("button", name="Talk it through").click()
    page.wait_for_url("**/you/talk/**")
    expect(page.locator("#talk-text")).to_have_value("")
    assert world.ask.command_calls == []

    async def refuse(argv):
        return RunResult(2, stderr="Not now.\n")

    monkeypatch.setattr(world.app.state.runner, "run", refuse)
    page.goto(world.url + QUESTION)
    page.get_by_role("button", name="Talk it through").click()
    expect(page.locator("#unsure-said")).to_have_text("Not now.")
    expect(page.locator("#unsure-words")).to_have_value("For the question.")
    page.goto(world.url + you_links.MODEL)
    expect(page.locator("#you-talk-text")).to_have_value("For the index.")


def test_what_is_typed_stays_with_its_question(page, world, monkeypatch):  # noqa: F811
    model = you_fixture.user_model()
    monkeypatch.setattr(ledger, "user_model", lambda home: model)
    first, second = model["unsure"]
    box, at = page.locator("#unsure-words"), world.url + you_links.part("questions") + "?open="
    page.goto(at + you_view.part_key(first["text"]))
    box.fill("Only the big ones.")
    model["unsure"] = [second]
    # On the page as it was: nothing is sent, and the words are still there.
    page.get_by_role("button", name="Tell self-learn").click()
    expect(page.locator("#unsure-said")).to_contain_text("Self-learn has changed this question")
    expect(box).to_have_value("Only the big ones.")
    assert _calls(world) == []
    page.goto(at + you_view.part_key(second["text"]))
    expect(page.locator(".model-question")).to_contain_text(second["text"])
    expect(box).to_have_value("")
    model["unsure"] = [second, first]
    page.goto(at + you_view.part_key(first["text"]))
    expect(box).to_have_value("Only the big ones.")
    assert _calls(world) == []


def test_words_stay_with_the_wording_they_were_written_under(page, world, monkeypatch):  # noqa: F811
    model = you_fixture.user_model()
    monkeypatch.setattr(ledger, "user_model", lambda home: model)
    question = model["unsure"][0]
    question.update(id="ask-00000001", text="Should we water now?")
    at = f"{world.url}{you_links.part('questions')}?open=ask-00000001"
    box, kept = page.locator("#unsure-words"), page.locator("[data-kept]")
    tell = page.get_by_role("button", name="Tell self-learn")
    page.goto(at)
    expect(kept).to_be_hidden()
    box.fill("Yes, now.")
    question["text"] = "Should we stop watering?"
    page.reload()
    # Apart from the box, with how the question read; pressing Tell sends nothing.
    expect(kept).to_contain_text("Should we water now?")
    expect(kept).to_contain_text("Yes, now.")
    expect(box).to_have_value("")
    tell.click()
    expect(page.locator("#unsure-said")).to_contain_text("Write something first.")
    assert _calls(world) == []
    # New words are kept beside the old ones, and each is still there after a reload.
    box.fill("Not yet.")
    page.reload()
    expect(box).to_have_value("Not yet.")
    expect(kept).to_contain_text("Yes, now.")
    kept.get_by_role("button", name="Use these words here").click()
    expect(kept).to_be_hidden()
    expect(box).to_have_value("Not yet.\n\nYes, now.")
    page.reload()
    expect(kept).to_be_hidden()
    _one(world, page, tell.click, verb=["user-model", "tell", "--words=Not yet.\n\nYes, now.", "--json"], says="Done.")
    # Or they are let go of, for good.
    box.fill("Once more.")
    question["text"] = "Should we water twice?"
    page.reload()
    kept.get_by_role("button", name="Discard them").click()
    page.reload()
    expect(page.locator(".model-question")).to_contain_text("Should we water twice?")
    expect(kept).to_be_hidden()
    expect(box).to_have_value("")


def test_only_the_words_that_were_sent_are_done_with(page, world, monkeypatch):  # noqa: F811
    model = you_fixture.user_model()
    monkeypatch.setattr(ledger, "user_model", lambda home: model)
    page.goto(world.url + you_links.conclusion("um-a102"))
    box = page.get_by_label("Put it in your own words")
    box.fill("Not finished yet")
    page.get_by_role("button", name="That’s right").click()
    expect(page.locator(".one-after")).to_be_visible()
    expect(box).to_have_value("Not finished yet")
    # More is typed while the first words are on their way: it moves to the new conclusion.
    held = threading.Event()

    async def slow(argv):
        while not held.is_set():
            await asyncio.sleep(0.01)
        model["yours"].insert(0, {**model["principles"].pop(1), "id": "um-c999", "title": "First.", "standing": "yours"})
        return RunResult(0, stdout=json.dumps({"entry": "um-c999", "message": "Kept."}))

    monkeypatch.setattr(world.app.state.runner, "run", slow)
    box.fill("First.")
    page.get_by_role("button", name="Keep it in my words").click()
    box.fill("First, and then more.")
    held.set()
    expect(page.locator(".one-after")).to_contain_text("Kept.")
    expect(page.locator("#words-um-c999")).to_have_value("First, and then more.")


def test_undoing_a_new_wording_brings_the_old_one_back_and_loses_no_words(page, world, monkeypatch):  # noqa: F811
    model = you_fixture.user_model()
    monkeypatch.setattr(ledger, "user_model", lambda home: model)
    before, old = list(model["principles"]), model["principles"][1]
    calls, answers = [], []

    async def run(argv):
        calls.append(argv)
        return answers.pop(0)()

    def reword():
        model["principles"][1] = {**old, "id": "um-c999", "title": "First.", "standing": "yours"}
        return RunResult(0, stdout=json.dumps({"entry": "um-c999", "message": "Self-learn now uses your wording."}))

    def undo():
        model["principles"] = before
        return RunResult(0, stdout=json.dumps({"entry": old["id"], "message": "Self-learn restored the previous wording."}))

    monkeypatch.setattr(world.app.state.runner, "run", run)
    page.goto(world.url + you_links.conclusion(old["id"]))
    answers[:] = [reword, lambda: RunResult(1, stderr="This was settled another way.\n"), undo]
    page.get_by_label("Put it in your own words").fill("First.")
    page.get_by_role("button", name="Keep it in my words").click()
    page.wait_for_url("**/um-c999")
    page.locator("#words-um-c999").fill("First, and then more.")
    # Refused, the page stays as it is and says why beside the Undo.
    page.get_by_role("button", name="Undo", exact=True).click()
    expect(page.locator(f"#said-{old['id']}")).to_contain_text("This was settled another way.")
    expect(page.locator("h1")).to_have_text("First.")
    page.get_by_role("button", name="Undo", exact=True).click()
    page.wait_for_url(f"**/{old['id']}")
    expect(page.locator("h1")).to_have_text(old["title"])
    expect(page.locator(".one-after")).to_contain_text("Self-learn restored the previous wording.")
    expect(page.locator(".one-after button")).to_have_count(0)
    expect(page.locator(f"#words-{old['id']}")).to_have_value("First, and then more.")
    assert calls[1:] == [["user-model", "restore", old["id"], "--undo-reword", "um-c999", "--json"]] * 2


REFUSAL = ("Self-learn could not do that, because the notes are being rewritten just now. " * 8)[:599]
#: As long, in letters that take the most room, without a place to break.
WIDE = "W" * 600
ASK = f"/questions?open=ask-{2:08x}"

#: Evidence of which not even a line can be read, though there is some.
SQUEEZED = """() => [...document.querySelectorAll("main [data-fit]")].filter(e => e.getClientRects().length && e.textContent.trim()).filter(e => {
  const bar = e.querySelector(":scope > .fit-bar"), box = e.getBoundingClientRect();
  return (bar ? bar.getBoundingClientRect().top : box.bottom) - box.top < 20; }).map(e => e.dataset.fit)"""


@pytest.mark.parametrize("refusal", [REFUSAL, WIDE], ids=["sentences", "one word"])
@pytest.mark.parametrize(("at", "press", "box"), [
    ("", "Tell self-learn", "#you-talk-text"), ("/um-a101", "Keep it in my words", "#words-um-a101"), ("/um-a101", "That’s not me", "#words-um-a101"),
    ("/um-a101?show=predictions", "That’s right", "#words-um-a101"), (ASK, "Tell self-learn", "#unsure-words"),
    ("/changed?open=chal-0a1b2c3d", "Put mine back", None), ("/um-d500", "Put it back", None)])
def test_a_page_stays_short_whatever_is_said_on_it(page, world, longest, monkeypatch, at, press, box, refusal):  # noqa: F811
    longest["reading"]["problem"] = "The answer from the model was cut off halfway. " * 12
    answers = [RunResult(2, stderr=refusal), RunResult(0, stdout=json.dumps({"message": "It counts from now on. " * 26}))]

    async def run(argv):
        return answers.pop(0)

    monkeypatch.setattr(world.app.state.runner, "run", run)
    page.goto(world.url + you_links.MODEL + at)
    _settled(page)
    if box:
        page.locator(box).fill("I water in the morning.\n" * 160)
        assert page.locator(box).evaluate("e => e.clientHeight") < 170  # about six lines, then it scrolls
    for said in (refusal[:30], "It counts from now on"):
        if box and not page.locator(box).input_value():
            page.locator(box).fill("I water in the morning.\n" * 160)
        page.get_by_role("button", name=press, exact=True).click()
        expect(page.locator("main")).to_contain_text(said)
        _is_short(page, said)


@pytest.mark.parametrize("at", ["", "/um-a102", ASK, "/portrait?open=" + you_view.part_key(made.paragraph(7)), "/predictions?case=mo-00000905", "/changed?open=chal-0a1b2c3d"])
def test_a_page_stays_short_when_no_conversation_can_be_opened(page, world, longest, monkeypatch, at):  # noqa: F811
    async def refuse(argv):
        return RunResult(2, stderr=WIDE)

    monkeypatch.setattr(world.app.state.runner, "run", refuse)
    longest["discussions"] = []
    page.goto(world.url + you_links.MODEL + at)
    _settled(page)
    page.get_by_role("button", name=re.compile("^Talk it (through|over)$")).click()
    expect(page.locator("main")).to_contain_text(WIDE[:30])
    _is_short(page, "refused")


def test_an_earlier_wording_and_a_long_refusal_leave_the_evidence_readable(page, world, longest, monkeypatch):  # noqa: F811
    question = next(u for u in longest["unsure"] if u["id"] == ASK.partition("=")[2])

    async def refuse(argv):
        return RunResult(2, stderr=REFUSAL)

    monkeypatch.setattr(world.app.state.runner, "run", refuse)
    page.goto(world.url + you_links.MODEL + ASK)
    page.locator("#unsure-words").fill("I water in the morning.\n" * 160)
    question["text"] = question["text"].replace("once", "twice")
    page.reload()
    expect(page.locator("[data-kept]")).to_contain_text("I water in the morning.")
    page.locator("#unsure-words").fill("I water at night.\n" * 200)
    page.get_by_role("button", name="Tell self-learn").click()
    expect(page.locator("#unsure-said")).to_contain_text("could not do that")
    _is_short(page, "both")


def _is_short(page, said: str) -> None:  # noqa: F811
    seen = _comes_to_rest(page)
    assert seen["tall"] <= MOST, (said, seen)
    assert (seen["folds"], seen["scrolls"], seen["over"], seen["cut"]) == (0, [], [], []), (said, seen)
    assert page.evaluate(SQUEEZED) == [], said


def test_a_walk_through_a_list_its_pie_and_back(page, world, longest):  # noqa: F811
    page.goto(world.url + you_links.MODEL)
    _settled(page)
    rows = page.locator('[data-fit="rows"]')
    step = {name: rows.get_by_role("button", name=name, exact=True) for name in ("Previous", "Next")}
    total = sum(len(longest["perspectives"][0][how]) for how in ("supports", "limits", "stretches"))
    expect(rows.locator(".fit-range")).to_contain_text(re.compile(rf"^The conclusions: 1( to \d+)? of {total}$"))
    firsts = []
    while step["Next"].get_attribute("aria-disabled") != "true":
        firsts.append(rows.locator("a[data-conclusion]:visible").first.get_attribute("href"))
        step["Next"].click()
    expect(rows.locator(".fit-range")).to_contain_text(re.compile(rf"\b{total} of {total}$"))
    last = rows.locator("a[data-conclusion]:visible").last
    href, title = last.get_attribute("href"), last.inner_text()
    # Into the last one and back: the list stands where it was left.
    last.click()
    expect(page.locator("h1")).to_have_text(title)
    page.locator(".one-where a").click()
    _settled(page)
    expect(rows.locator(f'a[href="{href}"]')).to_be_visible()
    for was in reversed(firsts):
        step["Previous"].click()
        assert rows.locator("a[data-conclusion]:visible").first.get_attribute("href") == was

    b = next(b for b in longest["principles"] if len(b["acted_on"]["moments"]) != len(b["acted_against"]["moments"]))
    page.goto(world.url + you_links.conclusion(b["id"]))
    _settled(page)
    counts = {"for": len(b["acted_on"]["moments"]), "against": len(b["acted_against"]["moments"])}
    # Each slice takes the part of the circle its number does, and says that number.
    drawn = page.evaluate("""() => { const pie = document.querySelector(".one-pie svg"), r = pie.viewBox.baseVal.width / 2;
      return Object.fromEntries(["for", "against"].map(key => { const path = pie.querySelector("path.pie-" + key); let inside = 0, all = 0;
        for (let x = 1; x < 2 * r; x += 2) for (let y = 1; y < 2 * r; y += 2) if (Math.hypot(x - r, y - r) < r) {
          all += 1; if (path.isPointInFill(new DOMPoint(x, y))) inside += 1; }
        return [key, [inside / all, pie.querySelector(".pie-n-" + key).textContent]]; })); }""")
    for key, n in counts.items():
        share, number = drawn[key]
        assert abs(share - n / sum(counts.values())) < .02 and number == str(n), key
    for key, side in (("against", "acted_against"), ("for", "acted_on")):
        page.locator(".pie-key").get_by_role("link", name=b[side]["phrase"]).click()
        _settled(page)
        expect(page.locator(".one-side h2")).to_have_text(re.compile(re.escape(f"The {counts[key]} times you {b[side]['phrase']}")))
        expect(page.locator(".pie-on path")).to_have_class(f"pie-{key}")
        newest = b[side]["moments"][0]
        expect(page.locator(f'.one-side time[datetime="{newest["at"]}"]').first).to_be_visible()
