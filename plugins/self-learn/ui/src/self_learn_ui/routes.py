"""routes.py — Front/Bucket/Detail/report routes + the action-bar
arm/disarm/confirm machine (task U3, 09 §2/§3, 10 §1/§3 U3 row).

ALL reads funnel through :mod:`self_learn_ui.ledger` (U2) — this module
never opens a ledger file or shells the CLI directly. ALL verb execution
funnels through the :class:`self_learn_ui.runner.VerbRunner` seam — this
module never spawns a subprocess directly (that's U4's job; here it is
always `request.app.state.runner`, a `FakeRunner` in tests).

Arm-then-confirm is server-rendered, not a client-side JS state machine
(09 §1): ``POST .../action/arm`` renders the armed action-bar fragment
(verb + id + destination + note-presence — never executes anything);
``POST .../action/disarm`` renders it back to normal; ``POST
.../action/confirm`` re-submits the SAME fields and actually runs the
verb. This keeps every interaction round-trip testable with a single
httpx POST + an argv assertion against the fake runner — no browser
needed for T-A (09 §7 / 10 §2 T-A).
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Hashable
from dataclasses import dataclass, replace as dataclass_replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, BackgroundTasks, Form, Request
from markupsafe import escape as markupsafe_escape
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from self_learn.hosts import HOST_MODES, effective_default_mode, is_repo_root
from self_learn.verbs import GITOPS_DIRTY_MARKER, NO_PROPOSAL_MARKER

from . import health, ledger, models, pane, place_names, proposals, readcache, rendering, runner, settings_view
from .keymap import keymap_as_dicts, keymap_json
from .prefetch import DetailPrefetchCache
from .sse import envelope_applying, envelope_banner, envelope_bulk_progress, event_stream

router = APIRouter()

#: 09 §11 Y-9: never a raw id as a row's leading text. Sentinel notices
#: rendered via a query-string flag — deliberately NOT a session/cookie
#: mechanism (09 §3: "no state that isn't a file", and a flash banner is
#: emphemeral UI chrome, not ledger state).
#: U-grad-ui §2.1 (code-gate MINOR 5): this constant has NO emitter as of
#: this unit — `detail_page`'s GET used to redirect here (P1-9c) and now
#: renders the resolved view directly instead. Deliberately NOT deleted,
#: nor is `bucket.html`'s `notice == "resolved-elsewhere"` banner branch:
#: a stale bookmark/tab can still carry `?notice=resolved-elsewhere` from
#: before this unit shipped, and that link must keep resolving to a
#: banner, not a 500/blank param. Retained ONLY for externally-carried
#: URLs — never re-wire a NEW emitter to it without re-reading why the
#: old one was removed.
NOTICE_RESOLVED_ELSEWHERE = "resolved-elsewhere"
NOTICE_BUCKET_CLEAR = "bucket-clear"
NOTICE_NOT_FOUND = "not-found"

_VERB_LABELS = {
    "route": "Approve",
    "reject": "Deny",
    "defer": "Defer",
    "retire": "Retire",
    "rehome": "Move",
    "confirm-recurrence": "Confirm recurrence",
    "link-contradicts": "Link contradiction",
    "followup-done": "Mark follow-up done",
    # U-verbs S-54 §4.9 (Phase 2, G10 + POST-surface parity): the four
    # G10 verbs, this unit's Phase-1 additions, and its Phase-2
    # additions — every one of `UI_PARITY_VERBS` below.
    "dismiss-suspect": "Dismiss suspect",
    "rescope": "Change scope",
    "supersede": "Supersede",
    "confirm-held": "Still holding",
    "reroute": "Re-route",
    "reopen": "Reopen",
    "undefer": "Un-defer",
    "note": "Add note",
    "followup-add": "Add follow-up",
    "reclassify": "Reclassify",
}

#: Verbs the HUMAN action-bar routes accept. `rehome` is deliberately
#: absent (09 §11 Y-18 decision 3: no human-side re-home key or control
#: in M1 — agent proposal + the CLI verb are the two hands); its label
#: above serves the proposal bar only.
_KNOWN_VERBS = frozenset(_VERB_LABELS) - {"rehome"}

#: U-verbs S-54 §4.9 / UIP1 (normative, asserted as a literal by the UI
#: test): the record-mutating verb set the UI action bar is exhaustively
#: proved to know about — NEVER derived from a positional-name
#: heuristic (r2's form: `grep -c 'add_argument("id"'` swept in
#: `proposal validate` and `host commit-drift`, neither excludable by
#: name, and missed `supersede` entirely — its positionals are
#: `OLD_ID`/`NEW_ID`, not `id`). Excluded, each with its reason: `rehome`
#: (09 §11 Y-18 decision 3 — proposal-bar label only); `teach` (creates,
#: does not act on an existing record); `show` / `route --dry-run`
#: (read-only); `batch` (takes a sheet, not a record id); `proposal
#: validate` / `host commit-drift` (a positional ID, but not a record
#: resolution).
UI_PARITY_VERBS = frozenset(
    {
        # G10
        "dismiss-suspect",
        "rescope",
        "supersede",
        "confirm-held",
        # already present
        "route",
        "reject",
        "defer",
        "retire",
        "confirm-recurrence",
        "link-contradicts",
        "followup-done",
        # U-verbs Phase 1
        "undefer",
        "reopen",
        "note",
        # U-verbs Phase 2
        "reroute",
        "followup-add",
        "reclassify",
    }
)

#: The Y-18 bucket-change staleness notice (plain words, the
#: resolved-elsewhere shape): a CLI-side rehome moved the record while
#: a proposal was waiting/armed — the slot clears, never a disarm.
NOTICE_PROPOSAL_MOVED = (
    "that lesson moved to another project — the proposal no longer applies"
)


# ------------------------------------------------------------- pure helpers


def build_argv(
    verb: str,
    record_id: str,
    *,
    dest: str | None = None,
    by: str | None = None,
    collapse: str | None = None,
    note: str | None = None,
    until: str | None = None,
    event: str | None = None,
    tolerate: bool = False,
    target: str | None = None,
    to: str | None = None,
    why: str | None = None,
    covered_by: str | None = None,
    action: str | None = None,
    unblocks_on: str | None = None,
    kind: str | None = None,
    record_type: str | None = None,
    no_push: bool = False,
    as_json: bool = False,
) -> list[str]:
    """The exact CLI argv one verb call maps to (matches
    ``plugins/self-learn/cli/src/self_learn/cli.py``'s parser verbatim —
    never re-derived elsewhere). Raises :class:`ValueError` on an unknown
    verb name (a programming error, not a user-reachable state — routes
    validate ``verb`` against :data:`_KNOWN_VERBS` before ever calling
    this).

    ``as_json`` (resolution-evidence unit, §2.1): appends ``--json``
    ONLY inside the four branches that support it (route/reject/defer/
    retire) — never at the shared ``--note``/``--no-push`` tail below,
    which every OTHER verb branch also runs through and whose CLI
    parsers carry no ``--json`` flag at all (``cli.py``'s ``_verb``
    helper only adds it when ``json_flag=True``).

    ``by`` (FW-64, ``route`` only): who chose the destination — the CLI's
    own ``--by``. This app's ``route`` argv always carries an explicit
    ``dest`` (the detail bar's hidden field starts at the analyst's own
    scope-corrected proposal and never goes empty once one exists), so
    the CLI's dest-is-not-None heuristic alone cannot tell an unmodified
    approve-as-proposed from a human override — every caller that builds
    a ``route`` argv here must say so explicitly instead."""
    if verb == "route":
        argv = ["route", record_id]
        if dest:
            argv += ["--dest", dest]
        if collapse:
            argv += ["--collapse", collapse]
        if by:
            argv += ["--by", by]
        if as_json:
            argv.append("--json")
    elif verb == "reject":
        argv = ["reject", record_id]
        if as_json:
            argv.append("--json")
    elif verb == "defer":
        argv = ["defer", record_id]
        if until:
            argv += ["--until", until]
        if as_json:
            argv.append("--json")
    elif verb == "retire":
        argv = ["retire", record_id, "--covered-by", covered_by or ""]
        if as_json:
            argv.append("--json")
    elif verb == "rehome":
        # Y-18: the confirm rebuilds this from the slot's RESOLVED
        # target (server truth) — `rehome <id> --to <resolved-path>`.
        argv = ["rehome", record_id, "--to", to or ""]
    elif verb == "confirm-recurrence":
        argv = ["confirm-recurrence", record_id, "--event", event or ""]
        if tolerate:
            argv.append("--tolerate")
    elif verb == "link-contradicts":
        argv = ["link", "contradicts", record_id, target or ""]
    elif verb == "followup-done":
        argv = ["followup", "done", record_id]
    elif verb == "dismiss-suspect":
        argv = [
            "dismiss-suspect", record_id, "--event", event or "", "--why", why or "",
        ]
    elif verb == "rescope":
        argv = ["rescope", record_id, "--to", to or ""]
    elif verb == "supersede":
        # `supersede`'s positionals are OLD_ID/NEW_ID, never a single
        # record id + a flag (§2.8's own measured shape) — `target`
        # (already the "a second record" slot `link-contradicts` uses)
        # carries the replacement id.
        argv = ["supersede", record_id, target or ""]
    elif verb == "confirm-held":
        argv = ["confirm-held", record_id]
    elif verb == "reroute":
        argv = ["reroute", record_id, "--dest", dest or ""]
        if by:
            argv += ["--by", by]
        if as_json:
            argv.append("--json")
    elif verb == "reopen":
        argv = ["reopen", record_id]
    elif verb == "undefer":
        argv = ["undefer", record_id]
    elif verb == "note":
        # `note`'s own parser has no `--note` flag at all — the shared
        # tail below must not append one (the exact bug class this
        # docstring already names for `--json`, on a different flag).
        argv = ["note", record_id, "--append", note or ""]
        if no_push:
            argv.append("--no-push")
        return argv
    elif verb == "followup-add":
        argv = ["followup", "add", record_id, "--action", action or ""]
        if unblocks_on:
            argv += ["--unblocks-on", unblocks_on]
    elif verb == "reclassify":
        argv = ["reclassify", record_id]
        if kind:
            argv += ["--kind", kind]
        if record_type:
            argv += ["--type", record_type]
    else:
        raise ValueError(f"unknown verb: {verb!r}")
    if note:
        argv += ["--note", note]
    if no_push:
        argv.append("--no-push")
    return argv


#: FW-34 §2.3: pulls the session id out of a validated `transcript:<sid>#L<n>`
#: origin — the ONLY provenance the promote argv ever carries (never `--quote`).
_ORIGIN_RE = re.compile(r"^transcript:([^#]+)#L\d+$")


def near_miss_teach_argv(snippet: dict, origin: str | None) -> list[str] | None:
    """FW-34 §2.3: the exact `teach` argv a promotable near-miss snippet
    builds — `teach --<scope> --type <t> [--kind …] --trigger …
    --instruction …` (or `--fact`/`--context`) `--session <sid>`, NEVER
    `--quote` (F3-(a) — a near-miss carries no journaled evidence span).
    `--<scope>` falls back to teach's own documented project default
    (01 §2) when the snippet carries none — the leaner `near_misses[]`
    reader schema (§1.3) has no scope field at all, unlike a full
    `candidates[]` entry. Returns `None` when the snippet/origin cannot
    build a valid call (missing type, unparseable origin) — the caller
    refuses rather than guess."""
    if not isinstance(snippet, dict):
        return None
    match = _ORIGIN_RE.match(origin or "")
    if not match:
        return None
    # a line of a subagent's log: `<session>/subagents/agent-<id>.jsonl`
    # (the session miner's origin); `teach --session` takes the session
    session_id = match.group(1).split("/", 1)[0]
    scope = snippet.get("scope") or "project"
    if isinstance(scope, str) and scope.startswith("skill:"):
        argv = ["teach", "--skill", scope.partition(":")[2]]
    elif scope == "user":
        argv = ["teach", "--user"]
    else:
        argv = ["teach", "--project"]
    rtype = snippet.get("type")
    if rtype == "behavior":
        trigger, instruction = snippet.get("trigger"), snippet.get("instruction")
        if not trigger or not instruction:
            return None
        argv += ["--type", "behavior"]
        if snippet.get("kind"):
            argv += ["--kind", snippet["kind"]]
        argv += ["--trigger", trigger, "--instruction", instruction]
    elif rtype == "knowledge":
        fact = snippet.get("fact")
        if not fact:
            return None
        argv += ["--type", "knowledge", "--fact", fact]
        if snippet.get("context"):
            argv += ["--context", snippet["context"]]
    else:
        return None
    argv += ["--session", session_id]
    return argv


def cycle_destination(
    current: str | None, scope: str, rules_topic: str | None = None
) -> str:
    """09 §2.3's `o` pin: cycle among the parameter-free destinations
    ONLY — ``new-skill``/``hook`` are structurally unreachable from this
    function, which is what "the cycle skips them" means in practice
    (there is nothing to skip — they were never in the cycle set). As
    amended 2026-07-18 (feedback round 2 item 3) the set is additionally
    scope-filtered (:func:`models.destinations_for_scope`) — the CLI's
    own scope rules, honored BEFORE the human can arm anything: a
    project/user record can never cycle onto skill-md.

    U-demand-user §3.4: cycles over :func:`models.destination_cycle_for`
    — the SAME scope-filtered set, plus the record's own pathed rules
    dest when *rules_topic* names one. ``rules_topic=None`` (the
    default) reproduces the pre-existing set exactly, so every
    un-threaded caller is unaffected."""
    cycle = models.destination_cycle_for(scope, rules_topic)
    if current not in cycle:
        return cycle[0]
    idx = cycle.index(current)
    return cycle[(idx + 1) % len(cycle)]


def _hop_url(next_id: str | None) -> str:
    """09 §2 / P3-9's "flow after resolution": the next pending record's
    page, or ``/?notice=bucket-clear`` when nothing remains — Front, not
    the now-empty bucket page (09 §1: "if the bucket empties, return to
    Front with a one-line bucket-clear banner")."""
    if next_id is None:
        return f"/?notice={NOTICE_BUCKET_CLEAR}"
    return f"/record/{next_id}"


def next_record_url(home: Path, scope: str, bucket_name: str, resolved_id: str) -> str:
    """The next pending record in the SAME ``(scope, bucket_name)`` bucket
    as *resolved_id* (any destination group, oldest first in the CLI's own
    list order), excluding *resolved_id* itself, as :func:`_hop_url`
    words it; from ONE read (`ledger.lesson` with ``next_in``).

    The pick is the host service's (`self_learn.record_page.
    next_in_bucket`), the ONE computation behind the queue-walk's hop
    target, the evidence leg's "next pending record" link and the Y-19
    item 1 prefetch, so the prefetch warms exactly the record the walk
    would land on next. A bucket is identified by ``(scope, name)``, never
    by name alone (a skill and the user bucket can both be called
    ``user``): the pick places each same-named candidate and stops at the
    first that lives in THIS bucket. A lesson that no longer lives in
    ``(scope, bucket_name)`` has no next hop here.

    :class:`ledger.ReadFailed` when the read could not be made: the
    caller says so rather than send the person to "bucket clear"."""
    entry = ledger.lesson(home, resolved_id, next_in=True)
    if entry is None or (entry.location.scope, entry.location.bucket_name) != (scope, bucket_name):
        return _hop_url(None)
    if entry.queue_error is not None:
        # The lesson list could not be read: not "bucket clear" (gate 7 N-2).
        return f"/record/{resolved_id}"
    return _hop_url(entry.next_id)


# --------------------------------------------------- Y-19 item 1: prefetch


@dataclass(frozen=True)
class DetailReadBundle:
    """Everything Detail's reads assemble for one record — the exact
    shape :func:`_gather_detail_bundle` returns, cached verbatim by the
    Y-19 item 1 prefetch (:mod:`self_learn_ui.prefetch`). Deliberately
    excludes anything live/in-memory (pane snapshot, proposal slot) —
    those are never cached, always read fresh at render time, per
    09 §3's "no state that isn't a file" posture: this bundle is a memo
    of ledger reads only.

    ``record`` is ``None`` exactly when the lesson's file could not be
    read; ``salvage`` then holds what the degraded page shows (09 §5),
    and the proposal parts are empty."""

    location: ledger.RecordLocation
    record: ledger.LessonView | None
    item: dict
    proposal: dict | None
    #: M-F4 (B-11, I): the parse error the `record` read (`ledger.record_page`) gives
    #: when a proposal sibling EXISTS but fails to parse — carried
    #: through so Detail can render that state distinctly from "no
    #: proposal at all" (`proposal is None and proposal_error is None`).
    #: This used to be discarded at the read site (the old `_err`).
    proposal_error: str | None
    diff_text: str | None
    proposal_raw_text: str | None
    registry: list[dict]
    host_registered: bool
    host_add_command: str | None
    queue_read: ledger.CliRead | None = None
    #: The next waiting lesson in this lesson's own ``(scope, name)``
    #: bucket, picked by the same read (`ledger.RecordPage.next_id`): the
    #: record the Y-19 prefetch warms.
    next_id: str | None = None
    #: The bucket's plain name and folder (`_place`).
    place: dict | None = None
    salvage: ledger.SalvageRecord | None = None
    links: dict | None = None


def _gather_detail_bundle(home: Path, record_id: str) -> DetailReadBundle | None:
    """Everything Detail needs, from ONE read (`ledger.record_page`: the
    lesson, its proposal and diff, its bucket's place, and the queue rows
    `list --json --include-deferred --surface-fill-id <id>` gave), shared
    by two callers: the fresh-render path in :func:`detail_page` on a
    cache miss, and the Y-19 item 1 background prefetch task
    (:func:`_warm_detail_prefetch`). ``None`` when the record can't be
    resolved at all (unknown id) — callers branch on that exactly as the
    former ``_load_detail`` did. A lesson whose file does not read gives a
    bundle with ``record=None`` and its ``salvage``."""
    page = ledger.record_page(home, record_id)
    if page is None:
        return None
    location, record = page.location, page.record
    if record is None:
        return DetailReadBundle(
            location=location, record=None, item={}, proposal=None, proposal_error=None,
            diff_text=None, proposal_raw_text=None, registry=[], host_registered=True,
            host_add_command=None, place=page.place,
            salvage=page.salvage or ledger.SalvageRecord(record_id, location.path, None, None),
        )
    # Retain the queue rows for prefetch, but probe fill ONLY for the
    # displayed record's targets (Y-20 / delta F9).
    list_read = page.queue if page.queue is not None else ledger.CliRead(
        data=None, error="the lesson list was not read")
    item = None
    if list_read.ok:
        item = next((i for i in (list_read.data or []) if i.get("id") == record_id), None)
    if item is None:
        # Resolved records fall out of `list --json` (pending-only) —
        # synthesize the minimal shape Detail needs from the record itself.
        # U-grad-ui criterion 13: the title comes from a raw read of the
        # record's OWN Trigger/Fact section (ledger.record_title) — never
        # the `leading_text(None, [], "")` shortcut, which always
        # collapses to "(untitled)" regardless of what the record says
        # (M16's regression target). `record_title` itself returns "" for
        # a record with no Trigger/Fact section; `_build_finding`'s own
        # `title or "(untitled)"` supplies the fallback for that leg.
        item = {
            "id": record.id,
            "has_proposal": False,
            "proposal_fresh": False,
            "destination": None,
            "already_canon": False,
            "deferred_until": None,
            "source": record.source,
            "bucket": location.bucket_name,
            "host_registered": True,
            "title": ledger.record_title(record),
        }
    registry = ledger.read_registry()
    host_registered = item.get("host_registered", True)
    host_add_command = models.host_add_command(location.scope, page.project_path)
    return DetailReadBundle(
        location=location,
        record=record,
        item=item,
        proposal=page.proposal,
        proposal_error=page.proposal_error,
        diff_text=page.diff_text,
        proposal_raw_text=page.proposal_text,
        registry=registry,
        host_registered=host_registered,
        host_add_command=host_add_command,
        queue_read=list_read,
        next_id=page.next_id,
        place=page.place,
        links=page.links,
    )


def _warm_detail_prefetch(
    cache: DetailPrefetchCache,
    hub: "ledger.RefreshHub",
    home: Path,
    record_id: str,
) -> None:
    """09 §11 Y-19 item 1 (survey P2b): warm the queue-walk's likely next
    hop. The generation is captured BEFORE the reads run — if a refresh
    (a concurrent resolution, a mined arrival, anything) lands mid-read,
    the entry is stamped against an already-superseded generation and is
    therefore stale the INSTANT it is written, never served (the
    CRITICAL staleness rule: no window where a half-fresh read can look
    valid). A read failure (the record vanished between the trigger and
    this task running) simply stores nothing — the next navigation falls
    through to the ordinary fresh path, exactly the cache-miss behavior.
    Runs as a plain sync function (FastAPI/Starlette dispatches a
    non-coroutine ``BackgroundTasks`` callable through a threadpool) —
    :func:`_gather_detail_bundle` is blocking I/O (subprocess + file
    reads), never a model call (zero token cost, per the survey's own
    framing)."""
    generation = hub.generation
    try:
        bundle = _gather_detail_bundle(home, record_id)
    except ledger.ReadFailed:
        return  # stores nothing: the next navigation reads afresh
    if bundle is not None:
        cache.put(record_id, generation, bundle)


# ---------------------------------------------------------------- template ctx


def _base_ctx(request: Request) -> dict[str, Any]:
    return {
        "request": request,
        "keymap_json": keymap_json(),
        "keymap_entries": keymap_as_dicts(),
    }


def _templates(request: Request):
    return request.app.state.templates


def _home(request: Request) -> Path:
    return request.app.state.env.self_learn_home


def _pane_manager(request: Request) -> "pane.PaneManager | None":
    """``None`` until the orchestrator applies U6's one-line app.py
    wiring (see ``pane.build_pane_manager``'s docstring) — every pane
    route degrades to a 503 rather than crashing when it's absent, so
    the rest of the app (approve/deny/defer/retire, per 09 §5's
    invariant: "adjudication never depends on any optional subsystem")
    keeps working even before that line lands."""
    return getattr(request.app.state, "pane_manager", None)


def _render(request: Request, name: str, ctx: dict[str, Any], status_code: int = 200) -> HTMLResponse:
    context = {**_base_ctx(request), "queue_suffix": _queue_suffix(request), **ctx}
    return _templates(request).TemplateResponse(request, name, context, status_code=status_code)


# --------------------------------------------------------------------- Front


# ------------------------------------------------- usage counts (S-206)
#
# The pages read `report --json --no-flush`, which leaves usage events that
# hooks and sessions have spooled since the last filing uncounted. Each page
# that shows the counts says how many wait and when the counts were last
# brought up to date. Filing them is not this server's work: the host
# service does it when it answers the report read (`self_learn.reads`,
# S-208).


def _usage_ctx(report_data: object) -> dict[str, Any] | None:
    """What the usage line needs, or ``None`` when the report does not say
    (an older CLI, or a failed read)."""
    filing = report_data.get("telemetry_filing") if isinstance(report_data, dict) else None
    if not isinstance(filing, dict):
        return None
    try:
        waiting = max(0, int(filing.get("waiting") or 0))
    except (TypeError, ValueError):
        waiting = 0
    return {
        "filed_at": filing.get("filed_at") if isinstance(filing.get("filed_at"), str) else None,
        "waiting": waiting,
    }


def front(request: Request, notice: str | None = None) -> HTMLResponse:
    _note_reload(request)
    generation = _jobs_line_cache(request)["generation"]
    home = _home(request)
    reads = _gather(
        request,
        list=lambda: _list_read(request),
        status=lambda: _status_read(request),
        report=lambda: _report_read(request),
        mine=lambda: _mine_read(request),
        # The autosync-pause sentinel, gathered by the host service beside
        # the others (remembered as `status` is: `_host_state_read`).
        host=lambda: _host_state_read(request),
    )
    list_read, status_read = reads["list"], reads["status"]
    report_read, mine_read = reads["report"], reads["mine"]
    host = reads["host"]
    model = models.build_front_model(
        list_read,
        status_read,
        report_read,
        mine_read,
        sentinel_mtime=host.sentinel_mtime,
        sentinel_known=host.ok,
    )
    # Humane lane 1 (proposal §3): the Home page's own model, built beside
    # the front model from the SAME four reads -- no extra CLI call.
    home_model = models.build_home_model(
        model, list_read, status_read, report_read, mine_read,
        proposals=_home_proposals(request, list_read),
    )
    cache = _jobs_line_cache(request)
    if cache["generation"] == generation:
        cache["line"] = (time.monotonic(), home_model.jobs_line)
    report_data = report_read.data if report_read.ok and isinstance(report_read.data, dict) else {}
    usage = _usage_ctx(report_data)
    # The "Inbox (N)" link fills itself in after load (GET /inbox/count,
    # inbox_routes.py), so the front page never waits on `attention --json`.
    # So does the "Needs your answer" tile (GET /home/needs-you, below).
    return _render(
        request,
        "index.html",
        {
            "model": model,
            "home": home_model,
            "notice": notice,
            # Lane 0's per-day counts, for lane 2's two Home charts
            # (`partials/home_charts.html`); None when the report failed.
            "series": report_data.get("series"),
            # S-206: how current the usage counts are (`partials/usage_as_of.html`).
            "usage": usage,
            # The shared header's jobs line, already known here, so the
            # front page does not fetch it a second time.
            "jobs_line": home_model.jobs_line,
            # Two small word helpers the Home template calls (kept out of
            # the shared filter table in app.py).
            "placed_text": models.placed_text,
            "days_ago_words": models.days_ago_words,
        },
    )


def _home_proposals(request: Request, list_read: ledger.CliRead) -> dict[str, dict | None]:
    """Gate r1 NIT-3: each waiting lesson's own proposal, read the way the
    bucket page reads it (`ledger.lessons` with the proposal), so Home words its
    suggested destination exactly as that lesson's bucket row arms it.
    Only lessons with a proposal, all in ONE read (`ledger.lessons`,
    remembered while the ledger is unchanged: `_lessons_read`); a failed
    read is simply absent (Home then words no destination; it acts on
    nothing)."""
    if not list_read.ok:
        return {}
    wanted = [
        str(item.get("id"))
        for item in list_read.data or []
        if isinstance(item, dict) and item.get("has_proposal")
    ]
    out: dict[str, dict | None] = {}
    try:
        found = _lessons_read(request, wanted, proposals=True)
    except ledger.ReadFailed:
        return {}
    for record_id, entry in found.items():
        if entry is not None:
            out[record_id] = entry.proposal
    return out


# ------------------------------------------------- shared header (lane 1)


@router.get("/header/jobs", response_class=HTMLResponse)
def header_jobs(request: Request) -> HTMLResponse:
    """Humane lane 1 (proposal §2): the shared header's one line about the
    jobs, fetched after a page has loaded (every page but Home, which
    renders it inline), so no page waits on `status --json` for it."""
    cache = _jobs_line_cache(request)
    now = time.monotonic()
    cached = cache.get("line")
    if cached is not None and now - cached[0] < _JOBS_LINE_TTL_SECS:
        line = cached[1]
    else:
        home = _home(request)
        generation = cache["generation"]
        seeded = cache.pop("status", None)
        reads = _gather(
            request,
            status=(lambda: seeded[1]) if seeded is not None and now - seeded[0] < _JOBS_LINE_TTL_SECS
            else (lambda: _status_fast_read(request)),
            mine=lambda: _mine_read(request),
            host=lambda: _host_state_read(request),
        )
        line = models.build_jobs_line(
            reads["status"], reads["mine"], weekly_off="overseer" in reads["host"].switched_off
        )
        if _jobs_line_cache(request)["generation"] == generation:
            cache["line"] = (now, line)
    return _render(request, "partials/jobs_line.html", {"jobs_line": line})


#: The header asks for its jobs line on every page view, and `status
#: --json` takes seconds on a large ledger; one answer serves every page
#: viewed within this many seconds (Home always renders a fresh one and
#: refreshes this copy).
_JOBS_LINE_TTL_SECS = 30.0


def _jobs_line_cache(request: Request) -> dict[str, Any]:
    cache = getattr(request.app.state, "humane_jobs_line", None)
    generation = getattr(getattr(request.app.state, "refresh_hub", None), "generation", 0)
    if cache is None or cache.get("generation") != generation:
        # Replace the dict: an in-flight reader may still hold the old one.
        cache = {"generation": generation}
        request.app.state.humane_jobs_line = cache
    return cache


def _seed_header_status(request: Request, read: ledger.CliRead, generation: int) -> None:
    # Health and Bucket already paid for full status. Let the background
    # header finish its own mine read without asking status a second time.
    cache = _jobs_line_cache(request)
    if cache["generation"] == generation:
        cache["status"] = (time.monotonic(), read)


# ----------------------------------------------- shared, concurrent reads
#
# Speed batch 2. The pages' CLI reads (`report`, `status`, `list`, `mine
# status`) are shared between pages through one `readcache.ReadCache` on the
# app, keyed on the ledger's state (the refresh hub's generation, which every
# watcher event and every finished verb bumps, plus the ledger's git HEAD)
# and expiring after `_JOBS_LINE_TTL_SECS`. It sits beside the header's own
# 30 s caches above and shares their invalidation. A page's independent
# reads run at the same time (`_gather`).


def _read_cache(request: Request) -> "readcache.ReadCache":
    cache = getattr(request.app.state, "read_cache", None)
    if cache is None:
        cache = readcache.ReadCache(ttl=_JOBS_LINE_TTL_SECS)
        request.app.state.read_cache = cache
    return cache


def _ledger_state(request: Request) -> tuple[int, str | None]:
    hub = getattr(request.app.state, "refresh_hub", None)
    return (getattr(hub, "generation", 0), readcache.head_signature(_home(request)))


def _note_reload(request: Request) -> None:
    """A browser reload (`Cache-Control: no-cache` / `max-age=0`) of a full
    page asks for fresh facts: forget every remembered read first."""
    if request.headers.get("HX-Request") == "true":
        return
    control = request.headers.get("cache-control", "").lower()
    if "no-cache" in control or "max-age=0" in control:
        _read_cache(request).clear()


def _read(
    request: Request, name: Hashable, produce, *, keep=None, ttl: float | None = None,
    ran: list | None = None,
) -> Any:
    """One page read through the shared cache (see the block comment above).
    *name* is the read's key (a string, or a tuple naming its arguments).
    ``ran``, when given, gets an item if THIS call ran the CLI (rather than
    being served a remembered or in-flight answer): only a read made now may
    seed the header's status line (`_seed_header_status`)."""

    def run():
        if ran is not None:
            ran.append(1)
        return produce()

    return _read_cache(request).get(
        (name, str(_home(request))), _ledger_state(request), run, keep=keep, ttl=ttl
    )


def _gather(request: Request, **reads) -> dict[str, Any]:
    """Run a page's independent reads at the same time and return them by
    name; each is ``produce`` for :func:`_read`. An exception from one is
    raised here, after the others have finished."""
    names = list(reads)
    if len(names) == 1:
        return {names[0]: reads[names[0]]()}
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=len(names), thread_name_prefix="page-read") as pool:
        futures = {name: pool.submit(reads[name]) for name in names}
        return {name: futures[name].result() for name in names}


