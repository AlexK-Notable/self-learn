"""The owned-skills registry (SK-R, S-107; skill-writing plan §4.0).

A skill is **self-learn's own** when ``<ledger>/owned-skills.yaml`` has a
``live`` row for it. The ledger holds the registry row; the skill's files
live in the skills root (claude-skills), which stays the source of truth
for what the skill says. This module is the one place that reads and
writes that file. It knows nothing about the skills root, the template
checks or the overseer: ``skill_writer`` (SK1), ``verbs`` (SK2), the
overseer (SK3/SK4/SK7), the steward (SK6) and the selftest (SK9) all build
on the contract below.

The file::

    version: 1
    skills:
      <name>:
        status: live             # live | retired
        plugin: plugins/<name>   # relative to the skills root
        created:    {at: <iso>, case: case-xxxxxxxx|null, by: overseer|human|agent}
        last_write: {at: <iso>, case: case-xxxxxxxx|null, by: overseer|human|agent,
                     authored_sha256: <64 hex>}
        retired:    {at: <iso>, case: case-xxxxxxxx|null, by: overseer|human|agent}
                                 # only when status is retired
        renamed_from: [<old name>, ...]                     # optional
        renamed: {at: <iso>, case: case-xxxxxxxx|null, by: overseer|human|agent, from: <old name>}
                                 # the live skill's latest rename; absent on a row renamed before 2026-12-24
        retire_requested: {at: <iso>, by: human|agent, grant: stmt-xxxxxxxx}
                                 # optional, live rows only; grant only with by: agent
    vetoed:
      - {name: <name>, at: <iso>, by: human|agent, grant: stmt-xxxxxxxx}
        # by and grant are optional (a veto recorded before
        # S-110 has neither); a veto recorded then carries
        # statement: stmt-xxxxxxxx, the user's words through the old
        # ``overseer respond --veto-skill``; statement may be null.

Public surface:

    load(home) -> Registry                  # a missing file is an empty registry
    Registry.is_owned(name) -> bool         # a LIVE row only
    Registry.live() -> list[str]
    Registry.vetoed_names() -> list[str]
    Registry.row(name) -> dict | None       # any status; a copy
    Registry.add_veto(name, *, at, by, grant=None) -> bool
    Registry.veto_of(name) -> dict | None
    with_update(home, fn, *, subject) -> str | None
    authored_sha256(skill_md_text, reference_files) -> str

Rules the file is held to (each refusal names the key and the skill):

- an unknown top-level key, row key or sub-key is refused, not ignored;
- ``status`` is ``live`` or ``retired``; a retired row carries ``retired``
  and a live row does not;
- every ``case`` is a case id, or ``null`` for a step a person or an agent
  under the user's standing grant took without one (``by: human`` or
  ``by: agent``; never the overseer's: its steps always answer a case);
  every ``statement`` and ``grant`` a statement id, every ``by`` is
  ``overseer``, ``human`` or ``agent``, every ``authored_sha256`` is 64
  lowercase hex digits, every ``at`` is a timestamp;
- ``plugin`` is exactly ``plugins/<the row's own name>``: a relative path
  that cannot climb out of the skills root and cannot name another skill's
  folder or one two rows share, because the retire and rename steps delete
  and move what it names.

A retired row stays in the file with its ``retired`` stamp. Rows are keyed by
name, so writing a row for a retired name replaces the retired row (git keeps
it); whether ``skill write`` may reuse a retired name is SK1's rule, not this
module's.

**Writing.** :func:`with_update` is the ONLY writer. It opens
:func:`self_learn.intents.ledger_write` (the same ledger lock
``verbs._ledger_write`` delegates to; used directly so this module does not
import ``verbs``, which will import it), re-reads the file INSIDE the lock,
hands the callback a private copy, validates the result, and only then
writes (under an intent, so a crash between the write and the commit is
finished by the next ledger write) and makes ONE commit. A callback that
changes nothing writes nothing and commits nothing. The write and the
commit stay in named helpers called from inside the lock's ``with`` block,
never in a nested closure, so ``tests/test_lock_invariant.py`` sees them
without any ``NOT_REPO_TRUTH`` entry.

**The authored hash.** :func:`authored_sha256` is what the compare-and-swap
in ``skill write`` (D4) uses to tell "the files are as self-learn last wrote
them" from "a person edited them since". It covers everything a person or
the overseer authors and nothing the compilers own, so the lessons moving in
and out of the skill never change it. The compilers own three things, and
all three are left out:

- the managed section of SKILL.md (``BEGIN_MARKER`` through ``END_MARKER``);
- the pointer block of SKILL.md that a skill-scoped ``reference`` route adds
  (``POINTER_BEGIN_MARKER`` through ``POINTER_END_MARKER``);
- the reference shelf, ``references/LEARNINGS.md``, which a ``reference``
  route creates and appends to (``compilers.compile_reference``). The shelf's
  own header says it is never hand-edited, and no authored file may use the
  name: pass it or leave it out, it is not hashed either way.

Every other reference file counts in full. A lesson routed with an explicit
``--dest`` into one of those files appends an entry to it, and that entry
counts as authored text; SK1 decides whether ``skill write`` accepts such a
route into an owned skill.
"""

