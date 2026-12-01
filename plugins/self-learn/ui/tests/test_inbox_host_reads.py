"""The inbox pages under the host service's reads (S-NEXT-host-reads-4):
each page and each action makes ONE `inbox-item` read, off the event loop;
a read that could not be made is said, never "gone" or "empty"; an action
whose read failed runs nothing; and after a verb ran, a failed read never
turns what was done into an error.

Page reads are monkeypatched (`test_inbox.make_client`); `FakeRunner`
carries verb invocations only. Each test names the mutation it was
checked against.
"""

from __future__ import annotations

import asyncio
import dataclasses

from self_learn_ui import ledger
from self_learn_ui.runner import FakeRunner, RunResult

from test_inbox import (  # noqa: F401 -- `person` is an autouse fixture
    HX,
    ID_OO7,
    OO7,
    OO7_PACKET,
    Reads,
    _doc,
    fake_inbox_item,
    make_client,
    person,
)

_RECORDED = '{"item": "x", "state": "answered", "recorded_as": "as your choice of the offered option"}'


def _failing_on(monkeypatch, reads: Reads, *calls: int):
    """`ledger.inbox_item` as the harness answers it, except that its
    1-based *calls* raise `ReadFailed`."""
    inner = fake_inbox_item(reads)
    count = {"n": 0}

    def inbox_item(home, item_id, **parts):
        count["n"] += 1
        if count["n"] in calls:
            reads.item_calls.append((item_id, {"failed": True}))
            raise ledger.ReadFailed("the read failed: OSError: the cache is gone")
        return inner(home, item_id, **parts)

    monkeypatch.setattr(ledger, "inbox_item", inbox_item)


def test_an_item_page_is_one_read_and_a_served_packet_starts_nothing_more(tmp_path, monkeypatch):
    """Mutation: fetch the packet separately even when the read carried it
    -> a second request, red."""
    reads = Reads(_doc(OO7), {ID_OO7: OO7_PACKET})
    client, *_ = make_client(tmp_path, monkeypatch, reads)
    inner = fake_inbox_item(reads)

    def served(home, item_id, **parts):
        got = inner(home, item_id, **parts)
        if parts.get("packet"):
            return dataclasses.replace(got, packet=ledger.PacketRead(data=OO7_PACKET), packet_by_command=False)
        return got

    monkeypatch.setattr(ledger, "inbox_item", served)
    page = client.get(f"/inbox/{ID_OO7}")
    assert page.status_code == 200 and 'id="ws-evidence-h"' in page.text  # control: the packet rendered
    assert [i for i, _ in reads.item_calls] == [ID_OO7]
    assert reads.packet_calls == []


def test_a_packet_left_to_the_command_starts_it_once(tmp_path, monkeypatch):
    """The harness's read leaves every packet to the command (as the
    service leaves one that quotes a transcript). Mutation: ask the
    service for it again before the command -> the stand-in sees
    `command=False`, red."""
    reads = Reads(_doc(OO7), {ID_OO7: OO7_PACKET})
    client, *_ = make_client(tmp_path, monkeypatch, reads)
    asked: list[bool] = []
    real = ledger.attention_packet
    monkeypatch.setattr(ledger, "attention_packet",
                        lambda home, item_id, env=None, command=False: asked.append(command)
                        or real(home, item_id, env=env, command=command))
    page = client.get(f"/inbox/{ID_OO7}")
    assert 'id="ws-evidence-h"' in page.text  # control
    assert asked == [True] and len(reads.item_calls) == 1


def test_reads_are_made_off_the_event_loop(tmp_path, monkeypatch):
    """Mutation: call `ledger.inbox_item` directly in a handler -> it runs
    on the loop, red."""
    reads = Reads(_doc(OO7), {ID_OO7: OO7_PACKET})
    client, *_ = make_client(tmp_path, monkeypatch, reads)
    inner = fake_inbox_item(reads)
    on_loop: list[bool] = []

    def inbox_item(home, item_id, **parts):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return inner(home, item_id, **parts)

    monkeypatch.setattr(ledger, "inbox_item", inbox_item)
    client.get(f"/inbox/{ID_OO7}")
    client.get(f"/inbox/{ID_OO7}/workspace", headers=HX)
    client.post(f"/inbox/{ID_OO7}/answer", data={"option": "opt-no", "confirm": "1"}, headers=HX)
    assert on_loop and not any(on_loop), on_loop


