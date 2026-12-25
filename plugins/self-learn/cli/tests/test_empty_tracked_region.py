"""Self-learn's empty marker pair left in a file git tracks, in a plain host.

Live: four plain hosts' CLAUDE.md files (committed by their owner) kept the
begin and end marker lines after their last lesson left. Self-learn may never
write a lesson into such a file again, and every full `recompile` refused the
file for a lesson that did not exist. Nothing here edits the file: `recompile`
passes over it, and `--selftest` names it so its owner can delete the lines.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from self_learn import compiled, maintenance, notices, selfcheck, verbs
from self_learn.compilers import BEGIN_MARKER, END_MARKER
from self_learn.hosts import host_slug
from support import commit_all, git, make_env
from test_tracked_target_guard import _head, _lesson, _plain_repo_host, _status

REGION = f"{BEGIN_MARKER}\n{END_MARKER}\n"


@pytest.fixture(autouse=True)
def redirect(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


def _emptied(tmp_path, *, rid="lrn-9b000001"):
    """A plain host whose tracked, committed CLAUDE.md holds only the empty
    pair of what self-learn once wrote there; `(home, host, original text)`."""
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path, track_claude_md=False)
    target = host / "CLAUDE.md"
    original = target.read_text(encoding="utf-8")
    _lesson(home, host, rid)
    verbs.route(home, rid, dest="claude-md", no_push=True)
    git(host, "add", "-f", "CLAUDE.md")
    git(host, "commit", "-q", "-m", "track it")
    verbs.retire(home, rid, covered_by="skill-md:canon", no_push=True)
    git(host, "commit", "-q", "-am", "commit the removal")
    notices.mark_done(home, notices.all_notices(home)[0].id)
    assert REGION in target.read_text(encoding="utf-8")  # control: the leftover is there
    return home, host, original


def _night(home, tmp_path, day=0):
    return maintenance.run(home, tmp_path / "cache", now=time.time() + day * 86400)


def _linked_rules(home, host, tmp_path) -> Path:
    """The host's `.claude/rules` replaced by a link into another checkout
    that tracks a rules file holding the same empty pair, and a compile
    record that names it: the file the job must never reach."""
    other = tmp_path / "someone-elses-repo"
    (other / "rules").mkdir(parents=True)
    git(other, "init", "-q")
    victim = other / "rules" / "topic.md"
    victim.write_text(f"theirs\n\n{REGION}", encoding="utf-8")
    commit_all(other, "their rules")
    rules = host / ".claude" / "rules"
    rules.parent.mkdir(exist_ok=True)
    rules.symlink_to(other / "rules", target_is_directory=True)
    record = compiled.compiled_record_path(home, host_slug(home, host, scope_kind="project"))
    text = record.read_text(encoding="utf-8")
    assert "  CLAUDE.md:\n" in text
    entry = text.split("  CLAUDE.md:\n", 1)[1]
    record.write_text(text + "  .claude/rules/topic.md:\n" + entry, encoding="utf-8")
    commit_all(home, "a record naming the linked file")
    return victim


@pytest.mark.parametrize("world", ["plain", "linked-rules", "indented"])
def test_the_nightly_job_writes_no_file_git_tracks(tmp_path, world):
    home, host, _original = _emptied(tmp_path)
    target = host / "CLAUDE.md"
    if world == "linked-rules":
        target = _linked_rules(home, host, tmp_path)
    elif world == "indented":  # their own edits, right beside the markers
        target.write_text(target.read_text(encoding="utf-8").replace(
            REGION, f" \t\n  {BEGIN_MARKER}\n{END_MARKER}   \n"), encoding="utf-8")
    before, head = target.read_bytes(), _head(home)
    assert BEGIN_MARKER.encode() in before  # control

    _night(home, tmp_path)

    assert target.read_bytes() == before
    assert _head(home) == head and git(home, "status", "--porcelain").stdout == ""


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_recompile_passes_over_an_empty_pair_it_has_nothing_to_write_to(tmp_path, newline):
    home, host, _original = _emptied(tmp_path)
    target = host / "CLAUDE.md"
    target.write_bytes(target.read_bytes().replace(b"\n", newline.encode()))
    before = target.read_bytes()
    result = verbs.recompile(home, no_push=True)
    assert not [w for w in result.warnings if "CLAUDE.md" in w], result.warnings
    assert target.read_bytes() == before


@pytest.mark.parametrize("broken", [
    f"{REGION}\nmine\n\n{REGION}", f"{BEGIN_MARKER}\n", f"{END_MARKER}\n{BEGIN_MARKER}\n",
])
def test_a_broken_pair_stops_neither_the_night_nor_another_host(tmp_path, broken):
    """Two pairs, half a pair or a reversed one: that file is reported and
    every other target is still compiled."""
    home, host, _original = _emptied(tmp_path)
    (host / "CLAUDE.md").write_text(f"mine\n\n{broken}", encoding="utf-8")
    result = verbs.recompile(home, no_push=True)
    assert [w for w in result.warnings if str(host / "CLAUDE.md") in w], result.warnings


def _drift(home) -> str:
    verdict, words = selfcheck._check_drift(home)
    assert verdict is selfcheck.Verdict.PASS, words
    return words


@pytest.mark.parametrize("only_markers", [False, True])
def test_the_self_check_names_the_file_and_says_the_lines_can_go(tmp_path, only_markers):
    home, host, original = _emptied(tmp_path)
    target = host / "CLAUDE.md"
    if only_markers:
        target.write_text(REGION, encoding="utf-8")
    words = _drift(home)
    assert str(target) in words and "delete" in words and "by hand" in words
    target.write_text(original, encoding="utf-8")  # they did
    assert str(target) not in _drift(home)
    again = verbs.recompile(home, no_push=True)
    assert not [w for w in again.warnings if "CLAUDE.md" in w], again.warnings


@pytest.mark.parametrize("case", ["live", "hand-text", "untracked", "broken", "outside"])
def test_what_the_self_check_does_not_name(tmp_path, case):
    home, host, _original = _emptied(tmp_path)
    target = host / "CLAUDE.md"
    assert str(target) in _drift(home)  # control
    if case == "live":
        path = next((home / "projects").glob("*/resolved/lrn-9b000001.md"))
        path.write_text("\n".join(
            "status: routed" if line.startswith("status:")
            else "superseded_by: null" if line.startswith("superseded_by:") else line
            for line in path.read_text(encoding="utf-8").split("\n")), encoding="utf-8")
        commit_all(home, "live again")
    elif case == "hand-text":
        target.write_text(target.read_text(encoding="utf-8").replace(
            BEGIN_MARKER + "\n", BEGIN_MARKER + "\n- mine\n"), encoding="utf-8")
    elif case == "untracked":
        git(host, "rm", "-q", "--cached", "CLAUDE.md")
        git(host, "commit", "-q", "-m", "untrack")
    elif case == "broken":
        target.write_text(target.read_text(encoding="utf-8") + REGION, encoding="utf-8")
    elif case == "outside":
        target = _linked_rules(home, host, tmp_path)
    _verdict, words = selfcheck._check_drift(home)
    assert "someone-elses-repo" not in words and "topic.md" not in words
    assert ("by hand" in words) is (case == "outside")  # the host's own file is still named


def test_a_repo_registered_both_ways_is_named_too(tmp_path):
    home, host, _original = _emptied(tmp_path)
    hosts_yaml = home / "hosts.yaml"
    text = hosts_yaml.read_text(encoding="utf-8")
    assert "skills_root:" in text
    hosts_yaml.write_text("\n".join(
        f"skills_root: {host}" if line.startswith("skills_root:") else line
        for line in text.split("\n")), encoding="utf-8")
    commit_all(home, "registered twice")
    assert str(host / "CLAUDE.md") in _drift(home)
