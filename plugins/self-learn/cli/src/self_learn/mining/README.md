# The miner (`mining/`)

The miner reads your Claude Code sessions and writes down what is worth
keeping from them: a correction you made, a preference you stated, a trap
that will come up again. Everything it finds becomes a **pending** lesson.
It never decides where a lesson goes; that is the steward's job.

This folder holds the part that talks to the model and checks its answer.
The part that picks sessions, keeps the bookmarks and writes lessons into
the ledger is `../miner.py`.

## How a night's reading works

1. `../miner.py` lists the sessions with new text since the last run and
   leaves out the ones it must never read (self-learn's own sessions,
   scheduled jobs, sessions you listed in `miner.skip_sessions`).
2. Each session gets **one model call**, the first alone and then four at
   a time. A very long session is split into parts, one call per part.
3. The call is not handed the whole session. It gets an **outline**
   (`spine.py`): everything you typed, in full, and agents' messages
   shortened. Tool calls and their results are left out of the outline,
   with a count of what is hidden.
4. The model opens the parts it wants to read in full through three
   read-only tools (`tools.py`). An opened page shows agents' messages
   whole, shell commands cut short, file edits as a path only, and a
   tool's result as its first and last line.
5. Code checks every item of the answer (`check.py`) before anything is
   kept: the quote must be in the session, the moment must not have been
   judged on an earlier night, and a "correction" must rest on something
   you actually typed. Anything that looks like a secret is blanked.
6. The checked answer is saved to disk (`waiting.py`) before any of it is
   written to the ledger, so a crash never costs a second model call.

If the model did not open every part it was required to, it is asked once
more the same night for only those parts, then on later nights, and the
parts are given up after three nights.

## What one session may produce

Up to 10 new lessons, 20 sightings of lessons that already exist, 8 checks
of placed rules and 3 pieces of unfinished work (`contract.py`). Fewer
actually land: at most 2 new lessons per session and 15 per run are
written, and the rest wait, already checked, for a later night.

Unfinished work is not a lesson. `tasks.py` holds each item for two days,
checks whether it was finished or written down since, and files what is
still open as an idea in the znote tracker (`tracker.py`).

## Files

| File | What it does |
|---|---|
| `engine.py` | Runs the calls: one per session or part, the retry, the second look at unopened pages, the spending guard |
| `spine.py` | Builds the outline the model is given, and splits a session that is too long |
| `tools.py` | The three read-only tools the model uses to open a part of the session or search a helper agent's log |
| `contract.py` | The shape the model's answer must have, and the limits on it |
| `check.py` | Checks each item of the answer and drops the ones that fail, with the reason |
| `waiting.py` | Saves a checked answer on disk until it has been written to the ledger |
| `uuids.py` | Remembers which moments have already been judged, so a copied session is not judged twice |
| `flags.py` | Finds places where an already placed rule may have applied |
| `sources.py` | Tracks transcript sources that could not be read, run after run |
| `tasks.py` | Unfinished work: holding, checking, filing |
| `tracker.py` | How the unfinished-work filer reaches the znote tracker |
| `discovery.py` | Finds Claude Code's session files on native Windows |

## Settings that steer it

`miner.enabled` is the off switch. `miner.schedule_time` sets when it
runs (03:30 by default). `miner.parallel`, `miner.max_sessions_per_run`,
`miner.spine_tokens` and `miner.read_tokens` size the reading.
`miner.cap_per_session`, `miner.cap_max` and `miner.pending_gate` limit
how much lands; at 25 pending lessons the miner waits for the steward to
shrink the queue. `miner.max_run_usd` stops a run that is spending too
much. `miner.tasks_enabled` and `miner.tasks_per_night` govern unfinished
work. `self-learn doctor settings` shows each with its current value.

## Where the design is written down

`docs/specs/self-learn/12-transcript-miner.md`, §13 for the reading and
§14 for unfinished work. The written method the model follows is
`plugins/self-learn/skills/self-learn/references/miner-method.md`.
