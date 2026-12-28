"""Routing through fake Claude sessions and an in-memory HTTPS opener."""

# ruff: noqa: F811, F401  (shared pytest fixtures)
import io
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from test_occasions_billing import home, launches, Sessions, said, failed, spawn_once, MEASURED, OURS
from test_accounts_clients import complete, OA, GOOGLE, OPEN, start

from self_learn import usage, settings
from self_learn.invocation import failure_class
from self_learn.accounts import keys, money, https, rests
from self_learn.accounts.errors import CallFailed
from self_learn.usage import db, schema


@pytest.fixture(autouse=True)
def private(home, monkeypatch):
    for n in keys.NAMES:
        monkeypatch.delenv(n, raising=False)


def ask_one(home, **changes):
    from self_learn.accounts import route

    req = route.Ask(
        "occasions.read", "return JSON", "question", "sonnet", 30, "a", "occasions", usage.Tag("occasions.read")
    )
    return route.answer(home, replace(req, **changes))


def config(home, order, **values):
    (home / "config.yaml").write_text(json.dumps({"accounts": {"order": order, **values}}))


def rows(home, sql):
    db.drain(home)
    with closing(db.read_only(home)) as conn:
        return conn.execute("SELECT " + sql).fetchall()


@pytest.mark.parametrize(
    "words",
    [
        "Opus",
        "session",
        "weekly",
        "monthly spend",
        "individual spend",
        "individual usage",
        "org's monthly spend",
        "channel's monthly spend",
        "usage",
        "Sonnet",
    ],
)
def test_job_quota(words):
    assert failure_class.classify("exit", f"You've hit your {words} limit") == "environment"
    for line in ("You've hit your team's shared budget", "You're out of usage credits"):
        assert failure_class.classify("exit", line) == "environment"


def test_default_reader_and_checker_and_both_search_steps(home, monkeypatch):
    session = Sessions(home, monkeypatch, *(said() for _ in range(4)))
    for job in ("reader", "checker", "search", "judge"):
        assert spawn_once(home, job).account == "plan"
    assert all(s.no_tools and s.max_turns == 1 for s in session.specs)
    assert rows(home, "step, payer FROM calls ORDER BY rowid") == [
        ("occasions." + step, "plan") for step in ("read", "check", "search", "judge")
    ]
    assert len(rows(home, "seq FROM call_routes WHERE result='answered'")) == 4


def test_default_key_and_api_fallback(home, monkeypatch, launches):
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    launches.answers(usage=MEASURED)
    assert spawn_once(home).account == "anthropic-key"
    assert launches.take()[-1][keys.EXPORTED] == "ours"
    for mode in ("api", "subscription"):
        (home / "config.yaml").write_text(f"occasions:\n  route: {mode}\n  api_monthly_usd: 0\n")
        assert spawn_once(home).account == "plan"
        assert launches.take()[-1][keys.EXPORTED] == "none"
    assert rows(home, "payer FROM calls ORDER BY rowid") == [("api-key",), ("plan",), ("plan",)]


@pytest.mark.parametrize("bad", [[], "", "plan,plan", "plan,missing", True, 3, None])
def test_invalid_order_closes_paid(home, monkeypatch, bad):
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    config(home, bad)
    session = Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "plan"
    assert session.specs[0].billing_token.route == "subscription"


def test_no_order_no_send(home, monkeypatch):
    config(home, "openai,gemini")
    session = Sessions(home, monkeypatch, said())
    with pytest.raises(CallFailed) as exc:
        ask_one(home, by_hand=True)
    assert exc.value.environment and not exc.value.sent and not session.specs
    assert rows(home, "ending FROM calls") == [("not-started",)]
    assert rows(home, "seq, account, reason, call_id FROM call_routes ORDER BY seq") == [
        (1, "openai", "no-key", None),
        (2, "gemini", "no-key", None),
    ]


def test_approval_cannot_be_typed(home, monkeypatch):
    for n in (keys.OPENAI, keys.GEMINI):
        monkeypatch.setenv(n, "fake-web-key")
    entry = "occasions.read:standard=openai:gpt-6.2-sol@" + "a" * 32
    config(home, "openai,gemini,plan", opened=entry, gemini_paid_project=True)
    monkeypatch.setattr(https, "open_response", lambda *a: pytest.fail("unapproved"))
    session = Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "plan" and session.specs
    # Syntax is now accepted. Without evidence config set still refuses it.
    monkeypatch.setattr(settings,"agent_caller",lambda:False)
    from self_learn.accounts import approvals
    with pytest.raises(settings.InvalidSettingValueError):
        approvals.verify(home,entry,"reviewed")


