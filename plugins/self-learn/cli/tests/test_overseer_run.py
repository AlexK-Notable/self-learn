"""O-3: two-phase overseer runner, parser, report, and journal guards."""

from __future__ import annotations

import argparse
import hashlib
import json
import io
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from self_learn import batch, cases, execution_evidence, gitops, intents, settings, user_model, verbs, worker
from self_learn import reads, report_titles
from self_learn import overseer as overseer_package
from self_learn.invocation import Outcome
from self_learn.ledger_ops import create_record, find_record_path, stamp_proposal, write_proposal
from self_learn.overseer import cli as overseer_cli
from self_learn.overseer import run as overseer_run
from self_learn.records import Record
from support import commit_all, make_behavior, make_home, proposal_dict


def _enabled(monkeypatch):
    real = settings.resolve_setting

    def resolve(home, setting):
        if setting.name == "overseer.enabled":
            return True, "test"
        return real(home, setting)

    monkeypatch.setattr(settings, "resolve_setting", resolve)


def _fake_two_phase(monkeypatch, *, a_turns=2, b_turns=3, secret=False, b_limit=False,
                    secret_file=None):
    calls = []

    def invoke(spec):
        calls.append(spec)
        stage = spec.cwd
        yaml = YAML()
        if spec.label == "phase-s":
            # SK4 (2026-10-31): the third call, skill discovery, between A
            # and B, in its own workspace; it finds nothing here.
            _dump(stage / "skill-candidates.yaml", {"candidates": []})
            return type("SdkLike", (), {
                "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1,
            })()
        if len(calls) == 1:
            with (stage / "selection.yaml").open("w", encoding="utf-8") as fh:
                yaml.dump({"cases": [], "why_these": "none", "why_stopped": "empty"}, fh)
            with (stage / "initial-views.yaml").open("w", encoding="utf-8") as fh:
                yaml.dump({"cases": []}, fh)
            turns = a_turns
        else:
            report_lines = ["# model draft"]
            for heading in (
                "Examined", "Decided in the user's stead", "Hooks", "User model",
                "Catalogue health", "Questions for you", "Refused / could not do",
            ):
                report_lines.extend([f"## {heading}", "- none"])
            if secret:
                report_lines.append("token = ghp_abcdefghijklmnopqrstuvwxyz123456")
            (stage / "report.md").write_text("\n".join(report_lines) + "\n", encoding="utf-8")
            if secret_file is not None:
                (stage / secret_file).write_text(
                    "token = ghp_abcdefghijklmnopqrstuvwxyz123456\n", encoding="utf-8"
                )
            for name, data in (
                ("sheet.yaml", {"version": 1, "items": []}),
                ("findings.yaml", {"findings": []}),
                ("questions.yaml", {"questions": []}),
                ("user-model-delta.yaml", {"updates": []}),
            ):
                with (stage / name).open("w", encoding="utf-8") as fh:
                    yaml.dump(data, fh)
            turns = b_turns
            if b_limit:
                return _turn_limited()
        return type("SdkLike", (), {
            "ok": True, "rc": 0, "stdout": "", "detail": "",
            "failure": None, "turns": turns,
        })()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)
    return calls


def _dump(path, data):
    stream = io.StringIO()
    YAML().dump(data, stream)
    path.write_text(stream.getvalue(), encoding="utf-8")


def _seed_parked_hook(home, tmp_path):
    rid = "lrn-0a0b0c0d"
    create_record(home, make_behavior(record_id=rid))
    write_proposal(
        home,
        rid,
        proposal_dict(
            destination="hook",
            alternates=["skill-md"],
            hook={
                "tools": ["Edit"],
                "path_regex": r"\.storage/",
                "deny_message": "stop first",
            },
            examples={
                "allow": [
                    {"tool_name": "Edit", "tool_input": {"file_path": "/ok.yaml"}},
                    {"tool_name": "Edit", "tool_input": {"file_path": "/notes.md"}},
                ],
                "deny": [
                    {"tool_name": "Edit", "tool_input": {"file_path": "/.storage/x"}},
                    {"tool_name": "Edit", "tool_input": {"file_path": "/x/.storage/y"}},
                ],
            },
        ),
    )
    stamp_proposal(home, rid)
    commit_all(home, "hook seed")
    path = tmp_path / "parked.yaml"
    _dump(path, {
        "kind": "parked", "trigger": "nightly", "outcome": "parked",
        "records": [rid], "scope": "skill:s", "question": "activate this hook?",
        "parked_for": "overseer", "parked_reason": "hook",
        "evidence": [{"ref": f"record:{rid}", "quote": "status: pending"}],
        "decision": {"verb": "parked", "because": "delegated decision", "confidence": "provisional"},
    })
    return rid, cases.record(home, path, actor="steward")


def _fake_hook_phases(
    monkeypatch, rid, parked, *, extra_refusal=False, extra_apply_refusal=False,
    close_call=False,
):
    """``extra_refusal`` adds an item whose PREVIEW says would-refuse
    (`undefer` of a lesson that is pending): the overseer no longer applies
    such an item. ``extra_apply_refusal`` adds item 2, a `reject` of the same
    lesson, which previews would-apply (the lesson is pending when previewed)
    and is refused only AT APPLY, after item 1 has routed it: the shape every
    test of an apply-time refusal needs (S-101)."""
    calls = []

    def invoke(spec):
        calls.append(spec)
        stage = spec.cwd
        if len(calls) == 1:
            _dump(stage / "selection.yaml", {"cases": [], "why_these": "parked intake", "why_stopped": "none blind"})
            _dump(stage / "initial-views.yaml", {"cases": []})
        else:
            headings = [
                "Examined", "Decided in the user's stead", "Hooks", "User model",
                "Catalogue health", "Questions for you", "Refused / could not do",
            ]
            (stage / "report.md").write_text(
                "# draft\n" + "\n".join(f"## {h}\n- none" for h in headings) + "\n",
                encoding="utf-8",
            )
            _dump(stage / "findings.yaml", {"findings": []})
            _dump(stage / "questions.yaml", {"questions": []})
            _dump(stage / "user-model-delta.yaml", {"updates": []})
            _dump(stage / "case-hook.yaml", {
                "kind": "resolution", "trigger": "nightly", "outcome": "route",
                "records": [rid], "scope": "skill:s", "question": "activate this hook?",
                "supersedes": parked,
                "evidence": [{"ref": f"record:{rid}", "quote": "status: pending"}],
                "decision": {"verb": "route", "because": "guard is specific", "confidence": "settled"},
            })
            items = [
                {
                    "id": rid,
                    "verb": "route",
                    "dest": "hook",
                    **({"close_call": True} if close_call else {}),
                }
            ]
            if extra_refusal:
                items.append({"id": rid, "verb": "undefer"})
            if extra_apply_refusal:
                items.append({"id": rid, "verb": "reject"})
            _dump(stage / "sheet-hook.yaml", {"version": 1, "items": items})
        return type("SdkLike", (), {
            "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1,
        })()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)


def _seed_decided_case(home, tmp_path):
    rid = "lrn-01020304"
    create_record(home, make_behavior(record_id=rid))
    commit_all(home, "record seed")
    path = tmp_path / "decided.yaml"
    _dump(path, {
        "kind": "resolution", "trigger": "nightly", "outcome": "reject",
        "records": [rid], "scope": "skill:s", "question": "keep this lesson?",
        "evidence": [{"ref": f"record:{rid}", "quote": "status: pending"}],
        "decision": {"verb": "reject", "because": "too narrow", "confidence": "settled"},
    })
    return rid, cases.record(home, path, actor="steward")


def _fake_selected_phases(monkeypatch, case_id):
    calls = []

    def invoke(spec):
        calls.append(spec)
        stage = spec.cwd
        if len(calls) == 1:
            _dump(stage / "selection.yaml", {"cases": [{"id": case_id}], "why_these": "oldest", "why_stopped": "one was clear"})
            _dump(stage / "initial-views.yaml", {"cases": [{
                "id": case_id, "what_i_would_do": "reject", "why": "narrow",
                "what_evidence_decides_it": "record evidence", "confidence": "clear",
            }]})
        else:
            headings = [
                "Examined", "Decided in the user's stead", "Hooks", "User model",
                "Catalogue health", "Questions for you", "Refused / could not do",
            ]
            (stage / "report.md").write_text(
                "# draft\n" + "\n".join(f"## {h}\n- none" for h in headings) + "\n",
                encoding="utf-8",
            )
            _dump(stage / "sheet.yaml", {"version": 1, "items": []})
            _dump(stage / "findings.yaml", {"findings": [{"case": case_id, "kind": "examined", "text": "decision held"}]})
            _dump(stage / "questions.yaml", {"questions": []})
            _dump(stage / "user-model-delta.yaml", {"updates": []})
        return type("SdkLike", (), {
            "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1,
        })()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)


def _fake_hook_reconsider_phases(monkeypatch, rid, parked):
    def invoke(spec):
        stage = spec.cwd
        if spec.label == "phase-a":
            _dump(stage / "selection.yaml", {"cases": [], "why_these": "parked intake", "why_stopped": "none blind"})
            _dump(stage / "initial-views.yaml", {"cases": []})
        else:
            headings = [
                "Examined", "Decided in the user's stead", "Hooks", "User model",
                "Catalogue health", "Questions for you", "Refused / could not do",
            ]
            (stage / "report.md").write_text(
                "# draft\n" + "\n".join(f"## {h}\n- none" for h in headings) + "\n",
                encoding="utf-8",
            )
            _dump(stage / "findings.yaml", {"findings": []})
            _dump(stage / "questions.yaml", {"questions": []})
            _dump(stage / "user-model-delta.yaml", {"updates": []})
            _dump(stage / "case-reconsider.yaml", {
                "kind": "reconsider", "trigger": "reconsider", "outcome": "reject",
                "records": [rid], "scope": "skill:s", "question": "correct hook route?",
                "supersedes": parked,
                "evidence": [{"ref": f"record:{rid}", "quote": "status: routed"}],
                "decision": {"verb": "reject", "because": "route was wrong", "confidence": "settled"},
            })
            _dump(stage / "sheet-reconsider.yaml", {
                "version": 1, "items": [{"id": rid, "verb": "reject"}],
            })
        return type("SdkLike", (), {
            "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1,
        })()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)


