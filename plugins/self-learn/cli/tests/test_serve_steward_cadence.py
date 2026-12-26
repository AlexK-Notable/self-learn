"""S-115, part 1: the steward runs once a night after the mine, and a
run that failed or was held is retried after two hours.

The case (interventions survey 2026-10-31, §4): run `run-c5fa4e3c0a78` was
held at 22:07 PDT on 10-30 by an expired login; the user logged in again
about 22:30, and nothing retried for 20 hours, because `steward.cooldown_secs`
(72000 s) applied to the unfinished run too. The same rolling 20-hour cooldown
made every run start about four hours earlier than the one before. The
overseer already retried its unfinished work after two hours (13 §5).

Every scenario runs on a scratch home under pytest's tmpdir, with the
committed-state readers monkeypatched (no git, no model). Times are epochs;
the mine target is pinned so the slot does not depend on the clock the test
runs at.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from test_usage_limits import noted  # noqa: F401
from self_learn import serve, steward
from self_learn.invocation import failure_class
from self_learn.records import Record

#: 2027-01-15, an arbitrary fixed instant; every time below is relative to it.
NOW = 1_800_000_000.0
HOUR = 3600.0


@pytest.fixture(autouse=True)
def redirect(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def _home(tmp_path: Path, monkeypatch, *, cooldown: int | None = None) -> tuple[Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    lines = "steward:\n  enabled: true\n"
    if cooldown is not None:
        lines += f"  cooldown_secs: {cooldown}\n"
    (home / "config.yaml").write_text(lines, encoding="utf-8")
    cache = tmp_path / "cache"
    (cache / "steward").mkdir(parents=True)
    clear = type("IntentState", (), {"stopped": []})()
    monkeypatch.setattr(serve.intents, "classify_status", lambda actual: clear)
    monkeypatch.setattr(serve.steward, "_reconsider_proposals", lambda actual: ([], {}))
    monkeypatch.setattr(serve.steward, "_suspected_violation_inputs", lambda actual: [])
    monkeypatch.setattr(serve.steward, "_premise_moved_inputs", lambda actual, manifests=None: [])
    monkeypatch.setattr(serve, "_premise_extract_waiting", lambda actual: False)
    monkeypatch.setattr(serve, "_release_epochs", lambda actual, lessons: {})
    return home, cache


def _journal(cache: Path, *rows: dict) -> None:
    (cache / "steward" / "journal.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )


def _unfinished(monkeypatch, last_attempt: float) -> None:
    monkeypatch.setattr(serve.steward, "committed_manifests", lambda actual: [{
        "run_id": "run-held", "status": "unfinished",
        "started_at": _iso(last_attempt - 10 * HOUR), "last_attempt_at": _iso(last_attempt),
    }])
    monkeypatch.setattr(serve, "_eligible_input_paths", lambda actual: [])


def _night(monkeypatch, *, target: float, mine_finished: float | None) -> None:
    """Today's mine target (and so yesterday's, a day before it) and when
    the mine last finished."""
    monkeypatch.setattr(serve, "_today_mine_target", lambda cache, now, home=None: target)
    monkeypatch.setattr(serve, "_day_target", lambda now, days, home=None: target + days * 24 * HOUR)
    monkeypatch.setattr(
        serve.miner, "last_run_iso",
        lambda: None if mine_finished is None else _iso(mine_finished),
    )


def _completed(monkeypatch, *starts: float, last_run: float | None = None) -> None:
    monkeypatch.setattr(serve.steward, "committed_manifests", lambda actual: [
        {"run_id": f"run-{n}", "status": "complete", "started_at": _iso(start)}
        for n, start in enumerate(starts)
    ])
    finished = last_run if last_run is not None else max(starts) + HOUR
    monkeypatch.setattr(serve.steward, "last_run_iso", lambda actual: _iso(finished))


def _one_new_lesson(monkeypatch, tmp_path: Path, committed: float) -> None:
    path = tmp_path / "home" / "lrn-0cad0001.md"
    monkeypatch.setattr(serve, "_eligible_input_paths", lambda actual: [path])
    monkeypatch.setattr(serve, "_input_commit_epoch", lambda actual, p: committed)


# ------------------------------------------------- 1. unfinished: 2 h retry


def test_an_unfinished_run_is_due_two_hours_and_a_second_after_its_attempt(tmp_path, monkeypatch):
    """Would catch: the 20-hour (now 12-hour) `steward.cooldown_secs` still
    applied to an unfinished run, so a held run waits a day after the user
    logged in again."""
    home, cache = _home(tmp_path, monkeypatch)
    attempt = NOW - steward.RETRY_SECS - 1
    _unfinished(monkeypatch, attempt)
    _journal(cache, {"ts": _iso(attempt), "run_id": "run-held", "status": "attempt-start"})
    assert serve._steward_is_due(home, cache, NOW) is True
    # the same run a minute inside its retry interval waits (the control)
    assert serve._steward_is_due(home, cache, attempt + steward.RETRY_SECS - 60) is False


def test_an_unfinished_run_one_hour_after_its_attempt_is_not_due(tmp_path, monkeypatch):
    """The cache attempt journal is the clock: its attempt an hour ago holds
    the run although the committed stamp (an older attempt) is three hours
    old. Would catch: the journal check dropped, so a run is retried on the
    committed stamp alone, or on every tick."""
    home, cache = _home(tmp_path, monkeypatch)
    _unfinished(monkeypatch, NOW - 3 * HOUR)
    _journal(cache, {"ts": _iso(NOW - HOUR), "run_id": "run-held", "status": "attempt-start"})
    assert serve._steward_is_due(home, cache, NOW) is False
    # control: the same state an hour and a second later is due
    assert serve._steward_is_due(home, cache, NOW + HOUR + 1) is True


def test_a_committed_attempt_newer_than_the_cache_journal_still_holds_the_run(
    tmp_path, monkeypatch
):
    """The clock is the later of the two: a cache journal whose newest
    attempt is three hours old (an attempt made from another cache) does not
    make a run retried an hour after its committed attempt. Would catch: the
    journal read as the whole clock."""
    home, cache = _home(tmp_path, monkeypatch)
    _unfinished(monkeypatch, NOW - HOUR)
    _journal(cache, {"ts": _iso(NOW - 3 * HOUR), "run_id": "run-held", "status": "attempt-start"})
    assert serve._steward_is_due(home, cache, NOW) is False
    assert serve._steward_is_due(home, cache, NOW + HOUR) is True  # control


def test_with_the_cache_lost_the_committed_attempt_is_the_retry_clock(tmp_path, monkeypatch):
    home, cache = _home(tmp_path, monkeypatch)
    _unfinished(monkeypatch, NOW - HOUR)
    assert serve._steward_is_due(home, cache, NOW) is False
    assert serve._steward_is_due(home, cache, NOW - HOUR + steward.RETRY_SECS) is True


def _waiting_run(monkeypatch, *, started: float, last_attempt: float, waiting: bool) -> None:
    """One unfinished run; `waiting` says whether its only open work is
    decisions the ledger refused (`steward._waiting_on_ledger`)."""
    monkeypatch.setattr(serve.steward, "committed_manifests", lambda actual: [{
        "run_id": "run-waiting", "status": "unfinished",
        "started_at": _iso(started), "last_attempt_at": _iso(last_attempt),
    }])
    monkeypatch.setattr(serve.steward, "_waiting_on_ledger", lambda manifest: waiting)


def test_a_run_waiting_on_the_ledger_does_not_hold_new_work_past_its_slot(
    tmp_path, monkeypatch
):
    """General review 2026-12-04 M1: a run whose only open work is a
    decision the ledger refused waits up to seven days. Before, any open run
    made the due check answer only the two-hour retry, and the run selected
    nothing new. Now the night's new work is due beside it, and the job is
    told to select it; a run with other open work still holds it (control)."""
    home, cache = _home(tmp_path, monkeypatch)
    _night(monkeypatch, target=NOW - 2 * HOUR, mine_finished=NOW - HOUR)
    _one_new_lesson(monkeypatch, tmp_path, committed=NOW - 30 * 60)
    # the waiting run took yesterday's slot and was re-driven an hour ago
    _waiting_run(monkeypatch, started=NOW - 26 * HOUR, last_attempt=NOW - HOUR, waiting=True)
    assert serve._steward_is_due(home, cache, NOW) is True
    assert serve._steward_selects_new(home, cache, NOW) is True
    # control: the same run with open work of its own blocks until its retry
    _waiting_run(monkeypatch, started=NOW - 26 * HOUR, last_attempt=NOW - HOUR, waiting=False)
    assert serve._steward_is_due(home, cache, NOW) is False


def test_a_retry_of_a_waiting_run_selects_nothing_new_before_the_slot(tmp_path, monkeypatch):
    """The two-hourly retry of a waiting run re-drives its refused decision
    only: a lesson mined after tonight's run waits for tomorrow's slot, as it
    would with no run open."""
    home, cache = _home(tmp_path, monkeypatch)
    _night(monkeypatch, target=NOW - 20 * HOUR, mine_finished=NOW - 19 * HOUR)
    _one_new_lesson(monkeypatch, tmp_path, committed=NOW - HOUR)
    # the waiting run took tonight's slot; its last re-drive was 3 h ago
    _waiting_run(monkeypatch, started=NOW - 19 * HOUR, last_attempt=NOW - 3 * HOUR, waiting=True)
    assert serve._steward_is_due(home, cache, NOW) is True, "the retry is due"
    assert serve._steward_selects_new(home, cache, NOW) is False
    # control: once the next night's slot opens the same lesson is selected
    _night(monkeypatch, target=NOW - 2 * HOUR, mine_finished=NOW - HOUR)
    assert serve._steward_selects_new(home, cache, NOW) is True


def test_the_retry_interval_is_the_miners_attempt_cooldown():
    assert steward.RETRY_SECS == serve.miner.ATTEMPT_COOLDOWN_SECS


# ---------------------------------------------------- 2. new work: nightly


def test_new_work_is_due_after_the_nights_mine_not_twenty_hours_after_the_last_run(
    tmp_path, monkeypatch
):
    """A run that started 13 h ago and finished 6 h ago (it was retried), and
    a lesson mined since: due once tonight's mine has finished. Would catch:
    the old rule (last run + cooldown), which holds it for 6 more hours and
    makes every run drift earlier."""
    home, cache = _home(tmp_path, monkeypatch)
    _completed(monkeypatch, NOW - 13 * HOUR, last_run=NOW - 6 * HOUR)
    _one_new_lesson(monkeypatch, tmp_path, committed=NOW - HOUR)
    # positive control: before the mine has finished (and inside the grace
    # after its target) tonight's slot is not open and the last run took
    # yesterday's, so nothing is due
    _night(monkeypatch, target=NOW - 2 * HOUR, mine_finished=NOW - 26 * HOUR)
    assert serve._steward_is_due(home, cache, NOW) is False
    _night(monkeypatch, target=NOW - 2 * HOUR, mine_finished=NOW - HOUR)
    assert serve._steward_is_due(home, cache, NOW) is True


def test_a_mine_that_never_finishes_opens_the_slot_three_hours_after_its_target(
    tmp_path, monkeypatch
):
    home, cache = _home(tmp_path, monkeypatch)
    # the last run took yesterday's slot (its target was 27 h ago)
    _completed(monkeypatch, NOW - 26 * HOUR)
    _one_new_lesson(monkeypatch, tmp_path, committed=NOW - 20 * HOUR)
    target = NOW - serve.STEWARD_MINE_GRACE_SECS
    _night(monkeypatch, target=target, mine_finished=None)
    assert serve._steward_is_due(home, cache, target + serve.STEWARD_MINE_GRACE_SECS - 1) is False
    assert serve._steward_is_due(home, cache, target + serve.STEWARD_MINE_GRACE_SECS) is True


def test_a_run_tonight_takes_the_slot_until_tomorrows_mine(tmp_path, monkeypatch):
    """No second run the same night, whatever arrives: a lesson mined after
    tonight's run waits for tomorrow's slot. Control: the same lesson with
    the last run before tonight's target is due."""
    home, cache = _home(tmp_path, monkeypatch)
    _night(monkeypatch, target=NOW - 20 * HOUR, mine_finished=NOW - 19 * HOUR)
    _one_new_lesson(monkeypatch, tmp_path, committed=NOW - HOUR)
    _completed(monkeypatch, NOW - 21 * HOUR)
    assert serve._steward_is_due(home, cache, NOW) is True  # control
    _completed(monkeypatch, NOW - 19 * HOUR)
    assert serve._steward_is_due(home, cache, NOW) is False


