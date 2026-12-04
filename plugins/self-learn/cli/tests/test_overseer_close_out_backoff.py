"""A capped week's close-out that fails to write (review B m3, 2026-12-04).

The scheduler keeps a capped, unpublished week due so its close-out gets
written. If writing it raised, no journal line was left, the two-hour
cooldown never armed, and the next 60-second tick ran it again. Now the
attempt is journaled before the write and the failure after it, so the
job backs off like any failed attempt and the health view shows it failed.
"""
import time

import pytest

from self_learn import health_page, serve
from self_learn.overseer import run as overseer_run
from support import make_home
from test_overseer_run import _enabled, _fake_phases_by_label, _silence_notifications, _this_week


def test_a_failing_close_out_backs_off_and_is_shown_failed(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _fake_phases_by_label(monkeypatch, b_limit=True)
    _silence_notifications(monkeypatch)
    week = _this_week()
    real_close_out = overseer_run._close_out_if_exhausted
    monkeypatch.setattr(overseer_run, "_close_out_if_exhausted", lambda *a, **kw: (None, []))
    for _ in range(3):
        overseer_run.run(home, dry_run=False, no_push=True)
    monkeypatch.setattr(overseer_run, "_close_out_if_exhausted", real_close_out)
    assert overseer_run.week_attempts(home, week) == 3 and not overseer_run.week_closed(home, week)

    cache = overseer_run.journal_path(home).parent
    overseer_run.journal_path(home).unlink()  # only what the close-out writes counts below
    now = overseer_run.week_boundary(time.time()) + 60
    assert serve._overseer_is_due(home, cache, now)  # control: the pending close-out is due

    def refused(*a, **kw):
        raise OSError("synthetic: the ledger could not be written")

    monkeypatch.setattr(overseer_run, "_commit_failed_attempt", refused)
    with pytest.raises(OSError):
        overseer_run.run(home, dry_run=False, no_push=True)
    assert not overseer_run.week_closed(home, week)
    # the next tick does not run it again: the attempt armed the cooldown
    assert not serve._overseer_is_due(home, cache, now + 60)
    rows = overseer_run.read_journal(home)
    assert [r["status"] for r in rows] == ["close-out-attempt", "failed"]
    assert "could not be written" in rows[-1]["reason"] and rows[-1]["week"] == week
    (job,) = [j for j in health_page._jobs(cache) if j["job"] == "overseer"]
    assert job["state"] == "failed"
