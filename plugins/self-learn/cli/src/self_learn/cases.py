"""Decision-case store (U2, `02-schema.md` §3a.2, S-65).

Every steward/overseer decision (and a human's own manual case) is one
file, ``<ledger>/cases/<yyyy-mm>/case-<8hex>.md``: YAML frontmatter plus
six fixed Markdown sections. Sections 1-4 (Identity and scope, Evidence,
Decision, Dependencies) are frozen at commit — their exact text is hashed
into the frontmatter's ``decided_sha256``, and every later read or append
re-verifies that hash and refuses on mismatch. Sections 5 (Application)
and 6 (Later observations) are append-only.

Public surface:

    record(home, stage_file, *, actor) -> str                # case id
    show(home, case_id, *, evidence_only=True) -> CaseView
    list_cases(home, **filters) -> list[dict]                 # only_ok=False
    rebuild_index(cache_dir, home) -> Path
    receipt(home, case_id, batch_result) -> str                # case id
    observe(home, case_id, kind, *, text, by, ref=None,
            to=None, covering=None, entries=None, outcome=None,
            via=None) -> str                                  # obs id

Every writer opens :func:`self_learn.intents.ledger_write` before its
first mutation and stages+commits inside that same span (S-62 §7.2a.5(1),
mirroring ``verbs._ledger_write`` / ``verbs._commit_ledger``). Directory
creation (``cases/`` and its ``<yyyy-mm>/`` month subdir) happens INSIDE
that same locked write, on demand, never refusing — U1 widened
``ledger._LAYOUT`` to include ``cases`` for a fresh ``init``, but no write
path has created it on an EXISTING home yet (U1 gate hand-off); this
module is that first write path.

**Stage-file schema** (this module's own design — the spec fixes the
CASE FILE's shape, not the CLI's input format for ``case record``):

    kind: resolution | maintenance | parked | reconsider
    trigger: nightly | reconsider | maiden | human | weekly
    outcome: route | reject | defer | retire | replaced | rehome |
             revise | no-action | parked
    records: [lrn-...]                 # at least one
    scope: <free text>
    question: <one sentence>
    run_id: <string or omitted>        # null for a human case
    supersedes: <case-... or omitted>
    parked_for: overseer               # only when kind: parked
    parked_reason: <closed set>        # only when kind: parked
    evidence:
      - {ref: <reference grammar>, quote: <verbatim text>}
      - ...                            # at least one
    decision:
      verb: <text>
      covered_by: <text>               # retire only
      because: <the deciding reason>
      confidence: settled | provisional
      what_would_change: [<bullet>, ...]
      always_loaded: {...}             # U3b, S-72: the three tests
      rewrite:                         # E1: a case with a `replace` line
        ideas:
          - {idea: <text>, now: loaded | context | field:<name> | dropped,
             why: <text>}              # `why` required for dropped
      skill: {name: <kebab>, why: <text>, lessons: [lrn-...],
              renamed_from: <kebab>}   # required, lessons included, when
                                       # parked_reason is skill-proposal;
                                       # renamed_from: the overseer renames
                                       # that skill to name (S-110)
    dependencies:
      statements: [stmt-...]
      user_model: [um-...@r...]
      conditions: [cond:...]
      capabilities: [...]

``actor`` is passed as its own keyword (never read from the stage file)
because it is the write-side attribution the CALLER is answerable for —
mirroring every other verb's ``by:``/``actor`` split between the sheet
item and the caller's own identity.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import threading
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field, replace as dataclass_replace
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from . import always_loaded, gitops, intents, sentinel, user_model
from .ledger import discover_buckets
from .ledger_ops import (
    HeldLessonRefusal,
    LedgerOpsError,
    find_record_path,
    held_text,
    steward_acting_home,
)
from .primitives import chrono, fsops, locks
from .primitives.yamlio import rt_yaml
from .records import Record, RecordError
from .scan import attach_hits, format_refusal
from .scan import redact as redact_secrets
from .scan import scan as secret_scan

__all__ = [
    "ACTORS",
    "KINDS",
    "TRIGGERS",
    "OUTCOMES",
    "PARKED_REASONS",
    "SKILL_PROPOSAL_REASON",
    "OBSERVE_KINDS",
    "PRESENTED_OUTCOMES",
    "COVERING_VALUES",
    "VIA_VALUES",
    "DECISION_KEYS",
    "REWRITE_FIELDS",
    "REWRITE_NOW_VALUES",
    "rewrite_required_problem",
    "replace_records_problem",
    "replace_items_problem",
    "CASE_ID_RE",
    "CaseError",
    "CaseUsageError",
    "HeldCaseError",
    "CaseView",
    "record",
    "require_reconsider_case",
    "require_reconsider_predecessor",
    "show",
    "list_cases",
    "awaiting_overseer",
    "held_lessons",
    "tampered_parked",
    "rebuild_index",
    "receipt",
    "observe",
    "decided_text",
]

# --------------------------------------------------------------- vocab

#: 02-schema.md §3a.2 frontmatter, `actor` — closed set, no alias. A case's
#: actor is a subset of `verbs.ROUTING_BY_VALUES` (`{human, analyst,
#: agent, steward, overseer}`, widened by U1): a case is recorded or
#: observed by a human, one of the two delegated decision-makers, or an
#: agent's shell (C7, attention round 2026-10-31c: `agent` joins so an
#: agent never has to record its own act as the person's; the CLI stamps
#: such a commit `By: agent`). Never `analyst` (it writes PROPOSALS).
ACTORS = frozenset({"human", "steward", "overseer", "agent"})

KINDS = frozenset({"resolution", "maintenance", "parked", "reconsider"})
TRIGGERS = frozenset({"nightly", "reconsider", "maiden", "human", "weekly"})
OUTCOMES = frozenset(
    {
        "route", "reject", "defer", "retire", "replaced", "rehome",
        "revise", "no-action", "parked",
    }
)
#: S-107: the parked reason of a skill proposal.
SKILL_PROPOSAL_REASON = "skill-proposal"
PARKED_REASONS = frozenset(
    {
        "hook", "always-loaded-user-scope", "broad-removal",
        "authority-unclear", "scope-conflict", "plain-host-committed-file",
        # 02-schema §3a (S-68, 2026-09-19): written by a RUNNER, never
        # chosen by the steward's model -- a record whose decision reached
        # `runs.attempt_cap` attempts without ever being decided. It asks
        # the overseer the same thing every parked case does (decide the
        # lesson itself) with the recorded failure reason as its evidence:
        # what stopped the steward was the machinery, not the merits.
        # Also used when two decisions on a lesson leave it queued. The
        # parked case names the limit that was reached.
        "attempts-exhausted",
        # 02-schema §3a (S-71, 2026-09-23): also written by a RUNNER only --
        # the steward decided and the ledger refused the decision's line for
        # a reason neither a retry nor a fresh decision can fix.
        "ledger-refused",
        # S-107 (skill-writing plan D6, SK-b): chosen
        # by the steward's model when lessons would be better held by one
        # skill. The steward proposes a skill and never makes one; the
        # lessons wait, held like every parked case's (S-81), for the
        # overseer to build the skill, add them to an existing one, defer or
        # decline. A case parked for this reason must carry the proposal in
        # `decision.skill` (:func:`_skill_proposal_problem`).
        SKILL_PROPOSAL_REASON,
    }
)
CONFIDENCE_VALUES = frozenset({"settled", "provisional"})
#: E1 (2026-10-10, D-AUTHOR §8 / build plan SP-E): the CLOSED set of keys a
#: case's ``decision`` may carry. Before this set a key the case writer did
#: not know was accepted, never rendered, never hashed and never scanned --
#: a ``decision.rewrite`` written before this build would have vanished
#: without a word. Now an unknown key is refused by name, like an unknown
#: sheet key (BAT1).
DECISION_KEYS = frozenset(
    {
        "verb", "covered_by", "because", "confidence", "what_would_change",
        always_loaded.DECISION_KEY, "rewrite", "skill",
    }
)
#: E1: where an idea of a rewritten lesson's old text went
#: (``decision.rewrite.ideas[].now``). ``field:<name>`` names one of
#: :data:`REWRITE_FIELDS`.
REWRITE_NOW_VALUES = frozenset({"loaded", "context", "dropped"})
#: E1: the record fields an idea may move to (``now: field:<name>``) -- the
#: grounding fields ``replace`` carries over (D-AUTHOR §2.11) and the
#: lesson's notes (the build plan's amended writing guidance, §1.4: "a note
#: attached to the lesson").
#: S-104: ``premises`` joins them -- what a lesson rests on
#: belongs to the lesson, not to one wording of it, so a rewrite keeps it
#: (``verbs._compose_replacement`` carries it over).
REWRITE_FIELDS = frozenset(
    {
        "verified_how", "incident_cost", "env", "generality", "evidence", "follow_up",
        "notes", "premises",
    }
)
_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
OBSERVE_KINDS = frozenset(
    {
        "examined", "presented", "statement", "corrected",
        "dependency-moved", "reconsider-queued", "abandoned",
    }
)
PRESENTED_OUTCOMES = frozenset({"agreed", "corrected", "noted"})
COVERING_VALUES = frozenset({"decision", "dependencies", "all"})
#: D-g / N4: `via` on a `presented` observation's closed set (02-schema.md
#: §3a.2's YAML example). Gate r2 S5 (settled ruling 3): REQUIRED, not
#: merely a member of this set when given — see the check in `observe`.
VIA_VALUES = frozenset({"overseer-conversation", "review-ui", "teach", "cli"})

CASE_ID_RE = re.compile(r"^case-[0-9a-f]{8}$")
_RECORD_ID_RE = re.compile(r"^lrn-[0-9a-f]{8}$")

_SECTION_ORDER = (
    "Identity and scope",
    "Evidence",
    "Decision",
    "Dependencies",
    "Application",
    "Later observations",
)
#: The exact separator this module always writes between the frozen span
#: (sections 1-4) and section 5. Both `record` (write) and every reader
#: (`_split_frozen`) use this ONE literal — the freeze hash is defined as
#: "the text before this marker", nothing fancier.
_FROZEN_MARKER = "\n\n## Application\n"

_DELIM = "---"
_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.DOTALL)


class CaseError(Exception):
    """A case verb refused before committing (02 §3a.2)."""

    exit_code = 1


class CaseUsageError(CaseError):
    """Malformed invocation / unknown case id — sysexits EX_USAGE, like
    every other surface's unknown-id refusal (`commands/review.md`:
    "An unknown record id is 64 (usage), not 1.")."""

    exit_code = 64


class HeldCaseError(CaseError):
    """S-81 (2026-10-08, the ledger-level fix): the steward's case names a
    lesson the overseer holds, or supersedes a case that does -- the
    overseer's own open parked case among them. Raised from a
    ``ledger_ops.HeldLessonRefusal`` (``raise ... from``), so a runner
    reads its S-71 kind, ``bad-line``, off the cause."""


# ------------------------------------------------------------- helpers


def _cases_root(home: Path) -> Path:
    return home / "cases"


def _month_dir(home: Path, opened_at: str) -> Path:
    return _cases_root(home) / opened_at[:7]  # "2026-09-13T..." -> "2026-09"


def _ensure_case_dirs(home: Path, opened_at: str) -> Path:
    """Create `cases/` and its month subdir if missing — inside the
    caller's already-open locked write, never refusing (U1 gate
    hand-off: no write path has done this yet on an existing home)."""
    month = _month_dir(home, opened_at)
    month.mkdir(parents=True, exist_ok=True)
    return month


def _case_path_for_id(home: Path, case_id: str) -> Path:
    if not CASE_ID_RE.match(case_id):
        raise CaseUsageError(f"case: malformed case id {case_id!r}")
    matches = sorted(_cases_root(home).glob(f"*/{case_id}.md"))
    if not matches:
        raise CaseUsageError(f"case: no such case {case_id}")
    if len(matches) > 1:  # pragma: no cover — defensive; ids are unique
        raise CaseError(
            f"case: {case_id} found at more than one path: {matches}"
        )
    return matches[0]


def _committed_case_for_id(home: Path, case_id: str) -> tuple[Path, str] | None:
    """Return a case from ``HEAD`` without consulting the rebuildable index."""
    if CASE_ID_RE.fullmatch(case_id) is None:
        raise CaseUsageError(f"case: malformed case id {case_id!r}")
    listing = gitops._git(  # noqa: SLF001 — committed case truth query
        home, "ls-tree", "-r", "--name-only", "HEAD", "--", "cases"
    ).stdout.splitlines()
    suffix = f"/{case_id}.md"
    matches = [
        rel
        for rel in listing
        if rel.startswith("cases/") and rel.endswith(suffix)
    ]
    if len(matches) > 1:
        raise CaseError(f"case: {case_id} found at more than one committed path: {matches}")
    if not matches:
        return None
    relpath = matches[0]
    content = gitops._git(  # noqa: SLF001 — committed case truth query
        home, "show", f"HEAD:{relpath}"
    ).stdout
    return home / relpath, content


def _yaml() -> YAML:
    return rt_yaml(preserve_quotes=True, width=4096, default_flow_style=False)


def _read_case_file(path: Path) -> str:
    """A case file's text. One that cannot be opened, or is not UTF-8, is
    refused like any other damaged case file."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise CaseError(f"case: {path.name} is not UTF-8 text ({exc.reason}) — malformed") from exc
    except OSError as exc:
        raise CaseError(f"case: {path.name} cannot be read ({exc.strerror or type(exc).__name__})") from exc


def _split_frontmatter(text: str) -> tuple[dict, str]:
    m = _FRONTMATTER_RE.match(text)
    if not m:
        raise CaseError("case: file is not frontmatter + body — malformed")
    try:
        fm = dict(_yaml().load(m.group(1)) or {})
    except (YAMLError, ValueError, TypeError) as exc:
        # One error type for a damaged file, whichever part is damaged.
        raise CaseError("case: the header between the '---' lines is not valid YAML — malformed") from exc
    if not fm:
        raise CaseError("case: the header between the '---' lines is empty — malformed")
    return fm, m.group(2)


