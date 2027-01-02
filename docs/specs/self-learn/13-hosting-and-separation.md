# 13 — Hosting: the independent ledger home and the product / ledger / host split

**Status: RATIFIED 2026-07-16 (user-directed: "we need an independent
home for the ledger" following the separation discussion; the four
material calls were answered live and are recorded in §1 — any answer
is user-vetoable by dated register edit). Build proceeds ledger-first
per §7, worktree + pre-migration audit. This document REVISES 02 §2's
single-repo route-atomicity language — see §4, the revision of record.**

## 0. Origin

Three converging facts, all surfaced 2026-07-16:

1. **Separation intent.** self-learn outgrew the personal-skills
   monorepo (540-test CLI, 13-doc corpus, systemd units, autonomous
   nightly miner, a team-scale horizon in 06) — the user directed an
   official split.
2. **Project scope was quietly host-specific.** `resolve_home()` is
   env-or-fixed-default; every capture on the machine lands in one
   global home, and `project` scope compiles into *that repo's*
   CLAUDE.md. Fine while captures were conscious; the doc-12 miner
   reads EVERY project's transcripts, so a project-scoped lesson about
   `~/repos/foo` would mis-home into claude-skills' CLAUDE.md. The
   review gate contains the damage; the architecture invited it.
3. **The cache plane is a per-machine singleton** (locks, cursors,
   journal, markers share one un-namespaced path) — "multiple ledgers
   via SELF_LEARN_HOME" was never actually supported, just unclaimed.

An independent ledger home resolves all three at once: the ledger stops
being a tenant of one host, project scope becomes per-project, and
"one ledger per machine" becomes an explicit registered fact instead of
an accident.

## 1. The ratified calls (2026-07-16, user present)

- **Q1 · Home = `~/.self-learn`** — product-named; the in-repo
  `.self-learn` bucket dirs disappear in migration, so no collision.
- **Q2 · Project buckets auto-create; routing gates on host
  registration.** Any session or mining run may open a project's bucket
  (capture is cheap and human-gated downstream), but compiling into a
  project's CLAUDE.md requires that host to be registered in
  `hosts.yaml` at route time — the CLI refuses otherwise and the card
  says why. No compile target is ever guessed (invariant H-3).
  *(2026-09-11 — Sprint 3 lane A, the placement amendment, Q2/Q-A1
  rulings; forward work, not built this sprint — see
  `14-forward-work-map.md`.)* The **target model**, once built: an
  authorized placement into a resolvable, non-denylisted root
  **registers that root as a consequence of routing** — by the human's
  own tap or an authorized automated reviewer's — rather than needing a
  separate `host add` step first. H-3's core promise is unchanged (no
  compile target is ever guessed, and none is ever written before
  registration); what changes is that registration becomes a **step of
  the placement action** instead of a human-only standalone
  prerequisite. **Today** the CLI still refuses an unregistered host
  exactly as this paragraph describes above; nothing in this note is
  live until the forward-work rows land.
- **Q3 · Migration preserves history** via `git-filter-repo` extraction
  — load-bearing, not cosmetic: the M2 analyst's rejected-proposal
  digest greps resolution COMMIT MESSAGES, which must survive the move.
- **Q4 · Ledger first, product repo second.** The ledger migration
  fixes the live cross-project mis-homing exposure; extracting
  code+specs to the product repo is step 2 (§8).

## 2. The three layers

```
PRODUCT   the self-learn repo (step 2): CLI + plugin + spec corpus.
          Normal git workflow, NO autosync — the worktree-vs-autosync
          dance for self-learn development ends.
LEDGER    ~/.self-learn — a git repo with its own private remote.
          Records, proposals, telemetry, hosts.yaml. THE per-machine
          singleton; source of truth for every lesson.
HOSTS     repos holding COMPILED canon: claude-skills (SKILL.md managed
          sections + its own CLAUDE.md), any registered project's
          CLAUDE.md, and ~/.claude/CLAUDE.md — a first-class PLAIN
          host by construction (U-hostmode §4.8.1, landed 2026-08-28):
          no repo, self-learn writes canon but commits nothing. UNTIL
          2026-08-28 this host routed via the chezmoi/dotfiles flow
          (history — see §4 item 5). Registered in hosts.yaml, never
          inferred, except the user host, which is never registered.
```

*(Added 2026-10-30, S-107.)* **Skills self-learn owns live in the
skills root, and self-learn links them.** A skill self-learn makes (`skill
write`, `03-decisions.md` S-107) is an ordinary plugin of the
registered skills root (claude-skills), `plugins/<name>/skills/<name>/`, with
its `marketplace.json` entry, committed and pushed by self-learn with the
autosync pause sentinel held, exactly as a `skill-md` route's write is. There
is no second skill store: the skills root's files are the source of truth for
the skill's text, and the ledger keeps only the registry row
(`owned-skills.yaml`, `02-schema.md` §3) and the drafts. Self-learn also makes
the link Claude Code loads the skill through, `~/.claude/skills/<name>` →
`<skills root>/plugins/<name>/skills/<name>`, the same link the skills root's
own `install.sh` makes, so `install.sh` stays correct over it and no person
has to run it after a skill is made or scaffolded (a person's `new-skill`
route makes the link too). `~/.claude` is not a git repository, so S-80's
tracked-file guard does not apply to the link. Retiring or renaming an owned
skill removes or moves its folder, its entry and its link in one skills-root
commit. Codex's skill folder is not linked. *(Amended S-110.)*
A person's `new-skill` route under a name nothing uses also makes an owned
skill: the scaffold is the same plugin, stamped, and the route adds its
registry row once the host write stood. An overseer run that writes skills
makes a missing or wrong link of an owned skill again, and a rename carries
the skill's ledger bucket with it.

## 3. Ledger home layout

```
~/.self-learn/
  hosts.yaml                    # the registry (H-3): skill roots + project paths
  skills/<name>/{pending,resolved,proposals}/
  projects/<slug>/{pending,resolved,proposals}/   # per-project (NEW)
  user/{pending,resolved,proposals}/
  telemetry/<month>.<actor>.jsonl
  cases/<yyyy-mm>/case-<8hex>.md      # decision cases (02 §3a; S-65)
  cases/runs/<run_id>.json             # committed delegated-run recipe,
                                       # evidence and unfinished obligations
  user-statements.jsonl               # append-only, the user's own words
  user-model.md                       # CURRENT/LAPSED readings (02 §3a)
  owned-skills.yaml                   # skills self-learn owns (02 §3; S-107)
  overseer/{<date>-report.md, latest-report.md, coverage.yaml,
    open-questions.yaml, evaluation-<date>.md}   # the overseer's own subtree
  overseer/skills/{<week>.yaml,
    <week>/drafts/<name>/}             # candidates, dispositions, drafts (S-107)
```

`cases/runs/<run_id>.json` is ledger truth, not runner cache. Its schema and
continuation rules are in 02 §3a. A compound intent may register that one
manifest path alongside its existing mutation paths so a `ledger_effect`
proof lands in the same commit as the compound mutation. This uses the
existing `intents.add_step` path list and recovery algorithm; it adds no
intent field, phase, or second executor.

- **Skill buckets** are host-global as before; `hosts.yaml` names the
  skills root (claude-skills) so compilers find SKILL.md targets.
- **Project buckets are per-project** — the scope-semantics upgrade.
  A bucket records its project's absolute path at creation (`meta.yaml`
  beside the bucket; the slug alone is lossy). Producers know the path:
  teach uses cwd; the miner reads the transcript's own `cwd` field.
  *(FW-162, 2026-10-05:)* when that path lies inside a linked git
  worktree whose main working tree is a registered project host, the
  capture files under that host (`hosts.capture_host_path`), unless the
  worktree is itself a registered host, which keeps its own
  registration. A path that no longer exists (a worktree removed before the miner read
  its session) files under `<P>` only when it is
  `<P>/.claude/worktrees/<name>[/...]` and `<P>` is exactly a
  registered project host. Every other path, and any case git
  cannot answer, is used as before.
  *(Added 2026-07-18 — feedback round 3 item 3, 02 §2's `rehome` pin:)*
  a bucket can also be created by `self-learn rehome` moving a pending
  record into a registered project that has no bucket yet — dirs +
  `meta.yaml` stamped from the hosts.yaml entry, same shape as a
  capture-created bucket; hosts.yaml remains the only registration
  authority either way.
- **User bucket** replaces the root bucket's user half; compile target
  unchanged — `~/.claude/CLAUDE.md`, written as a first-class PLAIN host
  since U-hostmode Phase 1/2 (landed 2026-08-28; UNTIL then, chezmoi
  flow — history, see §4 item 5).
- **Persisted placement intent and the never-register blocklist**
  *(2026-09-11 — Q2; forward work, not built this sprint)*. A lesson
  whose destination root does not yet resolve to a registered host
  will, once built, keep its intended host recorded against the
  pending proposal rather than discarding it — so that when the root
  becomes registered (by the auto-registration mechanism above or by
  hand), the proposal regenerates automatically instead of the human
  re-discovering and re-typing the scope (policy
  `d4-general-policy-codex.md` §3, step 4). The **never-register
  blocklist** lives as a new `hosts.yaml` key, seeded with this
  repository (this repo's own `CLAUDE.md` already forbids registering
  it as a canon host) — **user-populated, agent-maintained**: an agent
  may propose adding an entry, never remove one, and never registers a
  denylisted root under any circumstance, human-tapped or
  automated-reviewer-tapped alike. A **worktree or nested scratch
  directory resolves to its enclosing main checkout** before any of
  this runs — the registered host is always the checkout, never a
  throwaway `.claude/worktrees/*` path. A **personal-literal scan**
  (extending `plugins/self-learn/cli/tests/test_personal_literals.py`'s
  existing check over the tracked product tree to run against any body
  about to be written into a *git-mode* host) runs before any such
  write, refusing or redacting exactly as the existing secret scan does
  today (`02-schema.md`, evidence-quote rule).
- **Cases, statements, and the user model** *(Added 2026-09-13, S-65 — the
  steward and overseer build)*: three ledger-truth files at the home root
  and one subtree, `overseer/`, owned by the overseer's own runner. Full
  content contract: `02-schema.md` §3a.
- `hosts.yaml` is data, tracked in the ledger repo — one file to read
  to know where canon may land. Registration is a CLI verb
  (`self-learn host add <path>`), never a hand edit the compilers
  trust blindly (the verb validates the path and stamps the entry).
  *(Amended 2026-07-18 — feedback round 3 item 2; normative text at
  09 §11 Y-17, this bullet is its CLI-side mirror. Reworked the
  same day at the amendment's blind review — F6/F7/F8 folded.)*
  `host add`
  gains `--init`: `git init` + an empty root commit (pinned subject
  `self-learn: init for host registration`) at the EXACT path,
  performed before the path validation, which then runs
  unchanged — the pure-argument refusals (kind validity,
  ledger-home existence) stay AHEAD of the init leg as they run
  today, so an invalid invocation never leaves an initialized repo
  behind (F6). Semantics per the Y-17 matrix: no-op when the path
  is
  already a repo root — a zero-commit repo counts as a root, and
  the root commit is best-effort-once: a failed empty commit is
  not retried, the retry skips the init leg (F7);
  init-at-the-exact-path when it is not a root —
  including when a parent repo's work tree swallows it (nested
  repos are acceptable and intended); clean refusal on a missing
  dir OR a regular file, never a fall-through to raw git stderr
  (F8 — `--init` initializes existing directories only, it
  creates nothing); all other refusals and the
  idempotent re-add unchanged; without `--init`, behavior
  byte-unchanged. The deciding predicate — "the exact resolved path
  is itself a git repo root" — is one CLI-owned helper (the
  is-inside-work-tree check cannot carry this: it passes for paths
  inside a parent work tree); the UI imports it for its
  disclosure banner. The committability invariant is untouched —
  `--init` is how a not-yet-repo project opts INTO it, disclosed,
  never a bypass.

## 4. Routing across repos — the revision of record

**Project skills (2026-12-25).** Capture and moves search the skills
root and registered projects for `plugins/*/skills/<name>/SKILL.md`.
A double registration counts once, as the root. Reject ambiguous new
names. A populated bucket keeps its original owner for later captures
and corrections. A project skill keeps its recorded host, plugin and mode
(02 §3) for placement, repair and retirement even if a second copy appears.
A missing registration blocks writes. Normal host removal counts these
routed lessons against the project. Gate-only removal leaves files in
place. Rebind carries their metadata and compile receipts to the moved
checkout. For a plugin folder rename, run `host rebind <path> <path>`
on the same registered project. The old entry must be gone and the
same skill name unique there. Its ignored sibling may remain after a pull. Move the receipt keys with the
binding. Remove the old private copy only after rebind, once it is
empty or the replacement matches. A skill name change still needs
explicit migration. When Git deletes the entry, retirement can still
remove lessons from the private block. Keep the remaining lessons
ignored. A deleted skill with no live lessons and an empty or absent
private file owes no rebuild. Refuse to abandon a line moved with
the skill to the skills root. Mode changes must keep private lessons
out of Git.

The project registration supplies the lock and compile receipt. In Git
mode use the existing entry's managed block. In plain mode keep the
entry read-only and require the authored reading instruction shown in
the repository README before placement. Only a regular, untracked and
ignored `SKILL.local.md` beside it may receive the managed block in a
work tree. Refuse links and nested checkouts. Cleanup can proceed without
the instruction, but even cleanup must refuse a tracked sibling. Removing
the last lesson leaves the empty block. Repair owes no absent empty file.

The installed self-learn skill and teach and review commands read the
sibling if present. Worker, analyst, steward and overseer phase B get
the installed product skill's active rendered lines from the ledger as
guidance in the user prompt. A copied installation with a different
entry path gets no such lines. Pending lessons, evidence and surrounding
host prose are excluded from this guidance.

02 §2's "route = one commit" was already false for user scope: UNTIL
2026-08-28, the chezmoi path had committed ledger-side and dotfiles-side
separately since M1 (E-17 extended) — history now (`U-hostmode` §4.8.1
made user scope a plain host, no dotfiles-side commit at all). The
honest invariant was never single-commit;
it is: **the ledger is the source of truth and canon is a compiled,
regenerable artifact** (correction = supersede + recompile, never
revert). Doc 13 promotes that to the general rule:

1. **Ledger-first two-phase** *(for a `git`-mode host; a `plain` host
   runs the ledger phase and then applies canon without a host commit —
   item 5)*. A resolution verb commits the ledger
   change (pinned subject, in `~/.self-learn`) FIRST, then applies the
   recompiled managed section in the target host and commits there
   (pinned subject referencing the record id), then pushes both.
