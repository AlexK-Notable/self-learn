"""Speaking to the person, not about them (S-264, 02 §3a.14).

Their page prints what was stored for the agents to read, and some of that
says "they" where the person expects "you". Rewrites put it right for what is
already stored (`fit.py` runs them): what was going on in a moment, an older
line's wording, and a past prediction, which also gets a heading and how it
missed. A rewrite has to keep every other word (:func:`drift`), because the
person and the agents would both believe one that says the opposite."""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from .. import user_model
from ..scan import scan as secret_scan
from . import foresight

#: Any of these may mean the person. On their page nobody is "they": the
#: person is "you", and anyone else is named. "The user model" is the name of a thing where it cannot
#: be read as something the person does, and so is all of "the user-scope lesson".
_USER_MODEL = re.compile(r"the user model(?=\s*(?:[^\w\s'’-]|$)|\s+(?:for|of|is|was|has|had|should|could|would|can|will|that|which)\b)",
                         re.IGNORECASE)
THIRD = re.compile(rf"\b(?:they|them|their|theirs|themself|themselves|(?!{_USER_MODEL.pattern})the (?:user|person|owner)(?!-\w))\b",
                   re.IGNORECASE)
_YOU = re.compile(r"\byou(?:r|rs|rself)?\b", re.IGNORECASE)
_QUOTED = re.compile(r"`[^`]+`|\"[^\"]+\"|“[^”]+”")
ID = re.compile(r"\b(?:um-[0-9a-f]{4}|(?:mo|lrn|case|stmt|chal|disc)-[0-9a-f]{8})\b")
TITLE_MAX = 160

NOBODY_IS_THEY = """\
The person is "you" and "your" throughout. Do not use "they", "them" or "their" for anyone or anything: name
who or what is meant, "the agent", "the files". Not every "they" in the old text is the person, so read it with
the words beside it. "Themselves" stays as it is where it goes with somebody else, as in "whether the agents could do
it themselves". Call self-learn "self-learn", never "it"."""

#: The same for what a session writes afresh, as :func:`faults` checks it.
TO_THEM = """\
Everything the person reads speaks to them as "you". Do not use "they", "them" or "their" for anyone or anything in
it: name who is meant, "the agent", "the files". Call self-learn "self-learn", never "it", and after naming
self-learn do not begin a sentence with "It". No ids, and never the words "ruled", "ratified", "stated" or
"contradicted"."""

SAID_TO_THEM = f"""\
to the person instead of about them: "They shut the machine down
themselves" becomes "You shut the machine down yourself".
{NOBODY_IS_THEY}
Change nothing else. Every other word stays, in the same order, and nothing is added or left out."""

TOLD = f'"told" says what the situation says, {SAID_TO_THEM}'

TELL = f"""\
A person will read what was going on at certain moments in their conversations with agents, under their own
words from that moment. The descriptions were written about them. Rewrite each one so that it speaks to them.

{TOLD}

Answer with one JSON object and nothing else, with every moment you were given:
{{"moments": [{{"id": "mo-...", "told": "..."}}]}}"""

REWORD = f"""\
self-learn keeps a model of a person, one line for each conclusion about them, with the reason and sometimes the
limits. The person reads all of it, so all of it speaks to them: "You would rather fix the cause once than tend
the symptom." Some older lines speak about them instead: "Wants the cause fixed once." You are given the lines
that may do so.

Where a line, its reason and its limits already speak to the person, or do not mention them at all, leave it
alone and answer {{"id": "um-...", "as_is": true}}. "They" for agents or things is no reason to change a line.

Where any part speaks about the person in the third person, give all three parts, changing only that.
{NOBODY_IS_THEY}
The title is one short sentence of at most {TITLE_MAX} characters that says "you". Limits stay one
sentence beginning "Except", and null where there were none. Every other word stays, in the same order, and
nothing is added or left out: "Does not want X" becomes "You do not want X". An id like "case-..." that stands there
stays too. Add no id, no praise, and never the words "ruled", "ratified", "stated" or "contradicted".

Answer with one JSON object and nothing else, with every line you were given:
{{"conclusions": [{{"id": "um-...", "title": "...", "because": "...", "limits": "..." or null}},
  {{"id": "um-...", "as_is": true}}]}}"""

