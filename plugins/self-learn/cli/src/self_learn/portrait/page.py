"""The person's page: what it shows, and what they can do about it.

Everything they do takes effect at once, with no model in between. Their
own words replace what was inferred, and it takes a won case to move them
again (`challenge.py`)."""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import intents, settings, statements, usage, user_model
from ..primitives import chrono
from ..scan import scan as secret_scan
from . import challenge, decided, fit, foresight, links, misses, moments, outcomes, places, view, voice
from .call import answer as model_answer
from .call import cache_dir
from .distil import NOT_THEM, TITLE_MAX

SHOWN = 6
WORDS_MAX = 4000


class PageError(Exception):
    """One sentence the person can read."""


# ------------------------------------------------------------------ the read

_CITED = re.compile(r"^- user_model: \[(.*)\]\s*$", re.M)
_DATED = re.compile(r"^(?:opened_at|created_at): ['\"]?(\d{4}-\d{2}-\d{2})", re.M)
_cases: dict[str, tuple[int, str, frozenset[str], dict]] = {}


def _used(home: Path, facts: dict[str, dict] | None = None) -> dict[str, list[dict]]:
    """Which decisions leaned on which entry, newest first. Case files
    rarely change, so each is read again only when it does. *facts* collects
    what each of those decisions says (`decided.facts`), by case."""
    found: dict[str, list[dict]] = {}
    for path in (home / "cases").glob("[0-9]*/case-*.md"):
        key = str(path)
        try:
            stamp = path.stat().st_mtime_ns
            kept = _cases.get(key)
            if kept is None or kept[0] != stamp:
                text = path.read_text(encoding="utf-8")
                cited = frozenset(i for line in _CITED.findall(text) for i in re.findall(r"um-[0-9a-f]{4}", line))
                day = _DATED.search(text)
                kept = (stamp, day.group(1) if day else path.parent.name, cited,
                        decided.facts(text) if cited else {})
                _cases[key] = kept
        except (OSError, UnicodeError):
            continue
        if facts is not None and kept[2]:
            facts[path.stem] = kept[3]
        for entry_id in kept[2]:
            found.setdefault(entry_id, []).append({"case": path.stem, "date": kept[1]})
    for rows in found.values():
        rows.sort(key=lambda r: (r["date"], r["case"]), reverse=True)
    return found


#: This many conversations in a row against a conclusion, with none for it
#: since, and it looks out of date.
OUT_OF_DATE = 3


def _in_a_row_against(entry: dict, known: dict[str, dict]) -> int:
    """How many of the latest conversations about *entry* went against it and
    never for it. What came before the person last vouched for it is not held
    against it."""
    since = max(str(entry.get("confirmed_at") or ""), str(entry.get("held_since") or "")) if user_model.vouched(entry) else ""
    talks: dict[str, tuple[str, bool]] = {}
    for key in ("moments", "against"):
        for m in (known[i] for i in entry.get(key) or [] if i in known and str(known[i]["at"])[:10] > since):
            last, held = talks.get(moments.session_of(m), ("", False))
            talks[moments.session_of(m)] = (max(last, str(m["at"])), held or key == "moments")
    n = 0
    for _last, held in sorted(talks.values(), reverse=True):
        if held:
            break
        n += 1
    return n


def _moment(m: dict) -> dict:
    row = {k: m.get(k) for k in ("id", "at", "project", "quote", "picked", "situation", "shows", "mood")}
    row["situation"] = voice.situation(m)
    if row["picked"]:  # the question and the other options are for the agents; the situation tells it here
        row["picked"] = "; ".join(p.partition(" (asked: ")[0] for p in row["picked"].split(" | "))
    return row


