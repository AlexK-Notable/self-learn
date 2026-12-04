"""D-5 and D-6 (general review 2026-12-04, steward hand-off to the
scheduler): a lesson handed back to the steward makes the steward due by
itself, and the due check settles the nightly slot before it gathers any
input, reading the committed manifests once per verified HEAD."""
from __future__ import annotations

import json

import pytest

from self_learn import serve, steward
from support import commit_all, git, make_home
from test_serve_steward_cadence import HOUR, NOW, _completed, _home, _iso, _lesson_file, _night


def _old_lesson_world(tmp_path, monkeypatch):
    home, cache = _home(tmp_path, monkeypatch)
    git(home, "init")
    git(home, "config", "user.name", "Fixture")
    git(home, "config", "user.email", "fixture@example.invalid")
    path = _lesson_file(tmp_path, None)
    commit_all(home, "old lesson")
    version = git(home, "rev-parse", "HEAD:" + path.name).stdout.strip()
    _night(monkeypatch, target=NOW - 2 * HOUR, mine_finished=NOW - HOUR)
    monkeypatch.setattr(serve, "_eligible_input_paths", lambda home: [path])
    monkeypatch.setattr(serve, "_input_commit_epoch", lambda home, path: NOW - 40 * HOUR)
    monkeypatch.setattr(serve, "_premise_review_overdue", lambda *args: False)
    return home, cache, path, version


def _run(started: float, rid: str, row: dict) -> dict:
    return {"status": "complete", "started_at": _iso(started), "packets": [{
        "inputs": [{"record": rid, "version": row.get("input_version")}],
        "dispositions": {rid: row},
    }]}


@pytest.mark.parametrize("state", ["returned", "held"])
def test_old_eligible_version_owes_a_fresh_decision(tmp_path, monkeypatch, state):
    home, cache, path, version = _old_lesson_world(tmp_path, monkeypatch)
    manifests = [_run(NOW - 25 * HOUR, path.stem, {"state": state, "input_version": version})]
    monkeypatch.setattr(serve.steward, "committed_manifests", lambda home: manifests)
    assert serve._steward_is_due(home, cache, NOW)


@pytest.mark.parametrize("state", ["returned", "held"])
def test_a_hand_back_for_another_version_or_superseded_is_not_owed(tmp_path, monkeypatch, state):
    """Controls for the test above: the same quiet night is NOT due when
    the hand-back was for an older version of the lesson, or when a later
    run decided the lesson after it."""
    home, cache, path, version = _old_lesson_world(tmp_path, monkeypatch)
    older = [_run(NOW - 25 * HOUR, path.stem, {"state": state, "input_version": "0" * 40})]
    monkeypatch.setattr(serve.steward, "committed_manifests", lambda home: older)
    assert not serve._steward_is_due(home, cache, NOW)
    superseded = [
        _run(NOW - 49 * HOUR, path.stem, {"state": state, "input_version": version}),
        _run(NOW - 25 * HOUR, path.stem, {"state": "applied", "input_version": version}),
    ]
    monkeypatch.setattr(serve.steward, "committed_manifests", lambda home: superseded)
    serve._manifest_cache = None
    assert not serve._steward_is_due(home, cache, NOW)


def test_closed_slot_skips_eligible_input_work(tmp_path, monkeypatch):
    home, cache = _home(tmp_path, monkeypatch)
    _completed(monkeypatch, NOW - 19 * HOUR)
    _night(monkeypatch, target=NOW - 20 * HOUR, mine_finished=NOW - 19 * HOUR)
    monkeypatch.setattr(serve, "_eligible_input_paths", lambda home: pytest.fail("scanned closed slot"))
    monkeypatch.setattr(serve.steward, "_reconsider_proposals",
                        lambda home: pytest.fail("reconsider read on a closed slot"))
    monkeypatch.setattr(serve.steward, "_suspected_violation_inputs",
                        lambda home: pytest.fail("violations read on a closed slot"))
    assert not serve._steward_is_due(home, cache, NOW)


# ------------------------------------------------- D-6: the manifest snapshot


def _steward_manifest(home, run_id: str, started: str) -> None:
    runs = home / "cases" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / f"{run_id}.json").write_text(json.dumps(
        {"actor": "steward", "run_id": run_id, "status": "complete", "started_at": started}),
        encoding="utf-8")


def _counting_reader(monkeypatch) -> list:
    calls: list = []
    real = steward.committed_manifests

    def counted(home):
        rows = real(home)
        calls.append((home, rows.revision, rows.complete))
        return rows
    monkeypatch.setattr(serve.steward, "committed_manifests", counted)
    return calls