def _render_frontmatter(fm: dict) -> str:
    buf = io.StringIO()
    _yaml().dump(fm, buf)
    return f"{_DELIM}\n{buf.getvalue()}{_DELIM}\n"


def _locate_headings(body: str) -> list[tuple[str, re.Match]]:
    """Find the six known headings, in `_SECTION_ORDER`, POSITIONALLY
    (D-i): heading *i+1* is searched for starting at the END of heading
    *i*'s own `## Heading\\n` line, never by a bare scan for the first
    occurrence of a string anywhere in the body. A `## Evidence` line
    embedded inside an EARLIER section's own free text can still be
    found by the search for the next heading in order — the defense
    against that is `_refuse_headings` at write time, which keeps a
    heading-shaped line out of free text in the first place; this
    function's job is to refuse a body that is missing or misorders any
    of the six, rather than silently mis-assign content to the wrong
    key the way a `finditer`-into-a-dict approach would (B3/S4)."""
    matches: list[tuple[str, re.Match]] = []
    cursor = 0
    for heading in _SECTION_ORDER:
        pat = re.compile(r"^## " + re.escape(heading) + r"\n", re.MULTILINE)
        m = pat.search(body, cursor)
        if m is None:
            raise CaseError(
                f"case: missing or out-of-order section '## {heading}' — malformed"
            )
        matches.append((heading, m))
        cursor = m.end()
    # Astra r2 finding 1 / gate r2 S1: the positional search above only
    # proves the six known headings occur, in order — it says nothing
    # about a SEVENTH `^## ` line anywhere else in the body (before the
    # first heading, wedged between two known ones by a field that
    # itself starts with a heading-shaped line, or after the last).
    # `_refuse_headings` keeps that out of free text at write time, but
    # readers must not rely on writers alone: count every `^## ` line in
    # the whole body and refuse unless it is exactly six, so a
    # bypassed-writer or hand-edited file is refused by every reader
    # with a clear error rather than silently parsed around the extra
    # heading.
    total = len(_HEADING_LINE_RE.findall(body))
    if total != 6:
        raise CaseError(
            f"case: body has {total} '## ' heading lines, expected exactly "
            "6 — malformed"
        )
    return matches


def _split_frozen(body: str) -> tuple[str, str]:
    """(frozen sections 1-4 text, rest) split at the START of the fifth
    known heading, '## Application' — located POSITIONALLY via
    :func:`_locate_headings` (D-i), never by a bare string search for
    the `_FROZEN_MARKER` literal, which a `because`/`quote`/... field
    containing that exact text could spoof (S4: a case committed
    successfully but became permanently unreadable on every later read)."""
    matches = _locate_headings(body)
    app_start = matches[4][1].start()  # index 4 == "Application", the 5th heading
    # `app_start` is the position of the "#" in "## Application"; the
    # module always writes exactly "\n\n## Application\n" between
    # sections, so `app_start - 2` is where the frozen span (sections
    # 1-4) ends, matching `_FROZEN_MARKER`'s own literal byte-for-byte.
    return body[: app_start - 2], body[app_start - 2 :]


def _hash_frozen(frozen_text: str) -> str:
    return hashlib.sha256(frozen_text.encode("utf-8")).hexdigest()


def _fmt_list(items: list[str]) -> str:
    return "[" + ", ".join(items) + "]"


def _parse_bracket_list(line: str) -> list[str]:
    """`- statements: [stmt-a, stmt-b]` -> ["stmt-a", "stmt-b"]; `[]` -> []."""
    start = line.find("[")
    end = line.rfind("]")
    if start == -1 or end == -1:
        return []
    inner = line[start + 1 : end].strip()
    if not inner:
        return []
    return [tok.strip() for tok in inner.split(",") if tok.strip()]


#: S-154: a refused or stopped receipt line says why. The ledger's own words
#: for the refusal were dropped, so a case read "refused by replace before
#: its ledger commit" and nobody could tell what to fix (the overseer's notice
#: of 2026-11-13).
RECEIPT_CAUSE_CHARS = 400


def _cause_suffix(state: object, detail: object) -> str:
    """``; cause: <the refusal's own words>`` for a refused or stopped item,
    on one line and capped; empty for any other state, for no detail, and
    for words the secret scan or the heading rule would refuse (the line
    must still be written, so the cause is left off rather than the receipt
    lost)."""
    if state not in ("refused", "stopped") or not detail:
        return ""
    words = " ".join(str(detail).split())
    if len(words) > RECEIPT_CAUSE_CHARS:
        words = words[: RECEIPT_CAUSE_CHARS - 1].rstrip() + "…"
    if not words or secret_scan(words) or words.lstrip().startswith("#"):
        return ""
    return f"; cause: {words}"


def _scan_or_refuse(texts: list[str], *, withhold_spans: bool = False) -> None:
    for text in texts:
        hits = secret_scan(text)
        if hits:
            if withhold_spans:
                hits = [dataclass_replace(hit, span="[withheld]") for hit in hits]
            # The hits ride the error, so a caller that relays the message
            # to a model withholds the spans (`scan.refusal_text`).
            raise attach_hits(CaseError(format_refusal(hits)), hits)


#: D-i / B3 / S4 / Astra 1: any line that LOOKS like a section heading
#: inside a free-text field is refused outright at write time — never
#: escaped, never silently accepted — the same secret-scan-style refusal
#: `_scan_or_refuse` uses. This is what keeps `_parse_sections`/
#: `_split_frozen`'s positional heading search meaningful: a heading
#: line can never reach disk from a free-text field in the first place.
_HEADING_LINE_RE = re.compile(r"^## ", re.MULTILINE)


#: How every Later-observations entry starts. A free-text field may not hold
#: such a line: readers tell the entries apart by it.
_OBSERVATION_LINE_RE = re.compile(r"- obs-[0-9a-f]{8}\b")


def _refuse_headings(texts: list[str]) -> None:
    for text in texts:
        if text and _HEADING_LINE_RE.search(text):
            raise CaseError(
                "case: a free-text field contains a '## ' heading-shaped line — "
                "refused (heading injection, D-i)"
            )


#: Why a runner dropped an evidence item (2026-09-25, run-d8f5e198ff4f).
HEADING_EVIDENCE_REASON = 'a quoted line starts with "## "'

#: Stands in for a dropped item's ref when the ref itself matched the
#: secret scan (2026-09-26): the flagged text never reaches a run record.
WITHHELD_REF = "(ref withheld: it matched the secret scan)"


def secret_evidence_reason(rule: str) -> str:
    """Why a runner dropped an evidence item that matched the secret scan
    (2026-09-26, run-1ca3de428b35). Names the rule, never the span."""
    return f"a quoted line matched the secret scan ({rule})"


def split_runner_evidence(data: dict) -> tuple[dict, list[dict]]:
    """The steward's and overseer's runners only: drop each evidence item
    whose `quote` or `ref` either has a heading-shaped line (2026-09-25) or
    has a secret-scan hit (2026-09-26), before the case is frozen into a
    run record, instead of letting the whole case be refused. The quote is
    never escaped, rewritten or redacted: the item goes whole.

    Returns ``(data, dropped)``. A heading row is ``{"ref", "reason"}``; a
    secret row is ``{"ref", "reason", "rule"}`` (a secret hit wins when an
    item has both). The ref is flattened to one line and kept only when it
    scans clean, else it is :data:`WITHHELD_REF`; a row never carries the
    quote or a matched span. Both kinds are judged in ONE pass: when
    dropping would leave no evidence, nothing is dropped, so the case is
    refused exactly as it is for a person's `case record`, which never
    calls this."""
    evidence = data.get("evidence")
    if not isinstance(evidence, list):
        return data, []
    kept: list = []
    dropped: list[dict] = []
    for item in evidence:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        texts = [str(item.get(key) or "") for key in ("quote", "ref")]
        hits = [hit for text in texts for hit in secret_scan(text)]
        heading = any(_HEADING_LINE_RE.search(text) for text in texts)
        if not hits and not heading:
            kept.append(item)
            continue
        ref = " ".join(texts[1].split())
        if secret_scan(ref):
            ref = WITHHELD_REF
        if hits:
            rule = hits[0].rule
            dropped.append({"ref": ref, "reason": secret_evidence_reason(rule), "rule": rule})
        else:
            dropped.append({"ref": ref, "reason": HEADING_EVIDENCE_REASON})
    if not dropped or not kept:
        return data, []
    return {**data, "evidence": kept}, dropped


def _new_case_id(home: Path) -> str:
    for _ in range(64):
        candidate = "case-" + uuid.uuid4().hex[:8]
        if not list(_cases_root(home).glob(f"*/{candidate}.md")):
            return candidate
    raise CaseError("case: could not allocate a unique case id")  # pragma: no cover


# ------------------------------------------------------------- render


def _render_identity(records: list[str], scope: str, question: str, trigger: str) -> str:
    return (
        f"## Identity and scope\n"
        f"- records: {', '.join(records)}\n"
        f"- scope: {scope}\n"
        f"- question: {question}\n"
        f"- trigger: {trigger}\n"
    )


def _render_evidence(items: list[dict]) -> str:
    lines = ["## Evidence"]
    for item in items:
        lines.append(f"- {item['ref']} — {item['quote']}")
    return "\n".join(lines) + "\n"


def _render_decision(decision: dict) -> str:
    lines = ["## Decision"]
    if decision.get("verb") is not None:
        lines.append(f"- verb: {decision['verb']}")
    if decision.get("covered_by") is not None:
        lines.append(f"- covered_by: {decision['covered_by']}")
    lines.append(f"- because: {decision['because']}")
    lines.append(f"- confidence: {decision['confidence']}")
    block = decision.get(always_loaded.DECISION_KEY)
    if isinstance(block, dict) and block:
        # U3b: rendered only when present, so a case without the block
        # renders (and freeze-hashes) exactly as it did before.
        lines.append("")
        lines.append("Always-loaded test (all three must hold):")
        for key, headline, _text in always_loaded.TESTS:
            entry = block.get(key)
            if not isinstance(entry, dict):
                continue
            refs = ", ".join(str(ref) for ref in entry.get("refs") or [])
            lines.append(f"- {headline} {entry.get('because')} (evidence: {refs})")
    rewrite = decision.get("rewrite")
    if isinstance(rewrite, dict) and rewrite.get("ideas"):
        # E1: rendered only when present, so a case without the block
        # renders (and freeze-hashes) exactly as it did before.
        lines.append("")
        lines.append("Rewrite (where each idea of the old text went):")
        for idea in rewrite["ideas"]:
            why = idea.get("why")
            lines.append(
                f"- {idea.get('idea')} → {idea.get('now')}"
                + (f" (why: {why})" if why else "")
            )
    skill = decision.get("skill")
    if isinstance(skill, dict) and skill:
        lines.append("")
        lines.append(f"Skill: {skill.get('name')} — {skill.get('why')}")
        if skill.get("lessons"):
            lines.append(f"- lessons: {', '.join(str(r) for r in skill['lessons'])}")
    wwc = decision.get("what_would_change") or []
    if wwc:
        lines.append("")
        lines.append("What would change this decision:")
        for bullet in wwc:
            lines.append(f"- {bullet}")
    return "\n".join(lines) + "\n"


def case_because(decision: str | None) -> str | None:
    """The whole reason in a case's ``Decision`` section, every line and
    paragraph of it: :func:`_render_decision` writes it between ``- because:``
    and ``- confidence:``. ``None`` when the section has none."""
    found = re.search(
        r"^- because: (.*?)(?=^- confidence:|\Z)", decision or "", re.MULTILINE | re.DOTALL
    )
    return (found[1].strip() or None) if found else None


def _rewrite_problem(block: object) -> str | None:
    """What is wrong with the SHAPE of a ``decision.rewrite`` block, or
    ``None`` (E1, D-AUTHOR §2.4). Shape only: a non-empty ``ideas`` list,
    each ``{idea, now, why?}`` with ``now`` from the closed set and a
    ``why`` for every dropped idea. It never counts words or judges
    meaning; whether an idea that mattered went missing is the overseer's
    examination."""
    if not isinstance(block, dict) or set(block) != {"ideas"}:
        return "decision.rewrite must be a mapping with one key, ideas"
    ideas = block.get("ideas")
    if not isinstance(ideas, list) or not ideas:
        return "decision.rewrite.ideas must be a non-empty list"
    for n, idea in enumerate(ideas, start=1):
        if not isinstance(idea, dict):
            return f"decision.rewrite.ideas[{n}] must be a mapping of idea, now, why"
        unknown = sorted(str(k) for k in idea if k not in ("idea", "now", "why"))
        if unknown:
            return (
                f"decision.rewrite.ideas[{n}] has unknown key(s) {unknown}; "
                "allowed: ['idea', 'now', 'why']"
            )
        text = idea.get("idea")
        if not isinstance(text, str) or not text.strip():
            return f"decision.rewrite.ideas[{n}].idea is required text"
        now = idea.get("now")
        field_name = (
            now[len("field:"):] if isinstance(now, str) and now.startswith("field:") else None
        )
        if now not in REWRITE_NOW_VALUES and field_name not in REWRITE_FIELDS:
            return (
                f"decision.rewrite.ideas[{n}].now must be one of "
                f"{sorted(REWRITE_NOW_VALUES)} or field:<name> with <name> in "
                f"{sorted(REWRITE_FIELDS)}, got {now!r}"
            )
        why = idea.get("why")
        if why is not None and not isinstance(why, str):
            return f"decision.rewrite.ideas[{n}].why must be text"
        if now == "dropped" and not (isinstance(why, str) and why.strip()):
            return (
                f"decision.rewrite.ideas[{n}] is dropped and needs a why (wrong, out of "
                "date, or said by another lesson you name)"
            )
    return None


