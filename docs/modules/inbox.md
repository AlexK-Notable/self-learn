# The inbox

The inbox is the one place self-learn reaches you. Everything the
background jobs want you to see is an item in it: something only you can
do, or something that was decided for you and that you can look at and
undo. The code calls this "attention", and the command is `self-learn
attention`.

Code: `plugins/self-learn/cli/src/self_learn/attention.py` (the items),
`attention_packet.py` (everything known about one item),
`attention_answers.py` (what your answer does) and `ask.py` (the agent
you can question about an item).

## Three classes of item

| Class | Meaning | Examples |
|---|---|---|
| **Needs you** | Only you can supply it | The Claude login expired; a job would spend money; the background service is broken past its own repair; a project refused a commit; two of your statements conflict |
| **Decided for you** | self-learn acted. Look when you like, undo where an undo exists | A steward or overseer run; a lesson added to a file every session loads; a hook switched on; a skill written; a project registered |
| **Silent** | Machinery. Never shown | |

An **approved** item is a needs-you change you have said yes to that has
not been carried out yet.

Code sorts every fixed kind of event from one table (`KINDS` in
`attention.py`). The overseer sorts its own questions and gives its
reason. If you mark an item "didn't need me", that kind moves to another
class from then on (the `attention.class.<kind>` settings).

Reading the inbox only reads files. It runs no model, makes no git call
and does not change the ledger.

## What you see for one item

`attention_packet.py` gathers it: the question in plain words, why it
needs you, what happens in the meantime, the recommendation and the
alternatives, the plan an agent would follow, and the evidence in place.
The evidence is the lessons involved, your own statements with the
conversation around them, the decisions, the report and the files.

## Asking about an item

Each item has an "ask about this" box. A question starts a short Claude
Code session that can read the item's material and cannot write
anything. It can draft a reply for you; it cannot answer for you.

It runs only on your Claude subscription and refuses to start if the
session would bill money. A message containing a secret is refused
before anything is saved or sent. An agent's shell cannot use the ask
box, because a question is recorded as your typing.

## What an answer does

- **Words you type** are recorded as your statement, with the line they
  were typed on.
- **A click on an option**, or a draft the agent wrote that you send, is
  recorded as a choice. It is never recorded as your words.
- Only a click on an option marked as approval approves a plan.
- **An approved plan** is carried out by a Claude Code session in a
  terminal you can see. It is never started from an agent's shell, and
  never when the session would bill money. "Stop it" ends that session
  so you can change your answer.
- **Undo** reverses a decided item in one step, where an undo exists.
- **Restart self-learn**, on an item saying the background service is
  broken, restarts that service only.

Nothing an agent's shell records may read as your own act. An agent
relaying your words has to cite the transcript line where you typed
them.

## In the web UI

The inbox is a page of the web UI, and the tray icon shows when
something needs you. Both read the same `self-learn attention --json`
document.

## Where the design is written down

`docs/specs/self-learn/13-hosting-and-separation.md` §7.6 (approved work
runs in a terminal you open) and §7.7 (the tray), and
`02-schema.md` §3a.3 for how your statements are stored.
