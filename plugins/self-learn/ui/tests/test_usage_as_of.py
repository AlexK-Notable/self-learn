"""How current the usage counts are (S-206).

The pages' `report` read is `report --json --no-flush`: it never files
waiting usage events, so a page view no longer commits to the ledger. Home
and Health say when usage was last counted and how many events wait, and
the server files what waits in the background: one `telemetry flush`
through the verb runner, at most once every ten minutes.

Route tests monkeypatch the page READ (`ledger.report`); FakeRunner
carries the one verb invocation (CLAUDE.md).
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from self_learn_ui import ledger as ledger_mod
from self_learn_ui import routes
from self_learn_ui.app import create_app
from self_learn_ui.env import load_env
from self_learn_ui.models import CliRead
from self_learn_ui.runner import FakeRunner

from support import make_env

TOKEN = "t" * 43
FLUSH = ["telemetry", "flush"]


def _client(sb) -> tuple[TestClient, FakeRunner]:
    runner = FakeRunner()
    app = create_app(env=load_env(sb.env), token=TOKEN, runner=runner, start_watcher=False)
    c = TestClient(app, base_url="http://127.0.0.1:7357")
    c.cookies.set("slu_token", TOKEN)
    return c, runner


def _report(monkeypatch, filing) -> None:
    data = {} if filing is None else {"telemetry_filing": filing}
    monkeypatch.setattr(ledger_mod, "report", lambda home, **kw: CliRead(data=data))


def _line(html: str) -> str:
    return " ".join(html.split("data-usage-as-of", 1)[1].split("</p>", 1)[0].split(">", 1)[1].split())


def test_the_pages_read_the_report_without_filing(monkeypatch, tmp_path):
    """Mutation: drop `--no-flush` from `ledger.report` -> red."""
    seen: list[list[str]] = []

    def invoke(argv, *, home, env=None, **kw):
        seen.append(list(argv))
        return CliRead(data={})

    monkeypatch.setattr(ledger_mod, "_invoke_json", invoke)
    ledger_mod.report(tmp_path)
    assert seen == [["report", "--json", "--no-flush"]]


def test_home_says_when_usage_was_counted_and_files_what_waits_once(tmp_path, monkeypatch):
    """Events wait: the line says so, and ONE `telemetry flush` runs through
    the verb runner however many pages are opened inside ten minutes.
    Mutations: drop the throttle -> two calls; never schedule -> none."""
    sb = make_env(tmp_path)
    _report(monkeypatch, {"waiting": 3, "filed_at": "2026-11-30T10:00:00Z", "flush_state": "not-attempted"})
    c, runner = _client(sb)
    first = c.get("/")
    assert first.status_code == 200
    line = _line(first.text)
    assert line.startswith("Usage is counted up to ")
    assert line.endswith("; 3 newer events are being counted now, and this page will refresh.")
    assert runner.calls == [FLUSH]

    second = _line(c.get("/").text)
    assert second.endswith("; 3 newer events are not counted yet.")
    c.get("/report/body")
    assert runner.calls == [FLUSH]


def test_filing_is_tried_again_after_ten_minutes(tmp_path, monkeypatch):
    """Mutation: never clear the "being filed" mark, or never let the
    interval pass -> the second call is missing."""
    sb = make_env(tmp_path)
    _report(monkeypatch, {"waiting": 1, "filed_at": None, "flush_state": "not-attempted"})
    clock = [1000.0]
    monkeypatch.setattr(routes.time, "monotonic", lambda: clock[0])
    c, runner = _client(sb)
    line = _line(c.get("/").text)
    assert line == "No usage has been counted yet; 1 newer event is being counted now, and this page will refresh."
    clock[0] += routes._USAGE_FILING_EVERY_SECS - 1  # noqa: SLF001
    c.get("/")
    assert runner.calls == [FLUSH]
    clock[0] += 2
    c.get("/")
    assert runner.calls == [FLUSH, FLUSH]


def test_nothing_waiting_files_nothing(tmp_path, monkeypatch):
    sb = make_env(tmp_path)
    _report(monkeypatch, {"waiting": 0, "filed_at": "2026-11-30T10:00:00Z", "flush_state": "not-attempted"})
    c, runner = _client(sb)
    line = _line(c.get("/").text)  # positive control: the line rendered
    assert line.startswith("Usage is counted up to ") and line.endswith(".")
    assert "newer event" not in line
    assert runner.calls == []


def test_health_carries_the_same_line_and_files_too(tmp_path, monkeypatch):
    sb = make_env(tmp_path)
    _report(monkeypatch, {"waiting": 2, "filed_at": "2026-11-30T10:00:00Z", "flush_state": "not-attempted"})
    c, runner = _client(sb)
    body = c.get("/report/body")
    assert body.status_code == 200
    assert _line(body.text).endswith("; 2 newer events are being counted now, and this page will refresh.")
    assert runner.calls == [FLUSH]


@pytest.mark.parametrize("filing", [None, "soon", []])
def test_a_report_that_does_not_say_shows_no_line_and_files_nothing(tmp_path, monkeypatch, filing):
    """An older CLI's report has no `telemetry_filing`."""
    sb = make_env(tmp_path)
    _report(monkeypatch, filing)
    c, runner = _client(sb)
    page = c.get("/")
    assert page.status_code == 200
    assert "Inbox" in page.text  # positive control: the page rendered
    assert "data-usage-as-of" not in page.text
    assert runner.calls == []
