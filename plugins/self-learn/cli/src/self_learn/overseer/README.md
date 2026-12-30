# The overseer (`overseer/`)

The steward decides lessons every night without asking anyone. The
overseer is the weekly check on that. Once a week it examines a sample of
the steward's decisions, settles everything the steward left open, looks
after the whole catalogue of lessons and the skills self-learn owns, and
asks you the few questions only you can answer.

It ships switched off (`overseer.enabled`).

## What one run does

A run is three model sessions (`run.py`).

1. **First look.** The overseer is shown every decision since its last
   run with the steward's own verdict hidden (`population.py`), plus
   hints about what has not been examined lately. It picks as many as it
   wants and writes what it would have decided.
2. **Skill search.** A separate session looks across all placed lessons
   for groups that belong together as a skill (`discovery.py`,
   `catalogue.py`).
3. **Second look.** Now it sees the steward's full reasoning for the
   decisions it picked, every case the steward parked, every lesson, the
   model of you, your answers to earlier questions and the health
   figures (`health.py`). It decides.

Each decision is a **case** (the question, the evidence, the reasoning)
with a **sheet** (the list of changes). Code checks both and applies the
sheet; the model never edits a lesson, a skill or a hook itself.

## What it can decide

- Whether each steward decision it examined stands.
- Each **parked** case: a decision the steward could not or should not
  make alone, such as a hook that might block legitimate work or a line
  in a file every session loads.
- A correction to an earlier decision, its own or the steward's, though
  never one you recorded yourself.
- Changes to the catalogue as a whole: shortening, merging, correcting.
- Building, changing, renaming or retiring a skill self-learn owns
  (`skills.py`), from the groups the skill search found.
- Switching a hook on, when `overseer.hook_activation` allows it.

It cannot reopen a lesson you rejected. It can write a corrected version
as a new pending lesson for the steward, or ask you.

## Questions to you

The overseer leaves two kinds of question in the inbox
(`conversation.py`). In the first kind it has already decided: it states
its default and acts on it, and if you answer differently later the
decision is looked at again. The second kind it will not decide for you:
a change to your computer, another repository's history, a conflict
between two things you said, money, or anything needing administrator
rights. It offers options with a recommendation, and nothing changes
until you answer.

## Files

| File | What it does |
|---|---|
| `run.py` | The weekly run: the three sessions, checking and applying the decisions, the report |
| `population.py` | The list of decisions shown at the first look, with the verdicts hidden |
| `health.py` | The figures on the state of the lesson catalogue that the second look reads |
| `discovery.py` | The skill search |
| `catalogue.py` | The catalogue of lessons and skills the skill search reads |
| `skills.py` | Building, changing and retiring the skills self-learn owns |
| `skill_work_requests.py` | Requests for work on a skill, and marking them settled |
| `formats.py` | The written formats and examples the overseer is given for its cases and sheets |
| `conversation.py` | Questions to you and what your answers do |
| `notify.py` | The one desktop notice still shown: the login needs renewing |
| `cli.py` | The `self-learn overseer` command |

## Settings that steer it

`overseer.enabled` is the switch. `overseer.hook_activation` allows hooks
to be switched on without you. `overseer.skill_discovery` and
`overseer.skill_writing` govern the skill search and whether skills are
actually written or only drafted. `overseer.max_model_calls` caps a run
(50; a run needs 3) and `overseer.timeout_secs` bounds one session.

## Where the design is written down

Decision S-66 in `docs/specs/self-learn/03-decisions.md`;
`docs/specs/self-learn/02-schema.md` §3a.2 for cases and §3 for the
skills workspace; `docs/specs/self-learn/13-hosting-and-separation.md`
§5 for when it runs and §7.4 for hooks.
