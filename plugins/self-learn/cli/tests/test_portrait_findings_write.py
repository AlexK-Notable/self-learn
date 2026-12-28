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
from test_usage_limits import noted  # noqa: F401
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

    def __call__(self, home, *, task, name, doctrine, prompt, timeout, request):
        assert (request is not None) == (name.split("-")[1] in {"write", "repair"})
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
        """A sentence marked as held has no verdict asked for it, and gets none."""
        return {"findings": [
            {"n": n, "undone": [], "to_them": True, "repeats": None, "worth_reading": True, "why_not": None, "sentences": [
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
    texts = [findings_write.WRITE, findings_write._ask(1), findings_write.JUDGE, findings_write._JUDGED, findings_write.CHECK,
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
    assert "The conclusion is ⟦“You want \\u27e6a fit\\u27e7 first.”⟧." in sentences
    assert "\\u27e6a fit\\u27e7" in rows and not re.search("[⟦⟧]", rows.split("All of the above")[0])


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


@pytest.mark.parametrize("answer, dropped", [({"drop": True}, True), ({"drop": "yes"}, False),
                                             ({**offer(), "drop": True}, False), ({"text": {}, "drop": True}, False)])
def test_a_finding_is_dropped_or_mended_and_not_both(world, answer, dropped):
    """A new one that was not dropped waits for a whole answer."""
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "lead")})
    world.sessions.does["repair"] = lambda _p: {"findings": [{"n": 1, **answer}]}
    done = world.night()
    assert (done["kept"], done["refused"], done["no_verdict"]) == (0, int(dropped), int(not dropped)) and "repair" in world.sessions.kinds


def test_only_a_whole_no_gets_through_to_the_end(world):
    """Whoever calls it, and with whatever reason."""
    world.night()
    for answer in (None, ({}, [("lead", "x")], [], []), ({"sentences": [{"s": 1, "verdict": "holds", "outside": [], "why": None}], "undone": [], "to_them": True,
                                                      "repeats": None, "worth_reading": True, "why_not": None}, [("lead", "x")], [], [])):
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
    assert by_hand(world)["refused"] == 1  # the lead still counts it, however often it is mended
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


def _then_the_settle(world):
    """The first check faults the reading. That is cut, all of it is judged again, and then the last sentence fails."""
    def text(prompt):
        return world.sessions.text(prompt, faulty={(1, "reading r")} if world.sessions.kinds.count("text") == 1 else {(1, "settle")})
    world.sessions.sent.clear()
    world.sessions.does["text"] = text


def _settling():
    given = offer(lead="You skipped it more than once.")
    given["text"]["settle"] = "Say so if this is different by now."
    return given


def test_words_that_a_later_check_faulted_are_not_stored(world):
    world.write(_settling())
    _then_the_settle(world)
    assert world.night()["kept"] == 1 and world.sessions.kinds == ["write", "rows", "text", "text", "text"]
    assert "(reading r)" not in world.sessions.prompt("text", 1).split("NO LONGER THERE")[0]
    shown = world.one()["shown"]
    assert shown["settle"] is None and shown["exhibits"][0]["reading"] is None


@pytest.mark.parametrize("calls, kinds, result", [(None, ["rows", "text", "text", "text"], "kept"), ("3", ["rows", "text", "text"], "withdrawn")])
def test_a_recheck_cuts_until_it_holds_and_never_stores_what_failed(world, monkeypatch, calls, kinds, result):
    """Also on a night that writes nothing. Out of calls, one with something left to cut goes: it stands with what was faulted."""
    world.write(_settling())
    world.night()
    row = world.one()
    world.more()
    world.next_night()
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "0")
    if calls:
        monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_CALLS_PER_NIGHT", calls)
    _then_the_settle(world)
    done = world.night()
    assert world.sessions.kinds == kinds and done["checked"][row["id"]]["result"] == result
    assert world.book().closed(row) == ("evidence" if calls else None)
    shown = world.one()["shown"]
    assert world.one() == row if calls else (shown["settle"], shown["exhibits"][0]["reading"]) == (None, None)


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


def test_what_did_not_fit_is_checked_in_the_next_calls(world, monkeypatch):
    world.write(*(offer(head) for head in HEADS[:4]))
    fixed = len(findings_write.CHECK) + len(findings_write._CHECKED) + len(call.SESSION_OPENING)
    monkeypatch.setitem(findings_write.LIMITS, "text", fixed + 5_500)  # room for one of the four
    done = world.night()
    assert world.sessions.kinds == ["write", "rows", "text", "text", "text", "text"]
    assert (done["kept"], done["reason"], done["wrote"]) == (4, None, True)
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


@pytest.mark.parametrize("wrong", ["exhibits", "headline", "consequence", "lead"])
def test_a_renewal_goes_on_from_the_last_version_that_is_whole(world, wrong):
    world.night()
    row = world.one()
    bad = json.loads(json.dumps({**row, "version": 2, "shown": {**row["shown"], "version": 2}}))
    del (bad if wrong == "exhibits" else bad["text"])[wrong]
    with findings.path(world.home).open("a", encoding="utf-8") as file:
        file.write(json.dumps(bad) + "\n")
    assert world.one() == row and findings.page(world.home)["open"]["version"] == 1
    world.more()
    world.write()
    world.next_night()
    assert world.night()["checked"][row["id"]] == {"version": 2, "result": "kept"}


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
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "headline")} if ". (headline) You skip" in p else ())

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
    lambda s, p: {"findings": [{**s.repair(p)["findings"][0], "text": {"headline": "You glue it" + " and wait" * 30, "consequence": "No.",
                                                                         "lead": "It was so in {count:c} decisions."}}]},
], ids=["a number only", "nothing", "a list for a number", "too long"])
def test_after_a_repair_that_is_no_use_the_word_of_the_check_holds(world, answer):
    """Also in a run that writes. The version that stands is the one that was faulted."""
    world.night()
    row = world.one()
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "lead")})
    world.sessions.does["repair"] = lambda p: answer(world.sessions, p)
    world.more()
    world.next_night()
    world.write()
    done = by_hand(world)
    assert done["wrote"] and done["checked"][row["id"]]["result"] == "withdrawn"
    assert "repair" in world.sessions.kinds and world.book().closed(row) == "evidence" and world.one()["version"] == 1


# ------------------------------------------------------------------------------- the spending


def test_a_mend_that_does_not_help_is_not_tried_again(world):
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


@pytest.mark.parametrize("spent, kinds, reason", [(20, [], "call_limit"), (18, [], "call_limit"), (17, ["write", "rows", "text"], None)])
def test_the_nights_have_a_ceiling_of_their_own(world, spent, kinds, reason):
    folder = findings_write.cache_dir(world.home)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "findings-calls.json").write_text(json.dumps({"night": [world.clock - 60] * spent, "hand": [world.clock - 60] * 20}))
    done = world.night()
    assert (world.sessions.kinds, done["reason"]) == (kinds, reason)


def test_how_often_findings_are_written_is_the_persons_number(world, monkeypatch, noted):  # noqa: F811
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "0")
    done = world.night()
    assert (done["calls"], done["reason"], done["problem"]) == (0, "write_limit", None) and "allow no new findings" in done["message"]
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "1")
    assert world.night()["kept"] == 1
    world.entry["because"] = "You said so over and over."
    world.next_night()
    assert "written once in the last seven days" in world.night()["message"]
    assert any(n[3] for n in noted["user_model.findings_runs_per_week"])


