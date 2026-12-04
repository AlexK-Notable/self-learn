"""Managed recompile receipts in plain and git hosts."""

import pytest

from self_learn import compiled, gitops, hosts, verbs
from self_learn.ledger_ops import create_record
from self_learn.primitives import locks
from support import commit_all, make_behavior, make_env

RID = "lrn-5e1f0101"


def _placed(tmp_path, mode):
    env = make_env(tmp_path)
    host = env.host
    if mode == "plain":
        host = tmp_path / "plain"
        host.mkdir()
        hosts.host_add(env.ledger, host, "project", mode="plain")
    create_record(env.ledger, make_behavior(scope="project", record_id=RID), project_path=host)
    commit_all(env.ledger, "seed lesson")
    verbs.route(env.ledger, RID, dest="claude-md", no_push=True)
    return env.ledger, host


@pytest.mark.parametrize("mode", ["plain", "git"])
def test_recompile_receipts_the_render_it_performed(tmp_path, monkeypatch, mode):
    home, host = _placed(tmp_path, mode)
    target = host / "CLAUDE.md"
    assert RID in target.read_text()
    target.unlink()
    if mode == "git":
        commit_all(host, "target went missing")

    apply = verbs._apply_target
    compile_set = verbs._compile_set
    locks_at_write = []

    def record_write(*args, **kwargs):
        result = apply(*args, **kwargs)
        locks_at_write.append(locks.held_here(gitops.commit_lock_path(home)))
        return result

    def changing_set(*args, **kwargs):
        # A later read would see a different ledger snapshot.
        return [] if locks_at_write else compile_set(*args, **kwargs)

    monkeypatch.setattr(verbs, "_apply_target", record_write)
    monkeypatch.setattr(verbs, "_compile_set", changing_set)
    outcome = verbs.recompile(home, no_push=True)
    assert any(e.target == target and e.changed for e in outcome.entries), outcome.warnings
    region = compiled.region_bytes(target.read_text(), "managed")
    assert region and RID.encode() in region
    slug = hosts.host_slug(home, host, scope_kind="project")
    entry = compiled.load_record(home, slug)["targets"]["CLAUDE.md"]
    assert entry["sha256"] == compiled.sha256_hex(region)
    assert entry["based_on_sha256"] is None
    assert locks_at_write == [True]
