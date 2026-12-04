"""Report question projections. All subjects, answers and source files are invented."""
import json

import pytest

from self_learn import attention, report_answers, weekly_facts


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def project(home, subject="q-index", **kwargs):
    return report_answers.project_questions(
        home, None, [{"subject_id": subject, "prompt": "Keep the index?"}], **kwargs,
    )[0]


def statement(number, text, second, **extra):
    return {"id": f"stmt-{number:08x}", "verbatim": text, "at": f"2026-04-05T11:00:{second:02}Z",
            "source": {}, "recorded_by": "human", "answers": {"kind": "question", "ref": "q-index"},
            **extra}


def choice(number, second, **extra):
    return {"id": f"chc-{number:08x}", "how": "clicked", "subject": "q-index",
            "at": f"2026-04-05T11:00:{second:02}Z", "label": "Keep it", "effect": "other",
            "option": "opt-keep", **extra}


def test_latest_effective_across_both_journals_then_a_statement_amendment(tmp_path):
    said = tmp_path / "user-statements.jsonl"
    choices = tmp_path / "attention" / "choices.jsonl"
    first = statement(1, "Only through March.", 1)
    write_rows(said, [first])
    write_rows(choices, [choice(2, 2), choice(3, 3, label="Close it", option="opt-close")])
    row = project(tmp_path, items=[])
    assert row["receipt"] == dict(answer_ref="chc-00000003", at="2026-04-05T11:00:03Z",
                                  effect="other", exact_text=None, option_id="opt-close",
                                  option_label="Close it", origin="clicked", revision=3,
                                  recorded_as="as your choice of the offered option")
    assert weekly_facts.question_states(tmp_path, ["q-index"])["q-index"]["answer"] == "Close it"
    amended = statement(4, "Keep it through June.", 4, amends=first["id"], answers={"ref": None})
    write_rows(said, [first, amended])
    row = project(tmp_path, items=[])
    assert (row["state"], row["receipt"]["revision"], row["receipt"]["exact_text"]) == (
        "answered", 4, "Keep it through June.")
    assert row["unavailable_reason"] and row["item_id"] is None


@pytest.mark.parametrize("store", ["attention/choices.jsonl", "user-statements.jsonl",
                                    "overseer/open-questions.yaml", "overseer/withdrawn.yaml",
                                    "attention/outcomes.jsonl"])