def test_how_often_it_was_written_is_counted_and_not_read_off_the_limit(world, monkeypatch):
    for n in range(2):
        world.night()
        world.entry["because"] = f"You said so {n} times over."
        world.next_night()
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "1")
    assert "written 2 times in the last seven days" in world.night()["message"]


def test_how_many_later_nights_an_offer_gets_is_the_persons_number(world, monkeypatch):
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_TRIES", "1")
    world.sessions.does["text"] = CallFailed("Not the JSON.")
    for waits in (1, 0):
        world.night()
        assert len(world.cache("findings-pending.json").get("offers", [])) == waits
        world.next_night()
    row, = [r for r in map(json.loads, findings.path(world.home).read_text().splitlines()) if r.get("let_go")]
    assert row["let_go"][0]["why"].endswith("not on the later one.")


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
    for _ in range(3):  # the week's two, and the one that an empty page gets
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
    assert done["problem"] is None and world.sessions.kinds == ["write"] * 3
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
        return {str(p): p.read_bytes() for p in world.home.rglob("*")
                if p.is_file() and not p.name.endswith(".lock") and world.home / ".usage" not in p.parents}  # what it cost is recorded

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


def full_page(world):
    """Four findings, each old enough to make way, and something new to write about."""
    world.write(*(offer(head) for head in HEADS[:4]))
    world.night()
    before = findings.path(world.home).read_text()
    world.more()
    world.next_night("2027-01-12T12:00:00Z")
    world.clock += 9 * 86400
    return before


def on_page(world):
    return {p.row["shown"]["headline"] for p in findings.places(world.book(), findings.stock(world.home)).values() if p.on_page}


@pytest.mark.parametrize("sets", ["ab", [], None, {"a": 1, "b": 2}, ["a", ["b"]]])
@pytest.mark.parametrize("by", ["the writer", "the repair", "a file"])
def test_an_exhibit_without_a_list_of_sets_is_no_offer(world, tmp_path, by, sets):
    """The letters of a string would name two sets, and the page could not read what came of it."""
    full_page(world)
    good = offer(HEADS[4])
    bad = {**good, "exhibits": [{**good["exhibits"][0], "sets": sets}]}
    if by == "a file":
        file = tmp_path / "offers.json"
        file.write_text(json.dumps([bad]))
        done = findings_write.run(world.home, kind="hand", check_only=file)
        assert (done["kept"], done["refused"]) == (0, 1)
        return
    world.write(bad if by == "the writer" else good)
    if by == "the repair":
        world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(n, "lead") for n, b in enumerate(blocks(p), 1) if HEADS[4] in b})
        world.sessions.does["repair"] = lambda _p: {"findings": [{"n": 1, **bad}]}
    done = world.night()
    assert done["kept"] == 0 and world.book().ends == {} and on_page(world) == set(HEADS[:4])
    assert all(findings._sound(r) for line in findings.path(world.home).read_text().splitlines() if (r := json.loads(line))["op"] == "finding")


@pytest.mark.parametrize("standing", [False, True])
def test_the_door_asks_the_reader(world, monkeypatch, standing):
    """The writer never looks at the day a finding took its place. The page does not open one without it."""
    full_page(world)
    world.write(offer(HEADS[4]))
    real, handed = findings_write._door, []

    def door(offer, stock, there):
        if (offer.old is not None) is standing and offer.final:
            offer.given, offer.final = ({**part, "first_at": "the other day"} for part in (offer.given, offer.final))
            handed.append(offer)
        return real(offer, stock, there)
    monkeypatch.setattr(findings_write, "_door", door)
    done = world.night()
    assert handed and all("read" in o.why for o in handed)
    assert "the other day" not in findings.path(world.home).read_text()
    if standing:  # none has a new version, and those that were not old enough to go are as they were
        assert {c["result"] for c in done["checked"].values()} == {"could_not"} and {r["version"] for r in world.book().findings.values()} == {1}
    else:
        assert (done["kept"], done["refused"]) == (0, 1) and world.book().ends == {} and on_page(world) == set(HEADS[:4])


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


# --------------------------------------------------------------- mending goes on while it helps

LAST = "The steward went by the old habit."


def checks(world, *faulty):
    """The n-th check faults the sentences that hold one of the n-th group of words; the last group goes for all after it."""
    def text(prompt):
        words = faulty[min(world.sessions.kinds.count("text"), len(faulty)) - 1]
        reply = world.sessions.text(prompt)
        for f, block in zip(reply["findings"], blocks(prompt), strict=True):
            said = dict(re.findall(r"^(\d+)\. \([^)]+\) (.*)$", block, re.M))
            for s in f["sentences"]:
                s["verdict"] = "more" if any(w in said[str(s["s"])] for w in words) else "holds"
        return reply
    world.sessions.does["text"] = text


def mends(world, *leads):
    """The n-th repair writes the n-th lead."""
    def repair(prompt):
        reply = world.sessions.repair(prompt)
        for f in reply["findings"]:
            f["text"]["lead"] = leads[min(world.sessions.kinds.count("repair"), len(leads)) - 1]
            f["sets"].pop("c", None)
        return reply
    world.sessions.does["repair"] = repair


def by_hand(world):
    return findings_write.run(world.home, kind="hand")


def test_a_sentence_that_held_is_not_judged_again(world):
    """The second check would fault it, if it were asked."""
    world.write(offer(lead=f"One is plain. Two is not. {LAST}"))
    checks(world, ["Two is not"], ["One is plain", LAST])
    mends(world, f"One is plain. Two is mended. {LAST}")
    assert world.night()["kept"] == 1 and world.sessions.kinds == ["write", "rows", "text", "repair", "text"]
    again = blocks(world.sessions.prompt("text", 1))[0].split("ITS ROWS")[0]
    assert re.findall(r"^\d+\. \((.*)$", again, re.M) == ["lead) Two is mended."]
    assert re.search(r"^\d+\. HELD \(lead\) One is plain\.$", again, re.M) and "- (lead) Two is not." in again.split("NO LONGER THERE")[1]
    held = world.sessions.prompt("repair").split("AS PRINTED")[1].split("WHAT IS WRONG")[0]
    assert "HELD (lead) One is plain." in held and "\n(lead) Two is not." in held


def test_a_verdict_on_a_held_sentence_that_nobody_asked_for_is_none(world):
    world.write(offer(lead=f"One is plain. Two is not. {LAST}"))
    mends(world, f"One is plain. Two is mended. {LAST}")

    def text(prompt):
        reply, f = world.sessions.text(prompt), None
        if world.sessions.kinds.count("text") == 1:
            next(s for s in reply["findings"][0]["sentences"] if s["s"] == 4)["verdict"] = "more"
        else:
            reply["findings"][0]["sentences"].append({"s": 1, "verdict": "more", "outside": [], "why": "On second thoughts."})
        return reply
    world.sessions.does["text"] = text
    assert world.night()["kept"] == 1


@pytest.mark.parametrize("undone, kept, reason", [
    ([], 1, None), ([{"s": 3, "why": "Nothing says what one is."}], 0, None), ([{"s": 3, "why": " "}], 0, "unusable"),
    ([{"s": 99, "why": "No such sentence."}], 0, "unusable"), (None, 0, "unusable")])  # and see the two below on `undone`
