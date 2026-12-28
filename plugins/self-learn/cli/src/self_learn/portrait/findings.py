"""Dated findings about the person. Only commit() writes user-findings.jsonl.

Resolve an offer against one stock, get the verdicts for its readings, then
compose it. The checker and the page see the same finished words. Only the
checker gets the rows behind them, including evidence on the other side.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

from .. import gitops, intents, settings, user_model
from ..primitives import chrono, locks
from . import challenge, foresight, links, misses, moments, outcomes, view, voice
from . import page as model_page
from .call import cache_dir
from .findings_types import Stock, Thread

ID_RE = re.compile(r"find-[0-9a-f]{8}")
SIDES = {"for": "moments", "against": "against"}
KINDS = ("moments", "decisions", "predictions")
MAX_CHECK = 40_000


def path(home: Path) -> Path:
    return home / "user-findings.jsonl"


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _digest(value: object) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


@dataclass
class Book:
    """Latest version per address, uncancelled endings and the runs in order."""

    findings: dict[str, dict] = field(default_factory=dict)
    ends: dict[str, dict] = field(default_factory=dict)  # effective ending for the writer
    endings: dict[str, dict[str, dict]] = field(default_factory=dict)
    runs: list[dict] = field(default_factory=list)
    threads: dict[str, Thread] = field(default_factory=dict)
    returned: dict[str, str] = field(default_factory=dict)

    def record_end(self, event: dict) -> None:
        """Replay the same named cancellation for the read and the owner's reply."""
        key = event["id"]
        active = self.endings.setdefault(key, {})
        if event["op"] == "ended":
            active[event["end"]] = event
        elif event["op"] == "back":
            target = event.get("end")
            if (event.get("by") != "you" or not isinstance(target, str)
                    or active.get(target, {}).get("why") != "put_away"):
                return
            # If the page is full, the finding has been off it since the
            # dismissal, not since the unsuccessful attempt to bring it back.
            self.returned[key] = active.pop(target)["at"]
        # The latest version supersedes the previous check, never a dismissal.
        current = [e for e in active.values() if e["version"] == self.findings[key]["version"]]
        owner = next((e for e in reversed(active.values()) if e["why"] == "put_away"), None)
        if owner:
            self.ends[key] = owner
        elif current:
            # Undo can invalidate a settlement while an earlier withdrawal
            # still applies. Keep that withdrawal visible to the writer.
            effective = current
            if not self.settlement(self.findings[key]):
                effective = [e for e in current if e["why"] != "settled"]
            self.ends[key] = (effective or current)[-1]
        else:
            self.ends.pop(key, None)

    def settlement(self, row: dict) -> dict | None:
        thread = self.threads.get(row["id"])
        applied = thread and thread.settled
        if applied and (set(row["rests_on"]).intersection(applied["touched"])
                        or (row.get("question") or {}).get("key") in applied["answered"]):
            return applied
        return None

    def closed(self, row: dict) -> str | None:
        end = self.ends.get(row["id"])
        if end and end["why"] == "put_away":
            return "put_away"
        if self.settlement(row):
            return "settled"
        return end["why"] if end and end["why"] != "settled" else None


def book(home: Path) -> Book:
    from . import discuss

    threads = getattr(discuss, "finding_threads", lambda home: {})(home)
    result = Book(threads=threads)
    for row in moments.jsonl(path(home)):
        op, key = row.get("op"), row.get("id")
        if not isinstance(row.get("at"), str) or not chrono.to_dt(row["at"]):
            continue
        if (op == "run" and re.fullmatch(r"frun-[0-9a-f]{8}", str(row.get("run")))
                and row.get("kind") in ("night", "hand") and isinstance(row.get("checked"), dict)):
            result.runs.append(row)
        if not isinstance(key, str) or not ID_RE.fullmatch(key):
            continue
        previous = result.findings.get(key, {})
        if op == "finding" and _sound(row) and row["version"] > previous.get("version", 0):
            result.findings[key] = row
            result.record_end(row)
            result.returned.pop(key, None)
        elif op == "ended" and previous and row.get("version") == previous["version"]:
            if (row.get("why") in ("put_away", "settled", "evidence", "made_way")
                    and row.get("by") == ("you" if row["why"] == "put_away" else "self-learn")
                    and re.fullmatch(r"fend-[0-9a-f]{8}", str(row.get("end")))):
                result.record_end(row)
        elif op == "back" and previous:
            result.record_end(row)
    return result


class _Snapshot(Stock):
    """History travels with this read, outside the seven writer inputs."""

    book: Book
    answered: set[tuple[str, str]]
    lapsed: dict[str, str]
    joined: set[str]            #: those that were brought together with another then
    became: dict[str, str]      #: what each conclusion that ended in favour of another is today


def _snapshot(home: Path) -> _Snapshot:
    from . import discuss

    containers = user_model.show(home)["containers"]
    doc = view.portrait(home)
    told = misses.Told(misses.by_id(containers), doc, challenge.rows(home))
    entries = {e["id"]: dict(e, container=c) for c in "ABCDEF" for e in containers.get(c, [])
               if e["status"] == "CURRENT"}
    known = moments.load(home).moments
    decisions = {r["case"]: r for r in outcomes.decisions(home)}
    predictions = {}
    for r in foresight.rows(home):
        key = r.get("moment") or "prediction-" + _digest(r)[:16]
        predictions[key] = {**r, "topic": told.say(r.get("topic")), "outcome": told.outcome(r),
                            **{k: told.say(voice.guess_part(r, k)) for k in ("guessed", "did", "situation")}}
    questions = [{"key": misses.name_of(q), "text": q["text"], "beliefs": q.get("beliefs") or []}
                 for q in doc.get("unsure") or [] if isinstance(q, dict) and q.get("text")]
    held = frozenset(discuss.on_the_table(home))
    digest = _digest([entries, known, decisions, predictions, questions, sorted(held)])
    snapshot = _Snapshot(entries, known, decisions, predictions, questions, held, digest)
    snapshot.book = book(home)
    snapshot.lapsed = {e["id"]: str(e["lapsed_at"]) for group in containers.values() for e in group
                       if e["status"] == "LAPSED" and e.get("lapsed_at")}
    snapshot.joined = {e["id"] for group in containers.values() for e in group if e.get("joined_because")}
    snapshot.became = user_model.became(containers)
    snapshot.answered = {(misses.name_of(q), q["text"]) for q in doc.get("settled") or []
                         if isinstance(q, dict) and q.get("text")}
    return snapshot


def stock(home: Path) -> Stock:
    """Read related files together, without recovering intents on a read."""
    lock = gitops.commit_lock_path(home)
    if locks.held_here(lock):
        return _snapshot(home)
    with locks.open_lock(lock, purpose="probe") as file:
        with locks.acquire(file.fileno(), path=lock, wait=gitops.COMMIT_LOCK_TIMEOUT):
            return _snapshot(home)


def commit(home: Path, make: Callable[[Book, Stock], list[dict]], *, subject: str) -> list[dict]:
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        fresh = _snapshot(home)
        rows = make(fresh.book, fresh)
        if rows:
            file = path(home)
            user_model.commit_files(home, {file: moments.with_rows(file, rows)}, op="user-model", subject=subject)
    return rows


