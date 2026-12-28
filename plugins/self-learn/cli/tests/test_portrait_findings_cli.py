"""Findings from the command line, and the whole way round on one ledger:
written, talked over, changed, settled, passed by and taken back.

What would hurt: an agent acting on a finding in the person's name, a dry run
that stores something, or a finding that is lost, or stands on the page
unchanged, once the person has said something about it."""

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn import ask, cli, user_model
from self_learn.portrait import discuss, distil, findings, findings_write, foresight, moments, outcomes, page, view
from self_learn.portrait.call import CallFailed
from self_learn.primitives import chrono, locks
from test_portrait import home, model, proposal, seed  # noqa: F401  (home is a fixture)
from test_portrait_discuss import drafted, line
from test_portrait_findings_write import Sessions

FIXTURE = json.loads((Path(__file__).resolve().parents[4] / "docs/specs/self-learn/fixtures/user-findings.json").read_text())
TITLES = ["You want a dry fit before the glue", "You label every jar", "You sharpen before you cut",
          "You keep the offcuts", "You sand by hand"]
AGENT = "CLAUDECODE"
NEW_WORDS = "You want a dry fit before the glue on shelves"


class World:
    """Five principles, each with moments of its own, and made-up replies: a
    list for the conversation, :class:`Sessions` for the findings."""

    def __init__(self, home, monkeypatch, capsys):  # noqa: F811
        self.home, self.capsys, self.patch = home, capsys, monkeypatch
        self.day, self.minute = 22, 0
        actual = chrono.now_iso
        monkeypatch.setattr(chrono, "now_iso", lambda now=None: actual(now) if now else self.now())
        monkeypatch.setenv("SELF_LEARN_HOME", str(home))
        self.ids = seed(home, 20)
        first = self.ids[:4]
        changes = [{**proposal(self.ids)["changes"][0], "key": f"p{n}", "title": title,
                    "moments": first[:3] if n == 0 else self.ids[4 * n:4 * n + 4], "against": first[3:] if n == 0 else []}
                   for n, title in enumerate(TITLES)]
        model(monkeypatch, proposal(self.ids, changes=changes, order=[c["key"] for c in changes]))
        distil.distil(home)
        self.sessions, self.replies = Sessions(), []
        monkeypatch.setattr(ask, "summary_session", self._session)

    def _session(self, spec):
        name = spec.sidecar_key.removeprefix("portrait-")
        reply = (self.sessions(spec.ledger_home, task="", name=name, doctrine="", prompt=spec.prompt, timeout=0,
                               request=spec.usage if name.startswith(("findings-write-", "findings-repair-")) else None)
                 if name.startswith("findings-") else self.replies.pop(0))
        return SimpleNamespace(ok=True, stdout=reply, cost_usd=0)

    def principle(self, title):
        return next(e["id"] for e in user_model.show(self.home)["containers"]["F"]
                    if e["title"] == title and e["status"] == "CURRENT")

    def write(self, *offers):
        self.sessions.does["write"] = lambda _prompt: {"findings": list(offers)}

    def now(self):
        return f"2026-01-{self.day}T12:{self.minute:02}:00Z"

    def run(self, *args, code=0):
        """One command, a minute after the one before."""
        self.minute += 1
        assert cli.main(["user-model", *args]) == code
        return self.capsys.readouterr()

    def json(self, *args, code=0):
        return json.loads(self.run(*args, "--json", code=code).out)

    def read(self, **args):
        assert cli.main(["read", "user-findings", "--args", json.dumps(args)]) == 0
        return json.loads(self.capsys.readouterr().out)

    def files(self):
        return {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*")
                if p.is_file() and ".git" not in p.relative_to(self.home).parts and self.home / ".usage" not in p.parents}  # what it cost is recorded


def one_call(monkeypatch):
    """No turn makes a second call but to have an unusable draft corrected, and that one brings no evidence."""
    say = discuss.say

    def counted(*args, **kwargs):
        prompts, answer = [], discuss.answer

        def count(*a, **kw):
            prompts.append(kw["prompt"])
            return answer(*a, **kw)

        with monkeypatch.context() as patch:
            patch.setattr(discuss, "answer", count)
            result = say(*args, **kwargs)
        assert len(prompts) == 1 or len(prompts) == 2 and "cannot be used yet:" in prompts[1]
        assert not re.search(r"mo-[0-9a-f]{8} 20", prompts[-1].removeprefix(prompts[0]))
        return result

    monkeypatch.setattr(discuss, "say", counted)


@pytest.fixture
def world(home, monkeypatch, capsys):  # noqa: F811
    one_call(monkeypatch)
    return World(home, monkeypatch, capsys)


def pie(of, headline="You skip the dry fit when a shelf is small."):
    return {"issue": "Shelves that went without a dry fit.", "question": "q1", "ranks": {},
            "text": {"headline": headline, "consequence": "The steward still asks for one.",
                     "lead": "{count:a} moments speak for it, the first on {first:a}.", "settle": None},
            "sets": {"a": {"kind": "moments", "rule": {"of": of, "side": "for"}},
                     "b": {"kind": "moments", "rule": {"of": of, "side": "against"}}},
            "readings": {"r": {"set": "a", "text": "you asked for a dry fit", "named": []}},
            "exhibits": [{"kind": "pie", "of": of, "sets": ["a", "b"], "reading": "r"}]}


def plain(of, headline):
    return {"issue": headline, "question": None, "ranks": {},
            "text": {"headline": headline, "consequence": "The steward goes by this.", "lead": "{count:a} moments show it.", "settle": None},
            "sets": {"a": {"kind": "moments", "rule": {"of": of, "side": "for"}}},
            "readings": {}, "exhibits": [{"kind": "one_side", "of": of, "sets": ["a"]}]}


def same_keys(answer, example):
    """*answer* has the keys of *example* all the way down; each exhibit is held against the one of its kind."""
    if isinstance(answer, dict):
        assert answer.keys() == example.keys()
        for key, value in answer.items():
            if value is not None and example[key] is not None:
                same_keys(value, example[key])
    elif isinstance(answer, list) and answer:
        assert example, answer
        for item in answer:
            same_keys(item, next((e for e in example if isinstance(e, dict) and e.get("kind") == item.get("kind")), example[0])
                      if isinstance(item, dict) else example[0])


def test_a_run_by_hand_writes_and_its_answer_says_what_it_did(world):
    world.write(pie(world.principle(TITLES[0])))
    did = world.json("findings")
    assert did.keys() == {"run", "dry", "calls", "chars", "wrote", "offered", "kept", "refused", "no_verdict", "checked", "reason",
                          "problem", "report", "status", "message"}
    assert (did["status"], did["wrote"], did["kept"], did["calls"], did["dry"]) == ("ok", True, 1, 3, False)
    assert world.sessions.kinds == ["write", "rows", "text"]
    page = world.read()
    assert [f["headline"] for f in page["findings"]] == ["You skip the dry fit when a shelf is small."]
    assert findings.book(world.home).runs[0]["kind"] == "hand"
    again = world.run("findings")  # nothing changed since
    assert again.out == "There was nothing to write or check.\n" and len(world.sessions.sent) == 3


def test_the_outcome_is_said_once(world):
    world.write(pie(world.principle(TITLES[0])))
    said = world.run("findings")
    assert (said.out + said.err).count("1 of 1 new findings were kept.") == 1
    assert "reading 5 perspectives for findings\n" in said.out


def test_the_progress_line_counts_what_the_writer_is_sent(world):
    first = world.principle(TITLES[0])
    disc = discuss.start(world.home, "entry", first)["discussion"]
    world.replies = [drafted("Shelves.", entries=[line("a", [first], NEW_WORDS)])]
    discuss.say(world.home, disc, "Only shelves.")  # an open draft holds this one back from the writer
    user_model.revise(world.home, lambda cs: user_model.fresh_entry(cs, "D", title="You date each jar", because="Jars look alike."),
                      by="human", message="A conclusion")
    world.write()
    assert "reading 4 perspectives and 1 conclusion for findings\n" in world.run("findings", "--dry-run").out
    sent = world.sessions.prompt("write")
    assert TITLES[1] in sent and "You date each jar" in sent and f"{first} (principle)" not in sent


def test_a_dry_run_stores_nothing_and_says_where_its_report_is(world):
    world.write(pie(world.principle(TITLES[0])))
    before = world.files()
    did = world.json("findings", "--dry-run")
    assert did["dry"] and did["kept"] == 1 and world.files() == before
    assert json.loads(Path(did["report"]).read_text())["findings"][0]["result"] == "kept"
    said = world.run("findings", "--dry-run").out
    report = next(p for p in Path(did["report"]).parent.glob("findings-dry-*.json") if str(p) in said)
    assert report.is_file() and "Nothing was stored." in said and world.files() == before


def test_each_dry_report_has_a_name_of_its_own(world, monkeypatch):
    world.write()
    monkeypatch.setattr(findings_write.time, "time", lambda: 1_800_000_000.0)
    one, two = (world.json("findings", "--dry-run") for _ in range(2))
    for did in (one, two):
        assert did["run"] in Path(did["report"]).name
        assert json.loads(Path(did["report"]).read_text())["run"] == did["run"]


