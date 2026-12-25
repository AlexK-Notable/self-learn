"""Weekly page reads are host projections. All answer and Ask verbs stay explicit."""

from __future__ import annotations

import pytest

from self_learn_ui import ledger
from test_inbox import Reads, _doc, make_client
from test_shared_question_form import RECEIPT, question
from test_js_inbox import browser, page, server  # noqa: F401 -- Playwright fixtures


def client_for(tmp_path, monkeypatch):
    client, runner, ask, _hub = make_client(tmp_path, monkeypatch, Reads(_doc()))

    async def forbidden(*args, **kwargs):
        pytest.fail("A page read tried to write")

    monkeypatch.setattr(runner, "run", forbidden)
    monkeypatch.setattr(ask, "start_summary", forbidden)
    monkeypatch.setattr(ask, "start", forbidden)
    return client


def test_archive_spends_one_bounded_read_and_expands_one_dated_receipt(tmp_path, monkeypatch):
    client = client_for(tmp_path, monkeypatch)
    calls = []
    days = ["2026-11-29", "2026-11-22"]

    def archive(home, before, limit):
        calls.append((before, limit))
        return {"rows": [{"date": day, "open": 1, "answered": 0, "closed": 0, "unknown": 0,
                          **({"headline": "Review the signed sample", "gist": "The sample held."}
                             if day == days[0] else {"excerpt": "The older sample."})}
                         for day in days if not before] or [{"date": "2026-11-15"}],
                "next": None if before else days[-1]}

    q = dict(question(), subject_id="q-proof", state="answered", receipt=RECEIPT)

    def report(home, date, *, detail):
        calls.append((date, detail))
        return ledger.WeeklyReport("## Examined\n- A signed sample.\n## Questions for you\n- q-proof: Keep it?",
                                   None, detail={"questions": [q]})

    monkeypatch.setattr(ledger, "weekly_archive", archive)
    monkeypatch.setattr(ledger, "weekly_report", report)
    page = client.get("/weekly-reports").text
    assert calls == [(None, 12)]
    assert "Review the signed sample" in page and "The sample held." in page
    assert "Report excerpt" in page and "The older sample." in page
    assert 'href="/overseer-report/2026-11-29"' in page and "1 open" in page
    assert 'data-week-load="/weekly-reports/2026-11-22/preview"' in page
    assert "A signed sample." not in page and RECEIPT["exact_text"] not in page
    assert 'href="/weekly-reports?before=2026-11-22"' in page
    preview = client.get("/weekly-reports/2026-11-22/preview").text
    assert "A signed sample." in preview and RECEIPT["exact_text"] in preview
    assert "Revision 1" in preview and 'href="/overseer-report/2026-11-22"' in preview
    assert "Question counts unavailable" in client.get("/weekly-reports?before=2026-11-22").text
    assert calls == [(None, 12), (days[1], True), (days[1], 12)]


def test_two_publications_on_one_sunday_have_distinct_readers(tmp_path, monkeypatch):
    client = client_for(tmp_path, monkeypatch)
    day = "2026-11-29"
    rows = [{"date": day, "edition": 2, "headline": "Review the second sample", "gist": "The second sample held."},
            {"date": day, "headline": "Review the first sample", "gist": "The first sample held."}]
    monkeypatch.setattr(ledger, "weekly_archive", lambda *args, **kwargs: {"rows": rows})
    archive = client.get("/weekly-reports").text
    address = f"/overseer-report/{day}/2"
    assert f'href="{address}">Review the second sample' in archive
    assert f'href="/overseer-report/{day}">Review the first sample' in archive

    def numbered(home, date, *, detail, edition):
        assert (date, detail, edition) == (day, True, 2)
        return ledger.WeeklyReport("## Examined\nSecond sample.", None, detail={**rows[0], "questions": []})

    monkeypatch.setattr(ledger, "weekly_report", numbered)
    page = client.get(address)
    assert page.status_code == 200 and "<h1>Review the second sample</h1>" in page.text
    assert "The second sample held." in page.text and 'href="#in-short-box"' not in page.text
    assert "Sunday 29 November 2026" in page.text


