"""S-245 (health check 2026-12-07): the inbox says where a changed line
lives and which sessions load it.

The live inbox said "The steward changed a line every session loads" for a
lesson placed in a path-scoped rules file (loaded only when a matching file
is read): ``effects.always_loaded_user_scope`` read ``destination:
claude-md`` and ignored the ``rules`` variant. A rewrite (``replace``) of a
line in the user's CLAUDE.md, the one file every session loads, was never
said at all. Every scenario runs in a sandbox ledger; no model call.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from self_learn import attention, attention_packet, effects, settings
from self_learn.ledger_ops import create_record, find_record_path
from self_learn.records import Record
from support import make_behavior, make_home


@pytest.fixture(autouse=True)
def person(tmp_path, monkeypatch):
    for marker in settings.AGENT_CALLER_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(path))
    return path


def _iso(delta: timedelta = timedelta()) -> str:
    return (datetime.now(timezone.utc) + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def _placed(home: Path, rid: str, scope: str, routing: dict, *, trigger: str,
            project: Path | None = None, status: str = "routed") -> None:
    record = make_behavior(scope=scope, record_id=rid, trigger=trigger)
    if project is not None:
        project.mkdir(parents=True, exist_ok=True)
    pending = create_record(home, record, project_path=project)
    placed = Record.from_path(pending)
    placed._fm["status"] = status  # noqa: SLF001 -- a fixture, not a verb
    placed._fm["routing"] = {"routed_at": _iso(-timedelta(days=1)), "by": "steward", **routing}
    resolved = pending.parent.parent / "resolved" / pending.name
    resolved.parent.mkdir(parents=True, exist_ok=True)
    placed.write(resolved)
    pending.unlink()
    assert find_record_path(home, rid) == resolved


RULES = "lrn-aaaa0001"    # user scope, path-scoped rules file
ALWAYS = "lrn-aaaa0002"   # user scope, the user's CLAUDE.md
PROJECT = "lrn-aaaa0003"  # project scope, the project's CLAUDE.local.md


@pytest.fixture
def placed(home, tmp_path):
    _placed(home, RULES, "user", {"destination": "claude-md", "variant": "rules",
                                  "rules_topic": "process-fakes",
                                  "rules_paths": ["repos/x/tests/test_a.py"]},
            trigger="About to fake a process name in a test")
    _placed(home, ALWAYS, "user", {"destination": "claude-md"},
            trigger="About to report a decision")
    _placed(home, PROJECT, "project", {"destination": "claude-md", "variant": "local"},
            trigger="About to stack cubes into a volume", project=tmp_path / "repos" / "cad")
    return home


def _manifest(home: Path, run_id: str, effects_rows: list[dict]) -> None:
    runs = home / "cases" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / f"{run_id}.json").write_text(json.dumps({
        "version": 1, "actor": "steward", "run_id": run_id, "ledger_effects": [],
        "completed_at": _iso(-timedelta(hours=2)), "started_at": _iso(-timedelta(hours=3)),
        "decided": [], "attention_effects": effects_rows,
    }), encoding="utf-8")


def _by_lesson(home: Path) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for item in attention.read(home)["items"]:
        for ref in item.get("refs") or []:
            out.setdefault(ref, []).append(item)
    return out


# ------------------------------------------------------------ the rows


def test_a_rules_file_route_is_not_an_always_loaded_line(placed):
    row = effects.effect_row(placed, lesson=RULES, verb="route",
                             destination="claude-md:rules:process-fakes", hook_activation=False)
    assert row["always_loaded"] is False
    assert row["placement"]["class"] == "rules"
    assert row["placement"]["topic"] == "process-fakes"
    assert effects.always_loaded_user_scope(placed, RULES) is False


def test_the_users_claude_md_is_an_always_loaded_line(placed):
    """Positive control for the predicate's narrowing."""
    row = effects.effect_row(placed, lesson=ALWAYS, verb="route", destination="claude-md",
                             hook_activation=False)
    assert row["always_loaded"] is True and row["placement"]["class"] == "always"


def test_a_replace_in_the_users_claude_md_is_an_always_loaded_change(placed):
    row = effects.effect_row(placed, lesson=ALWAYS, verb="replace", destination=None,
                             hook_activation=False)
    assert row["always_loaded"] is True


def test_a_project_line_names_its_project(placed):
    row = effects.effect_row(placed, lesson=PROJECT, verb="route", destination="claude-md:local",
                             hook_activation=False)
    assert row["always_loaded"] is False
    assert row["placement"] == {"class": "project", "destination": "claude-md", "topic": None,
                                "project": "cad", "local": True}


def test_a_verb_that_places_nothing_records_no_placement(placed):
    row = effects.effect_row(placed, lesson=RULES, verb="premises", destination=None,
                             hook_activation=False)
    assert "placement" not in row and row["always_loaded"] is False


# ------------------------------------------------------------ the inbox


