"""S-133, the orchestrator's decision: a placed WARNING hook
whose stored bytes the current compiler no longer produces is regenerated
by self-learn itself -- by ``recompile`` and by the daily ``maintenance``
job -- never a deny guard, never a file a person edited, and a second run
changes nothing. The one line self-learn does replace in a deny guard, the
older blank-input test, is at the end (UI-B10).

An "outdated" hook is made the way a compiler change makes one: the lesson
is routed while the compiler is patched to write different bytes (the
stored script, the placed file and the host commit all agree with that
older compiler), then the patch is lifted. Sandbox ledger and host
(`support.make_env`), a scratch Claude directory, no model call.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

import _test_platform as requires
from self_learn import hook_compiler, maintenance, verbs
from self_learn.hook_compiler import script_for_hook, script_name
from self_learn.records import Record
from self_learn.selfcheck import Verdict, _check_hooks
from test_hook_activation import _real_claude_dir_never_touched  # noqa: F401 -- the real-~/.claude control
from test_route_hook import RID, TRIGGER, Env, seed_hook

NAME = script_name(RID, TRIGGER)
BAD = "python3 - <<EOF </dev/null"
BASH_WARN = {
    "mode": "warn",
    "event": "PreToolUse",
    "tools": ["Bash"],
    "path_regex": r"<<-?[[:space:]]*[^[:space:]<|;&]+([^|;&]|&[0-9])*<[[:space:]]*/dev/null",
    "warn_message": "a heredoc and </dev/null on one command: the script never arrives",
}
BASH_EXAMPLES = {
    "allow": [
        {"tool_name": "Bash", "tool_input": {"command": "python3 - <<'EOF'\nprint(1)\nEOF"}},
        {"tool_name": "Bash", "tool_input": {"command": "tool --dir x </dev/null"}},
    ],
    "warn": [
        {"tool_name": "Bash", "tool_input": {"command": f"{BAD}\nprint(1)\nEOF"}},
        {"tool_name": "Bash", "tool_input": {"command": "uv run python - <<PY 2>&1 </dev/null\nPY"}},
    ],
}
FILE_WARN = {
    "mode": "warn",
    "event": "PostToolUse",
    "tools": ["Edit", "Write"],
    "path_regex": r"\.storage/",
    "warn_message": "HA rewrites .storage on shutdown",
}
FILE_EXAMPLES = {
    "allow": [{"tool_name": "Edit", "tool_input": {"file_path": "/x/configuration.yaml"}},
              {"tool_name": "Write", "tool_input": {"file_path": "/x/notes.md"}}],
    "warn": [{"tool_name": "Edit", "tool_input": {"file_path": "/x/.storage/core.config"}},
             {"tool_name": "Write", "tool_input": {"file_path": "/y/.storage/auth"}}],
}


@pytest.fixture(autouse=True)
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    return tmp_path / "xdg-cache"


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def claude_dir(tmp_path, monkeypatch):
    claude = tmp_path / "claude-dir"
    (claude / "hooks").mkdir(parents=True)
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(claude))
    return claude


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


def _older_compiler(m: pytest.MonkeyPatch) -> None:
    """A compiler that writes different bytes for every mode: the message
    prefix every script embeds (the S-127 shape of change)."""
    real = hook_compiler.prefixed_message
    m.setattr(hook_compiler, "prefixed_message",
              lambda rid, msg: real(rid, msg).replace("self-learn ", "self-learn (old) ", 1))


def _route(env, monkeypatch, hook: dict | None, examples: dict | None, *, old: bool) -> Path:
    overrides = {} if hook is None else {"hook": hook, "examples": examples}
    with monkeypatch.context() as m:
        if old:
            _older_compiler(m)
        seed_hook(env, **overrides)
        verbs.route(env.home, RID)
    return env.host / "plugins" / "s-plugin" / "hooks" / NAME


def _meta(env) -> dict:
    return Record.from_path(env.resolved()).routing["hook"]


def _current(env) -> str:
    return script_for_hook(RID, TRIGGER, _meta(env))


def _run(script: Path, command: str) -> str:
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    return subprocess.run([str(script)], input=payload, capture_output=True, text=True).stdout


# -------------------------------------------------------- it regenerates


@pytest.mark.parametrize("block,examples", [(BASH_WARN, BASH_EXAMPLES), (FILE_WARN, FILE_EXAMPLES)],
                         ids=["bash", "edit-write"])
def test_an_outdated_warn_hook_regenerates_and_a_second_run_changes_nothing(
        env, monkeypatch, claude_dir, block, examples):
    script = _route(env, monkeypatch, block, examples, old=True)
    old = _meta(env)["script"]
    assert script.read_text(encoding="utf-8") == old  # placed by the older compiler
    assert _current(env) != old  # control: the current compiler disagrees
    head_before = _git(env.home, "rev-parse", "HEAD")

    result = verbs.recompile(env.home, no_push=True)

    new = _current(env)
    assert result.hooks_regenerated == [RID]
    assert _meta(env)["script"] == new  # the record carries the new bytes
    assert script.read_text(encoding="utf-8") == new  # and so does the host
    subjects = _git(env.home, "log", "--format=%s", f"{head_before}..HEAD").splitlines()
    assert "self-learn: regenerate warning hook(s) (1)" in subjects
    body = _git(env.home, "log", "-1", "--format=%B", "--grep=regenerate warning hook")
    assert f"{RID}: plugins/s-plugin/hooks/{NAME}" in body
    assert _git(env.host, "log", "-1", "--format=%s").startswith("self-learn: recompile")
    assert _check_hooks(env.home, claude_dir)[0] is Verdict.PASS  # record, file, examples agree
    if block is BASH_WARN:  # the regenerated hook has the command view
        assert _run(script, f"{BAD}\nEOF") != ""
        assert _run(script, f'git commit -m "{BAD}"') == ""

    ledger_head, host_head = _git(env.home, "rev-parse", "HEAD"), _git(env.host, "rev-parse", "HEAD")
    again = verbs.recompile(env.home, no_push=True)
    assert again.hooks_regenerated == []
    assert (_git(env.home, "rev-parse", "HEAD"), _git(env.host, "rev-parse", "HEAD")) == (
        ledger_head, host_head)
    assert script.read_text(encoding="utf-8") == new


def test_an_up_to_date_warn_hook_is_untouched(env, monkeypatch):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=False)
    assert _meta(env)["script"] == _current(env)  # control: current
    heads = (_git(env.home, "rev-parse", "HEAD"), _git(env.host, "rev-parse", "HEAD"))
    result = verbs.recompile(env.home, no_push=True)
    assert result.hooks_regenerated == []
    assert not [w for w in result.warnings if "warning hook not regenerated" in w]
    assert (_git(env.home, "rev-parse", "HEAD"), _git(env.host, "rev-parse", "HEAD")) == heads
    assert verbs.stale_warn_hooks(env.home) == ([], {})
    assert script.read_text(encoding="utf-8") == _meta(env)["script"]


# ------------------------------------------------ what it never touches


def test_a_deny_guard_is_never_regenerated(env, monkeypatch, claude_dir):
    script = _route(env, monkeypatch, None, None, old=True)  # the default deny block
    meta = _meta(env)
    assert hook_compiler.hook_mode(meta) == "deny"
    old = meta["script"]
    assert _current(env) != old  # control: the deny compiler changed too
    assert verbs.stale_warn_hooks(env.home) == ([], {})
    refresh = verbs.refresh_warn_hooks(env.home)
    assert (refresh.regenerated, refresh.refused, refresh.commit_subject) == ([], {}, None)
    result = verbs.recompile(env.home, no_push=True)
    assert result.hooks_regenerated == []
    assert _meta(env)["script"] == old and script.read_text(encoding="utf-8") == old
    assert "regenerate warning hook" not in _git(env.home, "log", "--format=%s")


def test_a_deny_guard_whose_block_claims_warn_is_still_never_regenerated(env, monkeypatch):
    """The stored bytes decide too: a deny guard's script under a block that
    reads ``mode: warn`` (a hand-edited record) is refused, never rewritten."""
    _route(env, monkeypatch, None, None, old=True)
    record = Record.from_path(env.resolved())
    routing = dict(record.routing)
    hook = dict(routing["hook"])
    hook["mode"] = "warn"
    hook["warn_message"] = hook.pop("deny_message")
    hook["examples"] = {"allow": hook["examples"]["allow"], "warn": hook["examples"]["deny"]}
    routing["hook"] = hook
    record.set_routing(routing)
    record.write(env.resolved())
    old = hook["script"]
    todo, refused = verbs.stale_warn_hooks(env.home)
    assert todo == [] and "not a warning hook" in refused[RID]
    assert verbs.refresh_warn_hooks(env.home).regenerated == []
    assert _meta(env)["script"] == old


def test_a_hand_edited_hook_file_is_left_and_reported(env, monkeypatch, claude_dir, cache_dir):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = _meta(env)["script"]
    edited = old + "# a person's own line\n"
    script.write_text(edited, encoding="utf-8")
    _git(env.host, "commit", "-qam", "hand edit")  # committed: not the dirty gate
    todo, refused = verbs.stale_warn_hooks(env.home)
    assert todo == [] and refused[RID].startswith("hand-edited")

    result = verbs.recompile(env.home, no_push=True)
    assert result.hooks_regenerated == []
    assert any(w.startswith(f"{RID}: warning hook not regenerated — hand-edited")
               for w in result.warnings)
    assert script.read_text(encoding="utf-8") == edited  # left as the person wrote it
    assert _meta(env)["script"] == old

    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.hooks_regenerated == [] and job.hooks_refused[RID].startswith("hand-edited")
    assert maintenance.read_state(cache_dir)["hooks_refused"][RID].startswith("hand-edited")
    assert script.read_text(encoding="utf-8") == edited

    script.unlink()  # the way out the refusal names
    assert verbs.recompile(env.home, no_push=True).hooks_regenerated == [RID]
    assert script.read_text(encoding="utf-8") == _current(env)


def test_a_hook_whose_examples_fail_against_the_new_bytes_is_left(env, monkeypatch):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    record = Record.from_path(env.resolved())
    routing = dict(record.routing)
    hook = dict(routing["hook"])
    # a warn example only the raw matcher warns on: the view keeps it quiet
    hook["examples"] = {**hook["examples"], "warn": [
        {"tool_name": "Bash", "tool_input": {"command": f'git commit -m "{BAD}"'}}]}
    routing["hook"] = hook
    record.set_routing(routing)
    record.write(env.resolved())
    _git(env.home, "commit", "-qam", "test: an example the new script fails")
    old = hook["script"]
    todo, refused = verbs.stale_warn_hooks(env.home)
    assert todo == [] and "do not replay" in refused[RID]
    verbs.recompile(env.home, no_push=True)
    assert _meta(env)["script"] == old and script.read_text(encoding="utf-8") == old


# ----------------------------------------------------- the maintenance job


def test_the_maintenance_job_regenerates_as_the_maintenance_actor(
        env, monkeypatch, cache_dir, capsys):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    head_before = _git(env.home, "rev-parse", "HEAD")
    capsys.readouterr()
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "ran" and job.hooks_regenerated == [RID]
    assert f"maintenance regenerated 1 warning hook(s) from the current compiler — {RID}" in (
        capsys.readouterr().err)  # the log names the hooks that moved
    assert maintenance.read_state(cache_dir)["hooks_regenerated"] == [RID]
    assert _meta(env)["script"] == _current(env) == script.read_text(encoding="utf-8")
    log = _git(env.home, "log", "--format=%s%n%b%n--", f"{head_before}..HEAD")
    regen = [c for c in log.split("\n--\n") if "regenerate warning hook(s) (1)" in c]
    assert len(regen) == 1 and "By: maintenance" in regen[0] and "By: human" not in regen[0]

    head = _git(env.home, "rev-parse", "HEAD")
    again = maintenance.run(env.home, cache_dir, now=time.time())
    assert again.status == "idle" and again.hooks_regenerated == []
    assert _git(env.home, "rev-parse", "HEAD") == head


# ------------------------------------------- gate r1 (2026-11-01) folds

RID2 = "lrn-0000bbbb"


def _route_id(env, monkeypatch, rid: str, *, old: bool) -> Path:
    with monkeypatch.context() as m:
        if old:
            _older_compiler(m)
        seed_hook(env, rid=rid, hook=BASH_WARN, examples=BASH_EXAMPLES)
        verbs.route(env.home, rid)
    return env.host / "plugins" / "s-plugin" / "hooks" / script_name(rid, TRIGGER)


def _record_path(env, rid: str = RID) -> Path:
    from self_learn import ledger_ops

    return ledger_ops.find_record_path(env.home, rid)


def _set_meta(env, rid: str = RID, **changes) -> None:
    path = _record_path(env, rid)
    record = Record.from_path(path)
    routing = dict(record.routing)
    routing["hook"] = {**routing["hook"], **changes}
    record.set_routing(routing)
    record.write(path)
    _git(env.home, "commit", "-qam", "test: edit the stored hook block")


def _retire(env, rid: str = RID) -> None:
    path = _record_path(env, rid)
    record = Record.from_path(path)
    record._fm["superseded_by"] = "lrn-0000cccc"  # test-only: is_canon_live reads it
    record.write(path)
    _git(env.home, "commit", "-qam", "test: retire the lesson")


def compiled_sha(text: str) -> str:
    from self_learn import compiled

    return compiled.sha256_hex(text.encode("utf-8"))


def _fail_host_commits(env) -> Path:
    hook = env.host / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    return hook


def _pending(env) -> dict:
    from self_learn import hook_pending

    return {key[0]: value for key, value in hook_pending.read(env.home).items()}


def _commit_host(env, message: str) -> None:
    _git(env.host, "add", "-A")
    _git(env.host, "commit", "-qm", message)


def test_f2_a_failed_host_write_is_recorded_pending_and_the_next_maintenance_run_places_it(
        env, monkeypatch, cache_dir):
    """The gate's r1 reproduction, under r2's rule: the regeneration's
    ledger commit lands, the host commit is refused (the file is put back);
    the job reports the hook pending and RECORDS it, and the next run places
    exactly that record, then forgets it."""
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = _meta(env)["script"]
    blocker = _fail_host_commits(env)
    first = maintenance.run(env.home, cache_dir, now=time.time())
    new = _current(env)
    assert _meta(env)["script"] == new  # the ledger moved
    assert script.read_bytes() == old.encode("utf-8")  # the host write did not land
    assert first.hooks_regenerated == [] and RID in first.hooks_pending
    state = maintenance.read_state(cache_dir)
    assert RID in state["hooks_pending"] and "hooks_regenerated" not in state
    entry = _pending(env)[RID]
    assert entry["placed_sha256"] == compiled_sha(old) and entry["missing"] is False

    blocker.unlink()
    assert verbs.pending_warn_hook_placements(env.home) == ([RID], {})  # work, not idle
    second = maintenance.run(env.home, cache_dir, now=time.time() + 2 * 86400)
    assert second.status == "ran" and second.hooks_placed == [RID]
    assert script.read_bytes() == new.encode("utf-8")
    assert maintenance.read_state(cache_dir)["hooks_placed"] == [RID]
    assert _pending(env) == {}  # placed, so forgotten
    assert maintenance.run(env.home, cache_dir, now=time.time() + 4 * 86400).status == "idle"


def test_f2_recompile_records_the_pending_write_and_a_later_recompile_places_it(env, monkeypatch):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    blocker = _fail_host_commits(env)
    first = verbs.recompile(env.home, no_push=True)
    assert first.hooks_regenerated == [] and RID in first.hooks_pending
    assert any(w.startswith(f"{RID}: warning hook regenerated in the ledger, host write pending")
               for w in first.warnings)
    assert RID in _pending(env)
    blocker.unlink()
    second = verbs.recompile(env.home, no_push=True)
    assert second.hooks_placed == [RID] and second.hooks_pending == {}
    assert script.read_bytes() == _current(env).encode("utf-8")
    assert _pending(env) == {}


def test_g2_a_person_edit_after_a_failed_write_is_left_and_reported(env, monkeypatch, cache_dir):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    blocker = _fail_host_commits(env)
    maintenance.run(env.home, cache_dir, now=time.time())
    assert RID in _pending(env)  # control: recorded
    blocker.unlink()
    edited = script.read_text(encoding="utf-8") + "# mine\n"
    script.write_text(edited, encoding="utf-8")
    _commit_host(env, "hand edit")
    place, left = verbs.pending_warn_hook_placements(env.home)
    assert place == [] and "was changed after" in left[RID]
    job = maintenance.run(env.home, cache_dir, now=time.time() + 2 * 86400)
    assert job.status == "idle" and "was changed after" in job.hooks_refused[RID]
    assert script.read_text(encoding="utf-8") == edited
    # a recompile by hand leaves it too, and says so
    by_hand = verbs.recompile(env.home, no_push=True)
    assert any(w.startswith(f"{RID}: pending warning hook not placed") for w in by_hand.warnings)
    assert script.read_text(encoding="utf-8") == edited


def test_g2_a_person_deletion_after_a_failed_write_is_left_and_reported(
        env, monkeypatch, cache_dir):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    blocker = _fail_host_commits(env)
    maintenance.run(env.home, cache_dir, now=time.time())
    assert _pending(env)[RID]["missing"] is False  # control: the file was put back
    blocker.unlink()
    script.unlink()
    _commit_host(env, "hand delete")
    job = maintenance.run(env.home, cache_dir, now=time.time() + 2 * 86400)
    assert job.status == "idle" and "was deleted after" in job.hooks_refused[RID]
    assert not script.exists()


def test_h6_the_pending_cache_is_written_under_the_commit_lock(env, monkeypatch):
    """Gate r3 H6 (V20): every write of the pending-placement cache, by
    ``record`` and by ``drop``, happens while the ledger's commit lock is
    held (``test_lock_invariant`` exempts the writer as NOT_REPO_TRUTH, so
    nothing else pins this)."""
    from contextlib import contextmanager

    from self_learn import gitops, hook_pending

    depth = [0]
    real_lock = gitops.commit_lock

    @contextmanager
    def spy(repo, **kwargs):
        with real_lock(repo, **kwargs):
            depth[0] += 1
            try:
                yield
            finally:
                depth[0] -= 1

    writes: list[bool] = []
    real_store = hook_pending._store

    def store(home, data):
        writes.append(depth[0] > 0)
        real_store(home, data)

    monkeypatch.setattr(gitops, "commit_lock", spy)
    monkeypatch.setattr(hook_pending, "_store", store)
    key = (RID, str(env.host), "x.sh")
    entry = {"attempt": "test", "source": "0" * 64, "target": "1" * 64,
             "missing": True, "placed_sha256": None}
    with gitops.commit_lock(env.home):
        hook_pending.prepare(env.home, {}, {key: entry})
    hook_pending.record(env.home, key, entry, why="test", refused=False)
    assert hook_pending.read(env.home)[key]["why"] == "test"
    hook_pending.drop(env.home, hook_pending.read(env.home))
    assert hook_pending.read(env.home) == {}
    assert writes == [True, True, True]


def test_g2_a_pending_entry_for_a_retired_lesson_is_forgotten(env, monkeypatch, cache_dir):
    _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    blocker = _fail_host_commits(env)
    maintenance.run(env.home, cache_dir, now=time.time())
    assert RID in _pending(env)  # control: recorded
    blocker.unlink()
    _retire(env)
    verbs.recompile(env.home, no_push=True)
    assert _pending(env) == {}


def test_g2_a_symlink_after_a_failed_write_is_left(env, monkeypatch, cache_dir, tmp_path):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    blocker = _fail_host_commits(env)
    maintenance.run(env.home, cache_dir, now=time.time())
    assert RID in _pending(env)  # control: recorded
    blocker.unlink()
    elsewhere = tmp_path / "mine.sh"
    elsewhere.write_bytes(script.read_bytes())  # the very bytes self-learn had placed
    script.unlink()
    script.symlink_to(elsewhere)
    place, left = verbs.pending_warn_hook_placements(env.home)
    assert place == [] and "became a symlink" in left[RID]


def test_g2_a_file_missing_after_the_failed_write_is_placed(env, monkeypatch, cache_dir):
    """A person removes an outdated hook's file and runs recompile by hand,
    which regenerates it; its host write fails, leaving the file missing.
    That is recorded (``missing``), and the next run places it."""
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    script.unlink()
    _commit_host(env, "remove it so recompile writes the regenerated hook")
    blocker = _fail_host_commits(env)
    first = verbs.recompile(env.home, no_push=True)
    assert RID in first.hooks_pending and not script.exists()
    assert _pending(env)[RID]["missing"] is True
    blocker.unlink()
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "ran" and job.hooks_placed == [RID]
    assert script.read_bytes() == _current(env).encode("utf-8")


def test_g2_a_restored_edit_after_a_hand_recompile_is_left(env, monkeypatch, cache_dir):
    """The gate's P1: a person edits an up-to-date hook, a hand recompile
    re-applies the stored bytes, and the person puts their edit back. With
    nothing recorded pending, the daily job leaves it."""
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=False)
    stored = _meta(env)["script"]
    edited = stored + "# mine\n"
    script.write_text(edited, encoding="utf-8")
    _commit_host(env, "hand edit")
    verbs.recompile(env.home, no_push=True)
    assert script.read_text(encoding="utf-8") == stored  # control: re-applied
    script.write_text(edited, encoding="utf-8")
    _commit_host(env, "put my edit back")
    assert verbs.pending_warn_hook_placements(env.home) == ([], {})
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "idle" and job.hooks_refused == {}
    assert script.read_text(encoding="utf-8") == edited


def test_g4_a_deleted_up_to_date_hook_is_not_recreated(env, monkeypatch, cache_dir):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=False)
    assert script.exists()  # control
    script.unlink()
    _commit_host(env, "hand delete")
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "idle" and job.hooks_placed == []
    assert not script.exists()


def test_g4_a_deleted_outdated_hook_is_left_by_maintenance(env, monkeypatch, cache_dir):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = _meta(env)["script"]
    script.unlink()
    _commit_host(env, "hand delete")
    stale, left = verbs.stale_warn_hooks(env.home)
    assert stale == [] and "is missing" in left[RID]
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "idle" and "is missing" in job.hooks_refused[RID]
    assert not script.exists() and _meta(env)["script"] == old  # nothing moved


def test_f2_a_person_edit_of_an_up_to_date_hook_is_not_placed_by_maintenance(
        env, monkeypatch, cache_dir):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=False)
    edited = _meta(env)["script"] + "# mine\n"
    script.write_text(edited, encoding="utf-8")
    _git(env.host, "commit", "-qam", "hand edit")
    assert verbs.pending_warn_hook_placements(env.home) == ([], {})
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "idle"
    assert script.read_text(encoding="utf-8") == edited


def test_f5_the_planner_skips_a_retired_lesson(env, monkeypatch):
    _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    assert verbs.stale_warn_hooks(env.home) == ([RID], {})  # control: outdated and live
    _retire(env)
    assert verbs.stale_warn_hooks(env.home) == ([], {})


def test_f5_the_commit_rechecks_under_the_lock(env, monkeypatch):
    """A lesson retired between the plan and the commit is left alone."""
    _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = _meta(env)["script"]
    real = verbs._plan_warn_hook_refresh

    def plan_then_retire(home, only_records=None):
        planned = real(home, only_records)
        assert [r.id for _, r, _ in planned.todo] == [RID]  # control: planned
        _retire(env)
        return planned

    monkeypatch.setattr(verbs, "_plan_warn_hook_refresh", plan_then_retire)
    refresh = verbs.refresh_warn_hooks(env.home)
    assert refresh.regenerated == [] and refresh.commit_subject is None
    assert Record.from_path(_record_path(env)).routing["hook"]["script"] == old


def test_f5_a_symlinked_hook_file_is_refused(env, monkeypatch, tmp_path):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    copy = tmp_path / "elsewhere.sh"
    copy.write_bytes(script.read_bytes())
    script.unlink()
    script.symlink_to(copy)
    _git(env.host, "add", "-A")
    _git(env.host, "commit", "-qm", "symlink")
    todo, refused = verbs.stale_warn_hooks(env.home)
    assert todo == [] and "is a symlink" in refused[RID]


def test_f5_a_trigger_that_names_another_file_is_refused(env, monkeypatch):
    _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    _set_meta(env, script_path="plugins/s-plugin/hooks/self-learn-0000aaaa-other-name.sh")
    todo, refused = verbs.stale_warn_hooks(env.home)
    assert todo == [] and "now names the file" in refused[RID]


def test_f5_a_secret_scan_hit_is_refused(env, monkeypatch):
    _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    assert verbs.stale_warn_hooks(env.home) == ([RID], {})  # control
    monkeypatch.setattr(verbs, "secret_scan", lambda text: ["a hit"])
    todo, refused = verbs.stale_warn_hooks(env.home)
    assert todo == [] and "secret scan" in refused[RID]


def test_f5_a_hook_with_no_warn_examples_is_refused(env, monkeypatch):
    _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    _set_meta(env, examples={"allow": BASH_EXAMPLES["allow"], "warn": []})
    todo, refused = verbs.stale_warn_hooks(env.home)
    assert todo == [] and "no warn examples" in refused[RID]


def test_f5_a_run_that_did_work_still_records_what_it_left(env, monkeypatch, cache_dir):
    _route_id(env, monkeypatch, RID, old=True)
    other = _route_id(env, monkeypatch, RID2, old=True)
    other.write_text(other.read_text(encoding="utf-8") + "# mine\n", encoding="utf-8")
    _git(env.host, "commit", "-qam", "hand edit")
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "ran" and job.hooks_regenerated == [RID]
    state = maintenance.read_state(cache_dir)
    assert state["status"] == "ran" and state["hooks_refused"][RID2].startswith("hand-edited")


def test_f8_a_crlf_only_edit_is_a_hand_edit(env, monkeypatch):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = _meta(env)["script"]
    assert verbs.stale_warn_hooks(env.home) == ([RID], {})  # control
    script.write_bytes(old.replace("\n", "\r\n").encode("utf-8"))
    _git(env.host, "commit", "-qam", "crlf")
    todo, refused = verbs.stale_warn_hooks(env.home)
    assert todo == [] and refused[RID].startswith("hand-edited")


# ------------------------------------------- suite-fix gate r1 (MINOR-1..3)
#
# `hook_pending` takes the ledger's lock through `intents.ledger_write`
# (H-8's census), so an outermost take there recovers or refuses like every
# other ledger lock site. A STOP is planted the way `test_recover_or_refuse`
# plants one (an unresolvable-anywhere intent on an unrelated probe file),
# right before the take under test.

#: Made at run time, never a literal (the repo's credential scan reads added
#: lines): AKIA + 16 upper/digit, the shape P2-7's scan names.
_AWS_SHAPE = "AKIA" + "QZ7XQZ7XQZ7XQZ7X"
_REGEN_SUBJECT = "self-learn: regenerate warning hook(s) (1)"


def _stop_before(monkeypatch, name: str, *, only_with_rids: bool = False) -> list:
    """Wrap ``hook_pending.<name>`` so its FIRST call (with rids, for
    ``drop``) plants a STOP and then runs the real function with the
    arguments recompile passed -- ``earlier_commits`` included."""
    from self_learn import hook_pending
    from test_recover_or_refuse import _plant_stop, _probe_file

    real = getattr(hook_pending, name)
    planted: list = []

    def wrapper(home, *args, **kwargs):
        if not planted and (not only_with_rids or (args and args[0])):
            planted.append(_plant_stop(Path(home), _probe_file(Path(home), "stop-probe.txt")))
        return real(home, *args, **kwargs)

    monkeypatch.setattr(hook_pending, name, wrapper)
    return planted


def _assert_refusal_names_the_regeneration(excinfo, planted) -> None:
    message = str(excinfo.value)
    assert planted, "control: the STOP was planted, at the take under test"
    assert "no further requested writes; earlier commits:" in message, message
    assert _REGEN_SUBJECT in message, message
    assert excinfo.value.earlier_commits == [_REGEN_SUBJECT]


def test_r1_minor1_a_stop_at_the_pending_record_names_the_regeneration_commit(
        env, monkeypatch, claude_dir):
    """`_confirm_regenerated`'s `hook_pending.record` (host write failed)."""
    from self_learn import intents

    _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    _fail_host_commits(env)
    planted = _stop_before(monkeypatch, "record")
    with pytest.raises(intents.LedgerStoppedError) as excinfo:
        verbs.recompile(env.home, no_push=True)
    _assert_refusal_names_the_regeneration(excinfo, planted)


