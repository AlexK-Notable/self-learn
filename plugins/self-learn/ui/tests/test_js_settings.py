"""Settings navigation, filtering and save outcomes in Chromium."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

import pytest
import uvicorn

from self_learn_ui import ledger, settings_view
from self_learn_ui.app import create_app
from self_learn_ui.env import EnvConfig
from self_learn_ui.models import CliRead
from self_learn_ui.runner import FakeRunner, RunResult

from conftest import _browser_or_sentinel

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page

os.environ.setdefault(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "ms-playwright"),
)

sync_api = pytest.importorskip("playwright.sync_api")

pytestmark = pytest.mark.js

TOKEN = "js-settings-token"


def _row(name, group, label, plain, kind="bool", value=True, source="default", tier="A",
         description="a technical note"):
    return {"name": name, "value": value, "source": source, "kind": kind, "default": value,
            "description": description, "group": group, "label": label, "plain": plain,
            "tier": tier, "warn": None, "note": None}


ROWS = [
    _row("miner.enabled", "runs", "Read my sessions overnight", "Each night, read the day's sessions."),
    _row("overseer.enabled", "runs", "Weekly check", "Once a week, re-check decisions."),
    _row("worker.retry", "runs", "Retry drafts", "Retry interrupted drafts.", kind="int", value=2),
    _row("steward.enabled", "runs", "Nightly review", "Review waiting decisions.", tier="C"),
    _row("miner.max_run_usd", "limits", "Most one overnight read may use", "No new session starts past this.",
         kind="float", value=8.0),
    _row("models.miner", "models", "Overnight read", "The model that reads your sessions.",
         kind="str", value="sonnet"),
    _row("worker.coalesce_secs", "time", "Wait before drafting", "Seconds drafting waits.",
         kind="float", value=600.0, description="seconds the worker sleeps to coalesce a run"),
    _row("worker.repair_timeout_secs", "time", "Repair time limit", "Seconds one repair round may run.",
         kind="float", value=600.0, description="seconds one repair round may run"),
    _row("provider.bedrock.region", "bedrock", "Bedrock region", "The region.", kind="str", value=None),
]


class Server:
    def __init__(self, base_url: str, app, loop, rows) -> None:
        self.base_url = base_url
        self.app = app
        self.loop = loop
        self.rows = rows

    def push_refresh(self) -> None:
        """A broadcast refresh, as the ledger watcher or a verb's post-run push
        sends it: app.js answers it with a full page reload unless a hold applies."""
        self.loop.call_soon_threadsafe(self.app.state.refresh_hub.force_refresh, "front")

    def wait_for_subscriber(self, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.app.state.refresh_hub.subscriber_count >= 1:
                return
            time.sleep(0.02)
        raise AssertionError("the page never opened its event stream")

    @property
    def runner(self) -> FakeRunner:
        return self.app.state.runner


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    patch = pytest.MonkeyPatch()
    rows = [dict(r) for r in ROWS]
    def read(home, env=None):
        return CliRead(data=[dict(r) for r in rows])
    patch.setattr(settings_view, "read_settings", read)
    patch.setattr(ledger, "settings", read)
    home = tmp_path_factory.mktemp("js-settings") / "home"
    home.mkdir()
    # Hand the bound socket to uvicorn so no other worker can claim the port.
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    env = EnvConfig(self_learn_home=home, ui_port=port, ui_browser=None, pane_model="m",
                    pane_budget_usd=1.0, pane_max_turns=5, pane_engine="sdk")
    app = create_app(env=env, token=TOKEN, runner=FakeRunner(), start_watcher=False)
    uv_server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                              log_level="warning", lifespan="on"))
    loop = asyncio.new_event_loop()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(uv_server.serve(sockets=[listener]))

    thread = threading.Thread(target=_run, name="js-settings-uvicorn", daemon=True)
    thread.start()
    deadline = time.monotonic() + 15.0
    while not uv_server.started:
        if time.monotonic() > deadline:
            uv_server.should_exit = True
            patch.undo()
            raise AssertionError("in-process uvicorn never started")
        time.sleep(0.02)
    try:
        yield Server(f"http://127.0.0.1:{port}", app, loop, rows)
    finally:
        uv_server.should_exit = True
        thread.join(timeout=10.0)
        patch.undo()


@pytest.fixture(scope="module")
def browser(server: Server, _browser_gate) -> Iterator["Browser"]:
    yield from _browser_or_sentinel(_browser_gate)


@pytest.fixture
def page(browser: "Browser", server: Server) -> Iterator["Page"]:
    server.runner.calls.clear()
    server.rows[:] = [dict(r) for r in ROWS]
    context = browser.new_context()
    pg = context.new_page()
    pg.goto(f"{server.base_url}/?token={TOKEN}", wait_until="load")
    pg.goto(f"{server.base_url}/settings", wait_until="load")
    pg.wait_for_selector("#setting-row-miner-enabled")
    server.wait_for_subscriber()
    try:
        yield pg
    finally:
        context.close()


def _visible_rows(page: "Page") -> list[str]:
    return page.eval_on_selector_all(
        "li.setting:not([hidden])",
        "els => els.filter(e => e.checkVisibility()).map(e => e.id)")


def _poll(predicate, timeout: float = 5.0) -> bool:
    """htmx settles a swap a beat after inserting it; poll from Python (a
    string predicate would be evaluated in the page, which the CSP refuses)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_typing_searches_beyond_the_selected_group_and_clearing_restores_it(page):
    assert len(_visible_rows(page)) == len([r for r in ROWS if r["group"] == "runs"])
    assert page.is_hidden("#group-time")
    page.fill("#settings-q", "sleeps")
    assert _visible_rows(page) == ["setting-row-worker-coalesce_secs"]
    assert page.is_visible("#group-time")
    assert page.is_hidden("#group-runs")
    assert "1 setting matches" in page.inner_text("[data-settings-status]")
    page.fill("#settings-q", "")
    assert page.is_hidden("#group-time")
    assert "setting-row-miner-enabled" in _visible_rows(page)
    assert page.inner_text("[data-settings-status]").strip() == ""