from __future__ import annotations

import copy
import io
import posixpath
import re
from collections.abc import Callable, Mapping
from datetime import date, datetime, timezone
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from . import gitops, intents, sentinel
from .cases import CASE_ID_RE
from .compilers import (
    BEGIN_MARKER,
    DEFAULT_REFERENCE_BASENAME,
    END_MARKER,
    POINTER_BEGIN_MARKER,
    POINTER_END_MARKER,
)
from .compiled import sha256_hex
from .primitives import chrono, fsops, yamlio
from .skill_scaffold import SKILL_ENTRY_FILE, SKILL_NAME_MAX_CHARS, SKILL_NAME_RE
from .statements import STMT_ID_RE

__all__ = [
    "BY_VALUES",
    "CASELESS_BY_VALUES",
    "REGISTRY_FILENAME",
    "REQUEST_BY_VALUES",
    "REGISTRY_VERSION",
    "STATUSES",
    "STATUS_LIVE",
    "STATUS_RETIRED",
    "Registry",
    "SkillRegistryError",
    "authored_sha256",
    "load",
    "registry_path",
    "render",
    "with_update",
]

#: The registry's file name, directly under the ledger home.
REGISTRY_FILENAME = "owned-skills.yaml"
REGISTRY_VERSION = 1

STATUS_LIVE = "live"
STATUS_RETIRED = "retired"
STATUSES = (STATUS_LIVE, STATUS_RETIRED)

#: Who made a registry change: the overseer's runner, a person through the CLI,
#: or an agent's shell running the CLI under the user's standing grant
#: (S-109: an agent's act is never recorded as the person's).
BY_VALUES = ("overseer", "human", "agent")

_TOP_KEYS = ("version", "skills", "vetoed", "registrations")
_ROW_KEYS = (
    "status", "plugin", "created", "last_write", "retired", "renamed_from", "renamed",
    "retire_requested",
)
_STAMP_KEYS = ("at", "case", "by")
_RENAME_KEYS = (*_STAMP_KEYS, "from")
_WRITE_KEYS = ("at", "case", "by", "authored_sha256", "reference_pack")
_VETO_KEYS = ("name", "at", "statement", "by", "grant")
_REQUEST_KEYS = ("at", "by", "grant")
#: Who may make a request (a veto, a retirement request): the person, or an
#: agent under the user's standing grant. The overseer never asks itself.
REQUEST_BY_VALUES = ("human", "agent")
#: Who may take a step that answers no case (S-110).
CASELESS_BY_VALUES = ("human", "agent")

_PLUGIN_RE = re.compile(r"plugins/[a-z0-9][a-z0-9-]*")

