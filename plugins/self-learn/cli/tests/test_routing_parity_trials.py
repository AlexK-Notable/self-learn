"""Compare the trial files and receipts with the original fixed-order router."""

# ruff: noqa: F401,F811 (shared pytest fixtures)
import json
from decimal import Decimal

import pytest

from self_learn.accounts import money, route
from self_learn.accounts.errors import CallFailed
from test_accounts_trials import OK, OPEN, capture, folder, home, private, rows, trial, web


def saved(home):
    path, = (folder(home) / "trials").glob("*.json")
    report = json.loads(path.read_text())
    exchange, = report["exchanges"]
    assert exchange["sends"] == 1
    return report, exchange


def test_answered(home, monkeypatch, web):
    capture(home, monkeypatch)
    web[0].append(OK)
    assert trial() == 0
    report, exchange = saved(home)
    assert (exchange["reply"], exchange["model"]) == ("hello", OPEN)
    assert Decimal(report["spent"]) == Decimal("0.03176") and not Decimal(report["held"])
    assert rows(home, "payer, ending FROM calls WHERE job='trials'") == [("openai", "answered")]


@pytest.mark.parametrize("response,reason,why", [
    ((200, [{"type": "response.refusal.delta"}], {}), "blocked",
     "No account could answer. openai: the answer was blocked."),
    ((400, {"error": {"code": "new-code"}}, {}), "unknown",
     "No account could answer. openai: The model could not answer."),
])
def test_failure_with_plan_in_configured_order(home, monkeypatch, web, response, reason, why):
    capture(home, monkeypatch)
    web[0].append(response)
    answer = route.answer
    flags = []

    def observe(home, request):
        try:
            return answer(home, request)
        except CallFailed as exc:
            flags.append(exc.environment)
            raise

    monkeypatch.setattr(route, "answer", observe)
    assert trial() == 1
    _, exchange = saved(home)
    assert (exchange["failure"], exchange["why"], flags) == (reason, why, [True])
    assert rows(home, "payer, ending FROM calls WHERE job='trials'") == [("openai", "failed")]


@pytest.mark.parametrize("error,code,ending", [
    (KeyboardInterrupt, 130, "interrupted"),
    (RuntimeError, 1, "failed"),
])
def test_stop_during_settlement(home, monkeypatch, web, error, code, ending):
    capture(home, monkeypatch)
    web[0].append(OK)

    def stop(*args, **kwargs):
        raise error("settling")

    monkeypatch.setattr(money, "finish", stop)
    assert trial() == code
    report, exchange = saved(home)
    assert report["interrupted"] is (error is KeyboardInterrupt)
    if error is KeyboardInterrupt:
        assert exchange["failure"] == "interrupted"
    else:
        assert (exchange["failure"], exchange["why"]) == ("unknown", "Could not run the model session.")
    assert rows(home, "ending, ended_at IS NOT NULL FROM calls WHERE job='trials'") == [(ending, 1)]
    assert rows(home, "r.account,r.result,r.reason FROM call_routes r JOIN calls c ON r.call_id=c.id "
                      "AND r.run_id=c.run_id WHERE c.job='trials'") == [("openai", "failed", "lost")]
    month, = money._read(money._path(home, "openai")).values()
    booking, = month["open"]
    assert Decimal(report["held"]) == Decimal(str(month["open"][booking])) > 0
    assert month["kept"][booking]["reason"] == "lost"