def test_a_second_start_waits_for_the_minimum_gap(tmp_path, monkeypatch, noted):
    """A hand run at 5 h ago (before tonight's slot opened at 1 h ago): the
    night's run waits until `cooldown_secs` after that start. Would catch:
    the minimum gap deleted, so two runs start hours apart."""
    home, cache = _home(tmp_path, monkeypatch)
    _night(monkeypatch, target=NOW - 2 * HOUR, mine_finished=NOW - HOUR)
    _one_new_lesson(monkeypatch, tmp_path, committed=NOW - 30 * 60)
    _completed(monkeypatch, NOW - 5 * HOUR)
    gap = 43200
    assert serve._steward_is_due(home, cache, NOW) is False
    assert serve._steward_is_due(home, cache, NOW + 60) is False
    # S-NEXT-usage: the slot that was open says once what kept it from being taken
    assert noted["steward.cooldown_secs"] == [(gap, 5 * HOUR, 5 * HOUR, True, 1, "runs", "waits")]
    assert serve._steward_is_due(home, cache, NOW - 5 * HOUR + gap) is True
    # the gap is the setting, not a constant
    (home / "config.yaml").write_text(
        "steward:\n  enabled: true\n  cooldown_secs: 3600\n", encoding="utf-8"
    )
    assert serve._steward_is_due(home, cache, NOW) is True