@pytest.fixture
def wire(home, monkeypatch):
    from self_learn.accounts import route

    for name in (keys.OPENAI, keys.GEMINI):
        monkeypatch.setenv(name, "fake-web-key")
    config(home, "openai,plan,gemini", gemini_paid_project=True)
    monkeypatch.setattr(route, "approved", lambda home, step, tier, account: OPEN if account == "openai" else GOOGLE)
    queue, seen, waits = [], [], []

    @contextmanager
    def fake(url, headers, body, deadline, reply):
        seen.append(reply.model)
        reply.sent = True
        status, events, head = queue.pop(0)
        data = "".join("data: " + json.dumps(e) + "\n\n" for e in events) if status == 200 else json.dumps(events)
        yield SimpleNamespace(
            status=status,
            headers=head,
            read=io.BytesIO(data.encode()).read,
            readline=io.BytesIO(data.encode()).readline,
        )

    monkeypatch.setattr(https, "open_response", fake)
    monkeypatch.setattr(route, "_sleep", waits.append)
    return queue, seen, waits


BUSY = (503, {}, {})
OK = (200, [{"type": "response.output_text.delta", "delta": "hello"}, complete("openai", OA)], {})


def test_retry_then_next_and_correction(home, monkeypatch, wire):
    queue, seen, waits = wire
    session = Sessions(home, monkeypatch, said(), said())
    queue.extend([BUSY, BUSY])
    tag = usage.Tag("occasions.read")
    answer = ask_one(home, tag=tag)
    assert waits == [5] and seen == [OPEN, OPEN] and answer.sends == 3
    assert answer.account == "plan" and answer.tag.attempt == 3
    answer.used(False)
    again = ask_one(home, tag=tag)
    again.used(True)
    assert rows(home, "attempt,payer,usable FROM calls ORDER BY attempt") == [
        (1, "openai", None),
        (2, "openai", None),
        (3, "plan", 0),
        (4, "plan", 1),
    ]
    assert rows(home, "seq,result,reason FROM call_routes ORDER BY seq") == [
        (1, "failed", "busy"),
        (2, "failed", "busy"),
        (3, "answered", None),
        (4, "skipped", "resting"),
        (5, "answered", None),
    ]
    assert rows(home, "count(*) FROM call_routes r JOIN calls c ON c.id=r.call_id AND c.run_id=r.run_id") == [(4,)]
    assert len(session.specs) == 2


@pytest.mark.parametrize(
    "code,status,reason,rest",
    [
        ("invalid_request", 500, "bad-request", 0),
        ("invalid_api_key", 500, "refused-key", 86400),
        ("model_not_found", 400, "no-model", 3600),
        ("insufficient_quota", 429, "no-money", 0),
        ("quota_exceeded", 429, "quota", 43200),
        ("unrecognised", 500, "unknown", 0),
    ],
)
def test_provider_code_first(home, monkeypatch, wire, code, status, reason, rest):
    queue, seen, waits = wire
    account = "gemini" if code == "quota_exceeded" else "openai"
    config(home, account + ",plan", gemini_paid_project=True)
    queue.append((status, {"error": {"code": code}}, {}))
    session = Sessions(home, monkeypatch, said())
    if reason == "bad-request":
        with pytest.raises(CallFailed) as err:
            ask_one(home)
        assert not err.value.environment and not session.specs
    else:
        assert ask_one(home).account == "plan"
    assert rows(home, "reason FROM call_routes WHERE seq=1") == [(reason,)]
    assert len(seen) == 1 and not waits
    if rest:
        r = rests.active(home, account, seen[0], time.time())
        assert r and r.until - time.time() == pytest.approx(rest, abs=3)
        assert bool(r.model) == (reason == "no-model")


@pytest.mark.parametrize("order,environment", [("openai,gemini", False), ("openai,plan,gemini", True)])
def test_block_claude_only(home, monkeypatch, wire, order, environment):
    queue, seen, _ = wire
    config(home, order, gemini_paid_project=True)
    rests.leave(home, "plan", "no-login", time.time() + 3600)
    queue.append((200, [{"type": "response.refusal.delta"}], {}))
    with pytest.raises(CallFailed) as failure:
        ask_one(home)
    assert failure.value.environment is environment and seen == [OPEN]


