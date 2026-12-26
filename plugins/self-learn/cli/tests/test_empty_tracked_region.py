"""W-317. Exercise S-89 with the last lesson and with a legacy empty pair."""

from __future__ import annotations

import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from self_learn import compiled, gitops, hosts, intents, maintenance, notices, selfcheck, verbs
from self_learn.compilers import BEGIN_MARKER, END_MARKER
from self_learn.hosts import host_slug
from self_learn.primitives import fsops
from support import commit_all, git, make_env
from test_tracked_target_guard import _head, _lesson, _plain_repo_host, _status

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


def _check_ledger(home, host):
    path = _receipt(home, host)
    assert path.is_file()
    assert "  CLAUDE.md:" not in path.read_text()
    rel = path.relative_to(home).as_posix()
    assert git(home, "show", "HEAD:" + rel).stdout == path.read_text()
    assert git(home, "show", ":" + rel).stdout == path.read_text()
    assert _status(home) == ""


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


def _drift(home):
    return selfcheck._check_drift(home)[1]


def test_last_lesson_and_pair_leave_together(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    before = target.read_bytes()
    assert b"lrn-9b000001" in before
    head = _head(host)
    writes = []
    real = fsops.atomic_write

    def spy(path, data, **kwargs):
        if path == target:
            writes.append(data)
        return real(path, data, **kwargs)

    monkeypatch.setattr(fsops, "atomic_write", spy)
    result = verbs.retire(home, "lrn-9b000001", covered_by="skill-md:canon", no_push=True)
    expected = before.split(BEGIN_MARKER.encode())[0]
    assert target.read_bytes() == expected and writes == [expected]
    assert _head(host) == head and _status(host) == " M CLAUDE.md\n"
    assert any("left the change uncommitted" in w for w in result.warnings)
    _check_ledger(home, host)


@pytest.mark.parametrize("daily", [False, True])
@pytest.mark.parametrize("layout", ["only", "middle", "mixed", "crlf", "eof"])
def test_old_pair_leaves_only_its_own_lines(tmp_path, daily, layout):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    head = _head(host)
    prefix = b"" if layout == "only" else b"mine\r\n \t\n"
    suffix = b"" if layout in ("only", "eof") else b"\n\nafter\r\n"
    inside = b" \t\n\r\n" if layout == "mixed" else b""
    end = b"" if layout == "eof" else b"\n"
    before = prefix + BEGIN_MARKER.encode() + b"\n" + inside + END_MARKER.encode() + end + suffix
    after = prefix + inside + suffix
    if layout == "crlf":
        before, after = (b"\r\n".join(data.splitlines()) + b"\r\n" for data in (before, after))
    target.write_bytes(before)
    assert str(target) in _drift(home) and "by hand" not in _drift(home)
    if daily:
        ran = _night(home, tmp_path)
        assert ran.status == "ran" and str(target) in ran.recorded, ran
        assert "By: maintenance" in git(home, "log", "-1", "--format=%B").stdout
    else:
        ran = verbs.recompile(home, no_push=True)
        assert any(e.changed and e.target == target for e in ran.entries)
    assert target.read_bytes() == after
    assert _status(host) == " M CLAUDE.md\n" and _head(host) == head
    assert notices.uncommitted_removals(home)["items"][0]["mixed"]
    assert "uncommitted" in _drift(home) and str(target) in _drift(home)
    assert "marker lines" in _drift(home) and "marker lines" in notices.visible(home, host)[0].text
    _check_ledger(home, host)
    assert _night(home, tmp_path, 1).status == "idle"
    assert target.read_bytes() == after


@pytest.mark.parametrize("broken", [
    REGION * 2, BEGIN_MARKER + "\n", END_MARKER + "\n" + BEGIN_MARKER + "\n",
    " " + REGION, REGION.rstrip() + " \n", REGION.replace("\n", "\nx\n", 1),
    REGION.replace("\n", "\n\u00a0\n", 1), REGION.replace("begin", "start"),
])
@pytest.mark.parametrize("daily", [False, True])
def test_a_bad_pair_is_named_without_blocking_another_host(tmp_path, broken, daily):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    good = _place(home, tmp_path, name="z-other", rid="lrn-9b000002")
    bad = host / "CLAUDE.md"
    bad.write_bytes(broken.encode())
    receipt = _receipt(home, host).read_bytes()
    if daily:
        result = _night(home, tmp_path)
        assert str(bad) in result.refused, result
    else:
        result = verbs.recompile(home, no_push=True)
        assert any(str(bad) in w for w in result.warnings)
    assert str(bad) in _drift(home) and "left" in _drift(home)
    assert bad.read_bytes() == broken.encode() and _receipt(home, host).read_bytes() == receipt
    assert (good / "CLAUDE.md").read_bytes() == b"# host project\n\nAuthored context stays put.\n\n"


@pytest.mark.parametrize("world", ["linked-rules", "absolute", "parent", "no-marker"])
def test_maintenance_only_touches_the_registered_checkout(tmp_path, world):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    if world == "no-marker":
        (host / ".self-learn-host").unlink()
    else:
        target = _linked_rules(home, host, tmp_path)
        if world != "linked-rules":
            path = _receipt(home, host)
            key = target.as_posix() if world == "absolute" else "../someone-elses-repo/rules/topic.md"
            path.write_text(path.read_text().replace(".claude/rules/topic.md", key))
            commit_all(home, "foreign key")
    prior = _status(host)
    before = target.read_bytes()
    assert BEGIN_MARKER.encode() in before
    result = _night(home, tmp_path)
    assert target.read_bytes() == before
    if world == "no-marker":
        assert str(target) in result.refused
    else:
        assert _status(host) == " M CLAUDE.md\n" + prior, result


@pytest.mark.parametrize("when", ["snapshot", "write", "after"])
def test_save_during_cleanup_wins(tmp_path, monkeypatch, when):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    receipt = _receipt(home, host).read_bytes()
    saved = target.read_bytes().replace(b"self-learn:end", b"my edit")
    triggered = []

    def race(obj, name):
        real = getattr(obj, name)

        def inject(*args, **kwargs):
            if not triggered and (when != "write" or args[0] == target):
                triggered.append(when)
                target.write_bytes(saved)
            return real(*args, **kwargs)
        monkeypatch.setattr(obj, name, inject)

    if when == "snapshot":
        race(verbs, "_snapshot_tracked_removals")
    elif when == "write":
        race(fsops, "atomic_write")
    else:
        race(verbs, "_settle_tracked_removals")
    result = _night(home, tmp_path)
    assert triggered and target.read_bytes() == saved
    assert str(target) in result.refused
    assert _receipt(home, host).read_bytes() == receipt and _status(home) == ""


@pytest.mark.parametrize("cut", ["commit", "delete"])
def test_failed_ledger_write_recovers_on_next_night(tmp_path, monkeypatch, cut):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    old_head = _head(home)
    path = _receipt(home, host)
    with monkeypatch.context() as patch:
        if cut == "commit":
            real = gitops.commit

            def refuse(repo, *args, **kwargs):
                if repo == home:
                    raise gitops.GitOpsError("refused for test")
                return real(repo, *args, **kwargs)
            patch.setattr(gitops, "commit", refuse)
        else:
            real_delete = compiled.delete_entry

            def stop(*args, **kwargs):
                real_delete(*args, **kwargs)
                raise SystemExit("power cut")
            patch.setattr(compiled, "delete_entry", stop)
        if cut == "delete":
            with pytest.raises(SystemExit, match="power cut"):
                _night(home, tmp_path)
        else:
            assert _night(home, tmp_path).status == "failed"
    assert _head(home) == old_head and path.is_file()
    assert BEGIN_MARKER.encode() not in target.read_bytes()
    assert list(intents.intents_dir(home).glob("*.json"))
    # A new process may have no notice cache.
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "another-cache"))
    assert not notices.all_notices(home)
    _night(home, tmp_path, 1)
    assert _head(home) != old_head
    _check_ledger(home, host)
    assert not list(intents.intents_dir(home).glob("*.json"))