def test_a_held_sentence_can_only_be_undone_by_what_was_changed(world, undone, kept, reason):
    """What it leaned on was taken out, and the check says so, with its reason."""
    world.write(offer(lead=f"One is plain. Two is not. {LAST}"))
    mends(world, f"One is plain. {LAST}")

    def text(prompt):
        first = world.sessions.kinds.count("text") == 1
        reply = world.sessions.text(prompt, faulty={(1, "lead")} if first else ())
        if first:
            for s in reply["findings"][0]["sentences"]:
                s["verdict"] = "more" if s["s"] == 4 else "holds"
        else:
            assert reply["findings"][0]["sentences"] == []  # nothing new to judge, and the whole is still asked about
            reply["findings"][0]["undone"] = undone
        return reply
    world.sessions.does["text"] = text
    done = world.night()
    assert (done["kept"], done["reason"]) == (kept, reason)


def test_what_held_against_other_rows_is_judged_again(world):
    """The repair brings in a second conclusion: nobody has read the text against what stands behind that one."""
    world.write(offer(lead=f"One is plain. Two is not. {LAST}"))
    checks(world, ["Two is not"], [])
    mends(world, f"One is plain. The other one is {{title:{B}}}. {LAST}")
    assert world.night()["kept"] == 1
    assert "HELD" not in blocks(world.sessions.prompt("text", 1))[0].split("ITS ROWS")[0]


@pytest.mark.parametrize("faults, repairs, kept", [
    ((["One", "Two", "Three"], ["Two", "Three"], ["Three"], []), 3, 1),    # each finds fewer
    ((["One", "Two", "Three"], ["Two", "Three"], ["Three"], ["Three"]), 3, 0),  # and three is the most
    ((["One", "Two"], ["One", "Two"], []), 1, 0),                          # as many as before
    ((["One"], ["Two", "Three"], []), 1, 0),                               # more
    ((["One", "Two"], ["Two"], []), 2, 1)])
def test_a_finding_is_mended_again_only_while_fewer_sentences_fail(world, faults, repairs, kept):
    world.write(offer(lead=f"One a. Two a. Three a. {LAST}"))
    checks(world, *faults)
    mends(world, *(f"One {c}. Two {c}. Three {c}. {LAST}" for c in "bcde"))
    done = by_hand(world)
    assert (world.sessions.kinds.count("repair"), done["kept"], done["refused"]) == (repairs, kept, 1 - kept)
    assert done["calls"] <= 9 and done["problem"] is None


def test_a_mended_text_that_code_refuses_is_mended_again(world):
    """One character too many, or a quotation mark, is no reason to lose a finding."""
    world.write(offer(lead=f"One a. {LAST}"))
    checks(world, ["One a"], [])
    mends(world, 'You called it "one".', "You glue it. " * 71, f"One b. {LAST}")
    assert by_hand(world)["kept"] == 1 and world.sessions.kinds.count("repair") == 3
    assert world.one()["shown"]["lead"] == f"One b. {LAST}"


def test_a_finding_is_mended_for_as_long_as_each_round_leaves_less(world):
    """Five rounds: only the night's calls end what goes on helping (S-290)."""
    words = ["One", "Two", "Three", "Four", "Five"]
    world.write(offer(lead=" ".join([*(f"{w} a." for w in words), LAST])))
    checks(world, *(words[n:] for n in range(6)))
    mends(world, *(" ".join([*(f"{w} {c}." for w in words), LAST]) for c in "bcdef"))
    done = world.night()
    assert (done["kept"], done["calls"]) == (1, 13) and world.sessions.kinds.count("repair") == 5
    assert world.one()["shown"]["lead"].startswith("One f.")


def test_a_round_that_leaves_as_much_is_the_last(world):
    world.write(offer(lead=f"One a. Two a. Three a. {LAST}"))
    checks(world, ["One", "Two", "Three"], ["Two", "Three"], ["Two", "Three"], [])
    mends(world, *(f"One {c}. Two {c}. Three {c}. {LAST}" for c in "bcd"))
    done = world.night()
    assert (done["kept"], done["refused"]) == (0, 1) and world.sessions.kinds.count("repair") == 2


def test_a_repair_that_brings_back_the_same_slip_is_the_last(world):
    """No check comes after it, so nothing else would end this before the night's calls do."""
    world.write(offer(lead=f"One a. {LAST}"))
    checks(world, ["One a"], [])
    mends(world, 'You called it "one".', "You glue it. " * 71, 'You called it "two".', f"One b. {LAST}")
    done = world.night()
    assert (done["kept"], done["refused"]) == (0, 1) and world.sessions.kinds.count("repair") == 3


def test_a_slot_that_is_broken_under_a_new_name_each_time_is_the_same_slip(world):
    """What the model wrote is no part of what tells one slip from another, or this went on for all of the night's calls."""
    world.write(offer(lead=f"One a. {LAST}"))
    checks(world, ["One a"], [])
    mends(world, *(f"One {{count:missing{c}}}. {LAST}" for c in "ABCDEFGH"))
    done = world.night()
    assert (done["kept"], done["refused"]) == (0, 1) and world.sessions.kinds.count("repair") == 2


@pytest.mark.parametrize("first, second", [
    (("headline", "You skip {count:missingSet}."), ("lead", "You said {quote:missingQuote}.")),   # another field and another kind
    (("lead", "You said {quote:missingQuote}."), ("lead", "You skip {count:missingSet}.")),        # the same field
    (("headline", "You skip {count:missingA}."), ("lead", "You skip {count:missingB}.")),          # the same kind
    (("headline", "You hold {title:um-ffffffff}."), ("lead", "You hold {title:um-eeeeeeee}.")),
    (("headline", "You {skip} it."), ("lead", "You {skip} it.")),
    (("lead", "You skip {count:missingSet}."), ("exhibits", [*offer()["exhibits"], {"kind": "pie", "of": A, "sets": ["a", "missingSet"]}]))])
def test_another_broken_slot_is_another_slip(world, first, second):
    """Each round mends one thing, and finds the next one broken. No check can read the text until both are whole."""
    def broken(*faults):
        given = offer(lead=f"One a. {LAST}")
        for field, value in faults:
            (given if field == "exhibits" else given["text"])[field] = value
        return given
    world.write(broken(first, second) if first[0] != second[0] else broken(first))
    texts = [broken(second), broken()]
    world.sessions.does["repair"] = lambda prompt: {"findings": [{"n": 1, **texts[world.sessions.kinds.count("repair") - 1]}]}
    assert world.night()["kept"] == 1 and world.sessions.kinds.count("repair") == 2


@pytest.mark.parametrize("one, other", [
    ("Cannot resolve this finding: 'missingA'", "Cannot resolve this finding: 'missing.B'"),
    ("Cannot resolve this finding: Unknown count in the lead: missingA.", "Cannot resolve this finding: Unknown count in the lead: b."),
    ("cannot be put together: 'Missing one.'", "cannot be put together: 'Missing two: x.'"),
    ("counts reading r, which did not hold and is left out", "counts reading other_1, which did not hold and is left out"),
    ("names an event that its moment does not show: a flood", "names an event that its moment does not show: a fire"),
    ("is 950 characters long as printed; at most 900", "is 1000 characters long as printed; at most 900")])
