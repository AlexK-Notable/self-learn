# The `self_learn` package: a map

This is the code behind the `self-learn` command and the background
service. There are about 130 files and a dozen folders at this level, so
this page groups them by the job they belong to. Folders with a README of
their own are marked; read those for the detail.

If you only want to know how the pieces fit, the root `README.md` has
the short version: a miner writes lessons down, a steward decides where
each one goes, daily checks watch the placed ones, and a weekly overseer
reviews the lot.

## Subjects that span several files

Some subjects are spread over several large files at this level and have
no folder of their own. Each has a page in `docs/modules/`:

| Subject | Page | Files it covers |
|---|---|---|
| The life of a lesson | [lesson-life.md](../../../../../docs/modules/lesson-life.md) | `records.py`, `verbs.py`, `ledger_ops.py`, `batch.py`, `gates.py` |
| The steward | [steward.md](../../../../../docs/modules/steward.md) | `steward.py`, `steward_inputs.py`, `steward_prompt.py`, `cases.py` |
| Hooks | [hooks.md](../../../../../docs/modules/hooks.md) | `hook_compiler.py`, `hook_rules.py`, `hook_activation.py` |
| The inbox | [inbox.md](../../../../../docs/modules/inbox.md) | `attention.py`, `attention_packet.py`, `attention_answers.py`, `ask.py` |
| The premise check | [premise-check.md](../../../../../docs/modules/premise-check.md) | `premises.py`, `premise_sweep.py`, `premise_tool.py` |
| Skills self-learn owns | [owned-skills.md](../../../../../docs/modules/owned-skills.md) | `skill_writer.py`, `skill_scaffold.py`, `skill_registry.py`, `skill_scripts.py`, `script_box.py`, `skill_cli.py` |
| The background service | [background-service.md](../../../../../docs/modules/background-service.md) | `serve.py` |
| Settings | [settings.md](../../../../../docs/modules/settings.md) | `settings.py` |
| Registered projects | [registered-projects.md](../../../../../docs/modules/registered-projects.md) | `hosts.py` |

## The background service

One long-lived process, `self-learn serve`, runs every job in a fixed
order each night, one at a time.

| File | What it does |
|---|---|
| `serve.py` | The service: which job is due, the order they run in, retries and holds |
| `job_days.py` | What each job did on each day, for the UI's job display |
| `maintenance.py` | Daily repairs to what self-learn has placed (a missing write record, an outdated hook) |
| `empty_markers.py` | Removes self-learn's empty marker pairs from files it no longer writes to |
| `cache_gc.py` | Clears cache folders and lock files that belong to nothing |
| `session_copies.py` | Keeps copies of the model sessions self-learn ran |
| `reads.py`, `reads_wire.py` | Answers the web UI's requests for data, so a page never reads the ledger itself |
| `record_cache.py` | Parsed lesson headers kept between processes, for speed |

## The ledger

The ledger is a git repository of Markdown files, one per lesson, at
`~/.self-learn`. Everything that changes it goes through these files.

| File | What it does |
|---|---|
| `ledger.py` | Finds the ledger and the buckets in it (yours, each project's, each skill's) |
| `records.py` | A lesson's file format: reading, writing, validating |
| `ledger_ops.py` | File operations on lessons, and what counts as waiting |
| `verbs.py` | The actions on a lesson: place, reject, defer, retire, replace, move |
| `batch.py` | Applies a whole sheet of those actions in one locked run |
| `gitops.py` | Commits exactly the files an action touched, and pushes |
| `intents.py` | Makes a change that spans several files survive a crash half-way |
| `reconcile.py` | Commits a lesson that was written but never committed |
| `sentinel.py` | Pauses automatic syncing while a change is in progress |
| `attribution.py` | Records who made each commit: you, an agent, or one of the jobs |
| `hosts.py` | The registered projects whose files self-learn may write into |
| `config.py`, `settings.py`, `settings_plain.py` | The settings: the ledger's `config.yaml`, the list of every setting, and a plain-words description of each |
| `domain.py` | The shared answers to "is this waiting?", "is this alive?", "how old is this?" |
| `places.py` | Plain names for the ledger's buckets |
| `scan.py` | The secret scan every write passes |
| `normalize.py` | The one text normalisation used for comparing lessons |

