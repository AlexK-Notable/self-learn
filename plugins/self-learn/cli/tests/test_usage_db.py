"""S-291: the usage database's file, and what happens when it cannot be saved to."""

from __future__ import annotations

import json
import multiprocessing
import os
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone

import pytest
from support import git, make_home

from self_learn import cli, gitops, maintenance
from self_learn.usage import STEPS, db, report, schema, shape

NOW = "2026-12-26T03:37:24.123Z"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_held", [])
    monkeypatch.setattr(db, "_lost", {})
    monkeypatch.setattr(db, "_told", set())
    return make_home(tmp_path)


def hexid() -> str:
    return uuid.uuid4().hex


def run_row(**more):
    return "runs", {"id": hexid(), "job": "ask", "started_by": "person", "work_date": "2026-12-26", "started_at": NOW, **more}


def call_row(run, **more):
    return "calls", {"id": hexid(), "run_id": run[1]["id"], "job": run[1]["job"], "step": "ask.answer", "kind": "session",
                     "request_id": hexid(), "attempt": 1, "payer": "plan", "started_at": NOW, "resumed": False, **more}


def rows(home, table, columns="*"):
    with closing(db.read_only(home)) as base:
        return base.execute(f"SELECT {columns} FROM {table}").fetchall()


def waiting(home):
    return sorted((db.folder(home) / "waiting").glob("*.json"))


# ------------------------------------------------------------- the file


def test_the_first_save_makes_the_file_and_git_never_sees_it(home):
    assert db.takes_part(home) and not db.path(home).exists()
    run = run_row()
    db.save(home, [run, call_row(run)])
    assert rows(home, "calls", "step, payer, ended_at") == [("ask.answer", "plan", None)]
    assert {s for s, in rows(home, "steps", "step")} == set(STEPS)
    assert rows(home, "gaps") == []
    assert git(home, "status", "--porcelain").stdout == ""
    if os.name != "nt":
        assert db.folder(home).stat().st_mode & 0o077 == 0


def test_a_folder_that_is_no_ledger_stays_empty(tmp_path):
    db.save(tmp_path, [run_row()])
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("table, row", [
    ("calls", {"run_id": "f" * 32}),              # of no run
    ("calls", {"job": "steward"}),                # not its run's job
    ("calls", {"step": "steward.decide"}),        # a step its job does not have
    ("calls", {"cost_known": "complete"}),        # a known cost without the cost
    ("calls", {"ended_at": NOW}),                 # over, but not how
    ("calls", {"ending": "ok-ish"}),
])
def test_the_tables_refuse_a_row_that_contradicts_itself(home, table, row, capsys):
    good = run_row()
    db.save(home, [good, call_row(good)])
    kept = rows(home, "calls", "id")
    values = {**call_row(good)[1], **row}
    names = ", ".join(values)
    with closing(sqlite3.connect(db.path(home))) as base, pytest.raises(sqlite3.IntegrityError):
        base.execute("PRAGMA foreign_keys = ON")
        base.execute(f"INSERT INTO {table} ({names}) VALUES ({', '.join('?' * len(values))})", list(values.values()))
    assert rows(home, "calls", "id") == kept


def test_a_time_of_another_shape_is_refused(home):
    db.save(home, [run_row()])
    with closing(sqlite3.connect(db.path(home))) as base:
        for bad in ("2026-12-26", "2026-12-26T03:37:24Z", "2026-13-26T03:37:24.123Z", "yesterday"):
            with pytest.raises(sqlite3.IntegrityError):
                base.execute("UPDATE runs SET started_at = ?", (bad,))


# ---------------------------------------------------------- changing a row


def test_the_end_of_a_call_fills_its_row_and_keeps_what_belongs_to_it(home):
    run = run_row()
    call = call_row(run, model_asked="opus")
    window = {"id": hexid(), "call_id": call[1]["id"], "at": NOW, "plan_window": "five_hour", "status": "allowed"}
    model = {"call_id": call[1]["id"], "slot": 0, "model": "claude-opus-5-6", "role": "answer", "output_tokens": 5}
    db.save(home, [run, call])
    db.save(home, [call_row(run, **{**call[1], "ended_at": NOW, "ending": "answered", "model_asked": None}),
                   ("call_models", model), ("plan_windows", window)])
    db.save(home, [("usable", {"request_id": call[1]["request_id"], "attempt": 1, "usable": True})])
    assert rows(home, "calls", "ending, model_asked, usable") == [("answered", "opus", 1)]
    assert len(rows(home, "call_models")) == len(rows(home, "plan_windows")) == 1


