"""The host service's read listener (S-207, 02 §3a.10b): the service
gathers, a page asks.

The web UI shows what the ledger holds; gathering it is not its job. It
used to start ``self-learn <command> --json`` for every read, about 0.2 s
of start-up each time before any work, and for the inbox's list it had
taken to calling the reader inside its own process. The host service is
already running, already has the code loaded, and picks up new code by
itself between jobs: it answers the reads instead, over a socket only
this user can open (:mod:`reads_wire`).

Each read here is the value its command prints as JSON, made by the same
function, so the two cannot answer differently:

=============== ====================================================
read            what it answers
=============== ====================================================
attention       ``self-learn attention --json``
list            ``self-learn list --json`` and its flags
status          ``self-learn status --json`` (``fast``: ``--fast``)
report          ``self-learn report --json --no-flush``
mine-status     ``self-learn mine status --json``
config          ``self-learn config get --json``
packet          ``self-learn attention packet <id> --json``, unless
                the item exceeds the transcript budget or names
                files (``look_at``)
locate          where one lesson lives
record          one lesson's whole page
lessons         many lessons at once, by id
buckets         every bucket
bucket          one bucket and its clusters
inbox-item      one inbox item's page
weekly-report   the overseer's weekly report and the dates of the
                others
host-state      the autosync-pause sentinel and the heartbeat's
                next job
library         the places, their totals, and a page of lesson rows
                or (``all``) every row
host-add-info   what registering a place's folder as a host needs
decisions       what was decided over a range of dates, with
                (``outcomes``) counts by outcome
nightly-run     one nightly review's decisions, with (``reasons``)
                the whole reason of each
case-reason     why one case was decided as it was
weekly-archive  past weekly reports, newest first
summary-state   whether a written summary exists and is current
health-detail   jobs, word limits and the premise checks, with
                (``details``) each check's lesson and history
nightly-week    seven nights of steward runs
job-days        what each job did on each day of a range of dates
user-findings   findings about the person and their history
user-model      what self-learn believes about the person
user-discussion one conversation about that model
rule-use        every rule in use: sessions reached, times set off,
                judgements, reports that it came back
=============== ====================================================

The first seven answer what the command shown prints. The rest have no
other command: ``self-learn read NAME --args JSON`` prints any read above,
made by :func:`answer_without_upkeep`.

Reads leave the ledger unchanged. Fast status briefly tries the commit
lock. Reads can update the lesson-header cache, and SQLite can create WAL
sidecars. A packet can read a hand-edited case's Git history. The packet
reader uses the provenance index read-only. Two turns can build packets
and one can quote transcripts. Each build releases its copies. Larger reads
and named files (``look_at``) return ``command-only``. The report read can
file pending usage events through a separate ``telemetry flush`` command
at most once every ten minutes (:func:`_file_usage_if_due`). A cold sender
index at startup or a sender scan budget refusal can start a separate
``provenance warm`` command, also at most once per ten minutes.

Requests are answered on their own threads,
a few at a time, beside whatever job the service is running; a read that
raises is that request's failed answer and nothing more. The listener is
gone for a moment whenever the service restarts itself on new code; a
client that finds nobody listening starts the command, as before.

The service keeps running the code it started with until it restarts
itself between jobs, which can be hours after a landing. A read made by
old code can differ from the command. A sampled change produces
``stale-code``. The listener reuses that sample for two seconds, including
after a wait. It preloads the reader modules so that a request is not
the first to import one after the files changed.

The reads run in the SERVICE's process and environment, not the asker's.
Where an answer depends on the environment (a setting's value and
source, the inbox's money-hold reason) it is the service's that counts:
the service is what runs the jobs.

``serve.reads`` (default on) is the switch: off, the service never
listens, and every read is a command again.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
from datetime import date, timedelta
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .primitives.chrono import calendar_days

from . import reads_wire as wire
from . import rule_use

#: Requests answered at once. More wait their turn for a moment and are
#: then told to ask the command.
MAX_AT_ONCE = 4
#: Packet builds answered at once (out of ``MAX_AT_ONCE``), so transcript-
#: quoting packets never take every turn from fast reads.
MAX_PACKETS_AT_ONCE = 2
_TURN_WAIT_SECS = 5.0
_REQUEST_TIMEOUT_SECS = 5.0


class ReadRefused(Exception):
    """A read that cannot be made, with the kind the answer carries."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


# ------------------------------------------------------------------ the reads


def _flag(args: dict, name: str) -> bool:
    value = args.get(name, False)
    if not isinstance(value, bool):
        raise ReadRefused(wire.KIND_BAD_REQUEST, f"{name} must be true or false")
    return value


def _text(args: dict, name: str) -> str | None:
    value = args.get(name)
    if value is not None and not isinstance(value, str):
        raise ReadRefused(wire.KIND_BAD_REQUEST, f"{name} must be text")
    return value


def _only(args: dict, *known: str) -> None:
    extra = sorted(set(args) - set(known))
    if extra:
        # A newer client asking for something this code does not know:
        # the command it would start understands it or refuses it itself.
        raise ReadRefused(wire.KIND_BAD_REQUEST, f"unknown argument {extra[0]}")


def _gate(home: Path) -> None:
    """The command's own check of the ledger folder (``cli._home_gate``):
    a folder that is missing or is not a repository refuses, in the
    command's words; one never initialised still answers."""
    from .ledger import home_state, home_state_message

    state = home_state(home)
    if state not in ("ok", "uninitialized"):
        raise ReadRefused(wire.KIND_NO_HOME, f"self-learn: {home_state_message(state, home)}")


def _read_attention(home: Path, args: dict) -> Any:
    """``attention --json``. The reader never raises: a failed read is its
    own ``state: broken`` document, which is data."""
    _only(args)
    from . import attention

    return attention.read(home)