def test_r1_minor1_a_stop_at_dropping_done_entries_names_the_regeneration_commit(
        env, monkeypatch, claude_dir):
    """recompile's `hook_pending.drop(pending_done)`, after the
    regeneration: an entry for a lesson that no longer exists is done."""
    from self_learn import hook_pending, intents

    _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    with intents.ledger_write(env.home):
        hook_pending.prepare(env.home, {}, {("lrn-0000dead", "", "x.sh"): {}})
    planted = _stop_before(monkeypatch, "drop", only_with_rids=True)
    with pytest.raises(intents.LedgerStoppedError) as excinfo:
        verbs.recompile(env.home, no_push=True)
    _assert_refusal_names_the_regeneration(excinfo, planted)


def test_r1_minor1_a_stop_at_dropping_placed_entries_names_the_regeneration_commit(
        env, monkeypatch, claude_dir):
    """`_confirm_regenerated`'s `hook_pending.drop(placed)`: a recorded
    pending hook placed in the same run that regenerated it."""
    from self_learn import hook_pending, intents

    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    # The regeneration itself now records the pending work before placement.
    planted = _stop_before(monkeypatch, "drop", only_with_rids=True)
    with pytest.raises(intents.LedgerStoppedError) as excinfo:
        verbs.recompile(env.home, no_push=True)
    assert script.read_bytes() == _current(env).encode("utf-8")  # control: it was placed
    _assert_refusal_names_the_regeneration(excinfo, planted)


