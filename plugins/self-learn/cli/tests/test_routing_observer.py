"""What the share-out would have chosen is written down, and nothing else happens (`accounts/observe.py`)."""

# ruff: noqa: F811, F401  (shared pytest fixtures)
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

import pytest
from test_accounts_clients import OPEN
from test_accounts_route import BUSY, OK, ask_one, config, private, rows, wire
from test_occasions_billing import Sessions, home, launches, said

from model_routing import allowances
from self_learn import settings, usage
from self_learn.accounts import keys, money, observe, prices
from self_learn.accounts.observe import Route
from self_learn.usage import db as usage_db

NIGHT = "2027-01-02"
BOTH = [Route("plan", "claude-sonnet-5-6"), Route("openai", OPEN, usd=0.5)]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(observe, "_open", None)
    monkeypatch.setattr(observe, "_lost", 0)


def put(home, **values):
    (home / "config.yaml").write_text(json.dumps({"accounts": {f"share_{k}": v for k, v in values.items()}}), encoding="utf-8")


#: The requests, each with the deal it belongs to.
REQUESTS = ("FROM (SELECT r.*, d.step, d.block, d.chosen, d.reason, d.deal AS sums, d.inputs, d.uncalibrated "
            "FROM requests r JOIN deals d ON d.id = r.deal)")


def table(home, sql, *args):
    sql = sql.replace("FROM requests", REQUESTS)
    with closing(sqlite3.connect(observe._path(home))) as db:
        return db.execute("SELECT " + sql, args).fetchall()


def lost(home):
    """What the record says it lacks, and what it has not yet been told."""
    return observe._lost + (table(home, "sum(lost) FROM nights")[0][0] if observe._path(home).exists() else 0)


def until(what, secs=60):
    end = time.monotonic() + secs
    while not (got := what()):
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.05)
    return got


def printed(now=None, **services):
    """What the helper prints: every allowance known, unless told otherwise."""
    now = now or datetime.now(timezone.utc)
    at = lambda **ahead: (now + timedelta(**ahead)).isoformat()  # noqa: E731
    window = lambda name, used, minutes, renews: dict(  # noqa: E731
        name=name, duration_minutes=minutes, used_percent=used, remaining_percent=100 - used, resets_at=renews)
    service = lambda name, *pools, **more: dict(  # noqa: E731
        provider=name, status="ok", cached=False, observed_at=at(), age_seconds=0.1, pools=list(pools), **more)
    pool = lambda name, *windows, **more: dict(id=name, label=name, windows=list(windows), **more)  # noqa: E731
    made = {
        "claude": service("claude", pool("claude", window("seven_day", 9.0, 10080, at(days=5)), extra_usage={"is_enabled": True})),
        "codex": service("codex", pool("codex", window("seven_day", 3.0, 10080, at(days=6))),
                         pool("codex_other", window("seven_day", 99.0, 10080, at(days=6)))),
        "agy": service("agy", pool("gemini", window("seven_day", 0.0, 10080, at(days=7)), window("five_hour", 0.0, 300, at(hours=5))),
                       pool("claude-gpt", window("seven_day", 99.0, 10080, at(days=6)))),
        "openrouter_key": service("openrouter_key", pool("key", spending=dict(usage=7.0, limit=None, limit_remaining=None))),
        "openrouter_account": service("openrouter_account", pool("credits", spending=dict(
            total_credits=50.0, total_usage=7.25, balance=42.75))),
    }
    made.update(services)
    return dict(schema_version=1, queried_at=at(), status="ok", services=[s for s in made.values() if s])


def program(folder, body):
    """An allowance helper that runs *body*."""
    path = folder / "helper"
    path.write_text(f"#!{sys.executable}\nimport json, os, sys, time\nfrom pathlib import Path\nhere = Path({str(folder)!r})\n{body}\n",
                    encoding="utf-8")
    path.chmod(0o700)
    return str(path)


def say(home, text, night=NIGHT, **changes):
    """Another reading, as if the helper had printed *text* and the clock moved on."""
    with observe._record(home) as db:
        phase = changes.pop("phase", "refresh")
        number = db.execute("INSERT INTO readings (work_date, phase, asked_at, done_at, status) VALUES (?, ?, ?, ?, 'read')",
                            (night, phase, observe._stamp(observe._now()), observe._stamp(observe._now()))).lastrowid
        observe._keep(db, number, allowances.read(json.dumps(text).encode(), observe._now()))


def ask(home, request, routes=BOTH, **more):
    assert observe.block(home, job="occasions", step=more.pop("step", "occasions.read"), request=request,
                         routes=routes if routes is None or callable(routes) else lambda *_at: routes, **more) is None


# ------------------------------------------------------------ a whole night


