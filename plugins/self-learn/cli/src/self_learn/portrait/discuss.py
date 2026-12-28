"""Talking the model through with the person it is about (S-254, 02 §3a.15).

A conversation about one thing on their page, or all of it. Each reply may
also move a **draft**: the changes as they would stand if the talk ended
here. The draft changes nothing. Beside it, a separate call predicts what
the agents would do differently (:func:`outcomes`), so the person judges a
change by its effect and the talk never waits for it. Only :func:`apply`
touches the model: exactly the draft they were looking at, in one commit,
with :func:`undo`. What they apply is theirs; no job may change it back.

One file per conversation, ``<ledger>/user-discussions/disc-<8 hex>.jsonl``,
append only: ``start``, ``pinned``, ``said``, ``draft``, ``outcomes``, ``applied``,
``undone``."""

from __future__ import annotations

import difflib
import importlib
import json
import re
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .. import ask as ask_mod
from .. import intents, usage, user_model
from ..primitives import chrono
from ..scan import scan as secret_scan
from . import fit, foresight, misses, moments, page, places, view, voice
from .call import CallFailed, answer, as_json
from .distil import NOT_THEM, TITLE_MAX, _ids, _text
from .findings_types import Thread

ID_RE = re.compile(r"^disc-[0-9a-f]{8}$")
KINDS = ("entry", "portrait", "unsure", "guess", "all", "finding")
FINDING_CHARS = 60_000
CALL_CHARS = 360_000  # a whole request with the evidence behind conclusions, as much as the findings' writer is sent
TIMEOUT = 300.0
DISTILLER_CHARS = 40_000
DRAFT_HOLD = timedelta(days=14)
MARK = "===DRAFT==="
KEPT_ORDER = "Self-learn took the draft back and kept the current order of perspectives."

DOCTRINE = """\
You keep self-learn's model of a person, and you are talking with that person about it, on the page
that shows it. The model is what background agents decide from in their stead. They opened this
conversation because something in it caught their eye: it is wrong, or half right, or two things at
once, or they are simply curious. It can go anywhere and end anywhere, including with nothing changed.

Talk like someone who knows them and is glad to be set straight:
- Follow what they are getting at, which may not be what they named. If you can't tell, ask one short
  question. Never a list of questions, never a menu of options.
- Have a view. When they say something is not them and the record says otherwise, tell them so kindly
  and exactly, with a time or two from their own words, and wonder aloud what was different. They may
  still be right: they know things the record does not. Once they have heard it, it is their call.
- Examples of what the draft would change may stand beside the talk. When one of them goes too far, that
  is usually a limit still missing.
- Notice when two different things are sharing one line, when a line is really about one project or
  one evening, and when what they say touches another line too.
- They think out loud and change their mind as they talk. Treat that as thinking, not as instructions
  that contradict each other.
- Keep it short, usually two to five sentences, in plain words. No headings, no lists, no ids, no
  praise, no "great point". Do not describe the draft in the reply: they see it beside the talk. At
  most say in a few words what you have just moved in it.

You never change the model yourself and never say you did. You keep a DRAFT of the changes the talk
has arrived at so far, and they apply it when it looks right to them. Move it whenever the talk moves:
add to it, soften it, take something back out, or empty it. Put in what they mean, not what would be
tidy, and nothing they have not touched on or agreed to. While they are only asking or wondering, leave
it as it is.

When you write a line for the draft, write it to them ("You would rather ..."), as one short sentence,
in the words they used if they found good ones. Keep the size of what they said: one case is not a
principle. A limit is one sentence beginning "Except". When you split a line, give each part its own
moments, those that show that part, and leave out the ones that show neither. You can split a line, merge
lines or choose the moments of one only with everything behind it in view. When you have not seen it all, put the
change in the draft all the same: that is how self-learn knows what to bring. It is not made yet, and your next reply
will have everything behind those lines in view. So say in your reply that you will look at all of it first.

In every sentence they read, the reply and all the texts of the draft, self-learn is named and never called
"it", and an entry of the model is "a conclusion", and a principle is "a perspective", never "a line", "an entry"
or "a principle": they know them by those names only. So not "It would hold this as two things" but "Self-learn
would hold this as two conclusions".
"""

FORM = f"""\
Write your reply first, as plain text. If the draft should change, put after the reply a line holding only
{MARK}
and then the whole new draft as one JSON object (or the word null to empty it). If it should stay as it is,
end after the reply.
{{"summary": "what the draft would change, one sentence, to them",
 "entries": [{{"key": "a short name of your own", "from": ["um-..."], "kind": "principle | belief",
    "title": "...", "because": "what is behind it, one to three sentences", "limits": "Except ..." or null,
    "about": "{' | '.join(view.SUBJECTS)}", "moments": ["mo-..."], "against": ["mo-..."]}}],
 "drop": [{{"id": "um-...", "why": "..."}}],
 "order": null, or every principle that would stand, um-... or key, most important first,
 "portrait": [{{"was": "a paragraph exactly as it stands, or null to add one", "now": "its new text, or null to remove it"}}],
 "settled": [{{"text": "a question from NOT SURE, or the one they opened this about, exactly as written",
   "answer": "what they told you, one sentence"}}]}}
"from" names the lines an entry takes the place of: one to reword it, the same one in several entries to
split it, several in one entry to merge them, none for something new. Leave out any part that does not
change. "moments" and "against" may be empty for something that comes from this talk alone. Titles are at
most {TITLE_MAX} characters. Never use the words "ruled", "ratified", "stated" or "contradicted"."""


class Stale(page.PageError):
    """The draft is no longer the one they were looking at."""


# ------------------------------------------------------------------ the file


def folder(home: Path) -> Path:
    return home / "user-discussions"


def _path(home: Path, disc: str) -> Path:
    if ID_RE.match(disc) is None or not (folder(home) / f"{disc}.jsonl").is_file():
        raise page.PageError("That conversation is no longer there.")
    return folder(home) / f"{disc}.jsonl"


def _append(home: Path, disc: str, *rows: dict, subject: str) -> None:
    moments.append(home, folder(home) / f"{disc}.jsonl", [{"at": chrono.now_iso(), **r} for r in rows],
                   subject=f"self-learn: user-model discuss {disc} {subject}")


def _of(rows: list[dict], op: str) -> list[dict]:
    return [r for r in rows if r.get("op") == op]


def _latest(rows: list[dict]) -> dict | None:
    """The draft as it stands, or None when there is none or it is empty."""
    drafts = _of(rows, "draft")
    return drafts[-1] if drafts and drafts[-1].get("draft") else None


def _in_force(rows: list[dict]) -> dict | None:
    """The ``applied`` row that stands, if the last one was not undone."""
    marks = [r for r in rows if r.get("op") in ("applied", "undone")]
    return marks[-1] if marks and marks[-1]["op"] == "applied" else None


def _applied_draft(rows: list[dict], applied: dict) -> dict | None:
    """A clear and a reply under way can share a number. Apply saw the
    last matching draft before the application, even if a clear landed later."""
    before = rows[:rows.index(applied)]
    draft = next((r.get("draft") for r in reversed(_of(before, "draft")) if r.get("n") == applied.get("draft")), None)
    return draft if isinstance(draft, dict) else None


def _live(rows: list[dict]) -> dict | None:
    """The draft on the table: the latest one, unless it is in force."""
    latest, applied = _latest(rows), _in_force(rows)
    return None if latest and applied and applied.get("draft") == latest.get("n") else latest


def _open(rows: list[dict]) -> bool:
    return _in_force(rows) is None or rows[-1]["op"] != "applied"


# ------------------------------------------------------------------ starting


def _subject(home: Path, kind: str, ref: str | None) -> dict:
    """What the conversation is about, with the text as it reads now."""
    if kind == "entry":
        _letter, entry = page._entry(user_model.show(home)["containers"], str(ref))  # noqa: SLF001
        return {"kind": kind, "ref": entry["id"], "text": entry["title"]}
    doc = view.portrait(home)
    if kind in ("portrait", "unsure"):
        parts = [{"text": p} for p in view.paragraphs(doc)] if kind == "portrait" else view.questions(doc)
        if not str(ref).isdigit() or int(str(ref)) >= len(parts):
            raise page.PageError("That part of the page has changed. Reload it and open the conversation again.")
        part = parts[int(str(ref))]
        return {"kind": kind, "ref": str(ref), "text": part.get("text"), **({"id": part["id"]} if part.get("id") else {})}
    if kind == "guess":
        row = next((r for r in foresight.rows(home) if r.get("moment") == ref), None)
        if row is None:
            raise page.PageError("That guess is no longer there.")
        return {"kind": kind, "ref": ref, "text": row["situation"]}
    return {"kind": "all", "ref": None, "text": "Everything on this page"}


def _pin(rows: list[dict]) -> dict:
    """The version they last opened, including the very first one."""
    return next((r for r in reversed(rows) if r.get("op") == "pinned"), rows[0])


def _finding_rows(home: Path) -> dict[tuple[str, int], dict]:
    """The display deliberately omits conclusion ids, sets and question keys.
    Join it to the exact version in the append-only ledger, never by title."""
    return {(r["id"], r["version"]): r for r in moments.jsonl(home / "user-findings.jsonl")
            if r.get("op") == "finding" and isinstance(r.get("id"), str) and isinstance(r.get("version"), int)
            and isinstance(r.get("rests_on"), dict) and isinstance(r.get("question") or {}, dict)}


