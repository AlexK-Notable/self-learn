"""The dated reader and Inbox submit the same guarded answer through the real routes."""

from __future__ import annotations

import json

import pytest

from self_learn_ui import ledger
from self_learn_ui.runner import RunResult
from test_inbox import HX, ID_OO7, OO7, OO7_PACKET, Reads, _doc, make_client
from test_js_inbox import browser, page, server  # noqa: F401 -- real browser fixtures


def question(item=OO7):
    return {"subject_id": item["subject"], "item_id": item["id"], "report_id": "2026-10-25",
            "prompt": item["title"], "kind": item["kind"], "state": "open", "revision": 0,
            "options": [{**o, "note_required": o.get("note") == "required"} for o in item["options"]],
            "question_version": "a" * 64, "can_change": False, "receipt": None}


def payload(q, **extra):
    return {"instance_id": "qa-first", "subject_id": q["subject_id"], "report_id": q["report_id"],
            "expected_revision": str(q["revision"]), "question_version": q["question_version"],
            "submission_token": "example-submission-one", **extra}


RECEIPT = {"answer_ref": "choice-example", "revision": 1, "option_id": "opt-no",
           "option_label": "Keep the manual note", "exact_text": "Until the second run.",
           "at": "2026-10-26T14:05:00Z", "origin": "typed", "recorded_as": "as your words",
           "effect": "decline"}


def test_legacy_queue_title_and_missing_read_are_distinct(tmp_path, monkeypatch):
    titled = dict(OO7, display_title="Keep the sample copy")
    reads = Reads(_doc(titled), {ID_OO7: OO7_PACKET})
    client, runner, *_ = make_client(tmp_path, monkeypatch, reads)
    async def refuse_write(argv):
        pytest.fail(f"Opening Inbox invoked a verb: {argv[:2]}")
    monkeypatch.setattr(runner, "run", refuse_write)
    page = client.get("/inbox").text
    assert "Keep the sample copy" in page and OO7_PACKET["question"] in page
    assert "data-packet-fold" in page and "data-conversation-fold" in page
    assert "data-agent-drawer" in page and "data-confirm-choice" in page
    reads.doc = _doc(OO7)
    assert OO7["title"] in client.get("/inbox/list").text
    reads.doc = {}
    failed = client.get("/inbox").text
    assert "data-reader-error" in failed and "data-inbox-empty" not in failed
    assert runner.calls == []


@pytest.mark.parametrize("patch", [{"expected_revision": "9"}, {"question_version": "b" * 64},
                                   {"subject_id": "other"}, {"submission_token": ""}])
def test_stale_or_unbound_frame_preserves_words_without_running(tmp_path, monkeypatch, patch):
    q = question()
    reads = Reads(_doc({**OO7, "report_question": q}))
    client, runner, *_ = make_client(tmp_path, monkeypatch, reads)
    response = client.post(f"/inbox/{ID_OO7}/answer", headers=HX,
                           data=payload(q, text="Keep my draft", **patch))
    assert 'id="qa-first"' in response.text and "out of date" in response.text
    assert "Keep my draft" in response.text and runner.calls == []


def test_guarded_choice_receipt_survives_failed_refresh(tmp_path, monkeypatch):
    q = question()
    reads = Reads(_doc({**OO7, "report_question": q}))
    client, runner, *_ = make_client(tmp_path, monkeypatch, reads)
    runner.queue_result(RunResult(0, stdout=json.dumps({"state": "answered", "receipt": RECEIPT,
                                                         "recorded_as": RECEIPT["recorded_as"]})))
    original = ledger.inbox_item

    def read(home, item_id, **parts):
        if runner.calls:
            raise ledger.ReadFailed("invented read failure")
        return original(home, item_id, **parts)

    monkeypatch.setattr(ledger, "inbox_item", read)
    body = client.post(f"/inbox/{ID_OO7}/answer", headers=HX,
                       data=payload(q, option="opt-no", text=RECEIPT["exact_text"])).text
    assert 'id="qa-first"' in body and RECEIPT["exact_text"] in body
    assert "Revision 1" in body and "as your words" in body and "Reload" in body
    assert len(runner.calls) == 1 and "--text-file" in runner.calls[0]
    assert runner.calls[0][-7:] == ["--expected-revision", "0", "--question-version", "a"*64,
                                    "--submission-token", "example-submission-one", "--json"]
    assert "hx-swap-oob" not in body and 'type="submit"' not in body


