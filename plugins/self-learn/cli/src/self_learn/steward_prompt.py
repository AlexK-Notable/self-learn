"""steward_prompt.py — the steward's packet (U9; plan-steward §4.1),
the text the runner hands to a Fable session, one per model call.

The appended system prompt contains the method, conditions, user model,
open parked cases and output contract. Each packet reads current ledger
evidence so a hold or a model update made during a run appears in the next
packet. Unchanged evidence forms a reusable prompt prefix. The user
message opens with containment, then any sent-back lines or workspace
questions, followed by the selected lessons' briefs.

**The briefs (U3a, 2026-09-27).** A brief is no longer the analyst's card.
Each input -- a pending lesson, a reconsider input, a suspected rule
violation, a routed lesson whose premise moved, or a placed lesson whose
premises are to be written -- is rendered by
:mod:`steward_inputs`: the record's own lesson sections, an evidence pack built by code (every quote checked against its
transcript, a bounded excerpt around it), the closest existing lessons and
the links that batched it. The runner builds those (it holds the index and
the packet's group) and passes them as ``briefs``; a caller that passes
none gets them built here without the index. The analyst's proposal files
are not read by this module at all. Every transcript read goes through
:mod:`refs` (redacted excerpts); this module itself never writes the
ledger, takes no lock, and never reads ``hosts.yaml`` or ``settings.json``
-- the conditions come through :func:`conditions.steward_feed`.

**Input shape.** Each dict in ``inputs`` carries ``"id"`` (the record id)
and optionally ``"kind"`` (:data:`steward_inputs.INPUT_KINDS`, default
``lesson``), ``"reason"`` (a reconsider input's; since S-88 also a
deferred lesson's that no case covers), ``"events"`` (a suspected
violation's fire events), ``"occasions"`` (what a placed lesson's occasions
say has to change), ``"moved"`` (a ``premise-moved`` input's facts,
for instance a closed follow-up) and ``"predecessor"`` (the case whose own
"what would change this decision" that brief quotes). **Ordering is the
caller's job.** ``assemble`` renders ``inputs`` in the exact order the caller passes
them -- it never sorts or reorders.

**"Later observations", evidence-only view, and the blind default
(plan §4.1 item 5; this unit's own reading).** `cases.show`'s BLIND
default (kept, as the brief directs) renders sections 1/2/4 only —
section 6, "Later observations", is excluded by `cases._BLIND_SECTIONS`
by design. Rendering "every Later observations entry newer than
`steward.last_run_at`" (plan §4.1) therefore needs one additional,
narrow full-view read (`cases.show(..., evidence_only=False)`) per open
case, from which ONLY the "Later observations" section text is taken —
sections 3/5 (Decision, Application) from that full read are never
rendered anywhere. When `run.last_run_at` is `None` (no prior run),
every "Later observations" line is treated as newer than never — all of
them render. This makes an observation's free text (`cases.observe`'s
`text` argument) the ONE section-6 channel that reaches the steward at
all — U10/O-3 should know that text is constrained only by a secret
scan and a heading refusal (`cases._scan_or_refuse` /
`cases._refuse_headings`), never by anything narrower this module
adds."""

from __future__ import annotations

import io
import json
import re
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.emitter import Emitter

from . import always_loaded
from . import prompt_platform
from . import batch
from . import cases
from . import conditions
from . import ledger_ops
from . import lesson_writing
from . import premises
from . import records
from . import skill_registry
from . import verbs
from . import statements
from . import steward_inputs
from .portrait import view as portrait_view
from . import worker
from .conditions import Item

__all__ = [
    "RunContext",
    "Block",
    "Packet",
    "OUTPUT_CONTRACT",
    "RUNNER_ONLY_PARKED_REASONS",
    "STAGE_EXAMPLES",
    "AUTHORITY_EXAMPLES",
    "SKILL_PROPOSAL_EXAMPLES",
    "assemble",
    "withheld",
]

Block = tuple[str, str]

#: The seven block names, in the order the model reads them (2026-09-26):
#: the shared part (the appended system prompt) first, then the per-packet
#: part (the user message). §4.1's order holds within each part.
_BLOCK_ORDER = (
    "method",
    "conditions",
    "user_model",
    "open_cases",
    "output_contract",
    "containment",
    "briefs",
)

#: Ledger evidence belongs to every packet. Re-render it so a new hold or
#: maintenance write is visible immediately; identical bytes reuse the prefix.
SHARED_BLOCKS = frozenset({"method", "conditions", "user_model", "open_cases", "output_contract"})

#: How the user message of a steward session begins: the prefix
#: `miner.SELF_PROMPT_HEADERS` carries, so the nightly miner never reads the
#: steward's own sessions (2026-10-06). DERIVED, not typed a second time: since
#: 2026-09-26 (faa1853) the user message is the first block a run does not
#: share (the method rides in the appended system prompt), and `assemble`
#: writes every block as `=== <name> ===`. Before that date the whole brief
#: was the user message and `containment` came first in it too, so this one
#: opening covers every steward session there has been. It is NOT
#: `=== method ===`: the method block never began a user message, and a
#: person who pastes a brief that opens with it is not one of self-learn's
#: agents. `tests/test_miner_self_sessions.py` builds real packets, and the
#: whole brief as it was sent before faa1853, and checks them.
SESSION_OPENINGS = (
    f"=== {next(name for name in _BLOCK_ORDER if name not in SHARED_BLOCKS)} ===",
)

#: Container reading order for the user-model block (plan §4.1 item 3):
#: own words -> seen readings -> declared conditions -> provisional
#: readings -> observed regularities. NOT the interface draft §3.1
#: table's alphabetical A-E listing (that table enumerates the
#: document's storage containers, not a reading order) -- no
#: disagreement to flag, the two describe different things.

_OBS_LINE_RE = re.compile(r"^-\s+obs-[0-9a-f]{8}\s+(\S+)")


@dataclass(frozen=True)
class RunContext:
    run_id: str
    stage_dir: Path
    packet_index: int
    packet_count: int
    last_run_at: str | None
    verbs_the_runner_executes: tuple[str, ...]


@dataclass(frozen=True)
class Packet:
    blocks: tuple[Block, ...]
    #: Every block, in `blocks`' order -- what the model reads, end to end.
    text: str
    withheld: tuple[str, ...]
    #: The blocks in `SHARED_BLOCKS`: the appended system prompt.
    shared: str = ""
    #: Every other block: the user message.
    per_packet: str = ""


#: The six stage files a steward session may write. The KEYS are the
#: runner's whitelist (`steward._check_stage` refuses any other
#: file); the values are one line each on what the file is for. The
#: FORMATS are not written here by hand: `_render_output_contract` builds
#: them from the constants the checkers themselves read (`cases.KINDS`,
#: `batch.PERMITTED_KEYS`, ...), so the brief cannot drift from the code.
#:
#: Rewritten 2026-09-20. The first version was written before the code
#: that reads these files existed, and described the finished six-section
#: case DOCUMENT `cases.record` renders, not the YAML file the steward has
#: to write. On the first real run (2026-09-19) each session spent about
#: 30 of its ~110 tool calls reading this package's source to find the
#: real formats -- "Now finding the runner code that parses the stage
#: files, so the format I write validates."
OUTPUT_CONTRACT: dict[str, str] = {
    "cases/*.yaml": "one file per decision: what you decided about which lessons, and why",
    "sheets/*.yaml": "one file per case, same file name: the actions the runner applies for that case",
    "revisions.yaml": "optional: reword a lesson's sentence (never its claim) before its case's sheet applies",
    "statements.yaml": "optional: something the user said, pointed at where they said it",
    "model-updates.yaml": "optional: a provisional reading of the user, or a lapse of an existing entry",
    "parked.yaml": "optional: a further question for the overseer",
    "overseer-notes.yaml": "optional: a note for the overseer on a lesson it holds",
}

#: `parked_reason` values a RUNNER writes and a model never chooses
#: (02-schema §3a; `steward._check_stage` refuses them in a
#: staged case). Lives here so the brief and the checker share one set.
RUNNER_ONLY_PARKED_REASONS = frozenset(
    {"attempts-exhausted", "ledger-refused", "plain-host-committed-file"}
)

#: S-71 §4.6: the output contract's one sentence on what becomes of a line
#: the ledger refuses.
_REFUSED_LINE_SENTENCE = (
    "A lesson whose line the ledger refuses is either sent back to you on a later night "
    "(once) or parked for the overseer; a refusal is never retried unchanged unless it "
    "was git trouble or a target file with uncommitted edits."
)

#: S-71 §4.6: the block a lesson sent back comes with, and the instruction
#: that closes it, exactly.
SENT_BACK_TITLE = "LESSONS SENT BACK TO YOU"
SENT_BACK_INSTRUCTION = (
    "Your earlier decision for these lessons could not be applied as written. Decide "
    "again: you may write a different line, choose a different destination or verb, or "
    "park the case with the reason that names its question. Do not write the same line "
    "again."
)

#: Sheet verbs the brief does not list: a pre-rename alias (S-67) only
#: adds a second spelling to get wrong. The set lives in `batch`, which
#: owns the alias -- `tests/test_rename_retire.py` confines the old word
#: to an allowlist of modules, and this one is rightly not on it.
_UNLISTED_SHEET_VERBS = batch.SHEET_VERB_ALIASES

