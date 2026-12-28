"""The model of the user (U2, `02-schema.md` §3a.4, S-65).

``<ledger>/user-model.md`` — one Markdown file, YAML frontmatter, six
containers (A-F) grouping entries by source. **No entry is ever deleted
or edited into a different claim** — a change is either a new
``LAPSED`` status (naming its date and cause) or a brand new entry.
**There is no time-based lapse anywhere in this module** — D6, seam
reconciliation addendum: "No retirement of a reading for silence. A
reading lapses only on changed conditions or contrary evidence." Grep
proof: this file contains no elapsed-time arithmetic and no clock-age
computation of any kind (nothing to grep for lands a hit here).

**Vocabulary (D2, binding).** The words "ratified", "ruled", "stated",
and "contradicted" are refused (whole-word, case-insensitive) in any
entry's ``title``/``because``/``changed_condition``.

Public surface:

    add_entry(home, *, container, title, because, source, by, ...) -> str
    lapse_entry(home, entry_id, *, changed_condition=None, contrary=None,
                consolidated_into=None, by, at=None) -> str
    show(home) -> dict

A reading is marked as seen only by `cases.observe(kind="presented")`,
which validates every named entry (`_validate_seen`), writes the case file,
then flips the entries (`_apply_seen`), all inside its own lock span and in
ONE commit (fold-u2-r1 item 1 / B1: a refused observation must never leave a
flipped entry with no presentation record).

Rendering note: the spec's own worked examples (§3a.4) pack several
sub-fields onto one bullet line (``- source: system-reading; ref: …;
statements: […]; provisional: true``). This module renders ONE field per
bullet line instead — the same field set and semantics, laid out so this
module's own reader never needs to disambiguate a ``;``-separated value
from a ``;``-separated field list (a `because` or `ref` free-text field
could legitimately contain a semicolon). This is a rendering choice, not
a content difference; see this unit's report for the note."""

from __future__ import annotations

import copy
import json
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from . import gitops, intents, sentinel
from .primitives import chrono, fsops
from .primitives.yamlio import rt_yaml
from .scan import attach_hits, format_refusal
from .scan import scan as secret_scan

__all__ = [
    "CONTAINERS",
    "ACTORS",
    "SOURCES",
    "STATUSES",
    "UM_ID_RE",
    "UserModelError",
    "UserModelUsageError",
    "add_entry",
    "became",
    "fresh_entry",
    "lapse_entry",
    "lapsed",
    "revise",
    "vouched",
    "own_words",
    "show",
    "taken_off",
]

CONTAINERS = ("A", "B", "C", "D", "E", "F")
_CONTAINER_TITLES = {
    "A": "## A. From the user's own words",
    "B": "## B. System readings the user has seen",
    "C": "## C. System readings, provisional",
    "D": "## D. Observed regularities",
    "E": "## E. Declared conditions",
    "F": "## F. How the user decides",
}
#: §3a.4 table — who may ADD directly to each container. B is empty on
#: purpose: "nobody writes here directly — an entry moves here when a
#: presentation record names it" (only :func:`_apply_seen` populates it).
#: C7 (attention round 2026-10-31c): `agent` may do what `human` may, so an
#: agent's shell records its own act as `agent` instead of as the person's.
_WHO_MAY_ADD: dict[str, frozenset[str]] = {
    "A": frozenset({"human", "agent", "steward", "overseer"}),
    "B": frozenset(),
    "C": frozenset({"steward", "overseer"}),
    "D": frozenset({"overseer", "distiller"}),
    "E": frozenset({"human", "agent", "steward", "overseer"}),
    # Only the distiller can add a principle directly. The person's page
    # can replace one in their own words through revise().
    "F": frozenset({"distiller"}),
}
#: Who may mark an entry LAPSED, per container.
_WHO_MAY_LAPSE: dict[str, frozenset[str]] = {
    "A": frozenset({"human", "agent", "steward", "overseer"}),
    "B": frozenset({"human", "agent", "steward", "overseer", "distiller"}),
    "C": frozenset({"human", "agent", "steward", "overseer", "distiller"}),
    "D": frozenset({"human", "agent", "overseer", "distiller"}),
    "E": frozenset({"human", "agent", "steward", "overseer"}),
    "F": frozenset({"human", "agent", "overseer", "distiller"}),
}
#: Same universe as `cases.ACTORS` / `statements.RECORDED_BY_VALUES` (`agent`
#: joined in the attention round, C7: an agent records its own act as its own)
#: — kept as this module's own constant so this module never imports
#: `cases` (which imports THIS module, for `_apply_seen`; a reverse import
#: would cycle).
ACTORS = frozenset({"human", "steward", "overseer", "agent", "distiller"})
SOURCES = frozenset({"own-words", "system-reading"})
STATUSES = frozenset({"CURRENT", "LAPSED"})

UM_ID_RE = re.compile(r"^um-[0-9a-f]{4}$")

#: D2: never used, anywhere, for a user-model entry.
_FORBIDDEN_RE = re.compile(r"\b(ratified|ruled|stated|contradicted)\b", re.IGNORECASE)

