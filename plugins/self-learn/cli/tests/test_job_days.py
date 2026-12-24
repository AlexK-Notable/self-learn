"""What each job did on each day (`job_days`), over records written by hand,
and the model that answered, in the records of the steward and the overseer.
The miner's, the title job's and the You page's are in their own files."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from self_learn import attention, provider, reads, reads_wire, steward
from self_learn.invocation_sdk.backend import SdkOutcome
from self_learn.overseer import run as overseer_run
from support import make_env, make_home
from test_failstate_overseer import _phase_a, _phase_b_common
from test_failstate_steward import _stage, _two
from test_heading_evidence import KEPT_ITEM, _case
from test_overseer_run import _enabled, _silence_notifications
from test_steward import _head_manifest


@pytest.fixture
def home(tmp_path, monkeypatch):
    ledger = make_env(tmp_path).ledger
    monkeypatch.setenv("SELF_LEARN_HOME", str(ledger))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return ledger


def journal(home, name, *rows):
    path = attention.cache_dir(home) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def finished(job, start, secs, result, **extra):
    began = datetime.fromisoformat(start).timestamp()
    return {"at": start, "status": "job-finished", "job": job, "ok": True, "started_at": began,
            "finished_at": began + secs, "result": result, **extra}


def record(home, run, **fields):
    folder = home / "cases/runs"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{run}.json").write_text(json.dumps({"run_id": run, **fields}))


def days(home, start, end):
    reply = reads.answer_without_upkeep(home, dict(v=1, home=str(home), read="job-days", args={"from": start, "to": end}))
    assert reply["ok"], reply
    return reply["data"], {day["date"]: day["jobs"] for day in reply["data"]["days"]}


def test_a_failed_a_retried_and_an_unrecorded_day_read_apart(home):
    models = {"asked": "opus", "answered": ["claude-opus-a"]}
    journal(home, "serve.journal.jsonl",
            finished("mine", "2026-10-02T12:00:00+00:00", 60.5, "failed"),
            finished("maintenance", "2026-10-02T12:02:00+00:00", 5, "idle"),
            {"at": "2026-10-03T12:00:09Z", "status": "crashed", "job": "mine", "error": "OSError: private words"},
            finished("mine", "2026-10-03T12:00:00+00:00", 9, None, ok=False),
            finished("mine", "2026-10-03T14:00:00+00:00", 90, "ok"),
            finished("titles", "2026-10-03T15:00:00+00:00", 30, "finished"))
    journal(home, "miner/journal.jsonl",
            {"ts": "2026-10-01T12:00:00Z", "status": "ok", "duration_secs": 10, "sessions_called": 2, "landed": 1,
             "recurrences": 0},
            {"ts": "2026-10-02T12:00:01Z", "status": "failed", "reason": "every model call failed", "duration_secs": 59},
            {"ts": "2026-10-03T14:00:00Z", "status": "ok", "duration_secs": 89, "sessions_called": 4, "landed": 3,
             "recurrences": 2, "models": models})
    journal(home, "lesson-titles/journal.jsonl",
            {"at": "2026-10-03T15:00:20Z", "outcome": "timeout", "model": "haiku"})
    data, by_day = days(home, "2026-09-30", "2026-10-05")
    assert list(by_day) == ["2026-09-30", "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04", "2026-10-05"]
    # The mine's own journal goes back a day further than the host's.
    assert (data["earliest"]["mine"], data["earliest"]["hosts"]) == ("2026-10-01", "2026-10-02")
    assert by_day["2026-09-30"]["mine"] == by_day["2026-10-04"]["mine"] == {"state": "no-record"}
    assert by_day["2026-10-01"]["mine"]["sessions"] == 2
    failed = by_day["2026-10-02"]["mine"]
    assert (failed["state"], failed["runs"], failed["secs"]) == ("failed", 1, 60.5)
    assert failed["reason"] == "every model call failed" and "sessions" not in failed
    assert by_day["2026-10-02"]["maintenance"]["state"] == "skipped"
    # A crash and its finished row are one run; the retry says how the day ended.
    mine = by_day["2026-10-03"]["mine"]
    assert (mine["state"], mine["runs"], mine["failed_runs"], mine["reason"]) == ("ran", 2, 1, None)
    assert (mine["new_lessons"], mine["seen_again"], mine["models"]) == (3, 2, [models])
    assert mine["started_at"] == "2026-10-03T12:00:00Z" and mine["finished_at"] == "2026-10-03T14:01:30Z"
    titles = by_day["2026-10-03"]["titles"]  # it returned, but no call of it was answered
    assert (titles["state"], titles["reason"], titles["failed_calls"]) == ("failed", "timeout", 1)
    assert "private words" not in json.dumps(data)


def test_the_stewards_nights_come_from_its_journal_and_its_run_records(home):
    def attempt(failure=None, **extra):
        return {"kind": "decision", "failure": failure, **extra}

    record(home, "run-aaaaaaaaaaaa", actor="steward", started_at="2026-09-01T12:00:00Z",
           last_attempt_at="2026-09-02T12:00:00Z", completed_at="2026-09-02T12:30:00Z", status="complete",
           cases={"case-1": {"case": "outcome: route\nrecords: [x]\n"}, "case-2": {"case": "outcome: reject\n"},
                  "case-3": {"case": "outcome: route\n", "phase": "refused"}},
           packets=[{"attempts": [attempt("timeout"), attempt(models={"asked": "opus", "answered": ["m-1", "m-2"]})]}])
    record(home, "run-bbbbbbbbbbbb", actor="steward", started_at="2026-10-02T12:00:00Z",
           last_attempt_at="2026-10-02T12:00:05Z", completed_at=None, status="unfinished", cases={}, packets=[])
    journal(home, "steward/journal.jsonl",
            {"ts": "2026-10-01T12:00:00Z", "run_id": "run-cccccccccccc", "status": "attempt-start", "dry_run": True},
            {"ts": "2026-10-02T12:00:00Z", "run_id": "run-bbbbbbbbbbbb", "status": "attempt-start"},
            {"ts": "2026-10-02T12:20:00Z", "run_id": "run-bbbbbbbbbbbb", "status": "partial", "decided": 0,
             "calls": 2, "failed_calls": 2, "unfinished": ["lrn-1", "lrn-2"], "held": "Not logged in."})
    (home / "cases/runs/run-dddddddddddd.json").write_text("{")
    data, by_day = days(home, "2026-09-01", "2026-10-02")
    assert data["earliest"] == {"steward": "2026-09-01"}  # and nothing is claimed of the other jobs
    assert data["unreadable_runs"] == ["run-dddddddddddd"]
    # Worked on over two nights: open on the first, decided on the second.
    assert by_day["2026-09-01"]["steward"]["state"] == "unfinished"
    done = by_day["2026-09-02"]["steward"]
    assert (done["state"], done["calls"], done["failed_calls"], done["secs"]) == ("ran", 2, 1, 1800)
    assert done["decided"] == {"use": 1, "no": 1, "later": 0, "kept": 0, "refused": 1, "unknown": 0}
    assert done["models"] == [{"asked": "opus", "answered": ["m-1", "m-2"]}]
    assert by_day["2026-10-01"]["steward"] == {"state": "no-record"}  # a rehearsal is no night's run
    held = by_day["2026-10-02"]["steward"]
    assert (held["state"], held["reason"], held["unfinished"], held["runs"]) == ("held", "Not logged in.", 2, 0)


def test_the_overseers_attempts_end_as_their_last_word_says(home):
    journal(home, "overseer.journal",
            {"at": "2026-10-04T12:00:00Z", "run": "11111111", "status": "attempt-start"},
            {"at": "2026-10-04T12:10:00Z", "run": "11111111", "status": "phase-a-returned", "ok": False},
            {"at": "2026-10-04T12:10:01Z", "run": "11111111", "status": "timed-out", "phase": "a",
             "reason": "raw transport words", "failure_class": "unclassified"},
            {"at": "2026-10-05T12:00:00Z", "run": "22222222", "status": "attempt-start"},
            {"at": "2026-10-05T12:10:00Z", "run": "22222222", "status": "phase-a-returned", "ok": True},
            {"at": "2026-10-05T12:20:00Z", "run": "22222222", "status": "refused", "reason": "one line refused"},
            {"at": "2026-10-05T12:20:05Z", "run": "22222222", "status": "push", "ok": True})
    record(home, "22222222", actor="overseer", started="2026-10-05T12:00:00Z", status="complete", model_calls=1)
    record(home, "33333333", actor="overseer", started="2026-10-06T12:00:00Z", status="closed",
           outcome="attempts-exhausted", model_calls=3)
    data, by_day = days(home, "2026-10-04", "2026-10-06")
    failed, ran, closed = (by_day[f"2026-10-0{n}"]["overseer"] for n in (4, 5, 6))
    assert (failed["state"], failed["reason"], failed["calls"]) == ("failed", "phase a timed-out (unclassified)", 1)
    # "refused" is one refused line of a run its record calls complete.
    assert (ran["state"], ran["reason"], ran["calls"], ran["failed_calls"]) == ("ran", None, 1, 0)
    assert (closed["state"], closed["reason"], closed["calls"]) == ("failed", "attempts-exhausted", 3)
    assert "raw transport words" not in json.dumps(data)


def test_a_range_over_a_year_is_refused(home):
    reply = reads.answer_without_upkeep(home, dict(v=1, home=str(home), read="job-days",
                                                   args={"from": "2025-01-01", "to": "2026-01-02"}))
    assert reply["kind"] == reads_wire.KIND_BAD_REQUEST


# ------------------------------------------------- which model answered


#: a good call as the SDK returns it, two models having replied
ANSWERED = SdkOutcome(ok=True, rc=0, stdout="", detail="", failure=None,
                      assistant_models=("m-1", "<synthetic>", "m-2", "m-1", None))


def test_the_stewards_attempt_names_the_models_that_answered(tmp_path, monkeypatch):
    home, a, b = _two(tmp_path, monkeypatch, "e1")
    staged = {a: _case(a, [KEPT_ITEM]), b: _case(b, [KEPT_ITEM])}
    monkeypatch.setattr(steward.invocation, "write_session", lambda spec: _stage(spec, staged) and ANSWERED)
    result = steward.run(home)
    row = _head_manifest(home, result.run_id)["packets"][0]["attempts"][0]
    assert row["models"] == {"asked": provider.model_for("steward", home=home), "answered": ["m-1", "m-2"]}


def test_the_overseers_journal_names_the_models_of_each_phase(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)

    def invoke(spec):
        if spec.label == "phase-a":
            _phase_a(spec.cwd)
        else:
            _phase_b_common(spec.cwd)
            (spec.cwd / "sheet.yaml").write_text("version: 1\nitems: []\n", encoding="utf-8")
        return ANSWERED

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)
    assert overseer_run.run(home, no_push=True).status == "applied"
    rows = {row["status"]: row for row in overseer_run.read_journal(home, limit=100)}
    for phase in "asb":
        assert rows[f"phase-{phase}-returned"]["models"]["answered"] == ["m-1", "m-2"]
