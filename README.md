# self-learn

self-learn keeps the lessons from your Claude Code sessions and puts each
one where later sessions will load it. When you correct an agent, state a
lasting preference, or hit a trap that will come up again, the lesson is
written into a git-backed ledger (`~/.self-learn`). A background service
then decides what to do with it: place it in a `CLAUDE.md`, a path-scoped
rule file, a skill's `SKILL.md`, or a PreToolUse hook script; or reject,
defer or retire it. Every decision is recorded with its evidence and
reasoning, and you can read and overturn any of them.

## How it works

One resident process (`self-learn serve`, the `self-learn-host` service)
works through these jobs each night, one at a time:

| Job | What it does | Ships |
|---|---|---|
| Miner | Reads the day's Claude Code sessions, one model call per session, and writes what it finds as pending lessons. `self-learn teach` captures one by hand at any time. | on |
| Premise check | Code only, except that text you added by hand may be sent to an embedding model to compare it with the placed lessons. Checks daily whether the facts each placed lesson rests on still hold, and hands the ones that changed to the steward. | on |
| User model | Reads what you typed and keeps a written model of how you decide. The steward and the overseer read it before deciding. | on |
| Occasions | Reads agents' work for moments where a placed lesson applied, and whether it was followed. About once a week it searches for lessons that never come up. A program you name in `occasions.shortlist_command` can narrow the lessons the nightly reader weighs for each piece of work. | nightly reader off, weekly search on |
| Steward | Decides every waiting lesson: place, reject, defer, retire, reword, merge or move. What it cannot settle it parks for the overseer. | off |
| Overseer | Weekly. Reviews the steward's decisions, settles the parked ones, maintains the lesson catalogue and its skills, and asks you the few questions only you can answer. | off |

A model proposes and code applies. The miner's answer is checked item by
item before a lesson is written, and the steward and the overseer write
each decision as a case (question, evidence, reasoning) with a sheet of
changes that code validates and applies under the ledger's lock. No agent
edits a `CLAUDE.md`, a skill or a hook directly.

