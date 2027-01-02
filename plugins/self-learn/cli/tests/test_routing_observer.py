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


def table(home, sql, *args):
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


def say(home, text, **changes):
    """Another reading, as if the helper had printed *text* and the clock moved on."""
    with observe._record(home) as db:
        phase = changes.pop("phase", "refresh")
        number = db.execute("INSERT INTO readings (work_date, phase, asked_at, done_at, status) VALUES (?, ?, ?, ?, 'read')",
                            (NIGHT, phase, observe._stamp(observe._now()), observe._stamp(observe._now()))).lastrowid
        observe._keep(db, number, allowances.read(json.dumps(text).encode(), observe._now()))


def ask(home, request, routes=BOTH, **more):
    assert observe.block(home, job="occasions", step=more.pop("step", "occasions.read"), request=request,
                         routes=None if routes is None else lambda: routes, **more) is None


# ------------------------------------------------------------ a whole night


def test_a_night_with_a_real_program_in_a_process_of_its_own(home, tmp_path, monkeypatch):
    for name in (*keys.NAMES, "OPENROUTER_API_KEY", "SOME_TOKEN"):
        monkeypatch.setenv(name, "not-a-key")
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
    until(lambda: table(home, "1 FROM readings WHERE phase = 'end' AND status = 'read'"))
    assert table(home, "ended_at IS NOT NULL, lost FROM nights") == [(1, 0)]
    assert dict(table(home, "limit_name, coalesce(used, left_usd) FROM amounts WHERE reading = 1")) == {
        "plan/week": "9", "codex/week": "3", "agy/week": "0", "agy/short": "0", "openrouter/credit": "171/4",
        "anthropic-key/credit": "200", "openai/credit": "90", "gemini/credit": "10"}
    (one, two) = table(home, "request, answered, uncalibrated, chosen, deal, inputs FROM requests ORDER BY id")
    assert json.loads(one[4])["refused"] == {"plan": "no-reading"} and one[3] == "openai" and one[1] is None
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
        ask(home, "d", only)
    with observe.night(home, "2027-01-03"):
        with observe._record(home) as db:
            db.execute("UPDATE readings SET work_date = '2027-01-03' WHERE phase = 'start'")
        ask(home, "e", only)
    assert table(home, "chosen FROM requests WHERE request IN ('d', 'e') ORDER BY id") == [(None,), ("plan",)]


def test_only_the_reading_at_the_start_opens_a_subscription(home, monkeypatch):
    put(home)
    now = datetime.now(timezone.utc)
    with observe.night(home, NIGHT):
        say(home, printed())
        ask(home, "late", BOTH[:1])
        say(home, printed(), phase="start")
        ask(home, "opened", BOTH[:1])
        monkeypatch.setattr(observe, "_now", lambda: now + timedelta(minutes=11))
        ask(home, "old", BOTH[:1])
    said_of = dict(table(home, "request, json_extract(deal, '$.refused.plan') FROM requests"))
    assert said_of == {"late": "no-reading", "opened": None, "old": "stale"}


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


def test_a_finished_night_is_dealt_again(home, capsys):
    put(home, plan_points=0.1)
    with observe.night(home, NIGHT):
        say(home, printed(), phase="start")
        for n in range(6):
            ask(home, str(n), answered="plan")
    recorded = [c for c, in table(home, "chosen FROM requests ORDER BY id")]
    assert observe.main(["again", "--home", str(home)]) == 0
    (same,) = json.loads(capsys.readouterr().out)
    assert same["again"] == same["recorded"] and sum(same["again"].values()) == 6 and same["answered"] == {"plan": 6}
    assert 0 < recorded.count("plan") <= 2
    before = observe._path(home).read_bytes()
    assert observe.main(["again", "--home", str(home), "--points", "plan=0.001", "--cost", "openai=100"]) == 0
    (other,) = json.loads(capsys.readouterr().out)
    assert other["again"] == {"plan": 6} and other["left_out"]["openai"] == {"too-large": 6}
    assert other["recorded"] == same["recorded"] and observe._path(home).read_bytes() == before


# ------------------------------------------------- a program that goes wrong