def test_check_only_judges_the_findings_of_a_file(world, tmp_path):
    of = world.principle(TITLES[0])
    file = tmp_path / "offers.json"
    file.write_text(json.dumps({"findings": [{**pie(of), "name": "shelf", "expect": "kept"}]}))
    world.write()
    before = world.files()
    did = world.json("findings", "--check-only", str(file))
    assert world.sessions.kinds == ["rows", "text"] and did["dry"] and world.files() == before
    found, = json.loads(Path(did["report"]).read_text())["findings"]
    assert (found["name"], found["expected"], found["result"]) == ("shelf", "kept", "kept")


def offers_file(world, tmp_path, *names):
    file = tmp_path / "offers.json"
    of = world.principle(TITLES[0])
    file.write_text(json.dumps([{**pie(of, f"You skip the dry fit for a {name}."), "name": name} for name in names]))
    return file


@pytest.mark.parametrize("missing", ["text", "one text", "rows"])
@pytest.mark.parametrize("how", ["--check-only", "--dry-run"])
def test_a_check_that_could_not_finish_is_no_success(world, tmp_path, missing, how):
    """The shelf is judged and refused wherever a verdict on it comes, and the box gets none."""
    file = offers_file(world, tmp_path, "shelf", "box")
    world.write(*json.loads(file.read_text()))
    sessions = world.sessions
    if missing == "rows":
        sessions.does["rows"] = lambda _prompt: {"sentences": []}
    else:
        def text(prompt):
            found = Sessions.text(sessions, prompt, worth_reading=False, why_not="It is thin.")["findings"]
            return {"findings": [] if missing == "text" else found[:1]}
        sessions.does["text"] = text
    before = world.files()
    did = world.json("findings", *([how, str(file)] if how == "--check-only" else [how]), code=1)
    judged = int(missing == "one text")
    assert (did["status"], did["offered"], did["kept"], did["refused"], did["no_verdict"]) == ("failed", 2, 0, judged, 2 - judged)
    assert did["problem"] == "Self-learn did not get a verdict on every finding, so this check is not complete."
    assert did["reason"] == "unusable" and world.files() == before
    report = json.loads(Path(did["report"]).read_text())
    assert (report["problem"], report["no_verdict"]) == (did["problem"], did["no_verdict"])
    assert {f["name"]: (f["result"], f["no_verdict"]) for f in report["findings"]} == {
        "shelf": ("refused", False) if judged else ("pending", True), "box": ("pending", True)}
    assert f"{2 - judged} got no verdict" in did["message"]


@pytest.mark.parametrize("how", ["--check-only", "--dry-run"])
def test_a_finding_that_was_judged_and_refused_is_a_finished_check(world, tmp_path, how):
    file = offers_file(world, tmp_path, "shelf")
    world.write(*json.loads(file.read_text()))
    world.sessions.does["text"] = lambda p: Sessions.text(world.sessions, p, worth_reading=False, why_not="It is thin.")
    did = world.json("findings", *([how, str(file)] if how == "--check-only" else [how]))
    assert (did["status"], did["problem"], did["refused"], did["no_verdict"]) == ("ok", None, 1, 0)
    assert "1 was refused" in did["message"] and "no verdict" not in did["message"]


def test_the_file_is_read_once(world, tmp_path, monkeypatch):
    file = offers_file(world, tmp_path, "shelf")
    read, seen = Path.read_text, []

    def once(path, *args, **kw):
        text = read(path, *args, **kw)
        if path == file:
            seen.append(path)
            file.write_text("[{")  # as an editor that saves meanwhile leaves it
        return text

    monkeypatch.setattr(Path, "read_text", once)
    assert world.json("findings", "--check-only", str(file))["kept"] == 1 and len(seen) == 1


@pytest.mark.parametrize("text", [None, "not json", '{"findings": 3}', "[1]"])
def test_a_file_without_findings_is_refused_before_any_call(world, tmp_path, text):
    file = tmp_path / "offers.json"
    if text is not None:
        file.write_text(text)
    said = world.run("findings", "--check-only", str(file), code=1)
    assert str(file) in said.err and "Traceback" not in said.err and not said.out and not world.sessions.sent


def test_a_run_waits_for_no_other_reading(world):
    lock = findings_write.pass_lock(world.home)
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        with locks.acquire(fd, path=lock.with_name("elsewhere"), wait=0):  # as another process holds it
            said = world.run("findings", code=cli.EXIT_USAGE)
    finally:
        os.close(fd)
    assert "already under way" in said.err and not world.sessions.sent


def test_a_run_that_could_not_do_its_work_fails(world):
    world.sessions.does["write"] = lambda _prompt: {"findings": "none"}
    assert world.json("findings", code=1)["problem"]


def test_switched_off_self_learn_writes_nothing_and_says_so(world):
    config = world.home / "config.yaml"
    config.write_text(config.read_text() + "user_model:\n  enabled: false\n")
    before = world.files()
    said = world.run("findings")
    assert said.out == "Learning about you is switched off, so self-learn writes no findings.\n"
    assert not world.sessions.sent and world.files() == before


def test_a_finding_is_put_away_and_brought_back(world):
    world.write(pie(world.principle(TITLES[0])))
    world.json("findings")
    ref = world.read()["open"]["id"]
    assert world.json("put-away", ref) == {"id": ref, "on_page": False, "message": "You put this finding away."}
    assert world.read()["findings"] == [] and world.read(open=ref)["open"]["state"] == "put_away"
    assert world.run("put-away", ref, "--back").out == "The finding is back on the page.\n"
    assert [f["id"] for f in world.read()["findings"]] == [ref]
    world.run("put-away", ref)
    assert world.json("put-away", ref, "--back") == {"id": ref, "on_page": True, "message": "The finding is back on the page."}
    assert "could not find" in world.run("put-away", "find-00000000", code=1).err


def test_brought_back_while_learning_is_off_it_is_not_said_to_be_shown(world):
    world.write(pie(world.principle(TITLES[0])))
    world.json("findings")
    ref = world.read()["open"]["id"]
    world.json("put-away", ref)
    config = world.home / "config.yaml"
    on = config.read_text()
    config.write_text(on + "user_model:\n  enabled: false\n")
    did = world.json("put-away", ref, "--back")
    assert did["on_page"] is False and world.read(open=ref)["open"] is None
    assert did["message"] == ("The finding is no longer put away. Learning about you is switched off, so self-learn will show it "
                              "again once learning is on.")
    config.write_text(on)
    assert [f["id"] for f in world.read()["findings"]] == [ref]


@pytest.mark.parametrize("args", [["put-away", "find-00000000"], ["put-away", "find-00000000", "--back"], ["discuss", "start"],
                                  ["discuss", "say", "disc-00000000", "--words", "Yes."]])
def test_an_agent_is_refused_before_the_ledger_is_looked_for(world, tmp_path, args):
    world.patch.setenv("SELF_LEARN_HOME", str(tmp_path / "nowhere"))
    assert "Only the person" not in world.run(*args, code=cli.EXIT_NO_HOME).err
    world.patch.setattr(cli.settings, "agent_caller", lambda: True)
    said = world.run(*args, code=1)
    assert said.err.startswith("Only the person") and "nowhere" not in said.err and not said.out


def test_starting_a_conversation_says_how_to_go_on(world):
    world.write(pie(world.principle(TITLES[0])))
    world.json("findings")
    ref = world.read()["open"]["id"]
    start = "discuss", "start", "--about", "finding", "--ref", ref
    first, again = world.run(*start).out, world.run(*start).out
    made = world.json(*start)
    assert made.keys() == {"discussion", "resumed"}
    command = f'self-learn user-model discuss say {made["discussion"]} --words "..."\n'
    assert first == f"The conversation is open. To say something in it: {command}"
    assert again == f"You opened this conversation before, and it goes on where it was. To say something in it: {command}"


def test_a_reading_never_names_a_side_its_moments_are_not_on(world):
    world.write(pie(world.principle(TITLES[0])))
    world.json("findings")
    reading = world.read()["open"]["exhibits"][0]["reading"]
    assert reading["side"] == "for"
    file = world.home / "user-findings.jsonl"
    text = file.read_text()
    rows = [json.loads(r) for r in text.splitlines()]
    for row in rows:
        if row["op"] == "finding":
            row["shown"]["exhibits"][0]["reading"]["side"] = "against"
    file.write_text("".join(json.dumps(r) + "\n" for r in rows))
    damaged = world.read()["open"]["exhibits"][0]["reading"]
    assert damaged == {k: v for k, v in reading.items() if k != "side"}


def test_an_agent_cannot_act_on_a_finding(world):
    world.write(pie(world.principle(TITLES[0])))
    world.json("findings")
    ref = world.read()["open"]["id"]
    world.replies = [drafted("Shelves, then.", entries=[line("a", [world.principle(TITLES[0])], NEW_WORDS)])]
    disc = world.json("discuss", "start", "--about", "finding", "--ref", ref)["discussion"]
    world.json("discuss", "say", disc, "--words", "Only for shelves.")

    def refused(*args):
        before = world.files()
        world.patch.setenv(AGENT, "1")
        # Were it let through, a reply would be there for it.
        world.replies = ["A reply."]
        said = world.run(*args, code=1)
        world.patch.delenv(AGENT)
        assert "Only the person" in said.err and not said.out
        assert world.files() == before and world.replies

    world.patch.setattr(cli.settings, "agent_caller", lambda: AGENT in os.environ)
    refused("put-away", ref)
    refused("discuss", "start", "--about", "finding", "--ref", ref)
    refused("discuss", "say", disc, "--words", "Everywhere.")
    refused("discuss", "apply", disc, "--draft", "1")
    world.json("discuss", "apply", disc, "--draft", "1")
    refused("discuss", "undo", disc)
    world.json("discuss", "undo", disc)
    world.json("put-away", ref)
    refused("put-away", ref, "--back")


