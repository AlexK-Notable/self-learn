"""The job that writes findings: what each session is told, what it costs, and
what may be stored. Every model reply here is made up by the test."""

import json
import os
import re
import time

import pytest

from self_learn import user_model
from self_learn.portrait import call, discuss, findings, findings_write, foresight, job, moments, outcomes, view
from self_learn.portrait.call import CallFailed
from self_learn.portrait.findings_types import Thread
from self_learn.primitives import chrono, locks
from support import make_home

A, B = "um-1a2b", "um-2a3b"
NOW = "2026-12-26T12:00:00Z"
FOR, AGAINST = ["mo-000000f0"], [f"mo-{n:08x}" for n in range(8)]
LATE = "mo-000000aa"
MISS = "mo-000000cc"
ASKED = {"id": "ask-0a0b0c0d", "text": "Is a dry fit worth it on shelves?", "beliefs": [A]}
REAL_ANSWER = call.answer
HEADS = ("You trust the eye.", "You keep the clamps.", "You plane it last.", "You sort the offcuts.", "You mix the glue thin.")


class Killed(BaseException):
    """The run is cut short, as by a restart of the machine."""


class Sessions:
    """Answers each call by what it is for, and keeps what it was sent. A test
    puts a function, or an exception, in the place of an answer."""

    def __init__(self):
        self.sent, self.does = [], {}

    def __call__(self, home, *, task, name, doctrine, prompt, timeout):
        kind = name.split("-")[1]
        self.sent.append((kind, f"{doctrine}\n\n{prompt}"))
        does = self.does.get(kind, getattr(self, kind))
        if isinstance(does, BaseException):
            raise does
        reply = does(prompt)
        return reply if isinstance(reply, str) else json.dumps(reply)

    @property
    def kinds(self):
        return [kind for kind, _prompt in self.sent]

    def prompt(self, kind, n=0):
        return [p for k, p in self.sent if k == kind][n]

    def write(self, prompt):
        return {"findings": [offer()]}

    def rows(self, prompt):
        """The first five moments fit, the next two do not, the rest cannot be told. Every event holds but a flood."""
        def says(i):
            n = int(i[3:], 16)
            return "yes" if n < 5 else "no" if n < 7 else "cannot tell"
        return {"sentences": [
            {"n": int(block.partition(":")[0]), "moments": [{"id": i, "says": says(i)} for i in re.findall(r"^(mo-\w+)", block, re.M)],
             "events": [{"e": int(e), "holds": "flood" not in words} for e, words in re.findall(r"^EVENT (\d+), (.*)$", block, re.M)]}
            for block in prompt.split("SENTENCE ")[1:]]}

    def text(self, prompt, faulty=(), **more):
        return {"findings": [
            {"n": n, "to_them": True, "repeats": None, "worth_reading": True, "why_not": None, "sentences": [
                {"s": int(s), "verdict": "more" if (n, part) in faulty else "holds", "outside": [], "why": "Two rows are otherwise."}
                for s, part in re.findall(r"^(\d+)\. \(([^)]+)\)", block, re.M)], **more}
            for n, block in enumerate(blocks(prompt), 1)]}

    def repair(self, prompt):
        return {"findings": [{"n": n, **json.loads(b.strip().split("\n")[0])} for n, b in enumerate(blocks(prompt), 1)]}


def blocks(prompt):
    return re.split(r"^FINDING \d+$", prompt, flags=re.M)[1:]


def offer(headline="You skip the test fit when a repair is small.", lead=None, **more):
    """Without the decisions where the lead does not count them: a set has to be used."""
    given = {"issue": "Repairs that were waved through.", "question": None, "ranks": {},
            "text": {"headline": headline, "consequence": "The steward still asks for one.",
                     "lead": lead or "In {share:r} you skipped it. The steward went by the old habit in {count:c} decisions that stood.",
                     "settle": None},
            "sets": {"a": {"kind": "moments", "rule": {"of": A, "side": "for"}},
                     "b": {"kind": "moments", "rule": {"of": A, "side": "against"}},
                     "c": {"kind": "decisions", "rule": {"of": A, "result": "stood"}}},
            "readings": {"r": {"set": "b", "text": "you skipped the test fit", "named": []}},
            "exhibits": [{"kind": "pie", "of": A, "sets": ["a", "b"], "reading": "r"}], **more}
    if "{count:c}" not in given["text"]["lead"]:
        given["sets"].pop("c")
    return given


def flooded():
    """Its lead names an event that the judge does not find in the moment."""
    given = offer()
    given["text"]["lead"] += " One came after a flood."
    given["readings"]["r"]["named"] = [{"id": AGAINST[0], "words": "a flood"}]
    return given