def _skill_problem(block: object) -> str | None:
    """What is wrong with the SHAPE of a ``decision.skill`` block, or
    ``None`` (E1, D-AUTHOR §6.2; the build plan's K2 adds ``lessons``)."""
    if not isinstance(block, dict):
        return "decision.skill must be a mapping of name, why, lessons"
    unknown = sorted(str(k) for k in block if k not in ("name", "why", "lessons", "renamed_from"))
    if unknown:
        return (
            f"decision.skill has unknown key(s) {unknown}; allowed: "
            "['lessons', 'name', 'renamed_from', 'why']"
        )
    name = block.get("name")
    if not isinstance(name, str) or not _SKILL_NAME_RE.match(name):
        return f"decision.skill.name must be a kebab-case skill name, got {name!r}"
    why = block.get("why")
    if not isinstance(why, str) or not why.strip():
        return "decision.skill.why is required text"
    if "renamed_from" in block:
        old = block.get("renamed_from")
        if not isinstance(old, str) or not _SKILL_NAME_RE.match(old) or old == name:
            return (
                "decision.skill.renamed_from must be the kebab-case name the skill has now, "
                f"other than decision.skill.name, got {old!r}"
            )
    lessons = block.get("lessons")
    if lessons is not None and (
        not isinstance(lessons, list)
        or not all(isinstance(r, str) and _RECORD_ID_RE.match(r) for r in lessons)
    ):
        return "decision.skill.lessons must be a list of lrn-... ids"
    return None


def _skill_proposal_problem(decision: dict, records: list[str]) -> str | None:
    """What a ``parked_reason: skill-proposal`` case lacks, or ``None``
    (S-107; the skill-writing plan's §4.0 case shape:
    "`parked_reason: skill-proposal` requires `decision.skill`"). Called
    after :func:`_skill_problem` has checked the block's shape.

    The proposal names every lesson the skill would hold, and that list
    includes each lesson of the case's own ``records``: a lesson parked as
    part of a proposed skill that the proposal leaves out would be held for
    the overseer with nothing in the case asking about it. The list may
    also name lessons outside ``records`` (placed lessons the steward does
    not decide); they are part of the proposal, and the hold covers only
    the case's ``records``, as for every parked case."""
    block = decision.get("skill")
    if block is None:
        return (
            f"parked_reason {SKILL_PROPOSAL_REASON} needs decision.skill: "
            "{name, why, lessons} -- the skill you propose, why, and every lesson it would hold"
        )
    lessons = block.get("lessons") if isinstance(block, dict) else None
    if not lessons:
        return (
            f"decision.skill.lessons is required on a {SKILL_PROPOSAL_REASON} case: "
            "every lesson the proposed skill would hold"
        )
    missing = [rid for rid in records if rid not in lessons]
    if missing:
        return (
            "decision.skill.lessons must name every lesson in the case's records; "
            f"it leaves out {missing}"
        )
    return None


def rewrite_required_problem(case_data: dict, items: object, *, label: str = "case") -> str | None:
    """Why a runner refuses this case, or ``None`` (E1, D-AUTHOR §6.2
    "required on a case with a `replace` item"): a case whose sheet carries
    a ``replace`` line must account for the old text in
    ``decision.rewrite``. Pure; the case writer cannot see the sheet, so the
    runner that holds both (the steward's stage check, the overseer's pair
    loop) asks this. A parked case is never applied, so it is never asked."""
    if case_data.get("kind") == "parked":
        return None
    replaced = [
        str(item.get("id")) for item in (items if isinstance(items, list) else [])
        if isinstance(item, dict) and item.get("verb") == "replace"
    ]
    if not replaced:
        return None
    decision = case_data.get("decision")
    block = decision.get("rewrite") if isinstance(decision, dict) else None
    if block is None:
        return (
            f"{label}: replaces {sorted(set(replaced))}, which needs decision.rewrite: "
            "account for every idea of the old text (loaded, context, field:<name>, "
            "or dropped with a why)"
        )
    problem = _rewrite_problem(block)
    return f"{label}: {problem}" if problem is not None else None


def replace_records_problem(case_data: dict, items: object, *, label: str = "case") -> str | None:
    """Why a runner refuses this case, or ``None`` (E3b, the E1 gate's R1
    item 3): every lesson a ``replace`` line changes -- its own id and each
    ``also`` id -- must be among the case's ``records``. Without it a case
    on A could retire B, and no case would name B (its only trace the
    ``supersede`` commit). With the steward's coverage rule (each record has
    an item, an ``also`` id counting as one) a merge case's ``records`` is
    exactly ``{id} | also``. Pure; asked by the steward's stage check and
    the overseer's pair loop, beside :func:`rewrite_required_problem`.

    E3b fold (gate D2): a parked case is never applied, so -- like every
    other pair rule (`rewrite_required_problem`, `always_loaded.route_problem`,
    the steward's placed-lesson rule) -- it is not asked. The steward's
    method has it park "a pending one should fold into a placed one" with
    the merge as its tentative sheet, and the placed lesson is usually not
    an input it may name in `records`."""
    if case_data.get("kind") == "parked":
        return None
    records = case_data.get("records")
    named = {str(rid) for rid in records} if isinstance(records, list) else set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("verb") != "replace":
            continue
        also = item.get("also")
        changed = [item.get("id"), *(also if isinstance(also, list) else [])]
        missing = [str(rid) for rid in changed if str(rid) not in named]
        if missing:
            return (
                f"{label}: replace {item.get('id')} changes {missing}, which the case's "
                "records do not name -- a case names every lesson its sheet replaces or "
                "merges (the line's id and each id in also)"
            )
    return None


def replace_items_problem(case_data: dict, items: object, *, label: str = "case") -> str | None:
    """The two runner checks of a case's ``replace`` lines, in order: the
    records (:func:`replace_records_problem`), then the rewrite account
    (:func:`rewrite_required_problem`). ``None`` when both pass."""
    return replace_records_problem(case_data, items, label=label) or rewrite_required_problem(
        case_data, items, label=label
    )


def _decision_block_texts(decision: dict) -> list[str]:
    """Every free text of the E1 blocks, for the secret scan and the
    heading refusal (the ``always_loaded`` pattern)."""
    out: list[str] = []
    rewrite = decision.get("rewrite")
    if isinstance(rewrite, dict):
        for idea in rewrite.get("ideas") or []:
            if isinstance(idea, dict):
                out += [str(idea[k]) for k in ("idea", "now", "why") if idea.get(k) is not None]
    skill = decision.get("skill")
    if isinstance(skill, dict):
        out += [str(skill[k]) for k in ("name", "why") if skill.get(k) is not None]
        out += [str(r) for r in skill.get("lessons") or []]
    return out


def _render_dependencies(deps: dict) -> str:
    return (
        "## Dependencies\n"
        f"- statements: {_fmt_list(deps.get('statements') or [])}\n"
        f"- user_model: {_fmt_list(deps.get('user_model') or [])}\n"
        f"- conditions: {_fmt_list(deps.get('conditions') or [])}\n"
        f"- capabilities: {_fmt_list(deps.get('capabilities') or [])}\n"
    )


def _render_frozen(records: list[str], scope: str, question: str, trigger: str,
                    evidence: list[dict], decision: dict, deps: dict) -> str:
    return (
        _render_identity(records, scope, question, trigger)
        + "\n"
        + _render_evidence(evidence)
        + "\n"
        + _render_decision(decision)
        + "\n"
        + _render_dependencies(deps).rstrip("\n")
    )


def _parse_sections(body: str) -> dict[str, str]:
    """heading -> its content text (without the '## Heading' line
    itself), for exactly the six known fixed headings, in `_SECTION_ORDER`
    (D-i). Uses :func:`_locate_headings`'s POSITIONAL search — each
    heading's content runs from the end of its own heading line to the
    START of the NEXT heading's match (found by the ordered search, not
    by a dict keyed on heading NAME, which is what let a second
    occurrence of the same heading name silently overwrite the first —
    B3)."""
    matches = _locate_headings(body)
    out: dict[str, str] = {}
    for i, (heading, m) in enumerate(matches):
        start = m.end()
        end = matches[i + 1][1].start() if i + 1 < len(matches) else len(body)
        out[heading] = body[start:end].rstrip("\n")
    return out


# --------------------------------------------------------------- record


@dataclass(frozen=True)
class CaseFields:
    """What :func:`check_case_data` validated, for :func:`record` to render."""

    kind: str
    trigger: str
    outcome: str
    records: list[str]
    scope: str
    question: str
    supersedes: Any
    parked_for: Any
    parked_reason: Any
    evidence: list
    decision: dict
    deps: dict


def check_case_data(data: dict, *, withhold_spans: bool = False) -> CaseFields:
    """Every rule :func:`record` enforces on a stage's content before it
    writes anything: the closed sets and required fields, the secret scan of
    every free-text field, and the heading refusal (D-i). Raises
    :class:`CaseError` (or :class:`CaseUsageError`) with the same message
    `record` would. The ONE copy of these rules: the steward's runner also
    calls it on each staged case, so a violation reaches the model while its
    repair turn can still fix it (2026-09-26). ``withhold_spans`` replaces a
    secret hit's matched text with ``[withheld]`` in the message, for a
    caller that shows or commits it."""
    kind = data.get("kind")
    if kind not in KINDS:
        raise CaseUsageError(f"case record: kind must be one of {sorted(KINDS)}, got {kind!r}")
    trigger = data.get("trigger")
    if trigger not in TRIGGERS:
        raise CaseUsageError(f"case record: trigger must be one of {sorted(TRIGGERS)}, got {trigger!r}")
    outcome = data.get("outcome")
    if outcome not in OUTCOMES:
        raise CaseUsageError(f"case record: outcome must be one of {sorted(OUTCOMES)}, got {outcome!r}")
    records_field = data.get("records")
    if not isinstance(records_field, list) or not records_field or not all(
        isinstance(r, str) and _RECORD_ID_RE.match(r) for r in records_field
    ):
        raise CaseUsageError("case record: records must be a non-empty list of lrn-... ids")
    scope = data.get("scope")
    if not isinstance(scope, str) or not scope.strip():
        raise CaseUsageError("case record: scope is required")
    question = data.get("question")
    if not isinstance(question, str) or not question.strip():
        raise CaseUsageError("case record: question is required")

    supersedes = data.get("supersedes")
    if supersedes is not None and not CASE_ID_RE.match(str(supersedes)):
        raise CaseUsageError(f"case record: supersedes malformed: {supersedes!r}")

    parked_for = data.get("parked_for")
    parked_reason = data.get("parked_reason")
    if kind == "parked":
        if parked_for != "overseer":
            raise CaseError(
                "case record: a parked case's parked_for is always 'overseer' "
                "(the steward never parks for a human)"
            )
        if parked_reason not in PARKED_REASONS:
            raise CaseUsageError(
                f"case record: parked_reason must be one of {sorted(PARKED_REASONS)}, "
                f"got {parked_reason!r}"
            )
        if outcome != "parked":
            raise CaseError("case record: kind: parked requires outcome: parked")
    else:
        if parked_for is not None or parked_reason is not None:
            raise CaseUsageError(
                "case record: parked_for/parked_reason are only set when kind: parked"
            )

    evidence = data.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        raise CaseUsageError("case record: evidence must be a non-empty list")
    for item in evidence:
        if not isinstance(item, dict) or not item.get("ref") or not item.get("quote"):
            raise CaseUsageError("case record: every evidence item needs ref + quote")

    decision = data.get("decision")
    if not isinstance(decision, dict) or not decision.get("because"):
        raise CaseUsageError("case record: decision.because is required")
    unknown_decision = sorted(str(key) for key in decision if key not in DECISION_KEYS)
    if unknown_decision:
        # E1 (SP-E): refused by name, never accepted and silently dropped.
        raise CaseUsageError(
            f"case record: decision has unknown key(s) {unknown_decision}; "
            f"allowed: {sorted(DECISION_KEYS)}"
        )
    for key, problem_of in (("rewrite", _rewrite_problem), ("skill", _skill_problem)):
        if decision.get(key) is not None:
            problem = problem_of(decision[key])
            if problem is not None:
                raise CaseUsageError(f"case record: {problem}")
    if parked_reason == SKILL_PROPOSAL_REASON:
        # S-107: a skill proposal carries the skill.
        problem = _skill_proposal_problem(decision, list(records_field))
        if problem is not None:
            raise CaseUsageError(f"case record: {problem}")
    confidence = decision.get("confidence")
    if confidence not in CONFIDENCE_VALUES:
        raise CaseUsageError(
            f"case record: decision.confidence must be one of {sorted(CONFIDENCE_VALUES)}, "
            f"got {confidence!r}"
        )
    what_would_change = decision.get("what_would_change") or []
    if not isinstance(what_would_change, list):
        raise CaseUsageError("case record: decision.what_would_change must be a list")
    if decision.get(always_loaded.DECISION_KEY) is not None:
        shape = always_loaded.check_block_shape(decision[always_loaded.DECISION_KEY])
        if shape is not None:
            raise CaseUsageError(f"case record: {shape}")

    deps = data.get("dependencies") or {}
    if not isinstance(deps, dict):
        raise CaseUsageError("case record: dependencies must be a mapping")
    for key in ("statements", "user_model", "conditions", "capabilities"):
        val = deps.get(key) or []
        if not isinstance(val, list) or not all(isinstance(v, str) for v in val):
            raise CaseUsageError(f"case record: dependencies.{key} must be a list of strings")

    # Secret scan EVERY free-text field BEFORE any write (02 §3a.2:
    # "secret-scan every free-text field with scan.scan"; B2: the
    # original scan missed `scope`, `decision.verb`, `decision.
    # covered_by`, every evidence `ref`, and the dependency strings).
    # Scans the STAGE's inputs, never the rendered file — the rendered
    # frontmatter carries `decided_sha256`, a 64-char hex string that
    # would trip the scanner's own high-entropy-hex rule (>=48 chars) if
    # it were ever fed back through this same scan.
    free_texts = [scope, question, str(decision.get("because"))]
    if decision.get("verb") is not None:
        free_texts.append(str(decision["verb"]))
    if decision.get("covered_by") is not None:
        free_texts.append(str(decision["covered_by"]))
    free_texts += [str(b) for b in what_would_change]
    free_texts += always_loaded.block_texts(decision.get(always_loaded.DECISION_KEY))
    free_texts += _decision_block_texts(decision)
    for item in evidence:
        free_texts.append(str(item.get("ref", "")))
        free_texts.append(str(item.get("quote", "")))
    for key in ("statements", "user_model", "conditions", "capabilities"):
        free_texts += [str(v) for v in (deps.get(key) or [])]
    # Gate r2 S6: `run_id` reaches the committed frontmatter unscanned —
    # an identifier string like every other one B2 already covers
    # (`evidence[].ref`, the dependency id lists).
    if data.get("run_id") is not None:
        free_texts.append(str(data["run_id"]))
    _scan_or_refuse(free_texts, withhold_spans=withhold_spans)
    # D-i / B3 / S4: refuse a heading-shaped line in ANY of the same
    # free-text fields, before it can ever be rendered into the file.
    _refuse_headings(free_texts)
    return CaseFields(
        kind=kind, trigger=trigger, outcome=outcome, records=list(records_field),
        scope=scope, question=question, supersedes=supersedes,
        parked_for=parked_for, parked_reason=parked_reason, evidence=evidence,
        decision=decision, deps=deps,
    )


