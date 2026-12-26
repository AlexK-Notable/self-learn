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

#: The product's own names for things. They are no way to name the person, and stay as they are.
_NAMES = r"(?:the user model|the user-scope|the user scope)\b"
#: Any of these may mean the person. On their page nobody is "they": the
#: person is "you", and anyone else is named.
THIRD = re.compile(rf"\b(?!{_NAMES})(?:they|them|their|theirs|themself|themselves|the (?:user|person|owner))\b", re.IGNORECASE)
#: The one of them that a rewrite may keep where it stood: only the model can tell whom it means.
_REFLEXIVE = re.compile(r"\bthemsel(?:f|ves)\b", re.IGNORECASE)
_YOU = re.compile(r"\byou(?:r|rs|rself)?\b", re.IGNORECASE)
_QUOTED = re.compile(r"`[^`]+`|\"[^\"]+\"|“[^”]+”")
ID = re.compile(r"\b(?:um-[0-9a-f]{4}|(?:mo|lrn|case|stmt|chal|disc|find)-[0-9a-f]{8})\b")
TITLE_MAX = 160

NOBODY_IS_THEY = """\
The person is "you" and "your" throughout. Do not use "they", "them" or "their" for anyone or anything: name
who or what is meant, in one word, "the agent", "the files". Not every "they" in the old text is the person, so read it with
the words beside it. "Themselves" is "yourself" where it is the person, and stays where it is anyone or anything else.
Call self-learn "self-learn", never "it"."""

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
limits. The person reads all of it, so all of it speaks to them: "You would rather water deeply once a week than
sprinkle every day." Some older lines speak about them instead: "Wants the beds watered once a week." You are given the lines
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


def about_them(text: str | None) -> bool:
    """Whether *text* may speak of the person as somebody else. What stands in
    quotation marks is somebody's own wording and is not asked about."""
    return bool(THIRD.search(_QUOTED.sub(" ", text or "")))


def _said_about_them(text: str) -> bool:
    """The same of a rewrite, whose "themselves" :func:`drift` has seen to."""
    return about_them(_REFLEXIVE.sub(" ", text))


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
          "chal": "an argument", "disc": "a conversation", "find": "a finding"}


def named(text: str | None, entries: dict[str, dict]) -> str | None:
    """*text* as the person reads it: a conclusion is named by its title, not
    its id. For what was stored before that was asked for."""
    def title(m: re.Match[str]) -> str:
        entry = entries.get(m[0])
        return f'"{entry["title"].rstrip(".")}"' if entry else _THING[m[0].partition("-")[0]]

    return ID.sub(title, text) if text else text


# ----------------------------------------------------- the same words as before

#: What is compared letter by letter.
_LITERAL = re.compile(_QUOTED.pattern + r"|\[[^\[\]]*\]")
_TOKEN = re.compile(_LITERAL.pattern + rf"|\b(?i:{_NAMES})" + r"|(?:(?<!\w)[-+](?=\d))?\w+(?:['’.,:/@#-]\w+)*|[%$€£<>=&~\[\]]")
#: The marks that can set a part of a sentence apart; every dash is the same one.
_MARK = re.compile("[,:;()]|-+|[\u2013\u2014]")
_TOKEN_OR_MARK = re.compile(_TOKEN.pattern + "|" + _MARK.pattern)
_WHO = {"they": "<they>", "them": "<they>", "their": "<their>", "theirs": "<their>", "themself": "<themselves>",
        "themselves": "<themselves>", "you": "<you>", "your": "<your>", "yours": "<your>", "yourself": "<yourself>",
        "yourselves": "<yourself>"}
