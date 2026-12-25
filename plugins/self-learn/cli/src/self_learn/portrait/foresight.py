"""Guessing what the person decided, before learning from it.

The only honest test of a model of somebody is a decision it has not seen.
Each new moment in which they chose between real alternatives is put to the
model as it stood before that moment was learned; a separate session then
compares the guess with what they did. The misses are the most useful thing
the distiller reads."""

from __future__ import annotations

import json
import re
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

from .. import user_model
from ..primitives import chrono
from ..scan import scan as secret_scan
from . import moments, view
from .call import CallFailed, answer, as_json

TIMEOUT = 900.0
VERDICTS = ("same", "partly", "different")
TOPIC_MAX = 120
_LINE = re.compile(r"\bum-[0-9a-f]{4}\b")
#: Also asked of the predictions made before they had a heading (`voice.py`). A miss is not sorted into
#: kinds: each one is read as its own case (S-264).
SORTING = """\
In "topic", name what was being decided in two to eight plain words, as a heading ("speeds on the test plates")."""

GUESS = """\
You will be told what is known about a person, then a number of decisions they faced. For each one,
say what you think they decided. Commit to one answer even when you are unsure; a vague answer that
would fit anything is worth nothing. You do not know what they did and must not pretend to.
Answer with one JSON object and nothing else:
{"guesses": [{"n": 1, "guess": "what they decided, one sentence, specific",
  "because": "what about them makes you think so, one sentence, without ids",
  "from": ["the um-... ids of the lines you went by, at most three; an empty list when you went by none"]}]}"""

COMPARE = f"""\
For each decision below you have what was being decided, one guess at what a person would do, and what
they did. Compare the guess with what they did.
"same": someone acting on the guess would have done what they wanted.
"partly": right direction, but they would have had to correct something that mattered to them.
"different": acting on the guess would have gone against them, or the guess is too vague to act on.
Be strict and plain. In "why", say in one sentence what the guess got right or missed about the
person, speaking to them as "you".
{SORTING}
Answer with one JSON object and nothing else:
{{"verdicts": [{{"n": 1, "verdict": "same | partly | different", "why": "...", "topic": "..."}}]}}"""


def path(home: Path) -> Path:
    return home / "user-foresight.jsonl"


def rows(home: Path) -> list[dict]:
    """The comparisons, oldest first. A later row about the same decision
    takes the place of the earlier one. A row that does not say what it went by
    (``from``) gets ``inferred_from``, the conclusions its reason plainly names."""
    found: dict[Any, dict] = {}
    for n, row in enumerate(moments.jsonl(path(home))):
        if row.get("verdict") in VERDICTS:
            found[str(row["moment"]) if row.get("moment") else n] = row
    old = {key: row for key, row in found.items() if not isinstance(row.get("from"), list) and _LINE.search(str(row.get("because")))}
    held = {e["id"] for entries in user_model.show(home)["containers"].values() for e in entries} if old else set()
    for key, row in found.items():
        found[key] = as_stored(row)
        if key in old and (ids := [i for i in _attributed(str(row["because"])) if i in held]):
            found[key]["inferred_from"] = ids
    return list(found.values())


def as_stored(row: dict) -> dict:
    """*row* without what is worked out each time it is read."""
    return {k: v for k, v in row.items() if k != "inferred_from"}


def went_by(row: dict) -> list[str] | None:
    """The conclusions the guess went by: as it said, or else as its reason
    plainly says; None when neither tells."""
    return row["from"] if isinstance(row.get("from"), list) else row.get("inferred_from")


_LIST = r"um-[0-9a-f]{4}(?:'s [\w -]+?)?(?:(?:, | and |, and )um-[0-9a-f]{4})*"
_CITES = re.compile(
    rf"^(?:and |as )?(?P<a>{_LIST}) (?:both |each |also |clearly |plainly )?(?:notes?|says?|shows?|holds?|describes?|covers?|records?|"
    rf"captures?|means?|tells?|explains?|applies|apply)\b"
    rf"|\b(?:per|from|by|following|followed|follows|follow|based on|matches|applies|applying|using|used) (?P<b>{_LIST})(?![\w-])"
    rf"|\((?P<c>{_LIST})\)", re.IGNORECASE)
_DOUBT = re.compile(r"\b(?:unlike|not|no|never|unsure|despite|although|though|rather|instead|against|contrary|contrast|except|but|"
                    r"whether|might|may|maybe|perhaps|could|if|unclear|doubt|about|seem\w*|without|ignor\w+)\b|n't\b", re.IGNORECASE)


