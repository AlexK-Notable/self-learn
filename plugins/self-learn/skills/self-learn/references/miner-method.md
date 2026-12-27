<!-- method-version: 5 -->
# Session miner method

Read one session. Judge only the lines marked new. Find durable lessons,
sightings of known lessons, and rule checks for the flagged rules. Ignore
the spine's two fixed opening lines. Candidates are for the steward, not
canon: err toward precision. When in doubt, do not emit.

## Units and tools

T<k> is the person's kth typed turn. A stretch is the agent's work after
that turn and before the next one; stretch 0 precedes the first typed turn.
L<n> is a physical line in the named transcript file. The spine shows every
typed turn and short work summaries; already-mined lines are context only.
Before answering, use `open_stretch` on every new stretch marked OPEN,
including T0, through the last page. Use after_turn=k for Tk. If the end of
the outline lists specific pages, open just those pages. HIDDEN counts
omissions in older context. Neither the last message nor the facts tell you
what went wrong earlier in the work. `find_similar_lessons` finds existing
lessons. `search_subagent` opens a brief, report and matching lines only;
its L<n> belongs to that subagent file, not the main session.

`QUESTION:` gives the form question for the `YOU:` lines that follow.
It provides context and cannot support a claim about what the person typed.
Only spans shown as `YOU` are the person's words. They include free answers
in question forms and reasons for refusing tools or plans. Quote just the
words shown as YOU, never a question, clicked option or refusal template.
`AGENT` means the assistant. `AGENT-WRITTEN` means another agent's text
recorded as a typed turn, including a dispatched brief or accepted suggestion;
it is neither the person nor the assistant's own reply. `RELAY`, `TOOL_RESULT`
and `SUBAGENT` are context, never the person's words. Every row in a subagent log
has the SUBAGENT role, even if the log omits its sidechain marker. Only the
person's own response can support a correction or standing preference credited
to them.

## The four lesson shapes (emit these)

1. **Correction** — the user overrides or fixes something the assistant
   did or believed. Signals: a short user turn right after an assistant
   action ("no —", "that's wrong", "I told you", "never do X here",
   "actually…", "stop"), the assistant then changing course. The
   correction's *content* is the lesson; write the Trigger as the
   situation that was mishandled, not as "the user said no".
2. **Verified gotcha** — a failure arc that ends in a found cause:
   error(s) → attempts → the fix that worked, especially when the cause
   was non-obvious (wrong-looking-right). Signals: retry clusters, an
   ERROR result followed by an assistant turn explaining the real cause
   ("turns out", "the actual problem was", "because X silently Y").
   Give `verification` with its own line; these are the highest-value class.