def test_r1_minor1_the_pending_take_announces_what_it_recovered(
        env, monkeypatch, claude_dir, capsys):
    """An intent another process left finishable is recovered at
    `hook_pending`'s own take, and said ("finish and tell", §7.2a.5(3));
    the entry is still recorded."""
    from self_learn import hook_pending
    from test_recover_or_refuse import _plant_restorable, _probe_file

    _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    _fail_host_commits(env)
    real = hook_pending.record
    planted: list = []

    def wrapper(home, *args, **kwargs):
        planted.append(_plant_restorable(Path(home), _probe_file(Path(home), "crash.txt")))
        return real(home, *args, **kwargs)

    monkeypatch.setattr(hook_pending, "record", wrapper)
    capsys.readouterr()
    verbs.recompile(env.home, no_push=True)
    assert len(planted) == 1  # control: planted right before the take under test
    assert f"recovered {planted[0].id}" in capsys.readouterr().err
    assert RID in _pending(env)


def _plant_secret(env) -> None:
    path = _record_path(env)
    path.write_text(path.read_text(encoding="utf-8") + f"\nkey {_AWS_SHAPE}\n", encoding="utf-8")
    _git(env.home, "commit", "-qam", "test: a record file the secret scan refuses")


def test_r1_minor2_a_record_refused_at_the_commit_is_named_by_the_maintenance_job(
        env, monkeypatch, cache_dir, claude_dir):
    """The record file trips the scan only after the job's plan (a
    concurrent write): `_refresh_commit`'s `_scan_or_refuse` refuses it, the
    record and the placed file are unchanged, and the job names it in
    `hooks_refused` and its cache file instead of reporting a silent run."""
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = _meta(env)["script"]
    real_plan = verbs._plan_warn_hook_refresh
    calls: list[int] = []

    def plan(home, only_records=None, **kwargs):
        out = real_plan(home, only_records, **kwargs)
        calls.append(len(out.todo))
        if len(calls) == 1:  # after selection, before the ledger write
            _plant_secret(env)
        return out

    monkeypatch.setattr(verbs, "_plan_warn_hook_refresh", plan)
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert calls == [1]  # control: one plan supplies selection and recompile
    assert job.status == "ran", job
    assert job.hooks_refused[RID] == verbs.WARN_HOOK_RECORD_SECRET
    assert maintenance.read_state(cache_dir)["hooks_refused"][RID] == verbs.WARN_HOOK_RECORD_SECRET
    assert any(f"{RID}: warning hook not regenerated — {verbs.WARN_HOOK_RECORD_SECRET}" == w
               for w in job.recompile.warnings)
    assert _meta(env)["script"] == old and script.read_text(encoding="utf-8") == old
    assert _AWS_SHAPE not in json.dumps(maintenance.read_state(cache_dir))


