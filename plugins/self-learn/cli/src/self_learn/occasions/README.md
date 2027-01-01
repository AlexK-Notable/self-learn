# Finding out whether placed lessons are used (`occasions/`)

Once a lesson has been placed in a file that agents load, the open
question is whether it does anything. This job reads agents' work and
looks for **occasions**: moments where a placed lesson's situation came
up. For each one it records whether the agent followed the lesson,
ignored it, or ran into the trouble the lesson warns about.

It is a different question from the miner's. The miner asks "is there
something new to learn here". This job asks "did something we already
taught come up, and did it help".

## What happens in one run

The job runs once a night, after the miner (`job.py`).

1. **Cut.** Finished sessions from the last 30 days are cut into pieces
   of about 3,600 characters, with secrets blanked (`pieces.py`). No
   model is involved.
2. **Choose.** Every new piece is due to be read, whether it comes from
   a session you typed in, a worker or a subagent. A piece nobody read
   within seven days is given up (`reader.py`).
3. **Read.** A model reads the due pieces, 40 to a call and at most 45
   calls a night, and reports each moment a lesson applied, with the
   line it is quoting (`reader.py`). On a night with more pieces than
   those calls can read, pieces from sessions you typed in go first,
   then the others in order of how well their words match the placed
   lessons, and the rest waits for the next night. The nightly reader
   ships switched off.
4. **Search.** About once a week, for each lesson with no recorded
   moment in 30 days, code picks the five likeliest pieces, including
   ones the reader never got to, and a model judges them (`search.py`).
5. **Look again.** A report that a lesson was ignored, that trouble
   happened, or that the result is unclear goes to a second model call,
   which sees the cited line taken fresh from the session and is not
   told who found it (`checker.py`). "Followed" needs no second look.
6. **Record.** What survives is written to the ledger's telemetry
   (`land.py`).

Code, not the model, works out whether the lesson had been in front of
the agent at that moment (`presence.py`).

## The short list of lessons

By default the reader weighs every lesson that could apply to a piece.
You can give self-learn a program that ranks those lessons first, so
that the reader weighs only the likeliest ones for each piece. No such
program comes with self-learn. The setting `occasions.shortlist_command`
names yours, and it ships empty, which leaves this step off.

With a command set, the nightly run does two things before it reads:

- **Questions.** The program compares a piece with a short yes/no
  question about each lesson, such as "Is the agent preparing to delete
  a shared calendar?". A model writes one for each placed lesson, and a
  new one when the lesson is reworded (`questions.py`). When an update
  to self-learn changes the instructions for writing questions, the
  existing ones are rewritten too, a few batches a night, and each old
  question stays in use until its replacement is ready. A lesson whose
  question came back unusable three times is not asked about again until
  its wording changes. Nothing is ranked until 90% of the other lessons
  have a question.
- **Ranking.** self-learn runs the program once, without a shell, and
  adds the paths of two JSON files to the command: the request, and the
  file to write the answer to (`shortlist.py`). The request holds the
  night's pieces and the questions, so the program sees text from your
  private sessions. Each piece starts with the name of the folder the
  agent was working in and says whether that was a main agent, a worker
  or a subagent. Name only a program you trust, by its full path. The
  design document named at the end of this page describes both files.

The reader is then told, for each piece, to weigh the 20 lessons ranked
highest and any lesson that has no question yet. A piece without a
complete ranking is read with every lesson, so a program that fails or
runs out of time never stops the reading. A program that cannot run that
night can say so by ending with exit status 75.

To show whether short lists help, about 20 of every 100 ranked pieces
are still read with every lesson. `self-learn occasions status` compares
the two groups over the last 30 days: how many moments were recorded per
100 pieces, how many findings the second look confirmed or called
mistaken, and how many reports were about a lesson outside the short
list. You can set the share to 100 to try a program out without hiding
any lesson from the reader. Pieces from such a night have no short-list
pieces to be compared with, so the status reports them separately and
leaves them out of both groups.

A reading you start by hand (`self-learn occasions read`) always uses
every lesson.

## What the occasions add up to

`states.py` sums a lesson's occasions into one state. Two kinds of state
send the lesson somewhere:

- Trouble happened while the agent did not have the lesson; or the agent
  had it and, in two or more sessions, ignored it or ran into the
  trouble anyway; or the lesson's hook stayed silent when its moment
  came. The lesson goes to the steward that night, to move, reword or
  turn into a hook.
- The situation came up five or more times, in three or more sessions,
  the agent never had the lesson, and no trouble followed. The lesson
  goes to the overseer, to weigh retiring it. A moment whose result is
  unclear does not count towards the five times or the three sessions.

A lesson that simply never came up is reported as "not needed" only when
enough of the work was read to say so, and that is never by itself a
reason to act.

## Files

| File | What it does |
|---|---|
| `job.py` | The nightly run, step by step |
| `pieces.py` | Cuts sessions into pieces and leaves out self-learn's own sessions |
| `questions.py` | Writes short-list questions and refreshes them in batches while keeping the last usable wording |
| `reader.py` | Marks new pieces as due, gives up the ones that waited too long, and runs the nightly reader |
| `shortlist.py` | Adds project and role context for the ranking program and compares short lists with reading every lesson |
| `search.py` | The weekly search for lessons that went quiet |
| `checker.py` | The second look at reports of trouble or an unclear result |
| `answers.py` | Holds a model's answer against the work it was shown, and drops what does not match |
| `presence.py` | Whether the agent had already been shown the lesson |
| `land.py` | Writes the findings that are ready into the ledger |
| `states.py` | What a lesson's occasions say about it |
| `store.py` | The job's private working data, kept in the cache and rebuildable |
| `call.py` | One model answer without tools, sent through the accounts |
| `spend.py` | The month's embedding charges |

## Settings that steer it

`occasions.reader_enabled` (ships off) and `occasions.search_enabled`
(ships on) are the two switches. `occasions.calls_per_night` limits the
reader (45 by default) and `occasions.wait_days` is how long a due piece
waits before it is given up (7). `occasions.route` and the `accounts.*`
settings decide which account pays for the calls, and
`occasions.embed_monthly_usd` limits what the weekly search spends on
embeddings.

For the short list, `occasions.shortlist_command` is the program to run
(empty by default). `occasions.shortlist_keep` is how many ranked
lessons to keep for a piece (20), `occasions.shortlist_secs` how long to
wait for the program in a night (7,200 seconds),
`occasions.shortlist_hold_back` how many pieces in 100 to read with
every lesson for comparison (20; 0 turns the comparison off, and 100
hides no lesson from the reader), and
`occasions.question_calls` how many calls a night may write questions
(4, each for up to 24 lessons).

## Where the design is written down

`docs/specs/self-learn/12-transcript-miner.md` §15 (the reader, its
short list and the second look) and §16 (the weekly search);
`docs/specs/self-learn/02-schema.md` §3a.10b for the states. The method
the reader follows is
`plugins/self-learn/skills/self-learn/references/occasions-method.md`.
