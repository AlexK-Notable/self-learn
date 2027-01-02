"""The record of the share-out on the real call path: it sees what the router does, and the router never notices."""

# ruff: noqa: F811, F401  (shared pytest fixtures)
import json
import os
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from io import BytesIO
from types import SimpleNamespace

import pytest
import test_routing_parity
import test_routing_parity_trials
from test_accounts_clients import OA, OPEN, complete
from test_accounts_money import GOOGLE
from test_accounts_route import BUSY, OK, ask_one, config, rows, wire
from test_accounts_trials import web
from test_occasions_billing import Sessions, home, said
from test_occasions_reader import OTHER, desk, lesson
from test_routing_observer import NIGHT, fresh, lost, printed, program, say, table

from model_routing.ports import Denial
from model_routing.router import Invocation
from self_learn import attention, serve, settings, usage
from self_learn.accounts import display, https, keys, money, observe, route

# The other files' recorded cases, run again below inside a night.
from test_routing_parity import test_fixed_receipt
from test_routing_parity_trials import test_answered, test_failure_with_plan_in_configured_order, test_stop_during_settlement

RECORDED_CASES = {test_routing_parity.__name__, test_routing_parity_trials.__name__}


@pytest.fixture(autouse=True, params=["off", "observe", "broken"])
def state(request, monkeypatch):
    """Every test here runs with the record off, on and broken."""
    if request.param == "off":
        rules = settings.share_rules
        monkeypatch.setattr(settings, "share_rules", lambda home: ({**rules(home)[0], "mode": "off"}, rules(home)[1]))
    if request.param == "broken":
        monkeypatch.setattr(observe, "_record", lambda *a, **kw: 1 / 0)
    return request.param


@pytest.fixture(autouse=True)
def inside_a_night(request, state):
    """The recorded cases stay as they are and run while a night is open."""
    if request.function.__module__ not in RECORDED_CASES:
        yield
        return
    home = request.getfixturevalue("home")
    with observe.night(home, NIGHT):
        observe._open = observe._Night(home, NIGHT)  # also when it could not begin, so that each call is looked at
        yield
    if state != "observe":
        assert not observe._path(home).exists()
        return
    found = table(home, "answered FROM requests ORDER BY id")
    assert lost(home) == 0
    if request.function is test_fixed_receipt:
        case, _order, _events, expected = (request.node.funcargs[k] for k in ("case", "order", "events", "expected"))
        assert found == [("none" if expected[-1][1] else expected[-1][0],)], case
    else:  # the exchange that was kept for the trial to try; the trial itself is no part of a night
        assert found == [("plan",)]


@pytest.mark.parametrize("state", ["observe"], indirect=True)
def test_the_routes_are_the_ones_the_call_can_take(home, monkeypatch, wire, state):
    """A route that the router would skip is not offered, and a price is what it books."""
    queue, seen, _waits = wire
    monkeypatch.setenv(keys.ANTHROPIC, "madeup-key")
    config(home, "gemini,anthropic-key,openai,plan", gemini_paid_project=False)
    booked, real = [], money.reserve

    def reserve(*a, **kw):
        token = real(*a, **kw)
        booked.append((token.account, token.price and token.price.worst(token.size)))
        return token

    monkeypatch.setattr(money, "reserve", reserve)
    Sessions(home, monkeypatch, *(said(cost_usd=0.25) for _ in range(5)))
    with observe.night(home, NIGHT):
        ask_one(home)  # the key answers; OpenAI and the plan would come after it
        config(home, "openai,plan")
        queue.extend([OK, BUSY, BUSY])
        ask_one(home, prompt="token = ghp_" + "a1B2" * 9)  # text like this stays with Claude
        ask_one(home)
        tag = usage.Tag("occasions.read")
        ask_one(home, tag=tag)  # busy twice, then the plan
        ask_one(home, tag=tag)  # a correction of it, while OpenAI rests
        ask_one(home, by_hand=True)
    offered = [[(o["route"], o["model"], o["usd"]) for o in json.loads(inputs)["offers"]] for inputs, in
               table(home, "inputs FROM deals ORDER BY id")]
    price = dict(booked)
    usd = lambda account: str(Fraction(str(price[account])))  # noqa: E731
    both = [("openai", OPEN, usd("openai")), ("plan", "sonnet", None)]
    assert offered == [[("anthropic-key", "claude-sonnet-5-6", usd("anthropic-key")), *both], [("plan", "sonnet", None)], both, both,
                       [("plan", "sonnet", None)]]
    assert table(home, "part, answered, paid_usd IS NOT NULL FROM requests ORDER BY id") == [
        (1, "anthropic-key", 1), (1, "plan", 0), (1, "openai", 1), (1, "plan", 0), (4, "plan", 0)]
    *_others, first, correction = table(home, "request, block FROM requests ORDER BY id")
    assert first == correction