@pytest.mark.parametrize("root", ["plain", "git"])
def test_project_local_file_in_double_registration(tmp_path, root):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    local = host / "CLAUDE.local.md"
    git(host, "mv", "CLAUDE.md", local.name)
    commit_all(host, "project file")
    receipt = _receipt(home, host)
    receipt.write_text(receipt.read_text().replace("  CLAUDE.md:", "  CLAUDE.local.md:"))
    hosts.save_hosts(home, replace(hosts.load_hosts(home), skills_root=host, skills_root_mode=root))
    assert hosts.host_mode(home, host, registration="project") == "plain"
    assert hosts.host_mode(home, host, registration="skills-root") == root
    commit_all(home, "dual registration")
    assert BEGIN_MARKER.encode() in local.read_bytes()
    result = _night(home, tmp_path)
    assert str(local) in result.recorded and _status(host) == " M CLAUDE.local.md\n", result
    assert BEGIN_MARKER.encode() not in local.read_bytes()


@pytest.mark.parametrize("world", ["live", "untracked", "git", "unregistered", "adopt-only", "narrow"])
def test_daily_and_narrow_repairs_stay_in_scope(tmp_path, world):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    before = target.read_bytes()
    assert str(target) in _drift(home) and REGION.encode() in before
    if world == "live":
        path = next((home / "projects").glob("*/resolved/lrn-9b000001.md"))
        path.write_text("\n".join(
            "status: routed" if line.startswith("status:")
            else "superseded_by: null" if line.startswith("superseded_by:") else line
            for line in path.read_text().split("\n")))
        commit_all(home, "live again")
        assert "lrn-9b000001" in _drift(home)
    elif world == "untracked":
        git(host, "rm", "-q", "--cached", "CLAUDE.md")
        git(host, "commit", "-q", "-m", "untrack")
    elif world in ("git", "unregistered"):
        registry = home / "hosts.yaml"
        text = registry.read_text()
        registry.write_text(text.replace("mode: plain", "mode: git") if world == "git"
                            else "projects: []\n")
        commit_all(home, "change the registration")
    if world in ("adopt-only", "narrow"):
        kwargs = {"adopt": [str(target)]} if world == "adopt-only" else {"only_records": []}
        verbs.recompile(home, no_push=True, **kwargs)
    else:
        _night(home, tmp_path)
    assert target.read_bytes() == before and not notices.visible(home, host)