def _list_read(request: Request) -> ledger.CliRead:
    home = _home(request)
    return _read(request, "list-deferred", lambda: ledger.list_items(home, include_deferred=True))


def _status_read(request: Request) -> ledger.CliRead:
    home = _home(request)
    return _read(request, "status", lambda: ledger.status(home))


def _status_fast_read(request: Request) -> ledger.CliRead:
    home = _home(request)
    return _read(request, "status-fast", lambda: ledger.status_fast(home))


def _report_read(request: Request) -> ledger.CliRead:
    home = _home(request)
    return _read(request, "report", lambda: ledger.report(home))


def _mine_read(request: Request) -> ledger.CliRead:
    home = _home(request)
    return _read(request, "mine-status", lambda: ledger.mine_status(home))


# S-210: the lesson reads every view of an unchanged page
# repeats (a bucket page's bucket and queue, its archive's lessons, Home's
# proposals, Health's deferred lessons' words), remembered by the same rule
# as the reads above. What they hold is the ledger's own files (records,
# proposals, merge clusters) plus the same `list --json` rows and bucket
# places `list` and `status` give, which this cache already keeps; a
# lesson page's `record` read is NOT remembered (its surface fill reads
# the host's files, outside the ledger), nor are the settings (the
# service's environment) or the inbox (its jobs and terminals).
#
# These reads raise `ledger.ReadFailed` when they cannot be made, which is
# never kept; whatever they return is a real answer and is kept (a bucket
# that is not there included: the ledger state it was read under says so).


def _kept(_value: object) -> bool:
    return True


def _bucket_kept(found: ledger.BucketPage | None) -> bool:
    """A bucket page's answer is kept unless its queue's list read failed
    inside it (the `bucket` read gives that failure as data, not as a
    raise): a failed read is never kept."""
    return found is None or found.queue is None or found.queue.rows.ok


def _bucket_page_read(request: Request, scope: str, name: str, **parts: Any) -> ledger.BucketPage | None:
    home = _home(request)
    key = ("bucket", scope, name, tuple(sorted((k, _hashable(v)) for k, v in parts.items())))
    return _read(request, key, lambda: ledger.bucket_page(home, scope, name, **parts),
                 keep=_bucket_kept)


def _lessons_read(request: Request, record_ids: list[str], **parts: Any) -> dict:
    if not record_ids:
        return {}
    home = _home(request)
    key = ("lessons", tuple(record_ids), tuple(sorted(parts.items())))
    return _read(request, key, lambda: ledger.lessons(home, list(record_ids), **parts), keep=_kept)


def _host_state_read(request: Request) -> ledger.HostState:
    """The sentinel and the heartbeat's next job, remembered like `status`
    (which carries the same kind of job facts from the cache folder): a
    failed read is never kept."""
    home = _home(request)
    return _read(request, "host-state", lambda: ledger.host_state(home), keep=lambda s: s.ok)


def _hashable(value: Any) -> Hashable:
    return tuple(value) if isinstance(value, list) else value


async def home_needs_you(request: Request) -> HTMLResponse:
    """The Home page's "Needs your answer" tile, filled in after load from
    the inbox reader's own `counts.needs_you` (the front page never waits
    on `attention --json`). `None` (rendered "?") when it could not be read."""
    from .inbox_routes import _doc, inbox_link  # share the header count

    read = await _doc(request)
    data = read.data if isinstance(read.data, dict) else None
    count: int | None = None
    if data is not None and not read.error and not data.get("error"):
        count = int((data.get("counts") or {}).get("needs_you") or 0)
    # The same read also fills the header's "Inbox (N)" link, out of band,
    # so Home reads the inbox once (gate r1 NIT-1).
    return _render(
        request, "partials/home_answer_tile.html", {"count": count, "inbox": inbox_link(read)}
    )


# -------------------------------------------------------------------- Bucket


def _find_bucket(home: Path, scope: str, name: str) -> ledger.Bucket | None:
    """The ``(scope, name)`` bucket with its merge clusters, place and
    project folder, from one read (`ledger.find_bucket`)."""
    return ledger.find_bucket(home, scope, name)


def _place(info: dict | None, name: str) -> dict[str, Any]:
    """Humane lane 1 (proposal §2/§10): a bucket's plain name and folder,
    from lane 0's `self_learn.places` (the same words `status --json`
    carries), for the page heading and the detail pages' "where you are"
    line. *info* is the place the host service worked out within the read
    the page already made (a bucket's or a lesson's), over EVERY bucket at
    once as `status --json` resolves them. Keep the path for disambiguation
    and use the same short folder name as the Lessons directory.
    Display only: a place that could not be worked out falls back to the
    bucket name and never breaks the page."""
    if isinstance(info, dict) and info.get("label"):
        return {"label": place_names.short_name(info["label"]), "path": info.get("path")}
    return {"label": place_names.short_name(name), "path": None}


def _replaced_here(report_read: "ledger.CliRead", scope: str, name: str) -> int | None:
    """Humane lane 1 (gate r1 MINOR-6, proposal §10): how many rules from
    this place were later replaced or retired -- `report --json`'s own
    per-bucket `counts.superseded`, never counted here. ``None`` when the
    report could not be read (the page then says nothing about it)."""
    data = report_read.data if report_read.ok and isinstance(report_read.data, dict) else None
    if data is None:
        return None
    for b in data.get("buckets") or []:
        if isinstance(b, dict) and b.get("scope") == scope and b.get("bucket") == name:
            counts = b.get("counts")
            return int(counts.get("superseded") or 0) if isinstance(counts, dict) else 0
    return 0


def _lives_in(entry: "ledger.LessonEntry | None", scope: str, name: str) -> bool:
    """Does the lesson *entry* describes live in the ``(scope, name)``
    bucket?

    Bucket NAME alone does not identify a bucket: a skill and a project can
    share one (the shape that matters is a skill bucket literally named
    ``user``). The Bucket page's two lists, pending and archive, both ask
    where each lesson LIVES (the pending list through the `bucket` read's
    ``members``, which the host service works out the same way), so they
    cannot answer the question differently. Once they did: the pending
    list filtered on ``item["bucket"] == name`` alone and put a same-named
    skill's lessons on a project's page.

    Note the two scope vocabularies, which is why comparing a lesson's own
    ``scope`` field is wrong: ``Bucket.scope`` (and the route's ``scope``)
    is bare — ``skill``/``project``/``user`` — while a record's own
    ``scope`` field qualifies skills as ``skill:<name>``. Page membership
    is a fact about location, not about what a record's frontmatter
    claims."""
    return entry is not None and (entry.location.scope, entry.location.bucket_name) == (scope, name)


def _archive_rows(report_read: "ledger.CliRead", name: str) -> tuple[list[dict], str | None]:
    """The `report --json` ``routed_live`` rows whose bucket has this name
    (the first, cheap half of :func:`_archive_entries`), or ``([], error)``
    when that read failed or gave the wrong shape (see
    :func:`_archive_entries`)."""
    if not report_read.ok:
        return [], report_read.error
    data = report_read.data
    if data is not None and not isinstance(data, dict):
        return [], (
            f"self-learn report --json returned {type(data).__name__}, expected an object"
        )
    return [row for row in (data or {}).get("routed_live") or []
            if isinstance(row, dict) and row.get("bucket") == name], None


def _archive_entries(
    rows: list[dict], found: "dict[str, ledger.LessonEntry | None]", scope: str, name: str
) -> list[dict]:
    """B1 (U-grad-ui §4/§7): the Bucket page's routed-record archive
    section, INDEX-SET (§2.2) — `report --json`'s `routed_live`, taken
    verbatim for the SET (never re-derived), scope-confirmed and
    text-hydrated here (§5's raw-read text rule) before
    :func:`models.build_archive_rows` formats it.

    Filter by NAME first (cheap, over-broad — `routed_live` rows carry no
    scope; :func:`_archive_rows`), then confirm each survivor's
    `(scope, bucket_name)` from *found*, the lessons the bucket read placed
    and read (§5's O(k) collision guard, criterion
    3(b)) — the skill-bucket-literally-named-`user` collision is the one
    shape this matters for; every other bucket name is unique across
    scopes. A record that fails to locate or read (corruption, a race
    with an external resolution) is silently skipped — the "corruption
    never blocks the rest" posture the `bucket` read's clusters already
    uses, not a new one.

    The error leg is :func:`_archive_rows`' and :func:`bucket_later`'s —
    code-gate finding 6 / user ruling 2026-08-02: a genuine read failure
    is NOT the same state as "this bucket has no routed records" and must
    not degrade to the same silent-empty render. The bug this whole unit
    exists to fix was exactly "a thing I needed was invisible with no
    indication it existed" — a section that vanishes on a failed read
    reproduces that one layer up. The error is ``None`` on a successful
    read (whatever its `routed_live` count, including zero); set to
    `report --json`'s own error string when that read failed, or to the
    bucket read's when that one could not be made. `bucket.html` renders
    a distinct "Routed here (unavailable)" header for the error case
    instead of omitting the section — never the same as an empty-but-ok
    result.

    Delta-gate MINOR: `ok=True` with the WRONG JSON shape (CLI version
    skew) is a fifth failure mode none of :class:`~self_learn_ui.models.
    CliRead`'s four cover (spawn error, timeout, non-zero exit, decode
    error all set ``ok=False``; a shape mismatch does not). Unguarded,
    `report_read.data` being a non-dict — a bare list, say — reaches
    ``.get("routed_live")`` and raises ``AttributeError``, 500ing the
    whole Bucket page over a read this page did not even used to
    perform. :func:`_archive_rows` guards any non-dict, non-``None``
    payload, surfaced through the same error leg the genuine-failure
    case uses (so `bucket.html` needs no second branch). A bare ``null``
    payload is deliberately left in the pre-existing "degrades to empty,
    no error line" posture — `models.build_front_model` already treats a
    `None` `.data` this way, and this fix does not widen the disagreement
    between the two call sites beyond what already existed."""
    entries: list[dict] = []
    for row in rows:
        record_id = row.get("id")
        entry = found.get(record_id) if isinstance(record_id, str) else None
        if not _lives_in(entry, scope, name):
            continue
        assert entry is not None
        record = entry.record
        if record is None:
            continue
        entries.append(
            {
                "id": record_id,
                "title": ledger.record_title(record),
                "routed_days_ago": row.get("routed_days_ago"),
                "destination": (record.routing or {}).get("destination"),
                "recurrences": row.get("recurrences") or 0,
            }
        )
    return entries


