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
