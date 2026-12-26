---
description: Optionally triage pending self-learn records in a bounded review batch — analyze, decide what an agent can, resolve via CLI verbs.
argument-hint: [--skill <name> to scope the batch]
---

*(For readers of older specs: what this command calls* **retire** *the
specs used to call* **graduate***, and what it calls* **replaced** *they
called corrective supersession — both land in the same ledger status,
`superseded`, told apart by the field that names what covers or replaces
the record.)*

Run one bounded self-learn review session. You are a **thin caller**: you
analyze and present; every resolution — compile, commit, sentinel, push,
note capture — is a `self-learn` CLI verb. You never edit canon targets,
never run git, never implement routing mechanics yourself. If you find
yourself about to compile or commit something, stop: that is the verb's
job.

Let `LEDGER = ${SELF_LEARN_HOME:-~/.self-learn}` throughout — the ledger
home, its own git repo, independent of any code repo (doc 13).

**On Windows:** under the PowerShell tool `LEDGER` is
`$env:SELF_LEARN_HOME`, or `$HOME\.self-learn` when that is empty
(`${...:-...}` is Bash's notation, which PowerShell does not read as a
default value), and paths take backslashes.

## Session start

1. `self-learn sentinel hold` — pause autosync for the batch. (The verbs
   heartbeat it on every mutation; you release it at the end.)