def test_a_start_that_arrives_late_does_not_undo_the_end(home):
    run = run_row()
    call = call_row(run)
    db.save(home, [run, (call[0], {**call[1], "ended_at": NOW, "ending": "answered", "payer": "api-key"})])
    db.save(home, [run, call])
    assert rows(home, "calls", "ending, payer") == [("answered", "api-key")]


def test_a_call_and_its_models_are_saved_whole_or_not_at_all(home, capsys):
    run = run_row()
    db.save(home, [run])
    call = call_row(run)
    db.save(home, [call, ("call_models", {"call_id": call[1]["id"], "slot": 0, "role": None})])
    assert rows(home, "calls") == [] and waiting(home) == []
    db.save(home, [run_row()])
    assert rows(home, "gaps", "reason, runs_lost, calls_lost, other_lost") == [("not-saved", 0, 1, 1)]


def test_the_same_request_sent_twice_uncounted_becomes_a_second_attempt(home):
    run = run_row()
    first, second = call_row(run), call_row(run)
    second[1]["request_id"] = first[1]["request_id"]
    for ended in ({}, {"ended_at": NOW, "ending": "failed"}):
        for table, row in (first, second):
            db.save(home, [(table, {**row, **ended})]) if ended else db.save(home, [run, (table, row)])
    assert sorted(rows(home, "calls", "attempt, ending")) == [(1, "failed"), (2, "failed")]


# --------------------------------------------------------- what is refused


SECRETS = ["The person said they are tired of this.", "/home/someone/private/notes.md", "someone@example.org",
           "sk-ant-" + "a1" * 20, "opus because the person asked", "C:\\Users\\someone", "x" * 200, "two\nlines"]
TEXTS = [(t, c) for t, columns in shape.RULES.items() for c in columns]


@pytest.mark.parametrize("table, column", TEXTS)
def test_no_column_takes_a_sentence_a_path_an_address_or_a_key(table, column):
    for words in SECRETS:
        kept, refused = shape.fitting(table, {column: words})
        assert kept[column] in (None, "unknown") and refused == [f"{table}.{column}"], words


def test_every_column_that_is_written_has_a_rule():
    with closing(sqlite3.connect(":memory:")) as base:
        for version in schema.VERSIONS:
            for statement in version:
                base.execute(statement)
        for table in db._KEYS:
            assert {c[1] for c in base.execute(f"PRAGMA table_info({table})")} == set(shape.RULES[table]), table


def test_a_value_left_out_is_counted_and_not_kept_anywhere(home, capfd):
    secret = SECRETS[0]
    run = run_row()
    db.save(home, [run, call_row(run, model_asked=secret, claude_session_id=secret)])
    db.save(home, [run, call_row(run, model_asked=secret)])
    assert rows(home, "calls", "model_asked, claude_session_id") == [(None, None)] * 2
    assert sorted(rows(home, "refused_values", "column_name, times")) == [
        ("calls.claude_session_id", 1), ("calls.model_asked", 2)]
    with _busy(home):
        db.save(home, [run, call_row(run, model_asked=secret)])
    for file in db.folder(home).rglob("*"):
        assert not file.is_file() or b"tired" not in file.read_bytes()
    out, err = capfd.readouterr()
    assert "tired" not in out + err


@pytest.mark.parametrize("name", ["opus", "claude-opus-5-6[1m]", "claude-haiku-5-5", "gemini-embedding-2",
                                  "us.anthropic.claude-sonnet-5-6-v1:0", "claude-3-5-haiku-20241022", "default"])
def test_the_name_of_a_model_is_kept(name):
    assert shape.fitting("calls", {"model_asked": name}) == ({"model_asked": name}, [])


# ------------------------------------------------- when it cannot be saved


