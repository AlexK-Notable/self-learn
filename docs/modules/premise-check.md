# The premise check

A lesson is true when it is placed. Six months later the file it
mentions may have moved, the setting it relies on may have a new
default, or you may have written the same thing by hand somewhere else.
The premise check is how self-learn notices. It looks again, every day,
at what each placed lesson rests on.

It asks no model for a judgement and decides nothing. When it finds that
something has changed, it hands the lesson to the steward, which decides
that night. The check never removes or rewrites a lesson.

Code: `plugins/self-learn/cli/src/self_learn/premises.py` (what a lesson
rests on and the checks that look again), `premise_sweep.py` (the daily
run) and `premise_tool.py` (a read-only tool that lets the steward run
one check itself).

## What it compares

**Recorded premises.** When the steward places a lesson it writes down
up to four facts the lesson depends on. Up to three of them carry an
automatic, read-only check: a line in a file, a setting, a package's
version, a property of a service, or another entry in the ledger. Each
day the check reads today's value and compares it with the recorded one.

**The placement itself**, which code works out without anything being
recorded:

- Is the file the lesson was written into still loaded by sessions?
- May self-learn still write there?
- Has someone edited self-learn's section of the file by hand?
- Is the file every session loads over its word budget?
- Does something you wrote by hand now say the same thing? This is a
  comparison of words. When the lesson index holds embeddings and a
  Gemini key is present, the text you added is also sent to Google's
  embedding model, to compare it with the placed lessons by meaning.
- Does a newer lesson contradict it?

## What happens to a difference

| What the check saw | What happens |
|---|---|
| Nothing changed | Nothing |
| A change, seen once | It waits. A change has to show on two daily checks before it counts |
| A change, seen twice | The lesson goes to the steward the same night |
| The premise is marked as one whose changes do not matter | Code records the new value and moves on |
| The check itself could not run | It never counts as a change. Three failures in a row mean the check is broken, and the steward is asked to fix or drop it |

A lesson whose premises were decided less than seven days ago is left
alone for most kinds of change, so a decision is not reopened the day
after it was made.

## What the steward can then do

Keep the lesson and record the new value, correct its wording, move it
somewhere else, or retire it. If it cannot tell, it parks the lesson for
the overseer.

## Other jobs it feeds

A placed lesson with no premises written down yet goes to the steward a
few at a time until all have them (`premises.backfill_per_night`), and a
lesson nobody has looked at for a long time is brought back for review
(`premises.rotation_days`).

`self-learn premises check` runs every check now, read-only, and prints
each premise with its recorded value, today's value and the verdict.

## Settings that steer it

`premises.enabled` (ships on), `premises.changed_per_night` and
`premises.backfill_per_night` (10 each), `premises.rotation_days` (90;
0 turns the review rotation off) and `premises.rotation_per_night`.

## Where the design is written down

Decision S-104 in `docs/specs/self-learn/03-decisions.md`, and the
steward's method,
`plugins/self-learn/skills/self-learn/references/steward-method.md`,
for what the steward does with each kind of change.