## Getting lessons in

| File or folder | What it does |
|---|---|
| `teach.py` | `self-learn teach`: capture one lesson by hand |
| `miner.py` | The nightly miner: picks sessions, keeps bookmarks, writes what was found |
| `mining/` | The miner's model calls and the checks on their answers. **Has a README.** |
| `analyst.py` | One model call that picks a place for `teach --route` when none is named |
| `import_backlog.py`, `import_memory.py`, `import_common.py` | One-time imports from older note files |
| `worker.py` | The retired drafting job; still holds the title comparison that runs after each mine |
| `lesson_writing.py` | The one shared passage on how to write a lesson |
| `lesson_titles.py`, `lesson_title_job.py` | Display titles for lessons, and the job that writes them |
| `refs.py`, `provenance.py`, `transcript_lines.py` | Pointers into session transcripts, checked, and who really wrote a turn that is recorded as typed |

## Deciding what happens to a lesson

| File or folder | What it does |
|---|---|
| `steward.py` | The nightly steward: selects what is waiting, runs the sessions, checks and applies the decisions |
| `steward_inputs.py` | What the steward is given to read for each lesson |
| `steward_prompt.py` | The text handed to each steward session |
| `overseer/` | The weekly overseer. **Has a README.** |
| `cases.py` | The store of decisions: each one with its question, evidence and reasoning |
| `gates.py` | The table that turns the answers recorded in a lesson's proposal into the place the lesson should go |
| `always_loaded.py`, `always_budget.py` | The test a line must pass to go into a file every session loads, and that file's word budget |
| `placement_keeps.py` | A decision to keep a placement holds until something it rested on changes |
| `placement_counts.py` | Counts of where lessons have been going |
| `conditions.py` | Facts about this machine the steward is shown |
| `model_failures.py` | What the steward and the overseer do when a model call fails |
| `effects.py` | Says what an applied change means for you, in plain words |
| `execution_evidence.py` | Proof that a delegated batch really ran, so it can be resumed |
| `corroborate.py` | Checks what a session says it wrote against what is on disk |

## Putting a lesson where agents load it

| File | What it does |
|---|---|
| `compilers.py` | Writes lessons into the managed section of a `CLAUDE.md` or `SKILL.md`, or a rule file |
| `compiled.py` | The record of what was written where, used to tell whether a person has edited it since |
| `hook_compiler.py` | Generates a hook script from a lesson |
| `hook_rules.py`, `hook_rules_ctype.py` | The rules a generated hook applies, and an evaluator for them that needs no shell tools |
| `hook_activation.py` | Tests a hook on its own examples and registers it in Claude Code's settings |
| `hook_pending.py` | A journal of hook placements in progress |
| `hook_entry.py` | The entry point of the two hooks self-learn ships |
| `skill_scaffold.py` | Generates a new skill's files |
| `project_skills.py` | Lessons that belong to a skill living inside a registered project |
| `notices.py` | One-line project notices shown at the start of a session |
| `reachability.py` | Checks whether a placed lesson can actually reach a session |

## Skills self-learn owns

| File or folder | What it does |
|---|---|
| `skill_cli.py` | `self-learn skill write`, `retire`, `rename`, `veto`, `list` |
| `skill_writer.py` | Deploys and removes the skills self-learn owns |
| `skill_registry.py`, `skill_registration.py` | The list of owned skills, and permission to edit a skill it did not create |
| `skill_requests.py` | What you ask of an owned skill, kept on the skill's record |
| `skill_scripts.py`, `script_screen.py`, `script_proof.py`, `script_cli.py` | Helper scripts a skill may carry: held, screened, reviewed, then activated |
| `script_box.py` | The container a helper script runs in (Linux, bubblewrap) |
| `skill_reference.py`, `skill_reference/` | Bundled guidance on writing skills |
| `skill_loads.py` | Which sessions loaded which skill |

## Checking the lessons that are placed