def test_a_word_hides_the_other_rows_of_a_group_that_still_has_a_match(page):
    """The rows of a group that holds a match are filtered one by one, not only
    hidden along with an empty group. "weekly" is in Weekly check's name and in
    no other row of the same group. Mutation: `row.hidden = !hit` replaced by
    `row.hidden = false` -> red (Read my sessions overnight stays)."""
    assert "setting-row-miner-enabled" in _visible_rows(page)  # positive control
    page.fill("#settings-q", "weekly")
    assert _visible_rows(page) == ["setting-row-overseer-enabled"]
    page.fill("#settings-q", "")
    assert "setting-row-miner-enabled" in _visible_rows(page)


def test_a_search_with_no_match_says_so(page):
    """Mutation: the empty-result line is never unhidden -> red."""
    page.fill("#settings-q", "zzzz")
    assert _visible_rows(page) == []
    assert page.is_visible("[data-settings-none]")
    page.fill("#settings-q", "")
    assert page.is_hidden("[data-settings-none]")


def test_save_shows_only_once_a_value_changed(page):
    """Mutations: the initial `save.hidden = true` removed -> red (the button
    shows on a fresh page); `update` only ever shows, never hides again ->
    red (changing back leaves Save showing)."""
    save = "#setting-row-miner-max_run_usd [data-setting-save]"
    page.click('[data-settings-chip="limits"]')
    assert page.is_hidden(save)
    page.fill("#setting-row-miner-max_run_usd input[name=value]", "9")
    assert page.is_visible(save)
    page.fill("#setting-row-miner-max_run_usd input[name=value]", "8.0")
    assert page.is_hidden(save)
    page.click('[data-settings-chip="runs"]')
    page.select_option("#setting-row-miner-enabled select[name=value]", "0")
    assert page.is_visible("#setting-row-miner-enabled [data-setting-save]")