def _queue_suffix(request: Request) -> str:
    # HTMX submits to a verb URL and carries the displayed page separately.
    current = request.headers.get("HX-Current-URL", "")
    return "?queue=1" if (request.query_params.get("queue") == "1" or
                          parse_qs(current.partition("?")[2].partition("#")[0]).get("queue") == ["1"]) else ""


def _place_return(scope: str, name: str, suffix: str) -> str:
    from .library_view import bucket_url
    return bucket_url(scope, name) + suffix


def bucket_page(request: Request, scope: str, name: str, notice: str | None = None) -> Response:
    _note_reload(request)
    home = _home(request)
    # ONE read (the host service's `bucket` read with its queue): the
    # bucket with its clusters, place and project folder; the rows of
    # `list --json --include-deferred` with this bucket's name; which of
    # them live in THIS (scope, name) bucket (a same-named bucket in
    # another scope is not this one; see `_lives_in`); and the proposal of
    # each that has one. A read that could not be made raises
    # `ReadFailed` (the app answers "could not be read; try again"):
    # never "not found", never "nothing is waiting". Remembered while the
    # ledger is unchanged (`_bucket_page_read`).
    found = _bucket_page_read(request, scope, name, queue=True)
    if found is None:
        return RedirectResponse(url=f"/?notice={NOTICE_NOT_FOUND}", status_code=303)
    bucket, queue = found.bucket, found.queue
    assert queue is not None
    list_read = queue.rows
    members = set(queue.members)
    items = [item for item in (list_read.data or []) if item.get("id") in members]

    proposals_by_id: dict[str, dict | None] = {
        item["id"]: queue.proposals.get(item["id"]) for item in items if item.get("has_proposal")
    }

    clusters_raw = list(bucket.clusters)
    registry = ledger.read_registry()
    host_registered = items[0].get("host_registered", True) if items else True
    host_add_command = models.host_add_command(scope, bucket.project_path)
    # The routed-here archive, the replaced-rule count and the unreadable
    # line need `report --json` and `status --json` (seconds on a large
    # ledger): they load after the page appears (`bucket_later`, below).
    model = models.build_bucket_model(
        name,
        scope,
        items,
        proposals_by_id,
        clusters_raw,
        registry,
        host_registered=host_registered,
        host_add_command=host_add_command,
    )

    # Y-13: the bucket pane split (09 §2.2) + any pending proposal on a
    # record of THIS bucket (rendered adjacent to the pane).
    manager = _pane_manager(request)
    key = _bucket_pane_key(scope, name)
    pane_snapshot = manager.snapshot(key) if manager is not None else None
    pane_split = pane_snapshot is not None and pane_snapshot.state != pane.STATE_IDLE
    slot = _proposal_slot(request)
    bucket_proposal = None
    if (
        slot is not None
        and slot.current is not None
        and slot.current.bucket_name == name
        and slot.current.bucket_scope == scope
    ):
        bucket_proposal = slot.current

    return _render(
        request,
        "bucket.html",
        {
            "model": model,
            "place": _place(bucket.place, name),
            "later_url": f"/bucket/{quote(scope)}/{quote(name)}/later"
            + ("?empty=1" if not model.groups and not model.clusters else ""),
            "notice": notice,
            "list_error": list_read.error,
            "pane": pane_snapshot,
            "pane_split": pane_split,
            "pane_base": f"/bucket/{scope}/{name}/pane",
            "bucket_pane_key": key,
            "bucket_proposal": bucket_proposal,
            "proposal_verb_label": (
                _VERB_LABELS.get(bucket_proposal.verb, bucket_proposal.verb)
                if bucket_proposal is not None
                else None
            ),
        },
    )


def bucket_later(request: Request, scope: str, name: str, empty: int = 0) -> Response:
    """The bucket page's slow sections, fetched by the page after it has
    appeared: the "Routed here" archive, the count of replaced rules and the
    unreadable-records line, from `report --json` and `status --json` read at
    the same time. ``empty`` says the page showed its "Nothing is waiting"
    sentence, whose tail (the counts) this fills in. A failed report read
    shows the archive's own "unavailable" state, as before.

    After those two, ONE bucket read (no clusters) says whether the bucket
    exists and places and reads the archive's lessons; a bucket read that
    could not be made shows the archive as unavailable too, never empty."""
    home = _home(request)
    generation = _jobs_line_cache(request)["generation"]
    status_ran: list = []
    reads = _gather(
        request,
        report=lambda: _report_read(request),
        status=lambda: _read(request, "status", lambda: ledger.status(home), ran=status_ran),
    )
    report_read, status_read = reads["report"], reads["status"]
    if status_ran:
        _seed_header_status(request, status_read, generation)
    rows, archive_error = _archive_rows(report_read, name)
    archive_entries: list[dict] = []
    try:
        found = _bucket_page_read(
            request, scope, name, clusters=False,
            lesson_ids=[r["id"] for r in rows if isinstance(r.get("id"), str)])
    except ledger.ReadFailed as exc:
        archive_error = archive_error or str(exc) or "this bucket could not be read"
    else:
        if found is None:
            return Response(status_code=404)
        if archive_error is None:
            archive_entries = _archive_entries(rows, found.lessons, scope, name)
    # 09 §5 unreadable-record row: the skip-and-count line's number comes
    # from `status --json`'s per-bucket `unreadable` field -- never a
    # server-side ledger derivation. A failed/old-CLI read (absent field)
    # degrades to 0 (no line), never a crash.
    unreadable = 0
    if status_read.ok and status_read.data:
        for b in status_read.data.get("buckets", []):
            if b.get("bucket") == name and b.get("scope") == scope:
                unreadable = b.get("unreadable", 0)
                break
    return _render(
        request,
        "partials/bucket_later.html",
        {
            "archive": models.build_archive_rows(archive_entries, scope),
            "archive_error": archive_error,
            "replaced_here": _replaced_here(report_read, scope, name),
            "unreadable": unreadable,
            "empty": bool(empty),
        },
    )


# --------------------------------------------------------------------- Detail


def _detail_cache(request: Request) -> DetailPrefetchCache | None:
    return getattr(request.app.state, "detail_prefetch", None)


def _refresh_hub(request: Request) -> "ledger.RefreshHub | None":
    return getattr(request.app.state, "refresh_hub", None)


def detail_page(
    request: Request, record_id: str, background_tasks: BackgroundTasks, dest: str | None = None
) -> Response:
    """``dest`` (query, optional): see :func:`_pending_dest_override` —
    pane_close's redirect carries a cycled-but-unarmed destination
    forward through it; absent on every other entry to this route (a
    fresh navigation, a bookmark, the poll/SSE reload chokepoint), which
    is exactly when it must fall back to the record's own default."""
    home = _home(request)
    hub = _refresh_hub(request)
    generation = hub.generation if hub is not None else 0

    # Y-19 item 1: a warm hit skips every subprocess/file read below —
    # bundle is IDENTICAL in shape whether it came from the cache or a
    # fresh gather (same function produced it either way, P2-4). A miss
    # (never prefetched, or prefetched-then-invalidated) falls through to
    # the ordinary read exactly as before this amendment.
    cache = _detail_cache(request)
    bundle = cache.get(record_id, generation) if cache is not None else None
    if bundle is None:
        bundle = _gather_detail_bundle(home, record_id)
    if bundle is None:
        # An unknown id: no bucket holds it.
        return RedirectResponse(url=f"/?notice={NOTICE_NOT_FOUND}", status_code=303)
    location, record, item = bundle.location, bundle.record, bundle.item
    if record is None:
        # A located-but-unreadable record (any of the 09 §5 failure
        # classes): the same read gave its salvage layers, and the page is
        # the degraded salvage view (never a 500, never a silent "not
        # found" — 09 §5 unreadable row).
        return _render(
            request,
            "detail_degraded.html",
            {
                "salvage": bundle.salvage or ledger.SalvageRecord(record_id, location.path, None, None),
                "record_id": record_id,
                "bucket": location.bucket_name,
                "scope": location.scope,
                "place": _place(bundle.place, location.bucket_name),
            },
        )

    if record.status not in ("pending", "deferred"):
        # U-grad-ui §2.1 VIEWABLE: a resolved record renders — the old
        # 303-to-the-bucket-with-a-banner redirect (P1-9c) is deleted, not
        # widened, per the spec's own ruling: the thing that must be
        # gated is the ACTION (RESOLVED-VERBS, §2.3 — enforced by
        # `detail_resolved.html`'s own action bar (door 2) and by
        # action_bar.html's `{% if not evidence %}` guard (door 3)).
        # Code-gate MAJOR 1: the arm/confirm POST routes carry NO status
        # check of their own (§1.3 — measured: `action_arm`/`action_
        # confirm` validate only `verb not in _KNOWN_VERBS`). A
        # hand-crafted POST still dispatches `retire` against a
        # retired or rejected record — FW-51's territory, not closed
        # here. Never claim a third gate exists; there are two here.
        # (Spec §2.4 numbers three doors project-wide — this comment
        # is scoped to the two that are action gates in THIS code path,
        # not a claim that only two doors exist anywhere in the spec.)
        #
        # Y-13 clear-set (09 §4.5) still applies unchanged: the record
        # left pending, so any proposal slot held for it must not
        # survive. Criterion 4(b)'s ordering pin: this clear MUST run
        # BEFORE `record_proposal` is read below — a proposal captured
        # from a not-yet-cleared slot would still render as "waiting" on
        # a record that has already resolved (M19's regression target).
        slot = _proposal_slot(request)
        if slot is not None:
            slot.clear_for_record(record_id)
        record_proposal = None
        if slot is not None and slot.current is not None and slot.current.record_id == record_id:
            record_proposal = slot.current
        resolved_model = models.build_resolved_detail_model(
            record,
            title=item.get("title", ""),
            bucket=location.bucket_name,
            scope=location.scope,
            host_registered=bundle.host_registered,
            host_add_command=bundle.host_add_command,
        )
        return _render(
            request,
            "detail_resolved.html",
            {
                "model": resolved_model,
                "record_links": bundle.links,
                "place": _place(bundle.place, location.bucket_name),
                "record_id": record_id,
                "record_proposal": record_proposal,
                "proposal_verb_label": (
                    _VERB_LABELS.get(record_proposal.verb, record_proposal.verb)
                    if record_proposal is not None
                    else None
                ),
            },
        )

    model = models.build_detail_model(
        item,
        record,
        bundle.proposal,
        bundle.diff_text,
        bundle.proposal_raw_text,
        bundle.registry,
        proposal_error=bundle.proposal_error,
        bucket=location.bucket_name,
        scope=location.scope,
        host_registered=bundle.host_registered,
        host_add_command=bundle.host_add_command,
    )

    # See _pending_dest_override's docstring: restores a cycled-but-
    # unarmed destination pane_close's redirect carried forward, in
    # place of the record's own analyst-suggested default. A no-op
    # (`pending_dest is None`) on every ordinary render.
    pending_dest, pending_dest_note = _pending_dest_override(
        request, record_id, dest,
        known={"scope": location.scope, "rules_topic": _rules_topic_of(bundle.proposal)},
    )
    if pending_dest is not None:
        model = dataclass_replace(
            model, destination_default=pending_dest, destination_note=pending_dest_note
        )

    # 09 §2.4: Detail renders the iterate split whenever a pane session
    # (live OR just-ended) exists for THIS record; otherwise the plain
    # Iterate control (plus any persisted validate badge — 09 §4.3).
    # Deliberately NEVER cached (prefetch.py's docstring): live/in-memory
    # state is read fresh on every render regardless of the bundle's
    # cache/miss origin.
    manager = _pane_manager(request)
    pane_snapshot = manager.snapshot(record_id) if manager is not None else None
    pane_split = pane_snapshot is not None and pane_snapshot.state != pane.STATE_IDLE

    # Y-13: a pending proposal on THIS record renders in the standing
    # action-bar region (waiting or armed, from the server-held slot —
    # navigation never clears it, any in-scope render re-renders it).
    slot = _proposal_slot(request)
    record_proposal = None
    if slot is not None and slot.current is not None and slot.current.record_id == record_id:
        record_proposal = slot.current

    response = _render(
        request,
        "detail.html",
        {
            "model": model,
            "place": _place(bundle.place, location.bucket_name),
            "armed": None,
            "record_id": record_id,
            # FW-64 × the pane_close carry-forward. `?dest=` can ONLY be on
            # this URL because the human worked the (o) cycle control before
            # opening Iterate — pane_close is the sole producer and it only
            # sets it from the action bar's own field. So carrying the
            # destination back without carrying this fact recorded
            # `routing.by: analyst` for a destination the human personally
            # chose, which is precisely the dishonesty FW-64 existed to fix,
            # reintroduced through a different door. Two independently
            # correct changes, wrong in combination; caught by re-running the
            # suite after an auto-merge that had no textual conflict.
            "dest_touched": pending_dest is not None,
            "pane": pane_snapshot,
            "pane_split": pane_split,
            "pane_base": f"/record/{record_id}/pane",
            "record_proposal": record_proposal,
            "proposal_verb_label": (
                _VERB_LABELS.get(record_proposal.verb, record_proposal.verb)
                if record_proposal is not None
                else None
            ),
        },
    )

    # Y-19 item 1: warm the queue-walk's likely next hop — the exact
    # record next_record_url would land on if the human resolves THIS
    # one right now. Scheduled as a background task (FastAPI attaches it
    # below) so it never delays this page's own paint; explicitly
    # attached to the response rather than relied on to auto-attach,
    # since this route returns a Response object directly (FastAPI only
    # auto-attaches BackgroundTasks when it builds the Response itself).
    if cache is not None and hub is not None:
        next_id = bundle.next_id
        if next_id is not None:
            background_tasks.add_task(_warm_detail_prefetch, cache, hub, home, next_id)
            response.background = background_tasks

    return response


# ------------------------------------------------------------------- pane
#
# The iterate split's routes (task U6, 09 §2.4/§4.2). Every route swaps
# the SAME #pane-region-wrapper id via htmx (pane.html / pane_idle.html /
# pane_armed.html all render that one id), so start/send/interrupt/retry
# are interchangeable swap targets from the client's point of view. A
# missing pane_manager (before the orchestrator's one-line app.py wiring
# lands) degrades every route here to a 503 — never a 500 — per 09 §5's
# "adjudication never depends on any optional subsystem" invariant.

def _pane_not_wired() -> HTMLResponse:
    """A fresh response per call (never a shared module-level instance —
    Response objects are mutated in place by SecurityMiddleware's CSP
    header, and reusing one across concurrent requests is a footgun even
    when idempotent in practice)."""
    return HTMLResponse(
        "self-learn-ui: pane manager not wired — see pane.build_pane_manager()",
        status_code=503,
    )


@router.post("/record/{record_id}/pane/start", response_class=HTMLResponse)
async def pane_start(request: Request, record_id: str, force: bool = Form(False)) -> HTMLResponse:
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    outcome = await manager.start(record_id, force=force)
    if outcome == "armed":
        return _render(
            request,
            "partials/pane_armed.html",
            {"record_id": record_id, "blocked_by": manager.active_record_id},
        )
    snapshot = manager.snapshot(record_id)
    return _render(request, "partials/pane.html", {"record_id": record_id, "pane": snapshot})


@router.post("/record/{record_id}/pane/resume", response_class=HTMLResponse)
async def pane_resume(request: Request, record_id: str, force: bool = Form(False)) -> HTMLResponse:
    """U22 (Y-28 §5's Resume control, idle-region-only): reopens a
    persisted-but-not-live session. Same armed-prompt outcome as
    ``start`` when a DIFFERENT record is live; degrades to the idle
    region (never a 500) when the server-side §4e predicate refuses —
    defense in depth beneath the button's own ``resumable`` gating."""
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    outcome = await manager.resume(record_id, force=force)
    if outcome == "armed":
        return _render(
            request,
            "partials/pane_armed.html",
            {"record_id": record_id, "blocked_by": manager.active_record_id},
        )
    if outcome == "not-resumable":
        # No live session: the idle snapshot reads the lesson (its
        # resumable check), off the event loop.
        snapshot = await asyncio.to_thread(manager.snapshot, record_id)
        return _render(request, "partials/pane_idle.html", {"record_id": record_id, "pane": snapshot})
    snapshot = manager.snapshot(record_id)
    return _render(request, "partials/pane.html", {"record_id": record_id, "pane": snapshot})


@router.get("/record/{record_id}/pane/view", response_class=HTMLResponse)
def pane_view(request: Request, record_id: str) -> HTMLResponse:
    """U22 (Y-28 §5's View control): a read-only reconstruction of the
    persisted transcript, independent of any live session — swaps the
    SAME ``#pane-region-wrapper`` id (no new page region). Degrades to
    the idle region when nothing is persisted (a stale/raced click)."""
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    view = manager.view_snapshot(record_id)
    if view is None:
        snapshot = manager.snapshot(record_id)
        return _render(request, "partials/pane_idle.html", {"record_id": record_id, "pane": snapshot})
    return _render(request, "partials/pane.html", {"record_id": record_id, "pane": view})


@router.post("/record/{record_id}/pane/send", response_class=HTMLResponse)
async def pane_send(request: Request, record_id: str, text: str = Form(...)) -> HTMLResponse:
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    await manager.send(record_id, text)
    snapshot = manager.snapshot(record_id)
    return _render(request, "partials/pane.html", {"record_id": record_id, "pane": snapshot})


@router.post("/record/{record_id}/pane/interrupt", response_class=HTMLResponse)
async def pane_interrupt(request: Request, record_id: str) -> HTMLResponse:
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    await manager.interrupt(record_id)
    snapshot = manager.snapshot(record_id)
    return _render(request, "partials/pane.html", {"record_id": record_id, "pane": snapshot})


@router.post("/record/{record_id}/pane/retry", response_class=HTMLResponse)
async def pane_retry(request: Request, record_id: str) -> HTMLResponse:
    """``r`` on an errored/cap-hit pane (09 §5): the record's own ENDED
    session is cleared and a fresh one started — never forces past a
    DIFFERENT record's live session (that is the armed-prompt's job)."""
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    await manager.start(record_id)
    snapshot = manager.snapshot(record_id)
    return _render(request, "partials/pane.html", {"record_id": record_id, "pane": snapshot})


@router.post("/record/{record_id}/pane/close", response_class=HTMLResponse)
async def pane_close(request: Request, record_id: str, dest: str | None = Form(None)) -> Response:
    """``q`` (09 §2.4). U22 (Y-28 §4c) reworked this from a hard discard
    to a park-to-disk: the live session tears down and returns to full
    (non-split) Detail exactly as before, but the transcript now
    survives on disk — the next Iterate open shows the collapsed
    prior-conversation card (§5) instead of a bare prompt.

    ``dest`` (Form, optional): a UI-walk defect fix — this full-page
    redirect re-renders the standing action bar from the record's own
    default, silently reverting a cycled-but-unarmed destination that
    lived only in that bar's hidden field (pane.html's close button now
    `hx-include`s it). Threaded onto the redirect's OWN query string
    (never a session — see _pending_dest_override, detail_page's
    GET-side half of this fix) so it survives the navigation the same
    way this module's other ephemeral, non-ledger notices do."""
    manager = _pane_manager(request)
    if manager is not None:
        await manager.close(record_id)
    resp = Response(status_code=200)
    suffix = _queue_suffix(request)
    redirect = f"/record/{record_id}{suffix}"
    if dest:
        redirect += ("&" if suffix else "?") + f"dest={quote(dest, safe='')}"
    resp.headers["HX-Redirect"] = redirect
    return resp


