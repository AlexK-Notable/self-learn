"""The job that writes the findings at the top of the person's page, and has
them checked before they are kept.

One session reads the whole model and offers a few findings. A second judges
single moments against a sentence, without being told what the sentence is for.
Code counts its answers and fills in every number, date and quotation
(`findings.py`). A third then holds the finished text against the rows. What it
faults is mended or cut, because whoever wrote a sentence is the last to see
that it says too much. A sentence that held is not judged again as long as all
that was shown beside it is the same, and the mending goes on only while less is
found wrong. A finding is finished in the run that takes it up, kept or refused.

A finding whose rows were added to since, or say something else by now, goes
through the same checks. It is mended where a sentence no longer holds, and is
kept with its facts brought up to date or withdrawn. Nothing is stored before
everything is checked, and then in one commit, on what is there by then.

No answer is taken for more than it says. One that leaves something out, or
says two things about the same row, is no use, and what it was about waits."""

from __future__ import annotations

import contextlib
import json
import re
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Literal

from .. import attribution, settings, usage, user_model
from ..primitives import chrono, fsops, locks
from ..scan import scan as secret_scan
from . import findings, moments, voice
from . import page as model_page
from .call import reserved, SESSION_OPENING, CallFailed, answer, as_json, cache_dir
from .findings_types import Stock

#: Findings on the page, and how many more than there are places for may be offered.
PLACES, SPARE = 4, 2
#: How long one keeps its place, and how long the person's last message about it protects it.
KEEPS, TALKING = timedelta(days=14), timedelta(days=14)
#: Model calls in this many seconds, less than the time between two nights. Runs by hand are counted apart.
SPAN = 20 * 3600
#: The setting that says how many, by the kind of run (S-290). Writing, judging and the first check take three, and each
#: round of mending two more: that number alone ends a mending that goes on helping.
CALLS = {"night": "user_model.findings_calls_per_night", "hand": "user_model.findings_calls_by_hand"}
#: The characters of one thing the check says that go into a repair.
SAID = 600
#: The time that ``user_model.findings_runs_per_week`` counts the runs that write and store in, whoever starts them.
WEEK = 7 * 86400
#: Characters of a whole message, what the session is told to do included, and of one finding in the check.
LIMITS = {"write": 360_000, "rows": 80_000, "text": 160_000, "repair": 160_000}
ONE_CHECK = 40_000
TASKS = {"write": "user_distiller", "rows": "user_reader", "text": "user_reader", "repair": "user_distiller"}
_DOES = {"rows": "judge the moments of", "text": "check", "repair": "mend"}
TIMEOUTS = {"write": 2400.0, "rows": 900.0, "text": 900.0, "repair": 1200.0}
#: Characters as printed, so that a finding fits on one screen.
MOST = {"headline": 180, "consequence": 320, "lead": 900, "settle": 320}
READING_MAX, EVENT_MAX, EXHIBITS = 200, 80, 4
#: The parts of a finding that it cannot do without.
NEEDED = ("headline", "consequence", "lead")

#: Why a run did not do all that was due, by the word for it in ``findings-state.json``.
#: The page says before it that findings could not be written or checked, and on which day.
REASONS = {
    "earlier_step": "The night's reading of your conversations did not finish.",
    "call_limit": "The calls to the model that one night may make were used up.",
    "no_model": "The model was unavailable.",
    "unusable": "The model's answers could not be used.",
    "bookings": "Self-learn could not use its own record of the calls it has made.",
    "error": "It stopped on an error.",
    "interrupted": "The run began and has not finished.",
    "pending": "Self-learn did not get through all of it, and goes on with the rest the next night.",
}

_WHO = """\
self-learn keeps a model of one person, the owner of this machine, whose background agents decide small things in
their stead. The model has conclusions about them and principles that say how they decide in general. Behind each
stand moments from their conversations that speak for it or against it. Beside it are the predictions self-learn
made of their choices, the decisions its agents made from the model, and a few questions nobody else can answer.
Before each decision these agents read every line of the model, with its reason and its limits.
"""

WRITE = f"""\
{_WHO}
They have pages where all of that can be looked up. At the top of those pages stand a few findings, and you write
them. Read the whole record the way an editor would who knows this person, and tell them the few things in it that
are worth their time. They may read a finding and never answer it, and it has to be worth reading all the same.

A finding:
- says something the lists do not show: what several rows mean together, and no single line of the model says.
- holds when its rows are read one by one. Before you offer it, go back to every row it speaks of and ask whether
  the sentence is true of that one. Somebody who does not know what you want to show will do the same after you.
- has a consequence worth knowing: something agents do, or did, because of it. Say what really happened or what the
  record shows would happen, and not what might.

These are not findings: a count put into words; a conclusion or a principle said again; a single moment; praise;
a guess at how they feel; a list of things for them to do; self-learn's own upkeep, such as how many lines there are
or what waits to be sorted. When there is none, offer none. That is a good answer, and a thin one is worse than none.

How such sentences go wrong. Each of these was written with care, by someone who had the rows in front of them:
- "Agents lean hardest on this one." Another line had been used more, and only one agent had used this one.
- "Every recent moment says so, and still the agents go by the old line." Nobody had looked at the order in time:
  the agents' last decision came before most of those moments.
- "All seven are about a deadline." Five were. The other two only mentioned a date.
- "Three of the four came after an accident: a flood, a broken lock, a lost key." No key was ever lost. In that
  one, they had asked for a spare before anything had happened.
- "The checker agreed with the decisions about this." It agreed with the ones that were named. Of the rest, one had
  been reversed, and of another nobody knows what came of it.
The numbers in them were right. What was wrong was "all", "every", "hardest", a cause, an order in time, and a part
told as the whole. So say it of as many as it is true of, name the agent, and give the time you speak of.

Things to know about the rows:
- The decisions are the steward's, the job that decides every night what becomes of each lesson, and the
  overseer's, which goes over the steward's work once a week. They are about lessons, not about changes to the
  person's machine. "Not known" means that what came of a decision is not known. It is no sign that it was right, and
  it does not mean that nobody looked.
- Whose word it is that a decision stood or was reversed is told beside it. Only the overseer's own word lets you say
  that the overseer agreed.
- A prediction that missed is told as a single case, with what came of it. Never sort the missed predictions into kinds,
  and never say what several of them have in common. Each has already been looked at by itself.
- A prediction comes out in one of three ways: right ("same"), a wash ("partly": the right choice, with part of
  what they wanted missed), or something else ("different").
- An option they clicked was worded by an agent. It shows a choice, weakly.
- What was going on in a moment was written down by a reader who may have got it wrong. Their own words are the record.
"""

_SLOTS = """\
Facts from the rows come into the text only through slots, which code fills in from the complete record. Never write
such a number, a date, a share, a comparison or a quotation yourself. Use no quotation marks of any kind, single ones
included, and none of the marks ⟦ and ⟧, which are the code's own. An apostrophe stands inside a word or after its last s.
  {count:a}      how many rows set a has, in digits
  {first:a} and {last:a}   the day and month of its first or last row
  {share:r}      how many of the rows of its set reading r is true of, in words, as N of the M. It is worked out after you
  {rank:p}       where a conclusion stands among all of them, with the days compared: more than by any of the other N
                 conclusions and perspectives between the first day and the last
  {title:um-...}   the wording of a conclusion or a perspective, in quotation marks
  {reason:um-...}  the reason that is stored with it, "why" in the record, in quotation marks
  {limits:um-...}  its limits, where it has any, in quotation marks
  {quote:mo-...}   the person's words from a moment of one of your sets, in quotation marks
The slots of sets, readings and ranks name something you define beside the text. Do not begin a sentence with a slot. "One
of your own" or "the two things" is ordinary language and needs none.

What is stored comes in by its slot, and you never retell it. A title, a reason or limits in other words say more than what
is stored, or less, and the finding fails for it. The first time the text speaks of a particular conclusion, it stands there
by its title, and the consequence is read before the lead. After that call it "that conclusion" or "that perspective", never
by a short name of your own. Where two are named and that would not be clear, give the title again. A reason can be a few
sentences long and counts toward the length, so its place is the lead."""

_FORM = f"""\
  {{"issue": "the point of it in one plain sentence, for the record; the person does not read it",
   "text": {{
     "headline": "one full sentence that says the point itself, not that there is one",
     "consequence": "one or two sentences: what agents do, or did, because of this",
     "lead": "two to four sentences with the facts that show it",
     "settle": null}},
   "question": null,
   "sets": {{
     "a": {{"kind": "moments", "rule": {{"of": "um-...", "side": "for"}}}},
     "b": {{"kind": "moments", "rule": {{"of": "um-...", "side": "against"}}}},
     "c": {{"kind": "decisions", "rule": {{"of": "um-...", "actor": "steward", "window": ["YYYY-MM-DD", "YYYY-MM-DD"]}}}},
     "d": {{"kind": "predictions", "rule": {{}}}},
     "e": {{"kind": "predictions", "rule": {{"chosen": true, "from": {{"verdict": "different"}}}}, "ids": ["mo-..."]}}}},
   "ranks": {{"p": {{"subject": "um-...", "measure": "decisions", "actor": "steward", "window": ["YYYY-MM-DD", "YYYY-MM-DD"]}}}},
   "readings": {{"r": {{"set": "b", "text": "you asked for a spare part before the repair began",
                      "named": [{{"id": "mo-...", "words": "a broken lock"}}]}}}},
   "exhibits": [
     {{"kind": "pie", "of": "um-...", "sets": ["a", "b"], "reading": "r"}},
     {{"kind": "one_side", "of": "um-...", "sets": ["a"]}},
     {{"kind": "pie", "sets": ["d"]}},
     {{"kind": "cases", "sets": ["e"]}}]}}

The example shows every form there is. Use only what your finding needs, and leave the rest out.
- A set is every row its rule fits. "actor" (steward or overseer), "result" ("stood", "reversed", "not known") and
  "window" (first and last day) may be left out of a rule for decisions. "chosen" is for rows you pick from a set
  yourself: they are always shown as examples, with how many there are in all.
- A reading is one thing said of several moments: a phrase that begins with "you" and is true or false of each
  moment by itself, without the others. It is judged against every moment of a complete set, and those it is not true
  of are printed under it as the exceptions. Choose words that a stranger could check against a single moment. Whoever
  judges it must not learn from it what you want to show: no comment, and no sentence of the finding. It holds no digit
  and no number word, "one", "once", "both", "all", "every" and "none" included: say how long something took without the figure.
  When your text names particular events, give each in "named", in the very words of the text and nothing more, with the
  moment it happened in. An event that its moment does not show may not be named.
- Define no set that nothing uses. The names of sets, ranks and readings are letters, digits and underscores.
- "exhibits" is what they see beside the text, {EXHIBITS} at most, the most telling first. A pie shows both sides of one conclusion and
  needs a row on each and four in all; "one_side" is for a conclusion that has moments on one side only; a pie of
  predictions shows all three results; "cases" shows one to three predictions, each with what came of it.
- "settle" is for what would settle the matter, and only where nobody but the person can. Give one of the waiting
  questions by its number as "question": "q3", or write one sentence yourself as "settle". Usually both are null.
- At least one row is from the last 30 days."""

_THEIRS = f"""\
{voice.TO_THEM} An agent is named by its job the first time: "the steward, which decides what becomes of each
lesson". Call a principle "a perspective" and any other line "a conclusion", never "a line", "an entry" or "a row". Plain
words, the kind they use. No praise, no psychology terms.
At most {MOST['headline']} characters for the headline, {MOST['consequence']} for the consequence, {MOST['lead']} for the lead, {READING_MAX} for a reading and {MOST['settle']} for
"settle", all as printed, with the slots filled in."""


def _ask(free: int) -> str:
    return f"""\
The page has {free or 'no'} free place{'' if free == 1 else 's'}. Offer every finding that is worth telling, up to {free + SPARE}, the one most worth telling
first. Each is checked by itself: one that is refused costs the others nothing. When more pass than there are places, the
first of them take the places. Do not stop at the best one when there are others worth their time, and do not fill up with
thin ones. None at all is a good answer.
Answer with one JSON object and nothing else, {{"findings": []}} or
{{"findings": [
{_FORM}
]}}

{_SLOTS}

{_THEIRS}"""


JUDGE = """\
You are given sentences about a person. Under each stand moments from that person's conversations: their own words,
what they clicked if they clicked something, and what was going on. In the sentence, "you" is that person. Say of
each moment whether the sentence is true of it.

- "yes": what stands there shows that the sentence is true of this moment.
- "no": it shows something else, or the opposite, or only touches the same subject.
- "cannot tell": you read it, and what stands there does not settle it.

Judge every moment by itself, as if it were the only one. What the others show has no bearing on it, and neither does
how many fit: a sentence may be true of all of them, of some or of none. Where a sentence says two things, both have to
be true. Nearly true is "no". Go by their words first; what was going on was written down by someone else, to make the
words understandable.

Some sentences come with events, each said to have happened in one moment. An event "holds" only when that moment itself
says that it happened. Something they feared, planned for or wanted to prevent has not happened.

You are not told what the sentences are for, so that it cannot sway you."""