def test_new_reader_field_and_answered_permalink(tmp_path, monkeypatch):
    q = dict(question(), state="answered", receipt=RECEIPT, revision=1, can_change=True)
    reads = Reads(_doc())
    client, runner, *_ = make_client(tmp_path, monkeypatch, reads)
    original = ledger.inbox_item
    monkeypatch.setattr(ledger.InboxItem, "report_question", None, raising=False)
    monkeypatch.setattr(reads, "answered", lambda *a, **kw: OO7)

    def read(home, item_id, *, report_question=False, **parts):
        assert report_question
        data = original(home, item_id, **parts)
        object.__setattr__(data, "report_question", q)
        return data

    monkeypatch.setattr(ledger, "inbox_item", read)
    body = client.get(f"/inbox/{ID_OO7}").text
    assert "Revision 1" in body and RECEIPT["exact_text"] in body and "Change my answer" in body
    assert f'/overseer-report/{q["report_id"]}#question-{q["subject_id"]}' in body
    changed = client.get(f"/inbox/{ID_OO7}/change?instance_id=qa-first&report_id={q['report_id']}").text
    assert 'id="qa-first"' in changed and 'name="expected_revision" value="1"' in changed
    assert runner.calls == []


def test_two_report_forms_submit_independently_and_share_inbox_receipt(page, server, monkeypatch):
    from test_js_inbox import OO7 as first, HOST as other, _doc as listing

    second = {**other, "options": [], "title": "Which sample should be kept?"}
    q1, q2 = question(first), question(second)
    template = server.app.state.templates.env.from_string(
        '{% extends "base.html" %}{% block page_kind %}weekly{% endblock %}'
        '{% block extra_scripts %}<script src="/static/question-answer.js" defer></script>{% endblock %}'
        '{% block content %}{% from "partials/question_answer.html" import question_answer %}'
        '{{ question_answer(a,"qa-choice") }}{{ question_answer(b,"qa-text") }}{% endblock %}')
    server.state.doc = listing({**first, "report_question": q1}, {**second, "report_question": q2})
    page.route("**/example-reader", lambda route: route.fulfill(body=template.render(a=q1,b=q2),
                                                              content_type="text/html"))
    page.goto(server.base_url + "/example-reader")
    choice = page.locator("#qa-choice")
    typed = page.locator("#qa-text")
    assert choice.get_by_text("Confirm answer", exact=True).is_disabled()
    assert page.evaluate("new Set([...document.querySelectorAll('[id]')].map(e=>e.id)).size === document.querySelectorAll('[id]').length")
    typed.locator("textarea").fill("Keep my second draft")
    choice.locator("textarea").fill(RECEIPT["exact_text"])
    from playwright.sync_api import expect
    expect(choice.locator("[data-provenance-line]")).to_contain_text("as your words")
    choice.locator('input[value="opt-no"]').check()
    assert not server.runner.calls and choice.get_by_text("Confirm answer", exact=True).is_enabled()
    server.runner.queue_result(RunResult(0, stdout=json.dumps({"state":"answered", "receipt":RECEIPT})))
    original = ledger.inbox_item

    amended = {**RECEIPT, "revision": 2, "option_id": None, "option_label": None,
               "exact_text": "Use the earlier trial.", "origin": "typed", "effect": "other"}
    def current(home, item_id, **parts):
        submissions = [argv for argv in server.runner.calls if argv[:2] == ["attention", "answer"]]
        if submissions:
            receipt = RECEIPT if len(submissions) == 1 else amended
            q1.update(state="answered", can_change=True, receipt=receipt, revision=receipt["revision"])
        return original(home, item_id, **parts)

    monkeypatch.setattr(ledger, "inbox_item", current)
    choice.get_by_text("Confirm answer", exact=True).click()
    choice.locator("[data-change-answer]").wait_for()
    assert typed.locator("textarea").input_value() == "Keep my second draft"
    assert choice.get_by_text("Revision 1", exact=False).is_visible()
    assert server.runner.calls[0][:5] == ["attention", "answer", first["id"], "--option", "opt-no"]
    page.goto(server.base_url + f'/inbox/{first["id"]}')
    assert page.locator("#ws-answer [data-recorded]").get_by_text(RECEIPT["exact_text"]).is_visible()
    page.locator("#ws-answer [data-change-answer]").click()
    assert page.locator('#ws-answer input[name="expected_revision"]').input_value() == "1"
    # Send an amendment from Inbox and open the same report again.
    server.runner.queue_result(RunResult(0, stdout=json.dumps({"state":"answered", "receipt":amended})))
    page.locator("#ws-answer textarea").fill(amended["exact_text"])
    page.locator("#ws-answer [data-send-reply]").click()
    page.locator("#ws-answer [data-change-answer]").wait_for()
    page.goto(server.base_url + "/example-reader")
    assert choice.locator("[data-recorded]").get_by_text(amended["exact_text"]).is_visible()
    assert "Revision 2" in choice.inner_text() and typed.locator("textarea").is_visible()
    argv = server.runner.calls[-1]
    assert "--text-file" in argv and "--option" not in argv
    assert argv[argv.index("--expected-revision")+1] == "1"



