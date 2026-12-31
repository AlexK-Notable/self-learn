"""What a lesson's occasions say, and what the steward and the overseer do
with it. Invented events only; the reader's cache is a stand-in."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn import ledger_ops, occasions, reads, reads_wire, steward, steward_inputs, verbs
from self_learn.occasions import states
from self_learn.overseer import health
from self_learn.overseer import run as overseer_run
from self_learn.records import Record
from support import days_ago, make_env, make_home
from test_skill_loads import _tracked, _write_always_loaded, _write_skill_lesson
from test_steward import _configure_steward
from test_steward_inputs import OTHER, THIRD, _asst, _fire, _routed, _write_session
from test_u3b_steward_authority import (  # noqa: F401 -- three are fixtures
    _case, _hook_input, _notifications, _route_through_a_case, _stage_pairs, claude_dir, hooks_on, roots,
)

RID = "lrn-0cc00001"


@dataclass
class Coverage:
    due: int = 100
    read: int = 90
    waiting: int = 10
    failed: int = 0
    expired: int = 0
    skipped: int = 40
    share: float | None = 0.9
    since: str | None = None
    reader_checked: int = 0
    reader_missed: int = 0
    held: int = 0


def stand_in(monkeypatch, coverage=None, searches=None, reader=True) -> dict:
    """`occasions.store` and `occasions.spend`, which other tests cover.
    Counts how often each is asked."""
    asked = {"coverage": 0, "searches": 0}

    def answer(name, value):
        def ask(*_args, **_kwargs):
            asked[name] += 1
            return value
        return ask

    store = SimpleNamespace(undecided=lambda *a, **kw: {}, coverage=answer("coverage", coverage), searches=answer("searches", searches or {}))
    spend = SimpleNamespace(status=lambda home, now: {"stopped": False})
    for name, module in (("store", store), ("spend", spend)):
        monkeypatch.setitem(sys.modules, f"self_learn.occasions.{name}", module)
        monkeypatch.setattr(occasions, name, module, raising=False)
    switches = {"occasions.reader_enabled": reader, "occasions.search_enabled": True}
    monkeypatch.setattr(states, "_switched_on", lambda _home, name: switches[name])
    return asked


def occasion(record: str, nonce: str, result: str, presence: str, *, session: int = 1,
             days: int = 2, checked: bool = True, **extra) -> dict:
    outcome = {"followed": "suspected-compliance", "unclear": "cannot-tell"}.get(result, "suspected-violation")
    return {"kind": "fire", "record": record, "nonce": nonce, "ts": days_ago(0),
            "occurred_at": days_ago(days), "origin": f"transcript:session-{session}#L{len(nonce)}",
            "line_format": "newline-v1", "result": result, "outcome": outcome, "presence": presence,
            "found_by": "search", "checked": checked, **extra}


def _row(home: Path, record_id: str = RID, **kwargs) -> dict:
    record = Record.from_path(ledger_ops.find_record_path(home, record_id))
    return states.summary(home, **kwargs).lesson(record)


@pytest.mark.parametrize(("state", "words", "found"), [
    ("misplaced", "happened once while the agent did not have it", [("problem", "absent", 1, True)]),
    ("came-up", "Never in front of the agent.", [("problem", "absent", 1, False)]),
    ("too-weak", "did not follow it 2 times",
     [("ignored", "present", 1, True), ("problem", "present", 2, True), ("followed", "present", 3, False)]),
    ("came-up", "In front of the agent 2 times, followed 0.",
     [("ignored", "present", 1, True), ("ignored", "present", 1, True)]),
    ("fine-without-it", "as the lesson wants 4 times without it",
     [("followed", "absent", n % 3, False) for n in range(4)] + [("ignored", "absent", 1, True), ("unclear", "absent", 1, True)]),
    ("came-up", "Came up 7 times",
     [("followed", "absent", n % 3, False) for n in range(4)] + [("unclear", "absent", n, True) for n in range(3)]),
    ("came-up", "Never in front of the agent.", [("followed", "absent", n % 2, False) for n in range(6)]),
    ("came-up", "Came up 6 times",
     [("followed", "absent", n % 2, False) for n in range(5)] + [("unclear", "absent", 2, True)]),
    ("fine-without-it", "as the lesson wants 6 times without it",
     [("followed", "absent", n % 2, False) for n in range(5)] + [("followed", "absent", 2, True)]),
    ("working", "In front of the agent 2 times, followed 1.",
     [("followed", "present", 1, False), ("ignored", "present", 2, True), ("followed", "absent", 3, False)]),
])
def test_each_state_and_its_sentence(tmp_path, monkeypatch, state, words, found):
    home = make_home(tmp_path)
    stand_in(monkeypatch)
    _write_always_loaded(home, RID)
    _tracked(home, [occasion(RID, f"a{i}", result, presence, session=session, checked=checked)
                    for i, (result, presence, session, checked) in enumerate(found)])
    row = _row(home)
    assert row["state"] == state, row
    assert words in row["sentence"]
    assert row["came_up"] == len(found) == row["present"] + row["absent"] + row["unknown"]


def _placed(home: Path, days: int) -> Record:
    _write_always_loaded(home, RID)
    path = home / "user" / "resolved" / f"{RID}.md"
    record = Record.from_path(path)
    record.set_routing({"routed_at": days_ago(days), "destination": "claude-md", "by": "human"})
    record.append_dismissed_suspect({"ref": "aside", "ts": days_ago(3), "why": "unrelated"})
    record.write(path)
    return record


def test_only_this_placements_own_occasions_count(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    stand_in(monkeypatch)
    _placed(home, 10)
    _tracked(home, [
        occasion(RID, "counts", "followed", "present", days=3),
        occasion(RID, "aside", "problem", "absent", days=3),
        occasion(RID, "older", "problem", "absent", days=12),
        {"kind": "fire", "record": RID, "nonce": "miner", "ts": days_ago(1), "presence": "absent",
         "outcome": "suspected-violation"},
    ])
    row = _row(home)
    assert (row["state"], row["came_up"]) == ("working", 1)
    assert row["sentence"].startswith("Came up once in the 10 days since it was placed.")


@pytest.mark.parametrize(("coverage", "reader", "searched", "placed", "reason"), [
    (Coverage(), True, 5, 40, None),
    (Coverage(share=0.8), True, 5, 40, None),
    (None, True, 5, 40, "nothing-recorded"),
    (Coverage(share=None, due=0), True, 5, 40, "nothing-recorded"),
    (Coverage(share=0.79), True, 5, 40, "too-little-read"),
    (Coverage(share=0.79), False, 5, 40, "reader-off"),
    (Coverage(), True, 5, 29, "too-new"),
    (Coverage(), True, None, 40, "not-searched"),
    (Coverage(), True, 31, 40, "not-searched"),
    (Coverage(), True, "older words", 40, "not-searched"),
    (Coverage(), True, -1, 40, "not-searched"),
    (Coverage(share=None, held=1), True, 5, 40, "files-held"),
    (Coverage(share=None, held=1, read=50), True, 5, 40, "too-little-read"),
    (Coverage(share=None, held=2, due=0, read=0), True, 5, 40, "files-held"),
])
def test_silence_means_not_needed_only_after_looking(tmp_path, monkeypatch, coverage, reader, searched, placed, reason):
    home = make_home(tmp_path)
    record = _placed(home, placed)
    search = None if searched is None else SimpleNamespace(
        found=0, at=days_ago(searched if isinstance(searched, int) else 5),
        text_sha=states.text_sha(record) if isinstance(searched, int) else "other")
    stand_in(monkeypatch, coverage, {RID: search} if search else {}, reader)
    row = _row(home)
    assert (row["state"], row["reason"]) == ("not-looked-enough" if reason else "not-needed", reason)
    assert row["sentence"].startswith("Looked for in 30 days of work" if not reason else "Not seen to come up, but")


@pytest.mark.parametrize("searched", [5, 31])
def test_a_search_that_found_something_never_reads_as_silence(tmp_path, monkeypatch, searched):
    home = make_home(tmp_path)
    record = _placed(home, 40)
    stand_in(monkeypatch, Coverage(), {RID: SimpleNamespace(
        found=1, at=days_ago(searched), text_sha=states.text_sha(record))})
    row = _row(home)
    assert (row["state"], row["reason"]) == ("not-looked-enough", "found-not-counted")
    assert "found a moment" in row["sentence"] and "not among the counted ones" in row["sentence"]
    _tracked(home, [occasion(RID, "a", "followed", "present")])
    assert _row(home)["state"] == "working"


def test_did_not_come_up_is_always_about_thirty_days(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    record = _placed(home, 50)
    asked = []
    stand_in(monkeypatch, None, {RID: SimpleNamespace(
        found=0, at=days_ago(5), text_sha=states.text_sha(record))})

    def coverage(_home, *, days, now):
        asked.append(days)
        return Coverage(share=0.11 if days == 30 else 1.0)

    monkeypatch.setattr(occasions.store, "coverage", coverage)
    assert _row(home, days=3)["reason"] == "too-little-read"
    assert _row(home, days=90)["reason"] == "too-little-read"
    assert set(asked) == {30}
    assert "from the last 30 days" in states.summary(home, days=90).coverage["sentence"]
    assert set(asked) == {30}, "nothing older than that is kept"
    monkeypatch.setattr(occasions.store, "coverage", lambda *_a, **_k: Coverage())
    assert _row(home, days=90)["sentence"] == "Looked for in 30 days of work, did not come up."
    _tracked(home, [occasion(RID, "a", "followed", "present", days=10)])
    row = _row(home, days=3)
    assert (row["came_up"], row["reason"]) == (0, "came-up-earlier")
    assert row["sentence"] == "Did not come up in 3 days, but it did earlier in the last 30."


def test_held_files_leave_the_known_counts_readable(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    _write_always_loaded(home, RID)
    for held, due, words in ((1, 100, "Read 90 of the 100 pieces"), (2, 0, "2 transcripts could not be read yet")):
        stand_in(monkeypatch, Coverage(share=None, held=held, due=due, read=min(due, 90)))
        reply = reads.answer_without_upkeep(home, {
            "v": reads_wire.VERSION, "home": str(home), "read": "rule-use", "args": {}})
        assert reply["ok"], reply
        read = reply["data"]["occasion_coverage"]
        assert read["held"] == held and words in read["sentence"] and "%" not in read["sentence"]
        assert "could not be read yet" in read["sentence"] and "No work" not in read["sentence"]


def test_work_the_earlier_rule_skipped_is_said_only_while_there_is_some():
    """Until S-309 the reader passed over half of agents' own work; that work is counted until it is 30 days old."""
    read = {**vars(Coverage()), "reader_enabled": True}
    said = states._coverage_sentence(read, 30)
    assert said.startswith("Read 90 of the 100 pieces") and "(90%), and the earlier rule, which read only half of what agents did on their own, left 40 more unread." in said
    said = states._coverage_sentence({**read, "skipped": 0}, 30)
    assert said.startswith("Read 90 of the 100 pieces") and "(90%)." in said and "earlier rule" not in said