def _refuse_steward_case_on_held(
    home: Path,
    records: list[str],
    supersedes: str | None,
    predecessor_records: object,
    predecessor_parked_for: object,
) -> None:
    """S-81 (2026-10-08, the ledger-level fix), checked by :func:`record`
    for a case the steward records, before anything is written. The
    steward may not decide a lesson the overseer holds, so it may not:

    * record a case about one (a decision, a reconsider, or a second
      parked case for a lesson that already waits -- gate S1c R1's
      ``parked.yaml``, model-parked and cap close-out paths alike);
    * supersede the overseer's own open parked case, which closes the
      overseer's question (gate S1c D1); nor
    * supersede any case about a lesson the overseer holds, which consumes
      that case for every lesson it names (D1's second shape, R2).

    The rule the overseer's own successors are held to (its
    ``_validate_successor``) is the mirror: the overseer may supersede
    only a parked case. A re-driven case already in the ledger never
    reaches here (:func:`record` returns its reserved id first). Raises
    :class:`HeldCaseError` from a ``ledger_ops.HeldLessonRefusal``."""
    held = held_lessons(home)
    for record_id in records:
        if record_id in held:
            cause = HeldLessonRefusal(
                held_text(record_id, held[record_id]), record_id=record_id,
                cases=[str(row.get("case")) for row in held[record_id]],
            )
            raise HeldCaseError(f"case record: {cause}") from cause
    if supersedes is None:
        return
    named = [str(rid) for rid in predecessor_records] if isinstance(predecessor_records, list) else []
    if predecessor_parked_for == "overseer":
        cause = HeldLessonRefusal(
            f"{supersedes} is a parked case the overseer has yet to decide; only the "
            "overseer's decision supersedes it",
            record_id=named[0] if named else "", cases=[supersedes],
        )
        raise HeldCaseError(f"case record: {cause}") from cause
    for record_id in named:
        if record_id in held:
            cause = HeldLessonRefusal(
                f"{supersedes} is a case about {record_id}, and "
                + held_text(record_id, held[record_id]),
                record_id=record_id,
                cases=[str(row.get("case")) for row in held[record_id]],
            )
            raise HeldCaseError(f"case record: {cause}") from cause


def record(
    home: Path | str,
    stage_file: Path | str,
    *,
    actor: str,
    reserved_id: str | None = None,
) -> str:
    """Validate a stage file's six parts + closed sets, assign the id,
    secret-scan every free-text field, compute the freeze hash, write,
    commit. Returns the new case id."""
    home = Path(home)
    stage = Path(stage_file)
    if actor not in ACTORS:
        raise CaseUsageError(f"case record: actor must be one of {sorted(ACTORS)}, got {actor!r}")
    if reserved_id is not None and CASE_ID_RE.fullmatch(reserved_id) is None:
        raise CaseUsageError(f"case record: malformed reserved id: {reserved_id!r}")
    try:
        text = stage.read_text(encoding="utf-8")
    except OSError as exc:
        raise CaseUsageError(f"case record: cannot read {stage}: {exc}") from exc
    data = YAML(typ="safe").load(text)
    if not isinstance(data, dict):
        raise CaseUsageError(f"case record: {stage} must be a mapping")

    fields = check_case_data(data)
    kind, trigger, outcome = fields.kind, fields.trigger, fields.outcome
    records_field, scope, question = fields.records, fields.scope, fields.question
    supersedes, parked_for, parked_reason = fields.supersedes, fields.parked_for, fields.parked_reason
    evidence, decision, deps = fields.evidence, fields.decision, fields.deps

    opened_at = chrono.now_iso()
    case_id = reserved_id or _new_case_id(home)

    frozen_text = _render_frozen(records_field, scope, question, trigger, evidence, decision, deps)
    decided_sha256 = _hash_frozen(frozen_text)

    fm: dict[str, Any] = {
        "case": case_id,
        "opened_at": opened_at,
        "actor": actor,
        "run_id": data.get("run_id"),
        "records": list(records_field),
        "kind": kind,
        "trigger": trigger,
        "outcome": outcome,
        "supersedes": supersedes,
        "superseded_by": None,
        "parked_for": parked_for,
        "parked_reason": parked_reason,
        "decided_sha256": decided_sha256,
        "presented": [],
    }

    body = (
        frozen_text
        + _FROZEN_MARKER.rstrip("\n")
        + "\n(none)\n\n## Later observations\n(none)\n"
    )
    file_text = _render_frontmatter(fm) + body

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            if reserved_id is not None:
                committed = _committed_case_for_id(home, reserved_id)
                if committed is not None:
                    existing_path, existing_text = committed
                    try:
                        worktree_text = existing_path.read_text(encoding="utf-8")
                    except OSError as exc:
                        raise CaseError(
                            f"case record: committed reserved case {reserved_id} "
                            f"is unavailable in the worktree: {exc}"
                        ) from exc
                    if worktree_text != existing_text:
                        raise CaseError(
                            f"case record: reserved case {reserved_id} has "
                            "uncommitted incompatible content"
                        )
                    existing_fm, existing_body = _split_frontmatter(existing_text)
                    existing_frozen, _ = _split_frozen(existing_body)
                    same = (
                        existing_fm.get("case") == case_id
                        and existing_fm.get("kind") == kind
                        and existing_fm.get("actor") == actor
                        and existing_fm.get("run_id") == data.get("run_id")
                        and existing_fm.get("trigger") == trigger
                        and existing_fm.get("outcome") == outcome
                        and existing_fm.get("supersedes") == supersedes
                        and existing_fm.get("parked_for") == parked_for
                        and existing_fm.get("parked_reason") == parked_reason
                        and existing_fm.get("decided_sha256") == decided_sha256
                        and _hash_frozen(existing_frozen) == decided_sha256
                    )
                    if same:
                        return case_id
                    raise CaseError(
                        f"case record: reserved id collision for {reserved_id}"
                    )
                uncommitted_matches = sorted(
                    _cases_root(home).glob(f"*/{reserved_id}.md")
                )
                if uncommitted_matches:
                    raise CaseError(
                        f"case record: reserved id collision for {reserved_id} "
                        "outside committed truth"
                    )
            month = _ensure_case_dirs(home, opened_at)
            path = month / f"{case_id}.md"

            # Astra 9 / item 7: validate the predecessor BEFORE writing
            # anything — a refused `supersedes` (unknown id, tampered
            # predecessor, already superseded) used to leave a complete,
            # valid-hash new case file on disk with no commit ever
            # landing for it (a readable phantom case). Nothing is
            # written until every check below has passed.
            supersedes_path: Path | None = None
            sup_fm: dict | None = None
            sup_body: str | None = None
            if supersedes is not None:
                supersedes_path = _case_path_for_id(home, str(supersedes))
                sup_text = _read_case_file(supersedes_path)
                sup_fm, sup_body = _split_frontmatter(sup_text)
                frozen_sup, _rest_sup = _split_frozen(sup_body)
                if _hash_frozen(frozen_sup) != sup_fm.get("decided_sha256"):
                    raise CaseError(
                        f"case record: supersedes {supersedes} failed its "
                        "freeze-hash check — refusing to chain a successor "
                        "onto a tampered case"
                    )
                if sup_fm.get("superseded_by"):
                    raise CaseError(
                        f"case record: {supersedes} is already superseded by "
                        f"{sup_fm['superseded_by']}"
                    )
            if actor == "steward" or steward_acting_home() is not None:
                _refuse_steward_case_on_held(
                    home, list(records_field), supersedes,
                    sup_fm.get("records") if sup_fm is not None else None,
                    sup_fm.get("parked_for") if sup_fm is not None else None,
                )

            message = f"self-learn: case record {case_id} ({outcome})"

            # Gate r2 S2: a successor + predecessor publication is a
            # second two-file writer, same family as `observe`'s above —
            # bracket it with an intent (opened before the FIRST
            # mutation) so a crash between the two writes rolls the
            # whole transaction forward or back on the next
            # `ledger_write` acquisition, never leaving a successor
            # without its predecessor link (Astra 9's crash leg).
            publication_paths = [path]
            if supersedes_path is not None:
                publication_paths.append(supersedes_path)
            intent = intents.begin(
                home,
                "case-record-supersedes" if supersedes_path is not None else "case-record",
                publication_paths,
                message,
            )

            fsops.atomic_write(path, file_text, fsync=True)
            touched = [path]

            if supersedes_path is not None:
                assert sup_fm is not None and sup_body is not None
                sup_fm["superseded_by"] = case_id
                fsops.atomic_write(
                    supersedes_path, _render_frontmatter(sup_fm) + sup_body, fsync=True
                )
                touched.append(supersedes_path)

            intents.complete(intent)

            sha = gitops.stage_and_commit(home, touched, message, question)
            if sha is None:  # pragma: no cover — never allow_empty here
                raise CaseError("case record: internal — commit produced nothing")
            # The refresh sees both new and superseded case files.
            intents.finish(intent)
            _update_index(home, case_id)
    finally:
        hold.release()

    return case_id


# ------------------------------------------------------------ reconsider


def require_reconsider_predecessor(
    home: Path | str, supersedes: str, record_ids: list[str]
) -> dict:
    """The predecessor half of :func:`require_reconsider_case`: *supersedes*
    names an EXISTING case that passes its own freeze-hash check and covers
    every one of *record_ids* (``record_id in predecessor.records``).
    Returns the predecessor's frontmatter; every refusal is a
    :class:`CaseError`.

    S-76 (2026-10-05): factored out so the overseer's phase B can hold a
    STAGED ``kind: reconsider`` successor -- one that does not exist yet,
    so :func:`require_reconsider_case` cannot be asked about it -- to the
    same coverage that function demands of it at apply time, one copy of
    the rule. A reconsider may correct a case that is not parked (the
    ``lrn-19f82fc5`` chain); what it may not do is name a predecessor that
    is not about the records it re-decides."""
    home = Path(home)
    old_path = _case_path_for_id(home, str(supersedes))
    old_text = _read_case_file(old_path)
    old_fm, old_body = _split_frontmatter(old_text)
    old_frozen, _old_rest = _split_frozen(old_body)
    if _hash_frozen(old_frozen) != old_fm.get("decided_sha256"):
        raise CaseError(
            f"reconsider: {supersedes} failed its freeze-hash check — "
            "refusing to act on a tampered predecessor case"
        )
    for record_id in record_ids:
        if record_id not in (old_fm.get("records") or []):
            raise CaseError(
                f"reconsider: {supersedes} does not cover {record_id} — wrong "
                "record"
            )
    return old_fm


def require_reconsider_case(
    home: Path | str, case_id: str, record_id: str
) -> tuple[dict, dict]:
    """U5's one shared check (`build-u5.md`): used by both
    :func:`self_learn.verbs.reconsider` and the ``reconsider_case``
    widening `reject`/`defer`/`graduate`/`supersede` each gain — every
    raise here is a :class:`CaseError`, which every verb call site wraps
    into a :class:`self_learn.verbs.VerbError` before any lock is taken.

    *case_id* must name an EXISTING case whose ``kind`` is
    ``"reconsider"`` and whose ``supersedes`` names a SECOND existing
    case that itself covers *record_id* (``record_id in
    predecessor.records``); both files must still pass their own
    freeze-hash check.

    This function does **not** write ``superseded_by`` on the
    predecessor — :func:`record` (this module's own case-creation verb)
    already does that, atomically, at the moment the reconsider case
    itself is created (the ``supersedes`` handling above, `record`
    lines ~590-639: predecessor read, freeze-checked, and flipped in the
    SAME commit as the new case). By the time a ``reconsider`` case
    exists at all, its predecessor is therefore already marked — a
    second write through `record`'s own path is refused outright (a
    case is superseded once). What this function checks is that the
    link `record` wrote is the one THIS case actually claims
    (``predecessor.superseded_by == case_id``) — a defensive read, not
    a second writer.

    Returns ``(case_frontmatter, predecessor_frontmatter)`` — the caller
    (``verbs.reconsider``) decides whether ``case_frontmatter["outcome"]``
    is applicable to the record's current status; the callers widening a
    resolution verb only need the existence/kind/coverage checks this
    function already performed to raise."""
    home = Path(home)
    case_path = _case_path_for_id(home, case_id)
    case_text = _read_case_file(case_path)
    case_fm, case_body = _split_frontmatter(case_text)
    frozen, _rest = _split_frozen(case_body)
    if _hash_frozen(frozen) != case_fm.get("decided_sha256"):
        raise CaseError(
            f"reconsider: {case_id} failed its freeze-hash check — "
            "refusing to act on a tampered case"
        )
    if case_fm.get("kind") != "reconsider":
        raise CaseError(
            f"reconsider: {case_id} is kind {case_fm.get('kind')!r}, not "
            "'reconsider' — no case"
        )
    supersedes = case_fm.get("supersedes")
    if not supersedes:
        raise CaseError(
            f"reconsider: {case_id} names no predecessor case (supersedes "
            "is unset) — no case"
        )
    old_fm = require_reconsider_predecessor(home, str(supersedes), [record_id])
    if old_fm.get("superseded_by") != case_id:
        raise CaseError(
            f"reconsider: {supersedes}'s superseded_by is "
            f"{old_fm.get('superseded_by')!r}, not {case_id!r} — the "
            "predecessor link is broken or was superseded by a different "
            "case"
        )
    return case_fm, old_fm


