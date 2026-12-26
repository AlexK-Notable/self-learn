"""A made-up ``user-model`` read as full as the real one can be, for the pages
behind the findings (``/you/model/…``): both sides of every conclusion with its
phrases, decisions with what became of them, predictions with their cases, and
the perspectives with what goes with them. Everything here is invented."""

from __future__ import annotations

import you_fixture

TOPICS = ("the shed roof", "labels on the seed tins", "the watering timer", "a second compost heap", "the greenhouse door")

#: One word wider than any page.
PATH = "/garden" * 60


def _moment(n: int, quote: str | None, situation: str, **more) -> dict:
    return {"id": f"mo-{n:08x}", "at": f"2026-{8 + n % 4:02d}-{1 + n % 27:02d}T10:{n % 60:02d}:00Z", "project": "allotment",
            "quote": quote, "picked": None, "situation": situation, "shows": "how they weigh it", "mood": "plain",
            "conversation": f"talk-{n // 2}", **more}


def _side(phrase: str, n: int, start: int, long: bool) -> dict:
    said = "plant them out, the rain is coming. " * (10 if long else 1) + PATH * long
    where = "Half the row was in the ground and the rest stood in trays. " * (8 if long else 1) + PATH * long
    rows = [_moment(start + i, said.strip(), where.strip()) for i in range(n)]
    return {"phrase": phrase, "conversations": (n + 1) // 2, "moments": rows}


def _decision(n: int, long: bool) -> dict:
    result = ("stood", "not known", "reversed")[n % 3]
    lesson = "Water the seedlings before the sun is on them" + ", and again after lunch" * (4 if long else 0)
    answer = {"stood": {"at": "2026-12-06T12:00:00Z", "by": "overseer", "result": "stood", "text": "The self-learn overseer upheld the decision."},
              "reversed": {"at": "2026-12-06T12:00:00Z", "by": "overseer", "result": "reversed", "text": "The self-learn overseer reversed the decision."}}
    return {"case": f"case-{n:08x}", "date": f"2026-12-{1 + n % 24:02d}", "actor": "steward", "result": result,
            "about": lesson, "decided": f"put the lesson “{lesson}” into a hook", "answer": answer.get(result),
            "came_of": {"kind": "kept", "text": "Nothing changed: it was one dry week.", "conclusions": []} if result == "reversed" else None}


def _fill(b: dict, *, hold: int, opposite: int, used: int, start: int, long: bool = False) -> None:
    tail = ", even when the ground was cold and the other half of the bed had been sown a week before" if long else ""
    b["acted_on"] = _side(f"saw to {TOPICS[start % 5]} the same morning{tail}", hold, start, long)
    b["acted_against"] = _side(f"left {TOPICS[start % 5]} for a drier day{tail}", opposite, start + 500, long)
    rows = [_decision(start + i, long) for i in range(used)]
    b["used"] = {"count": used, **{k: sum(r["result"] == r2 for r in rows) for k, r2 in
                                   (("stood", "stood"), ("reversed", "reversed"), ("unknown", "not known"))},
                 "recent": rows[:5], "decisions": rows}
    if long:
        b["title"] = (b["title"].rstrip(".") + ", also when it costs an evening more than you had meant to give to it at first,"
                      " and the garden is wet as well.")[:160]
        b["limits"] = ("Except " + "when the frost is near and the pots are still outside, " * 10)[:498] + "."
        b["because"] = "You said so while the beds were being laid out, and again when they were dug over. " * 6


def _guess(n: int, verdict: str, long: bool) -> dict:
    again = 3 if long else 1
    return {"moment": f"mo-{0x900 + n:08x}", "at": f"2026-12-{1 + n % 24:02d}T03:30:00Z", "verdict": verdict,
            "topic": f"{TOPICS[n % 5]}, number {n}", "situation": f"Case {n}: there were two ways to mend it. " * (6 * again),
            "guessed": "You would keep the old one and mend it. " * (2 * again), "did": "You took it down and built it anew. " * (2 * again),
            "why": "It missed that you had been meaning to for a year. " * (2 * again), "quote": "take it down.", "picked": None, "blind": False,
            "from": [{"id": "um-a101", "title": you_fixture.PRINCIPLES[0]["title"]}], "from_known": True, "from_inferred": False,
            "outcome": {"kind": "kept", "at": "2026-12-08T10:00:00Z", "text": "Self-learn has learned this since. " * (5 * again), "conclusions": [],
                        "learned_from": [], "question": None, "case": None}}


def full(*, perspectives: bool = True, long: bool = False) -> dict:
    """The whole read. With *long*, every text at the most it can be."""
    d = you_fixture.user_model()
    entries = [*d["principles"], *(b for g in d["groups"] for b in g["items"])]
    grown = d["groups"][0]["items"]
    for n in range(9):  # one subject longer than a page of its own
        more = {**grown[1], "id": f"um-b3{n:02d}", "title": f"You like {TOPICS[n % 5]} seen to before June, part {n + 1}."}
        grown.append(more)
        entries.append(more)
    if long:
        for n in range(6):  # and more perspectives than there are today
            d["principles"].append({**d["principles"][0], "id": f"um-a2{n:02d}", "title": f"You oil the hinge of gate number {n + 7} in May."})
            entries.append(d["principles"][-1])
    for n, b in enumerate(entries):
        _fill(b, hold=3 + n % 9 + 6 * long, opposite=(n * 2) % 5 + 6 * long, used=(n * 5) % 7 + 18 * long, start=20 * n, long=long)
    d["foresight"] = {"total": 28, "same": 13, "partly": 6, "different": 9, "waiting": 0, "by_week": []}
    d["foresight"]["all"] = [_guess(n, "same" if n < 13 else "partly" if n < 19 else "different", long) for n in range(28)]
    d["foresight"]["recent"] = d["foresight"]["all"][:10]
    for n, u in enumerate(d["unsure"]):
        u["id"] = f"ask-{n:08x}"
    d["unsure"] += [{"id": f"ask-{n:08x}", "beliefs": [], "text": f"You once kept {t} and once gave it away. "
                     + "Both times you were sure of it. " * (12 if long else 1) + "What made the difference"
                     + ", between the year you kept it and the year you did not" * (3 if long else 0) + "?",
                     "moments": [_moment(700 + n + i, "keep it. " * (30 if long else 1), "A tidy-up.") for i in range(4)]}
                    for n, t in enumerate(TOPICS * (3 if long else 1), 2)]
    if long:
        d["portrait"]["paragraphs"] = [paragraph(n) for n in range(8)]
        d["yours"] = [{**d["yours"][n % 2], "id": f"um-c4{n:02d}", "title": f"{n}: " + "I water in the morning. " * 6,
                       # What they wrote is kept whole here when it is longer than a title.
                       "because": "You wrote this on your page. In full: " + "I water in the morning. " * (160 if n == 0 else 1)} for n in range(25)]
        d["dropped"] = [{**d["dropped"][n % 2], "id": f"um-d5{n:02d}", "dropped_because": "It rested on one wet week. " * 15} for n in range(30)]
        for t in d["talk"]:
            t["answer"] = "It was clear from what you said in the autumn.\n\n" * 40
        d["argued"] = [argued(long=True), {**argued(long=True), "id": "chal-0a1b2c3e"}]
        d["talk"][0]["question"] = "Why do I water in the morning? " * 110
        for b in entries:
            b["draft_hold"] = {"held": True}
            b["predictions"] = {"right": [{**{k: g[k] for k in ("moment", "topic", "situation", "at")}, "verdict": "same"} for g in d["foresight"]["all"][:9]], "missed": []}
        d["discussions"] = [{"id": f"disc-{n:08x}", "about": {"kind": "entry", "ref": "um-a101", "text": "You would rather water at dawn. " * 5},
                             "at": f"2026-12-{1 + n:02d}T10:00:00Z", "state": ("draft", "talk", "applied")[n % 3]} for n in range(20)]
    if perspectives:
        ids = [b["id"] for g in d["groups"] for b in g["items"]]
        say = "Both are about the beds by the shed" + (", which is what you said about the beds in the spring" * 3 if long else "") + "."
        ties = [{"id": i, "by": "self-learn", "at": "2026-12-08T04:00:00Z", "sentence": say, "note": None} for i in ids]
        d["perspectives"] = [{"id": p["id"], "supports": [], "limits": [], "stretches": []} for p in d["principles"]]
        d["perspectives"][0].update(supports=[{**t, "counts_against": 0} for t in ties[:10]],
                                    limits=[{**ties[10], "said": False}], stretches=[{**ties[11], "counts_against": 1}])
        d["perspectives"][1].update(supports=[{**t, "counts_against": 0} for t in ties[12:14]])
        d["unplaced"] = [{"id": i, "reason": "alone", "text": "Self-learn found no perspective that this belongs under. They are about the weather.", "under": None} for i in ids[14:-1]]
        d["tie_notices"], d["placing"] = [], {}
    else:
        d["perspectives"], d["unplaced"], d["tie_notices"], d["placing"] = None, [], [], None
    return d


def paragraph(n: int) -> str:
    """One of the longest there are."""
    return f"{n}. " + ("You count the swifts at dusk and chalk the sum on the gate. " * 17).strip()


def argued(*, long: bool = False) -> dict:
    again = 8 if long else 1
    return {"id": "chal-0a1b2c3d", "kind": "entry", "since": "2026-12-01", "was": "You sand everything twice. " + paragraph(1) * long,
            "now": "You sand once and oil. " + paragraph(2) * long,
            "new": "um-a101", "limits": None, "why": "Seven pieces since, one pass each. " * again,
            "argument": "Since spring you stop after one pass. " * (6 * again), "for_keeping": "They were all small pieces. " * (3 * again),
            "moments": [_moment(800 + n, "one pass is plenty. " * again, "A shelf.") for n in range(1 + 5 * long)]}


def conclusions(d: dict) -> dict[str, str]:
    """Every conclusion in the read that stands, by id, with its sentence."""
    return {b["id"]: b["title"] for b in [*d["principles"], *(b for g in d["groups"] for b in g["items"]), *d["yours"]]}


def ended(d: dict, entry: str = "um-0a1d") -> dict:
    """Adds one that ended long ago, which the read keeps only in ``past``, with a
    decision and a prediction that went by it."""
    guess = d["foresight"]["all"][0]
    d["past"] = {entry: {
        "id": entry, "title": "You turn the compost every week.", "standing": "replaced", "dropped_because": None,
        "now": {"id": "um-a101", "title": d["principles"][0]["title"], "standing": "unreviewed"}, "changed_by": [
            {"at": "2026-09-03T04:00:00Z", "did": "replaced", "topic": "a cold heap", "text": "Self-learn put this in other words after a cold week."}],
        "predictions": {"right": [{k: guess[k] for k in ("moment", "topic", "situation", "at", "verdict")}], "missed": []},
        "used": {"count": 1, "decisions": [_decision(77, False)]}}}
    guess["from"].append({"id": entry, "title": "You turn the compost every week."})
    return d
