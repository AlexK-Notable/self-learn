"""S-HC-C2 (health check 2026-12-07): the Health page shows where rules
load, from the split the CLI counted (``report --json`` ``placements`` and
``placements_recent``), never a bare ``claude-md`` count. The page only
arranges the CLI's numbers (09 §3)."""

from __future__ import annotations

from self_learn_ui import health

REPORT = {
    "destinations": {"claude-md": 115, "hook": 34},
    "placements": {"always": 17, "rules": 77, "project": 21, "hook": 34, "new-skill": 24,
                   "skill-md": 76, "reference": 0, "other": 0},
    "placements_recent": {
        "days": 30,
        "placed": {"always": 15, "rules": 39, "project": 9, "hook": 24, "new-skill": 0,
                   "skill-md": 0, "reference": 0, "other": 0},
        "left_always": {"total": 6, "moved": {"hook": 3, "not placed yet": 1},
                        "retired": 1, "rejected": 1},
    },
}


def test_the_destinations_line_is_the_split_by_where_rules_load():
    line = health.build_health(REPORT, {}, {}, [])["destinations_line"]
    assert line == ("Where they load: 17 in your CLAUDE.md (every session), 77 in path-scoped "
                    "rules files, 21 in projects' own files, 34 in warning or blocking hooks, "
                    "24 in skills self-learn wrote, 76 in skills it adds to.")
    assert "instructions files" not in line


def test_the_recent_line_says_what_left_the_always_loaded_file():
    line = health.build_health(REPORT, {}, {}, [])["recent_line"]
    assert line == ("Last 30 days: placed 15 in your CLAUDE.md (every session), 39 in "
                    "path-scoped rules files, 9 in projects' own files, 24 in warning or "
                    "blocking hooks; 6 left your CLAUDE.md (3 moved to warning or blocking "
                    "hooks, 1 rewritten, the new version not placed yet, 1 retired, "
                    "1 rejected).")


def test_an_older_cli_without_the_split_keeps_the_old_line():
    """Positive control: the fallback still draws the lumped counts."""
    page = health.build_health({"destinations": {"claude-md": 3}}, {}, {}, [])
    assert page["destinations_line"] == "By kind: 3 instructions files."
    assert page["recent_line"] == ""


def test_a_path_scoped_rule_never_reads_as_your_instructions():
    assert health.place_words("claude-md", "user", "Your instructions", "rules", "gtk-css") == (
        "Rules file gtk-css", "For all your work")
    assert health.place_words("claude-md", "user", "Your instructions") == ("Your instructions", "")
    assert health.place_words("claude-md", "project", "cad", "local") == (
        "Local instructions file", "cad")