def test_stop_precedes_invocation(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    target = home / "example"
    with intents.ledger_write(home):
        pending = intents.begin(home, "example", [target], "example interrupted write")
        target.write_text("completed value")
        intents.complete(pending)
        target.write_text("other value")
    called = []
    monkeypatch.setattr(overseer_run.invocation, "write_session", lambda spec: called.append(spec))
    result = overseer_run.run(home, dry_run=True, no_push=True)
    assert result.status == "stopped"
    assert result.code == 6
    assert called == []


def test_two_invocations_are_blind_then_full(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _rid, case_id = _seed_decided_case(home, tmp_path)
    _fake_selected_phases(monkeypatch, case_id)
    calls: list[object] = []
    real_invoke = overseer_run.invocation.write_session

    def capture(spec):
        calls.append(spec)
        return real_invoke(spec)

    monkeypatch.setattr(overseer_run.invocation, "write_session", capture)
    result = overseer_run.run(home, dry_run=True, no_push=True)
    assert result.status == "dry-run"
    # SK4 (2026-10-31): three calls -- phase A, phase S (skill discovery,
    # which never reads the steward's rationale either), phase B.
    assert [spec.label for spec in calls] == ["phase-a", "phase-s", "phase-b"]
    assert "steward rationale" not in calls[0].prompt.lower()
    assert "steward rationale" not in calls[1].prompt.lower()
    assert "steward rationale" in calls[-1].prompt.lower()
    assert calls[0].surface == calls[-1].surface == "overseer"
    assert calls[0].cwd.name == "overseer"
    assert calls[0].containment.allowed_tools == "Read,Grep,Glob,Write,Edit"
    assert calls[0].containment.disallowed_tools == "Bash"
    blind_view = calls[0].cwd / "blind" / f"{case_id}.md"
    assert "## Decision" not in blind_view.read_text(encoding="utf-8")


def test_no_push_is_read_once_at_the_run_boundary(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _fake_two_phase(monkeypatch)
    reads = []

    def requested():
        reads.append(True)
        return True

    monkeypatch.setattr(overseer_run.worker, "no_push_requested", requested)
    result = overseer_run.run(home, dry_run=True, no_push=None)
    assert result.status == "dry-run"
    assert reads == [True]


def test_phase_a_timeout_never_starts_b(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    calls = []

    def timeout(spec):
        calls.append(spec)
        return Outcome(False, None, "", "deadline", "timeout")

    monkeypatch.setattr(overseer_run.invocation, "write_session", timeout)
    result = overseer_run.run(home, dry_run=True, no_push=True)
    assert result.status == "timed-out"
    assert result.code == 1
    assert len(calls) == 1
    assert not (home / "overseer").exists()


@pytest.mark.parametrize("guard", [0, 1, 2])
def test_a_guard_below_the_three_model_calls_a_run_makes_holds_before_any_call(
    tmp_path, monkeypatch, guard
):
    """S-66: "About 50 model calls per run is a runaway guard." A run makes
    three (phase A, phase S, then phase B; two before SK4, 2026-10-31); a
    guard that cannot admit them all holds the run before the first, so no
    call is spent on output that could never be applied, and nothing is
    committed."""
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_OVERSEER_MAX_MODEL_CALLS", str(guard))
    calls = _fake_two_phase(monkeypatch)
    result = overseer_run.run(home, dry_run=True, no_push=True)
    assert result.status == "runaway"
    assert result.code == 1
    assert result.model_calls == 0
    assert calls == []
    assert not (home / "overseer").exists()


def test_a_guard_of_exactly_three_admits_a_complete_run(tmp_path, monkeypatch):
    """Positive control for the hold above: the boundary value runs every
    phase (three calls since SK4, 2026-10-31)."""
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_OVERSEER_MAX_MODEL_CALLS", "3")
    calls = _fake_two_phase(monkeypatch)
    result = overseer_run.run(home, dry_run=True, no_push=True)
    assert result.status == "dry-run"
    assert result.model_calls == 3
    assert len(calls) == 3


def test_a_phase_a_that_called_many_tools_goes_on_to_phase_b(tmp_path, monkeypatch):
    """The first real overseer run (2026-09-24, run 70938b8e): phase A read
    its 46 blind cases in eight model responses, reported `num_turns` 53 --
    Claude Code's count advances once per tool result -- and was discarded
    as a runaway against the guard of 50 before phase B. A session that
    ended normally is judged on its files; the guard counts model calls."""
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    calls = _fake_two_phase(monkeypatch, a_turns=53, b_turns=500)
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert result.status == "applied", result
    assert result.model_calls == 3  # A, S (SK4, 2026-10-31), B
    assert len(calls) == 3
    assert overseer_run._committed_failure_notes(home, _this_week()) == []


def _turn_limited(detail="Reached maximum number of turns (80)", subtype="error_max_turns"):
    """A session Claude Code itself stopped: a FAILED call whose result
    subtype says so (the shape `SdkOutcome` carries since 5ea7df8)."""
    return type("SdkLike", (), {
        "ok": False, "rc": 1, "stdout": "", "detail": detail,
        "failure": "exit", "turns": 81, "result_subtype": subtype,
    })()


@pytest.mark.parametrize(
    ("subtype", "kind"), [("error_max_turns", "turns"), (None, "exit")],
)
def test_phase_a_stopped_at_claude_codes_turn_limit_is_a_turns_failure(
    tmp_path, monkeypatch, subtype, kind
):
    """`turns` means Claude Code stopped the session at its own limit and
    said so; any other failed call keeps its transport kind."""
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    calls = []

    def invoke(spec):
        calls.append(spec)
        return _turn_limited(subtype=subtype)

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert result.status == "refused"
    assert len(calls) == 1
    notes = overseer_run._committed_failure_notes(home, _this_week())
    assert len(notes) == 1
    text = (home / notes[0]).read_text(encoding="utf-8")
    assert f"- failure: {kind}\n" in text, text
    assert "Reached maximum number of turns (80)" in text, text


def test_coverage_precedes_uncapped_parked_intake(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _fake_two_phase(monkeypatch)
    _enabled(monkeypatch)
    parked = [{"case": f"case-{n:08x}", "superseded_by": None} for n in range(75)]
    captured = []
    real_list = overseer_run.cases.list_cases

    def listed(given_home, **kwargs):
        if kwargs.get("parked_for") == "overseer":
            assert (overseer_run.workspace_dir(home) / "coverage.yaml").is_file()
            assert (home / "overseer" / "coverage.yaml").is_file()
            if kwargs.get("only_ok") is not True:
                # E3b fold (gate R1): the pair loop reads `cases.held_lessons`,
                # whose `tampered_parked` half lists every parked case to find
                # the ones failing their freeze hash; none here. The queue
                # itself must still come from the verified read (below).
                return []
            return parked
        return real_list(given_home, **kwargs)

    monkeypatch.setattr(overseer_run.cases, "list_cases", listed)
    monkeypatch.setattr(
        overseer_run,
        "_full_inputs",
        lambda home, stage, selected, parked_rows, **_: captured.extend(parked_rows) or {},
    )
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert result.status == "applied"
    assert captured == parked


def test_failed_activation_hook_line_names_the_record_once(tmp_path, monkeypatch):
    """Observed by hand 2026-09-14: O-2b's failure text already leads with the record id,
    and the runner prefixed it again ("lrn-…: lrn-…: routed … but activation failed").
    A foreign file at the hook's symlink path makes activation refuse."""
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    claude_dir = tmp_path / "claude"
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(claude_dir))
    (claude_dir / "hooks").mkdir(parents=True)
    (claude_dir / "settings.json").write_bytes(b'{"existing": true}\n')
    foreign = claude_dir / "hooks" / f"self-learn-{rid.removeprefix('lrn-')}-about-to-edit-storage.sh"
    foreign.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    monkeypatch.setattr(overseer_run.notify, "send", lambda *args: None)
    (home / "config.yaml").write_text("overseer:\n  hook_activation: true\n", encoding="utf-8")
    commit_all(home, "enable hook activation")

    overseer_run.run(home, dry_run=False, no_push=True)

    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    hooks = report.split("## Hooks\n", 1)[1].split("\n## User model", 1)[0]
    assert "activation failed" in hooks, "positive control: the failure line is present"
    assert hooks.startswith(f"- {rid}: routed"), hooks
    assert f"{rid}: {rid}:" not in hooks


def test_phase_b_stopped_at_claude_codes_turn_limit_applies_nothing(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _fake_two_phase(monkeypatch)
    real = overseer_run.invocation.write_session

    def invoke(spec):
        outcome = real(spec)
        return _turn_limited() if spec.label == "phase-b" else outcome

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)
    applied = []
    monkeypatch.setattr(overseer_run.batch, "run", lambda *a, **kw: applied.append((a, kw)))
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert result.status == "refused"
    assert result.model_calls == 3  # A, S (SK4, 2026-10-31), B
    assert applied == []
    notes = overseer_run._committed_failure_notes(home, _this_week())
    assert len(notes) == 1
    assert "- failure: turns\n" in (home / notes[0]).read_text(encoding="utf-8")


@pytest.mark.parametrize("gate", [False, True])
def test_hook_route_obeys_current_gate_and_writes_case_receipt(tmp_path, monkeypatch, gate):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    claude_dir = tmp_path / "claude"
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(claude_dir))
    claude_dir.mkdir()
    settings_path = claude_dir / "settings.json"
    original_settings = b'{"existing": true}\n'
    settings_path.write_bytes(original_settings)
    notices = []
    monkeypatch.setattr(
        overseer_run.notify,
        "send",
        lambda actual_home, cue, summary, ids: notices.append(
            (actual_home, cue, summary, ids)
        ),
    )
    if gate:
        (home / "config.yaml").write_text("overseer:\n  hook_activation: true\n", encoding="utf-8")
        commit_all(home, "enable hook activation")

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "applied"
    assert result.applied == 1
    assert len(notices) == 1
    assert notices[0][1] == ("hook-activated" if gate else "routine")
    assert notices[0][3][0] == rid
    if not gate:
        assert settings_path.read_bytes() == original_settings
    else:
        links = list((claude_dir / "hooks").iterdir())
        assert len(links) == 1
        assert links[0].is_symlink()
    successors = [row for row in cases.list_cases(home, only_ok=True) if row.get("supersedes") == parked]
    assert len(successors) == 1
    view = cases.show(home, successors[0]["case"], evidence_only=False)
    assert "sheet-hook.yaml" in view.sections["Application"]
    final_report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    if not gate:
        assert "delegated" in final_report
        assert "switched off" in final_report
    sheet_rows = [row for row in overseer_run.read_journal(home) if row.get("status") == "sheet"]
    assert len(sheet_rows) == 1
    assert len(sheet_rows[0]["sheet_sha"]) == 8
    assert sheet_rows[0]["stopped"] == 0
    record_path = next(home.glob(f"skills/*/resolved/{rid}.md"))
    assert "By: overseer" in __import__("subprocess").run(
        ["git", "-C", str(home), "log", "--format=%B", "--", str(record_path.relative_to(home))],
        check=True, capture_output=True, text=True,
    ).stdout


def test_close_call_sheet_metadata_raises_the_coalesced_cue(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked, close_call=True)
    notices = []
    monkeypatch.setattr(
        overseer_run.notify,
        "send",
        lambda actual_home, cue, summary, ids: notices.append((cue, ids)),
    )
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert result.status == "applied"
    assert notices == [("close-call", [rid])]


def test_dry_run_preview_reports_sheet_apply_and_refusal_counts(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _fake_hook_phases(monkeypatch, rid, parked, extra_refusal=True)
    result = overseer_run.run(home, dry_run=True, no_push=True)
    text = Path(result.report).read_text(encoding="utf-8")
    assert result.status == "dry-run"
    assert "- Dry-run preview: 1 sheet(s); 1 would apply; 1 would refuse" in text


def test_secret_scan_names_files_and_applies_nothing(tmp_path, monkeypatch):
    # REWRITTEN 2026-09-28 (follow-up 3): a hit in report.md now costs the
    # report's text, not the run, so the whole-run refusal is exercised by
    # a hit in a stage file outside the pairs and the three output files.
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _fake_two_phase(monkeypatch, secret_file="notes.md")
    applied = []
    notices = []
    notice_lock_states = []
    monkeypatch.setattr(overseer_run.batch, "run", lambda *a, **kw: applied.append((a, kw)))

    def notified(actual_home, cue, summary, ids):
        notices.append((actual_home, cue, summary, ids))
        notice_lock_states.append(str(gitops.commit_lock_path(home)) in gitops._held_locks)

    monkeypatch.setattr(overseer_run.notify, "send", notified)
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert result.status == "refused"
    assert result.code == 1
    assert applied == []
    assert not (home / "overseer" / "latest-report.md").exists()
    report = Path(result.report).read_text(encoding="utf-8")
    assert "notes.md" in report
    assert "ghp_" not in report
    assert notices == [
        (home, "routine", "overseer refused: secret-hit notes.md", [result.run])
    ]
    assert notice_lock_states == [False]
    assert overseer_run.read_journal(home)[-1]["reason"] == "secret-hit notes.md"


def test_report_is_written_before_notification(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _fake_two_phase(monkeypatch)
    observed = []

    def send(actual_home, cue, summary, ids):
        observed.append(
            (
                actual_home == home,
                cue,
                (home / "overseer" / "latest-report.md").is_file(),
                str(gitops.commit_lock_path(home)) in gitops._held_locks,
            )
        )

    monkeypatch.setattr(overseer_run.notify, "send", send)
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert result.status == "applied"
    assert observed == [(True, "routine", True, False)]
    pending, damaged = report_titles.inventory(home, automatic=True)
    assert not damaged and [edition.run for edition in pending] == [result.run]
    assert not os.path.islink(home / "overseer" / "latest-report.md")
    cached = overseer_run.last_run_iso_from_cache(worker.cache_dir(home))
    assert cached == overseer_run.status(home)["last_run_at"]


def test_report_names_sample_and_examined_observation_lands(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _rid, case_id = _seed_decided_case(home, tmp_path)
    _enabled(monkeypatch)
    _fake_selected_phases(monkeypatch, case_id)
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert result.status == "applied"
    text = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    assert case_id in text
    view = cases.show(home, case_id, evidence_only=False)
    assert "examined" in view.sections["Later observations"]
    assert "the user-model delta leg lands in a later unit" not in text


def test_disabled_is_success_without_invocation(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    called = []
    monkeypatch.setattr(overseer_run.invocation, "write_session", lambda spec: called.append(spec))
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert (result.status, result.code, called) == ("disabled", 0, [])


def test_enabled_setting_is_config_only_and_defaults_false(tmp_path):
    setting = settings.by_name("overseer.enabled")
    assert setting.env_var is None
    assert setting.kind == "bool"
    assert settings.resolve_setting(tmp_path, setting) == (False, "default")


def test_cli_parser_surface_and_disabled_line(tmp_path, monkeypatch, capsys):
    home = make_home(tmp_path)
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    overseer_cli.add_parser(sub)
    args = parser.parse_args(["overseer", "run"])
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    code = overseer_cli.dispatch(args)
    assert code == 0
    assert capsys.readouterr().out == "self-learn overseer: disabled\n"


def test_status_reads_jsonl_journal(tmp_path):
    home = make_home(tmp_path)
    path = overseer_run.journal_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"status": "applied", "run": "12345678"}) + "\n")
    assert overseer_run.status(home)["last"]["run"] == "12345678"


def test_o4_text_status_falls_back_to_committed_coverage_last_run(
    tmp_path, monkeypatch, capsys
):
    home = make_home(tmp_path)
    coverage = home / "overseer" / "coverage.yaml"
    coverage.parent.mkdir(parents=True, exist_ok=True)
    _dump(coverage, {"version": 1, "last_run_at": "2026-09-14T16:00:00Z"})
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    overseer_cli.add_parser(sub)
    args = parser.parse_args(["overseer", "status"])
    monkeypatch.setattr(overseer_cli, "resolve_home", lambda: home)
    assert overseer_cli.dispatch(args) == 0
    assert "last run 2026-09-14T16:00:00Z" in capsys.readouterr().out


def test_report_lookup_by_date(tmp_path):
    home = make_home(tmp_path)
    directory = home / "overseer"
    directory.mkdir()
    report = directory / "2026-09-14-report.md"
    report.write_text("hello\n", encoding="utf-8")
    assert overseer_run.report(home, date="2026-09-14") == "hello\n"


def test_exit_decision_keeps_refused_partial_and_stop_distinct():
    assert overseer_run._worst_code([1], any_applied=False) == 1
    assert overseer_run._worst_code([0, 1], any_applied=True) == 8
    assert overseer_run._worst_code([6], any_applied=False) == 6


def test_write_stage_refuses_outside_stage_before_mkdir(tmp_path):
    stage = tmp_path / "stage"
    outside = tmp_path / "ledger" / "outside.md"
    with pytest.raises(overseer_run.OverseerError, match="outside overseer stage"):
        overseer_run._write_stage(stage, outside, "nope\n")
    assert not outside.exists()
    assert not outside.parent.exists()
    inside = stage / "inside.md"
    overseer_run._write_stage(stage, inside, "yes\n")
    assert inside.read_text(encoding="utf-8") == "yes\n"


def test_hook_reconsider_refusal_is_committed_and_not_retried(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    rid = "lrn-0f0e0d0c"
    create_record(home, make_behavior(record_id=rid))
    # Until 2026-10-06 this lesson was routed to `reference`; a reconsider
    # reject now takes one off its shelf (test_reconsider_off_shelf.py), so
    # the refusal this test recovers from is the hook half's.
    from test_route_hook import hook_proposal

    write_proposal(home, rid, hook_proposal())
    stamp_proposal(home, rid)
    commit_all(home, "hook seed")
    verbs.route(home, rid, no_push=True)
    assert (Record.from_path(find_record_path(home, rid)).routing or {}).get("destination") == "hook"
    record_path = find_record_path(home, rid)
    before = record_path.read_bytes()
    parked_stage = tmp_path / "parked-hook.yaml"
    _dump(parked_stage, {
        "kind": "parked", "trigger": "nightly", "outcome": "parked",
        "records": [rid], "scope": "skill:s", "question": "correct hook route?",
        "parked_for": "overseer", "parked_reason": "authority-unclear",
        "evidence": [{"ref": f"record:{rid}", "quote": "status: routed"}],
        "decision": {"verb": "parked", "because": "needs review", "confidence": "provisional"},
    })
    parked = cases.record(home, parked_stage, actor="steward")
    _enabled(monkeypatch)
    _fake_hook_reconsider_phases(monkeypatch, rid, parked)
    calls = []
    real_run = overseer_run.batch.run

    def counted(*args, **kwargs):
        calls.append((args, kwargs))
        return real_run(*args, **kwargs)

    monkeypatch.setattr(overseer_run.batch, "run", counted)
    result = overseer_run.run(home, dry_run=False, no_push=True)
    message = (
        f"reject {rid}: a reconsider correction of a routed 'hook'-destination "
        "record is not supported here"
    )
    text = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    # 2026-10-05 (the gate's risk 2): the reconsider's preview already
    # refuses its one line, so the pair is dropped at phase B -- never
    # recorded, never applied -- and the parked case stays open for a
    # better decision instead of being consumed by one that changes
    # nothing. The verb's own refusal text still reaches "Refused / could
    # not do", in the drop line. (Until 2026-10-05 the case was recorded,
    # superseded the parked case, and its one line was refused at apply;
    # until 2026-09-22 that refusal also halted the sheet.)
    assert result.status == "applied" and result.decisions_dropped == 1
    assert execution_evidence.read_manifest(home, result.run)["status"] == "complete"
    refused_section = text.partition("## Refused / could not do")[2]
    assert "case-reconsider.yaml: dropped with sheet-reconsider.yaml" in refused_section
    assert message in refused_section
    assert len(calls) == 0
    assert cases.show(home, parked, evidence_only=False).frontmatter.get("superseded_by") is None
    assert record_path.read_bytes() == before
    assert not __import__("subprocess").run(
        ["git", "-C", str(home), "status", "--porcelain"], check=True,
        capture_output=True, text=True,
    ).stdout
    assert __import__("subprocess").run(
        ["git", "-C", str(home), "log", "-1", "--format=%B", "--", "overseer/latest-report.md"],
        check=True, capture_output=True, text=True,
    ).stdout
    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("refusal recovery must not invoke the model"),
    )
    recovered = overseer_run.run(home, dry_run=False, no_push=True)
    assert recovered.status == "held-week-done", "nothing left to resume, nothing re-dispatched"
    assert len(calls) == 0
    assert execution_evidence.read_manifest(home, result.run)["status"] == "complete"


def test_run_exit_8_when_a_sheet_applies_and_refuses(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked, extra_apply_refusal=True)
    fake = batch.BatchResult(
        items=[
            batch.ItemResult(n=1, id=rid, verb="route", rc=0, state="applied"),
            batch.ItemResult(n=2, id=rid, verb="reject", rc=1, state="refused", detail="refused"),
        ],
        process_code=1, sheet_sha="01234567", actor="overseer",
    )
    monkeypatch.setattr(overseer_run.batch, "run", lambda *args, **kwargs: fake)
    monkeypatch.setattr(overseer_run.batch, "write_receipt", lambda *args, **kwargs: {})
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert (result.code, result.status, result.applied, result.refused) == (8, "partial", 1, 1)


def test_failed_boundary_push_keeps_applied_status_and_records_failure(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    fake = batch.BatchResult(
        items=[batch.ItemResult(n=1, id=rid, verb="route", rc=0, state="applied")],
        process_code=0, sheet_sha="01234567", actor="overseer",
    )
    monkeypatch.setattr(overseer_run.batch, "run", lambda *args, **kwargs: fake)
    monkeypatch.setattr(overseer_run.batch, "write_receipt", lambda *args, **kwargs: {})
    push = verbs.PushReport(entries=[(home, gitops.PushResult(ok=False, detail="offline"))])
    monkeypatch.setattr(overseer_run.verbs, "push_pending", lambda given_home: push)
    result = overseer_run.run(home, dry_run=False, no_push=False)
    text = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    assert (result.code, result.status) == (3, "applied")
    assert "push: failed (3)" in text
    # 2026-09-28: the post-run recompile's row (the route applied) now
    # follows the run's own row, so the run's row is found by its key.
    rows = [row for row in overseer_run.read_journal(home) if "push" in row]
    assert rows and rows[-1]["push"] == "push: failed (3)"


def test_a_long_model_report_is_kept_whole_and_the_runner_says_how_long(tmp_path):
    """2026-09-24: the 60-line figure is guidance, not a limit. The model's
    prose is never truncated to fit (it used to be), and a report that ran
    over the guide gets one runner line saying so."""
    path = tmp_path / "report.md"
    headings = [
        "Examined", "Decided in the user's stead", "Hooks", "User model",
        "Catalogue health", "Questions for you", "Refused / could not do",
    ]
    lines = ["# draft"]
    for heading in headings:
        lines.extend([f"## {heading}", "- model prose"])
    lines.extend(f"- more model prose {n}" for n in range(70 - len(lines)))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    text = overseer_run._finalize_model_report(
        path, date="2026-09-14", run_id="12345678", model="m", selected=(),
        population_count=0, excluded=0, model_calls=2, guard=50,
        refusals=["first refusal", "second refusal"],
    )
    for line in lines[1:]:
        assert line in text.splitlines(), line
    assert "truncated" not in text
    refused = text.split("## Refused / could not do\n", 1)[1]
    assert "- report: ran to 70 lines (guide is 60)" in refused
    assert "- first refusal" in refused and "- second refusal" in refused

    # Positive control: a report inside the guide gets no such line.
    path.write_text("\n".join(lines[:15]) + "\n", encoding="utf-8")
    short = overseer_run._finalize_model_report(
        path, date="2026-09-14", run_id="12345678", model="m", selected=(),
        population_count=0, excluded=0, model_calls=2, guard=50, refusals=[],
    )
    assert "ran to" not in short


def test_runner_added_lines_remove_bare_none_placeholders(tmp_path):
    path = tmp_path / "report.md"
    headings = [
        "Examined", "Decided in the user's stead", "Hooks", "User model",
        "Catalogue health", "Questions for you", "Refused / could not do",
    ]
    path.write_text(
        "# draft\n" + "\n".join(f"## {heading}\n- none" for heading in headings) + "\n",
        encoding="utf-8",
    )
    text = overseer_run._finalize_model_report(
        path, date="2026-09-14", run_id="12345678", model="m", selected=(),
        population_count=0, excluded=0, model_calls=2, guard=50,
        refusals=[], hooks=["lrn-0123abcd: route applied"],
        user_model_lines=["um-abcd: add applied"],
    )
    hooks = text.split("## Hooks\n", 1)[1].split("\n## User model", 1)[0]
    model = text.split("## User model\n", 1)[1].split("\n## Catalogue health", 1)[0]
    assert hooks == "- lrn-0123abcd: route applied"
    # S-117: the runner's one line on correcting a reading.
    assert model == f"- um-abcd: add applied\n- {overseer_run.READING_CORRECTION_LINE}"


def test_runner_template_refused_section_has_no_placeholder_beside_a_reason():
    """The runner-owned template (refused runs, partial runs) must not print the
    run-level reason and then a '- none'.  Positive control: no reason, no refusals
    keeps the placeholder."""
    kwargs = dict(date="2026-09-14", run_id="12345678", model="m", selected=(),
                  population_count=0, excluded=0, model_calls=2, guard=50)
    quiet = overseer_run._report_text(**kwargs)
    assert quiet.split("## Refused / could not do\n", 1)[1].strip() == "- none"
    refused = overseer_run._report_text(**kwargs, reason="sheet-1.yaml: item 1 close_call must be boolean")
    section = refused.split("## Refused / could not do\n", 1)[1].strip()
    assert section == "- sheet-1.yaml: item 1 close_call must be boolean"
    both = overseer_run._report_text(**kwargs, reason="run ended early", refused=["item 2 refused"])
    assert both.split("## Refused / could not do\n", 1)[1].strip() == "- run ended early\n- item 2 refused"


def test_examined_and_refused_sections_lose_the_placeholder_too(tmp_path):
    """Observed by hand 2026-09-14: the runner's facts and refusals were followed by the
    model's own "- none".  Positive control first: the runner-written lines are present."""
    path = tmp_path / "report.md"
    headings = [
        "Examined", "Decided in the user's stead", "Hooks", "User model",
        "Catalogue health", "Questions for you", "Refused / could not do",
    ]
    path.write_text(
        "# draft\n" + "\n".join(f"## {heading}\n- none" for heading in headings) + "\n",
        encoding="utf-8",
    )
    text = overseer_run._finalize_model_report(
        path, date="2026-09-14", run_id="12345678", model="m", selected=("case-1",),
        population_count=1, excluded=0, model_calls=2, guard=50,
        refusals=["sheet-1.yaml: item 1 close_call must be boolean"], hooks=[],
        user_model_lines=[],
    )
    examined = text.split("## Examined\n", 1)[1].split("\n## Decided", 1)[0]
    refused = text.split("## Refused / could not do\n", 1)[1].strip()
    assert "- Model calls this run: 2 of the runaway guard 50" in examined
    assert "- none" not in examined
    assert refused == "- sheet-1.yaml: item 1 close_call must be boolean"
    decided = text.split("## Decided in the user's stead\n", 1)[1].split("\n## Hooks", 1)[0]
    assert decided == "- none", "a section the runner leaves alone keeps its placeholder"


def test_late_finalize_failure_after_apply_is_partial_and_finishes_intent(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    monkeypatch.setattr(
        overseer_run, "_finalize_model_report",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            overseer_run.OverseerError("report.md: code-owned facts make the report exceed 60 lines")
        ),
    )
    result = overseer_run.run(home, dry_run=False, no_push=True)
    report = home / "overseer" / "latest-report.md"
    dated_reports = list((home / "overseer").glob("????-??-??-report.md"))
    assert (result.status, result.code, result.applied) == ("partial", 8, 1)
    assert report.is_file()
    assert len(dated_reports) == 1
    assert "run ended early: report.md: code-owned facts make the report exceed 60 lines" in report.read_text(encoding="utf-8")
    recovered = intents.recover(home)
    assert not recovered.stopped
    assert recovered.restored == []
    assert overseer_run.status(home)["last_run_at"] is not None


def test_receipt_failure_after_applied_sheet_retries_and_stays_partial(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    real_receipt = overseer_run.batch.write_receipt
    calls = []

    def write_then_raise(*args, **kwargs):
        calls.append(True)
        receipt = real_receipt(*args, **kwargs)
        if len(calls) == 1:
            raise RuntimeError("receipt postcondition failed")
        return receipt

    monkeypatch.setattr(overseer_run.batch, "write_receipt", write_then_raise)
    result = overseer_run.run(home, dry_run=False, no_push=True)
    successor = next(row["case"] for row in cases.list_cases(home, only_ok=True) if row.get("supersedes") == parked)
    application = cases.show(home, successor, evidence_only=False).sections["Application"]
    assert (result.status, result.code, result.applied) == ("partial", 8, 1)
    assert len(calls) == 2
    assert "sheet-hook.yaml" in application


def test_invalid_raw_report_refuses_before_any_decision_and_leaves_a_trace(
    tmp_path, monkeypatch
):
    """Rewritten for S-68 A15 (2026-09-19).  It used to assert that NOTHING
    under `overseer/` existed after an invalid raw report.  A staged-output
    schema failure is a retryable failed attempt under ruling 1, and A15
    requires every failed attempt to leave a COMMITTED trace with its real
    reason — a week lost to a validator was previously invisible in the
    ledger.  Everything the test actually guarded is kept and named: no
    decision applied, no coverage advance, no published report, clean tree."""
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _fake_two_phase(monkeypatch)
    real_invoke = overseer_run.invocation.write_session

    def headless(spec):
        # 2026-09-24: length no longer refuses. 2026-09-26: a MISSING or
        # misordered heading is repaired (test_report_headings.py); a heading
        # written twice cannot be, and still refuses (structure, not size).
        outcome = real_invoke(spec)
        if spec.label == "phase-b":
            report = spec.cwd / "report.md"
            report.write_text(
                report.read_text(encoding="utf-8").replace(
                    "## Hooks\n", "## Hooks\n- one\n## Hooks\n"
                ),
                encoding="utf-8",
            )
        return outcome

    monkeypatch.setattr(overseer_run.invocation, "write_session", headless)
    result = overseer_run.run(home, dry_run=False, no_push=True)
    assert (result.status, result.code) == ("refused", 1)
    # The trace A15 asks for, committed, naming the real reason.
    week = overseer_run.week_key(overseer_run.week_boundary(__import__("time").time()))
    notes = overseer_run._committed_failure_notes(home, week)
    assert len(notes) == 1, notes
    note = __import__("subprocess").run(
        ["git", "-C", str(home), "show", f"HEAD:{notes[0]}"],
        check=True, capture_output=True, text=True,
    ).stdout
    assert "- failure: schema-repair" in note
    assert "section headings are missing or out of order" in note
    # What the old assertion was really protecting: nothing was decided,
    # coverage did not advance (A5), no report was published, tree clean.
    assert not (home / "overseer" / "coverage.yaml").exists()
    assert not (home / "overseer" / "latest-report.md").exists()
    assert not (home / "overseer" / "open-questions.yaml").exists()
    assert [row for row in cases.list_cases(home, only_ok=True) if row.get("actor") == "overseer"] == []
    assert not __import__("subprocess").run(
        ["git", "-C", str(home), "status", "--porcelain"], check=True,
        capture_output=True, text=True,
    ).stdout


def test_committed_recipe_precedes_reserved_successor_and_binds_exact_sheet(
    tmp_path, monkeypatch
):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    real_record = overseer_run.cases.record
    observed = []

    def record(given_home, stage_file, *, actor, reserved_id=None):
        data = YAML(typ="safe").load(Path(stage_file).read_text(encoding="utf-8"))
        run_id = data.get("run_id")
        if actor == "overseer":
            assert reserved_id is not None
            manifest = execution_evidence.read_manifest(given_home, run_id)
            recipe = manifest["cases"][reserved_id]
            digest = hashlib.sha256(recipe["sheet"].encode("utf-8")).hexdigest()
            assert recipe["sheet_sha"] == digest[:8]
            assert recipe["sheet_digest"] == digest
            assert recipe["items"] == [
                {"n": 1, "id": rid, "verb": "route", "close_call": False}
            ]
            observed.append((run_id, reserved_id))
        return real_record(
            given_home, stage_file, actor=actor, reserved_id=reserved_id
        )

    monkeypatch.setattr(overseer_run.cases, "record", record)
    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "applied"
    assert observed == [(result.run, observed[0][1])]
    manifest = execution_evidence.read_manifest(home, result.run)
    assert manifest["actor"] == "overseer"
    assert manifest["status"] == "complete"
    successor = cases.show(home, observed[0][1], evidence_only=False)
    assert successor.frontmatter["run_id"] == result.run


def test_whole_sheet_stop_with_no_items_halts_without_zip_and_stays_unfinished(
    tmp_path, monkeypatch
):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    stopped = batch.BatchResult(
        items=[], process_code=6, sheet_sha="01234567", actor="overseer",
        stop_message="ledger STOP before sheet",
    )
    monkeypatch.setattr(overseer_run.batch, "run", lambda *args, **kwargs: stopped)
    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code, result.applied) == ("partial", 8, 0)
    assert "ledger STOP before sheet" in Path(result.report).read_text(encoding="utf-8")
    assert execution_evidence.read_manifest(home, result.run)["status"] == "unfinished"


def test_restart_discovers_committed_work_after_cache_deletion_without_model_call(
    tmp_path, monkeypatch
):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    calls = []

    def halt_after_checkpoint(*args, continuation, checkpoint, **kwargs):
        calls.append(("first", continuation.case_id, dict(continuation.completed)))
        partial = batch.BatchResult(
            items=[batch.ItemResult(n=1, id=rid, verb="route", rc=0, state="applied")],
            process_code=0, case=continuation.case_id,
            sheet_sha=args[1].sheet_sha, actor="overseer",
        )
        assert checkpoint(partial)["state"] == "ok"
        raise batch.BookkeepingHalt("killed after apply", partial, [])

    monkeypatch.setattr(overseer_run.batch, "run", halt_after_checkpoint)
    first = overseer_run.run(home, dry_run=False, no_push=True)
    assert first.status == "partial"
    assert overseer_run.has_unfinished_work(home)

    cache = overseer_run.worker.cache_dir(home)
    __import__("shutil").rmtree(cache, ignore_errors=True)
    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("recovery must not invoke the model"),
    )

    def resume(*args, continuation, checkpoint, **kwargs):
        calls.append(("resume", continuation.case_id, dict(continuation.completed)))
        assert set(continuation.completed) == {1}
        return batch.BatchResult(
            items=list(continuation.completed.values()), process_code=0,
            case=continuation.case_id, sheet_sha=args[1].sheet_sha, actor="overseer",
        )

    monkeypatch.setattr(overseer_run.batch, "run", resume)
    second = overseer_run.run(home, dry_run=False, no_push=True)

    assert (second.run, second.status) == (first.run, "applied")
    assert calls[0][1] == calls[1][1]
    assert not overseer_run.has_unfinished_work(home)
    assert len(list((home / "overseer").glob("????-??-??-report.md"))) == 1


def test_unfinished_manifest_is_due_from_git_not_the_worktree_or_cache(tmp_path):
    home = make_home(tmp_path)
    path = execution_evidence.manifest_path(home, "due-r2")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": 1, "run_id": "due-r2", "actor": "overseer", "status": "unfinished"}) + "\n",
        encoding="utf-8",
    )
    commit_all(home, "prepared overseer recipe")
    path.write_text("{}\n", encoding="utf-8")
    assert overseer_run.has_unfinished_work(home)
    assert overseer_package.has_unfinished_work(home)


def test_failed_ordered_checkpoint_halts_finalization(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    receipts = []

    def failed(*args, **kwargs):
        receipts.append(kwargs.get("prefix"))
        return {"state": "failed", "reason": "case receipt commit failed"}

    monkeypatch.setattr(overseer_run.batch, "write_receipt", failed)
    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code) == ("partial", 8)
    assert receipts and all(value is True for value in receipts)
    assert execution_evidence.read_manifest(home, result.run)["status"] == "unfinished"
    assert "case receipt" in Path(result.report).read_text(encoding="utf-8")


def test_matching_trailer_without_the_sheet_effect_is_not_proof(tmp_path):
    home = make_home(tmp_path)
    rid = "lrn-0badc0de"
    create_record(home, make_behavior(record_id=rid))
    commit_all(home, "seed proof record")
    case_id = "case-0badc0de"
    case_stage = tmp_path / "proof-case.yaml"
    _dump(case_stage, {
        "kind": "resolution", "trigger": "weekly", "outcome": "reject",
        "records": [rid], "scope": "skill:s", "question": "reject it?",
        "evidence": [{"ref": f"record:{rid}", "quote": "pending"}],
        "decision": {"verb": "reject", "because": "evidence", "confidence": "settled"},
        "run_id": "proof-r2",
    })
    cases.record(home, case_stage, actor="overseer", reserved_id=case_id)
    sheet_path = tmp_path / "proof-sheet.yaml"
    _dump(sheet_path, {"version": 1, "case": case_id, "items": [{"id": rid, "verb": "reject"}]})
    sheet = batch.load_sheet(sheet_path, home=home)
    manifest = {
        "version": 1, "run_id": "proof-r2", "actor": "overseer",
        "status": "unfinished", "cases": {case_id: {
            "sheet": sheet_path.read_text(encoding="utf-8"),
            "sheet_sha": sheet.sheet_sha, "sheet_digest": sheet.sheet_digest,
            "items": [{"n": 1, "id": rid, "verb": "reject"}],
            "maintenance": [], "dispositions": [],
        }}, "ledger_effects": [],
    }
    manifest_path = execution_evidence.manifest_path(home, "proof-r2")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    commit_all(home, "prepare proof recipe")
    ref = execution_evidence.ExecutionRef(
        run_id="proof-r2", case_id=case_id, sheet_sha=sheet.sheet_sha,
        sheet_digest=sheet.sheet_digest, item=1, record_id=rid,
        verb="reject", actor="overseer",
    )
    record_path = find_record_path(home, rid)
    record_path.write_text(
        record_path.read_text(encoding="utf-8") + "\nUnrelated text.\n",
        encoding="utf-8",
    )
    gitops.stage_and_commit(
        home, [record_path], f"self-learn: reject {rid}",
        execution_evidence.render_trailers(ref),
    )

    with pytest.raises(overseer_run.OverseerError, match="does not establish"):
        overseer_run._mutation_proven_completed(
            home, manifest, case_id, manifest["cases"][case_id], {}
        )


def test_committed_effective_sheet_freezes_defer_default(tmp_path):
    home = make_home(tmp_path)
    rid = "lrn-00defe12"
    create_record(home, make_behavior(record_id=rid))
    commit_all(home, "seed deferred recipe")
    parked_stage = tmp_path / "parked-defer.yaml"
    _dump(parked_stage, {
        "kind": "parked", "trigger": "nightly", "outcome": "parked",
        "records": [rid], "scope": "skill:s", "question": "defer it?",
        "parked_for": "overseer", "parked_reason": "authority-unclear",
        "evidence": [{"ref": f"record:{rid}", "quote": "pending"}],
        "decision": {"verb": "parked", "because": "delegated", "confidence": "provisional"},
    })
    parked = cases.record(home, parked_stage, actor="steward")
    case_stage = tmp_path / "case-defer.yaml"
    _dump(case_stage, {
        "kind": "resolution", "trigger": "weekly", "outcome": "defer",
        "records": [rid], "scope": "skill:s", "question": "defer it?",
        "supersedes": parked,
        "evidence": [{"ref": f"record:{rid}", "quote": "pending"}],
        "decision": {"verb": "defer", "because": "wait", "confidence": "settled"},
    })
    sheet_path = tmp_path / "sheet-defer.yaml"
    _dump(sheet_path, {"version": 1, "items": [{"id": rid, "verb": "defer"}]})
    stage = tmp_path / "overseer-stage"
    stage.mkdir()
    (stage / "report.md").write_text("# report\n", encoding="utf-8")
    before = datetime.now(timezone.utc).date() + timedelta(days=30)
    manifest = overseer_run._prepare_manifest(
        home, stage, run_id="defer-r2", started="2026-09-15T00:00:00Z",
        model="m", selected=(), population_count=0, excluded=0,
        model_calls=2, guard=50, coverage_text="strata: {}\n",
        questions={"questions": []}, findings=[],
        prepared=[(case_stage, sheet_path, batch.load_sheet(sheet_path, home=home))],
    )
    frozen = YAML(typ="safe").load(
        next(iter(manifest["cases"].values()))["sheet"]
    )
    assert frozen["items"][0]["until"] == before.isoformat()


# ---------------------------------------------------------------- S-68 (U3)
#
# Liveness of a delegated run: a run left unfinished either makes progress on
# its next attempt or is closed out after `runs.attempt_cap` attempts, and no
# state is ever both "never retried" and "keeps the run open".


def _this_week():
    return overseer_run.week_key(overseer_run.week_boundary(time.time()))


def _git(home, *args):
    return subprocess.run(
        ["git", "-C", str(home), *args], check=True, capture_output=True, encoding="utf-8",
    ).stdout


def _silence_notifications(monkeypatch):
    notices = []
    monkeypatch.setattr(
        overseer_run.notify, "send",
        # 2026-11-01 (attention round, S-127): `send` takes `kind=`.
        lambda home, cue, summary, ids, *, kind="silent": notices.append((cue, summary, list(ids))),
    )
    return notices


def _fake_phases_by_label(monkeypatch, *, a_turns=2, b_turns=3, b_limit=False):
    """`_fake_two_phase` keyed on `spec.label` instead of a call counter, so
    a test can drive the overseer more than once in one process."""
    def invoke(spec):
        stage = spec.cwd
        if spec.label == "phase-a":
            _dump(stage / "selection.yaml", {"cases": [], "why_these": "none", "why_stopped": "empty"})
            _dump(stage / "initial-views.yaml", {"cases": []})
            turns = a_turns
        else:
            headings = [
                "Examined", "Decided in the user's stead", "Hooks", "User model",
                "Catalogue health", "Questions for you", "Refused / could not do",
            ]
            (stage / "report.md").write_text(
                "# draft\n" + "\n".join(f"## {h}\n- none" for h in headings) + "\n",
                encoding="utf-8",
            )
            _dump(stage / "sheet.yaml", {"version": 1, "items": []})
            _dump(stage / "findings.yaml", {"findings": []})
            _dump(stage / "questions.yaml", {"questions": []})
            _dump(stage / "user-model-delta.yaml", {"updates": []})
            turns = b_turns
            if b_limit:
                return _turn_limited()
        return type("SdkLike", (), {
            "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": turns,
        })()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)


def _dispatch_returning(monkeypatch, rc, *, only_first=False, item_n=None):
    """Replace one ledger operation's outcome, counting every dispatch."""
    real_dispatch = batch._dispatch
    dispatched = []

    def patched(given_home, item, **kwargs):
        dispatched.append(item.n)
        spent = only_first and len(dispatched) > 1
        wrong_item = item_n is not None and item.n != item_n
        if spent or wrong_item:
            return real_dispatch(given_home, item, **kwargs)
        return batch.ItemResult(
            n=item.n, id=item.id, verb=item.verb, rc=rc, state="refused",
            detail="simulated one-off git failure",
        )

    monkeypatch.setattr(batch, "_dispatch", patched)
    return dispatched


def test_one_transient_exit_6_is_retried_and_the_next_run_completes(tmp_path, monkeypatch):
    """The 2026-09-19 reproduction, committed (A4).

    One ledger operation exits 6 -- which `batch.py` itself calls "a
    pre-mutation ledger-level failure -- nothing written, safe to retry".
    Run 1 stalls the item and the run stays unfinished.  Run 2 is healthy and
    re-dispatches the SAME item, and the run completes.  Run 3 finds the week
    done and holds.

    Before A4 a receipted `stopped` item sat beside a committed refusal in
    the never-retry set, so run 2 -- and every two-hourly run after it, for
    ever -- returned the same preserved partial result, made no model call,
    dispatched nothing, and committed a rewritten report each time.
    """
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    _silence_notifications(monkeypatch)
    dispatched = _dispatch_returning(monkeypatch, 6, only_first=True)

    first = overseer_run.run(home, dry_run=False, no_push=True)
    assert first.status == "partial", "positive control: run 1 really did stall"
    assert dispatched == [1]
    assert overseer_run.has_unfinished_work(home)

    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("a resume must not invoke the model"),
    )
    second = overseer_run.run(home, dry_run=False, no_push=True)

    assert dispatched == [1, 1], "the stopped item is re-dispatched, not frozen"
    assert (second.run, second.status) == (first.run, "applied")
    assert not overseer_run.has_unfinished_work(home)
    record = execution_evidence.read_manifest(home, first.run)
    assert record["status"] == "complete"
    # The other half of the PROGRESS pair (the A12 test is the negative):
    # a resume that DID move an item toward a terminal value stamps
    # `progress_at` and records no failure.
    assert record.get("progress_at"), record.get("progress_at")
    assert record.get("failure") is None, record.get("failure")

    before_third = _git(home, "rev-parse", "HEAD").strip()
    third = overseer_run.run(home, dry_run=False, no_push=True)
    assert third.status == "held-week-done"
    assert dispatched == [1, 1], "a held run dispatches nothing"
    assert _git(home, "rev-parse", "HEAD").strip() == before_third


def test_a_permanent_failure_reaches_the_cap_and_closes_the_week(tmp_path, monkeypatch):
    """S-68 ruling 2, for the overseer: after `runs.attempt_cap` failed
    attempts the run CLOSES so a new run can start, the decision it could not
    settle becomes a question put to the user in its report, and one
    notification fires.  Before this the run stayed unfinished for ever."""
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    notices = _silence_notifications(monkeypatch)
    dispatched = _dispatch_returning(monkeypatch, 6)

    first = overseer_run.run(home, dry_run=False, no_push=True)
    assert first.status == "partial"
    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("a resume must not invoke the model"),
    )
    second = overseer_run.run(home, dry_run=False, no_push=True)
    assert second.status == "partial", "positive control: attempt 2 ran and failed"
    assert execution_evidence.read_manifest(home, first.run)["status"] == "unfinished"

    notices.clear()
    overseer_run.run(home, dry_run=False, no_push=True)

    assert dispatched == [1, 1, 1], "every attempt really re-drove the item"
    record = execution_evidence.read_manifest(home, first.run)
    assert record["status"] == "closed"
    assert record["outcome"] == "attempts-exhausted"
    assert record["attempt_count"] == 3
    # The question, in the report, where `overseer open` prints it.
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    block = report.split("## Questions for you\n", 1)[1].split("\n## ", 1)[0]
    assert "was closed after 3 failed attempts" in block, block
    assert "- none" not in block
    # The committed close-out note, and the notification.
    week = _this_week()
    assert f"overseer/failures/{week}/closed.md" in _git(
        home, "ls-tree", "-r", "--name-only", "HEAD", "--", "overseer/failures"
    )
    assert any("was closed after 3 failed attempts" in summary for _cue, summary, _ids in notices), notices
    # A NEW run can start: nothing committed is unfinished any more, and the
    # next week is not done.
    assert overseer_run._unfinished_manifest(home) is None
    # The next boundary through `week_boundary` itself, never `+ 7 * 86400`:
    # across a DST change that sum is an hour off, and in the hour after
    # the Sunday boundary that ends DST it lands before "now", so the run
    # just made counted as that week's (found failing at the 2026-10-31c
    # integration, 2026-11-01 03:50 PST; pre-existing, not from the round).
    this_boundary = overseer_run.week_boundary(time.time())
    next_boundary = overseer_run.week_boundary(this_boundary + 8 * 86400)
    assert next_boundary > time.time()  # control: the next week has not begun
    assert not overseer_run.week_done(home, next_boundary)