#: Worked examples: two decided cases and one parked case, each with its
#: sheet, plus a revision, a statement and a user-model update.
#: `parked.yaml` has none on purpose: it is never how a lesson of the
#: packet is parked, and an example would invite exactly that.
#: Every one is fed through the REAL
#: checker in `tests/test_steward_output_contract.py` -- the stage
#: validator, `cases.record`, `statements.add`, `user_model.add_entry` --
#: so an example that stops being valid fails the suite instead of
#: misleading the model. Every id, path and sentence is invented.
STAGE_EXAMPLES: dict[str, str] = {
    "cases/shell-quoting.yaml": """\
kind: resolution
trigger: nightly
outcome: route
records: [lrn-0a1b2c3d]
scope: user
question: >-
  Should the lesson about quoting shell variables become standing guidance?
evidence:
  - ref: "ledger@4f2a9c1:user/shell/lrn-0a1b2c3d.yaml#L3-5"
    quote: "unquoted variables split on spaces"
  - ref: "transcript:example-session#L212"
    quote: "quote it, this bit me twice already"
decision:
  verb: route
  because: >-
    The lesson is specific, it recurred, and no existing guidance covers it.
  confidence: settled
  what_would_change:
    - "guidance that already says this turns up in an always-loaded file"
dependencies:
  statements: []
  user_model: []
  conditions: []
  capabilities: []
""",
    "sheets/shell-quoting.yaml": """\
version: 1
case: $CASE_ID
items:
  - id: lrn-0a1b2c3d
    verb: route
    dest: claude-md:rules:shell
    rules_paths: ["**/*.sh"]
    note: recurred twice; nothing existing covers it; the rule loads when a shell script is read
""",
    "cases/two-duplicates.yaml": """\
kind: resolution
trigger: nightly
outcome: reject
records: [lrn-1b2c3d4e, lrn-2c3d4e5f]
scope: user
question: >-
  Two lessons say the same one-off thing about a single afternoon; keep either?
evidence:
  - ref: "ledger@4f2a9c1:user/misc/lrn-1b2c3d4e.yaml#L3-4"
    quote: "the build was slow that day"
  - ref: "ledger@4f2a9c1:user/misc/lrn-2c3d4e5f.yaml#L3-4"
    quote: "builds were slow this afternoon"
decision:
  verb: reject
  because: >-
    Both describe one afternoon, not a practice; neither would change what a later session does.
  confidence: settled
dependencies:
  statements: []
  user_model: []
  conditions: []
  capabilities: []
""",
    "sheets/two-duplicates.yaml": """\
version: 1
case: $CASE_ID
items:
  - id: lrn-1b2c3d4e
    verb: reject
    note: a one-off observation, not a practice
  - id: lrn-2c3d4e5f
    verb: reject
    note: the same one-off observation as lrn-1b2c3d4e
""",
    "cases/whose-call.yaml": """\
kind: parked
trigger: nightly
outcome: parked
parked_for: overseer
parked_reason: authority-unclear
records: [lrn-3d4e5f6a]
scope: "project:/srv/example-repo"
question: >-
  May a lesson learned in one project change guidance that every project loads?
evidence:
  - ref: "ledger@4f2a9c1:projects/example-repo/lrn-3d4e5f6a.yaml#L3-6"
    quote: "always run the formatter before committing"
decision:
  verb: defer
  because: >-
    The lesson is sound for this project. Widening it to every project is a call about the
    user's other work that nothing in the evidence lets me make. Tentative answer, held
    loosely: keep it here and look again once a second project shows the same need.
  confidence: provisional
  what_would_change:
    - "the user says the formatter rule is meant for every project"
dependencies:
  statements: []
  user_model: []
  conditions: []
  capabilities: []
""",
    "sheets/whose-call.yaml": """\
version: 1
case: $CASE_ID
items:
  - id: lrn-3d4e5f6a
    verb: defer
    note: tentative only; parked for the overseer, so this is recorded and not applied
""",
    "revisions.yaml": """\
entries:
  - case: shell-quoting
    id: lrn-0a1b2c3d
    section: Instruction
    text: Quote every shell variable expansion unless word splitting is wanted.
    because: the original sentence named one variable; the lesson is general
""",
    "statements.yaml": """\
entries:
  - verbatim: "quote it, this bit me twice already"
    source:
      message_ref: "transcript:example-session#L212"
    answers:
      kind: instruction
    scope:
      level: user
""",
    "model-updates.yaml": """\
entries:
  - action: add
    container: C
    source: system-reading
    title: Prefers a general rule over a list of cases
    because: asked twice for the general form of a lesson that named one case
    ref: "transcript:example-session#L212"
    statements: [stmt-0a1b2c3d]
  - action: lapse
    id: um-0a1b
    changed_condition: the project this reading came from was archived
""",
}

#: U3b (2026-09-28): one worked case/sheet pair for each of the steward's
#: authorities this unit added -- always-loaded, hook, re-deciding a placed
#: lesson, a path-scoped rule's globs. Kept apart from `STAGE_EXAMPLES`
#: (one coherent packet the whole-stage check validates together); each
#: pair here is fed through the same checkers in
#: `tests/test_u3b_steward_authority.py`.
#: E3b (2026-10-11, D-AUTHOR §2.13): two pairs for `replace` --
#: `correct-the-lesson` (a pending lesson whose claim is wrong, replaced by
#: the form its evidence shows) and `widen-the-trigger` (a reconsider of
#: the case that placed a lesson, from a fire, replacing that lesson). Both
#: carry `decision.rewrite`, which the runner requires of a replace.
AUTHORITY_EXAMPLES: dict[str, str] = {
    "cases/every-session.yaml": """\
kind: resolution
trigger: nightly
outcome: route
records: [lrn-4e5f6a7b]
scope: user
question: >-
  Should the lesson that a background job cannot answer a password prompt be in every session?
evidence:
  - ref: "transcript:example-session#L40"
    quote: "the job hung on the password prompt until it timed out"
  - ref: "ledger@4f2a9c1:user/shell/lrn-4e5f6a7b.yaml#L3-6"
    quote: "a background job has no terminal to type a password into"
  - ref: "file@4f2a9c1:references/shell.md#L12"
    quote: "background jobs cannot answer prompts"
decision:
  verb: route
  because: >-
    Any task may start a background job, the hang is silent, and the shelf line did not stop it.
  confidence: settled
  always_loaded:
    always_applies:
      because: any session can start a background job, and nothing it reads first warns it
      refs: ["transcript:example-session#L40"]
    missing_costs_more:
      because: the job hangs silently until it times out; no error names the prompt
      refs: ["transcript:example-session#L40", "ledger@4f2a9c1:user/shell/lrn-4e5f6a7b.yaml#L3-6"]
    cheaper_fixes_fail:
      because: the same lesson already sat on the shell shelf and the hang came back
      refs: ["file@4f2a9c1:references/shell.md#L12"]
dependencies:
  statements: []
  user_model: []
  conditions: []
  capabilities: []
""",
    "sheets/every-session.yaml": """\
version: 1
case: $CASE_ID
items:
  - id: lrn-4e5f6a7b
    verb: route
    dest: claude-md
    note: all three always-loaded tests hold; see the case
""",
    "cases/guard-the-database.yaml": """\
kind: resolution
trigger: nightly
outcome: route
records: [lrn-5f6a7b8c]
scope: user
question: >-
  Should editing the service's live database file be blocked by a hook?
evidence:
  - ref: "transcript:example-session#L88"
    quote: "edited data.db while the service was running and lost the change"
  - ref: "ledger@4f2a9c1:user/services/lrn-5f6a7b8c.yaml#L3-6"
    quote: "stop the service before editing its database"
decision:
  verb: route
  because: >-
    The mistake is one tool call on one kind of file, a guard can see it exactly, and it recurred
    after the lesson was on the shelf.
  confidence: settled
dependencies:
  statements: []
  user_model: []
  conditions: []
  capabilities: []
""",
    "sheets/guard-the-database.yaml": """\
version: 1
case: $CASE_ID
items:
  - id: lrn-5f6a7b8c
    verb: route
    dest: hook
    hook:
      rationale: Blocks an Edit or Write of a .db file; every other file, and reading one, stays allowed.
      hook:
        tools: [Edit, Write]
        path_regex: '\\.db$'
        deny_message: stop the service before editing its database file
      examples:
        allow:
          - {tool_name: Edit, tool_input: {file_path: /srv/app/config.yaml}}
          - {tool_name: Write, tool_input: {file_path: /srv/app/notes.md}}
        deny:
          - {tool_name: Edit, tool_input: {file_path: /srv/app/data.db}}
          - {tool_name: Write, tool_input: {file_path: /srv/other/cache.db}}
    note: a guard sees this exact call; the shelf line did not stop it
""",
    "cases/move-off-the-shelf.yaml": """\
kind: reconsider
trigger: nightly
outcome: route
records: [lrn-6a7b8c9d]
scope: "project:/srv/example-repo"
supersedes: case-1a2b3c4d
question: >-
  The lesson sits on the project's reference shelf, which nothing points a task at; move it to
  where its moment happens?
evidence:
  - ref: "case-1a2b3c4d"
    quote: "routed to references/LEARNINGS.md"
  - ref: "transcript:example-session#L310"
    quote: "only relevant when drafting release notes"
decision:
  verb: route
  because: >-
    A shelf is read only when an agent chooses to open it, and its pointer names no subject; the
    moment is editing the release notes, which a path-scoped rule on those files reaches exactly.
  confidence: settled
dependencies:
  statements: []
  user_model: []
  conditions: []
  capabilities: []
""",
    "sheets/move-off-the-shelf.yaml": """\
version: 1
case: $CASE_ID
items:
  - id: lrn-6a7b8c9d
    verb: route
    dest: claude-md:rules:releases
    rules_paths: ["CHANGELOG.md", "docs/releases/*.md"]
    note: moved off the reference shelf; its shelf entry is removed in the same motion
""",
    "cases/rule-for-migrations.yaml": """\
kind: resolution
trigger: nightly
outcome: route
records: [lrn-7b8c9d0e]
scope: "project:/srv/example-repo"
question: >-
  Should the lesson about migration files load only when a migration is being edited?
evidence:
  - ref: "transcript:example-session#L57"
    quote: "the migration was edited after it had already run in production"
decision:
  verb: route
  because: >-
    The moment is reading or editing a file under migrations/, which a path-scoped rule reaches
    exactly; nothing else in a session needs it.
  confidence: settled
dependencies:
  statements: []
  user_model: []
  conditions: []
  capabilities: []
""",
    "sheets/rule-for-migrations.yaml": """\
version: 1
case: $CASE_ID
items:
  - id: lrn-7b8c9d0e
    verb: route
    dest: claude-md:rules:migrations
    rules_paths: ["db/migrations/**/*.sql", "**/migrations/*.py"]
    note: loads when a migration file is read
""",
    "cases/correct-the-lesson.yaml": """\
kind: resolution
trigger: nightly
outcome: replaced
records: [lrn-8c9d0e1f]
scope: skill:release-tools
question: >-
  The lesson says the release script needs a clean tree; the transcript shows it needs a pushed
  tag. Should a new lesson that says what the evidence shows take its place?
evidence:
  - ref: "ledger@4f2a9c1:skills/release-tools/pending/lrn-8c9d0e1f.md#L14-15"
    quote: "the release script refuses to run on a dirty working tree"
  - ref: "transcript:example-session#L77"
    quote: "error: tag v2.3.0 not found on origin -- push the tag first"
decision:
  verb: replace
  because: >-
    The lesson is right that the script refuses, and wrong about why: the refusal in the
    transcript names an unpushed tag, and the tree was clean. A revise may not change what a
    lesson claims, so the corrected form is a new lesson that replaces it.
  confidence: settled
  rewrite:
    ideas:
      - idea: "the release script refuses to run in some state"
        now: loaded
      - idea: "the state is a dirty working tree"
        now: dropped
        why: "wrong: the transcript's refusal names an unpushed tag, on a clean tree"
      - idea: "the session that hit it lost an hour retrying"
        now: context
dependencies:
  statements: []
  user_model: []
  conditions: []
  capabilities: []
""",
    "sheets/correct-the-lesson.yaml": """\
version: 1
case: $CASE_ID
items:
  - id: lrn-8c9d0e1f
    verb: replace
    trigger: "About to run the release script for a version whose tag was made locally."
    instruction: "Push the tag to origin first; the script looks the tag up there and stops if it is missing."
    context: "The first form of this lesson blamed a dirty working tree. The transcript shows a clean tree and an unpushed tag; the session retried for an hour before reading the error."
    dest: skill-md
    because: the claim was wrong; the evidence shows the real cause
""",
    "cases/widen-the-trigger.yaml": """\
kind: reconsider
trigger: nightly
outcome: replaced
records: [lrn-9d0e1f2a]
scope: "project:/srv/example-repo"
supersedes: case-2b3c4d5e
question: >-
  The rule loaded and was broken: its trigger names SQL migrations, and the session edited an
  applied Python migration, read the rule as not applying, and broke the same thing. Should the
  trigger name every migration?
evidence:
  - ref: "case-2b3c4d5e"
    quote: "routed to claude-md:rules:migrations"
  - ref: "ledger@4f2a9c1:projects/example-repo/resolved/lrn-9d0e1f2a.md#L14-15"
    quote: "About to edit a .sql migration that has already been applied"
  - ref: "transcript:example-session#L141"
    quote: "the rule is about .sql files, so editing this applied migration in place is fine"
decision:
  verb: replace
  because: >-
    The rule's instruction is right and its trigger is too narrow: the fire shows the same
    mistake in a Python migration, which the rule's own globs already load it for. A wider
    trigger, in the same file, would have stopped it.
  confidence: settled
  rewrite:
    ideas:
      - idea: "an applied migration is never edited in place; write a new one"
        now: loaded
      - idea: "the rule is about .sql migration files"
        now: dropped
        why: "wrong: the fire is the same mistake in a Python migration"
      - idea: "the incident that taught it, a production database left half-migrated"
        now: context
dependencies:
  statements: []
  user_model: []
  conditions: []
  capabilities: []
""",
    "sheets/widen-the-trigger.yaml": """\
version: 1
case: $CASE_ID
items:
  - id: lrn-9d0e1f2a
    verb: replace
    trigger: "About to edit a migration that has already been applied, SQL or Python."
    instruction: "Write a new migration instead; an applied one has run, and editing it changes nothing in the databases it ran on."
    context: "The first trigger named .sql files only; a session editing an applied Python migration read the rule as not applying (the fire in this case's evidence)."
    dest: claude-md:rules:migrations
    rules_paths: ["db/migrations/**/*.sql", "**/migrations/*.py"]
    because: the trigger was too narrow for the moment the fire shows
""",
}