#: The reference shelf the compilers own, as a key of ``authored_sha256``'s
#: file map (a path under the skill's directory).
_SHELF_KEY = f"references/{DEFAULT_REFERENCE_BASENAME}"
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class SkillRegistryError(Exception):
    """The registry file is unreadable or invalid, or an update would make
    it so. Raised before anything is written."""


# ------------------------------------------------------------------ the file


def registry_path(home: Path | str) -> Path:
    return Path(home) / REGISTRY_FILENAME


def _where(*parts: str) -> str:
    return f"{REGISTRY_FILENAME}: " + ".".join(parts)


def _check_keys(mapping: object, allowed: tuple[str, ...], where: str) -> dict:
    if not isinstance(mapping, Mapping):
        raise SkillRegistryError(f"{where}: must be a mapping, got {type(mapping).__name__}")
    for key in mapping:
        if key not in allowed:
            raise SkillRegistryError(
                f"{where}: unknown key {key!r} (allowed: {', '.join(allowed)})"
            )
    return dict(mapping)


def _need(mapping: dict, key: str, where: str) -> object:
    if key not in mapping:
        raise SkillRegistryError(f"{where}: missing {key!r}")
    return mapping[key]


def _check_at(value: object, where: str) -> str:
    """A timestamp as the ledger writes it. ruamel hands back a ``datetime``
    for an unquoted ISO scalar, so a hand-written file still loads."""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return chrono.now_iso(value)
    if isinstance(value, date) or not isinstance(value, str) or chrono.to_dt(value) is None:
        raise SkillRegistryError(f"{where}: {value!r} is not a timestamp")
    return value


def _check_case(value: object, where: str) -> str:
    if not isinstance(value, str) or CASE_ID_RE.fullmatch(value) is None:
        raise SkillRegistryError(f"{where}: {value!r} is not a case id (case-xxxxxxxx)")
    return value


def _check_statement(value: object, where: str) -> str:
    if not isinstance(value, str) or STMT_ID_RE.fullmatch(value) is None:
        raise SkillRegistryError(f"{where}: {value!r} is not a statement id (stmt-xxxxxxxx)")
    return value


def _check_by(value: object, where: str) -> str:
    if value not in BY_VALUES:
        raise SkillRegistryError(f"{where}: {value!r} must be one of {', '.join(BY_VALUES)}")
    return value  # type: ignore[return-value]


def _check_name(value: object, where: str) -> str:
    if (
        not isinstance(value, str)
        or SKILL_NAME_RE.fullmatch(value) is None
        or len(value) > SKILL_NAME_MAX_CHARS
    ):
        raise SkillRegistryError(
            f"{where}: {value!r} is not a skill name (kebab-case, at most "
            f"{SKILL_NAME_MAX_CHARS} characters)"
        )
    return value


def _check_stamp_case(stamp: dict, where: str) -> str | None:
    """A stamp's ``case``: a case id, or ``None`` for a person's step (or an
    agent's under the grant) that answered no case. The overseer's steps
    always answer one, so ``case: null`` with ``by: overseer`` is refused."""
    case = _need(stamp, "case", where)
    if case is None:
        by = _need(stamp, "by", where)
        if by not in CASELESS_BY_VALUES:
            raise SkillRegistryError(
                f"{where}.case: case may be null only for a person's step (by: human) or an "
                f"agent's under the user's standing grant (by: agent), not by: {by!r}"
            )
        return None
    return _check_case(case, f"{where}.case")


def _check_stamp(value: object, where: str) -> dict:
    stamp = _check_keys(value, _STAMP_KEYS, where)
    return {
        "at": _check_at(_need(stamp, "at", where), f"{where}.at"),
        "case": _check_stamp_case(stamp, where),
        "by": _check_by(_need(stamp, "by", where), f"{where}.by"),
    }


