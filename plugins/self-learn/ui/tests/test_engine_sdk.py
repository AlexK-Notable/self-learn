"""``SdkPaneEngine`` tests, driven entirely through the PATH/``cli_path``
-shimmed fake ``claude`` in ``tests/fixtures/fake_claude.py`` (10 §0 rule
7; 10 §3 task U5, bullet 6's scenario list, verbatim): happy path, error
result, mid-stream kill, malformed line -> skip+log, unknown event type
-> skip, interrupt() no-op on ended session. No network, no real model,
anywhere in this file.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from self_learn_ui.engine import BlockStart, FileChanged, PaneContext, Result, TextDelta, ToolUse
from self_learn_ui.engine.base import ChatRefused
from self_learn_ui.engine.sdk import SdkPaneEngine

FAKE_CLI = Path(__file__).parent / "fixtures" / "fake_claude.py"


@pytest.fixture(autouse=True)
def _skip_sdk_version_check(monkeypatch: pytest.MonkeyPatch) -> None:
    # The version check shells out to `<cli_path> -v`; this fake doesn't
    # implement that flag, and it's irrelevant to what these tests cover.
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")


def _engine(*, canon_roots: list[Path] | None = None) -> SdkPaneEngine:
    return SdkPaneEngine(
        model="claude-sonnet-5",
        max_turns=5,
        max_budget_usd=1.0,
        cli_path=FAKE_CLI,
        canon_read_roots_fn=lambda: canon_roots or [],
    )


def _ctx(tmp_path: Path, scenario: str) -> PaneContext:
    bucket = tmp_path / "bucket"
    bucket.mkdir(exist_ok=True)
    return PaneContext(
        record_id="abc123",
        bucket_root=bucket,
        self_learn_home=tmp_path / "home",
        system_prompt="doctrine text",
        first_message=scenario,
    )


async def _drain(agen: AsyncIterator, timeout: float = 15.0) -> list:
    events = []
    ait = agen.__aiter__()
    while True:
        try:
            event = await asyncio.wait_for(ait.__anext__(), timeout=timeout)
        except StopAsyncIteration:
            break
        events.append(event)
    return events


async def test_happy_path(tmp_path: Path) -> None:
    engine = _engine()
    try:
        events = await _drain(engine.start(_ctx(tmp_path, "happy_path")))
    finally:
        await engine.close()

    assert events == [
        BlockStart(kind="text"),
        TextDelta(text="Hello "),
        TextDelta(text="world"),
        # U22 (Y-28 §1): session_id is now mapped from ResultMessage —
        # the fake CLI's fixed SESSION_ID ("fake-session-1", fake_claude.py).
        Result(status="success", cost_usd=0.001, error=None, turns=1, session_id="fake-session-1"),
    ]


async def test_error_result(tmp_path: Path) -> None:
    engine = _engine()
    try:
        events = await _drain(engine.start(_ctx(tmp_path, "error_result")))
    finally:
        await engine.close()

    assert isinstance(events[-1], Result)
    assert events[-1].status == "error_during_execution"
    assert events[-1].error == "boom"


async def test_mid_stream_kill_surfaces_as_an_error_result_never_a_crash(
    tmp_path: Path,
) -> None:
    engine = _engine()
    try:
        events = await _drain(engine.start(_ctx(tmp_path, "mid_stream_kill")))
    finally:
        await engine.close()

    # The partial content that streamed before the crash is preserved...
    assert BlockStart(kind="text") in events
    assert TextDelta(text="partway") in events
    # ...and the abrupt exit becomes a clean Result, never a raised
    # exception out of start() (10 §3 U5's "mid-stream kill" pin).
    assert isinstance(events[-1], Result)
    assert events[-1].status == "error"
    assert events[-1].cost_usd is None
    assert events[-1].error


async def test_malformed_line_is_skipped_and_the_turn_completes(tmp_path: Path) -> None:
    """A raw non-JSON stdout line mid-transcript (the CLI's own transport
    layer skips it, per the installed SDK's ``_parse_stdout_line`` —
    verified in the module docstring) must not interrupt the turn: both
    the delta before and the delta after it arrive, and the turn reaches
    its result normally."""
    engine = _engine()
    try:
        events = await _drain(engine.start(_ctx(tmp_path, "malformed_line")))
    finally:
        await engine.close()

    deltas = [ev.text for ev in events if isinstance(ev, TextDelta)]
    assert deltas == ["before", "after"]
    assert isinstance(events[-1], Result)
    assert events[-1].status == "success"


async def test_unknown_event_type_is_skipped_not_raised(tmp_path: Path) -> None:
    engine = _engine()
    try:
        events = await _drain(engine.start(_ctx(tmp_path, "unknown_event_type")))
    finally:
        await engine.close()

    deltas = [ev.text for ev in events if isinstance(ev, TextDelta)]
    assert deltas == ["A", "B"]
    assert isinstance(events[-1], Result)
    assert events[-1].status == "success"


async def test_unrecognized_stream_delta_type_is_skipped_pure_unit() -> None:
    """The same tolerance, exercised directly on the mapping function with
    no subprocess at all — the sdk engine must not crash on an inner
    ``StreamEvent.event`` shape it has never seen."""
    from claude_agent_sdk import StreamEvent

    engine = _engine()
    weird = StreamEvent(
        uuid="u1",
        session_id="s1",
        event={"type": "content_block_delta", "index": 0, "delta": {"type": "totally_new_delta_kind"}},
        parent_tool_use_id=None,
    )
    assert engine._map_message(weird) == []  # noqa: SLF001 - the mapping function's own contract


async def test_tool_use_and_file_changed_mapping(tmp_path: Path) -> None:
    engine = _engine()
    try:
        events = await _drain(engine.start(_ctx(tmp_path, "tool_use")))
    finally:
        await engine.close()

    assert ToolUse(name="Edit", target="/tmp/example/pending/lrn-abc.md") in events
    assert FileChanged(path="/tmp/example/pending/lrn-abc.md") in events
    assert isinstance(events[-1], Result)
    assert events[-1].status == "success"


async def test_interrupt_is_a_no_op_before_any_session_started() -> None:
    engine = _engine()
    await asyncio.wait_for(engine.interrupt(), timeout=2.0)  # must return promptly, not hang


async def test_interrupt_is_a_no_op_on_an_ended_session(tmp_path: Path) -> None:
    """10 §3 U5's pinned case: once a turn has produced its Result, the
    session is 'ended' for interrupt purposes — calling interrupt() must
    not try to talk to the (now-idle) subprocess."""
    engine = _engine()
    try:
        events = await _drain(engine.start(_ctx(tmp_path, "happy_path")))
        assert isinstance(events[-1], Result)
        await asyncio.wait_for(engine.interrupt(), timeout=2.0)
    finally:
        await engine.close()


async def test_close_is_idempotent() -> None:
    engine = _engine()
    await engine.close()
    await engine.close()  # must not raise on a session that never started


# -- production construction path (interim-review BLOCKER regression) -----
#
# The wave-1 join reconciled `default_canon_read_roots` to one-arg but the
# suite injected a zero-arg fake into EVERY engine/charter test, so the
# production default (SdkPaneEngine built with no canon_read_roots_fn, as
# build_pane_manager's engine_factory does) was never exercised — it would
# have raised TypeError on the FIRST real Iterate. These tests build the
# engine exactly as the factory does and drive _build_options, the method
# every session start runs, with NO fake injected.

def _real_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    skills_root = tmp_path / "skillsrepo"
    (skills_root / "plugins" / "demo" / "skills" / "demo").mkdir(parents=True, exist_ok=True)
    (home / "hosts.yaml").write_text(f"skills_root: {skills_root}\nprojects: []\n")
    return home


def test_build_options_works_with_production_default_canon_fn(tmp_path: Path) -> None:
    """SdkPaneEngine constructed the way build_pane_manager's factory does
    — NO canon_read_roots_fn injected — must build its options (and thus
    its can_use_tool charter) without raising. This is the exact path the
    zero-arg-fake mock theater hid."""
    home = _real_home(tmp_path)
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    engine = SdkPaneEngine(
        model="claude-sonnet-5",
        max_turns=15,
        max_budget_usd=1.0,
        cli_path=str(FAKE_CLI),
    )
    ctx = PaneContext(
        record_id="abc123",
        bucket_root=bucket,
        self_learn_home=home,
        system_prompt="doctrine",
        first_message="hi",
    )
    options = engine._build_options(ctx)  # the per-session-start call
    assert options.can_use_tool is not None  # charter built, no TypeError


def test_result_carries_turn_count() -> None:
    """num_turns flows from ResultMessage into Result.turns (interim-review
    MINOR 4 — the field IS reported by the SDK; it must not render None)."""
    engine = SdkPaneEngine(
        model="claude-sonnet-5",
        max_turns=15,
        max_budget_usd=1.0,
        cli_path=str(FAKE_CLI),
    )

    class _Msg:
        subtype = "success"
        total_cost_usd = 0.01
        is_error = False
        errors: list[str] = []
        result = ""
        num_turns = 4

    mapped = engine._map_result(_Msg())
    assert mapped.turns == 4


# -- U22 (Y-28 §1/§7): session_id mapping + Tier-2 options wiring ---------


def test_result_carries_session_id() -> None:
    """ResultMessage.session_id -> Result.session_id (Y-28 §7's pinned
    unit test) — the id pane.py persists for a later resume=."""
    engine = SdkPaneEngine(
        model="claude-sonnet-5",
        max_turns=15,
        max_budget_usd=1.0,
        cli_path=str(FAKE_CLI),
    )

    class _Msg:
        subtype = "success"
        total_cost_usd = 0.01
        is_error = False
        errors: list[str] = []
        result = ""
        num_turns = 1
        session_id = "sess-abc-123"

    mapped = engine._map_result(_Msg())
    assert mapped.session_id == "sess-abc-123"


def test_result_session_id_absent_defaults_none() -> None:
    """A stub without session_id (or a non-str value) never raises —
    Result.session_id degrades to None, matching FakeEngine turns that
    don't set it."""
    engine = SdkPaneEngine(
        model="claude-sonnet-5",
        max_turns=15,
        max_budget_usd=1.0,
        cli_path=str(FAKE_CLI),
    )

    class _Msg:
        subtype = "success"
        total_cost_usd = 0.01
        is_error = False
        errors: list[str] = []
        result = ""
        num_turns = 1

    assert engine._map_result(_Msg()).session_id is None


