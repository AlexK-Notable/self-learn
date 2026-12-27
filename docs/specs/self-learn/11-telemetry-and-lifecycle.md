# 11 — The life of a lesson after routing: telemetry, lifecycle, and the facts layer

**Status: RATIFIED 2026-07-15 (user-delegated — "review them yourself and answer the questions you would ask me"; the Q&A is in the README revision log; any answer is user-vetoable, veto = dated register edit). v2 (drafted 2026-07-14; v2 same day after a
four-agent audit — the corpus-coherence and adversarial reviewers
independently confirmed that v1's observation plane violated P6/E-8 and
S-7, its worker emitters violated S-5/E-18, and its §8 no-reopen
certification was false. v2 repairs all confirmed findings; the v1
design survives in shape, corrected in mechanism. Builds land per §7.)**

## 0. Origin

Three findings from the first days of live M1 operation converge here:

1. **E-3 revision (2026-07-14):** the first review session passed on
   throughput and failed on comprehension — remedied for *presentation*
   by the decision-support contract (card registry). This document is
   the same correction applied to *epistemics*: the system recorded
   decisions richly and outcomes not at all.
2. **The follow-up gap:** routing the chezmoi `chezmoi cd` lesson
   surfaced that "resolved" conflates "coverage landed" with "nothing
   left to do" — the planned hook upgrade had nowhere durable to live
   (a resolution-note sentence is the dead-letter pattern E-2 warned
   about).
3. **User direction:** a routed lesson is a *claim*, not a fact-in-
   perpetuity; the system needs hard facts — certainty, iteration
   counts, next steps. And the design must stay multi-machine-safe *by
   construction*, not by merge-conflict handling.

Core principle: **certainty is measured, not declared.** Events, not
scores. One honesty rider (audit v2): where an event can only be
emitted by model discipline rather than code (declined offers, §4.3),
the derived metric is labeled a **lower bound**, never a measurement.

## 1. The three silences (what we don't capture today)

Walking a lesson's real lifecycle — mistake happens → maybe captured →
triaged → compiled → loaded → occasionally *fires* → helps or doesn't →
eventually decays — the current system records the middle (capture
through compile) and discards both ends:

- **The denominator.** We know what was taught, never what *should*
  have been. Declined S-15 offers evaporate; capture rate is
  unmeasurable.
- **The silence after routing.** A rule that silently works and a rule
  that never once mattered both look like "no recurrences" — while both
  pay attention-tax on every load. Dead weight accumulates. (§5 carries
  the audit caveat: observation of fires is lossy, so this silence can
  be *narrowed*, not eliminated.)
- **Capture-time context.** What the incident cost, whether the lesson
  is an environment quirk or general practice (the strongest known
  predictor of behavioral value — six dead fixture candidates), and
  what environment versions it depends on. Cheap to ask while the wound
  is fresh; unreconstructable later.

## 2. Lifecycle after routing

### 2.1 Follow-ups (known-partial at routing time)

Optional structured field on the routing block, written by the
resolution verbs (`route … --follow-up "<action>" --unblocks-on
"<gate>"`):

```yaml
routing:
  destination: skill-md
  follow_up:
    action: upgrade-to-hook
    unblocks_on: M3
    note: "advisory text is the weak form; deterministic guard is the strong form"
```

- The record's status stays terminal — the *lesson* is resolved; the
  follow-up is a planned upgrade. **No new lifecycle status exists or
  is wanted.**
- `status` output gains one line ("N open follow-ups") — **excluded
  from `status --json --fast`** (that path is pinned as a
  pending/-only frontmatter scan under a 500 ms SessionStart budget,
  08 §7.1; follow-ups live in `resolved/`). Full `status` and `report`
  carry it.
- `unblocks_on` is a human-readable gate label, not machine-evaluated;
  "open" simply means not yet cleared. Each milestone's build plan
  gains a pinned first step — **drain the follow-up list** — and
  clearing is owned by the `followup done <id> [--note …]` verb (§2.5).
- First entry: lrn-98d42215 (chezmoi cd), backfilled from its
  resolution note when the field lands.

### 2.2 Recurrences (discovered-partial after routing)

A new capture that matches an **already-routed** lesson is a
*recurrence* — evidence the rule is absent, weak, or only partial.