def test_group_links_keep_drafts_and_support_history_reload_and_legacy_hash(page, server):
    page.select_option("#setting-row-miner-enabled select", "0")
    assert page.is_visible("#group-runs")
    page.click('[data-settings-chip="bedrock"]')
    assert page.is_visible("#setting-row-provider-bedrock-region")
    assert page.is_hidden("#group-runs")
    assert page.url.endswith("?group=bedrock")
    page.go_back()
    assert page.input_value("#setting-row-miner-enabled select") == "0"
    page.go_forward()
    page.reload()
    assert page.is_visible("#setting-row-provider-bedrock-region")
    page.goto(f"{server.base_url}/settings#group-time")
    assert page.is_visible("#setting-row-worker-coalesce_secs")


def test_a_saved_row_comes_back_with_its_save_button_hidden_and_says_saved(page, server):
    """The save goes through the row's own form (`config set`), the swapped-in
    row says it was saved, and its new Save button is hidden again.
    Mutation: the `htmx:load` watcher removed -> red (the swapped row's
    Save button shows)."""
    page.click('[data-settings-chip="limits"]')
    _queue_saved(server, "miner.max_run_usd", 9.0)
    page.fill("#setting-row-miner-max_run_usd input[name=value]", "9")
    page.click("#setting-row-miner-max_run_usd [data-setting-save]")
    page.wait_for_selector("#setting-row-miner-max_run_usd .setting-saved")
    assert server.runner.calls == [["config", "set", "miner.max_run_usd", "--json", "--", "9"]]
    assert "Set in config.yaml" in page.inner_text("#setting-row-miner-max_run_usd")
    # the word "Saved." holds off the page reload the save itself causes (09 §3.5 leg f)
    assert page.locator("#setting-row-miner-max_run_usd .setting-saved[data-verb-success]").count() == 1
    assert _poll(lambda: page.is_hidden("#setting-row-miner-max_run_usd [data-setting-save]"))
    # the same swapped row keeps working: a new edit shows Save again
    page.fill("#setting-row-miner-max_run_usd input[name=value]", "10")
    assert page.is_visible("#setting-row-miner-max_run_usd [data-setting-save]")


# ---- the holds a save puts the page under, and their release (gate r1 MINOR-1) ----

ROW = "#setting-row-miner-max_run_usd"


def _queue_saved(server, name, value):
    row = next(row for row in server.rows if row["name"] == name)
    row.update(value=value, source=f"config:{name}")
    server.runner.queue_result(RunResult(0, stdout=json.dumps(row)))


def _save(page, server, *, value="9", result=None):
    page.click('[data-settings-chip="limits"]')
    if result:
        server.runner.queue_result(result)
    else:
        _queue_saved(server, "miner.max_run_usd", float(value))
    page.fill(f"{ROW} input[name=value]", value)
    page.click(f"{ROW} [data-setting-save]")
    page.wait_for_selector(f"{ROW} [data-setting-message]")


def _mark(page) -> None:
    page.evaluate("window.__mark = 1")


def _reloaded(page, timeout: float = 5.0) -> bool:
    """The page navigated: its marker is gone, or the read raced the navigation."""
    def gone() -> bool:
        try:
            return page.evaluate("window.__mark") is None
        except sync_api.Error:  # "Execution context was destroyed": it is navigating
            return True

    return _poll(gone, timeout)


def _held(page) -> bool:
    """A refresh was pushed and the page did NOT reload for a while."""
    time.sleep(1.8)
    return page.evaluate("window.__mark") == 1


def test_dismissing_saved_releases_the_refresh_it_held(page, server):
    """After a save the page holds a broadcast refresh (leg f) so "Saved." is
    not wiped; Dismiss removes the message and the held refresh fires. The
    positive control is that the refresh was held at all (the page had not
    reloaded 1.8 s after it was pushed). Mutations: the dismiss handler removed
    -> red (no Dismiss reaches the page); `release()` not dispatched after the
    removal -> red (the page never reloads)."""
    _save(page, server)
    assert page.locator(f"{ROW} .setting-saved[data-verb-success]").count() == 1
    _mark(page)
    server.push_refresh()
    assert _held(page)
    page.click(f"{ROW} [data-setting-dismiss]")
    assert page.locator(f"{ROW} [data-setting-message]").count() == 0
    assert _reloaded(page)


