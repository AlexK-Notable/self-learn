"""T19 — supply_mix + the 04 §Success-metrics counters in `status --json`
(08 §8.1 O-3/O-7-revisit row: counted-not-modeled, computed from the
ledger + git on demand, no state files).

Every number here is hand-counted against the fixture — the testing-regime
audit's lesson (a formula can be swapped and labels still pass) applied
from day one.
"""

from __future__ import annotations

import json

import pytest

from self_learn import cli, records, verbs
from self_learn.ledger_ops import create_record, find_record_path, reroute_record, resolve_record
from self_learn.report import ledger_metrics, supply_mix
from support import (
    days_ago,
    git,
    make_behavior,
    make_env,
    make_knowledge,
)


@pytest.fixture(autouse=True)
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(e.ledger))
    return e


def seed_record(env, rid, *, source="teach", age_days=0, scope="skill:s", created_at=None):
    record = make_behavior(scope=scope, record_id=rid, created_at=created_at or days_ago(age_days))
    record.set_source(source)
    create_record(env.ledger, record)
    return record


class TestSupplyMix:
    def test_counts_pending_plus_resolved_by_source(self, env):
        seed_record(env, "lrn-aa000001", source="teach", age_days=1)
        seed_record(env, "lrn-aa000002", source="teach", age_days=2)
        seed_record(env, "lrn-aa000003", source="session", age_days=3)
        seed_record(env, "lrn-aa000004", source="backlog", age_days=4)
        verbs.route(env.ledger, "lrn-aa000001", dest="skill-md", no_push=True)
        verbs.reject(env.ledger, "lrn-aa000003", no_push=True)

        # hand-count: resolved records still count toward their source
        assert supply_mix(env.ledger) == {
            "teach": 2,
            "session": 1,
            "backlog": 1,
        }

    def test_empty_ledger_is_empty_mix(self, env):
        assert supply_mix(env.ledger) == {}


