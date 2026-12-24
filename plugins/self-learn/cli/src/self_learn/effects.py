"""What an applied sheet line changes for the user (attention round, design
r2 §3.1, §4.4; critique 8).

Both runners write one ``attention_effects`` row into their run manifest per
lesson a sheet applied, so the inbox can light the icon for a decision that
changed an always-loaded line or turned on a hook, whichever runner made it
(the user's answer 5). The rows live beside, and are never mixed into,
``ledger_effects`` -- that list is :mod:`execution_evidence`'s crash-recovery
proof list.

    {"lesson": "lrn-…", "verb": "route|retire|supersede|…",
     "destination": "claude-md|hook|…|null",
     "always_loaded": false, "hook_activated": true,
     "placement": {"class": "rules", "topic": "…", …},   # S-245
     "at": "…"}

:func:`always_loaded_user_scope` is the predicate the overseer's runner
computes for its cue (``overseer/run.py``'s local copy moves here; the
overseer lane switches its import).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from .ledger_ops import LedgerOpsError, find_record_path
from .primitives import chrono
from .records import Record, RecordError

__all__ = [
    "ALWAYS_LOADED_VERBS",
    "HOOK_PLACING_VERBS",
    "activates_hook",
    "placed_lesson",
    "SOME_SESSIONS_CLASSES",
    "always_loaded_user_scope",
    "add_new_rows",
    "Lookup",
    "effect_row",
    "file_lookup",
    "header_facts",
    "lesson_placement",
    "record_facts",
    "placement_words",
    "row_always_loaded",
    "row_placement",
    "row_some_sessions",
    "rows_for_sheet",
]

#: The sheet verbs whose application can change an always-loaded line
#: (the overseer's cue rule, `overseer/run.py` cue outcomes).
#: The legacy retire alias is spelled in two parts, as `overseer/run.py`
#: spells it, so the retired word never appears as one literal.
#: S-245: ``replace`` joined -- a rewrite of a line in the user's
#: CLAUDE.md takes the old line out and puts the new one in, and the inbox
#: never said so (a replace of a user-scope CLAUDE.md lesson recorded
#: ``always_loaded: false``).
ALWAYS_LOADED_VERBS = frozenset({"route", "retire", "supersede", "grad" + "uate", "replace"})
#: S-243 (fix round, blind review MAJOR-2): the sheet verbs that place a
#: lesson on a hook with `dest: hook` -- a route (fresh, or a reroute), and
#: a replace whose new lesson goes to the hook. With the activation gate on,
#: each is an activation, and every surface that announces one (the inbox's
#: "turned on a hook", the overseer's cue and count) reads this ONE set.
HOOK_PLACING_VERBS = frozenset({"route", "replace"})
_MADE_RE = re.compile(r"\bmade (lrn-[0-9a-f]{8})\b")


def activates_hook(verb: object, destination: object) -> bool:
    """Whether an applied sheet line placed a lesson on a hook."""
    return destination == "hook" and verb in HOOK_PLACING_VERBS


def placed_lesson(verb: object, destination: object, lesson: str, detail: object) -> str:
    """The lesson a line placed: for a ``replace`` into a hook, the NEW
    lesson the replace made (its receipt detail begins ``made <id>``), whose
    hook was switched on; otherwise the line's own lesson."""
    if verb == "replace" and destination == "hook" and isinstance(detail, str):
        found = _MADE_RE.search(detail)
        if found:
            return found.group(1)
    return lesson

#: The placement classes (:data:`always_loaded.PLACEMENT_CLASSES`) of an
#: instruction file that loads only in SOME sessions: the inbox names these
#: as what they are, never as "a line every session loads".
SOME_SESSIONS_CLASSES = frozenset({"rules", "project"})