def _check_request_by(entry: dict, where: str) -> dict:
    """``by`` and ``grant`` of a request (a veto or a retirement request):
    ``by`` is ``human`` or ``agent``; ``grant`` is the statement id of the
    user's standing grant an agent acted under, and only an agent's request
    carries one."""
    out: dict = {}
    if "by" in entry:
        by = entry["by"]
        if by not in REQUEST_BY_VALUES:
            raise SkillRegistryError(
                f"{where}.by: {by!r} must be one of {', '.join(REQUEST_BY_VALUES)}"
            )
        out["by"] = by
    if "grant" in entry:
        if out.get("by") != "agent":
            raise SkillRegistryError(
                f"{where}.grant: only an agent's request (by: agent) runs under the grant"
            )
        out["grant"] = _check_statement(entry["grant"], f"{where}.grant")
    return out


def _check_retire_request(value: object, where: str) -> dict:
    request = _check_keys(value, _REQUEST_KEYS, where)
    _need(request, "by", where)
    return {"at": _check_at(_need(request, "at", where), f"{where}.at"),
            **_check_request_by(request, where)}


def _check_last_write(value: object, where: str) -> dict:
    stamp = _check_keys(value, _WRITE_KEYS, where)
    if "reference_pack" in stamp and (not isinstance(stamp["reference_pack"], str) or not stamp["reference_pack"].strip()):
        raise SkillRegistryError(f"{where}.reference_pack: expected a nonempty version string")
    sha = _need(stamp, "authored_sha256", where)
    if not isinstance(sha, str) or _SHA256_RE.fullmatch(sha) is None:
        raise SkillRegistryError(
            f"{where}.authored_sha256: {sha!r} is not 64 lowercase hex digits"
        )
    return {
        "at": _check_at(_need(stamp, "at", where), f"{where}.at"),
        "case": _check_stamp_case(stamp, where),
        "by": _check_by(_need(stamp, "by", where), f"{where}.by"),
        "authored_sha256": sha,
        **({"reference_pack": stamp["reference_pack"]} if "reference_pack" in stamp else {}),
    }


def _check_row(name: str, value: object) -> dict:
    where = _where("skills", name)
    row = _check_keys(value, _ROW_KEYS, where)
    status = _need(row, "status", where)
    if status not in STATUSES:
        raise SkillRegistryError(
            f"{where}.status: unknown status {status!r} (expected one of {', '.join(STATUSES)})"
        )
    plugin = _need(row, "plugin", where)
    if not isinstance(plugin, str) or _PLUGIN_RE.fullmatch(plugin) is None:
        raise SkillRegistryError(
            f"{where}.plugin: {plugin!r} must be plugins/<kebab-case name>, relative to the "
            "skills root"
        )
    if plugin != f"plugins/{name}":
        # Retire and rename delete and move the folder this names, so a row
        # may only name its own skill's folder, never another's.
        raise SkillRegistryError(
            f"{where}.plugin: {plugin!r} must be plugins/{name}, the folder of the skill "
            "the row is for"
        )
    out: dict = {
        "status": status,
        "plugin": plugin,
        "created": _check_stamp(_need(row, "created", where), f"{where}.created"),
        "last_write": _check_last_write(_need(row, "last_write", where), f"{where}.last_write"),
    }
    if status == STATUS_RETIRED:
        out["retired"] = _check_stamp(_need(row, "retired", where), f"{where}.retired")
    elif "retired" in row:
        raise SkillRegistryError(f"{where}.retired: a live skill has no retirement")
    if "renamed_from" in row:
        old_names = row["renamed_from"]
        if not isinstance(old_names, list):
            raise SkillRegistryError(f"{where}.renamed_from: must be a list of skill names")
        seen: list[str] = []
        for index, old in enumerate(old_names):
            _check_name(old, f"{where}.renamed_from[{index}]")
            if old == name:
                raise SkillRegistryError(f"{where}.renamed_from[{index}]: {old!r} is its own name")
            if old in seen:
                raise SkillRegistryError(f"{where}.renamed_from[{index}]: {old!r} is listed twice")
            seen.append(old)
        out["renamed_from"] = seen
    if "renamed" in row:
        renamed = _check_keys(row["renamed"], _RENAME_KEYS, f"{where}.renamed")
        old = _check_name(_need(renamed, "from", f"{where}.renamed"), f"{where}.renamed.from")
        if old not in out.get("renamed_from", []):
            raise SkillRegistryError(f"{where}.renamed.from: {old!r} is not in renamed_from")
        stamp = {key: value for key, value in renamed.items() if key != "from"}
        out["renamed"] = {**_check_stamp(stamp, f"{where}.renamed"), "from": old}
    if "retire_requested" in row:
        if status != STATUS_LIVE:
            raise SkillRegistryError(
                f"{where}.retire_requested: only a live skill can be asked to retire"
            )
        out["retire_requested"] = _check_retire_request(
            row["retire_requested"], f"{where}.retire_requested"
        )
    return out


