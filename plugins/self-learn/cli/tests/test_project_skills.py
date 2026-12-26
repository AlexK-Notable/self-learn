"""A skill in a project registration has its own publication boundary."""
from pathlib import Path

import pytest

from self_learn import cli, hosts, verbs
from self_learn.compilers import BEGIN_MARKER, END_MARKER
from support import commit_all, git, init_repo, make_env

READ = "Read [SKILL.local.md](SKILL.local.md) beside this file if present. Report any error reading it."
FACT = "Check the outlet before plugging in the blue cable."


def setup_project(tmp_path, monkeypatch, mode="plain", *, root=True, name="self-learn"):
    env = make_env(tmp_path)
    project = tmp_path / "public"
    init_repo(project)
    entry = project / "plugins" / "demo" / "skills" / name / "SKILL.md"
    entry.parent.mkdir(parents=True)
    entry.write_text("# Plugin\n\n" + READ + "\n")
    commit_all(project)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    if not root:
        hosts.host_remove(env.ledger, env.host, registration="skills-root")
    hosts.host_add(env.ledger, project, "project", mode=mode)
    return env, project, entry


def teach(*extra, name="self-learn"):
    return cli.main(["teach", "--skill", name, "--type", "knowledge", "--fact", FACT, "--no-push", *extra])


def snapshot(repo):
    tracked = git(repo, "ls-files").stdout.splitlines()
    assert tracked
    return (git(repo, "rev-parse", "HEAD").stdout, git(repo, "ls-files", "-s").stdout,
            {path: (repo / path).read_bytes() for path in tracked})


@pytest.mark.parametrize("root", [True, False])
def test_private_skill_lifecycle(tmp_path, monkeypatch, root):
    env, project, entry = setup_project(tmp_path, monkeypatch, root=root)
    local = entry.with_name("SKILL.local.md")
    before = snapshot(project), snapshot(env.host)
    assert teach("--route", "--dest", "skill-md") == 0
    bucket = env.ledger / "skills/self-learn"
    lesson, = (bucket / "resolved").glob("*.md")
    assert str(project) in git(env.ledger, "show", "HEAD:skills/self-learn/meta.yaml").stdout
    assert hosts.records_targeting(env.ledger, project, registration="project") == [lesson.stem]
    assert hosts.records_targeting(env.ledger, env.host, registration="skills-root") == []
    with pytest.raises(hosts.HostsError, match=lesson.stem):
        hosts.host_remove(env.ledger, project)
    with pytest.raises(hosts.HostsError, match="self-learn"):
        hosts.host_set_mode(env.ledger, project, "git")
    text = local.read_text()
    assert FACT in text and lesson.stem in text
    assert git(project, "check-ignore", "-v", str(local)).stdout
    assert (snapshot(project), snapshot(env.host)) == before
    local.unlink()
    verbs.recompile(env.ledger, no_push=True)
    assert local.read_text() == text
    verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    assert local.read_text() == f"{BEGIN_MARKER}\n{END_MARKER}\n"
    assert (snapshot(project), snapshot(env.host)) == before
    hosts.host_remove(env.ledger, project)


def test_rescope_into_git_plugin(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch, "git", name="paint")
    before = snapshot(env.host)
    assert cli.main(["teach", "--user", "--type", "knowledge", "--fact", FACT, "--no-push"]) == 0
    lesson, = (env.ledger / "user/pending").glob("*.md")
    verbs.rescope(env.ledger, lesson.stem, to="skill:paint", no_push=True)
    assert str(project) in git(env.ledger, "show", "HEAD:skills/paint/meta.yaml").stdout
    verbs.route(env.ledger, lesson.stem, dest="skill-md", no_push=True)
    assert FACT in git(project, "show", f"HEAD:{entry.relative_to(project)}").stdout
    assert entry.read_text().startswith("# Plugin")
    assert snapshot(env.host) == before


