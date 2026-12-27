"""O-7 catalogue-health facts for the overseer's phase-B packet.

Every exported fact builder is a projection or comparison over values read by
existing modules.  This module never calls a model and never writes the
ledger.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from ruamel.yaml import YAML

from .. import conditions, gitops, report, scan, settings, skill_loads, telemetry
from .. import notices as project_notices
from ..always_loaded import is_always_loaded
from ..ledger import Bucket, discover_buckets
from ..primitives import chrono
from ..records import Record, RecordError, is_replacement


#: How far back a fire counts when a line is joined to the skills loaded
#: where it fired.
_FIRE_WINDOW_DAYS = 30


def context_budget_crowding(gathered: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "context-budget-crowding",
        "value": (gathered.get("context_budget") or {}).get("crowding", "unavailable"),
    }


def user_instruction_changes(home: Path) -> dict[str, Any]:
    """S-148: the text the user added by hand to their own always-loaded
    files in the last weeks (`canon_watch`, kept by the daily sweep). The
    nightly steward is offered the placed lessons a change RESEMBLES; a
    lesson a change contradicts in substance without sharing its words is
    only found by reading, which is this row's job."""
    from .. import canon_watch, premise_sweep

    try:
        changes = canon_watch._load_changes(  # noqa: SLF001 -- read-only
            canon_watch.watch_dir(premise_sweep.default_cache_dir(home))
        )
        value: Any = [
            {
                "file": change.path, "first_seen": change.at[:10],
                "text": scan.redact(change.text[:1500])[0],
            }
            for change in changes
        ]
    except Exception as exc:  # noqa: BLE001 -- a health row never ends the packet
        value = f"unavailable ({type(exc).__name__})"
    return {
        "kind": "user-instruction-changes",
        "label": (
            "Text the user wrote by hand in their own instruction files recently. Their words "
            "outrank a lesson: when a placed lesson (in any scope, a skill included) says more "
            "than, or the opposite of, what they wrote here, reconsider it in this run -- "
            "narrow it, replace it or retire it -- so that no agent has to do it by hand."
        ),
        "value": value,
    }


def user_always_loaded_budget(home: Path, since: str | None = None) -> dict[str, Any]:
    """S-147: the word budget of the user's always-loaded lesson lines and
    how the file stands against it (`always_budget.summary`). The nightly
    steward moves the lines ranked past it; the overseer is told the numbers
    because its own routes into that file are not refused by the budget."""
    from .. import always_budget

    try:
        value: Any = always_budget.summary(home)
    except Exception as exc:  # noqa: BLE001 -- a health row never ends the packet
        value = f"unavailable ({type(exc).__name__})"
    row: dict[str, Any] = {
        "kind": "user-claude-md-budget",
        "label": (
            "Words of lesson lines in the user's always-loaded CLAUDE.md against the budget "
            "(`always_loaded.user_word_budget`). Over it, do not add a line there without "
            "moving one out in the same run; the steward is moving the least-met lines. "
            "`kept_over_budget` lists the lines the steward kept in the file over the budget "
            "since your last run, each listed once: it is not asked about them again until "
            "the line, its placement or the budget changes or the file grows, so weighing "
            "them against the other lines (a shorter wording, a cheaper place it now has, "
            "or a weaker line to move instead) is yours."
        ),
        "value": value,
    }
    row["kept_over_budget"] = kept_over_budget(home, since)
    return row


def kept_over_budget(home: Path, since: str | None = None) -> list[dict[str, str]] | str:
    """S-242: the `@budget` keeps the steward made since the overseer's
    last completed run (the last seven days without one), newest keep
    per lesson, so each kept line is handed to the
    overseer once instead of coming back to the steward every night or
    month. ``"unavailable (...)"`` when the run records cannot be read."""
    from .. import placement_keeps

    try:
        if since is None:
            _, since = _last_completed_inputs(home)
        found = placement_keeps.kept_since(home, since)
    except Exception as exc:  # noqa: BLE001 -- a health row never ends the packet
        return f"unavailable ({type(exc).__name__})"
    return [
        {"lesson": keep.record_id, "case": keep.case, "kept_on": keep.at[:10],
         "file_words_then": keep.marks.get("total", "?")}
        for keep in found
    ]


def reference_read_verdict(gathered: dict[str, Any]) -> dict[str, Any]:
    context = gathered.get("context_budget") or {}
    return {
        "kind": "reference-read-verdict",
        "value": (context.get("conditional") or {}).get("reference", "unavailable"),
    }


def surface_reach(gathered: dict[str, Any]) -> dict[str, Any]:
    value = gathered.get("surface_reach", "unavailable")
    if isinstance(value, dict) and isinstance(value.get("rows"), list):
        # Preserve the report's totals (including unknowns) and observation
        # counts. A reachable lesson can still have a delivery gap.
        exceptions = [r for r in value["rows"] if r.get("state") != "reachable" or r.get("delivery_gap")]
        value = {**value, "rows": exceptions}
    return {"kind": "surface-reach", "value": value}


def recurrence_suspects(gathered: dict[str, Any]) -> dict[str, Any]:
    rows = gathered.get("recurrence_suspects")
    return {
        "kind": "recurrence-suspects",
        "value": list(rows) if isinstance(rows, list) else [],
    }