@router.get("/record/{record_id}/pane/panel", response_class=HTMLResponse)
def pane_panel(request: Request, record_id: str) -> HTMLResponse:
    """Re-render the pane region from CURRENT state with no side effect —
    the armed prompt's Cancel control lands here."""
    manager = _pane_manager(request)
    snapshot = manager.snapshot(record_id) if manager is not None else None
    if snapshot is not None and snapshot.state != pane.STATE_IDLE:
        return _render(request, "partials/pane.html", {"record_id": record_id, "pane": snapshot})
    return _render(request, "partials/pane_idle.html", {"record_id": record_id, "pane": snapshot})


# --------------------------------------------------------------- worker


@router.post("/worker/kick")
async def worker_kick(request: Request) -> Response:
    """09 §11 Y-19 item 2 (survey P2a): the missing symmetric affordance
    to :func:`mine_run` below — the M2 proposal drafter had NO UI trigger
    at all before this route (the survey's "single most surprising
    finding"). Same pattern as ``mine_run``: no arm-then-confirm ceremony
    (this is ``worker kick``, the idempotent-by-construction trigger — see
    below — never a resolution verb), a forced front-scope refresh so the
    status strip's ``worker: …`` label and the bucket table's
    ``unanalyzed`` counts update as proposals land, an ``HX-Redirect``
    back to Front.

    UNLIKE ``mine_run``, this does NOT hold the server resident for the
    whole analysis pass (Y-14 — ``mine run`` "executes immediately", 12
    §"R2"/08 §7.1, so THAT await genuinely spans the whole mining run;
    ``worker kick`` is a different verb): per 08 §7.1, ``self-learn
    worker kick`` touches ``worker.dirty``, takes ``worker.spawn.lock``,
    and — unless a coalescing window is already open — ``setsid``-spawns
    the real ``worker run --coalesce`` DETACHED before returning. The
    subprocess this route awaits is that short-lived kick, not the
    worker's own run, so this request's in-flight window is the kick's
    own runtime (milliseconds to the flock, no model call in it at all);
    the detached worker keeps analyzing — and can itself outlive an
    idle-exit — long after this request and even this server process are
    gone. This is exactly the "detached spawn, not an in-process await"
    posture the parallel affordance needs.

    Double-click safety is CLI-owned, not button-owned — mirroring
    ``mine_run``'s own template, which carries no client-side guard
    either (10 §1 "Verb runner" row's one-subprocess-at-a-time
    serialization is the only brace either button gets from THIS layer).
    ``worker.kick()``'s own flock + ``worker.window`` pid file absorb a
    second kick landing while a window is already open — the CLI
    documents the outcomes as ``spawned`` \\| ``absorbed-window`` \\|
    ``absorbed-race`` \\| ``disabled``; two rapid clicks can produce AT
    MOST one spawned worker, never two, by construction in the CLI layer
    this route calls into unchanged.

    UI-walk defect fix: "Force run" gave no perceptible feedback — the
    button posted, the page redirected, and nothing in between told a
    human anything happened. This EXTENDS the S-20 in-flight machinery
    (the keyed `applying` Map app.js already carries for the three
    verb-confirm routes) rather than inventing a second mechanism —
    `_publish_applying` is the exact same helper those routes call, the
    exact same envelope shape, the exact same client-side Map. There is
    no per-record id for a worker kick, so "worker"/"kick" fill the
    verb/id slots the same way a record's own verb/record_id would — the
    applying strip renders "applying — worker → kick" for this request's
    own in-flight window (per the docstring above, that window is the
    kick subprocess only, milliseconds; the detached ``worker run
    --coalesce`` it spawns is NOT covered, by design — S-20's R-1
    posture stands: no claim about that longer-running work's own
    latency)."""
    runner = request.app.state.runner
    await _publish_applying(request, "worker", "kick", "start")
    result = await runner.run(["worker", "kick"])
    await _publish_applying(
        request, "worker", "kick", "done" if result.ok or result.held else "error"
    )
    # FW-76 §2.2: on failure, do NOT erase what was just published —
    # no forced refresh, no redirect. Both buttons carry hx-swap="none"
    # (index.html), so a body-less 200 swaps nothing and the human stays
    # on the page they clicked from, with the applying strip's failed
    # entry rendered. The success path below is byte-for-byte unchanged.
    # U0 (gate B1): a `held` result (EXIT_HELD, 10) is a completed run
    # with nothing to show — not a failure — so it takes the SAME path
    # as `ok`, not this FW-76 error leg.
    if not result.ok and not result.held:
        return Response(status_code=200)
    _force_refresh(request, "front")
    resp = Response(status_code=200)
    resp.headers["HX-Redirect"] = "/"
    return resp


# ---------------------------------------------------------------- miner


@router.post("/mine/run")
async def mine_run(request: Request) -> Response:
    """09 §11 Y-5's ONE miner action (R3's one-action pin): force a
    mining pass. No arm-then-confirm ceremony — the miner run is
    idempotent/non-destructive (unlike route/reject/defer/retire,
    which is why THOSE verbs get the arm dance and this doesn't).

    UI-walk defect fix: same "Force run" perceptibility gap as
    ``worker_kick`` above, same fix — EXTEND the S-20 `applying` Map
    machinery rather than duplicate it. UNLIKE ``worker_kick``, this
    await genuinely spans the whole mining pass (the docstring above:
    "the miner run is ... force a mining pass", 12 §"R2"/08 §7.1 — "mine
    run" executes immediately, in-process), so the in-flight window this
    reports is the pass's real duration, not a detached kick's."""
    runner = request.app.state.runner
    await _publish_applying(request, "mine", "run", "start")
    result = await runner.run(["mine", "run", "--trigger", "manual"])
    await _publish_applying(
        request, "mine", "run", "done" if result.ok or result.held else "error"
    )
    # FW-76 §2.2: mirrors worker_kick's failure leg above — no forced
    # refresh, no redirect, on `not result.ok and not result.held`. See
    # that comment (U0, gate B1: a `held` result is nothing-to-do, not
    # a failure).
    if not result.ok and not result.held:
        return Response(status_code=200)
    _force_refresh(request, "front")
    resp = Response(status_code=200)
    resp.headers["HX-Redirect"] = "/"
    return resp


@router.post("/mine/near-miss/promote")
async def mine_near_miss_promote(
    request: Request, run_id: str = Form(...), index: int = Form(...)
) -> Response:
    """09 §11 Y-24 §2.3 — the ONE near-miss action. The body is only a
    coordinate (run-id + outcome index); the server RE-READS the
    snippet from a FRESH `mine status --json` (server truth, never a
    client-supplied body — mirrors the Y-18 rehome re-resolve) and
    rejects a non-promotable index outright (400): a drill row can never
    offer a Promote control the endpoint would then accept from a stale
    or tampered post, because both read the identical `promotable` flag.
    No arm-then-confirm ceremony (matches `/mine/run`/`/worker/kick` —
    the tap IS the confirmation; `teach` is the human-capture writer with
    its own full scan/field-cap/pending-gate discipline)."""
    home = _home(request)
    mine_read = ledger.mine_status(home)
    run = None
    if mine_read.ok and mine_read.data:
        run = next(
            (r for r in (mine_read.data.get("runs") or []) if r.get("run_id") == run_id),
            None,
        )
    outcomes = (run or {}).get("outcomes") or []
    outcome = outcomes[index] if 0 <= index < len(outcomes) else None
    if outcome is None or not outcome.get("promotable"):
        return HTMLResponse("that near-miss is not promotable", status_code=400)
    argv = near_miss_teach_argv(outcome.get("snippet") or {}, outcome.get("origin"))
    if argv is None:
        return HTMLResponse("that near-miss is not promotable", status_code=400)
    runner = request.app.state.runner
    await runner.run(argv)
    _force_refresh(request, "front")
    resp = Response(status_code=200)
    resp.headers["HX-Redirect"] = "/"
    return resp


# -------------------------------------------------------------------- Report


#: A filter or "show all" request from the Health page's own htmx form
#: re-arranges what the page already showed, so it may reuse the page's
#: reads for this long (gate r2 m-1) -- longer than the 30 s the shared read
#: cache gives other pages, but still only while the ledger's state is
#: unchanged (a write drops them). The page's own first load reads through
#: the shared cache at its ordinary expiry.
_REPORT_CACHE_TTL = 300.0


def _deferred_titles(request: Request, report: Any) -> dict[str, str]:
    """Each deferred lesson's own words (`report --json`'s `deferred[]`
    carries only its id): the first line of its Trigger or Fact, every
    lesson read in ONE read (remembered while the ledger is unchanged:
    `_lessons_read`). A read that could not be made gives no titles (each
    row then says its text could not be read; the page acts on nothing)."""
    titles: dict[str, str] = {}
    rows = report.get("deferred") if isinstance(report, dict) else None
    ids = [row.get("id") for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict)]
    try:
        found = _lessons_read(request, [i for i in ids if isinstance(i, str)], records=True)
    except ledger.ReadFailed:
        return titles
    for rid, entry in found.items():
        record = entry.record if entry is not None else None
        if record is not None:
            titles[rid] = ledger.record_title(record)
    return titles


def _report_url(q: str, show_all: bool) -> str:
    params = []
    if show_all:
        params.append("all=1")
    if q:
        params.append(f"q={quote(q)}")
    return "/report" + ("?" + "&".join(params) if params else "")


def _health_ctx(request: Request, *, ttl: float | None) -> dict[str, Any]:
    """The Health page's body context: `report --json` and `status --json`
    (read at the same time, through the shared cache) arranged by
    :func:`health.build_health`. *ttl* overrides the cache's expiry for the
    page's own filter requests."""
    home = _home(request)
    generation = _jobs_line_cache(request)["generation"]
    status_ran: list = []
    reads = _gather(
        request,
        report=lambda: _read(request, "report", lambda: ledger.report(home), ttl=ttl),
        status=lambda: _read(request, "status", lambda: ledger.status(home), ttl=ttl, ran=status_ran),
    )
    report_read, status_read = reads["report"], reads["status"]
    if status_ran:  # a remembered read (a filter) must not re-seed an older status
        _seed_header_status(request, status_read, generation)
    status_data = status_read.data if status_read.ok and isinstance(status_read.data, dict) else {}
    q = request.query_params.get("q", "").strip()
    show_all = request.query_params.get("all", "") not in ("", "0")
    model = health.build_health(
        report_read.data,
        status_data.get("metrics"),
        status_data.get("supply_mix"),
        status_data.get("buckets"),
        query=q,
        show_all=show_all,
        titles=_deferred_titles(request, report_read.data),
    )
    return {
        "report": report_read.data,
        "report_error": report_read.error,
        "health": model,
        "status_error": status_read.error,
        "usage": _usage_ctx(report_read.data),
    }


def report_page(request: Request) -> HTMLResponse:
    """The Health page (humane lane 2, 09 §2.7): `report --json` and
    `status --json`'s counted facts, arranged in a person's words by
    :func:`health.build_health` -- tiles, three charts, a table of the
    rules in use by their own text. `?q=` filters that table on the
    server through the page's htmx form, `?all=1` lifts its row limit.

    A full page load answers at once with a shell that fetches its own body
    (`GET /report/body`, below) after it has appeared; a request from the
    page's htmx form, or a history restore, gets the whole page with its
    body, from the reads the page already made."""
    _note_reload(request)
    is_htmx = request.headers.get("HX-Request") == "true"
    restoring = request.headers.get("HX-History-Restore-Request") == "true"
    if not is_htmx:
        query = request.url.query
        return _render(request, "report.html", {"lazy": True, "lazy_query": f"?{query}" if query else ""})
    response = _render(request, "report.html", _health_ctx(request, ttl=_REPORT_CACHE_TTL))
    if not restoring:
        q = request.query_params.get("q", "").strip()
        show_all = request.query_params.get("all", "") not in ("", "0")
        # the address bar shows the clean form: no empty `?q=` after a cleared box
        response.headers["HX-Push-Url"] = _report_url(q, show_all)
    return response


def report_body(request: Request) -> HTMLResponse:
    """The Health page's body, fetched by the shell after it appeared. A
    failed read comes back as the body's own error strip (nothing else
    about the page is affected); the shell's script shows its own error and
    a retry for a request that fails outright."""
    return _render(request, "partials/health_body.html", _health_ctx(request, ttl=None))


# ---------------------------------------------------------------- settings
#
# U-settings Phase 2 (the settings page, sitting on the Phase 1 registry):
# one table per section (worker/miner/analyst/sdk/serve/ledger), rendering
# `self-learn config get --json`'s own rows verbatim -- 09 §3's rule for
# this app applies here exactly as it does to `/report`: no derived
# numbers this module computes itself, only what the CLI already
# resolved. Tier A rows POST to `/settings/set`, which builds the CLI's
# own argv and runs it through the SAME `VerbRunner` seam every other
# write in this app uses (never a second mutation path).


@router.post("/settings/set", response_class=HTMLResponse)
async def settings_set(
    request: Request, name: str = Form(...), value: str = Form(...)
) -> Response:
    """Builds `["config", "set", NAME, "--json", "--", VALUE]` and runs
    it through the runner seam -- never a second mutation path.

    NIT-1 (code-gate review r2 2026-09-02): VALUE sits after a `--`
    separator (with `--json` placed BEFORE it, since argparse stops
    recognizing flags once `--` appears) so a posted value beginning
    with `-` (e.g. `ledger.actor=-alex`) can never be swallowed by
    argparse's own "looks like a flag" matching -- the CLI's own
    `_swallowed_config_set_value` pre-check (`cli.py`) never even fires
    on an argv shape that already carries `--`. Before this, the CLI's
    refusal for that shape ("put `--` before it, e.g. `self-learn
    config set NAME -- -alex`") is terminal advice with no meaning on a
    web form, and it was reaching this row's error strip verbatim. A
    CLI user invoking `config set` directly still gets that hint --
    only THIS route's own argv construction changed.

    Server-side tier enforcement (Y-17 pattern: posted bits only ever
    WEAKEN what runs, never strengthen it): the template renders no
    editor for a tier-C row, but that alone is not enforcement -- a
    forged POST for `worker.autokick`/`miner.autokick` (the spawn-
    containment kill switches, `settings.py`'s own tier ruling) must
    refuse here too, read fresh from the CLI's own `tier` field for the
    posted name, never a name list hardcoded in this module (the one
    place a drifted copy could quietly re-open the boundary)."""
    home = _home(request)
    settings_read = await run_in_threadpool(ledger.settings, home)
    if not settings_read.ok or not settings_read.data:
        return HTMLResponse(settings_read.error or "settings unavailable", status_code=503)
    current = next((r for r in settings_read.data if r["name"] == name), None)
    if current is None:
        return HTMLResponse(f"unknown setting {name!r}", status_code=404)
    if current["tier"] != "A":
        return HTMLResponse(
            f"{name} is tier C (a boundary, not a preference) -- read-only in "
            "the UI; set it with the CLI verb instead",
            status_code=400,
        )

    runner = request.app.state.runner
    result = await runner.run(["config", "set", name, "--json", "--", value])
    if result.ok and result.evidence is not None:
        row = result.evidence
    else:
        # The verb refused (a malformed value, a dirty config.yaml, ...):
        # re-render the row from what this handler already read, plus
        # the verb's own stderr -- the row must still render SOMETHING
        # (never a blank swap), never the client's unvalidated posted
        # value.
        #
        # MAJOR-1 (code-gate review r1 2026-09-01): `config set` used to
        # be reachable with an UNCAUGHT Python exception on a malformed
        # `config.yaml` (a scalar section, an unparseable file, a
        # non-mapping top level, a mid-walk scalar) -- Python's own
        # traceback (absolute repo paths included) landed here VERBATIM,
        # painted straight into this row's error strip. `cli.py`'s
        # `_cmd_config` now catches that family and prints one clean
        # sentence instead, so ordinarily `stderr` is already safe -- this
        # is belt-and-suspenders: if stderr EVER again looks like a
        # Python traceback, render a generic refusal instead of
        # forwarding raw internals to a browser.
        row = dict(current)
        stderr = result.stderr or ""
        if "Traceback (most recent call last)" in stderr:
            row["error"] = f"self-learn config set {name} failed (internal error -- check server logs)"
        else:
            # MINOR-2 (code-gate review r2 2026-09-02): this used to
            # forward `stderr` WHOLE -- on a malformed config.yaml the
            # CLI's read path also warns once per OTHER known setting
            # it resolves on the way (two of which, `miner.enabled`/
            # `miner.autokick`, come from `_main`'s miner-watchdog
            # tick, a path this page's user never invoked), so the row
            # could carry ~24 lines in one `<td>` above the actual
            # refusal. `cli.py`'s `_cmd_config` refusal branches all
            # print starting with `self-learn config set:` (this route
            # only ever runs `config set`) -- trim to that marker
            # onward. No diagnostic content is lost: the refusal
            # sentence already carries the full detail (e.g. the
            # unparseable case's ruamel error, line and column
            # included); only the OTHER settings' repeated warnings
            # above it are dropped.
            marker = "self-learn config set:"
            idx = stderr.find(marker)
            trimmed = stderr[idx:].strip() if idx != -1 else stderr
            row["error"] = trimmed or f"self-learn config set {name} failed"
    saved = bool(result.ok and result.evidence is not None)
    return _render(
        request,
        "partials/settings_row.html",
        {
            "row": settings_view.decorate(row),
            "saved": saved,
            "class_options": settings_view.class_options(),
        },
    )


# ------------------------------------------------------------------ cluster


def cluster_expand(request: Request, scope: str, name: str, cluster_id: str) -> HTMLResponse:
    home = _home(request)
    bucket = _find_bucket(home, scope, name)
    if bucket is None:
        return HTMLResponse("<p>bucket not found</p>", status_code=404)
    clusters = bucket.clusters
    cluster = next((c for c in clusters if c.get("cluster_id") == cluster_id), None)
    if cluster is None:
        return HTMLResponse("<p>cluster not found</p>", status_code=404)
    return _render(
        request,
        "partials/cluster_expanded.html",
        {"cluster": cluster, "scope": scope, "name": name},
    )


# --------------------------------------------------------------- action bar
#
# ONE partial (templates/partials/action_bar.html) renders every action
# bar "kind" in the app — Detail's/a Bucket row's full quad (route/
# reject/defer/retire — 09 §1: "also usable on a Bucket row"), a Y-4
# holding row's t/c pair, a Y-6 followup row's single done action, and a
# post-route Y-8 contradicts-edge offer. ARMED rendering is verb-agnostic
# (verb/id/destination/note-presence — 09 §1) so the branch is shared;
# UNARMED rendering branches on `kind` because each context's trigger set
# differs. `dom_id` disambiguates multiple action bars on one page
# (Bucket has one per row; a contradicts offer has one per edge).


def _dom_id(kind: str, record_id: str, target: str | None) -> str:
    if kind == "contradicts" and target:
        return f"action-bar-{record_id}-{_slug(target)}"
    return f"action-bar-{record_id}"


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in text)