def test_older_answered_ask_reopens_with_its_actual_choice_and_time(tmp_path, monkeypatch):
    answered = dict(OO7, state="answered")
    reads = Reads(_doc(), rows={ID_OO7: [{"t": 1, "kind": "reply", "role": "user",
                  "origin": "clicked", "option": "opt-no", "at": "2026-10-26T14:05:00Z"}]})
    monkeypatch.setattr(reads, "answered", lambda *a, **kw: answered)
    client, runner, *_ = make_client(tmp_path, monkeypatch, reads)
    body = client.get(f"/inbox/{ID_OO7}").text
    assert body.count('id="ws-meanwhile"') == 1 and '<div id="ws-meanwhile" hidden>' in body
    receipt = body.split("data-recorded data-answer-closed")[1].split("</div>")[0]
    assert "No, keep the manual note" in receipt and "as your choice" in receipt
    assert 'datetime="2026-10-26T14:05:00Z"' in receipt and "Change my answer" in receipt
    assert "data-confirm-choice" not in body and runner.calls == []


def test_unread_before_scoped_post_refuses_in_its_own_region(tmp_path, monkeypatch):
    q = question()
    reads = Reads(_doc({**OO7, "report_question": q}))
    client, runner, *_ = make_client(tmp_path, monkeypatch, reads)
    def unread(*args, **kw):
        raise ledger.ReadFailed("invented read failure")
    monkeypatch.setattr(ledger, "inbox_item", unread)
    body = client.post(f"/inbox/{ID_OO7}/answer", headers=HX, data=payload(q, text="My draft")).text
    assert 'id="qa-first"' in body and "nothing was done" in body and "My draft" in body
    assert "hx-post" not in body and runner.calls == []


def test_nightly_summary_uses_host_state_and_keeps_the_legacy_fragment(tmp_path, monkeypatch):
    from test_inbox_humane import RUN_ID, RUN_ITEM, RUN_PACKET

    reads = Reads(_doc(RUN_ITEM), {RUN_ID: RUN_PACKET})
    client, runner, *_ = make_client(tmp_path, monkeypatch, reads)
    monkeypatch.delattr(ledger, "summary_state", raising=False)
    legacy = client.get(f"/inbox/{RUN_ID}").text
    assert 'data-in-short="lazy"' in legacy and f'hx-get="/summary/inbox-item/{RUN_ID}"' in legacy
    calls = []
    def state(home, kind, ref, *, packet):
        calls.append((kind, ref, packet["run"]))
        return {"availability": "available", "counted": "Three samples checked.",
                "summary": {"text": "One was kept.", "created_at": "2026-10-26T14:05:00Z"}}
    monkeypatch.setattr(ledger, "summary_state", state, raising=False)
    body = client.get(f"/inbox/{RUN_ID}").text
    assert "Three samples checked." in body and "One was kept." in body
    assert calls == [("inbox-item", RUN_ID, RUN_PACKET["run"])] and runner.calls == []