#: The occasion rows, in the packet's order.
_OCCASION_KINDS = (
    "occasions-fine-without-it", "occasions-not-needed", "occasions-not-looked-enough",
    "occasions-coverage", "occasions-acted-on",
)

#: What the occasion rows mean and what the overseer may do about them, for
#: its phase-B prompt (`overseer/run.py`).
OCCASION_FACTS_DOCTRINE = """\
health.yaml's catalogue_health also holds five rows about occasions: moments, found by reading the
sessions, when a placed lesson's situation really came up. Silence is never a reason to move, reword
or retire a lesson: a lesson that did not come up may simply not have been needed. That holds for
every count of silence you are given (a zero-fire nudge, a catalogue line with no fires, a skill no
session loaded). occasions-fine-without-it: lessons whose moment came up again and again while no
agent had them in front of it, with no trouble seen. Weigh retiring each: read its record, and keep
it when what it guards against is rare and costly. occasions-not-needed: looked for, and did not come
up. Do nothing about these. occasions-not-looked-enough: how many lessons we cannot say anything
about, and why. Do nothing about these either. occasions-coverage: how much of the work was read, and
roughly how much the reader misses. occasions-acted-on: what the steward moved, reworded or retired
since your last run because of occasions. Under Catalogue health write one sentence for each lesson
in occasions-acted-on (what was done and why), one for each lesson you retired or propose to retire
from occasions-fine-without-it, and one line on how much was read, from occasions-coverage. A state
of unavailable means that could not be read: say so and claim nothing. incomplete means some of the
steward's history could not be read or checked (unverified lists the cases): name what is there and
say the list may be short. Never ask the user about an occasion: nothing in these rows becomes an
entry in questions.yaml."""


def _placed_occasions(home: Path) -> tuple[Any, list[tuple[Any, Record, dict]]]:
    """The occasions summary, and every placed lesson with its bucket and row."""
    from .. import domain
    from ..occasions import states

    summary = states.summary(home)
    rows: list[tuple[Any, Record, dict]] = []
    for bucket in discover_buckets(home):
        for path in sorted((bucket.path / "resolved").glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, OSError, UnicodeDecodeError):
                continue
            if domain.is_canon_live(record):
                rows.append((bucket, record, summary.lesson(record)))
    return summary, rows


def occasion_rows(summary: Any, placed: list[tuple[Any, Record, dict]]) -> list[dict[str, Any]]:
    """What the lessons' occasions say, by state (`occasions.states`). The
    states that ask for a change go to the steward, not here."""
    by_state: dict[str, list[tuple[Record, dict]]] = {}
    for _bucket, record, row in placed:
        by_state.setdefault(row["state"], []).append((record, row))
    fine, quiet, unknown = (
        by_state.get(state, []) for state in ("fine-without-it", "not-needed", "not-looked-enough")
    )
    read = summary.coverage
    days = summary.days
    return [
        {
            "kind": _OCCASION_KINDS[0],
            "state": "ok",
            "label": (
                f"Lessons whose moment came up often in the last {days} days while no agent had them, "
                "with no trouble seen: agents may do this without the lesson. Weigh retiring each."
            ),
            "value": [
                {"lesson": record.id, "came_up": row["came_up"], "sessions": row["sessions"],
                 "followed": row["followed"], "sentence": row["sentence"]}
                for record, row in fine
            ],
        },
        {
            "kind": _OCCASION_KINDS[1],
            "state": "ok",
            "label": f"Lessons looked for in {days} days of work that did not come up. Never a reason to act.",
            "count": len(quiet),
            "value": [record.id for record, _row in quiet],
        },
        {
            "kind": _OCCASION_KINDS[2],
            "state": "ok",
            "label": "Lessons with nothing counted and too little known to say more, by reason. Never a reason to act.",
            "count": len(unknown),
            "value": dict(sorted(Counter(row["reason"] for _record, row in unknown).items())),
        },
        {
            "kind": _OCCASION_KINDS[3],
            "state": "ok" if read is not None else "not-observed",
            "value": read["sentence"] if read is not None else "No work has been read for occasions yet.",
        },
    ]


#: What a sheet line did to a placed lesson, in the overseer's words.
_CHANGED_BY = {
    "route": "moved", "replace": "reworded", "supersede": "replaced", "retire": "retired",
    "reject": "taken out of use", "defer": "put off",
}


