"""Bookings on a fake reader and isolated account records."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import json

import pytest
from test_occasions_billing import (
    home,
    paid,
    MEASURED,
    SPENT,
    Sessions,
    failed,
    said,
    total,
    NOW,
    NEXT_MONTH,
    configure,
    ask_once,
    CallFailed,
)
from test_usage_limits import noted

from self_learn import settings, settings_plain, usage
from self_learn.occasions import call

DAY = datetime(2026, 12, 27, tzinfo=timezone.utc)
OPEN = "gpt-6.2-sol"
GOOGLE = "gemini-helium"


@pytest.mark.parametrize(
    "counts",
    [
        {"input_tokens": 3, "output_tokens": 8},
        dict(MEASURED, cache_read_input_tokens=False),
        {k: v for k, v in MEASURED.items() if k != "cache_creation"},
        dict(MEASURED, cache_creation={"ephemeral_5m_input_tokens": 96084}),
        dict(MEASURED, cache_creation_input_tokens=3),
        dict(MEASURED, cache_creation={"ephemeral_5m_input_tokens": 1, "ephemeral_1h_input_tokens": 2}),
    ],
)
def test_bad_report(paid, monkeypatch, counts):
    session = Sessions(paid, monkeypatch, replace(said(), usage=counts))
    assert ask_once(paid).text
    assert total(paid) == session.booked[0] > 0


@pytest.mark.parametrize("detail", [SPENT[0], "API Error: 403 denied"])
def test_late_refusal(paid, monkeypatch, detail):
    session = Sessions(paid, monkeypatch, failed(detail, usage=MEASURED))
    with pytest.raises(CallFailed):
        ask_once(paid)
    assert total(paid) == session.booked[0] > 0


def test_four_requests_count_bytes(paid, monkeypatch):
    session = Sessions(paid, monkeypatch, said())
    call.answer(paid, name="one", doctrine="🐙" * 40000, prompt="🐙" * 10000, job="reader")
    assert session.booked == [pytest.approx(sum((220000 + 60000 * i) * 4e-6 + 0.60 for i in range(4)))]


@pytest.mark.parametrize("account,model,limit", [("openai", OPEN, 90), ("gemini", GOOGLE, 10)])
def test_limit(home, monkeypatch, account, model, limit, noted):
    name = f"accounts.{account}_monthly_usd"
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_" + name.upper().replace(".", "_"), "999")
    assert settings.resolve_float(home, name) == limit
    assert settings_plain.plain_for(name).cost == "yes" and settings.by_name(name).tier == "C"
    from self_learn.accounts import money

    monkeypatch.setenv(f"SELF_LEARN_{account.upper()}_API_KEY", "fabricated")
    config = home / "config.yaml"

    def book():
        return money.reserve(home, "reader", model, 1, DAY, account=account)

    for value in ["true", "null", "-1", ".inf", ".nan", "[]", "'2'", "["]:
        config.write_text(f"accounts:\n  {account}_monthly_usd: {value}\n")
        with pytest.raises(CallFailed):
            book()
    config.unlink()
    config.mkdir()
    with pytest.raises(CallFailed):
        book()
    config.rmdir()
    token = book()
    assert noted[name] and token.model == model
    config.write_text(f"accounts:\n  {account}_monthly_usd: 0\n")
    with pytest.raises(CallFailed):
        book()


def test_manual_once_per_account_and_run(paid):
    from self_learn.accounts import money

    configure(paid, route="api", api_monthly_usd=100)
    token = money.reserve(paid, "reader", "sonnet", 5, NOW)
    money.note_provider_limit(paid, token, NOW)

    def attempt(_):
        try:
            money.reserve(paid, "checker", "sonnet", 1, NOW, by_hand=True)
        except CallFailed:
            return False
        return True

    for _ in range(2):
        with usage.run("occasions", home=paid), ThreadPoolExecutor(4) as pool:
            assert sum(pool.map(usage.carry(attempt), range(5))) == 1


def test_dated_prices():
    from self_learn.accounts import prices

    assert [prices.tier(n) for n in ("haiku", "claude-sonnet-5-6", "opus", "fable", "other")] == [
        "small",
        "standard",
        "strong",
        "strong",
        None,
    ]
    assert prices.worst(OPEN, 271000, DAY) == pytest.approx(0.68 + 0.60)
    assert prices.worst(OPEN, 271001, DAY) == pytest.approx(272001 * 5e-6 + 0.90)
    assert prices.estimate(
        OPEN, dict(input_tokens=1, cache_read_input_tokens=272000, output_tokens=1), DAY
    ) == pytest.approx((4 + 54400 + 15) / 1e6)
    later = NEXT_MONTH.replace(day=12)
    assert prices.worst(GOOGLE, 999000, later.replace(day=11)) == pytest.approx(1.5 + 0.45)
    assert prices.worst(GOOGLE, 999000, later) == pytest.approx(1.875 + 0.45)
    with pytest.raises(ValueError):
        prices.worst(OPEN, 1, NOW)


@pytest.mark.parametrize("account,model", [("openai", OPEN), ("gemini", GOOGLE)])
def test_record(paid, monkeypatch, account, model):
    from self_learn.accounts import money

    monkeypatch.setenv(f"SELF_LEARN_{account.upper()}_API_KEY", "fabricated")
    token = money.reserve(paid, "reader", model, 2, DAY, account=account)
    path = money._path(paid, account)
    assert path.name == f"{account}-spend.json" and path.parent.name == "accounts"
    assert json.loads(path.read_text())["2026-12"]["open"][token.id] > 0
    money.note_provider_limit(paid, token, NEXT_MONTH, refund=False)
    assert json.loads(path.read_text())["2026-12"]["open"][token.id] > 0
    with pytest.raises(CallFailed):
        money.reserve(paid, "reader", model, 2, NEXT_MONTH, account=account)
    money.forget_provider_limit(paid, account)
    assert money.reserve(paid, "reader", model, 2, NEXT_MONTH, account=account)
    path.unlink()
    with pytest.raises(CallFailed):
        money.reserve(paid, "reader", model, 2, NEXT_MONTH, account=account)
    assert money.reserve(paid, "reader", "sonnet", 1, DAY)


def test_spend_without_status_keeps_booking(paid, monkeypatch):
    session = Sessions(paid, monkeypatch, failed("Credit balance is too low"))
    with pytest.raises(CallFailed):
        ask_once(paid)
    assert total(paid) == session.booked[0] > 0
    from self_learn.accounts import money

    (row,) = json.loads(money._path(paid).read_text()).values()
    assert row["provider_limit"] and money._path(paid).with_suffix(".made").exists()
    assert "status" in next(iter(row["kept"].values()))["reason"]


def test_rests(home):
    from self_learn.accounts import rests

    rests.leave(home, "gemini", "no-model", DAY.timestamp() + 10, model=GOOGLE)
    assert not rests.active(home, "gemini", "other", DAY.timestamp())
    assert rests.active(home, "gemini", GOOGLE, DAY.timestamp()).reason == "no-model"
    assert not rests.active(home, "gemini", GOOGLE, DAY.timestamp() + 10)
    rests.leave(home, "gemini", "refused-key", DAY.timestamp() + 30)
    rests.clear(home, refused_keys=True)
    assert not rests.active(home, "gemini", "other", DAY.timestamp())
    assert rests.active(home, "gemini", GOOGLE, DAY.timestamp())
    rests.clear(home, account="gemini")
    assert not rests.active(home, "gemini", GOOGLE, DAY.timestamp())


def test_old_record(paid):
    from self_learn.accounts import money

    path = money._path(paid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"2026-12": {"api": {"usd": 7}, "subscription": {"usd": 0}, "open": {}}}))
    with pytest.raises(CallFailed):
        money.reserve(paid, "reader", "sonnet", 1, NOW)
    assert not path.with_suffix(".made").exists()
    configure(paid, route="api", api_monthly_usd=50)
    money.reserve(paid, "reader", "sonnet", 1, NOW)
    assert not path.with_suffix(".made").exists() and money.status(paid, NOW)["usd"] > 7


def test_locked_booking(home, monkeypatch):
    import time
    from self_learn.accounts import money
    from self_learn.primitives import locks

    monkeypatch.setenv("SELF_LEARN_OPENAI_API_KEY", "fabricated")
    path = money._path(home, "openai")
    lock = path.with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=0):
        start = time.monotonic()
        with pytest.raises(CallFailed):
            money.reserve(home, "reader", OPEN, 10, DAY, account="openai", deadline=start + 0.04)
        assert time.monotonic() - start < 1.0
    assert not path.exists()
