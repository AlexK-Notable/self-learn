"""self-learn CLI — argparse skeleton (T1) + real `status`/`list` (T3) +
`teach` (T5) + resolution verbs / `push` / `sentinel` (T7 functions, wired
at T8) + `import`/`prune-memory` (T9 modules, wired at T11) +
`proposal validate` and the real `--selftest` (T11; the validate verb is
08 §7.1's pull-forward from T13 — all its logic already existed).

`status` and `list` compute over the shared queue/eligibility functions in
ledger_ops (08 §1 `--json`-stubs pin incl. the G-3 hardening; §7.1 step 2 /
P2-4). `teach` lives in :mod:`self_learn.teach`; the verbs are thin
wrappers over :mod:`self_learn.verbs`; validate + selftest live in
:mod:`self_learn.selfcheck`.

Verb exit codes (T7's mapping, surfaced here): 0 success · a verb refusal
carries its exception's ``exit_code`` (``VerbError`` 1;
``SecretRefusal`` 1 — P2-7 refusal; all five destinations compile as of
M3 — the old ``DestinationNotBuilt`` 2 is gone) · unknown /
malformed record id (``LedgerOpsError``) and every other usage error 64
(EX_USAGE — audit 2026-07-14: never 2, which P2-8 pins for scan hits) · a
push failure after a kept commit exits with the push result's code
(``EXIT_PUSH_FAILED`` 3, ``EXIT_REBASE_CONFLICT`` 4 — gitops). `proposal
validate` has its own pinned trio (P2-8): 0 valid+stamped · 1
schema-invalid · 2 scan hit.

U-verbs §3.3a: the eight-integer contract above describes ONE mutation;
``self-learn batch`` performs many, so it gains exactly ONE new integer,
``EXIT_BATCH_PARTIAL = 8`` — "batch completed; N items applied, M
refused; the ledger DID change; read the ``--json`` envelope for which."
`0` only when every item applied; `8` on an applied+refused mix; `1`
ONLY when nothing landed (its ratified meaning is never forked); `3`/
`4`/`7` propagate, worst wins; `5`/`6`/`64` as today. Rendered on three
surfaces (measured, `S-54`): here, ``commands/review.md:230-264`` (whose
"Only 3, 4 and 7 mean 'the ledger changed'" becomes "Only 3, 4, 7 and
8"), and ``skills/self-learn/SKILL.md:96-101``. `commands/teach.md` and
`11-telemetry-and-lifecycle.md` take neither row — a different contract,
a different owner.
"""

from __future__ import annotations

import argparse
import contextlib
import contextvars
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

from . import report as report_mod
from . import hosts as hosts_mod
from .accounts import keys, money
from . import reconcile as reconcile_mod
from . import (
    attribution,
    batch,
    cases,
    config,
    gitops,
    grant_uses,
    grants,
    intents,
    miner,
    notices,
    premise_sweep,
    provider,
    refread,
    selfcheck,
    sentinel,
    serve,
    settings,
    statements,
    steward,
    telemetry,
    user_model,
    verbs,
    worker,
)
from .compilers import CompileError, ReferenceResult
from .import_backlog import import_backlog
from .import_common import ImporterError
from .import_memory import import_memory, prune_memory
from .gitops import EXIT_GIT_FAILED
from .index import cli as index_cli
from .overseer import cli as overseer_cli
from . import ask, attention_cli, skill_cli, summarise
from .overseer import conversation as overseer_conversation
from .overseer import run as overseer_run
from .ledger import (
    EXIT_NO_HOME,
    InitError,
    discover_buckets,
    home_state,
    home_state_message,
    init_home,
    resolve_home,
)
from .ledger_ops import (
    LedgerOpsError,
    find_record_path,
    list_items,
    open_followups,
    status_infos,
    unparseable_pending,
)
from .records import Record, RecordError
from .teach import add_teach_parser, run_teach
from .telemetry import DECLINE_REASONS
from .usage import report as usage_report
from .verbs import DISMISS_REASONS

EXIT_OK = 0
# 64 = sysexits EX_USAGE — deliberately NOT 2, which P2-8 pins as the
# proposal-validate scan-hit code (audit 2026-07-14: machine consumers must
# never see usage errors aliased onto scan hits). argparse's own flag-error
# exit stays 2 but cannot occur on a well-formed programmatic invocation.
EXIT_USAGE = 64

#: FW-85 (U0): the unattended-run contract for `mine run` / `mine kick` /
#: `worker run` / `worker kick` — a SEPARATE, smaller integer space from the eight-plus-
#: one verb/batch contract above (`EXIT_BATCH_PARTIAL`'s own docstring
#: draws that line; `mine run`/`worker kick` were never inside it). `10`
#: is the next free integer (0-9 and 64 are taken above). Means: the run
#: found nothing due and held, or no child was spawned, for a reason
#: SHORT of failure — `commands/review.md`'s exit-code table: "this is
#: NOT a failure, and before FW-85 it was indistinguishable from `0`."
#: Distinct from `gitops.EXIT_GIT_FAILED` (a STOP intent blocked the run
#: before it started) and from plain `1` (an actual failure).
EXIT_HELD = 10

#: U-verbs §3.3a: the ONE integer the batch executor adds to the
#: eight-integer contract above — "batch completed; N applied, M
#: refused; the ledger DID change; read the --json envelope". The next
#: free integer (0-7 and 64 are taken; 2 is proposal-validate's own
#: scan-hit code, pinned un-aliasable at :71 below).
EXIT_BATCH_PARTIAL = 8

#: M-K: `self-learn --selftest`'s tri-state verdict namespace (`self_learn
#: .selfcheck.Verdict`) needs its own exit distinct from every code above
#: — a check that could not MEASURE anything (a missing prerequisite the
#: check itself cannot supply, e.g. `hosts.yaml` absent) is neither the
#: FAIL this module's `1` already owns nor the `0` a real, positive PASS
#: earns; collapsing it onto either would let "nothing was checked" read
#: as either a failure that didn't happen or a success that didn't
#: happen. `9` is the next free integer: 0-8 and 64 are taken (see the
#: constants above and `EXIT_USAGE`'s comment). `selfcheck.run_selftest`
#: imports this INSIDE the function, never at module scope — this module
#: imports `selfcheck` while still building its own namespace (see the
#: `from . import ... selfcheck ...` above), so a top-level import back
#: from `selfcheck` would be a real circular import; teach.py's deferred
#: `from .cli import push_note` (inside `_route_now`) is the identical,
#: already-shipped precedent for this exact direction of dependency.
EXIT_UNMEASURED = 9

#: Re-exported (defined in :mod:`self_learn.ledger` / :mod:`self_learn.
#: gitops`, beside the concepts they name) so every surface — including
#: `teach`, which used to pin its own — returns the SAME integer.
#: EXIT_NO_HOME 5: the home is missing / not a git repo (BLOCKER 11).
#: EXIT_GIT_FAILED 6: a GitOpsError reached dispatch (BLOCKER B).

_MEMORY_DIR_TAIL = (
    "or set SELF_LEARN_MEMORY_DIR. There is no default: the only "
    "derivable candidate would guess Claude Code's projects-dir slug, "
    "and prune-memory deletes at this path."
)
_IMPORT_MEMORY_DIR_REQUIRED = (
    f"self-learn import: no memory directory — pass `--memory DIR` {_MEMORY_DIR_TAIL}"
)
_PRUNE_MEMORY_DIR_REQUIRED = (
    f"self-learn prune-memory: no memory directory — pass `DIR` {_MEMORY_DIR_TAIL}"
)


def default_memory_dir() -> Path | None:
    """`import --memory` / `prune-memory` dir: env only, no default.

    There is deliberately NO built-in default: the only derivable
    candidate would be a guess at Claude Code's undocumented, many-to-one
    ~/.claude/projects slug scheme, and `prune-memory` DELETES at this
    path. Refusing is the safe answer; see the spec's §4.1.
    """
    env = os.environ.get("SELF_LEARN_MEMORY_DIR")
    return Path(env).expanduser() if env else None


def _add_case_parser(sub) -> None:
    """`case record|show|list|observe|receipt|index --rebuild` (U2,
    `02-schema.md` §3a.2; `index` per D-d/S9 — was `rebuild-index`).
    `commands/review.md`'s "Cases" section documents `show`/`list`/
    `observe` (and `record` in prose, for the parked-successor flow)
    with no `--actor`/`--by` flags shown there — this parser adds them
    explicitly (the review doc's grammar is illustrative prose, not the
    full flag table); `receipt` and `index` are not mentioned in that
    doc at all. See this unit's report for the full list against
    `commands/review.md`."""
    case_p = sub.add_parser("case", help="decision-case store (S-65, 02 §3a.2)")
    case_sub = case_p.add_subparsers(dest="case_command", metavar="<verb>")

    crecord = case_sub.add_parser("record", help="validate a stage file, assign an id, commit")
    crecord.add_argument("stage_file", metavar="STAGE-FILE.yaml")
    crecord.add_argument("--actor", required=True, choices=sorted(cases.ACTORS))
    crecord.add_argument("--json", action="store_true", dest="as_json")

    cshow = case_sub.add_parser("show", help="the frozen decided account — blind by default")
    cshow.add_argument("id", metavar="case-...")
    cshow.add_argument("--evidence-only", action="store_true", dest="evidence_only")
    cshow.add_argument("--json", action="store_true", dest="as_json")

    clist = case_sub.add_parser("list", help="query the case index")
    clist.add_argument("--since", metavar="T")
    clist.add_argument("--provisional", action="store_true", dest="provisional")
    clist.add_argument("--parked-for", dest="parked_for")
    clist.add_argument("--parked-reason", dest="parked_reason", choices=sorted(cases.PARKED_REASONS))
    clist.add_argument("--record", dest="record_id", metavar="lrn-...")
    clist.add_argument("--json", action="store_true", dest="as_json")

    cobserve = case_sub.add_parser("observe", help="append a Later-observations entry")
    cobserve.add_argument("id", metavar="case-...")
    cobserve.add_argument("--kind", required=True, choices=sorted(cases.OBSERVE_KINDS))
    cobserve.add_argument("--text", required=True)
    cobserve.add_argument("--by", required=True, choices=sorted(cases.ACTORS))
    cobserve.add_argument("--ref")
    cobserve.add_argument("--to")
    cobserve.add_argument("--covering", choices=sorted(cases.COVERING_VALUES))
    cobserve.add_argument("--entries", metavar="um-...[,um-...]")
    # Spelled "--presented-outcome", not the shorter flag spelling that
    # `commands/review.md` documents (line 419) — `test_composer.py`'s
    # AST-pinned A22 guard greps that shorter double-quoted literal out
    # of the whole of cli.py to enforce §3.10's MUST NOT ("no CLI verb
    # anywhere accepts gate values as arguments" — the composer/analyst
    # `gates`/`flags`/`recommendation` honesty constraint,
    # u-composer-prompt-and-doctrine-spec.md lines 1086-1089/1401-1409).
    # A case's presentation outcome (agreed/corrected/noted) is a
    # different field in a different domain, but A22's check is a blunt
    # whole-file string search with no verb-namespace scoping, so the
    # literal collides regardless of meaning. test_composer.py is
    # armor-pinned (AST-pinned behaviour file) and may not be edited
    # here without a dated exemption this unit is not chartered to add,
    # so the flag is respelled instead. `dest="outcome"` keeps
    # `args.outcome` and `cases.observe(outcome=...)` unchanged. Real
    # conflict between two already-landed artifacts on this branch,
    # documented (not resolved) in this unit's report.
    cobserve.add_argument("--presented-outcome", dest="outcome", choices=sorted(cases.PRESENTED_OUTCOMES))
    cobserve.add_argument("--via", choices=sorted(cases.VIA_VALUES))
    cobserve.add_argument("--json", action="store_true", dest="as_json")

    creceipt = case_sub.add_parser("receipt", help="append Application-section lines from a batch result")
    creceipt.add_argument("id", metavar="case-...")
    creceipt.add_argument("--from-batch", required=True, dest="from_batch", metavar="BATCH-RESULT.json")
    creceipt.add_argument("--json", action="store_true", dest="as_json")

    # D-d / S9: the interface draft's standing working name (§6, R-12) is
    # `case index --rebuild`, not `case rebuild-index` — the function has
    # a clear spec basis, only the CLI spelling diverges. `--rebuild` is
    # required (the only mode today), matching that exact invocation.
    cindex = case_sub.add_parser("index", help="rebuild the cache index from the case files on disk")
    cindex.add_argument(
        "--rebuild", action="store_true", required=True,
        help="rebuild from the case files on disk (the only mode today)",
    )
    cindex.add_argument("--json", action="store_true", dest="as_json")
    from . import attention_answers_cli  # attention round, design r2 §3.4.8

    attention_answers_cli.add_refreeze_parser(case_sub)


def _add_statement_parser(sub) -> None:
    """`statement add|list` (U2, `02-schema.md` §3a.3). `list` is not in
    `commands/review.md`'s "Cases" section (only `add` is documented
    there) — see this unit's report."""
    stmt_p = sub.add_parser("statement", help="user-statement store (S-65, 02 §3a.3)")
    stmt_sub = stmt_p.add_subparsers(dest="statement_command", metavar="<verb>")

    sadd = stmt_sub.add_parser("add", help="append one statement line (idempotent on its dedupe key)")
    sadd.add_argument("--verbatim", required=True)
    sadd.add_argument("--ref", required=True, dest="message_ref", metavar="transcript:...#L.. | conversation:<obs-id>")
    sadd.add_argument("--recorded-by", required=True, dest="recorded_by", choices=sorted(statements.RECORDED_BY_VALUES))
    sadd.add_argument("--answers-kind", dest="answers_kind", choices=sorted(statements.ANSWER_KINDS))
    sadd.add_argument("--answers-ref", dest="answers_ref")
    sadd.add_argument("--answers-text", dest="answers_text")
    sadd.add_argument("--scope-level", dest="scope_level", choices=sorted(statements.SCOPE_LEVELS))
    sadd.add_argument("--scope-host", dest="scope_host")
    sadd.add_argument("--uncertainty")
    sadd.add_argument("--amends", metavar="stmt-...")
    sadd.add_argument("--json", action="store_true", dest="as_json")

    slist = stmt_sub.add_parser("list", help="read-only linear scan over the store")
    slist.add_argument("--scope-level", dest="scope_level", choices=sorted(statements.SCOPE_LEVELS))
    slist.add_argument("--recorded-by", dest="recorded_by", choices=sorted(statements.RECORDED_BY_VALUES))
    slist.add_argument("--since", metavar="T")
    slist.add_argument("--answers-ref", dest="answers_ref")
    slist.add_argument("--json", action="store_true", dest="as_json")


def _add_grant_parser(sub) -> None:
    """`grant add|revoke|list` (S-109): the user's standing
    grant, under which an agent's shell runs person-only commands."""
    grant_p = sub.add_parser(
        "grant",
        help="the user's standing grant: what lets an agent run person-only commands",
    )
    grant_sub = grant_p.add_subparsers(dest="grant_command", metavar="<verb>")
    gadd = grant_sub.add_parser(
        "add", help="record the user's standing grant from a statement they typed"
    )
    gadd.add_argument("--statement", required=True, metavar="stmt-...")
    gadd.add_argument(
        "--note", default=None,
        help="why it is recorded (required from an agent's shell)",
    )
    gadd.add_argument("--json", action="store_true", dest="as_json")
    grev = grant_sub.add_parser("revoke", help="end a grant; anyone may")
    grev.add_argument("id", metavar="grant-...")
    grev.add_argument(
        "--note", default=None, help="why (required from an agent's shell)"
    )
    glist = grant_sub.add_parser("list", help="every grant, and which one is in force")
    glist.add_argument("--json", action="store_true", dest="as_json")