def test_a_finding_from_the_writer_through_the_conversation_and_back(world):
    """Part 4 of the plan: the store, the writer and the conversation as they are, only the replies made up."""
    first = world.principle(TITLES[0])
    world.write(pie(first))
    world.json("findings")
    page = world.read()
    same_keys({"page": page, "earlier": FIXTURE["earlier"]}, FIXTURE)
    ref = page["open"]["id"]
    assert page["open"]["lead"] == "3 moments speak for it, the first on 1 January."
    assert page["open"]["settle"] == {"text": "Does it hold for toys?", "question": "open"}
    assert page["open"]["conversation"] is None and not page["findings"][0]["talking"]

    # Talk. What is said changes neither the model nor what the night's rethink reads.
    rethink = discuss.for_distiller(world.home), view.for_agents(world.home)
    world.replies = ["What was different about the shelves?",
                     drafted("Shelves, then.", entries=[line("a", [first], NEW_WORDS)])]
    disc = world.json("discuss", "start", "--about", "finding", "--ref", ref)["discussion"]
    assert world.json("discuss", "say", disc, "--words", "Only when it is a shelf.")["draft"] is None
    assert (discuss.for_distiller(world.home), view.for_agents(world.home)) == rethink  # no draft holds it back yet
    assert world.json("discuss", "say", disc, "--words", "Yes, shelves.")["draft"] == 1
    said_at = world.now()
    assert (discuss.for_distiller(world.home), view.for_agents(world.home)) == rethink
    page = world.read()
    same_keys({"page": page, "earlier": FIXTURE["earlier"]}, FIXTURE)
    assert page["open"]["conversation"] == {"id": disc, "version": 1, "draft_open": True, "last_said": said_at}
    assert (page["open"]["state"], page["findings"][0]["talking"]) == ("standing", True)

    # Apply: settled, and still on the page, though the conclusion it rests on is gone.
    world.json("discuss", "apply", disc, "--draft", "1")
    page = world.read()
    same_keys({"page": page, "earlier": FIXTURE["earlier"]}, FIXTURE)
    assert (page["open"]["state"], page["open"]["on_page"]) == ("settled", True)
    assert page["open"]["came_of"] == "On 22 January you applied a change from the conversation about this."

    # Undo with room on the page: it stands again, word for word.
    world.json("discuss", "undo", disc)
    page = world.read()
    assert (page["open"]["state"], page["open"]["on_page"], page["open"]["came_of"]) == ("standing", True, None)
    world.json("discuss", "apply", disc, "--draft", "1")

    # The next run: among the earlier ones, and four others take the places.
    world.day = 23
    others = [plain(world.principle(t), f"{t}, as a rule.") for t in TITLES[1:]]
    world.write(*others[:3])
    did = world.json("findings")
    assert (did["kept"], did["problem"]) == (3, None)
    page = world.read()
    assert ref not in [f["id"] for f in page["findings"]] and len(page["findings"]) == 3
    earlier = world.read(view="earlier")
    same_keys({"page": page, "earlier": earlier}, FIXTURE)
    row, = earlier["rows"]
    assert (row["id"], row["state"], row["talked"]) == (ref, "settled", True)

    # Undo with a place left: it stands again on the page.
    world.json("discuss", "undo", disc)
    page = world.read(open=ref)
    assert (page["open"]["state"], page["open"]["on_page"]) == ("standing", True) and len(page["findings"]) == 4
    world.json("discuss", "apply", disc, "--draft", "1")

    # And with the page full: off it, kept at its address, and the reader is told why.
    world.day = 24
    stock = findings.stock(world.home)
    row, wrong = findings.resolve(stock, {**others[3], "rests_on": []})
    assert not wrong
    findings.commit(world.home, lambda _book, _stock: [findings.compose(row)], subject="A fourth finding")
    world.json("discuss", "undo", disc)
    page = world.read(open=ref)
    same_keys({"page": page, "earlier": FIXTURE["earlier"]}, FIXTURE)
    assert len(page["findings"]) == 4 and ref not in [f["id"] for f in page["findings"]]
    assert (page["open"]["state"], page["open"]["on_page"]) == ("standing", False)
    assert page["open"]["came_of"] == "The page is full. You can still read this finding here."
    assert [r["id"] for r in world.read(view="earlier")["rows"]] == [ref]


@pytest.mark.parametrize("repair", ["reword", "invalid", "empty"])
def test_answer_to_a_findings_own_question_gets_a_correction(world, repair):
    entry = world.principle(TITLES[0])
    offer = pie(entry)
    invitation = "Would you still ask for a dry fit on a short shelf?"
    offer["question"] = None
    offer["text"]["settle"] = invitation
    world.write(offer)
    assert world.json("findings")["kept"] == 1
    opened = world.read()["open"]
    assert opened["settle"] == {"text": invitation, "question": None}
    disc = discuss.start(world.home, "finding", opened["id"])["discussion"]
    bad = {"settled": [{"text": invitation, "answer": "Only on long shelves."}]}
    changed = {"entries": [line("a", [entry], "You want a dry fit on long shelves")]}
    correction = {"reword": changed, "invalid": bad, "empty": {}}[repair]
    world.replies = [drafted("Shelves.", entries=[line("a", [entry], NEW_WORDS)]),
                     drafted("Long shelves.", **bad), json.dumps(correction)]
    assert discuss.say(world.home, disc, "Only shelves.")["draft"] == 1
    said = discuss.say(world.home, disc, "Only on long shelves.")
    assert world.replies == []
    draft = discuss.data(world.home, disc)["draft"]
    if repair == "reword":
        assert said["draft"] == 2 and not said["problem"]
        assert draft["cards"][0]["after"][0]["title"] == changed["entries"][0]["title"]
    else:
        assert not said["moved"] and draft["n"] == 1
        assert said["problem"] == f"Self-learn could not turn your answer to “{invitation}” into a change. Your draft is unchanged."


INVITATION, WAITING = "Would you still ask for a dry fit on a short shelf?", "Does it hold for toys?"


def invited(world, invitation=INVITATION):
    """A finding with a closing question of its own, and a first draft in its conversation."""
    entry = world.principle(TITLES[0])
    offer = {**pie(entry), "question": None}
    offer["text"]["settle"] = invitation
    world.write(offer)
    assert world.json("findings")["kept"] == 1
    opened = world.read()["open"]
    assert opened["settle"] == {"text": invitation, "question": None}
    disc = discuss.start(world.home, "finding", opened["id"])["discussion"]
    first = line("a", [entry], NEW_WORDS)
    world.replies = [drafted("Shelves.", entries=[first])]
    assert discuss.say(world.home, disc, "Only shelves.")["draft"] == 1
    return disc, first


@pytest.mark.parametrize("repair", ["other answer", "same again", "same with its moments", "no change", "less", "both"])
def test_a_correction_counts_only_when_it_changes_a_conclusion(world, repair):
    disc, first = invited(world)
    before = discuss.data(world.home, disc)["draft"]
    old = findings.stock(world.home).entries[first["from"][0]]
    answer = {"text": WAITING, "answer": "No."}
    changed = line("b", first["from"], "You want a dry fit on long shelves")
    given = {"other answer": {}, "same again": {"entries": [first]},
             "same with its moments": {"entries": [{**first, "key": "z", "moments": old["moments"], "against": old["against"]}]},
             "no change": {"entries": [line("a", first["from"], old["title"], because=old["because"], limits=old["limits"],
                                            about=old["about"])]},
             "less": {"entries": []}, "both": {"entries": [changed]}}[repair]
    world.replies = [drafted("Noted.", settled=[{"text": INVITATION, "answer": "Only on long shelves."}, answer]),
                     json.dumps({**given, "settled": [answer]})]
    said = discuss.say(world.home, disc, "Only on long shelves, and no toys.")
    assert world.replies == []
    draft = discuss.data(world.home, disc)["draft"]
    if repair == "both":
        assert said["draft"] == 2 and not said["problem"]
        assert [c["kind"] for c in draft["cards"]] == ["reword", "settle"]
    else:
        assert draft == before and not said["moved"]
        assert said["problem"] == f"Self-learn could not turn your answer to “{INVITATION}” into a change. Your draft is unchanged."


@pytest.mark.parametrize("repair", ["empty", "reword"])
def test_a_closing_question_is_known_before_a_waiting_one_with_its_words(world, repair):
    disc, first = invited(world, WAITING)
    before = discuss.data(world.home, disc)["draft"]
    replies = [drafted("Noted.", settled=[{"text": WAITING, "answer": "Only wooden ones."}]),
               json.dumps({} if repair == "empty" else {"entries": [line("a", first["from"], "You want a dry fit for wooden toys")]})]

    def reply(_home, **_kw):
        if len(replies) == 2:  # meanwhile the waiting question becomes another one
            doc = view.portrait(world.home)
            assert doc["unsure"][0]["text"] == WAITING
            doc["unsure"][0]["id"] = "ask-24681357"
            view.portrait_path(world.home).write_text(json.dumps(doc))
        return replies.pop(0)

    world.patch.setattr(discuss, "answer", reply)
    said = discuss.say(world.home, disc, "Only wooden ones.")
    assert replies == []
    if repair == "empty":
        assert discuss.data(world.home, disc)["draft"] == before and WAITING in said["problem"]
        assert "has changed" not in said["problem"]
    else:
        assert said["draft"] == 2 and said["problem"] is None


