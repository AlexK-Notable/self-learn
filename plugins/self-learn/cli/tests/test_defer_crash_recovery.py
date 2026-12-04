"""A-apply hand-off (general review 2026-12-04): a delegated reconsider
`defer` of a placed lesson commits the ledger (the lesson moves back to
`pending/`, deferred) before it takes the lesson's line out of the host
file. A process that dies between the two leaves the line in place. The
steward's and the overseer's crash recovery must not then mark the line
applied with the host still holding the lesson: they finish the removal
(or report the host unresolved)."""
from __future__ import annotations

import pytest

from self_learn import execution_evidence, gitops, steward, verbs
from self_learn.overseer import run as overseer_run
from support import git
from test_owned_skill_routes import RID, _placed_in_claude_md_with_a_reconsider_case, _record, _sheet, env  # noqa: F401


class _Crash(BaseException):
    """Stands in for the process dying: nothing below catches it."""


def _crashed_defer(env, tmp_path, monkeypatch, actor, verb="defer"):
    case = _placed_in_claude_md_with_a_reconsider_case(env, tmp_path, actor, verb)
    target = env.root / "CLAUDE.md"
    with monkeypatch.context() as patch:
        def die(*args, **kwargs):
            raise _Crash()
        patch.setattr(verbs, "_retirement_host_phase", die)
        with pytest.raises(_Crash):
            getattr(verbs, verb)(env.home, RID, reconsider_case=case, no_push=True)
    sha = gitops.head_sha(env.home)
    subject = git(env.home, "log", "-1", "--format=%s").stdout.strip()
    # The crash window: the ledger says deferred, the host still holds it.
    assert subject.startswith(f"self-learn: {verb} {RID}")
    assert _record(env.home, RID).status == {"defer": "deferred", "reject": "rejected"}[verb]
    assert f"({RID})" in target.read_text(encoding="utf-8")
    return case, sha, target


def test_crash_window_is_reproduced(env, tmp_path, monkeypatch):
    _crashed_defer(env, tmp_path, monkeypatch, "steward")


def _steward_recover(env, monkeypatch, tmp_path, case, sha, verb="defer"):
    sheet = _sheet(tmp_path, [{"id": RID, "verb": verb}], case=case)
    monkeypatch.setattr(steward, "_committed_receipts", lambda *a, **k: {})
    monkeypatch.setattr(execution_evidence, "validate_manifest_ref", lambda *a, **k: None)
    monkeypatch.setattr(execution_evidence, "find_mutation_commit", lambda *a, **k: sha)
    manifest = {"run_id": "run-0000test", "start_head": sha + "~1"}
    recipe = {"sheet_sha": "a" * 8, "sheet_digest": "b" * 64}
    return steward._recovered_items(env.home, manifest, case, recipe, sheet)


def _overseer_recover(env, monkeypatch, case, sha, verb="defer"):
    monkeypatch.setattr(overseer_run, "_manifest_introduction", lambda *a, **k: sha + "~1")
    monkeypatch.setattr(execution_evidence, "find_mutation_commit", lambda *a, **k: sha)
    # The overseer's sheet names the date it deferred to; its proof check
    # compares that date with the committed record.
    until = str(_record(env.home, RID).deferred_until)
    sheet = (f"version: 1\ncase: {case}\nitems:\n  - id: {RID}\n    verb: {verb}\n"
             + (f"    until: '{until}'\n" if verb == "defer" else ""))
    recipe = {
        "sheet_sha": "a" * 8, "sheet_digest": "b" * 64, "sheet": sheet,
        "items": [{"n": 1, "id": RID, "verb": verb}],
    }
    return overseer_run._mutation_proven_completed(
        env.home, {"run_id": "run-0000test"}, case, recipe, {})


@pytest.mark.parametrize("verb", ["defer", "reject"])
@pytest.mark.parametrize("runner", ["steward", "overseer"])
def test_recovery_finishes_taking_the_placed_line_out(env, tmp_path, monkeypatch, runner, verb):
    case, sha, target = _crashed_defer(env, tmp_path, monkeypatch, runner, verb)
    done = (_steward_recover(env, monkeypatch, tmp_path, case, sha, verb) if runner == "steward"
            else _overseer_recover(env, monkeypatch, case, sha, verb))
    assert done[1].state == "applied", (done[1].state, done[1].detail)
    assert f"({RID})" not in target.read_text(encoding="utf-8")
    # A second recovery of the same item changes nothing more.
    before = target.read_bytes()
    again = (_steward_recover(env, monkeypatch, tmp_path, case, sha, verb) if runner == "steward"
             else _overseer_recover(env, monkeypatch, case, sha, verb))
    assert again[1].state == "applied"
    assert target.read_bytes() == before


@pytest.mark.parametrize("runner", ["steward", "overseer"])
def test_recovery_after_a_completed_defer_changes_nothing(env, tmp_path, monkeypatch, runner):
    """Control: the defer that did finish its host write is recovered as
    applied, and recovery leaves the host bytes alone."""
    case = _placed_in_claude_md_with_a_reconsider_case(env, tmp_path, runner, "defer")
    target = env.root / "CLAUDE.md"
    verbs.defer(env.home, RID, reconsider_case=case, no_push=True)
    sha = git(env.home, "log", "-1", "--format=%H", f"--grep=defer {RID}").stdout.strip()
    before = target.read_bytes()
    assert f"({RID})" not in before.decode()
    done = (_steward_recover(env, monkeypatch, tmp_path, case, sha) if runner == "steward"
            else _overseer_recover(env, monkeypatch, case, sha))
    assert done[1].state == "applied", (done[1].state, done[1].detail)
    assert target.read_bytes() == before


@pytest.mark.parametrize("runner", ["steward", "overseer"])
def test_recovery_that_cannot_read_the_earlier_record_stays_pending(
    env, tmp_path, monkeypatch, runner
):
    """General review 2026-12-04 m3: `_record_before_commit` returned the
    same `None` for "the commit did not touch the lesson" and "it did, but
    its earlier bytes could not be read", and recovery recorded the second
    as `applied` with "host retirement finished" while the placed line was
    still in the host file. Now it is `unresolved-host`, saying what may be
    left there, so the next run retries it."""
    case, sha, target = _crashed_defer(env, tmp_path, monkeypatch, runner)
    real_git = gitops._git

    def unreadable_before(home, *args, **kwargs):
        if args[:1] == ("show",) and str(args[1]).startswith(f"{sha}^:"):
            return real_git(home, "show", f"{sha}^:no-such-path", **kwargs)
        return real_git(home, *args, **kwargs)

    monkeypatch.setattr(gitops, "_git", unreadable_before)
    done = (_steward_recover(env, monkeypatch, tmp_path, case, sha) if runner == "steward"
            else _overseer_recover(env, monkeypatch, case, sha))

    assert done[1].state == "unresolved-host", (done[1].state, done[1].detail)
    assert "could not be read" in (done[1].detail or "")
    assert "may still be in its host file" in (done[1].detail or "")
    assert done[1].evidence != "ledger mutation proven; host retirement finished"
    assert f"({RID})" in target.read_text(encoding="utf-8")  # nothing claimed it left