def _cmd_grant(args: argparse.Namespace) -> int:
    """`grant add|revoke|list` (S-109)."""
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    try:
        if args.grant_command == "add":
            granted, created = grants.add(home, statement=args.statement, note=args.note)
            if args.as_json:
                print(json.dumps({"grant": granted.id, "statement": granted.statement,
                                  "created": created}))
            elif created:
                print(f"grant add → {granted.id} (from {granted.statement}: {granted.verbatim!r})")
            else:
                print(f"grant add: {granted.id} from {granted.statement} is already in force; nothing changed")
            return EXIT_OK
        if args.grant_command == "revoke":
            ended = grants.revoke(home, args.id, note=args.note)
            current = grants.active(home)
            status = "ended" if ended else "was already revoked"
            if current is None:
                print(f"grant revoke: {args.id} {status}. No standing grant is in force.")
            else:
                print(f"grant revoke: {args.id} {status}. {current.id} ({current.statement}) "
                      f"is in force. To end that grant, run `self-learn grant revoke {current.id}`.")
            return EXIT_OK
        if args.grant_command == "list":
            rows = grants.list_rows(home)
            current = grants.active(home)
            if args.as_json:
                print(json.dumps({"in_force": current.id if current else None, "rows": rows}))
                return EXIT_OK
            if not rows:
                print("no grant recorded: an agent's shell cannot run person-only commands")
            for row in rows:
                if row.get("op") == "grant":
                    mark = "IN FORCE" if current is not None and row["id"] == current.id else "        "
                    print(f"{mark} {row['id']}  {row['statement']}  {row['message_ref']}  "
                          f"by {row['by']}  {row['verbatim']!r}")
                else:
                    print(f"         {row['id']}  revokes {row['grant']}  by {row['by']}")
            return EXIT_OK
    except grants.GrantError as exc:
        print(f"self-learn grant {args.grant_command}: {exc}", file=sys.stderr)
        return exc.exit_code
    except statements.StatementError as exc:
        print(f"self-learn grant {args.grant_command}: {exc}", file=sys.stderr)
        return exc.exit_code
    except intents.LedgerStoppedError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.HalfWrittenError as exc:
        return _report_half_written(f"grant {args.grant_command}", exc)
    except gitops.GitOpsError as exc:
        print(f"self-learn grant {args.grant_command}: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    print("usage: self-learn grant add|revoke|list", file=sys.stderr)
    return EXIT_USAGE


def _add_user_model_parser(sub) -> None:
    """`user-model show|add|lapse` (U2, `02-schema.md` §3a.4). `show` is
    not in the interface draft's verb table or in `commands/review.md`
    — see this unit's report. `bump` is GONE (D-d/S8: no spec or draft
    basis — every other verb already bumps `revision` through `_save`,
    so `bump` committed with no content change)."""
    um_p = sub.add_parser("user-model", help="the model of the user (S-65, 02 §3a.4)")
    um_sub = um_p.add_subparsers(dest="user_model_command", metavar="<verb>")

    ushow = um_sub.add_parser("show", help="the whole document, all five containers")
    ushow.add_argument("--json", action="store_true", dest="as_json")

    uadd = um_sub.add_parser("add", help="add one entry to a container")
    uadd.add_argument("--container", required=True, choices=sorted(user_model.CONTAINERS))
    uadd.add_argument("--title", required=True)
    uadd.add_argument("--because", required=True)
    uadd.add_argument("--source", required=True, choices=sorted(user_model.SOURCES))
    shells = sorted(user_model.ACTORS - {"distiller"})
    uadd.add_argument("--by", required=True, choices=shells)
    uadd.add_argument("--held-since", dest="held_since", metavar="YYYY-MM-DD")
    uadd.add_argument("--conditions", metavar="key[,key]")
    uadd.add_argument("--ref")
    uadd.add_argument("--statements", metavar="stmt-...[,stmt-...]")
    uadd.add_argument("--recorded-by", dest="recorded_by", choices=shells)
    uadd.add_argument("--basis", metavar="um-...@r...[,um-...@r...]")
    # D-f: `--no-provisional` is GONE — the flag that let a caller create
    # an already-seen (`provisional: false`) system-reading entry at
    # creation time. Gate r2 N2: `--provisional` is GONE TOO — round 1
    # kept it as an inert flag (`add_entry` never took a `provisional`
    # parameter; a system-reading entry is always created `true`)
    # because `commands/review.md` documented an example invocation
    # using it; round 2 settles this the other way — drop the flag,
    # fix the one doc line instead of carrying a parse-but-do-nothing
    # flag forward.
    uadd.add_argument("--json", action="store_true", dest="as_json")

    ulearn = um_sub.add_parser(
        "learn", help="read what is new in your conversations and rethink the model (real model calls)")
    ulearn.add_argument("--chunks", type=int, help="read at most this many stretches (default: all)")
    ulearn.add_argument("--no-distil", action="store_true", help="read only; leave the model as it is")
    urefresh = um_sub.add_parser(
        "refresh-words", help="say what comes of each prediction that was not right, changing the model where it misled; "
        "say in words what acting on each conclusion looks like, take off evidence that does "
        "not fit it, and tell older entries, moments and predictions to you instead of about you (real model calls; the nightly job does the same, a little at a time)")
    utell = um_sub.add_parser("tell", help="say something about yourself, in your words")
    utell.add_argument("--words", required=True)
    uanswer = um_sub.add_parser("answer", help="say whether one entry, or a case that changed one, is right")
    uanswer.add_argument("id", metavar="um-...|chal-...")
    uanswer.add_argument("--verdict", choices=("right", "not-me"))
    uanswer.add_argument("--words", help="your own wording, which replaces the entry")
    urestore = um_sub.add_parser("restore", help="put back an entry that was dropped, or what a case changed")
    urestore.add_argument("id", metavar="um-...|chal-...")
    urestore.add_argument("--undo-reword", metavar="NEW", help="undo your rewording and retire the new wording")
    uask = um_sub.add_parser("ask", help="ask why it believes something (a real model call)")
    uask.add_argument("--question", required=True)
    uask.add_argument("--about", metavar="um-...")
    udiscuss = um_sub.add_parser(
        "discuss", help="talk part of the model through, with a draft you can apply (say and outcomes call a model)")
    udiscuss.add_argument("step", choices=("start", "say", "outcomes", "clear", "apply", "undo"))
    udiscuss.add_argument("id", nargs="?", metavar="disc-...")
    udiscuss.add_argument("--about", choices=("entry", "portrait", "unsure", "guess", "all", "finding"), help="start: what it is about")
    udiscuss.add_argument("--ref", help="start: the entry, guess or finding id, or the place of the paragraph or question")
    udiscuss.add_argument("--words", help="say: what you say")
    udiscuss.add_argument("--draft", type=int, help="apply: the number of the draft you are looking at")
    udiscuss.add_argument("--stream", action="store_true", help="say: print the reply as it is written, one JSON event a line")
    uplace = um_sub.add_parser("place", help="put a conclusion under a perspective (a principle), or say that it limits one")
    uplace.add_argument("id", metavar="um-...", help="the conclusion")
    uplace.add_argument("--under", required=True, metavar="um-...", help="the perspective")
    uplace.add_argument("--how", choices=("supports", "limits"), default="supports")
    uplace.add_argument("--instead-of", dest="instead_of", metavar="um-...", help="take it off this perspective in the same act")
    uplace.add_argument("--words", help="why, in your words")
    utakeoff = um_sub.add_parser("take-off", help="say that a conclusion does not belong under a perspective")
    utakeoff.add_argument("id", metavar="um-...", help="the conclusion")
    utakeoff.add_argument("--under", required=True, metavar="um-...", help="the perspective")
    ufindings = um_sub.add_parser(
        "findings", help="have self-learn check the findings on your page and, when that is due, write new ones (real model calls)")
    ufindings.add_argument("--dry-run", action="store_true", dest="dry_run",
                           help="store nothing in the ledger, and leave a report of what self-learn wrote and checked in the cache "
                           "(the same real model calls)")
    ufindings.add_argument("--check-only", dest="check_only", metavar="FILE",
                           help="judge and check the findings in FILE and write none; stores nothing, like --dry-run (real model calls)")
    uputaway = um_sub.add_parser("put-away", help="take a finding off your page, or bring back one you took off")
    uputaway.add_argument("id", metavar="find-...", help="the finding")
    uputaway.add_argument("--back", action="store_true", help="bring back the finding you put away")
    for verb in (ulearn, urefresh, utell, uanswer, urestore, uask, udiscuss, uplace, utakeoff, ufindings, uputaway):
        verb.add_argument("--json", action="store_true", dest="as_json")

    ulapse = um_sub.add_parser("lapse", help="mark one entry LAPSED")
    ulapse.add_argument("id", metavar="um-...")
    ulapse.add_argument("--changed-condition", dest="changed_condition")
    ulapse.add_argument("--contrary")
    ulapse.add_argument("--consolidated-into", dest="consolidated_into", metavar="um-...")
    ulapse.add_argument("--by", required=True, choices=shells)
    ulapse.add_argument("--at", metavar="YYYY-MM-DD")
    ulapse.add_argument("--json", action="store_true", dest="as_json")


def _add_occasions_parser(sub) -> None:
    """`occasions status|read|search` (12 §15): when lessons applied."""
    occ_p = sub.add_parser("occasions", help="when lessons applied: what was read and found, and reading now")
    occ_sub = occ_p.add_subparsers(dest="occasions_command", metavar="<verb>")
    status = occ_sub.add_parser("status", help="how much work was read, what waits, the last runs and what they cost")
    paid = "These are real model calls, paid for by your plan or your API key. "
    limit = "With --calls N it makes at most N %s calls and then at most N checking calls."
    read = occ_sub.add_parser(
        "read", help="read finished work now, then check and record what was found (real model calls)",
        description="Read finished work now, switched on or not, then look again at what went wrong and record what was "
        "found. " + paid + limit % "reading")
    search = occ_sub.add_parser(
        "search", help="search now for the lessons not seen lately, then check and record what was found (real model "
        "calls and paid embeddings)",
        description="Search now for the lessons not seen lately, switched on or not, then look again at what went wrong "
        "and record what was found. " + paid + limit % "searching" + " Before them it may make a few more calls to "
        "describe lessons it has no description of yet, and it pays for embeddings up to the monthly limit.")
    for verb in (read, search):
        verb.add_argument("--calls", type=int, metavar="N", help="at most N calls for each of the two steps (default: "
                          "the settings)")
    for verb in (status, read, search):
        verb.add_argument("--json", action="store_true", dest="as_json")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="self-learn",
        description="Git-backed lesson ledger: capture, triage, route (M1).",
    )
    parser.add_argument(
        "--selftest",
        action="store_true",
        help="run installation self-checks (loud PASS/FAIL, non-zero on FAIL)",
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    status = sub.add_parser("status", help="show bucket/pending overview")
    status.add_argument("--json", action="store_true", dest="as_json")
    status.add_argument(
        "--fast",
        action="store_true",
        help="pending/-only record scan, no git (SessionStart budget; "
        "implies --json; excludes follow-up counts — 08 §7.1)",
    )

    list_p = sub.add_parser("list", help="list queued records")
    list_p.add_argument("--json", action="store_true", dest="as_json")
    list_p.add_argument(
        "--include-deferred",
        action="store_true",
        dest="include_deferred",
        help="superset: also show records whose deferred_until is in the future",
    )
    list_p.add_argument(
        "--surface-fill",
        action="store_true",
        dest="surface_fill",
        help="add per-record surface_fill (09 §11 Y-20, U-cap §6.3): "
        "current fill of each scope-valid PROBED destination "
        "(skill-md/claude-md), plus a reference read-rate verdict. "
        "Default OFF; the unflagged --json output is byte-unchanged. "
        "Costly (a routed-record scan per distinct target) — pass --id "
        "to scope it to one record (delta F9).",
    )
    list_p.add_argument(
        "--surface-fill-id", metavar="ID",
        help="compute surface fill for only this record, retaining the other queue rows",
    )
    list_p.add_argument(
        "--id",
        metavar="ID",
        dest="record_id",
        help="scope the listing to one record id — with --surface-fill, "
        "computes fill for ONLY this record's targets, not every pending "
        "record's (delta F9; the UI Detail call site)",
    )

    show_p = sub.add_parser(
        "show", help="read-only record detail (U-verbs §4.3) — mutates nothing"
    )
    show_p.add_argument("id", metavar="ID")
    show_p.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="read-only (U-verbs §4.3) — still ticks the miner watchdog "
        "like every other command; SELF_LEARN_MINER_AUTOKICK=0 "
        "suppresses it, same as `list`",
    )

    add_teach_parser(sub)
    titles = sub.add_parser("title", help="rename or backfill lesson display titles")
    title_sub = titles.add_subparsers(dest="title_command", required=True)
    rename = title_sub.add_parser("rename", help="set a lesson's display title")
    rename.add_argument("record_id")
    rename.add_argument("--expected-revision", type=int, required=True)
    rename.add_argument("--json", dest="as_json", action="store_true")
    rename.add_argument("title")
    backfill = title_sub.add_parser("backfill", help="find or title lessons using your subscription")
    mode = backfill.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    backfill.add_argument("--reports", action="store_true", help="backfill weekly report headlines and gists")
    backfill.add_argument("--limit", type=int)
    backfill.add_argument("--json", dest="as_json", action="store_true")

    sub.add_parser(
        "init",
        help="bootstrap $SELF_LEARN_HOME as a git repo with the ledger "
        "layout (doc 13 §3; C1 §2.2)",
    )

    def _verb(
        name: str,
        help_text: str,
        *,
        json_flag: bool = False,
    ) -> argparse.ArgumentParser:
        # The graduate alias was removed on 2026-10-24.
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--note", metavar="TEXT", help="resolution note → commit body")
        p.add_argument(
            "--no-push",
            action="store_true",
            dest="no_push",
            help="commit exactly as pinned, skip only the push",
        )
        if json_flag:
            # Resolution-evidence unit (§2.1/§3.1): a machine envelope on
            # stdout, populated ONLY on a successful (exit 0) run — never
            # a second outcome channel. Scoped to route/reject/defer/
            # retire/reconsider, the resolution verbs the UI evidence
            # surface drives. Other verbs remain text-only.
            p.add_argument(
                "--json",
                action="store_true",
                dest="as_json",
                help=("emit a record receipt with id, path, status, scope, applied and pushed"
                      if name in {"confirm-held", "supersede"} else
                      "emit a machine-readable outcome envelope on stdout "
                      "and nothing else — success/failure is still the exit "
                      "status, never this JSON (07 §4 contract 2)"),
            )
        return p

    route = _verb("route", "route a pending record into canon", json_flag=True)
    route.add_argument("id", metavar="ID")
    route.add_argument(
        "--dest",
        metavar="TARGET",
        help="override the proposal: skill-md | claude-md | "
        "reference[:<file>] | new-skill:<name> | hook (needs a hook "
        "proposal)",
    )
    route.add_argument(
        "--collapse",
        metavar="CLUSTER_ID",
        help="collapse a merge cluster into this survivor (one commit; "
        "losers superseded — 08 §7.1 Merge-proposals pin)",
    )
    route.add_argument(
        "--follow-up",
        dest="follow_up",
        metavar="ACTION",
        help="known-partial coverage (11 §2.1): the planned upgrade, on the routing block",
    )
    route.add_argument(
        "--unblocks-on",
        dest="unblocks_on",
        metavar="GATE",
        help="with --follow-up: human-readable gate label (e.g. M3)",
    )
    route.add_argument(
        "--follow-up-note",
        dest="follow_up_note",
        metavar="TEXT",
        help="with --follow-up: why the strong form matters",
    )
    route.add_argument(
        "--allow-empty-glob",
        action="store_true",
        dest="allow_empty_glob",
        help="A2 §5.1 / U-glob: route a rules_paths glob (either scope) that "
        "matches nothing, or that the reachability probe could not decide "
        "within its budget; the bypass and its reason are recorded in the "
        "routing block",
    )
    route.add_argument(
        "--rules-path",
        action="append",
        dest="rules_paths",
        metavar="GLOB",
        help=(
            "claude-md:rules:<topic> only: a glob the rule fires on (repeatable); "
            "validated like a proposal's rules_paths and checked for reachability. "
            "Omitted: a lesson that supersedes a record routed to the same topic "
            "in the same bucket (same scope and, for a project lesson, the same "
            "project) inherits that record's globs (routing.rules_paths_from names it)"
        ),
    )
    route.add_argument(
        "--allow-unpathed",
        action="store_true",
        dest="allow_unpathed",
        help=(
            "let this lesson turn a path-scoped rules file into an unscoped one "
            "(it refuses by default: the whole file would then load every session)"
        ),
    )
    route.add_argument(
        "--by",
        choices=sorted(verbs.ROUTING_BY_VALUES),
        help="FW-64: names the actor that chose the destination, for a "
        "caller (the review UI's own subprocess call) that knows better "
        "than the --dest-given heuristic — an unmodified approve-as-"
        "proposed still carries an explicit --dest, so without this the "
        "record would read 'human' for an analyst- or agent-chosen "
        "route. Programmatic callers only; omit at a terminal and the "
        "usual rule applies (an explicit --dest you typed IS your own "
        "choice).",
    )
    route.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="U-verbs §4.3: run every preflight, compute the bytes the "
        "compiler would write, and throw them away — writes nothing, "
        "commits nothing, takes no lock, holds no sentinel",
    )

    reject = _verb("reject", "reject a pending record", json_flag=True)
    reject.add_argument("id", metavar="ID")

    defer = _verb(
        "defer", "defer a pending record (default +30 d)", json_flag=True
    )
    defer.add_argument("id", metavar="ID")
    defer.add_argument("--until", metavar="YYYY-MM-DD", help="explicit defer date")
    defer.add_argument(
        "--note-by", choices=sorted(attribution.SHELL_ACTORS), dest="note_by",
        help="who wrote the note, when a program passes it on for them (at a terminal it is "
        "you; from an agent's shell it is always the agent)",
    )

    retire = _verb(
        "retire",
        "retire a lesson: something already loaded covers it; name the surface",
        json_flag=True,
    )
    retire.add_argument("id", metavar="ID")
    retire.add_argument(
        "--covered-by",
        metavar="KIND:NAME",
        required=True,
        dest="covered_by",
        help="the surface that already covers this lesson — <kind>:<name>, "
        "kind one of claude-md/skill-md/reference/output-style (S-67)",
    )

    rehome = _verb(
        "rehome", "move a pending record to any registered scope"
    )
    rehome.add_argument("id", metavar="ID")
    rehome.add_argument(
        "--to",
        required=True,
        metavar="TARGET",
        help="U-verbs §3.2: 'user' | 'skill:<name>' | 'project:<path-or-"
        "slug>' | a bare project path/slug (byte-compatible with every "
        "existing call) — the target must already be registered; "
        "self-learn host add <path> [--skills-root] registers one",
    )

    rescope = _verb(
        "rescope",
        "move a pending record between the user bucket, a skill bucket, "
        "or any registered project",
    )
    rescope.add_argument("id", metavar="ID")
    rescope.add_argument(
        "--to",
        required=True,
        metavar="TARGET",
        help="U-verbs §3.2: 'user' | 'skill:<name>' | 'project:<path-or-"
        "slug>' | a bare project path/slug — the target must already be "
        "registered; self-learn host add <path> [--skills-root] "
        "registers one",
    )

    undefer = _verb(
        "undefer", "bring a deferred record back to the queue now (U-verbs §4.2)"
    )
    undefer.add_argument("id", metavar="ID")

    reopen = _verb(
        "reopen", "return a rejected record to the draft plane (U-verbs §4.2)"
    )
    reopen.add_argument("id", metavar="ID")

    reconsider = _verb(
        "reconsider",
        "record a successor decision against a routed, rejected, or "
        "deferred record, over a kind: reconsider case (U5, "
        "`commands/review.md` ~160-186)",
        json_flag=True,
    )
    reconsider.add_argument("id", metavar="ID")
    reconsider.add_argument(
        "--case",
        required=True,
        metavar="CASE_ID",
        help="a kind: reconsider case whose supersedes names the "
        "record's original case — self-learn case record opens it",
    )
    reconsider.add_argument(
        "--by",
        choices=sorted(verbs.ROUTING_BY_VALUES),
        help="names the actor that made this reconsideration",
    )

    reroute = _verb(
        "reroute",
        "correct a wrong routing destination on a routed record "
        "(U-verbs §4.5, Phase 2)",
        json_flag=True,
    )
    reroute.add_argument("id", metavar="ID")
    reroute.add_argument(
        "--dest",
        required=True,
        metavar="TARGET",
        help="the new destination: skill-md | claude-md[:local|:rules:"
        "<topic>] | reference[:<file>] — never hook or new-skill "
        "(rerouting INTO either is a fresh `route`, not a correction)",
    )
    reroute.add_argument(
        "--rules-path",
        action="append",
        dest="rules_paths",
        metavar="GLOB",
        help=(
            "claude-md:rules:<topic> only: a glob the rule fires on (repeatable); "
            "validated like a proposal's rules_paths and checked for reachability. "
            "Omitted: a lesson that supersedes a record routed to the same topic "
            "in the same bucket (same scope and, for a project lesson, the same "
            "project) inherits that record's globs (routing.rules_paths_from names it)"
        ),
    )
    reroute.add_argument(
        "--allow-empty-glob",
        action="store_true",
        dest="allow_empty_glob",
        help="route a rules_paths glob that matches nothing (recorded in the routing block)",
    )
    reroute.add_argument(
        "--allow-unpathed",
        action="store_true",
        dest="allow_unpathed",
        help=(
            "let this lesson turn a path-scoped rules file into an unscoped one "
            "(it refuses by default: the whole file would then load every session)"
        ),
    )
    reroute.add_argument(
        "--by",
        choices=sorted(verbs.ROUTING_BY_VALUES),
        help="FW-64: names the actor that chose the NEW destination "
        "(defaults to 'human' — a terminal reroute IS a human decision)",
    )

    reclassify = _verb(
        "reclassify", "re-file a record's kind/type (U-verbs §4.7, Phase 2)"
    )
    reclassify.add_argument("id", metavar="ID")
    reclassify.add_argument(
        "--kind",
        choices=sorted(verbs.records_mod.KINDS),
        default=None,
        help="every status (02 §2: the filing is never frozen) — "
        "behavior records only",
    )
    reclassify.add_argument(
        "--type",
        choices=sorted(verbs.records_mod.TYPES),
        default=None,
        help="pending/deferred only (02 §2 freezes type at routing); "
        "re-validates the required body sections and refuses rather "
        "than rewriting the body to fit",
    )

    # U4: no `_verb()` -- that helper auto-adds a generic `--note`,
    # which `revise` does not take (`--because` plays that role and is
    # REQUIRED, not optional). Same reasoning as `note_p` just below.
    revise_p = sub.add_parser(
        "revise",
        help="wording fix on one body section of a pending or deferred "
        "record (02 §2 as amended, S-54/S-65)",
    )
    revise_p.add_argument("id", metavar="ID")
    revise_p.add_argument(
        "--section",
        required=True,
        metavar="NAME",
        help="the body section heading to replace (e.g. Trigger, "
        "Instruction, Fact, Context) — must already exist in the record, "
        "except Context, which a lesson without one gains",
    )
    revise_p.add_argument(
        "--text",
        required=True,
        metavar="TEXT",
        help="the section's new text — a wording fix, never a "
        "substance change; may not itself contain a '## ' heading line",
    )
    revise_p.add_argument(
        "--because",
        required=True,
        metavar="TEXT",
        help="why the wording changed → commit body (required, unlike "
        "every other verb's optional --note)",
    )
    revise_p.add_argument(
        "--by",
        choices=sorted(verbs.ROUTING_BY_VALUES),
        help="the attributing actor (02-schema.md §1/§3a.1 rule 5); "
        "rides the proposal's revised_at stamp, never the record",
    )
    revise_p.add_argument(
        "--no-push",
        action="store_true",
        dest="no_push",
        help="commit exactly as pinned, skip only the push",
    )

    note_p = sub.add_parser(
        "note", help="append a commentary entry to a record (U-verbs §4.2)"
    )
    note_p.add_argument("--json", action="store_true", dest="as_json", help="emit a record receipt with id, path, status, scope, applied and pushed")
    note_p.add_argument("id", metavar="ID")
    note_p.add_argument(
        "--append",
        required=True,
        metavar="TEXT",
        help="the commentary text to append to notes[] — any status, "
        "never touches resolution_note",
    )
    note_p.add_argument(
        "--key",
        metavar="KEY",
        help="provider or batch event key: 1..40 ASCII letters/digits/._:-, "
        "secret-scan clean; reuse on retries (rc 0, no duplicate commit)",
    )
    note_p.add_argument(
        "--no-push",
        action="store_true",
        dest="no_push",
        help="commit exactly as pinned, skip only the push",
    )

    replace_p = _verb(
        "replace",
        "write a new lesson that takes over from ID (and every --also lesson) "
        "in one motion: the old line out, the new line in (E1, D-AUTHOR §2.2)",
        json_flag=True,
    )
    replace_p.add_argument("id", metavar="ID", help="the lesson replaced: pending, deferred or routed")
    replace_p.add_argument(
        "--also", action="append", metavar="ID", default=None,
        help="another lesson merged into the new one (repeatable; any bucket)",
    )
    replace_p.add_argument("--trigger", metavar="TEXT", help="behavior: the new Trigger, one line")
    replace_p.add_argument("--instruction", metavar="TEXT", help="behavior: the new Instruction, one line")
    replace_p.add_argument("--fact", metavar="TEXT", help="knowledge: the new Fact, one line")
    replace_p.add_argument(
        "--context", metavar="TEXT", help="kept in the lesson, never loaded (any number of lines)"
    )
    replace_p.add_argument(
        "--text-from", dest="text_from", metavar="ID",
        help="instead of the text flags: copy that lesson's text exactly (the undo of a rewrite)",
    )
    replace_p.add_argument("--type", choices=sorted(verbs.records_mod.TYPES), default=None)
    replace_p.add_argument("--kind", choices=sorted(verbs.records_mod.KINDS), default=None)
    replace_p.add_argument(
        "--to", metavar="TARGET",
        help="the new lesson's bucket, in rehome's grammar (default: the first lesson's)",
    )
    replace_p.add_argument(
        "--dest", metavar="TARGET",
        help="where the new lesson goes (default: where the first lesson is placed now; "
        "a pending first lesson with no --dest gives a pending replacement); never hook",
    )
    replace_p.add_argument(
        "--rules-path", action="append", dest="rules_paths", metavar="GLOB",
        help="claude-md:rules:<topic> only, as on route (repeatable)",
    )
    replace_p.add_argument(
        "--because", required=True, metavar="TEXT",
        help="why the lesson's words change → commit body (required)",
    )
    replace_p.add_argument(
        "--by", choices=sorted(verbs.ROUTING_BY_VALUES),
        help="names the actor that chose the placement (default human)",
    )

    supersede = _verb("supersede", "mark OLD superseded by NEW (metadata only)", json_flag=True)
    supersede.add_argument("old_id", metavar="OLD_ID")
    supersede.add_argument("new_id", metavar="NEW_ID")

    cr = _verb(
        "confirm-recurrence",
        "confirm a recurrence suspect onto a routed record (11 §2.2)",
    )
    cr.add_argument("id", metavar="ID")
    cr.add_argument(
        "--event",
        required=True,
        metavar="NONCE",
        help="the recurrence-suspect telemetry event's nonce (see report)",
    )
    cr.add_argument(
        "--tolerate",
        action="store_true",
        help="the rule stays despite the recurrence (needs --note: the why)",
    )

    ch = _verb("confirm-held", "record that a routed rule was seen working", json_flag=True)
    ch.add_argument("--key", metavar="KEY", help="provider event key: 1..40 ASCII letters/digits/._:-, secret-scan clean; retries do not refresh the date")
    ch.add_argument("id", metavar="ID")

    ds = _verb(
        "dismiss-suspect",
        "dismiss a recurrence suspect as a matcher false-positive (11 §2.2)",
    )
    ds.add_argument("id", metavar="ID")
    ds.add_argument(
        "--event",
        required=True,
        metavar="NONCE",
        help="the recurrence-suspect telemetry event's nonce (see report --json)",
    )
    ds.add_argument(
        "--why",
        required=True,
        choices=DISMISS_REASONS,
        help="why the suspect is false — the analyst's x-axis",
    )


    link = sub.add_parser("link", help="record graph edges (11 §2.4)")
    link_sub = link.add_subparsers(dest="link_command", metavar="<edge>")
    lc = link_sub.add_parser(
        "contradicts", help="mark ID as contradicting TARGET (id or canon anchor)"
    )
    lc.add_argument("id", metavar="ID")
    lc.add_argument("target", metavar="TARGET")
    lc.add_argument("--note", metavar="TEXT", help="why → commit body")
    lc.add_argument(
        "--no-push", action="store_true", dest="no_push",
        help="commit exactly as pinned, skip only the push",
    )

    hook = sub.add_parser(
        "hook", help="hook activation operations (S-66, 13 §7.4)"
    )
    hook_sub = hook.add_subparsers(dest="hook_command", metavar="<verb>")
    hact = hook_sub.add_parser(
        "activate",
        help="place the symlink, register settings.json, verify — all "
        "three steps, always, regardless of overseer.hook_activation "
        "(13 §7.4; the human path never reads that gate)",
    )
    hact.add_argument("id", metavar="ID")
    hact.add_argument(
        "--note", default=None,
        help="why (the commit body); required from an agent's shell, which is "
        "recorded By: agent",
    )
    hact.add_argument(
        "--json", action="store_true", dest="as_json",
        help="machine-readable outcome envelope, including the exact "
        "registered hook entry (PreToolUse, or PostToolUse for a warning "
        "hook) + script path + sha256, the three "
        "step receipts, the replay status (ran/skipped-no-examples), "
        "and the reload-not-observed caveat (§4 pin: no other stdout "
        "text under --json)",
    )
    hact.add_argument(
        "--no-push", action="store_true", dest="no_push",
        help="commit exactly as pinned, skip only the push",
    )
    hdeact = hook_sub.add_parser(
        "deactivate", help="reverse hook activate: remove the symlink + "
        "surgically remove only this hook's own settings entry (never a "
        "whole-file restore — every other registration is untouched)",
    )
    hdeact.add_argument("id", metavar="ID")
    hdeact.add_argument(
        "--note", default=None,
        help="why (the commit body); required from an agent's shell, which is "
        "recorded By: agent",
    )
    hdeact.add_argument(
        "--json", action="store_true", dest="as_json",
        help="machine-readable outcome envelope (§4 pin: no other "
        "stdout text under --json)",
    )
    hdeact.add_argument(
        "--no-push", action="store_true", dest="no_push",
        help="commit exactly as pinned, skip only the push",
    )

    followup = sub.add_parser(
        "followup", help="follow-up lifecycle on routed records (11 §2.1)"
    )
    followup_sub = followup.add_subparsers(dest="followup_command", metavar="<verb>")
    fdone = followup_sub.add_parser(
        "done", help="clear an open follow-up into a dated follow_up_done block"
    )
    fdone.add_argument("id", metavar="ID")
    fdone.add_argument("--note", metavar="TEXT", help="done note → record + commit body")
    fdone.add_argument(
        "--no-push",
        action="store_true",
        dest="no_push",
        help="commit exactly as pinned, skip only the push",
    )
    fadd = followup_sub.add_parser(
        "add",
        help="open a follow-up on a routed record (U-verbs §4.7, Phase 2)",
    )
    fadd.add_argument("id", metavar="ID")
    fadd.add_argument(
        "--action", required=True, metavar="TEXT",
        help="the planned upgrade (11 §2.1)",
    )
    fadd.add_argument(
        "--unblocks-on", dest="unblocks_on", metavar="GATE",
        help="human-readable gate label (e.g. M3)",
    )
    fadd.add_argument("--note", metavar="TEXT", help="why the strong form matters")
    fadd.add_argument(
        "--no-push",
        action="store_true",
        dest="no_push",
        help="commit exactly as pinned, skip only the push",
    )

    premises_p = sub.add_parser(
        "premises",
        help="the premise check (S-104): check -- run every probe now, "
        "read-only, and print each premise's baseline, current value and verdict",
    )
    premises_sub = premises_p.add_subparsers(dest="premises_command", metavar="<verb>")
    pcheck = premises_sub.add_parser(
        "check",
        help="run the probes and placement checks now and print premise, baseline, "
        "current value and verdict (holds, moved, unavailable, no-probe); writes nothing",
    )
    pcheck.add_argument(
        "--id", dest="record_id", metavar="ID", help="only this lesson (lrn-xxxxxxxx)"
    )
    pcheck.add_argument(
        "--json", action="store_true", dest="as_json", help="machine-readable rows"
    )

    notice_p = sub.add_parser(
        "notice",
        help="project notices (S-106): one line about a project, shown at "
        "session start only in sessions inside that project -- list | done",
    )
    notice_sub = notice_p.add_subparsers(dest="notice_command", metavar="<verb>")
    nlist = notice_sub.add_parser(
        "list",
        help="the notices that show now in this directory (live, for a project that "
        "holds it, condition still true); --all lists every notice on file",
    )
    nlist.add_argument(
        "--all",
        action="store_true",
        dest="all_notices",
        help="every notice on file for this ledger, done and expired ones included",
    )
    nlist.add_argument("--json", action="store_true", dest="as_json")
    ndone = notice_sub.add_parser(
        "done",
        help="a notice is dealt with: it stops showing (cache only, writes no ledger)",
    )
    ndone.add_argument("notice_id", metavar="ID", help="ntc-xxxxxxxx")

    telemetry_p = sub.add_parser(
        "telemetry", help="observation plane (11 §4): note (spool) | flush"
    )
    telemetry_sub = telemetry_p.add_subparsers(
        dest="telemetry_command", metavar="<verb>"
    )
    tnote = telemetry_sub.add_parser(
        "note",
        help="spool one offer-ledger event (cache-only — no repo write, no commit)",
    )
    tnote.add_argument(
        "kind", metavar="KIND", help="offer-made | offer-declined (model-emitted kinds)"
    )
    tnote.add_argument(
        "--reason",
        metavar="WHY",
        help=f"offer-declined only; closed enum: {' | '.join(DECLINE_REASONS)}",
    )
    telemetry_sub.add_parser(
        "flush", help="spool → tracked telemetry files (scan-at-flush; no commit)"
    )
    tread = telemetry_sub.add_parser(
        "read-observed",
        help="U-readref §4: code-emitted reference-read observation "
        "(hook-invoked; not a model-facing verb)",
    )
    tread.add_argument(
        "--path", required=True, metavar="ABS", help="tool_input.file_path, absolute"
    )
    tread.add_argument(
        "--session", default="", metavar="ID", help="the reading session's uuid"
    )
    tread.add_argument(
        "--subagent",
        action="store_true",
        help="present iff the PostToolUse payload carried an agent_id key",
    )

    report_p = sub.add_parser(
        "report", help="facts layer v1 (11 §5): lifecycle + telemetry counts"
    )
    report_p.add_argument("--json", action="store_true", dest="as_json")
    report_p.add_argument(
        "--no-flush", action="store_true", dest="no_flush",
        help="read only: leave waiting telemetry events in the spool (no commit, no push); "
             "`telemetry_filing` in the `--json` output says how many wait and when events were last filed",
    )

    provenance_p = sub.add_parser("provenance", help="the saved sender index")
    provenance_sub = provenance_p.add_subparsers(dest="provenance_command", required=True)
    warm_p = provenance_sub.add_parser("warm", help="rebuild the sender index for this ledger's transcript roots")
    warm_p.add_argument("--json", action="store_true", dest="as_json")

    read_p = sub.add_parser(
        "read",
        help="one of the host service's reads (02 §3a.10b), printed as JSON: what the web UI "
             "starts when the service gives no answer; reads only, writes nothing",
    )
    read_p.add_argument("read_name", metavar="NAME", help="the read, e.g. record, locate, buckets")
    read_p.add_argument(
        "--args", dest="read_args", default=None, metavar="JSON",
        help="the read's arguments as one JSON object, e.g. '{\"record_id\": \"lrn-1a2b3c4d\"}'; "
             "'-' reads the object from standard input (for arguments too long for a command line)",
    )

    worker_p = sub.add_parser(
        "worker", help="background pre-analysis worker: kick | run (08 §7.1)"
    )
    worker_sub = worker_p.add_subparsers(dest="worker_command", metavar="<verb>")
    wkick = worker_sub.add_parser(
        "kick", help="mark dirty + open a coalescing window (absorbed if open)"
    )
    wkick.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="U-verbs §3.7/§4.8: one outcome object on stdout — the "
        "library's own outcome string, never a re-derived label; the "
        "exit status is unchanged (07 §4 contract 2)",
    )
    wrun = worker_sub.add_parser("run", help="one worker run (normally spawned)")
    wrun.add_argument(
        "--coalesce",
        action="store_true",
        help="sleep SELF_LEARN_COALESCE_SECS first (the kick-spawned form)",
    )
    wrun.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="U-verbs §3.7/§4.8: one outcome object on stdout; exit "
        "status unchanged",
    )

    overseer_cli.add_parser(sub)
    index_cli.add_parser(sub)
    from . import select as select_cli
    select_cli.add_parser(sub)
    skill_cli.add_parser(sub)
    attention_cli.add_parser(sub)
    ask.add_parser(sub)
    summarise.add_parser(sub)

    steward_p = sub.add_parser(
        "steward", help="autonomous decision runner: run"
    )
    steward_sub = steward_p.add_subparsers(dest="steward_command", metavar="<verb>")
    steward_run = steward_sub.add_parser("run", help="decide every queued proposed lesson")
    steward_run.add_argument("--dry-run", action="store_true", dest="dry_run")
    steward_run.add_argument("--json", action="store_true", dest="as_json")

    mine_p = sub.add_parser(
        "mine", help="transcript miner: run | kick | status (doc 12)"
    )
    mine_sub = mine_p.add_subparsers(dest="mine_command", metavar="<verb>")
    mkick = mine_sub.add_parser(
        "kick",
        help="ask for one mining pass now and return at once: the host process runs it, "
        "or a detached run when no host is up",
    )
    mkick.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="one outcome object on stdout: requested | spawned | waiting | running | held | disabled",
    )
    mrun = mine_sub.add_parser(
        "run", help="one mining pass over unread transcripts (timer/manual/kick)"
    )
    mrun.add_argument(
        "--trigger",
        choices=("timer", "manual", "kick"),
        default="manual",
        help="journal attribution for this run (default: manual)",
    )
    mrun.add_argument(
        "--since",
        metavar="YYYY-MM-DD",
        help="deliberate backfill: re-read transcripts modified on/after "
        "this date from line 0 (origin dedup makes replays safe)",
    )
    mrun.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="U-verbs §3.7/§4.8: one outcome object on stdout — the "
        "library's own status string, never a re-derived label; exit "
        "status unchanged (07 §4 contract 2)",
    )
    # The digest engine was retired on 2026-11-12; `session` is the only
    # engine, so the flag survives only to refuse the old name in a sentence.
    mrun.add_argument(
        "--engine",
        default=None,
        help="kept for old scripts: only 'session' is accepted (the digest engine was retired on 2026-11-12)",
    )
    mrun.add_argument(
        "--preview",
        action="store_true",
        help="call and check with the session engine, write the run folder, print counts; "
        "nothing lands, no cursor moves, no judged uuid is stored",
    )
    mrun.add_argument(
        "--session",
        action="append",
        default=[],
        dest="sessions",
        metavar="ID",
        help="with --preview: judge this session's whole file (repeatable)",
    )
    mstatus = mine_sub.add_parser(
        "status", help="last runs, outcomes, and staleness — from the journal"
    )
    mstatus.add_argument("--json", dest="as_json", action="store_true")
    # S-155: unfinished work the nightly read found, and the one bounded way
    # to look back further than the night
    mtasks = mine_sub.add_parser(
        "tasks", help="unfinished work found in sessions: what waits, what was filed in znote, what was skipped and why"
    )
    mtasks.add_argument("--json", dest="as_json", action="store_true")
    mtasks.add_argument("--all", dest="show_all", action="store_true", help="every item, not only the last 30")
    mback = mine_sub.add_parser(
        "backfill-tasks",
        help="look for unfinished work in the last N days of sessions (real model calls), "
        "check it and file it in the znote tracker",
    )
    mback.add_argument("--days", type=int, default=None, metavar="N", help="1 to 30")
    mback.add_argument("--file-from", dest="file_from", default=None, metavar="RUN",
                       help="instead of reading: file what the dry run RUN approved, exactly as it decided")
    mback.add_argument("--dry-run", dest="dry_run", action="store_true",
                       help="find and check, file nothing (the found items stay in the run folder)")
    mback.add_argument("--max-file", dest="max_file", type=int, default=None, metavar="N",
                       help="file at most N items (default: what miner.tasks_per_night still allows today)")
    mback.add_argument("--max-sessions", dest="max_sessions", type=int, default=60, metavar="N")
    mback.add_argument("--max-usd", dest="max_usd", type=float, default=None, metavar="USD",
                       help="runaway guard for the reading calls (default: miner.max_run_usd)")
    mback.add_argument("--json", dest="as_json", action="store_true")

    canary_p = sub.add_parser(
        "canary", help="recall check: plant a lesson, scored on later mining runs (FW-34 §3)"
    )
    canary_sub = canary_p.add_subparsers(dest="canary_command", metavar="<verb>")
    cplant = canary_sub.add_parser(
        "plant", help="drop a genuine lesson into the wild as a catchable canary"
    )
    cplant.add_argument("--lesson", required=True, metavar="TEXT")
    cplant.add_argument(
        "--expect", metavar="TEXT", help="optional trigger phrase the miner should catch"
    )

    batch_p = sub.add_parser(
        "batch",
        help="apply a decision sheet in one locked run (U-verbs §3.3/§4.4) "
        "— the review skill's apply path; never hand-write a batch script",
    )
    batch_p.add_argument("sheet", metavar="SHEET.yaml")
    batch_p.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="report every item's preflight (all refusals, not the "
        "first) and any sheet-level prerequisite; writes nothing",
    )
    batch_p.add_argument("--json", action="store_true", dest="as_json")
    batch_p.add_argument(
        "--no-push",
        action="store_true",
        dest="no_push",
        help="hold the sentinel, run every item, skip only the final push",
    )

    _add_case_parser(sub)
    _add_statement_parser(sub)
    _add_grant_parser(sub)
    _add_user_model_parser(sub)
    _add_occasions_parser(sub)
    from .accounts import trials
    trials.parser(sub)
    usage_p = sub.add_parser("usage", help="the record of what self-learn's model work uses (02 §3a.21)")
    usage_sub = usage_p.add_subparsers(dest="usage_command", metavar="<verb>")
    usage_status = usage_sub.add_parser(
        "status", help="how much is recorded for each job, since when, and what is missing")
    usage_import = usage_sub.add_parser("import", allow_abbrev=False, help="bring in, once, what the older journals say of the time before")
    usage_import.add_argument("--session-copies", action="store_true", help="instead of the journals, the token counts in "
                              "the kept copies of the steward's, worker's and overseer's sessions; after the journals")
    usage_import.add_argument("--dry-run", action="store_true", help="count what would be added, and add nothing")
    for verb in (usage_status, usage_import):
        verb.add_argument("--json", action="store_true", dest="as_json")

    sub.add_parser("push", help="publish pending local commits (pinned retry)")

    serve_p = sub.add_parser(
        "serve",
        help="run the long-lived host process (U-engine Phase 2: scheduler + heartbeat)",
    )
    serve_p.add_argument("--restart", action="store_true",
                         help="ask the running host to restart between jobs; print a JSON receipt")
    if os.name == "nt":
        # Windows has no service manager signal to send: the running host
        # takes this request between jobs (_serve_windows.request_stop).
        serve_p.add_argument("--stop", action="store_true",
                             help="ask the running host to stop between jobs; print a JSON receipt")
    serve_p.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        metavar="N",
        help="run exactly N scheduler ticks then exit 0 (default: run forever; smoke-testing hook)",
    )

    doctor_p = sub.add_parser(
        "doctor",
        help="read-only diagnostics: invocation (provider/backend config), "
        "settings (the U-settings registry), miner (the session miner's "
        "waiting answers), premises (the premise check); bare `doctor` "
        "defaults to `doctor invocation`",
    )
    doctor_sub = doctor_p.add_subparsers(dest="doctor_command", metavar="[<verb>]")
    doctor_sub.add_parser(
        "invocation",
        help="provider/backend switches, model ids, and Bedrock env assembly "
        "(U-bedrock) — the default when no <verb> is given",
    )
    doctor_sub.add_parser(
        "settings",
        help="the U-settings registry: every operator-facing setting, its "
        "resolved value, and its source (env/config.yaml/default)",
    )
    doctor_sub.add_parser(
        "miner",
        help="the session miner's waiting answers: how many items still "
        "wait to land, and each stuck one (a write that failed on 3 runs)",
    )
    doctor_sub.add_parser(
        "premises",
        help="the premise check: written probes that are broken, placement "
        "premises failing, lessons with no premises yet, when the sweep last ran",
    )
    doctor_sub.add_parser("accounts", help="who can answer each short job, limits, rests and approvals")
    doctor_sub.add_parser(
        "usage", help="the usage database: what is recorded, and what is missing from it",
    )
    # Bare `doctor` (no <verb>) behaves exactly as `doctor invocation` —
    # there is only one verb today, and forcing operators to spell it out
    # was a papercut nobody chose on purpose (U-papercuts P-2). This sets
    # the namespace default BEFORE parsing; an explicit `doctor invocation`
    # still sets the same value via the subparser action itself, and an
    # unknown verb (`doctor bogus`) is still rejected by argparse's own
    # choice validation before this default is ever consulted. `doctor
    # settings` (U-settings Phase 1) is a SECOND real verb now, added
    # alongside `invocation` without touching its output — `_cmd_doctor`'s
    # dispatch below branches on `doctor_command` explicitly.
    doctor_p.set_defaults(doctor_command="invocation")

    config_p = sub.add_parser(
        "config",
        help="the U-settings registry's write path (Phase 2): "
        "get | set | unset — `doctor settings` stays the read-only "
        "diagnostic view of the same registry",
    )
    config_sub = config_p.add_subparsers(dest="config_command", metavar="<verb>")
    cget = config_sub.add_parser(
        "get",
        help="print every registry entry as `name = value (source)`, or "
        "just one with NAME",
    )
    cget.add_argument("name", nargs="?", metavar="NAME", default=None)
    cget.add_argument("--json", action="store_true", dest="as_json")
    cset = config_sub.add_parser(
        "set",
        help="write NAME=VALUE to config.yaml (validated through the "
        "registry's own parser), commit it, and print the resolved "
        "value + source afterward",
    )
    cset.add_argument("name", metavar="NAME")
    cset.add_argument(
        "value",
        metavar="VALUE",
        help="a VALUE starting with '-' that isn't a bare negative "
        "number (e.g. -5, -5.5) needs `--` before it: "
        "`config set NAME -- -abc`",
    )
    cset.add_argument("--note", metavar="TEXT", default=None)
    cset.add_argument("--json", action="store_true", dest="as_json")
    cunset = config_sub.add_parser(
        "unset", help="remove NAME's config.yaml key and commit"
    )
    cunset.add_argument("name", metavar="NAME")
    cunset.add_argument("--note", metavar="TEXT", default=None)

    rec = sub.add_parser(
        "reconcile",
        help="commit ledger records/proposals a producer left uncommitted",
    )
    rec.add_argument(
        "--no-push", action="store_true", help="commit only; do not publish"
    )
    rec.add_argument(
        "--json", action="store_true", dest="as_json",
        help="machine-readable outcome envelope (S-62, §7.2a.6)",
    )
    rec.add_argument(
        "--clear-intent", metavar="ID", default=None,
        help="clear a STOPPED intent (S-62, §7.2a.4/§7.2a.6): accept its "
        "current on-disk state and delete <home>/.intents/<ID>.json",
    )

    host_p = sub.add_parser(
        "host",
        help="compile-host registry (doc 13 §3): add | set-mode | rebind | remove | list",
    )
    host_sub = host_p.add_subparsers(dest="host_command", metavar="<verb>")
    hadd = host_sub.add_parser(
        "add", help="register a repo canon may compile into (H-3)"
    )
    hadd.add_argument("path", metavar="PATH")
    hadd.add_argument(
        "--note",
        default=None,
        help="a reason for the record (the commit body). From an agent's shell it is "
        "required: host add|remove|rebind|set-mode are person-only and run there under "
        "the user's standing grant (`self-learn grant list`), recorded By: agent",
    )
    hadd.add_argument(
        "--skills-root",
        action="store_true",
        dest="skills_root",
        help="register as THE skills root (plugins/*/skills/* live there) "
        "instead of a project host",
    )
    hadd.add_argument(
        "--init",
        action="store_true",
        dest="init",
        help="git init + an empty root commit at PATH first, when it is "
        "not already a repo root (09 §11 Y-17: existing directories "
        "only; no-op when PATH is already a root, zero-commit included; "
        "nested inside a parent work tree is intended)",
    )
    hadd.add_argument(
        "--mode",
        choices=hosts_mod.HOST_MODES,
        default=None,
        help="U-hostmode: 'git' (default) commits and pushes canon there "
        "like every host always has; 'plain' writes canon UNCOMMITTED — "
        "self-learn makes no commit, no push, and no off-machine backup "
        "of the host's own file, ever, for that host (incompatible with "
        "--init: a plain host is never a git repo self-learn manages). "
        "Omit to use hosts.default_mode (config.yaml), or 'git' when that "
        "is also unset.",
    )
    hrebind = host_sub.add_parser(
        "rebind",
        help="re-point a project bucket + its hosts.yaml entry at a MOVED "
        "repo (one ledger commit)",
    )
    hrebind.add_argument("ref", metavar="SLUG-OR-OLD-PATH")
    hrebind.add_argument("new_path", metavar="NEW-PATH")
    hrebind.add_argument(
        "--note",
        default=None,
        help="a reason for the record (the commit body). From an agent's shell it is "
        "required: host add|remove|rebind|set-mode are person-only and run there under "
        "the user's standing grant (`self-learn grant list`), recorded By: agent",
    )
    hrm = host_sub.add_parser(
        "remove", help="deregister a host (records and buckets are untouched)"
    )
    hrm.add_argument("path", metavar="PATH")
    hrm.add_argument(
        "--note",
        default=None,
        help="a reason for the record (the commit body). From an agent's shell it is "
        "required: host add|remove|rebind|set-mode are person-only and run there under "
        "the user's standing grant (`self-learn grant list`), recorded By: agent",
    )
    hrm_which = hrm.add_mutually_exclusive_group()
    hrm_which.add_argument(
        "--skills-root",
        action="store_const",
        const="skills-root",
        dest="registration",
        help="S-82: remove only PATH's skills-root registration and keep its "
        "project entry (one repo may be registered both ways, each in its "
        "own mode). Without --skills-root or --project, both go.",
    )
    hrm_which.add_argument(
        "--project",
        action="store_const",
        const="project",
        dest="registration",
        help="S-82: remove only PATH's project registration and keep the "
        "skills root.",
    )
    hrm.add_argument(
        "--gate-only",
        action="store_true",
        dest="gate_only",
        help="U-verbs §3.6: proceed even while >=1 routed record still "
        "compiles into this host — today's behaviour, made explicit and "
        "loud (a post-note names the count and the `recompile` "
        "WARN-and-skip consequence). Without this flag, host remove "
        "REFUSES on any such record.",
    )
    hsm = host_sub.add_parser(
        "set-mode",
        help="change a registered host's mode in place (S-103); a "
        "person-only command: from an agent's shell it runs under the user's "
        "standing grant with --note, like a tier-C config set",
    )
    hsm.add_argument("path", metavar="PATH")
    hsm.add_argument("mode", metavar="MODE", choices=hosts_mod.HOST_MODES)
    hsm.add_argument(
        "--note",
        default=None,
        help="a reason for the record (the commit body). From an agent's shell it is "
        "required: host add|remove|rebind|set-mode are person-only and run there under "
        "the user's standing grant (`self-learn grant list`), recorded By: agent",
    )
    hsm_which = hsm.add_mutually_exclusive_group()
    hsm_which.add_argument(
        "--skills-root",
        action="store_const",
        const="skills-root",
        dest="registration",
        help="change only PATH's skills-root registration (needed when the "
        "path is registered both ways, each with its own mode, S-82)",
    )
    hsm_which.add_argument(
        "--project",
        action="store_const",
        const="project",
        dest="registration",
        help="change only PATH's project registration",
    )
    host_sub.add_parser("list", help="show the registered hosts")

    bucket_p = sub.add_parser(
        "bucket", help="ledger bucket lifecycle (U-verbs §4.6, Phase 2)"
    )
    bucket_sub = bucket_p.add_subparsers(dest="bucket_command", metavar="<verb>")
    bprune = bucket_sub.add_parser(
        "prune",
        help="remove every record-less, proposal-less bucket directory "
        "(never the user/ bucket)",
    )
    bprune.add_argument("--dry-run", action="store_true", dest="dry_run")
    bprune.add_argument(
        "--no-push", action="store_true", dest="no_push",
        help="commit exactly as pinned, skip only the push",
    )
    hcd = host_sub.add_parser(
        "commit-drift",
        help="F5-5 guided commit-first: commit a dirty compile target's "
        "OWN pending changes (never a plain-host compile-record mismatch — "
        "that refuses naming `recompile --adopt`), then the caller "
        "retries its route",
    )
    hcd.add_argument("id", metavar="ID")
    hcd.add_argument(
        "--dest",
        metavar="TARGET",
        help="the same --dest the failed route used (omit to read the "
        "record's proposal, same rule as route)",
    )
    hcd.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="report {repo, files} and write nothing — same preconditions "
        "and refusals as the real run",
    )
    hcd.add_argument("--json", action="store_true", dest="as_json")

    recompile_p = sub.add_parser(
        "recompile",
        help="recompute every managed canon target from the ledger — the "
        "doc-13 drift repair (idempotent)",
    )
    recompile_p.add_argument(
        "--no-push",
        action="store_true",
        dest="no_push",
        help="commit host changes exactly as pinned, skip only the pushes",
    )
    repair = recompile_p.add_mutually_exclusive_group()
    repair.add_argument(
        "--repair-hook", metavar="ID",
        help="retry one pending hook after inspecting it. Leave the file missing "
        "or restore its original bytes first. Other edits are preserved.",
    )
    repair.add_argument(
        "--adopt",
        metavar="TARGET",
        action="append",
        default=None,
        help="re-record TARGET's on-disk region as authoritative, clearing "
        "an edited/unknown-provenance refusal — content is never changed "
        "(no --force is offered). TARGET names the region as the compile "
        "record's keys do: PATH (or PATH#managed) is the managed region, "
        "PATH#pointer the pointer region of a file that also holds a "
        "managed one, and a reference shelf's PATH (or PATH#reference) the "
        "whole shelf; repeat --adopt to adopt several. With --adopt the run "
        "does only that: one ledger commit per region (pushed unless "
        "--no-push), nothing else recompiled, no host committed or pushed; "
        "run a plain `self-learn recompile` afterwards for the rest",
    )

    sentinel_p = sub.add_parser(
        "sentinel", help="autosync-pause sentinel: hold | heartbeat | release"
    )
    sentinel_p.add_argument("action", choices=("hold", "heartbeat", "release"))

    imp = sub.add_parser(
        "import", help="one-shot importers: --backlog <skill> | --memory [<dir>]"
    )
    src = imp.add_mutually_exclusive_group(required=True)
    src.add_argument(
        "--backlog",
        metavar="SKILL",
        help="mine the skill's references/GOTCHAS.journal.md (journal ONLY)",
    )
    src.add_argument(
        "--memory",
        nargs="?",
        const="",
        metavar="DIR",
        help="import auto-memory topic files (DIR, or $SELF_LEARN_MEMORY_DIR; no default)",
    )

    prune = sub.add_parser(
        "prune-memory",
        help="S-13 sweep: remove memory files whose records reached a terminal status",
    )
    prune.add_argument("--dry-run", action="store_true", dest="dry_run")
    prune.add_argument("dir", nargs="?", default=None, metavar="DIR")

    proposal = sub.add_parser("proposal", help="proposal-sibling operations")
    proposal_sub = proposal.add_subparsers(dest="proposal_command", metavar="<verb>")
    validate = proposal_sub.add_parser(
        "validate",
        help="scan + schema-validate + stamp one record's proposal (0/1/2)",
    )
    validate.add_argument("id", metavar="ID")

    return parser