def test_full_reader_uses_published_and_current_facts_and_exact_subjects(tmp_path, monkeypatch):
    client = client_for(tmp_path, monkeypatch)
    q = dict(question(), subject_id="q-proof")
    other = dict(q, subject_id="um-proof@r1", state="answered", receipt=RECEIPT, can_change=True)
    text = ("## Examined\n- Sample <script>test</script>\n## Examined\n- Another sample\n"
            "## Questions for you\n- q-proof: Choice?\n- um-proof@r1: Words?\n- A historical question.\n## A new section\n- A final observation.")
    projection = {"date": "2026-11-29", "headline": "The signed sample", "gist": "The sample passed review.", "published_facts": {"questions": 6},
              "questions": [q, other], "summary": {"ref": "2026-11-29", "availability": "available"},
              "sections": [{"key": "examined", "title": "Examined", "refs": [
                  {"available": True, "id": "lrn-12345678", "display_title": "Check `sample`", "title_origin": "fallback"}]}],
              "ask_item_id": "att-000000000123"}
    monkeypatch.setattr(ledger, "weekly_report", lambda home, date, *, detail=True:
                        ledger.WeeklyReport(text, None, detail=projection))
    page = client.get("/overseer-report/2026-11-29").text
    assert "<h1>The signed sample</h1>" in page and "Questions · 1 open" in page
    assert page.index("<h1>The signed sample</h1>") < page.index("Sunday 29 November 2026") < page.index("The sample passed review.")
    assert 'class="rv-tile-value">6</span>' in page and 'href="#examined-2"' in page
    assert 'id="question-um-proof@r1"' in page and 'id="question-q-proof"' in page
    assert 'id="qa-1"' in page and 'id="qa-2"' in page and "Change my answer" in page
    assert 'href="/record/lrn-12345678">Check <code>sample</code>' in page and "Original wording" in page
    assert RECEIPT["exact_text"] in page and "A historical question." in page
    assert page.index("data-report-questions") < page.index("<h2>A new section</h2>")
    assert 'data-week-load="/weekly-reports/conversation/att-000000000123"' in page
    assert 'id="original-report"' in page and '<script>test</script>' not in page


def test_legacy_text_without_bindings_stays_readable(tmp_path, monkeypatch):
    client = client_for(tmp_path, monkeypatch)
    calls = []

    def read(home, date=None, *, detail=False):
        calls.append(detail)
        return ledger.WeeklyReport("## Questions for you\n- q-proof: Original prompt", None)

    monkeypatch.setattr(ledger, "weekly_report", read)
    page = client.get("/overseer-report/2026-11-29").text
    assert calls == [True]
    assert "Original prompt" in page and "Status unavailable" in page and "Check in Inbox" in page
    assert "This publication has no linked run workspace." in page
    assert 'name="expected_revision"' not in page


def test_weekly_reader_shows_current_coverage_outside_the_publication(tmp_path, monkeypatch):
    client = client_for(tmp_path, monkeypatch)
    data = {"text": "## Examined\nA signed sample.", "questions": []}
    sentence = "Current reader coverage. Read 80 of 100 pieces."

    def read(home, name, args):
        assert name == "weekly-report" and args == {"date": "2026-11-29", "detail": True}
        return ledger.CliRead(data=data)

    monkeypatch.setattr(ledger, "_read", read)
    data["occasion_coverage"] = {"sentence": sentence}
    url = "/overseer-report/2026-11-29"
    page = client.get(url)
    assert page.status_code == 200 and "A signed sample." in page.text
    publication_end = page.text.index("</section>", page.text.index('id="publication"'))
    assert page.text.index(sentence) > publication_end
    del data["occasion_coverage"]
    page = client.get(url)
    assert page.status_code == 200 and "A signed sample." in page.text
    assert sentence not in page.text


