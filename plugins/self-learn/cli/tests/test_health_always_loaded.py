"""The population module's zero-fire nudge: it goes to always-loaded lines
only, and counts fires since the week's start.

Measured 2026-10-05 against the live ledger: ``_always_loaded_ids`` returned
EVERY routed user-scope record, so lessons routed to a reference shelf, a
path-scoped rule, a skill or a hook were counted as if they were lines in the
always-loaded ``CLAUDE.md``. The nudge and the fired-lines health row share
that helper. (The no-fire health row these tests also read gave way to the
occasion rows, ``test_occasions_states.py``.)

Each absence assertion has a positive control checked first.
"""

from __future__ import annotations

import json
from pathlib import Path

from self_learn.overseer import population
from self_learn.records import Record
from support import days_ago, make_home


def _write_routed(
    home: Path, record_id: str, *, destination: str, variant: str | None = None
) -> None:
    """A user-scope record routed to *destination*, written straight into
    ``user/resolved`` (the pattern ``test_context_budget`` uses). The
    routing block stores the destination and, for a ``claude-md`` route,
    an optional ``variant`` (``rules`` / ``local``)."""
    record = Record.create(
        type="behavior",
        scope="user",
        source="teach",
        kind="anti-pattern",
        trigger=f"About to do the thing {record_id} guards.",
        instruction="Do the corrective thing.",
        record_id=record_id,
    )
    routing: dict = {"routed_at": days_ago(60), "destination": destination, "by": "human"}
    if variant is not None:
        routing["variant"] = variant
    record.set_routing(routing)
    record.set_status("routed")
    resolved = home / "user" / "resolved"
    resolved.mkdir(parents=True, exist_ok=True)
    record.write(resolved / f"{record_id}.md")


def _write_fire(home: Path, record_id: str, *, days: int) -> None:
    """One ``fire`` telemetry event for *record_id*, *days* days old."""
    line = json.dumps(
        {
            "ts": days_ago(days),
            "kind": "fire",
            "record": record_id,
            "outcome": "suspected-compliance",
        }
    )
    tdir = home / "telemetry"
    tdir.mkdir(parents=True, exist_ok=True)
    with (tdir / "fires.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


# ------------------------------------------------ the zero-fire nudge

#: An old week start: no fire the tests write is older than it, so a record
#: gets the nudge exactly when it has no fire at all.
_OLD_WEEK = "2020-01-01T00:00:00Z"


def _zero_fire_ids(home: Path, week: str = _OLD_WEEK) -> list[str]:
    """Ids carrying an ``always-loaded-zero-fire`` nudge, through the public
    ``population.nudges`` entry point the overseer's runner calls."""
    offered = population.nudges(home, population._empty_coverage(), week)
    return [n["id"] for n in offered if n["kind"] == "always-loaded-zero-fire"]


def test_zero_fire_nudge_goes_to_always_loaded_lines_only(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    _write_routed(home, "lrn-00000001", destination="claude-md")
    _write_routed(home, "lrn-00000002", destination="claude-md", variant="local")
    _write_routed(home, "lrn-00000003", destination="reference")
    _write_routed(home, "lrn-00000004", destination="claude-md", variant="rules")
    _write_routed(home, "lrn-00000005", destination="skill")
    _write_routed(home, "lrn-00000006", destination="hook")

    ids = _zero_fire_ids(home)

    # Positive control first: the always-loaded routes DO get the nudge, so
    # the absence assertions below are about the filter, not a nudge that
    # never fires.
    assert "lrn-00000001" in ids
    assert "lrn-00000002" in ids
    assert ids == ["lrn-00000001", "lrn-00000002"], (
        "a lesson that is not an always-loaded line was nudged as one"
    )


def test_zero_fire_nudge_keeps_its_own_week_window(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    _write_routed(home, "lrn-000000e1", destination="claude-md")  # fired 3 days ago
    _write_routed(home, "lrn-000000e2", destination="claude-md")  # fired 20 days ago
    _write_routed(home, "lrn-000000e3", destination="claude-md")  # never fired
    _write_fire(home, "lrn-000000e1", days=3)
    _write_fire(home, "lrn-000000e2", days=20)

    ids = _zero_fire_ids(home, week=days_ago(7))

    # Positive control: the record with no fire at all is nudged.
    assert "lrn-000000e3" in ids
    # A fire inside the week silences the nudge...
    assert "lrn-000000e1" not in ids
    # ...and a fire before the week does not: this is a per-week nudge.
    assert ids == ["lrn-000000e2", "lrn-000000e3"]