def test_no_extra_line_is_lost_at_retirement_even_when_adopted(tmp_path):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    target.write_bytes(target.read_bytes().replace(END_MARKER.encode(), b"x\n" + END_MARKER.encode()))
    verbs.recompile(home, no_push=True, adopt=[str(target)])
    before = target.read_bytes()
    head = _head(home)
    with pytest.raises(verbs.NeedsPerson, match="CLAUDE.md"):
        verbs.retire(home, "lrn-9b000001", covered_by="skill-md:canon", no_push=True)
    assert _head(home) == head and target.read_bytes() == before


def test_save_after_retirement_check_keeps_the_whole_file(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    saved = b"new paragraph\n" + target.read_bytes()
    real = verbs._snapshot_tracked_removals

    def edit(*args, **kwargs):
        target.write_bytes(saved)
        return real(*args, **kwargs)
    monkeypatch.setattr(verbs, "_snapshot_tracked_removals", edit)
    result = verbs.retire(home, "lrn-9b000001", covered_by="skill-md:canon", no_push=True)
    assert target.read_bytes() == saved
    assert any(str(target) in w and "changed" in w for w in result.warnings)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic exchange")
def test_save_exactly_at_publication_survives(tmp_path, monkeypatch):
    from self_learn.primitives import _fsops_posix
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    saved = b"new paragraph\n" + target.read_bytes()
    exchange = _fsops_posix._exchange
    calls = []

    def save(*args):
        if not calls:
            target.write_bytes(saved)
        calls.append(args)
        return exchange(*args)
    monkeypatch.setattr(_fsops_posix, "_exchange", save)
    result = _night(home, tmp_path)
    assert calls and str(target) in result.refused
    assert target.read_bytes() == saved and _status(host) == " M CLAUDE.md\n"


@pytest.mark.parametrize("case", ["receipt", "both-changed", "non-utf8", "unreadable", "dirty-receipt"])
def test_unsafe_target_and_receipt_are_left_alone(tmp_path, case):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    path = _receipt(home, host)
    if case == "receipt":
        empty = compiled.sha256_hex(REGION.rstrip().encode())
        assert empty in path.read_text()
        path.write_text(path.read_text().replace(empty, "0" * 64))
    elif case == "both-changed":
        target.write_bytes(target.read_bytes().replace(b" -->", b"-->"))
    elif case == "non-utf8":
        target.write_bytes(b"\xff\n" + target.read_bytes())
    elif case == "unreadable":
        path.write_bytes(b"targets: [")
    else:
        path.write_bytes(path.read_bytes() + b"# user edit\n")
    if case in ("receipt", "unreadable"):
        commit_all(home, "changed receipt")
    before = target.read_bytes(), path.read_bytes(), _head(home)
    result = _night(home, tmp_path)
    assert str(target) in result.refused or str(path) in result.refused, result
    assert before == (target.read_bytes(), path.read_bytes(), _head(home))


def test_a_git_project_cannot_be_cleaned_through_a_plain_skills_root(tmp_path):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    registry = hosts.load_hosts(home)
    hosts.save_hosts(home, replace(registry, project_modes={}, skills_root=host, skills_root_mode="plain"))
    commit_all(home, "project uses git now")
    assert hosts.host_mode(home, host, registration="project") == "git"
    before = (host / "CLAUDE.md").read_bytes(), _head(host)
    _night(home, tmp_path)
    assert before == ((host / "CLAUDE.md").read_bytes(), _head(host))


def test_changed_file_cannot_be_reapproved_between_discovery_and_prediction(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    saved = b"early save\n" + target.read_bytes()
    real = verbs._refuse_unsafe_tracked_removal

    def save(*args, **kwargs):
        target.write_bytes(saved)
        return real(*args, **kwargs)

    monkeypatch.setattr(verbs, "_refuse_unsafe_tracked_removal", save)
    result = _night(home, tmp_path)
    assert target.read_bytes() == saved and str(target) in result.refused


def test_a_save_after_the_removal_is_not_offered_as_a_clean_commit(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    real = notices.add_uncommitted

    def save(*args, **kwargs):
        target.write_bytes(b"my later save\n")
        return real(*args, **kwargs)

    monkeypatch.setattr(notices, "add_uncommitted", save)
    result = _night(home, tmp_path)
    assert target.read_bytes() == b"my later save\n" and str(target) in result.refused
    assert not notices.visible(home, host)


def test_a_clean_marker_removal_leaves_one_notice_until_committed(tmp_path):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    assert _status(host) == ""
    head = _head(host)
    result = _night(home, tmp_path)
    assert result.recorded == [str(target)] and not result.refused
    assert _head(host) == head and _status(host) == " M CLAUDE.md\n"
    (notice,) = notices.visible(home, host)
    assert "marker lines" in notice.text and "uncommitted" in notice.text
    assert str(target) in _drift(home)
    git(host, "commit", "-qm", "reviewed", "--", "CLAUDE.md")
    assert str(target) not in _drift(home) and not notices.visible(home, host)


RID = "lrn-9b000001"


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


def test_linked_legacy_pair_is_found_by_its_real_receipt(tmp_path):
    home = make_env(tmp_path).ledger
    target, real = _linked_host(home, tmp_path, legacy=True)
    assert REGION in real.read_text()
    assert str(target) in _drift(home)
    _night(home, tmp_path)
    assert target.is_symlink() and BEGIN_MARKER not in real.read_text()
    assert "  AGENTS.md:" not in _receipt(home, real.parent).read_text()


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
@pytest.mark.parametrize("failure", ["editor", "swap"])
def test_master_retirement_preserves_other_lines_and_recovers(tmp_path, monkeypatch, failure):
    from self_learn.primitives import _fsops_posix

    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    before = target.read_bytes()
    saved = (b"new paragraph\n" if failure == "editor" else b"") + before
    snapshot = verbs._snapshot_tracked_removals

    def save(paths):
        target.write_bytes(saved)
        return snapshot(paths)

    with monkeypatch.context() as patch:
        if failure == "editor":
            patch.setattr(verbs, "_snapshot_tracked_removals", save)
        else:
            patch.setattr(_fsops_posix, "_exchange", _refuse_write, raising=False)
        _retire(home)
    if RID in target.read_text():
        assert saved == target.read_bytes()
        assert str(target) in _drift(home)
        assert _night(home, tmp_path).status == "ran"
    assert RID not in target.read_text()
    assert target.read_bytes().startswith(saved.split(BEGIN_MARKER.encode())[0])
    assert _status(host) == " M CLAUDE.md\n"


@pytest.mark.parametrize("cut", ["before", "after", "record", "commit"])
@pytest.mark.parametrize("daily", [True, False])
def test_interrupted_last_lesson_is_repaired(tmp_path, monkeypatch, cut, daily):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    before = target.read_bytes()
    path = _receipt(home, host)
    head = _head(host)
    write = fsops.atomic_write
    finish = intents.finish

    def crash_at_write(file, data, **kwargs):
        if file == target and cut == "before":
            raise SystemExit("before")
        result = write(file, data, **kwargs)
        if file == target and cut == "after":
            raise SystemExit("after")
        if file == path and cut == "record" and "  CLAUDE.md:" not in path.read_text():
            raise SystemExit("record")
        return result

    def crash_at_commit(intent):
        if cut == "commit" and RID not in target.read_text():
            raise SystemExit("commit")
        return finish(intent)

    with monkeypatch.context() as patch:
        patch.setattr(fsops, "atomic_write", crash_at_write)
        patch.setattr(intents, "finish", crash_at_commit)
        with pytest.raises(SystemExit, match=cut):
            _retire(home)
    after = before.split(BEGIN_MARKER.encode())[0]
    assert target.read_bytes() == (before if cut == "before" else after)
    if cut in ("before", "after"):
        entry = compiled.load_record(home, path.stem)["targets"]["CLAUDE.md"]
        region = compiled.region_bytes(before.decode(), "managed")
        assert entry["sha256"] == compiled.sha256_hex(region)
        assert entry["retiring"] == {"id": RID, "registration": "project", "target": "CLAUDE.md"}
        assert str(target) in _drift(home)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "fresh"))
    if daily:
        assert _night(home, tmp_path).status == "ran"
    else:
        result = verbs.recompile(home, no_push=True)
        assert not [e for e in result.entries if e.target == target and e.skipped], result.warnings
    assert target.read_bytes() == after
    assert _head(host) == head and _status(host) == " M CLAUDE.md\n"
    _check_ledger(home, host)
    assert not list(intents.intents_dir(home).glob("*.json"))
    assert _night(home, tmp_path, 1).status == "idle"


def test_already_removed_lesson_can_retire(tmp_path):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    target.write_text("mine\n" + REGION)
    commit_all(host, "remove lesson")
    verbs.recompile(home, adopt=[target], no_push=True)
    _retire(home)
    assert target.read_text() == "mine\n"
    _check_ledger(home, host)


def test_adopted_blanks_recover_after_marker_write(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    target.write_text(REGION.replace("\n", "\n \t\n", 1))
    verbs.recompile(home, adopt=[target], no_push=True)
    write = fsops.atomic_write

    def stop(path, data, **kwargs):
        write(path, data, **kwargs)
        if path == target:
            raise SystemExit("cut")

    with monkeypatch.context() as patch:
        patch.setattr(fsops, "atomic_write", stop)
        with pytest.raises(SystemExit, match="cut"):
            _night(home, tmp_path)
    assert target.read_bytes() == b" \t\n"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "fresh"))
    assert _night(home, tmp_path, 1).status == "ran"
    _check_ledger(home, host)


