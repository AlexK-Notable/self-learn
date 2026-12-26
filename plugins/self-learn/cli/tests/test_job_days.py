"""What each job did on each day (`job_days`), over records written by hand,
and the model that answered, in the records of the steward and the overseer.
The miner's, the title job's and the You page's are in their own files."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from self_learn import attention, provider, reads, reads_wire, steward
from self_learn.invocation_sdk.backend import SdkOutcome
from self_learn.overseer import run as overseer_run
from support import commit_all, make_env, make_home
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
    commit_all(home, run)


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
            {"at": "2026-10-03T12:10:09Z", "status": "crashed", "job": "worker", "error": "OSError: private words"},
            finished("worker", "2026-10-03T12:10:00+00:00", 9, None, ok=False),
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
    assert by_day["2026-10-03"]["worker"]["reason"] == "crashed (OSError)"
    assert "private words" not in json.dumps(data)


def test_a_reason_is_never_what_an_exception_or_a_failed_call_said(home):
    said = "KeyError: private words"
    journal(home, "steward/journal.jsonl",
            {"ts": "2026-10-01T12:00:00Z", "status": "due-check-error", "job": "steward", "reason": said},
            {"ts": "2026-10-02T12:00:00Z", "run_id": "run-a", "status": "attempt-start"},
            {"ts": "2026-10-02T12:01:00Z", "run_id": "run-a", "status": "partial", "decided": 0, "unfinished": [],
             "held": "Not logged in: private words"})
    journal(home, "overseer.journal",
            {"at": "2026-10-01T12:00:00Z", "run": "11111111", "status": "attempt-start"},
            {"at": "2026-10-01T12:01:00Z", "run": "11111111", "status": "refused",
             "reason": f"phase B inputs could not be prepared: {said}"},
            {"at": "2026-10-02T12:00:00Z", "status": "due-check-error", "job": "overseer", "reason": said})
    journal(home, "miner/journal.jsonl",
            {"ts": "2026-10-01T12:00:00Z", "status": "failed", "reason": f"crashed: {said}"},
            {"ts": "2026-10-02T12:00:00Z", "status": "failed", "reason": said})
    data, by_day = days(home, "2026-10-01", "2026-10-02")
    one, two = ({job: (cell["state"], cell["reason"]) for job, cell in day.items() if len(cell) > 1}
                for day in by_day.values())
    assert one == {"steward": ("held", "due check failed (KeyError)"), "overseer": ("failed", "refused"),
                   "mine": ("failed", "crashed")}
    assert two["steward"][0] == "held" and two["steward"][1].startswith("the model could not be called: run `claude`")
    assert two["overseer"] == ("held", "due check failed (KeyError)") and two["mine"] == ("failed", "failed")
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
    commit_all(home, "a damaged record")
    # What nobody committed is not read: neither an edit nor a removal.
    (home / "cases/runs/run-aaaaaaaaaaaa.json").unlink()
    (home / "cases/runs/run-eeeeeeeeeeee.json").write_text(json.dumps(
        {"actor": "steward", "run_id": "run-eeeeeeeeeeee", "completed_at": "2026-09-05T12:00:00Z", "cases": {}}))
    data, by_day = days(home, "2026-09-01", "2026-10-02")
    assert data["earliest"] == {"steward": "2026-09-01"}  # and nothing is claimed of the other jobs
    assert data["unreadable_runs"] == ["run-dddddddddddd"]
    # Worked on over two nights: open on the first, decided on the second.
    assert by_day["2026-09-01"]["steward"]["state"] == "unfinished"
    done = by_day["2026-09-02"]["steward"]
    assert (done["state"], done["runs"], done["secs"]) == ("ran", 1, 1800)
    assert done["decided"] == {"use": 1, "no": 1, "later": 0, "kept": 0, "refused": 1, "unknown": 0}
    # Which of the two nights called the model, the record does not say.
    assert not {"calls", "models"} & {*done, *by_day["2026-09-01"]["steward"]}
    assert by_day["2026-09-05"]["steward"] == {"state": "no-record"}
    assert by_day["2026-10-01"]["steward"] == {"state": "no-record"}  # a rehearsal is no night's run
    held = by_day["2026-10-02"]["steward"]
    assert (held["state"], held["unfinished"], held["runs"]) == ("held", 2, 0)


def test_a_night_that_refused_everything_failed_and_keeps_its_counts(home):
    call = {"kind": "decision", "failure": None, "models": {"asked": "opus", "answered": ["m-1"]}}
    record(home, "run-aaaaaaaaaaaa", actor="steward", started_at="2026-10-01T12:00:00Z",
           completed_at="2026-10-01T12:30:00Z", status="complete", outcome="refused",
           cases={"case-1": {"case": "outcome: route\n", "phase": "refused"}}, packets=[{"attempts": [call]}])
    record(home, "22222222", actor="overseer", started="2026-10-01T12:00:00Z", status="complete", model_calls=3,
           cases={"case-2": {"dispositions": [{"n": 1, "state": "refused"}]}})
    steward_day, overseer_day = (days(home, "2026-10-01", "2026-10-01")[1]["2026-10-01"][j] for j in ("steward", "overseer"))
    assert (steward_day["state"], steward_day["failed_runs"], steward_day["reason"]) == ("failed", 1, "refused")
    assert steward_day["decided"]["refused"] == 1
    # One night only, so its record's calls are that night's.
    assert (steward_day["calls"], steward_day["models"]) == (1, [call["models"]])
    assert (overseer_day["state"], overseer_day["reason"], overseer_day["calls"]) == ("failed", "refused", 3)


def test_the_model_stays_with_the_night_that_called_it(home):
    models = {"asked": "opus", "answered": ["m-1"]}
    record(home, "run-aaaaaaaaaaaa", actor="steward", started_at="2026-10-01T12:00:00Z",
           last_attempt_at="2026-10-02T12:00:00Z", completed_at="2026-10-02T12:05:00Z", status="complete",
           outcome="applied", cases={}, packets=[{"attempts": [{"kind": "decision", "failure": None, "models": models}]}])
    journal(home, "steward/journal.jsonl",
            {"ts": "2026-10-01T12:00:00Z", "run_id": "run-aaaaaaaaaaaa", "status": "attempt-start"},
            {"ts": "2026-10-01T12:20:00Z", "run_id": "run-aaaaaaaaaaaa", "status": "partial", "decided": 0, "calls": 1,
             "failed_calls": 0, "unfinished": ["lrn-1"], "ledger_held": ["x"], "models": models},
            {"ts": "2026-10-02T12:00:00Z", "run_id": "run-aaaaaaaaaaaa", "status": "attempt-start"},
            {"ts": "2026-10-02T12:05:00Z", "run_id": "run-aaaaaaaaaaaa", "status": "applied", "decided": 1, "calls": 0,
             "failed_calls": 0, "unfinished": []})
    record(home, "22222222", actor="overseer", started="2026-10-01T12:00:00Z", last_attempt_at="2026-10-02T12:00:00Z",
           status="complete", model_calls=3)
    monday, tuesday = days(home, "2026-10-01", "2026-10-02")[1].values()
    assert (monday["steward"]["state"], monday["steward"]["calls"], monday["steward"]["models"]) == ("unfinished", 1, [models])
    assert (tuesday["steward"]["state"], tuesday["steward"]["calls"]) == ("ran", 0) and "models" not in tuesday["steward"]
    assert monday["overseer"]["calls"] == 3 and tuesday["overseer"]["state"] == "ran" and "calls" not in tuesday["overseer"]


def test_a_trimmed_overseer_journal_and_its_record_are_one_run(home):
    models = {"asked": "opus", "answered": ["m-1"]}
    journal(home, "overseer.journal",
            {"at": "2026-10-04T12:30:00Z", "run": "11111111", "status": "phase-b-returned", "ok": True, "models": models},
            {"at": "2026-10-04T12:40:00Z", "run": "11111111", "status": "applied", "model_calls": 3},
            {"at": "2026-10-04T12:40:05Z", "run": "11111111", "status": "push", "ok": True})
    seen = days(home, "2026-10-04", "2026-10-04")[1]["2026-10-04"]["overseer"]
    assert (seen["runs"], seen["started_at"], seen["secs"], seen["models"]) == (1, None, None, [models])
    assert "calls" not in seen  # one of them was seen, how many there were was not
    record(home, "11111111", actor="overseer", started="2026-10-04T12:00:00Z", status="complete", model_calls=3)
    both = days(home, "2026-10-04", "2026-10-04")[1]["2026-10-04"]["overseer"]
    assert (both["state"], both["runs"], both["calls"], both["models"]) == ("ran", 1, 3, [models])


def test_an_attempt_across_midnight_is_one_run_on_the_day_it_finished(home):
    def at(day, hour, minute):
        return datetime(2026, 10, day, hour, minute).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    began, ended, day = at(5, 23, 55), at(6, 0, 5), ("2026-10-05", "2026-10-06")
    record(home, "11111111", actor="overseer", started=began, last_attempt_at=began, status="complete", model_calls=3)
    record(home, "run-aaaaaaaaaaaa", actor="steward", started_at=began, last_attempt_at=at(6, 0, 1), completed_at=ended,
           status="complete", outcome="applied", cases={}, packets=[])
    alone = days(home, *day)[1]  # the records say no more than this without the journals
    assert alone[day[0]]["steward"] == {"state": "no-record"} and alone[day[1]]["steward"]["secs"] == 600
    rows = {"overseer.journal": [
        {"at": began, "run": "11111111", "status": "attempt-start"},
        {"at": ended, "run": "11111111", "status": "applied"}], "steward/journal.jsonl": [
        {"ts": began, "run_id": "run-aaaaaaaaaaaa", "status": "attempt-start"},
        {"ts": ended, "run_id": "run-aaaaaaaaaaaa", "status": "applied", "decided": 1, "unfinished": []}]}
    for kept, secs in ((slice(None), 600), (slice(1, None), None)):  # whole, then only the closing row left
        for name, all_rows in rows.items():
            journal(home, name, *all_rows[kept])
        first, second = days(home, *day)[1].values()
        for job in ("overseer", "steward"):
            assert first[job] == {"state": "no-record"}, (job, kept)
            assert (second[job]["state"], second[job]["runs"], second[job]["secs"]) == ("ran", 1, secs), (job, kept)


def test_each_failed_due_check_keeps_its_own_day(home):
    journal(home, "overseer.journal", *({"at": f"2026-10-0{n}T12:00:00Z", "status": "due-check-error", "job": "overseer",
                                         "reason": "OSError: x"} for n in (5, 6)))
    for asked in ("2026-10-05", "2026-10-06"):
        assert days(home, asked, asked)[1][asked]["overseer"]["state"] == "held"


def test_a_failed_guess_leaves_the_learning_job_as_the_host_saw_it(home):
    journal(home, "serve.journal.jsonl", finished("user-model", "2026-10-01T12:00:00+00:00", 600, None))
    journal(home, "portrait/journal.jsonl", {"at": "2026-10-01T12:01:00Z", "name": "guess-1", "ok": False})
    seen = days(home, "2026-10-01", "2026-10-01")[1]["2026-10-01"]["user-model"]
    assert (seen["state"], seen["calls"], seen["failed_calls"], seen["failed_runs"]) == ("ran", 1, 1, 0)


def test_sorting_conclusions_is_part_of_the_learning_job(home):
    journal(home, "serve.journal.jsonl", finished("user-model", "2026-10-01T12:00:00+00:00", 600, None))
    journal(home, "portrait/journal.jsonl", *({"at": f"2026-10-01T12:0{n}:00Z", "name": name, "ok": ok} for n, (name, ok) in enumerate(
        (("read-1-0", True), ("links-1-1", True), ("links-1-2", False)), 1)))
    seen = days(home, "2026-10-01", "2026-10-01")[1]["2026-10-01"]["user-model"]
    assert (seen["calls"], seen["failed_calls"]) == (3, 1)


def test_a_conversation_about_the_model_is_not_the_job_that_learns_it(home):
    def call(at, name, model):
        return {"at": at, "name": name, "ok": True, "models": {"asked": "opus", "answered": [model]}}

    journal(home, "serve.journal.jsonl", finished("user-model", "2026-10-01T12:00:00+00:00", 600, None))
    journal(home, "portrait/journal.jsonl",
            call("2026-10-01T12:01:00Z", "read-1-0", "m-1"), call("2026-10-01T12:02:00Z", "talk-1", "m-2"),
            call("2026-10-02T12:00:00Z", "discuss-1", "m-2"),
            call("2026-10-03T12:00:00Z", "read-2-0", "m-1"), call("2026-10-03T12:05:00Z", "distil-2-1", "m-1"))
    night, talked, by_hand = (day["user-model"] for day in days(home, "2026-10-01", "2026-10-03")[1].values())
    assert (night["runs"], night["calls"], night["models"]) == (1, 1, [{"asked": "opus", "answered": ["m-1"]}])
    assert talked == {"state": "no-record"}
    # Learning by hand is there, in nobody knows how many passes.
    assert (by_hand["state"], by_hand["calls"], by_hand["runs"], by_hand["failed_runs"]) == ("ran", 2, None, None)


def test_the_overseers_attempts_end_as_their_last_word_says(home):
    journal(home, "overseer.journal",
            {"at": "2026-10-04T12:00:00Z", "run": "11111111", "status": "attempt-start"},
            {"at": "2026-10-04T12:10:00Z", "run": "11111111", "status": "phase-a-returned", "ok": False},
            {"at": "2026-10-04T12:10:01Z", "run": "11111111", "status": "timed-out", "phase": "a",
             "reason": "raw transport words", "failure_class": "unclassified"},
            {"at": "2026-10-05T12:00:00Z", "run": "22222222", "status": "attempt-start"},
            {"at": "2026-10-05T12:10:00Z", "run": "22222222", "status": "phase-a-returned", "ok": True},
            {"at": "2026-10-05T12:20:00Z", "run": "22222222", "status": "partial", "code": 8},
            {"at": "2026-10-05T12:20:05Z", "run": "22222222", "status": "push", "ok": True})
    record(home, "22222222", actor="overseer", started="2026-10-05T12:00:00Z", status="complete", model_calls=1)
    record(home, "33333333", actor="overseer", started="2026-10-06T12:00:00Z", status="closed",
           outcome="attempts-exhausted", model_calls=3)
    data, by_day = days(home, "2026-10-04", "2026-10-06")
    failed, ran, closed = (by_day[f"2026-10-0{n}"]["overseer"] for n in (4, 5, 6))
    assert (failed["state"], failed["reason"], failed["calls"]) == ("failed", "phase a timed-out (unclassified)", 1)
    # Some decisions refused, some applied, and nothing left to do: its record is complete.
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
    asked = provider.model_for("steward", home=home)

    def session(spec):
        # The setting changes while the model works: the record names what was asked.
        monkeypatch.setattr(provider, "model_for", lambda *a, **k: "another")
        assert spec.model == asked
        return _stage(spec, staged) and ANSWERED

    monkeypatch.setattr(steward.invocation, "write_session", session)
    result = steward.run(home)
    row = _head_manifest(home, result.run_id)["packets"][0]["attempts"][0]
    assert row["models"] == {"asked": asked, "answered": ["m-1", "m-2"]}
    closing = next(json.loads(line) for line in steward.journal_path(home).read_text().splitlines() if '"coverage"' in line)
    assert closing["models"] == row["models"]


def test_the_overseers_journal_names_the_models_of_each_phase(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)

    asked = provider.model_for("overseer", home=home)

    def invoke(spec):
        monkeypatch.setattr(provider, "model_for", lambda *a, **k: "another")
        assert spec.model == asked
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
        assert rows[f"phase-{phase}-returned"]["models"] == {"asked": asked, "answered": ["m-1", "m-2"]}
