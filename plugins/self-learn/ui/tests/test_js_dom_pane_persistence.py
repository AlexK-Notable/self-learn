"""U22 (Y-28, 10 §3 U22 row / §7's js-marked obligation) — the collapsed
prior-conversation card, driven in a REAL browser against a REAL server
(FW-17's harness pattern, mirrored from test_js_dom.py; a separate module
rather than an addition to that shared file, to stay additive-only on a
file other in-flight f5-round units also touch).

Setup seeds the PERSISTED STORE directly (``PaneManager._store`` —
legitimate white-box test setup, not mocking the code under test) rather
than driving a real SDK session, so these tests need no model/network —
consistent with 10 §0 rule 7 for the DOM legs; the live SDK trial lives
in ``docs/specs/self-learn/fixtures/ui-trials.md`` instead.

Covers §7's pinned obligation: the card renders inside
``#pane-region-wrapper`` (no new region), Resume/View/Start-fresh swap
the SAME id, and Resume is absent when ``resumable == False``.
"""

from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import uvicorn

from self_learn_ui.app import create_app
from self_learn_ui.env import EnvConfig
from self_learn_ui.pane import STATE_ENDED, _Live
from self_learn_ui.runner import FakeRunner
from self_learn_ui.store import PaneTranscriptStore

from support import make_behavior, make_env, seed_record

from conftest import _browser_or_sentinel

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page

# Pin Playwright's browser registry to its REAL location NOW, at import
# (mirrors test_js_dom.py's identical block). `conftest.py`'s
# `_browser_gate`/`_floor_playwright_browsers_path` reassert the
# identical value at fixture time (U-browserfail) -- this module-level
# copy stays, since it is what makes THIS constant correct even when
# this module is the ONLY one of the Playwright trio collected.
os.environ.setdefault(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "ms-playwright"),
)

# Playwright's python package is an optional dev extra; the whole module
# skips cleanly when it is missing. A missing Chromium BUILD is a
# different matter (U-browserfail): `conftest.py`'s `browser`/
# `_browser_gate` fixtures now FAIL every dependent test below instead
# of skipping it.
sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = pytest.mark.js

_STARTUP_TIMEOUT_S = 15.0
_SHUTDOWN_TIMEOUT_S = 10.0

TOKEN = "js-dom-pane-persistence-token"

REC_RESUMABLE = "lrn-aa000001"  # pending, bucket_dir matches -> resumable
REC_REHOMED = "lrn-bb000002"  # still pending, but bucket_dir moved -> NOT resumable (§4e)
REC_RETRY = "lrn-cc000003"  # F3: retry/close_pane keymap targets (§6, this module's own fixture)