class World:
    def __init__(self, home, entry, sessions, threads):
        self.home, self.entry, self.sessions, self.threads = home, entry, sessions, threads

    def night(self, **kw):
        return findings_write.run(self.home, kind="night", **kw)

    def next_night(self, day=None):
        """A day later: the ceiling on calls and the count of nights both start again."""
        self.clock += 86400
        if day:
            self.day = day

    def book(self):
        return findings.book(self.home)

    def one(self):
        row, = self.book().findings.values()
        return row

    def more(self, moment=LATE):
        """One more moment speaks against the conclusion: a finding that rests on it is due for a check."""
        self.entry["against"].append(moment)

    def cache(self, name):
        return json.loads((findings_write.cache_dir(self.home) / name).read_text())

    def write(self, *offers):
        self.sessions.does["write"] = lambda _p: {"findings": list(offers)}

    def put_away(self, row):
        findings.commit(self.home, lambda _b, _s: [findings.ended(row, "put_away")], subject="Put away")


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    entry = {"id": A, "status": "CURRENT", "title": "You want a test fit before the glue.", "because": "You said so.",
             "moments": FOR[:], "against": AGAINST[:], "acted_on": "asked for a test fit", "acted_against": "glued without one"}
    other = {"id": B, "status": "CURRENT", "title": "You sort the offcuts.", "because": "You did.", "moments": ["mo-000000bb"]}
    monkeypatch.setattr(user_model, "show", lambda home: {"containers": {"B": [entry], "F": [other]}})
    monkeypatch.setattr(view, "portrait", lambda home: {"unsure": [ASKED]})
    monkeypatch.setattr(foresight, "rows", lambda home: [{
        "moment": MISS, "at": "2026-12-20T12:00:00Z", "verdict": "different", "topic": "the clamp", "guessed": "You would wait.",
        "did": "You agreed at once.", "situation": "A clamp was loose.",
        "outcome": {"kind": "kept", "at": NOW, "counted": [], "text": "The clamp was for that day."}}])
    moments.append(home, moments.path(home), [
        {"op": "moment", "id": i, "at": f"2026-12-{10 + n:02}T12:00:00Z", "quote": f"Glue shelf {i[-2:]} now.",
         "situation": "A shelf was loose."} for n, i in enumerate([*FOR, *AGAINST, LATE, "mo-000000ab", "mo-000000bb"])],
        subject="Read the moments")
    decisions = [{"case": f"case-{n:08x}", "actor": "steward", "from": [A], "at": f"2026-11-1{n}T12:00:00Z", "result": result,
                  "about": f"glue {n}", "decided": "waited"} for n, result in enumerate(["stood", "reversed", "not known"])]
    monkeypatch.setattr(outcomes, "decisions", lambda home: decisions)
    sessions, threads = Sessions(), {}
    monkeypatch.setattr(findings_write, "answer", sessions)
    monkeypatch.setattr(discuss, "finding_threads", lambda home: dict(threads), raising=False)
    w = World(home, entry, sessions, threads)
    w.clock, w.day = time.time(), NOW
    monkeypatch.setattr(findings_write.time, "time", lambda: w.clock)
    monkeypatch.setattr(chrono, "now_iso", lambda now=None: w.day)
    return w


def test_code_counts_the_verdicts_and_nobody_is_told_the_count_before(world):
    assert world.night()["kept"] == 1
    shown = world.one()["shown"]
    assert shown["lead"].startswith("In five of the eight you skipped it.")
    reading = shown["exhibits"][0]["reading"]
    assert reading["text"] == "In five of the eight you skipped the test fit."
    assert [q["text"] for q in reading["exceptions"]] == ["Glue shelf 05 now.", "Glue shelf 06 now.", "Glue shelf 07 now."]
    assert world.sessions.kinds == ["write", "rows", "text"]
    assert "five of the eight" in world.sessions.prompt("text")
    judged = world.sessions.prompt("rows")
    assert "you skipped the test fit" in judged and "Glue shelf 03 now." in judged
    for hidden in ("five of the eight", offer()["text"]["headline"], offer()["issue"], "steward"):
        assert hidden not in judged


def test_the_writer_is_given_rows_and_no_totals(world):
    world.write(offer(headline="In {share:r} you skipped the test fit when a repair was small."))
    world.night()
    world.more()
    world.next_night()
    world.night()
    for prompt in (world.sessions.prompt("write"), world.sessions.prompt("write", 1)):
        assert f"against it: {', '.join(AGAINST)}" in prompt  # the rows themselves are there
        assert not re.search(r"(for|against) it, \d|\d (stood|reversed|not known)", prompt)
        assert not re.search(r"\b(five|six) of the (eight|nine)\b", prompt)
    assert "In {share:r} you skipped the test fit when a repair was small." in world.sessions.prompt("write", 1)


def test_the_prompts_hold_nothing_that_looks_like_a_fact_about_somebody():
    texts = [findings_write.WRITE, findings_write._ask(3), findings_write.JUDGE, findings_write._JUDGED, findings_write.CHECK,
             findings_write._CHECKED, findings_write.REPAIR, findings_write._REPAIRED]
    months = "January|February|March|April|May|June|July|August|September|October|November|December"
    for text in texts:
        assert not re.search(rf"\b\d+ ({months})\b|\b20\d\d-\d\d\b|\bmo-[0-9a-f]{{8}}\b|\bum-[0-9a-f]{{4}}\b", text)


def test_the_writer_is_told_to_keep_each_miss_a_case(world):
    assert "in several predictions" not in findings_write.WRITE.replace("\n", " ")
    assert "single case" in findings_write.WRITE and "never sort" in findings_write.WRITE.lower()


# ------------------------------------------------------- what an author may not put in a text


@pytest.mark.parametrize("lead", ["You skipped it ⟦five times⟧.", "You called it 'a waste of glue' that day.", "You called it ‘a waste’ that day.",
                                  "You said ‹no more glue›.", "You sent the agents ’no fit’ in reply.", "You told 'em so.", "You said „no“.",
                                  "You said `no`.", 'You said "no".', "You said 「no glue」.", "You said 『no』."])
def test_an_author_cannot_mark_a_fact_as_checked_or_quote(world, lead):
    world.write(offer(lead=lead))
    assert world.night()["kept"] == 0
    assert "repair" in world.sessions.kinds and "text" not in world.sessions.kinds


def test_an_apostrophe_is_no_quotation(world):
    world.write(offer(lead="The agents' plans, the steward’s notes and the owners’ lists don't ask for one."))
    assert world.night()["kept"] == 1


def test_marks_in_stored_words_are_not_the_codes_own(world):
    world.entry["title"] = "You want ⟦a fit⟧ first."
    world.write(offer(lead="The conclusion is {title:" + A + "}."))
    world.night()
    sentences, _, rows = blocks(world.sessions.prompt("text"))[0].partition("ITS ROWS")
    assert "The conclusion is ⟦“You want [a fit] first.”⟧." in sentences
    assert "[a fit]" in rows and not re.search("[⟦⟧]", rows.split("All of the above")[0])


@pytest.mark.parametrize("key", ["r) ⟦99 times⟧ (", "", "r r"])
def test_a_name_the_writer_makes_up_is_a_plain_word(world, key):
    given = offer(lead="You skipped the fit.")
    given["readings"] = {key: given["readings"]["r"]}
    given["exhibits"][0]["reading"] = key
    world.write(given)
    done = world.night()
    assert (done["kept"], done["refused"]) == (0, 1) and world.sessions.kinds == ["write"]


