"""A report page when the answer-use history cannot be read (review B m2,
2026-12-04).

`report_impacts.history` raises when the committed index cannot be read.
The dated report page and the answered-question view used to fail with it;
now only the answer links are missing, with a plain note saying so.
"""
import pytest

from self_learn import inbox_page, report_impacts
from support import commit_all, make_home

DAY = "2026-04-05"
TEXT = f"# Overseer report — {DAY}\n\n## Questions for you\n- q-index: Keep the index?\n"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    h = make_home(tmp_path)
    (h / "overseer").mkdir(exist_ok=True)
    (h / "overseer" / f"{DAY}-report.md").write_text(TEXT, encoding="utf-8", newline="\n")
    commit_all(h, "a report")
    return h


def _broken(monkeypatch):
    def history(home):
        raise ValueError("The committed answer-use history could not be read.")

    monkeypatch.setattr(report_impacts, "history", history)


def test_the_report_page_keeps_its_questions_without_the_answer_links(home, monkeypatch):
    detail = inbox_page.weekly_detail(home, DAY, {"text": TEXT})
    assert [q["subject_id"] for q in detail["questions"]] == ["q-index"]  # control
    assert "answer_links_error" not in detail
    _broken(monkeypatch)
    detail = inbox_page.weekly_detail(home, DAY, {"text": TEXT})
    assert [q["subject_id"] for q in detail["questions"]] == ["q-index"]
    assert detail["questions"][0]["later_uses"] == [] and detail["impacts"] == []
    assert "unavailable" in detail["answer_links_error"]
    assert detail["questions"][0]["later_uses_error"] == detail["answer_links_error"]


def test_the_answered_question_view_survives_it(home, monkeypatch):
    item = {"subject": "q-index"}
    assert inbox_page.item_report_question(home, item, DAY)["subject_id"] == "q-index"  # control
    _broken(monkeypatch)
    question = inbox_page.item_report_question(home, item, DAY)
    assert question["subject_id"] == "q-index" and question["later_uses"] == []
    assert "unavailable" in question["later_uses_error"]
