"""S-89 still retires the lesson. Daily maintenance alone removes empty marker lines."""

from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import replace

import pytest

from self_learn import compiled, gitops, hosts, maintenance, notices, selfcheck, verbs
from self_learn.compilers import BEGIN_MARKER, END_MARKER
from self_learn.hosts import host_slug
from self_learn.primitives import fsops
from support import commit_all, git, init_repo, make_env
from test_tracked_target_guard import _head, _lesson, _plain_repo_host, _status

RID = "lrn-9b000001"
REGION = f"{BEGIN_MARKER}\n{END_MARKER}\n"


@pytest.fixture(autouse=True)
def redirect(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


def _place(home, tmp_path, *, name="plain-host", rid="lrn-9b000001", legacy=True):
    host = _plain_repo_host(home, tmp_path, name=name, track_claude_md=False)
    _lesson(home, host, rid)
    verbs.route(home, rid, dest="claude-md", no_push=True)
    if legacy:  # today an untracked file still keeps its empty pair
        verbs.retire(home, rid, covered_by="skill-md:canon", no_push=True)
        assert REGION in (host / "CLAUDE.md").read_text(encoding="utf-8")
    git(host, "add", "-f", "CLAUDE.md")
    git(host, "commit", "-q", "-m", "track it")
    return host


def _receipt(home, host):
    return compiled.compiled_record_path(home, host_slug(home, host, scope_kind="project"))


def _record_pair(home, host, target):
    pair = REGION.rstrip().encode()
    compiled.write_entry(
        home, host_slug(home, host), compiled.region_key(host, target),
        region="managed", sha256=compiled.sha256_hex(pair), based_on_sha256=None,
        nbytes=len(pair), by=f"retire {RID}", host=str(host), mode="plain",
    )
    commit_all(home, "compile receipt for the real file")


def _night(home, tmp_path, day=0):
    return maintenance.run(home, tmp_path / "cache", now=time.time() + day * 86400)


def _drift(home):
    return selfcheck._check_drift(home)[1]


def _retire(home):
    return verbs.retire(home, RID, covered_by="skill-md:canon", no_push=True)


def _linked_host(home, tmp_path, *, legacy):
    host = _plain_repo_host(home, tmp_path, track_claude_md=False)
    target = host / "CLAUDE.md"
    real = target.rename(host / "AGENTS.md")
    target.symlink_to(real.name)
    _lesson(home, host, RID)
    verbs.route(home, RID, dest="claude-md", no_push=True)
    assert RID in real.read_text()
    if legacy:
        _retire(home)
    git(host, "add", "-f", "AGENTS.md", "CLAUDE.md")
    git(host, "commit", "-qm", "track the link and its file")
    assert "  AGENTS.md:" in _receipt(home, host).read_text()
    return target, real


def test_master_linked_last_lesson(tmp_path):
    home = make_env(tmp_path).ledger
    target, real = _linked_host(home, tmp_path, legacy=False)
    head = _head(real.parent)
    _retire(home)
    assert target.is_symlink() and RID not in real.read_text()
    assert _head(real.parent) == head and _status(real.parent) == " M AGENTS.md\n"


def test_master_mixed_registration_still_repairs_live_project(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path, track_claude_md=False)
    hosts.save_hosts(home, replace(hosts.load_hosts(home), skills_root=host, skills_root_mode="git"))
    target = host / "CLAUDE.md"
    _lesson(home, host, RID)
    verbs.route(home, RID, dest="claude-md", no_push=True)
    second = _lesson(home, host, "lrn-9b000002")
    with monkeypatch.context() as patch:
        patch.setattr(verbs, "_apply_target", _refuse_write)
        verbs.route(home, second, dest="claude-md", no_push=True)
    assert RID in target.read_text() and second not in target.read_text()
    verbs.recompile(home, no_push=True)
    assert second in target.read_text()
    assert "different modes" not in _drift(home)
    assert str(target) not in _night(home, tmp_path).refused


def _refuse_write(*args, **kwargs):
    raise OSError("refused swap")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic exchange")
@pytest.mark.parametrize("when", ["entry", "staged"])
def test_pre_swap_checks_stop_before_staging_or_exchange(tmp_path, monkeypatch, when):
    from self_learn.primitives import _fsops_posix

    target = tmp_path / "CLAUDE.md"
    target.write_bytes(REGION.encode())
    expected = fsops.FileVersion.read(target)
    save = b"editor save\n" + expected.data
    if when == "entry":
        target.write_bytes(save)
        monkeypatch.setattr(fsops, "_temp_path", lambda *a: pytest.fail("started staging"))
    else:
        sync = _fsops_posix.os.fsync

        def race(fd):
            target.write_bytes(save)
            sync(fd)

        monkeypatch.setattr(_fsops_posix.os, "fsync", race)
    monkeypatch.setattr(_fsops_posix, "_exchange", lambda *a: pytest.fail("attempted exchange"))
    with pytest.raises(OSError, match="changed before"):
        fsops.atomic_write(target, b"", expected=expected)
    assert target.read_bytes() == save


def _ledger(home):
    return _head(home), _status(home), {p.name: p.read_bytes() for p in (home / "compiled").glob("*.yaml")}


def test_master_retirement_ledger_and_file(tmp_path):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    before = target.read_bytes()
    old = compiled.region_bytes(before.decode(), "managed")
    assert RID.encode() in old
    parent = _head(home)
    result = _retire(home)
    assert target.read_bytes() == b"".join(line for line in before.splitlines(True) if RID.encode() not in line)
    assert _status(host) == " M CLAUDE.md\n"
    assert _head(home) == result.commit_sha
    assert git(home, "rev-parse", "HEAD^").stdout.strip() == parent
    pair = REGION.rstrip().encode()
    entry = compiled.load_record(home, _receipt(home, host).stem)["targets"]["CLAUDE.md"]
    assert entry == {
        "region": "managed", "sha256": compiled.sha256_hex(pair),
        "based_on_sha256": compiled.sha256_hex(old), "bytes": len(pair),
        "by": f"retire {RID}", "at": entry["at"],
    }
    assert _status(home) == ""


@pytest.mark.parametrize("case", ["linked-folder", "edited", "interrupted"])
def test_master_retirement_still_handles(tmp_path, monkeypatch, case):
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path, track_claude_md=False)
    target = host / "CLAUDE.md"
    dest = "claude-md"
    if case == "linked-folder":
        (host / "real").mkdir()
        (host / ".claude").symlink_to("real", target_is_directory=True)
        target = host / "real/rules/topic.md"
        dest = "claude-md:rules:topic"
    _lesson(home, host, RID)
    verbs.route(home, RID, dest=dest, no_push=True)
    second = "lrn-9b000002"
    if case == "interrupted":
        _lesson(home, host, second)
        verbs.route(home, second, dest=dest, no_push=True)
    if case == "edited":
        target.write_bytes(target.read_bytes().replace(b"\n- ", b"\n* "))
        assert b"\n* " in target.read_bytes()
        verbs.recompile(home, adopt=[target], no_push=True)
    git(host, "add", "-f", target.relative_to(host).as_posix())
    git(host, "commit", "-qm", "track the file")
    if case == "interrupted":
        with monkeypatch.context() as patch:
            patch.setattr(verbs, "_apply_target", _refuse_write)
            verbs.retire(home, second, covered_by="skill-md:canon", no_push=True)
        assert second in target.read_text()
    assert RID in target.read_text()
    _retire(home)
    assert REGION in target.read_text() and RID not in target.read_text() and second not in target.read_text()