@pytest.mark.parametrize("body,reason", [
    ("(here / 'pid').write_text(str(os.getpid())); time.sleep(300)", "time-limit"),
    ("print('Usage: 9%')", "not-json"),
    ("print(json.dumps({'status': 'error', 'services': []}))", "unknown-shape"),
    ("print('x' * 3_000_000)", "too-much-output"),
    (None, "could-not-start"),
])
def test_a_program_that_goes_wrong_is_a_gap_and_no_more(home, tmp_path, monkeypatch, body, reason):
    path = program(tmp_path, body) if body else str(tmp_path / "absent")
    put(home, reader=path)
    monkeypatch.setattr(observe, "_launch", lambda *a: None)
    monkeypatch.setattr(allowances, "HELPER_SECS", 2.0)
    with observe.night(home, NIGHT):
        observe._read(home, 1)
        ask(home, "a")
    assert table(home, "status, reason FROM readings WHERE id = 1") == [("missing", reason)]
    assert table(home, "chosen, json_extract(deal, '$.refused.plan') FROM requests") == [("openai", "no-reading")]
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


def test_a_credit_is_read_from_the_books(home, monkeypatch):
    now = datetime(2027, 1, 20, 11, tzinfo=timezone.utc)
    path = money._path(home, "openai")
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"api": {"usd": 24.0}, "subscription": {"usd": 0.0}, "open": {"x": 6.0}}
    path.write_text(json.dumps({"2027-01": row}))
    found = observe._credit(home, "openai", 0, now)
    assert (found.left, found.renews) == (60, datetime(2027, 2, 1, tzinfo=timezone.utc))
    # A renewal day counts once the usage database covers the time since it.
    assert observe._credit(home, "openai", 15, now) == found
    monkeypatch.setattr(observe, "_since", lambda home, account, start: Fraction(50) if start == date(2027, 1, 15) else None)
    found = observe._credit(home, "openai", 15, now)
    assert (found.left, found.renews) == (34, datetime(2027, 2, 15, tzinfo=timezone.utc))
    path.write_text("broken")
    assert observe._credit(home, "openai", 0, now).reason == "no-record"


def test_what_was_charged_since_a_day(home, wire):
    wire[0].extend([OK, OK])
    cost = sum(Fraction(str(ask_one(home).estimated_usd)) for _ in range(2))
    usage_db.drain(home)
    today = datetime.now(timezone.utc).date()
    with closing(sqlite3.connect(usage_db.path(home))) as db, db:
        db.execute("UPDATE schema_history SET applied_at = '2026-01-01T00:00:00.000Z'")
    assert float(observe._since(home, "openai", today)) == pytest.approx(float(cost)) and cost > 0
    assert observe._since(home, "openai", today + timedelta(days=1)) == 0 == observe._since(home, "gemini", today)
    assert observe._since(home, "openai", date(2025, 12, 1)) is None  # before there were any records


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


def watched(home, tag):
    """One real call with the observer around it, as the call path will use it."""
    put_in = lambda **more: observe.block(home, job="occasions", step="occasions.read", request=tag.request, **more)  # noqa: E731
    put_in(routes=lambda: [Route("plan", "sonnet"), Route("openai", OPEN, usd=prices.worst(OPEN, 20))])
    answer = ask_one(home, tag=tag)
    put_in(answered=answer.account)
    return answer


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
        answers = [watched(home, usage.Tag("occasions.read")) for _ in range(2)]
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
    else:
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


# ------------------------------------------------------------- the settings


def test_the_settings():
    mine = {s.name.removeprefix("accounts.share_"): s for s in settings.REGISTRY if s.name.startswith("accounts.share_")}
    assert len(mine) == 22 and all(s.tier == "C" and s.env_var is None and not s.override_channel for s in mine.values())
    assert {n: s.default for n, s in mine.items() if s.default} == {
        "mode": "observe", "block_requests": 1, "refresh_secs": 300, "anthropic_pace": "even", "openai_pace": "even",
        "gemini_pace": "even", **{f"{who}_points": 5.0 for who in ("plan", "codex", "agy", "fable")},
        **{f"{who}_floor": 30.0 for who in ("plan", "codex", "agy", "fable")}}
    assert mine["reader"].accepts("/opt/helper") and not mine["reader"].accepts("helper") and not mine["reader"].accepts("~/helper")
