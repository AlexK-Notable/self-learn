"""What became of decisions made from conclusions about you (S-264).

Read once per page or prompt. A receipt says an action happened. Only a
verdict or an actual reversal says how the decision fared. Keep the other
events alongside, including answers whose meaning only a reader can tell.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import defaultdict
from datetime import timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from .. import attention, attention_packet, attribution, cases, execution_evidence, gitops, record_page, user_model, workspace
from ..primitives import chrono
from . import decided, foresight, moments, voice

_CASES: dict[str, tuple[int, dict]] = {}
_RUNS: dict[str, tuple[int, dict]] = {}
_LESSONS: dict[str, tuple[int, dict]] = {}
_CITATION = re.compile(r"(um-[0-9a-f]{4})(?:@r[0-9]+)?")
_APPLIED = re.compile(r"^- (\S+) sheet=.+ item=\d+ (lrn-[0-9a-f]{8}) (\S+) → (?:applied|already-applied) ", re.M)
_OBSERVATION = re.compile(r"^- (obs-[0-9a-f]{8}) (\S+) (\S+) ([a-z-]+): (.*)$", re.M)
_WHO = {"human": "You", "agent": "An agent", "steward": "The self-learn steward",
        "overseer": "The self-learn overseer"}
_ACTION = {
    "reopen": "put the lesson back up for review", "undefer": "brought the lesson back for review",
    "route": "put the lesson to use", "reroute": "moved the lesson to a different place",
    "reject": "turned down the lesson", "defer": "put the lesson aside for later",
    "retire": "retired the lesson because another source covers the guidance",
}
# A deferred lesson eventually getting a decision is ordinary progress.
# Retirement says another source covers the lesson, not that the route was wrong.
_UNDO = {"route": {"reject", "defer", "reroute"}, "reject": {"reopen", "route"},
         "retire": {"reopen", "route"}, "defer": {"undefer"}}


def _at(value: object) -> str:
    stamp = chrono.to_dt(value)
    return chrono.now_iso(stamp.astimezone(timezone.utc)) if stamp else ""


def _rows(value: Any) -> list[dict]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _case(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if ("um-" not in text and "supersedes: case-" not in text and "superseded_by: case-" not in text
            and not _APPLIED.search(text)):
        return {"refs": [], "applied": []}
    try:
        header, body = cases._split_frontmatter(text)
        sections = cases._parse_sections(body)
        frozen, _ = cases._split_frozen(body)
    except cases.CaseError:
        return {}
    if header.get("case") != path.stem or cases._hash_frozen(frozen) != header.get("decided_sha256"):
        return {}
    deps = attention_packet._line_value(sections["Dependencies"], "user_model") or ""
    refs = [v for v in cases._parse_bracket_list(deps) if _CITATION.fullmatch(v)]
    actor = str(header.get("actor"))
    if actor not in _WHO or not _at(header.get("opened_at")):
        return {}
    return {
        "case": path.stem, "actor": actor, "at": _at(header["opened_at"]),
        "supersedes": header.get("supersedes"), "successor": header.get("superseded_by"),
        "applied": _APPLIED.findall(sections["Application"]),
        "presented": _rows(header.get("presented")), "observations": _OBSERVATION.findall(sections["Later observations"]),
        "refs": refs, "facts": decided.facts(text) if refs else {},
        "question": sections["Identity and scope"].partition("- question: ")[2].rpartition("\n- trigger:")[0].strip(),
        "because": cases.case_because(sections["Decision"]),
    }


def _run(path: Path) -> dict:
    """Keep only the verdicts that an observation can identify, and the
    case behind each hook's inbox item. Never retain whole run manifests."""
    from ..overseer.run import _observation_id

    data = json.loads(path.read_text(encoding="utf-8"))
    verdicts, hooks = {}, []
    if data.get("run_id", path.stem) != path.stem:
        return {}
    if data.get("actor") == "overseer":
        for n, finding in enumerate(data.get("findings") or [], 1):
            if isinstance(finding, dict) and finding.get("kind") == "examined" and isinstance(finding.get("holds"), bool):
                verdicts[str(finding.get("case")), _observation_id(path.stem, n)] = finding["holds"]
    origins = attention._effect_cases(data)
    for effect in _rows(data.get("attention_effects")):
        if effect.get("hook_activated") and effect.get("at"):
            lesson, verb = str(effect.get("lesson")), str(effect.get("verb"))
            matches = origins.get((lesson, verb), set())
            case = effect.get("case") or (next(iter(matches)) if len(matches) == 1 else None)
            if case:
                hooks.append((str(case), lesson, attention.item_id("decided.hook-activated", f"{lesson}@{effect['at']}")))
    return {"verdicts": verdicts, "hooks": hooks}