@pytest.mark.parametrize("text, why", [
    ("you skip the test fit when a repair is small", "repeats the headline"), ("you, waved it through", "repeats a sentence"),
    *((text, "holds a figure") for text in (
        "you skipped the fit in five of the eight", "you skipped it 5 times", "you skipped the fit all these times", "you skipped it six out of nine",
        "you skipped it on all but two", "you wanted the glue to dry in 24 hours", "you skipped it in half of them", "you skipped it ½ the time",
        "you skipped it thirteen of fifteen times", "you skipped it twice", "you skipped it once more", "you spent hundreds on glue")),
    ("you skipped it ⟦often⟧", "marks of the code's own"), ("you skipped the fit. This shows haste", "more than one thing"),
    ("the steward waited", "does not begin")])
def test_a_reading_that_gives_the_point_away_is_not_judged(world, text, why):
    given = offer()
    given["readings"]["r"]["text"] = text
    given["text"]["consequence"] = "You waved it through. The steward still asks for one."
    world.write(given)
    assert world.night()["kept"] == 0 and "rows" not in world.sessions.kinds
    assert why in world.sessions.prompt("repair").split("WHAT IS WRONG WITH IT")[1].split("ITS ROWS")[0]


def test_a_short_headline_is_the_headline_too(world):
    given = offer(headline="You skip glue.")
    given["readings"]["r"]["text"] = "you skip glue"
    world.write(given)
    assert world.night()["kept"] == 0 and "rows" not in world.sessions.kinds


@pytest.mark.parametrize("words", ["a flood; so haste is the pattern", "a broken clamp"], ids=["a comment", "nothing the text names"])
def test_an_event_is_only_what_the_text_names(world, words):
    given = flooded()
    given["readings"]["r"]["named"][0]["words"] = words
    world.write(given)
    assert world.night()["kept"] == 0 and "rows" not in world.sessions.kinds


# ----------------------------------------------------------------- the shape of an answer


def _spoil(change):
    def spoil(reply):
        change(reply)
        return reply
    return spoil


@pytest.mark.parametrize("spoil", [
    lambda f: f["sentences"].insert(0, {**f["sentences"][0], "verdict": "wrong"}),
    lambda f: f["sentences"].pop(),
    lambda f: f["sentences"][0].pop("outside"),
    lambda f: f["sentences"][0].update(outside="nine"),
    lambda f: f.pop("repeats"),
    lambda f: f.pop("to_them"),
    lambda f: f.update(to_them="yes"),
    lambda f: f.pop("worth_reading"),
    lambda f: f.update(n=[]),
], ids=["two answers", "one missing", "no outside", "outside no list", "no repeats", "no to_them", "to_them no bool", "no worth",
        "a list for a number"])
def test_a_check_that_is_not_whole_is_no_use(world, spoil):
    def text(prompt):
        reply = world.sessions.text(prompt)
        spoil(reply["findings"][0])
        return reply
    world.sessions.does["text"] = text
    done = world.night()
    assert (done["kept"], done["reason"], done["wrote"]) == (0, "unusable", False)


def _drop(s):
    s["moments"].pop()


def _twice(s):
    s["moments"].append({**s["moments"][0], "says": "no"})


def _again(s):
    s["events"].insert(0, {"e": 1, "holds": False})


@pytest.mark.parametrize("spoil", [_drop, _twice, _again, lambda s: s["events"].clear(), lambda s: s["events"][0].update(holds="yes")],
                         ids=["a vote missing", "two votes", "two answers on an event", "no answer on it", "no bool"])
def test_a_vote_nobody_gave_is_no_evidence(world, spoil):
    given = flooded()
    given["text"]["lead"] = given["text"]["lead"].replace("a flood", "a storm")
    given["readings"]["r"]["named"][0]["words"] = "a storm"
    world.write(given)

    def rows(prompt):
        reply = world.sessions.rows(prompt)
        spoil(reply["sentences"][0])
        return reply
    world.sessions.does["rows"] = rows
    done = world.night()
    assert done["kept"] == 0 and "text" not in world.sessions.kinds and done["reason"] == "unusable"


def test_an_event_named_twice_is_asked_once(world):
    given = flooded()
    given["readings"]["r"]["named"] *= 2
    world.write(given)
    world.sessions.does["rows"] = lambda p: {"sentences": [
        {**s, "events": [{**e, "holds": e["e"] == 2} for e in s["events"]]} for s in world.sessions.rows(p)["sentences"]]}
    world.night()
    assert "EVENT 1, " in world.sessions.prompt("rows") and "EVENT 2, " not in world.sessions.prompt("rows")
    assert "flood" not in json.dumps([r["shown"] for r in world.book().findings.values()])


def test_an_event_that_holds_and_does_not_is_unanswered(world):
    world.write(flooded())
    world.sessions.does["rows"] = lambda p: json.dumps(world.sessions.rows(p)).replace('"holds": false', '"holds": false, "holds": true')
    done = world.night()
    assert (done["kept"], done["reason"]) == (0, "unusable") and "text" not in world.sessions.kinds


def test_a_finding_that_is_and_is_not_worth_reading_is_unanswered_alone(world):
    world.night()
    row = world.one()
    world.more()
    world.write(offer(HEADS[0]))
    world.sessions.does["text"] = lambda p: json.dumps(world.sessions.text(p, why_not="It says the conclusion again.")).replace(
        '"worth_reading": true', '"worth_reading": true, "worth_reading": false', 1)
    world.next_night()
    done = world.night()
    assert done["checked"][row["id"]]["result"] == "could_not" and world.book().closed(row) is None
    assert (done["kept"], done["reason"]) == (1, "unusable")  # the other one's answer stands


def test_an_offer_that_says_one_thing_twice_is_none(world):
    world.sessions.does["write"] = lambda _p: json.dumps({"findings": [offer()]}).replace('"named": []', '"named": [], "named": []')
    assert (world.night()["reason"], world.sessions.kinds) == ("unusable", ["write"])