@pytest.mark.parametrize("headers", [{"Retry-After": "90"}, {"x-should-retry": "false"}])
def test_no_retry(home, monkeypatch, wire, headers):
    queue, seen, waits = wire
    queue.append((503, {}, headers))
    Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "plan"
    assert seen == [OPEN] and not waits


def test_carry_and_policy_change(home, monkeypatch, wire):
    from self_learn.accounts import route

    queue, seen, waits = wire
    queue.append(BUSY)
    monkeypatch.setattr(route, "_sleep", lambda seconds: config(home, "plan"))
    Sessions(home, monkeypatch, said())
    assert ask_one(home).sends == 2 and seen == [OPEN]


def test_last_allowance(home, wire):
    queue, seen, _ = wire
    queue.extend([BUSY, OK])
    count = []

    class End(Exception):
        pass

    def take():
        if count:
            raise End
        count.append(1)

    with pytest.raises(End) as stop:
        ask_one(home, before_send=take)
    assert stop.value.sends == 1 and stop.value.sent and seen == [OPEN]


def test_visible_gemini_start(home, monkeypatch, wire):
    queue, seen, _ = wire
    config(home, "gemini,plan", gemini_paid_project=True)
    queue.append((200, [start("opening text")], {}))
    session = Sessions(home, monkeypatch, said())
    events = []
    with pytest.raises(CallFailed):
        ask_one(home, on_event=events.append)
    assert events and seen == [GOOGLE] and not session.specs


def test_openai_record(home, wire):
    wire[0].append(OK)
    result = ask_one(home)
    assert result.text == "hello" and result.estimated_usd > 0
    assert rows(home, "kind,usage_from,payer FROM calls") == [("session", "response", "openai")]
    assert rows(home, "model,output_tokens FROM call_models") == [(OPEN, 1186)]
    assert not rows(home, "* FROM refused_values")


def test_claude_key_only_retries_once_and_stops(home, monkeypatch):
    from self_learn.accounts import route

    monkeypatch.setattr(route, "_sleep", lambda _: None)
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    session = Sessions(home, monkeypatch, failed("connection reset"), failed("connection reset"), said())
    answer = ask_one(home)
    assert answer.account == "plan" and answer.sends == 3
    assert all(s.no_tools for s in session.specs)
    assert rests.active(home, "anthropic-key", "sonnet", time.time())


def test_trial_steps_and_v1_migration(home, monkeypatch):
    from test_usage_db import run_row, call_row

    run = run_row()
    with monkeypatch.context() as m:
        m.setattr(schema, "VERSION", 1)
        db.save(home, [run, call_row(run)])
    db.save(home, [run_row()])
    assert rows(home, "version FROM schema_history") == [(1,), (2,)]
    with closing(sqlite3.connect(db.folder(home) / "usage.before-v2.sqlite3")) as old:
        assert old.execute("SELECT count(*) FROM calls").fetchone() == (1,)
    assert rows(home, "count(*) FROM calls") == [(1,)]
    assert usage.context.fits("occasions.judge", "trials") and not usage.context.fits("occasions.judge", "mine")
    assert ("trials", "occasions.judge") in rows(home, "job,step FROM job_steps")


def test_portrait_plan_then_key_then_closed(home, monkeypatch):
    from self_learn.portrait import call

    sessions = Sessions(home, monkeypatch, said(), said())

    def send():
        return call.answer(home, task="user_distiller", name="read-test", doctrine="abc", prompt="x", timeout=10)

    assert send() == "An answer."
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    assert send() == "An answer."
    config(home, "openai")
    with pytest.raises(CallFailed) as err:
        send()
    assert err.value.environment and not err.value.sent
    assert [s.billing_token.account for s in sessions.specs if s.no_tools] == ["plan", "anthropic-key"]


def test_last_send_shared_by_threads(home, monkeypatch):
    from self_learn.occasions import answers

    sessions = Sessions(home, monkeypatch, said(), said(), said())
    tally = answers.ask_all(range(3), lambda n: spawn_once(home), lambda *args: True, parallel=2, calls=2)
    assert len(sessions.specs) == tally.calls == tally.usable == 2


