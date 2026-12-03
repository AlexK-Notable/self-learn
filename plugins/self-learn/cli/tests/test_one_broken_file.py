"""2026-09-26 (agenda item 18 = N8, N9): one broken file no longer ends a
whole batch.

N8. A USER-scope claude-md route whose target CLAUDE.md already carries a
managed region with no compile record computes the region self-learn would
have written (`_expected_managed_region` -> `_compile_set` ->
`_target_matched_records` -> `managed_target_for`); with a routed
skill-scope claude-md lesson in the ledger that reads `hosts.yaml`. A
malformed `hosts.yaml` now refuses THAT item (`needs-person`), and the
sheet's other items apply.

N9. The compile-set readers skip a resolved record whose frontmatter is
not YAML, as they already skipped one that failed to validate.

Sandbox ledgers under pytest's tmpdir (`support.make_env`); HOME points
into the tmpdir, so the user CLAUDE.md is a sandbox file.
"""

from __future__ import annotations

import json

import pytest
from ruamel.yaml.error import YAMLError

from self_learn import batch, compiled, hosts, verbs
from self_learn.compilers import BEGIN_MARKER, END_MARKER
from self_learn.ledger_ops import create_record, find_record_path, write_proposal
from self_learn.records import FrontmatterLoadError, Record
from support import commit_all, git, make_behavior, make_env, proposal_dict

MALFORMED_HOSTS = "skills_root: [unclosed\n"


@pytest.fixture(autouse=True)
def redirect(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("SELF_LEARN_ACTOR", "testhost")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(tmp_path / "home" / ".claude"))


def _env(tmp_path, monkeypatch):
    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    return env


def _seed(home, rid, *, scope="skill:s", destination=None, project_path=None):
    create_record(home, make_behavior(record_id=rid, scope=scope), project_path=project_path)
    fields = {"destination": destination} if destination else {}
    write_proposal(home, rid, proposal_dict(scope=scope, **fields))
    commit_all(home, f"seed {rid}")
    return rid


def _run(home, tmp_path, body):
    path = tmp_path / "sheet.yaml"
    path.write_text("version: 1\nitems:\n" + body, encoding="utf-8")
    return batch.run(home, batch.load_sheet(path), no_push=True)


def _user_claude_md_with_an_unrecorded_region(tmp_path):
    target = tmp_path / "home" / ".claude" / "CLAUDE.md"
    target.parent.mkdir(parents=True)
    target.write_text(
        f"# me\n\n{BEGIN_MARKER}\n- a rule nobody recorded\n{END_MARKER}\n", encoding="utf-8"
    )
    return target


@pytest.mark.parametrize("with_region", [True, False], ids=["unrecorded-region", "fresh-target"])
def test_n8_a_malformed_hosts_yaml_refuses_the_user_route_not_the_sheet(tmp_path, monkeypatch, with_region):
    env = _env(tmp_path, monkeypatch)
    skill_claude = _seed(env.ledger, "lrn-d1000001")
    verbs.route(env.ledger, skill_claude, dest="claude-md", no_push=True)
    assert Record.from_path(find_record_path(env.ledger, skill_claude)).status == "routed"
    user = _seed(env.ledger, "lrn-d1000002", scope="user", destination="claude-md")
    plain = _seed(env.ledger, "lrn-d1000003")
    target = tmp_path / "home" / ".claude" / "CLAUDE.md"
    if with_region:
        _user_claude_md_with_an_unrecorded_region(tmp_path)
    original = target.read_bytes() if with_region else None
    (env.ledger / "hosts.yaml").write_text(MALFORMED_HOSTS, encoding="utf-8")
    pending = find_record_path(env.ledger, user)
    pending_bytes = pending.read_bytes()
    proposal = pending.parent.parent / "proposals" / f"{user}.yaml"
    proposal_bytes = proposal.read_bytes()

    result = _run(
        env.ledger, tmp_path,
        f"  - id: {user}\n    verb: route\n    dest: claude-md\n"
        f"  - id: {plain}\n    verb: reject\n",
    )

    first, second = result.items
    assert first.state == "refused", (first.state, first.detail)
    assert first.kind == "needs-person", (first.kind, first.detail)
    assert "hosts.yaml" in (first.detail or "")
    assert second.state == "applied", (second.state, second.detail)
    assert Record.from_path(find_record_path(env.ledger, plain)).status == "rejected"
    assert find_record_path(env.ledger, user) == pending
    assert Record.from_path(pending).status == "pending"
    assert pending.read_bytes() == pending_bytes
    assert proposal.read_bytes() == proposal_bytes
    assert (target.read_bytes() if target.exists() else None) == original