def _dispatch_failing_after_its_ledger_commit(monkeypatch, home, *, item_n):
    """One host-outcome verb that failed AFTER its ledger leg committed: the
    only refusal shape that still halts a sheet (`batch.run`'s host-outcome
    halt fires on a non-zero rc with HEAD moved; a refusal that wrote
    nothing is an ordinary receipted refusal and the sheet continues)."""
    real_dispatch = batch._dispatch
    dispatched = []

    def patched(given_home, item, **kwargs):
        dispatched.append(item.n)
        if item.n != item_n:
            return real_dispatch(given_home, item, **kwargs)
        (home / "marker").write_text("ledger leg landed, host leg failed\n", encoding="utf-8")
        commit_all(home, "simulated ledger leg of a host verb whose host leg failed")
        return batch.ItemResult(
            n=item.n, id=item.id, verb=item.verb, rc=1, state="refused",
            detail="simulated host-phase failure after the ledger commit",
        )

    monkeypatch.setattr(batch, "_dispatch", patched)
    return dispatched


def test_a_refused_host_verb_that_wrote_nothing_lets_the_rest_of_the_sheet_run(
    tmp_path, monkeypatch
):
    """A host verb turned away with HEAD unchanged wrote nothing (every one
    commits its ledger leg before its host leg), so it is an ordinary
    receipted refusal: the later items of the same sheet are dispatched in
    the SAME run instead of being left "not attempted" behind a halt. Here
    item 2 is refused too (simulated, it wrote nothing), so the sheet ends
    fully refused and complete."""
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked, extra_apply_refusal=True)
    _silence_notifications(monkeypatch)
    # Every dispatch is a simulated refusal that wrote nothing: item 1 never
    # lands, so item 2 (a reject of a still-pending lesson) would apply for
    # real if it were left to the real dispatch.
    dispatched = _dispatch_returning(monkeypatch, 1)

    first = overseer_run.run(home, dry_run=False, no_push=True)

    assert dispatched == [1, 2], "item 2 was dispatched in the same run"
    assert first.status == "refused", "both items refused, nothing landed, no halt"
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    refused = report.split("## Refused / could not do\n", 1)[1]
    assert "simulated one-off git failure" in refused, refused
    assert "not attempted" not in refused, refused
    # every `(sheet_sha, item)` key is receipted, so the run is complete
    # tonight -- no unfinished tail for a resume to carry.
    assert execution_evidence.read_manifest(home, first.run)["status"] == "complete"

    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("a resume must not invoke the model"),
    )
    second = overseer_run.run(home, dry_run=False, no_push=True)

    assert dispatched == [1, 2], "committed refusals are never dispatched again"
    assert second.status == "held-week-done"