def test_a_night_with_a_real_program_in_a_process_of_its_own(home, tmp_path, monkeypatch):
    for name in (*keys.NAMES, "OPENROUTER_API_KEY", "SOME_TOKEN"):
        monkeypatch.setenv(name, "not-a-key")
    real, spawned = observe.procs.spawn_detached, []
    monkeypatch.setattr(observe.procs, "spawn_detached", lambda argv, *, env: spawned.append(env) or real(argv, env=env))
    (tmp_path / "answer").write_text(json.dumps(printed()), encoding="utf-8")
    put(home, reader=program(tmp_path, "(here / 'env').write_text(json.dumps([sys.argv[1:], sorted(os.environ)]))\n"
                                       "while not (here / 'go').exists(): time.sleep(0.02)\n"
                                       "print((here / 'answer').read_text()); sys.exit(1)"))
    with observe.night(home, NIGHT):
        # The program is held back: nobody has waited for it.
        assert table(home, "phase, status FROM readings") == [("start", "asked")]
        ask(home, "a")
        assert table(home, "phase, status FROM readings") == [("start", "asked")]
        (tmp_path / "go").touch()
        until(lambda: table(home, "1 FROM readings WHERE status != 'asked'"))
        ask(home, "b")
        ask(home, "b", None, answered="openai")
    assert spawned and all("PATH" in env and not [n for n in env if "KEY" in n or "TOKEN" in n] for env in spawned)
    until(lambda: table(home, "1 FROM readings WHERE phase = 'end' AND status = 'read'"))
    assert table(home, "ended_at IS NOT NULL, lost FROM nights") == [(1, 0)]
    assert dict(table(home, "limit_name, coalesce(used, left_usd) FROM amounts WHERE reading = 1")) == {
        "plan/week": "9", "codex/week": "3", "agy/week": "0", "agy/short": "0", "openrouter/credit": "171/4",
        "anthropic-key/credit": "200", "openai/credit": "90", "gemini/credit": "10"}
    (one, two) = table(home, "request, answered, uncalibrated, chosen, sums, inputs FROM requests ORDER BY id")
    assert json.loads(one[4])["refused"] == {"plan": "no-baseline"} and one[3] == "openai" and one[1] is None
    assert two[:3] == ("b", "openai", 1) and [r for r, _p, _w in json.loads(two[4])["weights"]] == ["openai", "plan"]
    used = json.loads(two[5])
    assert used["budgets"]["plan/week"]["opened"] == "9" and used["points_per_request"]["plan"] == "1/20"
    assert used["identity"] == ["night", "local", NIGHT, "self-learn", "occasions", "occasions.read", "1"]
    argv, names = json.loads((tmp_path / "env").read_text())
    assert argv == ["--fresh"] and "PATH" in names
    assert not [n for n in names if "KEY" in n or "TOKEN" in n]


def test_asking_twice_about_a_block_changes_nothing(home):
    put(home)
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        ask(home, "a")
        before = table(home, "* FROM requests")
        ask(home, "a", [Route("gemini", usd=0.01)])  # whatever is said the second time
        assert table(home, "* FROM requests") == before and before
    with observe.night(home, NIGHT):  # a later pass goes on with the same night
        ask(home, "a")
        assert table(home, "* FROM requests") == before
        ask(home, "b")
    assert table(home, "request, block FROM requests ORDER BY id") == [("a", "0"), ("b", "1")]
    assert table(home, "count(*) FROM nights") == [(1,)] and lost(home) == 0


def test_requests_that_belong_together_go_together(home):
    put(home, block_requests=3)
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        for n in range(7):
            ask(home, f"r{n}")
        ask(home, "r6", part=2)  # a correction stays with its request, in a block that has moved on
        ask(home, "g1", group="a private opening")
        ask(home, "g2", group="a private opening")
        ask(home, "d1", step="user-model.distil")
        ask(home, "d2", step="user-model.distil")
    found = table(home, "request, block, chosen FROM requests ORDER BY id")
    assert [b for _r, b, _c in found[:8]] == ["0", "0", "0", "1", "1", "1", "2", "2"]
    assert found[8][1] == found[9][1] and found[8][1].startswith("group-") and found[10][1] == found[11][1] == "night"
    assert all(len({c for _r, b, c in found if b == block}) == 1 for _r, block, _c in found)
    assert b"private opening" not in observe._path(home).read_bytes()


def test_the_night_counts_what_it_gave_out_and_what_others_used(home):
    put(home, plan_points=0.1)
    only = [BOTH[0]]
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        for request in "abc":
            ask(home, request, only)
        assert table(home, "chosen, reason FROM requests ORDER BY id") == [("plan", None), ("plan", None), (None, "wait")]
    put(home, plan_points=50)  # a setting changed in the night holds from the next one
    with observe.night(home, NIGHT):
        say(home, printed())
        ask(home, "d", only)
    with observe.night(home, "2027-01-03"):
        say(home, printed(), night="2027-01-03", phase="start")
        ask(home, "e", only)
    assert table(home, "chosen FROM requests WHERE request IN ('d', 'e') ORDER BY id") == [(None,), ("plan",)]


def refused(home):
    return dict(table(home, "request, json_extract(sums, '$.refused.plan') FROM requests"))


def read_at_once(home, reading, wait=0):
    """In place of the process that reads: so that a test need not wait for it."""
    if reading is not None:
        observe._read(home, reading)


def at_minutes(monkeypatch):
    """A clock to set, in minutes from now."""
    start, here = datetime.now(timezone.utc), [0]
    monkeypatch.setattr(observe, "_now", lambda: start + timedelta(minutes=here[0]))
    return here, lambda: start + timedelta(minutes=here[0])


def test_the_first_good_reading_is_the_baseline(home):
    put(home)
    with observe.night(home, NIGHT):
        say(home, printed(claude=None), phase="start")  # Claude's login had run out
        ask(home, "before", BOTH[:1])
        say(home, printed())
        ask(home, "after", BOTH[:1])
    assert refused(home) == {"before": "no-baseline", "after": None}
    assert json.loads(table(home, "inputs FROM requests WHERE request = 'after'")[0][0])["budgets"]["plan/week"]["opened"] == "9"


