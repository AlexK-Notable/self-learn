"""conditions.py — the conditions feed (U9; plan-steward §4.4; interface
§4; `02-schema.md` §3a.5).

A block of facts about the world *as of this run*, assembled by code and
handed to the steward's packet (:func:`steward_prompt.assemble`) and,
later, the overseer's own re-observation diff. Every item is
``Item(key, value, observed_at, source)``; :func:`feed` is the ONE
importable entry point (interface R-11) — the overseer's conditions diff
calls this exact name to re-observe the keys a case cited. Read-only:
this module never writes the ledger and takes no lock.

**Fail-closed visibility (build-u9.md).** Every source that cannot be
read yields its item(s) with ``value == "unavailable"`` and a ``source``
naming what was tried. A key is NEVER silently absent because its source
failed to read; :func:`feed` itself never raises.

**Ruling — no bare ``repo.head`` (build-u9.md, overriding `02-schema.md`
§3a.5 and interface-draft-steward-2026-09-13.md §4.2, both of which list
``ledger.head``, ``repo.head`` verbatim).** This module emits
``host.<path>.head`` once per REGISTERED host (:func:`hosts.load_hosts` —
the skills root plus every project) whose path is actually a git
repository (:func:`gitops.toplevel` returns non-``None`` for it). A host
that is not a git repo (a plain-mode host, by `hosts.py`'s own "a plain
host is never a git repo self-learn manages" contract, or any registered
path that never became one) gets no ``.head`` item at all — that is a
design absence, not a read failure, so it is never reported
``"unavailable"``. ``host.<path>.mode`` is always emitted for every
registered host, git or not. When ``hosts.yaml`` itself cannot be
parsed, the per-path keys cannot be formed at all (the paths are exactly
what failed to read) — this module falls back to the literal keys
``host.*.mode`` / ``host.*.head`` with value ``"unavailable"``, source
naming the parse failure, so "host." items are still present, never
silently absent.

**``declared.<key>`` derivation (this module's own reading — the
interface draft's §3.3 says user-model container E entries carry a
``cond:`` field; the shipped `user_model.py` (U2, already merged) has no
such field, grepped clean).** The seed document
(``misc/audit-2026-09-02/steward-design/user-model-seed-2026-09-12.md``)
resolves this: container E entries spell the feed key straight into
their own ``title`` — e.g. ``declared.host.self-learn.claude-md: local``,
``declared.config-outer-repo-has-no-remote``. This module reads each
entry's ``title``, splits it on the first ``": "`` into key/value (a
title with no ``": "`` is a boolean-shaped declaration, value
``"true"``), and strips one leading ``"declared."`` before re-adding it,
so a future entry whose author omits the prefix in `title` still lands
on the same key shape.

**``steward.*`` / ``overseer.*`` run records.**
``steward.last_run_at`` / ``.last_run_outcome`` read the newest COMPLETED
committed run record (``cases/runs/<run_id>.json`` at HEAD, via
:func:`steward.committed_manifests`) — its ``completed_at`` and
``outcome``; ``.cases_since_overseer`` is :func:`steward.cases_since_overseer`.
Until 2026-09-22 these read a cache projection whose keys never carried
those names, so all three were "unavailable" on every real run. No
completed run yet → ``"unavailable"`` for the first two, never a missing
key; the count is real from the first case.

O-3 adds top-level ``last_run_at`` / ``last_examined_at`` to
``<ledger>/overseer/coverage.yaml``. The feed reads those two persisted
facts directly; it does not derive a run time from stratum timestamps.
Either missing field yields ``"unavailable"`` independently.

**``status.*`` — no `cli.py` extraction (this unit's own resolution of
the build brief's conditional "if those are inline in `cli.py`,
extract...").** The four values already live behind importable,
side-effect-free module functions this module calls directly:
:func:`worker.fast_status` (``total_pending``, ``unanalyzed_total``) and
:func:`intents.classify_status` (``.probe``, ``len(.stopped)``) — the
same "intents probe" `cli._cmd_status_fast` itself calls. Nothing in
`cli.py` was inline here to extract, so `cli.py` is untouched by this
unit and the brief's parity test (#7, "only if you extracted it") does
not apply — see this unit's report."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import gitops
from . import hosts as hosts_mod
from . import intents
from . import report as report_mod
from . import settings
from . import user_model
from .primitives import chrono, names

__all__ = [
    "Item",
    "RunLessons",
    "SLICE_ROUTED_LIVE",
    "SLICE_SURFACE_REACH",
    "feed",
    "run_lessons",
    "slice_routed_live",
    "slice_surface_reach",
    "steward_feed",
    "steward_keeps",
]


@dataclass(frozen=True)
class Item:
    key: str
    value: Any
    observed_at: str
    source: str


_REPORT_KEYS = (
    "buckets",
    "destinations",
    "routed_live",
    "open_followups",
    "recurrence_suspects",
    "deferred",
    "reference_shelf",
    # S-248: per skill holding placed lessons, the sessions that loaded it
    # (the steward weighs a skill destination with it, as it does a shelf).
    "skill_loads",
    "context_budget",
    "surface_reach",
)

_MODEL_SETTINGS = (
    "models.worker",
    "models.miner",
    "models.analyst",
    "models.steward",
    "models.overseer",
)

_STEWARD_RUN_KEYS = ("last_run_at", "last_run_outcome", "cases_since_overseer")


#: Row fields of `report.gather` that carry lesson BODY text, per report
#: key. `02-schema.md` §3a.5 withholds lesson bodies from the feed (they
#: arrive through the brief, §3a.8). S-135 (the humane UI, lane 0) gave
#: `routed_live` and `recurrence_suspects` rows a `title` -- the first
#: line of the lesson's Trigger/Fact section (`ledger_ops.record_title`)
#: -- for the UI's pages; the feed drops it and keeps the row's ids,
#: places and counts. A missing generated title can expose the same text
#: through the UI’s display_title fallback. A `deferred` row's place and
#: title fields are for the pages only: the feed keeps the row it always had.
_BODY_FIELDS: dict[str, tuple[str, ...]] = {
    "routed_live": ("title", "display_title"),
    "recurrence_suspects": ("title", "display_title"),
    "deferred": ("scope", "display_title", "title_revision", "title_origin"),
}


def _withhold_bodies(key: str, value: Any) -> Any:
    """*value* with :data:`_BODY_FIELDS`'s fields removed from each row;
    a value that is not a list of rows (``"unavailable"``) passes."""
    fields = _BODY_FIELDS.get(key)
    if not fields or not isinstance(value, list):
        return value
    return [
        {k: v for k, v in row.items() if k not in fields} if isinstance(row, dict) else row
        for row in value
    ]


def _report_items(home: Path, observed_at: str) -> list[Item]:
    source = "report.gather(home)"
    try:
        facts = report_mod.gather(home)
    except Exception as exc:  # noqa: BLE001 — fail-closed, never propagate
        return [
            Item(f"report.{k}", "unavailable", observed_at, f"{source} failed: {exc}")
            for k in _REPORT_KEYS
        ]
    return [
        Item(f"report.{k}", _withhold_bodies(k, facts.get(k, "unavailable")), observed_at, source)
        for k in _REPORT_KEYS
    ]


def _status_items(home: Path, observed_at: str) -> list[Item]:
    """N1: `worker.fast_status` and `intents.classify_status` are two
    independent producers feeding four keys between them; each gets its
    OWN try/except so one producer's failure never blanks the other's
    two keys, and a key's `source` names only the producer that actually
    made it."""
    from . import worker  # deferred: same-family reuse convention

    try:
        fast = worker.fast_status(home)
        fast_source = "worker.fast_status(home)"
        total_pending = fast.get("total_pending", "unavailable")
        unanalyzed_total = fast.get("unanalyzed_total", "unavailable")
    except Exception as exc:  # noqa: BLE001 — fail-closed
        fast_source = f"worker.fast_status(home) failed: {exc}"
        total_pending = "unavailable"
        unanalyzed_total = "unavailable"

    try:
        cls = intents.classify_status(home)
        cls_source = "intents.classify_status(home)"
        intents_probe = cls.probe
        intents_stopped_count = len(cls.stopped)
    except Exception as exc:  # noqa: BLE001 — fail-closed
        cls_source = f"intents.classify_status(home) failed: {exc}"
        intents_probe = "unavailable"
        intents_stopped_count = "unavailable"

    return [
        Item("status.total_pending", total_pending, observed_at, fast_source),
        Item("status.unanalyzed_total", unanalyzed_total, observed_at, fast_source),
        Item("status.intents_probe", intents_probe, observed_at, cls_source),
        Item(
            "status.intents_stopped_count",
            intents_stopped_count,
            observed_at,
            cls_source,
        ),
    ]


def _host_items(home: Path, observed_at: str) -> list[Item]:
    try:
        parsed = hosts_mod.load_hosts(home)
    except hosts_mod.HostsError as exc:
        source = f"hosts.load_hosts(home) failed: {exc}"
        return [
            Item("host.*.mode", "unavailable", observed_at, source),
            Item("host.*.head", "unavailable", observed_at, source),
        ]

    entries: list[tuple[str, str]] = []  # (resolved path str, mode)
    if parsed.skills_root is not None:
        entries.append((str(parsed.skills_root.resolve()), parsed.skills_root_mode))
    for p in parsed.projects:
        resolved = str(p.resolve())
        mode = parsed.project_modes.get(names.registration_key(resolved), "git")
        entries.append((resolved, mode))
    # One row per host, even when the same path is registered as the skills
    # root AND as a project (the live ledger's shape): the first registration
    # wins, as `hosts.load_hosts` itself resolves that path.
    seen: set[str] = set()
    entries = [
        entry for entry in entries
        if not (entry[0] in seen or seen.add(entry[0]))  # type: ignore[func-returns-value]
    ]

    items: list[Item] = []
    for path_str, mode in entries:
        items.append(
            Item(f"host.{path_str}.mode", mode, observed_at, "hosts.load_hosts(home)")
        )
        try:
            top = gitops.toplevel(Path(path_str))
        except Exception:  # noqa: BLE001 — treat as "cannot determine"
            top = None
        if top is None:
            continue  # not a git repo (or unresolvable) — design absence, not a failure
        try:
            head = gitops.head_sha(Path(path_str))
            items.append(
                Item(
                    f"host.{path_str}.head",
                    head,
                    observed_at,
                    f"gitops.head_sha({path_str})",
                )
            )
        except Exception as exc:  # noqa: BLE001
            items.append(
                Item(
                    f"host.{path_str}.head",
                    "unavailable",
                    observed_at,
                    f"gitops.head_sha({path_str}) failed: {exc}",
                )
            )
    return items


def _settings_items(home: Path, observed_at: str) -> list[Item]:
    names = list(_MODEL_SETTINGS) + [
        s.name for s in settings.REGISTRY if s.name.startswith("sdk.max_turns.")
    ]
    items: list[Item] = []
    for name in names:
        try:
            setting = settings.by_name(name)
            value, _source_label = settings.resolve_setting(home, setting)
            items.append(
                Item(name, value, observed_at, f"settings.resolve_setting({name})")
            )
        except Exception as exc:  # noqa: BLE001
            items.append(
                Item(
                    name,
                    "unavailable",
                    observed_at,
                    f"settings.resolve_setting({name}) failed: {exc}",
                )
            )
    return items


def _output_style_item(observed_at: str) -> Item:
    from .selfcheck import claude_runtime_dir  # deferred: same-family reuse

    key = "surface.output-style.active"
    claude_dir = claude_runtime_dir()
    settings_path = claude_dir / "settings.json"
    source = f"{settings_path}:outputStyle"
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Item(key, "unavailable", observed_at, source)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return Item(key, "unavailable", observed_at, f"{source} failed: {exc}")
    if not isinstance(data, dict):
        return Item(key, "unavailable", observed_at, f"{source}: not a JSON object")
    value = data.get("outputStyle")
    if value is None:
        return Item(key, "unavailable", observed_at, f"{source}: key absent")
    return Item(key, value, observed_at, source)


def _declared_items(home: Path, observed_at: str) -> list[Item]:
    source = "user_model.show(home)[containers][E]"
    try:
        containers = user_model.show(home)["containers"]
    except Exception as exc:  # noqa: BLE001
        return [Item("declared.*", "unavailable", observed_at, f"{source} failed: {exc}")]
    items: list[Item] = []
    for entry in (e for e in containers.get("E", []) if e.get("status") != "LAPSED"):
        title = (entry.get("title") or "").strip()
        if not title:
            continue
        key_part, sep, value_part = title.partition(": ")
        key_part = key_part.strip()
        if key_part.startswith("declared."):
            key_part = key_part[len("declared.") :]
        key = f"declared.{key_part}" if key_part else "declared.<unnamed>"
        value = value_part.strip() if sep else "true"
        items.append(Item(key, value, observed_at, source))
    return items


def _steward_run_items(home: Path, observed_at: str) -> list[Item]:
    """The steward's own last run, from the COMMITTED run records
    (`cases/runs/<run_id>.json` at HEAD, the same source the runner and the
    scheduler read) -- not the cache projection, whose keys never carried
    these three names, so every steward row read "unavailable" through
    the first real runs (2026-09-21). `last_run_at` / `last_run_outcome`
    are the newest COMPLETED run's `completed_at` and `outcome` (the
    definition the brief's containment line already uses);
    `cases_since_overseer` is the count the status view prints."""
    source = "cases/runs/<run_id>.json at HEAD (newest complete run)"
    try:
        from . import steward  # deferred: steward imports the prompt, which imports this

        manifests = [
            row for row in steward.committed_manifests(home)
            if row.get("status") == "complete" and row.get("completed_at")
        ]
        since = steward.cases_since_overseer(home)
    except Exception as exc:  # noqa: BLE001 — fail-closed, never propagate
        failed = f"{source} failed: {exc}"
        return [Item(f"steward.{k}", "unavailable", observed_at, failed) for k in _STEWARD_RUN_KEYS]
    if not manifests:
        return [
            Item("steward.last_run_at", "unavailable", observed_at, source),
            Item("steward.last_run_outcome", "unavailable", observed_at, source),
            Item("steward.cases_since_overseer", since, observed_at, "steward.cases_since_overseer(home)"),
        ]
    newest = max(manifests, key=lambda row: str(row.get("completed_at")))
    run_source = f"cases/runs/{newest.get('run_id')}.json at HEAD"
    return [
        Item("steward.last_run_at", str(newest.get("completed_at")), observed_at, run_source),
        Item("steward.last_run_outcome", newest.get("outcome") or newest.get("status") or "unavailable",
             observed_at, run_source),
        Item("steward.cases_since_overseer", since, observed_at, "steward.cases_since_overseer(home)"),
    ]


def _overseer_run_items(home: Path, observed_at: str) -> list[Item]:
    path = home / "overseer" / "coverage.yaml"
    source = str(path)
    if not path.is_file():
        return [
            Item("overseer.last_run_at", "unavailable", observed_at, source),
            Item("overseer.last_examined_at", "unavailable", observed_at, source),
        ]
    try:
        from ruamel.yaml import YAML, YAMLError

        yaml = YAML(typ="safe")
        data = yaml.load(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        fail_source = f"{source} failed: {exc}"
        return [
            Item("overseer.last_run_at", "unavailable", observed_at, fail_source),
            Item("overseer.last_examined_at", "unavailable", observed_at, fail_source),
        ]
    if not isinstance(data, dict):
        data = {}
    return [
        Item("overseer.last_run_at", data.get("last_run_at") or "unavailable", observed_at, source),
        Item("overseer.last_examined_at", data.get("last_examined_at") or "unavailable", observed_at, source),
    ]


def _ledger_head_item(home: Path, observed_at: str) -> Item:
    try:
        sha = gitops.head_sha(home)
        return Item("ledger.head", sha, observed_at, "gitops.head_sha(home)")
    except Exception as exc:  # noqa: BLE001
        return Item(
            "ledger.head", "unavailable", observed_at, f"gitops.head_sha(home) failed: {exc}"
        )


def feed(home: Path | str, cache_dir: Path | str | None = None) -> list[Item]:
    """Interface §4 / R-11: THE importable conditions feed. Never raises
    (every source group is its own try/except, fail-closed to
    ``"unavailable"``, N2 -- this now includes the ``cache_dir`` fallback
    and the output-style read, not only the nine source-group helpers);
    never mutates the ledger; takes no lock. One ``observed_at``
    timestamp is computed once and shared by every item — the whole feed
    is one snapshot "as of this run" (plan §4.4)."""
    home = Path(home)
    # `cache_dir` is accepted for the callers that pass it and no longer
    # read: since 2026-09-22 the steward rows come from the committed run
    # records (`_steward_run_items`), not the cache projection.
    del cache_dir
    observed_at = chrono.now_iso()

    items: list[Item] = []
    items.extend(_report_items(home, observed_at))
    items.extend(_status_items(home, observed_at))
    items.extend(_host_items(home, observed_at))
    items.extend(_settings_items(home, observed_at))
    try:
        items.append(_output_style_item(observed_at))
    except Exception as exc:  # noqa: BLE001 — fail-closed; feed() never raises
        items.append(
            Item(
                "surface.output-style.active",
                "unavailable",
                observed_at,
                f"_output_style_item failed: {exc}",
            )
        )
    items.extend(_declared_items(home, observed_at))
    items.extend(_steward_run_items(home, observed_at))
    items.extend(_overseer_run_items(home, observed_at))
    items.append(_ledger_head_item(home, observed_at))
    return items


# ------------------------------------------------ the steward's cut (2026-09-26)
#
# The user, 2026-09-26 17:46 PDT, of the steward's conditions block: "cut it
# down and let me know what we're left with." The rows cut and the two slices
# below are the orchestrator's choices (build spec, Part A), grounded in the
# 2026-09-20 forensic count of which rows 26 real cases cited. `feed` above is
# NOT cut: the overseer reads it whole (`overseer/run.py`, `health.yaml`) and
# filtered to `host.*` and the model/capability settings (`overseer/health.py`,
# its conditions diff), and both need rows the steward no longer sees.

#: Report sections no case ever cited, quoted or opened.
_STEWARD_UNUSED_REPORT_KEYS = frozenset(
    {"report.destinations", "report.open_followups", "report.recurrence_suspects"}
)

#: Row families no case ever cited: every other role's model and turn limit,
#: the status counters, the steward's own last run (the containment block
#: already says when it was), and the overseer's run dates.
_STEWARD_UNUSED_PREFIXES = ("status.", "sdk.max_turns.", "steward.", "overseer.")

#: The one-line rule stated at the top of each sliced section, so the model
#: knows it is reading a slice and not the whole machine.
SLICE_ROUTED_LIVE = "sliced: records in the buckets of this run's lessons, and records they name"
SLICE_SURFACE_REACH = (
    "sliced: rows for the scopes this run's lessons can route to (their own bucket, "
    "an ancestor project, the user scope), and records they name; the counts are "
    "the whole machine's"
)

_RECORD_ID_IN_TEXT = re.compile(r"lrn-[0-9a-f]{8}")


def steward_keeps(key: str) -> bool:
    """Whether a feed row reaches the steward's brief."""
    if key in _STEWARD_UNUSED_REPORT_KEYS:
        return False
    if key.startswith(_STEWARD_UNUSED_PREFIXES):
        return False
    if key.startswith("host.") and key.endswith(".head"):
        return False  # no case cited a host's commit; the ledger's own is `ledger.head`
    if key.startswith("models.") and key != "models.steward":
        return False
    return True