def data(home: Path | str) -> dict[str, Any]:
    home = Path(home)
    containers = user_model.show(home)["containers"]
    store = moments.load(home)
    known = store.moments
    doc = view.portrait(home)
    facts: dict[str, dict] = {}
    used = _used(home, facts)
    paths = decided.where_lessons_are(home) if facts else {}
    told = {case: decided.tell(home, found, paths) for case, found in facts.items()}
    guesses = sorted(foresight.rows(home), key=lambda r: str(r.get("at")), reverse=True)
    cases = challenge.rows(home)
    from . import discuss  # it builds on this module

    entries = {e["id"]: e for c in containers.values() for e in c}
    holds = discuss.held_entries(home)
    came_of, became = misses.Told(entries, doc, cases), user_model.became(containers)
    decisions = outcomes.decisions(home)
    reversals = {r["decision"]: r for r in outcomes.with_decisions(home, [], decisions)}
    seen = outcomes.by_line(home, decisions)
    answered = [*guesses, *outcomes.answered(home, decisions)]
    changed_by = came_of.changed_by(sorted(answered, key=lambda r: str(r.get("at")), reverse=True))
    gone_by = came_of.gone_by(guesses)

    def leaned(entry_id: str) -> dict:
        """The decisions that leaned on an entry, with what became of each. One
        whose record is damaged is still listed, as not known."""
        read = {r["case"]: r for r in seen.get(entry_id, [])}
        rows = []
        for row in used.get(entry_id, []):
            fate = read.get(row["case"]) or {"result": "not known", "events": [], "answer": None}
            words = told.get(row["case"], {})
            rows.append({**row, **fate, **words, **{k: came_of.say(words[k]) for k in ("about", "decided") if words.get(k)},
                         "came_of": came_of.outcome(reversals[row["case"]]) if row["case"] in reversals else None})
        return outcomes.summary(rows)

    def names(ids: list[str] | None) -> list[dict]:
        return [{"id": i, "title": entries[i]["title"]} for i in ids or []
                if i in entries and entries[i]["status"] == "CURRENT"]

    def side(e: dict, key: str, phrase: str) -> dict:
        rows = sorted((known[m] for m in e.get(key) or [] if m in known), key=lambda m: str(m["at"]), reverse=True)
        return {"phrase": e.get(phrase), "conversations": len({moments.session_of(m) for m in rows}),
                "moments": [{**_moment(m), "conversation": moments.session_of(m)} for m in rows]}

    def belief(e: dict) -> dict:
        rows = sorted((known[m] for m in e.get("moments") or [] if m in known),
                      key=lambda m: str(m["at"]), reverse=True)
        against = [known[m] for m in e.get("against") or [] if m in known]
        held_on = [day.isoformat() for m in reversed(rows) if (day := moments.local_day(m.get("at"))) is not None]
        opposite_on = sorted(day.isoformat() for m in against if (day := moments.local_day(m.get("at"))) is not None)
        since = holds.get(e["id"])
        mine = e.get("source") == "own-words"
        lapsed = e["status"] == "LAPSED"
        into = str(e.get("changed_condition") or "").removeprefix("consolidated-into:")
        now = entries.get(became.get(e["id"], ""))
        why = e.get("changed_condition")
        if lapsed and into in entries:
            why = came_of.say(e.get("joined_because")) or (
                f"Became: {now['title']}" if now else "It was put in other words, and those were dropped later.")
        elif lapsed:
            why = came_of.say(why)
        against_lately = _in_a_row_against(e, known)
        return {
            "id": e["id"], "r": e["r"], "title": e["title"], "because": e.get("because"),
            "limits": e.get("limits"), "yields_to": names(e.get("yields_to")), "about": e.get("about") or "person",
            "strength": moments.strength(e, known),
            "evidence": {"held": len(rows), "opposite": len(against),
                         "conversations": len({moments.session_of(m) for m in rows}),
                         "first": held_on[0] if held_on else None, "last": held_on[-1] if held_on else None,
                         "held_on": held_on, "opposite_on": opposite_on},
            "draft_hold": {"held": since is not None, "since": since},
            "standing": "yours" if mine else "confirmed" if e.get("confirmed_at") else "unreviewed",
            "moments": [_moment(m) for m in rows[:SHOWN]], "more_moments": max(0, len(rows) - SHOWN),
            "against": [_moment(m) for m in against],
            "acted_on": side(e, "moments", "acted_on"), "acted_against": side(e, "against", "acted_against"),
            "against_in_a_row": against_lately,
            "looks_out_of_date": not lapsed and against_lately >= OUT_OF_DATE,
            "changed_by": changed_by.get(e["id"], []),
            "predictions": gone_by.get(e["id"], {"right": [], "missed": []}),
            "used": leaned(e["id"]),
            "held_since": e.get("held_since"), "lapsed_at": e.get("lapsed_at"),
            "dropped_because": why if lapsed else None,
            # Brought together with another, for the reason in ``dropped_because``; and the line that this is part of
            # today, if that still stands.
            "joined": (joined := bool(lapsed and into in entries and e.get("joined_because"))),
            "went_into": {"id": now["id"], "title": now["title"]} if joined and now else None,
        }

    held = {c: [e for e in containers[c] if e["status"] == "CURRENT"] for c in containers}
    rest = [belief(e) for c in "BCD" for e in held[c]]
    groups = [{"about": key, "label": label, "items": items} for key, label in view.SUBJECTS.items()
              if (items := [b for b in rest if b["about"] == key])]
    gone = sorted((e for e in entries.values() if e["status"] == "LAPSED"),
                  key=lambda e: str(e.get("lapsed_at")), reverse=True)
    waiting = challenge.waiting(home, containers, doc, cases=cases)
    current_cases = {r["id"] for r in waiting}
    state = _state(home)
    shown_by = doc.get("portrait_from") or {}

    def guess(r: dict) -> dict:
        m = known.get(str(r.get("moment")))
        said = _moment(m) if m else {}
        went_by = foresight.went_by(r)
        return {**{k: r.get(k) for k in ("moment", "at", "verdict", "guessed_at")}, "topic": came_of.say(r.get("topic")),
                **{k: came_of.say(voice.guess_part(r, k)) for k in voice.PARTS},
                "quote": said.get("quote"), "picked": said.get("picked"),
                "blind": r.get("blind") is True,  # the older ones were worded by a reader that had seen the answer
                "from": [{"id": i, "title": entries[i]["title"]} for i in went_by or [] if i in entries],
                # Older rows do not say; some name it in their reason.
                "from_known": isinstance(r.get("from"), list), "from_inferred": bool(r.get("inferred_from")),
                "outcome": came_of.outcome(r)}

    told_guesses = [guess(r) for r in guesses]
    paragraphs = view.paragraphs(doc)
    return {
        "state": "ok" if store.through or any(held.values()) else "empty",
        "portrait": {"paragraphs": paragraphs, "at": doc.get("at"), "parts": [
            {"lead": re.split(r"(?<=[.!?])\s", p, maxsplit=1)[0], "text": p,
             "moment": _moment(known[m]) if (m := shown_by.get(p)) in known else None} for p in paragraphs],
        } if paragraphs else None,
        "reading": {"through": store.through or None, "turns": store.turns, "moments": len(known),
                    "conversations": store.sessions, "problem": state.get("problem"),
                    "skipped": {"turns": store.skipped.turns, "conversations": store.skipped.sessions,
                                "from": store.skipped.first, "to": store.skipped.last}},
        "principles": [belief(e) for e in view.in_order(containers["F"], places.ids(doc.get("order") or []))],
        "groups": groups,
        "yours": [belief(e) for e in reversed(held["A"] + held["E"])],
        # What was brought together says why here and nowhere else.
        "dropped": [belief(e) for n, e in enumerate(gone) if n < 30 or e.get("joined_because")],
        "dropped_total": len(gone),
        "past": came_of.past(changed_by, gone_by, {i: leaned(i) for i in used}),
        "decisions": {**{k: v for k, v in outcomes.summary(decisions).items() if isinstance(v, int)},
                      "waiting": sum(misses.outcome(r, entries) is None for r in reversals.values())},
        "unsure": [{"id": u.get("id"), "text": came_of.say(u.get("text")), "beliefs": names(u.get("beliefs")),
                    "moments": [_moment(known[m]) for m in u.get("moments") or [] if m in known]}
                   for u in view.questions(doc)],
        "foresight": {
            "total": len(guesses), **{v: sum(r["verdict"] == v for r in guesses) for v in foresight.VERDICTS},
            "by_week": foresight.by_week(guesses),
            "waiting": sum((g["outcome"] or {}).get("kind") == "waiting" for g in told_guesses),
            "recent": told_guesses[:30], "all": told_guesses,
        } if guesses else None,
        "discussions": discuss.recent(home),
        "argued": [{k: r.get(k) for k in ("id", "at", "kind", "since", "new")}
                   | {k: came_of.say(r.get(k)) for k in ("was", "argument", "for_keeping", "why")}
                   | {"now": r["now"]["title"] if isinstance(r["now"], dict) else r["now"],
                      "limits": r["now"].get("limits") if isinstance(r["now"], dict) else None,
                      "moments": [_moment(known[m]) for m in r["moments"] if m in known]}
                   for r in waiting],
        "argued_past": [{k: r.get(k) for k in ("id", "at", "upheld", "answered")} | {k: came_of.say(r.get(k)) for k in ("was", "why")}
                        for r in reversed(cases) if r["id"] not in current_cases],
        "talk": list(reversed(moments.jsonl(_talk_path(home))))[:20],
        **links.for_page(home, containers, places.ids(doc.get("order") or [])),
    }