def _busy(home):
    """The database locked by another connection, as by another program."""
    base = sqlite3.connect(db.path(home), isolation_level=None)
    base.execute("BEGIN IMMEDIATE")

    class Held:
        def __enter__(self):
            return base

        def __exit__(self, *_exc):
            base.close()

    return Held()


def test_a_row_that_meets_a_locked_file_waits_and_is_added_later(home, monkeypatch):
    monkeypatch.setattr(db, "DEADLINE_SECS", 0.3)
    db.save(home, [run_row()])
    late = run_row(started_by="host")
    with _busy(home):
        began = time.monotonic()
        db.save(home, [late])
        assert time.monotonic() - began < 2
        assert len(waiting(home)) == 1 and len(rows(home, "runs")) == 1
    db.save(home, [run_row()])
    assert waiting(home) == [] and rows(home, "gaps") == []
    assert ("host",) in rows(home, "runs", "started_by") and len(rows(home, "runs")) == 3


def test_a_waiting_file_that_makes_no_sense_is_noted_and_does_not_block(home):
    db.save(home, [run_row()])
    place = db.folder(home) / "waiting"
    place.mkdir(exist_ok=True)
    names = [f"{time.time_ns() - 10**9 + n:020d}-{n:08x}.json" for n in range(3)]
    (place / names[0]).write_text("{half", encoding="utf-8")
    (place / names[1]).write_text(json.dumps({"version": 1, "rows": [("nothing", {"id": 1})]}), encoding="utf-8")
    (place / names[2]).write_text(json.dumps({"version": 1, "rows": [run_row()]}), encoding="utf-8")
    db.save(home, [run_row()])
    assert waiting(home) == [] and len(list(place.glob("*.unusable"))) == 2
    assert len(rows(home, "runs")) == 3 and rows(home, "gaps", "reason") == [("refused-row",)] * 2


def test_what_can_be_kept_nowhere_is_counted(home, monkeypatch, capsys):
    db.save(home, [run_row()])
    full = OSError(28, "No space left on device")
    with monkeypatch.context() as m:
        m.setattr(db, "_save", lambda *_a, **_k: (_ for _ in ()).throw(sqlite3.OperationalError("database or disk is full")))
        m.setattr(db.fsops, "private_write", lambda *_a, **_k: (_ for _ in ()).throw(full))
        run = run_row()
        db.save(home, [run])
        db.save(home, [run, call_row(run)])
    err = capsys.readouterr().err
    assert err.count("neither saved nor kept") == 1 and str(home) not in err
    db.save(home, [run_row()])
    assert rows(home, "gaps", "reason, runs_lost, calls_lost") == [("not-saved", 2, 1)]


def test_a_folder_that_cannot_be_written_never_fails_the_job(home, capsys):
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("folder permissions do not bind here")
    home.chmod(0o500)
    try:
        db.save(home, [run_row()])
    finally:
        home.chmod(0o700)
    assert "usage record" in capsys.readouterr().err and not db.folder(home).exists()


def test_while_the_ledger_is_locked_here_rows_are_kept_for_the_next_save(home):
    first = run_row()
    with gitops.commit_lock(home):
        db.save(home, [first])
        assert not db.path(home).exists()
    db.save(home, [run_row()])
    assert (first[1]["id"],) in rows(home, "runs", "id") and len(rows(home, "runs")) == 2


def test_the_last_rows_kept_back_are_saved_when_the_process_ends(home):
    db._held.append((home, [run_row()]))
    db._last_chance()
    assert len(rows(home, "runs")) == 1


# -------------------------------------------------- damaged, gone or newer


def test_a_file_that_vanished_is_begun_again_and_the_loss_is_noted(home):
    db.save(home, [run_row()])
    db.path(home).unlink()
    db.save(home, [run_row()])
    assert len(rows(home, "runs")) == 1
    assert rows(home, "gaps", "reason, runs_lost, first_at") == [("missing-file", None, None)]


def test_a_damaged_file_is_kept_aside_and_a_new_one_is_begun(home, capsys):
    db.save(home, [run_row()])
    db.path(home).write_bytes(b"this is no database at all" * 400)
    db.save(home, [run_row()])
    db.snapshot(home)
    assert len(rows(home, "runs")) == 1 and rows(home, "gaps", "reason") == [("damaged-file",)]
    aside, = db.folder(home).glob("usage.damaged-*.sqlite3")
    assert aside.read_bytes().startswith(b"this is no database")