#: Gate r2 B1 / Astra 12: `title`, `because`, the lapse cause/contrary
#: text, and `ref` are interpolated straight into this module's
#: line-structured document (`_render_entry`) and reparsed by two bare
#: regexes (`_CONTAINER_HEADING_RE`, `_ENTRY_HEADING_RE`) plus a
#: `- key: value` line scanner (`_parse_entry_fields`) that has no
#: notion of "this line belongs to a different field" — an EMBEDDED
#: NEWLINE in any of these fields therefore becomes structure on the
#: next read (a forged container/entry heading, or a `- key: value`
#: line that silently overwrites a real field on re-parse). D-i's own
#: fix on the CASE side used `^## ` (exactly two hashes) because case
#: headings are always spelled that way; this module's own headings are
#: NOT uniform (`## A.`/`## B.` for containers, `### um-… — …` for
#: entries), so `^## ` alone would miss a forged THREE-hash entry
#: heading — the gate's own probe forged one. Refused here the same
#: secret-scan-style way `cases._refuse_headings` refuses a case's free
#: text: never escaped, never silently accepted.
#: Every character the reader ends a line at (`str.splitlines`), not only the
#: newline: after any other the rest of a value read back as a field too
#: (S-276).
_STRUCTURAL_RE = re.compile(r"[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]|^#+", re.MULTILINE)


def _refuse_structural(*texts: str | None) -> None:
    for text in texts:
        if text and _STRUCTURAL_RE.search(text):
            raise UserModelError(
                "user-model: a free-text field contains an embedded newline "
                "(or another line separator) or a leading '#' heading-shaped line — refused (structural "
                "refusal, gate r2 B1)"
            )


#: The fields :func:`_refuse_structural` checks, per action, named once
#: (2026-10-05). Run `03a07173`'s add `op-3b0e8cf5ca64` was refused because
#: its `because` was a hard-wrapped YAML block scalar: the overseer had
#: been told to write free text that way and never told that these fields
#: refuse a line break. `add_entry` and `lapse_entry` check exactly these
#: fields (:func:`_refuse_structural_fields`), and the overseer's
#: instructions (`overseer/formats.py`, the phase B prompt) are generated
#: from this table, so the two cannot drift. Every item of a list field
#: is checked.
#:
#: 2026-10-05 audit (the blind gate's probe F forged an entry `um-ffff`
#: through `held_since`): every field `_render_entry` writes, and where it
#: comes from --
#:   id, r, status, provisional: set by this module, never by a caller;
#:   source: checked against the closed set `SOURCES` before anything else;
#:   title, because, ref, conditions, statements, basis: here (add);
#:   held_since, recorded_by: caller-supplied text rendered raw (the
#:     agents' add payload goes to `add_entry` as keyword arguments), so
#:     here too (add);
#:   lapsed_at (the `at` argument) and changed_condition (the rendered
#:     cause): caller-supplied, here as `at` and the three causes (lapse).
ONE_LINE_FIELDS: dict[str, tuple[str, ...]] = {
    "add": (
        "title", "because", "ref", "conditions", "statements", "basis",
        "held_since", "recorded_by",
    ),
    "lapse": ("changed_condition", "contrary", "consolidated_into", "at"),
}


def _refuse_structural_fields(
    action: str, values: dict[str, object]
) -> None:
    """:func:`_refuse_structural` over exactly the fields
    ``ONE_LINE_FIELDS[action]`` names; *values* must carry each of them
    (``None`` when absent) and nothing else. A scalar that is not text (a
    YAML date for `held_since`) is checked as it renders, ``str(value)``.

    The drift check is a real refusal, not an ``assert`` (which ``python
    -O`` strips): a call that passes a different set of fields than the
    table names would check fields the agents are not told about, or not
    check fields they are told about."""
    names = ONE_LINE_FIELDS.get(action)
    if names is None or set(values) != set(names):
        raise UserModelError(
            f"user-model: internal -- the one-line check for {action!r} was "
            f"called with fields {sorted(values)}, not {list(names or ())} "
            "(ONE_LINE_FIELDS drifted from its call site); nothing written"
        )
    texts: list[str | None] = []
    for name in names:
        value = values[name]
        if isinstance(value, list):
            texts.extend(value)
        elif value is None or isinstance(value, str):
            texts.append(value)
        else:
            texts.append(str(value))
    _refuse_structural(*texts)


_DELIM = "---"
_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.DOTALL)
_CONTAINER_HEADING_RE = re.compile(r"^## ([A-F])\.[^\n]*$", re.MULTILINE)
_ENTRY_HEADING_RE = re.compile(
    r"^### (um-[0-9a-f]{4}) — (.*?)\s+\(r(\d+)\)\s*$", re.MULTILINE
)


class UserModelError(Exception):
    """A user-model write refused before committing."""

    exit_code = 1


class UserModelUsageError(UserModelError):
    """Malformed invocation / unknown entry id — sysexits EX_USAGE."""

    exit_code = 64


def _doc_path(home: Path) -> Path:
    return home / "user-model.md"


def _yaml():
    return rt_yaml(preserve_quotes=True, width=4096, default_flow_style=False)


def _split_frontmatter(text: str) -> tuple[dict, str]:
    m = _FRONTMATTER_RE.match(text)
    if not m:
        raise UserModelError("user-model: file is not frontmatter + body — malformed")
    fm = _yaml().load(m.group(1))
    return dict(fm or {}), m.group(2)


def _render_frontmatter(fm: dict) -> str:
    import io

    buf = io.StringIO()
    _yaml().dump(fm, buf)
    return f"{_DELIM}\n{buf.getvalue()}{_DELIM}\n"


def _check_vocabulary(*texts: str | None) -> None:
    for text in texts:
        if text and _FORBIDDEN_RE.search(text):
            raise UserModelError(
                "user-model: forbidden vocabulary — 'ratified'/'ruled'/'stated'/"
                "'contradicted' are never used for a user-model entry (D2)"
            )