SORT = f"""\
self-learn predicted what a person would decide, and a comparison was written of the prediction with what they
did. Give each one a heading, from what it says here and nothing else.

{foresight.SORTING}

Where what is here does not tell, answer null instead of guessing.

Answer with one JSON object and nothing else, with every prediction you were given:
{{"predictions": [{{"id": "mo-...", "topic": "..." or null}}]}}"""

RETELL = f"""\
self-learn predicted what a person would decide. They will read what was being decided ("situation"), what was
predicted ("guessed"), what they did ("did"), what the prediction went by ("because") and how it compared ("why").
Some of it was written about them. Rewrite each part you are given so that it speaks to them: "They would glue it" becomes "You would
glue it".

{NOBODY_IS_THEY}
Change nothing else. Every other word stays, in the same order, and nothing is added or left out.

Answer with one JSON object and nothing else, with every prediction and exactly the parts you were given of it:
{{"predictions": [{{"id": "mo-...", "situation": "...", "did": "..."}}]}}"""


_CLAUSE = re.compile(r"\w+(?:['’.:/@#-]\w+)*|[^\w\s]")
_CAN = {"can", "could", "must", "should", "will", "would", "may", "might", "cannot", "can't", "couldn't", "shouldn't", "won't", "wouldn't"}
#: Beyond one of these, or a mark, or a word in "-ing", the subject may be another one, or left unsaid.
_NEW_SUBJECT = {"you", "and", "but", "so", "then", "while", "when", "because", "before", "after", "until", "unless", "although",
                "though", "since", "than", "as", "if", "to", "by"}
_ASKS = {"want", "wants", "wanted", "ask", "asks", "asked", "tell", "tells", "told", "expect", "expects", "expected"}
_THE = {"the", "these", "those", "some", "all", "many", "both", "two", "three", "four", "five", "several", "other", "more"}
_NOT_MANY = {"always", "sometimes", "perhaps", "nowadays", "afterwards", "besides", "thus", "does", "yours", "ours", "theirs",
             "times", "minutes", "hours", "days", "mornings", "evenings", "nights", "weekends", "weeks", "months", "years", "ways"}
#: What follows one of these is not the subject, or not the whole of it.
_NOT_SUBJECT = {"in", "at", "on", "for", "by", "with", "of", "from", "to", "about", "during", "and", "or", "nor", "you"}