def test_r1_minor2_a_record_the_scan_refuses_is_never_offered_as_work(
        env, monkeypatch, cache_dir, claude_dir):
    """Already in the file at plan time: the plan leaves it, so the daily job
    stays idle and names it, instead of retrying it every day."""
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = _meta(env)["script"]
    assert verbs.stale_warn_hooks(env.home) == ([RID], {})  # control: outdated work
    _plant_secret(env)
    assert verbs.stale_warn_hooks(env.home) == ([], {RID: verbs.WARN_HOOK_RECORD_SECRET})
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "idle" and job.hooks_refused == {RID: verbs.WARN_HOOK_RECORD_SECRET}
    by_hand = verbs.recompile(env.home, no_push=True)
    assert by_hand.hooks_refused == {RID: verbs.WARN_HOOK_RECORD_SECRET}
    assert _meta(env)["script"] == old and script.read_text(encoding="utf-8") == old


def test_r1_minor3_a_placement_after_a_stop_at_confirmation_is_reported(
        env, monkeypatch, claude_dir, capsys):
    """A STOP at confirmation leaves the pre-commit placement recoverable."""
    from self_learn import cli, intents

    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = _meta(env)["script"]
    blocker = _fail_host_commits(env)
    planted = _stop_before(monkeypatch, "record")
    with pytest.raises(intents.LedgerStoppedError):
        verbs.recompile(env.home, no_push=True)
    new = _current(env)
    assert _meta(env)["script"] == new and script.read_text(encoding="utf-8") == old
    assert RID in _pending(env)  # saved before the STOP
    assert intents.clear_stopped(env.home, planted[0].id) == "cleared"
    _git(env.home, "add", "-A")
    _git(env.home, "commit", "-qm", "test: settle the probe file")
    blocker.unlink()

    real_recompile = verbs.recompile
    results: list = []

    def spy(*args, **kwargs):
        results.append(real_recompile(*args, **kwargs))
        return results[-1]

    monkeypatch.setattr(verbs, "recompile", spy)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.home))
    capsys.readouterr()
    try:
        rc = cli.main(["recompile", "--no-push"])
    except SystemExit as exc:
        rc = exc.code
    out = capsys.readouterr().out
    assert rc == 0 and len(results) == 1
    assert script.read_text(encoding="utf-8") == new
    assert results[0].hooks_reapplied == []
    assert results[0].hooks_regenerated == [] and results[0].hooks_placed == [RID]
    assert f"placed hook(s) an earlier failed write left pending: {RID}" in out


