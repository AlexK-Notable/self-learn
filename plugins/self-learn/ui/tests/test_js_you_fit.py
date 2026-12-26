"""Stepping through what does not fit (``static/you-fit.js``), measured in a
real browser. Everything here is invented."""

from __future__ import annotations

from pathlib import Path

import pytest

from browser_page import until
from conftest import _browser_or_sentinel

expect = pytest.importorskip("playwright.sync_api").expect
pytestmark = pytest.mark.js

STATIC = Path(__file__).resolve().parents[1] / "static"
PLACE = """<!doctype html><style>
  body { margin: 0; font: 17px/1.6 serif }
  #part { width: 480px; height: 360px; padding: 10px 16px; box-sizing: border-box }
  ol { margin: 0; padding: 0; list-style: none } li { margin-bottom: 20px; padding-left: 14px; border-left: 2px solid }
  p { margin: 0 0 .6em } .live { white-space: pre-wrap } .big { font-size: 30px }
</style><div id="part">%s</div>"""
FIT = "at => { window.fitted = SelfLearnFit.fit(document.getElementById('part'), {at}); }"
#: A measuring takes no time by the page's clock, however slow the machine: it
#: rests only after a slow one, for three times as long, and what a test looks at
#: would be there or not by how fast that was. The test about resting sets its own.
QUICK = "() => { performance.now = () => 0; }"
#: What a person can read in the part now, without the buttons.
READ = """() => { const part = document.getElementById("part"), bar = part.querySelector(".fit-bar");
  const shown = bar && !bar.hidden ? bar.style.display : null;
  if (shown !== null) bar.style.setProperty("display", "none", "important");
  const text = part.innerText;
  if (shown !== null) bar.style.display = shown;
  return text; }"""
#: Nothing sticks out of the part, and nothing in it can be scrolled.
HOLDS = """() => { const part = document.getElementById("part"), box = part.getBoundingClientRect();
  const shown = [...part.querySelectorAll("*")].filter(e => e.getClientRects().length);
  const bar = part.querySelector(".fit-bar"), floor = bar ? bar.getBoundingClientRect().top : box.bottom;
  const out = shown.filter(e => { const r = e.getBoundingClientRect();
    return r.right > box.right + 1 || r.left < box.left - 1 || r.bottom > (bar && !bar.contains(e) ? floor : box.bottom) + 1; });
  const scrolls = [part, ...part.querySelectorAll("*")].filter(e => /auto|scroll/.test(getComputedStyle(e).overflowY));
  return part.scrollHeight <= part.clientHeight + 1 && part.scrollWidth <= part.clientWidth + 1 && !out.length && !scrolls.length; }"""

WORDS = "The shelf by the window holds the seeds we kept from last year".split()
#: 4,000 characters, with a line break every few words and no sentence in it.
LINES = "\n".join(" ".join(f"{w}{n}" for w in WORDS[n % 9:n % 9 + 3]) for n in range(400))[:4000]
PROSE = " ".join(f"Sentence {n} says that the seeds from tray {n} came up late, and asks whether to sow them again?"
                 if n % 4 == 0 else f"Tray {n} was fine." for n in range(120))[:4000].rsplit(" ", 1)[0]


@pytest.fixture(scope="module")
def browser(_browser_gate):
    yield from _browser_or_sentinel(_browser_gate)


@pytest.fixture
def show(browser):
    pages = []

    def go(inside: str, at: str = "first"):
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        pages.append(page)
        page.set_content(PLACE % inside)
        page.add_script_tag(path=str(STATIC / "you-fit.js"))
        page.evaluate(QUICK)
        page.evaluate(FIT, at)
        _settled(page)
        return page

    yield go
    for page in pages:
        page.close()


def _settled(page):
    """The two frames in which a change is seen and measured are over."""
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 30))))")


def _words(text: str) -> list[str]:
    return text.split()


def _walk(page, button="Later") -> list[str]:
    """What stands on every page of the part, from here on by *button*."""
    seen = []
    while True:
        assert page.evaluate(HOLDS), f"page {len(seen) + 1}"
        seen.append(page.evaluate(READ))
        count = page.locator(".fit-count")
        if count.count():
            at, total = map(int, count.inner_text().split(" of "))
            assert total > 1 and at == (len(seen) if button == "Later" else total + 1 - len(seen))
        step = page.get_by_role("button", name=button)
        if not step.count() or step.get_attribute("aria-disabled") == "true":
            return seen
        assert len(seen) < 200
        step.click()