def test_the_inbox_names_each_file_and_who_loads_it(placed):
    _manifest(placed, "run-aaaaaaaaaaaa", [
        effects.effect_row(placed, lesson=lid, verb="route", destination=dest,
                           hook_activation=False, case=case)
        for lid, dest, case in ((ALWAYS, "claude-md", "case-aaaa0002"),
                                (RULES, "claude-md:rules:process-fakes", "case-aaaa0001"),
                                (PROJECT, "claude-md:local", "case-aaaa0003"))
    ])
    items = _by_lesson(placed)
    (always,) = [i for i in items[ALWAYS] if i["kind"] != "decided.steward-run"]
    assert always["kind"] == "decided.always-loaded" and always["flagged"]
    assert "a line every session loads" in always["title"]

    (rules,) = [i for i in items[RULES] if i["kind"] != "decided.steward-run"]
    assert rules["kind"] == "decided.instruction-line"
    assert "every session" not in rules["title"]
    assert "the rules file process-fakes" in rules["title"]
    assert not rules["flagged"], "only an always-loaded change lights the icon (answer 5)"

    (project,) = [i for i in items[PROJECT] if i["kind"] != "decided.steward-run"]
    assert project["kind"] == "decided.instruction-line"
    assert "the cad project's CLAUDE.local.md" in project["title"]
    assert "every session" not in project["title"]


def test_one_decision_that_changed_two_lines_names_both(placed):
    """SA-B7: the item's identity is the case, so its lines share one item."""
    second = "lrn-aaaa0004"
    _placed(placed, second, "user", {"destination": "claude-md"}, trigger="About to rename a branch")
    _manifest(placed, "run-aaaaaaaaaaaa", [
        effects.effect_row(placed, lesson=lid, verb="route", destination=dest,
                           hook_activation=False, case="case-aaaa0002")
        for lid, dest in ((ALWAYS, "claude-md"), (second, "claude-md"),
                          (RULES, "claude-md:rules:process-fakes"), (PROJECT, "claude-md:local"))
    ])
    items = {i["kind"]: i for i in attention.read(placed)["items"]}
    always = items["decided.always-loaded"]
    assert always["id"] == attention.item_id("decided.always-loaded", "case-aaaa0002")
    assert always["refs"] == [ALWAYS, second, "case-aaaa0002"]
    assert "2 lines every session loads" in always["title"]
    assert "About to report a decision" in always["title"]
    assert "About to rename a branch" in always["title"]
    some = items["decided.instruction-line"]
    assert some["refs"] == [RULES, PROJECT, "case-aaaa0002"]
    assert "the rules file process-fakes" in some["title"]
    assert "the cad project's CLAUDE.local.md" in some["title"]


def test_an_older_row_that_called_a_rules_file_always_loaded_is_read_again(placed):
    """The live manifests carry rows written before the fix: a rules-file
    route stored ``always_loaded: true``, a CLAUDE.md replace ``false``."""
    _manifest(placed, "run-bbbbbbbbbbbb", [
        {"always_loaded": True, "at": _iso(-timedelta(hours=2)),
         "destination": "claude-md:rules:process-fakes", "hook_activated": False,
         "lesson": RULES, "verb": "route"},
        {"always_loaded": False, "at": _iso(-timedelta(hours=2)), "case": "case-aaaa0009",
         "destination": None, "hook_activated": False, "lesson": ALWAYS, "verb": "replace"},
    ])
    items = _by_lesson(placed)
    kinds = {i["kind"] for i in items[RULES]}
    assert "decided.always-loaded" not in kinds and "decided.instruction-line" in kinds
    assert "decided.always-loaded" in {i["kind"] for i in items[ALWAYS]}


def test_the_new_kind_is_a_code_kind_the_person_can_reclass():
    assert "decided.instruction-line" in attention.KINDS
    assert "decided.instruction-line" in settings.ATTENTION_CODE_KINDS


def test_the_nightly_in_short_counts_each_kind_of_line(placed):
    words = attention_packet.counted_in_short({"use": 2}, always_loaded=1, some_sessions=2)
    assert words.endswith("It changed 1 line that every session loads. It changed 2 lines "
                          "that only some sessions load (a path-scoped rules file or a "
                          "project's own file).")


def test_the_inbox_reads_placement_facts_without_parsing_a_header(placed):
    """The inbox reads a lesson's placement by a line scan of its header
    (it names hundreds of lessons and must survive a damaged one); the scan
    agrees with the parsed record for each kind of placement."""
    for rid in (RULES, ALWAYS, PROJECT):
        text = find_record_path(placed, rid).read_text(encoding="utf-8")
        scanned = effects.header_facts(text)
        parsed = effects.record_facts(placed, rid)
        assert parsed is not None
        for key in ("scope", "destination", "variant", "rules_topic"):
            assert scanned.get(key) == parsed.get(key), (rid, key)
    assert effects.header_facts("## Trigger\n\nno header\n") == {}


def test_an_older_project_row_names_its_project_from_the_inbox_scan(placed):
    _manifest(placed, "run-dddddddddddd", [
        {"always_loaded": False, "at": _iso(-timedelta(hours=2)), "case": "case-aaaa0004",
         "destination": "claude-md:local", "hook_activated": False, "lesson": PROJECT,
         "verb": "route"},
    ])
    (item,) = [i for i in _by_lesson(placed)[PROJECT] if i["kind"] != "decided.steward-run"]
    assert item["kind"] == "decided.instruction-line"
    assert "the cad project's CLAUDE.local.md" in item["title"]
