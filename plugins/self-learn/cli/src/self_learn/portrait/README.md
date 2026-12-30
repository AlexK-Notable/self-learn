# The model of you (`portrait/`)

The steward and the overseer make decisions on your behalf, so they need
some idea of how you decide. This module builds that idea on purpose: a
nightly job reads what you typed in your sessions and keeps a written
model of what you care about and how you choose.

It writes no lessons. Its output is the model the steward and the
overseer read before deciding (`view.py`) and the "You" section of the
web UI, where you can read the model, see what it rests on, and argue
with it.

It is a model of a person, not a set of rules. Every belief keeps the
words and the situation it came from and the times it did not hold, and
it gives way the moment you say something else.

## What the nightly run does

The job runs before the steward, so the night's decisions use what you
said that day (`job.py`). Each step saves what it finished; a step that
fails says why on your page and is tried again the next night.

1. **Read.** A model reads your typed turns together with what you were
   answering (`words.py`) and picks out the ones that show something
   about you (`reader.py`). Those are the **moments**, the evidence
   everything else rests on (`moments.py`).
2. **Guess.** Before learning from a decision you made, the job has a
   model predict it. The decision is first put into words without the
   answer (`framing.py`), then guessed (`foresight.py`). Right and wrong
   guesses are both kept, and a wrong one is examined (`misses.py`).
3. **Learn.** After enough new moments, a model rewrites the beliefs and
   the broader principles from all the evidence (`distil.py`), and says
   which principles each belief supports or limits (`links.py`).
4. **Put it in words.** A few dated findings are written for the top of
   your page. One session writes them, a second judges single moments
   against each sentence without knowing what the sentence is for, code
   fills in every number, date and quotation, and a third holds the
   finished text against the evidence (`findings_write.py`,
   `findings.py`).

## What you can do with it

On your page you can talk a finding or the whole model through
(`discuss.py`). Each reply may move a **draft** of the changes, and a
separate call predicts what agents would do differently under that
draft. Nothing changes until you apply the draft, and what you apply no
job may change back. You can also see a case argued against something
you settled (`challenge.py`).

The commands that change the model on your word (`user-model answer`,
`tell`, `restore`, `discuss` and the like) are yours alone and refuse to
run from an agent's shell.

## Files

| File | What it does |
|---|---|
| `job.py` | The nightly run |
| `words.py` | What you typed, oldest first, with what you were answering |
| `reader.py` | The reading: which of your turns show something about you |
| `moments.py` | The store of moments (`user-moments.jsonl` in the ledger), added to and never rewritten |
| `framing.py` | States what had to be decided, without having seen the answer |
| `foresight.py` | Guesses the decision before learning from it |
| `misses.py` | What came of each guess, and of each decision that was later reversed |
| `distil.py` | Turns the evidence into beliefs and principles |
| `links.py` | Which principles each belief supports or limits |
| `places.py` | The order the principles are shown in |
| `fit.py` | What each belief looks like in practice, and which evidence shows it |
| `outcomes.py` | What became of decisions that were made from beliefs about you |
| `decided.py` | Says in a sentence what a decision was about and what was decided |
| `findings.py`, `findings_types.py` | The dated findings and their store (`user-findings.jsonl`) |
| `findings_write.py` | Writes the findings and has them checked |
| `discuss.py` | Talking the model through, with a draft you apply or drop |
| `challenge.py` | Arguing against something you settled |
| `voice.py` | Wording that speaks to you, not about you |
| `page.py` | What your page shows and what you can do there |
| `view.py` | The model as the steward and the overseer read it |
| `call.py` | One model answer for these jobs, sent through the accounts |

The model itself is one file in the ledger, `user-model.md`, handled by
`../user_model.py`. No entry in it is ever deleted or edited into a
different claim: a belief that stops holding is marked as lapsed, with
the date and the cause.

## Settings that steer it

`user_model.enabled` is the switch (ships on). The `user_model.*`
settings size each step: how many stretches of conversation are read in
a night, how many decisions are predicted, how often the model is
rewritten, and how many calls the findings may use. `models.user_reader`
and `models.user_distiller` choose the models.

## Where the design is written down

`docs/specs/self-learn/02-schema.md` §3a.4 (the model's file), §3a.14
(the nightly learning), §3a.15 (conversations), §3a.16 (challenges),
§3a.19 (principles) and §3a.20 (findings).
