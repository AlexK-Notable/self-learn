"""Regression cases from the general review of the worker run path."""

from self_learn import worker
from test_worker import MERGE_NO_SHAS, env, sdk_fake_worker, seed_pending, shim_writes
from test_repair import _write_script


def test_edit_during_session_declines_plain_and_merge(env, sdk_fake_worker, monkeypatch):
    seed_pending(env)
    edited = seed_pending(env, "lrn-0000bbbb")
    record = env.proposals.parent / "pending" / f"{edited}.md"
    merge = worker.stage_dir() / "merge-0000cccc.yaml"
    script = "\n".join([
        shim_writes(env, edited),
        _write_script(merge, MERGE_NO_SHAS),
        _write_script(record, record.read_text() + "\nA revised paragraph.\n"),
    ])
    monkeypatch.setenv("CLAUDE_SHIM_SCRIPT", script)
    result = worker.run(env.home)
    assert "A revised paragraph." in record.read_text()
    assert set(result.not_installed) == {edited + ".yaml", merge.name}
    assert not list(env.proposals.glob("*.yaml"))


def test_uncompilable_hook_never_lands(env, sdk_fake_worker, monkeypatch):
    from support import hook_proposal_fields, make_knowledge
    from self_learn.ledger_ops import create_record
    from test_repair import _dump, _valid_trace

    record = make_knowledge(scope="skill:s")
    create_record(env.home, record)
    data = _valid_trace(env, destination="hook", alternates=["claude-md"])
    data.update(hook_proposal_fields())
    staged = worker.stage_dir() / f"{record.id}.yaml"
    monkeypatch.setenv("CLAUDE_SHIM_SCRIPT", _write_script(staged, _dump(data)))
    result = worker.run(env.home)
    assert staged.name in result.invalid_deleted
    assert not (env.proposals / staged.name).exists()
    assert not worker._read_install_journal()

    # A worker from before the fix copied the draft before its stamp failed.
    from self_learn.normalize import sha_anchor
    from support import commit_all

    dest = env.proposals / staged.name
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(_dump(data))
    commit_all(env.home, "reconciled interrupted worker draft")
    worker._write_install_journal({dest: sha_anchor(dest.read_text())})
    worker.run(env.home)
    assert not dest.exists()
    assert dest not in worker._read_install_journal()


def test_repeated_refusals_free_the_slot_and_retry_automatically(env, sdk_fake_worker, monkeypatch):
    from test_repair import _dump, _valid_trace

    older = seed_pending(env, created_at="2025-01-01T00:00:00Z")
    newer = seed_pending(env, "lrn-0000bbbb", created_at="2025-02-01T00:00:00Z")
    draft = env.proposals / f"{older}.yaml"
    draft.parent.mkdir(exist_ok=True)
    draft.write_text(_dump(_valid_trace(env)))
    monkeypatch.setattr(worker, "batch_cap", lambda home: 1)
    monkeypatch.setenv("CLAUDE_SHIM_SCRIPT", shim_writes(env, older))
    for _ in range(3):
        assert draft.name in worker.run(env.home).not_installed
    assert worker._enumerate(env.home)[0][0].record.id == newer
    assert worker.fast_status(env.home)["buckets"][0]["analysis_backoff"] == [older]
    now = worker.time.time()
    with monkeypatch.context() as patch:
        patch.setattr(worker.time, "time", lambda: now + 86401)
        patch.setattr(worker, "batch_cap", lambda home: 2)
        assert [e.record.id for e in worker._enumerate(env.home)[0]] == [newer, older]
    draft.unlink()
    assert worker._enumerate(env.home)[0][0].record.id == older


def test_worker_retries_one_transient_call(env, monkeypatch):
    from self_learn import invocation, model_failures
    from test_repair import _dump, _valid_trace

    rid = seed_pending(env)
    calls = []
    def session(spec):
        calls.append(spec.surface)
        if len(calls) == 1:
            return invocation.Outcome(False, 1, "", "529 overloaded", "exit")
        (worker.stage_dir() / f"{rid}.yaml").write_text(_dump(_valid_trace(env)))
        return invocation.Outcome(True, 0, "", "", None)

    monkeypatch.setattr(invocation, "write_session", session)
    waits = []
    monkeypatch.setattr(model_failures, "backoff", lambda: waits.append(1))
    assert worker.run(env.home).proposed == [rid]
    assert calls == ["worker", "worker"]
    assert waits == [1]


def test_due_mine_with_no_new_landings_reschedules_worker(env, monkeypatch):
    import os
    import time
    from self_learn import miner, serve

    seed_pending(env)
    worker._write_failure_count(1)
    monkeypatch.setattr(serve, "_due_or_hold", lambda job, home, cache, now, check: job == "mine" or (job == "worker" and check()))
    monkeypatch.setattr(serve, "_run_mine_job", lambda home: miner.MineResult(status="ok"))
    monkeypatch.setattr(serve, "_run_worker_job", lambda home: worker.RunResult(status="ok"))
    jobs = serve._run_tick(env.home, worker.cache_dir(), now=time.time(), pid=os.getpid(), tick_secs=60)
    assert [job.name for job in jobs] == ["mine", "worker"]