def test_only_the_night_removes_the_pair(tmp_path, capsys):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    _retire(home)
    assert REGION in target.read_text()
    assert str(target) in _drift(home) and "by hand" not in _drift(home)
    before = _ledger(home)
    verbs.recompile(home, no_push=True)
    assert REGION in target.read_text()
    capsys.readouterr()
    _night(home, tmp_path)
    assert BEGIN_MARKER not in target.read_text()
    assert str(target) in capsys.readouterr().err
    assert _ledger(home) == before
    assert selfcheck._check_markers(selfcheck._section_targets(home))[0] == selfcheck.Verdict.PASS


@pytest.mark.parametrize("case", ["discard", "branch", "untrack", "delete", "no-receipt", "broken-receipt"])
def test_each_night_uses_the_current_checkout(tmp_path, case):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    pair = target.read_bytes()
    after = pair.replace(REGION.encode(), b"")
    assert after != pair
    if case == "branch":
        git(host, "switch", "-qc", "other")
        target.write_bytes(after)
        commit_all(host, "no markers here")
    elif case == "untrack":
        git(host, "rm", "--cached", "CLAUDE.md")
        git(host, "commit", "-qm", "untrack")
    elif case == "delete":
        git(host, "rm", "CLAUDE.md")
        git(host, "commit", "-qm", "gone")
    elif case == "no-receipt":
        _receipt(home, host).unlink()
        commit_all(home, "no compile record")
    elif case == "broken-receipt":
        _receipt(home, host).write_text("targets: [")
    ledger = _ledger(home)
    _night(home, tmp_path)
    if case == "delete":
        assert not target.exists()
    elif case in ("untrack", "no-receipt", "broken-receipt"):
        assert target.read_bytes() == pair
        if case != "untrack":
            assert str(target) in _drift(home) and "receipt" in _drift(home)
    else:
        assert target.read_bytes() == after
    if case == "branch":
        git(host, "switch", "-q", "main")
    elif case == "discard":
        target.write_bytes(pair)
    if case in ("branch", "discard"):
        assert target.read_bytes() == pair and str(target) in _drift(home)
        _night(home, tmp_path, 1)
        assert target.read_bytes() == after
    assert _ledger(home) == ledger
    assert not notices.visible(home, host)


