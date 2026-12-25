---
description: Capture a durable lesson from this session into the self-learn ledger, silently (no offer, no confirmation; one record per lesson).
argument-hint: [what to capture, e.g. "the .storage gotcha" | --skill <name> | --project | --user]
---

Capture a lesson from the **current conversation** into the self-learn
ledger. You watched the failure happen — you hold the transcript, the
error, and the session id — so *you* compose the record; the CLI is only
the substrate you call. You compose and capture; the `self-learn` CLI
scans, writes, and (only if the user's words already named a destination)
routes. Nothing here edits canon, records, or git directly.

Capture is silent (the user, 2026-10-31: "capturing a lesson should happen
quietly in the background"): compose and capture with `self-learn teach`;
report the id in one line only if the user is mid-conversation about it.
No offer before, no echo of the wording, no confirmation round after. The
capture lands pending, and the steward decides its placement the same
night; the user sees every decision in the inbox and can overturn it.

$ARGUMENTS may name the lesson to capture, or a scope flag to pass
through. If it is empty, find the lesson yourself in step 1.

Before capture, read `~/.claude/skills/self-learn/SKILL.local.md` if present.
On Windows use the deployed skill under `$env:CLAUDE_CONFIG_DIR` when set.
Report any error reading an existing file.

## 1. Identify the durable lesson

Scan the recent conversation for the thing worth keeping: a **correction**
the user made to your behavior, a **standing preference** they stated, or
a **gotcha** that will recur. Durable means it changes how future sessions
should work — a one-off task instruction is not a lesson; say so and stop
rather than capture noise.

**One lesson per record.** If the conversation holds two distinct lessons,
compose two records and make two CLI calls — never cram them into one.

## 2. Compose the record, in the record's own voice

Write for the future session that will load this, not as meta-commentary
about this conversation ("Stop the HA container first", not "the user said
to stop the container").

- **Type** — `behavior` (a rule about doing) or `knowledge` (a fact).
  - behavior → compose **Trigger** (the firing condition, written so a
    model recognizes the moment: concrete paths, commands, situations) +
    **Instruction** (what to do, carrying the *why*). Pick `--kind`:
    `anti-pattern` (a mistake to prevent), `surface-rule` (a rule about a
    specific surface — the default), or `reasoning-pattern`.
  - knowledge → compose **Fact**.
  - Either type may also carry a **Context** (`--context`): the background,
    kept in the record and never loaded.
- **Scope** — `--skill <name>` if the lesson belongs to a skill that was
  active or under discussion; `--project` for this repo; `--user` only
  for genuinely universal conduct. Prefer the narrowest scope that still
  fires. Honor a scope given in $ARGUMENTS.
- **Evidence** — the best *short* quote from the transcript that proves
  the sighting (the shortest span that does — never a transcript dump,
  never anything that could contain a secret), plus the current session
  id. Pass them as `--quote` + `--session` (they go together; if you do
  not know the session id, omit both and fold the evidence into the
  Context text instead — never into the loaded Trigger, Instruction or Fact).
- **Supersession** — if this lesson *corrects* an already-routed record
  you know of, add `--supersedes <lrn-id>`.
- **Capture-time grounding (11 §3 — infer, don't interrogate).** You hold
  the transcript, so INFER these from it and pass them — never ask the
  user about them (that would break ambient capture, E-3):
  - `--verified [--verified-how "…"]` — was the lesson actually repro'd or
    tested in this session, and how?
  - `--incident-cost "…"` — what the incident cost, in human terms
    ("an evening", "two failed deploys").
  - `--generality environment-specific|general-practice|uncertain` —
    environment quirk or general practice? Environment-specific lessons
    are the ones that measurably change behavior; say so honestly.
  - `--env component=version` (repeatable) — versions the lesson visibly
    depends on (the tool that misbehaved, the daemon's version if it came
    up). Only what the transcript actually shows; skip when unknown.
  All optional — a capture with none of them is still a good capture.

- **A user statement, separately from the lesson (S-65 — optional).**
  When something the user just said is itself worth keeping on
  record — a preference they expressed, a scope, an answer to a standing
  question the system has been carrying — pass `--statement "<verbatim
  words>"` (requires `--session`, the same transcript reference the
  lesson's evidence uses). The CLI finds the transcript row the user typed
  that holds those words (the latest one) and cites it itself: you pass
  the words and the session, never a line number, and a statement it
  cannot find in that session's transcript refuses the whole command
  before anything is written. It appends one line to the user-statement
  store after the lesson lands (the same line `statement add --verbatim …
  --ref transcript:<session>#L<n> --recorded-by agent` writes). It is
  recorded `recorded_by: agent` from your shell, because you captured it;
  the words are the user's because the CLI cites the line the user typed.
  It is completely separate from the lesson record itself: a statement is
  the user's own words on the record, not a lesson to route. It is never inferred or paraphrased — capture it only
  when you can quote it, and only the words actually said.

<!-- lesson-writing:begin (a copy of skills/self-learn/references/lesson-writing.md) -->
**Writing a lesson**

A lesson has two readers. The first is an agent in the middle of some other task, at the moment the lesson
fires. It reads only the loaded text: the Trigger and the Instruction (or the Fact). In a CLAUDE.md file that
text is read in every session, so every word costs something every time. The second reader is whoever
maintains the lesson later: the steward, the overseer, or the user. That reader sees the whole record.

The loaded text is the core of the lesson, not its background. Write it for the first reader. Keep what
changes what the agent does at that moment: the situation it is in, what to do, and the reason that stops the
rule being misapplied. If the agent is likely to try something that does not work, saying so belongs here too
("changing paths does not help"). Of each clause, ask: would an agent at this moment act differently without
it? If not, it belongs to the second reader.

Give the second reader everything else, and as much of it as you like: the background, the story of what
happened and what was tried, your fuller reasoning. That goes under `## Context`, or in a note attached to
the lesson. How the lesson was checked goes in `verified_how`; what the mistake cost in `incident_cost`; the
versions it depends on in `env`; the quote that proves it in the evidence. None of this is ever loaded, and
none of it is lost: whoever maintains the lesson reads it.

Short is a result, not a target. There is no word limit. A lesson that is a whole procedure, a format, or
several steps of judgment may need more words; then ask whether it belongs in a skill instead of a line. Each
of Trigger, Instruction and Fact is one line: a second line is not loaded.

Make the Trigger a situation the agent can recognise from inside it: name the file, the command, the error
text, what the user says. Do not start it with "When"; the line adds that word. Keep the user's own words
exactly when they are the point, and quote them; never put your paraphrase in quote marks.

A Context that reports what the user said says no more than the quote it rests on. Put the quote in, in
their words, and add beside it only what you can point to. Before you place a lesson, and whenever you
re-read one, compare each sentence of its Context that speaks for the user with the evidence quote; where
the sentence claims more than the quote says (a wider rule, a stronger word, a reason they did not give),
`revise` the Context down to the quote first. An overstated Context is how a narrow remark becomes a
standing rule nobody gave.

When you rewrite an existing lesson, account for every idea in the old text: still loaded, moved to Context
or a field, or dropped. A dropped idea needs a reason (wrong, out of date, or said by another lesson you name).
<!-- lesson-writing:end -->

## 3. Capture without asking

Do not show the composition to the user first and do not ask whether to
capture it: invocation is the approval, and the steward screens every
capture the same night. If the user is mid-conversation about this lesson,
report the record id in one line after the CLI prints it; otherwise say
nothing. If, while composing, you find the lesson is not durable after all,
drop it — that is your call, not a question for the user.

## 4. Call the CLI with structured flags

One lesson = one call:

```bash
self-learn teach --skill home-assistant \
  --type behavior --kind anti-pattern \
  --trigger "About to edit a .storage/*.json file while Home Assistant is running" \
  --instruction "Stop the HA container first — HA caches .storage in memory and rewrites it on shutdown, so a live edit is silently clobbered" \
  --quote "never edit .storage while HA is running" --session <session-id>
```

**On Windows:** under the PowerShell tool, write the call on one line, or
end each continued line with a backtick (`` ` ``): a trailing `\` does not
continue a PowerShell line. PowerShell expands `$` inside double quotes as
Bash does, so put text that contains a `$` in single quotes (a `'` inside
is written `''`).

(knowledge records: `--fact` instead of `--trigger` / `--instruction`; no
`--kind`. `--context "<background>"` goes with either type and is written
as the record's `## Context`; it is never loaded.)

The record lands in `pending/` and the steward decides it tonight — that
is the default and usually the right end state. **Add `--route --dest
<target>` in the same motion only when the destination is obvious** (e.g.
the user explicitly said "add that to the skill" → `--route --dest
skill-md`). `--route`
applies and commits immediately with no confirmation prompt — the
invocation *is* the approval, so only add it when the user's words already
approved the destination. `--dest` takes `skill-md | claude-md |
reference[:<file>]`. When in doubt, let it land pending.

## 5. Read the exit honestly

The COMPLETE contract — every code `teach` can return. The distinction
that matters in all of them: *was the record written, and is it safe?*

- **0** — created (or routed) **and committed**. Report the record id in
  one line only if the user is mid-conversation about it.
- **1** — a platform gate refused the operation (for example, an unavailable
  hook destination on Windows). Read the refusal before retrying.
- **2** — the argument parser rejected the flags, such as conflicting scopes
  or an invalid choice. Correct the invocation and retry. Nothing was written.
- **64** — the command rejected the inputs after argument parsing. Read its
  validation message, correct the inputs and retry. Nothing was written.
- **3** — the secret scan refused: something in the composed text (usually
  the quote) looks like a credential. Read the span the CLI printed (span +
  rule), then either **shorten/rephrase the quote** and retry, or re-run
  with `--redact` to store it with the span replaced.
  There is no bypass flag — that is deliberate.
- **4** — the analyst or route failed, including a route with an explicit
  `--dest`. The lesson was **captured to pending/ and committed**. Use
  `self-learn route <id>` after addressing the cause. Repeating teach
  would capture the lesson again.
- **5** — the ledger home is missing or is not a git repo. **Nothing was
  written.** The CLI names the home it tried; do not create it by hand and
  do not retry into a different one — show the user the message.
- **6** — a git operation failed **before anything was written** (usually:
  another producer — a worker or the miner — held the commit lock too
  long). The lock is taken before the record is created, so nothing is on
  disk and nothing is half-done: **re-run the same command** once the
  other producer finishes. The lesson is not lost, but it is not captured
  either — do not report it as captured. `reconcile` also returns 6 when
  it held back an invalid orphan and had nothing else to commit (8 when it
  committed the rest around it); there the repair is the one it prints,
  not a retry.
- **7** — the record **IS written but its commit FAILED** (a wedged git).
  This is NOT a success with a footnote: nothing else ever commits a
  capture (doc 13 H-5 — the ledger has no watcher and every other producer
  stages only its own paths), so a re-clone would destroy it. The CLI
  prints the repair; the short form is `self-learn reconcile`. Run it
  yourself; the lesson is *on disk but unpublished* until it succeeds.

Note **a failed PUSH is still 0/4** — the commit is kept, the CLI says so
loudly, and `self-learn push` republishes it. Only an uncommitted record
is a failure.

The distinction 6-vs-7 is the whole point: one integer per STATE, not per
cause. 6 and 7 are both "git failed"; they are different codes because
"nothing was written" and "the write landed, the commit did not" call for
opposite actions from you (retry vs. repair). 6 and 7 mean the same in
`/self-learn:review`; 3 and 4 do not (here a scan refusal and a route fallback, there a failed push and a rebase conflict), so read each surface's
own table.

Do not go beyond the capture: no editing of SKILL.md/CLAUDE.md, no git
commands, no routing decisions of your own. The steward decides the
capture tonight; `/self-learn:review` and the CLI verbs are there for
anyone who wants to step in sooner.
