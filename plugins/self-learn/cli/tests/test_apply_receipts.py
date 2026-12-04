"""Regression tests for the ledger and host halves of a managed write."""

import pytest

from self_learn import batch, compiled, verbs
from support import commit_all
from test_owned_skill_routes import RID, RID2, RID3, _pending, _record, _sheet
from test_skill_write import Env


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def _receipt_path(env):
    slug = verbs.host_slug(env.home, env.root, scope_kind="project")
    return compiled.compiled_record_path(env.home, slug)


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("damage", [
    "targets: [", "targets: []\n", "targets: {CLAUDE.md: broken}\n",
    "targets: {CLAUDE.md: {region: []}}\n", "at: 2026-02-30\n",
])
def test_damaged_receipt_refuses_only_its_item_before_the_rename(env, tmp_path, existing, damage):
    _pending(env, RID, scope="project", project=True)
    _pending(env, RID2, scope="project", project=True)
    _pending(env, RID3, scope="project", project=True)
    verbs.route(env.home, RID, dest="claude-md", no_push=True)
    path = _receipt_path(env)
    assert path.is_file()
    path.write_text(damage)
    commit_all(env.home, "seed damaged receipt")
    dest = "claude-md" if existing else "claude-md:rules:fresh"
    target = env.root / ("CLAUDE.md" if existing else ".claude/rules/fresh.md")
    assert target.exists() == existing
    sheet = _sheet(tmp_path, [{"id": RID2, "verb": "route", "dest": dest},
                              {"id": RID3, "verb": "reject"}])
    refused, applied = batch.run(env.home, sheet, no_push=True).items
    assert (refused.state, refused.kind) == ("refused", "needs-person"), refused.detail
    assert str(path) in refused.detail
    assert applied.state == "applied"
    assert _record(env.home, RID2).status == "pending"
    assert path.read_text() == damage and env.status(env.home) == ""
    assert not target.exists() or RID2 not in target.read_text()


@pytest.mark.parametrize("operation", ["write", "delete", "has-prefix", "rekey"])
def test_damaged_receipt_has_one_error_type_for_read_modify_write(tmp_path, operation):
    path = compiled.compiled_record_path(tmp_path, "host")
    path.parent.mkdir()
    path.write_text("targets: [")
    with pytest.raises(compiled.CompiledRecordError, match=path.name):
        if operation == "write":
            compiled.write_entry(tmp_path, "host", "file", region="managed", sha256="hash",
                                 based_on_sha256=None, nbytes=0, by="test", host="host", mode="git")
        elif operation == "delete":
            compiled.delete_entry(tmp_path, "host", "file")
        elif operation == "has-prefix":
            compiled.has_prefix(tmp_path, "host", "files/")
        else:
            compiled.rekey_prefix(tmp_path, "host", "files/", "new/")
    assert path.read_text() == "targets: ["


def _fail_first_receipt_write(monkeypatch):
    original = compiled.write_entry
    calls = []

    def write(*args, **kwargs):
        calls.append(kwargs["sha256"])
        if len(calls) == 1:
            raise OSError("simulated first receipt write failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(compiled, "write_entry", write)
    return calls


def test_existing_skill_receipt_retry_uses_the_section_the_host_wrote(env, monkeypatch):
    from test_skill_write import NAME

    assert env.write().ok
    _pending(env, RID)
    calls = _fail_first_receipt_write(monkeypatch)
    outcome = verbs.route(env.home, RID, dest=f"new-skill:{NAME}", no_push=True)
    section = compiled.region_bytes(env.skill_md().read_text(), "managed")
    assert section and RID.encode() in section
    digest = compiled.sha256_hex(section)
    assert calls == [digest, digest], outcome.warnings
    slug = verbs.host_slug(env.home, env.root, scope_kind="skill-root")
    entry = compiled.entry_for(compiled.load_record(env.home, slug),
                               compiled.region_key(env.root, env.skill_md()))
    assert entry and entry["sha256"] == digest
    assert env.status(env.home) == ""


def test_uncommitted_retry_stops_the_sheet_and_reconciliation_finishes_it(env, tmp_path, monkeypatch):
    from self_learn import gitops, reconcile

    _pending(env, RID, scope="project", project=True)
    _pending(env, RID2, scope="project", project=True)
    _fail_first_receipt_write(monkeypatch)
    original = gitops.commit

    def commit(repo, message, *args, **kwargs):
        if repo == env.home and "resync compile receipt" in message:
            raise gitops.GitOpsError("simulated ledger commit failure")
        return original(repo, message, *args, **kwargs)

    monkeypatch.setattr(gitops, "commit", commit)
    sheet = _sheet(tmp_path, [{"id": RID, "verb": "route", "dest": "claude-md"},
                              {"id": RID2, "verb": "reject"}])
    stopped, tail = batch.run(env.home, sheet, no_push=True).items
    assert (stopped.rc, stopped.state) == (gitops.EXIT_HALF_WRITTEN, "stopped")
    assert "uncommitted" in stopped.detail and "reconcil" in stopped.detail
    assert tail.state == "not-attempted"
    assert _record(env.home, RID).status == "routed"
    region = compiled.region_bytes((env.root / "CLAUDE.md").read_text(), "managed")
    assert region and RID.encode() in region
    path = _receipt_path(env)
    assert path.name in env.status(env.home)
    entry = compiled.load_record(env.home, path.stem)["targets"]["CLAUDE.md"]
    assert entry["sha256"] == compiled.sha256_hex(region)
    reconcile.reconcile(env.home, no_push=True)  # the miner's normal orphan recovery
    assert env.status(env.home) == ""