def test_two_answers_for_one_reading_are_none(world):
    def rows(prompt):
        reply = world.sessions.rows(prompt)
        return {"sentences": reply["sentences"] * 2}
    world.sessions.does["rows"] = rows
    done = world.night()
    assert done["kept"] == 0 and "text" not in world.sessions.kinds and done["reason"] == "unusable"


@pytest.mark.parametrize("answer", [{"findings": [None]}, {"findings": [{}]}, {"findings": [offer(), {"text": "You."}]}, {"found": []}])
def test_an_offer_list_that_is_none_differs_from_an_empty_one(world, answer):
    world.sessions.does["write"] = lambda _p: answer
    done = world.night()
    assert (done["wrote"], done["reason"]) == (False, "unusable") and world.book().runs == []
    world.write()
    world.next_night()
    done = world.night()
    assert (done["wrote"], done["reason"], done["offered"]) == (True, None, 0)


# ------------------------------------------------------------- what the check and the repair do


def test_a_fact_outside_a_slot_fails_its_sentence(world):
    def text(prompt):
        reply = world.sessions.text(prompt)
        reply["findings"][0]["sentences"][0]["outside"] = ["when a repair is small"]
        return reply
    world.sessions.does["text"] = text
    assert world.night()["kept"] == 0
    assert "outside a slot: when a repair is small" in world.sessions.prompt("repair")


def test_a_finding_not_worth_reading_is_refused(world):
    world.sessions.does["text"] = lambda p: world.sessions.text(p, worth_reading=False, why_not="It sorts missed predictions.")
    done = world.night()
    assert done["kept"] == 0 and done["wrote"] and "repair" not in world.sessions.kinds


@pytest.mark.parametrize("no, ends", [
    ({"repeats": "This never existed."}, False), ({"repeats": ""}, False), ({"worth_reading": False}, False),
    ({"worth_reading": False, "why_not": " "}, False), ({"worth_reading": False, "why_not": "It says the conclusion again."}, True)])
def test_a_no_without_its_reason_ends_nothing(world, no, ends):
    world.night()
    row = world.one()
    world.more()
    world.write()
    world.sessions.does["text"] = lambda p: world.sessions.text(p, **no)
    world.next_night()
    done = world.night()
    assert (world.book().closed(row) == "evidence") is ends and world.one()["version"] == 1
    assert done["reason"] == (None if ends else "unusable")


def _blank(f):
    f["sentences"][0]["outside"] = [" "]


def _no_why(f):
    f.update(worth_reading=False, why_not="It says the conclusion again.")
    del f["sentences"][0]["why"]


@pytest.mark.parametrize("spoil", [_blank, _no_why, lambda f: f.pop("why_not")], ids=["a blank fact", "no why", "no why_not"])
def test_an_answer_that_lacks_something_ends_nothing(world, spoil):
    world.night()
    row = world.one()
    world.more()
    world.write()

    def text(prompt):
        reply = world.sessions.text(prompt)
        spoil(reply["findings"][0])
        return reply
    world.sessions.does["text"] = text
    world.next_night()
    done = world.night()
    assert done["checked"][row["id"]]["result"] == "could_not" and world.book().closed(row) is None and world.one()["version"] == 1


@pytest.mark.parametrize("answer, result", [({"drop": True}, "withdrawn"), ({"drop": "yes"}, "could_not"),
                                            ({**offer(), "drop": True}, "could_not"), ({"text": {}, "drop": True}, "could_not")])
def test_a_finding_is_dropped_or_mended_and_not_both(world, answer, result):
    world.night()
    row = world.one()
    world.more()
    world.write()
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "lead")})
    world.sessions.does["repair"] = lambda _p: {"findings": [{"n": 1, **answer}]}
    world.next_night()
    assert world.night()["checked"][row["id"]]["result"] == result and "repair" in world.sessions.kinds


def test_only_a_whole_no_gets_through_to_the_end(world):
    """Whoever calls it, and with whatever reason."""
    world.night()
    for answer in (None, ({}, [("lead", "x")], []), ({"sentences": [{"s": 1, "verdict": "holds", "outside": [], "why": None}], "to_them": True,
                                                      "repeats": None, "worth_reading": True, "why_not": None}, [("lead", "x")], [])):
        standing = findings_write._Offer({}, old=world.one(), answer=answer)
        standing.end("somebody said so")
        assert standing.over == "could_not"


def test_a_repair_cannot_drop_what_the_judge_found(world):
    """It leaves the reading out, and with it the event nobody could confirm, and keeps the claim."""
    world.write(flooded())

    def repair(prompt):
        reply = world.sessions.repair(prompt)
        for f in reply["findings"]:
            f["readings"], f["exhibits"] = {}, [{k: v for k, v in e.items() if k != "reading"} for e in f["exhibits"]]
            f["text"]["lead"] = "The steward went by it in {count:c} decisions. " + lead
        return reply

    for lead, kept in (("One came after a flood.", 0), ("Shelves were loose.", 1)):
        world.sessions.does["repair"] = repair
        done = world.night()
        assert "does not show: a flood" in world.sessions.prompt("repair", -1)
        assert done["kept"] == kept, lead
        world.more()
        world.next_night()
    assert "a flood" in world.sessions.prompt("text", 2).split("THEIR MOMENT DOES NOT SHOW")[1]


def test_what_was_checked_last_is_what_is_stored(world):
    """The reading fails. It is cut, and so is no claim that counts it: that one has to be mended."""
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "reading r")})
    assert world.night()["kept"] == 0  # the lead still counts it
    world.more()
    world.next_night()
    world.write(offer(lead="The steward went by the old habit in {count:c} decisions that stood."))
    world.sessions.sent.clear()
    assert world.night()["kept"] == 1
    assert world.sessions.kinds == ["write", "rows", "text", "text"]  # nothing to mend, only to cut
    shown = world.one()["shown"]
    assert shown["exhibits"][0]["reading"] is None
    last = json.loads(world.sessions.prompt("text", -1).split("ITS ROWS\n")[1].split("\n")[0])["shown"]
    assert last == shown


