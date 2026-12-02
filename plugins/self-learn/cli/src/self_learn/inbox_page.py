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


def weekly_report(home: Path, date: str | None = None) -> dict:
    """The overseer's weekly report as markdown: ``latest-report.md``, or
    ``<date>-report.md`` for a ``YYYY-MM-DD`` date (anything else reads as
    absent, never as a path). ``{"text", "error"}``, exactly one set; an
    ``error`` in :data:`NO_REPORT` means there is no such report, any other
    that it could not be read."""
    if date is not None and (not isinstance(date, str) or not _DATE_RE.match(date)):
        return {"text": None, "error": NO_SUCH_REPORT}
    path = Path(home) / "overseer" / (f"{date}-report.md" if date else "latest-report.md")
    try:
        return {"text": path.read_text(encoding="utf-8"), "error": None}
    except FileNotFoundError:
        return {"text": None, "error": NO_REPORT_YET if date is None else NO_SUCH_REPORT}
    except (OSError, UnicodeDecodeError) as exc:
        return {"text": None, "error": f"the report could not be read: {exc}"}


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
              report_date: str | None = None) -> dict:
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
    if with_answered:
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
        out["report"] = None if date is None else {"date": date, **weekly_report(home, date)}
    return out