def test_retirement_cannot_cross_a_linked_rules_directory(tmp_path):
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path, track_claude_md=False)
    _lesson(home, host, RID)
    verbs.route(home, RID, dest="claude-md:rules:topic", no_push=True)
    other = tmp_path / "other-repo"
    other.mkdir()
    git(other, "init", "-q")
    folder = host / ".claude"
    moved = folder.rename(other / ".claude")
    folder.symlink_to(moved, target_is_directory=True)
    victim = moved / "rules" / "topic.md"
    assert RID in victim.read_text()
    git(other, "add", "-f", ".claude/rules/topic.md")
    git(other, "commit", "-qm", "another project's tracked rules")
    before = victim.read_bytes(), _head(home)
    with pytest.raises(verbs.NeedsPerson, match="outside the registered host"):
        _retire(home)
    assert before == (victim.read_bytes(), _head(home)) and _status(other) == ""


@pytest.mark.parametrize("change", ["before", "mode", "registration", "tracking", "live", "version"])
def test_last_lesson_guards_each_write_boundary(tmp_path, monkeypatch, change):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    before = target.read_bytes()
    original = verbs._host_phase
    snapshot = verbs._snapshot_tracked_removals
    ensure = verbs._ensure_plain_excludes
    calls = []

    def invalidate():
        if change == "registration":
            (home / "hosts.yaml").write_text("projects: []\n")
        elif change in ("mode", "before"):
            registry = home / "hosts.yaml"
            registry.write_text(registry.read_text().replace("mode: plain", "mode: git"))
        elif change == "tracking":
            git(host, "rm", "-q", "--cached", "CLAUDE.md")
            git(host, "commit", "-qm", "untrack it")
        elif change == "live":
            monkeypatch.setattr(verbs, "_compile_set", lambda *a: [object()])
        else:
            target.write_bytes(b"saved\n" + before)

    def phase(*args, **kwargs):
        if change == "before":
            invalidate()
        return original(*args, **kwargs)

    def excludes(*args, **kwargs):
        calls.append("exclude")
        return ensure(*args, **kwargs)

    def race(paths):
        snap = snapshot(paths)
        assert target in snap
        if change != "before":
            invalidate()
        return snap

    def attempted(*args, **kwargs):
        pytest.fail("an invalidated removal reached the host writer")

    monkeypatch.setattr(verbs, "_host_phase", phase)
    monkeypatch.setattr(verbs, "_ensure_plain_excludes", excludes)
    monkeypatch.setattr(verbs, "_snapshot_tracked_removals", race)
    monkeypatch.setattr(verbs, "_apply_target", attempted)
    result = _retire(home)
    assert calls == ([] if change == "before" else ["exclude"])
    assert target.read_bytes() == (b"saved\n" if change == "version" else b"") + before
    assert any(str(target) in w for w in result.warnings)