@pytest.mark.parametrize("layout", ["only", "middle", "mixed", "crlf", "eof"])
def test_only_two_lines_leave(tmp_path, layout):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    prefix = b"" if layout == "only" else b"mine\r\n \t\n"
    suffix = b"" if layout in ("only", "eof") else b"\n\nafter\r\n"
    inside = b" \t\n\r\n" if layout == "mixed" else b""
    end = b"" if layout == "eof" else b"\n"
    before = prefix + BEGIN_MARKER.encode() + b"\n" + inside + END_MARKER.encode() + end + suffix
    after = prefix + inside + suffix
    if layout == "crlf":
        before, after = (b"\r\n".join(data.splitlines()) + b"\r\n" for data in (before, after))
    target.write_bytes(before)
    head = _head(host)
    ledger = _ledger(home)
    assert "daily maintenance" in _drift(home)
    _night(home, tmp_path)
    assert target.read_bytes() == after
    assert _status(host) == " M CLAUDE.md\n" and _head(host) == head
    assert _ledger(home) == ledger
    assert "uncommitted" in _drift(home)
    assert not notices.visible(home, host)
    git(host, "commit", "-qm", "reviewed", "--", "CLAUDE.md")
    assert str(target) not in _drift(home)


@pytest.mark.parametrize("broken", [
    REGION * 2, BEGIN_MARKER + "\n", END_MARKER + "\n" + BEGIN_MARKER + "\n",
    " " + REGION, REGION.replace("\n", "  \n", 1), REGION.rstrip() + " \n", REGION.replace("\n", "\nx\n", 1),
    REGION.replace("\n", "\n\u00a0\n", 1), REGION.replace("begin", "start"),
    REGION.replace("\n", "\n\v\n", 1), REGION.replace("\n", "\n\r", 1),
    REGION + END_MARKER, BEGIN_MARKER + "\n" + REGION,
])
def test_refusal_names_the_file_and_does_not_block_a_neighbor(tmp_path, broken, capsys):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    bad = host / "CLAUDE.md"
    bad.write_bytes(broken.encode())
    good = host / "CLAUDE.local.md"
    good.write_text(REGION)
    git(host, "add", "-f", good.name)
    git(host, "commit", "-qm", "track both")
    _record_pair(home, host, good)
    before = _ledger(home)
    _night(home, tmp_path)
    assert str(bad) in capsys.readouterr().err
    assert str(bad) in _drift(home) and "left" in _drift(home)
    assert bad.read_bytes() == broken.encode() and good.read_bytes() == b""
    assert before == _ledger(home)