#: S-107 (skill-writing plan D6, SK-b): one worked
#: skill proposal -- a case parked as `skill-proposal` with its
#: `decision.skill`, and the sheet that is the steward's tentative answer
#: if no skill is made. Kept apart from `AUTHORITY_EXAMPLES`, whose pairs
#: are all decided cases checked as such; this pair is fed through the
#: case writer and the stage check in `tests/test_steward_skill_proposal.py`.
SKILL_PROPOSAL_EXAMPLES: dict[str, str] = {
    "cases/cutting-a-release.yaml": """\
kind: parked
trigger: nightly
outcome: parked
parked_for: overseer
parked_reason: skill-proposal
records: [lrn-a1b2c3d4, lrn-b2c3d4e5]
scope: user
question: >-
  Should these two lessons, with the placed lrn-c3d4e5f6, become one skill for cutting a release?
evidence:
  - ref: "ledger@4f2a9c1:user/release/lrn-a1b2c3d4.yaml#L3-5"
    quote: "push the tag to origin before running the release script"
  - ref: "ledger@4f2a9c1:user/release/lrn-b2c3d4e5.yaml#L3-5"
    quote: "write the changelog entry before bumping the version"
decision:
  verb: propose a skill
  because: >-
    Both lessons are steps of one task, cutting a release, and the placed lrn-c3d4e5f6 is a
    third step of the same task. Read together they are one procedure an agent needs when it
    starts a release, which separate lines do not give it. Whether a skill is worth making is
    the overseer's call. Tentative answer if no skill is made, held loosely: defer both until
    a release shows whether they still apply.
  confidence: provisional
  what_would_change:
    - "a release made without these steps going wrong would weaken the case for a skill"
  skill:
    name: cutting-a-release
    why: three lessons are steps of one release procedure and are needed at the same moment
    lessons: [lrn-a1b2c3d4, lrn-b2c3d4e5, lrn-c3d4e5f6]
dependencies:
  statements: []
  user_model: []
  conditions: []
  capabilities: []
""",
    "sheets/cutting-a-release.yaml": """\
version: 1
case: $CASE_ID
items:
  - id: lrn-a1b2c3d4
    verb: defer
    note: tentative only, if no skill is made; parked as a skill proposal, so not applied
  - id: lrn-b2c3d4e5
    verb: defer
    note: tentative only, if no skill is made; parked as a skill proposal, so not applied
""",
}


def withheld() -> tuple[str, ...]:
    """§4.1's withheld list, verbatim in substance -- never installed as
    prose in the packet; this exists so the run record can print what
    was left out."""
    return (
        "the rejected-classes digest (worker._digest -- the CLI-built "
        "negative-exemplar list `compose_batch_prompt` used to "
        "interpolate before U7) as a 'never' list",
        "the doctrine's §7 'propose only' paragraph (routing-doctrine.md "
        "§7, 'Your boundaries') and §8 paragraph (routing-doctrine.md "
        "§8, 'The decision-support contract (write for the steward "
        "first, the human on presentation)') -- both describe a "
        "different reader",
        "the August reviewer-preference numbers P1-P9 as facts (they "
        "enter only as provisional user-model entries the user has not "
        "yet seen -- there is no review_by field and no expiry, "
        "02-schema.md §3a.4)",
        "other pending records outside the batch, except their ids and "
        "headlines when a brief's 'closest existing lessons' section "
        "names them",
        "transcript text beyond the excerpts an evidence pack shows",
        "the analyst's proposal and card (U3a, 2026-09-27: the steward "
        "reads the lesson and what code checked about it)",
    )


def _render_containment(run: RunContext) -> str:
    lines = [
        f"run: {run.run_id}",
        f"stage directory (the only place you may write): {run.stage_dir}",
        f"packet {run.packet_index} of {run.packet_count}",
        f"last steward run: {run.last_run_at or 'never'}",
        "verbs the runner will execute from your stage files: "
        + (", ".join(run.verbs_the_runner_executes) or "(none declared)"),
        "you cannot run a verb yourself -- you write stage files; the "
        "runner applies them (§6.1, verb authority, not prompt text)",
    ]
    return "\n".join(lines)


#: Rulings the steward's first real run (2026-09-21) went to the repository
#: to find -- five greps of the spec tree for "always-loaded" before it
#: decided a user-scope route. Each headline is QUOTED, not paraphrased,
#: and `tests/test_steward_prompt.py` checks the quote against the spec.
#: U3b (2026-09-28): S-72 supersedes SA-1's trial hold -- the steward
#: decides always-loaded lines and hooks itself; the brief quotes it instead.
STANDING_RULINGS = (
    ("S-23", "The cheap tier is PATHED, not DEMAND — at every scope."),
    (
        "S-72",
        "The steward decides always-loaded lines and hooks itself, under the combined test; "
        "the overseer corrects its mistakes afterwards. SA-1's trial hold is lifted.",
    ),
)


def _render_standing_rulings() -> str:
    lines = [
        "STANDING RULINGS YOU WOULD OTHERWISE GO LOOKING FOR",
        "Whether a lesson may land on an always-loaded line (the managed section of a",
        "CLAUDE.md, or a CLAUDE.local.md) is settled by two decisions in the design authority,",
        "docs/specs/self-learn/03-decisions.md, and by the combined test (method section 14).",
        "You need not open any of them; their headlines:",
    ]
    for number, headline in STANDING_RULINGS:
        note = " (the user's direction, 2026-09-26)" if number == "S-72" else ""
        lines.append(f'  {number}{note}: "{headline}"')
    lines += [
        "An always-loaded line is yours to apply when all three tests of section 14 hold and",
        "the case evidences each. When you cannot tell whether one holds, park the case as",
        "`always-loaded-user-scope` (section 12).",
        "`report.context_budget` in the conditions block shows that file's growth against its",
        "threshold.",
    ]
    return "\n".join(lines)


def _replace_lines() -> list[str]:
    """E3b (D-AUTHOR §2.8, the steward's column): `replace` in the output
    contract -- what it does, the case it goes in, and the two refusals the
    runner's stage check makes of the steward (`steward._steward_replace_problem`),
    with `decision.rewrite`'s shape read from the case writer's own sets."""
    fields = ", ".join(sorted(cases.REWRITE_FIELDS))
    return [
        "  REWRITING A LESSON'S WORDS (`replace`; method sections 7, 10 and 11). A `replace` line",
        "  writes a new lesson from its `trigger` and `instruction` (or `fact`), with an optional",
        "  `context`, that takes over from the line's `id` and from each lesson its `also` names (a",
        "  merge), in one motion; `because` is required. The old lessons stay, marked replaced.",
        "  The case names every lesson the line changes in `records`, and its decision carries",
        "  `rewrite`: `ideas:`, one entry per idea of the old text, each `{idea, now, why}` --",
        "  `now` is `loaded`, `context`, `dropped`, or `field:<name>` with <name> one of",
        # E3b fold (gate N4): the field list on its own line, so no
        # rendered line runs past the contract's width.
        f"  {fields};",
        "  a dropped idea needs `why`. A pending or deferred lesson",
        "  whose claim is wrong: a `kind: resolution` case, outcome `replaced`; name a `dest` to",
        "  place the new lesson, or leave it out and it stays pending. Pending lessons of this",
        "  packet that say one thing: one case, one `replace` line on the first, the rest in",
        "  `also`. A placed lesson: only in a `kind: reconsider` case whose `supersedes` names the",
        "  case that covered it, to correct or widen it -- never to shorten it, and never merged",
        "  through `also`; the runner refuses a replace of a placed lesson in any other case, and",
        "  any merge of one. Park those (`authority-unclear`) with your tentative answer.",
    ]


