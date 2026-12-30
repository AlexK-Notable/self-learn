"""S-291: trouble with the usage record never reaches the work, and never loses or leaks a row in silence."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from support import make_behavior, make_home
from test_index import put
from test_usage_db import NOW, call_row, hexid, rows, run_row, waiting
from test_usage_record import SID, drive, embedder, every, reply, result, spec_of, vectors

from self_learn import ask, cli, gitops, invocation, lesson_title_job, miner, serve, steward, summarise, usage
from self_learn.index.store import LessonIndex
from self_learn.invocation_sdk import backend
from self_learn.primitives import locks
from self_learn.sdksession.fake import FakeSdkClient
from self_learn.usage import db, record, report, schema, shape

SECRET = "The person said they are tired of this."


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for name, empty in (("_held", []), ("_lost", {}), ("_told", set())):
        monkeypatch.setattr(db, name, empty)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    return home


@contextlib.contextmanager
def writer_busy(home):
    """Another process in the middle of a save."""
    lock = db.folder(home) / "usage.lock"
    with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=0):
        yield


def keep_waiting(home, name, content):
    place = db.folder(home) / "waiting"
    place.mkdir(parents=True, exist_ok=True)
    (place / name).write_text(content if isinstance(content, str) else json.dumps({"version": 1, "rows": content}), encoding="utf-8")
    return place / name


JUST_NOW = time.time_ns() - 10**9


def stamped(n):
    return f"{JUST_NOW + n:020d}-{n:08x}.json"


# ------------------------------------------------ 3 and 4: never in the way


def test_a_busy_file_does_not_hold_up_a_session(home, monkeypatch):
    db.save(home, [run_row()])
    with writer_busy(home), usage.run("ask", home=home) as run:
        began = time.monotonic()
        call = record.call(usage.Tag("ask.answer"), home)
        call.launch("opus", {})
        call.sent = True
        call.finish(SimpleNamespace(ok=True, failure=None, session_id=SID))
        assert time.monotonic() - began < 0.25
        assert waiting(home) and rows(home, "calls") == []
        run.status = "ok"
    db.save(home, [])
    assert rows(home, "calls", "ending") == [("answered",)] and waiting(home) == []


def test_no_git_process_is_started_to_record_a_call(home, monkeypatch):
    monkeypatch.setattr(gitops, "_git", lambda *_a, **_k: pytest.fail("a git process"))
    db.save(home, [run_row()])
    drive(monkeypatch, spec_of(home), reply(), result())
    assert len(rows(home, "calls")) == 1


def test_the_lock_is_recognised_as_the_ledger_itself_names_it(home, tmp_path):
    from support import git

    assert db._ledger_lock(home) == gitops.commit_lock_path(home)
    tree = tmp_path / "linked"
    git(home, "commit", "--allow-empty", "-qm", "x")
    git(home, "worktree", "add", "-q", str(tree))
    assert db._ledger_lock(tree) == gitops.commit_lock_path(tree) == gitops.commit_lock_path(home)


@pytest.mark.parametrize("broken", ["Call", "Run", "new_request", "payer", "_of"])
def test_a_broken_recorder_does_not_keep_a_session_from_running(home, monkeypatch, broken):
    def fails(*_a, **_k):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(record, broken, fails)
    assert drive(monkeypatch, spec_of(home), reply(), result()).ok
    assert embedder(vectors(3)).embed(["one"]) == [[1.0, 0.0]]


def test_the_client_is_closed_when_the_recorder_breaks_at_the_end(home, monkeypatch):
    client = FakeSdkClient(pid=None, messages=[reply(), result()])
    monkeypatch.setattr(record.Call, "over", lambda self: 1 / 0)
    assert drive(monkeypatch, spec_of(home), client=client).ok and client.disconnect_calls == 1


# ----------------------------------------------------- 2 and 15: the copy


def test_the_copy_gives_up_on_a_file_that_stays_busy(home, monkeypatch):
    db.save(home, [run_row()])
    db.snapshot(home)
    copy = db.folder(home) / "usage.snapshot.sqlite3"
    before = copy.read_bytes()
    monkeypatch.setattr(db, "COPY_SECS", 0.4)
    with closing(sqlite3.connect(db.path(home), isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        said: list[object] = []

        def attempt():  # beside the test, which must end even when this does not
            try:
                said.append(db.snapshot(home))
            except Exception as exc:  # noqa: BLE001
                said.append(exc)

        beside = threading.Thread(target=attempt, daemon=True)
        beside.start()
        beside.join(4)
        in_time = not beside.is_alive()
    beside.join(20)
    assert in_time and isinstance(said[0], Exception)
    assert copy.read_bytes() == before and list(db.folder(home).glob("*.part")) == []


def test_an_empty_file_does_not_replace_the_copy(home):
    db.save(home, [run_row()])
    db.snapshot(home)
    copy = db.folder(home) / "usage.snapshot.sqlite3"
    before = copy.read_bytes()
    db.path(home).write_bytes(b"")
    with pytest.raises(sqlite3.DatabaseError):
        db.snapshot(home)
    assert copy.read_bytes() == before


def test_a_history_that_was_lost_stays_in_a_copy_of_its_own(home):
    db.save(home, [run_row(), run_row()])
    db.snapshot(home)
    db.path(home).unlink()
    db.save(home, [run_row()])
    db.snapshot(home)
    db.save(home, [run_row()])
    db.snapshot(home)
    kept, = db.folder(home).glob("usage.snapshot.before-*.sqlite3")
    for file, count in ((kept, 2), (db.folder(home) / "usage.snapshot.sqlite3", 2)):
        with closing(sqlite3.connect(file)) as base:
            assert base.execute("SELECT count(*) FROM runs").fetchone() == (count,)


# ------------------------------------------------------ 5 and 26: commands


@pytest.mark.parametrize("command", [["doctor", "usage"], ["usage", "status"], ["usage", "import", "--dry-run"]])
def test_looking_at_the_record_starts_no_mining(home, monkeypatch, command):
    monkeypatch.setattr(miner, "maybe_kick", lambda *_a, **_k: pytest.fail("started the miner"))
    assert cli.main(command) == 0


def test_the_session_copies_are_asked_for_in_full(home, monkeypatch):
    monkeypatch.setattr(report, "bring_in", lambda *_a, **_k: pytest.fail("took the abbreviation"))
    for short in ("--s", "--session", "--dry"):
        assert cli.main(["usage", "import", short]) != 0


# ------------------------------------------- 19: rows kept back by the lock


def test_rows_kept_back_are_saved_when_the_lock_is_released(home):
    db.save(home, [run_row()])
    with gitops.commit_lock(home):
        with gitops.commit_lock(home):
            db.save(home, [run_row()])
        assert len(rows(home, "runs")) == 1
    assert len(rows(home, "runs")) == 2 and db._held == []


def test_the_host_saves_what_it_kept_back_before_it_replaces_itself(home, monkeypatch):
    seen = []
    monkeypatch.setattr(serve.os, "execve", lambda *_a: seen.append(len(rows(home, "runs"))))
    row = run_row()
    db._held.append((home, [row]))
    serve._reexec(["x"], {})
    assert seen == [1]


def test_the_end_of_a_process_waits_once_for_all_it_kept_back(home, tmp_path, monkeypatch):
    other = make_home(tmp_path / "second")
    monkeypatch.setattr(db, "DEADLINE_SECS", 0.4)
    for place in (home, other):
        db.save(place, [run_row()])
        db._held.extend((place, [run_row()]) for _ in range(5))
    with writer_busy(home), writer_busy(other):
        began = time.monotonic()
        db._last_chance()
        assert time.monotonic() - began < 1
    assert waiting(home) and waiting(other)


# --------------------------------------------------- 1: links, and other files


def test_a_folder_that_is_a_link_is_not_written_through(home, tmp_path, capsys):
    other = make_home(tmp_path / "second")
    db.save(other, [run_row()])
    before = {p: p.read_bytes() for p in db.folder(other).rglob("*") if p.is_file()}
    db.folder(home).symlink_to(db.folder(other), target_is_directory=True)
    db.save(home, [run_row()])
    with pytest.raises(Exception):
        db.snapshot(home)
    assert {p: p.read_bytes() for p in db.folder(other).rglob("*") if p.is_file()} == before
    assert str(tmp_path) not in capsys.readouterr().err


def test_a_waiting_folder_that_is_a_link_is_not_read(home, tmp_path):
    db.save(home, [run_row()])
    strange = tmp_path / "strange"
    strange.mkdir()
    (strange / "settings.json").write_text('{"mine": 1}')
    (strange / stamped(1)).write_text(json.dumps({"version": 1, "rows": [run_row()]}))
    before = sorted(p.name for p in strange.iterdir())
    place = db.folder(home) / "waiting"
    if place.exists():
        place.rmdir()
    place.symlink_to(strange, target_is_directory=True)
    db.save(home, [run_row()])
    db.save(home, [run_row()])
    assert sorted(p.name for p in strange.iterdir()) == before and len(rows(home, "runs")) == 3
    assert rows(home, "gaps", "reason") == [("linked-file",)]


def test_a_database_that_is_a_link_is_not_opened(home, tmp_path):
    db.save(home, [run_row()])
    moved = tmp_path / "elsewhere.sqlite3"
    os.replace(db.path(home), moved)
    before = moved.read_bytes()
    db.path(home).symlink_to(moved)
    db.save(home, [run_row()])
    assert moved.read_bytes() == before


def test_only_files_the_recorder_made_are_taken_up(home, tmp_path):
    db.save(home, [run_row()])
    keep_waiting(home, "notes.json", '{"a": 1}')
    linked = db.folder(home) / "waiting" / stamped(3)
    (tmp_path / "outside.json").write_text(json.dumps({"version": 1, "rows": [run_row()]}))
    linked.symlink_to(tmp_path / "outside.json")
    db.save(home, [run_row()])
    assert (db.folder(home) / "waiting" / "notes.json").exists() and linked.is_symlink()
    assert len(rows(home, "runs")) == 2


def test_a_file_set_aside_replaces_none(home):
    db.save(home, [run_row()])
    for text in ("{first", "{second"):
        keep_waiting(home, stamped(1), text)
        db.save(home, [run_row()])
    aside = sorted(p.read_text() for p in (db.folder(home) / "waiting").iterdir())
    assert aside == ["{first", "{second"]


# ------------------------------------------------- 6 and 7: what gets in


@pytest.mark.parametrize("name", ["opus@example.org", "sonnet.private.txt", "claude-sk-ant-a1", "claude-opus-tired", "opus-my-notes",
                                  "gemini-abc123", "claude-opus-5-6-secretword"])
def test_what_only_looks_like_a_model_is_left_out(name):
    assert shape.fitting("calls", {"model_asked": name}) == ({"model_asked": None}, ["calls.model_asked"])


@pytest.mark.parametrize("name", ["claude-opus-4-1-20250805", "claude-sonnet-4@20250514", "claude-3-7-sonnet-latest",
                                  "eu.anthropic.claude-opus-5-6-20260101-v1:0", "global.anthropic.claude-sonnet-5-6", "sonnet[1m]", "claude-fable-5-2"])
def test_the_ids_of_each_provider_are_kept(name):
    assert shape.fitting("calls", {"model_asked": name})[1] == []


@pytest.mark.parametrize("bad", [
    lambda run, call: call[1].update(model_asked=SECRET), lambda run, call: call[1].update({"id) --": 1}),
    lambda run, call: call[1].update(items="3"), lambda run, call: run[1].update(own_id="/home/someone")])
def test_a_waiting_file_is_held_to_the_same_rules(home, bad, capfd):
    db.save(home, [run_row()])
    run = run_row()
    call = call_row(run)
    bad(run, call)
    keep_waiting(home, stamped(1), [run, call])
    good = run_row(started_by="host")
    keep_waiting(home, stamped(2), [good])
    db.save(home, [run_row(started_by="agent")])
    assert sorted(rows(home, "runs", "started_by")) == [("agent",), ("host",), ("person",)] and rows(home, "calls") == []
    assert rows(home, "gaps", "reason") == [("refused-row",)]
    out, err = capfd.readouterr()
    assert "tired" not in out + err and "somebody" not in out + err


# --------------------------------------- 16 to 18: replay, and what is missing


def test_a_loss_is_noted_even_when_the_new_file_is_barely_begun(home, monkeypatch):
    db.save(home, [run_row()])
    db.path(home).unlink()
    with monkeypatch.context() as m:
        m.setattr(db, "_gap", lambda *_a, **_k: (_ for _ in ()).throw(KeyboardInterrupt))  # killed when the tables were just made
        with pytest.raises(KeyboardInterrupt):
            db.save(home, [run_row()])
    db.save(home, [run_row()])
    assert rows(home, "gaps", "reason") == [("missing-file",)]


def test_a_marker_that_is_missing_is_made_again(home):
    db.save(home, [run_row()])
    (db.folder(home) / "began").unlink()
    db.save(home, [run_row()])
    db.path(home).unlink()
    db.save(home, [run_row()])
    assert rows(home, "gaps", "reason") == [("missing-file",)]


def test_the_doctor_does_not_call_a_vanished_record_new(home):
    db.save(home, [run_row()])
    db.path(home).unlink()
    assert [v for v, _n, _d in report.doctor_rows(home)] == ["WARN"]


@pytest.mark.parametrize("first", ["[" * 100_000, '{"version": 1, "rows": [["runs", {"id": 1e999}]]}', '{"version": "x", "rows": 3}',
                                   '{"version": 1, "rows": [["runs", {"pid": %d}]]}' % 10**30])
def test_a_file_that_makes_no_sense_stops_nothing_behind_it(home, first):
    db.save(home, [run_row()])
    keep_waiting(home, stamped(1), first)
    keep_waiting(home, stamped(2), [run_row(started_by="host")])
    db.save(home, [run_row(started_by="agent")])
    assert len(rows(home, "runs")) == 3 and waiting(home) == []


def test_a_word_on_usability_waits_for_its_call(home):
    run = run_row()
    call = call_row(run)
    db.save(home, [run])
    db.save(home, [("usable", {"request_id": call[1]["request_id"], "attempt": 1, "usable": True})])
    db.save(home, [call])
    db.save(home, [])
    assert rows(home, "calls", "usable") == [(1,)] and waiting(home) == []


def test_a_call_that_waits_before_its_run_is_added_after_it(home):
    db.save(home, [run_row()])
    run = run_row()
    keep_waiting(home, stamped(1), [call_row(run)])  # the clock was set back in between
    keep_waiting(home, stamped(2), [run])
    db.save(home, [run_row()])
    assert len(rows(home, "calls")) == 1 and waiting(home) == [] and rows(home, "gaps") == []


def test_more_waiting_files_than_one_save_takes_are_all_added(home, monkeypatch):
    # About the count one save takes, not its deadline: on a slow disk two seconds end first.
    monkeypatch.setattr(db, "DEADLINE_SECS", 60.0)
    db.save(home, [run_row()])
    run = run_row()
    keep_waiting(home, stamped(0), [run])
    for n in range(1, 251):
        keep_waiting(home, stamped(n), [call_row(run)])
    db.save(home, [])
    db.save(home, [])
    assert len(rows(home, "calls")) == 250 and waiting(home) == []


def test_a_file_added_twice_counts_once(home, monkeypatch):
    db.save(home, [run_row()])
    file = keep_waiting(home, stamped(1), [["refused_values", {"column_name": "calls.model_asked", "last_at": NOW}]])
    with monkeypatch.context() as m:  # killed between adding it and removing it
        m.setattr(db.Path, "unlink", lambda *_a, **_k: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            db.save(home, [])
    assert file.exists()
    db.save(home, [])
    assert rows(home, "refused_values", "times") == [(1,)] and waiting(home) == []


# --------------------------------------------------- 8: whose dollars


def test_the_middle_of_three_turns_is_not_charged_to_the_last(home, monkeypatch):
    drive(monkeypatch, spec_of(home), reply(), result(total_cost_usd=1.0))
    with writer_busy(home):
        drive(monkeypatch, spec_of(home, resume_session_id=SID), reply(), result(total_cost_usd=3.0))
    drive(monkeypatch, spec_of(home, resume_session_id=SID), reply(), result(total_cost_usd=4.0))
    db.save(home, [])
    assert every(home, "calls", "session_total_usd, reported_usd") and sorted(
        rows(home, "calls", "session_total_usd, reported_usd")) == [(1.0, 1.0), (3.0, 2.0), (4.0, 1.0)]


def test_a_turn_that_is_missing_leaves_the_next_one_unknown(home, monkeypatch):
    drive(monkeypatch, spec_of(home), reply(), result(total_cost_usd=1.0))
    db.save(home, [])
    now = db.stamp()
    with closing(sqlite3.connect(db.path(home))) as base:
        base.execute("INSERT INTO gaps (id, last_at, noticed_at, reason, calls_lost) VALUES (?, ?, ?, 'not-saved', 1)", (hexid(), now, now))
        base.commit()
    drive(monkeypatch, spec_of(home, resume_session_id=SID), reply(), result(total_cost_usd=4.0))
    db.save(home, [])
    assert sorted(rows(home, "calls", "session_total_usd, cost_known")) == [(1.0, "complete"), (4.0, "none")]


# --------------------------------------------------- 10: partial is not whole


def test_a_model_whose_numbers_cannot_be_read_leaves_the_call_partly_known(home, monkeypatch):
    good = {"inputTokens": 5, "outputTokens": 5, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0, "costUSD": 0.1}
    drive(monkeypatch, spec_of(home), reply(), result(model_usage={"claude-opus-5-6": good, "claude-haiku-5-5": None}))
    db.save(home, [])
    assert rows(home, "calls", "tokens_known") == [("partial",)]


def test_a_sum_with_a_part_missing_is_not_given(home):
    run = run_row()
    call = call_row(run, tokens_known="complete")
    parts = [{"call_id": call[1]["id"], "slot": n, "model": "opus", "role": "answer", "input_tokens": 1, "output_tokens": out}
             for n, out in enumerate((5, None))]
    db.save(home, [run, call, *(("call_models", p) for p in parts)])
    assert rows(home, "call_totals", "input_tokens, output_tokens, known_output_tokens") == [(2, None, 5)]


# ------------------------------------------- 11 and 12: retries and refusals


def test_a_repair_sent_again_is_the_same_request():
    source = (cli.Path(steward.__file__)).read_text(encoding="utf-8")
    assert "again(_repair_spec(" not in source
    first = steward._repair_spec(invocation.SessionSpec(surface="steward", prompt="p", cwd=cli.Path("."), timeout=1,
                                                        containment=None, log=print), "wrong")  # type: ignore[arg-type]
    second = usage.again(first)
    assert first.usage and second.usage and first.usage.request == second.usage.request and second.usage.attempt == 2


def refusals(home):
    db.save(home, [])
    return rows(home, "calls", "step, payer, ending")


def test_a_question_refused_for_its_bill_is_recorded(home, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")
    sent = []
    monkeypatch.setattr(invocation, "write_session", sent.append)
    monkeypatch.setattr(invocation, "text_session", sent.append)
    out = SimpleNamespace(write=lambda _t: None, flush=lambda: None)
    assert ask._check_login(home, out=out, err=out) == ask.EXIT_MONEY  # type: ignore[arg-type]
    assert refusals(home) == [("login.check", "api-key", "not-started")] and sent == []


def test_a_title_refused_for_its_bill_is_recorded(home, monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")
    monkeypatch.setattr(ask, "summary_session", lambda _spec: pytest.fail("sent"))
    one = lesson_title_job.Candidate(make_behavior(record_id="lrn-0000aaa1"), "user")
    title, why = lesson_title_job._generate(home, tmp_path, one, "haiku", automatic=False, before_call=lambda: None)
    assert title is None and "No account could answer." in why and "plan:" in why
    assert refusals(home) == [("titles.lesson", "api-key", "not-started")]


@pytest.mark.parametrize("module", [ask, summarise, lesson_title_job])
def test_each_exit_before_the_session_records_the_refusal(module):
    """Every ``spec_billing`` that turns a call away is followed by the record of it."""
    source = cli.Path(module.__file__).read_text(encoding="utf-8")
    if module in (summarise, lesson_title_job):
        from self_learn.accounts import route
        assert "ask.spec_billing(" not in source and "route.answer(" in source
        source = cli.Path(route.__file__).read_text(encoding="utf-8")
        assert "if not totals.sends:" in source and "record.turned_down(tag," in source
        return
    exits = source.count("if reason is not None:")
    assert exits and source.count("if reason is not None:\n        usage_record.refused(") == exits


def test_a_backend_that_is_not_there_is_recorded(home, monkeypatch):
    from self_learn.invocation import registry

    monkeypatch.setattr(registry, "backend_for", lambda *_a, **_k: (_ for _ in ()).throw(registry.BackendUnavailable("no")))
    assert invocation.text_session(spec_of(home)).failure == "unavailable"
    assert refusals(home) == [("ask.answer", "plan", "not-started")]


# ----------------------------------------------------- 14: one ledger each


def test_a_call_for_another_ledger_gets_a_run_there(home, tmp_path, monkeypatch):
    other = make_home(tmp_path / "second")
    with usage.run("ask", home=home):
        drive(monkeypatch, spec_of(other), reply(), result())
        with usage.run("ask", home=other):
            pass
    for place in (home, other):
        db.save(place, [])
    assert rows(home, "calls") == [] and len(rows(home, "runs")) == 1
    assert rows(other, "runs", "parent_run_id, ending") == [(None, "ok")] * 2 and len(rows(other, "calls")) == 1


def test_embeddings_of_an_index_go_to_its_own_ledger(home, tmp_path):
    other = make_home(tmp_path / "second")
    put(other, "lrn-0000aaa1")
    index = LessonIndex.open(other)
    try:
        index.build(embedder(vectors(3), vectors(3)))
    finally:
        index.close()
    db.save(other, [])
    assert not db.path(home).exists() and rows(other, "calls", "step") == [("index.embed-lessons",)]
    assert schema.VERSION == 2


def test_a_row_whose_call_never_comes_is_given_up_in_the_end(home):
    db.save(home, [run_row()])
    run = run_row()
    for age_days, n in ((8, 1), (6, 2)):
        keep_waiting(home, f"{time.time_ns() - age_days * 86400 * 10**9:020d}-{n:08x}.json", [call_row(run)])
    db.save(home, [])
    assert len(waiting(home)) == 1 and rows(home, "gaps", "reason") == [("refused-row",)]


# ------------------------------------------------------ after the recheck


def test_a_call_whose_run_still_waits_is_kept(home, monkeypatch):
    db.save(home, [run_row(started_by="agent")])
    with writer_busy(home):
        outer = usage.run("mine", home=home, started_by="host")
        run = outer.__enter__()
    with usage.run("titles", home=home) as inner:
        drive(monkeypatch, spec_of(home, "titles.lesson"), reply(), result(total_cost_usd=0.5))
    outer.__exit__(None, None, None)
    assert rows(home, "calls", "run_id, ending, reported_usd") == [(inner.id, "answered", 0.5)]
    assert ("titles", run.id) in rows(home, "runs", "job, parent_run_id")
    assert waiting(home) == [] and rows(home, "gaps") == [] and db._lost == {}


def ruined(home):
    """The database damaged where a save only finds out while it writes."""
    db.save(home, [run_row()])
    db.path(home).write_bytes(b"this is no database at all" * 400)


@pytest.mark.parametrize("soon", [True, False])
def test_a_save_never_looks_into_what_is_wrong_with_the_file(home, monkeypatch, soon):
    ruined(home)
    monkeypatch.setattr(db, "_damaged", lambda *_a: pytest.fail("checked the database"))
    before = db.path(home).read_bytes()
    db.save(home, [run_row()], soon=soon)
    assert len(waiting(home)) == 1 and db.path(home).read_bytes() == before


def test_any_error_of_the_database_leaves_a_fast_row_waiting(home):
    db.save(home, [run_row()])
    run = run_row()
    db.save(home, [run, call_row(run, cost_known="complete")], soon=True)  # a rule of the tables, not a missing run
    assert len(waiting(home)) == 1 and db._lost == {}


def test_the_doctor_finds_the_damage_and_the_daily_maintenance_mends_it(home):
    ruined(home)
    late = run_row()
    db.save(home, [late])
    assert any(v == "WARN" and "is damaged" in d and "1 files of rows wait" in d for v, _n, d in report.doctor_rows(home))
    assert db.snapshot(home)
    assert rows(home, "runs", "id") == [(late[1]["id"],)] and rows(home, "gaps", "reason") == [("damaged-file",)]
    assert waiting(home) == [] and len(list(db.folder(home).glob("usage.damaged-*.sqlite3"))) == 1


def test_the_status_adds_what_waits(home, capsys):
    db.save(home, [run_row()])
    for n in range(250):
        keep_waiting(home, stamped(n), [run_row()])
    assert cli.main(["usage", "status"]) == 0
    assert len(rows(home, "runs")) == 251 and waiting(home) == []


def test_the_status_says_how_many_wait_and_since_when(home, capsys):
    db.save(home, [run_row()])
    lonely = call_row(run_row())  # its run never came
    for days in (3, 1):
        keep_waiting(home, f"{time.time_ns() - days * 86400 * 10**9:020d}-{days:08x}.json", [lonely])
    assert cli.main(["usage", "status"]) == 0
    assert "2 files of rows wait" in (err := capsys.readouterr().err) and "3 days" in err
    assert cli.main(["usage", "status", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["waiting"] == 2 and found["waiting_since"][:10] == db.stamp(db.datetime.now(db.timezone.utc) - db.timedelta(days=3))[:10]


def test_the_daily_copy_holds_what_waited(home):
    db.save(home, [run_row()])
    keep_waiting(home, stamped(1), [run_row()])
    db.snapshot(home)
    with closing(sqlite3.connect(db.folder(home) / "usage.snapshot.sqlite3")) as copy:
        assert copy.execute("SELECT count(*) FROM runs").fetchone() == (2,)
    assert waiting(home) == []


def test_a_busy_older_copy_stays_as_it_is(home, monkeypatch):
    db.save(home, [run_row()])
    db.snapshot(home)
    copy = db.folder(home) / "usage.snapshot.sqlite3"
    before = copy.read_bytes()
    db.save(home, [run_row()])
    monkeypatch.setattr(db, "COPY_SECS", 1.0)
    with closing(sqlite3.connect(copy, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        began = time.monotonic()
        with pytest.raises(Exception):
            db.snapshot(home)
        assert time.monotonic() - began < 3
    assert copy.read_bytes() == before and list(db.folder(home).glob("usage.snapshot.before-*")) == []


WITHOUT_THE_SDK = """
import os
import sys
from pathlib import Path
sys.modules["claude_agent_sdk"] = None
from self_learn import invocation, provider, usage
if "NOBODY_CAN_TELL" in os.environ:
    provider.resolve = None
home = Path(sys.argv[1])
spec = invocation.SessionSpec(surface="ask", prompt="p", cwd=home, timeout=1, ledger_home=home, model="opus", usage=usage.Tag("ask.answer"),
                              containment=invocation.containment_for("ask", allowed_tools="", read_roots=(str(home),)), log=lambda _l: None)
print(invocation.text_session(spec).failure)
"""


@pytest.mark.parametrize("env, who", [({}, "plan"), ({"ANTHROPIC_API_KEY": "x"}, "api-key"), ({"SELF_LEARN_PROVIDER": "bedrock"}, "bedrock"),
                                      ({"NOBODY_CAN_TELL": "1"}, "unknown")])
def test_a_refusal_is_recorded_where_the_sdk_cannot_be_loaded(home, env, who):
    done = subprocess.run([sys.executable, "-c", WITHOUT_THE_SDK, str(home)], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          env={**os.environ, **env}, timeout=60)
    assert done.stdout == "unavailable\n", done.stderr
    assert refusals(home) == [("ask.answer", who, "not-started")]