@pytest.mark.parametrize("damage", ["instruction", "tracked", "link", "prose", "nested", "ignored", "host", "mode"])
def test_refuse_unsafe_placement(tmp_path, monkeypatch, damage):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach() == 0
    lesson, = (env.ledger / "skills/self-learn/pending").glob("*.md")
    local = entry.with_name("SKILL.local.md")
    if damage == "instruction":
        entry.write_text(f"# Example\n```\n{READ}\n```\n")
    elif damage == "tracked":
        local.write_text("")
        git(project, "add", "-f", str(local))
    elif damage == "link":
        local.symlink_to(entry)
    elif damage == "prose":
        local.write_text("unrelated prose\n")
    elif damage == "nested":
        init_repo(entry.parent)
    elif damage == "ignored":
        (project / ".gitignore").write_text("!SKILL.local.md\n")
    elif damage == "host":
        hosts.host_remove(env.ledger, project)
    elif damage == "mode":
        registry = env.ledger / "hosts.yaml"
        registry.write_text(registry.read_text().replace("mode: plain", "mode: git"))
        commit_all(env.ledger)
    before = snapshot(project)
    with pytest.raises(verbs.VerbError):
        verbs.route(env.ledger, lesson.stem, dest="skill-md", no_push=True)
    assert lesson.is_file() and snapshot(project) == before
    if local.exists():
        assert FACT not in local.read_text()