def test_empty_missing_and_unreadable_are_distinct(tmp_path, monkeypatch):
    client = client_for(tmp_path, monkeypatch)
    monkeypatch.setattr(ledger, "weekly_archive", lambda *a, **kw: {"rows": []})
    assert "No dated reports have been published." in client.get("/weekly-reports").text
    assert client.get("/weekly-reports?before=not-a-day").status_code == 404

    def failed(*args, **kwargs):
        raise ledger.ReadFailed("archive offline")

    monkeypatch.setattr(ledger, "weekly_archive", failed)
    error = client.get("/weekly-reports")
    assert error.status_code == 503 and "archive offline" in error.text and "Try again" in error.text
    assert "No dated reports" not in error.text
    assert client.get("/overseer-report/2026-02-31").status_code == 404
    monkeypatch.setattr(ledger, "weekly_report", lambda *a, **kw: ledger.WeeklyReport(None, "file damaged"))
    error = client.get("/overseer-report/2026-11-29")
    assert error.status_code == 503 and "file damaged" in error.text and "Try again" in error.text
    monkeypatch.setattr(ledger, "weekly_report", lambda *a, **kw: ledger.WeeklyReport(None, "no weekly report has been written yet"))
    assert client.get("/overseer-report").status_code == 200


def test_run_panel_preserves_attribution_and_login_gate(tmp_path, monkeypatch):
    item = {"id": "att-000000000123", "kind": "decided.overseer-run"}
    client = client_for(tmp_path, monkeypatch)
    packet = {"item": item, "conversation": {"agent_unavailable": "login"}}
    rows = ({"role": "agent", "kind": "draft", "text": "A proposed revision."},)
    monkeypatch.setattr(ledger, "inbox_item", lambda *a, **kw: ledger.InboxItem(
        list=None, rows=rows, packet=ledger.PacketRead(data=packet)))
    url = "/weekly-reports/conversation/" + item["id"]
    page = client.get(url).text
    assert 'data-ask-off="login"' in page and "Agent draft" in page and "A proposed revision." in page
    assert 'name="message"' in page and "data-ask-send disabled" in page
    assert '/answer"' not in page
    item["kind"] = "hold.credentials"
    assert client.get(url).status_code == 503


def test_old_archive_listener_keeps_dated_links(tmp_path, monkeypatch):
    client = client_for(tmp_path, monkeypatch)
    def legacy(*args, **kwargs):
        raise ledger.ReadFailed("no read named weekly-archive")
    monkeypatch.setattr(ledger, "weekly_archive", legacy)
    monkeypatch.setattr(ledger, "weekly_report", lambda home: ledger.WeeklyReport(
        "# Notebook", None, dates=("2026-11-29", "2026-11-22")))
    page = client.get("/weekly-reports").text
    assert "Weekly reports" in page and 'href="/overseer-report/2026-11-22"' in page
    assert "Question counts unavailable" in page