def test_a_sheets_tail_behind_a_refused_host_verb_is_never_lost(tmp_path, monkeypatch):
    """A12.  A host verb that failed AFTER its ledger commit landed raises
    `BookkeepingHalt` with no receipt for the later items.  On resume the
    committed refusal is final -- it is never dispatched again -- but the
    items it left undispatched are reported as "not attempted" and the run
    stays UNFINISHED, instead of being stamped `complete` over a tail nobody
    will ever apply and nobody was ever told about (02-schema.md:
    "Completion is checked against every expected original `(sheet_sha,
    item)` key")."""
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked, extra_apply_refusal=True)
    _silence_notifications(monkeypatch)
    dispatched = _dispatch_failing_after_its_ledger_commit(monkeypatch, home, item_n=1)

    first = overseer_run.run(home, dry_run=False, no_push=True)
    assert first.status == "partial"
    assert dispatched == [1], "positive control: item 2 was never dispatched"
    # positive control for the PROGRESS pair: run 1 DID move item 1 to a
    # terminal disposition, so it stamped `progress_at`.
    after_first = execution_evidence.read_manifest(home, first.run)
    assert after_first.get("progress_at"), after_first.get("progress_at")

    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("a resume must not invoke the model"),
    )
    second = overseer_run.run(home, dry_run=False, no_push=True)

    assert dispatched == [1], "a committed refusal is never dispatched again"
    assert second.status == "partial"
    record = execution_evidence.read_manifest(home, first.run)
    assert record["status"] == "unfinished"
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    refused = report.split("## Refused / could not do\n", 1)[1]
    assert "item(s) 2 not attempted" in refused, refused
    # S-68 PROGRESS. Run 2 moved nothing: it only wrote down that item 2 was
    # never dispatched, which is the record of a non-event. Ranking
    # `not-attempted` as movement made this resume read as progress, so the
    # generic guard would never have fired on a sheet nobody can finish.
    assert record["failure"] == "no-progress", record.get("failure")
    assert record["failure_detail"] and "toward a terminal value" in record["failure_detail"]
    # `progress_at` is "the time of the last attempt that made progress"
    # (02-schema §3a), so run 1's stamp stays — but run 2 must not ADVANCE
    # it, which is what ranking `not-attempted` as movement used to do.
    assert record["progress_at"] == after_first["progress_at"], record["progress_at"]
    # ...and nothing invents a second vocabulary for the halt: this one is
    # not a ledger stop (no process exited 5/6/7/8 -- the item was simply
    # never dispatched), so there is no numeric code to ride either.
    assert record.get("halt_code") is None, record.get("halt_code")


def test_a_failed_attempt_never_blanks_last_weeks_open_questions(tmp_path, monkeypatch):
    """A14.  Three failure paths wrote `questions={"questions": []}` over the
    committed index, so one failed week erased the questions the user had not
    answered yet.  No failure path writes that file at all now."""
    home = make_home(tmp_path)
    questions = home / "overseer" / "open-questions.yaml"
    questions.parent.mkdir(parents=True, exist_ok=True)
    _dump(questions, {"questions": [{"id": "um-1a2b@r1", "cases": ["case-00000001"]}]})
    commit_all(home, "seed last week's open questions")
    before = questions.read_bytes()
    assert b"um-1a2b@r1" in before, "positive control: the index is there to lose"

    _enabled(monkeypatch)
    _fake_two_phase(monkeypatch, b_limit=True)  # phase B stopped at its turn limit
    _silence_notifications(monkeypatch)

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "refused", "positive control: the attempt really failed"
    assert questions.read_bytes() == before
    assert _git(home, "status", "--porcelain") == ""


def test_coverage_does_not_advance_when_the_second_call_fails(tmp_path, monkeypatch):
    """A5.  Coverage, `last_run_at` included, was written and committed
    BEFORE the second model call; a failed call left the week counted as run
    and its cases counted as covered although nothing was examined."""
    home = make_home(tmp_path)
    coverage = home / "overseer" / "coverage.yaml"
    coverage.parent.mkdir(parents=True, exist_ok=True)
    _dump(coverage, {"version": 1, "last_run_at": "2026-09-01T04:15:00Z", "strata": {}})
    commit_all(home, "seed last run's coverage")
    before = coverage.read_bytes()
    assert b"2026-09-01T04:15:00Z" in before, "positive control: coverage is there to move"

    _enabled(monkeypatch)
    _fake_two_phase(monkeypatch, b_limit=True)
    _silence_notifications(monkeypatch)

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "refused", "positive control: the second call really failed"
    assert coverage.read_bytes() == before
    assert _git(home, "status", "--porcelain") == ""


def test_a_second_report_on_the_same_day_does_not_overwrite_the_first(tmp_path, monkeypatch):
    """B4.  Two overseer runs on one UTC day published to the same
    `<date>-report.md`, so the second silently replaced the first."""
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    # Keyed on the phase LABEL, not on a call counter: this test runs the
    # overseer twice, so the second run's phase A is the third call.
    _fake_phases_by_label(monkeypatch, b_limit=True)
    _silence_notifications(monkeypatch)

    first = overseer_run.run(home, dry_run=False, no_push=True)
    second = overseer_run.run(home, dry_run=False, no_push=True)

    assert first.run != second.run
    assert (first.status, second.status) == ("refused", "refused")
    dated = sorted(
        p.name for p in (home / "overseer").glob("*-report*.md")
        if p.name != "latest-report.md"
    )
    assert len(dated) == 2, dated
    plain = next(name for name in dated if not name.endswith("-report-2.md"))
    numbered = next(name for name in dated if name.endswith("-report-2.md"))
    first_text = (home / "overseer" / plain).read_text(encoding="utf-8")
    assert f"run {first.run}" in first_text, f"the first report survived: {dated}"
    second_text = (home / "overseer" / numbered).read_text(encoding="utf-8")
    assert f"run {second.run}" in second_text
    latest = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    assert f"run {second.run}" in latest
    pending, damaged = report_titles.inventory(home, automatic=True)
    assert not damaged and [edition.run for edition in pending] == [first.run, second.run]
    for edition, word in zip(pending, ("first", "second"), strict=True):
        edition.save(home, json.dumps({"headline": f"Rechecked the {word} sample",
                                       "gist": f"The {word} sample held."}))
    assert report_titles.inventory(home, automatic=True) == ([], [])
    recent, original = reads._read_weekly_archive(home, {"limit": 1})["rows"]
    assert recent["latest_only"] and recent["edition"] == 2
    current = reads._read_weekly_report(home, {"detail": True})
    archived = reads._read_weekly_report(home, {"date": recent["date"], "edition": 2, "detail": True})
    assert archived["edition"] == current["edition"] == 2
    assert archived["text"] == current["text"] == second_text
    assert archived["headline"] == current["headline"] == recent["headline"]
    saved = report_titles.read_facts(report_titles.facts_path(home, recent["date"], second.run), recent["date"], second.run)
    assert report_titles.publication_facts(saved, second_text) == saved
    revised = report_titles.publication_facts(saved, second_text + "\nRevised.")
    assert revised["report_title_source"] != saved["report_title_source"]
    assert revised["headline"] is None and revised["gist"] is None
    assert recent["headline"] == reads._read_weekly_report(home, {})["headline"] == "Rechecked the second sample"
    assert original["gist"] == reads._read_weekly_report(home, {"date": original["date"]})["gist"] == "The first sample held."