def test_snapshot_is_per_ledger_and_head_and_never_caches_a_partial_read(tmp_path, monkeypatch):
    serve._manifest_cache = None
    calls = _counting_reader(monkeypatch)
    first = make_home(tmp_path / "a")
    _steward_manifest(first, "run-aaaaaaaaaaaa", "2026-12-01T00:00:00+00:00")
    commit_all(first, "a run")
    rows, verified = serve._scheduler_manifests(first, NOW)
    assert verified and [r["run_id"] for r in rows] == ["run-aaaaaaaaaaaa"]
    assert serve._scheduler_manifests(first, NOW + 60)[0] is rows
    assert len(calls) == 1
    # a new HEAD is read again
    _steward_manifest(first, "run-bbbbbbbbbbbb", "2026-12-02T00:00:00+00:00")
    commit_all(first, "second run")
    rows, verified = serve._scheduler_manifests(first, NOW + 120)
    assert verified and [r["run_id"] for r in rows] == ["run-aaaaaaaaaaaa", "run-bbbbbbbbbbbb"]
    assert len(calls) == 2
    # a different ledger never answers from the first one's snapshot
    second = make_home(tmp_path / "b")
    assert serve._scheduler_manifests(second, NOW + 180)[0] == []
    assert len(calls) == 3
    # a committed manifest that cannot be read: the read is partial, it is
    # not cached, and the next tick on the SAME head reads again
    (second / "cases" / "runs").mkdir(parents=True, exist_ok=True)
    (second / "cases" / "runs" / "run-cccccccccccc.json").write_text("{not json", encoding="utf-8")
    _steward_manifest(second, "run-dddddddddddd", "2026-12-03T00:00:00+00:00")
    commit_all(second, "one damaged run")
    rows, verified = serve._scheduler_manifests(second, NOW + 240)
    assert not verified and [r["run_id"] for r in rows] == ["run-dddddddddddd"]
    serve._scheduler_manifests(second, NOW + 300)
    assert len(calls) == 5 and calls[-1][2] is False


def test_an_open_slot_reads_the_manifests_once_for_all_its_readers(tmp_path, monkeypatch):
    """F-17 / D-6: on an open, idle slot the due check's own readers
    (eligibility, reconsider, premise inputs) answer from the scheduler's
    verified snapshot instead of walking the committed manifests again."""
    serve._manifest_cache = None
    home = make_home(tmp_path)
    _steward_manifest(home, "run-aaaaaaaaaaaa", _iso(NOW - 30 * HOUR))
    (home / "config.yaml").write_text("steward:\n  enabled: true\n", encoding="utf-8")
    commit_all(home, "a completed run")
    cache = tmp_path / "cache"
    (cache / "steward").mkdir(parents=True)
    _night(monkeypatch, target=NOW - 2 * HOUR, mine_finished=NOW - HOUR)
    monkeypatch.setattr(serve.steward, "last_run_iso", lambda actual=None: _iso(NOW - 29 * HOUR))
    reads: list = []
    real_paths = steward._manifest_paths_at_head

    def counted(home, at="HEAD"):
        reads.append(at)
        return real_paths(home, at)
    monkeypatch.setattr(steward, "_manifest_paths_at_head", counted)
    assert serve._steward_is_due(home, cache, NOW) is False
    assert len(reads) == 1, reads
    # control: without the snapshot the same readers do walk the manifests
    reads.clear()
    steward._eligible_lessons(home)
    assert reads


def test_a_lesson_still_held_is_not_owed_however_it_was_handed_back(tmp_path, monkeypatch):
    """D-5 hold control, through the real eligibility reader: a handed-back
    lesson in a real bucket makes a quiet night due; the same lesson while
    the overseer still holds it does not (it is not eligible at all)."""
    from self_learn.ledger_ops import create_record, find_record_path
    from support import make_behavior

    serve._manifest_cache = None
    home = make_home(tmp_path)
    rid = "lrn-0cad00f1"
    create_record(home, make_behavior(scope="user", record_id=rid))
    (home / "config.yaml").write_text("steward:\n  enabled: true\n", encoding="utf-8")
    commit_all(home, "an old pending lesson")
    rel = find_record_path(home, rid).relative_to(home).as_posix()
    version = git(home, "rev-parse", f"HEAD:{rel}").stdout.strip()
    cache = tmp_path / "cache"
    (cache / "steward").mkdir(parents=True)
    _night(monkeypatch, target=NOW - 2 * HOUR, mine_finished=NOW - HOUR)
    manifests = [_run(NOW - 25 * HOUR, rid, {"state": "returned", "input_version": version})]
    monkeypatch.setattr(serve.steward, "committed_manifests", lambda home: manifests)
    monkeypatch.setattr(serve.steward, "last_run_iso", lambda actual=None: _iso(NOW - 24 * HOUR))
    monkeypatch.setattr(serve, "_input_commit_epoch", lambda home, path: NOW - 40 * HOUR)
    monkeypatch.setattr(serve, "_premise_review_overdue", lambda *args: False)
    monkeypatch.setattr(serve, "_premise_extract_waiting", lambda home: False)
    assert [p.stem for p in serve._eligible_input_paths(home)] == [rid]  # control
    assert serve._steward_is_due(home, cache, NOW)
    monkeypatch.setattr(serve.steward.cases, "held_lessons", lambda home: {rid})
    assert serve._eligible_input_paths(home) == []
    assert not serve._steward_is_due(home, cache, NOW)