def _day(row: dict) -> str:
    day = moments.local_day(row.get("at") or row.get("date"))
    return day.isoformat() if day else ""


def _check(ok: object, why: str) -> None:
    if not ok:
        raise ValueError(why)


def _base(spec: dict) -> dict:
    rule = spec.get("rule", spec)
    return rule["from"] if rule.get("chosen") is True else rule


def _window(rule: dict) -> list[str] | None:
    w = rule.get("window")
    if w is None:
        return None
    _check(isinstance(w, list) and len(w) == 2, "Give the first and last days.")
    start, end = (date.fromisoformat(day).isoformat() for day in w)
    _check(start <= end, "Give the first and last days in order.")
    return [start, end]


def _selection(rule: dict) -> tuple[str, dict]:
    """Validate stored and proposed rules alike, independent of today's entries."""
    r = _base(rule)
    kind = rule.get("kind", r.get("kind"))
    if "rule" in rule and rule["rule"].get("chosen") is True:
        _check(rule["rule"].keys() == {"chosen", "from"}, "Unknown example rule.")
    if kind is None:
        kind = "moments" if "side" in r else "decisions" if "of" in r else "predictions"
    of = r.get("of")
    keys = r.keys() if "rule" in rule else r.keys() - {"kind"}
    if kind in ("moments", "decisions"):
        _check(isinstance(of, str) and of, "Give a conclusion.")
    if kind == "moments":
        _check(keys == {"of", "side"} and r["side"] in SIDES,
               "Give the conclusion and side.")
    elif kind == "decisions":
        _check(keys <= {"of", "actor", "result", "window"}, "Unknown decision rule.")
        _check(r.get("actor") in (None, "steward", "overseer")
               and r.get("result") in (None, "stood", "reversed", "not known"), "Unknown agent or decision result.")
        if r.get("window") is not None:
            r = dict(r, window=_window(r))
    else:
        _check(kind == "predictions" and keys <= {"verdict"}, "Unknown prediction rule.")
        _check(r.get("verdict") in (None, *foresight.VERDICTS), "Unknown prediction result.")
    return kind, r


def select(stock: Stock, rule: dict) -> list[str]:
    """Complete population, even for chosen examples. Accept a set or its rule."""
    kind, r = _selection(rule)
    if kind == "moments":
        ids = stock.entries[r["of"]].get(SIDES[r["side"]]) or []
        return list(dict.fromkeys(i for i in ids if i in stock.moments))
    if kind == "decisions":
        of, window = r["of"], r.get("window")
        _check(of in stock.entries, "Unknown conclusion.")
        return [i for i, d in stock.decisions.items() if of in d["from"]
                and all(r.get(k) is None or r[k] == d[k] for k in ("actor", "result"))
                and (not window or window[0] <= _day(d) <= window[1])]
    return [i for i, p in stock.predictions.items() if r.get("verdict") in (None, p["verdict"])]


def _judgments(decision: dict) -> dict:
    """Separate the original actor from the ruling that controls the result.
    Keep earlier rulings too: the owner can supersede an overseer's answer."""
    answer = decision.get("answer")
    earlier = {(e["by"], e["result"]) for e in decision.get("events", [])
               if e.get("by") and e.get("result")}
    record: dict = {"answer": None}
    if answer:
        record["answer"] = {"by": answer.get("by"), "result": answer.get("result")}
        earlier.discard((answer.get("by"), answer.get("result")))
    if earlier:
        record["other_judgments"] = [dict(by=by, result=result) for by, result in sorted(earlier)]
    return record


def _mark(kind: str, row: dict) -> str:
    fields = {"moments": ("quote", "picked"), "decisions": ("actor", "result"),
              "predictions": ("verdict", "blind", "topic", "guessed", "did")}
    facts = [_day(row), *(row.get(k) for k in fields[kind])]
    if kind == "decisions" and (row.get("answer") or row.get("events")):
        judgments = _judgments(row)
        if judgments["answer"] or "other_judgments" in judgments:
            facts.append(judgments)
    if kind == "predictions":
        outcome = row.get("outcome") or {}
        facts.extend([outcome.get("kind"), outcome.get("text")])
    return _digest(facts)[:16]


def _set(stock: Stock, spec: dict) -> dict:
    kind, rule = spec["kind"], spec["rule"]
    _check(kind in KINDS, "Unknown kind of row.")
    base = _base(spec)
    if kind == "decisions" and base.get("window") is not None:
        normalized = dict(base, window=_window(base))
        rule = {**rule, "from": normalized} if rule.get("chosen") else normalized
    ids = select(stock, spec)
    rows = getattr(stock, kind)
    chosen = rule.get("chosen") is True
    if not chosen and "ids" in spec and "marks" not in spec:
        _check(set(spec["ids"]) <= set(ids), "Unknown row in the set.")
    picked = spec.get("ids") if chosen else ids
    _check(isinstance(picked, list) and len(set(picked)) == len(picked) and set(picked) <= set(ids)
           and (picked or not chosen), "Choose distinct examples from the set.")
    return dict(kind=kind, rule=rule, ids=picked, marks={i: _mark(kind, rows[i]) for i in ids})


def _rank_rule(given: dict) -> dict:
    window = _window(given)
    _check(given["measure"] == "decisions" and window, "Rank decisions between two days.")
    rule = {k: given[k] for k in ("actor", "result") if k in given}
    rule["window"] = window
    _selection(dict(rule, of=given["subject"]))
    return rule


def _rank(stock: Stock, given: dict) -> dict:
    rule = _rank_rule(given)
    values = {i: len(select(stock, dict(rule, of=i))) for i, e in stock.entries.items() if e.get("container") != "E"}
    return dict(rule, subject=given["subject"], measure="decisions", among=len(values), values=values)


def _rank_words(rank: dict) -> str:
    values, n = rank["values"], rank["among"]
    score = values[rank["subject"]]
    place = 1 + sum(v > score for v in values.values())
    tie = list(values.values()).count(score) > 1
    if place == 1 and not tie and n > 1:
        words = f"more than by any of the other {n - 1} conclusions and perspectives"
    else:
        order = {1: "first", 2: "second", 3: "third"}.get(place, f"number {place}")
        words = f"{'joint ' if tie else ''}{order} among {n} conclusions and perspectives"
    start, end = map(moments.day_words, rank["window"])
    return f"{words} between {start} and {end}"


def _basis(stock: Stock, ids: set[str]) -> dict:
    """Freeze the counterevidence too, even if the offer used a filter."""
    result = {}
    for i in sorted(ids):
        e = stock.entries[i]
        result[i] = dict(mark=links.conclusion_mark(e), title=e["title"], acted_on=e.get("acted_on"),
                         acted_against=e.get("acted_against"),
                         sides={side: _set(stock, dict(kind="moments", rule=dict(of=i, side=side)))["marks"]
                                for side in SIDES},
                         decisions=_set(stock, dict(kind="decisions", rule=dict(of=i)))["marks"])
    return result


def _members(row: dict) -> set[tuple[str, str]]:
    return {(s["kind"], i) for s in row["sets"].values() for i in s["marks"]}