def test_words_that_the_last_check_faulted_are_not_stored(world):
    given = offer(lead="You skipped it more than once.")
    given["text"]["settle"] = "Say so if this is different by now."
    world.write(given)
    world.sessions.does["text"] = lambda p: world.sessions.text(
        p, faulty={(1, "reading r")} if world.sessions.kinds.count("text") == 1 else {(1, "settle")})
    done = world.night()
    assert world.sessions.kinds == ["write", "rows", "text", "text"] and "(reading r)" not in world.sessions.prompt("text", 1)
    assert (done["kept"], done["reason"]) == (0, "pending") and world.book().findings == {}


def test_a_new_finding_waits_when_the_call_that_mends_it_fails(world):
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "lead")})
    world.sessions.does["repair"] = CallFailed("Not the JSON.")
    done = world.night()
    assert (done["kept"], done["refused"], done["wrote"]) == (0, 0, False)
    assert len(world.cache("findings-pending.json")["offers"]) == 1


def test_every_sentence_that_is_printed_has_a_number(world):
    given = offer(lead="You agreed. self-learn went by it in {count:c} decisions.", question="q1")
    given["sets"]["p"] = {"kind": "predictions", "rule": {}}
    given["exhibits"].append({"kind": "cases", "sets": ["p"]})
    world.write(given)
    assert world.night()["kept"] == 1
    prompt = world.sessions.prompt("text")
    numbered = re.findall(r"^\d+\. \([^)]+\) (.*)$", prompt, re.M)
    for said in ("You agreed.", "self-learn went by it in ⟦1⟧ decisions.", f"⟦{ASKED['text']}⟧", "⟦The clamp was for that day.⟧",
                 "⟦You would wait.⟧", "⟦You agreed at once.⟧"):
        assert said in numbered
    rows = json.loads(prompt.split("ITS ROWS\n")[1].split("\n")[0])
    described = set(re.findall(r'"(\w+)"', findings_write.CHECK.split("The rows of a finding")[1]))
    assert rows.keys() <= described


def test_the_check_sees_the_other_side(world):
    given = offer(lead="{rank:p}, as the days show, the steward went by it.".replace("{rank:p}, as", "It came {rank:p}, as"))
    given["sets"]["a"] = {"kind": "moments", "rule": {"chosen": True, "from": {"of": A, "side": "for"}}, "ids": FOR}
    given["ranks"] = {"p": {"subject": A, "measure": "decisions", "window": ["2026-11-01", "2026-11-30"]}}
    world.write(given)
    world.night()
    world.put_away(world.one())
    world.more()
    world.next_night()
    world.night()
    rows = json.loads(world.sessions.prompt("text", 1).split("ITS ROWS\n")[1].split("\n")[0])
    evidence = rows["evidence"][A]
    assert {d["result"] for d in evidence["decisions"].values()} == {"stood", "reversed", "not known"}
    assert [m["quote"] for m in evidence["against"].values()][0] == "Glue shelf 00 now." and list(evidence["for"]) == FOR
    assert rows["ranks"]["p"]["values"] == {A: 3, B: 0} and rows["picked"] == {"a": "1 of 1, picked by the writer"}
    assert rows["closed"][0][0] == offer()["text"]["headline"] and rows["closed"][0][2] == "put_away"


def test_the_question_stays_through_a_repair_and_a_renewal(world):
    world.write(offer(question="q1"))
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "lead")} if len(world.sessions.kinds) == 3 else ())
    assert world.night()["kept"] == 1 and "repair" in world.sessions.kinds
    world.more()
    world.next_night()
    world.write()
    world.night()
    row = world.one()
    assert (row["version"], row["question"]["key"], row["shown"]["settle"]) == (2, ASKED["id"], {"text": ASKED["text"]})


# ----------------------------------------------------------------------- the owner's acts


def test_a_conversation_opened_meanwhile_keeps_the_finding_as_it_is(world):
    world.night()
    row = world.one()
    world.more()
    world.next_night()
    world.write()

    def text(prompt):
        world.threads[row["id"]] = Thread("disc-0a0b0c0d", row["id"], 1, None, False, None)  # opened, and nothing said yet
        return world.sessions.text(prompt)
    world.sessions.does["text"] = text
    world.night()
    assert world.sessions.kinds.count("text") == 2 and world.one()["version"] == 1 and world.book().closed(row) is None
    world.next_night()  # it is still empty, and was there when this night began
    world.night()
    assert world.one()["version"] == 2


@pytest.mark.parametrize("how", ["talking", "held"])
def test_what_the_person_does_meanwhile_is_looked_at_again(world, monkeypatch, how):
    world.night()
    row = world.one()
    world.more()
    world.next_night()
    world.write()

    def text(prompt):
        if how == "held":
            monkeypatch.setattr(discuss, "on_the_table", lambda home: {A})
        else:
            world.threads[row["id"]] = Thread("disc-0a0b0c0d", row["id"], 1, NOW, False, None)
        return world.sessions.text(prompt)
    if how == "talking":
        world.threads[row["id"]] = Thread("disc-0a0b0c0d", row["id"], 1, None, False, None)
    world.sessions.does["text"] = text
    world.night()
    assert world.sessions.kinds.count("text") == 2 and world.one()["version"] == 1 and world.book().closed(row) is None


def test_a_finding_put_away_meanwhile_does_not_come_back_under_another_id(world):
    world.night()
    row = world.one()
    moments.append(world.home, moments.path(world.home), [{"op": "moment", "id": "mo-000000dd", "at": "2026-12-26T18:00:00Z",
                                                          "quote": "Glue it.", "situation": "A shelf."}], subject="One more")
    world.more("mo-000000dd")  # said after the finding was written, so nothing but the closed one speaks against a new one
    world.next_night("2026-12-27T12:00:00Z")

    def text(prompt):
        if len(world.book().ends) == 0:
            world.put_away(row)
        return world.sessions.text(prompt)
    world.sessions.does["text"] = text
    done = world.night()
    assert world.sessions.kinds.count("text") == 2 and row["id"] not in done["checked"]
    assert len(world.book().findings) == 1 and world.one()["version"] == 1 and world.book().closed(row) == "put_away"
    # It waits, and is held against the closed one before anything is stored.
    world.next_night()
    world.sessions.does["text"] = lambda p: world.sessions.text(p, repeats=row["shown"]["headline"])
    world.night()
    assert row["shown"]["headline"] in world.sessions.prompt("text", -1).split('"closed":')[1]
    assert len(world.book().findings) == 1