def test_an_unreported_turn_count_does_not_stop_the_run(tmp_path, monkeypatch):
    """Was A10: the guard read `num_turns` and failed closed on a missing
    one. The guard now counts model calls (S-66) and never reads that
    number, so a session that reports none -- `invocation.Outcome` carries
    no `turns` at all; `SdkOutcome.turns` is `int | None` -- is judged on
    its files like any other."""
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _fake_two_phase(monkeypatch)
    _silence_notifications(monkeypatch)
    real_invoke = overseer_run.invocation.write_session

    def countless(spec):
        outcome = real_invoke(spec)
        if spec.label == "phase-a":
            return type("SdkLike", (), {
                "ok": True, "rc": 0, "stdout": "", "detail": "",
                "failure": None, "turns": None,
            })()
        return outcome

    monkeypatch.setattr(overseer_run.invocation, "write_session", countless)
    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "applied", result
    assert result.model_calls == 3  # A, S (SK4, 2026-10-31), B
    assert overseer_run._committed_failure_notes(home, _this_week()) == []


def _fake_caseless_phases(monkeypatch, rid, *, case_kind):
    def invoke(spec):
        stage = spec.cwd
        if spec.label == "phase-a":
            _dump(stage / "selection.yaml", {"cases": [], "why_these": "none", "why_stopped": "none"})
            _dump(stage / "initial-views.yaml", {"cases": []})
        else:
            headings = [
                "Examined", "Decided in the user's stead", "Hooks", "User model",
                "Catalogue health", "Questions for you", "Refused / could not do",
            ]
            (stage / "report.md").write_text(
                "# draft\n" + "\n".join(f"## {h}\n- none" for h in headings) + "\n",
                encoding="utf-8",
            )
            _dump(stage / "findings.yaml", {"findings": []})
            _dump(stage / "questions.yaml", {"questions": []})
            _dump(stage / "user-model-delta.yaml", {"updates": []})
            _dump(stage / "sheet.yaml", {
                "version": 1,
                "items": [{"id": rid, "verb": "note", "append": "catalogue change", "key": "u3-note"}],
            })
            if case_kind is not None:
                _dump(stage / "case.yaml", {
                    "kind": case_kind, "trigger": "weekly", "outcome": "no-action",
                    "records": [rid], "scope": "skill:s",
                    "question": "record the catalogue change?",
                    "evidence": [{"ref": f"record:{rid}", "quote": "status: pending"}],
                    "decision": {"verb": "note", "because": "catalogue upkeep", "confidence": "settled"},
                })
        return type("SdkLike", (), {
            "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1,
        })()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)


@pytest.mark.parametrize("case_kind", ["resolution", "reconsider"])
def test_a_caseless_sheets_paired_case_must_be_maintenance(tmp_path, monkeypatch, case_kind):
    """A9 / O-7.3.  `build-lane-b.md:24-31` recorded this half as not built:
    the runner refused a caseless sheet outright, so the rule that its paired
    case must be `kind: maintenance` had nothing to attach to."""
    home = make_home(tmp_path)
    rid = "lrn-0a0b0c0d"
    create_record(home, make_behavior(record_id=rid))
    commit_all(home, "catalogue seed")
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_caseless_phases(monkeypatch, rid, case_kind=case_kind)
    monkeypatch.setattr(
        overseer_run.batch, "run",
        lambda *a, **kw: pytest.fail("a non-maintenance caseless pair reached batch.run"),
    )

    result = overseer_run.run(home, dry_run=False, no_push=True)

    # REWRITTEN 2026-09-28 (fail-state audit finding 9): the misfit pair
    # is dropped alone and named; the run is no longer refused whole.
    assert result.status != "refused"
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    refused = report.split("## Refused / could not do", 1)[1]
    assert f"kind: maintenance, not '{case_kind}'" in refused, report
    assert "case.yaml: dropped with sheet.yaml" in refused
    assert result.applied == 0


def test_a_maintenance_case_lets_a_caseless_sheet_through(tmp_path, monkeypatch):
    """The positive control for A9: the pairing the rule permits is accepted
    and applied, so the refusal above is a real classification and not a
    blanket "a caseless sheet is always refused"."""
    home = make_home(tmp_path)
    rid = "lrn-0a0b0c0d"
    create_record(home, make_behavior(record_id=rid))
    commit_all(home, "catalogue seed")
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_caseless_phases(monkeypatch, rid, case_kind="maintenance")

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "applied", result.status
    assert result.applied == 1
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    assert "kind: maintenance, not" not in report


def test_three_failed_phase_b_attempts_close_the_week_with_a_published_question(
    tmp_path, monkeypatch
):
    """The cap reached by attempts that never got as far as a run record.

    A failure before `_prepare_manifest` has no record to count on, so its
    committed failure note IS the count (S-68: "attempts are counted from
    committed evidence ... never from the cache alone").  The attempt that
    reaches the cap publishes its report, because the close-out's question
    has to land in `latest-report.md` -- the only file `overseer open` reads
    it from -- and the user is notified once."""
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _fake_phases_by_label(monkeypatch, b_limit=True)
    notices = _silence_notifications(monkeypatch)
    week = _this_week()

    first = overseer_run.run(home, dry_run=False, no_push=True)
    assert first.status == "refused"
    assert len(overseer_run._committed_failure_notes(home, week)) == 1
    assert not overseer_run.week_closed(home, week), "positive control: not yet at the cap"

    second = overseer_run.run(home, dry_run=False, no_push=True)
    assert second.status == "refused"
    assert overseer_run.week_attempts(home, week) == 2
    notices.clear()

    third = overseer_run.run(home, dry_run=False, no_push=True)

    assert third.status == "refused"
    assert overseer_run.week_closed(home, week)
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    block = report.split("## Questions for you\n", 1)[1].split("\n## ", 1)[0]
    assert "was closed after 3 failed attempts" in block, block
    assert f"overseer/failures/{week}/closed.md" in _git(
        home, "ls-tree", "-r", "--name-only", "HEAD", "--", "overseer/failures"
    )
    assert any("was closed after 3 failed attempts" in summary for _c, summary, _i in notices), notices

    # The week is now DONE, so the next tick holds instead of attempting --
    # and it does not close the week a second time.
    notices.clear()
    fourth = overseer_run.run(home, dry_run=False, no_push=True)
    assert fourth.status == "held-week-done"
    assert notices == []
    assert overseer_run.week_attempts(home, week) == 3


def test_a_close_out_the_cap_earned_but_no_run_wrote_is_written_before_the_hold(
    tmp_path, monkeypatch
):
    """A capped week stays due until the runner publishes its closing question."""
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _fake_phases_by_label(monkeypatch, b_limit=True)
    notices = _silence_notifications(monkeypatch)
    week = _this_week()
    real_close_out = overseer_run._close_out_if_exhausted
    monkeypatch.setattr(
        overseer_run, "_close_out_if_exhausted",
        lambda *a, **kw: (None, []),  # the cap is reached; nothing is written
    )

    for _ in range(3):
        overseer_run.run(home, dry_run=False, no_push=True)

    # positive control: the cap IS reached and the close-out is NOT written
    assert overseer_run.week_attempts(home, week) == 3
    assert not overseer_run.week_closed(home, week)
    from self_learn import serve
    # First-run calendar tick after cooldown, in the week of these notes.
    due_at = overseer_run.week_boundary(time.time()) + 60
    assert serve._overseer_is_due(home, tmp_path / "empty-cache", due_at)
    monkeypatch.setattr(overseer_run, "_close_out_if_exhausted", real_close_out)
    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("a pending close-out makes no model call"),
    )
    notices.clear()

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "closed", result.status
    # Fold r1 item 5, the second close-out path. Both paths now pick the
    # producer code by the same FW-85 rule: this one took ownership of
    # nothing and wrote no ledger change, so it is `EXIT_REFUSED`
    # ("refused, nothing written"), not `EXIT_BATCH_PARTIAL`.
    assert result.code == overseer_run.EXIT_REFUSED == 1, result.code
    assert overseer_run.week_closed(home, week)
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    block = report.split("## Questions for you\n", 1)[1].split("\n## ", 1)[0]
    assert "was closed after 3 failed attempts" in block, block
    assert any("was closed after 3 failed attempts" in summary for _c, summary, _i in notices), notices
    # It counted nothing of its own, and the next tick simply holds.
    assert overseer_run.week_attempts(home, week) == 3
    assert overseer_run.run(home, dry_run=False, no_push=True).status == "held-week-done"


# ------------------------------------------------------- U3 fold r1 (S-68)


def _seed_second_parked(home, tmp_path, rid="lrn-0b0c0d0e"):
    """A second parked case, so a run can carry TWO sheets: one that
    applies and one that sticks behind it."""
    create_record(home, make_behavior(record_id=rid))
    commit_all(home, "second parked seed")
    path = tmp_path / "parked-second.yaml"
    _dump(path, {
        "kind": "parked", "trigger": "nightly", "outcome": "parked",
        "records": [rid], "scope": "skill:s", "question": "reject this one?",
        "parked_for": "overseer", "parked_reason": "authority-unclear",
        "evidence": [{"ref": f"record:{rid}", "quote": "status: pending"}],
        "decision": {"verb": "parked", "because": "delegated", "confidence": "provisional"},
    })
    return rid, cases.record(home, path, actor="steward")


def _fake_two_sheet_phases(monkeypatch, first_rid, first_parked, second_rid, second_parked):
    """Phase B writes two paired case/sheet files.  `_sheet_pairs` globs
    `sheet-*.yaml` sorted, so `sheet-a` is driven before `sheet-b`."""
    def invoke(spec):
        stage = spec.cwd
        if spec.label == "phase-a":
            _dump(stage / "selection.yaml", {"cases": [], "why_these": "parked intake", "why_stopped": "none blind"})
            _dump(stage / "initial-views.yaml", {"cases": []})
        else:
            headings = [
                "Examined", "Decided in the user's stead", "Hooks", "User model",
                "Catalogue health", "Questions for you", "Refused / could not do",
            ]
            (stage / "report.md").write_text(
                "# draft\n" + "\n".join(f"## {h}\n- none" for h in headings) + "\n",
                encoding="utf-8",
            )
            _dump(stage / "findings.yaml", {"findings": []})
            _dump(stage / "questions.yaml", {"questions": []})
            _dump(stage / "user-model-delta.yaml", {"updates": []})
            for name, rid, parked, verb in (
                ("a", first_rid, first_parked, "reject"),
                ("b", second_rid, second_parked, "reject"),
            ):
                _dump(stage / f"case-{name}.yaml", {
                    "kind": "resolution", "trigger": "nightly", "outcome": "reject",
                    "records": [rid], "scope": "skill:s", "question": "reject it?",
                    "supersedes": parked,
                    "evidence": [{"ref": f"record:{rid}", "quote": "status: pending"}],
                    "decision": {"verb": "reject", "because": "too narrow", "confidence": "settled"},
                })
                _dump(stage / f"sheet-{name}.yaml", {
                    "version": 1, "items": [{"id": rid, "verb": verb}],
                })
        return type("SdkLike", (), {
            "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1,
        })()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)


def _seed_parked_reject(home, tmp_path, rid="lrn-0c0d0e0f"):
    create_record(home, make_behavior(record_id=rid))
    commit_all(home, "first parked seed")
    path = tmp_path / "parked-first.yaml"
    _dump(path, {
        "kind": "parked", "trigger": "nightly", "outcome": "parked",
        "records": [rid], "scope": "skill:s", "question": "reject this one?",
        "parked_for": "overseer", "parked_reason": "authority-unclear",
        "evidence": [{"ref": f"record:{rid}", "quote": "status: pending"}],
        "decision": {"verb": "parked", "because": "delegated", "confidence": "provisional"},
    })
    return rid, cases.record(home, path, actor="steward")


def test_a_close_out_never_claims_nothing_was_decided_when_a_sheet_applied(
    tmp_path, monkeypatch
):
    """Fold r1 item 3.  The close-out's note and its question are also used
    by `_execute_manifest`, where an EARLIER sheet of the same run may have
    applied before a later one stuck.  "Nothing was decided" is then a false
    statement in the one place the user is asked to act on it.  The fixed
    phrase "was closed after N failed attempts" is kept; the claim about
    what happened is made true."""
    home = make_home(tmp_path)
    first_rid, first_parked = _seed_parked_reject(home, tmp_path)
    second_rid, second_parked = _seed_second_parked(home, tmp_path)
    _enabled(monkeypatch)
    _fake_two_sheet_phases(
        monkeypatch, first_rid, first_parked, second_rid, second_parked
    )
    notices = _silence_notifications(monkeypatch)
    # sheet-a applies; sheet-b's only item stops with a retryable exit 6
    real_dispatch = batch._dispatch
    applied_ids = []

    def fail_only_the_second(given_home, item, **kwargs):
        if item.id == second_rid:
            return batch.ItemResult(
                n=item.n, id=item.id, verb=item.verb, rc=6, state="refused",
                detail="simulated git failure on the second sheet",
            )
        applied_ids.append(item.id)
        return real_dispatch(given_home, item, **kwargs)

    monkeypatch.setattr(batch, "_dispatch", fail_only_the_second)

    first = overseer_run.run(home, dry_run=False, no_push=True)
    assert first.status == "partial" and first.applied == 1, (first.status, first.applied)
    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("a resume must not invoke the model"),
    )
    overseer_run.run(home, dry_run=False, no_push=True)
    notices.clear()
    third = overseer_run.run(home, dry_run=False, no_push=True)

    week = _this_week()
    assert overseer_run.week_closed(home, week)
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    block = report.split("## Questions for you\n", 1)[1].split("\n## ", 1)[0]
    # positive control: this IS the close-out question
    assert "was closed after 3 failed attempts" in block, block
    # the claim under test
    assert "nothing of this week was decided" not in block, block
    assert "applied before it stuck" in block, block
    closed_note = _git(home, "show", f"HEAD:overseer/failures/{week}/closed.md")
    assert "- applied: 1" in closed_note, closed_note
    assert "nothing of this week was decided" not in closed_note
    # FW-85's producer space: something landed, so the run reports 8
    # (`EXIT_BATCH_PARTIAL`, "the ledger DID change"), not 1.
    assert third.code == 8, third.code
    # sheet-a's item is dispatched ONCE and is thereafter a proven
    # completion the continuation replays, which is why `applied` stays 1
    # on every attempt rather than growing.
    assert applied_ids == [first_rid], applied_ids


def test_a_closing_run_sends_exactly_one_notification(tmp_path, monkeypatch):
    """Fold r1 item 4.  Ruling 2 says the user is notified; once.  The
    closing run used to send the close-out notice AND `_execute_manifest`'s
    ordinary per-run cue, which is two notifications for one event."""
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    notices = _silence_notifications(monkeypatch)
    _dispatch_returning(monkeypatch, 6)

    first = overseer_run.run(home, dry_run=False, no_push=True)
    assert len(notices) == 1, "positive control: an ordinary run notifies once"
    # Fold r1 item 2, in situ.  Run 1 is a ledger stop that DID move
    # something (the item reached `refused`), so 02-schema §3a's `failure`
    # stays null instead of carrying the invented literal `halted`, and the
    # stop rides the run record's own numeric halt code -- which has to
    # survive the finalize write to be worth anything.
    after_first = execution_evidence.read_manifest(home, first.run)
    assert after_first.get("progress_at"), "positive control: run 1 progressed"
    assert after_first.get("failure") is None, after_first.get("failure")
    assert after_first.get("halt_code") == 6, after_first.get("halt_code")
    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("a resume must not invoke the model"),
    )
    overseer_run.run(home, dry_run=False, no_push=True)
    notices.clear()

    closing = overseer_run.run(home, dry_run=False, no_push=True)

    assert overseer_run.week_closed(home, _this_week())
    assert len(notices) == 1, notices
    assert "was closed after 3 failed attempts" in notices[0][1]
    # FW-85: nothing of this run landed, so "refused, nothing written".
    assert closing.code == 1, closing.code


