# self-learn — instructions for Claude Code

This file is committed and applies to anyone, human or agent, working in this
repository. Machine-specific rules (worker counts, exported environment, the live
ledger on a given host) belong in `CLAUDE.local.md`, which is git-ignored.

## What this repo is

- The PRODUCT: the `self-learn` CLI, the G-3 web UI, the plugin (skill, commands,
  hooks), the systemd units, and the spec corpus. Lessons live in the user's ledger
  (`$SELF_LEARN_HOME`, default `~/.self-learn`), never here.
- This repo IS a registered self-learn host on the maintainer's machine, in **plain**
  mode only (`self-learn host add <path> --mode plain`, user ruling 2026-09-12, S-64):
  self-learn never commits or pushes here, and everything it writes is git-ignored
  (`CLAUDE.local.md`, `references/`, `.claude/rules/`, `.self-learn-host`). Project
  lessons for this repo route to `claude-md:local`, never to the committed `CLAUDE.md`.
  Never register it in `git` mode and never with `--skills-root`. See README.md.
- `docs/specs/self-learn/` is the design authority; code follows it. A substantive
  change lands with a revision-log entry in that directory's README.
- This is a PUBLIC repository. Nothing committed may contain ledger content,
  tokens, or absolute home paths. `plugins/self-learn/cli/tests/test_personal_literals.py`
  scans the tracked tree for personal literals.

## Layout (README.md has the full map)