def _fmt_list(items: list[str]) -> str:
    return "[" + ", ".join(items) + "]"


def _parse_scalar(value: str) -> Any:
    if value == "true":
        return True
    if value == "false":
        return False
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        return [] if not inner else [tok.strip() for tok in inner.split(",") if tok.strip()]
    return value


def _split_containers(body: str) -> dict[str, str]:
    matches = list(_CONTAINER_HEADING_RE.finditer(body))
    out: dict[str, str] = {}
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        out[m.group(1)] = body[start:end]
    return out


def _split_entries(container_text: str) -> list[tuple[str, str, int, str]]:
    matches = list(_ENTRY_HEADING_RE.finditer(container_text))
    out = []
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(container_text)
        out.append((m.group(1), m.group(2), int(m.group(3)), container_text[start:end]))
    return out


#: S-253, all optional. Free text is kept as text even when it
#: looks like a list or a boolean; the rest are lists of plain ids.
#: S-264: ``acted_on`` and ``acted_against`` each finish "In 7 conversations
#: you ..."; ``judged`` names the moments whose fit was looked at, so one that
#: is on neither side was taken off (:func:`taken_off`); ``unfit_kept`` is the
#: last supporting moment, kept though it does not fit, and where it goes once
#: another supports the entry ("mo-... neither"); ``addressed`` says that the
#: line was read and speaks to the person. S-253: ``joined_because`` says why
#: a lapsed line and the one it went into belong together, when it was not
#: just reworded (`portrait/distil.py`). ``rewrote`` names the one line that a
#: job or the person wrote this one in place of. Another going into it
#: clears the field. Ending the person's words requires explicit undo.
_TEXT_FIELDS = frozenset({"because", "changed_condition", "ref", "about", "limits", "acted_on", "acted_against",
                          "unfit_kept", "confirmed_at", "joined_because", "rewrote"})
_ID_LIST_FIELDS = ("yields_to", "moments", "against", "judged")


def _parse_entry_fields(body: str) -> dict:
    fields: dict[str, Any] = {}
    for raw in body.splitlines():
        line = raw.strip()
        if not line.startswith("- "):
            continue
        key, sep, value = line[2:].partition(": ")
        if not sep:
            continue
        name = key.strip()
        fields[name] = value.strip() if name in _TEXT_FIELDS else _parse_scalar(value.strip())
    return fields


def _basis_key(text: str) -> str:
    """*text* with whitespace, commas and square brackets removed: what a
    one-character-per-item `basis` still holds of its original wording
    (`_parse_scalar` splits on commas and drops blank items, so spaces and
    commas were lost; brackets are list syntax)."""
    return re.sub(r"[\s,\[\]]", "", text)


def _lost_basis_text(entry_id: str | None) -> str:
    """What a spelled-out `basis` reads as when its original wording cannot
    be found. Plain short words with spaces, so the secret scan's
    40-character run rules never fire on it, and no comma or bracket, so the
    list rendering keeps it one item."""
    who = entry_id or "this entry"
    return (
        f"{who}: the reason text was lost in the 2026-10-11 storage bug that "
        "stored it one character per item; no single original was found in "
        "the run manifests"
    )


def _heal_char_list(
    value: Any,
    *,
    entry_id: str | None = None,
    resolve: Callable[[str], str | None] | None = None,
) -> Any:
    """Repair a list that is one string written out a character at a time.

    `add_entry` once did `list(basis)` on a string, so an overseer payload
    with `basis: "text"` was stored as `[t, e, x, t]` (um-cea0, 2026-10-11).
    On the next read the spaces and commas were gone as well
    (`_parse_scalar` drops blank items). A list of two or more items that
    are each ONE character is never a real list of references or reasons.

    It reads back as ONE item: the original wording when *resolve* finds
    exactly one (it is given `_basis_key` of the spelled characters and
    returns the original or None), else :func:`_lost_basis_text`. Never the
    bare joined characters: a 40+ letter run with no spaces reads as
    garbage and trips the secret scan's high-entropy rule, which refused
    the overseer's 2026-11-01 stage (run 5b769e3a). The next write of the
    document stores the healed item.

    The S-96 heal (2026-10-30) read such a list as its characters joined,
    and a write before this fix saved that join: ONE item of
    :data:`_JOINED_MIN` or more characters with no whitespace. That item is
    looked up the same way and replaced when exactly one original matches;
    otherwise it is returned unchanged, because a long token may be a real
    reference. Anything else is returned unchanged. Pure: *resolve* does
    any reading."""
    if (
        isinstance(value, list)
        and len(value) >= 2
        and all(isinstance(item, str) and len(item) == 1 for item in value)
    ):
        original = resolve(_basis_key("".join(value))) if resolve else None
        return [original] if original else [_lost_basis_text(entry_id)]
    if (
        resolve is not None
        and isinstance(value, list)
        and len(value) == 1
        and isinstance(value[0], str)
        and len(value[0]) >= _JOINED_MIN
        and not any(ch.isspace() for ch in value[0])
    ):
        original = resolve(_basis_key(value[0]))
        return [original] if original else value
    return value


#: The shortest stored join the heal looks up: the secret scan's
#: high-entropy-base64 rule fires on a run of this many characters.
_JOINED_MIN = 40


