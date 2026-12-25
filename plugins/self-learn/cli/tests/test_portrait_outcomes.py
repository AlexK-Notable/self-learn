"""Real decisions, their receipts and what followed (S-264)."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from self_learn import skill_registry, user_model
from self_learn import attention, attention_answers, attribution, cases, execution_evidence, ledger_ops, verbs, workspace
from self_learn.overseer import conversation, run
from self_learn.portrait import foresight, outcomes
from self_learn.primitives import chrono
from support import git, make_behavior
from test_cases import _record
from test_portrait import home  # noqa: F401
from test_portrait_fit import A, B, applied, desk, lesson  # noqa: F401

LINE = "um-1234"


def decision(home, tmp_path, verb="reject", **kw):
    return _record(tmp_path, home, outcome=verb, dependencies={"user_model": [LINE + "@r2", LINE, "um-6789"]},
                   decision={"verb": verb, "confidence": "settled", "because": "You prefer short lessons."}, **kw)


def corrected(home, key, words):
    """The owner corrects a decision at their own terminal."""
    with attribution.process("human"):
        cases.observe(home, key, "corrected", by="human", text=words, words_by="human")


def test_count_each_case_once_only_when_cited(home, tmp_path):
    case = decision(home, tmp_path)
    applied(home, case, (A, "reject", "applied"))
    _record(tmp_path, home, decision={"because": "um-1234 is unrelated.", "confidence": "settled"})
    decision(home, tmp_path, actor="human")
    index = outcomes.by_line(home)
    assert set(index) == {LINE, "um-6789"}
    one = outcomes.summary(index[LINE])
    assert one == dict(count=1, stood=0, reversed=0, unknown=1, decisions=index[LINE], recent=index[LINE])
    assert one["decisions"][0]["case"] == case and one["decisions"][0]["carried_out"] is True
    assert "1 decision about lessons" in outcomes.record(index[LINE])
    assert outcomes.reversals(home) == []


def test_a_reading_is_not_a_verdict_on_a_decision(home, tmp_path):
    case = decision(home, tmp_path)

    def show(outcome, via="cli", covering="decision"):
        cases.observe(home, case, "presented", by="overseer", to="human", covering=covering,
                      outcome=outcome, via=via, text="A review")

    show("agreed")
    show("corrected", "overseer-conversation")
    show("corrected", covering="dependencies")
    assert outcomes.summary(outcomes.by_line(home)[LINE])["stood"] == 1
    show("corrected", via="review-ui")
    row, = outcomes.reversals(home)
    assert row["by"] == "human" and row["did"] == "You corrected the decision."
    assert row["from"] == [LINE, "um-6789"] and row["refs"][0] == LINE + "@r2"


def test_an_examination_needs_its_own_verdict(desk):
    a, b, c = [desk.case("reject") for _ in range(3)]
    findings = [{"case": key, "kind": "examined", "holds": value} for key, value in ((a, True), (b, False), (c, True))]
    desk.run("week", actor="overseer", findings=findings)
    for n, key in enumerate([a, b, c], 1):
        cases.observe(desk.home, key, "examined", by="overseer", text="Checked",
                      reserved_id=run._observation_id("week", n) if key != c else None)
    rows, = outcomes.by_line(desk.home).values()
    assert {r["case"]: r["result"] for r in rows} == {a: "stood", b: "reversed", c: "not known"}
    case, = outcomes.reversals(desk.home)
    assert case["moment"] == b and case["by"] == "overseer" and case["quote"] is None


def test_only_an_applied_opposite_on_the_same_lesson_counts(desk, tmp_path):
    case = desk.case("route")
    applied(desk.home, case, (A, "route", "applied"))
    other = _record(tmp_path, desk.home, actor="overseer", supersedes=case, kind="reconsider", records=[A, B])
    applied(desk.home, other, (A, "reject", "refused"), (B, "reject", "applied"))
    rows, = outcomes.by_line(desk.home).values()
    assert rows[0]["result"] == "not known"
    applied(desk.home, other, (A, "reject", "applied"), (B, "reject", "applied"))
    rows, = outcomes.by_line(desk.home).values()
    assert rows[0]["answer"]["successor"] == other
    assert rows[0]["answer"]["text"] == "The self-learn overseer turned down the lesson."


def test_a_real_undo_names_the_runner_and_ends_at_the_next_decision(home, tmp_path):
    ledger_ops.create_record(home, make_behavior(record_id=A))
    first = decision(home, tmp_path, "defer")
    second = decision(home, tmp_path)
    for key, verb, do in ((first, "defer", verbs.defer), (second, "reject", verbs.reject)):
        ref = execution_evidence.ExecutionRef("night", key, "abcd1234", "0" * 64, 1, A, verb, "steward")
        with attribution.job("steward"):
            do(home, A, execution=ref, no_push=True)
        applied(home, key, (A, verb, "applied"))
    with attribution.process("human"):
        verbs.reopen(home, A, note="Review the binding again.", no_push=True)
    rows = {r["case"]: r for r in outcomes.by_line(home)[LINE]}
    assert rows[first]["result"] == "not known"
    assert rows[second]["result"] == "reversed" and rows[second]["answer"]["by"] == "human"
    case, = outcomes.reversals(home)
    assert "Review the binding again." in case["did"] and case["quote"] is None


def reply(home, monkeypatch, kind, subject, refs, words):
    item = attention._new_item(kind, subject, title="Binding", since=chrono.now_iso(), refs=refs)
    monkeypatch.setattr(attention_answers, "_items", lambda h: [item])
    attention_answers.answer(home, item["id"], text=words, launch=False)


def test_a_reply_is_not_a_reversal_even_on_a_single_decision(home, tmp_path, monkeypatch):
    key = decision(home, tmp_path, "route")
    words = "Good, but tell me next time."
    reply(home, monkeypatch, "decided.instruction-line", key, [key], words)
    row, = outcomes.by_line(home)[LINE]
    event, = row["events"]
    assert event["quote"] == words and row["result"] == "not known"
    assert outcomes.reversals(home) == []


def test_a_whole_run_reply_is_not_an_answer_about_its_first_case(home, tmp_path, monkeypatch):
    first, second = decision(home, tmp_path), decision(home, tmp_path)
    words = "Why so many tonight?"
    reply(home, monkeypatch, "decided.steward-run", "night", [first, second], words)
    rows = outcomes.by_line(home)[LINE]
    assert {r["case"] for r in rows} == {first, second}
    for row in rows:
        event, = row["events"]
        assert event["quote"] == words and event["text"] == "You gave an answer linked to the decision."
        assert row["result"] == "not known"


def test_an_answer_follows_the_original_item_to_the_current_case(home, tmp_path, monkeypatch):
    original = decision(home, tmp_path, "route")
    middle = _record(tmp_path, home, kind="reconsider", outcome="no-action", supersedes=original)
    current = decision(home, tmp_path, "no-action", kind="reconsider", supersedes=middle)
    words = "No, take the binding rule out."
    reply(home, monkeypatch, "decided.instruction-line", original, [original], words)
    rows = {r["case"]: r for r in outcomes.by_line(home)[LINE]}
    event, = rows[current]["events"]
    assert event["quote"] == words and "inbox" in event["text"]
    assert rows[current]["result"] == "not known" and not rows[original]["events"]


def test_an_accepted_draft_is_a_choice_never_a_quote(home, tmp_path):
    key = decision(home, tmp_path)
    item = attention.item_id("decided.always-loaded", key)
    ref = conversation.record_choice(home, {"recorded_by": "human", "how": "draft-accepted",
                                           "item": item, "text": "Keep the lesson."})
    cases.observe(home, key, "statement", text=f"user overturned {item} in the inbox", by="human", ref=ref)
    row, = outcomes.by_line(home)[LINE]
    event, = row["events"]
    assert event["choice"] == "Keep the lesson." and not event.get("quote")
    assert row["result"] == "not known"


def test_a_repeat_and_retirement_are_context_not_a_verdict(desk, tmp_path):
    key = desk.case("route")
    applied(desk.home, key, (A, "route", "applied"))
    now = datetime.now(timezone.utc)
    record = make_behavior(record_id=A)
    for days in (-1, 1, 3):
        record.append_recurrence({"ts": chrono.now_iso(now + timedelta(days=days)), "origin": "test"})
    record.write(desk.home / "skills" / "s" / "resolved" / f"{A}.md")
    retired = _record(tmp_path, desk.home, outcome="retire")
    cases.receipt(desk.home, retired, {"sheet": "a.yaml", "at": chrono.now_iso(now + timedelta(days=2)),
                                      "items": [{"n": 1, "id": A, "verb": "retire", "state": "applied"}]})
    rows, = outcomes.by_line(desk.home).values()
    assert rows[0]["result"] == "not known"
    repeat, retirement = rows[0]["events"]
    assert "came up again" in repeat["text"] and retirement["successor"] == retired


@pytest.mark.parametrize("who", ["agent", "user"])
def test_the_owner_restored_the_hook(desk, who):
    key = desk.case("route", run_id="night")
    at = chrono.now_iso()
    desk.run("night", attention_effects=[{"case": key, "lesson": A, "at": at, "hook_activated": True}])
    item = attention.item_id("decided.hook-activated", f"{A}@{at}")
    workspace.append(desk.home, item, [{"role": who, "kind": "undo", "at": at},
                                      {"role": "user", "kind": "redo", "at": at}])
    rows, = outcomes.by_line(desk.home).values()
    assert [e["result"] for e in rows[0]["events"]] == ["reversed", "stood"]
    assert rows[0]["result"] == "stood" and outcomes.reversals(desk.home) == []
    workspace.append(desk.home, item, [{"role": "user", "kind": "undo", "at": at}])
    row, = outcomes.reversals(desk.home)
    assert row["by"] == "human" and row["did"] == "You undid the hook."


def test_a_settled_reversal_never_becomes_a_prediction(home, tmp_path):
    key = decision(home, tmp_path)
    cases.observe(home, key, "corrected", by="overseer", text="Review again")
    row, = outcomes.with_decisions(home, [])
    assert row["outcome"] is None and row["decision"] == key
    found = {"kind": "kept", "text": "The exception covers the binding."}
    saved = outcomes.receipt({**row, "outcome": found})
    assert saved == {"decision": key, "basis": row["basis"], "outcome": found}
    foresight.path(home).write_text(json.dumps(saved) + "\n")
    assert foresight.rows(home) == []
    assert outcomes.with_decisions(home, [])[0]["outcome"] == found
    corrected(home, key, "Use a separate rule.")
    newer, = outcomes.with_decisions(home, [])
    assert newer["moment"] != row["moment"]
    assert newer["by"] == "human" and newer["outcome"] is None and "Use a separate rule." in newer["did"]


@pytest.mark.parametrize("how", ["claimed", "inside-another-note"])
def test_a_correction_nobody_can_vouch_for_is_not_yours(home, tmp_path, how):
    """The line says `human`; its commit does not say a person wrote it."""
    key = decision(home, tmp_path)
    if how == "claimed":
        cases.observe(home, key, "corrected", by="human", text="write this")
    else:  # an old case, from before such a line was refused
        cases.observe(home, key, "examined", by="agent", text="looked at it")
        path = next((home / "cases").glob(f"*/{key}.md"))
        path.write_text(path.read_text().replace("looked at it", "looked at it\n"
            f"- obs-99999999 {chrono.now_iso()} human corrected: write this"))
        git(home, "commit", "-qam", "an old case")
    row, = outcomes.by_line(home)[LINE]
    event, = row["events"]
    assert event["ref"].startswith("obs-") and event["by"] is None and event["note_by"] is None
    assert "not known who wrote it" in event["text"] and "You corrected" not in event["text"]
    assert row["result"] == "not known" and outcomes.reversals(home) == []
    corrected(home, key, "Use a separate rule.")  # control: a vouched one is
    case, = outcomes.reversals(home)
    assert "You corrected the decision." in case["did"] and "Your note: Use a separate rule." in case["did"]
    assert "write this" not in case["did"]


@pytest.mark.parametrize("wrote, label", [
    ("human", "Your note: "), ("agent", "An agent's note: "), (None, "Recorded note, writer not known: "),
])
def test_putting_a_lesson_off_is_yours_and_its_note_says_who_wrote_it(home, tmp_path, wrote, label):
    """You clicked, so the reversal is yours; the words may be an agent's."""
    ledger_ops.create_record(home, make_behavior(record_id=A))
    key = decision(home, tmp_path, "route")
    change(home, "route", case=key)
    applied(home, key, (A, "route", "applied"))
    with attribution.process("human"):
        verbs.defer(home, A, until="2099-01-01", note="Wait for the new binding.", note_by=wrote, no_push=True)
    case, = outcomes.reversals(home)
    assert case["by"] == "human" and case["did"].startswith("You put the lesson aside for later.")
    assert label + "Wait for the new binding." in case["did"]