def test_a_slip_is_known_by_its_kind_and_its_part(one, other):
    kind = findings_write._kind  # noqa: SLF001
    assert kind("lead", one) == kind("lead", other) != kind("headline", one)
    assert kind("reading a", one) == kind("reading b", other)
    assert kind("form", "Cannot resolve this finding: Use slots for facts and quotations.") != kind(
        "form", "Cannot resolve this finding: Remove unused sets from the offer.")


def test_a_text_that_is_too_long_too_goes_on_while_fewer_sentences_fail(world):
    """It is still too long after the first round, and the check that read it found one sentence less at fault."""
    def lead(one, two, size):
        said = f"{one}. {two}. {LAST}"
        more = size - len(said) - 1
        return f"{said} {'You glue it. ' * (more // 13)}".ljust(size - 1, "x") + "."
    world.write(offer(lead=lead("One a", "Two a", 1000)))
    checks(world, ["One a", "Two a"], ["Two b"], [])
    mends(world, lead("One b", "Two b", 910), lead("One c", "Two c", 890))
    done = world.night()
    assert (done["kept"], done["calls"]) == (1, 7) and world.sessions.kinds.count("repair") == 2


def test_a_run_never_sends_more_than_it_had_left_when_it_began(world):
    """What was booked before it falls out of the twenty hours while it runs, and gives it nothing."""
    folder = findings_write.cache_dir(world.home)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "findings-calls.json").write_text(json.dumps({"night": [world.clock - 60] * 3}))
    words = ["One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"]
    world.write(offer(lead=" ".join([*(f"{w} a." for w in words), LAST])))
    checks(world, *(words[n:] for n in range(11)))
    mends(world, *(" ".join([*(f"{w} {c}." for w in words), LAST]) for c in "bcdefghijklm"))
    judge = world.sessions.does["text"]

    def later(prompt):
        world.clock += 21 * 3600
        return judge(prompt)
    world.sessions.does["text"] = later
    done = world.night()
    assert (done["calls"], len(world.sessions.kinds), done["kept"], done["reason"]) == (17, 17, 0, "call_limit")


@pytest.mark.parametrize("kind", ["night", "hand"])
def test_a_run_says_how_many_calls_it_needed_and_had(world, kind):
    folder = findings_write.cache_dir(world.home)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "findings-calls.json").write_text(json.dumps({kind: [world.clock - 60] * 18}))
    done = findings_write.run(world.home, kind=kind)
    assert done["calls"] == 0 and "at least 3 more" in done["problem"] and "2 of the 20" in done["problem"]
    assert ("by hand" in done["problem"]) is (kind == "hand")


@pytest.mark.parametrize("kind", ["night", "hand"])
def test_the_calls_of_a_run_are_the_persons_number(world, monkeypatch, kind, noted):  # noqa: F811
    monkeypatch.setenv(f"SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_CALLS_{'PER_NIGHT' if kind == 'night' else 'BY_HAND'}", "4")
    checks(world, ["The steward"])
    done = findings_write.run(world.home, kind=kind)
    assert (done["calls"], done["reason"]) == (3, "call_limit") and world.sessions.kinds == ["write", "rows", "text"]
    assert "1 of the 4" in done["problem"]
    assert (4, 0, 3, True) in [n[:4] for n in noted[findings_write.CALLS[kind]]]


def test_nothing_of_the_mending_is_carried_to_another_run(world):
    """A repair came back, and then the login was gone. The offer waits as it was written, and all of it is judged again."""
    world.write(offer(lead=f"One a. Two a. {LAST}"))
    checks(world, ["Two"])
    mends(world, f"One a. Two b. {LAST}")
    plain = world.sessions.does["text"]
    world.sessions.does["text"] = lambda p: plain(p) if world.sessions.kinds.count("text") == 1 else _no_login()
    assert world.night()["reason"] == "no_model"
    waits, = world.cache("findings-pending.json")["offers"]
    assert waits["given"]["text"]["lead"] == f"One a. Two a. {LAST}" and waits.keys() == {"id", "given", "denied", "why", "nights"}
    world.next_night()
    world.sessions.sent.clear()
    checks(world, [])
    assert world.night()["kept"] == 1 and world.sessions.kinds == ["rows", "text"]
    assert "HELD" not in asked_about(world, 0) and world.one()["shown"]["lead"] == f"One a. Two a. {LAST}"


def _no_login():
    raise CallFailed("No login.", environment=True)


@pytest.mark.parametrize("spent, kinds", [(15, ["write", "rows", "text", "repair", "text"]), (17, ["write", "rows", "text"])])
def test_a_finding_the_ceiling_cut_short_is_refused_and_may_be_offered_again(world, spent, kinds):
    folder = findings_write.cache_dir(world.home)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "findings-calls.json").write_text(json.dumps({"night": [world.clock - 60] * spent}))
    world.write(offer(HEADS[0], lead=f"One a. Two a. {LAST}"), offer(HEADS[1]))
    checks(world, ["One", "Two"], ["Two"])
    mends(world, f"One b. Two b. {LAST}")
    done = world.night()
    assert world.sessions.kinds == kinds and (done["kept"], done["refused"], done["reason"]) == (1, 1, "call_limit")
    assert world.cache("findings-pending.json") == {} and done["wrote"] is False
    world.next_night()
    world.sessions.sent.clear()
    checks(world, [])
    world.write(offer(HEADS[0]))
    assert world.night()["kept"] == 1 and world.sessions.kinds == ["write", "rows", "text"]


def test_a_standing_finding_that_was_faulted_goes_when_the_ceiling_is_reached(world):
    world.write(offer(lead=f"One a. Two a. Three a. {LAST}"))
    world.night()
    row = world.one()
    world.more()
    world.write()
    world.next_night()
    world.sessions.sent.clear()
    checks(world, ["One", "Two", "Three"], ["Two", "Three"])
    mends(world, f"One b. Two b. Three b. {LAST}")
    folder = findings_write.cache_dir(world.home)
    booked = json.loads((folder / "findings-calls.json").read_text())
    (folder / "findings-calls.json").write_text(json.dumps({**booked, "night": [world.clock - 60] * 15}))
    done = world.night()
    assert done["checked"][row["id"]]["result"] == "withdrawn" and world.one() == row and world.book().closed(row) == "evidence"


def test_a_standing_finding_is_finished_in_one_night_too(world):
    world.write(offer(lead=f"One a. Two a. Three a. {LAST}"))
    world.night()
    world.more()
    world.write()
    world.next_night()
    world.sessions.sent.clear()
    checks(world, ["One", "Two", "Three"], ["Two", "Three"], ["Three"], [])
    mends(world, *(f"One {c}. Two {c}. Three {c}. {LAST}" for c in "bcd"))
    done = world.night()
    assert done["calls"] == 9 and world.one()["version"] == 2 and world.one()["shown"]["lead"] == f"One d. Two d. Three d. {LAST}"


def asked_about(world, n):
    """The n-th check's sentences, without its instructions and rows."""
    return blocks(world.sessions.prompt("text", n))[0].split("ITS ROWS")[0]


def numbered(world, n):
    return re.findall(r"^\d+\. (.*)$", asked_about(world, n).split("NO LONGER THERE")[0], re.M)