class TestMetrics:
    def test_time_to_triage_median_hand_counted(self, env, monkeypatch):
        # Routed after 10 days + 6 hours and rejected after 20 days + 12
        # hours, both plus 7m30s → median 369.125 hours, shown as 369.1.
        stamp = "2026-01-21T12:07:30Z"
        monkeypatch.setenv("GIT_AUTHOR_DATE", stamp)
        monkeypatch.setattr(verbs, "_now_iso", lambda: stamp)
        seed_record(env, "lrn-aa000001", created_at="2026-01-11T06:00:00Z")
        seed_record(env, "lrn-aa000002", created_at="2026-01-01T00:00:00Z")
        seed_record(env, "lrn-aa000003", age_days=99)  # still pending: excluded
        verbs.route(env.ledger, "lrn-aa000001", dest="skill-md", no_push=True)
        verbs.reject(env.ledger, "lrn-aa000002", no_push=True)

        m = ledger_metrics(env.ledger)
        assert m["time_to_triage_median_days"] == 369.125 / 24
        assert m["time_to_triage_median_hours"] == 369.1

    @pytest.mark.parametrize("imported, expected_hours", [(False, 30.0), (True, 36.0)])
    def test_first_decision_survives_a_later_move(self, env, monkeypatch, imported, expected_hours):
        rid = "lrn-aa000001"
        seed_record(env, rid, created_at="2026-01-01T00:00:00Z")
        first = "2026-01-02T12:00:00Z"
        monkeypatch.setattr(verbs, "_now_iso", lambda: first)
        if imported:
            resolve_record(env.ledger, rid, "routed", destination="skill-md", routed_at=first)
        else:
            monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-01-02T06:00:00Z")
            verbs.route(env.ledger, rid, dest="skill-md", no_push=True)
        reroute_record(env.ledger, rid, destination="reference", by="human",
                       routed_at="2026-03-02T00:00:00Z")

        # Day 60 is the move. The day-1 commit gives 30 hours, or 36
        # hours from the saved placement when the commit is missing.
        m = ledger_metrics(env.ledger)
        assert m["time_to_triage_median_days"] == expected_hours / 24
        assert m["time_to_triage_median_hours"] == expected_hours

    def test_pending_replacement_waits_for_its_own_decision(self, env, monkeypatch):
        old = "lrn-aa000001"
        seed_record(env, old, created_at="2026-01-01T00:00:00Z")
        replaced = "2026-01-01T06:00:00Z"
        monkeypatch.setenv("GIT_AUTHOR_DATE", replaced)
        monkeypatch.setattr(records, "_now_iso", lambda: replaced)
        new = verbs.replace_lesson(env.ledger, old, fact="The yield per round decides it.",
                                   because="record the fact", no_push=True).new_record_id
        assert find_record_path(env.ledger, new).parent.name == "pending"
        monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-01-02T00:00:00Z")
        verbs.reject(env.ledger, new, no_push=True)

        # The old lesson waited 6 hours and the new one waited 18.
        # Counting the replacement commit for both would give 3 hours.
        m = ledger_metrics(env.ledger)
        assert m["time_to_triage_median_days"] == 0.5
        assert m["time_to_triage_median_hours"] == 12.0

    @pytest.mark.parametrize("created_at, placed_at", [
        ("2026-01-01", "2026-01-02T00:00:00Z"),
        ("2026-01-01T00:00:00Z", "2026-01-02"),
        ("2026-01-03T00:00:00Z", "2026-01-02T00:00:00Z"),
    ])
    def test_a_wait_requires_two_usable_instants(self, env, created_at, placed_at):
        dated, unusable = "lrn-aa000001", "lrn-aa000002"
        seed_record(env, dated, created_at="2026-01-01T00:00:00Z")
        seed_record(env, unusable, created_at=created_at)
        resolve_record(env.ledger, dated, "routed", destination="skill-md",
                       routed_at="2026-01-01T04:00:00Z")
        resolve_record(env.ledger, unusable, "routed", destination="skill-md", routed_at=placed_at)

        # Only the first pair measures a wait: 4 hours, or 1/6 day.
        m = ledger_metrics(env.ledger)
        assert m["time_to_triage_median_days"] == 1 / 6
        assert m["time_to_triage_median_hours"] == 4.0

    def test_queue_health_pct_over_30d(self, env):
        seed_record(env, "lrn-aa000001", age_days=40)
        seed_record(env, "lrn-aa000002", age_days=5)
        m = ledger_metrics(env.ledger)
        assert m["pending_over_30d_pct"] == 50.0
        assert m["pending_total"] == 2

    def test_routed_and_corrected_excludes_graduations(self, env):
        # Corrective supersession of a ROUTED record counts; retirement
        # covered elsewhere is a success and must NOT (04 metric).
        seed_record(env, "lrn-aa000001", age_days=3)
        seed_record(env, "lrn-aa000002", age_days=3)
        seed_record(env, "lrn-aa000003", age_days=3)
        verbs.route(env.ledger, "lrn-aa000001", dest="skill-md", no_push=True)
        verbs.route(env.ledger, "lrn-aa000002", dest="skill-md", no_push=True)
        verbs.route(env.ledger, "lrn-aa000003", dest="skill-md", no_push=True)
        verbs.retire(env.ledger, "lrn-aa000002", covered_by="skill-md:canon", no_push=True)
        # Positive control: a no-op retirement must not satisfy exclusion.
        from self_learn.ledger_ops import find_record_path
        from self_learn.records import Record
        retired = Record.from_path(find_record_path(env.ledger, "lrn-aa000002"))
        assert retired.status == "superseded"
        assert retired.superseded_by == "covered_by:skill-md:canon"
        replacement = make_behavior(scope="skill:s", record_id="lrn-aa000009")
        create_record(env.ledger, replacement)
        verbs.supersede(env.ledger, "lrn-aa000001", "lrn-aa000009", no_push=True)

        m = ledger_metrics(env.ledger)
        assert m["routed_and_corrected"] == 1

    def test_empty_ledger_metrics_are_null_not_zero(self, env):
        # honesty: no data is "n/a", never a confident 0-days median.
        m = ledger_metrics(env.ledger)
        assert m["time_to_triage_median_days"] is None
        assert m["time_to_triage_median_hours"] is None
        assert m["pending_over_30d_pct"] is None
        assert m["routed_and_corrected"] == 0


class TestStatusJson:
    def test_status_json_carries_the_blocks(self, env, capsys, monkeypatch):
        stamp = "2026-02-10T06:00:00Z"
        monkeypatch.setenv("GIT_AUTHOR_DATE", stamp)
        monkeypatch.setattr(verbs, "_now_iso", lambda: stamp)
        seed_record(env, "lrn-aa000001", source="teach", created_at="2026-01-01T00:00:00Z")
        seed_record(env, "lrn-aa000002", source="session", age_days=1)
        verbs.route(env.ledger, "lrn-aa000001", dest="skill-md", no_push=True)
        capsys.readouterr()

        assert cli.main(["status", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["supply_mix"] == {"teach": 1, "session": 1}
        assert payload["metrics"]["routed_and_corrected"] == 0
        # Jan 1 to Feb 10 at 06:00 is 40 days + 6 hours (966 hours).
        assert payload["metrics"]["time_to_triage_median_days"] == 40.25
        assert payload["metrics"]["time_to_triage_median_hours"] == 966.0
        assert payload["metrics"]["pending_total"] == 1

    def test_fast_path_untouched(self, env, capsys):
        # 08 §7.1: --fast stays a pending/-only frontmatter scan — no git,
        # no supply mix (the pin the SessionStart budget rides on).
        assert cli.main(["status", "--fast"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert "supply_mix" not in payload
        assert "metrics" not in payload
