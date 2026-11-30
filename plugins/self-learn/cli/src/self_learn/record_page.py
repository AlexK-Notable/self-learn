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
``ledger.py`` before S-NEXT-host-reads-3):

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

from pathlib import Path
from typing import Any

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


def fields(record: Any) -> dict:
    """The lesson's fields (:data:`RECORD_FIELDS`), its body and its title
    (the first line of its Trigger or Fact section, ``""`` when it has
    none), as plain values."""
    from .ledger_ops import record_title

    out = {name: plain(getattr(record, name)) for name in RECORD_FIELDS}
    out["body"] = record.body
    out["title"] = record_title(record)
    return out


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
        from ruamel.yaml import YAML

        loaded = YAML(typ="safe", pure=True).load(header)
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
    from ruamel.yaml import YAML

    from .ledger_ops import ProposalError, validate_merge_proposal

    folder = Path(bucket_dir) / "proposals"
    if not folder.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(folder.glob("merge-*.yaml")):
        try:
            data = YAML(typ="safe", pure=True).load(path.read_text(encoding="utf-8"))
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


def bucket_page(home: Path, scope: str, name: str) -> dict | None:
    """One bucket, named by ``(scope, name)`` (a name alone does not name a
    bucket: a skill may be called ``user``), with its valid merge
    clusters; ``None`` when there is no such bucket."""
    from .ledger import discover_buckets

    buckets = discover_buckets(Path(home))
    found = next((b for b in buckets if b.scope == scope and b.name == name), None)
    if found is None:
        return None
    row = _bucket_row(found, _places(buckets))
    row["clusters"] = clusters(found.path)
    return row


def _place_of(home: Path, scope: str, name: str) -> dict | None:
    from .ledger import discover_buckets

    place = _places(discover_buckets(Path(home))).get((scope, name))
    return plain(place) if isinstance(place, dict) else None


# ------------------------------------------------------------- the reads


def _queue(home: Path, record_id: str, bucket_name: str) -> dict:
    """The queue rows the lesson page used to get from ``list --json
    --include-deferred --surface-fill-id <id>``: ``{"rows": [...],
    "locations": {...}}``, or ``{"error": ...}`` where that command would
    have failed (a ledger folder that is missing or not a repository).

    ``locations`` places every row whose bucket has this lesson's bucket
    name (:func:`location`): the page picks the next lesson to get ready
    from those rows, and a bucket is named by its scope as well as its
    name, so it has to know where each one lives."""
    from . import cli
    from .ledger import home_state, home_state_message

    state = home_state(home)
    if state not in ("ok", "uninitialized"):
        return {"error": f"self-learn: {home_state_message(state, home)}"}
    try:
        rows = plain(cli.list_json(home, include_deferred=True, surface_fill_id=record_id))
    except Exception as exc:  # noqa: BLE001 - the page then builds the row from the lesson
        return {"error": f"the lesson list could not be read: {type(exc).__name__}: {exc}"[:500]}
    locations = {
        row["id"]: location(home, row["id"])
        for row in rows
        if isinstance(row, dict) and row.get("bucket") == bucket_name and isinstance(row.get("id"), str)
    }
    return {"rows": rows, "locations": locations}


def record_page(home: Path, record_id: str, *, queue: bool = True) -> dict | None:
    """Everything a lesson's page needs, in one answer, or ``None`` when no
    bucket holds the lesson.

    ``location`` (:func:`location`) and ``place`` (the bucket's plain name
    and folder) always. A lesson that reads: ``record`` (:func:`fields`),
    ``proposal``, ``proposal_error``, ``proposal_text``, ``diff``, the
    bucket's ``clusters``, its ``project_path``, and with *queue* the
    ``queue`` (:func:`_queue`). A lesson that does not read: ``record`` is
    ``None`` and ``salvage`` (:func:`salvage`) says what can be shown."""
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
    parsed, error = proposal(bucket_dir, record_id)
    out.update({
        "record": fields(record),
        "proposal": parsed,
        "proposal_error": error,
        "proposal_text": proposal_text(bucket_dir, record_id),
        "diff": diff_text(bucket_dir, record_id),
        "clusters": clusters(bucket_dir),
        "project_path": project_path(bucket_dir),
    })
    if queue:
        out["queue"] = _queue(home, record_id, where["bucket_name"])
    return out


def lessons(home: Path, record_ids: list[str], *, records: bool = False,
            proposals: bool = False) -> dict[str, dict | None]:
    """Many lessons at once, for pages that list them: for each id,
    ``None`` when no bucket holds it, else ``{location}`` plus, with
    *records*, ``record`` (:func:`fields`, or ``None`` when the file does
    not read) and, with *proposals*, ``proposal`` and ``proposal_error``
    (:func:`proposal`)."""
    home = Path(home)
    out: dict[str, dict | None] = {}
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
        out[record_id] = entry
    return out
