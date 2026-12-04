"""What an inbox item's page shows, gathered for the web UI (02 §3a.10b).

The web UI shows the inbox; it does not gather it. These functions read
what an item's page and its actions need (the list, the item's
conversation, its packet, how a reply would be recorded, an answered ask
that can still change, the item's weekly report) and give back plain
values. The host service's read listener answers with them
(:mod:`self_learn.reads`: the ``inbox-item``, ``packet``,
``weekly-report`` and ``host-state`` reads), and ``self-learn read``
prints the same answers when the service gives none.

Each is as forgiving as the web UI code it replaced (the UI's
``ledger.py`` before this change):

- a malformed item id or an unreadable transcript file is an empty
  conversation (``workspace.rows`` refuses the id before any path is
  built);
- a preview that cannot be read says so in ``problem`` and claims nothing;
- an answered ask, or the item that took one over, that cannot be read is
  ``None``: it offers no change;
- a weekly report that is missing or unreadable is its error text.

The packet is built here for ledger items and items that quote an agent
transcript alike (``attention_packet.build(..., bounded=True)``):
an item that exceeds its transcript budget or names files (``look_at``) is left
to the ``attention packet`` command, a process that can be stopped and
gives its memory back. Once no packet build is in flight, cached whole-
transcript line tuples (:func:`self_learn.refs._lines_cached`) are cleared
so a long-lived host service does not retain whole transcripts between
clicks.

Reads only: nothing here writes to the ledger, takes the commit lock, or starts a
job or a model call. Two things may run as they do in the command: the
inbox reader's one bounded ``systemctl --user is-active`` check, and, for
a hand-edited case only, the ``git log`` and ``git show`` of that case
file (``cases.decided_text``).
"""

from __future__ import annotations

import contextvars
import json
from itertools import islice
import re
import sys
import threading
from pathlib import Path
from typing import Any, Callable

