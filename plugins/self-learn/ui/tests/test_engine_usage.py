"""S-NEXT-usage: each message in the chat beside a lesson is a call in the usage database."""

from __future__ import annotations

import asyncio
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from self_learn.primitives import locks
from self_learn.sdksession.fake import FakeSdkClient
from self_learn.usage import db, limits, record
from self_learn_ui import ask_runner, chat_usage
from self_learn_ui.engine import sdk
from self_learn_ui.engine.base import PaneContext

SID = "0b0b0b0b-1c1c-2d2d-3e3e-4f4f4f4f4f4f"


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    subprocess.run(["git", "init", "-q", str(home)], check=True)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    return home


def rows(home, table, columns):
    db.save(home, [])  # as the end of any run does: what a call left waiting is added
    with closing(db.read_only(home)) as base:
        return base.execute(f"SELECT {columns} FROM {table} ORDER BY rowid").fetchall()


def answer(total):
    return [AssistantMessage(content=[TextBlock(text="x")], model="claude-opus-5-6", message_id=str(total), session_id=SID,
                             usage={"input_tokens": 3, "output_tokens": 1}),
            ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id=SID,
                          total_cost_usd=total, usage={"input_tokens": 3, "output_tokens": 9},
                          model_usage={"claude-opus-5-6": {"inputTokens": 3, "outputTokens": 9, "cacheReadInputTokens": 0,
                                                           "cacheCreationInputTokens": 0, "costUSD": total}})]  # type: ignore[arg-type]


class Client(FakeSdkClient):
    """One list of messages for each turn; an exception in it is raised."""

    def __init__(self, home: Path, *turns: list, hang: bool = False) -> None:
        super().__init__(pid=None)
        self.home, self.turns, self.hang, self.seen = home, iter(turns), hang, []

    async def query(self, prompt):
        self.seen.append(rows(self.home, "calls", "ending")[-1][0])

    async def receive_response(self):
        for message in next(self.turns):
            if isinstance(message, BaseException):
                raise message
            yield message
        if self.hang:
            await asyncio.sleep(30)


def chat(home, monkeypatch, client, script):
    monkeypatch.setattr(sdk, "ClaudeSDKClient", lambda options: client)
    engine = sdk.SdkPaneEngine(model="opus", max_turns=5, max_budget_usd=1.0)
    context = PaneContext(record_id="abc123", bucket_root=home, self_learn_home=home, system_prompt="d", first_message="hello")
    asyncio.run(script(engine, context))  # waits for the saves going on beside it


async def heard(events):
    return [event async for event in events]


def test_each_message_is_a_call_with_its_own_part_of_the_running_total(home, monkeypatch):
    async def script(engine, context):
        await heard(engine.start(context))
        await heard(engine.send("and then?"))
        await engine.close()

    client = Client(home, answer(0.25), answer(0.75))
    chat(home, monkeypatch, client, script)
    assert client.seen == [None, None]  # each row was there before its message was sent
    assert rows(home, "runs", "job, started_by, ending") == [("chat", rows(home, "runs", "started_by")[0][0], "ok")]
    assert rows(home, "calls", "step, ending, payer, resumed, session_total_usd, reported_usd, prompt_chars") == [
        ("chat.turn", "answered", "plan", 0, 0.25, 0.25, 5), ("chat.turn", "answered", "plan", 1, 0.75, 0.5, 9)]


@pytest.mark.parametrize("turn, ending", [([RuntimeError("gone")], "failed"), ([], "interrupted")])
def test_a_turn_without_an_answer_still_ends(home, monkeypatch, turn, ending):
    async def script(engine, context):
        await heard(engine.start(context))
        await engine.close()

    chat(home, monkeypatch, Client(home, turn), script)
    assert rows(home, "calls", "ending, reported_usd") == [(ending, None)]


def test_a_page_that_goes_away_in_the_middle_ends_the_turn(home, monkeypatch):
    async def script(engine, context):
        task = asyncio.create_task(heard(engine.start(context)))
        while not client.seen:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    client = Client(home, answer(0.25)[:1], hang=True)
    chat(home, monkeypatch, client, script)
    assert rows(home, "calls", "ending, tokens_known") == [("interrupted", "partial")]