def bucket_key(scope: str, name: str) -> str:
    """A bucket's identity, `(scope, name)`, in the one spelling
    `report.surface_reach` rows already carry: its path under the ledger
    (`user`, `skills/<name>`, `projects/<slug>`). Never the name alone: a
    skill and a project bucket can share one."""
    if scope == "user":
        return "user"
    return f"{'skills' if scope == 'skill' else 'projects'}/{name}"


@dataclass(frozen=True)
class RunLessons:
    """What one run's selected lessons reach, computed once per run.

    ``own_buckets``: the buckets the lessons live in. ``reach_buckets``: those,
    every project bucket whose host is an ancestor of a lesson's project host,
    and the user bucket -- where a lesson can route. ``named``: every record id
    a lesson's proposal or record names (supersedes, superseded_by,
    contradicts, a merge cluster, a ``covered_by`` or match target: any
    ``lrn-`` id in the proposal). ``bucket_of``: record id -> bucket key for
    every record in the ledger."""

    own_buckets: frozenset[str] = frozenset()
    reach_buckets: frozenset[str] = frozenset()
    named: frozenset[str] = frozenset()
    bucket_of: Mapping[str, str] = field(default_factory=dict)


def run_lessons(home: Path | str, lessons: Iterable[tuple[str, Any]]) -> RunLessons:
    """Resolve ``lessons`` -- ``(record id, proposal)`` pairs, every lesson
    of the run -- against the ledger. Reads only; may raise (the caller,
    :func:`steward_feed`, fails open to the unsliced sections)."""
    from .ledger import discover_buckets  # deferred: same-family reuse convention
    from .ledger_ops import bucket_project_path
    from .records import Record

    home = Path(home)
    bucket_of: dict[str, str] = {}
    path_of: dict[str, Path] = {}
    project_paths: dict[str, Path] = {}
    for bucket in discover_buckets(home):
        key = bucket_key(bucket.scope, bucket.name)
        if bucket.scope == "project":
            recorded = bucket_project_path(bucket.path)
            if recorded is not None:
                project_paths[key] = recorded
        for sub in ("pending", "resolved"):
            directory = bucket.path / sub
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("lrn-*.md")):
                bucket_of.setdefault(path.stem, key)
                path_of.setdefault(path.stem, path)

    own: set[str] = set()
    named: set[str] = set()
    for record_id, proposal in lessons:
        key = bucket_of.get(record_id)
        if key is not None:
            own.add(key)
        named.update(
            _RECORD_ID_IN_TEXT.findall(json.dumps(proposal, sort_keys=True, default=str))
        )
        path = path_of.get(record_id)
        if path is not None:
            record = Record.from_path(path)
            named.update(_RECORD_ID_IN_TEXT.findall(record.body))
            links = [record.supersedes, record.superseded_by, *record.contradicts]
            named.update(_RECORD_ID_IN_TEXT.findall(" ".join(str(v) for v in links if v)))
    named -= {record_id for record_id, _ in lessons}

    reach = set(own) | {"user"}
    for key in own:
        lesson_host = project_paths.get(key)
        if lesson_host is None:
            continue
        for other, host in project_paths.items():
            if lesson_host == host or lesson_host.is_relative_to(host):
                reach.add(other)
    return RunLessons(
        own_buckets=frozenset(own),
        reach_buckets=frozenset(reach),
        named=frozenset(named),
        bucket_of=bucket_of,
    )