def _check_veto(index: int, value: object) -> dict:
    where = _where(f"vetoed[{index}]")
    veto = _check_keys(value, _VETO_KEYS, where)
    out: dict = {
        "name": _check_name(_need(veto, "name", where), f"{where}.name"),
        "at": _check_at(_need(veto, "at", where), f"{where}.at"),
    }
    if "statement" in veto:
        statement = veto["statement"]
        out["statement"] = (
            None if statement is None else _check_statement(statement, f"{where}.statement")
        )
    out.update(_check_request_by(veto, where))
    return out


def _normalise(skills: object, vetoed: object) -> tuple[dict[str, dict], list[dict]]:
    """Validate and canonicalise the two collections; raises by name."""
    if skills is None:
        skills = {}
    if not isinstance(skills, Mapping):
        raise SkillRegistryError(_where("skills") + ": must be a mapping of name to row")
    rows: dict[str, dict] = {}
    for name in skills:
        _check_name(name, _where("skills", str(name)))
        rows[name] = _check_row(name, skills[name])
    if vetoed is None:
        vetoed = []
    if not isinstance(vetoed, list):
        raise SkillRegistryError(_where("vetoed") + ": must be a list")
    vetoes: list[dict] = []
    for index, entry in enumerate(vetoed):
        veto = _check_veto(index, entry)
        if veto["name"].casefold() in {v["name"].casefold() for v in vetoes}:
            raise SkillRegistryError(
                _where(f"vetoed[{index}]") + f": {veto['name']!r} is already vetoed"
            )
        vetoes.append(veto)
    return rows, vetoes