def repairs(world, change):
    """Each repair changes the offer as *change* says."""
    def repair(prompt):
        reply = world.sessions.repair(prompt)
        for f in reply["findings"]:
            change(f)
        return reply
    world.sessions.does["repair"] = repair


CHOSEN = {"kind": "moments", "rule": {"chosen": True, "from": {"of": A, "side": "against"}}}
RANK = {"subject": A, "measure": "decisions", "window": ["2026-11-01", "2026-11-30"]}


def _example(f):
    f["sets"]["b"]["ids"] = [AGAINST[7]]


def _reversed(f):
    f["sets"]["c"]["rule"]["result"] = "reversed"


def _rank(f):
    f["ranks"]["p"]["result"] = "reversed"


def _no_exhibit(f):
    f["exhibits"].pop(0)  # both of its sets are counted in the text, and stay


def _nothing(f):
    pass


@pytest.mark.parametrize("change, held", [(_example, False), (_reversed, False), (_rank, False), (_no_exhibit, False), (_nothing, True)])
def test_a_verdict_stands_only_while_everything_beside_the_sentence_is_the_same(world, change, held):
    """Each keeps every conclusion and every word, and changes what the words are held against."""
    given = offer(lead="The steward went by it in {count:c} decisions, {rank:p}. It is {count:a} against {count:b}. Two is not.", readings={})
    given["sets"]["b"] = {**CHOSEN, "ids": [AGAINST[0]]}
    given["ranks"] = {"p": {**RANK, "result": "stood"}}
    given["exhibits"] = [{"kind": "pie", "of": A, "sets": ["a", "b"]}, {"kind": "cases", "sets": ["p"]}]
    given["sets"]["p"] = {"kind": "predictions", "rule": {}}
    world.write(given)

    def mend(f):
        change(f)
        f["text"]["lead"] = f["text"]["lead"].replace("Two is not.", "Two is mended.")
    repairs(world, mend)
    checks(world, ["Two is not"], [])
    assert world.night()["kept"] == 1
    assert any(line.startswith("HELD") for line in numbered(world, 1)) is held
    assert world.sessions.prompt("text", 1).count("NO LONGER THERE\n") == held


@pytest.mark.parametrize("before, after, asked", [
    ("You waited. Faulty words.", "You waited. You waited.", ["You waited."]),
    ("You clamped the shelf. Then you glued it. Faulty words.", "Then you glued it. You clamped the shelf.", ["one of them"]),
    ("You waited. Faulty words.", "You waIted.", ["You waIted."]),
    ("You waited. Faulty words. You glued it.", "You waited. You glued it.", [])],
    ids=["said twice", "moved", "another capital", "one taken out"])
def test_a_verdict_belongs_to_one_sentence_in_its_place(world, before, after, asked):
    world.write(offer(lead=before))
    checks(world, ["Faulty"], [])
    mends(world, after)
    assert world.night()["kept"] == 1
    new = [line.removeprefix("(lead) ") for line in numbered(world, 1) if not line.startswith("HELD")]
    assert len(new) == 1 if asked == ["one of them"] else new == asked
    if asked == ["one of them"]:
        assert f"- (lead) {new[0]}" in asked_about(world, 1).split("NO LONGER THERE")[1]  # it is gone from where it held


def test_words_that_failed_in_one_place_have_not_held_in_another(world):
    world.write(offer(lead="You waited. You waited."))

    def text(prompt):
        reply = world.sessions.text(prompt)
        if world.sessions.kinds.count("text") == 1:
            reply["findings"][0]["sentences"][3]["verdict"] = "more"
        return reply
    world.sessions.does["text"] = text
    mends(world, "You waited.")
    assert world.night()["kept"] == 1 and "(lead) You waited." in numbered(world, 1)


WINDOWED = {"kind": "decisions", "ids": ["case-00000001"],
            "rule": {"chosen": True, "from": {"of": A, "window": ["2026-11-10", "2026-11-11"]}}}


@pytest.mark.parametrize("window, slot, held", [(True, "last", False), (True, "first", False), (False, "last", True)],
                         ids=["another date", "the same date from the other end", "only a sentence goes"])
def test_a_verdict_does_not_cover_other_rows_behind_the_same_pick(world, window, slot, held):
    """The pick stays, and what it was picked from does not: the check is shown the pick and a count."""
    given = offer(lead="The last of the {count:c} decisions was on {last:c}. Faulty words.")
    given["sets"]["c"] = json.loads(json.dumps(WINDOWED))
    world.write(given)

    def mend(f):
        f["text"]["lead"] = f"The last of the {{count:c}} decisions was on {{{slot}:c}}."
        if window:
            f["sets"]["c"]["rule"]["from"]["window"] = ["2026-11-11", "2026-11-12"]
    repairs(world, mend)
    checks(world, ["Faulty"], ["The last of"] if window else [])
    assert world.night()["kept"] == held
    assert [line.startswith("HELD") for line in numbered(world, 1)] == [held] * 4


@pytest.mark.parametrize("part", ["sets", "ranks", "readings", "exhibits", "question"])
def test_the_ground_has_all_that_was_authored_but_the_sentences(world, part):
    world.night()
    row, stock = world.one(), findings.stock(world.home)
    changed = {"sets": {**row["sets"], "a": {**row["sets"]["a"], "rule": {"of": A, "side": "for", "chosen": None}}}, "ranks": {"p": RANK},
               "readings": {}, "exhibits": row["exhibits"][::-1] * 2, "question": ASKED}[part]
    ground = findings_write._ground(stock, row, row, [])
    assert findings_write._ground(stock, {**row, part: changed}, row, []) != ground
    assert findings_write._ground(stock, {**row, "text": {}, "issue": "Other."}, row, []) == ground
    marks = {**row["sets"]["a"]["marks"], LATE: "another"}
    assert findings_write._ground(stock, row, {**row, "sets": {**row["sets"], "a": {**row["sets"]["a"], "marks": marks}}}, []) != ground


@pytest.mark.parametrize("by", ["the check", "the repair"])
@pytest.mark.parametrize("what", ["the reason", "a moment"])
def test_a_no_that_the_ledger_has_overtaken_ends_nothing(world, monkeypatch, what, by):
    """What was faulted is not what is there by the time it would be taken off."""
    world.entry["because"] = "You trust US suppliers."
    world.write(offer(lead=f"It says {{reason:{A}}}."))
    world.night()
    row = world.one()
    world.entry["because"] = "You trust us suppliers."
    world.next_night()
    world.write()
    if by == "the check":
        monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "0")

    def meanwhile():
        if what == "the reason":
            world.entry["because"] = "You trust US suppliers"  # due all the same: the full stop is gone
        else:
            world.more()

    def text(prompt):
        if by == "the check":
            meanwhile()
        return world.sessions.text(prompt, faulty={(1, "lead")})

    def repair(_prompt):
        meanwhile()
        return {"findings": [{"n": 1, "drop": True}]}
    world.sessions.does.update(text=text, repair=repair)
    done = world.night()
    assert done["checked"][row["id"]]["result"] == "could_not" and world.book().closed(row) is None and world.one() == row
    world.next_night()
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "lead")})
    world.sessions.does["repair"] = lambda _p: {"findings": [{"n": 1, "drop": True}]}
    assert world.night()["checked"][row["id"]]["result"] == "withdrawn"  # the same no on what is there does