- **Detection** is machine work (M2: the worker's similarity machinery
  pointed at resolved records; plus origin/id matching). A detection is
  a **suspect** and lives in the observation plane (§4) — the machine
  never writes the record.

  *Amended 2026-09-13 (O-1):* a recurrence suspect is also one of the
  overseer's coverage nudges (`13-hosting-and-separation.md` §3, the
  `overseer/` subtree) — a suspect the human review surface has not yet
  confirmed or dismissed is exactly the kind of "not examined for the
  longest time" signal the overseer's own sampling reads, alongside strata
  never examined, always-loaded lessons with zero fires this week, and
  provisional user-model entries no examination has touched. The nudge is
  information only, never a forced draw — the overseer still chooses its
  own sample (`S-66`).
  *Amended 2026-10-07 (fire credit):* a fire is counted along a
  replacement chain. A lesson replaced by `supersede` or
  `teach --supersedes` starts at zero fires under its new id, so without
  this a rewritten line would draw a false "never fired" nudge and invite a
  wrong retirement. Each surface first applies its own window (the nudge:
  since the overseer's last run; the overseer's catalogue: 30 days), then a
  qualifying fire (§4.3) on any lesson credits every lesson after it, following the old
  record's `superseded_by` forward when it names a record id. A retirement
  (`covered_by:<kind>:<name>`, or the legacy `canon`) names a surface, not
  a lesson, and earns no credit. The walk stops at the chain's end, at an id
  with no record, and on a revisit (`overseer/health.py`,
  `credit_replacement_chains`).
- **Confirmation** is human work: a routed record with suspects
  surfaces in review as a **"not holding" card**: *"Routed <date>.
  Sighted N times since. Revise, escalate, tolerate, or retire?"*
  Confirming runs `confirm-recurrence` (§2.5), which appends to the
  record's `recurrences:` list — append-only, dated, carrying the
  minimal facts (ts, origin) copied out of the event; the `ref` back
  into telemetry is a **courtesy pointer, non-load-bearing** (telemetry
  is cheap truth; the record must stand alone).
- Resolutions: **revise** (supersede with better wording) · **escalate**
  (supersede toward a stronger surface) · **tolerate**
  (`confirm-recurrence --tolerate --note "<why the rule stays>"` — the
  note lands in `recurrences[].note`, NOT `resolution_note`, which
  stays write-once per 02 §2) · **retire** (supersede with nothing) ·
  **dismiss** (`dismiss-suspect <id> --event <nonce> --why <reason>
  [--note …]` — the sighting was never a recurrence: a matcher
  false-positive, not evidence the rule is absent or weak; appends to
  `dismissed_suspects:` (append-only, §3) and the telemetry event
  itself is preserved untouched). Read the suspect's `basis` before
  choosing tolerate vs dismiss: `fire-suspected-violation` (and the
  legacy spelling `fire-violated` on rows written before 2026-09-13) is
  the model's own report that it broke the rule, while `miner-match` and
  `title-token-overlap` are text-similarity heuristics that can fire on
  a lesson nobody actually violated.
- `last_confirmed:` (date) is the flip side — written by the
  `confirm-held` verb (§2.5) whenever a human observes the rule
  working (typically from a "still good?" prompt on old rules in
  review, or ad hoc). Age-since-confirmation, not age-since-capture,
  is the staleness metric.
- **Multi-machine honesty (audit v2):** promotion is a same-file
  mutation of a resolved record. Like every record mutation (and unlike
  record *creation*), it is NOT namespace-protected: two machines
  promoting onto the same record degrade to autosync's standard
  rebase-halt (01 §5). The sentinel serializes within one machine only;
  one-review-host-at-a-time remains operating discipline, with claim
  visibility (§6.5) as the aid, not the guarantee.

### 2.3 The unripe case is already solved

Never-verified lessons (tree-lamp class) are **defer**, unchanged.
Follow-up = done-but-upgradeable; recurrence = done-but-not-holding;
defer = not-done. Three moments, three mechanisms, no limbo status.

### 2.4 Contradiction edges

`links.contradicts: [<lrn-id or canon anchor>]` — first-class,
machine-checkable. Written by the `link contradicts` verb (§2.5),
proposed by the analyst via a structured proposal field: **the proposal
schema gains an optional `contradicts:` list** (audit v2 — the
`already_canon` precedent applies: structured field, never parsed out
of rationale prose; §8 declares this schema addition honestly).

### 2.5 New verbs (pinned — 02 §2's discipline: no unowned mutations)