def test_a_renewal_that_repeats_a_closed_finding_goes(world):
    world.write(offer(), offer(headline="You trust the glue."))
    world.night()
    first, second = world.book().findings.values()
    world.put_away(first)
    world.more()
    world.next_night()
    world.write()
    world.sessions.does["text"] = lambda p: world.sessions.text(p, repeats=first["shown"]["headline"])
    world.night()
    assert world.book().closed(second) == "evidence"


# ------------------------------------------------------------------------- what waits, and why


def test_what_did_not_fit_waits_and_is_looked_at_the_next_night(world, monkeypatch):
    world.write(offer(), offer(headline="You trust the glue."))
    real = findings_write.LIMITS["text"]
    monkeypatch.setitem(findings_write.LIMITS, "text", 13_000)  # room for one of the two
    done = world.night()
    assert (done["kept"], done["reason"], done["wrote"]) == (1, "pending", False)
    assert world.cache("findings-state.json")["problem"]
    monkeypatch.setitem(findings_write.LIMITS, "text", real)
    world.next_night()
    world.sessions.sent.clear()
    done = world.night()
    assert world.sessions.kinds == ["rows", "text"] and (done["kept"], done["reason"], done["wrote"]) == (1, None, True)
    world.next_night()
    assert world.night()["calls"] == 0  # all of what the model held then has been looked at


@pytest.mark.parametrize("spoil", [lambda fs: fs.pop(), lambda fs: fs[1]["sentences"].pop(), lambda fs: fs.append(fs[1])],
                         ids=["none", "a sentence missing", "two"])
def test_one_answer_that_is_not_whole_is_one_findings_affair(world, spoil):
    world.write(offer(HEADS[0]), offer(HEADS[1]))

    def text(prompt):
        reply = world.sessions.text(prompt)
        spoil(reply["findings"])
        return reply
    world.sessions.does["text"] = text
    done = world.night()
    assert (done["kept"], done["reason"], world.one()["shown"]["headline"]) == (1, "unusable", HEADS[0])


def test_what_was_written_is_not_written_again(world):
    world.sessions.does["rows"] = Killed()
    with pytest.raises(Killed):
        world.night()
    del world.sessions.does["rows"]
    world.next_night()
    assert world.night()["kept"] == 1 and world.sessions.kinds == ["write", "rows", "rows", "text"]


def test_a_finding_they_put_away_after_a_crash_stays_away(world, monkeypatch):
    """It was stored, and the run died before it could note that."""
    real = findings.commit

    def commit(*args, **kw):
        real(*args, **kw)
        raise Killed
    monkeypatch.setattr(findings, "commit", commit)
    with pytest.raises(Killed):
        world.night()
    monkeypatch.setattr(findings, "commit", real)
    row = world.one()
    world.put_away(row)
    world.more()
    world.next_night()
    done = world.night()
    assert (done["kept"], done["refused"]) == (0, 1)
    assert world.one() == row and world.book().closed(row) == "put_away"


def test_a_headline_that_stands_is_not_offered_twice(world):
    world.write(offer(), offer(issue="The same again."))
    assert world.night()["kept"] == 1
    world.more()
    world.next_night()
    assert world.night()["kept"] == 0 and world.one()["version"] == 2


def test_a_renewal_comes_before_a_new_finding_that_says_the_same(world):
    world.night()
    row = world.one()
    world.more()
    world.write(offer(HEADS[0]))
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "headline")} if "(headline) You skip" in p else ())

    def repair(prompt):
        reply = world.sessions.repair(prompt)
        reply["findings"][0]["text"]["headline"] = HEADS[0]
        return reply
    world.sessions.does["repair"] = repair
    world.next_night()
    done = world.night()
    assert (done["kept"], done["refused"], world.one()["id"], world.one()["version"]) == (0, 1, row["id"], 2)
    assert world.one()["shown"]["headline"] == HEADS[0]


def test_headlines_differ_by_more_than_their_words(world):
    world.write(offer("You keep coming back to C++."), offer("You keep coming back to C#."), offer("You  keep coming back to c#."))
    done = world.night()
    assert (done["kept"], done["refused"]) == (2, 1)


def test_a_changed_finding_that_does_not_fit_stays_as_it_is(world, monkeypatch):
    world.night()
    world.more()
    world.write()
    monkeypatch.setitem(findings_write.LIMITS, "text", 5_000)
    for _ in range(4):
        world.next_night()
        done = world.night()
    row = world.one()
    assert done["reason"] == "pending" and row["version"] == 1 and world.book().closed(row) is None


def test_no_number_of_failures_takes_a_finding_off(world):
    world.night()
    row = world.one()
    world.more()
    world.write()
    for failed in (CallFailed("Not the JSON."), CallFailed("No login.", environment=True)) * 3:
        world.sessions.does["rows"] = failed
        world.next_night()
        for _by_hand in range(2):
            findings_write.run(world.home, kind="hand")
        assert world.night()["checked"][row["id"]]["result"] == "could_not"
    del world.sessions.does["rows"]
    world.next_night()
    assert world.night()["checked"][row["id"]]["result"] == "kept" and world.book().closed(row) is None


@pytest.mark.parametrize("answer", [
    lambda s, p: {"findings": [{"n": 1}]}, lambda s, p: {"findings": []}, lambda s, p: {"findings": [{"n": [], "drop": True}]},
    lambda s, p: {"findings": [{**s.repair(p)["findings"][0], "text": {"headline": "You " + "x" * 300, "consequence": "No.", "lead": "No."}}]},
], ids=["a number only", "nothing", "a list for a number", "too long"])
def test_a_repair_that_is_no_use_ends_nothing(world, answer):
    world.night()
    row = world.one()
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "lead")})
    world.sessions.does["repair"] = lambda p: answer(world.sessions, p)
    for n in range(4):
        world.more(f"mo-0000010{n}")
        moments.append(world.home, moments.path(world.home), [{"op": "moment", "id": f"mo-0000010{n}", "at": NOW, "quote": "Glue.",
                                                              "situation": "A shelf."}], subject="More")
        world.next_night()
        world.clock += 4 * 86400
        world.write()
        world.night()
    assert "repair" in world.sessions.kinds and world.book().closed(row) is None and world.one()["version"] == 1