def _attributed(reason: str) -> list[str]:
    """The ids *reason* plainly says the guess went by. One that it also names
    in doubt or in contrast is left out: a wrong credit misleads more than none."""
    sure: list[str] = []
    unsure: set[str] = set()
    for clause in re.split(r"[.;:!?\n]+|, (?!(?:and )?um-)", reason):
        clause = clause.strip()
        cited: list[str] = []
        for m in _CITES.finditer(clause):
            if not _DOUBT.search(clause[:m.start()]):
                cited += _LINE.findall(m["a"] or m["b"] or m["c"])
        sure += cited
        unsure.update(i for i in _LINE.findall(clause) if i not in cited)
    return [i for i in dict.fromkeys(sure) if i not in unsure]


def by_week(guesses: list[dict]) -> list[dict]:
    """Verdicts by the Monday of the week the decision happened."""
    weeks: dict[str, dict[str, int]] = {}
    for guess in guesses:
        day = moments.local_day(guess.get("at"))
        if day is None:
            continue
        week = (day - timedelta(days=day.weekday())).isoformat()
        counts = weeks.setdefault(week, dict.fromkeys(VERDICTS, 0))
        counts[guess["verdict"]] += 1
    return [{"week": week, **counts} for week, counts in sorted(weeks.items())]


def _numbered(items: Any, key: str) -> dict[int, dict]:
    return {i["n"]: i for i in items if isinstance(i, dict) and isinstance(i.get("n"), int)
            and isinstance(i.get(key), str)} if isinstance(items, list) else {}


def unlearned(home: Path) -> list[dict]:
    """The decisions neither learned from nor guessed yet, oldest first."""
    learned = str(view.portrait(home).get("learned") or "")
    done = {r.get("moment") for r in rows(home)}
    return [m for m in moments.load(home).moments.values()
            if m.get("call") and str(m["at"]) > learned and m["id"] not in done] if learned else []


def guess(home: Path, *, limit: int) -> int:
    """Try the newest *limit* decisions not learned from yet; how many were
    compared. Nothing happens before there are principles to guess from."""
    due = unlearned(home)[-limit:]
    if not due:
        return 0
    stamp = f"{int(time.time()):x}"
    entries = {e["id"] for c in user_model.show(home)["containers"].values() for e in c}
    asked = "\n\n".join(f"{n}. ({m['project']}) {m['call']['before']}" for n, m in enumerate(due, 1))
    guesses = _numbered(as_json(answer(
        home, task="user_distiller", name=f"guess-{stamp}", doctrine=GUESS, timeout=TIMEOUT,
        prompt=f"WHAT IS KNOWN ABOUT THEM\n\n{view.for_agents(home)}\n\nTHE DECISIONS\n\n{asked}\n\n{GUESS}",
    )).get("guesses"), "guess")
    if not guesses:
        raise CallFailed("The guesses came back empty.")
    both = "\n\n".join(
        f"{n}. Being decided: {m['call']['before']}\n   The guess: {guesses[n]['guess']}\n"
        f"   What they did: {m['call']['did']}" for n, m in enumerate(due, 1) if n in guesses)
    verdicts = _numbered(as_json(answer(
        home, task="user_reader", name=f"compare-{stamp}", doctrine=COMPARE, timeout=TIMEOUT,
        prompt=f"{both}\n\n{COMPARE}")).get("verdicts"), "verdict")
    from . import voice  # it builds on this module

    out = []
    for n, m in enumerate(due, 1):
        verdict = verdicts.get(n)
        if n not in guesses or verdict is None or verdict["verdict"] not in VERDICTS:
            continue
        row = {"at": m["at"], "guessed_at": chrono.now_iso(), "moment": m["id"],
               "situation": m["call"]["before"], "guessed": guesses[n]["guess"],
               "because": str(guesses[n].get("because") or ""), "did": m["call"]["did"],
               "verdict": verdict["verdict"], "why": str(verdict.get("why") or "")}
        given = guesses[n].get("from")
        lines = [i for i in given if isinstance(i, str) and i in entries][:3] if isinstance(given, list) else []
        if lines or given == []:  # nothing said, or nothing that exists, is not the same as none
            row["from"] = lines
        topic = user_model.one_line(verdict["topic"])[:TOPIC_MAX] if isinstance(verdict.get("topic"), str) else ""
        row["topic"] = topic if topic and not voice.faults("topic", topic) else None  # it gets one later (`voice.SORT`)
        if not secret_scan(json.dumps(row, ensure_ascii=False)):
            out.append(row)
    if out:
        right = sum(r["verdict"] == "same" for r in out)
        moments.append(home, path(home), out,
                       subject=f"self-learn: user-model foresight {right} of {len(out)} guessed")
    return len(out)
