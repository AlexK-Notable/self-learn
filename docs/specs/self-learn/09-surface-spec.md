# 09 — Adjudication surface: full design spec (G-3, web revision)

*Rewritten 2026-07-12 in the post-correction /goal cycle. This revision
supersedes the Textual-TUI revision of this document (git history
through `1ce408c`; renamed from `09-tui-spec.md`). The platform was
re-decided from a holistic problem-space map with the user's values
routed first and binding:
`research/2026-07-12-adjudication-surface-problem-space.md` §6 —
**V1 platform = localhost server-rendered web app; V2 the residency
requirement is ambient presence in ANY dedicated window (terminal
residency is not part of the product); V3 pane engine default = Agent
SDK; V4 standing weighting = DX & agent leverage.** Grounding:
`research/2026-07-12-tui-vs-web-dx-study.md`,
`research/2026-07-12-sdk-auth-empirical-test.md`,
`research/2026-07-12-sdk-pane-probes.md` (SDK streaming +
`canUseTool`, run before these pins froze),
`research/2026-07-12-tui-environment-grounding.md` (host facts).
**Every substrate pin that closed a gate finding in the TUI revision
(P1-x/P2-x/P3-x citations below) is carried forward deliberately** —
those findings were about adjudication semantics, not the view layer.*

**Authority.** This document is the **design authority for the G-3
adjudication surface**, sitting beside 00–07 in the corpus family:

- `07-review-ui.md` remains the vision record; this spec refines it.
  Where this spec details something 07 only sketched, this spec wins.
  Where this spec *changes* a 07 position, the change lands as a dated
  amendment in 07 itself (nothing wins silently) — §10.
- The six don't-subvert contracts (07 §4), P1/P2/P9,
  CLI-owns-all-resolution-mechanics, and the pane agent having no path
  to `route` are **invariants** here; every mechanism below is designed
  inside them.
- `08-build-plan.md` remains execution authority for M1–M3 and owner of
  the shared pins (`--json` shapes, `events.jsonl`, sentinel,
  routing-doctrine single-sourcing, `proposal validate`, `--no-push`).
  The surface **consumes, never redefines** those pins; extensions land
  as dated 08 edits per 08 §9 — never as a 09-local override.
- `10-surface-build-plan.md` is the execution authority for building
  what this spec designs. On conflict between 09 and 10, **09 wins and
  the conflict is a finding**.
- **The build itself stays gated on G-3's trigger** (M2 shipped, worker
  proven). This spec exists so the gate opens onto a plan, not onto a
  design conversation.

---

## 1. Interaction model

Everything in 07 §1 stands: attend-at-convenience, ambient informative
notifications carrying event + aggregate, deep-link to the decision,
ignoring costs nothing. This section pins the mechanics.

- **A dedicated window, keyboard-first, modal-free.** The surface is a
  server-rendered web app on 127.0.0.1 (§3). Its standing presentation
  is a **chromeless browser app window**
  (`--app=http://127.0.0.1:<port>/` with a stable window class) pinned
  by a Hyprland window rule *(the rule is optional polish — the
  presentation degrades gracefully without it; snippet documented as
  a manual step at 10 U10 — X-10, 2026-07-13)* — the dedicated-window
  feel the vision wanted, per the user's binding V2: ambient presence
  + instant attend, in *any* dedicated window. (Mechanism verified live 2026-07-12,
  phase-A reviewer: `chromium --app=… --class=self-learn-ui-test`
  under Hyprland 0.55.4 yields a native-Wayland window with that
  app_id, `xwayland: false` — `hyprctl dispatch focuswindow class:…`
  matches. Chromium-family only; Firefox has no `--app` equivalent
  and takes the plain-tab degradation, §5.) A plain browser tab works identically
  (degradation, §5); the server neither knows nor cares.
  *(Amended 2026-07-17 — T-D live trial: the 2026-07-12 verification
  holds only for a FRESH chromium. When chromium is already running —
  the common case — an `--app` window is created by the existing
  process, which derives the Wayland app_id from the URL
  (`chrome-<host>__…-Default`) and IGNORES `--class`; a dedicated
  `--user-data-dir` does not change this. So class-only window matching
  is unreliable. `self-learn-ui-open` therefore matches an existing UI
  window by the stable page-TITLE prefix "self-learn — " as well as the
  class (X-3 amended, 10 §1). Residual: focusing an existing window
  cannot re-navigate it to a different record, so cross-record
  deep-links still open a new window — the §5 "new window each time"
  degradation, now scoped to that case. The deep-link primary chain —
  notify → click → dedicated window on the correct record — is
  unaffected and was live-confirmed.)*
- **Keyboard accelerators, single keys only.** `j`/`k` (and arrows)
  move within a list, `Enter`/`l` drill in, `Esc`/`h` go up a level,
  action keys per below. *(Amended 2026-07-17, user-directed remap —
  feedback session: the layout recenters on gaming controls, not vim:
  `w`/`s` (and `↑`/`↓`) move within a list, `Enter`/`d`/`→` drill in,
  `Esc`/`a`/`←` go up a level. Navigation taking `a`/`d` evicted the
  approve/deny bindings — see the action-keys bullet's amendment.
  Everything else in this bullet — single keys, one-source keymap
  table, inert-in-inputs, no chords — unchanged.)* Implemented as a small vendored `app.js`
  keydown handler (~40 lines) driven by a keymap table the server
  renders as JSON — one source of truth (10 §1). Keys are inert while
  focus is in a text input (the standard Gmail/Linear rule). **No
  Ctrl/Alt chords, ever** — the browser owns Ctrl+W/T/N/L and the
  Ctrl+W tab-close hazard is designed out by never training the hand
  toward chords. Install notes cover the Vimium-class-extension
  localhost exclusion (10 §1). A persistent footer shows the live
  keymap; `?` overlays the full reference. *(Amended 2026-07-19 — F5-3,
  feedback round 5, U19 §1.1: this line previously read "a layer, not a
  modal — any action key acts immediately from it", which the shipped
  overlay never honored — Escape fell through to the interrupt/up
  binding and silently cancelled a running Iterate. Corrected doctrine:
  **a layer, not a modal — any key dismisses it and does nothing else;
  keys act on the page only while the overlay is closed.** `?` keeps its
  toggle semantics as a special case of this rule.)* *(Amended 2026-07-18 — U16/§11
  Y-19 item 3, survey P1a: on EVERY list screen, the first actionable
  row carries the `.selected` cursor from load — not only after the
  first `w`/`s` press — and the content region is guaranteed
  programmatic focus on load and after every queue-walk hop, so the key
  contract above is live without a prior click. Both are presentational
  only: no staleness surface, files remain truth, nothing here changes
  what a key DOES, only when it starts working. The mechanism must never
  steal focus from a live pane's send input or fight the U14 armed-bar/
  error-strip focus behaviors — see §11 Y-19 for the full guard.)*
- **Three screens, one stack, URLs as state**: Front `/` → Bucket
  `/bucket/<scope>/<name>` → Detail `/record/<id>`. The browser's
  back/forward IS the stack walk; `Esc`/`a`/`←` navigate up
  programmatically *(keys per the 2026-07-17 remap amendment above)*. A deep-link lands directly on Detail with the
  stack derivable from the URL, so up-navigation still walks sensibly.