def test_tally_includes_first_failure(home, monkeypatch):
    from self_learn.occasions import answers
    from self_learn.accounts import route

    monkeypatch.setattr(route, "_sleep", lambda n: None)
    sessions = Sessions(home, monkeypatch, failed("connection reset", usage=MEASURED, cost_usd=0.5), said())
    tally = answers.ask_all(range(1), lambda n: spawn_once(home), lambda *args: True, parallel=2, calls=1)
    assert len(sessions.specs) == tally.calls == tally.failed_calls == 1
    assert tally.cost_usd == 0.5 and tally.usage["input_tokens"] == 2


def test_findings_one_call_left(home, monkeypatch):
    from self_learn.portrait import findings_write
    from self_learn.accounts import route

    monkeypatch.setattr(route, "_sleep", lambda _: None)
    sessions = Sessions(home, monkeypatch, failed("connection reset"), said("{}"))
    run = findings_write._Run(home, "hand", lambda _: None)
    run.had = 1
    with pytest.raises(findings_write.Stop) as exc:
        run.send("write", "words", "request", stores=True)
    assert exc.value.sends == 1 and run.calls == 1 and run.spent.writes() == 1
    assert len(sessions.specs) == 1


def test_google_needs_boolean_true(home, wire):
    for val in (None, False, "true", 1):
        config(home, "gemini", gemini_paid_project=val)
        with pytest.raises(CallFailed) as error:
            ask_one(home)
        assert not error.value.sent
    assert wire[1] == []


def test_scan_skips_only_web(home, monkeypatch, wire):
    session = Sessions(home, monkeypatch, said())
    text = "ghp_" + "uR7PtB4x2" * 4
    assert ask_one(home, prompt=text).account == "plan"
    assert session.specs[0].prompt == text and wire[1] == []
    assert rows(home, "reason FROM call_routes WHERE seq=1") == [("secret-scan",)]


def test_no_second_provider_after_block(home, monkeypatch, wire):
    wire[0].append((400, {"error": {"code": "mystery"}}, {}))
    Sessions(home, monkeypatch, failed("not logged in"))
    with pytest.raises(CallFailed) as failure:
        ask_one(home)
    assert failure.value.environment and wire[1] == [OPEN]
    assert rows(home, "account FROM call_routes ORDER BY seq") == [("openai",), ("plan",)]


def test_model_limit_and_overage(home, monkeypatch):
    from self_learn import ask

    config(home, "plan")
    sessions = Sessions(home, monkeypatch, failed("You've hit your Opus limit"), said())

    def window(spec):
        spec.routed_call._heard_window(
            SimpleNamespace(
                status="rejected" if spec.model == "opus" else "allowed",
                rate_limit_type="seven_day_opus" if spec.model == "opus" else "five_hour",
                utilization=0.5,
                resets_at=time.time() + 7200,
                overage_status=None,
                raw={"isUsingOverage": spec.model == "sonnet"},
            )
        )
        return sessions.write_session(spec)

    monkeypatch.setattr(ask, "summary_session", window)
    with pytest.raises(CallFailed):
        ask_one(home, model="opus")
    assert rests.active(home, "plan", "claude-opus-5-6", time.time() + 5000)
    assert not rests.active(home, "plan", "sonnet", time.time())
    assert ask_one(home).text
    assert rests.active(home, "plan", "sonnet", time.time() + 5000)


def test_held_limit_when_all_routes_closed(home, monkeypatch):
    from self_learn.accounts import route

    monkeypatch.setattr(route, "_sleep", lambda _: None)
    config(home, "plan")
    sessions = Sessions(home, monkeypatch, failed("connection reset"), failed("connection reset"))
    with pytest.raises(CallFailed) as e:
        ask_one(home)
    assert e.value.environment and not e.value.transient and e.value.sends == 2
    assert "UTC" in str(e.value) and len(sessions.specs) == 2


def test_search_has_two_send_allowances(home, monkeypatch):
    from self_learn.occasions import answers, search
    from self_learn.accounts import route

    monkeypatch.setattr(route, "_sleep", lambda _: None)
    s = Sessions(home, monkeypatch, failed("connection reset"), said("{}"))
    report = answers.Tally().report()
    for doctrine in (search._CLUES, search.judge_doctrine()):
        search._ask_all(
            home,
            SimpleNamespace(set_meta=lambda *a: None),
            0,
            [{}],
            doctrine,
            lambda b: "task",
            lambda *a: True,
            report,
            False,
            1,
        )
    assert [x.usage.step for x in s.specs] == ["occasions.search", "occasions.judge"]
    assert report["clue_calls"] == 1 and report["calls"] == 2 and report["usable"] == 1


