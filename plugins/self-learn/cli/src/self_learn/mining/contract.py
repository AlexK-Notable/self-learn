"""The session miner's output contract (U4, spec 02-schema.md "Session miner
output (miner-output/1)").

Three documents, one module, no I/O beyond :func:`load_run`:

- the **model output** (``miner-output-model/1``) -- what the model writes as
  its whole final message: small, line numbers and quotes only, nothing code
  can fill in itself;
- the **checked output** (``miner-output/1``) -- what code makes of it after
  the engine's checks: every pointer a full transcript ref (``refs.Ref``),
  every quote with a verdict, every dropped unit listed with its reason;
- the **run record** (``miner-shadow-run/1``) -- one per shadow run.

The validators are hand-written (the CLI carries no ``jsonschema``
dependency). Each returns a list of messages, empty when the document is
valid, and every message starts with the path of the offending field
(``lessons[0].evidence[1].quote: longer than 400``). A message never echoes a
value of the document: a model's text is not safe to print, and a key name
the model invented is named only when it is a plain identifier the secret
scan leaves unchanged (a token-shaped key reads ``unknown key (name
withheld)``). Every pattern is matched in full, so a trailing newline is
refused.
:func:`model_output_json_schema` builds, from the same constants, the JSON
Schema document the model's instructions show; it is not used to validate.

Enums come from their owners and are never retyped here: ``records.TYPES``,
``records.KINDS``, ``records.GENERALITIES``, ``refs.ROLES``, ``refs.VERDICTS``.

Two helpers define what a *typed turn* is, once, so the engine's spine and
the comparison harness cannot drift: :func:`has_typed_turn_marker`,
:func:`typed_turn_lines`, :func:`turn_of`.
"""

from __future__ import annotations

import bisect
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from .. import provenance, records, refs
from ..scan import redact

__all__ = [
    "BASES",
    "CHECKED_CONTRACT",
    "COST_TEXT_MAX",
    "Checked",
    "ContractError",
    "DROP_DETAIL_MAX",
    "DROP_REASONS",
    "EVIDENCE_VERDICTS",
    "HOW_MAX",
    "LESSON_ID_PATTERN",
    "MAX_EVIDENCE",
    "MAX_LESSONS",
    "MAX_RULE_CHECKS",
    "MAX_SIGHTINGS",
    "MAX_SIGHTING_EVIDENCE",
    "MAX_STEPS",
    "MIN_STEPS",
    "MODEL_CONTRACT",
    "MODES",
    "NOT_RUN_REASONS",
    "OUTCOMES",
    "OUT_STATUSES",
    "QUOTE_MAX",
    "RECORD_ID_PATTERN",
    "RUN_CONTRACT",
    "RUN_COUNT_KEYS",
    "RUN_LANDED_KEYS",
    "RUN_OPTIONAL_KEYS",
    "RUN_STATUSES",
    "RUN_WAITING_KEYS",
    "SESSION_ERRORS",
    "SESSION_ROW_OPTIONAL_KEYS",
    "UUID_STORE_STATES",
    "Run",
    "SEARCH_MODES",
    "SCOPE_PATTERN",
    "SESSION_STATUSES",
    "SHAPES",
    "SKIP_REASONS",
    "STEP_WHAT_MAX",
    "SUBAGENT_CAUSES",
    "SUBAGENT_PATTERN",
    "TEXT_MAX",
    "WHY_DURABLE_MAX",
    "has_typed_turn_marker",
    "load_run",
    "model_output_json_schema",
    "turn_of",
    "typed_turn_lines", "typed_turns", "refusal_words", "clicked_labels",
    "validate_checked_output",
    "validate_model_output",
    "validate_model_task",
    "validate_run",
    "MAX_TASKS",
    "TASK_TITLE_MAX",
    "TASK_LEFT_MAX",
]

MODEL_CONTRACT = "miner-output-model/1"
CHECKED_CONTRACT = "miner-output/1"
RUN_CONTRACT = "miner-shadow-run/1"

#: The rubric's four lesson shapes.
SHAPES: tuple[str, ...] = ("correction", "verified-gotcha", "standing-preference", "repeated-friction")
#: Which party failed when a subagent was involved.
SUBAGENT_CAUSES: tuple[str, ...] = ("bad-brief", "left-brief", "unchecked-report")
#: A rule check's three outcomes (the ledger's ``fire`` vocabulary).
OUTCOMES: tuple[str, ...] = ("suspected-compliance", "suspected-violation", "cannot-tell")
#: Why the engine's checks removed a unit; closed. Each is defined by one step
#: of the spec's checks on everything the model returns.
DROP_REASONS: tuple[str, ...] = (
    "over-count",
    "line-unresolved",
    "out-of-range",
    "quote-stitched",
    "quote-not-found",
    "already-judged",
    "duplicate",
    "no-evidence",
    "no-user-evidence",
    "verification-unchecked",
    "incident-cost-unresolved",
    "steps-unresolved",
    "multi-line-loaded-text",
    "redaction-overflow",
    "unknown-record",
    "not-flagged",
    "bad-output",
)
#: A quote's verdict once it is kept: the four ``refs.check_quote`` outcomes
#: that keep a ref (``stitched``, ``other_session`` and ``not_found`` drop it).
EVIDENCE_VERDICTS: tuple[str, ...] = tuple(
    v for v in refs.VERDICTS if v not in ("stitched", "other_session", "not_found")
)
MODES: tuple[str, ...] = ("testset", "night")
OUT_STATUSES: tuple[str, ...] = ("ok", "bad-output", "failed")
SEARCH_MODES: tuple[str, ...] = ("hybrid", "lexical-only")
#: How a flag matched a stretch.
BASES: tuple[str, ...] = ("lexical", "lexical+meaning")
RUN_STATUSES: tuple[str, ...] = ("ok", "stopped-ceiling", "failed", "dry-run", "activated")
SESSION_STATUSES: tuple[str, ...] = ("called", "skipped", "not-run")
#: Why a session was skipped (the run record's ``skipped`` reasons) ...
SKIP_REASONS: tuple[str, ...] = ("no-marker", "no-typed-turns", "nothing-new", "halted")
#: ... and why one was planned but not run.
NOT_RUN_REASONS: tuple[str, ...] = ("spend-ceiling", "pending-gate")

# Count and length limits (the spec's section on the model output).
MAX_LESSONS = 10
MAX_SIGHTINGS = 20
MAX_RULE_CHECKS = 8
MAX_EVIDENCE = 4
MAX_SIGHTING_EVIDENCE = 3
MIN_STEPS = 2
MAX_STEPS = 6
QUOTE_MAX = 400
TEXT_MAX = 1000
STEP_WHAT_MAX = 300
HOW_MAX = 300
COST_TEXT_MAX = 300
WHY_DURABLE_MAX = 300
DROP_DETAIL_MAX = 200
#: Unfinished work a session left (S-155, 2026-11-12): an optional ``tasks``
#: list beside the three lesson lists. It is checked on its own (a bad task is
#: dropped, never the session's lessons) and never enters the checked
#: document: ``mining.tasks`` keeps what survives in the cache.
MAX_TASKS = 3
TASK_TITLE_MAX = 120
TASK_LEFT_MAX = 400

