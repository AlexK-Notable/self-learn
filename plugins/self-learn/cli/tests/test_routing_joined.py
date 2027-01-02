"""The record of the share-out on the real call path: it sees what the router does, and the router never notices."""

# ruff: noqa: F811, F401  (shared pytest fixtures)
import json
import os
import sqlite3
import time
from collections import Counter
from contextlib import closing, contextmanager, nullcontext
from dataclasses import replace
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
from test_serve import asked
from test_routing_observer import NIGHT, fresh, lost, printed, program, read_at_once, say, table

from model_routing.ports import Denial
from model_routing.router import Invocation
from self_learn import attention, miner, serve, settings, usage
from self_learn.accounts import bridge, display, https, keys, money, observe, route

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


@contextmanager
def held(home):
    """Somebody else has the record, for as long as this lasts."""
    with closing(sqlite3.connect(observe._path(home), timeout=0, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        yield
        other.execute("ROLLBACK")


@pytest.mark.parametrize("state", ["observe"], indirect=True)
@pytest.mark.parametrize("when,kept", [("before", []), ("during", [(None,)])])
def test_a_busy_record_does_not_hold_a_call_up(home, monkeypatch, state, when, kept):
    """It gives up within the time it may cost a call, and counts what was lost."""
    sessions = Sessions(home, monkeypatch, *(said() for _ in range(3)))
    waits, connect, write = [], sqlite3.connect, sessions.write_session
    locks = []

    def timed(path, *a, timeout=5.0, **kw):
        if "share.sqlite3" in str(path):
            waits.append(timeout)
        return connect(path, *a, timeout=timeout, **kw)

    def busy_from_now(spec):
        locks.append(held(home))
        locks[-1].__enter__()
        return write(spec)

    def took():
        began = time.monotonic()
        assert ask_one(home).text == "An answer."
        return time.monotonic() - began

    with observe.night(home, NIGHT):
        ask_one(home)  # whatever is done only once
        usual = took()
        if when == "before":
            locks.append(held(home))
            locks[-1].__enter__()
        else:
            monkeypatch.setattr(sessions, "write_session", busy_from_now)
        monkeypatch.setattr(sqlite3, "connect", timed)
        waiting = took()
        monkeypatch.setattr(sqlite3, "connect", connect)
        locks[-1].__exit__(None, None, None)
    # Each wait is at most what is left of the time, and that is what the caller waited.
    assert waits and max(waits) <= observe._CALL_SECS == 0.05 and waiting < usual + 0.25  # the record's old patience was twice half a second
    assert table(home, "answered FROM requests ORDER BY id")[2:] == kept
    assert table(home, "lost FROM nights") == [(1,)]


@pytest.mark.parametrize("state", ["observe"], indirect=True)
def test_a_long_list_does_not_hold_a_call_up(home, monkeypatch, wire, state):
    """Working out a whole block is given up like a wait is."""
    config(home, "openai,plan", share_block_requests=1000)
    wire[0].extend([OK, OK])
    priced, looked = bridge.priced, []
    monkeypatch.setattr(bridge, "suspect", lambda text: looked.append(text) or False)
    with observe.night(home, NIGHT):
        sending = route.Sending(home, 1000, "list", lambda n: f"question {n}")
        assert len(looked) == 1000  # before any request is sent
        monkeypatch.setattr(bridge, "priced", lambda *a: time.sleep(0.002) or priced(*a))
        began = time.monotonic()
        with sending.at(0):
            assert ask_one(home, prompt="question 0").account == "openai"
        assert time.monotonic() - began < 1  # the whole block would take over two seconds
        assert looked[1000:] == ["return JSON"]  # its own text was searched already
        assert table(home, "count(*) FROM deals") == [(0,)]
    assert table(home, "lost FROM nights") == [(1,)]


@pytest.mark.parametrize("size", [1, 2])
@pytest.mark.parametrize("state", ["observe"], indirect=True)
def test_a_list_goes_on_after_a_lost_request_and_in_any_order(home, monkeypatch, state, size):
    config(home, "plan", share_block_requests=size)
    Sessions(home, monkeypatch, *(said() for _ in range(5)))
    questions = ["zero", SECRET, "two", "three", "four"]
    with observe.night(home, NIGHT):
        sending = route.Sending(home, 5, "list", questions.__getitem__)

        def ask(n, prompt=None):
            with sending.at(n):
                ask_one(home, prompt=prompt or questions[n])

        with held(home):
            ask(0)
        ask(3)
        ask(1)
        ask(4)
        seen = []
        monkeypatch.setattr(bridge, "suspect", lambda text: seen.append(text) or False)
        ask(2, "another text than was told")  # is searched itself, whatever was said of its place
        assert seen == ["return JSON", "another text than was told"]
    blocks = [name.rpartition("-")[2] for name, in table(home, "block FROM deals ORDER BY id")]
    assert blocks == [str(n) for n in range(-(-5 // size))]  # in the order of the list
    assert table(home, "count(*), count(answered) FROM requests") == [(4, 4)] and table(home, "lost FROM nights") == [(1,)]


@pytest.mark.parametrize("renewal", [0, 15])
@pytest.mark.parametrize("state", ["observe"], indirect=True)
def test_the_books_are_read_while_the_record_is_free(home, monkeypatch, state, renewal):
    config(home, "plan", share_openai_renewal_day=renewal, share_refresh_secs=60)
    now, credit, spent, reads = [observe._now()], observe._credit, [], []

    def read(home, account, *a):
        with held(home):  # fails at once when the record is locked by the reader of the books itself
            reads.append(account)
        return credit(home, account, *a)

    launched = []
    monkeypatch.setattr(observe, "_now", lambda: now[0])
    monkeypatch.setattr(observe, "_credit", read)
    monkeypatch.setattr(observe, "_since", lambda *a: spent.append(1) or Fraction(1))
    monkeypatch.setattr(observe, "_launch", lambda home, reading, *a: launched.append(reading))
    Sessions(home, monkeypatch, said(), said())
    with observe.night(home, NIGHT):
        assert len(reads) == 3 and len(spent) == bool(renewal)
        now[0] += timedelta(minutes=2)
        ask_one(home)
        # A request reads the small files, and leaves the usage database to the process it starts.
        assert len(reads) == (5 if renewal else 6) and len(spent) == bool(renewal)
        number, = [n for n in launched if n]
        observe._read_books(home, number)
        assert len(reads) == 6 and len(spent) == 2 * bool(renewal)
        assert table(home, "count(*) FROM amounts WHERE reading = ?", number) == [(3,)]
    assert len(reads) == 9 and lost(home) == 0


@pytest.mark.parametrize("state", ["observe"], indirect=True)
@pytest.mark.parametrize("due,taken,also", [
    (False, False, False),  # only a person asked
    (False, True, False),  # and another host was quicker
    (False, False, True),  # scheduled work in the same pass
    (True, False, False),  # due anyway: the one run answers both
])
def test_a_mine_only_a_person_asked_for_is_no_night(asked, monkeypatch, state, due, taken, also):
    only_mine, launched, claim = serve._due_or_hold, [], serve._mine_as_asked
    monkeypatch.setattr(serve, "_due_or_hold", lambda job, *a: also and job == "maintenance" or only_mine(job, *a))
    monkeypatch.setattr(serve, "_run_maintenance_job", lambda *a: {"status": "ok"})
    monkeypatch.setattr(serve, "_mine_is_due", lambda *a, **k: due)
    monkeypatch.setattr(serve, "_mine_as_asked", lambda *a, **k: (taken and serve.take_mine_request(asked.cache), claim(*a, **k))[1])
    monkeypatch.setattr(observe, "_launch", lambda *a: launched.append(a))
    asked.home.mkdir()
    config(asked.home, "plan", share_reader="/some/program")
    serve.request_mine(asked.cache)
    assert [r.name for r in asked.tick()] == ["mine"] + ["maintenance"] * also and asked.runs == ["manual"] * (not taken)
    nights = table(asked.home, "count(*) FROM nights") if observe._path(asked.home).exists() else [(0,)]
    assert nights == [(int(due or also),)] and len(launched) == 2 * (due or also) and observe._open is None


@pytest.mark.parametrize("state", ["observe"], indirect=True)
@pytest.mark.parametrize("landed", [["lrn-abc00001"], []])
def test_what_a_persons_mine_brought_in_is_no_night_either(asked, monkeypatch, state, landed):
    """Drafting that was due without it is."""
    only_mine = serve._due_or_hold
    monkeypatch.setattr(serve, "_due_or_hold", lambda job, *a: job == "worker" or only_mine(job, *a))
    monkeypatch.setattr(miner, "run", lambda home, *, trigger: miner.MineResult(status="ok", landed=landed))
    monkeypatch.setattr(settings, "worker_enabled", lambda home: True)
    monkeypatch.setattr(serve, "_run_worker_job", lambda home: SimpleNamespace(status="ok"))
    monkeypatch.setattr(serve.worker, "compare_pending_titles", lambda home: None)
    serve.request_mine(asked.cache)
    assert [r.name for r in asked.tick()] == ["mine", "worker"] and observe._path(asked.home).exists() == (not landed)
    monkeypatch.setattr(serve, "_mine_is_due", lambda *a, **k: True)
    assert [r.name for r in asked.tick()] == ["mine", "worker"] and observe._path(asked.home).exists()


@pytest.mark.parametrize("state", ["observe"], indirect=True)
@pytest.mark.parametrize("still,goes", [("openai,plan", ("openai", None)), ("plan", (None, "pin-lost"))])
def test_a_repair_under_its_own_step_stays_in_the_block(home, monkeypatch, wire, state, still, goes):
    """As a finding's write and its repair: one request, two steps."""
    config(home, "openai", share_openai_pace="fixed", share_openai_nightly_usd=10)
    wire[0].extend([OK] * 3)
    Sessions(home, monkeypatch, said(), said())
    monkeypatch.setattr(observe, "_launch", read_at_once)
    write, repair = "user-model.findings-write", "user-model.findings-repair"
    tag = usage.Tag(write)
    with observe.night(home, NIGHT):
        ask_one(home, step=write, tag=tag)
        config(home, still, share_openai_pace="fixed", share_openai_nightly_usd=10)
        say(home, printed())
        ask_one(home, step=repair, tag=replace(tag, step=repair))
        ask_one(home, step=repair, tag=usage.Tag(repair))  # a repair of nothing known, with a block of its own
    found = table(home, "step, block, chosen, reason, json_extract(inputs, '$.identity[5]'), json_extract(inputs, '$.identity[6]') "
                        "FROM requests ORDER BY id")
    assert found[0] == (write, "0", "openai", None, write, "0")
    assert found[1] == (repair, f"{write}/0", *goes, write, "0")
    assert found[2][:2] == (repair, "0") and found[2][4:] == (repair, "0") and found[2][2] is not None
    again, = observe.again(home, {}, {})["nights"]
    assert again["again"] == again["recorded"]


SECRET = "token = ghp_" + "a1B2" * 9


@pytest.mark.parametrize("in_a_list", [False, True])
@pytest.mark.parametrize("found", [False, True])
def test_a_real_call_never_goes_by_what_the_record_found(home, monkeypatch, wire, state, found, in_a_list):
    """Whether text may hold a secret decides if it leaves for another company. The
    router searches it itself, however wrong the record is."""
    queue, seen, _waits = wire
    looked, scan = [], bridge.scan
    monkeypatch.setattr(bridge, "scan", lambda text: looked.append(text) or scan(text))
    monkeypatch.setattr(bridge, "suspect", lambda text: found)
    made, init = [], bridge.Services.__init__
    monkeypatch.setattr(bridge.Services, "__init__", lambda self, *a, **kw: made.append((type(self), len(a), kw)) or init(self, *a, **kw))
    Sessions(home, monkeypatch, said(), said())
    queue.extend([OK, OK])
    texts = [SECRET, "question"]
    with observe.night(home, NIGHT):
        sending = route.Sending(home, 2, "list", texts.__getitem__)
        answers = []
        for n, text in enumerate(texts):
            with sending.at(n) if in_a_list else nullcontext():
                answers.append(ask_one(home, prompt=text).account)
    assert answers == ["plan", "openai"] and seen == [OPEN]  # the secret stayed with Claude, the other did not
    assert looked == [text for prompt in texts for text in ("return JSON", prompt)]  # each call its own text, in full
    assert [m for m in made if m[0] is bridge.Services] == [(bridge.Services, 2, {})] * 2  # and is told nothing
    if state == "observe":
        offered = [[o["route"] for o in json.loads(i)["offers"]] for i, in table(home, "inputs FROM deals ORDER BY id")]
        assert offered == [["plan"] if found else ["openai", "plan", "gemini"]] * 2  # control: the record was wrong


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
    monkeypatch.setattr(observe, "_launch", read_at_once)
    monkeypatch.setattr(serve, "_run_maintenance_job", lambda *a: {"status": "ok"})
    return sent, booked


def test_a_scripted_night(desk, tmp_path, monkeypatch, state):
    """The real pass, the real reader and the real router, with fake providers."""
    due = []
    monkeypatch.setattr(serve, "_due_or_hold", lambda name, *a: name in due)
    sent, booked = night_of(desk, monkeypatch, tmp_path)
    seats, answer = [], route._ask

    def ask(home, req, *more):
        listed, position = route._listed.get()
        seats.append((position, listed.total, [t.size for t in listed.texts[position:position + 1]] == ([len(req.prompt.encode())] if state == "observe" else [])))
        return answer(home, req, *more)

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
        db.execute("UPDATE readings SET status = 'read', reason = NULL")
        db.execute("UPDATE nights SET lost = 2")
    assert observe.last_night(home, NIGHT) == (False, f"Night of {NIGHT} recorded, 1 request. 0 of 2 allowance readings missing. "
                                               "2 things could not be saved.")
    with observe._record(home) as db:
        db.execute("UPDATE nights SET off = 'unusable setting: refresh_secs'")
    assert observe.last_night(home, NIGHT) == (False, f"Night of {NIGHT} not recorded: unusable setting: refresh_secs.")
    config(home, "plan", share_mode="obsreve")
    assert observe.last_night(home, NIGHT)[0] is False and "share_mode" in observe.last_night(home, NIGHT)[1]


@pytest.mark.parametrize("state", ["observe"], indirect=True)
def test_the_line_tells_a_night_without_an_end_and_a_reading_that_never_came(home, monkeypatch, state):
    config(home, "plan", share_reader="/some/program")
    monkeypatch.setattr(observe, "_launch", lambda *a: None)  # the process died, or is not done yet
    line = lambda: next(line for line in display.doctor_lines(home) if " share-out " in line)  # noqa: E731
    day, folder, start = serve._work_date(home, time.time()), money._host_cache(home), observe._now()
    with observe.night(home, day):
        serve.write_heartbeat(folder, pid=os.getpid(), next_job=None, running="occasions", running_since=time.time())
        assert line() == f"doctor: OK share-out — Night of {day} still being recorded, 0 requests. " \
                         "0 of 1 allowance readings missing. 1 still on the way."
        serve.write_heartbeat(folder, pid=os.getpid(), next_job=None)  # nothing runs any more
        assert line() == f"doctor: WARN share-out — Night of {day} left unfinished, 0 requests. " \
                         "0 of 1 allowance readings missing. 1 still on the way."
    assert line() == f"doctor: OK share-out — Night of {day} recorded, 0 requests. 0 of 2 allowance readings missing. 2 still on the way."
    monkeypatch.setattr(observe, "_now", lambda: start + timedelta(minutes=5))  # nobody has looked again since
    assert line() == f"doctor: WARN share-out — Night of {day} recorded, 0 requests. " \
                     "2 of 2 allowance readings missing (never came back: 2)."


@pytest.mark.parametrize("state", ["observe"], indirect=True)
def test_the_line_waits_for_nobody(home, state):
    with observe.night(home, NIGHT):
        pass
    with closing(sqlite3.connect(observe._path(home), isolation_level=None)) as other:
        other.execute("PRAGMA journal_mode = DELETE")  # without its log even a reader has to wait
        other.execute("BEGIN EXCLUSIVE")
        began = time.monotonic()
        assert observe.last_night(home, NIGHT) == (False, "The record is busy just now. Ask again in a moment.")
        assert time.monotonic() - began < 5  # it used to be twenty seconds