class Registry:
    """The registry as data. ``skills`` maps a name to its row and ``vetoed``
    is the list of banned names, both plain dicts and lists.

    Reading is by the methods below. A ``Registry`` from :func:`load` is a
    private copy: changing it changes nothing on disk. The only way to
    change the file is :func:`with_update`, whose callback gets a copy to
    edit; whatever the copy holds afterwards is validated before it is
    written."""

    def __init__(
        self, skills: dict[str, dict] | None = None, vetoed: list[dict] | None = None,
        registrations: dict[str, dict] | None = None
    ) -> None:
        self.skills: dict[str, dict] = skills if skills is not None else {}
        self.vetoed: list[dict] = vetoed if vetoed is not None else []
        self.registrations: dict[str, dict] = registrations or {}

    # -- reads

    def is_owned(self, name: str) -> bool:
        """True only for a LIVE row. A retired skill is not owned."""
        row = self.skills.get(name) if isinstance(name, str) else None
        return row is not None and row.get("status") == STATUS_LIVE

    def is_registered(self, name: str) -> bool:
        return self.registrations.get(name, {}).get("status") == STATUS_LIVE

    def may_edit(self, name: str) -> bool:
        return self.is_owned(name) or self.is_registered(name)

    def editable(self) -> list[str]:
        return sorted(set(self.live()) | {n for n in self.registrations if self.is_registered(n) and not self.veto_of(n)})

    def live(self) -> list[str]:
        return sorted(name for name, row in self.skills.items() if row.get("status") == STATUS_LIVE)

    def vetoed_names(self) -> list[str]:
        return [entry["name"] for entry in self.vetoed]

    def row(self, name: str) -> dict | None:
        """The row for *name*, whatever its status, as a copy; ``None`` when
        there is none."""
        row = (self.skills.get(name) or self.registrations.get(name)) if isinstance(name, str) else None
        return copy.deepcopy(row) if row is not None else None

    # -- helpers for a callback

    def add_veto(
        self, name: str, *, at: str, by: str, grant: str | None = None,
    ) -> bool:
        """Ban *name* for ever, as *by* (``human``, or ``agent`` under the
        user's standing grant *grant*). ``False`` (and no change) when it is
        already banned, compared without regard to case, which is how the
        template check compares names."""
        if name.casefold() in {n.casefold() for n in self.vetoed_names()}:
            return False
        entry: dict = {"name": name, "at": at, "by": by}
        if grant is not None:
            entry["grant"] = grant
        self.vetoed.append(entry)
        return True

    def veto_of(self, name: str) -> dict | None:
        """The veto entry banning *name* (compared without regard to case),
        as a copy; ``None`` when the name is not vetoed."""
        for entry in self.vetoed:
            if entry["name"].casefold() == name.casefold():
                return copy.deepcopy(entry)
        return None

    def copy(self) -> "Registry":
        return Registry(copy.deepcopy(self.skills), copy.deepcopy(self.vetoed), copy.deepcopy(self.registrations))

    # -- validation and shape

    def validated(self) -> "Registry":
        """A normalised copy, or :class:`SkillRegistryError` naming what is wrong."""
        rows, vetoes = _normalise(self.skills, self.vetoed)
        return Registry(rows, vetoes, _check_registrations(self.registrations, rows))

    def to_data(self) -> dict:
        """The file's content as plain data, in a fixed order: skills sorted
        by name, vetoes in the order they were added. Assumes the registry is
        valid; :func:`with_update` validates first."""
        skills: dict[str, dict] = {}
        for name in sorted(self.skills):
            row = self.skills[name]
            skills[name] = {key: copy.deepcopy(row[key]) for key in _ROW_KEYS if key in row}
        return {
            "version": REGISTRY_VERSION,
            "skills": skills,
            "vetoed": copy.deepcopy(self.vetoed),
            **({"registrations": copy.deepcopy(self.registrations)} if self.registrations else {}),
        }

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Registry) and self.to_data() == other.to_data()

    __hash__ = None  # type: ignore[assignment]


def _parse(text: str, where: Path | str) -> Registry:
    try:
        data = YAML(typ="safe").load(text)
    except (YAMLError, ValueError) as exc:
        raise SkillRegistryError(f"unparseable {where}: {exc}") from exc
    top = _check_keys(data, _TOP_KEYS, f"{REGISTRY_FILENAME} (top level)") if data is not None else {}
    version = top.get("version")
    if type(version) is not int or version != REGISTRY_VERSION:
        raise SkillRegistryError(
            f"{REGISTRY_FILENAME}: version must be {REGISTRY_VERSION}, got {version!r}"
        )
    rows, vetoes = _normalise(top.get("skills"), top.get("vetoed"))
    return Registry(rows, vetoes, _check_registrations(top.get("registrations", {}), rows))


def load(home: Path | str) -> Registry:
    """The registry for *home*. A missing file is an empty registry (nothing
    has been written yet). An unreadable or invalid file raises
    :class:`SkillRegistryError`; callers that ask "is this skill owned?"
    should let it stop them rather than guess."""
    path = registry_path(home)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Registry()
    except (OSError, UnicodeDecodeError) as exc:
        raise SkillRegistryError(f"unreadable {path}: {exc}") from exc
    return _parse(text, path)


def render(registry: Registry) -> str:
    """The registry as the file's text: block style, fixed key order."""
    buf = io.StringIO()
    yamlio.rt_yaml(default_flow_style=False).dump(registry.validated().to_data(), buf)
    return buf.getvalue()


# ------------------------------------------------------------------- writing


