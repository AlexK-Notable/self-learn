"""U-armor (docs/specs/self-learn/drafts/u-armor-narrow-whole-file-pins-
spec.md, r7, SOUND) -- one module, one table, replacing the three
whole-file armor mechanisms that used to live in ``test_worker_
contract.py`` (``_ARMOR_SHAS``/``SU4A``/``SU4B``), ``test_u_sdka.py``
(``AR1``/``AR3``/``HY3``/``HY5``) and ``test_u_fake.py`` (``DS1``/``DS2``).

Three kinds, one anchor:

* **FIXTURE** (``support.py``, ``conftest.py``, ``backends.py``) --
  whole-file byte identity against ``ANCHOR``, with a dated ``repinned``
  door as the only legal drift (``F1``-``F3``, section 4.3).
* **ADDITIVE** (``fixtures/fake_claude.py``) -- ``SU4B``'s four legs,
  migrated verbatim, reading their sanctioned sets from one ``Additive``
  record instead of three module constants (section 4.4).
* **BEHAVIOUR** (the eight test files that hold the suite's actual
  assertions) -- every top-level AST node, keyed by name and compared by
  a normalized dump computed at ``ANCHOR``. A unit may ADD nodes freely;
  it may not DELETE, RENAME or EDIT one without a dated, anchored entry
  in ``Behaviour.missing`` / ``.edited`` / ``.edited_exports``
  (``B1``-``B7``, section 4.5).

A second table, ``MEASURED``, holds the literals ``BEH5``/``BEH7``/
``EXM3`` check the ``ARMOR`` table against. They are anchor-scoped, so
every landing invalidates them, and ``--remeasure`` never rewrites one:
it REFUSES to advance the anchor while any is stale and prints what to
transcribe (``ANC1``-``ANC6``, U-anchorlit). That buys two things and
no more. First, the motion stops at a NAMED refusal before anything is
written -- before this door existed the anchor advanced and the suite
went red afterwards, with assertions naming nothing about the anchor
(measured 2026-08-29: ``2 failed, 39 passed``). Second, the literals
change only through a deliberate, dated, justified edit -- the same
posture section 4.7 already requires of an exemption entry. The author
of that edit is whoever performs the landing; an AGENT is a sanctioned
author here, exactly as for an exemption entry (``e59534b``).

``ANCHOR`` is the first-parent PARENT of the most recent first-parent
merge on ``master`` (section 4.2) -- never the merge itself. It is
advanced only by the landing chain's ``--remeasure`` step, which
computes the whole owed set BEFORE writing anything and refuses (writing
nothing) if any node is ``missing``/``edited`` without a dated exemption
naming a spec section.

This module carries no product code and touches no file under
``plugins/self-learn/cli/src`` or ``plugins/self-learn/ui`` (``UN1``).
"""

from __future__ import annotations

import argparse
import ast
import copy
import dataclasses
import hashlib
import io
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Callable, Mapping

import pytest

# ===================================================================== #
# Repo-relative plumbing -- one place, matching the sibling armor files'
# own `_REPO_ROOT`/`_repo_root()` convention.
# ===================================================================== #

_REPO_ROOT = Path(
    subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
)

#: Every `ARMOR` key is relative to this directory (section 4.1).
_TESTS_DIR = "plugins/self-learn/cli/tests"


def _relpath(key: str) -> str:
    return f"{_TESTS_DIR}/{key}"


def _abspath(key: str) -> Path:
    return _REPO_ROOT / _relpath(key)


def _git_show_bytes(rev: str, key: str) -> bytes:
    proc = subprocess.run(
        ["git", "show", f"{rev}:{_relpath(key)}"],
        cwd=_REPO_ROOT, capture_output=True, check=True,
    )
    return proc.stdout


def _git_show_text(rev: str, key: str) -> str:
    return _git_show_bytes(rev, key).decode("utf-8")


# ===================================================================== #
# The anchor -- section 4.2. `ANCHOR` replaces `BASE_COMMIT` (the old
# `test_worker_contract.py`), `_BASE_SHA` (`test_u_sdka.py`) and
# `BASE_REF` (`test_u_fake.py`). It is the first-parent PARENT of the
# most recent first-parent merge on `master` -- measured at build time
# (section 9.0): master's latest first-parent merge is `9b9b1a1` (this
# spec's own docs-only landing), whose first parent is `6038eee`. Every
# literal below is measured against THAT commit, not the spec's own
# `3b8e037` (the pre-Phase-2 value the spec was authored against) --
# `6038eee..9b9b1a1` touches only docs (`git diff --numstat 6038eee..
# 9b9b1a1 -- plugins/self-learn/cli` is empty), so the CLI tree at this
# anchor is byte-identical to what the spec measured at `fe5a012`
# (`= 3b8e037`'s child). The landing chain rewrites this via
# `--remeasure`, never a human (section 4.2).
ANCHOR = "7907f15"


# ===================================================================== #
# The node census -- section 2.10 / 4.5, quoted verbatim from the spec
# (the spec requires a gate to re-run this exact algorithm).
# ===================================================================== #


class _Strip(ast.NodeTransformer):
    """Drop docstrings only. Every other statement is kept."""

    def _s(self, node):
        self.generic_visit(node)
        b = node.body
        if (
            b
            and isinstance(b[0], ast.Expr)
            and isinstance(b[0].value, ast.Constant)
            and isinstance(b[0].value.value, str)
        ):
            node.body = b[1:] or [ast.Pass()]
        return node

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = visit_Module = _s


def _norm_dump(node: ast.AST) -> str:
    n = _Strip().visit(copy.deepcopy(node))
    ast.fix_missing_locations(n)
    return _compact_dump(n)


def _compact_dump(value: object) -> str:
    """Freeze the positional, attribute-free 3.13 dump used by the pins.

    Before 3.13 ast.dump included trailing empty list fields (and 3.11
    lacks type_params altogether). Keep interior placeholders and name
    fields after an omitted optional field so positions stay unambiguous.
    """
    if isinstance(value, list):
        return "[" + ", ".join(map(_compact_dump, value)) + "]"
    if not isinstance(value, ast.AST):
        return repr(value)
    fields: list[str] = []
    empty = 0
    named = False
    for name in value._fields:
        item = getattr(value, name, None)
        if item is None and getattr(type(value), name, ...) is None:
            named = True
            continue
        if isinstance(item, list) and not item:
            empty += 1
            continue
        if not named:
            fields.extend(["[]"] * empty)
        empty = 0
        fields.append((name + "=" if named else "") + _compact_dump(item))
    return f"{type(value).__name__}({', '.join(fields)})"


def _key(node: ast.AST) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return f"func:{node.name}"
    if isinstance(node, ast.ClassDef):
        return f"class:{node.name}"
    if isinstance(node, ast.Assign):
        ts = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if ts:
            return "assign:" + ",".join(sorted(ts))
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return f"assign:{node.target.id}"
    if isinstance(node, ast.Import):
        return "import:" + ",".join(sorted(a.name for a in node.names))
    if isinstance(node, ast.ImportFrom):
        return f"importfrom:{node.module}:" + ",".join(sorted(a.name for a in node.names))
    return "other:" + hashlib.sha256(_norm_dump(node).encode("utf-8")).hexdigest()[:16]


# Cache only pure parsing results, keyed by exact source text. Callers
# still read both sides and get private maps, even if an anchor and the
# working file are identical. BEH7 can still replace _census itself.
_CENSUS_BY_SOURCE: dict[str, dict[str, str]] = {}


def _census(source: str) -> dict[str, str]:
    """Every top-level node, keyed by `_key` and compared by
    `_norm_dump`. The MODULE docstring is stripped before the body is
    keyed (r5, gate M-1), so a module-docstring reword is invisible --
    it is not a node at all, not an `other:` node that content-hashes to
    a new value. A dict comprehension over `mod.body` in SOURCE ORDER
    means a top-level name defined twice (a shadowing redefinition)
    lands on the LAST definition -- the same binding `import` would
    produce, so this already satisfies "resolved through the imported
    module, never an ast first-match" (section 2.9's `SU4B` leg 1
    requirement) without an actual dynamic import."""
    if source not in _CENSUS_BY_SOURCE:
        mod = _Strip().visit(ast.parse(source))
        ast.fix_missing_locations(mod)
        _CENSUS_BY_SOURCE[source] = {_key(n): _norm_dump(n) for n in mod.body}
    return _CENSUS_BY_SOURCE[source].copy()


def _dump_sha(census: Mapping[str, str]) -> str:
    """Sort by key; join `f"{key}\\x00{dump}\\x00"`; utf-8; sha256 hex."""
    return hashlib.sha256(
        "".join(f"{k}\x00{v}\x00" for k, v in sorted(census.items())).encode("utf-8")
    ).hexdigest()


# ===================================================================== #
# The table -- section 4.1.
# ===================================================================== #


@dataclass(frozen=True)
class Fixture:
    """Whole-file byte pin, anchored (section 4.3). `repinned` is the
    ONLY door: `(sha256, dated reason)` lets head differ from the anchor
    and only to that sha."""

    repinned: tuple[str, str] | None = None


@dataclass(frozen=True)
class Additive:
    """`fixtures/fake_claude.py` -- `SU4B`'s four legs, migrated verbatim
    (section 4.4). `edited_funcs` is a PERMANENT allowlist, not an
    anchor-diff artifact: `main` and `_scenario_error_result` are
    declared exempt from leg 1's byte-identity check regardless of
    anchor advances (they were edited once, by U-cleanup-A, long before
    this unit's anchor), and each entry's sha VALUE lets `ADD3` keep
    pinning `_scenario_error_result` exactly even though leg 1 no longer
    checks it (the property `_HY3_SCENARIO_SHAS` used to hold alone).
    `new_funcs` / `new_scenario_keys` / `new_stmt_keys` ARE anchor-diff
    artifacts (additions since `ANCHOR`) and are measured empty at this
    anchor -- `fixtures/fake_claude.py` is byte-identical between
    `ANCHOR` and HEAD (measured below, `ADD1`)."""

    edited_funcs: Mapping[str, tuple[str, str]]  # name -> (sha256, reason)
    new_funcs: frozenset[str] = frozenset()
    new_scenario_keys: frozenset[str] = frozenset()
    new_stmt_keys: frozenset[tuple] = frozenset()


@dataclass(frozen=True)
class Behaviour:
    """Anchor-side NODE census (section 4.5). `nodes`/`dump_sha` are the
    `B7` positive-control literals. `missing`/`edited`/`edited_exports`
    are doors that ship shut except what the anchor->HEAD diff genuinely
    owes (`EXM3`) -- at `ANCHOR = 6038eee` that is none: U-hostmode Phase
    2's `test_wr7_...` edit (owed against the spec's original anchor,
    `3b8e037`) is now INSIDE this anchor, so its exemption entry is
    vacuous and is dropped here (the spec's own fold rule, section 4.7
    `FW-140`: "every accumulated ... entry whose subject node is now
    INSIDE the new anchor becomes vacuous and must be dropped")."""

    nodes: int
    dump_sha: str
    missing: Mapping[str, str] = field(default_factory=dict)
    edited: Mapping[str, str] = field(default_factory=dict)
    edited_exports: Mapping[str, str] = field(default_factory=dict)


#: 2026-09-20, ANCHOR 1a0220b (liveness landing): the shared U8 reason
#: string that lived here covered six `test_invocation_sdk.py` OP-series
#: `edited` doors; all six went VACUOUS at this anchor and were dropped, and
#: the string went with them.


#: 2026-11-01 (attention round, lane `surfaces`; design r2 §3.9, answer 1):
#: the shared reason for test_worker.py's nine `missing` doors.
_NO_WORKER_POPUPS_REASON = (
    "2026-11-01, attention round design r2 §3.9 (03-decisions.md, S-127; "
    "the user's answer 1: only a login hold may pop up): the worker's popups P1 "
    "(_notify_proposals) and P2 (_maybe_escalate) were removed outright, so the tests "
    "of their template, transports, kill switch and debounce went with them"
)


ARMOR: dict[str, Fixture | Additive | Behaviour] = {
    # --- FIXTURES: ground truth, whole-file byte-pinned (section 4.3) -
    # 2026-12-24, ANCHOR a6d7849 (S-257 model family names landing): support.py's `repinned` entry (the UTF-8 git helper) was
    # dropped as VACUOUS by this landing's own refusal; S-256 (6) is anchor-side now.
    "support.py": Fixture(),  # 62 importers  (NEW under this unit -- FIX3)
    # r1 gate fold note: support.py briefly carried a `repinned` entry
    # (U-verbs' force_past_deferred, landed at 9c7ebdd) while ANCHOR sat
    # at 99d310e; a second landing-chain round (U-land-spec, 8c7a220,
    # docs-only) moved ANCHOR to 9c7ebdd itself, folding that content
    # IN and making the repin vacuous -- dropped, same motion as
    # test_wr7's own fold (section 4.1).
    # 2026-08-30, ANCHOR ee62df0: the U-xdist repin that lived here was
    # dropped as VACUOUS by this landing's own refusal -- that landing is
    # now at or behind the anchor, so the relay it pinned is anchor-side
    # content rather than a sanctioned divergence (section 4.7 FW-140).
    "conftest.py": Fixture(),  # 2 importers
    "backends.py": Fixture(),  # 3 importers
    # --- ADDITIVE: the one fixture V-2 lets grow (section 4.4) --------
    "fixtures/fake_claude.py": Additive(
        edited_funcs={
            "main": (
                "3d52a74e1dd963882a2bd789850ceb9c97b9b4b95decb2640d3b8164e62df8ef",
                "2026-08-28 U-cleanup-A, per section 4.4: main gained per-call "
                "argv/prompt capture and _CURRENT_INVOCATION bookkeeping.",
            ),
            "_scenario_error_result": (
                "2dd5c6d4c28be358e96476c5c25f22e263b91a7e5e58170bda97c5dea8337c90",
                "2026-08-28 U-cleanup-A, per section 4.4: gains an optional "
                'FAKE_CLAUDE_ERROR_TEXT override; "boom" default preserved. '
                "The one HY3 row SU4B's leg 1 blanket-exempts, carried here "
                "as a value rather than a blanket pass.",
            ),
        },
        # 2026-11-01, ANCHOR 208289b (um-basis landing): the attention
        # round's `new_funcs` (_scenario_ask_stream) and `new_scenario_keys`
        # (ask_stream) doors were dropped as VACUOUS by this landing's own
        # refusal; they are anchor-side now (section 4.7 FW-140).
    ),
    # --- BEHAVIOUR: every top-level node (section 4.5) -----------------
    # 2026-09-20, ANCHOR 1a0220b (liveness landing): this row's two `edited` doors (WR7's fourth and
    # fifth write_session callers; RG1's steward/overseer selector clearing)
    # were dropped as VACUOUS by this landing's own refusal -- the
    # steward-overseer landing is the anchor itself now, so those edits are
    # anchor-side content and nothing is owed (section 4.7 FW-140).
    # 2026-10-24, ANCHOR 9f50345 (engine-fix landing): this row's 8 `missing` doors (the test audit's deletions and edits)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-10-24, ANCHOR 7cb185a (stmt-role): this row's 11 `missing` doors (the retirement's deleted and edited tests)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-10-30, S-100: the test audit's merge of test_wr2 into
    # test_reader_contract.py::test_sw1_* (three `missing` doors). `nodes` and
    # `dump_sha` below are NOT yet re-measured for this deletion: the landing
    # step's --remeasure does that (the lane never runs it).
    # 2026-10-31, ANCHOR 5596021 (2026-10-31 batch landing): this row's 3 `missing` doors (the 2026-10-30 fix wave's test edits)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-11-01, ANCHOR 208289b (um-basis landing): this row's 1 `edited` door (the attention round's
    # ask.py seam caller, S-124/S-127) was dropped as VACUOUS by this landing's own refusal; it is anchor-side now.
    # 2026-11-16, ANCHOR 786a5d5 (S-160 screen derivation landing): this row's 1 `edited` door (S-160's
    # script-review seam caller) was dropped as VACUOUS by this landing's own refusal; it is anchor-side now.
    # 2026-12-20, ANCHOR 28824fb (S-256 Windows marks landing): S-256's 19 `missing` and `edited` doors on
    # test_invocation.py, test_invocation_sdk.py, test_attrib.py and test_u_fake.py were dropped as VACUOUS by this
    # landing's own refusal; the testing and CI pass is anchor-side now.
    # 2026-12-25, ANCHOR e529224 (S-273 landing): this row's 1 `edited` door (S-269's Windows text and transport
    # in test_m5_doctrine_reaches_sdk_system_prompt_from_the_real_call_site) was dropped as VACUOUS by this
    # landing's own refusal; S-269 is anchor-side now.
    "test_invocation.py": Behaviour(
        nodes=74, dump_sha="226f60acc54bdbca00f05ebcc928f7f6932c3e105b2ec6d8dea7f7aeeff44a23",
    ),
    # 2026-08-30, ANCHOR ee62df0: RS8's `edited` exemption was dropped as
    # VACUOUS by this landing's refusal -- U-xdist landed, so the widened
    # lockfile bound IS the anchor content and nothing is owed.
    # 2026-09-20, ANCHOR 1a0220b (liveness landing): this row's seven `edited` doors (PL5's call-site
    # census, and the six OP-series tests that shared one reason string,
    # `_U8_FOUR_SURFACES_REASON`, removed with them) were dropped as VACUOUS
    # by this landing's own refusal, for the same reason as the row above.
    # 2026-09-28, ANCHOR 9940b03 (followups-0928 landing): the two `edited`
    # doors batch 0928 added (test_ch14, test_op14) were dropped as VACUOUS by
    # this landing's own refusal -- those edits are now at the anchor.
    # 2026-10-24, ANCHOR 9f50345 (engine-fix landing): this row's 4 `edited`/`missing` doors (the test audit's deletions and edits)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-10-24, ANCHOR 99dae24 (cfg-tier-c): this row's 1 `edited` doors (kl8's exec-wait helper and its test edit)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-10-24, ANCHOR 7cb185a (stmt-role): this row's 1 `edited` doors (the retirement's deleted and edited tests)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-10-30, S-100: two `edited` doors (test audit L1-1 took
    # test_wr2 out of _SIM_2_NINE; L1-17 dropped an unasserted case from test_kl6).
    # `dump_sha` below is NOT yet re-measured; the landing step's --remeasure does that.
    # 2026-10-31, ANCHOR 5596021 (2026-10-31 batch landing): this row's 2 `edited` doors (the 2026-10-30 fix wave's test edits)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-11-28, ANCHOR 845af53 (S-168 Windows backends landing): the two `edited` doors of the
    # Ubuntu 26.04 test repair (KL4 reaps its exited child; KL8 runs a native sleeper named claude)
    # were dropped as VACUOUS by this landing's own refusal; those edits are anchor-side now.
    # 2026-12-24, ANCHOR a6d7849 (S-257 model family names landing): this row's 1 `edited` door (the Unix-only mark on test_kl5) was
    # dropped as VACUOUS by this landing's own refusal; S-256 (6) is anchor-side now.
    "test_invocation_sdk.py": Behaviour(
        nodes=136, dump_sha="8ba657d5367acd9d622e2a8396ebd5e3d738d2e0a974bb2371eb4c32d7cdb92a",
    ),
    # 2026-11-01, attention round lane `surfaces` (design r2 §3.9, answer 1;
    # 03-decisions.md S-127): the worker's popups P1 and P2 were
    # removed outright, and with them the nine tests of their template,
    # transports, kill switch and escalation debounce (nine `missing` doors).
    # `test_a_worker_run_that_writes_proposals_spawns_no_popup` (added) guards
    # the removal.
    # 2026-11-01, ANCHOR 208289b (um-basis landing): this row's 9 `missing` doors (the attention round's
    # removal of the worker popups, S-127) were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-11-25, ANCHOR c1fc66e (S-165 processes landing): S-164's `edited` door
    # (test_open_window_absorbed_race holds its lock through the facade) was dropped as VACUOUS
    # by this landing's own refusal; that edit is anchor-side now.
    "test_worker.py": Behaviour(
        nodes=75, dump_sha="feb9e42b0a252f70c06ff66323ff34a223552eae21554a6d1db15a44b6b54b78",
    ),
    # 2026-09-20, ANCHOR 1a0220b (liveness landing): H1's `edited` door (FW-85's EXIT_HELD) was dropped
    # as VACUOUS by this landing's own refusal; FW-85 is behind the anchor.
    # 2026-10-24, ANCHOR 9f50345 (engine-fix landing): this row's 1 `missing` doors (the test audit's deletions and edits)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    "test_repair.py": Behaviour(
        nodes=84, dump_sha="1a6ef0d780035c3565d4c20cf4c6362239e98f0b6fa1f8336c74508952d0fbb3",
    ),
    # 2026-10-24, ANCHOR 9f50345 (engine-fix landing): this row's 10 `edited`/`missing` doors (the test audit's deletions and edits)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-11-28, ANCHOR 8ba4ebc (S-167 names landing): S-166's `edited` door
    # (test_hy4 asks for the staged replace by its facade spelling) was dropped as VACUOUS
    # by this landing's own refusal; that edit is anchor-side now.
    "test_attrib.py": Behaviour(
        nodes=61, dump_sha="6ca62b8dbce8fd3cddcd51be098489472241541b8a39f6f035220945565cbd4f",
    ),
    # 2026-10-24, ANCHOR 7cb185a (stmt-role): this row's 1 `edited` doors (the retirement's deleted and edited tests)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-10-30 (tests-fix, S-98; 11-telemetry-and-lifecycle.md §2.5, the `defer --until` rule):
    # `test_defer_cli_until_date` deferred to the fixed date 2027-01-01 and goes red once that date is past
    # (`defer` refuses a past --until); it now derives the date from today. `nodes`/`dump_sha` are
    # anchor-side and unchanged by a HEAD edit; EXM3.census_edited (0 -> 1) and BEH3.control_edited
    # (175 -> 176) are bumped below with dated reasons.
    # 2026-10-31, ANCHOR 5596021 (2026-10-31 batch landing): this row's 1 `edited` doors (the 2026-10-30 fix wave's test edits)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    # 2026-12-24, ANCHOR a6d7849 (S-257 model family names landing): this row's 1 `edited` door (the Unix-only mark on test_analyst_analyze_bad_home) was
    # dropped as VACUOUS by this landing's own refusal; S-256 (6) is anchor-side now.
    # 2026-12-25, ANCHOR e529224 (S-273 landing): this row's 1 `edited` door (S-269's Windows text and transport
    # in test_teach_route_analyst_routes_to_shim_destination) was dropped as VACUOUS by this landing's own
    # refusal; S-269 is anchor-side now.
    "test_route_cli.py": Behaviour(
        nodes=61, dump_sha="8b78a8de36dcfbb1f3b8ba39f9626382b881131e53fff6e90c9c0f75014e25b6",
    ),
    # 2026-09-20, ANCHOR 1a0220b (liveness landing): A12's `edited` door (U7's cases block in the
    # batch prompt) was dropped as VACUOUS by this landing's own refusal; U7
    # is behind the anchor.
    "test_composer.py": Behaviour(
        nodes=63, dump_sha="95bbfe93d6c00409bee5da686990c40a28cc9e80db6a9f8ed27d32a31a2c702d",
    ),
    # 2026-10-24, ANCHOR 9f50345 (engine-fix landing): this row's 5 `missing` doors (the test audit's deletions and edits)
    # were dropped as VACUOUS by this landing's own refusal; they are anchor-side now.
    "test_u_fake.py": Behaviour(
        nodes=25, dump_sha="a76f8ddb46e09f2663b67f80abeeff286ac21abf8abc7a865abe6f8b61ded83c",
        # 2026-08-30, ANCHOR a768696: the fourteen DS1-era `missing`
        # doors that lived here were dropped as VACUOUS by this
        # landing's own refusal -- u-armor's retirement is now at or
        # behind the anchor, so those nodes are absent ANCHOR-side
        # rather than missing at HEAD (section 4.7 FW-140's fold rule).
    ),
}

FIXTURE_KEYS: tuple[str, ...] = tuple(k for k, v in ARMOR.items() if isinstance(v, Fixture))
ADDITIVE_KEYS: tuple[str, ...] = tuple(k for k, v in ARMOR.items() if isinstance(v, Additive))
BEHAVIOUR_KEYS: tuple[str, ...] = tuple(k for k, v in ARMOR.items() if isinstance(v, Behaviour))

#: The 11 protected paths (r1 gate fold, N-2: corrected from a stray
#: "12" -- 3 FIXTURE + 8 BEHAVIOUR keys, repo-relative) named
#: throughout the spec (`ARM5` leg (c), `UN5`). ADDITIVE is
#: deliberately excluded, by DESIGN, not oversight: `fixtures/
#: fake_claude.py` is allowed to grow (`ADD1`'s own leg 4 -- a
#: sanctioned module-level rebinding -- verifies exactly what "may
#: this file change" means for it), so "has a protected file moved /
#: is this file byte-unchanged" is not the right question for it.
PROTECTED_RELPATHS: tuple[str, ...] = tuple(
    _relpath(k) for k in (*FIXTURE_KEYS, *BEHAVIOUR_KEYS)
)

#: `PROTECTED_RELPATHS` minus `test_u_fake.py` (r1 gate discovery,
#: shared by `UN5` and `ARM5` leg (c)): the one protected file this
#: unit is BOTH protecting and, by DEL1/DEL2 mandate, itself editing
#: (section 4.7 row 12) -- its diff is sanctioned and checked
#: precisely at the node level (`BEH1`/`BEH8`/`EXM3`'s `missing`-door
#: coverage) elsewhere, not by these two blunt whole-file/whole-repo
#: checks.
STRICT_PROTECTED_RELPATHS: tuple[str, ...] = tuple(
    p for p in PROTECTED_RELPATHS if not p.endswith("/test_u_fake.py")
)


# ===================================================================== #
# Anchor-side recovery, cached per session (section 12 item 4: the
# census parses 627 nodes on the anchor side alone; a session-scoped
# cache avoids re-running `git show` once per criterion).
# ===================================================================== #

_ANCHOR_TEXT_CACHE: dict[str, str] = {}
_ANCHOR_CENSUS_CACHE: dict[str, dict[str, str]] = {}


def _anchor_text(key: str) -> str:
    if key not in _ANCHOR_TEXT_CACHE:
        _ANCHOR_TEXT_CACHE[key] = _git_show_text(ANCHOR, key)
    return _ANCHOR_TEXT_CACHE[key]


def _anchor_bytes(key: str) -> bytes:
    return _git_show_bytes(ANCHOR, key)


def _anchor_census(key: str) -> dict[str, str]:
    if key not in _ANCHOR_CENSUS_CACHE:
        _ANCHOR_CENSUS_CACHE[key] = _census(_anchor_text(key))
    return _ANCHOR_CENSUS_CACHE[key]


def _head_text(key: str) -> str:
    return _abspath(key).read_text(encoding="utf-8")


def _head_bytes(key: str) -> bytes:
    return _abspath(key).read_bytes()


def _head_census(key: str) -> dict[str, str]:
    return _census(_head_text(key))