@pytest.mark.parametrize("change", ["registration", "live", "file"])
def test_daily_revalidates_before_entering_host_phase(tmp_path, monkeypatch, change):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path)
    target = host / "CLAUDE.md"
    work = verbs.leftover_markers(home)
    assert isinstance(work[target], verbs.TargetSpec)
    if change == "registration":
        hosts.save_hosts(home, replace(hosts.load_hosts(home), skills_root=host, skills_root_mode="git"))
    elif change == "live":
        monkeypatch.setattr(verbs, "_compile_set", lambda *a: [object()])
    else:
        target.write_bytes(b"changed\n" + target.read_bytes())
    before = target.read_bytes(), _receipt(home, host).read_bytes()

    def attempted(*args, **kwargs):
        pytest.fail("an obsolete discovery reached the host phase")

    monkeypatch.setattr(verbs, "_host_phase", attempted)
    result = verbs.recompile(home, only_records=[], marker_work=work, no_push=True)
    assert any(e.target == target and e.skipped for e in result.entries)
    assert before == (target.read_bytes(), _receipt(home, host).read_bytes())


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


def test_retirement_retry_cannot_remove_an_edited_lesson(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    old = target.read_bytes()
    saved = old.replace(b"\n- ", b"\n- my own words ", 1)
    assert saved != old and RID.encode() in saved
    with monkeypatch.context() as patch:
        def save(*args, **kwargs):
            target.write_bytes(saved)
            raise OSError("editor saved")
        patch.setattr(verbs, "_apply_target", save)
        _retire(home)
    receipt = _receipt(home, host).read_bytes()
    reason = _drift(home)
    assert str(target) in reason and "no drift possible" not in reason
    assert "no longer matches" in reason
    assert str(target) in _night(home, tmp_path).refused
    verbs.recompile(home, no_push=True)
    assert (saved, receipt) == (target.read_bytes(), _receipt(home, host).read_bytes())
    target.write_bytes(old)
    assert _night(home, tmp_path, 1).status == "ran"
    assert RID not in target.read_text()
    _check_ledger(home, host)


@pytest.mark.parametrize("legacy", [False, True])
def test_successful_removal_owes_no_marker_in_selfcheck(tmp_path, legacy):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=legacy)
    if legacy:
        _night(home, tmp_path)
    else:
        _retire(home)
    assert BEGIN_MARKER not in (host / "CLAUDE.md").read_text()
    verdict, detail = selfcheck._check_markers(selfcheck._section_targets(home))
    assert verdict == selfcheck.Verdict.PASS, detail


