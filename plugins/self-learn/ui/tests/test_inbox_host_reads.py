"""The inbox pages under the host service's reads (S-210):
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


def test_an_item_page_is_one_item_read_and_one_packet_read(tmp_path, monkeypatch):
    """The packet is its own read (gate 8 MINOR 6: bound by the page's
    budget), asked of the service first (`ledger.attention_packet`, which
    starts the command itself when the service leaves it). Mutations: put
    the packet back into the item's read -> `packet` asked there, red; ask
    the packet twice -> red."""
    reads = Reads(_doc(OO7), {ID_OO7: OO7_PACKET})
    client, *_ = make_client(tmp_path, monkeypatch, reads)
    asked: list[bool] = []
    real = ledger.attention_packet
    monkeypatch.setattr(ledger, "attention_packet",
                        lambda home, item_id, env=None, command=False: asked.append(command)
                        or real(home, item_id, env=env, command=command))
    page = client.get(f"/inbox/{ID_OO7}")
    assert page.status_code == 200 and 'id="ws-evidence-h"' in page.text  # control: the packet rendered
    assert [(i, p["packet"]) for i, p in reads.item_calls] == [(ID_OO7, False)]
    assert asked == [False]


def test_a_slow_packet_never_holds_the_page_past_its_budget(tmp_path, monkeypatch):
    """Gate 8 MINOR 6: a packet the service builds is bound by the 1.5 s
    budget as the command's always was: the page is drawn with "Evidence:
    assembling…" and fetches it afterwards; and a packet whose ask timed
    out is the packet's error block, never a page that could not be read.
    Mutation: wait for the packet without the budget -> the page takes
    the packet's 3 s, red."""
    import time

    reads = Reads(_doc(OO7), {ID_OO7: OO7_PACKET})
    # Entered: one event loop for every request, as under uvicorn. (A
    # client that is not entered runs each request on a loop of its own,
    # whose shutdown waits for the packet's worker thread.)
    client, *_ = make_client(tmp_path, monkeypatch, reads, enter=True)
    slow = threading_event()

    def packet(home, item_id, env=None, command=False):
        slow.wait(3.0)
        return ledger.PacketRead(data=None, error="the host service did not answer the packet read within 15s")

    monkeypatch.setattr(ledger, "attention_packet", packet)
    started = time.monotonic()
    page = client.get(f"/inbox/{ID_OO7}")
    took = time.monotonic() - started
    slow.set()
    assert page.status_code == 200 and "Evidence: assembling" in page.text
    assert took < 2.8, took
    late = client.get(f"/inbox/{ID_OO7}/evidence", headers=HX)
    assert late.status_code == 200
    assert "data-packet-error" in late.text and "did not answer the packet read" in late.text
    assert "data-item-unread" not in late.text


def threading_event():
    import threading

    return threading.Event()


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
    """Mutations: let the failed read after the verb become the error bar
    -> "data-answer-error" and no receipt, red; gate 8 MINOR 5: draw the
    item's old options under the receipt (one more click would record a
    second answer) -> red."""
    reads = Reads(_doc(OO7))
    runner = FakeRunner(RunResult(0, stdout=_RECORDED))
    client, *_ = make_client(tmp_path, monkeypatch, reads, runner=runner)
    # Control: with the read made, an answer that leaves the item open
    # draws its options again under the receipt.
    shown = client.post(f"/inbox/{ID_OO7}/answer", data={"option": "opt-no", "confirm": "1"},
                        headers=HX)
    assert "Recorded as your choice" in shown.text and "data-option-index" in shown.text
    _failing_on(monkeypatch, reads, 2)
    resp = client.post(f"/inbox/{ID_OO7}/answer", data={"option": "opt-no", "confirm": "1"}, headers=HX)
    assert resp.status_code == 200
    assert "Recorded as your choice of the offered option" in resp.text  # the verb's own receipt
    assert "data-after-unread" in resp.text
    assert "data-answer-error" not in resp.text and "data-verb-error" not in resp.text
    assert "data-option-index" not in resp.text and 'id="ws-answer-form"' not in resp.text
    assert len(runner.calls) == 2