def test_a_turn_after_one_that_lost_its_answer_does_not_pay_for_it(home, monkeypatch):
    async def script(engine, context):
        await heard(engine.start(context))
        await heard(engine.send("and then?"))
        await heard(engine.send("and now?"))
        await engine.close()

    chat(home, monkeypatch, Client(home, answer(0.25)[:1], answer(3.0), answer(3.5)), script)
    assert rows(home, "calls", "ending, resumed, session_total_usd, reported_usd, claude_session_id") == [
        ("interrupted", 0, None, None, SID), ("answered", 1, 3.0, None, SID), ("answered", 1, 3.5, 0.5, SID)]


@pytest.mark.parametrize("last, ending", [([RuntimeError("gone")], "failed"), ([], "interrupted"), (answer(0.25), "ok")])
def test_a_chat_ends_as_its_last_turn_did(home, monkeypatch, last, ending):
    async def script(engine, context):
        await heard(engine.start(context))
        await engine.close()

    chat(home, monkeypatch, Client(home, last), script)
    assert rows(home, "runs", "ending") == [(ending,)]


def test_a_chat_does_not_wait_for_a_busy_record(home, monkeypatch):
    db.save(home, [])
    lock = db.folder(home) / "usage.lock"
    took = []

    async def script(engine, context):
        began = time.monotonic()
        await heard(engine.start(context))
        took.append(time.monotonic() - began)
        await engine.close()

    client = Client(home, answer(0.25))
    client.query = FakeSdkClient(pid=None).query  # type: ignore[method-assign]
    with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=0):
        chat(home, monkeypatch, client, script)
    assert took[0] < 0.4 and rows(home, "calls", "ending") == [("answered",)]


@pytest.mark.parametrize("broken", ["Call", "run_row"])
def test_a_broken_record_leaves_the_chat_and_its_closing_alone(home, monkeypatch, broken):
    def fails(*_a, **_k):
        raise RuntimeError("no")

    monkeypatch.setattr(record, broken, fails)
    client = Client(home, answer(0.25))
    client.query = FakeSdkClient(pid=None).query  # type: ignore[method-assign]
    got = []

    async def script(engine, context):
        got.extend(await heard(engine.start(context)))
        await engine.close()

    chat(home, monkeypatch, client, script)
    assert got[-1].cost_usd == 0.25 and client.disconnect_calls == 1


def test_a_chat_whose_threads_are_gone_is_still_answered_and_closed(home, monkeypatch):
    def gone(*_a, **_k):
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(asyncio, "to_thread", gone)
    monkeypatch.setattr(asyncio.BaseEventLoop, "run_in_executor", gone)
    client = Client(home, answer(0.25))
    client.query = FakeSdkClient(pid=None).query  # type: ignore[method-assign]
    got = []

    async def script(engine, context):
        got.extend(await heard(engine.start(context)))
        await engine.close()

    chat(home, monkeypatch, client, script)
    assert got[-1].cost_usd == 0.25 and client.disconnect_calls == 1


def test_a_chat_goes_on_when_nothing_can_be_recorded(home, monkeypatch):
    def broken(*_a, **_k):
        raise sqlite3.OperationalError("no")

    monkeypatch.setattr(db, "save", broken)
    client = Client(home, answer(0.25))
    client.query = FakeSdkClient(pid=None).query  # type: ignore[method-assign]
    got = []

    async def script(engine, context):
        got.extend(await heard(engine.start(context)))

    chat(home, monkeypatch, client, script)
    assert got[-1].cost_usd == 0.25