def test_a_file_that_is_only_locked_is_not_taken_for_damaged(home, monkeypatch):
    monkeypatch.setattr(db, "DEADLINE_SECS", 0.2)
    db.save(home, [run_row()])
    with _busy(home):
        db.save(home, [run_row()])
    assert list(db.folder(home).glob("usage.damaged-*")) == []


def test_a_file_of_a_newer_version_is_left_alone(home):
    db.save(home, [run_row()])
    with closing(sqlite3.connect(db.path(home))) as base:
        base.execute(f"PRAGMA user_version = {schema.VERSION + 1}")
    before = db.path(home).read_bytes()
    db.save(home, [run_row()])
    assert db.path(home).read_bytes() == before and len(waiting(home)) == 1


# ------------------------------------------------------- a new version

THIRD = ("ALTER TABLE runs ADD COLUMN note INTEGER", "CREATE TABLE extra (id INTEGER PRIMARY KEY) STRICT",
          "UPDATE runs SET note = 1")


@pytest.mark.parametrize("broken", range(len(THIRD)))
def test_a_new_version_that_fails_at_any_statement_leaves_the_old_file(home, monkeypatch, broken):
    db.save(home, [run_row()])
    with closing(db.read_only(home)) as base:
        before = list(base.iterdump())
    bad = [*THIRD[:broken], "UPDATE nothing SET at = all"]
    with monkeypatch.context() as m:
        m.setattr(schema, "VERSIONS", (*schema.VERSIONS, tuple(bad)))
        m.setattr(schema, "VERSION", 3)
        db.save(home, [run_row()])
    with closing(db.read_only(home)) as base:
        assert list(base.iterdump()) == before
        assert base.execute("PRAGMA user_version").fetchone() == (2,)
    assert len(waiting(home)) == 1
    monkeypatch.setattr(schema, "VERSIONS", (*schema.VERSIONS, THIRD))
    monkeypatch.setattr(schema, "VERSION", 3)
    db.save(home, [run_row()])
    assert len(rows(home, "runs", "note")) == 3 and waiting(home) == []
    assert [v for v, _at in rows(home, "schema_history")] == [1, 2, 3]
    with closing(sqlite3.connect(db.folder(home) / "usage.before-v3.sqlite3")) as copy:
        assert copy.execute("PRAGMA user_version").fetchone() == (2,)
        assert copy.execute("SELECT count(*) FROM runs").fetchone() == (1,)


def _many(home, start, count):
    start.wait()
    for _ in range(count):
        db.save(home, [run_row()])


def _many_at_v3(home, start, count):
    schema.VERSIONS, schema.VERSION = (*schema.VERSIONS, THIRD), 3
    _many(home, start, count)


def _together(target, home, processes, count):
    context = multiprocessing.get_context("spawn")
    start = context.Event()
    workers = [context.Process(target=target, args=(home, start, count)) for _ in range(processes)]
    for worker in workers:
        worker.start()
    start.set()
    for worker in workers:
        worker.join(60)
    assert [w.exitcode for w in workers] == [0] * processes


def test_several_processes_make_the_file_and_save_at_once_without_losing_a_row(home):
    _together(_many, home, 3, 15)
    db.save(home, [run_row()])
    assert len(rows(home, "runs")) == 46 and rows(home, "gaps") == [] and waiting(home) == []


def test_two_processes_bring_the_file_to_a_new_version_at_once(home):
    db.save(home, [run_row()])
    _together(_many_at_v3, home, 2, 5)
    assert [v for v, _at in rows(home, "schema_history")] == [1, 2, 3]
    assert len(rows(home, "runs", "note")) + sum(len(json.loads(f.read_text())["rows"]) for f in waiting(home)) == 11


# -------------------------------------------------------------- the copy


