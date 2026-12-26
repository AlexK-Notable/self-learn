"""Talking the model through with the person it is about (S-254, 02 §3a.15).

A conversation about one thing on their page, or all of it. Each reply may
also move a **draft**: the changes as they would stand if the talk ended
here. The draft changes nothing. Beside it, a separate call predicts what
the agents would do differently (:func:`outcomes`), so the person judges a
change by its effect and the talk never waits for it. Only :func:`apply`
touches the model: exactly the draft they were looking at, in one commit,
with :func:`undo`. What they apply is theirs; no job may change it back.

One file per conversation, ``<ledger>/user-discussions/disc-<8 hex>.jsonl``,
append only: ``start``, ``said``, ``draft``, ``outcomes``, ``applied``,
``undone``."""

from __future__ import annotations

import difflib
import json
import re
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .. import ask as ask_mod
from .. import user_model
from ..primitives import chrono
from ..scan import scan as secret_scan
from . import fit, foresight, misses, moments, page, places, view, voice
from .call import CallFailed, answer, as_json
from .distil import NOT_THEM, TITLE_MAX, _ids, _text

ID_RE = re.compile(r"^disc-[0-9a-f]{8}$")
KINDS = ("entry", "portrait", "unsure", "guess", "all")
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
moments, those that show that part, and leave out the ones that show neither.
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
        parts = [{"text": p} for p in doc.get("portrait") or []] if kind == "portrait" else doc.get("unsure") or []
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


