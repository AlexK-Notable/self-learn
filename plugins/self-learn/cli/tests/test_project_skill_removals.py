"""Removal by Git leaves private files behind."""
import pytest

from self_learn import hosts, verbs
from self_learn.compilers import BEGIN_MARKER, END_MARKER
from support import commit_all, git
from test_project_skills import FACT, setup_project, snapshot, teach


def change_upstream(tmp_path, project, *, rename):
    other = tmp_path / "author"
    git(tmp_path, "clone", "-q", str(project), str(other))
    git(other, "config", "user.name", "Author")
    git(other, "config", "user.email", "author@example.com")
    if rename:
        git(other, "mv", "plugins/demo", "plugins/renamed")
    else:
        git(other, "rm", "-r", "plugins/demo")
    commit_all(other)
    git(project, "pull", "--ff-only", str(other), "main")
    assert git(project, "rev-parse", "HEAD").stdout == git(other, "rev-parse", "HEAD").stdout


@pytest.mark.parametrize("action", ["rm", "pull-delete", "pull-rename"])
@pytest.mark.parametrize("retired", [False, True])
def test_git_removes_only_the_entry(tmp_path, monkeypatch, action, retired):
    from self_learn import selfcheck

    env, project, entry = setup_project(tmp_path, monkeypatch)
    home = env.ledger
    for _ in range(2):
        assert teach("--route", "--dest", "skill-md") == 0
    one, two = sorted(p.stem for p in (home / "skills/self-learn/resolved").glob("*.md"))
    local = entry.with_name("SKILL.local.md")
    assert one in local.read_text() and two in local.read_text()

    def retire_both(target):
        verbs.retire(home, one, covered_by="reference:manual.md", no_push=True)
        assert two in target.read_text() and one not in target.read_text()
        git(project, "check-ignore", "-q", str(target))
        verbs.retire(home, two, covered_by="reference:manual.md", no_push=True)
        assert not target.exists() or target.read_text() == f"{BEGIN_MARKER}\n{END_MARKER}\n"

    if retired:
        retire_both(local)
    if action == "rm":
        git(project, "rm", "-r", "plugins/demo")
        git(project, "commit", "-qm", "delete plugin")
    else:
        change_upstream(tmp_path, project, rename=action == "pull-rename")
    assert not entry.exists() and local.is_file()
    git(project, "check-ignore", "-q", str(local))
    if not retired:
        assert one in local.read_text() and two in local.read_text()
    if action == "pull-rename":
        warnings = []
        hosts.host_rebind(home, str(project), project, warnings=warnings)
        assert not warnings
        assert not local.exists() or FACT not in local.read_text()
        local = project / "plugins/renamed/skills/self-learn/SKILL.local.md"
        if not retired:
            assert one in local.read_text() and two in local.read_text()
            git(project, "check-ignore", "-q", str(local))
        assert teach() == 0
    if not retired:
        retire_both(local)
    assert not verbs.recompile(home, no_push=True).warnings
    verdict, detail = selfcheck._check_hosts(home)
    assert verdict == selfcheck.Verdict.PASS, detail
    git(project, "add", "-A")
    assert "SKILL.local.md" not in git(project, "ls-files").stdout
    moved = tmp_path / "moved"
    project.rename(moved)
    hosts.host_rebind(home, str(project), moved)
    assert selfcheck._check_hosts(home)[0] == selfcheck.Verdict.PASS


def test_retire_does_not_abandon_a_private_file_moved_into_root(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch)
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    new = env.skill_dir.parent / entry.parent.name
    entry.parent.rename(new)
    local = new / "SKILL.local.md"
    assert lesson.stem in local.read_text()
    before = snapshot(env.ledger)
    with pytest.raises(verbs.VerbError, match="SKILL.local.md"):
        verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    assert snapshot(env.ledger) == before
    assert lesson.stem in local.read_text()


def test_unrelated_skill_link_does_not_block_retirement(tmp_path, monkeypatch):
    env, project, entry = setup_project(tmp_path, monkeypatch, "git")
    assert teach("--route", "--dest", "skill-md") == 0
    lesson, = (env.ledger / "skills/self-learn/resolved").glob("*.md")
    git(project, "rm", "-r", "plugins/demo")
    git(project, "commit", "-qm", "delete plugin")
    link = project / "plugins/other/skills/unrelated"
    link.parent.mkdir(parents=True)
    link.symlink_to(env.skill_dir, target_is_directory=True)
    before = snapshot(env.host)
    verbs.retire(env.ledger, lesson.stem, covered_by="reference:manual.md", no_push=True)
    assert not hosts.records_targeting(env.ledger, project)
    assert snapshot(env.host) == before