def test_the_plain_command_says_what_went_wrong(world):
    disc, _first = invited(world)
    bad = drafted("I've updated the draft.", settled=[{"text": INVITATION, "answer": "Only on long shelves."}])
    world.replies = [bad, "{}"]
    said = world.run("discuss", "say", disc, "--words", "Only on long shelves.", code=1)
    assert said.err == f"Self-learn could not turn your answer to “{INVITATION}” into a change. Your draft is unchanged.\n"
    assert said.out == "What self-learn had answered before that:\nI've updated the draft.\n"
    world.replies = [bad, "{}"]
    did = world.run("discuss", "say", disc, "--words", "Long shelves only.", "--json", code=1)
    assert not did.err and json.loads(did.out)["reply"] == "I've updated the draft."
    world.replies = ["Which shelves?"]
    said = world.run("discuss", "say", disc, "--words", "Hm.")
    assert (said.out, said.err) == ("Which shelves?\n", "")


@pytest.mark.parametrize("step", ["start", "say"])
def test_learning_off_keeps_the_pinned_conversation(world, step):
    world.write(pie(world.principle(TITLES[0])))
    assert world.json("findings")["kept"] == 1
    ref = world.read()["open"]["id"]
    disc = discuss.start(world.home, "finding", ref)["discussion"]
    config = world.home / "config.yaml"
    config.write_text(config.read_text() + "user_model:\n  enabled: false\n")
    assert world.read(open=ref)["state"] == "off"
    if step == "start":
        refused = world.run("discuss", "start", "--about", "finding", "--ref", ref, code=1)
        assert "switched off" in refused.err and "self-learn" in refused.err.lower()
    else:
        world.replies = ["Yes, shelves."]
        said = world.json("discuss", "say", disc, "--words", "What about shelves?")
        assert said["reply"] == "Yes, shelves."
        data = discuss.data(world.home, disc)
        assert data["version"] == 1 and [r["text"] for r in data["said"]] == ["What about shelves?", "Yes, shelves."]


def arrive(world, first, n, at="2026-01-20T10:00:00Z", words="x" * 2000):
    seed_row = moments.load(world.home).moments[world.ids[0]]
    rows = [{**seed_row, "id": f"mo-{first + i:08x}", "at": at, "quote": f"Example {i} {words}"}
            for i in range(n)]
    moments.append(world.home, moments.path(world.home), rows, subject="More moments")
    return [r["id"] for r in rows]


def stand(world, entry, support, against):
    def edit(containers):
        old = next(e for c in containers.values() for e in c if e["id"] == entry)
        old.update(moments=list(support), against=list(against))

    user_model.revise(world.home, edit, by="human", message="Add evidence")


def saved(world, disc):
    return [r for r in moments.jsonl(discuss.folder(world.home) / f"{disc}.jsonl") if r["op"] == "draft"][-1]["draft"]


@pytest.mark.parametrize("about", ["finding", "entry"])
@pytest.mark.parametrize("case", ["turned against", "turned for", "all turned against", "merged"])
def test_a_moment_ends_on_the_side_the_draft_gives_it(world, about, case):
    """A side the draft does not name stands as it was, but for the moments it names on the other."""
    entry, ids = world.principle(TITLES[0]), world.ids
    world.write(pie(entry))
    world.json("findings")
    ref = world.read()["open"]["id"] if about == "finding" else entry
    disc = discuss.start(world.home, about, ref)["discussion"]
    sources = [entry]
    if case == "merged":  # the first moment speaks for one and against the other
        sources.append(world.principle(TITLES[1]))
        stand(world, sources[1], ids[4:8], ids[:1])
    named, support, against = {
        "turned against": ({"against": [ids[3], ids[0]]}, ids[1:3], [ids[3], ids[0]]),
        "turned for": ({"moments": [*ids[:3], ids[3]]}, ids[:4], []),
        "all turned against": ({"against": ids[:4]}, [], ids[:4]),
        "merged": ({"against": [ids[3], ids[0]]}, [*ids[1:3], *ids[4:8]], [ids[3], ids[0]])}[case]
    world.patch.setattr(discuss, "_near", lambda _text, known, skip, *_a: [m for m in known.values() if m["id"] not in skip])
    world.replies = [drafted("Shelves.", entries=[{**line("a", sources, NEW_WORDS), **named}])] * len(sources)
    if case == "merged":  # the second conclusion has to be brought first
        assert "did not merge" in discuss.say(world.home, disc, "They are one.")["problem"]
    said = discuss.say(world.home, disc, "That one speaks the other way.")
    assert (said["draft"], said["problem"]) == (1, None)
    discuss.apply(world.home, disc, 1)
    made = findings.stock(world.home).entries[world.principle(NEW_WORDS)]
    assert (made.get("moments") or [], made.get("against") or []) == (support, against)


CARRIED = ("Self-learn carried the evidence over as it stands and did not weigh it, because not all of it was in view when "
           "self-learn answered.")
B_FOR = slice(4, 8)  # the moments for the second principle


def talking(world):
    entry = world.principle(TITLES[0])
    world.write(pie(entry))
    assert world.json("findings")["kept"] == 1
    return discuss.start(world.home, "finding", world.read()["open"]["id"])["discussion"], entry


def answers(world, *replies, during=(), room=None):
    """Made-up replies, with what happens while each is written (*during*, by its number). Every other moment is shown
    as far as there are any: what is out of view is so because it did not fit, or came later. *room* is what one call holds."""
    left, prompts, during = list(replies), [], dict(during)

    def reply(_home, *, prompt, **_kw):
        prompts.append(prompt)
        during.get(len(prompts), lambda: None)()
        found = left.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    if room is not None:
        world.patch.setattr(discuss, "CALL_CHARS", room)
    world.patch.setattr(discuss, "answer", reply)
    world.patch.setattr(discuss, "_near", lambda _text, known, skip, *_a: [
        m for m in known.values() if m["id"] not in skip and len(m["quote"]) < 1000])
    return prompts, left


def hide(world, entry, support, against):
    """40 long and newer moments for *entry*: not all of its evidence fits any more."""
    extra = arrive(world, 100, 40)
    stand(world, entry, [*support, *extra[:20]], [*against, *extra[20:]])
    return [*support, *extra[:20]], [*against, *extra[20:]]


def sides(world, title):
    made = findings.stock(world.home).entries[world.principle(title)]
    return made.get("moments") or [], made.get("against") or []


def kept_whole(*titles):
    return (f"Self-learn kept the new wording for {' and '.join(f'“{t}”' for t in titles)} with all the evidence behind it, "
            "because not all of that was in view when self-learn answered.")


def coming(*titles):
    return f"Self-learn's next reply in this conversation will have everything behind {' and '.join(f'“{t}”' for t in titles)} in view."


def too_much(*titles):
    return f"There is more behind {' and '.join(f'“{t}”' for t in titles)} than fits one reply, so self-learn cannot weigh it."


def brings(world, disc):
    """The conclusions the next request has to bring."""
    rows = moments.jsonl(discuss.folder(world.home) / f"{disc}.jsonl")
    return [r for r in rows if r["op"] == "said" and r["who"] == "agent"][-1].get("bring")