def test_dismissing_a_refusal_releases_the_refresh_it_held(page, server):
    """The same for a refused save's strip (leg a). Mutation: the strip loses
    its Dismiss button -> red."""
    _save(page, server, result=RunResult(1, stderr="self-learn config set: miner.max_run_usd='x' is not a float"))
    assert page.locator(f"{ROW} [data-setting-error][data-verb-error]").count() == 1
    _mark(page)
    server.push_refresh()
    assert _held(page)
    page.click(f"{ROW} [data-setting-dismiss]")
    assert page.input_value(f"{ROW} input[name=value]") == "9"
    assert _held(page)  # the edit still holds the refresh after the refusal is dismissed
    page.fill(f"{ROW} input[name=value]", "8.0")
    assert _reloaded(page)


def test_editing_retires_the_message_and_holds_until_the_edit_is_taken_back(page, server):
    """The next edit retires the stale "Saved." but the page stays held while a
    value is half-typed (leg g: a reload would throw the edit away); taking the
    edit back releases the held refresh. Mutations: the edit does not remove
    the message -> red; the dirty marker not set -> red (the refresh reloads
    under the typing); the release after taking the edit back removed -> red."""
    _save(page, server)
    _mark(page)
    server.push_refresh()
    assert _held(page)
    page.fill(f"{ROW} input[name=value]", "11")
    assert page.locator(f"{ROW} [data-setting-message]").count() == 0
    assert page.locator(f"{ROW} form[data-setting-dirty]").count() == 1
    server.push_refresh()  # a NEW refresh arrives while the value is half-typed
    assert _held(page)  # the typed value is still there
    assert page.input_value(f"{ROW} input[name=value]") == "11"
    page.fill(f"{ROW} input[name=value]", "9.0")
    assert _reloaded(page)


def test_a_search_the_server_filtered_clears_in_the_page(page, server):
    """A page opened as `?q=sleeps` is already narrowed by the server; clearing
    the box brings every row back, the group's count follows the search ("1 of
    2", then "2"), and "Show all" goes once the box is empty. Mutations: the
    count update removed -> red; `clear.hidden` removed -> red (Show all
    outlives the search)."""
    page.goto(f"{server.base_url}/settings?q=sleeps", wait_until="load")
    assert page.is_visible("[data-settings-clear]")
    assert page.inner_text("#group-time [data-settings-count]") == "1 of 2 settings"
    assert page.is_visible("#setting-row-worker-coalesce_secs")
    assert "setting-row-miner-enabled" not in _visible_rows(page)
    page.fill("#settings-q", "")
    assert "setting-row-miner-enabled" in _visible_rows(page)
    assert page.is_hidden("[data-settings-clear]")
    assert page.inner_text("#group-time [data-settings-count]") == "2 settings"
    page.fill("#settings-q", "sleeps")
    assert page.inner_text("#group-time [data-settings-count]") == "1 of 2 settings"