def one_sided():
    given = offer(lead="You always ask for one.", readings={})
    given["sets"].pop("b")
    given["exhibits"] = [{"kind": "one_side", "of": A, "sets": ["a"]}]
    return given


@pytest.mark.parametrize("late", [False, True])
def test_a_drop_counts_on_the_rows_the_repair_was_shown(world, late):
    """Code found that the text cannot be put together any more, and no check has seen it this time."""
    world.entry["against"] = []
    given = one_sided()
    given["sets"]["p"] = {"kind": "predictions", "rule": {}}
    given["exhibits"].append({"kind": "cases", "sets": ["p"]})  # this one can still be shown
    world.write(given)
    world.night()
    row = world.one()
    world.more()
    world.next_night()
    world.write()
    world.sessions.sent.clear()

    def repair(_prompt):
        if late:
            world.more("mo-000000ab")
        return {"findings": [{"n": 1, "drop": True}]}
    world.sessions.does["repair"] = repair
    assert world.night()["checked"][row["id"]]["result"] == ("could_not" if late else "withdrawn")
    assert world.sessions.kinds == ["write", "repair"]


@pytest.mark.parametrize("cut", [True, False], ids=["after a cut", "nothing cut"])
@pytest.mark.parametrize("late", [None, "a situation", "a prediction"])
def test_a_drop_counts_on_the_rows_the_repair_was_shown_after_a_cut(world, monkeypatch, cut, late):
    """The case is left out before the repair, and what the check found was found with the case in view."""
    guesses = foresight.rows(world.home)
    monkeypatch.setattr(foresight, "rows", lambda home: json.loads(json.dumps(guesses)))
    given = offer(lead="You hesitate when a clamp is loose.", readings={})
    given["exhibits"] = [{"kind": "pie", "of": A, "sets": ["a", "b"]}, {"kind": "cases", "sets": ["p"]}]
    given["sets"]["p"] = {"kind": "predictions", "rule": {"chosen": True, "from": {}}, "ids": [MISS]}
    world.write(given)
    world.night()
    row = world.one()
    world.more()
    world.next_night()
    world.write()
    world.sessions.sent.clear()
    parts = {(1, "lead"), *([(1, "exhibit 2, case 1, what was expected")] if cut else [])}
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty=parts)

    def repair(prompt):
        told, _, shown = blocks(prompt)[0].partition("WHAT IS WRONG WITH IT")
        assert ('"p"' in told.split("\n")[1]) is not cut and ("A clamp was loose." in shown) is not cut  # one offer, in all its parts
        assert ("You would wait." in told) is not cut
        if late == "a situation":
            guesses[0]["situation"] = "A clamp was tight."
        elif late:
            guesses.append({**guesses[0], "moment": "mo-000000ce", "situation": "Another clamp."})
        return {"findings": [{"n": 1, "drop": True}]}
    world.sessions.does["repair"] = repair
    assert world.night()["checked"][row["id"]]["result"] == ("could_not" if late else "withdrawn")
    assert (world.book().closed(row) is None) is bool(late) and "repair" in world.sessions.kinds


def test_a_repair_is_told_what_held_only_while_that_still_counts(world):
    """What was cut was part of what the others held against: they are all judged again, and it is told of none that it passed."""
    world.write(offer(lead="One is plain. Two is not.", question="q1"))
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "lead"), (1, "question")} if world.sessions.kinds.count("text") == 1 else ())
    world.sessions.does["repair"] = lambda p: {"findings": [{"n": 1, "drop": True}]}
    world.night()
    printed = world.sessions.prompt("repair").split("AS PRINTED")[1].split("WHAT IS WRONG")[0]
    assert "One is plain." in printed and "HELD" not in printed and ASKED["text"] not in printed


@pytest.mark.parametrize("back", [False, True])
def test_evidence_that_is_gone_ends_a_finding_only_while_it_is_gone(world, monkeypatch, back):
    """It said that nothing speaks against the conclusion, and something does, without any verdict on the text."""
    world.entry["against"] = []
    world.write(one_sided())
    world.night()
    row = world.one()
    world.more()
    world.next_night()
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "0")
    real = findings.commit

    def commit(*args, **kw):
        if back:
            world.entry["against"] = []
            world.entry["moments"].append(LATE)
        return real(*args, **kw)
    monkeypatch.setattr(findings, "commit", commit)
    assert world.night()["checked"][row["id"]]["result"] == ("could_not" if back else "withdrawn")
    assert (world.book().closed(row) is None) is back


@pytest.mark.parametrize("before, bad, after", [
    ("You clamped it. Then you glued it.", "You clamped it.", "Then you glued it. You clamped it."),
    ("You clamped it. Then you glued it.", "Then you glued it.", "Then you glued it. You clamped it."),
    ("One. You clamped it. Two. Then you glued it.", "Two.", "Then you glued it. One. You clamped it.")])
def test_a_sentence_is_held_or_no_longer_there_and_never_both(world, before, bad, after):
    world.write(offer(lead=before))
    checks(world, [bad], [])
    mends(world, after)
    assert world.night()["kept"] == 1
    held = {line.removeprefix("HELD ") for line in numbered(world, 1) if line.startswith("HELD")}
    asked = {line for line in numbered(world, 1) if not line.startswith("HELD")}
    gone = {line.removeprefix("- ") for line in asked_about(world, 1).partition("NO LONGER THERE")[2].split("\n") if line.startswith("- ")}
    assert not held & gone and f"(lead) {bad}" not in held and gone
    assert asked >= {g for g in gone if g.removeprefix("(lead) ") in after}  # what moved has a new verdict


def test_a_ceiling_reached_on_a_standing_finding_is_no_finished_read(world):
    world.write(offer(lead=f"One a. Two a. Three a. {LAST}"))
    world.night()
    row = world.one()
    world.more()
    world.write()
    world.next_night()
    world.sessions.sent.clear()
    checks(world, ["One", "Two", "Three"], ["Two", "Three"])
    mends(world, f"One b. Two b. Three b. {LAST}")
    file = findings_write.cache_dir(world.home) / "findings-calls.json"
    file.write_text(json.dumps({**json.loads(file.read_text()), "night": [world.clock - 60] * 15}))
    done = world.night()
    assert (done["reason"], done["wrote"], world.book().runs[-1]["wrote"]) == ("call_limit", False, False)
    world.next_night()
    world.clock += 7 * 86400
    world.sessions.sent.clear()
    assert "write" in (world.night(), world.sessions.kinds)[1] and world.book().closed(row) == "evidence"