def test_the_daily_copy_is_whole_even_while_a_save_is_half_done(home):
    assert db.snapshot(home) is False
    db.save(home, [run_row()])
    with _busy(home) as base:
        base.execute("UPDATE runs SET pid = 7")
        assert db.snapshot(home) is True
    with closing(sqlite3.connect(db.folder(home) / "usage.snapshot.sqlite3")) as copy:
        assert copy.execute("SELECT count(*), max(pid) FROM runs").fetchone() == (1, None)
        assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert list(db.folder(home).glob("*.part")) == []


def test_a_copy_that_fails_leaves_yesterdays(home, monkeypatch):
    db.save(home, [run_row()])
    db.snapshot(home)
    copy = db.folder(home) / "usage.snapshot.sqlite3"
    before = copy.read_bytes()
    db.path(home).write_bytes(b"this is no database at all" * 400)
    monkeypatch.setattr(db, "_set_aside", lambda _home: (_ for _ in ()).throw(PermissionError("no")))
    with pytest.raises(PermissionError):
        db.snapshot(home)
    assert copy.read_bytes() == before


def test_the_copy_of_a_file_that_was_damaged_since_is_kept(home):
    db.save(home, [run_row(), run_row()])
    db.snapshot(home)
    db.path(home).write_bytes(b"this is no database at all" * 400)
    db.snapshot(home)
    kept, = db.folder(home).glob("usage.snapshot.before-*.sqlite3")
    with closing(sqlite3.connect(kept)) as base:
        assert base.execute("SELECT count(*) FROM runs").fetchone() == (2,)


# ------------------------------------------------------------- the status


