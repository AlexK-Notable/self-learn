"""Health across the old and additive host reads."""

from datetime import date, timedelta
from html import escape
import re

import pytest

from self_learn_ui import charts, ledger
from self_learn_ui.models import CliRead
from support import make_env
from test_routes import make_client
from test_charts import FIXTURE_YEAR, REPORT, STATUS

LAST = date(2026, 11, 28)
SERIES = {"days": 28, "tz": "-08:00", "rows": [
    {
        "date": str(LAST - timedelta(days=offset)),
        "captured": 0,
        "pending": 2,
        "deferred": 1,
        "decided": {"use": 60, "no": 4, "later": 2, "kept": 7} if offset == 2 else {"use": 1},
    }
    for offset in reversed(range(28))
]}
DETAIL = {
    "as_of": "2026-11-29T08:00:00Z",
    "budgets": [{"label": "Field notes", "used": 90, "limit": 80, "unit": "words", "state": "over"}],
    "jobs": [{"job": "Review placements", "finished_at": "2026-11-29T07:11:00Z",
              "state": "failed", "result": "Register unavailable"}],
    "checks": {"as_of": "2026-11-29", "state": "unavailable", "unavailable": 2},
    "warnings": [{"kind": "budget", "count": 1, "target": "#word-limits"},
                 {"kind": "jobs", "count": 1, "target": "jobs"}],

}


def nightly(home, *, end):
    if end != "2026-11-21":
        return {"rows": []}
    return {"rows": [{"date": row["date"], "state": "recorded", "total": 5,
                      "outcomes": {"use": 3, "refused": 1, "unknown": 1}}
                     for row in SERIES["rows"][-14:-7]]}


@pytest.fixture
def page_client(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "health_detail", lambda home: {})
    monkeypatch.setattr(ledger, "nightly_week", lambda home, **kw: {"rows": []})

    def deny_write(*args, **kwargs):
        pytest.fail("GET attempted to run a verb")

    def read_report(home):
        return CliRead(data={**REPORT, "generated": "2026-11-28", "series": SERIES})

    monkeypatch.setattr(ledger, "report", read_report)
    monkeypatch.setattr(ledger, "status", lambda home: CliRead(data=STATUS))
    client, runner = make_client(make_env(tmp_path))
    monkeypatch.setattr(runner, "run", deny_write)
    return client


def _section(html, ident):
    return html.split(f'<section id="{ident}"', 1)[1].split("</section>", 1)[0]


def test_latest_week_clips_the_glyph_but_keeps_exact_table(page_client):
    text = _section(page_client.get("/report/body").text, "nights")
    assert "Decision cases by local opening date" in text
    assert f"Sun 22 Nov{FIXTURE_YEAR} – Sat 28 Nov{FIXTURE_YEAR}" in text
    assert re.search(r'<rect class="cv-clipped"[^>]+height="112"', text)
    assert text.count(">73</text>") == 3  # one label in each responsive drawing
    assert text.count('scope="row"') == 7
    assert re.search(rf'scope="row">Thu 26 Nov{FIXTURE_YEAR}</th><td class="num">73</td>'
                     r'<td class="num">60</td><td class="num">4</td>'
                     r'<td class="num">2</td><td class="num">7</td>', text)
    assert "Looked at, kept as is" in text
    assert "Recorded check results are unavailable." in page_client.get("/report/body").text


def test_all_four_weeks_are_distinct_and_the_limit_does_not_repeat(page_client):
    for week, span in enumerate(["Sun 22 Nov", "Sun 15 Nov", "Sun 8 Nov", "Sun 1 Nov"]):
        text = _section(page_client.get(f"/report/body?week={week}").text, "nights")
        assert span in text
        assert text.count('scope="row"') == 7
        assert ("Previous week" in text) == (week < 3)
    missing = _section(page_client.get("/report/body?week=4").text, "nights")
    assert "There are no recorded dates for this week." in missing
    assert "Latest week" in missing


def test_body_uses_optional_snapshot_and_week_fragment_does_not_include_it(page_client, monkeypatch):
    monkeypatch.setattr(ledger, "health_detail", lambda home: DETAIL, raising=False)
    monkeypatch.setattr(ledger, "nightly_week", nightly)
    latest = page_client.get("/report/body").text
    earlier = page_client.get("/report/body?week=1").text
    assert _section(latest, "health-snapshot") == _section(earlier, "health-snapshot")
    for fragment in ("2026-11-29T08:00:00Z", 'href="#word-limits"', 'href="#jobs"',
                     "Field notes", "90 / 80 words", "Register unavailable", "<dd>2</dd>"):
        assert fragment in latest and fragment in earlier
    assert "Recorded by run date." in earlier
    result = page_client.get("/report?week=1&all=1&q=rule",
                             headers={"HX-Request": "true", "HX-Target": "nights"})
    assert result.headers["HX-Push-Url"] == "/report?week=1&all=1&q=rule#nights"
    assert 'data-week="1"' in result.text and "Nightly review outcomes by run date" in result.text
    assert "Refused" in result.text and "Unknown" in result.text
    assert '<td class="num">5</td><td class="num">3</td>' in result.text
    assert 'id="health-snapshot"' not in result.text and "Register unavailable" not in result.text