@pytest.mark.parametrize("state", ["observe"], indirect=True)
def test_what_the_router_refuses_is_not_offered(home, monkeypatch, wire, state):
    """By the router's own check, whatever the program behind it lets through."""
    eligible = Invocation.eligible
    monkeypatch.setattr(Invocation, "eligible", lambda self, rules, route, *a: (
        Denial(code="unsupported") if route == "openai" else eligible(self, rules, route, *a)))
    Sessions(home, monkeypatch, said())
    with observe.night(home, NIGHT):
        assert ask_one(home).account == "plan"
    (inputs,), = table(home, "inputs FROM deals")
    assert [o["route"] for o in json.loads(inputs)["offers"]] == ["plan", "gemini"]


def night_of(desk, monkeypatch, folder):
    """Four pieces of work in two projects, read three at a time; OpenAI refuses one of them."""
    monkeypatch.setattr(keys, "_held", {})
    monkeypatch.setenv(keys.OPENAI, "synthetic-reader-key")
    monkeypatch.setattr(route, "approved", lambda *_: OPEN)
    helper = program(folder, f"print({json.dumps(printed())!r})")
    (desk.home / "config.yaml").write_text(json.dumps({
        "accounts": {"order": "openai,plan", "share_reader": helper, "share_block_requests": 2, "share_openai_pace": "fixed",
                     "share_openai_nightly_usd": 10},
        "occasions": {"reader_enabled": True, "search_enabled": False, "pieces_per_call": 1, "parallel": 3}}))
    at = datetime.now(timezone.utc) - timedelta(hours=3)
    desk.log("shop", "paint the door", "sand it", "check the till", cwd=desk.shop, at=at)
    desk.log("other", "one piece outside", at=at + timedelta(hours=1))
    sent, booked, real = [], [], money.reserve

    def reserve(*a, **kw):
        token = real(*a, **kw)
        if token.price:
            booked.append(str(Fraction(str(token.price.worst(token.size)))))
        return token

    @contextmanager
    def fake(url, headers, body, deadline, reply):
        sent.append(body)
        reply.on_send()
        reply.sent = True
        events = [dict(type="response.output_text.delta", delta='{"occasions": []}'), complete("openai", OA)]
        if "check the till" in json.dumps(body["input"][1]):
            events = [dict(type="response.refusal.delta")]
        stream = BytesIO("".join("data: " + json.dumps(e) + "\n\n" for e in events).encode())
        yield SimpleNamespace(status=200, headers={}, readline=stream.readline)

    monkeypatch.setattr(money, "reserve", reserve)
    monkeypatch.setattr(https, "open_response", fake)
    # The reading arrives at once, so that the test need not wait for its process.
    monkeypatch.setattr(observe, "_launch", lambda home, reading: reading and observe._read(home, reading))
    monkeypatch.setattr(serve, "_run_maintenance_job", lambda *a: {"status": "ok"})
    return sent, booked


