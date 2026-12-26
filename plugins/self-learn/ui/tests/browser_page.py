"""What the browser tests share so that no assertion depends on how fast the
machine is: the page's own clock held by the test, and a way to know that the
page is listening to the app's events, or has worked through those sent so far."""

from __future__ import annotations

import time
from collections.abc import Callable
from itertools import count
from typing import Any

#: How long to wait for something that must come. Only ever a limit.
PATIENCE = 20.0

_numbers = count(1)

#: Runs in every document before its own scripts. Keeps the number of the last
#: "test-ping" the page's stream brought (app.js ignores the type), and how many
#: refreshes.
_STREAM = """(() => {
  const Real = window.EventSource;
  window.__ping = 0;
  window.__refreshes = 0;
  function Stream(...args) {
    const source = new Real(...args);
    source.addEventListener("message", event => {
      const {type, n} = JSON.parse(event.data);
      if (type === "test-ping") window.__ping = n;
      if (type === "refresh") window.__refreshes += 1;
    });
    return source;
  }
  Object.setPrototypeOf(Stream, Real);
  Stream.prototype = Real.prototype;
  window.EventSource = Stream;
})()"""


def until(page, true: Callable[[], Any], what: str = "it never came") -> None:
    """Wait for *true*, letting Playwright's own events in meanwhile."""
    end = time.monotonic() + PATIENCE
    while not true():
        assert time.monotonic() < end, what
        page.wait_for_timeout(20)


def watch_stream(page) -> None:
    """Once for a page, before it is opened."""
    page.add_init_script(_STREAM)


def stream_up(page, publish: Callable[[dict], None]) -> None:
    """Returns when this very document hears the app (a count of connected pages
    can be that of a page just left)."""
    end = time.monotonic() + PATIENCE
    while not page.evaluate("window.__ping"):
        assert time.monotonic() < end, "the page never heard the app's events"
        publish({"type": "test-ping", "n": next(_numbers)})
        page.wait_for_timeout(20)


def events_in(page, publish: Callable[[dict], None]) -> None:
    """Every event published so far through the same hub has been handled."""
    n = next(_numbers)
    publish({"type": "test-ping", "n": n})
    until(page, lambda: page.evaluate("window.__ping") >= n, "the page's event stream is gone")


def stop_clock(page) -> None:
    """From here on the page's time passes only by ``page.clock.run_for``.
    Timers set before it are not touched."""
    page.clock.install(time=1_800_000_000)
    page.clock.pause_at(1_800_000_060)


#: One look at the page: its fonts are in, and what watches for a new size has
#: been told (an observer made last is told last). Null while a request is on
#: its way: a fetch counted by the page's ``window.flying``, or one of htmx.
_LOOK = """async () => {
  const drawn = () => new Promise(done => new ResizeObserver((_, eye) => { eye.disconnect(); done(); }).observe(document.documentElement));
  await drawn();
  await document.fonts.ready;
  await drawn();
  return window.flying || document.querySelector(".htmx-request") ? null : document.documentElement.outerHTML; }"""


def settled(page) -> None:
    """The page, whose clock stands (``stop_clock``), has come to rest: its time
    goes on in steps of 50 ms, in which it draws and measures, until one changes
    nothing. A page that leaves for another meanwhile is that other one."""
    end = time.monotonic() + PATIENCE
    before = None
    while True:
        try:
            now = page.evaluate(_LOOK)
            page.clock.run_for(50)
        except Exception as gone:  # noqa: BLE001 - Playwright's own Error, by what it says
            if "Execution context was destroyed" not in str(gone):
                raise
            now = None
        if now is not None and now == before:
            return
        before = now
        assert time.monotonic() < end, "the page never came to rest"