The steward and the overseer ship switched off (`steward.enabled`,
`overseer.enabled`). Until you switch them on, lessons stay pending and
you decide them yourself, in `/self-learn:review` or the web UI. What
needs you, and what was decided for you, is in the inbox
(`self-learn attention`, or the web UI's Inbox page).

**This repo is the PRODUCT** — CLI, plugin (skill + commands + hooks),
web UI, spec corpus, and the systemd units. It is a tool unto
itself: nothing is committed here except work specific to its own
development. Your lessons live in your ledger; compiled output lands in
your own registered host repos (doc 13 §7.3 D1). A checkout of this repo
MAY itself be a host — but only in **plain** mode (`self-learn host add
<path> --mode plain`; decision S-64, 2026-09-12), so self-learn never
commits or pushes here, with every compiled file git-ignored
(`CLAUDE.local.md`, `references/`, `.claude/rules/`, the `.self-learn-host`
marker) and project lessons routed to `claude-md:local`. Never register
it in `git` mode, and never with `--skills-root` — that would make the
compiler write skills into the product, which is what D1 forbids.

## Layout

Each folder of code has a `README.md` of its own that says in plain words
what the module is for and what each file in it does. Start with
`plugins/self-learn/cli/src/self_learn/README.md`, which maps the whole
package by job. Subjects spread over several large files, such as the
steward, hooks, the inbox and settings, each have a page in
`docs/modules/`.

```
plugins/self-learn/
  cli/                  the Python CLI (uv project; `scripts/suite` runs its tests)
                        serve.py — the resident host process and its nightly job order
                        miner.py + mining/ — the transcript miner (doc 12)
                        steward.py + steward_prompt.py — the nightly steward runner (S-29 as amended)
                        overseer/ — the weekly overseer runner, population sampler,
                        skill discovery and writing, hook-activation path, question
                        conversation, and catalogue-health checks (S-66)
                        occasions/ — finding when placed lessons applied: the nightly
                        reader, its second look, and the weekly search (S-263)
                        premises.py + premise_sweep.py — the daily premise check (S-104)
                        portrait/ + user_model.py — the nightly reading of the user's
                        conversations and the model of the user (S-253)
                        cases/statements — the decision-case store and the
                        user-statement store (S-65)
                        accounts/ + usage/ — which account answers a one-turn model
                        call, monthly limits, and the usage database (02 §3a.22)
                        index/ — the lesson index and embeddings behind `select`
                        attention*.py — the inbox: what needs you, what was decided for you
                        notices.py — one-line project notices shown at session start,
                        only inside the project they name (S-106)
  ui/                    the G-3 web UI (uv project; localhost, systemd service)
  skills/self-learn/    SKILL.md + references (routing doctrine, card registry, and the
                        written methods the miner, steward and occasions reader follow)
  commands/             /self-learn:review, /self-learn:teach, /self-learn:overseer
  hooks/                self-learn-pending.sh (SessionStart pending-count line;
                        also names any older overseer questions still waiting, and
                        the project notices for the directory the session is in)
                        self-learn-refread.sh (PostToolUse reference-read observer)
  scripts/self-learn    ~/.local/bin shim (readlink -f → uv run against cli/)
  scripts/self-learn-ui        ~/.local/bin shim (readlink -f → uv run against ui/; `serve` = the systemd entry point)
  scripts/self-learn-ui-open   ~/.local/bin deep-link launcher / window-focuser (the only WM/browser-aware file)
  scripts/self-learn-notify    ~/.local/bin desktop notifier (swaync action → self-learn-ui-open)
  scripts/self-learn-tray      ~/.local/bin tray icon (StatusNotifierItem; system python + Gio; opens the inbox)
  assets/tray/                 the tray's four icons (idle, new, needs-you, broken)
docs/specs/self-learn/  the ratified spec corpus (docs 00–22 + fixtures + reviews)
docs/                   windows.md, windows-tester-checklist.md, ui-data-flow.md
systemd/                self-learn-host.service (resident host process: the nightly jobs
                        listed under "How it works", starting with the mine at 03:30,
                        and the weekly overseer)
                        self-learn-ui.service (G-3 surface; exits by itself after about
                        ten idle minutes and is started again on demand)
                        self-learn-tray.service (the tray icon; needs only the session bus)
                        self-learn-miner.{service,timer} (legacy timer route, opt-in via --legacy-miner; superseded by the host service)
                        self-learn-overseer.{service,timer} (S-66 timer-topology pair; always
                        linked, never enabled — the primary path is the host service's own
                        overseer job)
install.sh              idempotent live-symlink deploy (shims, hooks, skill, commands, units); --dry-run, --legacy-miner, --help
```

## Install

### As a Claude Code plugin (the short path)

```
/plugin marketplace add AlexK-Notable/self-learn
/plugin install self-learn@self-learn
```

That gives you the skill and the `/self-learn:*` slash commands.

### Full install — everything the plugin mechanism cannot deliver

The plugin install covers the skill and commands. It does **not** cover
the parts that live outside a plugin's boundary:

- the `~/.local/bin` shims — `self-learn`, `self-learn-ui`, `self-learn-ui-open`,
  `self-learn-notify`, `self-learn-tray`
- the `systemd --user` units: `self-learn-host.service` (the resident host
  process that schedules mining and review) and
  `self-learn-ui.service` (the G-3 surface) and `self-learn-tray.service`
  (the tray icon) — the legacy
  `self-learn-miner.{service,timer}` route is opt-in, see below
- the desktop launcher + icon
- the two hook symlinks into `~/.claude/hooks/` — the SessionStart
  pending-count hook and the PostToolUse reference-read hook (registration
  in `settings.json` stays manual either way; see `plugins/self-learn/README.md`)
- `uv sync` of the CLI project

For those, clone and run `install.sh`:

```bash
git clone https://github.com/AlexK-Notable/self-learn.git ~/repos/self-learn
cd ~/repos/self-learn && ./install.sh
# then (manual, load-bearing): register both hooks in ~/.claude/settings.json
systemctl --user enable --now self-learn-host.service  # nightly mine and review
systemctl --user enable --now self-learn-ui.service    # G-3 surface, see below
systemctl --user enable --now self-learn-tray.service  # tray icon (needs a tray host such as Waybar's)
```

`--dry-run` prints every step `install.sh` would take — including the
first `mkdir -p` — without touching the filesystem at all; `--help` prints
usage. Run either before trusting the real thing on a machine you care
about.

`install.sh` never enables, starts, stops, or restarts a systemd unit
itself, and it makes every external command it runs (`uv sync`,
`systemctl`, `update-desktop-database`) bounded with `timeout` — it
refuses to start at all if `timeout` is missing. A symlink target that
already holds a real file or directory is backed up first, with a
collision-checked name; a failed link restores that backup rather than
leaving a half-applied state behind.

`self-learn-host.service` is the U-engine host process (`self-learn serve`;
run it in the foreground where there is no systemd). It supersedes the
older `self-learn-miner.timer` route, which `install.sh` now links only
with `--legacy-miner` (`./install.sh --legacy-miner`) — omit the flag
unless you specifically want the timer running as a belt-and-braces
fallback alongside the host service; `self-learn doctor invocation` WARNs
(never fails) when both are enabled, and a plain re-run without the flag
leaves an already-linked timer alone rather than dropping it.

`install.sh` is a **live-symlink** deploy: the repo working tree *is* the
installed copy, so edits are live next session. The two routes are
alternatives for the skill and commands, not a sequence — pick one.

The model-invoking surfaces run on `claude-agent-sdk`, a base dependency of
the CLI project (`uv sync` installs it; the `[sdk]` extra is now empty and
kept only so older install lines keep working). See
`docs/specs/self-learn/17-invocation-runbook.md`.

Skill helper scripts (small Bash or Python scripts a skill may carry, each
reviewed first) run only on Linux and only inside a container, so they need
[bubblewrap](https://github.com/containers/bubblewrap) 0.8.0 or later: the
package `bubblewrap` on every large distribution. It is optional. Without it
those scripts refuse to run and say why, and everything else works. On Ubuntu
24.04 it also needs an
[AppArmor profile](https://code.claude.com/docs/en/sandbox-troubleshooting).
`self-learn --selftest` says whether helpers can run on a machine.

The ledger needs a git repo at `$SELF_LEARN_HOME` (default
`~/.self-learn`) before anything else works — bootstrap one with
`self-learn init`; then register canon targets with `self-learn host add
<path> [--skills-root]`.

### Windows

self-learn also runs natively on Windows 11. `install.sh` and the systemd
units above are the Linux route; on Windows a two-step installer takes
their place, and Task Scheduler runs the background host, the web UI and
the tray icon. From the checkout's root, in PowerShell:

```powershell
uv sync --locked --project plugins\self-learn\cli --extra desktop
uv run --no-sync --project plugins\self-learn\cli self-learn-install
```

The [Windows 11 VM run](docs/windows.md#what-the-windows-11-vm-run-showed)
covered the tray, a toast that opened Edge, two reboots and a signed-in
Claude Code session. Opening an inbox session in Windows Terminal remains
untested.

[`docs/windows.md`](docs/windows.md) has the requirements, every installer
option and how to undo it, a feature-by-feature comparison with Linux, and
the known limits. [`docs/windows-tester-checklist.md`](docs/windows-tester-checklist.md)
is a checklist for a person testing it on a real Windows 11 desktop.

## G-3 surface — the web UI

A localhost-only web app for seeing what self-learn did and stepping in
where you want to. Its pages:

| Page | What it shows |
|---|---|
| Today (`/`) | Lessons waiting to be decided, placed rules seen again, open follow-ups, and the state of the nightly jobs |
| Inbox | What needs your answer, and what was decided for you (with undo) |
| Decisions | The steward's and the overseer's decisions, each with its evidence and reasoning |
| Lessons | Every lesson: active, waiting, postponed, retired, replaced, rejected |
| Weekly reports | The overseer's reports and their questions |
| Health | Counts on the lesson catalogue and its use |
| You | The model of how you decide, and where it came from |
| Settings | Every setting with its value, where the value comes from, and an editor |

Deciding a pending lesson by hand works here too, as the richer
alternative to `/self-learn:review` inside a Claude Code session (same
underlying CLI verbs; see `plugins/self-learn/skills/self-learn/SKILL.md`
for how the two venues relate). The server runs as a `systemd --user`
service (the server is the single instance; multiple browser tabs/windows
are concurrent readers of one process) bound to `127.0.0.1` only, and
presents as a dedicated, chromeless browser app window. It exits by
itself after about ten idle minutes; `self-learn-ui-open` or the tray
icon starts it again, so `inactive (dead)` in `systemctl status` is
normal. Its pages need a token cookie the launcher sets, so open it with
the launcher rather than typing the address.

### Launch

```bash
self-learn-ui-open                    # starts the service if needed, opens/focuses the window
self-learn-ui-open --record <id>      # deep-link straight to one record's Detail page
self-learn-ui-open --page /inbox      # open the inbox (what the tray's left click does)
```

or, to run the service directly without the launcher's window handling:

```bash
systemctl --user enable --now self-learn-ui.service   # one-time
self-learn-ui-open                                     # every subsequent open
```

No-systemd fallback: run the server in the foreground with
`self-learn-ui serve` and open `http://127.0.0.1:7357/` (or your
configured port) in any browser.

### Keyboard model

Single keys only, no chords — the browser keeps ownership of Ctrl+W/T/N/L,
so the keymap is designed to never train your hand toward them. Keys are
inert while focus is in a text input. `?` on any page shows that page's
full list; the table in `plugins/self-learn/ui/src/self_learn_ui/keymap.py`
is the one source.

On the review pages (Today, a bucket, a lesson's Detail page):

| Key | Action |
|---|---|
| `w`/`s`, up/down arrows | move within a list |
| `Enter`/`d`/right arrow | open |
| `Esc`/`a`/left arrow | back, up a level (`Esc` in an active pane interrupts first) |
| `e` | approve (route) |
| `x` | deny (reject) |
| `f` | defer |
| `g` | retire |
| `i` | iterate (open the agent pane) |
| `o` | cycle destination |
| `n` | attach/edit a note |
| `b` | show or hide the miner's episode brief |
| `t`/`c`/`k` | tolerate / confirm / dismiss, on a "seen again" row |
| `m` | still holding, on a decided lesson |
| `p` | open the bucket's chat pane |
| `y` | review the agent's proposal |
| `r` | retry the pane |
| `q` | (pane focused) close the split — ends the session |
| `?` | help overlay |

A key that decides something **arms** the action bar (showing exactly
what will run); `Enter` executes, any other key disarms — one extra
keystroke, zero confirmation dialogs.

The inbox has its own keys: `j`/`k` next and previous item, `Enter`
open, `1`–`4` pick an option, `r` write your own answer, `a` ask about
the item, `u` undo a decided item, `s` mark all seen. There a key never
settles anything: it opens a panel that says what will happen, with
Cancel focused, and you press Tab to reach Confirm, then Enter.

### Environment variables

| Variable | Default | Notes |
|---|---|---|
| `SELF_LEARN_HOME` | `~/.self-learn` | the ledger home (shared with the CLI) |
| `SELF_LEARN_UI_PORT` | `7357` | server bind port (127.0.0.1 only) |
| `SELF_LEARN_UI_BROWSER` | *(auto)* | launcher-only — `self-learn-ui-open` tries this browser binary first, then `chromium`, then `google-chrome-stable`, then falls back to `xdg-open`. Never read by the server. |
| `SELF_LEARN_PANE_MODEL` | `sonnet` | model for the adjudication (iterate) pane |
| `SELF_LEARN_PANE_BUDGET_USD` | `1.00` | per-session cost cap for the pane; the setting `pane.max_budget_usd` comes first |
| `SELF_LEARN_PANE_MAX_TURNS` | `15` | per-session turn cap for the pane; the setting `pane.max_turns` comes first |
| `SELF_LEARN_PANE_ENGINE` | `sdk` | `sdk` is the only built engine; `cli` exits with "engine not built" — it is specced (09 §4.1) but not implemented in this milestone |
| `SELF_LEARN_UI_IDLE_EXIT_SECONDS` | `600` under the systemd unit | idle time before the server exits by itself; unset in a foreground `serve` means it never does; `0` or less disables |
| `SELF_LEARN_UI_MONITOR` | *(unset)* | launcher-only — `self-learn-ui-open` puts the app window on the named monitor. Never read by the server. |

### Pane engine note

The adjudication pane ("iterate") runs a scoped `claude-agent-sdk` session
under a permission charter: no Bash/Task/WebSearch/WebFetch, and
Read/Grep/Glob restricted to the resolved ledger home, registered hosts'
canon surfaces, and the plugin's own references — everything else is
denied with a reason. The `cli` engine value is reserved for a future
subprocess-based engine satisfying the same event protocol; it is not
built yet, so setting `SELF_LEARN_PANE_ENGINE=cli` is a deliberate,
documented no-op-with-explanation, not a silent fallback.

### Model calls, accounts and settings (CLI)

Model calls are of two kinds.

**Agent sessions** — the miner, the steward, the overseer, the inbox's
"ask" agent, the analyst that picks a destination for `teach --route`,
and the retired drafting worker — run behind one seam as in-process
`claude_agent_sdk` sessions on your Claude Code login (the surfaces are
listed in `invocation/contract.py`, `SURFACES`). `sdk` is the only backend
(`invocation/registry.py`, `KNOWN_BACKENDS`); the former `cli` backend (a
`claude -p` subprocess) was removed in U-cleanup, and a stale `cli` setting
is reported and `sdk` used. A second, orthogonal, install-wide switch
selects the `provider` (`anthropic` or `bedrock`). Each has its own model
setting (`models.miner`, `models.steward`, `models.overseer`, …).

**One-turn jobs** — the occasions reader and its second look, the reading
behind the You page, lesson and report titles, and summaries — take no
tools and go through `accounts/` (02 §3a.22). `accounts.order` names
which account is tried first: an Anthropic API key
(`SELF_LEARN_ANTHROPIC_API_KEY`), the Claude Code login, and, only for a
job you have opened to it after a trial (`accounts trial`,
`accounts.opened`), an OpenAI or Gemini key. Each key has a monthly
dollar limit that is a setting, a job falls to the next account when one
is used up or fails, and every call is recorded in the usage database
(`self-learn usage status`). `self-learn doctor accounts` shows which
keys are present, what each account has spent, and which jobs may use
it. With no keys set, everything runs on the login.

Operator-facing settings live in one registry (U-settings). `self-learn
doctor settings` lists every setting with its value and source — built-in
default, environment variable, the ledger's `config.yaml`, or an ambient
`SELF_LEARN_OVERRIDE_<name>` variable, which outranks `config.yaml` and is
flagged as an active override. `self-learn config get|set|unset` is the
write path (registry-validated, committed under the ledger's commit lock,
secret-scanned), and the UI's `/settings` page shows the same registry with
source badges and inline editors. `self-learn doctor invocation` reports
what is resolved on this machine; the measured traps are in
`docs/specs/self-learn/17-invocation-runbook.md`. These switches are
deliberately absent from the environment table above: that table is
the UI's.

### Browser notes

- **Chromium-family** (`chromium`, `google-chrome-stable`, …) gets the
  intended experience: a dedicated app window via `--app=<url>
  --class=self-learn-ui`, which `self-learn-ui-open` also uses for
  window-presence detection (via `hyprctl clients -j` on Hyprland) so a
  second launch focuses the existing window instead of opening a new one.
- **Firefox** has no `--app` equivalent and any other browser without one
  degrades to a plain tab (`xdg-open <url>`) — everything still works,
  minus the dedicated-window feel.
- **Vimium and similar keyboard-extension add-ons** intercept single-key
  presses the same way the surface's own keymap does. Add a
  `localhost:7357` (or your configured port) exclusion in the extension's
  settings so its keys don't shadow the app's.

### Optional polish: Hyprland window rule

Not required — the presentation degrades gracefully without it (plain
floating/tiled window instead of a pinned one). To pin the app window
(e.g. as a floating window of a fixed size), add to your Hyprland config:

```
windowrule = float, class:^(self-learn-ui)$
windowrule = size 1100 800, class:^(self-learn-ui)$
windowrule = center, class:^(self-learn-ui)$
```

Adjust the rule type/size to taste — the only pinned contract is the
window class, `self-learn-ui`, which the launcher's presence-detection
also relies on.

## Teach a lesson to a plugin skill

A skill can live in the skills root or in a registered project's
`plugins/<plugin>/skills/<name>/SKILL.md`. For example, from the checkout
you installed self-learn from, register this project once in plain mode.
Then teach from any directory.

```bash
self-learn host add "$PWD" --mode plain
self-learn teach --skill self-learn --type knowledge --fact "Example routing fact" --route --dest skill-md
```

Omit `--route --dest skill-md` to leave the lesson pending. Move a pending
lesson with `self-learn rescope <id> --to skill:self-learn`. For the first lesson,
the name must identify just one skill across registrations. Later lessons
and corrections keep using that bucket’s original host and publication
mode if another copy appears.

Plain projects keep lessons in an ignored file beside the skill. Self-learn
ships the following instruction. Other plain projects need it in their
authored `SKILL.md` before placement.

```markdown
Read [SKILL.local.md](SKILL.local.md) beside this file if present. Report any error reading it.
```

In a Git checkout, self-learn adds `SKILL.local.md` by name to Git’s
private excludes. This protects it across folder renames in that worktree.
The hosts self-check asks Git about these files, including moved copies.
Never force-add a private file or override its ignore rule.

Keep a live link to the skill directory, as installed by `install.sh`.
A copied plugin won't see updates. Distribute tracked sources only.
In a Git-mode project, placement **commits lesson text to SKILL.md**.
Keep this public checkout in plain mode. Upgrade all writers sharing a
ledger before using project skills.

## Lessons for another task runner

```bash
self-learn select --query "restart a container" --project "$PWD" --path 'src/**' --json
# Opt in to lower-confidence suggestions as well:
self-learn select --query "restart a container" --project "$PWD" --tier all --json
self-learn teach --project --type knowledge --fact "A synthetic lesson" --json --no-push
self-learn note lrn-xxxxxxxx --append "Useful in this run" --key run-123 --json --no-push
self-learn confirm-held lrn-xxxxxxxx --key run-123 --note "Observed working in run 123" --json --no-push
self-learn supersede lrn-xxxxxxxx lrn-yyyyyyyy --note "The new lesson corrects the old one" --json --no-push
```

Set `SELF_LEARN_HOME` to select the ledger. `select` never writes or starts
background work. It returns active routed user lessons, the requested project's
lessons and registered ancestors, and explicitly requested `--skill NAME`
lessons; path-gated lessons need a matching `--path`. Globs respect Git ignore
rules. Use `--literal-path` for planned names containing brackets; internal
symlinks match their supplied names. An exhausted path inventory leaves ungated
lessons available and reports the omitted gated results in `note`. Pending lessons stay inert. Use repeatable `--exclude ID`,
`--limit N`, or `--no-embed` for lexical search without an embedding request.
Without `--json`, selection prints agent-facing lesson text and match reasons.

The response includes `lessons`, search `mode` and degradation `note`; each
lesson carries its text, routing, relevance score with its basis, `confidence`
(`confident` or `possible`), and `why`. `--tier confident` is the default;
`--tier all` adds possible matches. Confident results use RRF over exactly the default tier's candidate pool,
including candidates that later fail qualification; all-only scope exceptions
cannot change their scores or order. Possible results retain RRF over the expanded
candidate pool and follow every confident result, with id tie breaks within each
tier. For limit N and C qualifying confident results, return min(C, N) confident
results, then at most max(0, N - C) possible results. Thus, for identical inputs
and the same limit, the complete default result list is a prefix of `--tier all`;
if confident results fill the limit, no possible results are returned. In `all`, strong current task semantics can admit an
unnamed skill or a user rule with no supplied path as possible only; `why` names
the missing input. Explicitly different skills, nonmatching supplied paths and
other projects remain excluded.
Lexical hits require informative shared terms within short windows or a strong short lookup, plus
the relevance floor;
scores use a stable corpus before scope/exclusion filtering. Discriminative
one-word lookups can qualify, without a task-word blacklist. Context can strengthen
a task-supported match, but cannot qualify a lesson by itself. Only caller-typed
project and path/glob strings enter retrieval context: at most 20 paths and
2,048 UTF-8 bytes, with truncation reported. Caller-typed absolute paths can
disclose home-directory names to the embedding provider; `--no-embed` avoids that.
Glob expansion is used only for gating.
User rules use home-relative paths plus registered hosts outside the home;
project rules use project-relative paths, including absolute input paths.
Current vectors must pass their tier's task-evidence floor; lexical fallback applies when
vectors are missing or embedding is disabled/unavailable. Provider scores cannot be compared
with another provider's thresholds. The four write verbs above emit one receipt
(`id`, `path`, `status`, `scope`); feedback receipts also include `applied`, `pushed`
and `host_pushed`. A post-operation read race returns null record fields and
`receipt_error`, preserving the operation exit code. Check the exit code as well
as the receipt. Reconcile a supersede retry with `show OLD --json` first. Writes commit and normally push, so integrations should
pass `--no-push`. Reuse the same event key on retries of notes and confirmations:
1..40 ASCII letters/digits/._:-, secret-scan clean (UUIDs work; raw SHA-256 keys
are refused with exit 64 before writes). Confirmation keys are retained for the
record's lifetime; record meaningful observations rather than every selection.
See [the provider contract](docs/specs/self-learn/22-lessons-provider.md).

| `why` value | Meaning |
|---|---|
| `current vector` | A current vector supplied the task cosine; this alone never qualifies a result. |
| `semantic floor` | Task cosine passed the model's base `thresholds.cosine`, independently of the tier's other tests. A possible result may pass it, and a corroborated confident result may fall below it. |
| `lexical` | Task text established lexical evidence and the combined task/context score passed the lexical floor; context may strengthen that evidence. |
| `user scope` | The record is user-scoped. |
| `project scope` | The record belongs to the requested project. |
| `ancestor project scope` | The record belongs to a registered ancestor of the requested project. |
| `skill scope` | The record is skill-scoped; inspect `skill not requested` for an exception. |
| `path gate` | A supplied path actually matched the record's rules gate. |
| `task/context corroboration` | The stated confident or path-supported possible context test passed. |
| `skill not requested` | An unnamed skill was admitted as possible on strong task semantics. |
| `path not supplied` | A gated user rule was admitted as possible without a supplied path; no gate match is claimed. |

Independent held-out measurement on 60 realistic tasks with 37 labelled positive
lesson/task pairs, one ledger and `gemini-embedding-2@3072/i1`:

| Mode / tier | Right | Wrong | Precision | Recall |
|---|---:|---:|---:|---:|
| Embedded, confident | 8 | 2 | 80% | 22% |
| Embedded, all | 20 | 6 | 77% | 54% |
| Lexical only, either tier | 8 | 2 | 80% | 22% |

Every one of the 24 near-miss and unrelated tasks returned nothing in these
measurements. The `confident` label did not establish a reliably more accurate
class than `possible`: 8 of 10 confident results were right, versus 12 of 16
possible results (80% versus 75%, only a small observed difference). It describes
the kind of evidence, not a probability. These are small counts on one ledger
and one embedding model, supplied by an independent evaluator on the round-3
implementation; they are not expected performance on another workload.
Re-measure both tiers after changing the model, dimensions, embedding templates,
retrieval/ranking policy, corpus size or topics, routing, or the caller's task and
context distribution. Development-set tuning figures are not quality forecasts.


## Development

- Tests: `plugins/self-learn/cli/scripts/suite` (the sanctioned CLI runner:
  one pytest-xdist run; `SUITE_WORKERS=N` caps the workers) or, for one
  file, `cd plugins/self-learn/cli && uv run pytest -q tests/<file>.py`.
  UI: `plugins/self-learn/ui/scripts/suite` (takes the same `SUITE_WORKERS`)
  or, for one file, `cd plugins/self-learn/ui && uv run pytest -q tests/<file>.py`
  — the browser tests need Playwright's Chromium and FAIL loudly when it
  is absent; set `SELF_LEARN_UI_NO_BROWSER=1` to opt out of them explicitly.
- Self-check: `self-learn --selftest`; `self-learn doctor settings`,
  `doctor invocation` and `doctor accounts` are the read-only health views.
- `CLAUDE.md` holds the working rules for anyone, human or agent, changing
  this repository; [`CONTRIBUTING.md`](CONTRIBUTING.md) covers contributions.
- **No autosync on this repo** (13 §7.3 D3) — commit and push manually.
- The spec corpus in `docs/specs/self-learn/` is the authority; code
  follows it, and substantive changes land with a README revision-log
  entry there. History before 2026-07-17 was extracted from the
  claude-skills monorepo via git-filter-repo (H-6: full provenance
  preserved — `git log --follow` works across the move).

## License

self-learn is licensed under the **Functional Source License, Version
1.1, MIT Future License** — SPDX identifier `FSL-1.1-MIT`. Full text at
[`LICENSE`](./LICENSE).

It is **source-available, not open source**: the License Grant is
conditioned on using the Software for a Permitted Purpose, and Permitted
Purposes specifically include your internal use and access — so you may
use, copy, modify, create derivative works of, and redistribute the
Software, including for internal and commercial purposes, subject to
that condition. What the license bars is **Competing Use**: offering the
Software, or something that substitutes for it or offers substantially
similar functionality, to others as a commercial product or service.

Each version of the Software converts to the plain MIT license,
irrevocably, on the second anniversary of the date that version was made
available — the conversion applies per version, not to the repository as
a whole.

This is a summary for orientation; the [`LICENSE`](./LICENSE) file is
the actual grant and controls if the two ever disagree.