# ------------------------- UI-B10: a deny guard's one outdated line
#
# A deny guard is never regenerated (above). The one line replaced in it is
# the older blank-input test, in its own approved bytes.

OLDER_TEST = 'if [[ -z "${INPUT//[[:space:]]/}" ]]; then'
CURRENT_TEST = 'if [[ ! "$INPUT" =~ [^[:space:]] ]]; then'


def _older_deny_compiler(m: pytest.MonkeyPatch, *, pinned: bool = True) -> None:
    m.setattr(hook_compiler, "_DENY_BLANK_TEST", hook_compiler._DENY_BLANK_TEST_BEFORE)
    if not pinned:
        m.setattr(hook_compiler, "_locale_pin", lambda record_id, mode: "")


def _route_deny(env, monkeypatch, *, rid: str = RID, pinned: bool = True,
                examples: bool = True) -> tuple[Path, str]:
    """A placed deny guard with the older test, and its stored script."""
    with monkeypatch.context() as m:
        _older_deny_compiler(m, pinned=pinned)
        seed_hook(env, rid=rid)
        verbs.route(env.home, rid)
    if not examples:
        path = _record_path(env, rid)
        record = Record.from_path(path)
        routing = dict(record.routing)
        routing["hook"] = {k: v for k, v in routing["hook"].items() if k != "examples"}
        record.set_routing(routing)
        record.write(path)
        _git(env.home, "commit", "-qam", "test: a guard routed before examples were stored")
    script = env.host / "plugins" / "s-plugin" / "hooks" / script_name(rid, TRIGGER)
    stored = _stored(env, rid)
    assert OLDER_TEST in stored and ("export LC_ALL" in stored) is pinned  # control
    assert script.read_text(encoding="utf-8") == stored
    return script, stored


def _stored(env, rid: str = RID) -> str:
    return Record.from_path(_record_path(env, rid)).routing["hook"]["script"]


def _changed_lines(before: str, after: str) -> list[tuple[str, str]]:
    a, b = before.split("\n"), after.split("\n")
    assert len(a) == len(b)
    return [(x, y) for x, y in zip(a, b) if x != y]


@requires.generated_hook
@pytest.mark.parametrize("examples", [True, False], ids=["examples", "no-examples"])
@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "unpinned"])
def test_a_deny_guards_older_blank_test_is_the_one_line_replaced(
        env, monkeypatch, claude_dir, capsys, pinned, examples):
    from self_learn import cli

    script, old = _route_deny(env, monkeypatch, pinned=pinned, examples=examples)
    head, host_head = _git(env.home, "rev-parse", "HEAD"), _git(env.host, "rev-parse", "HEAD")
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.home))
    capsys.readouterr()
    assert cli.main(["recompile", "--no-push"]) == 0
    out = capsys.readouterr().out
    assert f"updated the blank-input test of blocking guard(s): {RID}" in out
    assert "warning hook" not in out

    new = _stored(env)
    assert _changed_lines(old, new) == [(OLDER_TEST, CURRENT_TEST)]
    assert script.read_text(encoding="utf-8") == new and script.stat().st_mode & 0o100
    log = _git(env.home, "log", "--format=%s%n%b", f"{head}..HEAD")
    assert "self-learn: update the blank-input test of blocking guard(s) (1)" in log
    assert f"{RID}: plugins/s-plugin/hooks/{NAME}" in log and "warning hook" not in log
    assert _git(env.host, "log", "--format=%s", f"{host_head}..HEAD") == (
        f"self-learn: recompile plugins/s-plugin/hooks/{NAME}")
    assert _git(env.host, "diff", "--numstat", host_head, "HEAD").split()[:2] == ["1", "1"]
    assert _check_hooks(env.home, claude_dir)[0] is Verdict.PASS

    heads = (_git(env.home, "rev-parse", "HEAD"), _git(env.host, "rev-parse", "HEAD"))
    again = verbs.recompile(env.home, no_push=True)
    assert again.hooks_regenerated == [] and again.warnings == []
    assert (_git(env.home, "rev-parse", "HEAD"), _git(env.host, "rev-parse", "HEAD")) == heads


@requires.generated_hook
def test_the_maintenance_job_updates_guards_and_warning_hooks_in_one_commit(
        env, monkeypatch, cache_dir, capsys):
    guard, old = _route_deny(env, monkeypatch, pinned=False)
    warning = _route_id(env, monkeypatch, RID2, old=True)
    head = _git(env.home, "rev-parse", "HEAD")
    capsys.readouterr()
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "ran" and sorted(job.hooks_regenerated) == [RID, RID2]
    err = capsys.readouterr().err
    assert f"updated the blank-input test of 1 blocking guard(s) — {RID}\n" in err
    assert f"regenerated 1 warning hook(s) from the current compiler — {RID2}\n" in err
    assert _changed_lines(old, guard.read_text(encoding="utf-8")) == [(OLDER_TEST, CURRENT_TEST)]
    assert warning.read_text(encoding="utf-8") == _stored(env, RID2)
    commits = _git(env.home, "log", "--format=%s%n%b%n--", f"{head}..HEAD").split("\n--")
    mine = [c for c in commits if "blocking guard" in c]
    assert len(mine) == 1 and "By: maintenance" in mine[0]
    assert ("self-learn: regenerate warning hook(s) (1), "
            "update the blank-input test of blocking guard(s) (1)") in mine[0]
    assert maintenance.run(env.home, cache_dir, now=time.time()).status == "idle"