#: What the input reads as, word by word, however it is laid out.
WHOLE = """() => { const all = document.getElementById("part").cloneNode(true); all.querySelector(".fit-bar")?.remove();
  for (const e of all.querySelectorAll("p, li, td, th, div, button")) e.append(" "); return all.textContent; }"""


@pytest.mark.parametrize("inside", [
    f'<ol><li><div class="live">{LINES}</div></li></ol>',
    f"<ol><li><p>{PROSE}</p></li></ol>",
    "<p>" + " ".join(f"word{n}" for n in range(600)) + "</p>",
    "<ol>" + "".join(f"<li><p>{n}. {PROSE[:n * 37 % 900]}</p><p><b>And</b> {n} more <i>words</i>.</p></li>" for n in range(30)) + "</ol>",
    "<table>" + "".join(f"<tr><td>Row {n}</td><td>Bed {n * 7}</td></tr>" for n in range(60)) + "</table>",
    '<table style="white-space: nowrap"><tr>' + "".join(f"<td>The seeds of tray {n} are on the sill</td>" for n in range(16)) + "</tr></table>",
], ids=["lines", "prose", "no-sentence", "many", "long-table", "wide-table"])
def test_all_of_it_can_be_read_by_stepping(show, inside):
    page = show(inside)
    whole = _words(page.evaluate(WHOLE))
    seen = _walk(page)
    assert len(seen) > 1 and [w for text in seen for w in _words(text)] == whole
    # And back the same way.
    assert _walk(page, "Earlier")[::-1] == seen


@pytest.mark.parametrize("word", ["x" * 4000, "y" * 400])
def test_a_word_wider_than_the_part_wraps(show, word):
    page = show(f"<p>Before it.</p><p>{word}</p><p>After it.</p>")
    text = "".join("".join(_words(t)) for t in _walk(page))
    assert text == f"Beforeit.{word}Afterit."


@pytest.mark.parametrize("item", [
    "<svg width='300' height='620' style='background: green'><rect y='600' width='300' height='20'/></svg>",
    "<img alt='' width='500' height='900' src='data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 width=%22500%22 height=%22900%22/>'>",
    "<div data-fit-whole><svg width='900' height='300' viewBox='0 0 900 300'></svg></div>",
])
def test_a_graphic_too_large_is_drawn_smaller_in_its_proportions(show, item):
    page = show(item)  # its picture is loaded: setting the content waits for that
    was = {"svg": (300, 620), "img": (500, 900)}.get(item[1:4], (900, 300))
    box = page.evaluate("() => { const r = document.querySelector('#part svg, #part img').getBoundingClientRect(); return [r.width, r.height]; }")
    assert page.evaluate(HOLDS) and min(box) > 90
    assert abs(box[0] / box[1] - was[0] / was[1]) < 0.02
    assert page.get_by_role("button").count() == 0  # one thing, all of it there: nothing to step to
    page.evaluate("window.fitted.stop()")
    box = page.evaluate("() => { const r = document.querySelector('#part svg, #part img').getBoundingClientRect(); return [r.width, r.height]; }")
    assert box == list(was)


@pytest.mark.parametrize("item", [
    f"<div style='height: 600px'><p>{PROSE[:400]}</p></div>",
    f"<div data-fit-whole><p>{PROSE}</p></div>",
    f"<div style='height: 200px; overflow: auto'><p>{PROSE}</p></div>",
    f"<button type='button' style='white-space: nowrap'>{PROSE[:900]}</button>",
], ids=["fixed-height", "whole", "scrolling", "button"])
def test_what_cannot_stand_whole_is_still_all_there(show, item):
    page = show(f"<p>First.</p>{item}<p>Last.</p>")
    whole = _words(page.evaluate(WHOLE))
    assert [w for text in _walk(page) for w in _words(text)] == whole


def test_a_thing_to_keep_whole_is_not_parted_when_a_page_holds_it(show):
    row = "<div data-fit-whole><p>Row {n}.</p><p>What it says of tray {n}.</p><p>And its end {n}.</p></div>"
    seen = _walk(show("".join(row.replace("{n}", str(n)) for n in range(9))))
    assert len(seen) > 2
    for n in range(9):
        assert sum(f"Row {n}." in t and f"And its end {n}." in t for t in seen) == 1