def _unarmed_context(
    *,
    kind: str,
    record_id: str,
    dest: str | None,
    event: str | None,
    target: str | None,
    already_canon: bool = False,
    scope: str = "user",
    evidence: dict[str, Any] | None = None,
    dest_touched: bool = False,
    rules_topic: str | None = None,
) -> dict[str, Any]:
    return {
        "armed": None,
        # U20 §2.2: set only by action_confirm's failure leg (and the
        # commit-drift arm/disarm/confirm routes themselves) — every
        # OTHER caller of this helper (Front/Bucket/Detail GETs, ordinary
        # disarm, cycle-destination) has no error to attach a button to.
        "commit_drift": None,
        # Resolution-evidence unit (§2.2): set by action_confirm's,
        # proposal_confirm's AND commit_drift_confirm's success legs for
        # route/reject/defer/retire — every other caller leaves this
        # `None`, which is what lets action_bar.html's final quad branch
        # keep rendering for them.
        #
        # commit_drift_confirm joined 2026-07-26 (W3-F1, the fifth
        # redirect site). This comment named two setters while three
        # existed for the length of that gap; a comment that enumerates
        # its callers drifts exactly like a test that enumerates its
        # sites, which is what hid W3-F1 in the first place.
        "evidence": evidence,
        "kind": kind,
        "record_id": record_id,
        "dom_id": _dom_id(kind, record_id, target),
        "dest": dest,
        # The scope-correction note (09 §2.3 as amended 2026-07-18) is
        # threaded only at initial page render, like already_canon below
        # — a round-trip drops the explanation, never the correction:
        # `dest` itself is always a scope-valid value on every path.
        "dest_note": None,
        # FW-64: has the human EVER deliberately picked a destination on
        # this bar (the `o`-cycle control), as opposed to `dest` merely
        # holding the analyst's own (possibly scope-corrected) proposal?
        # False at initial page render and reset to False by nothing —
        # it flips true exactly once, in `action_cycle_destination`, and
        # stays true through disarm/re-arm/a failed confirm's re-render
        # so a retry can never silently lose the human's own choice. This
        # is a POSITIVE fact tracked at the point of action, never a
        # `dest`-value comparison against the (possibly stale, per the
        # spec's own warning) proposal sibling — cycling back to the
        # same value the analyst proposed is still a human choice.
        "dest_touched": dest_touched,
        "event": event,
        "target": target,
        # P1-9b: `g` is always available, highlighted (affordance, not
        # qualification logic) when already_canon is set. Threaded only
        # at initial page render (bucket/detail GET) — arm/disarm/cycle
        # round-trips default it to False, a harmless conservative
        # degradation since the highlight is cosmetic, never a gate.
        "already_canon": already_canon,
        # F5-1 (feedback round 5, U19 §1.2 gate M1): the server-signaled
        # singleton-cycle no-op — action_bar.html renders the cycle
        # control without data-key-action when this has exactly one
        # element. `scope` defaults to the everywhere-valid "user" so an
        # un-threaded caller degrades to the same singleton the ledger's
        # own unlocatable-record fallback uses (never a wider cycle than
        # the record's actual scope could ever produce).
        "destination_cycle": models.destination_cycle_for(scope, rules_topic),
        # A1 (O-2 c / P-A12): every caller of this helper already resolves
        # `scope` to compute destination_cycle above — action_bar.html's
        # cycle button ALSO needs it in the template namespace itself
        # (destination_label(dest, scope) / destination_path(scope)) so
        # the claude-md gloss stays honest on the POST-rendered fragment
        # paths (cycle-destination, disarm, failed-confirm, commit-drift
        # arm/disarm), not just the two GET-page {% with %} include sites
        # (detail.html/bucket.html) O-2 c named. Without this the label
        # silently degrades to the scope-blind default (F5-9's own
        # graceful-fallback pin) on every one of those re-renders — the
        # exact F-1 mislabel this spec closes.
        "scope": scope,
    }


def _armed_context(
    *,
    kind: str,
    record_id: str,
    verb: str,
    dest: str | None,
    collapse: str | None,
    note: str | None,
    until: str | None,
    event: str | None,
    tolerate: bool,
    target: str | None,
    dest_touched: bool = False,
    scope: str | None = None,
    why: str | None = None,
    covered_by: str | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "dom_id": _dom_id(kind, record_id, target),
        # An armed bar never carries evidence — set for template shape
        # consistency (every action_bar.html render defines the key).
        "evidence": None,
        # U-demand-user §3.3(e) item 2 / D3: the armed bar's destination
        # gloss (action_bar.html's ``armed.dest | destination_label``)
        # needs a scope — without this key the gloss falls through to
        # `_GROUP_LABELS["claude-md"]` and renders "Project instructions"
        # on a USER-scope record: a confidently WRONG scope at the
        # moment of commitment, strictly worse than the raw token it
        # replaces. `action_arm` computes this the same ledger-truth way
        # every unarmed site already does (:func:`_record_scope`).
        "scope": scope,
        "armed": {
            "record_id": record_id,
            "verb": verb,
            "verb_label": _VERB_LABELS.get(verb, verb),
            "dest": dest,
            "collapse": collapse,
            "note": note,
            "note_present": bool(note),
            "until": until,
            "event": event,
            "tolerate": tolerate,
            "target": target,
            "why": why,
            "covered_by": covered_by,
            "show_note_hint": verb == "reject" and not note,
            # FW-64: carried through to the confirm form as a hidden
            # field, same discipline as every other armed.* value here
            # (displayed == armed == executed) — see _unarmed_context's
            # `dest_touched` for what it means.
            "dest_touched": dest_touched,
        },
        "disarm_vals": {
            "kind": kind,
            "dest": dest,
            "event": event,
            "target": target,
            "dest_touched": dest_touched,
        },
    }


# ------------------------------------------------ resolution evidence (§2)
#
# The evidence surface is scoped to exactly the four verbs the CLI's
# `--json` envelope covers (§2.1) — never confirm-recurrence/link-
# contradicts/followup-done, which stay on the pre-existing
# HX-Redirect (unchanged, out of scope: they carry no envelope at all,
# `RunResult.evidence` is always `None` for them by construction).
_EVIDENCE_VERBS = frozenset({"route", "reject", "defer", "retire"})

#: The envelope keys (§2.1) copied verbatim into the render context —
#: never renamed, never reshaped; action_bar.html/evidence.html do the
#: human formatting (§3.1's own doctrine).
_EVIDENCE_FIELDS = (
    "canon_path",
    "host_commit_sha",
    "ledger_paths",
    "destination",
    "variant",
    "deferred_until",
    "warnings",
    "created",
    "outcome_state",
    "budget",
    "pushed",
    "host_pushed",
)


def _evidence_ctx(
    *,
    verb: str,
    record_id: str,
    run_result: runner.RunResult,
    next_url: str | None,
    bucket_url: str | None,
) -> dict[str, Any]:
    """§2.2/§3.2's success-leg content. Degrades to a bare
    acknowledgement (never silence, §3.1) when ``run_result.evidence`` is
    ``None`` — a malformed/truncated envelope on an already-successful
    exit status; the resolution still happened, only the DETAIL rendering
    degrades. Every field not present on a degraded envelope reads
    ``None``/``[]`` rather than raising, so the template branches
    uniformly regardless of which case it is."""
    envelope = run_result.evidence
    ctx: dict[str, Any] = {
        "action": verb,
        "record_id": record_id,
        "degraded": envelope is None,
        "next_url": next_url,
        "bucket_url": bucket_url,
        # U-grad-ui §6.2 (superseding the old Code-gate finding 2
        # rationale, now FALSE): `/record/{id}` no longer redirects for a
        # resolved record — `detail_page`'s GET renders the VIEWABLE
        # resolved template instead (§2.1). So `route`/`reject`/`retire`
        # COULD now honestly offer "View the record" here. This link
        # stays omitted for them anyway — deliberately, not by omission:
        # wiring it is a behaviour change to a success-leg surface shipped
        # six days before this unit, and §6.2 scopes this unit to
        # correcting the comment, not the behaviour. `defer` is unaffected
        # either way — it never redirected (the record stays "deferred",
        # still viewable) and keeps its real link exactly as before.
        "record_url": f"/record/{record_id}" if verb == "defer" else None,
    }
    for name in _EVIDENCE_FIELDS:
        ctx[name] = envelope.get(name) if envelope is not None else None
    if ctx["warnings"] is None:
        ctx["warnings"] = []
    if ctx["ledger_paths"] is None:
        ctx["ledger_paths"] = []
    return ctx


@router.post("/record/{record_id}/action/arm", response_class=HTMLResponse)
def action_arm(
    request: Request,
    record_id: str,
    verb: str = Form(...),
    kind: str = Form("detail"),
    dest: str | None = Form(None),
    collapse: str | None = Form(None),
    note: str | None = Form(None),
    until: str | None = Form(None),
    event: str | None = Form(None),
    tolerate: bool = Form(False),
    target: str | None = Form(None),
    dest_touched: bool = Form(False),
    why: str | None = Form(None),
    covered_by: str | None = Form(None),
) -> HTMLResponse:
    if verb not in _KNOWN_VERBS:
        return HTMLResponse("unknown verb", status_code=400)
    # D3 (§3.3(e) item 2): the same ledger-truth lookup every unarmed
    # site already performs — the armed bar's destination gloss cannot
    # degrade safely without it (see _armed_context's own comment).
    ctx = _armed_context(
        kind=kind,
        record_id=record_id,
        verb=verb,
        dest=dest or None,
        collapse=collapse or None,
        note=note or None,
        until=until or None,
        event=event or None,
        tolerate=tolerate,
        target=target or None,
        dest_touched=dest_touched,
        scope=_record_scope(request, record_id),
        why=why or None,
        covered_by=covered_by or None,
    )
    return _render(request, "partials/action_bar.html", ctx)


def _record_scope(request: Request, record_id: str) -> str:
    """Scope from the ledger, never a client field — shared by every site
    that needs a record's scope to compute either a scope-corrected dest
    (:func:`_scope_corrected_dest`) or its destination cycle (F5-1,
    feedback round 5, U19 §1.2 gate M1). An unlocatable record degrades
    to "user" — its cycle is the everywhere-valid claude-md singleton, so
    even this fallback can never offer a destination the CLI would
    refuse on scope. A read that could not be made raises
    :class:`ledger.ReadFailed` (never "user" by guess)."""
    location = ledger.locate_record(_home(request), record_id)
    return location.scope if location is not None else "user"


def _rules_topic_of(proposal: dict | None) -> str | None:
    """U-demand-user §3.4: the record's own analyst-proposed rules topic,
    iff its proposal names ``destination: claude-md`` and ``variant:
    rules``; ``None`` on any miss, an unreadable/unparseable proposal, or
    an unlocatable record. Threads the per-record `o`-cycle through every
    POST-rendered unarmed action bar (§3.4's blocker fix) — without it
    the cycle reverts to the scope-level set on every re-render,
    stranding a human who cycled onto the pathed dest with the bar lying
    about why. From the ledger, never a client field."""
    if proposal is None:
        return None
    if proposal.get("destination") != "claude-md" or proposal.get("variant") != "rules":
        return None
    topic = proposal.get("rules_topic")
    return topic if isinstance(topic, str) and topic else None


def _known_of(entry: "ledger.LessonEntry | None") -> dict[str, Any]:
    """``{"scope": ..., "rules_topic": ...}``, the two keyword arguments
    every unarmed action bar takes, from a lesson read the caller already
    made with its proposal. An unlocatable record is "user" with no topic
    (see :func:`_record_scope`)."""
    if entry is None:
        return {"scope": "user", "rules_topic": None}
    return {"scope": entry.location.scope, "rules_topic": _rules_topic_of(entry.proposal)}


def _scope_and_topic(request: Request, record_id: str) -> dict[str, Any]:
    """:func:`_known_of` from ONE read of its own (`ledger.lesson` with
    the proposal), for a handler that has read nothing else about the
    lesson. :class:`ledger.ReadFailed` when the read could not be made."""
    return _known_of(ledger.lesson(_home(request), record_id, proposals=True))


def _scope_corrected_dest(
    request: Request, record_id: str, dest: str | None, *, known: dict[str, Any] | None = None
) -> str | None:
    """Client-echoed dest values re-enter ARMABLE renders (disarm, a
    failed confirm's re-render) — re-derive validity server-side so
    every unarmed bar's hidden field is scope-valid by construction,
    never by trusting the echo (review 2026-07-18 F2). Scope from the
    ledger, never a client field; the corrected value is what renders
    AND arms (displayed == armed == executed).

    U-demand-user §3.3(d')/F3: after correction, a QUALIFIED value is
    kept only when its topic equals the record's OWN proposed topic
    (:func:`_rules_topic_of`) — never by trusting the echo. A
    hand-crafted POST naming a topic the record never proposed falls
    back to the scope's cycle[0], exactly like any other scope-invalid
    suggestion, rather than reaching the route verb and creating a
    topic file the record never proposed.

    *known*: the ``{scope, rules_topic}`` the handler already read
    (:func:`_known_of`); without it, one read of its own."""
    if known is None:
        known = _scope_and_topic(request, record_id)
    scope = known["scope"]
    corrected, _note = models.correct_destination(scope, dest or None)
    variant, rules_topic = models.parse_variant_qualifier(corrected)
    if variant == "rules" and rules_topic != known["rules_topic"]:
        return models.destinations_for_scope(scope)[0]
    return corrected


def _pending_dest_override(
    request: Request, record_id: str, dest: str | None, *, known: dict[str, Any] | None = None
) -> tuple[str | None, str | None]:
    """Live-walker defect: the unarmed bar's cycled-but-unarmed
    destination lives ONLY in that bar's hidden field (action_bar.html's
    ``<input type="hidden" name="dest">``) — no ledger file, no server
    session, nothing 09 §3's "no state that isn't a file" would call
    state. `pane_close`'s full-page ``HX-Redirect`` (unlike every other
    pane route, which targets ``#pane-region-wrapper`` alone) re-renders
    the WHOLE Detail page, including that bar, from the record's own
    analyst-suggested default — silently reverting a cycle the human
    made before ever touching Iterate, with no warning it happened.

    The fix carries the pending value the SAME way this module already
    carries ephemeral, non-ledger UI chrome across a redirect — a
    query-string flag (see NOTICE_* above) — never a session/cookie.
    `pane_close` threads the bar's own echoed `dest` onto its redirect's
    query string; this is `detail_page`'s GET-side half, reusing
    :func:`_scope_corrected_dest`'s exact re-validation (never trusting
    the echo — a concurrent rehome mid-Iterate could have changed the
    record's scope under it) rather than `correct_destination` directly,
    because that function's own note text says "the analyst suggested
    ...", which would misattribute a human's own restored choice to the
    analyst. A scope-corrected restore returns no note (matches an
    ordinary cycle's silence); an actually-corrected one explains why in
    the human's own words, never the analyst's. *known*: as for
    :func:`_scope_corrected_dest` (the lesson page passes what its own
    read gave)."""
    if not dest:
        return None, None
    corrected = _scope_corrected_dest(request, record_id, dest, known=known)
    if corrected is None:
        return None, None
    if corrected == dest:
        return corrected, None
    return corrected, (
        f"your selection ({dest}) no longer fits this scope "
        f"— corrected to {corrected}"
    )


@router.post("/record/{record_id}/action/disarm", response_class=HTMLResponse)
def action_disarm(
    request: Request,
    record_id: str,
    kind: str = Form("detail"),
    dest: str | None = Form(None),
    event: str | None = Form(None),
    target: str | None = Form(None),
    dest_touched: bool = Form(False),
) -> HTMLResponse:
    known = _scope_and_topic(request, record_id)  # one read for both uses
    dest = _scope_corrected_dest(request, record_id, dest, known=known)
    ctx = _unarmed_context(
        kind=kind,
        record_id=record_id,
        dest=dest,
        event=event,
        target=target,
        **known,
        dest_touched=dest_touched,
    )
    return _render(request, "partials/action_bar.html", ctx)


@router.post("/record/{record_id}/action/cycle-destination", response_class=HTMLResponse)
def action_cycle_destination(
    request: Request, record_id: str, dest: str | None = Form(None)
) -> HTMLResponse:
    # The Form param is `dest` because that is the field the rendered
    # form actually carries (action_bar.html's hidden input, posted via
    # hx-include) — review 2026-07-18 F1: the handler read a `current`
    # field no template sent, so the cycle never advanced in a browser.
    # test_routes.py's template-truth test drives this route with the
    # rendered form's own fields so that class of mismatch fails loudly.
    #
    # Scope from the ledger, never a client field (09 §2.3 as amended
    # 2026-07-18). An unlocatable record degrades to "user" — its cycle
    # is the everywhere-valid claude-md singleton, so even this fallback
    # can never offer a destination the CLI would refuse on scope.
    # Located-but-RESOLVED is accepted-risk under the stateless-bar
    # posture (review 2026-07-18 F3): the cycle still renders, and a
    # later confirm takes the CLI's own refusal path. U-grad-ui §2.1
    # correction: the SSE-triggered reload no longer lands a
    # "resolved-elsewhere" banner (that redirect is deleted) — it
    # re-renders `/record/{id}` as the record's own resolved view
    # (`detail_resolved.html`), replacing this stale pending action bar
    # outright.
    #
    # FW-64: this IS the human deliberately choosing a destination — the
    # one and only place `dest_touched` turns True, unconditionally,
    # regardless of which value the cycle lands on (even the analyst's
    # own original suggestion, reached by cycling all the way around: an
    # explicit pick is a human choice even when it echoes the proposal).
    known = _scope_and_topic(request, record_id)
    scope, rules_topic = known["scope"], known["rules_topic"]
    new_dest = cycle_destination(dest or None, scope, rules_topic)
    ctx = _unarmed_context(
        kind="detail",
        record_id=record_id,
        dest=new_dest,
        event=None,
        target=None,
        scope=scope,
        rules_topic=rules_topic,
        dest_touched=True,
    )
    return _render(request, "partials/action_bar.html", ctx)


async def _publish_applying(request: Request, verb: str, record_id: str, state: str) -> None:
    hub = getattr(request.app.state, "app_hub", None)
    if hub is not None:
        await hub.publish(envelope_applying(verb, record_id, state))


async def _sweep_stale_proposal(request: Request) -> None:
    """Review F3/F4: after any verb execution that can resolve records
    this handler didn't name (bulk loops, collapse members), re-check the
    slot's record — if it no longer reads as pending/deferred, clear
    (the 'record leaving pending' clear-set member, swept). A read that
    could not be made clears nothing: the proposal stays, and its own
    arm and confirm check the record again before anything runs.

    Only the read runs on a worker thread; the slot is looked at and
    cleared here, on the event loop, like every other slot change (the
    slot has no lock; gate 7 N-4). Only the proposal seen before the read
    is cleared (its nonce), never one a pane offered meanwhile."""
    slot = _proposal_slot(request)
    if slot is None or slot.current is None:
        return
    current = slot.current
    rid = current.record_id
    try:
        entry = await asyncio.to_thread(ledger.lesson, _home(request), rid, records=True)
    except ledger.ReadFailed:
        return
    record = entry.record if entry is not None else None
    if record is None or record.status not in ("pending", "deferred"):
        slot.clear_if_current(current.nonce)


#: An element id htmx names in ``HX-Target`` that this server will echo
#: back as the id of a replacement bar.
_HX_TARGET_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,199}")

_NOT_READ_SENTENCE = ("The ledger could not be read just now, so nothing was done. "
                      "Reload the page and try again.")


def read_failed_response(request: Request, exc: Exception) -> Response:
    """The app's answer to a :class:`ledger.ReadFailed` no handler caught
    (`app.py`'s exception handler; gate 7 N-6).

    An htmx action (a POST carrying ``HX-Request`` and naming its target
    element in ``HX-Target``: arm, disarm, change destination, the
    commit-drift and host-add bars) gets 200 with that element replaced by
    :func:`_read_failed_bar`'s bar, so the person SEES that nothing was
    done: every action bar swaps its own element by id (``outerHTML``),
    and a 503 would swap nothing. Everything else (a full page, a lazy
    section, a request naming no target) gets a 503 page; a lazy section
    shows its own "Try again" for it."""
    target = request.headers.get("HX-Target") or ""
    if (request.method != "GET" and request.headers.get("HX-Request") == "true"
            and _HX_TARGET_RE.fullmatch(target)):
        return _render(request, "partials/read_failed_bar.html", {"dom_id": target, "error": _NOT_READ_SENTENCE})
    if request.method == "GET" and request.headers.get("HX-Request") != "true":
        return _render(request, "read_error.html", {
            "message": str(exc) or "The ledger could not be read.",
            "retry": request.url.path + (f"?{request.url.query}" if request.url.query else ""),
        }, status_code=503)
    text = markupsafe_escape(str(exc) or "the ledger could not be read")
    return HTMLResponse(
        "<!DOCTYPE html><title>Could not read the ledger</title>"
        f"<p role=\"alert\">{_NOT_READ_SENTENCE}</p><p><small>{text}</small></p>",
        status_code=503,
    )


