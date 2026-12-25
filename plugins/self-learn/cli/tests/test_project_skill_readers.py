"""Project skill boundaries in the inbox, pane, root writers and routing prompts."""
import pytest

from self_learn import hosts, verbs
from support import commit_all, git
from test_project_skills import FACT, setup_project, snapshot, teach


@pytest.mark.parametrize("retiring", [False, True])
def test_inbox_retries_refused_project_skill_commits(tmp_path, monkeypatch, retiring):
    from test_attention import _by_kind
    from test_batch0928_post_run_recompile import _refusing_hook

    env, project, entry = setup_project(tmp_path, monkeypatch, "git")
    assert teach() == 0
    lesson, = (env.ledger / "skills/self-learn/pending").glob("*.md")
    if retiring:
        verbs.route(env.ledger, lesson.stem, dest="skill-md", no_push=True)
    _refusing_hook(tmp_path, project, times=None)
    if retiring:
        verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    else:
        verbs.route(env.ledger, lesson.stem, dest="skill-md", no_push=True)
    assert int((tmp_path / "refusals").read_text()) > 0
    assert (lesson.stem in entry.read_text()) == retiring
    item, = _by_kind(env.ledger, "host.commit-refused")
    assert "self-learn recompile" in item["meanwhile"]
    assert "by hand" not in item["meanwhile"]
    git(project, "config", "--unset", "core.hooksPath")
    verbs.recompile(env.ledger, no_push=True)
    assert (lesson.stem in entry.read_text()) != retiring
    assert not _by_kind(env.ledger, "host.commit-refused")


def test_pane_can_read_only_bound_project_skill_files(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    local = entry.with_name("SKILL.local.md")
    before = set(hosts.canon_read_roots(hosts.load_hosts(env.ledger), home=env.ledger))
    assert teach("--route", "--dest", "skill-md") == 0
    assert set(hosts.canon_read_roots(hosts.load_hosts(env.ledger), home=env.ledger)) - before == {entry, local}
    secret = tmp_path / "outside"
    secret.write_text("other")
    local.unlink()
    local.symlink_to(secret)
    roots = hosts.canon_read_roots(hosts.load_hosts(env.ledger), home=env.ledger)
    assert secret not in roots and local not in roots


@pytest.mark.parametrize("operation", ["write", "rename", "register", "scaffold"])
def test_root_actions_respect_a_project_binding_without_records(tmp_path, monkeypatch, operation):
    import test_skill_registration as registration
    import test_skill_rename as rename
    from self_learn import ledger_ops, project_skills, skill_registration

    env = rename.Env(tmp_path, monkeypatch)
    name = rename.NEW if operation == "rename" else rename.NAME
    if operation == "rename":
        assert env.write().ok
    elif operation == "register":
        registration.seed(env)
    elif operation == "scaffold":
        assert teach(name="s") == 0
        lesson, = (env.home / "skills/s/pending").glob("*.md")
    meta = env.home / "skills" / name / "meta.yaml"
    meta.parent.mkdir(parents=True, exist_ok=True)
    binding = project_skills.Binding(tmp_path / "project", "demo", name, "plain")
    ledger_ops._dump_yaml(binding.data(), meta)
    commit_all(env.home)
    before = env.snapshot()
    if operation == "register":
        with pytest.raises(skill_registration.RegistrationError, match="bound to a project skill"):
            registration.register(env)
    elif operation == "scaffold":
        with pytest.raises(verbs.VerbError, match="belongs to a project skill"):
            verbs.route(env.home, lesson.stem, dest=f"new-skill:{name}", no_push=True)
    else:
        result = env.write() if operation == "write" else rename._rename(env)
        assert not result.ok and any("bound to a project skill" in p for p in result.problems)
    assert env.snapshot() == before


def test_git_to_plain_requires_cleanup_and_keeps_new_lessons_private(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch, "git")
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    assert lesson.stem in entry.read_text()
    with pytest.raises(hosts.HostsError, match="self-learn"):
        hosts.host_set_mode(env.ledger, project, "plain")
    verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    hosts.host_set_mode(env.ledger, project, "plain")
    assert "mode: plain" in git(env.ledger, "show", "HEAD:skills/self-learn/meta.yaml").stdout
    before = snapshot(project)
    assert teach("--route", "--dest", "skill-md") == 0
    assert FACT in entry.with_name("SKILL.local.md").read_text()
    assert FACT not in entry.read_text() and snapshot(project) == before


@pytest.mark.parametrize("actor", ["steward", "overseer"])
def test_project_lesson_in_routing_prompt_only(tmp_path, monkeypatch, actor):
    from self_learn import selfcheck, steward_prompt
    from test_steward_prompt import _run
    from test_overseer_run import _fake_selected_phases, _seed_decided_case, overseer_run

    env, project, entry = setup_project(tmp_path, monkeypatch)
    runtime = tmp_path / "runtime"
    (runtime / "skills").mkdir(parents=True)
    (runtime / "skills/self-learn").symlink_to(entry.parent, target_is_directory=True)
    monkeypatch.setattr(selfcheck, "claude_runtime_dir", lambda: runtime)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    local = entry.with_name("SKILL.local.md")
    local.write_text(local.read_text().replace(FACT, "Host-only text."))
    if actor == "steward":
        packet = steward_prompt.assemble(env.ledger, tmp_path / "cache", _run(tmp_path), [], conditions_items=[])
        assert FACT not in packet.shared
        prompt = packet.per_packet
    else:
        _, case = _seed_decided_case(env.ledger, tmp_path)
        _fake_selected_phases(monkeypatch, case)
        invoke = overseer_run.invocation.write_session
        prompts = {}

        class PromptCaptured(Exception):
            pass

        def capture(spec):
            prompts[spec.label] = spec.prompt
            if spec.label == "phase-b":
                raise PromptCaptured
            return invoke(spec)

        monkeypatch.setattr(overseer_run.invocation, "write_session", capture)
        with pytest.raises(PromptCaptured):
            overseer_run.run(env.ledger, dry_run=True, no_push=True)
        assert FACT not in prompts["phase-a"] and FACT not in prompts["phase-s"]
        prompt = prompts["phase-b"]
    assert prompt.count(FACT) == 1 and lesson.stem in prompt
    assert "Host-only text." not in prompt


@pytest.mark.parametrize("damage", ["yaml", "no-path", "relative"])
def test_mode_change_refuses_unidentifiable_private_skill(tmp_path, monkeypatch, damage):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    meta = env.ledger / "skills/self-learn/meta.yaml"
    meta.write_text({"yaml": "path: [", "no-path": "plugin: demo\nmode: plain\n",
                     "relative": "path: somewhere\nplugin: demo\nmode: plain\n"}[damage])
    commit_all(env.ledger)
    before = snapshot(env.ledger), snapshot(project)
    with pytest.raises(hosts.HostsError, match="meta.yaml"):
        hosts.host_set_mode(env.ledger, project, "git")
    assert (snapshot(env.ledger), snapshot(project)) == before
    assert hosts.host_mode(env.ledger, project, registration="project") == "plain"
    assert FACT in entry.with_name("SKILL.local.md").read_text()