def _has_new_row(stock: Stock, members: set[tuple[str, str]], old: dict) -> bool:
    # A conversation may be read long after it happened. The checker saw
    # both sides and every decision, even when the writer used only a subset.
    frozen = {"moments": set(), "decisions": set()}
    for basis in old["rests_on"].values():
        for side in basis.get("sides", {}).values():
            frozen["moments"].update(side)
        frozen["decisions"].update(basis.get("decisions", {}))
    written = chrono.to_dt(old["at"])
    for kind, key in members - _members(old):
        if kind in frozen and key not in frozen[kind]:
            return True
        at = chrono.to_dt(getattr(stock, kind)[key].get("at"))
        if at and written and at > written:
            return True
    return False


#: The slots for what is stored with a conclusion beside its title, and where it stands there.
_STORED = {"reason": "because", "limits": "limits"}


def _today(stock: Stock, i: str) -> str | None:
    """Conclusion *i*, or the one it was folded into since; None when neither stands."""
    return i if i in stock.entries else getattr(stock, "became", {}).get(i)


def sort_changes(stock: Stock, row: dict) -> tuple[list[str], list[str], list[str]]:
    """What happened to what *row* rests on: *gone*, no longer where it was
    shown or counted; *altered*, still there and saying something else; and
    *added*. What is gone ends the finding. The rest waits for a recheck, which
    fills in and judges everything anew. Lost facts take precedence over altered
    ones, and those over additions. Undo may restore content at a higher revision."""
    gone, altered, added = [], [], []

    def compare(before: dict, now: dict) -> None:
        gone.extend(i for i in before if i not in now)
        altered.extend(i for i, mark in before.items() if now.get(i, mark) != mark)
        added.extend(i for i in now if i not in before)

    for i, old in row["rests_on"].items():
        now = _today(stock, i)
        if now is None:
            gone.append(i)
            continue
        fresh = _basis(stock, {now})[now]
        if now != i or any(old.get(k) != fresh[k] for k in ("mark", "acted_on", "acted_against")):
            altered.append(i)
        for side, marks in old.get("sides", {}).items():
            compare(marks, fresh["sides"][side])
        if "decisions" in old and now == i:
            # The checker sees every result. Only the sets below can make
            # a particular decision essential to the published finding.
            before, after = old["decisions"], fresh["decisions"]
            added.extend(d for d in sorted(before.keys() | after.keys()) if before.get(d) != after.get(d))
    for spec in row["sets"].values():
        of = _base(spec).get("of")
        if spec["kind"] == "decisions" and of not in stock.entries:
            # A decision keeps the conclusion it went by. The one that took its place
            # has decisions of its own, and none of them is what was counted here.
            gone.append(of)
            continue
        if of and _today(stock, of) is None:
            continue
        rows = getattr(stock, spec["kind"])
        compare(spec["marks"], {i: _mark(spec["kind"], rows[i]) for i in select(stock, _follow(stock, spec))})
    for exhibit in row["exhibits"]:
        if exhibit["kind"] == "cases":  # an outcome that is shown, and was taken back
            shown = exhibit.get("ids", row["sets"][exhibit["sets"][0]]["ids"])
            gone.extend(i for i in shown if i in stock.predictions
                        and (stock.predictions[i].get("outcome") or {}).get("kind") in (None, "waiting"))
    for key, rank in row["ranks"].items():
        if rank["subject"] not in stock.entries:
            gone.append(rank["subject"])
        elif rank["values"] != _rank(stock, rank)["values"]:
            added.append(key)
    for slot, words in (row.get("filled") or {}).items():
        kind, _, i = slot[1:-1].partition(":")
        # The mark of a conclusion lets capitals pass. What is printed as a quotation may not differ in one.
        if kind in _STORED and i in stock.entries and words != f"“{stock.entries[i].get(_STORED[kind])}”":
            added.append(i)
    lost = set(gone)
    altered = [i for i in dict.fromkeys(altered) if i not in lost]
    return list(dict.fromkeys(gone)), altered, [i for i in dict.fromkeys(added) if i not in lost.union(altered)]


def changes(stock: Stock, row: dict) -> tuple[list[str], list[str]]:
    """What is gone, and what else there is to check again."""
    gone, altered, added = sort_changes(stock, row)
    return gone, altered + added


def destinations(stock: Stock, row: dict) -> dict[str, str | None]:
    """What each conclusion that *row* rests on is today."""
    return {i: _today(stock, i) for i in row["rests_on"]}


def reread(stock: Stock, spec: dict) -> set[str]:
    """The moments of a stored set that stand in other words now."""
    return {i for i, mark in spec["marks"].items() if i in stock.moments and _mark("moments", stock.moments[i]) != mark}


def _follow(stock: Stock, spec: dict) -> dict:
    """A set, by the name its conclusion has today."""
    base = _base(spec)
    if not (of := base.get("of")) or (now := _today(stock, of)) in (None, of):
        return spec
    base = dict(base, of=now)
    return dict(spec, rule=dict(spec["rule"], **{"from": base}) if spec["rule"].get("chosen") is True else base)


def followed(stock: Stock, row: dict) -> dict:
    """The parts of *row* that name conclusions, by the names those have today:
    a finding goes on about what a conclusion was folded into."""
    def now(i: str) -> str:
        return _today(stock, i) or i

    def renamed(text: str | None) -> str | None:
        return _SLOT.sub(lambda m: f"{{{m[1]}:{now(m[2])}}}" if m[1] == "title" or m[1] in _STORED else m[0], text) if text else text

    return dict(
        text={k: renamed(v) for k, v in row["text"].items()}, rests_on=list(dict.fromkeys(map(now, row["rests_on"]))),
        sets={k: _follow(stock, s) for k, s in row["sets"].items()},
        exhibits=[dict(e, of=now(e["of"])) if isinstance(e.get("of"), str) and e["of"] in row["rests_on"] else e for e in row["exhibits"]])


def _quote(m: dict) -> dict:
    picked = m.get("picked") if not m.get("quote") else None
    words = "; ".join(p.partition(" (asked: ")[0] for p in picked.split(" | ")) if picked else m.get("quote")
    _check(words and _day(m), "A moment needs words and a day.")
    return dict(at=_day(m), text=words, picked=bool(picked))


def _case(p: dict) -> dict:
    outcome = p.get("outcome") or {}
    _check(outcome.get("kind") not in (None, "waiting") and outcome.get("text"),
           "A case needs a settled outcome.")
    _check(p.get("guessed") and p.get("did") and _day(p), "A case needs the prediction, choice and day.")
    _check(not any(voice.ID.search(p.get(k) or "") for k in ("topic", "guessed", "did"))
           and not voice.ID.search(outcome["text"]), "A case would show an id.")
    return dict(at=_day(p), topic=p.get("topic"), expected=p["guessed"], did=p["did"],
                now=outcome["text"], changed=outcome["kind"] == "changed")


def _facts(stock: Stock, sets: dict) -> dict:
    """Only the material compose needs. Discarded before storing the row."""
    days, quotes, predictions = {}, {}, {}
    for key, spec in sets.items():
        rows = getattr(stock, spec["kind"])
        days[key] = sorted(_day(rows[i]) for i in spec["marks"])
        if spec["kind"] == "moments":
            quotes.update({i: _quote(rows[i]) for i in spec["ids"]})
        if spec["kind"] == "predictions":
            predictions.update({i: rows[i] for i in spec["marks"]})
    return dict(days=days, quotes=quotes, predictions=predictions)