def test_build_options_drops_flag_and_wires_session_store_when_root_set(tmp_path: Path) -> None:
    """Y-28 §1/MAJOR-1: with a session-store root wired AND the module
    gate on (the build-trial default), _build_options DROPS
    no-session-persistence and sets session_store + resume=
    ctx.resume_session_id — never both the flag and the store."""
    home = _real_home(tmp_path)
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    engine = SdkPaneEngine(
        model="claude-sonnet-5",
        max_turns=15,
        max_budget_usd=1.0,
        cli_path=str(FAKE_CLI),
        sdk_session_store_root=tmp_path / "sdk-sessions",
    )
    ctx = PaneContext(
        record_id="abc123",
        bucket_root=bucket,
        self_learn_home=home,
        system_prompt="doctrine",
        first_message="hi",
        resume_session_id="prior-session-id",
    )
    options = engine._build_options(ctx)
    assert options.extra_args == {}
    assert options.session_store is not None
    assert options.resume == "prior-session-id"


def test_build_options_fresh_session_still_wires_store_with_no_resume(tmp_path: Path) -> None:
    """A FIRST (non-resumed) session must ALSO get session_store wired
    (so a session_id is captured for a LATER resume) even though
    resume= itself is None this time — Y-28 §7's "no CLI-substrate
    line" pin: the mirror always runs when the root is configured."""
    home = _real_home(tmp_path)
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    engine = SdkPaneEngine(
        model="claude-sonnet-5",
        max_turns=15,
        max_budget_usd=1.0,
        cli_path=str(FAKE_CLI),
        sdk_session_store_root=tmp_path / "sdk-sessions",
    )
    ctx = PaneContext(
        record_id="abc123",
        bucket_root=bucket,
        self_learn_home=home,
        system_prompt="doctrine",
        first_message="hi",
    )
    options = engine._build_options(ctx)
    assert options.session_store is not None
    assert options.resume is None
    assert options.extra_args == {}