def test_duplicate_keeps_project_bucket_owner(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach() == 0
    lesson, = (env.ledger / "skills/self-learn/pending").glob("*.md")
    other = env.host / "plugins/other/skills/self-learn/SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("# Another skill\n")
    commit_all(env.host)
    assert teach() == 0
    assert len(list(lesson.parent.glob("*.md"))) == 2
    for dest in ["claude-md", "reference", "new-skill:other", "hook"]:
        with pytest.raises(verbs.VerbError, match="skill-md"):
            verbs.route(env.ledger, lesson.stem, dest=dest, no_push=True)
    verbs.route(env.ledger, lesson.stem, dest="skill-md", no_push=True)
    assert FACT in entry.with_name("SKILL.local.md").read_text()
    assert other.read_text() == "# Another skill\n"


def test_private_skill_follows_rebind_without_project_bucket(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    target = tmp_path / "moved"
    project.rename(target)
    local = (target / entry.relative_to(project)).with_name("SKILL.local.md")
    local.unlink()
    hosts.host_rebind(env.ledger, str(project), target)
    assert FACT in local.read_text()
    assert hosts.records_targeting(env.ledger, target) == [lesson.stem]
    assert str(target) in git(env.ledger, "show", "HEAD:skills/self-learn/meta.yaml").stdout


def test_installed_routing_guidance_is_live_and_ledger_only(tmp_path, monkeypatch):
    from self_learn import selfcheck, worker
    from self_learn.ledger_ops import QueueEntry
    from self_learn.records import Record

    env, project, entry = setup_project(tmp_path, monkeypatch)
    runtime = tmp_path / "runtime"
    (runtime / "skills").mkdir(parents=True)
    (runtime / "skills/self-learn").symlink_to(entry.parent, target_is_directory=True)
    monkeypatch.setattr(selfcheck, "claude_runtime_dir", lambda: runtime)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    assert cli.main(["teach", "--user", "--type", "knowledge", "--fact", "Other lesson.", "--no-push"]) == 0
    pending, = (env.ledger / "user/pending").glob("*.md")
    item = QueueEntry(path=pending, record=Record.from_path(pending))
    local = entry.with_name("SKILL.local.md")
    text = local.read_text()
    local.write_text(text.replace(FACT, "Host-only text."))
    for prompt, roster in [worker.compose_batch_prompt(env.ledger, [item]), worker.compose_single_prompt(env.ledger, item)]:
        assert prompt.count(FACT) == 1 and lesson.stem in prompt
        assert "Host-only text." not in prompt
    local.write_text(text)
    verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    prompt, _ = worker.compose_single_prompt(env.ledger, item)
    assert "Other lesson." in prompt and FACT not in prompt


def test_shipped_skill_and_commands_read_the_ignored_sibling():
    plugin = Path(__file__).resolve().parents[2]
    assert READ in (plugin / "skills/self-learn/SKILL.md").read_text().splitlines()
    for command in ("teach", "review"):
        assert "SKILL.local.md" in (plugin / f"commands/{command}.md").read_text()
    assert "SKILL.local.md" in (plugin.parents[1] / ".gitignore").read_text().splitlines()


def test_recompile_never_recreates_absent_retired_sibling(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    local = entry.with_name("SKILL.local.md")
    verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    assert local.read_text() == f"{BEGIN_MARKER}\n{END_MARKER}\n"
    local.unlink()
    result = verbs.recompile(env.ledger, no_push=True)
    assert entry.is_file() and not local.exists(), result


def test_late_tracking_refuses_even_cleanup(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    local = entry.with_name("SKILL.local.md")
    before = local.read_bytes()
    assert FACT.encode() in before
    git(project, "add", "-f", str(local))
    with pytest.raises(verbs.VerbError, match="tracked"):
        verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    assert local.read_bytes() == before


def test_legacy_root_bucket_never_follows_a_project(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach(name="s") == 0
    lesson, = (env.ledger / "skills/s/pending").glob("*.md")
    env.skill_dir.rename(tmp_path / "former-root-skill")
    entry.parent.rename(entry.parent.with_name("s"))
    with pytest.raises(verbs.VerbError):
        verbs.route(env.ledger, lesson.stem, dest="skill-md", no_push=True)
    assert teach(name="s") != 0
    assert lesson.is_file() and not (entry.parent.with_name("s") / "SKILL.local.md").exists()


def test_discovery_uses_entry_and_checks_local_delivery(tmp_path, monkeypatch):
    from self_learn import reachability, library_page

    env, project, entry = setup_project(tmp_path, monkeypatch, root=False)
    runtime = tmp_path / "runtime"
    (runtime / "skills").mkdir(parents=True)
    (runtime / "skills/self-learn").symlink_to(entry.parent, target_is_directory=True)
    (runtime / "settings.json").write_text("{}")
    assert teach("--route", "--dest", "skill-md") == 0
    local = entry.with_name("SKILL.local.md")
    verdict, = reachability.reachability_rows(env.ledger, runtime, configuration_only=True)
    assert verdict.state == "reachable" and verdict.target == str(local)
    row = library_page._directory(env.ledger)[1]["skill", "self-learn"]
    assert row["registered"] and row["full_path"].endswith("plugins/demo/skills/self-learn")
    entry.write_text("# No reader\n")
    verdict, = reachability.reachability_rows(env.ledger, runtime, configuration_only=True)
    assert verdict.state == "unreachable" and "SKILL.local.md" in verdict.detail
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    assert local.read_text() == f"{BEGIN_MARKER}\n{END_MARKER}\n"


def test_mode_change_after_cleanup_cannot_republish_history(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    before = snapshot(project)
    hosts.host_set_mode(env.ledger, project, "git")
    assert "mode: git" in git(env.ledger, "show", "HEAD:skills/self-learn/meta.yaml").stdout
    verbs.recompile(env.ledger, no_push=True)
    assert snapshot(project) == before
    assert git(project, "check-ignore", "-v", str(entry.with_name("SKILL.local.md"))).stdout


def test_gate_only_keeps_the_private_binding(tmp_path, monkeypatch, capsys):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    capsys.readouterr()
    assert cli.main(["host", "remove", str(project), "--gate-only"]) == 0
    assert "still be read" in capsys.readouterr().out
    with pytest.raises(hosts.HostsError, match="plain"):
        hosts.host_add(env.ledger, project, "project", mode="git")
    assert FACT in entry.with_name("SKILL.local.md").read_text()
    hosts.host_add(env.ledger, project, "project", mode="plain")
    assert teach() == 0


def test_cleaned_project_skill_does_not_owe_a_section_or_registration(tmp_path, monkeypatch):
    from self_learn import selfcheck

    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    local = entry.with_name("SKILL.local.md")
    assert local in selfcheck._section_targets(env.ledger)
    verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    local.unlink()
    assert local not in selfcheck._section_targets(env.ledger)
    hosts.host_remove(env.ledger, project)
    assert selfcheck._check_hosts(env.ledger)[0] == selfcheck.Verdict.PASS
    result = verbs.recompile(env.ledger, no_push=True)
    assert lesson.stem in result.gone and not result.warnings


@pytest.mark.parametrize("nested", [False, True])
def test_private_lesson_survives_git_renames(tmp_path, monkeypatch, nested):
    env, repo, entry = setup_project(tmp_path, monkeypatch)
    project = repo
    if nested:
        hosts.host_remove(env.ledger, repo)
        project = repo / "inside[1]"
        project.mkdir()
        (repo / "plugins").rename(project / "plugins")
        entry = project / entry.relative_to(repo)
        commit_all(repo)
        hosts.host_add(env.ledger, project, "project", mode="plain")
    assert teach("--route", "--dest", "skill-md") == 0
    assert FACT in entry.with_name("SKILL.local.md").read_text()
    plugin = project / "plugins/demo"
    for old, new in [(plugin, plugin.with_name("renamed")),
                     (project / "plugins/renamed/skills/self-learn", project / "plugins/renamed/skills/other")]:
        git(repo, "mv", str(old), str(new))
        entry = new / entry.relative_to(old)
        local = entry.with_name("SKILL.local.md")
        assert FACT in local.read_text()
        commit_all(repo, "rename")
        tree = git(repo, "ls-tree", "-r", "--name-only", "HEAD").stdout.splitlines()
        assert entry.relative_to(repo).as_posix() in tree
        assert local.relative_to(repo).as_posix() not in tree
        git(repo, "check-ignore", "-q", str(local))


@pytest.mark.parametrize("case", ["registry", "ambiguous", "missing", "unregistered", "unknown", "malformed"])
def test_miner_skill_landing(tmp_path, monkeypatch, case):
    from self_learn import intents, miner

    env, project, entry = setup_project(tmp_path, monkeypatch)
    home = env.ledger
    registry = home / "hosts.yaml"
    original = registry.read_bytes()
    name = "self-learn"
    if case == "registry":
        registry.write_text("projects: [")
    elif case == "ambiguous":
        name = "s"
        entry.parent.rename(entry.parent.with_name(name))
    elif case in ("missing", "unregistered"):
        assert teach() == 0
        if case == "missing":
            project.rename(tmp_path / "offline")
        else:
            hosts.host_remove(home, project)
    else:
        name = "unknown" if case == "unknown" else "s*"

    ref = {"session": "session", "line": 7, "uuid": "event", "role": "user",
           "project_dir": "-proj", "file": "session.jsonl", "entry_ts": "2026-10-01T10:00:03.000Z"}
    lesson = {"id": "L1", "shape": "correction", "scope": f"skill:{name}", "type": "knowledge",
              "fact": "Check the spare cable first.", "evidence": [{"ref": ref, "quote": None}],
              "steps": [], "why_durable": "recurs"}
    result = miner.MineResult(status="ok")
    st = miner._Landing(home, result, 10, set(), set())
    with intents.ledger_write(home):
        if case in ("unknown", "malformed"):
            assert miner._land_lesson(st, lesson, None) == miner.DROPPED
            assert not result.landed
            return
        with pytest.raises(miner._LandingHeld):
            miner._land_lesson(st, lesson, None)
        assert not result.landed and not st.origins
        if case == "missing":
            (tmp_path / "offline").rename(project)
        elif case == "ambiguous":
            entry.parent.with_name(name).rename(entry.parent)
        else:
            registry.write_bytes(original)
        assert miner._land_lesson(st, lesson, None) == miner.LANDED
        rid, = result.landed
        assert lesson["fact"] in (home / "skills" / name / "pending" / f"{rid}.md").read_text()


@pytest.mark.parametrize("mode", ["plain", "git"])
def test_rebind_renamed_plugin_in_place(tmp_path, monkeypatch, mode):
    from self_learn import compiled, selfcheck

    env, project, entry = setup_project(tmp_path, monkeypatch, mode)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    git(project, "mv", "plugins/demo", "plugins/renamed")
    commit_all(project)
    target = project / "plugins/renamed/skills/self-learn" / ("SKILL.local.md" if mode == "plain" else "SKILL.md")
    before = target.read_bytes()
    assert lesson.stem.encode() in before
    warnings = []
    hosts.host_rebind(env.ledger, str(project), project, warnings=warnings)
    assert not warnings and before == target.read_bytes()
    assert "plugin: renamed" in git(env.ledger, "show", "HEAD:skills/self-learn/meta.yaml").stdout
    keys = compiled.load_record(env.ledger, hosts.slug_for(project))["targets"]
    assert any("plugins/renamed/" in k for k in keys) and not any("plugins/demo/" in k for k in keys)
    assert selfcheck._check_hosts(env.ledger)[0] == selfcheck.Verdict.PASS
    verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    assert FACT not in target.read_text()


@pytest.mark.parametrize("when", ["before", "after"])
def test_delete_project_skill_and_retire(tmp_path, monkeypatch, when):
    import shutil
    from self_learn import selfcheck

    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    if when == "before":
        shutil.rmtree(entry.parent)
    verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    if when == "after":
        shutil.rmtree(entry.parent)
    result = verbs.recompile(env.ledger, no_push=True)
    assert lesson.stem in result.gone and not result.warnings
    assert selfcheck._check_hosts(env.ledger)[0] == selfcheck.Verdict.PASS
    target = tmp_path / "moved"
    project.rename(target)
    hosts.host_rebind(env.ledger, str(project), target)
    assert str(target) in git(env.ledger, "show", "HEAD:skills/self-learn/meta.yaml").stdout
    assert not (target / entry.parent.relative_to(project)).exists()
    hosts.host_remove(env.ledger, target)


def test_no_implicit_retirement_or_rebind_if_moved_lesson_survives(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    git(project, "mv", "plugins/demo", "plugins/renamed")
    duplicate = project / "plugins/other/skills/self-learn/SKILL.md"
    duplicate.parent.mkdir(parents=True)
    duplicate.write_text(READ + "\n")
    before = snapshot(env.ledger)
    with pytest.raises(verbs.VerbError):
        verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    with pytest.raises(hosts.HostsError):
        hosts.host_rebind(env.ledger, str(project), project)
    assert snapshot(env.ledger) == before


@pytest.mark.parametrize("damage", ["foreign", "invalid", "unparseable"])
def test_unrelated_skill_meta_does_not_block_host_commands(tmp_path, monkeypatch, damage):
    import os
    from self_learn import selfcheck

    env, project, entry = setup_project(tmp_path, monkeypatch)
    meta = env.ledger / "skills/elsewhere/meta.yaml"
    meta.parent.mkdir(parents=True)
    foreign = "/home/elsewhere/project" if os.name == "nt" else r"C:\Users\example\project"
    raw = {"foreign": f"path: '{foreign}'\nplugin: demo\nmode: plain\n",
           "invalid": f"path: '{tmp_path / 'elsewhere'}'\nplugin: .\nmode: plain\n",
           "unparseable": "path: ["}[damage]
    meta.write_text(raw)
    commit_all(env.ledger)
    other = tmp_path / "local"
    init_repo(other)
    (other / "README.md").write_text("project")
    commit_all(other)
    hosts.host_add(env.ledger, other, "project", mode="git")
    hosts.host_set_mode(env.ledger, project, "git")
    new = tmp_path / "moved"
    project.rename(new)
    hosts.host_rebind(env.ledger, str(project), new)
    assert hosts.is_project_host(hosts.load_hosts(env.ledger), new)
    assert meta.read_text() == raw
    verdict, detail = selfcheck._check_hosts(env.ledger)
    if damage == "foreign":
        assert verdict == selfcheck.Verdict.PASS and "inactive" in detail and "elsewhere" in detail
    else:
        assert verdict == selfcheck.Verdict.FAIL and "elsewhere" in detail


def test_duplicate_keeps_existing_root_bucket_for_teach_and_replace(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md", name="s") == 0
    lesson, = (env.ledger / "skills/s/resolved").glob("*.md")
    entry.parent.rename(entry.parent.with_name("s"))
    before = (entry.parent.with_name("s") / "SKILL.md").read_bytes()
    assert teach(name="s") == 0
    verbs.replace_lesson(env.ledger, lesson.stem, fact="Use the spare cable.",
                         because="correct the procedure", no_push=True)
    assert "Use the spare cable." in (env.skill_dir / "SKILL.md").read_text()
    assert not (env.ledger / "skills/s/meta.yaml").exists()
    assert (entry.parent.with_name("s") / "SKILL.md").read_bytes() == before
    assert not (entry.parent.with_name("s") / "SKILL.local.md").exists()


def test_duplicate_new_name_is_refused(tmp_path, monkeypatch, capsys):
    env, project, entry = setup_project(tmp_path, monkeypatch, name="s")
    assert teach(name="s") != 0
    assert "ambiguous" in capsys.readouterr().err
    assert not list((env.ledger / "skills/s").glob("*/lrn-*.md"))


@pytest.mark.parametrize("folder", ["project", "plugins"])
def test_private_name_survives_ancestor_rename(tmp_path, monkeypatch, folder):
    env, repo, entry = setup_project(tmp_path, monkeypatch)
    hosts.host_remove(env.ledger, repo)
    project = repo / "sub"
    project.mkdir()
    (repo / "plugins").rename(project / "plugins")
    commit_all(repo)
    hosts.host_add(env.ledger, project, "project", mode="plain")
    assert teach("--route", "--dest", "skill-md") == 0
    old = project if folder == "project" else project / "plugins"
    new = old.with_name("sub2" if folder == "project" else "extensions")
    git(repo, "mv", str(old), str(new))
    moved = new / (project / entry.relative_to(repo)).relative_to(old)
    local = moved.with_name("SKILL.local.md")
    assert FACT in local.read_text()
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "rename ancestor")
    paths = git(repo, "ls-tree", "-r", "--name-only", "HEAD").stdout.splitlines()
    assert moved.relative_to(repo).as_posix() in paths
    assert local.relative_to(repo).as_posix() not in paths
    git(repo, "check-ignore", "-q", str(local))
    assert "SKILL.local.md" in (repo / ".git/info/exclude").read_text().splitlines()


@pytest.mark.parametrize("damage", ["lost", "staged", "committed", "head-only", "orphan"])
def test_selfcheck_private_file_even_after_move(tmp_path, monkeypatch, damage):
    from self_learn import selfcheck

    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    assert selfcheck._check_hosts(env.ledger)[0] == selfcheck.Verdict.PASS
    local = entry.with_name("SKILL.local.md")
    if damage == "orphan":
        other = project / "extensions/old/SKILL.local.md"
        other.parent.mkdir(parents=True)
        other.write_bytes(local.read_bytes())
        local = other
        (local.parent / ".gitignore").write_text("!SKILL.local.md\n")
    elif damage == "lost":
        exclude = project / ".git/info/exclude"
        lines = exclude.read_text().splitlines(keepends=True)
        assert any("SKILL.local.md" in line for line in lines)
        exclude.write_text("".join(line for line in lines if "SKILL.local.md" not in line))
    else:
        git(project, "add", "-f", str(local))
        if damage != "staged":
            git(project, "commit", "-qm", "track private file")
        if damage == "head-only":
            git(project, "rm", "--cached", str(local))
    verdict, message = selfcheck._check_hosts(env.ledger)
    assert verdict == selfcheck.Verdict.FAIL and str(local) in message, message


def test_selfcheck_distinguishes_committed_project_file_from_private_lesson(tmp_path, monkeypatch):
    from self_learn import selfcheck

    env, project, entry = setup_project(tmp_path, monkeypatch)
    own = project / "docs/SKILL.local.md"
    own.parent.mkdir()
    own.write_text("# Local project instructions\n")
    commit_all(project)
    assert git(project, "show", "HEAD:docs/SKILL.local.md").stdout == own.read_text()
    verdict, detail = selfcheck._check_hosts(env.ledger)
    assert verdict == selfcheck.Verdict.PASS, detail

    assert teach("--route", "--dest", "skill-md") == 0
    private = entry.with_name("SKILL.local.md")
    assert BEGIN_MARKER in private.read_text() and FACT in private.read_text()
    git(project, "add", "-f", str(private))
    git(project, "commit", "-qm", "track private lesson")
    verdict, detail = selfcheck._check_hosts(env.ledger)
    assert verdict == selfcheck.Verdict.FAIL and str(private) in detail, detail
    assert str(own) not in detail


@pytest.mark.parametrize("version", ["index", "head"])
def test_selfcheck_marker_in_git_even_if_working_copy_changed(tmp_path, monkeypatch, version):
    from self_learn import selfcheck

    env, project, entry = setup_project(tmp_path, monkeypatch, "git")
    local = project / "docs/SKILL.local.md"
    local.parent.mkdir()
    local.write_text(f"{BEGIN_MARKER}\n{FACT}\n{END_MARKER}\n")
    git(project, "add", str(local))
    if version == "head":
        git(project, "commit", "-qm", "commit a moved private file")
        git(project, "rm", "--cached", str(local))
        (project / ".gitignore").write_text("SKILL.local.md\n")
    local.write_text("# Public instructions\n")
    verdict, detail = selfcheck._check_hosts(env.ledger)
    assert verdict == selfcheck.Verdict.FAIL and str(local) in detail, detail


def test_private_inventory_skips_ignored_build_trees(tmp_path, monkeypatch):
    from self_learn import gitops, selfcheck

    env, project, entry = setup_project(tmp_path, monkeypatch)
    (project / ".gitignore").write_text("build/\n")
    ignored = project / "build/copied/SKILL.local.md"
    ignored.parent.mkdir(parents=True)
    ignored.write_text(BEGIN_MARKER)
    exposed = project / "moved/SKILL.local.md"
    exposed.parent.mkdir()
    exposed.write_text(BEGIN_MARKER)
    listed = []
    original = gitops._git_ok

    def observe(repo, *args):
        result = original(repo, *args)
        if repo == project and args[0] == "ls-files":
            listed.extend(result.stdout.split("\0"))
        return result

    monkeypatch.setattr(gitops, "_git_ok", observe)
    verdict, detail = selfcheck._check_hosts(env.ledger)
    assert verdict == selfcheck.Verdict.FAIL and str(exposed) in detail, detail
    assert exposed.relative_to(project).as_posix() in listed
    assert ignored.relative_to(project).as_posix() not in listed