@pytest.mark.parametrize("case", ["project", "root", "shared", "local", "git", "neither", "topic", "skill"])
def test_registration_controls_the_actual_destination(tmp_path, case):
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path)
    registry = hosts.load_hosts(home)
    target = host / "CLAUDE.md"
    if case in ("shared", "local"):
        registry = replace(registry, skills_root=host, skills_root_mode="git")
        if case == "local":
            target = host / "CLAUDE.local.md"
    if case in ("root", "skill", "neither"):
        registry = replace(registry, projects=(), project_modes={},
                           skills_root=host if case != "neither" else None, skills_root_mode="plain")
        if case == "skill":
            target = host / "plugins/example/skills/test/SKILL.md"
    if case == "topic":
        target = host / ".claude/rules/build.md"
    if case == "git":
        registry = replace(registry, project_modes={})
    hosts.save_hosts(home, registry)
    if _status(home):
        commit_all(home, "registration " + case)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(REGION)
    git(host, "add", "-f", target.relative_to(host).as_posix())
    git(host, "commit", "-qm", "track markers")
    _record_pair(home, host, target)
    before = _ledger(home)
    _night(home, tmp_path)
    if case in ("git", "neither", "shared"):
        assert target.read_text() == REGION and _status(host) == ""
        if case == "shared":
            assert str(target) in _drift(home) and "different modes" in _drift(home)
    else:
        assert target.read_bytes() == b""
    assert before == _ledger(home)


@pytest.mark.parametrize("case", ["missing-marker", "linked-marker", "nested", "outside", "outside-folder",
                                  "inside-folder", "inside-file", "live"])
def test_host_and_live_guards(tmp_path, case):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=case != "live")
    target = host / "CLAUDE.md"
    target.write_text(REGION)
    real = target
    if case.endswith("folder") or case == "nested":
        target = host / ".claude/rules/topic.md"
        target.parent.parent.mkdir(exist_ok=True)
        if case == "nested":
            init_repo(target.parent)
        else:
            other = host / "real" if case == "inside-folder" else tmp_path / "other"
            other.mkdir()
            target.parent.symlink_to(other, target_is_directory=True)
        real = target.resolve()
        real.write_text(REGION)
        if case == "inside-folder":
            git(host, "add", "-f", "real/topic.md")
            git(host, "commit", "-qm", "track linked rules")
        elif case == "nested":
            commit_all(real.parent, "nested")
    elif case in ("missing-marker", "linked-marker"):
        marker = host / ".self-learn-host"
        marker.unlink()
        if case == "linked-marker":
            marker.symlink_to(target)
    elif case in ("outside", "inside-file"):
        real = target.rename(host / "AGENTS.md" if case == "inside-file" else tmp_path / "AGENTS.md")
        target.symlink_to(real)
        if case == "inside-file":
            commit_all(host, "link inside")
    if case in ("inside-file", "inside-folder", "nested"):
        _record_pair(home, host, real)
    before = _ledger(home)
    assert real.read_text() == REGION
    _night(home, tmp_path)
    if case.startswith("inside"):
        assert real.read_bytes() == b"" and target.resolve() == real
    else:
        assert real.read_text() == REGION
        assert str(target) in _drift(home), _drift(home)
    assert before == _ledger(home)


