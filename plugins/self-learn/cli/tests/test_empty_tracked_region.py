"""The nightly maintenance takes self-learn's empty markers out of a file git
tracks in a plain host.

Live: four plain hosts' CLAUDE.md files (committed by their owner) kept the
begin and end marker lines after their last lesson left. Self-learn may never
write a lesson into such a file again, so the pair only told readers that
self-learn manages a file it cannot touch, and every full `recompile`
complained about it.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from self_learn import compiled, compilers, maintenance, notices, selfcheck, verbs
from self_learn.compilers import BEGIN_MARKER, END_MARKER
from self_learn.hosts import host_slug
from support import commit_all, git, make_env
from test_tracked_target_guard import _head, _lesson, _plain_repo_host, _status

REGION = f"{BEGIN_MARKER}\n{END_MARKER}\n"


@pytest.fixture(autouse=True)
def redirect(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


def _emptied(tmp_path, *, rid="lrn-9b000001", tail=""):
    """A plain host whose tracked, committed CLAUDE.md holds only the empty
    pair of what self-learn once wrote there; `(home, host, original text)`."""
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path, track_claude_md=False)
    target = host / "CLAUDE.md"
    original = target.read_text(encoding="utf-8")
    _lesson(home, host, rid)
    verbs.route(home, rid, dest="claude-md", no_push=True)
    if tail:
        with target.open("a", encoding="utf-8") as fh:
            fh.write(tail)
    git(host, "add", "-f", "CLAUDE.md")
    git(host, "commit", "-q", "-m", "track it")
    verbs.retire(home, rid, covered_by="skill-md:canon", no_push=True)
    git(host, "commit", "-q", "-am", "commit the removal")
    notices.mark_done(home, notices.all_notices(home)[0].id)
    assert REGION in target.read_text(encoding="utf-8")  # control: the leftover is there
    return home, host, original


def _entry(home: Path, host: Path):
    data = compiled.load_record(home, host_slug(home, host, scope_kind="project"))
    return compiled.entry_for(
        data, compiled.region_key(host, host / "CLAUDE.md", "managed"), region="managed"
    )


def _night(home, tmp_path, day=0):
    return maintenance.run(home, tmp_path / "cache", now=time.time() + day * 86400)


@pytest.mark.parametrize("tail", ["", "\n## Written later\n\nstays.\n"])
def test_the_nightly_job_takes_the_empty_pair_out_and_leaves_the_commit(tmp_path, tail):
    home, host, original = _emptied(tmp_path, tail=tail)
    head = _head(host)
    assert _entry(home, host) is not None  # control

    result = _night(home, tmp_path)

    text = (host / "CLAUDE.md").read_text(encoding="utf-8")
    assert text == original.rstrip("\n") + "\n" + tail
    assert result.regions_removed == [str(host / "CLAUDE.md")]
    assert _head(host) == head and _status(host) == " M CLAUDE.md\n"  # a person's commit
    assert _entry(home, host) is None
    live = [n for n in notices.all_notices(home) if n.done_at is None]
    assert [n.condition["file"] for n in live] == [str(host / "CLAUDE.md")]
    assert git(home, "status", "--porcelain").stdout == ""
    assert "By: maintenance" in git(home, "log", "-1", "--format=%b").stdout
    # and it is over: nothing to do the next night, and nothing puts it back
    ledger_head = _head(home)
    assert _night(home, tmp_path, 1).status == "idle"
    again = verbs.recompile(home, no_push=True)
    assert not [w for w in again.warnings if "CLAUDE.md" in w], again.warnings
    assert (host / "CLAUDE.md").read_text(encoding="utf-8") == text
    assert _head(home) == ledger_head
    verdict, words = selfcheck._check_drift(home)
    assert verdict is selfcheck.Verdict.PASS, words


def test_recompile_does_not_complain_about_an_empty_pair_it_has_nothing_to_write_to(tmp_path):
    home, host, _original = _emptied(tmp_path)
    result = verbs.recompile(home, no_push=True)
    assert not [w for w in result.warnings if "CLAUDE.md" in w], result.warnings


@pytest.mark.parametrize("case", ["live", "hand-text", "untracked", "only-markers", "no-record"])
def test_what_the_job_leaves_alone(tmp_path, case):
    home, host, _original = _emptied(tmp_path)
    target = host / "CLAUDE.md"
    if case == "live":
        # still routed there (its line lost from the file): never an empty target
        path = next((home / "projects").glob("*/resolved/lrn-9b000001.md"))
        body = path.read_text(encoding="utf-8")
        body = "\n".join(
            "status: routed" if line.startswith("status:")
            else "superseded_by: null" if line.startswith("superseded_by:") else line
            for line in body.split("\n"))
        path.write_text(body, encoding="utf-8")
        commit_all(home, "live again")
    elif case == "hand-text":
        target.write_text(target.read_text().replace(
            BEGIN_MARKER + "\n", BEGIN_MARKER + "\n- mine\n"), encoding="utf-8")
    elif case == "untracked":
        git(host, "rm", "-q", "--cached", "CLAUDE.md")
        git(host, "commit", "-q", "-m", "untrack")
    elif case == "only-markers":
        target.write_text(REGION, encoding="utf-8")
    elif case == "no-record":
        key = compiled.region_key(host, target, "managed")
        compiled.delete_entry(home, host_slug(home, host, scope_kind="project"), key)
        commit_all(home, "no record")
    before = target.read_bytes()

    result = _night(home, tmp_path)

    assert result.regions_removed == []
    assert target.read_bytes() == before


def test_an_owner_who_deleted_the_pair_themself_has_only_the_record_cleared(tmp_path):
    home, host, original = _emptied(tmp_path)
    (host / "CLAUDE.md").write_text(original, encoding="utf-8")
    _night(home, tmp_path)
    assert (host / "CLAUDE.md").read_text(encoding="utf-8") == original
    assert _entry(home, host) is None


@pytest.mark.parametrize("text, expected", [
    (f"a\n\n{REGION}", "a\n"),
    (f"a\n\n{REGION}\nb\n", "a\n\nb\n"),
    (f"{REGION}\nb\n", "b\n"),
    (f"a\n{REGION}b\n", "a\nb\n"),
    (f"a\r\n\r\n{BEGIN_MARKER}\r\n{END_MARKER}\r\n", "a\r\n"),
    (REGION, None),  # nothing else in the file: it would be left empty
    ("a\n", None),
    (f"a\n\n{BEGIN_MARKER}\n- x\n{END_MARKER}\n", None),
    (f"{REGION}\nb\n{REGION}", None),
])
def test_only_lines_leave_the_text(text, expected):
    got = compilers.without_empty_region(text)
    assert got == expected
    if expected is not None:
        assert verbs._only_lines_removed(text.encode(), expected.encode())