2. **Crash between phases = stale canon, never lost truth.** The
   `--selftest` gains a drift check: managed-section entry markers
   (`*(lrn-…)*`) vs the ledger's routed records; drift is repaired by
   recompile, one command, idempotent. *Amended 2026-09-27 (sweep 2,
   R3):* a host commit that is **refused** (a pre-commit hook such as a
   gitleaks guard, a stale `index.lock`) is the same interruption, and
   costs only that one host write: the files it wrote are put back as
   they were and unstaged, so the user's repo is left exactly as it was
   (never a staged self-learn change a later route reads as "dirty", or
   the user's own next commit would carry); the ledger commit stands and
   the next `recompile` retries the write. In `recompile` the refused
   target is skipped with the hook's message and every other target is
   still repaired. Never `--no-verify`. *Amended 2026-09-28:* the same
   holds for the removal of a retired hook's guard script (`git rm`, then
   commit): a refused commit puts the script back and unstages it, so no
   staged deletion is left in the user's repo, and the removal is owed —
   a retired hook record whose script is still on disk is what
   `recompile` removes; until it can commit, `recompile` reports that
   script as skipped ("hook removal not done — still owed").
   *Amended 2026-10-08 (S-77 (3)):* the same holds when a retirement
   leaves a reference shelf empty, meaning nothing but self-learn's
   header is left on it. Its pointer line, or the whole block when no
   line is left, is removed from the always-loaded surface, and a default
   `references/LEARNINGS.md` that nothing names and that is not a symlink
   is deleted, in the retirement's own host lock and its one `(reference
   retired)` commit (the deletion committed by the pathspec commit). A
   refused commit puts every touched file back and unstages it, as above;
   unlike a managed target, `recompile` never takes a retired lesson out,
   so the warning names the hand repair and the `recompile --adopt` that
   accepts each region left refused. The compile record drops the entry
   of each gone region (`CLAUDE.md#pointer`, the shelf's) in the ledger
   commit, so the next route reads `fresh`, never `missing`.
   *Amended 2026-10-15 (S-87):* a rules file (`.claude/rules/<topic>.md`,
   either scope) that a host write would leave holding nothing but
   self-learn's empty managed region (the marker pair; self-learn's own
   `paths:` block is already gone once no live lesson is left) is deleted
   outright in that write's host lock, never rewritten first, and not
   created when absent; a file holding any text a person wrote, or a
   symlink, is kept. The ledger commit deletes its compile-record entry,
   decided on the same bytes as the host write. A git host commits the
   deletion in the leg's usual host commit, and a refused commit puts the
   file back and unstages it, as above. `recompile` removes a file
   emptied before this change only when its region is exactly what the
   compile record says self-learn wrote (`clean`). `CLAUDE.md` and
   `CLAUDE.local.md` keep their marker pair at retirement. In a plain
   host a tracked rules file also stays, with its pair. Daily maintenance
   removes empty pairs in these tracked files (S-275, §5).
   *Amended 2026-10-31 (S-119):* `recompile` revisits a retired
   lesson's target so a stale line leaves it; when that target is gone from
   disk there is no line left anywhere, and the run no longer warns about it
   (before, every steward run's post-run recompile warned "host not
   registered — self-learn host add …" and "no skill named …" for two
   superseded lessons, `lrn-4c75079e` and `lrn-98d42215`). Gone means: a
   project lesson whose host is not registered and whose bucket's recorded path
   no longer exists; a `skill-md` lesson whose skill folder
   (`plugins/*/skills/<name>`) is gone from a registered skills root that is on
   disk; a `new-skill` lesson whose `plugins/<name>` folder is gone (its target
always resolves, so this one is checked after resolution). Such a
   lesson is skipped and counted once in the result (`gone`; the CLI prints
   one line, the post-run recompile's journal row carries the count). A
   retired lesson whose unregistered path still exists still warns (its file
   may hold the line), and so does a registered host whose path vanished
   (`host rebind` repairs it).
3. **The rejected-proposal digest moves its grep to the ledger repo**
   (resolution commits live there now).
4. **The sentinel contract SHRINKS.** The ledger repo has no watcher
   (§5), so the sentinel exists only to pause a HOST's autosync during
   the seconds of a canon apply+commit. Same file contract, same TTL,
   per-host documentation; claude-skills-sync keeps its check.
5. **Hosts are git-optional (added by `U-hostmode`).** A registered host
   carries a **mode** on its `hosts.yaml` entry: **`git`** (the default,
   and what every entry written before this unit means) or **`plain`**. A
   `git` host behaves exactly as items 1–4 describe. A **`plain`** host
   requires no repository: nothing is staged, committed, or pushed there,
   and the two-phase rule of item 1 collapses to its ledger half. The mode
   is chosen at registration, by `self-learn host add --mode git|plain`, and
   changed in place only by `self-learn host set-mode` (below);
   `config.yaml`'s `hosts.default_mode` sets the default for new
   registrations, fail-closed to `git` (the `S-10` discipline). `host add
   --init` is unchanged and remains a **git**-mode convenience — `--mode
   plain --init` is a usage refusal, not a silent preference. A plain host
   is gated at registration and at every route by a `.self-learn-host`
   marker file the registering verb writes — the structural analogue of
   `.git`, and the replacement for the committability check, not its
   omission. **User scope (`~/.claude`) is a plain host by construction**:
   it is never registered, carries no marker, and its mode cannot be
   anything else.

   **The marker and git (S-97).** The marker is the one path a plain
   host registration writes itself, so registration (and every re-registration,
   marker present or repaired) puts its line in the repo's private
   `.git/info/exclude` (self-learn's own block, idempotent), never the tracked
   `.gitignore`. Unlike the item's tracked-file refusal, the marker is not
   refused when tracked or re-admitted by `.gitignore`: a tracked marker gets no
   exclude line (an ignore line cannot hide a tracked file) and is still
   (over)written; a marker git already ignores gets no duplicate line.

   **Changing a mode, and registering on a yes (S-103, 2026-10-31).**
   `host add` never changes a mode: re-adding a registered host with a
   different mode still refuses. Before this, the only way across was `host
   remove` then `host add --mode` (two commits, with the compile gate shut
   between them, done by hand at least three times). Now
   `self-learn host set-mode <path> git|plain [--skills-root | --project]`
   changes one registration's mode in one ledger commit (subject
   `self-learn: host set-mode <kind> <path> <old> → <new>`). `--skills-root` or
   `--project` is needed only for a path registered both ways (S-82), where
   each registration has its own mode. Going to `plain` writes the marker and
   its `info/exclude` line before the commit, exactly as `host add --mode
   plain` does; going to `git` needs a git work tree at the path (the same
   check) and leaves the marker in place, as `host remove` does, and takes out
   of self-learn's own `info/exclude` block the lines under the path for files
   git mode now commits (git refuses to stage an ignored file), keeping
   `CLAUDE.local.md`, the marker and every line outside the block, unless the
   path's other registration is still plain (S-109). The bucket, the
   records and the compile records are never touched, and the command names how
   many routed records compile into the registration. A host already in the
   asked mode writes nothing (a plain host's missing marker is restored). It is
   a **person-only command**: from an agent's shell (the markers S-92 reads for a
   tier-C `config set`) it runs only under the user's standing grant with
   `--note <reason>` (S-109, `02-schema.md` §3a.3a; so are `host
   add`, `host remove` and `host rebind`), committed `By: agent` and `Grant:
   <statement>`; without the note it exits 64 and without a grant in force 1,
   before the lock, before any marker is written and also for a request that
   would change nothing, naming the markers and never their values; no sheet
   can run it (every `host` verb is refused in a sheet), because a registration
   is disclosed consent (S-29, Y-17) and a mode change is the same kind of act.
   Like S-92 it is not a
   security boundary. A person's yes can also carry a registration: the
   overseer may put `register: {path, mode, kind?}` on an ask whose whole point is
   registering a repository it cannot register itself (the 2026-10-25 report:
   "I cannot register a host (no verb)"). The ask's text must name the path as a
   whole path (not the front or the tail of a longer one) and the mode as a
   phrase ("in git mode", "a plain skills root"; not "git repository" or "a
   plain yes"), the index keeps the field, and `overseer open` prints "a plain yes
   registers: <kind> host <path> in <mode> mode" under the ask. `overseer
   respond` with a bare yes (`yes`, `y`, with optional final punctuation; "yes,
   but git mode" is not one) runs `host add` for that registration BEFORE the
   answer is recorded and prints what it did. The person typing the answer is
   the consent; nothing else registers anything. A registration `host add`
   refuses (a path that is gone, not a git repo in `git` mode, already
   registered in the other mode) refuses the whole `respond`: nothing is
   recorded and the question stays open. A `skills-root` registration that
   would replace a DIFFERENT registered skills root is refused the same way (the
   question never said so). An agent relaying the person's answer is how an
   answer normally reaches the ledger, so from an agent's shell `respond`
   registers when its own session's transcript proves the typing: the session is
   `$CLAUDE_CODE_SESSION_ID` (so the agent need not know it), a `--session`
   naming a different session is refused, and `--session` is for a shell without
   that variable. The LAST row the person typed there must be a plain yes (an
   AskUserQuestion click, an earlier yes, an agent-written turn, a line another
   agent typed into the pane and anything typed after the yes do not count;
   `statements.typed_turn`, which judges a row as `statement add` does), and
   *(S-109)* the assistant's own visible text between the person's
   previous typed row and that yes (text blocks only, never a tool call's input
   or a tool's output) must name the ask's id, the path and the mode, and no
   other open ask carrying a `register` (`consent.prove_typed_yes`): a yes to
   "shall I run the tests?" never registers a host. A proved registration
   commits `Answers: <id>` in its body and `By: agent`, `Proof: <transcript
   line>` as its trailer; the subject is unchanged. An ask's `register` may
   carry `action: set-mode`, and its yes then runs `host set-mode` instead.
   When the agent's shell cannot prove it, `respond` records NOTHING and the
   question stays open (the same as a refused `host add`: an answered question
   whose registration never happened would read as done); the error says what
   was missing and to ask again naming the question, have the person answer in
   their own terminal, or run the `host add` / `host set-mode` line under the
   standing grant with `--note` (what is already done is left as it is and needs
   no proof). A "yes" that is not a plain yes is still recorded
   and the overseer reads it.

   **The host policy: one repo, one mode, applied by code (S-112,
   2026-10-31).** The user typed the policy (stmt-7364bdbe, stmt-526d9b44:
   projects plain; stmt-60e41e67: "we straight up write in the skill repos"),
   and applying a rule the user typed is not a new consent, so two things no
   longer wait on a person. (1) **A project registration of the skills
   root's path takes the skills root's mode** (`hosts.policy_mode`; today
   claude-skills' project registration, plain, follows its git skills root).
   Self-learn already writes that repository as the skills root, so the
   project registration following it adds no repository, no remote and no
   kind of write. Nothing else is changed automatically: the skills root's
   own mode never is, and no other project is touched. `hosts.apply_policy`
   makes each change through the set-mode core without the agent-shell
   check (it runs in code; `host set-mode` typed in an agent's shell is still
   refused without the grant): one ledger commit per change, subject
   `self-learn: host set-mode project <path> <old> → <new> (policy)`, body
   citing stmt-60e41e67 and "one repo, one mode" and naming the undo,
   trailer `By: policy`; under the ledger lock exactly as `host set-mode`
   (a switch to git takes self-learn's own `info/exclude` lines, above).
   It then recompiles the records routed into that registration, so its
   targets are rendered and committed in the new mode (the drift row's
   repair, done by code). `serve` evaluates it every tick before the premise
   sweep and runs it only when a registration does not follow the policy,
   at most once a day (attempt marker `<cache>/hosts-policy.json`); a change
   it cannot make is a line on serve's stderr and the doctor's `hosts` row
   names a change still owed. (2) **Self-learn registers a project in plain
   mode on its own** (decision 5, interventions D1): the overseer may list
   project directories in phase B's optional `hosts.yaml` (02 §
   overseer, "Phase B's optional `hosts.yaml`"), and the runner registers
   each as a PLAIN project host through `hosts.register_plain_project`,
   committed `By: overseer` whatever shell started the run, with the case,
   the reason and the undo command in the body. It refuses, writing nothing,
   a path that is not an existing directory strictly inside the user's home (or, since S-149, strictly inside a root listed in `hosts.extra_roots`),
   that is the ledger or self-learn's cache (inside either or above either),
   or that is registered already; it never registers git mode, which stays a
   person's act (or the agent's under the grant): git mode is the one case
   where self-learn would write into another repository's history and
   remote. A plain registration writes only files git ignores (the marker
   and its private `info/exclude` line now, compiled lines later) and never
   commits or pushes there, which is the deployment the user described.
   Each registration is listed in the weekly report under "Decided in the
   user's stead" with `self-learn host remove <path> --project`, the
   command that undoes it, and what that command needs once lessons are
   routed there (move each with `rehome`, or `--gate-only`). **The undo
   stands** (fix round 1): a path a `host remove` took out of the registry,
   whoever ran it, is never registered by self-learn again
   (`hosts.registration_problem` reads the ledger's history of
   `hosts.yaml`; `projects.yaml` shows it `removed`). The policy's own
   switches since the last run are listed in the same section with their
   undo, and its commits (`By: policy`) are a job's, never a hand step. The S-103 typed-yes path stays for the user's own
   answers (a git-mode registration, a mode switch).

   **What replaces git for a plain host, and what does not.** Item 2's
   drift check is unaffected: it was never a git check — it compares the
   ledger's routed records against `(lrn-…)` entry markers in the target,
   and `self-learn recompile` remains the one-command repair (H-2). What IS
   replaced is the **dirty gate**. A plain host is gated by a
   **ledger-side compile record** — `<home>/compiled/<host-slug>.yaml`, one
   entry per REGION (a path plus its region kind — a host `CLAUDE.md` holds
   a managed and a pointer region, so `CLAUDE.md` and `CLAUDE.md#pointer`
   are two entries; S-74), carrying the sha256 of the region the ledger says must
   be there and the sha256 of **the state that write was based on** — the
   region as it was observed on disk at pre-flight. A region matching the
   current hash is clean; matching the based-on hash means our own apply
   did not land (drift — `recompile` repairs it, however many times in a
   row it fails); matching neither was hand-edited and the route refuses,
   naming `recompile --adopt`. **No entry at all, region present, is not
   automatically foreign:** if the on-disk bytes are byte-identical to
   what the ledger's current records would render for that target, the
   route self-adopts — writing the missing entry and proceeding, with one
   printed notice — since nothing else in the codebase produces that
   exact byte string; only a genuine mismatch still refuses. **This is
   stricter than `git status` for the region self-learn owns** — it catches
   an in-marker hand edit the human has already COMMITTED, which
   `git status` reports as clean — and narrower where narrowness is
   correct: an edit outside the markers no longer refuses a write the
   compiler preserves byte-exactly. The record is written for **git** hosts
   too; only the *gate* differs by mode. It is written **inside the
   resolution's own ledger commit**, under the ledger `commit_lock`, before
   that commit — so it opens no second failure window, and a failure of
   that commit is already `HalfWrittenError` (exit 7), never a false exit 6.
   It is swept by `self-learn reconcile` like every other ledger artifact
   (§5's corollary applies to it, and `_RECONCILABLE` was extended so that
   is true and not merely asserted).

   **What a plain host gives up, stated plainly.** No `git log` or
   `git blame` over the compiled canon, no `git revert` of a canon commit
   (already not a correction mechanism — `S-12`), and **no off-machine
   backup of the host's file**. A ledger-side record is a record of
   self-learn's own region, not a backup of the user's file: measured
   2026-08-27, self-learn's region is **15.8%** of the bytes of the sixteen
   files carrying a managed section (44 654 of 283 204; **18.4%** across
   the thirteen that are routable targets rather than `.claude/worktrees/`
   checkouts). A user whose host content wants history should use `git`
   mode, which is why it is the default.

   **A plain host inside a git repository receives only files git ignores
   (S-80).** Before self-learn writes a file there, under the host lock, it
   adds the file's line to a self-learn block of the repository's
   `info/exclude`, which every worktree shares. It refuses, for every actor,
   any file it would change that git tracks or that the repository's own
   `.gitignore` would re-admit, judged at the file's real path. A project
   lesson's addition is refused as `destination-unavailable`; a skill
   lesson's addition into a plain skills root, and any removal, as
   `needs-person`. Lines outside the block are the operator's and are never
   touched. The block only grows, and recompile restores a lost line. One
   repository holds one lock, whatever its registrations. A shelf
   retirement is judged on the files it changes, decided before it
   writes: a rewritten shelf, and the pointer file an emptied shelf's
   pointer leaves, get their line first and are refused when tracked; a
   deleted shelf is asked only whether it is tracked. The pre-flight, the
   ledger's prediction and the write apply the same check (S-77 (5)).

   **One repository, two registrations (S-82).** claude-skills is the
   skills root in `git` mode and a project host in `plain` mode. Every
   write takes the mode of the registration it goes through: a lesson for
   one skill compiles into its `SKILL.md` and self-learn commits it (under
   the autosync pause); a project lesson for the whole repository writes
   only files git ignores. `host remove <path> --skills-root | --project`
   drops one registration and keeps the other. The skills root's own
   `claude-md` takes no new lesson while the two modes differ, because
   both legs would write the same `CLAUDE.md`; a lesson already there can
   always be moved off. The `hosts` selftest row shows each registration's
   mode.

## 5. Producers commit their own writes

Every ledger mutation already flows through the CLI (teach, import,
mine, the resolution verbs). Therefore the ledger repo needs **no
autosync watcher, ever** (H-5): producers commit (pinned subjects) and
push their own writes; the review-session self-push rule carries over.
This closes a v1 wrinkle — pending captures used to ride anonymous
autosync commits; now every capture has an attributable commit.

**The corollary, and its backstop** (added 2026-07-16 after the audit
found the hole open). H-5 composes with the pathspec rule ("every
producer commits ONLY its own paths") into a failure mode neither rule
implies alone: a record whose producer wrote it and then *failed* to
commit it is committed by **nobody, ever**. There is no watcher to sweep
it up and no other producer will name its path. It sits untracked until a
clone deletes it. The miner made this concrete — its landing commit could
fail while `_advance_cursors` ran regardless, so the records were both
uncommitted and never re-mined.

`self-learn reconcile` is the backstop: it finds ledger records/proposals
that no producer committed and commits them under the lock, by pathspec,
with the pinned subject `self-learn: reconcile <n> uncommitted
record(s)`. It runs on demand, at the start of every `mine` run, and
before every `push` — so the window closes without a human being told.

It commits only what exists and is untracked-or-modified: it never
commits a deletion and never completes half a staged `git mv` (that shape
is a broken *resolution*, and guessing at it produces the record-in-two-
places corruption `gitops.known_paths` exists to prevent). Those it
reports and leaves for the verb's own printed repair.

Its correctness rests on the lock invariant: **no ledger/host mutation
may precede its `commit_lock`.** Because every producer holds the lock
from before its first mutation through its commit, anything reconcile
sees uncommitted *while holding that lock* is orphaned by definition
rather than merely in flight. The invariant is enforced mechanically
(`cli/tests/test_lock_invariant.py` walks the package call graph and
fails when any entrypoint can reach a mutation without passing through a
lock), because three separate review rounds established the rule and
three separate files still missed it.

**Recovery runs first; a STOP refuses the batch; `batch` checks once
before item 1 (added 2026-09-11, Sprint 3 spec lane B — §7.2a, `S-62`).**
`reconcile`'s orphan scan is preceded, inside the same lock span, by
intent recovery (§7.2a.3): an interrupted multi-file transaction leaves
a staged rename the scan would otherwise report `blocked` forever, so
recovery goes first and the scan only ever sees a clean-or-ordinary
tree. When recovery leaves any intent `stopped`, `reconcile` refuses
its WHOLE orphan batch — the all-or-nothing contract `blocked` and
`invalid` also carried until 2026-09-27 (*amended, sweep 2 R1:* an
invalid orphan now holds back only itself and the orphans that depend on
it, and a blocked rename only its own record; the rest is committed,
exit 8. A STOP alone still refuses everything) — because the scan can see, and would stage,
the very files the stuck transaction half-wrote; the process exit is 6
with the offender named, and every ordinary orphan under that home,
the miner's own carried-over records included, stays uncommitted until
the STOP is cleared (§7.2a.4). **The `batch` verb runs the same check
once, before item 1**, so a pre-existing STOP refuses the sheet before
anything lands; each item's verb still runs its own check at its own
lock. **A mid-sheet 6 after an earlier item has committed reports 8
(`EXIT_BATCH_PARTIAL`), never 6** — this amends
`u-verbs` §3.3a's rule 3, under which a mid-sheet 6 promoted to the
sheet's exit code over commits that had already landed, contradicting
6's ratified meaning ("nothing was written"); 7 (half-written, repair
named) and the push codes 3/4 are unchanged.

**`serve` is a scheduler, not a watcher (added by `U-engine` Phase 2;
corrected 2026-08-27, gate r1 D-2/M-1).**
H-5 says the ledger repo needs no autosync watcher, ever. The
`self-learn serve` host process does not change that and is not one: it
STARTS producers (`miner.run`, `worker.run`) on a schedule, and each
producer still takes its own `commit_lock`, commits only its own
pathspec, and uses its own pinned subject — exactly as when a verb or a
timer started it. `serve` never stages, never commits, never pushes,
and writes into `cache_dir()` only — `serve.heartbeat`,
`serve.poke`, `serve.schedule` and, since 2026-12-24, the removal of a
taken `serve.mine-request` among them — all already `NOT_REPO_TRUTH` by the
same rule as every other cache write. The `reconcile` backstop is
unchanged and still runs at the start of every `mine` and before every
`push`. The mechanical consequence is in `test_lock_invariant.py`:
`miner.run` and `worker.run` were never roots (`cli._cmd_mine` and
`cli._cmd_worker` already called them, before `serve` existed) and stay
not-roots — `serve` gives every mutation already reachable from them a
SECOND path into the lock-obligation walk, through `cli.entrypoint ->
... -> cli._cmd_serve -> serve.run_forever -> serve._run_tick`, which the
walker checks structurally, without anyone declaring it.

**Two more jobs join the tick** *(Added 2026-09-13, U10 + O-4)*. `serve`'s
one-job-at-a-time tick (§5's own rule, unchanged) gains a steward job,
nightly, after the worker job in the same tick — never before it, since the
steward reads the worker's brief — and an overseer job, weekly, after the
steward job. Both are ordinary `serve` jobs in exactly this section's sense:
each takes its own lock, commits under its own pinned subject, and `serve`
itself never stages, commits, or pushes on their behalf (H-5 unchanged).
*(Amended 2026-09-24.)* So each publishes its own writes: every write inside
a steward or overseer run is `no_push`, and the run pushes once when it ends,
however it ends (complete, partial, a failed attempt, or an exception), if
the ledger `HEAD` moved during the run and something is still unpushed — the
bare `self-learn push` verb, so hosts the run committed into go too. A dry
run and a `no_push` request publish nothing.
`_steward_is_due`/`_overseer_is_due` follow the existing
`_mine_is_due`/schedule-state-parity shape; both run inside the same
`_worker_autokick_disabled()` span the mine and worker jobs already share,
for the same reason given there: no producer's follow-on tail may spawn a
detached child while `serve` is mid-tick. `doctor serve` and `status
--fast` gain `steward_last_run_at` only, read from the cached marker;
`steward_cases_since_overseer` walks the case store and stays on full
`status`, while `overseer_last_run`/`overseer_next`/`overseer_open_questions`
remain additive JSON fields *(Amended 2026-09-14, U10 fold r1a S6)*,
following the precedent §7.2a.7 already set for the intent-recovery status
line (full field list: §7.2a.7 as amended).
`systemd/self-learn-overseer.service`/`.timer` (weekly `OnCalendar`,
`Persistent=true`) join the miner/host unit pair; `install.sh` links but
never enables them, unchanged from every other unit this repo ships
(`CLAUDE.md` § Layout).

**A premises job joins the tick** *(Added 2026-10-31, `03-decisions.md`
S-104; `02-schema.md` §3a.10.6)*. A `premises` job, due once a day
and run before the steward's nightly slot, runs every premise probe and the
three placement checks and writes its observations to the cache
(`<cache>/premises/observations.jsonl`, `NOT_REPO_TRUTH`). Its one ledger
write is a `refresh` premise's code-only re-baseline, under its own
`commit_lock` span and pinned subject (`self-learn: premises refresh …`),
pushed the way a steward run pushes; `serve` itself still never stages,
commits or pushes. It needs no model call, no new unit and no timer.
`premises.enabled` (tier C, default true) gates it; `_steward_is_due` counts
the `premise-moved` and `premise-extract` inputs it makes selectable.

**The host process picks up new code itself, between jobs** *(Added
2026-10-31, `03-decisions.md` S-119)*. A landing used to need a
hand restart of `self-learn-host.service`, and on 2026-10-31 at 03:45 that
restart killed the nightly mine nine seconds in. Now `serve` records, at start,
a hash of every Python source file of the `self_learn` package it imported
and of the `model_routing` package beside it, which holds the router's prices,
retry rules and web clients
(path and content, so a landing and an uncommitted edit both change it, and a
commit that changes no file does not). At the end of every tick, when no job
is running (each job is counted while it runs and the check refuses while the
count is above zero), it hashes again. A changed hash that reads the same on
two consecutive checks, so a merge still writing files is not caught half-way,
is first imported in a fresh interpreter (`python -P -c "import
self_learn.cli, self_learn.serve"`); if that fails, `serve` stays on the code
it runs (`reexec-refused`). Otherwise it
writes the heartbeat ("restarting on new code") and a `reexec` row in
`serve.journal.jsonl`, and replaces itself with the same command line
(`os.execve` of `sys.orig_argv`): same pid, so systemd sees no restart, and
the new image loads the new code. A job is never interrupted, so a landing can
never kill a running mine. `serve.restart_on_new_code` (tier A, default
`true`) is the rollback switch. What a re-exec cannot pick up is the unit file
itself: when the host unit file changed after the process started (read only
under systemd, `INVOCATION_ID` set, and only when the unit is linked), `serve`
writes one project notice (§7.5, source `code`) for the checkout the unit file
lives in, naming `systemctl --user daemon-reload` and then a restart of
`self-learn-host.service` while no job runs (the heartbeat file has no
`running` key; a restart mid-job kills the job), and marks it done once the
service has been restarted onto that file. `serve` itself never runs
`systemctl` (the module's host-safety and portability rule, stated at
`serve.unit_dir`).

*Amended 2026-10-31 (S-119, gate r1):* the venv. The unit starts
`serve` through the wrapper's `uv run`, which syncs the venv to the lock; a
re-exec runs the interpreter directly and syncs nothing. So the hash also
covers the uv project's `pyproject.toml` and `uv.lock`. When they changed,
`serve` first runs `uv sync --project <cli> --inexact` (the `uv` in `UV`, which
`uv run` sets, else the one on `PATH`; `--inexact` because `uv run` never
removes packages either), then the import check, then the re-exec. When the
import check fails with `ModuleNotFoundError` or `ImportError` and the venv
was not synced yet, `serve` syncs it and checks again. A refusal (a failed
sync, or code that still does not import) keeps the running code, is tried
again when the code changes or after an hour (an environment fixed meanwhile
is picked up), and writes one project notice for the checkout the code lives
in (source `code`, renewed on a later refusal) saying the host process is held
on its old code and why. *Amended 2026-10-31 (S-119, gate r2):* the
notice follows the hold. A later refusal for another reason replaces its words;
an `os.execve` that fails leaves it (or writes it, "the restart failed"); and it
is marked done when the hold ends, by whichever way it ends: the code on disk is
back to the running code (a revert), or a process starts (`run_forever`'s
start-up: the new image after a re-exec, a reboot, or a restart of the unit,
each of which runs the code on disk). It is never marked done before the exec,
so a failed exec cannot leave a done notice over a held process.

**A daily maintenance recompile joins the tick** *(Added 2026-10-31,
S-119)*. A `maintenance` job, due once a day (marker in
`<cache>/maintenance/recompile.json`, written when an attempt starts) when
`hosts.yaml` exists, runs after the premises job and before the steward. It
asks the drift check's own computation (`selfcheck.unrecorded_targets`) which
managed targets carry self-learn's markers with no compile record (verdict
`unknown`) and runs one `recompile` narrowed to the live lessons on them
(`only_records`, never `--adopt`). Where the region on disk is what the ledger
renders, that writes the missing record (S-102 M2.4) in one `recompile resync
record(s)` ledger commit, which the job pushes once, the way a steward run
publishes. A target the recompile refuses (a plain host's tracked file, S-80;
a hand edit; two registrations under two modes, S-82) is left as it is, and
named with its reason on stderr and in the cache file, once a day, for the
host policy or the steward's `@writable` input. While the host process runs
(its heartbeat is fresh), `--selftest`'s drift row says the daily maintenance
recompile records such targets instead of telling a person to run `self-learn
recompile`, and names `recompile --adopt <target>` only for a target the last
run could not record, and says when its last run failed, with the error. The
job's ledger commit carries `By: maintenance`, so the overseer's hand-step
census (S-105) counts it as a job's act, not a shell's. The job never calls a
model.

**Tool changes on registered hooks** *(S-300, §7.4)*. Daily
maintenance also checks the registrations of live hooks, even on a day
when no script needs recompiling. After any regeneration and placement,
it checks each mismatch again under the ledger lock. It uses the same
activation checks and backup as a sheet, with two extra requirements.
The link or rule and the registration must still exist, and
`overseer.hook_activation` must be on. The job never switches a hook on.
It skips scripts whose placement failed or remains pending. It names
each repair (`hooks_rematched`) and each refusal with its reason
(`hooks_refused`) in the cache and log. A refusal leaves other work free
to run. The next daily attempt checks again. A matcher that already
covers every guarded tool under the right event needs no daily warning
or write, even if someone widened it to `*`. An unreadable or malformed
settings file gets one report for the whole run under `settings.json`.

**Empty markers in a file git tracks** *(S-275, amending
S-271)*. A plain host's retirement still takes the lesson out under
S-89 and records the resulting section as before. A full or targeted
`recompile` leaves an empty tracked pair alone. Under normal operation the
two lines stay for at most one night. Only daily maintenance removes them.

Each run checks the current plain registrations and their managed
destinations on disk. These are the project's `CLAUDE.md`,
`CLAUDE.local.md` and rules topics, and the skills root's `CLAUDE.md`
and skill files. A link must stay in the same git work tree and the
same host. The closest registered directory containing the real file
owns it. Where the same root has two modes, destinations shared with
the git registration stay untouched, including through links. A
project-only file still uses the project registration.

Under the ledger and host locks the job requires a tracked file with no
routed lesson and a managed compile receipt for that host and real file.
An example pair without that evidence stays in place. The job looks
for one exact begin line and one exact end line. Between
them only blank lines are allowed, including spaces and tabs. The two
marker lines alone go. Every other byte and the file itself stay. The
job uses S-89's tracked snapshot and line checks and checks the file
version at replacement. A competing save or unavailable safe swap
stops that edit. A later save is never rolled back to the old snapshot.

The change stays unstaged and uncommitted. The job writes a line in
the run's journal. It reads receipts without changing them, leaves
no separate notice and keeps no list to retry. A
crash, discarded edit, branch switch, deletion or change of tracking
is handled by inspecting the checkout afresh next night. Self-check
reports pending pairs, current refusals with the file and reason, and
uncommitted marker removals visible against HEAD. A retired record
owes no markers in a tracked plain file where the section is gone.

**Limits.** A crash during a swap or overlapping saves can leave a
temporary copy beside the target. Daily maintenance and self-check
name copies with this job's distinctive `.self-learn-empty-markers`
prefix in the managed folders. They leave those copies in place
because one may hold an editor's save. An editor still writing to the old
inode after replacement can lose that write. The existing retirement
window also remains. Words added to the departing lesson itself after
the hand-edit check but before regeneration can leave with that lesson.

The host process’s two cache writes (the marker file and the re-exec rows) are
`NOT_REPO_TRUTH`.

**The occasions job joins the tick** *(S-263)*. An `occasions` job runs
after the mine, premises, maintenance and `user-model` jobs and before the
steward (12 §15). It belongs to a day: that of the newest time the mine was due.
It waits until that mine has finished, or three hours after that time when none
does (`STEWARD_MINE_GRACE_SECS`), and the day is stored in
`<cache>/occasions/state.json` when the run starts, so no day is run twice and a
day missed is caught up until the next mine is due. While
`occasions.reader_enabled` is on it is due every night; otherwise only when the
weekly search is, or when a saved answer or a finding is still open, which is
asked once a day. A lock in the same folder keeps a
run started by hand and the host's apart. Its result reads `ok`, `failed`, or
`held` when something outside it kept every call from being answered (12 §15). Its only ledger
write is the telemetry flush.

**The overseer's catch-up rule and the same-week guard** *(Added 2026-09-19,
`03-decisions.md` S-68)*. The weekly job is due on the first tick at or after
**Sunday 04:15 local for which that week is not done — whatever the weekday**.
A machine that was off all Sunday therefore runs the missed week on Monday
instead of skipping it in silence, and the product does not depend on
`Persistent=true` on a timer that is linked but never enabled to do it. **Only
the most recent Sunday boundary defines the current week**: after a longer
outage, older undone weeks are subsumed by that one catch-up run rather than
replayed one per week — the overseer's population is everything since its
last run, so the single run covers them, and nothing is run retroactively.
"Not done" is S-68's own test: a run for that week completed, or its attempts
reached `runs.attempt_cap` — read from committed run records, never from the
cache marker alone. **The catch-up applies only once a previous run exists**
(coverage's `last_run_at` is not null; orchestrator ruling 2026-09-19): an
overseer that has NEVER run stays on the plain calendar rule, due at the next
Sunday 04:15 local, so turning `overseer.enabled` on midweek cannot trigger an
immediate unattended first run. `self-learn overseer run` remains the way to
start the first one by hand, watched. The same test is the **same-week guard, and it lives in
the runner, not in the scheduler**: whoever starts an overseer run — the
`serve` job, a hand-typed `self-learn overseer run`, or the systemd timer if
a human ever enables it — re-checks it inside the run and holds without
writing when the week is already done, so two entry points cannot double-run
one week even with both enabled. A held run is a held outcome under the
unattended-run contract (`FW-85`), not a failure. Committed unfinished work
stays due regardless of the calendar, unchanged from O-4: a failed attempt is
retried after the existing two-hour attempt cooldown
(`miner.ATTEMPT_COOLDOWN_SECS`), on any day, until the week is done or the
cap closes it. *(Amended 2026-09-24, S-68: a hand-typed `self-learn overseer
run` is a manual run and is exempt from this guard — the user's words, "user
initiated runs don't count toward the weekly limit" — and, by the user's choice
of "No, Sunday still runs", its completion does not make the week done, so the
scheduled run still happens.)*

**The steward's schedule and retry** *(Added 2026-10-31, `03-decisions.md`
S-115; the steward's mirror of the overseer paragraph above)*. The
steward runs **once a night, after the mine**, and **a run that failed or was
held is retried after two hours**. Before, one rule did both jobs badly: a
20-hour `steward.cooldown_secs` rolled from the last attempt, so every run
started about four hours earlier than the one before (live: 10-19 03:04Z,
23:22Z, 10-20 19:36Z, …), and a run held by an expired login at 22:07 PDT on
2026-10-30 waited 20 hours after the user logged in again at about 22:30.
`serve._steward_is_due`, after the S-68 cache test and the STOP check:

1. **Committed unfinished work** (a failed attempt, an environment hold, a
   partial run) is due once its last attempt is `steward.RETRY_SECS` old — two
   hours, the same value as `miner.ATTEMPT_COOLDOWN_SECS` — on any day. The
   last attempt is the later of the cache attempt journal's newest attempt row
   and the committed `last_attempt_at`; the journal's rows of an attempt (its
   end and push rows included) are written after that stamp, so the journal is
   normally the later one, and the committed stamp stands alone when the cache
   was lost. `steward.cooldown_secs` does not apply. The attempt cap still closes a run
   that keeps failing on its content (`runs.attempt_cap`, 02 §3a); an
   environment hold counts nothing and costs one fast failing call every two
   hours while its cause lasts, and the user is told once per cause.
