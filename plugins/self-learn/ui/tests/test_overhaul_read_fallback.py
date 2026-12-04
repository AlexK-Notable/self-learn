"""One transport request per page or continuation, including on command-only platforms."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from self_learn import reads_wire
from self_learn_ui import ledger


CASES = [
    (ledger.library, (), {"scope": "skill", "name": "same", "limit": 50}, "library", "places"),
    (ledger.decisions, (), {"start": "2026-09-10", "day": "all"}, "decisions", "days"),
    (ledger.nightly_run, ("run-0123456789ab",), {"cursor": 8}, "nightly-run", "rows"),
    (ledger.case_reason, ("case-12345678",), {}, "case-reason", "id"),
    (ledger.weekly_archive, (), {"before": "2026-09-13"}, "weekly-archive", "rows"),
    (ledger.summary_state, ("overseer-report", "latest"), {}, "summary-state", "availability"),
    (ledger.health_detail, (), {}, "health-detail", "checks"),
    (ledger.nightly_week, (), {"end": "2026-09-13"}, "nightly-week", "rows"),
    (ledger.host_add_info, ("project", "same"), {}, "host-add-info", "default_mode"),
]


@pytest.mark.parametrize("adapter,pos,kw,read,key", CASES)
def test_host_and_no_listener_and_windows_choose_one_read(tmp_path, monkeypatch, adapter, pos, kw, read, key):
    calls = []
    data = {key: "identifiable source"}
    monkeypatch.delenv(ledger.SELF_LEARN_BIN_ENV, raising=False)
    def host(home, name, args, **_):
        calls.append((name, args))
        return reads_wire.Answer(data=data)
    monkeypatch.setattr(reads_wire, "ask", host)
    assert adapter(tmp_path, *pos, **kw) == data
    assert len(calls) == 1 and calls[0][0] == read
    asked = calls[0][1]
    if read == "decisions":
        assert asked["from"] == kw["start"] and "start" not in asked
    children = []
    def command(argv, **opts):
        children.append((argv, opts))
        return ledger.CliRead(data, None)
    monkeypatch.setattr(ledger, "_invoke_json", command)
    monkeypatch.setattr(reads_wire, "ask", lambda *_args, **_kw: None)
    assert adapter(tmp_path, *pos, **kw) == data
    assert children[0][0] == ["read", read, "--args", json.dumps(asked, ensure_ascii=False)]
    monkeypatch.setattr(ledger, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(reads_wire, "ask", lambda *a, **kw: pytest.fail("Windows opened a Unix socket"))
    assert adapter(tmp_path, *pos, **kw) == data
    assert len(children) == 2 and children[0] == children[1]


def test_read_failure_never_reruns_an_accepted_read(tmp_path, monkeypatch):
    monkeypatch.delenv(ledger.SELF_LEARN_BIN_ENV, raising=False)
    monkeypatch.setattr(ledger, "_invoke_json", lambda *a, **kw: pytest.fail("read was repeated"))
    for reply, message in ((reads_wire.Answer(error="timed out"), "timed out"),
                           (reads_wire.Answer(data={}), "requested page")):
        monkeypatch.setattr(reads_wire, "ask", lambda *a, **k: reply)
        with pytest.raises(ledger.ReadFailed, match=message):
            ledger.library(tmp_path)


def test_detailed_report_keeps_the_legacy_body(tmp_path, monkeypatch):
    calls = []
    def old(home, read, args):
        calls.append((read, args))
        return ledger.CliRead({"text": "# The report", "dates": ["2026-09-13"], "error": None}, None)
    monkeypatch.setattr(ledger, "_read", old)
    doc = ledger.weekly_report(tmp_path, detail=True)
    assert doc.read and doc.text == "# The report" and doc.detail is None
    assert calls == [("weekly-report", {"detail": True})]


def test_large_summary_packet_uses_stdin_on_command_fallback(tmp_path, monkeypatch):
    item = "att-abcdefabcdef"
    packet = {"item": {"id": item}, "question": "a" * 12000}
    monkeypatch.setattr(ledger, "_ask_host", lambda *a, **k: None)
    def child(argv, **opts):
        assert argv == ["read", "summary-state", "--args", "-"]
        assert json.loads(opts["stdin"]) == {"kind": "inbox-item", "ref": item, "packet": packet}
        return ledger.CliRead({"availability": "available"}, None)
    monkeypatch.setattr(ledger, "_invoke_json", child)
    assert ledger.summary_state(tmp_path, "inbox-item", item, packet=packet)["availability"] == "available"


def test_command_only_summary_uses_the_single_opened_packet(tmp_path, monkeypatch):
    ref = "att-abcdefabcdef"
    packet = {"item": {"id": ref}}
    asked = []
    def read(home, name, args, key):
        asked.append(args)
        return {"availability": "available" if args["packet"] else "packet-required"}
    def open_packet(home, item_id, *, command):
        assert item_id == ref and command
        return ledger.PacketRead(data=packet)
    monkeypatch.setattr(ledger, "_page", read)
    monkeypatch.setattr(ledger, "attention_packet", open_packet)
    assert ledger.summary_state(tmp_path, "inbox-item", ref)["availability"] == "available"
    assert [a["packet"] for a in asked] == [None, packet]


def test_today_can_forward_explicit_wire_dates(tmp_path, monkeypatch):
    asked = []
    def host(home, read, args, **kw):
        asked.append(args)
        return reads_wire.Answer(data={"days": []})
    monkeypatch.delenv(ledger.SELF_LEARN_BIN_ENV, raising=False)
    monkeypatch.setattr(reads_wire, "ask", host)
    bounds = {"from": "2026-09-13", "to": "2026-09-20"}
    assert ledger.decisions(tmp_path, **bounds) == {"days": []}
    assert asked == [{**bounds, "limit": 50}]
    with pytest.raises(ValueError):
        ledger.decisions(tmp_path, start="2026-09-06", **bounds)