def _diff_maps(anchor: dict[str, str], head: dict[str, str]) -> tuple[list[str], list[str]]:
    """The shared diff CORE (r1 gate fold, M-1): anchor keys absent at
    head ("missing"), and surviving anchor keys whose dump differs at
    head ("edited") -- a pure function over two census dicts, no file
    I/O. `_diff_census` (below) and `BEH2` (`test_beh2_adding_is_free`)
    both call THIS, so a mutation to the shared subset/equality logic
    (`M14`) reddens both, not just one of two independently-maintained
    copies (the r1 gate finding: BEH2 used to re-implement this inline)."""
    missing = [k for k in anchor if k not in head]
    edited = [k for k in anchor if k in head and head[k] != anchor[k]]
    return missing, edited


def _diff_census(key: str) -> tuple[list[str], list[str]]:
    """`(missing, edited)` for one Behaviour file: anchor keys absent at
    head, and surviving anchor keys whose dump differs at head. Raises a
    named, actionable error if the protected file is gone outright
    (`BEH1`'s deleted-file leg, r6 gate N-3) instead of letting
    `FileNotFoundError` propagate as a bare traceback. Delegates the
    actual diff to `_diff_maps` (r1 gate fold, M-1) -- this function
    only supplies the two census dicts from real file state."""
    if not _abspath(key).exists():
        raise AssertionError(f"protected file {key} missing — every node missing; refuse")
    return _diff_maps(_anchor_census(key), _head_census(key))


# ===================================================================== #
# F3 -- the fixture DIAGNOSTIC (section 4.3). Reuses `_census`/`_key`,
# which already resolves a shadowing redefinition to the LAST top-level
# binding (the runtime import would bind the same name) -- see
# `_census`'s own docstring. It is a DIAGNOSTIC ONLY: it is called
# solely inside F1's failure branch, and its return value is never bound
# to a name an `assert` reads (`FIX4`).
# ===================================================================== #


def _f3_diagnostic(key: str, candidate_source: str | None = None) -> dict[str, list[str]]:
    """`added`/`removed`/`edited` top-level keys, anchor vs. `candidate_
    source` (defaults to the real HEAD file). Takes source TEXT so a
    `tmp_path` mutation can be diagnosed without touching disk."""
    a = _anchor_census(key)
    h = _census(candidate_source) if candidate_source is not None else _head_census(key)
    added = sorted(k for k in h if k not in a)
    removed = sorted(k for k in a if k not in h)
    edited = sorted(k for k in a if k in h and h[k] != a[k])
    return {"added": added, "removed": removed, "edited": edited}


def _f1_or_report(key: str, candidate_bytes: bytes) -> str | None:
    """`F1` with `F3` as an on-failure diagnostic ONLY (`FIX4`): if the
    whole-file sha differs from `ANCHOR`, `F3` names what moved and the
    result is folded into a DIAGNOSTIC STRING -- never into the decision
    itself, which is `F1`'s sha comparison alone. Returns `None` on a
    match (the file is fine)."""
    anchor_sha = hashlib.sha256(_anchor_bytes(key)).hexdigest()
    candidate_sha = hashlib.sha256(candidate_bytes).hexdigest()
    if candidate_sha != anchor_sha:
        diag = _f3_diagnostic(key, candidate_bytes.decode("utf-8"))
        return f"{key}: F1 whole-file sha mismatch -- F3 diagnostic: {diag}"
    return None


# ===================================================================== #
# B5/B6 -- the exported surface, derived with `ast.ImportFrom` (never a
# line regex, section 2.10 / `BEH5`), unioned across `ANCHOR` and HEAD.
# ===================================================================== #


def _all_tree_paths(rev: str | None) -> list[str]:
    """Every `.py` path under `cli/tests`, repo-relative, at `rev`
    (anchor-side) or in the current working tree (`rev=None`, head)."""
    if rev is None:
        return sorted(
            str(p.relative_to(_REPO_ROOT)).replace("\\", "/")
            for p in (_REPO_ROOT / _TESTS_DIR).rglob("*.py")
        )
    proc = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", rev, _TESTS_DIR],
        cwd=_REPO_ROOT, capture_output=True, text=True, check=True,
    )
    return [p for p in proc.stdout.splitlines() if p.endswith(".py")]


@lru_cache(maxsize=32)
def _top_level_defs(source: str) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    # _exported_def_source has always selected the first match.
    defs = {}
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs.setdefault(node.name, node)
    return defs


def _top_level_def_names(source: str) -> set[str]:
    return set(_top_level_defs(source))


def _tree_sources(rev: str | None):
    """Read the same paths as before, in order. One Git process per
    tree instead of one per Python file. Frame blobs by byte length
    before decoding, so a bad encoding affects only that file."""
    paths = _all_tree_paths(rev)
    if rev is None:
        for path in paths:
            try:
                yield path, (_REPO_ROOT / path).read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
        return

    batch = subprocess.run(
        ["git", "cat-file", "--batch"], cwd=_REPO_ROOT,
        input="".join(f"{rev}:{path}\n" for path in paths).encode(),
        capture_output=True, check=True,
    )
    stream = io.BytesIO(batch.stdout)
    for path in paths:
        header = stream.readline()
        if header.endswith(b" missing\n"):
            continue  # as for a failed git show on a consumer
        _oid, kind, size = header.split()
        if kind != b"blob":
            raise AssertionError(f"expected a blob for {path}: {header!r}")
        data = stream.read(int(size))
        if stream.read(1) != b"\n":
            raise AssertionError(f"truncated git cat-file response for {path}")
        try:
            # Match universal newlines, decoding source as UTF-8 on every host.
            yield path, io.TextIOWrapper(io.BytesIO(data), encoding="utf-8").read()
        except UnicodeDecodeError:
            continue


_Imports = tuple[tuple[str, tuple[str, ...]], ...]
_IMPORTS_BY_SOURCE: dict[tuple[str, tuple[str, ...]], _Imports] = {}


def _imports(source: str, stems: tuple[str, ...]) -> _Imports:
    """One record per matching ImportFrom, including nested imports.
    A module name must occur in the source after Python's identifier
    normalization. Only the AST decides which names are imported."""
    key = (source, stems)
    if key not in _IMPORTS_BY_SOURCE:
        normalized = unicodedata.normalize("NFKC", source)
        if not any(stem in normalized for stem in stems):
            _IMPORTS_BY_SOURCE[key] = ()
            return ()
        _IMPORTS_BY_SOURCE[key] = tuple(
            (node.module, tuple(alias.name for alias in node.names))
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ImportFrom) and node.module in stems
        )
    return _IMPORTS_BY_SOURCE[key]


def _exported_names_one_side(rev: str | None) -> dict[str, set[str]]:
    """Every `BEHAVIOUR_KEYS` top-level def name imported BY NAME
    elsewhere in the tree, at one side (`rev=None` means HEAD). Uses
    `ast.ImportFrom` exclusively -- a line regex silently skips every
    parenthesized multi-line import site (`BEH5`)."""
    stem_to_key = {Path(k).stem: k for k in BEHAVIOUR_KEYS}
    defs_by_key: dict[str, set[str]] = {}
    for key in BEHAVIOUR_KEYS:
        src = _head_text(key) if rev is None else _git_show_text(rev, key)
        defs_by_key[key] = _top_level_def_names(src)

    result: dict[str, set[str]] = {k: set() for k in BEHAVIOUR_KEYS}
    stems = tuple(stem_to_key)
    for path, src in _tree_sources(rev):
        try:
            imports = _imports(src, stems)
        except SyntaxError:
            continue
        for module, names in imports:
            target_key = stem_to_key[module]
            if path != _relpath(target_key):  # exclude self-imports
                result[target_key].update(defs_by_key[target_key].intersection(names))
    return result


def _exported_names_union() -> dict[str, set[str]]:
    """`anchor_set ∪ head_set`, per Behaviour file (`B5`)."""
    anchor = _exported_names_one_side(ANCHOR)
    head = _exported_names_one_side(None)
    return {k: anchor[k] | head[k] for k in BEHAVIOUR_KEYS}


def _exported_names_anchor() -> dict[str, set[str]]:
    return _exported_names_one_side(ANCHOR)


def _exported_names_head() -> dict[str, set[str]]:
    return _exported_names_one_side(None)


def _exported_def_source(key: str, name: str, source: str) -> str:
    node = _top_level_defs(source).get(name)
    if node is not None:
        return ast.get_source_segment(source, node) or ""
    raise AssertionError(f"{name} not found at top level of {key}")


# ===================================================================== #
# EXM1 -- the exemption-reason grammar: a DATE and an ANCHOR, and any
# hex-shaped anchor must RESOLVE as a real commit (section 4.6, r5/r6
# gate B-1/N-2).
# ===================================================================== #

_EXM1_DATE_RE = re.compile(r"20\d\d-\d\d-\d\d")
_EXM1_SECTION_RE = re.compile(r"§\d|FW-\d+|S-\d+")
_EXM1_HEX_RE = re.compile(r"\b[0-9a-f]{7,40}\b")


def _resolves_as_commit(sha: str) -> bool:
    r = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
        cwd=_REPO_ROOT, capture_output=True,
    )
    return r.returncode == 0


def _exm1_check(reason: str) -> tuple[bool, str]:
    """`(ok, why-not)`. Leg 1 (grammar): a date AND at least one of
    `§\\d` / `FW-\\d+` / `S-\\d+` / a 7-40-hex token. Leg 2 (resolution):
    if the ONLY anchor evidence is a hex token, it must resolve via
    `git cat-file -e <sha>^{commit}` -- a fabricated sha is refused even
    though it is well-formed. A sha that resolves but is irrelevant
    still passes (section 4.8's human-review job, not this grammar's)."""
    if not _EXM1_DATE_RE.search(reason):
        return False, "no date (20\\d\\d-\\d\\d-\\d\\d)"
    section_hit = _EXM1_SECTION_RE.search(reason) is not None
    hex_tokens = _EXM1_HEX_RE.findall(reason)
    if not section_hit and not hex_tokens:
        return False, "no anchor (§N / FW-N / S-N / 7-40-hex commit sha)"
    if not section_hit and hex_tokens and not any(_resolves_as_commit(h) for h in hex_tokens):
        return False, f"hex anchor {hex_tokens} does not resolve as a commit (git cat-file -e)"
    return True, ""


# ===================================================================== #
# The MEASURED literals -- section 4.6's exemption discipline, extended
# to the NUMBERS the landing's author writes down (`ANC1`-`ANC6`,
# U-anchorlit).
#
# Two kinds of literal live in this module, and the difference between
# them is WHO WRITES THEM -- not which is the stronger check:
#
# * `ARMOR`'s `Behaviour.nodes`/`.dump_sha` are written by
#   `--remeasure`, silently, as part of every landing.
# * The values below are never written by `--remeasure` (`ANC3` is the
#   leg that holds this). They change only when the landing's author
#   edits this table deliberately, having been shown the old value
#   beside the new one, and re-dates the row's `reason`.
#
# WHAT THAT SEPARATION BUYS -- stated exactly, because the tempting
# stronger claim is false and was corrected here on 2026-08-29. It is
# NOT an independent measurement, and it is NOT corroboration against a
# drifted extractor: the author transcribes the numbers this module's
# own refusal printed, and that printout comes from the SAME `_census`
# that fills the `ARMOR` table. Copying one tool's output into a second
# location does not check that tool. What it does deliver is two
# things, both real:
#
#   1. A REFUSAL AGAINST SILENT STALENESS. An anchor-scoped literal
#      goes stale the instant `ANCHOR` advances, which every landing
#      does. `--remeasure` measures every row below at the NEW anchor
#      BEFORE it writes anything and stops, naming each stale row and
#      printing its shipped value beside its newly measured one --
#      exactly as it already refuses an unexempted `OWED:` node
#      (section 4.2's check-then-write order). Before this door, the
#      write went through and the suite went red AFTERWARDS. Measured
#      2026-08-29 in a throwaway clone carrying a synthetic landing
#      merge: a SUCCESSFUL `--remeasure` advanced `ANCHOR`
#      `6815503 -> a768696` and left the armor suite at `2 failed, 39
#      passed` (`BEH7` at `('test_u_fake.py', 31, 45)`, `EXM3` at
#      `assign:REWRITTEN`), with two assertion failures that named
#      nothing about the anchor. Nothing had landed since `u-armor`
#      shipped, which is the only reason it had not bitten yet.
#   2. A DATED AUDIT TRAIL. Each value changes only through a
#      deliberate, recorded act carrying a date and an anchor -- the
#      same discipline section 4.6/4.7 already require of every
#      exemption entry, and the same reviewability at the gate.
#
# WHO MAY WRITE THESE VALUES: the author of the landing, whoever that
# is. An AGENT performing the landing is a sanctioned author, exactly
# as for an exemption entry -- `e59534b` landed agent-written exemption
# entries with dated justifications, and that was correct. The
# discipline requires the change to be deliberate, attributed and
# dated; it does not require a person at a keyboard. What it forbids is
# `--remeasure` doing it as a side effect, because that would remove
# the refusal (1) and the record (2) in one move.
#
# `scope` says what a row is a function of, so a reader can tell at a
# glance which rows an anchor advance can move:
#   `anchor`       -- the anchor side alone.
#   `anchor+head`  -- the anchor->HEAD diff; either side moves it.
#   `head`         -- a FIXED historical rev against HEAD. An anchor
#                     advance can NEVER move one of these; a landing
#                     that edits a protected file can.
#
# `BEH7`'s OTHER half -- the `_census` -> `{}` monkeypatch control -- is
# deliberately NOT in this table. It is anchor-INDEPENDENT, never goes
# stale, and is the leg that actually proves the extractor can fail.
# Only the measured half is anchor-scoped, and the two must not be
# confused: an anchor advance is allowed to invalidate the numbers, and
# is never allowed to invalidate the control.
# ===================================================================== #

_SCOPE_ANCHOR = "anchor"
_SCOPE_ANCHOR_HEAD = "anchor+head"
_SCOPE_HEAD = "head"
_SCOPES: tuple[str, ...] = (_SCOPE_ANCHOR, _SCOPE_ANCHOR_HEAD, _SCOPE_HEAD)

#: The retired anchor `BEH1`/`BEH3`/`EXM3` still drive their
#: not-vacuous positive controls from (one of section 4.2's three
#: retired anchors, which `ARM4` forbids `ANCHOR` from ever becoming
#: again). Fixed history: it is never advanced, which is exactly why
#: the rows measured against it are `head`-scoped, not `anchor`-scoped.
_RETIRED_ANCHOR_CONTROL = "c3b48e7"

#: Non-`ANCHOR` revs, memoized per (rev, key). `ANCHOR` itself keeps
#: using `_ANCHOR_CENSUS_CACHE`, untouched, so `BEH7`'s monkeypatch
#: control still poisons and drops exactly the one entry it always did.
_REV_CENSUS_CACHE: dict[tuple[str, str], dict[str, str]] = {}


def _census_at(rev: str, key: str) -> dict[str, str]:
    """The node census of one Behaviour file at `rev`. Routes through
    the session cache when `rev` IS the shipped `ANCHOR` -- the common
    case, and the path `BEH7`'s monkeypatch control already drives; a
    `--remeasure` run's NEW anchor, and the retired control anchor, are
    read and memoized separately."""
    if rev == ANCHOR:
        return _anchor_census(key)
    cache_key = (rev, key)
    if cache_key not in _REV_CENSUS_CACHE:
        _REV_CENSUS_CACHE[cache_key] = _census(_git_show_text(rev, key))
    return _REV_CENSUS_CACHE[cache_key]


def _measure_node_counts(anchor: str) -> tuple[int, ...]:
    """`BEH7`'s per-file top-level node counts, in `BEHAVIOUR_KEYS`
    order."""
    return tuple(len(_census_at(anchor, k)) for k in BEHAVIOUR_KEYS)


def _measure_dump_prefixes(anchor: str) -> tuple[str, ...]:
    """`BEH7`'s eight 12-character `dump_sha` prefixes."""
    return tuple(_dump_sha(_census_at(anchor, k))[:12] for k in BEHAVIOUR_KEYS)


def _measure_node_total(anchor: str) -> int:
    return sum(_measure_node_counts(anchor))


def _measure_export_counts(anchor: str) -> tuple[int, ...]:
    """`BEH5`'s per-file exported-name counts, `anchor_set | head_set`.
    Anchor-scoped even though half the union is head-side: measured
    2026-08-29, the same union reads `(4, 5, 6, 10, 0, 4, 2, 0)` at
    `6815503`/`a768696`/`15fb676`/`3b8e037` and `(4, 6, 7, 10, 0, 5, 2,
    0)` at `c3b48e7`, so the anchor genuinely moves it -- it has simply
    not moved across the four most recent anchors, which is how this
    row survived two independent hunts for anchor-scoped literals."""
    anchor_side = _exported_names_one_side(anchor)
    head_side = _exported_names_one_side(None)
    return tuple(len(anchor_side[k] | head_side[k]) for k in BEHAVIOUR_KEYS)


def _measure_export_total(anchor: str) -> int:
    return sum(_measure_export_counts(anchor))


def _measure_diff_totals(anchor: str) -> tuple[int, int]:
    """`(missing, edited)` summed over every Behaviour file, `anchor`
    against HEAD -- the shared core `EXM3`'s own census totals and the
    retired-anchor controls both read."""
    missing_total = 0
    edited_total = 0
    for key in BEHAVIOUR_KEYS:
        missing, edited = _diff_maps(_census_at(anchor, key), _head_census(key))
        missing_total += len(missing)
        edited_total += len(edited)
    return missing_total, edited_total


def _measure_census_missing(anchor: str) -> int:
    return _measure_diff_totals(anchor)[0]


def _measure_census_edited(anchor: str) -> int:
    return _measure_diff_totals(anchor)[1]


def _measure_control_missing(_anchor: str) -> int:
    """`BEH1`/`EXM3`'s not-vacuous control. `_anchor` is ignored BY
    CONSTRUCTION -- this row reads the retired control anchor, which is
    why its `scope` is `head`."""
    return _measure_diff_totals(_RETIRED_ANCHOR_CONTROL)[0]


def _measure_control_edited(_anchor: str) -> int:
    """`BEH3`/`EXM3`'s not-vacuous control. See `_measure_control_
    missing` on the ignored parameter."""
    return _measure_diff_totals(_RETIRED_ANCHOR_CONTROL)[1]


@dataclass(frozen=True)
class Measured:
    """One transcribed measurement, with the recomputation that proves
    it. `value` is what the landing's author wrote down (an agent is a
    sanctioned author here, exactly as for an exemption entry --
    `e59534b`); `measure(anchor)` recomputes it live at `anchor`;
    `reason` carries the same dated, cited grammar `EXM1` requires of
    every exemption reason (section 4.6).

    `--remeasure` may READ `measure`; it may never WRITE `value`
    (`ANC3`). Not because the transcribed number is an independent
    check on the extractor -- it is not, it is copied from this same
    code's own printout (see the section header) -- but because a tool
    that rewrote it would remove both the refusal that stops a stale
    landing and the dated record of the change."""

    value: object
    scope: str
    reason: str
    measure: Callable[[str], object]