@pytest.mark.parametrize("malformed", [False, True], ids=["healthy", "unused-malformed"])
def test_n8_fresh_user_target_with_no_broken_compile_dependency(tmp_path, monkeypatch, malformed):
    env = _env(tmp_path, monkeypatch)
    if malformed:
        (env.ledger / "hosts.yaml").write_text(MALFORMED_HOSTS, encoding="utf-8")
    else:
        skill = _seed(env.ledger, "lrn-d1000006")
        verbs.route(env.ledger, skill, dest="claude-md", no_push=True)
    user = _seed(env.ledger, "lrn-d1000007", scope="user", destination="claude-md")
    target = tmp_path / "home" / ".claude" / "CLAUDE.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# A fresh user file\n", encoding="utf-8")

    (item,) = _run(env.ledger, tmp_path, f"  - id: {user}\n    verb: route\n    dest: claude-md\n").items

    assert item.state == "applied", item.detail
    assert Record.from_path(find_record_path(env.ledger, user)).status == "routed"
    assert BEGIN_MARKER in target.read_text(encoding="utf-8")


@pytest.mark.parametrize("dependent", [False, True], ids=["unused", "required"])
def test_mixed_registry_keys_only_refuse_a_dependent_sheet_item(tmp_path, monkeypatch, dependent):
    env = _env(tmp_path, monkeypatch)
    if dependent:
        skill = _seed(env.ledger, "lrn-d1000008")
        verbs.route(env.ledger, skill, dest="claude-md", no_push=True)
    user = _seed(env.ledger, "lrn-d1000009", scope="user", destination="claude-md")
    plain = _seed(env.ledger, "lrn-d100000a")
    target = tmp_path / "home" / ".claude" / "CLAUDE.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# Fresh\n", encoding="utf-8")
    root = json.dumps(env.host.as_posix())
    (env.ledger / "hosts.yaml").write_text(
        f"skills_root: {{path: {root}, odd: true, 1: false}}\n", encoding="utf-8",
    )
    original_load = verbs.load_hosts
    calls = []

    def load(home):
        calls.append(home)
        return original_load(home)

    monkeypatch.setattr(verbs, "load_hosts", load)
    first, second = _run(
        env.ledger, tmp_path,
        f"  - id: {user}\n    verb: route\n    dest: claude-md\n"
        f"  - id: {plain}\n    verb: reject\n",
    ).items

    assert second.state == "applied"
    assert Record.from_path(find_record_path(env.ledger, plain)).status == "rejected"
    if dependent:
        assert calls
        assert (first.state, first.kind) == ("refused", "needs-person")
        assert "unrecognized key" in (first.detail or "")
        assert Record.from_path(find_record_path(env.ledger, user)).status == "pending"
        assert target.read_text(encoding="utf-8") == "# Fresh\n"
    else:
        assert first.state == "applied"
        assert BEGIN_MARKER in target.read_text(encoding="utf-8")
        assert calls == []


def test_healthy_user_route_only_probes_one_skill_before_its_two_compile_walks(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    for rid in ("lrn-d1000020", "lrn-d1000021", "lrn-d1000022"):
        _seed(env.ledger, rid)
        verbs.route(env.ledger, rid, dest="claude-md", no_push=True)
    user = _seed(env.ledger, "lrn-d1000023", scope="user", destination="claude-md")
    target = tmp_path / "home" / ".claude" / "CLAUDE.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# Fresh\n", encoding="utf-8")
    original_scan = verbs._target_matched_records
    original_gate = verbs._abort_if_unsound
    original_read = Record.from_path
    original_load = verbs.load_hosts
    walks = []
    reads_in_gate = []
    loads_in_gate = []
    in_gate = False

    def gate(*args, **kwargs):
        nonlocal in_gate
        in_gate = True
        try:
            return original_gate(*args, **kwargs)
        finally:
            in_gate = False

    def read(path, *args, **kwargs):
        if in_gate:
            reads_in_gate.append(path)
        return original_read(path, *args, **kwargs)

    def load(home):
        if in_gate:
            loads_in_gate.append(home)
        return original_load(home)

    def scan(*args, **kwargs):
        walks.append(in_gate)
        return original_scan(*args, **kwargs)

    monkeypatch.setattr(verbs, "_abort_if_unsound", gate)
    monkeypatch.setattr(Record, "from_path", staticmethod(read))
    monkeypatch.setattr(verbs, "load_hosts", load)
    monkeypatch.setattr(verbs, "_target_matched_records", scan)
    (item,) = _run(env.ledger, tmp_path, f"  - id: {user}\n    verb: route\n    dest: claude-md\n").items

    assert item.state == "applied", item.detail
    assert BEGIN_MARKER in target.read_text(encoding="utf-8")
    assert walks == [False, False]
    assert len(reads_in_gate) == 1
    assert loads_in_gate == [env.ledger]


def test_loader_reports_mixed_project_keys(tmp_path):
    path = json.dumps(tmp_path.as_posix())
    (tmp_path / "hosts.yaml").write_text(
        f"projects: [{{path: {path}, odd: true, 1: false}}]\n", encoding="utf-8",
    )
    with pytest.raises(hosts.HostsError, match=r"projects\[0\].*unrecognized key"):
        hosts.load_hosts(tmp_path)