def _manifest_basis_strings(data: Any) -> list[str]:
    """Every string value under a `basis` key, anywhere in one parsed run
    manifest (the overseer's `maintenance[].payload.basis`, the steward's
    under its packets)."""
    out: list[str] = []
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, item in node.items():
                if key == "basis" and isinstance(item, str):
                    out.append(item)
                else:
                    stack.append(item)
        elif isinstance(node, list):
            stack.extend(node)
    return out


def _basis_resolver(home: Path) -> Callable[[str], str | None]:
    """A resolver for :func:`_heal_char_list` over the ledger's run
    manifests (`cases/runs/*.json`), where the add payload that was
    spelled out was recorded with its spaces and commas. Read-only, and no
    repository operation; the files are read on the first call only (this
    path is rare). A key matching exactly one distinct original returns it;
    none or several return None. A candidate that could not be rendered on
    one line is never returned."""
    index: dict[str, set[str]] | None = None

    def resolve(key: str) -> str | None:
        nonlocal index
        if index is None:
            index = {}
            for path in sorted((home / "cases" / "runs").glob("*.json")):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, ValueError, RecursionError):
                    # One unreadable manifest never stops a user-model read.
                    continue
                for text in _manifest_basis_strings(data):
                    if text.strip() and not _STRUCTURAL_RE.search(text):
                        index.setdefault(_basis_key(text), set()).add(text)
        found = index.get(key) if key else None
        return next(iter(found)) if found and len(found) == 1 else None

    return resolve


def _entry_from_block(
    entry_id: str, title: str, r: int, body: str,
    resolve: Callable[[str], str | None] | None = None,
) -> dict:
    fields = _parse_entry_fields(body)
    if "basis" in fields:
        fields["basis"] = _heal_char_list(
            fields["basis"], entry_id=entry_id, resolve=resolve
        )
    fields.update({"id": entry_id, "title": title, "r": r})
    return fields