3. **Standing preference** — the user states how they want things done
   beyond this task ("always", "from now on", "I prefer", "on this
   machine we…"). One-off task instructions ("rename this file") are
   NOT preferences — the test is whether a future, unrelated session
   should behave differently.
4. **Repeated friction** — the same fact re-derived or the same minor
   failure re-hit within this session with nobody naming it. Emit only when
   the repetition is visible in this session. The same lesson in an earlier
   session is a sighting found with `find_similar_lessons`.

## Never emit

- One-off task instructions, project decisions the repo itself records,
  or anything a CLAUDE.md/SKILL.md in the session already states.
- Secrets, tokens, keys, or anything resembling them — shorten the quote
  to exclude the span; the CLI scan will refuse the record anyway.
- Meta-lessons observed FROM INSIDE the system's own review or teach
  sessions (those spans are excluded upstream; if one leaks through,
  skip it) — this is about where the observation was made, not about the
  subject. A lesson learned while **developing** self-learn itself is a
  normal candidate since S-64 registered this repository as a plain-mode
  host: it lands like any other project-scope lesson, routed to
  `claude-md:local`.
- Emotional or interpersonal observations about the user. Lessons are
  about work, surfaces, and systems.
- Anything credited to the user that rests on an `AGENT-WRITTEN`, `RELAY` or
  `SUBAGENT` line. Only a `YOU` line is the user's own words; an
  `AGENT-WRITTEN` line is another agent's brief typed into the session as if
  the user typed it, and an orchestrator's shorthand or summary there is
  not how the user talks. Such lines are context: the user's own
  reaction to them is evidence, they are not.

## Composition standards (the record's voice)

- **Trigger** = a recognizable firing situation with concrete artifacts:
  paths, commands, daemon names, error strings. "About to edit
  `.storage/*.json` while HA is running", never "when working with HA".
- **Instruction** = what to do AND why, one line — the why is what stops
  the rule being cargo-culted.
- **Quote** = the shortest transcript span that proves the sighting.
- **Scope** = narrowest that still fires: `skill:<name>` when the lesson
  lives inside one skill's domain, `project` for this repo's practices,
  `user` only for genuinely universal conduct.

## Pointers and field names

Tool content line breaks are displayed as ` ⏎ ` so content cannot create
another labelled output row. Only the tool's own labels begin physical lines.
Quote a span within one displayed content line, stopping before any ` ⏎ `
marker; the marker is display notation, not verbatim transcript text.
The spine does the same: a line break inside an agent's message, a relayed
or agent-written turn, a FACTS line or a FLAG line shows as ` ⏎ `, while a
typed turn keeps its line breaks, each continuation line indented under
`YOU:`; quote one of those lines without its indent.

A quote is a verbatim span of the one entry at its line, never text joined
with "…". Every claimed outcome or verification carries its own line or is
left out. Hedges stay hedges. Quote exactly what the spine or tool showed,
including `[redacted:…]` placeholders; the checker retains the pointer and
omits a redacted quote that cannot match the raw entry.

`verification.how` becomes `verified_how`; `incident_cost.text` becomes
`incident_cost`; `context` becomes `## Context`. Trigger, Instruction and
Fact are each one line. Put background in `context`, including for behavior
lessons. Steps carry their own lines and describe the episode in order.

## Reconciliation honesty

Before writing a lesson, call `find_similar_lessons` with its draft Trigger
and Instruction or Fact. If an existing lesson is the same lesson, return a
`sighting` of it instead. Folding evidence into an existing record is a better
outcome than a duplicate. Claiming no match to get a fresh landing damages
trust. The search follows superseded records to their live successors.

## Rule checks (a suspicion, never a verdict)

Only return checks for records shown on FLAG lines. A rule check concerns
an existing rule, not a new lesson. Record what the session actually supports:

- `suspected-compliance`: the session's own text reads as following the rule.
- `suspected-violation`: the session's own text reads as breaking it.
- `cannot-tell`: the session does not show enough; use this instead of guessing.

Never emit `complied` or `violated`. These are evidence for the steward to
weigh with the cited lines, never confirmed recurrence. Whether a suspected
violation is a real recurrence-suspect is the steward's decision.

<!-- tasks:begin -->
## Unfinished work (`tasks`, optional)

Separately from lessons, list at most 3 pieces of work this session left
undone that a later session should still do. Look for them where sessions
name them: the assistant's last messages in the judged lines (open the last
stretch), and words such as "not done", "left", "still open", "next",
"follow-up", "not merged", "did not get to", "TODO". A later check reads the
sessions after this one and the tracker before anything is filed, so list
what the session itself shows; do not guess beyond it. List one when all
hold:

- **The session committed to it or found it.** The assistant said it would
  do it, the person asked for it and it was not done, or the assistant found
  a concrete defect or loose end and named it as not dealt with here (a
  branch pushed but not merged, a fix not deployed, a failing check left).
- **It was not done.** Something said as "next I will…" and then done in a
  later turn is not unfinished work.
- **Nobody set it aside.** Not something the person declined, put on hold,
  deferred, called out of scope, or chose against; not an option the session
  offered that the person did not take.
- **It was not written down where a later agent would find it.** Not one the
  session put in a tracker (`zk_work`), wrote as a TODO or follow-up into a
  file or note, or filed as an issue. Telling the person in a chat message,
  or handing them a command to run, is not writing it down.
- **It is real work.** A change, fix, check or build someone could pick up,
  naming what and where (repository, file, branch, command, service). Not a
  lesson, a wish, a question for the person, waiting for CI, or rerunning
  what the session already ran.

Give the one line where the work was promised or the loose end named,
quoted verbatim from the main session (never a subagent log). `title`: an
instruction in plain words, saying what to do to what. `left_undone`: one or
two sentences on what was left and why it still matters. Leave out anything
the session does not show clearly; an empty list is fine when nothing was
left.
<!-- tasks:end -->

## Subagent causes and output

For a lesson that came from a subagent, name the cause in `subagent_cause`:
`bad-brief` (the brief caused it), `left-brief` (the subagent departed from
its brief), or `unchecked-report` (the parent acted without checking the
report). Use the brief and report as evidence; do not invent a cause.

Return one JSON object matching the output schema below as the entire final
message, without fences or commentary. Empty lists are correct and common.
