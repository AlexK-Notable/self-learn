"""Tests the title fragment through the normal app and verb boundary."""

from types import SimpleNamespace

import pytest
from fastapi import Request
from starlette.testclient import TestClient

from self_learn_ui import ledger, title_routes
from self_learn_ui.app import create_app
from self_learn_ui.env import load_env
from self_learn_ui.runner import FakeRunner, RunResult
from support import make_env

ID = "lrn-eeee0001"
URL = f"/record/{ID}/title"
TOKEN = "test-title-token"
HEADERS = {"HX-Request": "true"}


def record(title="Keep the original recording", revision=1, origin="model"):
    return SimpleNamespace(record=SimpleNamespace(id=ID, display_title=title,
                                                  title_revision=revision, title_origin=origin))


def client(tmp_path, runner):
    app = create_app(env=load_env({**make_env(tmp_path).env, "SELF_LEARN_UI_PORT": "7434"}), token=TOKEN, runner=runner, start_watcher=False)
    # The foundation registers this at integration. Mount the production router
    # explicitly while this lane is isolated.
    if not any(getattr(route, "path", None) == "/record/{record_id}/title" for route in app.routes):
        app.include_router(title_routes.router)

    @app.get("/title-probe")
    async def title_probe(request: Request):
        current = await title_routes._current(request, ID)
        return title_routes._render(request, current)

    test = TestClient(app, base_url="http://127.0.0.1:7434")
    test.cookies.set("slu_token", TOKEN)
    return test


def post(test, title="Keep the `raw.wav` recording", revision=1):
    return test.post(URL, data={"title": title, "expected_revision": revision}, headers=HEADERS)


def test_title_get_uses_read_and_renders_the_scope_without_writing(tmp_path, monkeypatch):
    calls = []

    def only_read(home, rid, *, queue):
        calls.append((rid, queue))
        return record("Before editing the recording", 0, "fallback")

    class NoWrites:
        async def run(self, argv):
            raise AssertionError(f"GET ran a verb: {argv}")

    monkeypatch.setattr(ledger, "record_page", only_read)
    response = client(tmp_path, NoWrites()).get("/title-probe")
    assert response.status_code == 200
    assert 'id="lesson-title-lrn-eeee0001"' in response.text
    assert "Before editing the recording" in response.text and "Original wording" in response.text
    assert f'hx-post="{URL}"' in response.text and 'name="expected_revision" value="0"' in response.text
    assert calls == [(ID, False)]


def test_save_uses_confirmed_receipt_and_escapes_literal_code(tmp_path, monkeypatch):
    title = "Keep the `<raw.wav>` recording"
    runner = FakeRunner()
    argv = ["title", "rename", ID, "--expected-revision", "1", "--json", "--", title]
    runner.queue_result(RunResult(0, evidence={"id": ID, "title": title, "origin": "owner", "revision": 2}))
    monkeypatch.setattr(ledger, "record_page", lambda *a, **k: record())
    response = post(client(tmp_path, runner), title)
    assert response.status_code == 200 and runner.calls == [argv]
    assert 'id="lesson-title-lrn-eeee0001"' in response.text
    assert "Title saved." in response.text and "<code>&lt;raw.wav&gt;</code>" in response.text
    assert 'name="expected_revision" value="2"' in response.text
    assert "[data-lesson-title]" in response.text


def test_stale_frame_returns_current_title_and_draft_with_zero_verb_calls(tmp_path, monkeypatch):
    runner = FakeRunner()
    monkeypatch.setattr(ledger, "record_page", lambda *a, **k: record("Save the studio original", 2, "owner"))
    response = post(client(tmp_path, runner))
    assert response.status_code == 200 and runner.calls == []
    assert "Save the studio original" in response.text and "The title changed" in response.text
    assert 'name="expected_revision" value="2"' in response.text
    assert 'value="Keep the `raw.wav` recording"' in response.text