def test_build_options_keeps_flag_when_no_session_store_root(tmp_path: Path) -> None:
    """The pre-U22 posture is the safe default for any caller that
    doesn't pass sdk_session_store_root (e.g. an old test construction,
    or a future caller that deliberately opts out of Tier 2) —
    no-session-persistence stays, session_store stays None."""
    home = _real_home(tmp_path)
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    engine = SdkPaneEngine(
        model="claude-sonnet-5",
        max_turns=15,
        max_budget_usd=1.0,
        cli_path=str(FAKE_CLI),
    )
    ctx = PaneContext(
        record_id="abc123",
        bucket_root=bucket,
        self_learn_home=home,
        system_prompt="doctrine",
        first_message="hi",
    )
    options = engine._build_options(ctx)
    assert options.extra_args == {"no-session-persistence": None}
    assert options.session_store is None
    assert options.resume is None


# -- bounded interrupt/close awaits (09 §4.2 as tuned 2026-07-18) ----------
#
# T-E follow-up: the SDK fast-interrupt is ineffective on the
# subscription-auth streaming path, so the escalation ladder is the
# COMMON Esc path — grace/kill tuned to 1 s / 2.5 s, and EVERY await on
# the interrupt/close path is bounded (the Y-14 idle monitor awaits this
# exact path in teardown_parked; an unbounded hang there silently
# re-creates resident-forever).