def test_a_failed_look_ends_what_a_good_one_said_until_the_next_good_one(home, monkeypatch):
    put(home)
    here, now = at_minutes(monkeypatch)
    fable = [Route("plan", "claude-fable-5-2")]
    broken = printed(now())["services"][0]
    broken["pools"][0]["windows"][0]["remaining_percent"] = 50.0
    with_fable = printed(now())["services"][0]
    week = with_fable["pools"][0]["windows"][0]
    with_fable["pools"][0]["windows"].append({**week, "name": "seven_day_fable"})
    with observe.night(home, NIGHT):
        say(home, printed(now(), claude=with_fable), phase="start")
        ask(home, "good", BOTH[:1])
        ask(home, "fable", fable)
        with observe._record(home) as db:  # asked, and not answered yet: what is known still holds
            db.execute("INSERT INTO readings (work_date, phase, asked_at, status) VALUES (?, 'refresh', ?, 'asked')",
                       (NIGHT, observe._stamp(now())))
        ask(home, "waiting", BOTH[:1])
        with observe._record(home) as db:
            db.execute("UPDATE readings SET status = 'missing', reason = 'time-limit' WHERE status = 'asked'")
        ask(home, "failed", BOTH[:1])
        say(home, printed(now()))
        ask(home, "again", BOTH[:1])
        ask(home, "no-fable", fable)  # its own figure is gone, and only it stops
        say(home, printed(now(), claude=broken))
        ask(home, "broken", BOTH[:1])
    assert refused(home) == {"good": None, "fable": None, "waiting": None, "failed": "time-limit", "again": None,
                             "no-fable": "missing", "broken": "inconsistent"}


def test_a_spending_record_that_breaks_stops_its_credit(home, monkeypatch):
    put(home, refresh_secs=60)
    here, _now = at_minutes(monkeypatch)
    path = money._path(home, "openai")
    with observe.night(home, NIGHT):
        ask(home, "a", BOTH[1:])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("broken")
        here[0] = 2
        ask(home, "b", BOTH[1:])
        path.unlink()
        here[0] = 4
        ask(home, "c", BOTH[1:])
    assert table(home, "chosen, json_extract(sums, '$.refused.openai') FROM requests ORDER BY id") == [
        ("openai", None), (None, "no-record"), ("openai", None)]


@pytest.mark.parametrize("refresh,counts,too_old", [(300, 10, 11), (1200, 40, 41), (86400, 60, 61)])
def test_how_old_a_reading_may_be(home, monkeypatch, refresh, counts, too_old):
    put(home, refresh_secs=refresh)
    here, now = at_minutes(monkeypatch)
    with observe.night(home, NIGHT):
        say(home, printed(now()), phase="start")
        monkeypatch.setattr(observe, "_old", lambda *a: False)
        here[0] = counts - 0.1
        ask(home, "counts", BOTH[:1])
        here[0] = too_old
        ask(home, "too old", BOTH[:1])
    assert refused(home) == {"counts": None, "too old": "stale"}


@pytest.mark.parametrize("used,then,gone", [
    (100.0, {"full": "at-floor"}, "at-floor"),  # seen used up: a stop for the night, though no longer reported
    (40.0, {"full": None}, None),
    (None, {"full": None}, None),  # never reported
])
def test_a_short_window_holds_while_it_is_reported_and_once_used_up(home, used, then, gone):
    put(home)
    made = printed()
    if used is not None:
        made["services"][0]["pools"][0]["windows"].append(dict(
            name="five_hour", duration_minutes=300, used_percent=used, remaining_percent=100 - used,
            resets_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()))
    with observe.night(home, NIGHT):
        say(home, made, phase="start")
        ask(home, "full", BOTH[:1])
        say(home, printed())
        ask(home, "gone", BOTH[:1])
        held = [set(json.loads(i)["budgets"]) for i, in table(home, "inputs FROM requests ORDER BY id")]
    assert refused(home) == {**then, "gone": gone}
    assert [("plan/short" in limits) for limits in held] == [used is not None, used == 100]


# ------------------------------------------------------ blocks of a list


def test_who_comes_first_does_not_decide_where_a_block_goes(home):
    put(home, block_requests=2, plan_points=0.3, openai_pace="fixed", openai_nightly_usd=2)
    calls = []

    def routes(position):
        calls.append(position)
        return [BOTH[0], Route("openai", OPEN, usd=0.1 * (1 + position % 3))]

    found = {}
    for day, order in (("2027-01-02", (0, 1, 2, 3, 4, 5, 6)), ("2027-01-02", (6, 3, 0, 5, 1, 4, 2))):
        with observe.night(home, day):
            say(home, printed(), phase="start")
            calls.clear()
            for position in order:
                ask(home, f"r{position}", routes, seat=observe.Seat(position, 7, "first"))
        rows_ = table(home, "request, block, chosen, sums FROM requests ORDER BY request")
        found[order] = rows_
        assert len({b for _r, b, _c, _s in rows_}) == 4 and table(home, "count(*) FROM deals") == [(4,)]
        with closing(sqlite3.connect(observe._path(home))) as db, db:
            db.execute("DELETE FROM nights")
            db.execute("DELETE FROM readings"), db.execute("DELETE FROM deals"), db.execute("DELETE FROM requests")
    one, two = found.values()
    assert one == two and {c for _r, _b, c, _s in one} == {"plan", "openai"}
    assert calls.count(6) == 1  # the last is alone in its block, and its routes are asked for once


def test_a_block_is_weighed_as_a_whole(home):
    # The plan has room for one of the two, the credit for both.
    put(home, block_requests=2, plan_points=0.05, openai_pace="fixed", openai_nightly_usd=1)
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        ask(home, "a", seat=observe.Seat(0, 2))
        ask(home, "b", seat=observe.Seat(1, 2))
        # Only what both can take is offered, by model and pool too.
        other = [Route("plan", "claude-opus-5-6"), Route("gemini", usd=0.01), Route("openai", OPEN, usd=0.5)]
        ask(home, "c", lambda position: [BOTH, other][position], seat=observe.Seat(0, 2, "second"))
        ask(home, "d", lambda position: [BOTH[:1], other][position], seat=observe.Seat(0, 2, "third"))
    rows_ = table(home, "chosen, reason, json_extract(sums, '$.takes') FROM requests ORDER BY id")
    assert rows_[:2] == [("openai", None, '{"openai/credit":"1"}')] * 2
    assert json.loads(table(home, "sums FROM requests")[0][0])["refused"] == {"plan": "too-large"}
    offers = [[(o["route"], o["usd"], o["each"]) for o in json.loads(i)["offers"]] for i, in table(home, "inputs FROM requests ORDER BY id")]
    assert offers[0] == [("plan", None, None), ("openai", "1", "1/2")]
    assert offers[2:] == [[("openai", "1", "1/2")], []]