def test_a_stop_recorded_then_unreadable_offers_no_stop_again(tmp_path, monkeypatch):
    """Gate 8 MINOR 5, the stop side. Mutation: draw the approved block's
    controls when the read after the stop failed -> "Stop it" again, red."""
    from test_inbox_followups2 import _CLAIMED

    from test_inbox import ID_APPROVED

    reads = Reads(_doc(_CLAIMED))
    runner = FakeRunner(RunResult(0, stdout="Stopped. The terminal opened for this work is closed."))
    client, *_ = make_client(tmp_path, monkeypatch, reads, runner=runner)
    assert "data-stop" in client.get(f"/inbox/{ID_APPROVED}").text  # control: offered before
    _failing_on(monkeypatch, reads, 2)
    resp = client.post(f"/inbox/{ID_APPROVED}/stop", data={"confirm": "1"}, headers=HX)
    assert runner.calls == [["attention", "stop", ID_APPROVED]]
    assert "data-stopped" in resp.text and "data-after-unread" in resp.text
    assert "data-stop " not in resp.text and "data-stop>" not in resp.text
    assert "data-option-index" not in resp.text and "data-approved" not in resp.text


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


def test_run_fix_and_the_login_check_never_call_an_unread_item_gone(tmp_path, monkeypatch):
    """UI-B12: an item missing from an inbox that was not read is not gone,
    and nothing runs on it."""
    runner = FakeRunner()
    client, *_ = make_client(tmp_path, monkeypatch, Reads(_doc()), runner=runner)
    posts = [(f"/inbox/{ID_OO7}/run", {}), (f"/inbox/{ID_OO7}/fix", {"option": "opt-x"})]
    for path, data in posts:  # control: read, and really not there
        gone = client.post(path, data=data, headers=HX)
        assert gone.status_code == 404 and "data-item-gone" in gone.text
    monkeypatch.setattr(ledger, "attention", lambda home, env=None: ledger.CliRead(data=None, error="boom"))
    for path, data in posts:
        unread = client.post(path, data=data, headers=HX)
        assert unread.status_code == 503 and "data-item-unread" in unread.text
        assert "data-item-gone" not in unread.text
    assert runner.calls == []
    login = client.post(f"/inbox/{ID_OO7}/check-login", headers=HX).text
    assert "The login works." in login and "could not be read" in login
    assert "This item is closed" not in login and "Nothing else needs you" not in login