#: The ledger's own record-id rule, reused (``records.RECORD_ID_RE``).
RECORD_ID_PATTERN = records.RECORD_ID_RE.pattern
SUBAGENT_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
LESSON_ID_PATTERN = r"^L(10|[1-9])$"
SCOPE_PATTERN = r"^(user|project|skill:.+)$"

_SUBAGENT_RE = re.compile(SUBAGENT_PATTERN)
_LESSON_ID_RE = re.compile(LESSON_ID_PATTERN)
_RECORD_ID_RE = records.RECORD_ID_RE
#: A drop's ``item`` is a path into the model output: ``output``, ``L2``,
#: ``L2.evidence[1]``, ``sightings[3].evidence[0]``, ``rule_checks[0]``.
_DROP_ITEM_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[\d+\])?(\.[A-Za-z_][A-Za-z0-9_]*(\[\d+\])?)*$")
_PLAIN_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")
_SCOPE_RE = re.compile(SCOPE_PATTERN)

Run = dict[str, Any]
Checked = dict[str, Any]


class ContractError(ValueError):
    """A run folder (or one of its files) that fails its contract. ``errors``
    holds every message, each naming the file and the path inside it."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors[:5]))


# --------------------------------------------------------- validator helpers


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _idx(path: str, i: int) -> str:
    return f"{path}[{i}]"


class _V:
    """Collects messages; every check returns whether the value was usable."""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def err(self, path: str, msg: str) -> None:
        self.errors.append(f"{path or '$'}: {msg}")

    def obj(
        self,
        path: str,
        v: object,
        required: Sequence[str],
        optional: Sequence[str] = (),
    ) -> dict[str, Any] | None:
        if not isinstance(v, dict):
            self.err(path, "not an object")
            return None
        for k in required:
            if k not in v:
                self.err(_join(path, k), "missing")
        known = set(required) | set(optional)
        unknown = [k for k in v if k not in known]
        for k in sorted(unknown, key=str):
            # name a key only when it is a plain identifier the secret scan leaves
            # alone: an invented key can be a token
            if isinstance(k, str) and _PLAIN_KEY_RE.fullmatch(k) and redact(k)[0] == k:
                self.err(_join(path, k), "unknown key")
            else:
                self.err(path, "unknown key (name withheld)")
        return v

    def string(self, path: str, v: object, lo: int, hi: int, *, nullable: bool = False) -> bool:
        if v is None and nullable:
            return True
        if not isinstance(v, str):
            self.err(path, "not a string" if not nullable else "not a string or null")
            return False
        if len(v) > hi:
            self.err(path, f"longer than {hi}")
            return False
        if len(v) < lo:
            self.err(path, f"shorter than {lo}")
            return False
        return True

    def integer(
        self, path: str, v: object, *, lo: int | None = None, nullable: bool = False
    ) -> bool:
        if v is None and nullable:
            return True
        if not _is_int(v):
            self.err(path, "not an integer" if not nullable else "not an integer or null")
            return False
        assert isinstance(v, int)
        if lo is not None and v < lo:
            self.err(path, f"less than {lo}")
            return False
        return True

    def number(self, path: str, v: object, *, nullable: bool = False) -> bool:
        if v is None and nullable:
            return True
        if not _is_number(v):
            self.err(path, "not a number" if not nullable else "not a number or null")
            return False
        assert isinstance(v, (int, float))
        if v < 0:
            self.err(path, "negative")
            return False
        return True

    def boolean(self, path: str, v: object) -> bool:
        if not isinstance(v, bool):
            self.err(path, "not a boolean")
            return False
        return True

    def enum(self, path: str, v: object, allowed: Sequence[str], *, nullable: bool = False) -> bool:
        if v is None and nullable:
            return True
        if not isinstance(v, str) or v not in allowed:
            self.err(path, "not one of the allowed values")
            return False
        return True

    def matches(self, path: str, v: object, rx: re.Pattern[str]) -> bool:
        if not isinstance(v, str) or not rx.fullmatch(v):
            self.err(path, "does not match the required pattern")
            return False
        return True

    def array(self, path: str, v: object, lo: int, hi: int | None) -> list[Any] | None:
        if not isinstance(v, list):
            self.err(path, "not an array")
            return None
        if hi is not None and len(v) > hi:
            self.err(path, f"more than {hi} items")
        if len(v) < lo:
            self.err(path, f"fewer than {lo} items")
        return v

    def const(self, path: str, v: object, expected: str) -> bool:
        if v != expected:
            self.err(path, f"must be {expected!r}")
            return False
        return True

    def iso(self, path: str, v: object, *, nullable: bool = False) -> bool:
        if v is None and nullable:
            return True
        if not isinstance(v, str):
            self.err(path, "not a string" if not nullable else "not a string or null")
            return False
        try:
            datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            self.err(path, "not an ISO-8601 timestamp")
            return False
        return True

    def counter(self, path: str, v: object, keys: Sequence[str]) -> bool:
        """``{reason: int >= 0}`` with every key in the closed set."""
        if not isinstance(v, dict):
            self.err(path, "not an object")
            return False
        ok = True
        for k, n in v.items():
            if not isinstance(k, str) or k not in keys:
                self.err(path, "key not in the closed set")
                ok = False
            elif not self.integer(_join(path, k), n, lo=0):
                ok = False
        return ok


def _scope_ok(scope: object) -> bool:
    """The ledger's own rule (``records._validate_scope``), not a copy, and the
    schema's pattern matched in full (so ``skill:`` plus a newline is refused by
    both)."""
    if not isinstance(scope, str) or not _SCOPE_RE.fullmatch(scope):
        return False
    try:
        records._validate_scope(scope)  # pyright: ignore[reportPrivateUsage]
    except records.ValidationError:
        return False
    return True


# ------------------------------------------------------------ model output


def _point(v: _V, path: str, d: object, extra: Sequence[str] = ()) -> dict[str, Any] | None:
    """A model-output pointer: ``line`` plus an optional ``subagent``, plus
    the ``extra`` keys the caller checks itself."""
    o = v.obj(path, d, ("line", *extra), ("subagent",))
    if o is None:
        return None
    v.integer(_join(path, "line"), o.get("line"), lo=1)
    if "subagent" in o:
        v.matches(_join(path, "subagent"), o["subagent"], _SUBAGENT_RE)
    return o


def _quoted_point(v: _V, path: str, d: object, extra: Sequence[str] = ()) -> dict[str, Any] | None:
    o = _point(v, path, d, ("quote", *extra))
    if o is not None:
        v.string(_join(path, "quote"), o.get("quote"), 1, QUOTE_MAX)
    return o


def _model_lesson(v: _V, path: str, d: object) -> str | None:
    keys = (
        "id", "shape", "scope", "type", "kind", "trigger", "instruction", "fact", "context",
        "evidence", "steps", "verification", "incident_cost", "generality", "why_durable",
        "subagent_cause",
    )
    o = v.obj(path, d, keys)
    if o is None:
        return None
    lid = o.get("id")
    id_ok = v.matches(_join(path, "id"), lid, _LESSON_ID_RE)
    v.enum(_join(path, "shape"), o.get("shape"), SHAPES)
    if not _scope_ok(o.get("scope")):
        v.err(_join(path, "scope"), "not user, project or skill:<name>")
    type_ok = v.enum(_join(path, "type"), o.get("type"), sorted(records.TYPES))
    if type_ok:
        if o["type"] == "behavior":
            v.enum(_join(path, "kind"), o.get("kind"), sorted(records.KINDS))
            v.string(_join(path, "trigger"), o.get("trigger"), 1, TEXT_MAX)
            v.string(_join(path, "instruction"), o.get("instruction"), 1, TEXT_MAX)
            v.string(_join(path, "context"), o.get("context"), 1, TEXT_MAX, nullable=True)
            if o.get("fact") is not None:
                v.err(_join(path, "fact"), "must be null for a behavior lesson")
        else:
            if o.get("kind") is not None:
                v.err(_join(path, "kind"), "must be null for a knowledge lesson")
            v.string(_join(path, "fact"), o.get("fact"), 1, TEXT_MAX)
            v.string(_join(path, "context"), o.get("context"), 1, TEXT_MAX, nullable=True)
            for k in ("trigger", "instruction"):
                if o.get(k) is not None:
                    v.err(_join(path, k), "must be null for a knowledge lesson")
    if not type_ok:
        v.enum(_join(path, "kind"), o.get("kind"), sorted(records.KINDS), nullable=True)
    ev = v.array(_join(path, "evidence"), o.get("evidence"), 1, MAX_EVIDENCE)
    for i, e in enumerate(ev or []):
        _quoted_point(v, _idx(_join(path, "evidence"), i), e)
    steps = o.get("steps")
    if isinstance(steps, list):
        if len(steps) != 0 and not MIN_STEPS <= len(steps) <= MAX_STEPS:
            v.err(_join(path, "steps"), f"must hold 0 or {MIN_STEPS}..{MAX_STEPS} items")
    else:
        v.err(_join(path, "steps"), "not an array")
        steps = []
    for i, s in enumerate(steps):
        sp = _idx(_join(path, "steps"), i)
        so = _point(v, sp, s, ("what",))
        if so is not None:
            v.string(_join(sp, "what"), so.get("what"), 1, STEP_WHAT_MAX)
    ver = o.get("verification")
    if ver is not None:
        vo = _quoted_point(v, _join(path, "verification"), ver, ("how",))
        if vo is not None:
            v.string(_join(path, "verification.how"), vo.get("how"), 1, HOW_MAX)
    cost = o.get("incident_cost")
    if cost is not None:
        co = _point(v, _join(path, "incident_cost"), cost, ("text",))
        if co is not None:
            v.string(_join(path, "incident_cost.text"), co.get("text"), 1, COST_TEXT_MAX)
    v.enum(_join(path, "generality"), o.get("generality"), sorted(records.GENERALITIES))
    v.string(_join(path, "why_durable"), o.get("why_durable"), 1, WHY_DURABLE_MAX)
    v.enum(_join(path, "subagent_cause"), o.get("subagent_cause"), SUBAGENT_CAUSES, nullable=True)
    return lid if id_ok and isinstance(lid, str) else None


def validate_model_output(obj: object) -> list[str]:
    """Messages for every rule ``obj`` breaks; empty means valid."""
    v = _V()
    o = v.obj("", obj, ("contract", "lessons", "sightings", "rule_checks"))
    if o is None:
        return v.errors
    v.const("contract", o.get("contract"), MODEL_CONTRACT)
    seen: set[str] = set()
    lessons = v.array("lessons", o.get("lessons"), 0, MAX_LESSONS)
    for i, lesson in enumerate(lessons or []):
        lid = _model_lesson(v, _idx("lessons", i), lesson)
        if lid is not None:
            if lid in seen:
                v.err(_join(_idx("lessons", i), "id"), "duplicate id")
            seen.add(lid)
    sightings = v.array("sightings", o.get("sightings"), 0, MAX_SIGHTINGS)
    for i, s in enumerate(sightings or []):
        sp = _idx("sightings", i)
        so = v.obj(sp, s, ("record", "evidence"))
        if so is None:
            continue
        v.matches(_join(sp, "record"), so.get("record"), _RECORD_ID_RE)
        ev = v.array(_join(sp, "evidence"), so.get("evidence"), 1, MAX_SIGHTING_EVIDENCE)
        for j, e in enumerate(ev or []):
            _quoted_point(v, _idx(_join(sp, "evidence"), j), e)
    checks = v.array("rule_checks", o.get("rule_checks"), 0, MAX_RULE_CHECKS)
    for i, c in enumerate(checks or []):
        cp = _idx("rule_checks", i)
        co = v.obj(cp, c, ("record", "outcome", "situation", "action"))
        if co is None:
            continue
        v.matches(_join(cp, "record"), co.get("record"), _RECORD_ID_RE)
        v.enum(_join(cp, "outcome"), co.get("outcome"), OUTCOMES)
        _point(v, _join(cp, "situation"), co.get("situation"))
        if co.get("action") is not None:
            _point(v, _join(cp, "action"), co.get("action"))
    return v.errors


def validate_model_task(obj: object, path: str = "task") -> list[str]:
    """Messages for one item of the model output's optional ``tasks`` list
    (S-155); empty means valid. A task points at one line of the main
    session file (never a subagent's) with a verbatim quote."""
    v = _V()
    o = v.obj(path, obj, ("title", "left_undone", "evidence"))
    if o is None:
        return v.errors
    v.string(_join(path, "title"), o.get("title"), 8, TASK_TITLE_MAX)
    v.string(_join(path, "left_undone"), o.get("left_undone"), 20, TASK_LEFT_MAX)
    ev = v.obj(_join(path, "evidence"), o.get("evidence"), ("line", "quote"))
    if ev is not None:
        v.integer(_join(path, "evidence.line"), ev.get("line"), lo=1)
        v.string(_join(path, "evidence.quote"), ev.get("quote"), 1, QUOTE_MAX)
    return v.errors


# ------------------------------------------------------------ checked output


def _ref_dict(v: _V, path: str, d: object) -> None:
    o = v.obj(
        path,
        d,
        ("session", "project_dir", "line", "uuid", "entry_ts", "cwd", "role"),
        ("subagent_file",),
    )
    if o is None:
        return
    v.string(_join(path, "session"), o.get("session"), 1, 10_000)
    v.string(_join(path, "project_dir"), o.get("project_dir"), 1, 10_000)
    v.integer(_join(path, "line"), o.get("line"), lo=1)
    for k in ("uuid", "entry_ts", "cwd"):
        v.string(_join(path, k), o.get(k), 0, 100_000, nullable=True)
    v.enum(_join(path, "role"), o.get("role"), refs.ROLES)
    if "subagent_file" in o:
        v.string(_join(path, "subagent_file"), o["subagent_file"], 1, 10_000)


def _pointer(v: _V, path: str, d: object, extra: Sequence[str] = ()) -> dict[str, Any] | None:
    o = v.obj(path, d, ("ref", "turn", *extra))
    if o is None:
        return None
    _ref_dict(v, _join(path, "ref"), o.get("ref"))
    v.integer(_join(path, "turn"), o.get("turn"), lo=0, nullable=True)
    return o


def _evidence(v: _V, path: str, d: object, extra: Sequence[str] = ()) -> dict[str, Any] | None:
    o = _pointer(v, path, d, ("quote", "verdict", "corrected_from", *extra))
    if o is None:
        return None
    v.string(_join(path, "quote"), o.get("quote"), 1, QUOTE_MAX)
    v.enum(_join(path, "verdict"), o.get("verdict"), EVIDENCE_VERDICTS)
    v.integer(_join(path, "corrected_from"), o.get("corrected_from"), lo=1, nullable=True)
    return o


def validate_checked_tasks(tasks: object) -> list[str]:
    v = _V()
    for i, task in enumerate(v.array("tasks", tasks, 0, MAX_TASKS) or []):
        path = _idx("tasks", i)
        obj = v.obj(path, task, ("title", "left_undone", "evidence"))
        if obj is not None:
            v.string(_join(path, "title"), obj.get("title"), 1, TASK_TITLE_MAX)
            v.string(_join(path, "left_undone"), obj.get("left_undone"), 1, TASK_LEFT_MAX)
            _evidence(v, _join(path, "evidence"), obj.get("evidence"))
    return v.errors


def _checked_lesson(v: _V, path: str, d: object) -> str | None:
    if not isinstance(d, dict):
        v.err(path, "not an object")
        return None
    # The key set and the text fields follow the model-output rules exactly:
    # validate them through the same function on a copy whose pointer fields
    # are valid stand-ins, then check the pointer fields in their checked
    # shape. A key that is absent stays absent in the copy, so it is reported
    # once, as missing.
    stand_in = dict(d)
    for key, value in (
        ("evidence", [{"line": 1, "quote": "x"}]),
        ("steps", []),
        ("verification", None),
        ("incident_cost", None),
    ):
        if key in stand_in:
            stand_in[key] = value
    scratch = _V()
    lid = _model_lesson(scratch, path, stand_in)
    v.errors.extend(scratch.errors)
    if "evidence" in d:
        ev = v.array(_join(path, "evidence"), d["evidence"], 1, MAX_EVIDENCE)
        for i, e in enumerate(ev or []):
            _evidence(v, _idx(_join(path, "evidence"), i), e)
    if "steps" in d:
        steps = d["steps"]
        if isinstance(steps, list):
            if len(steps) != 0 and not MIN_STEPS <= len(steps) <= MAX_STEPS:
                v.err(_join(path, "steps"), f"must hold 0 or {MIN_STEPS}..{MAX_STEPS} items")
        else:
            v.err(_join(path, "steps"), "not an array")
            steps = []
        for i, s in enumerate(steps):
            sp = _idx(_join(path, "steps"), i)
            so = _pointer(v, sp, s, ("what",))
            if so is not None:
                v.string(_join(sp, "what"), so.get("what"), 1, STEP_WHAT_MAX)
    if d.get("verification") is not None:
        vp = _join(path, "verification")
        vo = _evidence(v, vp, d["verification"], ("how",))
        if vo is not None:
            v.string(_join(vp, "how"), vo.get("how"), 1, HOW_MAX)
    if d.get("incident_cost") is not None:
        cp = _join(path, "incident_cost")
        co = _pointer(v, cp, d["incident_cost"], ("text",))
        if co is not None:
            v.string(_join(cp, "text"), co.get("text"), 1, COST_TEXT_MAX)
    return lid


def validate_checked_output(obj: object) -> list[str]:
    """Messages for every rule ``obj`` breaks; empty means valid."""
    v = _V()
    o = v.obj(
        "",
        obj,
        (
            "contract", "run_id", "mode", "model", "method_version", "session", "status",
            "lessons", "sightings", "rule_checks", "drops", "redactions",
        ),
    )
    if o is None:
        return v.errors
    v.const("contract", o.get("contract"), CHECKED_CONTRACT)
    v.string("run_id", o.get("run_id"), 1, 200)
    v.enum("mode", o.get("mode"), MODES)
    v.string("model", o.get("model"), 1, 200)
    v.string("method_version", o.get("method_version"), 1, 200)
    status_ok = v.enum("status", o.get("status"), OUT_STATUSES)
    v.integer("redactions", o.get("redactions"), lo=0)

    s = v.obj(
        "session",
        o.get("session"),
        (
            "id", "project_dir", "file", "judged", "typed_turns", "spine_tokens_est",
            "over_budget", "search_mode", "flags",
        ),
    )
    if s is not None:
        v.string("session.id", s.get("id"), 1, 200)
        v.string("session.project_dir", s.get("project_dir"), 1, 10_000)
        v.string("session.file", s.get("file"), 1, 10_000)
        j = v.obj("session.judged", s.get("judged"), ("first_line", "last_line", "first_turn", "last_turn"))
        if j is not None:
            a = v.integer("session.judged.first_line", j.get("first_line"), lo=1)
            b = v.integer("session.judged.last_line", j.get("last_line"), lo=1)
            if a and b and j["last_line"] < j["first_line"]:
                v.err("session.judged.last_line", "before first_line")
            v.integer("session.judged.first_turn", j.get("first_turn"), lo=0, nullable=True)
            v.integer("session.judged.last_turn", j.get("last_turn"), lo=0, nullable=True)
        v.integer("session.typed_turns", s.get("typed_turns"), lo=0)
        v.integer("session.spine_tokens_est", s.get("spine_tokens_est"), lo=0)
        v.boolean("session.over_budget", s.get("over_budget"))
        v.enum("session.search_mode", s.get("search_mode"), SEARCH_MODES)
        flags = v.array("session.flags", s.get("flags"), 0, None)
        for i, f in enumerate(flags or []):
            fp = _idx("session.flags", i)
            fo = v.obj(fp, f, ("record", "turn", "basis"))
            if fo is not None:
                v.matches(_join(fp, "record"), fo.get("record"), _RECORD_ID_RE)
                v.integer(_join(fp, "turn"), fo.get("turn"), lo=0)
                v.enum(_join(fp, "basis"), fo.get("basis"), BASES)

    seen: set[str] = set()
    lessons = v.array("lessons", o.get("lessons"), 0, MAX_LESSONS)
    for i, lesson in enumerate(lessons or []):
        lid = _checked_lesson(v, _idx("lessons", i), lesson)
        if lid is not None:
            if lid in seen:
                v.err(_join(_idx("lessons", i), "id"), "duplicate id")
            seen.add(lid)
    sightings = v.array("sightings", o.get("sightings"), 0, MAX_SIGHTINGS)
    for i, sg in enumerate(sightings or []):
        sp = _idx("sightings", i)
        so = v.obj(sp, sg, ("record", "evidence"))
        if so is None:
            continue
        v.matches(_join(sp, "record"), so.get("record"), _RECORD_ID_RE)
        ev = v.array(_join(sp, "evidence"), so.get("evidence"), 1, MAX_SIGHTING_EVIDENCE)
        for j2, e in enumerate(ev or []):
            _evidence(v, _idx(_join(sp, "evidence"), j2), e)
    checks = v.array("rule_checks", o.get("rule_checks"), 0, MAX_RULE_CHECKS)
    for i, c in enumerate(checks or []):
        cp = _idx("rule_checks", i)
        co = v.obj(cp, c, ("record", "outcome", "situation", "action"))
        if co is None:
            continue
        v.matches(_join(cp, "record"), co.get("record"), _RECORD_ID_RE)
        v.enum(_join(cp, "outcome"), co.get("outcome"), OUTCOMES)
        _pointer(v, _join(cp, "situation"), co.get("situation"))
        if co.get("action") is not None:
            _pointer(v, _join(cp, "action"), co["action"])
    drops = v.array("drops", o.get("drops"), 0, None)
    for i, dr in enumerate(drops or []):
        dp = _idx("drops", i)
        do = v.obj(dp, dr, ("item", "reason", "detail"))
        if do is None:
            continue
        if v.string(_join(dp, "item"), do.get("item"), 1, 80):
            v.matches(_join(dp, "item"), do["item"], _DROP_ITEM_RE)
        v.enum(_join(dp, "reason"), do.get("reason"), DROP_REASONS)
        v.string(_join(dp, "detail"), do.get("detail"), 0, DROP_DETAIL_MAX)
    if status_ok and o["status"] != "ok":
        for k in ("lessons", "sightings", "rule_checks"):
            if isinstance(o.get(k), list) and o[k]:
                v.err(k, "must be empty unless the status is ok")
    return v.errors


# --------------------------------------------------------------- run record

#: Keys the session engine adds to a run record (R2, 2026-10-19), each
#: optional: ``preview`` (true for a ``mine run --preview``), ``counts``
#: (:data:`RUN_COUNT_KEYS`, plus ``flag_modes``: sessions by flag mode),
#: ``judged_uuids`` (the judged-uuid store as the run found and left it),
#: ``landed`` and ``waiting`` (a night run's landing).
RUN_OPTIONAL_KEYS: tuple[str, ...] = ("preview", "counts", "judged_uuids", "landed", "waiting")
RUN_COUNT_KEYS: tuple[str, ...] = (
    "quote_redacted", "cut_to_limit", "prose_before_json", "checker_errors", "call_failures", "bad_output", "deferred",
)
#: What a night run's landing did (``landed``), apart from what the checks
#: kept (``totals``): records landed, folds, recurrence-suspects and fires
#: spooled, whichever run's waiting answer they came from.
RUN_LANDED_KEYS: tuple[str, ...] = ("lessons", "folded", "recurrences", "fires")
#: The waiting answers (``waiting``, fix round 4): those found from earlier
#: runs; items landed from earlier runs' answers and from this run's; items
#: still waiting after the landing; the stuck items (a write that failed on
#: ``mining.waiting.STUCK_AFTER`` runs or more); and whether the landing
#: ran (the ledger lock was taken), and the waiting-answer files that do not
#: read (``unreadable``, by name: their output waits on a manual repair).
#: Items, never sessions, except ``found`` and ``unreadable``.
RUN_WAITING_KEYS: tuple[str, ...] = (
    "found", "landed_earlier", "landed_this_run", "still_waiting", "stuck", "drained", "unreadable",
)
#: The kinds of a waiting item (``mining.waiting.ITEM_KINDS``).
WAITING_ITEM_KINDS: tuple[str, ...] = ("lessons", "sightings", "rule_checks")
#: A stuck item's write failed on this many runs or more (``mining.waiting``).
STUCK_AFTER = 3
#: The judged-uuid store's states (``mining.uuids``): read as it was; given
#: up on a lock; damaged and moved aside; damaged and left (a preview never
#: moves it).
UUID_STORE_STATES: tuple[str, ...] = ("ok", "locked", "rebuilt", "damaged")
#: Keys the session engine adds to a session row, each optional.
SESSION_ROW_OPTIONAL_KEYS: tuple[str, ...] = (
    "flag_mode", "flag_note", "flags", "spine_tokens_est", "over_budget", "quote_redacted",
    "cut_to_limit", "error", "saved", "source_session",
)
#: Why a called session failed (``error``): its call, or the checker.
SESSION_ERRORS: tuple[str, ...] = ("call", "checker-error")


def _run_extras(v: _V, o: dict[str, Any]) -> None:
    if "preview" in o:
        v.boolean("preview", o["preview"])
    if "counts" in o:
        c = v.obj("counts", o["counts"], (), (*RUN_COUNT_KEYS, "flag_modes"))
        if c is not None:
            for k in RUN_COUNT_KEYS:
                if k in c:
                    v.integer(_join("counts", k), c[k], lo=0)
            modes = c.get("flag_modes")
            if modes is not None:
                if not isinstance(modes, dict):
                    v.err("counts.flag_modes", "not an object")
                else:
                    for k, n in modes.items():
                        if not isinstance(k, str) or not _PLAIN_MODE_RE.fullmatch(k):
                            v.err("counts.flag_modes", "key is not a mode name")
                        else:
                            v.integer(_join("counts.flag_modes", k), n, lo=0)
    if "judged_uuids" in o:
        j = v.obj(
            "judged_uuids", o["judged_uuids"], ("state", "loaded"), ("aside", "pruned", "added", "add_failed", "relearned", "relearn_failed"),
        )
        if j is not None:
            v.enum("judged_uuids.state", j.get("state"), UUID_STORE_STATES)
            v.integer("judged_uuids.loaded", j.get("loaded"), lo=0)
            if "aside" in j:
                v.string("judged_uuids.aside", j["aside"], 1, 300, nullable=True)
            for k in ("pruned", "added", "add_failed", "relearned", "relearn_failed"):
                if k in j:
                    v.integer(_join("judged_uuids", k), j[k], lo=0)
    if "waiting" in o:
        w = v.obj("waiting", o["waiting"], RUN_WAITING_KEYS, ())
        if w is not None:
            for k in ("found", "landed_earlier", "landed_this_run", "still_waiting"):
                v.integer(_join("waiting", k), w.get(k), lo=0)
            v.boolean("waiting.drained", w.get("drained"))
            names = v.array("waiting.unreadable", w.get("unreadable"), 0, None)
            for i, name in enumerate(names or []):
                v.string(_idx("waiting.unreadable", i), name, 1, 300)
            stuck = v.array("waiting.stuck", w.get("stuck"), 0, None)
            for i, row in enumerate(stuck or []):
                sp = _idx("waiting.stuck", i)
                so = v.obj(sp, row, ("session", "kind", "origin", "failures", "error"), ())
                if so is not None:
                    v.string(_join(sp, "session"), so.get("session"), 1, 200)
                    v.enum(_join(sp, "kind"), so.get("kind"), WAITING_ITEM_KINDS)
                    v.string(_join(sp, "origin"), so.get("origin"), 1, 10_000)
                    v.integer(_join(sp, "failures"), so.get("failures"), lo=STUCK_AFTER)
                    v.string(_join(sp, "error"), so.get("error"), 0, 200)
            if stuck is not None and isinstance(w.get("still_waiting"), int) and len(stuck) > w["still_waiting"]:
                v.err("waiting.stuck", "more stuck items than items still waiting")
    if "landed" in o:
        landed = v.obj("landed", o["landed"], RUN_LANDED_KEYS, ())
        if landed is not None:
            for k in RUN_LANDED_KEYS:
                v.integer(_join("landed", k), landed.get(k), lo=0)


def _session_row_extras(v: _V, sp: str, so: dict[str, Any]) -> None:
    for k in ("flag_mode", "flag_note"):
        if k in so:
            v.string(_join(sp, k), so[k], 1, 200, nullable=True)
    for k in ("flags", "spine_tokens_est", "quote_redacted", "cut_to_limit"):
        if k in so:
            v.integer(_join(sp, k), so[k], lo=0)
    if "over_budget" in so:
        v.boolean(_join(sp, "over_budget"), so["over_budget"])
    if "error" in so:
        v.enum(_join(sp, "error"), so["error"], SESSION_ERRORS, nullable=True)
    if "source_session" in so:
        src = so["source_session"]
        if (not isinstance(src, str) or not src or not isinstance(so.get("session"), str)
                or not re.fullmatch(re.escape(src) + r"(?:~L[1-9][0-9]*(?:~retry)?|~retry)", so["session"])):
            v.err(_join(sp, "source_session"), "does not match read id")
    if "saved" in so:
        v.boolean(_join(sp, "saved"), so["saved"])


_PLAIN_MODE_RE = re.compile(r"[a-z][a-z+-]{0,40}")


def validate_run(obj: object) -> list[str]:
    """Messages for every rule ``obj`` breaks; empty means valid."""
    v = _V()
    o = v.obj(
        "",
        obj,
        (
            "contract", "run_id", "mode", "started_at", "finished_at", "model", "method_version",
            "settings", "testset", "status", "search_mode", "sessions", "totals",
        ),
        RUN_OPTIONAL_KEYS,
    )
    if o is None:
        return v.errors
    v.const("contract", o.get("contract"), RUN_CONTRACT)
    _run_extras(v, o)
    v.string("run_id", o.get("run_id"), 1, 200)
    v.enum("mode", o.get("mode"), MODES)
    v.iso("started_at", o.get("started_at"))
    v.iso("finished_at", o.get("finished_at"), nullable=True)
    v.string("model", o.get("model"), 1, 200)
    v.string("method_version", o.get("method_version"), 1, 200)
    st = v.obj("settings", o.get("settings"), ("parallel", "spine_tokens", "max_usd"))
    if st is not None:
        v.integer("settings.parallel", st.get("parallel"), lo=1)
        v.integer("settings.spine_tokens", st.get("spine_tokens"), lo=1)
        v.number("settings.max_usd", st.get("max_usd"))
    ts = o.get("testset")
    if ts is not None:
        tso = v.obj("testset", ts, ("dir", "manifest_sha256"))
        if tso is not None:
            v.string("testset.dir", tso.get("dir"), 1, 10_000)
            v.matches("testset.manifest_sha256", tso.get("manifest_sha256"), re.compile(r"^[0-9a-f]{64}$"))
    v.enum("status", o.get("status"), RUN_STATUSES)
    v.enum("search_mode", o.get("search_mode"), SEARCH_MODES)

    called = not_run = 0
    skipped: dict[str, int] = {}
    seen_sessions: set[str] = set()
    sessions = v.array("sessions", o.get("sessions"), 0, None)
    for i, s in enumerate(sessions or []):
        sp = _idx("sessions", i)
        so = v.obj(
            sp,
            s,
            (
                "session", "file", "status", "reason", "out_status", "attempts", "failure_class",
                "cost_usd", "turns", "claude_session_id", "usage_first_response", "usage_session",
                "charter_denials", "duration_secs",
            ),
            SESSION_ROW_OPTIONAL_KEYS,
        )
        if so is None:
            continue
        _session_row_extras(v, sp, so)
        if v.string(_join(sp, "session"), so.get("session"), 1, 200):
            if so["session"] in seen_sessions:
                v.err(_join(sp, "session"), "listed twice")  # one row per session id: load_run never has to choose
            seen_sessions.add(so["session"])
        v.string(_join(sp, "file"), so.get("file"), 1, 10_000)
        status_ok = v.enum(_join(sp, "status"), so.get("status"), SESSION_STATUSES)
        v.string(_join(sp, "reason"), so.get("reason"), 1, 200, nullable=True)
        v.enum(_join(sp, "out_status"), so.get("out_status"), OUT_STATUSES, nullable=True)
        v.integer(_join(sp, "attempts"), so.get("attempts"), lo=0)
        v.string(_join(sp, "failure_class"), so.get("failure_class"), 1, 200, nullable=True)
        v.number(_join(sp, "cost_usd"), so.get("cost_usd"), nullable=True)
        v.integer(_join(sp, "turns"), so.get("turns"), lo=0, nullable=True)
        v.string(_join(sp, "claude_session_id"), so.get("claude_session_id"), 1, 200, nullable=True)
        for k in ("usage_first_response", "usage_session"):
            if so.get(k) is not None and not isinstance(so[k], dict):
                v.err(_join(sp, k), "not an object or null")
        v.integer(_join(sp, "charter_denials"), so.get("charter_denials"), lo=0)
        v.number(_join(sp, "duration_secs"), so.get("duration_secs"))
        if not status_ok:
            continue
        st_name = so["status"]
        if st_name == "called":
            called += 1
            if so.get("reason") is not None:
                v.err(_join(sp, "reason"), "must be null for a called session")
            if so.get("out_status") is None:
                v.err(_join(sp, "out_status"), "a called session needs an out_status")
            if so.get("saved") is True and so.get("out_status") != "ok":
                v.err(_join(sp, "saved"), "only an answer that checked is saved")
        else:
            if "saved" in so:
                v.err(_join(sp, "saved"), "only a called session has an answer to save")
            if so.get("out_status") is not None:
                v.err(_join(sp, "out_status"), "must be null unless the session was called")
            allowed = SKIP_REASONS if st_name == "skipped" else NOT_RUN_REASONS
            if v.enum(_join(sp, "reason"), so.get("reason"), allowed):
                if st_name == "skipped":
                    skipped[so["reason"]] = skipped.get(so["reason"], 0) + 1
            if st_name == "not-run":
                not_run += 1

    t = v.obj(
        "totals",
        o.get("totals"),
        ("called", "skipped", "not_run", "cost_usd", "lessons", "sightings", "rule_checks", "drops"),
    )
    if t is not None:
        if v.integer("totals.called", t.get("called"), lo=0) and t["called"] != called:
            v.err("totals.called", "does not equal the number of called sessions")
        if v.counter("totals.skipped", t.get("skipped"), SKIP_REASONS):
            if {k: n for k, n in t["skipped"].items() if n} != skipped:
                v.err("totals.skipped", "does not equal the skipped sessions by reason")
        if v.integer("totals.not_run", t.get("not_run"), lo=0) and t["not_run"] != not_run:
            v.err("totals.not_run", "does not equal the number of not-run sessions")
        v.number("totals.cost_usd", t.get("cost_usd"))
        for k in ("lessons", "sightings", "rule_checks"):
            v.integer(_join("totals", k), t.get(k), lo=0)
        v.counter("totals.drops", t.get("drops"), DROP_REASONS)
    return v.errors


# ------------------------------------------------------------- run folders


def _read_json(path: Path, label: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ContractError([f"{label}: missing"]) from None
    except (OSError, UnicodeDecodeError):
        raise ContractError([f"{label}: unreadable"]) from None
    except json.JSONDecodeError as exc:
        raise ContractError([f"{label}: not valid JSON ({exc.msg} at line {exc.lineno})"]) from None


def load_run(run_dir: Path | str) -> tuple[Run, dict[str, Checked]]:
    """Read and validate a run folder: ``run.json`` and every ``out/*.json``.

    Returns ``(run record, {session id: checked output})``. Raises
    :class:`ContractError` naming the file and the path of every error. Beyond
    each document's own shape, the folder must agree with itself: one out file
    per called session and no other, each out file's run id, mode and status
    equal to the run record's, and the totals equal to what the files hold."""
    base = Path(run_dir)
    run = _read_json(base / "run.json", "run.json")
    errs = [f"run.json: {m}" for m in validate_run(run)]
    if errs:
        raise ContractError(errs)
    sources = {r["session"]: r.get("source_session", r["session"]) for r in run["sessions"]}
    outs: dict[str, Checked] = {}
    out_dir = base / "out"
    for p in sorted(out_dir.glob("*.json")) if out_dir.is_dir() else []:
        label = f"out/{p.name}"
        obj = _read_json(p, label)
        errs.extend(f"{label}: {m}" for m in validate_checked_output(obj))
        if errs:
            continue
        if obj["session"]["id"] != sources.get(p.stem, p.stem):
            errs.append(f"{label}: session.id does not match the file name")
            continue
        outs[p.stem] = obj
    if errs:
        raise ContractError(errs)

    by_session = {s["session"]: s for s in run["sessions"]}
    called = {sid for sid, s in by_session.items() if s["status"] == "called"}
    for sid in sorted(called - set(outs)):
        errs.append(f"out/{sid}.json: missing for a called session")
    for sid in sorted(set(outs) - called):
        errs.append(f"out/{sid}.json: present for a session that was not called")
    for sid, out in sorted(outs.items()):
        label = f"out/{sid}.json"
        if out["run_id"] != run["run_id"]:
            errs.append(f"{label}: run_id differs from run.json")
        if out["mode"] != run["mode"]:
            errs.append(f"{label}: mode differs from run.json")
        entry = by_session.get(sid)
        if entry is not None and entry["out_status"] != out["status"]:
            errs.append(f"{label}: status differs from run.json out_status")
    if errs:
        raise ContractError(errs)

    totals = run["totals"]
    for k in ("lessons", "sightings", "rule_checks"):
        if totals[k] != sum(len(o[k]) for o in outs.values()):
            errs.append(f"run.json: totals.{k} does not equal the out files")
    drops: dict[str, int] = {}
    for o in outs.values():
        for d in o["drops"]:
            drops[d["reason"]] = drops.get(d["reason"], 0) + 1
    if {k: n for k, n in totals["drops"].items() if n} != drops:
        errs.append("run.json: totals.drops does not equal the out files")
    if errs:
        raise ContractError(errs)
    return run, outs


# ---------------------------------------------------------- typed turns (D7)


def has_typed_turn_marker(entries: Sequence[dict[str, Any] | None]) -> bool:
    """True when some ``user`` row carries Claude Code's typed-turn marker: an
    ``origin`` object or a ``promptSource`` key. ``entries`` holds one slot per
    physical line of a transcript (``None`` for a line that is not a JSON
    object)."""
    for e in entries:
        if isinstance(e, dict) and e.get("type") == "user":
            if isinstance(e.get("origin"), dict) or "promptSource" in e:
                return True
    return False


def _interactive(e: dict) -> bool:
    origin = e.get("origin")
    return (e.get("type") == "user" and not refs.is_sdk(e) and not e.get("isSidechain")
            and not e.get("isMeta") and not e.get("isCompactSummary") and e.get("promptSource") != "system"
            and (not isinstance(origin, dict) or origin.get("kind") == "human"))


def refusal_words(e: dict, sent: provenance.SentIndex | None) -> str:
    """Only the separately recorded reason, never text scraped from an error."""
    text = e.get("userFeedback")
    if (_interactive(e) and e.get("toolDenialKind") == "user-rejected" and e.get("holdsPersonsWords") is not False
            and isinstance(text, str) and text.strip() and not provenance.agent_written(e, text, sent)
            and any(b.get("type") == "tool_result" and b.get("is_error") is True
                    and text in refs._result_text(b) for b in refs._blocks(e))):
        return text
    return ""


def clicked_labels(answer: str, question: dict) -> list[str]:
    """The labels in a recorded answer. Read as `statements._free_answer`
    reads what is left after them, so nothing typed is taken for a click."""
    from .. import statements

    labels = [o["label"] for o in question.get("options") or [] if o["label"]]
    names = {}
    for label in labels:
        for name in (label, statements._displayed_label(label)):  # noqa: SLF001
            names.setdefault(name, label)
            names.setdefault(json.dumps(name, ensure_ascii=False), label)
    if question.get("multiSelect") is not True:
        return [names[answer]] if answer in names else []
    ways: list[tuple[int, list[str]]] = [(0, [])]
    seen: set[int] = set()
    best: tuple[int, list[str]] = (len(answer) + 1, [])
    while ways:
        offset, taken = ways.pop()
        if offset in seen:
            continue
        seen.add(offset)
        rest = answer[offset:]
        if rest in names:
            return [*taken, names[rest]]
        ways += [(offset + len(n) + 2, [*taken, names[n]]) for n in names if rest.startswith(n + ", ")]
        best = min(best, (len(rest), taken), key=lambda way: way[0])
    return best[1]


def _answer(e: dict, calls: dict[str, dict], sent: provenance.SentIndex | None,
            clicked: list[str] | None) -> tuple[tuple[str, str], ...]:
    """Pairs of question and typed span. An empty question marks a refusal."""
    from .. import statements

    if not _interactive(e):
        return ()
    if reason := refusal_words(e, sent):
        return (("", reason),)
    result = e.get("toolUseResult")
    if not isinstance(result, dict) or "afkTimeoutMs" in result:
        return ()
    for block in refs._blocks(e):
        if block.get("type") != "tool_result" or block.get("is_error"):
            continue
        call = calls.get(str(block.get("tool_use_id")))
        if call is None or any(k in call for k in ("answers", "annotations", "response", "followUp")):
            continue
        asked = statements._question_signature(call.get("questions"))
        if not asked or asked != statements._question_signature(result.get("questions")):
            continue
        fields = []
        for q in call["questions"]:
            key = q["question"]
            answers, notes = result.get("answers"), result.get("annotations")
            answer = answers.get(key) if isinstance(answers, dict) else None
            if isinstance(answer, str):
                fields.append((key, statements._free_answer(answer, q)))
                if clicked is not None:
                    clicked.extend(clicked_labels(answer, q))
            note = notes.get(key) if isinstance(notes, dict) else None
            if isinstance(note, dict):
                fields.append((key, note.get("notes")))
        fields.append((" / ".join(q["question"] for q in call["questions"]), result.get("response")))
        return tuple((key, t) for key, t in fields if isinstance(t, str) and t.strip()
                     and t not in ("(notes only)", "(Image attached)", "__other__")
                     and not provenance.agent_written(e, t, sent))
    return ()


def typed_turns(
    entries: Sequence[dict[str, Any] | None], sent: provenance.SentIndex | None = None, *,
    questions: dict[int, tuple[str, ...]] | None = None,
    clicks: dict[int, tuple[str, ...]] | None = None,
) -> dict[int, tuple[str, ...]]:
    """Physical lines and unredacted typed spans. One interactive result is
    one turn, even when the person filled in several fields."""
    interactive = not any(e and refs.is_sdk(e) for e in entries)
    calls: dict[str, dict] = {}
    turns: dict[int, tuple[str, ...]] = {}
    for i, e in enumerate(entries, 1):
        if not e:
            continue
        role = refs.role_of(e, sent=sent)
        if role == "user":
            text = refs._raw_text(e)
            if text.strip():
                turns[i] = (text,)
        elif interactive and role == "assistant":
            for b in refs._blocks(e):
                if (b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion"
                        and isinstance(b.get("id"), str) and isinstance(b.get("input"), dict)):
                    calls[b["id"]] = b["input"]
        elif interactive and role == "tool_result":
            labels = [] if clicks is not None else None
            fields = _answer(e, calls, sent, labels)
            if clicks is not None and labels:
                clicks[i] = tuple(labels)
            if not fields:
                continue
            turns[i] = tuple(text for _, text in fields)
            if questions is not None and fields[0][0]:
                questions[i] = tuple(key for key, _ in fields)
    return turns


def typed_turn_lines(
    entries: Sequence[dict[str, Any] | None], sent: provenance.SentIndex | None = None
) -> list[int]:
    """One-based physical lines of the typed turns, in T-number order."""
    return list(typed_turns(entries, sent))


def turn_of(typed_lines: Sequence[int], line: int) -> int:
    """How many typed turns sit at or before ``line``: 0 before the first."""
    return bisect.bisect_right(typed_lines, line)


# -------------------------------------------------------------- JSON Schema


def _s(lo: int, hi: int, *, nullable: bool = False) -> dict[str, Any]:
    return {"type": ["string", "null"] if nullable else "string", "minLength": lo, "maxLength": hi}


def _point_schema(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    props: dict[str, Any] = {
        "line": {"type": "integer", "minimum": 1},
        "subagent": {"type": "string", "pattern": SUBAGENT_PATTERN},
    }
    props.update(extra or {})
    return {
        "type": "object",
        "properties": props,
        "required": ["line", *(extra or {})],
        "additionalProperties": False,
    }


def _lesson_schema() -> dict[str, Any]:
    quoted = _point_schema({"quote": _s(1, QUOTE_MAX)})
    props: dict[str, Any] = {
        "id": {"type": "string", "pattern": LESSON_ID_PATTERN},
        "shape": {"enum": list(SHAPES)},
        "scope": {"type": "string", "pattern": SCOPE_PATTERN},
        "type": {"enum": sorted(records.TYPES)},
        "kind": {"enum": [*sorted(records.KINDS), None]},
        "trigger": _s(1, TEXT_MAX, nullable=True),
        "instruction": _s(1, TEXT_MAX, nullable=True),
        "fact": _s(1, TEXT_MAX, nullable=True),
        "context": _s(1, TEXT_MAX, nullable=True),
        "evidence": {"type": "array", "items": quoted, "minItems": 1, "maxItems": MAX_EVIDENCE},
        "steps": {
            "type": "array",
            "items": _point_schema({"what": _s(1, STEP_WHAT_MAX)}),
            "maxItems": MAX_STEPS,
            "anyOf": [{"maxItems": 0}, {"minItems": MIN_STEPS}],
            "description": f"empty, or {MIN_STEPS} to {MAX_STEPS} steps in the order the events happened",
        },
        "verification": {
            "anyOf": [{"type": "null"}, _point_schema({"quote": _s(1, QUOTE_MAX), "how": _s(1, HOW_MAX)})]
        },
        "incident_cost": {"anyOf": [{"type": "null"}, _point_schema({"text": _s(1, COST_TEXT_MAX)})]},
        "generality": {"enum": sorted(records.GENERALITIES)},
        "why_durable": _s(1, WHY_DURABLE_MAX),
        "subagent_cause": {"enum": [*SUBAGENT_CAUSES, None]},
    }
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
        "allOf": [
            {
                "if": {"properties": {"type": {"const": "behavior"}}, "required": ["type"]},
                "then": {
                    "properties": {
                        "kind": {"enum": sorted(records.KINDS)},
                        "trigger": {"type": "string"},
                        "instruction": {"type": "string"},
                        "fact": {"type": "null"},
                    }
                },
            },
            {
                "if": {"properties": {"type": {"const": "knowledge"}}, "required": ["type"]},
                "then": {
                    "properties": {
                        "kind": {"type": "null"},
                        "trigger": {"type": "null"},
                        "instruction": {"type": "null"},
                        "fact": {"type": "string"},
                    }
                },
            },
        ],
    }


def _task_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "title": _s(8, TASK_TITLE_MAX),
            "left_undone": _s(20, TASK_LEFT_MAX),
            "evidence": {
                "type": "object",
                "properties": {"line": {"type": "integer", "minimum": 1}, "quote": _s(1, QUOTE_MAX)},
                "required": ["line", "quote"],
                "additionalProperties": False,
            },
        },
        "required": ["title", "left_undone", "evidence"],
        "additionalProperties": False,
    }