def _history(path: Path) -> dict:
    lesson = record_page._read_record(path)
    return {"at": [_at(r.get("ts")) for r in lesson.recurrences],
            "moves": [h for h in lesson.history if h.get("event") == "moved"]} if lesson else {}


def _event(row: dict, at: str, by: str | None, action: str, result: str | None = None, **extra: Any) -> None:
    if isinstance(by, str) and by in _WHO and at and at >= row["at"]:
        if extra.get("lesson") and len(row["lessons"]) > 1:
            part = f"one of {len(row['lessons'])} lessons"
            action = (action.replace("the lesson", part, 1) if "the lesson" in action else f"{action} for {part}")
        row["events"].append({"at": at, "by": by, "result": result, "text": f"{_WHO[by]} {action}.", **extra})


def _writer(home: Path, case: str, observation: str) -> str | None:
    try:
        return cases.correction_writer(home, case, observation)
    except gitops.GitOpsError:
        return None


def _observations(home: Path, row: dict, case: dict, verdicts: dict, answers: dict, items: dict) -> None:
    # Observation order breaks ties within the same second. In particular
    # an owner can correct a decision and then agree with it.
    presented = {str(p.get("id")): p for p in case["presented"] if p.get("to") == "human"
                 and p.get("covering") in ("decision", "all") and p.get("via") in ("cli", "review-ui", "teach")}
    for obs, when, by, kind, text in case["observations"]:
        at = _at(when)
        # An overseer-conversation presentation can be about a reading alone.
        if kind == "presented" and (p := presented.get(obs)):
            if p.get("outcome") == "agreed":
                _event(row, at, "human", "agreed with the decision", "stood", ref=obs)
            elif p.get("outcome") == "corrected":
                _event(row, at, "human", "corrected the decision", "reversed", ref=obs)
        held = verdicts.get((row["case"], obs))
        if kind == "examined" and by == "overseer" and held is not None:
            _event(row, at, by, "upheld the decision" if held else "found the decision wrong",
                   "stood" if held else "reversed", ref=obs)
        elif kind == "corrected":
            writer = _writer(home, row["case"], obs)
            note = attention_packet.redact_text(text)
            if by != "human" or writer == "human":
                _event(row, at, by, "corrected the decision", "reversed", ref=obs, note=note, note_by=writer or by)
            elif at and at >= row["at"]:
                # The line claims the owner and its commit does not bear it
                # out. A reversal says what the owner did, so this is none.
                row["events"].append({"at": at, "by": None, "result": None, "ref": obs, "note": note, "note_by": None,
                                      "text": "A correction was recorded under your name. It is not known who wrote it."})
        elif kind == "statement" and (match := re.search(r" \(ref: ((?:stmt|chc)-[0-9a-f]{8})\)$", text)):
            ref = match[1]
            answer = answers.get(ref)
            if not answer:
                continue
            item = re.fullmatch(r"user overturned (att-[0-9a-f]{12}) in the inbox", text[:match.start()])
            if item and item[1] in items:
                row["events"] = [e for e in row["events"] if e.get("ref") != ref]
                # The writer uses "overturned" even for an approving reply.
                _event(row, at, "human", "answered self-learn about the decision in your inbox",
                       ref=ref, reply=True, **answer)
            elif not any(e.get("ref") == ref for e in row["events"]):
                _event(row, at, "human", "gave an answer linked to the decision", ref=ref, **answer)


def _journal(path: Path) -> list[dict]:
    try:
        return moments.jsonl(path)
    except (OSError, UnicodeError):
        return []