def _read_list(home: Path, args: dict) -> Any:
    """``list --json [--include-deferred] [--surface-fill] [--id ID]
    [--surface-fill-id ID]``."""
    _only(args, "include_deferred", "surface_fill", "record_id", "surface_fill_id")
    options = {
        "include_deferred": _flag(args, "include_deferred"),
        "surface_fill": _flag(args, "surface_fill"),
        "record_id": _text(args, "record_id"),
        "surface_fill_id": _text(args, "surface_fill_id"),
    }
    _gate(home)
    from . import cli

    return cli.list_json(home, **options)


def _own_ledger(home: Path) -> None:
    """Refuse a read that uses this process's own cache folder (the
    worker's and the miner's journals are found through the environment,
    not through *home*) when the environment names another ledger than
    the one served. The command, started with the right environment,
    answers instead."""
    from .ledger import resolve_home

    if Path(resolve_home()).expanduser().resolve() != Path(home).expanduser().resolve():
        raise ReadRefused(wire.KIND_WRONG_HOME, "this process's environment names another ledger")


def _read_status(home: Path, args: dict) -> Any:
    """``status --json``, or with ``fast`` ``status --json --fast``."""
    _only(args, "fast")
    from . import cli

    if _flag(args, "fast"):
        # The fast form prints its payload whatever the folder's state and
        # exits non-zero on a folder nobody can use; a caller of the
        # command then has only the error. It reads the miner's and the
        # worker's journals through the environment, like the full form.
        _own_ledger(home)
        data = cli.status_fast_data(home)
        if data.get("home_state") not in ("ok", "uninitialized"):
            _gate(home)
        return data
    _gate(home)
    _own_ledger(home)
    return cli.status_json(home)


def _read_report(home: Path, args: dict) -> Any:
    """``report --json --no-flush``: what is already filed, counted, with
    ``telemetry_filing`` saying what waits."""
    _only(args, "no_upkeep")
    no_upkeep = _flag(args, "no_upkeep")
    _gate(home)
    _own_ledger(home)
    from . import report

    data = json.loads(report.render_json(report.gather(home, flush_state="not-attempted")))
    if not no_upkeep:
        _file_usage_if_due(home, data)
    return data


def _read_mine_status(home: Path, args: dict) -> Any:
    """``mine status --json``."""
    _only(args)
    _own_ledger(home)
    from . import cli

    return cli.mine_status_json()


def _read_config(home: Path, args: dict) -> Any:
    """``config get --json``: every setting, as this service was started.
    While a job runs the service holds an override on itself
    (``serve._worker_autokick_disabled``); that is the service's own
    working state, not something a person set in a terminal, and is left
    out (``settings.without_own_overrides``)."""
    _only(args)
    _own_ledger(home)
    from . import cli, settings

    with settings.without_own_overrides():
        return cli.config_rows(home)


# ----------------------------------------------- the lesson page's reads
#
# What the web UI used to read out of the ledger folder itself to show a
# lesson (S-209; `record_page`). Unlike the reads above, these
# have no older command of their own: `self-learn read <name>` prints them.
#
# None of them applies `_gate`: the UI code they replace answered "no such
# lesson" (or no buckets) for a ledger folder that is missing or is not a
# repository, and so do they. The one part that is a command's answer, the
# queue rows inside `record`, carries that command's own refusal instead
# (`record_page._queue`). None applies `_own_ledger` either: they read only
# under *home* (and, inside the queue rows, what the `list` read reads,
# which does not apply it), never this process's cache folder.


def _record_id(args: dict) -> str:
    value = _text(args, "record_id")
    if value is None:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "record_id is required")
    return value


def _record_ids(args: dict, name: str = "record_ids") -> list[str]:
    value = args.get(name)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ReadRefused(wire.KIND_BAD_REQUEST, f"{name} must be a list of text")
    return value


def _read_locate(home: Path, args: dict) -> Any:
    """Where one lesson lives, or null."""
    _only(args, "record_id")
    from . import record_page

    return record_page.location(home, _record_id(args))


def _read_record(home: Path, args: dict) -> Any:
    """Everything one lesson's page shows, or null (`record_page.
    record_page`); ``queue: false`` leaves out the queue rows."""
    _only(args, "record_id", "queue")
    queue = _flag(args, "queue") if "queue" in args else True
    from . import record_page

    return record_page.record_page(home, _record_id(args), queue=queue)


def _read_lessons(home: Path, args: dict) -> Any:
    """Many lessons at once (`record_page.lessons`); ``next: true`` adds
    the next lesson to review in each one's bucket."""
    _only(args, "record_ids", "records", "proposals", "next")
    from . import record_page

    return record_page.lessons(home, _record_ids(args), records=_flag(args, "records"),
                               proposals=_flag(args, "proposals"), next_in=_flag(args, "next"))


def _read_buckets(home: Path, args: dict) -> Any:
    """Every bucket (`record_page.bucket_rows`)."""
    _only(args)
    from . import record_page

    return record_page.bucket_rows(home)


def _read_bucket(home: Path, args: dict) -> Any:
    """One bucket, or null (`record_page.bucket_page`): with its merge
    clusters unless ``clusters: false``; ``queue: true`` adds what its page
    lists; ``lesson_ids`` adds those lessons with their records."""
    _only(args, "scope", "name", "clusters", "queue", "lesson_ids")
    scope, name = _text(args, "scope"), _text(args, "name")
    if scope is None or name is None:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "scope and name are required")
    with_clusters = _flag(args, "clusters") if "clusters" in args else True
    lesson_ids = _record_ids(args, "lesson_ids") if "lesson_ids" in args else None
    from . import record_page

    return record_page.bucket_page(home, scope, name, with_clusters=with_clusters,
                                   queue=_flag(args, "queue"), lesson_ids=lesson_ids)


