"""S-NEXT-w17-osfit: when Git has no name or email, self-learn says so in its
own words, once, without Git's "Please tell me who you are" block, never sets
an identity itself, and keeps its exit codes; every other commit failure
keeps its own text.

"No identity" is made the way a fresh account has it: an empty global config,
a system config holding only ``user.useConfigOnly`` (so git never makes up an
email from the host name), the identity variables unset. The ledgers
built by ``support.init_repo`` carry a LOCAL identity, so these tests make
their ledgers with ``self-learn init`` (or strip the local identity)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from self_learn import cli, gitops, os_fit, selfcheck
from support import failing_git_shim


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """git that reports its exit status instead of raising."""
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)

GIT_BLOCK = "Please tell me who you are"
COMMANDS = ('git config --global user.name "Your Name"',
            'git config --global user.email "you@example.com"')


@pytest.fixture
def no_identity(tmp_path, monkeypatch):
    empty_global = tmp_path / "empty-global"
    empty_global.write_text("", encoding="utf-8")
    # No name or email anywhere, and no guessing one from the host name
    # (git's `user.useConfigOnly`): a fresh account on any machine.
    system = tmp_path / "system-config"
    system.write_text("[user]\n\tuseConfigOnly = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_global))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(system))
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SELF_LEARN_HOME", str(tmp_path / "ledger"))
    return empty_global


def _set_identity(cfg: Path) -> None:
    cfg.write_text("[user]\n\tname = Test\n\temail = test@example.com\n", encoding="utf-8")


def _teach(capsys, words: str) -> tuple[int, str]:
    rc = cli.main(["teach", "--user", "--type", "behavior", "--trigger", f"When about to {words}",
                   "--instruction", f"Do {words} carefully.", "--no-push"])
    return rc, capsys.readouterr().err


def test_identity_missing_reads_what_a_commit_would(tmp_path, no_identity, monkeypatch):
    repo = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    assert gitops.identity_missing(repo) is True
    monkeypatch.setenv("GIT_AUTHOR_NAME", "A")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "a@example.com")
    assert gitops.identity_missing(repo) is True  # the committer is still unknown
    monkeypatch.setenv("GIT_COMMITTER_NAME", "A")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "a@example.com")
    assert gitops.identity_missing(repo) is False
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(var)
    git(repo, "config", "user.name", "Local")
    git(repo, "config", "user.email", "local@example.com")
    assert gitops.identity_missing(repo) is False  # the repository's own config counts
    assert gitops.identity_missing(tmp_path / "no-such-folder") is False  # unknown is not "missing"


def test_init_says_so_in_its_own_words_and_keeps_its_exit_code(tmp_path, no_identity, capsys):
    rc = cli.main(["init"])
    err = capsys.readouterr().err
    assert rc == cli.EXIT_USAGE
    assert GIT_BLOCK not in err and "fatal:" not in err
    assert err.count("Git has no name or email set") == 1
    assert "self-learn leaves that choice to you" in err
    assert all(cmd in err for cmd in COMMANDS)
    assert "run self-learn init again" in err
    home = tmp_path / "ledger"
    assert git(home, "config", "--local", "--get-regexp", "^user\\.").stdout == ""  # never set
    _set_identity(no_identity)
    assert cli.main(["init"]) == 0  # what the message says to do works
    assert git(home, "rev-parse", "--verify", "HEAD").returncode == 0


def test_a_capture_names_the_cause_and_what_commits_it(tmp_path, no_identity, capsys):
    cli.main(["init"])
    _set_identity(no_identity)
    assert cli.main(["init"]) == 0  # a ledger with history
    no_identity.write_text("", encoding="utf-8")
    capsys.readouterr()
    rc, err = _teach(capsys, "first thing")
    assert rc == 7  # EXIT_HALF_WRITTEN, as before
    assert GIT_BLOCK not in err and "fatal:" not in err
    assert "lesson NOT COMMITTED — Git has no name or email set" in err
    assert all(cmd in err for cmd in COMMANDS)
    home = tmp_path / "ledger"
    (written,) = list((home / "user" / "pending").glob("lrn-*.md"))
    assert f"The lesson is written: {written}" in err
    assert "self-learn reconcile" in err
    assert git(home, "config", "--local", "--get-regexp", "^user\\.").stdout == ""  # never set
    # the remedy the message names commits it
    _set_identity(no_identity)
    assert cli.main(["reconcile"]) == 0
    assert git(home, "ls-files", "--error-unmatch", str(written)).returncode == 0
    assert git(home, "status", "--porcelain", "--", str(written)).stdout == ""


def test_an_unrelated_commit_failure_keeps_its_own_text(tmp_path, monkeypatch, capsys):
    """Identity present, the commit refused for another reason: never
    relabelled. Positive control first: the identity really is there."""
    home = tmp_path / "ledger"
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    assert cli.main(["init"]) == 0
    assert gitops.identity_missing(home) is False
    flag = failing_git_shim(tmp_path, monkeypatch)
    flag.write_text("", encoding="utf-8")
    capsys.readouterr()
    rc, err = _teach(capsys, "another thing")
    assert rc == 7
    assert "CAPTURE NOT COMMITTED" in err and "simulated git commit failure" in err
    assert "no name or email" not in err


def test_selftest_and_doctor_name_the_cause(tmp_path, no_identity, capsys):
    cli.main(["init"])
    _set_identity(no_identity)
    cli.main(["init"])
    no_identity.write_text("", encoding="utf-8")
    home = tmp_path / "ledger"
    # nothing uncommitted yet: a WARN, never a FAIL
    verdict, detail = selfcheck._check_capture(home)
    assert verdict is selfcheck.Verdict.WARN
    assert "Git has no name or email set" in detail and COMMANDS[0] in detail
    (row,) = [r for r in os_fit.doctor_rows(home) if r[1] == "git-identity"]
    assert row[0] == "WARN" and COMMANDS[1] in row[2]
    # a stranded lesson: the existing FAIL now names its cause
    capsys.readouterr()
    _teach(capsys, "a third thing")
    verdict, detail = selfcheck._check_steward_queue(home)
    assert verdict is selfcheck.Verdict.FAIL
    assert "input is not committed" in detail and "the cause: Git has no name or email set" in detail
    # with the identity set, both read as before
    _set_identity(no_identity)
    assert selfcheck._check_capture(home)[0] is selfcheck.Verdict.PASS
    assert [r[0] for r in os_fit.doctor_rows(home) if r[1] == "git-identity"] == ["PASS"]
    assert "the cause" not in selfcheck._check_steward_queue(home)[1]