def _read_failed_bar(request: Request, kind: str, record_id: str, target: str | None,
                     message: str) -> HTMLResponse:
    """The action bar's place when the lesson could not be read before
    acting (or, after a failed verb, to redraw the bar): *message* says
    what did not happen, instead of controls worked out from a guess
    (MINOR-3). The person reloads the page (:func:`_not_read_text`)."""
    return _render(
        request,
        "partials/read_failed_bar.html",
        {"dom_id": _dom_id(kind, record_id, target), "error": message},
    )


def _force_refresh(request: Request, scope: str = "front") -> None:
    hub = getattr(request.app.state, "refresh_hub", None)
    if hub is not None:
        hub.force_refresh(scope)


#: Companion defect to the destination-cycle loss above: a `route`
#: confirm with no `--dest` and no analyst proposal on file surfaces the
#: CLI's own argparse-flavored refusal verbatim — `self-learn route: no
#: proposal for <id> — pass --dest or run review`. `--dest` is CLI
#: syntax nobody driving this from a browser typed or would know to
#: type; the fix on this record is the Destination (o) control already
#: on screen. Matched on the SAME pinned marker `self_learn.verbs`
#: exports for its own raise site (NO_PROPOSAL_MARKER) — never a
#: hand-copied substring (_commit_drift_eligible below sets the
#: precedent: GITOPS_DIRTY_MARKER, same reasoning).
def _humanize_verb_error(verb: str, stderr: str | None) -> str | None:
    """``None`` when *stderr* doesn't match — caller falls back to the
    verbatim text, unchanged, for every OTHER failure (the existing
    `test_confirm_nonzero_exit_renders_error_strip_verbatim` pin).
    Scoped to ``verb == "route"``: :func:`self_learn.verbs._resolve_
    destination` — the only raise site — runs only inside that verb."""
    if verb != "route" or not stderr or NO_PROPOSAL_MARKER not in stderr:
        return None
    return "this lesson has no analyst-suggested destination — cycle Destination (o) to pick one, then Approve again."


@router.post("/record/{record_id}/action/confirm", response_class=HTMLResponse)
async def action_confirm(
    request: Request,
    record_id: str,
    verb: str = Form(...),
    kind: str = Form("detail"),
    dest: str | None = Form(None),
    collapse: str | None = Form(None),
    note: str | None = Form(None),
    until: str | None = Form(None),
    event: str | None = Form(None),
    tolerate: bool = Form(False),
    target: str | None = Form(None),
    dest_touched: bool = Form(False),
    why: str | None = Form(None),
    covered_by: str | None = Form(None),
) -> Response:
    if verb not in _KNOWN_VERBS:
        return HTMLResponse("unknown verb", status_code=400)

    home = _home(request)
    runner_seam = request.app.state.runner

    # FW-64: this app's `route` argv always carries an explicit `dest`
    # (never omitted the way a bare terminal `route <id>` would be), so
    # the CLI's own dest-is-not-None heuristic would read "human" on
    # every approval — say who chose it explicitly instead. `dest_touched`
    # is the human's OWN cycle-destination action (see _unarmed_context),
    # never a comparison against the proposal's value (unsound if the
    # proposal went stale between render and confirm — FW-64's own
    # design note). Inert for every non-route verb (`build_argv` only
    # reads `by` inside its `route` branch).
    by = "human" if dest_touched else "analyst"
    argv = build_argv(
        verb,
        record_id,
        dest=dest or None,
        by=by,
        collapse=collapse or None,
        note=note or None,
        until=until or None,
        event=event or None,
        tolerate=tolerate,
        target=target or None,
        why=why or None,
        covered_by=covered_by or None,
        as_json=verb in _EVIDENCE_VERBS,
    )

    # U-C3 fix: Y-8's contradicts offer is read from the PENDING record's
    # proposal sibling — capture it BEFORE the verb runs (see
    # _capture_contradicts's docstring for why an after-the-fact read is
    # unsound for `route` specifically). Non-route verbs never consult
    # this, so the read is skipped for them. A read that could not be
    # made refuses the approval: going ahead would silently drop the
    # offer the person is owed (MINOR-3).
    contradicts_pre: tuple[str, ...] = ()
    if verb == "route":
        try:
            contradicts_pre = await asyncio.to_thread(_capture_contradicts, home, record_id)
        except ledger.ReadFailed:
            return _read_failed_bar(request, kind, record_id, target,
                                    _not_read_text("Not approved", record_id))

    # 09 §3 P1-4 / P3-8: resolving a record under active iteration
    # interrupts FIRST, at verb dispatch — never concurrently with a
    # live pane session's writes to the very files this verb is about
    # to git mv/rm.
    manager = _pane_manager(request)
    if manager is not None:
        await manager.interrupt_active_session(record_id)

    await _publish_applying(request, verb, record_id, "start")
    result = await runner_seam.run(argv)
    await _publish_applying(request, verb, record_id, "done" if result.ok else "error")

    if not result.ok:
        _force_refresh(request, f"record:{record_id}")
        error_text = (
            _humanize_verb_error(verb, result.stderr)
            or result.stderr
            or f"self-learn {' '.join(argv)} failed"
        )
        # F2: the re-render is armable again — the echoed dest goes back
        # through the scope rule, same as disarm. ONE read after the verb
        # (its scope and rules topic serve both uses).
        try:
            known = _known_of(await asyncio.to_thread(ledger.lesson, home, record_id, proposals=True))
        except ledger.ReadFailed:
            return _read_failed_bar(request, kind, record_id, target, _verb_failed_unread_text(
                error_text, record_id))
        corrected = _scope_corrected_dest(request, record_id, dest, known=known)
        ctx = _unarmed_context(
            kind=kind,
            record_id=record_id,
            dest=corrected,
            event=event,
            target=target,
            **known,
            dest_touched=dest_touched,
        )
        ctx["error"] = error_text
        # U20 §2.2: the ONE dirty-target guided-commit button — eligible
        # only for a failed `route` whose stderr carries a pinned dirty
        # marker (never the drift refusal, gate M2).
        if _commit_drift_eligible(verb, result.stderr):
            ctx["commit_drift"] = _commit_drift_ctx(
                record_id=record_id,
                kind=kind,
                error_text=error_text,
                retry=_commit_drift_retry_ctx(
                    dest=dest, collapse=collapse, note=note, until=until,
                    event=event, tolerate=tolerate, target=target,
                    dest_touched=dest_touched,
                ),
                armed=None,
            )
        return _render(request, "partials/action_bar.html", ctx)

    _force_refresh(request, f"record:{record_id}")

    # Y-13 clear-set: the record left pending — a pane proposal on it
    # must not outlive the resolution (this is the same-server half; the
    # detail_page banner path covers external resolutions on next render).
    if verb in ("route", "reject", "retire", "defer"):
        slot = _proposal_slot(request)
        if slot is not None:
            slot.clear_for_record(record_id)
    # A collapse resolves cluster MEMBERS beyond record_id (review F4).
    if collapse:
        await _sweep_stale_proposal(request)

    # §3.4: the four verbs the evidence surface covers build their
    # evidence context ONCE here — the offer branches below and the
    # plain success leg both use it, so an offer COMPOSES with the
    # evidence (§3.4 ruling) rather than hiding it.
    after = await asyncio.to_thread(_after_verb, home, record_id)
    location = after.location if after is not None else None
    bucket_name = location.bucket_name if location is not None else None
    bucket_scope = location.scope if location is not None else None
    # The redirect target's own bucket-clear fallback is a front-page URL
    # when nothing remains (the OLD auto-redirect's own target in that
    # case) — the evidence leg's "next pending record" link must stay
    # ABSENT rather than point at that URL under a misleading label, so
    # it is built from the raw id. The pick is made in the (scope, name)
    # bucket the lesson lives in, never by name alone (fourth instance of
    # tonight's (scope, name) defect family: a same-named bucket in
    # another scope could otherwise hijack this hop).
    _next_id = after.next_id if after is not None else None
    next_url = f"/record/{_next_id}{_queue_suffix(request)}" if _next_id else None
    bucket_url = (
        _place_return(bucket_scope, bucket_name, _queue_suffix(request))
        if bucket_name and bucket_scope
        else None
    )
    evidence = (
        _evidence_ctx(
            verb=verb,
            record_id=record_id,
            run_result=result,
            next_url=next_url,
            bucket_url=bucket_url,
        )
        if verb in _EVIDENCE_VERBS
        else None
    )

    if verb == "route" and contradicts_pre:
        return _contradicts_offer_response(
            request, record_id, contradicts_pre, evidence=evidence
        )

    if evidence is not None:
        ctx = _unarmed_context(
            kind=kind,
            record_id=record_id,
            dest=None,
            event=event,
            target=target,
            **_known_of(after.entry if after is not None else None),
            evidence=evidence,
        )
        return _render(request, "partials/action_bar.html", ctx)

    # Non-evidence verbs (confirm-recurrence/link-contradicts/followup-
    # done) keep the PRE-EXISTING auto-redirect byte-for-
    # byte — `_hop_url`'s own bucket-clear fallback, not the evidence
    # leg's absent-link convention above.
    resp = Response(status_code=200)
    resp.headers["HX-Redirect"] = _after_verb_url(after, record_id)
    return resp


@dataclass(frozen=True)
class _AfterVerb:
    """What a confirm handler reads once after its verb has run: the
    lesson (``entry``: where it lives now, its proposal, the next lesson
    to review in its bucket) or, when that read could not be made,
    ``unread``. The verb has already run, so a failed read never undoes
    or refuses anything: the success leg shows no next link and no
    bucket link, and the redirect goes to the lesson's own page rather
    than claim the bucket is clear."""

    entry: "ledger.LessonEntry | None"
    unread: bool = False

    @property
    def location(self) -> "ledger.RecordLocation | None":
        return self.entry.location if self.entry is not None else None

    @property
    def next_id(self) -> str | None:
        return self.entry.next_id if self.entry is not None else None


def _after_verb(home: Path, record_id: str) -> _AfterVerb:
    """ONE read after a verb (blocking; ``async`` handlers run it through
    :func:`asyncio.to_thread`): `ledger.lesson` with the proposal and the
    next pick, which a route can have moved to another bucket."""
    try:
        return _AfterVerb(ledger.lesson(home, record_id, proposals=True, next_in=True))
    except ledger.ReadFailed:
        return _AfterVerb(None, unread=True)


def _after_verb_url(after: _AfterVerb, record_id: str) -> str:
    """The auto-redirect after a non-evidence verb: the next lesson in the
    same bucket, the bucket-clear notice when none waits, or (the read
    could not be made, or it could not read the lesson list: the
    service's ``queue_error``) this lesson's own page: an unread list is
    never "bucket clear" (gate 7 N-2)."""
    if after.unread or (after.entry is not None and after.entry.queue_error is not None):
        return f"/record/{record_id}"
    return _hop_url(after.next_id)


def _not_read_text(what: str, record_id: str) -> str:
    """What a refused action says when the lesson could not be read
    before it (MINOR-3)."""
    return (f"{what}: the ledger could not be read just now ({record_id}), so nothing was "
            "done. Reload the page and try again.")


def _verb_failed_unread_text(error_text: str, record_id: str) -> str:
    """A failed verb's own words, when the lesson could not be read after
    it to redraw the bar."""
    return (f"{error_text} (The ledger could not be read just now ({record_id}) to show "
            "the actions again: reload the page.)")


def _capture_contradicts(home: Path, record_id: str) -> tuple[str, ...]:
    """U-C3 fix: read a PENDING record's proposal ``contradicts:`` list
    — this MUST run before the verb's own subprocess executes. `route`'s
    CLI success path (``ledger_ops.resolve_record`` ->
    ``remove_proposal_siblings``, 08 §1 proposal-lifecycle pin) deletes
    the proposal sibling as part of resolving the record; reading it
    AFTER ``runner.run()`` returns therefore always finds the file
    already gone in production (a real subprocess actually ran the
    delete — the previous code only passed its own tests because the
    FakeRunner records argv without executing it, leaving the seeded
    proposal file untouched: mock theater). Capturing this tuple BEFORE
    dispatch and rendering the Y-8 offer from it afterward is the fix.

    Blocking (one read); the ``async`` confirm handlers run it through
    :func:`asyncio.to_thread`. :class:`ledger.ReadFailed` when the read
    could not be made: the caller refuses rather than approve without
    the offer (MINOR-3)."""
    # Located on either side of resolution (`pending/` here, before the
    # verb runs), with its proposal, in one read; an unlocatable record
    # has none.
    entry = ledger.lesson(home, record_id, proposals=True)
    proposal = entry.proposal if entry is not None else None
    return tuple((proposal or {}).get("contradicts") or [])


def _contradicts_offer_response(
    request: Request,
    record_id: str,
    contradicts: tuple[str, ...],
    *,
    evidence: dict[str, Any] | None = None,
) -> HTMLResponse:
    """Y-8's per-edge offer, rendered from an ALREADY-CAPTURED contradicts
    tuple (see :func:`_capture_contradicts`) — never a fresh read, which
    would race the verb's own proposal-sibling deletion.

    ``evidence`` (§3.4 ruling): "the offer composes with the evidence" —
    an offer is an ADDITIONAL decision about a resolution that already
    happened, so it renders ALONGSIDE the evidence, never in place of
    it. ``None`` for every caller outside the four evidence-bearing
    verbs (this offer only ever fires for a successful `route`, which
    IS one of them, but the parameter stays optional rather than
    assumed so a future non-route caller degrades safely)."""
    edges = [
        {"target": t, "dom_id": _dom_id("contradicts", record_id, t)}
        for t in contradicts
    ]
    return _render(
        request,
        "partials/contradicts_offer.html",
        {"record_id": record_id, "edges": edges, "evidence": evidence},
    )


# ------------------------------------------------------ commit-drift (U20)
#
# f5-round-spec.md §2.2 (F5-5 guided commit-first): the dirty-target
# refusal stays fully intact — this is the GUIDED path a human takes
# instead of it. When a `route` confirm fails AND the stderr matches the
# pinned DIRTY-specific refusal clause (never the shared advice tail,
# never the drift clause — gate M2: the drift refusal carries no marker
# by construction, so it never grows a button), the error strip gains ONE
# action button: "Commit that repo's changes, then retry." Armed,
# two-step, composing INSIDE the existing error-strip/action-bar
# machinery (no new region, O-9) — never a separate route triple's own
# template the way host-add needed one, because this state lives INSIDE
# action_bar.html's existing `error` leg, not a whole alternate `kind`.
#
# gate n12: the marker match imports the SAME constant the CLI raise
# site uses (self_learn.verbs.GITOPS_DIRTY_MARKER, imported at module
# top) — never a hand-copied substring, so the marker and the message
# cannot drift apart undetected. U-hostmode UIC2: this git-mode-only
# marker is the whole tuple now — the dotfiles-management sync this repo
# used to have a second marker for is gone (Phase 2).
COMMIT_DRIFT_MARKERS = (GITOPS_DIRTY_MARKER,)


def _commit_drift_eligible(verb: str, stderr: str | None) -> bool:
    """§2.2: the button renders ONLY for a failed ``route`` whose stderr
    carries one of the two pinned dirty markers — never for any other
    verb (reject/defer/retire/… never touch a compile target), and
    never for the drift refusal, which carries neither (gate M2)."""
    if verb != "route" or not stderr:
        return False
    return any(marker in stderr for marker in COMMIT_DRIFT_MARKERS)


def _commit_drift_retry_ctx(
    *,
    dest: str | None,
    collapse: str | None,
    note: str | None,
    until: str | None,
    event: str | None,
    tolerate: bool,
    target: str | None,
    dest_touched: bool = False,
) -> dict[str, Any]:
    """The original failed route confirm's own fields, carried through
    every commit-drift leg so the eventual retry rebuilds the EXACT same
    argv the human's Approve tap originally armed (displayed == armed ==
    executed, the same discipline :func:`_armed_context` follows).

    ``dest_touched`` (FW-64) rides along for the same reason: the
    eventual retry's `by` must match what the ORIGINAL failed confirm
    would have sent, not silently fall back to "analyst" because this
    leg forgot to carry it."""
    return {
        "dest": dest,
        "collapse": collapse,
        "note": note,
        "until": until,
        "event": event,
        "tolerate": tolerate,
        "target": target,
        "dest_touched": dest_touched,
    }


def _commit_drift_ctx(
    *,
    record_id: str,
    kind: str,
    error_text: str,
    retry: dict[str, Any],
    armed: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "record_id": record_id,
        "kind": kind,
        "error_text": error_text,
        "retry": retry,
        "armed": armed,
    }


@router.post("/record/{record_id}/action/commit-drift/arm", response_class=HTMLResponse)
def commit_drift_arm(
    request: Request,
    record_id: str,
    kind: str = Form("detail"),
    error_text: str = Form(""),
    dest: str | None = Form(None),
    collapse: str | None = Form(None),
    note: str | None = Form(None),
    until: str | None = Form(None),
    event: str | None = Form(None),
    tolerate: bool = Form(False),
    target: str | None = Form(None),
    dest_touched: bool = Form(False),
) -> HTMLResponse:
    """§2.2 armed two-step, tap 1: read the new verb's OWN ``--dry-run
    --json`` (gate m6 — no other dirty-file-list source exists) and show
    the repo + file list. Server derives the list; the human never types
    a path. A race (the target went clean/drift since the refusal) fails
    SAFE — back to the plain error, never an armed state built on stale
    data."""
    home = _home(request)
    read = ledger.commit_drift_dry_run(home, record_id, dest=dest or None)
    retry = _commit_drift_retry_ctx(
        dest=dest, collapse=collapse, note=note, until=until,
        event=event, tolerate=tolerate, target=target,
        dest_touched=dest_touched,
    )
    known = _scope_and_topic(request, record_id)  # one read for both uses
    corrected = _scope_corrected_dest(request, record_id, dest, known=known)
    ctx = _unarmed_context(kind=kind, record_id=record_id, dest=corrected, event=event, target=target, **known, dest_touched=dest_touched)
    if not read.ok:
        ctx["error"] = read.error or "commit-drift dry-run failed"
        ctx["commit_drift"] = None
        return _render(request, "partials/action_bar.html", ctx)
    data = read.data or {}
    ctx["error"] = error_text or "route failed — dirty compile target"
    ctx["commit_drift"] = _commit_drift_ctx(
        record_id=record_id,
        kind=kind,
        error_text=error_text,
        retry=retry,
        armed={"repo": data.get("repo", ""), "files": data.get("files") or []},
    )
    return _render(request, "partials/action_bar.html", ctx)


@router.post("/record/{record_id}/action/commit-drift/disarm", response_class=HTMLResponse)
def commit_drift_disarm(
    request: Request,
    record_id: str,
    kind: str = Form("detail"),
    error_text: str = Form(""),
    dest: str | None = Form(None),
    collapse: str | None = Form(None),
    note: str | None = Form(None),
    until: str | None = Form(None),
    event: str | None = Form(None),
    tolerate: bool = Form(False),
    target: str | None = Form(None),
    dest_touched: bool = Form(False),
) -> HTMLResponse:
    """Cancel: back to the SAME error-plus-button state — never a fresh
    dry-run (that only runs when the human arms again)."""
    retry = _commit_drift_retry_ctx(
        dest=dest, collapse=collapse, note=note, until=until,
        event=event, tolerate=tolerate, target=target,
        dest_touched=dest_touched,
    )
    known = _scope_and_topic(request, record_id)  # one read for both uses
    corrected = _scope_corrected_dest(request, record_id, dest, known=known)
    ctx = _unarmed_context(kind=kind, record_id=record_id, dest=corrected, event=event, target=target, **known, dest_touched=dest_touched)
    ctx["error"] = error_text or "commit-drift refused"
    ctx["commit_drift"] = _commit_drift_ctx(
        record_id=record_id, kind=kind, error_text=error_text, retry=retry, armed=None
    )
    return _render(request, "partials/action_bar.html", ctx)