def test_the_finalize_write_keeps_a_committed_field_it_does_not_own(
    tmp_path, monkeypatch
):
    """A17.  The finalize write re-reads the run record from HEAD and
    changes NAMED fields.  Replacing that with `current = dict(manifest)` --
    publishing the in-memory copy wholesale -- left every other overseer
    test green, which is exactly the shape of the steward's A2 stale re-save:
    it does not bite until some other writer has advanced a key AFTER this
    process last loaded the record.

    The window is narrow and real: the run's last read from HEAD is the
    refresh at the end of sheet execution, and the finalize write happens
    after it.  The plant is therefore made from `_finalize_model_report`,
    the last call before `_write_manifest_truth` -- not from anywhere
    earlier, because an earlier plant is simply re-read into the in-memory
    copy and then the wholesale republish preserves it by accident."""
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    _silence_notifications(monkeypatch)
    real_finalize = overseer_run._finalize_model_report
    planted: dict[str, object] = {"done": False}
    proof = {
        "case": "case-0badc0de", "sheet_sha": "01234567",
        "sheet_digest": "0" * 64, "item": 1, "record": rid, "verb": "route",
    }

    def advance_the_committed_record(path, **kwargs):
        """Stand in for another writer advancing `ledger_effects` in its own
        mutation commit, after this process last read the record."""
        text = real_finalize(path, **kwargs)
        if not planted["done"]:
            planted["done"] = True
            record_path = execution_evidence.manifest_path(home, kwargs["run_id"])
            data = json.loads(record_path.read_text(encoding="utf-8"))
            data["ledger_effects"] = [proof]
            data["compound_proof_marker"] = "written by another writer"
            record_path.write_text(
                json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            commit_all(home, "compound proof lands during the run")
            planted["head"] = execution_evidence.read_manifest(
                home, kwargs["run_id"], at="HEAD"
            )
        return text

    monkeypatch.setattr(overseer_run, "_finalize_model_report", advance_the_committed_record)
    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "applied", result.status
    # positive control: the other writer's fields really were at HEAD, and
    # the in-memory copy this process holds does NOT carry them
    assert planted["done"]
    at_head = planted["head"]
    assert isinstance(at_head, dict)
    assert at_head["ledger_effects"] == [proof]
    assert at_head["compound_proof_marker"] == "written by another writer"
    record = execution_evidence.read_manifest(home, result.run)
    assert record["status"] == "complete"
    assert record["ledger_effects"] == [proof], record["ledger_effects"]
    assert record["compound_proof_marker"] == "written by another writer"


def test_the_phase_b_prompt_explains_an_attempts_exhausted_parked_case(
    tmp_path, monkeypatch
):
    """The prompt sentence S-68 requires.  Without it the overseer reads a
    parked case whose `parked_reason` is `attempts-exhausted` as a doubtful
    lesson, when what it means is that the steward's machinery failed three
    times and the overseer must decide the lesson itself."""
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _fake_two_phase(monkeypatch)
    _silence_notifications(monkeypatch)

    overseer_run.run(home, dry_run=True, no_push=True)

    prompt = (overseer_run.workspace_dir(home) / "prompt-b.md").read_text(
        encoding="utf-8"
    )
    # positive control: this is the phase-B prompt and it rendered
    assert "The evidence-first view is complete" in prompt
    assert "attempts-exhausted" in prompt, prompt
    assert "decide that lesson yourself" in prompt
    assert "the steward's machinery failed three" in prompt
    # the prompt wraps, so match a phrase that cannot straddle a newline
    assert "another route has since" in prompt


def test_the_phase_b_prompt_explains_a_ledger_refused_parked_case(
    tmp_path, monkeypatch
):
    """S-71 §4.5's one sentence: a `ledger-refused` parked case means the
    steward decided and the ledger refused its line for a reason only a
    person or a different decision can fix, and the case quotes the
    ledger's words."""
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _fake_two_phase(monkeypatch)
    _silence_notifications(monkeypatch)

    overseer_run.run(home, dry_run=True, no_push=True)

    prompt = (overseer_run.workspace_dir(home) / "prompt-b.md").read_text(
        encoding="utf-8"
    )
    # positive control: this is the phase-B prompt and it rendered
    assert "The evidence-first view is complete" in prompt
    flat = " ".join(prompt.split())
    assert "parked_reason is ledger-refused means the steward decided the lesson" in flat
    assert "only a person or a different decision can fix" in flat
    assert "quotes the ledger's words" in flat


def test_a_ledger_stop_is_named_by_its_code_never_by_an_invented_kind():
    """Fold r1 item 2, the mapping itself.  02-schema §3a's `failure` is a
    CLOSED set, and "a ledger stop keeps riding the run record's own numeric
    halt code (5, 6, 7, 8); a code is never folded into this field" — so the
    close-out's evidence line has to read the code out of `halt_code`
    instead of inventing a literal such as `halted` to put in `failure`."""
    # a kind §3a names is used as it stands
    assert overseer_run._failure_kind_text({"failure": "timeout"}) == "timeout"
    # a ledger stop has no literal: the code is spelled out as prose
    assert overseer_run._failure_kind_text(
        {"failure": None, "halt_code": 6}
    ) == "ledger halt, exit 6"
    # and a halt with neither falls back to the one §3a does provide
    assert overseer_run._failure_kind_text({}) == "no-progress"
    assert overseer_run._failure_kind_text({"failure": None, "halt_code": None}) == "no-progress"


# --- S-71 §7: the overseer's resume follows the refusal's kind (test 10.6) ---


def _dispatch_scripted(monkeypatch, outcomes):
    """The FIRST dispatch of item ``n`` returns ``outcomes[n]`` -- an
    ``(rc, kind)`` refusal that wrote nothing -- and every later dispatch
    is the real one. rc 6 is a ledger stop code, so ``batch.run`` itself
    turns that item into ``stopped`` (kind ``git``) and halts the sheet,
    which is what leaves the run unfinished for a resume."""
    real_dispatch = batch._dispatch
    dispatched = []
    pending = dict(outcomes)

    def patched(given_home, item, **kwargs):
        dispatched.append(item.n)
        if item.n not in pending:
            return real_dispatch(given_home, item, **kwargs)
        rc, kind = pending.pop(item.n)
        return batch.ItemResult(
            n=item.n, id=item.id, verb=item.verb, rc=rc, state="refused",
            detail=f"simulated {kind or 'kindless'} refusal of item {item.n}", kind=kind,
        )

    monkeypatch.setattr(batch, "_dispatch", patched)
    return dispatched


def _refused_block(home):
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    return report.split("## Refused / could not do\n", 1)[1].split("\n## ", 1)[0]


def _halted_run_with_item_1_refused(tmp_path, monkeypatch, kind):
    """Run 1 of a two-item sheet: item 1 refused with ``kind``, item 2
    stopped, so the run halts unfinished."""
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked, extra_apply_refusal=True)
    _silence_notifications(monkeypatch)
    dispatched = _dispatch_scripted(monkeypatch, {1: (1, kind), 2: (6, None)})
    first = overseer_run.run(home, dry_run=False, no_push=True)
    assert first.status == "partial", "positive control: run 1 halted on item 2"
    assert dispatched == [1, 2]
    assert overseer_run.has_unfinished_work(home)
    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("a resume must not invoke the model"),
    )
    return home, first, dispatched


def test_a_target_busy_refusal_is_dispatched_again_when_the_run_resumes(tmp_path, monkeypatch):
    """S-71 §7.2. A target file with uncommitted edits unrelated to
    self-learn says nothing about the decision and often clears on its own,
    so a receipted refusal of kind `target-busy` is not final: the resume
    dispatches it again, exactly as it does the stopped item beside it."""
    home, first, dispatched = _halted_run_with_item_1_refused(
        tmp_path, monkeypatch, "target-busy"
    )
    # §7.1: the kind is committed in the disposition row, since the receipt
    # line that the resume reads carries none.
    manifest = execution_evidence.read_manifest(home, first.run)
    (recipe,) = manifest["cases"].values()
    kinds = {row["n"]: row.get("kind") for row in recipe["dispositions"]}
    assert kinds == {1: "target-busy", 2: "git"}, recipe["dispositions"]
    # §7.3: each "Refused / could not do" line names its kind.
    block = _refused_block(home)
    assert "simulated target-busy refusal of item 1 [target-busy]" in block, block
    assert "simulated kindless refusal of item 2 [git]" in block, block

    second = overseer_run.run(home, dry_run=False, no_push=True)

    assert dispatched == [1, 2, 1, 2], "the target-busy refusal is dispatched again"
    assert second.run == first.run
    # ...and this time the real route lands (item 2, a reject of the lesson
    # item 1 has just routed, refuses for real: a routed lesson is not live).
    manifest = execution_evidence.read_manifest(home, first.run)
    (recipe,) = manifest["cases"].values()
    states = {row["n"]: row["state"] for row in recipe["dispositions"]}
    assert states == {1: "applied", 2: "refused"}, recipe["dispositions"]
    rid = recipe["items"][0]["id"]
    assert Record.from_path(find_record_path(home, rid)).status == "routed"


# S-71 §7.2: a refusal of any kind other than `git` or `target-busy` is a
# judgment on the line and stays final -- the resume dispatches nothing of
# that sheet again. The bad-line case lives in test_overseer_retry_beside_
# final.py::test_a_stopped_item_beside_a_final_refusal_is_retried_and_both_
# are_reported (merged there by the test audit, L5-2).


def test_a_refusal_committed_without_a_kind_stays_final_when_the_run_resumes(
    tmp_path, monkeypatch
):
    """S-71 §7.2: a disposition row that names no kind (every row written
    before S-71) stays final exactly as before, and its report line gains
    no kind suffix."""
    home, first, dispatched = _halted_run_with_item_1_refused(tmp_path, monkeypatch, None)
    manifest = execution_evidence.read_manifest(home, first.run)
    (recipe,) = manifest["cases"].values()
    assert "kind" not in recipe["dispositions"][0], recipe["dispositions"]
    block = _refused_block(home)
    assert "simulated kindless refusal of item 1\n" in block + "\n", block
    assert "simulated kindless refusal of item 1 [" not in block, block

    overseer_run.run(home, dry_run=False, no_push=True)

    # Item 2 (stopped) is dispatched again beside it (2026-09-26, N11).
    assert dispatched == [1, 2, 2], "a refusal with no recorded kind is never dispatched again"


# --- A run publishes what it committed (doc 13 §5, H-5; found 2026-09-24:
# the first live run's failure note `dc83ced` stayed local, because only the
# completed path pushed).


def _with_bare_remote(home, tmp_path):
    remote = tmp_path / "ledger-remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, capture_output=True)
    _git(home, "remote", "add", "origin", str(remote))
    _git(home, "push", "-q", "-u", "origin", "HEAD")
    return remote


def _published(home, remote):
    return _git(home, "rev-parse", "HEAD").strip() in _git(home, "ls-remote", str(remote))


def test_a_failed_attempt_publishes_its_failure_note(tmp_path, monkeypatch):
    monkeypatch.delenv(worker.NO_PUSH_ENV, raising=False)
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    remote = _with_bare_remote(home, tmp_path)
    before = _git(home, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(overseer_run.invocation, "write_session", lambda spec: _turn_limited())

    result = overseer_run.run(home, dry_run=False)

    assert result.status == "refused"
    assert len(overseer_run._committed_failure_notes(home, _this_week())) == 1  # positive control
    assert _git(home, "rev-parse", "HEAD").strip() != before
    assert gitops.unpushed_commits(home) == 0
    assert _published(home, remote)
    last = overseer_run.read_journal(home)[-1]
    assert (last["status"], last["ok"], last["run"]) == ("push", True, result.run)


def test_a_no_push_request_keeps_a_failed_attempt_local(tmp_path, monkeypatch):
    monkeypatch.delenv(worker.NO_PUSH_ENV, raising=False)
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    remote = _with_bare_remote(home, tmp_path)
    monkeypatch.setattr(overseer_run.invocation, "write_session", lambda spec: _turn_limited())

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "refused"
    assert (gitops.unpushed_commits(home) or 0) > 0
    assert not _published(home, remote)
    assert all(row.get("status") != "push" for row in overseer_run.read_journal(home))


def test_a_completed_run_is_published_by_its_own_push_only(tmp_path, monkeypatch):
    """The completed path already pushes inside `_execute_manifest`; the
    run-level publish then finds nothing left and does not push again."""
    monkeypatch.delenv(worker.NO_PUSH_ENV, raising=False)
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    remote = _with_bare_remote(home, tmp_path)
    _fake_two_phase(monkeypatch)
    pushes = []
    real = overseer_run.verbs.push_pending
    monkeypatch.setattr(overseer_run.verbs, "push_pending", lambda h: pushes.append(h) or real(h))

    result = overseer_run.run(home, dry_run=False)

    assert result.status == "applied", result
    assert _published(home, remote)
    assert len(pushes) == 1
    assert all(row.get("status") != "push" for row in overseer_run.read_journal(home))


# ------------------------------------ questions, journal, manual runs (2026-09-24)
#
# The second real overseer run (02227dc1, 2026-09-24) wrote ten questions and
# was refused whole by "at most three questions are permitted". The user's
# words: "i think we uncap the number of questions, but make damn well sure
# it's being prompted well and using its questions well" and "user initiated
# runs don't count toward the weekly limit."


def _wrap_phases(monkeypatch, *, a_entry=None, b_entry=None, questions=None,
                 raw_questions=None, report_extra=0, a_fail=False, b_fail=False):
    """Wrap whatever fake is installed: record each phase's stage as the
    model found it, append a journal entry the way the model would, and
    optionally replace questions.yaml / lengthen the report / fail."""
    seen: dict[str, object] = {}
    inner = overseer_run.invocation.write_session

    def stage_texts(stage):
        return {
            path.relative_to(stage).as_posix(): path.read_text(encoding="utf-8", errors="replace")
            for path in sorted(stage.rglob("*")) if path.is_file()
        }

    def invoke(spec):
        # SK4 (2026-10-31): phase S, skill discovery, is recorded as "s" and
        # given no entry, file or failure of A's or B's.
        phase = {"phase-a": "a", "phase-s": "s"}.get(spec.label, "b")
        stage = spec.cwd
        seen[f"{phase}_stage"] = stage_texts(stage)
        seen[f"{phase}_prompt"] = spec.prompt
        seen[f"{phase}_containment"] = spec.containment
        outcome = inner(spec)
        if phase == "s":
            return outcome
        entry = a_entry if phase == "a" else b_entry
        if entry is not None:
            with (stage / "journal.md").open("a", encoding="utf-8") as fh:
                fh.write(entry)
        if phase == "b":
            if raw_questions is not None:
                (stage / "questions.yaml").write_text(raw_questions, encoding="utf-8")
            elif questions is not None:
                _dump(stage / "questions.yaml", {"questions": questions})
            if report_extra:
                report = stage / "report.md"
                report.write_text(
                    report.read_text(encoding="utf-8")
                    + "".join(f"- extra model prose {n}\n" for n in range(report_extra)),
                    encoding="utf-8",
                )
        if (phase == "a" and a_fail) or (phase == "b" and b_fail):
            return _turn_limited()
        return outcome

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)
    return seen


def _ask(qid, case_id, n=1):
    return {
        "id": qid, "kind": "ask", "cases": [case_id],
        "text": f"Should lesson {n} become a skill? Yes scaffolds it; no parks it.",
        "why": f"decides where lesson {n} is routed",
        "default": f"I left lesson {n} where it is this week.",
    }


def _refused_section(home):
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    return report.split("## Refused / could not do\n", 1)[1]


def _index(home):
    return YAML(typ="safe").load(
        (home / "overseer" / "open-questions.yaml").read_text(encoding="utf-8")
    )["questions"]


def test_ten_valid_questions_apply_and_are_all_indexed(tmp_path, monkeypatch):
    """The 02227dc1 shape: ten questions. Before, "at most three" refused it."""
    home = make_home(tmp_path)
    _rid, case_id = _seed_decided_case(home, tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_two_phase(monkeypatch)
    asked = [_ask(f"q-question-{n}", case_id, n) for n in range(10)]
    _wrap_phases(monkeypatch, questions=asked)

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code, result.refused) == ("applied", 0, 0), result
    index = _index(home)
    assert [row["id"] for row in index] == [row["id"] for row in asked]
    assert index[3] == {**asked[3]}
    assert "dropped" not in _refused_section(home)


def test_a_mixed_questions_file_keeps_the_valid_and_names_the_dropped(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _rid, case_id = _seed_decided_case(home, tmp_path)
    reading = user_model.add_entry(
        home, container="C", title="prefers plain words", because="said so",
        source="system-reading", by="overseer", statements=["stmt-00000001"], ref=case_id,
    )
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_two_phase(monkeypatch)
    valid_ask = _ask("q-diagram-skill", case_id)
    _wrap_phases(monkeypatch, questions=[
        {"id": f"{reading}@r1", "kind": "reading", "cases": [case_id]},
        valid_ask,
        {"id": f"{reading}@r2", "kind": "reading", "cases": [case_id]},
        {"id": "q-no-text", "kind": "ask", "cases": [case_id], "why": "matters"},
        {**valid_ask, "text": "A second question under the same id?"},
    ])

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code, result.refused) == ("applied", 0, 0), result
    # S-117: a reading is no longer asked, current or not.
    assert [row["id"] for row in _index(home)] == ["q-diagram-skill"]
    refused = _refused_section(home)
    for revision in (1, 2):
        assert (
            f"- question {reading}@r{revision}: dropped — {overseer_run._READING_DROPPED}"
        ) in refused
    assert "- question q-no-text: dropped — an ask needs non-empty text" in refused
    assert "- question q-diagram-skill: dropped — duplicate id" in refused
    assert refused.count("dropped") == 4


def test_a_malformed_questions_file_is_zero_questions_and_one_line(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_two_phase(monkeypatch)
    _wrap_phases(monkeypatch, raw_questions="- just\n- a list\n")

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code) == ("applied", 0), result
    assert _index(home) == []
    refused = _refused_section(home)
    assert "- question questions.yaml: dropped — not a mapping with a questions list" in refused
    assert refused.count("dropped") == 1


