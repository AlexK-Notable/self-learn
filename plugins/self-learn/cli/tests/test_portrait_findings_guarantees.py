"""Four guarantees of the job that writes findings, held through every way a
night can go wrong at every call it makes:

A. nothing is stored that did not pass; B. only a whole "no" ends a finding
that stands; C. a finding is stored once; D. a booking is a call that may have
been sent."""

import json
import re

import pytest

from self_learn.portrait import findings, findings_write
from self_learn.portrait.call import CallFailed
from test_usage_limits import noted  # noqa: F401
from test_portrait_findings_write import AGAINST, Killed, Sessions, blocks, offer, world  # noqa: F401  (a fixture)

FLOOD, ALWAYS, THIN = "after a flood", "without fail", "In one of the"
SOUND, MENDED = "You trust the eye over the rule.", "You leave the clamps in the drawer."


def offers():
    """A sound finding, and one each that the check, the judge and the count have to stop."""
    always = offer(MENDED, lead="The steward went by it without fail.")
    flood = offer("You reach for the glue first.", lead="You skipped the fit. One moment came after a flood.")
    flood["readings"]["r"]["named"] = [{"id": AGAINST[0], "words": FLOOD}]
    thin = offer("You plane the edge last.", lead="In {share:r} you planed it.")
    thin["readings"]["r"]["text"] = "you planed the edge"
    return [offer(SOUND), always, flood, thin]


class Replies(Sessions):
    """Right answers, but for call number *at*, or each of that kind, which goes wrong as *how* says. The
    check lets the flood and the one moment through: only code stands against those."""

    at = how = None
    case, repaired = "", False
    out = 0  # the calls that may have gone out this night

    def __call__(self, home, *, prompt, **kw):
        wrong = self.how if self.at in (len(self.sent), kw["name"].split("-")[1]) else None
        self.out += wrong != "never sent"
        reply = json.loads(super().__call__(home, prompt=prompt, **kw))
        if wrong in ("quota", "never sent"):
            failed = CallFailed("Not now.", environment=True)
            failed.sent = wrong == "quota"
            raise failed
        if wrong == "killed":
            raise Killed
        for answers in reply.values():
            if wrong == "malformed":
                answers[:] = [{}]
            elif wrong in ("first missing", "last missing"):
                answers.pop(0 if wrong == "first missing" else -1)
        return json.dumps(reply)

    def write(self, prompt):
        return {"findings": offers()}

    def rows(self, prompt):
        reply = super().rows(prompt)
        for s, block in zip(reply["sentences"], prompt.split("SENTENCE ")[1:], strict=True):
            if "planed" in block.split("\n")[0]:
                s["moments"] = [{**m, "says": "yes" if m["id"] == AGAINST[0] else "no"} for m in s["moments"]]
        return reply

    def text(self, prompt):
        return super().text(prompt, faulty={(n, part) for n, block in enumerate(blocks(prompt), 1)
                                            for part, words in re.findall(r"^\d+\. \(([^)]+)\) (.*)$", block, re.M) if ALWAYS in words})

    def repair(self, prompt):
        """In other words each time, where that is what the case is about."""
        reply, again = super().repair(prompt), self.repaired and "reworded" in self.case
        self.repaired = True
        for f in reply["findings"]:
            f["text"] = {**f["text"], "lead": "The steward went by it.", **({"headline": "You sort the offcuts last."} if again else {})}
        return reply


def look(world, home, standing):  # noqa: F811
    """The four, on what is on disk."""
    book = findings.book(home)
    rows = [r for line in findings.path(home).read_text().splitlines() if (r := json.loads(line))["op"] == "finding"]
    assert not [said for said in (FLOOD, ALWAYS, THIN) if said in json.dumps([r["shown"] for r in rows])]  # A
    assert book.closed(book.findings[standing]) is None  # B
    stored = [(r["id"], r["version"]) for r in rows]
    heads = [r["shown"]["headline"] for r in book.findings.values()]
    assert (len(set(stored)), len(set(heads))) == (len(stored), len(heads))  # C
    file = findings_write.cache_dir(home) / "findings-calls.json"
    booked = json.loads(file.read_text())["night"] if file.exists() else []
    assert booked.count(world.clock) == world.sessions.out  # D
    return book, heads