def test_all_guards_keep_a_moved_rules_tree_in_the_other_repo_intact(tmp_path, monkeypatch):
    """Move the directory intact so the file and parent identities still match."""
    home = make_env(tmp_path).ledger
    host = _plain_repo_host(home, tmp_path, track_claude_md=False)
    _lesson(home, host, RID)
    verbs.route(home, RID, dest="claude-md:rules:topic", no_push=True)
    folder = host / ".claude"
    target = folder / "rules/topic.md"
    before = target.read_bytes()
    assert RID.encode() in before
    git(host, "add", "-f", ".claude/rules/topic.md")
    git(host, "commit", "-qm", "track the rules")
    other = tmp_path / "neighbor"
    other.mkdir()
    git(other, "init", "-q")
    victim = other / ".claude/rules/topic.md"
    phase = verbs._host_phase

    def move(*args, **kwargs):
        real = folder.rename(other / ".claude")
        folder.symlink_to(real, target_is_directory=True)
        git(other, "add", "-f", ".claude/rules/topic.md")
        git(other, "commit", "-qm", "moved here")
        assert target.samefile(victim) and _status(other) == ""
        return phase(*args, **kwargs)

    monkeypatch.setattr(verbs, "_host_phase", move)
    result = _retire(home)
    assert victim.read_bytes() == before and _status(other) == ""
    assert any("outside the registered host" in message for message in result.warnings)
    assert str(target) in _drift(home)