def occasions_acted_on(home: Path, since: str) -> dict[str, Any]:
    """The placed lessons the steward moved, reworded or retired on an input
    their occasions raised, in the runs that finished since *since*. What was
    done is read from the lesson's own lines, all of which applied (a case
    covers several lessons), and only from a case that is intact."""
    from .. import cases, ledger_ops, steward

    start = chrono.to_dt(since)
    intact = {row.get("case") for row in cases.list_cases(home, only_ok=True)}
    manifests = steward.committed_manifests(home)
    value: list[dict[str, Any]] = []
    unverified: set[str] = set()
    for manifest in manifests:
        ended = chrono.to_dt(manifest.get("completed_at"))
        if ended is None or (start is not None and ended < start):
            continue
        recipes = manifest.get("cases") or {}
        for packet in manifest.get("packets") or []:
            decided = packet.get("dispositions") or {}
            for row in packet.get("inputs") or []:
                found, rid = row.get("occasions"), row.get("record")
                settled = decided.get(rid) or {}
                if not isinstance(found, dict) or settled.get("state") != "applied":
                    continue
                case = settled.get("case")
                done = [_CHANGED_BY[item["verb"]] for item in (recipes.get(case) or {}).get("items") or []
                        if item.get("id") == rid and item.get("verb") in _CHANGED_BY]
                if not done:
                    continue
                if case not in intact:
                    unverified.add(str(case))
                    continue
                entry = {"lesson": rid, "case": case, "done": " and ".join(done),
                         "because": f"{found.get('state')}: {found.get('sentence')}"}
                try:
                    now = Record.from_path(ledger_ops.find_record_path(home, rid)).superseded_by
                except (ledger_ops.LedgerOpsError, RecordError, OSError):
                    now = None
                if is_replacement(now):
                    entry["new_lesson"] = str(now)
                value.append(entry)
    return {
        "kind": _OCCASION_KINDS[4],
        "state": "ok" if manifests.complete and not unverified else "incomplete",
        "label": "What the steward changed since your last run because of a lesson's occasions",
        "value": value,
        **({"unverified": sorted(unverified)} if unverified else {}),
    }


def _unavailable(kinds: Iterable[str], exc: Exception) -> list[dict[str, Any]]:
    why = _one_line(f"{type(exc).__name__}: {exc}", 200)
    return [{"kind": kind, "state": "unavailable", "reason": why, "value": []} for kind in kinds]


def lesson_occasion_rows(home: Path, since: str) -> tuple[list[dict[str, Any]], dict[str, list[str]] | None]:
    """The occasion rows, and for each skill its ``misplaced`` lessons: the
    trouble happened while the agent did not have them (None when that is
    not known). A part that
    cannot be read says so and never ends the packet."""
    try:
        summary, placed = _placed_occasions(home)
        rows = occasion_rows(summary, placed)
        without: dict[str, list[str]] | None = {}
        for bucket, record, row in placed:
            skill = skill_loads.skill_of(record, bucket.scope, bucket.name)
            if skill is not None and row["state"] == "misplaced":
                without.setdefault(skill, []).append(record.id)
    except Exception as exc:  # noqa: BLE001 -- a health row never ends the packet
        rows, without = _unavailable(_OCCASION_KINDS[:4], exc), None
    try:
        rows.append(occasions_acted_on(home, since))
    except Exception as exc:  # noqa: BLE001 -- as above
        rows += _unavailable(_OCCASION_KINDS[4:], exc)
    return rows, without


#: S-248: what the two skill-load rows mean and what the overseer may do
#: about them, for its phase-B prompt (`overseer/run.py`).
SKILL_LOAD_FACTS_DOCTRINE = """\
health.yaml's catalogue_health also holds two rows about skills being loaded, read from the
transcripts by code. skill-not-loaded: skills that hold placed lessons and that no observed session
loaded in its window_days (the full 30 days, or fewer when observation began later: never claim more
than the window says). That alone is no fault: its lessons may not have been needed. Each entry's
came_up_without_it names the lessons in the skill whose trouble really happened, checked by a second
reader, while the agent did not have them. A lesson that came up without its skill and went fine, or
where nobody could tell how it went, is not named and is no reason to act. An empty list means no
such trouble was seen, and null that it is not known: in both cases leave the skill and its lessons
as they are. Never ask the user about these lessons. For each skill with lessons named there, read its
description and those lessons' triggers: for a skill self-learn wrote or has registered (owner
self-learn or registered), rewrite the description so it triggers at the moments those lessons name;
for a skill self-learn does not own (owner null), write a notice for the project that holds it when
projects.yaml lists that project, and otherwise name it in the report; and weigh whether a lesson
whose moment the skill never reaches needs another surface. Nothing moves by itself: you decide, case
by case.
Each entry also says when the skill's text was last written (text_last_written, by you or by a
person) and how many sessions loaded it since. settling: true means that write is younger than the
window, so the zero is mostly about the text it replaced: leave the description alone this run, say
in the report that it is on trial and on what day its window ends, and do not move its lessons out
on this row alone. settling: false with a write on record and no session since, for a skill with
lessons in came_up_without_it, means a rewritten description had its full trial and still did not
reach those moments: another rewrite is not the answer, so weigh the other surfaces for its lessons,
or say plainly that the skill needs something that makes a session load it.
fired-lines-skill-loads: for each always-loaded line that fired in the last 30 days, the sessions it
fired in and, for each skill loaded in at least one of them, in how many (a fired session the
observation did not cover is counted in not_observed, never as "no skill"). This is the evidence
earlier runs deferred on ("fire records showing these lines fire only in sessions that load a given
skill"): a line that fires mostly in sessions that load one skill is a candidate to move into that
skill; a line that fires in sessions loading no common skill has no skill to move to. Under Catalogue
health, name what each row shows, or that its state is not-observed."""