def test_a_long_text_is_parted_between_sentences(show):
    seen = _walk(show(f"<p>{PROSE}</p>"))
    assert len(seen) > 2
    for text in seen[:-1]:
        assert text.rstrip()[-1] in ".?", text[-60:]


def test_a_message_that_fits_a_page_is_not_parted(show):
    items = [f"Message {n}. " + "A few words more. " * 9 + f"End {n}." for n in range(7)]
    seen = _walk(show("<ol>" + "".join(f"<li><p>{i}</p></li>" for i in items) + "</ol>"))
    assert len(seen) > 2
    for item in items:
        assert sum(" ".join(_words(item)) in " ".join(_words(text)) for text in seen) == 1, item


def test_what_fits_is_all_there_with_nothing_to_press(show):
    page = show("<p>Short.</p><p>Also short.</p>")
    assert "Also short." in page.evaluate(READ) and page.get_by_role("button").count() == 0
    # Without the script, nothing is hidden either.
    page.set_content(PLACE % f"<p>{PROSE}</p>")
    assert _words(page.evaluate(READ)) == _words(PROSE)


def test_it_stays_at_the_end_while_a_reply_comes_unless_they_stepped_back(show):
    page = show('<ol><li data-fit-start><p>What they asked.</p></li><li><div class="live" id="reply"></div></li></ol>', "last")
    add = "text => document.getElementById('reply').append(text)"
    parts = [f"{PROSE[n:n + 150]} mark{n}. " for n in range(0, 3000, 150)]
    for part in parts[:12]:
        page.evaluate(add, part)
        _settled(page)
        assert page.evaluate(HOLDS)
        assert _words(page.evaluate(READ))[-1] == _words(part)[-1]
    # The words are still the reply's own, whole, for whoever reads them there.
    assert page.evaluate("document.getElementById('reply').textContent") == "".join(parts[:12])
    earlier, later = (page.get_by_role("button", name=n) for n in ("Earlier", "Later"))
    earlier.click()
    here = page.evaluate(READ)
    for part in parts[12:]:
        page.evaluate(add, part)
        _settled(page)
        assert page.evaluate(READ) == here
    expect(earlier).to_be_focused()  # measured anew, their finger is still on it
    # At the end again by their own hand, it follows again.
    while later.get_attribute("aria-disabled") != "true":
        later.click()
    page.evaluate(add, "More to come. " * 40 + "Endmark.")
    _settled(page)
    assert _words(page.evaluate(READ))[-1] == "Endmark."
    earlier.click()
    page.evaluate("window.fitted.to('last')")
    assert _words(page.evaluate(READ))[-1] == "Endmark."


def test_a_question_and_its_answer_start_a_page_of_their_own(show):
    turns = "".join(f"<li data-fit-start><p>Question {n}?</p></li><li><p>{'An answer. ' * 14}</p></li>" for n in range(5))
    page = show(f"<ol>{turns}</ol>", "last")
    text = page.evaluate(READ)
    assert text.lstrip().startswith("Question 4?") and "An answer." in text and "Question 3?" not in text


def _resize(page, **size):
    page.evaluate("size => Object.assign(document.getElementById('part').style, size)", {k: f"{v}px" for k, v in size.items()})
    _settled(page)
    assert page.evaluate(HOLDS)


def test_a_new_size_keeps_their_place(show):
    page = show("".join(f"<p>{PROSE[n * 300:(n + 1) * 300]}</p>" for n in range(12)), "last")
    later, earlier = (page.get_by_role("button", name=n) for n in ("Later", "Earlier"))
    earlier.click()
    earlier.click()
    before = page.locator(".fit-count").inner_text()
    top = _words(page.evaluate(READ))[:5]
    _resize(page, width=800)
    assert page.locator(".fit-count").inner_text() != before
    assert " ".join(top) in " ".join(_words(page.evaluate(READ)))
    _resize(page, width=480)
    assert _words(page.evaluate(READ))[:5] == top
    # Even when for a while all of it fitted, and more came.
    _resize(page, height=4000)
    assert later.count() == 0
    page.evaluate("document.getElementById('part').insertAdjacentHTML('beforeend', '<p>One line more.</p>')")
    _resize(page, height=360)
    assert _words(page.evaluate(READ))[:5] == top