def leaves(world, calls, kind="night"):  # noqa: F811
    """An hour ago others of these runs made all of the twenty calls but *calls*."""
    file = findings_write.cache_dir(world.home.resolve()) / "findings-calls.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    booked = json.loads(file.read_text()) if file.exists() else {}
    file.write_text(json.dumps({**booked, kind: [*booked.get(kind, []), *[world.clock - 3600] * (20 - calls)]}))


@pytest.mark.parametrize("at, how", [
    *((n, how) for n in range(5) for how in ("no calls left", "quota", "never sent", "killed", "malformed")),
    *((n, how) for n in range(1, 5) for how in ("first missing", "last missing")),
    (5, "killed before storing"), (5, "killed after storing"), (5, "killed after storing, then reworded")], ids=lambda v: str(v).replace(" ", "-"))
def test_nights_that_go_wrong_anywhere(world, monkeypatch, tmp_path, at, how):  # noqa: F811
    """Three such nights in a row, under another name of the ledger, and then two good ones."""
    home, alias, real = world.home.resolve(), tmp_path / "alias", findings.commit
    alias.symlink_to(home, target_is_directory=True)
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "14")
    monkeypatch.setattr(findings_write, "PLACES", 9)  # room for a second one of each, if one were let in
    monkeypatch.setattr(findings, "PLACES", 9)
    world.night()
    standing = world.one()["id"]
    world.more()  # it is due for a check
    world.sessions = replies = Replies()
    replies.case = how
    monkeypatch.setattr(findings_write, "answer", replies)

    def commit(*args, **kw):
        if "killed after storing" in how:
            real(*args, **kw)
        raise Killed

    for n in range(5):
        # Where storing is what goes wrong, there have to be offers that waited for it.
        now, wrong = (2, "quota") if at == 5 and n == 0 else (at, how) if n < 3 else (None, None)
        world.next_night(f"2026-12-{27 + n}T12:00:00Z")
        replies.sent.clear()
        replies.out, replies.at, replies.how, done = 0, now, wrong, None
        with monkeypatch.context() as bad:
            if wrong == "no calls left":
                leaves(world, at)
            if now == 5:
                bad.setattr(findings, "commit", commit)
            try:
                done = findings_write.run(home if n > 2 else alias, kind="night")
            except Killed:
                assert "killed" in wrong
        assert n or wrong == "no calls left" or len(replies.sent) > now  # it did go wrong there
        assert done is None or done["calls"] == replies.out
        book, heads = look(world, home, standing)
    assert {SOUND, MENDED} <= set(heads) and book.findings[standing]["version"] == 2  # and nothing sound was lost
    assert done["problem"] is None and findings._failure(home, None) is None


@pytest.mark.parametrize("how", ["malformed", "first missing", "quota", "never sent", "killed"])
def test_an_offer_that_waits_is_tried_again_on_three_later_nights(world, monkeypatch, how, noted):  # noqa: F811
    """Nobody has seen it, and whatever goes wrong with it, it does not hold up new writing for longer."""
    world.sessions = replies = Replies()
    monkeypatch.setattr(findings_write, "answer", replies)
    replies.does["write"] = lambda _p: {"findings": [offer(SOUND)]}
    replies.at, replies.how, key = "text", how, None
    for n, kind in ((0, "hand"), (0, "night"), (1, "hand"), (1, "night"), (2, "night"), (3, "night"), (4, "night")):  # twice in one evening is one night
        if n == 4 and how != "killed":
            break  # it is gone by then
        replies.sent.clear()
        if n == 4:
            replies.at = None
            replies.does["write"] = lambda _p: {"findings": []}
        try:
            findings_write.run(world.home, kind=kind)
        except Killed:
            assert how == "killed"
        waits = world.cache("findings-pending.json").get("offers")
        assert bool(waits) is (n < 3 or n == 3 and how == "killed"), (n, kind)
        key = waits[0]["id"] if waits else key
        world.clock += 86400 * (kind == "night")
    if how == "killed":
        assert replies.kinds == []  # it had its nights, and no more calls go into it
    rows = [r for line in findings.path(world.home).read_text().splitlines() if (r := json.loads(line)).get("let_go")]
    assert [[o["id"] for o in r["let_go"]] for r in rows] == [[key]] and SOUND not in json.dumps(rows) and rows[0]["wrote"] is False
    replies.at = None
    replies.does["write"] = lambda _p: {"findings": [offer(SOUND)]}
    replies.sent.clear()
    world.clock += 86400
    assert world.night()["kept"] == 1 and replies.kinds == ["write", "rows", "text"] and world.one()["id"] != key
    assert (3, 3, 3, True, 1, "findings", "dropped") in noted["user_model.findings_tries"]


