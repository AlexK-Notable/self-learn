"""How current the usage counts are (S-206, S-208).

The pages' `report` read is the read-only form: it never files waiting
usage events, so a page view does not commit to the ledger. Home and
Health say how many events wait and when the counts were last brought up
to date. Filing them is the host service's work (`self_learn.reads`,
tested there); this server starts nothing for it.

Route tests monkeypatch the page READ (`ledger.report`); FakeRunner must
see no call at all.
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from self_learn_ui import ledger as ledger_mod
from self_learn_ui.app import create_app
from self_learn_ui.env import load_env
from self_learn_ui.models import CliRead
from self_learn_ui.runner import FakeRunner

from support import make_env

TOKEN = "t" * 43


class _Rig:
    def __init__(self, sb, monkeypatch, filing):
        self.runner = FakeRunner()
        self.started: list = []
        data = {} if filing is None else {"telemetry_filing": filing}
        monkeypatch.setattr(ledger_mod, "report", lambda home, **kw: CliRead(data=data))
        monkeypatch.setattr(ledger_mod, "_run_cli",
                            lambda args, **kw: self.started.append(list(args)) or (0, "{}", ""))
        real_json = ledger_mod._invoke_json  # noqa: SLF001
        monkeypatch.setattr(ledger_mod, "_invoke_json",
                            lambda args, **kw: self.started.append(list(args)) or real_json(args, **kw))
        app = create_app(env=load_env(sb.env), token=TOKEN, runner=self.runner, start_watcher=False)
        self.client = TestClient(app, base_url="http://127.0.0.1:7357")
        self.client.cookies.set("slu_token", TOKEN)

    def line(self, path: str = "/") -> str:
        response = self.client.get(path)
        assert response.status_code == 200
        tail = response.text.split("data-usage-as-of", 1)[1].split("</p>", 1)[0]
        return " ".join(tail.split(">", 1)[1].split())


def _filing(waiting, filed_at="2026-11-30T10:00:00Z"):
    return {"waiting": waiting, "filed_at": filed_at, "flush_state": "not-attempted"}


def test_the_report_is_read_without_filing_whoever_answers(monkeypatch, tmp_path):
    """Asked of the host service it is the `report` read; started as a
    command it carries `--no-flush`. Mutation: drop `--no-flush` -> red."""
    seen: list[list[str]] = []
    monkeypatch.setattr(ledger_mod, "_invoke_json",
                        lambda argv, **kw: seen.append(list(argv)) or CliRead(data={}))
    ledger_mod.report(tmp_path, env={"PATH": "/usr/bin"})  # an environment passed in: the command
    assert seen == [["report", "--json", "--no-flush"]]


def test_this_server_files_nothing_itself(tmp_path, monkeypatch):
    """Events wait: the pages say so, and start no `telemetry flush`
    through either of this server's ways of starting a command
    (`ledger._run_cli`, `ledger._invoke_json`) or as a verb (the
    runner). Mutation: start one from a Home or Health route through
    either way, or as a verb -> red. (A route that started a process by
    some third means would not be seen here; this server has none.)"""
    rig = _Rig(make_env(tmp_path), monkeypatch, _filing(3))
    line = rig.line()
    assert line.startswith("3 recent usage events are not counted yet; "
                           "the counts here were last brought up to date ")
    assert rig.line("/report/body") == line
    assert rig.started  # control: the pages' other reads were seen starting
    assert [call for call in rig.started if call[:1] == ["telemetry"]] == []
    assert rig.runner.calls == []
    assert not hasattr(ledger_mod, "file_usage")


def test_one_event_and_no_filing_time_read_naturally(tmp_path, monkeypatch):
    rig = _Rig(make_env(tmp_path), monkeypatch, _filing(1, None))
    assert rig.line() == "1 recent usage event is not counted yet."


def test_nothing_waiting_says_so(tmp_path, monkeypatch):
    rig = _Rig(make_env(tmp_path), monkeypatch, _filing(0))
    assert rig.line() == "All usage so far is counted."
    assert rig.line("/report/body") == "All usage so far is counted."


@pytest.mark.parametrize("filing", [None, "soon", []])
def test_a_report_that_does_not_say_shows_no_line(tmp_path, monkeypatch, filing):
    """An older CLI's report has no `telemetry_filing`."""
    rig = _Rig(make_env(tmp_path), monkeypatch, filing)
    page = rig.client.get("/")
    assert page.status_code == 200
    assert 'hx-get="/home/needs-you"' in page.text  # positive control: Home's body rendered
    assert "data-usage-as-of" not in page.text