def _number(n: int) -> str:
    return moments._COUNT[n] if 0 < n < len(moments._COUNT) else str(n)


def _share(row: dict, key: str) -> str:
    r = row["readings"][key]
    yes, no, unclear = (r.get(k, []) for k in ("yes", "no", "unclear"))
    ids = row["sets"][r["set"]]["marks"]
    answers = yes + no + unclear
    _check(set(answers) == ids.keys() and len(answers) == len(ids), "Judge every row exactly once.")
    n, total = len(yes), _number(len(ids))
    return f"all {total}" if n == len(ids) else f"{_number(n) if n else 'none'} of the {total}"


_SLOT = re.compile(r"\{(count|first|last|share|rank|title|reason|limits|quote):([\w-]+)\}")


def _fill(row: dict, text: str, where: str, *, pending: bool = False) -> str:
    """*text* with its slots filled in. *where* it stands is in every refusal:
    what comes before the colon tells one that a repair left from a new one."""
    facts = row["_facts"]
    known = {"title": row["rests_on"], "quote": facts["quotes"], "rank": row["ranks"], "share": row["readings"],
             **{slot: facts["stored"] for slot in _STORED}}

    def value(match: re.Match) -> str:
        slot, key = match.groups()
        _check(key in known.get(slot, row["sets"]), f"Unknown {slot} in the {where}: {key}.")
        if slot == "title":
            words = row["rests_on"][key]["title"]
        elif slot in _STORED:
            words = row["_facts"]["stored"][key][slot]
            _check(words, f"A conclusion in the {where} has no {slot} stored: {key}.")
        elif slot == "quote":
            words = row["_facts"]["quotes"][key]["text"]
        elif slot == "rank":
            words = _rank_words(row["ranks"][key])
        elif slot == "share":
            words = match[0] if pending else _share(row, key)
        elif slot == "count":
            words = str(len(row["sets"][key]["marks"]))
        else:
            days = row["_facts"]["days"][key]
            _check(days and days[0], f"A date in the {where} needs dated rows.")
            words = moments.day_words(days[0 if slot == "first" else -1])
        if slot in ("title", "reason", "limits", "quote"):
            words = f"“{words}”"
        _check(not voice.ID.search(words), f"A slot in the {where} would show an id.")
        row["filled"][match[0]] = words
        return words

    rest = _SLOT.sub("", text)
    _check(not re.search('[{}"“”]', rest) and not voice.ID.search(rest), f"Use slots for facts and quotations in the {where}.")
    # Consume a redundant full stop only at a slot boundary. Never edit
    # punctuation inside the stored quotation itself.
    parts = []
    start = 0
    for match in _SLOT.finditer(text):
        words = value(match)
        parts.extend((text[start:match.start()], words))
        start = match.end()
        if words.endswith(".”") and text.startswith(".", start):
            start += 1
    return "".join([*parts, text[start:]])


def _reading(row: dict, exhibit: dict, *, pending: bool) -> dict | None:
    key = exhibit.get("reading")
    if not key:
        return None
    _check(key in row["readings"], f"Unknown reading in an exhibit: {key}.")
    r = row["readings"][key]
    _check(r["set"] in exhibit["sets"], "The reading needs its own set.")
    text = _fill(row, r["text"], "reading", pending=pending)
    if pending:
        return None
    share = _share(row, key)
    if len(r["yes"]) < 2:
        return None
    exceptions = [row["_facts"]["quotes"][i] for i in r.get("no", []) + r.get("unclear", [])]
    # Beside a pie the page has two sides to choose from, and may not guess.
    side = {"side": _base(row["sets"][r["set"]])["side"]} if exhibit["kind"] == "pie" else {}
    return dict(text=f"In {share} {text.rstrip('.')}.", exceptions=exceptions, **side)


_PREDICTIONS = {
    "same": "you chose what self-learn predicted",
    "partly": "it was a wash: the right choice, with part of what you wanted missed",
    "different": "you chose something else",
}


def names_sets(exhibit: object) -> bool:
    """Whether *exhibit* names its sets in a list. A string would name one by each of its letters."""
    sets = exhibit.get("sets") if isinstance(exhibit, dict) else None
    return isinstance(sets, list) and bool(sets) and all(isinstance(k, str) for k in sets)


def _exhibit(row: dict, exhibit: dict, *, pending: bool) -> dict:
    _check(names_sets(exhibit), "An exhibit needs a list of sets.")
    kind = exhibit["kind"]
    for k in exhibit["sets"]:
        _check(k in row["sets"], f"Unknown set in an exhibit: {k}.")
    specs = [row["sets"][k] for k in exhibit["sets"]]
    predictions = row["_facts"]["predictions"]
    if kind == "cases":
        _check(len(specs) == 1 and specs[0]["kind"] == "predictions", "Cases need a prediction set.")
        spec = specs[0]
        ids = exhibit.get("ids", spec["ids"])
        _check(1 <= len(ids) <= 3 and len(ids) == len(set(ids)) and set(ids) <= set(spec["ids"]),
               "Show one to three distinct cases from this set.")
        total = len(spec["marks"])
        results = {predictions[i]["verdict"] for i in ids}
        return {"kind": kind, "name": f"{_number(len(ids)).capitalize()} of the {total}", "of": total,
                "cases": [_case(predictions[i]) for i in ids], "note": None,
                **({"result": results.pop()} if len(results) == 1 else {})}

    _check(kind in ("pie", "one_side") and specs, "Give a pie, one side or cases.")
    if specs[0]["kind"] == "predictions":
        ids = {i for s in specs for i in s["marks"]}
        _check(kind == "pie" and all(s["kind"] == "predictions" for s in specs)
               and ids == set(row["_facts"]["all_predictions"]), "Show all three prediction results.")
        slices = []
        for key, words in _PREDICTIONS.items():
            n = sum(predictions[i]["verdict"] == key for i in ids)
            slices.append(dict(key=key, n=n, words=f"{'time' if n == 1 else 'times'} {words}", quotes=[], examples=False))
        seen = sum(predictions[i].get("blind") is not True for i in ids)
        note = None
        if seen:
            how_many = f"All {seen}" if seen == len(ids) else f"{seen} of the {len(ids)}"
            note = f"{how_many} {'was' if seen == 1 else 'were'} put into words by a session that had already seen what you chose."
        name = "How self-learn's predictions came out"
        reading = None
    else:
        of = exhibit["of"]
        _check(of in row["rests_on"], f"Unknown conclusion in an exhibit: {of}.")
        basis = row["rests_on"][of]
        name, note = basis["title"], None
        _check(not voice.ID.search(name), "A title would show an id.")
        reading = _reading(row, exhibit, pending=pending)
        slices = []
        for spec in specs:
            rule = _base(spec)
            _check(spec["kind"] == "moments" and rule["of"] == of, "Use the same conclusion for both sides.")
            key = rule["side"]
            n = len(spec["marks"])
            quotes = sorted((row["_facts"]["quotes"][i] for i in spec["ids"]), key=lambda q: q["at"], reverse=True)
            phrase = basis["acted_on" if key == "for" else "acted_against"]
            _check(not voice.ID.search(phrase or ""), "A phrase would show an id.")
            words = (f"{'time' if n == 1 else 'times'} you {phrase}" if phrase else
                     f"{'moment' if n == 1 else 'moments'} {key} this")
            if kind == "one_side":
                other = "against" if key == "for" else "for"
                _check(len(specs) == 1 and n and not basis["sides"][other], "The other side is not empty.")
                words = (f"All {n} moments speak" if n > 1 else "One moment speaks") + f" {key} this. None speaks {other} it."
                return dict(kind=kind, name=name, words=words, quotes=quotes, examples=len(quotes) < n,
                            of=n, reading=reading, note=note)
            slices.append(dict(key=key, n=n, words=words, quotes=quotes, examples=len(quotes) < n))
        _check(len(slices) == 2 and {s["key"] for s in slices} == SIDES.keys(), "Show both sides.")
        _check(not set(specs[0]["marks"]).intersection(specs[1]["marks"]), "A moment cannot count on both sides.")
    _check(all(s["n"] for s in slices) and sum(s["n"] for s in slices) >= 4,
           "A pie needs at least four rows and no empty side.")
    return dict(kind=kind, name=name, slices=slices, reading=reading, note=note)