2. **New work** (no unfinished run; at least one input, §3a.8 of
   `02-schema.md`) is due in the **nightly slot**: the slot opens on the first
   tick at which today's mine pass has finished after today's mine target
   (`miner.last-run` newer than the jittered target `serve` already keeps),
   or at that target plus three hours whatever the mine did (failed, off,
   still running); until it opens, yesterday's slot is the current one. A
   slot is taken by a run that started (selected its inputs) at or after its
   target. New work is due when the current slot is not taken and the last
   start is at least `steward.cooldown_secs` ago (default 43200 s, 12 h: only a
   minimum gap between two starts, so a run started by hand in the afternoon
   leaves the night's run alone and two runs can never pile up). A steward that
   has never run takes the queue at once. Inputs keep S-81's rule (an
   eligible lesson is new work when committed or released after the last
   selection), and a lesson whose deferral came due since then is new work too.
   In the same tick the mine job runs first, then the premises job, then the
   occasions job, then the steward, so on a normal night the steward starts right after the mine.

The heartbeat's preview (`next_job`, which `doctor`'s serve row prints) reads
the cache only, like the overseer's: when the journal's newest `attempt-start`
row is newer than the last completed run (`steward.last-run`) a run is
unfinished and the preview names the instant the predicate makes it due (the
journal's newest attempt row plus two hours); otherwise it names the next slot
not yet taken, no sooner than the minimum gap nor than two hours after the
journal's newest attempt row (the cache test holds every run that long).
Unfinished is judged from `attempt-start` rows, never from the newest attempt
row of any status: a completed run writes its last-run stamp with its end row,
and its `recompile` and `push` rows come seconds later, so that comparison
would read almost every completed run as unfinished *(gate r1 of
S-115)*. The environment-hold notification says when the run tries again
("after <date> <time> (every 2 h while the cause lasts)") and the one step the
person takes. *(Amended S-120.)* That step comes from ONE map,
`failure_class.hold_fix`: for a login that no longer works
(`failure_class.is_login_failure`) "run `claude`, then `/login`", led by words
true to the cause ("The login has expired" only when the cause says expired,
"Claude Code is not logged in" when it says so, else "The login no longer
works"); for a rejected API key (`invalid x-api-key`) the same step plus "if
ANTHROPIC_API_KEY is exported, it may be the wrong key", and for `API Error:
403` the login step, as the hook named before the map was unified *(gate r1
MINOR 1)*; for credit, a model name or an old Claude Code (including the
classifier's own "is too old"), its own step ("To fix it: …"); a cause with no
known step keeps only its cause line. The session-start status's
`steward_hold_fix` (`steward.nudge_fields`) reads the same map, so the notification
and the hook never name different fixes for one cause. The preview also knows
the rotation, and stays cache-only *(gate r1 MAJOR 1)*: the due check's rotation
clause and the daily premise sweep, which ask "is a premise review overdue
enough to make the steward due by itself" (`steward._premise_review_overdue`)
anyway, keep their last answer in `<cache>/steward/review-overdue.json`
(`{at, date, head, overdue}`, `NOT_REPO_TRUTH`), keyed with the ledger HEAD (read
from the ledger's git files, not by a git process) and the UTC day. When the
rotation is on and that file says overdue for today at the current HEAD, the
preview's reason reads "for its overdue premise reviews" instead of "when there
is work"; a missing or stale file reads as not overdue. The preview never asks
the question itself and never reads a committed manifest. The instant is
unchanged, because the same cooldown and slot gates decide it.

**The stranded-lesson census** *(Added 2026-10-31, S-115)*. After
every steward job, and once a day after the premises job, `serve` takes the
census of `02-schema.md` §3a.8's positive invariant (`steward.stranded_lessons`)
and keeps it in `<cache>/steward/stranded.json` (`{at, count, lessons}`,
`NOT_REPO_TRUTH`), where the session-start status can read
its count without walking the ledger. *(Amended S-120.)* The path and
the reader (`steward.stranded_path`, `steward.read_stranded`) are spelled once, in
`steward`, which the status reads and `serve` imports; `serve` is the only
writer. A census that could not be taken leaves
the last file as it was. While it finds a lesson it also keeps one `health`
notice (§7.5) for the installed self-learn checkout.

**A job that raises is logged** *(Added 2026-09-27, fail-state audit
finding 6)*. `run_one_job` still turns a job's exception into a failed job
record, so one job never ends the process; it now also writes the error and
its traceback to stderr (the service log, journald under the unit) and one
`crashed` row to the job's own journal — the steward's or the overseer's,
where the cooldown reader finds its attempts — or, for a job with no journal
of its own (mine, worker), to `serve.journal.jsonl` in `cache_dir()`
(`NOT_REPO_TRUTH`, a fourth cache file beside those named above), where the
inbox reads it (`02-schema.md` §3a.11). Before, the
exception reached only the job record, which nothing read.

**A raise inside either due-check is a HOLD, not an attempt** *(Added
2026-09-19, S-68)*. It is logged, it increments no attempt count, and the job
is not due this tick. It arms that job's cache-side cooldown so the tick loop
cannot spin on it; while the cause persists it is shown in the `doctor` serve
row and the heartbeat as the reason that job is not running, and the user is
notified once per distinct cause, never once per tick. It never escapes into
`_run_tick`, where one exception ends the whole `serve` process — miner,
worker, steward and overseer together — and ends it again on every restart
while the cause persists. **Ordering, for both jobs: the cooldown test reads
only the cache attempt journal, and is evaluated BEFORE any git read.** Today
`_steward_is_due` reads committed manifests before it looks at a cooldown at
all (`serve.py:481-488`), so a wedged git would be re-entered on every 60-second
tick; with the order above it cannot be retried faster than the cooldown.
Counting a due-check failure as an attempt is explicitly NOT the rule: a check
that could not even read the state took ownership of nothing, and three ticks
against a broken git would otherwise exhaust a cap of 3 and park lessons
nobody examined. The case that motivated counting — an exception that recurs
identically on every resume — needs no help from the due-check: that attempt
is counted at its start, inside the run (`02-schema.md` §3a), so it reaches
the cap and closes out on its own.

## 6. Cache namespacing

`~/.cache/claude-skills/self-learn/` → `~/.cache/self-learn/` in the
same migration (the old name embeds the host it no longer belongs to).
State keyed under a hash of the ledger-home path (H-4) so a future
second home (06's shared team ledger beside the personal one) is a
config away, not a redesign. One-time migration moves cursors, journal,
markers, spool; the sentinel path change is coordinated with
claude-skills-sync in the same commit pair.

**Hermetic guarantee (`U-cachelit`, 2026-08-28, FW-130):** every test
suite in this repo (CLI, UI) redirects `XDG_CACHE_HOME` for the whole
test session — a session-scoped floor UNDERNEATH each package's own
per-test redirect, never merely per-test alone — so a namespace under
this scheme is written to the REAL `~/.cache/self-learn` iff a real
`self-learn` invocation resolved it, never as a side effect of running
either suite; both suites' `conftest.py` also carry a session-scoped
guard that fails the suite's own session, by name, if that guarantee
is ever broken again.

**Orphan sweep (S-99, 2026-10-30):** the guarantee above stops
the suites; it cannot stop a scratch run or a home deleted by hand, and the
`home-<digest>` name is a one-way hash. So `worker.cache_dir` records the
home's path in `<cache>/home-<digest>/.home`, and `cache_gc.prune` (run by
`serve` at start and daily) deletes a `home-*` directory only when its
record hashes to its own name, the recorded home does not exist, and no
file under it has changed for 7 days. A directory with no usable record is
left alone; the ambient home and the serving daemon's home are never
swept. The same pass deletes `host-<slug>.commit.lock` files that no
process holds and that are 30 days old (1 day when the host path is under
`/tmp`); `gitops._flock_lock` re-checks, after locking, that the file it
holds is still the one at the path, so a sweep cannot split a lock.

**Running the two suites (pre-existing, unrelated to the guarantee
above):** a bare `pytest` invoked from the worktree root, given both
packages' `tests/` directories, collides — neither package's `tests/`
is an importable package (no `__init__.py`), so pytest's default
rootdir-based import mode binds each same-named module (`conftest.py`,
`support.py`, `test_serve.py`, …) to ONE entry in `sys.modules`; the
second package's copy then either fails to import (`support.py`'s
UI-only names missing from the CLI's own `support.py`, already bound
first) or errors outright (`import file mismatch`). Measured: `uv run
--project plugins/self-learn/ui pytest plugins/self-learn/cli/tests
plugins/self-learn/ui/tests` — 18 collection errors, all this shape.
Each suite has its own sanctioned entry point instead (CLI: `plugins/
self-learn/cli/scripts/suite`; UI: `cd plugins/self-learn/ui && uv run
pytest`, explicit `tests/` path) — this has always been true and is not
something this unit changed.

**Session copies (2026-09-28).** The user's words: "go ahead and just
capture everything." After every model session the seam copies Claude
Code's own transcript of it (and its `subagents/` files) into this
namespace at `sessions/<surface>/<run id>/<session id>.jsonl` — cache,
not ledger, because a transcript holds raw tool output. The ledger and
the journals get only a record: session id, the copy's cache-relative
path, its size, and counts of entries and assistant blocks by type
(`02-schema.md` §3a.5). Nothing self-learn builds for a model reads this
directory, and the steward's sessions are denied reads of it by the
invocation charter (2026-09-28, follow-up 5; the overseer's reads are
fenced to its workspace already). `sdk.capture_sessions` (default on) turns the copies — and the
summarized thinking every session asks for — off. Copies are not pruned;
`self-learn doctor` shows their file count and total size (the INFO row
`sessions`, 2026-09-28, follow-up 6).

**The lesson index and the host unit's environment (U2, 2026-09-26).**
The lesson index (`02-schema.md` §3a.7) lives in this namespace at
`index/lessons.sqlite` — cache, not ledger; deleting it costs a rebuild.
It embeds with Gemini only when `GEMINI_API_KEY` (or
`SELF_LEARN_GEMINI_API_KEY`, read first) is in the process environment.
The systemd user manager does not inherit the shell's environment (the
same B-1 fact §7.1 names), so `systemd/self-learn-host.service` reads an
OPTIONAL environment file, `EnvironmentFile=-%h/.config/self-learn/env`;
the leading `-` makes a missing file fine. The user fills the key line
there from Bitwarden Secrets Manager (user, 2026-09-26 19:32: "we use
bitwarden secrets manager on this machine. don't wire bws into the
project itself, just know it's what we use") — self-learn never calls a
secrets manager and never reads a key file itself. Without the file the
index runs word-search only and its status says why. A unit edit is
inert until the unit is reloaded and the host restarted.

**The inbox's cache (S-121, 2026-10-31c).** The
attention reader (`02-schema.md` §3a.11) keeps only cache here, never
ledger truth: `attention/seen.json` (which items the person has seen; a
lost file only shows items once more), `attention/registrations.json`
(the plain registrations the inbox has seen and when each first appeared),
`attention/login-ok.json` (a successful login check, which ends a
`credentials` hold), `attention/claims/<id>.json` and
`attention/runs/<id>.json` (approved work's claim and launch, written by
later lanes), and `workspace/<item-id>/` (the ask agent's working directory
and `pending.jsonl`, the workspace rows kept while the ledger is STOPPED,
which `workspace.append` seals into the ledger and removes). Each writer is
a `NOT_REPO_TRUTH` entry of the lock invariant.

## 7. Migration plan (ledger-first; worktree + pre-migration audit)

- **T-H1 · Home bootstrap** — `~/.self-learn` git init, private remote,
  layout dirs, hosts.yaml seeded with EXACTLY two entries:
  ```yaml
  skills_root: ~/repos/claude-skills   # covers all 3 skills (glob)
  projects:
    - path: ~/repos/claude-skills
  ```
  **There is no dotfiles/user host entry in `hosts.yaml`** (audit
  correction 2026-07-16, M-2, still true today): `host add --kind
  dotfiles` is refused by design, and `~/.claude/CLAUDE.md` is
  deliberately NOT hosts-gated — it is a first-class PLAIN host by
  construction (`U-hostmode` §4.8.1, landed 2026-08-28, §4 item 5),
  never registered, never carrying a `.self-learn-host` marker. UNTIL
  2026-08-28 the SAME never-hosts-gated invariant held for a different
  reason: it routed through the chezmoi flow, which §2 already called
  "a host that was ALWAYS external" — history now, not the live
  mechanism. An earlier draft of this line said otherwise (before the
  2026-07-16 correction); the implementation (`HOST_KINDS =
  skills-root | project`) is correct and this doc was wrong.
- **T-H2 · History extraction** — `git-filter-repo` over a claude-skills
  clone: every `**/.self-learn/**` path (root + per-skill buckets +
  telemetry) rewritten into the §3 layout, grafted into the home repo;
  verify the digest's `git log --grep '^self-learn: reject '` still
  answers there. Buckets then deleted from claude-skills (one commit,
  after verification).
- **T-H3 · Code refactor** — ledger.py (home resolve = `~/.self-learn`
  or SELF_LEARN_HOME; discover_buckets on the new layout), hosts.yaml
  reader + `host add` verb, bucket_dir_for_scope (+ project-path
  binding), compilers (targets via registry; route-time host gate),
  two-phase route + drift selftest, digest relocation, worker + miner
  path updates, cache move, **doctrine/rubric resolve relative to the
  CLI package** (they ship with the product beside the skill — never
  via any home; this also pre-clears the step-2 extraction). Test
  fixtures (`make_home`) rebuilt around home+host sandboxes.
- **T-H4 · Deploy cutover** — env/unit updates, cache migration shim,
  the dangling-symlink sweep across ~/.claude/skills, ~/.claude/hooks,
  ~/bin, systemd (the hypr-doctor-drift lesson), claude-skills
  CLAUDE.md rewritten to "ledger HOST" framing, plugin README updated.
- **T-H5 · Acceptance (user-present)** — a real capture lands in
  `~/.self-learn` with its own commit; a route compiles into
  claude-skills SKILL.md two-phase with both pinned commits; a mined
  candidate from a FOREIGN project lands in that project's bucket and
  its card shows the route-time host gate; drift selftest catches a
  hand-broken marker; miner overnight run green under the new cache.

### 7.1 Cutover runbook (audit-corrected 2026-07-16)

Two reviewers audited this migration before it ran. The design and the
extraction survived; **every blocker lived in an unguarded window of the
sequence**, and all are dissolved by stopping the daemons first plus two
hard gates. The corrected order (see the README revision log for the
findings):

0. **Snapshot** (nothing destructive yet): `cp -a` the old cache dir,
   record the master SHA, tar all four bucket dirs, count records (39).
1. **Stop the daemons FIRST** — miner timer + autosync watcher; confirm
   no run in flight. Nothing in the migration depends on them being up,
   and their liveness is what makes B-2/M-1 possible.
2. **Flush + commit** — `telemetry flush` (old code, old paths) then
   commit; `git clone` sees committed state only (m-3), and the watcher
   that used to guarantee a clean tree is now down.
3. **Doc/unit fixes land in the branch BEFORE the merge** (M-3): the
   runtime instruction files (SKILL.md, commands/review.md, README) are
   what the agent operates from — stale bucket paths there silently
   mislead. Miner unit gains `Environment=SELF_LEARN_HOME=%h/.self-learn`
   (B-1: the systemd user manager does not inherit the shell's env).
4. **Extract, then RECONCILE as a hard gate** — record count in the
   extracted repo must equal the snapshot's 39, else ABORT (B-2).
5. **Bootstrap the home before ANY new-code CLI call** — `test ! -e
   ~/.self-learn` first (B-3: `teach` auto-creates the home and would
   collide with the move), then move, seed hosts.yaml + project
   meta.yaml, commit, create the private remote, push.
   **The project bucket dir must be named by the CURRENT code's slug, and
   the script must DERIVE it, never type it** (audit correction
   2026-07-16, MINOR H). `hosts.slug_for` gained a
   `-<sha256(resolved)[:8]>` suffix — the readable `/`→`-` shape alone was
   many-to-one (`/w/a-b` and `/w/a/b` both render `-w-a-b`), so two
   projects shared one bucket and B's records compiled into A's CLAUDE.md.
   An earlier draft of this runbook still showed the old, suffix-less
   bucket name; a hand-typed name would create a bucket the code then
   cannot find, silently opening a SECOND one beside it. So:
   ```bash
   slug=$(python -c 'from self_learn.hosts import slug_for; \
     print(slug_for("~/repos/claude-skills"))')
   mkdir -p ~/.self-learn/projects/"$slug"/{pending,resolved,proposals}
   ```
   (Verified no live impact at the time of writing: no `projects/<slug>`
   dir exists yet, so nothing needs renaming — the correction is to the
   runbook, before it runs.)
6. **Merge the code**, then `git rm` the old buckets (recoverable from
   history — this is NOT the point of no return).
7. **First new-code CLI call migrates the cache** — daemons still down.
   THIS is the actual point of no return (the shim moves, not copies).
   Gate on it: buckets ≥ 5 and cursors present (B-1's silent-all-clear
   is why the gate is a script assertion, not an eyeball).
8. **Redeploy + sweep** — `./install.sh` (which also deploys the
   SessionStart hook that was never symlinked — audit PC-1), then sweep
   `~/.claude/skills`, `~/.claude/hooks`, `~/bin` for dangling symlinks.
9. **Restart daemons**, then run T-H5 acceptance.

Standing corrections from the same audit: **PC-1** — the SessionStart
hook has never been deployed or registered (install.sh symlinks it;
`settings.json` registration stays manual by design), so the miner's
36 h staleness line does not exist on this machine until step 8 + a
manual settings edit. **PC-2** — H-6's rejected-proposal history is
currently *vacuous* (zero rejections ever); the invariant holds and
costs nothing, but it protects a memory that does not yet exist.
- **Step 2 (after T-H5 settles): product-repo extraction** — code +
  corpus to the self-learn repo via filter-repo, own install.sh,
  claude-skills marketplace entry dropped. Its details stay §8-thin
  until step 1 is live; nothing in T-H1..5 blocks or presupposes it
  beyond the package-relative doctrine/rubric pin.

## 7.2 The concurrency invariant (added 2026-07-16, after 7 review rounds)

H-5 made concurrent producers the norm (teach, import, the kicked
worker, the nightly miner, and the verbs all commit into ONE ledger
repo, several from detached processes). That promoted a dormant git
wart into a live corruption path, and hardening it consumed four fix
rounds. The durable outcomes:

- **H-7 · No ledger/host mutation may precede its `commit_lock`.** The
  lock opens BEFORE the first mutation of a repo and is held through
  that repo's commit. Scope is `[first mutation → commit]` — NOT the
  whole verb (that held the lock across network pushes, blocking every
  other producer) and NOT `[stage → commit]` (verbs mutate before they
  stage, e.g. `resolve_record`'s `git mv`). Push runs OUTSIDE the lock;
  `push_with_retry` takes the lock itself around `pull --rebase
  --autostash + re-push`, in the repo being rebased, so no caller can
  forget it. Every git call is timeout-bounded.
  **Second clause (added 2026-09-11, Sprint 3 spec lane B — the intent
  bracket, `S-61`):** the four D7-covered transactions — `hosts.host_add`,
  `hosts.host_rebind`, `hosts.host_remove`, and the collapse leg of
  `verbs._execute_route` — open an *intent* (§7.2a) inside their lock
  span, BEFORE the first mutation, covering every ledger path the span
  touches, and close it AFTER the commit — so the lock and the intent
  bracket nest as `acquire → begin → mutate… → complete → commit →
  finish → release`, never in any other order (with `S-63`'s host-phase
  record the close moves past the last recorded host step, which for
  the retirement leg sits outside the ledger span; the lifetime and
  lock arrangement for that case are `FW-157`'s pre-build decision,
  §7.2a.9 — no other reordering is permitted). Any other multi-path
  transaction is outside D7 until a ruling widens it (`FW-157`(a)).
  The lock is what makes an intent found at acquisition a *leftover*
  (its writer crashed) rather than a live peer's; the intent is what
  makes the multi-file span recoverable, which the lock alone never was.
- **Why the lock exists (measured, not argued):** without it, a racing
  `pull --rebase --autostash` commits git CONFLICT MARKERS into a
  record file and reports success — an unparseable record, exit 0,
  clean `git status`. The pathspec-commit layer survives a pure rename
  and a non-colliding edit; it cannot survive this.
- **H-8 · The rule is machine-checked, not review-checked.**
  `tests/test_lock_invariant.py` states H-7 as a call-graph property:
  every function parsed from source, mutating leaves propagated by
  fixpoint, entrypoints derived (a root = no in-package caller), a
  violation = an obligation reaching a root. Exemptions are
  fail-closed. This exists because four rounds of patching the
  *reported* sites simply relocated the bug to the file nobody listed.
  **Second check (added 2026-09-11, Sprint 3 spec lane B, `S-62`):** the
  recover-or-refuse contract of §7.2a is pinned by a SEPARATE
  fail-closed census test, not by bending the walker: every call to
  `commit_lock` under `src/self_learn/` — the attribute form
  `gitops.commit_lock(` in other modules AND the bare `commit_lock(`
  inside `gitops.py` itself (`push_with_retry`'s take is bare; the
  census matches the resolved name, not one spelling) — is one of (a)
  the ledger-write wrapper itself, (b) a ledger site on §7.2a's exempt
  list, named by qualified function name, or (c) a host-repo
  acquisition, likewise named — and an unlisted site turns the test
  red; the census's positive control is the bare `commit_lock(repo)`
  in `gitops.py`. The walker's own lock set (`_LOCKS` in
  `tests/test_lock_invariant.py`) gains the wrapper's name if the
  promotion renames it (`_ledger_write` is already in the tuple),
  because a callee's lock never discharges a caller's obligation. The walker
  cannot express call ORDERING ("recovery ran before the first
  mutation"); that property is proven by the mutations §7.2a's test
  plan names, not by a structural test.
- **A layer must not assert state it cannot know.** `HalfWrittenError`
  (exit 7) vs a clean refusal (exit 6) are different facts; the
  constructor *requires* `repair=`, so no surface can report
  half-written state without naming the fix. `reconcile` (verb +
  miner-run-start + `push`) makes an uncommitted record self-healing
  rather than narrated data loss.

**Recorded as narrower-than-claimed** (final verifier, 2026-07-16 —
none reachable by current code; fix when touched): exemptions are
function-scoped, so a ledger write added inside an already-exempt
function escapes the check; 11 of 19 runtime lock-contention cases bail
on validation before reaching the lock (notably `host add`, whose
fixture pre-registers the host); nine checker-evasion spellings exist
(aliased writes, `getattr`, dynamically-built git argv, absolute
imports) — the checker pins today's house style, not the rule itself.
The model's own writes (the worker's `claude -p`, `cwd=home`) can never
be lock-guarded and are unfixable by AST — `reconcile` is the answer
there. *Amended 2026-08-19 (U-docs):* still true of the model's own
writes on either backend — but since `U-attrib` (`S-32`) those writes
land in an exclusive **stage**, and the **install** from stage into the
ledger runs inside the worker under the commit lock. The unguardable
window is now the stage, which no other producer reads, rather than the
ledger itself; `reconcile` remains the answer for anything that escapes.

## 7.2a The intent transaction (D7) and the recover-or-refuse contract (added 2026-09-11, Sprint 3 spec lane B)

Sprint 2 lane M-W shipped a crash-safe multi-file ledger transaction
under decision D7 (`decisions-2026-09-04.md`, ruled 2026-09-04; three
gate rounds against real `SIGKILL`s, 2026-09-05). It was never written
into this corpus: until this section, the mechanism lived only in
`intents.py`'s module docstring. This section is the NORMATIVE text —
`03-decisions.md` rows `S-61` (the transaction), `S-62` (the
generalised contract) and `S-63` (the host-phase record) carry the
decisions and their rationale and point here. Code of record: `intents.py`,
`reconcile.py`, `gitops.py`, `batch.py` at master `a41ddb3`.

### 7.2a.1 The intent file

An intent is ONE JSON file at `<home>/.intents/<id>.json`, `id` twelve
hex characters, written under the ledger `commit_lock` before the
transaction's first mutation, rewritten by recovery when an attempt
fails (§7.2a.3), and removed after its commit. It lives in
the ledger home, not the XDG cache: the cache is not guaranteed to
survive a reboot and is namespaced by a hash of the home, while an
intent's only durability requirement is "outlives the crash it
recovers from", which the ledger's own directory satisfies by
construction. No `.gitignore` entry: an untracked `.intents/*.json`
matches no reconcilable path shape, so nothing in the tree ever stages
it, and a stray directory after a crash is a visible diagnostic. The
`a41ddb3` schema plus the `S-62` extension (`stopped`):

```
{"op": "collapse" | "host_add" | "host_rebind" | "host_remove",
 "id": "<12 hex>",
 "started": "<iso timestamp>",
 "steps": [{"path": "<HOME-RELATIVE path>",
            "old_sha": "<sha256 hex>" | null,
            "new_sha": "<sha256 hex>" | "-" | null,
            "old_inline": "<base64>"}, ...],     # key present only when captured
 "commit_subject": "<the pinned subject the transaction's one commit carries>",
 "stopped": {"reason": "<text>", "at": "<iso timestamp>"}}   # added 2026-09-11 (S-62):
                                   # present only after a failed recovery attempt, §7.2a.3
```

- **`commit_body`** also appears on the `case-observe` intent of a
  `corrected` observation, from `begin`: the finished body, signed with who
  wrote the words and the observation's id. A roll-forward commits it as it
  is and adds no signature of its own, whoever recovers it
  *(S-271)*. Otherwise it appears only on a `restate` intent once both lessons
  are written and `complete` records their final state, so a roll-forward
  can use the original commit body.
- **One step per PATH the transaction touches**, not per mutation of
  that path: only a path's state at the two endpoints matters for
  recovery. The step list covers EVERY ledger path the span touches —
  record moves, compile-record entries, retirement and resync paths —
  each registered before its first write (M-W gate r1 MAJOR-1).
- **`path` is home-relative**, so an intent is read back against
  whatever `home` recovery is given; a ledger restored from backup or
  moved recovers exactly like one that never moved.
- **`old_sha`** is the path's sha256 before the transaction; `null`
  means "did not exist" (restore = delete). **`old_inline`** is present
  only when the pre-transaction bytes are NOT recoverable from `HEAD`
  (untracked, or locally modified ahead of `HEAD`) AND are at most
  64 KiB (`_INLINE_CAP`); a larger untracked file has no inline copy,
  which is the one shape that makes a restore unresolvable.
- **`new_sha`** starts `null` ("unrecorded"); `complete` fills every
  step in one pass — a real sha256 if the path exists, the sentinel
  `"-"` if it does not (the vanished half of a rename). A `null` at
  recovery time is proof the crash landed before `complete`, i.e.
  mid-mutation; it is never confused with "expected absent".
- **`stopped`** is absent until a recovery attempt fails; recovery
  itself writes it (§7.2a.3) so a read-only reader can tell a recorded
  failed attempt from an intent with no such record. Not persisted
  at `a41ddb3`; the field is `S-62`'s, built with the guard lane.
- **Durability class:** the file has ONE writer (`intents._write_intent`)
  and it is `fsops.atomic_write(…, fsync=True)` — the records class of
  the D6 write policy, so an intent that a crash left on disk is either
  the last complete state written or absent, never torn.

### 7.2a.2 The bracket discipline

The bracket nests inside the lock span (H-7, second clause), in this
order and no other:

1. **`begin` — before the first mutation.** Captures every known path's
   pre-state and writes the file. A mutation that precedes `begin` is
   outside the transaction and unrecoverable by it.
2. **`add_step` — before a later path's first mutation.** For a path not
   knowable at `begin` time (a collapse's compile-record target resolves
   its host slug mid-transaction). Same before-the-mutation discipline;
   a path already present is a no-op, so a retry never duplicates it.
3. **`complete` — once, after the last mutation and before the commit.**
   Records every step's ACTUAL final state. A crash before this call
   restores; a crash after it rolls forward, even if the commit itself
   never ran.
4. **`finish` — after the commit landed.** Unlinks the file.

Four writers bracket today: `hosts.host_add`, `hosts.host_rebind`,
`hosts.host_remove`, and the COLLAPSE leg of `verbs._execute_route`. A
plain (non-collapse) route opens no intent — D7's own exclusion, which
`S-63` keeps (widening it is a decision nobody has made; `FW-157`(a)).

### 7.2a.3 The three outcomes

`intents.recover(home)` reads every `.intents/*.json` under the ledger
lock and resolves each intent to exactly one of:

- **`rolled_forward`** — every step's `new_sha` is present and verifies
  against the path on disk (hash match, or confirmed absent for `"-"`):
  stage every step path that still exists and commit with the recorded
  subject. The commit is `allow_empty`: a crash between the commit
  landing and `finish` leaves every step verified with nothing to
  stage, and that reads as success — `gitops.stage_and_commit` skips
  the commit when staging produced no diff, so a roll-forward NEVER
  creates a second commit (M-W gate r1 held "no duplicate roll-forward
  commit").
- **`restored`** — otherwise, when every step's pre-transaction bytes
  resolve BY CONTENT, tried in order: the current on-disk bytes already
  match `old_sha` (a step never actually mutated); `HEAD`'s blob at that
  path matches `old_sha` (whichever commit `HEAD` now names); the
  inline copy matches. Then every step is written back (a `null`
  `old_sha` deletes the path and prunes directories the deletion left
  empty), every step path is `git reset --` so the index matches the
  worktree (a staged rename's vanished old half included), and the
  intent is removed. Because resolution is by content and not by
  `HEAD`'s position, an unrelated commit landing while an intent sits
  unresolved cannot stale it — which is why a `base_head` field was
  rejected (M-W gate r1 BLOCKER-1 ruling).
- **`stopped`** — any of: the file cannot be read or parsed (an
  `OSError` or any `ValueError`, non-UTF-8 included — a different repair
  from an unresolvable step and reported as "unreadable intent file");
  one step's prior bytes resolve from none of the three sources; the
  roll-forward commit failed; a restore failed partway. For a STOP
  detected BEFORE anything was applied (an unreadable file, an
  unresolvable pre-image) no step path is changed — only the outcome
  metadata below is written; for an operational STOP (a commit or a
  restore write failed) what recovery had already written stays on
  disk and the STOP line says so, naming the path it failed at. Either
  way the file stays in place, the offender is named, and recovery
  PERSISTS the outcome: it rewrites the intent (same single writer,
  same durability class) with a `stopped` field carrying the reason
  and a timestamp (§7.2a.1), so a read-only view (§7.2a.7) can tell a
  recorded failed attempt from an intent with no such record. An
  unreadable file cannot carry the field; unreadability is itself the
  STOP any reader can see. **Marker publication can itself fail**, and
  two cases are distinct. *Caught failure, the caller survives:* the
  rewrite raises (`ENOSPC` creating the replacement file; or the
  directory fsync AFTER `os.replace`, at which point the new marker is
  already visible — atomic replacement guarantees complete bytes, old
  or new, not which). The caller knows both failures and reports both:
  its demonstrated recovery failure, plus "failure outcome could not
  be durably confirmed"; it retains the intent, refuses its requested
  work exactly as for a marked STOP, and assumes NOTHING about which
  bytes are on disk — the file may be unmarked, carry the new marker,
  or carry an earlier retry's. *Process death before the rewrite:* no
  process survives to know the reason, and the file carries whatever
  was last durably written. A later process reports only what it can
  read and the outcome of its OWN retry, which may succeed if the
  fault was transient; it never asserts an earlier, unrecorded
  failure. So an unmarked file means "no durable record of a failed
  attempt", never "never attempted". Within one protected span a
  demonstrated failure is never discarded because its marker cannot
  be written: the wrapper and the clear leg (§7.2a.4) act on the
  attempt they just made, not only on the marker. A later recovery
  run re-attempts a persisted STOP (a transient fault may have
  cleared) and rewrites the field on failure: the field records the
  last attempt, never a decision to stop trying; the attempts are
  idempotent (a restore rewrites the same pre-images) and no
  suppression cache is added. A STOP is permanent by construction once
  `HEAD` has moved past a step's `old_sha` with no inline copy: only
  clearing (§7.2a.4) ends it. Recovery processes every leftover intent
  in order, so one run can roll forward or restore some and STOP on
  another; the completed outcomes are reported beside the STOP, never
  hidden by it.

**What recovery never does — M-W gate r1 MAJOR-2, preserved verbatim:**
*"recovery NAMES the host repair (`self-learn recompile`) on all three surfaces; it does NOT run the host phase (unattended host-repo writes from the miner's/worker's start would be a new mutation surface; the ledger→host two-phase seam predates M-W and has `recompile` as its documented repair)."*
Every surface that reports a `rolled_forward`
outcome prints the repair by name: `recovered <id> (rolled forward: its
commit landed — the host phase did not run; run 'self-learn recompile')`.

### 7.2a.4 Clearing a STOP

Clearing a STOP means: a person or the recovery verb (§7.2a.6) has
inspected the offending path, accepted the intent's step paths AS THEY
ARE ON DISK, and removed `<home>/.intents/<id>.json` under the ledger
lock. The half-written files then re-enter the ordinary contract — the
next `reconcile` commits them as orphans if they validate, or reports
them `blocked`/`invalid`. Only an intent that classifies STOPPED may be
cleared — its file is unreadable, it carries the `stopped` field a
failed recovery attempt persisted (§7.2a.3), or the clear leg's own
recovery attempt, made in this span on an unmarked file, has just
failed on it (a marker that could not be written does not
un-demonstrate the failure) — and the classification that authorises
the deletion is made under the lock, in the same protected span as the
deletion, from the file's bytes and the attempt made at that moment;
a `status` snapshot taken earlier authorises nothing. An unmarked
leftover is attempted first, as every recovery does: one that recovers
is recovered and reported, not cleared; one whose writer is live is
never touched. By hand, the
contract is unchanged from M-W: read the offender named in the STOP
line, decide, delete the file, re-run `reconcile`.

### 7.2a.5 The recover-or-refuse contract (every lock-holding ledger commit path)

At `a41ddb3` recovery runs on four surfaces and on none of the other
ledger lock sites (readiness review §A). The contract below closes
that with ONE seam; its five answers are the user's rulings of
2026-09-11 14:31 (`GO-NO-GO-2026-09-11.md`) and the readiness review's
settled findings (`assess-live-intent-commit-paths.md` §B, §D.2).

**(1) The seam is a ledger-level lock wrapper, NOT `gitops.commit_lock`.**
`verbs._ledger_write(home)` is promoted to a shared, importable
ledger-write wrapper — call it `ledger_write(home)`; the module it lives
in is the builder's choice provided every converted module can import
it without a cycle — and every direct `gitops.commit_lock(<ledger
home>)` site is converted to it, nested takes included (a nested take is
a pass-through, §7.2a.5(2)). The check runs in the wrapper. A builder
MUST NOT place the check inside `gitops.commit_lock` or `_flock_lock`,
for two independent reasons: (a) `commit_lock` is taken on HOST repos
too (`verbs.commit_drift`, `verbs.recompile`'s host commits) and shares
its body with `host_lock`, while intents are ledger-scoped — a guard
there would fire on a host acquire and look for `.intents/` in a user's
repository; (b) it recurses — `intents.recover` itself takes
`commit_lock(home)`, so a guard inside `commit_lock` that calls
`recover` re-enters `commit_lock` and fires again. **Exempt ledger
sites** (each a named entry of H-8's census, each with its reason):
`empty_markers.check` (S-275) holds the ledger lock for
reading during the nightly host edit so the registration, routed lessons
and compile receipt stay stable through the swap. It writes no ledger
data and runs no recovery.
`intents.recover` — it IS the recovery, and its own `commit_lock(home)`
becomes a pass-through when reached through the wrapper;
`intents.clear_stopped` — the §7.2a.6 clear leg, exempt for the same
reason (it is part of recovery, and it must run before the check would
refuse on the very intent it removes); `ledger.init_home`'s fresh/empty
non-repo initialisation takes only (its steps 3 and 5: a directory
self-learn just created, or an existing EMPTY non-repo directory) — no
intent can exist there, and each site is pinned to a literal `with
gitops.commit_lock(…)` form the walker can see (`ledger.py`, the
manual-`__enter__` note). `init_home`'s step-6 take is NOT exempt: that
step tops up an EXISTING home and, when `HEAD` is absent, makes an
empty initial commit with `--only --allow-empty`. Files already staged
stay staged and out of the commit. Since this step changes the home,
that one take converts to the wrapper, keeping its guard widened to the
refusal type so `init` still refuses cleanly instead of leaking a
traceback (the site's own comment names that signature) (re-read
against `ledger.py` 2026-09-11; the readiness review's blanket reason,
"a fresh ledger has no `.intents/`", is true of steps 3 and 5 and false
of step 6). **Not exempt:** `gitops.push_with_retry`'s
rebase leg, when the repo being pushed is the LEDGER, converts: it
checks at its own acquisition and refuses the rebase on a STOP (the
refusal is printed; the push surface's exit stays 0, §7.2a.5(5)). No
prior recovery covers that acquisition — `teach` pushes through
`push_if_remote` with no `reconcile` on the path, `batch` pushes at
sheet end likewise, and even the `push` verb's own `reconcile` ran
under an earlier, released span, so a writer can crash in between.
The leg's bare `with commit_lock(repo)` stays for HOST repos, outside
this contract; how the leg learns which lock to take (a parameter from
the push surface is the obvious form) is the builder's, and H-8's
census classifies the surviving bare site as a host-repo acquisition,
with a test proving the ledger push path takes the wrapper.
`reconcile.reconcile` converts to the wrapper and reads the outcome it yields (§7.2a.5(3)),
which also closes the two-acquisition gap its docstring records
(recovery used to run under its own lock, then the orphan scan under a
second); `verbs._stage_and_commit`'s nested take converts;
`worker.run`'s start-of-run `intents.recover` call is not a lock site
and stays where it is (it sits on an armor-pinned path); the only
change there is what the run does with a `stopped` outcome, §7.2a.5(4).
Host-repo
acquisitions are named in the census and are outside this contract.

**(2) Ordering: outermost acquisition, inside the lock, pre-mutation —
and the transaction's own intent is exempt BY ORDERING.** The check
runs exactly once per lock span: on the OUTERMOST acquisition of the
ledger lock in this process, AFTER the lock is held, BEFORE any
requested mutation IN THAT LOCK SPAN (recovery's writes are the
check's, and an earlier span's commits are that span's, §7.2a.5(4)),
and BEFORE the verb's own `intents.begin`. Because the
verb's intent does not yet exist when the check runs, it is exempt by
construction; a builder MUST NOT thread an intent id through call
chains or keep a lock-holder registry to identify "own" — there is
nothing to identify. Mechanically: the wrapper's body runs on EVERY
nested `with`, pass-through or not, so the wrapper tests whether this
process already holds the ledger lock BEFORE acquiring (today: the
`_held_locks` bookkeeping behind `gitops._flock_lock`, keyed by
`commit_lock_path(home)`) and skips the check when it does. This is not
a nicety: a guard that re-ran on a nested acquire after `begin` would
see the transaction's OWN intent with every `new_sha` still `null`,
classify it restorable, and undo the live transaction's writes
mid-flight — silent corruption produced by the safety guard. A
concurrent process is excluded by `flock`, so any intent visible at
acquisition belongs to a crashed writer or one that finished and failed
to clean up, never to a live peer.

**(3) What "recover" means, per path — FINISH AND TELL.** An intent
that recovery can finish (roll forward or restore) is finished at the
check, whoever the caller is; the wrapper hands the outcome (the three
id lists, with each STOP's offending path and reason) back to its
caller, and the caller's surface reports it BEFORE its own output: an
attended verb prints the same three-line shape `reconcile` prints
today, a batch item's outcome rides the `--json` envelope, the miner
and worker log each recovered id on its own line. Unattended callers
(the miner's landing commit, the worker's commit and harvest locks,
`telemetry.flush` when the miner or worker calls it, and all of these
again under `serve`'s tick, the steward's own run
(`13-hosting-and-separation.md` §5, added
2026-09-13), and the overseer's own run (same section)) recover the LEDGER half of a recoverable
intent exactly as their run-start recovery already does, log it, and
never act on a host step; an attended caller does not act on a host
step either — the attended host repair is `self-learn recompile`, named
in the printed line (§7.2a.3, MAJOR-2). The hand-edit refusal does
not trip after a roll-forward: the compile record's `sha256` is
the predicted post-write region and its `based_on_sha256` the region
observed before the write, so a host file the interrupted verb never
touched reads `stale` under `compiled.verdict_for`, and `stale` is not
in `REFUSING_VERDICTS` — the verb's own host write then proceeds and
repairs the drift as a side effect (readiness review §B(i), verified
against `compiled.py`).

**(4) STOP scope — OPTION 1, refuse everything.** When the check finds
an intent it cannot finish (a `stopped` outcome), EVERY ledger-write
verb refuses at lock acquisition, exit 6, nothing written — one generic
seam, no per-verb path prediction. For the four unattended runs the
refusal point is the RUN START, not the landing lock: the miner's
run-start `reconcile` and the worker's run-start `intents.recover`, the
steward's run-start `intents.recover` (`steward.py`, mirroring the
worker's), and the overseer's run-start `intents.recover` (`overseer.py`,
same shape)
already report a `stopped` outcome, and a run that sees one ends
there — exit 6, or the job record under `serve` — before enumeration
and before any model session is spent. Today both log the STOP and
proceed (readiness review A-1), and the miner's "never fatal" healing
wrapper is what carries it on; that wrapper gets this one exception,
because a run that cannot land has nothing to mine for. The landing
lock's check (the miner's landing commit, the worker's commit and
harvest locks) is the backstop for a STOP that appears mid-run, not
the first line. The cost, stated plainly: **one
stuck intent file freezes `teach`, the 03:30 nightly mine, the worker,
`telemetry.flush`, `config set`/`unset`, every import, every
resolution verb and every batch, until recovery clears it** — and
under `serve` the mine and worker jobs fail every tick, recorded in the
job record, with no other alarm unless §7.2a.7 is built. Each refused
write re-attempts the STOP first; the attempts are idempotent and the
field records only the last one (§7.2a.3). The user
chose this outage over the alternatives with the cost in front of them
(14:31). Rejected: overlap-only refusal checked at commit time
(unsound — by then the verb has `git mv`'d and staged, so the refusal
manufactures the staged-rename shape `reconcile` cannot repair: exit-7
semantics under an exit-6 label); the hybrid `ledger_write(home,
paths=…)` is deferred, not rejected (readiness review §B(iii), Option
2). `reconcile` keeps its whole-batch refusal on STOP unchanged.

**What a STOP promises — three separate facts, never one.** (a) The
requested verb's OWN mutations IN THE REFUSED LOCK SPAN: none. The
check refused before that span's first requested write, and that is
the whole content of exit 6. (b) Recovery actions that completed in the
same check before the STOP (other intents rolled forward or restored —
a commit landed, bytes restored): reported, never hidden behind the
refusal. (c) A recovery attempt that partially mutated (a restore write
or a roll-forward commit failed midway, §7.2a.3), or whose failure
could not be durably recorded: reported as such, naming the path it
failed at, the intent left in place. **Multi-span verbs, stated
explicitly.** A verb with several outer lock spans (`recompile` takes
per-target spans and then its resync batch; `recompile --adopt` naming
several regions takes one span per region) is refused at the span where
the STOP appears. The commits of its earlier spans are the verb's
own work: they stand — a later STOP does not un-write them — and the
refusal carries them beside the recovery outcomes, printed as `no
further requested writes; earlier commits: <subjects>`. The process
code for that case: **6** only when no span of the invocation
committed; when an earlier span committed, **8** (`EXIT_BATCH_PARTIAL`,
whose ratified meaning is "some of the requested work landed and the
rest was refused; read the output" — `batch` in §5 is the model), with
the earlier commits named — never a code that claims the invocation
wrote nothing.

**(5) Exit codes and the refusal message.** A STOP refusal is a
DISTINCT exception type (a `GitOpsError` subclass; the name is the
builder's, the distinction is not) raised before the refused span's
first requested mutation, carrying the recovery outcome — the three id
lists with each STOP's offending path and reason, any completed or
partial recovery action of §7.2a.5(4)(b)/(c), and the verb's own
earlier-span commits, if any — whose message names the intent id, the
offending path and reason, what recovery did, what this verb wrote
before the refused span (nothing, or the earlier commits), and the
clearing verb — e.g., for a first-span refusal: `self-learn:
transaction intent <id> is STOPPED (cannot restore <path>: <reason>);
this verb wrote nothing — every ledger write refuses until it is
cleared. Inspect the path, then run 'self-learn reconcile
--clear-intent <id>' to accept its current on-disk state, or delete
<home>/.intents/<id>.json by hand.` After an earlier span committed
the second clause reads `no further requested writes; earlier commits:
<subjects>` and the exit is 8 (§7.2a.5(4)). For a first-span refusal
the process exit is **6** (`EXIT_GIT_FAILED`, whose "nothing was
written" is fact (a) of §7.2a.5(4) — the requested verb's own writes in
the refused span — and says nothing about recovery's, which the
message reports separately), on every surface,
including the 22 `_cmd_*` handlers and `teach` that reach `main()`'s
generic `GitOpsError` catch: that catch gains one dedicated arm for
this type that prints the message above and NOT the generic hedge
("this surface did not say whether anything was written"), which
would be false here. **`batch`:** the sheet-level check, the per-item
checks and the 8-not-6 rule are §5's; a refusal's carried outcome
rides the item's `--json` envelope. **`push`:** stays **0** on STOP.
`push` runs `reconcile` first; a refused reconcile is informational on
push (M-C's contract, ruled NO CHANGE 2026-09-05 02:45): the refused
batch means nothing corrupt can publish, what IS committed
republishes, and the stderr line names the intent; a STOP met at the
ledger rebase leg (§7.2a.5(1)) is printed the same way and the exit
stays 0. This asymmetry with the verbs is deliberate and recorded
here so a builder does not "fix" it. **`reconcile`:** exit 6 on STOP
as today, converted to the wrapper: it catches the refusal type and
renders the carried outcome as its own refused result (offenders
named), so `push` sees a result, not an exception. Any other surface
with an envelope of its own (a batch item, a `--json` caller) may
catch the type the same way to fill it; what is required is the
carried outcome and the truthful message, not a catch topology.

### 7.2a.6 The recovery verb — callable, machine-readable, and able to clear a STOP (the adjudicator rider)

The user's rider on option 1 (14:31): the attendant agent to be built
after this sprint (S-29 / FW-82) must be able to clear a stuck intent
itself. Consequences, each new surface (`FW-158`): **`self-learn
reconcile` is THE recovery verb** — it already runs recovery first and
is what every refusal names. It gains **`--json`**: one envelope
carrying the three outcome lists (each STOP with its intent id,
offending path and reason), the orphan-scan lists (`committed`,
`blocked`, `invalid`), the `refused` flag, and what was cleared — the
exact field spelling is the build's, the content is not. It gains
**`--clear-intent <id>`**: under the ledger lock, remove
`<home>/.intents/<id>.json` ONLY if that intent classifies STOPPED
under §7.2a.4's rule — unreadable, carrying the persisted `stopped`
field, or failing the clear leg's own recovery attempt made in this
span on an unmarked file — decided in the same protected span as the
deletion from the file's bytes and that attempt (an unmarked intent
that recovers is recovered and reported, not cleared; a live writer's
intent is refused with a named reason; a `status` snapshot is not
authorisation), record the clearing in the
envelope, then proceed with the ordinary scan (§7.2a.4). Regardless of the
marker, if the entry is not a regular file, its inner id differs from the
filename stem or it fails the platform's checks, the command names the
entry and exits 6 without changing anything or running the ordinary scan.
The clear leg belongs to the recovery module —
`intents.clear_stopped(home, id)`, a named entry of §7.2a.5(1)'s exempt
list and of H-8's census: it takes the lock the way `intents.recover`
does and is exempt from the wrapper's check for the same reason — and
it runs BEFORE that check would refuse
on the very intent being cleared; a clear placed after the wrapper's
check can never run, since the STOP it exists to remove refuses it
first. Under the S-29 autonomy policy this verb is listed as a
**candidate auto-action, NOT auto-applied by default**; S-29's hard
floors (hook routes never auto-applied, secret-scan blocks always
escalate) are unchanged, and the policy's supervised-first sequencing
still governs when an agent may run it unattended.

*Amended 2026-09-13:* "hook routes never auto-applied" now has one named
exception, the overseer (`S-29` as amended, `S-66`); the secret-scan floor
is unchanged and, per the amended S-29, is now the *only* unconditional
floor. `reconcile --clear-intent` itself is unaffected by either clause —
it was never a hook route.

### 7.2a.7 Visibility — a STOP must be seen where the operator looks

Two measured gaps at `a41ddb3` make option 1's outage silent, and the
contract requires both closed in the same lane: (a) `status`'s
live-intent line does not distinguish a STOP from a transaction in
flight, and (b) the SessionStart hook (`hooks/self-learn-pending.sh`)
runs `status --fast 2>/dev/null`, discarding the stderr line the
function's own docstring calls the human's one notice. Requirements:
**`status`** (full and `--fast`) classifies every intent READ-ONLY —
no recovery, no ledger mutation — from ONE coherent snapshot: it probes
the ledger commit lock non-blockingly and, on success, lists and reads
every intent file WHILE holding the probe, then releases it; on
contention it reads no file as current state. The probe is a SEPARATE
read-only primitive, not `gitops._flock_lock` — that helper opens the
lock file for writing (truncating the holder's pid), writes its own
pid, and retries; it is the mutating house pattern. The probe opens
the lock file `O_RDONLY|O_CREAT` (an empty lock file created when
absent is the only byte it can cause and is not a ledger write; it
never truncates, so a live holder's pid survives being probed) and
takes `LOCK_EX|LOCK_NB` exactly once; that is the only lock interaction
`status` performs. Classes, in this precedence: *busy* (the probe
found the lock held: a transaction in flight or a recovery running;
the intents on disk are somebody's, `status` says so without calling
any one of them harmless or leftover, and any marker it can see is
labelled a historical failed attempt, not current state); *stopped*
(lock free, and the file read under the probe is unreadable or carries
the persisted `stopped` field, §7.2a.3: an outage — "every ledger
write refuses until …", naming the clearing verb); *pending* (lock
free, no marker: a leftover with no durable record of a failed
attempt, which the next ledger write attempts — `status` does not
promise that attempt will succeed, because matching hashes cannot
promise I/O). A file that vanishes between listing and reading under
the probe is reported as absent — an observed absence, classified as
neither pending nor stopped. A probe that fails for any reason other than
contention (`EACCES`, an unreadable lock directory) is reported as
*unknown — could not probe the ledger lock: <reason>*, never as free;
the pid the lock file carries is a diagnostic, not the classifier.
This is a status classification, not a fourth D7 outcome.
**`status --fast`'s JSON payload** (08 §7.1's pinned, machine-parsed
contract) gains ADDITIVE fields carrying the stopped ids and the
counts, so the fact survives `2>/dev/null` by the route the hook
already reads. **The pending hook** prints a session-start line
whenever a stopped intent is reported, naming the verb that clears it —
it must not discard the warning, by whichever route. **`serve`'s
tick** must surface a refusal: a job refused by the guard logs the
refusal on its own line naming the intent id (REQUIRED), and
**`doctor`** carries a row that reads the ledger's `.intents/` and
reports "N stopped intent(s) — last recovery failure at <at, or
'unknown' for an unreadable file>; ledger writes refuse; run …"
(REQUIRED). Recording the last failed job and its reason in the
heartbeat is RECOMMENDED — `serve.write_heartbeat` carries
`next_job` and the `next` schedule (and, since 2026-09-26, `running` and `running_since` while a
job runs, rewritten every half tick so the heartbeat no longer reads stale
during a run) and no failure field, so that is a new field on its
contract, not a restatement — and the `doctor` row reads it when present. A refusal
that reaches only the job record and the journal does not satisfy this
section.

**The overseer's status/doctor row** *(Added 2026-09-13, O-4/O-5)*: the
same visibility discipline this section states for a STOP applies to the
overseer's own cadence — `status --fast` and `doctor serve` gain
`overseer_last_run`, `overseer_next` (the next due weekly tick), and
`overseer_open_questions`. The open-question count comes only from the
committed `overseer/open-questions.yaml` machine index (one entry per
question — its id, kind and affected case ids, plus an ask's text and why;
no count limit since 2026-09-24), never by parsing the report's
prose or walking the case store. *(Amended S-96:
the count, and `overseer open`, leave out a question the user has answered
since the index was written -- a statement whose `answers.ref` is its id,
recorded at or after the index file's last write -- so an answer takes
effect when `overseer respond` records it, not when the next weekly run
rewrites the index. A later run that asks the same id again writes a newer
index, so the question is open again. The statement store is only read;
the next run still sees the answer.)* *(Amended S-117: nor does the
count include an ask that carries a `default` -- the overseer applied it in
the run that asked, so it waits on nobody (`conversation.waits_on_the_user`);
`overseer open` still shows it, with its default, so the user can overturn
it. Readings are no longer indexed; an index written before still counts
its readings and its asks without a default.)* These are additive JSON fields on an existing read-only surface,
not a new command; a `status`/`doctor` run that omits them is not this
section's fault, but a build that never wires them through is.

### 7.2a.8 Test plan the blind code gate verifies

- The wrapper's name joins `_LOCKS` in `tests/test_lock_invariant.py`
  if the promotion renames it (H-8; `_ledger_write` is already in the
  tuple), or every converted site reads as unlocked; the wrapper is
  used as a literal `with` statement everywhere (the walker recognises
  only that form).
- The census of §7.2a.5(1) is a SEPARATE fail-closed test, in the
  walker's file or beside it — not a bend of the walker; it sees both
  spellings of `commit_lock`, and the bare site in `gitops.py` is its
  positive control.
- Behavioural tests plant an intent in each of the three states
  (`begin` → mutate → `complete` → crash before commit; `begin` →
  mutate → crash before `complete`; an oversize untracked step above
  `_INLINE_CAP`) against each path family — an attended resolution
  verb, a batch item, `teach`, `telemetry flush`, `config set`, the
  miner's landing lock, the worker's commit lock, the three
  `hosts.host_*` writers (which must now check before opening their
  own intent) — plus regressions for `reconcile` (6, HEAD unchanged,
  intent left on disk, `stopped` field written), `push` (0, line
  printed; the ledger rebase leg refuses under a planted STOP and the
  host rebase leg does not check), `--clear-intent` (per §7.2a.4's
  rule, three outcomes exercised: already stopped or unreadable →
  cleared; unmarked and failing the clear leg's own attempt in this
  span → cleared after that demonstrated failure; unmarked and
  recovering → recovered and reported, NOT cleared; and a live
  writer's intent → deletion refused), and `status`
  (stopped / busy / pending read-only). The plant helper
  goes in a NEW, non-pinned module; `support.py` is byte-pinned and
  must not change. Planting replaces re-driving a `SIGKILL` per path;
  the subprocess-kill harness in `test_intents.py` already proves the
  crash shapes.
- Mutation verification, per `CLAUDE.md`: delete the check → red;
  invert the `stopped` branch → red; move the check outside the `with`
  → red. **Mandatory, named here because it is the only proof of
  §7.2a.5(2):** disable the outermost-acquisition check so recovery
  runs on a nested acquire, and confirm `test_intents.py`'s
  `TestCollapseCrashWindows` and `TestCollapseWithOldIdCrashWindow`
  redden — a guard that restores the live transaction's own intent
  mid-flight would otherwise ship green.
- Every "nothing was written" absence assertion has its positive
  control first: the same verb succeeds and commits with no intent
  planted.
- Marker-publication failure (§7.2a.3), three cases, each stating
  its injection boundary and the marker state before the attempt.
  (i) Caught failure BEFORE replacement (the intent writer raising
  `OSError` ahead of `os.replace`), starting unmarked and again
  starting with an earlier retry's marker: the surviving caller's
  report carries both facts (its recovery failure; "could not be
  durably confirmed"), the intent is retained, the requested work
  refused; the file's bytes are whatever they were before (the test
  asserts the pre-attempt bytes for THIS boundary only). (ii) Caught
  failure AFTER replacement (the directory fsync raising): same
  two-fact report and refusal; the file now carries the new marker,
  and the test asserts that, not old bytes. (iii) Process death after
  a failed attempt and before the rewrite (the `SIGKILL` harness):
  the file is readable and unmarked; the NEXT ledger write reports
  only what it reads plus its own retry's outcome — with the fault
  still active it refuses and marks; with the fault cleared it
  finishes the intent and proceeds. The two-fact report is required
  from the surviving caller in (i)/(ii), never from the next process
  in (iii).
- Status interleaving witness (§7.2a.7): a second process holding the
  ledger lock with an unmarked intent on disk → `status` reports
  *busy*, never *pending*; the same with a marked intent → *busy* with
  the marker labelled historical; after the probe the holder's pid is
  intact in the lock file; a probe error other than contention →
  *unknown*.
- The change touches `worker.run`'s path, so the armor-pinned
  end-to-end files (`test_attrib.py`, `test_worker.py`,
  `test_repair.py`, `test_invocation*.py`) run before merge. The
  start-of-run recovery call is unmoved (no dated armor exemption);
  the new "a `stopped` outcome ends the run" branch (§7.2a.5(4)) gets
  its own test in each of the miner and the worker — plant a STOPPED
  intent, run, assert exit 6 (or the job record under `serve`) with
  no model session started — with the positive control first: a
  RECOVERABLE intent is finished and the run proceeds
  (`TestWorkerRunFindsAnIntent` already is that control for the
  worker).

### 7.2a.9 The host-phase record (option B) — what the intent says about the host, and what it never does

`S-63` chooses option B of the robustness review's four
(`assess-robustness-followups.md` ITEM 3): **the intent RECORDS the
host-phase steps; recovery turns the repair line into a precise one; no
unattended caller ever acts on a host step; the attended completion of
a host step is `self-learn recompile`, H-2's existing repair.** Design
facts a builder needs, fixed here; the build itself is deferred
(`FW-157`):

- **Host steps live under their own key, never in `steps`.** The intent
  is single-repo by construction (creation records home-relative
  ledger paths and rejects targets outside the home), and D7's two-outcome
  classification runs over `steps` alone. A separate `host_steps` list
  keeps that classification byte-for-byte: `[{"host": "<host path as
  registered in hosts.yaml>", "target": "<target path relative to the
  host>", "record": "<lrn-id>", "based_on_sha256": "<region hash
  observed before the write>", "sha256": "<region hash the write was to
  produce>"}]` — the same two hashes the compile record already stores
  for this target, over the managed REGION, not the file. No new
  hashing vocabulary is introduced. The pair describes a target that is
  a contained managed region of a file inside the host — the shape the
  compile record hashes; a destination the compile record addresses
  differently (a reference target outside the host, a hook, a new skill
  file) is not representable by it and is `FW-157`(d), a pre-build
  question — until answered, such a step is not recorded and §7.2a.3's
  generic line stands for it. `based_on_sha256` is nullable: a fresh
  host has no prior region.
- **The record covers both host phases** (the successor's `_host_phase`
  and the retirement's `_retirement_host_phase`) under two invariants
  fixed here and not negotiable at build time. (i) **Pending host work
  is durably discoverable at the ledger-commit boundary:** by the time
  the ledger commit lands, the intent already names every host step
  that commit obliges — a step added only when its phase starts would
  leave a crash between the commit and that phase unrecorded, and a
  crash after the successor phase but before a retirement step is
  added would read as wholly complete. (ii) **No other acquisition may
  classify a still-running transaction as leftover:** an intent kept
  alive past the ledger commit must not be visible as a leftover to a
  writer that takes the ledger lock while a host phase is still
  running — `_retirement_host_phase` runs outside the ledger span today
  (`verbs.py:4322`), so merely moving `finish` past it would let a peer
  recover and delete a live transaction's intent, breaking
  §7.2a.5(2)'s own-intent-by-ordering. The intent's lifetime and the
  lock arrangement that satisfies both (the host phases inside the
  ledger span, a liveness marker on the intent, or another form) are
  `FW-157`'s pre-build decision (b); the design is incomplete until
  that decision is folded and gated. A crash inside a recorded host
  phase leaves an intent whose ledger steps all verify (the roll-forward
  leg, no second commit, §7.2a.3) and whose `host_steps` say what was
  pending. Pushes are not steps (idempotent, outside every lock).
- **Recovery reads host steps only to speak — on the roll-forward leg
  only.** A restored intent's host steps describe work that never
  became truth and are not reported. For each host step it reads the
  target's current managed region, read-only, and reports the
  observation actually made, in this precedence: *unavailable* (a
  read or parse failure OTHER than confirmed absence of the file or
  region — an unreadable file, or malformed managed markers, on which
  `compiled.region_bytes` raises; confirmed absence is evaluated under
  the prior/missing rules below) → `host <host>
  target <target> for <record>: could not read the managed region
  (<path>: <read/parse reason>); run 'self-learn recompile'` — a host
  observation that fails NEVER becomes a ledger-recovery failure: the
  ledger outcome was decided before any host step was read, and this
  line is diagnostic only; *matches expected* (`sha256`) → `… region
  matches the expected content; its host commit is not verified from
  here — run 'self-learn recompile' to confirm`; *matches prior*
  (`based_on_sha256`; or the region is absent and `based_on_sha256` is
  `null`) → `… matches the prior state for <record>: the ledger
  committed; the host phase still needs checking — run 'self-learn
  recompile'` (an observation of current bytes, not a claim that the
  phase never ran); *missing* (the file or its managed region is absent
  and a prior region was recorded) → `… is MISSING for <record>: the
  file or its region is gone; run 'self-learn recompile'`; *differs* (a
  successfully read region matching neither hash) → `… DIFFERS from
  both recorded states for <record>; 'self-learn recompile' will
  refuse it as a hand edit (REC5) — inspect it`. A worktree hash never
  proves a commit landed (`_host_phase` writes the bytes and only then
  commits), so no line claims completion. A host phase that
  legitimately produces no host commit (a no-op write; a `plain`-mode
  host) is complete when its step's expected region is observed, which
  is the completion the intent's close uses for those cases. It writes
  nothing to any host, from any caller. The lines replace the generic
  "the host phase did not run; run 'self-learn recompile'" of §7.2a.3
  wherever a host step is recorded.
- **Scope stays collapse-only** (D7's exclusion, §7.2a.2). Whether a
  plain route should open an intent so its host phase is recorded too
  is a decision owed before `FW-157` builds, not made here.
- **Build precondition:** in `FW-157`'s trigger (M-I wave 3), not here.

## 7.3 Step-2 runbook — product-repo extraction (drafted + ratified + **EXECUTED 2026-07-17**, user: "execute")

*Step 1 is live and T-H5 is fully discharged (2026-07-17: first real
mine green; the organic foreign-project card landed from the zmk-config
repo), so the §8-thin veil comes off. This section is the §7.1-grade
runbook. It moves CODE and CORPUS only — the ledger (step 1's product)
and every compiled canon target stay exactly where they are.*

### What moves, what stays (the boundary, stated once)

| Moves to the product repo | Stays in claude-skills |
|---|---|
| `plugins/self-learn/cli/` (uv project, tests) | every compiled canon target: SKILL.md sections, `CLAUDE.md`, references |
| `plugins/self-learn/skills/self-learn/` (SKILL.md + references — doctrine/registry ride the package, T-H3 already pinned) | skill-scope guard scripts (canon in their OWNING plugin: `plugins/chezmoi/hooks/…`) |
| `plugins/self-learn/commands/` (review/teach) | **project/user-scope guard scripts → relocated to `hooks/self-learn/` (D1)** |
| `plugins/self-learn/hooks/self-learn-pending.sh` (a PRODUCT hook, not canon) | `hosts.yaml` semantics: skills_root remains this repo — unchanged |
| `plugins/self-learn/scripts/self-learn` (~/bin shim; `readlink -f` makes it repo-agnostic) | the claude-skills autosync watcher |
| `docs/specs/self-learn/` corpus (+ fixtures, research, reviews) via filter-repo (H-6: history preserved) | `~/.self-learn` (untouched — that was step 1) |
| `systemd/self-learn-miner.{service,timer}` | |

### Decisions requiring ratification before execution

- **D1 — M3-7 amendment (the one real design question).** Guard
  scripts are CANON (compiled from records), and canon lives in
  registered HOSTS — but M3-7 currently lands project/user-scope
  guards under `plugins/self-learn/hooks/`, i.e. inside the PRODUCT's
  plugin dir. That conflation was invisible while product and host
  shared a repo; extraction forces the split. **Recommendation:**
  amend M3-7 so project/user-scope guards land at
  `<skills_root>/hooks/self-learn/` (a canon directory of the host,
  swept by the host's install.sh), and migrate the two live records
  (`lrn-dd9489b2`, `lrn-4f5971c8`): `git mv` the scripts, update each
  record's `routing.hook.script_path` (one pinned ledger commit — the
  only hand-edit of a resolved record this runbook permits), re-run
  install.sh. Script FILENAMES never change, so `~/.claude/hooks/`
  symlink names and the user's settings.json entries survive
  untouched. *Rejected alternative:* leaving a stub
  `plugins/self-learn/hooks/` in claude-skills — two repos owning
  pieces of one plugin is exactly the ambiguity doc 13 exists to kill.
  **RATIFIED 2026-07-17 (user, stating the governing principle):**
  *"stays in claude-skills. the goal would be to treat the learning
  system as a tool unto itself that anyone could install and use for
  their own skills. nothing should get committed to its repo other
  than work that's specific to its development."* This is the
  product-boundary rule for ALL future routing surfaces: compiled
  output of any kind lands in the USER'S hosts, never in the product
  repo — the product repo receives only its own development work.
  M3-7 is amended accordingly (08 §8.1 note).
- **D2 — product repo identity.** **RATIFIED 2026-07-17:**
  `github.com/AlexK-Notable/self-learn`, private, same posture as
  `self-learn-ledger`.
  *(Amended 2026-07-24 — user ruling, publication: the product repo is
  **PUBLIC**, licensed FSL-1.1-MIT (see the root `LICENSE`; 03 S-19).
  This reverses the `private` half of the ratification above and, with
  it, the derived pin P-C1.4 in `drafts/c1-portability-defects-spec.md`
  §1.3 — the `plugin.json` `homepage`/`repository` links that P-C1.4
  accepted as knowingly unreachable are now publicly correct, exactly as
  that pin anticipated. **The "same posture as `self-learn-ledger`"
  clause no longer holds and is severed: the LEDGER remains private.**
  D1 (product-boundary) and D3 (no autosync) are unaffected.)*
- **D3 — product-repo autosync.** **RATIFIED 2026-07-17: NO watcher
  — manual pushes only** (recommendation to mirror was declined).
  Consistent with D1's boundary: the product repo changes only when
  someone is deliberately developing it; ambient sync is a
  skills-repo affordance, not a product-repo one.

### The runbook

0. **Snapshot + preconditions.** Tree clean, suite green, selftest
   6/6, no code work in flight. Snapshot dir
   `~/.local/state/self-learn-extraction-<date>/` records: master sha,
   `ls -l` of `~/.claude/{skills,commands,hooks}` and `~/bin` (the
   symlink surfaces this migration re-points).
1. **D1 first, in claude-skills, as its own commit** (so the
   extraction filter never carries the guards out): `git mv` the two
   guards → `hooks/self-learn/`; extend install.sh's per-plugin hooks
   sweep to also walk `hooks/self-learn/*.sh`; pinned ledger commit
   updating the two `script_path` fields; `./install.sh`;
   `self-learn --selftest` hooks check green. **install.sh restarts
   autosync (lrn-316a5411)** — no window needs to stay closed here,
   but step 2 stops daemons AFTER this, not before.
2. **Stop the claude-skills autosync watcher** for the surgery
   window; leave the miner timer (it touches only the ledger) but do
   not run it mid-swap.
3. **Extract with history:** fresh clone → `git filter-repo` keeping
   `plugins/self-learn/`, `docs/specs/self-learn/`,
   `systemd/self-learn-miner.*` — layout PRESERVED (the shim's
   `../cli` relative path, package-relative doctrine loading, and the
   test suite all keep working with zero path edits; restructuring is
   a later, separate decision).
4. **Product repo bring-up:** own thin install.sh (five surfaces:
   skill symlink, commands dir symlink, `~/bin/self-learn` shim,
   `self-learn-pending.sh` hook symlink, `uv sync` + miner units) —
   same idempotent link-with-backup idiom; README; `gh repo create`
   per D2; push; run install.sh; full suite; selftest.
5. **Removal commit in claude-skills:** `git rm -r
   plugins/self-learn docs/specs/self-learn
   systemd/self-learn-miner.*`; drop the marketplace entry; update
   CLAUDE.md (skills table, autosync notes). `hooks/self-learn/` and
   its sweep REMAIN — they are host canon now (D1).
6. **Re-link + dangling sweep:** re-run claude-skills install.sh;
   then sweep `~/.claude/skills`, `~/.claude/commands`,
   `~/.claude/hooks`, `~/bin` for symlinks pointing into deleted
   paths (the hypr-doctor-drift dead-hook precedent — a dangling hook
   symlink no-ops SILENTLY; this sweep is the step most tempting to
   skip and the one that has already bitten once).
7. **Verify, fresh session:** `~/bin/self-learn status` resolves via
   the product repo; selftest 6/6 (hosts.yaml untouched — drift check
   proves canon compilation still lands in claude-skills);
   `systemctl --user start self-learn-miner.service` green;
   SessionStart pending hook prints; `/self-learn:review` loads; the
   three guards still registered + resolvable; restart both
   autosync watchers (claude-skills + D3's, if ratified).
8. **Bookkeeping:** doc 13 revision note (step 2 executed), README
   revision log, project memory, handoff. Retain the snapshot until
   the first product-repo dev cycle completes.

**Rollback at any point before step 5's push:** delete the product
repo clone. After step 5: the pre-removal master sha is tagged in the
snapshot; `git revert` the removal commit + re-run install.sh restores
every symlink — no ledger or canon state is touched at any step, so
rollback is purely a code-repo affair.

## 7.4 The overseer's hook-activation path (O-2)

*Added 2026-09-13, S-66 — the overseer build.* Today a hook route
generates a guard script and prints two manual steps that a human runs by
hand; the batch executor refuses hook routes outright ("a hook route is
refused inside a batch (S-29) — route it by hand"); `install.sh`
deliberately never touches guard scripts or `settings.json`. `S-29` as
amended gives the overseer the authority to approve *and install* a hook on
the user's behalf. This section makes that authority one verb, not a
relaxation of the batch refusal above.

**The gate.** `overseer.hook_activation` is a committed-config key (the
S-10 opt-in pattern), **default `false`, fail-closed on anything but YAML
`true`.** *(Amended 2026-10-31, S-119: it is a registered setting,
tier C, config only — no env var, no override channel — so `doctor settings`
shows it instead of warning "unknown settings config key" on every read;
`config.hook_activation_enabled` stays its reader and agrees with the
registry on every value.)* It governs only the overseer's own automatic path, never a
human's: with it `false`, the overseer applies an approved hook route only
as far as step 1 below (placed) and then parks it, with a receipt saying
activation is delegated but switched off — the same two-manual-steps state
this file already describes for a human. With it `true`, the overseer's
own call proceeds through all three steps. `misc/audit-2026-09-02/steward-design/seam-reconciliation-2026-09-12.md`'s
standing recommendation — switch this OFF until one hook has been
activated by hand — governs the setting's initial value, not this
section's mechanics.

**The path.** Two callers, one set of steps, resolved against
`<claude_dir>` — `$SELF_LEARN_CLAUDE_DIR` if set, else `~/.claude` — so a
test run never touches the real directory:

- **The human path**: `self-learn hook activate <record-id> [--json]`, a
  CLI verb outside `batch`, writes its own receipt directly.
- **The overseer's path**: a sheet item for the hook route, applied
  through `batch.run(..., actor="overseer", hook_activation=True)` — two
  keyword-only parameters only the overseer's own runner call sets, never
  sheet text. `batch` keeps refusing a hook route on every ordinary sheet,
  unchanged (the default is `actor="human", hook_activation=False`); this
  is the one caller that lifts the refusal, and only for its own call.
- **The steward's path** *(added 2026-09-28, U3b, `03-decisions.md` S-72)*:
  the same as the overseer's — `batch.HOOK_ROUTING_ACTORS` is
  `{overseer, steward}`, read by the dispatch, the already-applied check
  and the preview alike — and the steward's runner passes the SAME gate,
  `overseer.hook_activation`, so the human's one switch governs both.
  Either agent may carry the hook's compile input on its sheet line
  (`hook: {rationale, hook: {tools, path_regex, deny_message}, examples:
  {allow, deny}}`) instead of an analyst proposal: the CLI generates the
  script from it, validates, secret-scans and replays the examples exactly
  as for a one-motion hook (`verbs._prepare_sheet_hook` reuses that chain),
  and `route --dry-run` previews the same chain, so a failed replay is a
  refused line (`bad-line`), alone. The opposite holds for a shelf
  *(added 2026-10-06, `03-decisions.md` S-77)*:
  `batch.REFERENCE_REFUSED_ACTORS` is also `{overseer, steward}`, and a
  route line from either whose destination resolves to `reference` is
  refused by name (`bad-line`) in the dispatch and the preview alike,
  before the reconsider branch; a person's sheet runs as `human` and is
  not affected.

Both paths perform the same three steps; the gate above conditions only
the overseer's path — each step produces its own receipt line:

1. **Placed:** a symlink `<claude_dir>/hooks/<script_name>` → the host's
   guard script, created atomically (write to a temp name, then rename
   into place); refuses if a *different* target already occupies that
   name.
2. **Registered** (on the overseer's path, skipped with a receipt saying
   so when `overseer.hook_activation` is `false`; the human's `hook
   activate` always performs this step): renders the exact bytes the
   guard script and the `settings.json` snippet would be — the same diff
   a human reviewing this route would see today, no shortcut on what gets
   shown — then merges the snippet into the correct event array in
   `settings.json`, under a backup of the prior file (same discipline
   this file's other host-file writers already follow — a hand-edit is
   reversible).
3. **Activation-checked** (same skip condition as step 2 — on the
   overseer's path only): replays the
   hook's own preview examples against the *symlink path* (so a dangling
   or wrong-target link fails here, not silently later), then runs the
   same detection the doctor's hook check performs and requires it to
   report the registration as live. The receipt states explicitly that
   Claude Code's own reload of `settings.json` was **not observed** —
   `FW-154`'s rule that delivery is never inferred from a file existing
   applies here exactly as it does to the delivery-instrumentation work
   that row names.

**Changing the tools** *(S-300)*. With registration enabled,
a correction that changes the matcher or event checks for a conflict
during preview and again before committing the reroute, including a return
from another destination. An event change requires deactivating the old
registration first. A script-only correction also moves a proven earlier
entry if it still needs updating. It leaves a hand edit alone and reports
it. With unreadable settings, the correction can proceed only with evidence
of a registration in this profile. Otherwise activation fails for retry.
A warning that settings were left alone preserves the previous registration
status. With registration off, the correction places the guard without
reading settings.

Activation checks the bytes it will back up. It may move just one unchanged
handler under the same event from the matcher self-learn last wrote for
that script. Sibling handlers stay under their own matcher. Removing the
old entry and adding the new one happen in one settings replacement, with
the usual replay, read-back and undo. The settings file keeps its indentation,
line endings and any UTF-8 byte-order mark. With no indentation to follow,
use two spaces. If a commit fails without advancing HEAD and the settings
change is undone, restore the record and its staged version too. Otherwise
reconciliation could commit a matcher the guard no longer uses.

Use the last `hook-activated` write here (02 §2), with its
`registered_event` and `registered_matcher`. The backup path identifies
the profile. For a newly created file, the command in the original commit
receipt must match this profile. For older writes without these fields,
walk displaced routings back to recover the tools. A `resolution` entry or
a spell at another destination breaks that inference. Keep looking for a
stored event and matcher. Verification, delegation and leaving settings
alone prove no write. Deactivation ends ownership. A missing proof, different
matcher, changed handler, duplicate or wrong event prevents a move. On
Windows the exact handler under the earlier Bash matcher is also recognized
and receives its PowerShell companion.

**The receipt.** One mechanism for either caller: the verb's own ledger
write records a `hook-activated`/`hook-deactivated` history entry on the
record (`02-schema.md` §2 as amended), the same entries this build adds
for either actor. The overseer's own activation additionally lands, as an
ordinary executor receipt, in the Application section of the overseer's
decision case — the successor of that parked item, or *(2026-10-05,
S-76)* a `kind: reconsider` successor correcting a case that is not
parked (one that covers the same records, has not been superseded,
passes its freeze hash, and was recorded by the steward or the overseer)
— the same path that appends any
other verb's receipt there (`02-schema.md` §3a.2 §5); the human path opens
no case, so no Application section exists to write to. `batch`'s flush
epilogue remains the Application section's one writer.

**What a delegated item prints (S-102, 2026-10-31).** The route's own "two manual steps remain" text is for the person who ran it. When the overseer or the steward routes a hook, the activation that follows in the same item either did both steps (it registered the hook) or placed the symlink and, with `overseer.hook_activation` off, says in its own "delegated" receipt that one step is left (the `settings.json` entry; `./install.sh` is no longer owed once the symlink is placed). The item's text therefore never carries the route's two-step block (`batch._dispatch_hook_activation`, `verbs.without_hook_manual_steps`).

**What stays true regardless of actor.** The two manual steps this file's
existing hook-compile path already requires — the exact-bytes preview and a
diff-approved step — are the human's `hook activate` unconditionally, and
the overseer's step 2 (registered) whenever the gate allows it: neither
caller's activation removes them. `install.sh` is untouched — it never
enables a hook, same as it never
enables a systemd unit. `hook deactivate <record-id>` reverses the symlink
and the `settings.json` merge from the recorded backup and is
unattended-callable under the same §7.2a.5 contract as every other
ledger-write verb. When `settings.json` does not parse it refuses and
changes nothing, on every platform: the registration could not be removed,
and it would be left calling a script that is gone.

**What this section does not do.** It does not widen the hook *destination
grammar* itself (advisory PreToolUse, PostToolUse, bounded-command hooks) —
that is `FW-161`'s own scope, sequenced independently of this section (S-73
built the warning hooks; activation handles their event); O-2
only decides *who* may approve and install a hook already compiled under
whatever destination grammar exists at build time.

## 7.5 Project notices (added 2026-10-31, S-106)

**What problem.** Two facts end up outside the ledger with nobody to read them,
both about ONE project: an overseer finding about a project's own code (the
2026-10-25 finding on a shutdown watchdog sat five days until a person opened the
weekly report), and the change S-89 leaves in a tracked file of a plain host when
a retirement takes a lesson's line out of it ("a person commits it", with nothing
telling the person). The weekly report and the pending count are the wrong place:
a session working in that project needs the line, and a session elsewhere does
not. The user agreed on 2026-10-30 ("i reviewed checkpoint 90. i agree with the
decisions.") to the design's question Q3: one-line project notices at session
start, shown only in sessions inside the project they name, each ending when
done, when its condition clears, or after 14 days.

**What a notice is.** One line about one project: `{id, project, text, source,
created_at, run?, condition?, done_at?}` in one JSON file under
`<cache>/home-<digest>/notices/<id>.json` (`notices.py`). It is CACHE, never the
ledger: it carries a machine path, ends by itself, and is a hint, not a record. A
lost cache loses the hint and nothing the ledger holds (the report still has the
finding; the removal's warning still printed). One file per notice, so two writers
never read-modify-write one file. Its id is `ntc-` and eight hex digits of a hash
of the project, the source and a key (an overseer notice: `case:<case id>` when
it names a case, else its words; a code notice: the file), so the same finding
written again by the next weekly run is the same notice: it does not start a new
14 days and does not come back after a person marked it done. A notice marked
done keeps its key done for 30 days: the overseer is shown those notices
(`done` in `projects.yaml`), and a run that writes one for the same case, however
worded, has it dropped and named "already marked done" in "Refused / could not
do" (S-118). A code notice is written only right after a removal changed
the file: while the notice for that file is live a further removal leaves it as it
is (two removals before a commit are one line, not two), and one that was marked
done, or ended (its condition answers clear or changed -- committed, or the file edited
since -- or its days are past and git cannot answer), is replaced by a fresh one. The words name the step for whoever reads the line,
usually the agent working in the project: "a retired lesson's lines were taken out
of <rel>; nothing else changed. Commit it: `git commit -m "remove retired lesson
lines" -- <path from the repo root>` run as `git -C <the checkout the removal was
made in>`, so it commits that checkout's file from any directory, a linked worktree
included; a path too long for the 200 characters falls back to naming the file). The
whole-file commit is offered only when the file held no other change before the
removal; otherwise the words say the file held other uncommitted changes too and to
review the diff and commit what is meant. Self-learn itself never commits
in a plain-mode repo; the next agent working there does (decision 7 of the
2026-10-31b round), and the weekly report lists any left (below).

**Where a session sees it.** A notice shows in a session whose working directory
is the notice's project (a real path) or inside it, a git worktree of the project
included, and nowhere else (containment is by path, so `proj2` is not inside
`proj`). `self-learn status --fast` (the SessionStart hook's one call) carries
`project_notices` (`{id, text, line}`, newest first, at most three) and
`project_notices_more` (a count) ONLY when there is something to show; the hook
`self-learn-pending.sh` prints each `line` and, when there are more, one line
naming `self-learn notice list`. The line's wording lives in
`notices.format_line`, once. A hook cannot fail a session on this: an absent or
malformed field prints nothing. *(Amended 2026-11-01, S-127,
congruence M9: before the notices the hook prints one header, once —
"self-learn notices for this project — yours to carry out in this session (no
sudo needed): do it, then `self-learn notice done <id>`" — because the design
depends on that session's agent carrying a notice out, and an imperative
"Commit it:" line read at session start was otherwise relayed to the user as a
step waiting on them. The self-learn skill has a matching section, "Project
notices at session start". The header is the hook's, not part of `line`.)*

*(Amended 2026-12-24, S-258.)* Only attended sessions see the header, notice
lines, and remaining count. The hook recognizes Claude Code's print-mode
`CLAUDE_CODE_ENTRYPOINT=sdk-cli`. It otherwise reads the nearest Claude Code
or Codex client's arguments from `/proc` using Bash builtins, suppressing
notices for `claude -p`, `claude --print`, and `codex exec`. If process
information is unavailable, the hook shows the notices. Degraded checks, home
and lock problems, STOPPED intents, and unreadable records still print in
either mode.

**How a notice ends.** Whichever comes first: (1) `self-learn notice done <id>`
(a person's or an agent's word; cache only); (2) its condition clears, and a
cleared condition does not come back; (3) for a notice WITHOUT a condition, 14 days
after it was first made. The `uncommitted` condition names the removal, not the
file: the notice stores the hash of the bytes the removal left, and holds only while
the working file still has that hash and `HEAD` does not. `HEAD` holding the file
clears it; the working file being something else (edited since, by anyone) ends it
(`changed`): the notice's claim, "nothing else changed", is no longer true of that
file. A further removal that starts from the recorded bytes moves the hash on. A
notice WITH a condition has no age limit: it is live while git answers that the condition still
holds (an uncommitted removal outlives 14 days, and so must the note about it).
Past 14 days a condition git cannot answer (missing, a timeout, the session
budget spent) hides it; inside the 14 days it still keeps the notice. A notice
file older than 30 days is deleted by the next writer, except a not-done condition
notice whose repo and file still exist and whose condition git has not answered
clear or changed, and a done notice, which is kept until 30 days after it was marked
done (its "already done" memory, below). **The overseer sees what is left:** phase B's `health.yaml` carries an
`uncommitted-host-removals` row, `{project, file, since}` for every not-done `code`
notice whose condition holds (asked in the run, not at session start, so there is
no 2-second budget), `unknown` for those git could not answer, and `state:
unavailable` with a reason when the notices could not be read; the weekly report
names each under Catalogue health, so a removal is not forgotten when no session
opens in that project, and an unanswerable question is never read as nothing waiting.

**Three sources** *(two until S-115 added `health`)*.

1. `source: overseer`. Phase B may write an optional `notices.yaml`,
   `{notices: [{project, text, case?}]}`, beside its other files, and is given
   `projects.yaml` (`{projects: [{name, path, showing?}]}`: every project bucket's recorded
   path and every registered host, as real paths that exist; `showing` holds the words of the
   overseer notices still up in that project, so the overseer does not write a reworded copy,
   which would be a new notice with a fresh 14 days). Each entry is
   validated on its own, as findings are: `project` must be a path in that list (a
   model cannot point a notice at a directory the ledger has never heard of),
   `text` one sentence, one line of printable characters, at most 200, secret-
   scanned (asked for as a double-quoted one-line string; a wrapped block scalar has its line
   breaks joined with single spaces, so a notice is not lost to wrapping), `case` a case id, at most five a run, no duplicates, and a project path the secret scan matches is dropped (the run record is scanned whole). An entry that
   fails is dropped and named by its ordinal in the report's "Refused / could not
   do" (never its words); a file that does not parse, or that the secret scan
   matched, drops whole; none of it refuses a run. The notice rides in the run
   record as `notices` and is written first thing when the record is executed (before any sheet is applied), idempotently, so a
   resumed run writes the same ones. A dry run writes none.
2. `source: code`. When a plain host's retirement or reroute leaves a TRACKED file
   changed (S-89, `verbs._settle_tracked_removals` answers the changed files), the
   host phase writes one notice per file: "a lesson was taken out of this repo's
   `<file>` and the change is uncommitted: review it and commit it." (printed after
   the `self-learn:` prefix, so the words do not repeat it) Its
   condition is that `git status --porcelain` still reports the file changed.
3. `source: health` *(added 2026-10-31, S-115)*. A measured fact about
   self-learn's own health, written by code for the self-learn checkout the
   host process runs (the git work tree of the real path of the running
   module), and only when that checkout is a registered project host: the
   people who can change self-learn's code work there, and the user does not
   need the line elsewhere. Today one: the stranded-lesson census (§5), key
   `steward-stranded-lessons`, "N queued lesson(s) the steward never selects
   (oldest `<id>`, terminal by `<run>`); see `self-learn --selftest`". Its
   condition is the fact itself, judged by its writer, not by the reader: each
   census that finds a lesson rewrites the words of the live notice (keeping its
   first `created_at`), and the first census that finds none deletes the file
   (`notices.set_health`, `notices.clear_health`). A notice marked done stays
   done while the fault lasts; one past its 14 days is made afresh, so a fault
   that outlasts them is shown again; a fault that clears and returns is a new
   notice.

**What reading costs.** `status --fast` stays git-free in every directory outside a
notice's project: a notice for another project costs a path comparison. Only a
`code` notice INSIDE the current project asks git one bounded question (that one
file, `GIT_OPTIONAL_LOCKS=0` so no index lock, 1.5 s, at most six asks, and 2 s for all of a
call's asks together, because the hook allows `status --fast` 4 s and loses every one of its
lines when it times out); an answer that cannot be had (git missing, a timeout, the budget
spent) keeps the notice, and the 14 days bound it.

**What it does not do.** Decide anything, write the ledger, or touch a host file.
`notice list [--all] [--json]` and `notice done` take no commit lock: they only
read and mark the cache. The text of an overseer notice is model output printed
into a session, so it is held to one clean line, secret-scanned, validated again
when read, and printed with the `self-learn:` prefix; it is the overseer's reading
and is not a user instruction.

## 7.6 Approved work runs in a terminal the person opens (added 2026-10-31c, S-123)

A change the person approved in the inbox (an `approve` option click on an
item with a plan, design r2 §3.4.7) is carried out by an interactive Claude
Code session the click opens, in a terminal the person can see and stop:
`self-learn attention run` launches `systemd-run --user --collect` with the
resolved terminal running `claude "<brief line 1> Read <brief> and follow
it."`, the brief (`attention_answers.RUN_BRIEF`) telling the session to
claim it, read the plan, run every check before changing anything, never run
sudo, and report `attention done`. Approved work is **never** handed to a
session through session start (the withdrawn `approved_work` status field
and its hook line): headless `claude -p` jobs and orchestrated workers start
sessions too, and an unattended one could change the user's system with
nobody watching. Project notices (§7.5) are the only lines session start
prints from the inbox's side, and none of them carries approved work. An
approval an agent relayed from its own session launches nothing; that
session, the one the person typed the yes in and is watching, may carry it
out by the same brief, or the person clicks Run it now.

*Follow-ups 2:* the person can stop it from the inbox too. "Stop it"
(`self-learn attention stop`) acts only on a session that claimed the work
in the terminal unit the page launched for this approval
(`self-learn-run-<12 hex>`, the item's own id). That is checked, not
guessed: `attention claim` records the unit the claiming process runs in,
read from its own cgroup, and only a claim naming that unit can be stopped
(gate r1 F1); any other session's claim is left alone. It stops
that transient user unit (`systemctl --user stop`, bounded to 10 s, checked
with `is-active` before and after), marks the launch stopped and drops the
claim in the cache. It is the person's click (refused from an agent's
shell), and it touches no other unit.

## 7.7 The tray unit (added 2026-10-31, S-126)

`systemd/self-learn-tray.service` runs `plugins/self-learn/scripts/self-learn-tray`
(linked to `~/.local/bin/self-learn-tray`): the tray icon of `09-surface-spec.md`
§2.6. Its shape:

- `Type=simple`, `Restart=always`, `RestartSec=5`, `WantedBy=default.target`.
  The tray uses only the session bus, so it starts at login without
  `graphical-session.target` (which Hyprland does not start) and without a line in
  the compositor's autostart. It registers with the StatusNotifierWatcher whenever
  one appears, so the order in which it and the bar start does not matter.
- `Restart=always` with no start-limit keys, unlike the host and UI units (B-9):
  five seconds apart, restarts never reach systemd's default limit. An icon that
  gave up would leave the user with no sign that anything is wrong, which answer 8
  (the idle icon is always shown) exists to prevent. The tray exits 1 when it loses
  the session bus.
- The same `SELF_LEARN_HOME` pin (B-1, §7.1) and `PATH` floor as the other units.
  The tray reads `$SELF_LEARN_HOME` itself only to choose what to watch
  (the ledger root, not recursively, plus `overseer/` and `attention/`), with
  `~/.self-learn` when it is unset; the cache
  directory comes from `self-learn attention --json`'s own `cache_dir`, never from
  a second copy of §6's resolution rule.
- It reads nothing else of the ledger and runs no git. Its only reads are
  `timeout 10 self-learn attention --json` (every 120 s, and at once when a watched
  directory changes) and its writes go through `self-learn attention seen
  --all-decided`. `attention` is not a miner watchdog tick (the any-verb watchdog,
  `12-transcript-miner.md` §3; the exclusion is lane `attention-core`'s), so polling
  never starts a mining run.
- `install.sh` links the unit and the script and enables nothing, as for every
  other unit; it prints the enable line. On a host where the standing grant is in
  force, the orchestrator enables it after landing.
- The interpreter is the system `python3 -I` (the uv venv carries no `gi`), with
  Gio only: no Gtk, no display, no Qt.

## 8. Invariants

- **H-1** · One ledger home per machine, explicit (`~/.self-learn` or
  SELF_LEARN_HOME), never inferred from cwd.
- **H-2** · The ledger is truth; canon is compiled output; recompile is
  always safe and repairs any two-phase interruption. *Amended
  2026-09-11 (Sprint 3 spec lane B, `S-63`, §7.2a.9):* a route's intent
  RECORDS the host-phase steps it was about to apply, so that recovery
  after a crash between the two phases NAMES the interruption precisely
  — which host, which target, which record, and whether the region
  matches the prior state, matches the expected state, is missing,
  differs, or could not be read — and names `self-learn recompile` as the
  repair. The record adds no second repair and no second writer:
  `recompile` remains the only thing that repairs a two-phase
  interruption, no unattended caller ever applies a host step from an
  intent, and an attended caller completes a host step only by running
  `recompile`. M-W gate r1 MAJOR-2 stands verbatim (§7.2a.3).
- **H-3** · Compile targets come from hosts.yaml only — capture is
  open, canon is registered. No autonomous process ever writes to an
  unregistered repo. A registered host need not be a git repository:
  `U-hostmode` makes version control a per-host mode (`git` default,
  `plain` opt-in). H-3 itself is unchanged — compile targets still come
  from hosts.yaml only, and a plain host is gated by a
  `.self-learn-host` marker the registering verb writes, never by being
  writable. *2026-09-11 (Q-A1, forward work — FW-152):* registration may
  follow from an authorized placement, including an authorized
  automated reviewer's, subject to the `hosts.yaml` never-register
  blocklist. H-3 itself is unchanged — nothing is ever written to a
  repo that is not registered at the moment of the write, and no target
  is ever guessed.
- **H-4** · Cache state is namespaced by ledger home.
- **H-5** · No watcher on the ledger repo — producers commit their own
  writes with pinned subjects. Corollary: a write its producer could not
  commit is committed by nobody, so `self-learn reconcile` is the
  backstop (§5), and no mutation may precede its `commit_lock`.
  `self-learn serve` (U-engine Phase 2) does not change this: it starts
  producers on a schedule; it does not itself mutate the ledger. (Owed
  by spec §12.3 since r5; landed 2026-08-27 — gate r1 D-1 first flagged
  it missing, gate r2 D-1 found it STILL missing after a first attempt
  whose inline parenthetical apparently broke a plain-text match; this
  is the clean, unwrapped form.)
- **H-6** · Migration preserves resolution-commit history (the
  analyst's negative exemplars are part of the system's memory).
- **H-7** · In a plain host inside a git repository, self-learn never
  writes a file git would track or publish. The check runs in the CLI, on
  the real path, for every actor, on the files the write changes (S-80).

### Per-skill registration (S-157)

`skill register <name-or-path> --note` opts a user-maintained skill into full editing,
without claiming authorship. Resolve names in the registered skills root before the
Claude runtime directory; resolve paths through symlinks. Require a readable SKILL.md
with matching frontmatter name. Refuse `.aws-skill-metadata`, the agents shared store
or `.skill-lock.json`, Claude plugins or synced skills, any `node_modules`, Codex
system skills, `LOCAL ADDITIONS BELOW`, `metadata.upstream`, and another git repository
(including the public product repository). Also refuse vetoed or already-owned names,
linked descendants and noncanonical in-root layout. Home locations follow the Claude
runtime setting, `SELF_LEARN_AGENTS_DIR` (default `~/.agents`), and `CODEX_HOME`.

Canonical in-root skills register in place. A loose directory with no repository or
installer marks is copied to a unique cache backup, moved to
`plugins/<name>/skills/<name>`, given the writer's plugin manifest and marketplace
entry, committed in the git skills root, and linked from its original location only.
An in-place registration ensures the Claude runtime link exists; repeating registration
repairs it. External adoption never introduces a new Claude runtime link. Adoption refuses plain mode, occupied destinations and dirty marketplace
files. A failed host commit independently restores the original directory, removes the
new plugin files, restores marketplace bytes, then attempts index cleanup last.
A combined refusal names the retained backup and any failed recovery steps. After a
successful commit, linking is retried or the exact link to repair is reported. Registration is committed only after adoption succeeds. Withdrawal
revokes editing permission without undoing adoption or deleting files.


### Anthropic skill authoring reference (S-159)

The CLI ships `self_learn/skill_reference/PACK.md` and `sources.yaml` as package
resources, version `anthropic-2026-11-15`. Each numbered rule has a short quotation,
source URL and read date. This is the evidence for drafting, full rewrites and
reference reorganisation in owned and registered skills, including agent build and
change requests. The phase-B stage always contains `skill-reference/`, even when
writing is off; its prompt and method require PACK.md, EXAMPLES.md and STATUS.md.
The writer checks the same requirements for supplied drafts. The legacy route seed
checks its deterministic text before deployment and owned seeds use the same stamp.

New refusals add `name-hyphens` (trailing/doubled hyphen), `name-synced`, and
`compatibility-limit` (string, at most 500 characters). Existing required fields,
64-character name, 1,024-character description, character set, reserved words,
XML tags, directory match and direct one-level references remain checked.
`license` and `compatibility` are accepted descriptive fields. Names retained on
updates and carried registered fields are never changed to satisfy the pack; the
conflict is a note. Existing registered license/compatibility also stay immutable.

Description trigger/person/angle-bracket heuristics, a labelled characters/4 token
estimate and reference contents-list heuristics produce notes, not refusals. The
existing line/word soft limits remain advisory. *(Amended 2026-12-07, health check
A5.)* The overseer is told the description's soft limit before it writes (the phase B
template text and `closed-sets.yaml`'s `skill_template.description_soft_max_words`,
both read from `report.DESCRIPTION_SOFT_MAX_WORDS`, 80), and each deployed owned or
registered skill's staged `row.yaml` carries `over_soft_limits` (the
`description-long-words` and `body-long-lines` notes of its deployed `SKILL.md`,
`skill_scaffold.soft_limit_notes`) every run until a write brings it under. Before, it
wrote descriptions of 85 and 126 words on 12-06 that its own report then named over the
limit, with nothing bringing the note back to it. A write over the limit still lands:
the limit stays soft. Free-form metadata is valid for the
Claude Code target but is noted as nonportable when values are not strings. The
runner's nested provenance map is an intentional format choice. No upload occurs:
API request/upload limits and the portable six-key allow-list do not reject valid
Claude Code settings. Local template restrictions on executable/support files,
permissions, managed blocks and safe paths remain separate from Anthropic rules.
Static checks cannot establish semantic quality or correct skill invocation.

Native examples are runtime-only. `SELF_LEARN_SKILL_REFERENCE_PLUGIN_ROOT` replaces
the default skill-creator plugin-cache root;
`SELF_LEARN_SKILL_REFERENCE_SYNCED_ROOT` replaces the synced-skills root, both below
`SELF_LEARN_CLAUDE_DIR` by default. The latest creator copy by mtime is selected;
synced entries must be attributed to `anthropic` or `anthropic-example` by their
manifest. Absent copies are omitted. Stage Markdown and license text through the
existing secret scanner before invocation, never scripts for execution. The staged
source manifest displays hash prefixes to avoid entropy false positives; the installed
manifest retains full hashes for HTTP comparison. No example is vendored and
no redistribution grant is inferred for restricted or unlicensed installed skills.

`skill reference show [--path]` exposes the pack; `check NAME-OR-PATH` is read-only
and prints rule ids and sources for refusals and notes. Name resolution uses the
registered skills root and Claude runtime directory, reporting ambiguity.
`skill write` prints the checked version and `skill list` displays each last-write
version. `status` reports version/date/age/sources offline; `status --fetch` uses
plain HTTP with bounded requests, records results in the per-home cache, and exits
0 only when all sources match, 1 when changed or unreachable. The weekly run reads
this cache only. A refresh re-gathers the source text and licensing facts, updates
PACK.md, hashes, version/date and tests, and lands a normal code/spec change.

*(Amended 2026-12-07, health check A6.)* Nothing runs `status --fetch` on a
schedule, by design: the weekly run stays offline, the check is run by hand, and a
refresh is a code change for the people who maintain self-learn, never a step for the
user. So the weekly stage (`STATUS.md`) and the report's Catalogue health carry the
pack's version, read date and age, and a recorded fetch's results (a changed or
unreachable source is news), but no longer the line `reference sources: no fetch
recorded for this pack; network not checked`, which every weekly report repeated
while asking nothing of anyone (`skill_reference.weekly_status_lines`). `skill
reference status` still prints it.

#### S-159 review corrections (2026-11-15)

Seed routes check names against the reference rules before committing the ledger.
Seed descriptions replace angle brackets with square brackets and cap the text
at 1,024 characters. Seed failures during host application become a reported
target failure; recompile continues with other targets.

Optional examples are read defensively: malformed manifests, unreadable content
and copies removed during discovery are omitted with a Refused / could not do
note. Reference staging failure never refuses the weekly run. Reference facts
live under the declared Catalogue health report heading; draft guidance is reported only
for a retained draft or an applied write, including resumed writes.

The read-only reference check uses the same editable view as the writer:
runner/compiler blocks are removed in memory, the default LEARNINGS.md shelf
and other files the writer leaves alone are notes, and retained assets are not
opened. Owned names and registered carried settings get the writer's exemptions.
Malformed hosts configuration produces a diagnostic and usage exit, not a traceback.

Fetch has a 20-second source wait and a 60-second overall wall-clock deadline.
DNS or a trickling socket cannot extend the caller's wait: a daemon HTTP worker
has no cache-writing authority and starts no subsequent requests. At a deadline
the caller reports unreachable and records the observation; an uncancellable
platform DNS/socket operation can finish in that daemon later or end at process
exit. Weekly runs remain offline. See 02 §S-159 rollback note before reverting
code after a write has recorded reference_pack.

#### S-159 re-review corrections (2026-11-15, R1–R3)

Full new-skill name validation is a precommit gate only when a non-removal
operation would create a missing skill folder. Existing new-skill targets retain
the previous slug/path validation and collision gates; reserved words and other
new-authoring name rules do not prevent routing, recompile or removal of lessons.

Reference check prints draft or installed mode. Automatic selection uses the
resolved deployed path of a live owned or registered skill; every other path is
a draft. Mutually exclusive --draft and --installed flags override that choice,
so an unregistered installation can be checked as installed explicitly. Draft
mode reads every supplied file and applies the writer's template, compiler-owned
content and secret-scan refusals. It uses the declared skill name as the eventual
write target, allowing an arbitrary staging folder name. A registered rewrite
uses carried settings read from deployment, never from the draft's own claims.
Installed mode keeps the editable-view behavior and retained-file notes.

A manifest-level shape/read failure omits that manifest. A bad individual row,
including a missing downloaded folder, adds exactly one row note and omits only
that example; valid rows before and after it still stage, in list or map form.

#### S-159 suite corrections (2026-11-15)

Pack age uses primitives.chrono.age_days with the read date interpreted at UTC
midnight (the precision the pack records), a full UTC current timestamp, and
zero for dates in the future. Injected test dates likewise mean UTC midnight.
Pack status and applied/retained guidance belong under Catalogue health in both
model-finalized and runner-only reports. Repeated publication adds no duplicate
facts. The report retains its declared heading order and its existing repair
rules; no additional Skill reference heading is published.

### Reviewed local skill helpers (S-160)

Use scripts for repeated local parsing, counting, comparison, checks, formatting,
conversion or reports. Keep manual instructions complete. Phase B may emit
`skills/<skill>/scripts/<name>` and `scripts/<name>.usage.md` (one paragraph).
The runner removes these from the prose deployment, holds them after the owned or
registered skill is successfully deployed, then requests bounded Fable reviews.
Drafts-only mode retains them with the ordinary skill draft and never reviews them.
`script-reviews.yaml` supplies previous screens/reasons/required changes to phase B.
Rejected/invalid/unreviewed drafts remain visible and count-cap refusals appear in
the factual run report.

*(Amended 2026-12-07, health check A2.)* The weekly run sends each drafted,
never-reviewed version for review (`skill_scripts.review_pending`), but no longer
sends one the safety screen refused when it was drafted and still refuses: a review
of it can only be refused again. Such a draft is said ONCE, by the first run whose
window (from the last counted run, kept in the run record as `skills.window_since`)
holds its drafting, under "Refused / could not do", as `script <skill>/<name>: not
sent for review: the safety screen refused this draft (<rules>); it stays a draft,
and a changed version is screened afresh`; later runs say nothing while it is
unchanged. Before, the same refused draft was re-reviewed every week and reported
under "Decided in the user's stead" as `review held; ValueError: screen refused: …`
(11-22, 11-29, 12-06). A draft whose text now passes the screen (its rules changed)
is sent; an older version superseded by a newer draft of the same script is skipped
silently; every other lifecycle refusal reads `script <skill>/<name>: not reviewed
this run: <the refusal's own sentence>`, never an exception's class name.

Agents and people can use `skill script draft <skill> --file <path> --name <name>
--usage <paragraph> --note <why>`, `list`, `show <id>`, `review <id> --note <why>`
and `deactivate <id> --note <why>`. `activate <id>` retries an already corroborated
approval without a model call. These lifecycle commands need no grant; raising
either review-count cap is tier C. There is no approve command. Review attempts
are durable and once-only, including failed/unproven sessions. A changed version
is submitted anew. List/show include state, version, screen and approval evidence.

*(Superseded 2026-12-24 by S-261 below: this paragraph and the next, and what fix
rounds 1 and 2 say about the screen, describe a screen that no longer exists.)*
Mechanical screen rules are conservative, not a sandbox. Python is parsed with
AST: allowed standard-library imports only; no alias/wildcard imports, dynamic
execution/introspection, destructive/process attributes, asynchronous operations,
while loops or infinite itertools; open allows read or exclusive create only,
with output statically derived from a caller argument. Credential names and encoded
payloads refuse. Bash requires noclobber as its first effective line and checks
all pipeline commands against the local read/report allow-list. It refuses command
substitution, functions, loops, eval/exec/source, background work, append/clobber
redirects, non-argument redirects, unsafe git subcommands/options, sed effects,
find execution/deletion/output and command-specific output flags. *(Amended
2026-12-24, S-259: what the screen reads and refuses is now stated under "S-259"
below, which wins over this paragraph and the two fix rounds where they differ:
Python scripts are refused, so what these say about Python no longer applies.)* Embedded awk
programs are conservatively refused because this token scanner cannot prove their
effects. Unsupported constructs cannot be rewritten as Python (S-259). Fable must
inspect indirect effects and caller-input validation; passing this filter is never
approval. The policy forbids all networking, existing-data replacement/removal,
credential reads, updates/installers and persistent/unbounded work, regardless of
which language/API expresses them. See 02 §S-160 for stamps and recovery.

*(Superseded 2026-12-24 by S-259 below.)* Git read commands require `--no-pager --no-optional-locks -c core.fsmonitor=false
-c log.showSignature=false`. Diff/show/log additionally require `--no-ext-diff
--no-textconv`, and blame requires `--no-textconv`. Filters, signature requests and
external/output options refuse. This prevents ordinary read helpers from refreshing
an index or invoking configured helpers. Date-setting and sort compression programs
also refuse. Sed accepts only simple slash-delimited substitutions and print,
pattern-space-delete or quit expressions; file scripts and unknown flags refuse.
The supported subset is intentionally narrower than each command's full language.

#### S-160 fix round 1 (2026-11-15, F1–F13)

The screen is a positive allow-list of modules, imported members, module
attributes, value methods, call targets, shell commands, exact option spellings
and operand counts. Import spelling never bypasses member checks; module aliases,
reflective calls, two-argument iter, environment reads and FileType refuse. File
openers must be called directly so mode/path checks cannot be skipped by passing
them through map or partial. Format fields are literal, simple argument names or
positions, with no attribute/index lookup or nested fields; format methods cannot
be passed indirectly. Known credential paths include netrc and process-environment
files. Shell
quote removal precedes credential checks; unknown expansions, abbreviated options,
unsafe short-option bundles and unscreened jq programs refuse. Printf requires a
literal read/report format, excluding its variable-assignment conversion. The supported
read/report operations retain positive examples, including both reviewer controls.

Usage paragraphs may wrap across lines; the runner joins them. Invalid names,
unreadable companions, marker/secret failures and errors while holding a draft
produce Refused / could not do notes for the helper only. The skill write and later
cases still apply, including on resume. A change request is satisfied by any applied
write to that same skill in the run, independent of the model's named case. Build
requests retain their named-case and routed-lesson checks.

Drafting a replacement leaves the current helper running. Approval retries on
integrity checks and through `skill script activate`. Doctor stays read-only;
enforcement also runs daily in the existing serve maintenance job. A transcript
stamp corroborates each approval, with the exact version in the verdict. The
stamp is local evidence, not a defense against a machine owner forging both files.


#### S-160 fix round 2 (2026-11-15, R1–R4)

Activation and retries rerun the current mechanical screen. Corroboration checks
the ledger review commit's exact bytes and version/session trailers for every
approval (02 §S-160, amended R5–R6). Claude Code's own transcript, when recorded
and still readable, is additional evidence; absence produces a one-time notice
and never invalidates the commit. Present contradictory evidence refuses. Generated observation
files alone cannot approve anything. Local machine control can still forge the
native record or git history; this is corroboration, not cryptographic attestation.

Python filesystem calls and Path reads/listing use one input-path policy: caller
arguments, stdin, or a relative literal without parent traversal. Home expansion,
absolute literals and `..` components refuse. Credential checks also inspect
constant-folded concatenations, f-strings and joins; credential names include
rclone, Docker, npm, PostgreSQL, netrc, git, Kubernetes, GnuPG, AWS, password-store,
age, GitHub, Claude and id_* keys. Exclusive outputs still require caller paths.
Bash input operands cannot combine variables with other variables or literal
suffixes; unquoted path globs, parent traversal, recursive grep and device paths
other than /dev/null refuse. Redirects retain a single caller output directory
plus one simple filename, under noclobber, for the report-writing control (S-259: no
longer; a script prints its result).
Oversized constant ranges and iteration that grows the iterated collection refuse.

Index recovery restores the last good committed rows and rechecks approvals;
unverifiable reviews are superseded with their history preserved. An inactive
name does not confer ownership of new bytes a person writes there. Only known
managed bytes restored at that name are quarantined; foreign replacements are
left in place and noticed once, outside the managed scripts block.

#### S-259 (2026-12-24): superseded the same day by S-261

S-259 refused Python and read Bash against a list of what it allowed, as a first
filter until scripts could be contained. That text is in git history at `a2f1c648`.

#### S-261 (2026-12-24): helper scripts run in a container

Three reviews in a row found ways past a screen that reads the script. The owner's
rule ("nothing that can delete data from my computer or my backups, and nothing that
starts long running processes", no network) is therefore enforced where it can be: when
the script runs. The bar is common sense, not a prison: helpers are written by the
owner's own agents, and in his words (2026-12-24), "It's okay if you can't create a
completely airtight sandbox for the checker agent. Common sense guards should be enough."
`self-learn skill script run [--read PATH]... [--timeout SECONDS]
SKILL/NAME [-- ARGS]` is the only way to run one. It first decides which bytes may run
(02 §S-160), then `script_box` runs them.

**The container** is bubblewrap, looked up in `/usr/bin` and `/bin` only, never on the
caller's PATH. There is no weaker mode: when it is missing, older than 0.8.0 or cannot
start, the script does not run and the message says why.

- *Network.* A network namespace of its own, so there is none.
- *Reading.* The programs in `/usr` and the paths named with `--read`, all read-only.
  Everything else does not exist inside. `--read` judges the path as typed and the real
  path behind it. It refuses what the premise probes' credential check refuses, the
  ledger, and any folder that contains the ledger or the whole home folder. A path under
  `/sys` makes `/sys` readable, because its entries are links to each other. An argument
  that names an existing path the script cannot see is said on stderr.
- *Writing.* `$OUT`, an empty folder made for the run at
  `<cache>/script-output/<skill>-<name>-<time>-<nonce>/`, mounted at that same path, and
  64 MB of private `/tmp` and `/dev/shm`. Afterwards only ordinary files (0600) and
  folders are kept; links, pipes and sockets a script left are removed. An empty folder
  is removed; otherwise its path is printed on stderr, and the daily maintenance job
  removes it after 14 days.
- *Time and size.* 60 seconds, or up to 600 when asked. 64 processes, and per process
  4 GB of memory and 32 MB per file. Twice a second the runner checks the output folder:
  more than 256 MB or 10,000 entries stops the script, and its output is removed. Printed
  output stops at 64 MB. What a stopped script had printed until then is passed on.
- *Nothing left.* Every process is in one process namespace. bubblewrap ends it when it
  exits, when it is killed, and when the runner is killed; the runner also kills the
  namespace's first process itself and returns only when that is gone.
- *Environment.* bubblewrap itself starts with a clean one: a script can read it in
  `/proc/1/environ`.

Bash runs as `bash --noprofile --norc`, Python as the system `python3 -I -B -u`.
Standard input is empty (`--stdin` went with the Windows runner). With `--read` the script starts
in the caller's folder, so relative paths mean the same to both; that folder is an empty
stand-in unless it was named. Without `--read` it starts in `/tmp`. `skill script run`
never starts an overdue mining run, as other commands do. Exit status: the script's own, 124
when it was stopped at a limit, 125 when it was not run.

**What it does not stop.** A script can talk to a program that listens on a socket file
or a named pipe inside a folder the caller named. `--read` accepts a folder that holds
private files deeper down, such as `~/.config`: the calling agent can read those itself,
and the script has no network. Memory is limited per process, not for
the run as a whole. The limits on the output folder are checked, not enforced by the
kernel, so a script can pass them by what it writes in half a second. An agent with a
shell can copy a script's text out of the ledger and run it by itself, as it could type
any command; the aim is that the documented way is the only convenient one, and
contained.

**Other systems.** Windows and macOS have no way to contain a script that needs no
administrator setup, so `run`, `review` and `activate` refuse there with that reason,
and the overseer is told not to draft helpers on Windows. Nothing is undone: a ledger
shared with a Linux machine keeps its active scripts, listed there as "inactive on this
machine". `self-learn --selftest` (`scripts`) runs one harmless script in the container
and says whether helpers can run here, and why not. `self-learn doctor` (`helper-scripts`)
starts and writes nothing, so it only names what is plainly missing. A machine that
cannot run helpers is a warning only when a helper is in use.

**The screen** (`script_screen.py`) is now a quick check that saves a wasted review: a
Bash or Python first line, at most 64,000 bytes, valid text without control characters
or Windows line endings, Python that parses; a clear refusal for what plainly cannot work
in the container (network programs and modules, `sudo`, `systemctl` and the like);
well-known credential names and encoded payloads. In Bash it looks at commands only: quoted
text, here-documents, comments, `case` labels, variable names and patterns are passed over,
so that an ordinary log or summary helper is not refused, and a command inside a quoted
`"$( )"` is missed. It is no barrier, and passing it says nothing about safety.

**The review** by a Fable model stays, as the owner asked. Its question is whether the
script is correct, whether the usage text tells the truth and holds one complete example
command with its `--read`, and whether it asks to read more than it needs.