def test_only_moving_back_to_the_original_place_undoes_a_move(desk):
    moved = desk.case("rehome")
    first = ("moved", {"from": "skills/s", "to": "user", "by": "steward", "case": moved})
    second = ("moved", {"from": "user", "to": "skills/s", "by": "human"})
    lesson(desk.home, A, "Bind the pages", history=[first, ("moved", {**second[1], "to": "skills/t"})])
    rows, = outcomes.by_line(desk.home).values()
    assert rows[0]["result"] == "not known"
    lesson(desk.home, A, "Bind the pages", history=[first, second])
    row, = outcomes.reversals(desk.home)
    assert row["did"] == "You moved the lesson back."


def change(home, verb, *, case=None, by="human", tail="", lesson_id=A):
    """The exact ledger subject and final trailer. No host or hook runs."""
    subject = f"self-learn: {verb} {lesson_id}{tail}"
    body = f"By: {by}" if by else ""
    if case:
        ref = execution_evidence.ExecutionRef("night", case, "abcd1234", "0" * 64, 1, lesson_id, verb, "steward")
        body = execution_evidence.render_trailers(ref)
    git(home, "commit", "--allow-empty", "-q", "-m", subject, "-m", body)


def test_renaming_a_skill_preserves_the_route_until_an_actual_change(home, tmp_path):
    key = decision(home, tmp_path, "route")
    change(home, "route", case=key, tail=" → new-skill:binding")
    applied(home, key, (A, "route", "applied"))
    change(home, "reroute", tail=" → new-skill:bookbinding (skill rename binding, no case)")
    row, = outcomes.by_line(home)[LINE]
    assert row["result"] == "not known" and outcomes.reversals(home) == []
    change(home, "reject")
    case, = outcomes.reversals(home)
    assert case["did"] == "You turned down the lesson."