class ServerHandle:
    def __init__(self, base_url: str, app, loop: asyncio.AbstractEventLoop) -> None:
        self.base_url = base_url
        self.app = app
        self._loop = loop

    @property
    def pane_manager(self):
        return self.app.state.pane_manager


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ServerHandle]:
    tmp_path = tmp_path_factory.mktemp("js-dom-pane-persist")
    sandbox = make_env(tmp_path, skills=("s", "t"))

    resumable_record = make_behavior(scope="skill:s", record_id=REC_RESUMABLE)
    resumable_path = seed_record(sandbox.ledger, resumable_record)
    resumable_bucket_dir = resumable_path.parent.parent

    rehomed_record = make_behavior(scope="skill:s", record_id=REC_REHOMED)
    rehomed_path = seed_record(sandbox.ledger, rehomed_record)
    rehomed_original_bucket_dir = rehomed_path.parent.parent
    # Simulate a rehome (§4e MAJOR-2): the record STAYS pending but its
    # bucket moves — Detail must still render it (status pending, no
    # resolved-elsewhere redirect), while the recorded transcript's
    # bucket_dir (below) points at the OLD location.
    new_bucket_dir = sandbox.ledger / "skills" / "t"
    new_pending = new_bucket_dir / "pending" / f"{REC_REHOMED}.md"
    new_pending.parent.mkdir(parents=True, exist_ok=True)
    new_pending.write_bytes(rehomed_path.read_bytes())
    rehomed_path.unlink()

    # F3's retry/close_pane targets (§6): a plain pending record — the
    # live pane state itself is seeded per-test directly on
    # PaneManager._live (below), never baked in here, since it is
    # mutable CURRENT state (unlike the store's append-only history
    # above) that each test sets up fresh immediately before opening
    # the page.
    seed_record(sandbox.ledger, make_behavior(scope="skill:s", record_id=REC_RETRY))

    # Hand the bound socket to uvicorn so no other worker can claim the port.
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    env = EnvConfig(
        self_learn_home=sandbox.ledger,
        ui_port=port,
        ui_browser=None,
        pane_model="test-model",
        pane_budget_usd=1.0,
        pane_max_turns=5,
        pane_engine="sdk",
    )
    app = create_app(env=env, token=TOKEN, runner=FakeRunner(), start_watcher=False)

    # Seed BOTH transcripts directly into the manager's own store — a
    # tmp_path-rooted store (never the real cache_dir()), independent of
    # PaneManager's lazy production wiring.
    store = PaneTranscriptStore(tmp_path / "seeded-panes")
    app.state.pane_manager._store = store
    app.state.pane_manager._pruned_once = True  # skip the opportunistic prune for this seeded store

    store.start_new(REC_RESUMABLE, record_id_or_bucket=REC_RESUMABLE, bucket_dir=str(resumable_bucket_dir))
    store.append_block(REC_RESUMABLE, kind="text", html="<p>hello from a prior turn</p>")
    store.append_block(REC_RESUMABLE, kind="tool", tool_name="Read", tool_target="/x/y")
    store.append_result(
        REC_RESUMABLE, status="success", cost_usd=0.01, turns=1, error=None, cap_hit=False, session_id="sdk-sess-1"
    )

    # Recorded against the ORIGINAL bucket_dir — the record itself now
    # lives in "t", so the §4e bucket-match clause fails -> not resumable.
    store.start_new(REC_REHOMED, record_id_or_bucket=REC_REHOMED, bucket_dir=str(rehomed_original_bucket_dir))
    store.append_block(REC_REHOMED, kind="text", html="<p>a conversation before the rehome</p>")
    store.append_result(
        REC_REHOMED, status="success", cost_usd=0.01, turns=1, error=None, cap_hit=False, session_id="sdk-sess-2"
    )

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    uv_server = uvicorn.Server(config)
    loop = asyncio.new_event_loop()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(uv_server.serve(sockets=[listener]))

    thread = threading.Thread(target=_run, name="js-dom-pane-persist-uvicorn", daemon=True)
    thread.start()

    deadline = time.monotonic() + _STARTUP_TIMEOUT_S
    while not uv_server.started:
        if time.monotonic() > deadline:
            uv_server.should_exit = True
            raise AssertionError("in-process uvicorn never started")
        time.sleep(0.02)

    try:
        yield ServerHandle(f"http://127.0.0.1:{port}", app, loop)
    finally:
        uv_server.should_exit = True
        thread.join(timeout=_SHUTDOWN_TIMEOUT_S)


@pytest.fixture(scope="module")
def browser(server: ServerHandle, _browser_gate) -> Iterator["Browser"]:
    """U-browserfail: see `test_js_dom.py`'s identical `browser`
    fixture -- the launch/probe/escape-hatch logic lives once in
    `conftest.py`'s `_browser_or_sentinel`."""
    yield from _browser_or_sentinel(_browser_gate)


@pytest.fixture
def page(browser: "Browser", server: ServerHandle) -> Iterator["Page"]:
    context = browser.new_context()
    pg = context.new_page()
    try:
        yield pg
    finally:
        context.close()


def _open(page: "Page", server: ServerHandle, path: str) -> None:
    if not page.context.cookies():
        page.goto(f"{server.base_url}/?token={TOKEN}", wait_until="load")
    page.goto(f"{server.base_url}{path}", wait_until="load")


def _seed_errored_live(server: ServerHandle, record_id: str) -> None:
    """F3's retry/close_pane targets need a LIVE (non-idle) pane session
    with ``error_message`` set — ``pane.html`` gates the retry button on
    that field and needs ``pane_split`` (``state != idle``) for either
    button to render at all. White-box seeding of ``PaneManager._live``
    directly, same posture as this file's own module docstring re:
    seeding the persisted store — driving a real SDK session to an error
    state has no place in this suite (10 §0 rule 7). ``engine=None``
    (the dataclass default) keeps a subsequent real ``close()`` call
    safe: no engine to tear down."""
    server.pane_manager._live = _Live(
        record_id=record_id,
        state=STATE_ENDED,
        error_message="the session hit an error",
    )