def test_group_save_stops_at_refusal_and_retries_only_remaining_drafts(page, server):
    first = "#setting-row-miner-enabled"
    second = "#setting-row-overseer-enabled"
    third = "#setting-row-worker-retry"
    group = page.locator("#group-runs")
    save = group.get_by_role("button", name="Save group")
    assert save.is_disabled()
    assert group.locator(f"{first} select").is_visible()
    assert "from a terminal" in group.locator("#setting-row-steward-enabled").inner_text()
    assert group.locator("#setting-row-steward-enabled form").count() == 0
    page.select_option(f"{first} select", "0")
    page.select_option(f"{second} select", "0")
    page.fill(f"{third} input[name=value]", "3")
    assert save.is_enabled()
    _queue_saved(server, "miner.enabled", False)
    server.runner.queue_result(RunResult(1, stderr="self-learn config set: " + "ExampleRefusal" * 12))
    save.evaluate("button => { button.click(); button.click(); }")
    group.get_by_text("Saved 1 of 3. 1 not attempted.").wait_for()
    assert server.runner.calls == [
        ["config", "set", "miner.enabled", "--json", "--", "0"],
        ["config", "set", "overseer.enabled", "--json", "--", "0"],
    ]
    assert page.is_visible(f"{first} [data-verb-success]")
    assert page.is_visible(f"{second} [data-setting-error]")
    for width in (1024, 390):
        page.set_viewport_size({"width": width, "height": 768})
        assert page.locator(f"{second} [data-setting-error]").evaluate(
            "error => error.getBoundingClientRect().right <= error.closest('.setting').getBoundingClientRect().right"
        )
    assert page.input_value(f"{second} select") == "0"
    assert page.input_value(f"{third} input[name=value]") == "3"
    _queue_saved(server, "overseer.enabled", False)
    _queue_saved(server, "worker.retry", 3)
    save.click()
    group.get_by_text("Saved 2 of 2.").wait_for()
    assert [call[2] for call in server.runner.calls] == [
        "miner.enabled", "overseer.enabled", "overseer.enabled", "worker.retry",
    ]
    assert save.is_disabled()
    page.reload()
    assert page.input_value(f"{first} select") == "0"
    assert page.input_value(f"{third} input[name=value]") == "3"


def test_a_lost_save_reply_requires_readback_and_does_not_resend_a_matching_edit(page, server):
    row = page.locator("#setting-row-miner-enabled")
    _queue_saved(server, "miner.enabled", False)

    def lose_reply(route):
        assert route.fetch().ok  # the server handled the POST before the reply was lost
        route.abort()

    page.route("**/settings/set", lose_reply)
    row.locator("select").select_option("0")
    row.locator("[data-setting-save]").click()
    check = row.get_by_role("button", name="Check current value")
    check.wait_for()
    assert row.locator("[data-setting-save]").is_disabled()
    assert len(server.runner.calls) == 1
    check.click()
    row.get_by_text("The current value matches your edit.").wait_for()
    assert row.locator("select").is_enabled()
    assert row.locator("select").input_value() == "0"
    assert row.locator("[data-setting-save]").is_hidden()
    assert len(server.runner.calls) == 1


def test_acknowledged_write_keeps_receipt_when_effective_read_fails(page, server):
    row = page.locator("#setting-row-miner-enabled")
    _queue_saved(server, "miner.enabled", False)
    page.route("**/settings?setting=miner.enabled", lambda route: route.fulfill(status=503))
    row.locator("select").select_option("0")
    row.locator("[data-setting-save]").click()
    row.get_by_text("Saved. The effective value could not be refreshed.").wait_for()
    assert row.locator("[data-verb-success]").is_visible()
    assert len(server.runner.calls) == 1
    page.unroute("**/settings?setting=miner.enabled")
    row.get_by_role("button", name="Check current value").click()
    row.get_by_role("button", name="Check current value").wait_for(state="hidden")
    assert row.locator("[data-verb-success]").is_visible()
    assert len(server.runner.calls) == 1


def test_receipt_and_effective_value_can_disagree_under_an_override(page, server):
    row = page.locator("#setting-row-miner-enabled")
    assert row.locator("select").input_value() == "1"
    _queue_saved(server, "miner.enabled", False)
    server.rows[0].update(value=True, source="override:miner.enabled", warn="Sample override warning")
    row.locator("select").select_option("0")
    row.locator("[data-setting-save]").click()
    row.get_by_text("Saved to config.yaml. The source shown still supplies the effective value.").wait_for()
    assert row.locator("select").input_value() == "1"
    assert row.locator(".badge-source-override").is_visible()
    assert row.locator("[data-setting-save]").is_hidden()
    assert [call[2] for call in server.runner.calls] == ["miner.enabled"]