# ----------------------------------------------------------------- show


@dataclass
class CaseView:
    case_id: str
    evidence_only: bool
    frontmatter: dict = field(default_factory=dict)
    sections: dict[str, str] = field(default_factory=dict)

    def to_text(self) -> str:
        # N6: print which view this is — `to_json()` already carries
        # `evidence_only`; the human-readable text used not to say so.
        view_name = "evidence-only (blind)" if self.evidence_only else "full"
        lines = [f"case: {self.case_id}", f"  view: {view_name}"]
        for key in (
            "opened_at", "actor", "run_id", "records", "kind", "trigger",
            "outcome", "supersedes", "superseded_by", "parked_for",
            "parked_reason", "presented",
        ):
            if key in self.frontmatter:
                lines.append(f"  {key}: {self.frontmatter[key]}")
        for heading in _SECTION_ORDER:
            if heading in self.sections:
                lines.append("")
                lines.append(f"## {heading}")
                lines.append(self.sections[heading])
        return "\n".join(lines)

    def to_json(self) -> dict:
        return {
            "case": self.case_id,
            "evidence_only": self.evidence_only,
            "frontmatter": self.frontmatter,
            "sections": self.sections,
        }


#: D-h: the blind view is an ALLOWLIST, not a denylist — the prior
#: denylist (`outcome`/`superseded_by`/`parked_for`/`parked_reason`)
#: let every OTHER frontmatter key leak through, `presented` included.
#: `scope` is not an actual frontmatter key — it is section-1 body
#: text — so it is not listed here; this allowlist is exactly
#: `{case, opened_at, actor, kind, records, supersedes}`, narrower than
#: §3a.2's own four-field denylist (which would also keep `run_id`,
#: `trigger`, `presented`, `decided_sha256`). Gate r2 N3: this drift was
#: resolved by amending 02-schema.md's blind-frontmatter-key sentence
#: to match this allowlist (dropping `scope` from that sentence too,
#: with a parenthetical noting `scope` is section 1's own body text and
#: stays visible), rather than left as an unresolved report note.
_BLIND_FRONTMATTER_ALLOW = frozenset(
    {"case", "opened_at", "actor", "kind", "records", "supersedes"}
)
_BLIND_SECTIONS = ("Identity and scope", "Evidence", "Dependencies")


def show(home: Path | str, case_id: str, *, evidence_only: bool = True) -> CaseView:
    """Two views (§3a.2). This module's OWN keyword default
    (`evidence_only=True`) is the BLIND view; `self-learn case show`
    with no flag is the FULL view (the CLI's own `args.evidence_only`
    argparse default is `False` — see `cli._add_case_parser`). The blind
    view is an allowlist (D-h): frontmatter `case, opened_at, actor,
    kind, records, supersedes` only, sections 1/2/4 only.
    `evidence_only=False` is the full view, everything. Re-verifies the
    freeze hash before returning either view; refuses on mismatch."""
    home = Path(home)
    path = _case_path_for_id(home, case_id)
    text = _read_case_file(path)
    fm, body = _split_frontmatter(text)
    frozen_text, _rest = _split_frozen(body)
    if _hash_frozen(frozen_text) != fm.get("decided_sha256"):
        raise CaseError(
            f"case show: {case_id} failed its freeze-hash check — sections "
            "1-4 were tampered with or the commit is corrupt; refusing to show it"
        )
    sections = _parse_sections(body)

    if evidence_only:
        fm_view = {k: v for k, v in fm.items() if k in _BLIND_FRONTMATTER_ALLOW}
        sections_view = {h: sections[h] for h in _BLIND_SECTIONS if h in sections}
    else:
        fm_view = dict(fm)
        sections_view = dict(sections)

    return CaseView(case_id=case_id, evidence_only=evidence_only, frontmatter=fm_view, sections=sections_view)


# ------------------------------------------------------------- index


def _index_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / "cases" / "index.json"


def _record_scope_and_bucket(home: Path, record_id: str) -> tuple[str | None, str | None]:
    """O-1 fold r1 (`scope_kind` on the index row): the FIRST cited
    record's controlled `scope` ("user" | "project" | "skill:<name>"),
    bucketed to one of the three coverage-stratum kinds
    (`folds/fold-j0-r1.md` F2), plus the NAME of the bucket the record
    was found in (`ledger.discover_buckets`, matched by the record
    file's own parent-of-parent directory — the same layout
    `find_record_path` walks: ``<bucket.path>/<status>/<id>.md``).

    Read ONCE, here, at index-build time — never re-derived downstream
    (`overseer.population.coverage_update` no longer takes `home` or
    looks up records itself) — so a record deleted AFTER this row was
    cached does not erase the classification a stale-but-not-rebuilt
    index row already carries. `(None, None)` on any failure (record
    missing, corrupt, unreadable): the same "one bad record must never
    hide the whole population" degrade this function's caller already
    uses for `dependency_refs`/`provisional`, never a raise."""
    try:
        path = find_record_path(home, record_id)
        record = Record.from_path(path)
        scope = record.scope
        kind = "skill" if isinstance(scope, str) and scope.startswith("skill:") else scope
        bucket_name = None
        for bucket in discover_buckets(home):
            if path.parent.parent == bucket.path:
                bucket_name = bucket.name
                break
        return kind, bucket_name
    except (LedgerOpsError, RecordError, OSError, UnicodeDecodeError):
        return None, None


def _index_row(path: Path, home: Path) -> dict:
    """One case file -> one index row. S6: the freeze hash is ALWAYS
    re-verified here — the overseer "samples from it and never rereads
    the catalogue" (§3a.2), so a tampered case must never reach that
    surface silently. A hash mismatch (or a structurally malformed body
    — `_parse_sections`/`_split_frozen` can themselves refuse, D-i)
    degrades to `frozen_ok: false` with whatever frontmatter could still
    be read, rather than raising: ONE corrupt case must never hide the
    whole population from `rebuild_index` (exclude-with-flag, per the
    brief's own choice).

    O-1 fold r1: also carries `scope_kind` (user | skill | project,
    `folds/fold-j0-r1.md` F2) and `record_bucket` — both read ONCE here
    from the case's FIRST cited record (`_record_scope_and_bucket`),
    `None` when that record is unreadable. Not yet named in
    `02-schema.md`'s own index-field list (that list predates this
    fold); `overseer.population.coverage_update` depends on
    `scope_kind` and refuses a row that lacks it rather than guessing.

    Gate r2 S4 / Astra 11: the original catch was
    `except CaseError` only — a case whose YAML itself will not parse
    (`_split_frontmatter`'s `_yaml().load(...)`) raised a bare
    `ruamel.yaml` error PAST this function, killing the whole rebuild —
    exactly the population-hiding failure S6/`frozen_ok` exists to
    avoid, just from a different cause. `_split_frontmatter` now raises
    `CaseError` for it, and the fallback row's `case` is the FILENAME STEM (not
    `fm.get("case")`, which is `None` whenever the frontmatter itself
    never parsed) so `_serialize_index`'s sort never sees a `None`. A
    non-UTF-8 case file or a lost-file race degrades the same way
    (:func:`_read_case_file`).

    A header that cannot be read says neither that the case is parked nor
    which lessons it holds, so the row takes the header of the newest
    commit of the file that has a readable one: a damaged parked case keeps
    its hold. With no such commit the row says `unreadable: true`, which
    :func:`tampered_parked` lists. When git could not say, the row is
    `unsettled` too: :func:`_refresh_index` never keeps it as an answer,
    and :func:`_group_holds` never reads it as "holds nothing"."""
    fm: dict = {}
    sections: dict[str, str] = {}
    frozen_ok = False
    unreadable = unsettled = False
    try:
        text = _read_case_file(path)
        fm, body = _split_frontmatter(text)
        frozen_text, _rest = _split_frozen(body)
        if _hash_frozen(frozen_text) == fm.get("decided_sha256"):
            sections = _parse_sections(body)
            frozen_ok = True
    except CaseError:
        if not fm:
            try:
                fm = _committed_header(home, path)
            except (gitops.GitOpsError, OSError, ValueError):
                unsettled = True
            unreadable = not fm

    deps_text = sections.get("Dependencies", "")
    dependency_refs: list[str] = []
    for line in deps_text.splitlines():
        line = line.strip()
        if line.startswith("- statements:") or line.startswith("- user_model:") \
                or line.startswith("- conditions:") or line.startswith("- capabilities:"):
            dependency_refs.extend(_parse_bracket_list(line))
    presented = fm.get("presented") or []
    provisional = fm.get("actor") != "human" and not any(
        p.get("covering") in ("decision", "all") for p in presented
    )
    last_obs_at = None
    for line in sections.get("Later observations", "").splitlines():
        m = re.match(r"^- obs-[0-9a-f]{8} (\S+) ", line.strip())
        if m:
            last_obs_at = m.group(1)
    records_list = list(fm.get("records") or [])
    scope_kind, record_bucket = (
        _record_scope_and_bucket(home, records_list[0]) if records_list else (None, None)
    )
    return {
        "case": fm.get("case") or path.stem,
        "opened_at": fm.get("opened_at"),
        "actor": fm.get("actor"),
        "kind": fm.get("kind"),
        "trigger": fm.get("trigger"),
        "outcome": fm.get("outcome"),
        "records": records_list,
        "supersedes": fm.get("supersedes"),
        "superseded_by": fm.get("superseded_by"),
        "parked_for": fm.get("parked_for"),
        "parked_reason": fm.get("parked_reason"),
        "provisional": provisional,
        "presented_count": len(presented),
        "dependency_refs": dependency_refs,
        "last_observation_at": last_obs_at,
        "frozen_ok": frozen_ok,
        "unreadable": unreadable,
        "unsettled": unsettled,
        "scope_kind": scope_kind,
        "record_bucket": record_bucket,
    }


def _current_row(row: object) -> bool:
    """Whether a cached row has the shape :func:`_index_row` writes now. One
    cached by older code, or damaged, says nothing and is built again."""
    return (
        isinstance(row, dict) and isinstance(row.get("case"), str)
        and isinstance(row.get("records"), list)
        and row.keys() >= {
            "parked_for", "superseded_by", "frozen_ok", "unreadable", "unsettled", "scope_kind",
        }
    )


def _serialize_index(rows: list[dict], stamps: dict, head: str | None, dirty_records: list[str]) -> str:
    # Gate r2 S4: `_index_row` now always fills `case` (filename stem on
    # a parse failure), but this sort stays defensive against a `None`
    # regardless — a `TypeError` here would hide the whole population
    # exactly like the bug this item fixes.
    rows_sorted = sorted(rows, key=lambda r: r.get("case") or "")
    return json.dumps({"cases": rows_sorted, "files": stamps, "head": head, "dirty_records": dirty_records}, indent=2, sort_keys=True) + "\n"


def _load_index(cache_dir: Path) -> list[dict]:
    path = _index_path(cache_dir)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("cases") or [])


def _write_index(cache_dir: Path, rows: list[dict], stamps: dict, head: str | None, dirty_records: list[str]) -> Path:
    path = _index_path(cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, _serialize_index(rows, stamps, head, dirty_records), fsync=True)
    return path


@contextlib.contextmanager
def _index_lock(cache_dir: Path):
    """Astra 6 / item 5: `_update_index` and `rebuild_index` both
    read-modify-write the SAME cache file (`_load_index` then
    `_write_index`); without mutual exclusion, two concurrent writers
    can race and one's upsert is lost. A blocking `flock` on a lockfile
    beside the index — the cache dir's own lock, `worker.py`'s
    established pattern, and NEVER `gitops.commit_lock`: this index is
    `NOT_REPO_TRUTH`, never the ledger."""
    cache_dir = Path(cache_dir)
    lock_path = _index_path(cache_dir).parent / "index.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with locks.open_lock(lock_path, purpose="truncate") as lock_fh:
        lease = locks.acquire(lock_fh.fileno(), path=lock_path, wait=None)
        try:
            yield
        finally:
            lease.release()


def _case_stamps(home: Path) -> dict[str, list[int]]:
    stamps = {}
    for path in _cases_root(home).glob("*/case-*.md"):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue  # concurrent delete; a subsequent read sees its new population
        stamps[path.relative_to(home).as_posix()] = [
            info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
        ]
    return stamps


def _update_index(home: Path, case_id: str) -> Path:
    """Refresh the changed case, its predecessor and any bypassed writes."""
    from . import worker

    cache = worker.cache_dir(home)
    with _index_lock(cache):
        try:
            old = json.loads(_index_path(cache).read_bytes())
        except (OSError, ValueError):
            old = {}
        return _refresh_index(cache, home, old if isinstance(old, dict) else {}, case_id)


def _refresh_index(cache: Path, home: Path, old: dict, changed: str | None = None) -> Path:
    stamps = _case_stamps(home)
    if not stamps:
        return _write_index(cache, [], {}, None, [])
    previous = old.get("files") or {}
    by_id = {r["case"]: r for r in old.get("cases") or [] if _current_row(r)}
    try:
        head = gitops._git(home, "rev-parse", "--verify", "HEAD")
        sha = head.stdout.strip() if head.returncode == 0 else None
        status = gitops._git(home, "status", "--porcelain=v1", "--no-renames", "-z", "--untracked-files=all")
        dirty_records = sorted({
            Path(entry[3:]).stem for entry in status.stdout.split("\0")
            if Path(entry[3:]).name.startswith("lrn-")
        }) if status.returncode == 0 else []
        if status.returncode:
            previous = {}
            sha = None
        # A dirty lesson can be restored to HEAD without changing HEAD.
        changed_records = set(dirty_records).union(old.get("dirty_records") or [])
        if previous:
            # The first cited lesson supplies two derived fields. Its move or
            # edit invalidates every citing row, even when the case didn't move.
            old_head = old.get("head")
            if isinstance(old_head, str) and re.fullmatch(r"[a-f0-9]{40,64}", old_head):
                diff = gitops._git(home, "diff", "--name-only", "--no-renames", "-z", old_head)
                if diff.returncode == 0:
                    changed_records.update(Path(name).stem for name in diff.stdout.split("\0")
                                           if Path(name).name.startswith("lrn-"))
                else:
                    previous = {}
            else:
                previous = {}
    except (gitops.GitOpsError, OSError):
        # Git changes tell us which cached lesson classifications to reuse.
        # A failed lookup can still rebuild every row from the case files.
        sha, dirty_records, changed_records, previous = None, [], set(), {}
    rows = []
    settled = dict(stamps)
    for rel, stamp in stamps.items():
        case_id = Path(rel).stem
        row = by_id.get(case_id)
        if (case_id == changed or stamp != previous.get(rel) or row is None
                or changed_records.intersection(row.get("records") or [])):
            known, row = row, _index_row(home / rel, home)
            if row["unsettled"]:
                # Not an answer: without its stamp the next read asks again.
                # What the last read knew of the case stands until then.
                del settled[rel]
                if known is not None and not known["unreadable"]:
                    row = {**known, "frozen_ok": False, "unsettled": True}
        rows.append(row)
    return _write_index(cache, rows, settled, sha, dirty_records)