# ------------------------------------------------- the inbox page's reads
#
# What the web UI used to gather itself for the inbox (`inbox_page`): an
# item's conversation, how a reply would be recorded, an answered ask, the
# weekly report, the host's heartbeat and the autosync-pause sentinel; and
# an item's packet, which it used to start `attention packet` for every
# time.
#
# None applies `_gate`, as neither `attention --json` nor `attention packet`
# does: the inbox reader's failure is its own `state: broken` document, and
# the rest answered "nothing there" for a missing folder in the UI code
# they replace. None applies `_own_ledger`: everything they read is found
# through *home* (the ledger folder, and its cache folder,
# `attention.cache_dir(home)`, where the heartbeat and the kept
# conversation rows live), except the autosync-pause sentinel, which is one
# per machine under the cache root; a client that reached this listener
# found its socket under that same cache root, so the sentinel it would
# have read is this one. The packet's transcript roots belong to the served ledger.
# The switch for its shared send index is read against the process environment's ledger.


def _item_id(args: dict) -> str:
    value = _text(args, "item_id")
    if value is None:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "item_id is required")
    return value


def _read_packet(home: Path, args: dict) -> Any:
    """``attention packet <id> --json``, or null for an item nobody has (the
    command's exit 2). Builds ledger and transcript-quoting packets alike;
    an item exceeding the transcript budget or naming files (``look_at``) is refused
    with ``command-only``, and the client starts the command, which can be
    stopped and gives its memory back."""
    _only(args, "item_id")
    item_id = _item_id(args)
    from . import inbox_page

    return _packet_result(item_id, *inbox_page.packet(home, item_id))


def _packet_result(item_id: str, state: str, packet: dict | None, error: str | None) -> dict | None:
    from . import inbox_page
    if state == inbox_page.PACKET_BUSY:
        raise ReadRefused(wire.KIND_BUSY, error or "busy")
    if state == inbox_page.PACKET_BY_COMMAND:
        reason = error or "this packet names files to look at"
        raise ReadRefused(wire.KIND_COMMAND_ONLY,
                          f"{reason}: "
                          f"`self-learn attention packet {item_id} --json` builds it")
    if state == inbox_page.PACKET_FAILED:
        raise ReadRefused(wire.KIND_FAILED, error or "the packet could not be built")
    return packet if state == inbox_page.PACKET_OK else None


def _reply(args: dict) -> dict | None:
    value = args.get("preview")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"text", "draft_id", "option"}:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "preview must be an object of text, draft_id and option")
    for name in ("text", "draft_id", "option"):
        _text(value, name)
    return value


def _read_inbox_item(home: Path, args: dict) -> Any:
    """What one inbox item's page, or one action on it, needs, in one read
    (`inbox_page.item_page`): ``list`` (default true), ``rows``,
    ``packet``, ``answered`` (needs the list), ``subject``, ``preview``
    (``{text, draft_id, option}``), and ``report`` (needs the list) or
    ``report_date`` (a ``YYYY-MM-DD``; anything else is no report). An item
    exceeding the transcript budget or naming files (``look_at``) is left to the
    command: ``packet_state: "command"`` sends the client to
    ``attention packet``."""
    _only(args, "item_id", "list", "rows", "packet", "answered", "subject", "preview", "report",
          "report_date", "report_question")
    item_id = _item_id(args)
    with_list = _flag(args, "list") if "list" in args else True
    with_answered, with_report = _flag(args, "answered"), _flag(args, "report")
    with_question = _flag(args, "report_question")
    if (with_answered or with_report or with_question) and not with_list:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "answered and report need the list")
    report_date = _text(args, "report_date")
    if with_report and report_date is not None:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "ask for report or report_date, not both")
    reply = _reply(args)
    from . import inbox_page

    page = inbox_page.item_page(
        home, item_id, with_list=with_list, with_rows=_flag(args, "rows"),
        with_packet=_flag(args, "packet"), with_answered=with_answered,
        subject=_text(args, "subject"), reply=reply, with_report=with_report,
        report_date=report_date, **({"with_question": True} if with_question else {}))
    if page.get("packet_state") == inbox_page.PACKET_BUSY:
        raise ReadRefused(wire.KIND_BUSY, "transcript reader busy")
    return page


def _read_weekly_report(home: Path, args: dict) -> Any:
    """The overseer's weekly report (``date``, default the latest):
    ``{text, error, dates}``, ``dates`` the dated reports present, newest
    first. A successful detail read can include current
    ``occasion_coverage``."""
    _only(args, "date", "detail", "edition")
    date = _text(args, "date")
    from . import inbox_page

    detail = _flag(args, "detail")
    if "edition" in args:
        edition = _number(args, "edition", 2, 2, 99)
        base = {**inbox_page.weekly_report(home, date, edition=edition), "edition": edition}
    else:
        base = inbox_page.weekly_report(home, date)
    base = {**base, "dates": inbox_page.report_dates(home)}
    if detail:
        page = inbox_page.weekly_detail(home, date, base)
        if base.get("text") is not None:
            try:
                from .occasions import states

                # Coverage comes from the store, independently of lesson fires.
                coverage = states.summary(home, events=[]).coverage
                sentence = coverage.get("sentence") if coverage else None
                if coverage and isinstance(sentence, str) and sentence.strip():
                    page["occasion_coverage"] = {**coverage, "sentence": (
                        "How far your agents' work has been searched for moments when a lesson applied, "
                        "as of now: " + sentence)}
            except Exception:  # noqa: BLE001 - optional coverage cannot hide the report
                pass
        return page
    if base.get("text"):
        from . import report_titles, weekly_facts
        heading = weekly_facts.parse_heading(base["text"]) or {}
        day = date or heading.get("date")
        labels = report_titles.labels(home, day, heading.get("run") if day == heading.get("date") else None)
        if labels["headline"] and labels["gist"]:
            base.update(labels)
    return base


def _read_host_state(home: Path, args: dict) -> Any:
    """``{sentinel_mtime, next_job, next}`` (`inbox_page.host_state`): the
    autosync-pause sentinel and the heartbeat's next job, read from the
    cache, never from this process's memory: a service that stopped
    leaves its last heartbeat behind, and the page says what the file
    says."""
    _only(args)
    from . import attention, inbox_page, serve

    state = inbox_page.host_state(home)
    state["next"] = []
    if state["next_job"] is not None:
        # Only pair a fresh sentence with its own schedule. The host can
        # replace the heartbeat between these two reads.
        beat = serve.read_heartbeat(attention.cache_dir(home)) or {}
        if beat.get("next_job") == state["next_job"] and isinstance(beat.get("next"), list):
            state["next"] = beat["next"]
    return state