def _answers(home: Path, rows: dict) -> dict:
    """Only a statement is a quote. A click or an accepted draft is a choice."""
    found: dict[str, dict] = {}
    for s in _journal(home / "user-statements.jsonl"):
        ref, words = s.get("id"), s.get("verbatim")
        if not isinstance(ref, str) or not isinstance(words, str) or not words or workspace.secret_rule(words):
            continue
        found[ref] = {"quote": words}
        # Inbox answers.ref is just the first case, even for a whole run.
        # Only its observations tell us which current cases received it.
        if isinstance(s.get("source"), dict) and s["source"].get("surface") == "inbox":
            continue
        answer = s.get("answers")
        if isinstance(answer, dict) and (row := rows.get(str(answer.get("ref")))):
            _event(row, _at(s.get("at")), "human", "answered self-learn about the decision", ref=ref, quote=words)
    for c in _journal(home / "attention" / "choices.jsonl"):
        choice = c.get("label") or c.get("text")
        if isinstance(choice, str) and not workspace.secret_rule(choice):
            found[str(c.get("id"))] = {"choice": choice, **found.get(str(c.get("statement")), {})}
    return found


def _inbox(home: Path, rows: dict, hooks: list, files: dict) -> dict:
    """The inbox also shows entire runs. A reply there reaches every cited
    case. Only a reply to an individual item can speak for that decision."""
    items: dict[str, set[str]] = defaultdict(set)
    effects = [(case, item, "the hook", lesson) for case, lesson, item in hooks]
    ctx = attention._Ctx(home, home, attention._now(), True, [], [], [], [], [])
    for skill in attention._src_skills(home, ctx):
        effects.extend((ref, skill["id"], "the skill change", None) for ref in skill["refs"])
    for case, item, what, lesson in effects:
        items[case].add(item)
        if case not in rows:
            continue
        for turn in _journal(workspace.transcript_path(home, item)):
            if turn.get("kind") in ("undo", "redo") and turn.get("role") in ("user", "agent"):
                undo = turn["kind"] == "undo"
                _event(rows[case], _at(turn.get("at")), "human" if turn["role"] == "user" else "agent",
                       ("undid " if undo else "restored ") + what, "reversed" if undo else "stood", ref=item, lesson=lesson)
    # An old inbox item keeps its id. Its answer lands on the current
    # successor, even across cases that cited no conclusion.
    for key in rows:
        seen = set()
        current = key
        while current not in seen:
            seen.add(current)
            items[key].update(attention.item_id(kind, current)
                              for kind in ("decided.instruction-line", "decided.always-loaded"))
            items[key].update(items[current])
            previous = files[current].get("supersedes")
            if not isinstance(previous, str) or files.get(previous, {}).get("successor") != current:
                break
            current = previous
    return items


_MUTATION = re.compile(
    r"self-learn: (route|reroute|defer|undefer|reject|reopen|retire|replace|supersede|hook activate|hook deactivate)"
    r" (lrn-[0-9a-f]{8})(?: .*)?"
)


@lru_cache(maxsize=2)
def _changes(home: Path, head: str) -> tuple[dict, dict]:
    """Pair each sheet commit with the next change on the same lesson.
    Hook switches have their own history within the life of a placement.
    A merge or a new placement ends the old one's claim to later events."""
    result = gitops._git(home, "log", "--first-parent", "--reverse", "-z", "--format=%P%x00%cI%x00%s%x00%b", head)
    if result.returncode:
        raise gitops.GitOpsError("Cannot read lesson history")
    fields = iter(result.stdout.split("\0"))
    changes, previous = {}, {}
    switches = defaultdict(list)
    for parents, when, subject, body in zip(fields, fields, fields, fields):
        if " " in parents:
            previous.clear()
            continue
        match = _MUTATION.fullmatch(subject)
        if not match or "(skill rename " in subject:
            continue
        verb, lesson = match.groups()
        ref = execution_evidence.parse_trailers(body)
        note, trailers = attribution._final_block(body)
        by, at = trailers.get("By"), _at(when)
        prior = previous.get(lesson)
        if verb.startswith("hook "):
            if not prior:
                continue
            key, _ = prior
            if key[2] == "route":
                history = switches[key]
                # The initial activation is part of the route. Only turning
                # a disabled hook back on is evidence of a restoration.
                if verb == "hook deactivate" or history:
                    history.append((at, by, verb == "hook deactivate"))
            continue
        if prior:
            key, due = prior
            words = note.split("\n\nswept: ")[0] if by == "human" and not note.startswith("swept: ") else ""
            # Who ran the command is not who wrote its note: a click can
            # confirm an agent's draft.
            wrote = trailers.get(attribution.WORDS_BY)
            changes[key] = (verb, at, by, ref.case_id if ref else None,
                            words if words and not workspace.secret_rule(words) else None, due,
                            wrote if wrote in attribution.SHELL_ACTORS else None)
        if ref:
            key = (ref.case_id, lesson, "route" if verb == "reroute" else verb)
            due = _at(subject.partition(" until ")[2]) if verb == "defer" else ""
            previous[lesson] = (key, due)
        else:
            previous.pop(lesson, None)
    return changes, dict(switches)