class _HangingClient:
    """Stands in for ClaudeSDKClient with a wedged transport: interrupt()
    and/or disconnect() never return (or, with ``disconnect_delay``,
    return late — the shield-and-abandon case)."""

    def __init__(
        self,
        *,
        hang_interrupt: bool = False,
        hang_disconnect: bool = False,
        disconnect_delay: float = 0.0,
    ):
        self.hang_interrupt = hang_interrupt
        self.hang_disconnect = hang_disconnect
        self.disconnect_delay = disconnect_delay
        self.interrupt_calls = 0
        self.disconnect_calls = 0
        self.disconnect_completed = False

    async def interrupt(self) -> None:
        self.interrupt_calls += 1
        if self.hang_interrupt:
            await asyncio.sleep(3600)

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        if self.hang_disconnect:
            await asyncio.sleep(3600)
        if self.disconnect_delay:
            await asyncio.sleep(self.disconnect_delay)
        self.disconnect_completed = True


def _wedged_engine(client: _HangingClient, *, grace: float = 0.05, kill: float = 0.12) -> SdkPaneEngine:
    engine = SdkPaneEngine(
        model="claude-sonnet-5",
        max_turns=5,
        max_budget_usd=1.0,
        cli_path=FAKE_CLI,
        canon_read_roots_fn=lambda: [],
        interrupt_grace_secs=grace,
        interrupt_kill_secs=kill,
    )
    engine._client = client  # type: ignore[assignment]  # noqa: SLF001 - wedged transport stand-in
    engine._session_active = True  # noqa: SLF001
    return engine


def test_default_ladder_constants_match_the_tuned_pin() -> None:
    # 09 §4.2 (tuned 2026-07-18): 1 s grace, 2.5 s kill — a keystroke
    # deserves ~2.7 s worst case, not ~5.3 s.
    from self_learn_ui.engine.sdk import (
        DEFAULT_INTERRUPT_GRACE_SECS,
        DEFAULT_INTERRUPT_KILL_SECS,
    )

    assert DEFAULT_INTERRUPT_GRACE_SECS == 1.0
    assert DEFAULT_INTERRUPT_KILL_SECS == 2.5


async def test_hung_sdk_interrupt_call_escalates_to_close_within_grace() -> None:
    # The SDK interrupt() call ITSELF is bounded: a wedged transport
    # must not stall the ladder before it starts.
    client = _HangingClient(hang_interrupt=True)
    engine = _wedged_engine(client)
    await asyncio.wait_for(engine.interrupt(), timeout=2.0)
    assert client.interrupt_calls == 1
    assert client.disconnect_calls == 1  # escalated to close
    assert engine._client is None  # noqa: SLF001