def test_rule_use_keeps_occasions_apart_from_the_miners_checks(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    asked = stand_in(monkeypatch, Coverage(share=0.796, reader_checked=10, reader_missed=3))
    for n in range(1, 4):
        _write_always_loaded(home, f"lrn-0cc0000{n}")
    _tracked(home, [
        occasion(RID, "a", "ignored", "present"),
        {"kind": "fire", "record": RID, "nonce": "m", "ts": days_ago(1), "presence": "present",
         "outcome": "suspected-compliance"},
    ])
    data = reads.answer_without_upkeep(home, {
        "v": reads_wire.VERSION, "home": str(home), "read": "rule-use", "args": {}})["data"]
    row = next(r for r in data["rows"] if r["id"] == RID)
    assert (row["judged"]["checks"], row["judged"]["kept"]) == (1, 1)
    assert (row["occasions"]["came_up"], row["occasions"]["ignored"]) == (1, 1)
    read = data["occasion_coverage"]
    assert read["due"] == 100 and read["reader_enabled"] is True and read["embedding"] == {"stopped": False}
    assert "(79%)" in read["sentence"] and "had missed 3" in read["sentence"]
    assert asked == {"coverage": 1, "searches": 1}, "one read each, however many lessons"


# ----------------------------------------------------------------- the steward


@pytest.fixture
def ledger(tmp_path, roots, monkeypatch):  # noqa: F811
    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    monkeypatch.setenv("SELF_LEARN_ACTOR", "testhost")
    monkeypatch.setenv("SELF_LEARN_EMBED_PROVIDER", "none")
    stand_in(monkeypatch)
    return env


def _offered(home: Path) -> list[tuple[str | None, list[str]]]:
    return [((row.get("occasions") or {}).get("state"), [e["nonce"] for e in row["events"]])
            for row in steward._suspected_violation_inputs(home)]


def _settle(home: Path, run_id: str) -> None:
    """A committed run that decided what is offered now, changing nothing."""
    inputs = steward._suspected_violation_inputs(home)
    assert inputs, "positive control: there is something to decide"
    steward._publish_manifest(home, {
        "version": 1, "actor": "steward", "run_id": run_id, "started_at": days_ago(0), "status": "complete",
        "packets": [{"index": 1, "inputs": inputs, "records": [row["record"] for row in inputs],
                     "dispositions": {row["record"]: {"state": "applied", "input_version": row["version"],
                                                      "case": "case-0000beef"} for row in inputs}}],
    }, reason="decided")


def test_occasions_reach_the_steward_together_and_once(ledger):
    home = ledger.ledger
    _routed(home, RID)
    _tracked(home, [occasion(RID, "a", "ignored", "present", session=1, days=0)])
    assert _offered(home) == [], "one session proves nothing"
    plain = _fire(home, RID)
    assert _offered(home) == [(None, [plain])], "the miner's own fire is offered as before"

    _tracked(home, [occasion(RID, "b", "problem", "present", session=2, days=0),
                    occasion(RID, "c", "ignored", "present", session=3, days=0)])
    assert _offered(home) == [("too-weak", [plain, "a", "b", "c"])]
    _settle(home, "run-0cc000000001")
    assert _offered(home) == []

    # An occasion leaving the window makes the set a new one, not a new input.
    events = home / "telemetry" / "invented.jsonl"
    events.write_text("".join(line for line in events.read_text().splitlines(True) if '"nonce": "a"' not in line))
    assert _offered(home) == []
    _tracked(home, [occasion(RID, "d", "ignored", "present", session=4, days=0)])
    (row,) = steward._suspected_violation_inputs(home)
    assert [e["nonce"] for e in row["events"]] == ["d"]
    assert row["occasions"]["earlier"] == 2 and "Came up 3 times" in row["occasions"]["sentence"]
    verbs.confirm_recurrence(home, RID, event_ref="d", no_push=True)
    assert _offered(home) == [], "a confirmed one is settled without a run"


def _replace_routing(home: Path, routed_at) -> None:
    path = ledger_ops.find_record_path(home, RID)
    record = Record.from_path(path)
    record.set_routing({**(record.routing or {}), "routed_at": routed_at})
    record.write(path)


@pytest.mark.parametrize("bad", [None, "some day"])
def test_what_cannot_be_dated_to_this_placement_selects_nothing(ledger, bad):
    home = ledger.ledger
    _routed(home, RID)
    _tracked(home, [{**occasion(RID, "undated", "problem", "absent"), "occurred_at": bad}])
    assert _offered(home) == [] and _row(home)["came_up"] == 0
    _tracked(home, [occasion(RID, "dated", "problem", "absent", days=0)])
    assert _offered(home) == [("misplaced", ["dated"])], "positive control"
    plain = _fire(home, RID)
    _replace_routing(home, bad)
    assert _offered(home) == [(None, [plain])], "the miner's fires keep their own rule"
    row = _row(home)
    assert (row["came_up"], row["reason"]) == (0, "no-placement-date")


def test_the_brief_shows_every_event_and_an_excerpt_from_each_session(roots):  # noqa: F811
    fires = [{"nonce": f"f{n}", "ts": days_ago(1), "origin": f"transcript:{OTHER}#L2",
              "line_format": "newline-v1", "outcome": "suspected-violation"} for n in range(7)]
    many = [{**occasion(RID, f"e{n}", "ignored", "present"), "origin": f"transcript:{THIRD}#L2"} for n in range(9)]
    first = {**occasion(RID, "only", "ignored", "present"), "origin": f"transcript:{OTHER}#L2"}
    text, stats = steward_inputs.fire_pack([*fires, first, *many], roots=[roots], budget=1000)
    for event in (*fires, first, *many):
        line = next(line for line in text.splitlines() if line.startswith(f"  event {event['nonce']}: "))
        assert event["origin"] in line
    shown = text[text.index("[occasions]"):].split("  event ")
    assert "matched its own shell" in next(part for part in shown if part.startswith("only: "))
    assert any("checked the result" in part for part in shown if part.startswith("e"))
    assert stats["items"] == 17 and stats["excerpt_chars"] <= 1000
    assert "needs its own item" in text, "a miner's fire is not settled by the case alone"

    # Long moments share the budget, so the first cannot use up the second's.
    for session in ("long-1", "long-2"):
        _write_session(roots, session, [_asst(f"{session} step {n} " + "word " * 200, n) for n in range(1, 6)])
    pair = [{**occasion(RID, session, "ignored", "present"), "origin": f"transcript:{session}#L3"}
            for session in ("long-1", "long-2")]
    text, stats = steward_inputs.fire_pack(pair, roots=[roots], budget=3000)
    assert "long-1 step 3" in text and "long-2 step 3" in text and stats["excerpted"] == 2


def test_a_decided_state_does_not_hide_the_next_one(ledger):
    home = ledger.ledger
    _routed(home, RID)
    _tracked(home, [occasion(RID, "gone", "problem", "absent", days=0),
                    occasion(RID, "a", "ignored", "present", session=1, days=0),
                    occasion(RID, "b", "ignored", "present", session=2, days=0)])
    assert _offered(home) == [("misplaced", ["gone"])]
    _settle(home, "run-0cc000000002")
    assert _offered(home) == [("too-weak", ["a", "b"])]


def test_a_silent_hook_can_be_set_aside_but_not_called_a_recurrence(ledger):
    home = ledger.ledger
    _routed(home, RID)
    _tracked(home, [occasion(RID, "quiet", "followed", "unknown", checked=False, hook_silent=True, days=0),
                    occasion(RID, "plain", "followed", "present", days=0)])
    assert _offered(home) == [("hook-gap", ["quiet"])]
    with pytest.raises(verbs.SheetLineError, match="said nothing"):
        verbs.confirm_recurrence(home, RID, event_ref="quiet", no_push=True)
    with pytest.raises(verbs.SheetLineError, match="no recurrence-suspect"):
        verbs.dismiss_suspect(home, RID, event_ref="plain", why="other", no_push=True)
    verbs.dismiss_suspect(home, RID, event_ref="quiet", why="unrelated", no_push=True)
    record = Record.from_path(ledger_ops.find_record_path(home, RID))
    assert record.dismissed_suspects[0]["basis"] == "hook-silent"
    assert _offered(home) == [] and _row(home)["state"] == "working"
    data = reads.answer_without_upkeep(home, {
        "v": reads_wire.VERSION, "home": str(home), "read": "rule-use", "args": {}})["data"]
    came_back = next(row for row in data["rows"] if row["id"] == RID)["came_back"]
    assert (came_back["reported"], came_back["dismissed"]) == (0, 0), "nobody said the problem came back"


def test_the_steward_changes_the_lesson_and_the_overseer_is_told(
    ledger, tmp_path, monkeypatch, claude_dir, hooks_on,  # noqa: F811
):
    home = ledger.ledger
    (tmp_path / "setup").mkdir()
    prior = _route_through_a_case(home, tmp_path / "setup", RID)
    _tracked(home, [occasion(RID, "a", "ignored", "present", session=1, days=0),
                    occasion(RID, "b", "problem", "present", session=2, days=0)])
    _configure_steward(home)
    _notifications(monkeypatch)
    since = days_ago(1)
    assert health.occasions_acted_on(home, since)["value"] == []
    prompts = []

    def session(spec):
        prompts.append(spec.prompt)
        case = _case([RID], "route", "route")
        case.update(kind="reconsider", supersedes=prior)
        return _stage_pairs(spec, {RID: (case, [
            {"id": RID, "verb": "route", "dest": "hook", "hook": _hook_input()}])})

    monkeypatch.setattr(steward.invocation, "write_session", session)
    assert steward.run(home).status == "applied"
    assert "[why it is here] too-weak: Came up 2 times" in prompts[0]
    assert steward_inputs.OCCASION_MEANING["too-weak"] in prompts[0]
    assert "  event b: at " in prompts[0] and "result problem (checked by a second reader)" in prompts[0]
    assert _offered(home) == []
    (done,) = health.occasions_acted_on(home, since)["value"]
    assert (done["lesson"], done["done"]) == (RID, "moved") and done["because"].startswith("too-weak: Came up 2")
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    assert health.occasions_acted_on(home, tomorrow)["value"] == []

    manifests = steward.committed_manifests(home)
    monkeypatch.setattr(steward, "committed_manifests", lambda _home: manifests)
    manifests[-1]["cases"][done["case"]]["items"][0]["verb"] = "note"
    assert health.occasions_acted_on(home, since)["value"] == [], "the case's label is not what was done to it"
    manifests[-1]["cases"][done["case"]]["items"][0]["verb"] = "route"
    manifests.complete = False
    row = health.occasions_acted_on(home, since)
    assert row["state"] == "incomplete" and len(row["value"]) == 1
    manifests.complete = True
    path = next((home / "cases").glob(f"*/{done['case']}.md"))
    path.write_text(path.read_text().replace("## Decision", "## Decision\n\nedited later", 1))
    row = health.occasions_acted_on(home, since)
    assert (row["state"], row["value"], row["unverified"]) == ("incomplete", [], [done["case"]])


# ----------------------------------------------------------------- the overseer


def test_the_overseer_gets_the_states_and_never_silence_as_a_fault(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    fine, quiet, new, reached = "lrn-0cc00011", "lrn-0cc00012", "lrn-0cc00013", "lrn-0cc00014"
    for rid in (fine, quiet, new):
        _write_always_loaded(home, rid)
    _write_skill_lesson(home, "alpha", reached)
    _write_skill_lesson(home, "beta", "lrn-0cc00015")
    _write_skill_lesson(home, "beta", "lrn-0cc00016")
    searched = Record.from_path(home / "user" / "resolved" / f"{quiet}.md")
    stand_in(monkeypatch, Coverage(), {quiet: SimpleNamespace(found=0, at=days_ago(1), text_sha=states.text_sha(searched))})
    _tracked(home, [occasion(fine, f"f{n}", "followed", "absent", session=n) for n in range(5)]
             + [occasion(reached, "r", "problem", "absent"),
                occasion("lrn-0cc00015", "s", "unclear", "absent"),
                {"ts": days_ago(40), "kind": "skill-load", "skill": "other", "session": "session-9",
                 "loaded_at": days_ago(40)}])
    rows = {row["kind"]: row for row in health.gather(home)}
    assert "no-fire-always-loaded" not in rows
    assert [item["lesson"] for item in rows["occasions-fine-without-it"]["value"]] == [fine]
    assert rows["occasions-not-needed"]["value"] == [quiet]
    assert (rows["occasions-not-looked-enough"]["count"], rows["occasions-not-looked-enough"]["value"]) == (
        2, {"not-searched": 2})
    assert rows["occasions-coverage"]["value"].startswith("Read 90 of the 100 pieces")
    assert rows["occasions-acted-on"]["value"] == []
    assert {e["skill"]: e["came_up_without_it"] for e in rows["skill-not-loaded"]["value"]} == {
        "alpha": [reached], "beta": []}
    assert "never ask the user about an occasion" in health.OCCASION_FACTS_DOCTRINE.lower().replace("\n", " ")
    json.dumps([rows[kind] for kind in health._OCCASION_KINDS])
    prompt = overseer_run._phase_b_prompt(tmp_path, (), ())
    assert health.OCCASION_FACTS_DOCTRINE in prompt
    assert all(kind in prompt for kind in health._OCCASION_KINDS)


def test_a_broken_cache_never_ends_the_overseers_packet(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    _write_skill_lesson(home, "alpha", RID)
    _tracked(home, [{"ts": days_ago(2), "kind": "skill-load", "skill": "other", "session": "session-9",
                     "loaded_at": days_ago(2)}])
    stand_in(monkeypatch)
    monkeypatch.setattr(states, "summary", lambda *_a, **_k: 1 / 0)
    rows = {row["kind"]: row for row in health.gather(home)}
    assert {rows[kind]["state"] for kind in health._OCCASION_KINDS[:4]} == {"unavailable"}
    assert rows["skill-not-loaded"]["value"][0]["came_up_without_it"] is None
