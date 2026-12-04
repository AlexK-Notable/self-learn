"""A report page whose answer links could not be read (review B m2,
2026-12-04): the host's projection carries a plain note instead of failing,
and the page shows it once, above the questions, and renders the rest."""

from __future__ import annotations

from self_learn_ui import ledger
from test_shared_question_form import question
from test_weekly_reader import client_for

NOTE = "Links between your answers and later reports are unavailable right now: their history could not be read."
TEXT = "## Examined\n- A signed sample.\n## Questions for you\n- q-proof: Keep it?"


def _page(tmp_path, monkeypatch, projection):
    client = client_for(tmp_path, monkeypatch)
    monkeypatch.setattr(ledger, "weekly_report", lambda home, date, *, detail=True:
                        ledger.WeeklyReport(TEXT, None, detail=projection))
    return client.get("/overseer-report/2026-11-29")


def test_the_note_shows_once_and_the_questions_still_render(tmp_path, monkeypatch):
    q = dict(question(), subject_id="q-proof", later_uses=[], later_uses_error=NOTE)
    page = _page(tmp_path, monkeypatch, {"date": "2026-11-29", "questions": [q], "answer_links_error": NOTE})
    assert page.status_code == 200
    assert 'id="question-q-proof"' in page.text and "A signed sample." in page.text
    assert page.text.count("data-answer-links-unavailable") == 1 and NOTE in page.text


def test_no_note_when_the_links_were_read(tmp_path, monkeypatch):
    q = dict(question(), subject_id="q-proof", later_uses=[])
    page = _page(tmp_path, monkeypatch, {"date": "2026-11-29", "questions": [q]})
    assert 'id="question-q-proof"' in page.text  # control: the section rendered
    assert "data-answer-links-unavailable" not in page.text