async def test_hung_disconnect_is_abandoned_within_kill_window() -> None:
    # close() must return even when disconnect() never does — logged and
    # abandoned, never a stalled caller.
    client = _HangingClient(hang_disconnect=True)
    engine = _wedged_engine(client)
    await asyncio.wait_for(engine.close(), timeout=2.0)
    assert client.disconnect_calls == 1
    assert engine._client is None  # noqa: SLF001


async def test_abandoned_disconnect_still_runs_to_completion() -> None:
    # Review F1's load-bearing semantics, pinned: the kill bound releases
    # the CALLER, but disconnect() is SHIELDED, never cancelled — the
    # SDK's subprocess terminate/kill escalation must keep running in
    # the background (a cancel would pierce the SDK's shielded
    # escalation and leak a live wedged CLI child).
    client = _HangingClient(disconnect_delay=0.3)
    engine = _wedged_engine(client, grace=0.02, kill=0.05)
    await asyncio.wait_for(engine.close(), timeout=1.0)  # caller bounded
    assert client.disconnect_completed is False  # released before it finished
    await asyncio.sleep(0.4)
    assert client.disconnect_completed is True  # ...and it FINISHED anyway


async def test_hung_interrupt_then_hung_disconnect_still_returns() -> None:
    # Worst case both awaits wedge: total teardown stays bounded by
    # grace + kill — the idle monitor's teardown_parked can never hang.
    client = _HangingClient(hang_interrupt=True, hang_disconnect=True)
    engine = _wedged_engine(client)
    await asyncio.wait_for(engine.interrupt(), timeout=2.0)
    assert client.disconnect_calls == 1