def test_retry_cannot_borrow_the_other_plain_registration(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    target = host / "CLAUDE.md"
    before = target.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(verbs, "_apply_target", _refuse_write)
        _retire(home)
    assert target.read_bytes() == before
    registry = hosts.load_hosts(home)
    hosts.save_hosts(home, replace(registry, project_modes={}, skills_root=host, skills_root_mode="plain"))
    commit_all(home, "project now uses git, skills root uses plain")
    assert hosts.host_mode(home, host, registration="project") == "git"
    assert hosts.host_mode(home, host, registration="skills-root") == "plain"
    result = _night(home, tmp_path)
    assert target.read_bytes() == before and _status(host) == ""
    assert str(target) in result.refused and str(target) in _drift(home)


def test_mixed_registration_finishes_known_project_retirement(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    host = _place(home, tmp_path, legacy=False)
    hosts.save_hosts(home, replace(hosts.load_hosts(home), skills_root=host, skills_root_mode="git"))
    commit_all(home, "add git skills root")
    target = host / "CLAUDE.md"
    write = fsops.atomic_write

    def stop(path, data, **kwargs):
        write(path, data, **kwargs)
        if path == target:
            raise SystemExit("cut")

    with monkeypatch.context() as patch:
        patch.setattr(fsops, "atomic_write", stop)
        with pytest.raises(SystemExit, match="cut"):
            _retire(home)
    assert BEGIN_MARKER not in target.read_text()
    result = _night(home, tmp_path)
    assert str(target) in result.recorded and not result.refused
    _check_ledger(home, host)
