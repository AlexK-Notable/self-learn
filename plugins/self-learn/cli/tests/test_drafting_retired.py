"""S-NEXT-a2. Default installations review lessons without a drafting job."""
import json
import time

import pytest

from self_learn import cli, miner, provider, serve, settings, steward, telemetry, worker
from self_learn.usage import db, report
from support import commit_all, make_home, proposal_dict
from test_usage_db import journal, run_row
from test_worker import Env, seed_pending, write_proposal


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(path))
    return path


def test_manual_doors_refuse_before_spawning_or_recording(home, monkeypatch, capsys):
    monkeypatch.delenv("SELF_LEARN_WORKER_AUTOKICK")
    monkeypatch.setattr(worker, "_open_window", lambda *a, **kw: pytest.fail("spawn"))
    monkeypatch.setattr(worker, "_run_job", lambda *a, **kw: pytest.fail("ran"))
    for verb in ("kick", "run"):
        assert cli.main(["worker", verb]) == cli.EXIT_HELD
        message = capsys.readouterr().err
        assert "retired" in message and "worker.enabled" in message
        assert cli.main(["worker", verb, "--json"]) == cli.EXIT_HELD
        assert json.loads(capsys.readouterr().out)["outcome"] == "retired"
    assert worker.kick(home) == "disabled"
    assert worker.run(home).status == "retired"
    assert not db.path(home).exists()
    assert settings.by_name("worker.enabled").tier == "C"


@pytest.mark.parametrize("enabled", [False, True])
def test_nightly_comparison_is_independent_of_drafting(tmp_path, monkeypatch, enabled):
    env = Env(tmp_path)
    home = env.home
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    rid = seed_pending(env, "lrn-0000aaaa")
    write_proposal(home, rid, proposal_dict())
    commit_all(home, "proposal")
    assert cli.main(["route", rid, "--no-push"]) == 0
    other = seed_pending(env, "lrn-0000bbbb")
    if enabled:
        (home / "config.yaml").write_text("worker:\n  enabled: true\n")
        commit_all(home, "restore drafting")
    cache = worker.cache_dir(home)
    (cache / "worker.dirty").touch()
    monkeypatch.setattr(serve, "_mine_is_due", lambda *a, **kw: True)
    monkeypatch.setattr(serve, "_steward_is_due", lambda *a, **kw: True)
    monkeypatch.setattr(serve, "_run_steward_job", lambda h: steward.RunResult("idle"))
    monkeypatch.setattr(serve, "_run_worker_job", lambda h: worker.RunResult("ok"))
    if not enabled:
        monkeypatch.setattr(worker, "retry_due", lambda h: pytest.fail("polled retired job"))
    for landed in ([other], []):
        monkeypatch.setattr(serve, "_run_mine_job", lambda h: miner.MineResult("ok", landed=landed))
        jobs = serve._run_tick(home, cache, now=time.time(), pid=42, tick_secs=60)
        names = [j.name for j in jobs]
        assert "mine" in names and "steward" in names
        assert ("worker" in names) == enabled
        pairs = [(e["record"], e["origin"]) for e in telemetry.read_events(home)
                 if e.get("basis") == "title-token-overlap"]
        assert pairs == [(rid, other)]
    assert not (cache / "worker.last-run").exists()
    if not enabled:
        assert "worker" not in report.status(home)["jobs"]


def test_status_has_no_stale_drafting_alarm(tmp_path, monkeypatch):
    env = Env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.home))
    seed_pending(env, "lrn-0000bbbb")
    for status in (cli.status_fast_data, cli.status_json):
        data = status(env.home)
        assert data["total_pending"] == 1
        assert not data.get("staleness_alarm")
        assert data["worker_enabled"] is False


def test_usage_keeps_old_costs_and_labels_retirement(home, capsys):
    db.save(home, [run_row(job="worker")])
    journal(home, {"job": "worker", "status": "job-finished", "started_at": time.time() + 60})
    assert report.render(home, as_json=False) == 0
    out = capsys.readouterr().out
    assert "worker" in out and "retired" in out
    found = report.status(home)
    assert found["jobs"]["worker"]["runs"] == 1
    assert found["retired_jobs"] == ["worker"]
    assert "worker" not in found["not_recorded"]
    with settings.override("worker.enabled", True):
        assert report.status(home)["not_recorded"] == {"worker": 1}
    assert any("retired" in d and v == "OK" for v, _, d in report.doctor_rows(home))


def test_doctor_skips_both_retired_surfaces(home):
    (home / "config.yaml").write_text("provider:\n  name: bedrock\n")
    rows = provider.preflight(home)
    for surface in ("worker", "worker-repair"):
        checks = [r for r in rows if r.surface == surface]
        assert checks and all(r.verdict == "SKIP" and "retired" in r.detail for r in checks)
    assert any(r.surface == "steward" for r in rows)


def test_overseer_is_told_to_name_its_own_destination(tmp_path):
    from self_learn.overseer import formats

    instructions = (formats.write(tmp_path, "B") / "README.md").read_text()
    assert "Write `dest` on every `route`" in instructions


def test_obsolete_proposal_does_not_promise_a_worker_run():
    from self_learn import ledger_ops

    with pytest.raises(ledger_ops.ProposalError) as exc:
        ledger_ops.validate_proposal(proposal_dict(auto_trace=False))
    assert "--dest" in str(exc.value) and "worker kick" not in str(exc.value)


def test_nightly_comparison_reads_each_routed_record_once(tmp_path, monkeypatch):
    env = Env(tmp_path)
    home = env.home
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    rid = seed_pending(env, "lrn-0000aaaa")
    write_proposal(home, rid, proposal_dict())
    commit_all(home, "proposal")
    assert cli.main(["route", rid, "--no-push"]) == 0
    for other in ("lrn-0000bbbb", "lrn-0000cccc"):
        seed_pending(env, other)
    read = worker._read_resolved
    seen = []

    def counted(path):
        seen.append(path.stem)
        return read(path)

    monkeypatch.setattr(worker, "_read_resolved", counted)
    worker.compare_pending_titles(home)
    assert seen == [rid]
    assert {e["origin"] for e in telemetry.read_events(home)
            if e.get("basis") == "title-token-overlap"} == {"lrn-0000bbbb", "lrn-0000cccc"}


def test_route_without_a_proposal_needs_a_destination(tmp_path, monkeypatch, capsys):
    import test_route_cli

    env = test_route_cli.Env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.home))
    record = test_route_cli.seed_pending(env)
    assert cli.main(["route", record.id]) == 1
    refusal = capsys.readouterr().err
    assert "no proposal" in refusal and "name a destination" in refusal and "--dest" in refusal
    assert env.pending(record.id).is_file()
    assert not env.resolved(record.id).exists()
