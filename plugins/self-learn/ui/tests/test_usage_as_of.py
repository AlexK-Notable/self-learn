"""How current the usage counts are (S-206).

The pages' `report` read is `report --json --no-flush`: it never files
waiting usage events, so a page view no longer commits to the ledger. Home
and Health say how many events wait and when the counts were last brought
up to date, and the server files what waits after the page has been sent:
one `telemetry flush` in a process of its own (`ledger.file_usage`), at
most once every ten minutes, and never through the verb runner, which
would tell every open page to reload.

Route tests monkeypatch the page READ (`ledger.report`) and the filing
(`ledger.file_usage`); FakeRunner must see no call at all.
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


class _Rig:
    def __init__(self, sb, monkeypatch, filing, *, problem: str | None = None):
        self.runner = FakeRunner()
        self.filed: list = []
        self.clock = 1000.0
        data = {} if filing is None else {"telemetry_filing": filing}
        monkeypatch.setattr(ledger_mod, "report", lambda home, **kw: CliRead(data=data))
        monkeypatch.setattr(ledger_mod, "file_usage",
                            lambda home, **kw: self.filed.append(home) or problem)
        monkeypatch.setattr(routes, "_usage_clock", lambda: self.clock)
        app = create_app(env=load_env(sb.env), token=TOKEN, runner=self.runner, start_watcher=False)
        self.home = app.state.env.self_learn_home
        self.client = TestClient(app, base_url="http://127.0.0.1:7357")
        self.client.cookies.set("slu_token", TOKEN)

    def line(self, path: str = "/") -> str:
        response = self.client.get(path)
        assert response.status_code == 200
        tail = response.text.split("data-usage-as-of", 1)[1].split("</p>", 1)[0]
        return " ".join(tail.split(">", 1)[1].split())


def _filing(waiting, filed_at="2026-11-30T10:00:00Z"):
    return {"waiting": waiting, "filed_at": filed_at, "flush_state": "not-attempted"}


def test_the_pages_read_the_report_without_filing(monkeypatch, tmp_path):
    """Mutation: drop `--no-flush` from `ledger.report` -> red."""
    seen: list[list[str]] = []
    monkeypatch.setattr(ledger_mod, "_invoke_json",
                        lambda argv, **kw: seen.append(list(argv)) or CliRead(data={}))
    ledger_mod.report(tmp_path)
    assert seen == [["report", "--json", "--no-flush"]]


def test_filing_is_one_telemetry_flush_in_its_own_process(monkeypatch, tmp_path):
    """`file_usage` says nothing when the flush worked and one line when it
    did not. Mutation: return None on a non-zero exit -> red."""
    runs: list[list[str]] = []
    result = [(0, "telemetry flush: 2 events", "")]

    def run_cli(args, *, home, env, timeout):
        runs.append(list(args))
        return result[0]

    monkeypatch.setattr(ledger_mod, "_run_cli", run_cli)
    assert ledger_mod.file_usage(tmp_path) is None
    result[0] = (4, "", "noise\nself-learn telemetry flush: refused\n")
    assert ledger_mod.file_usage(tmp_path) == (
        "self-learn telemetry flush: exit 4: self-learn telemetry flush: refused")
    result[0] = (None, "", "self-learn telemetry flush timed out after 120s")
    assert "timed out" in (ledger_mod.file_usage(tmp_path) or "")
    assert runs == [["telemetry", "flush"]] * 3


def test_home_says_what_waits_and_files_it_once_without_reloading_any_page(tmp_path, monkeypatch):
    """Events wait: the line says so and ONE flush is started, however many
    pages are opened inside ten minutes, and never as a verb through the
    runner (whose refresh would reload every open page). Mutations: drop
    the throttle -> two filings; never schedule -> none; file through the
    runner -> `runner.calls` is not empty."""
    rig = _Rig(make_env(tmp_path), monkeypatch, _filing(3))
    first = rig.line()
    assert first.startswith("3 recent usage events are being counted now; "
                            "the counts here were last brought up to date ")
    assert rig.filed == [rig.home]
    second = rig.line()
    assert second.startswith("3 recent usage events are not counted yet; ")
    rig.line("/report/body")
    assert rig.filed == [rig.home]
    assert rig.runner.calls == []


def test_filing_is_tried_again_after_ten_minutes_even_when_it_failed(tmp_path, monkeypatch):
    """A flush that fails is not retried at once, and is retried later.
    Mutations: never let the interval pass -> the second filing is missing;
    hold the "one at a time" lock after a filing -> the second is missing."""
    rig = _Rig(make_env(tmp_path), monkeypatch, _filing(1, None), problem="exit 4: refused")
    assert rig.line() == "1 recent usage event is being counted now."
    rig.clock += routes._USAGE_FILING_EVERY_SECS - 1  # noqa: SLF001
    assert rig.line() == "1 recent usage event is not counted yet."
    assert len(rig.filed) == 1
    rig.clock += 2
    rig.line()
    assert len(rig.filed) == 2


def test_a_filing_already_running_is_not_joined_by_another(tmp_path, monkeypatch):
    """Mutation: drop the non-blocking lock in `_file_usage` -> red."""
    rig = _Rig(make_env(tmp_path), monkeypatch, _filing(1))
    assert routes._USAGE_FILING_LOCK.acquire(blocking=False)  # noqa: SLF001
    try:
        rig.line()
        assert rig.filed == []
    finally:
        routes._USAGE_FILING_LOCK.release()  # noqa: SLF001
    rig.clock += routes._USAGE_FILING_EVERY_SECS + 1  # noqa: SLF001
    rig.line()
    assert rig.filed == [rig.home]


def test_nothing_waiting_says_so_and_files_nothing(tmp_path, monkeypatch):
    rig = _Rig(make_env(tmp_path), monkeypatch, _filing(0))
    assert rig.line() == "All usage so far is counted."
    assert rig.line("/report/body") == "All usage so far is counted."
    assert rig.filed == []


def test_health_carries_the_same_line_and_files_too(tmp_path, monkeypatch):
    rig = _Rig(make_env(tmp_path), monkeypatch, _filing(2))
    assert rig.line("/report/body").startswith("2 recent usage events are being counted now; ")
    assert rig.filed == [rig.home]


@pytest.mark.parametrize("filing", [None, "soon", []])
def test_a_report_that_does_not_say_shows_no_line_and_files_nothing(tmp_path, monkeypatch, filing):
    """An older CLI's report has no `telemetry_filing`."""
    rig = _Rig(make_env(tmp_path), monkeypatch, filing)
    page = rig.client.get("/")
    assert page.status_code == 200
    assert 'hx-get="/home/needs-you"' in page.text  # positive control: Home's body rendered
    assert "data-usage-as-of" not in page.text
    assert rig.filed == []