def test_in_progress_and_answering_model(home, wire, monkeypatch):
    from self_learn.accounts import https

    original = https.open_response
    pending = []

    @contextmanager
    def observe(url, headers, body, deadline, reply):
        reply.on_send()
        pending.extend(rows(home, "payer, model_asked FROM calls"))
        with original(url, headers, body, deadline, reply) as response:
            yield response

    monkeypatch.setattr(https, "open_response", observe)
    end = complete("openai", OA)
    end["response"]["model"] = OPEN + "-2026-12-20"
    wire[0].append((200, [OK[1][0], end], {}))
    assert ask_one(home).model == OPEN + "-2026-12-20"
    assert pending == [("openai", OPEN)]


def test_account_loss_joins_failure_receipt(home, monkeypatch):
    from self_learn.accounts import route

    config(home, "anthropic-key")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    monkeypatch.setattr(route, "_sleep", lambda _: None)
    session = Sessions(home, monkeypatch, failed("connection closed"), failed("connection closed"))
    with pytest.raises(CallFailed) as exc:
        spawn_once(home)
    assert exc.value.account == "anthropic-key" and exc.value.sends == len(session.specs) == 2


def test_before_send_oserror_unchanged(home, wire):
    wire[0].append(BUSY)
    stop = OSError("no more")

    def take():
        if wire[1]:
            raise stop

    with pytest.raises(OSError) as error:
        ask_one(home, before_send=take)
    assert error.value is stop and stop.sent and stop.sends == 1


def test_broken_policy_has_a_skip_and_never_uses_a_key(home, monkeypatch):
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    (home / "config.yaml").write_text("accounts: [")
    session = Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "plan"
    assert rows(home, "account, reason FROM call_routes WHERE result='skipped' ORDER BY seq")[0] == (
        "anthropic-key",
        "policy",
    )
    assert len(session.specs) == 1


def test_visible_claude_error_no_second_beginning(home, monkeypatch):
    from self_learn import ask

    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    session = Sessions(home, monkeypatch, failed("something new"), said())

    def piece(spec):
        spec.on_event({"ev": "delta", "text": "a word"})
        return session.write_session(spec)

    monkeypatch.setattr(ask, "summary_session", piece)
    with pytest.raises(CallFailed) as exc:
        ask_one(home, on_event=lambda _: None)
    assert not exc.value.environment and exc.value.sent and len(session.specs) == 1


def test_can_stop_before_retry_at_last_search_group(home, monkeypatch):
    from self_learn.accounts import route
    from self_learn.occasions import answers

    monkeypatch.setattr(route, "_sleep", lambda _: None)
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    session = Sessions(home, monkeypatch, failed("not logged in", usage=MEASURED, cost_usd=0.25), said())
    result = answers.ask_all([1], lambda _: spawn_once(home, "judge"), lambda *_: True, parallel=1, calls=1)
    assert result.failed_calls == result.calls == len(session.specs) == 1
    assert result.cost_usd == 0.25 and result.usage["output_tokens"] == MEASURED["output_tokens"]
    assert not rows(home, "* FROM refused_values")


def test_caller_bookkeeping_cannot_start_a_late_try(home, monkeypatch):
    from self_learn.accounts import route

    session = Sessions(home, monkeypatch, said())
    tick = [time.monotonic()]
    monkeypatch.setattr(route, "time", SimpleNamespace(monotonic=lambda: tick[0], time=time.time))
    undo = []

    def slow():
        tick[0] += 31
        return lambda: undo.append(True)

    with pytest.raises(CallFailed) as err:
        ask_one(home, before_send=slow)
    assert not session.specs and undo and not err.value.sent and err.value.reason == "timed-out"


def test_huge_retry_after_never_crashes_or_shortens_a_wait(home, wire, monkeypatch):
    wire[0].append((503, {}, {"Retry-After": "1e100"}))
    Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "plan"
    assert rests.active(home, "openai", OPEN, time.time() + 10**10)


def test_pre_query_sdk_error_returns_booking(home, monkeypatch, launches):
    from self_learn.invocation_sdk import backend

    config(home, "anthropic-key")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    monkeypatch.setattr("self_learn.accounts.route._sleep", lambda _: None)

    async def unavailable(*a, **kw):
        raise OSError("no connection")

    monkeypatch.setattr(backend, "_run_session", unavailable)
    with pytest.raises(CallFailed) as err:
        spawn_once(home)
    assert not err.value.sent and money.status(home, datetime.now(timezone.utc))["usd"] == 0
    assert rows(home, "ending FROM calls") == [("not-started",)]