def journal(home, *rows):
    from self_learn import serve
    from self_learn.primitives import names

    place = names.home_cache_for(names.cache_root(), home)
    place.mkdir(parents=True, exist_ok=True)
    (place / serve.SERVE_JOURNAL_FILENAME).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_the_doctor_names_a_job_that_left_no_row(home, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    assert [r[0] for r in report.doctor_rows(home)] == ["OK"]
    at = time.time() + 1
    db.save(home, [run_row(job="steward", started_by="host", started_at=db.stamp(datetime.fromtimestamp(at, timezone.utc)))])
    done = {"status": "job-finished", "ok": True}
    journal(home, {**done, "job": "steward", "started_at": at}, {**done, "job": "titles", "started_at": at},
            {**done, "job": "titles", "started_at": at - 3600})  # before there was a database
    assert report.status(home)["not_recorded"] == {"titles": 1}
    assert [(v, "titles ran 1 times" in d) for v, _n, d in report.doctor_rows(home)] == [("OK", False), ("WARN", True)]


def test_the_status_counts_what_is_there_and_what_is_not(home, monkeypatch, capsys):
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    assert cli.main(["usage", "status"]) == 0 and "nothing has been recorded" in capsys.readouterr().out
    assert not db.folder(home).exists()
    run = run_row()
    db.save(home, [run, call_row(run, model_asked="a sentence"), call_row(run, payer="who knows")])
    db.path(home).with_name("waiting").mkdir(exist_ok=True)
    assert cli.main(["usage", "status", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["jobs"]["ask"]["calls"] == 2 and found["unnamed"] == 1
    assert found["left_out"] == {"calls.model_asked": 1, "calls.payer": 1}
    assert cli.main(["doctor", "usage"]) == 0
    said = capsys.readouterr().out
    assert "left out in the last week, of: calls.model_asked (1 in all, last on 2" in said and ", calls.payer (1 in all" in said
    with closing(sqlite3.connect(db.path(home))) as base, base:  # more than a week ago: no longer a warning
        base.execute("UPDATE refused_values SET last_at = '2020-01-01T00:00:00.000Z'")
    assert cli.main(["doctor", "usage"]) == 0 and "left out" not in capsys.readouterr().out
    assert cli.main(["usage", "status", "--json"]) == 0 and json.loads(capsys.readouterr().out)["left_out"]["calls.payer"] == 1
    db.path(home).write_bytes(b"no database" * 500)
    assert cli.main(["usage", "status"]) == 1


def test_the_daily_maintenance_makes_the_copy_and_survives_its_failure(home, tmp_path, monkeypatch, capsys):
    db.save(home, [run_row()])
    maintenance.run(home, tmp_path / "cache")
    assert (db.folder(home) / "usage.snapshot.sqlite3").exists()
    monkeypatch.setattr(db, "snapshot", lambda _home: (_ for _ in ()).throw(sqlite3.OperationalError("private words")))
    assert maintenance.run(home, tmp_path / "cache").status in ("idle", "ran")
    err = capsys.readouterr().err
    assert "could not copy the usage database" in err and "private" not in err


def test_the_daily_maintenance_looks_for_missing_estimates_before_the_copy_and_survives_that_too(home, tmp_path, monkeypatch, capsys):
    from self_learn.usage import imports

    db.save(home, [run_row()])
    seen = []
    monkeypatch.setattr(imports, "estimate_again", lambda where: seen.append((where, (db.folder(home) / "usage.snapshot.sqlite3").exists())))
    maintenance.run(home, tmp_path / "cache")
    assert seen == [(home, False)] and (db.folder(home) / "usage.snapshot.sqlite3").exists()
    monkeypatch.setattr(imports, "estimate_again", lambda _home: (_ for _ in ()).throw(sqlite3.OperationalError("private words")))
    assert maintenance.run(home, tmp_path / "cache").status in ("idle", "ran")
    err = capsys.readouterr().err
    assert "could not look for missing estimates" in err and "private" not in err


def test_route_migration_preserves_every_table_and_both_waiting_formats(home, monkeypatch):
    first = run_row()
    call = call_row(first)
    before = {}
    older = run_row()
    with monkeypatch.context() as m:
        m.setattr(schema, "VERSION", 1)
        db.save(home, [first, call])
        db._wait(home, [older, call_row(older)])
        with closing(sqlite3.connect(db.path(home))) as base, base:
            base.execute("PRAGMA foreign_keys = ON")
            base.execute("INSERT INTO imports VALUES(1,'old',?,?,1,1,0,NULL)", (NOW, NOW))
            base.execute("INSERT INTO imported_sessions VALUES('session',1)")
            base.execute("INSERT INTO call_models(call_id,slot,role) VALUES(?,0,'answer')", (call[1]["id"],))
            base.execute("INSERT INTO limit_checks(id,run_id,limit_name,at,value_from,filled,reached) "
                         "SELECT 'check',?,limit_name,?,'default',0,0 FROM limits LIMIT 1", (first[1]["id"], NOW))
            base.execute("INSERT INTO plan_windows(id,call_id,at,status) VALUES('window',?,?,'allowed')", (call[1]["id"], NOW))
            base.execute("INSERT INTO period_totals(id,job,step,payer,period_start,period_end,import_id) "
                         "VALUES('total','ask','ask.answer','plan',?,?,1)", (NOW.replace("26T", "25T"), NOW))
            base.execute("INSERT INTO gaps(id,last_at,noticed_at,reason) VALUES('gap',?,?,'missing-file')", (NOW, NOW))
            base.execute("INSERT INTO taken_up VALUES('already-applied')")
            base.execute("INSERT INTO refused_values VALUES('old',1,?)", (NOW,))
            for table, in base.execute("SELECT name FROM sqlite_schema WHERE type='table'"):
                before[table] = set(base.execute(f"SELECT * FROM {table}"))
                assert before[table], table
    trial = run_row(job="trials")
    attempt = call_row(trial, step="occasions.judge", payer="openai")
    route = ("call_routes", dict(request_id=attempt[1]["request_id"], seq=1, run_id=trial[1]["id"],
                                 step="occasions.judge", at=NOW, account="openai", tier="standard",
                                 model="gpt-6.2-sol", result="answered", call_id=attempt[1]["id"]))
    db._wait(home, [trial, attempt, route])
    assert len(waiting(home)) == 2
    db.drain(home)
    assert not waiting(home)
    with closing(sqlite3.connect(db.folder(home) / "usage.before-v2.sqlite3")) as copy:
        for table, data in before.items():
            assert set(copy.execute(f"SELECT * FROM {table}")) == data
            if table != "taken_up":  # temporary receipts for waiting files are pruned on drain
                assert data <= set(rows(home, table)), table
    assert len(rows(home, "calls")) == 3
    assert rows(home, "call_routes", "call_id") == [(attempt[1]["id"],)]