@requires.generated_hook
def test_a_deny_guard_renamed_after_the_plan_is_left_for_the_next_run(env, monkeypatch):
    """The recheck under the lock covers a deny guard: a record another
    writer changed since the plan is left, without an error."""
    _, old = _route_deny(env, monkeypatch)
    real = verbs._plan_warn_hook_refresh

    def plan_then_rename(home, only_records=None):
        planned = real(home, only_records)
        assert [r.id for _, r, _ in planned.todo] == [RID]  # control: planned
        _set_meta(env, script_path="plugins/s-plugin/hooks/self-learn-0000aaaa-other-name.sh")
        return planned

    monkeypatch.setattr(verbs, "_plan_warn_hook_refresh", plan_then_rename)
    refresh = verbs.refresh_warn_hooks(env.home)
    assert refresh.regenerated == [] and refresh.commit_subject is None and _stored(env) == old


@requires.generated_hook
def test_a_hand_edited_deny_guard_is_left_and_reported(env, monkeypatch, cache_dir):
    script, old = _route_deny(env, monkeypatch)
    edited = old + "# a person's own line\n"
    script.write_text(edited, encoding="utf-8")
    _git(env.host, "commit", "-qam", "hand edit")
    result = verbs.recompile(env.home, no_push=True)
    assert result.hooks_regenerated == []
    assert [w for w in result.warnings if w.startswith(
        f"{RID}: blocking guard not updated — hand-edited")]
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "idle" and job.hooks_refused[RID].startswith("hand-edited")
    assert script.read_text(encoding="utf-8") == edited and _stored(env) == old


@requires.generated_hook
@pytest.mark.parametrize("how,why", [
    ("test-moved", "not once in the place self-learn writes it"),
    ("other-record", "is not the deny guard"),
    ("does-not-parse", "does not parse"),
    ("blocks-everything", "does not allow a tool it does not watch"),
    ("example-fails", "allow[0] expected allow but the guard denied"),
])
def test_a_deny_guard_that_does_not_fit_is_left(env, monkeypatch, how, why):
    script, old = _route_deny(env, monkeypatch)
    assert verbs.stale_warn_hooks(env.home) == ([RID], {})  # control
    if how == "example-fails":
        denied = _meta(env)["examples"]["deny"]
        _set_meta(env, examples={"allow": denied, "deny": denied})
        text = old
    else:
        text = {
            "test-moved": old.replace("INPUT=$(cat)\n", "INPUT=$(cat)\n\n"),
            "other-record": old.replace(f"from {RID}.", f"from {RID2}."),
            "does-not-parse": old + "if\n",
            "blocks-everything": old.replace("TOOL=$(jq", "TOOL=$(false"),
        }[how]
        assert text != old
        _set_meta(env, script=text)
        script.write_text(text, encoding="utf-8")
        _commit_host(env, "the same bytes on the host")
    todo, refused = verbs.stale_warn_hooks(env.home)
    assert todo == [] and why in refused[RID], refused
    assert "route" not in refused[RID]  # the lesson is routed; no route is being aborted
    assert verbs.recompile(env.home, no_push=True).hooks_regenerated == []
    assert _stored(env) == text == script.read_text(encoding="utf-8")


@requires.generated_hook
def test_a_deny_guard_whose_host_write_failed_is_placed_by_the_next_run(
        env, monkeypatch, cache_dir):
    script, old = _route_deny(env, monkeypatch)
    blocker = _fail_host_commits(env)
    first = maintenance.run(env.home, cache_dir, now=time.time())
    assert RID in first.hooks_pending and script.read_text(encoding="utf-8") == old
    assert any(w.startswith(f"{RID}: blocking guard updated in the ledger, host write pending")
               for w in first.recompile.warnings)
    blocker.unlink()
    second = maintenance.run(env.home, cache_dir, now=time.time() + 2 * 86400)
    assert second.hooks_placed == [RID] and _pending(env) == {}
    assert _changed_lines(old, script.read_text(encoding="utf-8")) == [(OLDER_TEST, CURRENT_TEST)]


@requires.generated_hook
def test_a_deleted_deny_guard_is_not_recreated_by_maintenance(env, monkeypatch, cache_dir):
    script, old = _route_deny(env, monkeypatch)
    script.unlink()
    _commit_host(env, "hand delete")
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "idle" and "is missing" in job.hooks_refused[RID]
    assert not script.exists() and _stored(env) == old


@requires.generated_hook
@pytest.mark.parametrize("fixture,older_test", [
    ("pre-ceiling-deny.sh", False),
    ("pre-blank-test-deny.sh", True),
])
def test_a_guard_approved_before_the_ceiling_routes_as_approved(
        env, monkeypatch, fixture, older_test):
    """The fixtures are generator output from 0b21162c and a2f1c648,
    respectively, for test_route_hook.hook_proposal()."""
    script = (Path(__file__).parent / "fixtures" / fixture).read_text(encoding="utf-8")
    with monkeypatch.context() as m:
        m.setattr(hook_compiler, "generate_script", lambda *args, **kwargs: script)
        seed_hook(env)
    proposal = env.bucket / "proposals" / f"{RID}.yaml"
    approved = proposal.read_text(encoding="utf-8")
    proposal.write_text(approved.replace("trap - ERR", "trap - ERR # mine"), encoding="utf-8")
    assert proposal.read_text(encoding="utf-8") != approved
    with pytest.raises(verbs.NeedsPerson, match="does not match its"):
        verbs.route(env.home, RID)
    proposal.write_text(approved, encoding="utf-8")

    verbs.route(env.home, RID)
    placed = env.host / "plugins" / "s-plugin" / "hooks" / NAME
    assert _stored(env) == placed.read_text(encoding="utf-8") == script
    assert verbs.recompile(env.home, no_push=True).hooks_regenerated == ([RID] if older_test else [])
    assert _stored(env) == placed.read_text(encoding="utf-8") == script.replace(OLDER_TEST, CURRENT_TEST)


@requires.generated_hook
@pytest.mark.parametrize("how", ["edited", "deleted"])
@pytest.mark.parametrize("stage", ["refreshed", "pending"])
def test_a_file_changed_between_the_plan_and_the_write_is_left(
        env, monkeypatch, cache_dir, stage, how):
    """The last look is under the host lock, right before the write, for a
    refreshed hook and for a pending one alike."""
    script, old = _route_deny(env, monkeypatch)
    if stage == "pending":
        blocker = _fail_host_commits(env)
        maintenance.run(env.home, cache_dir, now=time.time())
        blocker.unlink()
        assert verbs.pending_warn_hook_placements(env.home) == ([RID], {})  # control
    mine = old + "# a person's late edit\n"
    real = verbs._snapshot_host_files
    late: list[Path] = []

    def snapshot(paths):
        if not late and script in paths:
            late.append(script)
            script.unlink() if how == "deleted" else script.write_text(mine, encoding="utf-8")
        return real(paths)

    monkeypatch.setattr(verbs, "_snapshot_host_files", snapshot)
    job = maintenance.run(env.home, cache_dir, now=time.time() + 2 * 86400)
    assert late == [script]  # control: it happened after the plan, before the write
    assert job.hooks_pending == {RID: verbs.HOOK_FILE_CHANGED_LATE} and job.hooks_placed == []

    def untouched() -> bool:
        return not script.exists() if how == "deleted" else script.read_text(encoding="utf-8") == mine

    assert untouched() and _pending(env)[RID]["missing"] is False
    _commit_host(env, "the person's change")
    again = maintenance.run(env.home, cache_dir, now=time.time() + 4 * 86400)
    assert again.status == "idle" and RID in again.hooks_refused and untouched()


@requires.generated_hook
def test_a_guard_deleted_after_the_job_looked_is_not_recreated(env, monkeypatch, cache_dir):
    script, old = _route_deny(env, monkeypatch)
    real = verbs._plan_warn_hook_refresh

    def look_then_delete(home, only_records=None, **kwargs):
        found = real(home, only_records, **kwargs)
        script.unlink()
        _commit_host(env, "hand delete")
        return found

    monkeypatch.setattr(verbs, "_plan_warn_hook_refresh", look_then_delete)
    job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.status == "ran" and "is missing" in job.hooks_refused[RID]
    assert not script.exists() and _stored(env) == old


