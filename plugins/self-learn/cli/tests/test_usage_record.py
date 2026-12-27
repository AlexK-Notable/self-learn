"""S-291: what is saved of a run, a session and an embedding request."""

from __future__ import annotations

import io
import sqlite3
import urllib.error
from contextlib import closing
from datetime import datetime
from types import SimpleNamespace

import pytest
from claude_agent_sdk import AssistantMessage, RateLimitEvent, RateLimitInfo, ResultMessage, SystemMessage, TextBlock, ToolUseBlock
from support import make_home

from self_learn import invocation, serve, usage
from self_learn.index.gemini import GeminiEmbedder, GeminiEmbedError
from self_learn.invocation_sdk import backend
from self_learn.accounts import prices, keys
from self_learn.occasions import call as occasions_call
from self_learn.portrait import call as portrait_call
from self_learn.sdksession.fake import FakeSdkClient
from self_learn.usage import db, record

SID = "0b0b0b0b-1c1c-2d2d-3e3e-4f4f4f4f4f4f"
OPUS = "claude-opus-5-6"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_held", [])
    monkeypatch.setattr(db, "_lost", {})
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                 "CLAUDE_CODE_USE_FOUNDRY", keys.ANTHROPIC):
        monkeypatch.delenv(name, raising=False)
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    return home


def one(home, table, columns):
    db.save(home, [])  # as the end of any run does: what a call left waiting is added
    with closing(db.read_only(home)) as base:
        row, = base.execute(f"SELECT {columns} FROM {table}").fetchall()
    return row


def every(home, table, columns):
    db.save(home, [])
    with closing(db.read_only(home)) as base:
        return base.execute(f"SELECT {columns} FROM {table} ORDER BY rowid").fetchall()


def spec_of(home, step="ask.answer", **more):
    work = home.parent / "work"
    work.mkdir(exist_ok=True)
    return invocation.SessionSpec(
        surface="ask", prompt="what now?", cwd=work, timeout=more.pop("timeout", 5),
        containment=invocation.containment_for("ask", allowed_tools="", read_roots=(str(work),)),
        log=lambda _line: None, ledger_home=home, model="opus", skip_orphan_sweep=True,
        usage=usage.Tag(step, items=3), **more)


def reply(ident="msg_1", model=OPUS, tools=0, **counts):
    return AssistantMessage(content=[TextBlock(text="x"), *(ToolUseBlock(id=str(n), name="Read", input={}) for n in range(tools))],
                            model=model, message_id=ident, session_id=SID,
                            usage={"input_tokens": 10, "output_tokens": 1, "cache_read_input_tokens": 100,
                                   "cache_creation_input_tokens": 0, **counts})