@pytest.mark.parametrize("view_", ["shown with the subject", "brought", "no record", "too much"])
@pytest.mark.parametrize("shape", ["reword", "merge", "divided merge", "split"])
def test_evidence_is_chosen_with_all_of_it_in_view_or_not_at_all(world, shape, view_):
    disc, one = talking(world)
    two, ids = world.principle(TITLES[1]), world.ids
    support, against, weighed = ids[:3], ids[3:4], view_ in ("shown with the subject", "brought")
    if view_ != "shown with the subject":
        support, against = hide(world, one, support, against)
    if shape == "divided merge":
        stand(world, two, ids[B_FOR], ids[:1])
    chosen = {"moments": ids[:1], "against": [ids[3], ids[1]]}
    titles = TITLES[:2] if "merge" in shape else TITLES[:1]
    entries = {"reword": [{**line("a", [one], NEW_WORDS), **chosen}],
               "split": [{**line("a", [one], NEW_WORDS), **chosen}, line("b", [one], "You want a dry fit on doors", ids[1:3])]
               }.get(shape, [{**line("a", [one, two], NEW_WORDS), **chosen}])
    not_made = {
        "divided merge": f"Self-learn did not merge “{TITLES[0]}” and “{TITLES[1]}”: a moment speaks for one and against another, and "
                         "not all of their evidence was in view when self-learn answered. Nothing was put into the draft.",
        "split": f"Self-learn did not split “{TITLES[0]}”: not all of its evidence was in view when self-learn answered, so "
                 "self-learn cannot say which part belongs to which piece. Nothing was put into the draft."}.get(shape)
    prompts, _left = answers(world, *[drafted("Done.", entries=entries)] * 2, room=0 if view_ == "too much" else None)
    said = discuss.say(world.home, disc, "Yes.")
    # The finding rests on the first conclusion alone, so a merge always lacks the second one's evidence.
    if not weighed or view_ == "brought" or len(titles) > 1:
        assert said["problem"] == f"{not_made or kept_whole(*titles)} {(too_much if view_ == 'too much' else coming)(*titles)}"
        assert said["draft"] == (None if not_made else 1) and brings(world, disc) == (
            None if view_ == "too much" else [one, two][:len(titles)])
        if not not_made:
            assert not saved(world, disc)["entries"][0]["moments"] and not saved(world, disc)["entries"][0]["against"]
        if weighed:
            said = discuss.say(world.home, disc, "Go on.")
            asked = prompts[1].split("EVERYTHING BEHIND THESE LINES")[1].split("OTHER MOMENTS")[0]
            assert all((f"{i} 2026-" in asked) == (view_ == "brought") for i in [*support, *against] if i != ids[0])
            assert (f"{ids[5]} 2026-" in asked) == (len(titles) > 1) and brings(world, disc) is None
    if not_made and not weighed:
        assert discuss.data(world.home, disc)["draft"] is None
        return
    assert not weighed or said["problem"] is None
    draft = discuss.data(world.home, disc)["draft"]
    card, = draft["cards"]
    assert draft["fits"] and card.get("why") == (None if weighed else CARRIED)
    discuss.apply(world.home, disc, draft["n"])
    both = [*support, *ids[B_FOR]] if shape == "merge" else support
    assert sides(world, NEW_WORDS) == ((chosen["moments"], chosen["against"]) if weighed else (both, against))
    assert card["after"][0]["moments"] == len(sides(world, NEW_WORDS)[0])
    if shape == "split":
        assert sides(world, "You want a dry fit on doors") == (ids[1:3], against)


def halves(world, one, ids, *more):
    return [line("a", [one], "Narrow shelves", ids[:2], against=[*ids[3:4], *more]), line("b", [one], "Wide shelves", ids[2:3], against=ids[:1])]


def whole_page(world):
    """A conversation about everything on the page: it is shown nothing of what is behind a conclusion."""
    nothing_near(world)
    return discuss.start(world.home, "all")["discussion"], world.principle(TITLES[0]), world.ids


def test_a_split_asked_for_about_the_whole_page_is_made_in_the_next_reply(world):
    disc, one, ids = whole_page(world)
    chosen = halves(world, one, ids, ids[2])  # with everything in view it chooses otherwise
    prompts, left = answers(world, drafted("I'll look at all of it.", entries=halves(world, one, ids)),
                            drafted("Now.", entries=chosen), "Glad to hear it.", "Anything else?")
    nothing_near(world)
    said = discuss.say(world.home, disc, "Two things.")
    assert (said["draft"], said["moved"]) == (None, False) and said["problem"].endswith(
        f"Nothing was put into the draft. {coming(TITLES[0])}")
    assert brings(world, disc) == [one] and f"{ids[0]} 2026-" not in prompts[0]
    said = discuss.say(world.home, disc, "Go on.")
    assert (said["draft"], said["problem"], brings(world, disc)) == (1, None, None)
    entry = findings.stock(world.home).entries[one]
    assert discuss._block(entry, moments.load(world.home).moments) in prompts[1] and all(f"{i} 2026-" in prompts[1] for i in ids[:4])
    assert "everything behind it in view" in " ".join(discuss.DOCTRINE.split())
    discuss.apply(world.home, disc, 1)
    assert sides(world, "Narrow shelves") == (ids[:2], [ids[3], ids[2]]) and sides(world, "Wide shelves") == (ids[2:3], ids[:1])
    discuss.say(world.home, disc, "Good.")
    assert "EVERYTHING BEHIND" not in prompts[2]


def test_a_reply_that_does_not_take_it_up_uses_it_all_the_same(world):
    disc, one, ids = whole_page(world)
    prompts, _left = answers(world, drafted("Next.", entries=halves(world, one, ids)), CallFailed("Not now."), "Why, though?", "Fine.")
    nothing_near(world)
    discuss.say(world.home, disc, "Two things.")
    with pytest.raises(CallFailed):
        discuss.say(world.home, disc, "Go on.")
    assert brings(world, disc) == [one]  # no reply came of that one
    for words, there in (("Go on.", True), ("Never mind.", False)):
        discuss.say(world.home, disc, words)
        assert ("EVERYTHING BEHIND" in prompts[-1]) == there and brings(world, disc) is None


def test_more_than_fits_one_reply_is_said_and_not_tried_again(world):
    """It fitted when the reply was written, and has grown since."""
    disc, one, ids = whole_page(world)
    prompts, _left = answers(world, drafted("Next.", entries=halves(world, one, ids)), "Hm.", "Hm.")
    nothing_near(world)
    discuss.say(world.home, disc, "Two things.")
    stand(world, one, [*ids[:3], *arrive(world, 100, 180)], ids[3:4])
    said = discuss.say(world.home, disc, "Go on.")
    assert said["problem"] == too_much(TITLES[0]) and brings(world, disc) is None
    assert discuss.say(world.home, disc, "And now?")["problem"] is None
    assert not any("EVERYTHING BEHIND" in prompt for prompt in prompts)


def test_what_does_not_fit_beside_the_others_comes_after_them(world):
    disc, one, ids = whole_page(world)
    two = world.principle(TITLES[1])
    a, b = arrive(world, 100, 80), arrive(world, 300, 80)
    stand(world, one, a, [])
    stand(world, two, b, [])
    entries = [line("a", [one], NEW_WORDS, a[:1]), line("j", [two], OTHER, b[:1])]
    prompts, _left = answers(world, drafted("Next.", entries=entries), "One moment.", "And the other.")
    nothing_near(world)
    said = discuss.say(world.home, disc, "Both.")
    assert said["problem"].endswith(coming(TITLES[0])) and brings(world, disc) == [one, two]
    for ids_, waiting in ((a, [two]), (b, None)):
        assert discuss.say(world.home, disc, "Go on.")["problem"] is None
        assert [i[0] for i in (a, b) if all(f"{m} 2026-" in prompts[-1] for m in i)] == ids_[:1]
        assert brings(world, disc) == waiting and len(prompts[-1]) < discuss.CALL_CHARS


@pytest.mark.parametrize("cleared", ["before it is saved", "before Apply"])
@pytest.mark.parametrize("path", ["at once", "after a correction"])
def test_a_choice_that_was_set_aside_never_comes_back(world, cleared, path):
    """Not even once the conclusion has no evidence left: nothing shown is not the same as nothing there."""
    disc, one, ids = whole_page(world)
    chosen = line("a", [one], NEW_WORDS, ids[:1], against=ids[1:4])
    turn = [drafted("Done.", entries=[chosen])]
    if path != "at once":
        turn = [drafted("Done.", entries=[{**chosen, "about": "nothing"}]), json.dumps({"entries": [chosen]})]
    answers(world, *turn, during={len(turn): lambda: stand(world, one, [], [])} if cleared == "before it is saved" else ())
    nothing_near(world)
    assert discuss.say(world.home, disc, "Yes.")["problem"] == f"{kept_whole(TITLES[0])} {coming(TITLES[0])}"
    if cleared == "before Apply":
        stand(world, one, [], [])
    assert discuss.data(world.home, disc)["draft"]["cards"][0]["why"] == CARRIED
    discuss.apply(world.home, disc, 1)
    assert sides(world, NEW_WORDS) == ([], [])


@pytest.mark.parametrize("before", ["nothing", "another conclusion", "the same conclusion", "an order"])
def test_what_is_not_made_takes_nothing_with_it(world, before):
    """The rest of the reply is saved, unless the draft before it would lose by that: then that one stands, whole."""
    disc, one, ids = whole_page(world)
    two, three = world.principle(TITLES[1]), world.principle(TITLES[2])
    rest = [world.principle(t) for t in TITLES[1:]]
    first = {"another conclusion": {"entries": [line("e", [three], "You sharpen first")]},
             "the same conclusion": {"entries": [line("e", [one], "You want a dry fit")]},
             "an order": {"order": [*rest, one]}}.get(before)
    split = drafted("And this.", entries=[*halves(world, one, ids), line("j", [two], OTHER)], order=[rest[0], "b", "a", *rest[1:]],
                    settled=[{"text": WAITING, "answer": "No."}])
    split = split.replace(rest[0] + '", "b"', 'j", "b"')
    answers(world, *([drafted("One.", **first)] if first else []), split)
    nothing_near(world)
    if first:
        discuss.say(world.home, disc, "First.")
        stood = saved(world, disc)
    said = discuss.say(world.home, disc, "Two things, the jars, and no toys.")
    assert "did not split" in said["problem"] and said["problem"].endswith(coming(TITLES[0])) and brings(world, disc) == [one]
    if before in ("the same conclusion", "an order"):
        assert not said["moved"] and saved(world, disc) == stood and "Your draft is unchanged." in said["problem"]
        return
    assert said["draft"] == (2 if first else 1) and "The order was left out of the draft" in said["problem"]
    draft = saved(world, disc)
    assert [e["title"] for e in draft["entries"]] == [OTHER] and not draft["order"] and not draft["summary"]
    discuss.apply(world.home, disc, said["draft"])
    assert view.portrait(world.home)["unsure"] == [] and sides(world, TITLES[0]) == (ids[:3], ids[3:4])