def _shown(row: dict, *, pending: bool) -> dict:
    row["filled"] = {}
    shown = {k: row[k] for k in ("id", "version", "at")}
    for key in ("headline", "consequence", "lead"):
        _check(row["text"][key].strip(), f"Missing {key}.")
        shown[key] = _fill(row, row["text"][key], key, pending=pending)
    question = row.get("question")
    settle = question["text"] if question else row["text"].get("settle")
    shown["settle"] = {"text": _fill(row, settle, "settle", pending=pending)} if settle else None
    shown["exhibits"] = [_exhibit(row, e, pending=pending) for e in row["exhibits"]]
    return shown


def compose(row: dict) -> dict:
    """After judgement. Incomplete verdicts cannot turn into a share."""
    result = dict(row)
    for key in row["readings"]:
        _share(row, key)
    result["shown"] = _shown(result, pending=False)
    # During repair the writer resolves bare text or one exhibit at a time.
    _check(result["sets"].keys() <= _used_sets(result), "Remove unused sets from the offer.")
    del result["_facts"]
    return result


def rows_for_check(stock: Stock, row: dict) -> str:
    """Include every side and result, independent of the offer's selections."""
    evidence = {}
    for i in row["rests_on"]:
        entry = stock.entries[i]
        evidence[i] = {k: entry.get(k) for k in ("title", "because", "limits", "container")}
        for side in SIDES:
            evidence[i][side] = {m: {k: stock.moments[m].get(k) for k in ("quote", "picked", "situation", "shows")}
                                 | {"day": _day(stock.moments[m])} for m in select(stock, dict(of=i, side=side))}
        evidence[i]["decisions"] = {d: {k: stock.decisions[d].get(k) for k in ("actor", "result", "about", "decided")}
                                    | {"day": _day(stock.decisions[d])} | _judgments(stock.decisions[d])
                                    for d in select(stock, dict(of=i))}
    picked, predictions = {}, {}
    for key, s in row["sets"].items():
        if s["rule"].get("chosen"):
            picked[key] = f"{len(s['ids'])} of {len(s['marks'])}, picked by the writer"
        if s["kind"] == "predictions":
            for i in s["marks"]:
                p = stock.predictions[i]
                predictions[i] = [_day(p), p["verdict"], p.get("blind") is True]
    cases = {}
    for exhibit in row["exhibits"]:
        if exhibit["kind"] == "cases":
            spec = row["sets"][exhibit["sets"][0]]
            for i in exhibit.get("ids", spec["ids"]):
                p = stock.predictions[i]
                cases[i] = {k: p.get(k) for k in ("topic", "situation", "guessed", "did")}
                cases[i]["outcome"] = {k: p["outcome"][k] for k in ("kind", "text")}
    closed = []
    history = getattr(stock, "book", Book())
    for old in history.findings.values():
        if history.closed(old) and set(old["rests_on"]).intersection(evidence):
            closed.append([old["shown"]["headline"], old["issue"], history.closed(old)])
    return _json(dict(evidence=evidence, predictions=predictions, cases=cases, picked=picked, closed=closed,
                      ranks=row["ranks"], sets={k: s["ids"] for k, s in row["sets"].items()},
                      readings=row["readings"], templates=row["text"], filled=row.get("filled"), shown=row.get("shown")))


def _used_sets(row: dict) -> set[str]:
    used = {k for exhibit in row["exhibits"] for k in exhibit["sets"]}
    used.update(r["set"] for r in row["readings"].values())
    for slot in row["filled"]:
        kind, key = slot[1:-1].split(":", 1)
        if kind in ("count", "first", "last"):
            used.add(key)
        elif kind == "quote":
            used.update(k for k, spec in row["sets"].items() if spec["kind"] == "moments" and key in spec["ids"])
    return used


def _resolve(stock: Stock, offer: dict) -> dict:
    now = chrono.now_iso()
    row = {k: offer[k] for k in ("issue", "text", "exhibits")}
    row.update(op="finding", id=offer.get("id", "find-" + uuid.uuid4().hex[:8]),
               version=offer.get("version", 1), at=offer.get("at", now), first_at=offer.get("first_at", now),
               run=offer.get("run"), readings=offer.get("readings", {}), question=None)
    _check(isinstance(row["issue"], str) and row["issue"].strip() and isinstance(row["exhibits"], list)
           and row["exhibits"], "Give the point of the finding and show its evidence.")
    _check(ID_RE.fullmatch(row["id"]) and type(row["version"]) is int and row["version"] > 0, "Invalid finding.")
    sets = row["sets"] = {k: _set(stock, v) for k, v in offer["sets"].items()}
    ranks = row["ranks"] = {k: _rank(stock, v) for k, v in offer.get("ranks", {}).items()}
    _check(all(r["subject"] in r["values"] for r in ranks.values()), "Rank a conclusion or perspective.")
    ids = set(offer.get("rests_on") or [])
    ids.update(r["subject"] for r in ranks.values())
    ids.update(of for spec in sets.values() if (of := _base(spec).get("of")))
    for part, text in row["text"].items():
        for slot, key in _SLOT.findall(text or ""):
            if slot in ("title", "reason", "limits"):
                _check(key in stock.entries and key not in stock.held, f"A conclusion is missing or held for the {slot} in the {part}: {key}.")
                ids.add(key)
    if q := offer.get("question"):
        matches = [u for u in stock.questions if u["key"] == q["key"] and u["text"] == q["text"]]
        _check(len(matches) == 1, "That question has changed.")
        row["question"] = matches[0]
        ids.update(matches[0]["beliefs"])
    _check(ids <= stock.entries.keys() and not ids.intersection(stock.held), "A conclusion is missing or held.")
    for i in ids:
        for side in SIDES.values():
            _check(set(stock.entries[i].get(side) or []) <= stock.moments.keys(), "Missing moment on this conclusion.")
    row["rests_on"] = _basis(stock, ids)
    row["inputs"] = _digest([sets, ranks, row["rests_on"], row["question"]])
    members = _members(row)
    today = moments.local_day(now)
    _check(today and any(0 <= chrono.calendar_days(day, today) < 30 for kind, i in members
                         if (day := moments.local_day(getattr(stock, kind)[i].get("at")))),
           "No row in the last 30 days.")
    history = getattr(stock, "book", Book())
    for old in history.findings.values():
        if history.closed(old) in ("settled", "put_away") and ids == old["rests_on"].keys():
            _check(_has_new_row(stock, members, old), "Already settled or put away without new rows.")
    for reading in row["readings"].values():
        _check(reading["set"] in sets, f"Unknown set for a reading: {reading['set']}.")
        spec = sets[reading["set"]]
        _check(spec["kind"] == "moments" and not spec["rule"].get("chosen"), "Judge a complete side.")
        _check(all(n["id"] in spec["marks"] for n in reading.get("named", [])), "Unknown named row.")
        _check(not re.search('[{}"“”]', reading["text"]) and not voice.ID.search(reading["text"]), "Invalid reading.")
    row["_facts"] = dict(_facts(stock, sets), all_predictions=list(stock.predictions),
                         stored={i: {slot: stock.entries[i].get(k) for slot, k in _STORED.items()} for i in ids})
    row["shown"] = _shown(row, pending=True)
    _check(len(rows_for_check(stock, row)) <= MAX_CHECK, "More than 40,000 characters to check.")
    del row["shown"]
    return row