- **Action keys on Detail** (also usable on a Bucket row): `a` approve
  (route), `d` deny (reject), `i` iterate (agent pane), `f` defer, `g`
  graduate (always available; highlighted when the proposal flags
  already-canon — §2.3), `o` override destination, `n` attach/edit a
  resolution note. *(Amended 2026-07-17, same remap: `e` approve
  (games' "use/interact" key), `x` deny — `a`/`d` now navigate.
  `i`/`f`/`g`/`o`/`n` and the holding/pane keys unchanged. Keymap
  invariant made explicit by the remap: app.js dispatches on first
  key match with no context filter, so every key is globally unique
  across the table — pinned by test.)* *(Amended 2026-07-17, item 7 —
  §11 Y-13: `p` opens the bucket-context pane on the Bucket page
  (§4.5), and `y` arms a WAITING pane proposal bar (§4.5's rework —
  the proposal's own consent keystroke; Enter then confirms per the
  standard armed contract). Both were unbound, so the
  global-uniqueness invariant holds. On Detail the pane remains `i` —
  one pane vocabulary, two contexts.)*
- **Arm-then-confirm, never modal-confirm** (carried): a resolution
  key **arms** the action bar — it shows exactly what will run (verb,
  id, destination, note present/absent) and `Enter` executes (a POST),
  any other key disarms. One extra keystroke, zero dialogs. Rationale
  unchanged: `route` compiles + commits + pushes — a mis-keyed
  single-stroke apply would demand supersession to unwind.
- **Flow after resolution**: the response swaps in the next pending
  record in the bucket (queue-clearing rhythm); if the bucket empties,
  return to Front with a one-line "bucket clear" banner. (Carried,
  P3-9.)
- **Notes** (`n`): an inline single-line input in the action bar
  (multi-line paste accepted); submitted with the armed verb as
  `--note`. The deny arm-state displays a gentle `n to say why` hint
  when no note is attached — hint only, never a gate (07: informative,
  not demanding).
- **Leaving**: close the window. The server is a `systemd --user`
  service and keeps running (it holds no state that isn't a file — §3);
  the notification → deep-link path reopens the window in one click.

## 2. Surfaces

**S-294, 2026-12-26.** With `worker.enabled` off, Home names the
retirement and the setting that restores drafting. It omits the run
button, overdue alert and missing-suggestion column. A direct kick
request is refused. If someone clicks Run now on a page left open
across the switch, Home reloads with the explanation and without the
button. Each drafting control in Settings explains that it applies only
when drafting is enabled. A lesson with no saved suggestion has no implied
wait. Existing proposals and manual review remain available. Worker
controls and freshness indicators below apply when drafting is enabled.

### 2.1 Front page — the bucket walk

*Amended 2026-11-01 (S-136, humane lane 1; proposal
`misc/build-2026-11-01/humane/proposal.md` §2, §3, §10). The page is
now called **Home**, and every page shares one header:*

- **One header for every page** (`base.html`): the places, in this
  order, *Home · Inbox · Weekly report · Health · Settings*, with the
  current one marked (`aria-current`); and on the right **one line
  about the jobs**: "All jobs ran on time · last overnight read <age>",
  or, when a job is late or failed, that job named in words ("The
  overnight read has not run for 3 days", "Drafting suggestions is
  behind", "The last overnight read failed", "The weekly check is
  overdue", "The weekly check is on hold", "The nightly review is on
  hold", "The nightly review is behind", "Job status could not be
  read"), amber with a "!" mark,
  never colour alone (Y-10). Late means the CLI's own verdict: the
  miner's `stale`, the worker's own escalation threshold, a failed last
  run, a weekly check whose `overseer_last_run` is more than eight days
  old (`overseer_next` always names a coming run, so it never shows a
  missed one) or whose `overseer_next` is `held: <cause>`, never one that
  `host-state` reports switched off, or the
  steward's own `steward_hold` / `steward_stale` (which `status --json`
  carries, from the same `steward.nudge_fields` as `status --fast`); a
  failed run is also marked on that job's own row. When nothing is late
  but the overnight read has never run, the line says "The overnight
  read has not run yet" with a neutral mark, never "All jobs ran on
  time". Home renders the line inline; every
  other page fetches it after load (`GET /header/jobs`, cached for 30
  seconds per server), so no page waits on `status --json` for it.
  These after-load header reads (`data-background-read`) never hold a
  key back: a key pressed while one is in flight acts at once. Home
  reads the inbox once: the "Needs your answer" tile's response also
  fills the header's "Inbox (N)" link out of band. A
  page no longer draws its own strip; a page one level below a place
  (a record) adds a "where you are" line (*Home › <place> › this
  lesson*), the record's id on hover only. The `up` key (Esc) keeps
  its targets: the Home link on a bucket page and on Health, the place
  link on a record's page, none on Home.
- **Home, top to bottom:** four **tiles** (Needs your answer, from the
  inbox reader's `counts.needs_you` fetched after load, `GET
  /home/needs-you`; Lessons to decide; Rules seen again; Follow-ups),
  each a keyboard row that jumps to its section, greyed at zero; the
  **charts** (S-137, a partial reading `report --json`'s
  `series`); **Lessons to decide**, each titled by its own trigger or
  fact, with its place, where it came from and whether a suggestion
  exists; **Rules seen again** (was "Is it holding?", Y-4), each titled
  by the rule's own words (`report --json` suspect/routed `title`),
  with where it is placed, how long ago, and why it was seen again, its
  four choices (t/c/g/k), note, reason and "covered by" folded behind
  one **Decide…** button; a key acting inside a closed fold opens it
  first, and the armed bar is scrolled into view once it lands, so it
  is always wholly on screen; a lesson's suggested destination is worded
  as its bucket row arms it (scope correction, a "wait" recommendation:
  "no place chosen yet"); **Follow-ups** (Y-6);
  **Where lessons live** (below); **Jobs**: the overnight read, drafting
  suggestions, the nightly review and the weekly check, each with its
  last run and result in a sentence, a **Run now** button for the two
  that have one (the miner's and the worker's former Force-run), the
  miner's run list (one date style, "Sat 31 Oct") and near-misses
  (Y-24) under the overnight read, and the sentinel state in words.
- **Where lessons live** replaces the all-buckets table: only places
  with something waiting or left for later are rows (and keyboard
  rows), named by the CLI's `label` with their `path`, sorted
  oldest-waiting first, columns Waiting / Left for later / No suggestion
  yet / In use (`report --json` bucket `counts.routed`) / Oldest
  waiting, still sortable by header. Every other place folds under "N
  more places with nothing waiting", and inside that, places whose
  folder no longer exists (`path_exists: false`) fold apart. A gone
  folder that still holds waiting work is never folded. Folded rows
  carry no `data-row`, like the bucket page's archive. Below 720 px
  the table reflows: each place is a block with its counts labelled
  inline, no column hidden behind a sideways scroll. Labels are resolved
  over every bucket at once, on Home and on a bucket or record page
  alike, so two projects sharing a folder name read by their `~` path
  on both.
- Bucket and record pages *(§10 of the proposal)*: a bucket page is
  headed by its place's name and says "Nothing is waiting here." when
  it is empty, with how many rules from there are in use and how many
  were later replaced or retired (`report --json`'s per-bucket
  `counts.superseded`, from the one report read the page makes); a record with no suggestion yet says "No suggestion yet.
  Press `i` to ask for one now." once (the key drawn as a key cap), its
  Approve stays available but is not the primary button, its Iterate
  button reads "Ask for a suggestion (i)", and its destination reads
  "not suggested yet"; a decided record's heading is its rule in
  sentence case, not repeated as a Trigger/Fact section below it;
  sighting counts read "1 sighting" / "2 sightings".

*The bullets below are the original 2026-07 text; where they describe
the bucket table's columns or the status strip, the amendment above
governs.*

- A table of buckets with pending learnings: bucket name, scope
  (skill/project/user), pending count, oldest pending age, unanalyzed
  count (records with no *usable* analysis — the worker's own
  eligibility predicate: no schema-valid proposal, or hash-stale;
  pinned in 08 §1, one shared function — P2-4). Sorted oldest-first
  (queue health is age, not size — 04's time-to-triage metric).
- A **status strip**: worker last-run age, staleness alarm (worker
  overdue per its escalation pins), total pending, sentinel state if
  live (someone is mid-apply somewhere), **miner last-run age +
  staleness and open-follow-ups count (added 2026-07-17 — §11
  Y-5/Y-6)**. Data: `status --json` and `mine status --json` plus the
  sentinel file's mtime read directly (read-only). No run *result*
  renders here — `worker_last_run` is the only pinned worker field and
  failed runs deliberately never touch it (08 T13); run forensics stay
  in `worker.log` (P1-7); miner run rows render on the miner section
  (Y-5), not the strip.
- Data source: `self-learn status --json` and `list --json` (08 §1
  pinned shapes, including the G-3 hardening fields already landed:
  `unanalyzed`, `proposal_fresh`, `destination`, `already_canon`,
  `--include-deferred`). The Front page never walks the ledger itself;
  a missing field is a dated 08 §1 edit, never server-side derivation.
- **Worker Force-run** *(added 2026-07-18 — U16/§11 Y-19 item 2, survey
  P2a)*: a button beside the worker's status-strip line, the missing
  symmetric affordance to the miner's own Force-run (§2.1's status strip
  already carries the miner's; the worker — the M2 proposal drafter, the
  thing the whole surface exists to adjudicate — had none). Same
  no-arm-then-confirm pattern as the miner's (idempotent-by-construction
  trigger, not a resolution verb): one click POSTs `self-learn worker
  kick`, forces a front-scope refresh, redirects back to Front. `worker
  kick` is NOT `worker run` — per 08 §7.1 it touches `worker.dirty`,
  takes `worker.spawn.lock`, and `setsid`-spawns the real analysis pass
  DETACHED before returning, so this request's in-flight window is the
  kick's own short runtime, never the whole coalesce+analysis pass —
  Y-14's idle-exit posture is respected by construction (the detached
  worker can keep running, and the server can still idle-exit, after
  this request completes). Double-click safety is the CLI's own
  flock/`worker.window` absorption (`spawned` \| `absorbed-window` \|
  `absorbed-race` \| `disabled`), not a client-side guard — mirroring
  the miner's button, which carries none either.

### 2.2 Bucket page — grouped pending

- Records grouped by **proposed destination** — `proposal.destination`,
  02 §1's pinned enum (`skill-md | claude-md | reference | new-skill |
  hook`; headers are display labels, not a second vocabulary) — plus
  two synthetic groups: **"no analysis yet"** and **clusters**. (The
  group's display label is deliberately NOT "unanalyzed" — W-6,
  2026-07-12: the Front page's `unanalyzed` *count* uses the worker
  eligibility predicate, a different measure; distinct labels keep a
  future maintainer from conflating them.) Group
  precedence carried verbatim (P2-9): a record with *any* proposal file
  rows under its `destination` group — hash-stale ones carry the stale
  badge there — so the **"no analysis yet" group holds only records
  with no proposal file at all**; the Front page's `unanalyzed`
  *count* keeps the worker's eligibility predicate (a different
  measure, documented as such; distinct display labels per W-6).
  Groups render as sections, not tabs — one scroll.
- Row *(order amended 2026-07-17 — §11 Y-9, the human-language-first
  rule)*: **the human line leads** — the proposal's leading card
  section when a proposal exists, else the title (first Trigger/Fact
  line, same derivation as `list --json .title`); then age, sightings
  count, a "mined" provenance badge when `source` is `session` (§11
  Y-5), deferred badge when `deferred_until` is future (dimmed at the
  bottom; fetched via `list --json --include-deferred`), already-canon
  flag when `proposal.already_canon` is set (the structured field,
  P1-2 — never parsed from rationale prose, 07 §4 contract 2). The
  `lrn-…` id renders as trailing metadata, never as the row's label.
- **Cluster rows** (merge-proposals): one row per cluster showing
  member count and the suggested survivor; expanding (`Enter`) lists
  members inline (an htmx partial swap); the survivor choice is a
  selection within the expanded view; approve arms
  `route <survivor> --collapse <cluster-id>` (08 §7 pin, consumed
  verbatim).
- **Bucket pane** *(added 2026-07-17, item 7 — §11 Y-13)*: `p` splits
  the Bucket page exactly as `i` splits Detail (§2.4's layout,
  generalized): left = the grouped record list (live), right = the
  agent pane (§4) started with **bucket context** (§4.5's context
  pin). The bucket session answers questions about the queue and may
  propose resolutions on any record in the bucket via the §4.5
  proposal tool; it holds **zero write allowance** (§4.3 as amended —
  record editing belongs to the record pane). `Esc`/`q`/`r` behave as
  on the Detail split. *(Amended 2026-07-18 — feedback round 2
  item 1; §11 Y-15: `p` swaps the split in immediately in the same
  starting state as Detail's `i` — the two variants share the pane
  session manager and share §4.2's non-blocking start contract; this
  bullet's "Open bucket chat" button is the exact control the user
  hit the silent 30–90 s wall on.)*
- **Bulk collapse** (carried verbatim, P1-1): a homogeneous
  already-canon group renders as a single collapsible decision row
  ("N already-canon records — acknowledge all as canon"), arming a loop
  of per-record **`graduate <id>`** verbs — canon-supersession, never
  rejection (02 §2 pins `superseded_by: canon`; a graduation bulk
  landing as rejects would flood the rejected-proposal digest's
  negative-exemplar window) *(Amended 2026-09-14, U7: the digest no
  longer feeds the analyst prompt at all — the concern this bullet
  raises is now moot for that path, though `_digest` itself is
  unchanged and this bullet's reasoning still applies wherever a
  future caller reads it)*.

  *Amended 2026-09-13 (`S-67`):* `graduate <id>` is now `retire <id>
  --covered-by <surface>` in every human-facing surface, and `02 §2` now
  pins `superseded_by: covered_by:<kind>:<name>` (`02-schema.md` §2 as
  amended), not the bare literal `canon` — the bulk-collapse mechanics this
  bullet describes are otherwise unchanged.

  The server loops **individual pinned
  verbs**; it never invents a bulk CLI surface. Progress renders
  per item (SSE, §3); a mid-loop failure stops the loop with the
  failing id on screen. Loop latency uses the `--no-push` batch
  amendment + terminal `self-learn push` on exit **success or abort**
  (08 §1 as amended; P1-10/P1-16). One benign race, named (W-5,
  2026-07-12): each looped verb releases its own sentinel, so autosync
  may push the loop's commits between the last release and the
  terminal push — the terminal push then no-ops. Harmless (commits
  exist, files are truth); the terminal push is the guarantee of last
  resort, not the only publisher. *(Post-13 note, 2026-07-17: the
  ledger repo has no autosync watcher (13 H-5), so W-5's benign race
  is void as described — the terminal push IS the only in-loop
  publisher now; the pin stays because it also covers reconcile- or
  verb-driven pushes from concurrent processes, the same
  no-op-if-published logic.)*

### 2.3 Detail page — one decision, fully explained

*(2026-09-11 — the placement amendment.)* A **complete** placement card
states the full delivery contract, not just a destination: the
situation that makes the lesson relevant, the latest moment it can
still help, the audience, the entry point that will introduce it, where
the payload lives, and what would reverse the decision (policy
`d4-general-policy-codex.md` §3's six-question contract). Routing-doctrine
§8's card-sections registry is where that writing instruction already
lives (`card-sections.yaml`); this amendment adds no card key — filling
those sections in more completely is a prompt/registry change, not a
schema one, and stays forward work (`14-forward-work-map.md`), not
something this sprint builds.

*Amended 2026-07-14 (decision-support contract — routing-doctrine §8,
02 §1 `card:`):* the page **opens with the proposal's `card:` sections,
rendered data-driven** from the skill's `card-sections.yaml` registry —
iterate ascending `order`, emit `label` + markdown text for each key
present, skip absent keys, render unknown keys last with the raw key as
label. **No per-section component, template branch, or hardcoded key
anywhere in the server or templates** — adding/changing/retiring a
section must be a registry-file edit with zero UI diff. The three
machine regions below follow the card sections; the first review
session (2026-07-14, slash-command venue) is the measured evidence for
this ordering: machine-led cards produced rubber-stamp approvals.

Three stacked regions (07 §2's finding / change / why), one scroll:

1. **Finding** — record Trigger + Instruction rendered from the
   pending file, evidence quotes with origins, provenance line (source,
   sightings, created, teacher at team scale). *(Amended 2026-07-18 —
   §11 Y-21, UX survey item 5:)* when the record carries a `## Episode
   brief` body section (miner-written, `source: session` only — 02 §1,
   12 §11), the Detail page renders it as a **collapsed, expandable**
   block **below** the decision content (Trigger + Instruction +
   evidence), never inline in the decision text and never above it —
   FB4 principle 3: decision content owns the screen, recognition
   context recedes until summoned; a **longer** brief must not push
   Trigger/Instruction or the diff below the fold. **Build obligation:**
   the Finding region today renders the whole record body as one blob
   (`model.finding.body | markdown`), so the finding model — built in
   **`models.py`** (`_build_finding`, `FindingRegion`; `ledger.py` is
   the I/O module, not the model builder) — must **split the `## Episode
   brief` section out** of `record.body` before it becomes
   `finding.body`, and expose the brief separately (e.g.
   `model.finding.episode_brief`) for the collapsed render. Collapsed by default, one summon to expand (a key or click —
   the exact affordance is a build call, matching the round-4 hotkey-
   legend disclosure pattern); the expand affordance appears **iff** the
   section exists — **absent brief renders nothing**: no block, no
   placeholder, no apology (the generic skip-absent posture). **No
   staleness surface** — the brief describes the past, has no
   `record_sha`, gets no freshness badge (12 §11). **Bucket-page rows
   do not grow** (§2.2): the brief is click-into content by the user's
   own framing, reached only on Detail.
2. **Change** — the diff preview from `proposals/lrn-<id>.diff` when
   present, Pygments-highlighted (`DiffLexer`, server-side), with the
   standing preview-honesty caption ("compilers regenerate from the
   record at apply time — this preview is advisory"; 02 §4). Proposal
   YAML renders via Pygments' YAML lexer. When the proposal exists but
   the diff sibling doesn't, render the proposal's proposed text; when
   nothing exists, render "no analysis yet — `i` to analyze now".
   *(Amended 2026-07-17 — §11 Y-7:)* a proposal with destination
   `hook` renders its **entire stored script** (bash lexer) plus the
   replay examples as this region — the M3 "whole script as the diff"
   pin, honored by the surface — and the caption swaps to the M3
   verbatim-apply wording (what you see IS the bytes the verb applies;
   a `record_sha` mismatch aborts at the verb, never silently
   regenerates). Destination `new-skill:<name>` renders the scaffold
   name + structure preview.
3. **Why** — proposal rationale, suggested destination (+ alternates),
   already-canon reasoning if set, `record_sha` freshness badge:
   **fresh** or **stale** (record edited since analysis — Iterate to
   regenerate). Staleness is computed by the CLI (`list --json
   .proposal_fresh`), never by the server hashing things itself.
   *(Amended 2026-07-18 — §11 **Y-20**, UX-survey item 4:)* the Why
   region is the **single budget surface** (there is no armed-bar
   budget — see the action-bar note below). Beside the suggested
   destination **and each alternate**, render its **loaded-surface
   budget** in plain words (Y-9). *(Amended 2026-08-23, U-cap — the
   mechanical cap is retired; this paragraph's "capped" language is
   historical.)* For the two **probed** destinations (`skill-md`,
   `claude-md`) the fact comes from the CLI:
   `list --json --surface-fill .surface_fill[<destination>]` (08 §1
   field — the Detail render is the one call-site that passes
   `--surface-fill`) — e.g. "this claude-md section holds 23 entries /
   2,597 words — 77% of a 3,355-word always-on file", carrying the
   `load_class` and `managed_share` data the CLI reports; for
   `skill-md` (Class B, conditional) the sentence states the fill fact
   with no whole-file share, "…— on-invoke content, not always-on" (U-cap
   §6.6) — there is no nearness clause, because there is nothing to be
   near. For **`reference`** the line is **no longer template-static**:
   it now carries the CLI's read-rate verdict
   (`surface_fill["reference"]`, U-cap §6.3/§6.6) — "reference read rate
   is UNKNOWN (not instrumented) — routing here trades a measured cost
   for an unmeasured one", "N of M reference targets have never been
   read — this shelf may be coverage that isn't", or "every reference
   target has been read at least once (N reads/30d)." depending on
   state. The register is decision-support (routing-doctrine §8): it
   states the fact the narrowest-surface bias (RD §3) turns on, so the
   human *decides* with the cost visible rather than discovering it at
   apply-time rejection. For every destination the datum is the CLI's
   counts and the **sentence is the template's** — the same division of
   labor as `proposal_fresh` → "fresh"/"stale" (§5 rule: the server
   renders what the CLI computes, never derives a threshold judgment of
   its own). A destination **absent** from `surface_fill` (any
   `VerbError` from the read-only resolver — 08 §1 F5, or a failed
   `reference` verdict) shows **no indicator** — never a zero, never a
   guess. There is no escalation: the indicator states the fill fact
   only, `severity: "informational"` always (U-cap §6.4) — nothing here
   ever refuses or gates a route; §6.4's budget card, surfaced in
   review, is where the same four signals get their fuller treatment.

Action bar at the bottom (armed states per §1 — keymap contract note,
2026-07-19, F5-3: while the `?` help overlay is open, NO key reaches
this bar at all — any key dismisses the overlay first, §1). `o` (override
destination) cycles the destination the armed `route` will pass via
`--dest` — **among the parameter-free values only** (`skill-md`,
`claude-md`, `reference`). `new-skill:<name>` and `hook` need
structure a cycling key cannot supply: reachable via Iterate or the
CLI directly; the cycle skips them with a footer hint saying so
(P1-9a, carried). *(Amended 2026-07-18 — feedback round 2 item 3: the
cycle is additionally **scope-filtered** to what the route verb's own
scope rules (02 §1 destination forms, enforced in the CLI's target
resolver) can accept for THIS record — `skill-md` only for
skill-scoped records, `reference` only for skill/project, `claude-md`
everywhere; and when the analyst's suggested destination is
scope-invalid — the live 2026-07-17 stranding: `skill-md` proposed on
a project record — the bar presents a corrected valid default plus a
plain-words note saying what changed and why. The armed bar always
shows the destination the confirm will execute, byte-identical. No
posture change: this surfaces the CLI's existing refusals as
prevention; the error strip stays stderr-verbatim per §5.)* The
overridden value renders distinctly (analyst's
suggestion vs. override). *(Amended 2026-07-18 — §11 **Y-20**,
UX-survey item 4:)* **the armed action bar carries NO budget datum**
(blind-review F2 — pinned negative). It keeps showing only the
selected destination *name*, exactly as today; `action_cycle_destination`
reads the `dest` field and re-fetches nothing (and the codebase already
documents that cycle round-trips DROP non-echoed context — the
`dest_note`/`already_canon` precedent at routes.py:605-617), so wiring
a per-cross budget through the cycle would need a new, staler datum
path for no gain. The **Why region is the single budget surface**: it
lists **every** scope-valid candidate with its budget at page render
(the granularity decision above), so the narrowest-surface comparison
("skill-md holds 8 of 10, claude-md holds 3 of 10", RD §3) is already
on-screen without the bar carrying a second, drift-prone truth.
**Freshness:** `surface_fill` is computed **at render**, like
`proposal_fresh` — never cached in the server, never derived. Because
fill changes whenever *another* record routes, and a route to record X
moves the fill of any record Y that shares X's target, the U16
next-record prefetch's **invalidation-on-verb-execution rule is
load-bearing here and must be global-on-any-verb-completion, not
per-record**: a warmed Detail partial's `surface_fill` is **not** exempt
from the standing "any verb completion forces an SSE push → re-request
the partial" rule (§3), and a prefetch cache that invalidated only on
the prefetched record's own change would show a stale budget on Y after
X routed. **U16/Y-19 live in a parallel worktree, so Y-20 cannot enforce
this from its branch** — the orchestrator injects this invalidation
obligation into U16's own row at merge (already messaged to the U16
builder mid-build); until then Y-20's field is still correct at every
*fresh* render, only the prefetch-warm case needs U16's coverage. `g` is always available on Detail for a
pending record and *highlighted* when `proposal.already_canon` is set
(affordance, not qualification logic; P1-9b, carried).

### 2.4 The iterate split

`i` splits Detail: left = the record/diff (live — it re-renders on the
pane agent's file edits, via the same SSE refresh channel), right =
the **agent pane** (§4): streaming transcript + a single-line input.
`Esc` with the pane focused interrupts the stream; `q` closes the
split (ending the session) and returns to full Detail. Approve/deny
keys stay live during iteration — arming works at any time, and
executing a resolution on the record under iteration auto-interrupts
the session first (the serialization rule, §3; P1-4 carried):
adjudication never waits for the agent to *finish*, only for its
bounded interrupt. *(Amended 2026-07-17, item 7 — §11 Y-13, wording
per the same-day rework: the pane agent may itself propose a
resolution via §4.5's tool; the proposal renders as a WAITING bar in
the standing action-bar region, and the human's `y` arms it through
the same armed contract the keys use — one consent surface, one
two-keystroke path, whoever suggested the verb.)* *(Amended
2026-07-18 — feedback round 2 item 1; §11 Y-15: the split swaps in
**immediately** on the Iterate POST, rendered in a **starting**
state — a plain-words status line ("Starting the conversation…",
the Y-9 register) where the transcript will appear; the first agent
turn never rides the POST response. The live region then fills over
the existing SSE stream (§3) exactly as any visible pane does, and
the turn's completion — result footer or error strip + `r` — lands
by §4.2's completion swap (the `pane_result`-triggered panel
re-fetch). Normative contract at §4.2's start bullet. The
user-measured failure
this repairs, their words: "there was no indication that anything
was happening after i clicked the button.")*

### 2.5 Inbox and decision workspace *(added 2026-10-31 — attention round, lane `ui-workspace`; S-125)*

The user's answer 10 (`misc/build-2026-10-31c/your-calls.md`, decisions
C4–C6): "i should have everything i need to make the decision that's
being presented to me once i click on the icon." The design is
`attention-design-r2.md` §2, §3.4.1, §3.4.7, §3.4.8, §3.6 and §3.7; this
section records what the surface is.

- **Inbox** (`GET /inbox`): one page holding the item list (left, a
  `<nav aria-label="Inbox">`) and the selected item's workspace (right;
  stacked at narrow widths, with the "Ask about this" panel in a third
  column from 1,280 px). `/inbox` renders the list with the most pressing
  item already open, and a line under it says so (every item is in the
  list); it no longer redirects, so a reload opens whatever is most
  pressing then *(S-130, item 8)*. The order: needs-you items by key (`credentials`, `broken`, `money`,
  `sudo`, `conflict`, `system-change`, `foreign-history`) oldest first,
  then unseen flagged decided items, then other unseen decided items.
  *(Amended 2026-11-01, S-138, proposal §4.)* The list
  groups items as **Needs you** (always shown: with nothing in it, the
  line "Nothing needs you right now."), **Being carried out**, then the
  decided items by time: **Today**, **Earlier this week** (the last seven
  days) and **Older**, by the machine's local day of the item's
  `updated_at`. The order is restated, not dropped: needs-you by key
  first, then the work being carried out, then each time group in
  `inbox_order`'s order (unseen flagged, then unseen, then the rest newest
  first); the item opened first is still the first by `inbox_order` over
  the whole inbox. In a time group, two or more nightly reviews
  (`decided.steward-run`) that are not flagged fold into one row,
  "Nightly reviews, 25–31 Oct", whose second line says how many and how
  many are not seen yet; each review keeps its own row and mark inside
  the fold, a fold holding the open item is drawn open, and `j`/`k` stop
  on a closed fold once (Enter or Space opens it) and walk its rows once
  open. A row says who did it and when ("steward · 03:52", "overseer ·
  Sat 31 Oct"); a decided row has no "Decided" chip (its group says so),
  while a needs-you or carried-out row keeps its chip, which carries
  words, never colour alone. "new" and "unseen" are one dot whose word is
  its accessible name, the word the page header shows. Run titles are in
  words ("Nightly review, 31 October: 27 decisions", "Weekly report, 1
  November"; never "lesson(s)"). A nightly review counts its decisions,
  the run's cases, the same unit its page's split and lines count, so the
  two never disagree; a run recorded without cases says "N lessons
  decided". "Being carried out" carries its count, as "Needs you" does. Below 760 px the list folds
  behind an "All items (N)" button above the open item, so the item is
  the first thing on screen; `j`/`k` show the list, and opening an item
  hides it again. With nothing at all,
  the page says "Nothing needs you, and nothing new." and links the
  weekly report. *(Amended 2026-12-24: the list holds only **Needs you**
  and **Being carried out**. The time groups and the nightly reviews'
  fold above are gone; decided items are on the Decisions page,
  `/decisions`, which the list links.)* Clicking an item swaps only the
  workspace and pushes the item's URL. **Mark all seen** runs `attention seen
  --all-decided`. The front page (§2.1) gains an "Inbox (N)" link, N
  being needs-you plus new, `?` when the read failed; it fills in after
  the page loads (`GET /inbox/count`), so the front page never waits on
  `attention --json`.
- **Workspace** (`/inbox/<id>`): the question as the h1, then "Why you",
  "Meanwhile", the recommendation with its reasoning and alternatives
  (the recommended option says "(recommended)" in text), the options as
  a `role="group"` of buttons, a reply box ("Or answer in your own
  words"), the evidence assembled in place from the packet (lessons,
  statements, the user's words, the case, the report excerpt, the plan's
  checks, commands and files), and the "Ask about this" conversation.
  The list data renders at once; when the packet takes longer than
  1.5 s, the evidence region says "assembling…" and fills by a deferred
  htmx request. *(S-130, items 6 and 8.)* The title block is an
  ordinary block, never sticky over the text scrolled under it. A
  decided item's "What it changes now" never says "Nothing is done until
  you answer": with nothing to say it reads as a record of what was
  decided. Evidence is told so a person can decide by it: on a conflict
  each quote says when it was said (relative, and the exact time) and
  which is "the newer one" or "the older one" (the options' words, from
  the packet's `side`); a quote whose conversation is gone says so in
  words, never an exception's name; a hook item leads with the lesson's
  trigger and rule and folds its script and registration; a lesson is
  titled by its trigger (or fact) and lists when it was seen (its
  sightings, with their quotes); a folder is said to be one, with its
  whole path written from `~`. *(Amended 2026-11-01, S-138,
  proposal §4.)* A case is told once: Question, Decision (the verb in
  words, "Turned down (held firmly)", from the packet's `verb` and
  `confidence`; the Decision section's list is never printed as one
  paragraph), Because, then "The case file as written" folded. Ids are
  for an agent and sit in a small fold ("Its id, for an agent"), never in
  running text; the packet's `more[]` reads "The agent can also open 12
  lessons, 30 cases and 7 of your statements that belong to this item."
  with the ids in its fold, and a cut packet says "Some long passages are
  shortened here; the agent can read them in full." (never the cut
  fields' names). A nightly review shows, in place of "What was
  decided", the split of its decisions by outcome group
  (`series.OUTCOME_GROUPS`: Put to use, Turned down, Left for later,
  Looked at, kept as is) as a thin bar of counts with the counts in words
  beside it and a "Show as a table" view (its column is "Decisions"), then
  one line per decision: the lesson, the outcome in words and the opening
  of its reason with its ids and transcript line references taken out;
  "Why?" fetches the case itself when opened (`GET /inbox/case/<id>`,
  read-only, `cases.show`'s full view, told once, the id matched whole):
  its Decision is worded as its line words it (the case's `outcome`
  first), its Because reads without ids or line references, everything it
  shows passes the same redaction as every packet path (`redact_text`),
  and an error is said as "The case could not be opened." with the raw
  text folded for an agent; the line's own ids fold stays on the line,
  outside the part the panel replaces. Six lines show, the rest fold
  under "Show all". A decision whose apply the run record says did not
  happen (`phase` refused, unfinished, failed or stopped, or a result that
  applied nothing and refused, stopped or never attempted something) is counted under "Not carried out, nothing
  changed", never under the group of its intended outcome; its line says
  why ("Refused by the ledger", "Not finished yet, it will be tried
  again", "Stopped before it was applied", "Never attempted"), with what
  it was to be, and "Why?" says the same. These lines come first. The
  counts and lines are the CLI's (the packet's `run` block, read from the
  run's record and its committed cases, at most 12 KiB so the packet
  keeps its 64 KiB cap and its evidence: lines are shortened first; a run
  too large even then drops lines from its largest group, never a group's
  last line, and says how many of each kind its counts cover beyond the
  list, "to keep what the agent is given within its size limit"); the
  page counts nothing. Its evidence folds under "The case
  files and lessons, in full". A nightly review and a weekly run item
  carry the "In short" box (*S-140*, "Summaries" below): a
  nightly review shows its counts in words, and a weekly run item the
  box of its weekly report.
- **Answers** go to `attention answer` with the option, the reply text as
  a 0600 `--text-file` that is deleted after the run, `--draft` when the
  text started as an agent draft, and `--confirm` on the second click of
  an armed option. Three cases arm first and run nothing on the first
  click: a `confirm` option and an option with a `register` effect (the
  armed line repeats the packet's full question, never the list title
  cut at 200 characters, since the question names the path and mode;
  "This registers <path> in git mode. Confirm?"), an approve option
  on a plan with sudo steps (it lists the sudo commands), and *(S-130,
  item 1)* an approve option chosen by its number key (`keyed=1`: a key
  never approves on its own; a mouse click on the same button still
  sends at once, design r2 §0 call 3; revised by D1 below: a click on it arms too), and *(gate r1 F2)* an approve
  option carried by the agent's draft rather than by a click on that
  option's own button (`from_draft=1`: Send, `Ctrl+Enter`, or a draft
  card's "Send the draft as is"; the armed line says that sending the
  draft approves). *(Gate r2 N1.)* The server decides this, not the
  browser: a request that carries a draft id arms an approve option it
  names, and, when it names none, the approve or register option the
  draft itself carries (read from the item's transcript), so a browser
  that cannot keep site storage still arms it; the Confirm passes
  `--confirm`, which the answer verb requires for an approval sent with a
  draft. If the verb asks for that confirmation and the page could not
  tell the option, it says so in words ("click that option's own button
  to choose it, then confirm"), never the verb's flag. Under the options a key hint gives
  each number key and what it does, "approve: …" or "register: …" in
  words for such options. *(S-134, the orchestrator's
  decisions D1-D7, not the user's; evidence: the two source-blind walks,
  `misc/build-2026-10-31c/walk-attention.md` and
  `misc/build-2026-11-01/walk2-attention.md`. They revise design r2 §0
  call 3 and S-130 where these differ.)* **D1.** A consequential answer
  asks once more whatever input sent it, a mouse click included: an
  approve or register option (and a `confirm` one), and any answer that
  withdraws or declines approved work being carried out
  (`inbox_routes.consequential`); the armed line says in plain words what
  will happen ("“Yes, add the binding” approves this change: an agent then
  carries it out in a terminal you can see."; "… withdraws your approval:
  nothing will be carried out …") and quotes the note that goes with it.
  An undo that turns something off or reverses an applied change
  (`decided.hook-activated`, `decided.registration`, `decided.grant-use`,
  `decided.skill`; `inbox_routes.UNDO_ARMS`) arms on a click too, and so
  does its redo, which re-applies the change; a withdrawn ask's "Ask me
  anyway" only puts a question back and stays one click. Ordinary answers
  stay one click: a plain No, a conflict's side, an answer on a decided
  item, words. **D2.** A key never settles anything: every number key,
  `u` and `s` only arms. An option the route would answer (an answer, an
  undo, Stop it) is pressed with `keyed=1` and the route arms any of them;
  one it would run at once (a login terminal, Check now, a fix, Mark all
  seen; `data-arm="local"`) is armed on the page in the same panel, with
  the same words (`data-arm-says`). `Ctrl+Enter` arms words that would
  settle the item (an item with no plan, a decided item), never words on
  an item with a plan or on work being carried out, which decide nothing.
  No key's auto-repeat acts (`j`/`k` aside), `Ctrl+Enter`'s included.
  **D4 (the builder's choice of the two offered).** Focus on arming stays
  on Cancel (S-130's rule: the page never moves focus onto an approve or
  register option, nor onto Confirm); every armed panel puts Cancel
  first, so Tab from Cancel reaches Confirm, and Enter there sends;
  Escape cancels any armed panel. One string, `keymap.ARMED_HOW`
  ("Nothing is sent until you confirm: press Tab to reach Confirm, then
  Enter (or click Confirm). Escape or Cancel goes back."), is printed
  under every armed panel and in the inbox's own `?` intro
  (`keymap.INBOX_HELP_INTRO`; the review pages keep theirs), and the
  footer's labels say the same steps. *(Gate r1 F1.)* On an armed bar only its own
  Confirm button goes ahead (a click, or `Enter`/`Space` with it
  focused); no number key confirms or does anything there, a held key's
  auto-repeat never acts, and the armed bar says so. *(Gate r1 F3, the
  orchestrator's ruling, not the user's.)* `Enter` or `Space` on a
  focused approve or register button stays a click, the normal
  activation for keyboard and screen-reader users; so the page itself
  never moves focus onto such a button: "Use this draft" focuses the
  reply box, an armed bar focuses its Cancel, and nothing focuses an
  option or Confirm on load or after an answer. *(S-130, item 2; C6.)* One line under
  the reply box says how its text would be recorded, before anything is
  sent: the page asks `POST /inbox/<id>/provenance`, which runs the
  answer verb's own rule (`attention_answers.preview`: the draft id, then
  the 40-character match against the agent's text) and answers in words,
  naming the agent's words a reply shares; while the box changed and the
  answer is not back the line says "Checking how this would be
  recorded…", so the page is never more generous than the record. There
  is no second "using the agent's draft" line; on an item with a plan a
  separate line says only what words alone do. *(S-130, item 3.)*
  After words sent alone, the bar carries their transcript row
  (`sent_t`), and a `note: required` option clicked with an empty box
  offers those words as its note in one click (`attention answer
  --words-from T`: the choice cites the statement that already records
  them, so they are never typed twice nor recorded twice). Each sent
  answer shows how it was recorded ("as your words", "as your choice of
  the offered option", "as the agent's draft, accepted by you"). Words
  typed alone on an item with a plan get "To decide, pick an option."
  and the item stays under Needs you. A failed answer shows the verb's
  message and keeps the text. When the answer moves the item on (an
  approval starts work), the bar says where it went and offers no
  options; if that approval's launch found no terminal, a retry is
  offered for the item it moved to. Verb sentences show their times in
  words ("started just now"), the exact instant on hover.
  *(S-134, D3.)* The receipt names the decision and what
  happens next ("You answered “No, keep the manual note”: nothing will be
  changed; the overseer reads this on its next run."; a conflict's says
  which statement now holds; an approval's what the work is doing now),
  from the same sentences the armed line uses (`answer_next`,
  `answer_receipt`), quotes the words sent, and gives the verb's own
  `recorded_as` (never a line written in the template: walk 2's "Recorded
  as your words" for the agent's draft sent as is was that, D5). The top
  of the page re-reads out of band: the chips (`#ws-chips`: "Answered",
  or where the item went) and, for an item the answer moved on,
  "Meanwhile"; a login check that works redraws the chip too. While the
  answer can still change, the receipt offers **Change my answer**: for
  an approval, the work being carried out (its other options are there
  until a session claims it); for an answered ask still in the overseer's
  index (`ledger.answered_item`), `GET /inbox/<id>/change` brings its
  options back, and the next answer replaces it. *(D6.)* A `note:
  required` option clicked with an empty box offers the words last sent
  alone on the item, whatever sent them (Send, `Ctrl+Enter`, a draft
  card, a visit before a reload): `sent_t` when the bar carries it, else
  the item's newest answer row when it holds words (with an option too: gate r1 F4 below); the
  person's typed words by reference (`--words-from`), the agent's draft
  they sent again with its draft id, so it stays the agent's. "Your text
  is kept in the box" is said only when the box held text. *(D7.)* The
  result of an act is brought into view (scrolled to the nearest edge):
  the armed panel, the receipt, the refusal, a launch, fix or login
  check's result, feedback's words; a login result at the top of the page
  keeps the view. *(D5.)* The carried-out page labels the conditions by
  `plan.conditions_how` ("Your conditions, in your words:", "Conditions,
  the agent's draft, accepted by you:", "Conditions sent with the
  approval:" when unknown), never the old "Your conditions:".
  *(S-134, gate r1 fold.)* **F1.** A page showing a question that has
  moved on (an old tab, an old link, "Change my answer") answers the item
  that took it over, by its rules: the route looks the answered ask up
  (`ledger.answered_item`, nothing while its subject is listed) and else
  its successor (`ledger.ask_successor`); work being carried out takes
  the answer (its claim turns its options off; a withdrawal arms and its
  Confirm posts to that item), an approval is never sent again, and work
  already carried out is never started over ("This change was already
  carried out by an agent, so nothing was recorded …"); the answer verb
  enforces the same (02 §3a.12). **F2.** A keyed send of the agent's
  draft with no option (the page lost it: blocked storage, or a crafted
  request) is armed by the option the server reads from the draft,
  whatever its effect. **F3.** Every sentence about words sent names whose
  they are by the recorded or previewed provenance: "the overseer reads
  the agent's draft", "Send the agent's draft?", "The agent's draft is
  sent as “X”", never "your words" for the agent's draft. **F4 (the
  orchestrator's ruling).** Words the person typed with an option are
  offered again for a note-required option (by reference, citing their
  statement); the agent's draft sent with an option only with its draft
  id.
  *(S-134, gate r2 fold.)* **R2-F1.** On a page whose question has
  moved on, a reused note, the agent's draft and the words sent alone
  (`words_from`, `draft_id`, `sent_t`) are the old question's: the
  first two are refused ("the note offered with this answer, sent on
  the old question, cannot go with it. Nothing was recorded."), the
  last is dropped, so the note offer is the new item's own. **R2-F2.**
  The note offer walks back from the newest answer row to the first
  that holds words, past a plain click; a row that reused words stands
  for the typed row it cites (offered by that row's number, one
  statement). The first row with words decides, so an agent's relayed
  words are never passed over for older ones.
- **Being carried out** shows "Running in a terminal (started <time>)",
  never with a relaunch while it runs *(S-130, item 7)*: a new
  terminal (`attention run --json`; the login variant passes `--login`)
  is offered as "Start it in a new terminal" when nothing runs (never
  launched, refused, or stopped), as "Try again: open a new terminal"
  after a failed launch, and as "Open a new terminal to carry it out"
  when no session has claimed a launch for two minutes. *(Gate r1 F4.)*
  That line never says the terminal did not open: it may be open and
  waiting for the person (a question or a permission), so it says to
  answer it there if so, and to open a new one if not. When this
  approval's own run unit (`attention.run_unit`) is still active,
  `attention run` opens no second terminal (one bounded `systemctl
  --user is-active`, asked only once a launch record exists) and answers
  exit 3 with `already_open: true` and a plain sentence saying a
  terminal for it is already open; the page shows that sentence as a
  status with no retry, never systemd's own error, both under "Being
  carried out" and under the answer whose approval launched it (gate r2
  N2). A unit still `deactivating` counts as open (N3). *(Gate r1 F5.)* The
  provenance line is asked again when an ask turn ends and on an
  attention event while the box holds text, since the agent texts the
  rule reads change under it. Words told to running work say
  to tell the session in its terminal, never "you can change your answer
  until it is carried out". A request inside the bar that does not redraw
  it (a launch, a fix, a login check, feedback) leaves no button busy and
  no "Recording…" behind. The verb's reason when a launch is refused, and, when no
  terminal can be opened, the command alone in a copy block (the verb's
  `command` field, never parsed from its sentence, follow-ups 2:
  `claude '<brief line>'`, or `claude` for a login) with the brief's
  path (its `brief` field) beside it. *(Follow-ups 2.)* A change of mind
  is a click: before a session claims the work, the ask's other options
  (decline, other) are buttons answered through `attention answer`, and
  the page says that the session in the terminal is refused when it then
  tries to claim it. Once a session has claimed it they are off, each
  with its reason in a line ("… is off: …"), and the page says why: a
  different answer cannot reach that session. When the page opened that
  terminal it offers **Stop it**, which arms first (what stopping does:
  the terminal closes, a step in progress stops and is not undone, what
  was already changed stays changed, the approval stands) and on
  confirm runs `attention stop` and draws the bar again, with the other
  options clickable and a new terminal offered; otherwise it says to tell
  the session in its own terminal.
- **A refused project commit** (`host.commit-refused`) names the project,
  the number of lessons still affected and the project's reason. Fix the
  cause and run `self-learn recompile` to retry. A file left behind by a
  move needs the stale line removed by hand only when no resolved lesson,
  even a retired one, points to it. A refused reference retirement needs
  the manual removal, commit and adoption in the retirement warning.
  **Check again** opens a fresh inbox without submitting an answer or
  attempting a commit.
- **A hand-edited case** (`conflict.case-tampered`) shows "What was
  decided, and what the file says now" from the packet's `case_edit`
  (follow-ups 2): each passage that differs as "Was decided:" beside
  "The file says now:", then the whole decided text and the whole file
  in folded blocks; when the decided text cannot be shown, the reason,
  and the file as it is now.
  `awaiting-sudo` shows each sudo command with a copy button and **I ran
  it**. Code kinds (§3.4.8 of the design) render their own options; the
  `fix` ones run `attention fix`, the rest go through `attention answer`.
  A login hold's options check the login (`attention check-login`,
  through the ask runner) and open a terminal running `claude`
  (`attention run --login`). A working login clears the item and says
  when the held jobs run next, in the host's words from
  `serve.heartbeat`; a stale heartbeat (`serve.heartbeat_is_fresh`: the host
  stopped) names no time, and the page says none is known.
  *(S-130, item 4.)* That result goes to the top of the page in
  plain words and is brought into view: the login works, the item is
  closed, it left the Needs you list because nothing waits there any
  more, and which item is next; the list is redrawn with it, and the ask
  panel's note says the agent can answer again but this item is closed.
- **Decided items** show what was done and why, the item's undo and
  redo buttons (`attention undo [--redo]`, labelled by the CLI), an overturn-in-words box, and
  the feedback buttons ("Didn't need me", "Should have asked me"). After
  an undo, redo is what is offered, on a reload too: from the item's
  `undo.redo`, or from its transcript, whose last undo/redo row is the
  last act. An undo that takes the item off the list (a reopened
  withdrawn ask) says so and links to where it went. *(S-130,
  item 5.)* An undo, a redo or a feedback click answers in plain words
  ("Turned off: the hook no longer runs in new Claude Code sessions.";
  "Noted: items like this one now wait for you under Needs you, so this
  one has moved there in the list."), with the verb's own line and its
  ids only in a small details fold; "What it changes now" is drawn again
  from a fresh read, and an undone item says it changes nothing now
  (`attention.UNDONE_NOW`). An item's title names what its lesson is
  about, not the lesson's id.
- **Ask about this**: starter chips fixed per kind, a text box, the live
  answer streaming into a bubble (`aria-busy` while it streams), a tool
  line ("reading case-…"), **Stop** (only while an answer streams), and
  any drafts as cards with **Use this draft** and **Send the draft as is**
  (never "Send as is", which read like the reply box's Send;
  S-130, item 8). A draft placed in the reply box keeps
  its `draft_id` and option, also when the page restores the unsent
  reply after a reload or a switch to another item; the server decides
  the origin. Emptying the box, or selecting all of it and typing over
  it, drops the draft id (the words sent are then the person's own); a
  paste over it keeps the id, and the id comes back only when a paste,
  a drop or an undo leaves the box holding exactly the draft's text
  (words the person types are theirs even when they contain or spell out
  a short draft). The box is disabled
  when the login is broken or asking would bill money, and the panel says
  so first, in a boxed notice under its heading (not small text under the
  conversation), with the input's placeholder saying it is off
  (S-130, item 4); every other part of the page still works.
- **Keys** (`INBOX_KEYMAP`, listed in the `?` overlay on inbox pages):
  `j`/`k`, `Enter`, `1`–`4`, `r`, `a`, `Ctrl+Enter`, `Esc`, `u`, `s`,
  `?`. They are inert while a text field has focus except `Ctrl+Enter`
  and `Esc`. `1`–`4`, `u` and `s` only arm their action, whatever it is
  (S-134, D2; S-130 item 1 armed only approve and register);
  `Esc` cancels an armed panel first (D4); on an armed bar they do nothing,
  their auto-repeat never acts, and `Ctrl+Enter` on a reply carrying such
  an option arms it too (gate r1 F1, F2). `Enter` opens the selected item only when nothing has
  focus; on a focused list link, button or `<summary>` it does what that
  control does. The review keymap is inert on inbox pages, so the
  inbox table may reuse its letters; global key uniqueness holds within
  each table.
- **One `role="status"` live region** announces recorded answers, the
  agent finishing, errors and item changes. An unsent reply or
  question is kept per item in `localStorage` (a convenience only).
  Only a recorded send of the answer form (an option, Send, Confirm)
  empties it; a draft card's **Send the draft as is** sends the card's text and
  empties the box only when the box held that same text; an undo, redo,
  run, fix or login check re-renders the
  answer bar without sending the box's text, and the bar's box is
  refilled from what was typed. Once the seen click is recorded, the
  "new" (or "unseen") mark leaves the page header and the item's list row
  together, with the same word in both (S-130, item 8).
- **Weekly report** (`/overseer-report[/<date>]`): a read-only render of
  the overseer's report, newest by default, with links to earlier ones.
  *(Amended 2026-11-01, S-138, proposal §5.)* The report file
  is never changed, only how it is drawn (`report_view.py`). Its first
  line becomes a title in words ("Weekly report · Sunday 1 November",
  with "finished at 15:21" under it) and its run id, actor and model move
  to an "About this run" fold; "Earlier reports" is a small menu beside
  the title. Then the "In short" box (*S-140*, "Summaries"
  below);
  then the "Questions for you" section lifted to the top, never folded:
  "Nothing needs you this week." when it says none; otherwise each
  question with where it stands now (`weekly_facts.question_states`):
  still open, answered (the person's own words and when), or no longer
  asked. Only when one is still open does the box read "Questions for
  you" with a link to the inbox; otherwise it reads "The questions it
  asked". The tile says "Questions it asked". Counts sit in tiles, from the run's own
  record (`weekly_facts.run_facts`: past decisions re-checked of those it
  could have, decided in the person's stead, questions), never from the
  prose; a report with no record has no tiles. *(S-140.)* Two
  more tiles come from the record's `review` block (02 §3a.13a): "Re-checked
  and agreed with" (the re-checked decisions the overseer said still hold,
  with how many it said do not and how many it gave no verdict on) and
  "Its own findings dropped" (its findings of the week the runner dropped);
  a record made before that block draws neither. The overseer's sections
  follow in its own words at a reading width of about 75 characters.
  Inside a bullet, machine text reads as a short placeholder with the
  original in its tooltip ("the 35 cases", "a path" written from `~`,
  "a hash", "a settings entry"), and the bullet ends with one fold
  holding it as written; a run of fewer than three ids, text in `code`
  (a command to copy) and text in a paragraph stay as written.
  "Refused / could not do" folds by default with its count. The weekly
  report page is read-only apart from the "In short" box's one control,
  which writes a summary, never the report.
- **Summaries** *(added 2026-11-01, S-140; humane proposal §7;
  the user's words: "let's give me a way to get summaries on demaand")*.
  A weekly report, and an inbox item for a nightly review or a weekly
  run, open with an "In short" box (`partials/in_short.html`, built by
  `summary_routes.py`). It holds, in this order of preference:
  - **the overseer's own summary**: a weekly report's optional first
    section `## In short`, three to five plain sentences written in the
    same weekly call (no extra model call), lifted out of the body and
    labelled "Written by the overseer in its weekly run, with no extra
    model call.";
  - **a nightly review's counts**: the packet's `run.in_short`, words the
    CLI counts from the run's record in the bar's own groups and unit,
    decisions, so its total is the title's ("27 decisions: 9 put to use,
    4 turned down, 3 left for later and 11 looked at and kept as they
    are. 2 were not carried out, so nothing changed for them."), plus the
    warnings it turned on and the always-loaded lines it changed,
    labelled "Counted from the run's own record. No model call.";
  - **a summary written on request**: "Summarise this report" (on a
    nightly review, "Summarise this in words") runs `self-learn
    summarise <kind>:<ref>` (17 §1c; 02 §3a.13) once. Under the button: "One
    model call on your Claude plan (no API charge), usually 10 to 30
    seconds. The summary is saved, so it is only written once for this
    report." While it runs the box says "Writing a summary of this
    report… N seconds so far." with **Stop** and `aria-busy`, and reads
    itself again every second (a GET) so the words arrive as they are
    written; then it shows the summary with "Summary written on request
    <when> by <model>, from this exact report.", a "How it was made" fold
    (one call, no tools, this text only; its notional cost and seconds)
    and "Write it again" (`--again`, the only way to spend a second call
    on the same text). A report whose text changed shows the older
    summary greyed, "This summary was written for an earlier version of
    this report.", and "Summarise again"; it never re-summarises by
    itself. A setup that would bill money says "Summaries are off: this
    setup would bill money." and offers no button.

  **Nothing calls a model on a page view.** Every page and `GET
  /summary/<kind>/<ref>` only read: the summary saved for the report's
  current text (`summarise.state`, files only) and the runner's view of a
  run in flight. Only `POST /summary/<kind>/<ref>` starts the verb,
  through the inbox's ask runner (the same cap of two model turns in
  flight across questions and summaries, the same watchdog and Stop,
  `POST /summary/<kind>/<ref>/stop`). A second click while one runs gets
  409 and the running box. A saved summary is found by the report's
  SHA-256, so a reload, a second click or another viewer costs nothing.

### 2.6 The tray icon *(added 2026-10-31, S-126; attention-design-r2 §3.5, §3.10)*

A StatusNotifierItem in the desktop bar's tray (Waybar's `tray` module on the
maintainer's host) is the one place self-learn shows that something is waiting.
It is the door to the inbox, not a second inbox: it holds no items of its own.

| state (from `self-learn attention --json`) | SNI `Status` | icon (`IconThemePath` = `plugins/self-learn/assets/tray/`) |
|---|---|---|
| `idle`: nothing needs the user, nothing flagged is unseen | `Passive` | `self-learn-tray-idle`, grey, always shown (answer 8) |
| `new`: a flagged decided item is unseen | `Active` | `self-learn-tray-new`, the grey glyph with an accent dot |
| `needs-you`: a needs-you item is open | `NeedsAttention` | `self-learn-tray-needs-you`, the glyph in colour |
| `broken`: the reader failed, or a `broken.*` item is open | `NeedsAttention` | `self-learn-tray-broken`, struck through |

- **The state is the reader's.** The tray never re-derives it from the items, so
  "flagged" (§3.5 of the design: `decided.overseer-run`, `decided.hook-activated`,
  `decided.always-loaded`, `decided.approved-done`) has one definition.
- **Broken when the reader cannot answer.** A non-zero exit, a timeout (10 s) or
  output that is not the contract's JSON shows `broken`. The tooltip title then
  reads "self-learn: could not check what needs you" and its description gives
  the reason in plain words, using the JSON's own `error` when the reader printed
  one.
- **Tooltip.** The reader's `tooltip` line as the SNI tooltip title (markup-escaped:
  Waybar renders the title as markup); a broken poll adds the error as the
  description.
- **Left click** (`Activate`) runs `systemd-run --user --scope --collect --quiet --
  self-learn-ui-open --page /inbox`. *(S-162, 2026-11-23)* A scope runs its command
  with the caller's environment, not the user manager's, and the tray starts at
  login, usually before the compositor has published its display. So before each
  launch the tray reads the user manager's environment as it is at that moment
  (`systemctl --user show-environment --output=json`, told to stop after 4 s and
  killed 5 s later if it has not) and runs the launcher with the tray's own
  environment and the session's values laid over it; the two variables the tray's
  unit pins (`PATH`, `SELF_LEARN_HOME`) are the only ones the session's values do
  not replace. An entry that cannot be an environment entry (a NUL, an `=` in the
  name) is left out. The tray itself therefore needs no display
  variables, and a click still works after the compositor restarts. If the read
  fails, times out or is not a JSON object of strings, the launcher runs with the
  tray's own environment and the journal says so. When a UI window is already
  open, the launcher moves it to the inbox (`/navigate`). A scope, not a service
  (2026-11-01): the launcher leaves the browser running and exits, and a service's
  exit kills what is left in its cgroup, so a browser the click had just started
  died with it. The launcher takes the first browser that starts (`--version`
  succeeds), so a browser on `PATH` that cannot run is skipped.
- **Middle click** (`SecondaryActivate`) runs `self-learn attention seen
  --all-decided` and polls again at once. Seen never clears a needs-you item.
- **Right-click menu** *(S-142, 2026-11-02)*. The item's `Menu` property names
  `/MenuBar`, where the tray serves `com.canonical.dbusmenu` (version 3, one flat
  level under the root, built from the tray's state at each call; a change bumps
  the revision and emits `LayoutUpdated`). In order: the tooltip's own line,
  greyed out; *Open the inbox* (the left click's command); *Open self-learn*
  (`self-learn-ui-open` with no page, through the same `systemd-run --user
  --scope` and the same environment read: it focuses an open UI window or opens
  Home); *Check now* (polls);
  *Mark everything decided as seen* (the middle click); *Restart the web UI*
  (`systemctl --user restart self-learn-ui.service`); *Restart the background
  service* (`self-learn-host.service`); *Quit (hide this icon until next login)*
  (`systemctl --user --no-block stop self-learn-tray.service`: a plain exit would
  come back in 5 s under `Restart=always`, and systemd stops the tray itself).
  Separators group open, check, restart and quit. Only `clicked` on an enabled
  item acts; a literal `_` in a label is doubled (dbusmenu's access-key mark).
- **The background restart is coordinated by `serve`.** The tray checks
  `systemctl --user is-active --quiet self-learn-host.service`. An inactive
  service is started with `systemctl --user start self-learn-host.service`,
  which never stops a host that became active after the check. Its notification
  says it was started (or could not be started). An active one receives
  `self-learn serve --restart`: a cache-only request with a random id, consumed
  by the scheduler after the whole tick has returned, never during a job. It
  uses the same venv sync, import check and re-exec path as a code change,
  preserving the original process start time. An idle service checks for a
  request about once a second without starting another tick first. Heartbeats
  never authorize a restart: a job can start immediately after an idle beat.
- **Host control: `self-learn serve --restart`.** Resolves `worker.cache_dir(home)`
  exactly like `serve` and writes `serve.restart` with `requested_at` (epoch
  float) and a random `id`, linking it into place so that it never replaces a
  request already waiting: a waiting (not yet claimed) request is joined, and the
  receipt carries its id with `joined: true`, so every requester watches the one
  result that restart writes. Prints one JSON line with `requested: true`, `id`,
  `joined` and `result_path`, exits 0, and never starts the loop or touches the
  ledger.
  At the safe boundary `serve` claims the request with an atomic
  `os.rename(serve.restart, serve.restart.claimed)` before reading it. It
  processes and removes only the claimed file. A newer request written while
  the first is claimed stays in `serve.restart` for the next check: those two
  requests cause two restarts, in order, not one combined restart.
  Each receipt names `<cache>/serve.restart-results/<id>.json`; results contain
  `id`, `status`, `error` (reason or null), and `at` (epoch). Writing a result
  prunes result files older than one day. Before exec, `restarting` records
  progress and the request id is passed in `SELF_LEARN_SERVE_RESTART_ID`.
  At the start of `run_forever`, the new image pops that environment variable
  and writes `restarted`; later exec environments also discard any stale id.
  Exec/sync/import failures write `refused` and remove only the claim. A
  leftover claim at startup without a terminal result is refused with
  "the service stopped before taking it", unless the new-image id acknowledges
  it. In a running image a claim is finished before the check returns, so one
  found at a later check is left over from a failed result write: that check
  finishes it (`refused`, "the service could not record what happened to it")
  before taking the new request, and while the cache still fails it raises and
  the next check tries again. Malformed requests are refused as well. Refusals
  require another click.
  SIGTERM is checked outside `_run_tick`; a tick can include several jobs.
- **Pending restarts and notifications.** Both restart items are disabled from
  the accepted click through the outcome, labelled "Restarting the background
  service…" or "Restarting the web UI…"; repeated clicks are ignored. An active
  host request says "The background service will restart as soon as it is
  between jobs" and watches the receipt's `result_path` every 5 s for its id.
  `restarting` keeps the item pending; only `restarted` says it restarted;
  `refused` reports the reason. Invalid or
  non-finite fields are treated as not yet answered. After 3 hours the tray
  frees the restart item and says once that the request is still waiting; it
  does not cancel it, and keeps watching quietly, so the force item stays
  (S-143) until an outcome arrives or a new request replaces the watch.
- **Force restart** *(S-143, 2026-11-05)*. While a background restart request is
  waiting, and only then, the menu lists "Force restart now (stops the running
  job)" right below the restart item (dbusmenu id 13; the layout update adds and
  removes it). A click runs `systemctl --user restart self-learn-host.service`
  (bounded at 180 s: the unit's 90 s stop timeout, then the start), which stops
  a job that never ends. While it runs it reads "Force restarting the background
  service…", greyed out. On success the waiting restart is over and both items
  return to normal; the request left in the cache is taken by the fresh process,
  which re-execs once more while idle. On failure the request keeps waiting and
  the force item comes back. While the force restart runs, the watch reads no
  result, so an outcome landing meanwhile is announced once (by the force
  restart) and the restart item stays greyed out, and ignores clicks, until the
  force ends; a restart request whose receipt arrives meanwhile joins the
  waiting one and is settled by the force restart's outcome too. The
  waiting notification and the 3-hour notice both point to it.
  Every control-command wait uses `timeout --kill-after=5 <N>`: 15 seconds
  for `is-active`, 30 seconds for `self-learn serve --restart`, and 120 seconds
  for systemctl start/restart (other tray control commands: 30 seconds; the
  attention poll keeps its 10-second bound). The two launchers (the left click
  and Open self-learn) are not bounded: GNU timeout signals its whole process
  group, and a browser the launcher starts stays in that group. A command timeout or signal
  releases the item and notifies; it never signals the background host. A
  timed-out status query performs no follow-on operation. A timed-out request
  says it is not known whether the request was recorded and the service may
  still restart. A systemctl timeout says the operation may still complete.
  Command failures also release the item and notify. Notifications go through
  `org.freedesktop.Notifications` and are logged; a missing daemon is harmless.
- **Menu publication.** `refresh()` compares against its own last published
  full menu; each change advances the revision and emits `LayoutUpdated`.
  Full or partial `GetLayout` reads do not acknowledge a change. `AboutToShow`
  reports whether refresh found a change. Unknown ids are D-Bus errors for
  `AboutToShow`; group calls report invalid ids in `idErrors`, error if none
  exists, and report updates only for requested valid ids (version 3).
- `ContextMenu` and `Scroll` do nothing (the bar opens the menu itself).
- **When it polls.** Every 120 s, and one second after a change in
  `$SELF_LEARN_HOME` itself, `$SELF_LEARN_HOME/overseer/`,
  `$SELF_LEARN_HOME/attention/` or `<cache_dir>/attention/` (`Gio.FileMonitor`;
  directory monitors are not recursive). The ledger root is watched because a
  reply typed in the workspace lands as a statement in `user-statements.jsonl`
  there, and in `attention/workspace/`, which the `attention/` monitor does not
  see; without it the icon could stay "needs you" for up to two minutes after the
  answer. Writes inside `.git/` and the other subdirectories fire nothing at the
  root. A change that lands while the
  tray's own poll runs, or within a second after it, is not a reason to poll again
  (the reader's cache write would otherwise loop); the 120 s poll catches it.
- **Registration.** It owns `org.kde.StatusNotifierItem-<pid>-1`, serves
  `/StatusNotifierItem`, and calls `RegisterStatusNotifierItem` whenever
  `org.kde.StatusNotifierWatcher` appears or changes owner (a bar restart).
- **Unit and deployment.** `13-hosting-and-separation.md` §7.7.

### 2.7 Settings *(added 2026-11-01, S-139; humane proposal §9)*

`GET /settings` is the page where a person reads and changes the operator
settings (`self-learn config get|set`). Before this subsection 09 said nothing
about it beyond the Y-11 command rule. The page renders what `config get --json`
returns, row for row; it computes no value and keeps no copy of the registry.

- **Grouped by what a person is trying to do.** The CLI's `group` field names one
  of `settings_plain.GROUPS`; the page shows the groups in that order, each under
  its `title` and `intro`: What runs on its own; then, since S-290, the limits on
  model use, one group for each job that has them (How much self-learn reads for
  lessons, Finding when lessons applied, What self-learn knows about you, The
  findings on the You page, Deciding and drafting lessons, Answers and chats you
  start); Who pays for model calls; Sharing nightly work between accounts; Which
  model does what, How it gets your attention, then the folded
  groups (what the overnight read looks at, time limits, what one model call may
  use, Amazon Bedrock, everything else). A group the CLI marks `folded` is a closed `<details>`; the others are
  open. A row with no or an unknown `group` goes in the last group, so a partial
  read never drops a setting. Within a group the page shows the switches a person
  reaches for first (the jobs' `enabled` switches, then skill writing and hook
  activation), then the registry's order.
- **A row says what it is in words.** The row's `label` is its heading and its
  `plain` stands under it, on the page and not only in a hover title. The hover
  title of the name and of the value is the same text with the default after it
  (S-290). For a limit on model use the text says what self-learn does for the
  person with those calls, what is left undone at the limit and, where that is
  not plain, what a higher number brings. It never describes the call alone.
- **What can cost real money is marked** (S-290). The CLI's `cost` is `yes`
  ("Costs real money"), `may` ("Can cost real money": it depends on another
  setting, which the text names) or empty, and the mark stands beside the source
  chip. Who pays for the rest the page says once, under its heading: the
  person's Claude plan; an API key or token, by the name of the variable that
  holds it (`ANTHROPIC_CUSTOM_HEADERS` too, when a line of it signs in); or the
  cloud (Amazon Bedrock, Google Vertex AI, Microsoft Foundry). One function
  decides that, `ask.payer`, for Ask, the chat, this sentence and the nightly
  reader. The sentence is the `now` of the row `provider.name` and says whose
  environment was looked at. When the host service answered the read, it is about
  the calls made by the background service. When it gave no answer, the web UI looks at its own
  environment, and the sentence says that the service could not be asked and that
  it is about the web UI only. No text of a row promises that nothing is charged:
  a limit in dollars says that it is counted at API prices and that the top of the
  page says who pays.
- **Where a value comes from** stands under the text, in words (Default, Set in
  config.yaml, Set in the environment, Set for this terminal only; any other source is shown as the
  CLI wrote it), and the key in small faint type for checking against the command
  line. The registry's technical `description`, the built-in default and any fold
  `note` sit in the row's "Details" fold. A row from a CLI that sent no `label`
  shows its key as its heading and no sentence.
- **Controls.** A bool is an On/Off choice (the verb takes 1 or 0), an int or float
  a number field with its unit when the key says one (`_usd` dollars, `_secs` and
  `_s` seconds), anything else a text field. Each row keeps its own form and
  `POST /settings/set`, which runs the same `config set` verb; the row's DOM id
  stays `setting-row-<key with dots as dashes>`. With script, a row's Save button
  shows once its value differs from the stored one; without script it always
  shows. A saved row comes back with "Saved." and a refused one with the verb's
  one-line refusal in its error strip, never as "Saved.". A value the refused
  write left is the stored one, never the posted one.
- **Tier C is read-only.** A row with `tier` `C` has no editor, here or on the
  server (`POST /settings/set` refuses it with 400 before the runner is touched);
  the page says "Read-only here: only you can change this, from a terminal." and
  spells out no command (Y-11).
- **A terminal override is one line.** A row whose `warn` is set shows "Set for
  this terminal only. It outranks config.yaml while it lasts." (on an editable
  row, plus that a saved value does not take effect until it is removed), and the
  CLI's full `warn` sentence verbatim in a fold under it.
- **Where each kind of item goes.** The `attention.class.*` rows are one table
  under that heading in the attention group, each kind named as in the inbox
  (the `Inbox: ` prefix is dropped) with a choice among the values the registry
  accepts, in words: Waits for you, Shows as decided, Stays silent, Its kind's
  default.
- **Find a setting.** A search box filters the rows by every typed word, matched
  against the key, the plain name, the sentence, the technical note and the
  group's heading. `static/settings.js` filters as you type; the same filter
  runs on the server for `?q=` (a plain form submit), marking non-matching rows
  `hidden` and not dropping them, so clearing the box restores them. A group with
  a match opens; a group with none is hidden along with its jump chip; the page
  says how many settings match, or that none does. A row of chips jumps to a
  group and opens it if it is folded.
- **No new key.** The settings page binds no key (the dispatch pin stands).
- **A message after a save holds the page's refresh, and can be dismissed.** A
  saved row says "Saved." (`data-verb-success`) and a refused one shows the verb's
  refusal (`data-verb-error`); each has a Dismiss button. Y-16 legs (f) and (a)
  make `app.js` hold a broadcast refresh while either is in the page, so the
  refresh the save itself causes does not wipe the message. Dismissing removes
  it and the held refresh fires. Editing the row's field retires its message
  at once; a field whose value differs from the stored one marks its form
  `data-setting-dirty`, the new Y-16 leg (g), which holds the refresh so
  nothing half-typed is thrown away; taking the edit back releases it. So the
  settings tab is stale only while a message, or an unsaved edit, is on it.
- **Reading the CLI.** If the CLI read fails, the page shows the CLI's error in
  an error strip and no groups, never a 500. A malformed `config.yaml` that the
  CLI can still read past (it warns and falls back to defaults) shows every row
  it resolved; a save then shows the CLI's one-line refusal in that row.
- **Search matches the CLI's own words.** The searchable text holds the full
  `label` as the CLI wrote it (an inbox kind's `Inbox: ` prefix is dropped only
  for display). A group's count reads "1 of 10" while a search narrows it, and
  "Show all" appears only while the box holds a search. A few read-only enum
  values show in words (`session` as "Each session on its own", `digest`,
  `auto` as "Automatic"); any other value shows as the CLI sent it.

### 2.8 You: the findings, and the pages behind them *(S-253; findings S-285; the pages added 2026-12-26, S-288)*

`/you` shows the few findings self-learn has written about the person, each with
its conversation in the same panel. Everything self-learn has concluded about them
stays one step behind, under `/you/model`, where `/you` used to show it as one long
page. The model is 02 §3a.14, a conversation 02 §3a.15 and a finding 02 §3a.20.

**What holds for all of these pages.** Nothing folds, nothing offers "show more",
and nothing scrolls inside, except a box the person types in: it grows to about six
lines and then scrolls. What does not fit its part is stepped through
(`static/you-fit.js`): "Previous" and "Next" in a list to choose from, "Previous
part" and "Next part" in evidence and text, with a count ("Part 1 of 3"). Without
scripts everything is shown. At 1440 × 900 no page is taller than 1,350 px with the
longest text a writer may produce, also after a confirmation, a refusal or a reading
problem. The server draws each page, and what is open on it is in its address. The
pages call self-learn by its name.

**Acts.** Each act is one `user-model` verb through the verb runner (02 §3a.14,
§3a.16, §3a.20). A refused one shows the verb's sentence by its control and leaves the
typed words where they are. A conversation has its own address too, `/you/talk/<id>`.
Its draft changes nothing until the person applies it. When an undo took a draft back
and kept the current order of perspectives (S-284), the verb's sentence says so after
the press, and it stays in the conversation in place of "You undid it", on that page
and in the panel of a finding alike.

#### The findings page

The headlines stand on the left in the order of the read, and one finding is open on
the right. `/you` opens the first; `/you/findings/{id}` opens the one named, including
one no longer on the page, which says so above its headline and says why it left. The
pages of everything self-learn has concluded are linked from every state.

**One read.** The page is drawn from the read `user-findings` (02 §3a.10b; its shape is
`fixtures/user-findings.json`) and, when the finding has a conversation, that
conversation. The read is treated as untrusted: missing or
misshapen parts are left out, a date that is not known is not written, and every
string is escaped as text. If it cannot be read the page answers 503 and says so. A
well-formed address with no finding answers 404 and says so, with the page's own
message below; when learning is switched off nothing was looked up, and the page says
only that.

**The open finding** shows, in this order: the headline; the consequence; the lead;
what came of it and what has changed since it was written, or that it was brought up to
date and why, when there is anything to say; the middle; what would settle it; the box; and the button that takes it off the
page or puts it back.

**The evidence.** A proportion is a pie with its counts beside it, never a pair of
tallies. The pie is drawn on the server as SVG. A slice with quotations can be chosen,
from its legend or the pie, and shows them with their dates, each marked "You said" or
"You picked". Evidence that all points one way has no pie. A reading stands only with
the slice named by `reading.side`, with its exceptions below it; without that key it
stands apart from both, as being about one of the two sides. Nothing is inferred from
quotations that read alike. When fewer moments are quoted than counted, the page says
how many are quoted. Cases stand beside the predictions pie when `result` and `of`
name one of its slices, and by themselves otherwise, without a heading that counts
them, since the page does not know which result they are from; a case without its
prediction, choice or outcome is left out. Every note is kept. Several exhibits are
chosen by name.

**The conversation** takes place in the same panel. Before the first message the
evidence has the whole middle. After it, the middle has two halves: on the left the
evidence, the change, or what agents would do, chosen by name; on the right what was
said. Only Apply changes the model, and the page says so beside the box at all times,
also after a refusal. The panel's parts are four regions, `log`, `draft`, `acts` and
`outcomes`, each replaced whole by the one of the same `data-talk-region` in
`?view=panel`. `acts` holds Apply, Empty the draft and Undo, stands outside the
stepped part, and is always in sight. What agents would do is asked for once by itself
for each draft. After that it is offered with a line saying why it is not there: "Try
again" after a failure, "Work out what this draft would change" when it was set aside
or there was no room.

**Stepping through changes and examples.** They are shown one at a time, with one row
for both levels: "Change 1 of 3 · Part 1 of 2" leads through the parts of a change and
then to the next, and its buttons name where they go. The kind of a change or an
example stands under that row, outside the stepped text. When a step begins inside a
message, a quotation, a case or one side of a change, its speaker or name is said
again above it. The chosen row of a legend stands on the same step as its pie.

**What may change under the reader.** After a reply and on every ledger refresh the
page asks for itself again. When the version is the same, it replaces the parts marked
`data-now` together, each only when its content changed: heading and notice, list,
on-page label, notes, question and move button. When the version is another, it
reloads if nothing is typed and there is no conversation; otherwise nothing is
swapped, a notice says that the finding was rewritten, and Send is held until the
person has opened the new one. Opening it first saves the words for this finding and
reads them back. If the browser could not keep them, the page stays, asks the person
to copy them, and opens the new one at the next press. The displayed version goes with
every message, and the server refuses (409) a message written under another. A finding
with a conversation that leaves the list keeps a link under it.

**Size.** The panel's limit is what the header, the notice and the footer leave; its
middle gives way first, to 230 px at least. The list on the left keeps to the same
limit: long words are hyphenated, and a list that is still too long is stepped by
whole headlines.

**States.** Switched off, failed, waiting for the first findings, looked and found
nothing, and none on the page now: each is the read's sentence in the panel's place.
When findings stand and the last run failed, a notice above them says so. Earlier
findings are linked from every state but waiting and unreadable, and in the state
`nothing` only with `has_earlier`.

**Taking a finding off the page** is `POST /you/findings/{id}/put-away`, and putting
it back is `…/back`. They run `user-model put-away <id> [--back] --json`. Success
answers 200 with `HX-Redirect` to the finding's address. When it was taken back to a
full page the address carries `?back=full`, and the page says once that four other
findings are on it; the flag leaves the address with the first render, and a refresh
shows the finding's current reason. A refusal answers 409, and its reason stands in
place of the button, with a way to try again.

**Earlier findings** (`/you/findings/earlier`, older ones with `?before=`) lists the
findings no longer on the page with the day each left and why. Where that day is not
known, the day it was written stands there, marked "Written". Each can still be opened.

**Narrow screens.** Up to 1,040 px the list stands above the panel. Up to 700 px the
list and the finding are two screens, with "All findings" leading back; the date and
the notice about a failed run stand with the finding, and the panel's halves stand one
above the other.

**Colours** are set for light and dark in `static/you-findings.css`. A side keeps its
colour in the pie, the legend, the heading and the rule beside its quotations, and is
always named in words as well.

#### The pages behind the findings

Everything self-learn has concluded about the person has an address under
`/you/model`, drawn from the read `user-model` (02 §3a.10b) and, for one decision, the
case read.

- **The index.** `/you/model` lists the perspectives, or how the person decides and
  the subjects while the read has `perspectives: null`. `?open=` chooses one and shows
  its conclusions; the first is open when nothing was asked for. "Conclusions without a
  perspective yet" holds every other one. The box for telling self-learn something is
  here.
- **One conclusion.** `/you/model/<um-…>`, standing or ended. `?side=for|against`
  chooses whose moments are shown; `?show=decisions|predictions|changes` shows what
  went by it or what self-learn changed in it; `?case=` opens one decision and
  `&file=1` its case file. `?from=` and `?at=` carry the list and row the person came
  from. The acts answer in place, and the address follows when the conclusion gets
  another id. An unknown id is a 404 with the way back.
- **Undoing an act.** After "That's not me" stands an Undo that puts the conclusion
  back. After "Keep it in my words" stands an Undo that takes back the new wording and
  nothing else: it posts the new entry's id as `undo_reword`, and the server runs
  `user-model restore OLD --undo-reword NEW` (02 §3a.14). It is offered only when the
  verb named a new entry. An `undo_reword` that is empty, malformed or the original's
  own id is a 400 and reaches no verb, since without the flag the verb would keep both
  wordings. A refusal is said beside the Undo and the page stays as it is. Words typed
  under the new wording go back into the original's box. "Put it back" on a dropped
  conclusion's own page is the ordinary restore.
- **The other parts.** `portrait`, `questions`, `predictions`, `told`, `dropped`,
  `changed` and `conversations` are a page each. `dropped` includes conclusions known
  only from the history.
- **Choosing before answering.** Where the person answers something, nothing is open
  until they choose it: with no `?open=`, an empty one, one that is gone or a number
  from an old link, the page shows its list alone, and says why when a link led there.
  A single waiting change is open at once.
- **Questions and paragraphs** are named by a key, their id or a fingerprint of their
  text, never by their place. An act on one reads the model again and finds its place
  now; when it is gone or reads differently nothing is sent, the person's words stay,
  and the page says so. Two that read the same without an id, and all that follow a
  damaged row, are shown but not offered for an answer or a conversation, and the
  server refuses them. (The read leaves damaged rows out and counts places without them,
  so the second case only guards against another read.) Words typed under an earlier wording are never put in the box:
  they stand apart with that wording, until the person takes them over or discards
  them.
- **Conversations that count without Apply.** After one about the whole model, a
  conclusion, a paragraph, a question or a prediction, the next rethink reads the
  person's side of it, unless a draft is waiting. One about a finding changes the model
  only through Apply. The pages say this beside every
  control that starts such a conversation, and beside Send.
- **Counts.** A pie shows only counts the read gives, with the conclusion's own two
  phrases beside it. Without a phrase there is dated evidence in words and no pie.
  Where the read holds a part, the page gives the part and the total. Beside a chart of
  predictions stands how many of those shown self-learn put into words after seeing the
  choice. When all predictions are in the read, the chart is drawn from them; when the
  totals cannot be right, the page says so and still shows the predictions.
- **Ids.** Nouns stand in for ids in what is read. What is edited or posted is the
  original text, and the person's own sentences are never changed.
- **Heights.** A long reply, and words from an earlier wording, are stepped through in
  a place of their own. Evidence that is stepped has at least 112 px.
- **Old links** (`/you#belief-…`, `/you/model#…` and the other anchors of the long
  page) are passed on to the page that now holds that part.

## 3. Process & data architecture

**The files are the only truth; the server is a reader and a
verb-invoker.** The server process never writes ledger files — not
records, not proposals, not canon. Exactly two kinds of writes exist
anywhere near it: the CLI verbs it spawns (which own
compile/commit/sentinel/push), and the pane agent's tool calls
(record/proposal edits, legal pre-routing per S-8, inside the
permission surface of §4.3).

- **The server**: FastAPI + uvicorn, a `systemd --user` service
  (`self-learn-ui.service` — the residency pattern this repo already
  runs twice: autosync watcher, cron-claude). Bind **127.0.0.1 only**,
  port `SELF_LEARN_UI_PORT` (default pinned in 10 §1). Server-rendered
  Jinja pages + htmx 2.x partial swaps (vendored single file — no
  build step, no CDN, works offline); Pygments and markdown rendering
  server-side. **The server IS the single instance** — the whole
  socket/takeover subsystem of the TUI revision is deleted, not
  ported. Multiple windows/tabs are legal concurrent readers; mutating
  actions serialize in the verb runner regardless of origin.
  *(Amended 2026-07-18 — §11 Y-14; reworked same day after its own
  blind spec review, findings folded in place: residency is now
  **resident while in use**, not resident-forever. The server
  self-monitors an idle predicate — ALL of: zero SSE subscribers;
  zero in-flight HTTP requests; the verb runner between verbs, and no
  mining run this server started detached still going (2026-12-24: it
  lives in the server's own unit, which ends with the server); no
  live pane session in an INTERRUPTIBLE state (starting / streaming
  / interrupting — an agent mid-turn is work-in-flight; a session
  parked at awaiting-input does NOT block, see the teardown line
  below); and no HTTP request COMPLETION for
  `SELF_LEARN_UI_IDLE_EXIT_SECONDS` seconds (the request clock
  stamps at completion, never arrival — an in-flight bulk loop
  must not age toward idleness while it works; the
  in-flight-zero leg is the belt for the same class) — sampled by
  one in-process task on the SAME event loop as the request
  handlers, which decides and signals in one loop step (no `await`
  between predicate read and signal — nothing can interleave).
  When the predicate holds, the monitor first tears down any parked
  (awaiting-input / ended) pane session through the standard
  teardown (which clears the proposal slot via §4.5's clear-set),
  then exits CLEANLY — by setting uvicorn's own ``should_exit`` flag,
  which drives the standard graceful shutdown and lets the process
  RETURN with exit 0. *(Mechanism corrected 2026-07-18 at the U13
  live trial, which caught the first-drafted SIGTERM-to-self failing
  in production: uvicorn 0.29+ ``capture_signals`` restores default
  handlers and RE-RAISES every captured signal after graceful
  shutdown, so a self-signaled process dies BY SIGNAL — the parent
  reports 143, systemd logs "Failed with result exit-code", and
  ``Restart=on-failure`` RESTARTS the service: the exact opposite of
  stay-down. Three restart cycles observed live before the fix. The
  spec-gate review had verified the SIGTERM claim as sound —
  plausible-but-wrong on the installed uvicorn; the DoD trial is what
  caught it.)* **Teardown and exit never share a step** (delta R1): the
  teardown awaits engine calls, so a sample that finds a parked
  session tears it down and DEFERS the exit decision — the signal
  fires only on a later sample whose full predicate read reaches
  the signal with no `await` in between (a request completing
  during a teardown must be seen before any exit). Under the unit's existing `Restart=on-failure`, a clean
  exit stays down; the launcher's idempotent `systemctl --user
  start` — already step 1 of `self-learn-ui-open` — is the
  resurrection path, and crash-restart behavior is unchanged.
  **Arming rule (systemd-absent playbook preserved by
  construction):** self-exit arms by default ONLY under the unit
  (detected via systemd's `INVOCATION_ID`); a foreground
  `self-learn-ui serve` (10 §5's documented fallback, where no
  launcher resurrection exists) stays resident unless the env var
  is set explicitly. The single-instance invariant is untouched: at
  most one server; there is now legitimately zero. In-memory
  casualties of an idle exit, honestly enumerated: the proposal
  slot and the parked pane snapshot (both already pinned ephemeral
  — 09 §4.2 "closing the split discards it; outcomes live in
  files"), AND the scan-blocked badge map (§4.3 carries the dated
  acceptance: the badge is advisory and does not survive an idle
  exit; the verbs' own full-file scan — P2-7 — is the enforcer).
  With zero SSE clients and no requests for the whole window, no
  page was open to be reading any of them.)*
- **Security surface** (new obligation the TUI never had; priced in
  the problem-space map C6, accepted under binding V4): bind-local;
  reject requests whose `Host` isn't `127.0.0.1:<port>`/`localhost:
  <port>` (DNS-rebinding guard); a per-service-start random **bearer
  token** written 0600 to `$XDG_RUNTIME_DIR/self-learn/ui-token` —
  deep-links carry it once (`?token=…`), the server sets it as a
  SameSite=Strict cookie and redirects to the clean URL; every
  mutating route is **POST-only** and requires the cookie plus htmx's
  custom header (CSRF belt-and-braces). Failure renders a 403 page
  naming the launcher (`self-learn-ui-open`) as the fix.
  **Render-path hardening (added 2026-07-12, phase-A gate W-1 — the
  content this server renders is adversarial by construction: records
  are captured from sessions that read arbitrary web/tool content, and
  pane blocks are model output; unsanitized, a `<script>` payload in
  either executes inside the token-cookied origin, satisfies SameSite
  AND can set `HX-Request` — defeating every mutating-route control
  above and the P1 human-gate invariant itself. Empirically confirmed:
  markdown-it-py's default preset passes raw HTML through):**
  (a) Jinja autoescape ON for all templates (pinned, never disabled
  per-block); (b) markdown rendered with **`html=False`** — raw HTML
  in markdown is escaped, never passed through — for every
  file-sourced and pane-sourced render, page and SSE frame alike;
  (c) the only trusted raw-HTML injections are Pygments' own generated
  markup and the app's templates; (d) a **`Content-Security-Policy`
  response header on every response**: `default-src 'none';
  script-src 'self'; style-src 'self'; img-src 'self' data:;
  connect-src 'self'` (the app vendors its only script — inline
  scripts and external loads are dead even if something slips
  through). Pinned consequences of that header (W-9, 2026-07-13):
  **Pygments runs in class mode with a served stylesheet** — never
  `noclasses` inline-style mode, whose `style=""` spans the CSP would
  silently drop; **no inline `style=` attributes or `<style>` blocks
  anywhere** in templates/partials; fonts are `system-ui`-class
  system fonts — add `font-src 'self'` if and only if a font is ever
  bundled. All of the above is v1 scope, pinned in 10 §1 and tested
  in T-A (a record body containing `<script>`/`onerror` payloads must
  render escaped; the CSP header must be present). Together with the
  Host/token/POST pins this is **~50 lines of middleware + renderer
  configuration — in scope for v1, not optional hardening**.
- **Header reads (2026-11-01 performance amendment):** the jobs line uses
  the full `status --json` Home shows, which alone carries
  `overseer_next`, plus `mine status --json`; when the status cannot be
  read the line says so. Health and Bucket pass
  their already-read full status to that background header request. Home
  supplies its already-built jobs line. Jobs and inbox-count fragments use
  a 30-second cache, invalidated by the existing refresh hub generation;
  these caches are hints, never ledger truth. Inbox passes its attention
  read to the first workspace and seeds its header count from that read.
  Each seed captures the generation before reading and is discarded if it
  changed during the read. Failed inbox reads are retried, never cached.
- **Reads**: `list --json` / `status --json` for lists and counts; raw
  files (record md, proposal yaml, diff) for Detail, and raw
  `proposals/merge-*.yaml` for cluster groups (structured YAML —
  files-as-truth, not text-parsing; `list --json` stays record-level);
  `events.jsonl` only as a wake-up signal, never as state (08 §7.1).
  *(Amended 2026-07-18 — U16/§11 Y-19 item 1, survey P2b: while a
  Detail page is open for record N, a background task warms record
  N+1's own Reads bundle — the exact record the queue-walk would land
  on next (the SAME computation the queue walk's redirect uses, one
  shared function, `record_page.next_in_bucket`) — so the post-confirm `HX-Redirect` hop can skip
  this subprocess-read stall. Zero model cost: this is CLI reads +
  server render only, never a `claude -p` call. CRITICAL staleness
  rule, satisfied by construction, never by a timer: a warmed entry is
  valid ONLY while stamped against the CURRENT generation of the
  **Refresh** bullet's own hub below — the SAME single mechanism every
  refresh push (a watchfiles-detected change OR a verb completion)
  already funnels through, so this adds no second signal path. The
  gate is deliberately GLOBAL, not scoped to the touched record: ANY
  refresh invalidates the ENTIRE (single-slot) warm cache, because the
  survey's §2 Q3 P3a loaded-surface-budget indicator (landing
  separately, tracked as Y-20/U17) means routing one record can change
  what an UNRELATED record's own rendering should show — once that
  datum exists, a per-record invalidation would be unsound for that
  reason alone, so this item builds the coarse rule from the start
  rather than narrowing it later and having to re-derive why. A
  cache miss (never warmed, or warmed-then-invalidated) falls straight
  through to an ordinary fresh read — there is no code path that can
  serve a stale bundle, only a hit-at-the-observed-generation or a
  miss.)*
- **Refresh**: `watchfiles` in the server over every bucket's
  `pending/` + `proposals/` dirs and `events.jsonl`, debounced
  ~300 ms; changes push an **SSE event** to connected pages. The client
  waits for 1.5 seconds without another in-scope change, verb-completion
  refresh or Iterate pane proposal event before refreshing;
  once a full reload starts, further events cannot restart it. Inbox
  refreshes its list in place; other pages reload through the Y-16 hold
  checks, preserving unsaved settings and dismissable messages. A held
  refresh releases when its last hold clears, after the quiet period.
  A 10 s client poll is the fallback when SSE is disconnected. Any verb completion forces a
  push. External mutations (a concurrent `/self-learn:review`
  session, verb- or reconcile-driven pulls — the post-13 ledger has
  no autosync watcher) surface the same way. If the record
  open in Detail disappears (resolved elsewhere), Detail shows a
  "resolved elsewhere" banner and swaps to the Bucket page — **and if
  that record was under active iteration, the pane session is
  interrupted first (the banner implies the interrupt — P3-8,
  carried)**. No locks, no leases: concurrent surfaces stay coherent
  because files are the only truth (07 §3).
- **Verb invocation** (carried verbatim from the TUI revision — this
  block closed P1-4 and is view-layer-independent): subprocess
  `self-learn <verb> <id> [--dest …] [--note …] [--collapse …]`, exit
  status + stderr captured. Outcome renders from the verb's exit
  status and the subsequent file-state refresh — never by parsing
  human-formatted stdout (07 §4 contract 2). **Execution model**:
  verbs run async so the UI never blocks, but strictly **serialized —
  one verb subprocess at a time** server-wide (concurrent verbs would
  race the git index; multiple browser tabs make this MORE important,
  not less); while one runs, navigation stays live, further resolution
  submissions are disabled with a visible "applying…" state (SSE), and
  bulk loops render per-item progress. If the record under **active
  iteration** is resolved — by keypress *or* by a bulk loop reaching
  it — the check lives **at verb dispatch**, not at the keyboard: the
  server **first interrupts the session** (§4.2 ladder, ≤5 s worst
  case — re-derived 2026-07-18 as ladder ≤2.5 s + bounded close
  ≤2.5 s under the tuned constants), then runs the verb — never concurrently (the pane agent holds
  live write permission on the exact files the verb is about to
  `git mv`/`git rm`; an unserialized agent write could resurrect a
  resolved record as a duplicate pending file). Sentinel
  hold/heartbeat/release is entirely inside the verb (08 §1); the
  server holds nothing, so a service up for weeks holds the autosync
  pause for zero seconds beyond each verb's own window (07 §4
  contract 4 by construction).
- **Deep-link + launcher**: the notification's click action runs
  `self-learn-ui-open [--record <id>]` — a tiny script and **the only
  WM/browser-aware file**: it ensures the service is up
  (`systemctl --user start self-learn-ui.service` if not), then
  focuses the existing app window (`hyprctl dispatch focuswindow` on
  the pinned window class) or launches the chromeless app window with
  the tokened URL (`/record/<id>?token=…`), falling back to plain
  `xdg-open` (correct-but-untidy: a normal tab). Degraded behavior
  elsewhere is "new tab each time". Deep-link edge cases carried
  (P1-9c): a multi-id worker-run notification deep-links to the
  **first id** in its `record_ids`; an id already resolved by click
  time lands on that record's Bucket page with a "resolved elsewhere"
  banner, or Front if the bucket can't be derived.
  *(Amended 2026-07-18 — §11 Y-14; reworked same day at the blind
  spec review: the launcher gains a **readiness wait**, closing the
  cold-start 403 race that idle-exit turns from once-per-boot into
  routine: `systemctl --user start` returns when the process
  spawns, BEFORE the server process mints and writes the new
  per-start token (app build code writes it, then uvicorn binds) —
  a launcher that reads the token file immediately opens a
  stale-token URL and lands on the 403 page. Pinned sequence:
  snapshot service state and current token bytes BEFORE starting;
  if the snapshot state was **anything other than `active`**
  (inactive, failed, activating, deactivating — a click landing in
  an idle-exit shutdown drain is a cold start too) AND the start
  command succeeded, poll inside one ≤5 s budget for BOTH: token
  content that differs from the snapshot (or first appears), THEN a
  successful TCP connect on `127.0.0.1:<port>` (the token is
  written before the bind — freshness alone can release into
  connection-refused). An unchanged token WITH a successful connect
  also counts as ready (delta R2, the double-click case: a second
  launcher snapshots the already-fresh token and would otherwise
  burn the full budget waiting for a change that never comes). On
  timeout, proceed with whatever is
  readable — the existing 403-page-names-the-launcher degradation,
  not a new failure mode. A warm (`active`) service skips the wait
  entirely; systemd-absent hosts never enter it.)*
- **Notifications** (sender side; carried): M2's pinned notifier is
  unchanged until G-3 lands. At G-3, the emission point swaps to the
  detached helper `self-learn-notify` (`notify-send -A open --wait`,
  verified semantics, environment memo) whose click action now runs
  `self-learn-ui-open --record <id>` (dated 08 §7.1 pointer updated —
  §10). Worker code passes the same ids it already logs. swaync
  renders actions natively; without an action-capable daemon the
  helper degrades to informative-only, exactly M2's behavior.
  *(Amended 2026-11-01, S-127, the user's answer 1 of the
  attention round: the worker sends no notification any more. The one
  popup left is a login hold: `overseer.notify.send(...,
  kind="hold.credentials")`, called by the steward, the overseer and
  `serve` for a `LOGIN_FIX` or `API_KEY_FIX` cause, runs
  `self-learn-notify --line … --page /inbox`, whose click action runs
  `self-learn-ui-open --page /inbox`; every other kind spawns nothing
  and waits in the tray's inbox. The `--ids` form and its
  `--record <id>` action remain in the helper with no caller.)*
- **Server-owned state**: none in the repo. A log at
  `<cache>/ui.log` (size-capped like `worker.log`), the compiled
  `pane-doctrine.md` (§4.2), and the runtime token file. No config
  file in v1 — env vars only (§4.4). *(`<cache>` re-based 2026-07-17
  to the doc-13 home-namespaced cache dir — §11 Y-3; the literal
  `~/.cache/claude-skills/self-learn/` of the original revision is
  the pre-13 path and is dead.)* *(Amended 2026-07-17, item 7 — §11
  Y-13: plus ONE in-memory transient, the pane proposal slot —
  §4.5's server-held pending proposal; never persisted, cleared per
  §4.5's exhaustive clear-set, gone on restart by construction.)*
- **Inbox routes, envelopes and the ask runner** *(added 2026-10-31 —
  lane `ui-workspace`, S-125; the frozen contract is
  `attention-design-r2.md` §4.7 and §4.8)*. The inbox lives in its own
  router (`ui/inbox_routes.py`): `GET /inbox`, `/inbox/list`,
  `/inbox/<id>` and its `workspace`, `evidence` and `conversation`
  partials, `/inbox/case/<case id>` (a nightly review's "Why?", read-only;
  S-138), `/overseer-report[/<date>]`; `POST /inbox/seen-all`,
  `/inbox/<id>/{seen,answer,undo,feedback,run,fix,check-login,ask,ask/stop}`
  and `POST /navigate`. The middleware is unchanged: every POST needs the
  cookie and `HX-Request`. Reads are `attention --json` and `attention
  packet <id> --json` through `ui/ledger.py` (`attention --json` exiting 1
  with JSON printed is a read, not a failure; `packet` exiting 2 is an
  unknown item). Mutations are `attention answer|undo|feedback|seen|run|fix`
  through the existing `VerbRunner`. The reply text never rides argv: it
  is written 0600 under `<cache>/ui/reply-*.txt`, passed as
  `--text-file` and deleted after the run.
  - **Envelopes** on the existing `/events` stream: `{"type":"ask",
    "item":…, <the CLI event>}` for every NDJSON line of an ask turn,
    then `{"type":"ask","item":…,"ev":"end","exit":<code>}`;
    `{"type":"attention","state":…,"counts":…,"ids":[…]}` after any
    attention verb and every 30 s while a page is connected (an
    in-process ticker that reads nothing while no client is connected);
    `{"type":"navigate","path":…}` after `POST /navigate`. `app.js`
    follows `navigate` with `location.assign` only for same-origin
    paths under `/inbox` or `/overseer-report`; on inbox pages it hands
    `ask` and `attention` envelopes and the refresh push to `inbox.js`
    instead of reloading the page.
  - **`POST /navigate`** (`path=`) returns 204 when at least one SSE
    client received the envelope, 409 when none is connected, 400 for a
    path outside `/inbox` and `/overseer-report`. The launcher's
    `--page <path>` (validated against the same prefixes; anything else
    exits 2) opens the tokened `http://127.0.0.1:<port><path>` in a
    fresh window; when a window is already open it POSTs `/navigate`
    with `curl --max-time 2`, the cookie passed on stdin
    (`--header @-`, never argv), and focuses the window on 204, or
    opens the URL on any other outcome.
  - **The ask runner** (`ui/ask_runner.py`) sits beside the verb runner
    and never waits behind its one-verb lock. `RealAskRunner` spawns
    `self-learn ask <id> --message-file - --stream` in its own process
    group and relays each line; at most one turn per item (a second
    POST gets 409 and "Still answering your last question") and at most
    two across the UI. A watchdog stops a turn at `ask.timeout_secs`
    plus 30 s (SIGTERM to the group, SIGKILL after 5 s). **Stop** writes
    the item's stop marker (`self_learn.ask.request_stop`) before the
    SIGTERM, so the CLI seals "stopped by you". `attention check-login`
    runs through the same runner. Shutdown stops every turn. An
    in-flight turn is a sixth leg of the idle predicate above: the
    server does not idle-exit while an agent is answering.
    `SELF_LEARN_UI_FAKE_ASK=1` swaps in `FakeAskRunner`, which plays a
    scripted reply and seals its rows through `workspace.append`, so no
    model is called; only the walk world `attention` (§7) sets it, and
    the app logs one line at start when it is on.

## 4. The adjudication pane

*Note 2026-10-31 (attention round, lane `ask-agent`): the inbox's "ask about
this" agent (`17-invocation-runbook.md` §1c) is a separate surface beside the
Iterate pane, not a mode of it. It runs through the CLI's invocation seam on the
`ask` surface, reads only (no write tool, no Bash, no Grep), is keyed to one
inbox item rather than one record, and writes nothing but its draft rows into
that item's workspace transcript. `ui/engine/sdk.py` and this section's charter
are unchanged by it.*

### 4.1 Engine decision — SDK default, empirically re-grounded

07 §3 recorded the pane as "a small Agent SDK session". The TUI
revision inverted that to a `cli` default on grounds that included a
false auth fact (corrected 2026-07-12 — empirical-test memo). This
revision **restores the Agent SDK as the default engine**, per the
user's binding V3 and probes run before these pins froze
(`research/2026-07-12-sdk-pane-probes.md`):

| | `sdk` engine — `claude-agent-sdk` (Python) — **default** | `cli` engine — `claude -p` stream-json — specced alternative |
|---|---|---|
| Auth / economics | Identical — both resolve the same credential chain, subscription OAuth included (empirical-test memo) | Identical |
| Token-level streaming | **Verified empirically** (probes memo, probe 1): `include_partial_messages=True` emits raw Anthropic stream events before the final message; granularity is chunk-level (~5 Hz, ~14 words/delta over a ~150-word answer) — smooth live rendering, not per-token | `--include-partial-messages` verified live on 2.1.207 |
| Permission surface | **In-process `can_use_tool` callback, verified empirically** (probes memo, probe 2): fires per tool call with absolute paths, denial reason surfaces to the agent, denials fail closed and land in `ResultMessage.permission_denials`. Caveats pinned in §4.3: callback requires `ClaudeSDKClient` streaming mode, and a gated tool listed in `allowed_tools` is auto-approved **before** the callback runs | flag rules only; PreToolUse-guard fallback |
| Model fallback / caps | **Verified empirically 2026-07-12** (phase-A reviewer, dataclass introspection on installed 0.2.116): `ClaudeAgentOptions` exposes `fallback_model`, `max_turns`, `max_budget_usd` as real fields. (This also corrects the grounding memo's doc-derived "the Agent SDK has no fallback equivalent" — false on the pinned stack; dated correction landed there.) Re-verified against the resolved SDK version at build (10 §1 ledger) | `--fallback-model`, `--max-budget-usd`, `--max-turns` verified live |
| Interface stability | semver'd typed library (version-pinned, 10 §1) | stream-json protocol, versioned with the CLI |
| Uniformity | Second dependency (bundled CLI binary rides the wheel; `cli_path` can point at the system CLI) | One engine family with the worker |

**Decision: the `sdk` engine is the default; the `cli` engine is the
recorded alternative behind the same seam.** Grounds: the user's
binding V3 (restoring the original directive, whose earlier reversal
leaned on the falsified auth claim); `canUseTool` — the charter (§4.3)
enforced as an exact-file allowlist *in process*, structurally
stronger than flag rules; one language across CLI, server, and engine.
The `cli` engine is kept **specced, not built** (mirror of the old
P1-11 economy — a solo maintainer should not keep a second engine
green): `SELF_LEARN_PANE_ENGINE=cli` exits with "engine not built —
see 09 §4.1". Its spec is the TUI revision's §4 invocation pin set
(git history; 10 §5 carries the pointer), and it is the terminal rung
of the §4.3 fallback ladder.

**`PaneEngine` interface** (the seam both implementations satisfy;
carried verbatim): `start(item_context) → session`, `send(text)`,
`interrupt()`, `close()`, plus an async event stream of:
`block_start(kind)`, `text_delta(str)` (absent → per-block fallback),
`tool_use(name, target_path)`, `file_changed(path)`,
`result(status, cost_usd | null, error | null)`. The UI renders
events; it never reaches around the engine to the transport. The
browser sees these events re-emitted over SSE; the transcript region
appends `text_delta`s live and re-renders each block server-side
(markdown → HTML) at `block_start`/`result` boundaries — live text is
plain, finished blocks are typeset (the standard streaming-chat
pattern; no client-side markdown dependency).

### 4.2 Session lifecycle

- **Fresh session per Iterate** (07 §3, unchanged). No resume across
  Iterates: adjudication context is small and rebuilt from files, and
  a stale session's view of edited files is a liability. Session
  persistence off (SDK option; verified at build — these ephemeral
  sessions must not pollute resume lists). *(Amended 2026-07-17,
  item 7 — §11 Y-13: the bucket pane (§2.2) is the same lifecycle —
  fresh session per open, ephemeral transcript, same engine, same
  caps — differing only in its first-message context (§4.5) and its
  zero write allowance (§4.3). "One live session at a time" below
  covers BOTH variants: bucket pane and record pane never coexist;
  opening either while the other runs takes the existing armed
  interrupt prompt.)*
- **Start is non-blocking** *(added 2026-07-18 — feedback round 2
  item 1; §11 Y-15; reworked the same day after the amendment's own
  blind spec review returned NOT SOUND — findings folded in place,
  the register entry carries the tally. The awaited-first-turn shape
  this replaces was a build convention — pane.py's own concurrency
  note, citing the verb runner's POST-awaits-completion pattern —
  never a spec pin; the live trial proved it wrong for a 30–90 s
  first turn: the SSE deltas published the whole time, but the
  client had no pane region to receive them until the POST
  returned)*. The **start POST** returns as soon as the session
  exists: the split renders in a **starting** state carrying a Y-9
  plain-words line ("Starting the conversation…" — written for the
  decision-maker, never a spinner alone), and the first turn drains
  in a **background task** on the server's event loop. **Claim
  before anything slow** (review F5): the live-slot guard and the
  live-slot assignment are ONE synchronous step — no `await` between
  them; context building, engine construction, and the drain all run
  after the claim (the one-live-session invariant must never depend
  on request-arrival luck). For the START POST specifically, the SSE
  pane envelopes (`pane_delta`/`pane_block`/`pane_tool`/
  `pane_result` — §3, 10 §1) are the transport for first-turn
  content — the start response carries the starting markup those
  handlers target, never transcript text; `send`'s existing
  authoritative-swap semantics (its POST response renders the
  post-turn state) are explicitly untouched (review F6). The
  starting line clears at the first streamed frame (review F7).
  **Completion delivery** (review F1, the blocker: every completion
  artifact — result footer, error strip, `r` retry, validate badge —
  is server-rendered swap content that no longer rides the start
  POST; app.js had deliberately ignored `pane_result`, so without
  this pin a failed background first turn is the silent wall
  reborn): on `pane_result`, the client re-fetches the session's own
  **pane panel GET** (`…/pane/panel` — both route families have
  one; the pane region carries its own panel URL as a data attribute
  the handler reads, never scraped from `hx-post` values — delta R3)
  and swaps the pane region; that authoritative server-rendered swap
  IS the completion mechanism, for the clean AND error legs alike,
  and is also the cleanup bound on any append-vs-swap residue,
  including a tab that reloaded mid-drain (F7). The handler
  suppresses (or defers) the swap while the pane region shows the
  armed interrupt prompt or holds a focused non-empty send input —
  the same hazard class §4.5's `[data-armed]` belt covers: never
  clobber a human mid-decision or a half-typed draft (delta R1). To
  make the completion hold on every path, the background drain
  wrapper's exception leg publishes `pane_result` too — an engine
  that dies without emitting its own result still produces at least
  one completion push; the swap is idempotent and side-effect-free,
  so a wrapper-leg publish after a handled Result is harmless
  (delta R2). No new envelope types. **Failure surfacing unchanged in substance**: an exception
  in the background drain lands the session in the SAME ENDED/error
  state the blocking path produced (§5's engine-failure row: error
  strip + `r` retry; cap statuses keep their wording), and the §4.5
  clear-set's proposing-session-error leg stays anchored to drain
  completion — the moment that, in the blocking design, coincided
  with the POST return and now stands alone. **Drain-task hygiene**
  (review F3) — both halves pinned: teardown (verb-dispatch
  interrupt, forced start, `q` close, idle teardown) cancels-or-
  awaits the background drain task BEFORE returning, so no successor
  session can claim the slot while a predecessor's drain can still
  run; AND, belt on that ordering, an **identity guard** — a drain
  whose session object is no longer the manager's current one
  publishes nothing and clears nothing (the `r`-retry same-key
  window must never let an orphaned drain wipe a successor's
  proposal slot or spray stale SSE into the new session's pane).
  **Turn serialization**: a second start POST during the background
  first turn takes the existing state machine's answer — same
  session key = "resumed" no-op re-rendering the current split
  (never a second engine); different key = the standing armed
  interrupt prompt. Mid-turn `send` is a NEW build obligation this
  amendment creates, stated as such (review F2 — the pre-Y-15
  machine had no guard because a blocking start made the window
  structurally unreachable): `send` dispatches an engine turn ONLY
  at awaiting-input; in any other state it re-renders the current
  split without touching the engine — ONE in-flight turn per
  session, ever; named test. **Esc during starting** (review F4): an
  interrupt arriving in the pre-connect window must still terminate
  the turn PROMPTLY once the engine becomes interruptible — the
  build carries an interrupt-requested latch the drain honors at its
  first post-connect boundary, or escalates through teardown; the
  mechanics are the build's, the promptness obligation is this pin;
  named test. **Not changed**: one live session server-wide (below);
  interrupt-first at verb dispatch (§3 P1-4); the Esc ladder
  (below); the Y-14 idle predicate already counts starting/streaming
  as INTERRUPTIBLE work-in-flight, so a background first turn blocks
  idle exit by the existing leg (§3); the ephemeral transcript;
  `send` at awaiting-input; the post-session `proposal validate`
  obligation, which fires when the background drain's clean result
  lands.
- **Prompt structure** (carried, P1-12): system prompt = the
  **compiled doctrine** — `routing-doctrine.md` (single source, 08 §1;
  one file, three loaders) + the **pane charter** appendix (§4.3
  rendered as prose, tracked:
  `plugins/self-learn/skills/self-learn/references/pane-charter.md`)
  *(+ third source added 2026-07-17, item 7 — §11 Y-13: the
  **surface model**, tracked
  `plugins/self-learn/skills/self-learn/references/pane-surface-model.md`
  — what the buckets/scopes/verbs/screens are and what the human
  sees, authored in the routing-doctrine §8 register per Y-9, so
  "talk to me about my buckets and routing" works without the agent
  rediscovering the system each session)*.
  Compilation is a runtime concat to `<cache>/pane-doctrine.md`
  (cache dir per §11 Y-3), re-concat when any source's mtime
  changes; the compiled artifact is cache, never tracked. Passed to the SDK as its system-prompt option (byte-stable
  across sessions by construction). **`setting_sources` explicitly
  `[]`** — no CLAUDE.md/skills/hooks ride in. This pin is load-bearing
  twice over: the empirical-test memo measured a 68k-token cache write
  when defaults load, and the probes memo (probe 3) proved that
  *unset* `setting_sources` loads the FULL user environment on this
  stack (33,972 vs 3,027 cache tokens, 13 hooks vs 0 — the documented
  "default = no settings" is false; isolation must be explicit).
  Per-item context —
  record body, proposal + diff if present, target canon excerpt (the
  same excerpt rule as the worker prompt pin, 08 §7) — rides in the
  first user message, never in the system prompt.
- **Accounts** (S-297, 02 §3a.22). The pane has tools and stays outside the one-turn order.
  Web commands receive no answer keys. Only `mine kick` passes the embedding key on to a detached run.
  Settings groups all eight controls under **Who pays for model calls**. The host reports key presence
  without values. The current line compares each month's estimates with the limits and labels the plan
  figure as the cost of equivalent API calls. These tier C settings are read-only on the page.
- **Only on the subscription** (S-290): the rule of the inbox's Ask (C8,
  `ask.env_billing`) is asked before a chat starts (`PaneEngine.refusal`). With
  an API key or token in the environment it would start with, or another provider
  than Anthropic, the chat is not started and the page shows the reason. The
  session gets the very options that were looked at. That is
  no turn and no end: nothing is written into a saved conversation, none is put
  away, and one that was to be resumed can be resumed as before; Retry then
  resumes it.
- **Caching is opportunistic economics, never a dependency** (carried;
  5-minute default TTL). The byte-stable prefix maximizes whatever
  caching the auth path provides; the design budget assumes zero cache
  hits and stays acceptable.
- **Caps**: budget `pane.max_budget_usd` (default 1.00) →
  `max_budget_usd`, turn cap `pane.max_turns` (default 15)
  → `max_turns` (settings since S-290, read when a chat opens; the names
  `SELF_LEARN_PANE_BUDGET_USD` and `SELF_LEARN_PANE_MAX_TURNS` are their
  environment rung), model `SELF_LEARN_PANE_MODEL` (default
  `sonnet`) with `fallback_model=haiku` — all
  three option fields **empirically confirmed present on 0.2.116**
  (§4.1 table; re-verify at build). Wrapper-side cap enforcement
  (count turns, kill + `result(error_*)`) exists ONLY as the
  contingency for a future SDK version dropping a field — it is not a
  co-equal build path (W-4, 2026-07-12).
- **Cost honesty** (carried): the pane footer renders the `result`
  event's cost/usage verbatim when present (subscription auth may
  report 0/absent — render what the engine reports, never invent a
  number), plus turn count.
- **Interrupt**: `Esc` → `engine.interrupt()` (the SDK's interrupt
  call; escalate to terminating the SDK client/subprocess after
  **1 s** grace, kill after **2.5 s** — ONE deadline anchored at the
  keystroke, every wait derived from it). *(Tuned 2026-07-18 from
  2 s/5 s — the T-E follow-up: the SDK fast-interrupt is ineffective
  on the subscription-auth streaming path, so the ladder is the
  COMMON Esc path, not the emergency path. Common-path worst case
  ~2.7 s; arithmetic ceiling = ladder (≤ 2.5 s, deadline-shared) +
  bounded close (≤ 2.5 s) = **5 s** — §3's verb-dispatch "≤ 5 s
  worst case" pin holds by construction. Force-close was live-proven
  non-destructive at T-E — files are truth. Same amendment, caller-
  side bounding pins (honest premises, per the gate review: the
  installed SDK already bounds these internally at ~60 s / ~20 s —
  this tightens them to keystroke scale and fixes the semantics):
  the SDK `interrupt()` ack gets the grace bound (cancel-on-timeout
  is safe there — the abandoned control request is moot once close()
  disconnects); `close()`'s `disconnect()` gets the kill bound as
  **shield-and-abandon, NEVER cancel** — a raw cancellation pierces
  the SDK transport's shielded SIGTERM/SIGKILL escalation (the
  transport's own docstring carries the caveat) and would leak a
  live wedged CLI child while the caller reports "torn down"; the
  shield keeps the caller bounded while the SDK finishes killing the
  subprocess in the background, with completion logged. Bounded-per-
  callee caveat, recorded: `wait_for` waits for the callee's
  cancellation to complete, so a callee that suppressed
  CancelledError could still stall — a per-callee contract the
  installed SDK honors, not a structural guarantee. The Y-14 idle
  monitor awaits this exact path in `teardown_parked`.)*
  Interrupting never discards file changes already written (files
  are truth; the re-render already showed them).
- **One live session at a time** server-wide (carried — same
  serialization ground as verbs). Iterate on another record while a
  session runs → armed prompt to interrupt the current one first.
- **Session end**: on `result`, the input line stays open for a
  follow-up `send` (the SDK client is multi-turn in-place); the
  transcript is ephemeral — closing the split discards it (outcomes
  live in files; 07 §3).

### 4.3 Pane permission surface (the charter)

The pane agent's job: improve the pending record and its proposal,
answer questions about the target canon. Its **hard surface**,
expressed once in code and compiled to engine config — for the `sdk`
engine: the in-process `can_use_tool` callback holding the whole
charter; for the specced `cli` engine: the flag rules (git history).
**Pinned callback mechanics (probes memo, empirically grounded):**
the engine is built on `ClaudeSDKClient` in streaming mode (the
callback refuses to run otherwise — probe footgun A; the `query()` +
finite-generator pattern closes the control channel and every
permission request dies "Stream closed" — footgun C, fails closed but
unusable); **`allowed_tools` stays empty** — a tool listed there is
auto-approved *before* the callback runs (`CanUseToolShadowedWarning`,
footgun B), so every tool call routes through the callback, which
allows/denies per the rules below; paths are canonicalized
(`realpath`) before matching; unknown stream message types are
tolerated and skipped (`RateLimitEvent` appears mid-stream on
subscription auth):

- **Read scope, pinned enforceably (W-3, 2026-07-12; scope set
  re-derived 2026-07-17 — §11 Y-2, after doc 13 split the one-repo
  topology this bullet assumed).** The enforcement reality, with
  honest attribution: probe 2 showed reads **auto-approve inside
  `cwd` and never reach the callback**; that reads *outside* `cwd` DO
  route to `can_use_tool` — and that a callback deny actually blocks
  them — was verified live by the phase-A gate re-check (out-of-cwd
  read denied, recorded in `ResultMessage.permission_denials`;
  2026-07-13). The pin therefore has two tiers: free reads inside
  `cwd` = the bucket root (the item's own subtree — harmless by
  construction); the callback **allows** `Read`/`Grep`/`Glob` on the
  three read roots pinned in §11 Y-2 (ledger tree, registered hosts'
  **canon surfaces** via the CLI-owned `canon_read_roots()` helper,
  plugin references dir) and **denies with
  reason every read outside them** (e.g. the user-scope
  `~/.claude/CLAUDE.md` — its excerpt already rides in the first user
  message per the excerpt rule; the agent is told to work from it or
  ask the human). *(The original single-root wording — "under the
  resolved `SELF_LEARN_HOME` repo tree (target canon, doctrine,
  corpus)" — described the pre-13 monorepo, where one repo held all
  three. Post-13, `SELF_LEARN_HOME` is the ledger alone; following
  the old wording verbatim would deny the analyst every canon and
  doctrine read. Y-2 is the authoritative scope set.)*
- **Allowed**: `Read`, `Grep`, `Glob` per the read-scope pin above;
  write access on **exactly** the item's own files (carried, P3-7):
  `Edit` on `pending/lrn-<id>.md` (the record always exists — granting
  `Write` would let a session recreate it whole, the resurrection
  vector §3 closes), and `Write`+`Edit` on `proposals/lrn-<id>.yaml` /
  `proposals/lrn-<id>.diff` (proposals may not exist yet) —
  absolute-path checks in the callback, no wildcards beyond the id's
  own siblings. *(Amended 2026-07-17, item 7 — §11 Y-13: this write
  allowance is the RECORD session's. A **bucket session (§2.2) holds
  zero write allowance** — it binds no single item, so there are no
  "item's own files"; the callback denies every write with a reason
  that names the record pane as the venue for edits.)*
- **Denied, structurally**: `Bash` (with it, every write restriction
  is void — E-18), `Task`, `WebSearch`, `WebFetch`, MCP (strict MCP
  config with none configured), everything else not allowed above.
  `cwd` = the bucket root. *(Amended 2026-07-17, item 7 — §11 Y-13:
  the strict MCP config now carries exactly ONE entry — the
  server's own in-process tool server (`create_sdk_mcp_server`,
  present on the pinned SDK — verified on installed 0.2.121 at
  drafting) exposing exactly one tool, §4.5's `propose_verb`. It runs
  in the server's process; there is no external transport. Every
  other MCP surface stays denied. The callback's allow-rule matches
  the tool's fully-qualified name exactly; `allowed_tools` stays
  empty (footgun B), and T-B must prove the tool call routes through
  the callback on the resolved SDK version.)*
- **No path to EXECUTE a verb** *(amended 2026-07-17, item 7 — §11
  Y-13; previously "No path to route")* (07 §4, P1): the resolution
  verbs are not tools, the CLI binary is unreachable without Bash,
  and approval is a POST from the human's window calling the verb
  from server code. §4.5's `propose_verb` is a path to *request*, not
  execute: its entire effect is rendering the armed consent bar to
  the human; the runner is invoked only by the human's confirm POST.
  Proposer ≠ approver, by construction — unchanged.
- **Post-iterate stamping and scanning** (carried verbatim —
  P1-3/P2-1/M2-21 closures): anything the pane agent writes into a
  proposal is unstamped by definition (models cannot compute
  `record_sha`), and its direct record edits bypass CLI verbs — so on
  session end, the server invokes `self-learn proposal validate <id>`
  (08 §7.1 pin): stamps `record_sha` AND secret-scans the record body
  + proposal siblings; **report-never-delete** on invalid; pinned exit
  codes 0 clean · 1 schema-invalid · 2 scan hit — never stderr
  parsing; a scan hit badges the item "scan-blocked" until a
  re-validate exits 0, and resolution verbs refuse on their own
  full-file scan regardless (P2-7 — the no-bypass backstop).
  *(Dated acceptance 2026-07-18 — §11 Y-14: the badge map is
  in-memory and does not survive an idle exit, which Y-14 makes
  routine rather than rare; the badge is advisory UI, and P2-7's
  in-verb scan is the enforcer that survives every restart.)* The verb
  commits nothing. Mid-session `file_changed` events trigger re-render
  only, never validation. Residual, named (W-8, 2026-07-12; mechanism
  updated 2026-07-17): between an agent write and the session-end
  scan, a concurrent push of the ledger — post-13 not autosync (the
  ledger has no watcher, 13 H-5) but any verb- or reconcile-driven
  push from another process — can publish the un-scanned record body
  to the private remote; on this one path the
  S-8 rider is detect-at-checkpoint, not prevent-at-write: exactly the
  accepted posture 02 §2 records (it "detects at the checkpoint
  rather than preventing at the keystroke" — P2-1). Canon remains
  protected by the resolution verbs' own scan.
- **Permission-surface fallback ladder** (rebuilt for the sdk engine):
  rung 1 = `canUseTool` exact-file callback (default; probes memo is
  the pre-build evidence, the live refusal trial T-B the build-time
  arbiter); rung 2 = the same charter as `allowed_tools`/
  `disallowed_tools` path-scoped rules (SDK options mirroring the CLI
  flags) if the callback proves unreliable; rung 3 = a PreToolUse
  guard delivered via a settings file (the organizer-guard pattern
  this repo already runs); rung 4 = the specced `cli` engine (§4.1).
  A failed verification is a pivot down this ladder, never a stall and
  never a loosened surface.

### 4.4 Configuration (complete list)

`SELF_LEARN_HOME` (existing) · `SELF_LEARN_UI_PORT` ·
`SELF_LEARN_UI_BROWSER` (launcher-only — consumed by
`self-learn-ui-open`, never by the server; X-1, 2026-07-13) ·
`SELF_LEARN_PANE_MODEL` · `SELF_LEARN_PANE_BUDGET_USD` ·
`SELF_LEARN_PANE_MAX_TURNS` (both read as settings since S-290, §4.2) ·
`SELF_LEARN_PANE_ENGINE` (`sdk` |
`cli`, default `sdk`; `cli` → exit "engine not built — 09 §4.1") ·
`SELF_LEARN_UI_IDLE_EXIT_SECONDS` *(added 2026-07-18 — §11 Y-14:
idle self-exit window, seconds; default `600` under the systemd
unit, unarmed in a foreground `serve` unless set explicitly; any
value ≤ `0` disables self-exit — pinned at the review, negatives
never error)* · `SELF_LEARN_UI_MONITOR` *(added 2026-07-18 —
feedback round 2 item 6: launcher-only — consumed by
`self-learn-ui-open`, never by the server; the same X-1 posture as
`SELF_LEARN_UI_BROWSER`. Names the monitor the launcher ensures the
app window onto after focus/launch: focuswindow by address, then —
only after `activewindow -j` confirms OUR window actually holds
focus (a JSON read, never an exit-code branch; the review's
stale-address gate: a vanished window must not move whatever the
user has focused) — `movewindow mon:<name>`, skipped when `hyprctl
clients -j`/`monitors -j` already place it there; a fresh window is
polled for ≤5 s. Unset
= compositor placement (today's behavior, zero new dispatches);
hyprctl absent or the window never appearing = silent degrade. The
value is host-specific and wired host-side after merge — never
hardcoded in the product)*.
Nothing else in v1; no config file.

### 4.5 Verb proposals from the pane *(added 2026-07-17 — feedback round 1 item 7; §11 Y-13 is the register entry)*

The pane agent can **request** a resolution; the human's standing
arm/confirm bar is the consent surface; the runner remains the single
mutation seam. Everything below is one tool, one bar, one POST.

- **The tool.** One in-process tool, `propose_verb`, served by the
  UI server's own SDK MCP server (§4.3 as amended — no external
  transport; the handler runs in server code). Signature:
  `propose_verb(verb, record_id, dest?, note?, until?)`.
  **Proposable verb set, v1 (closed list):** `route` (with optional
  `dest` from 02 §1's pinned enum — the VERB stays the enforcer of
  structural validity, e.g. a `hook` dest without stored script bytes
  refuses at the verb and the refusal renders verbatim, §5), `reject`
  (optional `note`), `defer` (optional `until`, ISO date), `graduate`.
  *(Amended 2026-07-18 — feedback round 3 item 3; §11 Y-18:)* plus
  `rehome` (required `to` — a **registered project**, named by path or
  bucket slug; the confirm rebuilds argv from the slot as
  `rehome <record-id> --to <server-resolved-path>` — 02 §2 pins the
  verb). Y-11 consistency, stated so the exclusion list stays honest:
  `rehome` may only name a target **already in hosts.yaml**, so the
  agent widens no read scope and mints no write target — exactly the
  two things the `host add` exclusion protects; an unregistered
  umbrella project stays a fact the agent tells the human, never a
  registration path.
  **Excluded, dated:** `host add` (Y-11's no-agent-path pin —
  the agent must never widen its own read scope or mint write
  targets; the design brief predated that pin and is corrected by
  this line); `route --collapse` (cluster consent has its own
  expanded-row survivor flow, and a pane proposal binding cluster
  state adds serialization surface v1 doesn't need); the telemetry
  verbs (`confirm-recurrence`, `followup done`, `link contradicts` —
  Y-4/Y-6/Y-8 rows are their consent surfaces). Extending the set is
  a dated edit to this list, never a code-only change.
- **Server-side validation, before anything renders.** The handler
  validates: verb in the closed list; `record_id` resolves to a
  PENDING record **in the session's own scope** — the record session
  may name only its own record; a bucket session may name any pending
  record in its bucket; `dest` in the pinned enum; `until` parses.
  Any failure returns a refusal string to the agent (it can correct
  itself or ask the human) and renders nothing. *(Amended 2026-07-18 —
  feedback round 2 item 3, narrowing the same-day F9 clause below:
  `dest` is also **scope-checked at intake** against the CLI's own
  scope rules — a `skill-md` proposal on a non-skill record refuses
  with a teaching string naming the record's scope and the valid
  alternatives, so an armable-but-impossible proposal never renders.
  Other structural validity — e.g. a hook dest without stored script
  bytes — stays the verb's to enforce.)* *(Amended 2026-07-18 —
  feedback round 3 item 3; §11 Y-18, following the same round-2
  intake-teaching precedent:)* `to` only applies to `rehome` and is
  validated **at intake** against the registered-project set
  (hosts.yaml, the CLI's own authority): an unregistered target
  refuses with a teaching string naming the human's register
  affordance ("the human can register it first — the Register
  control / `self-learn host add <path>`"); `to` naming the record's
  **current** bucket refuses ("already lives there — nothing to
  move"); a non-project-scoped record refuses (M1 is
  project→project only, per 02 §2's verb pin). The resolved target
  is a **server-truth field** on the bar — the handler stores the
  hosts.yaml path it resolved, never the agent's raw string.
- **One proposal at a time — refuse, never replace.** While a
  proposal slot is occupied (waiting OR armed — see the state pins
  below), further `propose_verb` calls refuse with "a proposal is
  already awaiting the human". Rationale: a replace rule would let
  the bar's content change between the human's read and their Enter —
  what-you-see-is-what-you-confirm is the arm/confirm spine's whole
  point. (Judgment row, 10 §4.)
- **Server-held proposal state** *(reworked same day after the blind
  spec review — its F2)*: the pending proposal is the surface's
  FIRST server-held armed-state precursor (the standing arm machine
  is deliberately stateless server-side — armed state lives in the
  rendered fragment). One in-memory slot beside the pane session
  manager (one live session ⇒ one slot; never persisted — a server
  restart clears it by construction). **Clear-set, exhaustive:**
  human confirm · human dismiss · the proposing session ending for
  any reason (result, interrupt, error, cap, `q`) · the record
  leaving pending (resolved elsewhere — the §3 banner path also
  clears the slot) · server restart. *(Extended 2026-07-18 — §11
  Y-18; reworked at its own blind-review fold, F2/F5:)* · the record
  leaving its **bucket** (a CLI-side `rehome` while a proposal is
  WAITING **or ARMED**). Detection is the same **render/arm-time
  staleness checks** as resolved-elsewhere — never a watcher hook:
  the ledger watcher does not re-scan bucket sets mid-run, and a
  rehome that CREATES its destination bucket fires only source-side
  file events — **extended to compare the record's current bucket
  (`locate_record`) against the slot's captured bucket**. Both the
  ARM route and the CONFIRM route make that comparison, and on
  mismatch the outcome is **clear the slot + a plain-words notice**
  (the resolved-elsewhere shape) — never a *disarm*, which is pinned
  to mean the bar survives back to WAITING: a surviving waiting bar
  would carry exactly the stale bucket facts this leg exists to
  kill, so the proposal dies and the agent re-proposes against the
  record's new home *(delta fold F10)*. The
  confirm-side check is load-bearing, not belt: the CLI verbs locate
  records across ALL buckets, so without it Enter on a stale armed
  bar would execute the verb against the record in its NEW bucket —
  compiling into a different project's canon than the bar the human
  read. Why this leg is new at all: `rehome` is the FIRST mechanism
  that makes a pending record's bucket facts mutable — every earlier
  staleness check could safely assume a pending record stays where
  it was validated. Page navigation does NOT clear
  it: any render of a page in the proposal's scope re-renders the
  waiting bar (the slot is server truth, so the bar survives
  reloads). 09 §3's server-owned-state list reads through this
  bullet (dated addition there).
- **Rendering — proposals arrive WAITING, never armed** *(reworked
  same day — the review's F1/F3 root cause: an SSE-driven swap could
  replace a human-armed bar between the human's read and their
  Enter, and the client's armed-exclusivity rule inerts keys, not
  swaps)*: a valid proposal renders a **waiting** proposal bar —
  full content visible: verb, the record's human line (Y-9), id as
  trailing metadata, destination, date, and the note rendered under
  an explicit "agent-suggested note:" label — **capped at intake**
  *(delta review R4: a display-only cap would let the human confirm
  note text they only partially read)*: the handler refuses notes
  over 200 characters with a refusal string (the agent shortens and
  retries), so **the note displayed is byte-identical to the note
  the confirm executes** — assembled from the SERVER-validated args. **Server-truth anchor: verb, record id,
  destination, and date are validated server fields; the note IS
  agent prose and is labeled as such** (the review's F7 — the bar
  never pretends otherwise). *(Added 2026-07-18 — §11 Y-18:)* a
  `rehome` bar's target joins the server-truth set (resolved
  against hosts.yaml at intake), and its leading line is Y-9
  domestic — "move this lesson to the *keyboards* project" — with
  the resolved path as trailing metadata beside the id. ⟨name⟩ is
  the registered path's **basename**, pinned (F7): slugs are
  unreadable, and when two registered projects share a basename the
  trailing resolved path is the disambiguator the human reads. The waiting bar is NOT `[data-armed]`:
  `y` (unbound until now; global-uniqueness invariant holds) arms it
  through the STANDARD armed contract — Enter executes, any other
  key disarms **back to waiting** — giving the agent's proposal
  exactly the same two-keystroke consent path as the human's own
  actions, never a shorter one. Dismissing a waiting proposal is a
  visible button on the bar (click — a rare act, the Register-button
  precedent; no key spent). Enter NEVER acts on a waiting bar.
  **Single-armed-bar invariant, now global and tested:** no rendered
  page ever contains two `[data-armed]` elements — arming anything
  (proposal included) goes through the standing exclusivity rule,
  and the SSE `pane_proposal` handler no-ops while any
  `[data-armed]` element exists (client suppression, belt) — but the
  structural brace is that the incoming bar is waiting-state, so
  even a missed suppression cannot redirect a pending Enter.
  Detail: the waiting bar renders in the standing action-bar region
  (swapping the unarmed bar only); Bucket: adjacent to the pane. The
  transcript logs only that a proposal was made (the `tool_use`
  event line); the bar carries the consent. SSE gains one envelope
  type, `pane_proposal`, **scope-gated like `refresh`** (the
  review's F8): only the record's own Detail and its bucket's Bucket
  page act on it; other pages ignore it. The envelope never carries
  bar content — the region re-fetches server-rendered.
- **Confirm / cancel.** `Enter` on the ARMED proposal bar POSTs from
  the human's window through the same routes every human-armed bar
  uses; the runner executes the verb with all standing rules —
  serialized, scan/refusal path, and **interrupt-first**: a
  confirmed resolution on the record under active iteration
  interrupts the session before the verb runs (§3, P1-4 — yes, this
  means confirming the record pane's own proposal ends that pane
  session; the transcript's final line says so in plain words).
  **Bucket sessions are exempt from interrupt-first and survive the
  confirm** *(the review's F6)*: they hold zero write allowance, so
  there is no file race to serialize against; a still-live bucket
  session learns of the executed verb the way every concurrent
  surface does — file events. A confirm on a proposal whose record
  was resolved elsewhere takes the verb's own refusal path (stderr
  verbatim, §5) and clears the slot. The tool's return to the agent
  is immediate and honest: "rendered — the human decides; you will
  not be notified of a cancel." *(Validation clause, the review's
  F9: `dest` accepts the full 02 §1 surface forms —
  `skill-md | claude-md | reference[:<file>] | new-skill:<name> |
  hook`; the handler refuses only on parse failure; structural
  validity — e.g. a hook dest without stored script bytes — stays
  the verb's to enforce, refusal rendering verbatim.)*
- **What this does NOT change.** Session-end `proposal validate`
  (§4.3) — unchanged; bucket sessions write nothing so they add no
  validate obligation (confirmed verbs scan in-verb regardless,
  P2-7). Cross-bucket batch instructions ("route everything older
  than 30 days") stay out of v1 — each proposal is one record, one
  bar, one Enter. No auto-confirm, no trusted-verb list, no consent
  bypass of any kind.

## 5. Error handling & degradation

Ordered by blast radius; the invariant throughout: **adjudication
never depends on any optional subsystem.** Approve/deny/defer work
when the worker is dead, the pane is broken, the network is down
(push failures surface from the verb, per its own pins), and
notifications are absent.

| Failure | Behavior |
|---|---|
| Pane engine start fails / `result: error_*` | Pane renders the error + `r` retry; Detail and all resolution actions unaffected. Budget/turn-cap errors render as "cap hit — r to continue in a fresh session". |
| Engine emits no `text_delta` (partial streaming unavailable or coarse) | Per-block rendering with an activity indicator — a rendering degradation, not a feature loss. |
| SSE disconnects (laptop sleep, server restart) | Client falls back to the 10 s poll and retries SSE; a thin "live updates reconnecting" strip shows meanwhile. No state is lost — files are truth. |
| Server not running at deep-link time | `self-learn-ui-open` starts the service before opening the URL; direct URL visits fail visibly (browser error) — the launcher is the pinned entry path. |
| Token cookie absent/stale (new browser, cleared cookies) | 403 page naming `self-learn-ui-open` as the fix (it re-mints the tokened URL). |
| No proposal for a record | Detail renders record-only; Iterate works from scratch (the agent generates the proposal). |
| Proposal stale (`record_sha` mismatch) | Badge + hint to Iterate; approve stays available (the verb re-validates authoritatively at apply — the badge is advisory UI, the CLI is the enforcer). |
| Verb exits non-zero (dirty target, push failure, scan refusal…) | Error strip with the verb's stderr verbatim; state re-read from files; nothing optimistic. The verb's messages are the contract — the server adds no interpretation. *(Narrow dated exception, 2026-07-18 — feedback round 3 item 1, §11 Y-16: the host-add confirm leg ONLY leads with a plain-words sentence (Y-9) and demotes the stderr to a secondary detail line — still rendered, still verbatim, visually secondary; and its error rendering PERSISTS across refresh re-renders until the user dismisses or re-arms. Every other verb stays verbatim-first.)* |
| `proposal validate` scan hit at session end | Exit-code discrimination (0/1/2); error strip shows the verb's report verbatim; record/proposal stay as written (report-never-delete); "scan-blocked" badge until a re-validate exits 0. |
| Record resolved elsewhere mid-view | SSE fires → "resolved elsewhere" banner → Bucket page; if under active iteration, the pane session is interrupted first (§3/P3-8). |
| Record file fails to read or parse — **any** failure class: I/O error (vanished mid-render, permissions), undecodable bytes, frontmatter parse error, or schema/section validation failure | Detail renders a **degraded record view** with pinned salvage layers: **id and path always; frontmatter fields only when the mapping parses; the raw body text verbatim as preformatted text; never section-parsed decision content** — under a plain-words notice ("This record's file could not be fully read."); **never a 500**. Action bar stays rendered; the verbs remain the enforcers (a verb that cannot parse the record refuses with its own message, surfaced per the verb-error row; builder note: for non-RecordError corruption some verbs today traceback rather than refuse cleanly — accepted under that row's verbatim-stderr posture). Front/Bucket lists skip-and-log the unreadable record and show a one-line count ("1 record could not be read") **sourced from `status --json`'s `unreadable` field (dated 08 §1 edit, same build) — never server-side ledger derivation (§2.1)**. **Catch-set pin (spec-gate fold):** the UI's `read_record` and the CLI's `_load_pending`/`unparseable_pending` today catch only `RecordError`; the build widens both to also catch `OSError`/`UnicodeDecodeError`/YAML parse errors — the CLI half is an 08-owned change riding this row. *(Dated addition 2026-07-18, maintenance round FW-18; blind spec gate NOT SOUND → folded: trigger widened to any read/parse failure (F4), salvage layers pinned (F3), catch-set widening named (F1), count routed through 08 §1 (F2), "always implied" softened — the never-500 posture was implied, the degraded-render behavior is new and specified here (F5).)* |
| `events.jsonl` absent/corrupt line | Skip + log; wake-ups degrade to the poll; ledger walk is truth. |
| swaync/action support absent | Notifications degrade to M2's informative-only behavior. |
| Browser has no `--app` mode / Hyprland absent | Plain tab via `xdg-open`; everything works, minus the dedicated-window feel. |
| Worker overdue / never ran | Status strip alarm (reuses the worker's own escalation thresholds); everything else functions — the surface is not the worker's supervisor. |
| *Inbox rows below added 2026-10-31 (lane `ui-workspace`, S-125; `attention-design-r2.md` §3.7).* | |
| `attention --json` fails (no JSON) | The inbox shows an error panel with the stderr text, "The inbox itself may be broken; the tray icon shows the same state.", and Retry. The front page's link reads "Inbox (?)". |
| Inbox empty | "Nothing needs you, and nothing new." plus a link to the weekly report; no list items. With no needs-you items but some decided ones, the first unseen decided item is selected and the list's "Needs you" heading stands over the line "Nothing needs you right now." (S-138). |
| Packet slow (> 1.5 s) | The item's list data renders at once; the evidence region shows "assembling…" and fills by htmx when the packet arrives. |
| Packet failed | An error block naming the failure; the question, options and reply box from the list data still work. |
| Item resolved or moved elsewhere (answered in a terminal, withdrawn, login fixed) | An `attention` envelope refreshes the list; an open item no longer listed shows "This item was resolved elsewhere (answered, withdrawn, or its condition cleared)." and offers the next one. An answer that moves the item on says where it went and offers no options. The page's own click is never reported as "elsewhere": not while its request is in flight (plus a 3 s grace), nor once its response said the item moved on or cleared. |
| Answer verb exits non-zero | The verb's message (overflow-wrapped), with the typed text kept in the box. |
| Ask: login broken / would spend money | The ask box is disabled with one plain sentence (the fix, or "Nothing was sent"); every other part of the page works. |
| Ask: timeout, turn cap, interrupted, crashed | One line saying what happened, and that the user can ask again with the conversation intact. A watchdog in the UI stops a turn the CLI did not end by itself. |
| Ask: a turn already in flight for the item, or two across the UI | 409 and "Still answering your last question." |
| Ask: ledger STOPPED | The answer streams as usual, with the line "kept on this machine until self-learn's ledger is repaired". |
| Launch refused or no terminal (`attention run`) | The verb's reason; for no terminal, the command alone in a copy block, the brief's path, and **Run it now** (for the approved item, also right after an approve click). |
| `/navigate` with no page connected, or curl fails | The launcher opens the tokened URL in a new window, as for a cold start. |

## 6. Stack selection

**Decision: FastAPI + uvicorn + Jinja2 + vendored htmx 2.0.9 + SSE +
Pygments + markdown-it-py + watchfiles, as a `systemd --user` service.
No node, no bundler, no CDN, no database.** Grounds: the DX study's
axis table (styling, iteration, agent leverage, maintainability,
testing, deep-link — all web, most decisively) under the user's
binding V1/V4; the stack is deliberately the deepest-training-data,
lowest-churn idiom available (HTML/CSS/HTTP/SSE don't churn; htmx
2.0.9 is vendored as one file and upgraded never or deliberately —
the v4 beta line is explicitly ignored). The see-judge-fix loop is
native: this environment already runs Playwright MCP and
claude-in-chrome, so build-time agents can navigate, screenshot, and
iterate on localhost directly.

- **Risks accepted, with mitigations**: (1) a localhost HTTP surface —
  mitigated by the §3 security pins (in scope v1, tested in T-A);
  (2) browser keyboard limits — mitigated by the no-chords keymap rule
  and the Vimium exclusion note; (3) htmx 4.x churn — irrelevant by
  vendoring 2.0.9; (4) **rendered content is adversarial** (records
  originate in sessions that read the web; pane blocks are model
  output) — mitigated by the §3 render-path pins (autoescape +
  `html=False` + CSP; added 2026-07-12, W-1 — this risk was missing
  from the problem-space map's security pricing and is recorded there
  as a dated correction; the pricing delta is small and does not
  disturb the platform answer).
- **The recorded runner-up is the Textual TUI** (this document's prior
  revision, git history) — switch conditions: the user re-weights
  toward total keyboard ownership / zero network surface (reversing
  V4), or a future circumstance makes running a local service
  untenable. The exposure is bounded exactly as before: the CLI, file
  formats, engines, and doctrine sit behind the surface, so a switch
  is a view-layer rewrite only.

Sections 1–5 are template/route-level by construction; only
`10-surface-build-plan.md` names library APIs.

## 7. Testing & acceptance posture (design-level)

Detailed fixtures live in 10; the design constrains them:

- The surface's logic (state derivation from files, verb arming,
  engine event handling, charter compilation, security middleware) is
  testable headless: screen models are pure functions of a directory
  tree (throwaway `SELF_LEARN_HOME` repos, 08 rule 4), and routes are
  exercised in-process with httpx against the ASGI app, asserting
  returned partials — fast, deterministic, framework-upgrade-proof.
- The pane's permission surface gets a **live refusal check** (T-B):
  a real sdk-engine session instructed to run Bash / write outside its
  allowlist must be refused — callback construction is the cheap test,
  live refusal is the real one.
- Browser-level checks (keymap handling, SSE swaps) run via Playwright
  against a test server as acceptance items; CI stays at the
  httpx/pure-function level. Visual polish trials are acceptance
  items, not CI items.

*Amended 2026-07-25 (`drafts/ui-inflight-feedback-spec.md`, §7.1 —
gated SOUND, builder-landed):* **perceptibility moves into CI; taste
stays human.** The ratified split above held CI at the DOM/existence
level and left "is this perceptible at all" to human acceptance
trials — and that is exactly where a shipped defect class lived
(disabled controls with no visible cue, a bulk-progress emitter that
narrated nothing, ten keymap actions no test had ever pressed): no
suite could have caught them because none asserted rendering.
`page.locator("body").aria_snapshot()` inequality is now the CI
oracle for "did the perceptible state change", used alongside
targeted `to_have_css` checks where the oracle's own measured blind
spot (opacity/colour/cursor) applies. **This is narrower than it
sounds:** perceptibility is asserted in CI only for the feedback this
one unit introduced (in-flight disabling, the applying/bulk-progress
strip, the two never-tested banners) — roughly twenty pre-existing
feedback sites (`drafts/ui-inflight-feedback-spec.md` §9.1) remain
unasserted, and colour, opacity, contrast, geometry, occlusion, and
`text-transform` casing stay outside the automated oracle entirely
(measured: `aria_snapshot()` and `is_visible()` are both blind to
`opacity: 0`). Visual polish
proper — "does it look good" — is unchanged and stays a human
acceptance item (`10 §4`). Full reasoning and the rejected
computed-style-digest alternative: `03-decisions.md` S-20.

*Added 2026-10-31 (lane `ui-workspace`, S-125):* **the
inbox's walk world.** The inbox (§2.5) is checked after landing by the
user's walk instrument: a fresh, source-blind agent drives the page as
the person would and records, per surface, what it expected, what it
did and what it saw. That walk is not a pass/fail gate. It runs **only**
in the sandbox world `attention` (`ui/tools/sandbox_ui.py up --world
attention`), never against the live UI or ledger. The world seeds the
five shapes of `attention-design-r2.md` §2.3 into a scratch ledger: a
login hold (a steward journal row), a change to the system with a plan
(`oo7-daemon`), a change with conditions (safe-update's list), a
conflict between two statements, and a hook the overseer turned on (a
real record, routed and activated through the CLI, so undo and redo
run for real). It starts the UI with `SELF_LEARN_UI_FAKE_ASK=1` (every
ask answers from `FakeAskRunner`, no model call), with every agent
marker (`CLAUDECODE`, `CLAUDE_CODE_ENTRYPOINT`, `AI_AGENT`) removed for
the UI process only, because the walk plays the person and the ledger is
scratch, and with `systemd-run` and `systemctl` shimmed on its `PATH`
(calls logged to `shims.log`), so **Run it now**, **Open a login
terminal** and a restart launch nothing. The CI side of the inbox stays
at the httpx level (`test_inbox.py`, `test_ask_runner.py`,
`test_navigate.py`, one test building the world in a child process).

## 8. What is deliberately absent

- **No approval bypass** through the pane (07 §5; P1). No
  batch-approve of heterogeneous items.
- **No SPA, no node toolchain, no client build step, no database** —
  server-rendered pages, one vendored htmx file, one small `app.js`;
  no state that isn't a file (plus the runtime token).
- **No remote bind, no multi-user auth in v1** — 127.0.0.1 only; team
  scale is 06's staged path, not a v1 latch.
- **No dashboards/scores** — the status strip and the `/report`
  screen (§11 Y-12) render counted facts with 04's honesty labels
  only; nothing modeled (counted-not-modeled, 04). *Amended 2026-11-01
  (S-137): "no charts in v1" is now "no modelled numbers".
  A chart is allowed when every mark draws a count the CLI computed;
  there is never a target, a score, a forecast or a fitted line; each
  chart has a "Show as a table" view holding every value and a
  narrow variant that reads at a 390 px width. Charts are drawn on the
  server as inline SVG (`charts.py`): no chart library, no script.*
- **No in-surface capture** (`teach` lives where the lesson happens;
  this is the adjudication surface, not a fifth producer).
- **No notification ownership** — the server never sends
  notifications; it is their destination.

## 9. Extensibility posture (team scale, 06-horizon)

The web substrate widens naturally: provenance fields already render
(§2.3); PR-based routing authority would swap the verb the action bar
arms behind the same armed-bar UX; a Stage-2 team deployment binds the
same app wider behind real auth (the v1 token middleware is the seam);
the sdk engine default is already the shape an API-key team deployment
wants. Multi-user presence stays out until Stage 2 exists — files +
SSE make eventual coherence the default anyway.

## 10. Corpus amendments this revision necessitates

To land as dated edits at each named site (this cycle's phase 2);
until landed, this list is authoritative:

1. **07 §3** — dated amendment: the destination surface is re-decided
   from the problem-space cycle — a localhost server-rendered web app
   in a dedicated (chromeless app) window; "the resident window is the
   point" is refined per the user's binding V2 to "ambient presence in
   a dedicated window"; the pane engine returns to the Agent SDK
   (binding V3), closing the loop on 07 §3's original sentence. 07's
   title line gains a pointer ("TUI" → the recorded vision's surface,
   since revised — see 09).
2. **08 §7.1 notification pointer** — the G-3 click action becomes
   `self-learn-ui-open --record <id>` (was `self-learn-tui-open`);
   payload, template, events line all byte-unchanged.
3. **02 §3 storage layout** — the transient-state line updates: the
   surface's state is `ui.log` + compiled `pane-doctrine.md` under
   `~/.cache/claude-skills/self-learn/`, plus the runtime token under
   `$XDG_RUNTIME_DIR/self-learn/` (replacing the socket entry — the
   socket subsystem is deleted in the web revision).
4. **03-decisions G-3 row** — dated note: platform re-decided
   2026-07-12 (web surface, SDK pane engine) via the post-correction
   problem-space cycle with binding user answers; 09/10 renamed;
   trigger unchanged.
5. **README** — doc-table rows for 09/10 renamed + revision-log entry
   for this cycle.
6. *(added 2026-07-14, landed same day)* **Decision-support contract**:
   02 §1 gains the optional `card:` map; routing-doctrine.md gains §8 +
   the `card-sections.yaml` registry (single source of the section set
   and each section's generation prompt); `validate_proposal` shape-
   checks the map; /self-learn:review renders cards card-sections-first.
   §2.3 above consumes it. Origin: first real review session
   (2026-07-14) — E-3 honeymoon verdict revised to "throughput pass,
   comprehension fail"; the user's venue verdict ("the REPL is
   definitively not the right venue for review") is recorded as G-3
   trigger evidence, with the build still gated on M2 (the worker fills
   the surface).

Already-landed amendments from the TUI revision that this revision
**keeps consuming unchanged** (no re-landing needed): 08 §1 `--json`
hardening fields; 02 §1 `already_canon`; 08 §7.1 `proposal validate`
(+ P2-7 full-file scan on resolution verbs); 08 §1 `--no-push` +
terminal push; 08 §1 sentinel clarification. These were substrate
amendments and are platform-independent — exactly why they were
landed in 08/02, not in 09.

No settled decision's *inputs* change beyond the G-3 row itself: the
07 §4 contracts are honored, not amended; the platform/engine
amendments revise vision details (07 §3) under a recorded user
decision. If a reviewer finds otherwise, that finding reopens the
register per P10 before anything lands.

## 11. 2026-07-17 amendment set (post-11/12/13/M3 re-ground)

*This spec froze 2026-07-13 (cards amendment 07-14). Four structural
changes landed after it: doc 11 (telemetry & lifecycle — recurrence
suspects, "not holding" cards, follow-ups, contradicts), doc 12 (the
transcript miner + its R3 web-UI rider), doc 13 (ledger cutover to
`~/.self-learn` + the §7.3 product extraction), and M3 (hook + new-
skill compilers, shipped and live — v1.1). This set re-grounds every
pin those changes touched and folds the session-measured UX lessons
(E-21 presenter contamination; the doubly-proven jargon failure).
Tagged Y-n; each item names its consuming section. The G-3 trigger
(M2 shipped + worker proven) fired 2026-07-15 and M3's completion
removed the last competing workstream — the build gate is open.*

- **Y-1 · Topology re-ground (13 §7.3).** The product — CLI, plugin,
  this corpus, and the UI package this spec designs — lives in the
  standalone product repo (`AlexK-Notable/self-learn`,
  `~/repos/self-learn`). `SELF_LEARN_HOME` resolves to the **ledger**
  repo (`~/.self-learn`, its own git repo): buckets, telemetry,
  `hosts.yaml`. Target canon lives in **registered host repos**
  (`hosts.yaml`: `skills_root` + `projects[].path`). The deployed
  skill/commands/hooks are `~/.claude` symlinks into the product repo.
  Every section that assumed the pre-13 monorepo (one repo = ledger +
  canon + corpus) reads through this item.
- **Y-2 · Pane read scope, re-derived (consumes §4.3's W-3 tiers;
  replaces its scope set; revised same day after the gate-zero blind
  review read the first draft as a prospective loosening — the
  narrowed form below is what the register records).** Three allowed
  read roots, each resolved and `realpath`-canonicalized at session
  start, matched as path prefixes: **(1)** the resolved
  `SELF_LEARN_HOME` tree (the ledger — records, proposals,
  telemetry; `cwd` = bucket root stays inside it); **(2)** each
  registered host's **canon surfaces only — never the whole host
  repo**: the skill trees under `skills_root`
  (`plugins/*/skills/*/` — SKILL.md + references), each project
  host's compile-target files (CLAUDE.md, LEARNINGS.md, its
  reference-file dirs), and the **hook-canon dirs** (13 §7.3/D1:
  `<skills_root>/hooks/self-learn/` for project/user-scope guards,
  `plugins/*/hooks/` for skill-scope — a pane session on a
  hook-destination record must be able to read existing guards for
  overlap checks; delta-review fold 2026-07-17) — enumerated by
  **one CLI-owned helper**
  (`canon_read_roots()`, built at 10 U0; the pane callback imports
  it, never keeps a second list — P2-4); **(3)** the plugin
  `references/` dir (routing-doctrine.md, card-sections.yaml,
  pane-charter.md), resolved relative to the ui package's own
  installed location — never via `SELF_LEARN_HOME`. Everything else:
  deny with reason (user-scope `~/.claude/CLAUDE.md` stays
  excerpt-only in the first user message — unchanged). **Why
  canon-surfaces, not host roots** (the gate-zero finding, accepted):
  `host add` consents to *compilers writing managed sections* — it
  was never consent for a model-backed session to read an entire
  repo tree, untracked files included; whole-root reads would have
  silently widened with every future registration (and Y-11 actively
  encourages registering foreign repos). Canon surfaces are exactly
  what the analyst must quote and diff against (already-canon
  checks, target excerpts); anything beyond them, the agent asks the
  human — deny-with-reason is the ask. Companion (U0):
  `host add` prints a one-line consent note naming the consequence
  ("registers this repo's canon surfaces as compile targets and
  analyst-readable"). Write scope is UNCHANGED (the item's own
  files, exact-path — §4.3).
- **Y-3 · Transient-state paths re-based (13 §6 / H-4).** `<cache>` =
  `${XDG_CACHE_HOME:-~/.cache}/self-learn/home-<sha256(resolved
  SELF_LEARN_HOME)[:8]>/` — the CLI already owns this derivation as
  one function; the ui package **imports it, never reimplements it**
  (P2-4's one-computation rule). Lives there: `ui.log`,
  `pane-doctrine.md`, and the X-8/X-12 token-file fallback. The
  runtime token's primary home stays `$XDG_RUNTIME_DIR/self-learn/`.
  02 §3's transient-state line updates accordingly (§10 item 3 is
  superseded on paths by this item).
- **Y-4 · "Is it holding?" section (11 §2.2 lands on the surface).**
  Front gains a section after the bucket walk: routed records with
  unconfirmed recurrence suspects (suspects beyond the record's own
  confirmed `recurrences`, nonce-matched — the CLI's existing
  deterministic computation, exposed via `report --json
  .recurrence_suspects`, 08 §1 dated edit; the server never
  re-derives it). Row, in plain words: "Routed <date>. Sighted <N>
  times since." Actions *(key set completed 2026-07-17 after gate
  zero — 11 §2.2's card is four-way and every way needs an
  affordance)*: **`t` tolerate** — arms `confirm-recurrence
  <id> --event <nonce> --tolerate` (note encouraged, the "why the
  rule stays"); **`c` confirm** — same verb without `--tolerate`
  (recurrence is real, fix comes later); **retire** — `g` graduate
  works directly on the row (woven into canon; supersede-style
  retirement stays session work). Revise and Escalate remain
  session work — they are *captures* (`teach --supersedes`), and §8's
  no-in-surface-capture stands; the row says so in plain words and
  shows the command. One suspect card per record, newest nonce.
  *(2026-09-11 — Q3, trial.)* Placement review — deciding whether an
  already-routed lesson's delivery still holds, or should move — folds
  into this same section under the standing review cap
  (routing-doctrine §8): **three cards or ten minutes, whichever
  first**, replacing ordinary capture cards for that slot rather than
  adding to it. The fuller evidence this needs (opportunity/delivery/
  outcome distinctions, decision-ready reasons) is forward work
  (`14-forward-work-map.md`), not built this sprint — today's row
  states only recurrence.
- **Y-5 · Miner section (12 R3/A1, binding).** The Front page gains a
  miner block: last-run age + staleness on the status strip (§2.1),
  and an expandable run list (per-run: outcome, trigger, scanned,
  landed, folded, recurrences — the A1 journal rendered verbatim) via
  `mine status --json` — **which already exists (shipped with the miner,
  M2.5; gate-zero correction 2026-07-17: the first draft wrongly
  listed it as new substrate)** — emitting the pinned `{last_run,
  stale, runs: […]}`; the journal file stays the
  truth and the CLI owns staleness derivation ("CLI parity precedes
  the UI", 12 A1). Exactly **one action**: force-run, which runs
  `self-learn mine kick` (R3's one-action pin — nothing else is
  actionable from the miner block). *(2026-12-24: it used to await
  `mine run` itself, which held the one-at-a-time verb queue for the
  whole pass, so an Approve clicked meanwhile waited silently, and was
  killed after 30 minutes. `mine kick` (12 §8 R2) returns at once, no
  limit of the server's applies to the run, and Home opens on one line
  saying what came of the click, from the verb's `outcome`: asked for,
  started, already asked for, already running, on hold, or switched
  off. The run is then followed in the Jobs section and the run list; an
  accepted request that never became a run is named there with its reason
  (`mine status`'s `refused_request`). The refresh watcher also watches the
  miner's and the host's cache journals, so an open Home shows either end
  even when the ledger did not change.)* Mined pending records carry a
  "mined" provenance badge on rows and Detail (from `list --json
  .source`, 08 §1 edit) — provenance display, zero behavioral
  difference (12's L0 rung: mined cards adjudicate identically).
- **Y-6 · Follow-ups.** The status strip shows the open-follow-ups
  count (`status --json .open_followups`, existing); a small
  read-only list from `report --json .open_followups` — **which already
  exists** (rows `{id, bucket, action, unblocks_on, note, routed_at}`
  — gate-zero correction 2026-07-17: the first draft wrongly pinned a
  new conflicting shape; the surface consumes the existing one) —
  renders each with `followup done <id>` arming. Counted facts;
  no aging alarms in v1.
- **Y-7 · Hook & new-skill proposals on Detail.** Consumed at §2.3
  region 2 (amended in place): full stored script + replay examples
  for `hook`; scaffold preview for `new-skill:<name>`; M3
  verbatim-apply caption instead of the regenerate-at-apply caption —
  the one documented exception (08 M3 pins) surfaces truthfully.
- **Y-8 · Contradiction edges (11 §2.4).** Detail renders a
  proposal's `contradicts:` list in plain words ("this conflicts with
  <target>") above the action bar. After a successful `route`, the
  response partial offers each accepted edge as its own armed action
  — `link contradicts <id> <target>` — analyst proposes, the human
  accepts per edge, only the verb writes. Declining an edge is just
  not arming it.
- **Y-9 · Human-language-first rendering (pinned UX rule; evidence:
  E-21 measured presenter contamination live, and the 2026-07-16
  review session's "i don't even know what you mean by a guard").**
  Across every screen: the leading text of any row or card is the
  proposal's leading card section (registry order) or the record
  title — never an id, enum value, or scope slug; `lrn-…` ids,
  destination enums, and bucket slugs render as trailing/footer
  metadata. Group headers and action labels are plain words (the
  §2.2 display-label rule generalized). The **pane charter authored
  at build (§4.3/10 U5) must include the routing-doctrine §8
  register**: pane prose renders directly to the decision-maker, so
  system vocabulary in pane output is a defect, not a style choice.
- **Y-10 · Color never the sole carrier (accessibility pin) + dark
  theme in v1.** Every badge/status distinction (fresh/stale,
  scan-blocked, deferred, mined, already-canon, unregistered-host,
  applying/error) carries a text label or glyph — hue alone is
  forbidden. Grounds: the standing user theme is daltonized;
  hue-only signals would be invisible by construction to this
  surface's own user. Dark/light via `prefers-color-scheme` is
  **promoted from the 10 §3 polish backlog into U3 scope** (CSS
  custom-properties block; styling is cheap here — the promotion is
  dated and deliberate).
- **Y-11 · Unregistered-host flow (live case: the first organically
  mined card sits in a foreign bucket today).** A record whose
  bucket has no `hosts.yaml` registration renders an "unregistered
  project" notice on Bucket and Detail with the exact copyable
  command (`self-learn host add <path>`). Resolution arming stays
  available — the verb is the enforcer and its refusal renders
  verbatim (§5 row added). v1 does **not** arm `host add` from the
  surface: registration is a canon-target decision, deliberately
  human + CLI (10 §4 row added). Data: `list --json
  .host_registered` (08 §1 edit).
  **Amended 2026-07-17 (feedback round 1 item 5; reworked same day
  after its blind spec review — findings folded below):** the 10 §4
  row's own revisit condition — "explicit user ask" — fired,
  near-verbatim: *"I should essentially be able to do everything I
  need to do via UI and not have to open a terminal."* The v1
  rationale conflated the DECISION with the HAND: registration
  remains a canon-target decision and remains the human's, but a UI
  arm/confirm round-trip IS the human deciding — the surface may now
  arm `host add <path>`. Grounding: `host add` is strictly LESS
  consequential than the already-armed `route` (ledger-only commit,
  no push, no compile, trivially unwound via `host remove`), so §1's
  arm rationale covers it with margin. Build pins (each a folded
  review finding):
  - **Path provenance (security):** the armed path is SERVER-derived
    from the record's own bucket `meta.yaml`
    (`ledger.project_path_for`, the same derivation
    `host_add_command` already uses) — NEVER a client-submitted
    value. A client field may pick the post-success return page (a
    constrained relative shape), nothing more.
  - **Consent visibility:** the CLI prints its consent line on
    stdout, which the verb runner discards by contract (§3) — so the
    ARM STATE must itself render the consequence in plain words:
    registering makes the project a canon WRITE target (managed
    section compiled in on the next route) and makes it
    analyst-READABLE (pane read scope widens via
    `canon_read_roots()`), plus the exact command that will run.
  - **Surface shape:** "same runner" holds at the subprocess seam
    only; the arming machine is record-scoped, so host-add gets the
    surface's FIRST bucket-scoped arm/disarm/confirm route triple and
    an id-less armed rendering (same `.action-bar[data-armed]`
    contract, so Enter-confirms / any-key-disarms works unchanged).
  - **Scope limitation:** derivable only for PROJECT buckets;
    skill/user-scope unregistered notices keep their prose fallback
    (no candidate path exists — a skills-root registration is a
    different invocation).
  - **Post-success:** confirm force-refreshes the bucket scope and
    redirects back to the arming page (Detail if armed from a record,
    else the Bucket page); the notice disappears because
    `host_registered` re-reads true.
  - **No affordance key:** deliberately NO keymap entry —
    registration is a rare, once-per-project act; the keymap stays
    lean (dated choice, not an omission).
  - **No agent path:** §4.3's "no path to route" extends verbatim to
    `host add` — the pane agent must never be able to widen its own
    read scope or mint write targets.
  Corollary, the generalized principle, now with an auditable
  predicate: any surface text asking the user to run a terminal
  command is a defect unless recorded here as exempt. T-A carries a
  template-source assertion: the only `self-learn …` command literals
  in templates are the EXEMPT LIST — (a) `teach --supersedes` in the
  holding row's session-note (capture is deliberately out of surface
  scope, §8/Y-4), (b) verb stderr rendered verbatim in error strips
  (§5 pins the server adds no interpretation), (c) the 403 page's
  `self-learn-ui-open` recovery line (no session to arm from).
  **Amended 2026-07-18 (feedback round 3 items 1+2):** the confirm's
  error leg and the arm state gain their own pins at Y-16 (persistent,
  plain-words failure rendering — a narrow dated §5 exception scoped
  to this leg) and Y-17 (server-derived `needs_init` banner variant
  arming `host add --init`); the build pins above otherwise stand
  unchanged.
- **Y-12 · `/report` screen.** One read-only page rendering `report
  --json` **plus `status --json`'s `metrics` and `supply_mix` blocks
  (gate-zero correction 2026-07-17: those two live in status, not
  report — the screen merges the two pinned reads, deriving
  nothing)**: the 04 metrics with their honesty labels, supply mix,
  mined accept rate, supersede rate, routed-live rows with
  recurrence counts, telemetry counters. Reached by a Front link
  (no dedicated key). No charts, no scores, no derived numbers the
  CLI didn't compute (04 counted-not-modeled; §8 amended in place).
  **Amended 2026-11-01 (S-137): the screen is the Health
  page.** Reached by the "Health" link in the shared header. Top to
  bottom: four tiles (rules in use and in how many places; lessons
  waiting for a decision and how long the oldest has waited; the typical
  wait; rules later corrected, of those put to use), three charts ("Is
  it keeping up?" — lessons waiting at each day's end, 28 days; "Where
  do lessons come from?" — ranked bars from `supply_mix`; "What got
  decided, night by night" — stacked columns by outcome group, 21
  nights), a table of the rules in use, each listed by its own words
  (`routed_live[].title`) never by its id, with where it lives, how long
  it has been in use and how often it was seen again (most seen first;
  `?q=` filters on the server, `?all=1` lifts the row limit), the rules
  seen again (sightings not yet decided; the rules table's "Confirmed
  again" column counts the confirmed ones), the open follow-ups, the
  lessons put off for later (with how overdue), and folds for the
  dismissed sightings, whether the rules reach where the assistant reads
  them, the size of the instruction files, and the lessons by place;
  and a closed fold "All counters, with their names" for checking against
  the command line (every key of `report --json`, `metrics` and
  `supply_mix`; rates as percentages; a list of rows as its entry count).
  The rules filter is an htmx `hx-get` (only the list is swapped and the
  address is pushed): `app.js`'s submit guard cancels any form submit
  htmx does not take. **No raw JSON is shown.** A number the CLI did not send
  reads "not known", never zero. A `null` day in the series is a gap in
  the line. The page's only counting is the length of a list the CLI
  sent. The same two Home charts ("Is it keeping up?", "What got
  decided") come from `partials/home_charts.html`, fed the same
  `series`.

- **Y-13 · Agentic chat panes with verb proposals (feedback round 1
  item 7 — G-3's second act; design brief
  `feedback/2026-07-17-chat-panes-design-brief.md`).** The user's
  directive, near-verbatim: a chat window on Bucket AND per-record,
  system-aware ("the contexts it should be ready to talk to me
  about — my buckets, the lesson, routing"), and able to act
  ("shouldn't just be a chat bot. if i tell it to route to a
  different bucket, for example, it should be able to do that").
  **Invariant treatment: refines, never repeals, "only the human
  routes"** — the agent gains a path to REQUEST (one tool that
  renders the standing armed bar), never a path to EXECUTE (the verb
  runs only off the human's confirm POST); 07 §3's bullet carries the
  dated refinement note. Normative mechanism lives at §4.5; consuming
  amendments: §1 (`p` key), §2.2 (bucket pane), §2.4 (proposal bar on
  the iterate split), §4.2 (surface-model third prompt source; bucket
  session = same lifecycle), §4.3 (single in-process MCP tool server;
  "no path to execute"; bucket sessions hold zero write allowance).
  Decisions of record, each dated here: **(1)** proposable set =
  route/reject/defer/graduate ONLY — `host add` excluded (Y-11's
  no-agent-path pin overrides the brief's suggestion), collapse and
  the telemetry verbs excluded v1; **(2)** refuse-not-replace while
  the proposal slot is occupied (what-you-see-is-what-you-confirm);
  **(3)** ONE live session globally across both pane variants (the
  brief's default posture, adopted; revisit only on felt cramping in
  use); **(4)** bucket sessions read-and-propose only, exempt from
  interrupt-first (zero writes ⇒ no race), surviving confirms;
  **(5)** bucket-pane first-message context = bucket summary +
  grouped pending rows (leading human line per Y-9, id as metadata,
  destination, freshness, deferred/cluster tags), capped at 50 rows
  with an honest truncation line — ambiguity about which record an
  instruction means is a clarifying question, never a guess
  (doctrine §8); **(6)** mechanism grounded empirically at drafting:
  `tool`/`create_sdk_mcp_server`/`mcp_servers` all present on
  installed SDK 0.2.121 — T-B must still prove the callback sees the
  tool call on the resolved build version (footgun B lineage);
  **(7 — added at the same-day rework, after this amendment's own
  blind spec review returned NEEDS REWORK; findings folded in
  place):** proposals render WAITING, never armed — the human's `y`
  arms, Enter confirms (two keystrokes, exact parity with the
  human's own actions; kills the replace-under-Enter race the
  review's F1 proved reachable through the stateless client-side
  arm machine); the pending proposal is a server-held single
  in-memory slot with an exhaustive clear-set (F2); single-armed-bar
  -per-document is now a tested invariant (F3); `pane_proposal` SSE
  is scope-gated (F8); the note renders as labeled agent prose,
  display-capped (F7).
  Substrate: NO new CLI fields — the pane consumes `list --json`
  shapes the surface already reads; the surface-model reference file
  is new tracked prose (authored at 10 U12 — corrected at the
  rework; the first draft said U5, a task already closed).

- **Y-14 · Idle lifecycle — resident while in use** *(added
  2026-07-18; the queued idle-lifecycle refinement on the ratified
  roadmap: UI-completion → packaging, Go parked. Reworked the same
  day after its own blind spec review returned NOT SOUND — 4 MAJOR
  / 2 MINOR, all folded: the awaiting-input hole, the request-clock
  stamp point, the honest casualty list, the systemd-absent arming
  rule, the not-`active` cold-start condition, the TCP readiness
  probe)*. The user's requirement, near-verbatim: the server should
  "live and die appropriately for users so they don't have to
  manage it themselves". Decisions of record: **(1)** the server
  self-exits cleanly on a five-legged idle predicate (normative
  text at §3's server bullet: no SSE subscribers, no in-flight
  requests, runner between verbs, no INTERRUPTIBLE pane session,
  request-completion clock aged past the window); the window is
  `SELF_LEARN_UI_IDLE_EXIT_SECONDS` (default 600; ≤0 disables —
  §4.4); **(2)** exit mechanism is uvicorn's ``should_exit``
  flag → graceful shutdown → a genuine return → exit 0 — no new
  systemd semantics: `Restart=on-failure` already reads a clean exit
  as "stay down" and crash-restart is unchanged *(corrected
  2026-07-18 at the U13 live trial — the drafted SIGTERM-to-self
  exits 143 via uvicorn's capture_signals re-raise and gets
  RESTARTED; see §3)*; **(3)** the launcher — already
  the only start path a user touches (notification click,
  `.desktop` entry) — is the resurrection path, and gains the
  readiness wait (§3's launcher bullet: fresh token THEN TCP
  connect, cold ⟺ snapshot state not `active`), which also closes
  a PRE-EXISTING cold-boot 403 race the resident posture had been
  masking; **(4)** systemd **socket activation was considered and
  rejected**: it does not fix the token race (the token is written
  by app code, not handed off with a socket), adds unit plumbing to
  a file users install by symlink, and the launcher already owns
  cold-start; **(5 — the review's F1 judgment call, resolved toward
  the user's requirement):** only an INTERRUPTIBLE session
  (starting/streaming/interrupting) blocks exit; a session parked
  at awaiting-input with zero clients for the full window is torn
  down through the standard teardown before exit — 09 §4.2 already
  pins the transcript as ephemeral, and the alternative (any
  non-ENDED session blocks) silently re-creates resident-forever
  for anyone who ever iterates and closes the window without `q`,
  which is the most common walk-away path; **(6)** self-exit arms
  only under the systemd unit (`INVOCATION_ID` detection) —
  foreground `serve` on systemd-absent hosts (10 §5) has no
  resurrection path and stays resident unless the env var is set
  explicitly. Substrate: no CLI changes, no storage changes; one
  env var, one unit-comment re-word, launcher edit, ~60 lines of
  server code (10 §3 U13).

- **Y-15 · Non-blocking pane start** *(added 2026-07-18 — feedback
  round 2 item 1, `feedback/2026-07-18-ui-feedback-02.md`; own spec
  gate before build per the standing discipline. Reworked the same
  day after its own blind spec review returned NOT SOUND — 1
  BLOCKER / 3 MAJOR / 4 MINOR / 1 NIT, all folded in place; the
  review verified the resumed-no-op, armed-prompt, Y-14-leg, and
  validate-timing claims of the first draft as honest — those
  stand)*. The user's words, live-hit on the bucket pane: *"'open
  bucket chat' doesn't seem to do anything … there was no indication
  that anything was happening after i clicked the button. it should
  pop open the interaction window and let it have some kind of
  loading message or stream the response or something."* Root cause,
  verified in code: the pane manager's start awaited the ENTIRE
  first agent turn (30–90 s real model) and the split only rendered
  from the POST response — the `pane_*` SSE frames published the
  whole time into a client with no region to receive them. Decisions
  of record: **(1)** the start POST returns immediately with the
  split in a **starting** state (a Y-9 plain-words line, never a
  bare spinner); the live-slot claim is synchronous — no `await`
  between guard and assignment (F5); **(2)** the first turn drains
  as a server-side background task; the existing SSE stream carries
  first-turn content — no new envelope types, no protocol change —
  scoped to the START POST only; `send`'s authoritative-swap
  semantics untouched (F6); **(3 — the review's F1 BLOCKER,
  resolved):** completion delivery is the `pane_result`-triggered
  re-fetch of the session's pane panel GET, whose server-rendered
  swap is authoritative for clean and error legs alike (app.js had
  deliberately ignored `pane_result`; without this, the error
  strip / `r` retry / result footer / validate badge — all POST-swap
  content — never arrive, and a failed background first turn is the
  silent wall reborn); the drain wrapper's exception leg publishes
  `pane_result` so the swap fires on every completion path; the
  same swap bounds append-vs-swap residue, incl. a mid-drain reload
  (F7); **(4)** a background-drain exception lands the SAME
  ENDED/error state the blocking path produced (§5 row unchanged),
  with the §4.5 clear-set's error leg anchored at drain completion —
  in the blocking design that moment coincided with the POST return;
  it now stands alone; **(5)** drain-task disposal pinned (F3):
  teardown cancels-or-awaits the background drain before returning,
  AND an identity guard keeps a no-longer-current drain from
  publishing or clearing against a successor (the `r`-retry same-key
  window); **(6)** turn serialization: same-key start = "resumed"
  no-op and different-key = armed prompt (the existing machine's
  answer, stated); mid-turn `send` = no engine dispatch — a NEW
  build obligation, stated as such (F2: the old machine had no
  guard; the blocking start merely made the window unreachable) —
  named test; Esc during starting must terminate the turn promptly
  once the engine becomes interruptible (F4) — named test; **(7)**
  explicitly NOT reopened: one live session server-wide,
  interrupt-first, Y-14's INTERRUPTIBLE idle leg (a starting/
  streaming background drain blocks idle exit), awaiting-input
  `send` semantics, the ephemeral transcript. **Re-trial set (F8)**,
  named here for the live gate: **(i)** bucket-chat button → split
  renders < 1 s and the stream fills live (browser); **(ii)** forced
  background-drain failure → error strip + `r` retry render at
  completion; **(iii)** Esc during starting terminates the turn
  promptly. Delta-gate residuals folded same day (SOUND verdict,
  three one-sentence pins now in §4.2's completion block): the
  completion swap defers around an armed prompt or a half-typed
  draft (R1), is idempotent/at-least-once (R2), and reads its panel
  URL from the pane region's own data attribute (R3). Consuming
  sections: §2.2 (bucket pane), §2.4 (iterate split), §4.2
  (normative start contract); 10 §1's SSE row carries the build-plan
  side. Substrate: no CLI change, no SSE-protocol change — server
  code, templates, and app.js's `pane_result` completion handler
  only.

- **Y-16 · Failed registration must be readable — persistent,
  plain-words error** *(added 2026-07-18 — feedback round 3 item 1,
  `feedback/2026-07-18-ui-feedback-03.md`; live-hit: the user's
  keyboards registration — Confirm → a red strip flashed too fast to
  read → the bar cycled back to the unregistered notice. Reworked
  the same day after the amendment's own blind spec review returned
  NOT SOUND — findings folded in place: the reload-chokepoint defer
  (F3), the confirm-in-flight leg + the ordering ruling (F4), the
  armed-bar release rule (F5), the corrected required copy (F2),
  the deliberate staleness pin (F9). The review independently
  CONFIRMED the code-read wipe diagnosis below — that part
  stands. Delta residuals folded same day: the twice-corrected
  copy (F11), the widened staleness pin (F12).)*. Two defects,
  two pins:
  **(1) Persistence.** The failed host-add confirm's error rendering
  PERSISTS until the user dismisses it (an explicit dismiss
  affordance on the error rendering — reusing the existing disarm
  route's notice re-render, no fourth route) or re-arms
  registration. The wipe mechanism must be PINNED EMPIRICALLY at
  build — reproduce the vanish browser-level and log the finding in
  10's appendix BEFORE fixing. The code-read prime suspect: the
  runner's forced post-verb refresh push fires on success AND
  failure (10 §1 "forced push after every verb return"), `host add`
  argv carries no `lrn-` id so the push scope is `front`, and
  app.js treats a front-scoped `refresh` as a broadcast answered
  with a full `window.location.reload()` — re-rendering the bar
  from files and erasing the just-swapped error partial. The second
  candidate — the any-key-disarms keyup — reads as implausible in
  code (the error leg renders `data-armed="false"`), but the brace
  is cheap and one mechanism covers both. **The defer lives at the
  client's single `reload()` CHOKEPOINT** (F3): every
  client-initiated full reload routes through one function and
  defers there, so ALL present and future reload paths are covered
  structurally — at fold time three exist (the SSE `refresh`
  handler, the 10 s poll fallback, and the `pane_proposal`
  handler's reload legs — the host-add bar renders on both pages
  where proposal reloads fire, and the `[data-armed]` belt does
  NOT protect the error leg, which renders unarmed); that
  enumeration is informative, never normative — the chokepoint is
  the pin. The defer predicate has three legs; the reload defers
  while ANY holds: **(a)** a **`[data-verb-error]`** element is in
  the document (the error rendering carries the marker); **(b)** a
  verb-confirm POST is in flight on the page — a client-side flag
  set at form submit, cleared at swap settle — because the runner
  queues the failure push BEFORE the confirm route renders the
  error partial, so the SSE frame can beat the htmx swap and a
  marker-only predicate re-creates the original symptom (F4);
  **(c)** any `[data-armed="true"]` bar exists — releasing on
  re-arm would reload over the fresh armed bar, the exact
  never-clobber-a-human-mid-decision hazard of the Y-15 delta-R1
  precedent this extends (F5). **Deferred, not dropped**: the
  reload fires when no leg holds — on dismiss, or after an armed
  bar resolves. Deliberate staleness pin (F9; widened at the delta
  review, F12 — the pin's scope is the PREDICATE, not just the
  error): legs (b) and (c) defer with no error displayed at all,
  and leg (c) is a page-global behavior change stated here
  explicitly — ANY `[data-armed="true"]` bar, for any verb on the
  page, now defers ALL broadcast reloads (pre-fold, only the pane
  completion swap deferred around armed). While any leg holds, the
  page may go stale against the files — accepted, including the
  abandoned-tab bound: a tab left with an armed bar defers
  indefinitely (nothing times an armed bar out). Acceptable
  because files stay truth, every hold has a user-reachable
  release, and no inter-leg deadlock exists — (b) clears at swap
  settle on its own, dismiss removes (a), disarm-or-resolve
  removes (c); the released reload re-syncs.
  The server-side push itself is
  UNCHANGED — §5's "state re-read from files; nothing optimistic"
  stands; the exemption is the client's render of the error, never
  the push. Honesty pins: the error is render-state, not
  server-held state — navigating away discards it (deliberate; no
  error slot to leak); and every OTHER verb's error strip plausibly
  dies to the same reload path — the chokepoint defer covers them
  for free and is
  encouraged, but only the host-add leg gets fixtures this cycle
  (M1-lean; a broader sweep is its own item if it recurs live).
  Testable: T-A asserts the rendered error partial (marker +
  content + dismiss); the reload-defer is proven at the U14
  browser-level re-trial (the error survives a forced refresh push
  while rendered), and the empirical wipe-pin must rule EXPLICITLY
  on the SSE-frame-vs-swap ordering (the F4 pre-render race)
  before the defense is accepted.
  *(Amended 2026-11-01, S-139 gate r1: two more producers and one
  more leg. The settings page's "Saved." line carries `[data-verb-success]`
  (leg f) and a refused save's strip `[data-verb-error]` (leg a), each with a
  Dismiss button that removes the message and releases the held reload — so
  the settings holds have a user-reachable release, not navigation only. A
  **(g)** leg: any `[data-setting-dirty]` form, a setting field whose value
  differs from the stored one, defers the reload, because a reload would throw
  away what is being typed (the leg (c) hazard); taking the edit back, or
  saving it, releases it. `app.js` listens for `self-learn:release-reload`
  to re-check the predicate when a message is dismissed or an edit is taken
  back, where no htmx swap settles.)*
  **(2) Plain words (Y-9) — the NARROW dated §5 exception.** The
  failed-registration leg leads with a human sentence; required
  content: **registration did not complete** (exact copy the
  builder's — the content is binding, the wording is not; twice
  corrected at review: the first draft's "nothing was changed" is
  FALSE in the Y-17 half-init residue and the HalfWrittenError leg
  (F2), and the first fold's "the project was not registered" plus
  its "you can try again" are BOTH false in the HalfWritten leg —
  hosts.yaml on disk already contains the entry, `host_registered`
  reads true on the next render, and the idempotent re-add
  early-returns without repairing the missing commit (F11).
  "Did not complete" is true in every failure leg; the demoted
  stderr detail carries the state facts and the repair —
  HalfWritten's own message already names both). The
  CLI stderr renders BELOW it as a secondary detail line — still
  verbatim, still visible without interaction, visually demoted.
  Why the exception is justified: registration is the surface's
  ONBOARDING moment — the person it renders to has, by
  construction, not yet integrated this project into the system,
  and "a git-mode canon host must be committable (doc 13 §4
  two-phase routing)" is system vocabulary aimed at spec readers, not at them
  (the Y-9 jargon failure's third live instance). §5's
  verbatim-first pin stands for every other verb: those stderr
  lines name records and verbs the adjudicating user is already
  holding. Scope: the host-add confirm leg ONLY; the §5 row
  carries the dated exception note. Substrate: no CLI change;
  consuming code is routes.py's host-add triple,
  `host_add_bar.html`, and app.js's reload paths. Build unit:
  10 §3 U14.

- **Y-17 · Git init on register, disclosed — `--init` lives in the
  CLI** *(added 2026-07-18 — feedback round 3 item 2; the user's
  ruling verbatim: "make it clear that a git init will be performed
  when a user chooses to register a new project that isn't already
  a repo through the UI". Reworked the same day after the
  amendment's own blind spec review returned NOT SOUND — findings
  folded in place: the F1 consent invariant (BLOCKER), the F6
  refusal ordering, the F7 zero-commit residue, the F8 file-path
  refusal. Delta residuals folded same day: the honest
  client-supplied-bit sentence (F10), the one-directional
  divergence pin (F13))*. The committability invariant stands —
  canon writes are commits; audit, rollback, and recompile all diff
  against git (13 §4) — and the flow absorbs the gap instead of
  refusing at the human. Decisions of record:
  **(1) Where the init lives: the CLI.** `self-learn host add
  --init <path>` — the verb performs `git init` + an empty root
  commit at the exact path BEFORE its existing validation, which
  then runs unchanged. Grounds: the UI stays a thin caller — only
  the verb writes; a server-side `git init` pre-step would mint a
  second repo mutator outside the verb seam and split the edge
  cases across two codebases; terminal users get the same
  affordance for free; validation keeps its single enforcement
  point. Rejected: the UI-side pre-step (above), and a standalone
  init verb (two arms for one human decision).
  **(2) The predicate is "repo ROOT", CLI-owned, imported.** One
  new CLI-owned helper decides both sides of the seam: is the
  exact resolved path itself a git repository root (`git -C <path>
  rev-parse --show-toplevel` resolving to the path itself)? The
  existing is-inside-work-tree check answers TRUE for a path
  swallowed by a PARENT repo's work tree and cannot carry this
  decision. The ui package imports the helper (the
  `canon_read_roots()` posture — P2-4, never a second
  implementation).
  **(3) `--init` semantics — the matrix (each row a named CLI
  test):** ordering first (F6): the pure-argument, read-only
  refusals — kind validity, ledger-home existence — run BEFORE the
  init leg, exactly as they run first today (an invalid kind must
  never leave an initialized repo behind); path validation and the
  already-registered idempotency stay after it · path IS already a
  repo root — a ZERO-COMMIT repo counts as a root (F7) → no-op,
  the add proceeds normally (refusal rejected deliberately: an
  arm→confirm race — the path becoming a repo between the two
  POSTs — must not fail the confirm; no-op also preserves `host
  add`'s idempotency) ·
  path exists as a directory and is NOT a repo root — INCLUDING
  inside another
  repo's work tree → `git init` at the exact path + an empty root
  commit (pinned subject: `self-learn: init for host
  registration`), then normal validation + add; nested repos are
  acceptable and intended (the live case: `~/repos/keyboards`
  around `zmk-config-offsetkey/` — git treats the inner repo as an
  untracked boundary), and init-at-the-exact-path is what makes
  registration mean "THIS path is the committable canon host",
  never the accident of a parent repo · path does not exist OR is
  a regular file → clean refusal in the verb's own words, never a
  fall-through to raw git stderr (F8) — `--init` initializes
  existing directories only; it creates nothing ·
  root-commit failure (unset git identity is the realistic case) →
  non-zero exit with git's stderr and NO hosts.yaml mutation;
  honesty pins: init is not transactional with the add — a failed
  add after a successful init leaves the path initialized, which
  is harmless, and the retry no-ops the init leg; further (F7),
  since a zero-commit repo counts as a root, the root commit is
  **best-effort-ONCE** — after a failed empty commit the retry
  skips the init leg entirely and the pinned subject may never
  exist for that host; tests must not assert its existence on the
  retry path · without
  `--init`: behavior byte-unchanged.
  **(4) UI side (Y-11's posture holds throughout).** The arm route
  derives `needs_init` SERVER-side via the imported repo-root
  helper on the server-derived path — never a client field. When
  `needs_init`: the ARM banner carries, beside the existing consent
  consequence, the disclosure sentence — required content: **a new
  git repository will be created at <path> (`git init`) as part of
  registering** (plain words, Y-9; exact copy the builder's) — and
  the displayed command line shows the real argv
  (`self-learn host add --init <path>`). **Consent invariant (the
  review's F1 BLOCKER, resolved): the executed argv includes
  `--init` only when (a) the ARM rendering actually displayed the
  init disclosure AND (b) the confirm-time re-derivation still
  holds; ANY mismatch in either direction runs PLAIN `host add`.**
  Both race directions pinned: becomes-repo (disclosure was shown,
  path a root by confirm) → `--init` dropped, the plain add
  registers; goes-stale (NO disclosure shown, path a non-root by
  confirm) → the plain add runs, the CLI's committability refusal
  flows into Y-16's error leg, and the user re-arms and NOW sees
  the disclosure — never a silent init, because a confirm-only
  re-derivation would execute an argv the human never read
  (what-you-read-is-what-runs, the same doctrine the proposal
  confirm pins). The becomes-repo direction does run LESS than
  the human read (`--init` displayed, plain add executed) — that
  divergence is deliberate and ONE-directional (delta review
  F13): the executed argv may be WEAKER than the displayed one,
  never stronger; weaker-than-read is the only direction read-run
  divergence is ever permitted. Statelessly operationalized: the
  arm-with-disclosure rendering posts through its own confirm
  variant — a separate confirm route or a server-rendered marker
  field, builder's choice; the path itself stays server-derived
  either way (Y-11 posture), and because the re-derivation gates
  leg (b), a stale or forged marker can never CAUSE an init on a
  repo-root path — the worst mismatch outcome is a clean refusal.
  The argv is
  otherwise unchanged. Client-supplied surface, stated honestly
  (delta review F10 — the previous "nothing but the return-page
  record id" was false under the marker-field choice): the client
  supplies the return-page record id PLUS, on disclosure arms
  only, the one disclosure bit — as the marker field or as the
  disclosure confirm route, whichever operationalization the
  builder picked (the route choice carries the same one bit).
  Bounded: that bit can only ever WEAKEN execution toward plain
  `host add` / a clean refusal, never strengthen it — leg (b)'s
  re-derivation gates every init. When the path is not a repo root
  because a PARENT repo swallows it, `needs_init` is TRUE — the UI
  discloses and inits the exact path rather than silently
  registering a host whose canon commits would land in the parent.
  Substrate: one CLI flag + one CLI helper (cli package, built
  with the U14 cycle; 13 §3 carries the CLI-side dated mirror);
  the consent line is unchanged. Open point, recorded not pinned:
  terminal `host add` WITHOUT `--init` on a path inside a parent
  work tree still passes today's is-inside-work-tree validation
  and registers a host whose commits land in the parent repo —
  tightening that predicate to repo-root is a separate CLI ruling,
  not smuggled in here.

- **Y-18 · Record re-home — verb, pane proposability, and the
  ancestor-project judgment** *(added 2026-07-18 — feedback round 3
  item 3, `feedback/2026-07-18-ui-feedback-03.md`; the round-3
  items-1/2 author's parallel worktree holds Y-16, Y-17, and U14, so
  this entry renumbered Y-17→Y-18 at its blind-review fold; its
  blind review returned NOT SOUND — 1 BLOCKER / 2 MAJOR / 4 MINOR /
  2 NIT, all folded in place same day)*. The user's
  directive, near-verbatim: *"anything that got registered as a
  lesson for zmk-config-offsetkey should have been registered under
  repos/keyboards… i'd like it to be a bit smarter about this and
  make choices the way that I would."* A record's bucket is fixed at
  capture time from the session cwd; until now neither the analyst
  nor the human could move it. Two halves, one dated set:
  **Mechanism (the verb — normative pin at 02 §2):**
  `self-learn rehome <id> --to <path-or-slug>` moves a PENDING
  record between **registered project** buckets. One `git mv` of the
  record file, one ledger commit
  (`self-learn: rehome lrn-… → projects/<slug>`), target bucket dirs
  + `meta.yaml` created if absent (13 §3); the record's bytes —
  including `scope: project` — are untouched. **Proposal siblings
  are swept, never moved** (decision of record): the analyst's
  destination judgment is bucket-relative and `record_sha` staleness
  cannot catch a move (the hash is of record content, which did not
  change), so a carried sibling would render an honest-looking stale
  card; the worker re-proposes in the new home — and the same commit
  sweeps any `merge-*.yaml` in the source bucket naming the record
  (fold F3: partial clusters are invalid, 02 §1; matches the
  resolution sweep). Refusals check
  **status, never existence** (locate/find machinery also sees
  `resolved/`): unknown id · not pending · target unregistered
  (refusal names `host add` as the human's repair) · target ==
  current bucket · id already present in the target bucket, checked
  before any bucket creation (fold F4 — collision guard) ·
  non-project scope (M1 is project→project only;
  user-scope target and cross-scope moves are dated future work).
  **Judgment (doctrine):** routing-doctrine §3 gains the
  ancestor-project clause — when a lesson's firing range extends
  beyond its repo, the nearest registered ANCESTOR project may be
  the narrowest surface that still fires, honestly applied; the
  analyst proposes a re-home naming the evidence (which trigger
  elements live outside the repo). One file teaches all three
  consumers (M2 worker, review skill, pane — the doctrine compile's
  mtime rule picks it up without code changes).
  Surface decisions of record, each dated here: **(1)** `rehome`
  joins the §4.5 closed proposable list with required `to`,
  validated AT INTAKE against hosts.yaml (the round-2
  teach-the-agent-at-proposal-time precedent) — Y-11's no-agent-path
  pin holds because only already-registered targets are nameable;
  **(2)** the waiting → `y` → Enter spine is byte-unchanged; the
  confirm rebuilds argv from the slot (`rehome <id> --to
  <resolved-path>`), target rendered as server truth, leading line
  Y-9 domestic ("move this lesson to the *keyboards* project" —
  ⟨name⟩ pinned as the registered path's basename, the trailing
  resolved path disambiguating shared basenames, fold F7);
  **(3)** **no human-side re-home control in M1** — agent-proposal
  plus the CLI verb are the two hands; a direct picker key would
  spend keymap surface on a rare act (the Y-11 no-affordance-key
  precedent) and needs target-cycling machinery v1 doesn't have.
  Revisit condition, auditable: an explicit user ask or a live
  session where the human wanted a move and no pane was open;
  **(4)** the §4.5 staleness machinery gains the bucket-change leg —
  WAITING and ARMED alike: the arm and confirm routes both
  re-compare the slot's captured bucket against the record's current
  bucket, and on mismatch **clear the slot + render a plain-words
  notice** — never a disarm, whose pinned meaning is
  survives-to-waiting, i.e. a bar still carrying the stale bucket
  facts (delta fold F10) — because rehome is the first mechanism
  that makes a pending record's bucket facts mutable (fold F2;
  detection is render/arm-time checks, never a watcher hook —
  fold F5);
  **(5)** NO proposal-YAML field — a batch-analyst re-home
  recommendation is prose in `rationale`/card, the mechanics are the
  pane path or the CLI (doctrine §5 pins it so M2 workers never
  invent a key). Post-confirm surface behavior: Detail keeps working
  (record lookup is id-based, bucket-independent) and both source
  and destination bucket pages refresh off the standard file events;
  after a confirmed rehome from a record pane, the review goes on in
  the queue it was in: the next lesson of the bucket the record LEFT
  (picked before the verb), the bucket-clear notice when none waits
  there, or that bucket's page when the lesson list could not be read.
  *(Amended 2026-12-24, UI-B7. Before, the redirect resolved in the
  record's NEW bucket, so the human followed the lesson to its new home
  (fold F8); that dropped them into another project's queue, or said the
  bucket was clear while lessons still waited in theirs.)*
  Substrate: no `list --json` change — bucket membership is already
  the pinned `bucket` field; build lands as 10 §3 U15.
- **Y-19 · Queue-walk trio — next-record prefetch, worker Force-run,
  first-row auto-select + focus** *(added 2026-07-18 — U16, sourced from
  `docs/specs/self-learn/research/2026-07-18-ux-enhancement-survey.md`
  §2 Q1/Q2 and §4's ranked shortlist items 1–3; three independent
  friction-only fixes shipped as one unit, none of them touching the
  arm→confirm decision gate)*. The survey's own frame, carried
  verbatim: reduce friction that is NOT the decision — navigation,
  staleness, waiting — never friction that IS the decision. All three
  items are client-presentational or CLI-triggering only; none spend
  model tokens, none change what a verb does, none narrow or widen the
  pane agent's authority.

  **(1) Next-record prefetch (survey P2b, shortlist #1).** Consumed at
  §3's Reads bullet (the mechanism) and §3's Refresh bullet (the
  staleness gate it rides). While Detail is open for record N, a
  background task warms record N+1's own read bundle — the exact
  record the queue walk would land on — so the post-confirm
  `HX-Redirect` hop paints without the subprocess-read stall every
  other Detail load pays. Zero model cost (CLI reads + a server render,
  never a `claude -p` turn). **CRITICAL staleness rule**, satisfied
  structurally rather than by any timer: the warm entry is stamped
  against the `RefreshHub`'s own generation counter — the SAME single
  publish point every refresh (a watchfiles-detected file change OR a
  completed verb) already funnels through (09 §3) — and is served ONLY
  when the CURRENT generation still equals the stamped one; any
  mismatch is an ordinary cache miss, never a stale render. Invalidation
  is **GLOBAL, not per-record**: ANY refresh (regardless of scope, and
  regardless of which record a completed verb touched) drops the
  entire warm cache — a single-slot cache, since the queue-walk only
  ever has one live "next" candidate. This is deliberate, not
  merely-simple: the survey's §2 Q3 P3a loaded-surface-budget
  indicator (tracked separately as Y-20/U17) means routing record X can
  change what an unrelated record Y's own rendering should show (a
  shared target surface's fill level), so a narrower per-record
  invalidation would be unsound the moment that datum exists — this
  item is built coarse from day one rather than needing a later
  widening. Y-14 interaction: the background task is one in-flight
  request, so it keeps the idle clock from aging only momentarily; a
  lost/never-completed warm entry on an idle-exit mid-prefetch is an
  ordinary cache miss, the same ephemeral-casualty posture §3 already
  accepts for the pane proposal slot and the scan-blocked badge map —
  never a correctness issue, since the generation gate is what proves
  correctness, not the cache's survival.

  **(2) Worker Force-run (survey P2a, shortlist #2).** Consumed at
  §2.1 (the Front-page button). The missing symmetric affordance to the
  miner's own Force-run — the survey's "single most surprising
  finding" was that the M2 proposal drafter, the thing the entire
  surface exists to adjudicate, had no UI trigger at all. `self-learn
  worker kick` (never `worker run`) is the exact verb: per 08 §7.1 it
  is itself a short-lived trigger that `setsid`-spawns the real
  analysis pass DETACHED before returning, so awaiting it in the verb
  runner never holds the server resident for the whole coalesce+analyze
  window — Y-14's idle-exit posture is respected by construction, not
  by a special case in this route. (The miner's own button awaited the
  whole pass until 2026-12-24; it now runs `mine kick`, Y-5.) Double-click safety is CLI-owned
  (the kick's own flock + `worker.window` absorption — outcomes
  `spawned` \| `absorbed-window` \| `absorbed-race` \| `disabled`), not
  a client-side guard, mirroring the miner's own button, which carries
  none either.

  **(3) First-row auto-select + guaranteed focus (survey P1a, shortlist
  #3).** Consumed at §1's keyboard-accelerators bullet. On every list
  screen (Front, Bucket), the first actionable row carries the
  `.selected` cursor from load, not only after the first `w`/`s`
  press, and the content region is guaranteed programmatic focus on
  load and after every queue-walk hop — closing the "no visible cursor,
  no signal keys are live" soft dead-end the survey named (Y-9-adjacent:
  orientation, not decision content). Presentational only — no
  staleness surface, nothing here is a file read. The mechanism must
  never steal focus from a live pane's send input, nor fight the U14
  armed-bar/error-strip focus behaviors: it acts only when nothing has
  already, legitimately, taken focus (the untouched document default),
  and a pre-selected row is styled as a neutral cursor, never an
  endorsement — the record is merely oldest, not recommended (the
  survey's own steelman against this item).

  Substrate: no CLI change, no `list --json`/`status --json` shape
  change, no new SSE envelope type. All three items are UI-package-only
  (`plugins/self-learn/ui/`); build lands as 10 §3 U16.

**Substrate edits this set requires elsewhere** (same discipline as
§10 — until landed, this list is authoritative; corrected after gate
zero 2026-07-17 against the live CLI): **08 §1** dated edit — the
genuinely NEW fields are `list --json` +`bucket`, `+host_registered`,
`+source`; `report --json` +`recurrence_suspects`; the CLI-owned
`canon_read_roots()` helper + the `host add` consent line (Y-2);
optional-if-cheap `status --json .sections_over_cap` for a
graduation-opener banner — all built as 10's U0. Already existing and
merely CONSUMED (the first draft mis-listed them as new): `mine
status --json` (shipped M2.5, shape `{last_run, stale, runs}`) and
`report --json .open_followups` (rows `{id, bucket, action,
unblocks_on, note, routed_at}`). **12 R3** gains a dated pointer line;
**02 §3** transient-state pointer per Y-3. 03's register: the gate-
zero blind review DID read Y-2's first draft (whole-host-root reads)
as a prospective loosening — per this paragraph's own rule that
finding reopened the register; the resolution is the narrowed
canon-surfaces scope now in Y-2, recorded as a dated 03 note on the
G-3 row (pending user ratification — the user may still choose the
wider posture; the narrow one is the conservative default).
- **Y-20 · Loaded-surface budget indicator at the routing decision**
  *(added 2026-07-18 — UX-enhancement survey item 4 / Q3 P3a; 08 §1
  `surface_fill` field; 10 §3 U17; 02 §4 cross-ref)*: at the moment of
  routing, Detail shows **in plain words how full the destination
  managed section already is** — "this skill-md section already holds
  8 of its 10 entries" — so the narrowest-surface bias (routing-doctrine
  §3), the entire basis of the routing decision, is a **visible fact**
  rather than doctrine the human is trusted to remember (RD §8: the card
  equips a human *deciding*). Decisions of record, each dated here:
  **(1) Data** — a new `list --json` **`surface_fill`** field (08 §1),
  CLI-computed at render by the compiler machinery through the read-only
  target resolver; the server displays it and derives nothing (the §2.1
  missing-field rule; the §5 CLI-is-enforcer posture). **(2)
  Granularity — every scope-valid candidate, but only the two CAPPED
  destinations carry a CLI datum.** Steelman for suggested-only: one
  target resolution + read, cheapest. Steelman for the full candidate
  set (chosen): the decision is a *comparison* — "route to the emptier
  surface" — and a budget that only lit the suggested destination would
  go dark exactly when the human weighs an alternative, so the Why
  region lists every candidate. **`skill-md` and `claude-md`** get their
  fill from `surface_fill`; *(corrected 2026-09-11, the placement
  amendment, reconciling A12b against policy §5 — fold r1: the sentence
  this row used to prescribe re-asserted a line `U-cap` §6.6 had already
  deleted from the shipped UI, `plugins/self-learn/ui/tests/
  test_routes.py:1202` and `test_models_detail.py:451` both assert it is
  gone.)* **`reference` is EXCLUDED from the field**
  (`target=None`, `compile_reference` is cap-free — no fill to probe; no
  builder may invent one), and the template-static line this row used to
  specify was **deleted by `U-cap` §6.6** (shipped 2026-08-24) —
  `reference` now carries the read-rate verdict, not a static sentence
  (`REFERENCE_NO_CAP_LINE` no longer exists). The routing rule the old
  line gestured at — reference is an active-demand tier, never an
  overflow sink — is stated in routing-doctrine §1 above, not rendered
  here. Cost: ≤2 capped targets per record, memoized per
  target-path per invocation (08 §1), no model tokens. Keys mirror the
  §2.3 scope filter, narrowed to the two capped destinations. **(3) Freshness — render-time, coordinated with U16, gated by
  a flag.** Fill is time-varying (it moves when *other* records route),
  so it is computed at render like `proposal_fresh`, never cached
  server-side — and behind the new opt-in **`list --json --surface-fill`**
  flag (default OFF) passed **only by the Detail render path**, so the
  Front/Bucket paints that never show fill pay nothing (blind-review F4:
  `_cmd_list` dumps all items eagerly on every paint). The U16
  next-record-prefetch invalidation-on-verb-execution rule is
  **load-bearing** and must be **global-on-any-verb-completion, not
  per-record** — a route to record X changes the budget shown for any
  record Y sharing X's target. **U16/Y-19 are a parallel worktree**, so
  Y-20 cannot enforce this from its branch; the orchestrator injects the
  obligation into U16's row at merge (blind-review F3, already messaged
  to the U16 builder). Until then the field is correct at every fresh
  render; only the prefetch-warm case needs U16's coverage.
  **(4) Display — the Why region is the single budget surface; the
  armed bar carries NO budget datum** (blind-review F2). The bar keeps
  showing only the selected destination *name* as today —
  `action_cycle_destination` re-fetches nothing and cycle round-trips
  drop non-echoed context (the `dest_note` precedent, routes.py:605-617),
  so a per-cross bar budget would need a new, staler datum path for no
  gain. The Why region lists all candidates' budgets at render, which is
  the whole comparison; plain words (Y-9) beside each — the two capped
  destinations from `surface_fill`, `reference` as the static
  no-cap line.
  **(5) At/over cap — reference, do not duplicate:** the existing 02 §4
  over-cap WARNING + graduation-opener flow owns the "route still
  applies but flags the section" escalation; Y-20 only makes the fill
  *visible before* that boundary, converting an apply-time rejection
  into a decision-time fact (the survey's steelman answer: the human
  should decide with the cost visible, not discover it at rejection).
  **(6) Register of record:** `surface_fill` **supersedes** the U0-
  dropped `status --json .sections_over_cap` — that was a global
  over-cap *count* for a Front banner; this is per-record, per-
  destination fill for the one decision in view (08 §1 correction, 10 §1
  row). No new keymap surface, no proposal-YAML field, no analyst
  tokens: an analyst-written `cost` card section (the survey's rejected
  P3a variant) was **declined** because it would freeze the number at
  proposal time — stale by review time; the render-time CLI field is the
  only shape that keeps the fact true at the decision moment.

- **Y-21 · Miner episode brief on the Detail page** *(added 2026-07-18 —
  UX enhancement survey (`research/2026-07-18-ux-enhancement-survey.md`)
  Q4 / shortlist item 5; parallel round-authors hold Y-19/Y-20)*. The
  user's framing, verbatim: *"should the agent that does the mining also
  write up a longer brief that can be shown when the user clicks into a
  potential lesson within a bucket."* The miner is the only actor that
  reads the full transcript, and transcripts prune before review — so the
  episode story is lost by decision time unless captured at mine time.
  **Mechanism (owned elsewhere):** the miner writes a 100–200-word plain-
  words `## Episode brief` **record-body** section for `source: session`
  records only, at land, from the same digest read — normative pin 12
  §11; body-section + compiler-exclusion pin 02 §1; validator registers
  it optional and **no compiler ever reads it** (compilers select body
  sections by explicit heading name, so the brief is inert to canon by
  construction — 02 §1 obligation + regression test). **It is a record
  body section, never a proposal `card:` section** — cards are the
  analyst's artifact, the record body the capture producer's; the miner
  writes records, not cards (the producer/consumer boundary doc 12 §1's
  "no card-registry change" pin preserved). **Surface decisions of
  record (this entry owns them):** **(1)** §2.3 renders the brief
  **collapsed + expandable, below** the decision content (Trigger +
  Instruction + evidence), never inline/above — FB4 principle 3, a longer
  brief must not push decision content below the fold; the finding model
  in **`models.py`** (`_build_finding`/`FindingRegion`, not `ledger.py`)
  **splits `## Episode brief` out of the whole-body blob** so decision
  content renders as now and the brief renders separately;
  **(2)** **absent brief renders nothing** — no block, no placeholder, no
  apology (no-backfill: pre-amendment records have no brief and their
  transcripts may be pruned); **(3)** **bucket-page rows do not grow**
  (§2.2) — the brief is click-into content by the user's own framing;
  **(4)** **no staleness machinery** — the brief describes the past, has
  no `record_sha` and no freshness badge (12 §11); it is body substance,
  freely editable while pending (02 §2), scanned by the same
  `proposal validate` checkpoint on pane/Discuss edits, frozen at routing
  with the rest. **No `list --json` change** — the brief is a body
  section the Detail render reads from the pending file (like
  Trigger/Instruction), not a JSON field; build lands as 10 §3 U18.

- **Y-22 · Proposal-time lint (analyst rider)** *(added 2026-07-19 — FW-31,
  `drafts/analyst-riders-spec.md` §1)*. The analyst (M1 inline, M2 worker,
  and the G-3 pane — all three producers) forms two judgments on a
  `behavior` record and may write one suggestion: **trigger
  recognizability** (would a fresh session, cold, recognize the firing
  moment from `## Trigger` alone?) and **why-clause presence** (does
  `## Instruction` carry the why on its compiled first line?). Output is a
  structured, optional `lint:` proposal block — `trigger_recognizable`
  (enum `yes`\|`partial`\|`no`), `why_present` (bool), `sharpening`
  (optional non-empty string) — **never a numeric/confidence score**
  (counted-not-modeled, 14 §6). Validated by a new `_validate_lint`
  helper in `ledger_ops.py`, symmetric with `_validate_hook_extension`;
  absence is always valid. Rendered by a new `lint` card section
  (`card-sections.yaml`, order 50, after `discuss`) — the structured
  block is authoritative, the card section its plain-words render (the
  `already_canon`/`already_canon_reason` pattern, moved into the
  registry). **Kind-aware MUST:** a `kind: reasoning-pattern` record's
  inherent trigger softness is never treated as a defect — lint is
  advisory only, never blocks/gates routing, and never auto-edits the
  record. The judgment rules live in `routing-doctrine.md` §9 (the one
  file all three producers load) — the M2 `_PROMPT_TEMPLATE` carries at
  most a one-line pointer to it, never the rules themselves, which is
  what keeps this three-producer rather than M2-only. **No consumer at
  ship time** — the human decides in prose off the card; the block ships
  now as counting substrate for the FW-33 portfolio auditor, an accepted
  named-reader deferral, not an orphan field.

- **Y-23 · Destination-bounded contradiction check (analyst rider)**
  *(added 2026-07-19 — FW-32, `drafts/analyst-riders-spec.md` §2)*. The
  analyst flags a suspected contradiction **only** against the
  destination section's current entries already shown in that record's
  candidate-target canon excerpt (`worker.py` `_canon_excerpt`) — **never**
  a canon-wide scan (canon-wide detection stays G-5-gated). Two edits
  carry the scope: the M2-only `_PROMPT_TEMPLATE` `contradicts:` line is
  **narrowed** from "existing canon" to "an entry in the destination
  section shown in the candidate-target excerpt", and a **new**
  bounded-contradiction subsection (`routing-doctrine.md` §10) makes M1
  inline and the pane emit the same bounded suspicion — the addition that
  first makes front-half contradiction detection three-producer (the
  propose→offer→verb back half, `routes.py`, was already producer-
  agnostic and ships unchanged). Machine output is the **existing**
  `contradicts:` list (11 §2.4, `link contradicts` verb input,
  unchanged); the human-facing triple — target, conflicting span, one-
  line reason — is authored into a **new `conflict` card section**
  (`card-sections.yaml`, order 55, after `discuss`), plain words, no
  jargon ("may clash with a rule you already kept", never
  "canon"/"contradiction"), record id demoted to a footer. **MUSTs:**
  advisory, dismissible, never blocks, never auto-writes the
  `links.contradicts` edge (proposer ≠ approver — the human's accept
  still runs `link contradicts`), and never claims completeness (no "no
  contradictions found" assertion, only positive suspicions). Degrades
  per the Y-20 F5 posture: an unresolvable/bootstrap excerpt omits both
  `contradicts` and the `conflict` card entirely, never a guess.

- **Y-24 · Miner near-miss visibility + canary recall checks** *(added
  2026-07-19 — FW-34, `drafts/miner-visibility-spec.md`, gated SOUND;
  build-grade; mirrors the Y-21 episode-brief entry's shape)*. Extends
  the existing Front **Miner** region ONLY — zero new top-level regions
  (the FW-19 tripwire is not tripped). **One-liner** (always visible):
  *"miner: N sessions read, K landed, M near-misses"* + the existing
  `last run <ts> — <stale label>` line, with a `· canaries K/N caught`
  suffix appended only once `planted > 0`. N/K/M are all drawn from the
  **same latest `ok`/`landed-uncommitted` run** — never a cross-run mix.
  **Drill**: a second, default-collapsed `<details summary="near-misses
  (M)">` beside the existing `runs` disclosure (progressive disclosure,
  09 §2.3's posture) — rows from **that one latest run only** (older
  runs' near-misses are never re-surfaced; the charter's "aggregate
  counts with an on-demand drill, never a second queue" rule). A row
  shows the miner-emitted `disposition` badge (Y-10: text always
  present) + the plain-words `reason`; a `promotable` row additionally
  shows the snippet's trigger/instruction (or fact/context) as one
  dimmed draft line; an `already-canon` row links the matched record id;
  every other row shows the reason only. **No dismiss/snooze/seen —
  Promote to pending is the only control**, and only on `promotable`
  rows. **Mechanism (owned by 12 §12, the sibling miner-side amendment):**
  the CLI folds every near-miss outcome to a 5-way `disposition` +
  plain-words `reason` + a CLI-computed `promotable` flag at
  journal-write time — the UI renders every one of these fields
  verbatim, deriving nothing (the no-derivation rule). **Promote**:
  `POST /mine/near-miss/promote` (sibling to `/mine/run`), body = run-id
  + outcome index; the server RE-READS the snippet from a fresh `mine
  status --json` (never trusts the posted body — mirrors the Y-18
  rehome re-resolve) and rejects a non-promotable index; it builds the
  exact `teach` argv from the snippet fields (`--<scope> --type … [--kind
  …] --trigger/--instruction` or `--fact/--context`) plus `--session
  <sid>` parsed from the origin — **never `--quote`** (a near-miss
  carries no journaled evidence span). No arm-then-confirm ceremony —
  matches `/mine/run`/`/worker/kick` (the tap is the confirmation; teach
  is the human-capture writer with its own full scan/cap/pending-gate
  discipline). **Canaries** ride the same one-liner's suffix and no
  other surface — no new page, no new region; `mine status --json`'s
  top-level `canaries` block is absent when nothing has ever been
  planted. **Substrate**: `mine status --json` gains `near_miss_count`
  per run and a top-level `canaries` object (12 §12); each outcome dict
  gains `disposition`/`reason`/`promotable`/`snippet`. No `list --json`
  change; no new keymap surface.

- **Y-25 · Record re-scope (`user ↔ skill:<name>`) — verb, sweep
  re-affirmed, disclosure added** *(added 2026-08-23 — u-rescope,
  `docs/specs/self-learn/drafts/u-rescope-user-to-skill-spec.md`; the
  card-6 gap: a review session's first-choice move — re-scoping a
  pending record — had no verb, so the human split the record into two
  instead, duplicating provenance)*. `rehome` (Y-18) is
  project↔project only and its own refusal names the gap: "user-scope
  targets and skill/user-scope sources are dated future work, not
  silent extensions." This is that dated work, for exactly the
  `user ↔ skill:<name>` pair — `project` on either side stays refused
  (that is `rehome`'s territory; a project bucket carries a `meta.yaml`
  identity invariant `user`/`skill:` buckets do not), and
  `skill:<a> → skill:<b>` stays refused (no live motivating case, and
  the sharpest form of the proposal-sweep hazard below — dated future
  work, not a silent extension).
  **Mechanism (the verb — normative pin at 02 §2):**
  `self-learn rescope <id> --to <scope>` moves a PENDING or `deferred`
  record between `user` and `skills/<name>`, resolving `--to` against
  the registered `skills_root` (a different registry and resolver from
  `rehome --to`'s project path/slug — §3 of the spec). **The record's
  bytes are NOT untouched, unlike `rehome`**: `scope:` is frontmatter
  and the bucket is derived from it, so `rescope` rewrites `scope` to
  match the destination in the same motion as the `git mv` — ordered
  mv-THEN-write (mirroring `resolve_record`'s tail, not `rehome_record`'s
  move-only shape), so a kill leaves a loudly-`reconcile`-blocked staged
  rename rather than a silently-committable scope↔bucket mismatch.
  Refusals check **status never existence**, and for the source scope,
  **the bucket never the record's `scope:` field** (a record whose
  frontmatter disagrees with its bucket is REPAIRED by this verb, not
  refused on the strength of the corrupted field — MAJOR-3's pin, tested
  both legs).
  **Judgment (re-affirmed, not re-litigated): proposal siblings are
  swept, never carried.** The orchestration plan's work order demanded
  the opposite — carry the proposal — citing a 2026-08-18 review-session
  observation that the sweep "silently discards a worker analysis." The
  spec traced that observation to a decision of record it did not cite
  (Y-18, this same section, six weeks earlier) and re-tested the
  rationale rather than assuming it: a scope-only edit leaves
  `record_sha` unchanged (scope is frontmatter, not the hashed body), so
  a carried `user → skill` proposal stays "fresh" under every mechanism
  the system has while reasoning from the wrong scope — reproduced live
  against three real proposals. The inverse leg (`skill → user`) was
  also measured: a carried proposal there degrades to `is_unanalyzed:
  true` (the SAME outcome as the sweep) while leaving a permanently-dead
  file behind — carrying buys nothing on that leg, only litter. **What
  the work order got right is named and fixed: the sweep was SILENT.**
  `rescope` discloses it — when the sweep removes at least one file, the
  human-facing output (`post_notes`, printed after the summary line)
  names the non-zero swept components and the fact of re-analysis
  (never "swept 0" — a component at zero is never named, and nothing
  swept prints no line at all), and the commit body records every swept
  path, recoverable from git exactly as the 2026-08-18 discard was.
  **Surface decisions of record:** **(1)** `rescope` does **not** join
  the §4.5 closed proposable list — a new verb starts outside it by
  default (unlike `rehome`'s Y-13-era addition), and widening it is a
  later, separate, dated decision; **(2)** no telemetry event — v3's
  `EVENT_KINDS` is a closed set, `rehome` (the sibling filing move)
  emits nothing either, and git's pinned commit subject is already the
  provenance record (`git log --grep='rescope'` greps every move);
  **(3)** no pane/review-card change beyond one line in
  `plugins/self-learn/commands/review.md` naming the verb — a human runs
  it from the CLI in M1. `rehome` itself is untouched beyond one line of
  its own refusal string, which now names `rescope` as the repair for
  the cross-scope case its own message used to call "dated future
  work."