@pytest.mark.parametrize("when", ["snapshot", "write", "after", "restored", "retarget"])
def test_save_during_cleanup_wins(tmp_path, monkeypatch, when, capsys):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    before = target.read_bytes()
    saved = before if when == "restored" else b"new paragraph\n" + before
    real = target
    if when == "retarget":
        real = target.rename(host / "AGENTS.md")
        target.symlink_to(real)
        commit_all(host, "link to AGENTS.md")
        _record_pair(home, host, real)
    ledger = _ledger(home)
    obj, name = {
        "snapshot": (verbs, "_snapshot_tracked_removals"),
        "retarget": (verbs, "_snapshot_tracked_removals"),
        "write": (fsops, "atomic_write"),
        "after": (verbs, "_settle_tracked_removals"),
        "restored": (verbs, "_settle_tracked_removals"),
    }[when]
    original = getattr(obj, name)
    fired = []

    def save(*args, **kwargs):
        if not fired and (when != "write" or args[0] == target):
            fired.append(True)
            if when == "retarget":
                target.unlink()
                target.write_bytes(saved)
            else:
                target.write_bytes(saved)
        return original(*args, **kwargs)

    monkeypatch.setattr(obj, name, save)
    _night(home, tmp_path)
    assert fired and target.read_bytes() == saved
    if when in ("after", "restored"):
        journal = capsys.readouterr().err
        assert str(target) in journal and "changed" in journal
        assert "put back" not in journal
    if when == "retarget":
        assert real.read_bytes() == before
    assert _ledger(home) == ledger


@pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic exchange")
@pytest.mark.parametrize("cut", ["before", "staged", "swapped", "after"])
def test_crash_has_no_ledger_step_to_recover(tmp_path, monkeypatch, cut):
    from self_learn.primitives import _fsops_posix

    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    before = target.read_bytes()
    after = before.replace(REGION.encode(), b"")
    assert after != before
    ledger = _ledger(home)
    write = fsops.atomic_write
    exchange = _fsops_posix._exchange

    def crash_at_write(path, data, **kwargs):
        if path == target and cut == "before":
            raise SystemExit(cut)
        write(path, data, **kwargs)
        if path == target and cut == "after":
            raise SystemExit(cut)

    def crash_at_swap(*args):
        if cut == "staged":
            raise SystemExit(cut)
        exchange(*args)
        if cut == "swapped":
            raise SystemExit(cut)

    with monkeypatch.context() as patch:
        patch.setattr(fsops, "atomic_write", crash_at_write)
        patch.setattr(_fsops_posix, "_exchange", crash_at_swap)
        with pytest.raises(SystemExit, match=cut):
            _night(home, tmp_path)
    assert target.read_bytes() == (before if cut in ("before", "staged") else after)
    assert _ledger(home) == ledger
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "new-cache"))
    assert str(target) in _drift(home)
    _night(home, tmp_path, 1)
    assert target.read_bytes() == after and _ledger(home) == ledger
    assert "uncommitted" in _drift(home) and str(target) in _drift(home)


@pytest.mark.parametrize("case", ["live", "tracked", "plain", "absent", "removed"])
def test_marker_exemption_requires_all_four_conditions(tmp_path, case):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=case != "live")
    target = host / "CLAUDE.md"
    assert target in selfcheck._section_targets(home)
    if case == "tracked":
        git(host, "rm", "--cached", "CLAUDE.md")
        git(host, "commit", "-qm", "untrack")
    if case == "plain":
        hosts.save_hosts(home, replace(hosts.load_hosts(home), project_modes={}))
        commit_all(home, "now a git host")
        assert hosts.host_mode(home, host, registration="project") == "git"
    target.write_text(BEGIN_MARKER if case == "absent" else "no markers\n")
    targets = selfcheck._section_targets(home)
    verdict, reason = selfcheck._check_markers(targets)
    if case == "removed":
        assert verdict == selfcheck.Verdict.PASS and target not in targets
    else:
        assert target in targets and verdict == selfcheck.Verdict.FAIL and str(target) in reason