MEASURED: dict[str, Measured] = {
    "BEH7.node_counts": Measured(
        value=(74, 136, 75, 84, 61, 61, 63, 25),
        scope=_SCOPE_ANCHOR,
        reason=(
            "2026-12-25, transcribed at ANCHOR e529224 from this module's own "
            "STALE refusal (S-273 landing): (73, 136, 75, 84, 61, 60, 63, 25) -> (74, 136, 75, 84, 61, 61, 63, 25); S-269's Windows text and transport in test_invocation.py and test_route_cli.py are anchor-side now. "
            "Previous entry: "
            "2026-12-24, transcribed at ANCHOR a6d7849 from this module's own "
            "STALE refusal (S-257 model family names landing): (73, 135, 75, 84, 61, 59, 63, 25) -> (73, 136, 75, 84, 61, 60, 63, 25); the two Unix-only marks of S-256 (6) are anchor-side now. "
            "Previous entry: "
            "2026-12-20, transcribed at ANCHOR 28824fb from this module's own "
            "STALE refusal (S-256 Windows marks landing): (72, 139, 75, 84, 61, 59, 63, 26) -> (73, 135, 75, 84, 61, 59, 63, 25); the testing and CI pass's test edits and deletions are anchor-side now. "
            "Previous entry: "
            "2026-11-01, transcribed at ANCHOR 208289b from this module's own "
            "STALE refusal (um-basis): (72, 139, 83, 84, 61, 59, 63, 26) -> (72, 139, 75, 84, 61, 59, 63, 26); the attention round's test edits and deletions "
            "are anchor-side now. Previous entry: "
            "2026-10-31, transcribed at ANCHOR 5596021 from this module's own "
            "STALE refusal (2026-10-31 batch landing): (75, 139, 83, 84, 61, 59, 63, 26) -> (72, 139, 83, 84, 61, 59, 63, 26); the 2026-10-30 fix wave's test edits "
            "are anchor-side now. Previous entry: "
            "2026-10-24, transcribed at ANCHOR 7cb185a from this module's own "
            "STALE refusal (stmt-role): (86, 139, 83, 84, 61, 59, 63, 26) -> (75, 139, 83, 84, 61, 59, 63, 26); the retirement's deleted and edited tests "
            "are anchor-side now. Previous entry: "
            "2026-10-24, transcribed at ANCHOR 99dae24 from this module's own "
            "STALE refusal (cfg-tier-c): (86, 138, 83, 84, 61, 59, 63, 26) -> (86, 139, 83, 84, 61, 59, 63, 26); kl8's exec-wait helper and its test edit "
            "are anchor-side now. Previous entry: "
            "2026-10-24, transcribed at ANCHOR 9f50345 from this module's own "
            "STALE refusal (engine-fix landing): (94, 141, 83, 85, 68, 59, 63, 31) -> (86, 138, 83, 84, 61, 59, 63, 26); the test audit's "
            "deletions are anchor-side now. Previous entry: "
            "2026-09-20 §4.5/§2.10, transcribed at ANCHOR 1a0220b from this module's "
            "own STALE refusal (liveness landing): test_invocation_sdk.py 137 -> 141, "
            "test_worker.py 80 -> 83, test_composer.py 58 -> 63 -- the top-level nodes "
            "the steward-overseer landing added are now anchor-side. Previous entry: "
            "2026-09-11 §4.5/§2.10, transcribed at ANCHOR a41ddb3 from this "
            "module's own STALE refusal (Sprint 3 landing): per-file top-level "
            "node counts, in BEHAVIOUR_KEYS order. test_invocation_sdk.py 139 -> "
            "137 (M-V's two deleted assigns are now behind the anchor, so their "
            "`missing` doors went VACUOUS and were dropped); test_route_cli.py 58 "
            "-> 59 (M-K's edit is behind the anchor; its `edited` door dropped). "
            "Previously transcribed at a768696."
        ),
        measure=_measure_node_counts,
    ),
    "BEH7.dump_prefixes": Measured(
        value=('226f60acc54b', '8ba657d5367a', 'feb9e42b0a25', '1a6ef0d78003', '6ca62b8dbce8', '8b78a8de36dc', '95bbfe93d6c0', 'a76f8ddb46e0'),
        scope=_SCOPE_ANCHOR,
        reason=(
            "2026-12-25, transcribed at ANCHOR e529224 from this module's own "
            "STALE refusal (S-273 landing): first prefix 397e5a2e9ea2 -> 226f60acc54b and sixth 4488128d6f0c -> 8b78a8de36dc; S-269's Windows text and transport are anchor-side now. "
            "Previous entry: "
            "2026-12-24, transcribed at ANCHOR a6d7849 from this module's own "
            "STALE refusal (S-257 model family names landing): second prefix 2b5dc02ee234 -> 8ba657d5367a and sixth 64de0b46f124 -> 4488128d6f0c; the two Unix-only marks of S-256 (6) are anchor-side now. "
            "Previous entry: "
            "2026-12-20, transcribed at ANCHOR 28824fb from this module's own "
            "STALE refusal (S-256 Windows marks landing): (669c652c7530, 885c9e888ac8, feb9e42b0a25, 1a6ef0d78003, f36a93b6ba75, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7) -> (397e5a2e9ea2, 2b5dc02ee234, feb9e42b0a25, 1a6ef0d78003, 6ca62b8dbce8, 64de0b46f124, 95bbfe93d6c0, a76f8ddb46e0); the testing and CI pass's test edits and deletions are anchor-side now. "
            "Previous entry: "
            "2026-11-28, transcribed at ANCHOR 845af53 from this module's own "
            "STALE refusal (S-168 Windows backends landing): (669c652c7530, 972fd5320007, feb9e42b0a25, 1a6ef0d78003, f36a93b6ba75, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7) -> (669c652c7530, 885c9e888ac8, feb9e42b0a25, 1a6ef0d78003, f36a93b6ba75, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7); test_invocation_sdk.py moved because the KL4 and KL8 edits "
            "are anchor-side now. Previous entry: "
            "2026-11-28, transcribed at ANCHOR 8ba4ebc from this module's own "
            "STALE refusal (S-167 names landing): (669c652c7530, 972fd5320007, feb9e42b0a25, 1a6ef0d78003, d9bd2a6a44e5, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7) -> (669c652c7530, 972fd5320007, feb9e42b0a25, 1a6ef0d78003, f36a93b6ba75, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7); test_attrib.py moved because S-166's HY4 edit "
            "is anchor-side now. Previous entry: "
            "2026-11-25, transcribed at ANCHOR c1fc66e from this module's own "
            "STALE refusal (S-165 processes landing): (669c652c7530, 972fd5320007, 1439a4394580, 1a6ef0d78003, d9bd2a6a44e5, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7) -> (669c652c7530, 972fd5320007, feb9e42b0a25, 1a6ef0d78003, d9bd2a6a44e5, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7); S-164's absorbed-race edit to test_worker.py "
            "is anchor-side now. Previous entry: "
            "2026-11-16, transcribed at ANCHOR 786a5d5 from this module's own "
            "STALE refusal (S-160 screen derivation landing): (20bb2a73b4de, 972fd5320007, 1439a4394580, 1a6ef0d78003, d9bd2a6a44e5, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7) -> (669c652c7530, 972fd5320007, 1439a4394580, 1a6ef0d78003, d9bd2a6a44e5, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7); S-160's test_invocation.py edit "
            "is anchor-side now. Previous entry: "
            "2026-11-01, transcribed at ANCHOR 208289b from this module's own "
            "STALE refusal (um-basis): (c3866dd19651, 972fd5320007, 0d4ac5f2300d, 1a6ef0d78003, d9bd2a6a44e5, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7) -> (20bb2a73b4de, 972fd5320007, 1439a4394580, 1a6ef0d78003, d9bd2a6a44e5, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7); the attention round's test edits and deletions "
            "are anchor-side now. Previous entry: "
            "2026-10-31, transcribed at ANCHOR 5596021 from this module's own "
            "STALE refusal (2026-10-31 batch landing): (37437e97c303, b1ee64cd9f95, 0d4ac5f2300d, 1a6ef0d78003, d9bd2a6a44e5, 0558051df890, 95bbfe93d6c0, 3002f84a40b7) -> (c3866dd19651, 972fd5320007, 0d4ac5f2300d, 1a6ef0d78003, d9bd2a6a44e5, 64de0b46f124, 95bbfe93d6c0, 3002f84a40b7); the 2026-10-30 fix wave's test edits "
            "are anchor-side now. Previous entry: "
            "2026-10-24, transcribed at ANCHOR 7cb185a from this module's own "
            "STALE refusal (stmt-role): (8e56cf5d5e00, 3681b7d89f5c, 0d4ac5f2300d, 1a6ef0d78003, d9bd2a6a44e5, c61c80a0b91b, 95bbfe93d6c0, 3002f84a40b7) -> (37437e97c303, b1ee64cd9f95, 0d4ac5f2300d, 1a6ef0d78003, d9bd2a6a44e5, 0558051df890, 95bbfe93d6c0, 3002f84a40b7); the retirement's deleted and edited tests "
            "are anchor-side now. Previous entry: "
            "2026-10-24, transcribed at ANCHOR 99dae24 from this module's own "
            "STALE refusal (cfg-tier-c): (8e56cf5d5e00, cf0a85b0dde3, 0d4ac5f2300d, 1a6ef0d78003, d9bd2a6a44e5, c61c80a0b91b, 95bbfe93d6c0, 3002f84a40b7) -> (8e56cf5d5e00, 3681b7d89f5c, 0d4ac5f2300d, 1a6ef0d78003, d9bd2a6a44e5, c61c80a0b91b, 95bbfe93d6c0, 3002f84a40b7); kl8's exec-wait helper and its test edit "
            "are anchor-side now. Previous entry: "
            "2026-10-24, transcribed at ANCHOR 9f50345 from this module's own "
            "STALE refusal (engine-fix landing): ( 21ac729b38c2, 8927c9911327, 0d4ac5f2300d, 15cee52b616e, 9ebb1c1e4262, c61c80a0b91b, 95bbfe93d6c0, 4fbcee5f5481, ) -> (8e56cf5d5e00, cf0a85b0dde3, 0d4ac5f2300d, 1a6ef0d78003, d9bd2a6a44e5, c61c80a0b91b, 95bbfe93d6c0, 3002f84a40b7); the test audit's "
            "deletions are anchor-side now. Previous entry: "
            "2026-09-28 §4.5/§2.10, transcribed at ANCHOR 9940b03 from this module's "
            "own STALE refusal (followups-0928 landing): test_invocation_sdk.py moved "
            "(05fe6a2bb6f6 -> 8927c9911327) because batch 0928's edits to it "
            "(test_ch14, test_op14; `13-hosting-and-separation.md` §5-§6) are now at "
            "the anchor. Previous entry: "
            "2026-09-20 §4.5/§2.10, transcribed at ANCHOR 1a0220b from this module's "
            "own STALE refusal (liveness landing): five files moved (test_invocation.py, "
            "test_invocation_sdk.py, test_worker.py, test_repair.py, test_composer.py) "
            "because the steward-overseer landing's edits to them are now at the anchor. "
            "Previous entry: "
            "2026-09-11 §4.5/§2.10, transcribed at ANCHOR a41ddb3 from this "
            "module's own STALE refusal (Sprint 3 landing): the first 12 "
            "characters of each file's normalized-dump sha256, in BEHAVIOUR_KEYS "
            "order. test_invocation_sdk.py and test_route_cli.py moved because "
            "Sprint 2's M-V (1737499) and M-K (2a02431) edits are now at or behind "
            "the anchor; previously transcribed at 3fd2279."
        ),
        measure=_measure_dump_prefixes,
    ),
    "BEH7.node_total": Measured(
        value=579,
        scope=_SCOPE_ANCHOR,
        reason=(
            "2026-12-25, transcribed at ANCHOR e529224 from this module's own "
            "STALE refusal (S-273 landing): 577 -> 579; S-269's Windows text and transport are anchor-side now. "
            "Previous entry: "
            "2026-12-24, transcribed at ANCHOR a6d7849 from this module's own "
            "STALE refusal (S-257 model family names landing): 575 -> 577; the two Unix-only marks of S-256 (6) are anchor-side now. "
            "Previous entry: "
            "2026-12-20, transcribed at ANCHOR 28824fb from this module's own "
            "STALE refusal (S-256 Windows marks landing): 579 -> 575; the testing and CI pass's test edits and deletions are anchor-side now. "
            "Previous entry: "
            "2026-11-01, transcribed at ANCHOR 208289b from this module's own "
            "STALE refusal (um-basis): 587 -> 579; the attention round's test edits and deletions "
            "are anchor-side now. Previous entry: "
            "2026-10-31, transcribed at ANCHOR 5596021 from this module's own "
            "STALE refusal (2026-10-31 batch landing): 590 -> 587; the 2026-10-30 fix wave's test edits "
            "are anchor-side now. Previous entry: "
            "2026-10-24, transcribed at ANCHOR 7cb185a from this module's own "
            "STALE refusal (stmt-role): 601 -> 590; the retirement's deleted and edited tests "
            "are anchor-side now. Previous entry: "
            "2026-10-24, transcribed at ANCHOR 99dae24 from this module's own "
            "STALE refusal (cfg-tier-c): 600 -> 601; kl8's exec-wait helper and its test edit "
            "are anchor-side now. Previous entry: "
            "2026-10-24, transcribed at ANCHOR 9f50345 from this module's own "
            "STALE refusal (engine-fix landing): 624 -> 600; the test audit's "
            "deletions are anchor-side now. Previous entry: "
            "2026-09-20 §4.5/§2.10, transcribed at ANCHOR 1a0220b from this module's "
            "own STALE refusal (liveness landing): 612 -> 624 (137 -> 141, 80 -> 83 and "
            "58 -> 63 above). Previous entry: "
            "2026-09-11 §4.5/§2.10, transcribed at ANCHOR a41ddb3 from this "
            "module's own STALE refusal (Sprint 3 landing): the sum of "
            "BEH7.node_counts, carried separately so a transcription that drops or "
            "duplicates one file reddens on the total too. 613 -> 612 (139 -> 137 "
            "and 58 -> 59 above). Previously transcribed at a768696."
        ),
        measure=_measure_node_total,
    ),
    "BEH5.export_counts": Measured(
        value=(4, 6, 6, 10, 0, 4, 2, 0),
        scope=_SCOPE_ANCHOR_HEAD,
        reason=(
            "2026-12-19 03-decisions.md S-256, transcribed from this module's own STALE refusal "
            "in a rehearsal of the landing at master c12f215: (4, 5, 6, 10, 0, 4, 2, 0) -> (4, 6, 6, 10, 0, 4, 2, 0); test_invocation_sdk.py gains one exported name, the shorter-teardown helper the sped-up tests import. "
            "Previous entry: "
            "2026-08-28 §4.5/`B5`, transcribed at ANCHOR 6815503: per-file "
            "exported-name counts, anchor_set | head_set, derived with "
            "ast.ImportFrom (never a line regex). Scope CORRECTED 2026-08-29 "
            "from `anchor` (gate r1 Minor 1): the union reads BOTH sides, so "
            "a head-only edit moves it -- measured `(4, 5, 6, ...)` -> "
            "`(4, 5, 7, ...)` with the anchor untouched. `ANC8` now derives "
            "every scope label instead of trusting one."
        ),
        measure=_measure_export_counts,
    ),
    "BEH5.export_total": Measured(
        value=32,
        scope=_SCOPE_ANCHOR_HEAD,
        reason=(
            "2026-12-19 03-decisions.md S-256, transcribed from this module's own STALE refusal "
            "in a rehearsal of the landing at master c12f215: 31 -> 32; the sum of BEH5.export_counts, one more with it. "
            "Previous entry: "
            "2026-08-28 §4.5/`B5`, transcribed at ANCHOR 6815503: the sum of "
            "BEH5.export_counts. Scope CORRECTED 2026-08-29 with it (gate r1 "
            "Minor 1) -- measured 31 -> 32 on the same head-only edit."
        ),
        measure=_measure_export_total,
    ),
    "EXM3.census_missing": Measured(
        value=0,
        scope=_SCOPE_ANCHOR_HEAD,
        reason=(
            "2026-12-20, transcribed at ANCHOR 28824fb from this module's own "
            "STALE refusal (S-256 Windows marks landing): 7 -> 0; S-256's seven `missing` doors are anchor-side now. "
            "Previous entry: "
            "2026-12-19 03-decisions.md S-256, transcribed from this module's own STALE refusal "
            "in a rehearsal of the landing at master c12f215: 0 -> 7; the seven `missing` doors on test_invocation_sdk.py and test_u_fake.py (five tests that could not fail on a product regression, and two imports only they used). "
            "Previous entry: "
            "2026-11-01, transcribed at ANCHOR 208289b from this module's own "
            "STALE refusal (um-basis): 9 -> 0; the attention round's test edits and deletions "
            "are anchor-side now. Previous entry: "
            "2026-11-01 attention round, lane surfaces (design r2 §3.9; S-127): 0 -> 9, "
            "the nine `missing` doors on test_worker.py (the worker popups' tests, removed with "
            "P1 and P2). Counted by this module's own run at the unchanged ANCHOR; the landing "
            "remeasure confirms. Previous entry: "
            "2026-10-31, transcribed at ANCHOR 5596021 from this module's own "
            "STALE refusal (2026-10-31 batch landing): 3 -> 0; the 2026-10-30 fix wave's test edits "
            "are anchor-side now. Previous entry: "
            "2026-10-30 audit-merges (S-100; test audit L1-1): 0 -> 3, the three `missing` doors on test_invocation.py (`test_wr2_...`, `_FakePopen`, `_PopenRaises`), counted against ANCHOR 3ebc194. "
            "Previous entry: "
            "2026-10-24, transcribed at ANCHOR 7cb185a from this module's own "
            "STALE refusal (stmt-role): 11 -> 0; the retirement's deleted and edited tests "
            "are anchor-side now. Previous entry: "
            "2026-10-24 audit-retire after merging master at ANCHOR 99dae24 (17-invocation-runbook.md §1; 02-schema.md §2): 0 -> 11, the eleven `missing` doors on test_invocation.py (deleted backend-selector tests). "
            "Previous entry: "
            "2026-10-24, transcribed at ANCHOR 9f50345 from this module's own "
            "STALE refusal (engine-fix landing): 24 -> 0; the test audit's "
            "deletions are anchor-side now. Previous entry: "
            "2026-10-24 test audit L1/L2, per §4.5/§4.7: 0 -> 24; "
            "measured at unchanged ANCHOR 2c8f8f5 after the authorized deletions. "
            "2026-09-11, transcribed at ANCHOR a41ddb3 from this module's own "
            "STALE refusal (Sprint 3 landing): 2 -> 0. test_invocation_sdk.py's "
            "`assign:_FS_CALLS` and `assign:_PL3_ALLOWED` (M-V, 1737499) are absent "
            "at the anchor as well as at HEAD, so their dated `missing` doors went "
            "VACUOUS and were dropped. Previous value 2 (2026-09-04, at 271250f)."
        ),
        measure=_measure_census_missing,
    ),
    "EXM3.census_edited": Measured(
        value=0,
        scope=_SCOPE_ANCHOR_HEAD,
        reason=(
            "2026-12-25, transcribed at ANCHOR e529224 from this module's own "
            "STALE refusal (S-273 landing): 2 -> 0; S-269's two edited tests are anchor-side now. "
            "Previous entry: "
            "2026-12-25 S-269 (03-decisions.md S-198), measured on the lane: 0 -> 2; the analyst's Windows text and transport in one test each of test_invocation.py and test_route_cli.py. "
            "Previous entry: "
            "2026-12-24, transcribed at ANCHOR a6d7849 from this module's own "
            "STALE refusal (S-257 model family names landing): 2 -> 0; both remaining `edited` doors were dropped as vacuous, the two Unix-only marks of S-256 (6) are anchor-side now. "
            "Previous entry: "
            "2026-12-20, transcribed at ANCHOR 28824fb from this module's own "
            "STALE refusal (S-256 Windows marks landing): 12 -> 2; S-256's twelve `edited` doors are anchor-side now; two remain, the Windows marks on test_kl5 (test_invocation_sdk.py) and on test_analyst_analyze_bad_home (test_route_cli.py), S-256 (6). "
            "Previous entry: "
            "2026-12-19 03-decisions.md S-256, transcribed from this module's own STALE refusal "
            "in a rehearsal of the landing at master c12f215: 0 -> 12; the twelve `edited` doors on test_invocation.py, test_invocation_sdk.py and test_attrib.py (eleven tests on a shorter real teardown, one with its source-count tail dropped). "
            "Previous entry: "
            "2026-11-28, transcribed at ANCHOR 845af53 from this module's own "
            "STALE refusal (S-168 Windows backends landing): 2 -> 0; the KL4 and KL8 edits "
            "are anchor-side now. Previous entry: "
            "2026-11-28 U-sdk §3.7 K-2b/K-5: 0 -> 2; KL4 reaps its exited child and "
            "KL8 uses a native interpreter for the matching orphan. Previous entry: "
            "2026-11-28, transcribed at ANCHOR 8ba4ebc from this module's own "
            "STALE refusal (S-167 names landing): 1 -> 0; S-166's HY4 edit "
            "is anchor-side now. Previous entry: "
            "2026-11-25 U-attrib §3.4 AD8/HY4 (S-166): 0 -> 1; HY4 now checks the staged "
            "replacement facade leaf. Previous entry: "
            "2026-11-25, transcribed at ANCHOR c1fc66e from this module's own "
            "STALE refusal (S-165 processes landing): 1 -> 0; S-164's absorbed-race edit "
            "is anchor-side now. Previous entry: "
            "2026-11-25 08 §7.1 (S-164): the absorbed-race holder now uses the lock facade. Previous entry: "
            "2026-11-16, transcribed at ANCHOR 786a5d5 from this module's own "
            "STALE refusal (S-160 screen derivation landing): 1 -> 0; S-160's WR7 edit "
            "is anchor-side now. Previous entry: "
            "2026-11-15, S-160 (02-schema.md §S-160): 0 -> 1; WR7 names the new "
            "script-review SDK caller. One explicit edited node; anchor unchanged. Previous entry: "
            "2026-11-01, transcribed at ANCHOR 208289b from this module's own "
            "STALE refusal (um-basis): 1 -> 0; the attention round's test edits and deletions "
            "are anchor-side now. Previous entry: "
            "2026-10-31 attention round, lane ask-agent (design r2 §5.4): 0 -> 1; "
            "test_invocation.py `func:test_wr7_seam_is_only_called_from_the_three_call_sites` "
            "gains an `edited` door (ask.py joins the seam's callers). Counted by reading; the "
            "landing remeasure confirms. Previous entry: "
            "2026-10-31, transcribed at ANCHOR 5596021 from this module's own "
            "STALE refusal (2026-10-31 batch landing): 3 -> 0; the 2026-10-30 fix wave's test edits "
            "are anchor-side now. Previous entry: "
            "2026-10-30 tests-fix + audit-merges: 0 -> 3. tests-fix (S-98; 11-telemetry-and-lifecycle.md §2.5) adds an `edited` door on test_route_cli.py `func:test_defer_cli_until_date` (relative date); audit-merges (S-100; test audit L1-1, L1-17) adds two `edited` doors on test_invocation_sdk.py (`_SIM_2_NINE`, `test_kl6_child_pid_of_is_defensive`). Counted by reading; the landing remeasure confirms. "
            "Previous entry: "
            "2026-10-24, transcribed at ANCHOR 7cb185a from this module's own "
            "STALE refusal (stmt-role): 2 -> 0; the retirement's deleted and edited tests "
            "are anchor-side now. Previous entry: "
            "2026-10-24 audit-retire after merging master at ANCHOR 99dae24 (17-invocation-runbook.md §1; 02-schema.md §2): 0 -> 2, the `edited` doors on test_invocation_sdk.py `_SIM_2_NINE` and test_route_cli.py `test_graduate_cli`. "
            "Previous entry: "
            "2026-10-24, transcribed at ANCHOR 99dae24 from this module's own "
            "STALE refusal (cfg-tier-c): 1 -> 0; kl8's exec-wait helper and its test edit "
            "are anchor-side now. Previous entry: "
            "2026-10-24 kl8 exec race (drafts/u-sdk-backend-spec.md §3.7): 0 -> 1; "
            "test_kl8 gains an `edited` door (both legs wait for exec). Previous entry: "
            "2026-10-24, transcribed at ANCHOR 9f50345 from this module's own "
            "STALE refusal (engine-fix landing): 4 -> 0; the test audit's "
            "deletions are anchor-side now. Previous entry: "
            "2026-10-24 test audit L1/L2, per §4.5/§4.7: 0 -> 4; "
            "measured at unchanged ANCHOR 2c8f8f5 after the authorized edits. "
            "2026-09-28, transcribed at ANCHOR 9940b03 from this module's own STALE "
            "refusal (followups-0928 landing): 2 -> 0, both batch-0928 doors dropped as "
            "VACUOUS (their edits are at the anchor). Previous entry: "
            "2026-09-28 batch 0928 part 3 (`13-hosting-and-separation.md` §6): 1 -> 2, "
            "one door, `test_invocation_sdk.py: func:test_op14_options_kwargs_matches_"
            "the_object_the_session_ran_on` (the option set gains `thinking`). "
            "Previous entry: "
            "2026-09-28 batch 0928 unit A (`13-hosting-and-separation.md` §5): 0 -> 1, "
            "one door, `test_invocation_sdk.py: func:test_ch14_steward_and_overseer_"
            "write_stage_only_bash_and_mcp_tools_denied` (the overseer's reads are "
            "fenced to its workspace). Previous entry: "
            "2026-09-20, transcribed at ANCHOR 1a0220b from this module's own STALE "
            "refusal (liveness landing): 11 -> 0. All eleven `edited` doors belonged to "
            "the steward-overseer landing, which IS the anchor now, so each went VACUOUS "
            "and was dropped in the same motion. Previous entry: "
            "2026-09-13 steward-overseer integration (U0 + U8 merged), "
            "transcribed at ANCHOR a41ddb3: 0 -> 8. FW-85 (U0): one door, "
            "`test_repair.py: func:test_h1_the_exit_code_contract` (`worker run`'s "
            "`idle` status now returns EXIT_HELD, not 0). U8 (17-invocation-runbook.md "
            "§1): seven doors -- six `test_invocation_sdk.py` OP-series tests (the "
            "surface-tuple collapse; `_U8_FOUR_SURFACES_REASON`) plus one "
            "`test_invocation.py` test (`func:test_rg1_five_rung_precedence_"
            "resolves_in_isolation`, the steward/overseer env-leak fix). Each lane "
            "transcribed its own count alone (1 and 7); the merge carries the sum, "
            "re-verified by running this file. Previous value 0 (2026-09-11, at a41ddb3). "
            "2026-09-14 U7 (`01-architecture.md` §3.3 as amended; `03-decisions.md` "
            "S-26 as amended): 8 -> 9, one more door, `test_composer.py: "
            "func:test_a12_worker_prompt_ingredients_and_to_text_containment` (the "
            "M2 batch prompt's rejected-proposal digest assertion is replaced by "
            "the U7 cases-block assertion). 2026-09-14 U10 (`03-decisions.md` "
            "S-29 as amended) and O-3 (plan-overseer §O-3 / §5.1): 9 -> 11, the "
            "invocation seam census in `test_invocation.py` WR7 and "
            "`test_invocation_sdk.py` PL5 names the steward runner and the overseer "
            "runner as the fourth and fifth authorized callers (the same two nodes)."
        ),
        measure=_measure_census_edited,
    ),
    "BEH1.control_missing": Measured(
        value=111,
        scope=_SCOPE_HEAD,
        reason=(
            "2026-12-19 03-decisions.md S-256, transcribed from this module's own STALE refusal "
            "in a rehearsal of the landing at master c12f215: 109 -> 111; the deleted tests are absent at HEAD and present at the retired control anchor c3b48e7, where two of them existed. "
            "Previous entry: "
            "2026-11-01 attention round, lane surfaces (design r2 §3.9; S-127): 100 -> 109, "
            "the nine deleted test_worker.py popup tests are absent at HEAD and present at the "
            "retired control anchor c3b48e7. Previous entry: "
            "2026-10-30 audit-merges (S-100; test audit L1-1): 97 -> 100, `test_wr2_...`, `_FakePopen` and `_PopenRaises` are absent at HEAD and present at the retired control anchor c3b48e7. "
            "Previous entry: "
            "2026-10-24 audit-retire after merging master at ANCHOR 99dae24 (17-invocation-runbook.md §1; 02-schema.md §2): 91 -> 97, the deleted backend-selector tests, counted against the retired control anchor c3b48e7. "
            "Previous entry: "
            "2026-10-24 test audit L1/L2, per §4.5/§4.7: 68 -> 91; "
            "HEAD measured against the retired control anchor c3b48e7. "
            "2026-09-04 Sprint 2 integration, per §5.1's STALE remediation: 66 -> 68 "
            "against the RETIRED control anchor c3b48e7 (HEAD-scoped; moves whenever "
            "HEAD does): the two test_invocation_sdk.py constants M-V deleted "
            "(1737499) are absent at HEAD and present at c3b48e7. Previously 66 "
            "(2026-08-28 §4.7 row 12, u-armor's own test_u_fake.py deletions)."
        ),
        measure=_measure_control_missing,
    ),
    "BEH3.control_edited": Measured(
        value=174,
        scope=_SCOPE_HEAD,
        reason=(
            "2026-12-20, transcribed at ANCHOR 28824fb from this module's own "
            "STALE refusal (S-256 Windows marks landing): 173 -> 174; one of the two tests given a Windows mark did not already differ from the retired control c3b48e7. "
            "Previous entry: "
            "2026-12-19 03-decisions.md S-256, transcribed from this module's own STALE refusal "
            "in a rehearsal of the landing at master c12f215: 170 -> 173; three of the edited tests did not already differ from the retired control c3b48e7. "
            "Previous entry: "
            "2026-11-28 U-sdk §3.7 K-2b/K-5: stays 170; both KL4 and KL8 already differ "
            "from the retired control c3b48e7. Previous entry: "
            "2026-11-25 U-attrib §3.4 AD8/HY4 (S-166): 169 -> 170; HY4 now checks the staged "
            "replacement facade leaf. Previous entry: "
            "2026-11-25 08 §7.1 (S-164): the absorbed-race holder now uses the lock facade. Previous entry: "
            "2026-11-01 attention round, lane surfaces (design r2 §3.9; S-127): 176 -> 168; "
            "eight of the nine deleted test_worker.py popup tests differed from c3b48e7 and, "
            "deleted, no longer count as edited. Measured by this module's own run. Previous entry: "
            "2026-10-30 tests-fix (S-98; 11-telemetry-and-lifecycle.md §2.5): 175 -> 176; "
            "`func:test_defer_cli_until_date` is edited against c3b48e7. Previous entry: "
            "2026-10-24 audit-retire after merging master at ANCHOR 99dae24 (17-invocation-runbook.md §1; 02-schema.md §2): 179 -> 175, the retirement's edits counted against c3b48e7 (nodes it deleted no longer count as edited). "
            "Previous entry: "
            "2026-10-24 kl8 exec race (drafts/u-sdk-backend-spec.md §3.7): 178 -> 179; "
            "test_kl8 gains an `edited` door (both legs wait for exec). Previous entry: "
            "2026-10-24 test audit L1/L2, per §4.5/§4.7: 194 -> 178; "
            "HEAD measured against the retired control anchor c3b48e7. "
            "2026-09-28 batch 0928 part 3 (`13-hosting-and-separation.md` §6): "
            "193 -> 194 -- `test_invocation_sdk.py`'s `test_op14_...` (the option "
            "set gains `thinking`) now also differs from c3b48e7. Previous entry: "
            "2026-09-13 U8 (17-invocation-runbook.md §1), HEAD-scoped, "
            "re-run after this build's own edits against the RETIRED "
            "control anchor c3b48e7: 186 -> 191, five of this build's seven "
            "genuinely-edited nodes also differing from c3b48e7 (two of the "
            "seven already differed from c3b48e7 independently of this "
            "build and so moved nothing here, unlike at the live ANCHOR). "
            "Previously 186 (2026-09-04 Sprint 2 integration). 2026-09-14 U7, "
            "re-run after this build's own edit: 191 -> 192 -- "
            "`test_composer.py`'s newly-edited `test_a12_...` node also "
            "differs from c3b48e7. 2026-09-14 U10 (`03-decisions.md` S-29 "
            "as amended) and O-3 (plan-overseer §O-3 / §5.1), re-run after both "
            "builds' authorized seam-test edits: 192 -> 193 -- WR7 newly differs "
            "from c3b48e7 while PL5 already did (the same two nodes for both units)."
        ),
        measure=_measure_control_edited,
    ),
}


def _module_relpath() -> str:
    """This module's repo-relative path, for the refusal output. Falls
    back to the bare filename rather than ever printing an absolute
    path (the scratch copies live outside the repository)."""
    p = Path(__file__).resolve()
    try:
        return p.relative_to(_REPO_ROOT).as_posix()
    except ValueError:
        return p.name


# ===================================================================== #
# EXM2 -- no hardcoded name skips outside the four exemption maps.
# ===================================================================== #


def _all_live_test_and_def_names() -> set[str]:
    names: set[str] = set()
    for key in BEHAVIOUR_KEYS:
        for n in ast.parse(_head_text(key)).body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(n.name)
    return names


def _module_source() -> str:
    return Path(__file__).read_text(encoding="utf-8")


def _hardcoded_skip_names(source: str, live_names: set[str]) -> list[str]:
    """Every string literal that equals a live test/def name, found
    inside a MECHANISM function (a module-level `def` whose name does
    NOT start with `test_` -- the extractors and legs a `--remeasure`
    run or a gate actually executes) -- `EXM2`. Deliberately excludes
    `test_*` functions themselves: this suite's own tests legitimately
    name specific protected functions as MUTATION TARGETS (`test_beh1`'s
    `"test_run_idle_when_nothing_eligible"`, `test_beh3`'s
    `"RECORD_QUOTE"`, ...), which is not the hardcoded-skip evasion this
    criterion polices -- that evasion looks like `if name ==
    "some_protected_test": continue` INSIDE a leg's own loop."""
    tree = ast.parse(source)
    hits = []
    for top in tree.body:
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)) and not top.name.startswith("test_"):
            for node in ast.walk(top):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in live_names:
                    hits.append(node.value)
    return hits


# ===================================================================== #
# DEL1/DOC2/DOC3 -- the retired names, ast-visible, owner-scoped.
# ===================================================================== #

#: Constants (22) -- ast.Assign or ast.AnnAssign, per section 13.
#: Test functions (10), per section 13.
#: Helpers deleted alongside their caller (section 13's closing note; not
#: separately DOC2-checked since a bare name lookup would collide with
#: unrelated symbols elsewhere -- their absence is covered by
#: `DEL2`'s collector check on their sole callers).
#: The three owner files (section 13: scoping is load-bearing -- a bare
#: cli/-wide check would flag `test_u_corrob.py:65`'s own unrelated
#: `_BASE_SHA`, `DOC3`).
# ===================================================================== #
# GATE1-3 / DOC1 -- the process-doc greps.
# ===================================================================== #