2. Read `SKILL.local.md` in the deployed self-learn skill folder if present.
   Report any error reading an existing file.
   Read the routing doctrine — you will analyze with it:
   `~/.claude/skills/self-learn/references/routing-doctrine.md` (the
   deployed skill's references dir)
   and the card-section registry beside it (`card-sections.yaml`) — the
   sections it defines are what you write per proposal and show per
   card, in its order, under its labels. This command deliberately names
   no section keys: the registry is the only source of the section set,
   so section changes never require editing this file.
   **On Windows:** the deployed skill is
   `$HOME\.claude\skills\self-learn\` (under `$env:CLAUDE_CONFIG_DIR`
   when that is set), and the doctrine's §5.1 (hook proposals) is
   written for Linux: for §5.1 read `routing-doctrine-windows.md` in the
   same references folder instead, the §5.1 the analyst on Windows is
   sent. Every other section applies as it is.
3. `self-learn list --json` — build the queue: **treat every item the
   CLI returns as queued** (it already excludes still-deferred records;
   an expired deferral resurfaces with `status: deferred` — never filter
   on `status` yourself), **oldest first**, at most **10 cards this
   session** (respect a `--skill <name>` scope from
   $ARGUMENTS). The queue is the steward's: it decides every pending
   lesson nightly, so this session is optional — someone stepping in by
   choice, never a backlog to drain. Keep the batch bounded. Say up front
   how many are pending and how many this batch covers.

## Per record: analyze BEFORE presenting

For each queued record **without a fresh valid proposal** (`has_proposal`
false, or `proposal_fresh` false), perform the inline analysis the M2
worker will later take over (a pure producer swap — same file, same
schema):

1. Read the record (`pending/lrn-<id>.md` in its bucket under `LEDGER`:
   `skills/<name>/` for `skill:<name>` scope, `projects/<slug>/` for
   project scope (the slug appears in `list --json` output), `user/` for
   user scope).
2. Apply the doctrine and write the proposal sibling
   `<bucket>/proposals/lrn-<id>.yaml` — destination, alternates,
   rationale, already_canon(+reason), model, analyzed_at, **and the
   `card:` map** — every section the registry requires for this proposal
   kind, written per that section's `instruction` and the doctrine §8
   register (story first; concrete behavioral before/after; steelman the
   no). **Never emit `record_sha`** — the CLI stamps it next.
3. `self-learn proposal validate <id>` — validates the schema and stamps
   `record_sha`. Exit 1 = your YAML is schema-invalid: fix it and
   re-validate. Exit 2 = secret-scan hit: treat as blocked (below).

Only then present the card. A card must never show an unanalyzed record.

**Fast path (M2):** a record whose proposal is fresh and schema-valid
(`has_proposal` + `proposal_fresh` both true — usually the background
worker's output) is presented AS-IS, one tap, no re-analysis. The inline
analysis above is the fallback, kept forever, never the default.

## The card

**Layout — the card is the `card:` map, rendered for a human.** The
question text is the card sections in registry order (headline leading,
under the registry's labels where a label helps), written for a reader
returning cold after a week away. Machine metadata — record id,
destination enum, scope, diff preview — is a compact footer AFTER the
human sections, never the opener. Do not lead with `lrn-…`, do not
paste record slugs as titles, and do not let filing rationale masquerade
as decision context. Render every section present in the proposal's
`card:` map — including any whose content is "nothing here": an explicit
all-clear is decision information, not filler, and the registry's
instructions say which section gives the reader their foothold for the
Discuss option.

**Decide what you can yourself.** Most records need no person: an
outdated, already-covered or plainly-placed lesson is yours to decide —
apply the verb with `--note "<why>"` (recorded `By: agent`; on `route`,
`reroute`, `replace`, `revise` and `reconsider` also `--by agent`, which the
other verbs do not take) and report it in the session summary. Put a record to the person only for a needs-you reason:
a login, sudo, spending money, a change to their system outside
self-learn, writing into another repo's git history, a conflict between
two things they said, or self-learn broken past its own repair. For such a
record, ask with one AskUserQuestion — **four options** (the tool's hard
limit; free-text "Other" is always there beyond them):

- **Apply** — the option's description names the destination; the
  preview may carry the diff of what the managed section/reference
  gains. Honesty note on the card: the compiler regenerates from the
  record at apply time, so what lands may differ in detail from the
  preview. On choice:
  `self-learn route <id> --by analyst` (proposal's destination, the user
  accepted it as shown) or `self-learn route <id> --dest <target> --by
  human` if the user chose another; `--by agent` when you decided an easy
  item yourself. **You run these verbs from an agent shell, so every one
  of them needs `--note "<why>"`** (the CLI refuses without it, before
  writing anything) and is recorded `By: agent` in the ledger commit; and
  `route`, `reroute`, `replace`, `revise` and `reconsider` also need
  `--by analyst|human|agent` saying who chose (refused without it; never
  `steward` or `overseer`, which are the sheet runners'). The user's own
  terminal is unchanged. Put the user's decision and reason in the note,
  in their words where you can.
  **Hook proposals are the one exception to regenerate-at-apply
  (M3-2):** the preview must show the proposal's `script` field IN FULL
  — the exact executable bytes the route will commit verbatim (P9: eyes
  on the exact diff, never a summary) — plus the analyst's stated
  over-block from the rationale. After a hook Apply the guard is inert
  until activated: run `self-learn hook activate <id> --note "<why>"`
  yourself — it places the symlink, registers it in
  `~/.claude/settings.json` and verifies it — and report the outcome
  (`hook deactivate <id> --note "<why>"` reverses it). Nothing is left
  for the person to do by hand.
  Separately, when the user's delegation switch
  (`overseer.hook_activation`) is on, the overseer — and, since S-72
  (2026-09-28), the steward — places and activates a hook route it
  decided by code on its own owned path (S-66); with the switch off it
  places the route and parks it with a receipt saying activation is
  delegated but switched off. Either may carry the hook's compile input
  on its own sheet line (`hook: {rationale, hook: {tools, path_regex,
  deny_message}, examples: {allow, deny}}`, or a warning hook's
  `hook: {mode: warn, event, tools, path_regex, warn_message}` with
  `examples: {allow, warn}` — S-73) instead of an analyst
  proposal; the CLI still generates the script from it and replays the
  examples before anything commits, and a failed replay refuses that
  line alone.
- **Discuss** — open-ended: drop into conversation with the record and
  proposal in context. You may **edit the pending record** per the user's
  direction (pending substance is freely editable; use Edit on the record
  file only). Every Discuss-path edit **ends by calling
  `self-learn proposal validate <id>`** — it re-stamps freshness and
  scans the edit. Exit 2 = scan hit: the card is **BLOCKED** — show the
  matched span, and do not resolve this record until the user redacts or
  rephrases (edit again, re-validate). Exit 1 = schema-invalid proposal:
  fix and re-validate before proceeding. When the discussion lands on a
  decision, re-present the card (or invoke the verb the user named).
- **Reject** — no follow-up question: `self-learn reject <id> --note "…"`
  with the reason as you understand it (from your agent shell the `--note`
  is required; when the person chose reject without a reason, write that
  in it: `--note "user gave no reason"`). Prior decisions reach the
  analyst as cited cases (U7).
- **Defer** — `self-learn defer <id> --note "<why>"` (default +30 days) or
  `self-learn defer <id> --until YYYY-MM-DD --note "<why>"` if they name a
  date.

**Applying decisions — `self-learn batch`, never a hand-written script
(U-verbs S-54, R3).** Each bullet above names the verb call ONE decision
resolves to; you record it as one line in this session's decision sheet
(`{id, verb, ...that verb's own fields — note/until/to/dest/…}`) rather
than firing it immediately. Every `route`, `replace` and `revise` line
carries `by:` saying who chose, with the same three meanings as `--by`
above: `by: analyst` (the user accepted the proposal as shown), `by:
human` (the user chose it), `by: agent` (you decided an easy item
yourself). From your agent shell `batch` refuses the whole sheet without
it (exit 64, nothing written, the preview too): the sheet runs as you, and
who ran it is not who chose. Apply the whole sheet in **one locked run**
at Session end (or at any natural pause — mid-batch is fine): `self-learn
batch <sheet.yaml>`, previewed first with `self-learn batch <sheet.yaml>
--dry-run` when you want to see every item's outcome before committing
anything. `batch` is the **one** executor — 42 verb calls across two
hand-written apply scripts is exactly the scaffolding this replaces; a
review session must never hand-sequence a run of individual `self-learn
<verb> <id>` shell commands as its own bulk-apply mechanism. A sheet item
naming a `host` verb or a hook route is refused at validation (nothing
runs) — sequence those by hand, outside the sheet. A `--dry-run` of a
sheet carrying a hook route reports that item refused and exits 1,
exactly as the real run would — the overseer's and the steward's own
runners (13 §7.4; S-72) are the only callers a hook route is ever not
refused for, and this session is never one of them. The opposite holds for
a `reference` route (2026-10-06): the steward's and the overseer's runners
refuse a route to `reference` (a fresh route or a re-decision), and this
session, which runs as a person, still may route there.

**A sheet may name the decision case it is applying (S-65).** A
top-level `case: case-<8hex>` key is optional; when present, the sheet's
receipts thread automatically to that case's Application section (no
extra call needed). An unknown top-level key — including a hand-written
`actor:` — is refused before item 1 runs, the same way an unknown item
key is refused today. Results JSON gains the same `case` field, and a
sheet item after a stop point is reported with `state: not-attempted`
rather than being silently dropped from the output.

**One new verb joins the sheet grammar**, scanned and lock-guarded like
every other write:

- `revise` — a wording fix, never a substance change: keys `section`,
  `text`, `because`. Refused on anything but a pending or deferred
  record. Use it before a `route`/`reject`/etc. in the same sheet when
  the lesson is right and its sentence is wrong.

`reconsider` is not a sheet verb — it is a command,
`self-learn reconsider <lrn-…> --case case-… --by <who decided> --note "<why>"`
(from an agent shell both are required), run by the steward's
runner or by hand against a successor case (`kind: reconsider`, naming
the record's original case in `supersedes`). The sheet that then carries
the corrected verb names that same case with the top-level `case:` key;
naming it is what makes a resolution verb legal again on an
already-routed record — a resolution verb on an already-routed record is
otherwise refused. This is what lets a wrong route or reject be
corrected: the original case is marked superseded by the `reconsider`
case, and it is the new verb the sheet applies that actually takes
effect. For a wrong **reject** specifically, the corrected sheet's first
item is `reopen` (already legal on a rejected record, no case needed for
that step) followed by the corrective verb, both receipted to the same
case — reopening back to `pending` is what makes the corrective verb
ordinary again, never a further widening of `route`/`rehome`/`revise`
to admit a rejected record directly. A `routed → rejected` (or
`→ deferred`) correction is a plain status flip plus the removal of the
record's compiled line from its host surface inside the same locked
section — never a `supersede` of the record; the CASE is superseded,
the record is re-decided (decided at U5's gate, 2026-09-14). A record
routed to a `hook` destination cannot yet be corrected this way
(`reject`/`defer` under a reconsider case) and the verb refuses by name.
A record routed to `reference` can (2026-10-06): its entry block leaves
the shelf file in the same locked section the status flips in. When
nothing but self-learn's header is then left on the shelf, its pointer
line leaves the always-loaded file too (the whole block when no other
line is left), and a default `references/LEARNINGS.md` that nothing names
any more is deleted; a shelf holding a person's own text keeps both. In a
plain host the files are changed and the compile record updated, never
committed there, and only files git ignores are written: a shelf or
pointer file git tracks refuses the line (`needs-person`).

**Moving a placed lesson to a different destination (U3b, S-72,
2026-09-28).** Under the same `kind: reconsider` case, a `route` line on
an already-routed lesson re-decides where it lives: the runner applies it
as `reroute`, which retires the old placement and writes the new one in
one motion (the old routing block moves into `history`). `dest` is
required. Re-decidable FROM: `claude-md` (any variant), `skill-md`,
`new-skill`, `reference` and `hook` (the shared retirement path, which
keeps its own refusals — an unreadable `hosts.yaml`, a hook script it
cannot find). TO: `claude-md`, `claude-md:local`,
`claude-md:rules:<topic>`, `skill-md`, `reference:<file>`, and `hook` —
`reference:<file>` only for a person (the steward's and the overseer's
runners refuse it), `hook` only with the line's own compile input
(`hook:`), and only for the steward's or the overseer's runner; never
`new-skill`. The case must
supersede a case that covers the lesson, so a lesson routed by hand with
no case at all cannot be re-decided this way. The same line naming the
destination the lesson already has is "already routed — nothing to
change".

**Two different undo paths — do not confuse them.** Among supersessions,
`reopen` is for a mistaken retirement only: `self-learn reopen <id> --note
"<why>"` restores a wrongly retired record to `pending` with no successor case
needed, because the named surface never actually covered it, so there is
nothing to supersede. A wrong `route` or other resolution is revisited
with `reconsider` instead, which opens a new case and a new verb rather
than reverting the old one — a routed record's correction is itself a
decision, recorded as one, not a reset to an earlier state. `reopen`
also keeps its existing use for a rejected record, unchanged; it is
refused for a replaced record, which has a live successor.

`by:` names the actor that made the decision and is permitted on every
resolution verb. On a `route`, `replace` or `revise` line it says who
chose, and from your agent shell you always set it (`analyst`, `human` or
`agent`, as above; the sheet is refused without it). On the other
resolution verbs leave it out: who rejected, deferred or retired is who
ran the sheet, recorded from the shell (`By: agent` from yours). The value
set also includes `steward` and `overseer` — those two are written only by
the steward's and the overseer's own runners, never by a hand-written
sheet.

**Scope mismatch** — not a card option and not a question: when a pending
record's firing range clearly belongs to a different scope than the bucket
it's filed in (captured at user scope but really only fires inside one
skill or one project, or vice versa), move it yourself: `self-learn rescope
<id> --to <scope> --note "<why>"` (`user`, `skill:<name>` or
`project:<path-or-slug>`). Say in the summary that the move **discarded
the current proposal and re-analyzes the record in the new bucket** — the
analyst's judgment is bucket-relative, so a carried proposal would render
a stale card reasoning from the wrong scope.

**Retire** — when the proposal sets `already_canon: true` on a single
card, the right resolution is retirement, not routing: replace Apply with
**Retire** (`self-learn retire <id> --covered-by <surface> --note "<why>"`), naming the
surface that already covers it (a `claude-md`, a `SKILL.md`, a reference
file, or an output style), and showing `already_canon_reason`. Never
reject an already-canon record for being redundant — the lesson won.
(`graduate` was removed on 2026-10-24; `superseded_by` now carries `covered_by:<kind>:<name>` in
place of the old literal `"canon"`.) For compatibility, `report --json`
keeps its existing `graduated` machine key even though human-facing
report text says "retired."

**Bulk-acknowledge** — a homogeneous group of already-canon records gets
**one** multiSelect card listing them, not N detail cards. Each item gets
**one human line** (the proposal's first card section in registry order —
what the episode was about, in plain words) plus where canon already covers it
(`already_canon_reason`); the record id rides along as metadata, never
as the label. Every selected record resolves via its own
`self-learn retire <id> --covered-by <surface>` call; any the user
de-selects gets an individual card in this batch.

**Budget card (U-cap, 02 §4).** Run `self-learn report --json` and read
`.context_budget`. If **any** signal carries `flagged: true`, open the
batch with **one** budget card — never one card per signal. The card
**states the flagged facts and offers**; it never demands, never blocks,
and is dismissible with no action.

Offers, in this order, and only for signals that are actually flagged:

- **`crowding` flagged** → **state the near-duplicate pairs and their
  scores.** Do **not** offer `route --collapse`: those records are
  routed, and the collapse path refuses anything not still pending
  (`verbs.py:2559-2564`), so the offer would be an action that cannot
  run. Say who folds them instead: merging placed duplicates is the
  overseer's, on its weekly run (`replace` with `also`, S-85). If they
  should be folded sooner, stage a `kind: reconsider` case with one
  `replace` line naming the survivor and the rest in `also` (§ Cases) and
  apply it; nobody folds them by hand. When the fold is a fresh capture
  instead, it links one predecessor with
  `self-learn teach … --supersedes <lrn-id>` (**one id — the flag is
  single-valued and the field is scalar; never repeat it**).
- **`composition` flagged** → offer **Retire**
  (`self-learn retire <id> --covered-by <surface>`) for the named oldest
  entries, showing `managed_share`, `managed_share_growth_30d_pp`, and
  `caution_share`. State `past_is_lower_bound` when any delta is shown.
- **`growth` flagged** → state the rate and `doubling_days_est`. **Offer
  nothing.** There is no per-record action for a rate; it is a fact for
  the human, and manufacturing an action for it would re-create the cap.
- **`budget` flagged** → state `session_baseline_words` /
  `session_baseline_tokens_est` and the largest **baseline** surface,
  then `session_max_words` with `largest_project_key` named as the
  project that would add it. **Never quote `all_hosts_words` as a
  session cost** — if it is shown at all, label it "not a session cost".
  If `totals_are_lower_bound`, say so.

**Tri-state, before any of the above:** a signal whose `flagged` is
`null` is **not** an all-clear. Say "could not measure" and name the
states from `surfaces_unmeasured` / the row `state` values. A card that
renders `null` as quiet is the exact fail-open the design forbids.

**The constraint that rides on every offer:** read
`.context_budget.conditional.reference.safe_overflow`. When it is
`false` or `null`, the card **must not** suggest "route it to references
instead" as the relief. Quote `.why`. Routing to an uninstrumented or
cold shelf trades a measured cost for an unmeasured one, and that is the
move this whole design exists to refuse.

**A signal is never a reason to refuse a route.** If the human routes
into a flagged surface after reading the card, that is a correct outcome
and the verb behaves identically to an unflagged route.

**Merge cards (M2).** After the budget card, before the per-record cards, list
`<bucket>/proposals/merge-*.yaml`. A cluster whose members are ALL still
pending gets ONE card (never per-member cards): show each member's
leading card section (registry order), with the `suggested_survivor` pre-selected and overridable.
Apply resolves the whole cluster in one verb call:
`self-learn route <survivor-id> --collapse <cluster-id> [--dest …]` —
all mechanics (evidence merge, sightings, losers superseded, proposal
sweep) live in the verb. A cluster with any resolved member is
invalidated — never show its card; the worker sweeps the file.

**Contradiction edges.** If a proposal carries `contradicts:`, judge each
edge yourself: apply the ones you judge real with
`self-learn link contradicts <id> <target> --note "<why>"` (recorded `By:
agent`) and report them in the summary — proposed by the analyst, written
only by the verb (11 §2.4). A conflict between two things the user said is
the one kind that needs them: it is an inbox item, not a card.

**"Not holding" — information, not a question (11 §2.2).** After the
queue cards, read `self-learn report --json`: any ROUTED record with
unconfirmed recurrence-suspect telemetry (suspects exist beyond the
record's own `recurrences` list — match on the event `nonce` vs recorded
`ref`s) is the steward's to re-decide (`steward-method.md` §10), so show it
as information only: *"Routed <date>. Sighted <N> times since; the steward
will re-decide it."* Never ask the person whether a stale rule should
change. Where you can judge it yourself, decide it with `--note "<why>"`
(recorded `By: agent`; the `route` below also takes `--by agent`, the
other verbs take no `--by`); the resolutions map to verbs:
- **Revise** → capture the better wording (`self-learn teach
  --supersedes <id> …`) and route it — supersession does the retirement.
- **Escalate** → same, routed toward the stronger surface (`--dest`).
- **Tolerate** → `self-learn confirm-recurrence <id> --event <nonce>
  --tolerate --note "<why the rule stays>"`.
- **Retire** → discuss; retirement without a successor is
  `self-learn retire <id> --covered-by <surface> --note "<why>"` (something already
  loaded covers it) — or, if a rewritten successor exists, `supersede`
  (which displays as **replaced**, `replaced by lrn-…`). When you cannot
  tell which, leave it to the steward.
- **Dismiss** → `self-learn dismiss-suspect <id> --event <nonce> --why
  <reason> --note "<why it's false>"` — the sighting was a matcher
  false-positive, not a recurrence at all; the telemetry event is
  preserved, only the card clears.
A plain confirmation (recurrence is real, fix comes later) is
`confirm-recurrence <id> --event <nonce> --note "<why>"` without `--tolerate`. Read `basis` before choosing
Tolerate vs Dismiss: `fire-suspected-violation` (renamed from
`fire-violated` — a fire is always a suspicion for the steward to check
against the transcript line, never a confirmed violation by itself) is
the model's own suspected report, while `miner-match` and
`title-token-overlap` are text-similarity heuristics that can fire on a
lesson nobody actually violated. (A basis recorded before this rename
still reads `fire-violated`; the CLI accepts both spellings on read.)

Read each verb's output line: it reports the commit and push state. Show
the CLI's message verbatim on the card and never work around it with
direct file or git operations. A non-zero exit is not one thing — read
which:

- **1** — the verb REFUSED (secret scan, dirty compile target, an
  unregistered host; on a hook route also: no validated hook proposal,
  a stale `record_sha`, or a failed example replay). An unknown record
  id is **64** (usage), not 1. Nothing was written. *(All five destinations compile as of M3 — the
  old exit-2 "compiler lands at M3" no longer exists for verbs; a hook
  refusal names the missing step, show it verbatim. The ledger
  `config.yaml` `one_motion_route:` opt-in — S-10 amendment 2026-07-16 —
  affects only one-motion `teach --route`; inside review you always
  route captured records through the cards, config or no config.)*
- **3** — committed, but the **push failed**. The resolution is safe
  locally; `self-learn push` retries it (see Session end).
- **4** — committed, but the push hit a **rebase conflict**. The rebase was
  aborted and the commit kept. Run `self-learn push` once more after the
  other writer finishes; if it still conflicts, that is a product gap —
  capture it with `self-learn teach` and say so in the summary. Never
  hand the person a git command.
- **5** — the ledger home is missing / not a git repo. Nothing was written
  and nothing can be: stop the batch and tell the user.
- **6** — a git operation failed or timed out **before the verb wrote
  anything** (commonly: another producer — a worker or the miner — held
  the commit lock too long). The lock is taken before the first mutation,
  so nothing is half-done: it is safe to retry once the other producer
  finishes. `reconcile` also returns 6 when it held back an invalid orphan
  and had nothing else to commit (8 when it committed the rest around it);
  there the repair is the one it prints, not a retry.
- **7** — the record WAS written but its **commit failed**. This is the
  opposite of 6 and must never be treated as it: the record has already
  moved (e.g. pending→resolved) and a blind retry fails with 64 "record
  not found". The CLI prints the exact repair command — show it verbatim
  and say the ledger is half-written. `self-learn reconcile` fixes the
  simple cases (an uncommitted record); a half-committed rename needs the
  printed command.
- **64** — usage error (bad flag/id); for `batch`, also a whole-sheet
  validation failure (unknown verb, unknown item key, malformed id,
  `version != 1`) — nothing in the sheet ran. `self-learn teach` (the
  Revise action above, and one-motion `teach --route`) shares this same
  64 for its own usage errors (A22, fold r1, 2026-09-04 — was a private
  2; a bad *home* is still 5, unchanged).
- **8** — `batch`, and `reconcile` since 2026-09-27 (`EXIT_BATCH_PARTIAL`;
  for `reconcile`: it committed every orphan except the invalid or blocked
  ones it names and those that depend on them). For `batch`: the run completed with
  **some items applied and at least one refused** — the ledger DID
  change. Read the `--json` envelope's per-item `rc`/`state` to see which
  landed and which refused; a refused item's own reason renders the same
  as a single verb's would. `batch` returns **1** only when **nothing**
  in the sheet landed — 1 keeps its "nothing was written" meaning exactly
  even inside a batch; 8 is what a partial run reports instead.

Only 3, 4, 7 and 8 mean "the ledger changed"; 1, 5, 6 and 64 mean it did not.

**`batch`'s process code, when more than one item hits a ledger-level
failure (3/4/6/7), is the WORST of those under the severity order
`7 > 4 > 3 > 6 > 1 > 0`** — never a raw max of the item codes, which
gives the wrong answer on two pairs (`{3,6}` and `{4,6}`, where the
ledger DID change but a naive max reports 6, "nothing written"). Read
`batch`'s own summary line, never re-derive the process code by hand.

Codes 6 and 7 exist separately because they used to be one code making one
claim, which was true for one of its two causes (audit 2026-07-16). If you
ever see a self-learn surface report a state it cannot know — "nothing was
written" from a layer that did not do the writing — that is the same bug
class, and it is worth a capture.

Separately from the table above, the unattended run commands — `mine
run`, `mine kick`, `worker run`, `worker kick`, and `steward run` (the `## Cases` and
`## Steward run` sections, below) — use a smaller, separate contract
(FW-85): `0` something ran and landed; the new `EXIT_HELD` (10) means
the run found nothing due and held — this is NOT a failure, and before
FW-85 it was indistinguishable from `0`; `6` a STOP intent blocked the
run before it started — a different cause from the verb table's `6`
above, with the same consequence: nothing was written; `64` usage.
The two kicks only start work and return, so their `0` means a run was
asked for or started, not that it did anything: `mine kick`'s `requested`
and `spawned`, `worker kick`'s `spawned`. `self-learn mine status` shows
how the mine ended, or why it never started.
Before FW-85, a held run and an actually-successful run both returned
`0`, so a wrapper script or a human glancing at `$?` could not tell
"nothing to do" from "something happened" — `EXIT_HELD` is the fix, not
a new failure mode.

## Cases

Every steward and overseer decision is a **decision case**
(`$LEDGER/cases/<yyyy-mm>/case-<8hex>.md` — six frozen-then-appended
sections; S-65) rather than a bare verb call. You do not normally need to
touch these directly in a human review session — routing through the
cards above still works exactly as before — but they are how you inspect
what an unattended run decided, and how you correct it:

- `self-learn case show <id> [--evidence-only] [--json]` — the frozen
  decided account. `--evidence-only` is BLIND by default (no separate
  `--blind` flag): it is an ALLOWLIST, keeping only the frontmatter's
  `case`, `opened_at`, `actor`, `kind`, `records`, and `supersedes` —
  `outcome`, `superseded_by`, `parked_for`, `parked_reason`, `presented`,
  and any key added later stay out unless named here — plus the Identity
  and scope, Evidence, and Dependencies sections; never the Decision,
  Application, or Later-observations sections — so it hides the verb,
  the reasoning, and the receipts, not only the reasoning. Read it first
  if you are re-examining a decision before reading the full view, the
  same discipline the overseer follows.
- `self-learn case list [--since T] [--provisional] [--parked-for
  overseer] [--parked-reason <reason>] [--record lrn-…] [--json]` — the
  index; use it to find what ran overnight or what is waiting on the
  overseer. `--parked-reason` filters on the closed set (`hook`,
  `always-loaded-user-scope`, `broad-removal`, `authority-unclear`,
  `scope-conflict`, `skill-proposal` — the six the steward chooses — plus
  `plain-host-committed-file`, `attempts-exhausted` and `ledger-refused`,
  which its runner writes for it; the runner also writes `scope-conflict`
  for a case that would move a lesson the steward already moved, or one a
  person or the overseer moved last).
- `self-learn case observe <id> --by agent --kind
  examined|presented|statement|corrected|dependency-moved --text …
  [--ref …] [--presented-outcome agreed|corrected|noted]` (`--by` is
  required; from your shell it is `agent`) — appends a Later
  observations entry with its own `obs-<8hex>` id; never edits the
  frozen account. `--presented-outcome` applies to a `presented` observation only.
  A `statement` or `dependency-moved` observation whose reference is one
  of the case's own dependencies queues that case for the steward's next
  nightly run automatically — you do not additionally ask for a
  reconsideration.
- `self-learn statement add --verbatim … --ref
  transcript:<session>#L<n>|conversation:<obs-id> --recorded-by agent
  [--answers …] [--scope …]` — records something the user actually said,
  verbatim (from your shell `--recorded-by human` is refused: you captured
  the words, and they stay the user's through the ref),
  with what it answers and its stated scope. `conversation:<obs-id>` is
  the reference to use for words typed into the overseer's own
  conversation, where no transcript line exists.
- `self-learn user-model add --container <A-E> --title … --because …
  --source own-words|system-reading --by agent --statements
  stmt-…[,stmt-…] …` / `user-model lapse um-… --by agent
  --changed-condition <key>|--contrary <ref>|--consolidated-into um-…
  --at <date>` — the hand path into the model of the user (`--by` is
  required; from your shell it is `agent`). A system
  reading in containers B or C needs at least one statement id behind it
  — the CLI refuses one that names none. An entry is marked seen only
  through `case observe --kind presented`, never by any other write, and
  a presentation clears "provisional" regardless of what the user says
  in reply, or whether they reply at all.

A parked case (`kind: parked`, `parked_for: overseer`) is a question the
steward could not settle alone — its `parked_reason` names which of the
six kinds stopped it, and section 3 holds its tentative answer, if it
has one, and its reason for stopping there. Three further reasons are
written by the runner rather than chosen by the steward, and
`--parked-reason` accepts them too: `plain-host-committed-file`;
`attempts-exhausted`, which means the decision on that record failed
`runs.attempt_cap` times (default 3) for reasons that were never about
the lesson — the machinery, not the merits; and `ledger-refused`, which
means the steward decided the lesson and the ledger refused the
decision's line for a reason neither a retry nor a fresh decision can
fix — something only a person can put right, or a lesson already sent
back once. Such a case asks the overseer to decide the lesson itself,
with the recorded failure reason — for `ledger-refused`, the ledger's own
words — as its evidence (`03-decisions.md` S-68, S-71). Deciding a parked item
yourself in a human session still needs the successor case: write the
stage file, `self-learn case record <stage-file> --actor agent` (from
your shell; `--actor` is required) to get its id (naming
`supersedes: <parked case>`), put that id in the sheet's top-level
`case:` key, then apply the sheet the usual way — the receipts thread
back to the case automatically. Skipping the case leaves the parked case
with `parked_for: overseer` and no `superseded_by`, so it never leaves
the overseer's intake and draws a refused attempt every week. This is
the same order the overseer's own
runner uses when it decides a parked item in the user's stead — a human
resolving one is not a special case.

A `skill-proposal` case is the steward proposing a skill
(S-107): it never makes one. Its decision's
`skill` block names the skill it proposes, why, and every lesson the
skill would hold — each lesson of the case's `records`, which the case
writer checks, and any placed lessons that belong with them — and its
sheet is what the steward would do with each lesson if no skill is made.
The overseer decides it on its weekly run (build the skill, add the
lessons to a skill self-learn owns, defer, or decline); until then the
case's lessons are held like any parked case's. The steward may itself
route a pending lesson into a skill self-learn already owns
(`dest: new-skill:<name>`); a `new-skill` line from it naming any other
skill is refused. Deciding a proposal in a human session follows the
successor-case order above; `self-learn route --dest new-skill:<name>`
remains how a person makes a new skill.

## Steward run

`self-learn steward run [--dry-run] [--json]` runs the same decision the
nightly `serve` job runs, on demand, for anyone who wants a run right
now rather than waiting for the schedule; it never has a smaller
authority than the automatic run — it applies its own decisions
immediately, the same as the nightly job does, unless `--dry-run` is
given. A normal run first resumes every
obligation discoverable from a committed `cases/runs/<run_id>.json`
manifest; cache `run.json`, result JSON, the journal, and the last-run
marker are projections and never recovery authority.

- `--dry-run` writes its stage files and no ledger commit or completed-run
  watermark — a fixture and
  inspection flag, never a rollout step: it shows what a run would do,
  the same way `batch --dry-run` previews a sheet.
- Every routed or resolved record from a steward run carries `by:
  steward` — filter `case list` or the record's own history to see which
  decisions were the steward's.
- The steward decides an always-loaded line (`claude-md`, `claude-md:local`)
  itself, under the combined test — all three of "it always has to apply",
  "missing it costs more than carrying it", "cheaper fixes aren't working"
  must hold, each evidenced in the case's `decision.always_loaded`
  (`02-schema.md` §3a.2). A case missing one is refused on its own; its
  lessons stay open for a later run, and the packet's other cases apply.
  The overseer corrects a wrong one afterwards; the same rule holds for its
  own successor cases.
- *(E3b, 2026-10-11)* The steward rewrites a lesson's words with `replace`
  (`03-decisions.md` S-85): a new lesson that takes over from the line's
  lesson, and from each lesson in its `also` (a merge), with the old ones
  kept as replaced. It replaces a pending or deferred lesson whose claim is
  wrong (a `kind: resolution` case, outcome `replaced`) and merges pending
  lessons of its own packet; a placed lesson only through a `kind:
  reconsider` case of the case that covers it, and only to correct or widen
  it. A shortening or a merge of placed lessons it parks for the overseer
  (`authority-unclear`) with its tentative answer. The runner refuses, pair
  by pair: a replace case without `decision.rewrite` (every idea of the old
  text, and where it went), a line whose id or `also` id is not in the
  case's `records`, and, for the steward, a placed lesson replaced in any
  other case or merged through `also`. A lesson the overseer holds is never
  replaced by the steward (S-81).
- A route to a path-scoped rule (`claude-md:rules:<topic>`) may name its own
  globs on the sheet line (`rules_paths: [...]`, U3b / S-72); they win over
  an analyst proposal's and are checked the same way — the proposal's shape
  rule and glob translation when the sheet loads, the absolute-path and
  reachability checks (`--allow-empty-glob` / `allow_empty_glob: true` the
  one escape) when the line runs. A bad glob refuses that line alone.
  A route into a rules topic whose file already has a `paths:` list is
  refused when the line carries no `rules_paths` (no sheet key unscopes a file);
  a record that `supersedes` one routed to the same topic in the same bucket
  (same scope and, for a project lesson, the same project) inherits its globs
  when the line names none, and `self-learn show --json <id>` prints a routed
  lesson's `routing.rules_paths`. A dead glob for a file the lesson guards
  against recreating is kept with `allow_empty_glob: true`. The same keys ride
  a `route` line under a `kind: reconsider` case (applied as a reroute).
- Exit codes follow the unattended-run contract in the exit-code list
  above: `0` is `dry-run` or `applied`; `EXIT_HELD` (10) is `idle`,
  `disabled`, or a held `steward.lock`; `8` is `partial`; `1` is
  `refused`; `6` is `stopped` because a STOP intent blocked the run before
  it started; `64` is usage.
- There is no per-run cap on records decided — a large queue is decided
  in one run, across as many model calls as it needs; the run record
  prints calls, turns, and duration per call so an unusually long run is
  visible the morning after, never silent.
- `partial` output names both the committed results already established
  and the original record obligations still unfinished. A failed packet
  does not erase a committed prefix or prevent a later independent packet
  from being decided; a ledger STOP (exit 5, 6 or 7) or a bookkeeping halt
  does stop every later case, packet and maintenance operation. A sheet item
  the ledger refused with nothing written — a route, reject, defer,
  retire or supersede turned away at preflight included — is receipted
  `refused` and the rest of the sheet, the later cases and maintenance carry
  on; only a host-outcome verb that failed AFTER its ledger commit landed
  halts, because that is a real half-state with a host obligation
  outstanding. What becomes of a lesson whose line the ledger refused (at
  preview or at dispatch) follows the refusal's kind (`03-decisions.md`
  S-71): only git trouble (`git`) and a target file with uncommitted edits
  (`target-busy`) leave it `unfinished` for a later run to re-drive up to
  the cap, while a lesson whose status changed since the run selected it is
  closed as `overtaken`, the steward's own bad line (`bad-line`,
  `destination-unavailable`, or a status that does not fit the verb) is
  `returned` for the next run to decide again, once per input version, and
  anything only a person can fix (`needs-person`, `unclassified`, or a
  second refusal of a lesson already sent back) is parked for the overseer
  at once with `parked_reason: ledger-refused`, and it shows in the inbox. A
  secret-scan hit in the lesson's own record is `refused` and never parked,
  and a `returned` lesson counts in the run's refused count, so a run that
  sent a lesson back never reports plain success.
- *(2026-09-28)* After a run that applied a route, rehome or rescope, the
  run itself runs one `recompile` of those lessons' own host targets, so a
  host write the run left owed (a host commit a pre-commit hook refused, a
  rehomed routed lesson's new target) no longer waits for you to run
  `self-learn recompile`. It is journaled (`recompile`, or
  `recompile-failed` if it raised — it never fails the run); a target it
  still cannot write is printed as `steward run: recompile skipped …` and
  is not retried in the run. The daily `maintenance` job retries it
  (S-119); run `self-learn recompile` yourself only as part of curing the
  cause (usually the hook's finding), never as routine upkeep.
- A failure that is not a judgment on the merits — the model call failed,
  timed out, hit the turn bound, staged output that would not validate, or
  a git write failed or half-landed, or the ledger refused an item for git
  trouble or a target file with uncommitted edits — is retried by a LATER
  run as a fresh attempt with its own single repair turn, never re-driven
  inside the same run. *(2026-09-27)* Three exceptions: an overloaded API,
  a rate limit, a server or network error is retried once at once, inside
  the same attempt; a model or Claude Code version the call cannot run with,
  or an authentication failure, holds the run without counting an attempt
  and it shows in the inbox once (a login hold is the one popup); and one bad case/sheet pair or one stray file in
  the stage costs only that pair (its lessons are asked about again on a
  later attempt), while a stray file elsewhere in the ledger is noted to you
  and never committed. A decision
  the steward refused on its merits is never retried, and
  neither is anything a secret scan blocked. After `runs.attempt_cap`
  (default 3) failed attempts the run is CLOSED so a new run can start:
  every record it could not decide gets a parked case for the overseer
  carrying the real failure reason, that record's disposition records
  `abandoned` with the successor case's id, and it shows in the inbox
  (`03-decisions.md` S-68). An attempt that runs and changes nothing counts
  toward the cap exactly like one that failed, so nothing can spin
  unnoticed.
- The run's report names its coverage across the nine case outcomes
  (route, reject, defer, retire, replaced, rehome, revise, no-action,
  parked — the outcome set in `02-schema.md` §3a) crossed with the three
  scopes (user, project, skill) and says plainly which of those
  twenty-seven cells had nothing in them this run — an empty cell is
  stated, never left for you to notice by its absence. A case decided
  after being parked counts under its deciding outcome; the overseer's
  consolidations of user-model entries are reported on their own line,
  not as a case outcome.

A steward run never asks you anything mid-run; read its cases afterward
(§ Cases, above) the same way you would read anyone else's.

## Session end

1. If the session's decision sheet still has unapplied items, apply it
   now: `self-learn batch <sheet.yaml>` (one locked run — never a
   hand-written sequence of individual verb calls). Read its exit code
   per the table above; on **8** or **1**, show the refused items' own
   reasons from the `--json` envelope.
2. `self-learn sentinel release`.
3. Summary: resolved (routed/rejected/retired), deferred, and what
   remains pending beyond this batch.
4. If `batch` (or any verb) reported a failed push ("PUSH FAILED —
   commit kept", exit **3**), run `self-learn push` once and show its
   result. If it still fails, say so loudly — the commits are safe
   locally.