def start(home: Path, kind: str, ref: str | None = None) -> dict:
    """Open a conversation, or pick up the unfinished one about the same thing."""
    page._person_only()  # noqa: SLF001
    about = _subject(home, kind, ref)
    for path in sorted(folder(home).glob("disc-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True):
        rows = moments.jsonl(path)
        if rows and rows[0].get("about") == about and _open(rows):
            return {"discussion": path.stem, "resumed": len(rows) > 1}
    disc = "disc-" + uuid.uuid4().hex[:8]
    _append(home, disc, {"op": "start", "about": about}, subject="opened")
    return {"discussion": disc, "resumed": False}


# ------------------------------------------------------------------- the draft


def check(draft: Any, home: Path) -> list[str]:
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
    questions = {u.get("text"): misses.name_of(u) for u in doc.get("unsure") or []}
    for s in draft.get("settled") or []:
        if (not isinstance(s.get("text"), str) or s["text"] not in questions or not _text(s, "answer", 1000)
                or s.get("id") not in (None, questions[s["text"]])):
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


def splits(home: Path) -> dict[str, list[list[str]]]:
    """For each entry that a draft they applied put something in place of, what
    that was. The entry itself names only the first of several."""
    found: dict[str, list[list[str]]] = {}
    for rows in _files(home):
        for applied in _of(rows, "applied"):
            draft = _applied_draft(rows, applied)
            entries, new = _parts(draft, "entries"), _ids(applied, "made")
            into: dict[str, list[str]] = {}
            for e, made in zip(entries, new) if len(entries) == len(new) else ():  # a damaged one does not say which is which
                for source in _ids(e, "from"):
                    into.setdefault(source, []).append(made)
            for source, made in into.items():
                found.setdefault(source, []).append(made)
    return found


def _replaced(draft: dict) -> set[str]:
    return ({i for e in draft.get("entries") or [] for i in _ids(e, "from")}
            | {str(d.get("id")) for d in draft.get("drop") or []})


def _settled(home: Path, draft: dict) -> dict:
    """*draft* without an order that would move nothing, and with the ids of
    the questions it answers, which the model names by their text."""
    entries = draft.get("entries") or []
    containers = user_model.show(home)["containers"]
    rows = places.current(view.portrait(home), containers)
    default = _order(rows, draft, {e["key"]: e["key"] for e in entries})
    standing = {e["id"] for e in containers["F"] if e["status"] == "CURRENT"} - _replaced(draft)
    standing.update(e["key"] for e in entries if e.get("kind") == "principle")
    if _ids(draft, "order") == [i for i in places.ids(default) if i in standing]:
        draft = {**draft, "order": None}
    if draft.get("settled"):
        ids = {u.get("text"): u.get("id") for u in view.portrait(home).get("unsure") or []}
        draft = {**draft, "settled": [{**s, "id": ids.get(s["text"])} for s in draft["settled"]]}
    return draft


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
        return {"title": _text(e, "title", TITLE_MAX), "because": _text(e, "because", 2000),
                "limits": _text(e, "limits", 1000) or None, "principle": e.get("kind") == "principle",
                "moments": len(_ids(e, "moments"))}

    out: list[dict] = []
    entries = draft.get("entries") or []
    done: set[str] = set()
    for e in entries:
        if e.get("key") in done:
            continue
        sources = _ids(e, "from")
        family = [x for x in entries if sources and set(_ids(x, "from")) & set(sources)]
        done |= {x.get("key") for x in family or [e]}
        before = list(dict.fromkeys(i for x in family for i in _ids(x, "from")))
        kind = ("new" if not sources else "split" if len(family) > 1 else "merge" if len(before) > 1 else "reword")
        out.append({"kind": kind, "before": [old(i) for i in before], "after": [new(x) for x in family or [e]]})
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


def _behind(home: Path, about: dict, known: dict[str, dict]) -> tuple[str, set[str]]:
    """Everything behind what they are pointing at, and the moments shown."""
    ids: list[str] = []
    lead = ""
    containers = user_model.show(home)["containers"]
    if about["kind"] == "entry":
        _letter, entry = user_model._find(containers, about["ref"])  # noqa: SLF001
        if entry is not None:
            lead = view.entry_text(entry, known, view.standing(containers), show=0)
            ids = (entry.get("moments") or []) + (entry.get("against") or [])
            for row in page._used(home).get(entry["id"], [])[:3]:  # noqa: SLF001
                for path in (home / "cases").glob(f"[0-9]*/{row['case']}.md"):
                    lead += f"\n\nA DECISION THAT LEANED ON IT, {row['date']}\n" + path.read_text(encoding="utf-8")[:2500]
    elif about["kind"] == "unsure":
        unsure = next((u for u in view.portrait(home).get("unsure") or [] if misses.name_of(u) == misses.name_of(about)), {})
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
    return text.strip(), {m["id"] for m in shown}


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


def say(home: Path, disc: str, text: str, *, send: Callable[[dict], None] | None = None) -> dict:
    """One turn: their words, the reply, and the draft if it moved. Their
    words are kept even when no reply comes, so nothing has to be retyped."""
    page._person_only()  # noqa: SLF001
    text = page._words(text)  # noqa: SLF001
    rows = moments.jsonl(_path(home, disc))
    if not (rows[-1]["op"] == "said" and rows[-1]["who"] == "you" and rows[-1]["text"] == text):
        _append(home, disc, {"op": "said", "who": "you", "text": text}, subject="said")
        rows = moments.jsonl(_path(home, disc))
    about = rows[0]["about"]
    known = moments.load(home).moments
    behind, shown = _behind(home, about, known)
    said = " ".join(r["text"] for r in rows if r["op"] == "said" and r["who"] == "you")
    near = _near(f"{about['text']} {said}", known, shown, 30)
    latest = _live(rows)
    parts = [FORM, "THE MODEL, AS THE AGENTS READ IT\n" + view.for_agents(home),
             f"WHAT THEY OPENED THIS CONVERSATION ABOUT\n{about['text']}" + (f"\n\n{behind}" if behind else "")]
    if near:
        parts.append("OTHER MOMENTS THAT MAY BEAR ON IT\n" + "\n".join(map(_moment_line, near)))
    parts += ["THE DRAFT AS IT STANDS\n" + (json.dumps(latest["draft"], ensure_ascii=False, indent=1) if latest
                                            else "(empty)")]
    told = next((r for r in reversed(_of(rows, "outcomes")) if latest and r["draft"] == latest["n"]), None)
    if told:
        parts.append("WHAT THAT DRAFT IS PREDICTED TO CHANGE (they see this beside the talk)\n" + "\n".join(
            f"- ({x['effect']}) {x['situation']} Today: {x['now']} With the draft: {x['then']}" for x in told["examples"])
            + f"\n{told['note']}")
    parts += [              "THE CONVERSATION SO FAR\n" + _conversation(rows), "Reply to their last message.\n\n" + FORM]
    prompt = "\n\n".join(parts)
    name = f"discuss-{disc[5:]}-{int(time.time()):x}"
    raw = answer(home, task="user_distiller", name=name, doctrine=DOCTRINE, prompt=prompt, timeout=TIMEOUT,
                 on_event=_Reply(send))
    reply, marked, tail = raw.partition(MARK)
    reply = ask_mod.redact(reply.strip()) or "I've moved the draft."
    moved, draft, problem = bool(marked), None, None
    if marked and tail.strip().strip("`").strip() != "null":
        wrong: list[str] = []
        for attempt in (1, 2):
            try:
                draft = as_json(tail)
                wrong = [] if _empty(draft) else check(draft, home)
            except CallFailed as exc:
                wrong = [str(exc)]
            if not wrong:
                break
            if attempt == 1:
                if send:
                    send({"ev": "drafting"})
                try:
                    tail = answer(home, task="user_distiller", name=f"{name}-fix", doctrine=DOCTRINE, timeout=TIMEOUT,
                                  prompt=f"{prompt}\n\nYOUR REPLY\n{reply}\n\nYOUR DRAFT\n{tail}\n\nThe draft "
                                  "cannot be used yet:\n" + "\n".join(f"- {w}" for w in wrong[:20])
                                  + "\n\nGive only the corrected draft, as one JSON object.")
                except CallFailed:
                    break  # the reply they have read is kept all the same
        if wrong:
            moved, draft, problem = False, None, "That change could not be put into the draft. Say it once more, or differently."
    if moved and draft and not _empty(draft):
        draft = _settled(home, draft)
    out: list[dict] = [{"op": "said", "who": "agent", "text": reply, **({"problem": problem} if problem else {})}]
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
        if check(draft, home):
            raise Stale("Something this draft builds on has changed since it was written. "
                        "Say a word in the conversation and it will be brought up to date.")
        today = chrono.now_iso()[:10]
        held = {e["id"]: (c, e) for c in containers for e in containers[c] if e["status"] == "CURRENT"}
        doc = view.portrait(home)
        doc["order"] = places.current(doc, containers)
        before: dict[str, dict] = {"entries": {}, "yields": {}, "portrait": json.loads(json.dumps(view.stored(doc)))}
        known = moments.load(home).moments
        made: dict[str, str] = {}

        def retire(entry_id: str, why: str) -> None:
            letter, entry = held[entry_id]
            if entry["status"] == "CURRENT":
                before["entries"][entry_id] = {"container": letter, **json.loads(json.dumps(entry))}
                user_model.lapsed(entry, why)

        for e in draft.get("entries") or []:
            sources = _ids(e, "from")
            # What stood behind the old line stands behind the new one, unless the draft says otherwise.
            mine, against = ([m for m in _ids(e, key) or [m for i in sources for m in held[i][1].get(key) or []]
                              if m in known] for key in ("moments", "against"))
            off = user_model.barred(containers, _text(e, "title", TITLE_MAX))
            mine = [m for m in dict.fromkeys(mine) if m not in off]
            since = [str(known[m]["at"])[:10] for m in mine] + [held[i][1]["held_since"] for i in sources]
            entry = user_model.fresh_entry(
                containers, "F" if e["kind"] == "principle" else "D", title=_text(e, "title", TITLE_MAX),
                because=_text(e, "because", 2000), limits=_text(e, "limits", 1000) or None, about=e["about"],
                ref=f"discussion:{disc}", moments=mine, against=list(dict.fromkeys(m for m in against if m not in mine)),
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
        because = {misses.name_of(u): u["misses"] for u in doc.get("unsure") or [] if u.get("misses")}
        for s in draft.get("settled") or []:
            doc["unsure"] = [u for u in doc.get("unsure") or [] if misses.name_of(u) != misses.name_of(s)]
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
    asked = {misses.name_of(u) for u in [*(new.get("unsure") or []), *(now.get("unsure") or [])]}
    doc["unsure"] = list(now.get("unsure") or []) + [u for u in old.get("unsure") or [] if misses.name_of(u) not in asked]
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
    if about["kind"] != "guess":
        return about
    guess = next((r for r in foresight.rows(home) if r.get("moment") == about["ref"]), None)
    return {**about, "text": voice.guess_part(guess, "situation")} if guess else about


def data(home: Path, disc: str) -> dict[str, Any]:
    """One conversation as the page shows it."""
    rows = moments.jsonl(_path(home, disc))
    live = _live(rows)
    told = next((r for r in reversed(_of(rows, "outcomes")) if live and r["draft"] == live["n"]), None)
    undoable = _undoable(rows, user_model.show(home)["containers"])
    applied = _in_force(rows) if undoable else None
    in_use = _applied_draft(rows, applied) if applied else None
    return {
        "id": disc, "about": _about(home, rows), "started": rows[0]["at"],
        "said": [{"at": r["at"], "who": r["who"], "text": r["text"], "problem": r.get("problem")} if r["op"] == "said"
                 else {"at": r["at"], "who": r["op"],
                       "text": "Applied" if r["op"] == "applied" else KEPT_ORDER if r.get("kept_later_order") else "Undone"}
                 for r in rows if r["op"] in ("said", "applied", "undone")],
        "draft": {"n": live["n"], "summary": _text(live["draft"], "summary", 500) or None, "cards": cards(home, live["draft"]),
                  "fits": not check(live["draft"], home)} if live else None,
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
        out.append({"id": path.stem, "about": _about(home, rows), "at": rows[-1]["at"],
                    "state": "draft" if _live(rows) else "applied" if _in_force(rows) else "talk"})
    ordered = sorted(out, key=lambda r: r["at"], reverse=True)
    other = [r["id"] for r in ordered if r["state"] != "draft"]
    recent_other = set(other[:n])
    return [r for r in ordered if r["state"] == "draft" or r["id"] in recent_other]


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


def _talks(home: Path) -> list[tuple[list[dict], datetime | None]]:
    """Readable conversations with the end of any expired hold, latest first."""
    now = datetime.fromisoformat(chrono.now_iso())
    readable: list[tuple[list[dict], datetime | None]] = []
    for rows in _files(home):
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
        part = f"About {json.dumps(rows[0]['about']['text'], ensure_ascii=False)} ({state}):\n" + "\n".join(
            f"  {json.dumps(r['text'][:2000], ensure_ascii=False)}" for r in _of(rows, "said") if r["who"] == "you")
        if parts and sum(map(len, parts)) + len(part) > DISTILLER_CHARS:
            break
        parts.insert(0, part[:DISTILLER_CHARS])
    return "\n".join(parts)