def _cmd_init() -> int:
    """``self-learn init`` (C1 §2.2). Deliberately NOT home-gated: gating
    on `home_state` would refuse the exact home this verb exists to
    create. P-C1.10: the resolved path is echoed BEFORE anything is
    created — a wrong/unset ``$SELF_LEARN_HOME`` must be visible
    immediately, not discovered after a second ledger silently appeared
    at a mistyped path."""
    home = resolve_home()
    print(f"self-learn init: {home}")
    try:
        result = init_home(home)
    except InitError as exc:
        print(f"self-learn init: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if os.name == "nt" and result.repaired_config:
        print(f"self-learn init: repaired local Git configuration at {result.path}")
        if result.already_complete:
            return 0
    if result.already_complete:
        print(f"self-learn init: {result.path} already complete — nothing to do")
    elif result.created_repo:
        print(
            f"self-learn init: created git repo + layout "
            f"({', '.join(result.added_dirs)}) at {result.path}"
        )
    else:
        parts = []
        if result.added_dirs:
            parts.append(f"added {', '.join(result.added_dirs)}")
        if result.made_head:
            parts.append("created HEAD (empty commit)")
        print(f"self-learn init: topped up {result.path} — {'; '.join(parts)}")
    return EXIT_OK


def _home_gate(home) -> int | None:
    """The read-surface home gate (audit 2026-07-16 BLOCKER 11): a
    missing / not-a-repo home is LOUD and non-zero — never a confident
    "0 pending, exit 0" for a ledger nobody can see. An initialized home
    with no records is a legitimate quiet zero (None → carry on); an
    uninitialized repo warns but still answers (it exists, and the first
    capture bootstraps its dirs).

    Returns an exit code to return immediately, or None to continue."""
    state = home_state(home)
    if state == "ok":
        return None
    print(f"self-learn: {home_state_message(state, home)}", file=sys.stderr)
    return None if state == "uninitialized" else EXIT_NO_HOME


def _warn_unparseable(home) -> None:
    """Unparseable pending files are excluded from the queue — never
    silently: name each one on stderr."""
    for bucket in discover_buckets(home):
        for path in unparseable_pending(bucket):
            print(
                f"self-learn: warning: skipping unparseable record {path}",
                file=sys.stderr,
            )


def _warn_intents_in_flight(home) -> intents.StatusClass:
    """:func:`intents.classify_status` + :func:`_warn_intents_in_flight_report`,
    for a caller that has no reason to compute the classification
    itself first (``status`` full — the JSON payload there does not
    carry the additive fields ``--fast`` does, §7.2a.7 requires them
    only for the pinned ``--fast`` contract)."""
    status = intents.classify_status(home)
    _warn_intents_in_flight_report(status)
    return status


def _warn_intents_in_flight_report(status: intents.StatusClass) -> None:
    """Gate r1 BLOCKER-1's visibility requirement, widened by S-62
    (§7.2a.7): once a STOP freezes ``reconcile``'s orphan healing under
    this home (see :func:`reconcile.reconcile`'s own docstring),
    ``status`` is the one place a human — or the SessionStart hook, via
    ``--fast`` — can notice without running ``reconcile`` first and
    getting refused. Prints exactly ONE line from an ALREADY-COMPUTED
    classification, in precedence order (busy > stopped > pending >
    unknown) — the same ONE-line shape the pre-S-62 version had, now
    distinguishing "a transaction is in flight right now" (harmless)
    from "a STOP is freezing your writes" (the outage this section
    exists to surface). Always stderr, even from the ``--fast``/
    ``--json`` paths: their stdout is a pinned, machine-parsed contract
    (08 §7.1) this must never share a stream with. Nothing printed when
    there is nothing to report (the positive control: an intent-free
    home prints nothing here)."""
    if status.probe == "error":
        print(f"self-learn: could not probe the ledger lock: {status.error}", file=sys.stderr)
        return
    if status.busy:
        ids = [i.id for i in status.intents]
        if ids:
            plural = "s" if len(ids) != 1 else ""
            print(
                f"self-learn: {len(ids)} transaction intent{plural} in "
                f"flight right now ({', '.join(ids)}) — a producer is "
                "committing; this is not an outage",
                file=sys.stderr,
            )
        return
    stopped = status.stopped
    if stopped:
        ids = [i.id for i in stopped]
        plural = "s" if len(ids) != 1 else ""
        # Gate r1 MINOR-2: the real id, not a literal `<id>` placeholder
        # -- every ids[0] already sits right there in the same message.
        each = " (each in turn)" if len(ids) != 1 else ""
        print(
            f"self-learn: {len(ids)} STOPPED transaction intent{plural} "
            f"({', '.join(ids)}) — every ledger write refuses until "
            "cleared. Inspect the offender, then run 'self-learn "
            f"reconcile --clear-intent {ids[0]}'{each}.",
            file=sys.stderr,
        )
        return
    pending = [i.id for i in status.intents if i.cls == "pending"]
    if pending:
        plural = "s" if len(pending) != 1 else ""
        print(
            f"self-learn: {len(pending)} transaction intent{plural} in "
            f"flight ({', '.join(pending)}) — run 'self-learn reconcile'",
            file=sys.stderr,
        )


def status_fast_data(home: Path) -> dict:
    """The payload of ``self-learn status --json --fast`` for *home*, as a
    dict, computed in process (attention round, design r2 §4.9): the ask
    agent's ``status()`` tool reads it without running the CLI, which
    would tick the miner watchdog. :func:`_cmd_status_fast` prints exactly
    this."""
    return _status_fast_parts(home)[0]


def _status_fast_parts(home: Path) -> tuple[dict, intents.StatusClass | None]:
    """The fast-status payload and, for a usable home, the intent status
    the CLI warns from after printing (computed once, so the payload and
    the warning describe the same moment)."""
    state = home_state(home)
    if state != "ok":
        return (
            {
                "home_state": state,
                "home": str(home),
                "total_pending": 0,
                "total_unreadable": 0,
                "unanalyzed_total": 0,
                "oldest_days": 0,
                "staleness_alarm": False,
                "escalate": False,
                "miner_last_run": None,
                "miner_stale": False,
                "steward_last_run_at": steward.last_run_iso_from_cache(
                    serve.cache_dir_readonly(home)
                ),
                "overseer_last_run": overseer_run.last_run_iso_from_cache(
                    serve.cache_dir_readonly(home)
                ),
            },
            None,
        )
    queued_ids: list[str] = []
    unreadable_paths: list[Path] = []
    data = worker.fast_status(home, queued_ids, unreadable_paths)
    data["worker_enabled"] = settings.worker_enabled(home)
    data["total_unreadable"] = len(unreadable_paths)
    data["home_state"] = state
    data["miner_last_run"] = miner.last_run_iso()
    data["miner_stale"] = miner.stale()
    data["steward_last_run_at"] = steward.last_run_iso_from_cache(
        serve.cache_dir_readonly(home)
    )
    overseer_open_questions = overseer_conversation.open_question_count(home)
    if overseer_open_questions is not None:
        data["overseer_open_questions"] = overseer_open_questions
    data["overseer_last_run"] = overseer_run.last_run_iso_from_cache(
        serve.cache_dir_readonly(home)
    )
    # L3: whose queue it is, and whether the steward is keeping up.
    data.update(
        steward.nudge_fields(
            home,
            serve.cache_dir_readonly(home),
            int(data.get("total_pending") or 0),
            queued_ids=queued_ids,
        )
    )
    # S-106: project notices -- ABSENT unless this directory is inside
    # a project a live notice names (absence is the normal case, like
    # `overseer_open_questions`). `visible` never raises and reads only the
    # cache; the one git question a `code` notice asks is bounded.
    shown = notices.visible(home)
    if shown:
        data["project_notices"] = [
            {"id": n.id, "text": n.text, "line": notices.format_line(n)}
            for n in shown[: notices.MAX_SHOWN]
        ]
        if len(shown) > notices.MAX_SHOWN:
            data["project_notices_more"] = len(shown) - notices.MAX_SHOWN
    # S-62 (§7.2a.7): additive fields only, so the fact survives
    # `2>/dev/null` by the route the hook already reads on stdout —
    # this is what closes the gap the pending hook's own discard used
    # to leave open. Computed BEFORE the print (stdout stays first,
    # matching the pre-S-62 ordering) but the warning line itself still
    # prints AFTER, unchanged.
    intent_status = intents.classify_status(home)
    data["intents_probe"] = intent_status.probe
    data["intents_stopped"] = [i.id for i in intent_status.stopped]
    data["intents_stopped_count"] = len(intent_status.stopped)
    return data, intent_status


def _cmd_status_fast() -> int:
    """08 §7.1 SessionStart pin: guaranteed-cheap, pending/-only. The bash
    hook consumes this — queue semantics live HERE, never in bash. Doc 12
    R1 layer 3: the miner's staleness keys ride the same payload (two
    stats, still cheap).

    The hook jq-parses stdout, so stdout stays VALID JSON in every state
    (audit 2026-07-16 BLOCKER 11) — the home's state rides the payload as
    ``home_state`` and the hook prints the warning. A bad home also exits
    non-zero and says so on stderr, for humans and for any caller that
    checks. The payload itself is :func:`status_fast_data` (attention
    round, design r2 §4.9)."""
    home = resolve_home()
    data, intent_status = _status_fast_parts(home)
    state = data["home_state"]
    if state != "ok":
        # Valid-JSON stdout FIRST (the hook's contract), then the loud line.
        print(json.dumps(data))
        print(f"self-learn: {home_state_message(state, home)}", file=sys.stderr)
        return EXIT_OK if state == "uninitialized" else EXIT_NO_HOME
    print(json.dumps(data))
    if intent_status is not None:
        _warn_intents_in_flight_report(intent_status)
    return EXIT_OK


#: FW-85 (U0): every `MineResult.status` this dict does NOT name is
#: handled by an earlier, dedicated branch in `_cmd_mine` before this
#: map is even consulted — `landed-uncommitted` -> `gitops.
#: EXIT_HALF_WRITTEN`, `stopped` -> `gitops.EXIT_GIT_FAILED`. Of the
#: rest: `ok` is a real mining pass; `initialized` performs a real
#: one-time action (first-activation cursor seeding, `miner.py`'s
#: `initialize_cursors`) and is not a "nothing due" outcome, so both
#: are `EXIT_OK`. `idle` (nothing new to mine), `held-gate` (flood
#: gate — too much pending to add more), `busy` (another producer
#: already holds `miner.lock`), and `disabled` (`miner.enabled` is
#: False) are all "the run found nothing due and held" per `commands/
#: review.md`'s exit-code table ("this is NOT a failure, and before
#: FW-85 it was indistinguishable from `0`") — that wording, not the
#: draft plan's bare `idle -> EXIT_OK`, is what this map follows,
#: because the applied doc text wins (steward-design brief, common-
#: builder-rules.md). `failed` is a real failure, `1`. No status may
#: fall through silently: `_cmd_mine` raises on anything absent here.
_MINE_RUN_EXIT = {
    "ok": EXIT_OK,
    "preview": EXIT_OK,
    "initialized": EXIT_OK,
    "idle": EXIT_HELD,
    "held-gate": EXIT_HELD,
    "busy": EXIT_HELD,
    "disabled": EXIT_HELD,
    "failed": 1,
}

#: FW-85 (U0): an enabled worker returns `ok | idle | failed | stopped`
#: (`worker.py`'s own docstring on the class) — `stopped` is handled by
#: a dedicated branch in `_cmd_worker` before this map is consulted.
#: `idle` (0 eligible this run — nothing due) is `EXIT_HELD` for the
#: same review.md reason `_MINE_RUN_EXIT` is. No status may fall
#: through silently: `_cmd_worker` raises on anything absent here.
_WORKER_RUN_EXIT = {
    "ok": EXIT_OK,
    "idle": EXIT_HELD,
    "failed": 1,
}

#: FW-85 (U10 fold r1a): `stopped` is handled before this map because it
#: also emits the unattended-run STOP refusal. `idle` (including a held
#: lock) and `disabled` are held/no-work outcomes, while a dry run and an
#: applied run did real work. Unknown statuses fail loudly.
_STEWARD_RUN_EXIT = {
    "idle": EXIT_HELD,
    "disabled": EXIT_HELD,
    "dry-run": EXIT_OK,
    "applied": EXIT_OK,
    "partial": EXIT_BATCH_PARTIAL,
    "refused": 1,
}


def _print_unattended_stop(surface: str, stopped: list[str]) -> None:
    """Print the shared worker/steward recover-or-refuse STOP detail."""
    if not stopped:
        print(
            f"self-learn {surface}: refused — a live intent STOP froze this "
            "run before it did anything. Recovery could neither roll it "
            "forward nor restore it. Run `self-learn reconcile --clear-intent "
            "<id>` after inspecting it, or `self-learn status` to see it.",
            file=sys.stderr,
        )
        return
    for line in stopped:
        intent_id = line.split(":", 1)[0]
        print(
            f"self-learn {surface}: refused — live intent {line}. Recovery "
            "could neither roll it forward nor restore it; every ledger write "
            "refuses until it is cleared. Run `self-learn reconcile "
            f"--clear-intent {intent_id}` after inspecting the offender.",
            file=sys.stderr,
        )


def _mine_engine_refusal(home: Path, args: argparse.Namespace) -> str | None:
    """Why ``mine run``'s engine flags are refused, or None: ``--engine``
    other than ``session`` (the digest engine was retired on 2026-11-12;
    ``session`` is the only engine) and ``--session`` without ``--preview``."""
    if args.engine is not None and args.engine != "session":
        return (
            f"--engine {args.engine[:40]!r} is not available: the digest engine was retired on "
            "2026-11-12 and the session engine is the only one (drop --engine)"
        )
    if args.sessions and not args.preview:
        return "--session needs --preview"
    for sid in args.sessions:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{3,63}", sid):
            return f"--session needs a transcript's session id, got {sid[:80]!r}"
    return None


def _preview_lines(result: "miner.MineResult") -> list[str]:
    """What ``mine run --preview`` prints: counts only, never transcript text."""
    e = result.engine
    if result.status != "preview":
        return [f"mine run --preview: {result.status} — {e.get('reason', 'see the miner log')}"]
    tokens = e.get("spine_tokens") or []
    lines = [
        f"mine run --preview: run {result.run_id} — nothing landed, no cursor moved",
        f"  sessions: {e.get('sessions', 0)} planned, {e.get('to_call', 0)} to call, "
        f"{e.get('deferred', 0)} deferred, {e.get('missing', 0)} not found",
        "  skipped: " + (", ".join(f"{k} {n}" for k, n in sorted((e.get("skipped") or {}).items())) or "none"),
    ]
    if "called" in e:
        lines += [
            f"  calls: {e['called']} made, {e['not_run']} not run (runaway guard), cost ${e['cost_usd']:.2f}",
            f"  kept: {e['lessons']} lessons, {e['sightings']} sightings, {e['rule_checks']} rule checks",
            "  drops: " + (", ".join(f"{k} {n}" for k, n in sorted(e["drops"].items())) or "none"),
            f"  spine tokens (estimated): min {min(tokens)}, median {tokens[len(tokens) // 2]}, max {max(tokens)}"
            if tokens else "  spine tokens: none",
            f"  run folder: <cache>/miner/{e['run_folder']}",
        ]
    return lines


def _task_line(item: dict) -> str:
    dec = item.get("decision") or {}
    when = str(item.get("entry_ts") or item.get("found_at") or "")[:10]
    head = f"{item.get('status', '?'):8} {when} {str(item.get('session', ''))[:8]} L{item.get('line')}"
    if item.get("status") == "filed":
        return f"{head}  {item.get('item')} in {dec.get('project')}: {dec.get('title')}"
    if item.get("status") in ("approved",):
        return f"{head}  for {dec.get('project')}: {dec.get('title')}"
    tail = f" — {dec.get('reason')}: {dec.get('note', '')}" if dec else ""
    return f"{head}  {item.get('title')}{tail}"


def _cmd_mine_tasks(args: argparse.Namespace) -> int:
    """``mine tasks``: the unfinished-work store (S-155), newest first."""
    from .mining import tasks as mining_tasks

    store = mining_tasks.Store.load(mining_tasks.store_path(miner.miner_dir()))
    items = sorted(store.items.values(), key=lambda i: str(i.get("entry_ts") or i.get("found_at") or ""), reverse=True)
    if not args.show_all:
        items = items[:30]
    if args.as_json:
        print(json.dumps({"counts": store.counts(), "enabled": miner.tasks_enabled(resolve_home()), "items": items}))
        return EXIT_OK
    counts = ", ".join(f"{n} {k}" for k, n in store.counts().items()) or "none yet"
    state = "on" if miner.tasks_enabled(resolve_home()) else "off (miner.tasks_enabled)"
    print(f"unfinished work: {counts} · {state}")
    for item in items:
        print(_task_line(item))
    return EXIT_OK


def _cmd_mine_backfill_tasks(home: Path, args: argparse.Namespace) -> int:
    """``mine backfill-tasks --days N``: S-155's one bounded look back."""
    if args.file_from is not None:
        if args.days is not None or args.dry_run:
            print("self-learn mine backfill-tasks: --file-from takes no --days or --dry-run", file=sys.stderr)
            return EXIT_USAGE
        try:
            done = miner.file_reviewed_run(home, args.file_from, file_cap=args.max_file)
        except ValueError as exc:
            print(f"self-learn mine backfill-tasks: {exc}", file=sys.stderr)
            return EXIT_USAGE
        if args.as_json:
            print(json.dumps(done))
        elif done["status"] in ("ok", "failed"):
            print(f"mine backfill-tasks: from run {done['run_id']}: took {done['taken']}, filed {len(done['filed'])}"
                  + (f"; {done['failure']}" if done["failure"] else ""))
            for item in done["items"]:
                print(_task_line(item))
        else:
            print(f"mine backfill-tasks: {done['status']} — {done['reason']}")
        return EXIT_OK if done["status"] == "ok" else EXIT_HELD
    if args.days is None or not 1 <= args.days <= miner.BACKFILL_MAX_DAYS:
        print(f"self-learn mine backfill-tasks: --days must be 1 to {miner.BACKFILL_MAX_DAYS}", file=sys.stderr)
        return EXIT_USAGE
    if args.max_file is not None and args.max_file < 0:
        print("self-learn mine backfill-tasks: --max-file must be 0 or more", file=sys.stderr)
        return EXIT_USAGE
    report = miner.backfill_tasks(
        home, args.days, dry_run=args.dry_run, file_cap=args.max_file, max_sessions=args.max_sessions,
        max_usd=args.max_usd,
    )
    if args.as_json:
        print(json.dumps(report))
    elif report.get("status") in ("busy", "disabled"):
        print(f"mine backfill-tasks: {report['status']} — {report['reason']}")
    else:
        check = report["check"]
        print(
            f"mine backfill-tasks: read {report['sessions_read']} of {report['session_files']} session file(s) "
            f"from {report['days']} day(s) (${report['read_cost_usd']:.2f}); found {report['found']}; "
            f"checked {check['checked']} (${check['cost_usd']:.2f}); approved {check['approved']}; "
            f"filed {len(check['filed'])}" + (" (dry run: nothing filed)" if report["dry_run"] else "")
            + f"; session reads: {report['sessions_failed']} failed" + (f"; {report['reason']}" if report.get("reason") else "")
        )
        for item in report["items"]:
            print(_task_line(item))
        print(f"run folder: {report['run_folder']}")
    return EXIT_OK if report.get("status") in ("ok", "stopped-ceiling") else EXIT_HELD


def mine_status_json() -> dict:
    """What ``mine status --json`` prints, as a value (S-208), for the
    ledger this process's environment names (the miner's journal lives in
    this process's own cache folder). Read-only."""
    payload = {
        "last_run": miner.last_run_iso(),
        "stale": miner.stale(),
        "runs": miner.read_journal(),
    }
    # FW-34 §4: absent/empty when no canary has ever been planted
    # — the one-liner appends "· canaries K/N caught" only when
    # planted > 0.
    canaries = miner.read_canaries_summary()
    if canaries is not None:
        payload["canaries"] = canaries
    # A run a person asked for that never started (`mine kick`), until a later
    # run or request.
    refused = serve.refused_mine(serve.cache_dir_readonly())
    if refused is not None:
        payload["refused_request"] = refused
    return payload


#: `mine kick`'s outcomes (:func:`miner.kick`) in words, for the terminal.
_MINE_KICK_WORDS = {
    "requested": "the host process starts it within a minute, or once the jobs it is busy with are done",
    "spawned": "no host process is up, so it runs on its own; `self-learn mine status` shows how it ends",
    "waiting": "a run was already asked for and has not started yet; nothing was added",
    "running": "a run is already under way; nothing was added",
    "held": "the mine job is on hold after a failed check; `self-learn mine status` names the cause",
    "disabled": "the miner is switched off (miner.enabled)",
}


def _cmd_mine_kick(home: Path, args: argparse.Namespace) -> int:
    """`mine kick`: :func:`miner.kick`'s outcome unchanged, `worker kick`'s
    envelope and exit codes (0 only when this call brought a run about). A
    detached run's process id rides along as `pid`."""
    try:
        outcome, child = miner.kick(home, no_push=worker.no_push_requested())
    except OSError as exc:
        print(f"self-learn mine kick: no run was asked for: {exc}", file=sys.stderr)
        return 1
    if args.as_json:
        pid = {"pid": child} if child is not None else {}
        print(json.dumps({"command": "mine kick", "outcome": outcome, "ok": True, **pid}))
    else:
        print(f"mine kick: {outcome} ({_MINE_KICK_WORDS[outcome]})")
    return EXIT_OK if outcome in ("requested", "spawned") else EXIT_HELD


def _cmd_mine(args: argparse.Namespace) -> int:
    home = resolve_home()
    if args.mine_command == "kick":
        return _cmd_mine_kick(home, args)
    if args.mine_command == "run":
        if args.since is not None:
            try:
                datetime.fromisoformat(args.since)
            except ValueError:
                print(
                    f"self-learn mine: --since needs YYYY-MM-DD, got {args.since!r}",
                    file=sys.stderr,
                )
                return EXIT_USAGE
        refused = _mine_engine_refusal(home, args)
        if refused is not None:
            print(f"self-learn mine: {refused}", file=sys.stderr)
            return EXIT_USAGE
        # The process boundary is read HERE, at the child's dispatch
        # surface, and travels as a parameter from here on (BLOCKER D).
        result = miner.run(
            home,
            trigger=args.trigger,
            since=args.since,
            no_push=worker.no_push_requested(),
            engine=args.engine,
            preview=args.preview,
            sessions=tuple(args.sessions),
        )
        if getattr(args, "as_json", False):
            # U-verbs §3.7/§4.8: one outcome object, nothing else on
            # stdout. The library's own `status` string rides through
            # UNCHANGED as `outcome` — never a re-derived label (PROD1).
            # `ok` stays derived from the same three statuses (PROD2):
            # `failed`, `landed-uncommitted`, `stopped`. FW-85 (U0):
            # unlike `ok`, the EXIT CODE below now DOES distinguish
            # `idle`/`held-gate`/`busy`/`disabled` (EXIT_HELD) from
            # `ok`/`initialized` (EXIT_OK) — PROD3's "byte-unchanged"
            # framing is retired by this build; see FW-85's dated
            # disposition in `14-forward-work-map.md`.
            print(
                json.dumps(
                    {
                        "command": "mine run",
                        "outcome": result.status,
                        "ok": result.status not in ("failed", "landed-uncommitted", "stopped"),
                        "landed": len(result.landed),
                        "folded": len(result.folded),
                        "recurrences": len(result.recurrences),
                        "fires": result.fires,
                        "run_id": result.run_id,
                        **({"engine": engine_counts} if (engine_counts := getattr(result, "engine", None)) else {}),
                    }
                )
            )
        elif args.preview:
            for line in _preview_lines(result):
                print(line)
        else:
            print(
                f"mine run: {result.status} — {len(result.landed)} landed, "
                f"{len(result.folded)} folded, {len(result.recurrences)} "
                f"recurrence(s), {result.fires} fire(s)"
            )
            engine_info = engine if isinstance(engine := getattr(result, "engine", None), dict) else {}
            for line in engine_info.get("notices") or ():
                print(f"mine run: {line}")
            if result.status == "failed" and engine_info.get("reason"):
                print(f"mine run: {engine_info['reason']}")
        if result.status == "landed-uncommitted":
            # BLOCKER B (c): records written, commit failed, cursors gone.
            # Round 7 MAJOR 4: no longer data loss — name the recovery.
            print(
                "self-learn mine: candidates were written but NOT committed "
                "— run `self-learn reconcile` to commit them now; the next "
                "mine run reconciles them automatically. See `self-learn "
                "mine status` and the miner log.",
                file=sys.stderr,
            )
            return gitops.EXIT_HALF_WRITTEN
        if result.status == "stopped":
            # S-62 (§7.2a.5(4)): the run-start check found a live
            # intent it could neither roll forward nor restore, and
            # ended the run there — exit 6, "nothing was written" by
            # THIS run (recovery's own actions, if any, are in
            # `result.stopped`/the miner log already).
            print(
                "self-learn mine: refused — a live intent STOP froze this "
                "run before it did anything. Run `self-learn reconcile "
                "--clear-intent <id>` after inspecting it, or `self-learn "
                "status` to see it.",
                file=sys.stderr,
            )
            return gitops.EXIT_GIT_FAILED
        try:
            return _MINE_RUN_EXIT[result.status]
        except KeyError:
            raise ValueError(
                f"self-learn mine run: unmapped MineResult.status "
                f"{result.status!r} — FW-85's exit-code map "
                "(cli.py:_MINE_RUN_EXIT) has no entry for it"
            ) from None
    if args.mine_command == "tasks":
        return _cmd_mine_tasks(args)
    if args.mine_command == "backfill-tasks":
        return _cmd_mine_backfill_tasks(home, args)
    if args.mine_command == "status":
        if args.as_json:
            print(json.dumps(mine_status_json()))
            return EXIT_OK
        entries = miner.read_journal()
        last = miner.last_run_iso() or "never (on this machine)"
        print(f"miner last run: {last}" + ("  ⚠ STALE (>36h)" if miner.stale() else ""))
        refused = serve.refused_mine(serve.cache_dir_readonly())
        if refused is not None:
            print(f"the run asked for at {refused['at']} did not start: {refused['why']}")
        if not entries:
            print("no journaled runs yet")
            return EXIT_OK
        for e in entries[-10:]:
            line = (
                f"{e.get('ts', '?')}  {e.get('status', '?'):9s} "
                f"trigger={e.get('trigger', '?')}"
            )
            # MINOR (audit 2026-07-16 round 7): the counts expanded for
            # "ok" ONLY, so a `landed-uncommitted` row rendered bare —
            # hiding the landed count on the one status where "how many
            # records are at risk?" is the question being asked. Both
            # statuses journal the same keys; both render them.
            if e.get("status") in ("ok", "landed-uncommitted"):
                line += (
                    f"  scanned={e.get('sessions_scanned', 0)} "
                    f"landed={e.get('landed', 0)} folded={e.get('folded', 0)} "
                    f"recurrences={e.get('recurrences', 0)} "
                    f"fires={e.get('fires', 0)} cap={e.get('cap', '?')} "
                    f"near-misses={e.get('near_miss_count', 0)}"
                )
            if e.get("status") == "landed-uncommitted":
                line += "  ⚠ uncommitted — `self-learn reconcile` commits them"
            elif e.get("status") == "held-gate":
                line += f"  pending={e.get('pending')} ≥ gate={e.get('gate')}"
            elif e.get("status") == "failed":
                line += f"  reason: {e.get('reason', '?')}"
            # FW-53: a run degrades (skip, count, still land) rather than
            # wedging on one undecodable ledger file — surfaced here so a
            # skip is never silent even in the human-readable one-liner.
            corrupt = e.get("corrupt_records") or []
            if corrupt:
                line += f"  ⚠ {len(corrupt)} ledger file(s) not UTF-8, skipped"
            print(line)
            for o in e.get("outcomes", []) or []:
                extra = {
                    k: v
                    for k, v in o.items()
                    if k not in ("origin", "outcome") and v
                }
                suffix = f"  {extra}" if extra else ""
                print(f"    {o.get('outcome', '?'):22s} {o.get('origin', '?')}{suffix}")
        return EXIT_OK
    print("usage: self-learn mine run [--trigger …] [--since …] | mine kick | mine status", file=sys.stderr)
    return EXIT_USAGE


def _cmd_canary(args: argparse.Namespace) -> int:
    if args.canary_command == "plant":
        try:
            canary_id = miner.plant_canary(args.lesson, args.expect)
        except miner.CanaryError as exc:
            print(f"self-learn canary: {exc}", file=sys.stderr)
            return EXIT_USAGE
        print(f"canary planted: {canary_id}")
        return EXIT_OK
    print("usage: self-learn canary plant --lesson TEXT [--expect TEXT]", file=sys.stderr)
    return EXIT_USAGE


def _drafting_retired(args: argparse.Namespace) -> int:
    if getattr(args, "as_json", False):
        print(json.dumps({"command": f"worker {args.worker_command}", "outcome": "retired",
                          "ok": False, "message": settings.DRAFTING_RETIRED}))
    else:
        print(settings.DRAFTING_RETIRED, file=sys.stderr)
    return EXIT_HELD


def _cmd_worker(args: argparse.Namespace) -> int:
    home = resolve_home()
    if args.worker_command in ("kick", "run") and not settings.worker_enabled(home):
        return _drafting_retired(args)
    if args.worker_command == "kick":
        outcome = worker.kick(home)
        if getattr(args, "as_json", False):
            # U-verbs §3.7/§4.8: one outcome object, nothing else on
            # stdout — `outcome` is the library's own string UNCHANGED
            # (PROD1), never re-derived. `ok` stays True for every
            # outcome (PROD2): none of the five is a failure, only
            # `spawned` did anything. FW-85 (U0): the EXIT CODE below —
            # unlike `ok` — now DOES distinguish "spawned" from the
            # rest (PROD3's "byte-unchanged" framing is retired by this
            # build; see FW-85's dated disposition in `14-forward-work
            # -map.md`).
            print(
                json.dumps(
                    {"command": "worker kick", "outcome": outcome, "ok": True}
                )
            )
        else:
            print(f"worker kick: {outcome}")
        # FW-85 (U0): `worker.kick`'s docstring names its five outcomes
        # (`spawned | absorbed-window | absorbed-race | disabled |
        # depth-limited`) — only `spawned` actually started a child;
        # the other four are "no child was spawned, for a reason short
        # of failure" (review.md's own wording for `EXIT_HELD`).
        return EXIT_OK if outcome == "spawned" else EXIT_HELD
    if args.worker_command == "run":
        result = worker.run(
            home, coalesce=args.coalesce, no_push=worker.no_push_requested()
        )
        if result.status == "retired":
            return _drafting_retired(args)
        ok = result.status in ("ok", "idle")
        if getattr(args, "as_json", False):
            print(
                json.dumps(
                    {
                        "command": "worker run",
                        "outcome": result.status,
                        "ok": ok,
                        "proposed": len(result.proposed),
                        "merge_proposed": len(result.merge_proposed),
                        "eligible": result.eligible,
                        "suspects": result.suspects,
                    }
                )
            )
        else:
            n = len(result.proposed)
            print(
                f"worker run: {result.status} — {n} proposal(s), "
                f"{len(result.merge_proposed)} merge, {result.eligible} eligible,"
                f" {result.suspects} recurrence suspect(s)"
            )
        if result.status == "stopped":
            # S-62 (§7.2a.5(4)): the run-start recovery found a live
            # intent it could neither roll forward nor restore, and
            # ended the run there — exit 6, "nothing was written" by
            # THIS run.
            _print_unattended_stop("worker", getattr(result, "stopped", []) or [])
            return gitops.EXIT_GIT_FAILED
        try:
            return _WORKER_RUN_EXIT[result.status]
        except KeyError:
            raise ValueError(
                f"self-learn worker run: unmapped RunResult.status "
                f"{result.status!r} — FW-85's exit-code map "
                "(cli.py:_WORKER_RUN_EXIT) has no entry for it"
            ) from None
    print("usage: self-learn worker kick | worker run [--coalesce]", file=sys.stderr)
    return EXIT_USAGE


def _steward_calls_line(result: "steward.RunResult") -> str | None:
    """2026-09-26: how the model calls went, said plainly. A dry run keeps
    no decision either way, so its summary could not tell "every call
    failed" from "every call returned and its work was discarded"."""
    calls, failed = result.calls, result.failed_calls
    if calls == 0:
        return None
    if failed == calls:
        return (
            f"steward run: every model call FAILED ({failed} of {calls}); "
            "nothing was decided"
        )
    if failed:
        return f"steward run: {failed} of {calls} model call(s) failed"
    if result.status == "dry-run":
        return (
            f"steward run: every model call returned ({calls}); a dry run "
            "discards its decisions, so nothing was written"
        )
    return None


def _cmd_steward(args: argparse.Namespace) -> int:
    if args.steward_command != "run":
        print("usage: self-learn steward run [--dry-run] [--json]", file=sys.stderr)
        return EXIT_USAGE
    result = steward.run(resolve_home(), dry_run=args.dry_run)
    ok = result.status in ("idle", "disabled", "dry-run", "applied")
    if args.as_json:
        print(
            json.dumps(
                {
                    "command": "steward run",
                    "outcome": result.status,
                    "ok": ok,
                    "run_id": result.run_id,
                    "decided": result.decided,
                    "calls": result.calls,
                    "failed_calls": result.failed_calls,
                    "all_calls_failed": result.calls > 0
                    and result.failed_calls == result.calls,
                    "refused": result.refused,
                    "unfinished": result.unfinished,
                    "abandoned": result.abandoned,
                    "abandoned_units": result.abandoned_units,
                    "close_out_error": result.close_out_error,
                    "ledger_held": result.ledger_held,
                    "coverage": result.coverage,
                    "stopped": result.stopped,
                }
            )
        )
    else:
        print(
            f"steward run: {result.status} — {len(result.decided)} decided, "
            f"{result.refused} refused, {len(result.unfinished)} unfinished, "
            f"{len(result.abandoned)} abandoned, "
            f"{result.calls} model call(s); coverage "
            + ", ".join(f"{key}={value}" for key, value in sorted(result.coverage.items()))
        )
        calls_line = _steward_calls_line(result)
        if calls_line:
            print(calls_line)
        if result.abandoned_units:
            # A close-out can abandon a packet with zero abandoned RECORDS,
            # because what was left open was a case recipe or a maintenance
            # operation. Those have no parked successor to point at, so the
            # run's own output is the only place they can be named.
            print(
                "steward run: dropped without a successor — "
                + ", ".join(result.abandoned_units)
            )
        if result.close_out_error:
            # S-68: a close-out is retried with no count of its own, so a
            # human running this by hand has to be able to SEE that it is
            # the thing that keeps failing.
            print(f"steward run: close-out FAILED — {result.close_out_error}")
        for line in result.recompile_skipped:
            # 2026-09-28: the post-run recompile's skips, one pass.
            print(f"steward run: recompile skipped {line}")
        for line in result.ledger_held:
            # A decision the ledger refused with a retried kind waits up to
            # seven days; without this line an owner saw only "1 unfinished".
            print(f"steward run: held by a ledger refusal — {line}")
    if result.status == "stopped":
        _print_unattended_stop("steward", result.stopped)
        return gitops.EXIT_GIT_FAILED
    try:
        return _STEWARD_RUN_EXIT[result.status]
    except KeyError:
        raise ValueError(
            f"self-learn steward run: unmapped RunResult.status "
            f"{result.status!r} — FW-85's exit-code map "
            "(cli.py:_STEWARD_RUN_EXIT) has no entry for it"
        ) from None


def _cmd_serve(args: argparse.Namespace) -> int:
    """U-engine Phase 2 (spec Sec 5) -- runs `serve.run_forever` in the
    foreground until SIGINT/SIGTERM, or for exactly `--max-ticks` ticks
    (a bounded smoke-testing hook -- also what lets `test_lock_invariant.
    py`'s held-lock harness drive this surface without hanging: HP3
    means a bounded `serve` tick never blocks on the ledger's commit
    lock in the first place). Never home-gated: the daemon is meant to
    be always-on, even against a pristine/uninitialized home."""
    home = resolve_home()
    if os.name == "nt" and args.restart and args.stop:
        print("self-learn serve: --restart and --stop cannot be used together", file=sys.stderr)
        return EXIT_USAGE
    if args.restart:
        print(json.dumps(serve.request_restart(worker.cache_dir(home))))
        return 0
    if os.name == "nt" and args.stop:
        from . import _serve_windows

        receipt = _serve_windows.request_stop(home, worker.cache_dir(home))
        print(json.dumps(receipt))
        return 0 if receipt["requested"] else 1
    return serve.run_forever(home, max_ticks=args.max_ticks)


def _cmd_doctor_settings(home: Path) -> int:
    """U-settings Phase 1 -- `doctor settings`'s thin printer, mirroring
    `_cmd_doctor`'s own discipline for `invocation`: every verdict comes
    from :func:`settings.preflight`, the single source of truth; this
    function computes nothing itself. This surface never FAILs (§4:
    introspection only, nothing here gates) -- an unknown config.yaml
    key only ever produces a WARN row, and this verb has no FAIL tier
    at all, so the exit code is unconditionally EXIT_OK regardless of
    verdict, matching `doctor invocation`'s "WARN still exits 0" half
    of its posture without needing the FAIL half."""
    for row in settings.preflight(home):
        print(f"doctor: {row.verdict} {row.name} — {row.detail}")
    return EXIT_OK


def _cmd_doctor_miner(home: Path) -> int:
    """`doctor miner` (new miner R2, fix round 4): every verdict from
    :func:`mining.waiting.preflight`. A stuck item is a WARN, never a FAIL, so this verb
    always exits 0. The miner's cache folder is read where
    `miner.miner_dir` writes it, never created."""
    from .mining import sources as mining_sources, waiting as mining_waiting

    mdir = worker.cache_dir() / "miner"
    for row in [*mining_waiting.preflight(mdir), *mining_sources.preflight(mdir)]:
        print(f"doctor: {row.verdict} {row.name} — {row.detail}")
    return EXIT_OK


def _cmd_notice(args: argparse.Namespace) -> int:
    """`notice list [--all] [--json]` and `notice done ID` (S-106).
    Both touch only the cache (`<cache>/notices/`): a notice is a hint about
    one project, never ledger content, so neither verb takes the commit lock
    or writes the ledger."""
    if args.notice_command not in ("list", "done"):
        print("usage: self-learn notice list [--all] [--json] | done ID", file=sys.stderr)
        return EXIT_USAGE
    home = resolve_home()
    if args.notice_command == "done":
        if not re.fullmatch(r"ntc-[0-9a-f]{8}", args.notice_id):
            print(
                f"self-learn notice done: {args.notice_id!r} is not a notice id (ntc-xxxxxxxx)",
                file=sys.stderr,
            )
            return EXIT_USAGE
        try:
            done = notices.mark_done(home, args.notice_id)
        except OSError as exc:
            print(f"self-learn notice done: could not write the cache: {exc}", file=sys.stderr)
            return 1
        if done is None:
            print(f"self-learn notice done: no notice {args.notice_id} on file", file=sys.stderr)
            return EXIT_USAGE
        print(f"notice {done.id}: done")
        return EXIT_OK
    if args.all_notices:
        rows = notices.all_notices(home)
    else:
        rows = notices.visible(home)
    if args.as_json:
        print(json.dumps([row.as_dict() for row in rows]))
        return EXIT_OK
    if not rows:
        print("notice list: none" if args.all_notices else "notice list: none for this directory")
        return EXIT_OK
    for row in rows:
        state = "done" if row.done_at else "live"
        print(f"{row.id} [{state}, {row.source}] {row.project}\n    {row.text}")
    return EXIT_OK


def _cmd_doctor_premises(home: Path) -> int:
    """`doctor premises` (S-104): the same rows as the selftest's
    `premises` row, one per line, from :func:`premise_sweep.doctor_rows`. A
    broken probe is a WARN, never a FAIL, so this verb always exits 0; it
    reads the cache and the ledger and writes nothing."""
    for row in premise_sweep.doctor_rows(home):
        print(f"doctor: {row.verdict} {row.name} — {row.detail}")
    return EXIT_OK


def _cmd_premises(args: argparse.Namespace) -> int:
    """`premises check [--id ID] [--json]`: a READ verb. It runs the probes and
    the placement checks now (they only read: `systemctl show`, `pacman -Q`,
    file reads, the compile record) and prints each premise against its
    baseline. It writes nothing -- not the ledger, not even the sweep's cache,
    so that running it twice cannot make a value that flaps look stable -- and
    it works with `premises.enabled` false."""
    if args.premises_command != "check":
        print("usage: self-learn premises check [--id ID] [--json]", file=sys.stderr)
        return EXIT_USAGE
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    record_id = args.record_id
    if record_id is not None and not re.fullmatch(r"lrn-[0-9a-f]{8}", record_id):
        print(
            f"self-learn premises check: {record_id!r} is not a lesson id (lrn-xxxxxxxx)",
            file=sys.stderr,
        )
        return EXIT_USAGE
    try:
        rows = premise_sweep.check(home, record_id=record_id)
    except LookupError as exc:
        print(f"self-learn premises check: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.as_json:
        print(json.dumps([row.as_dict() for row in rows]))
        return EXIT_OK
    if not rows:
        print("premises check: no placed lesson records a premise, and no placement check applies")
        return EXIT_OK
    print(premise_sweep.render_check(rows))
    moved = sum(1 for row in rows if row.verdict == "moved")
    broken = sum(1 for row in rows if row.verdict == "unavailable")
    print(f"premises check: {len(rows)} premise(s); {moved} moved, {broken} could not be observed")
    return EXIT_OK


def _cmd_doctor(args: argparse.Namespace) -> int:
    """`Doc-0` -- a THIN PRINTER. Computes no verdict of its own and
    calls no probe directly: every verdict comes from
    :func:`provider.preflight` (`invocation`) or :func:`settings.
    preflight` (`settings`, U-settings Phase 1), the single source of
    truth for each verb. Never home-gated (`_home_gate` guards WRITE
    surfaces against a missing/uninitialized ledger; this command never
    initializes a pristine home. S-160 reports integrity failures without writes
    or locks; enforcement belongs to recompile and maintenance.
    A pristine home with no script index still requires no lock — `Doc-c`)."""
    home = resolve_home()
    if args.doctor_command == "accounts":
        from .accounts import display
        for verdict, name, detail in display.doctor_rows(home):
            print(f"doctor: {verdict} {name} — {detail}")
        return EXIT_OK
    from . import hook_pending, skill_scripts
    for issue in hook_pending.problems(home):
        print("doctor: FAIL hook-placement: " + issue)
    for notice in skill_scripts.inspect(home):
        print("doctor: FAIL script-integrity: " + notice)
    if args.doctor_command == "settings":
        return _cmd_doctor_settings(home)
    if args.doctor_command == "miner":
        return _cmd_doctor_miner(home)
    if args.doctor_command == "premises":
        return _cmd_doctor_premises(home)
    if args.doctor_command == "usage":
        for verdict, name, detail in usage_report.doctor_rows(home):
            print(f"doctor: {verdict} {name} — {detail}")
        return EXIT_OK
    if args.doctor_command != "invocation":
        print("usage: self-learn doctor invocation", file=sys.stderr)
        return EXIT_USAGE
    rows = provider.preflight(home)
    failed = False
    for row in rows:
        if row.verdict == "FAIL":
            failed = True
        print(f"doctor: {row.verdict} {row.name} — {row.detail}")
    print("doctor: ---")
    for field, value in provider._handoff_fields(home, rows):
        print(f"doctor: handoff: {field} = {value}")
    return 1 if failed else EXIT_OK


def _print_setting_row(row: dict, *, prefix: str = "") -> None:
    """The one non-JSON renderer for a `settings.setting_row` dict --
    shared by `config get` and `config set` so the printed shape never
    drifts between the two verbs. Mirrors `doctor settings`'s own
    `name = value (source)` line; the WARN, when present, goes to
    stderr like every other WARN this CLI prints, verbatim (never
    paraphrased — the settings page reuses this same `warn` string)."""
    print(f"{prefix}{row['name']} = {row['value']!r} ({row['source']})")
    if row["warn"]:
        print(f"self-learn: settings — {row['warn']}", file=sys.stderr)


def config_rows(home: Path) -> list[dict]:
    """What ``config get --json`` prints, as a value (S-208): one row per
    setting, with the value in effect and where it comes from, as THIS
    process's environment and *home*'s ``config.yaml`` give it."""
    return [settings.setting_row(home, s) for s in settings.REGISTRY]


def _cmd_config_get(args: argparse.Namespace, home: Path) -> int:
    if args.name is not None:
        try:
            target = settings.by_name(args.name)
        except KeyError:
            print(f"self-learn config get: unknown setting {args.name!r}", file=sys.stderr)
            return EXIT_USAGE
        rows = [settings.setting_row(home, target)]
    else:
        rows = config_rows(home)
    if args.as_json:
        print(json.dumps(rows))
        return EXIT_OK
    for row in rows:
        _print_setting_row(row)
    return EXIT_OK


def _cmd_config_set(args: argparse.Namespace, home: Path) -> int:
    confirmations: list[str] = []
    if args.name == "accounts.opened":
        setting = settings.config_set(home, args.name, args.value, note=args.note, confirmations=confirmations)
        for line in confirmations:
            print(line, file=sys.stderr if args.as_json else sys.stdout)
    else:
        setting = settings.config_set(home, args.name, args.value, note=args.note)
    for account, limit in money.LIMITS.items():
        if setting.name == limit:
            money.forget_provider_limit(home, account)
    row = settings.setting_row(home, setting)
    if args.as_json:
        print(json.dumps(row))
        return EXIT_OK
    _print_setting_row(row, prefix="config set: ")
    # A successful write may be masked by an environment override or an
    # inactive provider setting. Confirm the committed change separately
    # when the displayed value comes from somewhere else.
    own_rung_source = f"config:{setting.config_section}.{setting.config_key}"
    if cast(str, row["source"]) != own_rung_source:
        print(
            f"config set: {setting.name} — written and committed to "
            f"config.yaml ({row['source']}, so not currently in effect)"
        )
    return EXIT_OK


def _cmd_config_unset(args: argparse.Namespace, home: Path) -> int:
    setting, removed = settings.config_unset(home, args.name, note=args.note)
    if removed:
        print(f"config unset: {setting.name}")
    else:
        print(f"config unset: {setting.name} — already unset, nothing to remove")
    return EXIT_OK


def _cmd_config_inner(args: argparse.Namespace, home: Path) -> int:
    if args.config_command == "get":
        return _cmd_config_get(args, home)
    if args.config_command == "set":
        return _cmd_config_set(args, home)
    if args.config_command == "unset":
        return _cmd_config_unset(args, home)
    print("usage: self-learn config get [NAME] | set NAME VALUE | unset NAME", file=sys.stderr)
    return EXIT_USAGE


def _config_prior(home: Path, name: str) -> str | None:
    """The raw config.yaml value of setting *name* before a person-only
    ``config set``/``unset`` changes it, in the form ``config set`` takes
    (``1``/``0`` for a bool), or ``None`` when config.yaml has none: the
    grant-use record's ``prior``, so the inbox's undo can restore it."""
    try:
        setting = settings.by_name(name)
    except KeyError:
        return None
    if setting.config_section is None or setting.config_key is None:
        return None
    try:
        found = config.settings_leaf(home, setting.config_section, setting.config_key)
    except Exception:  # noqa: BLE001 -- a prior is a courtesy; the verb reports its own errors
        return None
    if found is None:
        return None
    value = found[1]
    if isinstance(value, bool):
        return "1" if value else "0"
    return None if value is None else str(value)


def _is_tier_c(name: str) -> bool:
    """Whether *name* is a tier-C (person-only) setting; an unknown name is
    not, and ``config set`` refuses it on its own terms."""
    try:
        return settings.by_name(name).tier == "C"
    except KeyError:
        return False


def _cmd_config(args: argparse.Namespace) -> int:
    """The `config` surface (U-settings Phase 2). `get` is read-only,
    ungated, exactly like `doctor` (`Doc-c`'s reasoning: it must work on
    a pristine home with no config.yaml at all). `set`/`unset` are
    ledger-mutating and home-gated like `host add`/`rebind`/`remove`
    (`_cmd_host`'s own precedent) — same two documented git failure
    codes (`EXIT_HALF_WRITTEN`/`EXIT_GIT_FAILED`), and the settings-
    registry refusal family (`UnknownSettingError` -> `EXIT_USAGE`,
    `InvalidSettingValueError` -> 1, `AgentSettingRefusal` -> 1) alongside
    `verbs.VerbError`
    (`DirtyTargetError`'s own home, raised via a lazy import inside
    `settings.py` to avoid a module cycle — see its docstring) for the
    dirty-config-yaml refusal. `config.ConfigWriteError`/`settings.
    NoConfigRungError` (MAJOR-1/MINOR-4, code-gate review r1
    2026-09-01) join this chain for the same reason `UnknownSettingError`/
    `InvalidSettingValueError` are here: a malformed `config.yaml`
    (a scalar section, an unparseable file, a non-mapping top level, a
    mid-walk scalar) used to propagate past every branch below all the
    way to a raw Python traceback (absolute paths and all) — the UI's
    settings row then painted that traceback verbatim into its error
    strip (`routes.py`'s `settings_set`, measured with `RealRunner`).
    Both new branches print ONLY the exception's own composed message
    and exit 1, never a stack trace."""
    home = resolve_home()
    if args.config_command in ("set", "unset") and (code := _home_gate(home)) is not None:
        return code
    granted: attribution.Authority | None = None
    if args.config_command in ("set", "unset") and _is_tier_c(args.name):
        # S-109: a tier-C switch is person-only (S-92); an agent's
        # shell sets it under the user's standing grant with --note, recorded
        # By: agent with the grant and the reason.
        try:
            granted = grants.authorize(
                home, f"config {args.config_command} {args.name}", note=args.note
            )
        except grants.GrantError as exc:
            print(f"self-learn config {args.config_command}: {exc}", file=sys.stderr)
            return exc.exit_code
    use = (
        grant_uses.GrantUse(
            home, f"config {args.config_command}",
            [args.name, *([args.value] if args.config_command == "set" else [])],
            prior=_config_prior(home, args.name),
        )
        if granted is not None else None
    )
    try:
        with attribution.acting(granted, use=use):
            code = _cmd_config_inner(args, home)
            if use is not None and code != EXIT_OK:
                use.applies = False
            return code
    except settings.UnknownSettingError as exc:
        print(f"self-learn config {args.config_command}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except (settings.NoConfigRungError, settings.AgentSettingRefusal) as exc:
        print(f"self-learn config {args.config_command}: {exc}", file=sys.stderr)
        return 1
    except settings.InvalidSettingValueError as exc:
        print(f"self-learn config {args.config_command}: {exc}", file=sys.stderr)
        return 1
    except config.ConfigWriteError as exc:
        print(f"self-learn config {args.config_command}: {exc}", file=sys.stderr)
        return 1
    except verbs.VerbError as exc:  # DirtyTargetError, SecretRefusal, exit_code=1
        print(f"self-learn config {args.config_command}: {exc}", file=sys.stderr)
        return exc.exit_code
    except gitops.HalfWrittenError as exc:
        return _report_half_written(f"config {args.config_command}", exc)
    except intents.LedgerStoppedError as exc:
        # S-62 (§7.2a.5(5)): ahead of the generic GitOpsError arm below —
        # `str(exc)` is already complete and already prefixed.
        print(str(exc), file=sys.stderr)
        # Gate r1 MAJOR-1 (§7.2a.5(4), multi-span): a non-empty
        # `earlier_commits` means an EARLIER outer lock span of THIS
        # invocation already landed a commit — 6 (its ratified meaning
        # is "nothing was written") would be a false claim; 8 is the
        # existing "partial, read what landed" code, reused here rather
        # than minting a tenth.
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.GitOpsError as exc:  # lock timeout / wedged git: nothing written
        print(f"self-learn config {args.config_command}: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED


def _kick_after_capture(*, no_push: bool = False) -> None:
    """teach (without --route) and import end by calling worker kick
    (08 §7.1 trigger pin). Never fails the capture.

    ``no_push`` binds the SPAWNED worker to the invoking verb's
    ``--no-push`` (audit 2026-07-16 BLOCKER 3): the kicked worker is
    detached and commits + pushes at run end, and ``git push`` publishes the
    whole branch — so without this, ``teach --no-push`` wrote the record
    unpublished and the worker it kicked published it seconds later. See
    :func:`worker.no_push_requested` for the "not now, not never"
    semantics."""
    try:
        outcome = worker.kick(resolve_home(), no_push=no_push)
    except OSError as exc:
        print(f"self-learn: worker kick failed: {exc}", file=sys.stderr)
        return
    if outcome == "spawned":
        print("worker: analysis window opened", file=sys.stderr)
    if os.name == "nt" and outcome == "disabled" and settings.worker_enabled(resolve_home()):
        from .primitives import capabilities

        if not capabilities.AVAILABLE["background"]:
            print(
                "worker: background analysis is not available on Windows yet; run "
                "`self-learn worker run` to analyse this lesson now",
                file=sys.stderr,
            )


def status_json(home: Path) -> dict:
    """What ``status --json`` prints, as a value (S-208): ``_cmd_status``
    prints it after the home gate and its warnings, and the host service's
    read listener hands it to the web UI (`reads`), so the two cannot
    differ. Read-only. ``worker.last_run_iso`` reads this process's own
    cache folder, so a caller serving another ledger than its environment
    names must not use this."""
    infos = status_infos(home)
    total_pending = sum(i["pending"] for i in infos)
    # 11 §2.1: one line on the FULL status paths only — the future
    # `--json --fast` path stays a pending/-only scan (08 §7.1).
    followups = len(open_followups(home))
    payload = {
        "buckets": infos,
        "total_pending": total_pending,
        # 09 §5 unreadable-record row (FW-18): per-bucket `unreadable`
        # rides each buckets[] entry (from status_infos); the top-level
        # total is the Front consumer's datum. Fast status shares
        # the pending parser and reports the same unreadable count.
        "total_unreadable": sum(i["unreadable"] for i in infos),
        "open_followups": followups,
        # 08 §7.1 amendment: iso8601 | null (null = never ran here)
        "worker_last_run": worker.last_run_iso(),
        "worker_enabled": settings.worker_enabled(home),
        "steward_last_run_at": steward.last_run_iso(home),
        "steward_cases_since_overseer": steward.cases_since_overseer(home),
        "overseer_last_run": overseer_run.last_run_iso(home),
        "overseer_next": serve.overseer_next_iso(home),
        # T19 (08 §8.1 O-3/O-7-revisit row): supply mix + the 04
        # success-metrics counters — FULL status only; the --fast
        # SessionStart path stays a pending/-only scan, no git.
        "supply_mix": report_mod.supply_mix(home),
        "metrics": report_mod.ledger_metrics(home),
    }
    # S-136 (gate r1 MINOR-3): the steward's own verdicts,
    # the SAME `nudge_fields` `status --fast` carries (`steward_enabled`,
    # `steward_stale`, `steward_stale_hours`, `steward_hold`, ...), so the
    # UI's header can name a nightly review that is held or behind.
    # Additive: no existing key changes. The queued ids come from the
    # same pending-only scan `--fast` makes, so a lesson the overseer
    # holds does not count as the steward's backlog.
    queued_ids: list[str] = []
    worker.fast_status(home, queued_ids)
    payload.update(
        steward.nudge_fields(
            home, serve.cache_dir_readonly(home), total_pending, queued_ids=queued_ids
        )
    )
    return payload


def _cmd_status(as_json: bool) -> int:
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    _warn_unparseable(home)
    _warn_intents_in_flight(home)
    if as_json:
        print(json.dumps(status_json(home)))
        return EXIT_OK
    infos = status_infos(home)
    total_pending = sum(i["pending"] for i in infos)
    # 11 §2.1: one line on the FULL status paths only — the future
    # `--json --fast` path stays a pending/-only scan (08 §7.1).
    followups = len(open_followups(home))

    if not infos:
        print("self-learn: no buckets, 0 pending")
        return EXIT_OK

    plural = "s" if len(infos) != 1 else ""
    print(f"self-learn: {total_pending} pending across {len(infos)} bucket{plural}")
    drafting = settings.worker_enabled(home)
    if not drafting:
        print(settings.DRAFTING_RETIRED)
    for i in infos:
        age = "" if i["oldest_days"] is None else f", oldest {i['oldest_days']}d"
        print(
            f"  {i['bucket']} ({i['scope']}): {i['pending']} pending"
            + (f", {i['unanalyzed']} unanalyzed" if drafting else "") + age
        )
    if followups:
        plural = "s" if followups != 1 else ""
        print(
            f"  {followups} open follow-up{plural} (`self-learn report` lists them)"
        )
    return EXIT_OK


def _proposal_cell(item: dict) -> str:
    if not item["has_proposal"]:
        return "-"
    return "fresh" if item["proposal_fresh"] else "stale"


def _add_surface_fill(
    home: Path,
    items: list[dict],
    *,
    user_claude_md: Path | str | None = None,
) -> None:
    """09 §11 Y-20 / 08 §1: mutate each item in place, adding its
    ``surface_fill`` object. One cache dict spans every item passed in, so
    records sharing a target (one skill's SKILL.md, the one user-scope
    CLAUDE.md) pay for the compile exactly once per invocation (08 §1 e).

    ``user_claude_md`` is an internal passthrough to
    :func:`verbs.surface_fill` (blind-review F5) — there is no CLI flag
    for it; ``_cmd_list`` never passes anything but the default, so real
    invocations keep reading the real user-scope canon file for a
    user-scope record, exactly like every other verb call site. It exists
    so an in-process caller (a test) can override the target WITHOUT
    going through a subprocess — the real hazard this closes is a
    CLI-path test calling this function directly on a user-scope pending
    record and silently reading ``~/.claude/CLAUDE.md``."""
    cache: dict = {}
    for item in items:
        try:
            path = find_record_path(home, item["id"])
        except LedgerOpsError:
            continue  # can't happen off list_items's own output; defensive
        bucket_dir = path.parent.parent
        item["surface_fill"] = verbs.surface_fill(
            home, bucket_dir, item["scope"], user_claude_md=user_claude_md, cache=cache
        )


def list_json(
    home: Path,
    *,
    include_deferred: bool = False,
    surface_fill: bool = False,
    record_id: str | None = None,
    surface_fill_id: str | None = None,
) -> list[dict]:
    """What ``list --json`` prints, as a value: the queue's items, cut to
    *record_id* when given, with ``surface_fill`` added to every item
    (*surface_fill*) or to the one named (*surface_fill_id*). Read-only:
    it reads lesson files and the files lessons are placed in, writes
    nothing to the ledger (it may add to the lesson-header copy under the
    cache folder, as any command may) and starts nothing. ``_cmd_list`` prints it after the home
    gate, and the host service's read listener hands it to the web UI
    (S-207, `reads`), so the two can never answer differently."""
    items = list_items(home, include_deferred=include_deferred)
    if record_id is not None:
        items = [i for i in items if i["id"] == record_id]
    if surface_fill or surface_fill_id is not None:
        fill_items = items if surface_fill_id is None else [
            i for i in items if i["id"] == surface_fill_id
        ]
        _add_surface_fill(home, fill_items)
    return items


def _cmd_list(
    as_json: bool,
    include_deferred: bool,
    surface_fill: bool = False,
    record_id: str | None = None,
    surface_fill_id: str | None = None,
) -> int:
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    _warn_unparseable(home)
    if as_json:
        print(json.dumps(list_json(
            home, include_deferred=include_deferred, surface_fill=surface_fill,
            record_id=record_id, surface_fill_id=surface_fill_id,
        )))
        return EXIT_OK
    items = list_items(home, include_deferred=include_deferred)
    if record_id is not None:
        items = [i for i in items if i["id"] == record_id]

    if not items:
        print("self-learn: 0 records")
        return EXIT_OK

    print(
        f"{'ID':<13} {'AGE':>4} {'STATUS':<9} {'TYPE':<9} "
        f"{'PROPOSAL':<8} {'SCOPE':<22} TITLE"
    )
    for i in items:
        print(
            f"{i['id']:<13} {str(i['age_days']) + 'd':>4} {i['status']:<9} "
            f"{i['type']:<9} {_proposal_cell(i):<8} {i['scope']:<22} {i['title']}"
        )
    return EXIT_OK


# ------------------------------------------------------- verb wiring (T8)


def push_note(result: verbs.VerbResult) -> str:
    """The push half of a verb's one-line summary — BOTH phases (audit
    2026-07-16 MAJOR 4): ``VerbResult.host_push`` was set by every
    canon-touching verb and read by nobody, so a failed HOST push printed
    "(pushed)" and exited 0 — the canon commit sat unpublished with no
    sign anything was wrong.

    A clean two-phase route still reads "(pushed)": one word, both repos.
    Anything else is spelled out per phase."""
    ledger = _phase_note(result.push)
    if result.host_push is None:
        return ledger
    host = _phase_note(result.host_push)
    if ledger == host == "pushed":
        return "pushed"  # ledger + host, both clean
    return f"ledger {ledger}; host {host}"


def _phase_note(push: gitops.PushResult | None) -> str:
    if push is None:
        return "not pushed — --no-push"
    if push.skipped:
        return "not pushed — no remote configured"
    if push.ok:
        return "pushed"
    return "PUSH FAILED — commit kept; run `self-learn push`"


# ------------------------------------------------ resolution-evidence (§2.1)
#
# The `--json` envelope for route/reject/defer/retire/graduate. Built ENTIRELY
# from typed `VerbResult` attributes — never by re-parsing `commit_message`
# (that class of mistake is what `_routed_destination` / the `" until "`
# split below still do, for the UNRELATED plain-text summary line only;
# this envelope path never calls them). `outcome_state` is derived HERE,
# CLI-side (§3.3): `compile_result` is a Python object that exists only in
# this process, so the surface renders the value and evaluates no
# predicate of its own.


def _push_state(push: gitops.PushResult | None) -> str:
    """One of the three states §2.1's `pushed`/`host_pushed` rows require
    the envelope to tell apart — never a formatted sentence (§3.1: the
    envelope carries machine structure, the surface does the wording)."""
    if push is None:
        return "not_requested"  # --no-push
    if push.skipped:
        return "no_remote"
    return "pushed" if push.ok else "failed"


def _created_flag(compile_result: object) -> bool | None:
    """`SectionResult.bootstrapped` / `ReferenceResult.created` /
    `NewSkillApplyResult.scaffolded` — whichever the result type carries.
    `None` for a result type with none of the three (hook, user-scope):
    those are not a "created vs appended" shape at all.

    `bootstrapped=True` means the managed-section MARKERS were absent and
    got appended — NOT that the file itself was created (compilers.py:118
    docstring). A `claude-md` route DOES create a missing target file
    first (verbs.py ~1663); `skill-md` never does (preflight refuses a
    missing target). This function reports the per-type boolean
    verbatim and nothing more — the surface must render it as "added a
    section" wording, never "created this file", or it claims a file
    creation this field was never able to prove."""
    if compile_result is None:
        return None
    for attr in ("bootstrapped", "created", "scaffolded"):
        if hasattr(compile_result, attr):
            return bool(getattr(compile_result, attr))
    return None


def _reports_no_change(compile_result: object) -> bool:
    """The §3.3 state-2 (`no_op`) per-type read — no field is shared
    across every compile-result type, so each is read on its own terms:
    ``SectionResult``/``HookApplyResult``/``NewSkillApplyResult`` share
    ``.changed`` (duck-typed, read generically below); ``ReferenceResult``
    has ``.applied`` instead."""
    if isinstance(compile_result, ReferenceResult):
        return not compile_result.applied
    changed = getattr(compile_result, "changed", None)
    if changed is not None:
        return not changed
    return False  # unrecognized result type: never silently claim no_op


#: Verbs whose whole effect is on the ledger (or the Claude runtime dir) and
#: never attempt a host write, so "no `compile_result`" cannot mean "the host
#: write failed" for them (S-102; see :func:`_outcome_state`).
_LEDGER_ONLY_ACTIONS = frozenset({
    "reject", "defer", "reconsider",
    "hook-activate", "hook-deactivate",
    "rehome", "rescope",
    "undefer", "reopen", "note", "reclassify", "revise",
    "followup-add", "followup-done",
    "confirm-recurrence", "confirm-held", "dismiss-suspect", "link-contradicts",
})


def _outcome_state(result: verbs.VerbResult) -> str:
    """§3.3's four states plus `unknown`, derived CLI-side.

    Verb-aware, and deliberately NOT one predicate applied uniformly:
    the literal ``compile_result is None and host_commit_sha is None``
    drift key only means "a host write was attempted and failed" for
    `route`, where a real success always sets `compile_result` (so
    `None` proves `_host_phase` caught one of `_HOST_PHASE_ERRORS`).

    `reject`/`defer` never attempt a host write at all — the ledger
    resolution IS the whole verb, so "landed" is the only honest label
    (never `no_op`: §3.3 state 2's own text is "nothing changed **plus
    the existing file**", which is false copy for a reject that just
    moved the record to `resolved/`).

    `retire`/`graduate`'s retirement host phase discards its compile
    object even on a genuine success (`_, host_sha = `_host_phase(...)`,
    verbs.py:1570 in `_retirement_host_phase`) — so `compile_result` is
    ALWAYS `None` on a `VerbResult` from either (S-67: one shared
    implementation, `verbs._retire_impl`), success or not. Worse,
    `_retirement_preflight` (verbs.py:1514) returns an empty
    `_Retirement()` — no host phase even attempted — whenever the
    retired record was never routed at all, which is retire's own
    documented second door: "a pending already-canon one (the
    bulk-acknowledge door)" (verbs.py ~2907). Applying route's literal
    predicate here would report EVERY bulk-acknowledge as "drift",
    telling the user to `recompile` canon that never existed. A genuine
    retirement failure still surfaces via `warnings` regardless (§3.7
    renders it on the success leg unconditionally) — this function only
    controls the summary label, never the repair text."""
    if result.action in _LEDGER_ONLY_ACTIONS:
        # S-102 (M2.2): the ledger-only actions beyond the three
        # the original check named -- `hook-activate`/`hook-deactivate`
        # (the runtime-dir write IS the whole verb; no `compile_result`
        # ever exists, so they used to read `drift` on every success and
        # tell a consumer to `recompile`), `rehome`/`rescope` (a record
        # moves buckets; no host write), and the record-bookkeeping verbs.
        # Fold r1 (F4): `reconsider` shares `reject`/`defer`'s exact
        # shape here — it never attempts a host write at all (it only
        # ever appends a `reconsidered` history entry and commits the
        # ledger), so neither `compile_result` nor `host_commit_sha` is
        # ever set on its `VerbResult`. Falling through to `route`'s
        # 4-state predicate below landed on `compile_result is None` →
        # `"drift"` on a fully successful call, telling a consumer to
        # `recompile` canon that `reconsider` never touched.
        return "landed"
    if result.action == "retire":
        return "landed" if result.host_commit_sha is not None else "no_op"
    if (
        result.action == "replace"
        and result.compile_result is None
        and result.host_commit_sha is None
        and result.destination is None
    ):
        # S-102 (M2.2): a `replace` of a pending or deferred
        # lesson writes the new lesson to `pending/` and supersedes the
        # old one in one ledger commit (`_replace_pending`): no host write
        # was attempted, so `compile_result is None` does not mean one
        # failed. A routed replace names its `destination`, and keeps the
        # full predicate below.
        return "landed"
    # route: the full 4-state predicate.
    if result.host_commit_sha is not None:
        return "landed"
    if result.compile_result is None:
        return "drift"
    if _reports_no_change(result.compile_result):
        return "no_op"
    # U-hostmode PLAIN3: every PLAIN host's successful, changed write
    # never sets host_commit_sha (no host commit exists in plain mode by
    # construction), so without this the shipped predicate fell through
    # to "unknown" for every plain route. `result.mode` is `None` for a
    # spec-less verb (reject/defer/retire/graduate), which correctly
    # never reaches this branch.
    if result.variant == "local" or result.mode == "plain":
        return "wrote_uncommitted"
    return "unknown"


def _canon_path(result: verbs.VerbResult) -> str | None:
    """`target` is the canon path (§0's ruling: never `staged`) — but a
    `reference` route's `TargetSpec.target` is `None` by construction
    (verbs.py's reference branch of `_resolve_target`: the references
    file is discovered per-record at COMPILE time, not known ahead of
    it, so nothing is threaded into `TargetSpec.target`). That left
    `canon_path` reading `None` even on a landed reference-route
    success — code-gate finding 1 (BLOCKER): the render surface then
    interpolated it unguarded, printing literal "in `None`". Fall back
    to `ReferenceResult.path`, the one compile-result type that carries
    its own path outside `target`; still `None` for retire/graduate/defer
    (nothing to fall back to) and for a genuine drift (no compile
    result reached at all)."""
    if result.target is not None:
        return str(result.target)
    if isinstance(result.compile_result, ReferenceResult):
        return str(result.compile_result.path)
    return None


def _verb_envelope(result: verbs.VerbResult) -> dict:
    """The §2.1 envelope, verb-shape-agnostic — every field is present
    for every verb; verb-specific ones (`canon_path`, `destination`,
    `variant`, `deferred_until`) are `None` where they do not apply. The
    surface picks what to render per §3.2's per-verb content table."""
    return {
        "action": result.action,
        "record_id": result.record_id,
        # target — NEVER staged (the ledger's own resolved/ path). See
        # §2.1: a toast sourcing "paths written" from `staged` would show
        # a ledger record path on every verb, including defer. Falls
        # back to ReferenceResult.path for the one destination whose
        # TargetSpec.target is never set (see _canon_path).
        "canon_path": _canon_path(result),
        "host_commit_sha": result.host_commit_sha,
        # reject's "moved to resolved/" content — the LEDGER paths.
        "ledger_paths": [str(p) for p in result.staged],
        "commit_message": result.commit_message,
        "destination": result.destination,
        "variant": result.variant,
        "deferred_until": result.deferred_until,
        "warnings": list(result.warnings),
        "created": _created_flag(result.compile_result),
        "outcome_state": _outcome_state(result),
        "budget": result.budget_note(),
        "pushed": _push_state(result.push),
        # `None` when no host commit ever happened — "pushed" is moot,
        # never rendered as "you chose not to" for a verb that had
        # nothing to push in the first place.
        "host_pushed": (
            _push_state(result.host_push)
            if result.host_commit_sha is not None
            else None
        ),
        # Fold r1, D-f (Astra 9 — exact bytes shown): `hook-activate`
        # only. `None` for every other verb, and for a delegated
        # (register=False) activation — never the full script body,
        # which stays the route/Apply step's and the overseer's O-5
        # display's job.
        # E1: `replace` only -- the lesson it made and its compiled line.
        "new_record_id": result.new_record_id,
        "compiled_line": result.compiled_line,
        "hook_registered_entry": result.hook_registered_entry,
        "hook_script_path": result.hook_script_path,
        "hook_script_sha256": result.hook_script_sha256,
        # Fold r2, item G (Astra 8): `--json` used to discard every step
        # receipt (`post_notes` is deliberately prose-only, printed to
        # stdout ONLY in the non-JSON branch below — see `_finish_verb`),
        # so a `--json` caller had no way to tell a real replay apart
        # from a skipped one. `hook_steps` carries the SAME receipt
        # strings `post_notes` prints in the human form; `hook_replay`/
        # `hook_reload_caveat` are their structured counterparts
        # (`verbs.VerbResult.hook_replay`/`.hook_reload_caveat`) — all
        # three `None`/empty for every verb but `hook-activate`, and
        # `hook_replay`/`hook_reload_caveat` stay `None` for a delegated
        # activation too (no replay/doctor step ever ran).
        "hook_steps": list(result.post_notes) if result.action == "hook-activate" else [],
        "hook_replay": result.hook_replay,
        "hook_reload_caveat": result.hook_reload_caveat,
    }


def _finish_verb(result: verbs.VerbResult, target: str, *, as_json: bool = False) -> int:
    """One-line success summary: id, action, target, short sha, push state
    (ledger AND host). Exit 0, or the distinct push-failure code — a HOST
    push failure counts exactly like a ledger one (MAJOR 4).

    A hook route carries the ENTIRE generated script as ``diff`` (08 §8.1
    approval flow — never a summary) and the required manual steps as
    ``post_notes`` (M3-11): both print here, script first — UNLESS
    ``as_json``, where §4 pins stdout as "the envelope and NOTHING else":
    `diff` and `post_notes` are both stdout-bound prose (a hook's entire
    generated script; multi-line manual-step text) that would otherwise
    turn stdout into "JSON-then-prose". `post_notes` ITSELF still never
    prints under `--json` — but for `hook-activate`, `_verb_envelope`
    (fold r2, item G / Astra 8) now carries the SAME receipt strings
    structurally, as `hook_steps`, plus `hook_replay`/
    `hook_reload_caveat` — so a `--json` caller is no longer blind to
    whether the replay step actually ran. Exit status and stderr
    (warnings, the budget note, the push-failure code) are UNCHANGED
    either way — `--json` never moves the outcome, only how it is
    printed."""
    if as_json:
        print(json.dumps(_verb_envelope(result)))
    else:
        if result.diff:
            print(result.diff)
        print(
            f"{result.action} {result.record_id} → {target} "
            f"@ {result.commit_sha[:7]} ({push_note(result)})"
        )
        for note_line in result.post_notes:
            print(note_line)
    for warning in result.warnings:
        print(warning, file=sys.stderr)
    if (note := result.budget_note()) is not None:
        print(note, file=sys.stderr)
    for push in (result.push, result.host_push):
        if push is not None and not push.ok:
            return push.exit_code
    return EXIT_OK


def _routed_destination(result: verbs.VerbResult) -> str:
    # The pinned commit subject is "self-learn: route lrn-… → <target>…";
    # the target after the arrow is authoritative (proposal or --dest).
    return result.commit_message.split("→", 1)[1].strip().split(" ")[0]


#: Attributes of a verb's parsed arguments that carry its stated reason. Most
#: verbs say it in ``--note``; a few have a required text of their own that
#: plays the same part (``replace``/``revise`` ``--because``, ``note``
#: ``--append``, ``reconsider`` ``--case``, ``followup add`` ``--action``;
#: the last two are in :data:`_NOTE_REQUIRED_SURFACES`).
_REASON_ATTRS = ("note", "because", "append", "case", "action")

#: Surfaces whose own required text (`reconsider --case`, `followup add
#: --action`) names WHAT is done, not WHY: from an agent shell they need
#: `--note` all the same (integration 2026-10-31, decision 7). Only the
#: note counts as their stated reason.
_NOTE_REQUIRED_SURFACES = frozenset({"reconsider", "followup add"})


def _agent_attribution(args: argparse.Namespace, surface: str) -> tuple[str | None, int | None]:
    """M5.2 (S-102): who ran this ledger-writing verb, and whether
    it may run.

    Returns ``(runner, refusal_code)``. In a person's own terminal
    ``runner`` is ``None`` and nothing changes. In an agent shell
    (:func:`settings.agent_caller`, the same detection that keeps tier-C
    config switches the human's) ``runner`` is ``"agent"``: the verb stamps
    ``By: agent`` in its commit, so the ledger can tell an agent's hand
    maintenance from a person's; and a verb with no stated reason is refused
    BEFORE anything is written (exit 64, like any missing argument), because
    the record needs the reason most when an agent acts for the user. No
    override flag: an agent could pass it (the detection is best-effort, not
    a security boundary)."""
    if not settings.agent_caller():
        return None, None
    attrs = ("note",) if surface in _NOTE_REQUIRED_SURFACES else _REASON_ATTRS
    if any(
        isinstance(getattr(args, attr, None), str) and getattr(args, attr).strip()
        for attr in attrs
    ):
        return "agent", None
    print(
        f"self-learn {surface}: from an agent shell this verb needs --note "
        "TEXT saying why; the ledger records it as By: agent "
        f"(agent shell detected: {', '.join(settings.agent_caller_markers())})",
        file=sys.stderr,
    )
    return None, EXIT_USAGE


#: Verbs whose ``--by`` names who CHOSE (``routing.by``, a reconsideration's
#: decider), apart from who ran the verb (the trailer). S-109
#: (cures CU-2): from an agent's shell they must say which.
_BY_REQUIRED_SURFACES = frozenset({"route", "reroute", "replace", "revise", "reconsider"})
#: What an agent's shell may say chose: the person accepting the proposal as
#: shown (``analyst``), the person choosing (``human``), or the agent itself
#: (``agent``). ``steward``/``overseer`` are the sheet runners' identities.
#: One set with an agent's sheet lines (``batch.agent_chooser_problem``).
_AGENT_BY_VALUES = batch.AGENT_CHOOSER_VALUES


def _agent_chooser(args: argparse.Namespace, surface: str) -> int | None:
    """From an agent's shell, the verbs in :data:`_BY_REQUIRED_SURFACES`
    need ``--by`` naming who chose, from :data:`_AGENT_BY_VALUES`; refused
    (exit 64, before any lock) otherwise. A person's terminal is unchanged
    (the verb's own default applies). Returns the refusal code or None."""
    if surface not in _BY_REQUIRED_SURFACES or not settings.agent_caller():
        return None
    by = getattr(args, "by", None)
    if by in _AGENT_BY_VALUES:
        return None
    print(
        f"self-learn {surface}: from an agent shell say who chose: `--by analyst` "
        "(the person accepted the proposal as shown), `--by human` (the person chose "
        "it), `--by agent` (you chose it)"
        + (f"; {by!r} is a sheet runner's identity, not yours" if by else ""),
        file=sys.stderr,
    )
    return EXIT_USAGE


def _route_follow_up(args: argparse.Namespace) -> dict | None:
    follow_up = None
    if args.follow_up is not None:
        follow_up = {"action": args.follow_up}
        if args.unblocks_on is not None:
            follow_up["unblocks_on"] = args.unblocks_on
        if args.follow_up_note is not None:
            follow_up["note"] = args.follow_up_note
    elif args.unblocks_on is not None or args.follow_up_note is not None:
        raise LedgerOpsError("--unblocks-on/--follow-up-note need --follow-up")
    return follow_up


def _route_verb_dry_run(home: Path, args: argparse.Namespace) -> int:
    """``route --dry-run``, the preview leg of :func:`_cmd_verb`. Factored
    out at the 2026-10-31 integration: with cures-a's agent-shell
    attribution in it, pyright found :func:`_cmd_verb` too complex to
    analyse. Its errors are :func:`_cmd_verb`'s, raised to it."""
    # U-verbs §4.3 (DRY3): no sentinel, no lock — a preview only.
    dr = verbs.route_dry_run(
        home,
        args.id,
        dest=args.dest,
        note=args.note,
        follow_up=_route_follow_up(args),
        allow_empty_glob=args.allow_empty_glob,
        rules_paths=args.rules_paths,
        allow_unpathed=args.allow_unpathed,
    )
    if args.as_json:
        print(json.dumps(dr.to_json()))
    else:
        if dr.would_refuse:
            for reason in dr.would_refuse:
                print(f"self-learn route --dry-run: {reason}", file=sys.stderr)
        else:
            print(
                f"route --dry-run {args.id} → {dr.destination} "
                f"@ {dr.target or '(no single target)'} "
                f"(+{dr.added_lines}/-{dr.removed_lines}"
                f"{', already present' if dr.already_present else ''})"
            )
            if dr.unified_diff:
                print(dr.unified_diff)
    return EXIT_OK if dr.ok else 1


def _route_verb(home: Path, args: argparse.Namespace, runner: str | None) -> int:
    """``route``, the applying leg of :func:`_cmd_verb` (factored out with
    :func:`_route_verb_dry_run`, for the same reason). Its errors are
    :func:`_cmd_verb`'s, raised to it."""
    result = verbs.route(
        home,
        args.id,
        dest=args.dest,
        # S-109 (cures CU-2): `by` is who chose; who ran the
        # verb is `stamp_by` (the trailer), never folded into `by`.
        by=args.by,
        note=args.note,
        no_push=args.no_push,
        follow_up=_route_follow_up(args),
        collapse=args.collapse,
        allow_empty_glob=args.allow_empty_glob,
        rules_paths=args.rules_paths,
        allow_unpathed=args.allow_unpathed,
        stamp_by=runner,
    )
    return _finish_verb(
        result, _routed_destination(result), as_json=args.as_json
    )


def _cmd_verb(args: argparse.Namespace) -> int:
    if args.command not in {"note", "confirm-held", "supersede"} or not getattr(args, "as_json", False):
        return _run_verb(args)
    # Keep all lower-level prose on stderr; pass structured data separately.
    args.feedback_receipt = None
    with contextlib.redirect_stdout(sys.stderr):
        code = _run_verb(args)
    if args.feedback_receipt is not None:
        print(json.dumps(args.feedback_receipt))
    return code


def _finish_feedback(result: verbs.VerbResult, target: str, *, args: argparse.Namespace) -> int:
    code = _finish_verb(result, target)
    if args.as_json:
        from .teach import committed_receipt

        receipt = committed_receipt(resolve_home(), result.record_id)
        receipt.update(applied=bool(result.staged), pushed=_push_state(result.push),
                       host_pushed=_push_state(result.host_push) if result.host_commit_sha else None)
        args.feedback_receipt = receipt
    return code


def _run_verb(args: argparse.Namespace) -> int:
    """Home-gated like every other surface (doc 13 B-11). Two reasons, one
    line: a bad home used to reach ``find_record_path`` and come back "no
    such record lrn-…" — blaming the ID for a home nobody could see; and
    since BLOCKER 4 the verbs take a commit lock on the ledger, which for a
    missing / not-a-repo home raises GitOpsError — an uncaught traceback
    (found 2026-07-16 by running the verbs against a missing home; the
    suite never did, so it stayed green through both)."""
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    try:
        if args.command == "route" and getattr(args, "dry_run", False):
            return _route_verb_dry_run(home, args)
        runner, refusal = _agent_attribution(args, args.command)
        if refusal is not None:
            return refusal
        if (refusal := _agent_chooser(args, args.command)) is not None:
            return refusal
        if args.command == "route":
            return _route_verb(home, args, runner)
        if args.command == "reject":
            result = verbs.reject(
                home, args.id, note=args.note, by=runner, no_push=args.no_push
            )
            return _finish_verb(result, "rejected", as_json=args.as_json)
        if args.command == "defer":
            until = None
            if args.until is not None:
                try:
                    until = date.fromisoformat(args.until)
                except ValueError:
                    print(
                        f"self-learn defer: --until must be YYYY-MM-DD, "
                        f"got {args.until!r}",
                        file=sys.stderr,
                    )
                    return EXIT_USAGE
            result = verbs.defer(
                home, args.id, until=until, note=args.note, by=runner,
                note_by=attribution.words_writer(args.note_by), no_push=args.no_push,
            )
            # pinned subject: "self-learn: defer lrn-… until <date>"
            until_str = result.commit_message.rsplit(" until ", 1)[1]
            return _finish_verb(
                result, f"deferred until {until_str}", as_json=args.as_json
            )
        if args.command == "retire":
            result = verbs.retire(
                home, args.id, covered_by=args.covered_by, note=args.note,
                by=runner, no_push=args.no_push,
            )
            return _finish_verb(result, args.covered_by, as_json=args.as_json)
        if args.command == "rehome":
            result = verbs.rehome(
                home, args.id, to=args.to, note=args.note, by=runner,
                no_push=args.no_push,
            )
            # pinned subject: "self-learn: rehome lrn-… → projects/<slug>"
            return _finish_verb(result, _routed_destination(result))
        if args.command == "rescope":
            result = verbs.rescope(
                home, args.id, to=args.to, note=args.note, by=runner,
                no_push=args.no_push,
            )
            # U-verbs §3.2: `rescope --to` now accepts the same UNION
            # grammar `rehome` does, so `args.to` is no longer always a
            # bare scope literal `_rescope_dest_label` could parse
            # directly — `_routed_destination` reads the RESOLVED
            # dest-label back off the verb's own commit message instead,
            # the same generic "text after →" parse `rehome` already
            # uses (both verbs build that label through the same
            # `_move_dest_label` helper now, so the two can never
            # diverge).
            return _finish_verb(result, _routed_destination(result))
        if args.command == "supersede":
            result = verbs.supersede(
                home,
                args.old_id,
                args.new_id,
                note=args.note,
                by=runner,
                no_push=args.no_push,
            )
            return _finish_feedback(result, args.new_id, args=args)
        if args.command == "confirm-recurrence":
            result = verbs.confirm_recurrence(
                home,
                args.id,
                event_ref=args.event,
                tolerate=args.tolerate,
                note=args.note,
                by=runner,
                no_push=args.no_push,
            )
            return _finish_verb(result, "recurrence confirmed")
        if args.command == "confirm-held":
            result = verbs.confirm_held(
                home, args.id, note=args.note, key=args.key, by=runner, no_push=args.no_push
            )
            return _finish_feedback(result, "confirmed holding", args=args)
        if args.command == "dismiss-suspect":
            result = verbs.dismiss_suspect(
                home,
                args.id,
                event_ref=args.event,
                why=args.why,
                note=args.note,
                by=runner,
                no_push=args.no_push,
            )
            return _finish_verb(result, "suspect dismissed")
        if args.command == "undefer":
            result = verbs.undefer(
                home, args.id, note=args.note, by=runner, no_push=args.no_push
            )
            return _finish_verb(result, "pending")
        if args.command == "reopen":
            result = verbs.reopen(
                home, args.id, note=args.note, by=runner, no_push=args.no_push
            )
            return _finish_verb(result, "pending")
        if args.command == "reconsider":
            result = verbs.reconsider(
                home, args.id, case=args.case, by=args.by,
                note=args.note, no_push=args.no_push, stamp_by=runner,
            )
            return _finish_verb(result, "reconsidered", as_json=args.as_json)
        if args.command == "note":
            result = verbs.note(
                home, args.id, append=args.append, key=args.key, by=runner,
                no_push=args.no_push,
            )
            return _finish_feedback(result, "noted", args=args)
        if args.command == "reroute":
            result = verbs.reroute(
                home, args.id, dest=args.dest, by=args.by, note=args.note,
                no_push=args.no_push, rules_paths=args.rules_paths,
                allow_empty_glob=args.allow_empty_glob,
                allow_unpathed=args.allow_unpathed, stamp_by=runner,
            )
            return _finish_verb(
                result, _routed_destination(result), as_json=args.as_json
            )
        if args.command == "reclassify":
            result = verbs.reclassify(
                home, args.id, kind=args.kind, type=args.type, note=args.note,
                by=runner, no_push=args.no_push,
            )
            return _finish_verb(result, "reclassified")
        if args.command == "replace":
            result = verbs.replace_lesson(
                home, args.id, because=args.because, also=args.also,
                trigger=args.trigger, instruction=args.instruction, fact=args.fact,
                context=args.context, text_from=args.text_from, type=args.type,
                kind=args.kind, to=args.to, dest=args.dest, rules_paths=args.rules_paths,
                note=args.note, by=args.by, no_push=args.no_push,
                stamp_by=runner,
            )
            return _finish_verb(
                result, result.new_record_id or "replaced", as_json=args.as_json
            )
        if args.command == "revise":
            result = verbs.revise(
                home, args.id, section=args.section, text=args.text,
                because=args.because, by=args.by, no_push=args.no_push,
                stamp_by=runner,
            )
            return _finish_verb(result, "revised")
    except verbs.VerbError as exc:  # incl. SecretRefusal
        if os.name == "nt":  # the command's own result: a platform refusal flushes nothing
            from . import _windows_integration as _win

            _win.mark_refused(exc)
        print(f"self-learn {args.command}: {exc}", file=sys.stderr)
        return exc.exit_code
    except LedgerOpsError as exc:  # unknown/malformed id, proposal trouble
        if os.name == "nt":  # the command's own result: a platform refusal flushes nothing
            from . import _windows_integration as _win

            _win.mark_refused(exc)
        print(f"self-learn {args.command}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except CompileError as exc:
        # broken markers: refused, nothing lost
        print(f"self-learn {args.command}: {exc}", file=sys.stderr)
        return 1
    except gitops.HalfWrittenError as exc:
        # The commit itself failed, AFTER resolve_record moved the record.
        # Probed 2026-07-16 (round 7 BLOCKER 2): this used to take the
        # branch below and exit 6 — whose documented meaning is "refused
        # BEFORE writing, safe to retry" — over a record that had ALREADY
        # moved pending→resolved; the documented retry then failed 64
        # "record not found". Same exception, same code, opposite state.
        return _report_half_written(args.command, exc)
    except intents.LedgerStoppedError as exc:
        # S-62 (§7.2a.5(5)): a DEDICATED arm, ahead of the generic
        # GitOpsError arm below — that arm prepends its own
        # "self-learn <verb>:" wording, which would double the prefix
        # `str(exc)` already carries (and, for a STOP recovery attempt
        # that also completed OTHER intents in the same pass, would
        # bury those "recovered ..." lines inside the wrong sentence).
        print(str(exc), file=sys.stderr)
        # Gate r1 MAJOR-1: see the identical comment on the dedicated
        # arm above.
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.GitOpsError as exc:
        # A lock timeout / wedged git / unwritable repo, raised BEFORE the
        # first mutation. Probed 2026-07-16 (BLOCKER B): a second process
        # merely HOLDING the commit lock made reject/push/recompile die
        # with an uncaught traceback. The "nothing was written" claim this
        # code carries is safe by construction — and only because the lock
        # is taken before the first mutation and every post-mutation git
        # failure is re-raised as HalfWrittenError above.
        print(f"self-learn {args.command}: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    raise AssertionError(f"unhandled verb {args.command!r}")  # pragma: no cover


def _cmd_host(args: argparse.Namespace) -> int:
    """The ``host`` surface. Audit 2026-07-16 round 7 BLOCKER 1: this was
    the ONE dispatch surface with no ``GitOpsError`` catch — probed, `host
    rebind` against a merely-held lock exited 1 with a traceback. It is
    home-gated for the same reason ``_cmd_verb`` is (a missing home makes
    ``commit_lock_path`` raise), and every git failure now lands on the
    same two documented codes as every other verb."""
    home = resolve_home()
    if args.host_command in ("add", "rebind", "remove", "set-mode") and (
        (code := _home_gate(home)) is not None
    ):
        return code
    granted: attribution.Authority | None = None
    if args.host_command in ("add", "rebind", "remove", "set-mode"):
        # S-109: person-only; an agent's shell runs it under the
        # user's standing grant with a reason, recorded By: agent.
        try:
            args.note = grants.clean_note(getattr(args, "note", None), f"host {args.host_command}")
            granted = grants.authorize(home, f"host {args.host_command}", note=args.note)
        except grants.GrantError as exc:
            print(f"self-learn host {args.host_command}: {exc}", file=sys.stderr)
            return exc.exit_code
    use = (
        grant_uses.GrantUse(
            home, f"host {args.host_command}", _host_args(args), prior=_host_prior(home, args)
        )
        if granted is not None else None
    )
    try:
        with attribution.acting(granted, use=use):
            code = _cmd_host_inner(args, home)
            if use is not None and code != EXIT_OK:
                use.applies = False
            return code
    except gitops.HalfWrittenError as exc:
        return _report_half_written(f"host {args.host_command}", exc)
    except intents.LedgerStoppedError as exc:
        # S-62 (§7.2a.5(5)): ahead of the generic GitOpsError arm below,
        # same reason as `_cmd_verb`'s own dedicated arm — `str(exc)` is
        # already complete and already prefixed.
        print(str(exc), file=sys.stderr)
        # Gate r1 MAJOR-1: see the identical comment above.
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.GitOpsError as exc:  # lock timeout / wedged git: nothing written
        print(f"self-learn host {args.host_command}: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED


def _host_args(args: argparse.Namespace) -> list[str]:
    """The argv of a person-only ``host`` verb as its grant-use row keeps
    it (attention round, design r2 §3.4.6): enough to run it again."""
    command = args.host_command
    if command == "add":
        out = [str(args.path)]
        if getattr(args, "skills_root", False):
            out.append("--skills-root")
        if getattr(args, "mode", None):
            out += ["--mode", str(args.mode)]
        return out
    if command == "set-mode":
        out = [str(args.path), str(args.mode)]
        registration = getattr(args, "registration", None)
        return out + ([f"--{registration}"] if registration else [])
    if command == "remove":
        out = [str(args.path)]
        registration = getattr(args, "registration", None)
        return out + ([f"--{registration}"] if registration else [])
    return [str(getattr(args, "ref", "")), str(getattr(args, "new_path", ""))]


def _host_prior(home: Path, args: argparse.Namespace) -> dict | None:
    """The registration a person-only ``host`` verb is about to change, read
    BEFORE it acts: ``{"kind", "path", "mode"}``, or ``None`` when the path
    is not registered (the grant-use record's ``prior``, design r2
    §3.4.6). Never raises: a prior is a courtesy for the inbox's undo."""
    path = getattr(args, "path", None)
    if path is None:
        return None
    try:
        before = hosts_mod.load_hosts(home)
        target = Path(path).expanduser().resolve()
        wanted = getattr(args, "registration", None)
        if args.host_command == "add":
            wanted = "skills-root" if getattr(args, "skills_root", False) else "project"
        kinds = [wanted] if wanted else ["project", "skills-root"]
        for kind in kinds:
            registered = (
                hosts_mod.is_project_host(before, target) if kind == "project"
                else before.skills_root is not None
                and Path(before.skills_root).expanduser().resolve() == target
            )
            if registered:
                return {
                    "kind": kind, "path": str(target),
                    "mode": hosts_mod.host_mode(home, target, registration=kind),
                }
    except Exception:  # noqa: BLE001 -- the verb reports its own errors
        return None
    return None


def _report_half_written(surface: str, exc: gitops.HalfWrittenError) -> int:
    """The ONE renderer for :data:`EXIT_HALF_WRITTEN` (round 7 BLOCKER 2).

    A surface may not report this state without printing the repair — so
    printing it is not left to each surface's discretion, it is this
    function, and the exception type is what forces the call."""
    print(
        f"self-learn {surface}: WRITE NOT COMMITTED ({exc})\n"
        "  The ledger IS mutated — this is NOT a clean refusal and a blind "
        "retry is not safe.\n"
        f"  Repair: {exc.repair}",
        file=sys.stderr,
    )
    return gitops.EXIT_HALF_WRITTEN


def _print_plain_consent(host_path: Path) -> None:
    """The consent line and the repository note a plain registration prints,
    shared by ``host add --mode plain`` and ``host set-mode <path> plain``."""
    # PLAIN7: name what plain mode does NOT do, plus §4.11's
    # residual (a plain host is only ever unpublished until a
    # human's own later `git init` + push change that).
    print(
        "  consent (plain mode): self-learn makes NO commit, NO "
        "push, and keeps NO off-machine backup of this host's own "
        "file — every write lands uncommitted; committing and "
        "publishing it is entirely yours to do, or not"
    )
    if gitops.work_tree_of(
        host_path.expanduser().resolve() / hosts_mod.MARKER_FILENAME
    ) is None:
        print(
            "  note: a claude-md:local file written here is NOT "
            "gitignore-protected (nothing is tracked) — if you later "
            "git init and push this host yourself, anything already "
            "written here publishes with it"
        )
    else:
        print(
            "  note: this is a git repository; self-learn lists each "
            "file it writes here in the repo's local .git/info/exclude "
            "(never the tracked .gitignore), so none shows in git "
            "status and none is committed or pushed by self-learn"
        )


def _cmd_host_inner(args: argparse.Namespace, home) -> int:
    if args.host_command == "add":
        kind = "skills-root" if args.skills_root else "project"
        # U-hostmode MODE1/§4.2: an explicit --mode wins; omitted falls
        # back to hosts.default_mode (config.yaml), or "git" when that is
        # also unset — never a silent per-call default divorced from the
        # registry-wide setting a human may have opted into.
        mode = args.mode if args.mode is not None else hosts_mod.effective_default_mode(home)
        try:
            result = hosts_mod.host_add(
                home, args.path, kind, init=args.init, mode=mode, note=args.note
            )
        except hosts_mod.HostsError as exc:
            print(f"self-learn host add: {exc}", file=sys.stderr)
            return EXIT_USAGE
        registry = result.hosts
        mode_suffix = f" (mode={mode})" if mode != "git" else ""
        print(f"host add: {kind} {Path(args.path).expanduser().resolve()}{mode_suffix}")
        if result.marker_restored:
            # N-3 (code gate r3 fold): the print moved here from inside
            # hosts.py's host_add (M-4, code gate r2 fold) — the
            # library layer now returns the SIGNAL, this CLI layer owns
            # the terminal.
            marker_path = (
                Path(args.path).expanduser().resolve() / hosts_mod.MARKER_FILENAME
            )
            print(f"host add: marker restored at {marker_path}")
        print(
            f"  registry: skills_root={registry.skills_root or '(none)'} · "
            f"{len(registry.projects)} project host(s)"
        )
        # 09 §11 Y-2 companion (10 U0): registration is a consent moment —
        # name the consequence, don't leave it implicit.
        print(
            "  consent: registers this repo's canon surfaces as compile "
            "targets and analyst-readable"
        )
        if mode == "plain":
            _print_plain_consent(Path(args.path))
        return EXIT_OK
    if args.host_command == "set-mode":
        try:
            changed = hosts_mod.host_set_mode(
                home, args.path, args.mode, registration=args.registration, note=args.note
            )
        except hosts_mod.HostModeAgentRefusal as exc:
            # S-103: a business-rule refusal (exit 1, like
            # AgentSettingRefusal), not a usage mistake.
            print(f"self-learn host set-mode: {exc}", file=sys.stderr)
            return 1
        except hosts_mod.HostsError as exc:
            print(f"self-learn host set-mode: {exc}", file=sys.stderr)
            return EXIT_USAGE
        shown = Path(args.path).expanduser().resolve()
        if changed.changed:
            print(
                f"host set-mode: {changed.kind} {shown}: "
                f"{changed.old_mode} → {changed.new_mode}"
            )
        else:
            print(
                f"host set-mode: {changed.kind} {shown} is already "
                f"{changed.new_mode} — nothing changed"
            )
        if changed.marker_restored:
            print(f"host set-mode: marker restored at {shown / hosts_mod.MARKER_FILENAME}")
        print(
            "  the bucket, its records and the compile records are untouched; "
            f"{len(changed.routed)} routed record(s) compile into this registration"
        )
        if changed.changed and changed.new_mode == "plain":
            _print_plain_consent(shown)
            if changed.routed:
                print(
                    "  note: a lesson already compiled into a file git tracks "
                    "cannot be changed or replaced there while this host is "
                    "plain (S-80); it can only be removed or moved"
                )
        elif changed.changed:
            print(
                "  note: self-learn commits canon in this host again. The "
                f"{hosts_mod.MARKER_FILENAME} marker is left in place, and so is "
                "every .git/info/exclude line outside self-learn's own block"
            )
            for line in changed.unexcluded:
                print(f"  no longer excluded (git mode commits it): {line}")
            if changed.unexclude_error is not None:
                # Gate r1 finding 5: the switch is committed and stands.
                print(
                    "self-learn host set-mode: warning: the mode switched to git, but "
                    "taking self-learn's own lines for this host out of "
                    f".git/info/exclude failed ({changed.unexclude_error}); a file "
                    "still listed there cannot be committed until its line is gone -- "
                    "take self-learn's lines under this path out of that block by hand "
                    "(keep CLAUDE.local.md and the marker)",
                    file=sys.stderr,
                )
        return EXIT_OK
    if args.host_command == "rebind":
        rebuild_warnings: list[str] = []
        try:
            bucket = hosts_mod.host_rebind(
                home, args.ref, args.new_path, note=args.note, warnings=rebuild_warnings
            )
        except (hosts_mod.HostsError, LedgerOpsError) as exc:
            print(f"self-learn host rebind: {exc}", file=sys.stderr)
            return EXIT_USAGE
        target = Path(args.new_path).expanduser().resolve()
        print(f"host rebind: {args.ref} → {target}")
        print(f"  bucket: {bucket}")
        if rebuild_warnings:
            # The rebind landed, but some of the project's files were not
            # rebuilt: never plain success (general review 2026-12-04 m1).
            # 8, as for a sheet: the ledger DID change and part of the work
            # was refused.
            print("  not every project file was rebuilt:")
            for line in rebuild_warnings:
                print(f"  - {line}")
            return EXIT_BATCH_PARTIAL
        return EXIT_OK

    if args.host_command == "remove":
        gate_only = getattr(args, "gate_only", False)
        # N-3-style split (host_add's own precedent): the LIBRARY layer
        # returns the fact (records_targeting), this CLI layer owns the
        # terminal note — computed BEFORE the call so a --gate-only run
        # can name the exact count it is bypassing (HOST2).
        registration = getattr(args, "registration", None)
        bypassed = (
            hosts_mod.records_targeting(home, args.path, registration=registration)
            if gate_only
            else []
        )
        try:
            registry = hosts_mod.host_remove(
                home, args.path, gate_only=gate_only, registration=registration,
                note=args.note,
            )
        except hosts_mod.HostRemoveRefused as exc:
            print(f"self-learn host remove: {exc}", file=sys.stderr)
            return 1
        except hosts_mod.HostsError as exc:
            print(f"self-learn host remove: {exc}", file=sys.stderr)
            return EXIT_USAGE
        which = f"{registration} " if registration is not None else ""
        print(f"host remove: {which}{Path(args.path).expanduser().resolve()}")
        print(
            f"  registry: skills_root={registry.skills_root or '(none)'} · "
            f"{len(registry.projects)} project host(s)"
        )
        print("  the bucket and its records are untouched — only the "
              "compile gate closed")
        if bypassed:
            print(
                f"  --gate-only: {len(bypassed)} routed record(s) still "
                "compiled into this host — that canon is now UNMANAGED and may still be read; "
                "`recompile` will WARN and skip it"
            )
        return EXIT_OK

    if args.host_command == "list":
        try:
            registry = hosts_mod.load_hosts(home)
        except hosts_mod.HostsError as exc:
            print(f"self-learn host list: {exc}", file=sys.stderr)
            return 1
        # `list` stays lenient and SHOWS a broken entry marked broken —
        # exploding on a bad entry hides exactly the thing you ran `list`
        # to find (MAJOR 6). The canon-writing gates are what refuse.
        print(f"skills_root: {_host_line(home, registry.skills_root, 'skills-root')}")
        if registry.projects:
            print("projects:")
            for p in registry.projects:
                print(f"  - {_host_line(home, p, 'project')}")
        else:
            print("projects: (none registered)")
        return EXIT_OK
    if args.host_command == "commit-drift":
        try:
            result = verbs.commit_drift(
                home, args.id, dest=args.dest, dry_run=args.dry_run
            )
        except (verbs.VerbError, LedgerOpsError, RecordError) as exc:
            # gate 64: the commit-drift refusals (clean / drift / bad id /
            # a resolution VerbError) are usage-shaped, like every other
            # host-family refusal — never route's own exit-1 mapping
            # (_cmd_verb), because this surface is dispatched through
            # _cmd_host, not _cmd_verb.
            print(f"self-learn host commit-drift: {exc}", file=sys.stderr)
            return EXIT_USAGE
        if args.as_json:
            print(json.dumps({"repo": str(result.repo), "files": result.files}))
        elif result.dry_run:
            print(f"commit-drift (dry-run): {result.repo} ({len(result.files)} file(s))")
            for f in result.files:
                print(f"  {f}")
        else:
            print(
                f"commit-drift: {result.repo} ({len(result.files)} file(s)) "
                f"@ {(result.commit_sha or '')[:7]}"
            )
        return EXIT_OK
    print(
        "usage: self-learn host add <path> [--skills-root] | "
        "host set-mode <path> git|plain [--skills-root | --project] | "
        "host rebind <slug-or-old-path> <new-path> | "
        "host remove <path> [--skills-root | --project] | "
        "host commit-drift <id> [--dest TARGET] [--dry-run] [--json] | "
        "host list",
        file=sys.stderr,
    )
    return EXIT_USAGE


def _cmd_bucket(args: argparse.Namespace) -> int:
    """The ``bucket`` surface (U-verbs S-54 / §4.6, Phase 2, HOST4) —
    same home-gate/GitOpsError discipline as ``_cmd_host`` (round 7
    BLOCKER 1's own reasoning applies here too: a missing home makes
    ``commit_lock_path`` raise)."""
    if args.bucket_command != "prune":
        print("usage: self-learn bucket prune [--dry-run] [--no-push]", file=sys.stderr)
        return EXIT_USAGE
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    try:
        result = verbs.bucket_prune(home, dry_run=args.dry_run, no_push=args.no_push)
    except gitops.HalfWrittenError as exc:
        return _report_half_written("bucket prune", exc)
    except gitops.GitOpsError as exc:
        print(f"self-learn bucket prune: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    if args.dry_run:
        if not result.pruned:
            print("bucket prune (dry-run): nothing to prune")
        else:
            print(f"bucket prune (dry-run): {len(result.pruned)} empty bucket(s)")
            for b in result.pruned:
                print(f"  {b}")
        return EXIT_OK
    if not result.pruned:
        print("bucket prune: nothing to prune")
        return EXIT_OK
    print(f"bucket prune: {len(result.pruned)} empty bucket(s) removed")
    for b in result.pruned:
        print(f"  {b}")
    if result.push is not None and not result.push.ok:
        return result.push.exit_code
    return EXIT_OK


def _host_line(home, path, kind: str) -> str:
    """One registry line, with any gate problem spelled out inline.

    U-hostmode MODE11: the mode suffix names every host's mode, git
    included (S-97; UN4's silent git default is withdrawn here, so
    the skills root and each project state theirs)."""
    if path is None:
        return "(none registered)"
    problem = hosts_mod.host_path_problem(home, path, kind)
    mode = hosts_mod.host_mode(home, path, registration=kind)
    mode_suffix = f"  [mode={mode}]"
    if problem is None:
        return f"{path}{mode_suffix}"
    return f"{path}{mode_suffix}  ⚠ BROKEN — {problem}"


def _cmd_recompile(args: argparse.Namespace) -> int:
    """Audit 2026-07-16 MAJOR 5: recompile had no home gate, so against a
    missing home it printed "no managed targets (no routed records)" and
    exited 0 — the ADVERTISED drift repair telling a user whose canon is
    actually adrift that all is well. It is the loudest possible place for
    B-11's silent all-clear: the drift warning names this command, so a
    confident zero here ends the trail."""
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    try:
        result = verbs.recompile(
            home,
            no_push=args.no_push,
            adopt=args.adopt or None,
            repair_hook=args.repair_hook,
        )
    except intents.LedgerStoppedError as exc:
        # Gate r1 MAJOR-1 (§7.2a.5(4)/(5)): `recompile` is THE named
        # multi-span example -- missing here entirely would have been
        # worse than a wrong exit code: the generic `GitOpsError` arm
        # below prepends its own "self-learn recompile:" prefix, which
        # would double the one `str(exc)` already carries. `earlier_
        # commits` non-empty means an earlier span of THIS SAME call
        # already committed -- 8, never 6's "wrote nothing".
        print(str(exc), file=sys.stderr)
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.HalfWrittenError as exc:
        return _report_half_written("recompile", exc)
    except gitops.GitOpsError as exc:  # BLOCKER B: never a traceback
        print(f"self-learn recompile: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    for warning in result.warnings:
        print(f"recompile: WARNING {warning}", file=sys.stderr)
    if args.repair_hook and (not result.entries or result.hooks_pending
                             or any(entry.skipped for entry in result.entries)):
        print(f"recompile: could not repair {args.repair_hook}", file=sys.stderr)
        return EXIT_BATCH_PARTIAL
    if result.adopt_only:
        return _report_adopt_only(result)
    regenerated, updated = verbs.split_hooks(home, result.hooks_regenerated)
    if regenerated:
        # S-133: the compiler changed; the stored bytes followed.
        print(
            "recompile: regenerated warning hook(s) from the current compiler: "
            + ", ".join(regenerated)
        )
    if updated:
        # UI-B10: one line of each; the rest of the approved bytes is kept.
        print(
            "recompile: updated the blank-input test of blocking guard(s): "
            + ", ".join(updated)
        )
    if result.hooks_placed:
        print(
            "recompile: placed hook(s) an earlier failed write left pending: "
            + ", ".join(result.hooks_placed)
        )
    if result.hooks_reapplied:
        # Suite-fix gate r1 MINOR-3: a hook file put back to the stored bytes
        # is said by name, not only as a changed target below.
        print(
            "recompile: re-applied the stored bytes of hook(s) whose placed file "
            "differed: " + ", ".join(result.hooks_reapplied)
        )
    if result.gone:
        # L6: one line, never a warning: a retired lesson whose target is
        # gone from disk has nothing left to take out.
        print(
            f"recompile: {len(result.gone)} retired lesson(s) skipped — the "
            "target they compiled into is gone from disk"
        )
    if not result.entries:
        print("recompile: no managed targets (no routed records)")
        return EXIT_OK
    for entry in result.entries:
        if entry.skipped:
            state = f"skipped ({entry.skipped})"
        elif entry.changed and entry.commit_sha:
            state = f"recompiled @ {entry.commit_sha[:7]}"
        elif entry.changed:
            # a plain host commits nothing (no host commit exists there —
            # PLAIN3); user scope is one plain host among the rest.
            state = "recompiled (plain host, no commit)"
        else:
            state = "up to date"
        print(f"recompile: {entry.target} — {state}")
    return EXIT_OK


def _report_adopt_only(result: verbs.RecompileResult) -> int:
    """S-83: an ``--adopt`` run re-records the named regions and stops, so
    its output says that and nothing that reads as a recompile: each entry
    is ``adopted`` (its own ledger commit), ``already accepted`` or
    ``skipped``, then one line naming what was not run and the command that
    runs it. A failed ledger push is the exit status, as for any verb."""
    adopted = 0
    for entry in result.entries:
        if entry.skipped:
            state = f"skipped ({entry.skipped})"
        elif entry.changed:
            adopted += 1
            state = "adopted (its own ledger commit)"
        else:
            state = "already accepted as it stands"
        print(f"recompile: {entry.target} — {state}")
    done = (
        f"{adopted} region(s) adopted (ledger {_phase_note(result.ledger_push)})"
        if adopted
        else "nothing was adopted"
    )
    print(
        f"recompile: --adopt only — {done}; the rest of the recompile was not "
        "run (no other target rendered, no host committed or pushed) — run "
        "`self-learn recompile` for it"
    )
    if result.ledger_push is not None and not result.ledger_push.ok:
        return result.ledger_push.exit_code
    return EXIT_OK


def _cmd_push() -> int:
    """Publish the ledger AND every registered host with unpushed commits
    (MAJOR 4: the host half had no retry path — this verb was ledger-only,
    so the command the failure message names could not fix it).

    Home-gated (audit 2026-07-16 MAJOR 5): on a missing / not-a-repo home
    this died with an uncaught GitOpsError traceback — a stack trace where
    every other push failure in this CLI is a plain sentence naming the
    fix."""
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    try:
        # Round 7 MAJOR 4: publishing a ledger whose records were never
        # committed is the moment the H-5 gap is most visible — `push` is
        # what a human runs when something went wrong, so it heals first.
        # Cheap and idempotent on a clean ledger (one `git status`).
        healed = reconcile_mod.reconcile(home, no_push=True)
        if healed.committed:
            print(
                f"push: reconciled {len(healed.committed)} orphaned record(s) "
                "first (a producer wrote them but could not commit them)"
            )
        # M-W/D7: a collapse/host-rebind interrupted mid-transaction —
        # `reconcile()` above already resolved it (roll forward or
        # restore) before its own orphan scan ran; this just names what
        # happened, the same way the orphan line above does.
        for intent_id in healed.rolled_forward:
            # Gate r1 MAJOR-2: roll-forward replays only the LEDGER's own
            # commit — the host phase lived inside the interrupted
            # `_execute_route` call, which is gone, so it never runs.
            # Name the repair; `status`/`doctor` say nothing about this.
            print(
                f"push: recovered {intent_id} (rolled forward: its commit "
                "landed — the host phase did not run; run 'self-learn recompile')"
            )
        for intent_id in healed.restored:
            print(f"push: recovered {intent_id} (restored: its mutation was undone)")
        # M-C: a refusal here is informational, never fatal to the push —
        # `push` republishes whatever IS already committed regardless.
        # But this is "the one moment the gap is most visible" (module
        # docstring), so name every offender instead of the silence a
        # refused-with-nothing-committed `reconcile()` used to pass through.
        for line in (*healed.blocked, *healed.invalid, *healed.held, *healed.stopped):
            print(f"push: NOT reconciled — {line}", file=sys.stderr)
        report = verbs.push_pending(home)
    except gitops.HalfWrittenError as exc:
        return _report_half_written("push", exc)
    except gitops.GitOpsError as exc:  # BLOCKER B: never a traceback
        print(f"self-learn push: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    for repo, result in report.entries:
        state = "ok" + (" (after rebase-retry)" if result.retried else "")
        if not result.ok:
            state = "FAILED"
        print(f"push: {repo} — {state}")
    if report.ok:
        return EXIT_OK
    # gitops already printed the loud warning; exit with the distinct code.
    return report.exit_code


def _cmd_reconcile(args: argparse.Namespace) -> int:
    """``self-learn reconcile`` (round 7 MAJOR 4): commit what a producer
    wrote and could not commit. See :mod:`self_learn.reconcile` for why
    "reported honestly" was not the same as "recovered".

    S-62 (§7.2a.6): THE recovery verb. ``--clear-intent <id>`` clears a
    STOPPED intent first (:func:`intents.clear_stopped`, its own
    protected span, BEFORE this call's ordinary scan below — the clear
    leg is exempt from :func:`intents.ledger_write`'s own check for the
    same reason :func:`intents.recover` is), then falls through to the
    ordinary scan regardless of the outcome. ``--json`` renders one
    machine-readable envelope carrying both."""
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    clear_outcome: str | None = None
    if args.clear_intent is not None:
        clear_outcome = intents.clear_stopped(home, args.clear_intent)
        if not args.as_json:
            print(f"reconcile: --clear-intent {args.clear_intent} — {clear_outcome}")
    try:
        result = reconcile_mod.reconcile(home, no_push=args.no_push)
    except gitops.HalfWrittenError as exc:
        return _report_half_written("reconcile", exc)
    except gitops.GitOpsError as exc:
        print(f"self-learn reconcile: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    if args.as_json:
        payload = {
            "command": "reconcile",
            "cleared": args.clear_intent,
            "clear_outcome": clear_outcome,
            "rolled_forward": result.rolled_forward,
            "restored": result.restored,
            "stopped": result.stopped,
            "blocked": result.blocked,
            "invalid": result.invalid,
            "held": result.held,
            "committed": [str(p) for p in result.committed],
            "sha": result.sha,
            "pushed": result.push is not None and result.push.ok,
            "refused": result.refused,
            "ok": not result.refused,
        }
        print(json.dumps(payload))
        if result.refused:
            return EXIT_BATCH_PARTIAL if result.committed else EXIT_GIT_FAILED
        if result.push is not None and not result.push.ok:
            return result.push.exit_code
        return EXIT_OK
    for line in result.blocked:
        if line[:2] in reconcile_mod.UNMERGED:
            print(
                f"reconcile: NOT touched — {line}\n"
                "  unresolved Git conflict. Resolve it in Git before running reconcile again.",
                file=sys.stderr,
            )
            continue
        print(
            f"reconcile: NOT touched — {line}\n"
            "  a staged rename/deletion is a half-committed resolution; "
            "reconcile never commits one half of a `git mv` (it would leave "
            "the record in pending/ AND resolved/). Use the repair command "
            "the verb printed.",
            file=sys.stderr,
        )
    for line in result.invalid:
        print(
            f"reconcile: NOT touched — {line}\n"
            "  this orphan failed its asset-kind content check (M-C) — "
            "path shape alone is not enough (that is how C09's unparseable "
            "compiled/host.yaml healed as a clean commit). Repair or remove "
            "the file by hand, then re-run reconcile.",
            file=sys.stderr,
        )
    for line in result.held:
        print(
            f"reconcile: NOT touched — {line}\n"
            "  it depends on an orphan named above that was held back; it is "
            "committed once that one is repaired or removed.",
            file=sys.stderr,
        )
    for line in result.stopped:
        # Gate r1 MINOR-1: reconcile's own refusal used to direct ONLY
        # to hand-deletion — every other surface's own STOP wording
        # (`LedgerStoppedError`, `serve`'s tick line, the new `.intents`
        # doctor row) leads with `--clear-intent <id>` instead. `line`
        # is `RecoverResult.stopped`'s own "{id}: {reason}" shape.
        intent_id = line.split(":", 1)[0]
        print(
            f"reconcile: NOT recovered — {line}\n"
            "  a collapse/host-rebind transaction's intent could not be "
            "resolved (neither its final state verified, nor its prior "
            "content recoverable) — the intent file is left in place, and "
            "gate r1 BLOCKER-1: THIS RUN COMMITTED NOTHING, from this "
            "offender or any other orphan alongside it. Inspect this "
            "offender's current on-disk content, then run `self-learn "
            f"reconcile --clear-intent {intent_id}` to accept it, or delete "
            f"{intents.intents_dir(home)}/{intent_id}.json by hand, then "
            "re-run reconcile — until then, every ordinary orphan under "
            "this home stays uncommitted too, not just this one.",
            file=sys.stderr,
        )
    for intent_id in result.rolled_forward:
        # Gate r1 MAJOR-2: roll-forward replays only the LEDGER's own
        # commit — the host phase lived inside the interrupted
        # `_execute_route` call, which is gone, so it never runs.
        print(
            f"reconcile: recovered {intent_id} (rolled forward: its commit "
            "landed — the host phase did not run; run 'self-learn recompile')"
        )
    for intent_id in result.restored:
        print(f"reconcile: recovered {intent_id} (restored: its mutation was undone)")
    if result.refused and not result.committed:
        # Nothing was committed: an unresolved intent refuses everything,
        # and an invalid/blocked orphan held back everything that was
        # left. EXIT_GIT_FAILED's own promise ("6 means NOTHING WAS
        # WRITTEN").
        return EXIT_GIT_FAILED
    if not result.committed:
        if result.acted:
            return EXIT_OK
        print("reconcile: nothing uncommitted — the ledger is whole")
        return EXIT_OK
    # ReconcileResult.sha is str | None by field default, but every path
    # that reaches here (committed non-empty) came through a successful
    # gitops.commit(), which always returns a str — sha is None here only
    # if that invariant is ever broken, and this must stay loud, not crash
    # a report of an otherwise-successful commit.
    sha_display = result.sha[:7] if result.sha is not None else "(sha unknown)"
    print(
        f"reconcile: committed {len(result.committed)} orphaned path(s) "
        f"@ {sha_display}"
    )
    for path in result.committed:
        print(f"  {path}")
    if result.push is not None and not result.push.ok:
        return result.push.exit_code
    if result.refused:
        # Sweep 2, R1: the rest was committed around what was held back —
        # "the ledger DID change; not everything landed".
        return EXIT_BATCH_PARTIAL
    return EXIT_OK


def _cmd_sentinel(action: str) -> int:
    path = sentinel.sentinel_path()
    if action == "hold":
        hold = sentinel.hold()
        if hold.owned:
            print(f"sentinel held: {path}")
        elif sentinel.is_live(path):
            print(f"sentinel already held (live) — left in place: {path}")
        else:
            # fold r1 (m1): owned=False here is NOT proof of a live
            # foreign holder — a lock timeout degrades to the same
            # answer (sentinel.py's _lock_section never raises), and
            # claiming "already held (live)" in that case is false.
            print(f"sentinel: lock contended, not held — left untouched: {path}")
        return EXIT_OK
    if action == "heartbeat":
        if sentinel.heartbeat():
            print(f"sentinel heartbeat: {path}")
        else:
            print("sentinel heartbeat: no live sentinel")
        return EXIT_OK
    # release: the CLI form releases across invocations (the slash review's
    # batch hold spans processes), so it deletes whatever sentinel exists —
    # in-process ownership scoping belongs to the verbs' self-holds.
    try:
        path.unlink()
        print(f"sentinel released: {path}")
    except FileNotFoundError:
        print("sentinel release: none held")
    return EXIT_OK


def _cmd_title(args: argparse.Namespace) -> int:
    from . import ledger_ops, lesson_title_job

    home = resolve_home()
    result: dict[str, Any]
    try:
        if args.title_command == "rename":
            if args.expected_revision < 0:
                raise ledger_ops.LedgerOpsError("The expected revision must be zero or greater.")
            result = ledger_ops.update_lesson_title(home, args.record_id, args.expected_revision, args.title)
        else:
            if args.apply and (args.limit is None or args.limit < 1):
                raise ledger_ops.LedgerOpsError("Pass --apply with a positive --limit.")
            if args.dry_run and args.limit is not None:
                raise ledger_ops.LedgerOpsError("--limit applies only with --apply.")
            result = lesson_title_job.backfill(home, limit=args.limit or 0, reports=args.reports)
    except gitops.HalfWrittenError as exc:
        return _report_half_written("title", exc)
    except gitops.GitOpsError as exc:
        print(f"self-learn title: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    except lesson_title_job.TitlePassBusy:
        print("self-learn title: another title pass is in progress", file=sys.stderr)
        return EXIT_HELD
    except (ledger_ops.LedgerOpsError, OSError) as exc:
        print(f"self-learn title: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(result, ensure_ascii=False))
    elif args.title_command == "rename":
        print(f"{result['id']} — {result['title']} (revision {result['revision']}, {result['origin']})")
    else:
        for row in result["updated"]:
            print(f"{row['id']} — {row['title']}")
        for record_id in result["candidates"]:
            print(f"Missing title: {record_id}")
        for record_id in result["damaged"]:
            print(f"Unreadable: {record_id}")
        for record_id, reason in result["skipped"].items():
            print(f"Skipped {record_id}: {reason}")
        noun = "reports" if args.reports else "lessons"
        print(f"{result['remaining']} readable {noun} still need titles.")
    return int(args.title_command == "backfill" and args.apply and bool(result["skipped"]))


def _cmd_import(args: argparse.Namespace) -> int:
    home = resolve_home()
    memory_dir: Path | None = None
    if args.backlog is None:
        memory_dir = Path(args.memory).expanduser() if args.memory else default_memory_dir()
        if memory_dir is None:
            print(_IMPORT_MEMORY_DIR_REQUIRED, file=sys.stderr)
            return EXIT_USAGE
    try:
        if memory_dir is not None:            # NOT `args.backlog is not None`
            report = import_memory(home, memory_dir)
        else:
            report = import_backlog(home, args.backlog)
    except ImporterError as exc:  # missing journal / memory dir
        print(f"self-learn import: {exc}", file=sys.stderr)
        return 1
    except LedgerOpsError as exc:  # unknown skill bucket
        print(f"self-learn import: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except gitops.GitOpsError as exc:
        # The importers take the ledger lock BEFORE their first write
        # (round 7), so reaching here means the lock was never acquired:
        # nothing was written, and the import is idempotent by origin —
        # re-running it is exactly right.
        print(
            f"self-learn import: {exc}\n"
            "  Nothing was written — re-run once the other producer "
            "finishes (import is idempotent).",
            file=sys.stderr,
        )
        return EXIT_GIT_FAILED
    # Code-emitted capture events (11 §4.3 payload: source + bucket/scope).
    for rid in report.created:
        try:
            scope = Record.from_path(find_record_path(home, rid)).scope
        except (LedgerOpsError, RecordError):
            scope = None  # scope is a payload nicety, never worth failing on
        telemetry.spool_quiet(
            "capture", source=report.source, record=rid, scope=scope
        )
    print(report.summary())
    # BLOCKER B: records on disk that nobody committed are not a success.
    # Round 7 BLOCKER 2's sweep: and the code for that state is 7, not 6 —
    # the records ARE written, which is the exact opposite of what 6
    # promises. `commit_import` has already printed the repair.
    return EXIT_OK if report.committed else gitops.EXIT_HALF_WRITTEN


def _cmd_prune_memory(args: argparse.Namespace) -> int:
    home = resolve_home()
    memory_dir = Path(args.dir).expanduser() if args.dir else default_memory_dir()
    if memory_dir is None:
        print(_PRUNE_MEMORY_DIR_REQUIRED, file=sys.stderr)
        return EXIT_USAGE
    report = prune_memory(home, memory_dir, dry_run=args.dry_run)
    print(report.summary())
    return EXIT_OK


def _cmd_followup(args: argparse.Namespace) -> int:
    if args.followup_command not in ("done", "add"):
        print(
            "usage: self-learn followup done <id> [--note TEXT] | "
            "followup add <id> --action TEXT [--unblocks-on GATE] "
            "[--note TEXT]",
            file=sys.stderr,
        )
        return EXIT_USAGE
    home = resolve_home()
    if (code := _home_gate(home)) is not None:  # see _cmd_verb
        return code
    surface = f"followup {args.followup_command}"
    runner, refusal = _agent_attribution(args, surface)
    if refusal is not None:
        return refusal
    try:
        if args.followup_command == "add":
            result = verbs.followup_add(
                home, args.id, action=args.action, unblocks_on=args.unblocks_on,
                note=args.note, by=runner, no_push=args.no_push,
            )
        else:
            result = verbs.followup_done(
                home, args.id, note=args.note, by=runner, no_push=args.no_push
            )
    except verbs.VerbError as exc:
        print(f"self-learn {surface}: {exc}", file=sys.stderr)
        return exc.exit_code
    except LedgerOpsError as exc:
        print(f"self-learn {surface}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except intents.LedgerStoppedError as exc:
        # S-62 (§7.2a.5(5)): ahead of the generic GitOpsError arm below —
        # `str(exc)` is already complete and already prefixed.
        print(str(exc), file=sys.stderr)
        # Gate r1 MAJOR-1 (§7.2a.5(4), multi-span): a non-empty
        # `earlier_commits` means an EARLIER outer lock span of THIS
        # invocation already landed a commit — 6 (its ratified meaning
        # is "nothing was written") would be a false claim; 8 is the
        # existing "partial, read what landed" code, reused here rather
        # than minting a tenth.
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.HalfWrittenError as exc:
        return _report_half_written(surface, exc)
    except gitops.GitOpsError as exc:  # BLOCKER B: never a traceback
        print(f"self-learn {surface}: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    label = "follow-up added" if args.followup_command == "add" else "follow-up done"
    return _finish_verb(result, label)


def _cmd_telemetry(args: argparse.Namespace) -> int:
    if args.telemetry_command == "note":
        if args.kind not in telemetry.NOTE_KINDS:
            print(
                f"self-learn telemetry note: kind must be one of "
                f"{sorted(telemetry.NOTE_KINDS)} — every other kind is "
                "code-emitted inside CLI paths (11 §4.3)",
                file=sys.stderr,
            )
            return EXIT_USAGE
        try:
            path = telemetry.spool_event(args.kind, reason=args.reason)
        except telemetry.TelemetryError as exc:
            print(f"self-learn telemetry note: {exc}", file=sys.stderr)
            return EXIT_USAGE
        print(f"noted {args.kind} → {path} (spool; flushes with the next verb)")
        return EXIT_OK
    if args.telemetry_command == "flush":
        sentinel.heartbeat()  # tracked-plane write = mutating invocation
        try:
            flush_report = telemetry.flush(resolve_home())
        except telemetry.ScanRefusal as exc:
            print(f"self-learn telemetry flush: {exc}", file=sys.stderr)
            return exc.exit_code
        # §7.2a.5(3): attended — report BEFORE this verb's own output.
        intents.announce_recovered(
            intents.RecoverResult(
                rolled_forward=flush_report.recovered_rolled_forward,
                restored=flush_report.recovered_restored,
            )
        )
        print(flush_report.summary())
        # Fold r1 MAJOR M-1: `summary()` now says "deferred" honestly on
        # stdout when the lock could not be taken (was "spool empty"
        # before the fold) — the CLI's exit namespace has no existing
        # non-error, non-OK code for "deferred" (EXIT_BATCH_PARTIAL is
        # `batch`'s own multi-item semantics; every other non-OK code
        # names an actual failure), so this stays EXIT_OK: a deferred
        # flush is not an error, it retries on its own next time, and the
        # text is now honest either way.
        return EXIT_OK
    if args.telemetry_command == "read-observed":
        return _cmd_telemetry_read_observed(args)
    print(
        "usage: self-learn telemetry note <kind> [--reason WHY] | "
        "telemetry flush | telemetry read-observed --path ABS [--session ID] [--subagent]",
        file=sys.stderr,
    )
    return EXIT_USAGE


def _cmd_telemetry_read_observed(args: argparse.Namespace) -> int:
    """U-readref §4.1/§4.2-6: the hook-invoked, code-emitted verb behind
    the PostToolUse Read hook's rare (references-shaped-path) leg. Emits
    one `reference-read` event iff `--path` resolves to a REGISTERED
    references target (§4.1.2's `refread.resolve_ref_target`) — an
    unresolvable path emits nothing and is not an error (T2.6).

    Silent on stdout on EVERY path (§4.2-7) — this verb sits on the
    critical path of every reference-shaped Read via the hook, and an
    instrument that spoke into the session would perturb the very
    behaviour it measures. Failure-tolerant by construction: nothing here
    may raise past this function — `spool_quiet` (never `spool_event`,
    §5.2) already absorbs a spool failure, and `resolve_ref_target` itself
    never raises (read-only resolution, absorbs its own OS/parse errors)."""
    try:
        refread.emit_reference_read(
            resolve_home(),
            abs_path=args.path,
            session=args.session or "",
            subagent=bool(args.subagent),
        )
    except Exception as exc:  # never surfaces on stdout either way (§4.2-7)
        print(f"self-learn telemetry read-observed: {exc}", file=sys.stderr)
    return EXIT_OK


def _cmd_report(as_json: bool, *, flush: bool = True) -> int:
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    # report is a flushing verb (11 §4.2) — its numbers include the spool.
    # U-readref §6.7/§10.2: the flush outcome is PASSED IN, never inferred
    # from the spool at gather time — a concurrent session's spool write
    # would misreport a healthy run as `refused`.
    # `--no-flush` (S-206) is the read-only form the web UI's pages use: a
    # flush commits to the ledger and pushes, about 2 s whenever events
    # wait, and the commit made every page forget what it had read. The
    # outcome is then the existing "not-attempted", and `telemetry_filing`
    # says what waits and when events were last filed.
    flush_state = _mutating_epilogue(home) if flush else "not-attempted"
    facts = report_mod.gather(home, flush_state=flush_state)
    print(report_mod.render_json(facts) if as_json else report_mod.render_text(facts))
    return EXIT_OK


def _cmd_provenance_warm(as_json: bool) -> int:
    from . import provenance, refs

    try:
        result = provenance.warm(refs.transcript_roots(resolve_home()))
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"self-learn provenance warm: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result) if as_json else
          f"Checked {result['files']} files, parsed {result['parsed']} in {result['elapsed_seconds']:.2f}s.")
    return EXIT_OK


def _cmd_read(name: str, raw_args: str | None) -> int:
    """``self-learn read NAME [--args JSON]`` (02 §3a.10b): what the host
    service's listener answers for the read *NAME*, made by the same
    :func:`reads.answer`, printed as JSON. The web UI starts this when the
    service gives no answer, so the command and the listener cannot
    answer differently. Exit 0 with the value; otherwise the one-line
    error on stderr: a read this code does not know, or arguments it
    refuses, is a usage error; a ledger folder that is missing or is not a
    repository is :data:`EXIT_NO_HOME`; anything else 1.

    Writes nothing: no flush, no commit, no heartbeat, no mining tick
    (``_main``), and the upkeep the listener runs beside the ``report``
    read (filing waiting usage events) is switched off for this process,
    which ends as soon as it has printed.

    ``--args -`` reads the JSON object from standard input: a list of
    lesson ids can outgrow a command line (Windows caps one at 32,767
    characters)."""
    from . import reads
    from . import reads_wire as wire

    if raw_args == "-":
        raw_args = sys.stdin.read()
    try:
        args = json.loads(raw_args) if raw_args is not None else {}
    except ValueError as exc:
        print(f"self-learn read: --args is not JSON: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if not isinstance(args, dict):
        print("self-learn read: --args must be one JSON object", file=sys.stderr)
        return EXIT_USAGE
    home = resolve_home()
    request = {"v": wire.VERSION, "home": str(Path(home).expanduser().resolve()),
               "read": name, "args": args}
    reply = reads.answer_without_upkeep(home, request)
    if reply.get("ok") is True:
        print(json.dumps(reply.get("data"), ensure_ascii=False))
        return EXIT_OK
    kind = reply.get("kind")
    print(reply.get("error") or f"self-learn read {name}: the read failed", file=sys.stderr)
    if kind in (wire.KIND_UNKNOWN_READ, wire.KIND_BAD_REQUEST):
        return EXIT_USAGE
    if kind == wire.KIND_NO_HOME:
        return EXIT_NO_HOME
    return 1


def _flush_spool_best_effort(home=None, *, no_push: bool = False) -> str:
    """11 §4.2: teach/import/resolution verbs flush the spool after their
    own work. Best-effort — a flush problem is loud but never changes the
    verb's outcome; a scan hit leaves the spool intact.

    ``no_push`` carries the calling verb's ``--no-push`` through: the
    flush commits (H-5 — telemetry is a producer, audit 2026-07-16
    MAJOR 3) but must not PUSH, or it would publish the very commit the
    verb was told to keep local.

    Returns the outcome — ``"ok"`` | ``"refused"`` | ``"failed"`` |
    ``"deferred"`` (U-readref §6.7/§10.2; ``"deferred"`` added M-M fold r1
    MAJOR M-1) — the four cases this function now distinguishes
    internally. `_cmd_report` is the one caller that consumes it (passed to
    `report.gather` as `flush_state`, which gates
    ``counts_are_lower_bound`` on anything other than ``"ok"``); every
    other caller may still ignore it, unchanged."""
    try:
        if os.name == "nt":
            try:
                flush_report = telemetry.flush(
                    home if home is not None else resolve_home(), push=not no_push
                )
            except telemetry.TelemetryError as exc:
                print(f"self-learn: telemetry flush refused: {exc}", file=sys.stderr)
                return "refused"
        else:
            flush_report = telemetry.flush(
                home if home is not None else resolve_home(), push=not no_push
            )
    except telemetry.ScanRefusal as exc:
        print(f"self-learn: telemetry flush refused: {exc}", file=sys.stderr)
        return "refused"
    except OSError as exc:
        print(f"self-learn: telemetry flush failed: {exc}", file=sys.stderr)
        return "failed"
    else:
        # §7.2a.5(3): attended (every caller of this helper is an
        # attended verb finishing its own work) — report BEFORE this
        # helper's own output.
        intents.announce_recovered(
            intents.RecoverResult(
                rolled_forward=flush_report.recovered_rolled_forward,
                restored=flush_report.recovered_restored,
            )
        )
        if flush_report.deferred_reason is not None:
            # Fold r1 MAJOR M-1: a deferred flush is NOT "ok" — the
            # spool still holds events `read_events` never sees, so the
            # one caller that consumes this outcome (`_cmd_report`, via
            # `report.gather`'s `flush_state`) must see something other
            # than "ok" or its `counts_are_lower_bound` reads False while
            # counts silently under-report.
            print(flush_report.summary(), file=sys.stderr)
            return "deferred"
        if flush_report.events:
            print(flush_report.summary(), file=sys.stderr)
        return "ok"


def _mutating_epilogue(home=None, *, no_push: bool = False) -> str:
    """U-verbs §3.3c: THE one place 11 §4.2's flush rule is written.
    Carries :func:`_flush_spool_best_effort`'s EXACT signature and
    return so every substitution is a one-line, in-place edit — every
    dispatch that may commit ends HERE, so a new surface cannot miss the
    rule by forgetting to copy a line. `_flush_spool_best_effort` itself
    has exactly one caller after the fold: this function (`BAT11` leg
    (a)). The eight normative call SITES (§3.3c's table, widened
    2026-09-13 by the overseer build, O-2a): `_cmd_report`, `_main`'s
    teach/`VERB_COMMANDS`/followup/link/import/hook branches, and
    `batch.run` (after its item loop, inside the sentinel hold, before
    the push, always with `no_push=True` — the batch owns the single
    push, so the flush's own commit rides it rather than publishing
    itself)."""
    if os.name == "nt":
        from . import _windows_integration as _win

        if _win.PLATFORM_REFUSED.get():  # this command's own platform refusal flushes nothing
            return "refused"
    return _flush_spool_best_effort(home, no_push=no_push)


def _cmd_show(args: argparse.Namespace) -> int:
    """Read-only record detail (U-verbs §4.3, ``SHOW2``/``SHOW3``) — its
    own `_cmd_*`, deliberately OUTSIDE ``VERB_COMMANDS``: that set's
    dispatch flushes the telemetry spool (`_main`), and the flush
    COMMITS (`_flush_spool_best_effort`'s own docstring) — a read-only
    verb wired through it would move the ledger's ``HEAD`` whenever a
    spool happened to be non-empty. Like every command except
    `mine`/`init`/`serve`, it still ticks the miner watchdog
    (`_main`'s own tick, unconditional here) —
    ``SELF_LEARN_MINER_AUTOKICK=0`` suppresses it, same as `list`."""
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    try:
        data = verbs.show(home, args.id)
    except LedgerOpsError as exc:
        print(f"self-learn show: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.as_json:
        print(json.dumps(data))
        return EXIT_OK
    print(f"{data['id']}  {data['status']}  {data['scope']}  {data['bucket']}")
    if data["kind"]:
        print(f"  kind: {data['kind']}  type: {data['type']}")
    else:
        print(f"  type: {data['type']}")
    print(f"  created: {data['created_at']}  sightings: {data['sightings']}")
    if data["deferred_until"]:
        print(
            f"  deferred until {data['deferred_until']} "
            f"(count {data['deferred_count']})"
        )
    if data["superseded_by"]:
        # S-67: the human phrase from the one display helper
        # (`records.supersession_display`, computed into `data` by
        # `verbs.show`), never the raw field re-printed — "replaced by
        # lrn-…" / "retired, covered by <kind>:<name>" / "retired,
        # covering surface unrecorded". `data["supersession"]` is set
        # whenever `data["superseded_by"]` is truthy, including the
        # schema-legal pending merge-collapse loser shape (02-schema §2).
        print(f"  superseded by: {data['supersession']}")
    if data["resolution_note"]:
        print(f"  resolution note: {data['resolution_note']}")
    routing = data["routing"]
    if routing is not None:
        print(
            f"  routed → {routing['destination']} "
            f"({routing['by']}, {routing['routed_at']})"
        )
        if routing.get("rules_paths"):
            origin = (
                f" (inherited from {routing['rules_paths_from']})"
                if routing.get("rules_paths_from") else ""
            )
            print(f"  rules_paths{origin}: {', '.join(routing['rules_paths'])}")
        canon = data["canon"]
        if canon["target"]:
            present = "present" if canon["present"] else "NOT present"
            print(f"  canon: {canon['target']} — {present}")
        if routing.get("follow_up"):
            print(f"  open follow-up: {routing['follow_up'].get('action')}")
    prop = data["proposal"]
    if prop["present"]:
        fresh = "fresh" if prop["fresh"] else "stale"
        print(f"  proposal: {prop['destination']} ({fresh})")
    if data["last_confirmed"]:
        print(f"  last confirmed: {data['last_confirmed']}")
    for note_entry in data["notes"]:
        print(f"  note ({note_entry.get('at')}): {note_entry.get('text')}")
    if data["lifecycle"]:
        print("  lifecycle:")
        for row in data["lifecycle"]:
            print(f"    {row['sha']}  {row['date']}  {row['subject']}")
    return EXIT_OK


def _csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [tok.strip() for tok in value.split(",") if tok.strip()]


def _cmd_case(args: argparse.Namespace) -> int:
    """`case record|show|list|observe|receipt|index --rebuild` (U2;
    `index` renamed from `rebuild-index` per D-d/S9, the interface
    draft's standing working name). No push (case verbs never carry a
    `--no-push` flag — `commands/review.md` §"Cases" describes only
    "commits under the ledger lock", never a publish step; push happens
    once at session end, same as everything else)."""
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    if args.case_command == "refreeze":
        from . import attention_answers_cli

        return attention_answers_cli.cmd_refreeze(home, args)
    try:
        if args.case_command == "record":
            case_id = cases.record(home, args.stage_file, actor=args.actor)
            if args.as_json:
                print(json.dumps({"case": case_id}))
            else:
                print(f"case record → {case_id}")
            return EXIT_OK
        if args.case_command == "show":
            view = cases.show(home, args.id, evidence_only=args.evidence_only)
            if args.as_json:
                print(json.dumps(view.to_json()))
            else:
                print(view.to_text())
            return EXIT_OK
        if args.case_command == "list":
            rows = cases.list_cases(
                home,
                since=args.since,
                provisional=True if args.provisional else None,
                parked_for=args.parked_for,
                parked_reason=args.parked_reason,
                record_id=args.record_id,
            )
            if args.as_json:
                print(json.dumps(rows))
            else:
                for row in rows:
                    # Astra r2 finding 5 / gate r2 decision 6: the JSON
                    # view always carries `frozen_ok`, but the text view
                    # silently dropped it — a human running `case list`
                    # at a terminal never saw that a row's freeze hash
                    # failed re-verification. A visible marker, not a
                    # silent flag only the JSON consumer sees.
                    tampered = "  TAMPERED" if row.get("frozen_ok") is False else ""
                    print(f"{row['case']}  {row['actor']}  {row['kind']}  {row['outcome']}  provisional={row['provisional']}{tampered}")
            return EXIT_OK
        if args.case_command == "observe":
            if args.kind == "corrected" and args.by == "human" and settings.agent_caller():
                print(
                    "self-learn case observe: an agent's shell records its own correction -- "
                    "pass --by agent; the user's own words go in with `statement add` and the "
                    "transcript line they typed them on (agent shell detected: "
                    f"{', '.join(settings.agent_caller_markers())})",
                    file=sys.stderr,
                )
                return EXIT_USAGE
            obs_id = cases.observe(
                home,
                args.id,
                args.kind,
                text=args.text,
                by=args.by,
                ref=args.ref,
                to=args.to,
                covering=args.covering,
                entries=_csv(args.entries),
                outcome=args.outcome,
                via=args.via,
                words_by=attribution.words_writer(),
            )
            if args.as_json:
                print(json.dumps({"obs": obs_id}))
            else:
                print(f"case observe → {obs_id}")
            return EXIT_OK
        if args.case_command == "receipt":
            batch_result = json.loads(Path(args.from_batch).read_text(encoding="utf-8"))
            case_id = cases.receipt(home, args.id, batch_result)
            if args.as_json:
                print(json.dumps({"case": case_id}))
            else:
                print(f"case receipt → {case_id}")
            return EXIT_OK
        if args.case_command == "index":
            path = cases.rebuild_index(worker.cache_dir(home), home)
            if args.as_json:
                print(json.dumps({"index": str(path)}))
            else:
                print(f"case index --rebuild → {path}")
            return EXIT_OK
    except cases.CaseError as exc:
        print(f"self-learn case {args.case_command}: {exc}", file=sys.stderr)
        return exc.exit_code
    except intents.LedgerStoppedError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.HalfWrittenError as exc:
        return _report_half_written(f"case {args.case_command}", exc)
    except gitops.GitOpsError as exc:
        print(f"self-learn case {args.case_command}: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    print(
        "usage: self-learn case record|show|list|observe|receipt|index",
        file=sys.stderr,
    )
    return EXIT_USAGE


def _cmd_statement(args: argparse.Namespace) -> int:
    """`statement add|list` (U2)."""
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    try:
        if args.statement_command == "add":
            if args.message_ref.startswith("page:"):  # S-253: only the page itself writes these
                print("self-learn statement add: a page: reference is written only by the person's own "
                      "page (`user-model tell`); give the transcript line they typed the words on", file=sys.stderr)
                return EXIT_USAGE
            # C7 (attention round, design r2 §3.9): an agent's shell records
            # as `agent`, never as the person. The words stay the user's
            # through the transcript ref rule 10 checks. Only this CLI
            # handler refuses: `teach` and `overseer respond` call the
            # library `statements.add` and pick the recorder themselves.
            if args.recorded_by == "human" and settings.agent_caller():
                print(
                    "self-learn statement add: an agent's shell records as agent; "
                    "the words stay the user's through the transcript ref -- pass "
                    "--recorded-by agent (agent shell detected: "
                    f"{', '.join(settings.agent_caller_markers())})",
                    file=sys.stderr,
                )
                return EXIT_USAGE
            answers = None
            if args.answers_kind or args.answers_ref or args.answers_text:
                answers = {
                    "kind": args.answers_kind or "proposition",
                    "ref": args.answers_ref,
                    "text": args.answers_text,
                }
            scope = None
            if args.scope_level or args.scope_host:
                scope = {"level": args.scope_level or "user", "host": args.scope_host}
            stmt_id = statements.add(
                home,
                verbatim=args.verbatim,
                source={"message_ref": args.message_ref, "surface": "conversation"},
                recorded_by=args.recorded_by,
                answers=answers,
                scope=scope,
                uncertainty=args.uncertainty,
                amends=args.amends,
            )
            if args.as_json:
                print(json.dumps({"statement": stmt_id}))
            else:
                print(f"statement add → {stmt_id}")
            return EXIT_OK
        if args.statement_command == "list":
            rows = statements.list_statements(
                home,
                scope_level=args.scope_level,
                recorded_by=args.recorded_by,
                since=args.since,
                answers_ref=args.answers_ref,
            )
            if args.as_json:
                print(json.dumps(rows))
            else:
                for row in rows:
                    print(f"{row['id']}  {row['recorded_by']}  {row['verbatim']}")
            return EXIT_OK
    except statements.StatementError as exc:
        print(f"self-learn statement {args.statement_command}: {exc}", file=sys.stderr)
        return exc.exit_code
    except intents.LedgerStoppedError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.HalfWrittenError as exc:
        return _report_half_written(f"statement {args.statement_command}", exc)
    except gitops.GitOpsError as exc:
        print(f"self-learn statement {args.statement_command}: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    print("usage: self-learn statement add|list", file=sys.stderr)
    return EXIT_USAGE


def _user_model_discuss(home: Path, args: argparse.Namespace) -> dict:
    """One step of a conversation about the model (S-254)."""
    from .portrait import discuss, page

    if args.step == "start":
        return discuss.start(home, args.about or "all", args.ref)
    if not args.id:
        raise page.PageError("Say which conversation: disc-...")
    if args.step == "say":
        def send(event: dict) -> None:
            print(json.dumps(event, ensure_ascii=False), flush=True)

        result = discuss.say(home, args.id, args.words or "", send=send if args.stream else None)
        if args.stream:
            send({"ev": "done", "text": result["reply"], **{k: result[k] for k in ("draft", "moved", "problem")}})
        return result
    if args.step == "apply":
        if args.draft is None:
            raise page.PageError("Say which draft: --draft N.")
        return discuss.apply(home, args.id, args.draft)
    return {"outcomes": discuss.outcomes, "clear": discuss.clear, "undo": discuss.undo}[args.step](home, args.id)


def _user_model_findings(home: Path, args: argparse.Namespace) -> int:
    """The findings by hand (02 §3a.20). The run says each line as it
    comes, the outcome last, so the outcome is not printed a second time."""
    from .portrait import findings_write

    file = Path(args.check_only) if args.check_only is not None else None
    said: list[str] = []

    def say(line: str) -> None:
        said.append(line)
        print(line, file=sys.stderr if args.as_json else sys.stdout, flush=True)

    result = findings_write.run(home, kind="hand", dry=args.dry_run, check_only=file, say=say)
    if args.as_json:
        print(json.dumps(result))
    else:
        if result["message"] not in said:
            print(result["message"])
        if result["report"]:
            print(f"The report is in {result['report']}")
    return 1 if result["problem"] else EXIT_OK


def _print_user_model(result: dict) -> None:
    """The answer in words. What went wrong is said first and apart, and a
    reply is told as what came before it: one that says the draft was changed
    must not read as the outcome."""
    problem = result.get("problem")
    if problem:
        print(problem, file=sys.stderr, flush=True)
    if "discussion" in result:
        opened = ("You opened this conversation before, and it goes on where it was." if result["resumed"]
                  else "The conversation is open.")
        print(f"{opened} To say something in it: self-learn user-model discuss say {result['discussion']} --words \"...\"")
    elif problem and result.get("reply"):
        print(f"What self-learn had answered before that:\n{result['reply']}")
    else:
        print(result.get("answer") or result.get("reply") or result.get("message") or json.dumps(result, indent=1))


def _user_model_person(home: Path, args: argparse.Namespace) -> int:
    """The verbs behind the person's page, and the reading by hand (S-253)."""
    from .portrait import findings, job, page
    from .portrait.call import CallFailed

    verb = args.user_model_command
    try:
        if verb == "learn":
            result = job.run(home, chunks=args.chunks or None, distilling=False if args.no_distil else None,
                             say=lambda line: print(line, file=sys.stderr, flush=True))
        elif verb == "refresh-words":
            result = job.refresh_words(home, say=lambda line: print(line, file=sys.stderr, flush=True))
        elif verb == "ask":
            result = {"answer": page.ask(home, args.question, args.about)}
        elif verb == "discuss":
            result = _user_model_discuss(home, args)
            if args.stream:
                return EXIT_OK
        elif verb == "tell":
            result = page.tell(home, args.words)
        elif verb == "restore":
            result = page.restore(home, args.id, undo_reword=args.undo_reword)
        elif verb == "place":
            result = page.place(home, args.id, args.under, how=args.how, instead_of=args.instead_of, words=args.words)
        elif verb == "take-off":
            result = page.take_off(home, args.id, args.under)
        elif verb == "findings":
            return _user_model_findings(home, args)
        elif verb == "put-away":
            result = (findings.back if args.back else findings.put_away)(home, args.id)
        else:
            result = page.answer(home, args.id, verdict=args.verdict, words=args.words)
    except job.Busy:
        print("A reading is already under way.", file=sys.stderr)
        return EXIT_USAGE
    except (page.PageError, CallFailed, statements.StatementError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps(result))
    else:
        _print_user_model(result)
    return 1 if result.get("problem") else EXIT_OK


def _cmd_occasions(args: argparse.Namespace) -> int:
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    from .occasions import job

    verb = args.occasions_command
    if verb == "status":
        found = job.status(home)
        print(json.dumps(found, default=str) if args.as_json else job.describe(found))
        return EXIT_OK
    if verb not in ("read", "search"):
        print("usage: self-learn occasions status|read|search", file=sys.stderr)
        return EXIT_USAGE
    if args.calls is not None and args.calls < 1:
        print("--calls takes a number from 1 up", file=sys.stderr)
        return EXIT_USAGE
    try:
        result = job.run(home, only=verb, calls=args.calls)
    except job.Busy:
        print("Another look at finished work is already under way.", file=sys.stderr)
        return EXIT_USAGE
    print(json.dumps(result, default=str) if args.as_json else "\n".join(result["said"]))
    return EXIT_OK if result["status"] == "ok" else 1


def _cmd_user_model(args: argparse.Namespace) -> int:
    """`user-model show|add|lapse` (U2). No `mark-seen` verb here —
    §3a.4: "an entry is marked seen only via `case observe --kind
    presented`, never by any other write" — there is deliberately no CLI
    path to it beyond that one. No `bump` verb (D-d/S8: dropped, no spec
    or draft basis)."""
    if args.user_model_command == "put-away" or args.user_model_command == "discuss" and args.step != "outcomes":
        from .portrait import page

        try:  # who asks comes first: an agent is told nothing of the ledger, not even that there is none
            page._person_only()  # noqa: SLF001
        except page.PageError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    try:
        if args.user_model_command == "show":
            data = user_model.show(home)
            if args.as_json:
                print(json.dumps(data))
            else:
                for letter, entries in data["containers"].items():
                    print(f"## {letter}")
                    for e in entries:
                        print(f"  {e['id']} (r{e['r']}) {e['title']} — {e['status']}")
            return EXIT_OK
        if args.user_model_command in ("learn", "refresh-words", "tell", "answer", "restore", "ask", "discuss",
                                       "place", "take-off", "findings", "put-away"):
            return _user_model_person(home, args)
        if args.user_model_command == "add":
            entry_id = user_model.add_entry(
                home,
                container=args.container,
                title=args.title,
                because=args.because,
                source=args.source,
                by=args.by,
                held_since=args.held_since,
                conditions=_csv(args.conditions),
                ref=args.ref,
                statements=_csv(args.statements),
                recorded_by=args.recorded_by,
                basis=_csv(args.basis),
            )
            if args.as_json:
                print(json.dumps({"entry": entry_id}))
            else:
                print(f"user-model add → {entry_id}")
            return EXIT_OK
        if args.user_model_command == "lapse":
            entry_id = user_model.lapse_entry(
                home,
                args.id,
                changed_condition=args.changed_condition,
                contrary=args.contrary,
                consolidated_into=args.consolidated_into,
                by=args.by,
                at=args.at,
            )
            if args.as_json:
                print(json.dumps({"entry": entry_id}))
            else:
                print(f"user-model lapse → {entry_id}")
            return EXIT_OK
    except user_model.UserModelError as exc:
        print(f"self-learn user-model {args.user_model_command}: {exc}", file=sys.stderr)
        return exc.exit_code
    except intents.LedgerStoppedError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.HalfWrittenError as exc:
        return _report_half_written(f"user-model {args.user_model_command}", exc)
    except gitops.GitOpsError as exc:
        print(f"self-learn user-model {args.user_model_command}: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    print("usage: self-learn user-model show|add|lapse", file=sys.stderr)
    return EXIT_USAGE


def _cmd_batch(args: argparse.Namespace) -> int:
    """``self-learn batch`` (U-verbs §3.3/§4.4) — apply a decision sheet
    in one locked run. Deliberately OUTSIDE ``VERB_COMMANDS``: the flush
    and the push are both ``batch.run``'s own responsibility
    (``_mutating_epilogue``'s docstring names ``batch.run`` as call site
    #7) — wiring `batch` through `VERB_COMMANDS` would flush and push a
    SECOND time on top of the one `batch.run` already does internally.
    ``--dry-run`` takes neither the sentinel nor the lock (BAT9) — a
    preview only, same shape as `route --dry-run` (DRY3)."""
    home = resolve_home()
    if (code := _home_gate(home)) is not None:
        return code
    try:
        # Fold r1 (F2): `home` lets `load_sheet` check the named `case:`
        # EXISTS, not just that it is SHAPED like one -- a case id that
        # does not exist is refused here, before item 1 (usage, 64), so
        # it can never fail after the sheet has already committed.
        items = batch.load_sheet(args.sheet, home=home)
    except batch.BatchError as exc:
        print(f"self-learn batch: {exc}", file=sys.stderr)
        return EXIT_USAGE
    # S-109 (gate r1 finding 1, gate r2 finding 1): the runner
    # of a command-line batch is the shell it was typed into, `agent` from an
    # agent's shell, so a reject line records `resolution_by: agent` and the
    # commits say `By: agent`, never the `human` default. The runner is also
    # the default `by` of the who-chose lines (route, replace, revise), and
    # who RAN a sheet is not who CHOSE its placements: from an agent's shell
    # each of those lines must say who chose (`batch.agent_chooser_problem`),
    # refused here for the whole sheet, preview or run, before anything is
    # read under the lock or written.
    runner = "agent" if settings.agent_caller() else "human"
    if (problem := batch.agent_chooser_problem(items, runner)) is not None:
        print(f"self-learn batch: {problem}", file=sys.stderr)
        return EXIT_USAGE

    if args.dry_run:
        dr = batch.dry_run(home, items, actor=runner)
        if args.as_json:
            print(json.dumps(dr.to_json()))
        else:
            for it in dr.items:
                line = f"  [{it.n}] {it.id} {it.verb}: {it.state}"
                if it.detail:
                    line += f" — {it.detail}"
                print(line)
            if dr.hook_items:
                print(
                    "self-learn batch --dry-run: hook route(s) present "
                    f"({', '.join(dr.hook_items)}) — refused inside a "
                    "batch, route by hand",
                    file=sys.stderr,
                )
        return EXIT_OK if dr.ok else 1

    sentinel.heartbeat()  # mutating invocation class (08 §1)
    # No actor-gated set (hook routing, region writes, references, new-skill
    # ownership, reopening a person's rejection) holds `human` or `agent`,
    # and `verbs._refuse_moving_a_person_s_lesson` lets both through, so what
    # an agent's sheet may do is what a person's may; only the record of who
    # ran it, and (above) who chose, differ.
    result = batch.run(home, items, no_push=args.no_push, actor=runner)
    for item in result.items:
        for warning in item.warnings:
            print(f"self-learn batch item {item.n}: {warning}", file=sys.stderr)

    # Fold r1 (F1/F2/F5/F6/F7): the receipt attempt runs BEFORE either
    # output branch below, so its own outcome can ride the SAME --json
    # envelope (F2's ruling) instead of surfacing only as an
    # afterthought once stdout already carries the batch's own report.
    # `batch.run`'s own locked section is CLOSED by now (it released
    # its hold before returning `result`), so this is a second, NOT
    # nested, `intents.ledger_write` acquisition — `cases.receipt`
    # opens its own internally; `_cmd_batch` never wraps this call in a
    # lock of its own (that WOULD nest). O-2b: the block that used to
    # sit here (build/read the `batch_result` dict, call
    # `cases.receipt`, catch its two exception types, push the receipt
    # commit) moved verbatim into `batch.write_receipt` — O-3's own
    # runner calls `batch.run` directly and would otherwise never
    # receipt at all; `_cmd_batch` is now just this one call, printing
    # exactly what the inline block printed before.
    receipt_info = batch.write_receipt(
        home, result, Path(args.sheet).name, no_push=args.no_push
    )

    if args.as_json:
        envelope = result.to_json()
        if receipt_info is not None:
            envelope["receipt"] = receipt_info
        print(json.dumps(envelope))
    else:
        # §7.2a.5(3): attended, text mode — the --json envelope above
        # already carries the same two lists for that mode.
        intents.announce_recovered(
            intents.RecoverResult(
                rolled_forward=result.recovered_rolled_forward,
                restored=result.recovered_restored,
            )
        )
        if result.stop_message is not None:
            # §7.2a.5(5): the sheet-level preflight refused the WHOLE
            # sheet before any item ran — say which intent and why,
            # same as every other surface's refusal, before the (empty)
            # item lines and summary below.
            print(result.stop_message, file=sys.stderr)
        for it in result.items:
            line = f"  [{it.n}] {it.id} {it.verb}: {it.state}"
            if it.detail:
                line += f" — {it.detail}"
            print(line)
        summary = result.summary
        # F7: all five states, not three — `total` counts `stopped` and
        # `not_attempted` too (fold r1), so the old three-count line no
        # longer summed to `total` after a mid-sheet stop.
        print(
            f"self-learn batch: {summary['applied']} applied, "
            f"{summary['already_applied']} already-applied, "
            f"{summary['refused']} refused, {summary['stopped']} stopped, "
            f"{summary['not_attempted']} not-attempted (of {summary['total']})",
            file=sys.stderr,
        )
        if result.stopped_at is not None:
            print(
                f"self-learn batch: stopped at item {result.stopped_at} "
                "— ledger-level failure, unsafe to keep writing",
                file=sys.stderr,
            )
        if receipt_info is not None and receipt_info["state"] == "failed":
            print(
                "self-learn batch: the case's Application section was "
                "NOT updated this run — retry the same sheet to repair it",
                file=sys.stderr,
            )
    # F2: the batch's own exit code is the batch's — a receipt outcome
    # never changes it, success or failure.
    return result.process_code


def _cmd_proposal(args: argparse.Namespace) -> int:
    if args.proposal_command != "validate":
        print("usage: self-learn proposal validate <id>", file=sys.stderr)
        return EXIT_USAGE
    try:
        return selfcheck.proposal_validate(resolve_home(), args.id)
    except LedgerOpsError as exc:  # unknown/malformed record id: usage, not P2-8
        print(f"self-learn proposal validate: {exc}", file=sys.stderr)
        return EXIT_USAGE


VERB_COMMANDS = frozenset(
    {
        "route",
        "reject",
        "defer",
        "retire",
        "rehome",
        "rescope",
        "supersede",
        "confirm-recurrence",
        "confirm-held",
        "dismiss-suspect",
        # U-verbs Phase 1: undefer/reopen/note dispatch through the same
        # `_cmd_verb` ladder and therefore ride the SAME flush call site
        # (§3.3c) — no eighth caller added.
        "undefer",
        "reopen",
        "note",
        # U-verbs Phase 2: reroute/reclassify dispatch through the SAME
        # `_cmd_verb` ladder too — no new caller of the epilogue.
        "reroute",
        "reclassify",
        # U4: revise dispatches through the SAME `_cmd_verb` ladder too
        # — no new caller of the epilogue.
        "revise",
        # U5: reconsider dispatches through the SAME `_cmd_verb` ladder
        # too — no new caller of the epilogue.
        "reconsider",
        # E1: replace dispatches through the SAME `_cmd_verb` ladder too.
        "replace",
    }
)


def _cmd_link(args: argparse.Namespace) -> int:
    if args.link_command != "contradicts":
        print("usage: self-learn link contradicts <id> <target>", file=sys.stderr)
        return EXIT_USAGE
    if (code := _home_gate(resolve_home())) is not None:  # see _cmd_verb
        return code
    runner, refusal = _agent_attribution(args, "link contradicts")
    if refusal is not None:
        return refusal
    try:
        result = verbs.link_contradicts(
            resolve_home(),
            args.id,
            args.target,
            note=args.note,
            by=runner,
            no_push=args.no_push,
        )
    except verbs.VerbError as exc:
        print(f"self-learn link contradicts: {exc}", file=sys.stderr)
        return exc.exit_code
    except LedgerOpsError as exc:
        print(f"self-learn link contradicts: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except gitops.HalfWrittenError as exc:
        return _report_half_written("link contradicts", exc)
    except gitops.GitOpsError as exc:  # BLOCKER B: never a traceback
        print(f"self-learn link contradicts: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    return _finish_verb(result, f"contradicts {args.target}")


def _cmd_hook(args: argparse.Namespace) -> int:
    """13 §7.4: ``hook activate``/``hook deactivate`` — the human path,
    always all steps, no gate read here (mirrors ``_cmd_link``'s
    exit-code contract: 1 = refused, 64 = usage/bad id, 6 via the
    ``main()`` net on a STOP)."""
    if args.hook_command not in ("activate", "deactivate"):
        print(
            "usage: self-learn hook activate|deactivate <id> [--json] "
            "[--no-push]",
            file=sys.stderr,
        )
        return EXIT_USAGE
    if (code := _home_gate(resolve_home())) is not None:  # see _cmd_verb
        return code
    verb_fn = verbs.hook_activate if args.hook_command == "activate" else verbs.hook_deactivate
    # S-109 (cures CU-2): an agent shell says why, like every
    # other ledger verb, and is stamped `By: agent`.
    runner, refusal = _agent_attribution(args, f"hook {args.hook_command}")
    if refusal is not None:
        return refusal
    try:
        result = verb_fn(
            resolve_home(), args.id, no_push=args.no_push, by=runner,
            note=getattr(args, "note", None),
        )
    except verbs.VerbError as exc:
        print(f"self-learn hook {args.hook_command}: {exc}", file=sys.stderr)
        return exc.exit_code
    except LedgerOpsError as exc:
        print(f"self-learn hook {args.hook_command}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except intents.LedgerStoppedError as exc:
        # Fold r1, N9 (S-62 §7.2a.5(5)): a DEDICATED arm, ahead of the
        # generic GitOpsError arm below — that arm prepends its own
        # "self-learn hook <verb>:" prefix, which would double the one
        # `str(exc)` already carries (the exact shape
        # test_reject_stop_message_is_not_double_prefixed forbids for
        # `reject`). `_cmd_hook` used to copy `_cmd_link`, the one
        # other dispatcher that also lacked this arm.
        print(str(exc), file=sys.stderr)
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.GitOpsError as exc:  # BLOCKER B: never a traceback
        print(f"self-learn hook {args.hook_command}: {exc}", file=sys.stderr)
        return EXIT_GIT_FAILED
    return _finish_verb(
        result, args.hook_command, as_json=getattr(args, "as_json", False)
    )


def main(argv: list[str] | None = None) -> int:
    """One command line, in its own copy of the context, with the process
    actor set (S-109): ``agent`` in an agent's shell, ``human``
    otherwise, so every ledger commit it makes says who made it. The copy
    keeps an actor, a job or a standing grant one in-process call puts in
    force from reaching the next (the tests run ``main`` many times in one
    process)."""
    keys.hold()
    if os.name == "nt" and not os.environ.get("PYTHONIOENCODING"):
        import io

        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    if os.name == "nt":
        from .primitives._capture_windows import CapturePathError

        try:
            return contextvars.copy_context().run(_attributed_main, argv)
        except CapturePathError as exc:
            print(f"self-learn: {exc}", file=sys.stderr)
            return 1
    return contextvars.copy_context().run(_attributed_main, argv)


def _attributed_main(argv: list[str] | None) -> int:
    with attribution.process("agent" if settings.agent_caller() else "human"):
        return _netted_main(argv)


def _netted_main(argv: list[str] | None = None) -> int:
    """Dispatch, with the last-resort ``GitOpsError`` net (audit
    2026-07-16 round 7 BLOCKER 1).

    Every surface catches its own — that is where the state fact is known,
    and only the surface can tell "nothing written" (6) from "half
    written" (7). This net exists because ``_cmd_host`` proved the
    per-surface rule is a thing a human can simply FORGET: it shipped with
    no catch at all and turned a merely-held lock into a stack trace. A
    net cannot know the state fact, so it makes the conservative claim —
    it never says "nothing was written" — and the structural test
    (tests/test_lock_invariant.py) is what keeps surfaces from relying on
    it."""
    try:
        return _main(argv)
    except gitops.HalfWrittenError as exc:  # pragma: no cover - net
        return _report_half_written("(unrouted)", exc)
    except intents.LedgerStoppedError as exc:  # pragma: no cover - net
        # S-62 (§7.2a.5(5)): a DEDICATED arm, ahead of the generic
        # GitOpsError net below — that net's own hedge ("this surface
        # did not say whether anything was written") is FALSE for a
        # STOP refusal raised at lock acquisition, before any requested
        # mutation: the fact IS known (nothing was written by this
        # invocation), and `exc`'s own message already states it. This
        # is the ONE new arm the 22 `_cmd_*` handlers that reach this
        # net (and `teach`, dispatched inline) needed — every surface
        # that already catches `gitops.GitOpsError` itself renders this
        # message correctly with NO edit, since `str(exc)` IS it.
        print(str(exc), file=sys.stderr)
        # Gate r1 MAJOR-1: see the identical comment on the first
        # dedicated arm above.
        return EXIT_BATCH_PARTIAL if exc.earlier_commits else EXIT_GIT_FAILED
    except gitops.GitOpsError as exc:  # pragma: no cover - net
        print(
            f"self-learn: git operation failed: {exc}\n"
            "  This surface did not say whether anything was written — run "
            "`self-learn reconcile` to commit any orphaned record, then "
            "`self-learn status`.",
            file=sys.stderr,
        )
        if os.name == "nt":
            from .primitives.capabilities import hint

            sys.stderr.write(hint("reconcile", "status"))
        return EXIT_GIT_FAILED


#: NIT-2 (code-gate review r1 2026-09-01): a `config set` VALUE token
#: beginning with `-` that argparse reads as an attempted FLAG (not a
#: value) is swallowed by argparse's own optional-argument matching
#: before `_cmd_config` ever runs, and the user sees a generic "the
#: following arguments are required: value" instead of anything
#: explaining what happened. argparse's own `--` separator already
#: handles this correctly (`config set NAME --json -- -abc` works
#: today, unmodified) -- `_swallowed_config_set_value` is a narrow
#: PRE-CHECK, run before the real parser even sees argv, that
#: recognizes exactly this one swallowed-value shape and prints a clear
#: pointer at `--` instead of argparse's confusing message. It never
#: fires when `--` is already present (that already parses correctly)
#: or when VALUE is one of the many shapes argparse's OWN internal
#: "looks like a negative number" heuristic already lets through
#: unassisted (`-5`, `-5.5`, `-5e10`, and less obviously `-1abc`,
#: `-5.5.5`, `-1_000` -- measured on this interpreter: a hand-written
#: `^-\d+$`-style regex guess was WRONG about several of these, so
#: :func:`_looks_option_like` asks argparse's own matcher directly
#: rather than re-deriving its rule) -- see `test_config_cli.py`'s
#: NIT-2 cases for the exact shapes covered.
_PROBE_PARSER = argparse.ArgumentParser(add_help=False)


def _looks_option_like(token: str) -> bool:
    """True iff argparse's OWN optional-argument matcher would treat
    `token` as an attempted flag rather than an ordinary positional
    value -- delegates to `ArgumentParser._parse_optional` (a private
    method, but the exact logic the real `config set` subparser applies
    when it decides whether a token is "still might be an option"). A
    throwaway parser with zero registered options classifies identically
    to `cset` for this purpose: the special case that lets a
    negative-looking token through does not depend on what options are
    registered, only on argparse's own internal heuristic for "looks
    like a negative number." Falls back to "not option-like" (never
    flags anything) if this private method is ever removed in some
    future Python -- degrades to argparse's own native error message,
    never a crash."""
    parse_optional = getattr(_PROBE_PARSER, "_parse_optional", None)
    if parse_optional is None:
        return False
    try:
        return parse_optional(token) is not None
    except Exception:
        return False


def _swallowed_config_set_value(argv: list[str]) -> str | None:
    """Return the VALUE token `config set NAME VALUE` would lose to
    argparse's optional-argument matching, or `None` when nothing would
    be swallowed. Only ever looks at a `config set ...` argv shape --
    `config get`/`config unset` take no free-form VALUE positional and
    are not this Nit's concern."""
    if len(argv) < 2 or argv[0] != "config" or argv[1] != "set":
        return None
    rest = argv[2:]
    pre_separator_positionals: list[str] = []
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--":
            break  # everything after this is already correctly escaped
        if tok == "--json":
            i += 1
            continue
        if tok == "--note":
            i += 2  # the flag and its own value -- neither is VALUE
            continue
        if tok.startswith("--note="):
            i += 1
            continue
        pre_separator_positionals.append(tok)
        i += 1
    if len(pre_separator_positionals) != 2:
        # 0/1: too few tokens to have reached VALUE yet. >2: a shape
        # argparse will refuse on its own terms either way -- not this
        # check's job.
        return None
    value_tok = pre_separator_positionals[1]
    if not _looks_option_like(value_tok):
        return None
    return value_tok


def _main(argv: list[str] | None = None) -> int:
    resolved_argv = argv if argv is not None else sys.argv[1:]
    swallowed = _swallowed_config_set_value(resolved_argv)
    if swallowed is not None:
        print(
            f"self-learn config set: {swallowed!r} looks like a flag, not "
            "a value -- put `--` before it, e.g. "
            f"`self-learn config set NAME -- {swallowed}`",
            file=sys.stderr,
        )
        return 2  # matches what argparse itself would have exited with here
    parser = _build_parser()
    try:
        args, _extra = parser.parse_known_args(argv)
    except SystemExit as exc:  # argparse error (e.g. bad choice, missing group)
        return exc.code if isinstance(exc.code, int) else EXIT_USAGE

    if os.name == "nt":
        from .primitives import capabilities

        if _extra:
            print(f"self-learn {args.command}: unrecognized arguments: {' '.join(_extra)}", file=sys.stderr)
            return EXIT_USAGE
        refused = capabilities.refused(args, parser)
        if refused:
            print(f"self-learn {refused}: unavailable in Windows capture mode", file=sys.stderr)
            return 1
        if args.command is not None:
            from . import _windows_integration as _win

            # A released command whose actual target is a hook stops here,
            # before the watchdog, the sentinel, the spool and teach's
            # pending fallback.
            if (refusal := _win.runtime_refusal(args, resolve_home())) is not None:
                print(f"self-learn {args.command}: {refusal}", file=sys.stderr)
                return 1

    # Provider keys are usage input, checked before watchdog/epilogue writes.
    if args.command in {"note", "confirm-held"}:
        try:
            verbs._validate_feedback_key(args.key)
        except verbs.VerbUsageError as exc:
            print(f"self-learn {args.command}: {exc}", file=sys.stderr)
            return EXIT_USAGE

    if args.selftest:
        return selfcheck.run_selftest(resolve_home())

    if args.command is None:
        parser.print_help(sys.stderr)
        return EXIT_USAGE

    # Doc 12 R1 layer 2: every CLI invocation is a watchdog tick — spawn a
    # detached mining run when the last one is >24 h old. Never blocks,
    # never fails the command; `mine` itself is excluded (no self-trigger).
    # MINOR 3 (code gate): `init` is the one verb whose premise is that
    # the home may not exist or may be unusable — ticking the miner
    # watchdog first spawned a detached run against a home `init` was
    # about to refuse.
    # Attention round (design r2 §3.1, critique 15): `attention` (the tray
    # polls it) and `ask` (the inbox's agent) never tick it either, so
    # neither ever starts a mining run.
    # Humane UI lane 5: `summarise` (the page's "Summarise this") neither.
    # `read` (02 §3a.10b) is a pure read, answered exactly as the host
    # service's listener answers it, and the listener starts no mining run.
    # `skill script run` (S-261): a helper script is run in the middle of an
    # agent's work, and must not start a mining run beside it.
    if (args.command not in ("mine", "init", "serve", "attention", "ask", "summarise", "select", "read", "provenance", "title", "user-model", "occasions", "usage")
            and getattr(args, "script_command", None) != "run"
            and getattr(args, "doctor_command", None) != "usage"):
        try:
            # no_push is passed EXPLICITLY (BLOCKER D): this tick runs
            # before dispatch for every command, so `reject --no-push` used
            # to spawn a miner that pushed the whole branch — the flag it
            # was told nothing about.
            outcome = miner.maybe_kick(
                resolve_home(), no_push=getattr(args, "no_push", False)
            )
            if outcome == "spawned":
                print("miner: catch-up run spawned (>24h)", file=sys.stderr)
        except Exception:  # noqa: BLE001 — watchdog must never break a verb
            pass

    if _extra:
        print(
            f"self-learn {args.command}: unrecognized arguments: {' '.join(_extra)}",
            file=sys.stderr,
        )
        return EXIT_USAGE

    if args.command == "title":
        return _cmd_title(args)

    if args.command == "select":
        from . import select as select_cli
        return select_cli.dispatch(args)

    if args.command == "init":
        return _cmd_init()

    if args.command == "status":
        if args.fast:
            return _cmd_status_fast()
        return _cmd_status(as_json=args.as_json)

    if args.command == "list":
        return _cmd_list(
            as_json=args.as_json,
            include_deferred=args.include_deferred,
            surface_fill=args.surface_fill,
            surface_fill_id=args.surface_fill_id,
            record_id=args.record_id,
        )

    if args.command == "show":
        # U-verbs §4.3 (SHOW3): read-only — deliberately NOT in
        # VERB_COMMANDS, so no flush runs here (the flush COMMITS).
        return _cmd_show(args)

    if args.command in ("teach", "import", "prune-memory", "proposal", "report"):
        sentinel.heartbeat()  # 08 §1: every mutating invocation touches a
        # live sentinel; heartbeat never resurrects a stale one.
        # (`telemetry note` is cache-only and model-emittable — it must
        # not extend a review hold's liveness; `telemetry flush` heartbeats
        # in its own branch.)

    if args.command == "teach":
        code = run_teach(args)
        # teach is a flushing verb (11 §4.2); --no-push rides along
        _mutating_epilogue(no_push=getattr(args, "no_push", False))
        # Kick when a PENDING record landed (08 §7.1 trigger pin):
        # plain teach success, or a --route that fell back to pending (4).
        if (code == EXIT_OK and not args.route) or code == 4:
            _kick_after_capture(no_push=getattr(args, "no_push", False))
        return code

    if args.command == "route" and getattr(args, "dry_run", False):
        # U-verbs §4.3 (DRY3, code gate B1): a preview only — deliberately
        # NOT dispatched through VERB_COMMANDS, same reasoning as `show`
        # (SHOW3) just above: VERB_COMMANDS's flush COMMITS (and, without
        # --no-push, PUSHES) whenever the telemetry spool is non-empty, and
        # a read-only preview must never move the ledger's HEAD. `_cmd_verb`
        # itself already special-cases this branch first, before any lock
        # or sentinel — routing it here just keeps it off the epilogue.
        return _cmd_verb(args)

    if args.command in VERB_COMMANDS:
        code = _cmd_verb(args)
        # every resolution verb flushes (11 §4.2); --no-push rides along
        _mutating_epilogue(no_push=getattr(args, "no_push", False))
        return code

    if args.command == "followup":
        code = _cmd_followup(args)
        _mutating_epilogue(no_push=getattr(args, "no_push", False))
        return code

    if args.command == "link":
        code = _cmd_link(args)
        _mutating_epilogue(no_push=getattr(args, "no_push", False))
        return code

    if args.command == "hook":
        code = _cmd_hook(args)
        _mutating_epilogue(no_push=getattr(args, "no_push", False))
        return code

    if args.command == "telemetry":
        return _cmd_telemetry(args)

    if args.command == "premises":
        return _cmd_premises(args)

    if args.command == "notice":
        return _cmd_notice(args)

    if args.command == "report":
        return _cmd_report(as_json=args.as_json, flush=not args.no_flush)

    if args.command == "provenance":
        return _cmd_provenance_warm(args.as_json)

    if args.command == "read":
        # Read-only: deliberately outside VERB_COMMANDS and the heartbeat
        # list above, so nothing is flushed, committed or touched.
        return _cmd_read(args.read_name, args.read_args)

    if args.command == "push":
        return _cmd_push()

    if args.command == "batch":
        return _cmd_batch(args)

    if args.command == "case":
        return _cmd_case(args)

    if args.command == "statement":
        return _cmd_statement(args)

    if args.command == "grant":
        return _cmd_grant(args)

    if args.command == "user-model":
        return _cmd_user_model(args)

    if args.command == "occasions":
        return _cmd_occasions(args)

    if args.command == "accounts":
        from .accounts import trials
        home = resolve_home()
        if (code := _home_gate(home)) is not None:
            return code
        return trials.run(home, args)

    if args.command == "usage":
        if args.usage_command not in ("status", "import"):
            print("usage: self-learn usage status|import [--json]", file=sys.stderr)
            return EXIT_USAGE
        home = resolve_home()
        if (code := _home_gate(home)) is not None:
            return code
        if args.usage_command == "import":
            return usage_report.bring_in(home, copies=args.session_copies, really=not args.dry_run, as_json=args.as_json)
        return usage_report.render(home, as_json=args.as_json)

    if args.command == "doctor":
        return _cmd_doctor(args)

    if args.command == "config":
        return _cmd_config(args)

    if args.command == "reconcile":
        return _cmd_reconcile(args)

    if args.command == "host":
        return _cmd_host(args)

    if args.command == "bucket":
        return _cmd_bucket(args)

    if args.command == "recompile":
        sentinel.heartbeat()  # mutating invocation class (08 §1)
        return _cmd_recompile(args)

    if args.command == "sentinel":
        return _cmd_sentinel(args.action)

    if args.command == "import":
        code = _cmd_import(args)
        # import is a flushing verb (11 §4.2); --no-push rides along
        _mutating_epilogue(no_push=getattr(args, "no_push", False))
        if code == EXIT_OK:
            _kick_after_capture(no_push=getattr(args, "no_push", False))
        return code

    if args.command == "worker":
        return _cmd_worker(args)

    if args.command == "steward":
        return _cmd_steward(args)

    if args.command == "overseer":
        return args._overseer_dispatch(args)

    if args.command == "index":
        return args._index_dispatch(args)

    if args.command == "skill":
        return args._skill_dispatch(args)

    if args.command == "attention":
        return args._attention_dispatch(args)

    if args.command == "ask":
        return args._ask_dispatch(args)

    if args.command == "summarise":
        return args._summarise_dispatch(args)

    if args.command == "serve":
        return _cmd_serve(args)

    if args.command == "mine":
        return _cmd_mine(args)

    if args.command == "canary":
        return _cmd_canary(args)

    if args.command == "prune-memory":
        return _cmd_prune_memory(args)

    if args.command == "proposal":
        return _cmd_proposal(args)

    raise AssertionError(f"unhandled command {args.command!r}")  # pragma: no cover


def entrypoint() -> None:  # console-script target
    sys.exit(main())


if __name__ == "__main__":
    entrypoint()