_TO_YOU = {"<they>": "<you>", "<their>": "<your>", "<themselves>": "<yourself>"}
#: Forms of one verb: only which one goes with the person may change.
_FORMS = {"are": "is", "am": "is", "were": "was", "has": "have", "does": "do"}
_WHOLE = {"cannot": ("can", "not"), "can't": ("can", "not"), "won't": ("will", "not"), "shan't": ("shall", "not")}
_ENDS = {"n't": "not", "'re": "is", "'ve": "have", "'ll": "will", "'m": "is", "'d": "'d"}
_IS = {"it's", "that's", "there's", "what's", "who's", "here's"}
#: The verbs that may lose or gain their "s" with a subject that changed: "the user wants", "you want". No word that
#: may be several things ("logs", "asks", "uses"): "the user logs were deleted" is not "you log were deleted". "Works" is
#: here all the same: what "the user works with" is said often, and "the user works" are hardly ever things.
_VERBS = {"accepts", "approves", "believes", "comes", "decides", "distrusts", "enjoys", "expects", "gets", "gives", "goes", "keeps",
          "knows", "lets", "makes", "owns", "prefers", "remembers", "says", "secures", "sees", "tells", "thinks", "wants",
          "works", "writes"}
#: Never the name that takes the place of a "they".
_NOT_A_NAME = {"and", "but", "or", "when", "if", "that", "what", "because", "who", "while", "so", "then", "until", "than", "before",
               "after", "where", "how", "why", "which", "as", "not", "no", "never", "none", "nor", "without", "only", "except", "is",
               "was", "have", "do", "user", "owner"}


class _Word(NamedTuple):
    text: str
    raw: str


def _words(text: str, marks: bool = False) -> list[_Word]:
    """*text* as the words that have to stay: without the articles, with
    contractions written out, and one form for each way to name the person;
    with *marks*, each :data:`_MARK` between them too."""
    raw = (_TOKEN_OR_MARK if marks else _TOKEN).findall(text)
    out: list[_Word] = []
    n = 0
    while n < len(raw):
        said = raw[n]
        word = said if _LITERAL.fullmatch(said) else said.lower().replace("’", "'")
        person = word in ("the", "this") and n + 1 < len(raw) and re.fullmatch(
            r"(?:user|person|owner)('s)?", raw[n + 1].lower().replace("’", "'"))
        if person:
            n, said, parts = n + 1, f"{said} {raw[n + 1]}", ("<their>" if person[1] else "<they>",)
        elif word in _WHOLE:
            parts = _WHOLE[word]
        elif word in _IS:
            parts = (word[:-2], "is")
        elif _LITERAL.fullmatch(word):
            parts = (word,)
        elif _MARK.fullmatch(word):
            parts = ("-" if word[0] in "-\u2013\u2014" else word,)
        elif ending := next((e for e in _ENDS if word.endswith(e)), None):
            parts = (word.removesuffix(ending), _ENDS[ending])
        else:
            parts = (word.removesuffix("'s"),)
        for part in parts:
            part = _FORMS.get(part, _WHO.get(part, part))
            if part not in ("a", "an", "the"):
                out.append(_Word(part, said))
        n += 1
    return out


def _with_s(word: str) -> set[str]:
    if len(word) < 3 and word != "go" or word in ("agent", "this"):
        return set()
    return {word + "s", word + "es", *([word[:-1] + "ies"] if word[-1] == "y" else [])}


def _same(old: _Word, new: _Word) -> bool:
    if old.text == new.text == "<themselves>":
        return old.raw.lower() == new.raw.lower()
    return old.text == new.text or {old.text, new.text} in ({"'d", "had"}, {"'d", "would"})


def _to_you(old: _Word, new: _Word) -> bool:
    return new.text == _TO_YOU.get(old.text) and (old.text != "<themselves>" or new.raw.lower() == "yourself")


def _agree(old: str, new: str) -> bool:
    """"wants" as "want", where the subject before it changed."""
    return old in _VERBS and old in _with_s(new)