def test_a_secret_in_one_ask_drops_that_ask_not_the_run(tmp_path, monkeypatch):
    """questions.yaml is left out of the whole-stage secret scan, which would
    refuse the run; the one ask is scanned and dropped instead."""
    home = make_home(tmp_path)
    _rid, case_id = _seed_decided_case(home, tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_two_phase(monkeypatch)
    leaky = {**_ask("q-leaky", case_id), "text": "Rotate " + "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789?"}
    _wrap_phases(monkeypatch, questions=[leaky, _ask("q-clean", case_id)])

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "applied", result
    assert [row["id"] for row in _index(home)] == ["q-clean"]
    assert "- question q-leaky: dropped — text matched the secret scan (github-token)" in _refused_section(home)
    assert "ghp_" not in _git(home, "log", "-p", "--all")


def test_a_long_report_applies_and_is_published_whole(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_two_phase(monkeypatch)
    _wrap_phases(monkeypatch, report_extra=60)

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code) == ("applied", 0), result
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    assert "- extra model prose 0\n" in report and "- extra model prose 59\n" in report
    assert "- report: ran to 75 lines (guide is 60)" in _refused_section(home)


def _journal_file(home, result):
    date = execution_evidence.read_manifest(home, result.run)["date"] if (
        home / "cases" / "runs" / f"{result.run}.json"
    ).exists() else time.strftime("%Y-%m-%d", time.gmtime())
    return overseer_run.model_journal_ledger_path(home, date, result.run)


_ENTRY_A = "## phase A · first look\nids: case-00000001\nthe blind views look thin\n"
_ENTRY_B = "## phase B · after the rationale\nids: lrn-01020304\nchanged my mind\n"


def test_the_journal_exists_before_phase_a_survives_into_b_and_is_committed(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_two_phase(monkeypatch)
    seen = _wrap_phases(monkeypatch, a_entry=_ENTRY_A, b_entry=_ENTRY_B)

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "applied", result
    header = seen["a_stage"]["journal.md"]
    assert header.startswith(f"# Overseer journal — run {result.run}, ")
    assert header.count("\n") == 1, "phase A starts with the header line only"
    assert seen["b_stage"]["journal.md"] == header + _ENTRY_A, "phase A's entry reaches phase B"
    path = _journal_file(home, result)
    assert path.relative_to(home).as_posix().startswith("overseer/journal/")
    assert _git(home, "show", f"HEAD:{path.relative_to(home).as_posix()}") == header + _ENTRY_A + _ENTRY_B
    assert _git(home, "status", "--porcelain") == ""


def test_a_header_only_journal_is_not_committed(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_two_phase(monkeypatch)
    _wrap_phases(monkeypatch)

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "applied", "positive control: the run committed its finalize"
    assert (home / "overseer" / "latest-report.md").is_file()
    assert not (home / "overseer" / "journal").exists()


@pytest.mark.parametrize("phase", ["a", "b"])
def test_a_failed_phase_commits_its_journal_with_the_failure_note(tmp_path, monkeypatch, phase):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_two_phase(monkeypatch)
    _wrap_phases(
        monkeypatch, a_entry=_ENTRY_A, b_entry=_ENTRY_B,
        a_fail=phase == "a", b_fail=phase == "b",
    )

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "refused", result
    notes = overseer_run._committed_failure_notes(home, _this_week())
    assert len(notes) == 1, "positive control: the failure note was committed"
    rel = _journal_file(home, result).relative_to(home).as_posix()
    committed = _git(home, "show", f"HEAD:{rel}")
    assert _ENTRY_A in committed
    assert (_ENTRY_B in committed) == (phase == "b")
    changed = _git(home, "show", "--name-only", "--format=", "HEAD").split()
    assert rel in changed and notes[0] in changed, "one commit carries both"


def test_a_secret_in_the_journal_commits_a_stub_and_changes_nothing_else(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_two_phase(monkeypatch)
    _wrap_phases(
        monkeypatch, a_entry=_ENTRY_A,
        b_entry="## phase B · oops\ntoken = ghp_abcdefghijklmnopqrstuvwxyz123456\n",
    )

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code) == ("applied", 0), result
    rel = _journal_file(home, result).relative_to(home).as_posix()
    committed = _git(home, "show", f"HEAD:{rel}")
    assert "journal withheld: secret scan matched credential-assignment at line 6" in committed, committed
    assert "ghp_" not in _git(home, "log", "-p", "--all")
    assert any(row.get("status") == "journal-withheld" for row in overseer_run.read_journal(home))


def test_no_stage_ever_receives_an_earlier_runs_journal(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    earlier = home / "overseer" / "journal" / "2026-09-01-deadbeef.md"
    earlier.parent.mkdir(parents=True, exist_ok=True)
    earlier.write_text("# Overseer journal — run deadbeef\nEARLIER-RUN-MARK\n", encoding="utf-8")
    commit_all(home, "an earlier run's journal")
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_two_phase(monkeypatch)
    seen = _wrap_phases(monkeypatch, a_entry=_ENTRY_A)

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert result.status == "applied"
    assert "journal.md" in seen["a_stage"] and "journal.md" in seen["b_stage"], "positive control"
    for phase in ("a_stage", "b_stage"):
        for name, text in seen[phase].items():
            assert "EARLIER-RUN-MARK" not in text, (phase, name)
            assert "deadbeef" not in name


def test_a_resumed_run_keeps_its_journal(tmp_path, monkeypatch):
    """A run that halted after its recipe was committed: the journal is in
    that commit, and the resume carries it back into the rebuilt stage and
    the finalize commit."""
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    _wrap_phases(monkeypatch, a_entry=_ENTRY_A, b_entry=_ENTRY_B)
    _silence_notifications(monkeypatch)
    _dispatch_returning(monkeypatch, 6, only_first=True)

    first = overseer_run.run(home, dry_run=False, no_push=True)
    assert first.status == "partial", "positive control: run 1 really did stall"
    rel = _journal_file(home, first).relative_to(home).as_posix()
    expected = _git(home, "show", f"HEAD:{rel}")
    assert _ENTRY_A in expected and _ENTRY_B in expected

    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("a resume must not invoke the model"),
    )
    second = overseer_run.run(home, dry_run=False, no_push=True)

    assert (second.run, second.status) == (first.run, "applied")
    assert (overseer_run.workspace_dir(home) / "journal.md").read_text(encoding="utf-8") == expected
    assert _git(home, "show", f"HEAD:{rel}") == expected


def test_phase_sessions_get_edit_confined_exactly_as_write(tmp_path, monkeypatch):
    import asyncio

    from self_learn.invocation_sdk import charter

    home = make_home(tmp_path)
    _fake_two_phase(monkeypatch)
    seen = _wrap_phases(monkeypatch)
    result = overseer_run.run(home, dry_run=True, no_push=True)
    assert result.status == "dry-run"
    stage = overseer_run.workspace_dir(home)
    for phase in ("a_containment", "b_containment"):
        containment = seen[phase]
        assert containment.allowed_tools.split(",") == ["Read", "Grep", "Glob", "Write", "Edit"]
        assert containment.write_globs == (f"{overseer_run.workspace_dir(home)}/**",)
        decide = charter.build_can_use_tool(containment)
        for target, allowed in (
            (stage / "journal.md", True),
            (stage.parent / "steward" / "x.md", False),
            (home / "overseer" / "latest-report.md", False),
        ):
            verdicts = {
                tool: type(asyncio.run(decide(tool, {"file_path": str(target)}, None))).__name__
                for tool in ("Write", "Edit")
            }
            assert verdicts["Write"] == verdicts["Edit"], (target, verdicts)
            assert (verdicts["Edit"] == "PermissionResultAllow") is allowed, (target, verdicts)


def _without_paragraph(prompt: str, first: str, followers: tuple[str, ...]) -> str:
    """*prompt* without the paragraph that starts at *first*, up to the
    nearest of *followers* after it (the paragraph that follows)."""
    start = prompt.find(first)
    if start < 0:
        return prompt
    ends = [at for at in (prompt.find(word, start + 1) for word in followers) if at > start]
    assert ends, f"the {first!r} paragraph is followed by one of {followers}"
    return prompt[:start] + prompt[min(ends):]


def _without_notices_paragraph(prompt: str) -> str:
    """*prompt* without phase B's two capped file paragraphs: notices.yaml's
    (S-106) and, after it, hosts.yaml's (S-112: a one-line `why` of at
    most N characters, at most N registrations a run). Each is cut on its own,
    up to the paragraph that follows it, so a cut never runs past its paragraph
    (integration w31b: the two together are longer than one paragraph's bound)."""
    cut = _without_paragraph(
        prompt, "notices.yaml is optional", ("hosts.yaml is optional", "user-model-delta.yaml is")
    )
    return _without_paragraph(cut, "hosts.yaml is optional", ("user-model-delta.yaml is",))


def test_both_prompts_carry_the_journal_and_phase_b_the_question_bar(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _fake_two_phase(monkeypatch)
    seen = _wrap_phases(monkeypatch)
    overseer_run.run(home, dry_run=True, no_push=True)
    a, b = str(seen["a_prompt"]), str(seen["b_prompt"])
    for prompt, phase in ((a, "A"), (b, "B")):
        assert "Keep a work log in journal.md in this stage for the whole run" in prompt
        assert "what evidence, if it turned up, would change the decision" in prompt
        assert "the old view, the new view, and the finding that changed it" in prompt
        assert "options you considered" not in prompt
        assert "No later run reads it." in prompt
        assert "## phase <A|B> · <a few words>" in prompt
        assert f"You are in phase {phase} now." in prompt
        # The bar is against capping questions (d07ae48). Integration
        # 2026-10-31: cures lane D's notices paragraph carries its own caps,
        # which the decision register sets (S-106: one sentence of at
        # most N characters, at most five a run), so it is cut out first.
        uncapped = _without_notices_paragraph(prompt)
        assert "at most" not in uncapped.lower()
        assert "three questions" not in prompt.lower()
    # control: the paragraph is there in B, and the cut takes only it
    assert "notices.yaml is optional" in b and "at most" in b.lower()
    cut = _without_notices_paragraph(b)
    assert "notices.yaml is optional" not in cut and "user-model-delta.yaml is" in cut
    assert "hosts.yaml is optional" in b and "hosts.yaml is optional" not in cut
    notices_only = _without_paragraph(
        b, "notices.yaml is optional", ("hosts.yaml is optional", "user-model-delta.yaml is")
    )
    hosts_only = _without_paragraph(b, "hosts.yaml is optional", ("user-model-delta.yaml is",))
    assert len(b) - len(notices_only) < 2000
    assert len(b) - len(hosts_only) < 2000
    assert len(b) - len(cut) == (len(b) - len(notices_only)) + (len(b) - len(hosts_only))
    assert "The log records only what you read in this stage; you have not seen the steward's decisions." in a
    assert "you have not seen the steward's decisions" not in b
    assert "There is no limit on\nhow many you ask" in b
    assert "A question clears the bar only when all three hold" in b
    assert "clears the bar" not in a
    # S-117: one kind, a default on every ask, no readings asked.
    assert "Every question is {id, kind: ask, cases, text, why, default}" in b
    assert "You never wait for an answer." in b
    assert "Never ask the user to confirm or correct one of your readings of them" in b
    assert "kind: reading asks" not in b
    assert "structured ids and affected case ids only" not in b
    assert "answers.yaml" in b


def test_phase_b_sees_the_users_answers_to_earlier_asks(tmp_path, monkeypatch):
    from self_learn import statements

    home = make_home(tmp_path)
    statements.add(
        home, verbatim="Yes, build it.", recorded_by="human",
        source={"message_ref": "conversation:obs-0000abcd", "surface": "conversation"},
        answers={"kind": "question", "ref": "q-diagram-skill", "text": "- q-diagram-skill: build it?"},
    )
    statements.add(
        home, verbatim="Not a question answer.", recorded_by="human",
        source={"message_ref": "conversation:obs-0000abce", "surface": "conversation"},
        answers={"kind": "proposition", "ref": "um-1a2b@r1", "text": "- um-1a2b@r1"},
    )
    _fake_two_phase(monkeypatch)
    seen = _wrap_phases(monkeypatch)
    overseer_run.run(home, dry_run=True, no_push=True)
    answers = YAML(typ="safe").load(seen["b_stage"]["answers.yaml"])["answers"]
    # S-117: a correction of a reading reaches phase B too,
    # now that readings are no longer asked; each row says which it is.
    by_ref = {row["ref"]: row for row in answers}
    assert set(by_ref) == {"q-diagram-skill", "um-1a2b@r1"}
    assert by_ref["um-1a2b@r1"]["kind"] == "proposition"
    assert by_ref["um-1a2b@r1"]["verbatim"] == "Not a question answer."
    answers = [row for row in answers if row["kind"] == "question"]
    assert [row["ref"] for row in answers] == ["q-diagram-skill"]
    assert answers[0]["verbatim"] == "Yes, build it."
    assert answers[0]["asked"] == "- q-diagram-skill: build it?"
    assert answers[0]["scope"] == {"level": "user", "host": None}
    assert "answers.yaml" not in seen["a_stage"]


# --- manual runs (section 6)


def _counted_note(home, week, name, text):
    path = home / "overseer" / "failures" / week / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    commit_all(home, f"seed note {name}")


def _week_notes(home, week):
    return _git(
        home, "ls-tree", "-r", "--name-only", "HEAD", "--", f"overseer/failures/{week}"
    ).split()


def test_a_manual_failed_run_adds_nothing_to_the_week(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_phases_by_label(monkeypatch, b_limit=True)
    week = _this_week()

    result = overseer_run.run(home, dry_run=False, no_push=True, manual=True)

    assert result.status == "refused"
    rows = _week_notes(home, week)
    assert len(rows) == 1, "positive control: the manual note IS committed"
    assert "- trigger: manual" in _git(home, "show", f"HEAD:{rows[0]}")
    assert overseer_run.week_attempts(home, week) == 0
    starts = [row for row in overseer_run.read_journal(home) if row.get("status") == "attempt-start"]
    assert starts[-1].get("trigger") == "manual"


def test_a_scheduled_note_and_a_legacy_note_still_count(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_phases_by_label(monkeypatch, b_limit=True)
    week = _this_week()

    assert overseer_run.run(home, dry_run=False, no_push=True).status == "refused"
    rows = _week_notes(home, week)
    assert "- trigger: scheduled" in _git(home, "show", f"HEAD:{rows[0]}")
    assert overseer_run.week_attempts(home, week) == 1
    _counted_note(home, week, "2026-01-01T00-00-00Z-legacy00.md", "# old note\n\n- failure: exit\n")
    assert overseer_run.week_attempts(home, week) == 2
    starts = [row for row in overseer_run.read_journal(home) if row.get("status") == "attempt-start"]
    assert "trigger" not in starts[-1]


def test_three_manual_failures_do_not_close_the_week(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    notices = _silence_notifications(monkeypatch)
    _fake_phases_by_label(monkeypatch, b_limit=True)
    week = _this_week()
    for _ in range(4):
        assert overseer_run.run(home, dry_run=False, no_push=True, manual=True).status == "refused"
    assert len(_week_notes(home, week)) == 4, "positive control: four attempts really ran"
    assert overseer_run.week_attempts(home, week) == 0
    assert not overseer_run.week_closed(home, week)
    assert not overseer_run.week_done(home, overseer_run.week_boundary(time.time()))
    assert not any("was closed" in summary for _c, summary, _i in notices)


def test_a_manual_run_is_not_held_by_a_done_or_closed_week(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_phases_by_label(monkeypatch)
    assert overseer_run.run(home, dry_run=False, no_push=True).status == "applied"
    assert overseer_run.run(home, dry_run=False, no_push=True).status == "held-week-done", (
        "positive control: a scheduled completion holds a later scheduled run"
    )
    assert overseer_run.run(home, dry_run=False, no_push=True, manual=True).status == "applied"

    closed = make_home(tmp_path / "closed")
    _fake_phases_by_label(monkeypatch, b_limit=True)
    for _ in range(3):
        overseer_run.run(closed, dry_run=False, no_push=True)
    assert overseer_run.week_closed(closed, _this_week()), "positive control: the week is closed"
    _fake_phases_by_label(monkeypatch)
    assert overseer_run.run(closed, dry_run=False, no_push=True, manual=True).status == "applied"


def test_a_manual_completion_does_not_hold_the_scheduled_run(tmp_path, monkeypatch):
    """The user's choice, "No, Sunday still runs": a manual run that
    completes is not the week's review."""
    home = make_home(tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_phases_by_label(monkeypatch)

    manual = overseer_run.run(home, dry_run=False, no_push=True, manual=True)
    assert manual.status == "applied", "positive control: the manual run completed"
    assert (home / "overseer" / "latest-report.md").is_file()
    assert (home / "overseer" / "coverage.yaml").is_file()
    assert execution_evidence.read_manifest(home, manual.run)["trigger"] == "manual"
    assert not overseer_run.week_done(home, overseer_run.week_boundary(time.time()))
    assert not overseer_run.previous_run_exists(home)
    assert overseer_run.last_run_iso(home) is None

    scheduled = overseer_run.run(home, dry_run=False, no_push=True)
    assert scheduled.status == "applied", scheduled
    assert overseer_run.week_done(home, overseer_run.week_boundary(time.time()))
    assert overseer_run.run(home, dry_run=False, no_push=True).status == "held-week-done"


def test_the_cli_run_is_manual_and_serve_is_not(tmp_path, monkeypatch):
    from self_learn import serve

    calls = []

    def fake_run(home, **kwargs):
        calls.append(kwargs)
        return overseer_run.RunResult("disabled", 0, "run00000")

    monkeypatch.setattr(overseer_run, "run", fake_run)
    monkeypatch.setenv("SELF_LEARN_HOME", str(make_home(tmp_path)))
    parser = argparse.ArgumentParser()
    overseer_cli.add_parser(parser.add_subparsers(dest="verb", required=True))
    assert overseer_cli.dispatch(parser.parse_args(["overseer", "run"])) == 0
    assert calls[-1].get("manual") is True
    serve._run_overseer_job(tmp_path)
    assert len(calls) == 2, "positive control: serve's job called the runner"
    assert calls[-1].get("manual", False) is False


def test_a_manual_run_resumes_committed_work_without_counting_an_attempt(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    rid, parked = _seed_parked_hook(home, tmp_path)
    _enabled(monkeypatch)
    _fake_hook_phases(monkeypatch, rid, parked)
    _silence_notifications(monkeypatch)
    dispatched = _dispatch_returning(monkeypatch, 6, only_first=True)
    week = _this_week()

    first = overseer_run.run(home, dry_run=False, no_push=True)
    assert first.status == "partial", "positive control: the scheduled run stalled"
    assert overseer_run.week_attempts(home, week) == 1
    monkeypatch.setattr(
        overseer_run.invocation, "write_session",
        lambda spec: pytest.fail("a resume must not invoke the model"),
    )

    second = overseer_run.run(home, dry_run=False, no_push=True, manual=True)

    assert (second.run, second.status) == (first.run, "applied")
    assert dispatched == [1, 1], "the manual run resumed the committed work"
    assert execution_evidence.read_manifest(home, first.run)["attempt_count"] == 1
    assert overseer_run.week_attempts(home, week) == 1


def test_both_overseer_phases_run_with_auto_memory_off(tmp_path, monkeypatch):
    """2026-09-24: phase-B session 94505169 (run 02227dc1) wrote three notes
    into Claude Code's memory folder for the stage path, which never
    changes, so every later overseer session -- the blind phase A included
    -- would have loaded them. Both phases carry the switch into the
    environment the SDK hands Claude Code."""
    from self_learn.invocation_sdk.backend import CliSessionPolicy

    home = make_home(tmp_path)
    _fake_two_phase(monkeypatch)
    seen: list[object] = []
    inner = overseer_run.invocation.write_session

    def capture(spec):
        seen.append(spec)
        return inner(spec)

    monkeypatch.setattr(overseer_run.invocation, "write_session", capture)
    assert overseer_run.run(home, dry_run=True, no_push=True).status == "dry-run"
    assert [spec.label for spec in seen] == ["phase-a", "phase-s", "phase-b"]  # SK4, 2026-10-31
    for spec in seen:
        assert CliSessionPolicy(spec).env().get("CLAUDE_CODE_DISABLE_AUTO_MEMORY") == "1", spec.label


# --- 2026-09-27: a malformed finding costs that finding, not the run ------
# Run a3c1df7c examined 52 of 57 cases, then one dependency-moved finding
# without a ref refused the whole run. The user's words: "Make the fix."


def _seed_case(home, tmp_path, rid, outcome):
    create_record(home, make_behavior(record_id=rid))
    commit_all(home, f"record seed {rid}")
    path = tmp_path / f"case-{rid}.yaml"
    _dump(path, {
        "kind": "resolution", "trigger": "nightly", "outcome": outcome,
        "records": [rid], "scope": "skill:s", "question": f"what of {rid}?",
        "evidence": [{"ref": f"record:{rid}", "quote": "status: pending"}],
        "decision": {"verb": outcome, "because": "judged", "confidence": "settled"},
    })
    return cases.record(home, path, actor="steward")


def _fake_cases_phases(monkeypatch, case_ids, findings=None, raw_findings=None):
    """Phase A selects *case_ids*; phase B writes *findings* (or the raw
    *raw_findings* text) and a clean everything else."""
    def invoke(spec):
        stage = spec.cwd
        if spec.label == "phase-a":
            _dump(stage / "selection.yaml", {
                "cases": [{"id": cid} for cid in case_ids],
                "why_these": "oldest", "why_stopped": "enough",
            })
            _dump(stage / "initial-views.yaml", {"cases": [{
                "id": cid, "what_i_would_do": "keep", "why": "held",
                "what_evidence_decides_it": "record evidence", "confidence": "clear",
            } for cid in case_ids]})
        else:
            headings = [
                "Examined", "Decided in the user's stead", "Hooks", "User model",
                "Catalogue health", "Questions for you", "Refused / could not do",
            ]
            (stage / "report.md").write_text(
                "# draft\n" + "\n".join(f"## {h}\n- none" for h in headings) + "\n",
                encoding="utf-8",
            )
            _dump(stage / "sheet.yaml", {"version": 1, "items": []})
            if raw_findings is not None:
                (stage / "findings.yaml").write_text(raw_findings, encoding="utf-8")
            else:
                _dump(stage / "findings.yaml", {"findings": findings or []})
            _dump(stage / "questions.yaml", {"questions": []})
            _dump(stage / "user-model-delta.yaml", {"updates": []})
        return type("SdkLike", (), {
            "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1,
        })()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)


def test_a_dependency_moved_finding_without_ref_is_dropped_not_the_run(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    kept = _seed_case(home, tmp_path, "lrn-0a000001", "reject")
    other = _seed_case(home, tmp_path, "lrn-0a000002", "reject")
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_cases_phases(monkeypatch, [kept, other], findings=[
        {"case": kept, "kind": "examined", "text": "decision held"},
        {"case": other, "kind": "examined", "text": "also held"},
        {"case": other, "kind": "dependency-moved", "text": "SECRET-FREE-MARKER moved"},
        {"case": kept, "kind": "dependency-moved", "text": "the skill moved", "ref": "skill:s"},
    ])
    _wrap_phases(monkeypatch, questions=[_ask("q-kept", kept)])

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code, result.refused) == ("applied", 0, 0), result
    refused = _refused_section(home)
    assert f"- finding 3 (case {other}): dropped — dependency-moved needs a ref" in refused
    assert refused.count("dropped") == 1
    assert "SECRET-FREE-MARKER" not in refused, "the finding's text is never quoted"
    # The rest of the run is kept: the question is indexed, both examined
    # observations and the valid dependency-moved one landed.
    assert [row["id"] for row in _index(home)] == ["q-kept"]
    kept_view = cases.show(home, kept, evidence_only=False).sections["Later observations"]
    other_view = cases.show(home, other, evidence_only=False).sections["Later observations"]
    assert "decision held" in kept_view and "the skill moved" in kept_view
    assert "also held" in other_view and "SECRET-FREE-MARKER" not in other_view
    record = execution_evidence.read_manifest(home, result.run)
    assert f"finding 3 (case {other}): dropped — dependency-moved needs a ref" in record["runner_notes"]


def test_a_selected_case_with_no_examined_finding_is_not_examined_and_not_covered(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    examined = _seed_case(home, tmp_path, "lrn-0b000001", "reject")
    skipped = _seed_case(home, tmp_path, "lrn-0b000002", "defer")
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_cases_phases(monkeypatch, [examined, skipped], findings=[
        {"case": examined, "kind": "examined", "text": "decision held"},
        {"case": skipped, "kind": "examined", "text": ""},
    ])

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code) == ("applied", 0), result
    refused = _refused_section(home)
    assert f"- finding 2 (case {skipped}): dropped — a finding needs non-empty text" in refused
    assert f"- case {skipped}: not examined — no valid examined finding" in refused
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    assert f"- Cases examined: {examined} (1 of 2)" in report
    coverage = YAML(typ="safe").load((home / "overseer" / "coverage.yaml").read_text(encoding="utf-8"))
    strata = coverage["strata"]
    reject_key = next(key for key in strata if key.startswith("reject/") and strata[key]["status"] != "empty")
    defer_key = next(key for key in strata if key.startswith("defer/") and strata[key]["status"] != "empty")
    # Positive control: the validly examined case's stratum advanced.
    assert strata[reject_key]["status"] == "examined"
    assert strata[reject_key]["cumulative_count"] == 1
    assert strata[reject_key]["last_examined_at"] is not None
    # The case with no valid examined finding did not.
    assert strata[defer_key]["status"] == "unexamined"
    assert strata[defer_key]["cumulative_count"] == 0
    assert strata[defer_key]["last_examined_at"] is None
    assert coverage["examined_count"] == 1
    assert _git(home, "status", "--porcelain") == ""


def test_a_selected_parked_case_decided_by_its_successor_counts_as_examined(tmp_path, monkeypatch):
    """Health check 2026-12-07 (A1): every weekly report since at least
    11-08 said "case X: not examined — no valid examined finding" for the
    selected parked cases it decided that same run through a successor (the
    prompt sends what it found about a parked case into the successor, not a
    finding). A kept successor now counts as the case's examination, for the
    report and for coverage; a successor that was dropped is named as such."""
    home = make_home(tmp_path)
    decided = _seed_case(home, tmp_path, "lrn-0e000001", "reject")
    first_rid, first_parked = _seed_parked_reject(home, tmp_path)
    second_rid, second_parked = _seed_second_parked(home, tmp_path)
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    selected = [decided, first_parked, second_parked]

    def invoke(spec):
        stage = spec.cwd
        if spec.label == "phase-a":
            _dump(stage / "selection.yaml", {
                "cases": [{"id": cid} for cid in selected],
                "why_these": "oldest", "why_stopped": "enough",
            })
            _dump(stage / "initial-views.yaml", {"cases": [{
                "id": cid, "what_i_would_do": "reject", "why": "narrow",
                "what_evidence_decides_it": "record evidence", "confidence": "clear",
            } for cid in selected]})
        elif spec.label == "phase-b":
            headings = [
                "Examined", "Decided in the user's stead", "Hooks", "User model",
                "Catalogue health", "Questions for you", "Refused / could not do",
            ]
            (stage / "report.md").write_text(
                "# draft\n" + "\n".join(f"## {h}\n- none" for h in headings) + "\n",
                encoding="utf-8",
            )
            # Only the decided case has a finding, as the prompt asks.
            _dump(stage / "findings.yaml", {"findings": [
                {"case": decided, "kind": "examined", "text": "decision held", "holds": True},
            ]})
            _dump(stage / "questions.yaml", {"questions": []})
            _dump(stage / "user-model-delta.yaml", {"updates": []})
            for name, rid, parked, item in (
                ("a", first_rid, first_parked, {"id": first_rid, "verb": "reject"}),
                # A sheet with an unknown key: the pair is dropped whole.
                ("b", second_rid, second_parked, {"id": second_rid, "verb": "reject", "bogus": 1}),
            ):
                _dump(stage / f"case-{name}.yaml", {
                    "kind": "resolution", "trigger": "nightly", "outcome": "reject",
                    "records": [rid], "scope": "skill:s", "question": "reject it?",
                    "supersedes": parked,
                    "evidence": [{"ref": f"record:{rid}", "quote": "status: pending"}],
                    "decision": {"verb": "reject", "because": "too narrow", "confidence": "settled"},
                })
                _dump(stage / f"sheet-{name}.yaml", {"version": 1, "items": [item]})
        else:
            _dump(stage / "skill-candidates.yaml", {"candidates": []})
        return type("SdkLike", (), {
            "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1,
        })()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)

    result = overseer_run.run(home, dry_run=False, no_push=True)

    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    refused = _refused_section(home)
    # Positive control: the first successor landed, the second was dropped.
    assert cases.show(home, first_parked, evidence_only=False) is not None
    assert "case-b.yaml: dropped with sheet-b.yaml" in refused, refused
    assert "unknown key" in refused
    assert str(tmp_path) not in refused
    assert Record.from_path(find_record_path(home, first_rid)).status == "rejected"
    assert Record.from_path(find_record_path(home, second_rid)).status == "pending"
    assert f"case {first_parked}: not examined" not in refused, refused
    assert f"- Cases examined: {decided}, {first_parked} (2 of " in report, report
    assert (
        f"- case {second_parked}: not decided — its successor case-b.yaml was dropped or "
        "only drafted this run, so the case stands as it was; coverage not advanced for it"
    ) in refused, refused
    assert f"case {second_parked}: not examined" not in refused
    coverage = YAML(typ="safe").load((home / "overseer" / "coverage.yaml").read_text(encoding="utf-8"))
    assert coverage["examined_count"] == 2, coverage
    parked_keys = [key for key in coverage["strata"] if key.startswith("parked/")]
    assert any(coverage["strata"][key]["status"] == "examined" for key in parked_keys), coverage
    assert result.status in ("applied", "partial"), result
    assert _git(home, "status", "--porcelain") == ""


def test_a_findings_file_without_a_findings_list_still_refuses_the_run(tmp_path, monkeypatch):
    """The file-shape error is not one item: it still refuses (a regression
    guard -- this behaviour did not change on 2026-09-27)."""
    home = make_home(tmp_path)
    case_id = _seed_case(home, tmp_path, "lrn-0c000001", "reject")
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_cases_phases(monkeypatch, [case_id], raw_findings="findings: not a list\n")

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code) == ("refused", overseer_run.EXIT_REFUSED), result
    assert not (home / "overseer" / "coverage.yaml").exists(), "coverage restored, not advanced"


def test_a_findings_file_that_does_not_parse_examines_no_case_and_does_not_refuse(tmp_path, monkeypatch):
    """2026-09-27, run c2b9192b: a plain `text:` value holding ": " left
    findings.yaml unparseable and refused the whole run. Now it reads as no
    findings: the run completes, no selected case counts as examined, and
    coverage advances for none of them."""
    home = make_home(tmp_path)
    first = _seed_case(home, tmp_path, "lrn-0d000001", "reject")
    second = _seed_case(home, tmp_path, "lrn-0d000002", "defer")
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    _fake_cases_phases(monkeypatch, [first, second], raw_findings=(
        "findings:\n"
        f"  - case: {first}\n"
        "    kind: examined\n"
        "    text: MARKER-7Q held: the decision stands\n"
    ))

    result = overseer_run.run(home, dry_run=False, no_push=True)

    assert (result.status, result.code) == ("applied", 0), result
    refused = _refused_section(home)
    assert (
        "- findings.yaml: cannot parse — mapping values are not allowed here "
        "at line 4, column 25: every finding dropped"
    ) in refused
    assert f"- case {first}: not examined — no valid examined finding" in refused
    assert f"- case {second}: not examined — no valid examined finding" in refused
    assert "MARKER-7Q" not in refused
    report = (home / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    assert "- Cases examined: none (0 of 2)" in report
    coverage = YAML(typ="safe").load((home / "overseer" / "coverage.yaml").read_text(encoding="utf-8"))
    assert coverage["examined_count"] == 0
    assert all(stratum["status"] != "examined" for stratum in coverage["strata"].values())
    assert _git(home, "status", "--porcelain") == ""


def test_both_phase_prompts_ask_for_quoted_or_block_free_text(tmp_path):
    """2026-09-27, run c2b9192b: the model is told how to write a free-text
    YAML value so a ": " inside it still parses."""
    for prompt in (
        overseer_run._phase_a_prompt(tmp_path, 1, 0),
        overseer_run._phase_b_prompt(tmp_path, (), ()),
    ):
        assert "block scalar (`text: |`" in prompt
        assert "double-quoted string" in prompt
        assert 'a bare value that\ncontains ": " does not parse' in prompt


def test_idle_scheduler_reuses_unchanged_manifest_tree(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    run_id = "abcd1234"
    path = execution_evidence.manifest_path(home, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = dict(version=1, actor="overseer", status="complete", run_id=run_id)
    path.write_text(json.dumps(row))
    commit_all(home, "completed example")
    reads = []
    original = execution_evidence.read_manifest
    def count(*args, **kwargs):
        reads.append(args[1])
        return original(*args, **kwargs)
    monkeypatch.setattr(execution_evidence, "read_manifest", count)
    assert not overseer_run.has_unfinished_work(home) and reads == [run_id]
    (home / "unrelated").write_text("another change")
    commit_all(home, "outside the runs tree")
    assert not overseer_run.has_unfinished_work(home)
    assert reads == [run_id]
    path.write_text(json.dumps({**row, "status": "unfinished"}))
    commit_all(home, "unfinished example")
    assert overseer_run.has_unfinished_work(home)
    other = path.with_name("abcd5678.json")
    other.write_text(json.dumps({**row, "status": "unfinished", "run_id": other.stem}))
    commit_all(home, "another unfinished example")
    with pytest.raises(overseer_run.OverseerError, match="more than one"):
        overseer_run.has_unfinished_work(home)