def resolve(stock: Stock, offer: dict) -> tuple[dict | None, list[str]]:
    """Refuse a bad offer without losing other offers in the same reply."""
    try:
        return _resolve(stock, offer), []
    except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        return None, [f"Cannot resolve this finding: {exc}"]


def _marks(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(mark, str) for mark in value.values())


def _judged(row: dict, reading: dict) -> bool:
    """Whether a stored reading is about a set of moments that the row has, with
    each vote and each named event on one of them: a renewal goes by these."""
    spec = row["sets"][reading["set"]]
    votes = [reading.get(k, []) for k in ("yes", "no", "unclear")]
    named = reading.get("named", [])
    if spec["kind"] != "moments" or not isinstance(reading["text"], str) or not all(isinstance(v, list) for v in (*votes, named)):
        return False
    cast = [i for v in votes for i in v]
    return (len(set(cast)) == len(cast) and set(cast) <= spec["marks"].keys()
            and all(n["id"] in spec["marks"] and isinstance(n["words"], str) and isinstance(n.get("holds", True), bool) for n in named))


def _as_defined(row: dict) -> bool:
    """Whether each stored exhibit shows what the row's own frozen sets hold: the
    same kinds in the same order, and for moments the sides and how many there
    are. Nothing is looked up as it is today: a finding shows what was checked."""
    shown = row["shown"]["exhibits"]
    if not isinstance(row["exhibits"], list) or not row["exhibits"] or len(row["exhibits"]) != len(shown):
        return False
    for given, e in zip(row["exhibits"], shown, strict=True):
        if e["kind"] != given["kind"] or not names_sets(given):
            return False
        specs = [row["sets"][k] for k in given["sets"]]
        if e["kind"] == "cases" or specs[0]["kind"] == "predictions":
            whole = {i for s in specs for i in s["marks"]}
            if e["kind"] == "cases":
                ids = given.get("ids", specs[0]["ids"])
                if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(set(ids)) < len(ids) or not set(ids) <= set(specs[0]["ids"]):
                    return False
            if e["kind"] == "cases" and (e["of"] != len(whole) or len(e["cases"]) != len(given.get("ids", specs[0]["ids"]))):
                return False
            if e["kind"] == "pie" and (sorted(s["key"] for s in e["slices"]) != sorted(_PREDICTIONS) or sum(s["n"] for s in e["slices"]) != len(whole)):
                return False
            continue
        held = [(_base(s)["side"], len(s["marks"]), len(s["ids"])) for s in specs]
        if e["kind"] == "pie":
            if len(held) != 2 or [(s["key"], s["n"], len(s["quotes"])) for s in e["slices"]] != held:
                return False
            if any(s["examples"] is not (len(s["quotes"]) < s["n"]) for s in e["slices"]):
                return False
        else:
            (_side, n, quotes), = held
            if (e["of"], len(e["quotes"]), e["examples"]) != (n, quotes, quotes < n) or re.findall(r"\d+", e["words"]) != [str(n)] * (n > 1):
                return False
    return True


def _sound(row: dict) -> bool:
    """Reject unsupported rows before choosing the highest version. The
    digest can be valid even if a newer writer knows more rules than we do."""
    try:
        if not all(isinstance(row[k], dict) for k in ("rests_on", "sets", "ranks", "text", "readings")) or not _marks(row["filled"]):
            return False
        for spec in row["sets"].values():
            if (spec["kind"] not in KINDS or not isinstance(spec["rule"], dict) or not _marks(spec["marks"])
                    or not isinstance(spec["ids"], list) or not set(spec["ids"]) <= spec["marks"].keys()):
                return False
            _selection(spec)
        for basis in row["rests_on"].values():
            sides = basis.get("sides", {})
            if (not isinstance(basis["mark"], str) or not _marks(basis.get("decisions", {}))
                    or not isinstance(sides, dict) or not sides.keys() <= SIDES.keys()
                    or not all(_marks(side) for side in sides.values())):
                return False
        for rank in row["ranks"].values():
            _rank_rule(rank)
            if (not isinstance(rank["values"], dict) or rank["subject"] not in rank["values"]
                    or not all(type(n) is int and n >= 0 for n in rank["values"].values())):
                return False
        text = row["text"]
        if not all(isinstance(text[k], str) and text[k].strip() for k in ("headline", "consequence", "lead")) or not isinstance(
                text.get("settle"), (str, type(None))):
            return False
        q = row.get("question")
        if q is not None and not all(isinstance(q[k], str) and q[k] for k in ("key", "text")):
            return False
        shown = row["shown"]
        settle = shown["settle"]
        return ((settle is None or isinstance(settle["text"], str))
                and type(row["version"]) is int and row["version"] > 0
                and isinstance(row["first_at"], str) and bool(chrono.to_dt(row["first_at"]))
                and all(shown[k] == row[k] for k in ("id", "at", "version"))
                and all(isinstance(shown[k], str) for k in ("headline", "consequence", "lead"))
                and isinstance(shown["exhibits"], list) and isinstance(row["issue"], str)
                and all(isinstance(e, dict) and e.get("kind") in ("pie", "one_side", "cases") for e in shown["exhibits"])
                and _as_defined(row) and all(_judged(row, r) for r in row["readings"].values())
                and row["inputs"] == _digest([row["sets"], row["ranks"], row["rests_on"], row.get("question")]))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def readable(row: dict) -> bool:
    """Whether the page would open *row* once it is stored: the reader's own check, on what it would read back."""
    return _sound(json.loads(_json(row)))


# ------------------------------------------------------- lifetime and places

PLACES = 4


def _age(at: str, now: str) -> int:
    stamp = chrono.to_dt(now)
    assert stamp is not None
    return chrono.age_days(chrono.to_dt(at), stamp)


