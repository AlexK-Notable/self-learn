"""Real decisions, their receipts and what followed (S-264)."""

import json
from datetime import datetime, timedelta, timezone

from self_learn import attention, attention_answers, attribution, cases, execution_evidence, ledger_ops, verbs, workspace
from self_learn.overseer import conversation, run
from self_learn.portrait import foresight, outcomes
from self_learn.primitives import chrono
from support import make_behavior
from test_cases import _record
from test_portrait import home  # noqa: F401
from test_portrait_fit import A, B, applied, desk, lesson  # noqa: F401

LINE = "um-1234"


def decision(home, tmp_path, verb="reject", **kw):
    return _record(tmp_path, home, outcome=verb, dependencies={"user_model": [LINE + "@r2", LINE, "um-6789"]},
                   decision={"verb": verb, "confidence": "settled", "because": "You prefer short lessons."}, **kw)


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
    assert "1 decision about your lessons" in outcomes.record(index[LINE])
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


def test_the_workspace_answer_is_about_one_decision_or_a_whole_run(home, tmp_path, monkeypatch):
    first = decision(home, tmp_path)
    second = decision(home, tmp_path)
    line = attention._new_item("decided.instruction-line", first, title="Binding", since=chrono.now_iso(), refs=[first])
    whole = attention._new_item("decided.steward-run", "night", title="Nightly review", since=chrono.now_iso(), refs=[first, second])
    monkeypatch.setattr(attention_answers, "_items", lambda h: [whole, line])
    attention_answers.answer(home, whole["id"], text="Look again at the report.", launch=False)
    assert all(r["result"] == "not known" for r in outcomes.by_line(home)[LINE])
    words = "Keep the binding lesson."
    attention_answers.answer(home, line["id"], text=words, launch=False)
    row, = outcomes.reversals(home)
    assert row["moment"] == first and row["quote"] == words and row["by"] == "human"
    assert row["situation"] == "should this become a standing rule?" and "decided to turn down" in row["guessed"]
    assert row["because"] == "You prefer short lessons."


def test_an_accepted_draft_is_a_choice_never_a_quote(home, tmp_path):
    key = decision(home, tmp_path)
    item = attention.item_id("decided.always-loaded", key)
    ref = conversation.record_choice(home, {"recorded_by": "human", "how": "draft-accepted",
                                           "item": item, "text": "Keep the lesson."})
    cases.observe(home, key, "statement", text=f"user overturned {item} in the inbox", by="human", ref=ref)
    row, = outcomes.reversals(home)
    assert "Your choice: Keep the lesson." in row["did"] and row["quote"] is None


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


def test_an_undo_is_the_persons_only_when_the_person_clicked(desk):
    key = desk.case("route", run_id="night")
    at = chrono.now_iso()
    desk.run("night", attention_effects=[{"case": key, "lesson": A, "at": at, "hook_activated": True}])
    item = attention.item_id("decided.hook-activated", f"{A}@{at}")
    workspace.append(desk.home, item, [{"role": "agent", "kind": "undo"}, {"role": "user", "kind": "redo"}])
    row, = outcomes.reversals(desk.home)
    assert row["by"] == "agent" and row["did"] == "An agent undid the hook."
    workspace.append(desk.home, item, [{"role": "user", "kind": "undo"}])
    row, = outcomes.reversals(desk.home)
    assert row["by"] == "human"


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
    cases.observe(home, key, "corrected", by="human", text="Use a separate rule.")
    newer, = outcomes.with_decisions(home, [])
    assert newer["moment"] != row["moment"]
    assert newer["by"] == "human" and newer["outcome"] is None and "Use a separate rule." in newer["did"]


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