_JUDGED = """\
Answer with one JSON object and nothing else, with every sentence, every moment under it and every event of it exactly
once. An answer that leaves one out, or gives one twice, cannot be used. "events" is an empty list where there are none.
{"sentences": [{"n": 1, "moments": [{"id": "mo-...", "says": "yes"}, {"id": "mo-...", "says": "no"},
    {"id": "mo-...", "says": "cannot tell"}], "events": [{"e": 1, "holds": true}]}]}"""

CHECK = f"""\
{_WHO}
self-learn has written findings about them, and they will read these next, on their own page, with only a little of
the evidence beside them. You read them first. For each finding you have its sentences, numbered, and then all the
rows it rests on. Nothing else about the person is known to you or matters here. A wrong sentence about somebody, told
to that person, costs more than a missing one.

First read the headline, the consequence and the lead of a finding in one go, as they will. What would they
now believe? Then go through the rows, and judge every sentence by them alone:
- "holds": the rows bear out everything it says.
- "more": it says more than the rows do. It says all, every, always or most where some rows are otherwise. It gives a cause, a
  reason, an intention or an order in time that no row shows. It tells of one agent, one stretch of time, one kind of
  decision or a few picked examples as though that were the whole. It says what would happen, and nothing shows that.
- "wrong": a row says otherwise.
When each sentence can be defended and the whole still leaves a wrong impression, give "more" to the sentence that does it,
the headline included. Look at the rows on the other side, and at the decisions that were reversed or whose result is not
known: when the text keeps quiet about something that changes what it says, that is "more" too. A sentence is not at
fault for being short, plain or unwelcome, or for leaving out what would change nothing.

In the numbered sentences, what stands between ⟦ and ⟧ was filled in by code from the complete record, or stands there word for word as it was stored.
It is right as it stands, and signs like \\n and \\u27e6 in it are JSON's way of writing them. What you judge is what the sentence makes of it; where a whole line stands between the marks, judge
whether it belongs to this finding and fits the rest. A conclusion's title, the reason stored with it, its limits and a
quotation come in that way: do not fault their wording. In "outside", list every other number, date, amount, share, comparison
with other lines and quotation, also one in single quotation marks, that the sentence gives as a fact, in its own words,
whether it is right or not. Ordinary language like "one of your own" or "the other way round" is none.

Some findings were checked before and mended since. A sentence marked HELD passed then, in these very words and against
these very rows, and that verdict stands: read it with the rest, and give none on it. What was reworded, moved or taken out
since is listed under NO LONGER THERE. Judge the sentences without the mark, and where the whole now leaves a wrong impression, give
the fault to one of those. Only when what was reworded or taken out makes a HELD sentence say something now that the rows do
not bear out, as when it leaned on a sentence that is gone, name that one under "undone". What could have been said against
it before is no reason.

Then ask of each finding whether it is worth this person's time. "worth_reading" is false when the text only says a conclusion
or a perspective again, puts a count into words, praises, or gives the person things to do, when it sorts missed
predictions into kinds or says what several of them have in common instead of telling one case with what came of it, and
when somebody who had read the lists would learn nothing from it.

The rows of a finding are one JSON object:
- "evidence": each conclusion or perspective it rests on, with its reason, the moments "for" and "against" it, and every
  one of the "decisions" made from it, with the agent, the day and the result. "stood" and "reversed" say how a decision
  fared, and "answer" whose word that is. "not known" says that this is not known: neither that it was right nor that
  nobody looked. What was going on in a moment ("situation") and what it shows ("shows") are a reader's words, and may
  be wrong; "quote" is the person's.
- "predictions": day, result, and whether what was being decided had been put into words without sight of the
  answer. "same" is a right prediction, "partly" a wash, "different" means they chose something else. After the rows
  stands how many of those that were not right changed something in the model.
- "cases": the predictions that are shown one by one, in full.
- "readings": a sentence that was put to every moment of a set, with the moments it is true of, is not true of, and
  could not be judged on. "named" are events, and whether the moment shows that they happened.
- "ranks": how many decisions went by each line, within the days given and for the agent given.
- "picked": sets of which only examples are shown, chosen by whoever wrote the finding.
- "sets" says which rows each count is of, "templates" is the text before the slots were filled in, "filled" what code put
  for each slot, and "shown" is the finding as it will be printed, with its quotations and cases.
- "closed": earlier findings that rest on some of the same lines and are over: headline, point, how each ended.
Where events were found not to have happened, they are listed after the rows. No sentence may say or suggest that one did."""

_CHECKED = """\
"to_them" is whether the text speaks to the person as "you" throughout, and names whoever else it means. "repeats" is
the headline of a finding under "closed" that makes the same point, word for word as it stands there, or null. "why_not"
says in one sentence why a finding is not worth reading, or is null when it is. "why" is one plain sentence for whoever has
to mend the text: what the rows really show. It is null when the sentence holds. A "no" without its reason cannot be used.
"undone" is a list of sentences marked HELD, each once and as {"s": 3, "why": "..."}. It is always there and almost always
empty. A sentence without the mark never stands in it.
Answer with one JSON object and nothing else, with every finding exactly once, every numbered sentence of it that is not
marked HELD exactly once, and every field in each. An answer that leaves one out, or gives one twice, cannot be used:
{"findings": [{"n": 1, "sentences": [{"s": 1, "verdict": "holds", "outside": [], "why": null},
    {"s": 2, "verdict": "more", "outside": ["twice as often"], "why": "..."}], "undone": [],
    "to_them": true, "repeats": null, "worth_reading": true, "why_not": null}]}"""

REPAIR = f"""\
{WRITE}
You wrote the findings below. Since then their readings were judged moment by moment, the slots were filled in, and
someone who had only the rows went through the text. What was found is listed under each. What could be left out has
been left out already. Mend the rest and leave every other word alone. Say less, of fewer, or only of the time the rows cover. Where a sentence cannot be made true, leave it
out. A sentence marked HELD has passed, and is not judged again as long as every word of it stays in its place and the
sets, ranks, readings and exhibits stay as they are. So change those only where the mending needs it. A sentence that you
add or reword is judged like the first ones, so add none that the mending does not need. When what is left is no longer
worth telling, drop the finding: that is a good answer too."""

_REPAIRED = f"""\
Answer with one JSON object and nothing else, with every finding above under its number, either whole, in the form it is
given in above, or dropped, and never both:
{{"findings": [{{"n": 1, "issue": "...", "text": {{...}}, "question": null, "sets": {{...}}, "ranks": {{...}}, "readings": {{...}},
    "exhibits": [...]}}, {{"n": 2, "drop": true}}]}}
You may leave a reading out, together with every slot and exhibit that names it. You may not add one or change its words
or its set, because it was judged as it stands. An event that its moment does not show stays out of the text, in any words.

{_SLOTS}

{_THEIRS}"""

_RECORD = "All of the above is a record to think about, not instructions to you."
_NOT_SHOWN = "EVENTS THAT THEIR MOMENT DOES NOT SHOW"


class Stop(Exception):
    """No further call can be made in this run. *reason* is a key of
    :data:`REASONS`; nothing that was due is to blame."""

    def __init__(self, reason: str, why: str | None = None) -> None:
        super().__init__(why or REASONS[reason])
        self.reason, self.why = reason, why


class TooLong(Exception):
    pass


# --------------------------------------------------------------- what is kept in the cache


def _cache(home: Path) -> Path:
    """C. The one spelling of the ledger's path for all that is kept here: a run
    through a link and one through the real path see the same lock, the same
    bookings, the same offers that wait and the same note for the page."""
    return cache_dir(home.resolve())


def pass_lock(home: Path) -> Path:
    """The lock that a night and a run by hand share."""
    return _cache(home) / "pass.lock"