def rebuild_index(cache_dir: Path | str, home: Path | str) -> Path:
    """Verify all case files and atomically replace the cache under its own
    lock. The old rows are handed on only as what was last known of a case
    that cannot be read now; without their stamps none is reused."""
    cache = Path(cache_dir)
    with _index_lock(cache):
        try:
            known = _load_index(cache)
        except (OSError, ValueError, AttributeError, TypeError):
            known = []
        return _refresh_index(cache, Path(home), {"cases": known})


# Warm readers can skip the file walk only with positive evidence that no
# case changed. Watch the root (month creation) before its children. Any
# event, including a watch loss or queue overflow, invalidates the scan.
# One descriptor per reading thread; switching ledgers releases the old one.
_case_watch = threading.local()


def _watch_case_files(root: Path, index_stat: os.stat_result) -> bool:
    if not sys.platform.startswith("linux"):
        return False
    try:
        root_stat = root.stat()
    except OSError:
        return False
    signature = (root, root_stat.st_dev, root_stat.st_ino,
                 index_stat.st_dev, index_stat.st_ino, index_stat.st_ctime_ns)
    previous = getattr(_case_watch, "current", None)
    if previous is not None:
        old_signature, stream, poller = previous
        if old_signature == signature and not poller.poll(0):
            return True
        stream.close()
        _case_watch.current = None
    try:
        import ctypes
        import select

        libc = ctypes.CDLL(None)
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd < 0:
            return False
        stream = os.fdopen(fd, "rb", buffering=0)
        # modify, attrib, close-write, moves, creates, deletes, self moves/deletes
        mask = 0x00000FCE
        if libc.inotify_add_watch(fd, os.fsencode(root), mask) >= 0 and all(
            libc.inotify_add_watch(fd, os.fsencode(month), mask) >= 0
            for month in root.iterdir() if month.is_dir()
        ):
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            _case_watch.current = (signature, stream, poller)
        else:
            stream.close()
    except (AttributeError, OSError):
        pass  # no notification support here: use the normal filesystem checks
    return False


def _read_case_rows(cache_dir: Path, home: Path) -> list[dict]:
    path = _index_path(cache_dir)
    try:
        with path.open("rb") as file:
            stat = os.fstat(file.fileno())
            data = json.load(file)
    except FileNotFoundError:
        data = {}
    else:
        rows = data.get("cases") or []
        if (isinstance(data.get("files"), dict) and len(rows) == len(data["files"])
                and all(_current_row(row) for row in rows)):
            if _watch_case_files(_cases_root(home), stat):
                return rows
            fresh = False
            try:
                fresh = data["files"] == _case_stamps(home)
            finally:
                if not fresh:
                    watch = getattr(_case_watch, "current", None)
                    if watch is not None:
                        watch[1].close()
                        _case_watch.current = None
            if fresh:
                return rows
    rebuild_index(cache_dir, home)
    return _load_index(cache_dir)


def list_cases(
    home: Path | str,
    *,
    since: str | None = None,
    provisional: bool | None = None,
    parked_for: str | None = None,
    parked_reason: str | None = None,
    record_id: str | None = None,
    only_ok: bool = False,
) -> list[dict]:
    """Query the index (rebuilding it first when stale — item 5 — not
    only when it is missing; every writer also keeps it current via
    incremental upserts). `only_ok`: S6 — when true, excludes rows whose
    freeze hash failed re-verification (`frozen_ok: false`); every row
    always CARRIES `frozen_ok` regardless."""
    from . import worker

    home = Path(home)
    cache_dir = worker.cache_dir(home)
    rows = _read_case_rows(cache_dir, home)
    if only_ok:
        rows = [r for r in rows if r.get("frozen_ok", True)]
    if since is not None:
        rows = [r for r in rows if (r.get("opened_at") or "") >= since]
    if provisional is not None:
        rows = [r for r in rows if bool(r.get("provisional")) == provisional]
    if parked_for is not None:
        rows = [r for r in rows if r.get("parked_for") == parked_for]
    if parked_reason is not None:
        rows = [r for r in rows if r.get("parked_reason") == parked_reason]
    if record_id is not None:
        rows = [r for r in rows if record_id in (r.get("records") or [])]
    return sorted(rows, key=lambda r: r["case"])


def awaiting_overseer(home: Path | str) -> list[dict]:
    """The parked cases the overseer has not yet decided: parked for it,
    intact (``only_ok``), and not superseded. The ONE definition both the
    overseer's queue (`overseer.run`) and the steward's hold
    (:func:`held_lessons`) read, so the two can never disagree about which
    lessons the overseer holds (S-81, 2026-10-08)."""
    return [
        row for row in list_cases(home, parked_for="overseer", only_ok=True)
        if not row.get("superseded_by")
    ]


def tampered_parked(home: Path | str) -> list[dict]:
    """S-81 (gate S1c R4): the parked cases for the overseer, not
    superseded, whose file fails its freeze-hash check (``frozen_ok:
    false``). :func:`awaiting_overseer` leaves them out -- the overseer
    cannot decide a case it cannot trust, and the case writer refuses to
    supersede one -- so before this nothing held their lessons and nothing
    said so: the steward decided the lesson as if it had never been
    parked. Now the hold keeps them (:func:`held_lessons`), and the
    steward names them in its brief and tells the user once
    (`steward._tell_tampered_holds`): only a person can repair the file.

    A case whose header no longer parses is judged by its last readable
    committed header (:func:`_index_row`). One with none (``unreadable``)
    is listed too: nothing says it was not parked."""
    return [
        row for row in list_cases(home)
        if (row.get("parked_for") == "overseer" or row.get("unreadable"))
        and row.get("frozen_ok") is False and not row.get("superseded_by")
    ]


def held_lessons(home: Path | str) -> dict[str, list[dict]]:
    """S-81: every lesson a case :func:`awaiting_overseer` names, with
    those cases. The overseer holds such a lesson: the steward selects it
    for no decision and refuses any sheet line on it, and may only add a
    note to its case (the user's words, 2026-10-08). The hold lifts when
    the overseer's decision supersedes the case. Whoever parked the case
    -- the steward, its runner or a person -- the lesson is held alike.

    Gate S1c R4: a parked case whose file fails its freeze-hash check
    (:func:`tampered_parked`) holds its lessons too -- fail closed, never
    "hidden from both sides": the overseer's queue leaves it out, so the
    steward must not take its lessons over unannounced. Its rows carry
    ``frozen_ok: false``, which the held sentence names.

    Raises :class:`gitops.GitOpsError` when git could not say which lessons
    a damaged case holds: a hold ends only on positive knowledge, so nobody
    decides until the next read finds out."""
    return _group_holds([*awaiting_overseer(home), *tampered_parked(home)])


def holds_from_rows(rows: list[dict]) -> dict[str, list[dict]]:
    """Group a single snapshot, including damaged open cases that still hold lessons."""
    return _group_holds([
        r for r in rows
        if (r.get("parked_for") == "overseer" or r.get("unreadable")) and not r.get("superseded_by")
    ])


def _group_holds(rows: list[dict]) -> dict[str, list[dict]]:
    held: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("unreadable") and row.get("unsettled"):
            raise gitops.GitOpsError(
                f"case {row.get('case')}: its header cannot be read and git did not answer what "
                "it was, so the lessons it may hold are not known; nothing was changed, try again"
            )
        for record_id in row.get("records") or []:
            held.setdefault(str(record_id), []).append(row)
    return held


# -------------------------------------------------------------- receipt

#: Fold r1 (F1): a receipt line's KEY is ``(sheet sha256 short, item
#: index)`` -- parsed back out of the rendered line text itself, since
#: the Application section is the only place a prior run's identity
#: survives (there is no second, structured store). ``item=0`` is F8's
#: whole-sheet-refusal shape (a sheet the preflight stopped before any
#: item ever dispatched). A line with no parseable key (hand-written
#: text, or a receipt predating this format) has nothing to match and
#: is preserved verbatim by :func:`_merge_receipt_lines` below -- never
#: dropped.
_RECEIPT_ITEM_KEY_RE = re.compile(r"sheet=\S*#([0-9a-f]{6,64}) item=(\d+) ")
_RECEIPT_REFUSAL_KEY_RE = re.compile(r"sheet=\S*#([0-9a-f]{6,64}) refused before item 1:")


def _receipt_line_key(line: str) -> tuple[str, int] | None:
    m = _RECEIPT_ITEM_KEY_RE.search(line)
    if m is not None:
        return (m.group(1), int(m.group(2)))
    m = _RECEIPT_REFUSAL_KEY_RE.search(line)
    if m is not None:
        return (m.group(1), 0)
    return None


def _merge_receipt_lines(
    existing_lines: list[str], new_by_key: dict[tuple[str, int], str]
) -> list[str]:
    """F1: receipts are keyed, never appended blindly. A key already
    present among *existing_lines* gets the NEW rendering in its OLD
    position (a re-run of the SAME sheet — same ``sheet_sha`` — REPLACES
    that item's line, whatever its previous state was: this is what
    makes a pre-applied item's missing line reappear, a refused item's
    re-run stop duplicating, and a failed receipt's retry repair the
    gap, all the SAME mechanism). A key not yet present is appended, in
    item order — which is also what makes "a different sheet against
    the same case adds its own block" true: every line from a
    differently-CONTENTED sheet carries a different ``sheet_sha``, so
    none of them match an existing key and they land together at the
    end. A line whose key cannot be parsed (pre-fold-r1 text, or a
    hand-edit) is preserved exactly, never dropped."""
    out: list[str] = []
    seen: set[tuple[str, int]] = set()
    for ln in existing_lines:
        key = _receipt_line_key(ln)
        if key is not None and key in new_by_key:
            out.append(new_by_key[key])
            seen.add(key)
        else:
            out.append(ln)
    for key in sorted(new_by_key, key=lambda k: k[1]):
        if key not in seen:
            out.append(new_by_key[key])
    return out