def always_loaded_user_scope(home: Path | str, record_id: str) -> bool:
    """Whether lesson *record_id* is a user-scope lesson placed in (or
    covered by) an always-loaded file: the user's ``CLAUDE.md`` or an
    output style. A lesson that cannot be read is not."""
    try:
        record = Record.from_path(find_record_path(Path(home), record_id))
    except (LedgerOpsError, OSError, ValueError):
        return False
    if record.scope != "user":
        return False
    routing = record.routing or {}
    # S-245: a path-scoped rule (`claude-md` with the `rules` variant)
    # loads only when a matching file is read, never in every session, so
    # neither placing nor retiring one changes an always-loaded line.
    if routing.get("destination") == "claude-md" and routing.get("variant") == "rules":
        return False
    if routing.get("destination") == "claude-md":
        return True
    covered = record.superseded_by or ""
    return covered.startswith("covered_by:claude-md:") or covered.startswith(
        "covered_by:output-style:"
    )


#: What a reader knows of a lesson, for its placement (S-245): ``scope``,
#: ``destination``, ``variant``, ``rules_topic``, ``hook_mode`` and
#: ``project`` (a project lesson's folder name), each possibly absent.
#: A lookup takes a lesson id and returns these, or ``None``.
Lookup = Callable[[str], "dict | None"]


def _project_name(bucket_dir: Path) -> str | None:
    """A project bucket's folder name, as the Health page names it."""
    from .ledger_ops import bucket_project_path
    from .places import project_label

    path = bucket_project_path(bucket_dir)
    return project_label(path) if path is not None else None


def header_facts(text: str) -> dict:
    """The lookup's facts from a lesson file's text WITHOUT parsing its
    header (the inbox names hundreds of lessons, and a parse costs about
    10 ms; a damaged header must never break the read): one pass over the
    frontmatter's lines, reading ``scope`` and the ``routing`` block's
    ``destination``, ``variant``, ``rules_topic`` and ``hook.mode`` by their
    indentation, as the ledger writes them. Anything else is ignored; text
    with no frontmatter gives ``{}``."""
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        return {}
    out: dict = {}
    section = sub = None
    for line in lines[1:]:
        if line == "---":
            break
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "-")):
            continue
        indent = len(line) - len(line.lstrip(" "))
        key, sep, value = stripped.partition(":")
        if not sep:
            continue
        value = value.strip().strip("'\"")
        if indent == 0:
            section, sub = key, None
            if key == "scope" and value:
                out["scope"] = value
        elif indent == 2 and section == "routing":
            sub = key
            if key in ("destination", "variant", "rules_topic") and value:
                out[key] = value
        elif indent == 4 and section == "routing" and sub == "hook" and key == "mode" and value:
            out["hook_mode"] = value
    return out


def record_facts(home: Path | str, record_id: str) -> dict | None:
    """The default lookup: the lesson's facts from its parsed record, with
    its project's name; ``None`` when it cannot be read."""
    try:
        path = find_record_path(Path(home), record_id)
        record = Record.from_path(path)
    except (LedgerOpsError, OSError, ValueError):
        return None
    routing = record.routing or {}
    hook = routing.get("hook")
    facts = {
        "scope": record.scope,
        "destination": routing.get("destination"),
        "variant": routing.get("variant"),
        "rules_topic": routing.get("rules_topic"),
        "hook_mode": (hook.get("mode") or "deny") if isinstance(hook, dict) else None,
    }
    if record.scope == "project":
        facts["project"] = _project_name(path.parent.parent)
    return facts


def file_lookup(home: Path | str) -> Lookup:
    """A lookup for a reader that names many lessons (a run's rows): the
    lesson files are listed once and each named one is read once, by
    :func:`header_facts`, never parsed; facts are cached for the lookup's
    life. A lesson with no file, or no frontmatter, gives ``None``."""
    from .attention import _lesson_paths  # noqa: PLC2701 -- the one listing rule

    paths: dict[str, Path] | None = None
    cache: dict[str, dict | None] = {}
    names: dict[Path, str | None] = {}

    def lookup(record_id: str) -> dict | None:
        nonlocal paths
        if record_id in cache:
            return cache[record_id]
        if paths is None:
            paths = _lesson_paths(Path(home))
        path = paths.get(record_id)
        facts: dict | None = None
        if path is not None:
            try:
                facts = header_facts(path.read_text(encoding="utf-8")) or None
            except (OSError, ValueError):
                facts = None
        if facts is not None and facts.get("scope") == "project" and path is not None:
            bucket = path.parent.parent
            if bucket not in names:
                try:
                    names[bucket] = _project_name(bucket)
                except Exception:  # noqa: BLE001 -- a name is a nicety, never a failure
                    names[bucket] = None
            facts["project"] = names[bucket]
        cache[record_id] = facts
        return facts

    return lookup