def test_a_chat_refused_over_who_pays_is_recorded_as_never_sent(home, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")

    async def script(engine, context):
        assert engine.refusal(context)

    chat(home, monkeypatch, Client(home), script)
    assert rows(home, "calls", "step, ending, payer, prompt_chars") == [("chat.turn", "not-started", "api-key", 5)]
    assert rows(home, "runs", "job, ending") == [("chat", "failed")]


def test_a_chat_whose_claude_code_does_not_start_was_never_sent(home, monkeypatch):
    class Missing(Client):
        async def connect(self):
            raise OSError("no claude here")

    async def script(engine, context):
        with pytest.raises(OSError):
            await heard(engine.start(context))

    chat(home, monkeypatch, Missing(home), script)
    assert rows(home, "calls", "ending") == [("not-started",)]


def test_each_message_says_how_near_the_chats_limits_it_came(home, monkeypatch):
    async def script(engine, context):
        await heard(engine.start(context))
        await engine.close()

    chat(home, monkeypatch, Client(home, answer(0.25)), script)
    assert rows(home, "limit_checks", "limit_name, value, used_after, reached") == [
        ("pane.max_turns", 5, 1, 0), ("pane.max_budget_usd", 1, 0.25, 0)]


def test_an_answer_too_many_leaves_a_run_that_says_so_and_a_repeat_does_not(home, monkeypatch):
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_ASK_AT_ONCE", "1")

    async def go():
        runner = ask_runner.FakeAskRunner(publish=lambda _e: None, hold=True, home=home)
        assert runner.turned_down("one") is None and await runner.start("one", "why?") is None
        assert runner.turned_down("one")  # still being answered: no limit
        assert runner.turned_down("two")
        assert runner.turned_down("summary:x", "summaries")

    asyncio.run(go())
    assert sorted(rows(home, "runs", "job, ending")) == [("ask", "held"), ("summaries", "held")]
    assert rows(home, "limit_checks", "limit_name, value, used_before, reached, left_undone") == [("ask.at_once", 1, 1, 1, 1)] * 2


def test_a_turn_is_told_which_of_those_at_once_it_is(home):
    async def go():
        runner = ask_runner.RealAskRunner(home=home, publish=lambda _e: None, argv_prefix=["x"], env={"A": "b"})
        runner._begin("one", "why?")
        runner._begin("two", "why?")
        return runner._turn_env()

    assert asyncio.run(go()) == {"A": "b", "SELF_LEARN_HOME": str(home), limits.AT_ONCE_ENV: "2"}


@pytest.mark.parametrize("when", ["launch", "close"])
def test_a_page_whose_threads_fail_in_any_way_still_answers_and_closes(home, monkeypatch, when):
    def fails(*_a, **_k):
        raise OSError("no more processes")

    client = Client(home, answer(0.25))
    client.query = FakeSdkClient(pid=None).query  # type: ignore[method-assign]
    got = []

    async def script(engine, context):
        with monkeypatch.context() as m:
            if when == "launch":
                m.setattr(asyncio, "to_thread", fails)
            got.extend(await heard(engine.start(context)))
            m.setattr(asyncio.BaseEventLoop, "run_in_executor", fails)
            m.setattr(chat_usage.threading.Thread, "start", fails)
            await engine.close()

    chat(home, monkeypatch, client, script)
    assert got[-1].cost_usd == 0.25 and client.disconnect_calls == 1


def test_closing_goes_on_whatever_the_record_does(home, monkeypatch):
    monkeypatch.setattr(chat_usage, "aside", lambda _save: 1 / 0)
    client = Client(home, answer(0.25))
    client.query = FakeSdkClient(pid=None).query  # type: ignore[method-assign]

    async def script(engine, context):
        await heard(engine.start(context))
        await engine.close()

    chat(home, monkeypatch, client, script)
    assert client.disconnect_calls == 1


def test_a_launch_that_is_cancelled_is_cancelled(home, monkeypatch):
    async def stopped(*_a, **_k):
        raise asyncio.CancelledError

    async def script(engine, context):
        monkeypatch.setattr(asyncio, "to_thread", stopped)
        with pytest.raises(asyncio.CancelledError):
            await heard(engine.start(context))

    chat(home, monkeypatch, Client(home), script)


@pytest.mark.parametrize("then", [[], [RuntimeError("the pipe is closed")], answer(0.25)[1:]])
def test_a_chat_closed_by_force_in_the_middle_was_interrupted(home, monkeypatch, then):
    class Held(Client):
        async def receive_response(self):
            yield answer(0.25)[0]
            await released.wait()
            for message in then:
                if isinstance(message, BaseException):
                    raise message
                yield message

    released = asyncio.Event()

    async def script(engine, context):
        reading = asyncio.create_task(heard(engine.start(context)))
        while not client.seen:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0)
        await engine.close()
        released.set()
        await reading

    client = Held(home)
    chat(home, monkeypatch, client, script)
    assert rows(home, "runs", "ending") == rows(home, "calls", "ending") == [("interrupted",)]