@requires.generated_hook
def test_one_hook_file_that_cannot_be_written_does_not_stop_the_others(
        env, monkeypatch, cache_dir):
    first, old = _route_deny(env, monkeypatch)
    second, _ = _route_deny(env, monkeypatch, rid=RID2)
    real = verbs._write_hook_script

    def write(target, script):
        if target == first:
            raise PermissionError(13, "Permission denied")
        return real(target, script)

    with monkeypatch.context() as m:
        m.setattr(verbs, "_write_hook_script", write)
        job = maintenance.run(env.home, cache_dir, now=time.time())
    assert job.hooks_regenerated == [RID2] and "Permission denied" in job.hooks_pending[RID]
    assert CURRENT_TEST in second.read_text(encoding="utf-8")
    assert first.read_text(encoding="utf-8") == old and list(_pending(env)) == [RID]
    assert maintenance.run(env.home, cache_dir, now=time.time() + 2 * 86400).hooks_placed == [RID]


@requires.generated_hook
def test_a_recompile_that_ends_early_records_the_hooks_it_did_not_place(
        env, monkeypatch, cache_dir):
    from self_learn import gitops

    scripts = [_route_deny(env, monkeypatch, rid=rid)[0] for rid in (RID, RID2)]
    real = gitops.paths_dirty

    def dirty(repo, *paths):
        if scripts[1] in paths:
            raise gitops.GitOpsError("git status failed")
        return real(repo, *paths)

    with monkeypatch.context() as m:
        m.setattr(gitops, "paths_dirty", dirty)
        with pytest.raises(gitops.GitOpsError, match="git status failed"):
            verbs.recompile(env.home, no_push=True)
    assert [CURRENT_TEST in s.read_text(encoding="utf-8") for s in scripts] == [True, False]
    assert CURRENT_TEST in _stored(env, RID2) and list(_pending(env)) == [RID2]
    assert maintenance.run(env.home, cache_dir, now=time.time()).hooks_placed == [RID2]


@requires.generated_hook
def test_a_guard_that_cannot_be_started_is_left_and_the_others_are_updated(env, monkeypatch):
    script, old = _route_deny(env, monkeypatch)
    _route_deny(env, monkeypatch, rid=RID2)
    damaged = old.replace("#!/usr/bin/env bash", "#!/no/such/bash", 1)
    _set_meta(env, script=damaged)
    script.write_text(damaged, encoding="utf-8")
    _commit_host(env, "the same bytes on the host")
    result = verbs.recompile(env.home, no_push=True)
    assert result.hooks_regenerated == [RID2]
    assert "could not be run to check it" in result.hooks_refused[RID]
    assert _stored(env) == damaged


def test_interrupted_refresh_survives_cache_change(env, monkeypatch, tmp_path):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = script.read_bytes()
    # Only the ledger phase completed. No exception handler or confirmation ran.
    assert verbs.refresh_warn_hooks(env.home).regenerated == [RID]
    assert script.read_bytes() == old != _current(env).encode()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "fresh-cache"))
    job = maintenance.run(env.home, tmp_path / "maintenance")
    assert job.hooks_placed == [RID]
    assert script.read_bytes() == _current(env).encode()
    assert _pending(env) == {}


@pytest.mark.parametrize("deleted", [False, True])
def test_two_regenerations_keep_the_original_host_observation(env, monkeypatch, cache_dir, deleted):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = script.read_bytes()
    assert verbs.refresh_warn_hooks(env.home).regenerated == [RID]
    assert script.read_bytes() == old != _current(env).encode()
    real = hook_compiler.prefixed_message
    monkeypatch.setattr(hook_compiler, "prefixed_message", lambda rid, msg: real(rid, msg) + " v3")
    assert _current(env) != _meta(env)["script"]
    if deleted:
        script.unlink()
        _commit_host(env, "removed deliberately")
    result = verbs.recompile(env.home, no_push=True)
    if deleted:
        assert not script.exists() and RID in result.hooks_refused
    else:
        assert result.hooks_regenerated == [RID]
        assert script.read_bytes() == _current(env).encode() and not _pending(env)


def test_interrupted_refresh_does_not_follow_a_rebound_host(env, monkeypatch, cache_dir, tmp_path):
    from self_learn import hosts
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = script.read_bytes()
    blocker = _fail_host_commits(env)
    assert RID in verbs.recompile(env.home, no_push=True).hooks_pending
    blocker.unlink()
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(env.host), str(other)], check=True)
    _git(other, "remote", "remove", "origin")
    registry = hosts.load_hosts(env.home)
    from dataclasses import replace
    registry = replace(registry, skills_root=other)
    hosts.save_hosts(env.home, registry)
    copy = other / script.relative_to(env.host)
    assert copy.read_bytes() == old
    job = maintenance.run(env.home, cache_dir)
    assert copy.read_bytes() == old and RID in job.hooks_refused
    registry = replace(registry, skills_root=env.host)
    hosts.save_hosts(env.home, registry)
    assert maintenance.run(env.home, cache_dir).hooks_placed == [RID]


def test_nightly_selection_cannot_turn_into_unchecked_repair(env, monkeypatch, cache_dir):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    real = verbs.recompile

    def between(*args, **kwargs):
        assert verbs.refresh_warn_hooks(env.home).regenerated == [RID]
        script.write_bytes(b"my deliberate replacement")
        _commit_host(env, "hand edit")
        return real(*args, **kwargs)

    monkeypatch.setattr(verbs, "recompile", between)
    job = maintenance.run(env.home, cache_dir)
    assert script.read_bytes() == b"my deliberate replacement"
    assert RID in job.hooks_refused


def test_legacy_missing_placement_cannot_create_a_file(env, monkeypatch, cache_dir):
    from self_learn import serve
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=False)
    script.unlink()
    _commit_host(env, "removed")
    path = serve.cache_dir_readonly(env.home) / "hooks" / "pending-placements.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({RID: {"missing": True, "script_path": _meta(env)["script_path"]}}))
    job = maintenance.run(env.home, cache_dir)
    assert not script.exists() and RID in job.hooks_refused


def test_a_pending_missing_file_replaced_by_a_link_stays_refused(env, monkeypatch, cache_dir):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    script.unlink()
    _commit_host(env, "remove before hand recompile")
    blocker = _fail_host_commits(env)
    assert RID in verbs.recompile(env.home, no_push=True).hooks_pending
    blocker.unlink()
    script.symlink_to("elsewhere")
    assert RID in maintenance.run(env.home, cache_dir).hooks_refused
    script.unlink()
    job = maintenance.run(env.home, cache_dir)
    assert not script.exists() and RID in job.hooks_refused


def test_pending_directory_reported_and_retirement_pruned_on_idle_night(env, monkeypatch, cache_dir):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    blocker = _fail_host_commits(env)
    assert RID in verbs.recompile(env.home, no_push=True).hooks_pending
    blocker.unlink()
    script.unlink()
    script.mkdir()
    assert RID in maintenance.run(env.home, cache_dir).hooks_refused
    _retire(env)
    assert maintenance.run(env.home, cache_dir).status == "idle" and not _pending(env)


def test_journal_failure_prevents_regeneration(env, monkeypatch):
    from self_learn import hook_pending
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = script.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(hook_pending, "_store", fail)
    result = verbs.recompile(env.home, no_push=True)
    assert "disk full" in result.hooks_refused[RID]
    assert script.read_bytes() == old == _meta(env)["script"].encode()


def test_placement_through_replaced_parent_is_refused(env, monkeypatch, cache_dir, tmp_path):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = script.read_bytes()
    assert verbs.refresh_warn_hooks(env.home).regenerated == [RID]
    elsewhere = tmp_path / "elsewhere"
    script.parent.rename(elsewhere)
    script.parent.symlink_to(elsewhere, target_is_directory=True)
    job = maintenance.run(env.home, cache_dir)
    assert RID in job.hooks_refused and (elsewhere / script.name).read_bytes() == old


def test_a_completed_but_unconfirmed_placement_does_not_allow_a_late_edit(env, monkeypatch):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    assert verbs.refresh_warn_hooks(env.home).regenerated == [RID]
    script.write_bytes(_current(env).encode())
    _commit_host(env, "placement landed")
    real = verbs._snapshot_host_files

    def edit_after_check(paths):
        if script in paths:
            script.write_bytes(b"late edit")
        return real(paths)

    monkeypatch.setattr(verbs, "_snapshot_host_files", edit_after_check)
    result = verbs.recompile(env.home, no_push=True)
    assert script.read_bytes() == b"late edit" and not result.hooks_reapplied
    assert any(e.skipped == verbs.HOOK_FILE_CHANGED_LATE for e in result.entries)