def test_an_item_that_could_not_be_read_is_said_never_gone(tmp_path, monkeypatch):
    """Mutation: answer 404 / "no longer open" for a failed read -> red.
    (That the page swaps the 503 in is the browser's side:
    test_js_inbox.py, `test_an_item_that_could_not_be_read_says_so_in_its_place`.)"""
    reads = Reads(_doc(OO7))
    client, *_ = make_client(tmp_path, monkeypatch, reads)
    assert "data-item-gone" not in client.get(f"/inbox/{ID_OO7}").text  # control: it reads normally
    _failing_on(monkeypatch, reads, 1, 2)
    full = client.get(f"/inbox/{ID_OO7}")
    assert full.status_code == 503
    assert "data-item-unread" in full.text and "the cache is gone" in full.text
    assert f'href="/inbox/{ID_OO7}"' in full.text and "data-item-gone" not in full.text
    part = client.get(f"/inbox/{ID_OO7}/workspace", headers=HX)
    assert part.status_code == 503 and "data-item-unread" in part.text
    assert "data-item-gone" not in part.text


def test_an_answer_whose_read_failed_runs_nothing(tmp_path, monkeypatch):
    """Mutation: go on to the verb when the read before it failed -> the
    runner is called, red."""
    reads = Reads(_doc(OO7))
    runner = FakeRunner(RunResult(0, stdout=_RECORDED))
    client, *_ = make_client(tmp_path, monkeypatch, reads, runner=runner)
    _failing_on(monkeypatch, reads, 1)
    resp = client.post(f"/inbox/{ID_OO7}/answer", data={"option": "opt-no", "confirm": "1"}, headers=HX)
    assert resp.status_code == 200 and "data-verb-error" in resp.text
    assert "could not be read just now, so nothing was done" in resp.text
    assert 'id="ws-answer"' in resp.text
    assert runner.calls == []
    # Control: the same action with the read made runs the verb.
    again = client.post(f"/inbox/{ID_OO7}/answer", data={"option": "opt-no", "confirm": "1"}, headers=HX)
    assert runner.calls and runner.calls[0][:3] == ["attention", "answer", ID_OO7]
    assert "Recorded as your choice" in again.text


def test_an_answer_recorded_then_unreadable_is_still_recorded(tmp_path, monkeypatch):
    """Mutation: let the failed read after the verb become the error bar ->
    "data-answer-error" and no receipt, red."""
    reads = Reads(_doc(OO7))
    runner = FakeRunner(RunResult(0, stdout=_RECORDED))
    client, *_ = make_client(tmp_path, monkeypatch, reads, runner=runner)
    _failing_on(monkeypatch, reads, 2)
    resp = client.post(f"/inbox/{ID_OO7}/answer", data={"option": "opt-no", "confirm": "1"}, headers=HX)
    assert resp.status_code == 200
    assert "Recorded as your choice of the offered option" in resp.text  # the verb's own receipt
    assert "data-after-unread" in resp.text
    assert "data-answer-error" not in resp.text and "data-verb-error" not in resp.text
    assert len(runner.calls) == 1


