"""The one Linux guard of the native Windows port (S-NEXT-w4-integ, fix
round 2): a command that rewrites ``hosts.yaml`` refuses, before any
write, while the registry holds a path spelled for Windows (a drive letter
and a separator, or a backslash UNC share). The registry has one
skills-root slot and no machine identity, so a Linux write could not keep a
Windows machine's entries; it used to drop a Windows skills root silently.
Reads keep their local view. A registry with no such entry is written byte
for byte as before: the guard parses the file and returns.

The Windows side (a POSIX path in a Windows registry) is
``test_windows_ledger_verbs.py::test_windows_registry_refuses_a_registry_shared_with_linux``.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from self_learn import hosts
from support import git as _git, init_repo, make_env

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the Linux side of the shared-registry guard")

def git(repo: Path, *args: str) -> str:
    return _git(repo, *args).stdout


SHARED = "a registry shared between platforms is not supported for host changes yet"

FOREIGN = {
    "a Windows skills root": ("skills_root", "skills_root: 'C:\\Users\\someone\\skills'\n"),
    "a Windows project": ("projects[1]", "  - path: 'D:/work/project'\n    mode: plain\n"),
    "a UNC project": ("projects[1]", "  - '\\\\server\\share\\project'\n"),
    "a padded Windows project": ("projects[1]", "  - '  C:\\x'\n"),
}


def _seed(env, foreign: str) -> bytes:
    if foreign.startswith("skills_root"):
        text = f"{foreign}projects:\n  - path: {env.host}\n"
    else:
        text = f"skills_root: {env.host}\nprojects:\n  - path: {env.host}\n{foreign}"
    (env.ledger / "hosts.yaml").write_text(text, encoding="utf-8")
    git(env.ledger, "add", "--", "hosts.yaml")
    git(env.ledger, "commit", "-q", "-m", "a registry shared with a Windows machine")
    return (env.ledger / "hosts.yaml").read_bytes()


@pytest.mark.parametrize("label", sorted(FOREIGN))
def test_every_registry_writer_refuses_a_registry_shared_with_windows(tmp_path, monkeypatch, label):
    where, foreign = FOREIGN[label]
    env = make_env(tmp_path)
    before = _seed(env, foreign)
    head = git(env.ledger, "rev-parse", "HEAD")
    monkeypatch.setattr(hosts.names, "user_home", lambda: tmp_path)  # register_plain_project's home check
    plain, unborn = tmp_path / "plain host", tmp_path / "unborn host"
    for folder in (plain, unborn):
        folder.mkdir()
    skills, moved = tmp_path / "skills repo", tmp_path / "moved host"
    init_repo(skills)
    init_repo(moved)
    writers = {
        "host add, plain project": lambda: hosts.host_add(env.ledger, plain, "project", mode="plain"),
        "host add --init": lambda: hosts.host_add(env.ledger, unborn, "project", init=True),
        "host add, skills root": lambda: hosts.host_add(env.ledger, skills, "skills-root"),
        "host set-mode": lambda: hosts.host_set_mode(env.ledger, env.host, "plain"),
        "host rebind": lambda: hosts.host_rebind(env.ledger, str(env.host), moved),
        "host remove": lambda: hosts.host_remove(env.ledger, env.host),
        "plain registration": lambda: hosts.register_plain_project(env.ledger, str(plain), note="x"),
    }
    problems = []
    for name, write in writers.items():
        try:
            write()
        except hosts.HostsError as exc:
            if SHARED not in str(exc) or where not in str(exc):
                problems.append(f"{name}: {exc}")
        else:
            problems.append(f"{name}: not refused")
        if (env.ledger / "hosts.yaml").read_bytes() != before or git(env.ledger, "rev-parse", "HEAD") != head:
            problems.append(f"{name}: the registry or the ledger changed")
    assert problems == []
    # Nothing was written anywhere: no marker, no initialized repo.
    for folder in (plain, unborn, moved, env.host):
        assert not (folder / hosts.MARKER_FILENAME).exists(), folder
    assert not (unborn / ".git").exists()
    assert git(env.ledger, "status", "--porcelain") == ""
    # Reads keep the local view.
    assert [Path(p).resolve() for p in hosts.load_hosts(env.ledger).projects][0] == env.host.resolve()


def test_the_guard_is_a_string_test_of_the_spelling():
    windows = ("C:\\x", "c:/x", "\\\\server\\share", "Z:\\")
    local = ("/srv/x", "~/x", "C:", "relative", "/mnt/c/Users", "C:x")
    assert [hosts._other_platform_path(v) for v in windows] == [True] * len(windows)
    assert [hosts._other_platform_path(v) for v in local] == [False] * len(local)


def _ops(env, tmp_path: Path) -> list[str]:
    """Every registry writer once, on a registry with no other-platform path;
    returns each resulting registry text with the sandbox prefix taken out."""
    plain, repo = tmp_path / "plain host", tmp_path / "git host"
    moved, skills = tmp_path / "moved host", tmp_path / "skills repo"
    plain.mkdir()
    for folder in (repo, moved, skills):
        init_repo(folder)
    seen = []

    def snap():
        seen.append((env.ledger / "hosts.yaml").read_text(encoding="utf-8").replace(str(tmp_path), "<tmp>"))

    hosts.host_add(env.ledger, plain, "project", mode="plain")
    snap()
    hosts.host_add(env.ledger, skills, "skills-root")
    snap()
    hosts.host_set_mode(env.ledger, env.host, "plain")
    snap()
    hosts.host_add(env.ledger, repo, "project")
    snap()
    hosts.host_rebind(env.ledger, str(repo), moved)
    snap()
    hosts.host_remove(env.ledger, moved)
    snap()
    hosts.host_remove(env.ledger, plain)
    snap()
    subjects = git(env.ledger, "log", "--format=%s").replace(str(tmp_path), "<tmp>")
    return [*seen, subjects]


def test_a_registry_without_other_platform_paths_never_reaches_the_refusal(tmp_path, monkeypatch):
    """The guard parses the registry and returns: every writer ends exactly
    as it does with the guard taken out, and the refusal is never reached
    (every entry it tests reads as local)."""
    tested, calls = [], []
    original, guard = hosts._other_platform_path, hosts.refuse_shared_registry

    def spy(value):
        tested.append((value, original(value)))
        return tested[-1][1]

    def counted(home):
        calls.append(home)
        return guard(home)

    monkeypatch.setattr(hosts, "_other_platform_path", spy)
    monkeypatch.setattr(hosts, "refuse_shared_registry", counted)
    guarded = _ops(make_env(tmp_path / "a"), tmp_path / "a")
    assert tested and all(result is False for _value, result in tested), tested  # positive control: it ran
    assert len(calls) == 2 * 7, calls  # each of the 7 writes: at its entry and again under its lock
    monkeypatch.setattr(hosts, "refuse_shared_registry", lambda home: None)
    bare = _ops(make_env(tmp_path / "b"), tmp_path / "b")
    assert guarded == bare


@pytest.mark.parametrize("writer", ["host add", "host set-mode", "host rebind", "host remove"])
def test_an_entry_from_another_platform_written_meanwhile_is_refused_under_the_lock(tmp_path, monkeypatch, writer):
    """The guard runs again under the ledger lock: a Windows entry another
    process wrote after the writer's first check is refused before the
    writer's first write under the lock (no intent, no registry write, no
    commit), and the registry keeps it."""
    env = make_env(tmp_path)
    new, moved = tmp_path / "new host", tmp_path / "moved host"
    init_repo(new)
    init_repo(moved)
    hosts.host_add(env.ledger, new, "project")
    foreign = "C:\\elsewhere\\project"
    real_lock = hosts.intents.ledger_write

    def lock_after_a_foreign_write(home, *args, **kwargs):
        registry = hosts.hosts_path(home)
        data = hosts._yaml().load(registry.read_text(encoding="utf-8"))
        data["projects"].append(foreign)
        stream = io.StringIO()
        hosts._yaml().dump(data, stream)
        registry.write_text(stream.getvalue(), encoding="utf-8")
        return real_lock(home, *args, **kwargs)

    plain = tmp_path / "plain host"
    plain.mkdir()
    writers = {
        "host add": lambda: hosts.host_add(env.ledger, plain, "project", mode="plain"),
        "host set-mode": lambda: hosts.host_set_mode(env.ledger, new, "plain"),
        "host rebind": lambda: hosts.host_rebind(env.ledger, str(new), moved),
        "host remove": lambda: hosts.host_remove(env.ledger, new),
    }
    head = git(env.ledger, "rev-parse", "HEAD")
    monkeypatch.setattr(hosts.intents, "ledger_write", lock_after_a_foreign_write)
    with pytest.raises(hosts.HostsError, match="a registry shared between platforms"):
        writers[writer]()
    text = (env.ledger / "hosts.yaml").read_text(encoding="utf-8")
    listed = [e.get("path") if isinstance(e, dict) else e for e in hosts._yaml().load(text)["projects"]]
    assert foreign in listed and str(new) in listed, listed
    assert git(env.ledger, "rev-parse", "HEAD") == head
    # (add and set-mode write a plain host's marker before they take the lock,
    # an inherited order; the entry check refuses before it when the foreign
    # entry is already there, the case the writer test above covers)
    journal = hosts.intents.intents_dir(env.ledger)
    assert not journal.is_dir() or not list(journal.glob("*.json"))  # no intent was begun


def test_the_host_policy_is_refused_on_a_registry_shared_with_windows(tmp_path, monkeypatch):
    """`apply_policy` (the serve daemon's daily step) reaches the registry
    through `_host_set_mode`, so it is refused like `host set-mode`."""
    env = make_env(tmp_path)
    before = _seed(env, FOREIGN["a Windows project"][1])
    head = git(env.ledger, "rev-parse", "HEAD")
    change = hosts.PolicyChange("project", env.host.resolve(), "git", "plain")
    monkeypatch.setattr(hosts, "policy_changes", lambda registry: [change])
    result = hosts.apply_policy(env.ledger)
    assert result.changed == [] and len(result.failed) == 1, result
    assert SHARED in result.failed[0] and "projects[1]" in result.failed[0], result
    assert (env.ledger / "hosts.yaml").read_bytes() == before
    assert git(env.ledger, "rev-parse", "HEAD") == head
    assert not (env.host / hosts.MARKER_FILENAME).exists()