def test_failed_detail_keeps_legacy_snapshot_and_history(page_client, monkeypatch):
    def refused(home):
        raise ledger.ReadFailed("Read refused")

    monkeypatch.setattr(ledger, "health_detail", refused)
    text = page_client.get("/report/body?week=1").text
    assert "Read refused" in text
    assert '<time datetime="2026-11-28">' in text
    assert "Sun 15 Nov" in text and "Decision cases by local opening date" in text


def test_failed_week_read_has_its_own_retry(page_client, monkeypatch):
    monkeypatch.setattr(ledger, "report", lambda home: CliRead(data=None, error="Read refused"))
    result = page_client.get("/report?week=2&q=note", headers={"HX-Request": "true", "HX-Target": "nights"})
    assert 'data-week="2"' in result.text
    assert "Decision history could not be read. Read refused" in result.text
    assert 'href="/report?week=2&amp;q=note#nights"' in result.text
    assert "Try again" in result.text


def test_zero_missing_and_unclassified_outcomes_are_distinct():
    rows = [
        {"date": "2026-11-20", "decided": {}},
        {"date": "2026-11-21"},
        {"date": "2026-11-22", "decided": {"later": 1}, "verbs": {"future-action": 2, "defer": 1}},
    ]
    html = str(charts.health_week_chart(rows, nightly=False))
    assert f'>Fri 20 Nov{FIXTURE_YEAR}</th><td class="num">0</td>' in html
    assert f'>Sat 21 Nov{FIXTURE_YEAR}</th><td class="num">Unknown</td>' in html
    assert f'>Sun 22 Nov{FIXTURE_YEAR}</th><td class="num">3</td>' in html
    assert 'class="cv-other"' in html and "Other recorded outcomes" in html


def test_short_title_preserves_wording_search_and_older_rows(page_client, monkeypatch):
    report = {**REPORT, "routed_live": [
        {**REPORT["routed_live"][0], "display_title": "Read the exit status",
         "scope": "project", "bucket_label": "/example/case-files/winter"},
        {**REPORT["routed_live"][1], "display_title": None},
    ]}
    monkeypatch.setattr(ledger, "report", lambda home: CliRead(data=report))
    text = page_client.get("/report/body").text.split('id="health-rules-list"', 1)[1].split("</table>", 1)[0]
    assert "Read the exit status" in text
    assert "winter" in text and "/example/case-files/winter" not in text
    assert escape(report["routed_live"][1]["title"]) in text
    assert report["routed_live"][0]["title"] not in text
    filtered = page_client.get("/report/body", params={"q": report["routed_live"][0]["title"]})
    assert "Read the exit status" in filtered.text and "1 of 2 rules match" in filtered.text


def test_an_incomplete_run_window_falls_back_to_seven_opening_dates(page_client, monkeypatch):
    def incomplete(home, *, end):
        return {"rows": nightly(home, end=end)["rows"][1:]}

    monkeypatch.setattr(ledger, "nightly_week", incomplete)
    text = _section(page_client.get("/report/body?week=1").text, "nights")
    assert "Decision cases by local opening date" in text
    assert text.count('scope="row"') == 7
    assert "Nightly review outcomes" not in text


def test_captures_remain_readable_when_queue_history_fails():
    series = {"rows": [{"date": "2026-11-22", "pending": None, "deferred": None, "captured": 12}],
              "error": "No git history"}
    html = str(charts.waiting_chart(series, captures=True))
    assert "Waiting lessons and captures by date" in html and ">Captured</th>" in html
    assert f'>Sun 22 Nov{FIXTURE_YEAR}</th><td class="num">not known</td><td class="num">not known</td><td class="num">12</td>' in html
    assert "<svg" not in html


def test_missing_legacy_series_and_rules_have_their_own_availability(page_client, monkeypatch):
    monkeypatch.setattr(ledger, "report", lambda home: CliRead(data={"generated": "2026-11-28"}))
    text = page_client.get("/report/body").text
    assert '<time datetime="2026-11-28">' in text
    assert "The list of rules in use is unavailable." in text
    assert "Decision history is unavailable." in _section(text, "nights")
    assert "No rule is in use yet." not in text


def test_dated_read_reaches_the_first_recorded_week_and_prints_coverage(page_client, monkeypatch):
    from datetime import date, timedelta
    def dated(home, *, end):
        last = date.fromisoformat(end)
        days = [str(last - timedelta(days=n)) for n in reversed(range(7))]
        return {"from": days[0], "to": end, "earliest": "2026-10-25",
                "case_days": [{"date": day, "decided": {"kept": 2}} for day in days],
                "rows": [], "metrics": {"triage": dict(start=days[0], end=end, hours=0, pairs=2),
                    "replacement": dict(start="2026-08-03", end=end, percent=None, known=1,
                                        eligible=2, reason="A retirement has no date.")}}
    monkeypatch.setattr(ledger, "nightly_week", dated)
    assert "Previous week" in _section(page_client.get("/report/body?week=3").text, "nights")
    oldest = _section(page_client.get("/report/body?week=4").text, "nights")
    assert "Sun 25 Oct" in oldest and oldest.count('scope="row"') == 7
    assert "0 hours" in oldest and "2 dated pairs" in oldest and "A retirement has no date." in oldest
    assert "Median time from capture to first decision" in oldest
    assert "Previous week" not in oldest and "Latest week" in oldest