#: An inbox item's id (``attention.item_id``; ``workspace.ITEM_ID_RE``).
ITEM_ID_RE = re.compile(r"^att-[0-9a-f]{12}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

#: What became of an item's packet (``packet_state``).
PACKET_OK = "ok"
PACKET_UNKNOWN = "unknown"
PACKET_FAILED = "failed"
PACKET_BUSY = "busy"
#: Left to ``self-learn attention packet <id> --json``: the item names
#: arbitrary files to look at (``look_at``) or exceeds the transcript budget.
PACKET_BY_COMMAND = "command"

#: The item kind whose page carries its weekly report's "In short" box.
OVERSEER_RUN = "decided.overseer-run"

# Only socket request threads install the listener's upkeep callback.
on_sender_budget: contextvars.ContextVar[Callable[[], None] | None] = contextvars.ContextVar(
    "on_sender_budget", default=None
)

_PACKET_CACHE_LOCK = threading.Lock()
_IN_FLIGHT_PACKETS = 0


def _release_transcript_lines() -> None:
    """Drop whole-transcript line tuples cached by :mod:`refs` once no
    packet build is in flight, so a long-lived host service does not pin
    up to 16 whole transcripts in RAM between clicks (02 §3a.10b)."""
    refs = sys.modules.get("self_learn.refs")
    clear = getattr(getattr(refs, "_lines_cached", None), "cache_clear", None)
    if callable(clear):
        clear()


# ------------------------------------------------------------------ the packet


def packet(home: Path, item_id: str, *, items: list[dict] | None = None) -> tuple[str, dict | None, str | None]:
    """``(state, packet, error)`` for item *item_id*: the packet
    ``attention packet <id> --json`` prints (``PACKET_OK``), or
    ``PACKET_UNKNOWN`` (no item has that id: the command's exit 2), or
    ``PACKET_FAILED`` with the command's own words (its exit 1), or
    ``PACKET_BY_COMMAND`` when the item names files to look at
    (``look_at``) or exceeds the transcript budget, or ``PACKET_BUSY`` when the transcript
    turn is occupied. *items*: the inbox's items, already read beside the list
    (``attention.read_with_items``) and holding the item. Never raises."""
    from . import attention_packet, cases, provenance

    if not isinstance(item_id, str) or ITEM_ID_RE.fullmatch(item_id) is None:
        return PACKET_UNKNOWN, None, f"self-learn attention packet: unknown or expired item {item_id}"
    global _IN_FLIGHT_PACKETS
    with _PACKET_CACHE_LOCK:
        _IN_FLIGHT_PACKETS += 1
    try:
        built = attention_packet.build(home, item_id, decided_reader=cases.decided_text,
                                       items=items, bounded=True)
    except attention_packet.UnknownItem:
        return PACKET_UNKNOWN, None, f"self-learn attention packet: unknown or expired item {item_id}"
    except attention_packet.TranscriptBusy:
        return PACKET_BUSY, None, "transcript reader busy"
    except provenance.SenderScanBudget as exc:
        if (rebuild := on_sender_budget.get()) is not None:
            rebuild()
        return PACKET_BY_COMMAND, None, str(exc)
    except provenance.NotSmall as exc:
        return PACKET_BY_COMMAND, None, str(exc)
    except attention_packet.OutsideLedger:
        return PACKET_BY_COMMAND, None, None
    except Exception as exc:  # noqa: BLE001 - the command's exit 1, in its words
        return PACKET_FAILED, None, (f"self-learn attention packet: the packet could not be built: "
                                     f"{type(exc).__name__}: {exc}")
    finally:
        with _PACKET_CACHE_LOCK:
            _IN_FLIGHT_PACKETS -= 1
            if _IN_FLIGHT_PACKETS == 0:
                _release_transcript_lines()
    return PACKET_OK, built, None


# ------------------------------------------------------- conversation, answers


def rows(home: Path, item_id: str) -> list[dict]:
    """The item's workspace transcript rows: sealed ones, then those kept
    on this machine while the ledger is STOPPED (``t: null``), as
    ``workspace.rows`` reads them. A malformed id or an unreadable file is
    an empty conversation."""
    from . import workspace

    try:
        return list(workspace.rows(home, item_id))
    except (ValueError, OSError):
        return []


def preview(home: Path, item_id: str, *, text: str | None, draft_id: str | None,
            option: str | None = None) -> dict:
    """How the answer verb would record this reply
    (``attention_answers.preview``: the draft id, then the 40-character
    match against the agent's text), read-only. A preview that cannot be
    read says so and claims nothing."""
    from . import attention_answers

    try:
        return dict(attention_answers.preview(home, item_id, text=text, draft_id=draft_id,
                                              option=option))
    except (ValueError, OSError) as exc:
        return {"origin": None, "recorded_as": None, "matched": None,
                "problem": f"how it would be recorded could not be read ({exc})"}


def answered(home: Path, *, item_id: str | None = None, subject: str | None = None) -> dict | None:
    """An ask already answered whose answer can still change
    (``attention_answers.answered_item``), by item id or by the ask's
    subject; ``None`` when there is none or it cannot be read."""
    from . import attention_answers

    try:
        found = attention_answers.answered_item(home, item_id=item_id, subject=subject)
    except Exception:  # noqa: BLE001 - an unreadable index offers no change
        return None
    return dict(found) if isinstance(found, dict) else None


def successor(home: Path, item_id: str) -> dict | None:
    """The listed item that took over the answered ask *item_id*
    (``attention_answers.ask_successor``), or ``None``."""
    from . import attention_answers

    try:
        found = attention_answers.ask_successor(home, item_id)
    except Exception:  # noqa: BLE001 - an unreadable index names nothing
        return None
    return dict(found) if isinstance(found, dict) else None


# ------------------------------------------------------------- weekly report


def report_date(item: object) -> str | None:
    """The date of the weekly report an overseer run's item names (its
    ``source.report``, else its ``report``), when it is one; else
    ``None``. The web UI's "In short" box reads the same rule from here."""
    if not isinstance(item, dict) or item.get("kind") != OVERSEER_RUN:
        return None
    source = item.get("source")
    date = source.get("report") if isinstance(source, dict) else None
    date = date or item.get("report")
    return date if isinstance(date, str) and _DATE_RE.match(date) else None


#: :func:`report_date`, under a name :func:`item_page`'s own ``report_date``
#: argument does not hide.
_report_date_of = report_date


#: A weekly report's ``error`` when there is none to show (an answer, not a
#: failure: a page may remember it). Any other error is a read that failed.
NO_REPORT_YET = "no weekly report has been written yet"
NO_SUCH_REPORT = "no such report"
NO_REPORT = (NO_REPORT_YET, NO_SUCH_REPORT)


def weekly_report(home: Path, date: str | None = None, *, edition: int | None = None) -> dict:
    """The overseer's weekly report as markdown: ``latest-report.md``, or
    ``<date>-report.md`` for a ``YYYY-MM-DD`` date (anything else reads as
    absent, never as a path). ``{"text", "error"}``, exactly one set; an
    ``error`` in :data:`NO_REPORT` means there is no such report, any other
    that it could not be read."""
    if date is not None and (not isinstance(date, str) or not _DATE_RE.match(date)):
        return {"text": None, "error": NO_SUCH_REPORT}
    if edition is not None and (date is None or type(edition) is not int or not 2 <= edition <= 99):
        return {"text": None, "error": NO_SUCH_REPORT}
    suffix = f"-{edition}" if edition else ""
    path = Path(home) / "overseer" / (f"{date}-report{suffix}.md" if date else "latest-report.md")
    if edition and path.resolve() != home.resolve() / path.relative_to(home):
        return {"text": None, "error": NO_SUCH_REPORT}
    try:
        return {"text": path.read_bytes().decode("utf-8"), "error": None}
    except FileNotFoundError:
        return {"text": None, "error": NO_REPORT_YET if date is None else NO_SUCH_REPORT}
    except (OSError, UnicodeDecodeError) as exc:
        return {"text": None, "error": f"the report could not be read: {exc}"}


def run_report(home: Path, date: str | None, item_id: str) -> dict:
    """Resolve an inbox publication by the run in its own heading."""
    from . import attention, report_titles, weekly_facts

    if not date or not _DATE_RE.fullmatch(date):
        return {"text": None, "error": NO_SUCH_REPORT}
    editions = report_titles.publication_paths(home).get(date, {})
    legacy = None
    for path in (*editions.values(), home / "overseer/latest-report.md"):
        if not path.is_file() or path.resolve() != home.resolve() / path.relative_to(home):
            continue
        try:
            with path.open(encoding="utf-8", newline="") as stream:
                first = stream.readline(1024)
                header = weekly_facts.parse_heading(first) or {}
                if header.get("date") == date and header.get("run") and attention.item_id(
                    OVERSEER_RUN, str(header["run"])
                ) == item_id:
                    return {"text": first + stream.read(), "error": None}
                if not header and path == editions.get(1) and len(editions) == 1:
                    legacy = first + stream.read()
        except (OSError, ValueError):
            continue
    # A headerless dated archive predates numbered editions. It can still
    # be attributed when exactly one published run names this day.
    if legacy is not None:
        ids = []
        for manifest in (home / "cases/runs").glob("*.json"):
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (isinstance(data, dict) and data.get("actor") == "overseer"
                    and data.get("status") in {"complete", "closed"}
                    and (data.get("date") or data.get("week")) == date):
                ids.append(attention.item_id(OVERSEER_RUN, str(data.get("run_id") or manifest.stem)))
        if ids == [item_id]:
            return {"text": legacy, "error": None}
    return {"text": None, "error": NO_SUCH_REPORT}


def report_dates(home: Path) -> list[str]:
    """The dated reports present, newest first."""
    folder = Path(home) / "overseer"
    try:
        names = [p.name[: -len("-report.md")] for p in folder.glob("*-report.md")]
    except OSError:
        return []
    return sorted((n for n in names if _DATE_RE.match(n)), reverse=True)


# ------------------------------------------------------------- host state


def host_state(home: Path) -> dict:
    """What the cache holds about the jobs and the ledger's syncing:
    ``sentinel_mtime``, the autosync-pause sentinel's modification time
    (``sentinel.sentinel_path``, one per machine), or ``None``; and
    ``next_job``, the host service's own words for when its jobs next run
    (its heartbeat's ``next_job``), ``None`` when there is no heartbeat,
    when it is older than one tick (a host that stopped leaves its last
    file behind, and its ``next_job`` is no longer a promise), or when it
    names nothing. Never raises."""
    from . import sentinel

    try:
        mtime: float | None = sentinel.sentinel_path().stat().st_mtime
    except OSError:
        mtime = None
    return {"sentinel_mtime": mtime, "next_job": _next_job(home)}


def _next_job(home: Path) -> str | None:
    from . import attention, serve

    try:
        cache = attention.cache_dir(home)
        if not serve.heartbeat_is_fresh(cache):
            return None
        beat = serve.read_heartbeat(cache)
    except Exception:  # noqa: BLE001 - a missing line, never a failed read
        return None
    value = (beat or {}).get("next_job")
    return value.strip() if isinstance(value, str) and value.strip() else None


# ------------------------------------------------------------- one item's page


def item_page(home: Path, item_id: str, *, with_list: bool = True, with_rows: bool = False,
              with_packet: bool = False, with_answered: bool = False, subject: str | None = None,
              reply: dict | None = None, with_report: bool = False,
              report_date: str | None = None, with_question: bool = False) -> dict:
    """What one inbox item's page, or one action on it, needs, in one
    answer. As asked:

    - ``list``: the inbox (``attention --json``'s document);
    - ``rows``: the item's conversation (:func:`rows`);
    - ``packet``, ``packet_state``, ``packet_error``: its packet
      (:func:`packet`), built from the same reading of the inbox as the list
      when the list holds the item;
    - ``answered`` and ``successor``: when the list does not hold the item,
      the answered ask it names (:func:`answered`) or, when it names none,
      the item that took that ask over (:func:`successor`); both ``None``
      for a listed item or a malformed id;
    - ``answered_for_subject``: the answered ask under *subject*;
    - ``preview``: how *reply* (``text``, ``draft_id``, ``option``) would be
      recorded (:func:`preview`);
    - ``report``: for a listed overseer run, ``{date, text, error}`` of the
      weekly report it names (:func:`report_date`), else ``None``; or, with
      *report_date* (a caller that read the list already), that report's
      (:func:`weekly_report`: anything but a ``YYYY-MM-DD`` is "no such
      report", never a path).

    ``with_answered`` and ``with_report`` need the list."""
    from . import attention

    home = Path(home)
    out: dict[str, Any] = {}
    collected: list[dict] = []
    listed: dict | None = None
    if with_list:
        document, collected = attention.read_with_items(home)
        out["list"] = document
        listed = next((i for i in document.get("items") or []
                       if isinstance(i, dict) and i.get("id") == item_id), None)
    if with_rows:
        out["rows"] = rows(home, item_id)
    if with_packet:
        # The list's own reading of the inbox, when it holds the item: the
        # inbox is read once for both (an item older than the list's window
        # is not in it, and the packet reads every item itself).
        own = collected if any(i.get("id") == item_id for i in collected) else None
        state, built, error = packet(home, item_id, items=own)
        out.update(packet=built, packet_state=state, packet_error=error)
        if built and (built.get("item") or {}).get("kind") == "decided.steward-run":
            out["summary"] = summary_state(home, "inbox-item", item_id, built=built)
    if with_answered or (with_question and listed is None):
        found = gone = None
        if listed is None and ITEM_ID_RE.fullmatch(item_id):
            found = answered(home, item_id=item_id)
            gone = successor(home, item_id) if found is None else None
        out.update(answered=found, successor=gone)
    if subject is not None:
        out["answered_for_subject"] = answered(home, subject=subject)
    if reply is not None:
        out["preview"] = preview(home, item_id, text=reply.get("text"),
                                 draft_id=reply.get("draft_id"), option=reply.get("option"))
    if with_report or report_date is not None:
        date = report_date if report_date is not None else _report_date_of(listed)
        if date is None:
            out["report"] = None
        else:
            report = run_report(home, date, item_id)
            if report_date and listed is None and report["error"] == NO_SUCH_REPORT:
                # Explicit date-only reads may request another week's archive.
                item = attention.find(home, item_id)
                if _report_date_of(item) != date:
                    report = weekly_report(home, date)
            out["report"] = {"date": date, **report}
    if with_question:
        selected = listed or out.get("answered") or out.get("successor")
        out["report_question"] = item_report_question(home, selected, day=report_date)
    return out


def archive_headers(home: Path, *, start: str = "", end: str = "9999", before: str | None = None,
                    limit: int | None = None, include_latest: bool = False):
    """Read bounded headings for the selected dates, preserving date-based pagination."""
    from . import report_titles, weekly_facts

    paths = report_titles.publication_paths(home) if include_latest else {}
    dates = set(paths) if include_latest else set(report_dates(home))
    latest = {}
    if include_latest:
        try:
            with (home / "overseer/latest-report.md").open("rb") as stream:
                latest = weekly_facts.parse_heading(stream.readline(1024).decode()) or {}
        except (ValueError, OSError):
            pass
        if latest.get("date"):
            dates.add(str(latest["date"]))
    selected = (d for d in sorted(dates, reverse=True) if start <= d <= end and (before is None or d < before))
    for day in islice(selected, limit):
        entries = []
        editions = paths.get(day, {}) if include_latest else {1: home / "overseer" / f"{day}-report.md"}
        for number, path in editions.items():
            error = None
            try:
                if number > 1 and path.resolve() != home.resolve() / path.relative_to(home):
                    continue
                with path.open("rb") as handle:
                    heading = weekly_facts.parse_heading(handle.readline(1024).decode()) or {}
            except (OSError, ValueError) as exc:
                heading, error = {}, str(exc)
            run = heading.get("run") if heading.get("date") == day else None
            entry = {"date": day, "run_id": run, "error": error}
            if number > 1:
                entry["edition"] = number
            entries.append(entry)
        if latest.get("date") == day:
            matched = next((entry for entry in entries if entry["run_id"] == latest.get("run")), None)
            if matched is None:
                entries.append({"date": day, "run_id": latest.get("run"), "latest_only": True, "error": None})
            elif matched.get("edition"):
                matched["latest_only"] = True
        yield from sorted(entries, key=lambda row: (latest.get("date") == day and row["run_id"] == latest.get("run"),
                                                    row.get("edition", 1)), reverse=True)


def _weekly_manifest(home: Path, run: str | None, day: str | None) -> dict:
    from . import decision_page

    if not run or not re.fullmatch("[a-f0-9]{6,16}", run):
        return {}
    try:
        data = decision_page.manifest(home, run)
    except (OSError, ValueError):
        return {}
    if data.get("actor") != "overseer" or data.get("date", day) != day:
        return {}
    return data


_QUESTION_LINE = re.compile(r"[-*+]\s+(q-[a-z0-9-]+|um-[0-9a-z]+@r\d+):\s*(.*)")
_ARCHIVE_TAIL_BYTES = 8192


def _archive_subjects(path: Path) -> tuple[dict[str, str], int] | None:
    """Older publications have no compact index. Inspect only the bounded tail
    containing the published question list. Missing/truncated means unknown.
    The subjects map each published question id to the wording this edition
    gave it (E15: an answer is counted only beside the wording it answered)."""
    with path.open("rb") as handle:
        offset = max(0, handle.seek(0, 2) - _ARCHIVE_TAIL_BYTES)
        handle.seek(offset)
        tail = handle.read(_ARCHIVE_TAIL_BYTES)
    if offset:
        tail = tail.partition(b"\n")[2]  # possibly half a UTF-8 character/heading
    block = re.search(r"^## Questions for you[ \t]*\r?$\n(.*?)(?=^## |\Z)",
                      tail.decode("utf-8"), re.M | re.S)
    if block is None:
        return None
    subjects: dict[str, str] = {}
    loose = 0
    for line in block[1].splitlines():
        words = line.strip()
        if not words or words.strip("-*+ .").lower() in ("none", "none this week", "no questions"):
            continue
        match = _QUESTION_LINE.fullmatch(words)
        if match:
            subjects.setdefault(match[1], match[2])
        elif re.match(r"^[-*+]\s+", words):
            loose += 1
        else:
            # Wrapped or unstructured prose does not establish a question count.
            return None
    return subjects, loose


def _question_states(home: Path, subjects: list[str] | dict[str, str], *,
                     report_id: str | None = None, manifest: dict | None = None) -> dict:
    """Read-only answer states. Given an edition's ``{subject: prompt}``,
    date and run manifest, the states are that edition's own (E15): an
    answer given to other wording is not shown or counted beside it."""
    from . import weekly_facts
    from .overseer import conversation
    if not subjects:
        return {}
    try:
        conversation._load_questions(home)
    except (OSError, ValueError, conversation.ConversationError):
        return {}
    return weekly_facts.question_states(home, subjects, report_id=report_id, manifest=manifest)


def weekly_archive(home: Path, before: str | None, limit: int) -> dict:
    from . import report_titles

    headers = list(archive_headers(home, before=before, limit=limit + 1, include_latest=True))
    rows = []
    subjects = []
    days = list(dict.fromkeys(entry["date"] for entry in headers))
    selected = set(days[:limit])
    for entry in headers:
        if entry["date"] not in selected:
            continue
        found = None
        labels = report_titles.labels(home, entry["date"], entry["run_id"])
        excerpt = None
        if not entry["error"]:
            try:
                suffix = f"-{entry['edition']}" if entry.get("edition") else ""
                name = f"{entry['date']}-report{suffix}.md"
                if entry.get("latest_only") and not suffix:
                    name = "latest-report.md"
                path = home / "overseer" / name
                found = _archive_subjects(path)
                if not labels["gist"]:
                    with path.open("rb") as stream:
                        lines = stream.read(2048).decode("utf-8", errors="ignore").splitlines()
                    excerpt = next((line.strip().lstrip("-* ")[:200] for line in lines
                                    if line.strip() and not line.lstrip().startswith("#")), None)
            except (ValueError, OSError) as exc:
                entry["error"] = str(exc)
        subjects.append(found)
        rows.append({**entry, **labels, "excerpt": excerpt})
    for row, found in zip(rows, subjects):
        # E15: each edition is projected with its own wording, date and run
        # manifest; one lookup by subject id combined the editions.
        states = _question_states(
            home, found[0], report_id=row["date"],
            manifest=_weekly_manifest(home, row.get("run_id"), row["date"]),
        ) if found else {}
        for key in ("open", "answered", "closed", "unknown"):
            row[key] = None if found is None else sum(
                states.get(q, {}).get("state", "unknown") == key for q in found[0])
        if found is not None:
            row["unknown"] += found[1]
    result = {"rows": rows, "next": rows[-1]["date"] if len(days) > limit else None}
    if limit == 1 and not before:
        from . import answer_delivery
        result["pending_answer_uses"] = answer_delivery.pending(home)
    return result


def summary_state(home: Path, kind: str, ref: str, *, text: str | None = None,
                  built: dict | None = None) -> dict:
    from . import summarise
    scheduled = summarise.scheduled_in_short(text)
    if kind == "overseer-report" and text is None:
        src = weekly_report(home, None if ref == "latest" else ref)
        if src["error"]:
            return {"ref": ref, "availability": "unavailable", "error": src["error"]}
        text = src["text"]
        scheduled = summarise.scheduled_in_short(text)
    if kind == "inbox-item" and (not built or (built.get("item") or {}).get("kind") not in summarise.REPORT_ITEM_KINDS):
        return {"ref": ref, "availability": "unavailable", "error": "no report packet for this item"}
    state = summarise.state(home, kind, ref, text=text, packet=built)
    return {**state, "source_hash": state["sha256"], "scheduled": scheduled,
            "counted": ((built or {}).get("run") or {}).get("in_short"), "saved": state["summary"],
            "availability": "unavailable" if state["error"] else "available"}


def _report_questions(home: Path, report_id: str, prompts: dict, *, manifest: dict | None = None) -> list:
    from . import attention, record_page
    if not prompts:
        return []
    published = [{"subject_id": q, "prompt": prompt} for q, prompt in prompts.items()]
    items = attention.question_items(home)
    answers = record_page.optional_producer("report_answers")
    if answers:
        snapshots = (manifest or {}).get("questions")
        snapshots = snapshots.get("questions") if isinstance(snapshots, dict) else None
        extra = {"published": [r for r in snapshots if isinstance(r, dict)]} if isinstance(snapshots, list) else {}
        instant = (manifest or {}).get("published_at") or (manifest or {}).get("completed_at")
        if instant:
            extra["published_at"] = instant
        return answers.project_questions(home, report_id, published, items=items, **extra)
    bindings = {row["subject"]: row for row in items if row["kind"].startswith("ask.")}
    states = _question_states(home, list(prompts))
    return [{**row, "report_id": report_id, "item_id": bindings.get(row["subject_id"], {}).get("id"),
             "kind": None, "options": [], "can_change": False, "receipt": None, "successor_id": None,
             **states.get(row["subject_id"], {"state": "unknown"})} for row in published]


def item_report_question(home: Path, item: dict | None, day: str | None = None) -> dict | None:
    """The newest publication that names this item's exact question, or the requested date."""
    from . import weekly_facts
    subject = (item or {}).get("subject")
    if not isinstance(subject, str) or not weekly_facts.QUESTION_ID_RE.fullmatch(subject):
        return None
    for candidate in [day] if day else report_dates(home):
        if not _DATE_RE.fullmatch(candidate):
            continue
        path = home / "overseer" / f"{candidate}-report.md"
        if not day:
            entry = _archive_subjects(path)
            if entry is not None and subject not in entry[0]:
                continue
        try:
            with path.open(encoding="utf-8") as handle:
                heading = weekly_facts.parse_heading(handle.readline(1024)) or {}
                in_questions = False
                for line in handle:
                    if line.startswith("## "):
                        in_questions = line[3:].strip() == "Questions for you"
                    elif in_questions:
                        match = _QUESTION_LINE.fullmatch(line.strip())
                        if match and match[1] == subject:
                            run = heading.get("run") if heading.get("date") == candidate else None
                            manifest = _weekly_manifest(home, run, candidate)
                            question = _report_questions(home, candidate, {subject: match[2]}, manifest=manifest)[0]
                            from . import report_impacts
                            uses, error = _answer_uses(home)
                            question["later_uses"] = report_impacts.for_answer(uses, candidate, 1, subject)
                            if error:
                                question["later_uses_error"] = error
                            return question
        except FileNotFoundError:
            continue
    return None


#: Review B m2 (2026-12-04): what a report page says in place of the
#: links between answers and later reports when their history cannot be read.
ANSWER_LINKS_UNAVAILABLE = (
    "Links between your answers and later reports are unavailable right now: their history could not be read."
)


def _answer_uses(home: Path) -> tuple[list[dict], str | None]:
    """The committed answer-use history, or nothing and a plain note when it
    cannot be read: one section of the page degrades, never the page."""
    from . import report_impacts
    try:
        return report_impacts.history(home), None
    except (OSError, ValueError) as exc:
        print(f"self-learn: answer-use history unavailable: {exc}", file=sys.stderr)
        return [], ANSWER_LINKS_UNAVAILABLE


def _published_prompts(text: str) -> dict:
    current = ""
    prompts = {}
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
        elif current == "Questions for you":
            match = _QUESTION_LINE.fullmatch(line.strip())
            if match:
                prompts[match[1]] = match[2]
    return prompts


def archive_subject(day: str, edition: int, run: str | None) -> str:
    return f"weekly-report/{day}/{edition}/{run or 'unmarked'}"


def archive_conversation(home: Path, item_id: str) -> dict | None:
    """Resolve a discussion by its actual dated file, including same-day editions."""
    from . import attention, report_titles

    for row in archive_headers(home, include_latest=True):
        day, edition, run = row["date"], row.get("edition", 1), row["run_id"]
        subject = archive_subject(day, edition, run)
        if attention.item_id(OVERSEER_RUN, subject) != item_id or row["error"]:
            continue
        path = home / "overseer" / (f"{day}-report.md" if edition == 1 else f"{day}-report-{edition}.md")
        if not path.is_file() or not report_titles.local_path(home, path):
            return None
        text = path.read_text(encoding="utf-8")
        from . import weekly_facts
        heading = weekly_facts.parse_heading(text) or {}
        if run != (heading.get("run") if heading.get("date") == day else None):
            return None
        return attention._new_item(OVERSEER_RUN, subject, title=f"Weekly report for {day}",
                                   since=day, by="overseer", run=run, report=day,
                                   options=[], archive_text=text, archive_path=str(path))
    return None


def _finding_links(home: Path, data: dict, impacts: list[dict], run: str | None) -> list[dict]:
    from . import attention, cases, decision_page
    from .overseer.run import _observation_id

    if not run:
        return []
    rows = []
    known_lessons = None
    for n, finding in enumerate(data.get("findings") or [], 1):
        if not isinstance(finding, dict):
            continue
        anchor = _observation_id(run, n)
        use = next((r for r in impacts if r["finding_anchor"] == anchor), None)
        cid = finding.get("case")
        case = None
        if isinstance(cid, str) and cases.CASE_ID_RE.fullmatch(cid):
            try:
                case = cases.show(home, cid, evidence_only=False)
            except (cases.CaseError, OSError, ValueError):
                pass
        fm = case.frontmatter if case else {}
        origin = fm.get("run_id")
        decision = None
        if isinstance(origin, str) and re.fullmatch(r"(?:run-)?[0-9a-f]{6,32}", origin):
            try:
                original = decision_page.manifest(home, origin)
            except (OSError, ValueError):
                original = {}
            if original.get("actor") == "steward" and cid in (original.get("cases") or {}):
                decision = {"run": origin, "day": attention._local_day(original.get("completed_at"))}
        explicit = re.fullmatch(r"(?:record:|lesson:)?(lrn-[0-9a-f]{8})", str(finding.get("ref", "")))
        refs = [explicit[1] if explicit else None, finding.get("lesson"), *(fm.get("records") or [])]
        lesson_ids = [r for r in refs if isinstance(r, str) and re.fullmatch(r"lrn-[0-9a-f]{8}", r)]
        if lesson_ids and known_lessons is None:
            known_lessons = attention._lesson_paths(home)
        if use or case or lesson_ids:
            rows.append(dict(case_id=cid if case else None, text=finding.get("text"), anchor=anchor,
                             lesson_ids=[r for r in dict.fromkeys(lesson_ids) if r in (known_lessons or {})],
                             decision=decision, use=use))
    return rows


def weekly_detail(home: Path, day: str | None, base: dict) -> dict:
    from . import attention, record_page, report_titles, weekly_facts
    text = base["text"]
    heading = weekly_facts.parse_heading(text) or {}
    report_day = day or heading.get("date")
    run = heading.get("run") if report_day == heading.get("date") else None
    data = _weekly_manifest(home, run, report_day)
    facts = weekly_facts.run_facts(home, run) if data else None
    edition = base.get("edition")
    if day is None and report_day and run:
        edition = next((row.get("edition") for row in archive_headers(home, start=report_day, end=report_day,
                                                                      include_latest=True)
                        if row.get("run_id") == run), None)
    report_id = report_day or "latest"
    sections = []
    for line in (text or "").splitlines():
        if line.startswith("## "):
            title = line[3:].strip()
            key = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
            sections.append({"key": key, "title": title, "refs": []})
        if sections:
            sections[-1]["refs"].extend(re.findall(r"(?<![\w-])lrn-[0-9a-f]{8}(?![\w-])", line))
    cited = {rid for section in sections for rid in section["refs"]}
    known = {}
    if cited:
        paths = attention._lesson_paths(home)
        for rid in cited:
            path = paths.get(rid)
            record = record_page._read_record(path) if path else None
            known[rid] = {"id": rid, "available": record is not None,
                          **(record_page.title_fields(record) if record else {})}
        for section in sections:
            section["refs"] = [known[rid] for rid in dict.fromkeys(section["refs"])]
    prompts = _published_prompts(text or "")
    # Answer and summary writes address a date. A second publication on that
    # date keeps its own exact text and points the reader to the live Inbox.
    if edition:
        states = _question_states(home, prompts, report_id=report_day, manifest=data)
        questions = [{"subject_id": subject, "prompt": prompt, **states.get(subject, {"state": "unknown"})}
                     for subject, prompt in prompts.items()]
    else:
        questions = _report_questions(home, report_id, prompts, manifest=data)
    from . import report_impacts
    uses, links_error = _answer_uses(home)
    for question in questions:
        question["later_uses"] = report_impacts.for_answer(uses, report_day, edition or 1, question["subject_id"])
        if links_error:
            question["later_uses_error"] = links_error
    archived = bool(report_day and (edition or not run or data.get("status") not in ("complete", "closed")))
    archive_item = None
    if archived and report_day and not base.get("error"):
        suffix = f"-{edition}" if edition else ""
        path = home / "overseer" / f"{report_day}-report{suffix}.md"
        if report_titles.local_path(home, path) and path.is_file() and path.read_text(encoding="utf-8") == text:
            archive_item = attention.item_id(OVERSEER_RUN, archive_subject(report_day, edition or 1, run))
    impacts = [r for r in uses if r["run_id"] == run and r["report_date"] == report_day]
    findings = _finding_links(home, data, impacts, run)
    result = {**base, "report_id": report_id, "date": report_day, "run_id": run, **report_titles.labels(home, report_day, run), "published_facts": facts, "sections": sections, "questions": questions,
              "impacts": impacts, "summary": summary_state(home, "overseer-report", report_id, text=text) if text and not edition else None,
              "findings": findings, "archive_chat": archived, "ask_item_id": archive_item if archived else (attention.item_id(OVERSEER_RUN, run) if run else None)}
    if edition:
        result["edition"] = edition
    if links_error:
        result["answer_links_error"] = links_error
    return result