def _commit_subject(subject: str) -> str:
    if not isinstance(subject, str) or not subject.strip() or "\n" in subject:
        raise SkillRegistryError("with_update: subject must be one non-empty line")
    subject = subject.strip()
    return subject if subject.startswith("self-learn:") else f"self-learn: {subject}"


def with_update(
    home: Path | str,
    fn: Callable[[Registry], Registry | None],
    *,
    subject: str,
    body: str | None = None,
) -> str | None:
    """Change the registry under the ledger lock and commit it once.

    *fn* gets a private copy of the registry as it is NOW (read again inside
    the lock) and edits it in place, or returns a replacement. The result is
    validated; an invalid one raises :class:`SkillRegistryError` and nothing
    is written. Returns the commit's sha, or ``None`` when *fn* left the data
    unchanged (no write, no commit; a missing file stays missing). The
    commit subject is *subject*, with ``self-learn: `` put in front when it
    is not already there; *body*, when given, is the commit body (``skill
    write`` and ``skill retire`` pass their ``By: <actor>`` trailer, so the
    overseer's weekly census of hand steps can tell its own commits from a
    person's)."""
    home = Path(home)
    message = _commit_subject(subject)
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            return _update_locked(home, fn, message, body)
    finally:
        hold.release()


def _update_locked(
    home: Path,
    fn: Callable[[Registry], Registry | None],
    message: str,
    body: str | None = None,
) -> str | None:
    """The locked half of :func:`with_update`. The caller holds the ledger
    lock; this function writes and commits and must only be reached from
    inside it."""
    path = registry_path(home)
    current = load(home)
    working = current.copy()
    result = fn(working)
    if result is not None:
        if not isinstance(result, Registry):
            raise SkillRegistryError("with_update: the callback must return None or a Registry")
        working = result
    working = working.validated()
    if working.to_data() == current.to_data():
        return None
    text = render(working)
    intent = intents.begin(home, "skill-registry", [path], message)
    fsops.atomic_write(path, text, fsync=True)
    intents.complete(intent)
    sha = gitops.stage_and_commit(home, [path], message, body)
    if sha is None:  # pragma: no cover -- the data changed, so the file did
        raise SkillRegistryError("with_update: internal -- the commit produced nothing")
    intents.finish(intent)
    return sha


# --------------------------------------------------------------- authored hash


def _without_one_pair(text: str, begin: str, end: str) -> str:
    """*text* with the section from *begin* through *end* taken out, when the
    markers are exactly one intact pair, in order. Otherwise *text* as it is,
    so a damaged section counts as authored and can never match a hash taken
    from a healthy file."""
    if text.count(begin) == 1 and text.count(end) == 1:
        begin_at = text.index(begin)
        end_at = text.index(end)
        if begin_at < end_at:
            return text[:begin_at] + text[end_at + len(end) :]
    return text


def _outside_managed(text: str) -> str:
    """*text* with both compiler-owned sections taken out: the managed
    section and the pointer block, each when it is exactly one intact pair of
    markers, in order (see :func:`_without_one_pair`)."""
    text = _without_one_pair(text, BEGIN_MARKER, END_MARKER)
    text = _without_one_pair(text, POINTER_BEGIN_MARKER, POINTER_END_MARKER)
    # Trailing whitespace is not authored: the compiler puts one blank line
    # before each section it adds, and a draft hashed before the sections
    # existed must hash the same as the deployed file after they do.
    return text.rstrip()


def _reference_key(key: object) -> str:
    if not isinstance(key, str) or not key:
        raise SkillRegistryError(f"authored_sha256: file key {key!r} must be a non-empty string")
    normal = posixpath.normpath(key)
    if (
        normal != key
        or key.startswith("/")
        or "\\" in key
        or key == ".."
        or key.startswith("../")
        or key == SKILL_ENTRY_FILE
    ):
        raise SkillRegistryError(
            f"authored_sha256: file key {key!r} must be a clean relative path under the skill "
            f"directory and not {SKILL_ENTRY_FILE}"
        )
    return key


