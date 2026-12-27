"""Regression cases from the general review of the worker run path."""

from drafting_rollback import drafting_suite  # noqa: F401
import pytest

from self_learn import worker
from test_usage_limits import noted  # noqa: F401
from test_worker import MERGE_NO_SHAS, env, sdk_fake_worker, seed_pending, shim_writes
from test_repair import _write_script


@pytest.mark.parametrize("merge", [False, True])
def test_unreadable_draft_preserves_bytes_and_journal(env, sdk_fake_worker, monkeypatch, merge):
    from pathlib import Path

    rid = seed_pending(env)
    if merge:
        seed_pending(env, "lrn-0000bbbb")
    dest = env.proposals / ("merge-0000cccc.yaml" if merge else f"{rid}.yaml")
    dest.parent.mkdir(exist_ok=True)
    dest.write_text("draft: still being edited\n")
    journal = {dest: "previous install"}
    worker._write_install_journal(journal)
    script = _write_script(worker.stage_dir() / dest.name, MERGE_NO_SHAS) if merge else shim_writes(env, rid)
    monkeypatch.setenv("CLAUDE_SHIM_SCRIPT", script)
    read_text = Path.read_text

    def unreadable(path, *args, **kwargs):
        if path == dest:
            raise PermissionError("cannot read draft")
        return read_text(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", unreadable)
        result = worker.run(env.home)
    assert dest.read_text() == "draft: still being edited\n"
    assert result.not_installed == [dest.name]
    assert worker._read_install_journal() == journal
    assert rid not in worker._recent_refusals(env.home)
    assert "unreadable" in worker._p("worker.log").read_text()


@pytest.mark.parametrize("interrupted", [True, False])
def test_scheduled_retry_after_interruption_or_omission_is_bounded(env, monkeypatch, interrupted):
    from test_repair import _dump, _valid_trace

    first = seed_pending(env)
    omitted = seed_pending(env, "lrn-0000bbbb")
    worker._p("worker.dirty").touch()

    def session(spec):
        if interrupted:
            raise SystemExit("interrupted")
        (worker.stage_dir() / f"{first}.yaml").write_text(_dump(_valid_trace(env)))
        return worker.invocation.Outcome(True, 0, "", "", None)

    monkeypatch.setattr(worker.invocation, "write_session", session)
    if interrupted:
        with pytest.raises(SystemExit, match="interrupted"):
            worker.run(env.home)
    else:
        result = worker.run(env.home)
        assert result.status == "ok" and result.proposed == [first]
    assert not worker._p("worker.dirty").exists()
    assert worker.retry_due(env.home)
    assert worker.retry_due(env.home)  # polling alone spends nothing
    if interrupted:
        with pytest.raises(SystemExit, match="interrupted"):
            worker.run(env.home, manage_window=False)
    else:
        monkeypatch.setattr(worker.invocation, "write_session",
                            lambda spec: worker.invocation.Outcome(True, 0, "", "", None))
        assert worker.run(env.home, manage_window=False).status == "failed"
    for _ in range(2):  # polling again must not repeat the hold message
        assert not worker.retry_due(env.home)
    assert worker._p("worker.log").read_text().count(f"{omitted} reached the scheduled retry limit") == 1
    assert worker._resume_attempts(env.home)
    remaining = worker._enumerate(env.home)[0]
    assert omitted in {entry.record.id for entry in remaining}
    for entry in remaining:
        entry.path.unlink()
    assert not worker.retry_due(env.home)
    assert not worker._resume_attempts(env.home)


@pytest.mark.parametrize("failure", ["call", "partial", "lock"])
def test_scheduled_retry_refunds_unfinished_work(env, monkeypatch, failure):
    from self_learn import gitops
    from test_repair import _dump, _valid_trace

    first = seed_pending(env)
    seed_pending(env, "lrn-0000bbbb")
    ok = worker.invocation.Outcome(True, 0, "", "", None)
    monkeypatch.setattr(worker.invocation, "write_session", lambda spec: ok)
    worker.run(env.home)
    before = worker._resume_attempts(env.home)
    assert list(before.values()) == [1, 1]
    ledger_write = worker.intents.ledger_write

    def busy(home):
        monkeypatch.setattr(worker.intents, "ledger_write", ledger_write)
        raise gitops.GitOpsError("ledger busy")

    def session(spec):
        if failure != "call":
            (worker.stage_dir() / f"{first}.yaml").write_text(_dump(_valid_trace(env)))
        if failure == "lock":
            monkeypatch.setattr(worker.intents, "ledger_write", busy)
            return ok
        return worker.invocation.Outcome(False, 1, "", "login required", "exit")

    monkeypatch.setattr(worker.invocation, "write_session", session)
    result = worker.run(env.home, manage_window=False)
    if failure == "partial":
        assert result.status == "ok" and result.proposed == [first]
        assert worker._p("worker.dirty").is_file()
        before = {key: n for key, n in before.items() if not key.startswith(first)}
    else:
        assert result.status == "failed"
    assert worker.retry_due(env.home)
    assert worker._resume_attempts(env.home) == before
    assert "reached the scheduled retry limit" not in worker._p("worker.log").read_text()


def test_old_refusal_cannot_reset_unreadable_draft_retries(env, sdk_fake_worker, monkeypatch):
    rid = seed_pending(env)
    dest = env.proposals / f"{rid}.yaml"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text("draft: unfinished\n")
    monkeypatch.setenv("CLAUDE_SHIM_SCRIPT", shim_writes(env, rid))
    worker.run(env.home)
    previous = worker._recent_refusals(env.home)
    assert previous[rid]["count"] == 1
    dest.write_bytes(b"\xff")
    for _ in range(2):
        assert worker.run(env.home, manage_window=False).not_installed == [dest.name]
    assert worker._recent_refusals(env.home) == previous
    assert not worker.retry_due(env.home)


def test_unrelated_merge_sweep_preserves_unreadable_draft(env, sdk_fake_worker, monkeypatch):
    rid = seed_pending(env)
    env.proposals.mkdir(exist_ok=True)
    draft = env.proposals / "merge-0000cccc.yaml"
    draft.write_bytes(b"\xff")
    invalid = env.proposals / "merge-0000dddd.yaml"
    invalid.write_text("records: [")
    monkeypatch.setenv("CLAUDE_SHIM_SCRIPT", shim_writes(env, rid))
    result = worker.run(env.home)
    assert result.proposed == [rid] and not invalid.exists()
    assert draft.read_bytes() == b"\xff"
    assert draft.name in worker._p("worker.log").read_text()


def test_resume_cache_errors_do_not_stop_worker(env, sdk_fake_worker, monkeypatch):
    rid = seed_pending(env)
    worker._p("worker.resume.json").mkdir()
    monkeypatch.setenv("CLAUDE_SHIM_SCRIPT", shim_writes(env, rid))
    assert worker.run(env.home).proposed == [rid]
    log = worker._p("worker.log").read_text()
    assert "could not read worker.resume.json" in log
    assert "could not save worker.resume.json" in log


def test_first_heartbeat_error_releases_pause(env, monkeypatch):
    def fail():
        assert worker.sentinel.is_live()
        raise OSError("heartbeat failed")

    monkeypatch.setattr(worker.sentinel, "heartbeat", fail)
    with pytest.raises(OSError, match="heartbeat failed"):
        worker.run(env.home)
    assert not worker.sentinel.sentinel_path().exists()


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


def test_repeated_refusals_free_the_slot_and_retry_automatically(env, sdk_fake_worker, monkeypatch, noted):  # noqa: F811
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
    assert (True, 1, "lessons", "waits") in [n[3:] for n in noted["worker.batch_cap"]] and (3, 2, 3, True) in [n[:4] for n in noted["worker.tries_per_lesson"]]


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


def test_two_one_shot_analysts_reserve_distinct_sidecars(env, monkeypatch):
    from self_learn import analyst, invocation
    from support import make_behavior
    from test_repair import _dump, _valid_trace

    keys = []
    answer = invocation.Outcome(True, 0, _dump(_valid_trace(env)), "", None)

    def session(spec):
        keys.append(spec.sidecar_key)
        return answer

    monkeypatch.setattr(invocation, "text_session", session)
    for _ in range(2):
        analyst.analyze(env.home, make_behavior())
    assert all(keys) and len(set(keys)) == 2


def test_sibling_sweep_leaves_live_analyst_child_and_sidecar(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    import pytest
    from self_learn.sdksession import children

    if not Path("/proc/self/stat").exists():
        pytest.skip("Linux process ownership")
    with subprocess.Popen([sys.executable, "-c",
                           "import sys; print('ready', flush=True); sys.stdin.read()"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            assert child.stdout.readline() == b"ready\n"
            children.write_sidecar(tmp_path, "analyst", child.pid, sys.executable, session_key="one")
            sweep = """
import sys
from pathlib import Path
from self_learn.invocation_sdk.lifecycle import CLI_SHUTDOWN_MESSAGES
from self_learn.sdksession import children

children.teardown.kill_child = lambda pid, *args: print("signal", pid)
children.sweep_orphans(Path(sys.argv[1]), "analyst", lambda line: None,
                       pid_alive=lambda pid: True, messages=CLI_SHUTDOWN_MESSAGES)
"""
            sibling = subprocess.run([sys.executable, "-c", sweep, str(tmp_path)],
                                     capture_output=True, text=True, check=True)
            assert sibling.stdout == ""
            assert child.poll() is None
            assert children.sidecar_path(tmp_path, "analyst", "one").is_file()
        finally:
            child.stdin.close()
            child.wait()


def test_batch_shares_repeated_canon_bytes(env):
    seed_pending(env)
    seed_pending(env, "lrn-0000bbbb")
    reference = env.skill_dir / "references" / "example.md"
    reference.parent.mkdir(exist_ok=True)
    reference.write_text("Shared reference body for these lessons.")
    batch = worker._enumerate(env.home)[0]
    prompt, _ = worker.compose_batch_prompt(env.home, batch)
    assert prompt.count(reference.read_text()) == 1
    for entry in batch:
        block = prompt.split(f"--- record {entry.record.id} ---", 1)[1].split("--- record ", 1)[0]
        assert str(reference) in block


def test_serve_preserves_another_workers_window_without_sleeping(env, monkeypatch):
    from self_learn import serve

    window = worker.cache_dir() / "worker.window"
    window.write_text("4242")
    sleeps = []
    monkeypatch.setattr(worker.time, "sleep", sleeps.append)
    assert serve._run_worker_job(env.home).status == "idle"
    assert window.read_text() == "4242"
    assert not sleeps


def test_worker_stamps_run_metadata_for_plain_and_merge(env, sdk_fake_worker, monkeypatch):
    from self_learn.ledger_ops import read_proposal

    rid = seed_pending(env)
    seed_pending(env, "lrn-0000bbbb")
    monkeypatch.setenv("SELF_LEARN_WORKER_MODEL", "worker-test-model")
    merge = worker.stage_dir() / "merge-0000cccc.yaml"
    monkeypatch.setenv("CLAUDE_SHIM_SCRIPT", "\n".join([
        shim_writes(env, rid), _write_script(merge, MERGE_NO_SHAS)
    ]))
    invoke = worker.invocation.write_session

    def change_setting_after_call(spec):
        outcome = invoke(spec)
        monkeypatch.setenv("SELF_LEARN_WORKER_MODEL", "next-run-model")
        return outcome

    monkeypatch.setattr(worker.invocation, "write_session", change_setting_after_call)
    start = worker._now_iso()
    result = worker.run(env.home)
    assert result.valid_landed == 2
    for path in (env.proposals / f"{rid}.yaml", env.proposals / merge.name):
        data = read_proposal(path)
        assert data["model"] == "worker-test-model"
        assert start <= data["analyzed_at"] <= worker._now_iso()


def test_skill_canon_reports_missing_skill_under_registered_root(env):
    from support import make_behavior

    reason = worker.canon_blocks(env.home, make_behavior(scope="skill:retired"), env.bucket)
    assert "no skill named 'retired'" in reason


def test_analyst_uses_shared_roster_check(env, monkeypatch):
    import pytest
    from self_learn import analyst, invocation
    from support import make_behavior
    from test_repair import _dump, _valid_trace

    answer = invocation.Outcome(True, 0, _dump(_valid_trace(env)), "", None)
    monkeypatch.setattr(invocation, "text_session", lambda spec: answer)
    monkeypatch.setattr(worker, "_roster_sha_dishonest", lambda proposal, roster: "shared refusal")
    with pytest.raises(analyst.AnalystError, match="shared refusal"):
        analyst.analyze(env.home, make_behavior())


def _ownerless_sweep(tmp_path, monkeypatch, *, parent_is_manager, age_secs):
    """One live child recorded in an owner-less sidecar (a pre-branch one,
    or one whose resolved child was not a direct child), its parent faked:
    the user's service manager (an orphan of a killed host service) or some
    other live process. Returns the pids `kill_child` was asked to kill and
    whether the sidecar is left."""
    import json
    import subprocess
    import sys
    import time
    from pathlib import Path

    import pytest
    from self_learn.invocation_sdk.lifecycle import CLI_SHUTDOWN_MESSAGES
    from self_learn.sdksession import children

    if not Path("/proc/self/stat").exists():
        pytest.skip("Linux process ownership")
    killed: list[int] = []
    with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                          stdin=subprocess.PIPE) as child:
        try:
            path = children.sidecar_path(tmp_path, "worker", "one")
            path.write_text(json.dumps({
                "pid": child.pid, "started_at": time.time() - age_secs, "cli": sys.executable,
            }), encoding="utf-8")
            fake_parent = 424242
            real = children._linux_process
            monkeypatch.setattr(children, "_linux_process", lambda pid: (
                (fake_parent, real(pid)[1]) if pid == child.pid else real(pid)))
            monkeypatch.setattr(children, "_is_user_manager",
                                lambda pid: parent_is_manager and pid == fake_parent,
                                raising=False)
            monkeypatch.setattr(children.teardown, "kill_child",
                                lambda pid, *args: killed.append(pid))
            children.sweep_orphans(tmp_path, "worker", lambda line: None,
                                   pid_alive=lambda pid: True, messages=CLI_SHUTDOWN_MESSAGES,
                                   process_start=time.time())
            return killed, path.is_file(), child.pid
        finally:
            child.stdin.close()
            child.wait()


def test_an_old_ownerless_orphan_of_the_user_manager_is_swept(tmp_path, monkeypatch):
    """General review 2026-12-04 m6: under a systemd user service an
    orphaned `claude` is reparented to `systemd --user`, not pid 1, and a
    sidecar with no owner was then kept, and its child left running, for
    ever. Rule: no owner recorded, the parent is init or the user's service
    manager, and the sidecar is older than a day (far past any session's
    timeout), then the usual checks (the command line, older than this
    process) decide."""
    killed, kept, pid = _ownerless_sweep(
        tmp_path, monkeypatch, parent_is_manager=True, age_secs=25 * 3600)
    assert killed == [pid] and not kept


def test_a_young_ownerless_child_of_the_user_manager_is_left(tmp_path, monkeypatch):
    """Control: inside the safe age it may still belong to a live session
    whose wrapper exited, so it is left, sidecar and all."""
    killed, kept, _pid = _ownerless_sweep(
        tmp_path, monkeypatch, parent_is_manager=True, age_secs=3600)
    assert killed == [] and kept


def test_an_old_ownerless_child_of_another_parent_is_left(tmp_path, monkeypatch):
    """Control: a child attached to some other live process is that
    process's, however old the sidecar."""
    killed, kept, _pid = _ownerless_sweep(
        tmp_path, monkeypatch, parent_is_manager=False, age_secs=25 * 3600)
    assert killed == [] and kept


def test_how_many_refusals_a_lesson_gets_is_a_setting(env, sdk_fake_worker, monkeypatch):
    from test_repair import _dump, _valid_trace

    rid = seed_pending(env)
    draft = env.proposals / f"{rid}.yaml"
    draft.parent.mkdir(exist_ok=True)
    draft.write_text(_dump(_valid_trace(env)))
    monkeypatch.setenv("CLAUDE_SHIM_SCRIPT", shim_writes(env, rid))
    assert draft.name in worker.run(env.home).not_installed
    assert "analysis_backoff" not in worker.fast_status(env.home)["buckets"][0] and worker._enumerate(env.home)[0]
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_WORKER_TRIES_PER_LESSON", "1")
    assert worker.fast_status(env.home)["buckets"][0]["analysis_backoff"] == [rid] and worker._enumerate(env.home)[0] == []