def receipt(home: Path | str, case_id: str, batch_result: dict) -> str:
    """Append (fold r1: MERGE — see :func:`_merge_receipt_lines`) the
    Application section from a batch result (§3a.2 section 5) — one
    line per sheet item, including `already-applied` and `not-attempted`
    for items after `stopped_at`, plus a `stopped` line for the one item
    that actually halted the sheet. Never edits the frozen sections 1-4;
    refuses if they were tampered with. N1: no `by` parameter — §3a.2's
    section-5 line format carries no actor, so this never stored it
    (probe confirmed `by` never reached the file); the dead parameter is
    gone.

    *batch_result* shape (`batch.run()`'s own `to_json()["items"]`/
    `.summary` shape, threaded straight through by `cli._cmd_batch`):

        {"sheet": "01.yaml", "sheet_sha": "<8-hex, optional>",
         "at": "<iso, optional>", "stopped_at": <int|None>,
         "code": <int, only used if stopped_at>, "stop_message": "<str,
         optional — F8's whole-sheet-refusal reason>",
         "items": [{"n": 1, "id": "lrn-...", "verb": "reject",
                     "state": "applied", "rc": 0}, ...]}

    ``sheet_sha`` defaults to a hash of the bare ``sheet`` name when
    absent (every pre-existing direct caller — this module's own test
    suite included) so the keying below always has an identity to work
    with. Fold r1 (F8): ``items: []`` (or absent) renders ONE line
    instead of none — the whole-sheet-refusal shape, keyed ``(sheet_sha,
    0)`` — rather than silently writing nothing, which the OLD zero-item
    path did (and which then hit a dead "commit produced nothing" guard
    the moment nothing had genuinely changed; gate-u3-r1.md F8/probe5).
    Otherwise: every item with ``n <= stopped_at`` (or every item, when
    ``stopped_at`` is None) renders from its own `state`/`rc`; every item
    with ``n > stopped_at`` renders `not-attempted (stopped_at=N, code C)`
    regardless of any state field present — the tail loop that does this
    is exactly what mutation check (d) pins."""
    home = Path(home)
    path = _case_path_for_id(home, case_id)

    at = batch_result.get("at") or chrono.now_iso()
    sheet = batch_result.get("sheet", "")
    sheet_sha = batch_result.get("sheet_sha") or hashlib.sha256(
        sheet.encode("utf-8")
    ).hexdigest()[:8]
    stopped_at = batch_result.get("stopped_at")
    code = batch_result.get("code")
    items = sorted(batch_result.get("items") or [], key=lambda it: it["n"])

    new_by_key: dict[tuple[str, int], str] = {}
    if not items:
        # F8: the sheet-level preflight refused the WHOLE sheet before
        # item 1 ever dispatched — section 5 still gets a line for it,
        # keyed (sheet_sha, 0).
        reason = batch_result.get("stop_message") or (
            f"refused before item 1 (code {code})"
            if code is not None else "refused before item 1"
        )
        new_by_key[(sheet_sha, 0)] = (
            f"- {at} sheet={sheet}#{sheet_sha} refused before item 1: {reason}"
        )
    else:
        for item in items:
            n = item["n"]
            rid = item["id"]
            verb = item["verb"]
            key = (sheet_sha, n)
            if stopped_at is not None and n > stopped_at:
                new_by_key[key] = (
                    f"- {at} sheet={sheet}#{sheet_sha} item={n} {rid} {verb} → "
                    f"not-attempted (stopped_at={stopped_at}, code {code})"
                )
            else:
                state = item.get("state", "applied")
                rc = item.get("rc", 0)
                warnings = item.get("warnings") or []
                warning_suffix = (
                    f"; warnings: {' | '.join(str(warning) for warning in warnings)}"
                    if warnings else ""
                )
                evidence = item.get("evidence")
                evidence_suffix = (
                    f"; evidence: {evidence}" if evidence is not None else ""
                )
                if state == "unresolved-host":
                    detail = item.get("detail")
                    new_by_key[key] = (
                        f"- {at} sheet={sheet}#{sheet_sha} item={n} {rid} {verb} → "
                        f"unresolved-host: {detail}{warning_suffix}{evidence_suffix}"
                    )
                else:
                    # E1 (D-AUTHOR §2.4): a replace line names the lesson it
                    # made and the line the compiler wrote -- the case's
                    # after-text, rendered by the program, never retyped.
                    detail = item.get("detail")
                    made_suffix = (
                        f"; {' '.join(str(detail).split())}"
                        if verb in ("replace", "restate") and detail
                        and state in ("applied", "already-applied")
                        else ""
                    )
                    new_by_key[key] = (
                        f"- {at} sheet={sheet}#{sheet_sha} item={n} {rid} {verb} → "
                        f"{state} (exit {rc}){made_suffix}{warning_suffix}{evidence_suffix}"
                        f"{_cause_suffix(state, detail)}"
                    )
    new_lines = list(new_by_key.values())

    # B2 (item 2): scan every rendered line before it can reach the
    # committed file — receipt previously scanned nothing at all.
    _scan_or_refuse(new_lines)
    # Gate r2 S1: `record`/`observe` already refuse a heading-shaped
    # line in their own free text (D-i) — `receipt` scanned its lines
    # but never refused one, so a batch-result `verb` containing
    # `"\n\n## Later observations\n..."` could forge an append-only
    # entry. Refused the same way, before anything is written.
    _refuse_headings(new_lines)

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            text = _read_case_file(path)
            fm, body = _split_frontmatter(text)
            frozen_text, _rest = _split_frozen(body)
            if _hash_frozen(frozen_text) != fm.get("decided_sha256"):
                raise CaseError(
                    f"case receipt: {case_id} failed its freeze-hash check — refusing to append"
                )
            sections = _parse_sections(body)
            existing = sections.get("Application", "").strip()
            existing = "" if existing == "(none)" else existing
            existing_lines = [ln for ln in existing.splitlines() if ln.strip()]
            # F1: replace by (sheet_sha, n) key, never append blindly.
            merged_lines = _merge_receipt_lines(existing_lines, new_by_key)
            merged = "\n".join(merged_lines)
            new_body = _rebuild_body(frozen_text, merged or "(none)", sections.get("Later observations", "(none)"))
            new_text = _render_frontmatter(fm) + new_body
            if new_text == text:
                return case_id
            message = f"self-learn: case receipt {case_id} (sheet={sheet})"
            intent = intents.begin(home, "case-receipt", [path], message)
            fsops.atomic_write(path, new_text, fsync=True)
            intents.complete(intent)
            sha = gitops.stage_and_commit(home, [path], message, None)
            if sha is None:  # pragma: no cover — never allow_empty here
                raise CaseError("case receipt: internal — commit produced nothing")
            intents.finish(intent)
            _update_index(home, case_id)
    finally:
        hold.release()
    return case_id


def _rebuild_body(frozen_text: str, application_text: str, later_text: str) -> str:
    later_text = later_text.strip() or "(none)"
    return (
        frozen_text
        + _FROZEN_MARKER.rstrip("\n")
        + "\n"
        + application_text
        + "\n\n## Later observations\n"
        + later_text
        + "\n"
    )


# -------------------------------------------------------------- observe


def _new_obs_id(existing_text: str) -> str:
    for _ in range(64):
        candidate = "obs-" + uuid.uuid4().hex[:8]
        if candidate not in existing_text:
            return candidate
    raise CaseError("case observe: could not allocate a unique observation id")  # pragma: no cover


def observe(
    home: Path | str,
    case_id: str,
    kind: str,
    *,
    text: str,
    by: str,
    ref: str | None = None,
    to: str | None = None,
    covering: str | None = None,
    entries: list[str] | None = None,
    outcome: str | None = None,
    via: str | None = None,
    reserved_id: str | None = None,
    words_by: str | None = None,
) -> str:
    """Append one Later-observations entry (§3a.2 section 6). A
    `presented` observation ALSO writes the frontmatter `presented` entry
    (never a separate flag) and flips every id in `entries`. B1 (item 1):
    every id in `entries` is validated (`user_model._validate_seen`)
    BEFORE anything is written anywhere — raising on the first invalid
    id leaves neither file touched. Gate r2 S2: the case file is then
    written FIRST, then the user-model flip (`user_model._apply_seen`)
    — both writes bracketed by `intents.begin`/`complete`/`finish`
    exactly as `verbs._execute_route`'s collapse path brackets its own
    multi-file writes, inside this same held lock. A CRASH between the
    two writes (after the case file lands, before the user-model flip)
    is recoverable on the next `ledger_write` acquisition: `intents.
    recover` either rolls the transaction all the way forward (both
    files verified at their final content -> one commit) or restores it
    all the way back (both files returned to their pre-observe content)
    — never a flip stranded without its presentation, and never a
    presentation stranded without its flip. The case file's write plus
    the user-model flip land in ONE commit either way
    (`gitops.stage_and_commit(home, touched, ...)`, `touched` naming
    both paths when entries is non-empty).

    D-g: a `presented` observation is refused unless `to == "human"`;
    `via` is required and must be one of `VIA_VALUES` (N4, gate r2 S5).

    A `statement`/`dependency-moved` observation whose `ref` names one of
    the case's own section-4 dependencies is, per §3a.2, supposed to
    mechanically enqueue a `trigger: reconsider` case for the steward's
    next run (`<cache>/steward/reconsider-queue.jsonl`). That queue is
    U5's build (out of scope here per the U2 brief: "no reconsider"); the
    observation itself is recorded correctly, the enqueue side effect is
    NOT implemented — see the `# U5:` marker below.

    A `corrected` observation's commit is signed with its id and with who
    wrote its words (*words_by*, :func:`attribution.words_writer`): the line's
    own `human` is only what the caller typed, and a correction reopens the
    user's decision on their word alone (:func:`correction_writer`)."""
    home = Path(home)
    if kind not in OBSERVE_KINDS:
        raise CaseUsageError(f"case observe: kind must be one of {sorted(OBSERVE_KINDS)}, got {kind!r}")
    if by not in ACTORS:
        raise CaseUsageError(f"case observe: by must be one of {sorted(ACTORS)}, got {by!r}")
    if reserved_id is not None and re.fullmatch(r"obs-[0-9a-f]{8}", reserved_id) is None:
        raise CaseUsageError(
            f"case observe: malformed reserved observation id: {reserved_id!r}"
        )
    entries = list(entries or [])

    if kind == "presented":
        if to is None or covering is None or outcome is None:
            raise CaseUsageError("case observe --kind presented needs --to, --covering, --outcome")
        if to != "human":
            raise CaseError(
                f"case observe: a presented observation must be to='human', got {to!r} (D-g)"
            )
        if covering not in COVERING_VALUES:
            raise CaseUsageError(f"case observe: covering must be one of {sorted(COVERING_VALUES)}, got {covering!r}")
        if outcome not in PRESENTED_OUTCOMES:
            raise CaseUsageError(f"case observe: outcome must be one of {sorted(PRESENTED_OUTCOMES)}, got {outcome!r}")
        # Gate r2 S5 (settled ruling 3): `via` is REQUIRED on a
        # `presented` observation, not merely a member of the closed set
        # when given — `cli.py`'s `--via` stays optional at the argparse
        # layer (conditional-on-`--kind` requirement isn't expressible
        # there), so this is where it is actually enforced, the same way
        # `to`/`covering`/`outcome` are.
        if via is None or via not in VIA_VALUES:
            raise CaseUsageError(f"case observe: via is required on a presented observation and must be one of {sorted(VIA_VALUES)}, got {via!r}")
    elif outcome is not None:
        # N5: a presented-outcome value on any other kind used to be
        # silently discarded (the check above lived only inside the
        # `if kind == "presented":` branch, with no else refusal).
        raise CaseUsageError(
            f"case observe: outcome is only accepted when kind='presented', not {kind!r}"
        )

    # B2 (item 2): scan `text` AND `ref` — the original scanned `text`
    # only. D-i / B3 / S4: refuse a heading-shaped line in either.
    free_texts = [text] + ([ref] if ref is not None else [])
    _scan_or_refuse(free_texts)
    _refuse_headings(free_texts)
    if any(_OBSERVATION_LINE_RE.match(line) for value in free_texts for line in value.splitlines()):
        raise CaseError(
            "case observe: a free-text field contains a line shaped like another "
            "observation — refused, it would read as one"
        )

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            path = _case_path_for_id(home, case_id)
            content = _read_case_file(path)
            fm, body = _split_frontmatter(content)
            frozen_text, _rest = _split_frozen(body)
            if _hash_frozen(frozen_text) != fm.get("decided_sha256"):
                raise CaseError(
                    f"case observe: {case_id} failed its freeze-hash check — refusing to append"
                )
            sections = _parse_sections(body)
            at = chrono.now_iso()
            obs_id = reserved_id or _new_obs_id(content)

            expected_suffix = f"{by} {kind}: {text}"
            if ref is not None:
                expected_suffix += f" (ref: {ref})"
            if reserved_id is not None:
                committed = _committed_case_for_id(home, case_id)
                if committed is None:  # pragma: no cover — path lookup above found it
                    raise CaseError(
                        f"case observe: {case_id} is absent from committed truth"
                    )
                committed_path, committed_text = committed
                if committed_path != path:
                    raise CaseError(
                        f"case observe: committed path mismatch for {case_id}"
                    )
                _, committed_body = _split_frontmatter(committed_text)
                committed_sections = _parse_sections(committed_body)
                reserved_lines = [
                    line
                    for line in committed_sections.get(
                        "Later observations", ""
                    ).splitlines()
                    if line.startswith(f"- {obs_id} ")
                ]
                if len(reserved_lines) > 1:
                    raise CaseError(
                        f"case observe: reserved observation id collision for {obs_id}"
                    )
                if reserved_lines:
                    remainder = reserved_lines[0][len(f"- {obs_id} "):]
                    _timestamp, separator, actual_suffix = remainder.partition(" ")
                    if separator and actual_suffix == expected_suffix:
                        if content != committed_text:
                            raise CaseError(
                                f"case observe: reserved observation {obs_id} "
                                "has uncommitted incompatible content"
                            )
                        return obs_id
                    raise CaseError(
                        f"case observe: reserved observation id collision for {obs_id}"
                    )
                if f"- {obs_id} " in sections.get("Later observations", ""):
                    raise CaseError(
                        f"case observe: reserved observation id collision for {obs_id} "
                        "outside committed truth"
                    )

            line = f"- {obs_id} {at} {by} {kind}: {text}"
            if ref is not None:
                line += f" (ref: {ref})"
            existing_obs = sections.get("Later observations", "").strip()
            existing_obs = "" if existing_obs == "(none)" else existing_obs
            merged_obs = "\n".join(x for x in (existing_obs, line) if x)

            new_body = _rebuild_body(
                frozen_text,
                (sections.get("Application", "(none)").strip() or "(none)"),
                merged_obs,
            )

            touched = [path]
            if kind == "presented":
                presented_list = list(fm.get("presented") or [])
                presented_list.append(
                    {
                        "id": obs_id,
                        "at": at,
                        "to": to,
                        "covering": covering,
                        "entries": list(entries),
                        "outcome": outcome,
                        "via": via,
                    }
                )
                fm = dict(fm)
                fm["presented"] = presented_list

            # B1 (item 1): validate EVERY named entry, inside this SAME
            # lock span, BEFORE anything is written — raises on the
            # FIRST invalid/unknown/ineligible id with NEITHER file
            # touched. `_validate_seen` performs no writes.
            um_fm = um_containers = um_targets = None
            if kind == "presented" and entries:
                um_fm, um_containers, um_targets = user_model._validate_seen(home, entries)

            # Gate r2 S2: bracket the (up to) two-file publication with
            # an intent, opened before the FIRST mutation below, so a
            # crash between the case write and the user-model flip is
            # recoverable rather than stranding one half.
            intent_paths = [path]
            um_path: Path | None = None
            if kind == "presented" and entries:
                um_path = user_model._doc_path(home)
                intent_paths.append(um_path)
            message = f"self-learn: case observe {case_id} ({kind})"
            from . import attribution  # late: only an observation needs it

            # A correction is signed before the case is written, and the
            # intent keeps it: whoever finishes an interrupted one commits
            # the same signature.
            signer = attribution.current_actor()
            signed = None
            if kind == "corrected" and signer in attribution.SHELL_ACTORS:
                signed = (
                    f"{text.rstrip()}\n\nBy: {signer}\nObservation: {obs_id}\n"
                    f"{attribution.WORDS_BY}: {words_by or 'unknown'}"
                )
            intent = intents.begin(
                home,
                "case-observe-presented" if len(intent_paths) > 1 else "case-observe",
                intent_paths,
                message,
                commit_body=signed,
            )

            # The case file is written FIRST (settled ordering) — then
            # the user-model flip, using the already-validated targets.
            fsops.atomic_write(path, _render_frontmatter(fm) + new_body, fsync=True)

            if kind == "presented" and entries:
                assert um_fm is not None and um_containers is not None and um_targets is not None
                written_um_path = user_model._apply_seen(home, um_fm, um_containers, um_targets)
                touched.append(written_um_path)

            # All writes have now landed — ordinary observations and the
            # presented two-file form use the same publication discipline.
            intents.complete(intent)

            # U5: a `statement`/`dependency-moved` observation whose `ref`
            # names a section-4 dependency should enqueue this case for
            # the steward's next `reconsider` run here. Deferred — see
            # docstring.

            sha = gitops.stage_and_commit(home, touched, message, text if signed is None else signed)
            if sha is None:  # pragma: no cover
                raise CaseError("case observe: internal — commit produced nothing")
            intents.finish(intent)
            _update_index(home, case_id)
    finally:
        hold.release()
    return obs_id