async def test_the_pane_agent_never_carries_an_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S-263: the reader's key is for the nightly reader alone, and
    once there is one, or the route is `api`, an exported ANTHROPIC_API_KEY is
    left out here too: of the session and of the SDK's version check before it.
    Where it would stay, or another provider is set, no chat is started (S-290)."""
    from self_learn.accounts import keys
    from self_learn_ui import cli

    names, ours, theirs = (keys.ANTHROPIC, "ANTHROPIC_API_KEY"), "placeholder-ours", "placeholder-theirs"
    seen = tmp_path / "launches"
    shim = tmp_path / "claude"
    # Each launch notes whose key it was given, never its environment.
    shim.write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        f"whose = {{None: 'none', '': 'none', {ours!r}: 'ours', {theirs!r}: 'theirs'}}\n"
        f"row = [whose.get(os.environ.get(name), 'another') for name in {names!r}]\n"
        f"open({str(seen)!r}, 'a').write(json.dumps(row) + '\\n')\n"
        "if '-v' in sys.argv:\n    print('2.1.358 (Claude Code)', flush=True)\n    sys.exit()\n"
        f"os.execv({sys.executable!r}, [{sys.executable!r}, {str(FAKE_CLI)!r}])\n"
    )
    shim.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.setattr(keys, "_held", {})
    monkeypatch.delenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", raising=False)

    async def launched(*, enter: bool = True) -> list[list[str]]:
        if enter:
            assert cli.main(["paths", "--json"]) == 0
        seen.unlink(missing_ok=True)
        engine = SdkPaneEngine(model="claude-sonnet-5", max_turns=5, max_budget_usd=1.0, cli_path=shim,
                               canon_read_roots_fn=lambda: [])
        try:
            await _drain(engine.start(_ctx(tmp_path, "happy_path")))
        except ChatRefused as exc:
            assert not seen.exists() and engine.refusal(_ctx(tmp_path, "happy_path")) == str(exc)
            assert str(exc).startswith("The chat was not started: ") and "Nothing was sent" in str(exc)
            assert ours not in str(exc) and theirs not in str(exc)
            return []
        finally:
            await engine.close()
        return [json.loads(line) for line in seen.read_text().splitlines()]

    monkeypatch.delenv(keys.ANTHROPIC, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", theirs)
    assert await launched() == [["none", "none"]] * 2  # startup held the exported key
    assert "ANTHROPIC_API_KEY" not in os.environ
    assert await launched() == [["none", "none"]] * 2
    for name, value in (("ANTHROPIC_AUTH_TOKEN", theirs), ("CLAUDE_CODE_USE_BEDROCK", "1"), ("SELF_LEARN_PROVIDER", "bedrock"),
                        ("CLAUDE_CODE_USE_FOUNDRY", "1"), ("ANTHROPIC_CUSTOM_HEADERS", f"x-api-key: {theirs}")):
        with monkeypatch.context() as billed:
            billed.setenv(name, value)
            assert await launched() == [], name
    with monkeypatch.context() as plain:
        plain.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Team: reading")
        assert await launched() == [["none", "none"]] * 2
    monkeypatch.setenv("ANTHROPIC_API_KEY", theirs)
    (home / "config.yaml").write_text("occasions:\n  route: api\n")
    assert await launched() == [["none", "none"]] * 2
    (home / "config.yaml").unlink()
    for name, value in zip(names, (ours, theirs)):
        monkeypatch.setenv(name, value)
    assert (await launched(enter=False))[1] == ["none", "none"]  # the session's own options do it too
    assert await launched() == [["none", "none"]] * 2


async def test_a_chat_is_launched_with_the_environment_that_was_approved(tmp_path: Path, monkeypatch) -> None:
    """S-290: the settings can change between two looks. What was looked at is what the session gets,
    asked first by the pane, before it saves anything, or by the start itself."""
    from self_learn.accounts import money
    from self_learn_ui.engine import sdk

    clean, billed = {"ANTHROPIC_API_KEY": ""}, {"ANTHROPIC_API_KEY": "placeholder-theirs"}
    answers: list[dict[str, str]] = []
    launched: list[dict[str, str]] = []
    monkeypatch.setattr(money, "child_env", lambda *_a, **_k: answers.pop(0))

    class Launched(Exception):
        pass

    def client(options):
        launched.append(options.env)
        raise Launched
    monkeypatch.setattr(sdk, "ClaudeSDKClient", client)
    ctx = _ctx(tmp_path, "happy_path")
    for asked_first in (True, False):
        answers[:] = [clean, billed]
        engine = _engine()
        assert not asked_first or engine.refusal(ctx) is None
        with pytest.raises(Launched):
            await _drain(engine.start(ctx))
        assert launched.pop() == clean and answers == [billed]
        answers[:] = [billed, clean]  # refused for what it was asked about, and nothing approved is left over
        engine = _engine()
        if asked_first:
            assert engine.refusal(ctx)
            continue
        with pytest.raises(ChatRefused):
            await _drain(engine.start(ctx))
        assert not launched
    answers[:] = [clean, billed]
    engine = _engine()
    assert engine.refusal(ctx) is None
    with pytest.raises(ChatRefused):  # approved for another chat, so not for this one
        await _drain(engine.start(_ctx(tmp_path, "another")))


def test_a_chat_takes_its_limits_from_the_settings_when_it_opens(tmp_path: Path, monkeypatch) -> None:
    """S-290. The environment names they had before they were settings still count, below ``config.yaml``."""
    from types import SimpleNamespace

    from self_learn_ui.env import load_env
    from self_learn_ui.pane import build_pane_manager

    home = _real_home(tmp_path)
    hub = SimpleNamespace(publish=None, publish_nowait=None)
    manager = build_pane_manager(env=load_env({"SELF_LEARN_HOME": str(home)}), runner=None, app_hub=hub, refresh_hub=hub)

    def limits():
        engine = manager._engine_factory()
        return engine._max_turns, engine._max_budget_usd

    assert limits() == (15, 1.0)
    monkeypatch.setenv("SELF_LEARN_PANE_MAX_TURNS", "30")
    monkeypatch.setenv("SELF_LEARN_PANE_BUDGET_USD", "2.50")
    assert limits() == (30, 2.5)
    (home / "config.yaml").write_text("pane:\n  max_turns: 7\n  max_budget_usd: 0.5\n")
    assert limits() == (7, 0.5)