def _lesson_file(tmp_path: Path, deferred_until: str | None) -> Path:
    """A real lesson record file, older than the last run, through the real
    record parser: `_deferral_due_epochs` is NOT stubbed (gate r1 MINOR 3)."""
    record = Record.create(
        type="behavior", scope="skill:s", source="session", kind="anti-pattern",
        trigger="About to restart the cadence fixture.",
        instruction="Wait for the night's slot.", record_id="lrn-0cad0001",
    )
    if deferred_until is not None:
        record.set_deferred_until(deferred_until)
    path = tmp_path / "home" / "lrn-0cad0001.md"
    record.write(path)
    return path


def _utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds")


@pytest.mark.parametrize(
    ("deferred_until", "due"),
    [
        (None, False),  # control: no deferral, an old record -- not new work
        ("came-due", True),  # came due 10 h ago, after the last start 25 h ago
        ("future", False),  # still deferred: not new work yet
        ("before-start", False),  # came due before the last start: that run saw it
    ],
)
def test_a_deferral_that_came_due_since_the_last_run_is_new_work(
    tmp_path, monkeypatch, deferred_until, due
):
    """An eligible lesson whose record is older than the last run, and whose
    deferral came due after that run's start: due. Driven through the real
    record file and `_deferral_due_epochs` (its parse, `chrono.to_dt` and
    the `<= now` test). Would catch: a due deferral never counted, or a
    future one counted early."""
    home, cache = _home(tmp_path, monkeypatch)
    _night(monkeypatch, target=NOW - 2 * HOUR, mine_finished=NOW - HOUR)
    _completed(monkeypatch, NOW - 25 * HOUR)
    stamp = {
        None: None,
        "came-due": _utc(NOW - 10 * HOUR),
        "future": _utc(NOW + 10 * HOUR),
        "before-start": _utc(NOW - 30 * HOUR),
    }[deferred_until]
    path = _lesson_file(tmp_path, stamp)
    monkeypatch.setattr(serve, "_eligible_input_paths", lambda actual: [path])
    monkeypatch.setattr(serve, "_input_commit_epoch", lambda actual, p: NOW - 40 * HOUR)
    if stamp is not None:  # positive control: the record really carries it
        assert Record.from_path(path).deferred_until is not None
    assert serve._steward_is_due(home, cache, NOW) is due


