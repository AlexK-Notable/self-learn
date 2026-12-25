"""What a lesson's page shows, gathered for the web UI (02 §3a.10b).

The web UI shows lessons; it does not open their files. These functions
read a lesson, its proposal, its diff, its bucket's merge clusters and
the bucket list from the ledger folder and give back plain values (only
what JSON carries: mappings, lists, text, numbers, true/false, null). The
host service's read listener answers with them (:mod:`self_learn.reads`:
the ``locate``, ``record``, ``lessons``, ``bucket`` and ``buckets``
reads), and ``self-learn read`` prints the same answers when the service
gives none.

Each function is as forgiving as the web UI code it replaced (the UI's
``ledger.py`` before S-209):

- a lesson that cannot be found is ``None``, never an error;
- a lesson file that cannot be read or parsed gives its salvage layers
  (:func:`salvage`) so the page can show a degraded view, never an error
  page;
- a proposal that cannot be parsed gives its error text beside its raw
  text, so the page can show both;
- a merge-cluster file that cannot be parsed or fails its schema is
  skipped, so one bad file never hides the others.

Reads only: nothing here writes a file, takes a lock or starts a process.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Any

from ruamel.yaml.constructor import SafeConstructor
from ruamel.yaml.error import YAMLError
from ruamel.yaml.scalarbool import ScalarBoolean

#: The lesson's fields a page reads, as the read-only properties of
#: :class:`self_learn.records.Record` give them (the web UI's lesson object
#: offers the same names). ``body`` and the title are added beside them.
RECORD_FIELDS = (
    "id", "type", "scope", "kind", "source", "status", "created_at", "sightings",
    "evidence", "routing", "verified", "verified_how", "incident_cost", "generality",
    "env", "premises", "follow_up", "follow_up_done", "recurrences", "dismissed_suspects",
    "history", "notes", "last_confirmed", "contradicts", "supersedes", "superseded_by",
    "resolution_note", "resolution_by", "redacted", "deferred_until", "deferred_count",
    "substance_frozen",
)


# ------------------------------------------------------------- plain values


def plain(value: Any) -> Any:
    """*value* as JSON carries it. Mappings keep their order with text
    keys, lists and tuples become lists, ruamel's own text, number and
    true/false types become the plain ones, and anything else (a date, a
    timestamp) becomes its ``str()``: the text the web UI's pages already
    showed for it. Never raises."""
    try:
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, ScalarBoolean):
            return bool(value)
        if isinstance(value, str):
            return str(value)
        if isinstance(value, int):
            return int(value)
        if isinstance(value, float):
            return float(value)
        if isinstance(value, dict):
            return {_key(k): plain(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [plain(v) for v in value]
        return str(value)
    except Exception:  # noqa: BLE001 - a value nobody can print is shown as unknown
        return None


def _key(key: Any) -> str:
    try:
        return key if isinstance(key, str) else str(key)
    except Exception:  # noqa: BLE001
        return "?"


# ------------------------------------------------------------------ where


def location(home: Path, record_id: str) -> dict | None:
    """Where lesson *record_id* lives: ``{path, bucket_dir, bucket_name,
    scope, resolved}``, or ``None`` when no bucket holds it (or the id is
    not a lesson id). ``scope`` is the bucket's own: ``user``, ``skill``,
    ``project``, or ``unknown`` for a folder none of those."""
    from .ledger_ops import LedgerOpsError, find_record_path

    home = Path(home)
    try:
        path = find_record_path(home, record_id)
    except LedgerOpsError:
        return None
    bucket_dir = path.parent.parent
    if bucket_dir == home / "user":
        scope = "user"
    elif bucket_dir.parent.name == "skills":
        scope = "skill"
    elif bucket_dir.parent.name == "projects":
        scope = "project"
    else:
        scope = "unknown"
    return {
        "path": str(path),
        "bucket_dir": str(bucket_dir),
        "bucket_name": bucket_dir.name,
        "scope": scope,
        "resolved": path.parent.name == "resolved",
    }


# ----------------------------------------------------------------- lesson


def _read_record(path: Path):
    """The parsed lesson, or ``None`` when it cannot be read: an I/O error
    (gone mid-read, permissions), bytes that are not UTF-8, or a header or
    body the record parser refuses (09 §5 unreadable-record row)."""
    from .records import Record, RecordError

    try:
        return Record.from_path(path)
    except (RecordError, OSError, UnicodeDecodeError, YAMLError):
        return None


def title_fields(record: Any) -> dict:
    from . import lesson_titles

    return lesson_titles.resolve_title(record)


def fields(record: Any) -> dict:
    """The lesson's fields (:data:`RECORD_FIELDS`), its body and its title
    (the first line of its Trigger or Fact section, ``""`` when it has
    none), as plain values."""
    from .ledger_ops import record_title

    out = {name: plain(getattr(record, name)) for name in RECORD_FIELDS}
    out["body"] = record.body
    out.update(title_fields(record))
    out["title"] = record_title(record)
    return out


class _LastKeyWins(SafeConstructor):
    """A repeated mapping key keeps its LAST value. ruamel's own
    ``allow_duplicate_keys`` keeps the first (measured, ruamel.yaml
    0.19.1), where PyYAML, which the web UI used to read these files
    with, keeps the last."""

    def check_mapping_key(self, node: Any, key_node: Any, mapping: Any, key: Any, value: Any) -> bool:
        return True  # "unique": the caller stores the value, over any earlier one


def _forgiving_yaml():
    """ruamel's safe loader with a repeated key allowed, the last value
    winning as in PyYAML (:class:`_LastKeyWins`). A repeated key is the
    likeliest reason a lesson's header fails the record parser, which
    refuses it; the degraded page still shows that header's fields, and a
    merge proposal with one is still read."""
    from ruamel.yaml import YAML

    loader = YAML(typ="safe", pure=True)
    loader.Constructor = _LastKeyWins
    loader.allow_duplicate_keys = True
    return loader


def _split_salvage(text: str) -> tuple[dict | None, str]:
    """Split readable lesson text into (header mapping or ``None``, body).
    Never validates and never splits the body into sections; the header
    is given only when it parses to a mapping (09 §5)."""
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        return None, text  # no header: the whole text is the body
    try:
        close = lines[1:].index("---") + 1
    except ValueError:
        return None, text  # a header never closed: the whole text is the body
    header = "\n".join(lines[1:close])
    body = "\n".join(lines[close + 1 :])
    try:
        loaded = _forgiving_yaml().load(header)
    except Exception:  # noqa: BLE001 - salvage never raises
        loaded = None
    return (plain(loaded) if isinstance(loaded, dict) else None), body


def salvage(path: Path, record_id: str) -> dict:
    """What can still be shown of a lesson file that cannot be read in
    full (09 §5's degraded view): ``record_id`` and ``path`` always;
    ``frontmatter`` only when the header parses to a mapping; ``raw_body``
    the body text as it is (best effort on bytes that are not UTF-8,
    never a header then); never the body's sections. Never raises."""
    path = Path(path)
    out: dict = {"record_id": record_id, "path": str(path), "frontmatter": None, "raw_body": None}
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        try:
            out["raw_body"] = path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            pass
        return out
    except OSError:
        return out  # gone, or not readable: id and path only
    try:
        out["frontmatter"], out["raw_body"] = _split_salvage(text)
    except Exception:  # noqa: BLE001 - salvage never raises
        out["raw_body"] = text
    return out


# ------------------------------------------------------- proposal and diff


def proposal(bucket_dir: Path, record_id: str) -> tuple[dict | None, str | None]:
    """The lesson's proposal, parsed but not checked against its schema
    (the page shows whatever is there), and an error text when the file
    exists but does not parse. ``(None, None)``: there is no proposal."""
    from .ledger_ops import ProposalError, read_proposal

    path = Path(bucket_dir) / "proposals" / f"{record_id}.yaml"
    if not path.is_file():
        return None, None
    try:
        return plain(read_proposal(path)), None
    except ProposalError as exc:
        return None, str(exc)


def _sibling_text(bucket_dir: Path, name: str) -> str | None:
    path = Path(bucket_dir) / "proposals" / name
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def proposal_text(bucket_dir: Path, record_id: str) -> str | None:
    """The proposal file's text as it is (the page shows it as YAML when
    there is no diff, and quotes it when it does not parse)."""
    return _sibling_text(bucket_dir, f"{record_id}.yaml")


def diff_text(bucket_dir: Path, record_id: str) -> str | None:
    return _sibling_text(bucket_dir, f"{record_id}.diff")


# ---------------------------------------------------------------- buckets


def clusters(bucket_dir: Path) -> list[dict]:
    """Every merge proposal (``proposals/merge-*.yaml``) in the bucket that
    parses and passes its schema, in file-name order. One that does not is
    skipped: a damaged file never hides the others."""
    from .ledger_ops import ProposalError, validate_merge_proposal

    folder = Path(bucket_dir) / "proposals"
    if not folder.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(folder.glob("merge-*.yaml")):
        try:
            data = _forgiving_yaml().load(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - unreadable or not YAML: skipped
            continue
        if not isinstance(data, dict):
            continue
        try:
            validate_merge_proposal(data)
        except (ProposalError, TypeError):
            continue
        out.append(plain(data))
    return out


def project_path(bucket_dir: Path) -> str | None:
    """A project bucket's recorded folder (its ``meta.yaml``), for the
    copyable ``host add`` command; ``None`` when it has none."""
    from .ledger_ops import bucket_project_path

    found = bucket_project_path(Path(bucket_dir))
    return str(found) if found is not None else None


def _places(buckets: list) -> dict:
    """Each bucket's plain name and folder (:func:`places.bucket_places`,
    worked out over every bucket at once, as ``status --json`` does), or
    nothing when that fails: the page then shows the bucket's name."""
    try:
        from .places import bucket_places

        return bucket_places(buckets)
    except Exception:  # noqa: BLE001 - display words only
        return {}


def _bucket_row(bucket: Any, places: dict) -> dict:
    place = places.get((bucket.scope, bucket.name))
    return {
        "path": str(bucket.path),
        "scope": bucket.scope,
        "name": bucket.name,
        "project_path": project_path(bucket.path),
        "place": plain(place) if isinstance(place, dict) else None,
    }


def bucket_rows(home: Path) -> list[dict]:
    """Every bucket in the ledger folder (skills, then projects, then the
    user bucket): ``{path, scope, name, project_path, place}``."""
    from .ledger import discover_buckets

    buckets = discover_buckets(Path(home))
    places = _places(buckets)
    return [_bucket_row(b, places) for b in buckets]


def bucket_page(home: Path, scope: str, name: str, *, with_clusters: bool = True,
                queue: bool = False, lesson_ids: list[str] | None = None) -> dict | None:
    """One bucket, named by ``(scope, name)`` (a name alone does not name a
    bucket: a skill may be called ``user``), or ``None`` when there is no
    such bucket. ``{path, scope, name, project_path, place}`` plus, as
    asked:

    - *with_clusters*: ``clusters``, its valid merge proposals;
    - *queue*: ``queue``, what the bucket page lists, from the rows of
      ``list --json --include-deferred`` (:func:`_bucket_queue`);
    - *lesson_ids*: ``lessons``, those lessons as :func:`lessons` gives
      them with their records (the page checks which live here)."""
    from .ledger import discover_buckets

    home = Path(home)
    buckets = discover_buckets(home)
    found = next((b for b in buckets if b.scope == scope and b.name == name), None)
    if found is None:
        return None
    row = _bucket_row(found, _places(buckets))
    if with_clusters:
        row["clusters"] = clusters(found.path)
    if queue:
        row["queue"] = _bucket_queue(home, scope, name, found.path)
    if lesson_ids is not None:
        row["lessons"] = lessons(home, lesson_ids, records=True)
    return row


def _bucket_queue(home: Path, scope: str, name: str, bucket_dir: Path) -> dict:
    """``{"rows": [...], "members": [...], "proposals": {...}}``: the rows of
    ``list --json --include-deferred`` whose bucket has this name (what the
    bucket pane lists), the ids of those that live in THIS bucket (what the
    page lists; a same-named bucket in another scope is not this one), and
    the proposal of each member whose row says it has one. ``{"error":
    ...}`` where that command would have failed."""
    rows, error = _list_rows(home, include_deferred=True)
    if rows is None:
        return {"error": error}
    named = [r for r in rows if isinstance(r, dict) and r.get("bucket") == name]
    members: list[str] = []
    found_proposals: dict[str, dict | None] = {}
    for row in named:
        rid = row.get("id")
        if not isinstance(rid, str):
            continue
        where = location(home, rid)
        if where is None or (where["scope"], where["bucket_name"]) != (scope, name):
            continue
        members.append(rid)
        if row.get("has_proposal"):
            found_proposals[rid] = proposal(bucket_dir, rid)[0]
    return {"rows": named, "members": members, "proposals": found_proposals}


def _place_of(home: Path, scope: str, name: str) -> dict | None:
    from .ledger import discover_buckets

    place = _places(discover_buckets(Path(home))).get((scope, name))
    return plain(place) if isinstance(place, dict) else None


# ------------------------------------------------------------- the reads


def _list_rows(home: Path, **options: Any) -> tuple[list | None, str | None]:
    """``list --json``'s rows with *options*, or ``(None, error)`` where that
    command would have failed (a ledger folder that is missing or not a
    repository: its own words) or the list could not be made."""
    from . import cli
    from .ledger import home_state, home_state_message

    state = home_state(home)
    if state not in ("ok", "uninitialized"):
        return None, f"self-learn: {home_state_message(state, home)}"
    try:
        rows = plain(cli.list_json(home, **options))
    except Exception as exc:  # noqa: BLE001 - the caller says the list could not be read
        return None, f"the lesson list could not be read: {type(exc).__name__}: {exc}"[:500]
    return (rows if isinstance(rows, list) else []), None


def next_in_bucket(home: Path, rows: list, *, scope: str, bucket_name: str, exclude_id: str,
                   queued_only: bool) -> str | None:
    """The next lesson to review in the ``(scope, bucket_name)`` bucket: the
    first of *rows* (the queue's own order, oldest first) in a bucket of
    that name, not *exclude_id*, and (with *queued_only*, for rows that
    include deferred ones) waiting now. A row is placed only when its name
    matches, and the search stops at the first that lives in this very
    bucket: a skill and a project can share a name, and a bucket is named
    by both (the web UI's former ``_next_pending_id``)."""
    from datetime import datetime, timezone

    from . import domain

    now = datetime.now(timezone.utc)
    for row in rows:
        if not isinstance(row, dict):
            continue
        rid = row.get("id")
        if not isinstance(rid, str) or rid == exclude_id or row.get("bucket") != bucket_name:
            continue
        if queued_only and not domain.is_queued(row, now):
            continue
        where = location(home, rid)
        if where is not None and (where["scope"], where["bucket_name"]) == (scope, bucket_name):
            return rid
    return None


def _queue(home: Path, record_id: str, scope: str, bucket_name: str) -> dict:
    """The queue rows the lesson page used to get from ``list --json
    --include-deferred --surface-fill-id <id>`` and the next lesson the
    page gets ready (:func:`next_in_bucket`, waiting ones only):
    ``{"rows": [...], "next_id": ...}``, or ``{"error": ...}`` where that
    command would have failed."""
    rows, error = _list_rows(home, include_deferred=True, surface_fill_id=record_id)
    if rows is None:
        return {"error": error}
    return {"rows": rows, "next_id": next_in_bucket(
        home, rows, scope=scope, bucket_name=bucket_name, exclude_id=record_id, queued_only=True)}


def record_page(home: Path, record_id: str, *, queue: bool = True) -> dict | None:
    """Everything a lesson's page needs, in one answer, or ``None`` when no
    bucket holds the lesson.

    ``location`` (:func:`location`) and ``place`` (the bucket's plain name
    and folder) always. A lesson that reads: ``record`` (:func:`fields`),
    ``proposal``, ``proposal_error``, ``proposal_text``, ``diff``, the
    bucket's ``project_path``, and with *queue* the ``queue``
    (:func:`_queue`). A lesson in use can include its ``occasions`` row.
    A lesson that does not read: ``record`` is ``None``
    and ``salvage`` (:func:`salvage`) says what can be shown. No merge
    clusters: a lesson page shows none."""
    home = Path(home)
    where = location(home, record_id)
    if where is None:
        return None
    bucket_dir = Path(where["bucket_dir"])
    out: dict = {
        "location": where,
        "place": _place_of(home, where["scope"], where["bucket_name"]),
        "record": None,
        "salvage": None,
    }
    record = _read_record(Path(where["path"]))
    if record is None:
        out["salvage"] = salvage(Path(where["path"]), record_id)
        return out
    from .decision_page import record_links
    from .domain import is_canon_live

    parsed, error = proposal(bucket_dir, record_id)
    out.update({
        "links": record_links(home, record),
        "record": fields(record),
        "proposal": parsed,
        "proposal_error": error,
        "proposal_text": proposal_text(bucket_dir, record_id),
        "diff": diff_text(bucket_dir, record_id),
        "project_path": project_path(bucket_dir),
    })
    if queue:
        out["queue"] = _queue(home, record_id, where["scope"], where["bucket_name"])
    if is_canon_live(record):
        from .telemetry import read_events

        try:
            states = import_module(".occasions.states", __package__)
            events = read_events(home, occasion_record=record.id)
            occasions = states.summary(home, events=events).lesson(record)
            sentence = occasions.get("sentence")
            if isinstance(sentence, str) and sentence.strip():
                out["occasions"] = occasions
        except Exception:  # noqa: BLE001 - optional evidence cannot hide the lesson
            pass
    return out


def lessons(home: Path, record_ids: list[str], *, records: bool = False,
            proposals: bool = False, next_in: bool = False) -> dict[str, dict | None]:
    """Many lessons at once, for pages that list them and for an action on
    one lesson: for each id, ``None`` when no bucket holds it, else
    ``{location}`` plus, with *records*, ``record`` (:func:`fields`, or
    ``None`` when the file does not read), with *proposals*, ``proposal``
    and ``proposal_error`` (:func:`proposal`), and with *next_in*,
    ``next_id``: the next lesson to review in the bucket it lives in, from
    ``list --json`` (:func:`next_in_bucket`), or ``queue_error`` when that
    list could not be read. One list serves every id."""
    home = Path(home)
    out: dict[str, dict | None] = {}
    rows: list | None = None
    list_error: str | None = None
    for record_id in record_ids:
        if record_id in out:
            continue
        where = location(home, record_id)
        if where is None:
            out[record_id] = None
            continue
        entry: dict = {"location": where}
        if records:
            record = _read_record(Path(where["path"]))
            entry["record"] = fields(record) if record is not None else None
        if proposals:
            entry["proposal"], entry["proposal_error"] = proposal(Path(where["bucket_dir"]), record_id)
        if next_in:
            if rows is None and list_error is None:
                rows, list_error = _list_rows(home)
            if rows is None:
                entry["queue_error"] = list_error
            else:
                entry["next_id"] = next_in_bucket(
                    home, rows, scope=where["scope"], bucket_name=where["bucket_name"],
                    exclude_id=record_id, queued_only=False)
        out[record_id] = entry
    return out