@pytest.mark.parametrize("offset", [-1, 0, 2, None])
def test_only_ending_a_deferral_early_is_an_undo(home, tmp_path, offset):
    key = decision(home, tmp_path, "defer")
    if offset is not None:
        due = datetime.now(timezone.utc).date() + timedelta(days=offset)
        change(home, "defer", case=key, tail=f" until {due}")
    applied(home, key, (A, "defer", "applied"))
    if offset is not None:
        change(home, "undefer")
    next_case = _record(tmp_path, home, kind="reconsider", supersedes=key)
    applied(home, next_case, (A, "undefer", "applied"))
    row, = outcomes.by_line(home)[LINE]
    assert row["result"] == ("reversed" if offset == 2 else "not known")


def test_the_owner_upheld_the_decision_after_an_adverse_review(desk):
    key = desk.case("route")
    desk.run("week", actor="overseer", findings=[{"case": key, "kind": "examined", "holds": False}])
    cases.observe(desk.home, key, "examined", by="overseer", text="Checked", reserved_id=run._observation_id("week", 1))
    cases.observe(desk.home, key, "presented", by="human", to="human", covering="decision", outcome="agreed",
                  via="cli", text="Keep the placement")
    rows, = outcomes.by_line(desk.home).values()
    assert len(rows[0]["events"]) == 2 and rows[0]["result"] == "stood"
    assert outcomes.reversals(desk.home) == []


