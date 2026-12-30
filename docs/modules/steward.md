# The steward

The steward is the nightly job that decides what happens to each lesson.
The miner and `self-learn teach` only write lessons down; nothing reaches
a file that agents load until the steward has placed it there. It decides
alone and does not ask you. What it cannot or should not settle by
itself becomes a question for the weekly overseer.

It ships switched off (`steward.enabled`). With it off, lessons stay
pending and you decide them yourself.

Code: `plugins/self-learn/cli/src/self_learn/steward.py` (the run),
`steward_inputs.py` (what it is given to read), `steward_prompt.py` (the
text of each session) and `cases.py` (the store of decisions).

## When it runs

Once a night, after the miner has finished, or three hours after the
miner was due whatever happened to it. It never runs twice within twelve
hours (`steward.cooldown_secs`), and only when something is waiting.

## What counts as waiting

Six kinds of input, taken in this order. A lesson is in at most one of
them per run.

1. **An earlier decision with new information.** You answered a
   question, overturned something, or a fact the decision relied on
   changed.
2. **A pending lesson**, oldest first, including a deferred one whose
   date has come.
3. **A placed lesson that seems not to be working.** The occasions job
   found it in the wrong place, too weak, or behind a hook that stayed
   silent.
4. **A placed lesson whose premise changed**, found by the daily premise
   check.
5. **A placed lesson with no premises written down yet.**
6. **A placed lesson nobody has looked at for 90 days.**

Any lesson the overseer is holding is skipped.

## How it works through them

The waiting lessons are grouped, at most ten to a group and at most five
unrelated ones together (`steward.packet_size`). Each group is one
working session: a Claude Code session that can read and search files
and write its own working files, with no shell and no web access.

For each lesson the session is given the lesson itself, its evidence
with every quote checked against the original session and shown in
context, the five existing lessons closest to it, and why the group was
put together. For the session as a whole it gets its written method,
facts about this machine, the model of you, and the questions currently
waiting for the overseer.

## What it can decide

For a pending lesson:

- **Place it**: in a file every session loads (`CLAUDE.md`), in a rule
  file that loads only for matching paths, in a skill, or as a hook. A
  file every session loads needs three things shown in writing: the
  lesson applies everywhere, missing it costs more than carrying it, and
  no cheaper place works.
- **Reject** it, or **defer** it to a date.
- **Retire** it because something already loaded covers it, or mark it
  replaced by another lesson.
- **Reword** it, **merge** it with lessons that say the same thing, or
  **move** it to another project or skill.
- **Park** it for the overseer.

For a placed lesson it can confirm or dismiss a report that the lesson
was broken, move or reword it, and keep, correct or retire it when a
premise changed. It cannot merge placed lessons, create a skill, or
touch a lesson the overseer holds.

## How a decision takes effect

The steward changes nothing itself. For each decision it writes a
**case** (the question, the evidence, its reasoning) and a **sheet**
(the list of changes). Code checks both and gives the model one turn to
repair what fails. Then code applies the sheet under the ledger's lock.

If a file is busy or git is in the way, the same decision is retried for
up to seven days without another model call. A decision the ledger
refuses on its merits goes back once to be decided afresh. Three failed
attempts on a lesson park it for the overseer.

## Settings that steer it

`steward.enabled`, `steward.cooldown_secs`, `steward.packet_size`,
`steward.turns_per_lesson`, `steward.timeout_secs`, and `models.steward`
for the model. `runs.attempt_cap` is the three-attempt limit.
`always_loaded.user_word_budget` is the word budget of your own
`CLAUDE.md`.

## Where the design is written down

The method the steward follows is
`plugins/self-learn/skills/self-learn/references/steward-method.md`.
The design is in `docs/specs/self-learn/02-schema.md` §3a.2 (cases) and
§3a.8 (what it reads), and in `13-hosting-and-separation.md` §5 for when
it runs.