def test_a_whole_list_together_and_a_second_list(home):
    put(home, block_requests=2)
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        for n in range(3):
            ask(home, f"t{n}", seat=observe.Seat(n, 3, "a private opening", together=True))
            ask(home, f"u{n}", seat=observe.Seat(n, 3, "another"))
        ask(home, "t0", part=2, seat=observe.Seat(0, 3, "a private opening", together=True))
        ask(home, "x", seat=observe.Seat(3, 3))  # no such seat
    block_of = dict(table(home, "request || part, block FROM requests"))
    assert block_of["t01"] == block_of["t11"] == block_of["t21"] == block_of["t02"]
    assert block_of["u01"] == block_of["u11"] != block_of["u21"] and not set(block_of) & {"x1"}
    takes = [json.loads(s)["takes"] for s, in table(home, "deal FROM deals ORDER BY id")]
    assert len(takes) == 4 and lost(home) == 1  # the whole list, two blocks of the other, and the correction
    assert b"private opening" not in observe._path(home).read_bytes()


def test_a_step_that_is_one_block_for_the_night_stays_so_in_a_list(home):
    put(home, block_requests=2)
    asked = []
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        for batch in ("one", "two"):
            for n in range(3):
                observe.block(home, job="user-model", step="user-model.distil", request=f"{batch}{n}",
                              seat=observe.Seat(n, 3, batch), routes=lambda at: asked.append(at) or BOTH)
    assert table(home, "DISTINCT block FROM requests") == [("night",)] and asked == [0, 1, 2] * 2 and lost(home) == 0


def test_old_looks_are_renewed_and_old_nights_go(home, monkeypatch):
    put(home, refresh_secs=60)
    now = datetime.now(timezone.utc)
    clock = [now]
    monkeypatch.setattr(observe, "_now", lambda: clock[0])
    with observe.night(home, NIGHT):
        ask(home, "a")
        with observe.night(home, NIGHT):
            pass
        assert table(home, "phase FROM readings") == [("start",)]
        clock[0] = now + timedelta(seconds=61)
        ask(home, "b")
        clock[0] = now + timedelta(seconds=130)
        with observe.night(home, NIGHT):
            pass
    assert table(home, "phase FROM readings ORDER BY id") == [("start",), ("refresh",), ("refresh",), ("end",)]
    monkeypatch.setattr(allowances, "HISTORY_NIGHTS", 2)
    for day in ("2027-01-03", "2027-01-04"):
        with observe.night(home, day):
            pass
    assert table(home, "work_date FROM nights ORDER BY 1") == [("2027-01-03",), ("2027-01-04",)]
    assert table(home, "count(*) FROM requests") == [(0,)] and table(home, "count(*) FROM amounts WHERE reading <= 4") == [(0,)]


def dealt_again(home, capsys, *more):
    assert observe.main(["again", "--home", str(home), *more]) == 0
    found = json.loads(capsys.readouterr().out)
    (night,) = found["nights"]
    return night, found["measured"]


def test_a_finished_night_is_dealt_again(home, capsys, monkeypatch):
    put(home, plan_points=0.1)
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        for n in range(6):
            ask(home, str(n), answered="plan")
    recorded = [c for c, in table(home, "chosen FROM requests ORDER BY id")]
    monkeypatch.setattr(allowances, "POINTS_PER_REQUEST", Fraction(1))  # a later version's estimate
    same, measured = dealt_again(home, capsys)
    assert same["again"] == same["recorded"] and sum(same["again"].values()) == 6 and same["answered"] == {"plan": 6}
    assert 0 < recorded.count("plan") <= 2 and measured == []
    before = observe._path(home).read_bytes()
    other, _ = dealt_again(home, capsys, "--points", "plan=0.001")
    assert other["again"].get("plan", 0) > 2 and other["recorded"] == same["recorded"]
    assert observe._path(home).read_bytes() == before


def test_what_calls_really_cost_is_measured_and_used(home, capsys):
    put(home, openai_pace="fixed", openai_nightly_usd=0.7)
    mine = BOTH[1:]  # 50 cents at most, 70 for the night: one fits
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        for n, paid in enumerate((0.04, 0.06, None, float("nan"), -1)):
            ask(home, str(n), mine)
            ask(home, str(n), None, answered="openai", paid=paid)
        ask(home, "other", mine, step="occasions.check", answered="openai", paid=0.5)
        ask(home, "plan", BOTH, answered="plan", paid=0.3)  # the plan has no highest cost
        ask(home, "none", mine, answered="none")
        ask(home, "1", None, answered="openai")  # told again, without the amount
    assert table(home, "json_extract(highest, '$.openai'), paid_usd FROM requests LIMIT 3") == [("1/2", "1/25"), ("1/2", "3/50"), ("1/2", None)]
    night, measured = dealt_again(home, capsys)
    assert night["again"] == night["recorded"] and night["recorded"]["openai"] == 1
    check = dict(route="openai", step="occasions.check", part_of_highest_cost=1.0, calls=1, used=1.0, why=None)
    read = dict(route="openai", step="occasions.read", part_of_highest_cost=0.1, calls=2)
    assert measured == [check, dict(read, used=1.0, why="not asked for with --cost measured")]
    used, same = dealt_again(home, capsys, "--cost", "measured")
    # Five at 5 cents, then the other step's at its own 50, which is too much, then the last two.
    assert used["again"].get("openai", 0) + used["again"].get("plan", 0) == 7 and same == [check, dict(read, used=0.1, why=None)]
    assert used["left_out"]["openai"] == {"too-large": 1}
    named, said = dealt_again(home, capsys, "--cost", "measured", "--cost", "openai=1")
    assert named["again"] == night["again"]  # what is named goes before what was measured
    assert said == [check, dict(read, used=1.0, why="another rate was given with --cost")]