# ------------------------------------------------------------------------------- the spending


def test_the_most_a_night_can_take_is_five_calls(world):
    world.night()
    first = world.one()["id"]
    world.more()
    world.next_night()
    world.sessions.sent.clear()
    world.write(offer(HEADS[0]), offer(HEADS[1]))
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "headline"), (2, "lead")})
    done = world.night()
    assert world.sessions.kinds == ["write", "rows", "text", "repair", "text"] and done["calls"] == 5
    assert done["checked"][first]["result"] == "withdrawn" and (done["kept"], done["refused"]) == (1, 1)
    judged = world.sessions.prompt("rows").split("SENTENCE 2")[0]
    assert LATE in judged and AGAINST[0] not in judged  # judged already


@pytest.mark.parametrize("spent, kinds, reason", [(5, [], "call_limit"), (3, [], "call_limit"), (2, ["write", "rows", "text"], None)])
def test_the_nights_have_a_ceiling_of_their_own(world, spent, kinds, reason):
    folder = findings_write.cache_dir(world.home)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "findings-calls.json").write_text(json.dumps({"night": [world.clock - 60] * spent, "hand": [world.clock - 60] * 12}))
    done = world.night()
    assert (world.sessions.kinds, done["reason"]) == (kinds, reason)


def test_two_writing_runs_a_week_whoever_starts_them(world):
    kinds = []
    for n, kind in enumerate(["hand", "night", "hand", "night"]):
        findings_write.run(world.home, kind=kind)
        kinds.append(world.sessions.kinds.count("write"))
        world.entry["because"] = f"You said so {n} times over."
        world.next_night()
    assert kinds == [1, 2, 2, 2]
    state = world.cache("findings-state.json")
    assert (state["reason"], state["problem"], state["held"]) == (None, None, "write_limit")


def test_the_same_model_is_not_read_twice(world):
    world.write()
    for kind in ("hand", "hand", "night"):
        findings_write.run(world.home, kind=kind)
        world.next_night()
    assert world.sessions.kinds == ["write"]


def test_a_run_that_dies_has_used_its_attempt_and_says_so(world):
    world.sessions.does["write"] = Killed()
    for _ in range(2):
        with pytest.raises(Killed):
            world.night()
        state = world.cache("findings-state.json")
        assert state["reason"] == "interrupted"
        # The page puts its own opening before it, with the day.
        assert findings._failure(world.home, None) == (
            "Self-learn could not write or check findings on 26 December. " + state["problem"])
        assert "could not write" not in state["problem"] and "26 December" not in state["problem"]
        world.next_night()
    done = world.night()
    assert done["problem"] is None and world.sessions.kinds == ["write", "write"]
    assert world.cache("findings-state.json")["reason"] is None


@pytest.mark.parametrize("started", [False, True])
def test_only_a_call_that_never_started_is_given_back(world, started):
    failed = CallFailed("No login.", environment=True)
    failed.sent = started
    world.sessions.does["write"] = failed
    done = world.night()
    assert done["reason"] == "no_model"
    assert {k: len(v) for k, v in world.cache("findings-calls.json").items()} == ({"night": 1, "writes": 1} if started else {})


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_booking_whose_save_failed_is_none(world, monkeypatch, when):
    """Also when what failed came after the file had been replaced."""
    real, failed = findings_write.fsops.private_write, []

    def write(path, text):
        if path.name == "findings-calls.json" and not failed:
            failed.append(1)
            if when == "after":
                real(path, text)
            raise OSError("disk full")
        real(path, text)
    monkeypatch.setattr(findings_write.fsops, "private_write", write)
    done = world.night()
    assert (done["reason"], done["calls"], done["chars"], world.sessions.kinds) == ("bookings", 0, {}, [])
    assert not any(world.cache("findings-calls.json").values())
    assert world.night()["kept"] == 1


def test_a_run_that_dies_while_it_books_has_booked_all_or_nothing(world, monkeypatch):
    real, files = findings_write.fsops.private_write, []

    def write(path, text):
        if "calls" in path.name or "writes" in path.name:
            files.append(path.name)
            if len(files) == 2:
                raise Killed
        real(path, text)
    monkeypatch.setattr(findings_write.fsops, "private_write", write)
    with pytest.raises(Killed):
        world.night()
    assert world.sessions.kinds == ["write"]  # the second booking is another call's


@pytest.mark.parametrize("raises", [OSError, ValueError])
def test_what_fails_before_there_is_a_session_was_never_sent(world, monkeypatch, raises):
    from self_learn.invocation_sdk import lifecycle

    def fail(*_args, **_kw):
        raise raises("no")
    monkeypatch.setattr(findings_write, "answer", REAL_ANSWER)
    monkeypatch.setattr(call.ask, "spec_billing", lambda _spec: None)
    monkeypatch.setattr(lifecycle, "sweep_orphan", fail)
    for _ in range(3):
        if raises is OSError:
            assert world.night()["reason"] == "no_model"
        else:
            with pytest.raises(ValueError):
                world.night()
    assert not any(world.cache("findings-calls.json").values())


def test_a_session_with_no_place_to_work_was_never_sent(world):
    folder = findings_write.cache_dir(world.home)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "work").write_text("in the way")
    with pytest.raises(CallFailed) as failed:
        REAL_ANSWER(world.home, task="user_reader", name="findings-x", doctrine="", prompt="", timeout=1)
    assert failed.value.environment and failed.value.sent is False


def test_nobody_listening_is_no_failure(world):
    def say(_line):
        raise BrokenPipeError
    assert world.night(say=say)["kept"] == 1
    assert world.cache("findings-state.json")["reason"] is None