def protected(thread: Thread | None, now: str | None = None) -> bool:
    return bool(thread and (thread.draft_open or
                            (thread.last_said and _age(thread.last_said, now or chrono.now_iso()) < 14)))


def ended(row: dict, why: str, detail: str | None = None) -> dict:
    return dict(op="ended", id=row["id"], version=row["version"], end="fend-" + uuid.uuid4().hex[:8],
                at=chrono.now_iso(), why=why, by="you" if why == "put_away" else "self-learn", detail=detail)


def _what_changed(fresh: Stock, row: dict, gone: list[str], altered: list[str], added: list[str]) -> str | None:
    since = moments.day_words(row["at"])
    if gone:
        if any(i in row["rests_on"] for i in gone):
            what = "A conclusion or perspective has changed or ended"
        elif any(i.startswith("case-") for i in gone):
            what = "A decision or its result has changed"
        elif any(i in s["marks"] for i in gone for s in row["sets"].values() if s["kind"] == "predictions"):
            what = "A prediction or its outcome has changed"
        else:
            what = "A moment has changed or come off this conclusion"
    elif altered:
        rested = [i for i in altered if i in row["rests_on"]]
        if any(_today(fresh, i) != i and i in getattr(fresh, "joined", ()) for i in rested):
            what = "A conclusion or perspective was brought together with another"
        elif rested:
            what = "A conclusion or perspective is worded differently"
        elif any(i in fresh.decisions for i in altered):
            what = "What is recorded of a decision made from this conclusion has changed"
        elif any(i in s["marks"] for i in altered for s in row["sets"].values() if s["kind"] == "predictions"):
            what = "What is recorded of a prediction has changed"
        else:
            what = "A moment is recorded differently"
    elif added:
        if any(k in row["ranks"] for k in added):
            what = "The comparison has changed"
        elif any(i in row["rests_on"] for i in added):
            what = "What is stored with a conclusion is worded differently"
        elif any(i in fresh.decisions and i in basis.get("decisions", {})
                 for i in added for basis in row["rests_on"].values()):
            what = "What is recorded of a decision made from this conclusion has changed"
        else:
            what = "Self-learn has more evidence"
    else:
        return None
    return f"{what} since {since}."


def renewal(fresh: Stock, old: dict, new: dict) -> dict:
    """*new*, the version that takes the place of *old*, with a line for the
    page when it does not read the same: what changed, and that this is not the
    text they may have read."""
    def printed(row: dict) -> dict:
        return {k: v for k, v in row["shown"].items() if k not in ("version", "at")}

    if printed(old) == printed(new):
        return {**new, "news": old["news"]} if isinstance(old.get("news"), str) else new
    what = _what_changed(fresh, old, *sort_changes(fresh, old))
    return {**new, "news": f"{what} This finding was brought up to date on {moments.day_words(new['at'])}."} if what else new


@dataclass
class Place:
    row: dict
    thread: Thread | None
    state: str
    on_page: bool
    talking: bool
    changed: str | None
    came_of: str | None
    ended_at: str | None
    left_day: str | None = None


def _loss_time(fresh: Stock, row: dict, gone: list[str]) -> tuple[str | None, str | None]:
    """A moment's own date does not date a side change. Use only known
    later events. A day without a time helps order history but is not a timestamp."""
    stamps = []
    days = []
    written = chrono.to_dt(row["at"])
    if not written:
        return None, None
    for key in gone:
        stamp = getattr(fresh, "lapsed", {}).get(key)
        if key in fresh.decisions:
            stamp = (fresh.decisions[key].get("answer") or {}).get("at")
        elif key in fresh.predictions and any(
            s["kind"] == "predictions" and key in s["marks"] and _mark("predictions", fresh.predictions[key]) != s["marks"][key]
            for s in row["sets"].values()
        ):
            stamp = (fresh.predictions[key].get("outcome") or {}).get("at")
        if isinstance(stamp, str) and (time := chrono.to_dt(stamp)):
            if len(stamp) == 10 and stamp >= row["at"][:10]:
                days.append(stamp)
            elif time >= written:
                stamps.append(time)
    if len(stamps) + len(days) != len(gone):
        return None, None
    if days:
        return None, min(days + [t.astimezone(timezone.utc).date().isoformat() for t in stamps])
    return chrono.now_iso(min(stamps).astimezone(timezone.utc)), None


def _place(history: Book, fresh: Stock, row: dict, now: str) -> Place:
    key = row["id"]
    end = history.ends.get(key, {})
    thread = history.threads.get(key)
    talking = protected(thread, now)
    gone, altered, added = sort_changes(fresh, row)
    news = row.get("news")
    changed = _what_changed(fresh, row, gone, altered, added) or (news if isinstance(news, str) else None)
    when = end.get("at")
    left_day = None
    came = None
    if end.get("why") == "put_away":
        state, on_page = "put_away", False
        came = f"You put this away on {moments.day_words(when)}."
    elif applied := history.settlement(row):
        state = "settled"
        at = applied["at"]
        last = history.runs[-1]["at"] if history.runs else ""
        on_page = at > last and not (end.get("why") == "settled" and end["at"] >= at)
        if on_page:
            when = None
        elif end.get("why") != "settled" or end["at"] < at:
            when = next((r["at"] for r in history.runs if r["at"] >= at), None)
        came = f"On {moments.day_words(at)} you applied a change from the conversation about this."
    elif talking:
        state, on_page = "standing", True
        if end.get("why") == "evidence":
            changed = "Self-learn could no longer confirm this finding at the last check."
    elif end.get("why") == "made_way":
        state, on_page = "made_way", False
        came = "This made way for another finding."
    elif gone or end.get("why") == "evidence":
        state, on_page = "withdrawn", False
        if gone and not when:
            when, left_day = _loss_time(fresh, row, gone)
        came = changed if gone else "Self-learn could no longer confirm this finding at the last check."
    else:
        state, on_page = "standing", True
    return Place(row, thread, state, on_page, talking, changed, came, when, left_day)


def places(history: Book, fresh: Stock) -> dict[str, Place]:
    """In page order followed by history. Returning to a full page never
    expels one of the four, even if the returning thread is still active."""
    now = chrono.now_iso()
    candidates = [_place(history, fresh, row, now) for row in history.findings.values()]

    def priority(p: Place) -> tuple:
        key = p.row["id"]
        returning = key in history.returned or key in history.ends
        return (not p.on_page, returning, not (p.talking or p.state == "settled"), p.row["first_at"])

    ordered = sorted(candidates, key=priority)
    for p in ordered[PLACES:]:
        if p.on_page:
            p.on_page = False
            p.came_of = "The page is full. You can still read this finding here."
            p.ended_at = history.returned.get(p.row["id"], p.ended_at)
    return {p.row["id"]: p for p in ordered}


def make_way(history: Book, fresh: Stock, count: int) -> list[dict]:
    """End only as many old findings as accepted newcomers need. Settled
    findings go to history with the run itself. The writer caps admissions
    at the free places plus the number actually making way."""
    standing = [p for p in places(history, fresh).values() if p.on_page and p.state == "standing"]
    need = max(0, min(count, PLACES) + len(standing) - PLACES)
    now = chrono.now_iso()
    eligible = sorted((p.row for p in standing if not p.talking and _age(p.row["first_at"], now) >= 14),
                      key=lambda r: r["first_at"])
    return [ended(row, "made_way") for row in eligible[:need]]