def drift(old: str, new: str, context: str = "") -> str | None:
    """How *new* says something else than *old*. It has to be the same words in
    the same order, but for the person becoming "you", also before the verb
    *old* begins with; a "they" or "it" that becomes one word, a
    name found in *old* or in *context*; and one of :data:`_VERBS` right after
    either. "The user" becomes "you" and nothing else. Beside a "themselves"
    that stays, every :data:`_MARK` stays as well: "The user said the agents themselves
    signed" is not "You, said the agents themselves, signed". Whether that is
    the right name, and whether a "themselves" is the person, only a reader can
    tell."""
    if lost := [q for q in _QUOTED.findall(old) if q not in new]:
        return f"changes quoted words: {lost[0]}"
    marks = bool(_REFLEXIVE.search(_QUOTED.sub(" ", new)))
    was, now = _words(old, marks), _words(new, marks)
    names = {"agent", "agents", "self-learn"} | {w.text for w in [*was, *_words(context)]}
    names |= {s for w in names for s in _with_s(w)}
    names |= {w[:-1] for w in names if len(w) > 3 and w[-1] == "s"}
    names = {w for w in names if w not in _NOT_A_NAME and w[0] not in "<[]" and not _MARK.fullmatch(w)}
    # How much of *now* the first words of *was* can account for, and whether a verb there may lose or gain its "s".
    here: set[tuple[int, str]] = {(0, "")}
    if was and now and now[0].text == "<you>" and was[0].text in _VERBS | {"do", "have", "is", "was"}:
        here.add((1, "loses"))  # "Wants glue"
    for at, word in enumerate(was):
        after: set[tuple[int, str]] = set()
        said = word.raw.lower()
        for n, verb in here:
            if n == len(now):
                continue
            if _to_you(word, now[n]):
                after.add((n + 1, "loses" if said in ("the user", "the person", "the owner") else ""))
            elif _same(word, now[n]) or verb and _agree(word.text, now[n].text) or verb == "either" and _agree(now[n].text, word.text):
                after.add((n + 1, ""))
            if word.text in ("<they>", "<their>", "it", "its") and not said.startswith(("the ", "this ")) and now[n].text in names:
                after.add((n + 1, "either" if said in ("they", "it") else ""))
        if not after:
            where = f'from "{" ".join(w.raw for w in was[at:at + 4])}" on'
            break
        here = after
    else:
        if any(n == len(now) for n, _ in here):
            return None
        where = "by adding to the end"
    return (f"changes the words {where}. Keep every word{', comma, bracket, dash and colon' if marks else ''}, in the same order; only who "
            'it speaks to, the verb right after it, and a "they" or "it" that needs a name, of one word, may change')


def _faults(what: str, old: str, new: str, context: str = "") -> list[str]:
    wrong = []
    if _said_about_them(new):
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
    return _usable(moment.get("told")) or moment.get("situation")


def _usable(text: Any) -> str | None:
    """A stored rewrite, unless it breaks the rules of today."""
    return text if isinstance(text, str) and text and not _said_about_them(text) else None


def untold(moment: dict) -> bool:
    return about_them(moment.get("situation")) and not _usable(moment.get("told"))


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
    return _retelling(guess, key) or guess.get(key)


def _retelling(guess: dict, key: str) -> str | None:
    said = guess.get("told")
    return _usable(said.get(key)) if isinstance(said, dict) else None


def told_at_once(guess: dict, given: dict[str, Any]) -> dict[str, str]:
    """The parts of a new *guess* that speak about the person, as the sessions
    that wrote them also *given* them to the person. One that will not do is left
    out, and written again later (`fit.py`)."""
    context = " ".join(str(guess.get(key) or "") for key in PARTS)
    found = {key: _line(given, key) for key in PARTS if about_them(guess.get(key))}
    return {key: text for key, text in found.items()
            if text and not _faults(key, guess[key], text, context) and not faults(key, _REFLEXIVE.sub(" ", text))}


def unretold(guess: dict) -> list[str]:
    return [key for key in PARTS if about_them(guess.get(key)) and not _retelling(guess, key)]


def retold(item: dict, guess: dict) -> tuple[dict[str, str], list[str]]:
    """The parts of *guess* told to them, and what is wrong with them."""
    context = " ".join(str(guess.get(key) or "") for key in PARTS)
    found, wrong = {}, []
    for key in unretold(guess):
        found[key] = _line(item, key)
        wrong += _faults(key, guess[key], found[key], context) if found[key] else [f"{key} is needed"]
    return found, wrong
