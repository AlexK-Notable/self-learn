"""Lesson reads at the places that act on them (S-209, gate 6 r1).

MINOR-3: a read that could not be made is never taken as "the lesson is
not there": at every site that acts, nothing runs, a pane proposal is
kept, and the page says the ledger could not be read. MAJOR-2: each user
action makes ONE lesson read before its verb (only where it needs one)
and ONE after, and the ``async`` handlers make them off the event loop.
The confirm handler's slot clear touches only the proposal it confirmed
(the cause of `test_js_dom.py::TestKeyDispatch::
test_other_key_disarms_armed_proposal` failing after the Enter test).

Each test names the mutation it was checked against.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn_ui import ledger, routes
from self_learn_ui.models import CliRead
from self_learn_ui.proposals import ProposalSlot

from test_proposals import HX, _occupy, _seed, make_client


@pytest.fixture
def reads_seen(monkeypatch):
    """Every lesson read (`ledger._read`): its name, and whether it ran on
    a running event loop (True: it blocked the loop)."""
    seen: list[tuple[str, bool]] = []
    real = ledger._read  # noqa: SLF001

    def wrapper(home, read, args=None, **transport):
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        seen.append((read, on_loop))
        return real(home, read, args, **transport)

    monkeypatch.setattr(ledger, "_read", wrapper)
    return seen


@pytest.fixture
def reads_fail(monkeypatch):
    """Every lesson read fails, as with a listener that answers `failed`
    and no command to fall back to."""
    def failed(home, read, args=None):
        return CliRead(data=None, error="the read failed: OSError: gone")

    monkeypatch.setattr(ledger, "_read", failed)


# ------------------------------------------------- MINOR-3: never act on a guess


def test_a_pane_proposal_is_not_confirmed_when_the_lesson_cannot_be_read(tmp_path, reads_fail):
    """The moved-bucket guard must not fail open. Mutation: treat a failed
    read as "not located" (fall through) -> the verb runs, red; clear the
    slot -> red."""
    sb, (rec,) = _seed(tmp_path)
    c, runner, manager = make_client(sb)
    prop = _occupy(manager, rec, verb="reject")
    manager.proposal_slot.arm(rec.id)
    resp = c.post("/proposal/confirm", data={"record_id": rec.id, "kind": "detail", "nonce": prop.nonce},
                  headers=HX)
    assert resp.status_code == 200
    assert "the ledger could not be read just now" in resp.text and "nothing was done" in resp.text
    assert runner.calls == []
    current = manager.proposal_slot.current
    assert current is not None and current.nonce == prop.nonce  # kept, words and all


def test_a_pane_proposal_is_not_armed_or_discarded_when_the_lesson_cannot_be_read(tmp_path, reads_fail):
    """Mutation: take the failed read as "resolved elsewhere" -> the
    proposal is discarded with a false reason, red."""
    sb, (rec,) = _seed(tmp_path)
    c, _runner, manager = make_client(sb)
    prop = _occupy(manager, rec)
    resp = c.post("/proposal/arm", data={"record_id": rec.id, "kind": "detail", "nonce": prop.nonce},
                  headers=HX)
    assert "resolved elsewhere" not in resp.text
    assert "could not be read" in resp.text
    current = manager.proposal_slot.current
    assert current is not None and current.nonce == prop.nonce and not current.armed


def test_the_stale_proposal_sweep_keeps_the_proposal_when_it_cannot_read(tmp_path, monkeypatch):
    """Mutation: clear on a failed read -> red. Positive control: a lesson
    that reads as resolved is cleared."""
    sb, (rec,) = _seed(tmp_path)
    _c, _runner, manager = make_client(sb)
    _occupy(manager, rec)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pane_manager=manager, env=SimpleNamespace(self_learn_home=sb.ledger))))
    monkeypatch.setattr(ledger, "_read", lambda *a, **k: CliRead(data=None, error="gone"))
    asyncio.run(routes._sweep_stale_proposal(request))  # type: ignore[arg-type]
    assert manager.proposal_slot.current is not None
    monkeypatch.setattr(ledger, "_read", lambda *a, **k: CliRead(data={rec.id: None}))
    asyncio.run(routes._sweep_stale_proposal(request))  # type: ignore[arg-type]
    assert manager.proposal_slot.current is None  # control: a lesson no bucket holds clears


def test_the_sweep_reads_off_the_loop_and_clears_on_it(tmp_path, monkeypatch):
    """gate 7 N-4: only the read runs on a worker thread; the slot is
    looked at and cleared on the event loop (it has no lock). Mutations:
    run the whole sweep on a thread -> the clear happens off the loop,
    red; read on the loop -> red."""
    import threading

    sb, (rec,) = _seed(tmp_path)
    _c, _runner, manager = make_client(sb)
    _occupy(manager, rec)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pane_manager=manager, env=SimpleNamespace(self_learn_home=sb.ledger))))
    threads: dict[str, int] = {}
    monkeypatch.setattr(ledger, "_read", lambda *a, **k: threads.setdefault("read", threading.get_ident())
                        and CliRead(data={rec.id: None}))
    slot = manager.proposal_slot
    real_clear = slot.clear_if_current
    monkeypatch.setattr(slot, "clear_if_current",
                        lambda nonce: threads.setdefault("clear", threading.get_ident()) and real_clear(nonce))

    async def sweep():
        threads["loop"] = threading.get_ident()
        await routes._sweep_stale_proposal(request)  # type: ignore[arg-type]

    asyncio.run(sweep())
    assert slot.current is None  # control: the clear happened
    assert threads["read"] != threads["loop"] and threads["clear"] == threads["loop"]


def test_an_approval_is_refused_when_its_contradicts_offer_cannot_be_read(tmp_path, reads_fail):
    """Going ahead would silently drop the Y-8 offer. Mutation: read a
    failed read as "no contradicts" -> the route runs, red."""
    sb, (rec,) = _seed(tmp_path)
    c, runner, _manager = make_client(sb)
    resp = c.post(f"/record/{rec.id}/action/confirm", data={"verb": "route", "dest": "skill-md"},
                  headers=HX)
    assert resp.status_code == 200
    assert "Not approved" in resp.text and "could not be read" in resp.text
    assert runner.calls == []


def test_a_verb_that_ran_is_not_reported_as_a_clear_bucket_when_the_read_after_fails(
    tmp_path, monkeypatch
):
    """After the verb the read is a new fact; when it fails the redirect
    goes to the lesson itself, never "bucket clear". Mutation: treat it as
    no next lesson -> the bucket-clear notice, red."""
    sb, (rec,) = _seed(tmp_path)
    c, runner, _manager = make_client(sb)
    monkeypatch.setattr(ledger, "_read", lambda *a, **k: CliRead(data=None, error="gone"))
    resp = c.post(f"/record/{rec.id}/action/confirm", data={"verb": "followup-done"}, headers=HX)
    assert runner.calls  # control: the verb ran
    assert resp.headers.get("HX-Redirect") == f"/record/{rec.id}"


def test_a_lesson_list_that_could_not_be_read_after_a_verb_is_not_a_clear_bucket(tmp_path, monkeypatch):
    """gate 7 N-2: the read after the verb worked but the service could
    not read the lesson list (`queue_error`): the redirect, and
    `next_record_url`, go to the lesson itself, never "bucket clear".
    Mutation: ignore `queue_error` -> the bucket-clear notice, red.
    Control: with the list read and nothing waiting, it IS bucket clear."""
    sb, (rec,) = _seed(tmp_path)
    c, runner, _manager = make_client(sb)
    real = ledger._read  # noqa: SLF001
    where = real(sb.ledger, "locate", {"record_id": rec.id}).data
    answer: dict = {"location": where, "queue_error": "the lesson list could not be read: OSError: busy"}

    def read(home, name, args=None):
        return CliRead(data={rec.id: answer}) if name == "lessons" else real(home, name, args)

    monkeypatch.setattr(ledger, "_read", read)
    resp = c.post(f"/record/{rec.id}/action/confirm", data={"verb": "followup-done"}, headers=HX)
    assert runner.calls  # control: the verb ran
    assert resp.headers.get("HX-Redirect") == f"/record/{rec.id}"
    assert routes.next_record_url(sb.ledger, "skill", "s", rec.id) == f"/record/{rec.id}"
    answer.pop("queue_error")
    answer["next_id"] = None
    assert routes.next_record_url(sb.ledger, "skill", "s", rec.id) == f"/?notice={routes.NOTICE_BUCKET_CLEAR}"
    resp = c.post(f"/record/{rec.id}/action/confirm", data={"verb": "followup-done"}, headers=HX)
    assert resp.headers.get("HX-Redirect") == f"/?notice={routes.NOTICE_BUCKET_CLEAR}"


@pytest.mark.parametrize("path", ["/bucket/skill/s?queue=1", "/cluster/skill/s/merge-aa000001"])
def test_a_bucket_that_cannot_be_read_is_neither_missing_nor_empty(tmp_path, reads_fail, path):
    """Mutation: redirect to "not found" or render "nothing waiting" for a
    failed read -> red."""
    sb, _records = _seed(tmp_path)
    c, _runner, _manager = make_client(sb)
    resp = c.get(path, follow_redirects=False)
    assert resp.status_code == 503
    assert "could not be read" in resp.text
    assert "Nothing is waiting" not in resp.text


@pytest.mark.parametrize("path, data, target", [
    ("/record/{id}/action/arm", {"verb": "reject"}, "action-bar-{id}"),
    ("/record/{id}/action/disarm", {"kind": "detail", "dest": "skill-md"}, "action-bar-{id}"),
    ("/record/{id}/action/cycle-destination", {"dest": "skill-md"}, "action-bar-{id}"),
    ("/record/{id}/action/commit-drift/arm", {"kind": "detail", "dest": "skill-md"}, "action-bar-{id}"),
    ("/record/{id}/action/commit-drift/disarm", {"kind": "detail", "dest": "skill-md"}, "action-bar-{id}"),
    ("/bucket/project/some-app/host-add/arm", {}, "host-add-bar"),
    ("/bucket/project/some-app/host-add/disarm", {}, "host-add-bar"),
    ("/bucket/project/some-app/host-add/confirm", {"mode": "plain"}, "host-add-bar"),
])
def test_an_htmx_action_that_cannot_read_shows_it_in_its_own_bar(
    tmp_path, monkeypatch, reads_fail, path, data, target
):
    """gate 7 N-6: an htmx action whose read fails before it does anything
    answers 200 with its own element replaced by a bar that says the
    ledger could not be read and nothing was done (a 503 would swap
    nothing, and the keypress would look ignored). Mutations: answer 503
    for htmx actions too -> red; drop the target id -> the swap has no
    element, red. Control: the same request naming no target element is
    the 503 page (a POST without `HX-Request` is refused by the
    middleware before any handler)."""
    sb, (rec,) = _seed(tmp_path)
    c, runner, _manager = make_client(sb)
    monkeypatch.setattr(ledger, "commit_drift_dry_run",
                        lambda *a, **k: CliRead(data={"repo": "r", "files": ["f"]}))
    url, element = path.format(id=rec.id), target.format(id=rec.id)
    resp = c.post(url, data=data, headers={**HX, "HX-Target": element})
    assert resp.status_code == 200
    assert f'id="{element}"' in resp.text
    assert "could not be read" in resp.text and "nothing was done" in resp.text
    assert 'role="alert"' in resp.text
    assert runner.calls == []
    plain = c.post(url, data=data, headers=HX)
    assert plain.status_code == 503 and "could not be read" in plain.text  # control


def test_the_archive_says_unavailable_when_the_bucket_cannot_be_read(tmp_path, monkeypatch):
    """`bucket_later`: a failed bucket read is the archive's "unavailable"
    leg, never an empty archive. Mutation: swallow the failure -> red."""
    sb, _records = _seed(tmp_path)
    c, _runner, _manager = make_client(sb)
    monkeypatch.setattr(ledger, "report", lambda home, **kw: CliRead(data={"routed_live": []}))
    monkeypatch.setattr(ledger, "_read", lambda *a, **k: CliRead(data=None, error="the read failed: gone"))
    resp = c.get("/bucket/skill/s/later")
    assert resp.status_code == 200
    assert "unavailable" in resp.text.lower()


# --------------------------------------- MAJOR-2: one read per action, off the loop


@pytest.mark.parametrize("verb, data, expected", [
    # route: the contradicts read before the verb, one after.
    ("route", {"dest": "skill-md"}, ["lessons", "lessons"]),
    # reject: nothing to read before; one after.
    ("reject", {"note": "n"}, ["lessons"]),
])
def test_an_approval_reads_the_lesson_once_before_and_once_after(tmp_path, reads_seen, verb, data, expected):
    """Mutation: read scope/topic, location and the next pick separately
    after the verb -> more reads, red; read on the event loop -> red."""
    sb, (rec,) = _seed(tmp_path)
    c, runner, _manager = make_client(sb)
    resp = c.post(f"/record/{rec.id}/action/confirm", data={"verb": verb, **data}, headers=HX)
    assert resp.status_code == 200 and runner.calls  # control: the verb ran
    assert [name for name, _ in reads_seen] == expected
    assert not any(on_loop for _, on_loop in reads_seen)


def test_a_failed_approval_reads_once_to_redraw_the_bar(tmp_path, reads_seen):
    """Mutation: read scope and topic separately from the corrected dest
    -> two reads, red."""
    from self_learn_ui.runner import FakeRunner, RunResult

    sb, (rec,) = _seed(tmp_path)
    runner = FakeRunner(RunResult(1, stderr="refused"))
    c, _runner, _manager = make_client(sb, runner=runner)
    resp = c.post(f"/record/{rec.id}/action/confirm", data={"verb": "reject"}, headers=HX)
    assert "refused" in resp.text
    assert [name for name, _ in reads_seen] == ["lessons"]
    assert not any(on_loop for _, on_loop in reads_seen)


@pytest.mark.parametrize("path, data", [
    ("action/disarm", {"kind": "detail", "dest": "skill-md"}),
    ("action/cycle-destination", {"dest": "skill-md"}),
])
def test_a_bar_redraw_reads_the_lesson_once(tmp_path, reads_seen, path, data):
    """Mutation: `_scope_corrected_dest` reading on its own beside
    `_scope_and_topic` -> two reads, red."""
    sb, (rec,) = _seed(tmp_path)
    c, _runner, _manager = make_client(sb)
    assert c.post(f"/record/{rec.id}/{path}", data=data, headers=HX).status_code == 200
    assert [name for name, _ in reads_seen] == ["lessons"]


def test_a_pane_proposal_confirm_reads_once_before_and_once_after_off_the_loop(tmp_path, reads_seen):
    """Mutation: locate, then read the contradicts, then locate again and
    pick the next and read scope/topic -> five reads, red; on the loop ->
    red."""
    sb, (rec,) = _seed(tmp_path)
    c, runner, manager = make_client(sb)
    prop = _occupy(manager, rec, verb="route")
    manager.proposal_slot.arm(rec.id)
    resp = c.post("/proposal/confirm", data={"record_id": rec.id, "kind": "detail", "nonce": prop.nonce},
                  headers=HX)
    assert resp.status_code == 200 and runner.calls  # control: the verb ran
    assert [name for name, _ in reads_seen] == ["lessons", "lessons"]
    assert not any(on_loop for _, on_loop in reads_seen)


def test_the_bucket_page_and_its_slow_section_read_the_bucket_once_each(tmp_path, reads_seen, monkeypatch):
    """Mutation: read the bucket, then the list, then the lessons ->
    more reads, red."""
    sb, _records = _seed(tmp_path)
    c, _runner, _manager = make_client(sb)
    assert c.get("/bucket/skill/s?queue=1").status_code == 200
    assert [name for name, _ in reads_seen] == ["bucket"]
    reads_seen.clear()
    monkeypatch.setattr(ledger, "report", lambda home, **kw: CliRead(data={"routed_live": []}))
    assert c.get("/bucket/skill/s/later").status_code == 200
    assert [name for name, _ in reads_seen] == ["status", "bucket"]


# ------------------------------------------- the confirm clears only its own


def test_clear_if_current_clears_only_the_named_proposal(tmp_path):
    """Mutation: clear whatever is current -> red."""
    sb, (rec,) = _seed(tmp_path)
    _c, _runner, manager = make_client(sb)
    slot: ProposalSlot = manager.proposal_slot
    first = _occupy(manager, rec)
    slot.clear()
    second = _occupy(manager, rec)
    assert slot.clear_if_current(first.nonce) is False
    assert slot.current is second
    assert slot.clear_if_current(second.nonce) is True and slot.current is None


def test_a_proposal_offered_while_a_confirm_reads_is_neither_run_nor_cleared(tmp_path, monkeypatch):
    """The handler lets go of the event loop to read. A proposal dismissed
    and offered again meanwhile (a new nonce) is not the one the person
    confirmed: nothing runs and the new one stays. Mutations: clear the
    slot whatever it holds -> the new proposal is wiped (what made
    `test_other_key_disarms_armed_proposal` fail after the Enter test),
    red; skip the re-check after the read -> the verb runs, red."""
    sb, (rec,) = _seed(tmp_path)
    c, runner, manager = make_client(sb)
    first = _occupy(manager, rec, verb="reject")
    manager.proposal_slot.arm(rec.id)
    replacement: list = []
    real = ledger._read  # noqa: SLF001

    def read_then_swap(home, read, args=None):
        if not replacement:
            manager.proposal_slot.clear()
            replacement.append(_occupy(manager, rec, verb="defer", until="2026-09-01"))
        return real(home, read, args)

    monkeypatch.setattr(ledger, "_read", read_then_swap)
    c.post("/proposal/confirm", data={"record_id": rec.id, "kind": "detail", "nonce": first.nonce},
           headers=HX)
    assert replacement  # control: the swap happened during the read
    assert runner.calls == []
    assert manager.proposal_slot.current is replacement[0]


def test_reads_wait_for_no_one_on_the_event_loop_during_a_confirm(tmp_path, reads_seen):
    """Positive control for the off-loop checks above: a read made from a
    coroutine on the loop is seen as such."""
    async def on_loop():
        return ledger._read(Path(tmp_path), "buckets")  # noqa: SLF001

    asyncio.run(on_loop())
    assert reads_seen == [("buckets", True)]