def test_registry_failure_during_route_reports_the_missing_host_write(tmp_path, monkeypatch, capsys):
    env = _env(tmp_path, monkeypatch)
    user = _seed(env.ledger, "lrn-d100000b", scope="user", destination="claude-md")
    plain = _seed(env.ledger, "lrn-d100000c")
    target = tmp_path / "home" / ".claude" / "CLAUDE.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# Fresh\n", encoding="utf-8")
    injections = []

    def registry_failed(*args, **kwargs):
        injections.append(True)
        raise hosts.HostsError("hosts.yaml became unreadable")

    monkeypatch.setattr(verbs, "_apply_target", registry_failed)
    first, second = _run(
        env.ledger, tmp_path,
        f"  - id: {user}\n    verb: route\n    dest: claude-md\n"
        f"  - id: {plain}\n    verb: reject\n",
    ).items

    assert injections == [True]
    assert (first.state, second.state) == ("applied", "applied")
    assert Record.from_path(find_record_path(env.ledger, user)).status == "routed"
    receipt = env.ledger / "compiled" / "user.yaml"
    assert receipt.is_file()
    assert target.read_text(encoding="utf-8") == "# Fresh\n"
    assert any("HOST PHASE FAILED" in warning and "self-learn recompile" in warning
               for warning in first.warnings)
    stderr = capsys.readouterr().err
    assert "HOST PHASE FAILED" in stderr and "self-learn recompile" in stderr


@pytest.mark.parametrize("placement", ["fresh-user", "receipted-user", "git-project"])
def test_a_successful_host_write_repairs_the_receipt_and_the_next_route_applies(
    tmp_path, monkeypatch, capsys, placement,
):
    env = _env(tmp_path, monkeypatch)
    project = placement == "git-project"
    scope = "project" if project else "user"
    host = env.host if project else tmp_path / "home" / ".claude"
    host.mkdir(parents=True, exist_ok=True)
    target = host / "CLAUDE.md"
    key = compiled.region_key(host, target)
    slug = hosts.host_slug(env.ledger, host, scope_kind=scope)

    def seed(rid):
        return _seed(
            env.ledger, rid, scope=scope, destination="claude-md",
            project_path=host if project else None,
        )

    if placement == "receipted-user":
        first = seed("lrn-d1000011")
        verbs.route(env.ledger, first, dest="claude-md", no_push=True)
        assert compiled.entry_for(compiled.load_record(env.ledger, slug), key)
    else:
        assert not compiled.entry_for(compiled.load_record(env.ledger, slug), key)
    rid = seed("lrn-d1000012")
    next_id = seed("lrn-d1000013")
    capsys.readouterr()

    def fail_prediction(*args, **kwargs):
        raise hosts.HostsError("receipt prediction unavailable")

    with monkeypatch.context() as fault:
        fault.setattr(verbs, "_expected_managed_region", fail_prediction)
        (item,) = _run(env.ledger, tmp_path, f"  - id: {rid}\n    verb: route\n    dest: claude-md\n").items

    assert item.state == "applied", item.detail
    assert Record.from_path(find_record_path(env.ledger, rid)).status == "routed"
    section = compiled.region_bytes(target.read_text(encoding="utf-8"), "managed")
    assert section
    entry = compiled.entry_for(compiled.load_record(env.ledger, slug), key)
    assert entry and entry["sha256"] == compiled.sha256_hex(section)
    assert entry["sha256"] in git(env.ledger, "show", f"HEAD:compiled/{slug}.yaml").stdout
    assert not any("compile receipt" in warning for warning in item.warnings)
    assert "compile receipt" not in capsys.readouterr().err
    (next_item,) = _run(env.ledger, tmp_path, f"  - id: {next_id}\n    verb: route\n    dest: claude-md\n").items
    assert next_item.state == "applied", next_item.detail


@pytest.mark.parametrize("dest", ["skill-md", "claude-md"])
def test_n9_a_resolved_record_whose_frontmatter_is_not_yaml_is_skipped(
    tmp_path, monkeypatch, dest
):
    env = _env(tmp_path, monkeypatch)
    first = _seed(env.ledger, "lrn-d1000004")
    second = _seed(env.ledger, "lrn-d1000005")
    resolved = find_record_path(env.ledger, first).parent.parent / "resolved"
    resolved.mkdir(exist_ok=True)
    broken = resolved / "lrn-d10000ff.md"
    broken.write_text("---\nid: [unclosed\n---\n\nbody\n", encoding="utf-8")
    commit_all(env.ledger, "a resolved file that is not YAML")
    # positive control: it does not read -- not YAML at all. Since sweep 2's
    # R4 (2026-09-27) the loader's own error arrives wrapped as a
    # RecordError, its cause still the YAML parser's.
    with pytest.raises(FrontmatterLoadError) as caught:
        Record.from_path(broken)
    assert isinstance(caught.value.__cause__, YAMLError)

    result = _run(
        env.ledger, tmp_path,
        f"  - id: {first}\n    verb: route\n    dest: {dest}\n"
        f"  - id: {second}\n    verb: reject\n",
    )

    one, two = result.items
    assert one.state == "applied", (one.state, one.detail)
    assert two.state == "applied", (two.state, two.detail)
    assert Record.from_path(find_record_path(env.ledger, first)).status == "routed"