def authored_sha256(skill_md_text: str, reference_files: Mapping[str, str] | None = None) -> str:
    """The sha256 (hex) of everything the compilers do not own: SKILL.md
    with its managed section, its pointer block and trailing whitespace taken
    out, and every reference file in full except the shelf
    ``references/LEARNINGS.md``, in path order. *reference_files* maps a path
    relative to the skill's directory (``references/x.md``) to its text,
    the same keys ``skill_scaffold.check_skill`` uses, without ``SKILL.md``.

    Every part is length-framed, so moving text from one file into another,
    or renaming a file, changes the hash."""
    if not isinstance(skill_md_text, str):
        raise SkillRegistryError("authored_sha256: SKILL.md must be text")
    parts: list[tuple[str, str]] = [(SKILL_ENTRY_FILE, _outside_managed(skill_md_text))]
    files = reference_files or {}
    for key in sorted(_reference_key(k) for k in files):
        if key == _SHELF_KEY:
            continue  # the compilers' shelf: lessons moving in must not count
        content = files[key]
        if not isinstance(content, str):
            raise SkillRegistryError(f"authored_sha256: {key} must be text")
        parts.append((key, content))
    blob = bytearray(b"self-learn authored v1\n")
    for label, content in parts:
        label_bytes = label.encode("utf-8")
        content_bytes = content.encode("utf-8")
        blob += f"{len(label_bytes)}:".encode("ascii") + label_bytes
        blob += f"{len(content_bytes)}:".encode("ascii") + content_bytes + b"\n"
    return sha256_hex(bytes(blob))


def _check_registrations(value: object, owned: dict) -> dict[str, dict]:
    if not isinstance(value, dict):
        raise SkillRegistryError("registrations must be a mapping")
    out = copy.deepcopy(value)
    for name, row in out.items():
        _check_name(name, "registrations")
        _check_keys(row, ("status", "plugin", "registered", "withdrawn", "last_write"), name)
        if name in owned and row.get("status") != "withdrawn":
            raise SkillRegistryError(f"{name}: cannot be both owned and registered")
        if row.get("status") not in (STATUS_LIVE, "withdrawn"):
            raise SkillRegistryError(f"{name}: registration status must be live or withdrawn")
        if row.get("plugin") != f"plugins/{name}":
            raise SkillRegistryError(f"{name}: registration plugin must be plugins/{name}")
        stamp = _check_keys(row.get("registered"),
            ("at", "by", "note", "path", "original", "backup", "checks", "authored_sha256"), name)
        _check_at(_need(stamp, "at", name), name)
        if stamp.get("by") not in REQUEST_BY_VALUES:
            raise SkillRegistryError(f"{name}: registration by must be human or agent")
        for key in ("note", "path", "original"):
            if not isinstance(stamp.get(key), str) or not stamp[key].strip():
                raise SkillRegistryError(f"{name}: registration {key} must be nonempty text")
        if not Path(stamp["path"]).is_absolute() or not Path(stamp["original"]).is_absolute():
            raise SkillRegistryError(f"{name}: registration paths must be absolute")
        if not isinstance(stamp.get("checks"), list) or not stamp["checks"] or not all(isinstance(c, str) for c in stamp["checks"]):
            raise SkillRegistryError(f"{name}: registration checks must be a nonempty list")
        if not isinstance(stamp.get("authored_sha256"), str) or not _SHA256_RE.fullmatch(stamp["authored_sha256"]):
            raise SkillRegistryError(f"{name}: registration hash must be sha256")
        if "last_write" in row:
            row["last_write"] = _check_last_write(row["last_write"], name)
        if row["status"] == "withdrawn":
            stamp = _check_keys(row.get("withdrawn"), ("at", "by", "note"), name)
            _check_at(_need(stamp, "at", name), name)
            if stamp.get("by") not in REQUEST_BY_VALUES or not isinstance(stamp.get("note"), str) or not stamp["note"].strip():
                raise SkillRegistryError(f"{name}: withdrawal needs by and note")
    return out