@pytest.mark.parametrize("change", ["non-utf8", "invalid-topic", "extra-line", "foreign-key"])
def test_only_managed_files_and_only_deletions(tmp_path, monkeypatch, change):
    from self_learn import empty_markers

    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    if change == "invalid-topic":
        target = host / ".claude/rules/Not a topic.md"
        target.parent.mkdir(parents=True)
        target.write_text(REGION)
        git(host, "add", "-f", ".claude/rules/Not a topic.md")
        git(host, "commit", "-qm", "not a managed topic")
        _record_pair(home, host, target)
    elif change == "non-utf8":
        target.write_bytes(b"\xff\n" + target.read_bytes())
    elif change == "extra-line":
        monkeypatch.setattr(empty_markers, "_without_pair", lambda _data: b"new line\n")
    else:
        target = tmp_path / "outside/CLAUDE.md"
        init_repo(target.parent)
        target.write_text(REGION)
        commit_all(target.parent, "other repo")
        receipt = _receipt(home, host)
        receipt.write_text(receipt.read_text().replace("  CLAUDE.md:", f"  {target}:"))
        commit_all(home, "receipt names another repo")
    before = target.read_bytes()
    assert REGION.encode() in before
    _night(home, tmp_path)
    assert target.read_bytes() == before


@pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic exchange")
@pytest.mark.parametrize("when", ["before", "after", "refused"])
def test_a_save_at_the_exchange_survives(tmp_path, monkeypatch, when, capsys):
    from self_learn.primitives import _fsops_posix

    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    before = target.read_bytes()
    saved = b"new paragraph\n" + before
    exchange = _fsops_posix._exchange
    calls = []

    def save(*args):
        if when == "refused":
            raise OSError("swap refused")
        if when == "before" and not calls:
            target.write_bytes(saved)
        calls.append(True)
        exchange(*args)
        if when == "after":
            target.write_bytes(saved)

    with monkeypatch.context() as patch:
        patch.setattr(_fsops_posix, "_exchange", save)
        _night(home, tmp_path)
    error = capsys.readouterr().err
    assert str(target) in error and "left" in error
    if when == "after":
        assert "changed after the write" in error
    assert target.read_bytes() == (before if when == "refused" else saved)
    _night(home, tmp_path, 1)
    assert target.read_bytes() == (before if when == "refused" else saved).replace(REGION.encode(), b"")


def test_link_outside_the_host_even_in_the_same_repo(tmp_path):
    home = make_env(tmp_path).ledger
    repo = tmp_path / "parent"
    init_repo(repo)
    host = repo / "registered"
    host.mkdir()
    victim = repo / "sibling.md"
    victim.write_text(REGION)
    target = host / "CLAUDE.md"
    target.symlink_to(victim)
    commit_all(repo, "same git tree")
    hosts.host_add(home, host, "project", mode="plain")
    _night(home, tmp_path)
    assert victim.read_text() == REGION
    assert str(target) in _drift(home) and "outside" in _drift(home)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic exchange")
def test_two_saves_around_exchange_keep_both_versions(tmp_path, monkeypatch):
    from self_learn.primitives import _fsops_posix

    target = tmp_path / "CLAUDE.md"
    target.write_bytes(REGION.encode())
    expected = fsops.FileVersion.read(target)
    exchange = _fsops_posix._exchange

    calls = []

    def save(*args):
        assert not calls, "never swap over the second save"
        calls.append(True)
        target.write_bytes(b"first save")
        exchange(*args)
        target.write_bytes(b"second save")

    monkeypatch.setattr(_fsops_posix, "_exchange", save)
    with pytest.raises(OSError, match="displaced file kept"):
        fsops.atomic_write(target, b"", expected=expected)
    assert target.read_bytes() == b"second save"
    assert any(file.read_bytes() == b"first save" for file in tmp_path.iterdir() if file.is_file())