def _text_list(name: str, value: object) -> list[str]:
    """A list-shaped argument as a list of strings. A single string is ONE
    item, never iterated: the overseer's add payload is model-written YAML,
    and `basis: "some reason"` used to be split into characters. `None` and
    an empty string are an empty list; anything else that is not a list of
    strings is a usage error, before anything is written."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    raise UserModelUsageError(
        f"user-model add: {name} must be a string or a list of strings, "
        f"got {type(value).__name__}"
    )


_INTO = "consolidated-into:"
UNDID_REWORD = "You undid your wording."


def went_into(entry: dict) -> str:
    """The id *entry* names as the one it went into, however it was spelled;
    "" when it ended for another reason or stands."""
    text = str(entry.get("changed_condition") or "").strip()
    return text.removeprefix(_INTO).strip() if text.startswith(_INTO) and entry.get("status") == "LAPSED" else ""


def became(containers: dict[str, list[dict]]) -> dict[str, str]:
    """For each entry that ended in favour of another, the CURRENT one it is
    today, through as many as it takes. One whose line was dropped is not here."""
    entries = {e["id"]: e for held in containers.values() for e in held}
    found = {}
    for first in entries:
        i, passed = first, {first}
        while (i in entries and entries[i].get("status") == "LAPSED"
               and (into := str(entries[i].get("changed_condition"))).startswith(_INTO)):
            i = into.removeprefix(_INTO)
            if i in passed:
                break
            passed.add(i)
        if i != first and entries.get(i, {}).get("status") == "CURRENT":
            found[first] = i
    return found


def way(containers: dict[str, list[dict]], entry_id: str) -> list[str]:
    """*entry_id* and every entry it went into since, one after the other,
    whether or not the last of them still stands."""
    entries = {e["id"]: e for held in containers.values() for e in held}
    passed = [entry_id]
    while (i := went_into(entries.get(passed[-1], {}))) and i not in passed:
        passed.append(i)
    return passed


def _follow_links(containers: dict[str, list[dict]]) -> None:
    """What an entry gives way to may have ended in favour of another since.
    Whoever ended it, the link means the one it is today, and the next write
    of the document stores that. A link to a dropped entry is left, for when
    that is put back."""
    now = became(containers)
    for entries in containers.values():
        for e in entries:
            if isinstance(e.get("yields_to"), list) and now.keys() & set(e["yields_to"]):
                e["yields_to"] = [i for i in dict.fromkeys(now.get(i, i) for i in e["yields_to"]) if i != e["id"]]


def _load(home: Path) -> tuple[dict, dict[str, list[dict]]]:
    path = _doc_path(home)
    if not path.exists():
        return (
            {"revision": 0, "updated_at": None, "updated_by": None},
            {c: [] for c in CONTAINERS},
        )
    text = path.read_text(encoding="utf-8")
    fm, body = _split_frontmatter(text)
    container_texts = _split_containers(body)
    containers: dict[str, list[dict]] = {}
    resolve = _basis_resolver(home)
    for letter in CONTAINERS:
        raw = container_texts.get(letter, "")
        containers[letter] = [
            _entry_from_block(*e, resolve=resolve) for e in _split_entries(raw)
        ]
    _follow_links(containers)
    return fm, containers


def _render_entry(e: dict) -> str:
    lines = [f"### {e['id']} — {e['title']}          (r{e['r']})"]
    lines.append(f"- held_since: {e['held_since']}")
    lines.append(f"- because: {e['because']}")
    for name in ("about", "limits", "acted_on", "acted_against"):
        if e.get(name):
            lines.append(f"- {name}: {e[name]}")
    lines.append(f"- conditions: {_fmt_list(e.get('conditions') or [])}")
    lines.append(f"- status: {e['status']}")
    if e["status"] == "LAPSED":
        # Older records may lack either: they stay as they are, and never stop the next write.
        lines += [f"- {name}: {e.get(name) or ''}".rstrip() for name in ("lapsed_at", "changed_condition")]
        if e.get("joined_because"):
            lines.append(f"- joined_because: {e['joined_because']}")
    lines.append(f"- source: {e['source']}")
    if e.get("ref") is not None:
        lines.append(f"- ref: {e['ref']}")
    if e.get("statements"):
        lines.append(f"- statements: {_fmt_list(e['statements'])}")
    if e.get("recorded_by") is not None:
        lines.append(f"- recorded_by: {e['recorded_by']}")
    if e.get("basis"):
        lines.append(f"- basis: {_fmt_list(e['basis'])}")
    for name in _ID_LIST_FIELDS:
        if e.get(name):
            lines.append(f"- {name}: {_fmt_list(e[name])}")
    if e.get("unfit_kept"):
        lines.append(f"- unfit_kept: {e['unfit_kept']}")
    if e.get("addressed"):
        lines.append("- addressed: true")
    if e.get("rewrote"):
        lines.append(f"- rewrote: {e['rewrote']}")
    if e.get("confirmed_at"):
        lines.append(f"- confirmed_at: {e['confirmed_at']}")
    if "provisional" in e and e["provisional"] is not None:
        lines.append(f"- provisional: {'true' if e['provisional'] else 'false'}")
    return "\n".join(lines) + "\n"


def _render_doc(fm: dict, containers: dict[str, list[dict]]) -> str:
    parts = [_render_frontmatter(fm)]
    for letter in CONTAINERS:
        parts.append(_CONTAINER_TITLES[letter])
        parts.append("")
        for e in containers[letter]:
            parts.append(_render_entry(e).rstrip("\n"))
            parts.append("")
    return "\n".join(parts).rstrip("\n") + "\n"


def _save(home: Path, fm: dict, containers: dict[str, list[dict]], *, by: str | None) -> tuple[Path, dict]:
    new_fm = dict(fm)
    new_fm["revision"] = int(fm.get("revision") or 0) + 1
    new_fm["updated_at"] = chrono.now_iso()
    if by is not None:
        new_fm["updated_by"] = by
    elif "updated_by" not in new_fm:
        new_fm["updated_by"] = None
    path = _doc_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, _render_doc(new_fm, containers), fsync=True)
    return path, new_fm


def _find(containers: dict[str, list[dict]], entry_id: str) -> tuple[str | None, dict | None]:
    for letter in CONTAINERS:
        for e in containers[letter]:
            if e["id"] == entry_id:
                return letter, e
    return None, None


def _new_um_id(containers: dict[str, list[dict]]) -> str:
    existing = {e["id"] for letter in CONTAINERS for e in containers[letter]}
    for _ in range(4096):
        candidate = "um-" + uuid.uuid4().hex[:4]
        if candidate not in existing:
            return candidate
    raise UserModelError("user-model: could not allocate a unique entry id")  # pragma: no cover


# ------------------------------------------------------------- add_entry


def add_entry(
    home: Path | str,
    *,
    container: str,
    title: str,
    because: str,
    source: str,
    by: str,
    held_since: str | None = None,
    conditions: list[str] | None = None,
    ref: str | None = None,
    statements: list[str] | None = None,
    recorded_by: str | None = None,
    basis: list[str] | None = None,
) -> str:
    """Add one entry to *container* (§3a.4 table). Refuses a container/
    source mismatch, a container B add (nobody adds there directly — see
    :func:`_apply_seen`), a container E system-reading add (S10: E holds
    only own-words entries — human unconditionally, steward/overseer
    only with an own-words reference), an actor not permitted for that
    container, a B/C system-reading with no statement id (R-6c),
    forbidden vocabulary, or a secret-scan hit on `title`/`because`.

    D-f: there is no `provisional` parameter — a system-reading entry is
    ALWAYS created `provisional: true` (an own-words entry never carries
    the field at all); no caller, CLI or Python, can create an
    already-seen reading."""
    home = Path(home)
    if container not in CONTAINERS:
        raise UserModelUsageError(f"user-model add: container must be one of {CONTAINERS}, got {container!r}")
    if by not in ACTORS:
        raise UserModelUsageError(f"user-model add: by must be one of {sorted(ACTORS)}, got {by!r}")
    if by not in _WHO_MAY_ADD[container]:
        raise UserModelError(
            f"user-model add: container {container} may not be added to by {by!r} (§3a.4)"
        )
    if source not in SOURCES:
        raise UserModelUsageError(f"user-model add: source must be one of {sorted(SOURCES)}, got {source!r}")
    if container == "A" and source != "own-words":
        raise UserModelError("user-model add: container A holds only own-words entries")
    if container in ("C", "D") and source != "system-reading":
        raise UserModelError(f"user-model add: container {container} holds only system-reading entries")
    if container == "E" and source != "own-words":
        raise UserModelError(
            "user-model add: container E holds only own-words entries (S10, §3a.4 E row)"
        )
    if not title or not title.strip():
        raise UserModelUsageError("user-model add: title is required")
    if not because or not because.strip():
        raise UserModelUsageError("user-model add: because is required")

    # A list field given as one string is one item (see `_text_list`).
    conditions = _text_list("conditions", conditions)
    statements = _text_list("statements", statements)
    basis = _text_list("basis", basis)

    _check_vocabulary(title, because)
    hits = secret_scan(title) + secret_scan(because)
    if hits:
        raise attach_hits(UserModelError(format_refusal(hits)), hits)
    # Gate r2 B1 / Astra 12: refuse before any write, same as the secret
    # scan just above — `ref` is included because it too is rendered as
    # a raw line (`_render_entry`'s `- ref: …`).
    # Fold r2 residual (builder's own post-commit find): the list-shaped
    # fields render through `_fmt_list` as raw text on one line each, so
    # every ITEM is a free-text field too — refuse per item.
    _refuse_structural_fields("add", {
        "title": title, "because": because, "ref": ref,
        "conditions": conditions, "statements": statements, "basis": basis,
        "held_since": held_since, "recorded_by": recorded_by,
    })

    statements = list(statements or [])
    if source == "system-reading":
        if container in ("B", "C") and not statements:
            raise UserModelError(
                f"user-model add: a {container} entry needs at least one statement id (R-6c)"
            )
        if not ref:
            raise UserModelUsageError("user-model add: system-reading entries need a ref")
    if source == "own-words" and not ref:
        raise UserModelUsageError("user-model add: own-words entries need a stmt-... ref")

    # Astra 4/10 (item 6): id allocation is state-dependent (it must see
    # every currently-live id to avoid a collision) — load and allocate
    # INSIDE the lock, not before it. Every check above is pure input,
    # unaffected by a concurrent writer, and stays outside.
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            fm, containers_map = _load(home)
            entry_id = _new_um_id(containers_map)
            entry: dict[str, Any] = {
                "id": entry_id,
                "title": title,
                "r": 1,
                "held_since": held_since or chrono.now_iso()[:10],
                "because": because,
                "conditions": list(conditions or []),
                "status": "CURRENT",
                "source": source,
                "ref": ref,
            }
            if source == "system-reading":
                entry["statements"] = statements
                entry["provisional"] = True
            else:
                if recorded_by is not None:
                    entry["recorded_by"] = recorded_by
            if basis:
                entry["basis"] = list(basis)

            containers_map = dict(containers_map)
            containers_map[container] = containers_map[container] + [entry]

            path, _new_fm = _save(home, fm, containers_map, by=by)
            message = f"self-learn: user-model add {entry_id} ({container})"
            sha = gitops.stage_and_commit(home, [path], message, because)
            if sha is None:  # pragma: no cover
                raise UserModelError("user-model add: internal — commit produced nothing")
    finally:
        hold.release()
    return entry_id


# ----------------------------------------------------------- lapse_entry


def lapse_entry(
    home: Path | str,
    entry_id: str,
    *,
    changed_condition: str | None = None,
    contrary: str | None = None,
    consolidated_into: str | None = None,
    by: str,
    at: str | None = None,
) -> str:
    """Mark *entry_id* LAPSED. Refuses without EXACTLY one of
    `changed_condition`/`contrary`/`consolidated_into` — D6/S-65:
    "nothing lapses for lack of a reply", so every lapse names a cause;
    there is no code path here that lapses on elapsed clock time (see
    this module's own docstring for the grep proof)."""
    home = Path(home)
    if by not in ACTORS:
        raise UserModelUsageError(f"user-model lapse: by must be one of {sorted(ACTORS)}, got {by!r}")
    named = [x for x in (changed_condition, contrary, consolidated_into) if x]
    if len(named) != 1:
        raise UserModelUsageError(
            "user-model lapse: needs exactly one of --changed-condition / "
            "--contrary / --consolidated-into"
        )
    if not isinstance(named[0], str):  # an agent's update is YAML, and a job must be able to refuse it and go on
        raise UserModelUsageError(f"user-model lapse: the cause must be text, got {type(named[0]).__name__}")
    if not named[0].strip().removeprefix(_INTO).strip():
        raise UserModelUsageError("user-model lapse: the cause is blank; say what changed, what speaks against it or where it went")
    if UM_ID_RE.match(entry_id) is None:
        raise UserModelUsageError(f"user-model lapse: malformed entry id {entry_id!r}")

    given: dict[str, object] = {"changed_condition": changed_condition, "contrary": contrary,
                                "consolidated_into": consolidated_into, "at": at}
    # The stored text is what readers follow, so a reason spelled like it is a
    # consolidation too, with all that goes with one (S-276). Both
    # spellings come to the id as the reader will see it, before it is looked up.
    changed_text = named[0]
    if consolidated_into or changed_text.strip().startswith(_INTO):
        consolidated_into = changed_text.strip().removeprefix(_INTO).strip()
        changed_text = f"{_INTO}{consolidated_into}"
    _check_vocabulary(changed_text)
    # B2 (item 2): the changed-condition/contrary text is free text like
    # any other — scan it before it can ever reach the committed file.
    hits = secret_scan(changed_text)
    if hits:
        raise attach_hits(UserModelError(format_refusal(hits)), hits)
    # Gate r2 B1 / Astra 12: same structural refusal as `add_entry` — the
    # lapse cause is rendered as `- changed_condition: …`, one more line
    # a newline could turn into forged structure. Checked field by field
    # (`ONE_LINE_FIELDS["lapse"]`), which refuses everything the rendered
    # `changed_text` would and names the fields the overseer is told about.
    # As they were given: what is trimmed off above was still in the update.
    _refuse_structural_fields("lapse", given)

    # Astra 4/10 (item 6): `_load`/`_find` (and the checks that depend on
    # what they find — permission-by-container, already-LAPSED) are
    # state-dependent and move inside the lock; only the pure-input
    # checks above (actor shape, exactly-one-cause, id shape, vocabulary,
    # secret scan) run before it.
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            fm, containers_map = _load(home)
            letter, found = _find(containers_map, entry_id)
            if found is None or letter is None:
                raise UserModelUsageError(f"user-model lapse: unknown entry {entry_id}")
            if by not in _WHO_MAY_LAPSE[letter]:
                raise UserModelError(f"user-model lapse: container {letter} may not be lapsed by {by!r}")
            if found.get("status") == "LAPSED":
                raise UserModelError(f"user-model lapse: {entry_id} is already LAPSED")
            if by in ("steward", "overseer", "distiller") and vouched(found):
                raise UserModelError(
                    f"user-model lapse: the user wrote or confirmed {entry_id} themselves; only they drop it")
            if by in ("steward", "overseer", "distiller"):
                from .portrait import discuss  # it builds on this module

                if consolidated_into and found.get("source") == "own-words":  # whoever wrote them down
                    raise UserModelError(f"user-model lapse: {entry_id} is in the user's own words, which go into no other entry")
                if entry_id in discuss.on_the_table(home):
                    raise UserModelError(f"user-model lapse: the user has {entry_id} in an open draft; "
                                         "it stays until they apply that or let it go"
                                         + ("; part of that draft cannot be read" if entry_id in discuss.unreadable(home) else ""))

            new_entry = dict(found)
            new_entry["r"] = int(found["r"]) + 1
            new_entry["status"] = "LAPSED"
            new_entry["lapsed_at"] = at or chrono.now_iso()[:10]
            new_entry["changed_condition"] = changed_text

            containers_map = dict(containers_map)
            containers_map[letter] = [
                new_entry if e["id"] == entry_id else e for e in containers_map[letter]
            ]
            if consolidated_into and (into := _find(containers_map, consolidated_into)[1]):
                into.pop("rewrote", None)

            path, _new_fm = _save(home, fm, containers_map, by=by)
            message = f"self-learn: user-model lapse {entry_id}"
            sha = gitops.stage_and_commit(home, [path], message, changed_text)
            if sha is None:  # pragma: no cover
                raise UserModelError("user-model lapse: internal — commit produced nothing")
    finally:
        hold.release()
    return entry_id


# ------------------------------------------------- seen by the user


def _validate_seen(
    home: Path | str, entry_ids: list[str]
) -> tuple[dict, dict[str, list[dict]], dict[str, tuple[str, dict]]]:
    """Load (under the caller's already-open lock) and validate every id
    in *entry_ids* — well-formed, known, `source == system-reading` (has
    a `provisional` field) — performing NO writes. Raises on the FIRST
    invalid id. Separate from the write (gate r2
    S2) so a caller with its OWN file to write first (`cases.observe`)
    can validate here — before ANYTHING is written anywhere (B1) — then
    write its own file, then call :func:`_apply_seen` for the flip,
    bracketing the two writes with an intent for crash recovery. Returns
    `(fm, containers_map, targets)` — `targets` maps each entry id to its
    `(container_letter, entry_dict)`, ready for :func:`_apply_seen`."""
    home = Path(home)
    fm, containers_map = _load(home)
    targets: dict[str, tuple[str, dict]] = {}
    for entry_id in entry_ids:
        if UM_ID_RE.match(entry_id) is None:
            raise UserModelUsageError(f"user-model: malformed entry id {entry_id!r}")
        letter, found = _find(containers_map, entry_id)
        if found is None or letter is None:
            raise UserModelUsageError(f"user-model: unknown entry {entry_id}")
        if found.get("source") != "system-reading" or "provisional" not in found:
            raise UserModelError(
                f"user-model: {entry_id} has no provisional field — own-words "
                "entries are never marked seen"
            )
        targets[entry_id] = (letter, found)
    return fm, containers_map, targets


def _apply_seen(
    home: Path | str,
    fm: dict,
    containers_map: dict[str, list[dict]],
    targets: dict[str, tuple[str, dict]],
) -> Path:
    """Apply the flip for already-:func:`_validate_seen`-d *targets* and
    `_save` — but does NOT commit (gate r2 S2). The CALLER must already hold the ledger lock
    and is responsible for the commit.

    D-a: only a container-C entry moves into B when flipped (B's ≥1
    statement invariant is never violated — nothing moves into B without
    one). A container-D entry (which `add_entry` may create with zero
    statements, §3a.4 D row) flips `provisional` IN PLACE and stays in D
    — moving it into B would manufacture a B entry `add_entry` itself
    would have refused to create directly (S5).

    Changes NOTHING else about any entry — never bumps `r` (a
    presentation is not a dependency move; bumping `r` here would make
    every case citing `um-…@rN` read as "the dependency moved" merely
    because the user was shown it, which is exactly the confusion the
    revision counter exists to avoid — D-b amends the spec sentence that
    otherwise reads as requiring this). A no-op (per id) on an entry
    already `provisional: false` — still written/committed by the
    caller, idempotent, not an error."""
    home = Path(home)
    containers_map = dict(containers_map)
    for entry_id, (letter, found) in targets.items():
        if found["provisional"] is False:
            continue  # no-op: already seen
        new_entry = dict(found)
        new_entry["provisional"] = False
        if letter == "C":
            containers_map[letter] = [e for e in containers_map[letter] if e["id"] != entry_id]
            containers_map["B"] = containers_map["B"] + [new_entry]
        else:  # D-a: D stays D; B (already there) or any other flips in place
            containers_map[letter] = [
                new_entry if e["id"] == entry_id else e for e in containers_map[letter]
            ]

    path, _new_fm = _save(home, fm, containers_map, by=None)
    return path


# ------------------------------------------------- many changes, one commit

_R = TypeVar("_R")


def one_line(text: str) -> str:
    """*text* as this file can hold it: one line, no leading heading mark."""
    return " ".join(text.split()).lstrip("#").strip()


def fresh_entry(containers: dict[str, list[dict]], container: str, **fields: Any) -> dict:
    """Append a new CURRENT entry to *container* and return it; for an
    ``edit`` passed to :func:`revise`. The caller has checked the text. What was
    taken off an entry that read the same stays off this one."""
    entry: dict[str, Any] = {
        "id": _new_um_id(containers), "r": 1, "held_since": chrono.now_iso()[:10],
        "conditions": [], "status": "CURRENT", "source": "system-reading", "ref": None,
        **fields,
    }
    if entry["source"] == "system-reading":
        entry.setdefault("provisional", True)
    if off := barred(containers, str(entry.get("title"))):
        for key in ("moments", "against"):
            if entry.get(key):
                entry[key] = [m for m in entry[key] if m not in off]
        entry["judged"] = sorted(off)
    containers[container].append(entry)
    return entry


def own_words(container: str, entry: dict) -> bool:
    """No job adds evidence to these, even when the person also confirmed
    them. A confirmed reading, by contrast, can still gain evidence."""
    return container in ("A", "E") or (container == "F" and entry.get("source") == "own-words")


def vouched(entry: dict) -> bool:
    """The person wrote this on their page, or said it is right. No job may
    drop or reword it; only they can."""
    return bool(entry.get("confirmed_at")) or (
        entry.get("source") == "own-words" and entry.get("recorded_by") == "human")


def taken_off(entry: dict) -> list[str]:
    """The moments found to say nothing about *entry* (S-264). No job links
    them to it again."""
    linked = {*(entry.get("moments") or []), *(entry.get("against") or [])}
    return [m for m in entry.get("judged") or [] if m not in linked]


def reads_the_same(one: str, other: str) -> bool:
    """Whether two titles say the same, capitals and the full stop aside."""
    return one_line(one).casefold().rstrip(" .") == one_line(other).casefold().rstrip(" .")


def barred(containers: dict[str, list[dict]], title: str) -> set[str]:
    """The moments taken off any entry, held or not, that reads as *title*
    does. A line that says something else starts afresh."""
    return {m for entries in containers.values() for e in entries if reads_the_same(e["title"], title)
            for m in taken_off(e)}


def lapsed(entry: dict, why: str) -> None:
    """Mark *entry* (inside an ``edit``) as no longer held, saying why."""
    entry.update(r=int(entry["r"]) + 1, status="LAPSED",
                 lapsed_at=chrono.now_iso()[:10], changed_condition=one_line(why))


def commit_files(home: Path, writes: dict[Path, str], *, op: str, subject: str,
                 body: str | None = None) -> None:
    """Write *writes* and commit them as one recorded transaction. Called
    under the ledger lock. A refused commit puts every file back."""
    paths = list(writes)
    before = {p: p.read_bytes() if p.is_file() else None for p in paths}
    intent = intents.begin(home, op, paths, subject)
    for path, text in writes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        fsops.atomic_write(path, text, fsync=True)
    intents.complete(intent)
    try:
        gitops.stage_and_commit(home, paths, subject, body)
    except gitops.GitOpsError:
        for path, old in before.items():
            if old is None:
                path.unlink(missing_ok=True)
            else:
                fsops.atomic_write(path, old, fsync=True)
        gitops.unstage(home, paths)
        intents.finish(intent)
        raise
    intents.finish(intent)


def revise(
    home: Path | str, edit: Callable[[dict[str, list[dict]]], _R], *, by: str, message: str,
    body: str | None = None, also: Callable[[_R], dict[Path, str]] | None = None,
) -> _R:
    """Apply *edit* to the entries and commit the result once (S-253).

    *edit* runs under the ledger lock on the entries as they are at that
    moment, so it must re-check anything it decided earlier; raising from it
    writes nothing. *also* names other ledger files that belong to the same
    change."""
    home = Path(home)
    if by not in ACTORS:
        raise UserModelUsageError(f"user-model: by must be one of {sorted(ACTORS)}, got {by!r}")
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            fm, loaded = _load(home)
            containers = copy.deepcopy(loaded)
            result = edit(containers)
            new_fm = {**fm, "revision": int(fm.get("revision") or 0) + 1,
                      "updated_at": chrono.now_iso(), "updated_by": by}
            if by == "human":  # read by `portrait/job.py`: they said something new
                new_fm["answered_at"] = new_fm["updated_at"]
            writes = {_doc_path(home): _render_doc(new_fm, containers), **(also(result) if also else {})}
            commit_files(home, writes, op="user-model", subject=message, body=body)
    finally:
        hold.release()
    return result


# ---------------------------------------------------------------- show


def show(home: Path | str) -> dict:
    """Read-only: the whole document as `{"frontmatter": {...},
    "containers": {"A": [...], ..., "F": [...]}}`."""
    home = Path(home)
    fm, containers_map = _load(home)
    return {"frontmatter": fm, "containers": containers_map}