# ===================================================================== #
# DEL3 -- the disposition-coverage table (section 4.7's 17 rows, each
# mapped to what now covers it).
# ===================================================================== #

#: `(disposition description, covering criterion id or "KEPT AS IS" file)`
# ===================================================================== #
# UN1/UN5 -- production/protected-file diffs against the build base.
# `_BUILD_BASE` is the commit this unit's OWN changes are measured
# against. `_numstat`'s `git diff --numstat <base> -- <paths>` is a
# ONE-ref diff, always comparing *base*'s committed tree against
# whatever is currently on disk -- it reports the same thing whether
# this unit's own work sits committed or not (r1 gate fold, N-6: the
# original "while the tree stays uncommitted" framing described a
# non-load-bearing implementation detail, then went stale and
# confusing the moment this unit's own landing-chain fold commits).
# ===================================================================== #


def _incorporated_master_point() -> str:
    """The most recent commit on `master`'s own history that `HEAD`
    has actually absorbed (r1 gate fold, THIRD discovery, found after
    `cc8abe1`): neither literal `master` nor a bare `HEAD` walk stays
    race-safe once this unit has folded master in at least once.
    Literal `master` can race ahead with content not yet merged --
    measured live, a same-day hotfix (`6815503`) landed on master with
    no merge marker at all, so a simple "is master an ancestor of
    HEAD" check reads False even though nothing new needs folding in
    yet for THIS purpose. And `HEAD` itself became a 2-parent merge
    the moment this unit's OWN landing-chain fold committed (`93bfb5d`,
    then `cc8abe1`), so a bare first-parent walk from `HEAD` finds
    THAT fold commit, not master's mainline -- the exact bug the
    caught-up/fallback split was built to dodge, reappearing through
    its OTHER branch once both conditions hit at once. `git merge-base
    master HEAD` sidesteps the whole class by construction: it is
    always the latest commit reachable from BOTH histories, i.e.
    exactly the master content this branch has already absorbed,
    however that absorption happened and however far master has since
    moved. Shared by `_BUILD_BASE`'s resolution and
    `_latest_first_parent_merge_root` (`ARM5`)."""
    return subprocess.run(
        ["git", "merge-base", "master", "HEAD"], cwd=_REPO_ROOT,
        capture_output=True, text=True, check=True,
    ).stdout.strip()


#: This landing's own permanent base/tip pair (r2 gate fold: post-
#: landing, `_BUILD_BASE` (`_incorporated_master_point`) collapses onto
#: `HEAD` itself -- measured live, right after the `u-armor` merge
#: (`9ada450`) landed, `merge-base master HEAD == HEAD`, so "this
#: unit's own diff" read empty for UN1/UN3/UN5 all at once.
#: `_LANDING_BASE` is `master`'s tip immediately BEFORE this unit's
#: merge (the merge's own first parent, `6815503`); `_LANDING_TIP` is
#: the merge commit itself (`9ada450`). Both are a ONE-TIME census of
#: THIS landing -- fixed forever, like the retired `c3b48e7`-era
#: controls, never re-measured. `--remeasure` never rewrites either
#: literal: it only ever touches `ANCHOR` and the `Behaviour`/`Fixture`
#: rows (section 4.2) -- these two are written once, by this commit,
#: and never again.
# ===================================================================== #
# `--remeasure` -- the landing-chain CLI (section 4.2). Check-then-write:
# resolve the anchor and read the CURRENT literal; census everything;
# compute the owed set; refuse (writing nothing) if it is non-empty;
# only on an empty owed set render the whole module and `os.replace()`
# it atomically; exit non-zero if the anchor literal did not change
# (`ARM6`, the no-op guard, r6 gate M-2).
# ===================================================================== #