def test_a_weekly_report_that_could_not_be_read_is_503(tmp_path, monkeypatch):
    """Mutation: answer 200/404 for a read that was never made -> red."""
    client, *_ = make_client(tmp_path, monkeypatch, Reads(_doc()))
    monkeypatch.setattr(ledger, "weekly_report", lambda home, date=None, *, detail: ledger.WeeklyReport(
        text="# r\n", error=None, dates=("2026-10-25",)))
    ok = client.get("/overseer-report")
    assert ok.status_code == 200 and 'href="/weekly-reports"' in ok.text  # control
    monkeypatch.setattr(ledger, "weekly_report", lambda home, date=None, *, detail: ledger.WeeklyReport(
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


def test_an_item_page_quoting_a_transcript_starts_no_command_with_a_real_listener(
    tmp_path, monkeypatch
):
    """End-to-end through `/inbox/<id>` against a real host read listener:
    a transcript-quoting item renders its quoted conversation with no
    `attention packet` subprocess started, while a `look_at` item through
    the same listener still falls back to `attention packet`. Mutation:
    re-introduce the `transcript:` refusal -> `_run_cli` is called for the
    transcript item, red."""
    import json
    from datetime import datetime, timezone
    from starlette.testclient import TestClient
    from self_learn import attention, attention_packet, reads, statements
    from self_learn_ui.app import create_app
    from self_learn_ui.ask_runner import FakeAskRunner
    from self_learn_ui.env import EnvConfig
    from self_learn_ui.sse import AppEventHub
    from support import make_env
    from test_inbox import TOKEN

    sb = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(sb.ledger))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.delenv("SELF_LEARN_UI_CLI_BIN", raising=False)

    root = tmp_path / "transcripts"
    proj = root / "proj-page"
    proj.mkdir(parents=True)
    session = "sess-page-e2e"
    (proj / f"{session}.jsonl").write_text(
        json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-10-01T10:00:00Z",
                    "sessionId": session, "message": {"role": "user", "content": "quote from transcript"}}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPT_ROOTS", str(root))
    stmt_id = statements.add(
        sb.ledger, verbatim="quote from transcript",
        source={"message_ref": f"transcript:{session}#L1", "surface": "conversation"},
        recorded_by="human",
    )
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tx_item = attention._new_item(  # noqa: SLF001
        "ask.system-change", "q-page-tx", title="Transcript ask?", since=now,
        by="overseer", refs=[stmt_id], question="Should this use the transcript?",
    )
    named = tmp_path / "files" / "check.txt"
    named.parent.mkdir(parents=True)
    named.write_text("file body\n", encoding="utf-8")
    file_item = attention._new_item(  # noqa: SLF001
        "ask.system-change", "q-page-file", title="File ask?", since=now,
        by="overseer", refs=[], question="Check this file?", look_at=[str(named)],
    )
    monkeypatch.setattr(attention, "collect", lambda _home, **_k: [tx_item, file_item])
    monkeypatch.setattr(reads, "_stale_state", {"at": None, "stale": False, "loaded": None, "seen": None})

    cli_calls: list[list[str]] = []
    file_packet = attention_packet.build(sb.ledger, file_item["id"])

    def spy_run_cli(args, **kw):
        cli_calls.append(list(args))
        return 0, json.dumps(file_packet), ""

    monkeypatch.setattr(ledger, "_run_cli", spy_run_cli)
    hub = AppEventHub()
    env = EnvConfig(self_learn_home=sb.ledger, ui_port=7357, ui_browser=None, pane_model="m",
                    pane_budget_usd=1.0, pane_max_turns=5, pane_engine="sdk")
    app = create_app(env=env, token=TOKEN, runner=FakeRunner(), app_hub=hub, start_watcher=False,
                     ask_runner=FakeAskRunner(publish=hub.publish_nowait))
    listener = reads.start(sb.ledger)
    assert listener is not None
    try:
        with TestClient(app, base_url="http://127.0.0.1:7357") as client:
            client.cookies.set("slu_token", TOKEN)
            # Positive control: a look_at item still falls back to `attention packet`.
            file_resp = client.get(f"/inbox/{file_item['id']}")
            assert file_resp.status_code == 200 and 'id="ws-evidence-h"' in file_resp.text
            assert cli_calls == [["attention", "packet", file_item["id"], "--json"]]
            cli_calls.clear()

            # Transcript-quoting item: answered by the listener with zero CLI calls.
            tx_resp = client.get(f"/inbox/{tx_item['id']}")
            assert tx_resp.status_code == 200 and 'id="ws-evidence-h"' in tx_resp.text
            assert "quote from transcript" in tx_resp.text
            assert cli_calls == []
    finally:
        listener.close()


def test_late_evidence_joins_then_expires_and_invalidates(tmp_path, monkeypatch):
    import threading
    import time

    from self_learn_ui import inbox_routes

    reads = Reads(_doc(OO7), {ID_OO7: OO7_PACKET})
    client, *_ = make_client(tmp_path, monkeypatch, reads, enter=True)
    ready = threading.Event()
    started = []
    real_packet = ledger.attention_packet

    def slow(*args, **kwargs):
        started.append(args[1])
        assert ready.wait(8)
        return real_packet(*args, **kwargs)

    monkeypatch.setattr(ledger, "attention_packet", slow)
    monkeypatch.setattr(inbox_routes, "_PACKET_HANDOFF_SECONDS", 60)
    page = client.get(f"/inbox/{ID_OO7}")
    assert page.status_code == 200 and "Evidence: assembling" in page.text
    assert started == [ID_OO7]
    # Let the initial build finish while the late request is waiting for it.
    release = threading.Timer(0.15, ready.set)
    release.start()
    url = f"/inbox/{ID_OO7}/evidence"

    def evidence():
        reply = client.get(url, headers=HX)
        assert reply.status_code == 200 and 'id="ws-evidence-h"' in reply.text

    try:
        evidence()
    finally:
        ready.set()
        release.join()
    evidence()  # the first build finished before this request
    assert started == [ID_OO7]
    client.app.state.refresh_hub.force_refresh("front")
    evidence()
    assert started == [ID_OO7] * 2
    import subprocess
    home = tmp_path / "home"
    def git(*args):
        return subprocess.run(["git", "-C", str(home), "-c", "user.name=Fixture", "-c",
                               "user.email=fixture@example.invalid", *args], check=True, capture_output=True)
    git("init", "-q")
    git("commit", "--allow-empty", "-qm", "first")
    evidence()
    assert started == [ID_OO7] * 3
    monkeypatch.setattr(inbox_routes, "_PACKET_HANDOFF_SECONDS", 0.5)
    git("commit", "--allow-empty", "-qm", "second")
    evidence()
    assert started == [ID_OO7] * 4
    time.sleep(0.6)
    evidence()
    assert started == [ID_OO7] * 5


def test_completed_evidence_handoffs_have_a_count_cap(tmp_path, monkeypatch):
    from self_learn_ui import inbox_routes
    from test_inbox import HOOK, ID_HOOK

    reads = Reads(_doc(OO7, HOOK), {ID_OO7: OO7_PACKET, ID_HOOK: OO7_PACKET})
    client, *_ = make_client(tmp_path, monkeypatch, reads, enter=True)
    monkeypatch.setattr(inbox_routes, "_PACKET_HANDOFF_CAP", 1)
    for item in (ID_OO7, ID_OO7, ID_HOOK, ID_OO7):
        fragment = client.get(f"/inbox/{item}/evidence", headers=HX)
        assert fragment.status_code == 200 and 'id="ws-evidence-h"' in fragment.text
    assert reads.packet_calls == [ID_OO7, ID_HOOK, ID_OO7]


def test_a_late_state_observation_cannot_displace_a_new_packet(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from self_learn_ui import inbox_routes, routes

    reads = Reads(_doc(OO7), {ID_OO7: OO7_PACKET})
    client, *_ = make_client(tmp_path, monkeypatch, reads, enter=True)
    sampled, resume, queued, second = (threading.Event() for _ in range(4))
    workspace = inbox_routes._workspace_packet
    async def observed(*args, **kwargs):
        if sampled.is_set():
            queued.set()
        return await workspace(*args, **kwargs)
    monkeypatch.setattr(inbox_routes, "_workspace_packet", observed)
    state = routes._ledger_state
    def delayed_state(request):
        if sampled.is_set():
            second.set()
        else:
            sampled.set()
            assert resume.wait(5)
        return state(request)
    monkeypatch.setattr(routes, "_ledger_state", delayed_state)
    url = f"/inbox/{ID_OO7}/evidence"
    with ThreadPoolExecutor(2) as pool:
        old = pool.submit(client.get, url, headers=HX)
        try:
            assert sampled.wait(3)
            new = pool.submit(client.get, url, headers=HX)
            assert queued.wait(3) and not second.wait(0.2)
        finally:
            resume.set()
        for response in (old.result(timeout=5), new.result(timeout=5)):
            assert response.status_code == 200 and 'id="ws-evidence-h"' in response.text
    assert second.is_set() and reads.packet_calls == [ID_OO7]