| Verb | Writes | Commit subject |
|---|---|---|
| `confirm-recurrence <id> --event <ref> [--tolerate --note …]` | `recurrences[]` append (+ optional note) | `self-learn: recurrence confirmed on lrn-<id>` |
| `confirm-held <id> [--note …]` | `last_confirmed` | `self-learn: confirmed holding lrn-<id>` |
| `dismiss-suspect <id> --event <ref> --why <reason> [--note …]` | `dismissed_suspects[]` append | `self-learn: suspect dismissed on lrn-<id>` |
| `link contradicts <id> <target>` | `links.contradicts` append | `self-learn: link lrn-<id> contradicts <target>` |
| `followup done <id> [--note …]` | clears `routing.follow_up` (moves it to a dated `follow_up_done` block); *since 2026-10-31 (S-104, 02 §3a.10.4) a `follow_up_done` whose `done_at` falls on or after the day of the lesson's last decision (a case that placed, moved, rewrote or retired it, or `routed_at`; a history entry, `last_confirmed`, a deferral, a parked case and a `no-action` case do not count) makes it a `premise-moved` input for the steward* | `self-learn: follow-up done on lrn-<id>` |
| `undefer <id> [--note …]` | `status: pending`, clears `deferred_until` (keeps `deferred_count`) *(U-verbs Phase 1, §4.2 — pulled forward from D1's Phase-2 sweep, code gate r1: shipping without a row here left the doc table three verbs short of the code it documents)* | `self-learn: undefer lrn-<id>` |
| `reopen <id> [--note …]` | `status: pending`, displaces `resolution_note` into `history` (event: `resolution`), sweeps stale proposal/merge siblings *(U-verbs Phase 1, §4.2 — pulled forward, code gate r1)* | `self-learn: reopen lrn-<id>` |
| `note <id> --append <text> [--key <token>]` | `notes[]` append *(ANY status — never touches `resolution_note`; U-verbs Phase 1, §4.2 — pulled forward, code gate r1)* | `self-learn: note lrn-<id>` |
| `reroute <id> --dest <target> [--by human|analyst|agent] [--note …]` | `routing` (old block displaced into `history`, event: `routing`) — corrects a wrong routing destination on an already-`routed` record; never `hook`/`new-skill` (U-verbs S-54 §4.5, Phase 2) | `self-learn: reroute lrn-<id> → <target>` |
| `followup add <id> --action <text> [--unblocks-on <gate>] [--note …]` | `routing.follow_up` on a `routed` record (U-verbs S-54 §4.7, Phase 2) | `self-learn: follow-up add lrn-<id>` |
| `reclassify <id> [--kind <kind>] [--type <type>] [--note …]` | `kind` (any status) and/or `type` (`pending`/`deferred` only, re-validates required sections; U-verbs S-54 §4.7, Phase 2) | `self-learn: reclassify lrn-<id>` |
| `premises` *(sheet verb only, no CLI writer in this build; S-104, 02 §3a.10.7)*: `action: set` / `rebaseline` / `restore-region` | `set`: the whole `premises` list, with each `baseline` and `decided_at` the runner records; `rebaseline`: the named premises' `baseline` and `decided_at`; `restore-region`: no record field, the adopted region's compile-record entry and the re-rendered host target | `self-learn: premises <action> lrn-<id>` |
| the `premises` sweep's refresh *(code only, no verb; 02 §3a.10.5 (4))* | the `baseline` of `on_change: refresh` premises | `self-learn: premises refresh lrn-<id> <premise ids>` |
| `telemetry note <kind> [flags]` | **spool only (§4.2) — no repo write, no commit** | — |
| `telemetry flush` | spool → tracked telemetry file (§4.2) | *(none — autosync commits; never part of a verb's surgical commit)* |

All record-writing verbs here: sentinel self-hold + heartbeat, targeted
staging, full-record-file secret scan (P2-7), note → commit body — the
standard resolution-verb sequence.

## 3. Adjudication-plane schema additions (record frontmatter)

All human-owned, verb-written, low-volume, optional (existing records
stay valid). Substance-freeze (S-8/S-12) untouched — metadata class,
same as `superseded_by`.

```yaml
verified: true                    # capture-time grounding grade
verified_how: "repro'd twice on this host"
incident_cost: "an evening"       # free short phrase, captured fresh
generality: environment-specific  # environment-specific | general-practice | uncertain
env:                              # versions PRESENT at capture — an ambient
  swaync: "0.10.2"                #   HINT auto-stamp (code cannot know what a
  model: claude-fable-5           #   lesson is "about"); user-supplied entries
                                  #   WIN and are the only staleness triggers
                                  #   unless the user opts a hint in (else every
                                  #   model bump would flag every lesson)
routing:
  follow_up: {action: …, unblocks_on: …, note: …}
recurrences:
  - {ts: …, origin: …, note: …, ref: …}   # ref = courtesy pointer (§2.2)
dismissed_suspects:
  - {ref: …, ts: …, why: …, origin: …, basis: …, dismissed_at: …}
    # ref REQUIRED here (§4.3 asymmetry with recurrences[]'s courtesy
    # pointer) — a dismissal is a fact about one specific machine claim;
    # without the nonce it clears nothing and means nothing
last_confirmed: 2026-08-02
links:
  contradicts: [lrn-889241d9]
```

Capture-time fields ride `teach` as **optional-but-offered** — and the
in-session `/self-learn:teach` model **may infer cost/generality from
the transcript it holds** and simply confirm them in its summary,
rather than asking; two extra exchanges per capture would violate the
ambient-capture constraint (E-3). Bare-CLI teach prompts for neither
(flags only).

## 4. Observation plane (telemetry) — *v2: spool-and-flush*

### 4.1 Why v2 (the audit findings)

v1 had sessions appending directly to committed files — a per-session
tracked-file write, the exact class P6/E-8 and 02 §2 exclude "by
construction" (autosync would publish mid-session, unscanned), and its
worker emitters violated S-5's pinned write surface. v2 keeps the
plane, fixes the mechanism.

### 4.2 Mechanism: cache spool, verb flush

- **Any process may append events to the SPOOL** —
  `~/.cache/claude-skills/self-learn/spool/<month>.<actor>.jsonl` —
  because the spool is untracked transient state (exactly S-7's
  `~/.cache` class). Single-line JSON, flock on append (same-machine
  concurrent sessions are the common case).
- **Only human-triggered CLI verbs flush** the spool into the tracked
  plane — `.self-learn/telemetry/<month>.<actor>.jsonl` (root bucket,
  committed). Flushing verbs: `teach`, `import`, every resolution verb,
  `report`, worker run-end (kick-chained from teach/import, so still
  inside the human-triggered class), and explicit `telemetry flush`.
  *Amended 2026-11-30 (S-206):* `report --no-flush` is the read-only
  form: it leaves the spool alone, commits nothing, and passes the flush
  outcome `not-attempted` (so the lower-bound caveats that outcome gates
  are set). Every `report --json` carries `telemetry_filing`: `waiting`
  (non-blank lines in the spool), `filed_at` (the newest modification time
  among the tracked plane's files, ISO-8601 UTC, or null; a pull that
  brings another machine's events in moves it too) and `flush_state`. The
  web UI's pages read the report with `--no-flush`. *Amended again
  (S-208):* what waits is filed by the host service, with
  one `telemetry flush` command started when it answers a report read
  (still the human-triggered class: someone is looking at the counts), at
  most once every ten minutes (02 §3a.10b). The web UI starts none.
  **At flush, the §1 secret scan runs over every flushed line — a hit
  holds back that line** (belt-and-suspenders; payloads are ids/enums by
  schema, §4.4). *Amended 2026-09-28 (fail-state audit finding 13):* a hit
  used to refuse the whole flush with the spool intact, so the flagged
  line was refused again on every later flush and no event reached the
  ledger again. The flagged line now moves to the same-named file under
  the cache's `spool-rejected/` (never the ledger), the spool is rewritten
  without it, the flush names it by file, line and rule (never its text),
  and every clean line flushes. Every mutating dispatch — single verb or batch —
  flushes once, through the ONE shared epilogue (`cli._mutating_epilogue`,
  §3.3c) — never per-item inside a batch loop, never skipped for a
  single verb.
- Flushed telemetry files are **never staged by a resolution verb's
  surgical commit** (they would sweep other sessions' lines into a
  pinned per-lesson commit); autosync commits them on its normal cycle.
  During a sentinel-held review, flushed lines simply wait for the
  release — acceptable, telemetry is cheap truth.
- `<actor>` = machine name (team scale: `machine.user`) —
  single-writer per tracked file by construction. Losing a month of
  spool (cache wipe, crash before flush) degrades analytics, never the
  ledger.
- The bucket-discovery glob and `--selftest` **skip
  `.self-learn/telemetry/`** (not records; pinned here so the validator
  never trips on it).
- The M2 worker's `claude -p` analysis pass **never writes telemetry**
  — it holds no write path to the telemetry plane on either backend:
  `--allowedTools` grants read tools only, and the write grant (settings
  file on `cli`, charter on `sdk`) names the worker's exclusive stage and
  nothing else (S-5/E-18 unchanged; `S-32`). *(corrected 2026-08-19,
  U-docs: `--allowedTools` never carried the write surface, and the scope
  is the stage, not `proposals/`. The bullet's claim — the analysis pass
  never writes telemetry — is unaffected and is now enforced by two
  mechanisms instead of one.)* It emits structured suspect/fire candidates as proposal-
  dir artifacts; **CLI harness code** validates them (run-sequence
  step-4 class) and spools the events. Only CLI code appends anywhere
  in this plane.

### 4.3 Event kinds (v1 closed set; extending = version bump)

| kind | emitted by | payload |
|---|---|---|
| `offer-made` / `offer-declined` | the model, via `telemetry note` (spool-only, cache write — permitted per-session) | decline reason: **closed enum** `not-durable \| wrong \| duplicate \| private \| later \| other` — **no free text** (audit v2) |
| `capture` | teach/import (CLI) | source, bucket |
| `card-shown` / `card-decided` | CLI/TUI code paths; tolerated-absent in the slash-review era (prompt-driven surface) | recommendation, decision, overridden: bool, dest-delta |
| `fire` | CLI from miner candidates or occasions (S-263); read by the steward as evidence, never auto-decided — since 2026-09-27 (U3a, `02-schema.md` §3a.8) an unhandled `suspected-violation` fire (legacy `violated`) is a steward INPUT about the routed record it names, decided with `confirm-recurrence` / `dismiss-suspect` on its nonce; before that nothing read it (the 2026-09-26 audit) | **non-textual anchor only: (transcript-id, line-number) or content-hash — never a phrase or span** (audit v2; transcript text is the least-trusted text in the system), confidence, `outcome: suspected-compliance \| suspected-violation \| cannot-tell` (new field, v2 of this kind; `outcome` is the miner's categorical reading, per `12-transcript-miner.md` §1 and §7 — `confidence` is unchanged and continues to carry whatever numeric signal it always did) |
| `recurrence-suspect` | nightly title comparison after mining, manual worker when enabled, or miner digest (S-NEXT-a2) | matched record id, origin id, similarity basis label, optional `moment` (entry UUID), `line_format: newline-v1` on new miner events |
| `staleness-flag` | env sweep (CLI) | component, from-version, to-version |
| `surface-budget` | compilers (CLI, inside verb flow) | target, words, cap, overflow: bool |
| `skill-load` | the nightly miner's skill-load sweep (`skill_loads.py`, S-248), code only, never `telemetry note` | `skill` (the skill directory's name), `session` (the transcript's session id; a subagent's load carries its parent session), `loaded_at` (the transcript row's own time), `how: tool \| command` (the Skill tool, or started without it: a typed `/<name>`), `subagent: bool` — ids, times and enums only |

**Skill loads (2026-12-07, S-248; schema v5).** A lesson placed in a skill
reaches a session only when the session loads the skill, and until this
amendment no load was observed. Claude Code writes one row for both ways a
skill starts: a `user` row marked `isMeta` whose text begins `Base directory
for this skill: <dir>`, carrying a `sourceToolUseID` when the Skill tool
started it. The nightly miner, under its lock and before it walks, reads every
transcript under the transcripts directory (main files and
`<session>/subagents/**/agent-*.jsonl`) from the byte offset its last sweep
reached (`<cache>/skill-loads/state.json`) and spools one `skill-load` per
skill per file, then flushes. It skips a session whose first user turn is
self-learn's own prompt (the miner's M-5 test) and a session in
`miner.skip_sessions`. It was chosen over a hook on the Skill tool because a
hook never sees a typed `/<name>`, needs a `settings.json` entry on every
machine, and cannot look back. The initial look-back covers every transcript
still on disk across as many nights as needed and records the earliest row time
it saw as `observed_since`. Readers
count sessions, not events, so a re-read after a lost cache or a load in both
a session and its subagent counts once. `self-learn report` counts each current lesson under the skill it compiles into
(`new-skill` from any bucket, or `skill-md` and `reference` in that skill's
bucket). For each such skill it prints the placed count, the sessions that loaded it in
30 days, how many ever, and the last load, or "not loaded since <start>"; before
any sweep or load it says the loads are not observed and prints no counts
(`report --json` key `skill_loads`; `state: not-observed` with every count
null). While the initial skill sweep is unfinished, zero counts stay null
and the report shows how many files remain.
The block is also a conditions-feed row (`report.skill_loads`), so the
steward weighs a skill destination with it, and it feeds two overseer health
rows (02 §3a, S-249). *Fix round after the blind review (2026-12-07):* the
sweep skips what it cannot read instead of failing. A transcript row that does
not parse or read back as a load (malformed JSON, or nested deep enough to raise
`RecursionError`) is skipped and the offset still moves past it, and a damaged
entry in the cache's `files` map (not a mapping, an offset that is not a
number, a `skills` value that is not a list of names) reads as a file not read
yet; the state is then saved as usual. Before, one such row or entry raised out
of the sweep, the state was never saved, and the same failure repeated every
night.

**Rule delivery (2026-12-24).** The same nightly pass records local
evidence in `<cache>/skill-loads/rule-evidence.sqlite3`. This is a rebuildable
cache, with no new tracked telemetry kind. The first pass covers the retained
transcripts even on a machine that already swept skills. It processes
only complete lines. Each night gives the look-back 300 seconds, newest
files first by modification time. It checkpoints small batches of files
and resumes unfinished history from the last saved byte. New appends have
their own cursor and run outside this budget, even for a file whose earlier
bytes are pending. The log and `rule-use` give completion and files left.
Confirmed SQLite corruption or missing tables trigger a logged rebuild
from retained transcripts. A busy database stays intact for a later run.
The evidence offsets and observations commit together. A retry cannot count
a warning twice. A shorter file replaces its own contribution. Removing a
transcript does not erase a recorded observation, but losing the cache limits
the next backfill to the files that remain.

One row per session and lesson id holds dated deliveries, including repeats
so a window can cut through a resumed session. Subagents count under their
parent. The stored evidence contains ids, hashed file keys, times, counts
and ways of delivery, never transcript text. Count the lesson marker at the
end of its own line in `instructions.files` (except AutoMem), `nested_memory`
or the actual text of a skill load as `start`, `on_demand` or `skill`.
Count a self-learn warning in `hook_additional_context` as `warned`, and a
self-learn PreToolUse hook error in a failed tool result as `blocked`.
A guard reporting that it is failing closed counts only toward the run's
`guard_errors`, never as a delivery or block.
Reaching a session says nothing about whether the agent paid attention.

These rows are internal to Claude Code. A missing or unreadable inventory
or a malformed row makes that session's presence unknown. An understood
inventory with no lessons gives an empty set. The run log counts files with
inventories, malformed rows, changed sessions not observed and lesson/session
rows written. Other sessions and the skill event stream still proceed.
Every recognised delivery contributes to window counts, including those
in incomplete sessions. For a rule with no delivery, a zero requires a
finished look-back and at least one session with complete coverage in the
window. Otherwise the count is null. A session with unread history cannot
establish absence.

**Occasions (S-263, schema version 6).** The CLI writes one `fire`
per routed lesson and situation. An existing spooled or tracked fire for the
same `record` and either the same `origin` or the same `moment` counts,
including a miner fire. A retry after a crash uses the same test. The origin
names the parent session and physical line, including the relative subagent
filename for a subagent. The event carries `line_format: newline-v1`, the
entry UUID as `moment` when available, and the line's own time as
`occurred_at`. The envelope's `ts` is the time of filing.

`found_by` is `reader` or `search`. `checked` says whether a second reader
checked the finding. The `result` of `followed` gives an `outcome` of
`suspected-compliance`, `ignored` and `problem` give `suspected-violation`,
and `unclear` gives `cannot-tell`. Older and miner events may lack these
occasion fields. The reader's description and the piece stay in the cache.

For an occasion, `presence` concerns only the cited file through that moment.
A prior delivery gives `present`. A warning or block answering the cited
tool call also counts, even when recorded later. For a warning or block
without a known call time, a delivery up to 20 minutes later leaves the
answer unknown. Absence requires a sweep through the cited second.
Incomplete evidence or an unseen
reference gives `unknown`. With a known inventory, a silent hook gives
`unknown` and `hook_silent: true` (omit the field otherwise). Any other
lesson missing from a known inventory gives `absent`.

**Presence at a miner rule check.** A miner `fire` carries `presence` from the
situation's parent session when the event is spooled. In a known inventory
a recorded id gives `present`. A missing id gives `unknown` for a hook or
reference and `absent` otherwise. Missing or incomplete coverage also
gives `unknown`. This field records session-wide delivery, which
can occur after the action. The reader's outcome remains a separate opinion.
The `rule-use` read credits only present checks (02, `rule-use`).

**Credit in unattended decisions.** The always-loaded word budget, catalogue,
zero-fire nudges and skill-load join exclude only fires
with a stored `presence` of `absent`, before any replacement credit.
Unknown presence and older events without the field still count. The
steward can review suspected violations regardless of presence.

**What reads an occasion** *(S-263)*. An occasion is a `fire` with a
`result`. The four readers above count it like any other fire, so a lesson
the miner never judged can now count as met, with `ts` the time the event was
filed. `judged` in `rule-use` leaves occasions out, and the `occasions` block
counts nothing else. The miner never writes a second fire for a moment that
has one. The steward gets occasions only through the state they add up to (02
§3a.8), never one by one. A lesson that did not come up is never moved,
reworded or retired for that. The word budget is the one reader that still
ranks by how often a line was met, and only to choose among lines once the
file is over its budget (S-147).

**Transcript event positions (2026-10-24).** The `fire` payload also carries
optional `moment` (entry UUID) and `line_format: newline-v1`. Session landing
writes `moment` when the cited entry has a UUID. All four miner event paths
write `line_format`: session landing, digest fire, digest recurrence-suspect,
and the legacy-fire-to-suspect bridge. A supplied `moment` is authoritative;
without it, `newline-v1` means an LF-numbered origin. An event with neither
field is an old `splitlines()` position. Miner landing and the steward's
fire pack share the event-origin index, which translates old positions in
transcripts whose counts differ before resolving them. Read-time translation
does not rewrite events (doc 12 Phase 0; doc 02 §3a.8).

*Amended 2026-09-13 (steward build, U6):* this is the version bump this
section's own heading requires. `schema_version` for the `fire` kind
increments. Rows written before this amendment carry the two-value
`outcome: complied\|violated` (the miner wrote it from the day fires
existed; the pre-U6 fires loop passed no `confidence`) and are mapped on
read to `suspected-compliance\|suspected-violation`; any event without an
`outcome` field at all reads as `outcome: cannot-tell`, and a `confidence`
value, where present, is read exactly as it always was by whatever code
already consumes it. The
rename matters because a fire was never a verdict: it is the miner's
observation that a routed rule's trigger situation occurred; whether the
situation was actually complied with or violated is exactly the judgment
call `12-transcript-miner.md` §7 M-1 reserves — previously to the human,
now also to the steward (`03-decisions.md` S-29 as amended) — never to the
miner itself.

**Honesty pins (audit v2):** the offer denominator is **model-emitted,
best-effort** — accepted offers get a code-emitted `capture` event
(teach runs), but declined offers depend on the model invoking
`telemetry note`, whose compliance is itself unmeasured and biased
against the quantity it measures. `report` MUST therefore label capture
rate a **lower bound**. This requires one clause appended to the S-15
offer line (a verbatim-pinned spec edit, declared in §8): *"…offer once
and briefly to capture it (self-learn teach); if declined, log it:
`self-learn telemetry note offer-declined [--reason <enum>]`."*

**The offer ledger after silent capture (amended 2026-11-01,
S-127).** The user's answer 9 of the attention round: "no,
capturing a lesson should happen quietly in the background." Since
2026-10-31 an agent composes and captures with `self-learn teach` and
reports the id in one line only if the user is mid-conversation about it:
no offer, no confirmation. No surface tells an agent to make an offer or
to log a decline (`SKILL.md`, `commands/teach.md`, the plugin README's S-15
capture line, `routing-doctrine.md`, the hooks), so `offer-made` and
`offer-declined` are no longer emitted. The kinds and the `telemetry note`
verb stay, for the events already in the ledger. `report`'s offer-ledger
section says "silent capture since 2026-10-31; offers are no longer
made", prints the `capture` count, and prints the declines only when
some were logged before then, still labeled a lower bound and the capture
rate an optimistic ceiling. The `report --json` keys are unchanged.

### 4.4 Content discipline

Events carry ids, enums, versions, hashes, counts — **never lesson body
text, quotes, transcript spans, or free text** (the one free-ish field,
decline reason, is an enum). The scan-at-flush (§4.2) enforces the
class; the schema makes violations structurally awkward first.

*Amended 2026-09-13 (S-65):* this is the telemetry plane's own version of
the rule `02-schema.md` §3a states for the ledger's free-text files —
`<ledger>/cases/**`, `user-statements.jsonl`, `user-model.md`,
`overseer/**` are the *only* places outside this plane's own enum
discipline where prose is permitted, and even there, `overseer/**`'s
report content stays ids and counts, never lesson bodies (§3a.1 rule 2 as
amended).

## 5. Derived plane (index + report)

Disposable SQLite at `~/.cache/claude-skills/self-learn/index.db`;
never committed; keyed to (git HEAD, telemetry high-water marks,
schema_version); any reader rebuilds on mismatch; schema change =
version bump + rebuild, never migrations. Ingests record files, git
history (`transitions`), telemetry, and worker-mined candidates.
Tables: `records`, `transitions`, `events`, `fires`, `offers`, `edges`
(supersedes/contradicts/cluster), `surfaces`, + FTS5 over
trigger/instruction/fact text. (§7 sequencing note: `report` v1 may
walk files directly; the index becomes its engine at M2 — this is the
one deliberate divergence from "report always builds the index".)

`report` answers at minimum: routed per bucket · supersede rate ·
recurrence-flagged rules · open follow-ups · iteration depth ·
**capture rate (labeled lower-bound, §4.3)** · **no-observed-fires
candidate list** (audit v2: NOT "dead weight" — a silently-working rule
often fires without a trace; observation is lossy, the list nominates
candidates for the human `confirm-held`/demote judgment, never
auto-retirement; the miner must run within the transcript-retention
window or fires undercount further) · ROI proxy (incident_cost buckets
on fired lessons) · analyst calibration (override rate) · staleness
queue (user-pinned env moved; last_confirmed old) · contradiction queue
· deferred aging.

*S-246 (2026-12-07):* where live rules load. `report --json` keeps
`destinations` (the raw routing destination, which lumps the user's own
`CLAUDE.md`, path-scoped rules files and every project's file under
`claude-md`) and adds `placements`, the live routed lessons per
`always_loaded.PLACEMENT_CLASSES` class (`always`: the user's `CLAUDE.md`,
every session; `rules`: a path-scoped rules file; `project`: a project's
`CLAUDE.md` or `CLAUDE.local.md`; `hook`; `new-skill`: a skill self-learn
wrote; `skill-md`: a skill it appends to; `reference`; `other`), and
`placements_recent` for the last 30 days (`placement_counts`): `placed` per
class, counting every routing block whose `routed_at` falls in the window
(the current one and each one a re-route displaced into `history`), and
`left_always`, one count per lesson that left the user's `CLAUDE.md` in the
window and is not back in it: `moved` per class it went to (a displaced
`always` routing block, or a `replace` whose new lesson is placed elsewhere
or not yet placed), `retired`, `rejected` (removals read from the run
manifests' `attention_effects`, so a removal a person made by hand at the
CLI, which records no time on the lesson, is not counted). The text report
prints the split in place of the "by destination" line, and a "last 30
days" line; `routed_live` rows carry `variant` and `rules_topic`. The web
UI's Health page shows both lines from these keys and names a rule in a
rules file as that file, never as "Your instructions".

**Configuration and delivery (2026-12-24).** The `surface_reach` block
keeps its configuration counts and row states. Each row also gives
`observed_sessions`, the number of distinct local parent sessions with
delivery of that id in the last 30 days (`REACH_WINDOW_DAYS`, rolling UTC).
Use §4.3's coverage rule for zero. Unknown coverage and silent hooks
give null. A configured, reachable rule has a `delivery_gap` only when
its current `routing.routed_at` predates the window and the count is zero.
This can happen simply because no one worked in the relevant project.

`observation` gives `window_days` and counts of rules with positive
delivery (`seen`), zero delivery (`none`) and unknown delivery (`unknown`).
`gaps` counts the subset of `none` with a delivery gap. Alongside the zero
count, `observed_sessions` and `unobserved_sessions` show how many dated
sessions had readable inventories and how many lacked coverage. The text report
and health check distinguish those observations from reach by configuration.
The health check names the affected ids. Only configuration determines its
exit status and the placement premise.

**Event ordering (audit v2 — replaces v1's ancestry rule):** "before/
after routing" is decided by **event `ts` vs `routing.routed_at`**
(day-granularity decisions tolerate clock skew). Git ancestry is NOT a
usable order proxy here: rebase-based autosync rewrites commits on top
of whatever arrived first, so ancestry is retroactively unstable and
systematically after-biased. Ancestry serves only as a knowledge bound
(a worker that matched against a resolved record necessarily had the
routing commit locally). Cross-machine order remains partial; `report`
says so.

## 6. Multi-machine posture (standing design principles)

1. **Solve concurrency in the namespace, not the merge** — for
   *creation and append*: create-only record files, actor-scoped
   telemetry, spool-per-actor. **Record *mutation* is the honest
   exception** (audit v2): promotion, confirm-held, links — same-file
   writes that degrade to the standard rebase-halt cross-machine, held
   rare by one-review-host discipline. CRDT-shaped convergence where
   the namespace can give it; declared degradation where it can't.
2. **Two planes, one-way flow, code-only appends.** Sessions and
   workers write the spool (cache); human-triggered verbs flush to the
   tracked plane; humans alone mutate records; the worker's model pass
   writes proposals only. Promotion (suspect → confirmed) is always a
   human verb inside a sentinel-held session.
3. **Derived artifacts are regenerated, never merged.** The index
   rebuilds; managed-section conflicts are in principle resolvable by
   recompiling from the union of records — recompile-on-conflict is
   DESIGNED-NOT-BUILT; rebase-halt stands at current scale.
4. **Order from timestamps at decision granularity; ancestry as a
   knowledge bound only** (§5 — v1's ancestry-primary rule was
   falsified under rebase-based sync).
5. **Same-machine concurrency is the common case** — spool appends are
   single-line + flock. The irreducible conflict (two humans, one
   record) is answered by visibility (claim events, status strip), not
   merging.

## 7. Sequencing

- **Now (M1-era, small):** §3 schema fields + validator; follow-up flag
  + `followup done`; spool library + `telemetry note` (offer ledger)
  + flush-in-verbs; S-15 offer-line clause (chezmoi flow); `report` v1
  (file-walking); backfill lrn-98d42215.
- **M2 riders:** worker suspect/fire candidates through CLI validation;
  not-holding cards + `confirm-recurrence`/`confirm-held`/`link
  contradicts`; proposal `contradicts:` field; index as report's engine
  + FTS; analyst calibration; miner-within-retention pin.
- **Later:** recompile-on-conflict handler; actor-scoping widening;
  staleness sweeps wired to package-manager logs.

## 8. Register touch-points (v2 — the honest list)

v1 certified "no settled decision reopens"; the audit falsified that.
The v2 list, for ratification:

| Pin | Status under v2 |
|---|---|
| **P6 / E-8 (never per-session tracked writes)** | **Letter preserved by the spool**: sessions write `~/.cache` only; every tracked write remains human-triggered (flush inside verbs). No reopen needed — but this row exists because v1 violated it. |
| **S-7 (storage taxonomy)** | **Dated amendment required at ratification**: `.self-learn/telemetry/` is a declared third storage class — committed, append-only, actor-scoped, verb-flushed observation files (neither record-per-file nor cache-transient). Argument: single-writer filenames + human-triggered flushes keep both E-8 halves (no storm, no unreviewed publication — flush is scanned). |
| **S-5 / E-18 (worker write surface)** | **Unchanged** — pinned here: the model pass writes proposals only; telemetry appends are CLI-harness code. |
| **S-15 (offer line, verbatim-pinned in 08 §1)** | **Dated pin edit required**: the line gains the decline-logging clause quoted in §4.3. Offer *semantics* unchanged. |
| **02 §1 (proposal schema)** | Gains optional `contradicts:` (structured-not-prose precedent: `already_canon`). Beyond the card contract's `card:`, this is the only addition. |
| **02 §2 (mutation rules / write-once resolution_note)** | New verbs (§2.5) extend the *verb set* with pinned commits; `resolution_note` stays write-once (tolerate notes live in `recurrences[].note`). |
| **08 §7.1 (`status --json --fast`)** | Unchanged — follow-up counts excluded from the fast path (§2.1). |
| **S-8/S-12 (substance freeze), P2-4, P2-7/P2-8** | Untouched; scan surface *narrows* if anything (scan-at-flush adds a check; no new free text anywhere). |
| **No new lifecycle status** | Reaffirmed. |