def _state(home: Path) -> dict:
    try:
        found = json.loads((cache_dir(home) / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


# ------------------------------------------------------------------- the acts


def _person_only() -> None:
    if settings.agent_caller():
        raise PageError("Only the person this is about answers here. An agent relaying their words uses "
                        "`self-learn statement add` with the transcript line they typed them on.")


def _entry(containers: dict[str, list[dict]], entry_id: str) -> tuple[str, dict]:
    letter, entry = user_model._find(containers, entry_id)  # noqa: SLF001
    if letter is None or entry is None:
        raise PageError("That entry is no longer there. Reload the page to see what is.")
    return letter, entry


def _words(text: str) -> str:
    text = text.strip()
    if not user_model.one_line(text):
        raise PageError("There were no words to keep.")
    if len(text) > WORDS_MAX:
        raise PageError(f"That is longer than {WORDS_MAX:,} characters. Say it a little shorter.")
    if secret_scan(text):
        raise PageError("That looks like it holds a password or key, so it was not saved.")
    return text


def _own_entry(containers: dict[str, list[dict]], text: str, statement: str, because: str, *,
               container: str = "A", **fields: Any) -> dict:
    title = user_model.one_line(text)
    full = title
    if len(title) > TITLE_MAX:
        title = title[:TITLE_MAX - 3].rsplit(" ", 1)[0] + "..."
        because = f"{because} In full: {full}"
    return user_model.fresh_entry(containers, container, title=title, because=because, source="own-words",
                                  ref=statement, recorded_by="human", **fields)


def _questions_settled(home: Path, containers: dict[str, list[dict]], confirmed: str | None = None, *,
                       reordered: dict | None = None) -> dict[Path, str]:
    """Save the changed order and any questions still open together."""
    doc = view.portrait(home) if reordered is None else reordered
    stay = misses.still_asked(doc.get("unsure") or [], containers, confirmed)
    if reordered is None and stay == (doc.get("unsure") or []):
        return {}
    return {view.portrait_path(home): view.render({**doc, "unsure": stay})}


def _say(home: Path, text: str, answering: dict | None) -> str:
    """Keep the words as a statement of theirs, whatever becomes of them."""
    return statements.add(
        home, verbatim=text, recorded_by="human",
        source={"message_ref": f"page:you#{uuid.uuid4().hex[:8]}", "surface": "page"},
        answers={"kind": "proposition", "ref": f"{answering['id']}@r{answering['r']}" if answering else None,
                 "text": answering["title"] if answering else None})


def tell(home: Path, text: str) -> dict:
    """Something they want known, as an entry in their own words."""
    _person_only()
    text = _words(text)
    statement = _say(home, text, None)
    entry = user_model.revise(home, lambda c: _own_entry(c, text, statement, "You wrote this on your page."),
                              by="human", message="self-learn: user-model told by the person")
    return {"entry": entry["id"], "standing": "yours", "message": "Kept, in your words. It counts from now on."}


#: What goes into the commit of an answer beside what it does, given the entries as they stand before it.
_Receipt = Callable[[dict[str, list[dict]]], dict[Path, str]]


def _none(_containers: dict[str, list[dict]]) -> dict[Path, str]:
    return {}


def answer(home: Path, entry_id: str, *, verdict: str | None = None, words: str | None = None,
           receipt: _Receipt = _none) -> dict:
    """Their answer to one entry: right, not them, or said their way.
    *receipt* gives what else goes into the commit of a verdict; it sees the
    entries under the lock before the verdict changes any, and may refuse."""
    _person_only()
    if entry_id.startswith("chal-"):
        if verdict != "right" or words is not None:
            raise PageError("A case takes one answer here: `--verdict right`, when the change is right. To have back what it "
                            f"changed, use `self-learn user-model restore {entry_id}`.")
        return _case(home, entry_id, fair=True)
    if (verdict is None) == (words is None):
        raise PageError("Say either that it is right or not you, or put it in your own words.")
    files: dict[Path, str] = {}
    if words is not None:
        text = _words(words)
        _, old = _entry(user_model.show(home)["containers"], entry_id)
        if old["status"] != "CURRENT":
            raise PageError(_OVERTAKEN)
        statement = _say(home, text, old)

        def replace(containers: dict[str, list[dict]]) -> dict:
            current, entry = _entry(containers, entry_id)
            because = f"You wrote this in place of: {entry['title'].rstrip('.')}."
            if entry["status"] != "CURRENT" or entry["r"] != old["r"] or entry["title"] != old["title"]:
                raise PageError(_OVERTAKEN)
            doc = view.portrait(home)
            if current == "F":
                doc["order"] = places.current(doc, containers)
                known = moments.load(home).moments
                # Pass both sides through fresh_entry so exclusions for the new title apply.
                mine = list(dict.fromkeys(m for m in entry.get("moments") or [] if m in known))
                against = list(dict.fromkeys(m for m in entry.get("against") or [] if m in known and m not in mine))
                new = _own_entry(containers, text, statement, because, container="F", about=entry.get("about"),
                                 limits=entry.get("limits"), yields_to=entry.get("yields_to"),
                                 moments=mine, against=against)
                # Their words stand on their own. Release the last support kept
                # only because the old reading needed one, without undoing its verdict.
                if user_model.reads_the_same(entry["title"], new["title"]):
                    for m, side in fit._kept_unfit(entry).items():  # noqa: SLF001
                        if m in new["moments"] and side in ("against", "neither"):
                            new["moments"].remove(m)
                            if side == "against":
                                new["against"].append(m)
                            new.setdefault("judged", []).append(m)
                challenge.swap(containers, doc, entry_id, new["id"])
            else:
                new = _own_entry(containers, text, statement, because)
                for key in ("about", "moments"):
                    if entry.get(key):
                        new[key] = entry[key]
            new["rewrote"] = entry_id
            closed = [u for u in view.questions(doc) if u.get("misses") and entry_id in (u.get("beliefs") or [])]
            if closed:
                path = challenge.path(home)
                files[path] = moments.with_rows(path, [{"op": "reword", "new": new["id"], "closed": closed}])
            user_model.lapsed(entry, f"consolidated-into:{new['id']}")
            if current == "F" or closed:
                files.update(_questions_settled(home, containers, reordered=doc))
            return new

        made = user_model.revise(home, replace, by="human", message=f"self-learn: user-model {entry_id} reworded", also=lambda _e: files)
        return {"entry": made["id"], "standing": "yours", "message": "Self-learn now uses your wording."}

    def mark(containers: dict[str, list[dict]]) -> dict:
        files.update(receipt(containers))
        letter, entry = _entry(containers, entry_id)
        if entry["status"] != "CURRENT":
            raise PageError("That one is already no longer held. Put it back first if it is right after all.")
        doc = None
        if verdict == "right":
            entry["confirmed_at"] = chrono.now_iso()[:10]
            if "provisional" in entry:
                entry["provisional"] = False
        else:
            if letter == "F":
                doc = view.portrait(home)
                doc["order"] = places.current(doc, containers)
            user_model.lapsed(entry, NOT_THEM)
        files.update(_questions_settled(home, containers, entry_id if verdict == "right" else None, reordered=doc))
        return entry

    entry = user_model.revise(home, mark, by="human", message=f"self-learn: user-model {entry_id} {verdict}",
                               also=lambda _e: files)
    if verdict == "right":
        return {"entry": entry["id"], "standing": "yours" if entry.get("source") == "own-words" else "confirmed",
                "message": "Good to know."}
    return {"entry": entry["id"], "standing": "dropped", "message": "Dropped. It won't be used again."}


_OVERTAKEN = "This was settled another way since this page was loaded. Reload to see how it stands."


def _case(home: Path, case_id: str, *, fair: bool) -> dict:
    """Their word on a case that changed something they had settled: it is
    *fair*, and the new version is theirs now, or it goes back as it was."""
    row = next((r for r in challenge.rows(home) if r["id"] == case_id), None)
    if row is None:
        raise PageError(_OVERTAKEN)

    def receipt(containers: dict[str, list[dict]]) -> dict[Path, str]:
        """Their answer, for the commit of what it does. Called under the lock,
        after recovery and before anything changes: it counts only for a case
        that the page would show at this moment, and so only once."""
        # An answer that recovery has just taken back was still there when the case was found.
        if {**row, "answered": None} not in challenge.waiting(home, containers, view.portrait(home)):
            raise PageError(_OVERTAKEN)
        return {challenge.path(home): moments.with_rows(challenge.path(home), [
            {"op": "answered", "id": case_id, "at": chrono.now_iso(), "verdict": "fair" if fair else "put back"}])}

    message = f"self-learn: user-model {case_id} answered"
    said = "Good to know." if fair else "Put back, as you had it."
    if row["kind"] == "entry" and not fair:
        said = restore(home, row["target"], receipt=receipt)["message"].replace("Put back.", said, 1)
    elif row["kind"] != "paragraph" and fair:
        if row["new"]:
            answer(home, row["new"], verdict="right", receipt=receipt)
        else:
            with intents.ledger_write(home) as recovered:
                intents.announce_recovered(recovered)
                user_model.commit_files(home, receipt(user_model.show(home)["containers"]), op="user-model", subject=message)
    else:
        doc: dict[str, Any] = {}
        today = chrono.now_iso()[:10]
        files: dict[Path, str] = {}

        def edit(containers: dict[str, list[dict]]) -> None:
            files.update(receipt(containers))
            doc.update(view.portrait(home))
            if row["kind"] == "not them":  # still not them, in either wording, from today
                for i in (row["new"], row["target"]):
                    _l, entry = _entry(containers, i)
                    user_model.lapsed(entry, NOT_THEM)
                return
            prose, stands = list(doc.get("portrait") or []), row["now"] if fair else row["was"]
            if not fair and stands not in prose:
                at = prose.index(row["now"]) if row["now"] in prose else len(prose)
                prose[at:at + 1] = [stands]
            if stands in prose:
                doc.update(portrait=prose, kept=list(dict.fromkeys([*(doc.get("kept") or []), stands])),
                           kept_at={**(doc.get("kept_at") or {}), stands: today})

        user_model.revise(home, edit, by="human", message=message, also=lambda _none: {
            view.portrait_path(home): view.render(doc)} | files)
    return {"entry": case_id, "standing": "confirmed" if fair else "restored",
            "message": said}


def _restore_place(containers: dict[str, list[dict]], doc: dict, entry: dict) -> None:
    """Follow a principle's replacements to its place, even if the last one
    was dropped. When both stand, put the old words beside the new."""
    order = doc.get("order") or []
    seen = {entry["id"]}
    successor = user_model.went_into(entry)
    while successor and successor not in seen:
        seen.add(successor)
        _, line = user_model._find(containers, successor)  # noqa: SLF001
        if line is None:
            return
        if successor in places.ids(order) and entry["id"] not in places.ids(order):
            # Older files kept only the successor.
            order = doc["order"] = places.place(order, replace={successor: [successor, entry["id"]]})
        # Links followed the chain all the way to its end. A hidden row
        # in the middle is a place to return to, not the link target.
        following = user_model.went_into(line)
        if not following and line["status"] != "CURRENT":
            challenge.redirect(containers, successor, entry["id"])
        successor = following


def restore(home: Path, entry_id: str, *, undo_reword: str | None = None, receipt: _Receipt = _none) -> dict:
    """Ordinary put-back vouches for an entry and may retire a job's
    replacement. Explicit undo retires only the named rewording and leaves
    the original review state alone. *receipt* as for :func:`answer`."""
    _person_only()
    undo = undo_reword is not None
    if entry_id.startswith("chal-"):
        if undo:
            raise PageError(_OVERTAKEN)
        return _case(home, entry_id, fair=False)
    from . import discuss  # it builds on this module

    doc: dict[str, Any] = {}
    files: dict[Path, str] = {}
    beside: list[str] = []

    def back(containers: dict[str, list[dict]]) -> dict:
        files.update(receipt(containers))
        letter, entry = _entry(containers, entry_id)
        doc.update(view.portrait(home))
        if undo and (not undo_reword or user_model.went_into(entry) != undo_reword):
            raise PageError(_OVERTAKEN)
        if entry["status"] == "LAPSED":
            into = user_model.went_into(entry)
            _, newer = user_model._find(containers, into)  # noqa: SLF001
            _, now = user_model._find(containers, user_model.became(containers).get(entry_id, ""))  # noqa: SLF001
            if (newer is not None and newer["status"] == "CURRENT" and newer.get("rewrote") == entry_id
                    and (newer.get("source") == "own-words") == undo and not newer.get("confirmed_at")
                    and (not undo or newer.get("recorded_by") == "human")
                    and not any(user_model.went_into(e) == into for held in containers.values() for e in held if e["id"] != entry_id)
                    and into not in discuss.on_the_table(home)):
                user_model.lapsed(newer, user_model.UNDID_REWORD if undo else "you put back what it had replaced")
                challenge.redirect(containers, into, entry_id)
            elif undo:
                raise PageError(_OVERTAKEN)
            elif now is not None:
                if user_model.reads_the_same(now["title"], entry["title"]):
                    raise PageError("That line still stands, in the same words, and says more than this one did. Put that one in other "
                                    "words first, and then put this one back.")
                beside.append(now["title"].rstrip(" ."))
            if letter == "F":
                _restore_place(containers, doc, entry)
            entry.update(r=int(entry["r"]) + 1, status="CURRENT")
            if not undo:
                entry.pop("joined_because", None)
                entry["confirmed_at"] = chrono.now_iso()[:10]
                if "provisional" in entry:
                    entry["provisional"] = False
            entry.pop("lapsed_at", None)
            entry.pop("changed_condition", None)
            if undo:
                misses.reopen(home, doc, into, containers)
            elif doc.get("unsure"):
                doc["unsure"] = misses.still_asked(doc["unsure"], containers)
        return entry

    action = f"undid reword {undo_reword}" if undo else "put back"
    entry = user_model.revise(home, back, by="human", message=f"self-learn: user-model {entry_id} {action}",
                              also=lambda _e: ({view.portrait_path(home): view.render(doc)}
                                               if doc else {}) | files)
    standing = ("yours" if entry.get("source") == "own-words"
                else "confirmed" if entry.get("confirmed_at") else "unreviewed")
    if undo:
        return {"entry": entry_id, "standing": standing, "message": "Self-learn restored the previous wording."}
    return {"entry": entry["id"], "standing": standing, "message": "Put back." + "".join(
        f" What it had become, “{title}”, still stands as well." for title in beside)}


def _pair(state: links.State, entry_id: str, *under: str, slept: str | None = None) -> None:
    """Refuse a conclusion or a perspective that does not stand. *slept* may be
    one that is gone, when a placement of theirs still names it."""
    if entry_id not in state.conclusions:
        raise PageError("That is a perspective itself, so it cannot go under one." if entry_id in state.principles else
                        "That conclusion no longer stands. Reload the page to see what does.")
    named = {row["under"] for row, about in state.asleep if entry_id in about}
    if any(p not in state.principles for p in under) or slept not in (None, *state.principles, *named):
        raise PageError("That perspective no longer stands. Reload the page to see what does.")


def place(home: Path, entry_id: str, under: str, *, how: str = "supports", instead_of: str | None = None,
          words: str | None = None) -> dict:
    """Put a conclusion under a perspective, as a case of it or as a limit, or
    turn one into the other. *instead_of* takes it off another in the same act.
    No job changes what they decide here."""
    _person_only()
    if how not in links.HOWS:
        raise PageError("Say whether it supports the perspective or limits it.")
    if instead_of == under:
        raise PageError("Those are the same perspective. Name another to move this to.")
    why = user_model.one_line(_words(words)) if words is not None else None

    def rows(state: links.State) -> list[dict]:
        _pair(state, entry_id, under, slept=instead_of)
        off = [links.decision(state, entry_id, instead_of, "none")] if instead_of else []
        return [*off, links.decision(state, entry_id, under, how, why)]

    made = links.write(home, rows, subject=f"self-learn: user-model {entry_id} {'moved' if instead_of else 'placed'}")
    name = f"“{made[-1]['under_reads'].rstrip(' .')}”"
    said = f"This is now under {name}" + (", as a limit" if how == "limits" else "")
    if instead_of:
        said += f", and no longer under “{made[0]['under_reads'].rstrip(' .')}”"
    return {"entry": entry_id, "under": under, "message": f"{said}. Self-learn leaves that as you put it."}


def take_off(home: Path, entry_id: str, under: str) -> dict:
    """Say that a conclusion does not belong under a perspective. That holds for
    the two of them only."""
    _person_only()

    def rows(state: links.State) -> list[dict]:
        _pair(state, entry_id, slept=under)
        return [links.decision(state, entry_id, under, "none")]

    made = links.write(home, rows, subject=f"self-learn: user-model {entry_id} taken off")
    state = links.now(home, user_model.show(home)["containers"])
    said = f"Taken off “{made[0]['under_reads'].rstrip(' .')}”. Self-learn will not put this back there."
    left = [f"“{state.principles[t.under]['title'].rstrip(' .')}”" for t in state.of(entry_id) if t.firm]
    if left:
        said += f" This is still under {' and '.join(left)}."
    elif links.nights_failed(home, state).get(entry_id, 0) >= (tries := links.tries(home)):
        said += (f" This is under no other perspective now. Self-learn tried on {moments.nights(tries)} to find one and could not, "
                 "so you would have to choose one yourself.")
    else:
        said += " This is under no other perspective now, so self-learn will look for one."
    return {"entry": entry_id, "under": under, "message": said}


# ------------------------------------------------------------------ the talk

TALK_TIMEOUT = 180.0
TALK = """\
You speak for self-learn's model of a person, to that person. They are on the page that shows what is
believed about them, and they ask about it: why something is believed, where it came from, what an
agent would do with it, whether two things fit together.

Answer as someone who has paid attention to them and is being asked about it, to their face. Lead with
the answer. Quote their words exactly when they are the reason, and say when and where they said them.
Say plainly when there is little behind a belief, when it is a guess, or when you do not know. If they
are right and the model is wrong, say so without ceremony, and tell them that "Not quite" or "That's not
me" beside the entry changes it at once. You cannot change anything yourself and never say you did.
Speak to them as "you". No ids, no headings, no lists unless they ask for one. Usually a paragraph or two."""


def _talk_path(home: Path) -> Path:
    return home / "user-talk.jsonl"


@usage.as_run("talk")
def ask(home: Path, question: str, about: str | None = None) -> str:
    """Answer a question of theirs from the model and its evidence."""
    question = _words(question)
    known = moments.load(home).moments
    parts = ["THE MODEL, AS THE AGENTS READ IT\n" + view.for_agents(home)]
    if about:
        containers = user_model.show(home)["containers"]
        _letter, entry = _entry(containers, about)
        parts.append("THEY ASK ABOUT THIS ENTRY, with everything behind it\n" + view.entry_text(entry, known, view.standing(containers), show=40))
        for row in _used(home).get(about, [])[:4]:
            for path in (home / "cases").glob(f"[0-9]*/{row['case']}.md"):
                parts.append(f"A DECISION THAT LEANED ON IT, {row['date']}\n" + path.read_text(encoding="utf-8")[:3000])
    else:
        wanted = {w for w in re.findall(r"\w{4,}", question.lower())}
        scored = [(len(wanted & set(re.findall(r"\w{4,}", json.dumps(m, ensure_ascii=False).lower()))), m)
                  for m in known.values()]
        near = [m for score, m in sorted(scored, key=lambda s: s[0], reverse=True)[:30] if score]
        if near:
            parts.append("MOMENTS THAT SHARE WORDS WITH THE QUESTION\n" + "\n".join(
                json.dumps(_moment(m), ensure_ascii=False) for m in near))
    earlier = moments.jsonl(_talk_path(home))[-4:]
    if earlier:
        parts.append("WHAT WAS SAID BEFORE\n" + "\n".join(f"They: {t['question']}\nYou: {t['answer']}" for t in earlier))
    text = model_answer(home, task="user_distiller", name=f"talk-{int(time.time()):x}", doctrine=TALK,
                        prompt="\n\n".join(parts) + f"\n\nTHEY ASK\n{question}", timeout=TALK_TIMEOUT)
    if not settings.agent_caller() and not secret_scan(text):  # kept only when they asked
        moments.append(home, _talk_path(home), [
            {"at": chrono.now_iso(), "question": question, "answer": text, "about": about}],
            subject="self-learn: user-model talk")
    return text
