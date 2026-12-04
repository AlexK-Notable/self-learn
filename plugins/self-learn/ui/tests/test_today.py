"""Today uses the same real read boundaries in both releases."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import pytest

from self_learn_ui import ledger
from self_learn_ui.models import CliRead

from conftest import _browser_or_sentinel
from support import make_env
from test_humane_home import _client, _holding_report


def request_today(tmp_path, monkeypatch):
    sb = make_env(tmp_path)
    client = _client(sb)

    async def refuse_write(argv):
        raise AssertionError(f"GET invoked a verb: {argv}")

    monkeypatch.setattr(client.app.state.runner, "run", refuse_write)
    monkeypatch.setattr(ledger, "status", lambda home: CliRead(data={
        "buckets": [
            {"scope": "project", "bucket": "sample", "label": "Sample project", "pending": 0, "unanalyzed": 0},
            {"scope": "skill", "bucket": "sample", "label": "Sample skill", "pending": 0, "unanalyzed": 0},
            {"scope": "user", "bucket": "user", "label": "Your instructions", "pending": 0, "unanalyzed": 0},
        ],
    }))
    monkeypatch.setattr(ledger, "list_items", lambda home, **kw: CliRead(data=[
        {"id": "lrn-12345678", "title": "When writing catalog labels", "scope": "user",
         "bucket": "user", "display_title": "Preserve `site_id`"},
        {"id": "lrn-00000003", "title": "When indexing recordings", "scope": "user", "bucket": "user"},
    ]))
    report = _holding_report()
    report["recurrence_suspects"][0]["display_title"] = "Match the whole process name"
    report["open_followups"] = [
        {"id": "lrn-00000002", "bucket": "user", "action": "Check the signed paper proof",
         "unblocks_on": "Printer signs off", "note": "Check the stamp on the signed sheet."},
    ]
    report["buckets"] = [
        {"scope": "project", "bucket": "sample", "counts": {"routed": 5}},
        {"scope": "skill", "bucket": "sample", "counts": {"routed": 3}},
        {"scope": "user", "bucket": "user", "counts": {"routed": 8}},
    ]
    monkeypatch.setattr(ledger, "report", lambda home: CliRead(data=report))
    monkeypatch.setattr(ledger, "mine_status", lambda home: CliRead(data={
        "last_run": "2026-11-28T04:00:00Z", "stale": False, "runs": [],
    }))
    monkeypatch.setattr(ledger, "host_state", lambda home: ledger.HostState(
        ok=True, next_job="Next overnight read at 04:00",
    ))
    for name in ("library", "decisions", "weekly_archive", "health_detail"):
        monkeypatch.setattr(ledger, name, lambda home, **kwargs: None)
    return client


def test_clear_inbox_and_other_work_are_independent(tmp_path, monkeypatch):
    client = request_today(tmp_path, monkeypatch)
    calls = []

    def attention(home):
        calls.append(home)
        return CliRead(data={"counts": {"needs_you": 0, "new": 5, "approved": 1}, "items": []})

    monkeypatch.setattr(ledger, "attention", attention)
    page = client.get("/")
    assert page.status_code == 200
    assert 'href="#followups"' in page.text and "Check the signed paper proof" in page.text
    assert 'data-key-action="followup_done"' in page.text
    assert "Rules seen again (1)" in page.text and "Match the whole process name" in page.text
    assert "Lessons to decide (2)" in page.text and "Preserve <code>site_id</code>" in page.text
    assert "When indexing recordings" in page.text
    assert "Next overnight read at 04:00" in page.text
    assert 'id="today-inbox"' in page.text and 'aria-current="page">Today' in page.text
    assert len(calls) == 0
    clear = client.get("/home/needs-you").text
    assert len(calls) == 1
    assert "Your inbox is clear." in clear and "Inbox (0)" in clear
    assert 'href="#ready"' in clear and "1 approved item in progress." in clear

    def broken(home):
        return CliRead(data={"counts": {"needs_you": 0}, "state": "broken", "error": "cannot read"})

    monkeypatch.setattr(ledger, "attention", broken)
    failed = client.get("/home/needs-you").text
    assert "Your inbox could not be read." in failed and "Inbox (?)" in failed
    assert "Your inbox is clear." not in failed
    assert "Check the signed paper proof" in client.get("/").text


def test_four_place_preview_uses_scoped_keys_totals_and_health_detail(tmp_path, monkeypatch):
    client = request_today(tmp_path, monkeypatch)
    old = client.get("/").text.split('id="places"', 1)[1].split("</section>", 1)[0]
    assert "16 active · 3 places" in old
    assert "/bucket/project/sample" in old and "/bucket/skill/sample" in old

    def library(home, *, view, limit, overview):
        assert view == "active" and limit == 1 and overview is True
        return {"place_count": 45, "totals": {"active": 230}, "places": [
            {"scope": scope, "name": name, "label": label, "counts": {"active": n},
             "full_path": label if scope == "project" else None}
            for scope, name, label, n in [
                ("project", "quiet", "Quiet project", 1), ("skill", "sample", "Sample skill", 21),
                ("project", "sample", "C:\\sample\\second\\reviews\\app", 24), ("user", "user", "Your instructions", 81),
                ("project", "next", "/sample/first/reviews/app", 31),
            ]
        ]}

    monkeypatch.setattr(ledger, "library", library, raising=False)
    monkeypatch.setattr(ledger, "health_detail", lambda home: {
        "as_of": "2026-11-29T08:00:00Z",
        "jobs": [{"job": "Premise checks", "state": "failed", "finished_at": "2026-11-29T07:30:00Z"}],
    }, raising=False)
    html = client.get("/").text
    rail = html.split('id="places"', 1)[1].split("</section>", 1)[0]
    assert "230 active · 45 places" in rail
    assert re.findall(r'href="(/bucket/[^"]+)', rail) == [
        "/bucket/user/user", "/bucket/project/next", "/bucket/project/sample", "/bucket/skill/sample",
    ]
    assert 'href="/lessons">Browse all places' in rail
    assert rail.count("<span>app</span>") == 2
    assert ">first/reviews</small>" in rail and ">second/reviews</small>" in rail
    visible = re.sub(r"<[^>]+>", "", rail)
    assert "/sample/first/reviews/app" not in visible and "C:\\sample" not in visible
    assert "Quiet project" not in rail
    assert "Premise checks · failed" in html and "2026-11-29T07:30:00Z" in html


def test_legacy_and_compact_weekly_paths(tmp_path, monkeypatch):
    client = request_today(tmp_path, monkeypatch)
    monkeypatch.setattr(ledger, "weekly_report", lambda home: ledger.WeeklyReport(
        "# Overseer report — 2026-11-29   run deadbeef", None, ("2026-11-29",),
    ))
    legacy = client.get("/home/weekly").text  # credential-scan: allow (a route, not a home path)
    assert 'href="/overseer-report/2026-11-29"' in legacy
    assert 'href="/weekly-reports"' in legacy

    def archive(home, *, limit):
        assert limit == 1
        return {"rows": [{"date": "2026-11-29", "headline": "Keep the leading zeros",
                          "gist": "A label on a paper form was restored.", "open": 1}]}

    def no_body(home):
        raise AssertionError("the archive head suffices")

    monkeypatch.setattr(ledger, "weekly_report", no_body)
    monkeypatch.setattr(ledger, "weekly_archive", archive, raising=False)
    compact = client.get("/home/weekly").text  # credential-scan: allow (a route, not a home path)
    assert "Keep the leading zeros" in compact and "A label on a paper form was restored." in compact
    assert 'href="/overseer-report/2026-11-29#questions">1 open question' in compact

    monkeypatch.setattr(ledger, "weekly_archive", lambda home, **kw: {"rows": [
        {"date": "2026-11-29", "open": 0, "answered": 2, "closed": 1},
    ]})
    answered = client.get("/home/weekly").text  # credential-scan: allow (a route, not a home path)
    assert 'href="/overseer-report/2026-11-29#questions">Read your answers' in answered

    monkeypatch.setattr(ledger, "weekly_archive", lambda home, **kw: {"error": "Archive unavailable"})
    failure = client.get("/home/weekly").text  # credential-scan: allow (a route, not a home path)
    assert "Archive unavailable" in failure and "Try again" in failure
    assert "No weekly report has been published yet" not in failure


def test_recent_overview_uses_three_dated_rows_and_old_full_item_link(tmp_path, monkeypatch):
    client = request_today(tmp_path, monkeypatch)
    monkeypatch.setattr(ledger, "attention", lambda home: CliRead(data={
        "counts": {"needs_you": 1}, "items": [
            {"id": "att-0123456789ab", "class": "decided", "kind": "decided.steward-run",
             "title": "Nightly review: 1 decision", "updated_at": "2026-11-29T08:00:00Z"},
        ],
    }))
    old = client.get("/home/needs-you").text
    assert "One item needs you." in old
    assert 'href="/inbox/att-0123456789ab"' in old and "Nightly review: 1 decision" in old

    def decisions(home, **args):
        assert args.keys() == {"limit", "from", "to", "day"} and args["day"] == "all"
        return {"rows": [
            {"item_id": f"att-{i:012x}", "actor": "steward", "at": f"2026-11-{day}T17:00:00Z",
             "run_id": f"run-{i}", "case_id": f"case-{i}", "title": f"Event {i}",
             "display_title": f"Label {i}" if i == 4 else None}
            for i, day in enumerate(range(24, 29))
        ]}

    monkeypatch.setattr(ledger, "decisions", decisions, raising=False)
    new = client.get("/home/needs-you").text
    assert "Label 4" in new and "Event 3" in new and "Event 2" in new
    assert "Event 1" not in new
    assert "/decisions?day=" in new and "run=run-4&amp;case=case-4#case-case-4" in new

    monkeypatch.setattr(ledger, "decisions", lambda home, **args: {"error": "failure"})
    client.app.state.refresh_hub.force_refresh("front")
    failure = client.get("/home/needs-you").text
    assert "One item needs you." in failure and "Recent decisions could not be read." in failure


@pytest.fixture
def today_browser(_browser_gate):
    yield from _browser_or_sentinel(_browser_gate)


@pytest.mark.js
def test_enter_activates_the_focused_followup_disclosure(tmp_path, monkeypatch, today_browser):
    client = request_today(tmp_path, monkeypatch)
    page = today_browser.new_page(viewport={"width": 390, "height": 844})

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/events":
            route.abort()
            return
        response = client.get(path)
        route.fulfill(
            status=response.status_code,
            content_type=response.headers.get("content-type", "text/plain"),
            body=response.content,
        )

    page.route("**/*", serve)
    monkeypatch.setattr(ledger, "attention", lambda home: CliRead(data={
        "items": [], "counts": {"needs_you": 0},
    }))
    monkeypatch.setattr(ledger, "weekly_report", lambda home: ledger.WeeklyReport(
        None, "no weekly report has been written yet",
    ))
    page.goto("http://today.test/")
    summary = page.locator("#ready summary")
    summary.focus()
    summary.press("Enter")
    page.locator("#ready").get_by_text("Check the stamp on the signed sheet.").wait_for()
    assert summary.evaluate("(node) => node.parentElement.open")
    assert page.url == "http://today.test/"
    page.locator("main").focus()
    page.keyboard.press("s")
    assert page.locator("[data-row].selected").count() == 1


@pytest.mark.js
def test_hidden_today_waits_to_claim_and_links_to_the_exact_finding(tmp_path, monkeypatch, today_browser):
    from playwright.sync_api import expect
    from self_learn_ui.runner import RunResult
    import json

    client = request_today(tmp_path, monkeypatch)
    key = "1" * 24
    monkeypatch.setattr(ledger, "weekly_archive", lambda *a, **kw: {
        "rows": [{"date": "2026-04-12", "open": 0, "answered": 1}], "pending_answer_uses": [] if any(c[2] == "ack" for c in calls) else [key]})
    calls = []
    async def verb(argv):
        assert argv[:2] == ["attention", "answer-notice"] and argv[3] == key
        calls.append(argv)
        data = ({"state": "claimed", "lease_seconds": 30, "notice": {"report_date": "2026-04-12",
                 "edition": 2, "finding_anchor": "obs-aabbccdd", "finding_text": "Keep the paper register."}}
                if argv[2] == "claim" else {"state": "seen"})
        return RunResult(exit_code=0, stdout=json.dumps(data))
    monkeypatch.setattr(client.app.state.runner, "run", verb)
    page = today_browser.new_page()
    page.add_init_script("""Object.defineProperty(document, 'hidden', {get: () => !window.showToday});
        window.EventSource = class { constructor() { window.source = this; } };
        document.addEventListener("self-learn:refresh", () => { window.receivedRefresh = true; });""")
    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/events":
            route.abort()
            return
        if route.request.method == "POST":
            response = client.post(path, content=route.request.post_data, headers={
                "HX-Request": "true", "Content-Type": "application/x-www-form-urlencoded"})
        else:
            response = client.get(path)
        route.fulfill(status=response.status_code, body=response.content,
                      content_type=response.headers.get("content-type", "text/plain"))
    try:
        page.route("**/*", serve)
        page.goto("http://127.0.0.1/")
        notice = page.locator("[data-answer-notice]")
        expect(notice).to_be_attached()
        expect(notice).to_be_hidden()
        assert not calls
        notice.locator("..").scroll_into_view_if_needed()
        page.evaluate("window.showToday = true; document.dispatchEvent(new Event('visibilitychange'))")
        link = page.get_by_role("link", name="Keep the paper register. →")
        expect(link).to_be_visible()
        expect(link).to_have_attribute("href", "/overseer-report/2026-04-12/2#obs-aabbccdd")
        expect(notice).to_have_count(0)
        assert [c[2] for c in calls] == ["claim", "ack"] and calls[0][-1] == calls[1][-1]
        page.evaluate("window.source.onmessage({data: JSON.stringify({type: 'refresh', scope: 'front'})})")
        page.wait_for_function("window.receivedRefresh === true")
        expect(link).to_be_visible()
        with page.expect_navigation(wait_until="domcontentloaded"):
            page.get_by_role("button", name="Dismiss", exact=True).click()
        expect(link).to_have_count(0)
        expect(page.locator("#today-weekly h3")).to_be_visible()
        assert len(calls) == 2
    finally:
        page.close()