@router.post("/record/{record_id}/action/commit-drift/confirm", response_class=HTMLResponse)
async def commit_drift_confirm(
    request: Request,
    record_id: str,
    kind: str = Form("detail"),
    dest: str | None = Form(None),
    collapse: str | None = Form(None),
    note: str | None = Form(None),
    until: str | None = Form(None),
    event: str | None = Form(None),
    tolerate: bool = Form(False),
    target: str | None = Form(None),
    dest_touched: bool = Form(False),
) -> Response:
    """Tap 2: run the guided commit for real, then — on success — re-fire
    the ORIGINAL route confirm automatically, once, with the SAME argv
    (§2.2). A second dirty refusal (or any other retry failure) renders
    PLAINLY: no loop, and the commit-drift button never re-appears on
    that leg — only a fresh `route` confirm failure can re-offer it.

    commit-drift-evidence-spec.md §2: the success leg mirrors
    `action_confirm`'s evidence block instead of redirecting. Two
    `RunResult`s exist in this handler — `_evidence_ctx` is fed by
    `retry`, never `commit_result`, because the evidence describes the
    route, not the guided commit."""
    home = _home(request)
    runner = request.app.state.runner

    commit_argv = ["host", "commit-drift", record_id]
    if dest:
        commit_argv += ["--dest", dest]
    commit_result = await runner.run(commit_argv)
    if not commit_result.ok:
        return await _failed_verb_bar(
            request, home, kind=kind, record_id=record_id, dest=dest, event=event,
            target=target, dest_touched=dest_touched,
            error_text=commit_result.stderr or "self-learn host commit-drift failed")

    # Commit landed — auto-retry the original route confirm, same argv,
    # same interrupt-first / contradicts-capture discipline as a normal
    # confirm (action_confirm's own sequence, mirrored here because this
    # is a SECOND verb dispatch inside one request, not a client re-post).
    # A read that could not be made stops the retry (MINOR-3): the commit
    # stays, the approval is the person's to make again.
    try:
        contradicts_pre = await asyncio.to_thread(_capture_contradicts, home, record_id)
    except ledger.ReadFailed:
        return _read_failed_bar(request, kind, record_id, target, (
            f"The changes were committed, but the approval was not retried: the ledger could "
            f"not be read just now ({record_id}). Reload the page and approve again."))
    manager = _pane_manager(request)
    if manager is not None:
        await manager.interrupt_active_session(record_id)
    # §2.1: the retry argv must carry `--json`, exactly like
    # action_confirm's own `as_json=verb in _EVIDENCE_VERBS` (:1286) —
    # without it `RunResult.evidence` is `None` and the surface degrades
    # to the inadequate "outcome details could not be read" text, on a
    # build that would still pass every FakeRunner test (FakeRunner
    # ignores argv entirely). §4's statically-true guard: there is no
    # `verb` variable in this handler otherwise — bind one so the mirror
    # stays textually identical to action_confirm's and a future verb
    # change here cannot silently produce `evidence=None`.
    #
    # FW-64: `by` must match what the ORIGINAL failed `action_confirm`
    # call would have sent — `dest_touched` rode here through the
    # commit-drift retry fields (:func:`_commit_drift_retry_ctx`), same
    # discipline as `action_confirm`'s own derivation.
    verb = "route"
    by = "human" if dest_touched else "analyst"
    route_argv = build_argv(
        verb,
        record_id,
        dest=dest or None,
        by=by,
        collapse=collapse or None,
        note=note or None,
        until=until or None,
        event=event or None,
        tolerate=tolerate,
        target=target or None,
        as_json=verb in _EVIDENCE_VERBS,
    )
    await _publish_applying(request, "route", record_id, "start")
    retry = await runner.run(route_argv)
    await _publish_applying(request, "route", record_id, "done" if retry.ok else "error")

    if not retry.ok:
        _force_refresh(request, f"record:{record_id}")
        return await _failed_verb_bar(
            request, home, kind=kind, record_id=record_id, dest=dest, event=event,
            target=target, dest_touched=dest_touched,
            error_text=retry.stderr or f"self-learn {' '.join(route_argv)} failed")

    _force_refresh(request, f"record:{record_id}")
    slot = _proposal_slot(request)
    if slot is not None:
        slot.clear_for_record(record_id)
    if collapse:
        await _sweep_stale_proposal(request)

    # §2 (mirrors action_confirm's evidence block): built ONCE here so
    # the offer branches below and the plain success leg both use it —
    # an offer COMPOSES with the evidence, never hiding it (§3.4 ruling,
    # carried by this spec). `next_url` is built from the raw
    # next-pending id, never a bucket-clear front-page URL under a
    # misleading label. ONE read after the verb (`_after_verb`) gives
    # where the lesson lives, the next pick in that (scope, name)
    # bucket, and the scope/topic for the bar, so the mirror needs no
    # second lookup that could drift.
    after = await asyncio.to_thread(_after_verb, home, record_id)
    location = after.location
    bucket_name = location.bucket_name if location is not None else None
    bucket_scope = location.scope if location is not None else None
    _next_id = after.next_id
    next_url = f"/record/{_next_id}{_queue_suffix(request)}" if _next_id else None
    bucket_url = (
        _place_return(bucket_scope, bucket_name, _queue_suffix(request))
        if bucket_name and bucket_scope
        else None
    )
    evidence = (
        _evidence_ctx(
            verb=verb,
            record_id=record_id,
            run_result=retry,
            next_url=next_url,
            bucket_url=bucket_url,
        )
        if verb in _EVIDENCE_VERBS
        else None
    )

    if contradicts_pre:
        return _contradicts_offer_response(
            request, record_id, contradicts_pre, evidence=evidence
        )
    ctx = _unarmed_context(
        kind=kind,
        record_id=record_id,
        dest=None,
        event=event,
        target=target,
        **_known_of(after.entry),
        evidence=evidence,
    )
    return _render(request, "partials/action_bar.html", ctx)


async def _failed_verb_bar(
    request: Request, home: Path, *, kind: str, record_id: str, dest: str | None,
    event: str | None, target: str | None, dest_touched: bool, error_text: str,
) -> HTMLResponse:
    """A failed verb's unarmed bar with its error, armable again (the
    echoed dest goes back through the scope rule, as on disarm), from ONE
    read after the verb, made off the event loop."""
    try:
        known = _known_of(await asyncio.to_thread(ledger.lesson, home, record_id, proposals=True))
    except ledger.ReadFailed:
        return _read_failed_bar(request, kind, record_id, target,
                                _verb_failed_unread_text(error_text, record_id))
    corrected = _scope_corrected_dest(request, record_id, dest, known=known)
    ctx = _unarmed_context(kind=kind, record_id=record_id, dest=corrected, event=event,
                           target=target, **known, dest_touched=dest_touched)
    ctx["error"] = error_text
    return _render(request, "partials/action_bar.html", ctx)


# -------------------------------------------------------------- armed host-add
#
# 09 §11 Y-11 (amended 2026-07-17): the surface's FIRST bucket-scoped
# mutation — registration of an unregistered project through the same
# arm/confirm SPINE (an .action-bar[data-armed] rendering, so app.js's
# Enter-confirms / any-key-disarms works unchanged) but its own route
# triple, because the record-scoped arm machine has nothing to hang a
# path-parameter verb on. Build pins honored here:
#   - the path is SERVER-derived from the bucket's meta.yaml
#     (the host service's `bucket` read: `ledger.find_bucket`) — a client field never supplies it;
#   - the only client-influenced value is which page confirm returns
#     to, constrained to a record-id shape (else the bucket page),
#     PLUS — on disclosure arms only — the Y-17 one-bit marker below;
#   - the ARM state renders the consent consequence (the CLI prints it
#     on stdout, which the runner contract discards);
#   - project buckets only — skill/user notices keep prose fallback.
#
# 09 §11 Y-17 (2026-07-18, U14): `needs_init` is derived SERVER-side at
# arm AND re-derived at confirm via the CLI-owned `is_repo_root` helper
# (imported — the canon_read_roots posture, never a second
# implementation). Operationalization of record (builder's choice, the
# marker-field variant): the arm-with-disclosure rendering carries a
# server-rendered hidden field `init_disclosed=1` in its confirm form —
# ONE client-supplied bit standing for "the ARM rendering displayed the
# disclosure". The consent invariant (Y-17 F1): the executed argv
# includes `--init` only when that bit is present AND the confirm-time
# re-derivation still holds; ANY mismatch runs plain `host add`. The
# bit can only ever WEAKEN execution (toward plain add / a clean
# refusal), never strengthen it — a forged or stale marker on a
# repo-root path is neutralized by the re-derivation (worst outcome: a
# clean refusal), and read-run divergence is permitted in the
# weaker-than-read direction ONLY (F13).
#
# 09 §11 Y-16 (2026-07-18, U14): the confirm's error leg renders the
# plain-words failure sentence LEADING with the CLI stderr demoted to a
# secondary detail line (the narrow dated §5 exception, this leg only),
# carries the `[data-verb-error]` marker app.js's reload-defer keys on,
# and persists until dismiss (the disarm route — no fourth route) or
# re-arm. The wipe mechanism is pinned empirically in
# tests/test_registration_wipe.py + 10's appendix (U14 entry).

_RECORD_ID_RE = re.compile(r"^lrn-[0-9a-f]{8}$")

#: Y-16's required copy (the F2/F11 twice-corrected sentence): true in
#: EVERY failure leg, including HalfWritten — where hosts.yaml already
#: carries the entry and "was not registered" would be false. The
#: demoted stderr detail carries the state facts and the repair.
HOST_ADD_ERROR_LEAD = "Registration did not complete."


def build_host_add_argv(path: str, *, mode: str = "git", init: bool = False) -> list[str]:
    """``self-learn host add --mode <mode> [--init] <path>`` — the one
    argv this surface maps to (mirrors the CLI parser verbatim, same
    rule as build_argv). U-hostmode UIM2: ``--mode`` is ALWAYS emitted —
    the UI's posted choice is authoritative, never left to the CLI's own
    hosts.default_mode fallback. ``init`` is decided by the Y-17 consent
    invariant at the confirm route, never by a client field alone, and
    only ever applies when ``mode == "git"`` (UIM2/UIM3: a plain host is
    never git-initialized)."""
    argv = ["host", "add", "--mode", mode]
    if mode == "git" and init:
        argv.append("--init")
    argv.append(path)
    return argv


def _needs_init(path: str) -> bool:
    """Y-17: does registering *path* require the ``--init`` leg — i.e.
    is the exact resolved path NOT already a git repo root? One
    predicate, CLI-owned (:func:`self_learn.hosts.is_repo_root`),
    imported for both the arm derivation and the confirm re-derivation."""
    return not is_repo_root(path)


def _host_add_ctx(
    *,
    scope: str,
    name: str,
    record_id: str | None,
    armed: bool,
    path: str | None = None,
    error: str | None = None,
    needs_init: bool = False,
    mode: str = "git",
) -> dict[str, Any]:
    return {
        "armed": armed,
        "scope": scope,
        "name": name,
        "record_id": record_id,
        "path": path,
        "can_arm": True,  # routes only render this ctx for project buckets
        "host_registered": False,
        "error": error,
        "error_lead": HOST_ADD_ERROR_LEAD,
        "needs_init": needs_init,
        # U-hostmode UIM1: the mode CHOICE (§4.9) — pre-selected from
        # hosts.default_mode (config.yaml), never inferred from the
        # path. The git-init disclosure is shown only when this is
        # "git" AND needs_init both hold — a plain host never needs
        # `--init` (MODE4), so there is nothing to disclose for it.
        "mode": mode,
    }


def _host_add_target(request: Request, scope: str, name: str) -> dict | Response:
    """Resolve bucket + server-derived project path, or an error Response.
    One `bucket` read without its clusters (blocking; the ``async``
    confirm runs this through :func:`asyncio.to_thread`); a read that
    could not be made raises :class:`ledger.ReadFailed`, which the app
    answers with "could not be read" and nothing is registered."""
    if scope != "project":
        # Y-11 scope limitation, checked EXPLICITLY — not just via the
        # path being underivable (a stray meta.yaml in a skill bucket
        # must not arm registration; review 2026-07-17 host-add, F5).
        return HTMLResponse("registration arms for project buckets only", status_code=400)
    adapter = getattr(ledger, "host_add_info", None)
    if adapter is not None:
        info = adapter(_home(request), scope, name)
        if not isinstance(info, dict) or info.get("error"):
            raise ledger.ReadFailed("Registration details could not be read.")
        if info.get("registered") is True:
            message = "This project is already registered."
            if request.headers.get("HX-Target") == "host-add-bar":
                return _render(request, "partials/read_failed_bar.html", {
                    "dom_id": "host-add-bar", "error": message,
                    "return_url": f"/bucket/{quote(scope, safe='')}/{quote(name, safe='')}",
                })
            return HTMLResponse(message, status_code=409)
        if not info.get("path"):
            return HTMLResponse("no registration candidate for this bucket", status_code=400)
        if (info.get("registered") is not False or not isinstance(info["path"], str)
                or info.get("default_mode") not in HOST_MODES
                or not isinstance(info.get("needs_init"), bool)):
            raise ledger.ReadFailed("Registration details are incomplete.")
        return info
    # Compatibility with releases that predate the host-add-info read.
    bucket = ledger.find_bucket(_home(request), scope, name, clusters=False)
    if bucket is None:
        return HTMLResponse("bucket not found", status_code=404)
    path = bucket.project_path
    if not path:
        return HTMLResponse("no registration candidate for this bucket", status_code=400)
    return {"path": path, "needs_init": _needs_init(path),
            "default_mode": effective_default_mode(_home(request))}


@router.post("/bucket/{scope}/{name}/host-add/arm", response_class=HTMLResponse)
def host_add_arm(
    request: Request, scope: str, name: str, record_id: str | None = Form(None)
) -> Response:
    resolved = _host_add_target(request, scope, name)
    if isinstance(resolved, Response):
        return resolved
    path = resolved["path"]
    rid = record_id if record_id and _RECORD_ID_RE.match(record_id) else None
    ctx = _host_add_ctx(
        scope=scope,
        name=name,
        record_id=rid,
        armed=True,
        path=path,
        # Y-17: server-derived, never a client field — when True (and
        # mode is "git") the arm banner shows the git-init disclosure +
        # the real --init argv, and the confirm form carries the
        # server-rendered marker bit.
        needs_init=resolved["needs_init"],
        # U-hostmode UIM1: the pre-selected consent choice, read from
        # hosts.default_mode — absent reads "git", byte-identical to
        # 50fa815's rendering (MODE1's own default).
        mode=resolved["default_mode"],
    )
    return _render(request, "partials/host_add_bar.html", ctx)


@router.post("/bucket/{scope}/{name}/host-add/disarm", response_class=HTMLResponse)
def host_add_disarm(
    request: Request, scope: str, name: str, record_id: str | None = Form(None)
) -> Response:
    resolved = _host_add_target(request, scope, name)
    if isinstance(resolved, Response):
        return resolved
    rid = record_id if record_id and _RECORD_ID_RE.match(record_id) else None
    ctx = _host_add_ctx(scope=scope, name=name, record_id=rid, armed=False)
    return _render(request, "partials/host_add_bar.html", ctx)


@router.post("/bucket/{scope}/{name}/host-add/confirm", response_class=HTMLResponse)
async def host_add_confirm(
    request: Request,
    scope: str,
    name: str,
    record_id: str | None = Form(None),
    init_disclosed: str | None = Form(None),
    mode: str | None = Form(None),
) -> Response:
    resolved = await asyncio.to_thread(_host_add_target, request, scope, name)
    if isinstance(resolved, Response):
        return resolved
    path = resolved["path"]
    rid = record_id if record_id and _RECORD_ID_RE.match(record_id) else None

    # U-hostmode UIM2/UIM3: the posted mode choice is authoritative (the
    # human's consent CHOICE, §4.9) — an unrecognized/missing value falls
    # back to "git", the safe/pre-existing default, never guessed at.
    chosen_mode = mode if mode in HOST_MODES else "git"

    # Y-17 consent invariant (F1): `--init` executes ONLY when (a) the
    # arm rendering displayed the disclosure (the server-rendered marker
    # bit, posted back verbatim) AND (b) the confirm-time re-derivation
    # still holds AND (c) the chosen mode is "git" (a plain host is never
    # git-initialized, MODE4). Any mismatch — becomes-repo (disclosed,
    # but a root by now: --init dropped, the plain add registers) or
    # goes-stale (not disclosed, a non-root by now: the plain add runs
    # and the CLI's committability refusal flows into the Y-16 error
    # leg) — runs plain `host add`; never a silent init. A forged marker
    # (or a forged mode=git for an already-repo-root path) cannot force
    # an init the live re-derivation would refuse: the re-derivation
    # gates every init, so the posted bits only ever WEAKEN execution
    # relative to what was read (UIM3).
    use_init = chosen_mode == "git" and init_disclosed == "1" and resolved["needs_init"]

    runner = request.app.state.runner
    result = await runner.run(build_host_add_argv(path, mode=chosen_mode, init=use_init))
    if not result.ok:
        # Y-16 error leg: plain-words sentence leading, stderr demoted,
        # [data-verb-error] marker, dismiss via the disarm route — and
        # it PERSISTS client-side (app.js defers broadcast reloads while
        # the marker is in the DOM).
        ctx = _host_add_ctx(
            scope=scope,
            name=name,
            record_id=rid,
            armed=False,
            error=result.stderr or "self-learn host add failed",
        )
        return _render(request, "partials/host_add_bar.html", ctx)

    _force_refresh(request, f"bucket:{name}")
    # Post-success (Y-11 pin): return to the arming page — the notice
    # disappears because host_registered re-reads true on render.
    suffix = _queue_suffix(request)
    url = f"/record/{rid}{suffix}" if rid else _place_return(scope, name, suffix)
    resp = Response(status_code=200)
    resp.headers["HX-Redirect"] = url
    return resp


# ----------------------------------------------------- verb proposals (Y-13)
#
# 09 §4.5 (as reworked 2026-07-17): the pane agent's propose_verb tool
# occupied the server-held slot and pushed an SSE `pane_proposal`; these
# routes are the HUMAN's side. Proposals render WAITING (never
# [data-armed]) — `y` arms through the standard armed contract, Enter
# confirms, any other key disarms BACK TO WAITING, dismiss clears. The
# confirm rebuilds argv from the SLOT (server truth), never from client
# fields — what the human read is byte-identical to what runs.


def _proposal_slot(request: Request) -> "proposals.ProposalSlot | None":
    manager = _pane_manager(request)
    return manager.proposal_slot if manager is not None else None


def _proposal_ctx(prop: "proposals.VerbProposal", kind: str, *, error: str | None = None) -> dict[str, Any]:
    return {
        "proposal": prop,
        "kind": kind,
        "verb_label": _VERB_LABELS.get(prop.verb, prop.verb),
        "error": error,
    }


def _proposal_gone(
    request: Request, kind: str, record_id: str, *, error: str | None = None,
    known: dict[str, Any] | None = None,
) -> HTMLResponse:
    """The slot no longer holds this record's proposal (stale POST, or a
    just-cleared confirm): render the region's unarmed replacement —
    Detail gets its standing unarmed action bar back, Bucket gets an
    empty proposal region. Detail's bar needs the lesson's scope and rules
    topic: *known* when the handler already read them (:func:`_known_of`),
    else one read here. Blocking: an ``async`` handler that may reach the
    read runs this through :func:`_proposal_gone_off_loop`."""
    if kind == "detail":
        try:
            known = known if known is not None else _scope_and_topic(request, record_id)
        except ledger.ReadFailed:
            message = _not_read_text("The actions could not be shown", record_id)
            return _read_failed_bar(request, kind, record_id, None,
                                    f"{error} ({message})" if error else message)
        ctx = _unarmed_context(
            kind="detail",
            record_id=record_id,
            dest=None,
            event=None,
            target=None,
            **known,
        )
        if error:
            ctx["error"] = error
        return _render(request, "partials/action_bar.html", ctx)
    # Bucket pages keep a stable empty region (the SSE re-fetch target);
    # error text goes through the template so it renders escaped.
    return _render(
        request,
        "partials/proposal_bar.html",
        {"proposal": None, "kind": kind, "error": error},
    )


async def _proposal_gone_off_loop(
    request: Request, kind: str, record_id: str, *, error: str | None = None,
    known: dict[str, Any] | None = None,
) -> HTMLResponse:
    """:func:`_proposal_gone` from an ``async`` handler: its read (Detail
    only, and only without *known*) runs off the event loop."""
    if kind != "detail" or known is not None:
        return _proposal_gone(request, kind, record_id, error=error, known=known)
    return await asyncio.to_thread(_proposal_gone, request, kind, record_id, error=error)


