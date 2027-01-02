"""Fixed-order receipts captured before extracting the router. All launches are fakes."""

import time
from types import SimpleNamespace

import pytest

from self_learn.accounts import keys, money, rests, route
from self_learn.accounts.errors import CallFailed
from test_accounts_clients import complete, GG, start
from test_accounts_money import DAY, GOOGLE, OPEN
from test_accounts_route import ask_one, config, OK, rows, wire
from test_occasions_billing import home, OURS, Sessions, said

PLAN, KEY, WEB, GOOGLE_API = "plan", "anthropic-key", "openai", "gemini"
MODEL = {PLAN: "sonnet", KEY: "claude-sonnet-5-6", WEB: OPEN, GOOGLE_API: GOOGLE}
# 19 UTF-8 bytes on occasions.check. USD observed at the send boundary.
WORST = {KEY: 4.160304, WEB: 0.6025475, GOOGLE_API: 0.4515285}
COST = {PLAN: 0.44407379999999996, KEY: 0.44407379999999996, WEB: 0.03176, GOOGLE_API: 0.00353175}
GOOD = (200, [start("hello"), complete("gemini", GG)], {})
LOST = (200, [], {})
BAD = (400, {"error": {"code": "invalid_request"}}, {})


@pytest.mark.parametrize("case,order,events,expected", [
    ("plan", PLAN, [], [(PLAN, None)]),
    ("key", KEY, [], [(KEY, None)]),
    ("web", WEB, [OK], [(WEB, None)]),
    ("google", GOOGLE_API, [GOOD], [(GOOGLE_API, None)]),
    ("absent", "anthropic-key,plan", [], [(KEY, "no-key"), (PLAN, None)]),
    ("limit", "openai,plan", [], [(WEB, "limit"), (PLAN, None)]),
    ("rest", "openai,plan", [], [(WEB, "resting"), (PLAN, None)]),
    ("trial", "openai,plan", [], [(WEB, "not-opened"), (PLAN, None)]),
    ("unconfirmed", "gemini,plan", [], [(GOOGLE_API, "not-confirmed"), (PLAN, None)]),
    ("lost", "openai,plan", [LOST, LOST], [(WEB, "lost"), (WEB, "lost"), (PLAN, None)]),
    ("bad", "openai,plan", [BAD], [(WEB, "bad-request")]),
    ("closed", WEB, [], [(WEB, "no-key")]),
])
def test_fixed_receipt(home, monkeypatch, wire, case, order, events, expected):
    queue, seen, waits = wire
    queue.extend(events)
    sessions = Sessions(home, monkeypatch, said(" hello "))
    tick = time.monotonic()
    monkeypatch.setattr(route, "time", SimpleNamespace(monotonic=lambda: tick, time=DAY.timestamp))
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    config(home, order, gemini_paid_project=case != "unconfirmed", openai_monthly_usd=10)
    if case in ("absent", "closed"):
        monkeypatch.delenv(keys.ANTHROPIC if case == "absent" else keys.OPENAI, raising=False)
    if case == "limit":
        with money._changing(home, WEB) as data:
            money._row(data, "2026-12")["api"]["usd"] = 10
    if case == "rest":
        rests.leave(home, WEB, "refused-key", DAY.timestamp() + 3600)
    if case == "trial":
        monkeypatch.setattr(route, "approved", lambda *args: None)

    def month(account):
        return money._row(money._read(money._path(home, account)), "2026-12")

    booked = []

    def before():
        booked.append({a: sorted(month(a)["open"].values()) for a in WORST if month(a)["open"]})

    def ask():
        return ask_one(home, step="occasions.check", now=lambda: DAY, before_send=before)

    sent = [(a, why) for a, why in expected if why in (None, "lost", "bad-request")]
    winner = expected[-1][0] if expected[-1][1] is None else None
    if winner:
        answer = ask()
        assert (answer.account, answer.model, answer.text) == (winner, MODEL[winner], "hello")
        assert answer.sends == len(sent) and answer.estimated_usd == COST[winner]
    else:
        with pytest.raises(CallFailed) as err:
            ask()
        assert (err.value.reason, err.value.sends, err.value.environment) == (
            ("bad-request", 1, False) if case == "bad" else ("unknown", 0, True)
        )

    assert waits == ([5] if case == "lost" else [])
    assert seen == [MODEL[a] for a, _ in sent if a in (WEB, GOOGLE_API)]
    assert [s.billing_token.account for s in sessions.specs] == [a for a, _ in sent if a in (KEY, PLAN)]
    holds = {}
    for (a, why), snapshot in zip(sent, booked, strict=True):
        if a != PLAN:
            holds[a] = holds.get(a, []) + [WORST[a]]
        assert snapshot == holds
        if not why and a != PLAN:
            del holds[a]
    for a in WORST:
        row = month(a)
        assert sorted(row["open"].values()) == holds.get(a, [])
        assert row["api"]["usd"] == (COST[a] if a == winner else 10 if case == "limit" and a == WEB else 0)
        assert row["subscription"]["usd"] == (COST[PLAN] if a == KEY and winner == PLAN else 0)
    assert rows(home, "seq,account,result,reason,call_id IS NOT NULL FROM call_routes ORDER BY seq") == [
        (i, a, "answered" if not why else "failed" if (a, why) in sent else "skipped", why, (a, why) in sent)
        for i, (a, why) in enumerate(expected, 1)
    ]
    if not sent:
        assert rows(home, "ending FROM calls") == [("not-started",)]
        return
    assert rows(home, "attempt,payer,model_asked FROM calls ORDER BY attempt") == [
        (i, "api-key" if a == KEY else a, MODEL[a]) for i, (a, _) in enumerate(sent, 1)
    ]
    assert rows(home, "count(*) FROM calls c JOIN call_routes r ON c.id=r.call_id AND c.run_id=r.run_id") == [(len(sent),)]