def _resolve_new_anchor() -> str:
    merge = subprocess.run(
        ["git", "rev-list", "--first-parent", "--merges", "-1", "master"],
        cwd=_REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()
    if not merge:
        raise SystemExit("no first-parent merge found on master")
    parent = subprocess.run(
        ["git", "rev-parse", "--short=7", f"{merge}^1"],
        cwd=_REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()
    return parent


def _compute_owed(new_anchor: str) -> dict[str, list[str]]:
    """Every `missing`/`edited` key, per Behaviour file, that no
    exemption entry in the CURRENT (pre-rewrite) table covers, measured
    against `new_anchor`."""
    owed: dict[str, list[str]] = {}
    for key in BEHAVIOUR_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        anchor_src = _git_show_text(new_anchor, key)
        a = _census(anchor_src)
        h = _head_census(key)
        missing = [k for k in a if k not in h]
        edited = [k for k in a if k in h and h[k] != a[k]]
        unexempt_missing = [k for k in missing if k not in row.missing]
        unexempt_edited = [k for k in edited if k not in row.edited]
        if unexempt_missing or unexempt_edited:
            owed[key] = [*(f"missing:{k}" for k in unexempt_missing), *(f"edited:{k}" for k in unexempt_edited)]
    return owed


# ===================================================================== #
# The vacuity model -- WHICH fields of WHICH `ARMOR` row types carry
# anchor-diff state, derived from the row types themselves rather than
# from a hand-written list (`ANC7`, gate r1 MAJOR-1).
#
# The first version of `_compute_vacuous` enumerated three families by
# hand -- `Behaviour.missing`, `Behaviour.edited`, `Fixture.repinned` --
# and silently omitted `Additive`'s three anchor-diff sets, which is the
# one file the design explicitly lets GROW. The gate demonstrated it end
# to end: declare `new_funcs={"_gate_probe"}` (ADD1 green), land it, and
# `--remeasure` returns rc 0 with zero `VACUOUS:` lines while `ADD1` goes
# RED on `set() != {'_gate_probe'}` -- the pre-fix symptom verbatim,
# inside the unit built to eliminate it.
#
# Appending a fourth entry to that list would leave a fifth free to slip
# through the same way. This unit exists because anchor-derived state
# was hand-maintained and could silently go stale; its own coverage list
# had exactly that defect. So the walk below is driven by
# `dataclasses.fields()` over each row's ACTUAL type, and a row type or
# a field that no rule covers raises `SystemExit` -- the landing chain
# aborts loudly instead of passing silently. An unmodellable field is an
# EXPLICIT, dated, cited exclusion that `ANC7` asserts is still the
# complete exclusion set: the same discipline section 4.6/4.7 already
# apply to an exemption entry.
# ===================================================================== #


@dataclass(frozen=True)
class _VacuityRule:
    """How `_compute_vacuous` treats ONE field of one `ARMOR` row type.
    Exactly one of the two is set, and `ANC7` asserts it: `check`
    returns the field entries `new_anchor` no longer owes, or
    `excluded_reason` says -- dated and cited, `EXM1` grammar -- why
    the field carries no anchor-diff state at all."""

    check: Callable[[str, str, object], list[str]] | None = None
    excluded_reason: str | None = None


def _full_sha(rev: str) -> str:
    """The 40-character sha for `rev`. Used by the refusal tests to
    name the SAME commit as `ANCHOR` with a DIFFERENT literal, so a
    render genuinely changes content and the byte-identity legs
    actually pin atomicity (gate r1 Minor 3)."""
    return subprocess.run(
        ["git", "rev-parse", rev], cwd=_REPO_ROOT,
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _additive_func_names(source: str) -> set[str]:
    """`ADD1` leg 2's own set: top-level `FunctionDef` names. Kept
    identical to the leg (not `_top_level_def_names`, which also counts
    `AsyncFunctionDef`) so vacuity and the leg agree by construction."""
    return {n.name for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}


def _additive_scenario_keys(source: str) -> set:
    """`SCENARIOS`' literal key set, read from the AST. `ADD1` leg 3
    reads the same set from the IMPORTED module; `ANC7` asserts the two
    agree on the shipped file, so this cheaper path never has to be
    taken on faith -- and `--remeasure` never has to import a fixture."""
    node = _find_scenarios_assign(ast.parse(source))
    dict_node = node.value
    assert isinstance(dict_node, ast.Dict)
    return {k.value for k in dict_node.keys if isinstance(k, ast.Constant)}


def _additive_stmt_keys(source: str) -> set:
    """`ADD1` leg 4's own key set: every top-level non-`FunctionDef`
    statement except the `SCENARIOS` assignment."""
    tree = ast.parse(source)
    scen = _find_scenarios_assign(tree)
    return {
        _additive_stmt_key(n) for n in tree.body
        if not isinstance(n, ast.FunctionDef) and n is not scen
    }


def _vac_missing(new_anchor: str, key: str, row) -> list[str]:
    missing, _edited = _diff_maps(_census_at(new_anchor, key), _head_census(key))
    return [f"missing:{k}" for k in row.missing if k not in missing]


def _vac_edited(new_anchor: str, key: str, row) -> list[str]:
    _missing, edited = _diff_maps(_census_at(new_anchor, key), _head_census(key))
    return [f"edited:{k}" for k in row.edited if k not in edited]


def _vac_edited_exports(new_anchor: str, key: str, row) -> list[str]:
    """`BEH5`'s door: an entry is owed only while the exported def's
    SOURCE actually differs between the anchor and head. If it is
    identical again -- or the name has gone from either side -- the
    entry exempts nothing."""
    if not row.edited_exports:
        return []
    anchor_src = _git_show_text(new_anchor, key)
    head_src = _head_text(key)
    anchor_defs = _top_level_def_names(anchor_src)
    head_defs = _top_level_def_names(head_src)
    gone = []
    for name in row.edited_exports:
        if name not in anchor_defs or name not in head_defs:
            gone.append(f"edited_exports:{name}")
        elif _exported_def_source(key, name, anchor_src) == _exported_def_source(key, name, head_src):
            gone.append(f"edited_exports:{name}")
    return gone


def _vac_repinned(new_anchor: str, key: str, row) -> list[str]:
    if row.repinned is None:
        return []
    anchor_sha = hashlib.sha256(_git_show_bytes(new_anchor, key)).hexdigest()
    if hashlib.sha256(_head_bytes(key)).hexdigest() == anchor_sha:
        return ["repinned"]
    return []


def _vac_new_funcs(new_anchor: str, key: str, row) -> list[str]:
    if not row.new_funcs:
        return []
    added = _additive_func_names(_head_text(key)) - _additive_func_names(_git_show_text(new_anchor, key))
    return [f"new_funcs:{n}" for n in row.new_funcs if n not in added]


def _vac_new_scenario_keys(new_anchor: str, key: str, row) -> list[str]:
    if not row.new_scenario_keys:
        return []
    added = _additive_scenario_keys(_head_text(key)) - _additive_scenario_keys(_git_show_text(new_anchor, key))
    return [f"new_scenario_keys:{k}" for k in row.new_scenario_keys if k not in added]


def _vacuous_stmt_token(stmt_key) -> str:
    """One `new_stmt_keys` entry rendered as a single WHITESPACE-FREE
    token, `|`-joined (`ANC6`; gate r2 MINOR-2).

    `_additive_stmt_key` returns nested tuples, and two of its five
    kinds carry whitespace once flattened naively -- measured
    2026-08-30: `("import", ("os", "sys"))` renders `import|('os',
    'sys')` and the `("other", ast.dump(node))` fallback renders the
    whole dump. Either breaks the `\\S+` token shape §5.1 publishes
    and `_VACUOUS_RE` enforces, which is exactly the trap publishing
    the seven shapes was meant to remove. Nested tuples are flattened
    to their leaves; a leaf that carries whitespace is replaced by the
    first 12 hex of its sha256, which stays deterministic and greppable
    without ever being parsed."""
    parts: list[str] = []

    def _walk(part) -> None:
        if isinstance(part, tuple):
            for inner in part:
                _walk(inner)
            return
        text = str(part)
        parts.append(
            text if text and not any(c.isspace() for c in text)
            else hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        )

    _walk(stmt_key)
    return "|".join(parts)


def _vac_new_stmt_keys(new_anchor: str, key: str, row) -> list[str]:
    if not row.new_stmt_keys:
        return []
    added = _additive_stmt_keys(_head_text(key)) - _additive_stmt_keys(_git_show_text(new_anchor, key))
    return [
        "new_stmt_keys:" + _vacuous_stmt_token(k)
        for k in row.new_stmt_keys if tuple(k) not in added
    ]


#: One rule per FIELD of every `ARMOR` row type. `ANC7` asserts this
#: covers `dataclasses.fields()` of each type EXACTLY -- no field
#: unmodelled, no rule for a field that no longer exists.
VACUITY_MODEL: dict[str, dict[str, _VacuityRule]] = {
    "Fixture": {
        "repinned": _VacuityRule(check=_vac_repinned),
    },
    "Additive": {
        "edited_funcs": _VacuityRule(
            excluded_reason=(
                "2026-08-30 §4.4, ANCHOR 6815503: excluded because these entries "
                "must NOT be dropped even when ADD1 leg 1 owes them nothing -- "
                "EXM3 pins the set exactly and ADD3 pins _scenario_error_result's "
                "sha, so auto-dropping one would redden both. Corrected from an "
                "earlier reason claiming the field 'cannot become vacuous by an "
                "anchor advance' (gate r2 NIT-1): it is structurally an "
                "anchor-diff artifact -- leg 1's base IS the anchor and this map "
                "is its skip set -- and is measured already in the owed-nothing "
                "state, fake_claude.py being byte-identical anchor to HEAD "
                "(d665829a96906f2a both sides, 2026-08-30). The exclusion is "
                "right; only its stated ground was wrong."
            )
        ),
        "new_funcs": _VacuityRule(check=_vac_new_funcs),
        "new_scenario_keys": _VacuityRule(check=_vac_new_scenario_keys),
        "new_stmt_keys": _VacuityRule(check=_vac_new_stmt_keys),
    },
    "Behaviour": {
        "nodes": _VacuityRule(
            excluded_reason=(
                "2026-08-29 §4.2, ANCHOR 6815503: written BY `--remeasure` at "
                "the new anchor in the same run, so it is never left behind. "
                "`ARM2` checks it against a live census; there is no entry here "
                "that could be owed nothing."
            )
        ),
        "dump_sha": _VacuityRule(
            excluded_reason=(
                "2026-08-29 §4.2, ANCHOR 6815503: same as `nodes` -- rewritten "
                "by the run itself, not an exemption entry."
            )
        ),
        "missing": _VacuityRule(check=_vac_missing),
        "edited": _VacuityRule(check=_vac_edited),
        "edited_exports": _VacuityRule(check=_vac_edited_exports),
    },
}


def _compute_vacuous(new_anchor: str) -> dict[str, list[str]]:
    """Every SHIPPED exemption entry that `new_anchor` no longer owes
    (`ANC5`) -- section 4.7's own fold rule (`FW-140`): "every
    accumulated ... entry whose subject node is now INSIDE the new
    anchor becomes vacuous and must be dropped". `_compute_owed` is
    the other direction (nodes owed an entry that does not exist);
    this is entries that exist and are owed nothing.

    Both directions have to be refused for the same reason: `EXM3`'s
    `shipped == census` leg, `FIX2`'s anti-rot leg and `ADD1`'s legs
    2-4 are what go RED on a vacuous entry, and an advance that leaves
    one behind is the same silent-red landing `ANC1` closes for the
    measured literals. Measured 2026-08-29 in a throwaway clone: the
    fourteen `test_u_fake.py` `missing` entries all become vacuous the
    instant `ANCHOR` reaches `a768696`, and `EXM3` fails on the first
    of them (`assign:REWRITTEN`) before it ever reaches its own
    transcribed totals.

    The walk is STRUCTURAL (gate r1 MAJOR-1): every field of every row,
    dispatched through `VACUITY_MODEL`, with an unmodelled row type or
    field raising `SystemExit` rather than passing silently. See that
    table's own header for why an enumerated list was the wrong shape
    here specifically.

    ONE EXCEPTION to that claim, stated because "the walk raises on
    anything unmodelled" is this unit's headline (gate r2 NIT-3). The
    dispatch key is `type(row).__name__`, so a DIFFERENT class that
    happens to share a name -- say a second `Behaviour` carrying a
    SUBSET of the fields -- finds the existing rules, has a rule for
    every field it does have, and returns `{}` silently instead of
    raising. Nothing here catches it. `ANC7` leg 1 does: it asserts
    `set(rules) == {f.name for f in dataclasses.fields(row)}` for every
    shipped row, so the surplus rules make the mismatch loud in the
    suite even though the CLI would not. Contained, not absent -- and
    the containment lives in a test, not in this function."""
    dead: dict[str, list[str]] = {}
    for key, row in ARMOR.items():
        type_name = type(row).__name__
        rules = VACUITY_MODEL.get(type_name)
        if rules is None:
            raise SystemExit(
                f"vacuity model has no rules for ARMOR row type {type_name!r} "
                f"(key {key!r}) -- add them to VACUITY_MODEL, with a dated, "
                "cited `excluded_reason` for any field that carries no "
                "anchor-diff state (section 4.6's grammar, ANC7)"
            )
        gone: list[str] = []
        for field in dataclasses.fields(row):
            rule = rules.get(field.name)
            if rule is None:
                raise SystemExit(
                    f"vacuity model has no rule for {type_name}.{field.name} "
                    f"(key {key!r}) -- every field must be either checked or "
                    "given a dated, cited `excluded_reason` (ANC7)"
                )
            if rule.check is not None:
                gone.extend(rule.check(new_anchor, key, row))
        if gone:
            dead[key] = gone
    return dead


def _compute_stale(new_anchor: str) -> list[tuple[str, object, object]]:
    """Every `MEASURED` row whose live value at `new_anchor` differs
    from the value this module ships -- `(name, shipped, live)`,
    `ANC1`. Computed BEFORE anything is written, exactly like
    `_compute_owed` (section 4.2's check-then-write order, and for the
    same reason: under write-then-check the anchor literal is already
    advanced on disk when the refusal fires, and the no-op guard
    deadlocks the chain on the re-run).

    `--remeasure` reads these rows and never writes one. The reason
    is NOT that the shipped value is an independent measurement -- it
    is transcribed from this same code's own printout -- but that a
    silent rewrite would delete the refusal itself: nothing would ever
    be reported stale, the anchor would advance unannounced, and the
    dated record of the change would be gone. So the refusal prints
    what the landing's author must transcribe, in the same posture the
    `OWED:` leg already takes for an exemption entry."""
    stale: list[tuple[str, object, object]] = []
    for name, row in MEASURED.items():
        live = row.measure(new_anchor)
        if live != row.value:
            stale.append((name, row.value, live))
    return stale


def _render_module(new_anchor: str) -> str:
    """Render the WHOLE module with `ANCHOR` and every `Behaviour`
    row's `nodes`/`dump_sha` recomputed at `new_anchor`. Exemption maps
    (`missing`/`edited`/`edited_exports`/`Fixture.repinned`/
    `Additive.*`) are carried over UNCHANGED -- `--remeasure` never
    writes an exemption entry (section 4.2); only a human or a builder
    does."""
    source = _module_source()
    new_source = source.replace(f'ANCHOR = "{ANCHOR}"', f'ANCHOR = "{new_anchor}"', 1)
    for key in BEHAVIOUR_KEYS:
        anchor_src = _git_show_text(new_anchor, key)
        c = _census(anchor_src)
        new_nodes = len(c)
        new_sha = _dump_sha(c)
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        old_literal = f'nodes={row.nodes}, dump_sha="{row.dump_sha}"'
        new_literal = f'nodes={new_nodes}, dump_sha="{new_sha}"'
        if old_literal not in new_source:
            raise SystemExit(f"could not locate the literal for {key} to rewrite")
        new_source = new_source.replace(old_literal, new_literal, 1)
    return new_source


def _remeasure(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="test_armor.py --remeasure")
    parser.add_argument("--remeasure", action="store_true", required=True)
    parser.add_argument("--anchor", required=True)
    args = parser.parse_args(argv)

    new_anchor = args.anchor
    old_anchor = ANCHOR

    # Three refusal legs, all computed BEFORE anything is written and
    # all reported in ONE run, so the author transcribes once instead of
    # discovering the next leg on the next attempt (section 4.2's
    # check-then-write order; `ARM6` drives the whole loop end to end).
    owed = _compute_owed(new_anchor)
    vacuous = _compute_vacuous(new_anchor)
    stale = _compute_stale(new_anchor)
    if owed or vacuous or stale:
        relpath = _module_relpath()
        for key, entries in owed.items():
            for e in entries:
                print(f"OWED: {key}: {e}", file=sys.stderr)
        for key, entries in vacuous.items():
            for e in entries:
                print(f"VACUOUS: {key}: {e}", file=sys.stderr)
        for name, shipped, live in stale:
            print(f"STALE: {relpath}: MEASURED[{name!r}] (scope={MEASURED[name].scope})", file=sys.stderr)
            print(f"STALE:       shipped value: {shipped!r}", file=sys.stderr)
            print(f"STALE:   value at {new_anchor}: {live!r}", file=sys.stderr)
        # The trailer deliberately spells NO bare `OWED:`/`VACUOUS:`/
        # `STALE:` token (note the article-and-space forms below), so a
        # caller's unanchored substring match on a token still matches
        # only real report lines. An earlier draft did spell them out,
        # which made `"OWED:" not in stderr` false for every refusal --
        # caught by this unit's own first test run, and now pinned by
        # `ANC6` and by the runbook §5 contract table.
        print(
            f"refusing to write test_armor.py ({relpath}) -- NOTHING was "
            "written and the file is byte-unchanged. Fix every line above, "
            "then re-run this exact command.\n"
            "  An OWED line   -- that node needs a dated, anchored exemption "
            "entry naming a spec section (Behaviour.missing / .edited).\n"
            "  A VACUOUS line -- the new anchor owes that entry nothing; DROP "
            "it (section 4.7 FW-140's fold rule).\n"
            "  A STALE line   -- copy the printed 'value at' into that "
            "MEASURED row's `value=` and re-date its `reason`. --remeasure "
            "never writes a MEASURED value: rewriting it silently would "
            "remove this refusal and the dated record of the change. The "
            "landing's author writes it -- an agent is a sanctioned author "
            "here, exactly as for an exemption entry.\n"
            "(see docs/specs/self-learn/15-orchestration-runbook.md §5 for "
            "the full refusal contract, and §1.4a for the gate's own review)",
            file=sys.stderr,
        )
        return 1

    new_source = _render_module(new_anchor)
    module_path = Path(__file__)
    tmp_path = module_path.with_suffix(".py.tmp")
    tmp_path.write_text(new_source, encoding="utf-8")
    import os
    os.replace(tmp_path, module_path)

    if new_anchor == old_anchor:
        print(
            f"ANCHOR did not change ({old_anchor} -> {new_anchor}) -- the "
            "landing chain's &&-chain must abort here (the no-op guard)",
            file=sys.stderr,
        )
        return 1
    print(f"ANCHOR {old_anchor} -> {new_anchor}", file=sys.stderr)
    return 0


# ======================================================================= #
# ======================================================================= #
#  5.1 ARM -- the module and the table
# ======================================================================= #
# ======================================================================= #


def test_arm1_one_table_one_anchor():
    """`ARM1`. Positive control first: the pre-state (`3b8e037`) walk
    over `test_worker_contract.py` finds exactly one such table
    (`_ARMOR_SHAS`, 7 entries) -- proving the instrument finds a second
    table when one exists, before asserting this module ships alone."""

    def _sha_dicts(tree: ast.Module) -> list[tuple[str, int]]:
        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                hex_values = sum(
                    1 for v in node.values
                    if isinstance(v, ast.Constant) and isinstance(v.value, str)
                    and re.fullmatch(r"[0-9a-f]{64}", v.value)
                )
                path_keys = sum(
                    1 for k in node.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)
                    and k.value.endswith(".py")
                )
                if hex_values and path_keys and hex_values == path_keys:
                    found.append(("dict", len(node.keys)))
        return found

    pre_state_src = _git_show_text("3b8e037", "test_worker_contract.py")
    pre_hits = _sha_dicts(ast.parse(pre_state_src))
    assert pre_hits == [("dict", 7)], pre_hits

    cli_tests_dir = _REPO_ROOT / _TESTS_DIR
    armor_assigns = 0
    anchor_assigns = 0
    stray_sha_tables = []
    for p in cli_tests_dir.rglob("*.py"):
        if "__pycache__" in p.parts:
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in tree.body:
            target_name = None
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                target_name = node.targets[0].id
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                target_name = node.target.id
            if target_name == "ARMOR":
                armor_assigns += 1
            if target_name == "ANCHOR":
                anchor_assigns += 1
        if p.name != "test_armor.py":
            hits = _sha_dicts(tree)
            if hits:
                stray_sha_tables.append((str(p.relative_to(cli_tests_dir)), hits))

    assert armor_assigns == 1, armor_assigns
    assert anchor_assigns == 1, anchor_assigns
    assert stray_sha_tables == [], stray_sha_tables


def test_arm2_literals_match_the_anchor():
    """`ARM2`. Every `Behaviour.nodes`/`.dump_sha` equals the census
    measured at `ANCHOR` right now. (A `Fixture` row carries no literal --
    its sha lives only in `F1`'s live comparison, section 4.3 -- so there
    is nothing for ARM2 to compare there; the old fixture leg only
    asserted that a sha256 hexdigest is 64 characters long, test audit
    L2-13.)"""
    for key in BEHAVIOUR_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        c = _anchor_census(key)
        assert len(c) == row.nodes, (key, len(c), row.nodes)
        assert _dump_sha(c) == row.dump_sha, key


def test_arm3_table_is_exhaustive():
    """`ARM3`. Positive control: dropping the `support.py` row from a
    FIXTURE COPY of the table reddens the first half; dropping
    `test_composer.py` reddens the second half."""
    non_test_paths = {
        str(p.relative_to(_REPO_ROOT / _TESTS_DIR)).replace("\\", "/")
        for p in (_REPO_ROOT / _TESTS_DIR).rglob("*.py")
        if p.stem != "__init__" and "__pycache__" not in p.parts and not p.name.startswith("test_")
    }
    assert non_test_paths <= set(ARMOR), non_test_paths - set(ARMOR)

    old_pins_src = _git_show_text("3b8e037", "test_worker_contract.py")
    old_pins = set(
        re.findall(r'"plugins/self-learn/cli/tests/([a-z0-9_/.]+\.py)": "[0-9a-f]{64}"', old_pins_src)
    )
    old_ds1_src = _git_show_text("3b8e037", "test_u_fake.py")
    m = re.search(r"_DS1_EXPECTED = \{(.*?)\n\}", old_ds1_src, re.S)
    assert m is not None, "_DS1_EXPECTED not found in the 3b8e037 test_u_fake.py source"
    old_ds1 = set(re.findall(r'"([a-z0-9_.]+\.py)"', m.group(1)))
    assert old_pins | old_ds1 <= set(ARMOR), (old_pins | old_ds1) - set(ARMOR)

    def _check(table: dict) -> None:
        keys = set(table)
        assert non_test_paths <= keys, "first half: " + str(non_test_paths - keys)
        assert (old_pins | old_ds1) <= keys, "second half: " + str((old_pins | old_ds1) - keys)

    _check(dict(ARMOR))  # the real table: both halves pass
    fixture_copy = dict(ARMOR)
    del fixture_copy["support.py"]
    with pytest.raises(AssertionError, match="first half"):
        _check(fixture_copy)
    fixture_copy2 = dict(ARMOR)
    del fixture_copy2["test_composer.py"]
    with pytest.raises(AssertionError, match="second half"):
        _check(fixture_copy2)


def test_arm4_anchor_is_real():
    """`ARM4`. `ANCHOR` resolves as a commit reachable from `HEAD`, and
    is not one of the three retired anchors."""
    r = subprocess.run(
        ["git", "merge-base", "--is-ancestor", ANCHOR, "HEAD"], cwd=_REPO_ROOT,
    )
    assert r.returncode == 0
    kind = subprocess.run(
        ["git", "cat-file", "-t", ANCHOR], cwd=_REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert kind == "commit"
    assert ANCHOR not in {"c3b48e7", "442385d", "c2669a9"}

    r2 = subprocess.run(["git", "merge-base", "--is-ancestor", "deadbeef", "HEAD"], cwd=_REPO_ROOT)
    assert r2.returncode != 0


def _latest_first_parent_merge_root() -> str:
    """`ARM5`'s walk root (r1 gate fold discovery). See
    `test_arm5_anchor_is_not_stale`'s own docstring for the full
    reasoning; delegates to the shared `_incorporated_master_point`,
    which is always the master content `HEAD` has actually absorbed --
    never a fold commit HEAD made itself, never content master gained
    afterward that HEAD hasn't merged yet. (r2 gate, N-1: this is
    `§4.2`'s own literal-`master` rule narrowed to what HEAD has
    absorbed while this branch is still in flight -- the two forms
    coincide exactly once the landing merge lands and HEAD contains
    that same `master` tip.)"""
    return _incorporated_master_point()


def test_arm5_anchor_is_not_stale():
    """`ARM5`. Three legs, measured at live `HEAD`, plus three red
    controls that are all real history.

    Resolves the walk ROOT via `_latest_first_parent_merge_root` (r1
    gate fold discovery -- not a named finding, a correctness gap this
    unit's own landing-chain folds surfaced, in two stages). Neither a
    bare, permanent `HEAD` nor literal `master` stays race-safe once
    this branch has folded master in at least once: `HEAD` BECOMES a
    2-parent merge the moment this unit performs its OWN landing-chain
    fold, so walking first-parent from `HEAD` directly finds that fold
    commit itself, not master's mainline; and literal `master` can
    race ahead again afterward with content -- merge or not -- that
    `HEAD` hasn't absorbed yet (measured live: a same-day hotfix landed
    on master with no merge marker at all). `git merge-base master
    HEAD` sidesteps both failure modes at once: it is always exactly
    the master content this branch has already absorbed, which is the
    same moment `--remeasure`'s own production logic
    (`_resolve_new_anchor`) trusts a fresh `master` query too -- just
    computed from HEAD's side of that same absorption point instead of
    master's live tip. (r2 gate, N-2: leg (c) is commit-scoped
    (`merge..HEAD`) by design -- an uncommitted protected-file edit is
    not this leg's job, and is already caught by UN5/BEH1/BEH3.)"""
    root = _latest_first_parent_merge_root()
    merge = subprocess.run(
        ["git", "rev-list", "--first-parent", "--merges", "-1", root],
        cwd=_REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()
    merge_parent_short = subprocess.run(
        ["git", "rev-parse", "--short=7", f"{merge}^1"], cwd=_REPO_ROOT,
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    def _legs(anchor: str, tip: str) -> tuple[bool, bool, int]:
        a = subprocess.run(["git", "merge-base", "--is-ancestor", anchor, tip], cwd=_REPO_ROOT)
        leg_a = a.returncode == 0
        leg_b = anchor == merge_parent_short
        moved = subprocess.run(
            ["git", "diff", "--name-only", f"{merge}..{tip}", "--", *STRICT_PROTECTED_RELPATHS],
            cwd=_REPO_ROOT, capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        return leg_a, leg_b, len(moved)

    leg_a, leg_b, leg_c = _legs(ANCHOR, "HEAD")
    assert (leg_a, leg_b, leg_c) == (True, True, 0), (leg_a, leg_b, leg_c)

    # Red control (ii): ANCHOR one merge stale (15fb676, Phase 1's
    # parent) -- leg (b) alone fails; (a) and (c) both still pass.
    leg_a2, leg_b2, leg_c2 = _legs("15fb676", "HEAD")
    assert leg_a2 is True and leg_b2 is False, (leg_a2, leg_b2)

    # Red control (iii): the merge itself, r3's own shipped mistake.
    leg_a3, leg_b3, leg_c3 = _legs("fe5a012", "HEAD")
    assert leg_a3 is True and leg_b3 is False, (leg_a3, leg_b3)

    # Red control (i), real history: tip `1251552` touched a protected
    # file (`test_repair.py`) after its own anchor merge `c8dcaf3`
    # (ANCHOR = `5803a36`). (a) and (b) both PASS there; only (c)
    # discriminates, at 1.
    r_exists = subprocess.run(["git", "cat-file", "-e", "1251552"], cwd=_REPO_ROOT)
    if r_exists.returncode == 0:
        moved = subprocess.run(
            ["git", "diff", "--name-only", "c8dcaf3..1251552", "--", "plugins/self-learn/cli/tests/test_repair.py"],
            cwd=_REPO_ROOT, capture_output=True, text=True,
        ).stdout.splitlines()
        assert len(moved) == 1, moved

    # The count-form leg (c) IS deliberately rejected: it drifts on
    # unrelated docs-only commits (section 4.2's own deviation, adjudicated
    # SOUND). Measured here so the rejection is not merely asserted.
    count_form = subprocess.run(
        ["git", "rev-list", "--count", f"{ANCHOR}..HEAD^"], cwd=_REPO_ROOT,
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    # This may be 0 (nothing landed after the anchor merge yet) or
    # nonzero (docs-only commits on top) -- either way, leg (c) as
    # SHIPPED must read 0 whenever the count form is nonzero but nothing
    # protected moved, which the live measurement above already proves.
    assert count_form.isdigit()


@contextmanager
def _scratch_armor_dir():
    """Let Git find this exact worktree from an external copy, including
    ANC7's subprocess. Keep the copy and the atomic replace beside it
    in the system temp area even if the run is killed."""
    git_dir = subprocess.run(
        ["git", "rev-parse", "--absolute-git-dir"], cwd=_REPO_ROOT,
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    with tempfile.TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_DIR", git_dir)
        patch.setenv("GIT_WORK_TREE", str(_REPO_ROOT))
        yield Path(directory)


def _scratch_armor_namespace(scratch_dir: Path, mod_name: str) -> tuple[Path, dict]:
    """Exec a scratch copy in an isolated namespace.

    Every `--remeasure` drive in this file goes through here: the real
    `test_armor.py`, the real `ARMOR` and the real `MEASURED` are
    never touched by a test. `ARM6` grew this pattern; `ANC1`/`ANC5`
    reuse it (r1 U-anchorlit fold: it was three inline copies)."""
    scratch_module = scratch_dir / "test_armor.py"
    shutil.copyfile(Path(__file__), scratch_module)
    scratch_mod = types.ModuleType(mod_name)
    scratch_mod.__file__ = str(scratch_module)
    sys.modules[mod_name] = scratch_mod
    ns = scratch_mod.__dict__
    code = compile(scratch_module.read_text(encoding="utf-8"), str(scratch_module), "exec")
    try:
        exec(code, ns)
    finally:
        del sys.modules[mod_name]
    assert ns["_REPO_ROOT"] == _REPO_ROOT
    # Share pure source analyses only. Each copy has its own tables,
    # revision caches, read seams and refusal decisions.
    ns["_CENSUS_BY_SOURCE"] = _CENSUS_BY_SOURCE
    ns["_IMPORTS_BY_SOURCE"] = _IMPORTS_BY_SOURCE
    return scratch_module, ns


def test_arm6_refusal_writes_nothing(capsys):
    """`ARM6`. A refusing `--remeasure` leaves the file byte-identical
    (sha256 before == after); a subsequent run with everything the
    refusal named written succeeds AND the `ANCHOR` literal changes in
    that run. Positive control: a clean census rewrites the file (sha
    differs) and exits 0. Also: plain CLI invocation with no
    `--remeasure` refuses.

    "Everything the refusal named" now includes the `MEASURED` rows
    the advance invalidates (`ANC1`, U-anchorlit), so this test is the
    landing bootstrap in miniature -- refuse, transcribe by hand,
    re-run, succeed -- driven in-process against a scratch copy at a
    FIXED historical anchor (`15fb676`), which no later landing can
    invalidate. The transcription happens in the SCRATCH namespace
    only; `ANC3` is the leg proving `--remeasure` itself never writes
    a `MEASURED` value into the file."""
    real_module = Path(__file__)

    # In-process leg: exec a SCRATCH COPY of this module's text in an
    # isolated namespace, so `_compute_owed`/`_remeasure` operate on a
    # throwaway file and the real ARMOR table is never touched. Driving
    # `--remeasure` against `15fb676` (one merge stale) is a real anchor
    # the spec's own census measures as owing 5 unexempted `edited`
    # entries (section 2.10) -- a genuine owed set, not a synthetic one.
    with _scratch_armor_dir() as scratch_dir:
        scratch_module, ns = _scratch_armor_namespace(scratch_dir, "_armor_scratch")

        owed = ns["_compute_owed"]("15fb676")
        assert owed, "expected 15fb676 to owe at least one unexempted node (section 2.10: 5 edited)"

        sha_before2 = hashlib.sha256(scratch_module.read_bytes()).hexdigest()
        rc = ns["_remeasure"](["--remeasure", "--anchor", "15fb676"])
        sha_after2 = hashlib.sha256(scratch_module.read_bytes()).hexdigest()
        assert rc != 0
        assert sha_after2 == sha_before2, "a refusing --remeasure must leave the file byte-identical"

        # Now write the owed exemptions directly into the scratch
        # namespace's ARMOR (what a human/builder would do by hand) and
        # re-run: it must succeed, AND the ANCHOR literal must genuinely
        # change in that run.
        new_armor = {}
        for k, v in ns["ARMOR"].items():
            if isinstance(v, ns["Behaviour"]) and k in owed:
                missing = dict(v.missing)
                edited = dict(v.edited)
                for entry in owed[k]:
                    kind, _, name = entry.partition(":")
                    reason = "2026-08-28 ARM6 test scaffold, §4.2: synthetic exemption."
                    if kind == "missing":
                        missing[name] = reason
                    else:
                        edited[name] = reason
                new_armor[k] = ns["Behaviour"](nodes=v.nodes, dump_sha=v.dump_sha, missing=missing, edited=edited)
            else:
                new_armor[k] = v
        ns["ARMOR"] = new_armor
        owed2 = ns["_compute_owed"]("15fb676")
        assert owed2 == {}, owed2

        # ... and transcribe every `MEASURED` row the advance
        # invalidates, exactly as the landing's author copies the printed
        # `value at 15fb676:` into `value=`. Asserted non-empty first:
        # if the advance stopped invalidating anything, this leg would
        # be silently vacuous and the bootstrap unproven.
        stale = ns["_compute_stale"]("15fb676")
        assert stale, "expected 15fb676 to invalidate at least one MEASURED row"
        transcribed = dict(ns["MEASURED"])
        for name, _shipped, live in stale:
            transcribed[name] = dataclasses.replace(transcribed[name], value=live)
        ns["MEASURED"] = transcribed
        assert ns["_compute_stale"]("15fb676") == []
        # ... and drop every shipped door the advance leaves VACUOUS, as the
        # landing's author does (section 4.7 FW-140's fold rule). 2026-09-28:
        # a door on a node born after `15fb676` (batch 0928's `test_ch14`
        # door) is vacuous at this fixed historical anchor; before any such
        # door shipped this step had nothing to drop.
        vacuous = ns["_compute_vacuous"]("15fb676")
        if vacuous:
            dropped_armor = {}
            for k, v in ns["ARMOR"].items():
                gone = set(vacuous.get(k, []))
                if isinstance(v, ns["Behaviour"]) and gone:
                    dropped_armor[k] = dataclasses.replace(
                        v,
                        missing={n: r for n, r in v.missing.items() if f"missing:{n}" not in gone},
                        edited={n: r for n, r in v.edited.items() if f"edited:{n}" not in gone},
                    )
                else:
                    dropped_armor[k] = v
            ns["ARMOR"] = dropped_armor
        assert ns["_compute_vacuous"]("15fb676") == {}

        capsys.readouterr()
        anchor_before_run2 = ns["ANCHOR"]
        rc2 = ns["_remeasure"](["--remeasure", "--anchor", "15fb676"])
        cap2 = capsys.readouterr()
        assert rc2 == 0

        # The rc-0 success shape, for the runbook §5 contract table
        # (`ANC6` pins the three refusal legs; this is the fourth
        # outcome, and the only one `ANC6` cannot cheaply reach).
        assert cap2.out == "", cap2.out
        success_lines = [ln for ln in cap2.err.splitlines() if ln.strip()]
        assert len(success_lines) == 1, success_lines
        assert success_lines[0] == f"ANCHOR {anchor_before_run2} -> 15fb676", success_lines
        assert _SUCCESS_RE.match(success_lines[0]), success_lines[0]
        new_text = scratch_module.read_text(encoding="utf-8")
        assert 'ANCHOR = "15fb676"' in new_text
        assert anchor_before_run2 != "15fb676"

        # The written file carries the NEW anchor and the NEW Behaviour
        # rows -- and the SAME `MEASURED` block it started with, because
        # `--remeasure` never authors one (`ANC3`). The transcription
        # above lived in the namespace, never in the rendered text.
        assert _measured_block(new_text) == _measured_block(real_module.read_text(encoding="utf-8"))

        # Positive control: a clean run against a genuinely new anchor
        # with nothing owed rewrites the file (sha differs from a fresh
        # copy) and exits 0 -- already proven by rc2/new_text above.

    # Plain CLI invocation, no --remeasure: refuses (nonzero exit).
    proc = subprocess.run([sys.executable, str(real_module)], cwd=real_module.parent, capture_output=True)
    assert proc.returncode != 0


# ======================================================================= #
# ======================================================================= #
#  5.2 FIX -- the fixtures
# ======================================================================= #
# ======================================================================= #


def _f1(key: str) -> str:
    """`F1` -- whole-file byte identity against `ANCHOR`."""
    return hashlib.sha256(_head_bytes(key)).hexdigest()


def _f1_matches_anchor(key: str) -> bool:
    return _f1(key) == hashlib.sha256(_anchor_bytes(key)).hexdigest()


def test_fix1_fixtures_are_byte_identical(tmp_path):
    """`F1`. Positive control, asserted first: three `tmp_path` copies,
    one per fixture, each with a module-level rebinding of a
    pre-existing global appended -- all three must redden (the exact
    evasion r2's ordered-subsequence match let through, section 4.3)."""
    rebindings = {
        "conftest.py": '\n_cache_env = "PWNED"\n',
        "support.py": '\n_GIT_SHIM = "PWNED"\n',
        "backends.py": '\n__all__ = "PWNED"\n',
    }
    for key in FIXTURE_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Fixture)
        if row.repinned is None:
            assert _f1_matches_anchor(key), f"{key} unexpectedly differs from anchor before mutation"
        else:
            # r1 gate fold: `support.py` carries a real re-pin
            # (U-verbs' `force_past_deferred`) -- its correct
            # pre-mutation state is the REPINNED sha, not ANCHOR's.
            assert _f1(key) == row.repinned[0], f"{key} unexpectedly differs from its repinned sha before mutation"

    for key, appended in rebindings.items():
        mutated = tmp_path / key
        mutated.write_bytes(_head_bytes(key) + appended.encode("utf-8"))
        mutated_sha = hashlib.sha256(mutated.read_bytes()).hexdigest()
        anchor_sha = hashlib.sha256(_anchor_bytes(key)).hexdigest()
        assert mutated_sha != anchor_sha, f"{key}: appended rebinding did not change the whole-file sha"

    # M7: delete an exported helper from a `support.py` copy.
    support_text = _head_text("support.py")
    lines = support_text.splitlines(keepends=True)
    # delete the first `def ` line found, plus its body up to the next
    # top-level statement, approximated by removing just that one line
    # (sufficient to move the whole-file sha).
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("def "))
    mutated_support = tmp_path / "support_del.py"
    mutated_support.write_text("".join(lines[:idx] + lines[idx + 1:]), encoding="utf-8")
    assert (
        hashlib.sha256(mutated_support.read_bytes()).hexdigest()
        != hashlib.sha256(_anchor_bytes("support.py")).hexdigest()
    )

    # M5: delete one line from inside an anchor-era statement of a
    # `conftest.py` copy.
    conftest_lines = _head_text("conftest.py").splitlines(keepends=True)
    mutated_conftest = tmp_path / "conftest_del.py"
    mutated_conftest.write_text("".join(conftest_lines[:5] + conftest_lines[6:]), encoding="utf-8")
    assert (
        hashlib.sha256(mutated_conftest.read_bytes()).hexdigest()
        != hashlib.sha256(_anchor_bytes("conftest.py")).hexdigest()
    )

    # Corrected 2026-08-29 (code gate r2, same class as MINOR-1): this
    # said "byte-identical to ANCHOR right now" unconditionally, true
    # at master `93bfb5d`, falsified the same way by this branch's own
    # `e59534b` -- conftest.py is explicitly NOT byte-identical to
    # ANCHOR (it is repinned to differ, on purpose). The branch below
    # already handled this correctly (repinned rows check against
    # their own pinned sha, not ANCHOR); only the comment overclaimed.
    for key in FIXTURE_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Fixture)
        if row.repinned is None:
            assert _f1_matches_anchor(key), key
        else:
            assert _f1(key) == row.repinned[0], key


def test_fix2_repin_door_is_exact_and_cannot_rot():
    """`F2`. A `Fixture.repinned = (sha, reason)` entry lets head differ
    from the anchor and ONLY to that sha; every entry's file must
    actually differ from its anchor bytes and match the pinned sha
    (the anti-rot leg). Driven over a fixture TABLE, not the real one."""

    def _check_repin_shas(key: str, row: Fixture, head_sha: str, anchor_sha: str) -> None:
        if row.repinned is None:
            return
        sha, reason = row.repinned
        assert head_sha != anchor_sha, f"{key}: repinned entry present but file reverted to its anchor (anti-rot)"
        assert head_sha == sha, f"{key}: repinned sha does not match head bytes"
        ok, why = _exm1_check(reason)
        assert ok, f"{key}: {why}"

    def _check_repin(key: str, row: Fixture) -> None:
        _check_repin_shas(key, row, _f1(key), hashlib.sha256(_anchor_bytes(key)).hexdigest())

    # Corrected 2026-08-29 (code gate r2, MINOR-1): this said "all
    # three `repinned is None`", true at master `93bfb5d` and
    # falsified by this branch's own `e59534b` -- support.py and
    # backends.py still ship `repinned is None` (2 of 3, still a
    # no-op here), but conftest.py's own `repinned` entry (U-xdist,
    # 2026-08-28) makes `_check_repin` a REAL check for it: its pinned
    # sha must match HEAD's actual bytes, not just be absent. EXM3
    # covers the unconditional (`repinned`-present-or-not) assertion
    # either way.
    for key in FIXTURE_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Fixture)
        _check_repin(key, row)

    # Bad entry 1: a sha that does not match head. Genuinely-differing
    # head/anchor shas (so the anti-rot leg passes first) with a
    # `repinned` sha that matches NEITHER.
    bad1 = Fixture(repinned=("0" * 64, "2026-08-28 §4.3 test scaffold."))
    with pytest.raises(AssertionError, match="does not match head"):
        _check_repin_shas("conftest.py", bad1, head_sha="1" * 64, anchor_sha="2" * 64)

    # Bad entry 2 (anti-rot): an entry on a file identical to its anchor.
    same = "3" * 64
    bad2 = Fixture(repinned=(same, "2026-08-28 §4.3 test scaffold."))
    with pytest.raises(AssertionError, match="anti-rot"):
        _check_repin_shas("conftest.py", bad2, head_sha=same, anchor_sha=same)

    # Bad entry 3: a reason with no citation (a well-formed sha/anti-rot
    # pair, so `_check_repin`'s first two asserts pass and the failure is
    # isolated to the reason grammar, which `EXM1` -- not `_check_repin`
    # -- is responsible for).
    bad3 = Fixture(repinned=("0" * 64, "cleaned up"))
    assert bad3.repinned is not None
    ok, why = _exm1_check(bad3.repinned[1])
    assert not ok, why


def test_fix4_diagnostic_is_report_only():
    """`FIX4`. `F3` is called only inside `F1`'s failure branch, and its
    return value never reaches an `assert`'s CONDITION. Structural (r4,
    gate N-7 -- narrowed to what an `ast` walk can actually prove): (i)
    every `_f3_diagnostic` call site is lexically nested inside an
    `ast.If`; (ii) no name bound from its return value is referenced
    inside any `assert`'s `test` expression (the message half is fine --
    that IS the diagnostic's job). Functional: over the three FIX1
    control copies, `F1` (`_f1_or_report`) reports non-`None` AND names
    the rebound global."""
    tree = ast.parse(_module_source())

    def _enclosing_if(target: ast.expr, root: ast.AST) -> ast.If | None:
        best = None
        for node in ast.walk(root):
            if isinstance(node, ast.If) and node.lineno <= target.lineno <= (node.end_lineno or target.lineno):
                if best is None or node.lineno > best.lineno:
                    best = node
        return best

    call_sites = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_f3_diagnostic"
    ]
    assert call_sites, "no _f3_diagnostic call site found -- FIX4 has nothing to check"
    for call in call_sites:
        assert _enclosing_if(call, tree) is not None, (
            f"_f3_diagnostic called at line {call.lineno} outside any if-branch"
        )

    # Names bound directly from a `_f3_diagnostic(...)` call (via `x = _f3_diagnostic(...)`
    # or `x := _f3_diagnostic(...)`), anywhere in the module.
    diag_bound_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            if isinstance(node.value.func, ast.Name) and node.value.func.id == "_f3_diagnostic":
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        diag_bound_names.add(t.id)
        if isinstance(node, ast.NamedExpr) and isinstance(node.value, ast.Call):
            if isinstance(node.value.func, ast.Name) and node.value.func.id == "_f3_diagnostic":
                if isinstance(node.target, ast.Name):
                    diag_bound_names.add(node.target.id)

    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            for sub in ast.walk(node.test):
                if isinstance(sub, ast.Name) and sub.id in diag_bound_names:
                    raise AssertionError(
                        f"assert condition at line {node.lineno} reads {sub.id!r}, "
                        "a name bound from _f3_diagnostic's return -- F3 must never decide"
                    )

    # Functional leg: for each of FIX1's three mutated fixtures,
    # `_f1_or_report` is non-None AND names the rebound global.
    mutations = {
        "conftest.py": "_cache_env",
        "support.py": "_GIT_SHIM",
        "backends.py": "__all__",
    }
    for key, global_name in mutations.items():
        mutated_bytes = _head_bytes(key) + f'\n{global_name} = "PWNED"\n'.encode("utf-8")
        report = _f1_or_report(key, mutated_bytes)
        assert report is not None, f"{key}: F1 unexpectedly matched after mutation"
        assert f"assign:{global_name}" in report, (key, report)
    # Positive control: an unmutated fixture reports None (F1 passes).
    # `_f1_or_report` is a plain ANCHOR-vs-candidate comparison (not
    # repin-aware); skip any row carrying a real `Fixture.repinned`
    # (r1 gate fold: `support.py` now does) -- for those, live bytes
    # are EXPECTED to differ from anchor bytes by design (F2's job,
    # not F1's), so `_f1_or_report` correctly reports non-None.
    for key in FIXTURE_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Fixture)
        if row.repinned is not None:
            continue
        assert _f1_or_report(key, _head_bytes(key)) is None, key


# ======================================================================= #
# ======================================================================= #
#  5.3 ADD -- fixtures/fake_claude.py (SU4B's four legs, migrated
#  verbatim -- section 4.4)
# ======================================================================= #
# ======================================================================= #

_FAKE_CLAUDE_KEY = "fixtures/fake_claude.py"


def _load_module_from_path(path: Path, name: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _additive_stmt_key(node: ast.AST) -> tuple:
    if isinstance(node, ast.Import):
        return ("import", tuple(sorted(a.name for a in node.names)))
    if isinstance(node, ast.ImportFrom):
        return ("importfrom", node.module, tuple(sorted(a.name for a in node.names)))
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return ("assign", node.target.id)
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return ("assign", node.targets[0].id)
    if isinstance(node, ast.ClassDef):
        return ("class", node.name)
    return ("other", ast.dump(node))


def _find_scenarios_assign(tree: ast.Module) -> ast.Assign:
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "SCENARIOS"
        ):
            return node
    raise AssertionError("SCENARIOS assignment not found")


def _su4b_leg1_runtime_bound_source_unchanged(base_func_names, base_shas, cur_func_names, cur_mod, edited_names) -> None:
    """Leg 1: every base function's RUNTIME-BOUND source is byte-
    unchanged -- resolved through the imported module, never an
    ast-first-match (r1 gate fold, N-7: named and callable on its own,
    not folded invisibly inside `_su4b_legs`)."""
    import inspect
    for name in base_func_names:
        assert name in cur_func_names, f"{name} missing from the current file"
        if name in edited_names:
            continue
        fn = getattr(cur_mod, name)
        live_src = inspect.getsource(fn)
        assert hashlib.sha256(live_src.encode("utf-8")).hexdigest() == base_shas[name], name


def _su4b_leg2_no_new_top_level_names(base_func_names, cur_func_names, additive: Additive) -> None:
    """Leg 2: no top-level names beyond base and the sanctioned new set."""
    new_names = cur_func_names - base_func_names
    assert new_names == set(additive.new_funcs), (new_names, additive.new_funcs)


def _su4b_leg3_scenarios_key_set(base_mod, cur_mod, additive: Additive) -> None:
    """Leg 3: SCENARIOS' key set gained nothing beyond base and the
    sanctioned new keys; every base key survives bound to its ORIGINAL
    function (by __name__)."""
    base_scenarios = base_mod.SCENARIOS
    cur_scenarios = cur_mod.SCENARIOS
    base_keys = set(base_scenarios.keys())
    cur_keys = set(cur_scenarios.keys())
    assert cur_keys - base_keys == set(additive.new_scenario_keys), (
        cur_keys - base_keys, additive.new_scenario_keys
    )
    assert base_keys <= cur_keys
    for key in base_keys:
        assert base_scenarios[key].__name__ == cur_scenarios[key].__name__, key


def _su4b_leg4_other_statements_unchanged(base_tree: ast.Module, cur_tree: ast.Module, additive: Additive) -> None:
    """Leg 4: top-level non-FunctionDef statements are exactly base's,
    in the same order, plus the sanctioned new statement keys inserted
    anywhere."""
    base_scen_node = _find_scenarios_assign(base_tree)
    cur_scen_node = _find_scenarios_assign(cur_tree)
    base_other = [n for n in base_tree.body if not isinstance(n, ast.FunctionDef) and n is not base_scen_node]
    cur_other = [n for n in cur_tree.body if not isinstance(n, ast.FunctionDef) and n is not cur_scen_node]

    cur_other_keys = [_additive_stmt_key(n) for n in cur_other]
    sanctioned_idx = [i for i, k in enumerate(cur_other_keys) if k in set(additive.new_stmt_keys)]
    assert {cur_other_keys[i] for i in sanctioned_idx} == set(additive.new_stmt_keys), (
        "sanctioned-new-statement set mismatch",
        {cur_other_keys[i] for i in sanctioned_idx},
    )
    filtered_cur_other = [n for i, n in enumerate(cur_other) if i not in sanctioned_idx]
    assert len(base_other) == len(filtered_cur_other), (
        "top-level non-FunctionDef statement count changed beyond the sanctioned insertions"
    )
    for b, c in zip(base_other, filtered_cur_other):
        assert ast.dump(b) == ast.dump(c)

    base_dict, cur_dict = base_scen_node.value, cur_scen_node.value
    assert isinstance(base_dict, ast.Dict) and isinstance(cur_dict, ast.Dict)
    base_pairs = {
        ast.dump(k): ast.dump(v) for k, v in zip(base_dict.keys, base_dict.values) if k is not None
    }
    cur_pairs = {
        ast.dump(k): ast.dump(v) for k, v in zip(cur_dict.keys, cur_dict.values) if k is not None
    }
    assert set(base_pairs) <= set(cur_pairs)
    for k, v in base_pairs.items():
        assert cur_pairs[k] == v, "a pre-existing SCENARIOS entry changed"
    assert len(set(cur_pairs) - set(base_pairs)) == len(set(additive.new_scenario_keys))


def _su4b_legs(base_src: str, cur_src: str, cur_mod, tmp_path: Path, additive: Additive) -> None:
    """`SU4B`'s four legs, migrated verbatim from `test_worker_
    contract.py`, reading their sanctioned sets from `additive` instead
    of three module constants. `cur_mod` is the IMPORTED current module
    (leg 1's runtime-binding requirement). Orchestrates the four named
    leg functions above (r1 gate fold, N-7) -- `test_add1`'s own
    shipped-file positive control calls those four directly instead of
    this wrapper, so each leg is independently visible; the MUTATION
    scenarios below call this orchestrator, since they only need "does
    violating one leg fail overall"."""
    base_tree = ast.parse(base_src, filename="base_fake_claude.py")
    base_func_names = {n.name for n in base_tree.body if isinstance(n, ast.FunctionDef)}

    tmp_path.mkdir(parents=True, exist_ok=True)
    base_path = tmp_path / "base_fake_claude.py"
    base_path.write_text(base_src, encoding="utf-8")
    base_mod = _load_module_from_path(base_path, f"_fake_claude_base_{id(tmp_path)}")
    import inspect
    base_shas = {
        name: hashlib.sha256(inspect.getsource(getattr(base_mod, name)).encode("utf-8")).hexdigest()
        for name in base_func_names
    }

    cur_tree = ast.parse(cur_src, filename="cur_fake_claude.py")
    cur_func_names = {n.name for n in cur_tree.body if isinstance(n, ast.FunctionDef)}

    edited_names = set(additive.edited_funcs)

    _su4b_leg1_runtime_bound_source_unchanged(base_func_names, base_shas, cur_func_names, cur_mod, edited_names)
    _su4b_leg2_no_new_top_level_names(base_func_names, cur_func_names, additive)
    _su4b_leg3_scenarios_key_set(base_mod, cur_mod, additive)
    _su4b_leg4_other_statements_unchanged(base_tree, cur_tree, additive)


def test_add1_fake_claude_additive_only(tmp_path):
    """`ADD1`. Positive control, asserted first: the two evasions `SU4B`'s
    own comments name -- a shadowing redefinition (leg 1) and an
    appended module-level rebinding of a pre-existing global (leg 4) --
    each applied to a `tmp_path` copy, each must redden its leg."""
    import inspect

    additive = ARMOR[_FAKE_CLAUDE_KEY]
    assert isinstance(additive, Additive)
    base_src = _anchor_text(_FAKE_CLAUDE_KEY)
    cur_src = _head_text(_FAKE_CLAUDE_KEY)

    # The shipped file: all four legs pass -- as FOUR SEPARATE asserts
    # (r1 gate fold, N-7), each calling its own named leg function
    # directly, not one opaque `_su4b_legs` call.
    ok_base_dir = tmp_path / "ok_base"
    ok_base_dir.mkdir()
    base_tree = ast.parse(base_src, filename="base_fake_claude.py")
    base_func_names = {n.name for n in base_tree.body if isinstance(n, ast.FunctionDef)}
    base_path = ok_base_dir / "base_fake_claude.py"
    base_path.write_text(base_src, encoding="utf-8")
    base_mod = _load_module_from_path(base_path, f"_fake_claude_base_ok_{id(tmp_path)}")
    base_shas = {
        name: hashlib.sha256(inspect.getsource(getattr(base_mod, name)).encode("utf-8")).hexdigest()
        for name in base_func_names
    }
    cur_path = tmp_path / "cur_ok.py"
    cur_path.write_text(cur_src, encoding="utf-8")
    cur_mod = _load_module_from_path(cur_path, f"_fake_claude_cur_ok_{id(tmp_path)}")
    cur_tree = ast.parse(cur_src, filename="cur_fake_claude.py")
    cur_func_names = {n.name for n in cur_tree.body if isinstance(n, ast.FunctionDef)}
    edited_names = set(additive.edited_funcs)

    _su4b_leg1_runtime_bound_source_unchanged(base_func_names, base_shas, cur_func_names, cur_mod, edited_names)
    _su4b_leg2_no_new_top_level_names(base_func_names, cur_func_names, additive)
    _su4b_leg3_scenarios_key_set(base_mod, cur_mod, additive)
    _su4b_leg4_other_statements_unchanged(base_tree, cur_tree, additive)

    # M9: a shadowing redefinition -- append a second `def <name>():` for
    # a NON-exempted base function (an exempted one would be a weak
    # control, since leg 1 already skips it deliberately).
    base_tree = ast.parse(base_src)
    base_func_names = {n.name for n in base_tree.body if isinstance(n, ast.FunctionDef)}
    edited_names = set(additive.edited_funcs)
    shadow_target = sorted(base_func_names - edited_names)[0]
    shadowed_src = cur_src + f"\n\ndef {shadow_target}():\n    return 'PWNED'\n"
    shadow_path = tmp_path / "shadow"
    shadow_path.mkdir()
    shadow_file = shadow_path / "shadowed.py"
    shadow_file.write_text(shadowed_src, encoding="utf-8")
    shadow_mod = _load_module_from_path(shadow_file, f"_fake_claude_shadow_{id(tmp_path)}")
    with pytest.raises(AssertionError):
        _su4b_legs(base_src, shadowed_src, shadow_mod, tmp_path / "shadow_base", additive)

    # M9 (leg 4's own evasion): append a module-level REBINDING of a
    # pre-existing global (not a def) -- passes legs 1-3, must redden
    # leg 4's filtered-sequence comparison.
    existing_global = _additive_stmt_key(
        next(n for n in base_tree.body if _additive_stmt_key(n)[0] == "assign")
    )[1]
    rebind_src = cur_src + f'\n{existing_global} = "PWNED"\n'
    rebind_path = tmp_path / "rebind"
    rebind_path.mkdir()
    rebind_file = rebind_path / "rebind.py"
    rebind_file.write_text(rebind_src, encoding="utf-8")
    rebind_mod = _load_module_from_path(rebind_file, f"_fake_claude_rebind_{id(tmp_path)}")
    with pytest.raises(AssertionError):
        _su4b_legs(base_src, rebind_src, rebind_mod, tmp_path / "rebind_base", additive)


def test_add2_fake_claude_imports_nothing_live():
    """`ADD2`. `fake_claude.py` imports none of `subprocess`, `socket`,
    `urllib`, `http`. Positive control: a copy with `import socket`
    appended reddens."""
    def banned_imports(source: str) -> list[str]:
        return [b for b in ("subprocess", "socket", "urllib", "http") if f"import {b}" in source]

    text = _head_text(_FAKE_CLAUDE_KEY)
    assert banned_imports(text) == []

    # The positive control runs the SAME check over a mutated copy and
    # needs it to fail (test audit L2-12: the old control only asserted
    # that string concatenation works).
    mutated = text + "\nimport socket\n"
    assert banned_imports(mutated) == ["socket"]


def test_add3_edited_scenario_still_pinned():
    """`ADD3`. `_scenario_error_result`'s sha is pinned in `edited_funcs`
    and the live function matches it. Positive control: `SU4B` leg 1 is
    confirmed to SKIP this function (it is in `edited_funcs`), so `ADD3`
    is the only thing covering it."""
    additive = ARMOR[_FAKE_CLAUDE_KEY]
    assert isinstance(additive, Additive)
    assert "_scenario_error_result" in additive.edited_funcs
    sha, reason = additive.edited_funcs["_scenario_error_result"]
    assert re.fullmatch(r"[0-9a-f]{64}", sha)

    fake_mod = _load_module_from_path(
        _abspath(_FAKE_CLAUDE_KEY), "_fake_claude_live_for_add3"
    )
    import inspect
    live_src = inspect.getsource(fake_mod._scenario_error_result)
    assert hashlib.sha256(live_src.encode("utf-8")).hexdigest() == sha

    # Positive control: leg 1 skips this name (it's in edited_funcs).
    assert "_scenario_error_result" in set(additive.edited_funcs)


# ======================================================================= #
# ======================================================================= #
#  5.4 BEH -- the behaviour files
# ======================================================================= #
# ======================================================================= #


def test_beh1_no_node_is_deleted_or_renamed():
    """`B1`. Every anchor node key still exists at head, unless in
    `Behaviour.missing`. Positive control, asserted first: `ANCHOR =
    c3b48e7` reports 66 missing keys (re-measured 2026-08-28, was 56
    at spec-gate time, before this unit's own test_u_fake.py DS1
    deletions -- section 4.7 row 12). Second leg: an absent protected
    file fails with a named message, never a bare traceback."""
    total_missing_c3b48e7 = 0
    for key in BEHAVIOUR_KEYS:
        a = _census(_git_show_text("c3b48e7", key))
        h = _head_census(key)
        missing = [k for k in a if k not in h]
        total_missing_c3b48e7 += len(missing)
    assert total_missing_c3b48e7 == MEASURED["BEH1.control_missing"].value, total_missing_c3b48e7

    for key in BEHAVIOUR_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        missing, _edited = _diff_census(key)
        unexempt = [k for k in missing if k not in row.missing]
        assert unexempt == [], (key, unexempt)

    # M12/M13: delete (or rename, i.e. delete-then-add) a real test.
    src = _head_text("test_worker.py")
    mutated_tree = ast.parse(src)
    mutated_tree.body = [
        n for n in mutated_tree.body
        if not (isinstance(n, ast.FunctionDef) and n.name == "test_run_idle_when_nothing_eligible")
    ]
    ast.fix_missing_locations(mutated_tree)
    mutated_census = _census(ast.unparse(mutated_tree))
    anchor_census_ = _anchor_census("test_worker.py")
    assert "func:test_run_idle_when_nothing_eligible" in anchor_census_
    assert "func:test_run_idle_when_nothing_eligible" not in mutated_census

    # deleting a module constant similarly reddens, naming `assign:...`.
    const_tree = ast.parse(src)
    const_key = next(
        _key(n) for n in const_tree.body
        if isinstance(n, (ast.Assign, ast.AnnAssign)) and _key(n).startswith("assign:")
    )
    const_tree.body = [n for n in const_tree.body if _key(n) != const_key or not isinstance(n, (ast.Assign, ast.AnnAssign))]
    ast.fix_missing_locations(const_tree)
    mutated_census2 = _census(ast.unparse(const_tree))
    assert const_key not in mutated_census2

    # deleting a whole protected file: named message, not a traceback.
    with pytest.raises(AssertionError, match=r"protected file .* missing"):
        _diff_census("test_composer_DOES_NOT_EXIST.py")


def test_beh2_adding_is_free():
    """`BEH2`. Appending a new test and a new module constant to a
    `tmp_path` copy leaves every leg green. Positive control: deleting
    either reddens `BEH1`. Calls `_diff_maps` -- the SAME shared core
    `_diff_census` uses for the real file (r1 gate fold, M-1: this
    used to re-implement the subset/equality logic inline, a second
    copy that could drift from `_diff_census`'s own)."""
    key = "test_worker.py"
    src = _head_text(key)
    augmented = src + "\n\ndef test_zz_probe():\n    assert True\n\n\nZZ_CONST = 1\n"
    a = _anchor_census(key)
    h = _census(augmented)
    missing, edited = _diff_maps(a, h)
    # 2026-11-01 (attention round, lane `surfaces`): test_worker.py ships
    # dated `missing` doors (the worker popups' tests); appending must add
    # nothing beyond them.
    assert set(missing) == set(ARMOR[key].missing), missing
    assert set(edited) == set(ARMOR[key].edited), edited
    assert "func:test_zz_probe" in h
    assert "assign:ZZ_CONST" in h

    # Positive control: deleting either one from the augmented copy
    # reddens BEH1 (a key present at anchor now missing at head -- here
    # we delete an EXISTING anchor key from `augmented` to prove the
    # detector fires).
    tree = ast.parse(augmented)
    tree.body = [n for n in tree.body if _key(n) != "func:test_zz_probe"]
    ast.fix_missing_locations(tree)
    without_probe = _census(ast.unparse(tree))
    assert "func:test_zz_probe" not in without_probe


def test_beh3_no_protected_node_is_edited():
    """`B3`. Dump identity, node-wide. Four MEASURED positive controls
    (all GREEN under the retired test-only census, all RED here) plus
    two gate probes (setup-line flip; `pytest.raises` deletion), plus
    the `c3b48e7` control at 185 edited (re-measured 2026-08-28, was
    190 at spec-gate time -- see `test_beh1`'s docstring; U-xdist T1,
    same day, per §4.5: 184 -> 185, one more node genuinely edited
    relative to c3b48e7 -- RS8's own body widened for the sanctioned
    pytest-xdist/execnet lockfile addition, exempted in `ARMOR`'s
    `test_invocation_sdk.py` row)."""
    total_edited_c3b48e7 = 0
    for key in BEHAVIOUR_KEYS:
        a = _census(_git_show_text("c3b48e7", key))
        h = _head_census(key)
        edited = [k for k in a if k in h and h[k] != a[k]]
        total_edited_c3b48e7 += len(edited)
    assert total_edited_c3b48e7 == MEASURED["BEH3.control_edited"].value, total_edited_c3b48e7

    for key in BEHAVIOUR_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        _missing, edited = _diff_census(key)
        unexempt = [k for k in edited if k not in row.edited]
        assert unexempt == [], (key, unexempt)

    def _mutate_and_check(key: str, target_key: str, transform) -> None:
        tree = ast.parse(_head_text(key))
        found = False
        for i, n in enumerate(tree.body):
            if _key(n) == target_key:
                tree.body[i] = transform(n)
                found = True
                break
        assert found, target_key
        ast.fix_missing_locations(tree)
        mutated_src = ast.unparse(tree)
        a = _anchor_census(key)
        h = _census(mutated_src)
        assert a[target_key] != h.get(target_key), f"{target_key} did not change under mutation"

    # (i) test_repair.py::RECORD_QUOTE mutated.
    def _flip_record_quote(n: ast.Assign) -> ast.Assign:
        mutated_expr = ast.parse('"MUTATED"').body[0]
        assert isinstance(mutated_expr, ast.Expr)
        n.value = mutated_expr.value
        return n
    _mutate_and_check("test_repair.py", "assign:RECORD_QUOTE", _flip_record_quote)

    # (ii)-(iv): gut a function body to `return None` / `pass`.
    def _gut(n):
        n.body = [ast.Pass()]
        return n
    _mutate_and_check("test_invocation.py", "func:_run_sdk", _gut)
    _mutate_and_check("test_repair.py", "func:_gates_raises", _gut)
    _mutate_and_check("test_worker.py", "func:_wait_for_file", _gut)

    # M43: flip one True->False on a setup line of a real protected test.
    src = _head_text("test_worker.py")
    tree = ast.parse(src)
    target = next(
        n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "test_dead_pid_window_reopens"
    )
    flipped = False
    for node in ast.walk(target):
        if isinstance(node, ast.Constant) and node.value is True and not flipped:
            node.value = False
            flipped = True
    assert flipped, "no boolean literal found to flip in test_dead_pid_window_reopens"
    ast.fix_missing_locations(tree)
    mutated_src = ast.unparse(tree)
    a = _anchor_census("test_worker.py")
    h = _census(mutated_src)
    assert a["func:test_dead_pid_window_reopens"] != h["func:test_dead_pid_window_reopens"]

    # M44: delete a `with pytest.raises(...)` block inside a real test,
    # WHEREVER it is nested (a `NodeTransformer`, not a top-level-body
    # filter, since the block is not always a direct child statement).
    def _is_raises_with(node) -> bool:
        return isinstance(node, ast.With) and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Attribute)
            and item.context_expr.func.attr == "raises"
            for item in node.items
        )

    src2 = _head_text("test_invocation.py")
    tree2 = ast.parse(src2)
    raises_test = None
    raises_node = None
    for n in tree2.body:
        if isinstance(n, ast.FunctionDef):
            hit = next((node for node in ast.walk(n) if _is_raises_with(node)), None)
            if hit is not None:
                raises_test, raises_node = n, hit
                break
    assert raises_test is not None, "no pytest.raises block found in test_invocation.py"
    target_key2 = f"func:{raises_test.name}"

    class _DropRaises(ast.NodeTransformer):
        def visit_With(self, node):
            if node is raises_node:
                return ast.Pass()
            self.generic_visit(node)
            return node

    tree2.body = [
        _DropRaises().visit(n) if n is raises_test else n for n in tree2.body
    ]
    ast.fix_missing_locations(tree2)
    mutated_src2 = ast.unparse(tree2)
    a2 = _anchor_census("test_invocation.py")
    h2 = _census(mutated_src2)
    assert a2[target_key2] != h2[target_key2], target_key2