def test_a_scripted_night(desk, tmp_path, monkeypatch, state):
    """The real pass, the real reader and the real router, with fake providers."""
    due = []
    monkeypatch.setattr(serve, "_due_or_hold", lambda name, *a: name in due)
    sent, booked = night_of(desk, monkeypatch, tmp_path)
    seats, answer = [], route._ask

    def ask(home, req, attempts):
        listed = route._listed.get()
        seats.append((listed.position, listed.total, listed.prompt(listed.position) == req.prompt))
        return answer(home, req, attempts)

    monkeypatch.setattr(route, "_ask", ask)
    model = desk.model(lambda spec: {"occasions": []})
    cache, now = attention.cache_dir(desk.home), time.time()
    tick = lambda: serve._run_tick(desk.home, cache, now=now, pid=os.getpid(), tick_secs=60.0)  # noqa: E731

    assert tick() == [] and not observe._path(desk.home).exists()  # nothing was due
    due += ["maintenance", "occasions"]
    ran = tick()

    # What really happened is the same whatever the record does.
    assert [(r.name, r.ok) for r in ran] == [("maintenance", True), ("occasions", True)]
    assert ran[1].result["reader"]["usable"] == 4, ran[1].result
    assert sorted(seats) == [(n, 4, True) for n in range(4)]
    assert len(sent) == len(booked) == 4 and len(model.specs) == 1
    assert Counter(rows(desk.home, "account, result, reason FROM call_routes")) == {
        ("openai", "answered", None): 3, ("openai", "failed", "blocked"): 1, ("plan", "answered", None): 1}
    month, = money._read(money._path(desk.home, "openai")).values()
    assert month["api"]["calls"] == 3 and observe._open is None

    day = serve._work_date(desk.home, now)
    line, = [line for line in display.doctor_lines(desk.home) if " share-out " in line]
    if state == "off":
        assert line == "doctor: OK share-out — Switched off (accounts.share_mode)."
    if state == "broken":
        assert line == "doctor: OK share-out — No night has been recorded yet."
    if state != "observe":
        assert not observe._path(desk.home).exists()
        return
    assert line == f"doctor: OK share-out — Night of {day} recorded, 4 requests. 0 of 2 allowance readings missing."
    assert table(desk.home, "work_date, ended_at IS NOT NULL, lost FROM nights") == [(day, 1, 0)]
    assert table(desk.home, "phase, status FROM readings ORDER BY id") == [("start", "read"), ("end", "read")]
    # Two blocks of two, in the order of the list, each weighed as a whole.
    deals = [(block.rpartition("-")[2], json.loads(inputs)) for block, inputs in table(desk.home, "block, inputs FROM deals ORDER BY id")]
    assert [(n, d["requests"], [o["route"] for o in d["offers"]]) for n, d in deals] == [
        ("0", 2, ["openai", "plan"]), ("1", 2, ["openai", "plan"])]
    found = table(desk.home, "part, step, answered, highest, paid_usd, chosen FROM requests")
    assert {row[:2] for row in found} == {(1, "occasions.read")} and set(table(desk.home, "job FROM deals")) == {("occasions",)}
    assert {row[5] for row in found} <= {"openai", "plan"}
    assert Counter(row[2] for row in found) == {"openai": 3, "plan": 1}
    highest = [json.loads(row[3])["openai"] for row in found]
    assert set(highest) == set(booked)  # the most it could cost is what was booked for it
    assert sum(Fraction(o["usd"]) for _n, d in deals for o in d["offers"] if o["route"] == "openai") == sum(map(Fraction, highest))
    assert float(sum(Fraction(row[4]) for row in found if row[4])) == pytest.approx(month["api"]["usd"])
    assert [row[4] for row in found if row[2] == "plan"] == [None]


@pytest.mark.parametrize("state", ["observe"], indirect=True)
def test_the_line_about_the_last_night(home, state):
    with observe.night(home, NIGHT):
        ask_ = lambda **more: observe.block(home, job="occasions", step="occasions.read", request="a", **more)  # noqa: E731
        ask_(routes=lambda: [observe.Route("plan", "sonnet")])
    assert observe.last_night(home, NIGHT) == (
        True, f"Night of {NIGHT} recorded, 1 request. 2 of 2 allowance readings missing (no program: 2).")
    assert observe.last_night(home, "2027-01-03") == (False, "The night of 2027-01-03 has no record. The last one that has: "
                                                      f"Night of {NIGHT} recorded, 1 request. 2 of 2 allowance readings missing (no program: 2).")
    with observe._record(home) as db:
        db.execute("UPDATE readings SET reason = 'time-limit' WHERE id = 1")
    some = f"Night of {NIGHT} recorded, 1 request. 2 of 2 allowance readings missing (no program: 1, time limit: 1)."
    assert observe.last_night(home, NIGHT) == (False, some)
    with observe._record(home) as db:
        db.execute("UPDATE readings SET status = 'read'")
        db.execute("UPDATE nights SET lost = 2")
    assert observe.last_night(home, NIGHT) == (False, f"Night of {NIGHT} recorded, 1 request. 0 of 2 allowance readings missing. "
                                               "2 things could not be saved.")
    with observe._record(home) as db:
        db.execute("UPDATE nights SET off = 'unusable setting: refresh_secs'")
    assert observe.last_night(home, NIGHT) == (False, f"Night of {NIGHT} not recorded: unusable setting: refresh_secs.")
    config(home, "plan", share_mode="obsreve")
    assert observe.last_night(home, NIGHT)[0] is False and "share_mode" in observe.last_night(home, NIGHT)[1]