def test_held_key_cannot_make_a_brief(home, monkeypatch):
    monkeypatch.setattr("self_learn.brief_file.write", lambda *_: pytest.fail("held key reached a brief"))
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    session = Sessions(home, monkeypatch, said())
    with pytest.raises(CallFailed) as err:
        ask_one(home, instructions=OURS, brief_limit=1)
    assert not session.specs and err.value.reason == "held-key" and not err.value.sent
    assert rows(home, "ending FROM calls") == [("not-started",)]


def test_early_block_no_other_claude_when_plan_was_removed(home, monkeypatch, wire):
    config(home, "openai,gemini", gemini_paid_project=True)
    wire[0].append((200, [{"type": "response.refusal.delta"}], {}))
    with pytest.raises(CallFailed) as err:
        ask_one(home)
    assert not err.value.environment and wire[1] == [OPEN]


def test_two_independent_transient_limits_survive_reordering(home, monkeypatch, wire):
    from self_learn.accounts import route

    config(home, "openai,plan")
    sessions = Sessions(home, monkeypatch, failed("connection reset"), failed("connection reset"))
    orders = iter(["plan,openai", "openai,plan"])
    monkeypatch.setattr(route, "_sleep", lambda _: config(home, next(orders)))
    wire[0].extend([BUSY, BUSY])
    with pytest.raises(CallFailed) as err:
        ask_one(home)
    assert err.value.sends == 4 and len(wire[1]) == len(sessions.specs) == 2


def test_repair_shares_the_original_writing_request(home, monkeypatch):
    from self_learn.portrait import findings_write

    session = Sessions(home, monkeypatch, said("{}"), said("{}"), said("{}"))
    run = findings_write._Run(home, "hand", lambda _: None)
    for step in ("write", "text", "repair"):
        run.send(step, "rule", "body")
    write, check, repair = [s.usage for s in session.specs]
    assert check.request != write.request == repair.request and repair.attempt == 2


def test_irregular_login_env_can_still_try_the_key(home, monkeypatch):
    from self_learn import ask

    config(home, "plan,anthropic-key")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    monkeypatch.setattr(ask, "spec_billing", lambda _: "unexpected plan payer")
    session = Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "anthropic-key"
    assert rows(home, "account,reason FROM call_routes ORDER BY seq") == [
        ("plan", "would-bill"),
        ("anthropic-key", None),
    ]
    assert len(session.specs) == 1


def test_google_no_key_and_skip_reason(home, monkeypatch):
    config(home, "gemini,openai,plan", gemini_paid_project=True)
    monkeypatch.setenv(keys.OPENAI, "demo-key")
    session = Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "plan"
    assert rows(home, "reason FROM call_routes ORDER BY seq") == [("no-key",), ("not-opened",), (None,)]
    assert len(session.specs) == 1


def test_no_phantom_attempt_after_the_last_send(home, monkeypatch):
    from self_learn.accounts import route
    from self_learn.occasions import answers

    config(home, "plan")
    monkeypatch.setattr(route, "_sleep", lambda _: None)
    session = Sessions(home, monkeypatch, failed("API Error: 529 overloaded"))
    tally = answers.ask_all([1], lambda _: spawn_once(home), lambda *_: True, parallel=1, calls=1)
    assert tally.calls == len(session.specs) == 1
    assert rows(home, "seq,reason FROM call_routes ORDER BY seq") == [(1, "busy")]


def test_usage_recorder_failure_does_not_decide_who_can_answer(home, monkeypatch):
    from self_learn.usage import record

    monkeypatch.setattr(record, "call", lambda *a, **kw: record.nothing())
    session = Sessions(home, monkeypatch, said())
    assert ask_one(home).text == "An answer." and len(session.specs) == 1


def test_no_send_timeout_is_still_a_receipt(home, monkeypatch):
    config(home, "plan")
    session = Sessions(home, monkeypatch, said())
    with pytest.raises(CallFailed) as exc:
        ask_one(home, timeout=0)
    assert exc.value.reason == "timed-out" and not exc.value.sent and not session.specs
    assert rows(home, "ending FROM calls") == [("not-started",)]
    assert rows(home, "account, reason FROM call_routes") == [("plan", "timed-out")]