def test_what_goes_with_a_split_that_is_not_made_goes_too(world):
    """The second conclusion is in view, but its piece shares it with one that is split without."""
    two, ids = world.principle(TITLES[1]), world.ids
    one, disc = world.principle(TITLES[0]), discuss.start(world.home, "entry", two)["discussion"]
    entries = [line("a", [one], "Narrow shelves"), line("b", [one, two], "You fit and label"), line("c", [two], "You label lids", ids[4:5])]
    answers(world, drafted("Done.", entries=entries))
    nothing_near(world)
    said = discuss.say(world.home, disc, "Yes.")
    assert not said["moved"] and brings(world, disc) == [one, two]


def nothing_near(world):
    world.patch.setattr(discuss, "_near", lambda *_a, **_kw: [])


OTHER = "You label the jars"


def test_a_plain_rewording_asks_for_nothing_more(world):
    disc, one, ids = whole_page(world)
    prompts, _left = answers(world, drafted("Done.", entries=[line("a", [one], NEW_WORDS)]))
    nothing_near(world)
    assert discuss.say(world.home, disc, "Only shelves.")["draft"] == 1 and len(prompts) == 1
    discuss.apply(world.home, disc, 1)
    assert sides(world, NEW_WORDS) == (ids[:3], ids[3:4])


@pytest.mark.parametrize("second", ["usable", "a slip again", "no use", "fails"])
@pytest.mark.parametrize("cause", ["closing question", "slip"])
def test_a_corrected_draft_takes_the_place_of_the_first(world, cause, second):
    """One correction and no more. All of what it says counts, and nothing of the first draft does."""
    disc, first = invited(world)
    before, one, two = saved(world, disc), first["from"][0], world.principle(TITLES[1])
    slip = {**line("b", [one], "You want a dry fit on long shelves"), "about": "nothing"}
    answer = {"text": WAITING, "answer": "No."}
    wrong = {"closing question": {"settled": [{"text": INVITATION, "answer": "Long ones."}, answer], "entries": [line("j", [two], OTHER)]},
             "slip": {"settled": [answer], "entries": [slip, line("j", [two], OTHER)]}}[cause]
    corrected = {"entries": [line("c", [one], "You want a dry fit on long shelves")], "summary": "Shelves."}
    given = {"usable": json.dumps(corrected), "a slip again": json.dumps({"entries": [slip]}), "no use": "No.",
             "fails": CallFailed("Not now.")}[second]
    prompts, left = answers(world, drafted("Noted.", **wrong), given)
    said = discuss.say(world.home, disc, "Long shelves, and no toys.")
    assert len(prompts) == 2 and not left
    if second == "usable":
        assert (said["draft"], said["problem"]) == (2, None)
        assert {k: v for k, v in saved(world, disc).items() if k not in ("shown", "order", "settled")} == corrected
        assert not saved(world, disc).get("settled")
    else:
        assert not said["moved"] and saved(world, disc) == before
        assert said["problem"] == ("That change could not be put into the draft. Say it once more, or differently. Your draft is unchanged." if cause == "slip" else
                                   f"Self-learn could not turn your answer to “{INVITATION}” into a change. Your draft is unchanged.")


DAMAGED = ["a string", None, 3, {"id": "ask-00000000"}]


def test_apply_and_undo_leave_a_damaged_question_as_it_is(world):
    doc = view.portrait(world.home)
    doc["unsure"] = [*DAMAGED[:2], *doc["unsure"], *DAMAGED[2:]]
    view.portrait_path(world.home).write_text(json.dumps(doc))
    disc = discuss.start(world.home, "unsure", "0")["discussion"]
    world.replies = [drafted("No.", settled=[{"text": WAITING, "answer": "No."}])]
    assert discuss.say(world.home, disc, "No.")["draft"] == 1
    discuss.apply(world.home, disc, 1)
    assert view.portrait(world.home)["unsure"] == DAMAGED
    discuss.undo(world.home, disc)
    after = view.portrait(world.home)["unsure"]
    assert [u for u in after if u in DAMAGED] == DAMAGED and [u["text"] for u in view.questions({"unsure": after})] == [WAITING]


def test_evidence_that_arrives_during_the_reply_or_before_apply_is_carried_over(world):
    disc, entry = talking(world)
    support, against, new = world.ids[:3], world.ids[3:4], []

    def during():
        new.extend(arrive(world, 100, 2))
        stand(world, entry, [*support, new[0]], [*against, new[1]])

    chosen = drafted("Done.", entries=[line("a", [entry], NEW_WORDS, support[:1], against=against)])
    answers(world, chosen, room=0, during={1: during})
    assert discuss.say(world.home, disc, "Yes.")["draft"] == 1
    assert discuss.data(world.home, disc)["draft"]["cards"][0]["why"] == CARRIED
    new += arrive(world, 200, 1)
    stand(world, entry, [*support, new[0], new[2]], [*against, new[1]])
    discuss.apply(world.home, disc, 1)
    assert sides(world, NEW_WORDS) == ([*support, new[0], new[2]], [*against, new[1]])


@pytest.mark.parametrize("shape", ["merge", "split"])
def test_what_the_draft_chose_is_in_view_again_when_a_later_reply_repeats_it(world, shape):
    """Each reply writes the whole draft again, so a choice would otherwise last for one reply only."""
    disc, one, ids = whole_page(world)
    two = world.principle(TITLES[1])
    stand(world, two, ids[B_FOR], ids[:1])
    chosen = halves(world, one, ids) if shape == "split" else [line("m", [one, two], NEW_WORDS, ids[:1], against=ids[3:4])]
    more = line("j", [world.principle(TITLES[2])], "You sharpen first")
    prompts, _left = answers(world, *[drafted("Yes.", entries=chosen)] * 2, *[drafted("That too.", entries=[*chosen, more])] * 2)
    nothing_near(world)
    discuss.say(world.home, disc, "Yes.")
    assert discuss.say(world.home, disc, "Go on.")["draft"] == 1
    said = discuss.say(world.home, disc, "And you sharpen first.")
    assert (said["draft"], said["problem"], len(prompts)) == (2, None, 3)
    stood = saved(world, disc)
    # Once that does not fit any more it cannot be written again, and the draft stands.
    world.patch.setattr(discuss, "CALL_CHARS", 0)
    said = discuss.say(world.home, disc, "Good.")
    assert not said["moved"] and saved(world, disc) == stood and "Your draft is unchanged." in said["problem"]
    assert discuss.data(world.home, disc)["draft"]["fits"]
    discuss.apply(world.home, disc, 2)
    assert sides(world, chosen[0]["title"]) == (chosen[0]["moments"], chosen[0]["against"])


def test_an_empty_correction_of_any_slip_leaves_the_draft(world):
    disc, first = invited(world)
    world.replies = [drafted("Done.", entries=[line("a", ["um-ffff"], "Nope")]), "{}"]
    said = discuss.say(world.home, disc, "Hm.")
    assert said["problem"] == "That change could not be put into the draft. Say it once more, or differently. Your draft is unchanged."
    assert discuss.data(world.home, disc)["draft"]["n"] == 1


@pytest.mark.parametrize("correction", ["duplicate", "past the cap", "restores support"])
def test_a_correction_is_held_against_what_apply_would_store(world, correction):
    disc, first = invited(world)
    ids = world.ids
    full = {**first, "moments": ids[:3], "against": ids[3:4], "limits": "Except " + ("small " * 200)[:993]}
    before, after = {
        "duplicate": (full, {**full, "against": [ids[3], ids[0]]}),
        "past the cap": (full, {**full, "limits": full["limits"] + " unless it is short"}),
        "restores support": ({**full, "moments": ids[:1]}, {**full, "moments": []})}[correction]
    invitation = {"text": INVITATION, "answer": "All of them."}
    world.replies = [drafted("One.", entries=[before]), drafted("Two.", settled=[invitation]), json.dumps({"entries": [after]})]
    assert discuss.say(world.home, disc, "First.")["draft"] == 2
    said = discuss.say(world.home, disc, "All of them.")
    counts = correction == "restores support"
    assert (said["draft"], bool(said["problem"])) == ((3, False) if counts else (None, True))
    discuss.apply(world.home, disc, 3 if counts else 2)
    assert sides(world, NEW_WORDS) == (ids[:3], ids[3:4])


@pytest.mark.parametrize("recheck", ["cannot run", "holds", "no verdict"])
def test_a_standing_finding_that_could_not_be_rechecked_has_no_verdict(world, recheck):
    _disc, entry = talking(world)
    world.day += 1
    ids = world.ids
    extra = arrive(world, 100, 25) if recheck == "cannot run" else arrive(world, 100, 1, words="again")
    stand(world, entry, ids[:3], [ids[3], *extra])
    world.write()
    if recheck == "no verdict":
        world.sessions.does["text"] = lambda _prompt: {"findings": []}
    before = world.files()
    failed = recheck != "holds"
    did = world.json("findings", "--dry-run", code=int(failed))
    assert (did["status"], bool(did["problem"]), did["no_verdict"], did["refused"]) == (("failed", True, 1, 0) if failed else ("ok", False, 0, 0))
    assert [c["result"] for c in did["checked"].values()] == ["could_not" if failed else "kept"] and world.files() == before
    if recheck == "cannot run":
        assert "40,000 characters" in json.loads(Path(did["report"]).read_text())["findings"][0]["why"]