# -------------------------------------------------------- 3. the preview


def test_the_heartbeat_preview_names_the_instant_the_unfinished_run_becomes_due(
    tmp_path, monkeypatch
):
    """Would catch: the preview reading `steward.last-run` (the last
    COMPLETED run) and the cooldown, which printed "now" for a run the
    predicate held, or a time 20 h off."""
    home, cache = _home(tmp_path, monkeypatch)
    attempt = NOW - HOUR
    _unfinished(monkeypatch, attempt)
    _journal(cache, {"ts": _iso(attempt), "run_id": "run-held", "status": "attempt-start"})
    monkeypatch.setattr(serve.steward, "last_run_iso", lambda actual: _iso(NOW - 30 * HOUR))
    monkeypatch.setattr(serve, "_today_mine_target", lambda cache_, now, home=None: now + 60)

    preview = serve._describe_next(home, cache, NOW)
    steward_at = preview.split("steward at ", 1)[1].split(" ", 1)[0]
    instant = datetime.fromisoformat(steward_at).timestamp()
    assert instant == attempt + steward.RETRY_SECS
    assert "retry" in preview
    # the predicate agrees, to the second
    assert serve._steward_is_due(home, cache, instant - 1) is False
    assert serve._steward_is_due(home, cache, instant) is True