def test_old_listener_or_failed_read_preserves_draft_without_writing(tmp_path, monkeypatch):
    runner = FakeRunner()
    test = client(tmp_path, runner)
    for unavailable in (None, SimpleNamespace(record=SimpleNamespace(id=ID))):
        monkeypatch.setattr(ledger, "record_page", lambda *a, **k: unavailable)
        response = post(test)
        assert response.status_code == 200 and runner.calls == []
        assert 'id="lesson-title-lrn-eeee0001"' in response.text
        assert "could not be read" in response.text and "Your draft" in response.text
        assert 'value="Keep the `raw.wav` recording"' in response.text
        assert 'name="expected_revision"' not in response.text


def test_refused_save_reads_back_once_and_keeps_draft(tmp_path, monkeypatch):
    runner = FakeRunner(default=RunResult(6, stderr="internal failure"))
    reads = iter([record(), record("Keep the station backup", 2, "owner")])
    monkeypatch.setattr(ledger, "record_page", lambda *a, **k: next(reads))
    response = post(client(tmp_path, runner))
    assert len(runner.calls) == 1 and response.status_code == 200
    assert "The title changed" in response.text and "Keep the station backup" in response.text
    assert 'value="Keep the `raw.wav` recording"' in response.text


def test_a_lost_reply_keeps_committed_receipt(tmp_path, monkeypatch):
    runner = FakeRunner(default=RunResult(1))
    reads = iter([record(), record("Keep the `raw.wav` recording", 2, "owner")])
    monkeypatch.setattr(ledger, "record_page", lambda *a, **k: next(reads))
    response = post(client(tmp_path, runner))
    assert len(runner.calls) == 1 and response.status_code == 200
    assert "Title saved." in response.text and "<code>raw.wav</code>" in response.text


def test_unfinished_commit_never_claims_a_receipt(tmp_path, monkeypatch):
    runner = FakeRunner(default=RunResult(7))
    monkeypatch.setattr(ledger, "record_page", lambda *a, **k: record())
    response = post(client(tmp_path, runner))
    assert response.status_code == 200 and len(runner.calls) == 1
    assert "could not finish" in response.text and "Keep the original recording" in response.text
    assert 'value="Keep the `raw.wav` recording"' in response.text
    assert "Title saved." not in response.text


@pytest.fixture
def title_browser(_browser_gate):
    from conftest import _browser_or_sentinel

    yield from _browser_or_sentinel(_browser_gate)


def test_keyboard_edit_cancel_and_submit_through_htmx(tmp_path, monkeypatch, title_browser):
    from playwright.sync_api import expect

    title = "Keep the `raw.wav` recording"
    runner = FakeRunner(default=RunResult(0, evidence={"id": ID, "title": title, "origin": "owner", "revision": 2}))
    monkeypatch.setattr(ledger, "record_page", lambda *a, **k: record())
    test = client(tmp_path, runner)
    fragment = test.get("/title-probe")
    assert fragment.status_code == 200 and "Keep the original recording" in fragment.text
    html = (
        '<!doctype html><meta name="htmx-config" content=\'{"includeIndicatorStyles":false}\'>'
        '<script src="/static/htmx-2.0.9.min.js" defer></script>'
        '<script src="/static/lesson-title.js" defer></script>'
        + fragment.text
    )
    page = title_browser.new_page()

    def serve_test_app(route):
        from urllib.parse import urlsplit

        request = route.request
        path = urlsplit(request.url).path
        if path == "/browser-probe":
            route.fulfill(status=200, content_type="text/html", body=html)
            return
        response = test.request(request.method, path, headers=request.headers, content=request.post_data)
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

    page.route("http://127.0.0.1:7434/**", serve_test_app)
    page.goto("http://127.0.0.1:7434/browser-probe")
    edit = page.get_by_role("button", name="Edit title")
    field = page.get_by_label("Short title")
    edit.focus()
    edit.press("Enter")
    expect(field).to_be_focused()
    field.fill("Discard this draft")
    field.press("Escape")
    expect(edit).to_be_focused()
    assert runner.calls == []
    edit.click()
    expect(field).to_have_value("Keep the original recording")
    field.fill(title)
    field.press("Enter")
    expect(page.get_by_role("status")).to_have_text("Title saved.")
    expect(page.locator("[data-lesson-title] h1 code")).to_have_text("raw.wav")
    expect(edit).to_be_focused()
    assert len(runner.calls) == 1