def _number(args: dict, name: str, default: int, low: int, high: int) -> int:
    value = args.get(name, default)
    if type(value) is not int or not low <= value <= high:
        raise ReadRefused(wire.KIND_BAD_REQUEST, f"{name} must be an integer between {low} and {high}")
    return value


def _day(args: dict, name: str, default: date | None = None) -> date | None:
    text = _text(args, name)
    if text is None:
        return default
    try:
        parsed = date.fromisoformat(text)
        if str(parsed) == text:
            return parsed
    except ValueError:
        pass
    raise ReadRefused(wire.KIND_BAD_REQUEST, f"{name} must be a calendar date (YYYY-MM-DD)")


def _id(args: dict, name: str, pattern: str) -> str:
    value = _text(args, name)
    if not value or not re.fullmatch(pattern, value):
        raise ReadRefused(wire.KIND_BAD_REQUEST, f"invalid {name}")
    return value


def _cursor(args: dict) -> str | None:
    return _id(args, "cursor", r"[0-9a-f]{24}:[0-9]{1,10}") if "cursor" in args else None


def _read_library(home: Path, args: dict) -> dict:
    from . import library_page
    _only(args, "scope", "name", "view", "kind", "cursor", "limit", "overview", "all")
    scope, name = _text(args, "scope"), _text(args, "name")
    whole = _flag(args, "all")
    if whole and (_flag(args, "overview") or "cursor" in args or "limit" in args):
        raise ReadRefused(wire.KIND_BAD_REQUEST, "all takes no cursor, limit or overview")
    view = _text(args, "view") or (None if whole else "place")
    if (scope is None) != (name is None) or (scope and scope not in ("project", "user", "skill")):
        raise ReadRefused(wire.KIND_BAD_REQUEST, "choose a place by scope and name together")
    if view not in library_page.VIEWS and not (whole and view is None):
        raise ReadRefused(wire.KIND_BAD_REQUEST, "unknown library view")
    _gate(home)
    if whole:
        return library_page.library(home, scope=scope, name=name, view=view, kind=_text(args, "kind"), whole=True)
    return library_page.library(home, scope=scope or "user", name=name or "user", view=view,
                                kind=_text(args, "kind"), cursor=_cursor(args),
                                limit=_number(args, "limit", 50, 1, 50), overview=_flag(args, "overview"))


def _read_host_add_info(home: Path, args: dict) -> dict:
    from . import library_page
    _only(args, "scope", "name")
    scope, name = _text(args, "scope"), _text(args, "name")
    if not scope or not name:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "scope and name are required")
    return library_page.host_add_info(home, scope, name)


def _read_decisions(home: Path, args: dict) -> dict:
    from . import decision_page
    _only(args, "from", "to", "day", "kind", "cursor", "limit", "outcomes")
    end = _day(args, "to") or date.today()
    start = _day(args, "from") or end - timedelta(days=20)
    if not 0 <= calendar_days(start, end) < 366:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "choose a range of one to 366 dates")
    day = _text(args, "day")
    if day and day != "all":
        _day(args, "day")
    _gate(home)
    _own_ledger(home)
    return decision_page.decisions(home, start=str(start), end=str(end), day=day, kind=_text(args, "kind"),
                                   cursor=_cursor(args), limit=_number(args, "limit", 50, 1, 50),
                                   outcomes=_flag(args, "outcomes"))


def _read_nightly_run(home: Path, args: dict) -> dict:
    from . import cases, decision_page
    _only(args, "run_id", "case_id", "cursor", "limit", "reasons")
    run = _id(args, "run_id", r"(?:run-)?[0-9a-f]{6,32}")
    case = _id(args, "case_id", cases.CASE_ID_RE.pattern) if "case_id" in args else None
    if case and "cursor" in args:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "choose case_id or cursor")
    return decision_page.nightly_run(home, run, case_id=case, offset=_number(args, "cursor", 0, 0, 2**31),
                                     limit=_number(args, "limit", 8, 1, 200), reasons=_flag(args, "reasons"))


def _read_case_reason(home: Path, args: dict) -> dict:
    from . import cases, decision_page
    _only(args, "case_id")
    return decision_page.case_reason(home, _id(args, "case_id", cases.CASE_ID_RE.pattern))


def _read_weekly_archive(home: Path, args: dict) -> dict:
    from . import inbox_page
    _only(args, "before", "limit")
    _gate(home)
    before = _day(args, "before")
    return inbox_page.weekly_archive(home, str(before) if before else None, _number(args, "limit", 12, 1, 12))


def _read_summary_state(home: Path, args: dict) -> dict:
    from . import decision_page, inbox_page, summarise
    _only(args, "kind", "ref", "packet")
    try:
        kind, ref = summarise.parse_target(f"{_text(args, 'kind')}:{_text(args, 'ref')}")
    except summarise.UsageError as exc:
        raise ReadRefused(wire.KIND_BAD_REQUEST, str(exc)) from exc
    built = args.get("packet")
    if "packet" in args:
        item = built.get("item") if isinstance(built, dict) else None
        if kind != "inbox-item" or not isinstance(item, dict) or item.get("id") != ref:
            raise ReadRefused(wire.KIND_BAD_REQUEST, "packet must belong to the requested inbox item")
    elif kind == "inbox-item":
        items = decision_page.report_packet_items(home, ref)
        # A summary read never requests index warming. The screen already has
        # its bounded packet in the usual flow; a direct lookup obeys its limits.
        token = inbox_page.on_sender_budget.set(None)
        try:
            state, packet, error = inbox_page.packet(home, ref, items=items)
            if state == inbox_page.PACKET_BY_COMMAND:
                return {"ref": ref, "availability": "packet-required", "error": error}
            built = _packet_result(ref, state, packet, error)
        finally:
            inbox_page.on_sender_budget.reset(token)
    return inbox_page.summary_state(home, kind, ref, built=built)