def slice_routed_live(
    rows: Any, *, buckets: Iterable[str], named: Iterable[str], bucket_of: Mapping[str, str],
) -> Any:
    """`report.routed_live` cut to the rows whose record lives in one of
    ``buckets`` (by `(scope, name)`, through ``bucket_of`` -- the row's own
    ``bucket`` field is the NAME only) or is ``named``. Rows are kept whole
    and in order; a value that is not a list (``"unavailable"``) passes."""
    if not isinstance(rows, list):
        return rows
    keep_buckets, keep_named = set(buckets), set(named)
    return [
        row for row in rows
        if isinstance(row, dict)
        and (bucket_of.get(str(row.get("id"))) in keep_buckets or row.get("id") in keep_named)
    ]


def slice_surface_reach(value: Any, *, buckets: Iterable[str], named: Iterable[str]) -> Any:
    """`report.surface_reach` with its ``rows`` cut to ``buckets`` (each row
    carries its bucket key) and ``named`` records. The machine-wide counts
    and every kept row's prose ``detail`` are unchanged."""
    if not isinstance(value, dict) or not isinstance(value.get("rows"), list):
        return value
    keep_buckets, keep_named = set(buckets), set(named)
    out = dict(value)
    out["rows"] = [
        row for row in value["rows"]
        if isinstance(row, dict)
        and (row.get("bucket") in keep_buckets or row.get("record_id") in keep_named)
    ]
    return out