def _hold_post(page: "Page", suffix: str) -> dict:
    """Intercept the next POST whose URL ends in *suffix*, capturing the
    Route object for a LATER `.fulfill()` rather than resolving it now
    (mirrors test_js_dom.py's helper of the same name — reimplemented
    here rather than imported, per this module's own additive-only,
    self-contained convention). Used for `retry`: `pane_retry` calls
    `PaneManager.start()` for real (a genuine SDK engine call, no test
    override at this file's `create_app()` level either) — interception
    proves "the control was activated" without ever letting the request
    reach the real handler."""
    held: dict = {}

    def handler(route) -> None:
        if route.request.method == "POST" and route.request.url.endswith(suffix):
            held["route"] = route
        else:
            route.continue_()

    page.route("**/*", handler)
    return held


def _wait_for_held(page: "Page", held: dict, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while "route" not in held:
        if time.monotonic() > deadline:
            raise AssertionError("the expected POST was never intercepted")
        page.wait_for_timeout(20)  # keep dispatching route callbacks


# ------------------------------------------------------------------ tests


def test_resumable_card_renders_inside_pane_region_wrapper(page: "Page", server: ServerHandle) -> None:
    _open(page, server, f"/record/{REC_RESUMABLE}")
    wrapper = page.locator("#pane-region-wrapper")
    assert wrapper.count() == 1
    assert wrapper.locator(".pane-prior-conversation").count() == 1
    summary = wrapper.locator(".pane-prior-summary").inner_text()
    assert "2 blocks" in summary
    assert "waiting for you" in summary


def test_resumable_card_shows_resume_view_and_start_fresh(page: "Page", server: ServerHandle) -> None:
    _open(page, server, f"/record/{REC_RESUMABLE}")
    wrapper = page.locator("#pane-region-wrapper")
    buttons = wrapper.locator(".pane-prior-controls button")
    labels = [buttons.nth(i).inner_text() for i in range(buttons.count())]
    assert "Resume" in labels
    assert "View" in labels
    assert "Start fresh" in labels


def test_rehomed_card_has_no_resume_button(page: "Page", server: ServerHandle) -> None:
    """Resume is absent when resumable == False (§7's pinned js
    assertion) — this record was REHOMED (stays pending, but its bucket
    moved — §4e MAJOR-2), so its persisted transcript still shows
    (has_persisted_transcript) but is view/start-fresh only."""
    _open(page, server, f"/record/{REC_REHOMED}")
    wrapper = page.locator("#pane-region-wrapper")
    assert wrapper.locator(".pane-prior-conversation").count() == 1
    buttons = wrapper.locator(".pane-prior-controls button")
    labels = [buttons.nth(i).inner_text() for i in range(buttons.count())]
    assert "Resume" not in labels
    assert "View" in labels
    assert "Start fresh" in labels
    summary = wrapper.locator(".pane-prior-summary").inner_text()
    assert "finished" in summary


def test_view_swaps_same_id_to_readonly_transcript_and_back(page: "Page", server: ServerHandle) -> None:
    _open(page, server, f"/record/{REC_RESUMABLE}")
    page.locator("#pane-region-wrapper .pane-prior-controls button", has_text="View").click()
    page.wait_for_selector("#pane-region-wrapper #pane-transcript")
    wrapper = page.locator("#pane-region-wrapper")
    # Still the SAME id — no new region — and the transcript is visible.
    assert wrapper.count() == 1
    assert "hello from a prior turn" in wrapper.inner_text()
    assert wrapper.locator(".pane-lifecycle-note", has_text="view only").count() == 1
    # No live controls in view-only mode.
    assert wrapper.locator("#pane-input-form").count() == 0

    # Back returns to the collapsed card, same id.
    page.locator("#pane-region-wrapper button", has_text="Back").click()
    page.wait_for_selector("#pane-region-wrapper .pane-prior-conversation")
    assert page.locator("#pane-region-wrapper").count() == 1


# ---------------------------------------------------- F3: retry / close_pane
# (10 §3, js; the other 8 of 10 never-pressed-keymap-action tests live in
# test_js_dom.py — these two need pane state that file's shared fixture
# cannot build: pane.html:48's `pane.error_message` gate for `r`,
# `pane_split` for `q`. Each presses the key in a context where the
# control renders and asserts the control was activated (spec §6's F3
# rule) — never that the key was merely accepted.


def test_retry_presses_r_and_posts_pane_retry(page: "Page", server: ServerHandle) -> None:
    _seed_errored_live(server, REC_RETRY)
    _open(page, server, f"/record/{REC_RETRY}")
    page.wait_for_selector('[data-key-action="retry"]')
    held = _hold_post(page, "/pane/retry")
    page.keyboard.press("r")
    _wait_for_held(page, held)
    assert held["route"].request.url.endswith(f"/record/{REC_RETRY}/pane/retry")
    held["route"].fulfill(status=200, content_type="text/html", body="<div>ok</div>")


def test_close_pane_presses_q_and_ends_the_session(page: "Page", server: ServerHandle) -> None:
    """Unlike `retry`, this is safe to let run for real: the seeded live
    session carries no engine (`_Live`'s own default), so
    `PaneManager.close` never touches an SDK engine — letting the real
    request complete is a STRONGER proof the control was activated than
    interception would be (the server-side effect, `_live` clearing plus
    the redirect, is actually observed rather than merely dispatched)."""
    _seed_errored_live(server, REC_RETRY)
    _open(page, server, f"/record/{REC_RETRY}")
    page.wait_for_selector('[data-key-action="close_pane"]')
    # The redirect leads back to the URL the page is already on, so waiting for
    # that URL waits for nothing: wait for the navigation itself, which the
    # server's answer starts, after the session has ended.
    with page.expect_navigation(url=f"{server.base_url}/record/{REC_RETRY}"):
        page.keyboard.press("q")
    assert server.pane_manager.active_record_id is None


def test_close_pane_click_on_bucket_pane_actually_closes(page: "Page", server: ServerHandle) -> None:
    """UI-walk defect fix: `bucket_pane_ctx` sets `record_id` to the
    bucket's synthetic session key (`bucket:<scope>/<name>` —
    `pane.bucket_session_key`'s own format), and `pane.html`'s Close (q)
    button used to carry `hx-include="#form-action-bar-{{ record_id }}"`
    unconditionally. A colon is not valid inside a CSS id selector, and
    htmx parses `hx-include` as one via `querySelectorAll` — which
    THROWS for "#form-action-bar-bucket:skill/t" instead of matching
    nothing, aborting the click's request before the POST ever left the
    browser. Positive control FIRST (gate M1's own discipline): the
    button must actually be present and its `hx-include` value must be
    the exact string that used to explode, so a future refactor that
    changes the synthetic key format can't make this test pass for the
    wrong reason. Reproduces on a page LOAD with an already-live bucket
    pane (bucket.html's own `{% if pane_split %}` branch), not just
    after an htmx swap — the bug was present at both entry points."""
    from self_learn_ui.pane import STATE_STREAMING, bucket_session_key

    key = bucket_session_key("skill", "t")
    server.pane_manager._live = _Live(record_id=key, state=STATE_STREAMING)
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    _open(page, server, "/bucket/skill/t?queue=1")
    button = page.locator('[data-key-action="close_pane"]')
    button.wait_for()
    assert button.inner_text() == "Close (q)"  # positive control: the right button
    assert "form-action-bar-bucket" not in (button.get_attribute("hx-include") or "")

    button.click()
    page.wait_for_selector('[data-key-action="close_pane"]', state="detached")
    page.wait_for_url(f"{server.base_url}/bucket/skill/t?queue=1", timeout=5000)
    assert errors == []
    assert server.pane_manager.active_record_id is None


def test_close_pane_presses_q_on_bucket_pane_actually_closes(page: "Page", server: ServerHandle) -> None:
    """Same defect, the keyboard leg: `q` dispatches through
    `clickAction`, which synthesizes a `.click()` on the same element —
    covered separately since the task description explicitly asks
    whether the key, the click, or both are dead."""
    from self_learn_ui.pane import STATE_STREAMING, bucket_session_key

    key = bucket_session_key("skill", "t")
    server.pane_manager._live = _Live(record_id=key, state=STATE_STREAMING)
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    _open(page, server, "/bucket/skill/t?queue=1")
    page.wait_for_selector('[data-key-action="close_pane"]')

    page.keyboard.press("q")
    page.wait_for_selector('[data-key-action="close_pane"]', state="detached")
    page.wait_for_url(f"{server.base_url}/bucket/skill/t?queue=1", timeout=5000)
    assert errors == []
    assert server.pane_manager.active_record_id is None