@pytest.mark.parametrize("heard", [True, False], ids=["it was faulted", "nothing was heard of it"])
def test_a_finding_the_ceiling_cut_short_does_not_make_way_in_that_run(world, monkeypatch, heard):
    """One that was faulted ends for that, and one that the check never reached stays."""
    world.write(*(offer(head, lead=f"One {n}. Two {n}. {LAST}") for n, head in enumerate(HEADS[:4])))
    world.night()
    if not heard:  # not all of them fit into one check, and there is no second
        monkeypatch.setitem(findings_write.LIMITS, "text", int(len(world.sessions.prompt("text")) * 0.75))
    world.more()
    world.next_night("2027-01-12T12:00:00Z")
    world.clock += 9 * 86400
    world.write(offer(HEADS[4]))
    world.sessions.sent.clear()
    checks(world, *([["One", "Two"], ["Two"]] if heard else [[]]))
    mends(world, f"One b. Two b. {LAST}")
    file = findings_write.cache_dir(world.home) / "findings-calls.json"
    file.write_text(json.dumps({"night": [world.clock - 60] * (15 if heard else 17)}))
    done = world.night()
    results = [c["result"] for c in done["checked"].values()]
    assert set(results) == ({"withdrawn"} if heard else {"kept", "could_not"}) and len(results) == 4
    assert [e["why"] for e in world.book().ends.values()] == ["evidence"] * (4 if heard else 0)
    assert (done["kept"], done["refused"], done["wrote"]) == ((1, 0, False) if heard else (0, 1, False))


def test_two_stored_texts_that_differ_in_a_mark_are_two(world):
    """The code's own marks can stand in a stored text, and are shown so that nobody takes one for the other."""
    world.entry.update(because="Hold [here]", limits="Hold ⟦here⟧")
    world.write(offer(lead=f"It says {{reason:{A}}}. Faulty words."))
    checks(world, ["Faulty"], [])
    mends(world, f"It says {{limits:{A}}}.")
    assert world.night()["kept"] == 1
    assert "(lead) It says ⟦“Hold [here]”⟧." in numbered(world, 0)
    assert "(lead) It says ⟦“Hold \\u27e6here\\u27e7”⟧." in numbered(world, 1)


def test_a_stored_text_cannot_pass_for_another_numbered_sentence(world):
    world.entry["because"] = "You said so.\n9. (lead) And more."
    world.write(offer(lead=f"It says {{reason:{A}}}."))
    world.night()
    assert len(numbered(world, 0)) == 4 and "\\n9. (lead) And more." in numbered(world, 0)[2]


def test_the_ground_is_everything_shown_but_the_sentences(world):
    """What was found of a prediction, how a finding ended, a vote and a reader's word are in it. A rewording is not."""
    given = offer()
    given["sets"]["p"] = {"kind": "predictions", "rule": {}}
    given["exhibits"].append({"kind": "cases", "sets": ["p"]})
    world.write(given)
    world.night()
    row, stock = world.one(), findings.stock(world.home)
    ground = findings_write._ground(stock, row, row, [])
    assert findings_write._ground(stock, row, {**row, "text": {**row["text"], "lead": "Other."}, "filled": {}, "shown": {
        **row["shown"], "lead": "Other.", "headline": "Other."}}, []) == ground
    assert findings_write._ground(stock, row, row, ["a flood"]) != ground
    r = row["readings"]["r"]
    assert findings_write._ground(stock, row, {**row, "readings": {"r": {**r, "yes": [*r["yes"][1:], r["no"][0]], "no": [r["yes"][0], *r["no"][1:]]}}}, []) != ground
    for change in (lambda s: s.predictions[MISS].update(verdict="partly"), lambda s: s.predictions[MISS].update(blind=True),
                   lambda s: s.predictions[MISS]["outcome"].update(text="Another."), lambda s: s.moments[AGAINST[0]].update(situation="Another."),
                   lambda s: s.entries[A].update(because="You Said so."), lambda s: s.decisions["case-00000001"].update(result="stood")):
        stock = findings.stock(world.home)
        before = findings_write._ground(stock, row, row, [])
        change(stock)
        assert findings_write._ground(stock, row, row, []) != before


@pytest.mark.parametrize("which", ["reason", "limits"])
def test_a_quoted_text_that_changed_by_one_letter_is_not_stored_as_it_was(world, which):
    key = {"reason": "because", "limits": "limits"}[which]
    world.entry[key] = "You trust US suppliers."
    world.write(offer(lead=f"It says {{{which}:{A}}}."))

    def text(prompt):
        world.entry[key] = "You trust us suppliers."
        return world.sessions.text(prompt)
    world.sessions.does["text"] = text
    assert (world.night()["kept"], world.book().findings) == (0, {})
    world.next_night()
    assert world.night()["kept"] == 1 and "“You trust us suppliers.”" in world.one()["shown"]["lead"]
    world.entry[key] = "You trust US suppliers."  # and one that stands is brought up to date
    row = world.one()
    gone, added = findings.changes(findings.stock(world.home), row)
    assert (gone, added) == ([], [A])
    world.sessions.does.pop("text")
    world.write()
    world.next_night()
    world.night()
    assert "“You trust US suppliers.”" in world.one()["shown"]["lead"] and world.one()["version"] == 2


@pytest.mark.parametrize("undone", [[{"s": 1, "why": "Now it does not."}], None], ids=["a sentence that was not held", "no list"])
def test_a_check_that_undoes_what_was_not_held_ends_nothing(world, monkeypatch, undone):
    world.night()
    row = world.one()
    world.more()
    world.next_night()
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "0")

    def text(prompt):
        reply = world.sessions.text(prompt, faulty={(1, "lead")} if undone is None else ())
        f = reply["findings"][0]
        f.update(undone=undone) if undone else f.pop("undone")
        return reply
    world.sessions.does["text"] = text
    done = world.night()
    assert (done["checked"][row["id"]]["result"], done["reason"]) == ("could_not", "unusable") and world.book().closed(row) is None


def test_a_sentence_undone_twice_is_no_answer(world):
    def text(prompt):
        if "HELD (headline)" not in prompt:
            return world.sessions.text(prompt, faulty={(1, "lead")})
        reply = world.sessions.text(prompt)
        reply["findings"][0]["undone"] = [{"s": 1, "why": "Now it does not."}] * 2
        return reply
    world.sessions.does["text"] = text
    repairs(world, lambda f: f["text"].update(lead=f["text"]["lead"] + " You waited."))
    done = world.night()
    assert (done["kept"], done["refused"], done["no_verdict"], done["reason"]) == (0, 0, 1, "unusable")


@pytest.mark.parametrize("faults, to_them, count", [((["One"], ["One"]), (False, True), 1), ((["One", "Two"], ["Two"], []), (True, False, True), 2)])
def test_only_sentences_are_counted_for_going_on(world, faults, to_them, count):
    """Whether the whole speaks to the person is a reason to mend, and no sentence."""
    world.write(offer(lead=f"One a. Two a. {LAST}"))
    checks(world, *faults)
    mends(world, *(f"One {c}. Two {c}. {LAST}" for c in "bcd"))
    plain = world.sessions.does["text"]

    def text(prompt):
        reply = plain(prompt)
        reply["findings"][0]["to_them"] = to_them[min(world.sessions.kinds.count("text"), len(to_them)) - 1]
        return reply
    world.sessions.does["text"] = text
    assert (world.night()["kept"], world.sessions.kinds.count("repair")) == (count - 1, count)


@pytest.mark.parametrize("how", ["why", "outside", "undone"])
def test_what_a_check_says_is_cut_before_it_goes_to_the_repair(world, how):
    long = "It is otherwise. " * 10_000

    def text(prompt):
        n = world.sessions.kinds.count("text")
        reply = world.sessions.text(prompt, faulty={(1, "lead")} if n == 1 else ())
        f = reply["findings"][0]
        if n == 1 and how == "outside":
            f["sentences"][0]["outside"] = [long]
        if n == 1:
            f["sentences"][2]["why"] = long
        if n == 2 and how == "undone":
            f["undone"] = [{"s": 1, "why": long}]
        return reply
    world.sessions.does["text"] = text
    repairs(world, lambda f: f["text"].update(lead="You waited."[:11 - world.sessions.kinds.count("repair")] + "."))
    world.write(offer(lead="You wait."))
    done = world.night()
    assert "repair" in world.sessions.kinds and done["offered"] == 1 and done["no_verdict"] == 0
    assert all(p.count("It is otherwise.") < 100 for k, p in world.sessions.sent if k == "repair")