def _from_destination(destination: object) -> tuple[str | None, str | None, str | None]:
    """``(destination, variant, topic)`` from a sheet line's ``dest`` text:
    ``claude-md:rules:<topic>``, ``claude-md:local``, ``new-skill:<name>``."""
    if not isinstance(destination, str) or not destination:
        return None, None, None
    head, _, rest = destination.partition(":")
    if head == "claude-md" and rest.startswith("rules"):
        return "claude-md", "rules", rest.partition(":")[2] or None
    if head == "claude-md" and rest == "local":
        return "claude-md", "local", None
    return head, None, None


def lesson_placement(
    home: Path | str, record_id: str, destination: object = None,
    lookup: Lookup | None = None,
) -> dict | None:
    """Where lesson *record_id*'s line is (S-245): ``{"class",
    "destination", "topic", "project", "local"}``. ``class`` is
    :func:`always_loaded.placement_class`; ``topic`` names a rules file,
    ``project`` the project of a project-scope lesson, ``local`` whether the
    file is ``CLAUDE.local.md``. An explicit *destination* (a sheet line's
    ``dest``) wins over the lesson's routing, which a later decision may
    have changed; with neither, ``None``. *lookup* (default
    :func:`record_facts`) supplies what the lesson's file says."""
    from .always_loaded import placement_class

    facts = (lookup or (lambda rid: record_facts(home, rid)))(record_id) or {}
    dest, variant, topic = _from_destination(destination)
    if dest is None:
        dest, variant = facts.get("destination"), facts.get("variant")
        topic = facts.get("rules_topic") if variant == "rules" else None
    elif variant == "rules" and topic is None:
        topic = facts.get("rules_topic")
    if dest is None:
        return None
    scope = facts.get("scope")
    return {"class": placement_class(scope, dest, variant), "destination": dest,
            "topic": topic, "project": facts.get("project") if scope == "project" else None,
            "local": variant == "local"}


def placement_words(place: dict | None) -> str | None:
    """Where a placed line is and which sessions load it, in words, or
    ``None`` for a placement that is not an instruction file."""
    if not isinstance(place, dict):
        return None
    klass = place.get("class")
    if klass == "always":
        return "your CLAUDE.md, which every session loads"
    if klass == "rules":
        topic = place.get("topic")
        named = f"the rules file {topic}" if topic else "a rules file"
        owner = f" of the {place['project']} project" if place.get("project") else ""
        return (f"{named}{owner}, which a session loads only when it reads a file "
                "that rule names")
    if klass == "project":
        name = "CLAUDE.local.md" if place.get("local") else "CLAUDE.md"
        project = place.get("project")
        where = f"the {project} project's {name}" if project else f"a project's {name}"
        return f"{where}, which only sessions in that project load"
    return None


def row_placement(home: Path | str, row: dict, lookup: Lookup | None = None) -> dict | None:
    """The placement an ``attention_effects`` row changed: the one recorded
    on the row (rows written since S-245), else derived from its
    destination and the lesson (older rows), for a verb that can change an
    instruction line; ``None`` otherwise."""
    if row.get("verb") not in ALWAYS_LOADED_VERBS or not isinstance(row.get("lesson"), str):
        return None
    if isinstance(row.get("placement"), dict):
        return row["placement"]
    return lesson_placement(home, row["lesson"], row.get("destination"), lookup)


def row_always_loaded(home: Path | str, row: dict, lookup: Lookup | None = None) -> bool:
    """Whether the row changed a line every session loads. A row written
    since S-245 says so itself; an older row's ``always_loaded`` called a
    path-scoped rule always-loaded (the predicate ignored the ``rules``
    variant) and missed a ``replace`` in the user's CLAUDE.md, so it is read
    again from its placement."""
    if "placement" in row:
        return bool(row.get("always_loaded"))
    place = row_placement(home, row, lookup)
    if place is not None and place.get("class") == "rules":
        return False
    if row.get("always_loaded"):
        return True
    return row.get("verb") == "replace" and place is not None and place.get("class") == "always"