def _hook_events(row: dict, lesson: str, history: list) -> None:
    """An inbox undo runs the same verb as the terminal, then seals a
    workspace row. Keep that row, which also names the item, once."""
    sealed = [e for e in row["events"] if e.get("lesson") == lesson and e.get("ref")]
    for at, by, off in history:
        result = "reversed" if off else "stood"
        if sealed and (sealed[0]["by"], sealed[0]["result"]) == (by, result) and at <= sealed[0]["at"]:
            sealed.pop(0)
            continue
        _event(row, at, by, "turned off the hook" if off else "turned the hook back on", result, lesson=lesson)


def _lessons(home: Path, files: dict, rows: dict, paths: dict) -> None:
    try:
        changes, switches = _changes(home, gitops.head_sha(home)) if (home / ".git").exists() else ({}, {})
    except (gitops.GitOpsError, OSError, UnicodeError):
        changes, switches = {}, {}
    timeline = defaultdict(list)
    for key, case in files.items():
        for when, lesson, verb in case["applied"]:
            if verb in (*_UNDO, "reopen", "undefer", "replace", "supersede") and (at := _at(when)):
                timeline[lesson].append((at, key, verb))
    for row in rows.values():
        if row["outcome"] == "rehome":
            for lesson in row["lessons"]:
                if lesson not in paths:
                    continue
                moves = decided._stamped(paths[lesson], _LESSONS, _history).get("moves", [])
                for old, new in zip(moves, moves[1:]):
                    if (old.get("case") == row["case"] and old.get("from") and old.get("to")
                            and old["from"] == new.get("to") and old["to"] == new.get("from")):
                        _event(row, _at(new.get("at")), new.get("by"), "moved the lesson back", "reversed",
                               lesson=lesson, successor=new.get("case"))
    for lesson, events in timeline.items():
        events.sort()
        for index, (at, key, original) in enumerate(events):
            row = rows.get(key)
            if not row or original != row["outcome"] or original not in _UNDO or lesson not in row["lessons"]:
                continue
            later = events[index + 1:index + 3]
            # A direct successor link orders even receipts in the same second.
            # Otherwise require an unambiguous next receipt on the same lesson.
            origin = (key, lesson, original)
            change = changes.get(origin)
            if change and change[2] in _WHO:
                verb, when, actor, successor, words, due, wrote = change
            else:
                direct = [e for e in events if e[0] >= at and e[1] == files[key]["successor"]
                          and files[e[1]]["supersedes"] == key]
                if len(direct) == 1:
                    when, successor, verb = direct[0]
                    # A sheet calls a move "route". On older ledgers only
                    # the commit says reroute and only the receipt names who.
                    if change and change[0] == "reroute" and original == verb == "route":
                        verb = "reroute"
                elif (later and later[0][0] > at and (not index or events[index - 1][0] != at)
                      and (len(later) == 1 or later[0][0] != later[1][0])):
                    when, successor, verb = later[0]
                else:
                    when, successor, verb = "", None, ""
                actor = files[successor]["actor"] if successor else None
                words, due, wrote = None, "", None
            if original == "route":
                _hook_events(row, lesson, switches.get(origin, []))
                if lesson in paths:
                    repeated = decided._stamped(paths[lesson], _LESSONS, _history)
                    for stamp in repeated.get("at", []):
                        if at < stamp and (not when or stamp < when):
                            row["events"].append({"at": stamp, "lesson": lesson, "result": None,
                                                  "text": "The problem came up again after self-learn put the lesson to use."})
                if verb == "retire":
                    _event(row, when, actor, _ACTION[verb], lesson=lesson, successor=successor)
            if verb not in _UNDO[original] or successor == key:
                continue
            # A receipt never records the deadline. Once due, a lesson
            # already belongs to the queue even if still marked deferred.
            if verb == "undefer" and not (due and when < due):
                continue
            strengthened = verb == "reroute" and actor in ("steward", "overseer")
            _event(row, when, actor, _ACTION[verb], None if strengthened else "reversed",
                   lesson=lesson, successor=successor, note=words, note_by=wrote)