def test_no_spend_without_confirmed_key_payer(home, monkeypatch):
    from self_learn.accounts import payer

    config(home, "anthropic-key,plan")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    monkeypatch.setattr(
        payer, "check", lambda h, cli, env, account, **kw: "unconfirmed" if account == "anthropic-key" else None
    )
    session = Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "plan" and len(session.specs) == 1
    assert rows(home, "account,reason FROM call_routes ORDER BY seq") == [
        ("anthropic-key", "payer-unknown"),
        ("plan", None),
    ]


def test_unpriced_claude_model_and_bad_record_go_next(home, monkeypatch):
    config(home, "anthropic-key,plan")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    session = Sessions(home, monkeypatch, said(), said())
    assert ask_one(home, model="claude-sonnet-5").account == "plan"
    money._path(home).write_text("broken")
    assert ask_one(home).account == "plan" and len(session.specs) == 2
    assert sorted(rows(home, "reason FROM call_routes WHERE account='anthropic-key'")) == [("no-price",), ("record",)]


def test_no_duplicate_when_claude_is_unavailable(home, monkeypatch):
    from self_learn import ask
    from self_learn.invocation import registry

    def unavailable(*args, **kwargs):
        raise registry.BackendUnavailable("missing")

    config(home, "plan")
    monkeypatch.setattr(ask, "_backend", None)
    monkeypatch.setattr(registry, "backend_for", unavailable)
    with pytest.raises(CallFailed) as exc:
        spawn_once(home)
    assert exc.value.environment and not exc.value.sent
    assert rows(home, "ending FROM calls") == [("not-started",)]
    assert rows(home, "account,reason FROM call_routes") == [("plan", "no-claude-code")]


def test_refused_key_falls_back_and_stays_closed_next_call(home, monkeypatch):
    config(home, "anthropic-key,plan")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    session = Sessions(home, monkeypatch, failed("Credit balance is too low"), said(), said())
    assert spawn_once(home).sends == 2
    assert spawn_once(home).sends == 1
    assert [spec.billing_token.account for spec in session.specs] == ["anthropic-key", "plan", "plan"]
    assert set(rows(home, "result,reason FROM call_routes WHERE account='anthropic-key'")) == {
        ("failed", "no-money"),
        ("skipped", "provider-limit"),
    }


@pytest.mark.parametrize("mode,reason", [("subscription", "kept-to-plan"), ("api", "limit")])
def test_paid_skip_reason_applies_to_all_occasions_steps(home, monkeypatch, mode, reason):
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    (home / "config.yaml").write_text(f"occasions:\n  route: {mode}\n  api_monthly_usd: 0\n")
    session = Sessions(home, monkeypatch, *(said() for _ in range(4)))
    for job in ("reader", "checker", "search", "judge"):
        assert spawn_once(home, job).account == "plan"
    assert len(session.specs) == 4
    assert rows(home, "reason FROM call_routes WHERE account='anthropic-key'") == [(reason,)] * 4


def test_openai_per_call_cache_counts_and_prices(home, wire):
    for read, write in [(7000, 0), (0, 7000), (4000, 3000)]:
        detail = dict(cached_tokens=read, cache_write_tokens=write,
                      cache_write_tokens_details=dict(ttl_30m_tokens=write, ttl_12h_tokens=0))
        wire[0].append((200, [OK[1][0], complete("openai", dict(OA, input_tokens_details=detail))], {}))
        result = ask_one(home, instructions="Common instructions. " * 700, cache_prefix="")
        expected = (5000 * 2 + write * 2.5 + read * .1 + 1186 * 10) / 1e6
        assert result.estimated_usd == pytest.approx(expected)
    assert rows(home, "input_tokens, cache_write_5m, cache_write_1h, cache_write_other, cache_read, "
                      "output_tokens, estimated_usd, price_list FROM call_models JOIN calls ON id = call_id ORDER BY calls.rowid") == [
        (5000, None, None, w, r, 1186, pytest.approx((10000 + w * 2.5 + r * .1 + 11860) / 1e6), "2026-12-26")
        for r, w in [(7000, 0), (0, 7000), (4000, 3000)]
    ]
    assert rows(home, "input_tokens, cache_write, cache_read FROM call_totals WHERE payer='openai' "
                      "ORDER BY cache_read DESC") == [(5000, 0, 7000), (5000, 3000, 4000), (5000, 7000, 0)]