def skill_not_loaded(block: Any, came_up: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """S-248: skills holding placed lessons that no observed session
    loaded in the window, from the report's ``skill_loads`` block. *came_up*
    names, per skill, its lessons whose trouble happened without them: not
    being loaded is no fault without one. Says
    ``not-observed`` (and lists nothing) before any observation, and names
    a window shorter than 30 days when observation began later."""
    row: dict[str, Any] = {
        "kind": "skill-not-loaded",
        "caution": (
            "Observation reads this machine's transcripts nightly; a session on another "
            "machine is counted only once that machine's own sweep files it."
        ),
    }
    if not isinstance(block, dict) or block.get("state") != "ok":
        state = block.get("state") if isinstance(block, dict) else None
        row.update(state=state or "unavailable", value=[],
                   label="Skill loads are not observed yet: nothing is claimed")
        return row
    window = block.get("effective_window_days")
    row.update(
        state="ok",
        window_days=window,
        observation_start=block.get("observation_start"),
        label=(
            f"Skills holding placed lessons that no observed session loaded in the last {window} "
            f"day(s) (observed since {str(block.get('observation_start'))[:10]})"
        ),
        value=[
            {
                "skill": entry.get("skill"),
                "placed": entry.get("placed"),
                "owner": entry.get("owner"),
                "last_loaded": entry.get("last_loaded"),
                "text_last_written": entry.get("text_last_written"),
                "days_since_text_written": entry.get("days_since_text_written"),
                "sessions_since_text_written": entry.get("sessions_since_text_written"),
                "settling": bool(entry.get("settling")),
                "came_up_without_it": None if came_up is None else came_up.get(str(entry.get("skill")), []),
            }
            for entry in block.get("skills") or []
            if isinstance(entry, dict) and entry.get("sessions_window") == 0
        ],
    )
    return row


def fired_lines_skill_loads(
    home: Path, block: Any, events: list[dict], always_loaded: Iterable[str],
) -> dict[str, Any]:
    """S-248: for each always-loaded line that fired in the last 30 days,
    the sessions it fired in and the skills loaded in them
    (:func:`skill_loads.fire_skill_join`). A fire and a load meet on the
    session id: a ``fire`` event's ``origin`` names
    ``transcript:<session>#L<n>`` (a subagent's line names its parent
    session), and a ``skill-load`` event carries the same key."""
    row: dict[str, Any] = {
        "kind": "fired-lines-skill-loads",
        "window_days": _FIRE_WINDOW_DAYS,
        "caution": (
            "Session-level co-occurrence, not order: a skill loaded after the line fired counts. "
            "A fire's ts is when the miner filed it, normally the night after the session."
        ),
    }
    if not isinstance(block, dict) or block.get("state") != "ok":
        row.update(state=(block.get("state") if isinstance(block, dict) else None) or "unavailable",
                   value=[], label="Skill loads are not observed yet: no join is made")
        return row
    try:
        from ..worker import cache_dir

        joined = skill_loads.fire_skill_join(
            events, always_loaded, _replacement_successors(home),
            since=skill_loads.window_since(_FIRE_WINDOW_DAYS),
            observed_sessions=skill_loads.swept_sessions(cache_dir(home)),
        )
    except Exception as exc:  # noqa: BLE001 -- a health row never ends the packet
        row.update(state="unavailable", value=[], reason=f"{type(exc).__name__}: {exc}"[:200])
        return row
    row.update(
        state="ok",
        observation_start=block.get("observation_start"),
        label=(
            f"Always-loaded lines that fired in the last {_FIRE_WINDOW_DAYS} days: the sessions they "
            "fired in, and in how many of those each skill was loaded"
        ),
        value=joined["rows"],
        unjoinable_fires=joined["unjoinable_fires"],
    )
    return row


def skill_load_rows(
    home: Path, gathered: dict[str, Any], came_up: dict[str, list[str]] | None = None,
) -> list[dict[str, Any]]:
    """S-248: the two skill-load rows, from the report's ``skill_loads``
    block and the tracked telemetry plane."""
    block = gathered.get("skill_loads")
    try:
        events = telemetry.read_events(home)
        always_loaded = _always_loaded_ids(home)
    except Exception as exc:  # noqa: BLE001 -- a health row never ends the packet
        why = f"{type(exc).__name__}: {exc}"[:200]
        return [
            {"kind": "skill-not-loaded", "state": "unavailable", "reason": why, "value": []},
            {"kind": "fired-lines-skill-loads", "state": "unavailable",
             "reason": why, "value": []},
        ]
    return [
        skill_not_loaded(block, came_up),
        fired_lines_skill_loads(home, block, events, always_loaded),
    ]


def _flatten(data: Any, prefix: str = "") -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    rows: dict[str, Any] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            rows.update(_flatten(value, path))
        else:
            rows[path] = value
    return rows


def _condition_dict(item: Any) -> dict[str, Any]:
    if hasattr(item, "key"):
        return asdict(item)
    return dict(item)


def conditions_diff(
    *,
    previous_hosts: Any,
    current_hosts: Any,
    previous_config: Any,
    current_config: Any,
    current: Iterable[Any],
    baseline: str | None,
) -> dict[str, Any]:
    """Compare the committed inputs and attach relevant current effective facts.

    A process environment from a prior run cannot be reconstructed from Git;
    that limit stays explicit instead of being reported as an unchanged model.
    """
    old = _flatten(previous_config)
    new = _flatten(current_config)
    model_names = sorted(setting.name for setting in settings.REGISTRY if setting.name.startswith("models."))
    capability_names = sorted(setting.name for setting in settings.REGISTRY if setting.kind == "bool")
    relevant = set(model_names) | set(capability_names)
    effective = []
    for raw in current:
        item = _condition_dict(raw)
        key = str(item.get("key", ""))
        if key.startswith("host.") or key in relevant:
            effective.append(item)
    return {
        "kind": "conditions-diff",
        "baseline": baseline or "unavailable-first-run",
        "hosts_changed": None if baseline is None else previous_hosts != current_hosts,
        "models_changed": [name for name in model_names if old.get(name) != new.get(name)],
        "capability_flags_changed": [
            name for name in capability_names if old.get(name) != new.get(name)
        ],
        "current": effective,
        "ambient_previous_values": "unavailable; prior process environment is not committed",
    }


def _yaml_text(text: str) -> Any:
    try:
        loaded = YAML(typ="safe").load(text)
    except Exception:  # noqa: BLE001 - health facts degrade, never break a run
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _current_yaml(path: Path) -> Any:
    try:
        return _yaml_text(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return {}


def _last_completed_inputs(home: Path) -> tuple[str | None, str]:
    """Only a completed review consumes these facts. A failed report can
    publish the hand-step census, so neither that cursor nor latest-report
    identifies the inputs the overseer last reviewed."""
    from . import run

    try:
        manifests = run._committed_overseer_manifests(home)
    except gitops.GitOpsError:
        manifests = []
    completed = max(
        (row for row in manifests if row.get("status") == "complete"
         and isinstance(row.get("started"), str)),
        key=lambda row: run._iso_epoch(row["started"]) or 0, default=None,
    )
    if completed is None:
        return None, (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
    head = completed.get("start_head")
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        head = None
    return head, completed["started"]


def _historical_yaml(home: Path, commit: str | None, name: str) -> Any:
    if commit is None:
        return {}
    try:
        proc = gitops._git(home, "show", f"{commit}:{name}")
    except gitops.GitOpsError:
        return {}
    return _yaml_text(proc.stdout) if proc.returncode == 0 else {}


def _always_loaded_ids(home: Path) -> list[str]:
    """Ids of routed user-scope lessons whose destination is an always-loaded
    line, by the same test the steward's gate uses
    (:func:`self_learn.always_loaded.is_always_loaded`). A lesson routed to a reference
    shelf, a path-scoped rule, a skill or a hook loads some other way and is
    not counted."""
    ids: list[str] = []
    for bucket in discover_buckets(home):
        if bucket.scope != "user":
            continue
        directory = bucket.path / "resolved"
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, OSError, UnicodeDecodeError):
                continue
            if record.status != "routed":
                continue
            routing = record.routing or {}
            if is_always_loaded(routing.get("destination"), routing.get("variant")):
                ids.append(record.id)
    return ids


def _replacement_successors(home: Path) -> dict[str, str]:
    """``{old record id: its replacement's id}`` for every record in any
    bucket's ``resolved/`` whose ``superseded_by`` names a record id.

    That is what ``supersede`` and ``teach --supersedes`` both leave on the OLD
    record. A retirement (``covered_by:<kind>:<name>``, or the legacy
    ``canon``) names a surface, not a lesson, and is left out
    (:func:`self_learn.records.is_replacement` is the one test for the
    difference). A file that does not read back is skipped, as in
    :func:`_always_loaded_ids`."""
    successors: dict[str, str] = {}
    for bucket in discover_buckets(home):
        directory = bucket.path / "resolved"
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, OSError, UnicodeDecodeError):
                continue
            successor = record.superseded_by
            if is_replacement(successor):
                successors[record.id] = str(successor)
    return successors


def credit_replacement_chains(home: Path, fired: set[str]) -> set[str]:
    """*fired* plus every lesson downstream of a fired one in a replacement
    chain (the "fire credit" rule).

    A lesson that ``supersede`` or ``teach --supersedes`` replaced starts at zero
    fires under its new id. Without this, a rewrite that shortens a line looks
    dead the next week and invites a wrong retirement. A fire on the old id
    counts toward each lesson after it in the chain, so the live one at the end
    is credited. The walk goes forward through the old record's
    ``superseded_by`` only, never backward through ``supersedes``.

    The walk is bounded: it stops at the end of a chain, at an id with no
    record (a dangling ``superseded_by``), and on revisiting an id (a cycle or
    a self-reference). The caller applies its own time window to *fired*
    BEFORE calling, so a fire outside the window credits nothing."""
    successors = _replacement_successors(home)
    credited = set(fired)
    for record_id in fired:
        seen = {record_id}
        current = record_id
        while True:
            following = successors.get(current)
            if following is None or following in seen:
                break
            credited.add(following)
            seen.add(following)
            current = following
    return credited


def _current_condition_items(home: Path) -> list[Any]:
    items: list[Any] = list(conditions.feed(home))
    observed_at = items[0].observed_at if items else datetime.now(timezone.utc).isoformat()
    existing = {item.key for item in items}
    for setting in settings.REGISTRY:
        if not (setting.name.startswith("models.") or setting.kind == "bool"):
            continue
        if setting.name in existing:
            continue
        try:
            value, _source = settings.resolve_setting(home, setting)
            source = f"settings.resolve_setting({setting.name})"
        except Exception as exc:  # noqa: BLE001 - fact row remains visible
            value = "unavailable"
            source = f"settings.resolve_setting({setting.name}) failed: {exc}"
        items.append(conditions.Item(setting.name, value, observed_at, source))
    return items


#: S-105 (premise-check design D11, unit U7): the lookback for the
#: premise sweep's code-only refreshes, the same week the hand-step census
#: covers (:data:`report.HAND_STEP_WINDOW_DAYS`).
_REFRESH_WINDOW_DAYS = report.HAND_STEP_WINDOW_DAYS
#: At most this many refresh commits ride in the packet; the rest are counted.
_REFRESH_LIMIT = 30
_REFRESH_SUBJECT_RE = re.compile(r"^self-learn: premises refresh (lrn-[0-9a-f]{8}) (.+)$")
_PREMISE_CAUTION = (
    "A list here is empty when the sweep has not run or its cache was lost, as well as "
    "when nothing is wrong: read sweep.last_finished_at before taking an empty list as "
    "good news. Placement premises are judged by current state; a broken probe is a "
    "written probe with no reading on three sweeps in a row."
)


def _one_line(text: str, limit: int) -> str:
    one = " ".join(str(text).split())
    return one if len(one) <= limit else one[: limit - 1] + "…"


def premise_refreshes(
    home: Path | str, *, now: datetime | None = None, days: int = _REFRESH_WINDOW_DAYS,
    limit: int = _REFRESH_LIMIT, cursor: str | None = None, cursor_run: str | None = None,
    head: str | None = None,
) -> dict[str, Any]:
    """The week's ``self-learn: premises refresh`` commits: baselines the
    premise sweep re-recorded by CODE, with no model call and no decision, so
    this row is the only place a person or the overseer can review them
    (design D11). ``state`` is ``unavailable`` when git cannot be read: never
    "no refreshes"."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    out: dict[str, Any] = {"state": "ok", "window_days": days, "total": 0, "commits": []}
    walk = report.ledger_log(
        home, cursor=cursor, fallback_days=days, now=now, cursor_run=cursor_run,
        grep="^self-learn: premises refresh ", head=head,
    )
    out["label"] = walk["label"]
    if walk["state"] != "ok":
        return {**out, "state": "unavailable", "reason": walk["reason"]}
    rows: list[dict[str, Any]] = []
    for short, stamp, subject, body in walk["commits"]:
        match = _REFRESH_SUBJECT_RE.match(subject.strip())
        if match is None:
            continue
        try:
            when = datetime.fromisoformat(stamp.strip()).astimezone(timezone.utc)
        except ValueError:
            continue
        # The body's first line is the runner's fixed sentence; the rest are
        # "<premise id>: <before> -> <after>" (secret-scan clean by the
        # premise rules, scanned again here because this is a stage file).
        changes = [
            _one_line(line, 200) for line in body.strip().splitlines()[1:] if line.strip()
        ]
        hits = scan.scan("\n".join(changes))
        rows.append(
            {
                "commit": short.strip(),
                "at": when.strftime("%Y-%m-%d %H:%MZ"),
                "lesson": match.group(1),
                "premises": match.group(2).split(),
                "changes": [f"(withheld: the secret scan matched {hits[0].rule})"] if hits else changes,
            }
        )
    rows.sort(key=lambda row: row["at"], reverse=True)
    out["total"] = len(rows)
    out["commits"] = rows[: max(int(limit), 0)]
    return out


def _placement_where(bucket: Bucket, record: Record, reading: dict) -> str:
    """A measured block path when known, otherwise the current routed place."""
    if reading.get("group"):
        return str(reading["group"])
    route = record.routing or {}
    target = route.get("destination")
    if target == "claude-md":
        target = {"rules": f"rules/{route.get('rules_topic')}.md",
                  "local": "CLAUDE.local.md"}.get(route.get("variant") or "", "CLAUDE.md")
    elif target == "skill-md":
        target = "SKILL.md"
    elif target == "new-skill":
        target = f"{route.get('new_skill')}/SKILL.md"
    scope = f"project {bucket.name}" if bucket.scope == "project" else record.scope
    return f"{scope} — {target}"


def premise_facts(
    home: Path | str, *, cache_dir: Path | None = None, now: datetime | None = None,
    head: str | None = None,
) -> dict[str, Any]:
    """The overseer's phase-B facts about the premise check (design D11,
    ``02-schema.md`` §3a.10.8): how many placed lessons record no premises,
    which written probes were `unavailable` on three sweeps in a row, which
    placement premises are failing and how many could not be measured, when
    the sweep last ran, and the week's code-only refreshes.

    Reads the premise sweep's own cache and the ledger's git history; calls no
    model and writes nothing. Every part that cannot be read says so
    (``state: unavailable`` and a reason) instead of reading as zero, and with
    ``premises.enabled`` false the row says the check is off and claims
    nothing (lrn-6d21607e: an unreadable target must never read as clean)."""
    from .. import premise_sweep, premises

    home = Path(home)
    row: dict[str, Any] = {"kind": "premise-check", "caution": _PREMISE_CAUTION}
    try:
        if not premise_sweep.enabled(home):
            row.update(enabled=False, state="off",
                       value="premises.enabled is false: no sweep runs and nothing is claimed here")
            return row
        row["enabled"] = True
        cache = cache_dir if cache_dir is not None else premise_sweep.default_cache_dir(home)
        placed, unparseable = premise_sweep.routed_lessons(home)
        history = premise_sweep.read_history(cache)
        state = premise_sweep.read_state(cache)
        errors = state.get("errors")
        row["sweep"] = {
            # Never the attempt time in its place: a sweep that started and
            # never finished must not read as one that did.
            "last_finished_at": state.get("last_finished_at"),
            "last_attempt_at": state.get("last_attempt_at"),
            "last_status": state.get("last_status"),
            "problems_last_time": len(errors) if isinstance(errors, list) else 0,
        }
        row["placed_lessons"] = len(placed)
        row["unparseable_records"] = unparseable
        row["without_premises"] = sum(1 for _bucket, rec in placed if rec.premises is None)
        broken: list[dict[str, str]] = []
        failing: list[dict[str, str]] = []
        unmeasurable = 0
        for bucket, rec in placed:
            for premise in rec.premises or []:
                if premise.get("probe") is None:
                    continue
                pid = str(premise.get("id"))
                # The one shared predicate (S-113): a probe only
                # waiting for an unmounted filesystem is not broken.
                tail = premise_sweep.broken_tail(premise, history.get((rec.id, pid), []))
                if tail is not None:
                    broken.append(
                        {"lesson": rec.id, "premise": pid,
                         "reason": _staged_reason(tail[-1].get("reason"))}
                    )
            for pid in premises.PLACEMENT_PREMISE_IDS:
                rows_ = premise_sweep.placement_rows_since_route(
                    history.get((rec.id, pid), []), (rec.routing or {}).get("routed_at")
                )
                if not rows_:
                    continue
                judged = premise_sweep.judge_placement(rows_)
                if judged.verdict == premises.VERDICT_UNAVAILABLE:
                    unmeasurable += 1
                elif judged.verdict == premises.VERDICT_MOVED and judged.confirmed:
                    latest = rows_[-1]
                    since = _staged_reason(latest.get("failing_since") or judged.since)
                    if not latest.get("failing_since") or latest.get("failing_since_lower_bound"):
                        since = "at least since " + since
                    failing.append({
                        "placement": f"{rec.id}{pid}",
                        "where": _staged_reason(_placement_where(bucket, rec, latest), limit=500),
                        "failed_check": premise_sweep._PLACEMENT_CLAIMS[pid],
                        "reason": _staged_reason(premise_sweep._reading_words(latest), limit=300),
                        "since": since,
                        "last_observed": _staged_reason(latest.get("observed_at") or latest["sweep"]),
                    })
        row["broken_probes"] = broken
        row["failing_placements"] = failing
        row["unmeasurable_placements"] = unmeasurable
    except Exception as exc:  # noqa: BLE001 -- health facts degrade, never break a run
        row.update(state="unavailable", reason=_one_line(f"{type(exc).__name__}: {exc}", 200))
        return row
    row["state"] = "ok"
    cursor = report.read_census_cursor(home)
    row["refreshed_this_week"] = premise_refreshes(
        home, now=now,
        cursor=cursor["head"] if cursor else None,
        cursor_run=(cursor or {}).get("run") or None, head=head,
    )
    row["rotation"] = _rotation_facts(home, now=now)
    return row


def _rotation_facts(home: Path, *, now: datetime | None = None) -> dict[str, Any]:
    """S-114 (02 §3a.10.8): the rotation's facts -- its period
    and nightly quota, how many lessons are due, the oldest one's days past
    due, and how many a committed run reviewed in the last 30 days. `off`
    when `premises.rotation_days` is 0; `unavailable` with a reason when it
    cannot be read (never a zero)."""
    from .. import steward

    try:
        status = steward.premise_rotation_status(
            Path(home), today=(now.astimezone(timezone.utc).date() if now is not None else None),
        )
    except Exception as exc:  # noqa: BLE001 -- health facts degrade, never break a run
        return {"state": "unavailable", "reason": _one_line(f"{type(exc).__name__}: {exc}", 200)}
    if status.period <= 0:
        return {"state": "off", "value": "premises.rotation_days is 0: no lesson is re-read"}
    return {
        "state": "ok",
        "period_days": status.period,
        "per_night": status.per_night,
        "due": status.due,
        "oldest_overdue_days": status.oldest_overdue,
        "reviewed_last_30_days": status.reviewed_30d,
    }


def _staged_reason(raw: Any, *, limit: int = 100) -> str:
    """A probe's reason as staged: one short line, and withheld whole when the
    secret scan matches it (a probe's error text can echo what it read)."""
    text = _one_line(str(raw or ""), limit)
    hits = scan.scan(text)
    return f"(withheld: the secret scan matched {hits[0].rule})" if hits else text


def hand_steps_row(
    home: Path | str, *, now: datetime | None = None, head: str | None = None,
) -> dict[str, Any]:
    """The week's census of hand steps (``report.hand_steps``) as a phase-B
    fact row (S-105, lane C): every ledger change made from a person's
    or an agent's shell rather than by a job, so the overseer can name, for
    each, the gap in self-learn that made the hand step necessary."""
    cursor = report.read_census_cursor(home)
    census = report.hand_steps(
        home, now=now,
        cursor=cursor["head"] if cursor else None,
        cursor_run=(cursor or {}).get("run") or None, head=head,
    )
    return {
        "kind": "hand-steps-this-week",
        **census,
        "caution": (
            "by: none means the commit carries no By trailer, so a person or an agent ran "
            "it and the commit cannot say which. A step the user alone may take (a tier C "
            "switch, an answer they typed) is by design."
        ),
    }


def stranded_lessons_row(home: Path | str) -> dict[str, Any]:
    """S-115: the stranded-lesson census as a phase-B fact row --
    every queued lesson the steward will never select (not an input, not
    held by the overseer, not in an unfinished run), each with the committed
    row that makes it terminal. Measured now, from the ledger; a census that
    cannot be taken says so (``state: unavailable``) instead of reading as
    an empty list."""
    from .. import steward

    row: dict[str, Any] = {
        "kind": "stranded-lessons",
        "caution": (
            "A stranded lesson is a defect in the steward's selection code or a state it "
            "never meant to leave, not a judgment on the lesson: name each in the report "
            "for the people who maintain self-learn, and decide the lesson yourself only "
            "if it needs a decision now."
        ),
    }
    try:
        rows = steward.stranded_lessons(Path(home))
    except Exception as exc:  # noqa: BLE001 -- health facts degrade, never break a run
        row.update(state="unavailable", reason=_one_line(f"{type(exc).__name__}: {exc}", 200))
        return row
    row["state"] = "ok"
    row["count"] = len(rows)
    row["lessons"] = [
        {"record": item.record, "bucket": item.bucket, "reason": _one_line(item.reason, 200)}
        for item in rows
    ]
    return row


def uncommitted_host_removals_row(home: Path | str) -> dict[str, Any]:
    """Plain-mode projects where a lesson removal left a tracked file changed
    and nobody has committed it (cures lane CU-6, decision 7): every not-done
    ``code`` notice whose condition git still answers "holds". Asked here, in
    the run, so the overseer's report names it weekly even if no session
    opens in that project. The notice's own words carry the commit command."""
    found = project_notices.uncommitted_removals(home)
    return {
        "kind": "uncommitted-host-removals",
        **found,
        "caution": (
            "Self-learn never commits in a plain-mode project. The next agent working in the "
            "project commits the file (the notice shows it the exact git commit line); an item with "
            "mixed true held other changes first, so the agent reviews the diff before committing. items "
            "are removals still uncommitted; unknown are notices git could not answer (say "
            "so, they may be waiting); state unavailable means the notices could not be "
            "read, so say that and list nothing. Only state ok with both lists empty means "
            "nothing is waiting."
        ),
    }


def gather(home: Path | str) -> list[dict[str, Any]]:
    """Read and render the bounded catalogue-health packet."""
    resolved = Path(home)
    gathered = report.gather(resolved)
    current = _current_condition_items(resolved)
    baseline, last_review = _last_completed_inputs(resolved)
    condition_row = conditions_diff(
        previous_hosts=_historical_yaml(resolved, baseline, "hosts.yaml"),
        current_hosts=_current_yaml(resolved / "hosts.yaml"),
        previous_config=_historical_yaml(resolved, baseline, "config.yaml"),
        current_config=_current_yaml(resolved / "config.yaml"),
        current=current,
        baseline=baseline,
    )
    occasions, came_up = lesson_occasion_rows(resolved, last_review)
    # HEAD is read once and both census walks end there, so a commit landing
    # between them is listed by the next run, never skipped by both.
    census_head = report.ledger_head(resolved)
    return [
        {"kind": "open-followups", "value": gathered.get("open_followups", "unavailable")},
        context_budget_crowding(gathered),
        reference_read_verdict(gathered),
        surface_reach(gathered),
        recurrence_suspects(gathered),
        *occasions,
        # S-248: skills no session loads, and the skills loaded where lines fire.
        *skill_load_rows(resolved, gathered, came_up),
        user_always_loaded_budget(resolved, last_review),
        user_instruction_changes(resolved),
        condition_row,
        # S-105: the premise check's facts (design D11) and the week's
        # census of hand steps (hand-maintenance cures, lane C).
        premise_facts(resolved, head=census_head),
        hand_steps_row(resolved, head=census_head),
        # S-115: queued lessons the steward will never select.
        stranded_lessons_row(resolved),
        # S-118: plain-mode removals nobody has committed yet.
        uncommitted_host_removals_row(resolved),
        {
            "kind": "consolidation-policy",
            "value": (
                "File a kind: maintenance case. Its first sheet notes every source: "
                "consolidation proposed, successor case <id>. Only a later run's successor "
                "case may reroute and retire the sources."
            ),
        },
    ]