def test_a_measured_rate_that_cannot_be_used_says_so(home, capsys):
    put(home, openai_pace="fixed", openai_nightly_usd=9)
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        ask(home, "free", BOTH[1:], answered="openai", paid=0)
        ask(home, "dear", BOTH[1:], step="occasions.check", answered="openai", paid=0.75)
        ask(home, "dear", None, step="occasions.check", answered="plan")  # another answer has no known amount
        ask(home, "dear", None, step="occasions.check", answered="openai", paid=0.75)
    assert dealt_again(home, capsys, "--cost", "measured")[1] == [
        dict(route="openai", step="occasions.check", part_of_highest_cost=1.5, calls=1, used=1.0, why="more was charged than the highest cost"),
        dict(route="openai", step="occasions.read", part_of_highest_cost=0.0, calls=1, used=1.0,
             why="nothing was charged, which is no rate to deal by")]
    with observe.night(home, NIGHT):
        ask(home, "dear", None, step="occasions.check", answered="plan")
    assert table(home, "answered, paid_usd FROM requests WHERE request = 'dear'") == [("plan", None)]


@pytest.mark.parametrize("wrong", ["openai=0", "openai=-1", "openai=1.01", "openai=100", "openai", "=0.5", "openai=x"])
def test_a_part_of_the_cost_is_above_nothing_and_at_most_all(home, wrong, capsys):
    with pytest.raises(SystemExit):
        observe.main(["again", "--home", str(home), "--cost", wrong])
    assert "argument --cost" in capsys.readouterr().err


def test_a_record_of_unknown_arithmetic_is_refused(home, capsys):
    put(home)
    with observe.night(home, NIGHT):
        ask(home, "a")
    with closing(sqlite3.connect(observe._path(home))) as db, db:
        db.execute("UPDATE deals SET inputs = json_set(inputs, '$.algorithm', 'share-v9')")
    assert observe.main(["again", "--home", str(home)]) == 1
    said_ = capsys.readouterr()
    assert NIGHT in said_.err and "share-v9" in said_.err and not said_.out


# ------------------------------------------------- a program that goes wrong


@pytest.mark.parametrize("body,reason", [
    ("(here / 'pid').write_text(str(os.getpid())); time.sleep(300)", "time-limit"),
    ("print('Usage: 9%')", "not-json"),
    ("print(json.dumps({'status': 'error', 'services': []}))", "unknown-shape"),
    ("print('x' * 3_000_000)", "too-much-output"),
    (None, "could-not-start"),
    ("(here / 'ran').touch()", "others-can-change-it"),
    ("(here / 'ran').touch()", "not-yours"),
    ("folder", "not-a-file"),
])
def test_a_program_that_goes_wrong_is_a_gap_and_no_more(home, tmp_path, monkeypatch, body, reason):
    path = program(tmp_path, body) if body else str(tmp_path / "absent")
    if reason == "others-can-change-it":
        os.chmod(path, 0o720)
    elif reason == "not-yours":
        monkeypatch.setattr(observe.os, "getuid", lambda uid=os.getuid(): uid + 1)
    elif reason == "not-a-file":
        path = str(tmp_path)
    put(home, reader=path)
    monkeypatch.setattr(observe, "_launch", lambda *a: None)
    monkeypatch.setattr(allowances, "HELPER_SECS", 2.0)
    with observe.night(home, NIGHT):
        observe._read(home, 1)
        ask(home, "a")
    assert table(home, "status, reason FROM readings WHERE id = 1") == [("missing", reason)]
    assert table(home, "chosen, json_extract(sums, '$.refused.plan') FROM requests") == [("openai", "no-baseline")]
    assert not (tmp_path / "ran").exists()
    if reason == "time-limit":
        with pytest.raises(ProcessLookupError):
            os.kill(int((tmp_path / "pid").read_text()), 0)


def test_a_reading_that_never_came_back_is_marked(home, monkeypatch):
    put(home, reader="/nowhere/helper")
    monkeypatch.setattr(observe, "_launch", lambda *a: None)
    now = datetime.now(timezone.utc)
    with observe.night(home, NIGHT):
        monkeypatch.setattr(observe, "_now", lambda: now + timedelta(minutes=6))
        ask(home, "a")
    assert table(home, "status, reason FROM readings ORDER BY id")[:2] == [("missing", "never-came-back"), ("asked", None)]


# ---------------------------------------------------------- what is believed


NOW = datetime(2027, 1, 2, 11, 30, tzinfo=timezone.utc)


def wrong(service, **changes):
    """The helper's answer with one service, or its first pool or window, changed."""
    made = printed(NOW)
    row = next(s for s in made["services"] if s["provider"] == service)
    for name, value in changes.items():
        place = row if name in row else row["pools"][0] if name in row["pools"][0] or name.startswith("rate") else (
            row["pools"][0]["windows"][0] if row["pools"][0]["windows"] else row["pools"][0]["spending"])
        place[name] = value
    return {a.limit: a for a in allowances.read(json.dumps(made).encode(), NOW)}