def _tomorrow_noon() -> float:
    """Noon of the calendar day after NOW's, local time -- computed here,
    independently of `serve._day_target`."""
    local = time.localtime(NOW)
    return time.mktime((local.tm_year, local.tm_mon, local.tm_mday + 1, 12, 0, 0, 0, 0, -1))


def _completed_run_journal(cache: Path, start: float) -> float:
    """A completed run's journal as the steward really writes it: the
    attempt-start, the end row stamped like `steward.last-run`, then the
    recompile and push rows a few seconds later (gate r1 MAJOR 1: the first
    preview test had no rows after the end row). Answers the end stamp."""
    end = start + 600
    _journal(
        cache,
        {"ts": _iso(start), "run_id": "run-done", "status": "attempt-start"},
        {"ts": _iso(end), "run_id": "run-done", "status": "applied"},
        {"ts": _iso(end + 2), "run_id": "run-done", "status": "recompile"},
        {"ts": _iso(end + 5), "run_id": "run-done", "status": "push", "ok": True},
    )
    return end


def _steward_preview(home: Path, cache: Path) -> tuple[float, str]:
    preview = serve._describe_next(home, cache, NOW)
    part = preview.split("steward at ", 1)[1].split("; overseer ", 1)[0]
    when, why = part.split(" ", 1)
    return datetime.fromisoformat(when).timestamp(), why


def _tonight_done(monkeypatch) -> None:
    """Tonight's mine target 2 h ago and the mine finished after it, so
    tonight's slot is open; every other day's target is noon + 6 h of that
    day (always later than NOW + 11 h for tomorrow, whatever the zone)."""
    target = NOW - 2 * HOUR
    monkeypatch.setattr(serve, "_today_mine_target", lambda cache_, now, home=None: target)
    monkeypatch.setattr(serve.miner, "last_run_iso", lambda: _iso(target + 600))
    monkeypatch.setattr(serve, "_target_for", lambda when, home=None: when + 6 * HOUR)


def test_the_preview_after_a_completed_run_names_the_next_nights_slot(tmp_path, monkeypatch):
    """Tonight's run started an hour ago and completed (its push row came
    after its last-run stamp): the preview names tomorrow's mine target, to
    the second. Would catch: the run read as unfinished because a push row
    is newer than `steward.last-run` (gate r1 MAJOR 1, "retry its
    unfinished run" after almost every run); tomorrow's slot replaced by
    `now` or by `start + 12 h` (gate r1 MINOR 4)."""
    home, cache = _home(tmp_path, monkeypatch)
    start = NOW - HOUR
    end = _completed_run_journal(cache, start)
    monkeypatch.setattr(serve.steward, "last_run_iso", lambda actual: _iso(end))
    _tonight_done(monkeypatch)

    instant, why = _steward_preview(home, cache)
    assert why == "after the night's mine, when there is work"
    assert "retry" not in why
    expected = _tomorrow_noon() + 6 * HOUR
    assert expected > start + 43200  # the slot, not the gap, decides here
    assert instant == expected


def test_the_preview_waits_for_the_minimum_gap_when_it_is_later_than_tomorrows_slot(
    tmp_path, monkeypatch
):
    """Control for the `max`: with a 48 h minimum gap, the gap (start + 48 h)
    is later than tomorrow's slot (at most 42 h after NOW in any zone), and
    the preview names the gap."""
    home, cache = _home(tmp_path, monkeypatch, cooldown=48 * 3600)
    start = NOW - HOUR
    end = _completed_run_journal(cache, start)
    monkeypatch.setattr(serve.steward, "last_run_iso", lambda actual: _iso(end))
    _tonight_done(monkeypatch)

    instant, why = _steward_preview(home, cache)
    assert _tomorrow_noon() + 6 * HOUR < start + 48 * 3600
    assert instant == start + 48 * 3600
    assert why == "after the night's mine, when there is work"