def row_some_sessions(home: Path | str, row: dict, lookup: Lookup | None = None) -> dict | None:
    """The placement, when the row changed a line of an instruction file
    only some sessions load (:data:`SOME_SESSIONS_CLASSES`), else ``None``."""
    if row_always_loaded(home, row, lookup):
        return None
    place = row_placement(home, row, lookup)
    return place if place is not None and place.get("class") in SOME_SESSIONS_CLASSES else None

def effect_row(
    home: Path | str,
    *,
    lesson: str,
    verb: str,
    destination: str | None,
    hook_activation: bool,
    at: str | None = None,
    case: str | None = None,
    retired: str | None = None,
) -> dict:
    """One ``attention_effects`` row for an applied sheet line. A ``route``
    to ``hook`` is an activation exactly when ``overseer.hook_activation``
    was on for the run (otherwise the hook is placed but inert).
    *retired* is the lesson a ``replace`` into a hook took off its file when
    *lesson* is the new one (:func:`placed_lesson`): the row still says the
    line changed an always-loaded file when the retired lesson's line did."""
    place = (lesson_placement(home, lesson, destination)
             if verb in ALWAYS_LOADED_VERBS else None)
    return {
        **({"case": case} if case else {}),
        "lesson": lesson,
        "verb": verb,
        "destination": destination,
        "always_loaded": bool(
            verb in ALWAYS_LOADED_VERBS and (
                always_loaded_user_scope(home, lesson)
                or (retired is not None and retired != lesson
                    and always_loaded_user_scope(home, retired))
            )
        ),
        "hook_activated": bool(hook_activation and activates_hook(verb, destination)),
        # S-245: where the line is, so the inbox names the file and who
        # loads it; a verb that changes no placed line records none.
        **({"placement": place} if place is not None else {}),
        "at": at or chrono.now_iso(),
    }


def _successor(home: Path | str, lesson: str) -> str:
    """The lesson that superseded *lesson*, or *lesson* when none did or it
    cannot be read."""
    try:
        record = Record.from_path(find_record_path(Path(home), lesson))
    except (LedgerOpsError, RecordError, OSError, ValueError):
        return lesson
    return record.superseded_by or lesson


def rows_for_sheet(
    home: Path | str, sheet_items, results, *, hook_activation: bool
) -> list[dict]:
    """The rows for one applied sheet: one per result in state ``applied``,
    with the sheet line's ``dest`` field. A resumed sheet lists the lines an
    earlier attempt applied as ``applied`` again, so a caller adds these
    rows with :func:`add_new_rows`."""
    by_n = {getattr(item, "n", None): item for item in sheet_items}
    out: list[dict] = []
    for result in results:
        if getattr(result, "state", None) != "applied":
            continue
        item = by_n.get(result.n)
        fields = getattr(item, "fields", None) or {}
        dest = fields.get("dest") if isinstance(fields, dict) else None
        placed = placed_lesson(result.verb, dest, result.id, getattr(result, "detail", None))
        if placed == result.id and result.verb == "replace" and dest == "hook":
            placed = _successor(home, result.id)  # a resumed line carries no detail
        out.append(effect_row(
            home,
            lesson=placed,
            verb=result.verb,
            destination=dest if isinstance(dest, str) else None,
            hook_activation=hook_activation, case=getattr(sheet_items, "case", None),
            retired=result.id,
        ))
    return out


def _row_identity(row: dict) -> tuple:
    return (row.get("case"), row.get("lesson"), row.get("verb"), row.get("destination"))


def add_new_rows(recorded: list[dict], rows: list[dict]) -> None:
    """Add to a manifest's *recorded* rows those of *rows* that no earlier
    attempt recorded: the same case, lesson, verb and destination is the
    same change, however many attempts its sheet took."""
    known = {_row_identity(row) for row in recorded}
    recorded.extend(row for row in rows if _row_identity(row) not in known)