def decisions(home: Path) -> list[dict]:
    """Every decision that relied on a conclusion, most recent first, once. The
    readers below take these as *rows*, so that a page or a prompt reads the
    records one time."""
    files = {p.stem: case for p in (home / "cases").glob("[0-9]*/case-*.md")
             if cases.CASE_ID_RE.fullmatch(p.stem) and (case := decided._stamped(p, _CASES, _case))}
    cited = [c for c in files.values() if c["refs"] and c["actor"] in ("overseer", "steward") and c["facts"]]
    if not cited:
        return []
    paths = decided.where_lessons_are(home)
    rows: dict[str, dict[str, Any]] = {}
    for case in cited:
        facts = case["facts"]
        rows[case["case"]] = {
            **{k: case[k] for k in ("case", "at", "actor", "refs", "question", "because")},
            "date": case["at"][:10], "from": list(dict.fromkeys(i.partition("@")[0] for i in case["refs"])),
            "lessons": facts["lessons"], "outcome": facts["outcome"], "events": [],
            **decided.tell(home, facts, paths),
        }
    verdicts, hooks = {}, []
    for path in (home / "cases" / "runs").glob("*.json"):
        run = decided._stamped(path, _RUNS, _run)
        verdicts.update(run.get("verdicts", {}))
        hooks.extend(run.get("hooks", []))
    answers = _answers(home, rows)
    items = _inbox(home, rows, hooks, files)
    _lessons(home, files, rows, paths)
    for key, row in rows.items():
        _observations(home, row, files[key], verdicts, answers, items[key])
        row["events"].sort(key=lambda e: e["at"])
        # The owner's latest act, including a redo, outweighs any agent's.
        # Without one, the latest agent's does. Replies and other context
        # never settle the question.
        judged = [e for e in row["events"] if e["result"]]
        answer = (next((e for e in reversed(judged) if e["by"] == "human"), None)
                  or next(reversed(judged), None))
        row["result"] = answer["result"] if answer else "not known"
        row["answer"] = answer
    return sorted(rows.values(), key=lambda r: (r["at"], r["case"]), reverse=True)


def by_line(home: Path, rows: list[dict] | None = None) -> dict[str, list[dict]]:
    """Every decision once per conclusion, most recent first."""
    found: dict[str, list[dict]] = {}
    for row in copy.deepcopy(decisions(home) if rows is None else rows):
        # The original question and reason are for the rethink. The page
        # gets the existing sentence, unless a name would expose an id.
        del row["question"], row["because"]
        for part in [row, *row["events"]]:
            for field in ("about", "decided", "note", "choice"):
                text = part.get(field) or ""
                if voice.ID.search(text) or voice.about_them(text):
                    part[field] = None
        for key in row["from"]:
            found.setdefault(key, []).append(row)
    return found


def summary(rows: list[dict]) -> dict:
    """For one conclusion, including the page's existing used keys."""
    return {"count": len(rows), "stood": sum(r["result"] == "stood" for r in rows),
            "reversed": sum(r["result"] == "reversed" for r in rows),
            "unknown": sum(r["result"] == "not known" for r in rows),
            "recent": rows[:5], "decisions": rows}


def record(rows: list[dict]) -> str:
    if not rows:
        return ""
    n = summary(rows)

    def count(key: str) -> str:
        return f"{n[key]} decision{'s' if n[key] != 1 else ''}"

    parts = [f"Self-learn used this conclusion in {count('count')} about lessons."]
    if n["stood"]:
        parts.append(f"{count('stood')} stood.")
    if n["reversed"]:
        parts.append(f"{count('reversed')} {'was' if n['reversed'] == 1 else 'were'} reversed.")
    if n["unknown"]:
        parts.append(f"The result is not known for {count('unknown')}.")
    return " ".join(parts)


def _revisions(refs: list[str], entries: dict) -> str:
    changes = []
    for ref in dict.fromkeys(refs):
        key, _, revision = ref.partition("@")
        entry = entries.get(key)
        if entry is None:
            changes.append(f"{ref} is missing from today's model.")
        elif entry.get("status") != "CURRENT":
            changes.append(f"{ref} is no longer in force.")
        elif revision and revision != f"r{entry['r']}":
            changes.append(f"The case used {ref}. Today's model shows {key}@r{entry['r']}.")
    return " ".join(changes)