def test_a_run_retried_to_completion_just_now_holds_the_next_for_the_cache_interval(
    tmp_path, monkeypatch
):
    """A run that started last night, was held, and completed on a retry 35
    minutes ago: tonight's slot is open and the minimum gap has passed, but
    the cache test holds every run two hours after the newest attempt row
    (its push row), so the preview names that instant, not "now". The
    predicate agrees to the second."""
    home, cache = _home(tmp_path, monkeypatch)
    start = NOW - 26 * HOUR
    retry = NOW - 40 * 60
    end = retry + 300
    _journal(
        cache,
        {"ts": _iso(start), "run_id": "run-late", "status": "attempt-start"},
        {"ts": _iso(start + 60), "run_id": "run-late", "status": "partial"},
        {"ts": _iso(retry), "run_id": "run-late", "status": "attempt-start"},
        {"ts": _iso(end), "run_id": "run-late", "status": "applied"},
        {"ts": _iso(end + 5), "run_id": "run-late", "status": "push", "ok": True},
    )
    _completed(monkeypatch, start, last_run=end)
    _one_new_lesson(monkeypatch, tmp_path, committed=NOW - HOUR)
    _tonight_done(monkeypatch)

    instant, why = _steward_preview(home, cache)
    assert why == "after the night's mine, when there is work"
    assert instant == end + 5 + steward.RETRY_SECS
    assert serve._steward_is_due(home, cache, instant - 1) is False
    assert serve._steward_is_due(home, cache, instant) is True


def test_the_preview_names_the_retry_of_a_new_run_that_did_not_complete(tmp_path, monkeypatch):
    """After a completed run, a new run starts and is held (its end row is
    `partial`, then its push row): it is unfinished, and the retry is two
    hours after its newest attempt row (the push), where the cache test
    stops holding it. Control for MAJOR 1's fix: the attempt-start of the
    new run is newer than the last completed run."""
    home, cache = _home(tmp_path, monkeypatch)
    first = NOW - 26 * HOUR
    end = first + 600
    held = NOW - 30 * 60
    _journal(
        cache,
        {"ts": _iso(first), "run_id": "run-done", "status": "attempt-start"},
        {"ts": _iso(end), "run_id": "run-done", "status": "applied"},
        {"ts": _iso(end + 5), "run_id": "run-done", "status": "push", "ok": True},
        {"ts": _iso(held), "run_id": "run-held", "status": "attempt-start"},
        {"ts": _iso(held + 30), "run_id": "run-held", "status": "partial"},
        {"ts": _iso(held + 35), "run_id": "run-held", "status": "push", "ok": True},
    )
    monkeypatch.setattr(serve.steward, "last_run_iso", lambda actual: _iso(end))
    _tonight_done(monkeypatch)

    instant, why = _steward_preview(home, cache)
    assert why == "to retry its unfinished run"
    assert instant == held + 35 + steward.RETRY_SECS
    # the predicate agrees, to the second (its committed stamp is the start)
    _unfinished(monkeypatch, held)
    assert serve._steward_is_due(home, cache, instant - 1) is False
    assert serve._steward_is_due(home, cache, instant) is True


# ------------------------------------------------------- 4. the hold notice


def test_the_hold_notice_names_the_retry_time_and_the_login_fix():
    """Would catch: the old words ("it retries on its next attempt"), which
    named neither when (20 h away) nor what to type."""
    cause = "Failed to authenticate: OAuth session expired and could not be refreshed"
    text = steward.hold_notice_text("run-c5fa4e3c0a78", cause, now=NOW)
    retry = datetime.fromtimestamp(NOW + steward.RETRY_SECS).astimezone()
    assert retry.strftime("%Y-%m-%d %H:%M") in text
    assert "every 2 h while the cause lasts" in text
    assert "`claude`, then `/login`" in text
    assert cause in text
    # another environment cause keeps its cause line and no login advice
    other = steward.hold_notice_text("run-x", "model not found", now=NOW)
    assert "model not found" in other and "/login" not in other
    assert retry.strftime("%Y-%m-%d %H:%M") in other


