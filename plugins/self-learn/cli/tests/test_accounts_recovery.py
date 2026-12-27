"""Short-job failures through the actual job, session and attention surfaces."""

# ruff: noqa: F401,F811
import time

import pytest
from test_accounts_route import home, private, Sessions, said, failed, keys, rows, config, ask_one, launches, OURS
from self_learn import cli, usage, provider
from self_learn.accounts import money, route, rests, payer
from self_learn.accounts.errors import CallFailed


@pytest.mark.parametrize("reason", ["no-login", "busy", "no-claude-code", "out-of-usage"])
def test_manual_probe_once_across_threads_success_only_clears_tested_rest(home, monkeypatch, reason):
    from concurrent.futures import ThreadPoolExecutor

    config(home, "plan")
    now = time.time()
    rests.leave(home, "plan", reason, now + 350)
    rests.leave(home, "plan", "no-model", now + 700, model="haiku")
    orig = rests.active(home, "plan", "sonnet", now)
    session = Sessions(home, monkeypatch, failed("API Error: 529 overloaded"), said())
    monkeypatch.setattr(route, "_sleep", lambda _: pytest.fail("a probe cannot retry"))

    def attempt(_):
        with pytest.raises(CallFailed) as exc:
            ask_one(home, by_hand=True)
        return exc.value.sends

    with usage.run("occasions", home=home), ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(usage.carry(attempt), range(2))) == [0, 1]
    assert len(session.specs) == 1 and rests.active(home, "plan", "sonnet", now) == orig
    assert ask_one(home, by_hand=True).text == "An answer."
    assert not rests.active(home, "plan", "sonnet", now)
    assert rests.active(home, "plan", "haiku", now).reason == "no-model"


@pytest.mark.parametrize("host", [True, False])
def test_login_returns_on_host_start_or_positive_check(home, monkeypatch, host):
    now = time.time()
    rests.leave(home, "plan", "no-login", now + 600)
    rests.leave(home, "plan", "out-of-usage", now + 900, model="opus")
    if host:
        payer.startup(home)
    else:
        Sessions(home, monkeypatch, failed("Not logged in"), said())
        assert cli.main(["attention", "check-login"]) != 0
        assert rests.active(home, "plan", "sonnet", now)
        assert cli.main(["attention", "check-login"]) == 0
    assert not rests.active(home, "plan", "sonnet", now)
    assert rests.active(home, "plan", "opus", now).reason == "out-of-usage"


def test_refused_launch_gives_back_and_moves_to_plan(home, monkeypatch, launches):
    from self_learn.invocation_sdk import backend
    from datetime import datetime, timezone

    config(home, "anthropic-key,plan")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    original = backend._check_launch

    def changed(spec, options):
        if spec.billing_token.account == "anthropic-key":
            raise provider.ProviderRefused("The session does not match the booking.")
        return original(spec, options)

    monkeypatch.setattr(backend, "_check_launch", changed)
    from test_occasions_billing import spawn_once

    launches.answers()
    assert spawn_once(home).account == "plan"
    assert money.status(home, datetime.now(timezone.utc))["usd"] == 0
    assert not rests.active(home, "plan", "sonnet", time.time())
    assert not rests.active(home, "anthropic-key", "sonnet", time.time())
    assert rows(home, "account,result,reason FROM call_routes ORDER BY seq") == [
        ("anthropic-key", "skipped", "launch-refused"),
        ("plan", "answered", None),
    ]


def test_key_refused_once_plan_answers_all_six(home, monkeypatch):
    config(home, "anthropic-key,plan")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    session = Sessions(
        home, monkeypatch, failed("API Error: 400 This organization has been disabled."), *(said() for _ in range(6))
    )
    now = time.time()
    assert [ask_one(home, prompt=f"text {i}").account for i in range(6)] == ["plan"] * 6
    assert [s.billing_token.account for s in session.specs] == ["anthropic-key"] + ["plan"] * 6
    rest = rests.active(home, "anthropic-key", "sonnet", now)
    assert rest.reason == "refused-key" and now + 3600 <= rest.until <= time.time() + 3600


@pytest.mark.parametrize("text", ["Malformed request", "invalid_request_error", "Prompt is too long"])
def test_bad_text_never_moves_to_plan(home, monkeypatch, text):
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    session = Sessions(home, monkeypatch, failed(text, api_status=400))
    with pytest.raises(CallFailed) as exc:
        ask_one(home)
    assert not exc.value.environment and len(session.specs) == 1
    assert not rests.active(home, "anthropic-key", "sonnet", time.time())