def test_a_new_size_keeps_their_place_among_things_without_words(show):
    page = show("".join(f'<div id="b{n}" style="height: 250px; background: green"></div>' for n in range(3)), "last")
    page.get_by_role("button", name="Earlier").click()
    seen = "() => [...document.querySelectorAll('#part > div[id]')].filter(e => e.getClientRects().length).map(e => e.id)"
    assert page.evaluate(seen) == ["b1"]
    _resize(page, width=500)
    assert page.evaluate(seen) == ["b1"]
    expect(page.get_by_text("2 of 3")).to_be_visible()


def test_it_is_measured_again_when_what_is_in_it_changes(show):
    page = show(f"<p>{PROSE}</p><p id='more' hidden>{PROSE}</p>")
    total = lambda: int(page.locator(".fit-count").inner_text().split(" of ")[1])
    was = total()
    page.evaluate("document.getElementById('more').hidden = false")
    until(page, lambda: total() > was)
    before = total()
    page.evaluate("document.getElementById('more').className = 'big'")
    until(page, lambda: total() > before)
    # A part of it swapped for a short one: everything stands there again.
    page.evaluate("document.getElementById('more').remove(); document.querySelector('#part p').outerHTML = '<p>Done.</p>'")
    expect(page.locator(".fit-bar")).to_have_count(0)
    assert page.evaluate(READ).strip() == "Done."


def test_what_comes_while_a_slow_measuring_rests_is_shown_too(show):
    page = show(f"<p id='text'>{PROSE}</p>", "last")
    # Every measuring takes 200 ms by the clock, so it rests 600 ms after each;
    # and a rest ends when the test says so.
    page.evaluate("""() => { let now = 0; performance.now = () => (now += 200);
      const later = window.setTimeout; window.rests = [];
      window.setTimeout = (act, ms, ...more) => ms === 600 ? window.rests.push(act) : later(act, ms, ...more); }""")
    add = "text => document.getElementById('text').append(text)"
    page.evaluate(add, " And one more.")
    _settled(page)
    assert _words(page.evaluate(READ))[-1] == "more."
    assert page.evaluate("rests.length") == 1
    page.evaluate(add, " " + "Then a good deal more. " * 60 + "Endmark.")
    _settled(page)
    assert not page.evaluate(HOLDS)  # it does rest: what came sticks out for now
    page.evaluate("rests.shift()()")
    _settled(page)
    assert page.evaluate(HOLDS)
    assert _words(page.evaluate(READ))[-1] == "Endmark."
    count = page.locator(".fit-count").inner_text()
    page.evaluate("window.fitted.to('last')")
    assert page.evaluate(HOLDS) and page.locator(".fit-count").inner_text() == count


def test_a_font_that_comes_late_is_measured_with(browser):
    """A real font, held back: its letters are three times as large as those
    that stand in for them, so every line breaks elsewhere."""
    import playwright

    font = next(Path(playwright.__file__).parent.rglob("codicon*.ttf")).read_bytes()
    page, held = browser.new_page(viewport={"width": 1440, "height": 900}), []
    try:
        page.route("**/late.ttf", lambda route: held.append(route))
        letters = " ".join(chr(0xEA60 + n % 60) * 2 for n in range(150))
        page.set_content("<style>@font-face { font-family: late; src: url(http://fonts.example.invalid/late.ttf); size-adjust: 300%; font-display: swap }"
                         "#part p { font-family: late, serif }</style>" + PLACE % f"<p>{letters} Endmark.</p>", wait_until="commit")
        page.add_script_tag(path=str(STATIC / "you-fit.js"))
        page.evaluate(QUICK)
        page.evaluate(FIT, "last")
        until(page, lambda: held)
        _settled(page)  # its own first look at the size is over: only the font is still to come
        total = lambda: int((page.locator(".fit-count").all_inner_texts() or ["1 of 1"])[0].split(" of ")[1])
        before = total()
        held[0].fulfill(status=200, content_type="font/ttf", body=font, headers={"Access-Control-Allow-Origin": "*"})
        until(page, lambda: total() > before)
        assert page.evaluate(HOLDS) and _words(page.evaluate(READ))[-1] == "Endmark."
        count = total()
        page.evaluate("window.fitted.to('last')")
        assert total() == count
    finally:
        page.close()