@pytest.mark.parametrize("verb,tail,words", [
    ("reroute", " → claude-md:local", "moved the lesson"),
    ("hook deactivate", "", "turned off the hook"),
])
def test_hook_activation_cannot_hide_a_later_undo(home, tmp_path, verb, tail, words):
    key = decision(home, tmp_path, "route")
    change(home, "route", case=key, tail=" → hook")
    change(home, "hook activate", by="steward")
    applied(home, key, (A, "route", "applied"))
    change(home, verb, tail=tail)
    row, = outcomes.reversals(home)
    assert row["by"] == "human" and words in row["did"]
    assert row["situation"] == "should this become a standing rule?" and "put" in row["guessed"]
    assert row["because"] == "You prefer short lessons."


def test_one_of_several_lessons_was_reopened(home, tmp_path):
    key = decision(home, tmp_path, records=[A, B])
    change(home, "reject", case=key)
    applied(home, key, (A, "reject", "applied"), (B, "reject", "applied"))
    change(home, "reopen")
    row, = outcomes.reversals(home)
    assert "one of 2 lessons" in row["did"]


@pytest.mark.parametrize("by", ["steward", "overseer"])
def test_an_agent_strengthening_a_lesson_is_context(home, tmp_path, by):
    key = decision(home, tmp_path, "route")
    change(home, "route", case=key)
    applied(home, key, (A, "route", "applied"))
    change(home, "reroute", tail=" → hook", by=by)
    row, = outcomes.by_line(home)[LINE]
    event, = row["events"]
    assert event["by"] == by and "moved" in event["text"] and row["result"] == "not known"