FULL_TABLES = "conditions-full.md"
_TABLE_KEYS = {"report.routed_live", "report.surface_reach", "report.context_budget"}


def _budget_exceptions(value: dict) -> dict:
    """Keep aggregates, unusually long descriptions and crowded scopes."""
    view = deepcopy(value)
    for row in view.get("budget", {}).get("surfaces", []):
        if row.get("surface") == "skill-descriptions" and isinstance(row.get("skills"), list):
            row["skills_over_soft_max"] = [s for s in row.pop("skills") if s.get("over_soft_max")]
    cofire = view.get("conditional", {}).get("rules_cofire")
    if isinstance(cofire, dict) and isinstance(cofire.get("scopes"), list):
        cofire["crowded_scopes"] = [
            {k: v for k, v in scope.items() if k not in ("topics", "unpathed", "pairs")}
            for scope in cofire.pop("scopes") if scope.get("crowded")
        ]
    return view


def _summarise(items: list[Item], keep: set[str]) -> list[Item]:
    # A broken or unmeasurable placement matters in both lists, even if
    # it is outside the buckets in which tonight's lessons were filed.
    for item in items:
        if item.key == "report.surface_reach" and isinstance(item.value, dict):
            keep.update(row["record_id"] for row in item.value.get("rows", [])
                        if row.get("state") != "reachable" and row.get("record_id"))
    out = []
    for item in items:
        value = item.value
        if item.key == "report.routed_live" and isinstance(value, list):
            value = {"total": len(value), "rows": [r for r in value if r.get("id") in keep]}
        elif item.key == "report.surface_reach" and isinstance(value, dict):
            value = slice_surface_reach(value, buckets=(), named=keep)
        elif item.key == "report.context_budget" and isinstance(value, dict):
            value = _budget_exceptions(value)
        else:
            out.append(item)
            continue
        rule = ("only overlong descriptions and crowded scopes listed"
                if item.key == "report.context_budget" else
                "rows for this run, linked lessons and placements with reach other than reachable")
        source = f"{item.source}. Machine totals, {rule}. Read {FULL_TABLES} in your working directory for all rows."
        out.append(Item(item.key, value, item.observed_at, source))
    return out


