# self-learn — plugin README

Git-backed lesson ledger: capture durable session lessons silently; the
steward decides the queue nightly and the overseer weekly, routing lessons
into canon with attributed CLI verbs; a person steps in by choice, and the
few things that really need them wait in the inbox the tray icon opens.
The loaded surface is `skills/self-learn/SKILL.md` (kept tight — E-6);
this README holds install detail, the capture-line setup, environment, and
troubleshooting. Design corpus: `docs/specs/self-learn/`.

## Install

The short route is the root README's `/plugin marketplace add
AlexK-Notable/self-learn` path — it gets you the skill and commands. What
follows here is the full/development install.

From the repo root:

```bash
./install.sh
```

Idempotent; what it deploys for this plugin (live symlinks — edits in the
repo are live next session; this is the development deploy, not `/plugin
install`):

| Runtime path | → repo source | Purpose |
|---|---|---|
| `~/.claude/skills/self-learn` | `plugins/self-learn/skills/self-learn/` | native skill activation |
| `~/.claude/commands/self-learn` | `plugins/self-learn/commands/` | `/self-learn:teach`, `/self-learn:review`, `/self-learn:overseer` |
| `~/.local/bin/self-learn` | `plugins/self-learn/scripts/self-learn` | the CLI (uv wrapper over `cli/`) |

`install.sh` also runs `uv sync` for `plugins/self-learn/cli/`. `--dry-run`
prints every step (the first `mkdir -p` included) without touching the
filesystem; `--legacy-miner` additionally links the legacy
`self-learn-miner.{service,timer}` units (opt-in — see "Transcript miner"
below); `--help` prints usage. Every external command `install.sh` runs is
`timeout`-bounded, and it refuses to start if `timeout` itself is missing.
A pre-existing real file or directory at a link target is backed up
(collision-checked, never silently skipped) before the symlink is placed,
and a failed link restores that backup rather than leaving things
half-applied. Verify the install with:

```bash
self-learn --selftest
```

### Windows

On Windows 11 there is no `install.sh`: the installer is
`self-learn-install`, run from the checkout's root in PowerShell after
`uv sync --locked --project plugins\self-learn\cli --extra desktop`. It makes
the skill and command links as directory junctions and writes the two
observer hooks into `settings.json` in exec form (`self-learn-hook.exe
session-start` and `read-observed`), so the hand registration described
below is Linux's. See [`docs/windows.md`](../../docs/windows.md) for the
whole install, its options, and how each feature differs from Linux.

## The capture line (S-15) — a documented install step

The capture loop starts with Claude capturing a lesson quietly, with no
offer and no confirmation (the user, 2026-10-31: "capturing a lesson should
happen quietly in the background"). That behavior comes from one paragraph
in `~/.claude/CLAUDE.md` — a **plain
host**: edit the file directly, there is no separate managed source to
run through first, and self-learn itself never commits it.

```bash
$EDITOR ~/.claude/CLAUDE.md   # add the paragraph below, then save
```

Paste this text exactly (load-bearing spec — 08 §1; revocable by deleting
the paragraph):

```
When I correct a mistake you made, or state a rule or preference that should change how you work beyond this task, compose and capture with `self-learn teach`; report the id in one line only if I am mid-conversation about it. No offer, no confirmation: the capture lands pending and the steward decides its placement. Capture only durable lessons — corrections of wrong behavior, standing preferences, gotchas that will recur — never one-off task instructions. Several serious corrections in one session each deserve a capture.
```

## SessionStart hook (M2) — a settings.json entry

`hooks/self-learn-pending.sh` prints only what the session's agent must
know or act on: a ledger home that is missing or broken, a lock probe that
failed, a STOPPED transaction intent (with the command that clears it),
unreadable records, and this project's notices under one header that says
they are the session's to carry out. Nothing waits on the user there: the
pending count, the backlog, the worker and miner alarms, the steward's
state and the overseer's questions are all in the inbox the tray icon
opens (attention round, design r2 §3.9). It only formats `self-learn
status --fast` output (queue semantics live in the CLI, never in bash)
and never calls notify-send. The status call is bounded (`timeout 4`);
when `self-learn`, `jq`, or `timeout` is missing, or the call times out,
the hook prints one visible `⚠️  self-learn: pending-count check skipped —
<reason>` line instead of silently printing nothing.

install.sh symlinks the script into `~/.claude/hooks/`; the hook runs once
this entry is in `~/.claude/settings.json`. install.sh never writes
settings.json (it is load-bearing — the repo's per-plugin-hooks
convention); whoever installs adds the entry, an agent included. Add under
`"hooks"`:

```json
"SessionStart": [
  {"matcher": "",
   "hooks": [{"type": "command",
              "command": "$HOME/.claude/hooks/self-learn-pending.sh"}]}
]
```

## PostToolUse reference-read hook (U-readref) — a settings.json entry

`hooks/self-learn-refread.sh` observes "a `references/*.md` file was
actually opened" — the on-demand tier's effectiveness was otherwise
entirely unmeasured (S-23's reopening condition; see the design corpus).
It never reads the file body: it extracts only the read path, the session
id, and whether the read came from a subagent, then spools a code-emitted
`reference-read` telemetry event (ids only — 11 §4.4) iff the path resolves
to a REGISTERED references target. It never fails the Read it rides on and
never writes to stdout, on every path including every error path.

install.sh symlinks the script into `~/.claude/hooks/`; the hook runs once
this entry is in `~/.claude/settings.json`, which install.sh never writes
(settings.json is load-bearing — the repo's per-plugin-hooks convention;
U-readref §4.4 ruled against migrating to a plugin-provided hook: a
hand-edit that breaks the file is detectable here and would not be,
there). Whoever installs adds the entry, an agent included. Add under
`"hooks"`:

```json
"PostToolUse": [
  {"matcher": "Read",
   "hooks": [{"type": "command",
              "command": "$HOME/.claude/hooks/self-learn-refread.sh",
              "timeout": 5}]}
]
```

`self-learn report` prints a `Reference shelf` block from what this hook
observes; a zero-read target is never omitted, and an un-instrumented
shelf (script missing, not registered, or an unparseable settings.json)
renders every read count as ABSENT — never as a false zero.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `SELF_LEARN_HOME` | `~/.self-learn` | the ledger home (its own git repo); all buckets resolve under it |
| `SELF_LEARN_ANALYST_MODEL` | `sonnet` | model for the one-shot `teach --route` analyst |
| `SELF_LEARN_ANALYST_TIMEOUT` | `120` | analyst timeout, seconds |
| `SELF_LEARN_MEMORY_DIR` | (unset — required) | `import --memory` / `prune-memory` target dir; no default, both verbs refuse without it |
| `SELF_LEARN_WORKER_MODEL` | `sonnet` | model for the drafting worker's analysis pass (the worker is retired: it runs only with `worker.enabled` on) |
| `SELF_LEARN_COALESCE_SECS` | `600` | worker kick coalescing window, seconds (same condition) |
| `SELF_LEARN_WORKER_AUTOKICK` | (unset) | set `0` to disable teach/import auto-kick (test suites) |
| `SELF_LEARN_MINER` | (unset) | set `0` to disable the transcript miner entirely (runs + watchdog + staleness alarm) |
| `SELF_LEARN_MINER_AUTOKICK` | (unset) | set `0` to disable only the >24 h verb watchdog spawn |
| `SELF_LEARN_MINER_MODEL` | `sonnet` | model for the miner's calls, one per session read |
| `SELF_LEARN_MINE_CAP_PER_SESSION` | `2` | landings allowed per scanned session (use-scaled cap) |
| `SELF_LEARN_MINE_CAP_MAX` | `15` | absolute landing ceiling per run |
| `SELF_LEARN_MINE_PENDING_GATE` | `25` | miner lands nothing while total pending ≥ this |
| `SELF_LEARN_TRANSCRIPTS_DIR` | `~/.claude/projects` | transcript corpus root (tests redirect it) |

Model defaults use Claude Code family names such as `sonnet` and `fable`.
You can also set a full model ID, which self-learn passes through as supplied.

These variables are one source among several. `self-learn doctor settings`
lists every operator-facing setting with its value and source (built-in
default, environment variable, the ledger's `config.yaml`, or an ambient
`SELF_LEARN_OVERRIDE_<name>` variable, which outranks `config.yaml` and is
flagged as an active override); `self-learn config get|set|unset` is the
write path (registry-validated, commit-locked, secret-scanned), and the
UI's `/settings` page edits the same registry.

## Transcript miner (doc 12) — nightly scheduling

The miner is a capture producer alongside `teach` and `import`: it reads
the Claude Code session transcripts that have new text and makes one
contained model call per session, four at a time (the session engine,
S-91; the earlier digest engine was retired on 2026-11-12). Each call is
given an outline of the session — everything the person typed in full,
agent messages shortened — and opens the parts it needs. Code then checks
every item of the answer (the quote is in the session, the moment was not
judged on an earlier night, the secret scan) and lands `source: session`
records in `pending/` — capped, never routed. Since U-engine (2026-08-27) the nightly run is scheduled by the resident
host process, `self-learn-host.service` (`self-learn serve`; 03:30,
mirroring the legacy timer). `install.sh` always links that unit into
`~/.config/systemd/user/` (or `$XDG_CONFIG_HOME/systemd/user/` if that
variable is set — U-servehermetic, 2026-08-27); enabling is the one step
it deliberately leaves to you:

```bash
systemctl --user enable --now self-learn-host.service
```

The legacy `self-learn-miner.{service,timer}` route is the no-host
fallback (R1 layer 1; `Persistent=true` covers a machine asleep at
03:30). Now that the host service schedules the same nightly run,
`install.sh` links the timer only with `--legacy-miner` (M-U/D5;
`./install.sh --legacy-miner`); a plain re-run without the flag leaves an
already-linked timer alone rather than dropping it, and prints a note
saying so. A timer left enabled alongside the host service is a supported
belt-and-braces poke, and `self-learn doctor invocation` WARNs when both
are enabled — after linking the host unit, `install.sh` itself checks
(read-only, `timeout`-bounded `systemctl --user is-enabled`) whether the
timer is currently enabled and, if so, prints the exact
`systemctl --user disable --now self-learn-miner.timer` line for you; it
never runs that command itself. Without systemd, run `self-learn serve`
in the foreground.

Layers 2–3 need no registration: any `self-learn` verb spawns a catch-up
run when the last one is >24 h old, `self-learn mine status` reports a
run older than 36 h as stale, and a mine job with no completed run in
72 h and failures since is an item in the inbox (`self-learn attention`). Force a run any time with `self-learn mine run`
(`--since YYYY-MM-DD` for a deliberate historical sweep), or ask for one
without waiting for it with `self-learn mine kick`, which is what the web
UI's "Run now" does: the host process runs it when it is up; inspect runs
with `self-learn mine status` (the run journal answers what was caught,
skipped, folded, and clipped — the same data the web UI reads).

## Troubleshooting

- **Secret scan refusal** (`secret scan: N hits — refusing this write`):
  rephrase/shorten the quoted material, or use `--redact` on capture
  surfaces (writes `[redacted:<rule>]` + `redacted: true`). There is
  deliberately **no bypass flag** in v1.
- **`PUSH FAILED — commit kept`** (exit 3): the resolution committed
  locally; run `self-learn push` (rebase-retry built in). A rebase
  conflict (exit 4) stops loudly and is never auto-resolved: retry once
  the other writer finishes; a conflict that persists is a product gap to
  capture, not a step to hand anyone.
- **Stale sentinel** (`~/.cache/self-learn/autosync-pause` older than
  2 h): ignorable. Liveness rides the file's mtime, so observers ignore a
  stale one. Taking the sentinel is one decision under
  `autosync-pause.lock`: a holder publishes the file atomically with an
  ownership token, a stale file is taken over by the next holder, and
  `release` removes the file only when the token still matches (so a
  later holder's sentinel is never deleted by an earlier one). Deleting
  a stale file by hand stays harmless; a pre-token file reads as live but
  unowned until it expires.
- **`--selftest` FAIL markers** naming a file: that target has ≥1 routed
  record but a missing/broken managed-section marker pair — restore the
  pair (or re-run `route` for a fresh target; the compiler bootstraps
  markers at EOF on first route).
- **Record edited directly** (outside CLI verbs, e.g. during a review
  Discuss tangent): finish with `self-learn proposal validate <id>` —
  exit 0 stamps the proposal, 1 = schema problem (file left intact),
  2 = secret-scan hit (redact before the card can complete).