def _render_lesson_writing() -> str:
    """The shared passage on writing a lesson (E3a), inlined between its
    markers and read from the canonical file at build time. Never a pointer
    to the file: an agent would have to choose to open it."""
    return lesson_writing.inlined() + "\n\n" + lesson_writing.AGENT_SHEET_NOTE


def _render_method() -> str:
    path = worker.package_skill_refs() / "steward-method.md"
    return (
        path.read_bytes().decode("utf-8").rstrip("\n")
        + "\n\n"
        + _render_standing_rulings()
        + "\n\n"
        + _render_lesson_writing()
    )


def _render_user_model(home: Path) -> str:
    try:
        return portrait_view.for_agents(home)
    except Exception as exc:  # noqa: BLE001 -- never blocks assembly
        return f"(user model unavailable: {exc})"


def _escape_cell(value: object) -> str:
    """N3: a declared-condition title or a settings value can legitimately
    contain a ``|`` or a newline; unescaped, either breaks the Markdown
    table row the steward reads (a `|` opens a new column, a newline
    opens a new row). Backslash is escaped first so escaping this
    function's OWN output a second time would not double up."""
    text = str(value)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "\\n").replace(
        "\r", ""
    )


#: 2026-09-26: the conditions block's first line -- how to cite what follows.
CONDITIONS_CITATION_NOTE = (
    "Cite a row as cond:<key>@<observed_at>. Each report section after the table is "
    "headed by its own citation, ready to copy; its text is YAML, and a quote from it "
    "is a verbatim part of a line."
)