def _proposal_not_checked(request: Request, kind: str, record_id: str, what: str) -> HTMLResponse:
    """MINOR-3: the lesson could not be read to check a pane proposal
    before arming or confirming it. Nothing runs and the proposal STAYS
    in the slot (its words are not discarded on a guess); the region says
    the ledger could not be read."""
    message = _not_read_text(what, record_id)
    if kind == "detail":
        return _read_failed_bar(request, kind, record_id, None, message)
    return _render(request, "partials/proposal_bar.html",
                   {"proposal": None, "kind": kind, "error": message})


@router.post("/proposal/arm", response_class=HTMLResponse)
async def proposal_arm(
    request: Request,
    record_id: str = Form(...),
    kind: str = Form("detail"),
    nonce: str = Form(...),
) -> HTMLResponse:
    slot = _proposal_slot(request)
    if slot is None:
        return _pane_not_wired()
    # Slot validity re-check at arm (09 §4.5 clear-set: the record leaving
    # pending clears) — a stale proposal never arms. STATUS is the check,
    # not mere existence: a lesson is found in resolved/ as well as in
    # pending/.
    current = slot.current
    if current is not None and current.record_id == record_id:
        # One read, off the event loop, with the proposal too so an
        # unarmed bar below needs no second read. A read that could not be
        # made arms nothing and discards nothing (MINOR-3).
        try:
            entry = await asyncio.to_thread(
                ledger.lesson, _home(request), record_id, records=True, proposals=True)
        except ledger.ReadFailed:
            return _proposal_not_checked(request, kind, record_id, "Not armed")
        known = _known_of(entry)
        location = entry.location if entry is not None else None
        record = entry.record if entry is not None else None
        if record is None or record.status not in ("pending", "deferred"):
            slot.clear_if_current(current.nonce)
            return _proposal_gone(request, kind, record_id, error="that record was resolved elsewhere",
                                  known=known)
        # Y-18 bucket-change leg (09 §4.5 as extended 2026-07-18, folds
        # F2/F5/F10): rehome made a pending record's bucket facts
        # mutable — compare the slot's captured bucket against the
        # record's CURRENT bucket. Mismatch → clear the slot + a
        # plain-words notice, NEVER a disarm (a surviving waiting bar
        # would carry exactly the stale bucket facts this leg kills);
        # the agent re-proposes against the record's new home.
        if location is not None and (
            location.scope,
            location.bucket_name,
        ) != (current.bucket_scope, current.bucket_name):
            slot.clear_if_current(current.nonce)
            return _proposal_gone(
                request, kind, record_id, error=NOTICE_PROPOSAL_MOVED, known=known
            )
    prop = slot.arm(record_id, nonce)
    if prop is None:
        return await _proposal_gone_off_loop(request, kind, record_id)
    return _render(request, "partials/proposal_bar.html", _proposal_ctx(prop, kind))


@router.post("/proposal/disarm", response_class=HTMLResponse)
async def proposal_disarm(
    request: Request,
    record_id: str = Form(...),
    kind: str = Form("detail"),
    nonce: str = Form(...),
) -> HTMLResponse:
    slot = _proposal_slot(request)
    if slot is None:
        return _pane_not_wired()
    prop = slot.disarm(record_id, nonce)
    if prop is None:
        return await _proposal_gone_off_loop(request, kind, record_id)
    return _render(request, "partials/proposal_bar.html", _proposal_ctx(prop, kind))


@router.post("/proposal/dismiss", response_class=HTMLResponse)
async def proposal_dismiss(
    request: Request,
    record_id: str = Form(...),
    kind: str = Form("detail"),
    nonce: str = Form(...),
) -> HTMLResponse:
    slot = _proposal_slot(request)
    if slot is None:
        return _pane_not_wired()
    current = slot.current
    if current is not None and current.record_id == record_id and current.nonce == nonce:
        slot.clear_for_record(record_id)
    return await _proposal_gone_off_loop(request, kind, record_id)


@router.post("/proposal/confirm", response_class=HTMLResponse)
async def proposal_confirm(
    request: Request,
    record_id: str = Form(...),
    kind: str = Form("detail"),
    nonce: str = Form(...),
) -> Response:
    slot = _proposal_slot(request)
    if slot is None:
        return _pane_not_wired()
    prop = slot.current
    if (
        prop is None
        or prop.record_id != record_id
        or not prop.armed
        or prop.nonce != nonce
    ):
        # Stale confirm (slot cleared/changed since the bar rendered) —
        # never execute anything the human isn't looking at.
        return await _proposal_gone_off_loop(request, kind, record_id)

    home = _home(request)
    runner = request.app.state.runner

    # ONE read before the verb, off the event loop: where the lesson lives
    # (the guard below), its proposal (the contradicts offer, below) and
    # its scope and rules topic (any bar this handler draws). A read that
    # could not be made runs nothing and keeps the proposal (MINOR-3):
    # the guard must not fail open.
    try:
        # A move takes the lesson out of the queue under review, so the next
        # lesson of THIS bucket has to be picked before it.
        before = await asyncio.to_thread(
            ledger.lesson, home, record_id, proposals=True, next_in=prop.verb == "rehome")
    except ledger.ReadFailed:
        return _proposal_not_checked(request, kind, record_id, "Not done")
    known = _known_of(before)
    # The slot may have changed while the read ran (dismissed, or cleared
    # and offered again with a new nonce): the same stale rule as above.
    if slot.current is None or slot.current.nonce != prop.nonce or not slot.current.armed:
        return _proposal_gone(request, kind, record_id, known=known)

    # Y-18 bucket-change leg, the CONFIRM side — load-bearing, not belt
    # (09 §4.5 as extended 2026-07-18): the CLI verbs locate records
    # across ALL buckets, so without this check Enter on a stale armed
    # bar would execute the verb against the record in its NEW bucket —
    # compiling into a different project's canon than the bar the human
    # read. Mismatch → clear the slot + plain-words notice (the
    # resolved-elsewhere shape), never the verb and never a waiting bar.
    # A missing/unlocatable record deliberately falls through: the
    # stale-record confirm keeps taking the verb's own refusal path.
    location = before.location if before is not None else None
    if location is not None and (
        location.scope,
        location.bucket_name,
    ) != (prop.bucket_scope, prop.bucket_name):
        slot.clear_if_current(prop.nonce)
        return _proposal_gone(request, kind, record_id, error=NOTICE_PROPOSAL_MOVED, known=known)

    # Capture argv from the SLOT before anything can clear it (the
    # interrupt below tears down the proposing session, whose teardown
    # clears the slot by session key).
    #
    # FW-64: for a `route` proposal, the CHOOSER is the pane agent —
    # neither the deterministic `analyst.analyze()` heuristic nor the
    # human (who only confirms what the agent already proposed), so the
    # verb's own dest-is-not-None heuristic would misattribute both of
    # its branches. `prop.dest is not None` means the agent's tool call
    # named a destination itself (its own choice — "agent"); `None`
    # means the agent proposed a bare route, deferring to whatever the
    # stored proposal sibling already names (the analyst's choice,
    # exactly like a bare CLI `route <id>` — "analyst"). Inert for every
    # other proposable verb (`build_argv` only reads `by` for `route`).
    by = ("agent" if prop.dest is not None else "analyst") if prop.verb == "route" else None
    argv = build_argv(
        prop.verb,
        prop.record_id,
        dest=prop.dest,
        by=by,
        note=prop.note,
        until=prop.until,
        to=prop.to,
        covered_by=prop.covered_by,
        as_json=prop.verb in _EVIDENCE_VERBS,
    )
    # U-C3 fix: same pre-verb capture as action_confirm (see
    # _capture_contradicts) — `route`'s CLI success path deletes the
    # proposal sibling as part of resolving the record, so this MUST be
    # read before runner.run(), not after. From the read above.
    stored = before.proposal if before is not None else None
    contradicts_pre: tuple[str, ...] = (
        tuple((stored or {}).get("contradicts") or []) if prop.verb == "route" else ()
    )
    # Y-13 clear-set: human confirm. Only THIS proposal (its nonce): the
    # handler lets go of the event loop below, and a proposal a pane
    # offers meanwhile is not the one the person confirmed.
    slot.clear_if_current(prop.nonce)

    # Interrupt-first (09 §3 P1-4): a confirmed resolution on the record
    # under active iteration interrupts that session before the verb runs.
    # Bucket sessions never match a record id here — they hold zero write
    # allowance, so they survive the confirm by construction (09 §4.5).
    manager = _pane_manager(request)
    if manager is not None:
        await manager.interrupt_active_session(record_id)

    await _publish_applying(request, prop.verb, record_id, "start")
    result = await runner.run(argv)
    await _publish_applying(request, prop.verb, record_id, "done" if result.ok else "error")
    _force_refresh(request, f"record:{record_id}")

    if not result.ok:
        # The verb's own refusal path (09 §4.5: stderr verbatim, slot
        # stays cleared — the agent can re-propose after the human reads).
        # The bar from the read before the verb: a failed verb moved
        # nothing.
        return _proposal_gone(
            request, kind, record_id,
            error=result.stderr or f"self-learn {' '.join(argv)} failed",
            known=known,
        )

    # §3.4: the pane-proposal confirm path is its OWN site — fixing only
    # action_confirm's redirects would leave THIS one silently
    # teleporting the user while the DoD's other three sites pass. A
    # FRESH read after the verb (not `prop.bucket_scope`/`prop.bucket_name`,
    # captured before the verb ran) — a route can rehome the record
    # into a different bucket, and this must reflect where it landed.
    # ONE read (`_after_verb`): where it lives, the next pick in that
    # (scope, name) bucket, and the scope/topic for the bar.
    after = await asyncio.to_thread(_after_verb, home, record_id)
    bucket_url = _place_return(prop.bucket_scope, prop.bucket_name, _queue_suffix(request))
    # Same convention as action_confirm: the evidence leg's "next
    # pending record" link is ABSENT (not pointed at a bucket-clear
    # notice under a misleading label) when nothing remains. A bucket
    # page's proposal has no next hop.
    _next_id = None if kind == "bucket" else after.next_id
    evidence_next_url = f"/record/{_next_id}{_queue_suffix(request)}" if _next_id else None
    evidence = (
        _evidence_ctx(
            verb=prop.verb,
            record_id=record_id,
            run_result=result,
            next_url=evidence_next_url,
            bucket_url=bucket_url,
        )
        if prop.verb in _EVIDENCE_VERBS
        else None
    )

    if prop.verb == "route" and contradicts_pre:
        return _contradicts_offer_response(
            request, record_id, contradicts_pre, evidence=evidence
        )
    if evidence is not None:
        ctx = _unarmed_context(
            kind=kind,
            record_id=record_id,
            dest=None,
            event=None,
            target=None,
            **_known_of(after.entry),
            evidence=evidence,
        )
        return _render(request, "partials/action_bar.html", ctx)

    if kind == "bucket":
        url = bucket_url
    elif prop.verb == "rehome":
        # The review stays in the queue it was in: the read after the verb
        # finds the lesson, and so a next one, in the project it moved to.
        # An unread list is never "bucket clear": the bucket's page then.
        url = (bucket_url if before is None or before.queue_error is not None
               else _hop_url(before.next_id))
    else:
        # Non-evidence verbs keep the PRE-EXISTING auto-redirect
        # byte-for-byte — `_hop_url`'s own bucket-clear fallback.
        url = _after_verb_url(after, record_id)
    resp = Response(status_code=200)
    resp.headers["HX-Redirect"] = url
    return resp


# ------------------------------------------------------- bucket pane (Y-13)
#
# 09 §2.2: `p` splits the Bucket page exactly as `i` splits Detail — the
# same PaneManager, the same one-live-session rule (opening either
# variant while the other runs takes the existing armed interrupt
# prompt), a synthetic session key, and zero write allowance in the
# charter. Routes mirror the record pane's; templates parameterize the
# POST base URL (`pane_base`).


def _bucket_pane_key(scope: str, name: str) -> str:
    return pane.bucket_session_key(scope, name)


def _bucket_pane_ctx(scope: str, name: str, snapshot: Any) -> dict[str, Any]:
    return {
        "record_id": _bucket_pane_key(scope, name),
        "bucket_pane": True,
        "pane": snapshot,
        "pane_base": f"/bucket/{scope}/{name}/pane",
        "pane_close_url": _place_return(scope, name, "?queue=1"),
    }


@router.post("/bucket/{scope}/{name}/pane/start", response_class=HTMLResponse)
async def bucket_pane_start(
    request: Request, scope: str, name: str, force: bool = Form(False)
) -> HTMLResponse:
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    key = _bucket_pane_key(scope, name)
    outcome = await manager.start(key, force=force)
    if outcome == "armed":
        return _render(
            request,
            "partials/pane_armed.html",
            {
                "record_id": key,
                "blocked_by": manager.active_record_id,
                "pane_base": f"/bucket/{scope}/{name}/pane",
            },
        )
    snapshot = manager.snapshot(key)
    return _render(request, "partials/pane.html", _bucket_pane_ctx(scope, name, snapshot))


@router.post("/bucket/{scope}/{name}/pane/resume", response_class=HTMLResponse)
async def bucket_pane_resume(
    request: Request, scope: str, name: str, force: bool = Form(False)
) -> HTMLResponse:
    """U22 — the bucket pane's Resume control (§5: "the bucket key is a
    first-class session key, so the store, the card, and the controls
    are the same code path")."""
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    key = _bucket_pane_key(scope, name)
    outcome = await manager.resume(key, force=force)
    if outcome == "armed":
        return _render(
            request,
            "partials/pane_armed.html",
            {
                "record_id": key,
                "blocked_by": manager.active_record_id,
                "pane_base": f"/bucket/{scope}/{name}/pane",
            },
        )
    if outcome == "not-resumable":
        # No live session: the idle snapshot reads the bucket, off the loop.
        snapshot = await asyncio.to_thread(manager.snapshot, key)
        return _render(request, "partials/pane_idle.html", _bucket_pane_ctx(scope, name, snapshot))
    snapshot = manager.snapshot(key)
    return _render(request, "partials/pane.html", _bucket_pane_ctx(scope, name, snapshot))


@router.get("/bucket/{scope}/{name}/pane/view", response_class=HTMLResponse)
def bucket_pane_view(request: Request, scope: str, name: str) -> HTMLResponse:
    """U22 — the bucket pane's View control."""
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    key = _bucket_pane_key(scope, name)
    view = manager.view_snapshot(key)
    if view is None:
        snapshot = manager.snapshot(key)
        return _render(request, "partials/pane_idle.html", _bucket_pane_ctx(scope, name, snapshot))
    return _render(request, "partials/pane.html", _bucket_pane_ctx(scope, name, view))


@router.post("/bucket/{scope}/{name}/pane/send", response_class=HTMLResponse)
async def bucket_pane_send(
    request: Request, scope: str, name: str, text: str = Form(...)
) -> HTMLResponse:
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    key = _bucket_pane_key(scope, name)
    await manager.send(key, text)
    return _render(request, "partials/pane.html", _bucket_pane_ctx(scope, name, manager.snapshot(key)))


@router.post("/bucket/{scope}/{name}/pane/interrupt", response_class=HTMLResponse)
async def bucket_pane_interrupt(request: Request, scope: str, name: str) -> HTMLResponse:
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    key = _bucket_pane_key(scope, name)
    await manager.interrupt(key)
    return _render(request, "partials/pane.html", _bucket_pane_ctx(scope, name, manager.snapshot(key)))


@router.post("/bucket/{scope}/{name}/pane/retry", response_class=HTMLResponse)
async def bucket_pane_retry(request: Request, scope: str, name: str) -> HTMLResponse:
    manager = _pane_manager(request)
    if manager is None:
        return _pane_not_wired()
    key = _bucket_pane_key(scope, name)
    await manager.start(key)
    return _render(request, "partials/pane.html", _bucket_pane_ctx(scope, name, manager.snapshot(key)))


@router.post("/bucket/{scope}/{name}/pane/close", response_class=HTMLResponse)
async def bucket_pane_close(request: Request, scope: str, name: str) -> Response:
    manager = _pane_manager(request)
    if manager is not None:
        await manager.close(_bucket_pane_key(scope, name))
    resp = Response(status_code=200)
    resp.headers["HX-Redirect"] = _place_return(scope, name, "?queue=1")
    return resp


@router.get("/bucket/{scope}/{name}/pane/panel", response_class=HTMLResponse)
def bucket_pane_panel(request: Request, scope: str, name: str) -> HTMLResponse:
    manager = _pane_manager(request)
    key = _bucket_pane_key(scope, name)
    snapshot = manager.snapshot(key) if manager is not None else None
    if snapshot is not None and snapshot.state != pane.STATE_IDLE:
        return _render(request, "partials/pane.html", _bucket_pane_ctx(scope, name, snapshot))
    return _render(request, "partials/pane_idle.html", _bucket_pane_ctx(scope, name, snapshot))


# -------------------------------------------------------------------- SSE


@router.get("/events")
async def events(request: Request) -> StreamingResponse:
    refresh_hub = request.app.state.refresh_hub
    app_hub = request.app.state.app_hub
    # Y-14: the tracker rides along so the stream's own disconnect
    # stamps the activity clock (the middleware's completion stamp for
    # a streaming response fires at CONNECT time — dispatch returns
    # when the response starts, not when the stream closes).
    tracker = getattr(request.app.state, "activity_tracker", None)
    return StreamingResponse(
        event_stream(refresh_hub, app_hub, tracker=tracker),
        media_type="text/event-stream",
    )


# ----------------------------------------------------------------- bulk retire


@router.post("/bucket/{scope}/{name}/retire-bulk", response_class=HTMLResponse)
async def retire_bulk(
    request: Request,
    scope: str,
    name: str,
    ids: str = Form(...),
    covered_by: str = Form(...),
) -> Response:
    """S-67: the Bulk-acknowledge card's Apply — ONE covering surface
    (`covered_by`), REQUIRED, applied to every selected id (the group is
    homogeneous by construction — `commands/review.md`'s composition/
    already-canon card — so a single surface, not a per-record one, is
    the shape this bulk action collects; each id still resolves via its
    own `self-learn retire <id> --covered-by <surface>` call below,
    never a batch verb)."""
    home = _home(request)
    runner = request.app.state.runner
    id_list = [i for i in ids.split(",") if i]
    hub = getattr(request.app.state, "app_hub", None)
    manager = _pane_manager(request)

    failed_id: str | None = None
    done = 0
    total = len(id_list)
    for record_id in id_list:
        # Same interrupt-first rule as action_confirm — "by keypress OR
        # by a bulk loop reaching it" (09 §3).
        if manager is not None:
            await manager.interrupt_active_session(record_id)
        # §5.6/F5 fix: publish BEFORE the item runs, so item 1 is
        # narrated rather than silent — this frame IS the open; no
        # separate pre-loop frame (it would be byte-identical to item
        # 1's and unclassifiable by the client, §4.3/R3-B1). `done` is
        # items COMPLETED so far (0-indexed at the top of this
        # iteration) — never the item's 1-indexed ordinal (R4-m1): the
        # client reads `<done + 1>` as the item now running.
        if hub is not None:
            await hub.publish(envelope_bulk_progress(done, total))
        argv = build_argv("retire", record_id, covered_by=covered_by, no_push=True)
        result = await runner.run(argv)
        if not result.ok:
            failed_id = record_id
            # Terminal frame carrying failed_id, published before the
            # break — the parameter was unreachable before this fix
            # (F5): the publish used to sit AFTER the success check,
            # so a failure never reached it.
            if hub is not None:
                await hub.publish(envelope_bulk_progress(done, total, failed_id))
            break
        done += 1

    await runner.run(["push"])
    if failed_id is None and hub is not None:
        # Success terminal (done == total): published AFTER the push
        # and BEFORE the forced refresh — the push is part of what the
        # user is waiting through, so the strip stays up for it (R2).
        await hub.publish(envelope_bulk_progress(done, total))
    _force_refresh(request, f"bucket:{name}")
    await _sweep_stale_proposal(request)  # review F3: bulk-retired records

    if failed_id is not None:
        return _render(
            request,
            "partials/error_strip.html",
            {"error": f"bulk retire stopped at {failed_id}"},
            status_code=200,
        )
    return RedirectResponse(url=_place_return(scope, name, "?queue=1"), status_code=303)