def steward_feed(
    home: Path | str,
    lessons: Iterable[tuple[str, Any]],
    cache_dir: Path | str | None = None,
    *, full_tables: list[Item] | None = None,
) -> list[Item]:
    """The steward's conditions: :func:`feed`, less the rows no case used
    (:func:`steward_keeps`), with `report.routed_live` and
    `report.surface_reach` sliced to ``lessons`` -- EVERY lesson of the run,
    not one packet's, so the block is identical for all of a run's packets.
    The runner passes a full_tables sink for the three complete tables and
    receives counts and exceptions. Without a place to save the tables,
    standalone previews still receive the September slices.
    Never raises, like :func:`feed`: when the slice cannot be computed the two
    sections go whole, and their ``source`` says why."""
    lessons = list(lessons)
    items = [item for item in feed(home, cache_dir) if steward_keeps(item.key)]
    try:
        reach = run_lessons(home, lessons)
        if full_tables is not None:
            full_tables.extend(item for item in items if item.key in _TABLE_KEYS)
            return _summarise(items, {rid for rid, _ in lessons} | set(reach.named))
    except Exception as exc:  # noqa: BLE001 -- fail open to the whole section, visibly
        whole = f"not sliced, sent whole: the run's lessons could not be resolved ({exc})"
        return [
            Item(item.key, item.value, item.observed_at, f"{item.source}; {whole}")
            if item.key in _TABLE_KEYS else item
            for item in items
        ]
    out: list[Item] = []
    for item in items:
        if item.key == "report.routed_live":
            value = slice_routed_live(
                item.value, buckets=reach.own_buckets, named=reach.named,
                bucket_of=reach.bucket_of,
            )
            item = Item(item.key, value, item.observed_at, f"{item.source}; {SLICE_ROUTED_LIVE}")
        elif item.key == "report.surface_reach":
            value = slice_surface_reach(item.value, buckets=reach.reach_buckets, named=reach.named)
            item = Item(item.key, value, item.observed_at, f"{item.source}; {SLICE_SURFACE_REACH}")
        out.append(item)
    return out