@pytest.mark.parametrize("changes,reason", [
    (dict(status="stale"), "stale"), (dict(status="error", pools=[]), "helper-error"),
    (dict(observed_at="2027-01-02T11:19:00+00:00"), "stale"), (dict(observed_at="2027-01-02T11:32:00+00:00"), "from-the-future"),
    (dict(observed_at="2027-01-02T11:29:00"), "no-time"), (dict(pools=[]), "missing"), (dict(id="other"), "missing"),
    (dict(used_percent=None), "bad-number"), (dict(used_percent=True), "bad-number"), (dict(used_percent=float("nan")), "bad-number"),
    (dict(used_percent=10.0), "inconsistent"), (dict(used_percent=109.0, remaining_percent=-9.0), "inconsistent"),
    (dict(duration_minutes=300), "inconsistent"), (dict(resets_at="2027-01-02T10:00:00+00:00"), "inconsistent"),
    (dict(resets_at=None), "no-renewal-time"), (dict(name="five_week"), "missing"),
])
def test_what_does_not_add_up_is_unknown(changes, reason):
    assert wrong("claude")["plan/week"].used == 9  # as it is, it is believed
    found = wrong("claude", **changes)
    assert (found["plan/week"].used, found["plan/week"].reason) == (None, reason)
    assert found["codex/week"].used == 3  # one service says nothing of another


def test_the_other_allowances():
    assert wrong("codex", rate_limit_reached_type="weekly")["codex/week"].blocked
    made = printed(NOW)
    del next(s for s in made["services"] if s["provider"] == "agy")["pools"][0]["windows"][1]
    found = {a.limit: a.reason for a in allowances.read(json.dumps(made).encode(), NOW)}
    assert found["agy/short"] == "missing" and "plan/short" not in found  # only Google always says it
    assert wrong("openrouter_account", balance=40.0)["openrouter/credit"].reason == "inconsistent"
    assert wrong("openrouter_key", limit=5.0, limit_remaining=1.5)["openrouter/credit"].left == Fraction(3, 2)
    assert wrong("openrouter_key", limit=5.0)["openrouter/credit"].reason == "bad-number"


# ------------------------------------------------------------ the credits


def books(home, **months):
    path = money._path(home, "openai")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({name.replace("_", "-")[1:]: {"api": {"usd": spent}, "subscription": {"usd": 0.0}, "open": held}
                                for name, (spent, held) in months.items()}))


def test_a_credit_is_read_from_the_books(home, monkeypatch):
    now = datetime(2027, 1, 20, 11, tzinfo=timezone.utc)
    books(home, _2027_01=(24.0, {"x": 6.0}))
    found = observe._credit(home, "openai", 0, now)
    assert (found.left, found.renews, found.basis) == (60, datetime(2027, 2, 1, tzinfo=timezone.utc), "calendar-month")
    # A renewal day counts once the usage database covers the time since it.
    assert observe._credit(home, "openai", 15, now) == found
    asked = []
    monkeypatch.setattr(observe, "_since", lambda home, account, start: asked.append(start) or Fraction(50))
    found = observe._credit(home, "openai", 15, now)
    assert (found.left, found.renews, found.basis) == (34, datetime(2027, 2, 15, tzinfo=timezone.utc), "renewal-day")
    assert asked == [date(2027, 1, 15)]
    # The night's first reading settles the way of counting for all of it.
    assert observe._credit(home, "openai", 15, now, "calendar-month").renews.month == 2
    assert observe._credit(home, "openai", 15, now, "calendar-month").renews.day == 1
    assert observe._credit(home, "openai", 15, now, "renewal-day") == found and asked[1:] == [date(2027, 1, 15)]
    # Counting from the renewal day goes on only while the books are whole; a part of the sum is never used.
    monkeypatch.setattr(observe, "_since", lambda *a: None)
    found = observe._credit(home, "openai", 15, now, "renewal-day")
    assert (found.left, found.reason, found.basis) == (None, "no-record", "renewal-day")
    money._path(home, "openai").write_text("broken")
    assert observe._credit(home, "openai", 0, now).reason == "no-record"


def test_a_booking_nobody_settled_counts_from_an_earlier_month_too(home, monkeypatch):
    now = datetime(2027, 2, 2, 11, tzinfo=timezone.utc)
    monkeypatch.setattr(observe, "_since", lambda *a, **kw: Fraction(0))
    assert observe._credit(home, "openai", 15, now).basis == "renewal-day"
    books(home, _2026_12=(0.0, {"older": 20.0}), _2027_01=(5.0, {"x": 60.0}))
    found = observe._credit(home, "openai", 15, now)
    assert (found.left, found.basis, found.renews.month) == (30, "calendar-month", 3)
    assert observe._credit(home, "openai", 15, now, "renewal-day").left == 30
    assert observe._credit(home, "openai", 0, now).left == 90  # by calendar months, as the real limit counts


def test_the_nights_first_basis_holds_and_is_recorded(home, monkeypatch):
    put(home, openai_renewal_day=15, refresh_secs=60)
    here, _now = at_minutes(monkeypatch)
    asked = []
    monkeypatch.setattr(observe, "_since", lambda *a: asked.append(1) or (None if len(asked) == 1 else Fraction(1)))
    with observe.night(home, NIGHT):
        ask(home, "a", BOTH[1:])
        here[0] = 2
        ask(home, "b", BOTH[1:])
    assert asked == [1]  # by the calendar month from then on, though the books would now do
    assert set(table(home, "basis FROM amounts")) == {("calendar-month",)}
    budgets = [json.loads(i)["budgets"]["openai/credit"] for i, in table(home, "inputs FROM requests")]
    assert [b["basis"] for b in budgets] == ["calendar-month"] * 2 and not any(b["closed"] for b in budgets)


def test_books_that_stop_being_whole_during_the_night_stop_the_credit(home, monkeypatch):
    put(home, openai_renewal_day=15, refresh_secs=60)
    here, _now = at_minutes(monkeypatch)
    whole = [True]
    monkeypatch.setattr(observe, "_since", lambda *a: Fraction(1) if whole[0] else None)
    monkeypatch.setattr(observe, "_launch", read_at_once)
    with observe.night(home, NIGHT):
        ask(home, "0", BOTH[1:])
        for minute, whole[0] in ((2, False), (4, True)):
            here[0] = minute
            ask(home, f"{minute} looks again", BOTH[1:])
            ask(home, str(minute), BOTH[1:])  # and the next one goes by what was found
    budgets = [json.loads(i)["budgets"]["openai/credit"] for i, in
               table(home, "inputs FROM requests WHERE request NOT LIKE '%again' ORDER BY id")]
    assert [(b["basis"], b["closed"]) for b in budgets] == [("renewal-day", None), ("renewal-day", "no-record"), ("renewal-day", None)]