def _plain_tree(value: object, *, lookup: bool = False) -> object:
    """A value made safe and deterministic for YAML: mappings with sorted
    keys, tuples as lists, anything unfamiliar as its `str`."""
    if isinstance(value, dict):
        keys = sorted(value, key=str)
        if lookup:
            keys.sort(key=lambda k: {"record_id": 0, "id": 0, "state": 1}.get(k, 2))
        return {str(k): _plain_tree(value[k], lookup=lookup) for k in keys}
    if isinstance(value, (list, tuple)):
        return [_plain_tree(v, lookup=lookup) for v in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


class _TableEmitter(Emitter):
    """YAML width alone never breaks a long word such as a file path."""

    def process_scalar(self) -> None:
        text = self.event.value
        # Even if quoting doubles the field, leave room for its key and indentation.
        if len(text.encode("utf-8")) <= 180 and text.isprintable():
            return super().process_scalar()
        # A backslash continuation inside a double-quoted scalar adds no
        # spaces. Escape a leading space so indentation cannot absorb it.
        parts = []
        for start in range(0, len(text), 60):
            part = json.dumps(text[start:start + 60], ensure_ascii=False)[1:-1]
            # YAML forbids or folds some characters that JSON leaves literal.
            part = re.sub(r"[\x7f-\x9f\u2028\u2029\ufeff\ufffe\uffff]",
                          lambda match: f"\\u{ord(match[0]):04x}", part)
            parts.append("\\" + part if part.startswith(" ") else part)
        joiner = "\\\n" + " " * (self.indent or 2)
        self.write_indicator('"' + joiner.join(parts) + '"', True)
        self.analysis = self.style = None


def _yaml_block(value: object, *, lookup: bool = False) -> str:
    """Compact, unwrapped rows in the brief. In the lookup file put fields
    on separate lines, with ids and states first and long values folded."""
    yaml = YAML(typ="safe", pure=True)
    # Block style for structure; a collection holding only scalars goes on
    # one line (`{id: lrn-..., state: reachable}`), one row per line.
    yaml.default_flow_style = False if lookup else None
    if lookup:
        yaml.Emitter = _TableEmitter
        yaml.representer.sort_base_mapping_type_on_output = False
    yaml.allow_unicode = True
    yaml.width = 1_000_000
    buf = io.StringIO()
    yaml.dump(_plain_tree(value, lookup=lookup), buf)
    text = buf.getvalue()
    # A bare scalar dumps with a document-end marker; the block does not need it.
    return text.removesuffix("...\n").rstrip("\n")


def _render_conditions(items: list[Item], *, lookup: bool = False) -> str:
    """2026-09-26: the small rows in one table; each `report.*` section in a
    sub-block of its own after it, headed ``cond:<key>@<observed_at>`` -- the
    citation the model writes -- as YAML instead of a Python ``repr`` in one
    escaped table cell."""
    lines = [CONDITIONS_CITATION_NOTE, "", "| key | value | observed_at | source |", "|---|---|---|---|"]
    sections: list[str] = []
    for item in items:
        if item.key.startswith("report."):
            source = "# source: " + " ".join(str(item.source).split())
            if lookup:
                source = textwrap.fill(source, width=110, subsequent_indent="# ")
            sections.append(
                f"cond:{item.key}@{item.observed_at}\n"
                f"{source}\n"
                f"{_yaml_block(item.value, lookup=lookup)}"
            )
            continue
        cells = (item.key, item.value, item.observed_at, item.source)
        lines.append("| " + " | ".join(_escape_cell(c) for c in cells) + " |")
    return "\n\n".join(["\n".join(lines), *sections])


def prepare_tables(items: list[Item], full_tables: list[Item]) -> tuple[list[Item], str]:
    """Pair each summary with directions to its complete, same-run source."""
    text = _render_conditions(full_tables, lookup=True)
    keys = {item.key for item in full_tables}
    pointer = (
        f" {conditions.FULL_TABLES} in your working directory holds {len(text):,} characters. "
        "To check a row, search by lesson id or read just the section you need. "
        "To save context, never read the whole file."
    )
    linked = [
        replace(item, source=item.source + pointer) if item.key in keys else item
        for item in items
    ]
    return linked, text


def _later_observations(home: Path, case_id: str, since: str | None) -> list[str]:
    try:
        full = cases.show(home, case_id, evidence_only=False)
    except cases.CaseError:
        return []
    text = full.sections.get("Later observations", "")
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line == "(none)":
            continue
        m = _OBS_LINE_RE.match(line)
        ts = m.group(1) if m else None
        # S1: a line whose timestamp does not match `_OBS_LINE_RE` (ts is
        # None) renders unconditionally -- fail-OPEN by design. An
        # unparseable line is more likely an observation-line format drift
        # than something safe to withhold from the steward, so this
        # module errs toward showing it rather than silently dropping it.
        if since is None or ts is None or ts > since:
            out.append(line)
    return out


#: S-81: the title of the list of lessons the overseer holds, at the top of
#: the open-cases block, and the one sentence under it.
HELD_TITLE = "LESSONS THE OVERSEER HOLDS"
HELD_INSTRUCTION = (
    "Each waits for the overseer to decide its parked case. You may read it and add a "
    "note to that case in overseer-notes.yaml; write no sheet line for it."
)


def _render_held(home: Path, *, rows: list[dict] | None = None) -> str | None:
    """S-81: each lesson an open parked case holds (`cases.held_lessons`,
    the set the steward selects none of), with each case's id and reason;
    `None` when there is none."""
    held = cases.held_lessons(home) if rows is None else cases.holds_from_rows(rows)
    if not held:
        return None
    lines = [HELD_TITLE, HELD_INSTRUCTION]
    for record_id in sorted(held):
        # Gate S1c R4: a parked case whose file fails its freeze-hash check
        # holds its lesson too, and says so -- only a person can repair it.
        named = ", ".join(
            f"{row.get('case')} ({row.get('parked_reason') or 'no reason given'}"
            + ("; its file fails its freeze-hash check" if row.get("frozen_ok") is False else "")
            + ")"
            for row in held[record_id]
        )
        lines.append(f"- {record_id}: {named}")
    return "\n".join(lines)


def _render_open_cases(home: Path, run: RunContext) -> str:
    all_rows = cases.list_cases(home, parked_for="overseer", only_ok=False)
    ok_rows = [r for r in all_rows if r.get("frozen_ok", True)]
    excluded = len(all_rows) - len(ok_rows)
    open_rows = [r for r in ok_rows if not r.get("superseded_by")]

    held = _render_held(home, rows=all_rows)
    blocks: list[str] = [held] if held is not None else []
    for row in open_rows:
        case_id = row["case"]
        try:
            view = cases.show(home, case_id)  # blind default -- kept
        except cases.CaseError as exc:
            blocks.append(f"case {case_id}: unavailable ({exc})")
            continue
        text = view.to_text()
        later = _later_observations(home, case_id, run.last_run_at)
        if later:
            text += "\n  Later observations (since last run):\n" + "\n".join(
                f"    {ln}" for ln in later
            )
        blocks.append(text)
    if excluded:
        blocks.append(f"{excluded} cases excluded: freeze hash mismatch")
    if not blocks:
        return "(no open parked cases)"
    return "\n\n".join(blocks)


def _existing_cases_for_record(
    home: Path, record_id: str | None
) -> tuple[list[dict], int]:
    """S6: mirrors `_render_open_cases`'s own `frozen_ok` filter (the U2
    TAMPERED convention "the rule every index consumer follows") instead
    of relying on `list_cases(only_ok=True)` to drop tampered rows
    invisibly. Returns the intact rows plus how many were excluded, so
    the caller can render the same one-line exclusion count the
    open_cases block renders."""
    if not record_id:
        return [], 0
    all_rows = cases.list_cases(home, record_id=record_id, only_ok=False)
    ok_rows = [r for r in all_rows if r.get("frozen_ok", True)]
    return ok_rows, len(all_rows) - len(ok_rows)


def _render_briefs(
    home: Path,
    inputs: list[dict],
    briefs: dict[str, steward_inputs.LessonBrief] | None = None,
) -> str:
    """One brief per input, in the caller's order: any prior case for the
    record first (blind view), then ``### brief: <id>`` and the body
    :mod:`steward_inputs` built -- the record, its evidence pack, the
    closest existing lessons, the links that batched it."""
    if not inputs:
        return "(no records in this packet)"
    if briefs is None:
        briefs = steward_inputs.build_briefs(
            home, inputs, find_record_path=ledger_ops.find_record_path
        )
    blocks: list[str] = []
    for row in inputs:
        record_id = row.get("id")
        prior_rows, excluded = _existing_cases_for_record(home, record_id)
        for prior_row in prior_rows:
            try:
                prior_view = cases.show(home, prior_row["case"])  # blind default
            except cases.CaseError:
                continue
            blocks.append(f"### prior case for {record_id}\n{prior_view.to_text()}")
        if excluded:
            blocks.append(f"{excluded} prior cases excluded: freeze hash mismatch")
        header = f"### brief: {record_id or '(unknown id)'}"
        brief = briefs.get(str(record_id)) if record_id else None
        blocks.append(f"{header}\n{brief.body}" if brief is not None else header)
    return "\n\n".join(blocks)


def _words(values) -> str:
    return " | ".join(sorted(values))


def _sheet_verb_lines() -> list[str]:
    """One line per sheet verb, from `batch.PERMITTED_KEYS` /
    `batch.REQUIRED_KEYS` -- the same two tables `batch.load_sheet`
    checks an item against. `by` is left out: the runner writes it."""
    lines = []
    for verb in sorted(batch.PERMITTED_KEYS):
        # E1 fold 1: a verb the batch refuses the steward by name
        # (`batch.REPLACE_REFUSED_ACTORS`, empty since E3b) is not shown
        # either; read at call time, so the list follows that set.
        if verb in _UNLISTED_SHEET_VERBS or verb in batch.agent_refused_verbs("steward"):
            continue
        required = sorted(batch.REQUIRED_KEYS.get(verb, frozenset()))
        optional = sorted(batch.PERMITTED_KEYS[verb] - set(required) - {"by"})
        parts = []
        if required:
            parts.append("required: " + ", ".join(required))
        if optional:
            parts.append("optional: " + ", ".join(optional))
        lines.append(f"    {verb:<19} {'; '.join(parts) if parts else '(no keys)'}")
    return lines


def _render_output_contract(owned_skills: Sequence[str] | None = ()) -> str:
    """The brief's last block: the exact shape of every file the steward
    writes. Closed sets and key tables are read from the checkers' own
    constants; the examples are `STAGE_EXAMPLES`, which the suite feeds
    through those same checkers.

    *owned_skills* (S-107): the live skills
    self-learn owns, the only ones a `new-skill` line of the steward may
    name (:func:`_skill_lines`); `None` when the registry could not be
    read. `_ordered_blocks` passes :func:`_owned_skills`; a caller that
    passes nothing renders a ledger that owns no skill."""
    model_parked_reasons = cases.PARKED_REASONS - RUNNER_ONLY_PARKED_REASONS
    lesson_sections = sorted({name for names in records.REQUIRED_SECTIONS.values() for name in names})
    out = [
        "output contract -- the files you write, and the exact shape of each.",
        "",
        "Everything below is generated from the constants the runner's own checkers read,",
        "and every example has been run through those checkers. You do not need to read",
        "this product's source code to find a format; if something here is unclear, write",
        "the closest valid thing and say so in the case's `because`.",
        "",
        "The runner checks every file before anything touches the ledger. If a file fails,",
        "you get ONE repair turn with the error text. Files that are YAML input are what is",
        "described here -- not the finished case document the runner later renders from them.",
        "",
        "FILES (inside the stage directory; any other file is refused):",
    ]
    out += [f"  {name:<20} {purpose}" for name, purpose in OUTPUT_CONTRACT.items()]
    out += [
        "",
        "RULES THE CHECKER ENFORCES ACROSS FILES",
        "  - At least one case. Every case has a sheet with the SAME file name, and the reverse.",
        "  - Every lesson in this packet appears in the `records:` of EXACTLY ONE case --",
        "    not zero, not two. Lessons that share one decision may share one case.",
        "  - Every lesson in a case has its own item in that case's sheet. A lesson the case",
        "    covers and the sheet forgets is refused. A lesson a `replace` line merges through",
        "    `also` counts as having one, and must be in the case's `records` like the line's id.",
        "  - File names are yours to choose (`<lesson id>.yaml` is fine).",
        "",
        "cases/<name>.yaml -- a YAML mapping with exactly these keys:",
        f"  kind           {_words(cases.KINDS)}",
        "                 `reconsider` is only for a lesson an earlier case placed, rejected or",
        f"                 deferred (its status is {_words(ledger_ops.RECONSIDERABLE_STATUSES)}). A lesson that is",
        "                 pending is decided with `resolution`, even one an earlier case moved",
        "                 (rehome, rescope) or one that came back to you as a reconsider input.",
        # S-88 (2026-10-16): run-85e1b89015c0 staged a reconsider case
        # for a lesson only bare `defer`s had touched; it had no case to
        # supersede and the ledger refused it after it was recorded.
        "                 A reconsider case names that earlier case in `supersedes` (the runner",
        "                 fills it in for a reconsider input). A lesson deferred without a case",
        "                 (a bare `defer`) has no earlier case to name: it is decided with",
        "                 `resolution` too. Its card says so.",
        f"  trigger        {_words(cases.TRIGGERS)}   (a scheduled run like this one: nightly)",
        f"  outcome        {_words(cases.OUTCOMES)}",
        "                 The one word that names what this case decides. Nothing checks it",
        "                 against the sheet's verbs; where a verb has no word of its own, use",
        "                 the nearest (rescope -> rehome, supersede -> replaced).",
        "  records        non-empty list of lesson ids (lrn- plus 8 hex digits)",
        "  scope          non-empty text: `user`, or `project:<path>`",
        "  question       one sentence: what is being decided",
        "  evidence       non-empty list of {ref, quote}; both required; quote is verbatim",
        "  decision       mapping: `because` (required), `confidence` (required:",
        f"                 {_words(cases.CONFIDENCE_VALUES)}), `verb`, `what_would_change` (list of",
        "                 strings), for a retire `covered_by`, for a route to an",
        "                 always-loaded line `always_loaded` (below), and for a case with a",
        "                 `replace` line `rewrite` (below)",
        "  dependencies   mapping of four lists of strings: statements, user_model, conditions,",
        "                 capabilities (use [] for none)",
        "  supersedes     optional: the id of a case this one replaces (case- plus 8 hex digits)",
        "  parked_for, parked_reason   only when kind is parked (method section 12):",
        f"                 parked_for is always `overseer`; parked_reason is one of {_words(model_parked_reasons)}",
        f"                 ({_words(RUNNER_ONLY_PARKED_REASONS)} are written by the runner; never write them)",
        "  Do NOT write: case, opened_at, actor, run_id, superseded_by, decided_sha256, presented.",
        "  The runner fills those in. Every text field is secret-scanned. An evidence item whose",
        "  quote or ref matches the scan is dropped from the case (with a trace) and the case records",
        "  with its remaining evidence; a hit in any other text field refuses the case. Quote the part",
        "  of a line that proves the point and leave out long tokens, hashes or ids that are not the",
        "  point (a folder path is fine).",
        "  No line of any text field may start with `## `. A quote is verbatim, and a verbatim PART",
        "  of a line is fine: quote a heading line (in a CLAUDE.md, a shelf or a lesson file) from",
        "  after the `## ` -- for `## 2026-08-19 — lrn-b197d06b` quote `2026-08-19 — lrn-b197d06b`.",
        "  An evidence item with a line that starts with `## ` is dropped from the case; any other",
        "  text field with one refuses the case.",
        "  The repair turn names every case these rules (or a missing or wrong key above) would",
        "  refuse, so you can fix it there. A case still refused after the repair turn is refused",
        "  on its own; the other cases of the packet go ahead.",
        "",
        "  evidence `ref` forms:",
        "    ledger@<commit>:<path>#L<a>-<b>        a lesson's own record or proposal",
        "    transcript:<session-id>#L<n>            a transcript line",
        "    conversation:<obs-id>                   a line typed into the overseer conversation",
        "    file@<commit>:<path>#L<a>-<b>           a tracked canon or reference file",
        "    file:<path>@<mtime-iso>                 an untracked file",
        "    stmt-<8 hex> | um-<4 hex>@r<n> | cond:<key>@<observed_at> | telemetry:<event-id> | case-<8 hex>",
        "",
        "sheets/<name>.yaml -- a YAML mapping with exactly three keys:",
        "  version: 1",
        "  case: $CASE_ID        write this literally; the runner substitutes the real id",
        "  items:                non-empty list; each item has `id` (a lesson id), `verb`, and",
        "                        only the keys its verb allows. Never write `by`: the runner",
        "                        writes `by: steward` on every item that takes it.",
        "  verbs and their keys:",
    ]
    out += _sheet_verb_lines()
    out += _always_loaded_lines()
    out += [
        "  `defer`'s `until` is a date, YYYY-MM-DD, today (UTC) or later; left out, it is 30 days.",
        "  WHERE A ROUTE LANDS. Write `dest` on EVERY `route`. Your brief shows no analyst",
        "  proposal, and a route without `dest` takes whatever proposal file the lesson happens",
        "  to have -- a destination you never saw -- or is refused when it has none. A bare",
        "  `dest: claude-md` is the host's plain CLAUDE.md, which on a project host is usually a",
        "  committed file; spell a variant to get it: `claude-md:local` (the host's git-ignored",
        "  CLAUDE.local.md) or `claude-md:rules:<topic>` (a path-scoped file under",
        "  .claude/rules/, loaded only when a file matching its globs is read). Name the globs",
        "  yourself with `rules_paths:` on the line -- a list of relative glob patterns (never",
        "  absolute or starting with ~), each of which must match at least one file on this",
        "  machine unless `allow_empty_glob: true`; they win over any analyst proposal's. A glob",
        "  that is malformed or matches nothing refuses that line alone. `dest` is one of",
        f"  {_words(d for d in ledger_ops.PROPOSAL_DESTINATIONS if d != 'reference')},",
        "  `claude-md:local`, `claude-md:rules:<topic>`. NEVER `reference` (or",
        "  `reference:<file name>`): the runner refuses a route to a reference shelf from you",
        "  (method section 16) and sends the line back. A lesson you would have put on a shelf",
        "  goes to a path-scoped rule when it is tied to files, an existing skill, a warning hook",
        "  when it is tied to a command, or is parked or rejected. `follow_up` (with `unblocks_on`,",
        "  a gate label, and `follow_up_note`) records that this routing is a known-partial form",
        "  and names the planned stronger one; `allow_empty_glob` routes a path-scoped rule whose",
        "  glob matches nothing on this machine; `collapse` folds a merge cluster into this",
        "  lesson as its survivor.",
        "  CHOOSING `rules_paths`. A route to `claude-md:rules:<topic>` whose file already has a",
        "  `paths:` list is REFUSED when the line carries no `rules_paths` (it would make the",
        "  whole file load in every session); a `reroute` under a reconsider case takes the same",
        "  keys. Choose the globs in this order: (1) the lesson this one supersedes -- `self-learn",
        "  show --json <old id>` prints its `routing.rules_paths`; a record with `supersedes:`",
        "  inherits them when the line names none, but only from a lesson routed to the same topic",
        "  in the same bucket (same scope and, for a project lesson, the same project): write them",
        "  out when you can see them; (2) the file's existing `paths:`, when the lesson concerns the",
        "  same files; (3) otherwise the files the lesson is about, relative to the host repo root",
        "  (never absolute, never `~`), as narrow as the trigger. A glob for a file that no longer",
        "  exists is acceptable, and often right, when the lesson warns against recreating it:",
        "  add `allow_empty_glob: true` and the glob is kept. A lesson that truly applies to every",
        "  file belongs in another topic file or an always-loaded line, not an unpathed route into",
        "  a pathed file; there is no sheet key that unscopes a file.",
        f"  `retire`'s `covered_by` is `<kind>:<name>`, kind one of {_words(records.COVERAGE_KINDS)}:",
        "  `claude-md:<path of the file>`, `skill-md:<skill name>`, `output-style:<style name>`",
        "  -- the surface whose text already covers the lesson; never `reference:<file name>`,",
        "  which the runner refuses from you because nothing reads a shelf (method sections 9",
        "  and 16). `supersede` marks the item's `id` (the OLD lesson) replaced by",
        "  `new_id`, which must already exist as a record; the successor is routed by its own",
        "  item. RE-DECIDING A PLACED LESSON: in a `kind: reconsider` case whose `supersedes`",
        "  names the case that covered it, a `route` line on a lesson that is already routed",
        "  MOVES it to the `dest` it names (the runner applies it as a reroute; the old placement",
        "  is retired in the same motion; `dest` is required; a hook needs its compile input;",
        "  never `new-skill` or `reference`; a placed lesson that belongs in a skill is proposed,",
        "  see SKILLS below). A `reject` or `defer` line in such a case removes the",
        "  lesson's placement in the same motion; on a reference shelf that removes its entry from",
        "  the shelf file, so a `route`, `reject` or `defer` line each takes a lesson off a reference",
        "  shelf. A lesson routed to a hook cannot be rejected or deferred this way; move it with a",
        "  `route` line instead.",
        *_replace_lines(),
        "  `rehome` and `rescope` both move a pending or deferred lesson to another",
        "  registered scope (`to`: `user`, `skill:<name>`, or a project path). `reopen` returns a",
        "  rejected or superseded lesson to pending. A lesson you rehome or rescope comes back to",
        "  you in the next run, in its new bucket; a case that moves it again, or moves a lesson",
        "  a person or the overseer moved last, is parked for the overseer as `scope-conflict`.",
        "  WHAT EACH VERB NEEDS THE LESSON'S STATUS TO BE (the verbs' own checks; a mismatch is",
        "  a refusal naming the real status, and the lesson comes back to you as below):",
        f"    route, reject, defer, rehome, rescope, revise:  {_words(ledger_ops.LIVE_STATUSES)}",
        f"    retire, supersede (the old and the new lesson):  {_words(ledger_ops.RESOLVABLE_STATUSES)}",
        f"    replace (the line's id and each id in also):  {_words(ledger_ops.RESOLVABLE_STATUSES)}",
        f"    undefer:  {_words(ledger_ops.DEFERRED_ONLY)}      reopen:  {_words(verbs.REOPEN_ADMITTED_STATUSES)}",
        "    confirm-recurrence, dismiss-suspect:  routed",
        # S-131 (2026-11-01): run-14405f3da1fe kept two
        # rejections with `confirm-held`, which only a placed rule takes
        # (`verbs._preflight_confirm_held`); the ledger refused both.
        f"    confirm-held:  {_words(ledger_ops.ROUTED_ONLY)}      note:  any status",
        f"    every lesson a `kind: reconsider` case names:  {_words(ledger_ops.RECONSIDERABLE_STATUSES)}",
        "      and an earlier case that covers it, named in `supersedes` (a pending lesson -- even",
        "      one an earlier case moved -- and a deferred lesson no case covers take",
        "      `kind: resolution`)",
        "  A `kind: reconsider` case that keeps a REJECTED lesson rejected (`outcome:",
        "  no-action`) records why with a `note` line, never `confirm-held`: that verb says a",
        "  placed rule was seen working. A DEFERRED lesson whose date has passed and that should",
        "  keep waiting takes a `defer` line with a new `until` after today, never a `note`",
        "  alone: a `note` leaves the deferral due, and the lesson comes back every night (the",
        "  runner flags it). A `note` keeps a deferred lesson only while its date is still ahead.",
        "  A SUSPECTED VIOLATION input (method section 10) is decided with these two verbs.",
        "  `event` is the nonce of one event its brief lists (`event <nonce>: ...`), one item",
        "  per event you decide. `confirm-recurrence` with `tolerate: true` needs a `note`",
        "  saying why the rule stays; `dismiss-suspect`'s `why` is one of",
        f"  {_words(verbs.DISMISS_REASONS)}.",
        "  When its brief opens `[why it is here] misplaced`, `too-weak` or `hook-gap`, the",
        "  lesson's occasions say it has to change: give the remedy the brief names as a `route`",
        "  or `replace` line in a `kind: reconsider` case. That case settles every event under",
        "  `[occasions]`; those need no item of their own. An event under `[suspected",
        "  violations]` in the same brief still needs its own item. `confirm-recurrence` does",
        "  not take a moment that shows only a silent hook; `dismiss-suspect` does.",
        *_premise_lines(),
        f"  These are never sheet verbs and are refused: {', '.join(sorted(batch.REFUSED_VERBS_LITERAL))}, and",
        "  anything starting `host `.",
        *_hook_lines(),
        *textwrap.wrap(
            _REFUSED_LINE_SENTENCE, width=90, initial_indent="  ", subsequent_indent="  "
        ),
        "",
        "revisions.yaml -- `entries:` list. Each entry: `case` (the FILE NAME of the case whose",
        "  sheet it belongs to, without .yaml), `id`, `section`, `text`, `because` -- all required.",
        f"  `section` is a heading the lesson already has ({', '.join(lesson_sections)}). The runner turns",
        "  each entry into a `revise` item placed just before that lesson's `route` item.",
        "",
        "statements.yaml -- `entries:` list. Each entry: `verbatim` (required; the user's exact",
        "  words), `source: {message_ref: ...}` (required; `transcript:<session-id>#L<n>`,",
        "  `conversation:obs-<8 hex>`, or `workspace:att-<12 hex>#T<n>` for a row the person typed",
        f"  in the inbox), and optionally `answers: {{kind: {_words(statements.ANSWER_KINDS)}}}`,",
        f"  `scope: {{level: {_words(statements.SCOPE_LEVELS)}, host: <path, required for project>}}`, `uncertainty`,",
        "  `amends` (stmt- plus 8 hex digits). Never a sentence you composed.",
        "  A statement’s `transcript:` ref must point to a line whose evidence role is `user`.",
        "  Exception: a matched interactive `AskUserQuestion` tool result may supply human-provided Other/text/number answers, freeform responses or added notes, never clicked option text, SDK/model answers or agent-written text.",
        "",
        "model-updates.yaml -- `entries:` list. Each entry has `action: add` or `action: lapse`.",
        "  add:   `container` (you may add to C only), `source: system-reading` (the only source",
        "         you may add), `title`, `because`, `ref`, `statements` (at least one stmt- id) --",
        "         all required; optional `conditions`, `basis` (lists of strings), `held_since`.",
        "         The stmt- id must already exist: a statement you add in this same packet has",
        "         no id until the runner applies it, so it cannot be cited here yet.",
        "         `title` and `because` are one line each and may not use the words ratified,",
        "         ruled, stated or contradicted.",
        "  lapse: `id` (um- plus 4 hex digits) and EXACTLY ONE of `changed_condition`, `contrary`,",
        "         `consolidated_into`.",
        "",
        "PARKING A LESSON (method section 12) -- when you cannot decide it alone:",
        "  Write its case like any other, with `kind: parked`, `outcome: parked`,",
        "  `parked_for: overseer`, and the `parked_reason` that actually stopped you. `question`",
        "  is the question for the overseer; `decision.because` says what stopped you and what",
        "  fact or value is missing; `decision.confidence` is `provisional`.",
        "  Its sheet is your TENTATIVE ANSWER: the items you would have written had you decided.",
        "  The runner records them as parked and applies none of them, so the lesson stays",
        "  pending until the overseer decides. A sheet cannot be empty, so give a tentative",
        "  answer even when you hold it loosely, and say how loosely in `because`.",
        "  A parked case still counts toward the every-lesson-in-one-case rule.",
        "",
        *_skill_lines(owned_skills),
        "",
        "parked.yaml -- a FURTHER question for the overseer, never the way to park a lesson of",
        "  this packet. `entries:` list. Each entry is a case mapping with the keys above, minus",
        "  kind, outcome and parked_for (the runner sets them), plus a `parked_reason` you may",
        "  choose. An entry here does NOT count toward the every-lesson-in-one-case rule.",
        "",
        f"A LESSON THE OVERSEER HOLDS ({HELD_TITLE}, top of the open-cases block) waits for the",
        "  overseer to decide its parked case. A sheet line that names it (`id`, or a `supersede`'s",
        "  `new_id`) is refused, and its whole case with it. What you may do is add a note:",
        "overseer-notes.yaml -- `entries:` list. Each entry: `case` (the parked case's id) and",
        "  `text` (one line: what you found). The runner adds it to that case as an `examined`",
        "  observation by the steward, for the overseer to read.",
        "",
        "EXAMPLES (all ids and text invented)",
    ]
    for name, body in STAGE_EXAMPLES.items():
        out.append(f"\n--- {name}")
        out.append(body.rstrip("\n"))
    out.append("")
    out.append("MORE EXAMPLES: one case/sheet pair each (all ids and text invented)")
    for name, body in AUTHORITY_EXAMPLES.items():
        out.append(f"\n--- {name}")
        out.append(body.rstrip("\n"))
    out.append("")
    out.append("A SKILL PROPOSAL: one case/sheet pair (all ids and text invented)")
    for name, body in SKILL_PROPOSAL_EXAMPLES.items():
        out.append(f"\n--- {name}")
        out.append(body.rstrip("\n"))
    if prompt_platform.windows():
        from . import prompts_windows

        out = prompts_windows.steward_contract(out)
    return "\n".join(out)


def _owned_skills(home: Path) -> tuple[str, ...] | None:
    """S-107: the live skills self-learn owns
    (:func:`skill_registry.load`), or ``None`` when the registry cannot be
    read. Read per packet from the ledger. Nothing a steward run does
    changes it -- only the overseer or a person writes or retires a skill --
    so the packets of one run read the same list unless a person writes a
    skill while the run is going, which costs the later packets the shared
    part's prompt cache and nothing else."""
    try:
        return tuple(skill_registry.load(home).live())
    except skill_registry.SkillRegistryError:
        return None


def _skill_lines(owned_skills: Sequence[str] | None) -> list[str]:
    """S-107 (skill-writing plan D6, SK-b): what the
    steward may do with skills -- route a pending lesson into a skill
    self-learn owns, named from *owned_skills*, and propose any other skill
    by parking its case (`cases.SKILL_PROPOSAL_REASON`) -- never make one.
    *owned_skills* is ``None`` when the registry could not be read: the
    brief then names no skill to route into."""
    reason = cases.SKILL_PROPOSAL_REASON
    if owned_skills is None:
        owned = [
            "    (the list of skills self-learn owns could not be read this run: route into",
            "    none of them; a proposal is still yours to write)",
        ]
    elif owned_skills:
        owned = textwrap.wrap(
            ", ".join(owned_skills), width=90, initial_indent="    ", subsequent_indent="    "
        )
    else:
        owned = ["    (none yet)"]
    return [
        "SKILLS (method section 11) -- you never make a skill; you may route into one self-learn",
        "  owns, and you may propose one.",
        "  The skills self-learn owns (it made them and keeps them; a lesson routed into one is",
        "  compiled into the skill's managed section like any routed lesson):",
        *owned,
        "  A PENDING lesson that belongs in one of these: a `route` line with",
        "  `dest: new-skill:<name>`, <name> from the list above. That adds the lesson to the",
        "  skill and creates nothing. A `new-skill` line naming anything else is refused: only",
        "  the overseer or a person creates a skill. Moving a PLACED lesson into a skill is the",
        "  overseer's too: propose it.",
        f"  PROPOSING A SKILL: park the case with `parked_reason: {reason}` when lessons of this",
        "  packet are steps or parts of one task-shaped thing -- with each other, or with lessons",
        "  already placed -- and one skill would serve them better than separate lines. The case",
        "  carries `decision.skill`, a mapping of three keys, all required here:",
        "    name     the kebab-case name you propose (the overseer may choose another; a name",
        "             already owned, from the list above, proposes adding these lessons to it)",
        "    why      one sentence: what task the skill is for and why these lessons belong",
        "    lessons  every lesson id the skill would hold: each of the case's `records` (the",
        "             runner refuses a proposal that leaves one out), plus any placed lesson",
        "             that belongs with them",
        "  The overseer decides it each week: it builds the skill, adds the lessons to one it",
        "  owns, defers or declines. Until then the case's lessons are held for it. The case's",
        "  sheet is your tentative answer IF NO SKILL IS MADE -- what you would do with each",
        "  lesson on its own -- so a declined proposal still has a decision to start from. Never",
        "  a `new-skill` line for a name that is not in the list above.",
    ]


def _premise_lines() -> list[str]:
    """S-104: a `premise-moved` input and the `premises` verb,
    from the constants the checkers read (`premises.py`'s catalog and
    vocabularies, `verbs.PREMISES_ACTIONS`). S-104: writing
    premises with every route, and the `premise-extract` input whose case
    only writes them (`steward._premise_extract_problem`)."""
    probe_fields = [
        f"      {kind:<13} {', '.join(sorted(premises._PROBE_FIELDS[kind] - {'kind'}))}"
        for kind in sorted(premises.PROBE_KINDS)
    ]
    return [
        "  A PREMISE-MOVED INPUT (method section 17) is a placed lesson where something it rests",
        "  on changed. Decide it in a `kind: reconsider` case superseding the case that covers it",
        "  (the runner fills it in), or, when its brief says no case covers it, in a `kind:",
        "  resolution` case: on this input, and only here, a `replace`, `retire` or `route` (a",
        "  move, applied as a reroute; give `dest`) of a placed lesson in a resolution case is",
        "  yours. Outcomes: `no-action`, `replaced`, `retire`, `route`, or park. A `no-action`",
        "  decision needs a `premises` line on the lesson re-recording every moved premise the",
        "  brief names, or the runner refuses the case: the same change would come back every",
        "  night. `rebaseline` re-records a premise judged by its value (`holds_if: changed`); a",
        "  premise judged by its claim moved because the claim is false now, and a rebaseline of",
        "  it is refused: rewrite or drop it with `set`. A `replace` carries the lesson's",
        "  premises to the new lesson; put a `premises` line BEFORE it when they change too.",
        f"  `premises` takes `action`: {_words(verbs.PREMISES_ACTIONS)}. `action: set` with `premises:`, the",
        "  whole list (`[]` for a lesson that rests on no fact about the machine), at most",
        f"  {premises.MAX_PREMISES} entries and at most {premises.MAX_PROBED} with a probe. An entry: `id` "
        f"(p1..p{premises.MAX_PREMISES}), `claim` (one",
        "  line), and optionally `probe` (null for a behaviour no check can see), `holds_if`",
        f"  ({_words(premises.HOLDS_IF_VALUES)}; default changed), `match` (the literal text the",
        "  value must contain, lack, equal or satisfy; none for changed; a `file-match`/`git-file`",
        "  probe with `contains` or `line` reads the token present or absent: write `holds_if:",
        "  equals` with `match: present|absent`; a `lines` probe takes changed only; `contains`",
        "  can search a large program file such as the installed claude binary for a fixed",
        "  string, `line` and `lines` refuse a file over 256 KiB), `on_change`",
        f"  ({_words(premises.ON_CHANGE_VALUES)}; refresh only with changed), `source`. A probe is a",
        "  mapping with `kind` and that kind's fields:",
        *probe_fields,
        "  `action: rebaseline` with `ids:` (a list of premise ids) re-records those premises'",
        "  values now. Never write `baseline` or `decided_at`: the runner runs each probe once",
        "  and records them. A probe that cannot observe anything now refuses the line; a",
        "  probe never reads a credential file.",
        # S-104 (02 §3a.10.7): route-time premises and the backfill.
        "  WRITING PREMISES (method section 17). With every `route`, put a `premises` line with",
        "  `action: set` on the same lesson in the same sheet: what the lesson rests on, a probe",
        "  where the catalog can check one (try it with the `premise_probe` tool first), or",
        "  `premises: []` for a lesson that rests on no fact about the machine. A placed lesson",
        "  left with no premises comes back to you as a premise-extract input.",
        "  A PREMISE-EXTRACT INPUT is a placed lesson with no premises recorded. Decide it in a",
        "  `kind: resolution` case with `outcome: no-action` and no `supersedes`, whose sheet has",
        "  exactly ONE line for it: `premises` with `action: set`. Nothing else may change the",
        "  lesson there; the runner refuses any other line on it. A premise you find already",
        "  false: write it with the probe that shows it; its first value is recorded as",
        "  contradicting the claim and the lesson comes back the next night as a premise-moved",
        "  input. When no probe can show it, park the case (`authority-unclear`).",
        # S-114 (02 §3a.10.4, §3a.10.7): the rotation.
        "  A PREMISE-REVIEW INPUT is a placed lesson back to be re-read whole (about once a",
        "  rotation period, 90 days by default, or now because a probe of it is broken); nothing",
        "  was observed to change. Decide it like an extract: a `kind: resolution` case with",
        "  `outcome: no-action` and no `supersedes`, holding on the lesson at most one",
        "  `premises` line (`set` or `rebaseline`; a `set` is required when it records no",
        "  premises) and at most one `note` (which sentences you checked against what). Fix or",
        "  drop a broken probe with `set`. The runner refuses any other line on it. A sentence",
        "  you find false: write the premise whose probe shows it, and the lesson comes back as a",
        "  premise-moved input; when no probe can show it, park the case (`authority-unclear`).",
        # S-104 (02 §3a.10.3, §3a.10.7)
        "  A PLACEMENT premise (`@reach`, `@writable`, `@intact`; method section 17) is derived",
        "  by code for every placed lesson and never written: nothing to rebaseline. On an",
        "  `@intact` input (a person hand-edited the lesson's managed block) every lesson of the",
        "  block the brief lists goes in ONE case, each with either a `replace` line with",
        "  `adopt_region: true` (fold the edit into the lesson; no also, to, dest or",
        "  rules_paths) or a `premises` line `action: restore-region` (no other key but",
        "  because and note: put the ledger's text back), and the case's `evidence` quotes",
        "  every line the brief lists as written by a person. When those lessons were not all",
        "  placed by one case, that one case is `kind: resolution` and you write no",
        "  `supersedes` (the runner fills one in only when exactly one earlier case covers any",
        "  of them). Both lines are refused on any other input. On an `@reach` or `@writable`",
        "  input the lesson moves with a `route` line (applied as a reroute), or is retired.",
        # S-147
        "  An `@budget` input: the user's always-loaded CLAUDE.md holds more lesson words than",
        "  its budget (`always_loaded.user_word_budget`) and this line is ranked past it. Move",
        "  it somewhere cheaper, retire it, or keep it by evidencing the combined test again;",
        "  the input's own lines list the choices in order. The same budget refuses a case of",
        "  yours that would put a new line into that file past it: choose a cheaper destination",
        "  or park the case (always-loaded-user-scope).",
        # S-148
        "  An `@canon` input: the user wrote text by hand in their own instruction files that",
        "  resembles this placed lesson. Their words outrank a lesson: retire it as covered,",
        "  rewrite it to agree, or leave it with a note saying what it adds.",
        # S-150
        "  A NEW LESSON THAT CONTRADICTS A PLACED ONE you were not given: do not park it for",
        "  that. In its sheet write `link-contradicts` (`target`: the placed lesson's id) and",
        "  then `defer` it (`until`: five days on). The placed lesson comes as an `@disputed` input",
        "  within two nights, with the new lesson's words; rewriting, narrowing or retiring it",
        "  is yours there. The deferred lesson returns after that and is decided against the",
        "  result.",
    ]


def _hook_lines() -> list[str]:
    """U3b: a hook route the steward writes itself (S-72), from the
    constants the checkers read (`batch.HOOK_INPUT_KEYS`, the hook block's
    keys and the example counts `ledger_ops` validates, the tools
    `hook_compiler` can guard)."""
    from . import hook_compiler

    low, high = ledger_ops._HOOK_EXAMPLES_MIN, ledger_ops._HOOK_EXAMPLES_MAX
    keys = {
        mode: "{" + ", ".join((*ledger_ops._HOOK_OPTIONAL_KEYS, *required)) + "}"
        for mode, required in ledger_ops._HOOK_REQUIRED_KEYS.items()
    }
    verdicts = {
        mode: "{" + ", ".join(f"{v}: [...]" for v in pair) + "}"
        for mode, pair in hook_compiler.MODE_VERDICTS.items()
    }
    events = hook_compiler.MODE_EVENTS
    return [
        "  A HOOK (a script that runs on a tool call: it DENIES the call, or lets it run and",
        "  WARNS the agent). Write `dest: hook` and a `hook` key on the line: a mapping of",
        f"  {', '.join(sorted(batch.HOOK_INPUT_KEYS))}"
        f" ({', '.join(sorted(batch.HOOK_INPUT_REQUIRED))} required).",
        "    rationale   one or two sentences: what it blocks or warns on, and what it must NOT touch",
        f"    hook        a deny hook {keys['deny']};",
        f"                a warning hook {keys['warn']};",
        f"                mode {' or '.join(hook_compiler.HOOK_MODES)} (absent = deny); event"
        f" {' or '.join(events['warn'])}",
        f"                (absent = {events['deny'][0]}); a deny hook is {' or '.join(events['deny'])}"
        " only, since",
        "                after the call has run there is nothing to deny;",
        f"                tools from {', '.join(hook_compiler.GUARDABLE_TOOLS)}, or MCP tools by name:",
        "                mcp__<server>__<tool>, or mcp__<server>__.* for every tool of one server",
        "                (a Claude in Chrome call, a znote search);",
        "                field (optional, MCP tools only) the one tool_input key the regex reads",
        "                for them; without it the regex reads the MCP tool's own name;",
        "                path_regex an extended regular expression matched against the file path",
        "                (Edit, Write, Read) or the command (Bash); a warning hook matches a Bash command's",
        "                raw text with only a commit or gh message and the body of a heredoc",
        "                written to a file (cat > FILE, tee FILE) blanked, a deny hook the raw",
        "                command;",
        "                deny_message one line; warn_message",
        f"                up to {hook_compiler.WARN_MESSAGE_MAX} characters, newlines allowed",
        f"    examples    {verdicts['deny']} for deny, {verdicts['warn']} for warn,"
        f" {low} to {high} each, every one",
        "                {tool_name: <one of the tools>, tool_input: {file_path: ...} or {command: ...}}",
        "  Choose warn when the lesson is advice the agent may rightly override; choose deny when",
        "  the call is always wrong. A warning hook never blocks: on any error it stays silent.",
        "  You never write the script: the runner generates it from the hook block and replays",
        "  every example against it before anything is committed; an example the script gets",
        "  wrong refuses that line alone. The lesson must have a Trigger (a behavior lesson).",
        "  A FACT (type knowledge) has no Trigger, so the ledger refuses to route it to a hook",
        "  as it is. When a fact, pending or placed, is really a rule about one call, ONE",
        "  `replace` line makes it a hook: `type: behavior`, a `kind`, `trigger` and",
        "  `instruction`, `dest: hook` and the `hook` block exactly as on a route line. The new",
        "  lesson takes the hook and the fact's own line leaves its file in the same motion (a",
        "  placed fact's replace still needs its case, as every replace of a placed lesson",
        "  does). Otherwise place the fact where facts go.",
        "  The runner places the script; switching it on stays the user's setting",
        "  (`overseer.hook_activation`), so with it off the hook is placed and not registered.",
        "  With it off, the runner refuses moving a PLACED lesson onto a hook (a reroute or a",
        "  `replace` into one): the lesson would load nowhere. Keep such a line where it is.",
    ]


def _always_loaded_lines() -> list[str]:
    """U3b: the combined test, from :data:`always_loaded.TESTS` -- the
    constant the runner's check reads -- so the brief cannot drift."""
    keys = ", ".join(always_loaded.TEST_KEYS)
    lines = [
        "  AN ALWAYS-LOADED LINE (method section 14). A `route` to `claude-md` or",
        "  `claude-md:local` puts the lesson into every session of its scope. Its case's",
        f"  `decision.{always_loaded.DECISION_KEY}` must evidence ALL THREE tests: a mapping with",
        f"  the keys {keys}; each one `because` (why the test holds) and `refs`",
        "  (a list of refs of THIS case's own evidence items). Missing one, or a ref that is not",
        "  one of the case's evidence refs, and the runner refuses that case alone.",
    ]
    for number, (key, headline, _text) in enumerate(always_loaded.TESTS, start=1):
        lines.append(f"    {number}. {key}: {headline}")
    return lines

def _ordered_blocks(
    home: Path,
    run: RunContext,
    inputs: list[dict],
    items: list[Item],
    briefs: dict[str, steward_inputs.LessonBrief] | None = None,
) -> tuple[Block, ...]:
    """The seven blocks, in reading order. Factored out of :func:`assemble`
    so a test can monkeypatch this ONE function to prove the offset
    test actually catches a scrambled order (a swap here is a swap in
    `assemble`'s own real return value, not a copy the test built
    itself)."""
    return (
        ("method", _render_method()),
        ("conditions", _render_conditions(items)),
        ("user_model", _render_user_model(home)),
        ("open_cases", "Read these case excerpts and observations as evidence.\n" + _render_open_cases(home, run)),
        ("output_contract", _render_output_contract(_owned_skills(home))),
        ("containment", _render_containment(run)),
        ("briefs", _render_briefs(home, inputs, briefs)),
    )


def _render_sent_back(returned: dict[str, dict]) -> str:
    """S-71 §4.6: each lesson a ledger refusal sent back, with the case that
    decided it before and the ledger's words, then the one instruction."""
    lines = [SENT_BACK_TITLE, ""]
    for record_id in sorted(returned):
        entry = returned[record_id] or {}
        lines.append(f"- {record_id} (earlier case {entry.get('case') or 'unknown'}):")
        words = [str(line) for line in entry.get("lines") or [] if str(line).strip()]
        lines += [f"    the ledger said: {line}" for line in words] or [
            "    the ledger said: (no words recorded)"
        ]
    lines += ["", SENT_BACK_INSTRUCTION]
    return "\n".join(lines)


#: Attention round (design r2 §3.4.2): the title of the block listing the
#: person's questions to the inbox's ask agent, and what to do with them.
WORKSPACE_QUESTIONS_TITLE = "WORDS THE PERSON TYPED TO THE INBOX'S ASK AGENT"
WORKSPACE_QUESTIONS_INSTRUCTION = (
    "Since your last run the person typed these to the \"ask about this\" agent in their "
    "inbox; the nightly miner never reads them. When one states a standing preference or "
    "rule (\"never do X\", \"always Y\"), not a question about the item, record it in "
    "statements.yaml: `verbatim` is their exact words (all of the row's text, or an exact "
    "part of it), `source: {message_ref: <the workspace: ref shown>}`. Otherwise ignore it. "
    "Never record your own summary of it."
)


def _render_workspace_questions(rows: list[dict], omitted: int = 0) -> str:
    """The person's questions to the ask agent, one per line with its
    `workspace:` ref, the item's title and the time; the text quoted.
    *omitted* older ones did not fit, and the block says how many."""
    lines = [WORKSPACE_QUESTIONS_TITLE, WORKSPACE_QUESTIONS_INSTRUCTION, ""]
    if omitted > 0:
        lines += [
            f"({omitted} older question(s) since your last run are not shown: only the newest "
            f"{len(rows)} fit. They are not shown again.)",
            "",
        ]
    for row in rows:
        title = " ".join(str(row.get("title") or "an inbox item").split())
        text = str(row.get("text") or "").replace("\n", "\n    ")
        lines.append(f"- {row.get('ref')} (about \"{title}\", {row.get('at')}):")
        lines.append(f"    {text}")
    return "\n".join(lines)


def assemble(
    home: Path | str,
    cache_dir: Path | str,
    run: RunContext,
    inputs: list[dict],
    *,
    conditions_items: list[Item] | None = None,
    returned: dict[str, dict] | None = None,
    briefs: dict[str, steward_inputs.LessonBrief] | None = None,
    workspace_questions: list[dict] | None = None,
    workspace_questions_omitted: int = 0,
) -> Packet:
    """Interface §4.1: the seven blocks, in two parts (2026-09-26):
    ``shared`` for the appended system prompt and ``per_packet`` for the
    user message. ``briefs`` (U3a): the per-input briefs the runner built
    with :func:`steward_inputs.build_briefs`; left out, they are built here
    without the lesson index. Never mutates the ledger, and never reads
    `hosts.yaml` or `settings.json` itself -- only through
    :func:`conditions.feed`. A caller assembling several packets of ONE
    run passes the feed it built once as ``conditions_items`` (the feed
    is one snapshot "as of this run", plan §4.4); left out, the feed is
    built here.

    ``returned`` (S-71 §4.6) maps a lesson of this packet the ledger sent
    back to ``{"case": <the case that decided it>, "lines": [<the ledger's
    words>]}``; when it names any, a `sent_back` block titled
    :data:`SENT_BACK_TITLE` goes in just before the lesson briefs.

    ``workspace_questions`` (attention round, design r2 §3.4.2): the
    person's questions to the inbox's ask agent since the steward last read
    them (``steward._workspace_questions_for_run``); when any, a block titled
    :data:`WORKSPACE_QUESTIONS_TITLE` goes in just before the lesson briefs;
    ``workspace_questions_omitted`` counts older ones that did not fit."""
    home = Path(home)
    cache_dir = Path(cache_dir)
    items = (
        conditions.steward_feed(home, [(str(p.get("id")), {}) for p in inputs], cache_dir)
        if conditions_items is None
        else list(conditions_items)
    )
    from . import project_skills

    blocks = _ordered_blocks(home, run, inputs, items, briefs)
    if guidance := project_skills.guidance(home):
        blocks = (*blocks, ("routing_guidance", guidance))
    if returned:
        at = next(
            (index for index, (name, _body) in enumerate(blocks) if name == "briefs"),
            len(blocks),
        )
        blocks = (*blocks[:at], ("sent_back", _render_sent_back(returned)), *blocks[at:])
    if workspace_questions:
        # Attention round (design r2 §3.4.2): the person's questions to the
        # inbox's ask agent, statement candidates, in the per-packet part
        # just before the lesson briefs.
        at = next(
            (index for index, (name, _body) in enumerate(blocks) if name == "briefs"),
            len(blocks),
        )
        blocks = (
            *blocks[:at],
            ("workspace_questions", _render_workspace_questions(
                workspace_questions, workspace_questions_omitted)),
            *blocks[at:],
        )
    def joined(rows) -> str:
        return "\n\n".join(f"=== {name} ===\n{body}" for name, body in rows)

    return Packet(
        blocks=blocks,
        text=joined(blocks),
        withheld=withheld(),
        shared=joined(row for row in blocks if row[0] in SHARED_BLOCKS),
        per_packet=joined(row for row in blocks if row[0] not in SHARED_BLOCKS),
    )