def test_a_commit_with_no_actor_leaves_the_receipt_visible(home, tmp_path):
    key = decision(home, tmp_path, "route")
    change(home, "route", case=key)
    applied(home, key, (A, "route", "applied"))
    change(home, "reject", by=None)
    successor = _record(tmp_path, home, kind="reconsider", actor="overseer", supersedes=key)
    applied(home, successor, (A, "reject", "applied"))
    row, = outcomes.reversals(home)
    assert row["successor"] == successor and row["by"] == "overseer"


def test_an_agent_note_and_a_choice_must_be_fit_to_show(home, tmp_path):
    key = decision(home, tmp_path)
    item = attention.item_id("decided.instruction-line", key)
    ref = conversation.record_choice(home, {"recorded_by": "human", "how": "clicked", "item": item,
                                           "label": "Use case-1234beef"})
    cases.observe(home, key, "statement", text=f"user overturned {item} in the inbox", by="human", ref=ref)
    cases.observe(home, key, "corrected", text="They wanted the other binding.", by="steward")
    row, = outcomes.by_line(home)[LINE]
    choice, correction = row["events"]
    assert choice["ref"] == ref and correction["text"] == "The self-learn steward corrected the decision."
    assert not choice.get("choice") and not correction.get("note") and not row["answer"].get("note")


def test_the_rethink_knows_the_cited_version_is_old_or_dropped(desk):
    key = desk.case("reject")
    corrected(desk.home, key, "Keep the lesson")
    user_model.revise(desk.home, lambda c: c["D"][0].update(r=5, title="You like loose pages"),
                      by="distiller", message="new wording")
    row, = outcomes.reversals(desk.home)
    assert row["refs"][0] in row["why"] and "r5" in row["why"]
    user_model.revise(desk.home, lambda c: user_model.lapsed(c["D"][0], "No longer needed"),
                      by="distiller", message="dropped")
    dropped, = outcomes.reversals(desk.home)
    assert dropped["refs"][0] in dropped["why"] and "no longer" in dropped["why"]


def test_hook_undo_in_git_and_workspace_only_counts_once(desk):
    key = desk.case("route", run_id="night")
    change(desk.home, "route", case=key, tail=" → hook")
    applied(desk.home, key, (A, "route", "applied"))
    at = chrono.now_iso()
    desk.run("night", attention_effects=[{"case": key, "lesson": A, "at": at, "hook_activated": True}])
    change(desk.home, "hook deactivate")
    item = attention.item_id("decided.hook-activated", f"{A}@{at}")
    workspace.append(desk.home, item, [{"role": "user", "kind": "undo"}])
    rows, = outcomes.by_line(desk.home).values()
    event, = rows[0]["events"]
    assert event["ref"] == item and event["result"] == "reversed"
    change(desk.home, "hook activate")
    rows, = outcomes.by_line(desk.home).values()
    assert rows[0]["result"] == "stood"


def test_a_later_agent_verdict_reaches_the_rethink_alongside_your_correction(home, tmp_path):
    key = decision(home, tmp_path)
    corrected(home, key, "Keep the lesson")
    cases.observe(home, key, "corrected", by="overseer", text="The rejection was wrong")
    row, = outcomes.reversals(home)
    assert row["by"] == "human" and "The self-learn overseer corrected the decision." in row["did"]
    cases.observe(home, key, "presented", by="human", to="human", covering="decision", outcome="agreed",
                  via="cli", text="After reviewing")
    assert outcomes.by_line(home)[LINE][0]["result"] == "stood"


def test_inbox_words_follow_a_real_reversal_without_assigning_the_action_to_you(home, tmp_path, monkeypatch):
    key = decision(home, tmp_path, "route")
    applied(home, key, (A, "route", "applied"))
    words = "Please take that rule out."
    reply(home, monkeypatch, "decided.instruction-line", key, [key], words)
    successor = _record(tmp_path, home, kind="reconsider", supersedes=key)
    applied(home, successor, (A, "reject", "applied"))
    row, = outcomes.reversals(home)
    assert row["by"] == "steward" and row["quote"] == words and words in row["did"]