@pytest.mark.parametrize("damaged", ["a string", {}, {"id": "ask-00000000", "text": " "}, None])
def test_a_question_is_counted_as_the_read_counts_it(world, damaged):
    doc = view.portrait(world.home)
    good = [{"id": "ask-0000000a", "text": "First?"}, {"id": "ask-0000000b", "text": "Second?"}]
    doc["unsure"] = [good[0], damaged, good[1]]
    doc["portrait"] = ["One.", damaged if isinstance(damaged, dict) else " ", "Two."]
    view.portrait_path(world.home).write_text(json.dumps(doc))
    read = page.data(world.home)
    assert [u["text"] for u in read["unsure"]] == ["First?", "Second?"]
    assert read["portrait"]["paragraphs"] == [p["text"] for p in read["portrait"]["parts"]] == ["One.", "Two."]
    for kind, texts in (("unsure", ["First?", "Second?"]), ("portrait", ["One.", "Two."])):
        for n, text in enumerate(texts):
            disc = discuss.start(world.home, kind, str(n))["discussion"]
            assert discuss.data(world.home, disc)["about"]["text"] == text
        with pytest.raises(page.PageError):
            discuss.start(world.home, kind, "2")


# ------------------------------------------------- what counts as shown


@pytest.mark.parametrize("when", ["during the reply", "after the draft"])
@pytest.mark.parametrize("change", ["moved from another", "turned", "taken away"])
def test_evidence_that_changed_since_it_was_shown_is_taken_over_whole(world, change, when):
    """The moved moment was in view, but behind the other conclusion."""
    one, two, ids = world.principle(TITLES[0]), world.principle(TITLES[1]), world.ids
    disc = discuss.start(world.home, "entry", two)["discussion"]
    now = {"moved from another": (ids[:3], [ids[3], ids[6]]), "turned": (ids[:2], [ids[3], ids[2]]),
           "taken away": (ids[:1] + ids[2:3], ids[3:4])}[change]

    def move():
        stand(world, two, [ids[4], ids[5], ids[7]], [])
        stand(world, one, *now)

    chosen = drafted("One.", entries=[line("a", [one], NEW_WORDS, ids[:1], against=ids[3:4])])
    prompts, _left = answers(world, chosen, chosen, during={2: move} if when[0] == "d" else {})
    nothing_near(world)
    discuss.say(world.home, disc, "Only shelves.")
    said = discuss.say(world.home, disc, "Go on.")
    assert said["draft"] == 2 and (said["problem"] is None) == (when[0] == "a")
    block = prompts[1].split("EVERYTHING BEHIND THESE LINES")[1].split(f"\n\n{two} ")[0]
    assert f"{ids[0]} 2026-" in block and f"{ids[6]} 2026-" in prompts[1] and f"{ids[6]} 2026-" not in block
    if when[0] == "a":
        assert "why" not in discuss.data(world.home, disc)["draft"]["cards"][0]
        move()
    assert discuss.data(world.home, disc)["draft"]["cards"][0]["why"] == CARRIED
    discuss.apply(world.home, disc, 2)
    assert sides(world, NEW_WORDS) == now


@pytest.mark.parametrize("shape", ["reword", "merge", "split"])
@pytest.mark.parametrize("change", ["moved in", "moved out", "side turned", "cleared"])
def test_the_rule_is_asked_again_at_apply(world, shape, change):
    disc, one, ids = whole_page(world)
    two = world.principle(TITLES[1])
    entries = {"reword": [line("a", [one], NEW_WORDS, ids[:1], against=ids[3:4])], "split": halves(world, one, ids),
               "merge": [line("a", [one, two], NEW_WORDS, ids[:1], against=ids[3:4])]}[shape]
    answers(world, *[drafted("One.", entries=entries)] * 2)
    nothing_near(world)
    discuss.say(world.home, disc, "Yes.")
    assert discuss.say(world.home, disc, "Go on.")["problem"] is None
    draft = discuss.data(world.home, disc)["draft"]
    assert draft["fits"] and "why" not in draft["cards"][0]
    support, against = {"moved in": ([*ids[:3], ids[9]], ids[3:4]), "moved out": (ids[1:3], ids[3:4]),
                        "side turned": (ids[1:3], [ids[3], ids[0]]), "cleared": ([], [])}[change]
    stand(world, one, support, against)
    draft = discuss.data(world.home, disc)["draft"]
    assert draft["cards"][0]["why"] == CARRIED and draft["fits"] == (shape != "split")
    if shape == "split":
        with pytest.raises(discuss.Stale):
            discuss.apply(world.home, disc, draft["n"])
    else:
        discuss.apply(world.home, disc, draft["n"])
        assert sides(world, NEW_WORDS) == ([*support, *(ids[B_FOR] if shape == "merge" else [])], against)


@pytest.mark.parametrize("turned", [False, True])
def test_a_merge_is_the_same_whichever_is_named_first(world, turned):
    """At the real size of a call: the first conclusion is in view already, and is not sent twice."""
    one, two, ids = world.principle(TITLES[0]), world.principle(TITLES[1]), world.ids
    a, b = arrive(world, 100, 65), arrive(world, 300, 50)
    stand(world, one, a, [])
    stand(world, two, b, [])
    disc = discuss.start(world.home, "entry", one)["discussion"]
    merged = drafted("One.", entries=[line("m", [two, one] if turned else [one, two], NEW_WORDS, [a[0], b[0]])])
    prompts, _left = answers(world, merged, merged)
    assert discuss.say(world.home, disc, "They are one.")["draft"] == 1
    said = discuss.say(world.home, disc, "Go on.")
    assert (said["draft"], said["problem"], len(prompts)) == (2, None, 2) and len(prompts[1]) < discuss.CALL_CHARS
    assert [prompts[1].count(f"{i} 2026-") for i in (a[1], b[1])] == [1, 1]
    discuss.apply(world.home, disc, 2)
    assert sides(world, NEW_WORDS) == ([a[0], b[0]], [])


@pytest.mark.parametrize("before", ["flat", "none"])
def test_a_draft_from_before_stands_as_written(world, before):
    disc, one, ids = whole_page(world)
    entries = [line("a", [one], NEW_WORDS, ids[:1], against=ids[3:4])]
    answers(world, *[drafted("One.", entries=entries)] * 2)
    nothing_near(world)
    discuss.say(world.home, disc, "Yes.")
    discuss.say(world.home, disc, "Go on.")
    path = discuss.folder(world.home) / f"{disc}.jsonl"
    rows = moments.jsonl(path)
    rows[-1]["draft"].pop("shown")
    if before == "flat":
        rows[-1]["draft"]["shown"] = ids[:4]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    stand(world, one, [*ids[:3], ids[9]], ids[3:4])
    assert "why" not in discuss.data(world.home, disc)["draft"]["cards"][0]
    discuss.apply(world.home, disc, 2)
    assert sides(world, NEW_WORDS) == (ids[:1], ids[3:4])


def test_a_merge_that_chooses_nothing_waits_for_nothing(world):
    disc, one, ids = whole_page(world)
    two = world.principle(TITLES[1])
    answers(world, drafted("One.", entries=[line("m", [one, two], NEW_WORDS)]))
    nothing_near(world)
    said = discuss.say(world.home, disc, "They are one.")
    assert (said["draft"], said["problem"], brings(world, disc)) == (1, None, None)
    card, = discuss.data(world.home, disc)["draft"]["cards"]
    assert (card["kind"], card["why"]) == ("merge", CARRIED)
    discuss.apply(world.home, disc, 1)
    assert sides(world, NEW_WORDS) == ([*ids[:3], *ids[B_FOR]], ids[3:4])


@pytest.mark.parametrize("before", ["two changes and an answer", "nothing"])
def test_a_correction_that_moves_nothing_leaves_the_draft_before_it(world, before):
    """All it gives is the order as it is. That is no change, however many conclusions it names."""
    disc, two, three = whole_page(world)[0], world.principle(TITLES[1]), world.principle(TITLES[2])
    now = [p["id"] for p in page.data(world.home)["principles"]]
    first = drafted("Yes.", entries=[line("j", [two], OTHER), line("s", [three], "You sharpen first")],
                    settled=[{"text": WAITING, "answer": "Toys too."}])
    answers(world, *([first] if before != "nothing" else []), drafted("As it is.", order=now[:2]), json.dumps({"order": now}))
    nothing_near(world)
    if before != "nothing":
        discuss.say(world.home, disc, "Jars, sharpening, and toys too.")
    stood = discuss.data(world.home, disc)["draft"]
    did = world.json("discuss", "say", disc, "--words", "Keep both, and leave the order alone.", code=1)
    assert (did["moved"], did["draft"]) == (False, None)
    assert did["problem"] == ("That change could not be put into the draft. Say it once more, or differently. "
                              + ("Your draft is unchanged." if before != "nothing" else "Nothing was put into the draft."))
    assert discuss.data(world.home, disc)["draft"] == stood
    if before != "nothing":
        assert [c["kind"] for c in stood["cards"]] == ["reword", "reword", "settle"]
        discuss.apply(world.home, disc, 1)
        assert world.principle(OTHER) and view.portrait(world.home)["unsure"] == []