def test_only_nightly_holds_both_locks_and_writes(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    locks = {str(gitops.commit_lock_path(home)), str(gitops.host_lock_path(host, "plain"))}
    calls = []
    write = fsops.atomic_write

    def spy(path, data, **kwargs):
        if path == target:
            calls.append(locks.issubset(gitops._held_locks))
            assert kwargs["expected"].data == target.read_bytes()
        return write(path, data, **kwargs)

    monkeypatch.setattr(fsops, "atomic_write", spy)
    assert str(target) in _drift(home)
    assert not calls and REGION in target.read_text()
    _night(home, tmp_path)
    assert calls == [True] and REGION not in target.read_text()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic exchange")
@pytest.mark.parametrize("change", ["directory", "temp-directory", "temp-data"])
def test_replacement_checks_the_directory_and_staged_file(tmp_path, monkeypatch, change):
    from self_learn.primitives import _fsops_posix

    target = tmp_path / "CLAUDE.md"
    target.write_bytes(REGION.encode())
    expected = fsops.FileVersion.read(target)
    if change == "directory":
        other = tmp_path / "other"
        other.mkdir()
        directory = _fsops_posix._Directory
        monkeypatch.setattr(_fsops_posix, "_Directory", lambda _: directory(other))
        monkeypatch.setattr(fsops, "_temp_path", lambda *_: pytest.fail("wrong directory"))
    else:
        read = fsops.FileVersion.read

        def changed(path):
            version = read(path)
            if path == target:
                return version
            if change == "temp-data":
                return replace(version, data=b"changed")
            return replace(version, parent=(0, 0))

        monkeypatch.setattr(fsops.FileVersion, "read", staticmethod(changed))
    monkeypatch.setattr(_fsops_posix, "_exchange", lambda *a: pytest.fail("attempted exchange"))
    with pytest.raises(OSError, match="changed before"):
        fsops.atomic_write(target, b"", expected=expected)
    assert target.read_bytes() == expected.data


@pytest.mark.parametrize("kind", ["project", "rules", "skill", "pointer", "wrong-file", "wrong-host", "untagged", "damaged"])
def test_a_persons_marker_example_needs_a_managed_receipt(tmp_path, kind):
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path)
    target = host / "CLAUDE.md"
    if kind == "rules":
        target = host / ".claude/rules/example.md"
    elif kind == "skill":
        hosts.save_hosts(home, replace(hosts.load_hosts(home), skills_root=host, skills_root_mode="plain"))
        commit_all(home, "plain skills root")
        target = host / "plugins/example/skills/example/SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    example = "Example\n```md\n" + REGION + "```\n"
    target.write_text(example)
    git(host, "add", "-f", target.relative_to(host).as_posix())
    git(host, "commit", "-qm", "example in documentation")
    if kind == "wrong-file":
        _record_pair(home, host, host / "CLAUDE.local.md")
    elif kind in ("pointer", "wrong-host", "untagged", "damaged"):
        _record_pair(home, host, target)
        receipt = _receipt(home, host)
        text = receipt.read_text()
        replacement = {
            "wrong-host": (str(host), str(host.parent)),
            "pointer": ("region: managed", "region: pointer"),
            "untagged": ("region: managed", "region: null"),
            "damaged": ("sha256: ", "sha256: broken-"),
        }
        receipt.write_text(text.replace(*replacement[kind]))
        commit_all(home, "inapplicable receipt")
    before = _ledger(home)
    for day in (0, 1):
        _night(home, tmp_path, day)
        assert target.read_text() == example
        assert str(target) in _drift(home) and "receipt" in _drift(home)
        assert _ledger(home) == before


@pytest.mark.parametrize("registration", ["project", "skills-root"])
def test_a_closer_git_registration_owns_the_real_file(tmp_path, registration):
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path)
    nested = host / "subproject"
    nested.mkdir()
    victim = nested / "CLAUDE.md"
    target = host / "CLAUDE.md"
    target.unlink()
    target.symlink_to(victim)
    victim.write_text(REGION)
    commit_all(host, "link to another registration")
    _record_pair(home, host, victim)
    registry = hosts.load_hosts(home)
    registry = (replace(registry, projects=(*registry.projects, nested)) if registration == "project"
                else replace(registry, skills_root=nested, skills_root_mode="git"))
    hosts.save_hosts(home, registry)
    commit_all(home, "register nested host")
    assert hosts.host_mode(home, nested, registration=registration) == "git"
    assert gitops.work_tree_of(victim) == host
    _night(home, tmp_path)
    assert victim.read_text() == REGION and _status(host) == ""
    assert str(target) in _drift(home) and str(nested) in _drift(home)


