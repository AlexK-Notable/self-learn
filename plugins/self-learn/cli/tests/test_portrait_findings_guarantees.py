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


@pytest.mark.parametrize("at, how", [
    *((n, how) for n in range(5) for how in ("no calls left", "quota", "never sent", "killed", "malformed")),
    *((n, how) for n in range(1, 5) for how in ("first missing", "last missing")),
    (5, "killed before storing"), (5, "killed after storing"), (5, "killed after storing, then reworded")], ids=lambda v: str(v).replace(" ", "-"))
def test_nights_that_go_wrong_anywhere(world, monkeypatch, tmp_path, at, how):  # noqa: F811
    """Three such nights in a row, under another name of the ledger, and then two good ones."""
    home, alias, real = world.home.resolve(), tmp_path / "alias", findings.commit
    alias.symlink_to(home, target_is_directory=True)
    monkeypatch.setattr(findings_write, "OFFERS", 4)
    monkeypatch.setattr(findings_write, "WRITES", 99)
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
                bad.setitem(findings_write.CALLS, "night", at)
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


@pytest.mark.parametrize("how, goes", [("malformed", True), ("first missing", True), ("quota", False), ("never sent", False),
                                       ("killed", False), ("no calls left", False), ("no room", False)])
def test_an_offer_is_let_go_after_three_nights_of_useless_answers(world, monkeypatch, how, goes):  # noqa: F811
    """Nobody has seen it. A night on which the model was not asked about it is none of the three."""
    world.sessions = replies = Replies()
    monkeypatch.setattr(findings_write, "answer", replies)
    replies.does["write"] = lambda _p: {"findings": [offer(SOUND)]}
    for n, kind in ((0, "hand"), (0, "night"), (1, "hand"), (1, "night"), (2, "night")):  # twice in one evening is one night
        replies.at, replies.how = "text", how if goes or replies.sent else "quota"
        with monkeypatch.context() as bad:
            if replies.sent and how in ("no calls left", "no room"):
                bad.setitem(*((findings_write.CALLS, kind, 1) if how == "no calls left" else (findings_write.LIMITS, "text", 5_000)))
            try:
                findings_write.run(world.home, kind=kind)
            except Killed:
                assert how == "killed"
        waits = world.cache("findings-pending.json").get("offers")
        assert bool(waits) is not (goes and n == 2)
        key = waits[0]["id"] if waits else key
        world.clock += 86400 * (kind == "night")
    rows = list(map(json.loads, findings.path(world.home).read_text().splitlines())) if goes else []
    assert [[o["id"] for o in r["let_go"]] for r in rows] == [[key]] * goes and SOUND not in json.dumps(rows)
    replies.at = None
    replies.sent.clear()
    assert world.night()["kept"] == 1
    assert replies.kinds == ["write"] * goes + ["rows", "text"] and (world.one()["id"] == key) is not goes
