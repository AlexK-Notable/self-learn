"""What became of decisions made from conclusions about you (S-264).

Read once per page or prompt. A receipt says an action happened. Only a
verdict or an actual reversal says how the decision fared. Keep the other
events alongside, including answers whose meaning only a reader can tell.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from .. import attention, attention_packet, attribution, cases, execution_evidence, gitops, record_page, workspace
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
    if "um-" not in text and not _APPLIED.search(text):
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
                hooks.append((str(case), attention.item_id("decided.hook-activated", f"{lesson}@{effect['at']}")))
    return {"verdicts": verdicts, "hooks": hooks}


def _history(path: Path) -> dict:
    lesson = record_page._read_record(path)
    return {"at": [_at(r.get("ts")) for r in lesson.recurrences],
            "moves": [h for h in lesson.history if h.get("event") == "moved"]} if lesson else {}


def _event(row: dict, at: str, by: str | None, action: str, result: str | None = None, **extra: Any) -> None:
    if isinstance(by, str) and by in _WHO and at and at >= row["at"]:
        row["events"].append({"at": at, "by": by, "result": result, "text": f"{_WHO[by]} {action}.", **extra})


def _observations(row: dict, case: dict, verdicts: dict, answers: dict, items: dict) -> None:
    for p in case["presented"]:
        # 'overseer respond' updates the outcome of a *reading* shown
        # alongside the case. Even covering=decision can mean that here.
        if (p.get("to") == "human" and p.get("covering") in ("decision", "all")
                and p.get("via") in ("cli", "review-ui", "teach")):
            if p.get("outcome") == "agreed":
                _event(row, _at(p.get("at")), "human", "agreed with the decision", "stood", ref=p.get("id"))
            elif p.get("outcome") == "corrected":
                _event(row, _at(p.get("at")), "human", "corrected the decision", "reversed", ref=p.get("id"))
    for obs, when, by, kind, text in case["observations"]:
        at = _at(when)
        held = verdicts.get((row["case"], obs))
        if kind == "examined" and by == "overseer" and held is not None:
            _event(row, at, by, "upheld the decision" if held else "found the decision wrong",
                   "stood" if held else "reversed", ref=obs)
        elif kind == "corrected":
            _event(row, at, by, "corrected the decision", "reversed", ref=obs, note=attention_packet.redact_text(text))
        elif kind == "statement" and (match := re.search(r" \(ref: ((?:stmt|chc)-[0-9a-f]{8})\)$", text)):
            ref = match[1]
            answer = answers.get(ref)
            if not answer:
                continue
            item = re.fullmatch(r"user overturned (att-[0-9a-f]{12}) in the inbox", text[:match.start()])
            if item and item[1] in items:
                row["events"] = [e for e in row["events"] if e.get("ref") != ref]
                _event(row, at, "human", "asked self-learn to reconsider the decision in your inbox",
                       "reversed", ref=ref, **answer)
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
        answer = s.get("answers")
        if isinstance(answer, dict) and (row := rows.get(str(answer.get("ref")))):
            _event(row, _at(s.get("at")), "human", "answered self-learn about the decision", ref=ref, quote=words)
    for c in _journal(home / "attention" / "choices.jsonl"):
        choice = c.get("label") or c.get("text")
        if isinstance(choice, str) and not workspace.secret_rule(choice):
            found[str(c.get("id"))] = {"choice": choice, **found.get(str(c.get("statement")), {})}
    return found


def _inbox(home: Path, rows: dict, hooks: list) -> dict:
    """The inbox also shows entire runs. A reply there reaches every cited
    case, so only recognise an overturn of an item unique to this case."""
    items = {key: {attention.item_id(kind, key) for kind in ("decided.instruction-line", "decided.always-loaded")}
             for key in rows}
    effects = [(case, item, "the hook") for case, item in hooks]
    ctx = attention._Ctx(home, home, attention._now(), True, [], [], [], [], [])
    for skill in attention._src_skills(home, ctx):
        effects.extend((ref, skill["id"], "the skill change") for ref in skill["refs"])
    for case, item, what in effects:
        if case not in rows:
            continue
        items[case].add(item)
        for turn in _journal(workspace.transcript_path(home, item)):
            if turn.get("kind") in ("undo", "redo") and turn.get("role") in ("user", "agent"):
                undo = turn["kind"] == "undo"
                _event(rows[case], _at(turn.get("at")), "human" if turn["role"] == "user" else "agent",
                       ("undid " if undo else "restored ") + what, "reversed" if undo else "stood", ref=item)
    return items


_MUTATION = re.compile(
    r"self-learn: (route|reroute|defer|undefer|reject|reopen|retire|replace|supersede|hook activate|hook deactivate)"
    r" (lrn-[0-9a-f]{8})(?: .*)?"
)


@lru_cache(maxsize=2)
def _changes(home: Path, head: str) -> dict:
    """One history walk. Pair a sheet's commit with the *next* change to
    that lesson. A second rejection, even unattributed, ends the first's
    claim to a subsequent reopen. A merge also breaks the chain."""
    result = gitops._git(home, "log", "--first-parent", "-z", "--format=%P%x00%cI%x00%s%x00%b", head)
    if result.returncode:
        raise gitops.GitOpsError("Cannot read lesson history")
    fields = iter(result.stdout.split("\0"))
    changes, following = {}, {}
    for parents, when, subject, body in zip(fields, fields, fields, fields):
        if " " in parents:
            following.clear()
            continue
        match = _MUTATION.fullmatch(subject)
        if not match:
            continue
        verb, lesson = match.groups()
        ref = execution_evidence.parse_trailers(body)
        if ref and lesson in following:
            changes[ref.case_id, lesson, "route" if verb == "reroute" else verb] = following[lesson]
        note, trailers = attribution._final_block(body)
        by = trailers.get("By")
        words = note.split("\n\nswept: ")[0] if by == "human" and not note.startswith("swept: ") else ""
        following[lesson] = (verb, _at(when), by, ref.case_id if ref else None,
                             words if words and not workspace.secret_rule(words) else None)
    return changes


def _lessons(home: Path, files: dict, rows: dict, paths: dict) -> None:
    try:
        changes = _changes(home, gitops.head_sha(home)) if (home / ".git").exists() else {}
    except (gitops.GitOpsError, OSError, UnicodeError):
        changes = {}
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
            change = changes.get((key, lesson, original))
            if change:
                verb, when, actor, successor, words = change
            else:
                direct = [e for e in events if e[0] >= at and e[1] == files[key]["successor"]
                          and files[e[1]]["supersedes"] == key]
                if len(direct) == 1:
                    when, successor, verb = direct[0]
                elif (later and later[0][0] > at and (not index or events[index - 1][0] != at)
                      and (len(later) == 1 or later[0][0] != later[1][0])):
                    when, successor, verb = later[0]
                else:
                    when, successor, verb = "", None, ""
                actor = files[successor]["actor"] if successor else None
                words = None
            if original == "route":
                if lesson in paths:
                    repeated = decided._stamped(paths[lesson], _LESSONS, _history)
                    for stamp in repeated.get("at", []):
                        if at < stamp and (not when or stamp < when):
                            row["events"].append({"at": stamp, "lesson": lesson, "result": None,
                                                  "text": "The problem came up again after self-learn put the lesson to use."})
                if verb == "retire":
                    _event(row, when, actor, _ACTION[verb], lesson=lesson, successor=successor)
            if verb in _UNDO[original] and successor != key:
                _event(row, when, actor, _ACTION[verb], "reversed", lesson=lesson, successor=successor, note=words)


def _decisions(home: Path) -> list[dict]:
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
    items = _inbox(home, rows, hooks)
    _lessons(home, files, rows, paths)
    for key, row in rows.items():
        _observations(row, files[key], verdicts, answers, items[key])
        row["events"].sort(key=lambda e: e["at"])
        # A decision once reversed did not stand uninterrupted, even after
        # a redo. Retain every later event, giving the person's reversal
        # priority over another agent's disagreement for the rethink.
        reversed_by = [e for e in row["events"] if e["result"] == "reversed"]
        answer = (next((e for e in reversed(reversed_by) if e["by"] == "human"), None)
                  or next(iter(reversed_by), None)
                  or next((e for e in reversed(row["events"]) if e["result"] == "stood"), None))
        row["result"] = answer["result"] if answer else "not known"
        row["answer"] = answer
    return sorted(rows.values(), key=lambda r: (r["at"], r["case"]), reverse=True)


def by_line(home: Path) -> dict[str, list[dict]]:
    """Every decision once per conclusion, most recent first."""
    found: dict[str, list[dict]] = {}
    for row in _decisions(home):
        # The original question and reason are for the rethink. The page
        # gets the existing sentence, unless a name would expose an id.
        del row["question"], row["because"]
        for field in ("about", "decided"):
            text = row[field] or ""
            if voice.ID.search(text) or voice.about_them(text):
                row[field] = None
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

    parts = [f"Self-learn used this conclusion in {count('count')} about your lessons."]
    if n["stood"]:
        parts.append(f"{count('stood')} stood.")
    if n["reversed"]:
        parts.append(f"{count('reversed')} {'was' if n['reversed'] == 1 else 'were'} reversed.")
    if n["unknown"]:
        parts.append(f"The result is not known for {count('unknown')}.")
    return " ".join(parts)


def reversals(home: Path) -> list[dict]:
    """One case per reversed decision. Only for the rethink, never in
    prediction statistics. The original question and reason are agent text."""
    out = []
    for row in _decisions(home):
        if row["result"] != "reversed":
            continue
        answer = row["answer"]
        did = answer["text"]
        for field, label in (("quote", "Your words"), ("choice", "Your choice"), ("note", "Recorded note")):
            if answer.get(field):
                did += f" {label}: {answer[field]}"
        out.append({"decision": row["case"], "moment": row["case"], "at": answer["at"], "verdict": "reversed",
                    "basis": [answer["at"], answer["by"], answer.get("ref"), answer.get("lesson")],
                    "topic": row["about"], "situation": row["question"], "guessed": row["decided"],
                    "actor": row["actor"], "because": row["because"], "from": row["from"], "refs": row["refs"],
                    "by": answer["by"], "did": did, "quote": answer.get("quote"), "successor": answer.get("successor"),
                    "why": f"The {row['actor']} made a real decision from the cited conclusions. Judge whether those conclusions misled the agent. "
                           "An agent's objection alone says nothing about what the owner wanted."})
    return out


def with_decisions(home: Path, predictions: list[dict]) -> list[dict]:
    """Join the shared rethink queue. A decision has no prediction row,
    so only its outcome needs saving in the same append-only file."""
    settled = {r["decision"]: r for r in moments.jsonl(foresight.path(home))
               if isinstance(r.get("decision"), str)}
    rows = reversals(home)
    for row in rows:
        # Settlement looks the decision up again under lock. An answer to
        # yesterday's review must never settle a new correction from you.
        previous = settled.get(row["decision"], {})
        stamp = hashlib.sha256(json.dumps(row["basis"]).encode()).hexdigest()[:12]
        row["moment"] = f"{row['decision']}@{stamp}"
        row["outcome"] = previous.get("outcome") if previous.get("basis") == row["basis"] else None
    return predictions + rows


def receipt(row: dict) -> dict:
    if row.get("verdict") == "reversed":
        return {"decision": row["decision"], "basis": row["basis"], "outcome": row["outcome"]}
    return row