@pytest.mark.parametrize("rules", [False, True])
def test_outside_link_without_markers_is_quiet(tmp_path, capsys, rules):
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path)
    target = host / (".claude/rules/linked.md" if rules else "CLAUDE.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    outside = tmp_path / "elsewhere.md"
    outside.write_text("ordinary text\n")
    target.symlink_to(outside)
    capsys.readouterr()
    _night(home, tmp_path)
    assert str(target) not in capsys.readouterr().err and str(target) not in _drift(home)
    outside.write_text(REGION)
    _night(home, tmp_path, 1)
    assert str(target) in capsys.readouterr().err and str(target) in _drift(home)
    assert outside.read_text() == REGION


@pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic exchange")
@pytest.mark.parametrize("when", ["staged", "swapped"])
def test_abrupt_exit_leaves_a_named_copy_for_the_next_night(tmp_path, capsys, when):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    old = target.read_bytes()
    unrelated = host / ".CLAUDE.md.123.12345678.tmp"
    unrelated.write_text("editor temp")
    files = set(host.iterdir())
    child = """
import os, sys
from pathlib import Path
from self_learn import empty_markers
from self_learn.primitives import _fsops_posix
exchange = _fsops_posix._exchange
def stop(*args):
    if sys.argv[2] == 'swapped':
        exchange(*args)
    os._exit(86)
_fsops_posix._exchange = stop
empty_markers.check(Path(sys.argv[1]), remove=True)
"""
    result = subprocess.run([sys.executable, "-c", child, str(home), when], check=False)
    assert result.returncode == 86
    leftover, = set(host.iterdir()) - files
    assert leftover.read_bytes() == (old if when == "swapped" else old.replace(REGION.encode(), b""))
    _night(home, tmp_path, 1)
    journal = capsys.readouterr().err
    assert str(leftover) in journal and str(unrelated) not in journal
    assert str(leftover) in _drift(home)
    assert unrelated.read_text() == "editor temp"
    assert target.read_bytes() == old.replace(REGION.encode(), b"")


@pytest.mark.skipif(sys.platform != "linux", reason="POSIX permissions")
def test_night_preserves_the_existing_permissions(tmp_path):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    target.chmod(0o754)
    assert REGION in target.read_text()
    _night(home, tmp_path)
    assert REGION not in target.read_text() and target.stat().st_mode & 0o777 == 0o754


@pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic exchange")
def test_a_save_during_the_swap_back_is_kept(tmp_path, monkeypatch):
    from self_learn.primitives import _fsops_posix

    target = tmp_path / "CLAUDE.md"
    target.write_bytes(REGION.encode())
    expected = fsops.FileVersion.read(target)
    exchange = _fsops_posix._exchange
    saves = iter((b"first save", b"second save"))

    def save(*args):
        target.write_bytes(next(saves))
        exchange(*args)

    monkeypatch.setattr(_fsops_posix, "_exchange", save)
    with pytest.raises(OSError, match="displaced file kept"):
        fsops.atomic_write(target, b"", expected=expected)
    assert target.read_bytes() == b"first save"
    assert any(p.read_bytes() == b"second save" for p in tmp_path.iterdir() if p.is_file())


@pytest.mark.parametrize("plain", ["project", "skills-root"])
def test_mixed_registration_link_to_git_destination(tmp_path, plain):
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path)
    registry = hosts.load_hosts(home)
    hosts.save_hosts(home, replace(
        registry, skills_root=host, skills_root_mode="git" if plain == "project" else "plain",
        project_modes=registry.project_modes if plain == "project" else {},
    ))
    commit_all(home, "one root in two modes")
    local = host / "CLAUDE.local.md"
    skill = host / "plugins/plugin/skills/example/SKILL.md"
    skill.parent.mkdir(parents=True)
    target, real = (local, skill) if plain == "project" else (skill, local)
    target.symlink_to(real)
    real.write_text(REGION)
    git(host, "add", "-f", str(local), str(skill))
    git(host, "commit", "-qm", "linked destinations")
    _record_pair(home, host, real)
    _night(home, tmp_path)
    assert real.read_text() == REGION and _status(host) == ""
    assert str(target) in _drift(home) and "different modes" in _drift(home)