@pytest.mark.parametrize("change", ["dirty", "new_attempt"])
def test_late_ledger_change_skips_only_this_attempt(env, monkeypatch, cache_dir, change):
    from self_learn import hook_pending

    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = script.read_bytes()
    real = verbs._snapshot_host_files
    record = env.resolved()

    def between(paths):
        if script in paths:
            if change == "dirty":
                record.write_bytes(record.read_bytes() + b"\n")
            else:
                journal = hook_pending.path_for(env.home)
                rows = json.loads(journal.read_bytes())
                rows[0][3]["attempt"] = "another run"
                journal.write_text(json.dumps(rows))
        return real(paths)

    with monkeypatch.context() as m:
        m.setattr(verbs, "_snapshot_host_files", between)
        first = maintenance.run(env.home, cache_dir)
    assert script.read_bytes() == old != _current(env).encode()
    if change == "dirty":
        _git(env.home, "commit", "-qam", "finish concurrent update")
    else:
        assert _pending(env)[RID]["attempt"] == "another run"
    assert maintenance.run(env.home, cache_dir).hooks_placed == [RID]
    assert script.read_bytes() == _current(env).encode() and not _pending(env)
    assert first.hooks_pending[RID] != verbs.HOOK_FILE_CHANGED_LATE


def test_pending_dirty_record_is_not_selected(env, monkeypatch, cache_dir):
    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = script.read_bytes()
    assert verbs.refresh_warn_hooks(env.home).regenerated == [RID]
    record = env.resolved()
    record.write_bytes(record.read_bytes() + b"\n")
    job = maintenance.run(env.home, cache_dir)
    assert "uncommitted" in job.hooks_refused[RID] and script.read_bytes() == old
    _git(env.home, "commit", "-qam", "finish concurrent update")
    assert maintenance.run(env.home, cache_dir).hooks_placed == [RID]


def test_interrupted_before_first_record_write_resumes(env, monkeypatch, cache_dir):
    from self_learn import hook_pending

    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = script.read_bytes()
    prepare = hook_pending.prepare

    def interrupt(*args):
        prepare(*args)
        raise SystemExit("interrupted")

    with monkeypatch.context() as m:
        m.setattr(hook_pending, "prepare", interrupt)
        with pytest.raises(SystemExit, match="interrupted"):
            verbs.refresh_warn_hooks(env.home)
    assert RID in _pending(env) and old == _meta(env)["script"].encode()
    assert old != _current(env).encode()
    assert maintenance.run(env.home, cache_dir).hooks_regenerated == [RID]
    assert script.read_bytes() == _current(env).encode() and not _pending(env)


@pytest.mark.parametrize("restore", ["missing", "original", "edited"])
def test_owner_can_resume_a_refused_placement(env, monkeypatch, cache_dir, restore):
    from self_learn import cli

    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    original = script.read_bytes()
    assert verbs.refresh_warn_hooks(env.home).regenerated == [RID]
    script.unlink()
    _commit_host(env, "remove while pending")
    job = maintenance.run(env.home, cache_dir)
    assert _pending(env)[RID]["refused"] and not script.exists()
    if restore != "missing":
        script.write_bytes(original if restore == "original" else b"my own script")
        _commit_host(env, "replace after refusal")
    assert RID in maintenance.run(env.home, cache_dir).hooks_refused
    assert RID in verbs.recompile(env.home, no_push=True).hooks_refused
    assert f"recompile --repair-hook {RID}" in job.hooks_refused[RID]
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.home))
    rc = cli.main(["recompile", "--no-push", "--repair-hook", RID])
    assert (rc == 0) == (restore != "edited")
    if restore == "edited":
        assert script.read_bytes() == b"my own script" and _pending(env)[RID]["refused"]
    else:
        assert script.read_bytes() == _current(env).encode() and not _pending(env)


@pytest.mark.parametrize("kind", ["moved", "legacy", "legacy_current"])
def test_obsolete_placement_no_longer_blocks_repair(env, monkeypatch, cache_dir, tmp_path, kind):
    from dataclasses import replace
    from self_learn import hosts, serve

    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=kind == "moved")
    if kind == "moved":
        assert verbs.refresh_warn_hooks(env.home).regenerated == [RID]
        other = tmp_path / "new-root"
        env.host.rename(other)
        hosts.save_hosts(env.home, replace(hosts.load_hosts(env.home), skills_root=other))
        script = other / script.relative_to(env.host)
    else:
        path = serve.cache_dir_readonly(env.home) / "hooks" / "pending-placements.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({RID: {"missing": True, "script_path": _meta(env)["script_path"]}}))
    if kind != "legacy_current":
        script.unlink()
        _git(script.parent, "commit", "-qam", "remove before repair")
    maintenance.run(env.home, cache_dir)
    assert script.exists() == (kind == "legacy_current")
    result = verbs.recompile(env.home, no_push=True)
    assert script.is_file() and script.read_bytes() == _current(env).encode()
    assert not result.hooks_refused and not _pending(env)

@pytest.mark.parametrize("kind", ["damaged", "bad_row", "old_cache"])
def test_bad_journal_reports_failure_and_allows_only_missing_repair(
        env, monkeypatch, cache_dir, capsys, kind):
    from self_learn import cli, hook_pending, serve

    script = _route(env, monkeypatch, None, None, old=False)
    expected = script.read_bytes()
    script.unlink()
    _commit_host(env, "missing guard")
    path = hook_pending.path_for(env.home)
    if kind == "old_cache":
        path = serve.cache_dir_readonly(env.home) / "hooks" / "pending-placements.json"
        path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'[["id","host","path",{}]]' if kind == "bad_row" else b"{")
    with pytest.raises(OSError, match=path.name):
        hook_pending.read(env.home)
    job = maintenance.run(env.home, cache_dir)
    assert not script.exists()
    state = maintenance.read_state(cache_dir)
    assert job.status == state["status"] == "failed" and str(path) in state["error"]
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.home))
    capsys.readouterr()
    cli.main(["doctor", "settings"])
    assert str(path) in capsys.readouterr().out
    result = verbs.recompile(env.home, no_push=True)
    assert any(str(path) in warning for warning in result.warnings)
    assert script.read_bytes() == expected
    script.write_bytes(b"owner edit")
    _commit_host(env, "committed owner replacement")
    verbs.recompile(env.home, no_push=True)
    assert script.read_bytes() == b"owner edit" and path.is_file()


def test_damaged_journal_manual_missing_guard_repair(env, monkeypatch):
    from self_learn import hook_pending

    script = _route(env, monkeypatch, None, None, old=False)
    expected = script.read_bytes()
    script.unlink()
    _commit_host(env, "missing guard")
    hook_pending.path_for(env.home).write_bytes(b"{")
    verbs.recompile(env.home, no_push=True)
    assert script.is_file() and script.read_bytes() == expected

@pytest.mark.parametrize("initial", ["present", "absent", "unrelated"])
def test_unconfirmed_placement_respects_a_committed_rollback(
        env, monkeypatch, cache_dir, initial):
    from self_learn import hook_pending

    script = _route(env, monkeypatch, BASH_WARN, BASH_EXAMPLES, old=True)
    old = script.read_bytes()
    if initial == "absent":
        script.unlink()
        _commit_host(env, "remove before regeneration")
    if initial == "unrelated":
        assert verbs.refresh_warn_hooks(env.home).regenerated == [RID]
        (env.host / "unrelated").write_text("another commit")
        _commit_host(env, "unrelated work")
        assert maintenance.run(env.home, cache_dir).hooks_placed == [RID]
        assert script.read_bytes() == _current(env).encode()
        return
    with monkeypatch.context() as m:
        m.setattr(hook_pending, "drop", lambda *args, **kwargs: None)
        verbs.recompile(env.home, no_push=True)
    assert script.read_bytes() == _current(env).encode() != old and RID in _pending(env)
    _git(env.host, "revert", "--no-edit", "HEAD")
    assert (script.read_bytes() if script.exists() else None) == (
        None if initial == "absent" else old)
    job = maintenance.run(env.home, cache_dir)
    assert not job.hooks_placed and "--repair-hook" in job.hooks_refused[RID]
    assert (script.read_bytes() if script.exists() else None) == (
        None if initial == "absent" else old)
    verbs.recompile(env.home, no_push=True, repair_hook=RID)
    assert script.read_bytes() == _current(env).encode() and not _pending(env)