def test_the_login_class_is_the_auth_half_of_the_environment_class():
    for text in (
        "Failed to authenticate: OAuth session expired and could not be refreshed",
        "API Error: 401 authentication_error",
        "Not logged in · Please run /login",
    ):
        assert failure_class.is_login_failure(text), text
        assert failure_class.classify("exit", text) == "environment", text
    for text in ("model not found", "credit balance is too low", "overloaded"):
        assert not failure_class.is_login_failure(text), text


def test_the_runner_sends_the_new_words_once(tmp_path, monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(
        steward.overseer_notify, "send",
        lambda home, cue, summary, ids, **kw: sent.append(summary),
    )
    steward._notify_environment_hold(tmp_path, "run-x", "Failed to authenticate: OAuth expired")
    assert len(sent) == 1
    assert "It tries again after" in sent[0] and "/login" in sent[0]


# ------------------------------------------- 5. the census in the scheduler


def _tick_with(monkeypatch, tmp_path: Path, *, premises: bool, steward_due: bool) -> list[str]:
    """One real `_run_tick` with every job stubbed; answers the order of the
    jobs that ran and the census calls (gate r1 MINOR 2: the wiring itself
    was never tested)."""
    order: list[str] = []
    monkeypatch.setattr(serve, "_mine_is_due", lambda *a, **k: False)
    monkeypatch.setattr(serve, "_overseer_is_due", lambda *a, **k: False)
    monkeypatch.setattr(serve, "_premises_is_due", lambda *a, **k: premises)
    monkeypatch.setattr(serve, "_steward_is_due", lambda *a, **k: steward_due)
    monkeypatch.setattr(
        serve, "_run_premises_job", lambda home, cache, now: order.append("premises")
    )
    monkeypatch.setattr(
        serve, "_run_steward_job",
        lambda home: order.append("steward") or steward.RunResult("idle"),
    )
    monkeypatch.setattr(
        serve, "census_stranded", lambda home, cache, now=None: order.append("census")
    )
    cache = tmp_path / "tick-cache"
    cache.mkdir(exist_ok=True)
    serve._run_tick(tmp_path / "home", cache, now=NOW, pid=os.getpid(), tick_secs=60.0)
    return order


def test_the_premises_job_takes_one_census(tmp_path, monkeypatch):
    assert _tick_with(monkeypatch, tmp_path, premises=True, steward_due=False) == [
        "premises", "census",
    ]


def test_the_steward_job_takes_one_census_after_it_runs(tmp_path, monkeypatch):
    assert _tick_with(monkeypatch, tmp_path, premises=False, steward_due=True) == [
        "steward", "census",
    ]


def test_both_jobs_take_one_census_each(tmp_path, monkeypatch):
    assert _tick_with(monkeypatch, tmp_path, premises=True, steward_due=True) == [
        "premises", "census", "steward", "census",
    ]


def test_a_tick_with_no_job_takes_no_census(tmp_path, monkeypatch):
    assert _tick_with(monkeypatch, tmp_path, premises=False, steward_due=False) == []


def test_unchanged_completed_slot_skips_manifest_and_queue_walks(tmp_path, monkeypatch):
    from support import make_home
    home = make_home(tmp_path)
    cache = tmp_path / "cache"
    cache.mkdir()
    now = time.time()
    calls = []
    def manifests(h):
        calls.append("manifests")
        return [{"status": "complete", "started_at": _iso(now - 30)}]
    monkeypatch.setattr(serve.settings, "resolve_setting", lambda h, setting: (True, "test")
                        if setting.name == "steward.enabled" else (3600, "test"))
    monkeypatch.setattr(serve.steward, "committed_manifests", manifests)
    monkeypatch.setattr(serve, "_eligible_input_paths", lambda h: calls.append("queue") or [])
    assert not serve._steward_is_due(home, cache, now)
    assert not serve._steward_is_due(home, cache, now + 60)
    assert calls == ["manifests"]
    from support import commit_all
    (home / "change").touch()
    commit_all(home, "new head")
    assert not serve._steward_is_due(home, cache, now + 61)
    assert calls == ["manifests", "manifests"]