def test_one_action_is_one_read_before_and_one_after(tmp_path, monkeypatch):
    """The envelope other tabs refresh from is published from the read
    after the verb. Mutations: read the list, the conversation or the
    preview on their own again -> more calls, red; publish the envelope
    from a read of its own -> a third list, red."""
    reads = Reads(_doc(OO7))
    listed: list[str] = []
    runner = FakeRunner(RunResult(0, stdout=_RECORDED))
    client, _runner, _ask, hub = make_client(tmp_path, monkeypatch, reads, runner=runner)
    published: list[dict] = []
    real_publish = hub.publish_nowait
    monkeypatch.setattr(hub, "publish_nowait", lambda event: published.append(event) or real_publish(event))
    real_attention = ledger.attention
    monkeypatch.setattr(ledger, "attention", lambda home, env=None: listed.append("list") or real_attention(home))
    client.post(f"/inbox/{ID_OO7}/answer", data={"option": "opt-no", "confirm": "1"}, headers=HX)
    assert runner.calls  # control: the verb ran
    assert [(i, p["list"], p["rows"]) for i, p in reads.item_calls] == [(ID_OO7, True, True),
                                                                         (ID_OO7, True, True)]
    assert listed == ["list", "list"]  # each read's own list, nothing else
    assert reads.packet_calls == []
    envelopes = [e for e in published if e.get("type") == "attention"]
    assert len(envelopes) == 1 and envelopes[0]["ids"] == [ID_OO7]


def test_an_action_whose_read_after_failed_still_tells_the_other_tabs(tmp_path, monkeypatch):
    """Mutation: publish nothing when the read after the verb failed ->
    other tabs wait for the 30-second ticker, red."""
    reads = Reads(_doc(OO7))
    runner = FakeRunner(RunResult(0, stdout=_RECORDED))
    client, _runner, _ask, hub = make_client(tmp_path, monkeypatch, reads, runner=runner)
    published: list[dict] = []
    real_publish = hub.publish_nowait
    monkeypatch.setattr(hub, "publish_nowait", lambda event: published.append(event) or real_publish(event))
    _failing_on(monkeypatch, reads, 2)
    client.post(f"/inbox/{ID_OO7}/answer", data={"option": "opt-no", "confirm": "1"}, headers=HX)
    assert runner.calls  # control: the verb ran
    assert [e["type"] for e in published if e.get("type") == "attention"] == ["attention"]


def test_an_undo_recorded_then_unreadable_is_still_done(tmp_path, monkeypatch):
    """Mutation: turn the failed read after `attention undo` into an error
    -> red."""
    from test_inbox import HOOK, ID_HOOK

    reads = Reads(_doc(HOOK))
    runner = FakeRunner(RunResult(0, stdout="Turned off."))
    client, *_ = make_client(tmp_path, monkeypatch, reads, runner=runner)
    _failing_on(monkeypatch, reads, 2)
    resp = client.post(f"/inbox/{ID_HOOK}/undo", data={"confirm": "1"}, headers=HX)
    assert runner.calls == [["attention", "undo", ID_HOOK]]
    assert "data-undone" in resp.text and "data-after-unread" in resp.text
    assert "data-answer-error" not in resp.text


def test_a_weekly_report_that_could_not_be_read_is_503(tmp_path, monkeypatch):
    """Mutation: answer 200/404 for a read that was never made -> red."""
    client, *_ = make_client(tmp_path, monkeypatch, Reads(_doc()))
    monkeypatch.setattr(ledger, "weekly_report", lambda home, date=None: ledger.WeeklyReport(
        text="# r\n", error=None, dates=("2026-10-25",)))
    ok = client.get("/overseer-report")
    assert ok.status_code == 200 and "/overseer-report/2026-10-25" in ok.text  # control
    monkeypatch.setattr(ledger, "weekly_report", lambda home, date=None: ledger.WeeklyReport(
        text=None, error="the report could not be read: OSError: gone", read=False))
    failed = client.get("/overseer-report/2026-10-25")
    assert failed.status_code == 503 and "OSError: gone" in failed.text


def test_home_says_when_the_syncing_state_could_not_be_read(tmp_path, monkeypatch):
    """Mutation: read a failed host-state read as "not paused" -> Home says
    syncing runs normally, red."""
    from support import make_env
    from test_humane_home import _client

    sb = make_env(tmp_path)
    monkeypatch.setattr(ledger, "host_state", lambda home: ledger.HostState(ok=True))
    assert "Background syncing is running normally." in _client(sb).get("/").text  # control
    monkeypatch.setattr(ledger, "host_state", lambda home: ledger.HostState(ok=False))
    page = _client(sb).get("/").text
    assert "Whether background syncing is running could not be read just now." in page
    assert "Background syncing is running normally." not in page