def result(**more):
    values = dict(subtype="success", duration_ms=9, duration_api_ms=7, is_error=False, num_turns=1, session_id=SID,
                  total_cost_usd=0.5, result="fine",
                  usage={"input_tokens": 10, "output_tokens": 50, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 40,
                         "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 40}},
                  model_usage={OPUS: {"inputTokens": 10, "outputTokens": 50, "cacheReadInputTokens": 100,
                                      "cacheCreationInputTokens": 40, "webSearchRequests": 0, "costUSD": 0.4},
                               "claude-haiku-5-5": {"inputTokens": 5, "outputTokens": 6, "cacheReadInputTokens": 0,
                                                    "cacheCreationInputTokens": 0, "webSearchRequests": 0, "costUSD": 0.1}})
    return ResultMessage(**{**values, **more})


INIT = SystemMessage(subtype="init", data={"session_id": SID, "model": OPUS, "apiKeySource": "/login managed key"})
WINDOW = RateLimitEvent(rate_limit_info=RateLimitInfo(status="allowed_warning", resets_at=1798000000, rate_limit_type="five_hour",
                                                      utilization=0.91), uuid="u", session_id=SID)


def drive(monkeypatch, spec, *messages, client=None):
    fake = client or FakeSdkClient(pid=None, messages=list(messages))
    monkeypatch.setattr(backend, "ClaudeSDKClient", lambda options: fake)
    return backend.SdkBackend().text_session(spec)


# ------------------------------------------------------------- a session


def test_a_session_is_saved_with_what_each_model_used(home, monkeypatch):
    with usage.run("ask", home=home, started_by="agent"):
        assert drive(monkeypatch, spec_of(home), INIT, WINDOW, reply(tools=2), reply(), result()).ok
    assert one(home, "runs", "job, started_by, ending, job_status") == ("ask", "agent", "ok", None)
    assert one(home, "calls", "step, model_asked, payer, key_source, ending, items, prompt_chars, tool_calls, turns, api_ms, "
               "reported_usd, session_total_usd, cost_known, tokens_known, usage_from, claude_session_id") == (
        "ask.answer", "opus", "plan", "managed-key", "answered", 3, 9, 2, 1, 7, 0.5, 0.5, "complete", "complete", "result", SID)
    assert every(home, "calls JOIN call_models ON call_id = id", "model, role, input_tokens, cache_read, cache_write_1h, "
                 "cache_write_other, output_tokens, call_models.reported_usd") == [
        (OPUS, "answer", 10, 100, None, 40, 50, 0.4), ("claude-haiku-5-5", "side", 5, 0, None, 0, 6, 0.1)]
    assert one(home, "plan_windows", "plan_window, status, used_fraction, resets_at") == (
        "five_hour", "allowed_warning", 0.91, "2026-12-23T04:26:40.000Z")
    want = sum(prices.estimate(m, u) for m, u in (
        (OPUS, {"input_tokens": 10, "output_tokens": 50, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 40}),
        ("claude-haiku-5-5", {"input_tokens": 5, "output_tokens": 6})))
    assert one(home, "call_totals", "reported_usd, estimated_usd") == (0.5, pytest.approx(want))


def test_a_part_saved_before_its_model_had_a_price_gets_its_estimate_later(home, monkeypatch):
    old, known = "claude-opus-5-5", prices._EARLIER
    used = {"inputTokens": 10, "outputTokens": 50, "cacheReadInputTokens": 100, "cacheCreationInputTokens": 40}
    monkeypatch.setattr(prices, "_EARLIER", {})
    with usage.run("ask", home=home, started_by="agent"):
        drive(monkeypatch, spec_of(home), INIT, reply(model=old), result(model_usage={
            old: used, "claude-haiku-5-5": {"inputTokens": 5, "outputTokens": 6}, "claude-sonnet-3": {"inputTokens": 5, "outputTokens": 6},
            "claude-sonnet-5-5": {"inputTokens": 5}, "claude-fable-5-1": {"inputTokens": 5, "outputTokens": 6}}))
    before = {m: rest for m, *rest in every(home, "calls JOIN call_models ON call_id = id", "model, estimated_usd, price_list")}
    assert before[old] == [None, None] and before["claude-haiku-5-5"][0] is not None
    monkeypatch.setattr(prices, "_EARLIER", known)
    monkeypatch.setattr(prices, "PRICES_OF", "2027-01-01")
    assert record.estimate_again(home) == 1
    after = {m: rest for m, *rest in every(home, "calls JOIN call_models ON call_id = id", "model, estimated_usd, price_list")}
    want = prices.estimate(old, {"input_tokens": 10, "output_tokens": 50, "cache_read_input_tokens": 100,
                                  "cache_creation_input_tokens": 40})
    assert after.pop(old) == [pytest.approx(want), "2027-01-01"]
    del before[old]
    assert after == before  # one that was there stays; no price, or a count that is missing, is still no estimate
    assert after["claude-fable-5-1"] == [None, None]
    assert record.estimate_again(home) == 0


def test_no_database_is_made_to_look_for_estimates_in(home):
    assert record.estimate_again(home) == 0 and not db.path(home).exists()


def test_with_no_estimate_to_give_the_database_is_only_read(home, monkeypatch):
    with usage.run("ask", home=home, started_by="agent"):
        drive(monkeypatch, spec_of(home), INIT, reply(), result())
    db.save(home, [])
    monkeypatch.setattr(db, "filling", lambda *_a, **_k: pytest.fail("it waited for its turn to write"))
    assert record.estimate_again(home) == 0


def test_the_row_is_there_before_anything_is_sent(home, monkeypatch):
    seen = []

    class Watching(FakeSdkClient):
        async def connect(self):
            seen.append(one(home, "calls", "payer, ending"))

    drive(monkeypatch, spec_of(home), client=Watching(pid=None, messages=[reply(), result()]))
    assert seen == [("plan", None)] and one(home, "calls", "ending") == ("answered",)


def test_a_session_that_runs_out_of_time_keeps_what_its_replies_said(home, monkeypatch):
    class Slow(FakeSdkClient):
        async def receive_response(self):
            import asyncio
            for message in (INIT, reply("msg_1"), reply("msg_1"), reply("msg_2")):
                yield message
            await asyncio.sleep(30)

    out = drive(monkeypatch, spec_of(home, timeout=0.3), client=Slow(pid=None))
    assert out.failure == "timeout"
    assert one(home, "calls", "ending, failure, tokens_known, usage_from, cost_known, reported_usd, claude_session_id")[:6] == (
        "timed-out", "timeout", "partial", "messages", "none", None)
    assert one(home, "call_models", "input_tokens, cache_read, output_tokens, estimated_usd") == (20, 200, None, None)
    assert one(home, "call_totals", "reported_usd, known_usd, estimated_usd") == (None, None, None)


def test_a_session_interrupted_from_outside_says_so_and_still_stops(home, monkeypatch):
    class Stopped(FakeSdkClient):
        async def receive_response(self):
            yield reply()
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        drive(monkeypatch, spec_of(home), client=Stopped(pid=None))
    assert one(home, "calls", "ending") == ("interrupted",)


def test_a_session_that_never_began_is_not_counted_as_sent(home, monkeypatch):
    from claude_agent_sdk import CLINotFoundError

    class Missing(FakeSdkClient):
        async def connect(self):
            raise CLINotFoundError("no claude here")

    assert not drive(monkeypatch, spec_of(home), client=Missing(pid=None)).ok
    assert one(home, "calls", "ending, failure") == ("not-started", "not-found")


def test_only_its_own_part_of_a_resumed_sessions_total_is_charged_to_a_call(home, monkeypatch):
    drive(monkeypatch, spec_of(home), reply(), result())
    drive(monkeypatch, spec_of(home, resume_session_id=SID), reply(), result(total_cost_usd=0.8))
    drive(monkeypatch, spec_of(home, resume_session_id=SID), reply())  # ends with no result
    drive(monkeypatch, spec_of(home, resume_session_id=SID), reply(), result(total_cost_usd=2.0))
    db.save(home, [])  # what one turn cost is worked out from the one before it, off the path of the call
    assert every(home, "calls", "resumed, session_total_usd, reported_usd, cost_known, tokens_known") == [
        (0, 0.5, 0.5, "complete", "complete"), (1, 0.8, pytest.approx(0.3), "complete", "partial"),
        (1, None, None, "none", "partial"), (1, 2.0, None, "none", "partial")]


def test_a_total_after_a_turn_that_was_killed_is_not_charged_to_the_next(home, monkeypatch):
    drive(monkeypatch, spec_of(home), reply(), result())
    killed = record.Call.of(usage.Tag("ask.answer"), home, sent=True)
    killed.launch("opus", {}, resumes=SID)  # and never heard of again
    drive(monkeypatch, spec_of(home, resume_session_id=SID), reply(), result(total_cost_usd=2.0))
    db.save(home, [])
    assert every(home, "calls", "ending, session_total_usd, reported_usd") == [
        ("answered", 0.5, 0.5), (None, None, None), ("answered", 2.0, None)]


def test_a_crash_that_reports_zeros_is_not_a_free_call(home, monkeypatch):
    zeros = {"input_tokens": 0, "output_tokens": 0}
    drive(monkeypatch, spec_of(home), reply(), result(is_error=True, subtype="error_during_execution", total_cost_usd=0,
                                                     usage=zeros, model_usage={}))
    assert one(home, "calls", "ending, reported_usd, cost_known, tokens_known, usage_from") == (
        "failed", None, "none", "partial", "messages")


@pytest.mark.parametrize("env, who", [
    ({}, "plan"), ({"ANTHROPIC_API_KEY": "x"}, "api-key"), ({"ANTHROPIC_AUTH_TOKEN": "x"}, "auth-token"),
    ({"CLAUDE_CODE_USE_BEDROCK": "1", "ANTHROPIC_API_KEY": "x"}, "bedrock"), ({"CLAUDE_CODE_USE_BEDROCK": "0"}, "plan"),
    ({"CLAUDE_CODE_USE_VERTEX": "true"}, "vertex"), ({"CLAUDE_CODE_USE_FOUNDRY": "1"}, "foundry"),
    ({"ANTHROPIC_CUSTOM_HEADERS": "x-api-key: x"}, "header"), ({"ANTHROPIC_CUSTOM_HEADERS": "x-team: x"}, "plan"),
])
def test_who_pays_is_read_from_the_sessions_own_environment(env, who):
    assert record.payer(env) == who


def test_a_step_of_another_job_gets_a_run_of_its_own_under_that_one(home, monkeypatch):
    with usage.run("mine", home=home, started_by="host") as outer:
        drive(monkeypatch, spec_of(home, "titles.lesson"), reply(), result())
    assert every(home, "runs", "job, started_by, parent_run_id") == [
        ("mine", "host", None), ("titles", "host", outer.id)]
    assert one(home, "calls", "job, step") == ("titles", "titles.lesson")


def test_an_unnamed_call_is_kept_as_unknown(home, monkeypatch):
    import dataclasses

    drive(monkeypatch, dataclasses.replace(spec_of(home), usage=None), reply(), result())
    assert one(home, "calls", "job, step") == ("unknown", "unknown")


def test_trouble_in_the_record_never_reaches_the_session(home, monkeypatch, capsys):
    def broken(*_a, **_k):
        raise RuntimeError("private words")

    for name in ("save", "stamp"):
        monkeypatch.setattr(db, name, broken)
    with usage.run("ask", home=home):
        assert drive(monkeypatch, spec_of(home), INIT, WINDOW, reply(), result()).ok
    assert "private" not in capsys.readouterr().err


# ---------------------------------------------------------------- refused


def test_a_portrait_call_refused_for_its_bill_names_who_would_have_paid(home, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    with pytest.raises(portrait_call.CallFailed):
        portrait_call.answer(home, task="user_reader", name="read-1", doctrine="d", prompt="p", timeout=5)
    assert one(home, "calls", "step, payer, ending, model_asked IS NULL") == ("user-model.read", "bedrock", "not-started", 0)


def test_an_occasions_call_over_its_allowance_is_saved_as_not_started(home, monkeypatch):
    (home / "config.yaml").write_text("accounts:\n  order: anthropic-key\noccasions:\n  route: api\n  reader_enabled: true\n  api_monthly_usd: 0.0001\n", encoding="utf-8")
    monkeypatch.setenv(keys.ANTHROPIC, "placeholder")
    with pytest.raises(occasions_call.CallFailed):
        occasions_call.answer(home, name="n", doctrine="d", prompt="p", job="reader")
    assert one(home, "calls", "step, payer, ending") == ("occasions.read", "api-key", "not-started")


def test_an_answer_the_job_could_not_use_is_marked(home, monkeypatch):
    monkeypatch.setattr(backend, "ClaudeSDKClient", lambda options: FakeSdkClient(pid=None, messages=[reply(), result()]))
    said = occasions_call.answer(home, name="n", doctrine="d", prompt="p", job="reader")
    assert one(home, "calls", "usable") == (None,)
    said.used(False)
    assert one(home, "calls", "usable") == (0,)


# --------------------------------------------------------------- embedding


def embedder(*answers):
    turns = iter(answers)

    def transport(_action, _body, timeout):
        got = next(turns)
        if isinstance(got, BaseException):
            raise got
        return got

    return GeminiEmbedder(api_key="placeholder", transport=transport, sleep=lambda _s: None, dim=2)


def vectors(*counts, total=None):
    out = {"embeddings": [{"values": [1.0, 0.0], **({"usageMetadata": {"promptTokenCount": c}} if c is not None else {})}
                          for c in counts]}
    return {**out, "usageMetadata": {"promptTokenCount": total}} if total is not None else out


def test_each_attempt_at_an_embedding_is_a_call_of_its_own(home):
    busy = urllib.error.HTTPError("u", 429, "slow down", {}, io.BytesIO(b"private words"))  # type: ignore[arg-type]
    with usage.run("index", home=home), usage.step("index.embed-lessons"):
        embedder(busy, TimeoutError(), vectors(3, 4)).embed(["one", "two"])
    assert every(home, "calls", "kind, step, attempt, ending, failure, http_status, payer, items, tokens_known") == [
        ("embedding", "index.embed-lessons", 1, "failed", "http", 429, "gemini", 2, "none"),
        ("embedding", "index.embed-lessons", 2, "timed-out", "timeout", None, "gemini", 2, "none"),
        ("embedding", "index.embed-lessons", 3, "answered", None, None, "gemini", 2, "complete")]
    assert one(home, "calls", "count(DISTINCT request_id)") == (1,)
    assert one(home, "call_models", "model, input_tokens, estimated_usd") == ("gemini-embedding-2", 7, pytest.approx(7 * 0.2 / 1e6))


@pytest.mark.parametrize("payload, tokens, known", [
    (vectors(3, None, total=9), 9, "complete"), (vectors(3, None), 3, "partial"), (vectors(None, None), None, "none")])
def test_a_count_that_leaves_texts_out_is_only_partly_known(home, payload, tokens, known):
    with usage.run("index", home=home), usage.step("index.embed-text"):
        embedder(payload).embed(["one", "two"])
    assert one(home, "calls JOIN call_models ON call_id = id", "tokens_known, input_tokens") == (known, tokens)


def test_a_rejected_embedding_is_saved_and_still_raised(home):
    with usage.run("index", home=home), pytest.raises(GeminiEmbedError):
        embedder(urllib.error.HTTPError("u", 400, "no", {}, io.BytesIO(b"private words"))).embed(["one"])  # type: ignore[arg-type]
    assert one(home, "calls", "step, ending, http_status") == ("unknown", "failed", 400)


# -------------------------------------------------------------------- runs


def test_a_run_that_did_nothing_is_a_row_too(home):
    @usage.as_run("steward")
    def job(home):
        return SimpleNamespace(status="idle", run_id="run-0a1b2c3d")

    job(home)
    assert one(home, "runs", "job, ending, job_status, own_id") == ("steward", "idle", "idle", "run-0a1b2c3d")


def test_a_run_that_was_stopped_says_how(home):
    for stop in (KeyboardInterrupt, ValueError):
        with pytest.raises(stop), usage.run("steward", home=home):
            raise stop
    assert every(home, "runs", "ending") == [("interrupted",), ("failed",)]


def test_a_job_made_up_for_after_midnight_counts_for_the_evening_before(home, monkeypatch):
    evening = datetime(2026, 12, 25, 23, 0).timestamp()
    monkeypatch.setattr(serve, "_target_for", lambda now, home: evening + 86400 if now > evening + 7200 else evening)
    monkeypatch.setattr(serve, "_day_target", lambda now, days, home: evening + 86400 * (days + 1))
    assert serve._work_date(home, evening + 3 * 3600) == "2026-12-25"
    assert serve._work_date(home, evening + 60) == "2026-12-25"


def test_nothing_is_read_from_a_database_that_is_not_there(home):
    with pytest.raises(sqlite3.OperationalError):
        db.read_only(home)


def test_the_findings_run_id_is_a_run_id_of_its_job():
    """The nightly reading hands on its findings run's id, which starts with ``frun-``."""
    from self_learn.usage import shape

    fits = shape.RULES["runs"]["own_id"]
    assert fits("frun-0a1b2c3d") and fits("run-0a1b2c3d") and fits("0a1b2c3d")
    assert not fits("grun-0a1b2c3d") and not fits("frun-")