def _many(word: str) -> bool:
    return word in ("people", "men", "women", "children", "others") or (
        len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is", "'s")) and word not in _NOT_MANY)


def _group(words: list[str]) -> int:
    """How many words of *words* are the several it opens with ("the two
    agents"); 0 when it does not."""
    n = next((n for n, w in enumerate(words) if w not in _THE), len(words))
    return next((k + 1 for k in range(n, min(n + 2, len(words))) if _many(words[k])), 0)


def _several_can(before: list[str]) -> bool:
    """Whether the subject that ends *before*, right before a "could", is
    several others: "whether the two agents", also with ", the one and the other,"."""
    if before[-1:] == [","]:
        start = next((n for n in range(len(before) - 2, -1, -1) if before[n] == ","), 0)
        if before[start + 1] != "the" or "you" in before[start:]:
            return False
        before = before[:start]
    if not before or not _many(before[-1]):
        return False
    for word in reversed(before[:-1]):  # "you in most shops could" is about the person
        if word in _NOT_SUBJECT:
            return False
        if word in _CAN or word in ("whether", "that") or not word[0].isalnum():
            break
    return True


def _others_do(before: str) -> bool:
    """Whether a "themselves" after *before* goes with somebody or something
    else than the person. Only where the sentence names its subject in one of
    few ways: "the agents could", "letting skills", "wanted the clerks to",
    "whether scripts", "clerks who"; or "whether X could edit the notes
    themselves". Anywhere else it may be the person."""
    words = [w.lower().replace("’", "'") for w in _CLAUSE.findall(before)]
    for n in range(len(words) - 1, -1, -1):
        word, since = words[n], words[n + 1:]
        if word in _CAN:
            return _several_can(words[:n]) or (
                "whether" in words[max(0, n - 4):n - 1] and "you" not in words[max(0, n - 4):n]
                and len(since) > 2 and since[-2] == "the" and _many(since[-1]))
        if word == "to":
            asks = next((k for k in range(n - 1, max(-1, n - 6), -1) if words[k] in _ASKS), None)
            return asks is not None and _group(words[asks + 1:n]) == n - asks - 1 > 0
        if word in ("let", "lets", "letting", "whether"):
            return 0 < _group(since) < len(since)
        if word == "who":
            return n > 0 and _many(words[n - 1]) and bool(since)
        if word in _NEW_SUBJECT or not word[0].isalnum() or word.endswith("ing"):
            return False
    return False


def about_them(text: str | None) -> bool:
    """Whether *text* may speak of the person as somebody else. What stands in
    quotation marks is somebody's own wording and is not asked about."""
    text = _QUOTED.sub(" ", text or "")
    return any(not (m[0].lower().startswith("themsel") and _others_do(text[:m.start()])) for m in THIRD.finditer(text))


_MIND = ("believed|believes|thought|thinks|guessed|guesses|predicted|predicts|assumed|assumes|expected|expects|concluded|concludes|"
         "knew|knows|learned|learns|misread|misjudged|asked|asks|asking|argued|argues|arguing|mistaken|went by|goes by|going by")
#: "it" where only self-learn can be meant, as far as code can tell.
_SELF = re.compile(rf"\bit (?:had |has |now |still |once |wrongly |also |then |only |is |was )*(?:{_MIND})\b"
                   r"|\bit (?:was|is) (?:wrong|right)\b(?! (?:there|away|after|before|on|for|to))"
                   r"|\bits (?:mind|conclusions?|beliefs?|guess(?:es)?|predictions?|mistakes?)\b"
                   r"|self-learn\b.*[.!?]\s+it\b", re.IGNORECASE | re.DOTALL)


def faults(what: str, text: str) -> list[str]:
    """What is wrong with a *text* some model wrote for the person to read. All
    of it goes through here before it is stored."""
    wrong = []
    if about_them(text):
        wrong.append(f'{what} says "they", "them" or "their"; the person is "you", and anyone else is named')
    if ID.search(text):
        wrong.append(f"{what} names an id; the person reads it")
    if user_model._FORBIDDEN_RE.search(text):  # noqa: SLF001
        wrong.append(f"{what} uses one of the words that are never used")
    if _SELF.search(_QUOTED.sub(" ", text)):
        wrong.append(f'{what} calls self-learn "it"; say "self-learn"')
    if secret_scan(text):
        wrong.append(f"{what} holds something that looks like a secret")
    return wrong


_THING = {"um": "a conclusion", "mo": "a moment", "lrn": "a lesson", "case": "a decision", "stmt": "something you said",
          "chal": "an argument", "disc": "a conversation"}


def named(text: str | None, entries: dict[str, dict]) -> str | None:
    """*text* as the person reads it: a conclusion is named by its title, not
    its id. For what was stored before that was asked for."""
    def title(m: re.Match[str]) -> str:
        entry = entries.get(m[0])
        return f'"{entry["title"].rstrip(".")}"' if entry else _THING[m[0].partition("-")[0]]

    return ID.sub(title, text) if text else text


# ----------------------------------------------------- the same words as before

_TOKEN = re.compile(_QUOTED.pattern + r"|(?:(?<!\w)[-+](?=\d))?\w+(?:['’.,:/@#-]\w+)*|[%$€£<>=&~\[\]]")
_WHO = {"they": "<they>", "them": "<they>", "their": "<their>", "theirs": "<their>", "themself": "<themselves>",
        "themselves": "<themselves>", "you": "<you>", "your": "<your>", "yours": "<your>", "yourself": "<yourself>",
        "yourselves": "<yourself>"}
_TO_YOU = {"<they>": "<you>", "<their>": "<your>", "<themselves>": "<yourself>"}
#: Forms of one verb: only which one goes with the person may change.
_FORMS = {"are": "is", "am": "is", "were": "was", "has": "have", "does": "do"}
_WHOLE = {"cannot": ("can", "not"), "can't": ("can", "not"), "won't": ("will", "not"), "shan't": ("shall", "not")}
_ENDS = {"n't": "not", "'re": "is", "'ve": "have", "'ll": "will", "'m": "is", "'d": "'d"}
_IS = {"it's", "that's", "there's", "what's", "who's", "here's"}
#: After one of these a line may have left "you" unsaid: "Minds the noise and wants it gone".
_JOINS = {"and", "but", "or", "when", "if", "that", "what", "because", "who", "while", "so", "then", "until", "than",
          "before", "after", "where", "how", "why", "which", "as"}
#: Never part of the name that takes the place of a "they".
_NOT_A_NAME = _JOINS | {"not", "no", "never", "none", "nor", "without", "only", "except", "is", "was", "have", "do", "user", "owner"}
_BEFORE_A_THING = {"a", "an", "the", "this", "that", "these", "those", "its", "<their>", "<your>", "any", "each", "every",
                   "no", "all", "some", "many", "few", "user"}


class _Word(NamedTuple):
    text: str
    raw: str
    opens: bool     #: nothing stands before it in its part of the sentence
    thing: bool     #: a number, "the" or the like stands before it, so its "s" is a plural


def _words(text: str) -> list[_Word]:
    """*text* as the words that have to stay: without the articles, with
    contractions written out, and one form for each way to name the person."""
    raw: list[tuple[str, bool]] = []
    things = {m.start() for m in _USER_MODEL.finditer(text)}
    named: set[int] = set()
    end = 0
    for m in _TOKEN.finditer(text):
        if m.start() in things:
            named.add(len(raw))
        raw.append((m[0], not raw or bool(re.search(r"[.,;:!?()\n—–]| - ", text[end:m.start()]))))
        end = m.end()
    out: list[_Word] = []
    before, n = "", 0
    while n < len(raw):
        said, opens = raw[n]
        word = said if _QUOTED.fullmatch(said) else said.lower().replace("’", "'")
        person = word in ("the", "this") and n not in named and n + 1 < len(raw) and re.fullmatch(
            r"(?:user|person|owner)('s)?", raw[n + 1][0].lower().replace("’", "'"))
        if person:
            n, said, parts = n + 1, f"{said} {raw[n + 1][0]}", ("<their>" if person[1] else "<they>",)
        elif word in _WHOLE:
            parts = _WHOLE[word]
        elif word in _IS:
            parts = (word[:-2], "is")
        elif _QUOTED.fullmatch(word):
            parts = (word,)
        elif ending := next((e for e in _ENDS if word.endswith(e)), None):
            parts = (word.removesuffix(ending), _ENDS[ending])
        else:
            parts = (word.removesuffix("'s"),)
        for part in parts:
            part = _FORMS.get(part, _WHO.get(part, part))
            if part not in ("a", "an", "the") or before == "[":
                out.append(_Word(part, said, opens or before in _JOINS, before in _BEFORE_A_THING or before[:1].isdigit()))
                opens = False
            before = part
        n += 1
    return out


def _with_s(word: str) -> set[str]:
    if len(word) < 3 and word != "go" or word in ("agent", "this"):
        return set()
    return {word + "s", word + "es", *([word[:-1] + "ies"] if word[-1] == "y" else [])}


def _same(old: _Word, new: _Word) -> bool:
    if old.text == new.text == "<themselves>":
        return old.raw.lower() == new.raw.lower()
    if old.text == new.text or {old.text, new.text} in ({"'d", "had"}, {"'d", "would"}):
        return True
    return not (old.thing or new.thing) and (new.text in _with_s(old.text) or old.text in _with_s(new.text))


def drift(old: str, new: str, context: str = "") -> str | None:
    """How *new* says something else than *old*. It has to be the same words in
    the same order, but for the person becoming "you", the form of a verb that
    goes with that, and a "they" or "it" that becomes a name found in *old* or
    in *context*. Whether that is the right name only a reader can tell."""
    if lost := [q for q in _QUOTED.findall(old) if q not in new]:
        return f"changes quoted words: {lost[0]}"
    was, now = _words(old), _words(new)
    names = {"agent", "agents", "self-learn"} | {w.text for w in [*was, *_words(context)]}
    names |= {s for w in names for s in _with_s(w)}
    names |= {w[:-1] for w in names if len(w) > 3 and w[-1] == "s"}
    names = {w for w in names if w not in _NOT_A_NAME and w[0] not in "<[]"}
    here, furthest = {0}, 0  # how much of *now* the first words of *was* can account for
    for at in range(len(was) + 1):
        word = was[at] if at < len(was) else None
        for n in sorted(here):
            if word and word.opens and n < len(now) and now[n].text == "<you>":
                here.add(n + 1)
                if n == at == 0 and now[1:] and now[1].text in ("is", "was"):
                    here.add(2)  # "Careful with glue" is "You are careful with glue"
            if word and word.text == "own" and n < len(now) and now[n].text == "<your>":
                here.add(n + 1)
        if word is None:
            break
        after = {n + 1 for n in here if n < len(now) and (_same(word, now[n]) or now[n].text == _TO_YOU.get(word.text))}
        if word.text in ("<they>", "<their>", "it", "its"):
            for n in here:
                for m in range(n, min(n + 4, len(now))):
                    joins = now[m].text == "and" and m > n  # "the books and jars"
                    if now[m].text not in names and not joins:
                        break
                    if not joins:
                        after.add(m + 1)
        if not after:
            break
        here, furthest = after, at + 1
    if furthest == len(was) and len(now) in here:
        return None
    where = f'from "{" ".join(w.raw for w in was[furthest:furthest + 4])}" on' if furthest < len(was) else "by adding to the end"
    return (f"changes the words {where}. Keep every word, in the same order; only who it speaks to, the verb that goes "
            'with it, and a "they" or "it" that needs a name may change')


def _faults(what: str, old: str, new: str, context: str = "") -> list[str]:
    wrong = []
    if about_them(new):
        wrong.append(f'{what} says "they", "them", "their" or "the user"; the person is "you", and anyone else is named')
    if change := drift(old, new, context):
        wrong.append(f"{what} {change}")
    if ID.findall(new) != ID.findall(old):
        wrong.append(f"{what} names an id that was not there, or not one that was")
    if _SELF.search(_QUOTED.sub(" ", new)):
        wrong.append(f'{what} calls self-learn "it", or may; say "self-learn", or name what "it" is')
    if secret_scan(new):
        wrong.append(f"{what} holds something that looks like a secret")
    return wrong


def _line(item: dict, key: str) -> str:
    value = item.get(key)
    return user_model.one_line(value) if isinstance(value, str) else ""


# -------------------------------------------------------- what was going on


def told(item: dict, situation: str, said: str | None = None) -> tuple[str, list[str]]:
    """The told-to-you text in *item*, and what is wrong with it. *said* is
    what the person said there: a name may come from it."""
    text = _line(item, "told")
    return text, _faults("told", situation, text, said or "") if text else ["told is needed"]


def situation(moment: dict) -> str | None:
    """What was going on, as their page says it."""
    text = moment.get("told")
    return text if text and not about_them(text) else moment.get("situation")


def untold(moment: dict) -> bool:
    return about_them(situation(moment))


# ------------------------------------------------------------------ a line


def may_speak_about_them(entry: dict) -> bool:
    """Whether somebody should read *entry* for this. A title without "you"
    may be a plain saying, and a "they" may be the agents, so code cannot tell."""
    return not entry.get("addressed") and (
        not _YOU.search(entry["title"]) or any(about_them(entry.get(key)) for key in ("title", "because", "limits")))


def reworded(item: dict, entry: dict) -> tuple[dict[str, Any], list[str]]:
    """What to change in *entry* (nothing when it already speaks to them),
    and what is wrong with it."""
    parts = ("title", "because", "limits")
    if item.get("as_is") not in (None, False):
        whole = item["as_is"] is True and all(item.get(key) is None for key in parts)
        return {}, [] if whole else ['give either "as_is": true and nothing else, or the three parts without it']
    new = {key: _line(item, key) or None for key in parts}
    wrong = []
    context = " ".join(str(entry.get(key) or "") for key in parts)
    for key, text in new.items():
        old = str(entry.get(key) or "")
        if bool(text) != bool(old):
            wrong.append(f"{key} is {'needed' if old else 'to stay empty'}")
        elif text:
            wrong += _faults(key, old, text, context)
            if user_model._FORBIDDEN_RE.search(text):  # noqa: SLF001
                wrong.append(f"{key} uses one of the words that are never used")
    if new["title"] and (len(new["title"]) > TITLE_MAX or not _YOU.search(new["title"])):
        wrong.append(f'title must say "you", in at most {TITLE_MAX} characters')
    return new, wrong


# ------------------------------------------------------------- a prediction


#: What a prediction says that the page prints.
PARTS = ("situation", "guessed", "did", "because", "why")


def lacking(guess: dict) -> list[str]:
    """What nobody has said of *guess* yet, where its row has something to say
    it from. A row looked at once is done, also when it did not tell."""
    if guess.get("sorted"):
        return []
    has = {key for key in PARTS if guess.get(key)}
    return [key for key, missing, enough in (
        ("topic", not guess.get("topic"), has & {"situation", "guessed", "did"}),) if missing and enough]


def sorting(item: dict, guess: dict) -> tuple[dict[str, Any], list[str]]:
    """What *item* adds to *guess*, and what is wrong with it. What the row
    already says is left alone, and null is an answer: the row does not say."""
    found: dict[str, Any] = {"sorted": True}
    wrong = []
    for key in lacking(guess):
        value = item.get(key)
        if key in item and value is None:
            continue
        value = _line(item, key).rstrip(".")
        if not value or len(value) > foresight.TOPIC_MAX or about_them(value) or ID.search(value) or secret_scan(value):
            wrong.append('topic must be a heading of two to eight plain words, with no id and no "they", or null')
        found[key] = value
    return found, wrong


def guess_part(guess: dict, key: str) -> str | None:
    """One of :data:`PARTS`, as their page says it."""
    said = guess.get("told")
    text = said.get(key) if isinstance(said, dict) else None
    return text if text and not about_them(text) else guess.get(key)


def told_at_once(guess: dict, given: dict[str, Any]) -> dict[str, str]:
    """The parts of a new *guess* that speak about the person, as the sessions
    that wrote them also *given* them to the person. One that will not do is left
    out, and written again later (`fit.py`)."""
    context = " ".join(str(guess.get(key) or "") for key in PARTS)
    found = {key: _line(given, key) for key in PARTS if about_them(guess.get(key))}
    return {key: text for key, text in found.items()
            if text and not _faults(key, guess[key], text, context) and not faults(key, text)}


def unretold(guess: dict) -> list[str]:
    return [key for key in PARTS if about_them(guess_part(guess, key))]


def retold(item: dict, guess: dict) -> tuple[dict[str, str], list[str]]:
    """The parts of *guess* told to them, and what is wrong with them."""
    context = " ".join(str(guess.get(key) or "") for key in PARTS)
    found, wrong = {}, []
    for key in unretold(guess):
        found[key] = _line(item, key)
        wrong += _faults(key, guess[key], found[key], context) if found[key] else [f"{key} is needed"]
    return found, wrong
