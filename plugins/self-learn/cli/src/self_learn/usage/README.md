# What the model work uses (`usage/`)

Every model call self-learn makes is written down here: which job made
it, which step of the job, which account and model answered, how many
tokens it took and what it cost. The record answers "what did last night
cost, and where did it go".

## Where the record lives

One SQLite file in the ledger's folder, `.usage/usage.sqlite3`
(`db.py`). It is kept beside the ledger, not in the cache, so your
backups reach it and clearing the cache does not lose it. Git ignores
the folder. Nothing in it can be made again, so it is never edited or
deleted by hand.

Recording a call must never hold a job up or make it fail. A save makes
one short attempt. A row that cannot be saved waits in a file of its own
beside the database and is added later; one that cannot even wait is
counted, and the count is recorded as a gap, so a hole in the record is
visible as a hole.

## How a call gets its label

A job opens a **run** and names the **step** each call belongs to
(`context.py`), for example the occasions reader's read or the steward's
session. The recorder (`record.py`) turns what the job and Claude Code
report into rows of runs and calls. `shape.py` says what each column may
hold, and `schema.py` holds the tables, version by version.

## Files

| File | What it does |
|---|---|
| `context.py` | Names the run and the step a call belongs to; saves nothing itself |
| `record.py` | Builds the rows of runs and calls |
| `db.py` | The database file: making it, saving to it, and what happens when a save cannot be done |
| `schema.py` | The tables, version by version |
| `shape.py` | What each column may hold |
| `limits.py` | Where a run stood against a limit on model use |
| `report.py` | `self-learn usage status` and `self-learn doctor usage` |
| `imports.py` | The one-time import of what older journals recorded before this database existed |

## Commands

- `self-learn usage status` says whether the database is being filled and
  what is missing, and adds any rows that were waiting.
- `self-learn doctor usage` reads the same without adding anything.
- `self-learn usage import` is run once on a ledger, after the services
  are running code that records. It calls no model.

## Where the design is written down

`docs/specs/self-learn/02-schema.md` §3a.21 (decision S-291).