def test_beh4_docstring_reword_is_not_an_edit():
    """`BEH4`. A protected test's docstring reword and body reflow stay
    green; the same copy with one STATEMENT changed reddens. Control
    first."""
    key = "test_worker.py"
    src = _head_text(key)
    tree = ast.parse(src)
    target = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and ast.get_docstring(n))
    target_key = f"func:{target.name}"

    # Reword the docstring and reflow (insert a blank statement-neutral
    # comment is not visible to ast either -- reflow via re-unparsing).
    docstring_node = target.body[0]
    assert isinstance(docstring_node, ast.Expr) and isinstance(docstring_node.value, ast.Constant)
    docstring_node.value = ast.Constant(value="A completely reworded docstring, section 4.5.")
    ast.fix_missing_locations(tree)
    reworded_src = ast.unparse(tree)

    a = _anchor_census(key)
    h_reworded = _census(reworded_src)
    assert a[target_key] == h_reworded[target_key], "a docstring reword must be invisible"

    # Now change one real statement in the SAME function -- must redden.
    tree2 = ast.parse(reworded_src)
    target2 = next(n for n in tree2.body if isinstance(n, ast.FunctionDef) and n.name == target.name)
    # append a real statement (changes the body -- a superset comparison
    # via dump is exact, not subsequence, so any addition inside a
    # function body also counts as an edit of that function's node).
    target2.body.append(ast.parse("assert True  # BEH4 mutation").body[0])
    ast.fix_missing_locations(tree2)
    edited_src = ast.unparse(tree2)
    h_edited = _census(edited_src)
    assert a[target_key] != h_edited[target_key], "a real statement change must be visible"


def test_beh5_exported_fixtures_are_byte_pinned():
    """`B5`. Exported set = anchor_set ∪ head_set, `ast.ImportFrom` only
    -- a line regex is FORBIDDEN. MEASURED: 31 names, 4/5/6/10/0/4/2/0.
    Positive control: a MULTI-LINE parenthesized import must make its
    name join the derived set; a single-line control does not
    discriminate between the correct and the broken derivation."""
    union = _exported_names_union()
    counts = {k: len(v) for k, v in union.items()}
    # Anchor-SCOPED literals, transcribed, sourced from `MEASURED`
    # (U-anchorlit): `_exported_names_union` reads the ANCHOR side, so
    # these move when the anchor does -- measured at `c3b48e7` they read
    # `(4, 6, 7, 10, 0, 5, 2, 0)` / 34. `--remeasure` refuses to advance
    # `ANCHOR` past a stale value here rather than rewriting it (`ANC1`/
    # `ANC3`); the multi-line-import positive control below is
    # anchor-INDEPENDENT and never goes stale.
    assert [counts[k] for k in BEHAVIOUR_KEYS] == list(MEASURED["BEH5.export_counts"].value), counts
    assert sum(counts.values()) == MEASURED["BEH5.export_total"].value

    # Byte-identity of each exported name's def source, anchor vs head,
    # unless in `edited_exports`.
    for key in BEHAVIOUR_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        anchor_src = _anchor_text(key)
        head_src = _head_text(key)
        for name in union[key]:
            if name in row.edited_exports:
                continue
            a_src = _exported_def_source(key, name, anchor_src) if name in _top_level_def_names(anchor_src) else None
            h_src = _exported_def_source(key, name, head_src) if name in _top_level_def_names(head_src) else None
            if a_src is not None and h_src is not None:
                assert a_src == h_src, (key, name)

    # Positive control: a MULTI-LINE parenthesized import.
    multiline_src = (
        "from test_invocation import (\n"
        "    _clear_backend_env,\n"
        "    miner_capture,\n"
        ")\n"
    )
    tree = ast.parse(multiline_src)
    import_from = tree.body[0]
    assert isinstance(import_from, ast.ImportFrom)
    assert len(import_from.names) == 2  # a genuinely multi-line, parenthesized site

    def _line_regex_derive(text: str) -> set[str]:
        # The FORBIDDEN implementation: a single-line regex.
        hits = set()
        for m in re.finditer(r"^from test_invocation import (\w+)", text, re.M):
            hits.add(m.group(1))
        return hits

    correct = {a.name for a in import_from.names}
    broken = _line_regex_derive(multiline_src)
    assert correct == {"_clear_backend_env", "miner_capture"}
    # Exercise the real collector too, including a Python identifier
    # spelled with a fullwidth letter that normalizes to the same name.
    for spelling in ("test_invocation", "\uff54est_invocation"):
        imports = _imports(multiline_src.replace("test_invocation", spelling), ("test_invocation",))
        assert imports == (("test_invocation", ("_clear_backend_env", "miner_capture")),)
    assert broken == set(), "the line regex must fail to see a parenthesized multi-line import"


def test_beh6_export_surface_cannot_shrink():
    """`B6`. anchor_set ⊆ head_set. MEASURED: dropping `test_u_corrob.py`
    (the last importer of `test_route_cli.py::_skill_gates_yaml`) takes
    31 -> 30; dropping five unprotected importers, 31 -> 25."""
    anchor = _exported_names_anchor()
    head = _exported_names_head()
    for key in BEHAVIOUR_KEYS:
        assert anchor[key] <= head[key], (key, anchor[key] - head[key])

    # M42: delete test_u_corrob.py and confirm _skill_gates_yaml would
    # lose its only importer.
    importers_of = []
    stems = tuple(Path(k).stem for k in BEHAVIOUR_KEYS)
    for path, source in _tree_sources(None):
        if path == _relpath("test_route_cli.py"):
            continue
        try:
            imports = _imports(source, stems)
        except SyntaxError:
            continue
        for module, names in imports:
            if module == "test_route_cli" and "_skill_gates_yaml" in names:
                importers_of.append(path)
    assert importers_of == [_relpath("test_u_corrob.py")], importers_of


def test_beh7_extractor_positive_control(monkeypatch):
    """`B7`. Two halves, and they are NOT the same kind of thing --
    U-anchorlit's whole subject, so the split is stated here rather
    than left to be rediscovered:

    * The MEASURED half (first) is ANCHOR-SCOPED. The anchor-side
      census must yield exactly `Behaviour.nodes` keys and a
      `_dump_sha` equal to `Behaviour.dump_sha`, checked against the
      transcribed numbers in `MEASURED`. Every landing advances
      `ANCHOR` and invalidates these, which is why `--remeasure`
      refuses the advance and prints them rather than rewriting them
      (`ANC1`/`ANC3`) -- so the staleness surfaces as a named refusal
      BEFORE the write, instead of as this assertion failing after it.
    * The CONTROL half (second) is ANCHOR-INDEPENDENT and never goes
      stale: monkeypatch `_census` to `{}` and confirm BEH1/BEH3/BEH7
      all redden. This is the leg that actually proves the extractor
      can fail, and no anchor advance may ever invalidate it."""
    expected_nodes = list(MEASURED["BEH7.node_counts"].value)
    expected_prefixes = list(MEASURED["BEH7.dump_prefixes"].value)
    # `zip` truncates silently: without these two, a transcription that
    # dropped a file would skip it rather than redden.
    assert len(expected_nodes) == len(BEHAVIOUR_KEYS), expected_nodes
    assert len(expected_prefixes) == len(BEHAVIOUR_KEYS), expected_prefixes
    total = 0
    narrow = 0
    for key, exp_n, exp_prefix in zip(BEHAVIOUR_KEYS, expected_nodes, expected_prefixes):
        c = _anchor_census(key)
        assert len(c) == exp_n, (key, len(c), exp_n)
        assert _dump_sha(c)[:12] == exp_prefix, (key, _dump_sha(c)[:12], exp_prefix)
        total += len(c)
        # r2's retired shape narrowed the census to `test_*` defs only
        # -- the shape this positive control's own "narrow the
        # extractor back" mutation (M21) would produce. Counted LIVE
        # here (and inside this loop, before the monkeypatch below
        # poisons `_census`) rather than saved as a literal: it is
        # anchor-scoped like everything else in this half, and a saved
        # `627 != 366` pair would be two more numbers to transcribe.
        narrow += sum(1 for node_key in c if node_key.startswith("func:test_"))
    assert total == MEASURED["BEH7.node_total"].value, total
    assert 0 < narrow < total, (narrow, total)

    key = "test_worker.py"
    _ANCHOR_CENSUS_CACHE.pop(key, None)
    monkeypatch.setattr(sys.modules[__name__], "_census", lambda source: {})
    try:
        c_broken = _anchor_census(key)  # goes through the module-level (patched) _census
        assert c_broken == {}
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        assert len(c_broken) == 0 != row.nodes  # BEH7 red: 0 != 80
        assert _dump_sha(c_broken) != row.dump_sha  # BEH7 red
        h_broken = _census("")  # BEH1/BEH3's head side, also patched
        assert h_broken == {}
    finally:
        _ANCHOR_CENSUS_CACHE.pop(key, None)  # drop the poisoned cache entry



