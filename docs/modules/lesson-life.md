# The life of a lesson

A lesson is one file in the ledger: a few machine-readable fields at the
top and the lesson's text below. This page follows that file from the
moment it is written down to the moment it is loaded by agents, replaced
or thrown away, and says which code moves it.

Code: `plugins/self-learn/cli/src/self_learn/records.py` (the file and
what may change in it), `verbs.py` (each action a person or agent can
take on a lesson), `ledger_ops.py` (the file moves behind those actions,
and the queue), `batch.py` (many actions applied in one run) and
`gates.py` (the table that turns a proposal's answers into a
destination).

## The five states

| State | What it means |
|---|---|
| **pending** | Written down, not decided. This is the queue |
| **deferred** | Still undecided, set aside until a date. It rejoins the queue when the date comes |
| **routed** | Placed: its text is in a file that agents load, or behind a hook |
| **rejected** | Decided against. Kept in the ledger, loaded nowhere |
| **superseded** | No longer in force, either because another lesson replaced it or because guidance loaded elsewhere already covers it |

The list is `STATUSES` in `records.py`. Whether a lesson is in the queue
is worked out from its state and its deferral date each time
(`ledger_ops.queue`), never stored.

## How a lesson gets in

`self-learn teach` writes one from a live conversation. The nightly
miner writes them from finished sessions. Both produce a pending lesson
with its evidence: the quote that shows it happened and the session it
came from.

## What can happen to it

| Action | Effect |
|---|---|
| `route` | Places the lesson and marks it routed |
| `reject` | Marks it rejected |
| `defer` | Sets it aside until a date |
| `retire` | Marks it superseded because something already loaded covers it, and records what |
| `supersede` | Marks it superseded by another lesson. Shown as "replaced" |
| `revise` | Rewords it |
| `rehome`, `rescope` | Moves it to another project, or between "every session" and one skill |
| `recompile` | Writes a target file again from the ledger |

A lesson can be placed in a skill's own file, in a `CLAUDE.md` (the
committed one, the local one, or a rule file that loads only for
matching paths), in a reference file, in a new skill, or as a hook. The
steward takes these actions on its own each night; the same commands are
there for a person.

## What may change, and when

While a lesson is pending or deferred it is a draft, and its text can be
edited freely. Once it is routed, rejected or superseded its substance
is frozen: the text, the type, the source and the creation time cannot
be changed in place. Changing what a placed lesson says means replacing
it or revising it through the command, which leaves a record.

Evidence can only be added to, in any state. Where the lesson is filed,
its routing details and its premises stay changeable throughout.

## What one action does, in order

Every action that changes the ledger follows the same sequence
(`verbs.py`):

1. Every file it will rewrite is scanned for secrets. A hit refuses the
   action and nothing is written.
2. The background sync of registered projects is paused.
3. The target is checked before anything is committed: the project must
   be registered, and the target file must not hold someone else's
   uncommitted changes. A refusal here leaves the lesson pending.
4. The ledger change is committed, staging only the files that changed.
5. The target file is written from the ledger's new state and, in a
   project registered in git mode, committed there.
6. Both are pushed, unless told not to.

The ledger is the truth. If step 5 fails, the lesson is still correctly
recorded and the target file is out of date; `self-learn recompile`
writes it again. Nothing is rolled back.

## Many decisions at once

`self-learn batch` applies a sheet of decisions in one locked run. It
calls the same functions as the single commands, skips an item that is
already applied, stops at the first failure of the ledger itself, and
pushes once at the end. The steward and the overseer apply their
decisions this way.

## Where the design is written down

`docs/specs/self-learn/02-schema.md` §1 (the lesson file), §2 (the rules
for each field) and §3 (where files are stored), and
`13-hosting-and-separation.md` §4 for placing lessons across projects.