def test_damaged_journal_is_unknown_and_cannot_offer_a_write(tmp_path, store):
    assert project(tmp_path, items=[])["state"] == "closed"
    path = tmp_path / store
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{damaged", encoding="utf-8")
    row = project(tmp_path, items=[])
    assert row["state"] == "unknown" and row["unavailable_reason"]
    assert row["item_id"] is None and row["revision"] is None
    assert weekly_facts.question_states(tmp_path, ["q-index"])["q-index"]["state"] == "unknown"


def test_reading_binding_tracks_the_actual_stored_revision(tmp_path, monkeypatch):
    from self_learn import user_model
    from self_learn.overseer import conversation

    subject = "um-abcd@r2"
    monkeypatch.setattr(conversation, "_load_questions",
                        lambda home: [{"id": subject, "kind": "reading", "cases": []}])
    entry = {"id": "um-abcd", "r": 2}
    monkeypatch.setattr(user_model, "show", lambda home: {"containers": {"A": [entry]}})
    item_id = attention.item_id("decided.reading", subject)
    items = [{"id": item_id, "kind": "decided.reading", "subject": subject}]
    assert project(tmp_path, subject, items=items)["item_id"] == item_id
    entry["r"] = 3
    obsolete = project(tmp_path, subject, items=items)
    assert obsolete["state"] == "closed" and "revision" in obsolete["unavailable_reason"]
    assert obsolete["item_id"] is None


def test_unidentified_historic_prompt_is_readable_and_performs_no_gather(tmp_path, monkeypatch):
    monkeypatch.setattr(attention, "collect", lambda *a, **k: pytest.fail("unexpected gather"))
    rows = report_answers.project_questions(tmp_path, "2026-04-05", [{"prompt": "Keep the inserts?"}])
    assert rows[0]["prompt"] == "Keep the inserts?"
    assert rows[0]["state"] == "unknown" and rows[0]["unavailable_reason"]
    assert rows[0]["item_id"] is None and rows[0]["report_id"] == "2026-04-05"


def test_published_plan_cannot_authorize_a_later_plan_with_the_same_subject(tmp_path, monkeypatch):
    from self_learn.overseer import conversation

    row = {"id": "q-file", "kind": "ask", "needs": "user", "because": "system-change",
           "text": "File the index?", "cases": [], "plan": {"steps": ["File the first list."]}}
    monkeypatch.setattr(conversation, "_load_questions", lambda home: [row])
    item = {"id": attention.item_id("ask.system-change", "q-file"), "subject": "q-file",
            "options": [{"id": "opt-file", "label": "File it", "effect": "approve"}]}
    published = [dict(row)]
    prompts = [{"subject_id": "q-file", "prompt": row["text"]}]
    def show():
        return report_answers.project_questions(tmp_path, "2026-04-05", prompts,
                                                items=[item], published=published)[0]
    assert show()["item_id"] == item["id"]
    row["plan"] = {"steps": ["File both lists."]}
    assert show()["item_id"] is None and "differs" in show()["unavailable_reason"]


def test_archived_answers_with_no_provable_order_are_unknown(tmp_path):
    write_rows(tmp_path / "user-statements.jsonl", [statement(1, "Wait.", 1)])
    assert project(tmp_path, items=[])["receipt"]["exact_text"] == "Wait."
    write_rows(tmp_path / "attention" / "choices.jsonl", [choice(2, 1)])
    q = project(tmp_path, items=[])
    assert q["state"] == "unknown" and q["receipt"] is None and q["unavailable_reason"]


def test_persisted_revision_outlives_a_clock_adjustment(tmp_path):
    write_rows(tmp_path / "user-statements.jsonl", [statement(1, "Keep this copy.", 10)])
    write_rows(tmp_path / "attention" / "choices.jsonl", [choice(2, 5, answer_revision=2)])
    q = project(tmp_path, items=[])
    assert q["receipt"]["answer_ref"] == "chc-00000002" and q["receipt"]["revision"] == 2


def test_unknown_home_and_structurally_damaged_question_indexes(tmp_path):
    q = project(tmp_path / "missing", items=[])
    assert q["state"] == "unknown" and q["item_id"] is None
    assert project(tmp_path, items=[])["state"] == "closed"
    index = tmp_path / "overseer" / "open-questions.yaml"
    index.mkdir(parents=True)
    assert project(tmp_path, items=[])["state"] == "unknown"
    index.rmdir()
    (index.parent / "withdrawn.yaml").write_text('{"unexpected": []}', encoding="utf-8")
    assert project(tmp_path, items=[])["state"] == "unknown"


def test_old_conflict_statement_survives_index_rotation(tmp_path):
    item = attention.item_id("ask.conflict", "q-index")
    said = statement(1, "Use both entries.", 1,
                     answers={"kind": "instruction", "ref": "conflict:stmt-aaaaaaaa+stmt-bbbbbbbb"},
                     source={"message_ref": f"workspace:{item}#T1"})
    write_rows(tmp_path / "user-statements.jsonl", [said])
    q = project(tmp_path, items=[])
    assert q["state"] == "answered" and q["receipt"]["exact_text"] == "Use both entries."
    assert q["item_id"] is None


def test_prior_question_does_not_rebind_to_reintroduced_subject(tmp_path, monkeypatch):
    from self_learn.overseer import conversation
    row = {"id": "q-index", "text": "Keep the index?", "kind": "ask", "cases": [],
           "asked_at": "2026-04-19T10:00:00Z"}
    monkeypatch.setattr(conversation, "_load_questions", lambda h: [row])
    write_rows(tmp_path / "user-statements.jsonl", [statement(1, "Keep it.", 1)])
    item = {"id": attention.item_id("decided.ask-default", "q-index"), "subject": "q-index"}
    questions = [{"subject_id": "q-index", "prompt": row["text"]}]
    current = report_answers.project_questions(tmp_path, "2026-04-19", questions, items=[item])[0]
    assert current["state"] == "open" and current["item_id"] == item["id"]
    old = report_answers.project_questions(tmp_path, "2026-04-05", questions, items=[item])[0]
    assert old["state"] == "answered" and old["receipt"]["answer_ref"] == "stmt-00000001"
    assert old["item_id"] is None and old["unavailable_reason"]


@pytest.mark.parametrize(("zone", "started", "published"), [
    ("Asia/Kolkata", "2026-11-28T22:45:00Z", "2026-11-28T22:47:00Z"),
    ("America/Los_Angeles", "2026-11-29T23:59:00Z", "2026-11-30T07:00:00Z"),
    ("America/Los_Angeles", "2026-11-01T08:59:00Z", "2026-11-01T09:01:00Z"),
])
@pytest.mark.parametrize("after", [False, True])
def test_publication_compares_instants(zone, started, published, after, tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    stamp = (datetime.fromisoformat(published) + timedelta(seconds=1 if after else -1)).isoformat()
    state = "closed" if after else "open"
    import time
    from self_learn.overseer import conversation

    if not hasattr(time, "tzset"):
        pytest.skip("requires a selectable process timezone")
    row = {"id": "q-index", "text": "Keep the index?", "kind": "ask", "cases": [], "asked_at": stamp}
    item = {"id": attention.item_id("decided.ask-default", "q-index"), "subject": "q-index"}
    monkeypatch.setattr(conversation, "_load_questions", lambda home: [row])
    try:
        with monkeypatch.context() as local:
            local.setenv("TZ", zone)
            time.tzset()
            question, = report_answers.project_questions(
                tmp_path, started[:10], [{"subject_id": "q-index", "prompt": row["text"]}],
                items=[item], published_at=published)
            assert question["state"] == state
            assert question["item_id"] == (item["id"] if state == "open" else None)
    finally:
        time.tzset()