@pytest.mark.parametrize("how", ["malformed", "killed"])
def test_a_waiting_offer_is_tried_once_a_night_however_many_runs_there_are(world, monkeypatch, how):  # noqa: F811
    """By hand, straight after: nothing is sent for it, it goes on waiting, and nothing new is written beside it."""
    world.sessions = replies = Replies()
    monkeypatch.setattr(findings_write, "answer", replies)
    replies.does["write"] = lambda _p: {"findings": [offer(SOUND)]}
    replies.at, replies.how = "text", how

    def go():
        replies.sent.clear()
        try:
            return findings_write.run(world.home, kind="hand")
        except Killed:
            assert how == "killed"
    for n in range(4):
        go()
        assert "text" in replies.kinds
        before = world.cache("findings-pending.json")
        if n < 3:
            for _ in range(3):
                done = go()
                waits, = world.cache("findings-pending.json")["offers"]
                was, = before["offers"]
                was["given"]["run"] = waits["given"]["run"]  # the last run that looked at it
                assert replies.kinds == [] and waits == {**was, "why": was["why"] or waits["why"]} and waits["why"]
                assert (done["calls"], done["wrote"], done["reason"], done["kept"]) == (0, False, "pending", 0)
        elif how == "killed":  # the last night: it has had them all, and goes at once
            assert go()["refused"] == 1 and replies.kinds == []
        world.clock += 86400
    assert world.cache("findings-pending.json") == {}


def test_a_night_without_calls_left_is_no_try(world, monkeypatch):  # noqa: F811
    world.sessions = replies = Replies()
    monkeypatch.setattr(findings_write, "answer", replies)
    replies.does["write"] = lambda _p: {"findings": [offer(SOUND)]}
    replies.at, replies.how = "text", "quota"
    world.night()
    replies.at = None
    for _ in range(5):
        world.next_night()
        leaves(world, 1)
        assert world.night()["reason"] == "call_limit"
    world.next_night()
    assert world.night()["kept"] == 1


def test_the_most_a_week_of_nights_can_take(world, monkeypatch):  # noqa: F811
    """Two writing runs, and an offer that is mended to the last and then has no usable answer, every night. 02 names the ceiling, 140."""
    world.sessions = replies = Replies()
    monkeypatch.setattr(findings_write, "answer", replies)
    words = ["One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"]
    lead = " ".join([*(f"{w} {{0}}." for w in words), "The steward went by it."])

    def text(prompt):
        n = replies.kinds.count("text")
        if n == (9 if "write" in replies.kinds else 10):  # the last there are calls for
            return {"findings": []}
        reply = replies.__class__.text(replies, prompt)
        for f, block in zip(reply["findings"], blocks(prompt), strict=True):
            said = dict(re.findall(r"^(\d+)\. \([^)]+\) (.*)$", block, re.M))
            for s in f["sentences"]:
                s["verdict"] = "more" if any(w in said[str(s["s"])] for w in words[n - 1:]) else "holds"
        return reply

    def repair(prompt):
        reply = Sessions.repair(replies, prompt)
        for f in reply["findings"]:
            f["text"]["lead"] = lead.format("bcdefghijkl"[replies.kinds.count("repair")])
        return reply
    replies.does.update(text=text, repair=repair, write=lambda _p: {"findings": [offer(SOUND, lead=lead.format("a"))]})
    spent = []
    for _ in range(7):
        replies.sent.clear()
        spent.append(world.night()["calls"])
        world.next_night()
    assert spent == [19, 20, 20, 20, 19, 20, 20] and sum(spent) == 138