- `plugins/self-learn/cli/` — the Python CLI (uv project; package `src/self_learn/`).
- `plugins/self-learn/ui/` — the web UI (uv project; package `src/self_learn_ui/`).
- `plugins/self-learn/{skills,commands,hooks,scripts}/` — the plugin surfaces.
- `systemd/` — the host, UI, and legacy miner units. `install.sh` deploys everything
  as live symlinks and deliberately never enables a unit; that is a separate step
  (the human's, or an agent's under the user's standing grant, below).
- Each folder of code has a plain-language `README.md` (what the module is for, what each
  file does); `plugins/self-learn/cli/src/self_learn/README.md` maps the package by job, and
  `docs/modules/` has a page for each subject spread over several large files. A
  scheduled cloud agent corrects them daily by pull request, so a code change need not
  touch them, but a change that adds or removes a file may update its folder's README.
- Scratch (audit reports, handoffs, one-off scripts) goes in an untracked `misc/`
  directory rather than a temp directory, and stays out of commits.

## Running things

- Sync once per package: `uv sync --project plugins/self-learn/cli` (and `…/ui`).
  Then run with `uv run --no-sync --project <pkg> …` so nothing re-syncs mid-run.
- CLI suite: `plugins/self-learn/cli/scripts/suite` is the sanctioned runner — one
  pytest-xdist run over the whole tree. `SUITE_WORKERS=N` caps the workers,
  `SUITE_OUT=<dir>` keeps the log, `SUITE_SERIAL=1` runs single-process for
  bisection. Read its own `suite rc=` line; an exit status read downstream of a
  pipe is the pipe's, not the runner's.
- One file: `uv run --no-sync --project plugins/self-learn/cli pytest tests/<file>.py -p no:cacheprovider -q`.
- UI suite: `plugins/self-learn/ui/scripts/suite` syncs the UI package and runs
  pytest with eight workers. It accepts the CLI runner's `SUITE_WORKERS`,
  `SUITE_SERIAL` and `SUITE_OUT` settings and prints the same `suite rc=` line.
  For a single file after syncing, use
  `cd plugins/self-learn/ui && uv run --no-sync pytest tests/<file>.py -q -p no:cacheprovider`.
  Running pytest from the root with only `--project` can collect the CLI tree.
  Browser tests require Playwright's Chromium. Install it once from the UI
  package with `uv run --no-sync playwright install chromium-headless-shell`.
  When redirecting `XDG_CACHE_HOME` to scratch, also set
  `PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright"` to keep that install
  visible. `SELF_LEARN_UI_NO_BROWSER=1` is the explicit opt-out.
  CI runs the whole UI suite on Linux, so any failure blocks.
- Type check per package: `uv run --no-sync --project <pkg> pyright src`. The error
  count must not grow; compare before and after on the same machine.
- `self-learn --selftest`, `self-learn doctor invocation`, and `self-learn doctor
  settings` are the read-only health views.
- `self-learn-ui.service` showing `inactive (dead)` is normal, not a fault: the UI
  exits by itself after about ten idle minutes (exit status 0) and
  `self-learn-ui-open` or the tray starts it again on demand. Don't report it,
  restart it, or enable anything to "fix" it. Its pages need the token cookie
  that launcher sets, so a bare `curl` gets a 403.
- `plugins/self-learn/cli/scripts/liveness-acceptance` is the opt-in acceptance
  script a HUMAN runs by hand: it makes REAL model calls, so it refuses to do
  anything without `--i-understand-this-calls-the-real-model`, and it works only
  in a scratch ledger it creates itself — never `~/.self-learn`. It exists
  because no test may cross the real SDK → Claude Code → model boundary
  (`tests/conftest.py` blocks real spawns for the whole session, deliberately).
  It is never part of the suite, and an agent never runs its real-model path.
  `plugins/self-learn/cli/scripts/liveness-acceptance-windows` is its Windows
  counterpart under the same rule: a human runs it, never an agent, and it
  refuses without the same `--i-understand-this-calls-the-real-model` flag.
- Every ad-hoc run of the CLI or its tests points at a scratch ledger: set
  `SELF_LEARN_HOME` and `XDG_CACHE_HOME` to temporary directories. The default
  ledger is the user's real data.
- Do not run the suite, or the armor-pinned worker tests, with any
  `SELF_LEARN_OVERRIDE_*` variable exported: `test_worker.py` fails 10 tests under
  them (measured 2026-09-03). The override channel outranks `config.yaml` and exists
  for read verbs against a live ledger.
- `self-learn overseer run --dry-run` is a read verb against the live
  ledger: it writes only inside the cache stage and what its model calls used
  into the usage database (02 §3a.21), commits nothing, and is
  safe under the standing override prefix a host's `CLAUDE.local.md`
  names for read-only work. `self-learn steward run --dry-run` has the
  same property, for the same reason (`commands/review.md`'s
  `## Steward run` section).

## Safety rules inherent to the product

- **An installed checkout's working tree is production.** `install.sh` symlinks
  the `~/.local/bin` shims, the hooks, and the units into this tree, so the host service's
  nightly mine, the worker, and the UI execute whatever is sitting here, committed
  or not. Never leave a probe or a half-finished edit in an installed checkout
  across a session boundary. Do mutation testing in a git worktree, and prove the
  venv resolves there with `realpath(self_learn.__file__)` — a worktree venv can
  resolve back to the original tree.
- **The user's standing grant** (S-109, `02-schema.md` §3a.3a):
  when the ledger holds one (`self-learn grant list` shows it IN FORCE), an
  agent may do what the rules below reserve to the human, giving its reason
  (`--note` on the CLI, where the commit records `By: agent` and the grant) and
  reporting it; without one, those rules bind as written. It never covers
  anything that needs sudo, spending real money, or pushing to someone else's
  project. A multi-agent round's builders and reviewers still follow their
  briefs, which keep units and services the orchestrator's.
- Without the grant, agents never enable, start, stop, or restart systemd
  units, never run `daemon-reload`, and never signal the host process; under it
  they may enable and restart **user** units (`systemctl --user`, never sudo).
  Unit-file edits are inert until a reload; say so in the commit body.
- The steward (S-29 as amended) and the overseer (S-66) run as jobs
  inside the same `serve` process as the miner and the worker — nothing
  here adds a standalone process for an agent to start or stop. The
  cases they write follow S-65's content contract. Agents set
  `steward.enabled`, `overseer.enabled` or `overseer.hook_activation` only
  under the user's standing grant, with a reason, and report it; there is no
  later switch from a supervised phase to an unattended one, and each setting
  stays the rollback switch.
  Every case either agent writes is ledger content
  (`$SELF_LEARN_HOME/cases/**`, `$SELF_LEARN_HOME/overseer/**`) and never
  appears in this repository, exactly like every other lesson.
- Agents set `worker.enabled` (tier C) only under the user's standing grant,
  with a reason, and report it. It ships off, which retires automatic and
  manual suggestion drafting and repair. On restores drafting with the
  existing repair and autokick settings. The nightly title comparison runs
  either way.
- Agents set `overseer.skill_writing` or `overseer.skill_discovery`
  (skill writing, S-107), `premises.enabled`,
  `premises.changed_per_night`, `premises.backfill_per_night`,
  `premises.rotation_days` or `premises.rotation_per_night` (the premise check) only under the user's
  standing grant, with a reason, and report it. All seven are tier C
  and ship working: `skill_writing` as `on` (writing from the first
  overseer run; `auto`, the old default, reads as on; `off` is the
  rollback, drafts only), `skill_discovery` and `premises.enabled` on,
  `changed_per_night` and `backfill_per_night` at 10, `rotation_days` at 90 (0 turns the rotation
  off) and `rotation_per_night` at `auto`.
- `user_model.enabled` (S-253, tier C, ships on) is the nightly job that reads the
  user's conversations and keeps the model of them; off is the rollback. `user-model
  learn`, `user-model refresh-words`, `user-model findings` (its `--dry-run` and `--check-only` too) and `user-model ask` make real model calls. `user-model answer|tell|restore|discuss|place|take-off|put-away`
  are the person's alone and refuse an agent's shell: never work around that. An agent
  relaying their words uses `statement add` with the transcript line.
- Agents set `occasions.reader_enabled` (ships off), `occasions.search_enabled` (ships
  on), `occasions.shortlist_command` (ships empty and names a program given
  private session text), `occasions.route`, `occasions.api_monthly_usd` or `occasions.embed_monthly_usd`
  (finding when lessons applied, S-263; all tier C, the last three about real money)
  only under the user's standing grant, with a reason, and report it; off is the
  rollback. `occasions read` and `occasions search` make real model calls, and the
  search pays for embeddings.
- Agents set `accounts.order`, `accounts.opened`, `accounts.gemini_paid_project`,
  `accounts.other_sign_in`, `accounts.openai_monthly_usd` and
  `accounts.gemini_monthly_usd` (S-297, 02 §3a.22, all tier C, real money)
  only under the user's standing grant, with a reason, and report it.
  `occasions.api_monthly_usd` covers every short job on the Anthropic key.
  Set `accounts.order` to `plan` to keep them on the login. Switch the Google
  confirmation off before changing the key. Even a person needs `--note`
  to open a route with `accounts.opened` after judging a trial. Clearing the list
  needs no judgement.
- Agents set `accounts.openrouter_monthly_usd`, `accounts.openrouter_destination`,
  `accounts.openrouter_account_checked`, `accounts.codex_program`, `accounts.codex_home`,
  `accounts.agy_program` and `accounts.agy_home` (S-319, 02 §3a.22, tier C)
  only under the standing grant, with a reason, and report it. Only record
  the checklist date after the owner confirms it. Leave agy closed pending
  the owner's decision on Google's terms and data controls.
- `accounts prove codex` and `accounts prove agy` make four real calls on
  the owner's subscription. Agents run them only under the standing grant
  with a reason in `--note` and report what ran. Check the intended plan and
  overage controls independently. Repeat after upgrades or sign-in changes.
- Agents set any `accounts.share_*` setting (S-316, 02 §3a.22 "Watching a
  share-out", all tier C) only under the user's standing grant, with a reason, and
  report it. They steer a record of what a nightly share-out would choose, never a
  real call; `accounts.share_reader` names a program self-learn runs.
  `accounts.share_mode` at `off` is the rollback.
- `accounts trial` sends private exchanges to the named provider and makes
  real calls. Agents need the standing grant in force and a reason in
  `--note`. Report what ran. Login trials consume subscription allowance.
  On keys, an agent runs a trial only within an amount the owner has
  explicitly agreed to, with that ceiling as `--max-usd`.
  The grant alone never authorizes spending.
- `usage status` and `doctor usage` say what the usage database holds; the first also adds rows that wait
  in its folder. `usage import` (S-291) is run once on a
  ledger, after the services run the code that records, and calls no model. Never edit or
  delete anything in a ledger's `.usage/` by hand outside a test: it cannot be made again.
- The miner has one engine, the session engine (S-91); the digest engine was
  retired on 2026-11-12. `miner.engine` survives only as a key old configs may
  still carry: its one value is `session`, and an old `digest` reads as `session`
  (`doctor settings` says so). Never run `mine run --preview` outside the test
  suite: a preview makes real model calls (ask before spending). The CLI runs a
  tier-C `config set` or `config unset` from an agent's shell only with the grant
  in force and `--note`, detected by environment markers; never unset the markers
  to get around it. The miner also files unfinished work it finds in sessions
  into the znote tracker as ideas (S-155, 12 §14; `miner.tasks_enabled`,
  `miner.tasks_per_night`). `mine backfill-tasks` makes real model calls and,
  without `--dry-run`, files into the live tracker, where an agent cannot take
  an idea back: run `--dry-run` first, read its report, then `--file-from` it.
  Tests reach znote only through a fake tracker. Answers the engine saved under
  `<cache>/miner/pending/` are the miner's to land; never edit or delete
  one by hand outside a test's scratch cache.
- Revert probes by inverse edit and verify with `sha256sum` against
  `git show HEAD:<path>`. Never `git checkout --`, `git restore`, `git stash`, or
  `git reset --hard` to undo a probe; they have destroyed uncommitted work here.
- Never `git add -A` from the repo root; untracked scratch lands in the commit.

## Change discipline

- Tests run only when a significant change is incoming: more than about 300 product
  lines in one landing, any change to the sheet apply path or a ledger-mutating
  verb, or three or more lanes landing together. A small change lands after a
  blind review by reading, with no test run; its tests run with the next
  significant batch. A significant batch runs the suite once, over the combined
  landing, after review.
- In a significant batch the review bar is mutation verification: for every test a
  change adds or relies on, break the behaviour and see the test fail; a test that
  stays green is a defect, not a pass. An absence assertion ("X not in page") needs a positive
  control asserting the region rendered, checked first.
- Armor (`plugins/self-learn/cli/tests/test_armor.py`): the fixtures `support.py`,
  `conftest.py`, and `backends.py` are byte-pinned and eight behaviour files are
  AST-pinned to `ANCHOR`. Adding top-level nodes is free; editing or deleting one
  needs a dated exemption entry (`Behaviour.edited` / `.missing`) naming a spec
  section. `--remeasure --anchor <sha>` is run only by the landing step on master's
  tip, never on a feature branch, and never rewrites a `MEASURED` literal for you.
- Lock invariant (`plugins/self-learn/cli/tests/test_lock_invariant.py`): every
  ledger-mutating surface must be reachable under the commit lock. A deliberate
  exception is one `NOT_REPO_TRUTH` entry with its disposition, never a walker
  edit. A nested closure inside a verb becomes its own unlocked node.
- Hermetic harnesses (`_REQUIRED_REAL_BINS` in the UI tests) carry every binary a
  script invokes; adding a dependency to a script means updating its harness.
- UI tests: `FakeRunner` carries verb invocations only; page reads
  (`ledger.list_items`, `ledger.status`, …) are monkeypatched directly. A bucket is
  identified by `(scope, name)`, never by name alone.
- Browser tests never let a fixed length of real time decide an assertion
  (`wait_for_timeout`, a `setTimeout` in `page.evaluate`): CI's machine is several
  times slower and such a test fails there only. The `page` of
  `tests/test_js_you_talk.py`, which other files import, holds the page's clock;
  `tests/browser_page.py` has what to wait with (`settled`, `until`, `stream_up`,
  `events_in`). After changing a fixture other files import, run every browser test
  together (`pytest tests -m js`), not only your own files.
  `SELF_LEARN_UI_CPU_SLOWDOWN=6` runs the pages six times slower, to see here what
  CI sees; a browser test that hangs is ended after
  `SELF_LEARN_UI_BROWSER_TEST_LIMIT` seconds (120).
- A change that touches `worker.run`'s path runs the armor-pinned end-to-end files
  (`test_attrib.py`, `test_worker.py`, `test_repair.py`, `test_invocation*.py`)
  before merging; a review that ran only `test_worker.py` has missed real breakage.

## Git

- Direct commits to `master` are the norm; branches merge with `--no-ff` and a
  message that carries the unit's narrative and review result. Prefixes in use:
  `fix(<area>):`, `feat(<area>):`, `spec(<area>):`, `docs(<area>):`, `merge:`.
- A change is landable when it is committed on a clean tree, pyright has not grown,
  and, for product code, its blind code gate returned CLEAN; when it is part of a
  significant batch (§ Change discipline), also when the CLI suite is green over the
  batch (plus the UI suite when UI files changed). Never `--force` or
  `--force-with-lease` on a published branch, never push a dirty tree, never push
  someone else's branch or a detached HEAD.
- A push or pull request that changes documentation only starts no CI run (S-308): the
  `paths-ignore` list at the top of `.github/workflows/ci.yml` says what counts (the READMEs,
  `CONTRIBUTING.md`, `CLA.md`, `CLAUDE.md`, `LICENSE`, Markdown under `docs/`). `SKILL.md`,
  the skill's references and the slash commands are product and run everything. No check
  reports on such a commit, so only someone the branch rule lets bypass can push it to
  master. Tests that read documentation files run with the next code change, so read a
  documentation change over before pushing it.
- Before pushing paths the remote has not seen, scan the outgoing diff's added
  lines for tokens, secrets, and absolute home paths, and test the count rather
  than printing it.