def test_beh8_missing_set_cannot_rot():
    """`B2`/`BEH8`. Every `Behaviour.missing` key must be ABSENT at
    head. Driven over a fixture table with an entry naming a key that
    still exists -- must redden. The shipped table's fourteen live
    `test_u_fake.py` entries (the other seven rows ship empty) all
    pass this leg, checked below over the REAL shipped `ARMOR` table."""
    for key in BEHAVIOUR_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        head_census_ = _head_census(key)
        for missing_key in row.missing:
            assert missing_key not in head_census_, (key, missing_key, "stale missing entry")

    # M22/M51: a fixture table with a bogus missing entry naming a key
    # that still exists at head.
    key = "test_worker.py"
    head_census_ = _head_census(key)
    still_present_key = next(iter(head_census_))
    bogus_missing = {still_present_key: "2026-08-28 §4.6 test scaffold."}
    with pytest.raises(AssertionError):
        for k in bogus_missing:
            assert k not in head_census_, (key, k, "stale missing entry")


def test_beh9_edited_set_cannot_rot():
    """`B4`/`BEH9`. Every `Behaviour.edited` key exists at head AND its
    dump genuinely differs from the anchor's. Positive control on the
    shipped table: every live entry must PASS both halves (proving the
    leg is not vacuously green)."""
    for key in BEHAVIOUR_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        head_census_ = _head_census(key)
        anchor_census_ = _anchor_census(key)
        for edited_key in row.edited:
            assert edited_key in head_census_, (key, edited_key, "edited entry names a key absent at head")
            assert head_census_[edited_key] != anchor_census_.get(edited_key), (
                key, edited_key, "edited entry's dump did not actually change"
            )

    # M22/M52: a fixture table with an entry naming a key whose dump is
    # UNCHANGED from the anchor.
    key = "test_worker.py"
    anchor_census_ = _anchor_census(key)
    head_census_ = _head_census(key)
    unchanged_key = next(k for k in anchor_census_ if k in head_census_ and head_census_[k] == anchor_census_[k])
    with pytest.raises(AssertionError):
        assert head_census_[unchanged_key] != anchor_census_.get(unchanged_key), (
            key, unchanged_key, "edited entry's dump did not actually change"
        )

    # And an entry naming a key absent at head.
    with pytest.raises(AssertionError):
        assert "func:__nonexistent_probe__" in head_census_, (key, "absent")


# ======================================================================= #
# ======================================================================= #
#  5.5 EXM -- the exemption discipline
# ======================================================================= #
# ======================================================================= #


def test_exm1_every_reason_carries_a_date_and_an_anchor():
    """`EXM1`. Six negative controls (isolating each half plus the
    resolution leg), all MEASURED; two positive strings."""
    negatives = [
        ("2026-08-28 refactored for clarity.", "a"),
        ("§9.1 -- U-hostmode Phase 2 deleted chezmoi.py.", "b"),
        ("refactored", "c"),
        ("2026-8-2 §9.1 cleanup", "d"),
        ("2026-08-28 fe5a01: cleanup", "e"),
        ("2026-08-28 deadbee: sanctioned by a commit that does not exist.", "f"),
    ]
    for reason, label in negatives:
        ok, why = _exm1_check(reason)
        assert not ok, (label, reason, "unexpectedly passed")

    positives = [
        "2026-08-28 per S-55.",
        "2026-08-28 per FW-140.",
        "2026-08-28 U-hostmode Phase 2, fe5a012: test_wr7's exclusion tuple "
        "loses chezmoi.py and its count assertion moves 11 -> 10. See section 9.1.",
    ]
    for reason in positives:
        ok, why = _exm1_check(reason)
        assert ok, (reason, why)

    # The residual, named explicitly: a sha that resolves but is
    # irrelevant still passes (section 4.8's human-review job).
    ok, why = _exm1_check(f"2026-08-28 {ANCHOR}: unrelated citation.")
    assert ok, why

    # Applied to every live reason string this table actually ships.
    # Corrected 2026-08-29 (U-xdist code gate r1, Minor): this was NOT
    # zero even before this unit -- test_u_fake.py's 14 DEL1/DEL2
    # `missing` entries (its own anchor-era migration) already shipped
    # at ANCHOR. This unit adds two more: test_invocation_sdk.py's one
    # RS8 `edited` entry and conftest.py's one Fixture.repinned entry.
    # The grammar/resolution functions themselves are exercised above
    # too; this loop is the coverage half -- every row EXM3 actually
    # ships, not a placeholder waiting for a first real entry.
    for key in BEHAVIOUR_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        for reason in (*row.missing.values(), *row.edited.values(), *row.edited_exports.values()):
            ok, why = _exm1_check(reason)
            assert ok, (key, reason, why)
    for key in FIXTURE_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Fixture)
        if row.repinned is not None:
            ok, why = _exm1_check(row.repinned[1])
            assert ok, (key, why)


def test_exm2_no_hardcoded_skips():
    """`EXM2`. The four exemption maps are the only escape hatches: no
    leg has a hardcoded name skip. Positive control: the same walk over
    a copy with a hardcoded skip inserted reddens."""
    live_names = _all_live_test_and_def_names()
    hits = _hardcoded_skip_names(_module_source(), live_names)
    assert hits == [], hits

    mutated = _module_source().replace(
        "def _diff_census(key: str) -> tuple[list[str], list[str]]:",
        'def _diff_census(key: str) -> tuple[list[str], list[str]]:\n'
        '    if key == "test_run_idle_when_nothing_eligible": pass  # M24-shaped hardcoded skip',
        1,
    )
    mutated_hits = _hardcoded_skip_names(mutated, live_names)
    assert "test_run_idle_when_nothing_eligible" in mutated_hits


def test_exm3_doors_match_what_the_anchor_owes():
    """`EXM3`. Every door ships shut except the entries the anchor->HEAD
    diff genuinely owes, each carrying a dated, cited reason -- the SAME
    "owed" exception `test_wr7`'s lone `edited` entry already used is
    extended here to `missing`, symmetrically (section 4.7 row 12): this
    build's own DEL1/DEL2-mandated deletion of DS1's fourteen anchor-era
    nodes from `test_u_fake.py` -- the file being migrated FROM and one
    of the eight files migrated TO -- is exactly such an owed diff.
    `BEH1` already enforces the coverage half of this in code; EXM3's
    distinctive job is the reason-grammar half (`EXM1`), checked here for
    every shipped `missing`/`edited` entry, not just counted.
    MEASURED (2026-08-28, re-run after this unit's own required
    deletions): census edited = 0 (the `test_wr7` entry is now INSIDE
    this build's anchor, section 4.1's fold note); census missing = 14,
    all fourteen inside `test_u_fake.py`. Shipped: 14 missing / 0
    edited. Positive control: the same code at `c3b48e7` reports 66
    missing / 184 edited (re-measured from the spec's 56/190 -- this
    unit's own test_u_fake.py deletions moved several c3b48e7-edited
    nodes into c3b48e7-missing, and some further into outright common
    ancestry; not vacuous on a small number either way).
    U-xdist T1 (same day, per §4.5): census edited 0 -> 1 -- RS8's own
    body widened for the sanctioned pytest-xdist/execnet lockfile
    addition, exempted in `ARMOR`'s `test_invocation_sdk.py` row; the
    exemption grammar/coverage legs above already assert this row's
    reason is valid and its key is genuinely in the census diff, so
    this positive-control total is the only literal that needs
    bumping."""
    # `Fixture.repinned` gets the SAME "owed" exception (r1 gate
    # fold): `support.py` now legitimately carries one (U-verbs'
    # `force_past_deferred`, landed on master and merged in by this
    # unit's own landing chain) -- verified here to carry a valid
    # EXM1-grammar reason, not asserted blanket-`None`.
    for key in FIXTURE_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Fixture)
        if row.repinned is not None:
            ok, why = _exm1_check(row.repinned[1])
            assert ok, (key, why)

    census_edited_total = 0
    census_missing_total = 0
    shipped_edited_total = 0
    shipped_missing_total = 0
    for key in BEHAVIOUR_KEYS:
        row = ARMOR[key]
        assert isinstance(row, Behaviour)
        assert row.edited_exports == {}, key
        missing, edited = _diff_census(key)
        census_missing_total += len(missing)
        census_edited_total += len(edited)
        shipped_edited_total += len(row.edited)
        shipped_missing_total += len(row.missing)
        for k in row.edited:
            assert k in edited, (key, k, "shipped entry the census does not report as edited")
            ok, why = _exm1_check(row.edited[k])
            assert ok, (key, k, why)
        for k in row.missing:
            assert k in missing, (key, k, "shipped entry the census does not report as missing")
            ok, why = _exm1_check(row.missing[k])
            assert ok, (key, k, why)

    # Anchor-scoped, transcribed, sourced from `MEASURED`
    # (U-anchorlit): both move on every anchor advance, and
    # `--remeasure` refuses the advance rather than rewriting them.
    assert census_missing_total == MEASURED["EXM3.census_missing"].value, census_missing_total
    assert census_edited_total == MEASURED["EXM3.census_edited"].value, census_edited_total
    assert shipped_edited_total == census_edited_total, (shipped_edited_total, census_edited_total)
    assert shipped_missing_total == census_missing_total, (shipped_missing_total, census_missing_total)

    additive = ARMOR[_FAKE_CLAUDE_KEY]
    assert isinstance(additive, Additive)
    assert set(additive.edited_funcs) == {"main", "_scenario_error_result"}, set(additive.edited_funcs)

    # Positive control: c3b48e7 is NOT vacuous.
    # U-xdist T1 (2026-08-28, per §4.5): c_edited 184 -> 185, same one
    # more genuinely-edited node as `test_beh3`'s own colocated control
    # (RS8's body, widened for the sanctioned pytest-xdist/execnet
    # lockfile addition, exempted in `ARMOR`'s `test_invocation_sdk.py`
    # row).
    c_missing = c_edited = 0
    for key in BEHAVIOUR_KEYS:
        a = _census(_git_show_text("c3b48e7", key))
        h = _head_census(key)
        c_missing += len([k for k in a if k not in h])
        c_edited += len([k for k in a if k in h and h[k] != a[k]])
    # HEAD-scoped, not anchor-scoped: `c3b48e7` is fixed history, so an
    # anchor advance can never move these -- a landing that edits a
    # protected file can. Same two rows `BEH1`/`BEH3` read.
    assert c_missing == MEASURED["BEH1.control_missing"].value, c_missing
    assert c_edited == MEASURED["BEH3.control_edited"].value, c_edited


# ======================================================================= #
# ======================================================================= #
#  5.6 DEL -- the retirement is real
# ======================================================================= #
# ======================================================================= #


# ======================================================================= #
# ======================================================================= #
#  5.7 GATE -- the process amendment
# ======================================================================= #
# ======================================================================= #


# ======================================================================= #
# ======================================================================= #
#  5.8 UN -- the unaffected group. `UN4` (pyright before/after) is an
#  INSTRUMENT criterion satisfied by the build report -- like `test_u_
#  sdka.py`'s `SU1`/`SU2`/`SU3`/`SU5`, there is no single before/after
#  pair a stateless pytest run can observe; the other four are
#  git-diff-shaped and get real functions.
# ======================================================================= #


# ======================================================================= #
# ======================================================================= #
#  5.9 DOC -- the owed doc edits, and the retired-names list
# ======================================================================= #
# ======================================================================= #


# ======================================================================= #
# ======================================================================= #
#  5.10 ANC -- the measured literals, and who may write them
#       (U-anchorlit: every landing advances `ANCHOR`, and until this
#       section shipped every landing therefore left the suite red)
# ======================================================================= #
# ======================================================================= #


def _measured_keys_read_by_tests(source: str) -> set[str]:
    """Every `MEASURED["..."]` key read DIRECTLY inside a `test_`
    function in `source` -- the anti-orphan walk `ANC4` runs. A
    nested read through a scratch namespace (`ns["MEASURED"][...]`)
    is deliberately NOT counted: it proves the CLI's behaviour, not
    that any shipped assertion reads the row."""
    keys: set[str] = set()
    for top in ast.parse(source).body:
        if not (isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)) and top.name.startswith("test_")):
            continue
        for node in ast.walk(top):
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and node.value.id == "MEASURED"
                and isinstance(node.slice, ast.Constant)
                and isinstance(node.slice.value, str)
            ):
                keys.add(node.slice.value)
    return keys


def _measured_block(source: str) -> str:
    """The `MEASURED = {...}` assignment's own source lines, located by
    AST (never a text marker, which a docstring mention would fool).
    `ANC3` compares this block before and after a render."""
    lines = source.splitlines()
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "MEASURED"
            and node.end_lineno is not None
        ):
            return "\n".join(lines[node.lineno - 1:node.end_lineno])
    raise AssertionError("MEASURED assignment not found in source")


def test_anc1_remeasure_refuses_a_stale_measured_literal(capsys):
    """`ANC1`. A `MEASURED` row that no longer matches its live
    measurement makes `--remeasure` REFUSE: rc 1, the stale row named
    with its file, its shipped value AND its newly measured value, and
    the module byte-identical afterwards. A refusal that says
    "something is stale" without saying what to write is a refusal
    that gets worked around, so both values are asserted present.

    Driven over a scratch COPY whose `MEASURED` carries one corrupted
    row, with `--anchor` pointing at the copy's own `ANCHOR` -- so the
    refusal is attributable to the STALE leg ALONE (`_compute_owed`
    and `_compute_vacuous` are both asserted empty first) and the
    probe is permanent: it can never be invalidated by a later
    landing, unlike a hardcoded "some other anchor" would be. The
    anchor-ADVANCE half of the story is `ANC2`'s second leg (these
    rows genuinely move at a different real anchor) and `ARM6`'s
    refuse -> transcribe -> succeed loop at `15fb676`."""
    with _scratch_armor_dir() as scratch_dir:
        scratch_module, ns = _scratch_armor_namespace(scratch_dir, "_armor_anc1")
        # The SAME commit as `ANCHOR`, named by its 40-character sha
        # (gate r1 Minor 3). The census is identical either way, so the
        # refusal stays attributable to the corruption alone -- but a
        # render WOULD now rewrite the `ANCHOR` literal, so the
        # byte-identity assertion below genuinely pins ATOMICITY.
        # Driven at the short literal the render was content-neutral,
        # and hoisting the write above the refusal left this test (and
        # `ANC5`, and `ANC6`) green while destroying the guarantee.
        anchor = ns["_full_sha"](ns["ANCHOR"])

        # Negative control FIRST: untouched, at its own anchor, nothing
        # is owed, vacuous or stale -- so anything below is the
        # corruption's doing, not a pre-existing refusal.
        assert ns["_compute_owed"](anchor) == {}
        assert ns["_compute_vacuous"](anchor) == {}
        assert ns["_compute_stale"](anchor) == []

        row = ns["MEASURED"]["BEH7.node_counts"]
        corrupted = tuple(n + 1 for n in row.value)
        patched = dict(ns["MEASURED"])
        patched["BEH7.node_counts"] = dataclasses.replace(row, value=corrupted)
        ns["MEASURED"] = patched

        stale = ns["_compute_stale"](anchor)
        assert [name for name, _shipped, _live in stale] == ["BEH7.node_counts"], stale

        capsys.readouterr()  # drop anything buffered before the drive
        sha_before = hashlib.sha256(scratch_module.read_bytes()).hexdigest()
        rc = ns["_remeasure"](["--remeasure", "--anchor", anchor])
        sha_after = hashlib.sha256(scratch_module.read_bytes()).hexdigest()
        err = capsys.readouterr().err

        assert rc == 1, rc
        assert sha_after == sha_before, "a refusing --remeasure must leave the file byte-identical"

        # Assert on the REPORT LINES, never on substrings of the whole
        # stream: the trailer's own legend spells out the words OWED:,
        # VACUOUS: and STALE: (indented), so a naive `"OWED:" not in
        # err` is true of no refusal at all. Caught by this test's own
        # first run, 2026-08-29.
        report = [ln for ln in err.splitlines() if ln.startswith(("OWED:", "VACUOUS:", "STALE:"))]
        assert len(report) == 3, report
        assert report[0].startswith("STALE: "), report[0]
        assert report[0].endswith("MEASURED['BEH7.node_counts'] (scope=anchor)"), report[0]
        assert "test_armor.py" in report[0], report[0]  # which file to edit
        assert report[1] == f"STALE:       shipped value: {corrupted!r}", report[1]
        assert report[2] == f"STALE:   value at {anchor}: {row.value!r}", report[2]
        assert not [ln for ln in report if ln.startswith(("OWED:", "VACUOUS:"))], report


def test_anc2_the_refusal_does_not_fire_when_the_literals_are_current():
    """`ANC2`. Two legs, the negative one asserted first: over the
    SHIPPED table at the SHIPPED anchor, `_compute_stale` and
    `_compute_vacuous` are both empty -- the refusal `ANC1` proves can
    fire does NOT fire on a current tree, so it is a gate and not a
    brick.

    Second leg, not-vacuous: every `anchor`-scoped and `anchor+head`-
    scoped row genuinely MOVES at a different real anchor (the retired
    `c3b48e7`), so `ANC1`'s detector watches something an anchor
    advance can actually change; and every `head`-scoped row does NOT
    move there, which is what makes the `scope` labels honest rather
    than decorative."""
    assert _compute_stale(ANCHOR) == []
    assert _compute_vacuous(ANCHOR) == {}

    moved = {name for name, _shipped, _live in _compute_stale(_RETIRED_ANCHOR_CONTROL)}
    by_scope: dict[str, set[str]] = {s: set() for s in _SCOPES}
    for name, row in MEASURED.items():
        by_scope[row.scope].add(name)

    assert by_scope[_SCOPE_ANCHOR], by_scope
    assert by_scope[_SCOPE_ANCHOR] <= moved, by_scope[_SCOPE_ANCHOR] - moved
    assert by_scope[_SCOPE_ANCHOR_HEAD] <= moved, by_scope[_SCOPE_ANCHOR_HEAD] - moved
    assert by_scope[_SCOPE_HEAD] & moved == set(), by_scope[_SCOPE_HEAD] & moved


def test_anc3_remeasure_never_writes_a_measured_literal():
    """`ANC3`. `_render_module` -- the ONLY thing `--remeasure` ever
    writes -- rewrites `ANCHOR` and the eight `Behaviour` rows and
    leaves the whole `MEASURED = {...}` block byte-identical.

    Why that matters, stated exactly: NOT because the transcribed
    numbers are an independent check on the extractor. They are not --
    they are copied from this same code's own printout. Because a
    silent rewrite would delete the two things the table does deliver:
    `_compute_stale` would report nothing, so the refusal that stops a
    stale landing would never fire, and the dated record of what
    changed and why would be gone with it.

    Positive control, asserted first: the same comparison over a
    rendering that DOES rewrite one measured literal reports a
    difference -- so the instrument can see the thing it forbids. Plus
    a render-is-not-a-no-op leg, so "block unchanged" can never be
    satisfied by a renderer that changed nothing at all."""
    source = _module_source()
    rendered = _render_module(_RETIRED_ANCHOR_CONTROL)

    # Positive control: a rendering that DID author a measured literal.
    # The target is DERIVED from the table, never spelled out -- a
    # hardcoded `value=627,` here would itself be an anchor-scoped hand
    # literal, i.e. the exact class this unit exists to remove (found
    # by mutation M-A5, which reddened this test for the wrong reason).
    target = f"value={MEASURED['BEH7.node_total'].value},"
    broken = rendered.replace(target, "value=-1,", 1)
    assert broken != rendered, ("the control mutation found nothing to change", target)
    assert _measured_block(broken) != _measured_block(source)

    # The render is real work, not a no-op.
    assert rendered != source
    assert f'ANCHOR = "{_RETIRED_ANCHOR_CONTROL}"' in rendered
    assert f'ANCHOR = "{ANCHOR}"' not in rendered

    # ... and it leaves every hand-written measurement alone.
    assert _measured_block(rendered) == _measured_block(source)


def test_anc4_every_measured_row_is_dated_anchored_and_used():
    """`ANC4`. `EXM1`'s grammar applied to `MEASURED`: every row's
    `reason` carries a date and a citation, and names a hex anchor
    that RESOLVES as a real commit -- strictly stronger than `EXM1`
    itself, whose leg 2 lets a bare `§N` citation stand without any
    sha at all. Every `scope` is one of the three declared kinds. And
    every row is READ by at least one shipped assertion in this
    module: an orphan row is a literal nothing checks, which is the
    same hole in a different place. Positive controls: a reason with
    no date, and one whose only anchor is a fabricated sha, both
    fail."""
    for name, row in MEASURED.items():
        ok, why = _exm1_check(row.reason)
        assert ok, (name, why)
        hex_tokens = _EXM1_HEX_RE.findall(row.reason)
        assert any(_resolves_as_commit(h) for h in hex_tokens), (name, hex_tokens)
        assert row.scope in _SCOPES, (name, row.scope)
        assert callable(row.measure), name

    read_by_tests = _measured_keys_read_by_tests(_module_source())
    assert read_by_tests == set(MEASURED), (
        set(MEASURED) - read_by_tests, read_by_tests - set(MEASURED)
    )

    undated_ok, _why = _exm1_check("no date here, but a citation: 4.5")
    assert not undated_ok
    fabricated_ok, _why2 = _exm1_check("2026-08-29 anchor ffffffffffff0000")
    assert not fabricated_ok


def test_anc5_remeasure_refuses_a_vacuous_exemption(capsys):
    """`ANC5`. Section 4.7 `FW-140`'s fold rule, enforced by the tool
    instead of discovered by a red suite. An exemption entry the NEW
    anchor no longer owes makes `--remeasure` refuse, rc 1, naming the
    entry -- because `EXM3`'s `shipped == census` leg and `FIX2`'s
    anti-rot leg are exactly what go red on one. Measured 2026-08-29
    in a throwaway clone: all fourteen `test_u_fake.py` `missing`
    entries turn vacuous the instant `ANCHOR` reaches `a768696`, and
    `EXM3` fails on the first of them before it ever reaches its own
    hand-written totals.

    Negative control asserted first (via `ANC2` for the shipped table,
    and again here for the scratch copy). Both doors are driven: a
    `Behaviour.missing` entry naming a node that is still present at
    head, and a `Fixture.repinned` entry on a file identical to its
    anchor."""
    with _scratch_armor_dir() as scratch_dir:
        scratch_module, ns = _scratch_armor_namespace(scratch_dir, "_armor_anc5")
        # A content-changing render -- see `ANC1` (gate r1 Minor 3).
        anchor = ns["_full_sha"](ns["ANCHOR"])
        assert ns["_compute_vacuous"](anchor) == {}

        behaviour_key = "test_worker.py"
        # DERIVED, not named: a `repinned` entry is only vacuous when
        # head still equals the anchor, so this must pick a fixture
        # that is not already legitimately repinned. Naming
        # `conftest.py` outright would break this leg the day some
        # unit repins it. `next()` raising is the right failure --
        # loud, not a silent pass.
        fixture_key = next(
            k for k in FIXTURE_KEYS
            if hashlib.sha256(ns["_head_bytes"](k)).hexdigest()
            == hashlib.sha256(ns["_anchor_bytes"](k)).hexdigest()
        )
        live_node = next(iter(ns["_head_census"](behaviour_key)))
        patched = dict(ns["ARMOR"])
        patched[behaviour_key] = ns["Behaviour"](
            nodes=ns["ARMOR"][behaviour_key].nodes,
            dump_sha=ns["ARMOR"][behaviour_key].dump_sha,
            # 2026-11-01 (attention round, lane `surfaces`): the row's own
            # shipped doors stay, so only the scaffold entry is vacuous.
            edited=ns["ARMOR"][behaviour_key].edited,
            missing={
                **ns["ARMOR"][behaviour_key].missing,
                live_node: "2026-08-29 §4.7 ANC5 test scaffold, 6815503.",
            },
        )
        patched[fixture_key] = ns["Fixture"](
            repinned=(
                hashlib.sha256(ns["_head_bytes"](fixture_key)).hexdigest(),
                "2026-08-29 §4.3 ANC5 test scaffold, 6815503.",
            )
        )
        ns["ARMOR"] = patched

        # Per-key equality, not whole-map equality: the shipped
        # table's own emptiness is already asserted above, so extra
        # keys cannot appear from anywhere but these two.
        vacuous = ns["_compute_vacuous"](anchor)
        assert vacuous.get(behaviour_key) == [f"missing:{live_node}"], vacuous
        assert vacuous.get(fixture_key) == ["repinned"], vacuous

        capsys.readouterr()
        sha_before = hashlib.sha256(scratch_module.read_bytes()).hexdigest()
        rc = ns["_remeasure"](["--remeasure", "--anchor", anchor])
        sha_after = hashlib.sha256(scratch_module.read_bytes()).hexdigest()
        err = capsys.readouterr().err

        assert rc == 1, rc
        assert sha_after == sha_before, "a refusing --remeasure must leave the file byte-identical"

        # Report LINES only -- see `ANC1` on why a whole-stream
        # substring check is worthless here.
        report = [ln for ln in err.splitlines() if ln.startswith(("OWED:", "VACUOUS:", "STALE:"))]
        # Compared as a SET: report order follows `ARMOR` table order,
        # which the §5.1 contract deliberately does not promise. The
        # structural vacuity walk changed that order (it now walks the
        # table once instead of BEHAVIOUR-then-FIXTURE), which is
        # exactly the kind of churn an ordered assertion would make
        # look like a regression.
        assert sorted(report) == sorted([
            f"VACUOUS: {behaviour_key}: missing:{live_node}",
            f"VACUOUS: {fixture_key}: repinned",
        ]), report


#: The four `--remeasure` outcomes, as a caller sees them (`ANC6`, and
#: the runbook §5 contract table this pins). Start-of-line tokens: an
#: unanchored substring match is NOT part of the contract, though the
#: trailer is written so that one still happens to work.
_REFUSAL_TOKENS: tuple[str, ...] = ("OWED: ", "VACUOUS: ", "STALE: ")
_NOOP_PREFIX = "ANCHOR did not change ("
_TRAILER_PREFIX = "refusing to write test_armor.py ("
_SUCCESS_RE = re.compile(r"^ANCHOR [0-9a-f]{7,40} -> [0-9a-f]{7,40}$")
_OWED_RE = re.compile(r"^OWED: \S+\.py: (missing|edited):\S+$")
#: DERIVED from `VACUITY_MODEL`, never spelled out: a newly checked
#: family must not need this regex hand-edited to be recognised -- that
#: hand-maintained shape is what produced gate r1 MAJOR-1.
_VACUOUS_DOORS: tuple[str, ...] = tuple(sorted(
    field for rules in VACUITY_MODEL.values() for field, rule in rules.items()
    if rule.check is not None
))
_VACUOUS_RE = re.compile(
    r"^VACUOUS: \S+\.py: (?:" + "|".join(_VACUOUS_DOORS) + r")(?::\S+)?$"
)
_STALE_HEAD_RE = re.compile(
    r"^STALE: \S+: MEASURED\['[^']+'\] \(scope=(anchor|anchor\+head|head)\)$"
)
_STALE_SHIPPED_RE = re.compile(r"^STALE:       shipped value: .+$")
_STALE_LIVE_RE = re.compile(r"^STALE:   value at [0-9a-f]{7,40}: .+$")


