"""Skill scripts on Windows (S-261): they are held and listed there, and never
run, reviewed or activated, each with one plain reason. Nothing on Windows can
keep a script off the network and away from the person's files without an
administrator's setup. The same refusals are checked on Linux with a stand-in
platform in ``test_skill_scripts.py``.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

import test_skill_write as sk1
from self_learn import cli, skill_scripts as scripts, skill_writer
from self_learn.invocation_sdk import backend as sdk
from self_learn.primitives import capabilities, links
from support import git

windows = pytest.mark.skipif(os.name != "nt", reason="Windows skill script contract")

SH = "#!/usr/bin/env bash\n"
COUNT_SH = SH + 'echo "$#"\n'
USAGE = "Run with a local input path to count."
REFUSED = "helper scripts do not run on Windows"


def no_review(monkeypatch):
    """A review is a paid model call: on Windows none may start."""
    def run(self, spec):
        raise AssertionError("a review session was started")

    monkeypatch.setattr(sdk.SdkBackend, "text_session", run)


def _open_gate(monkeypatch):
    # The integration stage switched ledger and canon on. ``skill script
    # review`` is a model call, refused while ``sdk`` is off; these tests want
    # its own refusal, so they open that switch themselves
    # (test_windows_production_defaults_refuse_review keeps it closed).
    monkeypatch.setitem(capabilities.AVAILABLE, "ledger", True)
    monkeypatch.setitem(capabilities.AVAILABLE, "canon", True)
    monkeypatch.setitem(capabilities.AVAILABLE, "sdk", True)


def _make_env(tmp_path, monkeypatch):
    _open_gate(monkeypatch)
    env = sk1.Env(tmp_path, monkeypatch)
    result = skill_writer.write(env.home, sk1.NAME, sk1.draft(), case=None, by="human", no_push=True)
    assert result.ok, result
    no_review(monkeypatch)
    return env


@pytest.fixture
def env(tmp_path, monkeypatch):
    return _make_env(tmp_path, monkeypatch)


def main(capsys, *argv):
    capsys.readouterr()
    code = cli.main(["skill", "script", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def draft(env, capsys, tmp_path, name, data: bytes) -> str:
    source = tmp_path / (name + ".src")
    source.write_bytes(data)
    code, out, err = main(capsys, "draft", sk1.NAME, "--file", str(source), "--name", name,
                          "--usage", USAGE, "--note", "repeatable count")
    assert code == 0, err
    return json.loads(out)["id"]


def test_windows_refuses_to_run_review_or_activate(env, capsys, tmp_path, monkeypatch):
    if os.name != "nt":
        from types import SimpleNamespace
        from self_learn import os_fit

        monkeypatch.setattr(os_fit, "sys", SimpleNamespace(platform="win32"))
    ident = draft(env, capsys, tmp_path, "count-sh", COUNT_SH.encode())
    before = env.skill_md().read_bytes(), git(env.root, "rev-parse", "HEAD").stdout
    code, out, err = main(capsys, "run", sk1.NAME + "/count-sh")
    assert (code, out) == (125, "") and REFUSED in err and "WSL2" in err
    code, out, err = main(capsys, "review", ident, "--note", "review")
    assert (code, out) == (1, "") and REFUSED in err
    code, out, err = main(capsys, "activate", ident)
    assert (code, err) == (1, ""), out
    result = json.loads(out)
    assert (result["id"], result["state"]) == (ident, "drafted")
    assert result["activation_error"] == "activation requires an approved version"
    code, out, err = main(capsys, "list")
    row, = json.loads(out)
    assert code == 0 and row["review"] is None and REFUSED in row["cannot_run_here"]
    said, = scripts.review_pending(env.home, "r1")
    assert REFUSED in said
    assert before == (env.skill_md().read_bytes(), git(env.root, "rev-parse", "HEAD").stdout)


@windows
def test_windows_show_reads_exact_bytes_from_a_checked_path(env, capsys, tmp_path):
    text = (SH + "echo 'café'\n").replace("\n", "\r\n")
    ident = draft(env, capsys, tmp_path, "cafe-sh", text.encode())
    code, out, err = main(capsys, "show", ident)
    assert code == 0 and json.loads(out)["script"] == text, err
    row = scripts.get(env.home, ident)
    version = scripts._held(env.home, row).parent
    moved = tmp_path / "held-elsewhere"
    shutil.copytree(version, moved)
    shutil.rmtree(version)
    links.create(version, moved, directory=True)
    code, out, err = main(capsys, "show", ident)
    assert code == 1 and "refuses symlink paths" in err


@windows
def test_windows_device_names_are_refused(env, capsys, tmp_path):
    source = tmp_path / "count.src"
    source.write_bytes(COUNT_SH.encode())
    code, out, err = main(capsys, "draft", sk1.NAME, "--file", str(source), "--name", "con",
                          "--usage", USAGE, "--note", "device")
    assert code == 1 and "reserved Windows device name" in err
    assert not (env.home / "skill-scripts").exists()


@windows
def test_windows_production_defaults_refuse_review(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SELF_LEARN_HOME", str(tmp_path / "home"))
    # S-192 switched sdk on: the production table releases review
    # (its model call is the sdk capability's); with sdk off it is refused.
    assert all(capabilities.AVAILABLE[c] for c in ("ledger", "canon", "sdk"))
    assert capabilities.refused(cli._build_parser().parse_args(
        ["skill", "script", "review", "x", "--note", "n"]), cli._build_parser()) is None
    monkeypatch.setitem(capabilities.AVAILABLE, "sdk", False)
    code, out, err = main(capsys, "review", "x", "--note", "n")
    assert (code, out, err) == (1, "", "self-learn skill: unavailable in Windows capture mode\n")
    monkeypatch.setitem(capabilities.AVAILABLE, "sdk", True)
    # run is released with the integration stage; with ledger off it is refused.
    assert capabilities.refused(cli._build_parser().parse_args(
        ["skill", "script", "run", sk1.NAME + "/count-sh"]), cli._build_parser()) is None
    monkeypatch.setitem(capabilities.AVAILABLE, "ledger", False)
    code, out, err = main(capsys, "run", sk1.NAME + "/count-sh")
    assert (code, out, err) == (1, "", "self-learn skill: unavailable in Windows capture mode\n")


@windows
def test_windows_git_bash_discovery(tmp_path, monkeypatch):
    def layout(top: Path, git_name: str, bash: str | None) -> Path:
        (top / git_name).parent.mkdir(parents=True, exist_ok=True)
        (top / git_name).write_bytes(b"")
        if bash:
            (top / bash).parent.mkdir(parents=True, exist_ok=True)
            (top / bash).write_bytes(b"")
        return (top / git_name).parent

    def found(*entries: Path) -> Path | None:
        monkeypatch.setenv("PATH", os.pathsep.join(map(str, entries)))
        return scripts._git_bash()

    for top, git_name, bash in [("Git", "cmd/git.exe", "bin/bash.exe"), ("Bin", "bin/git.exe", "bin/bash.exe"),
                                ("Mingw", "mingw64/bin/git.exe", "usr/bin/bash.exe")]:
        assert found(layout(tmp_path / top, git_name, bash)) == Path(os.path.realpath(tmp_path / top / bash)), top
    assert found(layout(tmp_path / "MinGit", "cmd/git.exe", None)) is None
    # A .cmd shim first on PATH is no Git, even with a real one later.
    assert found(layout(tmp_path / "Shim", "cmd/git.cmd", "bin/bash.exe"), tmp_path / "Git" / "cmd") is None
    # git.exe's real path names the installation.
    (tmp_path / "Link" / "cmd").mkdir(parents=True)
    os.symlink(tmp_path / "Git" / "cmd" / "git.exe", tmp_path / "Link" / "cmd" / "git.exe")
    assert found(tmp_path / "Link" / "cmd") == Path(os.path.realpath(tmp_path / "Git" / "bin" / "bash.exe"))
    # bash.exe must resolve inside the installation.
    outside = tmp_path / "Outside"
    outside.mkdir()
    (outside / "bash.exe").write_bytes(b"")
    layout(tmp_path / "Jx", "cmd/git.exe", None)
    links.create(tmp_path / "Jx" / "bin", outside, directory=True)
    assert found(tmp_path / "Jx" / "cmd") is None
    # The real system directories are refused by identity, not spelling.
    system = tmp_path / "System"
    monkeypatch.setattr(scripts, "_system_dirs", lambda: [os.path.realpath(system)])
    layout(system / "Git", "cmd/git.exe", "bin/bash.exe")
    links.create(tmp_path / "Alias", system, directory=True)
    assert found(tmp_path / "Alias" / "Git" / "cmd") is None
    monkeypatch.undo()
    # The current folder is never searched, even when it holds a Git layout.
    here = layout(tmp_path / "Here", "cmd/git.exe", "bin/bash.exe")
    monkeypatch.chdir(here)
    assert found(Path("."), here, tmp_path / "MinGit" / "cmd") is None
