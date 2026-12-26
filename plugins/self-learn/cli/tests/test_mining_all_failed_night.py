"""A mine where every model call failed (review B MAJOR 2, 2026-12-04).

Such a run used to leave the night's mine due again after every two-hour
cooldown, calling (and paying for) the same sessions without bound, and
counted no session's failure. Now it counts the sessions' failures like a
partly failed run, is retried once in the same night, and after that
second failure counts as the night's run: the mine waits for the next
night's slot and says so in its result.

No model is called: the engine tests' fake backend answers every call.
"""

from __future__ import annotations

import json
import time

from self_learn import miner, serve
from self_learn.mining import contract, engine
from test_usage_limits import noted  # noqa: F401
from test_mining_engine import (  # noqa: F401 -- fixtures
    FakeOutcome, backend, home, host, lesson, output, root, run, session_rows, write_session,
)


def _failing(backend, sids):
    for sid in sids:
        backend.answers[sid] = [FakeOutcome(ok=False, failure="exit", detail="synthetic refusal", rc=1)]


def _due_after(cache_dir, now, home) -> bool:
    """The serve loop's own due check, the attempt cooldown taken as over."""
    return serve._mine_is_due(cache_dir, now, home=home)


def test_an_all_failed_night_retries_once_then_waits_for_the_next_night(home, root, backend, tmp_path, monkeypatch, noted):  # noqa: F811
    sids = ["s1nightf-0000", "s2nightf-0000"]
    paths = [write_session(root, sid, session_rows(sid, host(tmp_path))) for sid in sids]
    _failing(backend, sids)
    marker = miner.miner_dir() / "miner.last-run"
    monkeypatch.setattr(serve, "_recently_attempted", lambda now: False)  # the 2-hour cooldown has passed
    target = time.time() - 60
    monkeypatch.setattr(serve, "_today_mine_target", lambda cache_dir, now, home=None: target)
    cache_dir = miner.miner_dir().parent

    first = run(home)
    assert first.status == "failed" and len(backend.specs) == 2  # control: both calls made, both failed
    assert not marker.exists()
    assert "tried once more" in first.engine["reason"]
    failing = json.loads((miner.miner_dir() / engine.FAILURES_NAME).read_text())
    assert all(failing[str(p)]["failures"] == 1 for p in paths)  # counted like a partly failed run
    assert _due_after(cache_dir, time.time(), home)  # the one retry

    second = run(home)
    assert second.status == "failed" and len(backend.specs) == 4
    assert marker.exists()  # the night is counted as run
    assert "next night" in second.engine["reason"]
    failing = json.loads((miner.miner_dir() / engine.FAILURES_NAME).read_text())
    assert all(failing[str(p)]["failures"] == 2 for p in paths)
    assert not _due_after(cache_dir, time.time(), home)  # no third attempt tonight
    assert (2, 1, 2, True) in [n[:4] for n in noted["miner.failed_runs_per_night"]]


def test_unsaved_checked_answers_have_their_own_reason_and_bounded_retry(home, root, backend, tmp_path, monkeypatch):
    sid = "s1nosave-0000"
    path = write_session(root, sid, session_rows(sid, host(tmp_path)))
    backend.answers[sid] = output([lesson()])

    def full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(miner.mining_waiting, "save", full)
    marker = miner.miner_dir() / "miner.last-run"
    for attempt in (1, 2):
        result = run(home)
        assert result.status == "failed" and len(backend.specs) == attempt
        row = miner.read_journal(1)[-1]
        assert row["sessions_failed"] == 0 and row["sessions_saved"] == 0
        assert "save" in row["reason"] and "every model call failed" not in row["reason"]
        assert row["save_failures"] == result.engine["counts"]["save_failures"] == 1
        contract.load_run(miner.miner_dir() / "runs" / result.run_id)
        assert str(path) not in miner._load_cursors()
        assert marker.exists() == (attempt == 2)


def test_a_good_run_resets_the_night_count(home, root, backend, tmp_path, monkeypatch):
    sid = "s1nightr-0000"
    write_session(root, sid, session_rows(sid, host(tmp_path)))
    _failing(backend, [sid])
    marker = miner.miner_dir() / "miner.last-run"
    assert run(home).status == "failed" and not marker.exists()
    backend.answers[sid] = output([lesson()])
    assert run(home).status == "ok" and marker.exists()
    # a later night's first failure is again followed by one retry
    sid2 = "s2nightr-0000"
    write_session(root, sid2, session_rows(sid2, host(tmp_path)))
    _failing(backend, [sid2])
    before = marker.stat().st_mtime_ns
    third = run(home)
    assert third.status == "failed" and marker.stat().st_mtime_ns == before
    assert "tried once more" in third.engine["reason"]


def test_a_stale_first_failure_does_not_count_as_tonights(home, root, backend, tmp_path, monkeypatch):
    sid = "s1nights-0000"
    write_session(root, sid, session_rows(sid, host(tmp_path)))
    _failing(backend, [sid])
    run(home)
    state = miner.miner_dir() / miner.NIGHT_FAILURES_NAME
    data = json.loads(state.read_text())
    data["first_at"] -= miner.NIGHT_FAILURE_WINDOW_SECS + 60  # the first failure was last night
    state.write_text(json.dumps(data))
    again = run(home)
    assert again.status == "failed" and not (miner.miner_dir() / "miner.last-run").exists()
    assert "tried once more" in again.engine["reason"]


def test_how_many_failed_runs_a_night_gets_is_a_setting(home, root, backend, tmp_path, monkeypatch):
    sid = "s1nightn-0000"
    write_session(root, sid, session_rows(sid, host(tmp_path)))
    _failing(backend, [sid])
    marker = miner.miner_dir() / "miner.last-run"
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_MINER_FAILED_RUNS_PER_NIGHT", "3")
    assert "tried up to 2 more times tonight" in run(home).engine["reason"] and not marker.exists()
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_MINER_FAILED_RUNS_PER_NIGHT", "2")
    assert "next night" in run(home).engine["reason"] and marker.exists()