def test_counts_name_the_decisions_in_both_numbers():
    pair = [{"result": "stood"}, {"result": "reversed"}]
    assert outcomes.record(pair).endswith("1 decision stood. 1 decision was reversed.")
    assert outcomes.record(pair * 2).endswith("2 decisions stood. 2 decisions were reversed.")


def test_receipts_in_the_same_second_do_not_establish_order(home, tmp_path):
    key = decision(home, tmp_path, "route")
    other = _record(tmp_path, home)
    when = chrono.now_iso()
    for case, verb in ((key, "route"), (other, "reject")):
        cases.receipt(home, case, {"sheet": "a.yaml", "at": when,
                                  "items": [{"n": 1, "id": A, "verb": verb, "state": "applied"}]})
    assert outcomes.by_line(home)[LINE][0]["result"] == "not known"
    change(home, "route", case=key)
    change(home, "defer", tail=" until 2099-01-01")
    assert outcomes.by_line(home)[LINE][0]["result"] == "reversed"


@pytest.mark.parametrize("undo", ["reopen", "route"])
def test_a_retirement_can_be_undone_by_an_agent(home, tmp_path, undo):
    key = decision(home, tmp_path, "retire")
    change(home, "retire", case=key)
    applied(home, key, (A, "retire", "applied"))
    change(home, undo, by="agent\nGrant: stmt-0123abcd")
    row, = outcomes.reversals(home)
    assert row["by"] == "agent" and row["did"].startswith("An agent ")


def test_an_old_reroute_gets_its_actor_from_the_route_receipt(home, tmp_path):
    key = decision(home, tmp_path, "route")
    change(home, "route", case=key)
    applied(home, key, (A, "route", "applied"))
    change(home, "reroute", by=None, tail=" → hook")
    successor = _record(tmp_path, home, outcome="route", kind="reconsider", actor="overseer", supersedes=key)
    applied(home, successor, (A, "route", "applied"))
    row, = outcomes.by_line(home)[LINE]
    event, = row["events"]
    assert event["by"] == "overseer" and event["successor"] == successor
    assert "moved" in event["text"] and row["result"] == "not known"


def test_a_skill_undo_is_about_the_creation_case(desk, monkeypatch):
    key = desk.case("route", actor="overseer")
    at = chrono.now_iso()
    stamp = {"case": key, "at": at, "by": "overseer"}
    registry = skill_registry.Registry(skills={"binding": {"created": stamp, "status": "live"}})
    monkeypatch.setattr(skill_registry, "load", lambda home: registry)
    item = attention.item_id("decided.skill", f"binding:written@{at}")
    workspace.append(desk.home, item, [{"role": "user", "kind": "undo"}])
    row, = outcomes.reversals(desk.home)
    assert row["decision"] == key and row["did"] == "You undid the skill change."


def test_a_merge_breaks_the_chain_of_commits(home, tmp_path):
    key = decision(home, tmp_path, "route")
    change(home, "route", case=key)
    applied(home, key, (A, "route", "applied"))
    side = git(home, "commit-tree", "HEAD^{tree}", "-p", "HEAD~1", "-m", "parallel").stdout.strip()
    git(home, "merge", "--no-ff", "-m", "merge", side)
    change(home, "reject")
    row, = outcomes.by_line(home)[LINE]
    assert row["result"] == "not known"


def test_a_damaged_case_does_not_hide_the_intact_one(home, tmp_path):
    broken, intact = decision(home, tmp_path), decision(home, tmp_path)
    path, = (home / "cases").glob(f"*/{broken}.md")
    path.write_text(path.read_text().replace("should this become a standing rule?", "changed after signing"))
    row, = outcomes.by_line(home)[LINE]
    assert row["case"] == intact


def test_an_answer_naming_a_case_on_purpose_stays_with_it(home, tmp_path):
    key = decision(home, tmp_path)
    words = "I meant the long rule."
    statement = {"id": "stmt-12345678", "at": chrono.now_iso(), "verbatim": words,
                 "source": {"surface": "cli"}, "answers": {"ref": key}}
    (home / "user-statements.jsonl").write_text(json.dumps(statement) + "\n")
    row, = outcomes.by_line(home)[LINE]
    event, = row["events"]
    assert event["quote"] == words and row["result"] == "not known"