def model_output_json_schema(tasks: bool = True) -> dict[str, Any]:
    """A JSON Schema (draft 2020-12) document for the model output, built from
    the constants above. Shown to the model in its instructions; the
    validators do not use it. Serialise with ``json.dumps(..., sort_keys=True)``
    for the stable form. ``tasks`` (S-155): the optional ``tasks`` list is
    shown only while ``miner.tasks_enabled`` is on."""
    schema = _model_output_json_schema()
    if tasks:
        schema["properties"]["tasks"] = {"type": "array", "items": _task_schema(), "maxItems": MAX_TASKS}
    return schema


def _model_output_json_schema() -> dict[str, Any]:
    quoted = _point_schema({"quote": _s(1, QUOTE_MAX)})
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": MODEL_CONTRACT,
        "description": (
            "Write every line number as a plain integer (640, never 640.0 or 6.4e2). "
            "Write each key listed under required, with null where a field does not apply."
        ),
        "type": "object",
        "properties": {
            "contract": {"const": MODEL_CONTRACT},
            "lessons": {"type": "array", "items": _lesson_schema(), "maxItems": MAX_LESSONS},
            "sightings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "record": {"type": "string", "pattern": RECORD_ID_PATTERN},
                        "evidence": {
                            "type": "array",
                            "items": quoted,
                            "minItems": 1,
                            "maxItems": MAX_SIGHTING_EVIDENCE,
                        },
                    },
                    "required": ["record", "evidence"],
                    "additionalProperties": False,
                },
                "maxItems": MAX_SIGHTINGS,
            },
            "rule_checks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "record": {"type": "string", "pattern": RECORD_ID_PATTERN},
                        "outcome": {"enum": list(OUTCOMES)},
                        "situation": _point_schema(),
                        "action": {"anyOf": [{"type": "null"}, _point_schema()]},
                    },
                    "required": ["record", "outcome", "situation", "action"],
                    "additionalProperties": False,
                },
                "maxItems": MAX_RULE_CHECKS,
            },
        },
        "required": ["contract", "lessons", "sightings", "rule_checks"],
        "additionalProperties": False,
    }
