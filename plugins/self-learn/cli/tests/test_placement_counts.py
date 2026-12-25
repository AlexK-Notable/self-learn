"""S-246 (health check 2026-12-07): the facts report counts where lessons
load, not by the raw ``destination``.

``self-learn report`` said "live routed rules by destination: 115 →
claude-md, …", lumping the user's always-loaded CLAUDE.md, path-scoped
rules files and every project's file. The split and a "last 30 days" line
are counted from records' routing and history and the run manifests'
``attention_effects`` rows (no new store). Sandbox ledger; no model call.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from self_learn import report
from self_learn.ledger_ops import create_record
from self_learn.records import Record
from support import make_behavior, make_home

TODAY = date(2026, 12, 7)
RECENT = "2026-12-03T10:00:00Z"
OLD = "2026-09-01T10:00:00Z"


@pytest.fixture(autouse=True)
def scratch_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(path))
    return path


def _lesson(home: Path, rid: str, scope: str, *, status: str = "routed",
            routing: dict | None = None, history: list | None = None,
            superseded_by: str | None = None, project: Path | None = None) -> None:
    record = make_behavior(scope=scope, record_id=rid, trigger=f"About to do {rid}")
    if project is not None:
        project.mkdir(parents=True, exist_ok=True)
    pending = create_record(home, record, project_path=project)
    placed = Record.from_path(pending)
    fm = placed._fm  # noqa: SLF001 -- a fixture, not a verb
    fm["status"] = status
    if routing is not None:
        fm["routing"] = {"by": "steward", **routing}
    if history:
        fm["history"] = history
    if superseded_by:
        fm["superseded_by"] = superseded_by
    target = pending.parent.parent / ("pending" if status == "pending" else "resolved") / pending.name
    target.parent.mkdir(parents=True, exist_ok=True)
    placed.write(target)
    if target != pending:
        pending.unlink()


def _effects(home: Path, rows: list[dict]) -> None:
    runs = home / "cases" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / "run-cccccccccccc.json").write_text(json.dumps(
        {"version": 1, "actor": "steward", "run_id": "run-cccccccccccc",
         "attention_effects": rows}), encoding="utf-8")


@pytest.fixture
def ledger(home, tmp_path):
    claude = {"destination": "claude-md", "routed_at": OLD}
    # live: one in each instruction file, a hook, two skills
    _lesson(home, "lrn-bbbb0001", "user", routing=dict(claude))
    _lesson(home, "lrn-bbbb0002", "user", routing={"destination": "claude-md", "variant": "rules",
                                                   "rules_topic": "t", "routed_at": RECENT})
    _lesson(home, "lrn-bbbb0003", "project", project=tmp_path / "repos" / "cad",
            routing={"destination": "claude-md", "variant": "local", "routed_at": RECENT})
    _lesson(home, "lrn-bbbb0004", "skill:s", routing={"destination": "skill-md", "routed_at": OLD})
    _lesson(home, "lrn-bbbb0005", "skill:s", routing={"destination": "new-skill", "routed_at": OLD})
    # moved out of the user's CLAUDE.md to a hook four days ago
    _lesson(home, "lrn-bbbb0006", "user",
            routing={"destination": "hook", "routed_at": RECENT},
            history=[{"at": RECENT, "event": "routing", "routing": dict(claude)}])
    # moved out long ago: not in the window
    _lesson(home, "lrn-bbbb0007", "user",
            routing={"destination": "hook", "routed_at": OLD},
            history=[{"at": OLD, "event": "routing", "routing": dict(claude)}])
    # retired and rejected out of the user's CLAUDE.md by a run this week
    _lesson(home, "lrn-bbbb0008", "user", status="superseded", routing=dict(claude),
            superseded_by="covered_by:skill-md:s")
    _lesson(home, "lrn-bbbb0009", "user", status="rejected", routing=dict(claude))
    # rewritten in place: the new version is in the user's CLAUDE.md again
    _lesson(home, "lrn-bbbb000a", "user", status="superseded", routing=dict(claude),
            superseded_by="lrn-bbbb000b")
    _lesson(home, "lrn-bbbb000b", "user", routing={"destination": "claude-md", "routed_at": RECENT})
    # a path-scoped rule retired: never in the always-loaded file
    _lesson(home, "lrn-bbbb000c", "user", status="superseded",
            routing={"destination": "claude-md", "variant": "rules", "routed_at": OLD},
            superseded_by="covered_by:skill-md:s")
    _effects(home, [
        {"lesson": "lrn-bbbb0008", "verb": "retire", "at": RECENT},
        {"lesson": "lrn-bbbb0009", "verb": "reject", "at": RECENT},
        {"lesson": "lrn-bbbb000a", "verb": "replace", "at": RECENT},
        {"lesson": "lrn-bbbb000c", "verb": "retire", "at": RECENT},
    ])
    return home


def test_the_live_split_tells_the_three_instruction_files_apart(ledger, tmp_path):
    facts = report.gather(ledger, today=TODAY, claude_dir=tmp_path / "no-claude")
    assert facts["destinations"]["claude-md"] == 4  # the lumped count the line used to print
    split = facts["placements"]
    assert (split["always"], split["rules"], split["project"]) == (2, 1, 1)
    assert (split["hook"], split["skill-md"], split["new-skill"]) == (2, 1, 1)


def test_the_last_30_days_count_placements_and_what_left_the_always_loaded_file(ledger, tmp_path):
    recent = report.gather(ledger, today=TODAY, claude_dir=tmp_path / "no-claude")[
        "placements_recent"]
    assert recent["days"] == 30
    placed = recent["placed"]
    assert (placed["always"], placed["rules"], placed["project"], placed["hook"]) == (1, 1, 1, 1)
    left = recent["left_always"]
    assert left == {"total": 3, "moved": {"hook": 1}, "retired": 1, "rejected": 1}


def test_the_flow_counts_every_lesson_once_from_source_to_outcome(home):
    placed = {"destination": "claude-md", "routed_at": OLD}
    _lesson(home, "lrn-f1000001", "user", routing=placed)
    _lesson(home, "lrn-f1000002", "user", routing=placed)
    _lesson(home, "lrn-f1000003", "user", status="superseded", routing=placed, superseded_by="canon")
    _lesson(home, "lrn-f1000004", "user", status="superseded", routing=placed, superseded_by="lrn-f1000001")
    _lesson(home, "lrn-f1000005", "user", status="pending")
    flow = report.gather(home, today=TODAY)["flow"]
    assert flow["total"] == 5 == sum(cell["n"] for cell in flow["cells"])
    assert {(c["source"], c["outcome"], c["placement_class"]): c["n"] for c in flow["cells"]} == {
        ("teach", "active", "always"): 2, ("teach", "retired", None): 1,
        ("teach", "replaced", None): 1, ("teach", "pending", None): 1}


def test_the_text_report_prints_the_split_not_the_lumped_line(ledger, tmp_path):
    text = report.render_text(report.gather(ledger, today=TODAY, claude_dir=tmp_path / "no-claude"))
    assert "live routed rules by destination" not in text
    assert ("live routed rules by where they load: 2 in your CLAUDE.md (every session), "
            "1 in path-scoped rules files, 1 in projects' own files, 2 in hooks, "
            "1 in skills self-learn wrote, 1 in skills it appends to") in text
    assert ("last 30 days: placed 1 in your CLAUDE.md (every session), 1 in path-scoped "
            "rules files, 1 in projects' own files, 1 in hooks; 3 left your CLAUDE.md "
            "(1 moved to hooks, 1 retired, 1 rejected)") in text


def test_routed_live_rows_carry_the_variant(ledger, tmp_path):
    rows = {r["id"]: r for r in report.gather(ledger, today=TODAY,
                                               claude_dir=tmp_path / "no-claude")["routed_live"]}
    assert (rows["lrn-bbbb0002"]["variant"], rows["lrn-bbbb0002"]["rules_topic"]) == ("rules", "t")
    assert rows["lrn-bbbb0001"]["variant"] is None