def _read_health_detail(home: Path, args: dict) -> dict:
    from . import health_page
    _only(args, "details")
    _gate(home)
    _own_ledger(home)
    return health_page.health_detail(home, details=_flag(args, "details"))


def _read_nightly_week(home: Path, args: dict) -> dict:
    from . import health_page
    _only(args, "end")
    _gate(home)
    return health_page.nightly_week(home, _day(args, "end") or date.today())


def _read_job_days(home: Path, args: dict) -> dict:
    from . import job_days
    _only(args, "from", "to")
    end = _day(args, "to") or date.today()
    start = _day(args, "from") or end - timedelta(days=20)
    if not 0 <= calendar_days(start, end) < 366:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "choose a range of one to 366 dates")
    _gate(home)
    return job_days.job_days(home, start, end)


def _read_user_model(home: Path, args: dict) -> dict:
    """What self-learn believes about the person (`portrait/page.py`)."""
    from .portrait import page
    _only(args)
    _gate(home)
    return page.data(home)


def _read_user_findings(home: Path, args: dict) -> dict:
    from .portrait import findings

    view = _text(args, "view")
    _gate(home)
    if view in (None, "page"):
        _only(args, "view", "open")
        return findings.page(home, _text(args, "open"))
    if view == "earlier":
        _only(args, "view", "before", "limit")
        limit = args.get("limit", 10)
        if type(limit) is not int or limit < 1:
            raise ReadRefused(wire.KIND_BAD_REQUEST, "limit must be a positive integer")
        return findings.earlier(home, _text(args, "before"), limit)
    raise ReadRefused(wire.KIND_BAD_REQUEST, "choose page or earlier")


def _read_user_discussion(home: Path, args: dict) -> dict:
    """One conversation about the model, with its draft and what that
    would change (`portrait/discuss.py`)."""
    from .portrait import discuss, page
    _only(args, "id")
    _gate(home)
    try:
        return discuss.data(home, _id(args, "id", discuss.ID_RE.pattern))
    except page.PageError as exc:
        raise ReadRefused(wire.KIND_BAD_REQUEST, str(exc)) from exc


READS: dict[str, Callable[[Path, dict], Any]] = {
    "user-discussion": _read_user_discussion,
    "user-model": _read_user_model,
    "user-findings": _read_user_findings,
    "library": _read_library,
    "host-add-info": _read_host_add_info,
    "decisions": _read_decisions,
    "nightly-run": _read_nightly_run,
    "case-reason": _read_case_reason,
    "weekly-archive": _read_weekly_archive,
    "summary-state": _read_summary_state,
    "health-detail": _read_health_detail,
    "nightly-week": _read_nightly_week,
    "job-days": _read_job_days,
    "attention": _read_attention,
    "list": _read_list,
    "status": _read_status,
    "report": _read_report,
    "rule-use": rule_use.read,
    "mine-status": _read_mine_status,
    "config": _read_config,
    "locate": _read_locate,
    "record": _read_record,
    "lessons": _read_lessons,
    "buckets": _read_buckets,
    "bucket": _read_bucket,
    "packet": _read_packet,
    "inbox-item": _read_inbox_item,
    "weekly-report": _read_weekly_report,
    "host-state": _read_host_state,
}


# ------------------------------------------------------- filing usage events
#
# `report` is a flushing verb (11 §4.2): run as a command it files the usage
# events that wait in the spool before it counts them. The read above does
# not, so that reading never writes; this is where the filing went. It is a
# `telemetry flush` command, not a call: the flush commits to the ledger
# under the commit lock and pushes, and a command does that exactly as it
# always has, beside whatever job this process is running, and can be
# stopped if the push hangs. Its commit is stamped as every flush a
# command starts is stamped (11 §4.2).

USAGE_FILING_EVERY_SECS = 600.0
_USAGE_FILING_TIMEOUT_SECS = 120.0
_usage_clock = time.monotonic
_USAGE_DUE_LOCK = threading.Lock()
_USAGE_FILING_LOCK = threading.Lock()
_usage_last_started: dict[str, float] = {}
#: Off inside ``self-learn read``: a command that only reads must not file
#: anything, and a process that ends as soon as it has printed is no place
#: to start a filing that commits and pushes.
#: Set while the listener makes an answer: this process is the background
#: service, and what it says of its environment is about the jobs it runs.
answering: contextvars.ContextVar[bool] = contextvars.ContextVar("self_learn_reads_answering", default=False)
_UPKEEP: contextvars.ContextVar[bool] = contextvars.ContextVar("self_learn_reads_upkeep", default=True)


_filing_thread: threading.Thread | None = None


def _flush_argv() -> list[str]:
    return [sys.executable, "-m", "self_learn.cli", "telemetry", "flush"]


def _run_flush(home: Path) -> str | None:
    """One ``telemetry flush`` for *home*; ``None`` when it worked, else
    one line. The one call the tests stub. Run through
    ``procs.run_bounded``: the command gets a process group of its own,
    and after ``_USAGE_FILING_TIMEOUT_SECS`` it is stopped together with
    whatever it started (a push under it)."""
    return _run_child(home, _flush_argv(), _USAGE_FILING_TIMEOUT_SECS)


def _run_child(home: Path, argv: list[str], timeout: float, *, cancel: threading.Event | None = None) -> str | None:
    from .primitives import procs

    env = dict(os.environ, SELF_LEARN_HOME=str(home))
    try:
        done = procs.run_bounded(argv, timeout=timeout, env=env, cancel=cancel)
    except procs.BoundedCancelled:
        return None  # an intentional listener shutdown
    except subprocess.TimeoutExpired:
        return f"stopped after {timeout:.0f}s"
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"[:300]
    if done.returncode == 0:
        return None
    last = str(done.stderr or "").strip().splitlines()[-1:] or [""]
    return f"exit {done.returncode}: {last[0]}"[:300]