def test_a_refusal_before_the_session_says_that_nothing_was_sent(world, monkeypatch):
    monkeypatch.setattr(call.ask, "spec_billing", lambda _spec: "an API key is set")
    with pytest.raises(CallFailed) as failed:
        REAL_ANSWER(world.home, task="user_reader", name="findings-x", doctrine="", prompt="", timeout=1)
    assert failed.value.environment and failed.value.sent is False


def test_what_is_measured_is_what_is_sent(world, monkeypatch):
    run = findings_write._Run(world.home, "night", print)
    opening = len(call.SESSION_OPENING) + 2
    monkeypatch.setitem(findings_write.LIMITS, "text", 1_000)
    with pytest.raises(findings_write.TooLong):
        run.send("text", "", "x" * (1_001 - opening))
    assert not (findings_write.cache_dir(world.home) / "findings-calls.json").exists()
    run.send("text", "", "x" * (1_000 - opening))
    assert run.chars == {"text": 1_000}


def test_one_finding_is_measured_as_it_is_checked(world, monkeypatch):
    world.night()
    block = blocks(world.sessions.prompt("text"))[0].split("\n\nAll of the above")[0].strip()
    row = world.one()
    world.more()
    world.write()
    monkeypatch.setattr(findings_write, "ONE_CHECK", len(block))  # the late moment makes it longer
    world.next_night()
    done = world.night()
    assert "text" not in world.sessions.kinds[3:] and done["checked"][row["id"]]["result"] == "could_not"
    assert world.book().closed(row) is None


@pytest.mark.parametrize("text", ["{", "[]", '{"night": 3}', '{"writes": ["x"]}', '{"night": [true]}', '{"writes": [true]}'])
def test_a_booking_file_that_cannot_be_read_stops_the_run(world, text):
    name = "findings-calls.json"
    folder = findings_write.cache_dir(world.home)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)
    done = world.night()
    assert done["reason"] == "bookings" and world.sessions.kinds == [] and (folder / name).read_text() == text


def test_a_run_by_hand_waits_for_the_reading_under_any_name_of_the_ledger(world, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(world.home, target_is_directory=True)
    folder = findings_write.cache_dir(world.home.resolve())
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / "pass.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        with locks.acquire(fd, path=folder / "elsewhere", wait=0):
            for home in (world.home, alias):
                with pytest.raises(job.Busy):
                    findings_write.run(home, kind="hand")
    finally:
        os.close(fd)
    assert world.sessions.kinds == []
    findings_write.run(alias, kind="hand")
    assert json.loads((folder / "findings-calls.json").read_text())["hand"]


# --------------------------------------------------------------------------------- the rest


def test_a_dry_run_stores_nothing(world):
    def everything():
        return {str(p): p.read_bytes() for p in world.home.rglob("*") if p.is_file() and not p.name.endswith(".lock")}

    before = everything()
    assert any(p.endswith("user-moments.jsonl") for p in before)
    done = findings_write.run(world.home, kind="hand", dry=True)
    assert everything() == before and done["kept"] == 1
    report = json.loads(open(done["report"]).read())
    assert report["findings"][0]["shown"]["headline"] == offer()["text"]["headline"] and report["chars"]["write"] > 0
    assert not (findings_write.cache_dir(world.home) / "findings-state.json").exists()
    assert world.cache("findings-calls.json").keys() == {"hand"}  # and no writing run is used up


def test_a_full_page_keeps_what_has_a_draft_open(world):
    world.write(*(offer(head) for head in HEADS[:4]))
    world.night()
    for key in world.book().findings:  # each is old enough by then, and nobody wrote there lately
        world.threads[key] = Thread("disc-" + key[5:], key, 1, None, True, None)
    world.next_night("2027-01-12T12:00:00Z")
    world.more()
    world.write(offer(HEADS[4]))
    assert world.night()["kept"] == 0 and world.book().ends == {}


@pytest.mark.parametrize("last", ["2027-01-06", "2026-12-30"], ids=["one is old enough", "all are"])
def test_a_finding_that_waits_for_a_place_holds_none(world, last):
    """Settled, gone from the page, taken up again by an undo while four others fill it (znote rvDC_FE6jnSIZoNelkgQ0)."""
    world.night()
    first = world.one()["id"]
    settled = {"at": "2026-12-27T12:00:00Z", "draft": 1, "touched": [A], "answered": [], "summary": "It changed."}
    world.threads[first] = Thread("disc-0a0b0c0d", first, 1, None, False, settled)
    world.more()
    world.clock += 9 * 86400  # the week's limit is not what this is about
    for day, heads in (("2026-12-28", HEADS[:1]), (last, HEADS[1:4])):
        world.next_night(f"{day}T12:00:00Z")
        world.clock += 9 * 86400
        world.write(*map(offer, heads))
        world.night()
        world.more("mo-000000ab")
    world.threads[first] = Thread("disc-0a0b0c0d", first, 1, None, True, None)  # the change is undone, and the draft is back

    def page():
        book = world.book()
        return {p.row["shown"]["headline"] for p in findings.places(book, findings.stock(world.home)).values() if p.on_page}
    assert page() == set(HEADS[:4])
    world.next_night("2027-01-13T12:00:00Z")
    world.clock += 9 * 86400
    world.write(offer(HEADS[4]))
    assert world.night()["kept"] == 1
    assert page() == set(HEADS[1:]) and [e["why"] for e in world.book().ends.values()].count("made_way") == 1


def test_the_oldest_makes_way_once_it_had_its_time(world):
    world.write(*(offer(head, issue=f"Point {n}.") for n, head in enumerate(HEADS)))
    done = world.night()
    assert (done["kept"], done["refused"]) == (4, 1)  # there are four places
    point = {r["issue"]: k for k, r in world.book().findings.items()}
    world.write(offer("You wipe it dry.", issue="New."))
    for day, more, kept in (("2026-12-30T12:00:00Z", LATE, 0), ("2027-01-12T12:00:00Z", "mo-000000ab", 1)):
        world.next_night(day)
        world.more(more)
        assert world.night()["kept"] == kept
    book = world.book()
    assert [k for k, end in book.ends.items() if end["why"] == "made_way"] == [point["Point 0."]] and len(book.findings) == 5