def _current_finding(home: Path, ref: str | None, disc: str, rows: list[dict], *, sending: bool = False) -> None:
    """Under the ledger lock, pin what the page shows on opening or sending."""
    findings = importlib.import_module(".findings", __package__)
    result = findings.page(home, open_id=ref) if ref else {}
    opened = result.get("open")
    if not opened and result.get("state") == "off" and any(i == ref for i, _ in _finding_rows(home)):
        if sending:
            return  # Keep the conversation's last pin while the page is hidden.
        raise page.PageError("Learning about you is switched off, so self-learn cannot open this finding.")
    if not opened or opened["id"] != ref:
        raise page.PageError("That finding is no longer there.")
    pin = {"version": opened["version"], "finding": opened}
    if not rows:
        about = {"kind": "finding", "ref": ref, "text": opened["headline"]}
        _append(home, disc, {"op": "start", "about": about, **pin}, subject="opened")
    elif opened["version"] > _pin(rows)["version"]:
        _append(home, disc, {"op": "pinned", **pin}, subject="pinned")


def start(home: Path, kind: str, ref: str | None = None) -> dict:
    """Open a conversation, or pick up the unfinished one about the same thing."""
    page._person_only()  # noqa: SLF001
    if kind == "finding":
        # Two tabs opening the same finding must pick up the same file.
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            for path in folder(home).glob("disc-*.jsonl"):
                rows = moments.jsonl(path)
                about = rows[0].get("about") if rows else None
                if isinstance(about, dict) and about.get("kind") == kind and about.get("ref") == ref:
                    _current_finding(home, ref, path.stem, rows)
                    return {"discussion": path.stem, "resumed": True}
            disc = "disc-" + uuid.uuid4().hex[:8]
            _current_finding(home, ref, disc, [])
            return {"discussion": disc, "resumed": False}
    about = _subject(home, kind, ref)
    for path in sorted(folder(home).glob("disc-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True):
        rows = moments.jsonl(path)
        if rows and rows[0].get("about") == about and _open(rows):
            return {"discussion": path.stem, "resumed": len(rows) > 1}
    disc = "disc-" + uuid.uuid4().hex[:8]
    _append(home, disc, {"op": "start", "about": about}, subject="opened")
    return {"discussion": disc, "resumed": False}


# ------------------------------------------------------------------- the draft


def _questions(doc: dict) -> dict[str, str]:
    """Only unambiguous spellings can identify a question in a reply."""
    keys: dict[str, set[str]] = {}
    for u in view.questions(doc):
        keys.setdefault(u["text"], set()).add(misses.name_of(u))
    return {text: next(iter(ks)) for text, ks in keys.items() if len(ks) == 1}


def _named_questions(doc: dict, about: dict, source: dict, latest: dict | None) -> set[tuple[str, str]]:
    """A pinned question or a draft may predate this turn. If either half
    of its (text, key) pair changed, do not accept the other half alone."""
    original = {(u["text"], misses.name_of(u)) for u in view.questions(doc)}
    if about["kind"] == "unsure":
        original.add((about["text"], misses.name_of(about)))
    if question := source.get("question"):
        original.add((question["text"], question["key"]))
    for old in _parts(latest["draft"] if latest else None, "settled"):
        if isinstance(old.get("text"), str):
            original.add((old["text"], str(old.get("key") or misses.name_of(old))))
    return original


def _bind_answers(draft: dict, named: set[tuple[str, str]], before: dict[str, str], now: dict[str, str]) -> bool:
    """Bind the model's text to the question from before the call. Drop only
    stale answers, leaving malformed parts for the usual check and repair."""
    answers = draft.get("settled")
    if not isinstance(answers, list):
        return False
    kept = []
    for part in answers:
        if isinstance(part, dict) and isinstance(text := part.get("text"), str):
            key = before.get(text)
            if any(before.get(t) != k or now.get(t) != k for t, k in named
                   if t == text or k in (key, now.get(text), part.get("key"), part.get("id"))):
                continue
            if key and part.get("key", key) == key and part.get("id") in (None, key):
                part = {**part, "key": key, "id": key if key != text else None}
        kept.append(part)
    draft["settled"] = kept
    return len(kept) != len(answers)


def check(draft: Any, home: Path, *, before: dict[str, str] | None = None) -> list[str]:
    """What is wrong with a draft, in words the model can act on."""
    if not isinstance(draft, dict):
        return ["the draft must be one JSON object"]
    for part in ("entries", "drop", "portrait", "settled"):
        if not isinstance(draft.get(part) or [], list) or not all(isinstance(x, dict) for x in draft.get(part) or []):
            return [f"{part} must be a list of objects"]
    containers = user_model.show(home)["containers"]
    known = moments.load(home).moments
    doc = view.portrait(home)
    held = {e["id"]: (c, e) for c in containers for e in containers[c] if e["status"] == "CURRENT"}
    entries, wrong = draft.get("entries") or [], []
    keys = [e.get("key") for e in entries]
    if len(set(map(str, keys))) != len(keys) or not all(isinstance(k, str) and k and k[:3] != "um-" for k in keys):
        wrong.append("every entry needs a key of its own, a short name and not an id")
    gone: set[str] = set()
    for e in entries:
        what = f"entry {e.get('key')}"
        texts = [_text(e, k, 4000) for k in ("title", "because", "limits")]
        if not texts[0] or not texts[1]:
            wrong.append(f"{what}: title and because are needed")
        if len(texts[0]) > TITLE_MAX:
            wrong.append(f"{what}: the title is longer than {TITLE_MAX} characters")
        if any(user_model._FORBIDDEN_RE.search(t) for t in texts):  # noqa: SLF001
            wrong.append(f"{what}: uses one of the words that are never used")
        if e.get("kind") not in ("principle", "belief"):
            wrong.append(f"{what}: kind must be principle or belief")
        if not isinstance(e.get("about"), str) or e["about"] not in view.SUBJECTS:
            wrong.append(f"{what}: about must be one of {', '.join(view.SUBJECTS)}")
        missing = [i for i in _ids(e, "from") if i not in held] + [
            m for m in _ids(e, "moments") + _ids(e, "against") if m not in known]
        if missing:
            wrong.append(f"{what}: no such {', '.join(missing[:5])}")
        if off := user_model.barred(containers, texts[0]) & {*_ids(e, "moments"), *_ids(e, "against")}:
            wrong.append(f"{what}: {', '.join(sorted(off))} said nothing about this line and was taken off it; leave it out")
        gone |= set(_ids(e, "from"))
    for d in draft.get("drop") or []:
        if str(d.get("id")) not in held:
            wrong.append(f"drop: no such entry {d.get('id')}")
        elif str(d["id"]) in gone:
            wrong.append(f"drop: {d['id']} already gives way to an entry")
        gone.add(str(d.get("id")))
        if user_model._FORBIDDEN_RE.search(_text(d, "why", 500)):  # noqa: SLF001
            wrong.append("drop: why uses one of the words that are never used")
    if draft.get("order"):
        stands = ({i for i, (c, _e) in held.items() if c == "F"} - gone
                  | {e["key"] for e in entries if e.get("kind") == "principle" and isinstance(e.get("key"), str)})
        if set(_ids(draft, "order")) != stands:
            wrong.append(f"order must name exactly the principles that would stand: {', '.join(sorted(stands))}")
    changed = [p["was"] for p in draft.get("portrait") or [] if isinstance(p.get("was"), str)]
    if len(set(changed)) != len(changed):
        wrong.append("portrait: each paragraph may be changed only once")
    for p in draft.get("portrait") or []:
        if p.get("was") is not None and p["was"] not in (doc.get("portrait") or []):
            wrong.append("portrait: 'was' must be a paragraph exactly as it stands")
        if p.get("was") is None and not isinstance(p.get("now"), str):
            wrong.append("portrait: give the paragraph it changes, or the text to add")
    questions = _questions(doc)
    for s in draft.get("settled") or []:
        if (not isinstance(s.get("text"), str) or s["text"] not in questions or not _text(s, "answer", 1000)
                or (before is not None and before.get(s["text"]) != questions[s["text"]])
                or s.get("id") not in (None, questions[s["text"]])
                or ("key" in s and (s["key"] != questions[s["text"]] or s["key"] != misses.name_of(s)))):
            wrong.append("settled: give a question exactly as it stands and what they answered")
    if secret_scan(json.dumps(draft, ensure_ascii=False)):
        wrong.append("the draft holds something that looks like a secret")
    return wrong


def _order(rows: list[places.Row], draft: dict, names: dict[str, str], *,
           follows: dict[str, str] | None = None) -> list[places.Row]:
    """Use the same inheritance for the preview and the accepted draft."""
    heirs: dict[str, list[str]] = {}
    additions = []
    for e in draft.get("entries") or []:
        if e.get("kind") == "principle":
            new = names[e["key"]]
            additions.append(new)
            for i in _ids(e, "from"):
                heirs.setdefault(i, []).append(new)
    chosen = [names.get(i, i) for i in _ids(draft, "order")] if follows is not None else []
    return places.place(rows, replace=heirs, extra=additions, proposed=chosen or None, choose=bool(chosen),
                        follows=follows)


def _put_in_place(rows: list[dict], applied: dict) -> dict[str, list[str]]:
    """What the row *applied* made of each entry it took the place of."""
    entries, new = _parts(_applied_draft(rows, applied), "entries"), _ids(applied, "made")
    into: dict[str, list[str]] = {}
    for e, made in zip(entries, new) if len(entries) == len(new) else ():  # a damaged one does not say which is which
        for source in _ids(e, "from"):
            into.setdefault(source, []).append(made)
    return into


def splits(home: Path) -> dict[str, list[list[str]]]:
    """For each entry that a draft they applied put something in place of, what
    that was. The entry itself names only the first of several."""
    found: dict[str, list[list[str]]] = {}
    for rows in _files(home):
        for applied in _of(rows, "applied"):
            for source, made in _put_in_place(rows, applied).items():
                found.setdefault(source, []).append(made)
    return found


def _replaced(draft: dict) -> set[str]:
    return ({i for e in draft.get("entries") or [] for i in _ids(e, "from")}
            | {str(d.get("id")) for d in draft.get("drop") or []})


def _settled(home: Path, draft: dict) -> dict:
    """*draft* without an order that would move nothing."""
    entries = draft.get("entries") or []
    containers = user_model.show(home)["containers"]
    rows = places.current(view.portrait(home), containers)
    default = _order(rows, draft, {e["key"]: e["key"] for e in entries})
    standing = {e["id"] for e in containers["F"] if e["status"] == "CURRENT"} - _replaced(draft)
    standing.update(e["key"] for e in entries if e.get("kind") == "principle")
    if _ids(draft, "order") == [i for i in places.ids(default) if i in standing]:
        draft = {**draft, "order": None}
    return draft


SIDES = ("moments", "against")
_CARRIED = ("Self-learn carried the evidence over as it stands and did not weigh it, because not all of it was in view when "
            "self-learn answered.")


def _lists(entry: dict, known: dict[str, dict]) -> dict[str, list[str]]:
    """Everything behind a conclusion, by side, as a request shows it and a draft remembers it."""
    return {name: [m for m in _ids(entry, side) if m in known] for name, side in zip(("for", "against"), SIDES, strict=True)}


def _block(entry: dict, known: dict[str, dict]) -> str:
    """Those lists for a request."""
    lists = _lists(entry, known)
    return "\n".join([f"{entry['id']} {entry['title']}", "FOR IT", *(_moment_line(known[m]) for m in lists["for"]),
                      "AGAINST IT", *(_moment_line(known[m]) for m in lists["against"])])


def _stored(draft: Any, containers: dict[str, list[dict]], known: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """What Apply makes of each entry of *draft*, and why a merge or a split
    cannot be made. The evidence a draft chooses stands only if both lists of
    every conclusion the entry comes from are now exactly what was shown as the
    draft was written (``shown``; one without a record was not shown, and a draft
    from before there were any stands as written). Otherwise the new line takes it
    all over, each moment on the side it has now."""
    held = {e["id"]: e for c in containers.values() for e in c}
    shown = draft.get("shown") if isinstance(draft, dict) else None
    entries, made = _parts(draft, "entries"), []
    for e in entries:
        sources, title = _ids(e, "from"), _text(e, "title", TITLE_MAX)
        now = {i: _lists(held.get(i, {}), known) for i in sources}
        theirs = [[m for i in sources for m in now[i][name]] for name in ("for", "against")]
        carried = isinstance(shown, dict) and any(shown.get(i) != now[i] for i in sources)
        named = [[] if carried else [m for m in _ids(e, side) if m in known] for side in SIDES]
        # A side that is not named is theirs, without what is named on the other.
        mine, against = (own or [m for m in old if m not in other] for own, old, other in zip(named, theirs, reversed(named), strict=True))
        off = user_model.barred(containers, title)
        mine = [m for m in dict.fromkeys(mine) if m not in off]
        made.append({"from": sources, "kind": e.get("kind"), "title": title, "because": _text(e, "because", 2000),
                     "limits": _text(e, "limits", 1000) or None, "about": e.get("about"), "moments": mine,
                     "against": [m for m in dict.fromkeys(against) if m not in mine and m not in off], "carried": carried})
        shared = [i for i in sources if any(i in _ids(x, "from") for x in entries if x is not e)]
        why = None
        if carried and shared:
            why = (f"Self-learn did not split {_titles(held, shared)}: not all of its evidence was in view when self-learn "
                   "answered, so self-learn cannot say which part belongs to which piece.")
        elif carried and len(sources) > 1 and set(theirs[0]) & set(theirs[1]):
            why = (f"Self-learn did not merge {_titles(held, sources)}: a moment speaks for one and against another, and "
                   "not all of their evidence was in view when self-learn answered.")
        made[-1]["refused"] = why
    return made, list(dict.fromkeys(m["refused"] for m in made if m["refused"]))


def _titles(held: dict[str, dict], ids: list[str]) -> str:
    *most, last = [f"“{held.get(i, {}).get('title')}”" for i in ids]
    return f"{', '.join(most)} and {last}" if most else last


def _as_stored(home: Path, draft: Any) -> tuple[list[dict], list[str]]:
    return _stored(draft, user_model.show(home)["containers"], moments.load(home).moments)


def _bring(home: Path, ids: list[str], room: int) -> tuple[str, dict[str, dict], list[str], list[str]]:
    """Everything behind the conclusions *ids*, in that order and each whole or not
    at all: the text, their lists, those that have to wait for another request,
    and those that would not fit in *room* even alone."""
    known = moments.load(home).moments
    held = {e["id"]: e for c in user_model.show(home)["containers"].values() for e in c}
    parts, lists, later, never, left = [], {}, [], [], room
    for i in ids:
        if i not in held:
            continue
        block = _block(held[i], known)
        if len(block) + 2 > room:
            never.append(i)
        elif len(block) + 2 > left:
            later.append(i)
        else:
            parts.append(block)
            lists[i] = _lists(held[i], known)
            left -= len(block) + 2
    return "\n\n".join(parts), lists, later, never


def _promised(home: Path, rows: list[dict]) -> tuple[list[str], list[str]]:
    """The conclusions the last reply said this request would bring, each by the
    one that this conversation has put in its place since, and what to tell the
    person of any that is gone otherwise."""
    held, told, found = _held(home), [], []
    applied = _in_force(rows)
    into = _put_in_place(rows, applied) if applied else {}
    for i in next((_ids(r, "bring") for r in reversed(rows) if r["op"] == "said" and r["who"] == "agent"), []):
        now = [i] if i in held else into.get(i, [])
        if len(now) == 1 and now[0] in held:
            found.append(now[0])
        else:
            _letter, entry = user_model._find(user_model.show(home)["containers"], i)  # noqa: SLF001
            told.append(f"Self-learn cannot have everything behind {_titles({i: entry or {}}, [i])} in view as it said it would, "
                        "because that conclusion has been replaced or taken out since.")
    return list(dict.fromkeys(found)), told


def _held(home: Path) -> dict[str, dict]:
    return {e["id"]: e for c in user_model.show(home)["containers"].values() for e in c if e["status"] == "CURRENT"}


def _too_much(held: dict[str, dict], ids: list[str]) -> str:
    return f"There is more behind {_titles(held, ids)} than fits one reply, so self-learn cannot weigh it."


def _as_saved(home: Path, draft: dict, latest: dict | None) -> tuple[dict | None, list[str], list[list[str]]]:
    """*draft* without what it may not do for want of evidence in view, what to
    tell the person, and the conclusions of each such change. What it chose of a
    conclusion that was not shown is taken out for good, with the record, so that
    nothing later can bring it back. A split or a merge that is not made goes
    with all that shares a conclusion with it. None when nothing is left, or when
    the draft before it would lose by that: then that one stands, whole."""
    held, entries = _held(home), _parts(draft, "entries")
    made = _as_stored(home, draft)[0]
    chose = [m["carried"] and bool(_ids(e, "moments") or _ids(e, "against")) for e, m in zip(entries, made, strict=True)]
    wants = [m["from"] for m, c in zip(made, chose, strict=True) if c or m["refused"]]
    gone = {i for m in made if m["refused"] for i in m["from"]}
    for _e in entries:  # as often as it can take to reach the last of them
        gone |= {i for m in made if gone.intersection(m["from"]) for i in m["from"]}
    told = [m["refused"] for m in made if m["refused"]]
    kept, words, shown = [], [], dict(draft["shown"])
    for e, m, c in zip(entries, made, chose, strict=True):
        if gone.intersection(m["from"]):
            continue
        if m["carried"]:
            e = {**e, "moments": [], "against": []}
            for i in m["from"]:
                shown.pop(i, None)
        if c:
            words.append(f"Self-learn kept the new wording for {_titles(held, m['from'])} with all the evidence behind it, because "
                         "not all of that was in view when self-learn answered.")
        kept.append(e)
    draft = {**draft, "entries": kept, "shown": shown}
    if gone:
        old = latest["draft"] if latest else {}
        # The order names what was not made, and the summary tells of it.
        ordered, draft = draft.get("order"), {**draft, "order": None, "summary": None}
        if _empty(draft) or gone & _replaced(old) or old.get("order"):
            return None, [*told, "Your draft is unchanged." if latest else "Nothing was put into the draft."], wants
        if ordered:
            words.append("The order was left out of the draft, because it named what was not made.")
    return draft, [*told, *words], wants


def _changes(home: Path, draft: Any) -> set[tuple]:
    """The conclusions Apply would store for *draft*, and those it would drop."""
    return {tuple(frozenset(v) if isinstance(v, list) else v for k, v in e.items() if k not in ("carried", "refused"))
            for e in _as_stored(home, draft)[0]} | {("drop", str(x.get("id"))) for x in _parts(draft, "drop")}


def _useless(home: Path, draft: dict, latest: dict | None) -> bool:
    """Whether *draft* changes no conclusion in a way that neither the draft
    before it nor the model has already."""
    held = [{**e, "from": [e["id"]], "kind": "principle" if c == "F" else "belief"}
            for c, entries in user_model.show(home)["containers"].items() for e in entries if e["status"] == "CURRENT"]
    return not _changes(home, draft) - _changes(home, latest["draft"] if latest else None) - _changes(home, {"entries": held})


def _empty(draft: Any) -> bool:
    return not isinstance(draft, dict) or not any(
        draft.get(k) for k in ("entries", "drop", "order", "portrait", "settled"))


def cards(home: Path, draft: dict) -> list[dict]:
    """The draft as before-and-after pairs, for the page and for the
    prediction. ``kind``: reword, split, merge, new, drop, order, portrait,
    settle."""
    containers = user_model.show(home)["containers"]
    held = {e["id"]: e for c in containers.values() for e in c}

    def old(i: str) -> dict:
        e = held.get(i, {})
        return {"id": i, "title": e.get("title"), "because": e.get("because"), "limits": e.get("limits")}

    def new(e: dict) -> dict:
        return {**{k: e[k] for k in ("title", "because", "limits")}, "principle": e["kind"] == "principle", "moments": len(e["moments"])}

    out: list[dict] = []
    entries = _parts(draft, "entries")
    made = {e.get("key"): m for e, m in zip(entries, _as_stored(home, draft)[0], strict=True)}
    done: set[Any] = set()
    for e in entries:
        if e.get("key") in done:
            continue
        sources = _ids(e, "from")
        family = [x for x in entries if sources and set(_ids(x, "from")) & set(sources)]
        done |= {x.get("key") for x in family or [e]}
        before = list(dict.fromkeys(i for x in family for i in _ids(x, "from")))
        kind = ("new" if not sources else "split" if len(family) > 1 else "merge" if len(before) > 1 else "reword")
        after = [made[x.get("key")] for x in family or [e]]
        out.append({"kind": kind, "before": [old(i) for i in before], "after": [new(m) for m in after],
                    **({"why": _CARRIED} if any(m["carried"] for m in after) else {})})
    for d in draft.get("drop") or []:
        out.append({"kind": "drop", "before": [old(str(d.get("id")))], "after": [], "why": _text(d, "why", 500)})
    for p in draft.get("portrait") or []:
        out.append({"kind": "portrait", "before": [{"title": p["was"]}] if p.get("was") else [],
                    "after": [{"title": " ".join(p["now"].split())}] if isinstance(p.get("now"), str) else []})
    if draft.get("order"):
        names = {e.get("key"): _text(e, "title", TITLE_MAX) for e in entries}
        now = view.in_order(containers["F"], places.ids(view.portrait(home).get("order") or []))
        out.append({"kind": "order", "before": [{"title": e["title"]} for e in now],
                    "after": [{"title": names.get(i) or held.get(i, {}).get("title")} for i in _ids(draft, "order")]})
    for s in draft.get("settled") or []:
        out.append({"kind": "settle", "before": [{"title": s.get("text")}], "after": [{"title": _text(s, "answer", 1000)}]})
    return out


# -------------------------------------------------------------------- talking


def _near(text: str, known: dict[str, dict], skip: set[str], n: int, pool: Callable[[dict], bool] = lambda _m: True) -> list[dict]:
    wanted = set(re.findall(r"\w{4,}", text.lower()))
    scored = [(len(wanted & set(re.findall(r"\w{4,}", json.dumps(m, ensure_ascii=False).lower()))), m)
              for m in known.values() if m["id"] not in skip and pool(m)]
    return [m for score, m in sorted(scored, key=lambda s: s[0], reverse=True)[:n] if score > 1]


def _moment_line(m: dict) -> str:
    said = f'"{m["quote"]}"' if m.get("quote") else f"(clicked: {m.get('picked')})"
    return f"{m['id']} {str(m['at'])[:10]} {m.get('project')}, {m.get('mood')}: {said} | {m['situation']} | {m['shows']}"


def _finding_context(home: Path, opened: dict, source: dict) -> tuple[str, set[str], dict[str, dict]]:
    """Spend the budget on complete rows. A large supporting side must not
    crowd out opposing moments, or the other conclusions in the finding.
    With the moments shown, and the lists of each conclusion shown in full."""
    findings = importlib.import_module(".findings", __package__)
    stock = findings.stock(home)
    rests = source.get("rests_on", {})
    gone, others = findings.changes(stock, source) if source else (["The original record is unavailable."], [])

    def encode(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)

    # One that was folded into another is named with what it became, which is
    # shown once, whatever leads there. A decision keeps the one it went by.
    folded: dict[str, str] = getattr(stock, "became", {})
    became = {i: folded[i] for i in rests if i not in stock.entries and i in folded}
    ours: list[str] = list(dict.fromkeys([*rests, *became.values()]))
    # The lists of moment ids belong with the evidence below, not the prose.
    conclusions = {}
    sides = {}
    for i in ours:
        if i in became:
            conclusions[i] = {"became": became[i]}
            continue
        entry = stock.entries.get(i)
        conclusions[i] = ({k: v for k, v in entry.items() if k not in ("moments", "against")} if entry else None)
        if entry:
            for side, label in (("moments", "for"), ("against", "against")):
                ids = [m for m in _ids(entry, side) if m in stock.moments]
                sides[f"{i} {label}"] = sorted(ids, key=lambda m: str(stock.moments[m].get("at")), reverse=True)

    sets = source.get("sets", {})
    selected = {i for group in sets.values() for i in _ids(group, "ids")}
    cases = set()
    for exhibit in source.get("exhibits", []):
        if exhibit.get("kind") == "cases":
            for name in _ids(exhibit, "sets"):
                cases.update(_ids(exhibit, "ids") if "ids" in exhibit else _ids(sets.get(name, {}), "ids"))
    decisions = [d for i, d in stock.decisions.items() if i in selected or not set(ours).isdisjoint(_ids(d, "from"))]
    predictions = [stock.predictions[i] for i in stock.predictions if i in cases]
    for i, p in stock.predictions.items():
        went_by = foresight.went_by(p) or []
        if i not in cases and (i in selected or not set(ours).isdisjoint(went_by)):
            day = moments.local_day(p.get("at") or p.get("date"))
            predictions.append({"day": str(day) if day else None, "result": p.get("verdict"), "from": went_by})

    # Reserve the headings and the longest possible omission counts before
    # admitting any rows. Each subsequent line costs one newline plus its text.
    counts = {name: len(ids) for name, ids in sides.items()}
    counts["DECISIONS AND RESULTS"] = len(decisions)
    counts["CASES AND OUTCOMES"] = len(predictions)
    lines: dict[str, list[str]] = {name: [] for name in counts}

    def render() -> str:
        parts = ["THE FINDING AS SHOWN", finding, "CONCLUSIONS NOW (null if gone; \"became\" names the one that took its place)", own,
                 "MOMENTS FOR AND AGAINST, BY CONCLUSION"]
        for name, group in lines.items():
            parts.append(f"{name} ({counts[name] - len(group)} left out)")
            parts.extend(group)
        parts.extend(["CHANGED SINCE THEN", changes])
        return "\n".join(parts)

    finding, own = encode(opened), encode(conclusions)
    changes = encode({"gone": gone, "different or added": others})
    # A single oversized field can exceed the entire budget. Keep complete
    # fields in that case too, and disclose the omission.
    if len(render()) > FINDING_CHARS and len(changes) > 500:
        changes = f"{len(gone)} rows that are gone and {len(others)} different or added ones left out"
    if len(render()) > FINDING_CHARS:
        # Drop an oversized field as a whole, keeping the other fields.
        details = dict(opened)
        omitted = []
        for key in sorted(("exhibits", "lead", "consequence", "settle"), key=lambda k: -len(encode(opened.get(k)))):
            if len(render()) <= FINDING_CHARS:
                break
            omitted.append(key)
            details.pop(key, None)
            finding = encode({**details, "fields left out": omitted})
    if len(render()) > FINDING_CHARS:
        own = encode({i: e.get("title", e) if e else None for i, e in conclusions.items()}) + "\nOther details left out"
    left = FINDING_CHARS - len(render())
    if left < 0:
        return "THE FINDING AS SHOWN\nThe finding and its evidence are too large to include.", set(), {}

    def include(name: str, row: dict) -> bool:
        nonlocal left
        text = encode(row)
        if len(text) + 1 > left:
            return False
        lines[name].append(text)
        left -= len(text) + 1
        return True

    shown = set()
    for index in range(max(map(len, sides.values()), default=0)):
        for name, ids in sides.items():
            if index < len(ids) and include(name, stock.moments[ids[index]]):
                shown.add(ids[index])
    for row in decisions:
        include("DECISIONS AND RESULTS", row)
    for row in predictions:
        include("CASES AND OUTCOMES", row)
    full = {i: _lists(stock.entries[i], stock.moments) for i in ours if i in stock.entries
            and all(len(lines[f"{i} {side}"]) == counts[f"{i} {side}"] for side in ("for", "against"))}
    return render(), shown, full


def _behind(home: Path, about: dict, known: dict[str, dict], *, pin: dict | None = None,
            source: dict | None = None) -> tuple[str, set[str], dict[str, dict]]:
    """What there is about what they are pointing at, its moments, and the lists
    of each conclusion shown in full. What is behind a conclusion they opened is
    left to :func:`_bring`, which knows the room."""
    if pin:
        return _finding_context(home, pin["finding"], source or {})
    ids: list[str] = []
    lead = ""
    containers = user_model.show(home)["containers"]
    if about["kind"] == "entry":
        _letter, entry = user_model._find(containers, about["ref"])  # noqa: SLF001
        if entry is not None:
            lead = view.entry_text(entry, known, view.standing(containers), show=0)
            seen = {m for side in _lists(entry, known).values() for m in side}
            for row in page._used(home).get(entry["id"], [])[:3]:  # noqa: SLF001
                for path in (home / "cases").glob(f"[0-9]*/{row['case']}.md"):
                    lead += f"\n\nA DECISION THAT LEANED ON IT, {row['date']}\n" + path.read_text(encoding="utf-8")[:2500]
            return lead.strip(), seen, {}
    elif about["kind"] == "unsure":
        unsure = next((u for u in view.questions(view.portrait(home)) if misses.name_of(u) == misses.name_of(about)), {})
        ids = unsure.get("moments") or []
    elif about["kind"] == "guess":
        row = next((r for r in foresight.rows(home) if r.get("moment") == about["ref"]), None)
        if row:
            lead = (f"Being decided: {row['situation']}\nThe guess: {row['guessed']} ({row['because']})\n"
                    f"What they did: {row['did']}\nHow it compared: {row['verdict']}. {row['why']}")
            if came_of := misses.outcome(row, misses.by_id(containers)):
                lead += f"\nWhat self-learn did about it, on {came_of['at'][:10]}: {came_of['text']}"
            ids = [about["ref"]]
    shown = [known[i] for i in ids if i in known]
    text = lead + ("\n\nTHE MOMENTS BEHIND IT\n" + "\n".join(map(_moment_line, shown)) if shown else "")
    return text.strip(), {m["id"] for m in shown}, {}


def _conversation(rows: list[dict]) -> str:
    lines = []
    for r in rows:
        if r["op"] == "said":
            lines.append(f"{'They' if r['who'] == 'you' else 'You'}: {r['text']}")
        elif r["op"] == "applied":
            lines.append("(They applied the draft. It is now part of the model, and the draft is empty.)")
        elif r["op"] == "undone":
            lines.append("(They undid the draft. The current order of perspectives was kept.)" if r.get("kept_later_order")
                         else "(They undid that. The model is as it was before.)")
    return "\n\n".join(lines[-60:])


class _Reply:
    """Passes on the reply as it is written, and nothing after the mark."""

    def __init__(self, send: Callable[[dict], None] | None) -> None:
        self._send, self._raw, self._sent = send, "", 0

    def __call__(self, event: dict) -> None:
        if self._send is None or event.get("ev") != "delta" or not isinstance(event.get("text"), str):
            return
        self._raw += event["text"]
        at = self._raw.find(MARK)
        upto = at if at >= 0 else len(self._raw) - len(MARK)
        if upto > self._sent:
            self._send({"ev": "delta", "text": self._raw[self._sent:upto]})
            self._sent = upto


_CHANGED = "The question has changed. You can no longer answer it here."


@usage.as_run("talk")
def say(home: Path, disc: str, text: str, *, send: Callable[[dict], None] | None = None) -> dict:
    """One turn: their words, the reply, and the draft if it moved. Their
    words are kept even when no reply comes, so nothing has to be retyped."""
    page._person_only()  # noqa: SLF001
    text = page._words(text)  # noqa: SLF001
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        rows = moments.jsonl(_path(home, disc))
        if rows[0]["about"]["kind"] == "finding":
            _current_finding(home, rows[0]["about"]["ref"], disc, rows, sending=True)
        if not (rows[-1]["op"] == "said" and rows[-1]["who"] == "you" and rows[-1]["text"] == text):
            _append(home, disc, {"op": "said", "who": "you", "text": text}, subject="said")
        rows = moments.jsonl(_path(home, disc))
    about = rows[0]["about"]
    pin = _pin(rows) if about["kind"] == "finding" else None
    if pin:
        about = _about(home, rows)
    source = _finding_rows(home).get((about["ref"], pin["version"]), {}) if pin else {}
    invitation = (pin["finding"].get("settle") or {}).get("text") if pin and not source.get("question") else None
    known = moments.load(home).moments
    behind, seen, full = _behind(home, about, known, pin=pin, source=source)
    said = " ".join(r["text"] for r in rows if r["op"] == "said" and r["who"] == "you")
    near = _near(f"{about['text']} {said}", known, seen, 30)
    latest = _live(rows)
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        doc = view.portrait(home)
        before = _questions(doc)
        named = _named_questions(doc, about, source, latest)
        model = view.for_agents(home)
    parts = [FORM, "THE MODEL, AS THE AGENTS READ IT\n" + model,
             f"WHAT THEY OPENED THIS CONVERSATION ABOUT\n{about['text']}" + (f"\n\n{behind}" if behind else "")]
    if pin:
        parts.append("The finding is self-learn's own reading and may be wrong. Base each draft line on what "
                     "the person says, never on the finding's words. Only a waiting question can be answered.")
    if near:
        parts.append("OTHER MOMENTS THAT MAY BEAR ON IT\n" + "\n".join(map(_moment_line, near)))
    parts += ["THE DRAFT AS IT STANDS\n" + (json.dumps(
        {k: v for k, v in latest["draft"].items() if k != "shown"}, ensure_ascii=False, indent=1) if latest else "(empty)")]
    told = next((r for r in reversed(_of(rows, "outcomes")) if latest and r["draft"] == latest["n"]), None)
    if told:
        parts.append("WHAT THAT DRAFT IS PREDICTED TO CHANGE (they see this beside the talk)\n" + "\n".join(
            f"- ({x['effect']}) {x['situation']} Today: {x['now']} With the draft: {x['then']}" for x in told["examples"])
            + f"\n{told['note']}")
    parts += ["THE CONVERSATION SO FAR\n" + _conversation(rows), "Reply to their last message.\n\n" + FORM]
    # What the last reply was promised, then what they opened, then what the draft as it stands was allowed to choose
    # from, which this reply writes again. The whole request keeps to the limit, with room for a correction of the draft.
    room = CALL_CHARS - len(DOCTRINE) - sum(len(p) + 2 for p in parts) - 20_000
    asked, notes = _promised(home, rows)
    subject = [about["ref"]] if about["kind"] == "entry" else []
    stands = latest["draft"] if latest else {}
    chosen = [i for e in _parts(stands, "entries") for i in _ids(e, "from") if i in (stands.get("shown") or ())]
    evidence, brought, later, never = _bring(home, [i for i in dict.fromkeys([*asked, *subject, *chosen]) if i not in full], room)
    later = [i for i in later if i in asked]
    notes += [_too_much(_held(home), [i]) for i in never if i in asked]
    if evidence:
        parts.insert(3, "EVERYTHING BEHIND THESE LINES, so that you can split, merge or choose moments for them now\n\n" + evidence)
    shown_anyway, full = full, {**full, **brought}
    prompt = "\n\n".join(parts)
    name = f"discuss-{disc[5:]}-{int(time.time()):x}"
    from ..usage import Tag
    request = Tag("talk.reply")
    raw = answer(home, task="user_distiller", name=name, request=request, doctrine=DOCTRINE, prompt=prompt, timeout=TIMEOUT,
                 on_event=_Reply(send))
    reply, marked, tail = raw.partition(MARK)
    reply = ask_mod.redact(reply.strip()) or "I've moved the draft."
    if not marked or tail.strip().strip("`").strip() == "null":
        return _save_reply(home, disc, reply, bool(marked), None, notes, later)
    unchanged = "Your draft is unchanged." if latest else "Nothing was put into the draft."
    undone: list[str] = []  # what could not be done, for the person
    answered = False        # whether the draft answered the finding's closing question, which is no waiting one
    for attempt in (1, 2):
        try:
            draft = {**as_json(tail), "shown": full}
            # The questions cannot move again between checking and saving.
            # Both calls, including a possible repair, stay outside this lock.
            with intents.ledger_write(home) as recovered:
                intents.announce_recovered(recovered)
                # Before anything is bound: a waiting question may read the same.
                invited = [s for s in _parts(draft, "settled") if invitation and s.get("text") == invitation]
                if invited:
                    draft["settled"] = [s for s in draft["settled"] if s not in invited]
                if _bind_answers(draft, named, before, _questions(view.portrait(home))):
                    undone.append(_CHANGED)
                wrong = [] if _empty(draft) else check(draft, home, before=before)
                if invited:
                    answered = True
                    wrong.append("The finding's closing question is not a waiting question. Leave that answer "
                                 "out of settled and express what they told you as a change to a conclusion.")
                if not wrong:
                    if not _empty(draft):
                        draft = _settled(home, draft)
                    # Only null empties a draft. One that comes to nothing leaves the draft before it.
                    if _empty(draft) and attempt == 1:
                        return _save_reply(home, disc, reply, False, None, [*notes, *undone, unchanged], later)
                    if _empty(draft) or answered and _useless(home, draft, latest):
                        break
                    saved, told, wants = _as_saved(home, draft, latest)
                    promise, later = _next(home, wants, later, shown_anyway, room)
                    return _save_reply(home, disc, reply, saved is not None, saved, [*notes, *undone, *told, *promise], later)
        except CallFailed as exc:
            wrong = [str(exc)]
        if attempt == 2:
            break
        fix = (f"{prompt}\n\nYOUR REPLY\n{reply}\n\nYOUR DRAFT\n{tail}\n\nThe draft "
               "cannot be used yet:\n" + "\n".join(f"- {w}" for w in wrong[:20])
               + "\n\nGive only the corrected draft, whole, as one JSON object. It takes the place of the one above.")
        if len(DOCTRINE) + len(fix) > CALL_CHARS:
            undone.append("Self-learn's draft of that change had a fault, and to correct it takes more than fits one request.")
            break
        if send:
            send({"ev": "drafting"})
        try:
            tail = answer(home, task="user_distiller", name=f"{name}-fix", request=request, doctrine=DOCTRINE, timeout=TIMEOUT, prompt=fix)
        except CallFailed:
            break  # the reply they have read is kept all the same
    if answered:
        undone.append(f"Self-learn could not turn your answer to “{invitation}” into a change.")
    return _save_reply(home, disc, reply, False, None, [*notes, *(undone or [
        "That change could not be put into the draft. Say it once more, or differently."]), unchanged], later)


def _next(home: Path, wants: list[list[str]], later: list[str], anyway: dict[str, dict], room: int) -> tuple[list[str], list[str]]:
    """What the next request brings for the changes in *wants*, after what was
    left for *later*, and what to tell the person of it. All that a change needs
    has to fit in one request with what is shown *anyway*."""
    held, known = _held(home), moments.load(home).moments
    size = {i: len(_block(held[i], known)) + 2 for i in {*later, *(i for want in wants for i in want)} & held.keys()}
    told, promised, bring = [], [], list(later)
    left = room - sum(size.get(i, 0) for i in later)
    for want in wants:
        new = [i for i in want if i not in anyway and i not in promised]
        if sum(size[i] for i in want if i not in anyway) > room:
            told.append(_too_much(held, want))
            continue
        bring += [i for i in want if i not in bring]
        if (needs := sum(size[i] for i in new if i not in later)) <= left:
            left -= needs
            promised += [i for i in want if i not in promised]
    if promised:
        told.insert(0, f"Self-learn's next reply in this conversation will have everything behind {_titles(held, promised)} in view.")
    return told, bring


def _save_reply(home: Path, disc: str, reply: str, moved: bool, draft: dict | None, told: list[str], bring: list[str]) -> dict:
    """Keep the reply, the draft if it *moved*, what the person is *told* beside
    it, and the conclusions whose evidence the next request is to *bring*."""
    problem = " ".join(dict.fromkeys(told)) or None
    out: list[dict] = [{"op": "said", "who": "agent", "text": reply, **({"problem": problem} if problem else {}),
                        **({"bring": bring} if bring else {})}]
    number = len(_of(moments.jsonl(_path(home, disc)), "draft")) + 1
    if moved:
        out.append({"op": "draft", "n": number, "draft": None if _empty(draft) else draft})
    _append(home, disc, *out, subject="replied")
    return {"reply": reply, "draft": number if moved and not _empty(draft) else None, "moved": moved, "problem": problem}


def clear(home: Path, disc: str) -> dict:
    """Empty the draft without a word."""
    page._person_only()  # noqa: SLF001
    rows = moments.jsonl(_path(home, disc))
    _append(home, disc, {"op": "draft", "n": len(_of(rows, "draft")) + 1, "draft": None}, subject="cleared")
    return {"message": "The draft is empty again."}


# --------------------------------------------------------- what it would change

OUTCOMES_TIMEOUT = 240.0
PREDICT = """\
Background agents make small decisions for a person from a model of them. A change to that model is being
considered. Show the person what it would do, with three to five examples, so they can judge the change by
its effect.

You have the model as it stands, the change, and real situations: decisions the agents made, and choices
the person faced. Use real ones wherever one fits; invent a likely one only when none does. For each, say
what an agent would do today from the model as it stands, and what it would do with the change.

Be truthful, not persuasive:
- Most situations would come out the same. If the change only improves the wording, say that, and show one
  example that stays the same.
- Show where the change could go too far: a situation in which an agent following it would do something
  this person would probably not want. Look for one properly. If there really is none, say so in the note.
- What an agent does follows from the whole model, not from the changed line alone.
- These are predictions. Do not say what happened, only what an agent would do.

Write to the person as "you", concretely and briefly, one or two sentences each, in plain words, with no
ids and no names of lines. Answer with one JSON object and nothing else:
{"examples": [{"from": "case-..., mo-... or invented", "situation": "...", "now": "what an agent would do today",
  "then": "what it would do with the change", "effect": "changes | same | too far"}],
 "note": "one sentence: what it comes down to"}"""


def _situations(home: Path, draft: dict, text: str) -> tuple[str, dict[str, str]]:
    """Real situations to try the change on, and the day of each."""
    touched = [i for e in draft.get("entries") or [] for i in _ids(e, "from")]
    touched += [str(d.get("id")) for d in draft.get("drop") or []]
    used = page._used(home)  # noqa: SLF001
    cited = [r for i in dict.fromkeys(touched) for r in used.get(i, [])[:4]]
    paths = {p.stem: p for p in (home / "cases").glob("[0-9]*/case-*.md")}
    recent = sorted(((page._cases[str(p)][1], c) for c, p in paths.items() if str(p) in page._cases),  # noqa: SLF001
                    reverse=True)[:8]
    days = {r["case"]: r["date"] for r in cited} | {c: day for day, c in recent}
    lines = []
    for case, day in days.items():
        body = paths[case].read_text(encoding="utf-8") if case in paths else ""
        asked = re.search(r"^- question: (.*)$", body, re.M)
        because = re.search(r"^- because: (.*)$", body, re.M)
        if asked:
            lines.append(f"{case} ({day}): {asked.group(1)[:600]}" + (f" Decided: {because.group(1)[:500]}" if because else ""))
    known = moments.load(home).moments
    for m in _near(text, known, set(), 14, lambda m: bool(m.get("call"))):
        days[m["id"]] = str(m["at"])[:10]
        lines.append(f"{m['id']} ({days[m['id']]}): {m['call']['before']} They chose: {m['call']['did']}")
    return "\n".join(lines), days


@usage.as_run("talk")
def outcomes(home: Path, disc: str) -> dict:
    """Predict what the latest draft would change. Run beside the talk; when
    the draft moves meanwhile, the result stays with the draft it was for."""
    rows = moments.jsonl(_path(home, disc))
    latest = _live(rows)
    if latest is None:
        raise page.PageError("There is no draft to predict from.")
    n = latest["n"]
    found = next((r for r in _of(rows, "outcomes") if r["draft"] == n), None)
    if found is None:
        changes = json.dumps([{"kind": c["kind"], "before": c["before"], "after": c["after"]}
                              for c in cards(home, latest["draft"])], ensure_ascii=False, indent=1)
        real, days = _situations(home, latest["draft"], changes)
        got = as_json(answer(
            home, task="user_reader", name=f"outcomes-{disc[5:]}-{n}", doctrine=PREDICT, timeout=OUTCOMES_TIMEOUT,
            prompt=f"THE MODEL AS IT STANDS\n\n{view.for_agents(home)}\n\nTHE CHANGE\n{changes}\n\n"
                   f"REAL SITUATIONS\n{real or '(none)'}\n\n{PREDICT}"))
        examples = []
        for x in got.get("examples") or [] if isinstance(got.get("examples"), list) else []:
            if not isinstance(x, dict) or not all(_text(x, k, 800) for k in ("situation", "now", "then")):
                continue
            source = str(x.get("from"))
            effect = x.get("effect") if x.get("effect") in ("changes", "same", "too far") else "changes"
            examples.append({"source": source if source in days else None, "date": days.get(source),
                             **{k: _text(x, k, 800) for k in ("situation", "now", "then")}, "effect": effect})
        if not examples:
            raise CallFailed("No examples came back. Try again.")
        found = {"op": "outcomes", "draft": n, "examples": examples[:6], "note": _text(got, "note", 600)}
        if secret_scan(json.dumps(found, ensure_ascii=False)):
            raise CallFailed("The examples held something that looks like a secret, so they were not kept.")
        _append(home, disc, found, subject="outcomes")
    return {"draft": n, "examples": found["examples"], "note": found["note"]}


# -------------------------------------------------------------- apply and undo


def apply(home: Path, disc: str, n: int) -> dict:
    """Make draft *n* the model, if it is still the one on the table."""
    page._person_only()  # noqa: SLF001
    path = _path(home, disc)
    file_after: dict[str, str] = {}

    def edit(containers: dict[str, list[dict]]) -> dict:
        rows = moments.jsonl(path)
        latest, applied = _live(rows), _in_force(rows)
        if applied and applied["draft"] == n:
            raise Stale("That draft is already applied.")
        if latest is None or latest["n"] != n:
            raise Stale("The draft has moved on since then. Look at it again before you apply it.")
        draft = latest["draft"]
        known = moments.load(home).moments
        entries, refused = _stored(draft, containers, known)
        if check(draft, home) or refused:
            raise Stale("Something this draft builds on has changed since it was written. "
                        "Say a word in the conversation and it will be brought up to date.")
        today = chrono.now_iso()[:10]
        held = {e["id"]: (c, e) for c in containers for e in containers[c] if e["status"] == "CURRENT"}
        doc = view.portrait(home)
        doc["order"] = places.current(doc, containers)
        before: dict[str, dict] = {"entries": {}, "yields": {}, "portrait": json.loads(json.dumps(view.stored(doc)))}
        made: dict[str, str] = {}

        def retire(entry_id: str, why: str) -> None:
            letter, entry = held[entry_id]
            if entry["status"] == "CURRENT":
                before["entries"][entry_id] = {"container": letter, **json.loads(json.dumps(entry))}
                user_model.lapsed(entry, why)

        for e, new in zip(draft.get("entries") or [], entries, strict=True):
            sources = new["from"]
            since = [str(known[m]["at"])[:10] for m in new["moments"]] + [held[i][1]["held_since"] for i in sources]
            entry = user_model.fresh_entry(
                containers, "F" if new["kind"] == "principle" else "D", ref=f"discussion:{disc}",
                **{k: new[k] for k in ("title", "because", "limits", "about", *SIDES)},
                yields_to=list(dict.fromkeys(y for i in sources for y in held[i][1].get("yields_to") or [])),
                held_since=min(since) if since else today, confirmed_at=today, provisional=False)
            made[e["key"]] = entry["id"]
            # S-264: a line that reads as it did keeps its two phrases; what was taken off it stays off.
            same = next((held[i][1] for i in sources if user_model.reads_the_same(held[i][1]["title"], entry["title"])), None)
            if same:
                entry.update({key: same[key] for key in fit.KEYS if same.get(key)})
        for e in draft.get("entries") or []:
            for old in _ids(e, "from"):
                retire(old, f"consolidated-into:{made[e['key']]}")
        for d in draft.get("drop") or []:
            retire(str(d["id"]), f"{NOT_THEM}: {_text(d, 'why', 500) or 'you talked it through and let it go'}")
        doc["order"] = _order(doc["order"], draft, made, follows=user_model.became(containers))
        for c in "BCDF":  # whatever gave way to a line that was replaced now gives way to what replaced it
            for entry in containers[c]:
                if entry["status"] == "CURRENT" and set(entry.get("yields_to") or []) & before["entries"].keys():
                    before["yields"][entry["id"]] = list(entry["yields_to"])
                    entry["yields_to"] = list(dict.fromkeys(
                        x for i in entry["yields_to"] for x in (
                            [made[e["key"]] for e in draft.get("entries") or [] if i in _ids(e, "from")]
                            or ([i] if i not in before["entries"] else [])) if x != entry["id"]))
        prose, kept = list(doc.get("portrait") or []), list(doc.get("kept") or [])
        for p in draft.get("portrait") or []:
            now = " ".join(p["now"].split()) if isinstance(p.get("now"), str) else None
            if p.get("was") is not None:
                at = prose.index(p["was"])
                prose[at:at + 1] = [now] if now else []
                kept = [k for k in kept if k != p["was"]]
                doc.setdefault("gone", []).append(p["was"])
            elif now:
                prose.append(now)
            if now:
                kept.append(now)
                doc["kept_at"] = {**(doc.get("kept_at") or {}), now: today}
                doc["gone"] = [g for g in doc.get("gone") or [] if g != now]
        doc.update(portrait=prose, kept=kept)
        because = {misses.name_of(u): u["misses"] for u in view.questions(doc) if u.get("misses")}
        for s in draft.get("settled") or []:
            doc["unsure"] = [u for u in doc.get("unsure") or [] if not view.readable(u) or misses.name_of(u) != misses.name_of(s)]
            doc.setdefault("settled", []).append({"at": today, "text": s["text"], "answer": _text(s, "answer", 1000),
                                                  **({"id": s["id"]} if s.get("id") else {}),
                                                  **({"misses": because[misses.name_of(s)]} if misses.name_of(s) in because else {})})
        doc["unsure"] = misses.still_asked(doc.get("unsure") or [], containers)
        row = {"op": "applied", "at": chrono.now_iso(), "draft": n, "made": list(made.values()), "before": before,
               "after": view.stored(doc)}
        file_after["doc"] = view.render(doc)
        file_after["log"] = path.read_text(encoding="utf-8") + json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
        return row

    user_model.revise(home, edit, by="human", message=f"self-learn: user-model discuss {disc} applied",
                      also=lambda _row: {view.portrait_path(home): file_after["doc"], path: file_after["log"]})
    return {"message": "Applied. The agents go by this from now on."}


def _undoable(rows: list[dict], containers: dict[str, list[dict]]) -> bool:
    """Something stands applied, no line it made was changed since, and no
    other line went into one of them."""
    applied = _in_force(rows)
    if applied is None:
        return False
    entries = [e for c in containers.values() for e in c]
    went = {str(e.get("changed_condition")).removeprefix("consolidated-into:") for e in entries
            if e["status"] == "LAPSED" and e["id"] not in applied["before"]["entries"]}
    return set(applied["made"]) <= {e["id"] for e in entries if e["status"] == "CURRENT"} - went


def _unapplied(now: dict, old: dict, new: dict, containers: dict[str, list[dict]],
               restored: dict[str, list[str]]) -> tuple[dict, bool]:
    """The portrait *now* with the step from *old* to *new* taken back, and
    everything settled or rewritten since left as it is."""
    successors = places.successors(containers)
    # Restore in today's names, but compare against the draft as recorded.
    before, after = places.read(old, successors), places.read(new, {})
    order, kept = places.unapply(places.read(now, successors), before, after, restored, containers["F"])
    if view.stored(now) == new:
        return {**{k: v for k, v in old.items() if k != "order_kept"}, "order": order}, kept
    doc = dict(now)
    for key in ("kept", "gone", "settled"):
        was, became = old.get(key) or [], new.get(key) or []
        doc[key] = [x for x in now.get(key) or [] if x in was or x not in became]
        doc[key] += [x for x in was if x not in became and x not in doc[key]]
    doc["order"] = order
    asked = {misses.name_of(u) for u in [*view.questions(new), *view.questions(now)]}
    doc["unsure"] = list(now.get("unsure") or []) + [u for u in view.questions(old) if misses.name_of(u) not in asked]
    prose, was, became = list(now.get("portrait") or []), old.get("portrait") or [], new.get("portrait") or []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, became, was, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        spots = [prose.index(p) for p in became[i1:i2] if p in prose]
        prose = [p for p in prose if p not in became[i1:i2]]
        after = became[i1 - 1] if i1 else None
        if spots or tag == "insert" and (after is None or after in prose):
            at = min(spots) if spots else prose.index(after) + 1 if after else 0
            prose[at:at] = [p for p in was[j1:j2] if p not in prose]
    doc["portrait"] = prose
    doc["kept"] = [k for k in doc["kept"] if k in prose]
    return doc, kept


def undo(home: Path, disc: str) -> dict:
    """Put the model back as it was before the last applied draft of this
    conversation, leaving alone anything that changed since."""
    page._person_only()  # noqa: SLF001
    path = _path(home, disc)
    file_after: dict[str, str] = {}

    def edit(containers: dict[str, list[dict]]) -> str:
        rows = moments.jsonl(path)
        last = next((r for r in reversed(rows) if r["op"] in ("applied", "undone")), None)
        if last is None or last["op"] != "applied":
            raise page.PageError("There is nothing here to undo.")
        if not _undoable(rows, containers):
            raise page.PageError("This has changed again since, so undoing it here would bring back something "
                                 "that was already replaced.")
        restored: dict[str, list[str]] = {i: [] for i in last["made"]}
        for entry_id in last["made"]:
            _c, entry = user_model._find(containers, entry_id)  # noqa: SLF001
            if entry is not None and entry["status"] == "CURRENT":
                user_model.lapsed(entry, "you undid this")
        for entry_id, was in last["before"]["entries"].items():
            letter, entry = user_model._find(containers, entry_id)  # noqa: SLF001
            if letter is None or entry is None or entry["status"] != "LAPSED":
                continue
            if letter == "F" and (into := user_model.went_into(entry)) in restored:
                restored[into].append(entry_id)
            fresh = {k: v for k, v in was.items() if k != "container"} | {"r": int(entry["r"]) + 1}
            containers[letter] = [fresh if e["id"] == entry_id else e for e in containers[letter]]
        for entry_id, was in last["before"]["yields"].items():
            _c, entry = user_model._find(containers, entry_id)  # noqa: SLF001
            if entry is not None and entry["status"] == "CURRENT" and set(entry.get("yields_to") or []) <= {*was, *last["made"]}:
                entry["yields_to"] = was
        doc, kept = _unapplied(view.portrait(home), last["before"]["portrait"], last["after"], containers, restored)
        draft = _applied_draft(rows, last)
        kept_order = kept and bool(draft and draft.get("order"))
        file_after["doc"] = view.render(doc)
        file_after["log"] = path.read_text(encoding="utf-8") + json.dumps(
            {"op": "undone", "at": chrono.now_iso(), "draft": last["draft"],
             **({"kept_later_order": True} if kept_order else {})}) + "\n"
        return KEPT_ORDER if kept_order else "Undone. It is as it was before."

    message = user_model.revise(home, edit, by="human", message=f"self-learn: user-model discuss {disc} undone",
                                also=lambda _: {view.portrait_path(home): file_after["doc"], path: file_after["log"]})
    return {"message": message}


# -------------------------------------------------------------------- reading


def _about(home: Path, rows: list[dict]) -> dict:
    """What a conversation is about, for the page: a prediction is told to
    them there."""
    about = rows[0]["about"]
    if about["kind"] == "finding":
        return {**about, "text": _pin(rows)["finding"]["headline"]}
    if about["kind"] != "guess":
        return about
    guess = next((r for r in foresight.rows(home) if r.get("moment") == about["ref"]), None)
    return {**about, "text": voice.guess_part(guess, "situation")} if guess else about


def _version(rows: list[dict]) -> dict:
    return {"version": _pin(rows)["version"]} if rows[0]["about"].get("kind") == "finding" else {}


def data(home: Path, disc: str) -> dict[str, Any]:
    """One conversation as the page shows it."""
    rows = moments.jsonl(_path(home, disc))
    live = _live(rows)
    told = next((r for r in reversed(_of(rows, "outcomes")) if live and r["draft"] == live["n"]), None)
    undoable = _undoable(rows, user_model.show(home)["containers"])
    applied = _in_force(rows) if undoable else None
    in_use = _applied_draft(rows, applied) if applied else None
    return {
        "id": disc, "about": _about(home, rows), "started": rows[0]["at"], **_version(rows),
        "said": [{"at": r["at"], "who": r["who"], "text": r["text"], "problem": r.get("problem")} if r["op"] == "said"
                 else {"at": r["at"], "who": r["op"],
                       "text": "Applied" if r["op"] == "applied" else KEPT_ORDER if r.get("kept_later_order") else "Undone"}
                 for r in rows if r["op"] in ("said", "applied", "undone")],
        "draft": {"n": live["n"], "summary": _text(live["draft"], "summary", 500) or None, "cards": cards(home, live["draft"]),
                  "fits": not (check(live["draft"], home) or _as_stored(home, live["draft"])[1])} if live else None,
        "outcomes": {"examples": told["examples"], "note": told["note"]} if told else None,
        "can_undo": undoable,
        "applied": cards(home, in_use) if in_use else [],
    }


def recent(home: Path, n: int = 12) -> list[dict]:
    """Every open draft and the latest *n* other conversations, newest first."""
    out = []
    for path in folder(home).glob("disc-*.jsonl"):
        rows = moments.jsonl(path)
        if len(rows) < 2 or rows[0].get("op") != "start":
            continue
        out.append({"id": path.stem, "about": _about(home, rows), "at": rows[-1]["at"], **_version(rows),
                    "state": "draft" if _live(rows) else "applied" if _in_force(rows) else "talk"})
    ordered = sorted(out, key=lambda r: r["at"], reverse=True)
    other = [r["id"] for r in ordered if r["state"] != "draft"]
    recent_other = set(other[:n])
    return [r for r in ordered if r["state"] == "draft" or r["id"] in recent_other]


def settlement(rows: list[dict], source: dict | None = None, ways: dict[str, list[str]] | None = None) -> dict | None:
    """Latest standing Apply relevant to this finding, or the latest standing
    Apply of any kind when no finding was supplied. *ways* has, for each
    conclusion the finding rests on, those it was folded into since: changing
    one of these changes what the finding is about."""
    standing: list[int] = []
    for at, row in enumerate(rows):
        if row.get("op") == "applied":
            standing.append(at)
        elif row.get("op") == "undone" and standing:
            standing.pop()

    ancestors: dict[str, set[str]] = {}
    latest = None
    for at in standing:
        applied = rows[at]
        draft = _applied_draft(rows, applied)
        if not draft or _damaged(draft):
            continue
        touched = _replaced(draft)
        touched |= {old for i in touched for old in ancestors.get(i, ())}
        touched |= {i for i, way in (ways or {}).items() if touched.intersection(way)}
        # Keep each replacement's own sources. A new line in the same draft
        # does not descend from any of the lines that draft replaced.
        entries, made = _parts(draft, "entries"), _ids(applied, "made")
        if len(entries) == len(made):
            for entry, new in zip(entries, made):
                parents = set(_ids(entry, "from"))
                ancestors[new] = parents | {old for i in parents for old in ancestors.get(i, ())}
        answered = [s.get("key") or misses.name_of(s) for s in _parts(draft, "settled")]
        if source is not None and not (touched.intersection(source.get("rests_on", {}))
                                       or (source.get("question") or {}).get("key") in answered):
            continue
        latest = {"at": applied.get("at"), "draft": applied.get("draft"), "touched": sorted(touched),
                  "answered": answered, "summary": _text(draft, "summary", 500) or None}
    return latest


def finding_threads(home: Path) -> dict[str, Thread]:
    """Every finding's conversation, including ones no longer in recent()."""
    found = {}
    sources, containers = None, {}
    for path in folder(home).glob("disc-*.jsonl"):
        rows = moments.jsonl(path)
        about = rows[0].get("about") if rows else None
        if not isinstance(about, dict) or about.get("kind") != "finding":
            continue
        ref, version = about.get("ref"), _pin(rows).get("version")
        if not isinstance(ref, str) or not isinstance(version, int):
            continue
        last = next((r.get("at") for r in reversed(rows) if r.get("op") == "said" and r.get("who") == "you"), None)
        if sources is None:
            sources = _finding_rows(home)
            containers = user_model.show(home)["containers"]
        source = sources.get((ref, version), {})
        settled = settlement(rows, source, {i: user_model.way(containers, i) for i in source.get("rests_on", {})})
        found[ref] = Thread(path.stem, ref, version, last, _live(rows) is not None, settled)
    return found


def _files(home: Path) -> list[list[dict]]:
    return [rows for p in folder(home).glob("disc-*.jsonl") if (rows := moments.jsonl(p))]


def _hold_until(live: dict) -> datetime | None:
    written = chrono.to_dt(live.get("at"))
    return written + DRAFT_HOLD if written is not None else None


def _open_drafts(home: Path) -> list[dict]:
    """Each with what its conversation is about."""
    return [{**live, "about": rows[0].get("about")} for rows in _files(home) if (live := _live(rows))]


def _parts(draft: Any, name: str) -> list[dict]:
    """What can be read of one part of a stored draft."""
    found = draft.get(name) if isinstance(draft, dict) else None
    return [x for x in found if isinstance(x, dict)] if isinstance(found, list) else []


def _damaged(draft: Any) -> bool:
    """Whether some of a stored draft cannot be read, so that it may be about
    more lines than it names in their places."""
    if not isinstance(draft, dict):
        return True
    for name in ("entries", "drop", "portrait", "settled"):
        if draft.get(name) and not (isinstance(draft[name], list) and all(isinstance(x, dict) for x in draft[name])):
            return True
    named = [e.get("from") for e in _parts(draft, "entries") if e.get("from")] + [[d.get("id")] for d in _parts(draft, "drop")]
    return not all(isinstance(ids, list) and all(isinstance(i, str) and user_model.UM_ID_RE.match(i) for i in ids) for ids in named)


def _holding(home: Path) -> Iterator[dict]:
    now = datetime.fromisoformat(chrono.now_iso())
    for live in _open_drafts(home):
        if (until := _hold_until(live)) is not None and now <= until:
            yield live


def held_entries(home: Path) -> dict[str, str]:
    """The oldest open draft's timestamp for each entry it would change."""
    held: dict[str, str] = {}
    for live in _open_drafts(home):
        for entry in _held_by(live):
            at = str(live.get("at"))
            held[entry] = min(held.get(entry, at), at)
    return held


def in_hand(home: Path) -> tuple[set[str], list[str], set[str]]:
    """What no job may change: the entries of every open draft, and the
    paragraphs and questions of those still in their hold period. A draft that
    lost its entry could not be applied any more, however long they took."""
    drafts = [live["draft"] for live in _holding(home)]
    return (on_the_table(home),
            [p["was"] for d in drafts for p in _parts(d, "portrait") if p.get("was")],
            {misses.name_of(s) for d in drafts for s in _parts(d, "settled")})


def on_the_table(home: Path) -> set[str]:
    """The entries any open draft would change, however old it is: they can
    still apply it."""
    return {i for live in _open_drafts(home) for i in _held_by(live)}


def unreadable(home: Path) -> set[str]:
    """Those of them that a damaged draft holds."""
    return {i for live in _open_drafts(home) if _damaged(live["draft"]) for i in _held_by(live)}


def _held_by(live: dict) -> set[str]:
    """The lines an open draft would change; of a damaged one, every line it or
    its conversation names at all."""
    if _damaged(live["draft"]):
        return set(re.findall(r"\bum-[0-9a-f]{4}\b", json.dumps([live["draft"], live["about"]])))
    return _replaced(live["draft"])


def teaches(about: dict) -> bool:
    """Only Apply can teach from a conversation about self-learn's own reading."""
    return about.get("kind") != "finding"


def _talks(home: Path) -> list[tuple[list[dict], datetime | None]]:
    """Readable conversations with the end of any expired hold, latest first."""
    now = datetime.fromisoformat(chrono.now_iso())
    readable: list[tuple[list[dict], datetime | None]] = []
    for rows in _files(home):
        if not teaches(rows[0].get("about") or {}):
            continue
        live = _live(rows)
        until = _hold_until(live) if live else None
        if (until is None or now > until) and any(r.get("who") == "you" for r in rows):
            readable.append((rows, until))
    return sorted(readable, key=lambda talk: talk[0][-1]["at"], reverse=True)


def talked_since(home: Path, at: str) -> bool:
    heard = chrono.to_dt(at)
    return any((until is not None and (heard is None or until >= heard))
               or any(r["at"] >= at for r in rows if r.get("who") == "you")
               for rows, until in _talks(home))


def for_distiller(home: Path) -> str:
    """What they said in these conversations, newest last, for the nightly
    rethinking, which runs after every new one. A draft defers its conversation
    during the hold period. The oldest conversations make way when there are too many."""
    parts: list[str] = []
    for rows, _until in _talks(home):
        state = "they applied a change" if _in_force(rows) else "nothing is applied; thinking aloud"
        about = rows[0]["about"]
        title = about["text"]
        words = [r["text"] for r in _of(rows, "said") if r["who"] == "you"]
        if about["kind"] == "finding":
            pin = _pin(rows)
            source = _finding_rows(home).get((about["ref"], pin["version"]), {})
            title = " / ".join(e["title"] for e in source.get("rests_on", {}).values())
            for r in rows:
                if r.get("finding"):
                    words = [w.replace(r["finding"]["headline"], "[quoted finding]") for w in words]
        part = f"About {json.dumps(title, ensure_ascii=False)} ({state}):\n" + "\n".join(
            f"  {json.dumps(w[:2000], ensure_ascii=False)}" for w in words)
        if parts and sum(map(len, parts)) + len(part) > DISTILLER_CHARS:
            break
        parts.insert(0, part[:DISTILLER_CHARS])
    return "\n".join(parts)