def test_what_was_charged_since_a_day(home, wire, monkeypatch):
    wire[0].extend([OK, OK])
    cost = sum(Fraction(str(ask_one(home).estimated_usd)) for _ in range(2))
    usage_db.drain(home)
    today = datetime.now(timezone.utc).date()
    since = lambda day=today, account="openai": observe._spent(home, account, day)  # noqa: E731

    def change(*sql):
        with closing(sqlite3.connect(usage_db.path(home))) as db, db:
            db.execute(*sql)

    assert since() is None  # the list of routes began only now
    change("UPDATE schema_history SET applied_at = '2026-01-01T00:00:00.000Z' WHERE version = 1")
    assert since() is None
    change("UPDATE schema_history SET applied_at = '2026-01-01T00:00:00.000Z'")
    assert float(since()) == pytest.approx(float(cost)) and cost > 0
    assert since(today + timedelta(days=1)) == 0 == since(account="gemini")
    assert since(date(2025, 12, 1)) is None
    with monkeypatch.context() as one:
        one.setattr(usage_db, "waiting", lambda home: ["a file"])
        assert since() is None
    change("UPDATE call_models SET estimated_usd = NULL WHERE call_id = (SELECT min(call_id) FROM call_models)")
    assert since() is None
    change("UPDATE call_models SET estimated_usd = 1")
    assert since() == 2
    change("INSERT INTO gaps (id, last_at, noticed_at, reason) VALUES ('g', ?, ?, 'damaged-file')", (usage_db.stamp(),) * 2)
    assert since() is None


def test_how_a_credit_is_paced(home):
    put(home, openai_pace="fixed", openai_nightly_usd=0.75, openrouter_nightly_usd=1)
    router = [Route("openrouter", "some/model", usd=0.5)]
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        for request in "abc":
            ask(home, request, BOTH[1:])
            ask(home, "r" + request, router)
        ask(home, "unpriced", [Route("openai", OPEN)])
    chosen = dict(table(home, "request, chosen FROM requests"))
    assert chosen == {"a": "openai", "b": None, "c": None, "ra": "openrouter", "rb": "openrouter", "rc": None, "unpriced": None}


# --------------------------------------------------- it can do nothing else


def everything(home):
    """Every file of the ledger and the cache but the record itself."""
    roots = (home, money._host_cache(home))
    return {p: p.read_bytes() for root in roots for p in sorted(root.rglob("*"))
            if p.is_file() and not p.name.startswith("share.sqlite3")}


def test_it_books_nothing_and_counts_nothing(home, wire, monkeypatch):
    wire[0].append(OK)
    ask_one(home)  # so that there are books to change
    usage_db.drain(home)
    before = everything(home)
    assert money._path(home, "openai") in before
    for where, name in ((money, "reserve"), (money, "settle"), (money, "release"), (money, "_changing"), (usage, "limit"), (usage_db, "save")):
        monkeypatch.setattr(where, name, lambda *a, _n=name, **kw: pytest.fail(_n))
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        for n in range(4):
            ask(home, str(n))
        ask(home, "0", None, answered="openai")
    assert table(home, "count(*) FROM requests") == [(4,)] and lost(home) == 0
    assert everything(home) == before


@pytest.mark.parametrize("state", ["off", "observe", "broken"])
def test_the_same_account_answers_whatever_is_recorded(home, wire, monkeypatch, state):
    queue, seen, _waits = wire
    session = Sessions(home, monkeypatch, said())
    doc = json.loads((home / "config.yaml").read_text())
    # Under the share-out nothing would ever go to OpenAI, which is first in the order.
    doc["accounts"].update(share_mode="off" if state == "off" else "observe", share_openai_pace="fixed")
    (home / "config.yaml").write_text(json.dumps(doc))
    if state == "broken":
        monkeypatch.setattr(observe, "_record", lambda *a, **kw: 1 / 0)
    queue.extend([OK, BUSY, BUSY])
    with observe.night(home, NIGHT):
        if state == "observe":
            say(home, printed(), phase="start")
        answers = [ask_one(home) for _ in range(2)]  # the real call path, which tells the record by itself
    assert [a.account for a in answers] == ["openai", "plan"] and seen == [OPEN] * 3 and len(session.specs) == 1
    assert [r[0] for r in rows(home, "account FROM call_routes WHERE result = 'answered' ORDER BY at")] == ["openai", "plan"]
    if state == "observe":
        assert table(home, "chosen, answered FROM requests ORDER BY id") == [("plan", "openai"), ("plan", "plan")]
    else:
        assert not observe._path(home).exists()


def boom(*a, **kw):
    raise RuntimeError("no")