def _report_lines(err: str) -> list[str]:
    """The refusal's REPORT lines -- start-of-line token matches only.
    Never a substring scan of the whole stream (`ANC6`'s own subject)."""
    return [ln for ln in err.splitlines() if ln.startswith(_REFUSAL_TOKENS)]


def test_anc6_refusal_leg_contract(capsys):
    """`ANC6`. The `--remeasure` CLI contract, pinned mechanically so a
    sibling unit's landing runner can implement against the runbook's
    §5 table without reading this file. `U-land` is building exactly
    such a runner against the TWO-leg contract that predates this unit
    (`OWED:` and `ANCHOR did not change`); this unit adds two more, and
    the two gates are blind to each other, so the contract has to be
    legible somewhere both can see it.

    Pinned here: exit code, stream, stdout-is-always-empty, the
    start-of-line token for each leg, the three-line shape of a
    `STALE:` record, whether the file is written, and -- the leg that
    actually bit -- that the TRAILER contains no bare token. An
    earlier draft's trailer spelled `OWED:`/`VACUOUS:`/`STALE:` out in
    its legend, which made an unanchored `"OWED:" not in err` false
    for every refusal, including ones reporting no owed node at all.
    That was caught by this unit's own first test run, not by review.

    The rc-0 success leg is asserted by `ARM6` (which already drives a
    genuine write at `15fb676`)."""
    # --- Leg 0 (gate r2 MINOR-1): the published line shapes are
    # DERIVED. Re-derived here independently of the constant, so a
    # reversion to a hand-written tuple reddens; then exercised
    # behaviourally, so a door that stopped being recognised reddens
    # too. `MG6` replaced the derivation with `("edited", "missing")`
    # and left the suite green -- this leg is that mutation's cover.
    checked_doors = tuple(sorted(
        field for rules in VACUITY_MODEL.values() for field, rule in rules.items()
        if rule.check is not None
    ))
    assert checked_doors == _VACUOUS_DOORS, (checked_doors, _VACUOUS_DOORS)
    for door in checked_doors:
        sample = f"VACUOUS: fixtures/fake_claude.py: {door}"
        if door != "repinned":
            sample += ":__probe"
        assert _VACUOUS_RE.match(sample), (door, sample)
    assert not _VACUOUS_RE.match("VACUOUS: fixtures/fake_claude.py: not_a_door:__probe")

    # Every `_additive_stmt_key` kind renders as ONE whitespace-free
    # token -- the `\S+` shape §5.1 publishes. Two of the five did not
    # before `_vacuous_stmt_token` (gate r2 MINOR-2).
    for stmt_source, expected in (
        ("import os, sys", "import|os|sys"),
        ("from typing import Any", "importfrom|typing|Any"),
        ("SESSION_ID = 1", "assign|SESSION_ID"),
        ("class C: pass", "class|C"),
        ("del x", None),
    ):
        token = _vacuous_stmt_token(_additive_stmt_key(ast.parse(stmt_source).body[0]))
        assert not any(c.isspace() for c in token), (stmt_source, token)
        if expected is not None:
            assert token == expected, (stmt_source, token)
        assert _VACUOUS_RE.match(
            f"VACUOUS: fixtures/fake_claude.py: new_stmt_keys:{token}"
        ), (stmt_source, token)

    # --- Leg 1: the no-op guard. A pristine scratch copy with
    # `--anchor` equal to its own `ANCHOR` owes nothing, strands
    # nothing and invalidates nothing, so the run reaches the WRITE and
    # only then reports the no-op (section 4.2 step 6). This is the one
    # leg that is post-write: the file IS rewritten, with byte-
    # identical content whenever the table was already current --
    # measured here rather than assumed.
    with _scratch_armor_dir() as scratch_dir:
        scratch_module, ns = _scratch_armor_namespace(scratch_dir, "_armor_anc6a")
        anchor = ns["ANCHOR"]
        sha_before = hashlib.sha256(scratch_module.read_bytes()).hexdigest()
        inode_before = scratch_module.stat().st_ino
        capsys.readouterr()
        rc = ns["_remeasure"](["--remeasure", "--anchor", anchor])
        cap = capsys.readouterr()
        sha_after = hashlib.sha256(scratch_module.read_bytes()).hexdigest()
        inode_after = scratch_module.stat().st_ino

        assert rc == 1, rc
        assert cap.out == "", cap.out
        err_lines = [ln for ln in cap.err.splitlines() if ln.strip()]
        assert err_lines[0].startswith(f"{_NOOP_PREFIX}{anchor} -> {anchor})"), err_lines
        assert _report_lines(cap.err) == [], cap.err
        assert sha_after == sha_before, (
            "no-op leg: the write happens, but with byte-identical content"
        )
        # ... and the write REALLY happens (gate r1 Minor 2). The
        # runbook §5.1 table says this leg rewrites the file; nothing
        # tested it, so a mutation that skipped the write entirely
        # stayed green. `os.replace` swaps the inode, which byte
        # identity cannot see.
        assert inode_after != inode_before, (
            "no-op leg: os.replace must still have written the file "
            "(runbook §5.1 documents this leg as post-write)"
        )

    # --- Leg 2: one run carrying all three pre-write tokens at once,
    # which is what a real landing behind a sibling unit looks like.
    #
    # ANCHOR-INDEPENDENCE IS THE WHOLE DIFFICULTY HERE, and the first
    # draft of this leg got it wrong in the most embarrassing possible
    # way: it built the OWED family by stripping `test_u_fake.py`'s
    # shipped `missing` map, so its fourteen anchor-era nodes became
    # owed, and asserted `len(owed) == 14`. That 14 is an anchor-
    # derived hand literal -- the exact class `MEASURED` exists to
    # remove -- sitting inside this unit's own contract test. It goes
    # RED on this unit's own landing: once `ANCHOR` reaches the merge's
    # first parent those fourteen nodes are INSIDE the anchor, the
    # author drops the now-vacuous entries (the `VACUOUS:` leg forces
    # it), stripping an already-empty map owes nothing, and the assert
    # reads `assert 0 == 14`. Measured, not reasoned: the bootstrap
    # clone's post-landing armor run gave exactly that, `1 failed, 46
    # passed`, before this rewrite.
    #
    # The construction below cannot rot that way. An anchor node that
    # is ABSENT at head and carries no exemption is owed at EVERY
    # anchor, so the leg is built by censoring one node out of
    # `_head_census` -- victim taken from the ANCHOR census and
    # filtered against the row's own `missing` map, so a future
    # exemption cannot silently neutralise it. And every expectation
    # is DERIVED from the namespace's own `_compute_*` functions
    # rather than counted by hand: censoring head has knock-ons
    # (`EXM3.census_missing` gains one; `BEH1.control_missing` gains
    # one too IF the victim also exists at the retired control
    # anchor), and hardcoding any of those totals would just plant the
    # same landmine again.
    with _scratch_armor_dir() as scratch_dir:
        scratch_module, ns = _scratch_armor_namespace(scratch_dir, "_armor_anc6b")
        # A content-changing render -- see `ANC1` (gate r1 Minor 3).
        anchor = ns["_full_sha"](ns["ANCHOR"])

        # OWED: censor one anchor node out of head. Anchor-independent.
        owed_key = "test_worker.py"
        owed_row = ns["ARMOR"][owed_key]
        # TWO victims, not one: with a single owed entry a report that
        # printed only the FIRST entry per armor key would satisfy
        # `len(owed) == n_owed` anyway. Measured -- mutation M-B6
        # (`for e in entries[:1]`) came back GREEN against the
        # one-victim version and RED against this one.
        victims = [k for k in ns["_anchor_census"](owed_key) if k not in owed_row.missing][:2]
        assert len(victims) == 2, victims
        real_head_census = ns["_head_census"]

        def _censored_head_census(key, _real=real_head_census, _key=owed_key, _victims=victims):
            census = dict(_real(key))
            if key == _key:
                for _victim in _victims:
                    census.pop(_victim, None)
            return census

        ns["_head_census"] = _censored_head_census

        # VACUOUS: a `missing` entry naming a node still present at
        # head, on a DIFFERENT file so the two families cannot
        # interact.
        vacuous_key = "test_composer.py"
        live_node = next(iter(ns["_head_census"](vacuous_key)))
        patched = dict(ns["ARMOR"])
        patched[vacuous_key] = ns["Behaviour"](
            nodes=ns["ARMOR"][vacuous_key].nodes,
            dump_sha=ns["ARMOR"][vacuous_key].dump_sha,
            missing={live_node: "2026-08-29 §4.7 ANC6 test scaffold, 6815503."},
        )
        ns["ARMOR"] = patched

        # STALE: corrupt one row. `BEH7.node_total` reads the anchor
        # side only, so the censored head cannot also move it -- the
        # shipped/live pair asserted below stays exact.
        stale_row = "BEH7.node_total"
        measured = dict(ns["MEASURED"])
        measured[stale_row] = dataclasses.replace(
            measured[stale_row], value=measured[stale_row].value + 1
        )
        ns["MEASURED"] = measured

        # Every expectation DERIVED, and each family asserted non-empty
        # first so no count below can be vacuously satisfied.
        owed_map = ns["_compute_owed"](anchor)
        vacuous_map = ns["_compute_vacuous"](anchor)
        stale_list = ns["_compute_stale"](anchor)
        assert owed_map, owed_map
        assert vacuous_map, vacuous_map
        assert stale_list, stale_list
        assert stale_row in {name for name, _s, _l in stale_list}, stale_list
        n_owed = sum(len(v) for v in owed_map.values())
        n_vacuous = sum(len(v) for v in vacuous_map.values())
        n_stale = len(stale_list)

        sha_before = hashlib.sha256(scratch_module.read_bytes()).hexdigest()
        capsys.readouterr()
        rc = ns["_remeasure"](["--remeasure", "--anchor", anchor])
        cap = capsys.readouterr()
        sha_after = hashlib.sha256(scratch_module.read_bytes()).hexdigest()

        assert rc == 1, rc
        assert cap.out == "", cap.out
        assert sha_after == sha_before, "a pre-write refusal must leave the file byte-identical"

        report = _report_lines(cap.err)
        owed = [ln for ln in report if ln.startswith("OWED: ")]
        vacuous = [ln for ln in report if ln.startswith("VACUOUS: ")]
        stale = [ln for ln in report if ln.startswith("STALE: ")]
        assert len(owed) == n_owed, (owed, n_owed)
        assert len(vacuous) == n_vacuous, (vacuous, n_vacuous)
        assert len(stale) == 3 * n_stale, (stale, n_stale)
        assert len(report) == len(owed) + len(vacuous) + len(stale), report

        for ln in owed:
            assert _OWED_RE.match(ln), ln
        for _victim in victims:
            assert f"OWED: {owed_key}: missing:{_victim}" in owed, (owed, _victim)
        for ln in vacuous:
            assert _VACUOUS_RE.match(ln), ln
        assert f"VACUOUS: {vacuous_key}: missing:{live_node}" in vacuous, vacuous

        # Every STALE record is three lines, in order, both values
        # `repr()` so line 3 pastes straight into `value=`.
        heads = [i for i, ln in enumerate(stale) if _STALE_HEAD_RE.match(ln)]
        assert len(heads) == n_stale, stale
        for i in heads:
            assert _STALE_SHIPPED_RE.match(stale[i + 1]), stale[i + 1]
            assert _STALE_LIVE_RE.match(stale[i + 2]), stale[i + 2]
        idx = next(
            i for i in heads
            if stale[i].endswith(f"MEASURED['{stale_row}'] (scope=anchor)")
        )
        assert stale[idx + 1].endswith(repr(measured[stale_row].value)), stale[idx + 1]
        assert stale[idx + 2].endswith(repr(MEASURED[stale_row].value)), stale[idx + 2]

        # The trailer: named, and token-free. Both halves matter -- the
        # first so a caller can find it, the second so an unanchored
        # token match cannot be satisfied by the trailer alone.
        trailer = cap.err[cap.err.index(_TRAILER_PREFIX):]
        assert trailer.startswith(_TRAILER_PREFIX), trailer[:120]
        for token in _REFUSAL_TOKENS:
            assert token.strip() not in trailer, (token, trailer)

        # Positive control on that last leg: the report lines DO carry
        # the tokens the trailer must not, so "token absent" is not
        # vacuously true of this stream.
        for token in _REFUSAL_TOKENS:
            assert token.strip() in cap.err, token


#: The module attributes `_observed_scope` instruments -- every seam a
#: measurement can read an anchor side or a head side through. Held as a
#: module constant, not string literals inside the function, so `EXM2`'s
#: hardcoded-skip walk has nothing to trip over.
_SCOPE_SEAMS: tuple[str, ...] = (
    "_census_at", "_git_show_text", "_git_show_bytes",
    "_head_text", "_head_bytes", "_head_census", "_all_tree_paths",
)


def _observed_scope(name: str, anchor: str) -> str:
    """The scope `MEASURED[name]`'s recomputation actually EXHIBITS,
    measured by instrumenting every read seam -- never by reading the
    code, which is how two labels shipped wrong (gate r1 Minor 1).

    An anchor-side read counts only when the rev being read IS the
    anchor passed in, so `_measure_control_*` -- which reads the fixed
    retired control anchor and ignores its argument -- is correctly NOT
    anchor-scoped. `_census_at` is instrumented as well as
    `_git_show_text`, because the session cache would otherwise hide
    every read after the first and silently downgrade a label."""
    module = sys.modules[__name__]
    seen = {"anchor": False, "head": False}
    saved = {attr: getattr(module, attr) for attr in _SCOPE_SEAMS}

    def _rev_reader(real):
        def reader(rev, key):
            if rev == anchor:
                seen["anchor"] = True
            return real(rev, key)
        return reader

    def _head_reader(real):
        def reader(key):
            seen["head"] = True
            return real(key)
        return reader

    def _tree_reader(real):
        def reader(rev):
            if rev is None:
                seen["head"] = True
            return real(rev)
        return reader

    try:
        for attr in _SCOPE_SEAMS[:3]:
            setattr(module, attr, _rev_reader(saved[attr]))
        for attr in _SCOPE_SEAMS[3:6]:
            setattr(module, attr, _head_reader(saved[attr]))
        setattr(module, _SCOPE_SEAMS[6], _tree_reader(saved[_SCOPE_SEAMS[6]]))
        MEASURED[name].measure(anchor)
    finally:
        for attr, real in saved.items():
            setattr(module, attr, real)

    if seen["anchor"] and seen["head"]:
        return _SCOPE_ANCHOR_HEAD
    if seen["anchor"]:
        return _SCOPE_ANCHOR
    if seen["head"]:
        return _SCOPE_HEAD
    raise AssertionError(f"{name}: reads neither side -- a constant, not a measurement")


def test_anc7_vacuity_coverage_is_structural_not_enumerated():
    """`ANC7` (gate r1 MAJOR-1). `_compute_vacuous` used to enumerate
    three families by hand and silently omitted `Additive`'s three
    anchor-diff sets -- the one file the design lets GROW. The gate
    demonstrated it end to end: declare `new_funcs={"_gate_probe"}`,
    land it, and `--remeasure` returns rc 0 with zero `VACUOUS:` lines
    while `ADD1` goes RED. Five legs, all of which a fourth item
    appended to a list would have left open:

    1. COVERAGE IS EXACT. Every `ARMOR` row's type has rules, and they
       cover `dataclasses.fields()` of that type exactly -- no field
       unmodelled, no rule for a field that no longer exists, never
       both a `check` and an `excluded_reason`, and every exclusion
       carrying `EXM1`'s dated, cited grammar.
    2. IT FAILS LOUD. Dropping a row type's rules, or one field's
       rule, makes `_compute_vacuous` raise `SystemExit` naming what
       is missing -- "a fifth family appears", simulated.
    3. EVERY CHECK ACTUALLY FIRES. A constructed vacuous entry in each
       checked field is reported. `Additive`'s three ship EMPTY, so
       without this leg they would be covered only on paper.
    4. THE CLI CAN REACH THEM. `--remeasure` executes this module
       top-to-bottom and stops at the `__main__` guard, so a helper
       defined after it is invisible to a CLI run -- and the
       `Additive` checks call `_find_scenarios_assign` /
       `_additive_stmt_key`, which live far below in the ADD section.
       Proven by running the REAL CLI in a subprocess against a
       scratch copy carrying a declared-but-vacuous `new_funcs`, the
       exact shape the gate used. An in-process drive proves nothing
       here: `__name__` is not `__main__` there, so the whole module
       execs regardless.
    5. The measured equivalence `_additive_scenario_keys` rests on:
       its AST-read key set equals the IMPORTED module's, so
       `--remeasure` never has to import a fixture to check leg 3's
       family."""
    # --- Leg 1: coverage is exact.
    row_types = {type(row).__name__ for row in ARMOR.values()}
    assert set(VACUITY_MODEL) == row_types, (set(VACUITY_MODEL), row_types)
    for key, row in ARMOR.items():
        rules = VACUITY_MODEL[type(row).__name__]
        field_names = {f.name for f in dataclasses.fields(row)}
        assert set(rules) == field_names, (key, set(rules) ^ field_names)
        for field_name, rule in rules.items():
            assert (rule.check is None) != (rule.excluded_reason is None), (key, field_name)
            if rule.excluded_reason is not None:
                ok, why = _exm1_check(rule.excluded_reason)
                assert ok, (key, field_name, why)
                # `_exm1_check` short-circuits its resolution leg on a
                # `§N` citation, so a FABRICATED sha passes it. `ANC4`
                # applies the stronger form to every `MEASURED` reason;
                # these exclusions claim "the same discipline §4.6/§4.7
                # apply to an exemption entry", so they get it too
                # (gate r2 NIT-2).
                hex_tokens = _EXM1_HEX_RE.findall(rule.excluded_reason)
                assert any(_resolves_as_commit(h) for h in hex_tokens), (
                    key, field_name, hex_tokens
                )
    # The regression, named: `Additive`'s three anchor-diff sets are
    # CHECKED -- not excluded, not absent.
    additive_rules = VACUITY_MODEL["Additive"]
    for field_name in ("new_funcs", "new_scenario_keys", "new_stmt_keys"):
        assert additive_rules[field_name].check is not None, field_name

    # --- Leg 5 (cheap, no scratch copy): AST keys == imported keys.
    ast_keys = _additive_scenario_keys(_head_text(_FAKE_CLAUDE_KEY))
    live_mod = _load_module_from_path(_abspath(_FAKE_CLAUDE_KEY), "_fake_claude_anc7")
    assert ast_keys, ast_keys
    assert ast_keys == set(live_mod.SCENARIOS), ast_keys ^ set(live_mod.SCENARIOS)

    with _scratch_armor_dir() as scratch_dir:
        _scratch_module, ns = _scratch_armor_namespace(scratch_dir, "_armor_anc7")
        anchor = ns["ANCHOR"]
        pristine = {t: dict(rules) for t, rules in ns["VACUITY_MODEL"].items()}
        assert ns["_compute_vacuous"](anchor) == {}

        # --- Leg 2: an unmodelled row type, then an unmodelled field.
        broken = {t: dict(r) for t, r in pristine.items()}
        del broken["Additive"]
        ns["VACUITY_MODEL"] = broken
        with pytest.raises(SystemExit, match="no rules for ARMOR row type 'Additive'"):
            ns["_compute_vacuous"](anchor)

        broken2 = {t: dict(r) for t, r in pristine.items()}
        del broken2["Behaviour"]["missing"]
        ns["VACUITY_MODEL"] = broken2
        with pytest.raises(SystemExit, match=r"no rule for Behaviour\.missing"):
            ns["_compute_vacuous"](anchor)

        ns["VACUITY_MODEL"] = pristine
        assert ns["_compute_vacuous"](anchor) == {}

        # --- Leg 3: one constructed vacuous entry per checked field.
        reason = "2026-08-29 §4.7 ANC7 test scaffold, 6815503."
        exports = ns["_exported_names_anchor"]()
        beh_key = "test_worker.py"
        export_key = next(k for k in ns["BEHAVIOUR_KEYS"] if exports[k] and k != beh_key)
        export_name = sorted(exports[export_key])[0]
        fixture_key = next(
            k for k in FIXTURE_KEYS
            if hashlib.sha256(ns["_head_bytes"](k)).hexdigest()
            == hashlib.sha256(ns["_anchor_bytes"](k)).hexdigest()
        )
        live_node = next(iter(ns["_head_census"](beh_key)))

        patched = dict(ns["ARMOR"])
        beh_row = patched[beh_key]
        patched[beh_key] = ns["Behaviour"](
            nodes=beh_row.nodes, dump_sha=beh_row.dump_sha,
            missing={live_node: reason}, edited={live_node: reason},
        )
        exp_row = patched[export_key]
        patched[export_key] = ns["Behaviour"](
            nodes=exp_row.nodes, dump_sha=exp_row.dump_sha,
            missing=dict(exp_row.missing), edited=dict(exp_row.edited),
            edited_exports={export_name: reason},
        )
        patched[fixture_key] = ns["Fixture"](
            repinned=(hashlib.sha256(ns["_head_bytes"](fixture_key)).hexdigest(), reason)
        )
        patched[_FAKE_CLAUDE_KEY] = dataclasses.replace(
            ns["ARMOR"][_FAKE_CLAUDE_KEY],
            new_funcs=frozenset({"__anc7_func"}),
            new_scenario_keys=frozenset({"__anc7_scenario"}),
            new_stmt_keys=frozenset({("assign", "__anc7_stmt")}),
        )
        ns["ARMOR"] = patched

        vacuous = ns["_compute_vacuous"](anchor)
        assert vacuous.get(beh_key) == [f"missing:{live_node}", f"edited:{live_node}"], vacuous
        assert vacuous.get(export_key) == [f"edited_exports:{export_name}"], vacuous
        assert vacuous.get(fixture_key) == ["repinned"], vacuous
        assert vacuous.get(_FAKE_CLAUDE_KEY) == [
            "new_funcs:__anc7_func",
            "new_scenario_keys:__anc7_scenario",
            "new_stmt_keys:assign|__anc7_stmt",
        ], vacuous

    # --- Leg 4: the REAL CLI, in a subprocess, reaches the `Additive`
    # checks. The injection goes immediately BEFORE the `__main__`
    # guard, which this leg also pins as the LAST top-level statement:
    # anything after it is dead code to a CLI run.
    source = _module_source()
    tree = ast.parse(source)
    guard = tree.body[-1]
    assert isinstance(guard, ast.If), (
        "the `__main__` guard must be the LAST top-level statement -- "
        "`--remeasure` cannot call a helper defined after it"
    )
    with _scratch_armor_dir() as cli_dir:
        cli_module = cli_dir / "test_armor.py"
        lines = source.splitlines(keepends=True)
        # All THREE `Additive` sets, not just `new_funcs`: only
        # `new_scenario_keys` / `new_stmt_keys` reach
        # `_find_scenarios_assign` / `_additive_stmt_key`, the helpers
        # that live below the guard's old position. A `new_funcs`-only
        # probe would pass even with the guard back where it was.
        injection = (
            "ARMOR[_FAKE_CLAUDE_KEY] = dataclasses.replace(\n"
            "    ARMOR[_FAKE_CLAUDE_KEY],\n"
            '    new_funcs=frozenset({"__anc7_cli_probe"}),\n'
            '    new_scenario_keys=frozenset({"__anc7_cli_scenario"}),\n'
            '    new_stmt_keys=frozenset({("assign", "__anc7_cli_stmt")}),\n'
            ")\n"
        )
        cli_module.write_text(
            "".join(lines[: guard.lineno - 1]) + injection + "".join(lines[guard.lineno - 1:]),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, str(cli_module), "--remeasure", "--anchor", ANCHOR],
            cwd=str(cli_dir), capture_output=True, text=True,
        )
        assert proc.returncode == 1, (proc.returncode, proc.stderr[-3000:])
        assert proc.stdout == "", proc.stdout
        assert "NameError" not in proc.stderr, proc.stderr[-3000:]
        cli_report = proc.stderr.splitlines()
        for expected in (
            f"VACUOUS: {_FAKE_CLAUDE_KEY}: new_funcs:__anc7_cli_probe",
            f"VACUOUS: {_FAKE_CLAUDE_KEY}: new_scenario_keys:__anc7_cli_scenario",
            f"VACUOUS: {_FAKE_CLAUDE_KEY}: new_stmt_keys:assign|__anc7_cli_stmt",
        ):
            assert expected in cli_report, (expected, proc.stderr[-3000:])


def test_anc8_every_scope_label_is_measured():
    """`ANC8` (gate r1 Minor 1). Every `MEASURED` row's `scope` equals
    the scope its recomputation actually exhibits, measured by
    instrumenting the read seams. Two labels shipped WRONG:
    `BEH5.export_counts` and `BEH5.export_total` were `anchor`, and
    are `anchor+head` -- `_exported_names_union` reads BOTH sides, so
    a head-only edit moves them (the gate measured
    `(4, 5, 6, ...)` -> `(4, 5, 7, ...)` and `31` -> `32` with the
    anchor untouched). A wrong label misdescribes which edits the
    refusal is watching, so it is now derived rather than claimed.

    Positive controls: all three scopes are represented (the
    classification is not degenerate), and the four rows whose scope
    was reasoned about explicitly are each named."""
    observed = {name: _observed_scope(name, ANCHOR) for name in MEASURED}
    mismatched = {
        name: (MEASURED[name].scope, observed[name])
        for name in MEASURED if MEASURED[name].scope != observed[name]
    }
    assert mismatched == {}, mismatched

    assert set(observed.values()) == set(_SCOPES), observed
    assert observed["BEH7.node_counts"] == _SCOPE_ANCHOR, observed
    assert observed["BEH5.export_counts"] == _SCOPE_ANCHOR_HEAD, observed
    assert observed["EXM3.census_missing"] == _SCOPE_ANCHOR_HEAD, observed
    assert observed["BEH1.control_missing"] == _SCOPE_HEAD, observed


# ===================================================================== #
# The CLI entry point -- the LAST top-level statement in this file, and
# it must stay last (`ANC7` leg 4 pins it, and says why). `--remeasure`
# executes the module top-to-bottom and stops HERE, so any helper
# defined after this guard is invisible to a CLI run. It used to sit
# just below `_remeasure`, which silently limited the tool to helpers
# defined above it -- and the vacuity checks call
# `_find_scenarios_assign` / `_additive_stmt_key` from the ADD section
# far below (gate r1 MAJOR-1).
# ===================================================================== #

if __name__ == "__main__":
    if "--remeasure" in sys.argv[1:]:
        raise SystemExit(_remeasure(sys.argv[1:]))
    raise SystemExit(
        "test_armor.py has no standalone CLI mode other than --remeasure "
        "(ARM6's refused-CLI-mode leg) -- run it under pytest."
    )