def correction_writer(home: Path, case_id: str, observation: str) -> str | None:
    """Who the commit that recorded this `corrected` observation shows wrote
    it: ``human``, ``agent``, or ``None`` when nothing shows it. The line's
    own `human` is only what its caller claimed, and an old case may hold such
    a line inside someone's text. The steward and the page about the user both
    ask here. Raises :class:`gitops.GitOpsError` when git cannot say."""
    from . import attribution  # late, as in `observe`

    for entry in gitops.log_entries(
        home, "--fixed-strings", f"--grep=Observation: {observation}", "--format=%s%x1f%b",
    ):
        subject, _sep, body = entry.partition("\x1f")
        if subject != f"self-learn: case observe {case_id} (corrected)":
            continue
        signed = attribution._final_block(body)[1]
        if signed.get("Observation") != observation:
            continue
        writer = signed.get(attribution.WORDS_BY)
        if writer == "agent" or (writer == "human" and signed.get("By") == "human"):
            return writer
    return None


# ------------------------------------------------------------- refreeze


class RefreezeError(CaseError):
    """``case refreeze`` refused (attention round, design r2 §3.4.8):
    ``exit_code`` 2 for an unknown case or one that is not tampered, 3 when
    no commit holds a frozen part that matches."""

    def __init__(self, message: str, exit_code: int) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def _decode_case(raw: bytes, errors: str = "strict") -> str:
    """Case file bytes as :meth:`Path.read_text` reads them."""
    return raw.decode("utf-8", errors).replace("\r\n", "\n").replace("\r", "\n")


def _text_at(home: Path, rev: str, rel: str) -> str | None:
    """The case file *rel* as commit *rev* holds it, or ``None`` when that
    commit does not have it or holds bytes that are not UTF-8. Read as
    bytes: git's text reader replaces a bad byte on Windows, which would
    make a damaged copy look whole. Raises :class:`gitops.GitOpsError` when
    git fails."""
    shown = gitops._git(home, "show", f"{rev}:{rel}", binary=True)  # noqa: SLF001
    if shown.returncode != 0:
        if gitops._git_ok(home, "ls-tree", "--name-only", rev, "--", rel).stdout.strip():  # noqa: SLF001
            raise gitops.GitOpsError(f"git show of {rel} at {rev[:12]} failed")
        return None  # that commit deleted the file
    try:
        return _decode_case(shown.stdout)
    except UnicodeDecodeError:
        return None


def _frozen_history(home: Path, path: Path) -> Iterator[tuple[str, str, str]]:
    """The case file's committed texts, newest first, as ``(commit, commit
    time, text)`` (``git log`` of its path, then ``git show`` of each, one
    at a time, so a caller that stops early reads no further): a read of
    the ledger's history. A commit whose copy is not UTF-8 is left out.
    Raises :class:`gitops.GitOpsError` when git fails, so an empty history
    always means there is none."""
    rel = path.resolve().relative_to(home.resolve()).as_posix()
    log = gitops._git_ok(  # noqa: SLF001 -- committed case history, read-only
        home, "log", "--format=%H %cI", "--", rel
    ).stdout.splitlines()
    for line in log:
        sha, _sep, when = line.strip().partition(" ")
        if not sha:
            continue
        text = _text_at(home, sha, rel)
        if text is not None:
            yield sha, when, text


def _committed_header(home: Path, path: Path) -> dict:
    """The header of the newest commit of the case file at *path* that has
    a readable one, or ``{}`` when no commit has. Raises
    :class:`gitops.GitOpsError` when git does not answer."""
    for _sha, _when, text in _frozen_history(home, path):
        try:
            return _split_frontmatter(text)[0]
        except CaseError:
            continue
    return {}


def _later_sections(body: str) -> tuple[str, str]:
    """The text under the headings of sections 5 and 6, byte for byte."""
    matches = _locate_headings(body)
    application, later = matches[4][1], matches[5][1]
    return body[application.end():later.start()], body[later.end():]


def _adds_to(own: str, committed: str) -> bool:
    """Whether section text *own* holds the whole of *committed*, line for
    line and first: sections 5 and 6 are only ever added to. ``(none)`` is
    the writer's placeholder for an empty section, not a line of it."""
    kept = [] if committed.strip() in ("", "(none)") else committed.rstrip("\n").split("\n")
    return bool(own.strip()) and own.split("\n")[:len(kept)] == kept


def _marked_section(text: str, heading: str, follows: str | None) -> str | None:
    """The text of section *heading* in a damaged case file, or ``None``
    unless the file marks it beyond doubt: its heading is there once, and
    the next heading is *follows*, there once too -- or, for the last
    section (*follows* ``None``), there is no next heading."""
    def starts(name: str) -> list[int]:
        return [m.end() for m in re.finditer(rf"^## {re.escape(name)}\n", text, re.MULTILINE)]

    start = starts(heading)
    if len(start) != 1:
        return None
    end = _HEADING_LINE_RE.search(text, start[0])
    if follows is None:
        return text[start[0]:] if end is None else None
    closing = starts(follows)
    if end is None or len(closing) != 1 or closing[0] != end.start() + len(f"## {follows}\n"):
        return None
    return text[start[0]:end.start()]


def _restored_case(text: str, fm: dict | None, committed: str) -> str | None:
    """A damaged case file put back: *text* is the file as it is now (bytes
    that are not UTF-8 read with ``surrogateescape``), *fm*
    its header when that still reads, *committed* its newest intact commit.

    One rule: sections 5 and 6 come from *committed*, unless the file marks
    the section beyond doubt (:func:`_marked_section`) and it holds
    everything committed there (:func:`_adds_to`). The result is then read
    back and held to the same rule as a whole; one that fails is dropped
    for *committed* itself, and ``None`` says that fails too."""
    committed_fm, committed_body = _split_frontmatter(committed)
    frozen, _rest = _split_frozen(committed_body)
    application, later = _later_sections(committed_body)

    def choose(heading: str, follows: str | None, section: str) -> str:
        own = _marked_section(text, heading, follows)
        if own is None or not _adds_to(own, section):
            return section
        # `surrogateescape` marks each byte that is not UTF-8
        return section if re.search("[\udc80-\udcff]", own) else own

    def holds(candidate: str) -> bool:
        try:
            new_fm, body = _split_frontmatter(candidate)
            new_frozen, _new_rest = _split_frozen(body)
            new_application, new_later = _later_sections(body)
        except CaseError:
            return False
        return (
            new_frozen == frozen and _hash_frozen(new_frozen) == new_fm.get("decided_sha256")
            and (new_application == application or _adds_to(new_application, application))
            and (new_later == later or _adds_to(new_later, later))
        )

    header = {**(fm or committed_fm), "decided_sha256": _hash_frozen(frozen)}
    rebuilt = (
        _render_frontmatter(header) + frozen
        + "\n\n## Application\n" + choose("Application", "Later observations", application)
        + "## Later observations\n" + choose("Later observations", None, later)
    )
    return next((candidate for candidate in (rebuilt, committed) if holds(candidate)), None)


def _decided_version(home: Path, path: Path) -> tuple[str, str, str, str] | None:
    """The newest commit of the case file at *path* whose own frozen part
    (sections 1-4) matched its own ``decided_sha256``: ``(commit, commit
    time, frozen text, hash)``, or ``None`` when no commit did. The one
    lookup both ``refreeze --restore`` (which puts that text back) and
    :func:`decided_text` (which shows it) use."""
    for sha, when, text in _frozen_history(home, path):
        try:
            old_fm, old_body = _split_frontmatter(text)
            old_frozen, _old_rest = _split_frozen(old_body)
        except (CaseError, ValueError, IndexError):
            continue
        digest = _hash_frozen(old_frozen)
        if digest == old_fm.get("decided_sha256"):
            return sha, when, old_frozen, digest
    return None


#: The most of a decided text :func:`decided_text` returns.
DECIDED_TEXT_MAX_CHARS = 20_000


def decided_text(home: Path | str, case_id: str) -> dict[str, Any] | None:
    """What a case said when it was decided (follow-ups 2 of the attention
    round, gap 1): sections 1-4 -- the frozen part the freeze hash covers --
    from the newest commit whose frozen part matched its own hash, found by
    the same lookup ``refreeze --restore`` uses (:func:`_decided_version`).
    For a ``conflict.case-tampered`` item this is "what was decided" beside
    "what the file says now".

    Read-only: ``git log`` and ``git show`` of the one case file, no lock,
    no write. Every secret-scan hit becomes ``[redacted:<rule>]``
    (:func:`scan.redact`), and the text is cut at
    :data:`DECIDED_TEXT_MAX_CHARS`. Returns ``{case, commit, committed_at,
    decided_sha256, text, truncated, redacted}`` (``redacted`` lists the
    rules that matched), or ``None`` when no commit holds a frozen part
    that matches its own hash. Raises :class:`CaseUsageError` for an
    unknown case, and :class:`gitops.GitOpsError` when git does not answer
    in time."""
    home = Path(home)
    path = _case_path_for_id(home, case_id)
    found = _decided_version(home, path)
    if found is None:
        return None
    sha, when, frozen, digest = found
    text, hits = redact_secrets(frozen)
    truncated = len(text) > DECIDED_TEXT_MAX_CHARS
    if truncated:
        text = text[:DECIDED_TEXT_MAX_CHARS].rstrip() + "…"
    return {
        "case": case_id, "commit": sha, "committed_at": when or None,
        "decided_sha256": digest, "text": text, "truncated": truncated,
        "redacted": sorted({hit.rule for hit in hits}),
    }


def refreeze(home: Path | str, case_id: str, *, keep: bool, note: str | None = None) -> str:
    """``self-learn case refreeze <case-id> --keep|--restore`` (design r2
    §3.4.8): the person's answer to a ``conflict.case-tampered`` item, a
    parked case whose frozen part (sections 1-4) was edited by hand after it
    was decided, so its freeze check (``_hash_frozen(frozen) ==
    decided_sha256``) fails and its lessons are held.

    ``keep`` ("I edited it on purpose") writes the hash of the edited frozen
    part into ``decided_sha256``, so the edit becomes the case's account.
    ``restore`` ("I didn't") puts back the frozen part from the newest commit
    whose own frozen part matched its own ``decided_sha256`` and keeps that
    commit's hash. Lines added since to the application or the later
    observations are kept while the file marks the section beyond doubt and
    holds everything committed there; else that commit's section is put back
    (:func:`_restored_case`). Both run under ``ledger_write`` and commit
    once. Returns the new ``decided_sha256``.

    A file whose header or section headings no longer read cannot be kept
    (:class:`RefreezeError`: an edit self-learn cannot read cannot become
    the case's account). It can be restored; a header that no longer reads
    comes from that same commit. Nothing is written unless the result reads
    as a case that passes its freeze check and lost no committed line. A file that cannot be opened is neither kept nor
    restored: nobody can tell what a restore would overwrite."""
    home = Path(home)
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            try:
                path = _case_path_for_id(home, case_id)
            except CaseUsageError as exc:
                raise RefreezeError(str(exc), 2) from exc
            try:
                raw = path.read_bytes()
            except OSError as exc:
                raise RefreezeError(
                    f"case refreeze: the file of {case_id} cannot be opened "
                    f"({exc.strerror or type(exc).__name__}); nothing was changed", 3,
                ) from exc
            rel = path.resolve().relative_to(home.resolve()).as_posix()
            body, frozen_text = "", ""
            fm: dict | None = None
            damage: Exception | None = None
            try:
                fm, body = _split_frontmatter(_decode_case(raw))
                frozen_text, _rest = _split_frozen(body)
            except (CaseError, UnicodeDecodeError) as exc:
                damage = exc
            if fm is not None and damage is None and _hash_frozen(frozen_text) == fm.get("decided_sha256"):
                raise RefreezeError(
                    f"case refreeze: {case_id} passes its freeze check; there is nothing to "
                    "keep or restore", 2,
                )
            if keep:
                if fm is None or damage is not None:
                    raise RefreezeError(
                        f"case refreeze: the edit of {case_id} cannot be kept, because the file "
                        f"can no longer be read as a case ({damage}). Put its header and its six "
                        "section headings back first, or restore the decided version; nothing "
                        "was changed", 3,
                    ) from damage
                fm["decided_sha256"] = _hash_frozen(frozen_text)
                rendered = _render_frontmatter(fm) + body
                action = "keep"
            else:
                decided = _decided_version(home, path)
                if decided is None:
                    raise RefreezeError(
                        f"case refreeze: no commit of {case_id} holds a frozen part that "
                        "matches its own hash; nothing was changed", 3,
                    )
                restored = _restored_case(
                    _decode_case(raw, "surrogateescape"), fm, _text_at(home, decided[0], rel) or ""
                )
                if restored is None:
                    raise RefreezeError(
                        f"case refreeze: {case_id} could not be put back together from commit "
                        f"{decided[0][:12]}; nothing was changed", 3,
                    )
                rendered = restored
                action = "restore"
            message = f"self-learn: case refreeze {case_id} ({action})"
            decided_hash = str(_split_frontmatter(rendered)[0]["decided_sha256"])
            if _text_at(home, "HEAD", rel) == rendered:
                # The edit was never committed and the restore puts back
                # exactly what HEAD holds: the file is repaired, and there
                # is nothing to commit.
                fsops.atomic_write(path, rendered, fsync=True)
                _update_index(home, case_id)
                return decided_hash
            intent = intents.begin(home, "case-refreeze", [path], message)
            fsops.atomic_write(path, rendered, fsync=True)
            intents.complete(intent)
            gitops.stage_and_commit(home, [path], message, note)
            intents.finish(intent)
            _update_index(home, case_id)
            return decided_hash
    finally:
        hold.release()
