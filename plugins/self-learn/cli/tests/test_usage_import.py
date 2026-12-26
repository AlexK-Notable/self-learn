"""S-NEXT-usage: what the one-time import takes from the older journals. Every journal here is invented."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from support import make_home

from self_learn import cli
from self_learn.primitives import names
from test_usage_db import call_row, run_row
from test_usage_trouble import keep_waiting, stamped
from self_learn.usage import db, imports, shape

#: Two days before the database begins, at noon.
THEN = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=2)
SIDS = [f"0000000{n}-1c1c-2d2d-3e3e-4f4f4f4f4f4f" for n in range(9)]
SECRET = "The person said they are tired of this."


def at(minutes: float) -> str:
    return (THEN + timedelta(minutes=minutes)).isoformat()


def epoch(minutes: float) -> float:
    return (THEN + timedelta(minutes=minutes)).timestamp()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(db, "_held", [])
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    cache(home).mkdir(parents=True, exist_ok=True)
    db.save(home, [])
    return home


def cache(home):
    return names.home_cache_for(names.cache_root(), home)


def write(home, name, *rows):
    path = cache(home) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows), encoding="utf-8")


def finished(job, start, end, result="ok", ok=True):
    return {"at": at(end), "status": "job-finished", "job": job, "ok": ok, "started_at": epoch(start), "finished_at": epoch(end),
            "result": result}


def rows(home, table, columns, order="1"):
    with closing(db.read_only(home)) as base:
        return base.execute(f"SELECT {columns} FROM {table} ORDER BY {order}").fetchall()


def title(minutes, cost=0.01, outcome="valid", **more):
    return {"at": at(minutes), "id": "lrn-0a0a0a0a", "model": "haiku", "attempt": 1, "outcome": outcome, "cost_usd": cost,
            "duration_secs": 3.0, **more}


def log(home, kind, name, end, **meta):
    path = cache(home) / f"{kind}.tool-events.{name}.jsonl"
    path.write_text(json.dumps({"type": "meta", "surface": kind, "run_id": name, "failure": None, "failure_class": None,
                                "model_observations": [["assistant", "claude-opus-5-6"]], "turns": 2, **meta}) + "\n" + SECRET, encoding="utf-8")
    os.utime(path, (epoch(end), epoch(end)))


def test_a_call_goes_into_the_run_it_was_made_in_and_a_loose_one_into_its_day(home):
    write(home, "serve.journal.jsonl", finished("titles", 0, 10), finished("premises", 20, 21, result=None))
    write(home, "lesson-titles/journal.jsonl", title(1), title(2, outcome="invalid-title", rule=SECRET),
          title(60, 0.5), title(61, 0.25), "{half a line")
    done = imports.from_journals(home)
    assert done["titles.journal"] == {"read": 5, "added": 4, "left": {"unreadable": 1}}
    assert rows(home, "runs", "job, started_by, ending", "started_at") == [("titles", "host", "ok"), ("premises", "host", "ok")]
    assert rows(home, "calls", "step, payer, reported_usd, usable, usage_from, duration_ms, tokens_known", "usable DESC") == [
        ("titles.lesson", "plan", 0.01, 1, "journal", 3000, "none"), ("titles.lesson", "plan", 0.01, 0, "journal", 3000, "none")]
    assert rows(home, "period_totals", "step, reported_usd, covers") == [("titles.lesson", 0.75, 2)]
    assert rows(home, "imports", "rows_read, rows_added, left_because, id", "id")[shape.SOURCES.index("titles.journal")][:3] == (5, 4, "unreadable")


def test_nothing_is_brought_in_twice(home, capsys):
    write(home, "serve.journal.jsonl", finished("titles", 0, 10))
    write(home, "lesson-titles/journal.jsonl", title(1))
    assert cli.main(["usage", "import"]) == 0
    with pytest.raises(imports.AlreadyDone):
        imports.from_journals(home)
    assert cli.main(["usage", "import"]) == 1 and "brought in before" in capsys.readouterr().err
    assert len(rows(home, "calls", "id")) == len(rows(home, "runs", "id")) == 1


def test_a_dry_run_counts_and_keeps_nothing(home, capsys):
    write(home, "lesson-titles/journal.jsonl", title(1))
    assert cli.main(["usage", "import", "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sources"]["titles.journal"]["added"] == 1
    assert rows(home, "imports", "id") == rows(home, "period_totals", "id") == []
    assert cli.main(["usage", "import"]) == 0


def test_what_ended_after_recording_began_is_left_to_the_database(home):
    later = 3 * 24 * 60
    write(home, "serve.journal.jsonl", finished("titles", later, later + 1))
    write(home, "lesson-titles/journal.jsonl", title(later))
    done = imports.from_journals(home)
    assert done["titles.journal"]["left"] == done["serve.journal"]["left"] == {"after": 1}
    assert rows(home, "runs", "id") == rows(home, "period_totals", "id") == []


def test_an_error_half_way_leaves_nothing(home, monkeypatch):
    write(home, "serve.journal.jsonl", finished("titles", 0, 10))
    finish = imports._Import.finish
    monkeypatch.setattr(imports._Import, "finish", lambda self, add: (finish(self, add), 1 / 0))
    with pytest.raises(ZeroDivisionError):
        imports.from_journals(home)
    assert rows(home, "runs", "id") == []


def test_a_run_two_journals_tell_of_is_one_run(home):
    write(home, "serve.journal.jsonl", finished("mine", 0, 10), finished("steward", 20, 30), finished("mine", 40, 41, result="busy"))
    write(home, "miner/journal.jsonl",
          {"ts": at(0), "run_id": "0a0b0c0d", "status": "ok", "duration_secs": 600, "trigger": "serve"},
          {"ts": at(100), "run_id": "0a0b0c0e", "status": "failed", "duration_secs": 5, "reason": SECRET})
    write(home, "steward/journal.jsonl", {"ts": at(20), "run_id": "run-1a1b1c1d", "status": "attempt-start"},
          {"ts": at(29), "run_id": "run-1a1b1c1d", "status": "finished", "decided": 3, "calls": 1, "failed_calls": 0})
    done = imports.from_journals(home)
    assert rows(home, "runs", "job, own_id, started_by, ending", "started_at") == [
        ("mine", "0a0b0c0d", "host", "ok"), ("steward", "run-1a1b1c1d", "host", "ok"), ("mine", None, "host", "idle"),
        ("mine", "0a0b0c0e", "unknown", "failed")]
    assert done["serve.journal"]["left"] == {"said-elsewhere": 2}


def test_the_miners_sessions_belong_to_the_run_that_names_them(home):
    write(home, "miner/journal.jsonl", {"ts": at(0), "run_id": "0a0b0c0d", "status": "ok", "duration_secs": 600})
    folder = cache(home) / "miner/runs/one"
    folder.mkdir(parents=True)
    used = {"input_tokens": 4, "cache_creation_input_tokens": 50, "cache_read_input_tokens": 600}
    (folder / "run.json").write_text(json.dumps({
        "run_id": "0a0b0c0d", "started_at": at(0), "finished_at": at(9), "model": "sonnet", "sessions": [
            {"attempts": 2, "cost_usd": 0.3, "claude_session_id": SIDS[0], "turns": 7, "duration_secs": 60.0, "failure_class": None,
             "usage_session": used, "charter_denials": 1, "file": SECRET, "reason": None},
            {"attempts": 0, "cost_usd": None, "claude_session_id": None, "reason": "no-marker", "duration_secs": 0.0}]}), encoding="utf-8")
    write(home, "miner/tasks-nights.jsonl", {"ts": at(9), "run_id": "0a0b0c0d", "cost_usd": 0.2}, {"ts": at(9), "cost_usd": 0.0})
    imports.from_journals(home)
    assert rows(home, "calls", "step, covers, reported_usd, turns, tokens_known, model_asked, tool_denials") == [
        ("mine.read-session", 2, 0.3, 7, "partial", "sonnet", 1)]
    assert rows(home, "call_models", "input_tokens, cache_write_other, cache_read, output_tokens, estimated_usd") == [(4, 50, 600, None, None)]
    assert rows(home, "period_totals", "step, reported_usd, covers") == [("mine.check-tasks", 0.2, None)]


def test_event_logs_give_a_cost_only_where_no_journal_does(home):
    write(home, "steward/journal.jsonl", {"ts": at(20), "run_id": "run-1a1b1c1d", "status": "attempt-start"},
          {"ts": at(29), "run_id": "run-1a1b1c1d", "status": "finished", "decided": 3})
    write(home, "overseer.journal", {"at": at(40), "run": "run-2a2b2c2d", "status": "attempt-start"},
          {"at": at(45), "run": "run-2a2b2c2d", "status": "phase-b-returned", "ok": True,
           "session": {"phase": "phase-b", "session_id": SIDS[2]}},
          {"at": at(50), "run": "run-2a2b2c2d", "status": "applied"})

    def kept(surface, group):
        return {"path": f"sessions/{surface}/{group}/x.jsonl"}

    log(home, "steward", "a", 25, cost_usd=0.4, session_id=SIDS[1], transcript=kept("steward", "run-1a1b1c1d"))
    log(home, "overseer", "b", 45, cost_usd=0.6, session_id=SIDS[2], transcript=kept("overseer", "run-2a2b2c2d"))
    log(home, "ask", "c", 60, cost_usd=0.1, session_id=SIDS[3], transcript=kept("ask", "lesson-titles"))
    log(home, "ask", "d", 61, cost_usd=0.2, session_id=SIDS[4], transcript=kept("ask", "itm-1"))
    log(home, "miner-session", "e", 62, cost_usd=0.1, session_id=SIDS[5])
    log(home, "worker", "f", 63, cost_usd=0.7, session_id=SIDS[6])
    done = imports.from_journals(home)
    assert done["event-logs"] == {"read": 6, "added": 4, "left": {"said-elsewhere": 2}}
    assert rows(home, "calls", "step, reported_usd, session_total_usd, payer", "step") == [
        ("ask.answer", None, 0.2, "unknown"),  # may hold earlier turns
        ("overseer.second-look", 0.6, 0.6, "unknown"), ("steward.decide", 0.4, 0.4, "unknown")]
    assert rows(home, "period_totals", "job, step, reported_usd") == [("worker", "worker.draft", 0.7)]


def test_an_occasions_call_comes_whole_and_embeddings_as_a_month(home):
    write(home, "occasions/runs.jsonl", {"at": at(0), "finished_at": at(10), "by_hand": True, "status": "ok"})
    write(home, "occasions/journal.jsonl", {
        "at": at(5), "name": SECRET, "job": "reader", "model": "sonnet", "route": "api", "ok": True, "cost_usd": 0.02, "duration_secs": 9.0,
        "usage": {"input_tokens": 1000, "output_tokens": 100, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})
    write(home, "portrait/journal.jsonl", {"at": at(6), "name": "talk-1", "model": "opus", "ok": True, "cost_usd": 0.3, "duration_secs": 1.0})
    (cache(home) / "occasions/embedding-spend.json").write_text(json.dumps({"2026-01": 2_000_000}), encoding="utf-8")
    imports.from_journals(home)
    assert rows(home, "call_totals", "step, payer, reported_usd, estimated_usd, output_tokens") == [
        ("occasions.read", "api-key", 0.02, pytest.approx((1000 * 2 + 100 * 10) / 1e6), 100)]
    assert rows(home, "period_totals", "step, payer, reported_usd, estimated_usd, input_tokens, period_end", "step") == [
        ("occasions.embed", "gemini", None, pytest.approx(0.4), 2_000_000, "2026-02-01T00:00:00.000Z"),
        ("talk.question", "plan", 0.3, None, None, rows(home, "period_totals", "period_end", "step")[1][0])]


def test_session_copies_are_a_step_of_their_own_and_leave_known_sessions_alone(home, capsys):
    write(home, "steward/journal.jsonl", {"ts": at(20), "run_id": "run-1a1b1c1d", "status": "attempt-start"},
          {"ts": at(29), "run_id": "run-1a1b1c1d", "status": "finished", "decided": 3})
    log(home, "steward", "a", 25, cost_usd=0.4, session_id=SIDS[1], transcript={"path": "sessions/steward/run-1a1b1c1d/x.jsonl"})

    def reply(ident, minutes, output):
        return {"type": "assistant", "timestamp": at(minutes), "message": {
            "id": ident, "model": "claude-opus-5-6", "content": [{"type": "text", "text": SECRET}],
            "usage": {"input_tokens": 10, "output_tokens": output, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 0}}}

    for n in (1, 2):
        write(home, f"sessions/steward/run-1a1b1c1d/{SIDS[n]}.jsonl", {"type": "user", "timestamp": at(21), "message": {"content": SECRET}},
              reply("m1", 22, 1), reply("m1", 22, 30), reply("m2", 23, 40), "{half")
    write(home, f"sessions/steward/run-1a1b1c1d/{SIDS[2]}/subagents/agent-1.jsonl", reply("m3", 24, 5))
    write(home, f"sessions/worker/nobody-knows/{SIDS[3]}.jsonl", reply("m4", 70, 5))
    imports.from_journals(home)
    assert len(rows(home, "calls", "id")) == 1
    assert cli.main(["usage", "import", "--session-copies"]) == 0
    assert rows(home, "calls", "claude_session_id, reported_usd, tokens_known") == [(SIDS[1], 0.4, "none"), (SIDS[2], None, "partial")]
    with closing(db.read_only(home)) as base:
        assert base.execute("SELECT input_tokens, cache_read, output_tokens, estimated_usd > 0 FROM call_models m JOIN calls c "
                            "ON c.id = m.call_id WHERE claude_session_id = ?", (SIDS[2],)).fetchall() == [(30, 300, 75, 1)]
    assert rows(home, "period_totals", "job, step, input_tokens, covers") == [("worker", "worker.draft", 10, 1)]
    assert SECRET.encode() not in db.path(home).read_bytes()


# ------------------------------------------------------ after the review


def tree(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob("*"))}


@pytest.mark.parametrize("recorded", [False, True])
def test_a_dry_run_changes_nothing_on_disk(tmp_path, monkeypatch, recorded, capsys):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    write(home, "lesson-titles/journal.jsonl", title(1))
    if recorded:
        db.save(home, [run_row()])
        keep_waiting(home, stamped(1), [run_row()])
    before = tree(tmp_path)
    assert cli.main(["usage", "import", "--dry-run"]) == 0 and "titles.journal" in capsys.readouterr().out
    assert tree(tmp_path) == before


@pytest.mark.parametrize("change", [
    {"job": ["titles"]}, {"started_at": "yesterday"}, {"started_at": 1e300}, {"finished_at": None}, {"ok": "yes"}, {"result": {"a": 1}},
    {"result": "brand-new-word"}])
def test_a_strange_row_of_the_host_is_left_out_and_the_others_count(home, change):
    good = finished("titles", 0, 10)
    write(home, "serve.journal.jsonl", good, {**good, **change}, finished("premises", 20, 21), '{"status": "job-finished", "job": "ti')
    done = imports.from_journals(home)
    assert done["serve.journal"]["added"] == 2 and sum(done["serve.journal"]["left"].values()) == 2


@pytest.mark.parametrize("change, why", [({"run_id": ["x"]}, "unreadable"), ({"duration_secs": 1e30}, "unreadable"), ({"ts": 5}, "unreadable"),
                                         ({"status": "brand-new-word"}, "unknown-status"), ({"status": None}, "unknown-status")])
def test_a_strange_row_of_the_miner_or_the_steward_is_left_out(home, change, why):
    good = {"ts": at(0), "run_id": "0a0b0c0d", "status": "ok", "duration_secs": 600}
    write(home, "miner/journal.jsonl", good, {**good, **change}, {**good, "ts": at(50)})
    ended = {"ts": at(29), "run_id": "run-1a1b1c1d", "status": "finished", "decided": 3}
    write(home, "steward/journal.jsonl", {"ts": at(20), "run_id": "run-1a1b1c1d", "status": "attempt-start"},
          {**ended, **({"ts": None} if "duration_secs" in change else change)}, ended)
    done = imports.from_journals(home)
    assert done["miner.journal"] == {"read": 3, "added": 2, "left": {why: 1}} and done["steward.journal"]["added"] == 1


def test_numbers_nobody_can_count_with_are_unreadable(home):
    write(home, "lesson-titles/journal.jsonl", json.dumps(title(1)).replace("0.01", "1e999"), json.dumps(title(2)).replace("0.01", "NaN"),
          "[" * 100_000, title(3))
    write(home, "overseer.journal", {"at": at(1), "run": "run-1", "status": "phase-b-returned", "session": {"session_id": ["x"], "phase": {}}})
    log(home, "worker", "a", 5, cost_usd=0.1, session_id=["x"])
    log(home, "worker", "b", 5, cost_usd=0.1, model_observations=[None, [1], ["assistant", 5]])
    done = imports.from_journals(home)
    assert done["titles.journal"] == {"read": 4, "added": 1, "left": {"unreadable": 3}} and done["event-logs"]["added"] == 2


def test_an_occasions_run_with_an_unknown_word_is_no_success(home):
    write(home, "occasions/runs.jsonl", *({"at": at(n), "finished_at": at(n + 1), "by_hand": True, **s} for n, s in
                                          enumerate(({"status": "ok"}, {}, {"status": "brand-new-word"}))))
    assert imports.from_journals(home)["occasions.runs"] == {"read": 3, "added": 1, "left": {"unknown-status": 2}}


def test_a_failure_says_no_path_and_quotes_nothing(home, monkeypatch, capsys):
    monkeypatch.setattr(imports, "_mined", lambda _got: (_ for _ in ()).throw(ValueError(f"{home}: {SECRET}")))
    assert cli.main(["usage", "import"]) == 1
    out, err = capsys.readouterr()
    assert "ValueError" in err and str(home) not in out + err and "tired" not in out + err


def test_the_copies_come_after_the_journals(home, capsys):
    write(home, f"sessions/worker/x/{SIDS[3]}.jsonl", {"type": "user"})
    assert cli.main(["usage", "import", "--session-copies"]) == 1 and "journals first" in capsys.readouterr().err
    assert rows(home, "imports", "id") == []


def reply(ident, minutes, output=5):
    return {"type": "assistant", "timestamp": at(minutes), "message": {
        "id": ident, "model": "claude-opus-5-6", "usage": {"input_tokens": 10, "output_tokens": output, "cache_read_input_tokens": 100,
                                                           "cache_creation_input_tokens": 0}}}


def test_a_session_that_is_in_a_total_is_not_counted_again(home):
    log(home, "worker", "f", 63, cost_usd=0.7, session_id=SIDS[3], usage_session={"input_tokens": 10})
    write(home, f"sessions/worker/nobody-knows/{SIDS[3]}.jsonl", reply("m4", 62))
    imports.from_journals(home)
    assert imports.from_session_copies(home)["session-copies"]["left"] == {"said-elsewhere": 1}
    assert rows(home, "period_totals", "input_tokens, covers") == [(10, 1)]


def test_a_run_id_of_two_nights_is_told_apart_by_the_time(home):
    night = 24 * 60
    write(home, "steward/journal.jsonl", *(
        row for start in (0, night) for row in ({"ts": at(start), "run_id": "run-1a1b1c1d", "status": "attempt-start"},
                                                {"ts": at(start + 20), "run_id": "run-1a1b1c1d", "status": "finished", "decided": 1})))
    where = {"path": "sessions/steward/run-1a1b1c1d/x.jsonl"}
    for n, end in enumerate((10, night + 10, night - 60)):
        log(home, "steward", str(n), end, cost_usd=0.1 * (n + 1), session_id=SIDS[n], transcript=where)
    write(home, f"sessions/steward/run-1a1b1c1d/{SIDS[5]}.jsonl", reply("m1", 5))
    imports.from_journals(home)
    imports.from_session_copies(home)
    with closing(db.read_only(home)) as base:
        found = base.execute("SELECT claude_session_id, r.started_at FROM calls c JOIN runs r ON r.id = c.run_id ORDER BY 1").fetchall()
    first, second = (db.stamp(THEN + timedelta(minutes=m)) for m in (0, night))
    assert found == [(SIDS[0], first), (SIDS[1], second), (SIDS[5], first)]
    assert rows(home, "period_totals", "reported_usd") == [(pytest.approx(0.3),)]


def spent(home, tokens):
    now = datetime.now(timezone.utc)
    (cache(home) / "occasions").mkdir(exist_ok=True)
    (cache(home) / "occasions/embedding-spend.json").write_text(json.dumps({f"{now:%Y-%m}": tokens}), encoding="utf-8")


def embedded(run, tokens, **more):
    call = call_row(run, step="occasions.embed", kind="embedding", payer="gemini", **more)
    call[1]["started_at"] = db.stamp()
    return [call, ("call_models", {"call_id": call[1]["id"], "slot": 0, "model": "gemini-embedding-2", "role": "answer", "input_tokens": tokens})]


def test_an_embedding_that_still_waits_is_not_taken_for_an_old_one(home):
    spent(home, 140)
    run = run_row(job="occasions", started_at=db.stamp())
    keep_waiting(home, stamped(1), [run, *embedded(run, 40, tokens_known="complete")])
    assert imports.from_journals(home)["months"] == []
    assert rows(home, "period_totals", "input_tokens") == [(100,)]


def test_a_month_in_which_a_request_brought_no_count_is_left_out_and_named(home, capsys):
    spent(home, 140)
    run = run_row(job="occasions", started_at=db.stamp())
    db.save(home, [run, *embedded(run, None, tokens_known="none", ended_at=db.stamp(), ending="timed-out")])
    assert cli.main(["usage", "import"]) == 0
    assert f"{datetime.now(timezone.utc):%Y-%m}" in capsys.readouterr().out and rows(home, "period_totals", "id") == []


def test_the_second_in_which_recording_began_is_nobodys(home):
    with closing(sqlite3.connect(db.path(home))) as base:
        base.execute("UPDATE schema_history SET applied_at = '2026-12-20T10:00:30.450Z'")
        base.commit()
    ids = [f"lrn-0000000{n}" for n in range(3)]
    write(home, "lesson-titles/journal.jsonl", *({**title(0), "id": i, "at": f"2026-12-20T10:00:{s}+00:00"} for i, s in zip(ids, (29, 30, 31))))
    assert imports.from_journals(home)["titles.journal"] == {"read": 3, "added": 1, "left": {"same-second": 1, "after": 1}}


def test_rows_recorded_before_the_file_was_made_move_the_beginning(home):
    keep_waiting(home, stamped(1), [run_row(started_at=db.stamp(THEN))])
    write(home, "lesson-titles/journal.jsonl", title(-5), title(5))
    assert imports.from_journals(home)["titles.journal"] == {"read": 2, "added": 1, "left": {"after": 1}}


def test_a_title_and_its_correction_are_one_request(home):
    write(home, "serve.journal.jsonl", finished("titles", 0, 10))
    write(home, "lesson-titles/journal.jsonl", title(1, outcome="invalid-title"), title(1.1, attempt=2), title(8, attempt=2))
    imports.from_journals(home)
    found = rows(home, "calls", "request_id, attempt, started_at", "started_at")
    assert [a for _r, a, _s in found] == [1, 2, 2] and found[0][0] == found[1][0] != found[2][0]


def test_an_incomplete_count_or_an_untold_attempt_is_partly_known(home):
    write(home, "occasions/runs.jsonl", {"at": at(0), "finished_at": at(10), "by_hand": True, "status": "ok"})
    write(home, "occasions/journal.jsonl", {"at": at(5), "job": "reader", "model": "sonnet", "route": "api", "ok": True, "cost_usd": 0.02,
                                            "duration_secs": 9.0, "usage": {"input_tokens": 1000}})
    write(home, "miner/journal.jsonl", {"ts": at(20), "run_id": "0a0b0c0d", "status": "ok", "duration_secs": 600})
    folder = cache(home) / "miner/runs/one"
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"run_id": "0a0b0c0d", "started_at": at(20), "finished_at": at(29), "model": "sonnet", "sessions": [
        None, {"attempts": 2, "cost_usd": 0.3, "claude_session_id": SIDS[0], "failure_class": None}]}), encoding="utf-8")
    imports.from_journals(home)
    assert rows(home, "calls", "step, cost_known, tokens_known") == [("mine.read-session", "partial", "none"), ("occasions.read", "complete", "partial")]


def test_ten_thousand_rows_do_not_hold_up_a_writer(home):
    write(home, "serve.journal.jsonl", *(finished("titles", n, n + 0.9) for n in range(0, 2000)))
    write(home, "lesson-titles/journal.jsonl", *(title(n / 5, id=f"lrn-{n:08x}") for n in range(10_000)))
    stop, slow, saves = threading.Event(), [], []

    def write_on():
        while not stop.is_set():
            began = time.monotonic()
            db.save(home, [run_row(started_at=db.stamp())], soon=True)
            slow.append(time.monotonic() - began)
            saves.append(1)
            time.sleep(0.01)

    beside = threading.Thread(target=write_on)
    beside.start()
    try:
        done = imports.from_journals(home)
    finally:
        stop.set()
        beside.join()
    db.save(home, [])
    assert done["titles.journal"]["added"] == 10_000 and max(slow) < 0.5
    with closing(db.read_only(home)) as base:
        assert base.execute("SELECT count(*) FROM runs WHERE import_id IS NULL").fetchone() == (len(saves),)


def test_no_words_of_a_journal_reach_the_database(home):
    for name in ("serve.journal.jsonl", "miner/journal.jsonl", "steward/journal.jsonl", "overseer.journal", "lesson-titles/journal.jsonl",
                 "portrait/journal.jsonl", "occasions/journal.jsonl", "summaries/journal.jsonl"):
        write(home, name, *({"at": at(1), "ts": at(1), "job": job, "status": SECRET, "outcome": SECRET, "model": SECRET, "name": SECRET,
                             "id": SECRET, "run": SECRET, "run_id": SECRET, "decided": 1, "duration_secs": 1.0, "cost_usd": 0.1, "route": SECRET,
                             "models": {"asked": SECRET, "answered": [SECRET]}} for job in ("titles", "reader")))
    log(home, "worker", "f", 63, cost_usd=0.7, session_id=SECRET, failure=SECRET, failure_class=SECRET, surface=SECRET)
    log(home, "analyst", "g", 63, cost_usd=0.7, session_id=SECRET, failure=SECRET, failure_class=SECRET)
    imports.from_journals(home)
    with closing(sqlite3.connect(db.path(home))) as base:
        assert not any("tired" in line for line in base.iterdump())
    assert rows(home, "period_totals", "count(*)")[0][0] > 0 and rows(home, "refused_values", "count(*)")[0][0] > 0