def test_plan_and_file_lines_render_inside_independent_disclosures(tmp_path, monkeypatch):
    packet = {**OO7_PACKET, "evidence": [{"kind": "file", "path": "sample.txt",
                                         "excerpt": "first\n\n<last>"}]}
    client, *_ = make_client(tmp_path, monkeypatch, Reads(_doc(OO7), {ID_OO7: packet}, rows={
        ID_OO7: [{"role":"agent", "kind":"answer", "text":"Line one.\nLine two."},
                 {"role":"user", "redacted":"private", "text":"Hidden source"}]}))
    body = client.get(f"/inbox/{ID_OO7}").text
    evidence = body.split("data-packet-fold>", 1)[1].split('data-conversation-fold', 1)[0]
    assert '<ol class="evidence-lines"><li>first</li><li> </li><li>&lt;last&gt;</li></ol>' in evidence
    assert 'role="region" aria-label="Evidence and plan"' in evidence
    assert "Numbered source" in body and "<li>Line one.</li><li>Line two.</li>" in body
    assert "[redacted: private]" in body and "Hidden source" not in body
    assert body.index("data-packet-fold") < body.index("data-conversation-fold") < body.index("data-agent-drawer")


def test_required_note_and_disabled_bound_choice_stay_local(tmp_path, monkeypatch):
    q = question()
    q["options"][0]["disabled"] = "Already running"
    client, runner, *_ = make_client(tmp_path, monkeypatch, Reads(_doc({**OO7, "report_question": q})))
    url = f"/inbox/{ID_OO7}/answer"
    missing = client.post(url, headers=HX, data=payload(q, option="opt-yes-conditions")).text
    assert 'id="qa-first"' in missing and "needs a note" in missing
    disabled = client.post(url, headers=HX, data=payload(q, option="opt-yes")).text
    assert 'id="qa-first"' in disabled and "no longer offers" in disabled
    assert runner.calls == []


def test_approval_keeps_guards_across_arming(tmp_path, monkeypatch):
    q = question()
    client, runner, *_ = make_client(tmp_path, monkeypatch, Reads(_doc({**OO7, "report_question": q})))
    url = f"/inbox/{ID_OO7}/answer"
    data = payload(q, option="opt-yes", text="Use the sample.")
    armed = client.post(url, headers=HX, data=data).text
    assert 'id="qa-first"' in armed and "data-armed-cancel" in armed and "data-confirm-armed" in armed
    assert 'name="submission_token" value="example-submission-one"' in armed and runner.calls == []
    client.post(url, headers=HX, data={**data, "confirm": "1"})
    assert runner.calls[0][:5] == ["attention", "answer", ID_OO7, "--option", "opt-yes"]
    assert "--confirm" in runner.calls[0] and runner.calls[0][-2] == "example-submission-one"


def test_older_listener_can_still_serve_inbox_without_question_projection(tmp_path, monkeypatch):
    reads = Reads(_doc(OO7), {ID_OO7: OO7_PACKET})
    client, runner, *_ = make_client(tmp_path, monkeypatch, reads)
    original = ledger.inbox_item
    calls = []
    def old_listener(home, item_id, **parts):
        calls.append(parts)
        if parts.get("report_question"):
            raise ledger.ReadFailed("unknown argument report_question")
        return original(home, item_id, **parts)
    monkeypatch.setattr(ledger.InboxItem, "report_question", None, raising=False)
    monkeypatch.setattr(ledger, "inbox_item", old_listener)
    body = client.get(f"/inbox/{ID_OO7}").text
    assert 'id="ws-question"' in body and "data-confirm-choice" in body
    assert [c.get("report_question") for c in calls] == [True, None]
    refused = client.post(f"/inbox/{ID_OO7}/answer", data=payload(question(), option="opt-no"),
                          headers=HX).text
    assert "could not be verified" in refused and runner.calls == []