@pytest.mark.parametrize("which, limit", [("rows", 2_300), ("text", 3_000), ("repair", 3_000)])
def test_an_offer_that_cannot_fit_alone_is_refused_once(world, monkeypatch, which, limit):
    """It would wait for ever, and nothing new would be written meanwhile."""
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, "lead")})
    monkeypatch.setitem(findings_write.LIMITS, which, limit)
    done = world.night()
    assert (done["kept"], done["refused"], done["wrote"]) == (0, 1, True) and world.cache("findings-pending.json") == {}
    assert which not in world.sessions.kinds
    world.more()
    world.next_night()
    assert world.night()["wrote"] and world.sessions.kinds.count("write") == 2


def test_the_block_a_check_gets_is_measured_whole(world, monkeypatch):
    """What is no longer there counts too, and can make the second one the longer."""
    world.write(offer(lead=f"Faulty words{' and more' * 40}. {LAST}"))
    checks(world, ["Faulty"], [])
    mends(world, f"Better words{' and more' * 40}. {LAST}")

    def kept():
        world.next_night()
        world.sessions.sent.clear()
        return findings_write.run(world.home, kind="hand", dry=True)["kept"]
    assert kept() == 1
    first, second = (len(blocks(world.sessions.prompt("text", n))[0].split("\n\nAll of the above")[0].strip()) for n in (0, 1))
    assert second > first
    for limit, stays in ((second, 1), (second - 1, 0)):
        monkeypatch.setattr(findings_write, "ONE_CHECK", limit)
        assert kept() == stays


@pytest.mark.parametrize("which, stored, why", [("reason", "You said so. " * 80, "characters long as printed"),
                                                ("limits", "Except here. " * 80, "characters long as printed"),
                                                ("reason", "The key is ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8", None),
                                                ("limits", "The key is ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8", None)])
def test_a_stored_text_is_printed_only_when_it_may_be(world, which, stored, why):
    world.entry["because" if which == "reason" else "limits"] = stored
    world.write(offer(lead=f"It says {{{which}:{A}}}."))
    mends(world, LAST)
    assert world.night()["kept"] == (why is not None)
    if why:
        assert why in world.sessions.prompt("repair").split("WHAT IS WRONG")[1] and world.one()["shown"]["lead"] == LAST
    else:
        assert "text" not in world.sessions.kinds and world.book().findings == {}


def test_the_writer_is_told_which_offers_take_the_places():
    told = findings_write._ask(4)
    assert "the one most worth telling\nfirst" in told and "the\nfirst of them take the places" in told and "last" not in told.split("Answer with")[0]


def test_a_check_from_a_file_has_the_ceiling_of_a_run_by_hand(world, tmp_path, monkeypatch):
    """What it did not get to has no verdict, and the message names that ceiling and not the night's."""
    file = tmp_path / "offers.json"
    file.write_text(json.dumps([offer(f"You keep jar number {n}.") for n in "abc"]))
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_CALLS_BY_HAND", "3")
    folder = findings_write.cache_dir(world.home)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "findings-calls.json").write_text(json.dumps({"hand": [world.clock - 60]}))
    fixed = len(findings_write.CHECK) + len(findings_write._CHECKED) + len(call.SESSION_OPENING)
    monkeypatch.setitem(findings_write.LIMITS, "text", fixed + 5_500)
    done = findings_write.run(world.home, kind="hand", check_only=file)
    assert (done["kept"], done["refused"], done["no_verdict"], done["reason"]) == (1, 0, 2, "call_limit")
    assert "by hand" in done["problem"] and "night" not in done["problem"]


# ------------------------------------------------------------------- stored words and the ask


def test_the_stored_reason_and_limits_come_in_by_slot(world):
    world.entry["limits"] = "Except when you are in a hurry."
    world.write(offer(lead=f"The conclusion is {{title:{A}}}. The reason stored with it is {{reason:{A}}}. It has a limit: {{limits:{A}}}."))
    assert world.night()["kept"] == 1
    assert world.one()["shown"]["lead"] == ("The conclusion is “You want a test fit before the glue.” The reason stored with it is “You said so.” "
                                            "It has a limit: “Except when you are in a hurry.”")
    assert "The reason stored with it is ⟦“You said so.”⟧." in world.sessions.prompt("text")
    world.entry["because"] = "You said so twice."
    world.next_night()
    world.night()
    assert "“You said so twice.”" in world.one()["shown"]["lead"] and not world.book().ends


def test_a_reason_of_a_conclusion_named_nowhere_else_is_rested_on(world):
    world.write(offer(lead=f"The other one has its reason: {{reason:{B}}}."))
    assert world.night()["kept"] == 1 and set(world.one()["rests_on"]) == {A, B}


def test_a_slot_for_limits_that_are_not_there_goes_to_the_repair(world):
    world.write(offer(lead=f"It has a limit: {{limits:{A}}}."))
    mends(world, LAST)
    assert world.night()["kept"] == 1 and "no limits" in world.sessions.prompt("repair").split("WHAT IS WRONG")[1].split("ITS ROWS")[0]


def test_a_retold_reason_is_faulted_like_any_other_sentence(world):
    """A slot is what brings stored words in. In other words they are a claim, and no code lets that through."""
    world.write(offer(lead=f"You named every shelf as the reason. {LAST}"))
    checks(world, ["You named every shelf"])
    assert world.night()["kept"] == 0
    for told in (world.sessions.prompt("write"), world.sessions.prompt("repair")):
        assert "{reason:um-...}" in told and "{limits:um-...}" in told and '"that conclusion"' in told and "never retell" in told


@pytest.mark.parametrize("standing, free, most", [(0, "has 4 free places", 6), (3, "has 1 free place", 3)])
def test_the_ask_names_the_free_places(world, standing, free, most):
    if standing:
        world.write(*(offer(head) for head in HEADS[:standing]))
        world.night()
        world.more()
        world.next_night()
    world.write(*(offer(f"You keep jar number {c}.") for c in "abcdefgh"))
    done = world.night()
    asked = world.sessions.prompt("write", -1).split("All of the above")[1]
    assert free in asked and f"up to {most}" in asked and "by itself" in asked and "none" in asked.lower()
    assert done["offered"] == most and done["kept"] == 4 - standing
    heads = [r["shown"]["headline"] for r in world.book().findings.values()][standing:]
    assert heads == [f"You keep jar number {c}." for c in "abcd"[:4 - standing]]  # the writer's order decides


def test_a_place_that_can_be_made_counts_as_free(world):
    world.write(*(offer(head) for head in HEADS[:4]))
    world.night()
    world.more()
    world.next_night("2027-01-12T12:00:00Z")
    world.clock += 9 * 86400
    world.write()
    world.night()
    assert "has 4 free places" in world.sessions.prompt("write", -1)
