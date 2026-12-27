"""SK3 -- the overseer builds, changes and retires the skills self-learn
owns, in phase B (skill-writing plan §2 steps 4, 7 and 10, D4, D10, §4.1
row SK3 tests (a)-(f); ``03-decisions.md`` S-107 parts 4-6, with
``overseer.skill_writing`` taking on|off, default on, ``auto`` read as on --
S-107 amended 2026-10-31 removed the one-week drafts-only trial).

Every run here is scripted: the model is the fake ``write_session``
(phase A selects nothing; phase B writes the files each test names), and
the scratch environment is ``test_skill_write``'s (a ledger, a git-mode
skills root with a marketplace, a scratch ``~/.claude``, scratch HOME and
XDG cache). No real model is called.

Red on master: ``self_learn.overseer.skills`` and ``self_learn.skill_writer``
do not exist there, so every test here fails at import.
"""

from __future__ import annotations

import io
import re
import time
from pathlib import Path

import pytest
from ruamel.yaml import YAML

import test_skill_write as sk1
from _test_platform import is_folder_link
from self_learn import batch, cases, scan, settings, skill_registry, skill_writer, verbs
from self_learn.compilers import BEGIN_MARKER
from self_learn.ledger_ops import create_record, find_record_path
from self_learn.overseer import discovery, formats, skills
from self_learn.overseer import run as overseer_run
from self_learn.records import Record
from self_learn.skill_scaffold import SKILL_FRONTMATTER_ALLOWED_KEYS, SKILL_NAME_MAX_CHARS, check_skill
from support import commit_all, git, make_behavior

NAME = sk1.NAME
RID = "lrn-0000c001"
RID2 = "lrn-0000c002"
RID3 = "lrn-0000c003"
HEADINGS = (
    "Examined", "Decided in the user's stead", "Hooks", "User model",
    "Catalogue health", "Questions for you", "Refused / could not do",
)


# ------------------------------------------------------------------ helpers