@pytest.mark.parametrize("since", ["applied", "merged", "applied and undone", "taken out"])
def test_what_was_promised_follows_what_this_conversation_put_in_its_place(world, since):
    disc, one, ids = whole_page(world)
    two = world.principle(TITLES[1])
    sources = [one, two] if since == "merged" else [one]
    prompts, _left = answers(world, drafted("Next.", entries=[line("a", sources, NEW_WORDS, ids[:1])]), "Here it is.")
    nothing_near(world)
    assert "next reply" in discuss.say(world.home, disc, "Only shelves.")["problem"] and brings(world, disc) == sources
    if since == "taken out":
        def edit(containers):
            user_model.lapsed(next(e for e in containers["F"] if e["id"] == one), "not me")

        user_model.revise(world.home, edit, by="human", message="Not them")
    else:
        discuss.apply(world.home, disc, 1)
    if since == "applied and undone":
        discuss.undo(world.home, disc)
    said = discuss.say(world.home, disc, "Go on.")
    if since == "taken out":
        assert said["problem"] == (f"Self-learn cannot have everything behind “{TITLES[0]}” in view as it said it would, because that "
                                   "conclusion has been replaced or taken out since.")
        assert "EVERYTHING BEHIND" not in prompts[1] and brings(world, disc) is None
        return
    title = TITLES[0] if since == "applied and undone" else NEW_WORDS
    entry = findings.stock(world.home).entries[world.principle(title)]
    assert said["problem"] is None and discuss._block(entry, moments.load(world.home).moments) in prompts[1]
    assert prompts[1].count(f"{ids[0]} 2026-") == 1


def test_the_evidence_of_the_subject_counts_towards_the_size_of_a_request(world):
    one, ids = world.principle(TITLES[0]), world.ids
    stand(world, one, [*ids[:3], *arrive(world, 100, 180)], ids[3:4])
    disc = discuss.start(world.home, "entry", one)["discussion"]
    prompts, _left = answers(world, drafted("Done.", entries=[line("a", [one], NEW_WORDS, ids[:1])]))
    nothing_near(world)
    said = discuss.say(world.home, disc, "Only shelves.")
    assert len(discuss.DOCTRINE) + len(prompts[0]) < discuss.CALL_CHARS and "EVERYTHING BEHIND" not in prompts[0]
    assert said["problem"] == f"{kept_whole(TITLES[0])} {too_much(TITLES[0])}" and brings(world, disc) is None
    discuss.apply(world.home, disc, 1)
    assert len(sides(world, NEW_WORDS)[0]) == 183


def test_what_was_promised_goes_before_the_subject(world):
    """Else a subject with a great deal behind it would keep the other out for good."""
    one, two = world.principle(TITLES[0]), world.principle(TITLES[1])
    a, b = arrive(world, 100, 80), arrive(world, 300, 80)
    stand(world, one, a, [])
    stand(world, two, b, [])
    disc = discuss.start(world.home, "entry", one)["discussion"]
    prompts, _left = answers(world, drafted("Next.", entries=[line("j", [two], OTHER, b[:1])]), drafted("Now.", entries=[line("j", [two], OTHER, b[:1])]))
    nothing_near(world)
    assert discuss.say(world.home, disc, "And the jars.")["problem"].endswith(coming(TITLES[1]))
    assert discuss.say(world.home, disc, "Go on.")["problem"] is None
    assert [f"{a[5]} 2026-" in p for p in prompts] == [True, False] and [f"{b[5]} 2026-" in p for p in prompts] == [False, True]


@pytest.mark.parametrize("before", [True, False])
def test_a_correction_that_does_not_fit_is_not_sent(world, before):
    disc, one, _ids = whole_page(world)
    slip = {**line("a", [one], NEW_WORDS), "about": "nothing"}
    prompts, left = answers(world, *([drafted("One.", entries=[line("a", [one], "You want a dry fit")])] if before else []),
                            drafted("Two.", entries=[slip], summary="small " * 60_000), "Not to be asked for.")
    nothing_near(world)
    if before:
        discuss.say(world.home, disc, "Shorter.")
    stood = discuss.data(world.home, disc)["draft"]
    said = discuss.say(world.home, disc, "On shelves.")
    assert len(left) == 1 and not said["moved"] and discuss.data(world.home, disc)["draft"] == stood
    assert said["problem"] == ("Self-learn's draft of that change had a fault, and to correct it takes more than fits one request. "
                               + ("Your draft is unchanged." if before else "Nothing was put into the draft."))


@pytest.mark.parametrize("whole", ["the order as it is", "{}", "no part has anything", "null"])
@pytest.mark.parametrize("before", ["two changes and an answer", "nothing"])
def test_only_null_empties_a_draft(world, whole, before):
    disc, two, three = whole_page(world)[0], world.principle(TITLES[1]), world.principle(TITLES[2])
    given = {"the order as it is": json.dumps({"order": [p["id"] for p in page.data(world.home)["principles"]]}), "{}": "{}",
             "no part has anything": json.dumps({"summary": "Nothing.", "entries": [], "order": None}), "null": "null"}[whole]
    first = drafted("Yes.", entries=[line("j", [two], OTHER), line("s", [three], "You sharpen first")],
                    settled=[{"text": WAITING, "answer": "Toys too."}])
    prompts, _left = answers(world, *([first] if before != "nothing" else []), f"As it is.\n{discuss.MARK}\n{given}")
    nothing_near(world)
    if before != "nothing":
        discuss.say(world.home, disc, "Jars, sharpening, and toys too.")
    stood = discuss.data(world.home, disc)["draft"]
    did = world.json("discuss", "say", disc, "--words", "Leave the order alone.", code=int(whole != "null"))
    assert len(prompts) == (1 if before == "nothing" else 2) and did["draft"] is None
    if whole == "null":
        assert (did["moved"], did["problem"]) == (True, None) and discuss.data(world.home, disc)["draft"] is None
        return
    assert not did["moved"] and discuss.data(world.home, disc)["draft"] == stood
    assert did["problem"] == ("Nothing was put into the draft." if before == "nothing" else "Your draft is unchanged.")
    if before != "nothing":
        assert [c["kind"] for c in stood["cards"]] == ["reword", "reword", "settle"]
        discuss.apply(world.home, disc, 1)
        assert world.principle(OTHER) and view.portrait(world.home)["unsure"] == []


def test_a_folded_conclusion_is_talked_over_and_settled_as_what_it_became(world, monkeypatch):
    """The finding still stands as it was written: no night has checked it since the fold."""
    old = world.principle(TITLES[0])
    world.write(pie(old))
    world.json("findings")
    ref = world.read()["open"]["id"]

    def fold(cs):
        was = next(e for e in cs["F"] if e["id"] == old)
        new = user_model.fresh_entry(cs, "F", title="You try every joint dry", because="You said it of shelves and of drawers.",
                                     moments=[*was["moments"], world.ids[4]], against=list(was["against"]),
                                     acted_on="asked for a dry fit", acted_against="glued without one")
        user_model.lapsed(was, f"consolidated-into:{new['id']}")
        return new["id"]
    new = user_model.revise(world.home, fold, by="distiller", message="Folded")
    # What was decided and guessed from it before the fold, and from the new one since.
    went_by = {old: ("case-0a0a0a0a", "2026-01-10"), new: ("case-0b0b0b0b", "2026-01-20"), world.principle(TITLES[1]): ("case-0c0c0c0c", "2026-01-15")}
    monkeypatch.setattr(outcomes, "decisions", lambda home: [
        {"case": case, "actor": "steward", "from": [i], "at": f"{day}T12:00:00Z", "date": day, "result": "stood",
         "about": "glue", "decided": "waited", "question": "", "because": "", "events": [], "answer": None} for i, (case, day) in went_by.items()])
    monkeypatch.setattr(foresight, "rows", lambda home: [
        {"moment": world.ids[n + 10], "from": [i], "at": f"{day}T12:00:00Z", "verdict": "different"} for n, (i, (_case, day)) in enumerate(went_by.items())])
    disc = discuss.start(world.home, "finding", ref)["discussion"]
    prompts, session = [], ask.summary_session
    monkeypatch.setattr(ask, "summary_session", lambda spec: prompts.append(spec.prompt) or session(spec))
    world.replies = [drafted("Joints.", entries=[line("a", [new], "You try a joint dry when it is new to you")])]
    discuss.say(world.home, disc, "Only when the joint is new to me.")
    behind = prompts[0].split("CONCLUSIONS NOW")[1].split("CHANGED SINCE THEN")[0]
    assert f'"{old}":{{"became":"{new}"}}' in behind and "You said it of shelves and of drawers." in behind
    assert f"{new} for (0 left out)" in behind and f"{old} for" not in behind and world.ids[4] in behind
    assert "case-0c0c0c0c" not in behind and "2026-01-15" not in behind
    for i in (old, new):
        case, day = went_by[i]
        assert f'"case":"{case}","actor":"steward","from":["{i}"]' in behind, i
        assert f'{{"day":"{day}","result":"different","from":["{i}"]}}' in behind, i
    assert world.read(open=ref)["open"]["state"] == "standing"
    discuss.apply(world.home, disc, 1)
    assert world.read(open=ref)["open"]["state"] == "settled"
    discuss.undo(world.home, disc)
    assert world.read(open=ref)["open"]["state"] == "standing"