def _exhibits(row: dict) -> list[dict]:
    """As stored, but for a reading that names another side than the moments it
    was judged on: a damaged row says nothing of sides, and nothing untrue."""
    out = []
    for n, e in enumerate(row["shown"]["exhibits"]):
        reading = e.get("reading")
        if isinstance(reading, dict) and "side" in reading:
            try:
                true = _base(row["sets"][row["readings"][row["exhibits"][n]["reading"]]["set"]])["side"]
            except (KeyError, TypeError, IndexError, ValueError):
                true = None
            if reading["side"] != true:
                e = {**e, "reading": {k: v for k, v in reading.items() if k != "side"}}
        out.append(e)
    return out


def _open(p: Place, fresh: Stock) -> dict:
    thread, row = p.thread, p.row
    settle = row["shown"].get("settle")
    if settle:
        status = None
        if q := row.get("question"):
            pair = q["key"], q["text"]
            if any((u["key"], u["text"]) == pair for u in fresh.questions):
                status = "open"
            elif pair in getattr(fresh, "answered", set()) or (
                thread and thread.settled and q["key"] in thread.settled["answered"]
            ):
                status = "answered"
            else:
                status = "changed"
        settle = dict(settle, question=status)
    conversation = (dict(id=thread.disc, version=thread.version, draft_open=thread.draft_open,
                         last_said=thread.last_said) if thread else None)
    return dict(row["shown"], exhibits=_exhibits(row), state=p.state, settle=settle, on_page=p.on_page, changed=p.changed,
                came_of=p.came_of, conversation=conversation, can=dict(put_away=p.on_page, back=p.state == "put_away"))


_REASONS = {
    "no_model": "The model was unavailable.",
    "earlier_step": "An earlier step in learning about you did not finish.",
    "call_limit": "Self-learn reached the limit on calls to the model.",
}


def _failure(home: Path, last: str | None) -> str | None:
    try:
        cached = json.loads((cache_dir(home.resolve()) / "findings-state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cached = {}
    latest = chrono.to_dt(last)
    job = model_page._state(home)
    for problem in (cached, job):
        if not isinstance(problem, dict):
            continue
        reason = problem.get("reason") or problem.get("problem")
        if not reason or reason == "write_limit":
            continue
        stamp = problem.get("at") or problem.get("attempt")
        if isinstance(stamp, (float, int)):
            try:
                stamp = chrono.now_iso(datetime.fromtimestamp(stamp, timezone.utc))
            except (OSError, OverflowError, ValueError):
                stamp = None
        date_at = chrono.to_dt(stamp)
        if date_at and latest and date_at < latest:
            continue
        when = f" on {moments.day_words(stamp)}" if date_at else ""
        if problem is cached and isinstance(problem.get("problem"), str) and problem["problem"].strip():
            why = problem["problem"]
        else:
            why = _REASONS.get(str(reason), "An earlier step in learning about you failed." if problem is job
                               else "Self-learn could not confirm the evidence.")
        return f"Self-learn could not write or check findings{when}. {why}"
    return None


def page(home: Path, open_id: str | None = None) -> dict:
    from . import job

    fresh = stock(home)
    history = getattr(fresh, "book", None) or book(home)
    all_places = places(history, fresh)
    last = history.runs[-1]["at"] if history.runs else None
    notice = _failure(home, last)
    heads = [{k: p.row["shown"][k] for k in ("id", "version", "at", "headline")}
             | dict(state=p.state, talking=p.talking) for p in all_places.values() if p.on_page]
    if open_id is None and heads:
        open_id = heads[0]["id"]
    opened = _open(all_places[open_id], fresh) if open_id in all_places else None
    state, message = "ok", None
    if not job.enabled(home):
        state, message = "off", "Learning about you is switched off, so self-learn writes no findings."
        heads, opened = [], None
    elif not heads and not opened:
        if notice:
            state, message = "failed", notice
        elif not all_places and last and history.runs[-1].get("kept") == 0:
            state, message = "nothing", f"Self-learn looked on {moments.day_words(last)} and found nothing worth telling you."
        elif all_places or last:
            state, message = "nothing", "No finding is on the page now."
        else:
            state, message = "waiting", (
                "Self-learn has not written any findings yet." if settings.resolve_int(home, "user_model.findings_runs_per_week") else
                "Writing findings is switched off: the setting “Times new findings are written in a week” is 0.")
    answer: dict = dict(version=1, state=state, message=message, notice=notice if state == "ok" else None,
                        last_run=last, findings=heads, open=opened)
    if state == "nothing" and all_places:
        answer["has_earlier"] = True
    return answer


def earlier(home: Path, before: str | None = None, limit: int = 10) -> dict:
    fresh = stock(home)
    history = getattr(fresh, "book", None) or book(home)
    positions = places(history, fresh)
    rows = [{k: p.row["shown"][k] for k in ("id", "at", "headline")}
            | dict(ended_at=p.ended_at, state=p.state, came_of=p.came_of,
                   talked=bool(p.thread and p.thread.last_said))
            for p in positions.values() if not p.on_page]

    # The previous page's last row may have come back since then.
    def cursor(row: dict) -> str:
        return (row["ended_at"] or positions[row["id"]].left_day or row["at"]) + "/" + row["id"]

    rows.sort(key=cursor, reverse=True)
    if before:
        rows = [r for r in rows if cursor(r) < before]
    return dict(version=1, state="ok", rows=rows[:limit], next=cursor(rows[limit - 1]) if len(rows) > limit else None)


def _move(home: Path, finding_id: str, *, restore: bool) -> dict:
    from . import job

    model_page._person_only()
    reply = {}

    def make(history: Book, fresh: Stock) -> list[dict]:
        p = places(history, fresh).get(finding_id)
        if p is None:
            raise model_page.PageError("Self-learn could not find this finding.")
        on_page = False
        if restore:
            if p.state != "put_away":
                raise model_page.PageError("You have not put this finding away.")
            row = dict(op="back", id=finding_id, end=history.ends[finding_id]["end"], at=chrono.now_iso(), by="you")
            history.record_end(row)
            returned = places(history, fresh)[finding_id]
            on_page = returned.on_page
            message = "The finding is back on the page." if on_page else returned.came_of
            if not job.enabled(home):  # the page shows none
                message = ("The finding is no longer put away. Learning about you is switched off, so self-learn will show it "
                           + ("again" if on_page else "among your earlier findings") + " once learning is on.")
                on_page = False
        else:
            if not p.on_page:
                raise model_page.PageError("This finding is already off the page.")
            row = ended(p.row, "put_away")
            message = "You put this finding away."
        reply.update(id=finding_id, on_page=on_page, message=message)
        return [row]

    commit(home, make, subject="Bring a finding back" if restore else "Put a finding away")
    return reply


def put_away(home: Path, finding_id: str) -> dict:
    return _move(home, finding_id, restore=False)


def back(home: Path, finding_id: str) -> dict:
    return _move(home, finding_id, restore=True)