@pytest.mark.parametrize("inside", [
    f"<p style='overflow-wrap: normal'>{'T' * 4000}</p>",
    f"<div><p style='overflow-wrap: normal; white-space: nowrap'>{'T' * 4000}</p></div>",
])
def test_a_word_wraps_even_where_a_style_says_it_does_not(show, inside):
    page = show(inside)
    seen = _walk(page)
    assert len(seen) > 1 and "".join("".join(_words(t)) for t in seen) == "T" * 4000


@pytest.mark.parametrize("graphic", [
    "<svg width='200' height='900'></svg>",
    "<img alt='' src='data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 width=%22200%22 height=%22900%22/>'>"])
@pytest.mark.parametrize("around", ["padding: 90px", "padding: 200px 10px", "margin: 60px 0; border: 20px solid; padding: 30px"])
@pytest.mark.parametrize("beside", ["", "<p>Under it.</p>"])
def test_a_tall_graphic_stays_inside_whatever_stands_around_it(show, graphic, around, beside):
    page = show(f"<div style='{around}'>{graphic}</div>{beside}")
    find = "() => { const r = document.querySelector('#part svg, #part img').getBoundingClientRect(); return [r.width, r.height]; }"
    wide, tall = page.evaluate(find)
    assert abs(wide / tall - 200 / 900) < 0.03 and tall > 60
    assert _words(" ".join(_walk(page))) == (["Under", "it."] if beside else [])


def test_a_picture_that_comes_later_is_measured_too(show):
    page = show("<p>Before.</p><img alt='' id='late'><p>After.</p>")
    assert page.locator(".fit-bar").count() == 0
    page.evaluate("""() => new Promise(done => { const late = document.getElementById("late"); late.addEventListener("load", done);
      late.src = "data:image/svg+xml," + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="300" height="900"/>'); })""")
    _settled(page)
    seen = _walk(page)
    assert len(seen) > 1 and _words(" ".join(seen)) == ["Before.", "After."]


def test_stopping_leaves_everything_as_it_was(show, browser):
    inside = f'<p>{PROSE}</p><p style="display: flex !important">{"z" * 300}</p><table style="white-space: nowrap"><tr><td>{PROSE[:200]}</td></tr></table>'
    page = show(inside)
    page.evaluate("""() => { window.fitted.stop(); const part = document.getElementById("part");
      part.style.setProperty("padding-bottom", "30px", "important");
      for (const e of [part, ...part.querySelectorAll("[style]")]) e.style.cssText = e.style.cssText;  // written as the browser writes it
      window.was = part.outerHTML;
      window.fitted = SelfLearnFit.fit(part, {at: "first"}); }""")
    assert page.evaluate(HOLDS) and page.get_by_role("button", name="Later").count() == 1
    # Fitted twice, there is still one set of buttons, and the first hold is gone.
    page.evaluate("window.fitted = SelfLearnFit.fit(document.getElementById('part'), {at: 'last'})")
    _settled(page)
    assert page.locator(".fit-bar").count() == 1
    page.get_by_role("button", name="Earlier").click()
    page.evaluate("window.fitted.stop()")
    assert page.evaluate("document.getElementById('part').outerHTML === window.was")
    page.evaluate("text => { document.querySelector('#part p').textContent = text + text; }", PROSE)
    _settled(page)
    assert page.locator(".fit-bar").count() == 0


def test_an_overflow_of_the_part_s_own_comes_back(show):
    page = show(f"<p>{PROSE}</p><div id='box' style='height: 90px; overflow-x: clip; overflow-y: auto'><p>{PROSE}</p></div>")
    page.evaluate("window.fitted.stop()")
    read = """id => { const s = document.getElementById(id).style;
      return ["overflow-x", "overflow-y"].map(n => s.getPropertyValue(n) + s.getPropertyPriority(n)); }"""
    page.evaluate("document.getElementById('part').style.setProperty('overflow-x', 'clip', 'important')")
    was = [page.evaluate(read, n) for n in ("part", "box")]
    assert was[0] == ["clipimportant", ""]
    page.evaluate(FIT, "first")
    assert page.evaluate(read, "part") == was[0]
    page.evaluate("window.fitted.stop()")
    assert [page.evaluate(read, n) for n in ("part", "box")] == was


def test_a_part_with_no_room_shows_everything(show):
    page = show(f"<p>{PROSE}</p>")
    page.evaluate("document.getElementById('part').style.height = '30px'")
    _settled(page)
    assert _words(page.evaluate(READ)) == _words(PROSE)
    assert page.locator(".fit-bar").count() == 0