def _short(words: str) -> str:
    """Long words must not push what happened later out of the prompt."""
    return words if len(words) <= 600 else words[:600].rstrip() + " (cut short)"


_NOTE_LABEL = {"human": "Your note", "agent": "An agent's note", None: "Recorded note, writer not known"}


def reversals(home: Path, rows: list[dict] | None = None) -> list[dict]:
    """One case per reversed decision. Only for the rethink, never in
    prediction statistics. The original question and reason are agent text."""
    rows = [r for r in (decisions(home) if rows is None else rows) if r["result"] == "reversed"]
    if not rows:
        return []
    entries = {e["id"]: e for group in user_model.show(home)["containers"].values() for e in group}
    out = []
    for row in rows:
        answer = row["answer"]
        did = answer["text"]
        if answer.get("note"):
            did += f" {_NOTE_LABEL.get(answer.get('note_by'), 'Recorded note')}: {_short(answer['note'])}"
        # An individual answer supplies context for an independently
        # established reversal, never the verdict or the actor.
        reply = next((e for e in reversed(row["events"]) if e.get("reply")), {})
        for field, label in (("quote", "Your words"), ("choice", "Your choice")):
            if reply.get(field):
                did += f" {label}: {_short(reply[field])}"
        # Two clicks on the same item in one second can have equal fields.
        index = next(i for i, event in enumerate(row["events"]) if event is answer)
        for event in row["events"][index + 1:]:
            if event["result"]:
                did += f" Later: {event['text']}"
        out.append({"decision": row["case"], "moment": row["case"], "at": answer["at"], "decided_at": row["at"], "verdict": "reversed",
                    "basis": [answer["at"], answer["by"], answer.get("ref"), answer.get("lesson")],
                    "topic": row["about"], "situation": row["question"], "guessed": row["decided"],
                    "actor": row["actor"], "because": row["because"], "from": row["from"], "refs": row["refs"],
                    "by": answer["by"], "did": did, "quote": reply.get("quote"), "successor": answer.get("successor"),
                    "why": (f"The {row['actor']} made a real decision from the cited conclusions. "
                            "Judge whether those conclusions misled the agent. An agent's objection alone "
                            "says nothing about what the owner wanted. " + _revisions(row["refs"], entries)).strip()})
    return out


def _key(decision: str, basis: list) -> str:
    """What the queue calls a reversal. It changes with the evidence."""
    return f"{decision}@{hashlib.sha256(json.dumps(basis).encode()).hexdigest()[:12]}"


def with_decisions(home: Path, predictions: list[dict], rows: list[dict] | None = None) -> list[dict]:
    """Join the shared rethink queue. A decision has no prediction row,
    so only its outcome needs saving in the same append-only file."""
    settled = {r["decision"]: r for r in moments.jsonl(foresight.path(home))
               if isinstance(r.get("decision"), str)}
    cases = reversals(home, rows)
    for row in cases:
        # Settlement looks the decision up again under lock. An answer to
        # yesterday's review must never settle a new correction from you.
        previous = settled.get(row["decision"], {})
        row["moment"] = _key(row["decision"], row["basis"])
        row["outcome"] = previous.get("outcome") if previous.get("basis") == row["basis"] else None
    return predictions + cases


def answered(home: Path, rows: list[dict]) -> list[dict]:
    """Every reversal that was answered for, also one whose decision was put
    back or reversed anew since: what it changed in the model stays part of
    that conclusion's history."""
    known = {r["case"]: r for r in rows}
    found = {}
    for r in moments.jsonl(foresight.path(home)):
        if isinstance(r.get("decision"), str) and isinstance(r.get("basis"), list) and isinstance(r.get("outcome"), dict):
            of = known.get(r["decision"], {})
            key = _key(r["decision"], r["basis"])
            found[key] = {**receipt({**r, "verdict": "reversed"}), "moment": key, "verdict": "reversed", "at": str(r["basis"][0]) if r["basis"] else None,
                          "decided_at": of.get("at"), "topic": of.get("about"), "guessed": of.get("decided")}
    return list(found.values())


def receipt(row: dict) -> dict:
    if row.get("verdict") == "reversed":
        return {"decision": row["decision"], "basis": row["basis"], "outcome": row["outcome"]}
    return row