def _dump(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = io.StringIO()
    YAML().dump(data, stream)
    path.write_text(stream.getvalue(), encoding="utf-8")


def _load(path: Path):
    return YAML(typ="safe").load(path.read_text(encoding="utf-8"))


@pytest.fixture
def env(tmp_path, monkeypatch) -> sk1.Env:
    environment = sk1.Env(tmp_path, monkeypatch)
    real = settings.resolve_setting

    def resolve(home, setting):
        if setting.name == "overseer.enabled":
            return True, "test"
        return real(home, setting)

    monkeypatch.setattr(settings, "resolve_setting", resolve)
    return environment


def _set_writing(env: sk1.Env, value: str | None) -> None:
    """Write ``overseer.skill_writing`` into the SCRATCH ledger's
    config.yaml (a test fixture; never a real config)."""
    path = env.home / "config.yaml"
    if value is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(f"overseer:\n  skill_writing: {value}\n", encoding="utf-8")
    if git(env.home, "status", "--porcelain").stdout:
        commit_all(env.home, "test: skill_writing")


def _lesson(env: sk1.Env, rid: str) -> None:
    create_record(env.home, make_behavior(scope="skill:s", record_id=rid))
    commit_all(env.home, f"seed {rid}")


def _status(env: sk1.Env, rid: str) -> str:
    return Record.from_path(find_record_path(env.home, rid)).status


def _case(rids, *, name=NAME, kind="maintenance", outcome="route", supersedes=None, lessons=None):
    data = {
        "kind": kind, "trigger": "weekly", "outcome": outcome, "records": list(rids),
        "scope": "skill:s", "question": "Should these lessons live in one skill?",
        "evidence": [{"ref": f"record:{rid}", "quote": "status: pending"} for rid in rids],
        "decision": {
            "verb": outcome, "because": "they are steps of one task", "confidence": "settled",
            "skill": {
                "name": name, "why": "one task-shaped trigger",
                "lessons": list(lessons if lessons is not None else rids),
            },
        },
    }
    if supersedes is not None:
        data["supersedes"] = supersedes
    return data


def _route_sheet(rids, name=NAME):
    return {"version": 1, "items": [
        {"id": rid, "verb": "route", "dest": f"new-skill:{name}"} for rid in rids
    ]}


def _write_folder(stage: Path, name: str, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = stage / skills.STAGE_SKILLS_DIR / name / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _phases(monkeypatch, write_b, *, seen: dict | None = None):
    """The fake model: phase A selects nothing; phase B writes the four
    required files, then whatever *write_b(stage)* writes. With no pair
    it writes an empty ``sheet.yaml``."""
    calls = []

    def invoke(spec):
        calls.append(spec)
        stage = spec.cwd
        if spec.label == "phase-s":
            # SK4 (2026-10-31): skill discovery, in its own workspace, finds
            # nothing; phase B's skill steps are what these tests drive.
            _dump(stage / discovery.CANDIDATES_FILE, {"candidates": []})
            return type("SdkLike", (), {
                "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1,
            })()
        if spec.label == "phase-a":
            _dump(stage / "selection.yaml", {"cases": [], "why_these": "none", "why_stopped": "none"})
            _dump(stage / "initial-views.yaml", {"cases": []})
        else:
            (stage / "report.md").write_text(
                "# draft\n" + "\n".join(f"## {h}\n- none" for h in HEADINGS) + "\n",
                encoding="utf-8",
            )
            _dump(stage / "findings.yaml", {"findings": []})
            _dump(stage / "questions.yaml", {"questions": []})
            _dump(stage / "user-model-delta.yaml", {"updates": []})
            if seen is not None:
                seen["stage"] = {
                    p.relative_to(stage).as_posix(): p.read_text(encoding="utf-8")
                    for p in stage.rglob("*") if p.is_file()
                }
                seen["secret_files"] = overseer_run._secret_files(stage)
            write_b(stage)
            if not any(stage.glob("sheet-*.yaml")) and not (stage / "sheet.yaml").exists():
                _dump(stage / "sheet.yaml", {"version": 1, "items": []})
        return type("SdkLike", (), {
            "ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1,
        })()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)
    return calls


def _run(env: sk1.Env, **kwargs):
    kwargs.setdefault("no_push", True)
    kwargs.setdefault("manual", True)
    return overseer_run.run(env.home, **kwargs)


def _report(result) -> str:
    return Path(result.report).read_text(encoding="utf-8")


def _section(report: str, heading: str) -> str:
    start = report.index(f"## {heading}")
    end = report.find("\n## ", start + 1)
    return report[start:] if end == -1 else report[start:end]


def _week() -> str:
    return overseer_run.week_key(overseer_run.week_boundary(time.time()))


def _build_b(rids, *, files=None, name=NAME):
    def write_b(stage: Path) -> None:
        _write_folder(stage, name, files if files is not None else sk1.draft(name))
        _dump(stage / "case-build.yaml", _case(rids, name=name))
        _dump(stage / "sheet-build.yaml", _route_sheet(rids, name))
    return write_b


# ===================================================== writing on/off: reading


def test_skill_writing_defaults_to_on_reads_on_and_off_and_reads_auto_as_on(env):
    """S-107 amended 2026-10-31: two values, ``on`` the default; ``auto``, the
    old default, reads as on (it meant "write" after one week)."""
    assert skills.writing_mode(env.home) == ("on", None)
    for value, mode in (("on", "on"), ("off", "off"), ("auto", "on")):
        _set_writing(env, f'"{value}"')
        assert skills.writing_mode(env.home) == (mode, None), value


@pytest.mark.parametrize("raw", ["false", "true", "maybe", "null", "1", '"of"'])
def test_any_other_value_reads_as_off_with_a_note(env, raw):
    """S-107 part 6: a mistyped rollback fails closed -- a YAML
    boolean included, which the generic resolver would read as the
    default (``on``)."""
    _set_writing(env, raw)
    mode, note = skills.writing_mode(env.home)
    assert mode == "off"
    assert note is not None and "reads as off" in note
    assert skills.writing_state(env.home).deploy is False


def test_writing_state_deploys_exactly_when_on_and_an_old_trial_file_changes_nothing(env):
    """S-107 amended 2026-10-31: ``deploy`` is ``mode == "on"``; the trial and
    its file are gone, and a ``writing-trial.yaml`` an older run left in a
    ledger turns nothing on or off."""
    state = skills.writing_state(env.home)
    assert state.mode == "on" and state.deploy
    assert set(state.to_json()) == {"mode", "deploy"}
    old_trial = env.home / skills.LEDGER_DIR / "writing-trial.yaml"
    old_trial.parent.mkdir(parents=True)
    old_trial.write_text("week: x\n", encoding="utf-8")
    assert skills.writing_state(env.home).deploy  # still on
    _set_writing(env, '"off"')
    assert not skills.writing_state(env.home).deploy  # off is off, trial file or not
    assert not hasattr(skills, "trial_path") and not hasattr(discovery, "trial_readiness")


def test_the_setting_is_tier_c_config_only_with_no_override_and_refuses_other_values(
    env, monkeypatch,
):
    setting = settings.by_name("overseer.skill_writing")
    assert setting.default == "on" and setting.tier == "C"
    assert setting.env_var is None and setting.override_channel is False
    assert (setting.config_section, setting.config_key) == ("overseer", "skill_writing")
    settings.config_set(env.home, "overseer.skill_writing", "off")  # control: a person may
    assert skills.writing_mode(env.home) == ("off", None)
    settings.config_set(env.home, "overseer.skill_writing", "auto")  # still taken; means on
    assert skills.writing_mode(env.home) == ("on", None)
    assert settings.resolve_setting(env.home, setting)[0] == "on"
    with pytest.raises(settings.SettingsError):
        settings.config_set(env.home, "overseer.skill_writing", "maybe")
    monkeypatch.setenv("CODEX_THREAD_ID", "synthetic")
    with pytest.raises(settings.AgentSettingRefusal):
        settings.config_set(env.home, "overseer.skill_writing", "off")
    assert skills.writing_mode(env.home) == ("on", None)


# ========================================================= (a) writing on


def test_a_writing_on_a_folder_and_its_pair_deploy_the_skill_and_move_the_lessons(
    env, monkeypatch,
):
    _set_writing(env, '"on"')
    _lesson(env, RID)
    _lesson(env, RID2)
    _phases(monkeypatch, _build_b([RID, RID2]))

    result = _run(env)

    assert result.status == "applied", _report(result)
    row = env.row()
    assert row is not None and row["status"] == "live"
    assert row["created"]["by"] == "overseer"
    case_id = row["created"]["case"]
    assert cases.show(env.home, case_id).frontmatter["kind"] == "maintenance"  # the pair's case
    text = env.skill_md().read_text(encoding="utf-8")
    assert BEGIN_MARKER in text and f"({RID})" in text and f"({RID2})" in text
    assert is_folder_link(env.link()) and env.link().resolve() == env.skill_dir().resolve()
    assert _status(env, RID) == "routed" and _status(env, RID2) == "routed"
    decided = _section(_report(result), "Decided in the user's stead")
    assert f"[new skill] {NAME}" in decided and case_id in decided
    assert not (env.home / skills.LEDGER_DIR).exists()  # nothing drafted


def test_a_link_failure_keeps_the_written_skills_helper_drafts(env, monkeypatch):
    from self_learn import skill_scripts

    def broken_link(root, name):
        raise OSError("link unavailable")

    monkeypatch.setattr(skill_writer, "link_skill", broken_link)
    step = skills.SkillStep(action="write", name=NAME, files=sk1.draft(), scripts=[
        {"name": "count", "text": "#!/usr/bin/env python3\nprint(1)\n", "usage": "Count once."},
        {"name": "invalid", "text": "bad", "usage": ""},
    ])
    outcome = skills.apply_write(env.home, "case-0000abcd", step, case_name="case-a.yaml")
    assert outcome.state == "applied" and "link unavailable" in outcome.warning
    assert "invalid: dropped draft" in outcome.warning
    (row,) = skill_scripts.rows(env.home)
    assert (row["name"], row["state"]) == ("count", "drafted")


def test_a_the_write_comes_before_the_case_and_the_sheet(env, monkeypatch):
    """§2 step 4: the runner applies `skill write` first."""
    _set_writing(env, '"on"')
    _lesson(env, RID)
    _phases(monkeypatch, _build_b([RID]))
    order: list[str] = []
    real_write, real_record = skill_writer.write, cases.record

    def write(*args, **kwargs):
        order.append("write")
        return real_write(*args, **kwargs)

    def record(*args, **kwargs):
        order.append("record")
        return real_record(*args, **kwargs)

    monkeypatch.setattr(skill_writer, "write", write)
    monkeypatch.setattr(cases, "record", record)

    assert _run(env).status == "applied"
    assert order[:2] == ["write", "record"]


# ============================================ (b) a refused folder drops the pair


def test_b_a_template_breaking_folder_drops_its_pair_and_moves_no_lesson(env, monkeypatch):
    _set_writing(env, '"on"')
    _lesson(env, RID)
    bad = sk1.draft()
    bad["SKILL.md"] = bad["SKILL.md"].replace(
        f"name: {NAME}\n", f"name: {NAME}\nallowed-tools: Bash\n", 1
    )
    assert "allowed-tools" in bad["SKILL.md"]  # control: the break is in the draft
    _phases(monkeypatch, _build_b([RID], files=bad))
    before_cases = {row["case"] for row in cases.list_cases(env.home)}

    result = _run(env)

    assert result.status != "refused"  # one pair, not the run
    assert _status(env, RID) == "pending"
    assert not env.plugin_dir().exists() and not env.link().exists()
    assert env.row() is None
    assert {row["case"] for row in cases.list_cases(env.home)} == before_cases
    refused = _section(_report(result), "Refused / could not do")
    assert "case-build.yaml" in refused and "frontmatter-key-refused" in refused
    assert "[new skill]" not in _report(result)


def test_b_control_the_same_pair_with_a_valid_folder_applies(env, monkeypatch):
    _set_writing(env, '"on"')
    _lesson(env, RID)
    _phases(monkeypatch, _build_b([RID]))
    result = _run(env)
    assert _status(env, RID) == "routed"
    assert "[new skill]" in _report(result)


def test_b_a_new_skill_named_with_no_folder_drops_its_pair(env, monkeypatch):
    _set_writing(env, '"on"')
    _lesson(env, RID)

    def write_b(stage):
        _dump(stage / "case-build.yaml", _case([RID]))
        _dump(stage / "sheet-build.yaml", _route_sheet([RID]))

    _phases(monkeypatch, write_b)
    result = _run(env)
    assert _status(env, RID) == "pending"
    assert "no skills/" in _section(_report(result), "Refused / could not do")


def test_b_a_folder_no_case_names_is_not_written_and_is_named(env, monkeypatch):
    _set_writing(env, '"on"')
    _phases(monkeypatch, lambda stage: _write_folder(stage, "orphan-skill", sk1.draft("orphan-skill")))
    result = _run(env)
    assert result.status != "refused"
    assert not (env.root / "plugins" / "orphan-skill").exists()
    refused = _section(_report(result), "Refused / could not do")
    assert "skills/orphan-skill/: not written" in refused


def test_b_a_secret_in_a_skill_folder_costs_its_pair_not_the_run(env, monkeypatch):
    _set_writing(env, '"on"')
    _lesson(env, RID)
    files = sk1.draft()
    files[sk1.REF] += "token = ghp_abcdefghijklmnopqrstuvwxyz123456\n"
    _phases(monkeypatch, _build_b([RID], files=files))
    result = _run(env)
    assert result.status != "refused"
    assert _status(env, RID) == "pending" and env.row() is None
    assert "secret scan" in _section(_report(result), "Refused / could not do")


# =========================================== (c) writing not in effect: drafts


@pytest.mark.parametrize("value", ['"off"', "false", '"of"'])
def test_c_writing_not_in_effect_commits_a_draft_and_deploys_nothing(env, monkeypatch, value):
    """Off, and the values that read as off (a YAML boolean, a typo), keep a
    checked draft and deploy nothing (S-107 amended 2026-10-31 test 3)."""
    _set_writing(env, value)
    _lesson(env, RID)
    _phases(monkeypatch, _build_b([RID]))

    result = _run(env)

    assert result.status == "applied", _report(result)
    draft_md = skills.drafts_dir(env.home, _week(), NAME) / "SKILL.md"
    assert draft_md.is_file()
    assert git(env.home, "ls-files", "--error-unmatch", str(draft_md)).returncode == 0
    assert not git(env.home, "status", "--porcelain", "--", str(draft_md)).stdout
    assert (draft_md.parent / sk1.REF).is_file()
    # nothing deployed, no lesson moved, no case recorded for the pair
    assert not env.plugin_dir().exists() and not env.link().exists()
    assert env.row() is None
    assert _status(env, RID) == "pending"
    decided = _section(_report(result), "Decided in the user's stead")
    assert f"[skill drafted] {NAME}: would build it" in decided
    assert "skill writing is off" in decided
    assert not (env.home / skills.LEDGER_DIR / "writing-trial.yaml").exists()


def test_c_a_dry_run_writes_no_draft(env, monkeypatch):
    _lesson(env, RID)
    _phases(monkeypatch, _build_b([RID]))
    result = _run(env, dry_run=True)
    assert result.status == "dry-run"
    assert not (env.home / skills.LEDGER_DIR).exists()


# ================================================ writing from the first run


@pytest.mark.parametrize("value", [None, '"auto"'])
def test_the_first_completed_run_deploys_its_build_pair(env, monkeypatch, value):
    """S-107 amended 2026-10-31 tests 1 and 2: with no ``skill_writing`` key, and
    with the old default ``auto`` left in config.yaml, the very first run
    writes: the skill is in the skills root, its registry row is live, the
    lesson moved, and no drafts-only week and no trial file exist."""
    _set_writing(env, value)
    _lesson(env, RID)
    _phases(monkeypatch, _build_b([RID]))

    result = _run(env)

    assert result.status == "applied", _report(result)
    row = env.row()
    assert row is not None and row["status"] == "live"
    assert env.skill_md().is_file() and is_folder_link(env.link())
    assert _status(env, RID) == "routed"
    decided = _section(_report(result), "Decided in the user's stead")
    assert f"[new skill] {NAME}" in decided
    assert "drafted" not in decided and "drafts-only" not in _report(result)
    assert not (env.home / skills.LEDGER_DIR).exists()  # no draft, no trial file


def test_no_run_records_a_trial_file(env, monkeypatch):
    """S-107 amended 2026-10-31 test 4: no run, on or off, writes
    ``overseer/skills/writing-trial.yaml``. Positive control first: each
    run completed and its finalize commit published a run record."""
    for value in ('"off"', '"on"'):
        _set_writing(env, value)
        _phases(monkeypatch, lambda stage: None)
        result = _run(env)
        assert result.status == "applied", _report(result)
        subject = git(env.home, "log", "-1", "--format=%s").stdout.strip()
        assert subject == f"self-learn: overseer finalize {result.run}"
        assert not (env.home / skills.LEDGER_DIR / "writing-trial.yaml").exists()


def test_a_run_record_from_before_the_change_with_trial_keys_reports_without_error():
    """A run record written while the trial existed may carry
    ``trial_ready`` / ``trial_why``; they are read without error and
    ignored (S-107 amended 2026-10-31)."""
    manifest = {"week": "2026-10-25", "case_order": [], "cases": {}, "skills": {
        "state": {"mode": "auto", "deploy": False, "trial_done": False},
        "drafts": [], "trial_ready": True, "trial_why": None,
    }}
    assert skills.report_lines(manifest) == [
        "skill writing is off (overseer.skill_writing): every skill phase B built or "
        "changed was kept as a checked draft; nothing was deployed or retired"
    ]


# ============================================= (d) a skill changed by hand


def _person_edits(env: sk1.Env, line: str) -> None:
    path = env.skill_md()
    text = path.read_text(encoding="utf-8")
    at = text.index(BEGIN_MARKER)
    path.write_text(text[:at] + line + "\n\n" + text[at:], encoding="utf-8")
    commit_all(env.root, "a person edits the skill")


def test_d_the_stage_shows_an_owned_skill_and_the_diff_of_a_hand_edit(env, monkeypatch):
    _set_writing(env, '"on"')
    assert env.write().ok  # self-learn's own skill (by: overseer, case CASE)
    _person_edits(env, "A person's own note about mouse care.")
    seen: dict = {}
    _phases(monkeypatch, lambda stage: None, seen=seen)

    _run(env)

    stage = seen["stage"]
    base = f"{skills.OWNED_DIR}/{NAME}"
    assert f"{base}/{skills.FILES_DIR}/SKILL.md" in stage  # positive control
    shown = stage[f"{base}/{skills.FILES_DIR}/SKILL.md"]
    assert "A person's own note" in shown
    assert BEGIN_MARKER not in shown and "self-learn:" not in shown  # no section, no stamp
    assert f"{base}/{skills.FILES_DIR}/{sk1.REF}" in stage
    diff = stage[f"{base}/{skills.DIFF_FILE}"]
    assert "+A person's own note about mouse care." in diff
    row = YAML(typ="safe").load(stage[f"{base}/{skills.ROW_FILE}"])
    assert row["changed_since_last_write"] is True
    assert row["row"]["created"]["case"] == sk1.CASE
    assert not re.search(r"[0-9a-f]{48,}", stage[f"{base}/{skills.ROW_FILE}"])
    assert YAML(typ="safe").load(stage[f"{base}/{skills.LESSONS_FILE}"]) == {"lessons": []}
    assert skills.WRITING_FILE in stage and skills.VETOES_FILE in stage
    assert skills.PROPOSALS_FILE in stage
    assert seen["secret_files"] == []  # the whole-stage scan never refuses for these


def test_d_an_unchanged_skill_says_so(env, monkeypatch):
    assert env.write().ok
    seen: dict = {}
    _phases(monkeypatch, lambda stage: None, seen=seen)
    _run(env)
    diff = seen["stage"][f"{skills.OWNED_DIR}/{NAME}/{skills.DIFF_FILE}"]
    assert diff.startswith("# Unchanged")


def _rewrite_b(extra: str, *, edit_during=None, env=None):
    """Phase B rewrites the owned skill from what it was shown, in a
    sheetless pair (only the text changes)."""
    def write_b(stage: Path) -> None:
        shown = stage / skills.OWNED_DIR / NAME / skills.FILES_DIR
        files = {
            p.relative_to(shown).as_posix(): p.read_text(encoding="utf-8")
            for p in shown.rglob("*") if p.is_file()
        }
        files["SKILL.md"] = files["SKILL.md"].rstrip() + "\n\n" + extra + "\n"
        _write_folder(stage, NAME, files)
        _dump(stage / "case-change.yaml", _case([RID], outcome="no-action", lessons=[]))
        _dump(stage / "sheet-change.yaml", {"version": 1, "items": []})
        if edit_during is not None:
            edit_during()
    return write_b


def test_d_control_a_rewrite_of_an_owned_skill_applies_from_an_empty_sheet(env, monkeypatch):
    _set_writing(env, '"on"')
    _lesson(env, RID)
    assert env.write().ok
    _phases(monkeypatch, _rewrite_b("The rewritten closing line."))

    result = _run(env)

    assert "The rewritten closing line." in env.skill_md().read_text(encoding="utf-8")
    row = env.row()
    assert row["last_write"]["case"] != sk1.CASE and row["created"]["case"] == sk1.CASE
    # `cases.show` defaults to the blind view, which leaves `outcome` out
    # (cases._BLIND_FRONTMATTER_ALLOW); the full view carries it.
    shown = cases.show(env.home, row["last_write"]["case"], evidence_only=False)
    assert shown.frontmatter["outcome"] == "no-action"
    assert f"[skill changed] {NAME}" in _section(_report(result), "Decided in the user's stead")


def test_d_a_skill_changed_after_it_was_staged_refuses_the_write(env, monkeypatch):
    """D4: the write carries the hash phase B was shown; a person's edit
    made after staging refuses it (target-busy) and is never overwritten."""
    _set_writing(env, '"on"')
    _lesson(env, RID)
    assert env.write().ok
    recorded = env.row()["last_write"]

    def person_edits():
        _person_edits(env, "Written by a person while the overseer ran.")

    _phases(monkeypatch, _rewrite_b("The rewritten closing line.", edit_during=person_edits))

    result = _run(env)

    text = env.skill_md().read_text(encoding="utf-8")
    assert "Written by a person while the overseer ran." in text
    assert "The rewritten closing line." not in text
    assert env.row()["last_write"] == recorded
    refused = _section(_report(result), "Refused / could not do")
    assert "case-change.yaml" in refused and "target-busy" in refused
    assert "[skill changed]" not in _report(result)


SCANNED_LINE = "token = placeholder-the-secret-scan-matches"


def test_d_a_skill_whose_text_matched_the_secret_scan_is_stubbed_and_not_rewritten(
    env, monkeypatch,
):
    _set_writing(env, '"on"')
    _lesson(env, RID)
    assert env.write().ok
    # `key = ghp_<32 characters>` (this test's first fixture) matched no
    # rule: `github-token` wants 36+ characters after `ghp_`, and `key` is
    # not a credential-assignment keyword. `token = <8+ characters>` is.
    assert scan.scan(SCANNED_LINE)  # positive control: the scan matches it
    _person_edits(env, SCANNED_LINE)
    seen: dict = {}
    _phases(monkeypatch, _rewrite_b("The rewritten closing line."), seen=seen)

    result = _run(env)

    shown = seen["stage"][f"{skills.OWNED_DIR}/{NAME}/{skills.FILES_DIR}/SKILL.md"]
    assert shown.startswith("withheld: the secret scan matched")
    assert seen["secret_files"] == []
    assert result.status != "refused"
    assert SCANNED_LINE in env.skill_md().read_text(encoding="utf-8")
    assert "cannot be rewritten this run" in _section(_report(result), "Refused / could not do")


# ================================================= (e) retiring a skill


def test_e_a_retire_pair_moves_the_lessons_out_first_then_retires(env, monkeypatch):
    _set_writing(env, '"on"')
    assert env.write().ok
    _lesson(env, RID)
    verbs.route(env.home, RID, dest=f"new-skill:{NAME}", no_push=True)
    _lesson(env, RID2)
    assert skill_writer.routed_lessons(env.home, NAME) == [RID]  # control

    def write_b(stage):
        _dump(stage / "case-retire.yaml", _case([RID, RID2], outcome="retire", lessons=[RID]))
        _dump(stage / "sheet-retire.yaml", {"version": 1, "items": [
            {"id": RID, "verb": "supersede", "new_id": RID2},
        ]})

    _phases(monkeypatch, write_b)
    routed_at_retire: list = []
    real_retire = skill_writer.retire

    def retire(home, name, **kwargs):
        routed_at_retire.append(skill_writer.routed_lessons(home, name))
        return real_retire(home, name, **kwargs)

    monkeypatch.setattr(skill_writer, "retire", retire)

    result = _run(env)

    assert routed_at_retire == [[]]  # the sheet ran first
    assert env.row()["status"] == "retired"
    assert not env.plugin_dir().exists() and not env.link().exists()
    assert f"[skill retired] {NAME}" in _section(_report(result), "Decided in the user's stead")


def test_e_a_skill_with_no_lesson_left_is_retired_by_a_sheetless_pair(env, monkeypatch):
    _set_writing(env, '"on"')
    assert env.write().ok
    _lesson(env, RID)

    def write_b(stage):
        _dump(stage / "case-retire.yaml", _case([RID], outcome="retire", lessons=[]))
        _dump(stage / "sheet-retire.yaml", {"version": 1, "items": []})

    _phases(monkeypatch, write_b)
    result = _run(env)
    assert env.row()["status"] == "retired"
    assert "[skill retired]" in _report(result)


def test_e_a_new_skill_pair_may_not_have_an_empty_sheet(env, monkeypatch):
    """Control for the sheetless rule: only a change or a retirement may
    move no lesson."""
    _set_writing(env, '"on"')
    _lesson(env, RID)

    def write_b(stage):
        _write_folder(stage, NAME, sk1.draft())
        _dump(stage / "case-build.yaml", _case([RID]))
        _dump(stage / "sheet-build.yaml", {"version": 1, "items": []})

    _phases(monkeypatch, write_b)
    result = _run(env)
    assert env.row() is None
    assert "needs a non-empty sheet" in _section(_report(result), "Refused / could not do")


def test_e_a_retirement_whose_sheet_did_not_apply_whole_leaves_the_skill_live(env, monkeypatch):
    step = skills.SkillStep(action="retire", name=NAME, updating=True)
    recipe = {"case_name": "case-retire.yaml", "skill": step.to_json()}
    refused_item = batch.ItemResult(n=1, id=RID, verb="supersede", rc=1, state="refused")
    result = batch.BatchResult(items=[refused_item], process_code=1)

    def never(*args, **kwargs):
        pytest.fail("a skill is retired only after its sheet moved every lesson out")

    monkeypatch.setattr(skill_writer, "retire", never)
    refusals: list[str] = []
    overseer_run._apply_skill_retire(env.home, "abcd1234", "case-1a2b3c4d", recipe, result, refusals)
    assert recipe["skill"]["state"] == "refused"
    assert refusals and "not retired" in refusals[0]
    # a sheet that STOPPED leaves the step for the resume, unrefused
    recipe2 = {"case_name": "case-retire.yaml", "skill": step.to_json()}
    stopped = batch.BatchResult(
        items=[batch.ItemResult(n=1, id=RID, verb="supersede", rc=6, state="stopped")],
        process_code=6,
    )
    overseer_run._apply_skill_retire(env.home, "abcd1234", "case-1a2b3c4d", recipe2, stopped, [])
    assert "state" not in recipe2["skill"]


def test_e_retiring_a_skill_self_learn_does_not_own_drops_the_pair(env, monkeypatch):
    _set_writing(env, '"on"')
    _lesson(env, RID)
    _phases(monkeypatch, lambda stage: (
        _dump(stage / "case-retire.yaml", _case([RID], outcome="retire", name="s", lessons=[])),
        _dump(stage / "sheet-retire.yaml", {"version": 1, "items": []}),
    ))
    result = _run(env)
    assert "not a skill self-learn owns" in _section(_report(result), "Refused / could not do")


# ================================================ vetoes and proposals staged


def test_the_vetoes_are_staged_for_phase_b(env, monkeypatch):
    assert env.write().ok
    env.veto(NAME)
    env.veto("never-again")
    seen: dict = {}
    _phases(monkeypatch, lambda stage: None, seen=seen)
    _run(env)
    vetoes = YAML(typ="safe").load(seen["stage"][skills.VETOES_FILE])
    assert {v["name"] for v in vetoes["vetoed"]} == {NAME, "never-again"}
    assert [r["name"] for r in vetoes["renames_owed"]] == [NAME]
    assert vetoes["retire_requests"] == []


def test_a_vetoed_live_skill_cannot_be_rewritten_under_its_name(env, monkeypatch):
    _set_writing(env, '"on"')
    _lesson(env, RID)
    assert env.write().ok
    env.veto(NAME)
    _phases(monkeypatch, _rewrite_b("The rewritten closing line."))
    result = _run(env)
    assert "The rewritten closing line." not in env.skill_md().read_text(encoding="utf-8")
    assert "name-vetoed" in _section(_report(result), "Refused / could not do")


# ============================================================ (f) control


def test_f_control_a_run_with_no_skills_output_is_unchanged(env, monkeypatch):
    _set_writing(env, '"on"')
    _phases(monkeypatch, lambda stage: None)
    result = _run(env)
    assert result.status == "applied"
    report = _report(result)
    assert "## Decided in the user's stead" in report  # positive control: the section rendered
    assert not skill_registry.registry_path(env.home).exists()
    assert not (env.home / skills.LEDGER_DIR).exists()
    assert "[new skill]" not in report and "[skill " not in report
    assert "skill writing" not in report
    assert not env.plugin_dir().exists() and not env.link().exists()


# ================================================================ formats


@pytest.fixture
def formats_dir(tmp_path) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    formats.write(workspace, "A")
    return formats.write(workspace, "B")


def test_the_skill_example_passes_the_template_check(formats_dir):
    folder = formats_dir / formats.SKILL_EXAMPLE_DIR
    files = {p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8")
             for p in folder.rglob("*") if p.is_file()}
    assert set(files) == {"SKILL.md", formats.EXAMPLE_SKILL_REFERENCE}
    result = check_skill(files, loaded_names=[], vetoed_names=[], expected_name=formats.EXAMPLE_SKILL)
    assert result.ok, result.problems
    broken = dict(files)
    broken["SKILL.md"] = broken["SKILL.md"].replace("description:", "allowed-tools: Bash\ndescription:", 1)
    assert not check_skill(broken, loaded_names=[], vetoed_names=[],
                           expected_name=formats.EXAMPLE_SKILL).ok


def test_the_skill_pair_examples_validate(formats_dir, tmp_path):
    from support import make_home

    home = make_home(tmp_path)
    build = formats_dir / "case-skill-example.yaml"
    overseer_run._validate_maintenance_case(build)
    assert overseer_run._case_rule_problem(build, "abcd1234") is None
    assert skills.claimed_name(_load(build)) == formats.EXAMPLE_SKILL
    retire = formats_dir / "case-skill-retire-example.yaml"
    assert overseer_run._case_rule_problem(retire, "abcd1234") is None
    assert _load(retire)["outcome"] == "retire"
    for name in ("sheet-skill-example.yaml", "sheet-skill-retire-example.yaml"):
        work = tmp_path / name
        work.write_text((formats_dir / name).read_text(encoding="utf-8"), encoding="utf-8")
        sheet = overseer_run._load_sheet_allow_empty(work, home)
        assert sheet is not None and len(sheet) == 2
    assert overseer_run._secret_files(formats_dir.parent) == []


def test_the_readme_carries_the_skills_section_for_phase_b_only(formats_dir, tmp_path):
    readme = (formats_dir / "README.md").read_text(encoding="utf-8")
    assert "## Skills self-learn owns" in readme
    assert f"at most {SKILL_NAME_MAX_CHARS} characters" in readme
    for name in (skills.OWNED_DIR, skills.VETOES_FILE, skills.PROPOSALS_FILE, skills.WRITING_FILE):
        assert name in readme
    sets = _load(formats_dir / "closed-sets.yaml")
    assert sets["skill_template"]["frontmatter_keys_allowed"] == list(SKILL_FRONTMATTER_ALLOWED_KEYS)
    phase_a = formats.write(tmp_path / "a-only", "A")
    assert "Skills self-learn owns" not in (phase_a / "README.md").read_text(encoding="utf-8")


def test_the_writer_is_told_the_description_soft_word_limit_before_it_writes(formats_dir):
    """Health check 2026-12-07 (A5): the overseer wrote descriptions of 85
    and 126 words, then reported them over the 80-word soft limit it had
    never been told. The number is in the template text and the closed sets."""
    from self_learn.report import DESCRIPTION_SOFT_MAX_WORDS

    readme = (formats_dir / "README.md").read_text(encoding="utf-8")
    assert "## Skills self-learn owns" in readme  # positive control
    assert f"{DESCRIPTION_SOFT_MAX_WORDS} words or fewer" in readme
    assert skills.SOFT_LIMITS_KEY in readme
    sets = _load(formats_dir / "closed-sets.yaml")
    assert sets["skill_template"]["description_soft_max_words"] == DESCRIPTION_SOFT_MAX_WORDS
    # S-251: and what a description is for, so it is not grown a clause per lesson
    assert "is not an index of" in readme
    assert "never append a clause for the lesson" in readme


def test_a_deployed_skill_over_a_soft_limit_comes_back_to_the_writer(env, monkeypatch):
    """Health check 2026-12-07 (A5): a skill written over the description's
    soft word limit is shown to phase B with that note in its row.yaml, run
    after run, until a write brings it under; one under the limit has none.
    The write itself is not refused (a soft limit stays a note)."""
    long_description = (
        "Remaps mouse buttons for the desk setup. Use when a button does the wrong "
        "thing. " + " ".join(f"word{n}" for n in range(90))
    )
    written = env.write(sk1.draft(description=long_description))
    assert written.ok, written  # soft: the write goes through
    seen: dict = {}
    _phases(monkeypatch, lambda stage: None, seen=seen)
    _run(env)
    row_text = seen["stage"][f"{skills.OWNED_DIR}/{NAME}/{skills.ROW_FILE}"]
    row = YAML(typ="safe").load(row_text)
    assert row["deployed"] is True  # positive control: the row is the deployed one
    notes = row.get(skills.SOFT_LIMITS_KEY) or []
    assert len(notes) == 1 and notes[0].startswith("description-long-words: description is "), notes

    # Control: a description under the limit carries no such key.
    assert env.write(sk1.draft()).ok
    seen_again: dict = {}
    _phases(monkeypatch, lambda stage: None, seen=seen_again)
    _run(env)
    row_again = YAML(typ="safe").load(
        seen_again["stage"][f"{skills.OWNED_DIR}/{NAME}/{skills.ROW_FILE}"]
    )
    assert row_again["deployed"] is True and skills.SOFT_LIMITS_KEY not in row_again


def test_the_phase_b_prompt_points_at_the_skills_section(tmp_path):
    prompt = overseer_run._phase_b_prompt(tmp_path, (), ())
    assert '"Skills self-learn owns" section' in prompt
    assert skills.OWNED_DIR in prompt and skills.VETOES_FILE in prompt


# ======================================================= fix round 1 (gate r1)


UNOWNED = "never-built-skill"


def test_a_case_naming_a_skill_it_does_not_build_is_an_ordinary_pair(env, monkeypatch):
    """Gate r1 MAJOR: a case whose decision.skill names a skill self-learn
    does not own, with no skills/<name>/ folder and no line routing into
    new-skill:<name> (a declined proposal, a route into a linked skill),
    carries no skill step and applies as any pair. Red on 270d0e7: the
    pair was dropped ("not a skill self-learn owns ... no skills/ folder").
    The control is test_b_a_new_skill_named_with_no_folder_drops_its_pair:
    a sheet that routes into new-skill:<name> without the folder is still
    dropped."""
    _set_writing(env, '"on"')
    _lesson(env, RID)

    def write_b(stage):
        _dump(stage / "case-decline.yaml",
              _case([RID], name=UNOWNED, outcome="no-action", lessons=[RID]))
        _dump(stage / "sheet-decline.yaml", {"version": 1, "items": [
            {"id": RID, "verb": "note", "append": "Checked this week; no skill is built."},
        ]})

    _phases(monkeypatch, write_b)
    before = {row["case"] for row in cases.list_cases(env.home)}

    result = _run(env)

    report = _report(result)
    refused = _section(report, "Refused / could not do")  # control: the section rendered
    assert UNOWNED not in refused and "case-decline.yaml" not in refused
    assert len({row["case"] for row in cases.list_cases(env.home)} - before) == 1
    assert skill_registry.load(env.home).row(UNOWNED) is None
    assert not (env.root / "plugins" / UNOWNED).exists()


def _into(*rids: str, name: str = NAME, **fields) -> list[batch.SheetItem]:
    return [
        batch.SheetItem(n=n, id=rid, verb="route", fields={"dest": f"new-skill:{name}", **fields})
        for n, rid in enumerate(rids, 1)
    ]


def _shown(env, sheet, **kwargs) -> dict[int, str]:
    preview = batch.dry_run(env.home, sheet, actor="overseer", **kwargs)
    return {item.n: item.state for item in preview.items}


def test_a_build_preview_sets_aside_only_the_not_owned_yet_refusal(env):
    """Gate r1 MINOR: in a build pair's preview only SK2's "not a skill
    self-learn owns" refusal is set aside, and the line is judged by route's
    own checks; any other refusal is believed. Red on 270d0e7: items 2 and 3
    became would-apply."""
    _lesson(env, RID)
    _lesson(env, RID2)
    verbs.route(env.home, RID2, dest="skill-md", no_push=True)
    # a pending lesson; one placed already; one that does not exist
    sheet = _into(RID, RID2, RID3)
    assert _shown(env, sheet, building={NAME}) == {
        1: "would-apply", 2: "would-refuse", 3: "would-refuse",
    }
    # controls: nobody builds it, or another skill is what is being built
    for building in (set(), {"another-skill"}):
        preview = batch.dry_run(env.home, _into(RID), actor="overseer", building=building)
        assert preview.items[0].state == "would-refuse"
        assert "is not a skill self-learn owns" in preview.items[0].detail


def test_a_build_preview_refuses_a_secret_in_a_line_s_follow_up(env):
    _lesson(env, RID)
    sheet = _into(RID, follow_up="rotate " + "ghp_" + "Ab1" * 12)
    item, = batch.dry_run(env.home, sheet, actor="overseer", building={NAME}).items
    assert item.state == "would-refuse" and "secret scan hit" in item.detail


def test_a_build_no_line_of_which_would_move_a_lesson_in_drops_its_pair(env):
    """Gate r1 MINOR: before, a build whose every line refused for another
    reason was written first and stood live and owned with no lesson."""
    target = f"new-skill:{NAME}"
    sheet = [batch.SheetItem(n=1, id=RID2, verb="route", fields={"dest": target})]
    preview = batch.DryRunResult(items=[
        batch.DryRunItem(n=1, id=RID2, verb="route", state="would-refuse",
                         detail=f"{RID2}: status is routed, not pending", kind="bad-line"),
    ])
    with pytest.raises(skills.SkillPairError, match="no line of the sheet would move"):
        skills.refuse_empty_build(preview, sheet, skills.SkillStep(action="write", name=NAME))
    # a rewrite of an owned skill needs no line
    skills.refuse_empty_build(preview, sheet, skills.SkillStep(action="write", name=NAME, updating=True))
    # control: the same line refused with a retried kind may still apply
    busy = batch.DryRunResult(items=[
        batch.DryRunItem(n=1, id=RID2, verb="route", state="would-refuse",
                         detail=f"{RID2}: the target is busy", kind="target-busy"),
    ])
    skills.refuse_empty_build(busy, sheet, skills.SkillStep(action="write", name=NAME))


def test_e_a_retirement_whose_line_met_a_retried_refusal_waits_for_the_resume(env, monkeypatch):
    """Gate r1 MINOR: a line refused with a retried kind is dispatched
    again by the resume, so the retirement stays open for it. Red on
    270d0e7: the step was marked refused for good."""
    step = skills.SkillStep(action="retire", name=NAME, updating=True)
    recipe = {"case_name": "case-retire.yaml", "skill": step.to_json()}
    busy = batch.ItemResult(n=1, id=RID, verb="supersede", rc=1, state="refused",
                            kind="target-busy")
    result = batch.BatchResult(items=[busy], process_code=1)

    def never(*args, **kwargs):
        pytest.fail("not retired while a line waits for the resume")

    monkeypatch.setattr(skill_writer, "retire", never)
    refusals: list[str] = []
    overseer_run._apply_skill_retire(env.home, "abcd1234", "case-1a2b3c4d", recipe, result, refusals)
    assert "state" not in recipe["skill"]
    assert refusals == []


def test_a_skill_written_before_its_case_was_refused_is_named(env):
    """Gate r1 MINOR: the write is not undone when the case writer refuses
    the pair's case at execute time; the report says so."""
    step = skills.SkillStep(action="write", name=NAME, files={"SKILL.md": "text\n"})
    recipe = {"case_name": "case-build.yaml", "skill": {**step.to_json(), "state": "applied"}}
    line = overseer_run._skill_written_case_refused(recipe, "case-1a2b3c4d")
    assert line is not None
    assert NAME in line and "case-1a2b3c4d" in line and "stays as written" in line
    recipe["skill"]["state"] = "refused"  # control: no skill was written
    assert overseer_run._skill_written_case_refused(recipe, "case-1a2b3c4d") is None
    retire = {"case_name": "case-retire.yaml",
              "skill": {**skills.SkillStep(action="retire", name=NAME).to_json(), "state": "applied"}}
    assert overseer_run._skill_written_case_refused(retire, "case-1a2b3c4d") is None


@pytest.mark.parametrize("text", [
    "overseer: [\n",            # does not parse
    "- a list\n",               # top level not a mapping
    "overseer: 5\n",            # the section not a mapping
])
def test_a_config_yaml_that_cannot_be_read_reads_as_off(env, text):
    """Gate r1 NIT: before, a broken config.yaml read as the default,
    auto. Red on 270d0e7."""
    (env.home / "config.yaml").write_text(text, encoding="utf-8")
    mode, note = skills.writing_mode(env.home)
    assert mode == "off"
    assert note is not None and "cannot be read" in note


@pytest.mark.parametrize("text", ["", "other: 1\n", "overseer:\n  enabled: false\n"])
def test_control_a_readable_config_without_the_key_reads_as_on(env, text):
    (env.home / "config.yaml").write_text(text, encoding="utf-8")
    assert skills.writing_mode(env.home) == ("on", None)


def test_b_a_folder_whose_case_was_dropped_is_not_said_to_be_named_by_no_case(env, monkeypatch):
    """Gate r1 NIT: a skills/<name>/ folder whose case is dropped before
    its skill step is looked at (here: the case writer's confidence rule)
    is reported as such. Red on 270d0e7 ("no case names it")."""
    _set_writing(env, '"on"')
    _lesson(env, RID)

    def write_b(stage):
        _write_folder(stage, NAME, sk1.draft())
        case = _case([RID])
        case["decision"]["confidence"] = "not-a-confidence"
        _dump(stage / "case-build.yaml", case)
        _dump(stage / "sheet-build.yaml", _route_sheet([RID]))

    _phases(monkeypatch, write_b)
    result = _run(env)
    refused = _section(_report(result), "Refused / could not do")
    assert "case-build.yaml" in refused  # control: the case itself was dropped
    assert f"skills/{NAME}/: not written — the case that names it" in refused
    assert "no case names it" not in refused
    assert env.row() is None


# ============================================================ fix round 2 (gate r2)


def _old_skill_md(env: sk1.Env) -> str:
    """The SKILL.md of the sandbox host's skill ``s``, where a lesson routed
    ``dest: skill-md`` is placed."""
    return next(env.root.glob("plugins/s-plugin/skills/s/SKILL.md")).read_text(encoding="utf-8")


def test_a_reconsider_build_pair_moves_a_placed_lesson_into_the_new_skill(env, monkeypatch):
    """Gate r2 MAJOR: plan §2 step 6, a placed lesson moves into a new skill
    by reroute: a ``route`` line under the pair's ``kind: reconsider`` case
    over a routed lesson, which the batch applies as a reroute. Before the
    skill exists the preview refuses that line as "not a skill self-learn
    owns" (SK2); fix round 1 then asked ``route --dry-run``, whose status
    check refuses every routed lesson, and believed it, so the pair was
    dropped ("no line of the sheet would move a lesson into ..."). Red on
    893996b with SK2 merged. Needs SK2 (`w31-sk2-routes`) to pass: without
    it, RER4 refuses every reroute into new-skill, before and at apply."""
    from test_u3b_steward_authority import _route_through_a_case

    _set_writing(env, '"on"')
    setup = env.tmp / "setup"
    setup.mkdir()
    placed_by = _route_through_a_case(env.home, setup, RID)
    assert RID in _old_skill_md(env)  # control: placed where the first case put it

    def write_b(stage):
        _write_folder(stage, NAME, sk1.draft())
        case = _case([RID], kind="reconsider", supersedes=placed_by)
        case["evidence"] = [{"ref": f"record:{RID}", "quote": "status: routed"}]
        _dump(stage / "case-build.yaml", case)
        _dump(stage / "sheet-build.yaml", _route_sheet([RID]))

    _phases(monkeypatch, write_b)

    result = _run(env)

    report = _report(result)
    refused = _section(report, "Refused / could not do")  # control: the section rendered
    assert "case-build.yaml" not in refused, refused
    row = env.row()
    assert row is not None and row["status"] == "live", refused
    record = Record.from_path(find_record_path(env.home, RID))
    assert record.status == "routed"
    assert (record.routing or {}).get("destination") == "new-skill"
    assert f"({RID})" in env.skill_md().read_text(encoding="utf-8")
    assert RID not in _old_skill_md(env)  # the old placement was retired
    assert f"[new skill] {NAME}" in _section(report, "Decided in the user's stead")


@pytest.mark.parametrize("then", ["route", "revise-route", "bad-route"])
def test_a_rejected_lesson_is_reopened_into_the_skill_being_built(env, monkeypatch, then):
    """W-316, review finding 4: the overseer corrects the steward's reject
    with [reopen, route] into the skill its own case builds. The route was
    judged a second time without the reopen, against the rejected lesson, so
    the correction was dropped. The control: a route that is refused for
    another reason still drops the pair, and nothing is reopened."""
    from test_steward_refusals import _case as steward_case
    from test_u3b_steward_authority import _record_case

    _set_writing(env, '"on"')
    setup = env.tmp / "setup"
    setup.mkdir()
    two_lines = then != "route"
    create_record(env.home, make_behavior(
        scope="skill:s", record_id=RID, **({"instruction": "One.\nTwo."} if two_lines else {})
    ))
    commit_all(env.home, f"seed {RID}")
    prior = _record_case(env.home, setup, steward_case([RID], "reject", "reject"))
    _dump(setup / "reject.yaml", {"version": 1, "case": prior, "items": [{"id": RID, "verb": "reject"}]})
    done = batch.run(env.home, batch.load_sheet(setup / "reject.yaml", home=env.home),
                     no_push=True, actor="steward")
    assert done.items[0].state == "applied"
    route = {"id": RID, "verb": "route", "dest": f"new-skill:{NAME}"}
    revise = {"id": RID, "verb": "revise", "section": "Instruction", "text": "One, then two.",
              "because": "one line"}

    def write_b(stage):
        _write_folder(stage, NAME, sk1.draft())
        case = _case([RID], kind="reconsider", supersedes=prior)
        case["evidence"] = [{"ref": f"record:{RID}", "quote": "status: rejected"}]
        _dump(stage / "case-build.yaml", case)
        _dump(stage / "sheet-build.yaml", {"version": 1, "items": [
            {"id": RID, "verb": "reopen"}, *([revise] if then == "revise-route" else []), route,
        ]})

    _phases(monkeypatch, write_b)

    refused = _section(_report(_run(env)), "Refused / could not do")

    if then == "bad-route":
        assert "case-build.yaml" in refused
        assert _status(env, RID) == "rejected" and env.row() is None
        return
    assert "case-build.yaml" not in refused, refused
    assert _status(env, RID) == "routed"
    assert f"({RID})" in env.skill_md().read_text(encoding="utf-8")


def test_a_build_preview_lets_a_reconsidered_placed_lesson_move_in_by_reroute(env):
    """Gate r2 MAJOR, the preview alone. A routed lesson the pair's
    reconsider case covers is previewed as its reroute; the control, the same
    line with no reconsider case, meets route's routed-status refusal."""
    from test_u3b_steward_authority import _route_through_a_case

    setup = env.tmp / "setup"
    setup.mkdir()
    _route_through_a_case(env.home, setup, RID)
    sheet = _into(RID)

    out = batch.dry_run(env.home, sheet, actor="overseer", building={NAME}, reconsidered={RID})
    assert [item.state for item in out.items] == ["would-apply"]
    assert "reroute" in (out.items[0].detail or "")

    # control: not reconsidered, the routed lesson cannot be routed again
    assert _shown(env, sheet, building={NAME}) == {1: "would-refuse"}


def test_the_run_hands_the_batch_preview_the_records_its_reconsider_covers(env, monkeypatch):
    """Integration mutation gap (side finding of item 73): the run passes
    `reconsidered=` to `batch.dry_run`. Pinned at the call; the real `dry_run`
    still runs behind the spy (the control that it was reached)."""
    from test_u3b_steward_authority import _route_through_a_case

    _set_writing(env, '"on"')
    setup = env.tmp / "setup"
    setup.mkdir()
    placed_by = _route_through_a_case(env.home, setup, RID)
    seen: list[frozenset[str]] = []
    real = batch.dry_run

    def spy(*args, **kwargs):
        seen.append(frozenset(kwargs.get("reconsidered") or ()))
        return real(*args, **kwargs)

    monkeypatch.setattr(batch, "dry_run", spy)

    def write_b(stage):
        _write_folder(stage, NAME, sk1.draft())
        case = _case([RID], kind="reconsider", supersedes=placed_by)
        case["evidence"] = [{"ref": f"record:{RID}", "quote": "status: routed"}]
        _dump(stage / "case-build.yaml", case)
        _dump(stage / "sheet-build.yaml", _route_sheet([RID]))

    _phases(monkeypatch, write_b)

    _run(env)

    assert seen, "the pair was never previewed by batch.dry_run"
    assert frozenset({RID}) in seen, seen


def _retire_case_data(name: str) -> dict:
    return _case([RID], outcome="retire", name=name, lessons=[RID])


def test_a_retire_case_naming_a_skill_it_does_not_own_with_lines_is_an_ordinary_pair(env):
    """Gate r2 MINOR: a declining successor that keeps the proposal's
    decision.skill and retires the proposal's lessons carries no skill
    step. Red on 893996b ("not a skill self-learn owns, so it cannot be
    retired"). Control: with no line it can only mean retiring the skill,
    and is still refused."""
    stage = env.tmp / "stage"
    stage.mkdir()
    data = _retire_case_data(UNOWNED)
    staged = skills.StagedSkills()
    assert skills.step_for_case(
        env.home, stage, data, staged=staged, deploy=True, sheet_ids={RID},
    ) is None
    with pytest.raises(skills.SkillPairError, match="cannot be retired"):
        skills.step_for_case(env.home, stage, data, staged=staged, deploy=True, sheet_ids=set())


def test_a_retire_case_whose_sheet_leaves_a_lesson_in_the_owned_skill_is_dropped(env):
    """Gate r2 MINOR: a case with outcome: retire naming an owned skill
    retires it; a sheet with no line for a lesson routed there cannot move
    it out, so the pair is refused here by name instead of reported as
    "would retire" or retired in name only. Red on 893996b (a retire step
    came back). Control: a sheet with a line for it gets the retire step."""
    assert env.write().ok
    _lesson(env, RID)
    verbs.route(env.home, RID, dest=f"new-skill:{NAME}", no_push=True)
    assert skill_writer.routed_lessons(env.home, NAME) == [RID]  # control: it routes there
    stage = env.tmp / "stage"
    stage.mkdir()
    data = _retire_case_data(NAME)
    staged = skills.StagedSkills()

    with pytest.raises(skills.SkillPairError, match=f"no line for {RID}"):
        skills.step_for_case(env.home, stage, data, staged=staged, deploy=False, sheet_ids={RID2})

    step = skills.step_for_case(env.home, stage, data, staged=staged, deploy=False, sheet_ids={RID})
    assert step is not None and step.action == "retire" and step.name == NAME


def _git_refusal(name: str) -> skill_writer.WriteResult:
    return skill_writer.WriteResult(
        name=name, ok=False, kind=skill_writer.KIND_GIT,
        problems=("the skills-root write failed (a git commit failed)",),
    )


def test_a_skill_write_met_with_git_trouble_waits_for_the_resume(env, monkeypatch):
    """Gate r2 NIT: a ``git`` refusal of the skill write is tried again by
    the run's resume, as a sheet line refused with that kind is (Q19); a
    stale --expect (``target-busy``, D4) stays final. Red on 893996b: the
    git refusal was final for the run."""
    calls: list[str] = []
    kinds = [skill_writer.KIND_GIT, skill_writer.KIND_GIT, skill_writer.KIND_TARGET_BUSY]

    def write(home, name, files, **kwargs):
        calls.append(name)
        return skill_writer.WriteResult(name=name, ok=False, kind=kinds[len(calls) - 1],
                                        problems=("refused for the test",))

    monkeypatch.setattr(skill_writer, "write", write)
    step = skills.SkillStep(action="write", name=NAME, files=sk1.draft())
    recipe = {"case_name": "case-build.yaml", "skill": step.to_json()}

    with pytest.raises(overseer_run._SkillRefused) as first:
        overseer_run._apply_skill_write(env.home, "abcd1234", "case-1a2b3c4d", recipe, [])
    assert first.value.kind == "git"
    assert recipe["skill"]["state"] == "retry"
    assert "resume writes the skill again" in first.value.line
    with pytest.raises(overseer_run._SkillRefused):  # the next attempt writes again
        overseer_run._apply_skill_write(env.home, "abcd1234", "case-1a2b3c4d", recipe, [])
    assert len(calls) == 2

    # control: target-busy is final, and never written again
    with pytest.raises(overseer_run._SkillRefused) as busy:
        overseer_run._apply_skill_write(env.home, "abcd1234", "case-1a2b3c4d", recipe, [])
    assert busy.value.kind is None and recipe["skill"]["state"] == "refused"
    with pytest.raises(overseer_run._SkillRefused):
        overseer_run._apply_skill_write(env.home, "abcd1234", "case-1a2b3c4d", recipe, [])
    assert len(calls) == 3


def test_a_build_whose_write_met_git_trouble_is_finished_by_the_resume(env, monkeypatch):
    """Gate r2 NIT, end to end: the first attempt's write fails with git
    trouble, so the pair waits and the run stays unfinished; the resume
    writes the skill and applies the pair."""
    _set_writing(env, '"on"')
    _lesson(env, RID)
    _phases(monkeypatch, _build_b([RID]))
    real_write = skill_writer.write
    calls: list[str] = []

    def write(home, name, files, **kwargs):
        calls.append(name)
        if len(calls) == 1:
            return _git_refusal(name)
        return real_write(home, name, files, **kwargs)

    monkeypatch.setattr(skill_writer, "write", write)

    first = _run(env)
    assert calls == [NAME]  # control: the write was tried
    assert env.row() is None and _status(env, RID) == "pending"
    assert overseer_run._unfinished_manifest(env.home) is not None, _report(first)

    _run(env)

    assert len(calls) == 2
    assert env.row() is not None and env.row()["status"] == "live"
    assert _status(env, RID) == "routed"
    assert overseer_run._unfinished_manifest(env.home) is None


def test_a_case_refused_after_its_skill_was_written_is_named_in_the_report(env, monkeypatch, tmp_path):
    """Gate r2 NIT: `_execute_manifest` names a skill written before the
    case writer refused its case (`_skill_written_case_refused`). Deleting
    that call kept every test green before this one."""
    _set_writing(env, '"on"')
    _lesson(env, RID)
    _phases(monkeypatch, _build_b([RID]))
    real_record = cases.record

    def record(home, path, *args, **kwargs):
        if Path(path).name == "case-build.yaml":
            raise cases.CaseError("refused by the test's case writer")
        return real_record(home, path, *args, **kwargs)

    monkeypatch.setattr(cases, "record", record)

    result = _run(env)

    refused = _section(_report(result), "Refused / could not do")
    assert "refused by the case writer" in refused  # control: the case was refused
    assert env.row() is not None  # the write stood
    assert "stays as written" in refused and NAME in refused
    assert _status(env, RID) == "pending"
    stage = tmp_path / "next-review"
    overseer_run._full_inputs(env.home, stage, (), [], answers_since=None)
    previous = "\n".join(_load(stage / "previous-refusals.yaml")["refusals"])
    assert "case-build.yaml" in previous and "refused by the test's case writer" in previous
    assert "stays as written" in previous and NAME in previous


@pytest.mark.parametrize("raw", ["false", "null", '""', '"maybe"'])
def test_doctor_settings_names_a_skill_writing_value_the_overseer_reads_as_off(env, raw):
    """Gate r2 MINOR (S-107 part 6): `doctor settings` showed the
    default (then auto, now on) for a YAML boolean, null or an empty string, while the
    overseer reads each as off. Red on 893996b (an INFO row). Control: a
    valid value is an ordinary INFO row."""
    _set_writing(env, raw)
    assert skills.writing_mode(env.home)[0] == "off"  # what the overseer obeys
    (row,) = [r for r in settings.preflight(env.home) if r.name == "overseer.skill_writing"]
    assert row.verdict == "WARN"
    assert "= 'off'" in row.detail and "reads it as off" in row.detail

    _set_writing(env, '"on"')
    (row,) = [r for r in settings.preflight(env.home) if r.name == "overseer.skill_writing"]
    assert row.verdict == "INFO" and "= 'on'" in row.detail


# =========================================== S-107 amended 2026-10-31: the health views


@pytest.mark.parametrize("text", [
    "overseer: [\n",            # does not parse
    "overseer: 5\n",            # the section not a mapping
])
def test_doctor_settings_shows_off_with_a_warn_for_an_unreadable_config_yaml(env, text):
    """Test 6: before, `doctor settings` showed the default for a
    config.yaml that cannot be read, while the runner read it as off. Now
    both say off. Control: a readable file without the key is an INFO row
    showing on."""
    (env.home / "config.yaml").write_text(text, encoding="utf-8")
    assert skills.writing_mode(env.home)[0] == "off"  # what the runner obeys
    (row,) = [r for r in settings.preflight(env.home) if r.name == "overseer.skill_writing"]
    assert row.verdict == "WARN"
    assert "= 'off'" in row.detail and "reads it as off" in row.detail

    (env.home / "config.yaml").write_text("other: 1\n", encoding="utf-8")
    (row,) = [r for r in settings.preflight(env.home) if r.name == "overseer.skill_writing"]
    assert row.verdict == "INFO" and "= 'on'" in row.detail


@pytest.mark.parametrize("refuse", [False, True])
def test_off_drops_not_drafts_a_build_pair_the_preview_refuses(env, monkeypatch, refuse):
    """Test 7: with writing off, a pair is drafted only after the same
    preview a writing run makes. A build pair one of whose lines the
    preview refuses for a reason the build does not set aside is dropped
    (a catalogue change with a refused line is not recorded,
    `_refuse_doomed_maintenance`; a reconsider pair the same way,
    `_refuse_doomed_reconsider`), named in "Refused / could not do", and
    leaves no draft folder. Before, the draft was kept before the preview
    ran, so it said it "would move" lessons a writing run would have
    dropped with the pair. The refusal is put on the real preview's answer
    for ``RID2`` (the shape `verbs` gives, e.g. "a hook route is corrected
    by hand"). Control (``refuse=False``): the same pair, the real preview
    untouched, is drafted."""
    from dataclasses import replace

    _set_writing(env, '"off"')
    _lesson(env, RID)
    _lesson(env, RID2)
    real_dry_run = batch.dry_run

    def dry_run(home, sheet, **kwargs):
        result = real_dry_run(home, sheet, **kwargs)
        if refuse:
            result.items = [
                replace(item, state="would-refuse", kind="bad-line",
                        detail="a hook route is corrected by hand")
                if item.id == RID2 else item
                for item in result.items
            ]
        return result

    monkeypatch.setattr(batch, "dry_run", dry_run)
    _phases(monkeypatch, _build_b([RID, RID2]))

    result = _run(env)

    assert result.status == "applied", _report(result)  # positive control: the run completed
    report = _report(result)
    refused = _section(report, "Refused / could not do")
    decided = _section(report, "Decided in the user's stead")
    draft = skills.drafts_dir(env.home, _week(), NAME)
    if not refuse:
        assert f"[skill drafted] {NAME}: would build it" in decided, report
        assert RID in decided and RID2 in decided
        assert (draft / "SKILL.md").is_file()
        return
    assert "case-build.yaml" in refused and "preview refuses a line" in refused, refused
    assert "[skill drafted]" not in report
    assert not draft.exists()
    assert env.row() is None and _status(env, RID) == "pending" and _status(env, RID2) == "pending"


def test_off_keeps_a_sheetless_rewrite_as_a_draft_and_records_no_case(env, monkeypatch):
    """Fix round 1 (gate r1 MINOR): the sheetless half of the off path. A
    rewrite of an owned skill moves no lesson, so it has nothing to
    preview; with writing off it is kept as a draft where a writing run
    would apply it. Its case is not recorded and the deployed skill is
    untouched. Before this test, turning that branch off left every other
    test green: the pair went on to be recorded, and only the deploy guard
    in `_apply_skill_write` kept the skill root unchanged."""
    _set_writing(env, '"on"')
    _lesson(env, RID)
    assert env.write().ok  # self-learn's own skill, written under on
    recorded = env.row()["last_write"]
    deployed = env.skill_md().read_text(encoding="utf-8")
    _set_writing(env, '"off"')
    before = {row["case"] for row in cases.list_cases(env.home)}
    _phases(monkeypatch, _rewrite_b("The rewritten closing line."))

    result = _run(env)

    assert result.status == "applied", _report(result)  # positive control: the run completed
    decided = _section(_report(result), "Decided in the user's stead")
    assert f"[skill drafted] {NAME}: would change it" in decided, decided
    draft_md = skills.drafts_dir(env.home, _week(), NAME) / "SKILL.md"
    assert "The rewritten closing line." in draft_md.read_text(encoding="utf-8")
    assert git(env.home, "ls-files", "--error-unmatch", str(draft_md)).returncode == 0
    # nothing deployed, no case recorded for the pair
    assert env.skill_md().read_text(encoding="utf-8") == deployed
    assert env.row()["last_write"] == recorded
    assert {row["case"] for row in cases.list_cases(env.home)} == before
    assert "[skill changed]" not in _report(result)


# ============================== SK-C2: the overseer carries out the user's requests

NEW_NAME = "pointer-care"


def _rename_case(rids, *, old=NAME, new=NEW_NAME):
    return {
        "kind": "maintenance", "trigger": "weekly", "outcome": "no-action", "records": list(rids),
        "scope": "skill:s", "question": "The user vetoed the name; what is the skill called now?",
        "evidence": [{"ref": f"record:{rid}", "quote": "status: routed"} for rid in rids],
        "decision": {
            "verb": "no-action", "because": "the user vetoed the name", "confidence": "settled",
            "skill": {"name": new, "renamed_from": old, "why": "the user vetoed the old name"},
        },
    }


def _rename_b(rids, *, new=NEW_NAME):
    def write_b(stage: Path) -> None:
        _dump(stage / "case-rename.yaml", _rename_case(rids, new=new))
        _dump(stage / "sheet-rename.yaml", {"version": 1, "items": []})
    return write_b


def _owned_with_a_lesson(env: sk1.Env) -> None:
    _set_writing(env, '"on"')
    assert env.write().ok
    _lesson(env, RID)
    verbs.route(env.home, RID, dest=f"new-skill:{NAME}", no_push=True)


def test_sk_c2_1_a_vetoed_skill_is_renamed_by_the_run(env, monkeypatch):
    _owned_with_a_lesson(env)
    env.veto(NAME)
    from self_learn import skill_requests

    assert [r["name"] for r in skill_requests.pending_renames(env.home)] == [NAME]  # control
    _phases(monkeypatch, _rename_b([RID]))

    result = _run(env)

    registry = skill_registry.load(env.home)
    row = registry.row(NEW_NAME)
    assert row is not None and row["status"] == "live" and row["renamed_from"] == [NAME]
    assert registry.row(NAME) is None
    assert is_folder_link(env.link(NEW_NAME)) and not env.link(NAME).exists()
    assert f'"name": "{NEW_NAME}"' in env.marketplace.read_text(encoding="utf-8")
    assert skill_writer.routed_lessons(env.home, NEW_NAME) == [RID]
    report = _report(result)
    assert f"[skill renamed] {NEW_NAME}: renamed from {NAME}" in _section(report, "Decided in the user's stead")
    assert "the user vetoed its name" not in report


def test_sk_c2_2_an_owed_rename_phase_b_skipped_is_reported_never_asked(env, monkeypatch):
    _owned_with_a_lesson(env)
    env.veto(NAME)
    seen: dict = {}
    _phases(monkeypatch, lambda stage: None, seen=seen)

    result = _run(env)

    refused = _section(_report(result), "Refused / could not do")
    assert f"skill {NAME}: the user vetoed its name" in refused and "not renamed this run" in refused
    questions = _load(env.home / "overseer" / "open-questions.yaml")
    assert not (questions or {}).get("questions")
    assert skill_registry.load(env.home).is_owned(NAME)  # still there, still owed
    seen2: dict = {}
    _phases(monkeypatch, lambda stage: None, seen=seen2)
    _run(env)
    vetoes = YAML(typ="safe").load(seen2["stage"][skills.VETOES_FILE])
    assert [r["name"] for r in vetoes["renames_owed"]] == [NAME]


def test_sk_c2_2b_an_owed_retirement_phase_b_skipped_is_reported(env, monkeypatch):
    from self_learn import skill_requests

    _owned_with_a_lesson(env)
    assert skill_requests.request_retire(env.home, NAME, by="human").ok
    _phases(monkeypatch, lambda stage: None)
    result = _run(env)
    refused = _section(_report(result), "Refused / could not do")
    assert f"skill {NAME}: the user asked on" in refused and "not retired this run" in refused


def test_sk_c2_3_a_requested_retirement_is_carried_out(env, monkeypatch):
    from self_learn import skill_requests

    _owned_with_a_lesson(env)
    _lesson(env, RID2)
    assert skill_requests.request_retire(env.home, NAME, by="human").ok
    assert "retire_requested" in env.row()  # control

    def write_b(stage):
        _dump(stage / "case-retire.yaml", _case([RID, RID2], outcome="retire", lessons=[RID]))
        _dump(stage / "sheet-retire.yaml", {"version": 1, "items": [
            {"id": RID, "verb": "supersede", "new_id": RID2},
        ]})

    _phases(monkeypatch, write_b)
    result = _run(env)

    row = env.row()
    assert row["status"] == "retired" and "retire_requested" not in row
    assert skill_writer.routed_lessons(env.home, NAME) == []
    report = _report(result)
    assert f"[skill retired] {NAME}" in report and "not retired this run" not in report


def test_sk_c2_4_the_formats_never_ask_about_a_skill(formats_dir):
    readme = (formats_dir / "README.md").read_text(encoding="utf-8")
    assert "Never ask the user anything about a skill" in readme
    assert "ask the user in questions.yaml why you did not" not in readme
    assert "renamed_from" in readme and "case-skill-rename-example.yaml" in readme


def test_sk_c2_the_rename_example_validates(formats_dir):
    case = formats_dir / "case-skill-rename-example.yaml"
    overseer_run._validate_maintenance_case(case)
    assert overseer_run._case_rule_problem(case, "abcd1234") is None
    data = _load(case)
    assert skills.renamed_from(data) == formats.EXAMPLE_SKILL
    assert skills.claimed_name(data) == "writing-release-notes"


def test_sk_c2_5_a_rename_to_a_vetoed_name_is_dropped_and_reported(env, monkeypatch):
    _owned_with_a_lesson(env)
    env.veto(NAME)
    env.veto(NEW_NAME)
    _phases(monkeypatch, _rename_b([RID]))

    result = _run(env)

    assert skill_registry.load(env.home).is_owned(NAME)
    assert skill_registry.load(env.home).row(NEW_NAME) is None
    refused = _section(_report(result), "Refused / could not do")
    assert f"the rename of {NAME} to {NEW_NAME} would be refused" in refused
    assert "name-vetoed" in refused


def test_sk_c2_with_writing_off_a_rename_is_a_draft_saying_would_rename(env, monkeypatch):
    _owned_with_a_lesson(env)
    env.veto(NAME)
    _set_writing(env, "off")
    _phases(monkeypatch, _rename_b([RID]))

    result = _run(env)

    assert skill_registry.load(env.home).is_owned(NAME)
    decided = _section(_report(result), "Decided in the user's stead")
    assert f"[skill drafted] {NEW_NAME}: would rename {NAME} to it" in decided
    assert "not renamed this run" not in _report(result)


# ====================================== SK-E: an owned skill repairs itself


def _remove_folder(env: sk1.Env) -> None:
    git(env.root, "rm", "-r", "-q", f"plugins/{NAME}")
    git(env.root, "commit", "-q", "-m", "a person removes the skill folder")


def _restore_b(*, during=None, extra: str | None = None):
    """Phase B restores the owned skill from the staged last-write/ (with
    *extra* appended to its SKILL.md when given: a restore that also
    changes the text)."""
    def write_b(stage: Path) -> None:
        shown = stage / skills.OWNED_DIR / NAME / skills.LAST_WRITE_DIR
        files = {
            p.relative_to(shown).as_posix(): p.read_text(encoding="utf-8")
            for p in shown.rglob("*") if p.is_file()
        }
        assert "SKILL.md" in files
        if extra is not None:
            files["SKILL.md"] = files["SKILL.md"].rstrip() + "\n\n" + extra + "\n"
        _write_folder(stage, NAME, files)
        _dump(stage / "case-restore.yaml", _case([RID], outcome="no-action", lessons=[]))
        _dump(stage / "sheet-restore.yaml", {"version": 1, "items": []})
        if during is not None:
            during()
    return write_b


def test_sk_e_1_a_missing_link_is_made_again_and_a_person_s_folder_is_left(env, monkeypatch):
    _set_writing(env, '"on"')
    assert env.write().ok
    assert env.write(sk1.draft("other-skill"), name="other-skill").ok
    env.link().unlink()
    env.link("other-skill").unlink()
    (env.link("other-skill")).mkdir()  # a real folder: the person's
    assert not env.link().exists()  # control: the link is gone
    _phases(monkeypatch, lambda stage: None)

    result = _run(env)

    assert is_folder_link(env.link()) and env.link().resolve() == env.skill_dir().resolve()
    assert env.link("other-skill").is_dir() and not is_folder_link(env.link("other-skill"))
    report = _report(result)
    assert f"[skill relinked] {NAME}" in _section(report, "Decided in the user's stead")
    refused = _section(report, "Refused / could not do")
    assert "skill other-skill: its link was not made" in refused


def test_sk_e_1b_a_dry_run_relinks_nothing(env, monkeypatch):
    _set_writing(env, '"on"')
    assert env.write().ok
    env.link().unlink()
    _phases(monkeypatch, lambda stage: None)
    _run(env, dry_run=True)
    assert not env.link().exists()


def test_sk_e_2_a_missing_folder_is_restored_with_the_recorded_hash(env, monkeypatch):
    _set_writing(env, '"on"')
    assert env.write().ok
    recorded = env.row()["last_write"]["authored_sha256"]
    _lesson(env, RID)
    _remove_folder(env)
    seen: dict = {}
    _phases(monkeypatch, _restore_b(), seen=seen)

    result = _run(env)

    row_staged = YAML(typ="safe").load(seen["stage"][f"{skills.OWNED_DIR}/{NAME}/{skills.ROW_FILE}"])
    assert row_staged["deployed"] is False and "retire it" in row_staged["says"]
    assert row_staged["removed_by"]["subject"] == "a person removes the skill folder"
    assert env.skill_md().is_file()
    assert skill_writer.deployed_authored_sha256(env.home, NAME) == recorded
    assert env.row()["last_write"]["authored_sha256"] == recorded
    assert f"[skill changed] {NAME}" in _section(_report(result), "Decided in the user's stead")


def test_sk_e_2b_a_restore_that_also_changes_the_text_is_written(env, monkeypatch):
    """The write's own rule lets an exact restore through (the interrupted
    create's case); a restore that also changes the text needs the
    compare-and-swap against absence (``expect_missing``)."""
    _set_writing(env, '"on"')
    assert env.write().ok
    _lesson(env, RID)
    _remove_folder(env)
    _phases(monkeypatch, _restore_b(extra="A line the restore adds."))

    result = _run(env)

    assert "A line the restore adds." in env.skill_md().read_text(encoding="utf-8")
    assert env.row()["last_write"]["authored_sha256"] == skill_writer.deployed_authored_sha256(env.home, NAME)
    assert "is missing from the skills root" not in _report(result)


def test_sk_e_3_a_file_appearing_before_the_restore_refuses_it(env, monkeypatch):
    _set_writing(env, '"on"')
    assert env.write().ok
    _lesson(env, RID)
    _remove_folder(env)
    placed = "---\nname: mouse-care\ndescription: a person's own\n---\n\n# Mine\n"

    def a_person_puts_it_back():
        path = env.skill_md()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(placed, encoding="utf-8")

    _phases(monkeypatch, _restore_b(during=a_person_puts_it_back))

    result = _run(env)

    assert env.skill_md().read_text(encoding="utf-8") == placed
    refused = _section(_report(result), "Refused / could not do")
    assert "target-busy" in refused and "something is there now" in refused


def test_sk_e_3b_the_same_restore_run_again_is_idempotent(env):
    """Gate r1 finding 2: the overseer's resume re-calls the restore with
    ``expect_missing``; finding exactly that write's own files there is ok
    with no second commit. Control: a file the restore does not write,
    placed beside them, still refuses."""
    assert env.write().ok
    _remove_folder(env)
    restored = sk1.draft()
    restored["SKILL.md"] += "\nA line the restore adds.\n"
    first = env.write(restored, case=sk1.CASE2, expect_missing=True)
    assert first.ok, first.problems
    ledger, root = env.head(env.home), env.head(env.root)

    again = env.write(restored, case=sk1.CASE2, expect_missing=True)

    assert again.ok, again.problems
    assert (env.head(env.home), env.head(env.root)) == (ledger, root)
    assert env.status(env.home) == "" and env.status(env.root) == ""

    # an interrupted restore: its files landed, uncommitted, and the rerun finishes it
    git(env.root, "reset", "-q", "--soft", "HEAD~1")
    assert env.status(env.root) != ""  # control: the restore's own bytes are uncommitted
    resumed = env.write(restored, case=sk1.CASE2, expect_missing=True)
    assert resumed.ok, resumed.problems
    assert env.status(env.root) == ""

    # a file a write leaves alone (not a managed reference), so the authored
    # hash before and after it would be the same: only the file list tells
    foreign = env.skill_dir() / "notes.txt"
    foreign.write_text("a person's own file\n", encoding="utf-8")
    commit_all(env.root, "a person adds a file")
    refused = env.write(restored, case=sk1.CASE2, expect_missing=True)
    assert not refused.ok and refused.kind == "target-busy"
    assert "something is there now" in refused.problems[0]


def test_sk_e_a_skill_with_no_folder_and_no_marketplace_entry_retires(env):
    assert env.write().ok
    _remove_folder(env)
    market = env.marketplace.read_text(encoding="utf-8")
    env.marketplace.write_text(market.replace(f'"name": "{NAME}"', '"name": "gone-entry"'), encoding="utf-8")
    commit_all(env.root, "the entry went too")
    result = skill_writer.retire(env.home, NAME, case=sk1.CASE2, by="overseer", no_push=True)
    assert result.ok, result.problems
    assert env.row()["status"] == "retired"


def test_sk_e_4_lessons_yaml_marks_a_lesson_in_an_authored_reference(env, monkeypatch):
    _set_writing(env, '"on"')
    assert env.write().ok
    create_record(env.home, make_behavior(scope=f"skill:{NAME}", record_id=RID))
    commit_all(env.home, f"seed {RID}")
    verbs.route(env.home, RID, dest=f"reference:{sk1.REF.split('/')[-1]}", no_push=True)
    seen: dict = {}
    _phases(monkeypatch, lambda stage: None, seen=seen)

    _run(env)

    lessons = YAML(typ="safe").load(seen["stage"][f"{skills.OWNED_DIR}/{NAME}/{skills.LESSONS_FILE}"])
    assert RID in lessons["lessons"]  # control: the lesson is in the skill
    assert lessons["in_reference_files"] == {RID: sk1.REF}


# ============================ SK-F: a skill built from several cases' lessons


def _two_placed(env: sk1.Env) -> tuple[str, str]:
    from test_u3b_steward_authority import _route_through_a_case

    setup = env.tmp / "setup"
    setup.mkdir(exist_ok=True)
    first = _route_through_a_case(env.home, setup, RID)
    setup2 = env.tmp / "setup2"
    setup2.mkdir(exist_ok=True)
    second = _route_through_a_case(env.home, setup2, RID2)
    return first, second


def _multi_b(first: str, second: str, *, second_names_skill: bool = True):
    def write_b(stage):
        _write_folder(stage, NAME, sk1.draft())
        build = _case([RID], kind="reconsider", supersedes=first)
        build["evidence"] = [{"ref": f"record:{RID}", "quote": "status: routed"}]
        _dump(stage / "case-build.yaml", build)
        _dump(stage / "sheet-build.yaml", _route_sheet([RID]))
        more = _case([RID2], kind="reconsider", supersedes=second, lessons=[RID2])
        more["evidence"] = [{"ref": f"record:{RID2}", "quote": "status: routed"}]
        if not second_names_skill:
            del more["decision"]["skill"]
        # sorted before the build pair by name, so only the runner's
        # ordering applies the build first
        _dump(stage / "case-a-more.yaml", more)
        _dump(stage / "sheet-a-more.yaml", _route_sheet([RID2]))
    return write_b


@pytest.mark.parametrize("names_skill", [True, False])
def test_sk_f_1_two_cases_placed_lessons_both_move_into_the_new_skill(env, monkeypatch, names_skill):
    _set_writing(env, '"on"')
    first, second = _two_placed(env)
    assert RID in _old_skill_md(env) and RID2 in _old_skill_md(env)  # control
    _phases(monkeypatch, _multi_b(first, second, second_names_skill=names_skill))

    result = _run(env)

    refused = _section(_report(result), "Refused / could not do")
    text = env.skill_md().read_text(encoding="utf-8")
    assert f"({RID})" in text and f"({RID2})" in text, refused
    old = _old_skill_md(env)
    assert RID not in old and RID2 not in old
    for rid in (RID, RID2):
        routing = Record.from_path(find_record_path(env.home, rid)).routing or {}
        assert routing.get("destination") == "new-skill" and routing.get("new_skill") == NAME


def test_sk_f_1a_a_mover_whose_build_pair_is_dropped_later_in_the_loop_is_dropped(env, monkeypatch):
    """Gate r1 finding 3a: the mover (a plain reconsider pair, iterated
    before the build pair) was judged "would-apply once written"; the build
    pair is then dropped by its rule check. The mover is dropped whole: its
    case is not recorded and its lesson stays where it was."""
    _set_writing(env, '"on"')
    first, second = _two_placed(env)
    _phases(monkeypatch, _multi_b(first, second, second_names_skill=False))
    real_rule = overseer_run._case_rule_problem

    def rule(path, run_id):
        if Path(path).name == "case-build.yaml":
            return "a rule the test's case writer names"
        return real_rule(path, run_id)

    monkeypatch.setattr(overseer_run, "_case_rule_problem", rule)
    before = {row["case"] for row in cases.list_cases(env.home)}

    result = _run(env)

    refused = _section(_report(result), "Refused / could not do")
    assert "case-build.yaml" in refused and "a rule the test's case writer names" in refused  # control
    assert (
        f"case-a-more.yaml: dropped with sheet-a-more.yaml — it moves lessons into "
        f"new-skill:{NAME}, and the pair that was to build {NAME} this run was dropped"
    ) in refused
    assert {row["case"] for row in cases.list_cases(env.home)} == before
    assert RID2 in _old_skill_md(env) and not env.skill_md().exists()


@pytest.mark.parametrize("kind", ["target-busy", "git"])
def test_sk_f_1b_a_mover_after_a_refused_build_is_dropped_with_it(env, monkeypatch, kind):
    """Gate r1 finding 3b: the build pair's write is refused at apply; the
    mover applied after it is dropped with it, its case not recorded. A
    ``git`` refusal is tried again by the resume, and the mover with it."""
    _set_writing(env, '"on"')
    first, second = _two_placed(env)
    _phases(monkeypatch, _multi_b(first, second, second_names_skill=False))
    real_write = skill_writer.write
    calls: list[str] = []

    def write(home, name, files, **kwargs):
        calls.append(name)
        if len(calls) == 1:
            if kind == "git":
                return _git_refusal(name)
            return skill_writer.WriteResult(
                name=name, ok=False, kind=skill_writer.KIND_TARGET_BUSY,
                problems=("something is in the way",),
            )
        return real_write(home, name, files, **kwargs)

    monkeypatch.setattr(skill_writer, "write", write)
    before = {row["case"] for row in cases.list_cases(env.home)}

    result = _run(env)

    assert calls == [NAME]  # control: the build was tried, and refused
    refused = _section(_report(result), "Refused / could not do")
    why = (
        f"whose build met {kind} trouble; the run's resume tries again" if kind == "git"
        else "whose build was refused this run"
    )
    assert f"dropped with sheet-a-more.yaml — it moves lessons into new-skill:{NAME}, {why}" in refused
    assert {row["case"] for row in cases.list_cases(env.home)} == before
    assert RID2 in _old_skill_md(env)
    if kind != "git":
        assert overseer_run._unfinished_manifest(env.home) is None
        return

    assert overseer_run._unfinished_manifest(env.home) is not None
    _run(env)

    assert overseer_run._unfinished_manifest(env.home) is None
    text = env.skill_md().read_text(encoding="utf-8")
    assert f"({RID})" in text and f"({RID2})" in text
    assert len({row["case"] for row in cases.list_cases(env.home)} - before) == 2


def test_sk_f_2_a_line_doomed_on_its_old_side_drops_before_the_skill_is_written(env):
    """The reroute's old-side checks run in the preview (the check itself:
    test 2b): a line they refuse is refused there, not believed
    would-apply."""
    from test_u3b_steward_authority import _route_through_a_case

    setup = env.tmp / "setup"
    setup.mkdir()
    _route_through_a_case(env.home, setup, RID)
    _lesson(env, RID2)
    sheet = _into(RID, RID2)
    kwargs = {"building": {NAME}, "reconsidered": {RID}}
    assert _shown(env, sheet, **kwargs)[1] == "would-apply"  # control: the placed lesson passes

    def doomed(home, record_id, *, note=None):
        return f"{record_id}: the old placement cannot be retired"

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(verbs, "reroute_old_side_problem", doomed)
        out = batch.dry_run(env.home, sheet, actor="overseer", **kwargs)
    assert out.items[0].state == "would-refuse"
    assert "old side" in (out.items[0].detail or "")


def test_sk_f_2b_the_old_side_check_refuses_a_lesson_no_longer_routed(env):
    from self_learn import verbs as v

    _lesson(env, RID)
    problem = v.reroute_old_side_problem(env.home, RID)
    assert problem is not None and RID in problem
    from test_u3b_steward_authority import _route_through_a_case

    setup = env.tmp / "setup"
    setup.mkdir()
    _route_through_a_case(env.home, setup, RID2)
    assert v.reroute_old_side_problem(env.home, RID2) is None  # control


def test_sk_f_3_a_sheetless_rewrite_meeting_git_trouble_is_finished_by_the_resume(env, monkeypatch):
    """The owed test for the pair-level retry branch (lane-handoff NIT on
    `run.py`): a sheetless pair has no item to keep the run open, so the
    pair itself is named in `retry_pending`."""
    _set_writing(env, '"on"')
    _lesson(env, RID)
    assert env.write().ok
    _phases(monkeypatch, _rewrite_b("The rewritten closing line."))
    real_write = skill_writer.write
    calls: list[str] = []

    def write(home, name, files, **kwargs):
        calls.append(name)
        if len(calls) == 1:
            return _git_refusal(name)
        return real_write(home, name, files, **kwargs)

    monkeypatch.setattr(skill_writer, "write", write)

    first = _run(env)
    assert calls == [NAME]  # control: the write was tried
    assert "The rewritten closing line." not in env.skill_md().read_text(encoding="utf-8")
    assert overseer_run._unfinished_manifest(env.home) is not None, _report(first)

    _run(env)

    assert len(calls) == 2
    assert "The rewritten closing line." in env.skill_md().read_text(encoding="utf-8")
    assert overseer_run._unfinished_manifest(env.home) is None


@pytest.mark.parametrize("when", ["before-phase-a", "during-phase-a"])
def test_preview_preserves_completed_pending_intent(env, monkeypatch, when):
    from self_learn import intents, gitops
    before = env.head(env.home)
    path = env.home / "pending-example"
    def interrupt():
        with gitops.commit_lock(env.home):
            intent = intents.begin(env.home, "fixture", [path], "pending example")
            path.write_text("pending")
            intents.complete(intent)
    _phases(monkeypatch, lambda stage: None)
    invoke = overseer_run.invocation.write_session
    def phase(spec):
        if when == "during-phase-a" and spec.label == "phase-a":
            interrupt()
        return invoke(spec)
    monkeypatch.setattr(overseer_run.invocation, "write_session", phase)
    if when == "before-phase-a":
        interrupt()
    result = _run(env, dry_run=True)
    assert env.head(env.home) == before
    assert result.status == "stopped" and list(intents.intents_dir(env.home).glob("*.json"))


def test_rename_preview_uses_read_only_script_inspection(env, monkeypatch):
    import test_skill_scripts as script_tests
    from self_learn import skill_scripts
    assert env.write().ok
    assert env.write(name="second-skill").ok
    script_tests.fake(monkeypatch)
    draft = script_tests.held(env)
    def busy(*args):
        raise OSError("simulated host contention")
    with monkeypatch.context() as patch:
        patch.setattr(skill_scripts, "_activate_locked", busy)
        approved = skill_scripts.review(env.home, draft["id"], note="fixture review")
    assert approved["state"] == "approved"
    before = env.head(env.home), env.head(env.root)
    assert skill_writer.rename_check(env.home, "second-skill", "new-name").ok
    assert (env.head(env.home), env.head(env.root)) == before
    assert skill_scripts.get(env.home, draft["id"])["state"] == "approved"


def test_rewrite_guard_covers_the_bytes_shown_during_staging(env, monkeypatch):
    assert env.write().ok
    _lesson(env, RID)
    write = overseer_run._write_stage
    def write_then_edit(stage, path, text):
        write(stage, path, text)
        if path == stage / skills.OWNED_DIR / NAME / skills.FILES_DIR / "SKILL.md":
            _person_edits(env, "Keep this concurrent edit.")
    monkeypatch.setattr(overseer_run, "_write_stage", write_then_edit)
    _phases(monkeypatch, _rewrite_b("Replacement paragraph."))
    result = _run(env)
    assert "Keep this concurrent edit." in env.skill_md().read_text()
    assert "target-busy" in _report(result)


def test_retirement_resumes_registry_write_after_host_removal(env, monkeypatch):
    from self_learn import gitops
    assert env.write().ok
    _lesson(env, RID)
    def retire_case(stage):
        _dump(stage / "case-retire.yaml", _case([RID], outcome="retire", lessons=[]))
        _dump(stage / "sheet-retire.yaml", {"version": 1, "items": []})
    _phases(monkeypatch, retire_case)
    update = skill_registry.with_update
    def fail_after_removal(*args, **kwargs):
        if not env.plugin_dir().exists():
            raise gitops.GitOpsError("simulated registry failure")
        return update(*args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(skill_registry, "with_update", fail_after_removal)
        first = _run(env)
    assert not env.plugin_dir().exists() and env.row()["status"] == "live"
    assert overseer_run.has_unfinished_work(env.home), _report(first)
    second = _run(env)
    assert second.run == first.run and env.row()["status"] == "retired"