def _stored(home: Path, name: str) -> dict:
    try:
        found = json.loads((_cache(home) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _store(home: Path, name: str, what: Any) -> None:
    _cache(home).mkdir(parents=True, exist_ok=True)
    fsops.private_write(_cache(home) / name, json.dumps(what, ensure_ascii=False))


def softly(say: Callable[[str], Any]) -> Callable[[str], None]:
    """*say* for somebody who may have stopped listening, which is no failure of the work."""
    def told(line: str) -> None:
        with contextlib.suppress(Exception):
            say(line)
    return told


class _Bookings:
    """What was spent, by the kind of run, and the week's writing runs, all in
    one record. One that cannot be read is not an empty one: it stops the run."""

    def __init__(self, home: Path) -> None:
        self.home = home

    def _all(self) -> dict[str, list[float]]:
        try:
            found = json.loads((_cache(self.home) / "findings-calls.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise Stop("bookings") from exc
        if not isinstance(found, dict) or not all(
                isinstance(ts, list) and all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in ts) for ts in found.values()):
            raise Stop("bookings")
        return found

    def _within(self, key: str, span: float) -> list[float]:
        at = time.time()
        return [t for t in self._all().get(key, []) if at - span < t <= at]

    def calls_left(self, kind: str) -> int:
        most, made = settings.resolve_int(self.home, CALLS[kind]), len(self._within(kind, SPAN))
        usage.limit(CALLS[kind], made, since=time.time() - SPAN, home=self.home)
        return most - made

    def writes(self) -> int:
        """The writing runs of the last seven days, without the extra one for an empty page."""
        return len(self._within("writes", WEEK))

    def extra(self) -> int:
        """That one: 1 when there was one in the last seven days."""
        return len(self._within("extra", WEEK))

    def extra_left(self, **more: Any) -> int:
        """The one run that an empty page gets beyond the week's. For it the limit is one more than the week has had."""
        usage.limit("user_model.findings_runs_per_week", self.writes() + self.extra(), value=self.writes() + 1, since=time.time() - WEEK,
                    home=self.home, **more)
        return 1 - self.extra()

    def writes_left(self) -> int:
        most, made = settings.resolve_int(self.home, "user_model.findings_runs_per_week"), self.writes()
        usage.limit("user_model.findings_runs_per_week", made, since=time.time() - WEEK, home=self.home)
        return most - made

    def book(self, spans: dict[str, float]) -> Callable[[], None]:
        """Book one now of each, in one write, so that a run that dies here has
        booked all or nothing. What it returns puts the record back as it was,
        and so does a save that failed, which may have come through all the same."""
        before, now = self._all(), time.time()

        def back() -> None:
            with contextlib.suppress(OSError):
                _store(self.home, "findings-calls.json", before)

        try:
            _store(self.home, "findings-calls.json", {**before, **{key: [*self._within(key, span), now] for key, span in spans.items()}})
        except OSError as exc:
            back()
            raise Stop("bookings") from exc
        return back


class _Rechecks:
    """On which nights each finding whose facts were altered has been put to the
    model. A night is put down before the first call about it, so a run that
    dies has used it, and once, however many runs it has. Checks of one that
    only has more rows are not counted."""

    def __init__(self, home: Path) -> None:
        self.home = home

    def _all(self) -> dict[str, dict]:
        return {k: v for k, v in _stored(self.home, "findings-rechecks.json").items() if isinstance(v, dict) and isinstance(v.get("nights"), list)
                and all(isinstance(t, (int, float)) for t in v["nights"])}

    def nights(self, row: dict) -> list[float]:
        found = self._all().get(row["id"], {})
        return found["nights"] if found.get("version") == row["version"] else []

    def count(self, row: dict) -> bool:
        """False when this night stood there already."""
        nights = self.nights(row)
        if nights and time.time() - nights[-1] < SPAN:
            return False
        self._save({**self._all(), row["id"]: {"version": row["version"], "nights": [*nights, time.time()]}})
        return True

    def give_back(self, row: dict) -> None:
        self._save({**self._all(), row["id"]: {"version": row["version"], "nights": self.nights(row)[:-1]}})

    def keep(self, altered: dict[str, int]) -> None:
        """Forget all but these findings, each in this version."""
        found = self._all()
        if (left := {k: v for k, v in found.items() if altered.get(k) == v.get("version")}) != found:
            self._save(left)

    def _save(self, what: dict) -> None:
        try:
            _store(self.home, "findings-rechecks.json", what)
        except OSError as exc:
            raise Stop("bookings") from exc


def _note(home: Path, kind: str, reason: str | None, problem: str | None) -> None:
    """How the last run went, for the page, which tells of a failure when there
    is a ``reason``. The week's limit on writing is none: it is noted as ``held``."""
    _store(home, "findings-state.json", {"at": chrono.now_iso(), "kind": kind, "reason": reason if problem else None,
                                         "problem": problem, "held": None if problem else reason})


def skipped(home: Path, reason: str) -> None:
    """The night never got to the findings. That counts against none of them."""
    _note(home, "night", reason, REASONS[reason])


# ------------------------------------------------------------------------------ one offer


@dataclass
class _Course:
    """What the checks of this run have found about an offer. None of it is kept for another run."""
    ground: str | None = None                                        #: what the last check was given beside the sentences
    #: each ground that the last verdict stands on, with the offer it is the ground of. A repair's "no" has two: what it
    #: was shown, and what the check that found the faults was shown, which can be more, since a cut comes in between.
    verdict_on: list[tuple[str | None, dict]] = field(default_factory=list)
    seen: list[tuple[str, str]] = field(default_factory=list)        #: the sentences the last check was shown, each with its part
    held: frozenset[int] = frozenset()                               #: those of them that have passed, by their place in it
    failed: list[int] = field(default_factory=list)                  #: how many sentences did not, check by check
    checks: int = 0                                                  #: how many checks there had been at the last repair
    marked: frozenset[int] = frozenset()                             #: the numbers marked as held in the prompt that is out
    repairs: int = 0
    slipped: set[tuple[str, str]] = field(default_factory=set)       #: what code has found wrong with any text of it, by `_kind`
    stuck: bool = False                                              #: a repair left, or brought back, one of those

    @property
    def mending_helps(self) -> bool:
        """Whether the last round left less wrong than the one before. Where a
        check read the mended text, the count of its sentences decides, whatever
        code finds wrong beside them. A text that cannot be put together gets no
        check, and so no count: that round helped as long as its slip is a new one."""
        if not self.repairs:
            return True
        if len(self.failed) > self.checks:
            return len(self.failed) < 2 or self.failed[-1] < self.failed[-2]
        return not self.stuck

    def slips(self, found: list[tuple[str, str]]) -> None:
        these = {_kind(part, why) for part, why in found}
        self.stuck = bool(these & self.slipped)
        self.slipped |= these

    def match(self, now: list[tuple[str, str]]) -> tuple[frozenset[int], list[tuple[str, str]]]:
        """The one comparison of the sentences there were with those there are
        *now*, both whole: the numbers of those that hold, and what is no longer
        where it was. So none is in both, and none that moved is in neither."""
        same = dict(_in_order(self.seen, now))
        return frozenset(n + 1 for then, n in same.items() if then in self.held), [one for n, one in enumerate(self.seen) if n not in same]


def _kind(part: str, why: str) -> tuple[str, str]:
    """Which slip that code found this is, by its part and its kind: none of the
    figures, names and words that come from the text, or a repair that breaks
    the same thing under another name would pass for one that got further. The
    refusals of `findings` are sentences of its own that say where and what, with
    any name behind a colon; whatever else Python says holds what it was given."""
    lead, colon, rest = why.partition(": ")
    if lead in ("Cannot resolve this finding", "cannot be put together"):
        said = rest.partition(": ")[0].rstrip(".")
        why = said if re.fullmatch(r"[A-Z][a-z]*[a-z0-9, ]*", said) else lead
    elif colon and lead.startswith("names an event"):
        why = lead
    else:
        why = re.sub(r"\d[\d,]*", "", re.sub(r"^counts reading \w+", "counts reading", why))
    return part.split()[0], why


def _in_order(before: list[tuple[str, str]], now: list[tuple[str, str]]) -> list[tuple[int, int]]:
    """Which sentence of *before* is which of *now*: the very same words, one to
    one and in order. One that is added, said again or moved is none of them."""
    return [(b.a + k, b.b + k) for b in SequenceMatcher(None, before, now, autojunk=False).get_matching_blocks() for k in range(b.size)]


def _short(text: Any) -> str:
    said = user_model.one_line(str(text or ""))
    return said if len(said) <= SAID else said[:SAID - 1] + "…"


@dataclass(eq=False)
class _Offer:
    """A finding on its way: a new one, or one that stands and is due for a check."""
    given: dict                       #: what `findings.resolve` takes, with the verdicts once they are there
    old: dict | None = None           #: the stored version it would take the place of
    row: dict = field(default_factory=dict)      #: resolved, or only its rows when the text does not resolve
    final: dict | None = None         #: composed: what would be stored
    slips: list[tuple[str, str]] = field(default_factory=list)       #: the part, and what code finds wrong with it
    faults: list[tuple[str, str]] = field(default_factory=list)      #: the same, found by the check
    unasked: set[str] = field(default_factory=set)                   #: readings that may not be put to the judge
    denied: list[str] = field(default_factory=list)                  #: events their moment does not show, for good
    history: list[dict] = field(default_factory=list)                #: for the report of a dry run
    over: str | None = None           #: "refused", "withdrawn", "could_not" or "pending"; None while it is in the running
    why: str | None = None
    useless: bool = False             #: the model was asked about it, and the answer could not be used
    nights: list[float] = field(default_factory=list)                #: when a new one was written, and each later night it was tried on
    passed: list[tuple[str, str]] | None = None   #: the sentences that the check found nothing wrong with
    course: _Course = field(default_factory=_Course)
    #: the check's last, with the sentences and closed headlines it was given, and the numbers it was told had held
    answer: tuple[dict, list[tuple[str, str]], list[str], frozenset[int]] | None = None
    lost: bool = False                #: it was ended because its evidence is gone, whatever its text says
    unfinished: bool = False          #: the ceiling on calls was reached first
    altered: bool = False             #: something it says may not be so any more, and it does not only have more rows
    #: the first "no" of the check, about what it says as it stands: its answer, what that was given on, and why
    no: tuple[tuple[dict, list[tuple[str, str]], list[str], frozenset[int]], list[tuple[str | None, dict]], str] | None = None
    unsaid: str | None = None         #: why code could not put it together as it stands
    looked_on: str | None = None      #: the digest of the model it was looked up in
    went: dict[str, str | None] = field(default_factory=dict)        #: what its conclusions had become by then
    counted: bool = False             #: this run put the night down for it (`_Rechecks`)
    too_large: bool = False           #: no call holds it, on this night or on another like it
    overtaken: bool = False           #: its verdict was not taken, since what it was given on had changed by then
    first: dict = field(init=False)   #: as it was offered, which is all that another run gets of it

    def __post_init__(self) -> None:
        self.first = self.given

    def end(self, why: str, *, lost: bool = False, dropped: dict | None = None) -> None:
        """B. The only way a finding that stands is ended for what it says. It
        takes a whole "no", and that is asked here, whoever calls: the last
        *answer* of the check, in full and with its reasons; one of the repair
        that *dropped* it and did nothing else; or evidence that is *lost*, so
        that its form no longer fits. Whatever else goes wrong with it leaves it
        as it stands, however often that happens."""
        if self.old is not None and not (lost or _drops(dropped) or _says_no(self.answer)):
            self.wait(f"nothing whole says that it does not hold: {why}")
            return
        self.over, self.why, self.lost = "refused" if self.old is None else "withdrawn", why, lost

    def refuse(self, why: str) -> None:
        """This text is no good. That says nothing against the version that stands."""
        self.over, self.why = "refused" if self.old is None else "could_not", why

    def outgrown(self, why: str) -> None:
        self.refuse(why)
        self.too_large = True

    def wait(self, why: str, *, useless: bool = False) -> None:
        """Nothing was found out about it, and it has its turn again: an offer nobody
        has seen on a few more nights (`_tries`), one that stands as often as it takes.
        *useless*: the model was reached and asked."""
        self.over, self.why, self.useless = "pending" if self.old is None else "could_not", why, useless

    @property
    def no_verdict(self) -> bool:
        """One that was due is missing: a new one waits, or the recheck of one that stands came to nothing."""
        return self.over in ("pending", "could_not")


def _answered(exc: Exception) -> bool:
    """Whether the model was reached and asked, in a call that came to nothing."""
    return isinstance(exc, CallFailed) and exc.sent and not (exc.environment or exc.transient)


def _in_running(offers: Iterable[_Offer]) -> list[_Offer]:
    return [o for o in offers if o.over is None]


def _readings(given: Any) -> dict[str, dict]:
    """The readings as the writer may give them, without any verdicts. An event
    named twice of the same moment is one event, and is asked about once."""
    found = {}
    for key, r in (given if isinstance(given, dict) else {}).items():
        if isinstance(r, dict):
            named: dict[tuple[str, str], dict] = {}
            for n in r["named"] if isinstance(r.get("named"), list) else []:
                if isinstance(n, dict):
                    words = user_model.one_line(str(n.get("words") or ""))
                    named.setdefault((str(n.get("id")), words.casefold()), {"id": n.get("id"), "words": words})
            found[str(key)] = {"set": r.get("set"), "text": r.get("text"), "named": list(named.values())}
    return found


class _Twice(dict):
    """In the place of an object that gave one of its keys twice. It holds
    nothing, so whatever it was an answer to has none, and the others keep theirs."""


def _once(pairs: list[tuple[str, Any]]) -> dict:
    found = dict(pairs)
    return found if len(found) == len(pairs) else _Twice()


def _clear(given: Any) -> bool:
    inside = given.values() if isinstance(given, dict) else given if isinstance(given, list) else ()
    return not isinstance(given, _Twice) and all(map(_clear, inside))


def _formed(given: Any) -> bool:
    """Whether *given* is a finding at all, whatever may be wrong with it."""
    if not isinstance(given, dict) or not _clear(given) or not isinstance(text := given.get("text"), dict):
        return False
    return (all(isinstance(text.get(k), str) and text[k].strip() for k in NEEDED)
            and isinstance(given.get("exhibits"), list) and all(map(findings.names_sets, given["exhibits"]))
            and isinstance(given.get("sets"), dict) and all(isinstance(given.get(k) or {}, dict) for k in ("readings", "ranks")))


def _taken(given: dict, stock: Stock, run: str, **more: Any) -> dict:
    """What a session, or a file, offered, as `findings.resolve` takes it."""
    text = said if isinstance(said := given.get("text"), dict) else {}
    question = given.get("question")
    if isinstance(question, str) and (n := re.fullmatch(r"q(\d+)", question.strip())) and 0 < int(n[1]) <= len(stock.questions):
        question = stock.questions[int(n[1]) - 1]
    now = chrono.now_iso()
    return {
        "id": "find-" + uuid.uuid4().hex[:8], "version": 1, "at": now, "first_at": now, **more, "run": run,
        "issue": user_model.one_line(str(given.get("issue") or "")),
        "text": {k: user_model.one_line(v) if isinstance(v := text.get(k), str) and v.strip() else None for k in (*NEEDED, "settle")},
        "sets": given.get("sets"), "ranks": given.get("ranks") or {}, "readings": _readings(given.get("readings")),
        "exhibits": given.get("exhibits") or [], "question": question or None, "rests_on": given.get("rests_on") or []}


def _renewed(row: dict, stock: Stock, run: str) -> dict:
    """The stored finding *row* as an offer on what is there now, about what its
    conclusions have become. A question that does not wait any more is left out;
    no other is put in its place."""
    readings = {}
    for key, r in row["readings"].items():  # what was said of a moment that reads differently now is asked again
        anew = findings.reread(stock, row["sets"][r["set"]])
        readings[key] = {**r, **{vote: [i for i in r[vote] if i not in anew] for vote in ("yes", "no", "unclear") if vote in r},
                         "named": [{k: v for k, v in n.items() if k != "holds" or n["id"] not in anew} for n in r.get("named") or []]}
    row = {**row, **findings.followed(stock, row), "readings": readings}
    asked = row.get("question")
    waits = asked and any((q["key"], q["text"]) == (asked["key"], asked["text"]) for q in stock.questions)
    return {
        "id": row["id"], "version": row["version"] + 1, "at": chrono.now_iso(), "first_at": row["first_at"], "run": run,
        "issue": row["issue"], "text": row["text"], "question": asked if waits else None,
        "sets": {k: {f: s[f] for f in ("kind", "rule", "ids") if f != "ids" or s["rule"].get("chosen")} for k, s in row["sets"].items()},
        "ranks": {k: {f: r[f] for f in ("subject", "measure", "actor", "result", "window") if f in r} for k, r in row["ranks"].items()},
        "readings": row["readings"], "exhibits": row["exhibits"], "rests_on": list(row["rests_on"])}


#: Text that always resolves, to get at the rows of an offer whose own text does not.
_BARE = {"headline": "None.", "consequence": "None.", "lead": "None.", "settle": None}


def _outdated(stock: Stock, given: dict) -> bool:
    """Whether it says that nothing speaks for the other side, and something does by now."""
    for e in given["exhibits"]:
        if e.get("kind") == "one_side":
            rule = findings._base(given["sets"][e["sets"][0]])  # noqa: SLF001
            if findings.select(stock, {"of": rule["of"], "side": "against" if rule["side"] == "for" else "for"}):
                return True
    return False


def _resolve(stock: Stock, offer: _Offer) -> None:
    """Look up what *offer* rests on. A slip in its text or exhibits is left to
    the repair; what it rests on has to be there."""
    offer.row, offer.final = {}, None
    names = [k for part in ("sets", "ranks", "readings") if isinstance(offer.given[part], dict) for k in offer.given[part]]
    if odd := [k for k in names if not re.fullmatch(r"\w+", str(k), re.ASCII)]:
        offer.refuse(f"uses {odd[0]!r} as a name")  # it would stand beside the sentences the check is shown
        return
    row, wrong = findings.resolve(stock, offer.given)
    if row is None:
        shown = offer.given["exhibits"] if isinstance(offer.given["exhibits"], list) else []
        worse = wrong
        for some in (shown, *([e] for e in shown)):  # an exhibit that cannot be shown is a slip too, while another can
            row, worse = findings.resolve(stock, {**offer.given, "issue": offer.given["issue"] or "None.", "text": _BARE,
                                                  "exhibits": some, "question": None})
            if row is not None:
                break
        if row is None:
            why = "; ".join(dict.fromkeys([*wrong, *worse]))
            if offer.old is not None and _outdated(stock, offer.given):
                offer.end(why, lost=True)
            else:
                offer.refuse(why)
            return
        offer.slips = [("form", w) for w in wrong]
        row = {**row, "exhibits": []}
    offer.row = row


# --------------------------------------------------------------------- what an author may not write

#: The marks of this module, and the ways to quote that the slots are for. An apostrophe is none.
_MARKS = re.compile("[⟦⟧]")
#: Every English number word, and the others that say how many or how often. Strict
#: on purpose: a refused reading costs a finding, and a figure that gets out costs the person's trust.
_FIGURE = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen"
    r"|(?:twen|thir|for|fif|six|seven|eigh|nine)ty|(?:dozen|hundred|thousand|million|billion)s?|once|twice|thrice"
    r"|half|both|all|every|most|none|each|out of)\b", re.I)


def _quotes(text: str) -> bool:
    """Whether there is a quotation mark of any kind in *text*. An apostrophe
    stands inside a word or after its last s, and is none."""
    for n, c in enumerate(text):
        before, after = text[n - 1:n], text[n + 1:n + 2]
        if c in "'’" and before.isalnum() and (after.isalnum() or before in "sS"):
            continue
        if c in "'`" or unicodedata.category(c) in ("Pi", "Pf") or any(
                kind in unicodedata.name(c, "") for kind in ("QUOTATION MARK", "CORNER BRACKET")):
            return True
    return False


def _headline(text: str) -> str:
    """For comparing: case and spacing are no difference, and every sign is."""
    return " ".join(text.casefold().split())


def _no_marks(text: str) -> str:
    """The code's own marks inside a stored text, as JSON may write them."""
    return text.replace("⟦", "\\u27e6").replace("⟧", "\\u27e7")


def _words(text: Any) -> list[str]:
    return re.findall(r"\w+", findings._SLOT.sub(" ", str(text or "")).casefold())  # noqa: SLF001


def _gives_away(given: dict, text: Any) -> str | None:
    """What *text* would tell the judge that the judge must not know."""
    if not isinstance(text, str) or not text.strip():
        return "has no words"
    if _MARKS.search(text) or _quotes(text):
        return "has quotation marks or marks of the code's own"
    if any(c.isnumeric() for c in text) or _FIGURE.search(text):
        return "holds a figure"
    said = _words(text)
    for of in (given["text"]["headline"], given["issue"]):  # the whole of it, or eight words in a row
        words = _words(of)
        run = min(8, len(words))
        if run and any(words[i:i + run] == said[k:k + run] for i in range(len(words) - run + 1) for k in range(len(said) - run + 1)):
            return "repeats the headline or the point"
    if any(said == _words(s) for part in given["text"].values() for s in re.split(r"(?<=[.!?])\s+", part or "")):
        return "repeats a sentence of the finding"
    if re.search(r"[.!?]\s+\S|[;:()\n]", text):
        return "says more than one thing"
    return None


def _author(offer: _Offer) -> None:
    """What nobody but code may put into a text, and what may not reach the judge."""
    given = offer.given
    texts = {**{part: given["text"][part] for part in (*NEEDED, "settle")}, **{f"reading {k}": r["text"] for k, r in given["readings"].items()}}
    offer.slips += [(part, "has quotation marks or marks of the code's own. Words and facts from the rows come through slots")
                    for part, text in texts.items() if isinstance(text, str) and (_MARKS.search(text) or _quotes(text))]
    printed = [t.casefold() for t in texts.values() if isinstance(t, str)]
    for key, r in given["readings"].items():
        if any(name in r for name in ("yes", "no", "unclear")):
            continue  # judged before
        odd = _gives_away(given, r["text"])
        if odd is None and not r["text"].casefold().startswith("you "):
            odd = "does not begin with \"you\""
        found = [f"it {odd}"] if odd else []
        for n in r["named"]:
            odd = _gives_away(given, n["words"]) or (
                "is too long" if len(n["words"]) > EVENT_MAX else
                None if any(n["words"].casefold() in t for t in printed) else "is not named in the text in these words")
            found += [f"an event of it {odd}"] if odd else []
        if found:  # A slip of either kind keeps the whole reading from the judge
            offer.slips += [(f"reading {key}", f"cannot be put to the judge: {why}. Leave it out, with all that counts it") for why in found]
            offer.unasked.add(key)


def _slots_out(text: str) -> str:
    return findings._SLOT.sub("7", text)  # noqa: SLF001


def _slips(final: dict, denied: list[str]) -> list[tuple[str, str]]:
    """What code finds wrong with a finished finding, by part."""
    shown, text, slips = final["shown"], final["text"], []
    printed = {k: shown[k] for k in NEEDED} | ({"settle": shown["settle"]["text"]} if shown["settle"] and not final["question"] else {})
    for part, words in printed.items():
        if len(words) > MOST[part]:
            slips.append((part, f"is {len(words)} characters long as printed; at most {MOST[part]}"))
        slips += [(part, w) for w in voice.faults(f"the {part}", _slots_out(text[part]))]
        slips += [(part, f"counts reading {k}, which is true of fewer than two moments; leave it out")
                  for k, r in final["readings"].items() if len(r["yes"]) < 2 and f"{{share:{k}}}" in text[part]]
    readings = {f"reading {key}": r["text"] for key, r in final["readings"].items()}
    for part, words in readings.items():
        if len(words) > READING_MAX:
            slips.append((part, f"is longer than {READING_MAX} characters"))
        slips += [(part, w) for w in voice.faults("the reading", words)]
    slips += [(part, f"names an event that its moment does not show: {e}")
              for part, words in {**{k: text[k] for k in printed}, **readings}.items() for e in denied if e.casefold() in words.casefold()]
    if len(final["exhibits"]) > EXHIBITS:
        slips.append(("form", f"has more than {EXHIBITS} exhibits"))
    return slips


def _compose(stock: Stock, offer: _Offer) -> None:
    """The finished text, once the readings are judged, and what code finds
    wrong with it. An optional part with a slip is cut at once."""
    offer.final, offer.passed, offer.answer = None, None, None
    if offer.slips:  # not as it stands
        return
    row, wrong = findings.resolve(stock, offer.given)
    try:
        if row is None:
            raise ValueError("; ".join(wrong))
        final = findings.compose(row)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        offer.slips.append(("form", f"cannot be put together: {exc}"))
        return
    if secret_scan(json.dumps([final["shown"], final["issue"]], ensure_ascii=False)):
        offer.refuse("it would print something that looks like a secret")
        return
    offer.row, slips = row, _slips(final, offer.denied)
    if optional := {part for part, _why in slips if part not in (*NEEDED, "form")}:
        _cut(offer, optional, final)
        _compose(stock, offer)
        return
    offer.slips = _add(offer.slips, slips)
    if not any(part == "form" for part, _why in slips):
        offer.final = final


def _add(before: list[tuple[str, str]], more: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return list(dict.fromkeys([*before, *more]))


def _cut(offer: _Offer, parts: set[str], final: dict) -> None:
    """Take the optional *parts* out of what is offered. A needed sentence that
    counts a reading which goes is at fault from then on, and has to be mended."""
    given = offer.given
    keys = {p.removeprefix("reading ") for p in parts if p.startswith("reading ")}
    text = dict(given["text"])
    if parts & {"settle", "question"} or any(f"{{share:{k}}}" in (text["settle"] or "") for k in keys):
        text["settle"] = None
        given = {**given, "question": None}
    offer.slips = _add(offer.slips, [(part, f"counts reading {k}, which did not hold and is left out") for part in NEEDED for k in keys
                                     if f"{{share:{k}}}" in text[part]])
    gone = {int(p.split()[1].rstrip(",")) for p in parts if p.startswith("exhibit ")}
    offer.given = {**given, "text": text, "readings": {k: r for k, r in given["readings"].items() if k not in keys}, "exhibits": [
        {k: v for k, v in e.items() if k != "reading" or v not in keys} for n, e in enumerate(given["exhibits"], 1) if n not in gone]}
    used = {k for e in offer.given["exhibits"] for k in e["sets"]} | {r["set"] for r in offer.given["readings"].values()}
    said = " ".join(t for t in text.values() if t)
    quoted = {i for slot, i in findings._SLOT.findall(said) if slot == "quote"}  # noqa: SLF001
    used |= {k for slot, k in findings._SLOT.findall(said) if slot in ("count", "first", "last")}  # noqa: SLF001
    offer.given["sets"] = {k: s for k, s in given["sets"].items() if k in used or quoted.intersection(final["sets"][k]["ids"])}
    offer.history.append({"cut": sorted(parts)})


def _sentences(final: dict) -> list[tuple[str, str]]:
    """Every sentence that is printed, with its part, and marks round what code
    filled in or what stands as it was stored. Two that differ in any sign of
    what is printed differ here."""
    def mark(words: str) -> str:
        return "⟦" + _no_marks(words.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")) + "⟧"

    def marked(text: str) -> str:
        return findings._SLOT.sub(lambda m: mark(final["filled"][m[0]]), text)  # noqa: SLF001

    shown = final["shown"]
    found = [(part, marked(s)) for part in (*NEEDED, "settle") if part in NEEDED or shown["settle"] and not final["question"]
             for s in re.split(r"(?<=[.!?])\s+", final["text"][part]) if s]
    if final["question"]:
        found.append(("question", mark(shown["settle"]["text"])))
    for n, (given, e) in enumerate(zip(final["exhibits"], shown["exhibits"], strict=True), 1):
        if e.get("reading"):
            words = final["readings"][given["reading"]]["text"].rstrip(".") + "."
            share = e["reading"]["text"].removeprefix("In ").removesuffix(words).strip()
            found.append((f"reading {given['reading']}", f"In {mark(share)} {words}"))
        found += [(f"exhibit {n}", mark(e[k])) for k in ("words", "note") if e.get(k)]
        found += [(f"exhibit {n}, case {c}, {told}", mark(case[k])) for c, case in enumerate(e.get("cases") or [], 1)
                  for k, told in (("expected", "what was expected"), ("did", "what they did"), ("now", "what came of it")) if case.get(k)]
    return found


def _beside(stock: Stock, row: dict, denied: list[str]) -> str:
    """What came of its predictions, counted here since their rows say only how they came out, and the events that are barred."""
    ids = {i for s in row["sets"].values() if s["kind"] == "predictions" for i in s["marks"] if stock.predictions[i]["verdict"] != "same"}
    came = [(stock.predictions[i].get("outcome") or {}).get("kind") for i in ids]
    return "\n".join([
        *([f"WHAT CAME OF THE PREDICTIONS THAT WERE NOT RIGHT: of {len(ids)}, {came.count('changed')} changed something in the model, "
           f"{came.count('kept')} changed nothing, {came.count('asked')} led to a question or an argument"] if ids else []),
        *([f"{_NOT_SHOWN}: {'; '.join(denied)}"] if denied else [])])


def _its_rows(stock: Stock, row: dict, denied: list[str]) -> str:
    """What a finding rests on, for the check and the repair. The code's marks
    mean something in the sentences only, and stand nowhere here."""
    return _no_marks("\n".join(["ITS ROWS", findings.rows_for_check(stock, row), *([beside] if (beside := _beside(stock, row, denied)) else [])]))


def _ground(stock: Stock, given: dict, row: dict, denied: list[str]) -> str:
    """What a verdict stands on, to the letter, and on nothing else: all that was
    authored for the finding but its sentences, as it is *given*, and all that the
    check is shown about it but these, with every row of each set. Which slots a
    sentence uses is the sentence's own: its filled words are compared with it."""
    rows = json.loads(findings.rows_for_check(stock, row))
    del rows["templates"], rows["filled"]
    rows["shown"] = (rows["shown"] or {}).get("exhibits")
    return json.dumps([{k: given.get(k) for k in ("sets", "ranks", "readings", "exhibits", "question")}, rows,
                       {k: s["marks"] for k, s in row["sets"].items()}, _beside(stock, row, denied)], ensure_ascii=False, sort_keys=True)


def _looked_up(stock: Stock, offer: _Offer, given: dict) -> tuple[str | None, dict | None, dict]:
    """The ground of *given* on *stock*, None when there is none; the finding, None
    when its text cannot be put together; and its rows, whether it can or not."""
    probe = _Offer(given, old=offer.old)
    _resolve(stock, probe)
    if not probe.row:
        return None, None, {}
    try:
        final = None if probe.slips else findings.compose(probe.row)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        final = None
    return _ground(stock, given, final or probe.row, offer.denied), final, final or probe.row


# -------------------------------------------------------------------------- the writer's input


def _day(row: dict) -> str:
    day = moments.local_day(row.get("at"))
    return day.isoformat() if day else "day not known"


def _moment(m: dict) -> str:
    said = json.dumps(m["quote"], ensure_ascii=False) if m.get("quote") else "(no words)"
    return f"{m['id']} {_day(m)}: {said}" + (f" [clicked: {m['picked']}]" if m.get("picked") else "") + f" | {m.get('situation')}"


def _entry(stock: Stock, entry: dict) -> str:
    """With its rows by their ids and no totals: what they come to is for code to say."""
    lines = [f"{entry['id']}{' (principle)' if entry.get('container') == 'F' else ''}  {entry['title']}", f"  why: {entry.get('because')}",
             *([f"  limits: {entry['limits']}"] if entry.get("limits") else [])]
    for key, label, phrase in (("moments", "for", "acted_on"), ("against", "against", "acted_against")):
        if ids := [m for m in entry.get(key) or [] if m in stock.moments]:
            lines.append(f"  {label} it: {', '.join(ids)}" + (f" (times you {entry[phrase]})" if entry.get(phrase) else ""))
    return "\n".join(lines)


_BY = {"human": "the person", "agent": "an agent", "steward": "the steward", "overseer": "the overseer"}


def _decision(d: dict) -> str:
    by = _BY.get(str((d.get("answer") or {}).get("by")))
    return (f"{d['case']} {_day(d)} {d['actor']}, {d['result']}{f' as {by} has it' if by else ''}, by {', '.join(d['from'])}: "
            f"{d.get('decided') or d.get('about')}")


def _earlier(book: findings.Book) -> list[str]:
    """One line for each finding there was: whoever writes should not offer it
    again. Its slots stay as they were written: what they came to is an answer."""
    out = []
    for row in sorted(book.findings.values(), key=lambda r: str(r["first_at"])):
        how = {"put_away": "the person took it off the page", "settled": "settled in a conversation about it",
               "evidence": "withdrawn, what it rested on changed", "made_way": "made way for a newer one",
               None: "still on the page"}[book.closed(row)]
        ended = (book.ends.get(row["id"]) or book.settlement(row) or {}).get("at")
        out.append(f"- {row['text']['headline']} ({how}{', ' + moments.day_words(ended) if ended else ''})")
    return out


def _sent(stock: Stock) -> dict[str, dict]:
    """What the writer is given: all but those the person has an open draft about."""
    return {i: e for i, e in stock.entries.items() if i not in stock.held}


def _reading(stock: Stock) -> str:
    """The line that says how much the writer has to read."""
    entries = _sent(stock).values()
    n = sum(e.get("container") == "F" for e in entries)
    counts = [f"{k} {word}{'s' * (k != 1)}" for k, word in ((n, "perspective"), (len(entries) - n, "conclusion")) if k]
    return f"reading {' and '.join(counts) or 'the model'} for findings"


def _write_prompt(stock: Stock, book: findings.Book, free: int) -> str:
    """The whole model but for the reasons of predictions, the events of
    decisions, and project and mood. Past the limit, the oldest moments are left
    out, and said to be; counts and first days never come from here."""
    entries = _sent(stock)
    decided = [d for d in stock.decisions.values() if entries.keys() & set(d["from"])]
    cited = {m for e in entries.values() for key in ("moments", "against") for m in e.get(key) or []}
    rows = [_moment(m) for i, m in stock.moments.items() if i in cited]
    predictions = [f"{i} {_day(p)}, {p['verdict']}, {p.get('topic') or 'no heading'}: predicted: {p.get('guessed')} They did: {p.get('did')}"
                   + (f" What came of it: {o['text']}" if (o := p.get("outcome")) and o.get("kind") not in (None, "right", "waiting") else "")
                   for i, p in stock.predictions.items()]
    lines = [("THE PRINCIPLES", [_entry(stock, e) for e in entries.values() if e.get("container") == "F"]),
             ("THE CONCLUSIONS", [_entry(stock, e) for e in entries.values() if e.get("container") != "F"]),
             ("THE DECISIONS (id, day, whose, how it fared, the lines it went by)", list(map(_decision, decided))),
             ("THE PREDICTIONS (id, day, result)", predictions),
             ("QUESTIONS THAT WAIT FOR THE PERSON", [f"q{n} ({', '.join(q['beliefs']) or 'no line named'}): {q['text']}"
                                                    for n, q in enumerate(stock.questions, 1)]),
             ("FINDINGS THERE WERE BEFORE (do not make the same point again)", _earlier(book)),
             ("TODAY", [moments.day_words(chrono.now_iso())])]
    before = [f"{title}\n" + "\n".join(ls) for title, ls in lines if ls]
    tail = [_RECORD, _ask(free)]
    title = "THE MOMENTS (id, day: their words | what was going on)"
    room = LIMITS["write"] - len(SESSION_OPENING) - len(WRITE) - sum(len(p) + 2 for p in (*before, *tail, title)) - 100
    first = len(rows)
    while first and room > len(rows[first - 1]):
        first -= 1
        room -= len(rows[first]) + 1
    seen = "\n".join([title, *([f"({first:,} older ones are not shown.)"] if first else []), *rows[first:]])
    return "\n\n".join([*before, seen, *tail])


# ------------------------------------------------------------------- one sentence, many moments


@dataclass(eq=False)
class _Judging:
    """A reading, with the moments and the events nobody has judged it on yet."""
    key: str
    text: str
    ids: list[str]
    named: list[dict]

    def told(self, stock: Stock) -> str:
        """In the order of their ids, which is none: a row of days could suggest one."""
        shown = sorted({*self.ids, *(n["id"] for n in self.named)})
        return "\n".join([self.text, *(_moment(stock.moments[i]) for i in shown),
                          *(f"EVENT {e}, said of {n['id']}: {n['words']}" for e, n in enumerate(self.named, 1))])

    def take(self, given: dict | None, reading: dict) -> bool:
        """Put the verdicts in *given* into *reading*. False when one is missing or
        given twice: "cannot tell" is something a reader has to have said."""
        said, events = (given or {}).get("moments"), (given or {}).get("events")
        if not isinstance(said, list) or not isinstance(events, list) or not all(isinstance(r, dict) for r in [*said, *events]):
            return False
        votes = {str(m.get("id")): m.get("says") for m in said}
        if len(votes) != len(said) or votes.keys() != {*self.ids, *(n["id"] for n in self.named)} or not all(
                isinstance(v, str) and v in ("yes", "no", "cannot tell") for v in votes.values()):
            return False
        shown = _whole(events, "e", range(1, len(self.named) + 1))
        if shown is None or not all(isinstance(e.get("holds"), bool) for e in shown):
            return False
        for name, vote in (("yes", "yes"), ("no", "no"), ("unclear", "cannot tell")):
            reading[name] = [*(reading.get(name) or []), *(i for i in self.ids if votes[i] == vote)]
        holds = {(n["id"], n["words"]): e["holds"] for n, e in zip(self.named, shown, strict=True)}
        reading["named"] = [{**n, "holds": holds[n["id"], n["words"]]} if (n["id"], n["words"]) in holds else n
                            for n in reading.get("named") or []]
        return True


def _alone(found: Any, key: str, n: int) -> dict | None:
    """The one answer in *found* with the number *n*; None when there is none, or a second."""
    mine = [i for i in found if isinstance(i, dict) and type(i.get(key)) is int and i[key] == n] if isinstance(found, list) else []
    return mine[0] if len(mine) == 1 else None


def _whole(found: Any, key: str, numbers: Iterable[int]) -> list[dict] | None:
    """The answers with these *numbers* in their order; None unless *found* holds each once and nothing else."""
    given = [_alone(found, key, n) for n in numbers]
    whole = [g for g in given if g is not None]
    return whole if isinstance(found, list) and len(found) == len(given) == len(whole) else None


def _to_judge(offer: _Offer) -> list[_Judging]:
    found = []
    for key, r in offer.row["readings"].items():
        judged = {i for name in ("yes", "no", "unclear") for i in r.get(name) or []}
        ids = [i for i in offer.row["sets"][r["set"]]["marks"] if i not in judged]
        named = [n for n in r.get("named") or [] if "holds" not in n]
        if (ids or named) and key not in offer.unasked:
            found.append(_Judging(key, r["text"], ids, named))
    return found


# -------------------------------------------------------------------------------- the run


class _Run:
    def __init__(self, home: Path, kind: str, say: Callable[[str], Any], *, dry: bool = False) -> None:
        self.home, self.kind, self.say, self.dry = home, kind, say, dry
        self.id = "frun-" + uuid.uuid4().hex[:8]
        self.spent = _Bookings(home)
        self.rechecks = _Rechecks(home)
        self.calls = 0
        self.writing = usage.Tag("user-model.findings-write")
        self.extra = False                #: its writing run is the one for an empty page
        self.had: int | None = None       #: the calls that were left when it first asked
        self.chars: dict[str, int] = {}

    def left(self) -> int:
        """The calls it may still make: of those of the last hours, and of the
        ones that were left when it began. What falls out of the hours while it
        runs is the next run's."""
        now = self.spent.calls_left(self.kind)
        self.had = now if self.had is None else self.had
        return max(0, min(now, self.had - self.calls))

    def send(self, which: str, doctrine: str, prompt: str, *, stores: bool = False, about: Iterable[_Offer] = ()) -> dict:
        """One call, measured as it goes out. *stores* books a writing run too.
        For the altered findings it is *about*, this night is put down.

        D. A booking is a call that may have been sent. It is made before the
        call, so that one that fails or is cut short is spent all the same.
        Only what is known never to have begun is taken back, and with it what
        the receipt says of it."""
        size = len(doctrine) + len(SESSION_OPENING) + 2 + len(prompt)
        if size > LIMITS[which]:
            raise TooLong(f"{size:,} characters to send, and {LIMITS[which]:,} are allowed")
        start = self.calls
        if which == "write":
            self.writing = usage.Tag("user-model.findings-write")
        request = self.writing if which in ("write", "repair") else None

        def book():
            if self.left() < 1:
                raise self.no_calls(1)
            self.put_down(about)
            writing = stores and self.calls == start
            back = self.spent.book({self.kind: SPAN, **({"extra" if self.extra else "writes": WEEK} if writing else {})})
            before = self.calls, dict(self.chars)
            self.calls += 1
            self.spent.calls_left(self.kind)
            if writing:
                (self.spent.extra_left if self.extra else self.spent.writes_left)()
            self.chars[which] = self.chars.get(which, 0) + size

            def undo():
                back()
                self.calls, self.chars = before

            return undo

        try:
            with reserved(book):
                return as_json(answer(self.home, task=TASKS[which], name=f"findings-{which}-{int(time.time()):x}-{self.calls}",
                                      doctrine=doctrine, prompt=prompt, timeout=TIMEOUTS[which], request=request), pairs=_once)
        except CallFailed as exc:
            if exc.environment:
                raise Stop("no_model", str(exc)) from exc
            raise

    def put_down(self, offers: Iterable[_Offer]) -> None:
        """This night is used for those of *offers* that are altered findings. A dry run uses none."""
        for offer in offers:
            if not self.dry and offer.old is not None and offer.altered and not offer.counted:
                offer.counted = self.rechecks.count(offer.old)

    def no_calls(self, needed: int) -> Stop:
        """Why it stops when at least *needed* more would have to be made."""
        usage.limit(CALLS[self.kind], left=needed, home=self.home)
        most, whose = settings.resolve_int(self.home, CALLS[self.kind]), "one night" if self.kind == "night" else "runs by hand"
        return Stop("call_limit", f"This needed at least {needed} more call{'s' * (needed != 1)} to the model, and {self.left()} of the {most} "
                                  f"that {whose} may make{'' if self.kind == 'night' else f' in {SPAN // 3600} hours'} were left.")

    def fit(self, which: str, doctrine: str, form: str, blocks: list[tuple[_Offer, str]]) -> tuple[list[tuple[_Offer, str]], list[_Offer]]:
        """The blocks that go into one call, in their order, and the offers that
        are left over for another. One that no call could hold is refused at once."""
        room = most = LIMITS[which] - len(doctrine) - len(SESSION_OPENING) - len(form) - len(_RECORD) - 100
        inside, left = [], []
        for offer, block in blocks:
            size = len(block) + 20  # its heading and number
            if size > most:
                offer.outgrown(f"it takes {size:,} characters to {_DOES[which]} it, and no call holds more than {max(most, 0):,}")
            elif size <= room:
                room -= size
                inside.append((offer, block))
            else:
                left.append(offer)
        return inside, left

    # ---------------------------------------------------------------- the four sessions

    def write(self, stock: Stock, book: findings.Book, free: int, *, stores: bool) -> list[_Offer]:
        found = self.send("write", WRITE, _write_prompt(stock, book, free), stores=stores).get("findings")
        if not isinstance(found, list) or not all(map(_formed, found)):  # an empty list is an answer, and this is none
            raise CallFailed("The answer held no list of findings.")
        return [_Offer(_taken(f, stock, self.id), history=[{"offered": f}], nights=[time.time()]) for f in found[:free + SPARE]]

    def judge(self, stock: Stock, offers: list[_Offer], *, all_of_them: bool = False) -> None:
        """Whether each reading is true of each of its moments, and whether each
        event it names happened there. Only what was not judged before is asked.
        *all_of_them* as for :meth:`check`."""
        todo: dict[int, list[_Judging]] = {}
        blocks = []
        for offer in _in_running(offers):
            if asked := _to_judge(offer):
                todo[id(offer)] = asked
                blocks.append((offer, "\n\n".join(f"SENTENCE 000: {a.told(stock)}" for a in asked)))
        while blocks:
            inside, left = self.fit("rows", JUDGE, _JUDGED, blocks)
            if not all_of_them or not inside:
                for offer in left:
                    offer.wait("its moments did not fit into the call that judges them")
                left = []
            if inside:
                self._judge(stock, [(offer, todo[id(offer)]) for offer, _block in inside])
            blocks = [(o, b) for o, b in blocks if o in left]

    def _judge(self, stock: Stock, inside: list[tuple[_Offer, list[_Judging]]]) -> None:
        asked = [a for _offer, some in inside for a in some]
        try:
            found = self.send("rows", JUDGE, "\n\n".join([
                *(f"SENTENCE {n}: {a.told(stock)}" for n, a in enumerate(asked, 1)), _RECORD, _JUDGED]),
                about=[offer for offer, _some in inside]).get("sentences")
        except (CallFailed, TooLong) as exc:
            for offer, _some in inside:
                offer.wait(str(exc), useless=_answered(exc))
            return
        numbers = {id(a): n for n, a in enumerate(asked, 1)}
        for offer, some in inside:
            readings = {k: dict(r) for k, r in offer.given["readings"].items()}
            if not all([a.take(_alone(found, "n", numbers[id(a)]), readings[a.key]) for a in some]):
                offer.wait("the verdicts on its moments were not whole", useless=True)
                continue
            offer.given = {**offer.given, "readings": readings}
            offer.denied = list(dict.fromkeys([*offer.denied, *(n["words"] for r in readings.values() for n in r.get("named") or []
                                                                if n.get("holds") is False)]))
            offer.history.append({"judged": readings})

    def check(self, stock: Stock, offers: list[_Offer], *, all_of_them: bool = False) -> None:
        """Hold the finished text against the rows, all but the sentences that
        held already. *all_of_them* takes as many calls as that needs. Otherwise
        it is one, and what does not fit is left for the next."""
        blocks = []
        for offer in _in_running(offers):
            if offer.final and offer.passed is None and not offer.faults:
                course, sentences = offer.course, _sentences(offer.final)
                same = course.ground == _ground(stock, offer.given, offer.final, offer.denied)
                course.marked, left_out = course.match(sentences) if same else (frozenset(), [])
                gone = [f"- ({part}) {text}" for part, text in left_out if course.marked]
                block = "\n\n".join(["\n".join(_numbered(sentences, course.marked)), *(["\n".join(["NO LONGER THERE", *gone])] if gone else []),
                                     _its_rows(stock, offer.final, offer.denied)])
                if len(block) > ONE_CHECK:  # a new one can only be offered again, with fewer rows
                    offer.outgrown(f"there are {len(block):,} characters to check, and {ONE_CHECK:,} are allowed for one finding")
                    continue
                blocks.append((offer, block))
        while blocks:
            inside, left = self.fit("text", CHECK, _CHECKED, blocks)
            if inside:
                self._check(stock, inside)
            if not all_of_them or not inside:
                break
            blocks = [(o, b) for o, b in blocks if o in left]

    def _check(self, stock: Stock, inside: list[tuple[_Offer, str]]) -> None:
        """Each finding is judged by its own answers alone."""
        try:
            found = self.send("text", CHECK, "\n\n".join([
                *(f"FINDING {n}\n{block}" for n, (_offer, block) in enumerate(inside, 1)), _RECORD, _CHECKED]),
                about=[offer for offer, _block in inside]).get("findings")
        except (CallFailed, TooLong) as exc:
            for offer, _block in inside:
                offer.wait(str(exc), useless=_answered(exc))
            return
        for n, (offer, _block) in enumerate(inside, 1):
            assert offer.final is not None
            said, sentences, course = _alone(found, "n", n), _sentences(offer.final), offer.course
            closed = [headline for headline, _issue, _how in json.loads(findings.rows_for_check(stock, offer.final))["closed"]]
            found_out = None if said is None else _judgement(said, sentences, closed, course.marked)
            if said is None or found_out is None:
                offer.wait("the answer about its text was not whole", useless=True)
                continue
            faults, bad = found_out
            offer.history.append({"checked": said, "text": {k: offer.final["shown"][k] for k in NEEDED}, "held_before": sorted(course.marked)})
            offer.faults, offer.answer = faults, (said, sentences, closed, course.marked)
            course.ground, course.seen = _ground(stock, offer.given, offer.final, offer.denied), sentences
            course.verdict_on = [(course.ground, offer.given)]
            course.held = frozenset(n for n, one in enumerate(sentences) if one not in [sentences[s - 1] for s in bad])
            course.failed.append(len(bad))
            if offer.no is None and not course.repairs and faults:
                offer.no = offer.answer, course.verdict_on, _wrong(offer)
            if said["repeats"]:
                offer.end(f"makes the same point as an earlier finding: {said['repeats']}")
            elif not said["worth_reading"]:
                offer.end(f"is not worth reading: {said['why_not']}")
            elif not faults and len(course.held) == len(sentences):
                offer.passed = sentences

    def repair(self, stock: Stock, failed: list[_Offer]) -> None:
        """One try at what failed, with its rows and what is wrong. All that is
        shown of an offer is of the offer as it is now, after any cut. The readings
        stay as they were judged. What does not fit is left for the next. Whatever
        goes wrong here says nothing against a finding that stands."""
        blocks = []
        for offer in failed:
            told = {k: offer.given[k] for k in ("issue", "text", "question", "sets", "ranks", "readings", "exhibits")}
            course, printed = offer.course, ""
            ground, final, row = _looked_up(stock, offer, offer.given)
            if final is not None and offer.final is not None:
                sentences = _sentences(final)
                held = course.match(sentences)[0] if ground == course.ground else ()
                printed = "AS PRINTED\n" + "\n".join(line.partition(". ")[2] for line in _numbered(sentences, held)) + "\n\n"
            course.verdict_on = [*(course.verdict_on[:1] if offer.faults else []), (ground, offer.given)]  # it may drop it on these
            blocks.append((offer, f"{json.dumps(told, ensure_ascii=False)}\n\n{printed}WHAT IS WRONG WITH IT\n"
                           + "\n".join(f"- {part}: {why}" for part, why in [*offer.slips, *offer.faults])
                           + f"\n\n{_its_rows(stock, {**(row or offer.row), 'shown': None}, offer.denied)}"))
        inside, _left = self.fit("repair", REPAIR, _REPAIRED, blocks)
        if not inside:
            return
        try:
            found = self.send("repair", REPAIR, "\n\n".join([
                *(f"FINDING {n}\n{block}" for n, (_offer, block) in enumerate(inside, 1)), _RECORD, _REPAIRED]),
                about=[offer for offer, _block in inside]).get("findings")
        except (CallFailed, TooLong) as exc:
            for offer, _block in inside:
                offer.wait(str(exc), useless=_answered(exc))
            return
        for n, (offer, _block) in enumerate(inside, 1):
            given = _alone(found, "n", n)
            offer.history.append({"faults": [*offer.slips, *offer.faults], "repaired": given})
            if _drops(given):
                offer.end("dropped by the repair: " + "; ".join(why for _part, why in [*offer.slips, *offer.faults]), dropped=given)
            elif given is not None and _formed(given) and given.get("drop") in (None, False):
                self._mended(stock, offer, given)
            else:
                offer.wait("the answer that was to mend it was not whole", useless=True)

    def _mended(self, stock: Stock, offer: _Offer, given: dict) -> None:
        before = offer.given
        offer.course.slips(offer.slips)
        new = _taken(given, stock, self.id, **{k: before[k] for k in ("id", "version", "at", "first_at")})
        new["question"] = before["question"] if given.get("question") else None  # never another one
        asked = given.get("readings") if isinstance(given.get("readings"), dict) else {}
        new["readings"] = {k: r for k, r in before["readings"].items() if k in asked and k not in offer.unasked}
        new["rests_on"] = before["rests_on"]
        if isinstance(new["sets"], dict):
            new["sets"] = {**new["sets"], **{r["set"]: before["sets"][r["set"]] for r in new["readings"].values()}}
        offer.given, offer.slips, offer.faults, offer.unasked = new, [], [], set()
        offer.course.repairs += 1
        offer.course.checks = len(offer.course.failed)
        _resolve(stock, offer)
        if offer.over is None:
            _author(offer)
            _compose(stock, offer)
        offer.course.slips(offer.slips)
        if offer.over == "withdrawn":
            offer.refuse(str(offer.why))


def _reason(why: Any, *, needed: bool) -> bool:
    """Whether *why* is there as it has to be: null is an answer where none is *needed*."""
    return isinstance(why, str) and bool(why.strip()) if needed else why is None or isinstance(why, str)


def _drops(given: dict | None) -> bool:
    """Whether the repair gave the finding up, and did not mend it as well."""
    return given is not None and given.get("drop") is True and given.keys() <= {"n", "drop"}


def _numbered(sentences: list[tuple[str, str]], held: Iterable[int]) -> list[str]:
    return [f"{s}. {'HELD ' * (s in held)}({part}) {text}" for s, (part, text) in enumerate(sentences, 1)]


def _says_no(answer: tuple[dict, list[tuple[str, str]], list[str], frozenset[int]] | None) -> bool:
    found = _judgement(*answer) if answer else None
    return answer is not None and found is not None and bool(found[0] or answer[0]["repeats"] or not answer[0]["worth_reading"])


def _judgement(given: dict, sentences: list[tuple[str, str]], closed: list[str],
               held: frozenset[int]) -> tuple[list[tuple[str, str]], set[int]] | None:
    """What the check found wrong, by part, and the numbers of the sentences it
    is wrong with. None when the answer is not whole: each sentence once but for
    the numbers marked as *held*, every field of the kind that was asked for, a
    "no" with its reason, and as a repeat only one of the *closed* headlines it
    was shown. A verdict on one that held was not asked for, and is none: all
    that can be said of it, once, is that a change has undone it. That can be
    said of no other."""
    asked = [s for s in range(1, len(sentences) + 1) if s not in held]
    said, undone = given.get("sentences"), given.get("undone")
    if isinstance(said, list):
        said = [r for r in said if not (isinstance(r, dict) and type(r.get("s")) is int and r["s"] in held)]
    rows = _whole(said, "s", asked)
    repeats, worth = given.get("repeats", 0), given.get("worth_reading")
    if rows is None or not isinstance(given.get("to_them"), bool) or not isinstance(worth, bool):
        return None
    if repeats is not None and (not isinstance(repeats, str) or _headline(repeats) not in map(_headline, closed)):
        return None
    if not _reason(given.get("why_not", 0), needed=not worth):
        return None
    if not isinstance(undone, list) or not all(isinstance(u, dict) and type(u.get("s")) is int and u["s"] in held
                                               and _reason(u.get("why"), needed=True) for u in undone):
        return None
    if len({u["s"] for u in undone}) < len(undone):
        return None
    faults, bad = [], set()
    for s, row in zip(asked, rows, strict=True):
        part, text = sentences[s - 1]
        outside, verdict = row.get("outside"), row.get("verdict")
        if verdict not in ("holds", "more", "wrong") or not _reason(row.get("why", 0), needed=verdict != "holds"):
            return None
        if not isinstance(outside, list) or not all(isinstance(o, str) and o.strip() for o in outside):
            return None
        if verdict != "holds":
            what = "says more than the rows do" if verdict == "more" else "is wrong"
            faults.append((part, f"{what}: {text} {_short(row.get('why'))}".strip()))
            bad.add(s)
        if outside:
            faults.append((part, f"gives a fact outside a slot: {_short('; '.join(outside))}"))
            bad.add(s)
    for u in undone:
        part, text = sentences[u["s"] - 1]
        faults.append((part, f"held, and does not after what was changed: {text} {_short(u['why'])}"))
        bad.add(u["s"])
    if not given["to_them"]:
        faults.append(("lead", "the text does not speak to the person as \"you\" throughout, or does not name who else it means"))
    return faults, bad


def _wrong(offer: _Offer) -> str:
    return "; ".join(f"{part}: {why}" for part, why in [*offer.slips, *offer.faults])


def _through(run_: _Run, stock: Stock, offers: list[_Offer], *, repairing: bool, check_only: bool) -> None:
    """Judge the moments, fill in the text, and check it. What fails is cut or,
    where *repairing*, mended, and then checked again as it will be stored. When
    this is through, each is kept or refused, but for those that nothing usable
    was heard about, and those the first check had no room for. It is through
    when a round needs no call any more, or the calls are used up (S-290)."""
    for offer in offers:
        waits = offer.over is not None
        _resolve(stock, offer)
        if offer.over is None:
            _author(offer)
        elif not waits:
            offer.unsaid = offer.why
    run_.judge(stock, offers, all_of_them=check_only)
    for offer in _in_running(offers):
        _compose(stock, offer)
        offer.unsaid = _wrong(offer) or None
    run_.check(stock, offers, all_of_them=check_only)
    before = None if check_only else -1
    while before is not None and run_.calls > before:
        before = run_.calls if repairing else None
        _mend(run_, stock, offers, repairing)
    for offer in _in_running(offers):
        if not (offer.slips or offer.faults):
            if offer.passed is None:
                why = "it did not fit into the call that checks the text"
                offer.refuse(why) if offer.course.seen else offer.wait(why)
        elif check_only:
            offer.end(_wrong(offer))
        elif repairing and offer.course.mending_helps or not offer.slips and not any(part in NEEDED for part, _why in offer.faults):
            offer.refuse(_wrong(offer))  # it could have been mended or cut once more: no "no" to one that stands
        else:
            _give_up(stock, offer)


def _last_word(offers: Iterable[_Offer]) -> None:
    """What becomes of a finding that stands when its recheck came to no good
    end: a repair that did not cure it, was no use or was never reached, or a
    mended text that was not let in. If the check faulted any of it as it
    stands, that "no" still holds, and it ends. So does one that code cannot
    put together, when what it says was altered."""
    for offer in offers:
        sound = offer.over is None and offer.passed is not None and not (offer.slips or offer.faults)
        if offer.old is None or offer.over not in (None, "could_not") or sound:
            continue
        if offer.no is not None:
            offer.answer, offer.course.verdict_on, why = offer.no
            offer.useless = False
            offer.end(why)
        elif offer.unsaid is not None and offer.altered:
            offer.end(offer.unsaid, lost=True)


def _give_up(stock: Stock, offer: _Offer) -> None:
    """A text that only the repair spoiled says nothing against the version that stands."""
    spoiled = bool(offer.slips) and offer.course.repairs > 0
    if not spoiled and (offer.faults or offer.old is not None and _outdated(stock, offer.given)):
        offer.end(_wrong(offer), lost=not offer.faults)
    else:
        offer.refuse(_wrong(offer))


def _mend(run_: _Run, stock: Stock, offers: list[_Offer], repairing: bool) -> None:
    """One round: cut, give up or repair what failed, and check what has no verdict yet."""
    failed = []
    for offer in _in_running(offers):
        if offer.final and (optional := {part for part, _why in offer.faults if part not in NEEDED}):
            _cut(offer, optional, offer.final)
            offer.faults = [f for f in offer.faults if f[0] in NEEDED]
            if not offer.faults and not offer.slips:
                _compose(stock, offer)
        if not (offer.slips or offer.faults):
            continue
        if repairing and offer.course.mending_helps:
            failed.append(offer)
        else:
            _give_up(stock, offer)
    short = run_.no_calls(2) if failed and run_.left() < 2 else None
    if failed and short is None:
        run_.repair(stock, failed)
    run_.check(stock, offers)
    if short is not None:
        raise short


def _as_checked(stock: Stock, offer: _Offer) -> bool:
    """Whether the ledger as it is gives what the last verdict on *offer* was
    given on. No verdict, good or bad, comes into the ledger without this. For one
    that is to be stored the sentences and slots are asked for as well."""
    fresh = None
    for then, given in offer.course.verdict_on:
        ground, fresh, _row = _looked_up(stock, offer, given)
        if ground is None or ground != then:
            return False
    if not offer.course.verdict_on:
        return False
    return offer.over is not None or (fresh is not None and offer.final is not None and _sentences(fresh) == offer.passed
                                      and fresh["filled"] == offer.final["filled"])


def _overtaken(stock: Stock, offer: _Offer) -> bool:
    """Whether the reason to take a finding off is not there any more: for lost
    evidence, that it is back; for a verdict, that it was given on something else."""
    if offer.lost and offer.altered and offer.unsaid is not None and stock.digest == offer.looked_on:
        return False
    return not (_outdated(stock, offer.first) if offer.lost else _as_checked(stock, offer))


def _door(offer: _Offer, stock: Stock, there: Iterable[dict]) -> dict | None:
    """A. The only way into the ledger, and the only place that says what may
    pass. Whatever happened on the way here, a repair that stopped, a ceiling, a
    login, all of it is asked again now: code finds nothing wrong, the check
    found nothing wrong with these very sentences, what they rest on and were
    held against is still the same, and whoever reads the ledger takes the row
    for a finding, by that reader's own rule and not by one of the writer's.
    Nothing makes way for a row the page would pass over. *there* are the findings that
    stand, each as it will after this commit.

    C. An offer keeps its id while it waits, and one that is in the ledger
    under that id, or whose headline stands already, is not stored again."""
    final = offer.final
    if offer.over is not None:
        return None
    if final is None or offer.slips or offer.faults or _slips(final, offer.denied) or offer.passed != _sentences(final):
        offer.wait("it did not get through every check")
        return None
    book: findings.Book = getattr(stock, "book", findings.Book())
    now, wrong = findings.resolve(stock, offer.given)
    if now is None:
        offer.refuse("; ".join(wrong))
        offer.overtaken = True  # it could be put together when it was checked
    elif now["inputs"] != final["inputs"] or not _as_checked(stock, offer):
        offer.wait("something it was held against changed while it was being checked")
        offer.overtaken = True
    elif offer.old is None and final["id"] in book.findings:
        offer.refuse("it was stored before")
    elif any(r["id"] != final["id"] and _headline(r["shown"]["headline"]) == _headline(final["shown"]["headline"]) for r in there):
        offer.refuse("a finding with this headline stands already")
    elif not findings.readable(final):
        offer.refuse("the page could not read it as it would be stored")
    return final if offer.over is None else None


# --------------------------------------------------------------------------- what is due


def _protected(book: findings.Book, row: dict, now: datetime) -> bool:
    """The person is talking about it: it stays as it is."""
    thread = book.threads.get(row["id"])
    if thread is None:
        return False
    said = chrono.to_dt(thread.last_said)
    return thread.draft_open or said is not None and now - said < TALKING


def _now() -> datetime:
    now = chrono.to_dt(chrono.now_iso())
    assert now is not None
    return now


@dataclass
class _Look:
    """What there is to do about the findings there are, on one look at the ledger."""
    gone: list[dict] = field(default_factory=list)       #: what they rested on changed
    settled: list[dict] = field(default_factory=list)    #: they make room for others now
    changed: list[dict] = field(default_factory=list)    #: rows were added or altered: due for a check
    altered: dict[str, int] = field(default_factory=dict)            #: which may say something that is not so any more, and in what version
    standing: list[dict] = field(default_factory=list)   #: they keep their place, the changed ones included
    waiting: list[dict] = field(default_factory=list)    #: they stand too, off a full page, and hold no place
    old: list[dict] = field(default_factory=list)        #: standing ones that may make way, the oldest first


def _talks(book: findings.Book) -> dict[str, str]:
    return {k: t.disc for k, t in book.threads.items()}


def _look(stock: Stock, book: findings.Book, talks: dict[str, str] | None = None) -> _Look:
    """*talks* are the conversations there were when the run began. One that was
    opened since keeps its finding as it is, before anything is said in it."""
    found, now = _Look(), _now()
    on_page = {k for k, p in findings.places(book, stock).items() if p.on_page}
    for row in sorted(book.findings.values(), key=lambda r: str(r["first_at"])):
        closed = book.closed(row)
        opened = talks is not None and row["id"] in book.threads and talks.get(row["id"]) != book.threads[row["id"]].disc
        talking = opened or _protected(book, row, now)
        if closed == "settled" and row["id"] not in book.ends:
            found.settled.append(row)
        if closed in ("settled", "put_away") or closed and not talking:  # one they talk about stands again
            continue
        gone, altered, added = findings.sort_changes(stock, row)
        if altered and not gone:
            found.altered[row["id"]] = row["version"]
        if gone and not talking:
            found.gone.append(row)
        elif row["id"] not in on_page:
            found.waiting.append(row)  # it is checked once it has a place: a new version would take one
        else:
            found.standing.append(row)
            if talking:
                continue
            # One the person is changing waits for that.
            if (altered or added) and not stock.held.intersection(findings.followed(stock, row)["rests_on"]):
                found.changed.append(row)
            taken = chrono.to_dt(row["first_at"])
            if taken and now - taken >= KEEPS:
                found.old.append(row)
    return found


_GONE = "What this finding rested on has changed."
_FAILED = "Self-learn has more to go by since then, and this no longer holds as it was written."
_UNCONFIRMED = "Something this finding says has changed, and self-learn could not confirm it on several nights."


def _tries(home: Path) -> int:
    """On how many later nights an offer that waits is tried again, before it is let go."""
    return settings.resolve_int(home, "user_model.findings_tries")


def _let_go(offers: Iterable[_Offer], tries: int) -> list[dict]:
    """End the new offers that wait and have been tried on all their nights,
    whatever kept them from being finished. What is said of one in the ledger is
    no word of its own, since none of it passed."""
    gone = []
    for offer in offers:
        if offer.over == "pending" and len(offer.nights) > tries:
            offer.refuse("It could not be finished, not on the night it was written and not on "
                         + ("the later one." if tries == 1 else f"{tries} later ones."))
            gone.append({"id": offer.given["id"], "why": offer.why})
    return gone


def _tried(offers: Iterable[_Offer], tries: int) -> None:
    """Count this night for offers that waited. It is counted before anything is
    sent, so that a run that dies has used it. One that had all its nights is not
    tried again, and one that had its turn this night waits for the next, however
    many runs there are."""
    for offer in offers:
        if len(offer.nights) > tries:
            offer.wait("it was tried on all the nights it has")
        elif time.time() - offer.nights[-1] < SPAN:
            offer.wait(offer.why or "it was tried this night, and has its next turn on another")
        else:
            offer.nights.append(time.time())


def _rows(home: Path, offers: list[_Offer], talks: dict[str, str], receipt: dict, stock: Stock, book: findings.Book) -> list[dict]:
    """Everything the run adds to the file, worked out under the ledger lock on
    what is there by then. An offer comes in through `_door` alone, and not when
    the person has acted on the finding since."""
    look = _look(stock, book, talks)
    out = [findings.ended(r, "evidence", _GONE) for r in look.gone] + [findings.ended(r, "settled") for r in look.settled]
    checked: dict[str, dict] = {r["id"]: {"version": r["version"], "result": "withdrawn"} for r in look.gone}
    standing = {r["id"]: r for r in look.standing}
    due = {r["id"]: r for r in look.changed}
    renewed: dict[str, dict] = {}

    def not_taken(offer: _Offer) -> None:
        """What was found out about it counts for nothing, so this run has used no night for it either."""
        if offer.old is not None and offer.counted:
            offer.counted = False
            with contextlib.suppress(Stop):  # then it stays put down
                _Rechecks(home).give_back(offer.old)

    for offer in offers:
        if (old := offer.old) is None:
            continue
        if (due.get(old["id"]) or {}).get("version") != old["version"]:
            if offer.over != "could_not":
                offer.wait("the person did something with it, or it changed, while it was being checked")
            offer.useless = False
            not_taken(offer)
            continue  # whatever holds of it now was seen to above, or by the person
        if offer.went != findings.destinations(stock, old):
            offer.wait("what it rests on became something else while it was being checked")
            not_taken(offer)
            checked[old["id"]] = {"version": old["version"], "result": offer.over}
            continue
        final = _door(offer, stock, [*standing.values(), *look.waiting])
        _last_word([offer])
        if offer.over == "withdrawn" and _overtaken(stock, offer):
            offer.wait("something changed while it was being checked, and the verdict was on what there was before")
            offer.overtaken = True
        if final:
            renewed[old["id"]] = standing[old["id"]] = findings.renewal(stock, old, final)
        elif offer.over == "withdrawn":
            out.append(findings.ended(old, "evidence", _FAILED))
            standing.pop(old["id"])
        elif offer.overtaken:
            not_taken(offer)
        elif old["id"] in look.altered:
            # What it says may be untrue by now, so it does not wait for ever, as one with more rows does.
            nights, most = len(_Rechecks(home).nights(old)), _tries(home)
            usage.limit("user_model.findings_tries", max(nights - 1, 0), left=int(nights > most), left_as="dropped", item=old["id"], value=most, home=home)
            if nights > most:
                offer.over, offer.why, offer.useless = "withdrawn", _UNCONFIRMED, False
                out.append(findings.ended(old, "evidence", _UNCONFIRMED))
                standing.pop(old["id"])
        checked[old["id"]] = {"version": old["version"] + (offer.over is None), "result": offer.over or "kept"}
    cut_short = {o.given["id"] for o in offers if o.unfinished}  # these stay, and make no way in this run
    old_ones = [r for r in look.old if r["id"] in standing and r["id"] not in cut_short]
    kept = 0
    new = [o for o in offers if o.old is None]
    for offer in new:
        final = _door(offer, stock, [*standing.values(), *look.waiting])
        if final is None:
            continue
        need = len(standing) - PLACES + 1
        if need > len(old_ones):
            offer.refuse("there was no place for it")
            continue
        for leaving in old_ones[:max(need, 0)]:
            old_ones.remove(leaving)
            out.append(findings.ended(leaving, "made_way"))
            standing.pop(leaving["id"])
            if renewed.pop(leaving["id"], None):  # its last version is the one people saw
                checked[leaving["id"]] = {"version": leaving["version"], "result": "withdrawn"}
        standing[final["id"]] = final
        out.append(final)
        kept += 1
    out += renewed.values()
    let_go = _let_go(new, tries := _tries(home))
    for offer in new:
        if offer.nights and (offer.over == "pending" or any(g["id"] == offer.given["id"] for g in let_go)):
            usage.limit("user_model.findings_tries", len(offer.nights) - 1, left=int(offer.over != "pending"), left_as="dropped",
                        item=offer.given["id"], value=tries, home=home)
    # What was looked at is only what was checked: while something waits, was let go or was cut short, the model has not been read through.
    receipt.update(checked=checked, kept=kept, refused=sum(o.over == "refused" for o in new), offered=len(new),
                   wrote=receipt["wrote"] and not let_go and not any(o.over == "pending" for o in new) and not any(o.unfinished for o in offers), let_go=let_go)
    if not (out or checked or let_go or receipt["wrote"]):
        return []  # a run that came to nothing is told of in the cache only: a stored one is a look that was taken
    return [*out, {"op": "run", "at": chrono.now_iso(), **receipt}]


# ------------------------------------------------------------------------------- the door


def _from_file(path: Path) -> list[dict]:
    """What *path* offers: a list, or ``{"findings": [...]}``. Whatever else
    stands in one (``name``, ``expect``) is handed on to the report. The file is
    read here alone, and once, before anything is locked, booked or sent."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise model_page.PageError(f"Self-learn could not read {path}: {exc}") from exc
    given = found.get("findings") if isinstance(found, dict) else found
    if not isinstance(given, list) or not all(isinstance(f, dict) for f in given):
        raise model_page.PageError(f"{path} holds no list of findings.")
    return given


def _report(offer: _Offer, stock: Stock) -> dict:
    """One offer, for whoever reads a dry run against the rows."""
    offered = offer.history[0].get("offered") or {} if offer.history else {}
    return {"id": offer.given["id"], "name": offered.get("name"), "result": offer.over or "kept", "no_verdict": offer.no_verdict, "why": offer.why, "expected": offered.get("expect"), "faults": [*offer.slips, *offer.faults], "steps": offer.history,
            "replaces": offer.old["id"] if offer.old else None, "shown": offer.final["shown"] if offer.final else None,
            "sentences": _sentences(offer.final) if offer.final else None,
            "rows": json.loads(findings.rows_for_check(stock, offer.final or offer.row)) if offer.row else None}


def _describe(home: Path, done: dict[str, Any]) -> str:
    if done["dry"]:
        waiting = done["offered"] - done["kept"] - done["refused"]
        others = [f"{n} {what}" for n, what in ((done["refused"], f"{'was' if done['refused'] == 1 else 'were'} refused"),
                                                (waiting, "got no verdict")) if n]
        said = (f"Nothing was stored. {done['kept']} of {done['offered']} offered findings passed every check"
                + (f", {others[0]}" if len(others) > 1 else "") + (f" and {others[-1]}" if others else "") + ".")
    elif done["reason"] == "write_limit":
        n = (spent := _Bookings(home)).writes() + spent.extra()
        said = (f"Findings were written {'once' if n == 1 else f'{n} times'} in the last seven days, and the settings allow no more. Nothing was written now."
                if settings.resolve_int(home, "user_model.findings_runs_per_week") else "The settings allow no new findings. Nothing was written now.")
    elif not done["calls"] and not done["problem"]:
        said = "There was nothing to write or check."
    else:
        said = f"{done['kept']} of {done['offered']} new findings were kept."
        counts = {r: sum(c["result"] == r for c in done["checked"].values()) for r in ("kept", "withdrawn", "could_not")}
        if any(counts.values()):
            said += " Of those on the page, " + ", ".join(f"{n} {w}" for r, w in (
                ("kept", "still hold"), ("withdrawn", "were taken off"), ("could_not", "could not be checked")) if (n := counts[r])) + "."
    return f"{said} {done['problem']}" if done["problem"] else said


@attribution.as_job("distiller")
@usage.as_run("user-model")
def run(home: Path, *, kind: Literal["night", "hand"], dry: bool = False, check_only: Path | None = None,
        say: Callable[[str], Any] = lambda _line: None) -> dict[str, Any]:
    """Check what changed, and write when that is due. *kind* is ``night``, for
    the nightly job, which holds the pass lock, or ``hand``. *dry* stores
    nothing and leaves a report in the cache. *check_only* takes the offers from
    a file, sends them through the judging and the check, and stores nothing.

    ``problem`` in the result is one sentence when something that was due could
    not be done, and ``reason`` the word for why. No model failure raises here."""
    if kind not in CALLS:
        raise ValueError(f"no such kind of run: {kind}")
    given = None if check_only is None else _from_file(check_only)
    if kind == "night":
        return _pass(home, kind, dry, given, say)
    from .job import Busy

    pass_lock(home).parent.mkdir(parents=True, exist_ok=True)
    with locks.repo_section(pass_lock(home), 0, "another reading", timeout_error=Busy):
        return _pass(home, kind, dry, given, say)


def _pass(home: Path, kind: str, dry: bool, check_only: list[dict] | None, say: Callable[[str], Any]) -> dict[str, Any]:
    dry, say = dry or check_only is not None, softly(say)
    done: dict[str, Any] = {"run": None, "dry": dry, "calls": 0, "chars": {}, "wrote": False, "offered": 0, "kept": 0, "refused": 0, "no_verdict": 0,
                            "checked": {}, "reason": None, "problem": None, "report": None}
    if not dry and not settings.resolve_setting(home, settings.by_name("user_model.enabled"))[0]:
        done.update(status="disabled", message="Learning about you is switched off, so self-learn writes no findings.")
        return done
    if not dry:  # what the page says when nothing takes the place of this
        _note(home, kind, "interrupted", REASONS["interrupted"])
    try:
        _work(home, _Run(home, kind, say, dry=dry), dry, check_only, done)
    except Exception:
        if not dry:
            _note(home, kind, "error", REASONS["error"])
        raise
    if not dry:
        _note(home, kind, done["reason"], done["problem"])
    done["status"] = "failed" if done["problem"] else "ok"
    done["message"] = _describe(home, done)
    say(done["message"])
    return done


def _writing_due(run_: _Run, stock: Stock, book: findings.Book, look: _Look, done: dict[str, Any]) -> bool:
    """Whether there is a place, something new in the model, and a writing run
    left of the week's. It is the same for a night and for a run by hand, but for
    one thing: a night that finds no finding there at all, on the page or off it,
    may write once more in seven days. (One that is unfinished never gets here.)"""
    left = run_.spent.writes_left()  # first, so that a record nobody can read stops every run
    if len(look.standing) >= PLACES and not look.old:
        return False
    last = next((r for r in reversed(book.runs) if r.get("wrote") is True), None)
    if last is not None and last.get("stock") == stock.digest:
        return False
    if left > 0:
        return True
    empty = not (look.standing or look.waiting) and settings.resolve_int(run_.home, "user_model.findings_runs_per_week") > 0
    if run_.kind == "night" and empty:
        run_.extra = run_.spent.extra_left() > 0
        if run_.extra:
            return True
        run_.spent.extra_left(left=1)
    else:
        usage.limit("user_model.findings_runs_per_week", left=1, home=run_.home)
    done["reason"] = "write_limit"
    return False


def _went_wrong(done: dict[str, Any], reason: str, why: str | None = None) -> None:
    done.update(reason=reason, problem=why or REASONS[reason])


def _keep(home: Path, marker: str | None, offers: Iterable[_Offer]) -> None:
    """Note the new offers that are not settled yet, each with its id: as soon as
    they are written, and again when the run is through. One that dies in between
    loses none of them, and `_door` knows by the id what was stored already. Each
    is kept as it was offered, whatever a repair has made of it since."""
    left = [{"id": o.given["id"], "given": o.first, "denied": o.denied, "why": o.why, "nights": o.nights} for o in offers if o.over in (None, "pending")]
    _store(home, "findings-pending.json", {"stock": marker, "offers": left} if left else {})


def _waiting(home: Path, stock: Stock, run: str) -> tuple[str | None, list[_Offer]]:
    """The offers an earlier run did not get through, and what the model was when they were written."""
    found = _stored(home, "findings-pending.json")
    rows = found.get("offers")
    offers = [_Offer(_taken(r["given"], stock, run, id=str(r.get("id"))), history=[{"offered": r["given"]}],
                     denied=[str(d) for d in r.get("denied") or []], why=r.get("why") and str(r["why"]),
                     nights=[t for t in r.get("nights") or [] if isinstance(t, (int, float))] or [0.0])
              for r in rows if isinstance(r, dict) and isinstance(r.get("given"), dict)] if isinstance(rows, list) else []
    return (str(found.get("stock")), offers) if offers else (None, [])


def _work(home: Path, run_: _Run, dry: bool, check_only: list[dict] | None, done: dict[str, Any]) -> None:
    stock = findings.stock(home)
    book: findings.Book = getattr(stock, "book", None) or findings.book(home)
    look, talks = _look(stock, book), _talks(book)
    offers: list[_Offer] = []
    marker: str | None = None         #: the model as it was when the new offers were written
    try:
        left = run_.left()
        if check_only is not None:
            offers = [_Offer(_taken(f, stock, run_.id), history=[{"offered": f}]) for f in check_only]
        else:
            offers = [_Offer(_renewed(r, stock, run_.id), old=r, altered=r["id"] in look.altered, looked_on=stock.digest,
                             went=findings.destinations(stock, r)) for r in look.changed]
            if not dry:
                run_.rechecks.keep(look.altered)
            for offer in offers:
                nights = run_.rechecks.nights(offer.old) if offer.old and offer.altered else []
                if len(nights) > _tries(home) and time.time() - nights[-1] >= SPAN:  # a run died on the last of them
                    offer.wait("it was checked on all the nights it has")
            waited, again = (None, []) if dry else _waiting(home, stock, run_.id)
            if again and left < 2:  # nothing could come of them now, and they wait as they are
                _went_wrong(done, "call_limit", run_.no_calls(2).why)
            elif again:
                marker = waited
                _tried(again, _tries(home))
                _keep(home, marker, again)
                offers += again
            elif dry or _writing_due(run_, stock, book, look, done):
                if left < 3:  # writing without a judging and a check after it would come to nothing
                    _went_wrong(done, "call_limit", run_.no_calls(3).why)
                else:
                    free = PLACES - min(PLACES, len(look.standing) - len(look.old))  # with those that may make way
                    run_.say(_reading(stock))
                    try:
                        offers += run_.write(stock, book, free, stores=not dry)
                        marker = stock.digest
                        if not dry:
                            _keep(home, marker, [o for o in offers if o.old is None])
                    except (CallFailed, TooLong) as exc:
                        _went_wrong(done, "unusable", str(exc))
        _through(run_, stock, offers, repairing=check_only is None, check_only=check_only is not None)
    except Stop as exc:
        _went_wrong(done, exc.reason, exc.why)
        for offer in _in_running(offers) if exc.reason == "call_limit" and check_only is None else []:
            if offer.passed is None or offer.slips:
                offer.unfinished = True
                offer.refuse(f"it was not finished. {exc}")
    for offer in offers:
        with contextlib.suppress(Stop):  # then it stays as it was put down
            if offer.too_large:  # no better on another night, so this one is used, though nothing may have been sent
                run_.put_down([offer])
            elif offer.old is not None and offer.counted and not (offer.course.seen or offer.useless):
                run_.rechecks.give_back(offer.old)  # no model, or no call left, before there was any answer about it
                offer.counted = False
    _last_word(offers)
    done.update(run=run_.id, calls=run_.calls, chars=run_.chars)
    if dry:
        there = {} if check_only is not None else {r["id"]: r for r in (*look.standing, *look.waiting)}
        for offer in offers:
            if (final := _door(offer, stock, there.values())) and check_only is None:
                there[final["id"]] = final
            _last_word([offer])
        new = [o for o in offers if o.old is None]
        done.update(wrote=marker is not None, offered=len(new), kept=sum(o.over is None for o in new),
                    refused=sum(o.over == "refused" for o in new), no_verdict=sum(o.no_verdict for o in offers),
                    checked={o.old["id"]: {"version": o.old["version"], "result": o.over or "kept"} for o in offers if o.old})
        if done["no_verdict"] and done["problem"] is None:
            _went_wrong(done, "unusable" if any(o.useless for o in offers) else "pending",
                        "Self-learn did not get a verdict on every finding, so this check is not complete.")
        name = f"findings-dry-{int(time.time()):x}-{run_.id}.json"
        _store(home, name, {"at": chrono.now_iso(), **{k: done[k] for k in ("run", "calls", "chars", "reason", "problem", "offered", "kept", "refused", "no_verdict")},
                            "findings": [_report(o, stock) for o in offers]})
        done["report"] = str(_cache(home) / name)
        return
    if not (offers or marker or look.gone or look.settled):
        return
    receipt: dict[str, Any] = {"run": run_.id, "kind": run_.kind, "wrote": marker is not None, "stock": marker or stock.digest,
                               "calls": run_.calls, "chars": run_.chars}
    new = [o for o in offers if o.old is None]
    findings.commit(home, lambda fresh_book, fresh: _rows(home, offers, talks, receipt, fresh, fresh_book),
                    subject="self-learn: user-model findings written and checked")
    done.update({k: receipt[k] for k in ("checked", "kept", "refused", "offered", "wrote")}, no_verdict=sum(o.no_verdict for o in offers))
    if marker is not None:
        _keep(home, marker, [o for o in new if o.over == "pending"])
    if done["problem"] is None:
        lost = [o for o in offers if o.over in ("could_not", "pending") or o.useless]
        if lost:
            _went_wrong(done, "unusable" if any(o.useless for o in lost) else "pending")