@pytest.mark.js
def test_browser_publishes_receipt_count_and_preserves_other_draft(page, server, monkeypatch):
    import json
    from playwright.sync_api import expect
    from self_learn_ui.runner import RunResult
    from test_js_inbox import OO7, HOST, _doc as listing

    first = {**OO7, "subject": "q-sample-choice"}
    second = {**HOST, "subject": "q-sample-words", "options": []}
    a, b = question(first), question(second)
    server.state.doc = listing({**first, "report_question": a}, {**second, "report_question": b})
    text = ("## Examined\n- Checked both sources.\n## Questions for you\n"
            "- q-sample-choice: Which proof?\n- q-sample-words: Where does it go?")

    def report(home, date, *, detail):
        return ledger.WeeklyReport(text, None, detail={"date": a["report_id"], "questions": [a, b],
            "summary": {"availability": "available"}, "published_facts": {"questions": 2}})

    current = ledger.inbox_item
    def item_read(home, item_id, **parts):
        if any(call[:2] == ["attention", "answer"] for call in server.runner.calls):
            a.update(state="answered", receipt=RECEIPT, revision=1, can_change=True)
        return current(home, item_id, **parts)

    monkeypatch.setattr(ledger, "weekly_report", report)
    monkeypatch.setattr(ledger, "inbox_item", item_read)
    page.goto(server.base_url + "/overseer-report/2026-10-25#question-q-sample-choice")
    expect(page.locator("[data-week-count]")).to_contain_text("2 open")
    page.locator("#qa-2 textarea").fill("Unsent sample note")
    page.locator('#qa-1 input[value="opt-no"]').check()
    assert not server.runner.calls
    server.runner.queue_result(RunResult(0, stdout=json.dumps({"state": "answered", "receipt": RECEIPT})))
    page.locator("#qa-1 [data-confirm-choice]").click()
    expect(page.locator("#qa-1 [data-recorded]").first).to_contain_text(RECEIPT["exact_text"])
    expect(page.locator("[data-week-count]")).to_contain_text("1 open")
    expect(page.locator("#qa-2 textarea")).to_have_value("Unsent sample note")
    expect(page.locator("[data-report-tiles]")).to_contain_text("2")
    assert len([call for call in server.runner.calls if call[:2] == ["attention", "answer"]]) == 1

    # A long contents list scrolls with the page. A fitting one stays beside it.
    page.set_viewport_size({"width": 1024, "height": 768})
    expect(page.locator(".week-rail")).to_have_attribute("data-fits", "")
    page.set_viewport_size({"width": 1024, "height": 160})
    expect(page.locator(".week-rail")).not_to_have_attribute("data-fits", "")
    page.set_viewport_size({"width": 390, "height": 800})
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")


def test_preview_prefers_saved_summary_and_keeps_a_stale_one_out(tmp_path, monkeypatch):
    client = client_for(tmp_path, monkeypatch)
    state = {"saved": {"text": "Reviewed the signed sheet."}, "availability": "available"}
    projection = {"date": "2026-11-22", "summary": state}
    monkeypatch.setattr(ledger, "weekly_report", lambda home, date, **kw: ledger.WeeklyReport(
        "## Examined\nThe literal source line.", None, detail=projection))
    url = "/weekly-reports/2026-11-22/preview"
    saved = client.get(url).text
    assert "Saved summary" in saved and "Reviewed the signed sheet." in saved
    assert "Report excerpt" not in saved
    state["stale"] = state.pop("saved")
    excerpt = client.get(url).text
    assert "Report excerpt" in excerpt and "The literal source line." in excerpt
    assert "Reviewed the signed sheet." not in excerpt


def test_latest_only_publication_refreshes_its_existing_url(tmp_path, monkeypatch):
    client = client_for(tmp_path, monkeypatch)
    dates = []
    def weekly(home, date, *, detail):
        return ledger.WeeklyReport("## Examined\nOne sample.", None, tuple(dates),
                                   detail={"date": "2026-11-29"})
    monkeypatch.setattr(ledger, "weekly_report", weekly)
    latest = client.get("/overseer-report").text
    assert 'data-week-reader="/overseer-report"' in latest and "One sample." in latest
    assert "Dated permalink" not in latest
    monkeypatch.setattr(ledger, "weekly_archive", lambda home, **kw: {"rows": [
        {"date": "2026-11-29", "latest_only": True, "headline": "Review the sample register",
         "gist": "The signed pages matched."},
    ]})
    archive = client.get("/weekly-reports").text
    assert 'href="/overseer-report">Review the sample register</a>' in archive
    assert 'href="/overseer-report/2026-11-29"' not in archive
    assert 'href="/overseer-report"' in client.get("/home/weekly").text  # credential-scan: allow (a route, not a home path)
    dates.append("2026-11-29")
    dated = client.get("/overseer-report").text
    assert 'data-week-reader="/overseer-report/2026-11-29"' in dated and "Dated permalink" in dated