@pytest.mark.parametrize("breaks", ["routes", "settings", "sqlite", "launch", "books", "arithmetic", "folder", "damaged"])
def test_it_never_raises_into_the_caller(home, monkeypatch, breaks):
    put(home, reader="/nowhere/helper")
    done = []
    path = observe._path(home)
    if breaks in ("folder", "damaged"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir() if breaks == "folder" else path.write_bytes(b"not a database, but long enough to be taken for one" * 40)
    if breaks not in ("routes", "arithmetic", "folder", "damaged"):
        where, name = {"settings": (settings, "resolve_setting"), "sqlite": (sqlite3, "connect"),
                       "launch": (observe.procs, "spawn_detached"), "books": (money, "_read")}[breaks]
        monkeypatch.setattr(where, name, boom)
    if breaks != "launch":  # a process left over from one case would write into the next one's folder
        monkeypatch.setattr(observe, "_launch", lambda *a: None)
    if breaks == "arithmetic":
        monkeypatch.setattr(observe.share, "place", boom)
    with observe.night(home, NIGHT):
        observe._open = observe._open or observe._Night(home, NIGHT)  # also when the night could not begin
        assert observe.block(home, job="occasions", step="occasions.read", request="a",
                             routes=boom if breaks == "routes" else lambda: BOTH) is None
        done.append(observe.block(home, job="occasions", step="occasions.read", request="a", answered="plan"))
    assert done == [None]
    if breaks == "damaged":  # put aside; the next use began a new record
        assert path.with_name(path.name + ".damaged").exists() and path.read_bytes().startswith(b"SQLite format 3")
    elif breaks == "launch":
        assert table(home, "reason FROM readings")[0] == ("could-not-start",) and lost(home) == 0
    elif breaks in ("routes", "arithmetic"):
        assert (table(home, "lost FROM nights"), observe._lost) == ([(2,)], 0)  # the record owns up to what it lacks
    else:
        assert observe._lost


def test_what_a_job_raises_passes_through_and_the_night_still_ends(home):
    put(home)
    with pytest.raises(KeyError), observe.night(home, NIGHT):
        raise KeyError("the job's own")
    assert table(home, "ended_at IS NOT NULL FROM nights") == [(1,)] and observe._open is None


def test_outside_a_night_or_switched_off_nothing_is_even_worked_out(home):
    put(home)
    observe.block(home, job="occasions", step="occasions.read", request="a", routes=boom)
    put(home, mode="off")
    with observe.night(home, NIGHT):
        observe.block(home, job="occasions", step="occasions.read", request="a", routes=boom)
    assert lost(home) == 0 and not observe._path(home).exists()
    put(home)
    with observe.night(home, NIGHT):
        put(home, mode="off")  # holds at once
        observe.block(home, job="occasions", step="occasions.read", request="a", routes=boom)
    assert lost(home) == 0 and table(home, "count(*) FROM requests") == [(0,)]
    assert table(home, "phase FROM readings") == [("start",)] and table(home, "ended_at FROM nights") == [(None,)]


# ------------------------------------------------------------- the settings


def write(home, text):
    (home / "config.yaml").write_text("accounts:\n" + text, encoding="utf-8")


@pytest.mark.parametrize("text,what", [
    ("  share_mode: false", "mode"), ("  share_mode: ''", "mode"), ("  share_mode: obsrve", "mode"), ("  share_mode:", "mode"),
    ("  share_block_requests: 0", "block_requests"), ("  share_refresh_secs: soon", "refresh_secs"),
    ("  share_mode: [", "block_requests, mode, refresh_secs"),
])
def test_a_mistake_in_what_the_record_hangs_on_switches_it_off_and_says_so(home, text, what, capfd):
    write(home, text)
    with observe.night(home, NIGHT):
        observe.block(home, job="occasions", step="occasions.read", request="a", routes=boom)
    assert table(home, "off FROM nights") == [(f"unusable setting: {what}",)]
    assert table(home, "count(*) FROM readings") == [(0,)] and lost(home) == 0
    assert "obsrve" not in capfd.readouterr().err
    row = settings.setting_row(home, settings.by_name(f"accounts.share_{what.split(', ')[0]}"))
    assert "nothing is written down" in row["note"] and row["value"] == ("off" if what == "mode" else None)
    put(home)  # corrected, the same night can begin
    with observe.night(home, NIGHT):
        ask(home, "a")
    assert table(home, "off FROM nights") == [(None,)] and table(home, "count(*) FROM requests") == [(1,)]


@pytest.mark.parametrize("text,out", [
    ("  share_plan_points: 101", {"plan"}), ("  share_plan_floor: '30'", {"plan"}), ("  share_openai_pace: fixd", {"openai"}),
    ("  share_openai_nightly_usd: -1", {"openai"}), ("  share_openai_renewal_day: 32", {"openai"}),
    ("  share_fable_floor: true", set()),  # Fable's own, and this is another model
    ("  share_plan_points: 5", set()),
])
def test_a_mistake_in_an_accounts_own_number_leaves_that_account_out(home, text, out):
    write(home, text)
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        ask(home, "a")
    left_out = json.loads(table(home, "sums FROM requests")[0][0])["refused"]
    assert left_out == dict.fromkeys(out, "bad-setting")
    name = text.split(":")[0].strip()
    note = settings.setting_row(home, settings.by_name(f"accounts.{name}"))["note"]
    assert (note is None) == (text == "  share_plan_points: 5") and (note is None or "no work until it is corrected" in note)


def test_a_mistake_in_the_programs_path_runs_nothing(home, monkeypatch):
    monkeypatch.setattr(observe, "_launch", lambda home, reading, *wait: pytest.fail("run") if reading else None)
    write(home, "  share_reader: helper")
    with observe.night(home, NIGHT):
        pass
    assert set(table(home, "status, reason FROM readings")) == {("missing", "bad-setting")} and lost(home) == 0


def test_the_settings():
    mine = {s.name.removeprefix("accounts.share_"): s for s in settings.REGISTRY if s.name.startswith("accounts.share_")}
    assert len(mine) == 22 and all(s.tier == "C" and s.env_var is None and not s.override_channel for s in mine.values())
    assert {n: s.default for n, s in mine.items() if s.default} == {
        "mode": "observe", "block_requests": 1, "refresh_secs": 300, "anthropic_pace": "even", "openai_pace": "even",
        "gemini_pace": "even", **{f"{who}_points": 5.0 for who in ("plan", "codex", "agy", "fable")},
        **{f"{who}_floor": 30.0 for who in ("plan", "codex", "agy", "fable")}}
    assert mine["reader"].accepts("/opt/helper") and not mine["reader"].accepts("helper") and not mine["reader"].accepts("~/helper")
