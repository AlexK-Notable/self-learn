# 02 — Schema: the learning record and its storage

## 1. The record

One file per learning: YAML frontmatter (machine fields) + markdown body
(the lesson itself). Filenames: `lrn-<8char-id>.md` — 8 **random lowercase
hex** chars.

```yaml
---
id: lrn-4c1e9a2f
type: behavior            # behavior | knowledge
scope: skill:home-assistant   # skill:<name> | project | user
kind: anti-pattern        # behavior only: anti-pattern | surface-rule | reasoning-pattern
source: teach             # teach | auto-memory | backlog | session | rewrite (S-79, S-85: written through replace; S-108: also through restate)
status: pending           # pending | routed | rejected | deferred | superseded
created_at: 2026-07-12T09:14:00Z
sightings: 2              # set when a merge proposal is collapsed at review
                          #   (the worker itself never writes records)
evidence:                 # pointers, never transcripts
  - {session: f687d7ce, ts: 2026-07-12T09:13:41Z, quote: "never edit .storage while HA is running"}
  - {origin: "GOTCHAS.journal.md#2026-06-08", note: "added when the merge proposal was collapsed at review"}
# (no proposal block — the worker writes proposals/lrn-4c1e9a2f.yaml, a
#  sibling file; see below. The record itself is untouched between capture
#  and routing, so cross-machine analysis never mutates a synced file.)
routing:                  # written on routing; null before
  routed_at: 2026-07-13T18:02:00Z
  destination: hook
  by: human               # FW-64: the actor that chose the destination —
                          #   human | analyst | agent | steward | overseer
                          #   (this line was stale even before FW-64:
                          #   U-reach's §2.3 already introduced `analyst`
                          #   and never updated this comment; `agent` names
                          #   the SDK pane's own `propose_verb` route
                          #   proposals — verbs.py's `ROUTING_BY_VALUES`;
                          #   `steward` and `overseer` widen the same list,
                          #   2026-09-13, S-65 — every sheet item and case
                          #   `actor` field draws from it). *S-109:*
                          #    who chose, never who ran the
                          #   verb (that is the commit's `By:` trailer); from
                          #   an agent's shell the verb must be told (`--by
                          #   analyst|human|agent`), and so must a `batch`
                          #   sheet's route/replace/revise line (`by:`,
                          #   §3a.1 item 5)
  reference_file: null    # 2026-07-16 (doc 13 audit): `reference`
                          #   destination ONLY — WHICH references file got
                          #   the entry (`--dest reference:<file>`); absent
                          #   ⇒ LEARNINGS.md, the pre-doc-13 default, so
                          #   records routed before the field existed still
                          #   read correctly (the audit verified this
                          #   against all 14 live reference-routed
                          #   records). Load-bearing: recompile and the
                          #   drift check READ it to find the target.
                          #   compilers.reference_target_path is the one
                          #   place that mapping lives.
  hook:                   # 2026-07-16 (M3): `hook` destination ONLY —
    script_path: hooks/…  #   host-relative path of the applied guard and
    script: "#!/usr/…"    #   the exact APPROVED script bytes (M3-2:
                          #   drift check + recompile re-APPLY these
                          #   bytes, never regenerate from changed
                          #   inputs, with the two exceptions in 08
                          #   §8.1 (an outdated warning hook; a deny
                          #   guard's older blank-input test); --selftest byte-compares disk vs
                          #   this field). Secret-scanned like all
                          #   record writes; ~2 KB per routed hook.
  new_skill: <name>       # 2026-07-16 (M3): `new-skill` destination ONLY —
                          #   which plugin/skill the scaffold created;
                          #   recompile, drift, markers, and supersede
                          #   READ it to find the target.
  # no commit hash here — a commit's own hash can't live in a file it
  # contains. The record→commit link is the commit MESSAGE, which carries
  # the record id ("self-learn: route lrn-4c1e9a2f → hook"); git log --grep
  # by id recovers it.
supersedes: null
superseded_by: null
resolution_note: null     # optional; the human's why, written once at
                          #   resolution (route/reject/graduate) — see §2
resolution_by: steward    # *S-109*, a `rejected` record only:
                          #   who made the current rejection — human |
                          #   agent (a shell) | steward | overseer (a sheet
                          #   runner, never the line's `by`). Absent when
                          #   unknown (a record rejected before the field
                          #   existed); a reopen displaces it into the
                          #   `resolution` history entry as `by`
---

## Trigger
About to edit a `.storage/*.json` file while Home Assistant is running.

## Instruction
Stop the HA container first. HA caches `.storage` in memory and rewrites it
on shutdown, so a live edit is silently clobbered.
```

**Body shape by type:** `behavior` → `## Trigger` (the firing condition — the
record's real key, written so the model recognizes the moment) + `##
Instruction` (what to do, carrying the *why*). `knowledge` → `## Fact` +
optional `## Context`. One lesson per record; a capture containing two
lessons becomes two records. *Amended 2026-10-07 (S-79):* a `behavior`
record may carry an optional `## Context` too (any number of lines, at
most one such section), and `source: rewrite` marks a lesson
written through `replace` (S-85; the actor stays in `routing.by` and the case). *Amended (S-108):* `restate` also writes `source: rewrite`: a new `pending` lesson with no `supersedes`, beside a closed lesson it leaves alone; its one note by the actor names that lesson (see the `restate` verb under §3a.1). *Amended (S-84):* `teach --context` writes that section for a
behavior lesson as it does for a knowledge lesson; the loaded text (Trigger and
Instruction, or Fact) is the core of the lesson and `## Context` holds the
background, as `skills/self-learn/references/lesson-writing.md` tells every writer.

**`## Episode brief` — a miner-only, compiler-excluded body section**
*(added 2026-07-18 — UX survey item 5; doc 12 §11 is the miner-side
contract, 09 §2.3 the display, 09 §11 Y-21 the register, 10 §3 U18 the
build).* An **optional** body section, written only for
`source: session` records (a producer convention, not a validator gate —
see below) — a 100–200-word plain-words
reconstruction of the origin episode (the attempt→failure→correction→
resolution arc, in the human's domestic terms), written by the
**transcript miner** at land from its transcript read (doc 12 §11). It is
a *record-body* section, not a proposal `card:` section, for a load-
bearing reason: **cards are the analyst's artifact** (the `card:` map
below, written by the M2 worker / pane per `card-sections.yaml` and
routing-doctrine §8), while **the record body is the capture producer's
artifact** — the miner writes records, never cards, and doc 12 §1's "no
card-registry change" pin depends on that boundary. Homing the brief in
the body keeps the miner writing only what it already writes (a record),
needs no card-registry change, and does not couple the brief's existence
to a later successful worker run. *(Alternates weighed and rejected: a
`card:` section written by the miner — producer writing the analyst's
artifact, and cards render at the TOP of Detail, pushing decision content
down; a record field lifted into a card by the worker — couples the brief
to the worker run and still lands it in the top card region; a
frontmatter field — prose does not belong in machine frontmatter and it
would bloat every `list --json` parse; a sibling file — the analyst's
space, an extra thing to sweep on rehome/resolve and scan out-of-band,
whereas a body section is secret-scanned on every write (§2), moves
byte-untouched on rehome/rescope *(true of the BODY unconditionally —
corrected 2026-08-28, code gate r2, N-r2-2: since U-verbs §3.2 widened
`--to` past project↔project, a cross-scope move now rewrites the
record's `scope:` frontmatter to match the destination — §2 `rehome`'s
own amendment above — so only the body, never the whole record byte-
for-byte, is guaranteed untouched)*, and is git-versioned with the
record.)*

- **Validator (register it as optional; do not gate compilers on it).**
  `## Episode brief` joins the record's **optional** body sections
  (`records.py` `OPTIONAL_SECTIONS`), permitted for both `behavior` and
  `knowledge` records. The one-lesson duplicate guard **will** refuse a
  repeated `## Episode brief` **once the section is registered** — the
  U18 build adds `"Episode brief"` to both type tuples; `_validate_body`
  only duplicate-guards names it knows, so the guard does not apply until
  then. Existing records stay valid (unknown headings already pass; this
  merely *documents and de-duplicates* the section). It carries **no**
  `required` weight — a mined record without one is valid (no-backfill,
  below).
- **`source: session` is a producer-side convention, not a validator or
  render gate — stated honestly.** In practice only the miner writes a
  brief, and only onto `source: session` records (12 §11). But the
  validator does not key the section to `source`, and the Detail render
  keys on **section presence**, not provenance. So a human who, on the
  Discuss / pane edit path, adds a `## Episode brief` to a `teach`
  record produces a record that **validates and renders** — this is
  **accepted**: it is a human editing their own pending record's body
  (legal under §2 freeze-at-routing), the same edit path that can rewrite
  Trigger or Instruction, and it is covered by the same
  `proposal validate` secret-scan checkpoint (§2) that guards every
  non-CLI body write. The gate that matters — the leak surface — is the
  scan, and the scan is provenance-blind by design.
- **Compiler exclusion — pinned, and it holds by construction.** Every
  compiler selects body sections by **explicit heading name** —
  `compilers.py` `_body_sections()` maps all `## …` headings, then each
  compiler reads only the names it wants: the managed-section compiler
  and the reference-journal compiler both do `sections.get("Trigger")`,
  `.get("Instruction")`, `.get("Fact")`, `.get("Context")` and **nothing
  else**; there is no whole-body dump anywhere in `compilers.py` or
  `hook_compiler.py`. So `## Episode brief` is extracted into the map but
  **never read into any compile target** — it can never reach a managed
  section, a `references/` journal entry, a hook script, or a scaffold.
  **Obligation (do not regress):** no compiler may add a
  `sections.get("Episode brief")` (or any glob-all-sections) read, and a
  regression test asserts that for a record carrying a `## Episode
  brief`, **no** compiled output (managed section, reference journal,
  hook) contains the brief text. The brief is decision-surface material
  only (09 §2.3); it must never leak into canon. *Amended 2026-10-07
  (S-79):* `## Context` is read for either record type, by the reference
  journal only (after the Instruction or the Fact); the managed-section
  entry line never reads it.

**The proposal sibling.** The pre-analysis worker writes its analysis to
`proposals/lrn-<id>.yaml` beside the record — never into the record itself:

```yaml
# proposals/lrn-4c1e9a2f.yaml
destination: hook         # skill-md | claude-md | reference | new-skill | hook
alternates: [skill-md]
rationale: "deterministic guard beats advisory text for a destructive edit"
already_canon: false      # true ⇒ the lesson is already fully present in
                          #   loaded canon (01 §3.2's criterion). A
                          #   structured field, not prose: UI surfaces
                          #   group and bulk-resolve on it, and 07 §4
                          #   contract 2 forbids parsing it out of
                          #   rationale text. Set by the backlog importer
                          #   and the worker; `list --json` surfaces it.
                          #   Bulk resolution of a true-flagged group is
                          #   GRADUATION (§2 `superseded_by: canon`),
                          #   never rejection. (Added 2026-07-12, G-3
                          #   phase 2 — 09 §2.2/P1-2; previously this
                          #   judgment lived only in free-form rationale.)
already_canon_reason: ""  # optional one-liner rendered on the detail page
diff: proposals/lrn-4c1e9a2f.diff   # PREVIEW ONLY — compilers regenerate from
                                    # the record at apply time (01 §3.5)
record_sha: sha256:a1b2c3d4e5f6     # of the normalized record at analysis
                                    #   time — proposal staleness = hash
                                    #   mismatch, NEVER file mtime (git
                                    #   checkouts rewrite mtimes; M2 review).
                                    #   STAMPED BY THE CLI at proposal
                                    #   validation, never emitted by the
                                    #   model (same normalization fn as
                                    #   evidence.origin's content hash)
model: claude-opus-4-8
analyzed_at: 2026-07-12T09:25:12Z
card:                     # human-facing review-card sections (added
  headline: "…"           #   2026-07-14, decision-support contract —
  impact: "…"             #   routing-doctrine.md §8). A map of section
  discuss: "…"            #   key → markdown text. The section SET —
                          #   keys, labels, display order, required-ness,
                          #   and each section's writing instruction —
                          #   lives in the skill's card-sections.yaml
                          #   registry, NOT here and NOT in any surface:
                          #   analysts write the sections the registry
                          #   requires; surfaces render the map
                          #   generically in registry order, skipping
                          #   absent keys and rendering unknown keys
                          #   last. Adding/changing/retiring a section
                          #   is an edit to the registry file only.
                          #   VALIDATOR POSTURE (M1): `card` is optional
                          #   (pre-contract proposals stay valid) and
                          #   shape-checked only — a mapping of
                          #   non-empty string → non-empty string; the
                          #   secret scan already covers it via the
                          #   full-sibling-text rule. Required-section
                          #   enforcement is analyst discipline until
                          #   T13, where the worker's output QA revisits
                          #   strictness (08 §7).
```

**The merge proposal** (M2; same directory, `proposals/merge-<8hex>.yaml`):

```yaml
cluster_id: merge-9f3d2c1a
records: [lrn-4c1e9a2f, lrn-77ab01cd]   # SAME BUCKET ONLY in v1 — the worker
                                        #   never emits a cross-bucket cluster;
                                        #   if it judges records in different
                                        #   buckets to be one lesson, it splits
                                        #   them into per-bucket proposals
suggested_survivor: lrn-4c1e9a2f        # worker's nomination (best-formed
                                        #   trigger/instruction); the human's
                                        #   collapse card confirms or overrides
rationale: "same .storage-while-running lesson: one teach, one backlog import"
record_shas:
  lrn-4c1e9a2f: sha256:a1b2c3d4e5f6
  lrn-77ab01cd: sha256:0f9e8d7c6b5a
model: claude-sonnet-5
analyzed_at: 2026-07-13T02:10:00Z
```

Merge-proposal lifecycle: removed (`git rm`) when the cluster is collapsed at
review, **or** as soon as any member record resolves individually — a partial
cluster is invalid and must not resurface as a card.

**Hook-destination extension** *(M3; the one documented exception to
regenerate-at-apply)*: a `destination: hook` proposal additionally carries
the structured compile input — `hook: {tools: […], path_regex: "…",
deny_message: "…"}` plus the full generated script text and the analyst's
allow/deny example inputs. *S-73 (2026-09-28):* the block may also carry
`mode` (`deny`, the default, or `warn`) and `event` (`PreToolUse`, the default,
or `PostToolUse` for `warn` only); a warn block carries `warn_message` (at most
2,000 characters, newlines allowed) in place of `deny_message`, and its examples
are `{allow, warn}`. The keys are a closed set per mode. `routing.hook` records
`mode`/`event` when the block states them and the message under its mode's key;
a payload with neither reads as deny + PreToolUse. *S-247 (2026-12-07):*
`tools` may name `Read` (matched on `tool_input.file_path`, as Edit and
Write are) and MCP tools, as `mcp__<server>__<tool>` or
`mcp__<server>__.*` for every tool of one server (letters, digits, `_`, `-`
only; `hook_compiler.MCP_TOOL_RE`). An MCP tool has no pinned field: the
block's optional `field` names the one top-level `tool_input` key its regex
reads (a jq identifier, `hook_compiler.INPUT_FIELD_RE`), and without it the
regex reads the tool's own name; `field` is refused on a block that names no
MCP tool. An example's `tool_name` must be one the block's tools cover (a
server pattern covers its server's tools). `routing.hook` records `field`
when the block states it. Native Windows refuses an MCP block when it builds
the rule (the evaluator models the built-in tools' pinned fields only), so
such a hook is placed and replayed only where its Bash script runs.
*Fix round after the blind review (2026-12-07):* what a NEW deny guard may
block is bounded, on every watched tool, Bash included
(`hook_compiler.deny_breadth_problem`, run before the replay wherever a guard
is placed: a one-motion or sheet route, a replace into a hook). Its
`path_regex` must not match an empty value (`x*`, `^`, `(a|)`), and it must
carry at least one `allow` example whose watched value (the pinned field, the
block's `field`, or an MCP tool's own name) is not empty, so the replay shows a
real call it lets through; an allow set of empty values, which every guard lets
through unread, no longer vouches for a pattern such as `.` that would deny
every Read. A refusal reads `hook refused: …` and is the line's `bad-line` on a
sheet. Warning guards never block and are not bounded. A guard already placed
is never re-judged: activation, regeneration and the self-check replays do not
run the check. The bytes of the warning scripts and of the Edit/Write deny
script are pinned beside the Bash deny pin (`tests/test_hc_b_hook_bounds.py`).
The route verb applies that content **verbatim**
(byte-identical to the approved diff; P9 — the target is executable);
a `record_sha` mismatch aborts and forces re-analysis + fresh approval,
never silent regeneration (`08-build-plan.md` §8.1).

Keeping the proposal out of the record means that after capture, **the only
writer of a pending record is the human** — the worker's clustering emits
merge *proposals*, never record edits (blind re-review 2026-07-12). A stale
proposal can never corrupt a record. Honest scope of the guarantee: the
*ledger* is race-free single- and multi-machine (record-per-file, new-file
writes); the shared *compile targets* (managed sections) are not
record-per-file, so concurrent multi-machine routing degrades to autosync's
standard safe rebase-halt (`01` §5) rather than being excluded outright.

## 2. Field rules

**S-161 provider amendment (2026-11-22).** `confirmation_keys` is an optional
list of non-empty strings in record frontmatter (absent/null means no keys).
`confirm-held --key` appends one validated event key under the ledger commit lock;
no writer removes entries. It is metadata, independent of `notes[].key`, and
survives retirement/supersession for the record's lifetime. Reusing a key is a
read acknowledgment, never a new confirmation or a refreshed date. New keys use
the shared feedback-key contract in 22 §4; readers retain compatibility with
older non-empty strings. Each distinct confirmed observation adds one key and
one commit: callers should confirm meaningful observations, not every selection.
There is deliberately no TTL or lossy compaction: forgetting a key permits an
old retry to become a new observation. Exact retained keys are the audit trail.


> **Amendment 2026-07-15 (11 §3, ratified):** the frontmatter gains the
> adjudication-plane fields — `verified`/`verified_how`, `incident_cost`,
> `generality`, `env`, `routing.follow_up` → `follow_up_done`,
> `recurrences` (append-only, ts+origin minimal facts), `last_confirmed`,
> `links.contradicts`. All optional (existing records stay valid), all
> **metadata class** like `superseded_by` — verb-written, mutable in every
> status; the substance freeze below is untouched. The owning verbs and
> their pinned commit subjects are 11 §2.5's table; tolerate-notes land in
> `recurrences[].note`, never `resolution_note` (which stays write-once).
>
> **Amendment 2026-08-24 (U-dismiss, 11 §2.2/§2.5):** the frontmatter
> also gains `dismissed_suspects` (append-only) — a human's ruling that a
> `recurrence-suspect` telemetry claim was a matcher false-positive, not
> a real recurrence. Same metadata class as `recurrences`, but its `ref`
> is **REQUIRED and load-bearing**, unlike `recurrences[]`'s courtesy
> pointer: a dismissal is a fact about one specific machine claim, and
> without the nonce it clears nothing and means nothing.
>
> **Amendment 2026-08-28 (U-verbs §4.10):** the frontmatter gains two more
> append-only lists, both **metadata class** like `recurrences`/
> `dismissed_suspects` above — verb-written, mutable in every status, the
> substance freeze below untouched. `history` records what a verb
> **displaced**: `reopen` moves a `resolved` record back to `pending` and
> appends the old `resolution_note` as a `history` entry (`event:
> "resolution"`, carrying the displaced `status`/`note`) before clearing
> the field, so a write-once value can be superseded without being
> destroyed; a later verb correcting a wrong routing destination displaces
> the old `routing` block the same way (`event: "routing"`). `event` is a
> **closed set** — `{"resolution", "routing"}` — a third displacement kind
> is a decision, not a silent widening. `notes` records what someone
> **added**: `self-learn note <id> --append TEXT` appends `{at, by, text}`
> (plus an optional `key`, the validated provider/batch event token from
> 22 §4) to `notes[]`, in any status. `by` names who wrote the entry
> (S-244, 2026-12-07): the CLI's runner (`human` or `agent`), a sheet's
> runner (`steward`, `overseer`, `agent`, `human`), else the job or shell
> actor that is running (`attribution.current_actor`), and `human` only
> for a library call with no actor set. Entries written before that date
> say `human` whoever wrote them; they are left as written,
> never touching `resolution_note` — `notes` is additive commentary,
> `history` is what the record used to say; merging the two would make
> both unreadable. `Record.clear_resolution_note()` is the **only**
> permitted writer of `resolution_note` back to `None`, and it refuses
> unless the current note already appears in a `history` entry with
> `event: "resolution"` — the write-once field may be *displaced*, never
> *destroyed* outright. Neither key exists at all on a record no verb in
> this set has ever touched — the schema addition is **absent**, not an
> empty list.
>
> *Added 2026-09-23 (the refusal catalogue behind `03-decisions.md`
> S-71):* a later resolution of a record that already carries a note — a
> `retire` or `supersede` of a routed record, given a note of its own —
> displaces the earlier note into `history` (`event: "resolution"`, with
> the status it was written under) before writing its own, as `reopen`
> and a reconsider correction already do. The field stays write-once per
> resolution: `Record.set_resolution_note` still refuses a second write,
> and nothing is lost, because the displaced note is in `history`. Before
> this, every such resolution was refused, because the steward writes a
> note on every line.

- **`history`'s closed set widens to five kinds** *(2026-09-13 — the
  overseer build, O-0; note text amended 2026-09-14 — O-2a fold r2,
  ruling 5)*: `{"resolution", "routing", "hook-activated",
  "hook-deactivated", "reconsidered"}`, superseding the 2026-08-28
  amendment's two-kind set above without rewriting it. `hook-activated`/
  `hook-deactivated` record `13-hosting-and-separation.md` §7.4's verb
  applying or reversing a hook route, for either caller — the human's
  `hook activate`/`hook deactivate` or the overseer's own runner call.
  Deactivation is surgical (it removes exactly one registration, never a
  whole-file restore) and so never has a backup of its own to name: a
  `hook-activated` entry's `note` carries the settings-file backup path,
  or a truthful no-backup string when this call wrote none (already
  registered; or settings.json was freshly created, with nothing prior
  to back up); a `hook-deactivated` entry's `note` instead names the
  removed registration (its matcher and command) and the symlink path,
  or the same truthful "already absent"/"left untouched" string when
  nothing changed. When activation inserts or moves a registration,
  `hook-activated` stores the event name in `registered_event` and the
  exact matcher string in `registered_matcher` (S-300). Older entries
  and calls that leave settings untouched omit both fields.
  Each entry also records where it was written: `platform`
  (`linux` or `windows`, S-203), `machine` (telemetry's machine name, to
  read) and `installation` (a digest of the system's own identifier and the
  account, which tells two machines, and two accounts of one, apart,
  S-268); an older entry lacks them. `reconsidered` is the
  successor-case pointer a dependency-moved observation queues
  (`02-schema.md` §3a.2) — a decision, made once, here. *(S-109.)*
   A `reconsidered` entry also carries `by`, who decided the
  reconsideration (`--by`); the commit's `By:` trailer says who ran the verb.
- **`history`'s closed set widens to six kinds** *(2026-10-06, L8,
  `03-decisions.md` S-78)*: `moved` joins the five above.
  `ledger_ops.move_record` appends one per `rehome` or `rescope`, for every
  actor, in the same write as the `scope:` rewrite: `{at, event: "moved",
  from, to, by, case?}`. `from` and `to` are ledger-relative buckets
  (`user`, `skills/<name>`, `projects/<slug>`). `by` is the delegated
  runner's own actor, else the verb's `by`, else `human`; `case` is present
  only under a delegated sheet. A move is therefore never byte-identical:
  it is a new version of the lesson (§3a.8). Code older than this widening
  refuses such a record.
- **`history`'s closed set widens to seven kinds** *(2026-10-31,
  S-110)*: `skill-renamed` joins the six above. A skill
  rename (`skill_writer.rename`, by a person, an agent under the grant, or
  the overseer's runner) carries the skill's ledger bucket `skills/<old>/`
  to `skills/<new>/` (`ledger_ops.carry_skill_bucket`, a `git mv`) and
  appends one entry to every record it carries, in the same commit:
  `{at, event: "skill-renamed", from, to, from_blob?, by, case?}`, where
  `from`/`to` are the buckets and `from_blob` the record's git blob before
  the carry. `ledger_ops.carried_version` takes trailing `skill-renamed`
  entries back off, so the steward reads a carried lesson it has decided
  as the version it decided (no new version, §3a.8) unless the lesson was
  edited afterwards. The bucket's compile records are re-keyed to the new
  plugin path (`compiled.rekey_prefix`). Code older than this widening
  refuses such a record.
- **`<ledger>/overseer/` is not a bucket** *(2026-09-13 — the overseer
  build, O-0)*: it holds no `pending/resolved/proposals` records, is never
  a route destination, and never appears in `list --json`'s bucket
  enumeration.

- **What a placement must eventually persist, named here descriptively
  — no field below exists yet, and this amendment adds none**
  *(2026-09-11 — the placement amendment; forward work, not this
  sprint — `14-forward-work-map.md`)*: *applicability*, distinct from
  provenance (trigger-shape tags; bounded artifact/task/tool
  qualifiers; candidate project root; latest-useful-event; an optional
  validity condition, which since 2026-10-31 exists as `premises`, below
  and §3a.10); *approved activation* (a versioned snapshot of
  native mechanism, entry surface/task cue, target host, and payload
  reference — reusing `routing`'s existing `rules_paths`/`rules_topic`/
  `reference_file` rather than duplicating them); *review obligation*
  (a review-after date or a named event, a reason, and the latest human
  disposition); *evidence linkage* (existing session/origin plus
  confirmed-recurrence/held evidence, tied to a routing revision). A
  placement revision, once it exists, starts a new exposure window but
  must not erase prior sightings, validity limits, or review history —
  the same append-only discipline `evidence` already has below, applied
  to a field that does not exist yet.
- **Substance freezes at routing** *(S-8/S-12 — settled 2026-07-12,
  blind-adjudicated ADOPT)*: while
  `pending`, the body and filing may be edited freely — a typo in your own
  thirty-second-old capture is not a provenance event, and git versions
  every draft state anyway. At routing the substance freezes: `created_at`,
  `type`, `source`, and the body never change afterward; a wrong *routed*
  lesson is corrected by a new record with `supersedes:` set, and the old
  one gets `superseded_by:` + `status: superseded`. The provenance ceremony
  is for canon, not drafts. *(Added 2026-09-13, S-65:)* `self-learn revise
  <id> --section … --text … --because …` is the one sanctioned pending or
  deferred edit through a scanned verb — for refining a lesson's wording
  at adjudication
  without changing what it claims; a routed record still admits no edit but
  `reconsider` (§3a). *(S-85:)* a routed lesson's text changes only by `replace`, which writes a
  successor and supersedes the old record in one motion; the frozen record is never edited.
  `revise` may also add a `## Context` section a pending or deferred lesson lacks.
- **`replace`** *(S-85)*: keys `also, trigger, instruction, fact, context, text_from, type, kind, to, dest,
  rules_paths, because, note, by` (`because` required). The default placement is the first lesson's current one.
  Refusals and S-76 as in S-85; S-76 binds every placed lesson the replace moves. Open to the steward and the
  overseer since E3b (S-86: `batch.REPLACE_REFUSED_ACTORS` is empty), each within its column of D-AUTHOR §2.8; the
  steward replaces a placed lesson only in a `kind: reconsider` case and never merges into or from one. Idempotence:
  applied iff the
  first lesson's `superseded_by` is a lesson that `supersedes` it with this text and every `also` lesson reads
  `superseded_by` that same lesson; recovery and the post-run recompile read it by the same state read. Carried
  fields as in S-85. Commit subject `self-learn: replace lrn-old → lrn-new (<dest>)`, with `because` (and `note`)
  as the body. A merge may leave the merged line and a not-yet-retired old line loaded together for the seconds
  between commits, never neither. `replace` was the 18th sheet verb when it landed; the count is not kept here
  (`batch.PERMITTED_VERBS` is the list, which `premises` joins with S-104).
  *(2026-10-31, S-104.)* `replace` also carries `premises` (`cases.REWRITE_FIELDS`), and takes one more
  key, `adopt_region: true`, open only to the steward on an `@intact` `premise-moved` input for the region of the
  lesson it replaces: the apply adopts that region as it stands on disk (S-83) before compiling the new lesson,
  which folds a person's hand edit into the lesson, and only when the same case decides every hand edit in that
  region and quotes it (the whole-region rule, §3a.10.7).
  *(2026-12-07, S-243.)* `replace` also takes `hook`, a route line's compile input (`rationale`, `hook`,
  `examples`), and then only with `dest: hook`; `dest: hook` without it is refused ("never from lesson text").
  The new lesson -- a behavior lesson with a Trigger and a `kind`, typically a placed fact rewritten as the rule
  about one call -- is routed to the hook through the same one-motion hook path a `route_direct` takes (the
  CLI-generated script, the schema, the secret scan of the compile input, the replay of every example), and the
  old lesson's line leaves its file in the same commit. The preview runs that whole pre-flight. A sheet's
  replace into a hook is the steward's and the overseer's only (`batch.HOOK_ROUTING_ACTORS`; a person's sheet
  gets S-29's refusal, as for a hook route), and the activation leg then runs on the new lesson as it does after
  a hook route; a re-run is already applied only when that activation matches the gate. Before this a fact could
  not leave an always-loaded file for a hook in one run: its `route` to a hook is refused (a guard needs a
  Trigger), and a `replace` into a pending behavior lesson is refused while the fact is placed.
  *Fix round after the blind review (2026-12-07):* a mistake in the line's hook block (an example the
  generated script gets wrong, an invalid block, a new lesson with no Trigger) is the line's `bad-line`, through
  the same wrapper a route line's hook pre-flight uses, so the steward's repair turn sends it back. With hook
  activation off (`overseer.hook_activation`), a hook placed now runs in no session, so moving a PLACED lesson
  onto a hook -- this replace, or a reroute (`route` with `dest: hook` under a reconsider or a premise-moved
  move) -- is refused as `destination-unavailable`, identically in the preview and the run, with a refusal that
  says to keep the line where it is; a pending lesson routed to a hook is unchanged (placed-only, as before).
  The budget brief offers a hook only while activation is on. A hook a replace switched on is announced as one
  a route switched on: its effect row names the new lesson and carries `hook_activated`
  (`effects.activates_hook`, `effects.placed_lesson`), so the inbox's "turned on a hook" item, the overseer's
  `hook-activated` notice and its count see it. A re-run whose hook block differs from the one placed is not
  already applied: it is refused by name, pointing at a reconsider `route` of the new lesson.
- **`premises`** *(2026-10-31, S-104)*: a list of at most four premises the lesson rests on, each a
  claim with an optional read-only probe and the baseline the runner recorded when it was last decided; metadata
  class like `follow_up_done` (verb-written, mutable in every status, outside the substance freeze, absent until a
  verb writes it; `[]` means decided-none). Written only by the `premises` sheet verb's `set` and `rebaseline`
  actions (its third action, `restore-region`, writes a host region and no premises), by `replace`, which carries
  the field to the new lesson (`cases.REWRITE_FIELDS`), and by the sweep's code-only `refresh` re-baseline. Verbs
  and commit subjects: 11 §2.5. Shape, probe catalog, triggers and the
  three placement premises code derives (`@reach`, `@writable`, `@intact`, never stored): §3a.10.
- **`restate`** *(S-108, C4)*: keys `trigger, instruction, fact, context, type, kind, to, because, note, by`
  (`because` required; no `dest`, no `also`, no `text_from`). The line's `id` names a CLOSED lesson: `rejected`, or
  retired (`superseded` with a `covered_by:` or `canon` value). It writes the corrected text as a NEW lesson in the
  closed lesson's bucket (or `to`'s): `status: pending`, `source: rewrite`, `supersedes: null`, the closed lesson's
  evidence copied, and one `notes[]` entry by the actor (`by: overseer`) `restates <old> (<status>): <because>` whose
  `key` is `restate-` plus a digest of the new text. The closed lesson changes in one way only: it gains a `notes[]`
  entry `restated as <new>: <because>` with the same key (annotation, any status; `resolution_note`, status and text
  untouched). One ledger commit, subject `self-learn: restate lrn-old → lrn-new (pending)`, `because` as the body.
  Refused by name (`bad-line`): a lesson that is `pending`, `deferred` or `routed` (corrected with `replace`), a
  lesson replaced by a successor (restate or replace that lesson), text whose trigger and instruction (or fact) read
  the same as the closed lesson's own once white space is folded (the same words back in the queue are a reopen by
  another route; the context does not count), text of two types, a secret. A missing `because` is refused earlier,
  when the sheet loads (`BatchError`, "missing required"). In the overseer's pairs a `restate` line's lesson must be
  one of its case's `records` (`overseer.run._restate_items_problem`, the `replace` rule's first half; the pair is
  dropped otherwise).
  Idempotence: applied iff the closed lesson already carries a note with this text's key (the new lesson may be
  decided, or rejected again, by then); the overseer's crash recovery reads the same note
  (`overseer.run._candidate_establishes`). Open to the overseer and a person's sheet; the steward is refused by name
  (`batch.RESTATE_REFUSED_ACTORS = {steward}`, and the verb is left out of its generated contract), so no actor both
  writes and decides the lesson. The steward's brief shows the note on a pending lesson as
  `[restated by the overseer] …`. `restate` joins the sheet verbs (`batch.PERMITTED_VERBS`; the count is not kept
  here, as under `replace`).
- **`reopen` and a person's rejection** *(S-108, C4)*: the overseer may not `reopen` a `rejected` lesson a
  person rejected, in the run or in the preview: `NeedsPerson` (kind `needs-person`), naming the case and saying to
  write the corrected lesson with `restate` or to ask the user a question that names the reject. "A person rejected
  it" is read from the case ledger (`verbs.person_reject_case`), because a record does not store who rejected it. A case
  speaks for the lesson's CURRENT rejection when it names the lesson, its outcome is `reject`, and (a) it is open, or
  every case after it in its supersede chain is a `reconsider` case whose own outcome is not `reject` (the S-76
  correction: the overseer's reconsider case supersedes the steward's reject case and is recorded before its
  `[reopen, route]` sheet applies, so at the reopen no open case rejects; the chain is followed to the steward's case),
  and (b) it was opened after the lesson's latest displaced rejection (a `reopen`, or a reconsider-widened
  `defer`/`retire`/`replaced`, writes a `resolution` history entry with status `rejected` and its time; a case opened at
  or before that time belongs to the rejection that entry displaced, so an agent's reject, a reopen and then a person's
  hand reject leaves the agent's old case out). A case of any other outcome that names the lesson (the overseer's
  `no-action` case beside a `restate`, a steward `defer`) says nothing about who rejected it. Of the cases left the
  newest decides: one a person recorded makes it a person's rejection, one only the steward or the overseer recorded
  does not (a tie in time goes to the person, and so does a case in the same second as the displacement). With none
  left (a hand reject, which writes no case) it counts as a person's. A lesson an agent rejected stays the overseer's to
  reopen or reconsider as before (S-76). Keyed on the runner's actor, never the line's `by:`; a person's sheet and
  `self-learn reopen` are unchanged; the steward is not listed (its inputs never include a rejected lesson).
- **`evidence` is append-only** — it may *gain* entries (cluster merges add
  the merged record's provenance) but existing entries are never rewritten
  or removed. *(Draft 1 listed `evidence` as immutable while also having the
  cluster pass append to it; this resolves that contradiction.)*
- **`evidence.origin` is a stable dedupe key** *(implementability review
  2026-07-12)*: `<repo-relative-path>#<anchor>`, where the anchor is a
  heading/date anchor when the source has one
  (`GOTCHAS.journal.md#2026-06-08`) or `sha256:<first-12-hex>` of the
  normalized entry text when it doesn't (auto-memory bullets). **Never line
  numbers** — the key must survive file reflow, or rejected entries
  resurrect on the next import (the exact failure the dedupe exists to
  prevent).
- **Evidence quotes are minimal, and every record-body write is
  secret-scanned** — capture (`teach`), review edits, and merge collapses
  alike. Records are tracked files: autosync publishes each write to the
  remote within seconds, *before* any human review (E-8), and
  freeze-at-routing legalizes post-capture edits — so the scan guards the
  write path, not just the front door (blind-adjudication rider,
  2026-07-12). The scanner refuses (or redacts and flags) anything that
  trips it; quotes carry the shortest span that proves the sighting.
  *(Enforcement points, pinned 2026-07-12 — G-3 phase 2/P2-1: CLI verbs
  scan their own writes; writes that bypass CLI verbs — the review
  Discuss-edit and the G-3 pane agent's edits — are scanned by
  `self-learn proposal validate <id>` at card completion / pane session
  end, 08 §7.1 — on those two paths the scan **detects at the
  checkpoint rather than preventing at the keystroke** (agent writes
  may sync before the checkpoint runs; the resolution verbs' own
  full-file scan is the no-bypass backstop before anything reaches
  canon). The every-write claim names its mechanism on every path.)*
- **`superseded_by` ∈ {`null`, `<record-id>`, `"canon"`}.** A record-id
  marks *corrective* supersession — the lesson was wrong and a new record
  replaces it. `canon` marks **graduation** — the substance now lives in
  authored canon (a hand-weave, or the backlog's bulk-acknowledge). A
  canon-superseded record takes `status: superseded`, lives in `resolved/`,
  and carries no routing linkage. The two meanings are opposites — a failure
  and a success — and metrics must never conflate them (`04-roadmap.md`).
  Graduation's owning verb: `self-learn graduate <id>` (or the review card).
  One boundary case pinned (implementability review 2026-07-12):
  **merge-collapse losers** — records that were never routed, merely
  redundant — take `superseded_by: <survivor-id>` while still pending; the
  *corrective* reading ("the lesson was wrong") applies only when the
  superseded record had reached `routed`.

  *Amended 2026-09-13 (`S-67`, U13):* the field's domain widens to
  `superseded_by ∈ {null, <record-id>, covered_by:<kind>:<name>}`
  (`claude-md:<path>`, `skill-md:<name>`, `reference:<file>`, or
  `output-style:<name>`) — a new write always names the covering surface,
  never the bare literal `"canon"`. The two meanings this bullet already
  calls opposite now get display words to match: a canon-superseded record
  — what this bullet calls **graduation** — is displayed as **retire**; a
  record-id supersession — this bullet's *corrective* case — is displayed
  as **replaced**. Both stay one internal status, `status: superseded`;
  nothing branches on the display word. A legacy record still carrying the
  bare literal `superseded_by: "canon"` is read as a retirement whose
  covering surface is unrecorded — never invented, never blocking the read.
  The `graduate` alias was removed on 2026-10-24; use
  `self-learn retire <id> --covered-by <surface>`;
  `self-learn supersede`/`--supersedes` are untouched by this rename (they
  were never the ambiguous word). `reopen` widens to admit a wrong
  **retire** back to `pending`; it stays refused for a **replaced** record,
  since undoing a live successor is `reconsider`'s territory
  (`misc/audit-2026-09-02/steward-design/plan-steward-2026-09-12.md` U5),
  never a reopen.
- **Lifecycle metadata may mutate**: `status`, `routing`, `sightings`,
  `scope`/`kind` (triage may re-classify — the filing is never frozen).
  `deferred` adds `deferred_until` (default: +30 days — the record is
  excluded from cards and pending counts until then) and `deferred_count`
  (at 2, the review card suggests reject). A `defer` note is kept in the
  ledger commit's body only, and the steward's brief for the lesson carries
  it whole, saying who wrote it *(S-271)*. The commit's `By:` says
  who put the lesson off; `Words-by:` in the same final block says who wrote
  the note: `human` for what was typed into the page's form or at a terminal,
  `agent` for an agent's draft the user confirmed and for everything from an
  agent's shell. Without `Words-by: human` the note is never called the
  user's: an older commit's note is shown as of unrecorded authorship. The
  user's own note is read on the next nightly run instead of on the date: the
  lesson is selected although its date is ahead, until a run has decided with
  the note in front of it, and that run either acts on what they asked or
  leaves a `note` line and their date. Just before an attempt the run reads
  the lesson and its note together, records that deferral, and builds the
  brief from that same reading, so a note changed since the selection is the
  one read and the one counted. It reads both again when the file cannot be
  read or the newest `defer` commit did not set the lesson's date. If they
  still cannot be established, the lesson stays open with its deferral as
  recorded and that attempt does not ask the steward about it; the attempt
  counts, so a lesson that never can be read is parked at the attempt cap with
  its note still unread. If git cannot say, the run stops before any attempt
  and a later one resumes. *Limits, decided with this rule:*
  `Words-by:` guards at the agent's shell, like every other person-only verb.
  An agent that calls the library verb from Python with `by="human"`, or
  submits the page's form in the owner's signed-in browser, is believed: it
  can already write anything into the ledger. The field is believed in a
  commit of any age, since no commit carried it before this change (counted on
  the live ledger, 2026-12-25: none). All such writes are
  **human-triggered** — the worker writes only proposal files, merges
  included (blind re-review 2026-07-12) — and never per-session; nothing in
  this schema is touched by merely *using* Claude Code (the gen-1
  counter/autosync-storm bug is excluded by construction, E-8).
- **`resolution_note`** *(added 2026-07-12, UI direction — `07-review-ui.md`)*:
  optional free text, written **exactly once** at resolution
  (route/reject/graduate; the CLI verbs take `--note`, the review card's
  free-text path feeds it), echoed into the resolving commit message. Legal
  under freeze-at-routing — it is part of the resolution event, not a later
  edit of substance. It is the user's *why*, and it is fuel: the M2 worker's
  rejected-proposal digest reads it, so a noted denial teaches the analyst
  why that proposal class loses *(Amended 2026-09-14, U7: the digest no
  longer reaches the analyst prompt — prior decisions arrive there as
  cited cases instead, §3a.1 item 6, below; `_digest` still reads
  `resolution_note` this way, unused in that path)*. Secret-scanned like
  every record-body write.
- **Lifecycle notes for the implementer** *(deliberate choices, stated so no
  one hunts for missing fields)*: rejection/supersession provenance is
  carried by git — the resolving commit's author, date, and message are the
  who/when, so there are no `rejected_at`/`reason` fields *(amended
  2026-07-12: the **why** may now live in `resolution_note`, above; git
  remains the who/when)* · `status:
  routed` records live in `resolved/` (the directory is the umbrella for all
  terminal statuses; the status stays precise) · **every resolution verb
  commits**, with pinned message formats — `self-learn: route lrn-… →
  <target>` · `self-learn: reject lrn-…` · `self-learn: defer lrn-… until
  <date>` · `self-learn: graduate lrn-…` · `self-learn: supersede lrn-… →
  lrn-…` — and `resolution_note` becomes the commit body, so no resolution
  ever rides an anonymous autosync commit (the M2 digest greps these
  messages; implementability review 2026-07-12) · a deferred record keeps
  `status: deferred` while hidden — queue membership is *computed* from
  `deferred_until`, not read off the status · `teach --route` writes its
  record directly to `resolved/` as `status: routed`, never transiting
  `pending/` · `source: session` is written by the doc-12 transcript miner
  *(swept 2026-07-17 — this line predated the miner: it originally
  forward-declared the enum for a v1.1 SessionEnd appender (O-3);
  O-3 settled 2026-07-15 as the miner instead, live since M2.5)* · record ids are **random**
  (collision-resistant across offline machines); a sequential counter would
  add/add-conflict on every parallel capture.
- **`self-learn rehome <id> --to <path-or-slug>`** *(added 2026-07-18 —
  feedback round 3 item 3; 09 §11 Y-18 is the surface register entry)*:
  moves a **pending** (or **deferred**) record to **any registered
  scope** — `user` | `skill:<name>` | a registered project bucket
  *(widened 2026-08-28 — U-verbs §3.2, ruling R1; originally
  project→project only — the repair for capture-cwd filing the lesson
  under a narrower repo than its real firing range, the umbrella-project
  case, routing-doctrine §3)*. `--to` accepts the UNION grammar shared
  with `rescope` below (`_resolve_move_target`, one resolver behind
  both verbs): the literal `user`; `skill:<name>`; a
  `project:<path-or-slug>` prefix; or a bare path/slug, read as a
  project (the `host rebind` naming precedent) unless it collides with
  a reserved literal — a registered project host directory literally
  named `user` needs `project:user` or `./user` to reach it. What moves: `pending/lrn-<id>.md` alone, one
  `git mv` into the target bucket's `pending/`; the target bucket's
  `{pending,resolved,proposals}/` dirs are created if absent and its
  `meta.yaml` stamped from the registered path (13 §3) — hosts.yaml
  stays the only registration authority; the verb registers nothing.
  The record's bytes are untouched **apart from `scope:`** *(amended
  2026-08-28 — U-verbs §3.2)*: a project→project move rewrites nothing
  (both read the literal `"project"` — the round-trip write is
  byte-identical there), but a move crossing a scope literal
  (`user ↔ skill:<name> ↔ project`) rewrites `scope:` to match the
  destination — a re-home is still a filing move, never a substance
  edit of anything else (the freeze rules above are unaffected;
  `sightings`, `evidence`, deferral metadata all ride along unchanged —
  a deferred record moves and stays deferred). **Proposal siblings are swept
  (`git rm proposals/lrn-<id>.{yaml,diff}`), never moved**: the
  analyst's destination judgment is bucket-relative (which CLAUDE.md,
  which references file) and `record_sha` staleness cannot catch a
  move — the hash is of record content, which didn't change — so a
  carried sibling would render an honest-looking stale card. The
  worker re-analyzes any proposal-less pending record on its next run;
  re-proposal in the new home is the honest cost of the move. **The
  same commit also `git rm`s any `merge-*.yaml` in the SOURCE bucket
  that names the record** *(review fold 2026-07-18, F3)*: a partial
  cluster is invalid and must not resurface (§1's merge lifecycle) —
  the resolution sweep already behaves exactly this way (08 §1), and a
  narrower rehome sweep would strand an invalid merge file behind. A
  worker mid-analysis on the moving record needs no special handling
  *(F9)*: its late-landing analyst proposal is an orphan `lrn-*.yaml`
  in the source bucket, swept by the worker's own next-run orphan
  sweep, and the two writers serialize on `commit_lock`. One
  ledger commit, pinned subject `self-learn: rehome lrn-… →
  projects/<slug>` (or `→ user` / `→ skills/<name>`, once the widened
  grammar above targets one of those — amended 2026-08-28, U-verbs
  §3.2); optional `--note` rides the commit body only
  (rehome is not a resolution — `resolution_note` stays write-once and
  untouched). Refusals, each checked on **status, never mere
  existence** (`find_record_path` also sees `resolved/`) and rendered
  verbatim on the surface (09 §5): unknown id · record not in
  `pending/` with status `pending`/`deferred` (a resolved lesson does
  not move — supersede is the correction machinery) · target not a
  registered project (the refusal names `self-learn host add <path>`
  as the human's repair) · target == the record's current bucket ·
  `lrn-<id>.md` already present in the target bucket, `pending/` OR
  `resolved/` *(F4 — the create-record collision precedent)*, checked
  **before** any target-dir/`meta.yaml` creation: a duplicated id is
  corruption to surface, never to merge into. *(The "source not a
  project bucket" refusal that used to close this list is GONE —
  amended 2026-08-28, U-verbs §3.2, ruling R1: a cross-scope move,
  `user`/`skill:<name>`/project source to any other registered scope,
  is now this verb's own business, not dated future work.)* Sequence
  otherwise standard for a record-writing verb: secret scan of the record file AND the note *(F6 — the file
  scan is a no-op in practice since the bytes don't change, but every
  record-writing verb scans both and uniformity beats the
  micro-optimization)*, `commit_lock` before the first mutation,
  sentinel self-hold + heartbeat, targeted staging, push.
- **`self-learn rescope <id> --to <scope>`** *(added 2026-08-23 — u-rescope,
  the `rehome` sibling for the `user ↔ skill:<name>` pair; 09 §11 Y-25 is the
  surface register entry)*: moves a **pending** (or `deferred`) record
  between the `user` bucket and a `skills/<name>` bucket, rewriting
  `scope:` in the SAME motion. *(Amended 2026-08-28 — U-verbs §3.2,
  ruling R1): `rehome` and `rescope` are no longer scope-partitioned
  siblings — both now delegate to the SAME resolver and the SAME verb
  body (`_move`, `MOVE10`), differing only in the commit-subject
  label. `rehome` is no longer project↔project only, and `rescope` no
  longer refuses `project` on either side nor `skill:<a> → skill:<b>`
  — either verb reaches any registered scope from any registered
  scope, gated on record status alone. The two entry points remain
  distinct call surfaces (argv, CLI help text, the pane's
  proposable-verb list) for human legibility — "rehome" reads as a
  project move, "rescope" as a scope-literal move — but the widened
  grammar means either name now reaches every destination the other
  does.)* `--to` accepts `user` or `skill:<name>`, resolved
  against the skills root and registered projects (13 §4). An unknown or ambiguous name is refused. **Same as `rehome` now**
  *(amended 2026-08-28, see the byte-untouched-apart-from-`scope:`
  amendment above)*: the scope literal lives in frontmatter and
  `bucket_dir_for_scope` maps `scope → bucket`, so a record whose
  `scope:` disagrees with its bucket is exactly the corruption this
  verb exists to repair — `rescope` rewrites `scope` to
  match the destination in the same `git mv`-then-write motion
  `resolve_record` uses (mv first, so a kill leaves a loudly-blocked
  staged rename that `reconcile` refuses to auto-commit, never a
  silently-committable modified file — the mv-first ordering is the
  point). `status`, `sightings`, `evidence`, `deferral` metadata, and the
  body all ride unchanged; a deferred record re-scopes and stays
  deferred. **Proposal siblings are SWEPT, never carried** — the same
  Y-18 decision `rehome` already made, re-affirmed on fresh evidence: a
  scope-only edit does not change `record_sha` (scope is frontmatter,
  not body), so a carried proposal would render an honest-looking stale
  card reasoning from the wrong scope. **The sweep is DISCLOSED** —
  the same behavior `rehome` now has too *(U-verbs `MOVE6`, amended
  2026-08-28: `rehome`'s sweep used to be silent, no longer is)*: when
  the sweep removes at least one file, the
  human-facing output gets one line naming the non-zero swept components
  (`swept 1 proposal — lrn-… will be re-analyzed in skills/<name>`; a
  component at zero is never named, and nothing swept means no line at
  all), and the commit body records every swept path. One ledger commit,
  pinned subject `self-learn: rescope lrn-… → skills/<name>` or `→ user`;
  `--note` rides the commit body only (rescope is not a resolution).
  Refusals, each checked on **status, never mere existence**, and — for
  the source scope — on **the bucket, never the record's `scope:`
  field** (a scope↔bucket disagreement is repaired by this verb, not
  refused on the strength of the field the corruption lives in): unknown
  id · not pending/deferred · `--to` unparseable, an unregistered
  project, or an unknown/ambiguous skill name (no skills root
  registered) · target == source (same bucket) · id already present in
  the target bucket, `pending/` OR `resolved/` (F4). *(Amended
  2026-08-28 — U-verbs §3.2, ruling R1: the three scope-partition
  refusals that used to open this list — source in a `projects/*`
  bucket, `--to == project`, `skill → skill` — are GONE; `rescope`
  reaches project buckets exactly as `rehome` does, via the same
  shared resolver.)* `meta.yaml` stamped **IFF the target is a project
  bucket** *(corrected 2026-08-28, code gate r2, N-r2-1 — the widened
  grammar above means a `rescope --to <project>` now stamps one, same
  rule `rehome` always used — MOVE2; only a `user`/`skill:<name>`
  target carries no `meta.yaml`, since those buckets carry no project
  identity to stamp)*. No telemetry event — `EVENT_KINDS` is a closed set,
  the sibling verb `rehome` emits nothing either, and git is already the
  provenance record. Not agent-proposable in M1 — human-CLI-only, and
  does not join the pane's closed proposable-verb list.
- **Every resolution verb refuses on status, never mere existence —
  generalized 2026-08-27 (FW-51, u-verbguards)**: `route`/`reject`/
  `defer` need the record `pending` or `deferred`; `graduate` and
  `supersede` (BOTH the old and the new side) need `pending`,
  `deferred`, or `routed` — a `supersede` also refuses when the new
  side's `superseded_by` chain would trace back to the old side (a
  cycle), and refuses outright when old and new are the SAME record
  (a direct self-cycle the chain-walk alone cannot see, since a live
  record's own `superseded_by` is `None`). `confirm-held` /
  `confirm-recurrence` / `dismiss-suspect` / `followup-done` need
  `routed` — the criterion for needing this precondition is whether
  the verb's correctness is GATED ON status, never whether the verb
  happens to WRITE `status` itself (code gate r1 correction:
  `followup-done` never mutates `status`, but its own docstring always
  said "Clear a ROUTED record's follow-up" — measured, it cleared a
  stale follow-up on an already-superseded record just the same, since
  nothing enforced that docstring).

  One shared precondition, `ledger_ops.require_status`, resolves the
  record across BOTH `pending/` AND `resolved/` (never "not found"
  merely because the status makes the verb illegal — the lie
  `route`/`reject`/`defer` used to tell for a resolved record) and is
  consulted by `resolve_record` itself, closing the hole at its root
  rather than per-verb. `confirm-held`/`confirm-recurrence`/
  `dismiss-suspect` route through the SAME helper via its `reason`
  kwarg, which overrides only the message TAIL — their pre-existing,
  differently-worded refusals stay byte-identical (pinned verbatim by
  `test_dismiss_suspect.py`); `followup-done` takes the helper's
  generic message, being a new guard with nothing pinned to preserve.
  `rehome`/`rescope` are the one deliberate exception: their predicate
  is the BUCKET (directory) AND status together, not status alone
  (Y-18/u-rescope, above), and their refusal wording is pinned
  verbatim by `test_rehome.py` — left as their own inline checks, not
  routed through `require_status`.

  The refusal fires BEFORE any lock or mutation, is exit **1** (never
  64 — 64 stays reserved for a record that genuinely does not exist;
  `self-learn host commit-drift`'s unrelated 64 "not found" is a
  different, host-family verb, 64-mapped by design, and stays out of
  this pin's scope), and names the record's actual status. FW-51 was
  the measured gap: `reject A` then `graduate A` used to rc 0 and
  silently invert the human's denial into `superseded_by: canon` — 14
  §6a has the dated disposition and the full before/after.
- **`kind` drives routing, not decay.** Gen 1 gave `kind` decay clocks and
  injection priority; those needed the statistical layer. What remains is
  its routing value: anti-pattern → hook candidate · surface-rule → SKILL.md
  rule · reasoning-pattern → SKILL.md/CLAUDE.md prose.
- **Dropped from gen 1, deliberately:** `confidence` (source + sightings
  carry the trust story at this volume), `classification`
  (defect/preference/user-error — triage routing *is* the classification:
  preferences route to CLAUDE.md/user scope, user errors get rejected),
  `surfaced_count`/`recurrence_count`/`reputation`/`applied_count` (v2 gate
  G-1; nothing at n=1 can measure them honestly), `topic` (the quarantine
  key without a quarantine machine; clustering compares full records),
  seven-state status machine (`quarantined`/`contested` go with G-1).

## 3. Storage layout

```
plugins/<p>/skills/<s>/.self-learn/
  pending/lrn-*.md          # awaiting triage (deferred records stay here,
                            #   hidden until their deferred_until passes)
  resolved/lrn-*.md         # routed | rejected | superseded (terminal-ish)
  proposals/lrn-*.yaml      # worker analyses (+ lrn-*.diff previews)
.self-learn/                # repo root: project + user scopes, same shape
```

*(Added 2026-09-13, S-65 — the steward/overseer build, `_LAYOUT` in
`ledger.py:31` widened; "create if missing", never "refuse if missing" on an
older home):*

```
<ledger>/
  cases/<yyyy-mm>/case-<8hex>.md   # decision cases (§3a); one per decision
  user-statements.jsonl            # append-only; the user's own words (§3a)
  user-model.md                    # the model of the user (§3a)
  user-moments.jsonl               # what it was learned from (§3a.14)
  user-foresight.jsonl             # their decisions, guessed before they were learned from
  user-portrait.json               # who they are, in prose, and the order of the principles
  user-talk.jsonl                  # what they asked the model about itself
  user-challenges.jsonl            # cases against something the person settled, won or lost (§3a.16); which principles a conclusion goes with (§3a.19)
  user-discussions/disc-<8hex>.jsonl  # conversations about the model, with their drafts (§3a.15)
  overseer/{<date>-report.md, latest-report.md, coverage.yaml,
    open-questions.yaml, withdrawn.yaml, evaluation-<date>.md,
    journal/<date>-<run>.md}        # the overseer's own
                                    # subtree, owned by the overseer plan
  owned-skills.yaml                # skills self-learn owns (S-107)
  overseer/skills/{<week>.yaml,    # candidates + dispositions (S-107)
    <week>/drafts/<name>/}         # skills kept as drafts (writing off)
```

**Skill lessons in registered projects (2026-12-25).** The first record in a
project skill bucket commits `skills/<name>/meta.yaml` with exactly `path`
(the canonical project directory), `plugin` (one directory name) and
`mode` (`plain` or `git`). The scope stays `skill:<name>`. Only `skill-md`
is available. The compiler derives both filenames from this binding (13 §4).
It grants no permission to edit authored prose or to install helpers.
A bucket with records and no metadata belongs to the original skills root.
Older clients ignore this binding and may route to a same-named root skill.
Upgrade all writers before capture. Keep the resolver when rolling back
while any bound buckets remain.

*(Added 2026-10-30, S-107.)* **Skills self-learn owns.** One
registry file at the top of the ledger, `owned-skills.yaml`, committed under
the ledger's commit lock by `skill_registry.with_update` and by nothing else.
A missing file reads as an empty registry; an unknown key or an unknown
`status` is refused by name.

```yaml
version: 1
skills:
  <name>:
    status: live            # live | retired
    plugin: plugins/<name>  # relative to the skills root
    created: {at: <iso>, case: case-xxxxxxxx|null, by: overseer|human|agent}
    last_write: {at: <iso>, case: case-xxxxxxxx|null, by: overseer|human|agent,
                 authored_sha256: <hex>, reference_pack: anthropic-2026-11-15}
    retired: {at: <iso>, case: case-xxxxxxxx|null, by: overseer|human|agent}  # only when retired
    renamed_from: [<old name>, ...]                                 # optional
    renamed: {at: <iso>, case: case-xxxxxxxx|null, by: overseer|human|agent, from: <old name>}
                            # the latest rename (2026-12-24)
    retire_requested: {at: <iso>, by: human|agent, grant: stmt-xxxxxxxx}  # optional, live rows only
vetoed:
  - {name: <name>, at: <iso>, by: human|agent, grant: stmt-xxxxxxxx}  # S-110
  - {name: <name>, at: <iso>, statement: stmt-xxxxxxxx}              # written before it
```

*(Added 2026-12-24.)* A rename writes `renamed` (when, by whom, answering which
case, from which name; `from` is one of `renamed_from`), and later updates of that
skill keep it. A skill written after a retirement under the same name does not
inherit it. The inbox shows a rename from that stamp, as one event, and offers to
undo it only while the skill is live. A row renamed before then has none: its
rename is shown only while the newest skills-root write of the skill is the rename
itself.

**Rollback note for `renamed` (2026-12-24).** A registry parser from before this key
rejects the unknown row key, and with it the WHOLE file: every owned and registered
skill, their routes and their inbox events are refused after the first rename that
wrote a stamp. Before running such code, a reviewed ledger migration must remove
`renamed` from every row of `skills`, keep all rows and every other field
(`renamed_from` included), and be committed while the newer parser still runs; or
keep the newer parser when reverting the rest. Code from before S-159 also needs the
`reference_pack` step below: each removal alone leaves the file unreadable to it.
The registry then no longer holds the rename's own date, actor and case; after a
later edit `last_write` does not say them either, and `renamed_from` has names only.

**S-159: authoring reference provenance.** Every successful full write and newly
owned route scaffold records `reference_pack` in `last_write` and the nested
`metadata.self-learn` stamp. The authored stamp is `{authored_by, case, created,
reference_pack}`; the registered stamp is `{registered_by, registered,
reference_pack}`. The version is the reference checked at this write, not at original
creation. Older rows/stamps without it remain readable and list as `unrecorded`;
there is no bulk migration. A rename retains the prior reference version because it
changes only the name, not the authored instructions. Registry parsing accepts only a nonempty version string
when present. A write under a new pack updates the row even when the authored hash
is unchanged. Both human and overseer paths use the same writer.

**S-159 rollback note (2026-11-15, review F6).** The pre-S-159 registry parser
rejects unknown last_write keys. Recording the requested version in that row
therefore makes a code-only rollback incompatible after the first write.
Before running pre-S-159 code, a reviewed ledger migration must remove only
last_write.reference_pack from owned and registered rows, retaining all other
fields and all rows; commit that migration while the S-159 parser still runs.
Alternatively retain S-159's parser when reverting the authoring feature.
Do not try a code-only rollback against the newer ledger. Older code tolerates
the added nested stamp field, which need not be removed. This is an explicit
rollback procedure, not permission for a builder to edit the live ledger.

The bundled `skill_reference/sources.yaml` contains version, date_read,
normalization identifier and source rows `{id, url, title, date_read, sha256}`.
The hash is SHA-256 of UTF-8 NFC text with whitespace collapsed, fetched from
Markdown URLs without models. Fetch observations live only in the per-ledger XDG
cache's `skill-reference-status.json`, with the pack version, checked_at and checks
`{url, state: unchanged|changed|unreachable, sha256? , error?}`. They are disposable
observations, not ledger truth. Offline status ignores observations for a different
pack; no recorded fetch means unknown freshness. The overseer's manifest retains
`skills.reference_lines` (version, age, recorded source changes/failures and guidance)
so a resumed report describes the pack used in that run.

**S-157: registration is editorial permission, not ownership.** The same file accepts
an optional top-level `registrations` mapping. Live registration and ownership cannot
coexist; a withdrawn row may remain beside a later owned row, which takes precedence:

```yaml
registrations:
  <name>:
    status: live                   # live | withdrawn
    plugin: plugins/<name>
    registered:
      at: <iso>
      by: human|agent
      note: <required reason>
      path: <absolute real skill directory>
      original: <absolute original directory>
      backup: <cache backup path or null>
      checks: [readable-frontmatter, matching-name, no-installer-signals,
               no-upstream-marker, repository-location, no-linked-files]
      authored_sha256: <baseline hash>
    last_write: {at: <iso>, case: case-xxxxxxxx|null, by: overseer|human|agent,
                 authored_sha256: <hex>, reference_pack: anthropic-2026-11-15}  # present after first full write
    withdrawn: {at: <iso>, by: human|agent, note: <reason>}  # withdrawn only
```

`Registry.is_owned` and `live` still inspect only authored skills. `may_edit` accepts
live owned or registered skills; `editable` excludes vetoed registrations. Withdrawal keeps the
registration history, files, links and backup. Registering again refreshes permission
and the baseline; repeat registration while live repairs missing links without a new ledger row. History of earlier
registrations and withdrawals is retained in ledger commits. The writer stamps
`metadata.self-learn: {registered_by, registered, reference_pack}` for registered skills, never
`authored_by`, and never changes their name. The registration hash protects the first
write; `last_write` protects subsequent writes. Restore, rename and retire require
ownership. Stage rows label permission as registered, omitting long hashes from model
inputs; expected hashes stay in the runner. Matching secret-scan text in a stored row
is stubbed before staging or manifest construction. Missing registered files are not
restored. Updates retain the existing name even when it contains a reserved word.
Registered drafts must preserve existing non-allowlisted frontmatter keys unchanged;
adding a refused/unknown key, changing or removing a carried key refuses the draft.
Registration refuses invalid frontmatter and non-mapping metadata by rule name.
An editable description can be supplied or corrected on the first rewrite; adoption
uses a generic package label in the meantime without changing the user's SKILL.md.

`skill-requests.yaml` is a sibling ledger file, version 1, with `requests: [...]`.
Each row is `{id: sr-<12 hex>, kind: build|change, name, lessons: [<ids>], note,
by: human|agent, at: <iso>, state: open|closed}`. Closed rows additionally carry
`answer: built|changed|declined|withdrawn`, `reason`, `decided_at`, and either the
deciding `run` id or `withdrawn_by`. Successful writes also record `actual_name`.
Duplicate open requests (kind, name, lesson set) append `{note, by, at}` to `followups`
in the existing row. `skill request withdraw <id> --note` closes an open request.
Request filing and closure use the ledger commit lock and intents. Build requests
require distinct existing lessons and writer-valid names, and refuse live registered
names with advice to request a change. Change requests require `may_edit`. All notes
are secret-scanned before any mutation, with rule-only refusals. These verbs
and register/unregister are agent-available without a standing grant. Direct skill
write/rename/retire/veto retain their existing authority rules.

Every phase B stage includes all open requests in `skill-requests.yaml`. Its output
`skill-request-decisions.yaml` is `{decisions: [{id, answer, reason, case?}]}`; every
staged id must occur exactly once, with built for build, changed for change, or
declined. A successful answer names the case filename performing the write. The
manifest retains only validated, scan-clean answers. Each malformed, unknown, missing
or wrong-kind answer is dropped independently and reported under “Refused / could
not do”; its request stays open while other work lands. Reasons are stripped and
whitespace folded, with empty/non-text reasons refused. Unreadable requests stage as
an empty list with a report note. Withdrawn change targets stage `target: withdrawn`.
Finalization matches the case with or without `.yaml` against an applied writer
receipt. Change answers match the target name; a build may create or update another
name if every requested lesson routes there, recording the actual name. A completed
run closes declines; halted runs, drafts and refused writes retain open requests.
The report lists every answer, or says open and why no successful answer landed.

`skill-md` and `new-skill` routes resolving to the same skill compile the union of
its lessons. A `new-skill` write to an existing managed section advances that same
compile record, so a later `skill-md` route does not misclassify it as a hand edit.
The new-scaffold exclusion applies only before that scaffold exists. Owned renames
carry these compile-record entries through their existing intent-protected carry
step, adding its ledger commit even when the old skill has no lesson bucket.

A skill is owned when it has a `live` row; a retired row keeps its history
and owns nothing. `by` is `overseer` only when the overseer's runner calls
the writer itself (a Python call, not the CLI), `human` for every write,
retirement or rename made through the CLI in a person's own terminal, and
`agent` for one made from an agent's shell under the user's standing grant
(`03-decisions.md` S-107 part 2, as amended by S-109).
*(Amended S-110.)* `--case` is optional on the CLI's `write`,
`retire`, `rename` and `veto`: a step that answers no case records `case:
null`, which the registry accepts only with `by: human` or `by: agent`
(`skill_registry.CASELESS_BY_VALUES`), and the skill's frontmatter stamp then
reads `case: null`. The runner always names its case. A person's (or an
agent's) route that scaffolds a skill under a name no row, veto or skill
folder uses makes the skill owned the same way: its seed `SKILL.md` is
stamped (`authored_by: human|agent`, `case: null`) and, once the host write
stood, the route adds a `live` row whose `created` and `last_write` say
`case: null` and whose `authored_sha256` is the scaffold's (`verbs.
_own_routed_scaffold`, one ledger commit `skill owned <name> (scaffolded by a
route)`; a failure is a warning, and `--selftest` then names the stamped
`SKILL.md` with no row). A route by a job, into an existing skill, or under a
vetoed or retired name adds nothing. `retire_requested` is a request to
retire a live skill lessons still route into (`skill retire` of such a skill,
`skill_requests.request_retire`): the next overseer run that writes skills
moves the lessons out and retires it, and the key goes with the retirement.
A veto entry written from S-110 on carries who made it (`by`)
and, from an agent's shell, the grant's statement (`grant`, only with `by:
agent`); an older entry's `statement` is read as before. Every registry write
goes through `skill_registry.with_update` with a named callback. `authored_sha256` is the sha256 of the skill's authored
files as the last `skill write` left them, frontmatter stamp included:
`SKILL.md` with its managed section, its pointer block and trailing white
space taken out, and every `references/*.md` in full except the compilers'
shelf `references/LEARNINGS.md` (`skill_registry.authored_sha256`; a lesson
routed with an explicit `--dest` into another reference file adds an entry
that counts as authored text, and `skill write` refuses a write that would
change or remove the file holding it); `skill write --expect` compares
against the files as they are now.
A name in `vetoed` is refused by every later `skill write` and `skill rename`,
for ever (`skill_scaffold.check_skill`'s `vetoed_names`). The skill's own
files live in the skills root, not in the ledger: `plugins/<name>/` with
`.claude-plugin/plugin.json` and `skills/<name>/SKILL.md` (plus optional
`references/*.md`), one `marketplace.json` entry, and the link
`~/.claude/skills/<name>` → `plugins/<name>/skills/<name>`. The writer stamps
the frontmatter's `metadata.self-learn` with `authored_by`, `case` and
`created`; a draft that already carries that key is refused, as today
(`skill_scaffold.SKILL_RUNNER_METADATA_KEY`). The stamp is a signal for a
reader; the registry row is the authority.

**The overseer's skill files.** `overseer/skills/<week>.yaml` holds the
week's phase-S candidates and phase B's disposition of each candidate and
each `skill-proposal` case (`build`, `add-to-existing`, `defer` with what
would change it, `decline` with a reason). Each disposition names its
source, `candidate` or `skill-proposal` with the case id. Phase S's
`history.yaml` is built from earlier weeks' files with every
`skill-proposal` entry left out, so phase S never sees the steward's
proposals, not even a week late. Dropped candidates never enter the week file.
Phase S also gets `refused_candidates` in its history, with each earlier run's id,
date and candidate drop reasons from the committed runner notes. The same blinding
applies to those reasons. The search checks them before trying a candidate again.
It gets the same `unreadable_runs` and latest-review availability as phase B.
`overseer/skills/<week>/drafts/<name>/` holds a skill
checked by `skill write --check` but not deployed, because
`overseer.skill_writing` was `off` (or read as off: an unknown value or an
unreadable `config.yaml`). A pair is kept as a draft only after the same
batch preview and refusal checks a writing run makes, so a pair a writing
run would drop is dropped, not drafted (`03-decisions.md` S-107 part 6).
*(Amended 2026-10-31.)* There is no `writing-trial.yaml` any more:
the one-week drafts-only trial of `auto` is gone and nothing writes or reads
that file. A ledger that holds one from an earlier run keeps it as history;
a run record's `skills.trial_ready` / `skills.trial_why` from such a run are
ignored.

**The overseer's workspace for skills.** Phase S's stage holds `catalogue/`,
`neighbourhoods.md`, `skills-index.yaml`, `history.yaml`, `briefs/` and
`answers.yaml`, and never `full/` or `parked/`; it writes
`skill-candidates.yaml`. For a rule file the catalogue gives the paths the compiler would emit
for the whole file. Patterns from all its live lessons combine. A lesson without paths makes the
file load every session in scope. Phase B's stage adds `owned-skills/<name>/` for owned and registered skills (the
skill's files as they are now, its registry row,
`changed-since-last-write.diff` and the ids of the lessons routed into it),
`vetoes.yaml` (the vetoed names, and the open requests, read from the
registry alone: each live skill whose name is vetoed, to be renamed, and each
live row's `retire_requested`, staged in every run until the skill is renamed
or retired; *amended S-110*, before which a retirement request
was an `overseer respond --retire-skill` statement) and
`skill-proposals.yaml`. *(S-110.)* Each owned skill's
`lessons.yaml` lists the lessons routed into it and, under
`in_reference_files`, each lesson held in one of its authored reference files
(`{id: references/<file>.md}`), which a rewrite may not change or remove. An
owned skill whose folder is gone from the skills root is staged with
`last-write/` (its files as self-learn last wrote them, read from the skills
root's history, following renames) and the commit that removed the folder;
phase B brings it back (a pair whose `skills/<name>/` is written from
`last-write/`, deployed only into an empty place) or retires it. Before phase
B is staged, a writing run makes again every missing or wrong
`~/.claude/skills/<name>` link of an owned skill whose folder exists, and the
report names each repair; it writes
`skills/<name>/` (one folder per skill to build or rewrite: `SKILL.md`,
optional `references/*.md`) and `skill-dispositions.yaml`.

*(Added 2026-12-07, health check A5.)* A deployed owned or registered skill's
staged `row.yaml` carries `over_soft_limits` when its deployed `SKILL.md` is over a
soft limit (`description-long-words`, `body-long-lines`), every run until a write
brings it under; the template text and `closed-sets.yaml` name the description's soft
word limit (`skill_template.description_soft_max_words`). *(Added 2026-12-08, S-251.)*
The template text also says what a description is for and how it stays one task's
description: it is the only text a session reads when deciding to load the skill, so
its first sentence names the everyday task in plain words and "Use when" names two to
four broad moments; it is not an index of the skill's lessons, a lesson added to a
skill widens an existing moment or leaves the description alone and never appends a
clause, and a lesson no moment can cover is placed elsewhere. *(Added 2026-12-07, health
check A4.)* The machine's skill catalogue (`overseer/catalogue.py`, the source of
the "skills on this machine" notes) skips an enabled plugin whose key ends in
`@builtin`: such a plugin ships inside Claude Code and has no folder, and it was
reported as "its folder could not be found" once per skill checked, every week since
11-16. An enabled plugin of any other marketplace that cannot be found is still named.

Phase S runs by phase A's rules unless named here. Before it the runner
writes `formats/` holding only the phase-S files and their closed sets (the
candidates format), so phase S stays blind to decision vocabulary and to
`skill-proposal`. Its time limit is
`max(overseer.timeout_secs, 30 s × the lessons in its catalogue)`. It writes
in the run's `journal.md` like the other phases. A validated phase S is kept
in the cache (`overseer/phase-s/<week>/`, keyed by a hash of every file of its
stage except `formats/` and `journal.md`) and reused by the week's next
attempt only when that hash is unchanged, so a changed catalogue, neighbour
list or answer is never met with an earlier attempt's candidates; a reused
phase S's journal entries are appended as a kept phase A's are, and the kept
copy is dropped once a run record is published. A phase S that failed, timed
out or did not validate is not kept, and phase B runs without candidates.

*(Added 2026-09-24.)* **Questions.** Phase B's staged `questions.yaml` and
the committed index `overseer/open-questions.yaml` share one shape, in the
model's order and with no count limit:

```yaml
questions:
  - id: um-1a2b@r3          # kind reading: a current user-model proposition
    kind: reading
    cases: [case-…]
  - id: q-user-scope-shelf  # kind ask: q-<kebab slug>, unique in the file
    kind: ask
    text: "Do you want …?"  # one question, plain words
    why: "…"                # what the answer changes
    cases: [case-…]         # an ask needs at least one
    register:               # optional, an ask only (S-103)
      path: /abs/path       # the repository a plain yes registers as a canon host
      mode: plain           # git | plain
      kind: project         # project (default) | skills-root
      action: add           # add (default) | set-mode (S-109: a yes
                            #   switches that registered host to `mode`)
```

*(Amended S-117, 2026-10-31: the shape above is the one an
index written before this amendment may still hold. Since it, `ask` is the
only kind the runner indexes; see "Asks carry a default" below.)*
An index row written before this date is `{id, cases}` and reads as
`kind: reading`. The runner validates each entry on its own — a reading's id
must name an entry at that revision in the user model the run was given, an
ask's `text` and `why` are non-empty and secret-scanned, ids are unique, and
cited cases exist — and DROPS an entry that fails, naming it in the report's
"Refused / could not do" section; nothing about questions refuses a run. A
reply to an ask is a statement with `answers.kind: question` and `answers.ref`
the ask's id; phase B receives every such answer, newest first, as the staged
`answers.yaml`. *(2026-12-24)* A value of an answer (its scope's included) the
secret scan matches, as stored or as YAML writes it, is withheld there and the rest
of its row is staged unchanged, so a stored answer never refuses a run.

*(Added 2026-10-31, S-103.)* **A question that registers a host.** An
ask may carry `register: {path, mode, kind?}`: a plain yes to it registers that
repository (13 §4 item 5). The runner drops the entry (naming it in "Refused /
could not do") unless `path` is one absolute path, `mode` is `git` or `plain`,
`kind` is `project` or `skills-root`, and the ask's `text` names the path
as a whole path and the mode as a phrase ("in git mode", "a plain skills root";
"in plain words" or "in git history" is not one), and names no other mode,
because the user sees the text and a yes means exactly
that registration. A reading never carries `register`. The index keeps the
field as `{kind, path, mode}`; `overseer open` prints "a plain yes registers:
…" under the ask, and the one-line text recorded on each cited case's
presentation carries the same words. *(S-109.)* `action:
set-mode` (kept in the index only when given) makes the yes switch a host
already registered as `kind` to `mode` (`host set-mode`); `overseer open`
prints "a plain yes does: switch … to … mode". From an agent's shell the yes
is proved only when the assistant's own visible message between the person's
previous typed row and the yes names the ask's id, the path and the mode, and
no other open ask with a `register` (13 §4 item 5); the registration commit
carries `Answers: <id>` in its body and `By: agent` / `Proof: <transcript
line>` as its trailer.

*(Added 2026-10-31, S-117.)* **Asks carry a default; the
overseer never waits on the user.** Decision 4 of the 2026-10-31b round (the
orchestrator's, under the user's 15:13 words "unless sudo is involved, you
should never have to tell me, 'X is waiting on you'"):

```yaml
questions:
  - id: q-user-scope-shelf  # the only kind
    kind: ask
    text: "Do you want …?"
    why: "…"
    cases: [case-…]
    default: "I left the lesson where it is."  # what the overseer did this run
  - id: q-restart-daemon
    kind: ask
    text: "…"
    why: "…"
    cases: [case-…]
    system: true            # would change the user's system outside self-learn: no default of its own
```

- A `kind: reading` entry, or a legacy `{id, cases}` entry whose id is a
  user-model proposition, is DROPPED and named in "Refused / could not do"
  ("a reading is not asked: show it under User model and act on it; the user
  corrects one when they choose to"). Readings remain evidence, shown in the
  report's User model section; the runner adds one line there saying how to
  correct one (`statement add … --answers-kind proposition --answers-ref
  <um-id>@r<revision>`; *amended S-122:* the line names the
  inbox first, and the command it shows records with `--recorded-by agent`,
  for a session relaying the person's words, never `human`), and phase B's
  `answers.yaml` now carries such
  corrections beside the answers to asks, each row with its `kind`
  (`question` or `proposition`; a proposition answer whose `ref` is not a
  reading's id is left out). *(Fix round 1.)* A correction is offered once:
  only one recorded after coverage's `last_run_at` (the last completed run,
  stamped before it staged phase B's inputs) comes in, so a reply to a
  reading already in front of a phase B, or applied by the old `overseer
  respond` on a reading, is not offered again as a live correction. A stamp
  that does not parse is kept. Answers to asks are unchanged. *(Fix round
  2.)* The stamp is the one the run FOUND in coverage before writing its
  own: a real run writes this run's coverage (its own `last_run_at`) before
  it stages phase B, so the runner never re-reads `coverage.yaml` for this
  cut-off; phase S and phase B use the same value. No completed run yet
  offers every correction. A manual run leaves `last_run_at` where it was,
  so a correction a manual run's phase B saw is offered again by the next
  counted run (twice, never lost).
- Every ask needs `default`: one sentence, secret-scanned, on what the
  overseer did this run in the user's stead; an ask without one is dropped.
  The overseer decides the lessons the ask is about by that default in the
  same run and never defers a lesson to wait for the answer.
- An ask with `system: true` (its answer would change the user's system
  outside self-learn's own surfaces) or with `register` writes NO default:
  one it writes is dropped, and the runner indexes the fixed change-nothing
  sentence (`conversation.SYSTEM_DEFAULT`, "Nothing on your system was
  changed; answer if you want it done.", or `REGISTER_DEFAULT`, "Nothing was
  registered or switched; a plain yes does it.", one sentence for both a
  register ask's `action: add` and its `action: set-mode`). The runner cannot tell a system ask
  the model failed to flag; the prompt says which asks are.
- The index row keeps `default` (and `system: true` when set). At publish,
  for each ask, the runner observes on each cited case -- or on the case its
  line of successors ends at, this run's own successor included -- a
  `statement` by the overseer: `ask defaulted <q-id>; default applied:
  <default>` with `ref: overseer-run:<run>`, under an observation id derived
  from the run, the ask and the case (a resume records nothing twice). The
  steward brings a case whose outcome is `defer` back on it, as on an answer
  (S-96), with a card line quoting the default. *(Fix round 1.)* Defaults are
  recorded only on the attempt that will publish the asks: an attempt held
  for a retried refusal (A14: only a completed run publishes
  `open-questions.yaml`) records none and reports none, so no lesson is
  released on a default the user was never shown; the resume that completes
  records them. "Will publish" is the runner's knowledge when it records:
  an exception in the finalization after that (writing the report or the
  run's truth) leaves the attempt partial, unpublished, with its defaults
  already recorded and their lessons already released to the steward. The
  resume that completes publishes them; only a week that then closes at the
  attempt cap leaves a default applied that the report never showed. This is
  accepted as narrow (it needs a finalization exception and the cap); the
  `ask defaulted` observation on the case still records it. A cited case whose line of successors still ends at a case
  parked for the overseer after this run's apply (`cases.awaiting_overseer`:
  no successor of this run decided it, or its successor was refused) is NOT
  observed: the default decided none of its lessons and the hold keeps them.
- The report's "Decided in the user's stead" lists each default applied and,
  after them, the `system` and `register` asks where nothing was changed
  (`<q-id> would change your system: <default>`, `<q-id> would register a
  host: <default>`). *(Fix round 1.)* An ask whose default did not reach a
  cited parked case gets no "applied" line; "Refused / could not do" says
  `<q-id>: default not applied to case-… — still parked for the overseer;
  its lessons stay held until a successor decides it`, naming any case it
  did reach. The phase B prompt says a parked case an ask cites is decided
  by the default only through a successor staged that run.
- `overseer open` shows an ask's default under its `why`; the recorded
  presentation line carries it. `overseer_open_questions` and the
  session-start count leave out an ask with a default: it is decided, not
  waiting. An ask without one (an index written before) still counts.
  *(Amended S-120.)* The session-start line therefore reads "the
  overseer has N older question(s) still waiting for you": the count is the
  legacy asks only, no longer "interpretation questions".
- An answer to an ask with a default is observed, not on the cited cases, but
  on the case each one's line of successors ends at, as `user answered <q-id>
  after its default was applied (ref: stmt-…)`. The steward brings that case
  back WHATEVER it decided, with the user's words in the card, so an answer
  can overturn what the default decided. An answer to an ask without a
  default keeps S-96's form and rule. Once a later run rewrites the index,
  last week's asks can no longer be answered with `overseer respond`; a
  `statement add --answers-kind question --answers-ref <q-id>` still reaches
  phase B through `answers.yaml`.

*(Added 2026-10-31, S-122.)* **Asks say who they need;
a needs-you ask stays open until answered or withdrawn.** The attention round
(`misc/build-2026-10-31c/attention-design-r2.md` r2.1 §1.3, §3.8, §4.4, §4.5),
under the user's answers of 2026-10-31 20:45 (answer 2, the closed needs-you
list; answer 3, a system-change idea is raised and nothing is changed
meanwhile; answer 4, "until i answer or it stops mattering, indefinitely. it
become part of the overseer's weekly 'is this shit still relevant' checks.";
answer 6, a conflict: the newer statement wins meanwhile; answer 7, a
feedback click on an overseer ask is evidence only) and the orchestrator's C2:

```yaml
questions:
  - id: q-example-daemon-binding
    kind: ask
    cases: [case-0123abcd]
    text: "Bind the example daemon to the session bus so it survives a bus restart?"
    why: "It changes how your desktop starts a service, outside self-learn."
    needs: user                 # user | stead (absent: inferred, below)
    because: system-change      # needs: user only; one of the closed list
    default: "Nothing on your system was changed; answer if you want it done."  # the runner's
    asked_at: "2026-09-28T04:15:00Z"   # the runner's; kept across carry-forward and reopen
    reopened_at: null           # the runner's: when "Ask me anyway" put it back
    options:                    # 2-4; ids opt-<slug>, unique
      - {id: opt-yes, label: "Yes, add the binding", effect: approve}
      - {id: opt-yes-conditions, label: "Yes, with conditions", effect: approve, note: required}
      - {id: opt-no, label: "No, keep the manual note", effect: decline}
    recommend: {option: opt-yes, reasoning: "…"}
    plan:                       # required for system-change and money
      summary: "Add a systemd drop-in binding the example daemon to dbus-broker."
      cwd: null                 # one absolute path, or null
      checks: [{say: "…", command: "systemctl --user show …"}]   # read-only; >= 1 for system-change
      steps: [{say: "…", command: null, sudo: false}]
      files: [{path: "~/.config/systemd/user/…", content: "…"}]
      sudo: false               # derived from the steps, never the model's
    look_at: ["/home/<user>/.config/systemd/user"]
    statements: []              # conflict: exactly two distinct existing stmt ids
    system: true                # legacy, still written for old readers
```

- **Who an ask needs.** `needs: user` with `because` one of `system-change`,
  `foreign-history`, `conflict`, `money`, `sudo` (`credentials` and `broken`
  are code's kinds, never the overseer's). Such an ask writes no default: the
  runner indexes the meanwhile sentence for its key
  (`conversation.NEEDS_USER_DEFAULTS`: the change-nothing sentences, and for
  a conflict "The newer statement holds until you say otherwise."), and
  `asked_at`, the time the run validated it. `needs: stead` is S-117's ask:
  the model's default, acted on in the same run. A `needs: user` ask with no
  valid `because`, or whose plan puts a sudo step after a step without sudo,
  is filed as `needs: stead` with its own default (dropped when it has none)
  and named in "Refused / could not do" (`filed as decided in your stead —
  …`); a stead ask carries no plan, `system` or `register`. A register ask is
  `needs: user, because: foreign-history`. An ask with no `needs` (an index
  written before) reads as needing the user when it has `system: true`
  (`system-change`) or `register` (`foreign-history`), as stead when it has a
  default, and as waiting when it has neither, as before. *(Fix round 2.)* The
  runner reads a new `questions.yaml` the same way: an ask the model wrote
  with `system: true` or `register` and no `needs` is validated as `needs:
  user` with that `because` (and, as in S-117, writes no default of its own;
  *follow-ups 2:* a `because` the model wrote is kept when it is one of the
  closed list, and only a missing or invalid one is inferred, a `register`
  ask's being `foreign-history` always),
  so one without options, a recommendation or, for a system change, a plan is
  dropped and named, never indexed as a needs-you page with nothing to click
  (answer 10). An ask with neither and a default stays S-117's stead ask.
  A question whose `text` names ledger ids (`lrn-`, `case-`, `stmt-`, `um-`)
  is kept and named, on the `needs` path and S-117's stead path alike: its
  ids belong in `cases` and `statements`, which the inbox shows beside it.
  *(Follow-ups 2.)* The note reads "question <id> (kept, and asked as
  written): …" and is published under "Questions for you", after the
  model's own lines (the manifest's `question_notes`), never under
  "Refused / could not do", since nothing was refused; and only for an
  ask the index really carries: none on a run that did not complete, and
  none for an ask dropped at publish.
- **Options, recommendation, plan.** `options` are 2-4 `{id, label, effect:
  approve|decline|other|register, confirm?, note?: required}`, ids unique; a
  `register` effect only on an ask with `register`; `recommend.option` names
  one of them, with its reasoning. *(Fix round 1.)* Every `needs: user` ask
  carries both `options` and `recommend` (answer 10: every needs-you page
  offers a one-click answer and a recommendation with its reasoning); one
  without them is dropped and named, and a register ask offers at least one
  `register` and one `decline` option. A stead ask may carry them. `system-change` and `money` need a `plan`; an ask with a plan
  offers at least one `approve` and one `decline`; a `system-change` plan has
  at least one check. Every `sudo: true` step comes before every other step.
  `plan.sudo` is derived; a model-written `sudo` key is ignored. A conflict
  ask names exactly two distinct existing statement ids. `look_at` paths go
  through the packet's deny list (`attention_packet.filter_look_at`); a
  refused path is named, the ask kept. Every text of these keys is
  secret-scanned; a hit drops the ask.
- **What answers an ask** (`conversation._answered_ids`). An answer counts
  from the ask's `reopened_at`, else its `asked_at` (else the index file's
  last write). An ask without
  a plan is answered by a statement whose `answers.ref` is its id (a conflict
  ask also by an `instruction` on `conflict:<a>+<b>`) or by a choice
  (`attention/choices.jsonl`) about it. An ask with a plan is answered only by
  a choice naming one of its options; words alone are recorded and leave it
  open, and approved work that failed (`attention/outcomes.jsonl`) puts it
  back. `waits_on_the_user` reads `needs`, not `default`.
- **Carry-forward.** A complete run's index is its own asks, then every
  `needs: user` ask of the previous index it did not ask again and that is
  still open: unanswered (no age limit: nothing closes an ask for its age), or
  with a plan whose approval stands (approved, awaiting the user's sudo
  steps, or done within 30 days, because the inbox derives the approved and
  done items from the indexed ask). It keeps its first `asked_at`; a
  re-emitted id of a still-open ask takes the model's new words and keeps
  `asked_at` (and `reopened_at`). The finalize reads the previous index inside
  its own `ledger_write` span, so an answer or a reopen made while the run was
  in progress is never lost.
- **An answered id is never asked again** *(fix round 1)*. A new ask whose id
  names an indexed ask whose plan the user approved (approved, awaiting their
  sudo steps, or done) is dropped and named, and the earlier row is kept
  exactly as it was: the approval was for that plan, and re-asking under the
  same id would carry the user's click over to a plan written after it. The
  overseer keeps or withdraws an approved item and asks a new plan under a new
  id. So is a new ask whose id a choice row names (`subject` or
  `answers.ref`) when that ask is not still open: the user answered it by a
  click. Words never block a re-ask (both the runner and the inbox floor
  statements). The check runs when the run validates `questions.yaml` and
  again in the finalize, under the lock (`dropped at publish -- …`), and an
  ask dropped at publish gets no "needs you" line in the report. *(Fix round
  2.)* Nor is a plan ask re-asked that the user approved at any time before,
  even when its own floor no longer counts that click (a reopened approval:
  the inbox's walk has no floor and would show the old click behind the new
  plan). `open-asks.yaml` marks such an open ask `fixed: <why>`; the
  overseer keeps or withdraws it and asks a new plan under a new id.
- **Relevance re-judgement and withdrawal.** Phase B's stage holds
  `open-asks.yaml`: `asks` lists each carried ask (`kind: ask`, with its
  weeks open, its cases and the case each one's line of successors ends at
  now, the user's replies -- words as `said`, choices as `chose` -- and
  feedback clicks) and each approval of one older than 7 days and not done
  (`kind: approved`, with its inbox item id, plan summary and checks); and
  `withdrawn` lists what was withdrawn. `answers.yaml` gains `choices`
  (labelled `chose`, never `said`) and `feedback`. `questions.yaml` may carry a
  top-level `withdraw: [{id, why}]` naming such an ask, or an approval by its
  question or item id; any other id, and one asked again in the same run, is
  dropped and named. The finalize takes each withdrawn ask out of the index
  and appends `{id, text, because, cases, asked_at, withdrawn_at, run, why,
  row}` to `overseer/withdrawn.yaml` (`row`: the whole index row, so a reopen
  puts back what was asked); the report lists it under "Decided in the user's
  stead" as `<q-id> withdrawn: I stopped asking because <why>`. *(Fix round
  1.)* The report is rendered inside the finalize's lock from the withdrawals
  it applied: a named ask answered while the run was in progress, or one
  `withdrawn.yaml` could not take (an unreadable file is never blanked; the
  ask stays open), is named under "Refused / could not do" instead.
- **Never asked again in other words.** A new ask whose id was withdrawn, or
  a new `needs: user` ask with the same `because` and the same set of cases as
  an ask withdrawn within 90 days, is dropped and named. `overseer.
  conversation.reopen(home, q_id)` is the one writer that puts a withdrawn
  ask back: under `ledger_write` it moves the row from `withdrawn.yaml` to
  the index as `needs: user` with its first `asked_at` and `reopened_at`
  stamped now, and commits both. *(Fix round 1.)* An answer, a choice or an
  outcome counts only from `reopened_at`, so a withdrawn approval comes back
  as a question: the approve click made before the withdrawal no longer
  stands, and a new approve click is a new approval. (The inbox's own
  approval walk, `attention._approval_track`, has no floor yet; until it
  takes `reopened_at`/`asked_at` as one, the inbox can still show the old
  approval for a reopened ask.)
- "Decided in the user's stead" lists a `needs: user` ask as `<q-id> needs
  you (<because>): <meanwhile>` (a system or register ask keeps S-117's
  line).

*(Added 2026-10-30, S-101.)* **Lesson records and the preview.**
Phase B's stage also holds `lessons/<id>.md`, every lesson record in the ledger
as it stands (status, routing, history, `## Trigger`, `## Instruction`), so a
lesson the overseer names can be read; a record the secret scan matches is a stub
naming the rule. Phase A's stage has none. A sheet item of a resolution pair whose
preview says `would-refuse` (a retried kind, `git` or `target-busy`, excepted) is
not applied: the runner takes it off the staged sheet and names it, with the
preview's reason, in "Refused / could not do"; a sheet whose every item is refused
is left whole and refused at apply. A `kind: maintenance` pair with such a line is
not recorded.

*(Added 2026-12-07, S-249.)* **Skills no session loads, and the skills loaded where
always-loaded lines fire.** Two more rows in `catalogue_health`, built by code from the
report's `skill_loads` block and the tracked `skill-load` and `fire` events (11 §4.3),
never a model. **`skill-not-loaded`**: `value` is `[{skill, placed, owner, last_loaded}]`,
one entry per skill file with lessons compiled from any bucket and no observed
loads in `window_days`
(30, or the days observed when observation began later; `observation_start` says when).
`owner` is `self-learn` (a live `owned-skills.yaml` row), `registered`, or null. Before any
observation the row is `state: not-observed` and lists nothing. *(Added 2026-12-08, S-252.)*
Each entry also carries `text_last_written` (the skill's `last_write.at` in
`owned-skills.yaml`; null for a skill self-learn does not own), `days_since_text_written`,
`sessions_since_text_written` and `settling`, true while that write is younger than the
window: the overseer leaves a settling skill's description alone and reports the day its
window ends, and treats a skill whose rewritten text had a full window and still reached no
session as one a further rewrite will not fix. **`fired-lines-skill-loads`**:
for each always-loaded line with a qualifying `fire` (11 §4.3) in the last 30 days (a replaced lesson's fires count
for its successor), `fired_sessions`, `observed_sessions` (those
whose transcript a sweep read or that have a load on file), `not_observed`,
`sessions_with_no_skill_load`, and `skills`: `[{skill, sessions}]` for every skill loaded in at
least one of the observed sessions, most first, at most eight (`more_skills` counts the rest).
A fire and a load meet on the session id: a fire's `origin` is `transcript:<session>#L<n>`, or
`transcript:<session>/subagents/<file>#L<n>` for a subagent's line, and a `skill-load` event
carries the same `<session>` for a load in the session or in any of its subagents.
`unjoinable_fires` counts qualifying fires in the window whose origin names no transcript. The overseer's
phase-B prompt says what both rows mean (`health.SKILL_LOAD_FACTS_DOCTRINE`): for a skill no
session loads, it rewrites the description of a skill self-learn owns or has registered, writes
a notice for the project of a skill it does not own (or names it in the report), and weighs
another surface for the lessons; the join is the evidence its skill dispositions asked for
before moving an always-loaded line into a skill. Neither row moves anything by itself.
*(Amended, S-263.)* A skill no session loaded is no fault by itself. Each `skill-not-loaded`
entry carries `came_up_without_it`, the lessons in the skill whose state is `misplaced`: the trouble
happened, checked, while the agent did not have them (null when that is not known). The overseer
rewrites a description, writes a project notice or weighs another surface only for a skill with
lessons there. A lesson that came up without its skill and went fine, or unclear, is not named.

*(Added, S-263.)* **What the lessons' occasions show.** Five rows in `catalogue_health`
replace `no-fire-always-loaded`, which listed always-loaded lines with no fire in 30 days and so
read silence as a fault. They are built from the states of `rule-use` over every placed lesson.
**`occasions-fine-without-it`**: `[{lesson, came_up, sessions, followed, sentence}]`, the lessons whose
moment came up often with no agent having them and no trouble; the overseer weighs retiring each.
**`occasions-not-needed`**: the ids and `count` of lessons looked for that did not come up.
**`occasions-not-looked-enough`**: `count`, and `value` with how many per `reason`. Neither is ever a
reason to act. **`occasions-coverage`**: the sentence of `occasion_coverage`; `state: not-observed`
when nothing was recorded. **`occasions-acted-on`**: `[{lesson, case, done, because, new_lesson?}]`, the
lessons the steward moved, reworded or retired on an input their occasions raised, in runs completed
since the overseer's last completed run. `done` comes from the lesson's own applied lines, never from
the case's outcome. The row is `state: incomplete` when a run record could not be read, or when a case
fails its freeze check; such cases are listed in `unverified` and their lessons left out. A row that cannot be read says `state: unavailable`. The
phase-B prompt (`health.OCCASION_FACTS_DOCTRINE`) asks for one sentence per lesson moved, reworded,
retired or proposed for retirement because of occasions, and one line on how much was read. The owner
is never asked about an occasion.

**Previous refusals (S-295).** Only phase B gets `previous-refusals.yaml`. It reads the
last completed or closed overseer run by start time, including another run on the same day.
It also reads `earlier`, grouped by run and date, for refusals naming a case still parked
for the overseer or a lesson still pending, deferred or live at the placement it had at the
time of refusal. An intervening review that says nothing about it leaves that warning in
place. An older refusal that names neither a lesson nor a case cannot be tied to open work.
The runner supplies the run id and date. It gets the reasons for dropping pairs, sheet
items, skill candidates or skill dispositions from the committed `runner_notes`.
It joins unsuccessful dispositions to sheet items by number
and includes refused skill steps, registrations and user-model changes. When the case writer
refuses a case at application, its recipe keeps `case_refusals`, including any skill write that
stood. Earlier recipes lack that detail. No report prose or journal passes to the next review.
An empty list means no recorded refusals for that run. A null run means no previous review.
Both readers name damaged records in `unreadable_runs` and keep the readable entries.
To identify a damaged run, read its actor and start time from the original Git record.
If that header was already unreadable, use the order the files entered Git. A damaged
newest review, or a gap that prevents identifying the newest, gives `state: unavailable`.
Phase B then lists the last readable review under `earlier` without calling it the latest.
An unreadable lesson named by an older refusal is listed under `unreadable_lessons`.
The reviewer checks what changed before trying again.

*(Added 2026-10-31, S-105.)* **Phase B's premise-check facts and the hand-step
census.** Phase B's `catalogue_health` list across the health files (`overseer/health.py`
`gather`) gains four rows (the fourth, `stranded-lessons`, is S-115's, §3a.8), all measured by code from the ledger and its git history,
neither calling a model nor writing anything. **`premise-check`** (premise design
D11, `§3a.10.8`): `placed_lessons` and `without_premises` (a lesson whose `premises`
field is absent; `[]`, a decision that nothing is checkable, counts as having
premises); `broken_probes` (a written probe `unavailable` on the last three sweeps in
a row, named by lesson, premise and reason); `failing_placements` (each placement premise
failing with the same value on at least two successive sweeps, including `@budget`, `@canon`
and `@disputed`). Each entry gives `placement` (lesson id plus premise id), `where` (the observed
block path or current route including the project name), `failed_check` (the claim being tested),
the sweep's `reason`, `since` and `last_observed`. Only observations on or after `routed_at`
count. `since` gives the first matching observation, qualified with “at least since” after
a gap in measurement or when the failure dates back to a cache that kept only recent
observations. Sensitive readings are withheld.
The row also includes
`unmeasurable_placements`; `sweep` (`last_finished_at`, which is empty until a sweep has finished, never the
time of an unfinished attempt; `last_attempt_at`; its last status; how many
problems it logged); and `refreshed_this_week` (the `self-learn: premises refresh`
commits of the last seven days, each with the premise ids and their
`<before> -> <after>` lines, the sweep's code-only re-baselines, so a change made with
no model and no case can still be reviewed). With `premises.enabled` false the row is
`state: off` and carries no counts. A part that cannot be read says `state:
unavailable` with a reason, and an empty list beside a sweep that has not run is
labelled by the row's `caution`: an unreadable target is never reported as zero.
**`uncommitted-host-removals`** (hand-maintenance round b, lane CU-6): `items` is `[{project, file, since}]`, one
per not-done `code` notice (S-106, 13 §7.5) whose condition git still answers "holds": a plain-mode project's
tracked file that a lesson retirement left changed and nobody has committed. Asked in the run, so it does not depend on
a session opening in that project. The overseer's report names each under Catalogue health; the agent working in
that project commits the file with the line the notice carries. `unknown` lists, in the same shape, the
notices git could not answer (a timeout, an error); `state: unavailable` with a `reason` means the notices could not
be read. Only both lists empty under `state: ok` means none are waiting; an unreadable target is never reported as zero.
**`hand-steps-this-week`** (hand-maintenance cures, lane C; design M5.3; amended
2026-10-31, S-111): every ledger commit since the last published census that no
job made. *The window* is the ancestry range `<cursor>..HEAD`, where the cursor is the
`head` in `overseer/census.yaml` (`{head, run, at}`, a ledger file); the walk has no date
option, because `git log --since` stops at a commit made on a clock set to the past and
never reaches an in-window commit behind it. With no cursor (a first run), or one that
is not an ancestor of HEAD (lost, or history rewritten), it walks the whole history and
keeps the commits whose author date is within seven days, and the row's `label` says
which case (`since the census of <run> (<sha>)`, `no earlier census; the last 7 days`,
or `the earlier census point is not in this history; the last 7 days`); `since` is the
cursor commit's author date, or the fallback cut; `head` is the HEAD read once before the
walk, the next cursor (one HEAD read serves the premise-refresh walk and this one, so a
commit landing between them is listed by the next run, never skipped by both). A commit is a
job's when it carries a `By:`
trailer naming a job (any stamped actor but `human` and `agent`, read from
`attribution.ACTORS`: `miner|worker|sweep|steward|overseer|serve|policy|maintenance|analyst`,
the `policy` actor from S-112, `maintenance` the daily recompile job (13 §5,
S-119); every ledger
commit carries one since S-102 as extended, so the trailer is read FIRST); `By: human`
or `By: agent` is a hand step whatever its subject, except the never-a-hand-step subjects
below. Only a commit with NO `By:` trailer
(history from before the stamp) falls back to its subject: one beginning
`self-learn: steward manifest|telemetry flush|case |worker |mine |overseer` or
`premises refresh ` is a job's, and any other is a hand step, including a subject no list
anticipated. A subject beginning `capture |statement add|user-model ` records new
knowledge, and one beginning `telemetry flush |case observe |overseer presentation response`
is protocol bookkeeping a shell writes as a side effect of ordinary work (it carries the
shell's actor since S-102, so the trailer cannot tell it from upkeep); neither is ever a
hand step, whatever `By:` they carry. Each step is `{commit, at,
subject, by, note}`: `by` is `human` or `agent` from a `By:` trailer, `none` when the
commit has no trailer (the commit cannot say whether a person or an agent ran it); the
note is the commit body without its trailer paragraph, one line, at most 240
characters, `(no reason recorded)` when empty, and a stub naming the rule when the
secret scan matches it, and a subject the scan matches is replaced whole by
`(withheld)` (a hit in any stage file refuses the whole run, so none may reach one; a
broken probe's reason and a refresh's change lines are scanned and withheld the same way). At most 60
steps ride in the packet, newest first, and `total` counts all of them. `state:
unavailable` (git could not be read) is never an empty week. *(Added 2026-12-07, health
check A3.)* The row also carries `groups`: EVERY step of the window, not only the 60,
put together by shape — steps whose subjects are the same once ids, dates, hashes and
numbers are blanked (`self-learn: title lrn-… (model)`), with the same `by`, and no more
than 60 minutes between neighbours, are one group (`report.hand_step_groups`). Each
group is `{commits, count, first, last, by, subject, note}`: `commits` is every commit
of the group, newest first, as one space-separated string; `subject` and `note` are
the newest step's, the note `(reasons vary)` when the steps' notes differ. The week of
2026-12-06 (501 title commits in four batches) is four groups. The nightly title job's
own commits carry `By: serve` and are never steps.

The report (`report.md`) has one more heading than the seven the runner requires:
**Hand steps this week**, directly after "Catalogue health". It is OPTIONAL in the
overseer's own file (a report without it is valid; present, it must sit there) and
the phase B prompt asks for it: one line per hand step naming the gap in self-learn
that made the step necessary, or saying the step is by design (a switch only the user
sets, an answer they typed), or that the evidence does not show the gap. The runner
completes it in the published report: a group of the census none of whose commits the
overseer's section names is added in ONE line, `- <newest commit> and <n> more like it,
<first> to <last> by <by>: <subject> (<note>) — the overseer did not name the gap` (a
group of one step reads `- <commit> <when> by <by>: <subject> (<note>) — the overseer
did not name the gap`); a group whose commit the overseer named, any one of them, is
covered whole, so "the first of 8 commits" explains all eight (health check A3,
2026-12-07; before, every step was matched alone and 56 of one week's steps were
re-listed beside the overseer's four grouped lines). The phase B prompt says a group
may be explained in one line naming any one of its commits. A census staged before
groups existed (a resumed run record) keeps the old form: one line per unnamed step,
and the steps past the packet's cap counted in one line;
an empty week reads `- none`, and a census that could not be read says so in words.
A report the RUNNER builds (a refused phase B, a failed attempt that closes a week,
a partial run) carries the same section: the census the run staged, every step marked
as having no named gap, or, when no census was staged, the line `the census was not
taken this run; the next report covers this window too`. The window line
`- window: <label>` heads the runner's additions. **The cursor moves with the report:**
the commit that publishes a report carrying a census whose `state` is `ok` also writes
`overseer/census.yaml` (`head` = the census's `head`, `run`, `at`); a run that
publishes no report, or one whose census was not taken or could not be read, leaves it,
so the next census covers both windows and no commit is skipped or listed twice. The
`premise-check` row's `refreshed_this_week` list uses the same walk and the same cursor.
The census is stored in the run record as `hand_steps` (`state`, `reason`, `total`,
`head`, `label`, `steps`), because a resumed run rebuilds its stage without `health.yaml`; a record
made before this field has none and its report is published as the overseer wrote it.
The report's length guide counts the overseer's own lines, not the runner's.

*(Added 2026-10-31, S-106.)* **Phase B's optional `notices.yaml`.** Phase B's
stage also holds `projects.yaml` (`{projects: [{name, path, showing?, done?}]}`: the paths of every
project bucket (`projects/<slug>/meta.yaml`) and registered host that exist, as real
paths, each with `showing`, the words of the overseer notices still up there, when it has any, so a finding
is not written again reworded, and `done`, the words of those a person marked done in the last 30 days (a notice for the same case is not shown again however worded; the runner drops it and says "already marked done"); a secret-scan hit makes it `projects: []`), and phase B MAY write
`notices.yaml`, `{notices: [{project, text, case?}]}`. It is not a required output
file: a run without it is complete. The runner keeps an entry whose `project` is one
of those paths (and that the secret scan does not match: the run record is scanned whole and a hit would
refuse the run), whose `text` is one line of at most 200 printable characters with no
secret-scan hit (the prompt asks for a double-quoted one-line string; a block scalar that wrapped has its
line breaks joined with single spaces), whose `case` (when present) is a case id, and which is not a
repeat, up to five a run; every other entry is dropped and named by ordinal in
"Refused / could not do". The kept entries are stored in the run record as `notices`
(`{project, text, case?}` each; a record made before this field has none) and
written to the cache as project notices first thing when the run record is executed, before any sheet is
applied and again, idempotently, on a resume (13 §7.5). A
`notices.yaml` the secret scan matches is replaced in the stage by `notices: []`.

*(Added 2026-10-31, S-112.)* **Phase B's optional `hosts.yaml`: plain
registrations the overseer makes itself.** Each `projects.yaml` row also carries
`registered`: `git` or `plain` (its project registration's mode), `removed` (a `host
remove` took it out; that undo stands) or `no`. Phase B MAY
write `hosts.yaml`, `{registrations: [{path, case, why}]}`, naming project directories
to register as PLAIN canon hosts (decision 5; 13 §4 item 5). It is not a required
output file. The runner keeps an entry whose `path` is absolute, whose `case` is a
case id in the ledger, whose `why` is one non-empty line of at most 200 characters,
with no secret-scan hit in either, that is not a repeat, up to five a run; an entry
with `mode: git` (or any mode but `plain`) is dropped (registering a repository in git
mode stays the user's); every other failure drops that entry, named by ordinal in
"Refused / could not do". The kept entries are stored in the run record as
`registrations` (`{path, case, why}` each). When the record is executed, after the
notices and before any sheet, each is registered through
`hosts.register_plain_project` unless `hosts.registration_problem` names why not (not
an existing directory strictly inside the user's home (or, since S-149, strictly inside a root listed in `hosts.extra_roots`); the ledger or self-learn's
cache, inside either or above either; already registered in either registration;
taken out of the registry by a `host remove` commit, whoever made it (nothing in self-learn removes a
host on its own), the most recent one for that path in the ledger's history of `hosts.yaml`, which an unreadable
history also refuses);
the outcome is written into the row (`result: registered|refused`, `reason`), which
the finalize commit owns, so a resume reports the same outcome without registering
again (a row a resume finds already registered by this run's own commit, found by its
`Overseer run <run id>` body line, reads `registered`). Each registration is a "Decided
in the user's stead" line, `[host registered] <path> as a plain project (<case>:
<why>)`, ending in the command that undoes it, `self-learn host remove <path>
--project`, and what that command needs once lessons are routed there (each moved with
`self-learn rehome <id> --to <target>`, or `--gate-only`); each refusal is a "Refused / could not do" line. A dry run registers nothing. A `hosts.yaml` the secret scan
matches is replaced in the stage by `registrations: []`. The host policy's own
switches since the last run (ledger commits `self-learn: host set-mode … (policy)`
with `By: policy`, `hosts.policy_commits`) are listed under "Decided in the user's
stead" too, as `[host mode set by the policy] <kind> <path> <old> → <new> (…; ledger
commit <sha>); undo: …`, and kept in the run record as `policy_lines` so a resume
reports the same.

*(Added 2026-09-27.)* **Findings.** Phase B's staged `findings.yaml` is
`{findings: [{case, kind: examined|dependency-moved, text, ref?}]}`. The runner
validates each finding on its own and DROPS one that fails (unknown keys, a case
not selected this run, an unknown kind, empty text, a `dependency-moved` without
`ref`), naming it by ordinal and selected case id, never its text, in "Refused /
could not do" and the run record's `runner_notes`. A selected case left with no
valid `examined` finding is NOT examined: it is named there too, left out of the
report's "Cases examined" line, and does not advance `coverage.yaml`. *(Amended
2026-12-07, health check A1.)* A selected case that a successor this run KEPT
supersedes is examined, finding or not: the prompt sends what the overseer found about a
parked case into its successor, never a finding, so every selected parked case it
decided was reported "not examined — no valid examined finding" in the same report that
named its successor (of the 36 cases so reported from 10-04 to 12-06, 26 were parked
cases and 4 decided cases that a successor of the same run superseded). Such a case is in "Cases examined" and advances its stratum; coverage is
recomputed after the pairs are checked, inside the run's intent as before. A selected
case whose successor was staged but dropped (or only kept as a skill draft) reads `case
<id>: not decided — its successor <file> was dropped or only drafted this run, so the
case stands as it was; coverage not advanced for it`; any other case with no valid
finding keeps the "not examined" line. The phase B prompt says a selected case that is
also parked is examined by deciding it and needs no finding. Only a file
that parses but is not a mapping holding just a `findings` list refuses the run;
a `findings.yaml` that does not parse at all reads as no findings (2026-09-27, run
`c2b9192b`), named in one line by its parse position and problem, never its text.

**Journal.** `overseer/journal/<date>-<run>.md` is the run's own journal: a
stage file (`journal.md`) the runner creates before phase A and the model
writes in throughout both phases. The prompts ask for it as a work log --
ids, what was found, what is open, what was decided on which evidence, what
would change it, and a new entry when a later finding overturns an earlier
one -- never for a narration of the model's own deliberation, which the API
refuses as `[reasoning_extraction]` (2026-09-27). It is committed with every commit the run
makes after its first model call (the committed recipe, the finalize, a
partial finalize, a failed attempt's note, a close-out, a push-failure
record), carried back into the stage on a resume -- and when a later attempt
reuses a kept phase A, that phase A's entries are appended to the new run's
journal under one line naming the attempt that wrote them (2026-09-28), so the
committed journal holds the work the run's decisions rest on -- never committed when it
holds only its header line, never validated for content, never read by a
later run, and — on a secret-scan hit — committed as a one-line stub naming
the rule and line instead. It never changes a run's outcome. Nothing else
carries a session's notes forward either: every overseer and steward
session runs with Claude Code's auto-memory off
(`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, passed through `SessionSpec.extra_env`),
because that memory is keyed to the session's working directory and the
overseer's workspace path never changes.

**Workspace (2026-09-28).** The user's words: "that should all be stuff it has
access to right off the bat. maybe even have it live in its working directory
... it should have a 'sandbox' ... it can use as a workspace." The overseer's
sessions run in their own workspace, `<cache>/overseer.workspace/overseer/`,
cleared at the start of every run and every resume. It is never under the
worker's stage (`worker.stage/`), so the worker's stage reset and the
overseer's cannot empty each other's folder (fail-state audit finding 11). It
is the session's cwd and its only read AND write area: the invocation charter
(`invocation_sdk/charter.py`) denies a Read, Grep or Glob whose path, cwd-relative
target, absolute Glob pattern, or `..` segment reaches outside it
(`Containment.read_roots`; every other surface's reads stay unscoped, the steward's
transcript reads included). *2026-09-28 (follow-up 5):* the steward's reads
have one deny root, `Containment.read_denied` = the cache's kept session
copies (`<cache>/sessions/`, `session_copies.sessions_dir`): the same step
of the charter denies a Read, Grep or Glob whose resolved path lies inside
it (through a symlink too), and a Grep or Glob rooted at an ancestor of it;
a `..` segment in a steward read is refused as it is for the overseer.
Its evidence reads under Claude Code's own `projects/` are untouched.
`containment_for("steward", …)` takes the directory as one new scalar,
`sessions_dir`. Before each phase the runner writes
`formats/` into it: `README.md` (the rules the runner and the case writer
enforce), `closed-sets.yaml` (every closed set, read from the modules that
enforce them: verbs and their keys, case kinds, triggers, outcomes, confidence
values, parked reasons, finding and question kinds, report headings), and one
valid example of every file the phase writes. Phase A's folder holds only the
phase-A files and sets, so it stays blind to decision vocabulary. A test runs
every example through the runner's own validators. Both phase prompts point at
it. The steward needs no such folder: its output contract is generated from
code (`steward_prompt._render_output_contract`) into `brief-shared.md` in its
run directory, which is its cwd.

(Full shape of the `overseer/` subtree — this fence names only the files —
is the same list `13-hosting-and-separation.md` §3's own K1 delta carries;
the contract is one list, described twice for readability, not two lists.)

- **In-repo** → autosynced across machines, versioned, `git blame`-able.
- **Record-per-file** → atomic writes, no merge conflicts between concurrent
  writers, and directly readable by any future UI without a serving layer.
- `pending/` → `resolved/` is a `git mv` at resolution time (routing,
  rejection, supersession), so the pending directory listing *is* the queue
  — minus deferred records whose `deferred_until` is still in the future —
  with no index to maintain or corrupt. *(Draft 1 called this directory
  `routed/`, which misnamed the rejected and superseded records it also
  holds.)* Resolution also `git rm`s the record's proposal siblings
  (`proposals/lrn-<id>.{yaml,diff}`) — the M2 digest reads `resolved/`
  records and resolving commit messages, never stale proposal files
  (implementability review 2026-07-12).
- Transient state (worker locks, run markers, coalescing timers) lives in
  the per-home cache dir `${XDG_CACHE_HOME:-~/.cache}/self-learn/
  home-<sha256(resolved SELF_LEARN_HOME)[:8]>/`, never in the repo.
  *(Paths re-based 2026-07-17 per doc 13 §6/H-4 — the cutover moved
  `~/.cache/claude-skills/self-learn/` → `~/.cache/self-learn/…` in
  code 2026-07-16 but this line was not swept then; 09 §11 Y-3 is the
  surface-side consumer.)* *(G-3
  addition, 2026-07-12 — 09 §3/§10; revised same day with the platform
  re-decision, 09-surface-spec.md:)* the adjudication surface follows
  suit — `ui.log` and the compiled `pane-doctrine.md` live there; its
  runtime bearer token lives under `$XDG_RUNTIME_DIR/self-learn/`
  (`ui-token`, 0600 — runtime secrets belong in the runtime dir, not
  the cache; replaces the TUI revision's socket entry — the socket
  subsystem was deleted with the platform change).

  *Amended 2026-09-13 (O-3/O-4, overseer build):* the overseer adds two
  items to this same cache dir, both transient — `overseer.journal` (the
  same append-only journal shape the miner's own `<cache>/…/journal` already
  uses, one line per run) and the overseer's own schedule-state file,
  beside the mine schedule state `serve.py` already keeps there (the same
  `_target_for`/`_recently_attempted` shape, one weekly target instead of
  one nightly one). Neither is repo truth; both are rebuildable from the
  ledger's own `overseer/` subtree and the case index.

  No new state
  locations. **The autosync
  pause sentinel is part of this contract** *(the one cross-repo interface;
  implementability review 2026-07-12)*: path
  `${XDG_CACHE_HOME:-~/.cache}/self-learn/autosync-pause` (a machine
  singleton — deliberately NOT home-namespaced; it pauses the host
  repo's autosync machine-wide; path per 13 §6, matches
  `sentinel.py`); contents one
  informational line (`pid=… host=… started=…`) — **semantics ride the
  file's mtime only**: the sentinel is *live* iff mtime is younger than the
  2 h TTL; every mutating CLI invocation re-touches it (that is the
  heartbeat); `claude-skills-sync` (main repo) checks it at top-of-run and
  exits 0 without committing while live — the watcher inherits the check
  because it only ever calls sync. A stale sentinel is ignored and may be
  deleted by either side.
- The format is znote-compatible (md + frontmatter) by design; a znote
  backend (v2 gate G-5) is a relocation, not a migration.

## 3a. Cases, statements, and the user model

*Added 2026-09-13, S-65 — the steward and overseer build. Three new
ledger-truth files and the rules for them, plus one line for the overseer's
own subtree.*

### 3a.1 The ledger content contract

1. `<ledger>/cases/**` (including committed delegated-run manifests at
   `<ledger>/cases/runs/<run_id>.json`), `<ledger>/user-statements.jsonl`,
   `<ledger>/user-model.md`, the `user-*` files of §3a.14 to §3a.16, and `<ledger>/overseer/**` (the overseer's own
   subtree — reports, the coverage record, open questions, evaluations) are
   ledger truth: written only under `intents.ledger_write`, committed in the
   same section, secret-scanned before commit, never edited by an agent's
   file tool — each agent's write scope is its own run's stage directory;
   the CLI copies validated content in.
2. Free text is allowed in these files and nowhere else new. Within
   `overseer/**`, the report and evaluation files carry prose about *what
   was examined and decided* — ids, counts, and dates, drawn from cases and
   receipts already committed — never a lesson's body text or a transcript
   span; `coverage.yaml` and `open-questions.yaml` carry no free text at
   all (structured records only) — *amended 2026-09-24:* except an ask's
   `text` and `why` in `open-questions.yaml`, and the overseer's journal
   (`overseer/journal/`), both secret-scanned — *amended S-122:*
   and an ask's option labels, recommendation, plan (summary, check and step
   texts, commands, file contents) and `look_at` paths, and the `text` and
   `why` of a withdrawn ask in `overseer/withdrawn.yaml`, every one
   secret-scanned — matching the content discipline
   `11-telemetry-and-lifecycle.md` §4.4 already states for telemetry.
3. Sections 1–4 of a case are frozen at commit; sections 5–6 are
   append-only; a change of decision is a **successor case**, never an edit.
4. `provisional` means only "the user has not yet seen it" (§3a.2, §3a.4).
   On a **case** it is derived and never stored: `actor != human` and no
   `presented` entry covers its decision. On a **user-model entry** it is a
   stored field, written `true` by the steward or overseer and flipped to
   `false` only by the presentation record that lists the entry in its
   `entries` (§3a.2); nothing else flips it, and no run re-derives it. The
   case index and the steward's reconsider queue
   (`<cache>/steward/reconsider-queue.jsonl`) are cache, not truth.
5. Attribution draws from one list, `{human, steward, overseer, analyst,
   agent}`: `actor` on a case, `recorded_by` on a statement, `updated_by` on
   the user model, and `by:` on every sheet item, permitted on every
   resolution verb, not `route` alone (U3). *S-109:* on a
   `route` (and so a reroute), `replace` or `revise` line `by:` says who
   chose, not who ran the sheet. A sheet run from an agent's shell (`self-learn
   batch`, runner `agent`) must name it on every such line, `analyst`,
   `human` or `agent`; otherwise the whole sheet is refused before item 1
   (exit 64, preview and run alike, nothing written), because the runner's
   actor is those verbs' default `by:` and would record the person's choice
   as the agent's.
6. The worker's rejected-proposal digest (`worker.py:1549-1618`, built from
   `git log --grep '^self-learn: reject '`) attributes every entry with its
   decider (`human | steward | overseer`) and the rejected reason; the
   analyst prompt's "Never re-propose" wording is dropped in favour of "Prior
   decisions on this record's class, as cases:" (with case ids and outcomes,
   `misc/audit-2026-09-02/steward-design/plan-steward-2026-09-12.md:538`).
   Until this lands, the overseer withholds the digest from its own prompts.
7. `graduate`/`superseded_by: "canon"` are read as legacy: `graduate` decides
   the same status this section calls **retire**, and the literal `"canon"`
   is read as a `covered_by:` reference with the covering surface
   unrecorded. See §2's amendment note on `superseded_by` for the field's
   two live shapes.
8. *(S-121, attention round 2026-10-31c)* The inbox's
   files are ledger truth too, each append-only JSON Lines, written under
   `intents.ledger_write` and committed (§3a.11):
   `<ledger>/attention/workspace/<item-id>.jsonl` (one decision workspace's
   transcript; writer `workspace.append`), `<ledger>/attention/choices.jsonl`
   (the person's clicks and accepted drafts), `<ledger>/attention/feedback.jsonl`
   (the person's "didn't need me" / "should have asked me" clicks),
   `<ledger>/attention/outcomes.jsonl` (approved work carried out or failed),
   and `<ledger>/grant-uses.jsonl` (one row per person-only verb an agent ran
   under an authority; writer `grant_uses.append`, through
   `attribution.acting(use=)`). Every committed run manifest gains
   `attention_effects`: one row per lesson a sheet applied,
   `{lesson, verb, destination, always_loaded, hook_activated, at}`, written
   by both runners. It is never mixed into `ledger_effects`, which stays
   `execution_evidence`'s crash-recovery proof list.
   *S-245 (2026-12-07):* `always_loaded` is true only for a line of the
   user's own `CLAUDE.md` (a user-scope `claude-md` route with no `rules`
   variant, or a retirement covered by it); a path-scoped rules file loads
   only when a matching file is read and is never always-loaded. `replace`
   joins `route`, `retire` and `supersede` as a verb that can change such a
   line. A row for one of those verbs also records `placement: {class,
   destination, topic, project, local}`, where `class` is one of `always`,
   `rules`, `project`, `hook`, `new-skill`, `skill-md`, `reference`, `other`
   (`always_loaded.placement_class`). Rows written before this carry no
   `placement`; readers (`effects.row_always_loaded`, `row_some_sessions`)
   derive it from the row's `destination` and the lesson, so an older row
   that called a rules file always-loaded, or missed a `replace` in the
   user's `CLAUDE.md`, reads correctly.

### 3a.2 Decision-case record

```
<ledger>/cases/<yyyy-mm>/case-<8hex>.md
```

One file per decision. `<yyyy-mm>` is the month the case was opened;
`<8hex>` is the first eight hex digits of a random 128-bit id, the same
shape as a record id, so the record-id pattern's sibling validates it. The
file is committed by the CLI in the same locked section that applies the
decision; git history is the case's own change log, never a field inside it.

YAML frontmatter plus six fixed Markdown sections, in this order:

| # | Section | Frozen? | Who writes |
|---|---|---|---|
| 1 | `## Identity and scope` | yes | the deciding actor, at decision time |
| 2 | `## Evidence` | yes | same |
| 3 | `## Decision` | yes | same |
| 4 | `## Dependencies` | yes | same |
| 5 | `## Application` | append-only | the CLI, from executor receipts |
| 6 | `## Later observations` | append-only | the CLI, on behalf of the overseer, a human, or a later steward run |

"Frozen" is mechanical: the frontmatter's `decided_sha256` is the SHA-256 of
sections 1–4 exactly as committed; a later append re-hashes them and refuses
if they differ. A change of mind is a successor case, never an edit.

*(S-123, attention round 2026-10-31c, design r2 §3.4.8.)* A parked
case edited by hand after it was decided fails the check and holds its
lessons (`conflict.case-tampered`, a needs-you item). Only the person who
edited it knows whether the edit was meant, so only the person answers:
`self-learn case refreeze <case-id> --keep|--restore [--note TEXT]` (the
inbox's two options; refused from an agent's shell, 64). `--keep` writes the
hash of the edited sections 1-4 into `decided_sha256`, so the edit becomes
the case's account. `--restore` puts back sections 1-4 from the newest
commit of the file whose own frozen part matched its own `decided_sha256`
(a read of the ledger's history), and that hash. Sections 5 and 6 are
append-only, so each stays as the file has it now only when the file marks
it beyond doubt (its heading and the next one are there once, in order) and
it begins with everything that commit holds there; otherwise that commit's
section is put back. Both run under the ledger lock and commit once (a restore
that puts back exactly what HEAD holds writes the file and commits
nothing). Exit 0; 2 an unknown case, or one that passes its check; 3 no
commit matches, or `--keep` on a file that no longer reads as a case; 10
held.

*(2026-12-24.)* The edit may have damaged the file itself: a header that
is not valid YAML, or a section heading taken out or added. Such a case is
judged by the header of its newest commit that has a readable one, so it
keeps its hold and its inbox item. `--keep` refuses it in a sentence that
says to put the header and headings back first; `--restore` works, by the
rule above for sections 5 and 6, and takes a header that no longer reads
from the same commit. Nothing is written unless the result splits into its
six sections, passes the freeze check and lost no committed line. While git
cannot say what an unreadable header was, the lessons last known to be held
stay held; when none are known, every question about holds is refused until
the next read. A case file with no readable header in the worktree or in
any commit holds no lesson anyone can name; it is listed with the
hand-edited parked cases all the same.

```yaml
---
case: case-3f9a1c2e            # id; file name matches
opened_at: 2026-09-13T03:41:00Z
actor: steward                 # human | steward | overseer (closed set; no alias)
run_id: st-20260913-0341-7b1c  # the run that wrote it; null for a human case
records: [lrn-08ed825b]        # every lrn-… this case decides about
kind: resolution               # resolution | maintenance | parked | reconsider
trigger: nightly               # nightly | reconsider | maiden | human | weekly
outcome: reject                # route | reject | defer | retire | replaced |
                                #   rehome | revise | no-action | parked
supersedes: null               # case id this one replaces, else null
superseded_by: null            # filled by the CLI when a successor lands
parked_for: null               # overseer, always (only when kind: parked)
parked_reason: null            # hook | always-loaded-user-scope |
                                #   broad-removal | authority-unclear |
                                #   scope-conflict | plain-host-committed-file |
                                #   attempts-exhausted | ledger-refused |
                                #   skill-proposal (S-107)
                                #   (closed set; only when
                                #   kind: parked)
decided_sha256: "a3c1…"        # hash of sections 1-4 as committed
presented: []                  # scoped presentation records, see below
---
```

**Section 1, Identity and scope:**

```
- records: lrn-08ed825b
- scope: project:/home/…/dotfiles
- question: <one sentence: what is being decided>
- trigger: nightly | reconsider | maiden | human | weekly
```

**Section 2, Evidence** — every item is a reference plus a verbatim quote (a
few lines at most); no paraphrase-only evidence. The reference is one of:

| Evidence kind | Reference grammar |
|---|---|
| ledger record body or proposal | `ledger@<commit>:<path>#L<a>-<b>` |
| transcript line | `transcript:<session-id>#L<n>` |
| a line typed into the overseer conversation | `conversation:<obs-id>` (the `presented` observation's id, below) |
| a canon or reference file | `file@<commit>:<path>#L<a>-<b>`, or `file:<path>@<mtime-iso>` for untracked files |
| an output style | `file:~/.claude/output-styles/<name>.md@<mtime-iso>#L<a>-<b>` plus `cond:surface.output-style.active` |
| a user statement | `stmt-<8hex>` (§3a.3) |
| a user-model entry | `um-<4hex>@r<n>` (§3a.4) |
| a condition | `cond:<key>@<observed_at>` (§3a.5) |
| telemetry | `telemetry:<event-id>` |
| a prior case | `case-<8hex>` |

No line of any free-text field of a case may start with `## ` (heading
injection, D-i): `self-learn case record` refuses the whole case, and never
escapes the text. *(Added 2026-09-25.)* The steward's and the overseer's
runners drop an evidence item whose quote or reference has such a line
before the case is frozen into their run record — the item's reference and
the reason are kept in that record (the steward also journals it, the
overseer names it under "Refused / could not do"), its quote is not — and
the case records with the rest of its evidence; if no evidence would remain,
or the line is in any other field, the case is refused as before. A person's
`case record` stays strict. *(Added 2026-09-26.)* The same runners drop, the
same way and in the same pass, an evidence item whose quote or reference has
a secret-scan hit, before any whole-text secret scan that would otherwise
refuse the case or the run; the trace names the rule, never the matched
text, and the reference is replaced by `(ref withheld: it matched the secret
scan)` when it is itself flagged. A hit in any other field (or anywhere else
in the staged file) still refuses as before.

**Section 3, Decision** — free text, with these labelled lines first:

```
- verb: retire
- covered_by: output-style:shared-context   (retire only: claude-md:<path> |
                                              skill-md:<name> |
                                              reference:<file> |
                                              output-style:<name>)
- because: <the deciding reason, one or two sentences>
- confidence: settled | provisional   (provisional ⇒ section 6 must
                                        eventually carry a presentation)
```
followed by "What would change this decision" (one to three bullets). The
deciding actor writes reasons, not votes.

*(Added 2026-09-28, U3b.)* A case whose sheet routes a lesson to an
always-loaded line — `claude-md` or `claude-md:local`, no `rules` variant —
carries `decision.always_loaded`, one entry per test of the combined test
(`always_applies`, `missing_costs_more`, `cheaper_fixes_fail`; the wording is
`routing-doctrine.md` §2 and `steward-method.md` §14), each `{because, refs}`
where every ref is one of the case's own evidence refs as the runner records
them. **All three must hold.** The steward's and the overseer's runners refuse
that case alone (its lessons stay open; the other cases apply) when any test
is missing or a ref is not a recorded evidence ref; a dest-less route is
tested through the destination its proposal names. When present the block
renders after the labelled lines as "Always-loaded test (all three must
hold):", one line per test, and every text in it is secret-scanned and
heading-checked like the other decision fields; a case without it renders
exactly as before. *(Added 2026-10-11, S-85.)* `decision.rewrite`
(`{ideas: [{idea, now: loaded|context|field:<name>|dropped, why?}]}`, `why` required
when dropped) and `decision.skill` (`{name, why, lessons?}`) are shape-checked, rendered under
Decision ('Rewrite (where each idea of the old text went):', 'Skill: name — why'), and are in
the freeze hash and the free-text scan. A case with any other key under `decision` is refused by
name. A case with a `replace` item needs `decision.rewrite`, and every lesson the item changes (its id and each
`also` id) is in the case's `records`; the steward's stage check and the overseer's pair loop refuse such a pair by
name (`cases.replace_items_problem`, S-86). In the steward's coverage rule an `also` id counts as an item of its
sheet, so a merge case's `records` are exactly `{id} ∪ also`.
The always-loaded test reads `replace` items, a dest-less one through the first lesson's placement.
*(Added 2026-10-30, S-107.)* A parked case with `parked_reason: skill-proposal` must carry
`decision.skill` in the shape above (the steward's draft of a skill; the overseer decides it);
without it the case is refused by name. A skill-building pair is `outcome: route` with
`decision.skill`, and a skill retirement is `outcome: retire` with `decision.skill`. The overseer's
runner writes the skill before it applies a building pair's sheet (a refused write drops the pair),
and retires the skill only after the retirement pair's sheet has moved its lessons out.
*(Amended S-110.)* `decision.skill` may carry `renamed_from: <old name>`: a rename
pair (`kind: maintenance`, `outcome: no-action`, an empty sheet, and no `skills/<new>/` folder: a
rename pair writes no files, and the skill's text is changed in a later run under its new name) makes
the runner rename the live owned skill `<old>` to the pair's name before the pair's case is recorded
(`skill_writer.rename`, which carries the lessons and the skill's ledger bucket), reported as
"[skill renamed] <new>: renamed from <old>" (under writing `off`, "would rename <old> to it"). One
build may gather the lessons of several cases in a week: the first pair naming a skill being built
builds it, and every later pair naming it only moves its lessons in after the build; a pair moving
lessons into a skill whose build pair was dropped, or whose `skill write` was refused, is dropped
with it (a `git` refusal makes both wait for the resume). A request
the registry holds (a vetoed live name, a `retire_requested`) that a writing run did not carry out
is named under "Refused / could not do". No pair, report line or question asks the user about a
skill.

**Section 4, Dependencies** — everything the decision rests on, each cited
from the evidence table:

```
- statements: [stmt-…]
- user_model: [um-…@r…]
- conditions: [cond:…]
- capabilities: [FW-163]     (a forward-work row id where one exists, else a
                               settings key such as models.steward)
```

**Section 5, Application** — appended by the CLI from the executor's
receipts, never by an agent. One line per sheet item, including items the
executor never reached:

```
- 2026-09-13T03:44:03Z sheet=01.yaml item=1 lrn-08ed825b reject → applied (exit 0)
- 2026-09-13T03:44:03Z sheet=01.yaml item=2 lrn-e8b13ee8 defer → not-attempted (stopped_at=1, code 6)
```
Receipt states mirror `ItemResult.state` (`applied | already-applied |
refused | stopped`) plus `not-attempted`, for items after `stopped_at`.
For a `replace` item *(S-85)*, an `applied` or `already-applied` receipt appends
`; made <new id>; line: <compiled line>`.

**Committed delegated-run recipe and continuation.** A delegated runner
that may need to survive interruption commits one JSON manifest at
`cases/runs/<run_id>.json`. Version 1 binds the runner-owned `run_id`, its
starting ledger commit and selected input blob/version identities, packet
membership, reconsider-observation ids, invocation/repair bookkeeping, and
outstanding or terminal dispositions. Before publishing a case, it also
commits that case's reserved id, validated and secret-scanned case input,
the exact effective sheet bytes, the existing eight-hex `sheet_sha`, the
full SHA-256 digest, and each original item ordinal/id/verb. Supported
time-dependent defaults are frozen in that effective sheet. Maintenance
instructions remain in the same committed recipe. Invalid or secret-bearing
prepared output publishes no manifest, case, or Application entry.

The version-1 object has this core shape (the runner may add
versioned bookkeeping fields, but may not rename or weaken these bindings):

```json
{
  "version": 1,
  "run_id": "run-...",
  "actor": "steward",
  "start_head": "<40-hex ledger commit>",
  "inputs": [
    {"path": "<ledger-relative>", "blob": "<40-hex>", "version": "<source version>"}
  ],
  "reconsider_observations": ["obs-<8hex>"],
  "cases": {
    "case-<8hex>": {
      "sheet": "<exact effective YAML bytes>",
      "sheet_sha": "<8-hex>",
      "sheet_digest": "<64-hex>",
      "items": [{"n": 1, "id": "lrn-<8hex>", "verb": "reject"}],
      "maintenance": [],
      "dispositions": []
    }
  },
  "ledger_effects": [
    {
      "case": "case-<8hex>", "sheet_sha": "<8-hex>",
      "sheet_digest": "<64-hex>", "item": 1,
      "record": "lrn-<8hex>", "verb": "route"
    }
  ]
}
```

The `cases` mapping key is the reserved case id. `inputs` and
`reconsider_observations` may be empty; `ledger_effects` starts empty and is
otherwise populated only by the compound-commit rule below. Each disposition
names its original instruction key and one of the states described next; it
does not substitute a new item number or a cache-local phase flag.

The manifest records executable instructions and unfinished obligations; it
does not replace the case or its Application section. Application remains the
receipt. Completion is checked against every expected original
`(sheet_sha, item)` key. Dispositions distinguish applied-and-receipted,
pending retry, parked with a committed case reference, refused with reason
and input version, abandoned with a durable successor/redecision obligation,
and visible unresolved evidence. A partially receipted sheet or unfinished
maintenance/packet remains unfinished. A legacy case without a committed
recipe is reported as an unknown execution-evidence gap; no sheet, success,
or receipt is invented from cache.

**Attempt counting, close-out, and the failure detail** *(added 2026-09-19,
`03-decisions.md` S-68).* Attempts are counted on the unit of work that can
actually be retried — a steward packet, an overseer sheet item, an overseer
week — not on the run as a whole. Each such unit carries, in the manifest:

```json
{
  "attempt_count": 2,
  "last_attempt_at": "2026-09-19T04:15:07Z",
  "progress_at": "2026-09-18T03:41:22Z",
  "failure": "exit",
  "failure_detail": "API Error: 400 …"
}
```

- `attempt_count` increments once at the START of every attempt, before the
  first model call, so an attempt that makes zero calls, raises, or is killed
  still counts. An attempt that finishes without PROGRESS (S-68's first
  definition) counts exactly like one that failed.
- **A run that HOLDS before taking ownership of a unit is not an attempt**
  and increments nothing: a disabled switch, a STOP refusal, a lock another
  process holds, a week the same-week guard finds already done, and a raise
  inside an "is it due?" check all leave every count untouched, so neither a
  wedged lock nor a wedged git can exhaust a cap and park work nobody
  examined. Such a hold may still arm the scheduler's cache-side cooldown —
  a raised due-check does, so the tick loop cannot spin on it (S-68) — but it
  never touches a count in this record.
- **A dry run is not an attempt either** *(added 2026-09-26)*. Every row a
  steward or overseer `--dry-run` writes to its cache journal (its
  `model-log` lines, a `refused` case, `population`, the final `dry-run`
  row) carries `"dry_run": true`, and the scheduler's cache-side cooldown
  skips a marked row, so a rehearsal never holds back the real run. A real
  run's rows carry no such key and arm the cooldown as before.
- `last_attempt_at` is written by that same increment and is what the
  scheduler's cooldown reads; a value that is unparseable or in the future
  reads as "attempted now", never as "due every tick" or "never due".
  *(Amended 2026-10-31, S-115.)* An unfinished steward run is
  retried two hours after the later of this stamp and the cache attempt
  journal's newest attempt (`13-hosting-and-separation.md` §5, "The steward's
  schedule and retry"), never after `steward.cooldown_secs`.
- `progress_at` is the time of the last attempt that made progress, and is
  what a later run compares against to tell a retry apart from a loop.
- `failure` is the kind, and it reuses the literals the runner already writes
  rather than a second vocabulary: a `FAILURE_KINDS` member (`exit`,
  `timeout`, `not-found`, `os-error`, `unavailable`), `invocation` (a failed
  call that named no kind), `turns` (the turn bound. In the steward's
  record it means Claude Code itself stopped the session at its turn limit
  and said so — result subtype `error_max_turns` — and is never inferred
  from a reported turn count, which counts something else: revision log,
  2026-09-20. The overseer's record uses it the same way since
  2026-09-24: its runaway guard, `overseer.max_model_calls`, counts
  MODEL CALLS, as S-66 says: two per run until 2026-10-30, three since
  S-107 added phase S (two with `overseer.skill_discovery` off),
  and a guard below the run's own call count holds the run before its
  first call; revision log, 2026-09-24),
  `schema-repair` (a
  second staged-output validation failure), and one genuinely new value,
  `no-progress`, for an attempt that ran and moved nothing. A ledger stop
  keeps riding the run record's own numeric halt code — the overseer's run
  record names it `halt_code` *(field named here 2026-09-19, U4; written by
  `overseer/run.py` since U3)*, an integer drawn from the closed set the
  runner accepts, `3` (push failed, the commit landed), `4` (rebase
  conflict), `5` (no ledger home), `6` (git failed before any mutation —
  nothing was written), `7` (half-written — the write landed, its commit did
  not), `8` (batch partial — some items applied), and `null` for a stop
  whose code falls outside that set; a code is
  never folded into this field. `failure_detail` is the message the transport or
  the validator actually returned, at most 2,000 characters (truncated with a
  trailing ellipsis) and secret-scanned on write. A scan hit REDACTS the
  detail to `<redacted: secret-scan>` and the attempt record still commits
  with its kind and counts: a trace is never suppressed by its own content,
  because a failure whose reason lives only in the git-ignored cache journal
  is the state this field exists to end.
- An overseer run additionally carries `week` — the local date of the Sunday
  04:15 boundary that opened it — and, when the cap closed it,
  `status: closed` with `outcome: attempts-exhausted`. The week is done
  because the run record says so; coverage cannot say it, since coverage does
  not advance on a failed attempt. An overseer attempt that fails before it
  has a run record — every failure of the first model call, and every phase-B
  refusal — has nowhere else to put its trace, so it commits one note per
  attempt under `overseer/failures/<week>/`, and the close-out's own note is
  `overseer/failures/<week>/closed.md`. The week's attempt count is those
  notes plus the run record's `attempt_count`; the two sources are disjoint,
  because an attempt that reaches the run record writes its reason into the
  record's `failure`/`failure_detail` instead of a note. *(2026-09-27.)* A
  note may carry `- class:` and `- tag:` lines after `- detail:` (the failed
  call's class and the API's tag); an `environment` hold writes no note and
  so counts nothing.
- *(Added 2026-09-24, the user's words: "user initiated runs don't count
  toward the weekly limit".)* A manual run (`self-learn overseer run`) counts
  nothing: its failure note carries `- trigger: manual` and is skipped (a note
  with `- trigger: scheduled`, or with no trigger line, counts), the run record
  it opens carries `trigger: manual` and starts at `attempt_count: 0`, a manual
  resume never increments a count, and a manual completion leaves coverage's
  `last_run_at` unchanged and is skipped by the week-done test (the user's
  choice, "No, Sunday still runs").

A run record written before this rule has no `attempt_count`, and one is
never invented for it: its count is DERIVED from the evidence the record
already carries — for a steward packet, the number of rows of kind
`decision` in that packet's own `attempts` list — and the first attempt made
under this rule writes the explicit field. This is not a migration nicety:
the run left stuck on 2026-09-14 is exactly this shape (three packets, one
`decision` attempt each, `last_attempt_at` null), and it has to be
re-attempted and counted by the product itself, never carried to a terminal
state by hand-editing committed JSON.

Writing the close-out is itself an ordinary ledger write and can fail like
one. A close-out that fails — the steward's parked successor case, or the
overseer's close-out note and question — is retried by the next run, is
idempotent (a successor that already exists is reused, never duplicated), and
increments no count of its own. A unit becomes `abandoned`, and the run
closes, only once every abandoned item's `successor_case` actually exists.
Because it is retried without a count, no cap will ever stop a close-out
that fails the same way every time, and nothing else would surface it: so
a failed close-out is reported to the user **once per distinct cause** —
not once per run and not once per record — and the run's own report names
it beside the count of lessons still waiting for a successor.

The `abandoned` disposition named above has this shape, and is written only
by a runner reaching the cap, never by a model:

```json
{
  "state": "abandoned",
  "input_version": "<source version>",
  "attempts": 3,
  "reason": "<the real failure reason, the same text as failure_detail>",
  "successor_case": "case-<8hex>"
}
```

`successor_case` is the durable successor/redecision obligation this section
already requires, and it is never null for a steward abandonment: it is a
parked case (`kind: parked`, `parked_for: overseer`, `parked_reason:
attempts-exhausted`) that the runner writes, whose section 2 cites the
committed run record — `ledger@<commit>:cases/runs/<run_id>.json#L<a>-<b>` —
and quotes the failure detail as its evidence, and whose section 1 question
the runner writes mechanically: this record's decision reached the attempt
cap, so decide the lesson itself, using the recorded failure reason as
evidence. When the abandoned item already belongs to a case, the runner also
appends an `abandoned` later observation (§3a.2, section 6) to that case,
naming the successor. The overseer's own abandonment has no lesson of its own
to park: its durable obligation is a committed close-out note and the question
its report puts to the user, beside the closed run record above. **The runner
writes both, mechanically** — the cap is reached exactly when the model never
produced a report or a question of its own, so neither can be a model output;
how that runner-written question joins the proposition-keyed index
`overseer open` reads is the runner's own design problem, not a schema
question.

**Refusal kinds, and the two dispositions they add** *(added 2026-09-23,
`03-decisions.md` S-71).* When the ledger refuses a sheet item, the refusal
carries one KIND from this closed set — the one place it is named:

| Kind | Meaning |
|---|---|
| `git` | git or lock trouble; nothing about the decision is wrong |
| `target-busy` | the target file has uncommitted edits unrelated to self-learn |
| `status` | the lesson's status does not fit the verb, or the record no longer exists |
| `destination-unavailable` | the chosen destination cannot take this lesson on this machine; another might |
| `needs-person` | only a person can fix it (an unsound host, a hand-edited managed region, an unreadable `hosts.yaml` or record file, …) |
| `bad-line` | the sheet line itself is wrong; the same line fails every time |
| `secret-record` | a secret-scan hit in the lesson's record itself |
| `unclassified` | any refusal no exception type above names |

The kind is decided by the exception type at the raise site, never by the
refusal's text. It rides the run record, never the receipt: the Application
line's format (`… → <state> (exit N)`) is unchanged. Concretely:

- An item result (the `items[]` of a batch result, and of a batch preview)
  may carry `kind`, present only when the item failed.
- A steward packet's `inputs` rows may carry `record_status` — the lesson's
  status when the run selected it. A row without it (written before this
  rule) reads as "unknown".
- A steward disposition row may carry `kind` and `reason` when its record
  failed. The steward's disposition set gains two states. **`returned`** is
  terminal for the run, but the input version stays eligible for a new
  decision — once: when a committed run record already holds `returned` for
  the same record and input version, a second refusal parks the lesson
  instead (`parked_reason: ledger-refused`). *(Amended 2026-10-08, S-81.)* A `returned` row that names no case comes from a case refused before it was recorded, and counts as a different case. A lesson refused at its `observation:` version (a `reconsider` input) is sent back only when the next run will select its lesson as a `lesson` input (`steward._selected_again`); otherwise it is parked now. A lesson held when its case's action would park it gets `held` instead, unless the only case holding it is the successor this run wrote for it (a re-drive reuses that one). **`overtaken`** is terminal: the
  lesson changed status since the run selected it (or no longer exists), so
  nothing is left to decide. A run's `refused` count includes its
  `returned` dispositions — a lesson sent back is a line the ledger refused
  — so a run that sent a lesson back never reports plain success;
  `overtaken` counts as neither decided nor refused. *(Added 2026-10-08, S-81.)* **`held`** is terminal for the run: the overseer came to hold the lesson after the run selected it (§3a.8). The row names the parked cases holding it (`held_by`, a list of case ids) and the ledger's sentence as `reason`. It counts as neither decided nor refused and never as a return, and the input version stays undecided: the next run selects the lesson again once the overseer's decision lifts the hold.
- An overseer recipe's `dispositions` rows may carry `kind` when an item
  failed. A resumed overseer run reads it: a receipted refusal of kind `git`
  or `target-busy` is dispatched again, as a `stopped` item is; a refusal of
  any other kind, or one whose row names no kind, stays final. *(Amended
  2026-09-26.)* A final refusal no longer freezes the rest of its sheet: the
  resume re-drives, as a sheet with the same identity and item numbers minus
  the final refusals, every `stopped` item, every retried-kind refusal, and
  the tail a stop left undispatched (a tail left behind by a host failure
  after its ledger commit stays undispatched and keeps the run unfinished,
  as before). A retried-kind refusal keeps the run unfinished (status
  `partial`), so the next resume dispatches it again, bounded by
  `runs.attempt_cap`; the cap's close-out lists it as unfinished. Every item
  that did not apply is listed under "Refused / could not do" with its kind
  and, when it is not a plain refusal, its state.

**The steward's repair turn sees the ledger's refusals** *(added
2026-09-23, S-71)*. When a packet's staged files pass their format check on
the first try and its one repair turn is unspent, the runner previews each
staged sheet the way apply time will — skipping a case the model parked and
a case the runner will park — and collects the lines the ledger would
refuse that are the model's to fix: kind `bad-line`, kind
`destination-unavailable`, and kind `status` when the lesson's status is
still the one the run selected it with. This preview runs without the
staged case, which is not in the ledger yet, but it widens each line a
staged `kind: reconsider` case covers as that case will at apply time
(S-73 item 6), so a `status` refusal left in it is one apply time gives
too, and it is collected like any other *(amended 2026-11-01,
S-131: until then such a refusal was never collected for a lesson
a reconsider case of the same staged pair covered, a rule from before the
preview could widen a line; run `run-14405f3da1fe`'s `confirm-held` lines
on two rejected lessons reached apply time that way and were parked
`ledger-refused`)*. If any line is collected, the
repair turn is spent on those lines exactly as on a format failure (the
spent allowance committed first), with a message naming each sheet, item,
verb, lesson and the ledger's words. Refusals left after the repair never
fail the stage; apply time handles them by kind, as above. A repair turn
already spent on a format error is not spent again. A dry run does the
same, writing only to the cache.

*(Amended 2026-11-01, S-131, gate r1 fold.)* The same turn also
flags a staged case (not parked, not one the runner parks) that would leave
a `deferred` lesson whose date has passed still deferred and due: no line
on the lesson decides it or files it. Deciding lines are `route`,
`reject`, `retire`, `supersede`, `replace` (including its `also`) and a
`defer` that moves the date after now -- not a `defer` to today or
earlier, and not one the batch would skip as already applied (a `defer`
with no `until` on the day the deferral comes due, `batch.classify`;
gate r2 fold). The filing moves `rehome`/`rescope` leave the deferral
due: the lesson comes back once, in its new bucket, by design. Such a case
would apply -- a `note`, `undefer` or `revise` lands -- and rewrite the
record, a new version no run decided, so the lesson would come back every
night. Read on the record as it is now with the queue's own predicate
(`domain.is_queued`); a deferral still ahead is never flagged, and a
pending lesson is outside this check. A model that keeps the case after
the repair is not stopped.

*(Amended S-96.)* A case whose outcome is `defer` and
that the overseer asked the user about comes back to the steward when the
user answers: `overseer respond` observes the cited case with `statement:
user answered q-<slug> (ref: stmt-...)`, and the steward's reconsider input
(§3a.8) counts that observation although its `ref` is not among the case's
dependencies (a statement made afterwards cannot be). Cases that decided
anything other than `defer` do not come back on an answer.
*(Amended S-117, 2026-10-31.)* That rule holds for an ask
written without a default (an index from before this amendment). Two more
observation forms now count as reconsider inputs the same way: `ask
defaulted q-<slug>; default applied: <default> (ref: overseer-run:<run>)`,
recorded by the runner when it applies an ask's default, brings back a case
whose outcome is `defer` only, like an answer; `user answered q-<slug> after
its default was applied (ref: stmt-...)`, recorded by `overseer respond` for
an ask that carried a default, on the case the cited case's line of
successors ends at, brings that case back WHATEVER it decided, so the
user's answer can overturn what the default decided. See "Asks carry a
default" in the questions section above.

*(Amended 2026-10-16, S-88.)* A staged `kind: reconsider` case is also
checked for the predecessor apply time needs, for each lesson it names,
read as the case will be recorded: its own `supersedes`, else the one the
runner fills in from the packet's reconsider inputs (§3a.8, "When a staged
case's lessons share one predecessor case"). It is flagged when that
`supersedes` is unset or empty, or names a case a reconsider cannot
supersede for the lesson: apply time's own test,
`cases.require_reconsider_predecessor` (the case exists, passes its
freeze-hash check and covers the lesson), plus "not superseded already"
(`cases.record` refuses a second successor) -- never "some case names this
lesson". A predecessor that another case of the same stage takes first
counts as one this case cannot supersede: "takes" is named in its
`supersedes` or given by the runner's fill, "first" is the order apply time
records cases (file-name order), so the case apply time would accept is the
one left unflagged *(gate fold, 2026-10-16)*. The line names the lesson and
says "no earlier case covers it" when none does (a bare `defer` writes no
case), or names the case that does, and the staged case that takes it. The
advice says such a lesson is decided with a `kind: resolution` case, and
that lessons sharing an earlier case are decided in one `kind: reconsider`
case naming it. A reconsider case naming a pending lesson (2026-10-07) is flagged for
its status first. Before, the case passed, was recorded, and
`verbs.reconsider` refused it at apply time as `unclassified`, so the
lesson was parked for the overseer and the steward's decision was lost
(run `run-85e1b89015c0`).

*(Amended 2026-10-31, S-104.)* A ROUTED lesson that comes to the
steward as a `premise-moved` input (§3a.10.7) and that no case a reconsider
may supersede covers is decided the same way, with a `kind: resolution`
case; a `premise-extract` input is always decided with a `kind: resolution`
case that supersedes nothing and changes no placement (a lesson found false
there gets a probe that records `contradicts-claim`, which makes it a
`premise-moved` input the next night, or the case is parked; §3a.10.7). The
runner refuses every line but that one `premises set` on the lesson in a
`premise-extract` case (`steward._premise_extract_problem`). A
`premise-review` input (S-114, §3a.10.4) is decided the same way
as an extract, in a `kind: resolution` `no-action` case that supersedes
nothing; on the lesson the runner allows only one `premises` line (`set` or
`rebaseline`) and one `note` (`steward._premise_review_problem`). A `kind:
resolution` case on a `premise-moved` input (and only there) may hold, for
that routed lesson, the items a reconsider could: `replace` (narrowing
included, the one place outside a reconsider where the steward may replace a
placed lesson), `retire`, `route` (applied as `reroute`, and only while no
other case covers the lesson) and `premises`, plus a `no-action` outcome
that re-records what moved. The runner refuses those items on a routed
lesson in a `kind: resolution` case that no such input selected. A
`no-action` case on a `premise-moved` input that does not re-record every
moved written premise the lesson keeps (a `rebaseline`, or a `set` for a
premise judged by its claim, which cannot be rebaselined) is refused by name
(§3a.10.7), and so is `adopt_region` or
`restore-region` on any input but an `@intact` one for that lesson's region,
or that breaks the whole-region rule (§3a.10.7).

*(Added 2026-09-26.)* The same repair turn also carries the case writer's
own rules, run on every staged case and parked.yaml entry through
`cases.check_case_data` (the one copy `cases.record` uses): its schema, the
secret scan of every free-text field (the matched span withheld), and the
`## ` heading refusal. An evidence item the runner will drop is not a
violation, and a parked case is checked with the fields the runner sets for
it. A case still in violation after the turn is refused alone, before it is recorded, and every other case and
maintenance operation of the packet proceeds. *(Amended 2026-10-08, S-81.)* Nothing of the case is in the
ledger or dispatched. Its lessons are settled as §4.2 settles a case the preview holds back: each takes the
case's most severe action, and no disposition row names the case. The kind decides the action:
- The prepared-text secret scan catches a secret still in the case's own text: `bad-line`. The run record
  keeps only the case's lessons and the scan's rule and offsets, never the text.
- A case on, or superseding a case on, a lesson the overseer holds (§3a.8): `bad-line`, refused by the case
  writer itself for the steward.
- Any other case-writer refusal takes its kind from `batch.refusal_kind`: `unclassified` (parked now) unless a
  typed cause lies underneath.

The parked case written for such a lesson says that the steward's case and sheet are not on record. The prepared-text secret
scan runs per case (and per maintenance operation, whose payload is then not
frozen) instead of once over the packet.

**Fail-state batch 1** *(Added 2026-09-27; the fail-state audit's findings
1–8, approved by the user: "1. go.")*. A bad item costs that item, not the
unit around it:

- *Steward stage, pair by pair.* The runner's stage check judges each
  case/sheet pair on its own (its parked-reason rules, its sheet's schema,
  one item per covered lesson) and its coverage (a lesson not open in the
  packet, or covered by two pairs, is that pair's problem). An undeclared
  file is moved into `steward/quarantine/<run>/packet-NNNN/attempt-N/` in the
  cache and journaled (`stage-quarantined`); it never reaches the ledger. The
  repair turn is told the failing pairs and the uncovered lessons; a pair
  still failing after it is moved to the same directory and not applied. A
  lesson no passing pair covers is disposed `unfinished` with reason
  `not-covered`; when every other unit of the packet is settled the packet
  goes back to `unfinished`, and the next attempt briefs, checks and records
  only the lessons still open (earlier settled cases and operations stay on
  the packet). Only an unreadable declared non-pair file, a bad
  `revisions.yaml`, or no valid pair at all still fails the stage.
- *The first pass survives its repair turn.* When the first pass validates
  and a repair turn is due, the stage is copied to
  `steward/first-pass/<run>/packet-NNNN` (outside the session's writable
  directory). If the repair call fails, the stage no longer validates, or it
  flags more lines or a file the first pass had clean, the copy is put back
  (attempt row `restored_first_pass: true`, journal `repair-undone`) and goes
  ahead; what it still flags is refused case by case at apply time.
- *Model-side failures by class* (`invocation.failure_class`): `transient`
  (overloaded, 5xx, rate limit, network) is retried once within the same
  attempt after a 30 s backoff (the steward's decision call from an empty
  stage) and journaled `transient-retry`; `environment` (an unsupported model
  or Claude Code version, authentication — an expired, revoked or missing
  login included, "Failed to authenticate: OAuth session expired and could
  not be refreshed" *(2026-10-30, S-95; before it read
  `unclassified`)* — a model or binary not found, a
  refused provider) is a HOLD — the steward puts the packet's
  `attempt_count` back and stops the run, the overseer writes no failure
  note (phase B also puts coverage back) — journaled `held-environment` and
  notified once per distinct cause; `safeguard` (the API's safety
  classifier), `content` (Claude Code's own turn or spend limit) and
  `unclassified` count exactly as before. The steward's packet and attempt
  rows carry `failure_class` and, when the API gave one, `failure_tag`; the
  overseer's failure note carries `- class:` and `- tag:` lines. There is no
  fallback model: the user will accept one only as a last resort
  (2026-09-27 13:30).
- *Stray ledger paths.* The steward refuses a step only for an uncommitted
  change to a file that step commits: the run record for a manifest publish
  and for finalization, the lessons' record files for a sheet's dispatch
  (still a halt, exit 6). Any other uncommitted path is journaled
  (`unexplained-paths`) and notified once per distinct set, and never
  committed — every commit is path-scoped.
- *Overseer.* Phase B runs the case writer's rules (`cases.check_case_data`)
  on each staged decided and maintenance case as `cases.record` will see it
  (run id stamped, runner-dropped evidence gone); a failing case is dropped
  with its sheet and named (file, parked case, rule). A phase-B output file
  that does not parse as YAML costs only what it carries (2026-09-27, run
  `c2b9192b`): an unparseable case or sheet drops that pair, an unparseable
  `findings.yaml` reads as no findings, an unparseable `user-model-delta.yaml`
  as no updates; each is named by file, parse problem, line and column, never
  the model's text (the problem is cut at its first quote). At execute time a
  `cases.CaseError` refuses that case and its sheet as final refusals and the
  run goes on. An orphan `sheet-<name>.yaml` is dropped and named; a case in
  the window that cannot be classified into a coverage stratum is left out of
  coverage and named; a raise while preparing phase B's inputs or the run
  record is a counted, traced failed attempt. Each phase's time limit is
  `max(overseer.timeout_secs, 30 s × the cases it reads)` (phase A: the
  week's population; phase B: that plus the parked queue). A phase B that
  TIMED OUT after writing every required file and a sheet is checked like a
  finished one and what passes applies; any other failed phase B applies
  nothing. A validated phase A is kept in the cache
  (`overseer/phase-a/<week>/`, keyed by a hash of `population.txt`) and
  reused by the week's next attempt when that hash is unchanged; it is
  dropped once a run record is published.

**Fail-state batch 2026-09-28** *(Added 2026-09-28; the user's words, 11:54
PDT: "fix the rest of 3".)*
- *Parse errors carry no model text, steward too.* The steward's stage
  reader names a YAML parse error by the overseer's rule, through one
  shared helper (`scan.yaml_error_text`): file, parse problem cut at its
  first quote, line and column; a problem that still matches the secret
  scan becomes "not valid YAML". Any other read or parse failure is named
  by its type only. This is the text the repair turn is shown and, when no
  pair passes, the text committed as the packet's `error` and
  `failure_detail`.
- *A runner's owed host writes are recompiled without a person.* After a
  steward or overseer run (not a dry run) whose sheets applied a `route`,
  `rehome` or `rescope` item, or left one `unresolved-host`, the runner's
  `run` wrapper — after `_run` has released every lock, before the run's
  push — runs one `verbs.post_run_recompile`: `recompile(only_records=
  <those ids>)`, so only those records' own targets are compiled, and only
  a target whose bytes change is written and committed. It is journaled
  (`recompile` with `records`, `changed`, `skipped`, `warnings`; or
  `recompile-failed`) and never raises out of the run. A target it skips is
  in the run's result (`recompile_skipped`, printed by `steward run` and
  `overseer run`) and is not retried in the run; the next run that touches
  it, or a person's `recompile`, does. *A moved lesson updates both files
  (2026-09-28, follow-up 1):* before a sheet is applied, the runner notes
  the bucket each of its `rehome`/`rescope` items' records lives in
  (`verbs.move_origins`); the post-run recompile also compiles the target
  the record resolved to in the bucket it left (its routing block's
  destination, resolved from that bucket's scope), even when no record
  resolves there any more, so a line the lesson left in the old file goes
  in the same run. Only a `skill-md`, `claude-md` or `new-skill` target:
  a reference is append-only history and a hook script is not a document
  target. A move a crash separated from its run's recompile is not
  remembered. An ordinary recompile can revisit the old file only if
  another resolved record still names it.
- *A project refused a commit (OS-B9).* When the project refuses a
  lesson change, the writing verb or `recompile` records the refusal for
  the inbox (§3a.11). This includes retirements, reference entries and
  pointers, and guard scripts. The runners keep their `recompile` rows
  and send no notification. A dirty or unsound target alone supplies no
  evidence of a refused commit.
- *Overseer phase-A entries (audit finding 9).* An entry of
  `selection.yaml` that is not one string id, carries a key other than
  `id`, names a case outside the week's population or repeats one, and an
  entry of `initial-views.yaml` without exactly the view's fields, with an
  empty field, a confidence outside `clear`/`close-call`, a repeat or an
  unselected case, is dropped and named (entry number and, when it has a
  case id's shape, the id). A selected case left without a valid initial
  view is de-selected, so phase A's rule that every selected case has one
  holds. The kept files are written back to the workspace, so phase B,
  the kept phase A and coverage see the same selection. A file whose own
  shape is wrong (not a mapping, `cases` not a list, an unknown top-level
  key) still refuses the attempt.
- *Overseer phase-B pairs (audit finding 9).* Every check of one
  case/sheet pair costs that pair, named in "Refused / could not do" and
  `runner_notes` with the validator's message (the workspace path taken
  out, bounded and redacted like a failure note's detail): the successor
  or maintenance case's fields, a second successor for one case, a
  successor naming a case it may not supersede (a resolution naming a
  case that is not parked; a reconsider naming one that does not cover
  its records, is already superseded, fails its freeze hash, or was
  recorded by a person; a reconsider whose preview refuses a line; a
  `supersedes` that is not one case id — S-76),
  the sheet's schema (an unknown or missing item key, `close_call` not a
  boolean), an empty successor sheet, a caseless non-empty sheet, and
  *(S-86)* a `replace` item whose case lacks `decision.rewrite` or whose
  `records` omit a lesson it changes, and *(S-86)* a pair touching a lesson
  an open parked case holds, unless it is that case's successor (S-81).
  *(S-86, named maintenance pairs:)* a
  pair is a successor or a maintenance pair by its case's `kind`:
  `case.yaml` and every named `case-<name>.yaml` whose `kind` is
  `maintenance` take the maintenance rules (no `supersedes`, never
  parked), so the overseer may record several `kind: maintenance` cases in
  one run, each in its own named pair, beside its successors; every other
  named case is a successor (`SUCCESSOR_CASE_FIELDS`, unchanged). A pair
  is one decision, so it is dropped whole, never item by item, with one
  exception: in a resolution pair, a line whose own preview says
  would-refuse is dropped and reported and the rest of the pair stands
  (S-101, "Lesson records and the preview" above); a maintenance pair with such a line is
  dropped whole. A
  secret-scan hit in a pair's case or sheet drops that pair — nothing of
  it reaches the ledger. *(2026-09-28, follow-up 3)* A hit in
  `findings.yaml`, `user-model-delta.yaml` or `report.md` costs that
  file's contents, not the run: the runner rewrites the staged file,
  before anything reads it, to what carries nothing (`findings: []`,
  `updates: []`, or a report of the seven headings with `- none`), so the
  run has no findings (as for an unparseable file: no selected case
  counts as examined), no user-model updates, or a committed report of
  the runner's own lines only; "Refused / could not do" names the file
  and the matched rule (`<file>: withheld — the secret scan matched
  <rule>`), never the text, and the journal gets a `file-dropped` row.
  A hit in any other stage file still refuses the run. *(2026-09-28,
  follow-up 4)* A run whose decisions were dropped says so: the run
  record carries `decisions: {staged, dropped}` (the pairs phase B staged,
  and how many of them the runner dropped by pairing, the secret scan,
  parsing, the case writer or validation); when any was dropped, the
  report's "Decided in the user's stead" gets `- decisions: <kept> of
  <staged> reached the ledger; <dropped> dropped (named under Refused /
  could not do)`, and `overseer run`'s text line and
  its `--json` `status_text` read e.g. `applied (0 of 3; 3 dropped)`. The
  machine `status` value (`applied`) and its exit code are unchanged; the
  JSON also carries `decisions_staged` and `decisions_dropped`. The
  steward has no such case: a dropped steward case is counted `refused`.
  *(Added 2026-10-30, S-101.)* The record's `decisions` also
  carries `lines_dropped`: the lines taken off KEPT sheets because their
  preview said `would-refuse`. When it is above zero the report's "Decided
  in the user's stead" gets `- decisions: <n> line(s) of kept sheets were not
  applied because their preview said they would be refused (named under
  Refused / could not do)` and the journal gets a `line-dropped` row per line.
  They are not pairs, so `staged`, `dropped` and `status_text` are unchanged,
  and neither the status nor the exit code counts them.
- *Steward reconsider misfit (audit finding 10).* When `verbs.reconsider`
  refuses a reconsider case the case writer accepted (its outcome does not
  apply to the lesson's status, or the lesson is gone), that case's sheet is receipted refused and nothing of it is dispatched. The refusal takes its S-71 kind from the exception's type: the verb's status check is `status`, and a raise site that names no type is `unclassified`. Each of the case's lessons follows §4.2 with the case named, and the run goes on. *(Amended 2026-10-08.)*; before, the
  error escaped the run after the case was committed.
- *The overseer's lock through phase B (audit finding 12) is kept.* The
  run's intent (coverage written first, put back on every failure) spans
  the coverage write, the phase-B model call and the apply, and phase B's
  inputs are read under it; narrowing it would let the ledger move between
  what the model read and what the run applies. A writer that waits past
  `gitops.COMMIT_LOCK_TIMEOUT` meanwhile gets a clean refusal, or, for a
  worker batch, loses that batch's model call (its lessons stay pending
  and are analysed again) — never a lesson.
- *A `hosts.yaml` that does not load (audit finding 14)* holds only the
  mine candidates whose skill scope needs it: each is journaled
  `dropped-invalid` with its session's cursor held (as a cap drop holds
  it), so the session is read again once the file loads; the other
  candidates land. Before, the error escaped the landing loop and failed
  the whole pass after its reader call.

*(Added 2026-09-26, agenda item 24.)* No message a runner shows its model
or commits into its run record carries the text a secret scan matched: each
hit is named by its rule and offsets, the span reads `[withheld]`. This
covers a sheet line's refusal as the repair turn relays it, the sent-back
rows the next brief shows, the case results and dispositions of the run
record, the overseer's "Refused / could not do" lines, and the refusals of a
case, statement or user-model write at apply time. The one seam is
`scan.refusal_text`, which `batch` uses for every item's `detail` (in `run`
and `dry_run`) and `route --dry-run` for its `would_refuse` entries; the
errors of the case, statement and user-model writers carry the hits their
message was built from. A person running a verb by hand still sees the span.

**Every ledger commit says who made it** *(S-109)*. A commit
in the ledger (never in a host repository) ends in a trailer paragraph with
`By: <actor>`: `human` or `agent` for a command line (the shell
`settings.agent_caller` detects), `miner`, `worker`, `sweep` (the premise
sweep), `steward` or `overseer` for a job (set by the job's entry point, so a
worker auto-kicked from an agent's command line is `worker`), `policy` for the
daily host policy (S-112, 13 §4 item 5), `serve` for the
daemon outside a job. A body's own final `By:` block is kept only when it
is provably the writer's: it names the current actor (or, for the worker
and the miner, `analyst`, the trailer their routing verbs write), or,
inside a job (never in a shell), it is a sheet runner's (`steward`,
`overseer`) execution block below. Any other final block, whatever a note
or a model's text ends in, is followed by the writer's own. A command-line
`batch` runs as its shell (`human` or `agent`), so its lines record who ran
them. An agent's shell running a person-only command under the user's
standing grant (§3a.3a) writes `By: agent` and `Grant: <statement id>`,
with its reason and the user's words (`Under the user's standing grant
(<statement id>): "<words>"`) as body paragraphs; under a proved typed yes,
`By: agent` and `Proof: <transcript line>`. A final block is kept under an
authority only when it is `By: agent` (it gains the `Grant:`/`Proof:` line)
or already names that very authority. Never `By: human` for an agent's
act.

For an opted-in ordinary ledger mutation, the item's own mutation commit has
one canonical final trailer block: `By: <runner>`, `Case: <case-id>`,
`Sheet: <sheet_sha>`, `Item: <original-n>`. The manifest's full digest binds
the trusted continuation map; recovery requires exact case, digest, ordinal,
record, verb, ancestry, and committed-effect matching. The shared lookup seam
requires the final trailer block's exact identity and the pinned subject the
referenced verb writes for that record. Before a matching commit can make an
item proven and skipped, the delegated runner must additionally verify that
commit's content against the original item and its verb-specific ledger
effect. Trailer-shaped prose under a foreign subject, a matching present
status, `By:` alone, a cache SHA, an unrelated matching commit, conflicting
proof, or an intervening incompatible change proves nothing and causes
recover-or-refuse before dispatch.

An intent-backed compound mutation such as collapse adds one `ledger_effect`
proof entry to its run manifest inside the same existing transaction and
mutation commit. The manifest path is registered with `intents.add_step`
before it is changed; this is one additional registered path in the existing
intent, not an extension of the intent schema and not a separate progress
commit. A recovered commit is accepted only when it first introduces the
matching proof together with the compound ledger mutation.

Continuation reuses the original case, exact sheet bytes, short hash, full
digest, and ordinals. `batch.run` alone classifies and dispatches the
unproven suffix; it never reserializes or renumbers a remainder. Proven
successful items are skipped. A no-op, refusal, or owner-returned host
outcome is written to Application before the next dependent item dispatches;
failure of that ordered receipt checkpoint halts with the actual partial
batch result and untouched tail. A host-outcome verb (`route`, `reject`,
`retire`, `graduate`, `supersede`) that returned non-zero with the ledger's
HEAD unchanged wrote nothing — each commits its ledger leg before its host
leg — and is an ordinary refusal: receipted, and the sheet continues. One
that failed after its ledger commit landed halts the same way, with the
partial result and untouched tail, because its host obligation is
outstanding. A host result reconstructed after an
interruption names `recompile` as its source. A trailer proves only the ledger
leg and never authorizes repeating that leg or inventing a host exit code. If
`recompile` refuses an implicated target, the continuation carries that
ledger-proven item as `unresolved-host`, with the target and refusal reason.
*Amended 2026-09-27 (sweep 2, R2):* the implicated targets are the item's
record's OWN — recovery runs `recompile` narrowed to that record
(`only_records`, resolved the way `route` resolves it), never ledger-wide, so
an unrelated skipped target (a user's uncommitted edit to another skill's
SKILL.md) is not this item's host failure, and recovery rewrites no other
target; a warning naming the record itself (its target cannot be resolved,
its file cannot be read) is a refusal too. Every other stale target waits for
an ordinary `recompile`.
`batch.run` skips the ledger leg, receipts
`unresolved-host: <target>: <reason>` before anything dependent can run, and
halts with the partial result and untouched tail in `BookkeepingHalt` so the
runner can report the outstanding host obligation.

**Section 6, Later observations** — append-only; each entry has an id
(`obs-<8hex>`), a timestamp, an actor, a kind, and text, some kinds also a
reference. Kinds: `examined | presented | statement | corrected |
dependency-moved | reconsider-queued | abandoned`. A `statement` or
`dependency-moved` observation whose reference is one of the case's own
section-4 dependencies makes the CLI enqueue the case for the steward's next
nightly run (a `kind: reconsider, trigger: reconsider` case, run through
`reconsider`); the queue itself is cache, rebuildable from the observations.
A `corrected` observation says the decision was wrong or never took effect,
and brings its case back the same way, whatever its reference, with its words
whole in the steward's brief *(S-271)*: until a run has decided with
it, while the case is not superseded and the lesson can still be decided
again. A run that was stopped, dropped the lesson as held, sent it back or
gave up on it has not read it. The user's own decision is reopened only by
the user's own correction, and a line that says `human` counts as theirs only
where the commit that recorded it says so (its final block: `By: human`,
`Observation: <obs-id>`, `Words-by: human`, written from a person's terminal);
otherwise its author is unknown and it brings nothing back. An agent's shell
may not record a `corrected` observation `--by human`, and no observation's
text or reference may hold a line shaped like another observation. The page
about the user asks the same question (`cases.correction_writer`; §3a.14).
*(Amended 2026-11-01, S-132, the orchestrator's decision.)* A user's reply to a reading (`overseer respond` on an indexed reading) tells no case. It is recorded as the person's words (a statement answering `um-…@rN` as a proposition), exactly as the inbox and `statement add --answers-kind proposition` record a correction. Reopening is the overseer's phase-B judgement: the run that sees the correction in `answers.yaml` is also handed every current decision whose dependencies list that reading, at any revision and older than its selection included (`citing/<case>.md`), judges which rested on it, writes a `kind: reconsider` successor for each that did (a case selected this run may instead be sent back by a `dependency-moved` finding), and names in its report the decisions it reconsidered and why. Before, `respond` observed every case that listed the reading, or one of the statements it rests on, among its section-4 dependencies, and the steward reopened each; the overseer's 2026-11-01 run (notice `ntc-bf6e631b`) found decisions reopened that the reply could not change, and a check of the decision's `because` cannot tell a decision that mentions the reading from one that rests on it.

**Two views.** `case show --evidence-only` is **blind by default** (no
separate `--blind` flag): frontmatter reduced to exactly `case`, `opened_at`,
`actor`, `kind`, `records`, and `supersedes` (an allowlist, so
`presented`, `outcome`, `superseded_by`, `parked_for`, `parked_reason`, and any
key added later stay out unless named here — amended 2026-09-14 after a
denylist let `presented` through; `scope` is section 1's own body text, never
a frontmatter key, and stays visible there in this same blind view); sections
1, 2, and 4 only — neither the
reasoning, the verb, nor the receipts (which name the verb) reach the
reader. `case show` (no flag) is the full view, everything. The overseer
reads the evidence-only view first, by tool, so "evidence before rationale"
is a property of the CLI, not of a prompt.

**`provisional`** is derived, never stored: a case is provisional when
`actor != human` and no `presented` entry covers its decision (`covering`
∈ {`decision`, `all`}) —
`provisional = actor != "human" and not any(p.covering in ("decision",
"all") for p in presented)`. A presentation with any outcome clears it —
seen is seen; what the user said, if anything, lives in the presentation's
own `outcome` and in the statement it produced, never in the flag. A
`presented` entry is written only by the operation that actually displayed
that content, with `covering` naming what was shown: a case whose id is
merely cited in a question, a report, or a user-model entry the user was
shown is not thereby presented, and showing a system reading does not
present every case that depends on it — `overseer open` records a
presentation only for the content it printed, never for every case a
question cites:

```yaml
presented:
  - id: obs-…
    at: 2026-09-20T18:10:00Z
    to: human
    covering: decision       # one of: decision | dependencies | all
    entries: [um-…]          # user-model entries displayed with the case; each one's stored provisional flips to false
    outcome: agreed | corrected | noted | declined
    via: overseer-conversation | review-ui | teach | cli
```

**A parked case** has `kind: parked`, `outcome: parked`, `parked_for:
overseer` (always — a values call the overseer cannot settle is raised in
its own conversation with the user, never parked for a human by the
steward), a `parked_reason` from the closed set above, sections 1/2/4
filled, and section 3 holding the question and the steward's tentative
answer if any. The overseer decides it in the user's stead as a **successor
case** (`actor: overseer`, `supersedes: <parked case>`); the parked case
gets `superseded_by`. Parking never installs a standing belief.
*(Amended 2026-10-05, S-76.)* An overseer `kind: resolution` successor
supersedes only a parked case. A `kind: reconsider` successor may also
supersede a case that is NOT parked, to correct an earlier decision (one
whose line the ledger refused at apply, for instance), provided that case
covers every record the reconsider names and passes its freeze hash (what
`cases.require_reconsider_case` checks at apply time, through
`cases.require_reconsider_predecessor`), has not been superseded (what
`cases.record` refuses at apply time: a case is superseded once), and,
when it is not parked, was recorded by the steward or the overseer —
never a case a person recorded (`actor: human`), which before S-76 could
not happen because such a case is never parked; any other actor is a
per-pair drop naming it. *(Amended S-108:)* nor may the overseer
`reopen` a lesson a person rejected; it writes the corrected lesson as a new
pending one with `restate`, or asks the user a question that names the reject.
Phase B checks all of these before anything is
recorded. A reconsider whose phase-B preview (`batch.dry_run`, given the
records the reconsider covers) refuses any of its lines is dropped there
too, naming the refused line, so it never supersedes its predecessor
only to change nothing. Nothing requires the case to be one the run
selected: the case being corrected may lie outside the run's population
window.

Two reasons in that closed set are written by a runner rather than chosen by
the steward: `plain-host-committed-file`, and `attempts-exhausted` *(added
2026-09-19, S-68)*, which a runner writes when a record's decision reached
`runs.attempt_cap` attempts without ever being decided. Such a case asks the
overseer the same thing any other parked case does — decide the lesson
itself — with the recorded failure reason as its evidence rather than a
values question; what stopped the steward was the machinery, not the merits.
A third runner-only reason, `ledger-refused` *(added 2026-09-23, S-71)*, is
written when the steward decided a lesson and the ledger refused the
decision's line for a reason neither a retry nor a fresh decision can fix —
a refusal of kind `needs-person` or `unclassified`, or a second refusal of a
lesson already sent back once. The steward's model may never choose any of
the three.
One reason the model may choose, `scope-conflict`, the runner also writes
*(added 2026-10-06, S-78)*: for a case that would move a lesson the steward
has already moved, or one a person or the overseer moved last. A case the
model parked keeps its own reason.

**The index**, `<cache>/cases/index.json`, is rebuildable, not truth (a
`NOT_REPO_TRUTH` disposition): `case, opened_at, actor, kind, trigger,
outcome, records[], supersedes, superseded_by, parked_for, parked_reason,
provisional, presented_count, dependency_refs[], last_observation_at`. The
overseer samples from it and never rereads the catalogue. A row also says
whether the file passes its freeze check (`frozen_ok`) and whether no
readable header exists for it, in the file or in any commit
(`unreadable`). A row whose history git could not read is `unsettled`, and
is built again on the next read.

### 3a.3 User-statement store

```
<ledger>/user-statements.jsonl
```

Append-only JSON Lines; nothing is ever rewritten in place. A correction is
a new line naming the line it amends.

```json
{"id": "stmt-2b7e91c0",
 "at": "2026-09-12T17:47:00-07:00",
 "verbatim": "cost-sensitivity was a symptom of a broken pipeline",
 "answers": {"kind": "proposition", "ref": "um-00a3@r1", "text": "load cost dominates"},
 "source": {"message_ref": "transcript:9c1e…#L412", "surface": "conversation"},
 "scope": {"level": "user", "host": null},
 "uncertainty": "said in passing while affirming a design note",
 "recorded_by": "steward",
 "amends": null}
```

- `verbatim` is the user's words, unedited; secret-scanned on write, refused
  if it trips. `answers.text`, the question, is scanned too, and a match in it is
  replaced by `[withheld]`: the question is not the user's words, so it never
  costs them their answer *(2026-12-24)*.
- `answers.kind` ∈ `proposition | question | instruction`; `answers.ref` is
  the thing it answers (a user-model entry, a case, a record, or null).
- `source.message_ref` is `transcript:<session-id>#L<n>` (the miner's own
  grammar, for words found in a transcript) or `conversation:<obs-id>` (for
  words typed into the overseer conversation, where no transcript line
  exists at record time — `<obs-id>` is the `presented` observation the
  reply answers), or *(S-121)* `workspace:att-<12 hex>#T<n>`
  (a row the person typed into an inbox item's decision workspace, §3a.11;
  checked by rule 11 of §3a.6: the row must exist and be sealed, be
  `role: user, origin: typed` of kind `reply` or `question`, and hold the
  words; unlike a transcript, a missing or still-pending row refuses).
  Grammar: `^(transcript:.+#L\d+|conversation:obs-[0-9a-f]{8}|workspace:att-[0-9a-f]{12}#T\d+|page:you#[0-9a-f]{8})$`.
  `answers.ref` is not validated by kind, so a conflict ruling answers
  `conflict:<stmt-a>+<stmt-b>` as an `instruction` with no further form.
  Dedupe key: `(source.message_ref, verbatim)`.
  On a new write, resolve a `transcript:` ref using the ledger's configured
  `refs.transcript_roots` (the same roots as steward evidence packs). If it
  resolves, its evidence role must be `user`; any other role is refused with
  `StatementUsageError` naming the role. Exception: a `tool_result` linked by
  `tool_use_id` to an earlier assistant `AskUserQuestion` call with the same
  question texts and option labels is accepted only for a whitespace-normalized
  exact substring of a typed Other answer, a `kind: text | number` answer, an
  added `annotations.notes` field, or the freeform result `response`, excluding
  clicked labels and all other tool text.
  Case and punctuation are preserved; separate answers, notes and responses
  are never joined. For overlapping multi-select labels retain only the suffix
  left by every possible parsing of clicked-label prefixes. Notes do not
  require a string answer. UI-only question metadata may differ between call
  and result. Refuse SDK-driven results/sessions (rule 6's `promptSource: sdk`
  or an `entrypoint` starting with `sdk`), system-supplied results, calls whose
  input already has `answers` or `annotations`, and auto-resolved results with
  `afkTimeoutMs`; apply rule 10's `provenance.agent_written` to each entire
  typed field, including the herdr-send sweep, before accepting its substring.
  A refused multiple-choice result names its role and says the words were not
  typed by the user. Use refs' own line reader with strict UTF-8 validation;
  unreadable, damaged, malformed-message or corrupt-target transcripts and
  files disappearing/changing between reads produce a named
  `StatementUsageError`, never an implicit acceptance or a transcript traceback.
  A session absent at initial lookup or an out-of-range line remains accepted.
  Resolve/check evidence outside the commit lock, deferring a refusal until
  after locked deduplication: a concurrent duplicate still returns its existing
  id. An optimistic duplicate lookup is confirmed under the lock before
  skipping transcript I/O. `conversation:` refs are unaffected. Existing
  statements are never rewritten or refused on re-addition, including steward
  recovery after an owner commit.

- `scope.level` ∈ `user | project`; `scope.host` is a registered host path
  when `project`.
- `uncertainty` is the recorder's doubt about what the words *mean*, kept
  beside them, never inside them.
- `recorded_by` ∈ `human | steward | overseer | agent` — whoever captured
  the words records them, the steward included. *(S-121:)*
  `agent` is an agent's shell recording the person's words it relayed; the
  words stay the person's through the reference. An agent records a
  statement only with a `transcript:`, `conversation:` or `workspace:`
  reference, never from memory of a conversation.
- `amends` is a `stmt-…` id when this line corrects an earlier one; readers
  follow `amends` chains to the newest line.

A reading of a statement is a user-model entry (§3a.4) that cites the
statement id, or a case dependency that cites it — the statement line
itself never grows an "interpretation" field.

### 3a.3a The user's standing grant *(S-109)*

```
<ledger>/grants.jsonl
```

Append-only JSON Lines, like the statement store:

```json
{"id": "grant-1a2b3c4d", "op": "grant", "statement": "stmt-a0adc9e2",
 "verbatim": "<the user's words, copied from the statement>",
 "message_ref": "transcript:<session>#L<n>", "at": "…",
 "by": "human", "note": "<why it was recorded, or null>"}
{"id": "grant-5e6f7a8b", "op": "revoke", "grant": "grant-1a2b3c4d",
 "at": "…", "by": "agent", "note": "…"}
```

A grant is made only from a user-scoped statement of kind `proposition` or
`instruction` (never a `question`) whose `message_ref` is a transcript line
that still resolves, reads as the user's own typing (rule 10, as `statement
add` reads it) and holds the statement's words. Unlike `statement add`, a
transcript that cannot be found refuses. Which typed proposition grants
anything is not something code can read, so any statement passing these
checks qualifies; what keeps a wrong choice visible is that the words are
copied verbatim into the grant row and the `grant add` commit, printed on
every command an agent runs under it (`<command>: running under the user's
standing grant stmt-…("<words>")`) and in its `--note` refusal, and written
into every commit made under it; `grant revoke` ends it. The newest grant
no later row revokes is in force. `self-learn grant add --statement <id>`
records it (from an agent's shell only with `--note`, committed `By: agent`
and `Grant: <statement>`); `grant revoke <id>` ends it (anyone may);
`grant list` shows them. While a grant is in force, an agent's shell may run
a person-only command (`host add|remove|rebind|set-mode`, a tier-C `config
set|unset`, `skill write|rename|retire|veto`) with `--note <reason>`; without a
grant in force, or without the note, the command refuses before any lock.

### 3a.4 The user model

```
<ledger>/user-model.md
```

**Vocabulary, binding for every entry and every document describing one.**
The words "ratified", "ruled", "stated", and "contradicted" are never used.
Every entry carries `held_since` (the date held from), `because` (the
reason), `conditions` (the feed keys, §3a.5, it depends on), `status`
(`CURRENT` or `LAPSED` — a LAPSED entry carries `lapsed_at` and
`changed_condition`, naming the condition that changed, the contrary
evidence's reference, or `consolidated-into:um-…`; nothing lapses for lack
of a reply), and `source` — one of `own-words` (a verbatim quote with a
`stmt-…` reference, recorded by whoever captured it, the steward included)
or `system-reading` (the system's reading of an episode, with a case or
telemetry reference and at least one `stmt-…` it is a reading of;
`provisional: true` means only "the user has not yet seen it", the same
derivation §3a.2 states for a case). **There
is no `review_by` field and no expiry** — this is the mechanical half of
D6 (nothing lapses for silence): an entry is never deleted and never
edited into a different claim — a change is a LAPSED status with its date
and cause, or a new entry.

One Markdown file, YAML frontmatter, five containers grouping entries by
source (the grouping adds no meaning of its own):

```yaml
---
revision: 7
updated_at: 2026-09-13T21:00:00Z
updated_by: human           # human | steward | overseer | agent
---
```

| Container | Holds | Who may add | Who may mark LAPSED |
|---|---|---|---|
| `## A. From the user's own words` | `own-words` entries | human (or `agent`, an agent's shell recording as itself, S-121); steward or overseer, with a `transcript:` or `conversation:` reference | human or agent; steward or overseer, naming the changed condition or contrary evidence |
| `## B. System readings the user has seen` | `system-reading, provisional: false`; ≥1 `stmt-…` each | nobody directly — an entry moves here when a presentation record names it in `entries` (§3a.2) | steward, overseer, human, agent |
| `## C. System readings, provisional` | `system-reading, provisional: true`; ≥1 `stmt-…` each | steward; overseer, including a consolidation of two or more entries into one, with a `basis` citing the lapsed entries and their statements | steward, overseer, human, agent |
| `## D. Observed regularities` | system readings whose reference is telemetry or receipts rather than one episode; `provisional` as above; ≥1 `stmt-…` where the regularity is about a preference, else the telemetry refs alone | overseer | overseer, human, agent |
| `## F. How the user decides` *(S-253)* | distilled principles, `provisional` until seen, and principles the person reworded (`own-words`) | the distiller or the person rewording a standing principle on their page (§3a.14) | human or agent, overseer, distiller (a job needs a won case to change the person's words, §3a.16) |
| `## E. Declared conditions` | facts about the environment no probe observes (§3a.5) | human or agent; steward or overseer with an own-words reference | human or agent; steward or overseer, when the feed starts observing the key |

One entry, and the same entry after its condition clears:

```
### um-00a3 — load cost dominates          (r1)
- held_since: 2026-08-14
- because: the pipeline was misrouting lessons and the always-loaded file had no cheaper neighbour
- conditions: [report.destinations, report.reference_shelf]
- status: CURRENT
- source: system-reading; ref: <August review-model note>; statements: [stmt-…]; provisional: true

### um-00a3 — load cost dominates          (r2)
- held_since: 2026-08-14
- because: (unchanged)
- conditions: [report.destinations, report.reference_shelf]
- status: LAPSED
- lapsed_at: 2026-09-20
- changed_condition: report.destinations   (misrouting cleared; a cheaper neighbour surface exists)
- source: system-reading; ref: <August review-model note>; statements: [stmt-…]; provisional: true
```

An own-words entry:

```
### um-00b1 — cost-sensitivity was a symptom          (r1)
- held_since: 2026-09-12
- because: (the user's words) "cost-sensitivity was a symptom of a broken pipeline"
- conditions: []
- status: CURRENT
- source: own-words; ref: stmt-2b7e91c0; recorded_by: steward
```

A consolidation written by the overseer (container C's own-only-action
clause above, worked example):

```
### um-00c4 — correct-then-land          (r1)
- held_since: 2026-09-27
- because: two readings said the same thing from two episodes: fix the root cause, then land
- conditions: []
- status: CURRENT
- basis: [um-0012@r1, um-0019@r2]; statements: [stmt-…, stmt-…]
- source: system-reading; ref: case-…; provisional: true
```
with `um-0012` and `um-0019` marked `LAPSED`,
`changed_condition: consolidated-into:um-00c4`. A lapse whose changed condition or
contrary evidence is spelled that way is a consolidation, whichever field it came in, and
is held to the same rules; the id is stored without the spaces around it. A cause that is
not text, is blank or holds anything a line ends at is refused, and the run goes on. The steward and the overseer cannot end an entry that an open draft of the person's
would change, for any reason (§3a.15), nor consolidate an own-words entry, whoever
recorded it: those they end only by naming what changed or what speaks against them
*(S-276)*.

A list field of an entry (`conditions`, `statements`, `basis`) given as one
string is stored as one item, never as its characters
*(S-96; um-cea0's `basis` was written one character per
item)*. A stored `basis` of two or more one-character items reads back as one
item and is rewritten that way by the next write. *(Amended 2026-11-01, a bug
fix: the item used to be the characters joined, which lost the spaces and
commas, and a 40+ letter run trips the secret scan's high-entropy rule, so
the overseer's stage `user-model.yaml` was refused, run 5b769e3a.)* The item
is the original wording when exactly one distinct `basis` string among the
ledger's run manifests (`cases/runs/*.json`, read only, no git) matches the
characters once whitespace, commas and brackets are removed from both;
otherwise it is a plain-words placeholder naming the entry's id and the
2026-10-11 storage bug, never the joined characters. A `basis` already saved
as that join (one item of 40 or more characters with no whitespace) is looked
up the same way and replaced when exactly one original matches; otherwise it
is left as it is, since a long token may be a real reference. A manifest that
cannot be read or parsed is skipped, and a candidate holding a line break or
a heading-shaped line is never used.

`um-<4hex>` ids are stable for the life of the entry; every write that changes
the claim bumps its `r<n>` (a presentation flipping `provisional` is not a
change of claim), so "did the dependency move" is a revision comparison, not
a diff of prose.

### 3a.5 Conditions feed

A block of facts about the world *as of this run*, assembled by code and
handed to the deciding agent with its prompt — never stored as a snapshot;
a case records only the items its decision relied on, each with its
`observed_at`, so the overseer can re-observe the same key later and
compare. Importable as `conditions.feed(home) -> list[Item]`, `Item = (key,
value, observed_at, source)`.

| Source | Keys |
|---|---|
| `self-learn report --json` | `report.buckets`, `report.destinations`, `report.routed_live`, `report.open_followups`, `report.recurrence_suspects`, `report.deferred`, `report.reference_shelf`, `report.context_budget`, `report.surface_reach` |
| `self-learn status --json` | `status.total_pending`, `status.unanalyzed_total`, `status.intents_probe`, `status.intents_stopped_count` |
| `hosts.yaml` | `host.<path>.mode`, `host.<path>.claude-md` (after FW-163) |
| settings | `models.worker`, `models.miner`, `models.analyst`, `models.steward`, `models.overseer`, `sdk.max_turns.*` |
| `~/.claude/settings.json` `outputStyle` | `surface.output-style.active` — output styles are a canon surface that can already contain a lesson; self-learn reads them and never writes to them |
| user-model container E | `declared.<key>` |
| the steward's own last run — the newest COMPLETED committed run record (`cases/runs/<run_id>.json` at HEAD: its `completed_at` and `outcome`) and the live count of steward cases opened since the overseer's last run (never the cache projection, since 2026-09-22) | `steward.last_run_at`, `steward.last_run_outcome`, `steward.cases_since_overseer` |
| the overseer's own last run | `overseer.last_run_at`, `overseer.last_examined_at` |
| git | `ledger.head`, `repo.head` |

Withheld on purpose: lesson bodies (they arrive through the brief, §3a.8,
not the feed), telemetry event text (counts and ids only), transcript text
(the brief's evidence packs carry the excerpts).

**The overseer's second look (S-295).** In `health.yaml`, `catalogue_health` comes first
and starts with `open-followups`, including those opened before this week. `surface-reach`
keeps the report's counts by destination, unknowns and observation summary. Its `rows` list
only unreachable and unmeasurable placements and reachable ones with a delivery gap.
The remaining conditions in `facts.yaml` omit `report.open_followups`, `report.surface_reach`
and `report.routed_live`. Individual placements are available in `lessons/`.
The runner packs complete rows into numbered continuations (`health-002.yaml`,
`facts-002.yaml` and so on), aiming for at most 32,000 characters and 1,600 lines
per file. It names each file in the prompt. A read can still hit the token limit,
especially for a single large row. Phase B continues from the next unread line until
it reaches the end. The conditions diff still uses the full feed filtered to
`host.*` and model and capability settings.

**The steward's cut (2026-09-26).** The table above is the whole feed. The steward's
brief gets `conditions.steward_feed(home, lessons)`, which leaves out every
row no real case cited, quoted or opened (the 2026-09-20 forensic count over
26 cases): `report.destinations`, `report.open_followups`,
`report.recurrence_suspects`, every `host.<path>.head` (the git row is
emitted per registered host, not as a bare `repo.head`), every `models.*`
but `models.steward`, `sdk.max_turns.*`, `status.*`, `steward.*` (the
containment block already says when the steward last ran) and
`overseer.*`. What the steward reads:

| Rows | Rendered as |
|---|---|
| `host.<path>.mode`, `models.steward`, `surface.output-style.active`, `declared.<key>`, `ledger.head` | one table, `key \| value \| observed_at \| source` |
| `report.buckets`, `report.deferred`, `report.reference_shelf`, `report.context_budget` | each a sub-block after the table, headed `cond:report.<name>@<observed_at>` (the citation), its value as YAML (keys sorted, one scalar-only collection per line, never wrapped) |
| `report.routed_live` | the same, SLICED to the records in the buckets — `(scope, name)` — of this run's lessons, plus every record a lesson's record names (its `supersedes`, `superseded_by`, `contradicts`; since 2026-09-27, §3a.8, no longer any `lrn-` id in an analyst proposal) |
| `report.surface_reach` | the same, its `rows` SLICED to the scopes this run's lessons can route to (their own bucket, every project bucket whose host is an ancestor of theirs, the user bucket) plus named records; its counts stay the whole machine's |

**S-294, 2026-12-26.** For a run, the steward instead gets whole-machine
counts for `report.routed_live` and `report.surface_reach`, plus the rows
for its lessons, records they name (including body mentions) and placements
whose reach is broken or unknown. In `report.context_budget` it gets the
aggregates, a count of the skills whose descriptions exceed the soft
limit, the crowded scopes without their topic lists and pairs, and the
rest of the budget in full. Each of these sources gives the size of
`conditions-full.md` and directs the steward to search by lesson id or
read only the section it needs. The file holds the three complete tables
with the same citations. Each row starts with the lesson id and state
where present. Lines fit within the search result limit of 500 characters.
Before each packet the runner restores the file beside `brief-shared.md`
in the session's working directory from the same snapshot.
If selection fails the brief carries the tables whole with the reason.
Standalone previews without a file keep the slices described above.

A slice states its rule in the sub-block's `# source:` line. The slice is
computed once per run over EVERY lesson of the run, not one packet's, so
all of a run's packets read the same block; when the lessons cannot be
resolved, both sections go whole and the source line says why.

**The brief's two parts (2026-09-26).** The steward's brief is the seven
blocks of the steward interface §4.1, evidence first, sent in two
parts so that a run's later calls read the first from Claude Code's prompt
cache (measured 2026-09-20: shared text in the APPENDED system prompt,
per-call text in the user message, `exclude_dynamic_sections` on).

| §4.1 order | Part | Sent as |
|---|---|---|
| 2 `method`, 4 `conditions`, 7 `output_contract` | shared: byte-identical for every packet of one run — no packet number, stage path, run id or per-packet time (`observed_at` is the run's one snapshot) | the appended system prompt, from the file `brief-shared.md` in the run's cache stage (`--append-system-prompt-file`: an argument fails at 131,072 bytes), rewritten from the same bytes before every call |
| 1 `containment`, 3 `user_model`, (`sent_back`), 5 `open_cases`, 6 `briefs` | per packet | the user message; also written to `packet-NNNN.md` |

The model reads the shared part first (method, conditions, output
contract), then the packet's own part; each part keeps §4.1's relative
order. Since 2026-09-27 (§3a.8) the briefs carry no analyst advice: each is
the lesson, its code-built evidence pack, the closest existing lessons and
its batch links.
The repair round is a new session with the same file and flag. Each
`attempts` row of a steward packet (decision and repair) carries `usage`:
`first_response` and `session`, each with `cache_read_input_tokens`,
`cache_creation_input_tokens` and `input_tokens` as the SDK reported them —
the first response's counts say whether the shared part came from cache;
the session's are Claude Code's totals. The row has no `usage` when the
backend reported none.
Since 2026-09-28 each such row also carries `session`: the copy the seam
kept of that session's Claude Code transcript (`13-hosting-and-separation.md`
§6) — `session_id`, `path` (relative to the cache directory), `bytes`,
`entries` (transcript entries by `type`), `assistant_blocks` (assistant
content blocks by block `type`) and, when the session ran subagents,
`subagent_files`/`subagent_bytes`; or `session_id` and an `error` when no
copy could be made. A transient retry's first call carries its own under
`transient_retry.session`. The overseer's run record carries the same rows
as `sessions`, one per model session, each tagged with its `phase`, when the
run gets as far as writing a run record; an attempt that fails before that
has them in its journal lines only (`phase-a-returned`, `phase-b-returned`,
`transient-retry`). Counts only, never text; no row when
`sdk.capture_sessions` is off.

**Which model answered.** A model setting names a family, so what was asked
for no longer says what ran. A record of a model call therefore carries
`models`: `{asked, answered}`, `asked` the model the request was made with
and `answered` the distinct ids the replies named, in the order seen. It is
on each steward `attempts` row (and its `transient_retry`), on the row that
closes an attempt in the steward's journal (over its calls), on the overseer's
`phase-a-returned`, `phase-s-returned`, `phase-b-returned` and
`transient-retry` journal rows, on the mine's journal row (over the run's
calls) and each `calls/<session>.json` of its run folder (12), and on the
rows of `<cache>/lesson-titles/journal.jsonl` and
`<cache>/portrait/journal.jsonl`. There is no field when no reply named a
model, and none on rows written before it existed.

### 3a.6 Transcript refs (the checked pointer)

*(Added 2026-09-26, U1 of the pipeline redesign; code `refs.py`.)* The
contract the new miner and the steward write evidence pointers to. A
**ref** names one entry of one Claude Code session transcript. It is built
by code from the transcript, never typed by a model, and every field comes
from the entry itself.

| Field | Meaning |
|---|---|
| `session` | the session id (the file's stem) |
| `project_dir` | the folder under a transcript root that holds the file (e.g. a worktree folder `<repo folder>--claude-worktrees-<name>`) |
| `line` | 1-based line of the entry in the session file (or in `subagent_file`) |
| `uuid` | the entry's own `uuid`; absent on bookkeeping rows |
| `entry_ts` | the entry's own `timestamp` — never the time a tool read it |
| `cwd` | the entry's `cwd` |
| `role` | `user` \| `assistant` \| `tool_result` \| `relay` \| `subagent` \| `agent` (below) |
| `subagent_file` | optional; `subagents/agent-<id>.jsonl`, relative to `<project_dir>/<session>/` |

A ref serialises to a plain mapping with exactly these keys
(`subagent_file` only when set). Its legacy form is
`transcript:<session>#L<line>`.

**Line numbering (2026-10-24).** `#L<n>` and `Ref.line` count LF (`\n`)
boundaries only, starting at one, as `grep -n` does. CRLF is accepted (the
CR is JSON whitespace); bare CR, U+0085, U+2028 and U+2029 never add a row.
Readers retain a final unterminated row; the miner consumes only terminated
rows. This applies to subagent files as well as main transcripts.

**Following old citations.** Stored history is never rewritten. A supplied
entry UUID remains authoritative, including across transcript copies. Without
a UUID, confirm the newline-numbered row using the stored quote (a statement's
`verbatim`, a lesson's `evidence[].quote`, or a case's evidence quote). If it
does not match, map the old Python `splitlines()` position to its containing
physical row and follow that row only if the quote matches there. Matching
uses the existing exact/normalised quote comparison. If both match, prefer
the newline row; if neither matches or no quote is stored, use newline
numbering (an absent row remains unresolvable). Excerpts, entry text and quote
checks follow stored structured refs by UUID too. `role_of` classifies the
selected entry; it does not itself accept or resolve citations.

The selected transcript copy travels with the resolved row during a read,
including the steward pack's check and excerpt. This file path is transient;
it is not part of the serialized ref. Following fills the selected row's UUID
even when its line number stays unchanged. A supplied UUID absent from the
available copies is unresolvable: entry text, excerpts and quote checks never
substitute a line or quote match for it. `locate` requires the numbered row to
exist; `follow` relocates historical refs first, including those past EOF.

Fresh model pointers from the session engine's LF-numbered spine do not use
the old-count fallback (`check_quote(stored=False)`). A quote found on another
row is a moved quote, subject to the speaker and judged-range checks. It can
never be recorded as `exact` on the originally cited row. Steward evidence
uses `verbatim` when `quote` is null or blank; fire packs follow the event's
`moment` UUID, since fire events do not carry a quote. Without a `moment`,
fire packs use the same event-origin index as miner landing: an unmarked
event has an old `splitlines()` position, while `line_format: newline-v1`
keeps its LF position. Translation is read-only and uses the pack's roots.

**Transcript roots.** Registry setting `refs.transcript_roots`
(`SELF_LEARN_TRANSCRIPT_ROOTS`, `config.yaml` `refs.transcript_roots`),
`os.pathsep`-separated, each entry `~`-expanded at run time. Default: the
live projects folder, then the archive of hardlinked top-level session
files that outlive Claude Code's cleanup (`~/.claude/projects`,
`~/.claude/archive/sessions`); both use the same folder names.

**Resolving.** From a session id plus a line and/or a uuid, every project
folder under every root is searched; the same id can sit in several
folders (a one-line stub beside the real file, hardlinked copies). Ranking:
holds the uuid at that line > holds the uuid > has that many lines (a
stub shorter than the line is never chosen) > more lines > larger file >
earlier root > path. With a uuid the ref is the entry carrying it. A uuid
no top-level copy holds is looked for in the session's subagent files.

**Entry text** — the one definition every check and excerpt uses: the
message's text blocks (or string content), each tool result's text, each
tool call as its name and the string values of its input, an attachment's
`prompt`/`content`/`stdout`/`stderr`/`snippet`/`text`, a `system` row's
`content`. Thinking blocks, images and bookkeeping rows carry none.

**Role**, first rule that matches, with the field it reads:

1. file under `<session>/subagents/`, or `isSidechain: true` → `subagent`;
2. `type: assistant` → `assistant`;
3. `type: user` with a `tool_result` content block → `tool_result`;
4. `type: user` with `isMeta` or `isCompactSummary` true → `relay`;
5. `type: user` with an `origin` object: `origin.kind: human` → `user`; any
   other kind (`task-notification`, `peer`, `coordinator`, `channel`, …) → `relay`;
6. `type: user`, no `origin`, `promptSource` `system` or `sdk`, or an
   `entrypoint` starting with `sdk` → `relay` (shared SDK marker check);
7. `type: user`, no `origin`, text starting with a harness envelope
   (`<local-command-stdout>`, `<local-command-stderr>`, `<bash-stdout>`,
   `<bash-stderr>`, `<task-notification>`, `<system-reminder>`,
   `[Request interrupted`) → `relay`;
7a. `type: user`, no `origin` object, exactly one text block (or string
   content), with the exact first line
   `[compact-provenance note: written by a mod, not typed by the user]`
   → `relay`. The mod appends this as a separate message, marker first.
   No leading whitespace is stripped; a mid-text quotation, extra text on
   the marker line, or a mixed-block message does not match. The digest
   miner omits matching notes entirely, before checking its halts;
8. any other `type: user` text row → `user` (the miner's structural rule;
   older transcripts carry no `origin`, and slash commands and `!` inputs
   the person typed land here);
9. `type: attachment` with `attachment.type: queued_command` and
   `attachment.origin.kind: human` → `user`; every other attachment,
   `system` row and bookkeeping row → `relay`;
10. *(S-90, 2026-10-19)* a turn rules 5, 8 or 9 call `user` → `agent` when
   an agent wrote it (`provenance.agent_written`). Text another agent types
   into a session's terminal (herdr typing an orchestrator's brief into a
   worker's pane) carries `origin.kind: human`, `promptSource: typed`,
   field for field the same as the person typing (measured 2026-09-26 and
   2026-10-19), so only these signs tell them apart:
   - **tagged**: the whole text, after at most one `<pasted_content …>`
     wrapper, is one `<agent-message>…</agent-message>` element (agents
     tag what they send through herdr since 2026-10-19; a person who
     writes beside a pasted agent message is not tagged);
   - **delivered by hc** *(W-397, 2026-11-22)*: the whole text, after at
     most one `<pasted_content …>` wrapper, is one element herdr-core's
     `hc` writes, whatever it holds: it opens with `<hc>` or with `<hc`
     followed only by `name="value"` attributes (hc 0.1.22 writes `from`
     and `reach`), ends with `</hc>`, and that first tag is not closed
     before the final `</hc>`. Opening and closing `hc` tags inside it
     are counted, nested ones balance, and tags inside a backtick code
     span or fence are not counted, so a brief that quotes the tag still
     matches. When the inner text holds a `</hc>` followed anywhere later
     by an opening `hc` tag, no tag is treated as code and every tag is
     counted, since backtick spans could bridge two elements.
     Measured 2026-11-22 on hc 0.1.22 in isolated cores: hc adds the
     element when the command that sends or launches runs inside a
     terminal whose program has reported an agent status, a nested shell
     there included. It wraps a send (`<hc from="t1 lead">…</hc>`), a
     template launch's first message (`<hc from="t1 lead" reach="hc send
     t1 when done or stuck">…</hc>`), and writes its own note to a parent
     when a child exits, is blocked or errs (`<hc>t3 kid-exit exited (exit
     3). Read: hc read t3</hc>`; a child reporting `done` produced none).
     A send or template launch from outside any terminal or from a plain
     program's terminal arrives bare; its own `<agent-message>` tag or the
     sent sign is what marks it. Because hc wraps by terminal and not by
     author, **the person's own hc send stays `user`**: when the caller
     passes the sends, an `hc` element is not `agent` if a command the
     person ran themselves in another session in the same window (a
     Claude Code `!` command, recorded as a `type: user` row whose whole
     text is `<bash-input>COMMAND</bash-input>`) mentions herdr or runs
     `hc send`/`hc run` and holds the element's inner text by the sent
     sign's rules (folded, a short text as one quoted argument, a
     file-backed TEXT argument equal to it), unless the inner text is
     itself tagged by this rule (the person relayed an agent's message or
     an hc report, which stays `agent`). Such commands are read only for
     this exception, never as an agent's send. A person who pastes two
     hc deliveries with their own words between them closes the first
     element before the end and is not tagged; a person whose unfinished
     draft hc's delivery lands in keeps their words outside the element
     and is not tagged;
   - **an accepted suggestion**: `promptSource: suggestion_accepted`;
   - **sent**, read only when the caller passes the sends
     (`refs.sent_index`, `provenance.sweep`): another session made a tool
     call whose text mentions herdr, or calls herdr-core's `hc send` or
     `hc run` (a word `hc`, optionally followed by `--json`, then `send`
     or `run`, as shell words or as a JSON argv list; W-397), at most 30
     minutes before the turn
     (5 seconds after, for clock skew), and that text, with quoting and
     escapes folded away, holds the turn's whole text; a turn under 40
     folded characters must sit in it as one quoted argument. Sends are
     read from every `*.jsonl` under the transcript roots (subagent files
     included) and from sibling harness stores derived from a
     `.claude/projects` root: Codex (`<home>/.codex/sessions`), Hermes
     (`<home>/.hermes/state.db`, assistant `terminal` tool calls), agy
     (`<home>/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript_full.jsonl`,
     planner `run_command` calls), and pi (`<home>/.pi/agent/sessions`,
     assistant `bash` calls). Their recorded call timestamps apply the same
     window. Hermes is opened read-only; raw sends are cached against both the
     database and WAL files (mtime, ctime, size and file identity), so WAL-only changes invalidate
     the cache.
     *(S-163, 2026-11-23)* **What a `*.jsonl` store's sweep costs, and the file
     that keeps it.** Each transcript line is first tested for the bytes
     `herdr`, then for `hc` followed by whitespace (as a byte, or as JSON
     stores a tab or newline: `\t`, `\n`, `\r`) or a closing quote (escaped or
     not), which every `hc send`/`hc run` call holds; only a line that passes
     is tested against the full call pattern, in both spellings of that
     whitespace, and parsed. The second
     test exists because the full pattern can begin at any quote and ran at 40
     MB/s where the byte tests run at 1 GB/s. What each transcript yielded is
     kept in memory for the process and in one file,
     `${XDG_CACHE_HOME:-~/.cache}/self-learn/provenance/sends.json` (mode 0600,
     in a directory this code creates 0700: it holds what the transcripts hold, namely the text
     agents sent each other, the bodies of the FILEs those sends named, up to
     1 MiB each, the commands the person ran with `!` that send, and the paths
     and session ids of all of them). An entry is used only when the
     transcript's device, inode, size, mtime and ctime are unchanged and so is the fingerprint of
     every FILE its sends named (below); a transcript one of whose FILEs
     passed every test and then could not be opened, read, or examined again
     after the read is never written
     to the file, since that fault leaves no trace in a fingerprint and would
     otherwise make an agent's brief read as the person's words in every later
     process. The whole file is ignored unless it carries the SHA-256 of the
     module that wrote it together with the interpreter's version, taken when
     the module was imported, so a change to the parsing code starts it over.
     One process lock protects entries and publication. A second lock serialises
     saves, so readers can parse transcripts while a writer encodes a snapshot.
     A successful save removes abandoned temporary files older than ten minutes.
     A malformed row or filename discards the saved index. The host packet
     reader uses validated RAM entries and a read-only snapshot, and parses
     misses into RAM. It never writes the saved index. The packet command
     and the nightly miner checkpoint their own entries every five seconds and
     at the end of the outer saving block. A full reader skips publication
     after an index I/O error. Two full-mode processes can replace each other's
     snapshots. Every reused row is validated, so a lost row costs a reparse.
     A complete enumeration retires absent RAM entries under that root. A
     missing root retires its RAM entries too. A failed listing preserves them.
     Changing `provenance.disk_cache` (bool, default on, tier A,
     `SELF_LEARN_PROVENANCE_DISK_CACHE`) in either direction starts cold.
     While off, sweeps use RAM only. On re-enable they load the file afresh.
     `provenance.forget()` clears local caches and removes the file. External
     unlink does not coordinate full-mode writers or clear independent parses.
     `resolve`, `check_quote` and `excerpt` pass the sends of the roots they read.
   - **file-backed send** (the same sent sign): a whole double-quoted
     `"$(cat FILE)"`, `"$(cat -- FILE)"` or `"$(< FILE)"` TEXT argument to
     `herdr [--session NAME] agent prompt TARGET` or `pane send-text TARGET`
     may supply the text, and so may the TEXT argument of
     `hc [--json] send [OPTIONS] TARGET TEXT` (options `--if` and
     `--timeout` take a value) and the last argument of
     `hc [--json] run [OPTIONS] PROGRAM … TASK` when at least one program
     word comes before it (options `--name`, `--cwd`, `--on`, `--label`,
     `--parent`, `--timeout` take a value; the first word that is not an
     option starts the program). FILE is one literal path (shell quotes allowed),
     resolved against the call's recorded absolute cwd for relative paths;
     any possible directory-changing command token anywhere in the call makes
     relative paths ineligible. Hermes requires an explicit absolute `workdir`
     in the call arguments; its mutable session cwd is never used.
     No shell execution, variable expansion, glob expansion, stdin assumption
     or inference from a file read elsewhere in the call. Only regular UTF-8
     files at most 1 MiB whose mtime and ctime are both no later than the call
     are read; missing, newer, unreadable or changing files contribute nothing.
     NUL and lone-surrogate filenames/directories are rejected before path
     construction; malformed rows or stores are isolated so unrelated sends
     remain available. The turn's whole
     folded text must equal the file's whole folded text, including for short
     turns. JSONL cache hits validate every referenced file's stat fingerprint
     (including missing files); changing a brief invalidates its sender entry.

   An `agent` turn is context around a moment, never the person's own
   words. Not covered: variable-built paths, shell wrappers or transformations,
   unavailable or modified historical briefs, and unrecognised harness formats;
   an `hc` element whose own prose holds an unbalanced `hc` tag outside
   backtick code (a bare `</hc>` reads as closing it early, a bare opening tag
   leaves it unclosed, so the turn stays `user` unless the sent sign finds it); `hc` called through another name or an alias; and
   `herdr-app do … --task` file substitutions (its inline text is a herdr
   mention and is read); and a person's own hc send run from inside an
   agent's terminal by any route other than a Claude Code `!` command
   (another harness's shell escape, a script the person starts there) or
   read by a caller that passes no sends: its element reads as `agent`; a
   brief that quotes a closing `</hc>` before an opening `hc` tag, even in
   backticks (every tag counts then, so it reads as closed early); and a
   `!` command an agent typed into a Claude Code pane through a channel that
   adds no wrapper, which is recorded like the person's own.
11. *(S-121, attention round 2026-10-31c)* A workspace row
   is the person's typing exactly when self-learn's UI recorded it with
   `role: user, origin: typed`. `clicked`, `draft-accepted`, `draft-edited`
   and `ran-sudo` rows are the person's acts, never their words. A `relayed`
   row points at the transcript line that holds the words, and the statement
   cites that line, not the row.

Rules 3 and 8 are the miner's structural split. Since S-90 the live miner
labels every user text turn of its digest by this rule (12 §Phase 1).

**Quote check outcomes**, tried in this order:

| Outcome | Meaning | Ref returned |
|---|---|---|
| `exact` | verbatim substring of the ref's entry text | the ref |
| `normalised` | substring after folding both sides: curly single quotes and primes → `'`, curly double quotes → `"`, the dash family (U+2010–U+2015, U+2212) → `-`, every backtick and asterisk deleted, whitespace runs → one space, case folded | the ref |
| `nearby` | in another entry of the same file within 40 lines | corrected (nearest) |
| `elsewhere_in_file` | in another entry of the same file, farther away | corrected (nearest) |
| `stitched` | contains `…` or `...`, and every piece between them that has a letter or digit occurs separately in the file | the ref, plus each piece's ref |
| `other_session` | in a `user`, `agent` or `assistant` entry of another session file of the ref's project family | that entry |
| `not_found` | none of the above | the ref |

The project family is the ref's folder name up to `--claude-worktrees-`:
the repository's folder and all its worktree folders, under every root.
At most 200 other session files are searched (configurable per call),
nearest in modification time to `entry_ts` first. Tool results and relays
in other sessions do not count: a later session that reads a record or a
transcript back echoes the quote as a tool result. Nothing in a verdict
carries transcript or quote text.

**Same moment.** A resumed or forked session file copies entries with
their `uuid`; two refs with the same uuid are one moment and count once.
Refs without a uuid are never the same moment.

**Excerpt.** The ref's entry and up to K entries with text before and after
it, in file order, each with its ref; each text redacted by the secret
scan's `redact`, then clipped. For a long cited entry with a supplied
quote found literally or with the usual folding, centre the window on
the passage and mark clipped ends. Otherwise keep the head and tail.
Drop the entries farthest from the ref first until the total fits the
character limit. Every text this module returns passes the secret scan's `redact`.

### 3a.7 The lesson index and related lessons

*(Added 2026-09-26, U2 of the pipeline redesign; code `index/`.)* A search
index over every record, and the rule that says which lessons are related
and how the steward's batches are cut. Code only in U2: the steward does
not read it yet (U3 wires it in).

**Where.** One SQLite file in the cache, `<cache>/index/lessons.sqlite`
(`13-hosting-and-separation.md` §6) — never in the ledger. Deleting it
loses nothing a rebuild cannot recreate.

**What.** One row per record, every status (`pending/` and `resolved/`
under every bucket): its id, its bucket `(scope, name)`, its status, the
sha256 of its index text, and the session ids and entry uuids its evidence
names. The **index text** is the record's `Trigger` + `Instruction`
(behavior) or `Fact` + `Context` (knowledge), then each evidence `quote`,
one per line, passed through the secret scan's `redact` (the text is sent
to an outside embedding API). Beside it: an FTS5 word index over the text
(porter stemming, OR semantics, BM25) and embedding vectors keyed by
`(id, model)` with the text hash each was made from.

**Long embedding inputs (S-306).** Gemini Embedding 2 accepts 8,192 tokens.
The batch total cannot identify an overlong item. Set
`embedContentConfig.autoTruncate` to false for every request. Count inputs
whose usage leaves truncation unknown separately from known overruns.
Account for the response but reject its vectors if a reported count proves
an overrun. The client refuses raw inputs above 8,000 UTF-8 bytes, leaving
room for the document or query instruction. No token-count request is needed.

All callers split after redaction, checking for held keys before cutting.
Prefer newlines, then spaces, then a complete Unicode character. Skip blank
parts and send each remaining part with its own instruction, up to 100 per
batch. Where one vector represents the text, weight each part by its UTF-8
byte length and scale the sum to unit length, leaving a zero sum at zero.
Rule flags compare parts separately (12 §13.2). For index text over the byte
bound, prefix the bytes being hashed with `parts-v1` and a zero byte. The next
build replaces potentially incomplete vectors and retains ordinary ones.

**Incremental.** A build re-embeds only a record whose text hash changed or
that has no vector from the current model; it drops every row of a record
that no longer exists. Each vector records its model
(`gemini-embedding-2@3072/i1` today — width and instruction template are
part of the name). A model change re-embeds everything, the old model's
vectors are deleted only once the new model covers every record, and no
comparison ever mixes two models.

**Degradation.** The key is read from the environment only:
`SELF_LEARN_GEMINI_API_KEY`, then `GEMINI_API_KEY` (for the host service,
from its optional environment file, doc 13 §6). With no key, with
`SELF_LEARN_EMBED_PROVIDER=none`, or with the API failing, a build still
succeeds: the index is `lexical-only`, and `mode_reason` says why. The
index is `hybrid` only when every record has a current vector from the
index's model; a stored vector needs no key to be read.

**Related.** Two records are related when

1. **same session** — their evidence names a session id in common (from a
   §3a.6 ref, a `session:` field, or a legacy `origin:
   transcript:<session>#L<n>`), or an entry uuid in common (the same moment
   copied into a resumed or forked session file, §3a.6); or
2. **same bucket and close in meaning** — the same bucket `(scope, name)`,
   never the name alone (skill `x` and project `x` are different buckets),
   AND a similarity at or above the threshold.

User, 2026-09-26 18:13: "yes, lessons from the same project but different
sessions count as related. maybe this is where we leverage embeddings to
get real semantic similarity between lessons." **The basis is decided per
pair** (orchestrator review 2026-09-26: one missing vector must not drop a
whole grouping to words): when both records have a current vector from the
index's model (made from their present text) and a cosine threshold is
measured for that model, the pair's similarity is the cosine of the two
vectors, compared with the cosine threshold; otherwise it is **lexical
similarity** — how well record A's words retrieve record B by BM25,
relative to how well they retrieve A itself (1.0 = as well), averaged over
both directions — compared with the lexical threshold. A score is never
compared with the other scale's threshold, and each relation records the
basis it used. *(Our reading of the build brief's "the hybrid rank when
lexical-only", accepted by the orchestrator: a score per pair, so one
threshold decides, rather than a rank position that depends on how many
records a bucket holds.)*

**Thresholds, measured 2026-09-26** over the live ledger (212 records,
22,366 pairs, one embedding pass):

| | cosine (gemini-embedding-2@3072/i1) | lexical |
|---|---|---|
| same bucket, no shared session, not a replacement pair (6,875) | median 0.641, p95 0.743, p99 0.795 | median 0.050, p95 0.141, p99 0.225 |
| replacement pairs, `supersedes`/`superseded_by` (13) | 0.760–0.985, median 0.899 | 0.207–0.905 |
| same session (295) | median 0.658, p95 0.765 | median 0.057 |
| different buckets (15,308) | median 0.614, p95 0.689 | median 0.038 |
| **threshold** | **0.75** | **0.16** |

Cosine 0.75 sits just above the same-bucket 95th percentile, keeps all 13
replacement pairs, and relates 282 of 7,058 same-bucket pairs (4%). Pairs
read at 0.75–0.80 shared a concrete subject; pairs at 0.70–0.715 shared
only a genre. Lexical 0.16 is the value that best reproduces the cosine
decision on same-bucket pairs (precision 0.70, recall 0.64) and keeps all
13 replacement pairs. Lessons from one session are not close in meaning
(median cosine near the background), which is why session is its own rule.
A model with no measured threshold uses the lexical basis and says so.
The worktree folders of one repository are separate project buckets today;
whether they should count as one project is left to U3.

**Groups for the steward.** The user, 2026-09-20: "3-4 lessons that all
trace back to the same session log can and maybe should be batched
together for 1 steward. the absolute maximum should be 10 … the maximum
number of unrelated lessons a given agent should parse is 5." A group
holds at most 10 records, and at most 5 of them related to no other member.
Connected pieces of the relatedness graph stay together; a piece over 10 is
split along its edges (seed with the lowest id, then add the member with the
most edges into the chunk). Pieces are packed first-fit, largest first;
the unrelated records then fill groups up to both caps. Same input, same
groups: ids are de-duplicated and sorted, and every tie breaks on id. A
grouping reports `basis_counts` (how many same-bucket pairs were compared
on each scale) and `basis`: `cosine` or `lexical` when every compared pair
used that scale, `mixed` when both occur, `none` when no two records shared
a bucket.

**Inspection.** `self-learn index status|build|related <id>|groups`
(`--json` on each). `build` writes only the cache (`--no-embed`: word
index only). `status --json` carries the dashboard's data points:
`records`, `by_status`, `buckets`, `mode`, `mode_reason`, `model`,
`vectors` (current, missing), `last_build_at`, `last_build` (the last
build's counts and error), `stale` (records not indexed, changed or gone
since the last build), `key_present` (whether a key is in this
process's environment — never the key) and `similarity` (`basis`,
`cosine_ready` — records with a current vector usable for cosine —
`lexical_only`, and both thresholds). `groups` groups the queued
records (pending, deferred hidden) as the steward would read them.

### 3a.8 What the steward reads

*(Added 2026-09-27, U3a of the pipeline redesign; code `steward_inputs.py`,
`steward.py`, `steward_prompt.py`.)* The user, 2026-09-26: the pipeline is
"a series of builders … miner finds lesson material > steward builds
lessons > overseer builds a coherent system out of those lessons"; on
retiring the analyst, "basically, i think i agree with you"; on the
audit's two options for suspected violations, "do both a and b", (b) being
that the suspected rule violations the miner records go to the steward.
The evidence: `misc/miner-output-audit-2026-09-26/REPORT.md` (untracked) —
the steward read only the analyst's card, which carried no session or line,
re-derived what the miner knew (117 record-file reads and 94 transcript
calls over 9 runs), and approved a lesson on a verification the transcript
contradicts; `suspected-violation` fires reached no consumer.

**Inputs.** A run selects three kinds of input, each a row of the run
record's `inputs` with a `kind` *(five since S-104, 2026-10-31:
`premise-moved` and `premise-extract` are defined in §3a.10.7; six since
S-114: `premise-review`, §3a.10.4 and §3a.10.7)*:

| `kind` | What | Identity (`version`) |
|---|---|---|
| `lesson` | a queued record (pending, not deferred) whose version no committed run has decided — **with or without an analyst proposal**; and, before its date, a record the user deferred with a note of their own that no run has used *(S-271)*. A row whose deferral carries a note names that commit in `deferral`; the note is used once a run ends the row `applied`, `parked`, `refused` or `overtaken`, and stays that run's while it is open | the record file's committed blob; `legacy_version` carries the proposal file's blob when there is one |
| `reconsider` | a record a later observation brought back; `corrections` holds the `corrected` observations it was handed, whole, used on the same rule as `deferral` *(S-271)* | `observation:<obs-id>` |
| `suspected-violation` | a ROUTED record that unhandled `fire` events with outcome `suspected-violation` name (a legacy `violated` reads as it, §4.3 of `11-telemetry-and-lifecycle.md`); the row carries the events (`nonce`, `ts`, `outcome`, `origin`, optional `presence`, optional `moment`, optional `line_format`). Also a ROUTED record whose occasions say it has to change (S-263, below) | `fires:<nonce>,<nonce>…`, sorted |

For `fire` and `recurrence-suspect` event payloads, `moment` is the cited
entry UUID, emitted by session landing when available. `line_format:
newline-v1` identifies LF-numbered origins; both engines' new event writers
and the legacy-fire-to-suspect bridge write it. An event with neither a
`moment` nor this marker is an old `splitlines()` position. The shared
event-origin index translates it only in transcripts whose counts differ;
a supplied `moment` takes precedence. Existing events remain unchanged
(doc 12 Phase 0; doc 11 §4.3).

A record edited after selection is a new version. A move is such an edit
*(2026-10-06, S-78)*: its `moved` history entry makes the lesson a new
version, decided afresh in its new bucket. An `applied` disposition whose
case moved the lesson (a `rehome` or `rescope` item for it) is not a
decision either, which is what brings back a lesson moved before moves
wrote that entry. A proposal written or
rewritten beside it changes nothing. Every run record written before this
change keyed its dispositions by the proposal blob: a lesson whose
`legacy_version` a committed run applied, parked or abandoned is still
decided, and a `returned` row under it still shows the lesson as sent back.
A `refused` row under the legacy version is NOT carried over: a refusal is
the machinery refusing a write, not a judgment on the lesson (orchestrator
review 2026-09-27: two live lessons were refused over the secret-scan false
positive fixed on 2026-09-26 and could never be offered again). Such a
lesson gets one fresh attempt under the record identity; a refusal there is
terminal, as every refusal was before. *(2026-10-30, S-95.)* A
deferral is not a decision either, under either identity: an `applied`
disposition whose case deferred the lesson (a `defer` item for it) is
skipped when the eligible lessons are read, so a lesson the steward deferred
is selected again once `deferred_until` passes, with no manual `undefer`.
Under the record identity the deferral already made a new version; under the
legacy proposal identity it did not (the proposal is untouched), so such a
lesson stayed decided for ever (live: `lrn-f55e9e47`, `lrn-e92861b2`,
deferred by `run-3dfa8bebd36b` on 2026-09-22). The suspected-violation
inputs read decisions as before. An event is **handled**
when a record's `recurrences[]` or `dismissed_suspects[]` holds its nonce;
handled events are dropped before the version is taken, so a new fire about
the same record is a new input carrying only itself, and a run that decided
an input's events (applied, parked, refused, abandoned) is never offered
them again. A record is in at most one input per run (reconsider first, then lesson, then suspected violation;
since S-104, then premise-moved, then premise-extract, §3a.10.7; since
S-114, then premise-review).

**Occasions** *(S-263)*. A `fire` carrying `result` is an occasion (11 §4.3), and one alone brings
nothing here, whatever its outcome. A lesson is offered, under the same kind, when its occasions together put it in
one of the states `misplaced`, `too-weak` or `hook-gap` (§ `rule-use`). The row then carries the events behind that
state and `occasions` (`state`, `sentence`, and `earlier`, how many behind the state are settled already). An event is
settled when a record entry names its nonce or a committed run decided any input that listed it: occasions leave the
30-day window one by one, so the set of them would otherwise be a new version with nothing new in it. A lesson can be in
two of these states; the first with an unsettled event is offered, so deciding one never hides the other. When the
lesson also has unhandled fires without `result`, both kinds share the row, and the row `settles` the version those
fires would have alone; without occasions their selection is as it was.

**A lesson the overseer holds** *(2026-10-08, S-81)* is no input of any kind. A lesson is held while a parked
case for the overseer that has not been superseded names it, whoever parked it: an intact one
(`cases.awaiting_overseer`, the same function the overseer's queue reads), or one whose file fails its
freeze-hash check, which the overseer cannot take and only a person can repair. The scheduler's due check
reads the same three selections, so a held lesson never makes the steward due; the overseer's release does
(its decision's commit, not older than the start of the newest run -- the moment a run selects its inputs;
a resumed run selects none, so new work is never measured from a run's end). A case naming a held lesson is not proposed
for reconsider, for any of its lessons.

**When new work makes the steward due** *(2026-10-31, S-115)*. These
selections are read by the scheduler once a night, in the steward's nightly
slot after the mine (`13-hosting-and-separation.md` §5): new work is due when no
run has started since the slot's mine target and the last start is at least
`steward.cooldown_secs` ago. An eligible `lesson` input is new work when its
record was committed, or the overseer released it, after the newest run's start
(S-81), or when its `deferred_until` passed after that start: a due deferral's
record is older than the last selection, so before this it waited for an
unrelated input. One selected for the user's unread deferral note is new work
by being there, however old the deferral *(S-271)*. A `reconsider`, `suspected-violation`, `premise-moved` or
`premise-extract` input is new work by being there.

**The positive invariant, and its census** *(2026-10-31, S-115)*.
Selection is a negative set: a queued lesson is skipped when a committed run's
disposition matches its version. So a new skip rule can strand a lesson for ever
in silence -- live, `lrn-e92861b2` and `lrn-f55e9e47` sat 55 days because a
pre-U3a deferral counted as a decision (cured by S-95, found by a person 7 days
after their due date). The invariant: **every queued lesson (pending, its
deferral not in the future, in any bucket) is selectable -- an eligible `lesson`
input or a `reconsider` input -- or held by the overseer, or an input of an
unfinished committed run.** `steward.stranded_lessons(home)` lists every queued
lesson that is none of these, oldest first, each with its bucket and the reason:
the committed row (run, case, state, input version, and whether that version is
the record's or the legacy proposal's) that makes it terminal under the current
rule or an earlier one, "identity unreadable", or "no committed run decided it".
It is read-only and costs about one `_eligible_lessons` call. Every row is a
defect in the selection code or a state the code never meant to leave (for
example a `reject` applied at the lesson's version while the lesson stayed
pending), never a judgment on the lesson, so it is delivered to the people who
can fix the code: the `--selftest` row `steward-queue` (FAIL listing each
stranded id and reason; PASS "every queued lesson is selectable or held";
UNMEASURED when the census cannot be taken), the overseer's phase-B fact row
`stranded-lessons` (§3a.10.8's neighbour in `health.yaml`), the cache file and
the `health` notice of `13-hosting-and-separation.md` §5 and §7.5.

While the steward acts (its run, or a batch whose runner actor is `steward`), the ledger refuses any change
to a held lesson's record before anything is written, whichever verb or sheet key reaches it (a line's `id`,
a `supersede` line's `new_id`, a collapse's losers, the old record a route supersedes), and the case writer
refuses the steward a case that names a held lesson or supersedes a case about one, the overseer's own parked
case included. Kind `bad-line`. A person and the overseer are never refused by this.

A lesson that becomes held during a run leaves the run's remaining inputs with the disposition `held`
(§3a.2), and the stage check does not count it as a lesson no case covers, so no repair turn asks for one; a
re-driven case skips the lines on lessons held since it was recorded, and the lines of every lesson this run
already ended (`held`, or parked now), held or not: a line written before the overseer's ruling never applies
after it. The steward's brief lists
held lessons under LESSONS THE OVERSEER HOLDS, with each one's parked case and reason, and marks a case whose
file fails its freeze-hash check. Each run journals such a case (`held-tampered`) and the user is told once
per new set of them.

The steward's only act on a held lesson is a note: one entry of the declared stage file
`overseer-notes.yaml` (`entries:` of `{case, text}`, the text folded to one line and at most 2000
characters). The runner records it on that parked case as an `examined` observation by `steward`, and it
goes into the run record as a maintenance operation of kind `note`. A note on any other case is refused and
journaled `note-refused`; it does not count as a refused unit. The overseer reads each parked case through
`cases.show`, so it sees the note under "Later observations".

When a staged case's lessons share one predecessor case and the case names no `supersedes`, the runner fills
that predecessor in. It does so on at most one staged case. It skips a predecessor that another staged case
names, and one the ledger already shows as superseded. When two staged cases could take the predecessor, a
`kind: reconsider` case takes it first, because it cannot be recorded without one. *(2026-10-08, S-81.)*

One observation, one nonce: the miner's legacy backfill spooled a
`recurrence-suspect` (its own nonce, basis `fire-violated`) for each pre-U6
`violated` fire, and those are the review's "not holding" cards. A fire
whose same-`(record, origin)` fire-basis suspect is handled is handled; one
whose suspect is not is offered under the SUSPECT's nonce (the event row
keeps the fire's as `fire_nonce`), so one decision clears both. Measured
2026-09-27 on the live ledger: 6 of 9 unhandled fires had such a suspect,
4 of them already confirmed or dismissed by the user; the rule leaves 5
events on 4 records.

**S-294, 2026-12-26.** Drafting is retired (08 §7.1). `list`, the
`/self-learn:review` cards and the web UI can still read old proposals.
Enabling drafting restores the worker and status freshness checks.
A route without `--dest` takes a saved proposal's destination, and
`claude-md:rules:<topic>` can inherit path globs from a proposal for the
same topic. Hook routes can take generated scripts and `collapse` reads
merge proposals. The steward's brief reads none of these files. Its
contract and the overseer's instructions ask for `dest` on every route.
The shared route engine retains these fallbacks for old decisions and
manual review. A route with neither destination nor proposal refuses
and asks for a destination. The steward still recognises a proposal's
committed blob id when reading old decisions.

**Packets.** The run's input ids are grouped by §3a.7's
`group_for_steward` — at most 10 per packet, at most 5 unrelated —
ordered by each packet's oldest member. `steward.packet_size` can only
lower the 10 (a value above it would break the user's rule, so it is
capped); the unrelated cap never exceeds the packet size. The run has no
record cap, as before. The index is brought up to date (incrementally,
in the cache) at the start of every run that has inputs; with no
embedding key it is word search only, and when it cannot be built at all
the packets are 5 at a time with no relatedness and the run record says so.

**The brief per input** replaces the analyst card in the per-packet part
(the shared part — method, conditions, output contract — is unchanged and
byte-identical across a run's packets). Under `### brief: <id>`:

1. `[input]` — the kind; a reconsider input says why it is back. *(S-88,
   2026-10-16:)* so does a `lesson` input that is deferred and that no case
   a reconsider could supersede covers (§3a.2's repair-turn test): it was
   deferred without a case, and is decided with `kind: resolution`.
2. `[lesson]` / `[routed]` / `[record]` — type, scope, bucket, status,
   sightings, created; where a routed lesson went; the record's path as
   `ledger@<run start commit>:<path>`, then its full `Trigger`, `Instruction`,
   `Context` and `Episode brief` where present (behaviour) or `Fact`,
   `Context` and `Episode brief` where present (knowledge), with their
   file lines (citable as `#L<a>-<b>`), the
   behaviour lesson's incident cost if present and the
   miner's `verified_how`, labelled as carrying no ref and unchecked.
3. `[evidence pack]` — for each evidence item: what the record cites, the
   resolved ref (§3a.6: session, project folder, line, uuid, the entry's
   own time, who spoke), the quote, the quote check's verdict with its
   meaning in words, the corrected ref for `nearby` / `elsewhere_in_file` /
   `other_session`, and an excerpt (§3a.6 `excerpt`, redacted) of the
   entries around the verdict's ref — two either side that say something
   (empty relayed rows and the harness's token notice are skipped), each
   with its line and role. Beyond §3a.6's seven verdicts the pack can say
   `no_quote`, `unresolvable` (the transcript is gone) and
   `not_a_transcript`. `stitched` and `not_found` are shown as such, with
   the words "this evidence does not check out". A second item at the same
   entry uuid is marked as one moment and not excerpted again. For a
   `suspected-violation` input the pack is `[suspected violations]`: each
   event's nonce (what a sheet item names as `event`), time, outcome,
   pointer resolved, and an excerpt. The pack also shows the event's
   `presence` (`present`, `absent` or `unknown`, defaulting to `unknown`)
   without removing any suspected violation. *(S-263.)* For a lesson
   its occasions brought, `[why it is here]` comes before the lesson: the
   state, the counts, what the state means and the fitting remedy (move it;
   reword it or make it a hook; widen the hook's pattern). Its events follow
   under `[occasions]` with their own time, `result`, whether a second reader
   checked it, `presence`, and whether the hook said nothing. Every event a
   decision would settle is listed with its nonce and pointer. Only excerpts
   are limited: for occasions the newest of each session comes first, in even
   parts of the budget; for the miner's fires the newest five have one.
4. `[closest existing lessons]` — §3a.7 `nearest`, 5 lessons, any status,
   each with status, destination when routed, bucket, headline and score,
   and whether the ranking used meaning or word search only.
5. `[batched with]` — the packet's relatedness links that name this lesson.

Budgets (`steward_inputs.py`): an excerpt entry is clipped at 700
characters, one item's excerpt at 2,800, one lesson's excerpts at 9,000,
one packet's at 60,000 (each lesson gets
`min(9,000, 60,000 / lessons in the packet)`); below 400 characters left an
item keeps its ref and verdict only. The `other_session` search looks at
60 files (§3a.6's default is 200). MEASURED 2026-09-27 on the live ledger,
read-only, word search only (no embedding call;
`misc/pipeline-design-2026-09-26/u3a-measure/`, untracked): the live queue
selected 1 lesson and 4 suspected-violation inputs (5 events) — one packet
of 5, brief 27,292 characters, excerpts 10,221 (at most 2,979 for one
lesson), 0.8 s to build; over all 17
pending files (as if every one were selected) 3 packets of 10/5/2, brief
median 4,169 characters per lesson (max 5,549), excerpts median 1,112 (max
1,908), packet briefs 40,352 / 22,887 / 8,840; over the 43 records of the
2026-09-26 audit, 6 packets, excerpts median 1,041 per lesson (max 2,381),
packet excerpts at most 11,440, the slowest packet 9–10 s (its
`other_session` searches). No budget bound in any of the three: the same
runs with the budgets lifted gave the same bytes. The budgets are ceilings
for a record with many sightings.

**Data points** (the user, 2026-09-26 21:58: "make gathering data points for
the future screen easy"). The run record gains `grouping` (`basis`,
`basis_reason`, `thresholds`, `max_size`, `max_unrelated`, `not_indexed`,
and `index`: the refresh's `mode`, `mode_reason`, model and counts); each
packet gains `group` (`members`, `unrelated`, `links`, `basis_counts` —
`cosine` / `lexical` / `none` over every pair of the packet, `none` being a
pair from two buckets that no similarity compared); each `decision` attempt
gains `brief` (`lessons`, `kinds`, `brief_chars`, `pack_chars`,
`pack_chars_max`, `evidence_items`, `excerpted`, `verdicts`,
`nearest_mode`, `basis_counts`) and `reads` (`tool_uses`,
`transcript_reads`, `ledger_record_reads`, `by_tool`: from the session's
tool events, a transcript read being a call whose input names
`.claude/projects`, `archive/sessions` or a `.jsonl` file other than
telemetry — the audit's rule); a `repair` attempt gains `reads`. `reads` is
null when the backend reported no tool events.

**Deciding a suspected violation.** No new verb. `confirm-recurrence`
(optionally `tolerate: true` with a `note`) and `dismiss-suspect` (with a
`why`) take the nonce of a `fire` event whose outcome is
`suspected-violation` as well as a `recurrence-suspect`'s, in the verb and
in `batch --dry-run` alike; a dismissal of a fire records `basis:
fire-suspected-violation`. *(S-263.)* An occasion with `hook_silent`
is taken by `dismiss-suspect` whatever its outcome (`basis: hook-silent`), and
refused by `confirm-recurrence` unless its outcome is `suspected-violation`:
an agent that did the right thing beside a silent hook broke nothing. A case
that changes the lesson settles every occasion its input listed; a miner's
fire in the same input still takes its own item.
Nothing spools a `recurrence-suspect` for a fire
(the miner's crossover stays removed). Reconsidering the wording or
placement is a `kind: reconsider` case whose `supersedes` names the case
that routed the lesson; with no such case the steward parks. *(Amended
2026-09-28, U3b / S-72.)* A `route` line in such a case moves the routed
lesson (`batch` applies it as `reroute`), including to a path-scoped rule
or, with the line's compile input, a hook — the fix may be a stronger
surface or a hook, decided by the steward itself; the case's `outcome:
route` now applies to a `routed` record (`verbs.reconsider`). The
overseer's `kind: reconsider` successors do the same (*amended
S-108, C8:* its runner now writes the `reconsidered` history entry
too, once the case is recorded and before its sheet applies —
`verbs.reconsider(…, any_status=True)`, which skips the status and outcome
checks so a lesson whose earlier decision never applied, still `pending`,
is stamped as well; before, the case's `supersedes` link was the only
record; the stamp runs after the case is recorded, so a failure in it ends the
run early and the resume stamps again, never refusing the case and its sheet),
and may name a case that is not parked
— one that covers the same records, has not been superseded, passes its
freeze hash, and was recorded by the steward or the overseer (§3a, S-76).

### 3a.9 Session miner output (miner-output/1)

*(Added 2026-10-06, U4 — the new miner run beside the old one; code
`mining/contract.py` and `mining/compare.py`; the U4 build spec §6–§7.)*
The contract the session miner writes and everything downstream reads. Two
layers. The **model output** is what the model writes as its whole final
message: small, carrying line numbers and quotes only, and nothing code can
fill in itself. The **checked output** is what code makes of it after the
engine's checks (§3a.6 refs): every pointer a full ref, every quote with a
verdict, every drop listed with its reason. The engine, the comparison
harness and (at U5) the landing code read only the checked output. The
validators are hand-written in `mining/contract.py` (the CLI has no
`jsonschema` dependency); a validator returns a list of messages, empty
when the document is valid, each starting with the path of the offending
field (`lessons[0].evidence[1].quote: longer than 400`) and never echoing a
value. The one thing a message may name from the document itself is an
unknown key, and only when the key is a plain identifier (a letter or
underscore, then up to 40 letters, digits or underscores) that the secret
scan (`scan.redact`) leaves unchanged; any other key, a token-shaped one
included, is reported as `unknown key (name withheld)` at its parent's path.
Every pattern check (`id`, `record`, `subagent`, `scope`, a hash) is a full
match, so a trailing newline is refused. The JSON Schema document
`model_output_json_schema()` builds from the same constants exists only to
show the model the shape, and it agrees with the validator: a test runs a
set of documents through both (the validator and a JSON Schema validator)
and the two verdicts match for every document except a repeated lesson `id`,
which JSON Schema cannot express and the validator refuses. Enums are
imported, never retyped: `records.TYPES`, `records.KINDS`,
`records.GENERALITIES`, `refs.ROLES`, `refs.VERDICTS`.

**Model output — `miner-output-model/1`.** One JSON object (one surrounding
```` ```json ```` fence is tolerated); no field beyond those listed, at any
level.

```text
Output        = { "contract": "miner-output-model/1",
                  "lessons":     [Lesson]      0..10,
                  "sightings":   [Sighting]    0..20,
                  "rule_checks": [RuleCheck]   0..8 }

Point         = { "line": int >= 1,
                  "subagent"?: str matching ^[A-Za-z0-9_-]{1,64}$ }   # absent = the main session file
QuotedPoint   = Point + { "quote": str, 1..400 chars }

Lesson        = { "id":            "L1".."L10", unique in the output,
                  "shape":         "correction" | "verified-gotcha" | "standing-preference" | "repeated-friction",
                  "scope":         "user" | "project" | "skill:<name>"   (a non-empty name: the ledger's rule),
                  "type":          one of records.TYPES   ("behavior" | "knowledge"),
                  "kind":          one of records.KINDS   if type == "behavior", else null,
                  "trigger":       str 1..1000   if type == "behavior", else null,
                  "instruction":   str 1..1000   if type == "behavior", else null,
                  "fact":          str 1..1000   if type == "knowledge", else null,
                  "context":       str 1..1000 or null   (either lesson type),
                  "evidence":      [QuotedPoint] 1..4,
                  "steps":         [Point + { "what": str 1..300 }]  0, or 2..6, in order of events,
                  "verification":  (QuotedPoint + { "how": str 1..300 }) or null,
                  "incident_cost": (Point + { "text": str 1..300 }) or null,
                  "generality":    one of records.GENERALITIES,
                  "why_durable":   str 1..300,
                  "subagent_cause": "bad-brief" | "left-brief" | "unchecked-report" | null }

Sighting      = { "record": str matching ^lrn-[0-9a-f]{8}$,
                  "evidence": [QuotedPoint] 1..3 }

RuleCheck     = { "record":    str matching ^lrn-[0-9a-f]{8}$,
                  "outcome":   "suspected-compliance" | "suspected-violation" | "cannot-tell",
                  "situation": Point,
                  "action":    Point or null }
```

`kind` follows the ledger (`records.py`: "kind applies to behavior records
only"): a `behavior` lesson names one of `records.KINDS`, a `knowledge`
lesson carries `null` (the key is always present). Integers are never booleans. `steps` are in the order the events happened;
the order is not machine-checked (a subagent step carries the subagent
file's line numbers).

**Checked output — `miner-output/1`** (`runs/<run_id>/out/<session>.json`).
One file per session that was called (status `ok`, `bad-output` or
`failed`); the three lists are empty unless the status is `ok`.

```text
Checked       = { "contract": "miner-output/1", "run_id": str, "mode": "testset" | "night",
                  "model": str, "method_version": str, "session": SessionInfo,
                  "status": "ok" | "bad-output" | "failed",
                  "lessons": [CheckedLesson] 0..10, "sightings": [CheckedSighting] 0..20,
                  "rule_checks": [CheckedRuleCheck] 0..8, "drops": [Drop], "redactions": int >= 0 }

SessionInfo   = { "id": str, "project_dir": str, "file": str,
                  "judged": { "first_line": int, "last_line": int,
                              "first_turn": int | null, "last_turn": int | null },
                  "typed_turns": int, "spine_tokens_est": int, "over_budget": bool,
                  "search_mode": "hybrid" | "lexical-only",
                  "flags": [ { "record": str, "turn": int, "basis": "lexical" | "lexical+meaning" } ] }

RefDict       = refs.Ref.to_dict()                  # §3a.6
Pointer       = { "ref": RefDict, "turn": int | null }   # turn = typed turns at or before the line
Evidence      = Pointer + { "quote": str 1..400,
                            "verdict": "exact" | "normalised" | "nearby" | "elsewhere_in_file",
                            "corrected_from": int | null }   # the line the model cited, when moved

CheckedLesson    = Lesson with "evidence": [Evidence] 1..4, "steps": [Pointer + { "what": str }] 0 or 2..6,
                   "verification": (Evidence + { "how": str }) | null,
                   "incident_cost": (Pointer + { "text": str }) | null (every other field unchanged)
CheckedSighting  = { "record": str, "evidence": [Evidence] 1..3 }
CheckedRuleCheck = { "record": str, "outcome": str, "situation": Pointer, "action": Pointer | null }

Drop          = { "item": str, "reason": one of DROP_REASONS, "detail": str 0..200 }
```

A drop's `item` is a path into the model output (`output`, `L2`,
`L2.evidence[1]`, `L2.verification`, `sightings[3].evidence[0]`,
`rule_checks[0]`; indexes are the model output's) and its `detail` never
holds transcript or quote text. `DROP_REASONS` (closed): `over-count`,
`line-unresolved`, `out-of-range`, `quote-stitched`, `quote-not-found`,
`already-judged`, `duplicate`, `no-evidence`, `no-user-evidence`,
`verification-unchecked`, `incident-cost-unresolved`, `steps-unresolved`,
`multi-line-loaded-text`, `redaction-overflow`, `unknown-record`, `not-flagged`,
`bad-output`.

**Amendment 2026-10-19 (new miner R0b).** A behaviour lesson may carry
`context`, with the same nullable 1..1000-character text rule as a knowledge
lesson; it remains a required key in both layers. A lesson whose Trigger,
Instruction or Fact has more than one non-empty line is dropped by the
engine checker with reason `multi-line-loaded-text`. Only that lesson is
dropped; loaded text is never silently cut. The contract validators accept
the drop reason (including in run totals); the checker enforces the line
rule. The contract version stays unchanged because no output has yet been
produced. `steps` still permits zero or 2..6 items; both the validator and
the model-output schema refuse one item.

**Amendment 2026-10-19 (new miner R1a): the spine, the checks and the
judged-uuid store** (`mining/spine.py`, `mining/check.py`, `mining/uuids.py`).

- *The spine* (the user message of one session's call) opens with the two
  lines `mining.spine.SESSION_OPENINGS`: the old miner's self-prompt header
  and `<command-name>self-learn:session-miner</command-name>`, so
  `miner.halt_point` halts the session miner's own transcripts whether the
  spine is the first typed text (header) or follows text Claude Code put
  ahead of it (tag). Then a header (session, project folder, first `cwd`,
  typed-turn count, `judged: L<a>–L<b>; T<i>–T<j> are new`, subagent logs),
  and per typed turn `T<k> · L<line> · new|already mined` and `YOU: <text>`
  in full, never shortened. Lines are numbered by `refs`' own reader. `YOU:`
  is only a turn whose role is `user` under the run's sends; a turn an agent
  wrote (role `agent`, rule 10) shows in its stretch as
  `AGENT-WRITTEN (L<n>): <text>`, whole up to 2,400 characters and otherwise
  its first and last 1,200, marked; a compact-provenance note never shows as
  `YOU:`. Each stretch then shows, in line order, its agent-written turns, its
  last three relays that are not harness envelopes, skill text, compaction
  summaries or provenance notes (first 200 characters each), and the agent's
  last text message, then `FACTS:` (at most 600 characters: tool calls,
  edited files, failed tool results, retry clusters, subagents launched,
  `interrupted`, `compacted`) and the rule-situation flags matched there. A
  subagent log is linked to its launch by the launch's
  `toolUseResult.agentId`, else by its first user text equalling the
  launch's prompt; the header lists a log only when it was launched at or
  before the judged end, or is unlinked and its first entry was written by
  then (a log begun past a halt is never shown). Every piece passes
  `scan.redact` before any shortening or cut, the command and path shapes of
  `FACTS` included. No shown text may start a line of the spine: every text but a typed turn
  is put on one line (each line break shown as ` ⏎ `), and a typed turn's
  continuation lines are indented under `YOU:`, so text inside an agent
  message, an agent-written turn, a relay, a command or a flag can never
  read as a `T<k>` or `YOU:` line. A typed turn is new when its line is
  judged and the judged-uuid store lacks its uuid; a stretch is new when its
  typed turn is new or it holds judged assistant text the store lacks (tool
  rows, relays and agent-written turns alone do not start a new stretch).
  S-293 keeps a split stretch new through the rest of its work, even
  when only tool rows remain. See 12 §13.3 for the OPEN and HIDDEN lines.
  Over `miner.spine_tokens` (estimated as `ceil(chars / 2.5)`) the spine
  shortens mined stretches' agent messages to 400 + 400 characters (longest
  first), then mined stretches' facts to their first part, then new
  stretches' agent messages to 1,200 + 1,200 (longest first); still over, it
  is sent with `over_budget` set. A session is skipped, after the halts, as
  `no-typed-turns`, then `no-marker`, then `nothing-new` (no typed turn or
  assistant text entry in the judged lines whose uuid is not yet judged).
- *The checks* follow the old plan's eight steps, with these rules settled:
  over-count items are cut before validation, first ones kept; an evidence
  item, or a rule check's situation, whose uuid is already judged is
  `already-judged` (steps, an incident cost, an action and a verification
  are not: they may point at earlier moments for context); a lesson or
  sighting whose surviving evidence all lies before the judged range is
  dropped as `out-of-range`; a quote found only on another line is moved
  there (`nearby`, `elsewhere_in_file`) only when that line has the cited
  line's role, so words found only on another speaker's line (a forged
  `YOU:` inside an agent message) are `quote-not-found`; a ` ⏎ ` the spine
  showed for a line break is read back as one before a quote is matched,
  unless the quote matches the entry as written; a `correction` or `standing-preference` with no
  evidence item of role `user` or quote inside an interactive typed span
  (S-293) is `no-user-evidence`. The span's ref keeps its structural
  `tool_result` role. An agent’s turn never counts as user evidence.
  A Trigger, Instruction or Fact with more than one non-empty line
  is `multi-line-loaded-text`. A subagent pointer must name a log the spine
  listed, and a line of it written after the judged end's time is
  `out-of-range`. A second sighting of one record citing a moment an earlier
  one cites, and a second rule check of one record at the same situation,
  are `duplicate`. Step 8's redaction can make a field longer than its limit
  (a placeholder can outgrow what it replaced). A loaded field (Trigger,
  Instruction, Fact) that outgrows it drops that lesson as
  `redaction-overflow`: loaded text is never cut (S-79), and a cut rule would
  land broken. Any other free-text field is cut back to its limit, ending in
  `…`, and counted (`CheckResult.cut_to_limit`, for the run record). A kept quote that the raw entry does not hold once redacted (it
  holds a `[redacted:…]` placeholder, or only the start or end of one)
  keeps its ref and verdict and is stored as `mining.check.QUOTE_WITHHELD` (`"[quote withheld:
  it held a redaction placeholder]"`), counted for the run record's
  `quote-redacted`; the engine lands such an item without a `quote`, since
  the steward's re-check against the raw transcript could never match a
  placeholder. A checked document that fails `validate_checked_output` is a
  checker defect and raises `CheckerError`; nothing the model writes within
  its contract can cause it.
- *The judged-uuid store* is a small SQLite file in the cache,
  `<cache>/miner/judged-uuids.sqlite`, one table `judged(uuid TEXT PRIMARY
  KEY, first_judged TEXT)` (the date each moment was first judged). For each
  session whose checked answer was saved as a waiting answer it holds (i)
  the uuids of the typed turns and (ii) of the assistant text entries in its
  judged lines (`Spine.moment_uuids`), and (iii) every uuid a kept item
  cited -- evidence, steps, verification, incident cost, a rule check's
  situation -- which is what stops a fork re-judging a parent's moment of
  any kind. *Amended by R2 fix round 4:* rows are added at the answer's save,
  before any of it lands (12 §13.3 **Save**), never from a moment another
  session of the same run claimed (that reaches the store only through its
  claimer's save); the waiting answer keeps what it taught, and a night run
  adds it again before its snapshot, so a stop between the save and the
  store write is repaired. Rows are added only by an explicit call, with
  `INSERT OR IGNORE` (a moment keeps its first date); rows
  judged more than 120 days ago are pruned by one `DELETE` per run. Every
  call opens its own connection and closes it, so none is shared between
  threads; a run's spines and checks read one snapshot taken before the run.
  A missing file is an empty store. *Amended by R2 (2026-10-19):* a read
  opens the file read-write without creating it, because a read-only open
  cannot roll back the hot journal a crash in the middle of an add leaves
  and read no rows at all; a read that gives up on another process's lock is
  `locked` (the file is fine, nothing is moved), any other failure is
  `damaged`. At the start of a night run the engine moves a damaged file
  aside (`judged-uuids.sqlite.damaged-<UTC time>`, with its journal) and
  starts empty, never a locked one, and the run record's `judged_uuids` says
  which happened; a preview never prunes, moves or adds (fix round: it reads
  a copy of the file made inside its run folder, so a hot journal is rolled
  back in the copy, never in the live file). Every night run keeps the three
  newest damaged files moved aside and deletes older ones with their
  journals. Measured 2026-10-19 over the last 30 days of
  transcripts (410 files, counts only): 2,898 typed turns and 17,423
  assistant text entries, about 20,300 rows a month before (iii) adds its
  few cited moments; at 120 days about 81,000 rows, an 8.5 MB file whose
  snapshot reads in 0.02 s. Storing every entry instead would have been
  about 494,000 rows a month.

**Run record — `miner-shadow-run/1`** (`runs/<run_id>/run.json`).

```text
Run           = { "contract": "miner-shadow-run/1", "run_id": str, "mode": "testset" | "night",
                  "started_at": iso, "finished_at": iso | null, "model": str, "method_version": str,
                  "settings": { "parallel": int, "spine_tokens": int, "max_usd": number },
                  "testset": { "dir": str, "manifest_sha256": str } | null,
                  "status": "ok" | "stopped-ceiling" | "failed" | "dry-run" | "activated",
                  "search_mode": "hybrid" | "lexical-only",
                  "sessions": [ { "session": str, "file": str,
                                  "status": "called" | "skipped" | "not-run",
                                  "reason": str | null,   # skipped: no-marker | no-typed-turns | nothing-new | halted;
                                                          # not-run: spend-ceiling | pending-gate; called: null
                                  "out_status": "ok" | "bad-output" | "failed" | null,   # set when called
                                  "attempts": int, "failure_class": str | null,
                                  "cost_usd": number | null, "turns": int | null,
                                  "claude_session_id": str | null,
                                  "usage_first_response": object | null, "usage_session": object | null,
                                  "charter_denials": int, "duration_secs": number } ],
                  "totals": { "called": int, "skipped": { reason: int }, "not_run": int, "cost_usd": number,
                              "lessons": int, "sightings": int, "rule_checks": int, "drops": { reason: int } } }
```

*Amended by R2 (2026-10-19):* the session engine adds optional keys, each
validated when present (`contract.RUN_OPTIONAL_KEYS`,
`SESSION_ROW_OPTIONAL_KEYS`): `"preview": bool` (a `mine run --preview`);
`"counts": { "quote_redacted", "cut_to_limit", "prose_before_json", "checker_errors",
"call_failures", "bad_output", "deferred": int, "flag_modes": { mode: int } }`;
`"judged_uuids": { "state": "ok" | "locked" | "rebuilt" | "damaged",
"loaded": int, "aside"?: str | null, "pruned"?: int, "added"?: int,
"add_failed"?: int, "relearned"?: int, "relearn_failed"?: int }`
(`relearned`: rows the run added again from waiting answers;
`relearn_failed`: waiting files whose re-learning failed, fix round 5); `"landed": { "lessons", "folded",
"recurrences", "fires": int }` (what a night run landed, whichever run's
waiting answer it came from, apart from `totals`, which counts what this
run's checks kept; R2 fix rounds 2 and 4); `"waiting": { "found",
"landed_earlier", "landed_this_run", "still_waiting": int ≥ 0, "stuck":
[ { "session": str, "kind": "lessons" | "sightings" | "rule_checks",
"origin": str, "failures": int ≥ 3, "error": str } ], "unreadable": [ str ],
"drained": bool }`
(fix round 4: the waiting answers found from earlier runs; items, never
sessions, landed from earlier runs' answers and from this run's; items still
waiting after the landing; the stuck items, never more than those still
waiting; fix round 5: the names of waiting files that do not read, each
1..300 characters; `drained` is true once the ledger lock was acquired for the landing,
whether or not the landing then completed); and on a session
row `saved` (bool, a night run's called session only: its checked answer was
saved as a waiting answer; never true unless `out_status` is `ok`),
`flag_mode`, `flag_note` (the
`flags.flag_rules` mode and note, `unavailable` when the lesson index could
not be built), `flags`, `spine_tokens_est`, `over_budget`, `quote_redacted`,
`cut_to_limit`, and `error` (`call` or `checker-error` for a called session
whose out status is `failed`; `call` includes a call that raised,
`checker-error` any exception the check raised). A session the flood gate
held is `not-run` with reason `pending-gate` (fix round 4). The run status of
a night is `ok`, `stopped-ceiling` (the runaway guard stopped calls) or
`failed` (it called sessions and saved none of their answers); `mode` is
`night`. Fix round 4 retired `landed.sessions_failed`, the row's `landing`,
`family` and `family_held`, and `families_over_limit`: the contract refuses
each.

S-293 records one row and one set of files per read. A later part
adds `~L<first_line>` to the key, and a second look adds `~retry`.
For such keys the row also carries `source_session`, the original id
used in checked output, refs and waiting answers. Each plan lists its
required pages and each call's attempt log records the pages served.

`totals` equals what the sessions say (`called`, `skipped` by reason,
`not_run`), and `load_run` checks the folder against itself: one out file
per called session and no other, each file's `run_id`, `mode` and `status`
equal to the run record's, and `lessons`/`sightings`/`rule_checks`/`drops`
equal to what the out files hold. A session id may appear in `sessions` only
once (`sessions[1].session: listed twice` otherwise; the message names the
row, never the id): the comparison keys its per-session views by id, so a
second row would change the result with the order of the rows. The engine
plans one file per session id.

**Waiting answer — `miner-waiting/1`** (`<cache>/miner/pending/<saved_ns>-<session>.json`;
R2 fix round 4, `mining.waiting`). One file per session answer the checker
passed, written whole and atomically (temp file, fsync, rename), mode 0600,
outside every run folder, and removed once every item in it has landed or
been dropped on purpose and what it teaches the judged-uuid store has been
written (fix round 5):

```text
Waiting       = { "contract": "miner-waiting/1", "session": str, "transcript": str, "run_id": str,
                  "method_version": str, "saved_ns": int, "saved_at": iso, "halted": bool,
                  "cwd": str | null,
                  "cursor": { "lines": int, "size": int, "halt": bool,
                              "line_format": "newline-v1" },   # absent on legacy answers; see doc 12 Phase 0
                  "learn": [ uuid ],                                       # what the judged-uuid store learns
                  "checked": Checked,                                      # miner-output/1, verbatim
                  "items": [ { "kind": "lessons" | "sightings" | "rule_checks", "index": int,
                               "state": "waiting" | "writing" | "landed" | "dropped", "failures": int,
                               "intent"?: Intent,                          # required when state is writing
                               "outcome"?: str, "reason"?: str, "error"?: str } ] }

Intent        = { "output": "lesson" | "resurface" | "fold" | "recurrence-suspect" | "fire",
                                           # lessons: lesson; sightings: resurface | fold |
                                           # recurrence-suspect; rule_checks: fire
                  "record": str | null,    # the target record id, non-empty; null for a lesson only
                  "origin": str,           # transcript:<session>[/subagents/<file>]#L<n>
                  "sightings"?: int,       # a resurface's sighting count: required, an int >= 0
                                           # and never a bool (fix round 7)
                  ... }                    # what else replaying the output needs
```

`items` holds exactly one entry per lesson, sighting and rule check of
`checked`, with no gap and no duplicate; answers land in `saved_ns` order.
`writing` (fix round 5) means the item's intent was recorded and its output
may exist; a replay finishes that recorded output and never decides again
(12 §13.3 *Intent before write*). A file that does not read as one (bad JSON,
a contract this code does not read, a `checked` that fails
`validate_checked_output`, a missing `cursor` or `learn`, a `cursor` whose
`lines` or `size` is not a non-negative int or whose `halt` is not a bool, a
`transcript` that is not a string, an index or count that is a bool, a
missing, duplicate or out-of-range item, a `writing` item whose intent is
missing or does not fit its kind, fix round 6; a resurface intent without
its sighting count, fix round 7) is left
in place byte-identical, named in the run's journal row, `run.json`
`waiting.unreadable` and `self-learn doctor miner`, and waits on a manual
repair. A later change to `miner-output/1` or to this contract must keep
reading files written under the earlier version, or migrate them. An item
with `failures` ≥ 3 is stuck.

**Typed turns (S-293).** `has_typed_turn_marker(entries)` looks for a
`user` row with an `origin` object or a `promptSource` key. The spine and
comparison harness use `typed_turn_lines(entries, sent=…)` for the 1-based
physical lines of the person's turns. Each line gets a slot, even a bad
row (`None`). `turn_of(typed_lines, line)` counts turns at or before a line.
Both readers pass the sender index for rule 10. Agent-written messages
remain outside that count.

`typed_turns` supplies those lines and their unredacted spans. It includes
nonblank text of role `user`, free text and notes in a matched question
form, and the recorded reason for a user rejection. Multiple fields on
one row make one turn. The outline labels the question separately
before each group of free words. The checker compares the displayed
quote with the redacted span before replacing sensitive stored quotes.
Clicked options, SDK answers and ordinary tool errors do not qualify.
Occasions shows CLICKED labels read from the matched answer with the
same parser as portrait, or REFUSED beside the free words.

**Page reviews (S-293).** The per-file cursor and a waiting
answer's cursor can also carry `page_reviews`. Each entry records
`first` and `last` (inclusive physical lines of the incomplete part),
`through` (including any consecutive completed parts beyond it), `pages`
(turn to outstanding one-based page numbers), `previous` (redacted
findings), `nights` and `night` (count and most recent local date).
`fingerprint` is the SHA-256 of the transcript lines through that end
joined by newlines. A cursor without this optional list has no saved page
requests. See 12 §13 for the three-night limit and the `given_up` journal
entries, which use the same session, turn and page fields as `unopened`.

**What each field is for.** `shape` — the rubric's four shapes; a
`correction` or a `standing-preference` needs user evidence (amended by R1a,
below). `scope`, `type`, `kind` — the record's
frontmatter. `trigger`/`instruction`, `fact`/`context` — the lesson itself.
`evidence[]` — the moments that show it, each a checked ref with its quote
(`verdict` and `corrected_from` say how the quote was found). `steps[]` — the
order of events, replacing the episode brief; the actor is `ref.role`.
`verification` — how it was confirmed, with its own checked quote ("no ref =
not verified"). `incident_cost` — what it cost, with a pointer. `subagent_cause`
— which party failed when a subagent was involved. `sightings[]` — an
existing lesson seen again, with checked evidence. `rule_checks[]` — a flagged
rule's situation and the agent's action (a `suspected-violation` is the
steward's input). Dropped from the old miner's output: `near_misses`,
`match.status`, `match.record`, `confidence`, `verified`/`verified_how` (now
`verification` with a ref), `episode_brief`, the single `quote`+`session`+`line`
(now `evidence[]`), and the bare `fires` rows (now `rule_checks`). A kept
lesson becomes a pending record, its evidence items `{ref, quote,
session, ts: ref.entry_ts, origin}` (a resurfaced copy's also carry
`resurfaces: <rejected id>`, R2 fix round 7); R2 lands it (`12-transcript-miner.md`
§13.3).

The offline comparison module `mining/compare.py` and its command were removed
on 2026-10-24; the following records the historical output format.

**The comparison — `miner-compare/1`** (`runs/<run_id>/compare/report.json`,
written by `python -m self_learn.mining.compare report`, which writes only
under `runs/<run_id>/compare/`; counts and keys only, never transcript text).
`python -m self_learn.mining.compare inventory --testset DIR --out DIR` (the
zero-call look at a frozen set) requires `--out` and writes `inventory.json`
nowhere else; `--home LEDGER` names the ledger to read (default: the ledger
in use). `report --run RUN_DIR` takes `--testset DIR` (default: the set the
run recorded), `--home LEDGER`, `--shared-sample N` (default 8), `--marks
FILE` (a filled-in spot-marks file) and, for a night run, `--journal FILE`
(the old miner's journal; default: the one in the ledger's cache),
`--nights N` (how many journal rows to compare with; default 1) and
`--transcript-root DIR` (where transcripts live; repeatable; default: the
usual transcript roots). `report.md` is the same counts as tables;
`spot-check.md` (mode 0600) holds the redacted excerpts; `spot-marks.template.json`
has one `{"mark": "", "note": ""}` per key and keeps any mark already entered.

```text
{ "contract": "miner-compare/1", "run_id": str, "mode": "testset" | "night", "generated_at": iso,
  "sessions": { "called", "ok", "bad_output", "failed": int, "skipped": { reason: int }, "not_run": int },
  "moments": null | { "total": int, "unresolved": int,           # a frozen set
      "by_bucket": { "A"|"B"|"C"|"other": { "total", "found_strict", "found_loose", "found_as_lesson",
          "found_as_sighting", "found_as_sighting_naming_citing_record", "missed", "missed_strict": int,
          "not_judged": { reason: int }, "out_of_scope": int, "counts_as_miss": bool } } },
  "old_finds": null | { <the same counts>, "rejected_match": int, "rejected_match_keys": [key],
      "by_outcome": { kind: int }, "journal_rows": [iso], "unresolved": int },   # a night
  "items": { "lessons", "sightings", "rule_checks", "matched", "matched_strict", "new", "new_strict": int,
             "marks": { "real", "junk", "duplicate", "not-a-lesson", "unmarked": int } },
  "accuracy": { "drops": { reason: int }, "verdicts": { verdict: int }, "corrected": int },
  "rule_checks": { "old_fires", "matched", "matched_strict", "missed", "missed_strict", "not_judged",
                   "new", "new_strict", "outcome_same", "outcome_different": int },
  "cost": { "shadow_usd": number, "per_called_session_usd": { "median", "max": number }, "old_usd": number | null },
  "missed_moments": [key], "not_found_moments": { key: bucket }, "new_items": [key],
  "missed_a_marks": { key: mark }, "skipped_moments": { key: reason },
  "shared_sample": { key: mark }, "shared_sample_marks": { "same", "new-better", "old-better", "both-off", "unmarked": int },
  "ledger": { "records": int, "unreadable": int } }
```

Bucket by the ledger records whose evidence cites a moment (an `origin`
string, or a `ref` with the same session and line): **A** — a mined record
(`source: session`) that was not rejected; **B** — only rejected mined
records (its own line, never a miss: `counts_as_miss` is false); **C** — only
`teach` records; `other` — none of those. Only bucket A is ever called missed:
`missed_moments` lists the judged bucket-A moments no item found (for a night,
every old find no item matched), and the judged moments of B, C and `other`
that no item found are listed apart, by key and bucket, in
`not_found_moments`; stdout and `report.md` print `not found N` for those
buckets, never `missed`. (The per-bucket `missed` and `missed_strict` fields
of `report.json` are plain counts; `counts_as_miss` says whether the bucket
counts them as misses.) For a night, `journal_rows` is the `ts` of each old
miner journal row the comparison used. Matching is **strict** (the same
entry uuid; the same session and line when either uuid is missing) or
**loose** (strict, or the same session or a file holding the uuid within one
typed turn; a subagent pointer matches by uuid only). `missed` is the loose
view and `missed_strict` the strict one. A moment in a session the new miner
did not judge is counted under its reason (`no-marker`, `nothing-new`,
`halted`, `spend-ceiling`, `bad-output`, `failed`, `out-of-range`,
`not-in-run`), never as a miss; a session with no typed turns is shelved by
design: its reason is `out-of-scope` and it is counted in the `out_of_scope`
field. Every reason value is hyphenated; JSON field names stay snake_case.
`skipped_moments` lists every such moment no item found, by key, with its
reason. The **shared sample** is a
deterministic draw (the keys ordered by the SHA-256 of `<run id>:<key>`,
default 8, `--shared-sample N`) of lessons that hit a moment the old miner's
records also cite; the spot check shows each beside those records, and the
person marks `same`, `new-better`, `old-better` or `both-off`. New items and
missed bucket-A moments take `real`, `junk`, `duplicate` or `not-a-lesson`;
an entry with no mark is `unmarked`, never guessed. The template keeps every
entry whose `mark` is a string (a missing `note` is kept as `""`), so a mark
entered without a note survives a rerun.

**The inventory — `miner-inventory/1`** (`inventory.json`; counts and ids
only, never transcript text).

```text
{ "contract": "miner-inventory/1",
  "sessions": { "total", "with_marker", "without_marker", "without_typed_turns",
                "with_subagent_logs": int },
  "without_marker_ids": [session], "without_typed_turns_ids": [session],
  "with_subagent_logs_ids": [session],
  "typed_turns": { "median": number, "max": int },           # per session
  "moments": { "total": int,
               "by_bucket": { "A"|"B"|"C"|"other": int },
               "in_sessions_without_marker": { bucket: int },
               "roles": { role: int } },                     # the role of each moment's line; "unresolved" if none
  "manifest_sha256": str }
```

### 3a.10 Premises: what a placed lesson rests on

*(Added 2026-10-31, `03-decisions.md` S-104; code `premises.py`,
`serve.py`, `steward_inputs.py`, `steward.py`, `batch.py`, `verbs.py`.)* A
placed lesson can be true when it is routed and false a month later: the
system it describes changes under it. The case that showed it: `lrn-9b4250f5`
(placed 2026-09-22 by `case-333cc8dc`) says that nothing binds `oo7-daemon`'s
lifecycle to the session bus. A drop-in has bound it since 2026-10-17, the
lesson's follow-up was later closed with that proof, and the routing case
had named this very condition under "What would change this decision".
Nothing joined the three, so the false sentence stayed loaded in every
session. This section is the join.

**The parts, in one paragraph.** Each placed lesson records up to four
**premises**: plain claims it rests on, each optionally paired with a
**probe**, a read-only check from a closed catalog that code runs (never a
model). A code-only **sweep** runs every probe once a day and compares the
value with the one recorded when the premise was last decided. Every routed
lesson also has up to three **placement premises** that code derives and nobody
writes (does its file still load, may self-learn still write there, is its
managed region as self-learn left it). When a premise moves, or the lesson's
follow-up is closed, or a ledger entry it rests on changes, the lesson goes
to the steward as a `premise-moved` input, and the steward decides it with an
ordinary case. The overseer sees those cases in its weekly sample like any
other.

#### 3a.10.1 The record field `premises`

Metadata class, like `follow_up_done` and `recurrences` (§2): written by a
verb, mutable in every status, outside the substance freeze, absent on a
record no verb has touched. `replace` carries it to the new lesson
(`cases.REWRITE_FIELDS`), and the new lesson's case may change it in the same
sheet.

```yaml
premises:
  - id: p1                          # p1..p4, unique on the record
    claim: oo7-daemon.service is not bound to the session bus
    probe: {kind: systemd-show, scope: user, unit: oo7-daemon.service, property: BindsTo}
    holds_if: absent                # changed (default) | present | absent | equals | version
    match: dbus-broker.service      # the operand; required unless holds_if is changed
    on_change: re-decide            # re-decide (default) | refresh (only with holds_if: changed)
    source: case-333cc8dc#what_would_change[1]   # optional: where the premise came from
    baseline:                       # written by the runner, never by a sheet
      state: holds                  # holds | contradicts-claim
      value_sha: 3f2a…              # sha256 of the normalized value
      shown: active                 # the value itself when short and secret-scan clean; absent otherwise
      observed_at: 2026-10-31T03:20:11Z
    decided_at: 2026-10-31          # written by the runner
  - id: p2
    claim: oo7-daemon can outlive a bus restart without reconnecting
    probe: null                     # a behaviour; nothing to probe (3a.10.2)
```

- **Limits.** At most 4 premises, at most 3 with a probe. A lesson that needs
  more is about too many things. A `claim` is one line of at most 200
  characters, secret-scanned and heading-checked like a case's free text.
- **`holds_if`.** `changed`: the premise holds while the value's hash equals
  the baseline's. `present` / `absent`: while `match` (a literal, never a
  regular expression) is / is not found in the value. `equals`: while the
  value equals `match` (a key probe's value is canonical JSON, so a string
  is matched with its quotes: `match: '"plain"'`).
  `version`: while the value (a `package` probe's version) satisfies the range
  in `match` (for example `>=0.56,<0.57`, compared in `vercmp` order).
  A `file-match` / `git-file` probe's value is the token `present` or `absent`
  (a `contains` / `line` probe) or a line-range hash (`lines`), never the
  text, so a literal `match` could not be found in it: `absent` would hold
  forever and `present` would always be contradicted. Validation therefore
  accepts only `changed`, or `equals` with `match` `present` or `absent`, for
  `contains` / `line`, and only `changed` for `lines`. The refusal names the
  form (S-104 (amended 2026-10-31)).
- **An explicit empty list** (`premises: []`) means "decided: this lesson
  rests on no fact about the machine" (a general practice). It is not offered
  for the backfill again. The reason lives in the case that wrote it.
- **`baseline.state: contradicts-claim`**: the probe's first value already
  says the claim is false. Either the probe is wrong or the premise moved
  before anyone wrote it down; either way the lesson is a `premise-moved`
  input the next night (3a.10.4). Run against the live ledger on 2026-10-30,
  `lrn-9b4250f5`'s first premise would land here.
- The record never stores probe output beyond `value_sha` and the short
  `shown` value. File text is never stored.

#### 3a.10.2 The probe catalog

Closed. A probe of any other kind, or with a field its kind does not name, is
refused when the premise is written (`bad-line` for an agent). One module,
`premises.py`, runs every probe; nothing else does.

| `kind` | Fields | What code does | Value |
|---|---|---|---|
| `path` | `path` | `os.lstat` | exists, type, symlink target |
| `file-match` | `path`, and one of `contains` or `line` (a literal) or `lines: "<a>-<b>"` | reads at most 256 KiB | `present`/`absent` for a literal; the sha256 of the line range |
| `json-key`, `yaml-key`, `toml-key` | `path`, `key` (dotted) | parses the file (YAML and TOML in a separate process, rule 2), reads one key | a single value when short and secret-scan clean, else its sha256; a section or list is its sha256 only (rule 5) |
| `systemd-show` | `scope: user\|system`, `unit`, `property` | `systemctl [--user] show -p <property> --value <unit>` | the value |
| `package` | `name` | `pacman -Q <name>` | the version |
| `which` | `name` | `shutil.which` on the probe's PATH | the resolved path, or `not-found` |
| `git-file` | `repo`, `path`, and `contains`, `line` or `lines` | `git --no-optional-locks -C <repo> rev-parse --verify --quiet HEAD:<path>`, then `cat-file -s` and `cat-file blob` on that object id (never larger than the read limit) | as `file-match` |
| `ledger` | `ref`: `lrn-…`, `lrn-…#follow_up`, or `stmt-…` | reads the ledger | a lesson's status and `superseded_by`; a follow-up's state; a statement's correction state; an id the ledger does not hold is `unavailable` (nothing is ever deleted, so it means the wrong ledger) |

Every probe obeys these rules, enforced by the runner, not by the writer:

1. **It never acts on the system.** No sudo or pkexec. No `systemctl` verb but
   `show`. No D-Bus method call (`busctl call` can start a service). No
   network. Never the tool a lesson is about (`foo --version` can write a
   cache or start a daemon; `package` reads versions instead).
2. Commands are argv lists built from validated fields, never a shell string.
   stdin is `/dev/null`, the environment is scrubbed, `LC_ALL=C`, and each
   probe has 5 seconds. A probe that blocks fails; it never hangs the sweep.
   *(S-259:)* A YAML or TOML file is parsed by self-learn's own Python in a
   second process, given the bytes on stdin, that may use 1 GiB and is killed at
   the bound: about a kilobyte of nested YAML merge keys kept a thread of
   `serve` computing until a restart, and one long dotted TOML key took over
   3 GB. A program that times out three times in a row is not asked again in
   that sweep (each probe was bounded, the sweep was not: a hung `systemctl`
   cost up to 15 s a lesson with the steward waiting), and neither is a file
   whose parse did.
3. **Credential paths are refused** when the premise is written: a basename of
   `.env` or `token.env`, `.credentials.json`, `hosts.yml`, an `id_*` key, and
   anything under `~/.ssh`. A path is absolute or starts with `~/`; a path
   with a `..` part is refused. *(S-259:)* So are the files that only hold a
   login (`.authinfo`, `.msmtprc`, `.s3cfg`, `.my.cnf`, `.boto` and their
   kind); shell files are not. *(S-113:)* **No probe reads
   the kept copies of model sessions** (`<cache>/sessions/`, the steward's
   own read fence, `Containment.read_denied`): the runner refuses a path
   whose resolved form lies there, a link into it included, as
   `unavailable` ("the path lies in a directory this caller may not
   read"), in the steward's `premise_probe` tool, the nightly sweep and
   the `premises` verb's apply-time probes alike (S-259: and in
   `self-learn premises check`, which had been missed). Otherwise a `file-match`
   would answer yes or no about another run's session.
4. **`unavailable` is its own answer.** A probe that cannot read its target
   (file gone, unit unknown, `systemctl`/`pacman`/`git` missing, timeout,
   parse error) yields `unavailable`, which is never read as "unchanged" and
   never as "changed". Four absences are values, because the probe read its
   whole target and the absence is what it observed: a `path` that is
   `missing`, a key not in a file that parsed, a package not installed, and
   a `which` name not on the PATH.
   *(S-113:)* **`missing` is a value only when the path's
   filesystem is mounted.** `lstat` cannot tell a deleted path from one on
   a disk that is not there (this host mounts two disks `nofail`, so a
   machine can run for days without one), and two daily sweeps would
   confirm the second as a move. So when a target is not found, the runner
   reads the mount table (`/proc/self/mountinfo`; the mount points
   `/etc/fstab` and the `.mount`/`.automount` units in
   `/etc/systemd/system` declare; three plain reads, once per sweep) and
   takes the longest mount point covering the target that is declared or a
   removable-media root (`/run/media/<user>/<label>`, `/media/<label>`;
   `/` never counts). When that filesystem is not mounted, or only an
   `autofs` trap sits there (an automount that did not mount), the answer
   is `unavailable` with cause `mount-absent` ("the filesystem mounted at
   M is not mounted"); when the mount table cannot be read, `unavailable`
   with cause `mount-unknown`. Otherwise the answer is unchanged: with the
   filesystem mounted, a gone path is still `missing` and moves as before,
   so a real deletion is never hidden. The same test sets the reason and
   cause of a content kind's "the file does not exist", of a `git-file`
   repository that is not there, and of a `which` name not found while a
   PATH directory lies on an absent mount (`unavailable`, not
   `not-found`). The cause is kept on the sweep's observation row
   (`cause`, `mount`, and `absent_since`, carried from row to row while
   the same mount stays absent). *(S-259:)* A probe never walks below an
   automount point that is not mounted, a link into one included: that would
   mount it, over the network for a share (rule 1); `which` asks this of the
   program's own path too, which may be such a link. It answers
   `mount-absent` without looking. `/run/media` is exempt from the rule that
   refuses `/run`, so a removable drive can be asked about at all.
5. Every stored value passes the secret scan or is stored as a hash only.
   *(S-259:)* A key probe shows a single value only. A section or list is
   compared by hash and never shown: `db` would answer what `db.pass` is
   refused for. Neither is a value that has a secret's name beside it or beside
   anything above it: a later list item (`--pin`, `4711`) or another value of the
   same mapping (`{"name": "SMTP_PASS", "value": {"raw": …}}`), nor the list item
   after a login option (`-p`, `-a`, `-u`, `--user`), nor any value holding `name=value`, `name: value` or `name
   value` where a key probe would refuse the name, nor one with a login option
   (`-p…`, `-u name:value`), nor `name:value` under a login key.

The steward still has no Bash tool. It runs probes through a read-only MCP
tool, `premise_probe`, on its session (`SessionSpec.mcp_toolset`, the way the
miner's tools are given): the same catalog, the same runner, the same rules.
It uses it to check a probe it is writing and to look at a premise while it
decides. *(S-113:)* A lesson's placement premises (`@reach`,
`@writable`, `@intact`, 3a.10.3) are shown as the last daily sweep judged
them, with its time; the tool never derives them itself (the derivation
walks the whole ledger, 35 s on the live one, past the tool's bound). Each
reading is `holds`, `moved` (confirmed, or first sight that the next sweep
confirms) or `unavailable`; a lesson placed again after its last row reads
`unavailable` until the next sweep, so an old placement's failure is never
shown as current, and a reading older than 48 hours says it is stale.

**Behaviour is written down, not probed.** "oo7-daemon can outlive a bus
restart" cannot be checked without restarting the bus, which a probe must
never do. Such a premise has `probe: null`. The brief shows it whenever the
lesson comes up for any reason; recurrence handling (`suspected-violation`,
`confirm-recurrence`) remains how behaviour is observed.

#### 3a.10.3 Placement premises: does it load, may self-learn write there, is its block intact

Every routed lesson whose destination is `claude-md` (any variant),
`skill-md`, `new-skill` or `hook` has the placement premises `@reach` and
`@writable`, and a `claude-md` or `skill-md` lesson also `@intact` (see the
list below the table). Code derives them on every sweep; they are never
written on the record and never set by a sheet. They answer "does the lesson still work where it sits", which the
lesson's own premises do not.

| id | Holds while | Moves when | `unavailable` when |
|---|---|---|---|
| `@reach` | `reachability.reachability_rows` says `reachable` for the lesson | it says `unreachable` | it says `unmeasurable` |
| `@writable` | a write to the lesson's target through the registration the write uses (the skills root for `new-skill` and `hook` whatever the lesson's scope, and for every skill-scope lesson; the project host or the user host otherwise) would pass S-80's check (`verbs._plain_write_check`, run read-only: the target is not a file git tracks in a `plain` host); a `new-skill` target is judged as the writer judges it: it holds when the skills root is `git`, and the tracked-file check is not asked (a plain root fails on the writer's own reason, which the route's G1 check on its tracked skill files would reach too) | that check would refuse the write; or, for `new-skill`, the skills root is registered `plain` ("self-learn writes the skills it owns only into a git-mode skills root") | the host or the target cannot be resolved |
| `@intact` | the compile record's verdict for the lesson's region (`compiled.verdict_for`) is `clean` or `stale` | the verdict is `edited`, or `missing` (the region is gone) | the verdict is `unknown` or `fresh` (nothing to compare against) |

- **They are judged by their current state, not against a stored baseline.**
  A placement premise that fails on two sweeps in a row makes a
  `premise-moved` input. Its version is the failing state (`@reach`: verdict
  and reason; `@writable`: the refusal's reason; `@intact`: the observed
  region's sha256) together with its **basis**, what the failure is a
  failure OF (`@reach` and `@writable`: the placement's `routing.routed_at`;
  `@intact`: the region's last compile-record entry), so once a run decides
  that state of that placement or that write of the block it is not offered
  again, a different failure is a new version, and the same failure after a
  reroute or a restore is new too (`steward_inputs._routed_basis`,
  `_intact_basis`). A failure decided by `no-action` or a park that clears
  and later returns on the same placement keeps its version, so it is not
  offered again until something re-decides the placement. Nothing is written to the
  ledger for them. A lesson that already fails when this lands is offered
  once, like a `contradicts-claim` baseline.
- **Hand-written changes (S-148, S-306).** For each active change, the
  daily sweep checks which placed lessons it resembles. Alongside the word
  comparison, cache the change's document vector by redacted text and model.
  Ignore old files containing lesson ids and scores, including empty maps.
  Each sweep scores the current indexed vectors of placed lessons and takes
  up to six at cosine 0.80 or higher per change. A failed embedding leaves
  the word comparison available and the sweep tries again next time.
- **A kept content premise holds (S-241, S-242, 2026-12-07).**
  `@canon` (S-148) and `@budget` (S-147) judge a lesson's content against
  something else, and the steward may keep the lesson where it is. A keep is
  read from the committed steward run records, nothing new is stored: an
  `applied` decision of a `premise-moved` input carrying the mover, whose
  case outcome is `no-action` or `route` (`placement_keeps.keeps`). The
  sweep's mover carries `marks` (short hashes and counts only: for
  `@canon` the change's hash and a hash of the lesson's body; for `@budget`
  the budget, the file's lesson words, the line's words and a hash of its
  text, and `routing.routed_at`), and so does the input row the run
  records. While a keep stands the sweep writes the premise as holding,
  value `kept:<case>`, so it is neither a failing placement for the
  overseer nor a mover in any later input of the lesson. `@canon`: any keep
  of the same change with the same lesson text stands. `@budget`: the
  newest keep stands while the budget, the placement and the line's text
  are the same and the file's lesson words are no more than at the keep.
  When a keep no longer stands the failing value gains `:after:<case>`, so
  it is a new input version, and the detail says what changed. Run records
  written before carry no `marks`; their mover's `now` text and `basis`
  are read instead, and what they cannot tell (the text hashes) is taken
  as unchanged. `@budget`'s failing value is `over:<budget>`; it no longer
  carries the month. The overseer's budget row lists, once, the lines kept
  since its last run (`kept_over_budget`).
- **One exception to `@reach`:** a `hook` lesson whose reason is
  `not-registered` or `no-registrations` while `overseer.hook_activation` is
  false holds. It waits for a person's switch; its placement is not broken.
  A guard that was switched off, or that only another machine switched on, is
  `inactive` (`os_fit.guard_reason`), so its `@reach` is unavailable.
- **`@intact` is about a person's hand edit inside the managed block.** The
  brief carries the region as it is on disk, the region the compiler renders
  from the ledger now, and the line diff between them. The input goes on each
  lesson whose entry line (the line carrying `(lrn-…)`) differs or is gone;
  an edit that touches no lesson's line (a line added between entries) goes
  on the region's first lesson in file order and says so. A `stale` verdict
  is a ledger-side apply that never landed, which an ordinary `recompile`
  repairs; it is not a hand edit and moves nothing.
- **Which lessons have an `@intact`.** Only those whose target has a
  managed region the compile record tracks: `claude-md` (any variant) and
  `skill-md` (`verbs._region_kind_for`), and, as amended by S-157, `new-skill`
  when its target already exists. Only creating a new scaffold remains outside
  the compile record (OUT-7 of `drafts/u-hostmode-git-optional-hosts-spec.md`). A `hook` lesson's
  script IS in the compile record (`region_kind: script`), and an edited
  script refuses later writes too, but it is a whole generated file rather
  than a block of lesson lines; giving it an `@intact` is left out of this
  build by choice (see "Not covered", 3a.10.9). Their `@reach` and
  `@writable` apply as above.
- **One region, one decision.** When the lessons of one managed region
  carry more than one `@intact` input (edits on several lessons' lines),
  those inputs are a **group**: they are offered together in one run, count
  as one against the nightly cap (3a.10.5), and are decided in one case
  whose `records` name every lesson in the group. When an earlier-precedence
  input takes any lesson of the group in a run (3a.10.7), the whole group
  waits for the next run. The reason is that a fold or a restore rewrites
  the whole region from the ledger (3a.10.7), so deciding one lesson's edit
  alone would erase the others. A group is planned as one packet unit; a
  group larger than a steward packet holds (`index.related.MAX_GROUP`) can
  never be offered whole, so its region stays `edited` and refuses writes,
  as it would without this check (see "Not covered", 3a.10.9).
- **A placement premise's `unavailable` is not a broken probe.** The WARN
  for three `unavailable` sweeps in a row (3a.10.5) counts written probes
  only. `@intact` is `unavailable` for every region that has no compile
  record entry yet, which is common, and a placement premise has no probe a
  steward could fix. `doctor` shows the count of placement premises that
  are `unavailable`, as information, not a WARN.
- `@reach` does not cover the `reference` destination: no lesson is routed
  there any more (S-77), and `reachability_rows` leaves it out by design.

#### 3a.10.4 What makes a lesson a `premise-moved` input

Three kinds of event, and no clock (the one clock, the rotation that
re-reads every placed lesson as a `premise-review` input, is at the end of
this section):

1. **A premise moved.** A premise with a probe, judged by its `holds_if`
   against its baseline, fails on two sweeps in a row (for `changed`: the
   value's hash differs from `baseline.value_sha` on both sweeps, and the two
   observations agree). A placement premise fails on two sweeps in a row
   (3a.10.3). A baseline in state `contradicts-claim` counts from the night
   after it is written.
2. **The lesson's follow-up was closed.** The record has a `follow_up_done`
   whose `done_at` falls on or after the day of the lesson's **last
   decision** (`steward_inputs.last_decision`). The last decision is the
   newest of `routing.routed_at` and the `opened_at` of a case that is not
   parked, whose `records` name the lesson, and whose outcome placed, moved,
   rewrote or retired it (`route`, `reject`, `retire`, `replaced`,
   `rehome`, `revise`), on whatever input it was decided. A case that
   deferred it, a parked case, and a `no-action` case (a dismissed suspect,
   a recorded recurrence, an extract case) did not decide what the lesson
   rests on, so they do not count; nor does a history entry (a `routing` or
   `reconsidered` entry is dated when its case APPLIED, which can be weeks
   after the case froze its facts, and the case itself is counted; a
   `moved` entry is filing), nor `last_confirmed` (a person saw the rule
   working, which says nothing about the facts a follow-up closed on).
   `done_at` is a date, the UTC day the verb wrote; the last decision's
   timestamp is moved to UTC and its day taken, the two days are compared,
   and the same day counts as after: a lesson decided and closed on one day
   is offered once rather than missed. What stops the
   input coming back is its version (3a.10.7): a run that decided it
   (applied, parked, refused or abandoned) is never offered it again, while
   a follow-up closed again with other words is a new version. Until a case
   that counts dates after it, the closed follow-up rides along with any
   later `premise-moved` input on the lesson, so the steward sees it again.
   One decision of a combined input (a closed follow-up and a moved premise
   together) settles both, whatever its outcome: the input row names the
   follow-up's own version in `settles` (3a.10.7), and the run records that
   version as decided too (`steward._terminal_versions`). A settled
   follow-up therefore neither returns as a follow-up-only input after a
   `no-action` decision (which does not count as a last decision) nor rides
   along on a later premise move of the lesson
   (`steward._premise_moved_unit_lists`). (S-114; it replaces the
   one extra look the 2026-10-31 integration accepted as its decision 10.)
   This needs no premise and no sweep. It is a standing rule, so a follow-up
   closed before this landed is picked up on its first night (on 2026-10-30
   that is `lrn-9b4250f5` only: `lrn-25968266` was decided by a case after
   its follow-up closed, and `lrn-6883f824` is superseded).
3. **A ledger premise moved.** A `ledger` probe's value changed: a lesson it
   names was retired, replaced or superseded, a statement it names was
   corrected, a follow-up it names was closed. These do not wait for a
   second sweep.

**Not a trigger:** a change to the record's `env` pins. Tools update often,
and re-deciding every lesson that names Hyprland on each update would be
churn. A premise that really depends on a version says so with a `package`
probe and `holds_if: version`; otherwise the pin is shown as context the
next time the lesson comes up, and that decision refreshes it.

**Periodic re-reading: the rotation** *(S-114; the premises
design's lane P1, on by default at 90 days by the orchestrator's decision of
2026-10-31, under the user's "build the rotation setting")*. Every placed
lesson, not only one with nothing to probe, is offered to the steward to be
re-read whole as a `premise-review` input: a probe is written narrow and
watches one line, a wrong probe holds for ever without saying so, some drift
no probe sees (a corrected statement, a newer lesson saying the opposite, a
tool that behaves differently), and the question was always "still accurate
or relevant".

- **The last look** (`steward_inputs.last_reviews`) is the newest of
  `routing.routed_at` and the `opened_at` of ANY intact case whose `records`
  name the lesson: any kind, any outcome, a parked or superseded one
  included. It is broader than the last decision (event 2 above) on
  purpose: a `no-action` extract or review case read every sentence, and a
  parked case hands the lesson to the overseer, whose decision is the next
  look. So the backfill's extract case is every lesson's first look, and
  the rotation is idle for about the first three months after it.
- **Due.** A live placed lesson is due once its last look is at least
  `premises.rotation_days` old (3a.10.9). A lesson with a written probe
  `unavailable` on three sweeps running (a broken probe, 3a.10.5 (3)) is due
  now, whatever its age, so a broken probe is fixed without a person.
- **Never offered:** a lesson the overseer holds (S-81); one an earlier input
  of the run takes; one with an undecided `premise-moved` input, taken or
  waiting; one that is still a `premise-extract` candidate (no `premises`
  key and its extract version undecided, or its record not committed): the
  extract is its look. A lesson whose extract version became terminal
  without premises being written (a parked, refused or abandoned extract)
  IS offered, and its review must write them.
- **Order.** A broken probe first, then a lesson whose premises hold no
  probe (none recorded, `[]`, or every entry `probe: null`), then the rest;
  in each, the longest since its last look first.
- **Identity.** `review:<last-look day>:<cycle>`, cycle =
  floor((today - last look) / rotation_days), at least 1. A run that
  commits any case on the lesson moves its last look (cycle 0: not due); a
  refused or abandoned run commits none, so that version is decided and the
  lesson returns one period later, never the next night; a changed period
  changes the cycles. A broken-probe review is
  `review:broken:<sorted premise ids>:<hash of their current questions>`:
  decided once, it is not offered again while the same probes stay broken
  (the lesson then waits for its age), and a rewritten probe that breaks
  again is a new version. (The design named "the first unavailable
  `observed_at`" here; the cache keeps three observations per probe, so
  that time slides every night and would re-offer the lesson nightly.)
- **Pace.** At most `premises.rotation_per_night` reviews a run (3a.10.9;
  `auto` = ceil(live placed lessons / rotation_days) + 1, 3 at 149 lessons).
  Reviews ride along: when anything else makes the steward due, its run
  takes them into the same packets (about $0.5 a lesson instead of a
  session's $1.5-2 start). By themselves they make the steward due only
  when the oldest due review is `ROTATION_GRACE_DAYS` (7) days past due
  (a broken-probe review counts from its last look), and that is asked only
  after the cooldown and every cheaper reason (`serve._steward_is_due`).
  Never while the quota is 0: that run would take no review and end
  `idle`, which arms no cooldown, so it would start again every tick
  (fix round 1 of the lane's gate).
- **The brief** (`steward_inputs.render_premise_review`) has no transcript
  pack: why now (the last look, by what, the period, or the broken probe),
  every written premise with the daily check's latest verdict and the
  placement premises' latest state from the cache, the "What would change
  this decision" bullets of up to three covering cases, `env` pins, an open
  follow-up, the recorded generality, the recurrences recorded since the
  last look, and how to decide (3a.10.7).

#### 3a.10.5 Holding churn down

1. **Written premises fire on a change, not a state.** Only a change from the
   recorded baseline counts, and every decision re-records the baseline, so a
   decided change never fires again.
2. **Two sweeps in a row** before a probe or placement change counts (a
   service restarting, a file in the middle of an edit).
3. **`unavailable` never makes an input.** Three `unavailable` sweeps in a row
   for one written probe show as a broken probe in `doctor` and `--selftest`,
   and in that lesson's brief the next time it comes up, where the steward
   fixes or drops the probe. Placement premises do not count toward it
   (3a.10.3). *(S-113:)* A `mount-absent` row (3a.10.2 rule
   4) is **waiting, not broken**, for 30 days (`MOUNT_WAIT_DAYS`) from the
   first sweep that found that mount absent, measured to the newest row;
   after that it counts again, so a disk removed for good whose fstab line
   was kept becomes a question about the lesson. One predicate,
   `premise_sweep.broken_tail`, decides "broken" for `doctor`, the
   steward's briefs (`steward_inputs.broken_probes`) and the overseer's
   facts alike.
4. **`on_change: refresh`** premises (a version pin, the hash of a file where
   any edit is uninteresting) are re-baselined by code, with no model call:
   the sweep writes the new baseline under the commit lock with the subject
   `self-learn: premises refresh lrn-<id> <premise ids>` and the old and new
   shown values in the body. These are the only ledger writes the sweep
   makes. The steward chooses `refresh` when it writes the premise.
5. **Rates.** At most 10 `premise-moved` inputs a night (the rest wait, the
   longest-moved first; an `@intact` group counts as one, 3a.10.3); at most
   one re-decision per lesson per 7 days triggered by a probe, `@reach` or
   `@writable`, since those follow values that can drift back and forth.
   Follow-up, ledger and `@intact` events are not held by the 7-day rule:
   each is an act by a person or a ledger verb, and an edited region refuses
   every later write to its target until it is decided (the compile
   record's `edited` verdict, `compiled.refuses`).

Probes are written narrow: a `file-match` on the line that matters, not a
whole file's hash; never `host.<path>.head`, which moves on every commit.

#### 3a.10.6 The sweep job and the read verb

- A `serve` job, `premises`, in the same one-job-at-a-time tick as the miner,
  worker, steward and overseer (`13-hosting-and-separation.md` §5): no new
  process, timer or unit. It is due once a day and runs before the steward's
  nightly slot, so a change it confirms is decided the same night.
  `serve._steward_is_due` counts selectable `premise-moved` and
  `premise-extract` inputs like its other inputs; a `premise-review` input
  only once it is 7 days past due (3a.10.4).
- Observations go to the cache, `<cache>/premises/observations.jsonl`, the
  last three per probe and per placement premise (`NOT_REPO_TRUTH`). Each failing
  placement row carries `failing_since` forward while the value keeps failing
  on the same placement. A different value, a successful check or a new route
  starts a new count. An unavailable reading breaks confirmation. It carries
  `failing_since` and `failing_value_sha` separately from the measurement so
  the same failure can recover its date after any number of missed nights.
  It still needs two successive failing readings to confirm. After a gap, or
  for a failure already in progress in an older cache, carry
  `failing_since_lower_bound: true` with the oldest matching date. The steward
  uses that date in `Movement.since` for ordering and `since_lower_bound` to
  qualify it in the brief. Losing
  the cache delays a trigger by a day; the baseline is on the record.
- **`self-learn premises check [--id lrn-…] [--json]`** is a read verb: it
  runs the probes and placement checks now and prints each claim, baseline,
  current value and verdict (`holds`, `moved`, `unavailable`, `no-probe`), except
  that `@canon` shows the last sweep's recorded observation and its date.
  It writes nothing, not even the cache, so it
  is safe on the live ledger under the standing override prefix, and it
  works with `premises.enabled` false.
- `doctor` and `--selftest` gain one row: probes `unavailable` on three
  sweeps in a row (a WARN naming each), placement premises failing, how many
  placement premises are `unavailable` (a count, not a WARN, 3a.10.3), how many
  placed lessons have no `premises` field yet, and when the sweep last ran.
  *(S-113:)* Probes waiting for an unmounted filesystem
  (3a.10.5 (3)) are an INFO per mount point, `waiting-for-filesystem: <M>
  not mounted (N probe(s), since <first>)`, never a WARN while they wait.
  *(S-114)* And the rotation: `rotation: every N days, Q a night;
  M due, oldest overdue D days; K reviewed in the last 30 days` (reviewed =
  a committed run decided its `premise-review` input applied or parked; D =
  days past the age at which the lesson would be offered anyway, for a
  broken-probe review its days since the last look less the period, at
  least 0: how long a probe has been broken is not kept), a
  WARN when the oldest due review is overdue by more than the period itself
  (the steward is not running, or a number set by hand is too low), INFO
  `off` when the period is 0.

#### 3a.10.7 The steward's part

**Three input kinds** join the table in §3a.8:

| `kind` | What | Identity (`version`) |
|---|---|---|
| `premise-moved` | a routed lesson with a moved premise, a closed follow-up, or a moved ledger premise (3a.10.4) | `premise:<12 hex>`, a hash of the moved premises -- a written premise as `(premise id, current value hash, baseline observed_at)`, so a value that comes back after two decisions is a new version; a placement premise as `(premise id, failing value hash, basis)`, 3a.10.3 -- and, while the follow-up rule holds (3a.10.4) and no run has settled it, the closed `follow_up_done` block (its action, gate, notes and `done_at`); `steward_inputs.premise_moved_version`. A row that carries both a follow-up and a moved premise also names, in `settles`, the follow-up-alone version, which its one decision settles (3a.10.4 (2)) |
| `premise-extract` | a routed lesson with no `premises` field (the backfill) | `extract:<the record file's committed blob>` (the prefix keeps it apart from a `lesson` input's bare blob) |
| `premise-review` | a live placed lesson whose last look is a whole rotation period old, or one with a broken probe (the rotation, 3a.10.4; S-114) | `review:<last-look day>:<cycle>`, or `review:broken:<premise ids>:<12 hex>` (3a.10.4) |

A record is still in at most one input per run, taken in the order
reconsider, lesson, suspected violation, premise-moved, premise-extract,
premise-review. An
`@intact` group (3a.10.3) is offered whole or not at all: when an earlier
input takes one of its lessons, the group waits for the next run. A lesson
the overseer holds (S-81) is no input of either kind, and an `@intact`
group with a held lesson waits until the hold ends.

**The `premise-moved` brief** shows the lesson with its line numbers; each
premise with its baseline, its current value, and when each was observed;
the closed follow-up with its `done_note` while the follow-up rule holds
(3a.10.4); the `what_would_change`
lines of the case that covers the lesson; any `env` pins; every probe
`unavailable` three sweeps running; and, for `@intact`, the two regions and
their diff (3a.10.3). The other briefs of a lesson whose follow-up closed
(a reconsider, a suspected violation) show the closed follow-up as context
only while it is undecided (`steward_inputs.open_followup_ids`), and say
that a case there that places, moves, rewrites or retires the lesson is its
last decision and so ends the follow-up check.

**The case.** For `premise-moved`: a `kind: reconsider` case superseding the
newest case that covers the lesson, when that case is one a reconsider may
supersede (S-88's test, §3a.2). *(S-114)* Among those, the newest
whose outcome decided what the lesson says (`route`, `reject`, `retire`,
`replaced`, `rehome`, `revise`) is preferred, and only when none did is the
newest of any outcome taken: an extract or review case (`no-action`, no
`supersedes`) is records-only, and superseding it would leave the routing
case standing. Otherwise a `kind: resolution` case: S-88's
rule for a deferred lesson no case covers, extended to a routed lesson on
this input (46 of the 149 placed lessons had no covering case on
2026-10-30). For `premise-extract`: a `kind: resolution` case with outcome
`no-action` and no `supersedes`, holding the `premises set` line; the
placement decision stands, and this case only records what the lesson rests
on. A steward who finds the lesson already false while writing its
premises does not change it in this case, because the authority to change a
placed lesson comes only with a `premise-moved` input. It writes the
premise that is now false with a probe that shows it: the runner records
that baseline as `contradicts-claim` (3a.10.1), and the lesson is a
`premise-moved` input the next night, decided as below. When no probe in
the catalog can show it, the steward parks the case (`authority-unclear`)
with the evidence, for the overseer. The `premise-moved` brief shows the `what_would_change`
lines of every case covering the lesson that is not superseded, so an
extract case never hides the routing case's prediction. A lesson with a
`premise-moved` input waiting under the nightly cap is not offered for
`premise-extract`. For `premise-review` *(S-114)*: the extract's
shape (`kind: resolution`, `no-action`, no `supersedes`), and on the lesson
at most one `premises` line (`set` or `rebaseline`), REQUIRED as a `set` when
the lesson has no `premises` key, and at most one `note`
(`steward._premise_review_problem`, with a repair-turn message). A
`replace` or a merge through `also`, `retire`, `route`, `reject`, a move or
a `restore-region` is refused by name: the authority to change a placed
lesson still comes only with a `premise-moved` input. A sentence found false
goes through the extract's evidence path: a premise whose probe shows it
(including a `package`/`which`/`path` premise for a tool that is gone, or a
`ledger` premise on a corrected statement or a superseding lesson), recorded
`contradicts-claim`, so the lesson is a `premise-moved` input the next
night; when no probe can show it (behaviour, an overlap with another placed
lesson, which is the overseer's merge), the case is parked
(`authority-unclear`). A review's `no-action` is not a last decision. No
new `trigger` value. The outcomes of a
`premise-moved` case:

- `no-action`: the lesson stands. The sheet must re-record every moved
  written premise the lesson keeps, or the runner refuses the case
  (otherwise the same change comes back every night): `rebaseline` for a
  premise judged by its value (`holds_if: changed`), `set` (rewritten or
  dropped) for one judged by its claim, whose claim is false now and so
  cannot be rebaselined. A placement premise needs no rebaseline. On an
  `@intact` input leaving the block as it is is not an answer: an edited
  region refuses every later write to its target, so the case folds,
  restores or parks; a case whose lessons are all restored has outcome
  `no-action` and its `restore-region` lines are the answer.
- `replaced`: a `replace` item narrows or corrects the words, with every idea
  of the old text accounted for in `decision.rewrite` (S-85).
- `retire`: the premise is gone for good, or another surface now covers the
  lesson (the routing case of `lrn-9b4250f5` predicted "retire this entry as
  covered by the host").
- `route`: the lesson moves (`batch` applies it as `reroute`). This is the
  answer for a lesson that no longer loads (`@reach`), or one that sits in a
  file self-learn may not write (`@writable`, usually to `claude-md:local`;
  S-89 leaves the removal from the tracked file uncommitted for a person).
- `parked` when the steward cannot tell.

**Authority.** On a `premise-moved` input the steward may narrow, rewrite,
move and retire a placed lesson itself, without waiting for the overseer,
because the evidence is an observed fact about the system, not a judgment
about wording. Merging placed lessons stays the overseer's. Every such case
is `provisional` until the overseer examines it (S-65), and it enters the
overseer's weekly sample like any other case.

**The `premises` sheet verb.** Keys `id` and `action` (both required), and
`premises`, `ids`, `because`, `note`:

- `action: set` writes the whole list (`premises: […]`, which may be `[]`).
  The runner validates every entry against 3a.10.1 and 3a.10.2, then runs
  each probe once and writes `baseline` and `decided_at` itself; a sheet that
  writes either is refused. A first value that contradicts the claim is
  recorded as `contradicts-claim` (3a.10.1).
- `action: rebaseline` with `ids: [p1, …]` runs those probes now and writes
  their baselines. A probe that answers `unavailable` cannot be a baseline:
  the line is refused (`bad-line`), and the steward fixes or drops the probe
  with a `set`. A premise judged by its claim whose claim is false now
  (its baseline would be `contradicts-claim`) cannot be rebaselined either
  (`bad-line`): the lesson would stand on a false claim for good; it is
  rewritten as what is true, or dropped, with a `set`.
- `action: restore-region`, only on an `@intact` input for that lesson's
  region: the ledger's text wins over the hand edit. In one lock span the
  verb adopts the region as it stands (S-83's adopt, that one region key) and
  re-renders that one target from the ledger. It writes no `premises`; it
  belongs to this verb because it answers a placement premise. The
  whole-region rule below binds it.

  This is a narrow exception to the refusal of `recompile` inside a sheet
  (`batch.REFUSED_VERBS_LITERAL`, S-29/Y-17). That refusal exists because
  an adopt nobody named silently accepts a hand edit (S-75 (2)) and a full
  recompile reaches every host (S-83). `restore-region` names its one
  region key, runs only on an `@intact` input whose brief showed that
  region's diff, re-renders only that target, and requires the edited
  region quoted in the case, so the edit it overwrites is named, kept and
  reviewed. `recompile` itself stays refused.

One verb, one commit per line (`self-learn: premises <action> lrn-<id>`),
under the commit lock, reachable in the lock-obligation walk like every other
ledger-mutating surface; a dry run previews it. It is open to the steward,
the overseer and a person's `batch`; a person has no other CLI writer for it
in this build.

**Folding a hand edit into the lesson.** On an `@intact` input the steward
may instead take the person's edit into the lesson: a `replace` item with
`adopt_region: true`, whose new text says what the edit says. Its apply
adopts the lesson's region first (the same S-83 adopt) and then compiles the
new lesson, so the edit becomes the lesson. `adopt_region` is refused
(`bad-line`) for every other actor, on every other input, and when the
`replace` does not name a lesson whose region the input says was edited.
Folding is the expected answer when the edit is consistent with the lesson,
because a hand edit is usually a correction (the keyboards path fix of
2026-10-08 was); restoring is for an edit that contradicts the lesson or is
not a change to a lesson.

**The whole-region rule** (binds both a fold and `restore-region`). The
compiler renders the whole managed region from the ledger
(`verbs._expected_managed_region`), so either one overwrites every line of
the region, not just the lesson's own. The runner therefore refuses
(`bad-line`, naming the region and the lines) an `adopt_region` or a
`restore-region` unless:

1. the region on disk is still the one the input saw (its sha256 is the
   input's version for `@intact`); a newer hand edit is a new input the next
   night;
2. every hand edit in the region is decided in the same case: each lesson
   whose entry line differs or is gone has a fold or a `restore-region` line
   there, and an edit that touches no lesson's line counts as decided by the
   line for the lesson it was put on (3a.10.3). A region that is `missing`
   (the whole block is gone) has no text to fold, so its answer is a
   restore or a park; and
3. the case's evidence quotes the edited region as the brief gave it, for
   a fold as for a restore, so a person's words that the re-render drops (a
   line added between entries, a part of an edit the new lesson does not
   take) survive in the case even in a `plain` host with no git history.

The group rule (3a.10.3) is what makes 2 reachable: every edited lesson of
the region arrives in the same run. A fold and a restore may sit in one case
for two lessons of one region; the adopt runs once.

**Writing premises.** With every `route` the steward writes the lesson's
premises in the same case: a `premises set` item with the claims, and a probe
where the catalog can express one. A `what_would_change` line of that case
whose condition a probe can express names the premise's id (at route time
the case id is not known yet, so a premise's `source:` naming a case is
written only when the case already exists, as in the backfill). Facts about
where the lesson sits are the placement premises' (3a.10.3), never written.
A lesson whose content is general practice gets `premises: []` and is not
offered again. The method asks for premises with every route; nothing
enforces it at the route, and a route that wrote none is caught by the
backfill.

**`premise-extract`: the backfill, and premises written at route time** *(S-104; unit U6; design
D10).* A placed lesson with no `premises` field is offered so its premises get written: the lessons
placed before premises existed, and any lesson a later route placed without them (the steward's method asks for
a `premises set` line with every `route`; a route that wrote none is caught here, so nothing enforces it at the
route). Selection (`steward._premise_extract_inputs`): ROUTED, the frontmatter names no `premises` key, not held
by the overseer (S-81), not named by an earlier input of the run, and not a lesson with a `premise-moved` input,
whether taken tonight or waiting past its nightly cap (`steward._premise_inputs`); the version is
`extract:<blob>` (the prefix keeps it apart from a `lesson` input's bare blob), read for every candidate in one
`ls-tree` call, and an uncommitted record waits. Order: `generality: environment-specific` first, then a lesson
whose intact, unsuperseded covering case wrote "What would change this decision" lines, then the rest; in each,
the longest-placed first (about 15 nights for the 149 placed on 2026-10-30). Pace: at most
`premises.backfill_per_night` per run (3a.10.9); off when `premises.enabled` is false. `serve._steward_is_due` counts the input
like a reconsider input (due once the cooldown has passed), asking only when nothing else already decides the
answer, unordered and stopped at one. The brief is the lesson, then `[what to write]`: its recorded
generality, its OPEN follow-up (a condition the placement waits on is usually a premise), its `env` pins, the
"What would change this decision" bullets of up to three covering cases, numbered from 1 so a premise can name
one (`source: <case>#what_would_change[<n>]`), and `[how to decide it]`; no transcript evidence pack. The case
(`steward._premise_extract_problem`, a stage check with a repair-turn message) is `kind: resolution`, `outcome:
no-action`, no `supersedes`, and its sheet holds exactly one line for the lesson, `premises` with `action: set`
(the list, or `[]` with the reason in `because`); any other line on it -- a `replace` or a merge through `also`,
`retire`, `reject`, a move, a `note`, a `rebaseline` -- and a `kind: reconsider` case are refused, because the
authority to change a placed lesson comes with a `premise-moved` input. A parked case is not judged. A lesson the
steward finds already false is written with a premise whose probe shows it: the verb records the first value as
`contradicts-claim`, and the lesson is a `premise-moved` input from the next night (3a.10.4). An extract case's
`no-action` is not a decision about what the lesson rests on (`steward_inputs.last_decision`).

#### 3a.10.8 The overseer's part

Premise cases are cases, so they enter the weekly sample unchanged. Phase B's
facts gain: placed lessons with no `premises` field; probes `unavailable`
three sweeps running; failing placement premises; the week's `premises
refresh` commits (code-only changes, so they can be reviewed); and
*(S-114)* the rotation (`rotation`: period, nightly quota, due,
oldest overdue, reviewed in the last 30 days, or `off`).

#### 3a.10.9 The switch and the limits

- **`premises.enabled`** (tier C, default **true**) gates the sweep job and
  both input kinds. With the default, the sweep, the follow-up rule and the
  backfill run from the first night after landing, with no step by a person;
  setting it false is the rollback. It is tier C: S-92 refuses a tier-C
  `config set` or `config unset` from an agent's shell unless the ledger holds
  the user's standing grant (§3a.3a, S-109); under it an agent
  sets it with `--note <reason>`, recorded `By: agent` and `Grant: <statement
  id>`, and it stays the rollback switch. `premises check`, the `premises` sheet verb and a steward
  `--dry-run` work with it false.
- **`premises.backfill_per_night`** (tier C, default 10; 0 pauses the
  backfill while the rest of the check runs): how many `premise-extract`
  inputs a run is offered (3a.10.7). Agents set it only under the user's
  standing grant with `--note` (S-92 as amended by S-109). It is a
  setting rather than a constant by the user's 2026-09-20 rule that numbers
  which size a step are not hardcoded, and the shared steward test helpers
  pause it.
- **`premises.rotation_days`** *(S-114)* (tier C, default **90**;
  0 turns the rotation off): how many days after its last look a placed
  lesson is offered to be re-read (3a.10.4). On by default: the backfill's
  extract case counts as each lesson's first look, so nothing is reviewed
  for about three months anyway, with no later step by a person.
- **`premises.rotation_per_night`** *(S-114)* (tier C, str,
  default `auto`, or a whole number written as text, so quoted in
  `config.yaml`: an unquoted number is not text and reads as `auto`): how many
  `premise-review` inputs a run takes. `auto` = ceil(live placed lessons /
  rotation_days) + 1, so a backlog drains and the number grows with the
  ledger without a person; a number overrides it; anything else reads as
  `auto` (and `config set` refuses it). The `overseer.skill_writing`
  precedent for a str setting with an `auto` value.
- No money budget (the user's 2026-09-13 ruling for the steward and the
  overseer). The sweep makes no model call; model calls grow only with real
  changes (`premises.changed_per_night`, 10 a night by default, tier C, S-290), with the backfill
  (`premises.backfill_per_night`, 10 a night by default, for about two
  weeks), and with the rotation (about 1.7 lessons a night at 149 lessons
  and 90 days, roughly $25 a month of subscription usage, riding in packets
  the steward already runs), inside the steward's existing packets.

**Not covered.** A premise about behaviour (`probe: null`) is never checked
by code. The miner does not yet tell the sweep that a session touched a path,
unit or package a premise names (planned for after a month of sweep data,
code-only, with no change to `miner-output/1`). The sweep sees only the
machine it runs on; a lesson about another machine has only `probe: null`
and `ledger` premises. A case on another input (a reconsider, a lesson, a
suspected violation) that rewrites, moves or retires the lesson after its
follow-up closed counts as its last decision (3a.10.4); that input's brief
shows the closed follow-up and asks for the check there (3a.10.7). A hook's
script has no `@intact` (3a.10.3). An `@intact` group larger than one
steward packet (`index.related.MAX_GROUP`) is never offered whole and stays
`edited`, as it would without this check. A skill or plugin a person
switched off reads as `@reach` unreachable (`skill-override-off`,
`plugin-disabled`); the method tells the steward to park rather than move
the lesson out from under the person's switch.

### 3a.10a The lesson-header copy *(S-205)*

Cache only, never ledger truth. `record_cache` keeps a plain, read-only copy
of each lesson's parsed header so that a process parses only the lessons
whose text it has not seen; `Record.from_path` is its one caller. Deleting
the file costs one slow read and changes no answer.

- **The key** is the SHA-256 of the lesson file's exact text. The lesson
  file is read on every `Record.from_path`; nothing looks at a lesson's
  path, size or timestamp.
- **What is kept.** A copy is offered only after `Record.from_text` parsed
  and validated the text, and is kept only when (a) every value in the
  header is a string, an `int`, a `bool`, null, a list or a mapping with
  string keys, and (b) writing the plain copy out gives, byte for byte, what
  writing the real header gives. Rule (b) is what makes a value read from a
  copy through an accessor and written back by a verb come out the same as
  it would from the real header: a comment, a quoting style or a `|` block
  rides on the round-trip parser's own values, and a header that has one is
  not kept. A text that cannot be kept is recorded as such, and is parsed in
  full on every read.
- **Reads only.** A record built on a copy serves its read-only accessors
  from it. The first use of the real header (every setter, `validate`,
  `to_text`, `write`, any use of `_fm`) parses the text in full and switches
  the record to it. `Record.from_text` and `parse_record` never use a copy.
- **The file** is `<cache root>/records/headers-<code>.json`, written 0600
  by atomic replace, JSON and never a pickle, with a checksum of its
  entries. `<code>` is a signature of every source file of the package
  (relative path, size, modification time), the YAML library's version and
  the interpreter, taken when the module is imported: other code uses
  another file. A file that is malformed anywhere, or whose checksum does
  not match, is ignored whole; an entry that does not decode to a mapping is
  a miss. A command saves once as it exits and a long-lived process at most
  every 60 s, each merging with what the file holds then. An entry nothing
  has used for 7 days is dropped at a save, and so is another code's file
  nothing has written for 7 days.
- **The switch.** `records.disk_cache` (bool, default on; tier A;
  `SELF_LEARN_RECORDS_DISK_CACHE`): off, the file is neither read nor
  written and every process parses every lesson. A running process asks the
  setting again every 5 s and, finding it off, forgets what it holds. Off
  leaves the files where they are.

### 3a.10b The host service's read listener *(S-207)*

The web UI displays and parses; it does not gather (the user, 2026-11-30:
"web ui is web ui. it handles displaying and parsing data, not gathering
it."). What a page shows is gathered by the host service (`self-learn
serve`), which is already running with the code loaded, and handed over on
request. `reads` is the listener, `reads_wire` the wire and the client.

- **Where.** A Unix stream socket, `reads.sock`, in the ledger's own cache
  folder (`<cache root>/home-<fingerprint>/`, beside the service's
  heartbeat), mode 0600. No listener on Windows.
- **The wire.** One request and one answer per connection, each one line
  of JSON. Request: `{"v": 1, "home": <ledger folder>, "read": <name>,
  "args": {...}}`. Answer: `{"v": 1, "ok": true, "data": ...}` or `{"v": 1,
  "ok": false, "kind": <why>, "error": <one line>}`.
- **The reads.** Each is the value its command prints as JSON, made by the
  function the command calls, so the two cannot differ: `attention`
  (`attention --json`, no arguments), `list` (`list --json`; arguments
  `include_deferred`, `surface_fill`, `record_id`, `surface_fill_id`),
  and, *(S-208)*, `status` (`status --json`; `fast` for
  `--fast`), `report` (`report --json --no-flush`), `mine-status`
  (`mine status --json`) and `config` (`config get --json`). The last
  four use the service's own cache folder and environment, and refuse
  with `wrong-home` when the service's environment names another ledger
  than the one it serves. `config` rows are the settings as the service
  sees them, which is what its jobs run with. A lesson's page reads
  (`locate`, `record`, `lessons`, `buckets`, `bucket`) and an inbox
  item's page reads (`inbox-item`, `packet`, `weekly-report`,
  `host-state`) are below, and then the remaining pages' reads.
  Nothing that writes to the ledger, takes the commit lock, or starts a
  job or a model call is ever offered. An inbox item's packet is offered
  for ledger-only items and for transcript quotes within the budgets below.
  Named files and larger transcript reads go to a command the UI can stop.
- **`rule-use`** (2026-12-24). Optional integer `days` (1–36500, default
  30). Returns `as_of`, `window_days`, earliest inventory `observed_since`,
  `observed_sessions`, `unobserved_sessions` (dated sessions only),
  `look_back` (`complete` and `files_left`, null remaining count before
  initialization or when unavailable) and `rows` for every live rule with its place, routing
  and compiled word count (null for scripts). In the trailing UTC window
  `reached` counts distinct observed sessions overall and per way (11 §4.3).
  `set_off` counts sessions with on-demand rules loads, skill opens or hook
  messages. An unconditional rules file has no observable trigger. Only
  hooks have warning and block totals. A silent hook leaves
  no trace. Unobservable figures have `observable: false` and null counts.
  `judged` counts the nightly reader's sampled opinions from filed `fire`
  events with evidence of presence. `judged_absent` and `judged_unknown`
  give the same figures separately for absence and unknown presence.
  All three include predecessor checks. For older events without `presence`,
  consult the session inventory for the original id before following any
  replacement. A missing hook or reference id leaves presence unknown
  (11 §4.3). Even a credited check cannot prove compliance.
  In `came_back`, a dismissal with basis `hook-silent` is left out: nobody
  said the problem came back. `open` counts undecided `recurrence-suspect`
  nonces of any age. All other fields use the original report time within the
  window, with `reported = accepted + dismissed + open_in_window`.
  *(S-263.)* `occasions` says what the lesson's occasions show: the
  moments its situation came up, from `fire` events carrying `result` (11
  §4.3), which `judged` leaves out. It holds `state`, the counts `came_up`,
  `sessions`, `present`, `absent`, `unknown`, `hook_silent`, `followed`,
  `ignored`, `problem`, `unclear`, `present_followed` and `checked`, then
  `last_at`, `searched_at` (the last search in the lesson's present wording,
  covering both Trigger and Instruction or both Fact and Context, S-306),
  `reason` and `sentence`, one plain line for the owner. Only occasions inside
  the window, by `occurred_at`, and since the current placement count, and one
  set aside with `dismiss-suspect` does not. The first state that holds is
  given (`occasions/states.py`):

  | `state` | When |
  |---|---|
  | `misplaced` | the lesson was absent and the trouble happened, checked, once or more |
  | `too-weak` | the lesson was present and was ignored or the trouble happened, checked, in two or more sessions |
  | `hook-gap` | the lesson's hook said nothing, once or more |
  | `fine-without-it` | five or more in three or more sessions, always absent, no trouble; `unclear` ones do not count towards the five or the three *(S-301)* |
  | `working` | present and followed, once or more |
  | `came-up` | it came up, and nothing above holds |
  | `not-needed` | it did not come up, and we looked: at least 80% of the pieces due were read, a search in the present wording finished in the last 30 days, and the lesson has been in place 30 days |
  | `not-looked-enough` | nothing is counted, and we cannot say more; `reason` says why |

  `reason` is the first of these that holds: `no-placement-date` (no usable
  placement date, so nothing can be counted), `came-up-earlier` (a shorter
  window was asked for, and it came up earlier in the last 30 days),
  `cannot-tell` (a second look could not establish whether the lesson applied
  within the current placement and the last 30 days, S-296),
  `found-not-counted` (the last search found a moment and none is counted, which
  stands until the next search), `nothing-recorded`, `reader-off`,
  `too-little-read`, `files-held` (some transcripts could not be read yet, so
  the share is unknown), `too-new` and `not-searched`. Whether a lesson did not
  come up is always judged on 30 days, whatever `days` is. A search dated in
  the future is ignored, and so is an occasion with no usable `occurred_at`.

  The thresholds are starting choices, not measurements. Silence is never a
  reason to move, reword or retire a lesson. `occasion_coverage`, beside
  `rows`, says how much was read: the counts of pieces (`due`, `read`,
  `waiting`, `failed`, `expired`, `skipped`, `held`, `share`, `since`,
  `reader_checked`, `reader_missed`), `reader_enabled`, `search_enabled`,
  `embedding` (this month's embedding spend) and a `sentence`. It covers at
  most 30 days, because older work is not kept. `skipped` counts only work
  from before S-309, when half of the agents' own work was never due (12 §15);
  it is not part of `due`, and the sentence mentions it while it is above zero. It is null when
  nothing was ever recorded or the cache cannot be read.
  Only judgements follow replacements. `still_holding.last_at` gives the
  latest manual mark regardless of window (only its date survives).
  `reach_by_configuration` gives the current static verdict and reason
  separately, null outside the check's domain.
- **Refusals.** `unknown-read`, `wrong-home` (the request names another
  ledger than the service serves), `bad-request` (another version, a
  malformed request, an argument the listener does not know), `busy`
  (more than four requests at once, or more than two packet builds at
  once, after a 5 s wait, or the single transcript turn still occupied at
  the packet’s context deadline), `stale-code`
  (below) and *(S-210, narrowed by S-211)*
  `command-only` (the answer is the command's to make, never the
  service's: the packet names files in `look_at` or exceeds its transcript limits) all mean
  "start the command instead": the client treats them as no answer. A
  client older than a kind treats it the same way: only `no-home` and
  `failed` are errors to it. `no-home` (the
  ledger folder is missing or not a repository, in the command's words)
  and `failed` (the read raised) are the read's own failure and are
  reported as one; the command is not started for the same work.
- **The client** (`reads_wire.ask`) returns no answer, never an error,
  when nobody listens: the service is stopped, is between two images of
  itself after a landing, or has the setting off. Whoever asked then
  starts the command, exactly as before there was a listener. The UI does
  not ask at all when it was told to run a specific program
  (`SELF_LEARN_UI_CLI_BIN`) or handed an environment for the command.
- **Beside the jobs.** Requests are answered on threads of their own in
  the service's process, while a tick's job may be running. A read that
  raises is that request's failed answer and nothing more; the listener
  failing to start is one line on stderr and the service runs the same.
- **Old code answers nothing.** The service keeps the code it started
  with until it restarts itself between jobs, which can be hours after a
  landing, or longer while a restart is refused. A read made by old code
  is not the read the command would make. So the listener compares the
  content of the package's source files on disk with what it started on
  (`serve.code_fingerprint`, the same fingerprint the restart is decided
  by), looking at most every 2 s and reading the content only when a
  file's size or time has moved. While they differ it refuses every
  request with `stale-code`, and says so once on stderr. A file that was
  only touched, or rewritten with the same bytes, is the same code; code
  put back as it was is answered for again. A fingerprint that cannot be
  worked out counts as different. The modules the reads use are loaded
  when the listener starts, so that a request is not the first to import
  one after the files changed (`ask` among them: a packet's billing line
  imports it; `provenance`, `transcript_lines`, `scan`, and the lazy
  platform backends for file operations, names, locks and child processes).
  The listener checks freshness again after acquiring its turns.
- **Whose environment.** A read runs in the service's process, with the
  service's environment, not the asker's. Where an answer depends on the
  environment (a setting's value and source in `config`, the inbox's
  money-hold reason) it is the service's that counts: the service runs
  the jobs. One exception is made in `config`: an override the service
  set on itself for the length of a job (`worker.autokick`, by
  `settings.override`) is its own working state and is left out
  (`settings.without_own_overrides`); an override that was in its
  environment already is shown. *(S-210)* An inbox item's
  packet says whether the ask agent can run, and "it would bill money" is
  decided over the environment of the process that built the packet
  (`attention._billing_reason`): the service's for a packet the service
  builds, the `attention packet` command's (started by the web UI, with
  the UI's environment) for one left to the command. When the two
  environments differ, the ask panel can say the agent is unavailable on
  one item and not on another. Both are normally user units with the same
  environment. *(S-211)* For transcript roots the packet first checks
  `SELF_LEARN_OVERRIDE_REFS_TRANSCRIPT_ROOTS`, then the served ledger's
  `refs.transcript_roots`, then `SELF_LEARN_TRANSCRIPT_ROOTS`, then the defaults `~/.claude/projects` and `~/.claude/archive/sessions`.
  Each process expands home-relative paths against its own home and interprets
  relative paths in its working directory. A Claude projects root also adds its
  sibling harness stores for sender attribution. The sweep's disk-cache switch
  uses the process's ledger setting and its cache destination uses its environment.
- **The socket** is bound under a name of its own, given mode 0600, moved
  onto `reads.sock` and only then told to listen, so nobody can reach it
  before it is private, a socket a dead process left is replaced in one
  step, and a step that fails leaves nothing behind. Closing stops the
  listener at once and removes the socket if it is still its own.
- **Filing usage events** *(S-208)*. One piece of upkeep
  rides on the `report` read, because it rode on the `report` command
  (11 §4.2): when the answer says usage events wait in the spool, the
  service starts one `telemetry flush` command, on a thread of its own
  so the answer does not wait for it, at most once every ten minutes per
  ledger and never two at once. It is a command of its own, in a process
  group of its own: it commits and pushes exactly as a flush always has
  (its commit is stamped as a command's flush is, not as `serve`), beside
  whatever job is running, and it and anything it started are stopped
  after 120 s. The service waits for a filing in flight before it
  replaces itself with new code, and for 5 s when it stops. A failure is
  one line on the service's stderr. The web UI starts no
  flush; with no service running, waiting events are filed by the next
  command that changes the ledger.
- **The switch.** `serve.reads` (bool, default on;
  `SELF_LEARN_SERVE_READS`), read when the service starts: off, it never
  listens and every read is a command again.
- **A lesson's page** *(S-209)*. The web UI opens no lesson,
  proposal, diff or cluster file. Five reads, made by `record_page`, give
  what its pages showed from those files. They have no older command;
  `self-learn read` prints them (next item).
  - `locate` (`record_id`): where the lesson lives, or null:
    `{path, bucket_dir, bucket_name, scope, resolved}`; `scope` is the
    bucket's (`user`, `skill`, `project`, `unknown`). A malformed id is
    null, not a refusal.
  - `record` (`record_id`; `queue`, default true): the lesson's whole
    page in one answer, or null when no bucket holds it. Always
    `location` and `place` (the bucket's plain name and folder, as
    `status --json` works them out). A lesson that reads: `record` (its
    fields under the names of `Record`'s read-only properties, plus `body`
    and `title`, the first line of its Trigger or Fact section),
    `proposal` (parsed, not checked against its schema), `proposal_error`
    (when the file exists but does not parse), `proposal_text` (the file
    as it is), `diff`, `project_path` (the bucket's `meta.yaml` folder),
    and, unless `queue` is false, `queue`: the rows of `list --json
    --include-deferred --surface-fill-id <id>` with `next_id`, the next
    lesson to review (below), or that command's error when the ledger
    folder is missing or not a repository. No merge clusters: a lesson
    page shows none. *(S-263)* A lesson in use also has an optional
    `occasions` row from the CLI's current 30-day summary. The page
    displays its `sentence` as plain text and leaves it out if the
    summary is missing or fails. A lesson file that does not read (an I/O
    error, bytes that are not UTF-8, a header or body the parser refuses):
    `record` is null and `salvage` is `{record_id, path, frontmatter,
    raw_body}`, with `frontmatter` only when the header parses to a
    mapping (a repeated key keeps its last value, as the record parser
    would not) and never the body's sections (09 §5). Never an error for
    an unreadable lesson.
  - `lessons` (`record_ids`; `records`, `proposals`, `next`): many
    lessons at once, each null or `{location}` plus, as asked, `record`
    (null when it does not read), `proposal`, `proposal_error`, and with
    `next` the `next_id` in its bucket (from `list --json`, deferred
    rows left out) or `queue_error` when that list could not be read.
    For pages that list lessons, so they make one read, not one per
    lesson, and for an action on one lesson (one read before its verb,
    one after).
  - `buckets`: every bucket, `{path, scope, name, project_path, place}`.
  - `bucket` (`scope`, `name`; `clusters` default true, `queue`,
    `lesson_ids`): one bucket, or null, with as asked its `clusters`
    (every `proposals/merge-*.yaml` that parses and passes its schema; any
    other is skipped; a repeated key keeps its last value), its `queue`
    (`{rows, members, proposals}`: the rows of `list --json
    --include-deferred` whose bucket has this name, the ids among them
    that live in this bucket, and each member's proposal when its row says
    it has one; or that command's error), and `lessons` (the ids in
    `lesson_ids` as `lessons` with `records` gives them). A bucket is
    named by both: a skill may be called `user`.

  The next lesson to review (`next_id`) is the first row, in the list's
  own order, in a bucket of this lesson's bucket name, not this lesson,
  waiting now (`domain.is_queued`, for rows that include deferred ones),
  and living in this very `(scope, name)` bucket: rows are placed one at a
  time and the search stops at the first match.

  Values are plain JSON: a YAML date or timestamp arrives as its `str()`,
  the text the pages showed for it. These reads apply no folder check: as
  the UI code they replace, a missing ledger folder simply holds no
  lessons; the queue rows inside `record` carry the `list` command's own
  refusal instead. They read only under the ledger folder (the queue rows
  read what the `list` read reads), so they do not refuse `wrong-home`.
- **An inbox item's page** *(S-210)*. The web UI
  opens no conversation file and calls no inbox reader in its own
  process. `inbox_page` makes four reads:
  - `inbox-item` (`item_id`; `list` default true, `rows`, `packet`,
    `answered`, `subject`, `preview`, `report`, `report_date`): what one
    item's page, or one action on it, needs, in one answer. As asked:
    `list` (the `attention --json` document); `rows` (the item's
    workspace conversation: sealed rows, then rows kept on this machine
    while the ledger is stopped, `t: null`; a malformed id or a file that
    does not read is an empty conversation); `packet`, `packet_state` and
    `packet_error` (the item's packet, below; `packet_state` is `ok`,
    `unknown`, `failed` with the command's words, or `command`, which
    sends the client to `attention packet`); `answered` and `successor`
    (for an item the list does not hold, the answered ask whose answer
    can still change, else the listed item that took that ask over; null
    for a listed item or a malformed id; `answered` needs the list);
    `answered_for_subject` (the answered ask under `subject`); `preview`
    (`{text, draft_id, option}` in, how the answer verb would record that
    reply out: `{origin, recorded_as, matched, problem}`, read-only, a
    preview that cannot be read says so in `problem`); `report` (needs the
    list: for a listed overseer run, `{date, text, error}` of the weekly
    report it names, else null) or `report_date` (that report by its
    `YYYY-MM-DD` date, for a client that read the list already; both at
    once is refused). The list and the packet are made from one reading
    of the inbox when the list holds the item (`attention.read_with_items`).
    An answered ask or its successor that cannot be read is null: it
    offers no change.
  - `packet` (`item_id`): the packet `attention packet <id> --json`
    prints, or null for an item nobody has (the command's exit 2; a
    malformed id is null before any lookup), or `failed` in the command's
    words (its exit 1), or `command-only`.
  - `weekly-report` (`date`, default the latest): `{text, error, dates}`;
    a `date` that is not `YYYY-MM-DD` is "no such report", never a path;
    `dates` are the dated reports, newest first. *(S-263)* A
    successful detail read (`detail: true`) may also return
    `occasion_coverage`, the CLI's current 30-day coverage summary. Its
    `sentence` says that the figures are as of now and the
    page displays it outside the publication's own facts. A missing or
    failing summary leaves the field and line out.
  - `host-state`: `{sentinel_mtime, next_job, next}`: the autosync-pause
    sentinel's modification time (one per machine, under the cache root)
    and the heartbeat's `next_job`, only while the heartbeat is no older
    than one tick, or two while the host's own process exists (a service that
    stopped leaves its last heartbeat behind). `next` lists `{job, at, why, held}` for mine, steward and
    overseer in that order, or `[]` without a fresh schedule. `at` is the
    same local ISO time as in the sentence, or null if the preview failed.
    `held` is true for an active due-check hold or a failed preview.
    `why` gives the failure or hold cause, otherwise the scheduling
    explanation when present, or null.
    A switched-off job keeps its row with `at: null` and `why: "switched off"`.

  **Transcript evidence within a packet budget** *(S-211)*.
  The service builds ledger evidence and quotes it can resolve within its
  1.5 s context deadline. The command keeps the full reader. Both treat a
  session name containing a path separator, a drive, NUL, or a dot component
  (`.` or `..`) as a missing reference.

  - The service opens quoted candidates nonblocking and checks the descriptor
    for a regular file inside the configured stores. All copies it reads
    together may occupy 144 MiB of input and 128,000 physical rows. It
    reuses a checked copy within the packet. A JSONL row over 32 MiB, a
    file growing past its admitted size, an external link or a special
    file sends the request to the command.
  - For user-turn attribution the service enumerates and stats the sender
    files. It reuses current per-file results from memory or the saved index,
    then constructs the ordered send index once for the packet. Parsing
    misses and reading their eligible briefs share 32 file reads and
    384 MiB. Each brief still has its own 1 MiB limit. A Hermes database and
    its WAL count toward 8 MiB across the packet’s Hermes stores. New JSONL
    sends and expanded brief texts share 8,192 sends and 32 Mi characters
    across the packet. Loading a saved send index is capped
    at 64 MiB. An unavailable or oversized index leaves misses to the same
    parse budget. The service admits a direct in-store Hermes database name
    or link. The service refuses an unreadable eligible brief, a failed query
    against an existing database, or a change observed in a transcript's
    opened identity before and after parsing, a brief fingerprint, or the
    database and WAL stamps before and after querying. It ranks quoted copies
    by their admitted sizes. Directory, row and result checks enforce the
    deadline between operations. An individual filesystem call can outlast it.
    Context labels are display evidence. A warm hit can differ from a fresh
    read while files are being rewritten or a database is locked. A directory
    rotated away and back between checks can go undetected. Mining uses full mode.
  - The first exceeded limit produces `command-only` (or `packet_state:
    "command"` in the compound read). The UI starts `attention packet`
    with its 15 s subprocess timeout. An item naming arbitrary `look_at`
    files takes the same route before those paths are inspected.
  - Two of the four read turns may build packets. A build takes the single
    transcript turn at the first statement reference starting with
    `transcript:`, including an invalid reference.
    It waits up to the remaining context deadline, returns `busy` on timeout,
    and releases the turn when the build ends. Ledger-only packets can use
    either packet turn. Each bounded reader releases its own transcript
    copies. When all packet builds finish, the host also clears the shared
    line cache used by full readers such as nightly jobs. The item
    page waits up to 1.5 s after the item read returns. Its late evidence
    request joins that build. The UI holds up to 16 completed results for
    five seconds for the same ledger state. The UI serialises sampling and
    publishing that state. After a wait the listener checks code freshness
    again, reusing samples younger than two seconds.

  Two files the packet opens are found through ledger data, and both are
  checked the same way in the command and in the service
  *(S-210, review fold)*. A hook's script
  (`routing.hook.script_path` in the lesson's record) is read only when,
  with its links resolved, it is a regular file inside the skills root,
  and at most `MAX_HOOK_SCRIPT_BYTES` (8,000) of it; otherwise the packet
  shows the copy of the script the record itself carries, as for a script
  that could not be read. A weekly report's excerpt is read by its run's
  date only when that date is `YYYY-MM-DD` (anything else is the latest
  report, never part of a path), and only from a regular file.

  **Rebuilding the saved sender index** *(S-212)*. When the
  listener starts, it reads the bounded header of `sends.json`. If the
  header is missing, unreadable, malformed or from another version or code
  hash, the listener starts `self-learn provenance warm --json` on a separate
  thread. The child uses the served ledger's transcript roots. It performs a
  full sweep of the JSONL sender stores and saves the index, including an
  empty index for empty roots. It reports the files checked, files parsed
  and elapsed seconds. Hermes query results live only in process memory,
  so the rebuild leaves the database and its SQLite sidecars alone.
  The header check tests compatibility. The packet reader validates the rows.

  Either packet read can also start the child when parsing sender files or
  their briefs would exceed the sender scan file or byte budget. The UI
  receives its usual command fallback immediately. The listener starts at
  most one rebuild at a time, at least ten minutes apart per ledger, including
  after failure. Each failed attempt is logged once. The child gets 180 s
  before its process group is stopped. Before re-exec the service allows
  210 s for the child to settle. Closing the listener allows 5 s for
  a rebuild to finish, then stops its process group and joins its thread.
  Stale code leaves the rebuild to the next service process. Switching off
  `serve.reads` removes both triggers. Switching off `provenance.disk_cache`
  also suppresses rebuilding.

  These packet reads perform no ledger write, take no commit lock and make
  no model call. The service packet reader never writes the saved send
  index. The warm child, packet command and nightly jobs can update it. Inbox collection
  can write `<cache>/attention/registrations.json`.
  SQLite may create or update `state.db-wal` and `state.db-shm` beside a
  Hermes database opened read-only. Inbox collection can check
  `systemctl --user is-active`, and case history can run `git log` and
  `git show` for a hand-edited case.
- **The remaining pages' reads.** Every date is a local calendar day, and
  a value nobody recorded is null, never zero.
  - `library` (`scope` and `name` together, default the user's own place;
    `view`, `kind`, `cursor`, `limit` 1 to 50, `overview`, `all`):
    `{as_of, places, place_count, totals, kind_totals, selection, matching,
    next_cursor, restarted, rows}`. A lesson is in exactly one state:
    `active`, `pending`, `postponed`, `retired`, `replaced` or `rejected`;
    `seen` (active, with a sighting nobody has settled) is counted beside
    `active` and is part of it. A place's `counts` and the `totals` count
    the states, the place's `kinds` and `kind_totals` every readable lesson
    by its kind (its type when it has none), whatever its state. `view` is
    a state, `seen`, or `place` (default): the active lessons of the chosen
    place. Every other view takes all places. `overview` gives the user's
    place and the three fullest others, and no rows.
    With `all`, every matching row comes in one answer: without a place,
    of every place, with one, of that place whatever the view; without a
    `view`, in every state. It takes no `cursor`, `limit` or `overview`.
    Its rows leave out the lesson's text and quotes and `reason_ref`, and
    carry `{id, scope, name, status, category, kind, type, source,
    created_at, destination, variant, placement_class, rules_topic,
    first_routed_at, routed_at, sightings, seen_open, first_seen,
    last_seen, confirmed, origin, supersedes, superseded_by,
    display_title, title_revision, title_origin}`: `sightings` as the
    lesson counts them, `seen_open` the unsettled later sightings of an
    active lesson with the first and last of their times, `confirmed` its
    confirmed repeats, `origin` the `{session, at}` of its first evidence,
    `first_routed_at` the first placement of a lesson since moved.
  - `host-add-info` (`scope`, `name`): what registering a project's
    folder as a host needs.
  - `decisions` (`from`, `to`, at most 366 dates; `day`, `kind`, `cursor`,
    `limit` 1 to 50; `outcomes`): the decided inbox items and weekly
    reports of the range, with `days` and `by_kind` counting them over the
    whole range. `outcomes` adds `by_outcome`, which reads every case file:
    the cases opened in the range by outcome group (`use`, `no`, `later`,
    `kept`; `unknown` for a verb in none), whoever decided them.
  - `nightly-run` (`run_id`; `case_id` or `cursor`; `limit` 1 to 200,
    default 8; `reasons`): one completed steward run's cases, `total` and
    `outcomes` over the whole run. A row's `reason_excerpt` is the opening
    of the reason. `reasons` reads each case of the page again and adds
    `because`, the whole reason, with `question` and `confidence`: what
    `case-reason` says, null for a case that does not read or fails its
    freeze check.
  - `case-reason` (`case_id`): that one case's `{id, outcome, question,
    verb, confidence, because, excerpt}`, or `{id, error}`.
  - `weekly-archive` (`before`, `limit` 1 to 12): the past weekly reports.
  - `summary-state` (`kind`, `ref`, `packet`): the state of one written
    summary.
  - `nightly-week` (`end`, default today): seven dates ending at `end`,
    each `{date, state, runs, unfinished, total, outcomes}` counted from
    the steward runs completed on it, with `case_days`, `metrics` (hours
    from capture to first decision; the share of the placements of the 90
    days up to `end` replaced or retired since, each judged by its first
    removal after the placement counted), `earliest` and `unreadable_runs`.
    `state` is `recorded`; `unavailable` (a run record of that day has no
    cases, or some record could not be read and nothing is known of the
    day); `unfinished` (no run completed that day and `unfinished` runs
    started on it and never completed, the running one included); or
    `no-run`.
  - `job-days` (`from`, `to`, at most 366 dates, default the last 21):
    `{from, to, earliest, days: [{date, jobs}], unreadable_runs}`, each day
    with one entry for each of `mine`, `worker`, `hosts`, `premises`,
    `maintenance`, `user-model`, `occasions`, `steward`, `overseer` and
    `titles`:
    `{state, runs, failed_runs, started_at, finished_at, secs, reason}`. A
    run belongs to the day it finished, or, never finished, the day it
    began; one started by hand counts, a dry run or a preview does not.
    `state` is that of the day's last run that started its work: `ran`,
    `failed` (a steward or overseer run that finished and carried out none
    of its decisions, all of them refused, included), or `unfinished` (it
    stopped, is still going, or left work a later run takes up again). A day without such a run is `held` (something
    outside the job kept it from working: a login, the flood gate, a week
    already reviewed), `skipped` (it had nothing to do, was off, or was
    already running), or `no-record`, which has no other field: the sources
    hold nothing, which is not "did not run", since the journals are cache
    files. `earliest` gives, for each job, the first day the sources cover;
    a job they never covered is not in it. `runs` counts the runs that
    started their work and `failed_runs` the failed ones among them, both
    null on a day with title or learning calls made by hand, which nobody
    records the passes of; `secs` is null when a run's length is not known.
    `reason` is a short category, with an exception's type at most, or a
    sentence self-learn's own code wrote whole: never what an exception, a
    failed call or a transcript said.
    Counts are there only when a source holds them: `sessions`,
    `new_lessons`, `seen_again` (mine); `proposals` (worker); `calls`,
    `failed_calls` (steward, overseer, titles, occasions, user-model, whose
    conversations with the person are not the job's); `unfinished`,
    the lessons still open, and `decided`, the cases of the runs completed
    that day by outcome group as `nightly-week` names them (steward). A run
    taken up again on a later day has its calls and models on the day that
    made them, and none where no source says which day that was. `models` is a list of `{asked, answered}`, one for each model asked for
    (§3a.5). The sources are `serve.journal.jsonl`, each job's own journal
    in the cache, and `cases/runs/` as committed at HEAD, which goes back
    furthest;
    `unreadable_runs` names the run records that do not read.
  - `health-detail` (`details`): `metrics`, `budgets`, `jobs`, `checks`
    and `warnings`. A job's row is its latest journal row; the steward's
    `notes` name the decisions the ledger refused, from the latest summary
    of each run, since a run writes its push row after its summary.
    A row of `checks` is one check of the latest premise sweep:
    `{lesson_id, label, expected, observed, state}`; `expected` is the
    claim checked, null when the lesson no longer carries the probe that
    was run. `details` adds `{lesson_title, scope, bucket, place, kind,
    observed_at, reason, recent}`: `kind` is `probe`, `ledger` or
    `placement`, `reason` why the check could not run or what a placement
    check found, and `recent` that check's last observations, `{at, state,
    observed}`, newest first, at most the three the sweep keeps.
  - `user-model` (§3a.14–16) serves the You page. `reading.turns` and
    `reading.conversations` count successful reading only. `reading.skipped`
    gives passed-over turns, distinct conversations, and the first and last
    skipped dates (`from` can be null for an older bookmark that lacks a start).
    Beliefs keep their `strength` sentence and include `evidence` with counts
    of supporting and opposing moments, distinct supporting conversations,
    the first and last supporting dates, and a date per moment on each side.
    `dropped_total` counts all dropped beliefs. Each belief has `draft_hold`
    with `held` and `since`, the timestamp of its oldest open draft or null, `joined`, true when it was brought together with another
    (the reason is then `dropped_because`), and `went_into`, then `{id, title}` of the current entry that came of it, or null if none stands.
    Foresight verdicts are counted by decision week (Monday dates, oldest
    first), and each recent guess includes its reason and when it was made.
    Evidence dates, skipped dates, and decision weeks use the owner's local
    calendar.
    `argued_past` gives summaries of cases outside the current `argued` list,
    newest first, including the verdict and the person's answer, if any.
    *(S-264.)* Each belief has `acted_on` and `acted_against`, `{phrase,
    conversations, moments}`: every moment on that side, newest first, each with
    its `conversation`, and the number of conversations as `strength` counts
    them; moments taken off are in neither. `against_in_a_row` counts the latest
    conversations that went against it with none for it since, counting only
    moments from after the person last vouched for it, and `looks_out_of_date` is true from three.
    `used.decisions` lists every decision that leaned on it, and each row there
    and in `used.recent` has `about` (the lesson's title), `decided` (words that
    follow "self-learn", such as 'put the lesson "..." into a hook') and
    `carried_out`. `decided` calls a thing done only when the case's receipt has
    that line applied for that lesson; it tells a sheet carried out in part one
    part at a time (`carried_out` null), and says "decided to" where there is no
    receipt. It names a place only when the run's record or the lesson's
    history ties it to that case, and a skill only by the case's own scope. It is
    null for a case that cannot be read. `foresight.all` lists every prediction,
    newest first, as `recent` does the last 30. Every moment's `situation` here is
    its `told` text, or the stored one until there is one, and so are a
    prediction's `situation`, `guessed`, `did`, `because` and `why`. A foresight row in `recent` adds the person's `quote`, what they
    `picked`, `from` (a list; `from_known` is false when the row does not say, and `from_inferred` true when the list is worked out from its
    reason, §3a.14), `topic`, `blind` (false for a row that does not say) and
    `outcome`: `{kind, at, text, conclusions, question, case}`. `kind` is as stored (§3a.14), or `waiting` with a text that says self-learn has not looked at it
    yet, or `right`. Each of `conclusions` has `id`, `title`, `did` (as in `touched`, or `right`), its `standing` today (`yours`, `confirmed`,
    `unreviewed`, `replaced`, `dropped`, or `gone`), `dropped_because`, `into` (`{id, title, standing}` of the entry that took its place in that change, also
    after it was put back; else null), and `now`, the entry that stands in its place at the end of the chain. `question`
    has `text`, `state` (`open`, `answered`, `closed`) and `answer`; `case` has `id`, `was`, `now`, `upheld`, `why` and
    `answered`. An id in any stored text is given as that entry's title. `foresight.waiting` counts the misses without an outcome. Each belief has
    `changed_by`, the predictions and the reversed decisions that changed it (`{moment, decision, topic, situation, decided, decided_at, at, did, text}`; a
    decision has `decision`, its case, and `decided`, the same words as in `used`, and no `moment` or `situation`), and `predictions`, `{right, missed}`, those that
    went by it (the same first five keys, `at`, `verdict`), newest first. `used` also counts `stood`, `reversed` and `unknown`, and each of its
    decisions has `result` (`stood`, `reversed`, `not known`), `events` (`{at, by, result, text}` and what is known of `lesson`, `quote`, `choice`, `note`, `note_by`),
    `answer` (the event that decided it) and, when reversed, `came_of`, shaped like a prediction's `outcome`. A decision whose record is damaged is
    listed as not known. `decisions` has the same counts over all of them, each once, and `waiting`, the reversed ones without an outcome. `dropped` lists the last 30 and every older one that went into another; `past` has, by id, every entry that
    no longer stands and that a prediction went by or changed, or that a decision leaned on, with the fields of one of `conclusions` but `did`, and its `changed_by`, `predictions` and `used`.
    Each of `unsure` has its `id`. `portrait.parts` gives each paragraph with
    its first sentence (`lead`) and the moment that shows it best, where the
    distiller named one (`portrait_from` in `user-portrait.json`). A question or paragraph that cannot be read is left out, and
    the number by which a conversation is opened about one (§3a.15) is its place in the list the read gives. Whoever writes the list of questions back leaves such a row as it is.
  - `user-findings` *(S-285)*: the findings about the person (§3a.20). `{view: "page", open: "find-..."}` gives the
    page, and both may be left out: without `open` the first finding is open, and an unknown id gives `open: null` and no error.
    `{view: "earlier", before, limit}` (default 10) lists the findings no longer on the page, the latest first, with `next`, the
    cursor for `before`, or null. The shapes are those of `fixtures/user-findings.json`, which the tests hold the read against;
    its content is invented.
    - `state` of the page is `ok`, `off`, `failed`, `waiting` (none was ever written) or `nothing`. In every state but `ok`,
      `findings` is empty, `open` null and `message` the sentence for the page. When findings stand and the last run failed,
      they stay and `notice` says so. In the state `nothing` there is one more key, `has_earlier: true`, when earlier findings
      exist, and it is there in no other case.
    - `open` is the finding as stored, word for word. Worked out at each read are only its `state` (`standing`, `settled`,
      `put_away`, `withdrawn`, `made_way`), `on_page`, `changed` (what changed since it was written; or, on a version that reads
      differently from the one before it, what had changed and the day it was brought up to date), `came_of`,
      `conversation`, `can` and `settle.question`: `open`, `answered`, `changed`, or null when `settle` is not a stored
      question. A finding that is off the page is given in full too.
    - `exhibits[].reading.side` is there on a pie: `for` or `against`, the `key` of the slice whose moments the reading was
      judged on. When the stored side is not that of the reading's own set, the row is damaged and the read leaves the key out. `exhibits[].result` is there on `cases` when every case shown came out the same way: `same`, `partly` or
      `different`. Otherwise the key is left out. `of` counts the set the cases are from, which may hold other results too.
    - An earlier row's `ended_at` is null when it is not known when the finding left the page.
  - `user-discussion` (`id`): one conversation about the model of the
    user (§3a.15).

  Two of the older reads carry more than their pages show. `report` has
  `flow`, `{total, cells: [{source, outcome, placement_class, n}]}`: every
  readable lesson in exactly one cell, `outcome` its state as `library`
  names it and `placement_class` null unless it is active, so the cells
  sum to `total`; and its `deferred` and `suspects_dismissed` rows carry
  `scope`, `bucket` and the title fields. The conditions feed (§3a.5) carries
  the deferred row with its lesson id, bucket name, due date and overdue
  days, and without `scope` and the title fields. A `config` row carries `configured` (what `config.yaml`
  holds for the key, as written, null for nothing), `active` (false when
  the provider in use leaves the setting out), `env_var` and `hint` (the
  values it takes, in words). Its `value` is what is obeyed: an
  `overseer.skill_writing` the overseer reads as off is `off`, with the
  reason in `note` and, when `config.yaml` cannot be read, the `source`
  `unreadable (config.yaml)`. The settings page shows both, so neither
  names a command (09 §2.7).
- **The command** *(S-209)*. `self-learn read NAME [--args
  JSON]` prints, as JSON, what the listener answers for any read above,
  made by the same `reads.answer`, so the two cannot differ. The web UI
  starts it for the lesson and inbox reads above when the listener gives
  no answer (the packet's fallback is `attention packet`, as before).
  `--args -` reads the JSON object from standard input; the web UI uses
  it for arguments over 8,000 characters (a command line on Windows holds
  at most 32,767). The web UI tells a read it could not make from "not
  there" and acts on neither as the other: an action runs nothing and a
  page says the ledger could not be read.
  A read it does not know, or arguments it refuses: the usage code (64);
  a ledger folder missing or not a repository: 5; any other failure: 1;
  the one-line error goes to stderr. It is a pure read: no telemetry
  flush, no heartbeat, no mining tick, and the `report` read's upkeep
  (filing usage events) is off in it.

### 3a.11 The inbox: items, the kind table, the packet, the workspace transcript *(S-121)*

*(Added by the attention round, 2026-10-31c; design
`misc/build-2026-10-31c/attention-design-r2.md` §1, §3.1-§3.5, §4.1-§4.4,
§4.11, which holds the full frozen contracts; code `attention.py`,
`attention_packet.py`, `workspace.py`, `attention_cli.py`, `effects.py`,
`grant_uses.py`.)*

**Classes.** Everything self-learn puts in front of the user is one *item*
in one of three classes. NEEDS YOU: only the user can supply it, and the key
says why, from a closed list (the user's answer 2): `credentials`, `sudo`,
`money`, `system-change`, `foreign-history`, `conflict`, `broken`. DECIDED
FOR YOU: self-learn acted; the item says what, why, what it changes, and
its one-step undo where one exists. SILENT: never shown. An **approved**
item is a needs-you change the person approved (an `approve` option click)
that is not done yet; it is neither class, never lights the icon, and an
approved plan whose sudo steps are still the person's is needs-you again
(`state: awaiting-sudo`, key `sudo`).

**The kind table** (`attention.KINDS`; code classifies every fixed event
kind from it, the overseer classifies its own asks with `needs`/`because`):

| kind | class | key | flagged | subject (id input) |
|---|---|---|---|---|
| `hold.credentials` | needs-you | credentials | no (the one popup kind) | `credentials@<episode start>` |
| `hold.money` | needs-you | money | no | `money@<episode start>` |
| `broken.host` | needs-you | broken | no | `host@<episode start>` |
| `broken.stopped` | needs-you | broken | no | intent id |
| `broken.job` | needs-you | broken | no | `job:<steward\|overseer\|miner\|user-model\|occasions>@<episode start>` |
| `host.commit-refused` | needs-you | foreign-history | no | registered project path |
| `conflict.case-tampered` | needs-you | conflict | no | case id |
| `ask.<key>` (five) | needs-you | the ask's `because` | no | question id |
| `approved.pending` | approved | – | no | the ask's (or code item's) subject |
| `decided.overseer-run`, `.always-loaded`, `.hook-activated`, `.approved-done` | decided | – | **yes** | run id; case id; lesson + time; subject |
| `decided.steward-run`, `.ask-default`, `.reading`, `.grant-use`, `.registration`, `.skill`, `.notice`, `.withdrawn`, `.ledger-paths` | decided | – | no | run id; question id; `um-…@r<n>`; `gu-…`; path + time; skill + action + time; notice id; question id; path-set hash |

Each code needs-you kind carries code-written options (none written by a
model): `hold.credentials` *Open a login terminal* and *Check now*;
`hold.money` *Check now*; `broken.host` *Restart self-learn*;
`broken.stopped` and `broken.job` *Have an agent look at it* (an `approve`
option with a code-written plan). `host.commit-refused` offers *Check again*
(a fresh inbox read). `conflict.case-tampered` offers *keep my edit* /
*restore it*. `attention.class.<kind-key>` (tier A, `.` → `-`, default
`table`, values `needs-you|decided|silent|table`) moves any non-ask kind to
another class; the person's "didn't need me" click sets it (answer 7). An
ask's class is the overseer's; feedback on one is evidence only.

**Refused commits.** One item per registered repository, including the
skills root, names the project and counts distinct lessons still affected.
The reader compares managed lines, looks for reference ids and pointers,
and checks guard scripts against the approved script. A refused removal
counts while the old content remains. The item shows the latest reason
among the files still behind, stripped of request and message ids,
secret-scanned and limited to one line of 300 characters.

Under the host lock, the writing verb or `recompile` records the outcome
per resolved file in `<cache>/attention/host-refusals/`. An open refusal
keeps its time, reason and affected lesson ids through journal rotation.
A successful commit or a check that finds the change already in place
closes it, including older journal evidence. An entry or pointer can land
independently of other changes to the same file. The reader also accepts
`recompile.skipped` host commit refusals and legacy `host-refused-told.cause`
rows from either full runner journal. A later `changed` row closes older
journal evidence for that file. Only targets with refusal evidence are
checked against the current ledger. The item clears as soon as those files
agree, whoever wrote them. Reading the inbox writes nothing.

**Ids.** `att-` plus the first 12 hex of `sha256(kind + "\0" + subject)`.
The subject never holds reworded text, so an id survives an ask's new
wording; a hold or broken subject carries its episode start, so a new
episode is a new item with a fresh conversation.

**Sources** (file reads only: no git, no model call, no ledger write; the
only subprocess is one 1-second `systemctl --user is-active
self-learn-host.service`, asked only when the unit is installed and the
heartbeat is stale): the overseer's open-question index (legacy rows infer
`system: true` → `system-change`, `register` → `foreign-history`, anything
else stead), statements and `attention/choices.jsonl` for answers,
`attention/outcomes.jsonl` and the cache's claims and runs for approved
work, the steward's and overseer's journals and the miner's journal for
holds (an episode starts at the first held row of its key after the last
success on any surface, and ends at the next success or a newer
`<cache>/attention/login-ok.json`; a success is a model call that
succeeded, so a run that made none, or whose calls all failed, ends
nothing; the You page's reading opens one too, from the host's row for its
night, and each of its calls that succeeded, in `<cache>/portrait/journal.jsonl`,
ends one), the heartbeat and `.intents/` for
`broken.*` (bounds: heartbeat 15 minutes stale while the unit is not active;
a STOPPED intent 24 hours old, an intent file that recovery cannot read or
make sense of counting as STOPPED since it was last written, with a plan that
only inspects it when `reconcile --clear-intent` would not act on that entry
alone; a job with no
completed run for 72 hours and failures since that no hold explains; the rules
for a job's rows are below),
the case index for tampered parked
cases, `cases/runs/*.json` for run digests and their `attention_effects`
(whichever runner wrote them: answer 5; a digest's refs lead with the
run's case ids, then its decided lessons; *S-245:* a row that changed a
line of the user's `CLAUDE.md` is `decided.always-loaded`, "a line every
session loads", flagged; one that changed a path-scoped rules file or a
project's `CLAUDE.md`/`CLAUDE.local.md` is `decided.instruction-line`, not
flagged, titled with the rules file's topic or the project's name and saying
which sessions load it; a hook item says whether the hook warns or blocks),
`grant-uses.jsonl`, `hosts.yaml`
(a plain registration that appeared since the inbox last looked; the first
read only learns, `<cache>/attention/registrations.json`, and records that
it looked even when it found none; no record names who registered it, so
the item's source is `code`, never an actor, and an agent's registration
under an authority shows as its `decided.grant-use` item instead), the skill
registry (writes, retirements and renames by the overseer or an agent), live
project notices, the steward's latest unexplained-ledger-paths refusal, and
`overseer/withdrawn.yaml`. Each source has a 0.5 s budget; a slower one
keeps its items, marked `partial: true`. One case that changed several
instruction lines in a run is one item that names every line.

**A job's completed and failed runs** (`attention._job_rows`). *Steward:* its
closing row (the one with `decided`) is a completed run when nothing is
unfinished and nothing held or stopped it; it is a failure when a commit
stopped the run, when a close-out could not be written, or when every model
call failed for a reason that is not a hold, even if the run then parked every
lesson and closed. A run that only waits on a decision the ledger refused, or
that made no call and only parked what earlier runs gave up on, is neither.
The `steward.last-run` marker is written when the paperwork is closed, not
when the work succeeded, so it dates a completed run only when no closing row
with its time is in the part of the journal read; the row wins. *Overseer:*
the row with `code` and `model_calls` is a completed run, except a week
`closed` at the attempt cap (a failure when nothing landed, else neither). A
run that ends `timed-out`, `refused`, `a-incomplete` or `runaway` without that
row, or held for a cause that is neither login nor credit, is a failure; a
failed phase S is not. A rehearsal's rows all carry `dry_run: true` and are
not read.
*Miner:* `ok`, or `idle` with no file deferred, is a completed run. *The You
page's reading* (`user-model`) and *finding when lessons applied*
(`occasions`): the host's `job-finished` row, completed when
its `result` is `ok`, a failure when it is `failed`; any other result, such as
a night skipped because another reading was going on, says nothing. A
`crashed` row in the job's own journal or in `serve.journal.jsonl` is a
failure of its job.

A hold explains a failure that names a login or credit cause, and a miner run
whose calls all failed (its row names no cause) while a hold was open: one met
by then, with no successful call since. A hold met later does not explain a
failure that came before it. It explains nothing else: a crash, an
approval an agent has claimed and a recorded outcome stay visible while a hold
is open. An agent's `done` on a
`broken.job` item does not outlive the job's next failure: the item is open
again, under the same id, and says what the agent reported and when. Once the
cause of a `broken.job` or `broken.stopped` item is gone, its *Done by an
agent* item stays, and so does its approved item while a session holds a live
claim on it.

**Seen and the state.** `<cache>/attention/seen.json` maps an item id to the
`updated_at` seen (a lost or corrupt file only shows items once more).
Seen clears the "new" dot only; it never takes a needs-you item out of the
count. `state` is `broken` when the reader failed or a `broken.*` item is
open, else `needs-you` when any needs-you item is open, else `new` when a
flagged decided item is unseen, else `idle`. A steward digest is never
flagged.

**The packet** (`self-learn attention packet <id> --json`, `attention_packet.build`):
the item, the question, why it needs the user, what happens meanwhile, the
recommendation and alternatives with what each option does, the plan, what
was decided and its undo, the evidence (lessons, statements with their
transcript or workspace context, cases, the report excerpt, `look_at`
files, holds, grants, facts), `more[]` pointers past the first 12 entries,
where to look further, the conversation's state, the latest answer, and
`limits`. A case in the evidence is followed directly by the lessons its
frontmatter `records` names and the statements its section 4 names, each
shown once, so an ask shows the lesson it is about and the user's earlier
words, not the case alone. A case whose freeze hash fails is read as the
file is now, on every page that cites it (a plain size-capped file read, no
git; the excerpt is sections 1-4, the span the hash covers), followed by a
`fact` naming the mismatch and then by the lessons and statements it names,
so an ask whose case was edited by hand still shows the case and its
lesson. On any page but the case's own `conflict.case-tampered` item the
fact says the text may not be what was decided and names that item, which
asks about the edit. The case's own page also points to `ledger_history`
for the case file: the commits that touched it, subjects and trailers only.
*(Follow-ups 2.)* That page's packet also carries `case_edit`: `{case,
decided: {text, commit, committed_at, truncated} | null, now, changes:
[{was, now}], note}`, sections 1-4 as decided beside the file as it is
now and the passages that differ (line by line, at most 12, each at most
1,200 characters), so the person sees the edit before choosing keep or
restore. The decided text is `cases.decided_text(home, case_id)`: the
newest commit whose own frozen part matched its own `decided_sha256`,
found by the same lookup `case refreeze --restore` uses
(`cases._decided_version`), read-only (`git log` and `git show` of the
one file, no lock), every secret-scan hit redacted, cut at 20,000
characters. `attention_packet.build` itself still runs no git: the
verbs that build the packet (`attention packet`, `ask`) hand it
`cases.decided_text` as `decided_reader`; without one, or when no commit
matches or git fails, `decided` is null and `note` says why. Every other
kind's `case_edit` is null. The ask agent's `case` tool shows the same
decided text for a case that fails its freeze check. The plan's texts (its
summary and conditions, each check's and step's `say` and `command`, each
file's `content`) are clipped and secret-scanned like every excerpt, and
the size fit trims them too. Bounds: the whole JSON at most 64 KiB; each text at most 4,000
characters; each statement context at most 1,200; transcript context reads
share a 1.5 s budget; every cut is named in `limits.truncated`. Every text
is secret-scanned and a hit becomes `[redacted: <rule>]`. One deny list,
`attention_packet.SECRET_DENY` (paths under `~/.ssh`, `~/.gnupg`,
`~/.claude/.credentials.json`, `~/.config/gh`, `~/.config/bws`,
`~/.local/share/keyrings`, `<cache>/ui-token`, `$XDG_RUNTIME_DIR/self-learn`;
basename globs `*.env`, `.env*`, `*credential*`, `*token*`, `*secret*`,
`id_*`, `*.pem`, `*.key`, `.mcp.json`, `.netrc`, `hosts.yml`), serves the
packet and the ask agent's read fence. A `look_at` path is kept only when it
is absolute and exists, neither it nor its resolved target is under a deny
path or has a deny name, it is not `/` or `$HOME`, and it is at least two
components deep (below `$HOME` when under it); at most five are kept.
*(S-130, item 6.)* Evidence entries carry what a person decides
by: a `lesson` entry is titled by its trigger (or fact), never the first
heading's name, and carries `trigger`, `instruction`, `fact`,
`sightings` and `seen` (its frontmatter `evidence`, newest first, at most
ten: `{at, session, origin, quote}`); a `hook` entry carries the lesson's
`trigger` and `instruction` and comes first, the lesson itself not
repeated after it; on an ask whose `because` is `conflict`, its two
`statement` entries carry `side: newer|older` by their `at`, the same
field and ordering `attention answer` uses for the losing side (on equal
or unknown times the page marks neither, where the verb counts the
second-named one as the newer: the page never claims an order it does
not know; gate r1 F7); a `file` entry carries `is_dir` and `display` (the whole
path, the home folder written `~`); a statement whose context cannot be
read says why in words (`context_note`: "not found on this machine: the
conversation file it came from was moved or deleted…"), never an
exception's class name. An undone decided item (its transcript's last
undo/redo row is an undo) has `meanwhile` and `decided.changes_now` from
`attention.UNDONE_NOW`; a hook or always-loaded item is titled by its
lesson's trigger, its id only when the lesson cannot be read.
*(S-134, D5; C6.)* An approved item's `plan.conditions` (the
approval's note) comes with `plan.conditions_how`, whose words they are,
read from the approving choice row by `attention.conditions_provenance`:
`typed` (a click citing the person's statement: words typed with the
option, or `--words-from`), `relayed`, `draft-accepted`, `draft-edited`,
or `unknown`; null when there are no conditions. The page labels the
conditions by it and never calls the agent's draft "your conditions"
(walk 2 of 2026-11-01, #019).

**The workspace transcript** (`<ledger>/attention/workspace/<item-id>.jsonl`;
the ref kind `workspace:<item-id>#T<n>`, rule 11 of §3a.6): row 0 a header,
then one row per exchange (`role` user|agent|system; `origin`
typed|clicked|draft-accepted|draft-edited|relayed|agent|system; `kind`
question|answer|draft|reply|undo|redo|reopen|check-login|ran-sudo|run|fix|note).
`workspace.append` takes `intents.ledger_write`, numbers rows under the
lock, secret-scans each (a hit stores `text: null` and the rule in
`redacted`), and commits. When the ledger is STOPPED it keeps the rows in
`<cache>/workspace/<item-id>/pending.jsonl` (`t: null`); the next append
that gets the lock seals them first, in order, and removes the file.
The first flush saves a separate `pending_id` for each queued row before
numbering it and carries that id into the transcript so a retry skips
rows whose ids are already there.

**The other inbox files** (each append-only and committed):
`attention/choices.jsonl` (`{id: chc-…, at, item, item_kind, subject, how,
option, label, effect, text, draft_id, draft_text, offered_by, answers,
source, statement, proof, recorded_by, note}`; a choice is never the
person's words), `attention/feedback.jsonl` (`{id: fb-…, at, item, kind,
class_shown, class_wanted, by: human, note}`; `attention feedback` is
refused from an agent's shell, exit 64), `attention/outcomes.jsonl`
(`{id: out-…, at, item, subject, result: done|failed, note, session, by}`),
and `grant-uses.jsonl` (`{id: gu-…, at, verb, args, statement | proof,
note, prior}`): `attribution.acting(granted, use=…)` appends one row as its
own commit, right after the verb and while the authority is still in force
(the verb itself runs under no outer lock span: the skill verbs push, and a
lock never covers a push; each verb's own `ledger_write` keeps announcing
its recovery), on a normal exit of a
person-only verb run under an authority (`config set|unset` of a tier-C
setting, `host add|set-mode|remove|rebind`, `skill write|retire|rename|veto`,
and a registration under a proved yes, which cites its `proof`). `prior`,
read before the verb acts, gives the inbox's undo its exact inverse.

**Verbs** (this lane's; `answers` and `ask-agent` add theirs):
`self-learn attention [--json] [--all]` (0, or 1 when the reader failed:
the JSON is still printed with `state: broken`), `attention seen <id>... |
--all-decided` (0, or 2 for an unknown id; cache write only), `attention
packet <id> --json` (0, 1 build failed, 2 unknown id), `attention feedback
<id> --wanted needs-you|decided|silent [--note TEXT]` (0, 2 unknown id, 64
from an agent's shell). Neither `attention` nor `ask` ticks the miner
watchdog.

### 3a.12 Answers in the inbox: choices, approved work, outcomes *(S-123)*

*(Added by the attention round's `answers` lane, 2026-10-31c; design
`misc/build-2026-10-31c/attention-design-r2.md` §1.3, §3.4.1, §3.4.3-§3.4.8,
§4.4, §4.6; code `attention_answers.py`, `attention_answers_cli.py`,
`overseer/conversation.py` (`_register_core`, `record_choice`),
`cases.refreeze`, `steward.py`.)*

**Forms of reply** (`self-learn attention answer <id>`; the page posts the
same). Each is recorded as what it is (C6), and the page says how:

| The person… | Recorded as | Rows |
|---|---|---|
| types in the reply box | their words | workspace row `role: user, origin: typed, kind: reply`; a statement citing `workspace:<id>#T<n>`, `recorded_by: human` |
| clicks an option | their choice of an offered option | workspace row `origin: clicked`; a choice `how: clicked`, `offered_by: overseer` (an ask) or `system` (a code kind) |
| clicks an option and types a note | both | one workspace row (`origin: typed`, `option` set); one statement and one choice, both citing it |
| sends an agent draft unedited / edited | the agent's draft, accepted / edited and sent by them | workspace row `origin: draft-accepted\|draft-edited`; a choice with the final text and, edited, the draft's; **no statement** |
| replies with a whitespace-normalised run of 40 or more characters that also appears in one of the item's agent rows (answer or draft) | the agent's draft, edited and sent by them | as an edited draft, `draft_id: null`, `draft_text` the matched agent row; **no statement** |
| tells an agent in its own session, which relays it | their words, relayed by the agent | workspace row `origin: relayed` with the transcript ref; a statement citing that `transcript:` line (rule 10), `recorded_by: agent`; with an option, a choice `how: relayed`, `recorded_by: agent`, citing the statement |
| clicks "I ran it" on an `awaiting-sudo` item (option `opt-ran-sudo`) | their act | workspace row `kind: ran-sudo`; a choice `how: ran-sudo` |

A draft is named by `--draft <drf-…>` (the page's hidden field); a draft id
no sealed draft row of this item carries is refused (64). A draft carrying
an option is sent as that option. Free text is secret-scanned before
anything is written (64).

*(S-130, item 2.)* The origin of a reply from the page or a
person's shell is decided by ONE function, `attention_answers._origin_of`
(the draft id, then the 40-character match, then typed), and its words by
ONE table, `recorded_as_words`. `attention_answers.preview(home, id, *,
text, draft_id, option)` runs both without writing anything and returns
`{origin, recorded_as, matched, problem}` (`matched`: the shared run of
the agent's text, grown to its whole length; `problem`: why it would be
refused, a secret or an unknown draft); the page shows it before sending,
so it can never say more than the record does (C6). *(Item 3.)*
`--words-from T` sends an option with the words of the person's own
earlier reply `T<n>` on this item (`role: user`, `origin: typed`, `kind:
reply`; with or without an option since S-134 gate r1 F4; anything else
64), with no `--text-file` or `--draft`
and never from an agent's shell (64): the workspace row is `origin:
clicked` with the words and `words_from`, the choice's `text` is the
words and its `statement` the one that already records them, and no new
statement is written; `recorded_as` is "as your choice of the offered
option, with the words you sent before".

**What decides.** Only an option whose `effect` is `approve` approves a
plan; words alone on an item with a plan are recorded (a statement,
`answers.kind: question`), the item stays open and counted, and nothing is
launched. An option marked `note: required` refuses to send without words
(3); an option marked `confirm`, and every `register` option, needs
`--confirm` (3). *(S-130, gate r2 N1.)* So does an `approve`
option that comes with `--draft`, whether named by `--option` or taken
from the draft: without `--confirm` it is refused (3, nothing recorded,
no terminal opened) with the words of `DRAFT_NEEDS_CONFIRM` ("comes with
the agent's draft and approves this change: confirm it first …"), so a
page's confirmation never depends on what the browser remembered. An item without a plan (a stead ask, a sudo ask, a
conflict, a registration) is decided by an option or by words; an agent
draft sent with no option, or a reply that pastes the agent's text, is a
choice that decides nothing on an item with a plan, exactly like words
alone (no case is told). A later answer appends (latest wins) until it is
carried out; an ask already answered stays answerable until the overseer's
next run rewrites the index. *(S-134, D3.)*
`attention_answers.answered_item(home, *, item_id=None, subject=None)`
finds such an answered ask, read-only, by its item id or by the ask id an
approved item shares as its subject (after an approval was withdrawn), with
its public fields and options only (never the `_` ones); by subject it is
`None` while the ask is still open. The page's "Change my answer" reads it,
and the answer route answers that item through `attention answer` as
usual. `attention_answers.conflict_side(option)` is the verb's own rule
for which statement a conflict option keeps, so the page's receipt names
the side the record took. *(D5.)* "Send the draft as is" with no option is
recorded as the agent's draft (`origin: draft-accepted`, a choice `how:
draft-accepted`, no statement), on an item with a plan as on any other:
walk 2's "Recorded as your words" (#015) was the page's receipt, never the
record. *(S-134, gate r1 F1.)* An answer sent to an answered ask whose
subject has moved on to a listed item (an old tab, an old link) is that
item's answer: the verb answers it as the approved item (`approved.pending`:
its live-claim refusal applies, and an approve option sent again is
refused, 3, `ALREADY_APPROVED`, "is already approved … nothing was
started again"); when the work was carried out (`decided.approved-done`)
every answer is refused (3, `ALREADY_CARRIED_OUT`: a new answer would
start it over; overturn it in words on that item); any other listed item
refuses it (3), naming it. `answered_item` gives nothing for an ask while
any item with its subject is listed, and
`attention_answers.ask_successor(home, item_id)` names that item (public
fields) so the page answers by its rules. *(Gate r1 F4, the
orchestrator's ruling.)* `--words-from T` also takes the person's own
typed reply that went with an option (their statement, cited again, never
a second one), so after "Change my answer" the note they typed is not
typed twice; agent and relayed rows stay refused (64). *(Gate r2 R2-F1.)* On a redirected answer `--words-from` and `--draft` are refused (3, `MOVED_WORDS`) before the redirect: their row numbers and draft ids are the ask's, and the item that took it over numbers its own rows from 1. An approved change stays changeable until a
session claims it: another option on the approved item is recorded, both
readers (`attention._approval_track`, `conversation.approval_track`) then
read the item as answered, and a later `claim` is refused (2, "change
nothing"). While a live claim holds it the answer is refused (3), naming
the claiming session. Neither check holds a lock across its write, so each
side reads the other again after writing: `claim` reads the items after
writing its claim and takes the claim back (2) when the answer changed
meanwhile, and `answer` reads the claim after its commit and adds a warning
naming a session that claimed meanwhile; one of the two always sees the
other; the warning says that a session which saw the answer when it claimed
has already let go, and to tell it in its terminal only if it is carrying
out the earlier approval. Once the work is done, a new answer is an
overturn (below). `skill write` records its `--from` folder resolved to an
absolute path in the grant-use row (integration of 2026-10-31c), so the
inbox can redo it; a redo of an older row whose `--from` was recorded
relative is refused (3): the folder is relative to a shell the inbox cannot
know.

**Downstream** (§3.4.4). The `answers` of a statement or choice: an ask's
question id (`kind: question`), a conflict's `conflict:<a>+<b>` (a
statement's `kind: instruction`, a choice's `kind: conflict`), a reading's
`um-…@r<n>` (`proposition`), a decided item's first case id else its
subject (`instruction`). Case observations are made by the **process
actor** (`human`, or `agent` from an agent's shell), on each cited case's
current successor, citing the choice when there is one, else the statement:
a stead ask: `user answered <q> after its default was applied (ref:
chc-…|stmt-…)`; a needs-you ask without a plan: `user answered <q> (ref:
…)`; a conflict: `user ruled on conflict:<a>+<b> in the inbox (ref: …)` on
every case whose dependencies cite the statement ruled against (the newer
one when "the older one still holds", the older when "the newer is right",
both for "both" or words; the side is read from the option's id and label,
which the overseer writes as "Keep the newer one: …" / "Keep the older one:
…"); an answer on any other decided item, `decided.approved-done`
included (its subject still names the ask, but it is answered as the
decision, never as the question): a statement `answers: {kind:
instruction, ref: <first case id, else subject>}` and `user overturned
<item-id> in the inbox (ref: stmt-…|chc-…)` on each case it cites. A `register` option acts first through
`conversation._register_core` (the text-free half of S-103's registration;
the consent is the click, or an agent's proved yes), so a refused
registration records nothing. A `conflict.case-tampered` option runs
`case refreeze` first.

**Agent shells** (§3.4.1 Trust). Every form needs `--ref
transcript:<session>#L<n>`, `--text-file` and `--note` (64); `--draft` is
refused (64); an `approve` or `register` option also needs the person's
typed yes, proved by `consent.prove_typed_yes` in the agent's own session
(the last row they typed is a plain yes, and the assistant's visible text
just before it names the item id and the option's label), else 64; the
choice then carries `proof` and its commit `By: agent`, `Proof: <line>`. A
relayed approval launches nothing: the brief is written to the cache and
the relaying session may carry it out, or the person clicks Run it now.
`attention run`, `attention fix` and `case refreeze` are refused (64);
`claim` and `done` are the carrying-out session's own verbs; `undo` needs
`--note` and is stamped `By: agent`.

**Approved work** (§3.4.7). An approve click on a plan with no sudo step
runs `attention run` in-process: refused when `ask.billing_route` (or the
same rules, where that module is absent) says a session would bill money
(4), when the item is not approved or a live claim holds it (3); writes
`<cache>/attention/runs/<id>/brief.md` (`attention_answers.RUN_BRIEF`,
frozen, never saying an agent may run sudo); resolves a terminal
(`attention.terminal`, else `$TERMINAL -e`, else the first of `alacritty -e`,
`ghostty -e`, `kitty`, `foot`, `wezterm start --` on PATH; none: 5, with the
brief's path and the command); launches `systemd-run --user --collect
--quiet --unit=self-learn-run-<12 hex> --working-directory=<plan.cwd, else
$HOME> -- <terminal argv> claude "<brief line 1> Read <brief> and follow
it."`; and records `<cache>/attention/runs/<id>.json` and a workspace row
`kind: run`. A plan with sudo steps becomes `awaiting-sudo` (needs-you, key
`sudo`) and launches nothing until "I ran it"; then it launches the rest,
or, with no non-sudo step left, is done (an outcome `by: human`, "you ran
the sudo steps"). `run --login` on an open `hold.credentials` item opens a
terminal running `claude` (no brief, no billing check). `claim` writes
`<cache>/attention/claims/<id>.json` (2-hour TTL; another session's live
claim refuses, 3, naming it). `done --note --session [--failed]` needs the
live claim's session (3 otherwise, naming the claimant), appends an
outcome (`by` the process actor) and removes the claim; `--failed` returns
the item to the person, the reason first among its evidence, and the
approval no longer stands. `run` on work already done is 3 (not
approved), whichever of the three ids names it. **Changing your mind by
a click** *(follow-ups 2)*: an `approved.pending` item's `options` are
the ask's own options other than an approval (decline, other), each
answered by `attention answer` like the first click
(`attention.change_options`; an approval is not repeated, "Run it now"
is the relaunch). While a session holds a live claim they carry
`disabled` with the reason in words, and `answer` still refuses (3), since
a different answer cannot reach a session already carrying the work out.
`attention claim` records, beside the session, the systemd unit the
claiming process runs in (`attention_answers.caller_unit`: the
`self-learn-run-<12 hex>.service` segment of `/proc/self/cgroup`, else
null), so a claim says whether it came from a terminal the page
launched. Only when the claim names exactly this item's own run unit
(`attention.run_unit(id)`, `self-learn-run-` + the item id's 12 hex), the
run record names that same unit, the launch belongs to the current
approval (at or after its approval) and is not stopped, and the claim
came at or after the launch (`attention.stoppable`, gate r1 F1, F2), does
the item also offer `opt-stop` "Stop it" (`via: stop`, `confirm`):
`attention stop <id>` runs `systemctl --user is-active` on that unit and,
when it still runs, `systemctl --user stop` and checks again (3 when it
will not stop, the claim kept); then it writes `stopped_at` into the run
record (the item reads `approved`, not running), removes the claim and
seals a workspace row `kind: stop`, `origin: clicked`. It undoes nothing
the session did and the approval stands until the person answers
otherwise. Any other claim (an agent in the person's own terminal, a
claim with no unit, an older approval's launch, another item's unit) is
a session self-learn did not open: no Stop it, the options' reason says
"it is running in a session self-learn did not open; tell it in its own
terminal", `stop` exits 3 without asking systemd about any unit, and the
claim is never removed; with no live claim it exits 3 (a different
answer is taken already). Refused from an agent's shell (64). **`attention run --json`** prints `RunResult.to_json()`, `{exit,
message, command, brief}`, on stdout whatever the exit; `command` is the
command alone a person runs when no terminal was found (exit 5: `claude
'<brief line>'`, or `claude` for a login), else null, and the answer
verb's `run` object carries the same keys. **While the ledger is
STOPPED** nothing can be
committed and every answer is refused (10), except the person's *Have an
agent look at it* on the `broken.stopped` item that says so: its choice is
held in `<cache>/attention/held-approvals/<id>.json`, the workspace row is
kept pending, and the session is launched on the item itself; its `done`
commits the held choice, then the outcome, once the session cleared the
intent. A session that looked and left the intent alone reports `done
--failed`: nothing is committed, the held choice and the claim are dropped
(the item is the person's again at once), and its note is kept as a
pending workspace row.

**Code kinds** (§3.4.8): `attention fix <id> --option opt-restart` on a
`broken.host` item runs `systemctl --user reset-failed` and then `restart`
of `self-learn-host.service` only, each bounded to 10 s (3 on a failure);
the item ends when the heartbeat is fresh. `opt-login` and `opt-check` are
`attention run --login` and `attention check-login`; *Have an agent look at
it* is an approve option over the kind's code-written plan.

**Undo and redo** (`attention undo <id> [--redo] [--note]`, §3.4.6):
`decided.hook-activated` → `hook deactivate` / `hook activate`;
`decided.registration` → `host remove` / `host add --mode plain`;
`decided.skill` → `skill retire` (written) or `skill rename` back (renamed),
redo in words only; `decided.grant-use` → the inverse from the row's `prior`
(`config set <prior>`, or `config unset` when it is null; `host remove`;
`host set-mode <prior mode>`; `skill retire`), redo the recorded verb with
its `args` (`skill write` from its recorded `--from` folder, refused, 3,
when that folder is gone; `skill veto` too); `decided.withdrawn` → `overseer.conversation.reopen`. Every
other kind has none (3). Person-only inverses run under
`grants.authorize` from an agent's shell. Each undo or redo seals a
workspace row `kind: undo|redo`; the item's `undo.redo` reads the last one.

**The steward re-decides** (§3.4.5). `_ASK_ANSWER_OBSERVATION_RE` and
`_ASK_OVERTURN_OBSERVATION_RE` accept the observers `overseer|human|agent`
and refs `stmt-|chc-`; the overturn regex also matches `user overturned
att-<12 hex> in the inbox`, and `_CONFLICT_RULING_OBSERVATION_RE` matches
the conflict ruling; both bring a case back whatever it decided. The card
(`_ask_context`) quotes a statement as the user's words and a choice never:
"They chose the offered option «label» (not their words)", "They accepted
the agent's draft «text» (not their words)", "Relayed by an agent from
their session: «words»" (quoting the statement it cites). **Questions to
the ask agent reach the steward**: the first packet of each run lists every
`role: user, origin: typed, kind: question` workspace row that no completed
run has read, with its `workspace:` ref and item title
(`workspace_questions`), as statement candidates. What was read is recorded,
never a time: packet 1 writes the refs its prompt listed, and the older ones
the cap left out, as `workspace_questions_read` in the commit that prepares
that session's recipe, and only completed runs count. An attempt that
assembles no prompt (a run resumed past its model phase, a packet whose
inputs were all held) reads nothing, and a row kept while the ledger was
STOPPED and sealed later with its earlier `at` is still listed. A row a
statement already cites is left out; at most the newest 40 are listed, and
the block says how many older ones did not fit (they count as read). Replies
are not listed (the inbox records a typed reply as a statement itself).

**Verbs** (exit codes as contract §4.6): `attention answer` (0 recorded; 2
unknown or closed; 3 refused downstream; 10 held; 64 usage), `attention
undo` (0; 2; 3; 10), `attention run [--login] [--json]` (0; 2; 3; 4; 5; 64),
`attention fix` (0; 2; 3; 64), `attention stop` (0; 2; 3; 64), `attention claim` (0; 2; 3), `attention done`
(0; 2; 3; 10; 64), `case refreeze` (§3a.2).

### 3a.13 Report summaries *(S-140)*

The on-demand summary of a report (`self-learn summarise`, 09 §2.5
"Summaries"). One file per report TEXT:

    summaries/<kind>/<sha256>.json      committed, under the ledger lock

`kind` is `overseer-report` (the weekly report, `overseer/<date>-report.md`,
as its exact bytes) or `inbox-item` (an inbox item, as its packet's
markdown, `attention_packet.render_md`). `sha256` is the SHA-256 of that
text. The file:

| Field | Type | Meaning |
|---|---|---|
| `schema` | int | `1` |
| `kind` | str | as above |
| `ref` | str | the report's date (`YYYY-MM-DD`), or the item id (`att-…`) |
| `source_sha256` | str | the hash the file is named by |
| `source_chars` | int | the length of the text summarised |
| `text` | str | the summary, at most 4,000 characters, never a secret-scan hit |
| `model` | str | `models.summary` at the time (default `sonnet`) |
| `created_at` | str | UTC, `Z` |
| `by` | str | `on request` (the person's click), or `an agent's request` (an agent's shell) |
| `cost_usd` | float or null | the call's cost as Claude Code reported it (notional on a subscription) |
| `duration_secs` | float | the call's wall time |
| `session` | str or null | the Claude Code session id |

Rules. A summary saved for a hash is reused for that hash and never for
another: a changed report has a new hash and no summary until a new
request (the page may show the newest older one for the same `ref`,
marked as written for an earlier version). `--again` replaces the file
for the same hash (git keeps the earlier one). The commit subject is
`self-learn: summary <kind>:<ref> <sha256[:12]>`. The write is one recorded
transaction (an intent, op `summary`). A commit the ledger refuses is undone
at once: each file back as it was, nothing staged, no intent left, so no page
shows the summary as saved and the person can try again *(gate r1 fold)*. A
process killed between the write and the commit leaves the intent, which the
next ledger write rolls forward; op `summary` is in
`intents.NO_HOST_PHASE_OPS`, so that roll-forward says only "its commit
landed", never "run 'self-learn recompile'". `inbox-item` takes only a report
item (`decided.steward-run`, `decided.overseer-run`); any other is refused
with exit 2 before any call. While the ledger is
STOPPED the file waits at `<cache>/summaries/pending/<kind>/<sha256>.json`;
reads see it, and the next save moves every waiting one in under the lock
and removes it. Each model call, saved or not, adds one row to
`<cache>/summaries/journal.jsonl` (`at`, `kind`, `ref`, `sha256`, `model`,
`outcome`, `cost_usd`, `duration_secs`); the cache files are never ledger
truth (`NOT_REPO_TRUTH`: `summarise._write_cache`, `summarise._drop_cache`).

### 3a.13a The weekly run's review counts *(S-140)*

The overseer's run record (`cases/runs/<run id>.json`, `actor: overseer`)
gains `review`, counted by the runner from `findings.yaml` (never from the
report's prose):

| Field | Meaning |
|---|---|
| `examined` | the `examined` findings the runner kept |
| `agreed` | of those, the ones with `holds: true`: the steward's decision stands as decided |
| `disagreed` | of those, `holds: false` |
| `no_verdict` | of those, no `holds` |
| `findings_dropped` | the findings the overseer wrote this week that the runner dropped (malformed, naming a case not selected, a `holds` that is not true or false); `null` when `findings.yaml` did not parse or the secret scan withheld it, so its entries cannot be counted |

A finding (§3a.2's overseer findings) gains the optional key `holds`
(bool), given on an `examined` finding. A record made before this block
has no `review`, and the weekly report draws no tile for it.

The weekly report's own optional first section `## In short` (three to
five plain sentences, no ids) is accepted, not required: the runner's
heading check takes the seven headings, with or without "Hand steps this
week", each with or without "In short" first; an "In short" written
elsewhere is moved first, like any misordered heading.

### 3a.14 The model of the user, learned on purpose *(S-253)*

The entries of §3a.4 used to be a by-product of other work. A nightly job now
keeps them from the person's own conversations (`portrait/`). It is a model of
a person, not a rule set: each belief keeps the words and the situation it came
from and the times it did not hold. The host starts it once for each night,
after that night's mine has finished (or once the steward's own wait for the
mine is over) and before the steward, as it starts the occasions job (§3a.17);
a reading made by hand does not stand in for the night's.

**Files**, all ledger content: `user-moments.jsonl`, `user-foresight.jsonl`,
`user-talk.jsonl` (append only; a damaged row is skipped) and
`user-portrait.json` (replaced whole). Beliefs stay in `user-model.md`.

- **Perspective order** *(S-283)*. In memory each row has an
  `id` and a boolean `fixed`. The fixed rows give the relative order the
  person chose. On every write of the portrait or a discussion snapshot,
  self-learn saves `order` as the list of ids and `order_kept` as the ids
  of the fixed rows in that same sequence. Older jobs can read both lists.
  Reading leaves the files alone. If older lists disagree, the person's
  choices take precedence. A missing successor inherits its source's place.
  If several wordings in a chain have rows, only the last one with a row
  gives its place to the next wording.
  Perspectives with no recorded place follow in file order.
  - Only current perspectives show. Every ending leaves the perspective's
    row in place, hidden, whether dropped, replaced, joined, split or undone.
    `portrait/places.py` puts a replacement just before its source. Both parts
    of a split inherit the mark. A join takes the first fixed place among
    its sources, or the first place if none was fixed. The original rows
    keep their relative order whichever one the person puts back first.
    An explicit move in a draft fixes the whole sequence, including hidden
    rows. Hidden sources move together just behind the perspective they
    became, in their prior relative order. An older reader that follows
    replacements before reading the chosen order sees the same sequence.
    Undo compares only the rows and marks saved with the draft and says
    when self-learn kept the current order.
  - Self-learn checks the answer against the fixed sequence. If the person
    moves a perspective between that check and the write, the latest choice
    wins in the fixed positions and self-learn keeps the rest of the answer.
    A missing perspective follows its previous neighbor, or goes first if
    none remains, within the bounds set by the fixed perspectives on either
    side when its own place is fixed.
- **Words.** What counts as the person's typing is rule 10 of §3a.6. In a
  multiple-choice answer the typed part is theirs; the clicked label is kept
  apart as `picked`, never as a quote. Pasted text is cut to a marker.
  `miner.skip_sessions`, self-learn's own sessions and scheduled jobs are not
  read. Turns newer than an hour wait.
- **Moments.** `{op: moment, id: mo-<8 hex>, at, ref, uuid, project, quote,
  picked, situation, told, shows, mood, call}`. A later row with the same id takes
  the place of an earlier one; nothing in the file is rewritten. A quote that is not in the turn, or a
  row that trips the secret scan, is dropped. `call: {before, did}` is a
  decision as it stood before they made it, and what they did, both told by the
  reader, which had seen the answer; `before` is never what a guess is made from. A
  `{op: read, through, turns, sessions, refused, passed_over?, from?, turn_ids?}` row committed
  with each stretch is the bookmark. A stretch that fails three times for its
  own sake is passed over and records its start in `from`; a missing login or
  quota never counts. An unreadable transcript keeps its earlier bookmark in
  the cache until its waiting turns are handled or the transcript disappears.
  While a retry is pending, committed reading rows record `turn_ids` to avoid
  replaying resumed or forked copies.
- **What the reader sees** *(S-264, `portrait/words.py`)*. Beside each turn, the
  agent's messages in order, up to 8,000 characters including separators and
  cut marks. Go back to the previous reply once there is an agent message.
  Consecutive replies can answer the same report without reopening its form.
  Keep the newest message first. Spend the remaining space on earlier
  messages sharing words with the reply, then longer messages. Mark gaps
  and cuts. If no earlier message is visible, say only that. Where they answer a question form by picking
  or by typing instead, show every question with each option's label, description and
  preview, as the agent put them. A form over 12,000 characters has its longest texts cut, each with a mark, and keeps
  every question and option. What came before a turn is found by the row each row
  names (`parentUuid`, or `logicalParentUuid` past a compaction), so a stretch they rewound is not taken for it.
  Only the first answer to a form is its answer. An answer counts only when it names an earlier form of
  the same questions by its call id, as for their statements. `quote` must lie inside one unbroken stretch of their
  typing: not across, or in, anything pasted or added by a program, however the turn was cut
  to be shown. `picked` holds only labels that were in the form.
- **Worded without the answer** *(S-264, `portrait/framing.py`)*. What is put to the
  guesser comes from a session of its own for each decision, shown the
  conversation up to the agent's last words before the reply, at most 24,000
  characters, by the same links, so that nothing of the reply, of a stretch they
  rewound, or of what came later is in it. Reserve space for the last agent
  turn and an earlier report in the latest exchange. Prefer substantial
  messages, questions and first responses. Keep a short first recommendation
  alongside the report when both fit in 8,000 characters. Give the remaining
  space to the person's earlier turns before other reports
  and brief updates, newest first within each group. Count omitted messages
  by speaker and present the excerpts in their original order. Where the rows do not say what the reply follows, it is
  not tested. The guess, too, is made one decision a call. The row keeps those words as its `situation` and
  has `blind: true`; a row without `blind` is from before this, was worded by the reader,
  and counts as not blind. Each session also says its part to the person: the wording one the decision, the guessing
  one the guess and its reason, and the comparing one, the first that may see it, what the person did. Those that speak about
  the person in the row are kept so in its `told`, under the checks of a rewrite (below) and of everything a session writes for the
  person; only one that fails is left for the night's rewording. The guesser and the comparison are given the words for agents.
- **Not tested** *(S-264, `portrait/framing.py`)*. A decision that gets no verdict gets a row
  `{moment, at, skipped: <why>, tries?}`, which no count of predictions reads. Without
  `tries` it is closed for good: the transcript is gone, or does not say what the
  reply follows; the conversation does not say what was open; or the model has
  already used it, because something cites it or another moment of the same reply, an entry rests on their
  words from that conversation at the reply or later, or a conversation about the model was
  applied while it waited. With `tries` it waits for the next night: its transcript could
  not be read, or wording, guessing or comparing it failed (three times closes it); no
  model could be asked, or the night had its fill (neither counts as a try). **The learning does not wait for a test.** When the model
  is rethought over a decision that still waits, that decision is closed as learned from before
  it could be tested, with the last reason, and is never guessed. The run's result has
  `not_guessed`, how many that night by reason. Where no model could be asked, or none of the calls came to
  anything, the run goes on and then ends as failed, with that as its problem.
- **Foresight.** Decisions newer than what the model learned are guessed from
  the model first; a second session compares (`same | partly | different`). It is given the
  reader's `did`, the person's reply and what they `picked`. The reply and click
  take precedence. Only after guessing, the comparison and the miss review
  reopen the transcript by session and turn UUID under the usual authorship,
  paste and redaction rules. Beyond 4,000 characters keep the beginning and
  end of the reply with a mark giving the number of characters omitted. If unavailable the saved
  excerpt is marked incomplete. No extra copy of the reply goes into the ledger.
- **Rethink evidence** *(S-296)*. Keep moments cited on either side of
  current entries whole. To fit 560,000 characters, omit the situation from
  older uncited moments first, marking the gap. If still too long, share the
  remaining room among those rows, shortening the long ones and counting
  omissions when even a short entry cannot fit.
- **Prediction record.**
  *(S-264.)* A row also keeps `from` (the entries the guess went by, at most three; `[]` when it said there were
  none; absent when it did not say, or named only what does not exist), `topic` (a short heading) and, for a miss,
  `outcome`, below. Older rows get the heading later. Where `from` is absent, the entries that `because` plainly says the
  guess followed ("um-... notes that", "going by um-...", "(um-...)") are worked out each time the rows are read, as
  `inferred_from`, and never stored as `from`. One named in doubt, in contrast or in passing does not count. `missed` on
  some rows is a sorting that was taken out, and is not read.
- **What comes of a prediction** *(S-264, third part, `portrait/misses.py`)*.
  - *Right (`same`):* it counts for the entries it went by. That is read off the rows whenever it is needed and
    never stored. The agents' view adds it to an entry's evidence: "Gone by in 6 predictions: 4 right, 1 a wash, 1
    wrong (2 worked out from an older reason)." The last ten right ones whose `from` is `[]` go to the distiller, as
    something known and written nowhere.
  - *Not right:* it waits until it has an `outcome: {kind, at, text, touched, question?, case?}`, added in a new row
    for the same moment that keeps everything else in the old one. `kind` is `changed`, `kept` (nothing changed) or
    `asked`. `text` is the reason, told to the person, at most 500 characters. `touched` lists `{id, did, moments?, by?}`
    for the entries concerned: `wrote`, `replaced` (`by` the new one), `dropped` or `evidence` (with the `moments`
    added) for `changed`; `kept`, or `same` where another miss of that run changed the entry, for `kept`; `asked` or
    `argued`. `question` is `{id, text}` of a question under `unsure`, `case` the id of a case (§3a.16). `at` says when it
    was looked at: an old miss is judged against the model as it stands then.
    `counted` lists the entries that stood and held the miss's own moment as evidence, for or against, when the session
    answered, before anything it changed itself: what it was told had learned from the miss since the guess.
  - *The session* (`models.user_distiller`) gets up to five misses, the one that waited longest and first those that
    went by the same entries. With each come the person's words, other moments that share words with it, every entry the
    guess went by with up to twelve moments a side and what came of earlier misses of that entry, and the titles and
    limits of all other entries. A decision still to be guessed is never shown. No prompt is longer than 240,000
    characters: each moment stands in it once, misses that do not fit are left for the next session, and what is left out
    beside a single miss is counted there.
  - *Each answer carries its own changes* and nobody else's: `changes`, a `question` or a `case` stand under the miss they are for.
    A miss that went wrong as another did says so with `same_as`, and stands or falls with that one's change. The session
    does not order the principles; a principle that replaces one takes its place.
  - *Whole or not at all.* An answer is tried out when it comes back, and carried out again under the ledger lock on what is there by
    then. If any part of it is refused, can only be done in part, or concerns an entry that changed since the session
    read it, nothing of that answer is written and the miss goes on waiting. Changes, outcome, question and case go into
    one commit; the portrait, and what the distiller last learned from and when, stay as they were. A good answer is
    written whatever is wrong with the others, and what was wrong goes back once, for the misses still open only.
  - *What is the person's:* entries they wrote, confirmed or put back, and every entry that an open draft of theirs would
    change, however old the draft, are protected. Evidence may be added to a confirmed reading outside a draft, never to
    the person's own words. An open draft also prevents a case (§3a.16). No title may read like one they turned down or replaced, capitals and the full stop aside.
  - *The words.* `text`, and every title, reason, limit, drop reason, question, case and hearing's reason a session writes, is checked
    by one function (`voice.faults`) before it is stored: no "they" or "them", no id, no word that is never used, self-learn not called
    "it", nothing that looks like a secret. The distiller's new entries, portrait and questions pass the same check.
  - *Void.* An outcome whose only change was evidence that the fit check has since taken off counts as none, and the miss is back
    in line. Each miss answers for the evidence it added itself.
  - *Learned since.* A guess is made before its decision is learned from, so an entry that holds the miss's moment as
    evidence took the miss in after the guess. The session is told which entries do, beside each miss, and gets them in full;
    it is not told when an entry was written, and may not say that a guess overlooked an entry unless the guess went by it.
    A `kept` outcome without `counted`, for a miss that some standing entry now holds as evidence, was given without that
    knowledge: it counts as none and the miss is back in line, after those never looked at. The page's read gives every
    prediction `learned_from`, the entries that hold its moment today with the side, and says of a miss in line whether it
    is looked at for the first time or again.
  - *In vain.* Each time a miss is asked about without an outcome being written counts, whether the call failed, the answer was
    unusable or it was refused under the lock (`miss-tries.json` in the cache). One that failed comes after the others and is asked about
    alone. After two (`user_model.miss_tries`), the nights leave it for six days; a run by hand asks at once. It never leaves the line.
  - *Questions.* Every question under `unsure` has an `id` (`ask-<8 hex>`), and is told apart by that; one from before has only its
    text. One asked because of a miss names entries that are the person's in `beliefs`, and carries `misses` (their moments) and
    `asked`. No two that wait or were answered may read the same; a later miss joins a waiting one by its id. They stay
    as they are through every rethink, until the person answers or an entry they are about is confirmed, reworded,
    dropped or replaced, which closes them in the same commit.
  - *A rethink of the past* (`distil(upto=...)`) gets nothing that came of predictions: no tallies, outcomes or questions.
- **Distilling.** Runs when eight moments are new, when the person answered
  something, or a week after the last one if any moment is new. It proposes
  principles (container F; at least three moments, from two conversations or
  more), beliefs (container D), evidence for or against an entry, and drops; it
  orders the principles and writes the portrait and what is unsure. Code checks
  the proposal and returns it with the faults, twice at most (`user_model.rethink_tries`, one less), before applying it
  in one commit with actor `distiller`. Neither this job nor the session about a miss
  may add evidence to A, E or an `own-words` principle in F (`user_model.own_words`).
  A confirmed reading may still gain evidence. A job can drop or replace an entry the
  person wrote on their page, confirmed or put back (`user_model.vouched`) only by
  winning a case (§3a.16).
- **How many entries** *(S-272)*. The distiller is told how many principles and
  beliefs are current and the aim (six to twelve, and about 50, `distil.BELIEFS`); which beliefs rest on fewer
  than three moments; and which no prediction or decision has gone by, counting those that went by an
  entry it took the place of. Entries the
  person settled are counted and not named. What is asked is the same whatever the number. The aim is told and never enforced: no code drops an entry for the count.
  - *Several into one (S-279, S-280).* There is no mechanism for bringing entries together. The rethink and the session about a miss are told in one
    sentence that it is not asked for, and that one new entry that `replaces` two that plainly say the same thing is fine, with a `why` that tells the person why they
    belong together. Nothing points at entries to bring together, and an `into` on a drop is not read. The overseer and the
    steward can end an entry in favour of another (`consolidated-into:`, §3a.4), and so can a draft the person applies.
  - *What a new entry takes over (S-280).* The same for one entry put in other words and for one in place of several, except where it says so:
    - *Evidence* (`distil._behind`). What the answer names and all that spoke for the old entries speaks for it. What spoke against them speaks against it when they are several; one entry
      put in other words may have answered that. A moment never counts on both sides: against wins, whatever the answer says, because the rethink is told how many such moments an
      entry has and not which, and only the evidence check (below) reads each against the new words and moves it. What that check found about an entry that reads the same holds: a moment taken off stays off, and
      a last moment kept though it does not fit (`unfit_kept`) goes where it was found to belong as soon as anything else speaks for the new entry. New evidence for a standing entry never moves a moment
      that is there on the other side either; a moment that one answer names for an entry and against it, in one change or in two, counts against.
    - *What it gives way to.* An answer that leaves `yields_to` out keeps what the old entries gave way to; `[]` means nothing.
    - *A place the person chose* in the order of the principles passes to the principle that takes the entry over, the first chosen place when it takes over several. The prompt, the check and the write
      all read the order that way. Each ended principle keeps a hidden place for when the person puts that principle back.
    - *The `why`,* needed for several: one the person can read, of at most 500 characters, or the answer goes back. Each ended entry keeps it whole as `joined_because`.
  - *All or none.* When any entry to be replaced is no longer to be had at the time of writing, or holds evidence the session was not shown (a decision still to be guessed, a moment that cannot be
    read, or anything after the day a look at the past stops at), when nothing would speak for the new one, or when that check found different things about one moment for two of them
    that read as the new entry does, none of them ends and nothing is written in their place. When nothing else is wrong with the answer, the rethink makes its other changes,
    a question or a link that names the new entry means those that stayed, a principle that stayed keeps its place behind the one before it or what took that one's place, and `left_out` in the result says what was not made, which the job prints. The session about a miss is told and asked again.
    When a moment that different things were found about is all the support the answer names for the new entry, the entry rests on nothing: that is a fault in the answer, so the whole answer goes back
    to be corrected, in the rethink too, and nothing of it is written until it passes. If the session was not shown that moment, the correction does not mention it. In one answer an entry ends
    once, and is not given evidence as well as ended; that goes back.
    An entry the person wrote or confirmed, or has in an open draft, is not replaced, here as anywhere. A place the person gave an entry under a principle does not stop a replacement: it goes along (§3a.19).
  - *What is kept.* An entry that ended in favour of another is `consolidated-into:` that one, with the reason why the two belong together, if it has one, in
    `joined_because`, which the page shows beside the title of the other. It is not listed for the agents as no longer held, because it is
    still true, nor for the distiller as replaced by the person.
  - *Putting one back.* Ordinary put-back (distinct from undoing a reword below) ends the entry that took its place only when a job wrote it in place of
    this one alone, which it keeps as `rewrote`, no other entry went into it since (that takes `rewrote` away), the person did not
    write or confirm it, and no open draft of theirs would change it, checked under the lock. A principle that took the place of a belief
    has no `rewrote`. In every other case both stand, and what the person is told says so, by the title of the current entry this one had become.
    An entry without `rewrote`, from before it existed, is never ended. One that reads the same as the
    current entry it had become, through as many as it takes, is not put back until the person has put that one in other words. Moments that a rewording was given after
    it was written end with it. A draft cannot be
    undone once another entry went into one that it made.
  - *The session about a miss* (above) is told the counts too, though not which entries to look at, and to add evidence to a
    standing entry, or word it better, before it writes a new one.
- **Links follow** *(S-272)*. An id in `yields_to` whose entry ended in favour of another
  means the current entry that one became, through as many as it takes, whoever ended it (`user_model.became`). It is
  followed each time the document is read, and the next write stores it. An entry never gives way to itself, and names
  another once. A link to a dropped entry is left as it is, for when that is put back; neither
  the page nor any agent is shown it until then. A put-back turns the links of dropped entries back too.
- **Optional entry fields:** `about`, `limits`, `yields_to`, `moments`,
  `against`, `confirmed_at`; since S-264 also `acted_on`, `acted_against`,
  `judged`, `unfit_kept` and `addressed`, below, `joined_because` on an ended entry, and `rewrote` on a single replacement by a job or a reword by the person. Adding evidence does not bump `r`. How strong an
  entry is gets counted from its moments when it is read and is never stored.
- **Two phrases** *(S-264, `portrait/fit.py`)*. `acted_on` and `acted_against`
  each finish the sentence "In 7 conversations you ...": something concrete the
  person did or said, in plain past tense, one line, at most 160 characters, no
  ids. The second is there even when nothing goes against the entry. The
  distiller writes both for every principle and belief it makes, and for the
  line it wants instead in a case (§3a.16); a proposal without them goes back.
  Any current entry that lacks them gets them from a session of its own,
  including one the person wrote or confirmed: the phrases describe a line, so
  nothing else on it changes, `r` and `confirmed_at` included. They last through
  a confirmation, a drop and a put-back. A line the person rewords starts
  without them; one from a conversation (§3a.15) keeps them only when its title
  reads as before.
- **The fit check** *(S-264)*. A separate session gets an entry's title, limits
  and phrases with the moments linked to it (their words or click, and what was
  going on; not which side they are on, nor the first reader's reading) and says
  of each whether the first phrase is true of it, the second, or neither. A
  moment on the wrong side moves; one that is neither comes off. `judged` holds
  every moment looked at, so one on neither side was taken off: the distiller is
  told, and code keeps it from being linked again to that entry or to a later one
  whose title reads the same, whoever writes it; a draft (§3a.15) that names it is
  returned. An entry that says something else starts afresh. A moment the
  answer leaves out or puts in two lists stays unjudged, and so does everything in
  a reply that names an entry twice or holds a list that cannot be read. The last
  supporting moment for a reading stays until another takes its place. `unfit_kept` holds it with the side it
  belongs to ("mo-... neither"), the run names the entry, and it goes there without
  another call as soon as another moment speaks for the entry. The
  three-moments rule for a principle is not applied here. An entry in an open draft
  waits, for its phrases too, until the draft is applied or let go (§3a.15). What was paid for it and how
  often it failed are kept meanwhile, so a draft costs no call and gives no new tries.
  A principle the person reworded stands on their word alone. The check may move or
  remove inherited moments, even the last support, but cannot attach any new ones.
  When the title still reads the same, a last moment previously kept as `unfit_kept`
  goes straight to the opposing side or comes off, as already judged. Different
  wording gets a fresh check.
- **Speaking to the person** *(S-264, second part, `portrait/voice.py`)*. What
  the agents read says "they"; the page says "you".
  - *A moment's* `told` is its `situation` said to the person. The reader writes
    both; `situation` stays as it was and is what agents read. A stored moment
    whose situation may speak about the person ("they", "them", "their", "the
    user", "the person", "the owner", outside quotation marks) gets its `told`
    later, in a new row.
  - *The check* on every such rewrite: it must hold the same words, numbers and
    quoted words in the same order. Only four things may differ: the person
    becomes "you", also before the verb a text begins with ("Wants glue"), and nowhere else; a verb
    of a fixed list, right after a subject that changed, takes the form that goes with
    it; "they" or "it" becomes one word, a name that stands in the text itself or beside
    it ("the agent", "the books"); an article or a contraction. So a lost "not", two swapped
    numbers, or "before" for "after" is refused, as is one that uses one of the
    words above, names an id or trips the secret scan. Code cannot tell
    whether a "they" was the person or somebody else.
  - *What is compared letter by letter* (S-270). The product's own names "the user
    model", "the user-scope ..." and "the user scope" are names of things and stay; any other "the
    user" is the person. What stands in square brackets, and every id, stays as it was. A noun never
    loses or gains an "s", so no word that is also one is on the list of verbs. "Themselves" may stay
    where it stood or become "yourself", and nothing else may change on its account: only the model can tell
    whom it means. Beside one that stays, every comma, colon, semicolon, round bracket and dash stays where
    it was too (all dashes count as one): "The user said the agents
    themselves signed" is not "You, said the agents themselves, signed". A full stop is not compared.
    An explicit "the user" becomes "you" and never a name, not even one of the product's own. A rewrite may not call self-learn "it", whenever it
    is made; what is stored already is not checked for that again.
  - *An older line* that may speak about the person is read once by a session
    that either leaves it as it is or rewrites its title, reason and limits,
    under the same checks, with "you" in the title. It keeps its id, `r`,
    evidence, phrases and `held_since`; `addressed` marks it as read. It may not
    come to read like a line the person turned down or replaced, or like one
    that some of its evidence was taken off. A line in the person's own words, one
    they confirmed, and one that any open draft of theirs would change, however
    old the draft, are never touched.
  - *A prediction* that lacks a `topic` gets one from what its row
    says, in a new row for the same moment that takes the old one's place. The
    answer may be that the row does not tell; `sorted` marks it as looked at, and a
    row with nothing to go by is not asked about.
  - *A prediction's* `situation`, `guessed`, `did` and `because`, where they may speak about the
    person, are told to them under the same names in its `told`, and so is `why`. The agents, and the
    guess and its comparison, go on using the row's own. A new prediction is told to them when it is made, above; this is for
    older ones and for what failed the check then.
- **When.** Each distil checks the links it added, right after its own commit.
  Before it, the night looks at the misses in line, in at most three model calls
  (`user_model.miss_calls_per_night`), the hearings of cases it argues included. They are some of the night's four below, so one is left. Without a login or quota it stops there, and what was answered before that is kept.
  The nightly job then goes on with whatever is still missing anywhere, of any
  kind, the oldest need first (the day an entry is held since, or of the moment
  or prediction), but not
  with a batch that already failed twice that night, and not at all when there is
  no login or quota. All of these share four model calls a night
  (`user_model.upkeep_calls_per_night`). `self-learn user-model refresh-words [--json]`
  does all of it at once, by hand, the misses first, with real model calls: one for every five misses, and an estimated eight for the
  phrases and the fit of 75 entries and 1,200 moments, and nine more for the
  rewrites. An entry's phrases come before its fit, an entry is never
  split over two sessions, and what is left out or wrong is
  asked for once more. Conclusions are saved after each answer; moments and
  predictions once for each batch, after that second answer. What was answered
  about each piece is kept in the cache until its commit lands, whatever else a later run asks
  about with it, so an interruption never pays for it
  twice. Two answers that cannot be used are a problem like a failed call: the
  page says so and the night's result is `failed`, the third time too. What failed on three runs (`user_model.tries`) is left
  as it is (`given_up` counts it, and evidence that waits for it is not called
  work to do) until somebody runs the verb, or the instructions for that kind of work
  change: then the nights try it again, three times at most (S-270). The message of
  the run in which it failed for the third time already says so, and counts it in `given_up`, not
  under what the next run goes on with; so does a run by hand that fails on it once more. When the
  night has no call left for the second answer, the next night's answer is the second, with
  what was wrong with the first, and the failure is counted then. The good answers beside it wait in the cache.
  Failures are counted for each kind of work under its instructions, and paid answers are kept whatever the
  instructions, and checked before they are used.
- **What became of decisions** *(S-264, `portrait/outcomes.py`)*. Read the
  steward's and overseer's cases (§3a.2) whose frozen text still checks out.
  Each case counts once for each conclusion in `Dependencies.user_model`.
  Keep the cited revisions alongside the ids. The read gives the decision,
  its date, the lesson, what was carried out and the events that followed.
  The totals for one conclusion are `count`, `stood`, `reversed` and `unknown`.
  - **Stood** needs agreement about the decision, a redo or the overseer's
    `examined` finding with `holds: true`. Match the case and observation id
    to the finding in the run. An examination without a verdict says nothing
    either way. A conversation about a reading answers that reading alone,
    even when the case was shown alongside.
  - **Reversed** means someone corrected the decision, the overseer found
    the decision wrong or a later action undid the decision. If the action
    undid one of several lessons, say how many lessons the decision covered.
    Keep who, when, what changed and the source where known. A verdict alone
    says nothing about whether a replacement was carried out. A `corrected`
    line that says `human` is the owner's only where its commit says they
    wrote it (§3a.2). Otherwise the event stays, by nobody known, and settles
    nothing *(S-271)*. A note says who wrote it apart from who
    acted (`note_by`: `human`, `agent`, a job, or null when not known): the
    owner's click on an agent's draft is the owner's act with the agent's words.
  - The owner's last explicit verdict or action wins. If the owner put the
    decision back or upheld it, the decision stood and stays out of the
    reversal queue. Keep earlier events visible. When only agents have acted,
    the latest verdict or action with a result wins, so a decision that one agent
    reversed and another later upheld stood, and is no case.
  - Follow the case on the ledger commit to the next change on that lesson.
    A merge breaks the chain. When a commit or its actor stamp is missing,
    use the linked successor's receipt or an unambiguous next receipt. Only
    an applied opposite action counts. A reopen undoes a rejection. An
    undefer counts only before the date in the defer commit. A receipt alone
    cannot establish that date. A move between projects must take the lesson
    back to the place it came from.
  - Skip skill renames. A change of placement by the steward or overseer
    can strengthen a lesson, so keep the move as context. Track hook switches
    separately. Initial activation leaves the placement in force. A later
    switch off undoes the hook, and switching back on restores the hook.
    Count a switch recorded in both git and the workspace once. A sealed
    workspace undo of a hook or skill change identifies who acted.
  - Match an inbox reply by the observation's statement or choice and the
    original item's id, following linked cases to the current decision.
    A reply about a whole run can reach many cases. The first case listed
    has no special claim to that answer. Only a statement supplies a quote.
    Keep answers, confirmed repeats and later retirements as context. Even
    a reply recorded as an inbox “overturn” can mean agreement.
  - **Not known** covers everything without a verdict or an undo, however
    long ago self-learn acted. No model call or new ledger file is needed.
  - **A reversed decision is a case** in the same line as a missed prediction
    ("What comes of a prediction", above), once however many conclusions it
    leaned on, and under every rule there (one limit is known: it is not a moment, so no conclusion can cite it, or the
    person's words in it, as evidence; a change rests on moments that show the same): written whole or not at all, the
    person's own lines, the wording and secret check, the tries, the night's
    calls and hearings, the length of the prompt. The session gets the question,
    action, reason, conclusions, response and any later verdicts, under the
    names "self-learn decided" and "what followed", and is told that an
    agent's objection does not show what the person wants. It also hears which cited
    conclusions have changed, lapsed or disappeared since. A decision that stood
    or is not known is no case. The distiller sees the latest reversed decisions among the wrong guesses.
  - The answer is saved as `{decision, basis, outcome}` in
    `user-foresight.jsonl`. The basis names the reversal by time, actor,
    reference and lesson where known, and the case's id in the line is the decision's
    with a mark of the basis, so a later correction from the owner is a case of
    its own, and an answer to the older one cannot settle it. When the owner puts the decision
    back, it leaves the line; what was changed because of it stays in the history of
    the conclusions. These rows have no prediction verdict and never count
    toward prediction accuracy.
  - *Who reads it.* The agents' view adds to an entry's evidence: "Self-learn used this
    conclusion in 3 decisions about lessons. 1 decision stood. 1 decision was reversed. The result is not known for
    1 decision." The page's read has it under each belief's `used` (§3a.10b). A rethink of the past
    gets none of it.
- **The person's acts** (`user-model answer | tell | restore`) write at once,
  with no model call, and refuse an agent's shell. Their words become a
  statement (ref `page:you#<8 hex>`) and an entry in container A when they tell
  something new or reword a conclusion. An entry they say is not them lapses
  and is shown to the distiller so it is not inferred again.
  - **Rewording a principle** *(S-278)* replaces it in F, in the person's
    own words, held from today. Under the ledger lock the same revision and title must
    still stand. The title edit keeps the exception (`limits`), the subject and what the
    principle gives way to. The known moments for and against it follow on their respective
    sides, excluding those taken off a line that reads like the new title. The old entry
    ends in favour of the new one. The person's placements follow that single successor
    (§3a.19). The new principle takes the old one's place and fixed mark and
    replaces the old one wherever another entry gave way to it. The order and the
    questions still open are saved in one version of the portrait with the entry change.
    A won case that replaces the new words writes another principle.
    Earlier answers stay as recorded.
  - **Putting back the old wording** reveals its own row. If an older file
    kept only the replacement, self-learn puts the original immediately
    after the replacement with the same fixed mark. Incoming links follow
    the replacements to the end and return to the original when the last
    replacement has been dropped.
  - **Undoing a reword** *(S-283)*. For a conclusion or a perspective,
    self-learn checks the revision and title under the lock when the person
    rewords the entry. The new entry names the original in `rewrote`.
    `user-model restore OLD --undo-reword NEW` requires that exact pair under
    the lock. The new wording must still stand in the person's own words,
    unconfirmed, with no other entry folded into it and no open draft changing
    it. Otherwise self-learn refuses the undo. In one commit self-learn lapses
    the new wording and restores the original entry, advancing its revision
    and returning its place and incoming links. Its evidence, exceptions,
    outgoing links and review state remain, even for identical wordings.
    A placement on the new words follows `rewrote` to the original while
    the new words are undone. When rewording closes questions from missed
    predictions, self-learn saves those questions in `user-challenges.jsonl`
    as `{op: reword, new, closed}` in the same commit. Undo reopens them if
    their subjects stand and no equivalent question is open or answered.
    The statement and both wordings remain in the ledger. Self-learn leaves
    the withdrawn statement out of the rethink's evidence and refuses the
    undone title unless a standing entry reads the same or the wording
    already matched the original. Undoing an unchanged title withdraws
    no words, even if the original later changes. Agents never see a
    standing title repeated under “NO LONGER HELD”.
- **Agents' view** (`portrait/view.py`): the steward's `user_model` block and
  the overseer's `how-they-decide.md`. Their own words first, then the
  principles in order, then the beliefs, each with its limits, its evidence and
  whether they have seen it. Of the open questions, the latest twenty, 300 characters of each, and how many more there
  are. Nothing waits for them to look.
- **Read:** `user-model` (§3a.10b), the pages under `/you/model` (09 §2.8). **Job:** `user-model`, once
  a night before the steward, at most four stretches (`user_model.stretches_per_night`; all numbers of this section that a
  person can change are under *How much a night does*, below). A night that fails, for
  any reason, says why on the page, and its result is `failed` or a crash (`ok`
  otherwise), which the inbox reads (§3a.11). `self-learn user-model
  learn` reads a whole history by hand. Settings: `user_model.enabled` (tier C,
  on), `models.user_reader`, `models.user_distiller`. The findings (§3a.20) run
  last in a night, and not when a part of the reading was passed over. Their
  problems are kept in `findings-state.json` and do not fail the night.
- **How much a night does** *(S-290)*. Each limit on what the job asks of a model is a tier A setting, read when it is
  needed, so a change counts from the next night on. In a count, 0 means none.

  | `user_model.…` | Default | What it limits |
  |---|---|---|
  | `stretches_per_night` | 4 | Stretches of about 80,000 characters read. `user-model learn` reads all there are. |
  | `predictions_per_night` | 12 | The newest decisions predicted before they are learned from. The others wait, and are closed as not tested once the model has learned from them, which is mostly the same night. |
  | `miss_calls_per_night` | 3 | Calls about wrong predictions and reversed decisions, hearings included. Never more than the next. |
  | `upkeep_calls_per_night` | 4 | Calls for phrases, the fit check and the rewrites, those about wrong predictions included. |
  | `miss_tries` | 2 | Failed tries at one wrong prediction before the nights leave it for six days; then the count starts anew. The second try in one session is a try too. |
  | `cases_per_night` | 3 | Cases against what the person settled (§3a.16), in 20 hours, whichever job makes them. |
  | `rethink_after_moments`, `rethink_after_days` | 8, 7 | New moments that make a rethink due, and the days after which one new moment does. |
  | `rethink_tries` | 3 | Versions with faults before a rethink is given up for the night. |
  | `sorted_per_night`, `sorting_calls_per_night` | 20, 2 | Conclusions sorted under principles, and the calls for that in 20 hours (§3a.19). |
  | `tries` | 3 | Failed tries at one stretch, prediction, wording or sorting before it is left alone. |
  | `findings_…` | | The four of the findings (§3a.20, *What it costs*). |

  Each has a lowest and a highest value that the job can work with. One outside them is refused when it is set, and one
  written into `config.yaml` by hand is passed over with a warning, like any other value that is none.

  What stays fixed is no choice of a person's: the size of a prompt, how many cases one session reads (five), one second
  answer about what the first left out, and the pauses.

### 3a.15 Talking the model through *(S-254)*

The person can open a conversation about an entry, a paragraph of the portrait,
a question it is unsure about, a guess, the whole page, or a finding (§3a.20)
(`portrait/discuss.py`). It may end in any change, or none.

**File:** `user-discussions/disc-<8 hex>.jsonl`, append only, one per
conversation. Ops: `start` (`about: {kind, ref, text}`), `pinned` (only about a finding), `said`
(`who: you | agent`), `draft` (`n`, the whole draft or null), `outcomes`
(for one draft), `applied` (what it made, and what stood before), `undone`
(with `kept_later_order: true` only when the draft set an order and
self-learn kept the current order on undo).

- **A turn** (`say`) keeps the person's words first, then replies from the
  model, what lies behind the subject, related moments and the draft. The reply
  streams; a draft, when it moves, follows a marker line that is never shown.
  Code checks the draft and returns a faulty one once; if it is still faulty
  the old draft stands and the page says so.
- **The draft** holds entries (`from` names what each replaces: one to reword,
  shared to split, several to merge, none for new), drops, an order, portrait
  paragraphs and answered questions, each with the question's id: a draft does not apply when that
  question is no longer waiting, even if another reads the same. Nothing reads it but this conversation.
- **Outcomes** are a separate call, run beside the talk: three to five
  situations, from past cases and moments where one fits, each with what an
  agent would do today and with the draft, marked `changes`, `same` or
  `too far`. A source the code did not offer is shown as invented. They belong
  to one draft and are predictions, never evidence.
- **Apply** takes the number of the draft on the person's screen and refuses any
  other, or one whose ground has shifted. One commit, no model call. The entries
  it makes are the person's (`confirmed_at`, ref `discussion:disc-...`): it
  takes a won case (§3a.16) to move them.
- **What stays settled** is kept in `user-portrait.json`: `kept` (paragraphs a
  new portrait must repeat word for word), `gone` (paragraphs not to say again),
  `settled` (questions answered) and the ids of the fixed rows in `order_kept` (§3a.14). The distiller is told, its
  proposal is checked against them, and checked again under the lock. It also
  reads the person's side of these conversations, and runs the night after any
  new one, except those about a finding, which teach only through Apply (below). For as long as a draft is open, no job changes, ends or adds to an entry it would
  change, or argues against it: the draft could not be applied any more *(S-272;
  this ended after 14 days before)*. A stored draft of which a part cannot be read holds every entry it or its
  conversation names, and no other *(S-276)*. When the third answer of a rethink fails only over changes
  to such an entry, and those changes have no other fault, they are left out and the rest is used if it passes the same checks alone; the run's result
  says what was left out (`left_out`) *(S-276)*. For 14 days after it was written, the distiller also leaves
  its proposed paragraph and question changes to the person and
  defers reading the conversation. After that, those two holds end and the
  conversation becomes eligible for the next nightly reading. The draft
  remains open and can still be applied if it fits. The You page's read
  always lists discussions with an open draft, alongside up to 12 others.
- **Undo** takes back the last applied draft of a conversation and nothing
  settled or rewritten since. The before and after snapshots store `order`
  and `order_kept` as in §3a.14. If a clear and a reply share a draft
  number, the last matching draft before the application is the one applied.
  Undo compares the current order and marks of the rows the draft saved
  with the order and marks as recorded at application. When both match,
  self-learn follows later replacements to put back the earlier order and
  marks, including hidden places. Newer perspectives keep their slots and
  independent marks. Otherwise self-learn takes the draft back and keeps the
  current order. The conversation reports both actions if the draft set an order.
  Another wording inherits the original mark even when the person has
  already put the original back. A later move stands, with
  restored perspectives inheriting the place and mark of the draft wording.
  Every wording the undo ends keeps a hidden row. Once a line the draft
  made has been changed again, there is nothing to undo.
- **A finding** *(S-285)* (§3a.20) is the sixth subject: `about.ref` is its id and `about.text` its headline. It has
  one conversation for good, found by that id, also after a change was applied. The `start` row holds beside `about` the
  `version` and the `finding` as it was shown. When a newer version stands at the next opening or message, a row `{op: pinned,
  version, finding}` is added first. `user-discussion` and the list of recent conversations give the `version` it holds with
  that version's headline, and leave the stored finding out. While learning is switched off, self-learn refuses to open a
  finding. A message in an existing conversation uses the version already saved there.
  - *What the session is given:* the finding as shown, the conclusions behind it as they stand now, one that was folded with the
    id of what it became and that one with its evidence *(S-302)*, moments of both sides, the
    decisions with their results, the cases with their outcomes, those of both when one was folded and each with the
    conclusion it went by, and what changed since it was written, at most 60,000
    characters. Rows go in whole, the newest first from each side in turn, and it is told how many of each were left out. It is
    told that the finding is self-learn's own reading and may be wrong, and that a line of the draft comes from what the person
    says and not from the finding's words.
  - *It does not teach.* What the person says there changes the model only when they apply a draft. `discuss.teaches(about)` is
    the one place that decides this, and it is false for a finding: the nightly rethink neither reads these conversations nor
    starts because of them, whatever is quoted in them. An open draft still protects its entries, like any other. A hearing
    (§3a.16) about a conclusion that came of such a conversation is given what the person wrote there before that draft was
    applied, and nothing they wrote later.
  - *What settles it.* Of the drafts applied in it and not undone, the last one that replaced or dropped a conclusion the
    finding rests on, or one that this was folded into, or one that came of it in this conversation, or that answered the finding's question. Applying something
    else settles nothing.
- **Questions keep their key** *(S-285)*, in conversations about any subject. The key is the question's id, or its
  text where it has none. The text and key of every waiting question are noted before the session is asked. An answer is kept
  only while the same pair still waits when the reply is there; the draft stores the `key`, and it is compared again when the
  draft is applied. If the question changed, only its answer is left out, the rest of the draft stands, and the person reads
  that the question has changed. A draft from before this has no key and is checked as it was.
  A finding's own closing question has no stored key. If the session treats an answer to that question as settling a waiting
  question, self-learn asks once for a correction that expresses the answer as a change to a conclusion. This is recognised in
  the session's own words before any answer is bound to a key, so a waiting question that reads the same is not touched, and
  the other answers are bound as always. The person reads which question's answer could not be turned into a change.
- **One reply per turn, and a correction of a draft that cannot be used.** A turn makes one call. Only a draft that fails the
  checks, or answers a finding's closing question as if it were a waiting one, gets a second: one correction request, which
  is the first request again with the draft and what is wrong with it, and asks for the corrected draft whole. No evidence is
  added to it. The corrected draft replaces the first entirely. If it is still unusable, nothing is saved from the turn but the
  words, the draft that stood before stands, and the person is told that. The same goes for a correction that would not fit in
  one request: it is not sent. So it does when the correction was asked for
  because of a closing question and Apply would store no conclusion for it, and drop none, that is not in the earlier draft or
  the model already.
- **Only an explicit `null` empties a draft.** A draft that comes to nothing, in a first reply or a correction, leaves the
  earlier one standing with its cards and answers, and the person is told that nothing was changed in it. That includes one that
  gives only the order as it is, or only an answer to a question that has changed since.
- **Names.** The session is told that in every sentence the person reads self-learn is named, an entry is "a conclusion" and a
  principle "a perspective". Nothing checks the words of an answer.
- **A line that replaces another** keeps what it gave way to. No job may bring back a title the person replaced.
- **Evidence is chosen with all of it in view, or not at all.** This holds in a conversation about any subject.
  - *What was shown.* A draft records, for each conclusion whose whole evidence was put into the request, its two lists as sent:
    `shown: {conclusion id: {for: [...], against: [...]}}`. A moment shown for another reason, or under another conclusion,
    counts for nothing. No record is not the same as a record of two empty lists: no record means not shown, always.
  - *The rule.* The draft's choice of evidence for a change stands only if every conclusion the change comes from has a record
    and the record equals the ledger's two lists now. One function (`discuss._stored`) asks this when the reply is saved and
    again at Apply, so a moment that was added, taken away, moved from another conclusion or turned to the other side is caught
    by the same comparison. Where it stands, a side the draft does not name stays as it was, without the moments it names on
    the other, so a moment is on one side only.
  - *Otherwise:* the wording, reason and limits stand, the evidence is inherited whole with each moment on the side it has now, a
    merge of conclusions that have a moment on different sides is not made, a split is not made, and the person is told. The
    draft's card says in its `why` that the evidence was carried over and not weighed. The saved draft no longer carries the
    choices it could not make, so nothing that happens later can bring them back. At Apply, a split or merge that cannot be made
    is refused with the draft, as anything that no longer fits.
  - *The rest of the reply* is saved without the split or merge, and without an order that names it. If the draft before it
    changes one of the same conclusions or holds an order, or nothing else is left, that draft stands whole instead, and the
    person is told it is unchanged.
  - A draft saved before `shown` was kept by conclusion stands as it was written.
- **The next turn brings the evidence.** When the rule stands in the way of a split, a divided merge or a choice, the saved
  reply carries the ids of the conclusions the change comes from (`bring`), and the person is told, once, what was kept and that
  self-learn's next reply in this conversation will have everything behind them in view. The next request includes the whole
  evidence of each, in the order remembered, each whole or not at all, and records it as shown, so that turn's draft may
  choose, split or merge. The list is cleared once used. Where this conversation has since put one conclusion in the place of a
  remembered one, that one is brought. Any other that no longer stands cannot be, and the person is told so.
  - *Room:* a whole request, instructions included, is held to 360,000 characters (`CALL_CHARS`), of which 20,000 are kept for a
    correction. Evidence that would take it over is left out whole and not recorded as shown, also that of the conclusion the
    conversation was opened about, which comes after the remembered ones. Only evidence and a correction are held back for
    this: the model, the finding, the draft, nearby moments and the talk are always sent. When there is
    more behind a change, or behind one conclusion, than fits one reply, the person is told so and it is not remembered. One that
    only does not fit beside the others stays on the list for the reply after.
  - *What the draft on the table was allowed to choose from is brought as well,* after the remembered ones, because each reply writes
    the whole draft again: a choice would otherwise last for one reply only.
  - The session is told the rule beforehand, and that its next reply will have the evidence.

### 3a.16 Arguing against what the person settled *(S-255)*

What the person confirmed, wrote, applied, put back or turned down ("not me"),
and the paragraphs they settled, stands against ordinary changes, but not for
ever. The distiller may make a case against one (`portrait/challenge.py`), at
most three a night (`user_model.cases_per_night`), whichever session makes them. A hearing is counted before it is sent (`hearings.json` in the cache), so one that
fails is spent too. The kept order and the answered questions are not open to
this. The entries an open draft would change are also protected for as long as it is open, and
the paragraphs it would change for the 14 days of its hold (§3a.15).

- **The bar, checked in code:** at least five moments holding their own typed
  words, all from after the day they settled it, from three conversations on
  three days, fourteen days apart from first to last. Clicked options do not
  count. The distiller is told of a settled line only when that much has been
  said since. The case carries what should stand instead, the argument, and the
  best case for leaving it alone. A case about something the person has taken up in
  a draft since it was made is not heard and waits; the rest of the run goes on.
- **The hearing:** a second session gets the line, their words when they
  settled it, the moments then and since (its own pick as well as the case's),
  the argument and earlier cases. It starts from "it stays". Anything but a
  clear `changes` with a reason leaves the line as it is. A case about something
  the person answered while it was heard is dropped.
- **Won:** the new entry takes the old one's place as an ordinary, unconfirmed
  one. The page shows what they had, what it holds now, why, and the whole case
  until they answer: `user-model answer chal-... --verdict right` makes the new
  one theirs, `user-model restore chal-...` puts theirs back. Either restarts
  the day the bar counts from. What the answer does and the answer itself are one commit. The page
  lists a case, and an answer to it is taken, only while what it changed stands as it left it: the
  line it ended is still ended by it, what it wrote still stands, the person has settled neither
  since, and no later case was won about the same thing. The answer is held against that under the
  lock; one that comes too late changes nothing and says so. `answer chal-...` takes
  `--verdict right` and nothing else *(S-276)*.
- **Lost:** the line stays, and the same case needs three quotes it did not
  have. The distiller is shown why it lost.
- **File:** `user-challenges.jsonl`, append only: `{op: case, id: chal-<8 hex>,
  at, target, kind: entry | not them | paragraph, since, was, now, new,
  moments, argument, for_keeping, upheld, why, r}` (`r`, on a won case about an entry, is the revision
  it ended that entry at; older rows lack it) and `{op: answered, id, at,
  verdict: fair | put back}`. The ties of §3a.19 stand in the same file as rows of their own; neither reader minds the
  other's. The `user-model` read lists the unanswered won
  ones as `argued`.
- `user-model discuss start | say | outcomes | clear | apply | undo`; all but
  `outcomes` refuse an agent's shell, before they look for the ledger. Without `--json`, `start` prints the command to go on
  with, and `say` prints a `problem` on the error stream, before the reply it came with. **Read:** `user-discussion`; the
  `user-model` read lists recent ones.

### 3a.17 Finding occasions when a lesson applied *(S-263)*

The nightly reader and the weekly search have separate switches. The following
five settings are tier C, with no environment or process override. Change them
in the ledger configuration. The reader ships off, so the miner keeps its
existing rule checks until the reader is enabled.

| Setting | Default | Effect |
|---|---|---|
| `occasions.reader_enabled` | `false` | Read new pieces of work each night. |
| `occasions.shortlist_command` | empty | Optional trusted program that receives private work and ranks lessons before the nightly reading (12 §15). Write the path in full. No shell runs. Clear it to leave every lesson open. |
| `occasions.search_enabled` | `true` | Search weekly for lessons without recent occasions. |
| `occasions.route` | `auto` | Use the accounts in order (§3a.22). The older `api` means `auto`. `subscription` restricts all one-turn steps to the Claude login. |
| `occasions.embed_monthly_usd` | `10.00` | Limit embedding charges per UTC month. Zero disables embeddings. An invalid limit or unreadable configuration switches embeddings off. `config set` refuses invalid limits. |

Writing lesson questions, reading, checking, wording a search and judging
the groups each use the one-turn router.
Only a booked Claude session on the dedicated key gets that key. A hold on one step
does not cancel the next. No one-turn Claude session uses Bedrock. Embeddings
have their own limit at $0.20 per million tokens. The monthly tally survives
rebuilding the pieces database. An interrupted write leaves the intended
monthly totals for the next call to finish. If the totals cannot be verified,
embedding stops.

The positive tier A settings are `occasions.calls_per_night` (45, for the
reader, and at most as many again for the second look),
`occasions.pieces_per_call` (40), `occasions.question_calls` (4 sends a night
including retries and replacements of short-list questions, up to 24 lessons each,
only with the reader on and a short-list command set, 12 §15),
`occasions.search_calls` (6 sends for judging and up to 6 for wording searches per week, retries included),
`occasions.parallel` (4, used within 1–8), `occasions.timeout_secs` (900
seconds per call) and, since S-290, `occasions.wait_days` (7: work that waited
longer is given up unread; pieces are kept 30 days) and
`occasions.checks_per_call` (20 findings in one call of the second look). They follow the usual sizing precedence. `models.occasions`
defaults to `sonnet`, with `SELF_LEARN_OCCASIONS_MODEL` ahead of config like
the other model choices.

Since S-312, changes to the writing instructions refresh questions under
that same allowance. The private `question_methods` table records the
method hash and rewrite refusals per lesson and wording (12 §15). Keep
a valid prior question in the coverage count and in ranking requests
until its replacement passes. The ranking program also receives the
working directory's last name, when available, and the agent role and
recipient inferred from the stored kind. The reader's text stays unchanged.

The optional ranking step has three tier A settings with the same sizing
precedence. `occasions.shortlist_keep` (20) counts ranked lessons per piece
and `occasions.shortlist_secs` (7200) counts seconds per night. Both must
be positive integers. `occasions.shortlist_hold_back` (20) is the percentage
of pieces with valid rankings to read with all lessons open, an integer
from 0 to 100. The program receives the same work at every setting. Zero
uses every valid ranking and 100 holds them all back. One nightly usage
row for `shortlist_keep` totals the ranked lessons kept and cut across valid
rankings, including those held back. Its total allowance is the per-piece
setting times the number of valid rankings. The other two limits report
how many pieces went without rankings at the deadline and how many were
deliberately held back.

### 3a.18 What the Anthropic key may spend *(S-263, S-297)*

Every one-turn job shares this key's limit and running total. The order in
§3a.22 decides which account answers each call. See 17 §1d for how the key travels.

`occasions.api_monthly_usd` (float, default `200.0`, tier C, no environment or
process override) is the most the key may be charged in one calendar month in
UTC, by self-learn's own estimate. Zero allows no calls. `config set` refuses
negative and nonfinite values. Like the embedding limit, only an omitted limit
means the default: an invalid value written by hand, or a `config.yaml` that
cannot be read, counts as zero.

- **The record** is `<cache>/occasions/api-spend.json`, private, one row per
  month: `api` and `subscription`, each `{usd, calls, input, cache_write_5m,
  cache_write_1h, cache_read, output}`; `open`, the calls started and not yet
  settled, each at its worst cost; and `provider_limit`, the day Anthropic
  refused the key for want of money. Only `api` and `open` count towards the
  limit. It never holds the key or anything made from it. It belongs to one
  spelling of the ledger folder's path: the same ledger reached through a link
  counts apart, and only Anthropic's own limit covers both.
- **Booking.** Before a call starts, the most it may cost is booked under a
  lock, so parallel calls cannot cross the limit together. Count one token per UTF-8 byte, 20,000 more for Claude Code
  and up to 60,000 for each output. Book four requests at the dearest input rate for each length, carrying all earlier
  outputs forward (§3a.22). Only complete usage on an answer replaces the booking with the larger of the estimate
  and Claude Code's own figure. Only an unsent call or a proven first-request 4xx returns the booking. A status in
  words alone is insufficient. A kept booking may have an entry in `kept`, by booking id, with UTC `at` and `reason`.
  This includes a spend refusal without a status field, an unexpected OpenAI 12-hour write or Gemini tool use.
  A nonzero Claude cache write needs the five-minute and one-hour counts to settle. An older plan estimate with
  only the total can still use the dearer rate.
- **Prices** live in `accounts/prices.py`. A model with no current price cannot run on the key.
- **A record that is missing, empty, damaged or cannot be saved stops this key.** It never counts as zero. `api-spend.lock` beside it holds one byte once a record has
  been written, which is how a missing record is told from a first run.
- **Anthropic's own refusal** (17 §1d) stops the key for the rest of the UTC
  month in which it was seen, or until `config set occasions.api_monthly_usd` is
  run again, the same figure included. A run started by hand
  (`answer(by_hand=True)`) may try once. The stop is saved in the same write that
  keeps or returns the booking. If that write fails, the booking stays, the message
  says so, and no call starts while the record cannot be written.
- **The journal** (`<cache>/occasions/journal.jsonl`) has a row for each occasions call, with the answering account and model. Its fields include `at`, `name`, `job`, `model`, `route`, `ok`, `usage` (its token
  counts and nothing else), `estimated_usd` (what was counted, null when the
  booking stayed or Anthropic refused for want of money), `cost_usd` (Claude
  Code's figure) and `duration_secs`. It holds no text and no key.

A `config` row (§3a.10b) carries `now`. On `accounts.order` it shows the keys
present on the host, the reader order and the current month's estimates.
`provider.name` describes the sign-in. The settings page and `doctor settings`
share those words.

### 3a.19 Which principles a conclusion goes with *(S-277)*

A conclusion is a current entry of containers A to D, a principle one of F (§3a.14). A conclusion **supports** a
principle when it is a case of it, and **limits** it where following the principle would be the wrong thing to do there.
It may go with several, or stand alone. The person reads "perspective" for principle. `portrait/links.py` holds all of it.

**A tie is an opinion about two entries and never evidence for either.** Nothing here writes `user-model.md`, nothing that
counts moments reads a tie, and no prompt but the sorting's own is told of one: not the steward's, the overseer's, the
prediction's or the rethink's.

- **Where.** Rows in `user-challenges.jsonl` (§3a.16), append only. An older version skips row kinds it does not know and
  keeps them; an extra field on an entry would be lost at its next save.
  - `{op: links, at, by: self-learn, of, reads, mark, to, alone, among}`: what one night answered about the conclusion `of`,
    all of it. The last such row about a conclusion counts. `reads` is its title and `mark` a digest of its title, reason
    and limits. `to` has at most two of each kind: `{id, reads, mark, how: supports, stretch, why}` or `{id, reads, mark,
    how: limits, said, why}`, where `mark` is a digest of the principle's title and limits. `stretch`: only the subject is
    close. `said`: the principle's own text names this exception. `alone` is the reason nothing fits, and then `to` is empty.
    `among` holds the `mark` of every principle there was to choose from.
  - `{op: placed, id: tie-<8 hex>, at, by: you, of, reads, mark, under, under_reads, under_mark, how: supports | limits |
    none, why, cancels}`: what the person decided about one pair; `none` is "not there". `cancels` names the earlier
    decisions it takes the place of, which never count again. `under_mark` is null when that principle no longer stood.
  - A row that does not have exactly this shape is left out, and the one before it counts: every field there, also one that may be null, the
    author, the flag of its kind and not the other, no principle twice and no more than two of a kind.
- **What counts is worked out when it is read** (`links.now`), so nothing that ends, rewords or puts back an entry has to
  know of ties.
  - *One of the job's* counts while both entries stand and give the digests it was stored with. A new wording is another
    entry to it, whether under the same id or a new one.
  - *A decision of the person's* holds for its pair and for no other, whatever the job says before or after it. It goes
    along when an entry ends in favour of another. A placement goes along only while exactly one current entry came of
    each; otherwise it sleeps, and counts again when the entry is put back. "Not there" goes along to every entry that
    one became, whether or not the principle still stood when it was said. So does each pair it takes the place of, by itself: a
    conclusion of one pair with a principle of another is not decided about. Of two that meet in one pair, the later row holds. What a
    draft split an entry into is read from its conversation (§3a.15), because the entry names only the first part.
- **What the `user-model` read gives.** `perspectives`, every current principle in order, each with `supports`, `limits` and
  `stretches`: `{id, by, at, sentence, note}`, with `said` on a limit (null for one the person placed: nobody looked)
  and `counts_against` on the others, how many of the conclusion's own moments speak against the principle. `unplaced`,
  each conclusion with no tie, `{id, reason, text, under}`; every current conclusion is either there or under a
  perspective. `tie_notices`, the same shape, says what else happened to one: a tie that stopped counting, or a choice of
  the person's that sleeps, also when the conclusion has another. The reasons are `waiting`, `reworded`,
  `perspective_gone`, `taken_off`, `yours_sleeps`, `alone` and `could_not`. `placing` counts the conclusions: `placed`, `loosely`
  (only a stretch), `alone`, `waiting`, `could_not`. With nothing stored and no failure counted the four are null, empty, empty and null, and
  everything else the read gives is the same with ties and without.
- **The sorting** (`links.refresh`) comes after the words are caught up in the nightly run the host starts (`job.run(nightly=True)`),
  and only the findings (§3a.20) come after it. A run by hand does none of it, nor does one that leaves the model as it is. It uses
  `models.user_distiller`. The findings are reached only when no step before them, the sorting included, was stopped for want of a
  login or quota. Every other end of a nightly run records that they were not reached.
  - *Whose turn it is.* A conclusion no night answered about; one that reads differently since, or that a tie of the job's was
    lost of; one whose last clean tie the person took off; and one that stands alone or has only a stretch, when a principle is new or reads
    differently since. Those that failed least come first, then in this order, the longest held first.
  - *How much.* Twenty conclusions in one call (`user_model.sorted_per_night`), and one more call for those the first answered badly:
    at most two calls in 20 hours (`user_model.sorting_calls_per_night`),
    each booked in `sortings.json` in the cache at the time it is made and before it is sent, so a run cut short has spent them.
  - *What it is given.* Each principle and conclusion with its reason and limits, and the pairs the person decided about. Not how many
    conclusions a principle has, nor which has none: the session would even that out. Standing alone is said to be a good answer.
  - *Checked in code*, each conclusion by itself: answered once; standing principles only, none twice and none the person decided about; at most
    two of a kind; `supports` or `limits` exactly; `stretch` and `said` real booleans; ties or `alone`, not both; every sentence there,
    at most 200 characters, one that a file can hold, and fit for the person to read (`voice.faults`, which looks for secrets too). Good answers are kept, in one commit a call, and under the ledger lock only where
    both entries still read as they did and the person has not decided about the pair meanwhile.
  - *What fails.* A conclusion without a usable answer counts one failure a night (`link-tries.json` in the cache). After three
    (`user_model.tries`) it is left alone, and the page says `could_not` as long as it would have its turn, also beside a tie that is left (as a notice) or an earlier
    `alone` (as the reason, with that one as a notice), until its own text changes. A new principle does not start the count again, nor does a drop and a
    put-back. The night's result says how many answers could not be used, and how many of those for the last time.
    Without a login or quota nothing is counted against any. When any earlier step of that night found neither, also one that went on without
    (the predictions, a hearing, the look right after the rethink), the sorting is not begun.
- **What the person can do.** `user-model place <conclusion> --under <principle> [--how supports | limits] [--instead-of <principle>]
  [--words ...]` and `user-model take-off <conclusion> --under <principle>`. Both refuse an agent's shell, call no model and take effect at once.
  - Both entries have to stand, looked at under the ledger lock. Only the principle that something is taken off may be gone, when a
    sleeping placement still names it.
  - `--instead-of` is a move: "not there" for the one pair and the placement for the other, added in one write and one commit.
  - A new decision cancels, by its row id, every placement of theirs that is that pair today. So putting an older line back never
    brings a cancelled one up again.
  - Taking one off holds for that pair alone. The reply says so, and either what the conclusion is still under or that self-learn will look
    for another perspective.
  - `--words` go through the check for secrets and length that every text of theirs does.
  - "Not my view" of a principle is `user-model answer ... --verdict not-me`, as for any entry. No case (§3a.16) can be made against a placement.

### 3a.20 Findings about the person *(S-285)*

A finding is a short, dated text about what the model of the person (§3a.14) shows and no single line of it says: a headline,
its consequence, the facts, and the evidence beside them. It names what agents do, or did, because of it, and has to be worth
reading if the person never answers. At most four stand on the page, and none is a good answer. `portrait/findings.py` is the
store and the read, `portrait/findings_write.py` the sessions, `portrait/findings_types.py` what the two and the conversation
(§3a.15) share. They run at the end of the nightly job (§3a.14) and by hand with `self-learn user-model findings`.

**No session can put a fact into a finding alone.** One session writes with slots where the facts go. A second judges single
moments without being told what for. Code counts and fills in. A third holds the finished text against the rows. A finding is
never sorted under a type, and a missed prediction is told as a single case with what came of it.

- **The file** is `user-findings.jsonl`, ledger content, append only. A row that cannot be read, or has a shape this version
  does not know, is left out, and the highest sound `version` of an id counts. Ids are `find-`, `fend-` and `frun-`, each with
  8 hex digits. Only `findings.commit` writes it: under the ledger lock, on a fresh look at the model, everything of one run
  in one commit. A finding is sound only with its three template texts and its exhibits, and when each stored exhibit shows
  what the row's own frozen sets hold: the kinds in their order, the sides of a pie of moments and how many there are of each,
  and how many cases or predictions; the cases are named by distinct ids of the set. An exhibit names its sets in a list, and an offer without one is no offer. All this is
  held against the row itself and never against the model as it is today.
  - `{op: finding, id, version, at, first_at, run, issue, text, sets, ranks, readings, exhibits, question, rests_on, inputs,
    filled, shown}`. `issue` is the point in one sentence, for the record. `text` has `headline`, `consequence`, `lead` and
    `settle` with their slots, `filled` what each slot became, and `shown` the finished finding. The page prints `shown`;
    nothing is filled in again when it is read. A version that takes the place of another and does not read the same also has
    `news`: what had changed, and that the finding was brought up to date, for the page's line under it. A version that reads
    the same keeps the line it had. `at` is the day of this version, `first_at` the day the finding took its place.
  - `sets`: `{kind, rule, ids, marks}` by name. A `rule` for `moments` is `{of, side: for | against}`, for `decisions` `{of,
    actor?, result?, window?}` and for `predictions` `{verdict?}`. `{chosen: true, from: <one of these>}` marks rows the writer
    picked: `ids` holds those, `marks` every row the rule fits, and they are shown as examples with how many there are in all.
  - `marks` holds a digest for each row of what could be shown or counted: the words and local day of a moment, the agent, day,
    result and judges of a decision, the result and outcome of a prediction. `rests_on` has, for every conclusion and principle
    the finding speaks of, its `title`, its two phrases, the `mark` of §3a.19 for its text, and the marks of all its moments on
    both sides and all its decisions, also those the finding does not use. A revision is never compared, because undoing a
    change raises it. `inputs` is a digest of the sets, ranks, `rests_on` and question.
  - `ranks`: `{subject, measure: decisions, actor?, result?, window, among, values}`, how many decisions went by each current
    conclusion and principle within the days given. `readings`: `{set, text, named, yes, no, unclear}`, one phrase judged
    against every moment of a complete set, and the events it names with whether each happened. `question`: `{key, text,
    beliefs}` of a waiting question (§3a.15), or null.
  - `{op: ended, id, version, end, at, why, by, detail}`, where `why` is `put_away` (by `you`), `evidence`, `settled` or
    `made_way` (by `self-learn`). `{op: back, id, end, at, by: you}` takes back the one `put_away` it names and no other.
  - `{op: run, run, at, kind: night | hand, wrote, stock, calls, chars, checked, offered, kept, refused}`, one for each run that
    wrote, checked or ended something. `stock` is a digest of the model it read, `chars` what was sent by kind of call, and
    `checked` says of each standing finding that was looked at `{version, result: kept | withdrawn | could_not}`. A run that
    could do nothing leaves no row.
- **Slots** are the only way a fact gets into the text:

  | Slot | What code puts there |
  |---|---|
  | `{count:a}` | how many rows set `a` has, in digits |
  | `{first:a}`, `{last:a}` | the local day of its first or last row |
  | `{share:r}` | of how many moments reading `r` is true: "three of the four", "all nine", "none of the nine" |
  | `{rank:p}` | where a conclusion stands, always with what it is compared with and the days: "more than by any of the other 41 conclusions and perspectives between 5 October and 9 November" |
  | `{title:um-...}`, `{quote:mo-...}` | the stored words, in quotation marks |
  | `{reason:um-...}`, `{limits:um-...}` | the reason stored with a conclusion or principle, and its limits, in quotation marks |

  Counts and days come from complete sets, whatever part a session saw. A slot that cannot be filled, limits that a conclusion
  does not have, an id, and a quotation mark or a mark of the code's own outside a slot are refused. Stored words are brought in
  by slot and never retold, and a conclusion named by its title is "that conclusion" afterwards. No code can tell a retold
  reason from a sentence of the writer's own: the check judges it like any other.
- **The evidence** is one to four exhibits. A pie shows both sides of one conclusion, with a row on each and four in all, or all
  three results of the predictions, and then says how many of them were put into words by a session that had seen the answer. A
  conclusion with moments on one side only is told in words. Cases show one to three predictions, each with its outcome; a
  prediction whose outcome waits is counted and never shown.
- **What code refuses before anything is judged:** a conclusion that is missing or that an open draft would change, no row from
  the last 30 days, more than 40,000 characters of rows, and a finding on exactly the conclusions of one that was settled or put
  away, unless at least one row is new since. A set that nothing uses is refused when the text is put together.
- **A run**, in order:
  1. *Look.* Findings whose evidence is gone are to be ended, and settled ones leave the page. One with rows added or altered
     (*What ends a finding*, below) is due for a check, unless the person is talking about it or an open draft holds a
     conclusion it rests on. It is looked up anew, about what its conclusions have become.
  2. *Write* (`models.user_distiller`, 360,000 characters). Only when the model changed since the last writing run and a place
     is free, or held by an unprotected finding at least 14 days old, and at most twice in seven days
     (`user_model.findings_runs_per_week`), nights and runs by hand together, but for the one more that an empty page gets
     (*What it costs*, below). The session gets every conclusion and principle that no open draft would change, with its moments by id, the moments, the decisions with their
     results, the predictions with what came of them, the waiting questions and one line for each earlier finding, and no
     totals. Past the limit the oldest moments are left out and it is told how many. It is told how many places are free, those
     that can be made counted in, and may offer two more than that, the one most worth telling first. When more pass than there
     are places, the first ones take them.
  3. *Judge* (`models.user_reader`, 80,000). Each reading, against every moment of its set: yes, no or cannot tell; and each
     event it names, whether that moment shows that it happened. The session gets no headline, count, purpose or conclusion.
     Code first refuses a reading that would give any of these away. The exceptions are printed under the reading. One true of
     fewer than two moments is not printed, and nothing may count it. An event that did not happen stays barred from the text,
     also after the repair.
  4. *Check* (`models.user_reader`, 160,000, and 40,000 for one finding). Every printed sentence has a number, and what code
     filled in is marked. The session gets both sides of every conclusion, all results of its decisions with whose word each is,
     the ranking, which rows were picked, and the closed findings that share a conclusion. It says of each sentence whether it
     holds, says more than the rows do, or is wrong, and lists every fact that stands outside a slot; and of the whole, whether
     it speaks to the person, repeats a closed finding and is worth reading. Code checks the lengths (180 characters for the
     headline, 320 for the consequence, 900 for the lead, 320 for `settle`, 200 for a reading), the wording (`voice.faults`) and
     secrets. The 40,000 are measured on all that is sent about the finding. What does not fit into one call goes into the next
     check of the same run; a finding that no call could hold, here, for the judge or for the repair, is refused.
  5. *Repair* (`models.user_distiller`, 160,000), then check again, also in a run that writes nothing *(S-302)*. It
     may drop a reading and may not add or change one. An optional sentence that fails is cut. What the check says of a fault is
     cut to 600 characters before it goes in. A finding is repaired again for as long as the last
     check faulted fewer sentences than the one before it, and until the calls are used up (S-290; before, three times at most).
     That count decides wherever a check read the mended text, also when code finds a slip in it beside: one that is too long,
     say, is still checked. A text that cannot be put together, or that holds something no author may write, gets no check, so
     nothing is counted: such a round has helped unless its slip is of a kind that an earlier text of the finding had in the same
     part. The kind says which field broke and which lookup failed, and holds nothing of the text: the same slot broken under another
     name is the same slip, and a broken quote after a broken count is another. The answers about the whole are reasons to mend, and are not counted.
     When that is over and its headline, consequence or lead still fails, it is refused or, when it stood, withdrawn. One that
     repeats a closed finding or is not worth reading ends at once. A repair that code refuses, that is no use or that is never
     reached says nothing against one that stands, but the first check of the run does, which read it as it stands: if that
     faulted anything in it, also a part that can be cut, and the run ends without a version that passed every check and was
     stored, the finding ends in that run, whether or not it also writes. That holds for a mended text that step 6 refuses too.
  6. *Store*, through one function that asks everything again under the ledger lock: code and the check found nothing wrong with
     exactly these sentences, whatever was stopped or refused before; the ledger as it is then gives, to the letter, the ground
     and the sentences of the last check; the id is not in the ledger yet; and the person has not put the finding away or
     opened a conversation about it meanwhile. Last, the row as it would be read back goes through the reader's own check of a
     sound finding. One that the page would pass over is refused: nothing makes way for it, and one that stands stays.
- **When a verdict stands.** The *ground* of a finding is everything that was authored for it except its sentences (each set
  with its rule, each ranking, reading and exhibit, and the question, exactly as given), all members of every set, also those
  the check is shown only as a count, and all that the check is shown about it except its sentences: the rows with the exact
  stored words, votes, events, what came of the predictions, and the closed findings. In a later check a sentence is `HELD`
  only if the ground is the same in every byte and the sentence is, one to one and in order, one that held before, with the
  same words filled in. One comparison of all the sentences before with all those now decides what is `HELD` and what is
  listed as no longer there, so nothing is both. A sentence that is added, said again, moved, or that also failed elsewhere in
  the text gets a verdict of its own. If a repair changes anything but sentences, every sentence does. Which slots the text
  uses is no part of the ground, so taking a sentence out leaves the others held. No verdict on a `HELD` sentence is asked for
  or taken. The check can only list it, once, under `undone`, with its reason, when a change elsewhere in the text has made it
  untrue. An answer without that list, or with any other number in it, is no answer. A mark of the code's own or a line break
  inside stored words is shown to the check as JSON escapes it (`\u27e6`, `\n`).
- **No verdict comes into the ledger on other rows than it was given on**, good or bad. Under the ledger lock the ground is
  worked out again. Where it is not what the check saw, a finding is not stored, and one that stands is not ended for what the
  check or the repair said of it: it is left for another check. What a repair is shown of an offer is all of the offer as it
  is after any cut. When it drops one, the ground of what it was shown has to be the same still, and so has the ground of the
  check whose faults it was given, which may have seen the part that was cut. An ending because its evidence is gone does not
  depend on a verdict. It asks only whether the evidence is still gone, and one because code cannot put the altered finding
  together, whether the model is still the one it was looked up in. And what each conclusion that a standing finding rests on has
  become is looked up again: when that is not what the calls were given, as when a fold was undone meanwhile, no verdict of the
  run counts for it.
- **A finding is finished in the run that takes it up**, kept or refused. No verdict on its text, no repair and no count of
  repairs is carried to another run. When the ceiling on calls is reached first, it is refused with that reason. One that
  stands, and that no check has faulted, then stays as it is, does not make way in that run either, and the run does not count as having read the model, so
  that the writer may offer the matter again. What was carried over before gave the repairs a new start after a crash, lost
  those of standing findings, and let one offer that could never fit hold up all writing.
- **Answers.** Each session has to answer for everything it was asked, once and in full; code fills in no verdict. An unusable
  answer, or a call that failed, leaves a new offer waiting in `findings-pending.json`, as one does that the judge or the
  first check had no room for. It keeps its id from the moment it is written, and waits as it was offered, with nothing beside
  it but the events its moments did not show. The next run that stores goes on with these before anything new is written. An
  offer is tried again on at most three later nights (`user_model.findings_tries`), whatever it was that kept it from being finished, a run that died
  included. It is tried once a night: in another run of the same night nothing is sent for it, it stays as it is, and nothing
  new is written while it waits. After the last of these nights it is let go; the run row says so under `let_go`, and that run
  does not count as having read the model. A run with fewer than two calls left does not try it. A finding that stands is
  ended by the check only on a whole answer with its reason: an answer that cannot be used never counts against it, however
  often, and an unusable answer about one finding touches no other. A login, a quota, an earlier step, a lack of room, a
  failed repair and the ceilings count against none that stands by themselves. But one with altered rows may say what is not so
  any more, and does not wait for ever: when its check has come to nothing on one night and on `user_model.findings_tries`
  later ones, it ends. A night here is what it is for offers that wait: the 20 hours from its first use, whatever the date, so
  another run within them is the same night and one after them is the next. It is put down in `findings-rechecks.json` before
  the first call about the finding goes out, a repair included, so a
  run that dies has used it, and it counts once however many runs it has. A run gives back the night it put down itself, never one an earlier run used:
  - when it ended before there was any answer about the text of the finding, or one that could not be used, because the model
    was unavailable or no call was left;
  - when what it found is not taken: the person opened a conversation or did something with the finding during the check, or
    what the verdict was given on had changed by the time it would be stored.

  One that is too large for any call has used its night, though nothing was sent about it: another night would find it no
  smaller. Checks of a finding that only has more rows are not counted, however large it is,
  and neither is a run row from before there was this record. When a run died on the last of its nights, the finding ends on the next
  one without a call. A finding that stands off a full page holds no place and is
  checked once it has one.
- **Known limits of the count and the check.** A `findings-rechecks.json` that cannot be written when a night is given back, or
  cannot be read, is a failure of the disk under the cache and is not made good: a night may then count that was not used, or
  the count begin anew. When a mended text is faulted too and that second verdict is overtaken, the first one is not looked
  at again: the finding waits a night more and is checked anew.
- **What it costs** *(numbers as of S-290)*. The nights may make at most twenty calls in 20 hours
  (`user_model.findings_calls_per_night`), and runs by hand, dry runs included, at most twenty of their own
  (`user_model.findings_calls_by_hand`). A run never sends more than were left when it began, however long it takes. One that
  writes needs three as a rule: write, judge, check, and does not begin with fewer left. A round of mending takes two more,
  repair and check, or one where code refuses the mended text, so twenty leave room for eight whole rounds. A finding is finished within one run, and one that the
  ceiling cuts short is refused. Writing happens at most twice in seven days, and once more for an empty page
  *(S-304)*: when those runs are used up and no finding stands, on the page or waiting for a place, and none is
  unfinished, a night may write all the same, at most once in any seven days. A run by hand may not, and with the setting at 0
  nothing is written. Everything else is as for any writing run. It is booked under `extra` and never counts as one of the
  week's; booked before its call, it is used whatever becomes of the run or of what it wrote. Each run leaves one row
  about this limit in `limit_checks`, on what applied to it. Where the extra run is what is due, the limit is one more than the
  runs the week has had, with `value_from` `fixed`. With two runs used, that is 3. The night that takes it has 2 before and 3 after,
  `filled` and not `reached`; one refused because it was taken less than seven days before has 3 and 3, `filled` and `reached`,
  with one run left undone; one that is due it and has fewer than three calls free has 2 and 2, neither, and the extra run stays free for
  the next night. In every other case the limit is the setting's own, and the count is the week's runs alone. A night that goes on with offers that waited
  writes nothing new and has the same ceiling. So with one run a night, the offers of one writing run take at most
  4 × 20 = 80 calls before they are kept, refused or let go, and a week of nights at most 140. That week needs findings that
  get a little better in every round, and a last check that fails every night; a night whose findings need no mending takes three, or a few more
  when the texts do not fit into one check, and fewer when no offer has a reading to judge.
  The ceilings are what holds whoever starts how many runs: in any seven days at most 180 calls for the nights and as
  many by hand. A run that only rechecks findings that stand usually makes one call for the text of all of them, one before it
  when a reading has moments to judge, and two for a round of mending. It makes more when the texts do not fit into one check, and
  a round is one call when something is only cut or when code refuses the mended text. The same ceiling holds. One with
  nothing changed makes none. `--check-only` takes as many as the findings in its file need, up to the
  ceiling by hand; what it did not get to has no verdict. All four numbers are the person's, tier A. Each call is booked before it is sent, and a writing run before its first call, so a run cut short has spent
  them. Only a call known not to have started is given back. No call is made while the ledger lock is held. All run on the
  plan login.
- **How long one stays.** The first of these that holds says what a finding is:
  - *put away* by the person, until they take that back;
  - *settled*, when a draft applied in its conversation replaced or dropped a conclusion it rests on, or answered its question.
    It stays on the page, marked, until the next run that leaves a row, and then stands among the earlier ones. Undo makes it
    stand again. This comes before missing evidence, because applying the draft is what ended the conclusion;
  - *protected*, while its conversation has an open draft or for 14 days after the person's last message there. It stays as it
    was, and a sentence says what changed;
  - *withdrawn*, at once when something it rests on is gone (*What ends a finding*, next), or after a check;
  - *made way*, when the page was full, a new finding had passed and this one was at least 14 days old and unprotected, the
    oldest first;
  - *standing* otherwise. Rows that were added or altered leave it as it is until the next check, with a sentence that says
    what changed. Its facts and text then change together, as a new version, or it goes.

  A finding that comes back while four others hold the places does not push one out: it keeps its address, stands among the
  earlier ones and says that the page is full.
- **What ends a finding, and what has it checked again** *(S-302)*. A finding ends when what it says no longer holds,
  and not because a fact under it was touched. `findings.sort_changes` sorts what happened since:
  - *gone*, no longer where the finding showed or counted it. That ends it at once: a conclusion dropped with nothing in its
    place; a moment that came off its side; a decision or prediction that left a set, as one does that got its result while the
    set is of those whose result is not known; the outcome of a case it shows, taken back.
  - *altered*, still there and saying something else. It is checked again: a decision still in its set with a new result or
    another judge; a prediction still in its set with a new outcome or told in other words; a moment in other words, which is judged
    again with the events it was named for, while what was said of the others stays; a conclusion in other words, its phrases
    included; and a conclusion that ended in favour of another. The finding follows that one to where it is today (`user_model.became`): its
    title, reason, limits and moments come from there, and it rests on that one from then on. The moments it showed or counted
    have to be there on the same side, or they are gone.
  - *added*: more rows, a decision it does not use with a new result or another judge, a rival that overtook it in a ranking, and a quoted reason or
    limits that changed in capitals or the full stop only. It is checked again.

  A decision keeps the conclusion it really went by. So a finding that counts or ranks the decisions made from a conclusion
  ends when that one is folded, also when it counted none, and when the same decisions went by the new one too. One with altered rows that code cannot put together any more, because its last row is more
  than 30 days old, say, ends in the run that finds it out. Lost rows come before altered ones, and those before added ones.
- **Cache files**, beside the job's others: `findings-calls.json` (what was booked, the calls by kind of run and the week's
  writing runs under `writes`, the one for an empty page under `extra`, all in one record so that a run that dies while booking has booked all or nothing; one that
  cannot be read stops the run and never counts as empty), `findings-pending.json`, and `findings-state.json`,
  `{at, kind, reason, problem, held}`: why the last run did not do all that was due, for the page. The week's limit on writing
  is no failure and stands in `held`. A run notes that it has begun and replaces the note when it ends. And
  `findings-rechecks.json`, `{id: {version, nights}}`: the nights on which a finding with altered rows was put to the model.
- **By hand.** `user-model findings [--dry-run] [--check-only FILE] [--json]` makes real model calls. It takes the lock the
  reading of conversations takes, and refuses (64) while that is held.
  - `--dry-run` stores nothing in the ledger but what its calls used, in the usage database (§3a.21), writes whether or not that is due, uses up no writing run, and leaves every offer
    with its verdicts, faults and rows in `findings-dry-<time>-<run id>.json` in the cache. `--check-only FILE` does the same with
    findings from a file (a list, or `{"findings": [...]}`), which it judges and checks and does not repair. The file is read
    once, and one without such a list is refused before any call. When a verdict that was due is missing, `problem` says that
    the check is not complete. In the report each finding has its `result` and `no_verdict`, which tells one that nobody
    judged in full from one that was judged and refused.
  - `--json` prints `status` (`ok`, `failed`, `disabled`), `message`, `reason`, `problem`, `run`, `dry`, `wrote`, `offered`,
    `kept`, `refused`, `no_verdict` (how many findings lack a verdict that was due: a new one that waits, or one that stands and could not be rechecked), `checked`, `calls`, `chars`
    and `report`, the path of a dry run's report or null. The exit code is 1 when something that was due could not be done, a
    missing verdict included. With `user_model.enabled` off a run that would store something does nothing and
    says so; `--dry-run` and `--check-only` still work.
- **The person's acts.** `user-model put-away find-... [--json]` takes a finding off the page and `user-model put-away find-...
  --back` brings it back. Both refuse an agent's shell before they look for the ledger, call no model and take effect at once.
  The answer is `{id, on_page, message}`; `on_page` is false after `--back` when the page is full, and while learning is
  switched off, when the page shows no finding: `message` then says that it is shown again once learning is on. **Read:** `user-findings` (§3a.10b).

### 3a.21 The usage database *(S-291)*

`<ledger>/.usage/usage.sqlite3` holds what self-learn's work with models uses: one row for every run of a job, every
session with a model and every embedding request. It only records. No job asks it whether a call may be made; each key has a separate spending record and embeddings have their own (§§3a.17–18, 3a.22).
Only the act of approving a model with `config set accounts.opened` checks trial evidence here. The tables, their columns and what each means are in
`usage/schema.py`, and SQLite keeps those comments in the file itself.

- **What is there.** `runs` and `calls` (a call belongs to one run and is of one step that its job may have); `call_models`,
  what a call used of each model, side work of Claude Code's included; `plan_windows`, what Claude Code said of the plan's
  own limits, which are the whole account's and never self-learn's share; `limits` and `limit_checks`, where runs stood
  against the limits on model use; `period_totals`, amounts known only as a sum, never added to the calls; `imports`,
  `imported_sessions`, `gaps`, `refused_values`, `taken_up`, `schema_history`; the lists of names the code fills; and the view `call_totals`.
- **Version 2** adds `call_routes` and an index by account and time after a backup to `usage.before-v2.sqlite3`.
  Each request numbers routes through skips, real sends and corrections. The one-turn steps may also belong to
  `trials`. Older `occasions.search` rows include judging, now `occasions.judge`. See §3a.22 for the counts by account
  at `usage status`.
- **What the figures mean.** `payer` names the account asked for a routed call, or comes from the session environment. On the plan, dollars are
  what the same work costs on an API key. `reported_usd` is a call's own cost by Claude Code's account. In a session that goes
  on with an earlier one it is the running total less the total of the turn before. That is worked out by a later save, from the
  rows, and only when the turn before is surely the last one: with rows waiting or lost since, or an end without a total, the
  part stays NULL and the running total is kept.
  `estimated_usd` comes from self-learn's own price list, with the list's date. The list also holds the models before the
  current ones, for estimates only: the API key never pays for one. A model's part of a call that was saved with all its counts and
  without an estimate gets one once the list knows its model, at the day's upkeep and at `usage status`. So does a day's total of
  the kept sessions that no run was found for, read again from the copies, when they still say all it was made of: the same
  sessions and tokens, each with an estimate. An estimate that is there is never changed, and with nothing to give the file is
  only read *(S-292)*. `cost_known` and `tokens_known` say `complete`,
  `partial` or `none`. The view gives no sum that has a part missing; the `known_` column beside it says what is known. A call that timed out has the input its replies
  reported and no cost.
- **Limits.** Every setting that bounds model work (`usage/shape.LIMITS`; a test holds the list against the settings page) leaves
  a row where a run compares it with a count: the setting, its value then and where that came from, the count before and after,
  and the time the count belongs to, where it is one longer than the run. `filled` says the count stood at the limit, `reached` that
  the limit stopped, shortened or put off something, `left_undone` how much, and `left_as` whether that `waits`, was `dropped` or
  was `shortened`. So a night that ends at 20 of 20 with nothing left is told from one that was cut off. Asking again about the
  same thing in a run changes its row: the highest count stays, and that it was reached. `step` tells apart the kinds of work that share a
  setting, `item_id` the lessons, findings or stretches that each have tries of their own (an id, or a hash of one), and
  `call_id` the session that a limit on steps or price was for. `runs.attempt_cap` and the like are noted at each try, not on the
  nights that pass over what was given up. A check costs the job nothing: its row goes with the run's next save.
- **Runs that did not start.** A job that finds itself held or another one going on has its row, `held` or `busy`. When new
  work for the steward waits and only `steward.cooldown_secs` keeps the open nightly slot from being taken, the service leaves
  one `held` run for the slot. A question, summary or reply that the web pages turn down over `ask.at_once` leaves one too.
  `runs.work_date` is the night a run was meant for: for the steward, the date of the slot its due check goes by.
- **When.** A call's row is saved before anything is sent and once more when it is over, however it ends; so a call that
  was killed is a row without an end. A session refused for its bill, or for a backend that is not there, is a row
  that was `not-started`, with who would have paid. A run and its calls are of one ledger. A run is saved at its start and its end, also one that found nothing to do. A dry
  run or preview that calls a model is recorded like any other, so it does write here.
- **Never in the way.** On a call's path a save is one short attempt that waits for nobody, makes no file and starts no
  process. Where that does not work, whatever the database says, the row goes to a file in `.usage/waiting/`; so does a call whose
  run still waits itself. The end of any run adds what waits, in two seconds at most, and so do `usage status`, the daily copy and the
  import. No save raises, and a recorder that breaks leaves the call, its retries and its closing alone. While
  the process holds the ledger's lock, rows are kept until it is released. A waiting file is held to the same rules as any row. One
  that can never be added is kept as `.unusable`, one whose call or run is missing waits up to seven days, and neither stops the
  others. What cannot even wait is counted, and the count becomes a row of `gaps`. Nothing is written or read through a
  link. No save asks whether the file is damaged: its rows wait. `doctor usage` says so, and the daily maintenance keeps a file that
  fails SQLite's own check as `usage.damaged-<time>.sqlite3` and begins a new one; a file that vanished is noted, by the marker `began` beside
  it. A file of a newer version is left alone, and the rows wait.
- **Never any words.** Each column takes only a number, a time, an id in the shape its maker gives it, a model's name or a
  word from a list; a model's name is an alias or has the exact form of a provider's id. Anything else is left out and counted under the column's name in `refused_values`. No prompt, answer,
  lesson, path, address or key gets in.
- **Backups and restoring.** The folder ignores itself in git and lies in the ledger, where backups reach and a cache wipe
  does not. The live file may be copied in the middle of a save. The daily maintenance job (13 §5) therefore writes
  `usage.snapshot.sqlite3`, whole and checked, in twenty seconds at most; else the copy from before stays. When the live file
  holds less than that copy, or a loss was noted since, the copy from before is kept as `usage.snapshot.before-<time>.sqlite3`. **A restore puts that copy in place of `usage.sqlite3`**, with the service
  stopped and any `usage.sqlite3-journal` removed.
- **A new version** of the tables is a new entry at the end of `schema.VERSIONS`. The file is copied to
  `usage.before-v<N>.sqlite3` first, and each version is applied whole or not at all.

**Known limits, not built for.** A hard link, or a linked journal, that points into another ledger; a `waiting` folder that can be
read but not written, or not listed; a deadline that runs out between setting a bad waiting file aside and noting the gap; two
copies `usage.snapshot.before-<time>` of one second; the lock file Windows keeps beside each lock. Such trouble shows as waiting files
that do not grow fewer, or as a row of `gaps`; `doctor usage` reports both.

**Commands.** `usage status [--json]` and `doctor usage` say what is there: rows by job, since when, the daily copy, and what is
missing. The first adds what waits before it counts, the second only reads. What is missing is: lost rows, waiting rows with their
number and the age of the oldest, values left out, calls of no known step or payer, and jobs the background service ran in the last week
that left no row. `usage import [--dry-run] [--json]` brings in, once, what the older journals say of the time before the
database began. Do it after the services run the new code, with the background service idle. Such rows carry `import_id`.
A dry run is done to a copy elsewhere, waiting rows included, so that it counts what the import would, and changes nothing on disk.
The run a call belongs to is found by the run's id, among several nights with one id by time, or by time alone; a cost no
known run holds, or that could be of two, also by time alone, goes to `period_totals`. A row of an unexpected shape, with a status this code does not
know, that cannot be converted for whatever reason or that the tables refuse is left out and counted by its source. A token count that no column can
hold is not known: the call is neither priced nor called complete. What ended in the second in which recording began is left out where the journal
keeps whole seconds. A month of embeddings in which a request brought no count, or is still booked, or that the occasions job is adding to while the import
runs, is left out and named, with the reason; requests of earlier time that never brought a count are in the month's tally at their upper bound, which the
tally does not tell apart.
A mined session's own time is not known, so its row has its run's times. `usage import --session-copies` is a step of its own, after the journals: the
token counts of steward, worker and overseer sessions that no journal gives a cost for, from the kept copies of their transcripts.
None of the four calls a model.

### 3a.22 Accounts and routing *(S-297)*

**Parts 1–3 built.** Trials and approvals are local to this host. No paid fallback for the agent jobs is enabled.

Self-learn ships with four accounts in the order and three more available by explicit setup (S-319 below). The one-turn jobs, which are given a text and return one, use
them in a set order. The steward, the overseer and the miner stay on the login, and are held when it is out of usage, as
today. What is new for them is a check that nothing but the login pays. Nothing here starts an agent session that costs
money. Three rules stand above the rest:

1. **A key pays only for a booked call.** The booking is made before the call, inside that account's own monthly limit.
2. **An account that is not in `accounts.order` is never used for a one-turn call**, by a job, a trial or a run by hand.
   The agent jobs stay on the login and embeddings keep their own limit, whatever the order says.
3. **Doubt closes a paid route.** An unreadable setting, record or usage report never opens one or gives money back.

Self-learn calls `self_learn.accounts.route.answer`. Its one-answer loop, prices, booking rules, HTTPS clients and
stream decoders live in the sibling package `model_routing`. The library imports no self-learn code. The table names
self-learn's entry points, including the ones that now delegate to the library. The ledger lock must be free at dispatch.

| Module | Holds |
|---|---|
| `errors.py` | `CallFailed`, which `portrait/call.py` re-exports |
| `payer.py` | who a Claude session would bill |
| `keys.py` | reading, holding and handing on the keys; taking a key out of a text (standard library only) |
| `prices.py` | models by tier, the dated price tables, `worst` and `estimate` |
| `money.py` | the month's record of each account, bookings, `child_env` (all from `occasions/billing.py`, which goes) |
| `rests.py` | which account or model is left alone, until when and why |
| `claude.py` | one tool-free answer through Claude Code, on the login or the key |
| `https.py`, `openai.py`, `gemini.py` | one tool-free answer over HTTPS |
| `route.py` | the settings snapshot, trial and ledger checks, `answer` and its refusal receipt |
| `bridge.py` | application services, including approvals, credentials, monthly files, native sessions and usage recording |
| `additions.py` | what a step tells the models of one account on top of its instructions *(S-301)* |
| `exchanges.py`, `trials.py` | private examples, expiry and the trial command |
| `approvals.py` | the check against a trial and the local approval |
| `display.py` | monthly figures, settings and `doctor accounts` |

#### Accounts

| Account | How it answers | Its key |
|---|---|---|
| `plan` | Claude Code on the login | none |
| `anthropic-key` | Claude Code with the key in the child's environment | `SELF_LEARN_ANTHROPIC_API_KEY` |
| `openai` | HTTPS, `https://api.openai.com/v1/responses` | `SELF_LEARN_OPENAI_API_KEY` |
| `gemini` | HTTPS, `https://generativelanguage.googleapis.com/v1beta/interactions` | `SELF_LEARN_GEMINI_API_KEY` |

**Keys** come from the environment of the process that makes the call and from nowhere else. At the start of every
process `keys.hold` takes them out of the environment and keeps them in memory: the three above, `GEMINI_API_KEY`, which
stays good for embeddings only, and always an exported `ANTHROPIC_API_KEY`. Nothing the process starts
inherits any of the five, not git, the SDK's version check or a hook. They are handed on in four places:

- the host gives all five to its own restart;
- a detached `mine run` (`miner._spawn_run`) gets the key for embeddings, the one `index/gemini.py` would choose, under
  the name `GEMINI_API_KEY`. It is the only child that embeds, and under that name the key can answer nothing. Of what
  the web UI starts only `mine kick` can end in one, so only that command gets it, in the same way. `ask`, `summarise`,
  `user-model …`, `attention …`, `worker kick`, the reads and every other verb get neither name. A mining run that one
  of them happens to start searches by words alone;
- the child of a booked call on `anthropic-key` gets our key as `ANTHROPIC_API_KEY`;
- an agent job gets the exported `ANTHROPIC_API_KEY` back only while `accounts.other_sign_in` is on (below).

Inside a process only `index/gemini.py` and the Gemini client may ask for a Gemini key. The embedding client also gets
the two rules of the new clients: it follows no redirect, since `urllib` would send the key along, and an error is its
HTTP status and nothing the provider wrote.

**What is said of a key** is "present" or "not set", with the variable's name; the host's heartbeat says which it has.
An error from OpenAI or Google becomes its status and its `error.code`, and the code only when it is on the client's own
list, else `unrecognised`. When OpenAI sends a null or absent code, `error.type` of `invalid_request_error` still
means `bad-request`.

**Diagnostics of a paid Claude session** can repeat the key. `_map_result_message` and every other place in
`invocation_sdk/backend.py` that logs or returns a failure first classify the raw words in memory, then pass them
through `keys.clean`, and only then log them, raise them, put them in an outcome or journal them. `keys.clean` takes out
a whole held key of any length. It also takes out every run of five or more characters wholly inside the secret part.
The public beginnings are `sk-ant-api03-`, `sk-proj-`, `sk-svcacct-`, `sk-admin-` and `AIzaSy`. For any other beginning
the whole key is secret. Text a model wrote goes through the same check on every account before a callback, a journal
or a file gets it. In a stream the last four characters and any longer possible beginning of a whole key wait for
the next piece. The last piece is cleaned at the end.

**A held key in the text itself**, whole and of any length, ends the call before a brief file is written or anything is
booked or sent, to Claude too (`held-key`, a fault of the text). That is an exact match and no guess, unlike the secret
scan below. The reader counts a try for that text. The steward and overseer have no reason to wait for a new login.

**Who a Claude session would bill** is decided on the child's final environment: this process's, the caller's
`extra_env` and what the seam lays over both. Two checks (`payer.py`):

1. **By name**, before a booking and again as the child starts. `ask.payer` learns the provider names and the sign-ins,
   so Ask and the chat refuse them too; the second row is for the one-turn calls alone.
2. **By asking Claude Code**, because an active federation profile and an API key saved by its `/login` pay before the
   login and show in no variable. `claude auth status --json`, run in that same environment, makes no model call. No
   credential file is read by self-learn.

| `claude auth status` says | A session on the login | A call on the key |
|---|---|---|
| `authMethod` `claude.ai`, or `oauth_token` while `CLAUDE_CODE_OAUTH_TOKEN` is set; with `apiProvider` `firstParty` and no `apiKeySource` | runs | closed |
| **definitely another payer**: any `apiKeySource` (a key saved by `/login` shows only there, as `/login managed key`); `authMethod` `api_key`, `api_key_helper` or `third_party`; `oauth_token` while `CLAUDE_CODE_OAUTH_TOKEN` is not set | the plan is closed (`would-bill`), sessions nobody booked are held | runs only for `api_key`, `firstParty` and `ANTHROPIC_API_KEY` together, else closed |
| `authMethod` `none` | runs into the missing login, as today | closed |
| **not confirmed**: an error, no answer within 20 seconds, no `authMethod` or `apiProvider`, or a value of theirs not named here | **runs as today**, with a notice | closed (`payer-unknown`) |

Claude Code updates itself, and a renamed field must not stop every nightly job. So for the login only a definite answer
closes anything. While it is not confirmed there is **one** notice, taken back when an answer is clear again, and a WARN
in `doctor accounts`: that self-learn could not confirm who pays, with what it got. That is the error's kind or the
values of those three fields, cleaned and cut to 40 characters each, never the rest of the answer, which holds the
person's address. An unconfirmed key also raises this notice and warning. A clear answer for the login cannot clear
a warning about the key. A warning drops any check that is a day old. Chat runs this check off the web server's event loop.

**When it is asked.** The host asks at startup. A session asks again after four hours for a clear answer or five minutes
for an error or unclear answer. `doctor accounts` asks at once. The answer is saved in `<cache>/accounts/payer.cache`, one for each set of the
names below that are switched on (the names, no values), so that short commands use it too. The check by name still runs
for every session.

| In the environment | Closes |
|---|---|
| `CLAUDE_CODE_USE_BEDROCK`, `…_VERTEX`, `…_FOUNDRY`, `…_MANTLE`, `…_ANTHROPIC_AWS`, `…_ANTHROPIC_GOOGLE_CLOUD`, and any other `CLAUDE_CODE_USE_…` that is switched on, except `CLAUDE_CODE_USE_POWERSHELL_TOOL`, which names no provider | both Claude accounts |
| `ANTHROPIC_BASE_URL` or any `ANTHROPIC_…_BASE_URL`; `CLAUDE_CODE_EXTRA_BODY`; a sign-in line in `ANTHROPIC_CUSTOM_HEADERS` | both |
| `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` | the plan; on the key the first is ours and the second is emptied, as today |
| `ANTHROPIC_PROFILE`, or `ANTHROPIC_FEDERATION_RULE_ID` together with `ANTHROPIC_ORGANIZATION_ID` | the plan; on the key they stay as they are, since the key comes before them |

(`code.claude.com/docs/en/env-vars.md`, `…/authentication.md` and `…/cli-reference.md`, read 2026-12-26. The answers of
`auth status` were measured that day with Claude Code 2.1.358, made-up credentials and no network, all but the case of
`CLAUDE_CODE_OAUTH_TOKEN`.) A sign-in name is never blanked where that is not needed: Anthropic's page on federation
says that an empty one can still hold its place in the order.

**The agent jobs and every other session nobody booked** (the miner, the worker, the analyst, the steward, the overseer
and what they start) pass the same two checks as they start, in part 1. They run on the login, and are held as for a
missing login, with the reason, when a name in the table or a definite answer says that something else would pay. A
billable key or token in their final environment, `extra_env` included, is emptied first. Two explicit choices of a
person stay outside this:

- `provider.name: bedrock` in self-learn's own settings. The agent jobs run on Bedrock as today; `apiProvider` `bedrock`
  confirms it. A definite other provider holds those jobs. An unclear answer lets them run with the same notice and
  warning as for the login. One-turn calls refuse Bedrock as today. A `CLAUDE_CODE_USE_BEDROCK` that is only
  exported is no such choice.
- `accounts.other_sign_in`, off as shipped, for a person who has no plan and signs in to Claude Code with a key, a
  Console account or a cloud. On, these sessions run on whatever that is, nothing is emptied, and self-learn sets no
  limit. The settings page counts the exported key held by the service when it says who pays. This switch opens
  nothing for one-turn calls.

#### The one call

```python
route.answer(home, Ask) -> Answer

Ask:    step                  # a name from usage.STEPS
        instructions, prompt
        model                 # the value of the job's own models.* setting
        timeout               # seconds, for each try
        name, group           # keep parallel sessions and their transcripts apart, as today
        tag                   # usage.Tag; its request id is shared with the job's corrections
        wants_json            # one JSON object: every step but talk.question, talk.reply, titles.lesson, summaries.write
        by_hand               # a person started it
        before_send           # called before each real send; what it raises goes to the caller unchanged
        on_event              # gets the answer as it is written
Answer: text, account, model, usage, estimated_usd, cost_usd, duration_secs, tag, sent, sends, used
```

`usage` has the five counts under Anthropic's names, whoever answered. `model` is the one that answered, and the saved
summary and the journals name that one. A failure is a `CallFailed`. On both, `sent` stays a boolean, true if anything
was sent, `sends` is the number, and `usage` and the costs are the sums over all tries.

**What stays as it is.** The four callers keep their signatures, prompts, journals, checks and working seams: the
private brief files, the sidecar key that isolates a session and its orphan sweep, the refusal to run while the ledger
lock is held, `ask._backend`, no tools. No pinned test fixture and no lock walker is edited. `SessionSpec` gets
`no_tools: bool = False` in place of the check for `transcript_group == "occasions"`, and every one-turn session sets
it.

**One owner for retries: this call.** Claude Code's own are off in every one-turn session, on the login too, and
`ask_all` no longer repeats a call. A job's second asking about an answer it could not use is a new call with the same
request id.

**The callers' limits count real sends.** `before_send` runs before each try, the first, a repeated one and the next
alike. It may return a function that takes the count back, which is called when that try turns out not to have been
sent. What it raises goes to the caller unchanged, with `sent`, `sends`, `usage` and the costs of the tries before it
set on it, so that a stop at the last allowance loses nothing already paid. One Claude session is one try, however many
requests Claude Code makes in it.

| Caller | Change |
|---|---|
| `portrait/findings_write.py` | books one unit in `before_send`, which raises its `no_calls` when none is left |
| `portrait/links.py`, `misses.py`, `fit.py` | count in `before_send` in place of before the call |
| `occasions/answers.py` | `Tally` adds `sends` to `calls`, and to `failed_calls` all of them but a usable answer: failure then success is two calls, one failed, one usable. `ask_all` takes the run's allowance, an explicit `calls` included, shares it between its threads, and tallies what a stop carries before it ends the run |
| `lesson_title_job.py` | counts calls in `before_send`; the **pass** is given back when the call was held for the environment, and "Subscription required." becomes any such failure |
| `summarise.py` | exit 4 means that no account may take the call |

The two steps of the weekly search each have their own allowance of `occasions.search_calls` (or the explicit
`calls`). Each send counts, including a retry or a move to another account. Wording the searches
(`occasions.search`) cannot use up the calls for judging groups (`occasions.judge`). A run sends at most twice
the setting. After failures fewer groups may be judged, and the lessons left out come first next week.

**Text for OpenAI and Google.** The callers redact as today. Two texts reach a model unredacted, both typed on the You
page, so `answer` runs the secret scan over instructions and prompt first. A hit closes those two routes for this call.
The text itself is not changed: the answer may have to name an id that the scan mistook.

#### Models and prices

A job names its model through `models.*`, as today, and both Claude accounts run exactly that. For the others its family
gives the **tier**: haiku is `small`, sonnet `standard`, opus and fable `strong`. A model of no known family runs on
Claude only.

| Tier | OpenAI | Gemini |
|---|---|---|
| small | `gpt-6-luna` | `gemini-3.5-flash-lite` |
| standard | `gpt-6.2-sol` | `gemini-helium` |
| strong | `gpt-6.3-astra` | `gemini-4-carbon` |

The table says what to **try**. What **runs** is written in the route a trial opened, so a change of the table moves no
job. Any priced model may be tried: opus costs half of `gpt-6.3-astra`, so `gpt-6.2-sol` is worth trying for an opus
step.

Dollars for a million tokens, read on **2026-12-26**. A row has the day from which it holds. A model without a row is
refused on every account that costs money. A booking carries the full model name and its rates, and is settled by them.

| Model | Input | Cache write | Cached input | Output |
|---|---|---|---|---|
| `gpt-6-luna` | 0.10 | 0.125 | 0.01 | 0.50 |
| `gpt-6.1-terra` | 1.00 | 1.25 | 0.05 | 5.00 |
| `gpt-6.2-sol` | 2.00 | 2.50 | 0.10 | 10.00 |
| `gpt-6.3-astra` | 8.00 | 10.00 | 0.40 | 40.00 |
| `gemini-3.5-flash-lite` | 0.30 | none | 0.03 | 2.50 |
| `gemini-helium` | 1.50 | none; 1.875 from 2027-01-12 | 0.075 | 7.50 |
| `gemini-4-neon` | 3.00 | none; 3.75 from 2027-01-12 | 0.15 | 15.00 |
| `gemini-4-carbon` | 4.00 | none; 5.00 from 2027-01-12 | 0.20 | 20.00 |

An OpenAI request with more than 272,000 input tokens, cached ones included, costs twice as much for all input and 1.5
times as much for output. The Claude table stays as it is. Sources: `developers.openai.com/api/docs/pricing.md` and each
model's page; `ai.google.dev/gemini-api/docs/pricing.md.txt`, `…/caching.md.txt`;
`platform.claude.com/docs/en/about-claude/pricing.md`.

**Requests.** Both clients stream, so that a long answer does not leave the connection silent. One deadline covers the
name lookup, every address tried, the TLS handshake, sending and every read. A failure before the POST begins gives
the booking back. From the start of the POST the request counts as sent.

| | OpenAI | Gemini |
|---|---|---|
| Header | `Authorization: Bearer` | `x-goog-api-key`; `Api-Revision: 2026-05-20` |
| Text | `input`: a `developer` message with the instructions, a `user` message with the prompt | `system_instruction`, `input` |
| Kept by the provider | `store: false` | `store: false` |
| Price class | `service_tier: "default"` | `service_tier: "standard"` |
| Thinking | `reasoning: {effort: "medium"}` | `generation_config.thinking_level: "medium"` |
| Most output | `max_output_tokens: 60000` | `generation_config.max_output_tokens: 60000` |
| JSON | `text.format: {type: "json_object"}` when `wants_json` and the instructions contain the word "JSON", which OpenAI demands; decided before sending | plain text; the job's own check decides |
| Cache | `prompt_cache_options: {mode: "explicit"}`. Mark the end of each shared prefix on its last `input_text` block with `prompt_cache_breakpoint: {mode: "explicit"}`. No breakpoint for a one-off. | `cache_control: {mode: "off"}` |
| Text of the answer | `response.output_text.delta` | for each step of type `model_output`, by its index: the text in `step.start`, then its `step.delta`s of type `text`; thought steps are left out |
| A refusal | `response.refusal.delta`, or `response.incomplete` with the reason `content_filter` | an `error` with one of Google's blocked codes, such as `safety` or `spii` |
| Cut off | `response.incomplete` with the reason `max_output_tokens` | `interaction.completed` with the status `incomplete` |
| The end | `response.completed`; `response.incomplete`, `response.failed`, `error` | `interaction.completed` with its `status`, which carries no text; `error` |

**Which text OpenAI may cache (S-303).** The reader and the weekly judge mark their developer instructions
when they have several batches, including the addition for OpenAI. The reader also marks the end of a project lesson
list when the entire opening of the user message repeats, including which pieces each list applies to. The opening
stays in that message. The placement exceptions and the pieces follow in a separate unmarked block. No text moves
between roles. The second look has short instructions and each batch starts with a different finding. It sets no mark.

The first call finishes before the rest start. At a later repeated project list the reader waits for the router
to choose the first usable account, including the check that the call fits the month's limit. If that account is
OpenAI, the reader waits for this call to finish, even on failure. Otherwise it starts the next batches as soon
as the account is chosen. No extra request is made. Trials run in order and mark repeated instructions with
the same reply format and repeated reader openings within that group. The reader and trials share the opening
and section headings in `reader_prompt.py`.

A prefix under 1,024 tokens is ineligible. OpenAI decides which prefixes it can reuse. Its default write buys at least
30 minutes of coverage, refreshed by a read. We never request the 12-hour rate. A hit is not guaranteed.
See the [prompt caching guide](https://developers.openai.com/api/docs/guides/prompt-caching) and
[standard pricing](https://developers.openai.com/api/docs/pricing), checked 2026-12-28. The rates above still hold.
An incomplete OpenAI price row closes that route.

- **The answering model.** The final `model` may be the requested name alone or that name followed by a dash and a
  calendar date (`YYYY-MM-DD`) or numeric version (possibly dotted or prefixed with `v`). Use the booked rates.
  Any other name means `unexpected-model` and keeps the booking.
- **Thinking is paid for as output at both.** OpenAI's `output_tokens` contains it. For Gemini, output is
  `total_output_tokens` plus `total_thought_tokens`.
- **Input.** OpenAI's `input_tokens` and Gemini's `total_input_tokens` contain the cached tokens
  (`input_tokens_details.cached_tokens`, `total_cached_tokens`), OpenAI's also the written ones
  (`input_tokens_details.cache_write_tokens`). The client takes them out before it fills the five counts. Google reports
  no count of written tokens, and with the cache off there are none.
- **OpenAI writes.** Charge each input token once, at the ordinary, read or 30-minute write rate. When the reply
  includes a lifetime split, its 30-minute count must equal all writes and its 12-hour count must be zero.
  Otherwise keep the booking. The monthly record uses `cache_write_30m`. In §3a.21 the writes go in
  `call_models.cache_write_other`, outside Claude's five-minute and one-hour columns. For each call,
  `call_totals.input_tokens`, `cache_write`, `cache_read` and `estimated_usd` show what was charged.
- **The counts agree** when `total_tokens` is input plus output, at Gemini plus `total_thought_tokens` and
  `total_tool_use_tokens` too. Google may leave a count out: a missing `total_cached_tokens` is taken as none, which
  costs more and never less, and any other gap shows in the sum.

#### The month's money

One record for each account that costs money, in the form of §3a.18, with its lock. The Anthropic key's stays at
`<cache>/occasions/api-spend.json`, so the running month carries over. The others are
`<cache>/accounts/openai-spend.json` and `gemini-spend.json`. The plan has none.

- **The worst cost of a request** counts one token for each **byte** of text (a character can be several tokens), and to
  it 20,000 tokens for Claude Code's own instructions or 1,000 over HTTPS, all at the model's dearest input rate for
  that length; and 60,000 tokens of output.
- **A Claude session on the key is booked for four requests**, since Claude Code asks up to three more times for an
  answer cut off at 60,000 tokens (17 §1d), each time sending what it has so far: the worst cost with 0, 60,000, 120,000
  and 180,000 tokens more of input, added up. If that does not fit, the route is closed. This makes §3a.18's rule, that
  the most a call may cost is booked, true for this case; it weakens nothing there.
- **Settled** to the larger of the estimate and Claude Code's figure, only for an answer that came with a complete usage
  report whose counts agree with each other.
- **Given back** only when nothing was sent, or when the provider says that it does not bill such a request:
  - `anthropic-key`: the first request was refused with a 4xx, as in §3a.18, and that is proven: the status came as a
    field and not out of the words, and the session brought no reply and no usage before it. Claude Code's
    `<synthetic>` error message with zero counts is a diagnostic. An earlier real reply still counts, and the final
    result must confirm zero usage. ("Failed requests aren't
    charged", `support.claude.com`, article 8977456, 2026-12-26.)
  - `gemini`: HTTP status 4xx or 5xx, as its billing page says.
  - `openai`: nothing that was sent. Its pages on prices, errors and rate limits do not say what a failed request costs.
- **Everything else keeps the whole booking**: a lost reply, a time limit, an error inside a stream that began with a
  200, a refusal after an earlier reply, a partial usage report, and whatever the seam cannot tell. A refusal for want
  of money closes the account in the same locked write, whether or not the booking is given back.
- **From part 1 on** all of this holds for the nightly reader and its second look, which are the calls that use the key
  today.
- **The month** is the calendar month in UTC in which the call was booked. The provider's invoice may turn at another
  hour. A refusal for want of money closes the account for the rest of the month in which it was seen, or until its
  limit is set again. A run by hand has **one** more try for the run and the account, taken under a lock by the first of
  its threads that wants it.
- **What the record guarantees, and what it does not.** It holds the limit for one intact cache folder and one spelling
  of the ledger's path. A deleted cache, a second machine or the same ledger through a link starts at zero. The
  provider's own limit on the key is the backstop, and `doctor accounts` says when each record was first made, so that a
  fresh one is noticed. That time is written once, before the first save, to a file of its own beside the record
  (`api-spend.made` and so on), since an older self-learn takes every key of the record for a month. Where it is missing
  the time is unknown, and the record's own file time is never shown for it. A record that is damaged, missing beside
  its lock's byte or cannot be written closes its account and no other.
- **Embeddings** keep their own record and limit (§3a.17), whatever the order says. The two limits on the Gemini key add
  up.

#### Routing

**The policy** is read anew for every try, and the limit once more under the lock. A setting that is absent has its
default. One that is present but invalid, or a `config.yaml` that cannot be read, closes what it governs, and `doctor
accounts` names it:

| Setting | Valid | Else |
|---|---|---|
| `accounts.order` | known accounts, none twice, at least one | every account that costs money is closed; the plan stays (see Usage credits below) |
| `accounts.opened` | every entry as below | nothing is opened |
| the monthly limits | a finite number, 0 or more | 0 |
| `accounts.gemini_paid_project` | `true` or `false` | off |
| `accounts.other_sign_in` | `true` or `false` | off |
| `occasions.route` | `auto`, `api`, `subscription` | `subscription` |

A route is **skipped** for one of these reasons:

| Reason | When |
|---|---|
| `policy` | closed by an invalid setting |
| `no-key` | its key is not set in this process |
| `not-confirmed` | Gemini, while `accounts.gemini_paid_project` is off |
| `not-opened` | OpenAI or Gemini, and no trial opened this step at this tier |
| `no-price` | the model has no price, on an account that costs money |
| `would-bill`, `payer-unknown` | `would-bill`: a Claude account, and something else would definitely pay; `payer-unknown`: the key, and Claude Code did not confirm it |
| `secret-scan` | see above |
| `kept-to-plan` | `occasions.route` is `subscription`, for the occasions steps, on every account but the plan |
| `limit`, `provider-limit`, `record` | the worst cost does not fit; the provider refused for want of money; the record cannot be used |
| `resting` | the account, or this model on it, is being left alone |
| `launch-refused` | the last payer or booking check refused the Claude launch. Return the booking, rest nothing and try the next account |

**Opening a route.** `accounts.opened` has one entry for each step, tier and account:

    <step>:<tier>=<account>:<model>@<trial>, …

The trial is the id of its run in the usage database (§3a.21). `config set` refuses an entry unless the step is a
one-turn step, the tier is known, the account and model match a priced OpenAI or Gemini destination or one of the S-319 choices below, no
other entry has the same step, tier and account, and that run holds an answer to this step at this tier from this model.
Both a person and an agent must give `--note` with their judgement to open a route. Clearing the list needs no judgement. At least one answer for that exact
combination suffices even if other exchanges failed. The trial and the setting confirmation both give the
numbers answered and failed and the reasons for failures. Claude
needs no entry.

**The approval.** When `config set accounts.opened` has checked an entry against the run, it writes the exact step,
tier, account, model and run to `<cache>/accounts/approved.json`, together with the judgement from `--note`
even when the setting itself is unchanged. A call takes a route only when the setting and an
approval agree in all five. This guards against copying or typing an entry into the setting by hand. It cannot
protect against someone who can also write the owner’s private files. Only the doctor and the issuer check
the trial in the database. No ordinary call asks
the usage database whether it may be made (§3a.21). With the cache gone the routes are closed until they are set again.
An invalid or duplicate entry closes the whole list. Unsetting removes the local approval.

**A paid project at Google.** Gemini is asked, for an answer or a trial, only while `accounts.gemini_paid_project` is
on. The owner switches it on once they have seen that the key's project is a paid one, and off before they change the
key. No child gets the answer key, so one host with one key is the whole case.

The search asks two different questions, so it becomes two steps: `occasions.search` words a search, and the new
`occasions.judge` judges what it found. Each opens by itself. Older rows of `occasions.search` hold both.
Writing questions for the nightly short list (`occasions.questions`) also opens
separately and uses the same `models.occasions` tier.

**An addition for one account** *(S-301)*. A step makes its instructions before the router knows who will
answer. `accounts/additions.py` may hold a text for a step and an account. The router puts it after the
instructions when that account is asked, so what repeats from call to call stays the same, and books it with them.
A trial sends it too, and text that already ends with it does not get it twice. The comparison keeps the step's own
`instructions` and the `addition` that was sent apart. A kept exchange is always Claude's and
never has it. It works for the accounts asked over HTTPS, not for a Claude session. Two are in use, for OpenAI on
`occasions.read` and `occasions.judge`: its models report more than the piece bears out, and the text asks for restraint.
The judge's keeps `cannot-tell` for a piece cut where it would show whether the situation arose, because a `no` there
would end the search for that lesson.

**Trials.** `self-learn accounts trial <step> --on openai:gpt-6.2-sol [--count N | --file F] [--max-usd X] [--note TEXT]`
tries the five newest exchanges of a step by default. Choose 1–30 with `--count`. A file contains one saved JSON
exchange or a list of 1–30, each with `step`, `tier`, `options` (`wants_json` and `timeout`), `instructions`, `prompt`
and `answer`. The whole batch is checked before sending.

- Each keeps its step, tier and options. The request is built from the instructions and the prompt; the answer Claude
  gave is not in it.
- It goes to that model or nowhere: no other account is asked. It passes over `not-opened` and nothing else, so order,
  limit, price, scan and the paid-project switch hold.
- It lands nothing. The answers go beside Claude's into `<cache>/accounts/trials/<run>.json`. In the usage database it
  is a run of the job `trials` with a call of the original step for each exchange. One that failed is recorded as
  failed, with the model that answered if one did.
- Self-learn saves the comparison after each exchange, including each failure. Ctrl-C and SIGTERM close the run
  as interrupted, with the earlier answers still available for judgement. The approval confirmation says the
  run was cut short. A trial never changes settings.
- It makes real calls. An agent needs the standing grant, `--note` and `--max-usd X` within the amount the owner agreed.
  For a person the cap is optional. A call starts, a retry too, when the real cost of the calls so far plus the most
  this one could cost is within X *(S-301)*. The real cost is what the month's record settles the call at. A
  call whose cost is not known (a failure without usable counts, a cut connection) counts at the most it could have
  cost, and one that was not sent or not billed counts nothing. Otherwise the trial stops and says so. One call runs
  at a time, so the real cost stays within X as long as no call costs more than was booked for it. If the provider
  charges more than that, the whole charge counts, the trial stops there, says so and ends as failed, with
  `over_booking` in the comparison. The comparison gives `spent` and `held`, the two parts of the count. The monthly
  limit also applies.

**Kept exchanges.** Claude Code writes no transcript of a session on a key, and the plan's are not in this form. While
`sdk.capture_sessions` is on, `answer` keeps the newest 30 exchanges Claude answered for each one-turn step in
`<cache>/accounts/samples/<step>/`: step, tier, options, instructions, prompt and answer. None is kept that the secret
scan stopped or whose model has no known tier. Samples and trial files are private to the user, cleaned of keys
and removed after 30 days. Only an explicit trial reads the exchanges for a model. The permission checks
for Ask, the steward, premise probes, the worker and its repair, the analyst and UI chat share the private
cache paths in `primitives.names`. These include session copies, the whole accounts folder and the original
Anthropic spending file. The overseer can read only its workspace. The miner has no general file reader.
Before either charter makes any other permission decision, it refuses file paths with leading or trailing
whitespace, a leading `~` or an unexpanded variable (`$NAME`, `${NAME}` or `%NAME%`). The agent must supply
a plain absolute path. This includes the file pattern in Glob and the `glob` filter in Grep. Grep's search
expression is text. The charters leave every other spelling to the existing checks, including the UI ban
on absolute Glob patterns. Claude Code can trim or expand a path after the callback, so the callback
never tries to guess what the tool will open.

The session copy setting explains this retention. "Self-learn keeps a copy of each model session’s transcript with summarised thinking. While this is on, self-learn also keeps the newest 30 exchanges of each kind of short job on this machine for 30 days so you can compare answers in trials."

**What a failure leads to.** What counts first is the provider's own code, then the HTTP status, then the kind of the
fault. A code nobody knows is an unknown failure, whatever its status.

| Failure | Its account | The call |
|---|---|---|
| lost connection, a stream without its closing event, 5xx, overload, 429 for pace, Google's `aborted`, Claude's "Server is temporarily limiting requests" | one more try after the server's delay, else 5 s; if that fails, or there is no time for it, it rests 10 minutes or the delay, whichever is longer | next route |
| no credit, or a spend limit | OpenRouter rests until the stated reset or for 24 hours (S-319). Other keys close for the month. | next route |
| Google's `quota_exceeded` | rests 12 hours | next route |
| the plan is out of usage, for all models or this family | rests, for what was named, until the reset it gives, else 1 hour | next route |
| 401, 403, no login, Google's `failed_precondition` | rests 24 hours, the login 1 hour | next route |
| Claude Code missing or too old | both Claude accounts rest 1 hour | next route |
| the model is not there | that model rests 1 hour | next route |
| from OpenAI or Google: a request they call malformed or too long (`invalid_request`, `parameter_unknown`, `out_of_range`, `invalid_request_error`, `context_length_exceeded`, 413) | nothing | ends (`bad-request`): the fault is in the request, and nobody else is asked |
| from OpenAI or Google: a refusal or block, no text, cut off at the output limit, any other 4xx, an unknown code or event | nothing | the next **Claude** route in the order, and after that only Claude ones, also when that one fails |
| other 4xx refusal of the Anthropic key (`is_refused_call`), excluding malformed, oversized or blocked requests | rests one hour as `refused-key` | next route |
| from Claude: its safeguards, no text, cut off, a malformed or oversized request, any remaining 4xx or unknown failure | nothing | ends |
| out of time | nothing | ends |

- **A block with no Claude route left.** If a Claude account comes later in the order and is only closed or resting now,
  the work waits (`environment=True`): Claude may still answer it. If none comes later, it is a fault of the text
  (`environment=False`) and counts as one.
- **An answer that the job cannot use** is an answer: it is paid for, and the job's own check decides whether it asks
  again.
- **The delay** is `Retry-After-Ms`, then `Retry-After`, waited in full. `x-should-retry: false` means no second try.
- **One clock.** The call has twice its `timeout` from its start, on the monotonic clock. A try may start only in the
  first half, so each can have its full time. Every wait is cut to what is left: for a lock, a pause, the connection.
  The HTTPS clients work out what is left again before **each receive on the socket itself**, headers included, and not
  before each line: a buffered `readline` that gets a byte now and then never reaches its own limit.
- **Once a visible piece of the answer was handed to `on_event`** nothing else is asked: the person would read two
  beginnings. Text in Google's `step.start` is such a piece.
- **A rest** is an entry in `<cache>/accounts/rests.json`: the account, the model where only that is out, the reason and
  the time. It ends by itself or when the account's limit is set again. Host startup clears refused keys and
  the login's `no-login` rest. A successful `attention check-login` also clears the latter. Neither clears a usage
  or spending limit. A run by hand can try each resting Claude account once across its threads, with all the usual
  booking checks. This probe gets no retry. Success clears only the rest it tested, failure leaves it unchanged.
  If the file cannot be read, nothing rests and the bookings still hold.

**When every route is closed**, or failed for a reason of the account, the caller gets one `CallFailed` with
`environment=True` and `transient=False`. Its text names each account in order with its reason in plain words and, where
there is one, the time it opens again. For the jobs this is what a missing login is today: the work waits and nothing
counts against the text. A call that **ended** at its own fault carries `environment=False`.

Running out of a job's own allowance during a retry ends that part alone. Its failure still appears
in the night's status. A refused dedicated key points to `SELF_LEARN_ANTHROPIC_API_KEY` in the host service environment. The You page passes the known
login, key or quota remedy to the host beside a generic reason. Only a login or a rejected credential raises the
sign-in item. Summaries keep exit 4 for an account hold. Only a setup that would bill money hides the button.
A busy service, an expired login or a used-up plan keeps its own explanation and any next step.

**Usage credits** can pay for a login that is out of usage, if the owner switched them on in their Claude account. That
is money outside every limit here, and it holds for the agent jobs too, as today. Where Claude Code reports it during a
call (`isUsingOverage`), the plan rests until the reset for the one-turn calls. This is not measured, and calls under
way at the time still pass. The words of `accounts.order` say so.

`failure_class._QUOTA` learns all of Claude Code's words for a used-up plan: "You've hit your … limit" with session,
weekly, a model's name, usage, monthly spend, individual spend, individual usage, "org's monthly spend" or "channel's
monthly spend" in the gap, "team's shared budget", and "out of usage credits" (`code.claude.com/docs/en/errors.md`,
2026-12-26). For the agent jobs that only makes true what is already said of them: they are held in those cases too,
where today a used-up Opus limit counts as a failed attempt.

#### The agent jobs' fallback: part 4, not yet

The steward, the overseer and the miner could go on with the Anthropic key when the login is out of usage. What that may
cost cannot be bounded from the documentation, so nothing of it is built until all of this holds:

- **Measured on a stand-in**, without a real call: which retry events Claude Code sends, whether it reports overage, and
  where a budget stops a session.
- **No retries inside a paid agent session**, and no start when the budget or the model cannot be pinned.
- **Only a fresh quota rejection** of the plan for this model family opens it. A rest for another reason never does, nor
  does a broken login.
- **The miner's live seam is `invocation.text_session`**, not `write_session`. Every attempt, on either account, counts
  against the job's own limits.
- **A steward repair keeps its input** when it starts again; only a decision starts with an empty stage.
- **The setting ships off.** Its words call the amount a threshold with headroom above it, since Claude Code stops after
  the response that crosses it, and name Anthropic's own limit on the key as the backstop.

#### Records

- **`calls`** has a row for every try that was sent, as today, and one `not-started` row for a call nobody could take.
  The account `anthropic-key` is the payer the database already knows as `api-key`; `openai` is new, and `gemini` is no
  longer only for embeddings. A call over HTTPS is of kind `session`, with `usage_from` `response`.
- **One request id for each logical call**, a random one made by the job and shared with its corrections.
  `portrait/call.py` no longer makes it out of a name with a time in it. The request counts its own attempts, on through
  retries, accounts and corrections.
- **`call_routes`** is a new table with a row for each route looked at: `request_id`, `seq`, `run_id`, `step`, `at`,
  `account`, `tier`, `model`, `result` (`answered`, `failed`, `skipped`), `reason`, `call_id`. `seq` counts on through
  the whole request, skips included. `call_id` is null for a skip. `reason` is a skip reason, or for a failure `lost`,
  `busy`, `no-money`, `out-of-usage`, `refused-key`, `no-login`, `no-claude-code`, `no-model`, `cut-off`, `blocked`,
  `quota` (Google’s `quota_exceeded`, a 12-hour rest), `no-text`, `bad-request`, `held-key`, `timed-out` or `unknown`.
- **`usable`** is said by whoever checks the answer, through `Answer.used`: `ask_all`, the titles and the summary.
  `portrait/call.py` returns only text, so its steps leave it null: nobody said.
- **The lists that grow**: `PAYERS`, `LIMITS`, the `gpt-` and `gemini-` names in `_MODEL`, the results and reasons,
  `RULES` for the new table so that waiting files are accepted, the step `occasions.judge`, and the job `trials`, which
  may hold every one-turn step: `context.fits` and the pairs `db.py` writes to `job_steps` both name them, and no other
  job gets them. `db._KEYS` has `(request_id, seq)` for the new table.
- **The migration** is version 2 of the tables, and only makes `call_routes` and its index. The file is copied to
  `usage.before-v2.sqlite3` first.
- **`usage status`** shows each account's estimate against its limit for the UTC month. Plan dollars are an
  estimate of the same work at API prices, never a charge or a limit. Show any gaps and say the estimate is
  unknown when none of the plan calls could be priced. Count requests once per account. A request
  went on if it was sent to the account, got no answer there and was sent to a later account. Skips and repeat
  attempts on the same account add nothing.
- **`doctor accounts`** replaces the row `reader-billing`. For each account: whether the host has its key, spent and
  limit, since when its record exists, whether it rests, until when and why, and what is opened on it. Group the short jobs
  by the accounts they would use now, in order. When all share one order, print it once for every short job.
  Otherwise name the jobs in each group with the descriptions from the usage steps list. Use those words for
  approvals too. Each job with no available account has its own WARN line.
  A WARN is an invalid setting, an account in the order that cannot be used
  though its key is there, a step that no account can take, and a payer that is not confirmed. A missing
  host key also warns when it is the only account in the order or its record shows use this month. It changes nothing but
  the saved answer about the payer and its lock. It never sends or writes a notice. It checks every approval
  against the trial history and warns about missing evidence. When only the host has the key, the doctor
  keeps it in the same order as settings and shows when the host last confirmed it. Age alone never warns.
  It warns when the host has given no answer, an unclear answer or a refusal. The next call still checks the payer.

#### Settings

The settings group **Who pays for model calls** says "Claude answers short jobs by default. After a trial and your approval for the job, self-learn can use an OpenAI API key, a Gemini API key, OpenRouter, Codex on your ChatGPT login or agy on your Google login. With the OpenAI API key, OpenAI normally keeps abuse logs for up to 30 days and does not train its foundation models on your text by default. With the Gemini API key, Google keeps abuse logs for 55 days. Google excludes paid API prompts and answers from product improvement. Unpaid use may allow training and human review. Check the separate data controls below before using either personal login."

All are tier C, without environment or process override, and marked as costing real money.

| Setting | Default | Label and words |
|---|---|---|
| `accounts.order` | `anthropic-key, openai, plan, gemini` | **Order of accounts.** "Self-learn asks these accounts in order to write titles, read conversations at night and do other short jobs. Self-learn skips accounts you leave out and tries the next when one fails or reaches its limit. With only “plan”, Claude answers these jobs on your plan. API providers can charge for calls on a key. Anthropic can charge for usage credits after your plan runs out if you enabled them. Self-learn cannot limit those credits." |
| `accounts.opened` | empty | **Jobs tried on other models.** "You choose which short jobs other accounts may answer after you compare trial answers with Claude’s. A trial sends up to 30 recorded exchanges containing your conversations to the company you name and uses subscription allowance or costs money on an API key. You record your judgement when you approve the model for the job. If you leave this empty, Claude answers all short jobs." |
| `accounts.gemini_paid_project` | off | **The Gemini key belongs to a paid project.** "Self-learn can use the Gemini API key for answers only after you confirm in Google AI Studio that billing is on for the API key’s project. Finding lessons by meaning is separate. Switch this off before changing the key and on again only after checking its new project." |
| `accounts.other_sign_in` | off | **Overnight jobs without a Claude plan.** "Self-learn uses your Claude plan login for the nightly search of your sessions for lessons, the nightly decisions about lessons and the weekly review. These three jobs wait if another account would pay. Short jobs follow the order above. If you have no plan, you can switch this on to let an API key, Console account or cloud pay for the three jobs. Self-learn sets no limit on those charges." |
| `occasions.api_monthly_usd` | 200 | **Monthly limit for the Anthropic key.** "The most self-learn may charge to your Anthropic key in one calendar month (UTC), by its own estimate. At the limit its work goes to the next account; 0 never uses the key. A limit set at Anthropic itself is the safest stop." |
| `accounts.openai_monthly_usd` | 90 | **Monthly limit for the OpenAI key.** The same, for OpenAI. |
| `accounts.gemini_monthly_usd` | 10 | **Monthly limit for the Gemini key.** The same, for Google, and: "The weekly search's embeddings have a limit of their own." |
| `occasions.route` | `auto` | **Where the search for lesson use runs.** "With “auto” it uses the accounts in order, like every other short job. With “subscription” it stays on your Claude plan." |

`occasions.api_monthly_usd` keeps its name, value and record, and now covers everything the key pays for.
`occasions.route: api` is still accepted and means `auto`. **The rollback for all of this is `accounts.order` set to
`plan`.** Texts that say "when “How the nightly reader is paid for” is “api”" now say "by the accounts in order", and
the line `now` (§3a.10b) moves to `accounts.order`.

#### Tests

A fake provider stands in at the HTTPS opener, which refuses a real connection under pytest. For Claude, SDK messages go
through the real `_map_result_message`; faking `ask._backend` alone would pass over the cleaning. `claude auth status`
is run through a function that tests replace, and under pytest it never starts the real program. Each rule is broken
once to see its test fail.

1. **Keys.** A provider repeats the key and the prompt in its error, headers, stream and a split delta; no file under
   the ledger or cache, exception, outcome, callback, row or printed line has five secret characters in a row (a
   model's text too, across two pieces and at the end of a stream), also with a key shorter than that. A key in the
   prompt writes no brief and sends nothing. A redirect is refused, for embeddings too. Git, a hook, the version check
   and an unpaid session get none of the five names; the detached mining run, `mine kick` from the UI and the host's
   restart get what the list above says, and other UI commands nothing.
2. **Who pays.** Each variable of the table, in the process and in `extra_env`, closes what it should. A stand-in for
   `claude auth status` gives each row of its table, a saved key and a federation profile among them. With an error, a
   time limit, a missing field and an unknown value the login's sessions and the plan run, one notice stands however
   many sessions start, and the key is closed. Twenty sessions ask once. With only the standard key exported, and
   `occasions.route` at `api` or not, neither the steward's, the overseer's nor the miner's session, git or the version
   check gets it. `provider.name: bedrock` still starts them. A paid session without a booking does not start.
3. **Policy.** Each setting absent, invalid in type and in value, and an unreadable file; an edit between two tries
   counts for the second. A bad, double, copied or unproven entry of `accounts.opened`, one with a run id that does not
   exist or another model than the approved, opens nothing. With Gemini first in the order and its switch off, invalid
   or absent, nothing is sent to Google. An account outside the order is asked by no job, trial or run by hand.
4. **Routes.** Each skip reason leads to the next route and is recorded with its `seq`. Each row of the failure table:
   number of requests, who is asked next, the rest. A code that contradicts its status. A 90-second delay against a
   30-second timeout. A malformed request asks nobody else. A block with a resting Claude account later in the order,
   and with none; after it a failure of Claude never leads to another provider.
5. **Money.** Two calls with room for one. What keeps and what gives back a booking, on each account: a lost reply, an
   error after a 200, a fourth request refused after three replies, a status only in the words, a partial usage report.
   A stop for want of money is saved with a kept booking. Four requests fit in one Claude booking. A run by hand gets
   one more try across its threads. A refusal seen in the next month closes that one.
6. The worst cost is not below the real one for four-byte signs, over 272,000 tokens, or with a cache write. Thinking is
   paid once, cached input not twice. A price begins on its day.
7. **Streams.** Google's text begins in `step.start`, with an opening brace there, and with an empty start; a thought
   step is not in the answer. Nothing else is asked after the first piece. The clock holds against a silent socket, a
   header and a single unfinished event that trickle, a held lock and a long pause.
8. **Callers.** With one call left and two threads, one try is sent; a failed one leaves none for the next, and the stop
   still carries it. `sent` is false only when nothing was. A title held for the environment has its pass back. With
   every route closed, each caller does what it does today without a login. None sends a tool definition.
9. **Trials.** The kept answer is not in the request; a failure asks nobody else and is recorded; the switch for
   Google's project holds. A trial of a real step is saved and replayed from a waiting file, and the same step in
   another job is refused. A text with a secret reaches Claude only, unchanged, and is not kept. The 31st sample removes
   the oldest.
10. **Database.** Version 1 with rows in every table opens as version 2 with the same rows, and waiting files of both
    versions are added. `occasions.route: api` and an old limit work unchanged, and this month's total still counts.

#### The routing library *(S-315)*

A route names a choice for a job. A driver names the program or API used for one attempt. A payer identifies a login
or key and a pool identifies the credit it uses. A program supplies the permitted destinations, exact models and order.
Installing a driver opens no route. Existing openings keep their scope. The Anthropic key still runs Claude Code.
OpenRouter uses HTTPS. The host supplies the two login runners through named registry arguments (S-319).

`Router.run` accepts one answer, a job with specified tools or a request to rank, score or choose. Only one answer
runs. The others return `tools-not-installed` or `decision-not-installed` before a key lookup, booking or launch.
No tool or decision request can become a text call. Agent sessions, embeddings and the local ranking command keep
their current runners.

Each result carries the attempts in order, with skips, sends, known models, usage, charges and outstanding holds.
A missing amount means unknown. The caller still validates the answer. Self-learn keeps its existing answer and
failure types and records only actual work in the usage database. The locked monthly files above remain the sole
authority for spending. A second program must not book against the same credit independently.

#### One model at one company, through OpenRouter

*(S-317.)* OpenRouter is a broker: one key, many models, and for each model several companies that may serve
it. `model_routing/drivers/openrouter/` asks for one answer from exactly the model and endpoint in the binding (`model`
and `endpoint_tag`). That request fixes which company **serves the inference**. What the OpenRouter account does with the
text besides is decided by the account's own settings, and no request can refuse it: see "What the account must look
like" below. The driver is written and not registered, so no setting can reach it yet. It knows
one destination, the one the owner named for testing: `meta/muse-ember-1.1` at `google-vertex/global`. The row says how
to recognise an answer from there and which efforts the model takes. It gives no permission; the binding does that.

| | What the request carries |
|---|---|
| Address | `POST https://openrouter.ai/api/v1/chat/completions`, `Authorization: Bearer`, `X-OpenRouter-Metadata: enabled` |
| Destination | `provider: {only: [tag], order: [tag], allow_fallbacks: false, require_parameters: true}`. No list of other models. |
| Price class | `service_tier: "default"`. The tag alone also matches the endpoint's dearer priority tier. |
| Additions | `plugins` asks for `web`, `context-compression` and `response-healing` to be off. That beats an account default, but not one locked with "Prevent overrides". |
| Thinking | `reasoning: {effort}` from the binding, or `medium` when it names none, since this model's own default is `max`. An effort the model does not list, an empty one included, is refused before sending. |
| Most output | `max_tokens: 60000`, thinking included. The endpoint does not list `max_completion_tokens`, which `require_parameters` would refuse. |
| JSON | `response_format: {type: "json_object"}` when the caller asks for it |

**Before sending.** A missing or unknown endpoint, a permit for another model or an unlisted effort gives `policy`. A
model and endpoint without a price give `no-price`. Nothing is sent and the booking goes back.

**What the account must look like.** Private text may be sent only when all of this holds for the OpenRouter workspace
whose key is used. A request cannot check it, and the driver does not. The step that registers this route shows the list
to the owner, in `doctor accounts` or on the settings page, and keeps the route closed to private text until the owner
says it was checked. Best is a workspace and key used for nothing else.

- [ ] Settings > Plugins (`openrouter.ai/settings/plugins`): no plugin is on by default, and none has "Prevent
  overrides". A locked web search would send a query made from the text to a search company.
- [ ] Settings > Observability (`openrouter.ai/settings/observability`): Broadcast is off, or no destination takes this
  key. Broadcast exports the input and the answer unless the destination has Privacy Mode.
- [ ] Workspace > Observability (`openrouter.ai/workspaces/default/observability`): Input & Output Logging is off for
  this key. With it on, OpenRouter keeps prompts and answers for at least three months.
- [ ] Workspace > Classifiers (`openrouter.ai/workspaces/default/classifiers`): no active classifier. One sends the prompt
  to another model after the answer has returned.
- [ ] Workspace > Settings (`openrouter.ai/workspaces/default/settings`) and Settings > Privacy
  (`openrouter.ai/settings/privacy`): OpenRouter's use of inputs and outputs is off.
- [ ] Workspace > Guardrails (`openrouter.ai/workspaces/default/guardrails`): none that redacts, which would change the
  text before the model reads it.
- [ ] Workspace > BYOK settings (`openrouter.ai/integrations`): no key of the owner's own for the serving company.
  With one, that company bills the owner directly, outside the monthly limit here.
- [ ] Enterprise accounts only: no shadow rule copies this workspace's requests to another endpoint.

Two things no setting turns off: OpenRouter itself reads the text in passing to screen for child abuse material, and it
samples a small number of prompts, which a model with zero retention sorts into categories. Sending private text means
accepting both. **A clean answer does not prove that no copy was made**: exports, classifiers and shadow copies run apart
from it and need not appear in it.

**Who answered.** The driver holds the text until the stream has ended, then compares what the stream said of itself.
Every `model` and `provider` named, in a chunk, in the endpoint `openrouter_metadata` marks as selected or in any try it
lists, must be the expected company (`Google` for this endpoint) and one of the model's two names, as asked or with its
date. A failed try at another company counts too, since it was given the text. A success must be what names them: a chunk
with both, a selected endpoint, or a last try with status 200. A list of tries without exactly one success at its end, one
shorter than the number of tries reported, or a row without a name is not clear enough. A reported `service_tier` must be
`default`; none reported is accepted. A plugin stage must not be listed; guardrail stages are accepted. If any of this
fails the reason is `wrong-destination`, the text is withheld and the booking stays. This is OpenRouter's own statement and
comes after the text was sent, so it can show a wrong destination and never undo one. It names a company, not an endpoint
or region: `Google` does not prove that `global` answered.

**A whole answer.** One kind of finish, however often it is repeated, then `[DONE]` with no event left open. Two different
finishes, or data not closed by a blank line before `[DONE]`, give `unknown` and no text. The generation ID goes on the
receipt only in the shape `gen-`, ten digits, a dash and twenty letters or digits, and only when the host finds no part of
a held key in it and it repeats nothing that was sent: neither the ten digits nor any five characters in a row of the rest
occur in the instructions or the prompt.

**Cost.** `usage.cost` is the provider's figure in dollars and goes on the receipt as reported. The booking is settled
at the larger of it and our own price for the counts. An answer without a usable cost, one paid through a key of the
owner's own at the serving company (said in `usage` or in `openrouter_metadata`), a cache write (none is priced there) or
counts that disagree is still delivered, and its whole booking stays outstanding. Counts and cost are taken together or
not at all, and a second usage frame that is faulty or different cancels the first. Thinking is part of `completion_tokens`, cached input part of `prompt_tokens`.

A price belongs to a model **at an endpoint**. `prices.price(model, now, endpoint)` finds only that pair, and without an
endpoint such a model has no price, so no other account can use the row. Dollars for a million tokens, read on
2027-01-02 (UTC) from `openrouter.ai/api/v1/models/meta/muse-ember-1.1/endpoints`:

| Model | Endpoint | Input | Cached input | Output |
|---|---|---|---|---|
| `meta/muse-ember-1.1` | `google-vertex/global` | 0.07 | 0.002 | 0.35 |

**Failures.** The same rules read an HTTP error and an error inside a 200 stream: first `metadata.limit_source`, then
`metadata.error_type`, then the code.

| What OpenRouter says | Reason | What the router does |
|---|---|---|
| 402; 403 for a spent key limit, guardrail budget or workspace budget | `no-money` | the next account |
| 408, 429, 5xx; an upstream timeout or overload; 402 because running requests fill the in-flight budget | `busy` | one more try, then ten minutes' rest and the next account |
| The stream ends without `[DONE]`, or the connection breaks | `lost` | the same |
| 401 | `refused-key` | a day's rest, the next account |
| 404: the model or endpoint is gone, or takes no such request | `no-model` | an hour's rest for this model, the next account |
| 400, 412, 413, 422, or a typed fault in the request | `bad-request` | ends the request |
| Nothing before our own deadline | `timed-out` | ends the request |
| Any other 403: moderation, a guardrail, a refusal, a region | `blocked` | Claude or nothing |
| The output limit was reached | `cut-off` | Claude or nothing |
| Another 4xx, or an answer that is not whole | `unknown` | Claude or nothing |

"Claude or nothing" means the text goes to no account but `plan` or `anthropic-key`, if the order still holds one that was
not asked and the host permits it; otherwise the request ends. A refusal the driver makes before sending, and
`wrong-destination`, are treated the same way. A bad key is a 401, so an unexplained 403 is read as a refusal of the text.

The wait before the one more try is `Retry-After`, else for a 429 the time in `X-RateLimit-Reset` (milliseconds since
1970, at most a day ahead), else five seconds. There is no second try if the wait passes the deadline, if
`X-Should-Retry` is false, or for an in-flight 402 that gives no time; a longer wait makes the rest as long. The driver
itself sends once. Error messages and metadata are never kept, only a known word or the number.
Sources, read 2027-01-02: OpenRouter's pages on errors, provider selection, service tiers, router metadata, plugins, limits,
usage accounting, Broadcast, classifiers, guardrails, logging and data collection under `openrouter.ai/docs`, and
`openrouter.ai/openapi.json`.

#### One answer on a separate login *(S-318)*

The Codex and Antigravity CLI packages supply runners for a host to configure. Both need a private home. Codex needs its own fresh sign-in. Antigravity uses an explicit D-Bus
address for a private file fallback or the existing desktop keyring. Verify which store it uses. Never copy or
link credentials. On each attempt the host checks the proved program version, home and permissions and a record
of proof for this setup and binding. Repeat the harmless checks in the package READMEs after upgrades or setup
changes. Missing proof gives an unsent `launch-refused`. Check subscription, overages and tool containment
independently. Neither stream establishes the payer or served model. Leave actual model and dollar amounts unknown.

On Linux the launcher locks the private home for one launch. It waits at most one second or a quarter of the
remaining time, whichever is shorter. An unsent lock timeout carries `home-busy`. The router records
`launch-refused` and moves on. The launcher unlocks explicitly before closing the file. It runs an absolute
program with explicit arguments and environment in a new process group, writes instructions and prompt to stdin,
caps stdout and stderr together at 1,000,000 bytes and keeps the streams separate. A private supervisor asks the
group to stop at the deadline, allows the program about one second to exit, then kills and reaps remaining
descendants. The program receives a kill signal if its supervisor dies. The working directory starts empty and
is removed on return. Unsupported platforms refuse the launch. Unexpected files are named in the driver's
refusal. No retry, tool result, resume, raw diagnostic stream or partial text comes from the runner.

Codex uses ephemeral JSONL exec, read-only sandboxing, approval policy never and no local execution environment.
It requires an explicit GPT model and effort. Missing effort gives `no-model`. Shell, web and subagents are
disabled, though some tools can still be declared. Ignore warning items and nonterminal reconnect errors.
Only the final answer counts. Antigravity takes one stream-json user message, a Gemini slug including effort,
an agent without default components and explicit tool denials. Require request-review mode and an empty tool
list. Accept an omitted list only under proof that the CLI omits it when empty. Both allow stderr notices and
withhold answers on tool activity, detected model mismatch, an unexpected work file or an unsuccessful exit.
Only the owner's self-contained native jobs are in scope. The caller validates the final text or JSON.

The receipt separates uncached input, cache reads, output and reasoning within output. Explicit Codex usage
or quota exhaustion gives `out-of-usage` with a reset when known. A limit naming a family rests the requested
model only. Antigravity checks AGY_ERROR and the result finish reason, then known wording. Five-hour, individual
and agent model quota messages give `out-of-usage` without a guessed reset. So does explicit non-retryable resource exhaustion. A login failure gives `no-login`,
pacing or capacity trouble gives `busy`, a disconnected Codex stream gives `lost` and content filtering or
tool activity gives `blocked`. A deadline or print timeout gives `timed-out`, an interrupted Antigravity result
gives `cancelled`, excess output gives `cut-off` and malformed JSON or unrecognised errors give `unknown`.
Never infer exhaustion or refusal from the assistant's words.

#### Opening OpenRouter, Codex and agy for one answer *(S-319)*

The shipped order stays `anthropic-key, openai, plan, gemini`. Add a name to `accounts.order` before any
trial or proof. Invalid order still leaves only Claude's plan. The occasions setting `subscription` still
keeps those jobs on that plan alone. The secret scan applies to all three new accounts. A trial sends
private text too. Neither an existing OpenAI approval nor a paid Gemini project opens a login.

| Account | Exact value after `--on` in `accounts trial STEP` | Additional conditions |
|---|---|---|
| `openrouter` | `openrouter:meta/muse-ember-1.1~google-vertex/global` | The key, a positive limit, that pair and the dated checklist |
| `codex` | `codex:gpt-6.2-sol~medium` | Private ChatGPT login, program and proof for this setup |
| `agy` | `agy:gemini-4-neon-medium` | Owner's decision on Google's terms and personal data, private login, program and proof for this setup |

These are the initial choices, subject to real verification. For each step and tier, compare the trial answers
and set `accounts.opened` with a judgement in `--note`. For example, use
`occasions.read:standard=openrouter:meta/muse-ember-1.1~google-vertex/global@<run>`.
The text after the account and before `@` is also the exact destination in `call_routes.model`.
The issuer checks that field and the separate model asked in `calls` against the same answered trial.
The private local approval and the setting must still agree. Agent trials need the grant and a reason.
Trials on keys also require the agreed `--max-usd`. The login trials consume subscription allowance.

**OpenRouter.** Supply `SELF_LEARN_OPENROUTER_API_KEY` in the host environment. Set
`accounts.openrouter_destination` to `meta/muse-ember-1.1~google-vertex/global`. After checking all eight
items above, record the UTC date (YYYY-MM-DD) in `accounts.openrouter_account_checked`. Clear this before
changing the workspace or key. Both strings start empty. Every self-learn request is treated as private.
`accounts.openrouter_monthly_usd` starts at zero. The limit covers trials, retries and jobs together in
`accounts/openrouter-spend.json` in the host cache. Preview, trial and reservation use the exact pair's
price. Dispatch checks that pair again. A complete success counts the larger of the provider's reported
cost and the local calculation. Each sent failure keeps its booking. No current OpenRouter refusal proves
the entire month is spent. After a `no-money` refusal use the future UTC reset in `error.metadata.resets_at`,
then Retry-After or X-RateLimit-Reset if needed, otherwise 24 hours. Rest for at least one hour even if
the stated delay is shorter. In-flight saturation remains a short busy rest.
A wrong or unverifiable destination rests the account for a day and permits only Claude next. To end a rest
early after fixing the cause, use `config set accounts.openrouter_monthly_usd` with the agreed limit again.
Correcting the destination or checklist alone leaves the rest in place. Kept bookings still count.
The share-out continues to read the balance from the helper.

**Private programs.** Set `accounts.codex_program` and `accounts.codex_home`, or `accounts.agy_program`
and `accounts.agy_home`. All four start empty and take absolute paths. Use the real Linux executable and
a separate private directory you own (0700). Avoid wrappers. Check personal training preferences first,
including ChatGPT’s “Improve the model for everyone” and Antigravity’s Telemetry. The API key data rules
do not cover personal logins. Follow the driver's README for sign-in, overage controls
and independent checks. For agy use the documented one-answer agent and isolated sign-in with the
unreachable bus address. Leave it closed unless the owner accepts this use under Google's terms and
confirms the intended account. Self-learn provides no desktop keyring fallback.

Run `self-learn accounts prove codex` or `self-learn accounts prove agy` explicitly. Agents need the
standing grant and `--note`. The command checks the program version and makes four real requests with
invented text. Require the correct sum, two file checks and a timeout after one second. Record and print
each file result separately. A visible tool event blocked by the driver passes if the files stayed untouched.
An exact DENIED answer with no visible attempt also passes, with weaker evidence. A content filter or an
unrecognised event cannot stand in for a tool attempt.

During proof, Linux inotify watches every directory in the private home during each child run, including
the temporary workspace. Writes outside a short list of known program files fail the check, including a file
created and then removed in a watched folder. The Codex exceptions cover its Linux helper names, sign-in
and model cache files and the five startup databases with their SQLite sidecars. New directories are
checked after the child exits, so transient files inside a newly created folder can escape observation.
A file refusal prints the unexpected relative paths and saves them in a failed proof record without
file contents. Opening the marker fails even if it is read by memory mapping. The watch cannot
see individual memory accesses, effects outside the home or the purpose of changes to allowed files.
A pass cannot establish who pays, which model answered or whether the program used the network.
Check these independently as the driver guides describe.

A successful proof in the ledger's private host cache, `accounts/<account>-proof.json`, records the date,
version, checks, executable identity, private home, exact model with effort and a fingerprint of the arguments
and environment. The per-call temporary path and remaining timeout use placeholders. The record guards
against mistakes, though a program acting as the owner can forge it. Preview checks the setup without
launching the program, so readiness depends on the version still matching. Under the home lock, dispatch
compares `--version` with the record before sending text. Replacing the binary or changing the launch settings
requires fresh proof.
Repeat after a sign-in or setup change. No job renews proof automatically.

A login permit is used once and has no booking, charge or estimate. The usage database keeps reported
token counts with a null served model. A manual request may probe a resting login once per run. Success ends the rest early.
`doctor accounts` shows each route's next missing requirement. Remove the account from the order to stop it.

#### Watching a share-out

*(S-316.)* `accounts.order` decides every real call. Beside it, `accounts/observe.py` writes down where a share-out
of the night's work would have sent each request. It books no money, notes no limit, sends nothing to a model and cannot
fail a job; it holds a request up for at most 50 ms, before and after it together. The arithmetic is `model_routing/share.py`, which reads no file, clock or setting;
`model_routing/allowances.py` decides which figures of the allowance program are believed.

**Where it looks.** `serve.py` puts `observe.passing` around a pass and `observe.night` around each job in it, except a mine that only a
person asked for and the drafting that follows from it: the first opens the night, the end of the pass closes it, and a pass with nothing due leaves no trace.
`route.answer` puts `observe.asking` around each request, outside the request's own clock. The routes that qualify come
from `Invocation.preview`, which asks the router's own questions (order, keys, approvals, the secret scan, rests) of
every route, on an invocation of its own, and books nothing; the highest cost is the amount `booking.bound` would hold.
What only a booking finds is not in it: a spent month, which the credit's own budget covers, and a Claude login that
would be billed. What the answering route charged is the router's settled amount. A trial, a request made by hand and
anything outside a pass stay out. The reader, the search, the questions, and the You page's reading, framing and
guessing say where each request sits in their list (`route.Sending`); the checker cannot, because it finds its next batch
only when a call is about to start. All texts of a list are looked over before the first is sent. When the record is
busy for longer than a request may be held up, that request, or its answer, is left out and counted as lost. The
record searches the text for secrets itself, which is not in the 50 ms. Nothing it finds reaches a real call: the router
always does its own search before text may go to another company's model. `self-learn doctor accounts` has one line, `share-out`, about the newest night. It warns of a night with no
record or no end, of a reading that is missing or never came back, and of entries that could not be saved.

**The night's budget.** A subscription gives a night at most `min(share, 100 - used at the start - floor)` points of its
week. From that comes off the larger of the rise seen since the start, whoever caused it, and what was already given out
on paper; the two can be the same work, so they are never added. A window that began again, or whose use fell by more
than one point, gives nothing more that night. A window with nothing used has not begun, and providers then give a
renewal time that moves with the clock, so only one in use can begin again. "The start" is the first good reading of the
night: a request before it finds `no-baseline`. When the latest try to read a limit failed, the limit is unknown, whatever
was known before, until a good reading comes; a reading still on its way is no failure. A five-hour window holds as well
while it is reported (Google's must be), and for the rest of the night once it was seen used up, and Fable needs room in its own week and in the plan's. OpenRouter gives a fixed
amount, as far as its balance and its key's own limit go.

A key's credit gives what is left of its monthly limit, divided by the nights until it renews or up to a fixed amount.
Spending counts from its renewal day only when the books are whole since then: the usage database kept its list of routes
by that day, lost nothing since, has nothing waiting to be added and an estimate for every call, and no booking from
before this calendar month is unsettled. Otherwise it counts over the calendar month (UTC). The night's first reading
settles which, and the record says so (`basis`); a later one that counts from the renewal day and finds the books no longer
whole leaves the credit unknown, never a part of the sum. With a renewal day, a booking nobody settled counts against what is left
also when it is from an earlier month of the period.

**The draw.** A block is weighed as a whole. A route qualifies when all of the block's requests can take it, with the same
pool and model, when its forecast fits every limit it draws on, and when the highest cost of each single request fits what
the credit still holds. Its weight is how many such blocks it still has room for, by its tightest limit. Routes paid by one pool count once, by the first that fits. The SHA-256 of
`["share-v1", seed, scope, night, project, job, step, block]` as compact JSON, read as a fraction of the weights' sum in
the order of the routes' names, picks one, so the same block always gets the same answer. A caller that sends a list says where each request sits, and the list's
blocks are dealt in its order whichever request comes first. Where a caller cannot say, requests are counted as they come.
What joins a block after it was dealt, such as a correction, follows it to the same route, pool and model; when that no
longer fits it is `pin-lost`, never sent elsewhere. A correction under another step (a finding's repair) keeps its own step
in the record and the block of the request it corrects. `user-model.distil` is one block for the whole night.

**What is assumed.** One request is taken to cost 0.05 points of any subscription's week and short window, which nobody
has measured, and a credit to pay the highest possible cost. Every request weighed by the first is marked
`uncalibrated`. Its inputs are kept with it, so `python -m self_learn.accounts.observe again` deals recorded nights again
and changes nothing. It starts from the rates saved with each block and refuses arithmetic it does not know. `--points
plan=0.02` replaces the points for one request. `--cost openai=0.3` replaces the part of the highest cost a route is
expected to charge (above 0, at most 1). `--cost measured` takes that part, for each route and step, from what the
recorded calls were charged, and says how many calls each rests on, the rate really used and why where the two differ.

**Readings.** One when a night's scheduled work begins, one when it ends, and one when a request or a job comes and the
last is older than `accounts.share_refresh_secs`. No books are read while the record is locked, and a request never
reads the usage database: a credit counted from its renewal day is then read by the process below. The program in `accounts.share_reader` must be a regular file of the
user's own that nobody else may change. It runs with `--fresh`, without a shell, for at most 90 seconds and 1 MiB. A
process of its own runs it and saves the answer, so nobody waits; both get a short list of environment variables and no
key. It prints one JSON object with `schema_version` 1 and `services`; whatever is missing, from the future or at odds
with itself is unknown, with a reason. A reading counts for ten minutes, or for twice the refresh setting up to an hour. What is left of the keys comes from self-learn's own books, which are only read.

**The record** is `accounts/share.sqlite3` in the ledger's cache folder: `nights` (with the settings as they were when
each began, which hold for all of it, and how many entries could not be saved), `readings`, `amounts`, `deals` (one for
each block, and one for whatever joined it later) and `requests` (with the most each could cost and what it was charged).
It keeps 90 nights. It holds no prompt, answer, output of the program or path; of a group's or list's name only a hash.

**A value typed wrongly into config.yaml** does not become the default, which could mean more work than was written. It
switches off what it belongs to: the record for `mode`, `block_requests` and `refresh_secs`, one account for its own
numbers, the program for `reader`. The night, the block or the reading says why, and so does the settings page.

The settings have a group of their own, **Sharing nightly work between accounts**. All are `accounts.share_*`, tier
C, without environment or process override:

| Setting | Default |
|---|---|
| `mode` | `observe`; `off` takes effect at once |
| `plan_points`, `codex_points`, `agy_points`, `fable_points` | 5 points out of 100 |
| `plan_floor`, `codex_floor`, `agy_floor`, `fable_floor` | 30 points out of 100 |
| `anthropic_pace`, `openai_pace`, `gemini_pace` | `even`, or `fixed` |
| `anthropic_renewal_day`, `openai_renewal_day`, `gemini_renewal_day` | 0, the calendar month |
| `anthropic_nightly_usd`, `openai_nightly_usd`, `gemini_nightly_usd`, `openrouter_nightly_usd` | 0 |
| `block_requests` | 1 |
| `refresh_secs` | 300 |
| `reader` | empty: only the credits are known |

#### Build order

Three parts on one branch. **Each part brings the plain words, group and cost flag of every setting it adds**
(`settings_plain.py` checks them on import, and the usage database reads them on its first save), the group in
`tests/test_usage_limits.py`, and the imports of the tests that use what it moves. After each, `config`, `doctor
settings` and the first save of a new usage database work.

1. **Accounts and clients.** `accounts/` without `claude.py` and `route.py`, `payer.py` and `errors.py` included, so
   that nothing there imports `portrait`; `occasions/billing.py` goes. Its users follow (`cli.py`, `hook_entry.py`,
   `serve.py`, `ask.py`, `provider.py`, `settings.py`, `occasions/call.py`, `occasions/job.py`, `usage/record.py`,
   `invocation_sdk/backend.py`; `cli.py` and `engine/sdk.py` of the UI) and so do the tests that import it
   (`test_occasions_billing.py`, `test_occasions_reader.py`, `test_usage_import.py`, `test_usage_record.py`, the UI's
   `test_engine_sdk.py`). Holding and handing on the keys, `index/gemini.py`, the cleaning in the seam, `ask.payer`. The
   two checks of the payer in every unbooked session, with `accounts.other_sign_in`. The key in the prompt and the rules
   on bookings, for the calls of today. The two new limits, their entries in `shape.LIMITS` and in
   `test_every_limit_is_noted_somewhere`, since `money.reserve` notes them by a name it is given. Nothing calls OpenAI
   or Gemini yet.
2. **The router and its callers.** `accounts/claude.py`, `route.py`, `no_tools`, `failure_class.py`, the callers named
   above, `occasions/search.py` with its two steps, `occasions/job.py` (one part that was stopped no longer stops the
   next because of who paid), the other settings. In `usage/`: the new table, the other lists and the request's count,
   since the first routed call must be on record.
3. **Trials and what is shown.** The kept exchanges, `accounts trial`, `usage/report.py`, `doctor accounts`, and
   §§3a.17, 3a.18, 3a.21, 17 §1d and 09 §4.2 brought up to date. Until it lands no route can be approved.

**Known limits, not built for.** What the web UI starts has no paid key and, outside `mine kick`, no Gemini key, so it
uses the plan. Even on the plan, a busy service gets only one retry after five seconds unless the provider
specifies another delay. A lost connection or timeout after a paid send keeps the full booking. A retry books
again. When Claude Code reports a malformed request only as an unfamiliar 400 message, the key may rest
for an hour and the plan may get the same malformed request once. A failed OpenAI request keeps its booking
though it may have cost nothing. A sign-in that changes is seen
up to four hours later; `doctor accounts` asks at once. `claude auth status` also reads the person's Claude Code
settings, which a session of self-learn does not, so a key set there holds the plan without need. A Gemini key that is
exchanged while its switch is on is not noticed.

## 4. Managed sections (the compile targets' contract)

Compilers own exactly the region between their markers, and nothing else:

```markdown
<!-- self-learn:begin (do not hand-edit inside; managed by self-learn) -->
- **When about to edit `.storage/*.json` while HA runs:** stop the container
  first — HA rewrites `.storage` on shutdown. *(lrn-4c1e9a2f)*
<!-- self-learn:end -->
```

*Amended 2026-10-07 (S-79, the loaded text is never cut):* an entry keeps
only the first line of each section it loads, so a lesson's Trigger,
Instruction or Fact must be one line to head into a managed line. A
section that spans more than one non-empty line is refused by name at
routing (`route`, `route --dry-run`, `teach --route`, `reroute`; for an
agent it is a `bad-line`), and the writer is pointed to `## Context`,
which the record keeps and no managed line loads. The compile itself
never refuses: a lesson routed before this keeps compiling to its first
line. `reference` and `hook` are not refused (the journal keeps the whole
text; a hook loads none of it as a line). The entry line drops a leading
"When" (any case, followed by whitespace, a comma or nothing) from the
trigger before writing its own, so a trigger that begins "When ..." no
longer renders "When when ...".

Rules: entries are one tight line each, carrying the record id for
provenance; the compiler regenerates the whole section idempotently from
`resolved/` records routed to it; text *outside* the markers is never
touched. **Bootstrap rule** *(implementability review 2026-07-12 — no
target file has markers today, so the very first route hits this)*: on the
first route to a target with no markers, the compiler appends the marker
pair at end-of-file and proceeds; `--selftest` flags only targets that
*should* have a section (≥1 record routed to them) but lack markers. A project `claude-md` lesson whose host is no longer registered owes none; the check skips it and says so. Entries are **trigger-first** — "**When ⟨trigger⟩:** ⟨instruction⟩",
never a bare imperative: the record's `## Trigger` section exists precisely
to be compiled this way, and a rule that names its firing condition is one
the model can recognize *in the moment* (Devin's trigger-description
precedent, E-20; free discipline, enforced by the compiler).

**Budget reporting (U-cap, retiring the old Overflow rule):** the compiler
counts entries and words inside a managed section
(`SectionResult.entry_count` / `.word_count`) and applies every entry
**unconditionally** — there is no threshold, no cap, and nothing here is
ever refused, dropped, or gated. Loaded-surface budget is still the scarce
resource (E-6: ≥60% of preloaded skill content is attention dilution), but
a mechanical cap converted a *measured* cost into an *unmeasured* one the
moment it pushed content onto `reference` (risk transfer into the region
where failure is silent) — so the counts feed a **report-only context
budget** instead: `report --json .context_budget` carries four signals
(`budget`, `crowding`, `composition`, `growth`) plus two conditional
arrival verdicts (`conditional.reference`, `conditional.rules_cofire`),
every one of them `severity: "informational"`. No signal refuses a route,
blocks a verb, or changes an exit code. The review flow's response to a
flagged signal is §6.4's **budget card** — never a graduation-opener
forced by a cap.
*(Cross-reference added 2026-07-18 — UX-survey item 4, amended by U-cap
§6.3; 09 §11 Y-20 / 08 §1 `surface_fill` / 10 §3 U17:)* a candidate
section's fill — entries, words, its load class, and (for `claude-md`)
the whole file's word count and managed share — is **surfaced at the
routing decision** by the review surface, computed at render from the
compiler's own count via the opt-in `list --json --surface-fill` field
(the probed destinations `skill-md`/`claude-md` carry it; `reference`
carries a **read-rate verdict** instead — sourced from
`report.reference_read_verdict`, never a compile probe — stating whether
it is currently a *safe overflow target*, per §6.4's reference-safety
constraint). Y-20 makes the fill **visible at the routing decision** so
the narrowest-surface choice (routing-doctrine §3) is made with the cost
in view, not to enforce anything — there is nothing left to enforce.
Moving a lesson from the managed section into the authored prose is a human
edit, recorded with **`self-learn graduate <id>`** (or the equivalent review
card) — which marks the record `superseded_by: canon` and lets the compiler
drop it from the section. (The backlog importer's bulk-acknowledge resolves
already-canon knowledge entries with the same marking — one mechanism,
several doors into it. ha-note's `--promoted` verb is the precedent.) That hand-weave is all that remains of
gen 1's "Level C," demoted from an automated milestone to an editing habit.

### S-160 — skill script versions and approval stamps

`skill-scripts.json` is a version-1 ledger document with a `scripts` array. Each
row has `id` (`ss-` plus 24 random hex digits), skill, extensionless kebab-case name,
state (`drafted`, `approved`, `active`), source `script_sha256`, `version`, usage,
note, by, at, screen and review. The version is SHA-256 over compact UTF-8 JSON
`[source_text, usage_text]` with non-ASCII characters retained. This unambiguously
binds both byte strings. Source is UTF-8 and stored as mode 0600 at
`skill-scripts/<skill>/<name>/<version>/draft`, never in the skills root.
A mode-0600 `proposal.json` beside the draft preserves its identity and usage for
index recovery. An identical submission returns the same row; changed usage is a new version.
Only `may_edit` owned/registered non-vetoed names qualify. A new draft leaves the
active predecessor in place. Only approved activation swaps it out under both locks.
Versions and review attempts are retained indefinitely.

The screen stamp contains language, ok and named rules. A refusal blocks a review
and does not spend an attempt. A review stamp is committed BEFORE invocation:
`verdict: no review`, at, note, run (null for manual), version, screen, model,
session, cost_usd and reasons. This reservation counts against the cap even after
an interrupted session. No version is reviewed twice except after index recovery
supersedes an uncorroborated review; those attempts remain in `superseded_reviews`
and still count against the applicable caps. `models.script_review`
defaults to `fable`. It also accepts full IDs beginning with `claude-fable-`
and passes them through unchanged. Other model families are refused. Default
`scripts.reviews_per_day` is 5 (manual, UTC); `overseer.script_reviews_per_run` is 3,
keyed by the durable run id, including resumes. Both accept zero to stop reviews.
These two caps are tier C, config-only: no plain environment or process-override
rung can raise them. An agent needs the
standing grant and a reason to change them; a person may change them directly.

The fresh SDK session uses the analyst transport with an explicit model,
TextOnlySpec, no tools/MCP, no resumed session, one response and a 180-second
wall deadline. It receives source, usage, skill name/description, user's verbatim
limits, effect policy and screen result. SDK outcomes and event logs retain
init/assistant model observations, including missing values. Both sequences must
be nonempty and all observations must name the same concrete `claude-fable-…`
model ID. The approval records that ID. Missing session id,
tool activity, invocation failure, invalid JSON, invalid verdict/reasons or reject
without required changes yield `no review`. Valid rejection retains reasons and
required changes. Approval records model, session, date, version, proof, reasons,
changes and reported USD cost. These are session observations, not model claims.
There is no current-session or command-line approval route. A fenced JSON verdict
is accepted. The verdict must name the exact version hash and contain only
`verdict`, `reasons`, `changes`, and `version`; extra fields cannot overwrite
backend-owned accounting/session metadata. The SDK captures init
and every assistant message as structured transcript lines, including tool-use
flags. Approval stores those lines at the held version's `review.jsonl`, with a
relative ledger path and SHA-256 over the complete file. These lines are committed
with the approval and retained independently of cache-log retention. They are only
observations; they are not sufficient corroboration. Every approval requires a
reachable `self-learn: script review <id>: approve` ledger commit introducing that
approval, with `Script-Version` and `Script-Session` trailers matching the row.
Its tree must contain the exact held source, generated observations, usage and
review stamp. A later arbitrary commit of a forged index is insufficient.
`review.corroboration` records `kind: native`, the native transcript path and
SHA-256 of its assistant lines when readable, or `kind: git` otherwise. Both
kinds require the review commit. The native transcript is extra evidence only;
it is looked up exclusively at the escaped review cwd beneath the resolved
Claude projects directory, never by scanning other project folders. A present
record must match its digest, models, session, tool-freedom and exact-version
verdict. Contradictions make the row `unverified`. Missing or unreadable native
transcripts do not invalidate the approval: the commit suffices. A recorded path
that differs from today's expected path (moved ledger or Claude configuration)
is treated as absent, without reading either path. Enforcement
emits one notice per version, "review transcript no longer present; verified from
the ledger review commit", persisting `transcript_missing_noticed` on the row.
Read-only checks never write this notice marker. Listing, activation and every
integrity check require the commit and validate any available native evidence.
No migration of native-only approvals is needed: no scripts have ever been
approved in the live ledger. **This raises the bar; it is not proof against
someone who controls the machine and can forge all local records.**
Cost is reported when available; count/time/turn bounds do not promise a dollar price or dollar ceiling.

*(Rewritten 2026-12-24, S-261: activation installs no file, and the integrity check
guards approvals and usage lines, not installed copies.)*

Activation reruns the current screen against the exact reviewed bytes and refuses
with named rules even if the approval is otherwise corroborated. It refuses where
helpers cannot run at all (Windows, macOS). It takes ledger
then host lock, refuses symlink paths and a SKILL.md with uncommitted edits, commits an
`activation_pending` stamp, writes the separate `self-learn:scripts:begin/end` block and
commits it in the host. It then records `active_version` and clears pending in the
ledger. The script stays where it was, in the ledger, mode 0600; no file is put in the
skill folder. Each active script has one line in the block, built from the ledger:

    - `self-learn skill script run [--read PATH]... <skill>/<name> -- ARGS`: <usage>

An activation interrupted between its two commits is finished by the next integrity
check. An ordinary failed host commit restores the prose, and the previous version stays
active. Approved but not activated rows report `activation_error`. Every enforcing audit
and overseer run retries a current approved version, as does `skill script activate <id>`.
Neither route spends another review. Superseded versions are not retried.

`skill script run` decides from the ledger's COMMITTED index (`HEAD:skill-scripts.json`),
without the ledger lock. The row must be active there, the index in the working folder
must say the same of it, the skill must still be editable and not vetoed, the held text
is read once and its SHA-256 compared with the approved one, and the whole approval
evidence above is verified. Those same bytes are handed to the container (13 "S-261").
Anything else is "not run", exit status 125.

Every non-dry overseer run, every recompile, and the host process's daily maintenance
pass enforce approval evidence and the exact usage block. Doctor checks these read-only:
no locks, recovery, activation or commits. Its failure row names recompile as the repair.
A row whose approval no longer holds, or whose skill folder is a link or has no SKILL.md,
returns to `drafted`, keeping its history. The ledger commit comes first, since `run`
reads it; the usage line follows, and a line left behind by a failed host commit is
removed by the next check. A usage block that someone changed or removed costs no script
its approval, because the ledger holds the approved wording: SKILL.md is copied to the
ledger-scoped cache `script-quarantine/usage-<date>-<nonce>/`, the block is written again
from the ledger, and the scripts stay active (`skill script deactivate` is the way to take
one out of use). Unrelated uncommitted prose stays uncommitted. Orphan-cache cleanup keeps
any home cache with a `script-quarantine` entry. Dry runs do not mutate.

Before S-261 activation installed an executable at `scripts/<name>` in the skill folder.
The live ledger had no active script when S-261 was designed, so nothing looks for such
files.

Per-skill index, read and git failures become notices; they do not crash the calling
operation or stop checking other skills. Damaged indexes are preserved before
restoring the last structurally sound committed index from ledger git history.
Every recovered approval is reverified; valid approvals keep their state and retry
activation as usual. Without good history, recover drafts from `proposal.json`.
An uncorroborated old review is superseded, its observations archived intact, and a
fresh review is allowed.

The writer owns prose/references, not executable deployment. Drafts may not contain
scripts or the scripts block. Draft views strip that block; writes reattach it
byte for byte. The scripts block is excluded
from the prose author's hash; other files participate. The writer separately compares the block to the ledger
and checks every active approval before writing. Installer/user scripts are
never adopted as self-learn scripts. Manual prose must describe the complete
procedure without the helper (a drafting/review obligation, not a string heuristic).