| File or folder | What it does |
|---|---|
| `premises.py` | What a placed lesson rests on, and the read-only checks that look again |
| `premise_sweep.py` | The daily premise check |
| `premise_tool.py` | The steward's read-only tool for running one of those checks |
| `canon_watch.py` | Compares what you wrote by hand with the placed lessons |
| `occasions/` | Finds when placed lessons applied and whether they were followed. **Has a README.** |
| `rule_evidence.py`, `rule_use.py` | Evidence from sessions that a rule was delivered and used |
| `telemetry.py` | The log of observations about lessons in use |
| `refread.py` | Records that a reference file was actually opened |
| `report.py` | `self-learn report`: the counted facts about the catalogue |
| `report_titles.py`, `report_answers.py`, `report_impacts.py`, `weekly_facts.py` | The weekly report's headline, its questions and answers, and its counts |
| `series.py` | Per-day counts for the UI's charts |

## You, and what you allow

| File or folder | What it does |
|---|---|
| `portrait/` | The nightly reading that builds the model of you. **Has a README.** |
| `user_model.py` | The model's own file in the ledger |
| `statements.py` | Your own words, recorded with where you said them |
| `grants.py`, `grant_uses.py` | A standing permission you gave agents, and each use of it |
| `consent.py` | A typed yes, tied to the question it answers |

## The inbox

What needs your answer, and what was decided for you.

| File | What it does |
|---|---|
| `attention.py` | The items in the inbox |
| `attention_answers.py` | What your answer to an item does |
| `attention_packet.py` | The background gathered for one item |
| `attention_cli.py`, `attention_answers_cli.py` | The `self-learn attention` commands |
| `ask.py` | The read-only "ask about this" agent |
| `workspace.py` | The running transcript of one item |
| `answer_delivery.py` | How a committed answer is shown |
| `summarise.py` | "Summarise this", on demand |

## Data for the web UI's pages

| File | What it gathers |
|---|---|
| `record_page.py` | One lesson's page |
| `library_page.py` | The lessons list |
| `inbox_page.py` | One inbox item's page |
| `decision_page.py` | The decisions pages |
| `health_page.py` | The health page |
| `page_slice.py` | One bounded page of a long list |

## Model calls

| File or folder | What it does |
|---|---|
| `invocation/` | The one door for starting a model session. **Has a README.** |
| `invocation_sdk/` | Carries a session out with the Claude Agent SDK. **Has a README.** |
| `sdksession/` | One SDK session from start to finish, shared with the web UI. **Has a README.** |
| `accounts/` | Which account answers a one-turn call, and monthly limits. **Has a README.** |
| `usage/` | The record of what every call used. **Has a README.** |
| `provider.py` | Settings for running through Amazon Bedrock |
| `brief_file.py` | A session's standing instructions, as a file |
| `reader_prompt.py` | The fixed opening and headings of the occasions reader's message, shared with account trials |
| `prompt_platform.py` | Says whether agents are sent the Windows wording of their instructions |

## Finding lessons

| File or folder | What it does |
|---|---|
| `index/` | Search over lessons by words and by meaning. **Has a README.** |
| `select.py` | `self-learn select`: the lessons that fit a task, for another tool |

## The command line, health checks and shared helpers

| File or folder | What it does |
|---|---|
| `cli.py` | Every `self-learn` command and its arguments |
| `selfcheck.py` | `self-learn --selftest` and the `doctor` checks |
| `os_fit.py` | What is switched off on this machine because of its operating system |
| `primitives/` | Atomic writes, locks, running programs, timestamps. **Has a README.** |
| `_package_data.py` | Where the package's non-Python files are |

## Windows

self-learn runs natively on Windows 11. These files hold what differs
there; `docs/windows.md` has the full comparison.

| File | What it does |
|---|---|
| `install_windows.py` | The installer, doing what `install.sh` does on Linux |
| `_serve_windows.py`, `supervisor_launcher.py` | The background service, and the small program that keeps it running |
| `_windows_integration.py` | What the ledger commands need on Windows that Linux does not |
| `attention_windows.py`, `notify_desktop.py`, `stop_request.py` | The inbox commands, desktop notifications, and stopping a running answer |
| `prompts_windows.py`, `powershell_spelling.py` | The Windows wording of agents' instructions, and guards that only know a command's Unix spelling |
| `_premises_windows.py`, `_ask_probe_windows.py`, `_desktop_windows.py` | Windows halves of a premise check, the ask agent's probe, and the desktop health rows |