def settle_filing(timeout: float) -> bool:
    """Wait up to *timeout* seconds for a filing in flight to finish, so
    that the process can end or replace itself without leaving a flush
    behind it. True when none is running at the end. Never raises."""
    thread = _filing_thread
    if thread is None or not thread.is_alive():
        return True
    with contextlib.suppress(Exception):
        thread.join(max(0.0, timeout))
    return not thread.is_alive()


def _file_usage(home: Path) -> None:
    if not _USAGE_FILING_LOCK.acquire(blocking=False):
        return  # one is running
    try:
        problem = _run_flush(home)
        if problem:
            print(f"serve: usage events were not filed: {problem}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - upkeep never takes a thread down loudly
        print(f"serve: usage events were not filed: {type(exc).__name__}: {exc}", file=sys.stderr)
    finally:
        _USAGE_FILING_LOCK.release()


def _file_usage_if_due(home: Path, report_data: object) -> bool:
    """Start filing, on a thread of its own, when *report_data* says events
    wait and the last attempt for *home* is old enough. True when started.
    Never raises, and never delays the answer. Never in ``self-learn
    read`` (:func:`answer_without_upkeep`)."""
    if not _UPKEEP.get():
        return False
    try:
        filing =report_data.get("telemetry_filing") if isinstance(report_data, dict) else None
        if not isinstance(filing, dict) or not filing.get("waiting"):
            return False
        key = str(home)
        with _USAGE_DUE_LOCK:
            now = _usage_clock()
            last = _usage_last_started.get(key)
            if last is not None and now - last < USAGE_FILING_EVERY_SECS:
                return False
            _usage_last_started[key] = now
        global _filing_thread
        thread = threading.Thread(target=_file_usage, args=(home,), name="self-learn-file-usage", daemon=True)
        _filing_thread = thread
        thread.start()
        return True
    except Exception:  # noqa: BLE001
        return False


# A fresh interpreter writes its own code hash and gives the parse memory back.
_WARM_EVERY_SECS = 600.0
_WARM_TIMEOUT_SECS = 180.0  # a full cold parse measured 40 s before other jobs competed for I/O
_WARM_CLOSE_GRACE_SECS = 5.0
REBUILD_REEXEC_WAIT_SECS = _WARM_TIMEOUT_SECS + 30.0  # time to stop and reap the process group
_warm_lock = threading.Lock()
_warm_thread: threading.Thread | None = None
_warm_last_started: dict[Path, float] = {}


def _run_warm(home: Path, cancel: threading.Event) -> str | None:
    return _run_child(home, [sys.executable, "-m", "self_learn.cli", "provenance", "warm", "--json"],
                      _WARM_TIMEOUT_SECS, cancel=cancel)


def _warm_index(home: Path, cancel: threading.Event) -> None:
    try:
        problem = _run_warm(home, cancel)
    except Exception as exc:  # a failed attempt never changes the packet answer
        problem = f"{type(exc).__name__}: {exc}"
    if problem:
        print(f"serve: sender index rebuild failed: {problem}", file=sys.stderr)


@contextlib.contextmanager
def settling_rebuild(timeout: float):
    """Exclude new starts while stopping or replacing this process. Give the child a bounded wait."""
    with _warm_lock:
        if _warm_thread is not None and _warm_thread.is_alive():
            _warm_thread.join(timeout)
        yield


# ------------------------------------------------------------- stale code
#
# "Did the code change" is answered the way the service answers it when it
# decides to restart itself: by the CONTENT of the package's source files
# (`serve.code_fingerprint`). A file that was only touched, or rewritten
# with the same bytes (a checkout, an edit taken back), is the same code,
# and the service will never restart over it; refusing reads over it would
# switch the listener off for good. The content is read only when the
# files' sizes or times have moved since the last look.

_STALE_CHECK_EVERY_SECS = 2.0
_stale_lock = threading.Lock()
_stale_state: dict[str, Any] = {"at": None, "stale": False, "loaded": None, "seen": None}


def _files_now() -> str:
    """A cheap signature of the source files as they are on disk now (each
    file's path, size and modification time: `record_cache`). Only a hint
    that the content is worth reading again."""
    from . import record_cache

    return record_cache._signature()  # noqa: SLF001


def _code_now() -> str | None:
    """The content fingerprint of the package's source on disk now."""
    from . import serve

    return serve.code_fingerprint()


def remember_loaded_code() -> None:
    """Take the fingerprint of the code as it is now as the code this
    process runs. Called when the listener starts, beside loading the
    readers."""
    with _stale_lock:
        try:
            loaded = _code_now()
        except Exception:  # noqa: BLE001
            loaded = None
        _stale_state.update(at=None, stale=loaded is None, loaded=loaded, seen=None)


def code_is_stale() -> bool:
    """Whether the code on disk differs from the code this process runs.
    Looked at again at most every ``_STALE_CHECK_EVERY_SECS``. Not for
    good: code put back as it was is the running code again. A fingerprint
    that cannot be worked out, now or when the listener started, counts as
    stale (unknown code answers nothing; the service's own restart puts it
    right). Each change of the answer is one line on stderr."""
    with _stale_lock:
        now = time.monotonic()
        if _stale_state["at"] is not None and now - _stale_state["at"] < _STALE_CHECK_EVERY_SECS:
            return bool(_stale_state["stale"])
        _stale_state["at"] = now
        try:
            if _stale_state["loaded"] is None:
                # No fingerprint was taken when the listener started, so
                # what this process runs is unknown: whatever is on disk
                # now must not be adopted as "the running code".
                raise LookupError("no fingerprint of the running code")
            seen = _files_now()
            if seen and seen == _stale_state["seen"]:
                return bool(_stale_state["stale"])
            on_disk = _code_now()
            stale = _stale_state["loaded"] is None or on_disk is None or on_disk != _stale_state["loaded"]
            _stale_state["seen"] = seen or None
        except Exception:  # noqa: BLE001
            stale = True
            _stale_state["seen"] = None
        if stale != _stale_state["stale"]:
            print(
                "serve: the self-learn code on disk has changed; reads are left to the command "
                "until this process restarts onto it." if stale else
                "serve: the self-learn code on disk is the running code again; answering reads.",
                file=sys.stderr,
            )
        _stale_state["stale"] = stale
        return stale


def answer(home: Path, request: object) -> dict:
    """The answer to one decoded request. Never raises."""
    try:
        if not isinstance(request, dict) or request.get("v") != wire.VERSION:
            raise ReadRefused(wire.KIND_BAD_REQUEST, "not a request this listener understands")
        asked_home, name, args = request.get("home"), request.get("read"), request.get("args", {})
        if not isinstance(asked_home, str) or not isinstance(name, str) or not isinstance(args, dict):
            raise ReadRefused(wire.KIND_BAD_REQUEST, "home and read must be text, args an object")
        if Path(asked_home).expanduser().resolve() != Path(home).expanduser().resolve():
            raise ReadRefused(wire.KIND_WRONG_HOME, "this service serves another ledger")
        reader = READS.get(name)
        if reader is None:
            raise ReadRefused(wire.KIND_UNKNOWN_READ, f"no read named {name}")
        data = reader(Path(home), args)
        # As the command's JSON would parse: the same types, nothing shared.
        return {"v": wire.VERSION, "ok": True, "data": json.loads(json.dumps(data, ensure_ascii=False))}
    except ReadRefused as exc:
        return {"v": wire.VERSION, "ok": False, "kind": exc.kind, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - one request's failure, never the service's
        return {"v": wire.VERSION, "ok": False, "kind": wire.KIND_FAILED,
                "error": f"the read failed: {type(exc).__name__}: {exc}"[:500]}


def answer_without_upkeep(home: Path, request: object) -> dict:
    """:func:`answer`, made exactly as the listener makes it, but with no
    upkeep beside it (no usage filing after a ``report`` read): what
    ``self-learn read`` prints. Never raises."""
    token = _UPKEEP.set(False)
    try:
        return answer(home, request)
    finally:
        _UPKEEP.reset(token)


# --------------------------------------------------------------- the listener


def _is_packet_request(request: object) -> bool:
    """Whether *request* builds an inbox packet (and may sweep transcripts):
    capped at :data:`MAX_PACKETS_AT_ONCE` so transcript-quoting packets
    never take all :data:`MAX_AT_ONCE` turns from fast reads."""
    if not isinstance(request, dict):
        return False
    read = request.get("read")
    if read == "packet":
        return True
    if read == "summary-state":
        args = request.get("args")
        return isinstance(args, dict) and args.get("kind") == "inbox-item"
    if read == "inbox-item":
        args = request.get("args")
        return isinstance(args, dict) and args.get("packet") is True
    return False


def _stale_reply() -> dict:
    return {"v": wire.VERSION, "ok": False, "kind": wire.KIND_STALE_CODE,
            "error": "this service has not restarted onto the code now on disk"}


class Listener:
    """A running listener: one thread accepts, each request is answered on
    a thread of its own, at most ``MAX_AT_ONCE`` at a time (and at most
    ``MAX_PACKETS_AT_ONCE`` packet builds at a time).
    :meth:`close` stops it at once and removes its socket."""

    def __init__(self, sock: socket.socket, path: Path, home: Path) -> None:
        self._sock = sock
        self.path = path
        self.home = home
        self.turns = threading.BoundedSemaphore(MAX_AT_ONCE)
        self.packet_turns = threading.BoundedSemaphore(MAX_PACKETS_AT_ONCE)
        self._closed = threading.Event()
        self._warm_cancel = threading.Event()
        self._rebuild: threading.Thread | None = None
        try:
            self._inode: int | None = os.stat(path).st_ino
        except OSError:
            self._inode = None
        self._thread = threading.Thread(target=self._accept, name="self-learn-reads", daemon=True)
        self._thread.start()

    def warm_if_due(self, *, startup: bool = False) -> None:
        from . import provenance

        global _warm_thread
        if not _warm_lock.acquire(blocking=False):
            return  # another start or the service is settling for re-exec
        try:
            if self._closed.is_set() or (_warm_thread is not None and _warm_thread.is_alive()):
                return
            now = time.monotonic()
            last = _warm_last_started.get(self.home)
            if last is not None and now - last < _WARM_EVERY_SECS:
                return
            if code_is_stale() or not provenance.disk_cache_enabled():
                return
            if startup and provenance.saved_index_usable():
                return
            _warm_last_started[self.home] = now
            _warm_thread = threading.Thread(target=_warm_index, args=(self.home, self._warm_cancel),
                                            name="self-learn-warm-index", daemon=True)
            _warm_thread.start()
            self._rebuild = _warm_thread
        except Exception as exc:
            print(f"serve: sender index rebuild failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        finally:
            _warm_lock.release()

    def _accept(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _addr = self._sock.accept()
            except OSError:
                if self._closed.is_set():
                    return
                time.sleep(0.05)  # out of file handles for a moment: try again
                continue
            if self._closed.is_set():
                with contextlib.suppress(OSError):
                    conn.close()
                return
            try:
                threading.Thread(target=self._serve, args=(conn,), name="self-learn-read",
                                 daemon=True).start()
            except Exception:  # noqa: BLE001 - no thread to spare: this caller asks the command
                with contextlib.suppress(OSError):
                    conn.close()

    def _serve(self, conn: socket.socket) -> None:
        from . import inbox_page

        token = inbox_page.on_sender_budget.set(self.warm_if_due)
        answering.set(True)  # for good: the thread ends with this answer
        try:
            conn.settimeout(_REQUEST_TIMEOUT_SECS)
            line = wire.read_line(conn, wire.MAX_REQUEST_BYTES)
            if line is None:
                return
            try:
                request = json.loads(line)
            except ValueError:
                request = None
            if code_is_stale():
                reply = _stale_reply()
            else:
                is_packet = _is_packet_request(request)
                if is_packet and not self.packet_turns.acquire(timeout=_TURN_WAIT_SECS):
                    reply = {"v": wire.VERSION, "ok": False, "kind": wire.KIND_BUSY, "error": "busy"}
                else:
                    try:
                        if not self.turns.acquire(timeout=_TURN_WAIT_SECS):
                            reply = {"v": wire.VERSION, "ok": False, "kind": wire.KIND_BUSY, "error": "busy"}
                        else:
                            try:
                                reply = _stale_reply() if code_is_stale() else answer(self.home, request)
                                # A quoted statement can wait for the transcript turn
                                # inside the build. The publication check also reuses
                                # a freshness sample younger than two seconds.
                                if is_packet and reply.get("ok") and code_is_stale():
                                    reply = _stale_reply()
                            finally:
                                self.turns.release()
                    finally:
                        if is_packet:
                            self.packet_turns.release()
            conn.settimeout(30.0)
            conn.sendall(wire.encode(reply))
        except Exception:  # noqa: BLE001 - a client that went away is not news
            pass
        finally:
            inbox_page.on_sender_budget.reset(token)
            with contextlib.suppress(OSError):
                conn.close()

    def close(self) -> None:
        """Stop accepting now, remove the socket if it is still this
        listener's, stop and reap its rebuild, and give a filing a moment to finish."""
        self._close_socket()
        # Synchronize with a start already admitted before the socket closed.
        # Only stop the child this listener started.
        with _warm_lock:
            rebuild = self._rebuild
        if rebuild is not None and rebuild.is_alive():
            rebuild.join(_WARM_CLOSE_GRACE_SECS)
            if rebuild.is_alive():
                self._warm_cancel.set()
                rebuild.join()
        settle_filing(5.0)

    def _close_socket(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        # Wake the accepting thread: a shutdown does that on Linux, and a
        # connection does it anywhere.
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(Exception):
            with wire.address(self.path) as where:
                if where is not None:
                    _someone_listens(where)
        with contextlib.suppress(OSError):
            self._sock.close()
        with contextlib.suppress(Exception):
            self._thread.join(1.0)
        with contextlib.suppress(OSError):
            if self._inode is not None and os.stat(self.path).st_ino == self._inode:
                self.path.unlink()


def _switch_on(home: Path) -> bool:
    """The ``serve.reads`` setting; one that cannot be read is on, as the
    default is."""
    try:
        from . import settings

        value, _source = settings.resolve_setting(home, settings.by_name("serve.reads"))
        return bool(value)
    except Exception:  # noqa: BLE001
        return True


def _someone_listens(where: str) -> bool:
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(wire.CONNECT_TIMEOUT_SECS)
        probe.connect(where)
        return True
    except OSError:
        return False
    finally:
        probe.close()


def _load_readers() -> None:
    """Load every module a read uses, now, from the code this process
    started with: a request must never be the first to import one, after
    the files on disk have changed."""
    from . import (  # noqa: F401
        # `ask`: a packet's "can the ask agent run" line asks it whether a
        # turn would bill money (`attention._billing_reason`).
        # `provenance` and `transcript_lines`: a packet quoting an agent
        # transcript resolves lines and sweeps sends.
        ask, attention, attention_answers, attention_packet, cases, cli, grant_uses, hosts, inbox_page,
        decision_page, health_page, job_days, library_page, page_slice, premise_sweep, summarise, weekly_facts,
        ledger, ledger_ops, lesson_titles, places, provenance, record_cache, record_page, records, refs, report,
        report_answers,
        scan, sentinel, series, serve, settings, settings_plain, statements, telemetry, transcript_lines, workspace,
    )
    from .accounts import display  # noqa: F401  (the current account order on the settings page)
    from .occasions import spend, states, store  # noqa: F401
    from .overseer import conversation  # noqa: F401
    from .portrait import discuss, findings, job  # noqa: F401
    # The writer arrives separately. Preload it when installed.
    from importlib import import_module
    from importlib.util import find_spec
    writer = f"{__package__}.portrait.findings_write"
    if find_spec(writer) is not None:
        import_module(writer)
    from .primitives import fsops, locks, names, procs, text  # noqa: F401

    # Bind the lazy platform backends before a landing can change them.
    fsops._backend()  # noqa: SLF001
    names._backend()  # noqa: SLF001
    locks._backend()  # noqa: SLF001
    procs._backend()  # noqa: SLF001

    remember_loaded_code()


def start(home: Path | str) -> Listener | None:
    """Start listening for *home*, or return ``None`` and say why on
    stderr: the setting is off, the platform has no Unix sockets, another
    process already listens there, or the socket could not be made. The
    service runs the same either way. Never raises.

    The socket is made under a name of its own, given its mode, and only
    then moved onto the name clients use and told to listen: nobody can
    reach it before it is private, a socket a dead process left behind is
    replaced in one step, and a step that fails leaves nothing behind."""
    home = Path(home)
    if os.name == "nt" or not hasattr(socket, "AF_UNIX"):
        return None
    sock: socket.socket | None = None
    making: Path | None = None
    try:
        if not _switch_on(home):
            return None
        _load_readers()
        path = wire.socket_path(home)
        path.parent.mkdir(parents=True, exist_ok=True)
        with wire.address(path) as where:
            if where is None:
                print(f"serve: not answering reads: no socket address for {path}", file=sys.stderr)
                return None
            if (path.exists() or path.is_symlink()) and _someone_listens(where):
                print(f"serve: not answering reads: another process listens on {path}", file=sys.stderr)
                return None
        making = path.with_name(f".{wire.SOCKET_NAME}.{os.getpid()}.making")
        with contextlib.suppress(FileNotFoundError):
            making.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        with wire.address(making) as making_where:
            if making_where is None:
                raise OSError(f"no socket address for {making}")
            sock.bind(making_where)
        os.chmod(making, 0o600)
        os.replace(making, path)
        making = None
        sock.listen(16)
        listener = Listener(sock, path, home)
        sock = None
        listener.warm_if_due(startup=True)
        return listener
    except Exception as exc:  # noqa: BLE001 - the scheduler matters more than the listener
        print(f"serve: not answering reads: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None
    finally:
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()
        if making is not None:
            with contextlib.suppress(OSError):
                making.unlink()
