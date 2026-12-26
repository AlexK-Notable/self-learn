"""app.py — the FastAPI app factory (10 §3 U3). Verifies the wiring: the
security middleware is installed, static files are mounted (with CSP),
autoescape is on, and SSE frames escape adversarial content (the SSE half
of the render-path security matrix — the page half lives in
test_routes.py)."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from starlette.testclient import TestClient

from self_learn_ui.app import create_app
from self_learn_ui.env import load_env
from self_learn_ui.middleware import CSP_HEADER_VALUE, TOKEN_COOKIE_NAME
from self_learn_ui.runner import FakeRunner
from self_learn_ui.sse import envelope_banner

from support import make_env

TOKEN = "test-token"


def make_client(sb):
    env = load_env(sb.env)
    app = create_app(env=env, token=TOKEN, runner=FakeRunner(), start_watcher=False)
    c = TestClient(app, base_url="http://127.0.0.1:7357")
    c.cookies.set(TOKEN_COOKIE_NAME, TOKEN)
    return c, app


class TestCreateApp:
    def test_security_middleware_rejects_unauthenticated(self, tmp_path: Path) -> None:
        sb = make_env(tmp_path)
        env = load_env(sb.env)
        app = create_app(env=env, token=TOKEN, runner=FakeRunner(), start_watcher=False)
        c = TestClient(app, base_url="http://127.0.0.1:7357")
        r = c.get("/")
        assert r.status_code == 403

    def test_authenticated_request_succeeds(self, tmp_path: Path) -> None:
        sb = make_env(tmp_path)
        c, _app = make_client(sb)
        r = c.get("/")
        assert r.status_code == 200

    def test_csp_header_on_every_response(self, tmp_path: Path) -> None:
        sb = make_env(tmp_path)
        c, _app = make_client(sb)
        for path in ("/", "/report", "/static/style.css"):
            r = c.get(path)
            assert r.headers["content-security-policy"] == CSP_HEADER_VALUE

    def test_static_files_mounted(self, tmp_path: Path) -> None:
        sb = make_env(tmp_path)
        c, _app = make_client(sb)
        for name in ("style.css", "astra.css", "theme.js", "app.js", "htmx-2.0.9.min.js", "pygments.css"):
            r = c.get(f"/static/{name}")
            assert r.status_code == 200, name

    def test_default_runner_is_the_real_serialized_runner(self, tmp_path: Path) -> None:
        # U4 note: this assertion was updated from U3's seam-stub
        # expectation (a stub as the default) to U4's pinned
        # replacement (10 §3 task U4: "wire the real runner as the
        # default" in app.py) — U4's task brief names app.py as its own
        # file and this is the one test in this file that directly
        # encodes the stub default it was tasked with retiring. Every
        # other test in this file (and in test_routes.py) is unaffected:
        # they all pass `runner=FakeRunner()` explicitly, which still
        # overrides this default exactly as before.
        sb = make_env(tmp_path)
        env = load_env(sb.env)
        app = create_app(env=env, token=TOKEN, start_watcher=False)
        from self_learn_ui.runner import RealRunner

        assert isinstance(app.state.runner, RealRunner)

    def test_wrong_port_in_env_changes_host_allowlist(self, tmp_path: Path) -> None:
        sb = make_env(tmp_path)
        env = load_env({**sb.env, "SELF_LEARN_UI_PORT": "9999"})
        app = create_app(env=env, token=TOKEN, runner=FakeRunner(), start_watcher=False)
        c = TestClient(app, base_url="http://127.0.0.1:7357")  # wrong port for this app
        c.cookies.set(TOKEN_COOKIE_NAME, TOKEN)
        r = c.get("/")
        assert r.status_code == 403


class TestSSEEscaping:
    async def test_pane_block_style_envelope_with_script_payload_stays_escaped(
        self, tmp_path: Path
    ) -> None:
        """The SSE half of W-1's escaping pin: ANY html rendered into an
        SSE frame must go through the same html=False markdown renderer
        as the page. This exercises the actual wire format via
        AppEventHub + rendering.render_markdown, the same pipeline a
        future U6 pane_block frame would use."""
        from self_learn_ui.rendering import render_markdown
        from self_learn_ui.sse import format_sse

        payload = render_markdown("<script>alert(1)</script>")
        frame = format_sse({"type": "pane_block", "html": payload})
        assert "<script>alert(1)</script>" not in frame
        decoded = json.loads(frame[len("data: ") : -2])
        assert "<script>" not in decoded["html"]


def test_foundation_front_doors_render_each_section(tmp_path, monkeypatch):
    from self_learn_ui import ledger

    from test_decisions import DecisionReads, event
    from test_library_browse import project_read
    calls = []
    def library(home, *, scope="user", name="user", **parts):
        if parts.get("overview"):
            return project_read(scope, name)
        calls.append((scope, name))
        return dict(project_read(scope, name), rows=[], matching=0)
    decisions = DecisionReads()
    decisions.rows = [dict(event("decided.notice", "Keep the sample rule", 1), item_id="decision-one")]
    monkeypatch.setattr(ledger, "library", library)
    monkeypatch.setattr(ledger, "decisions", decisions.decisions)
    monkeypatch.setattr(ledger, "weekly_archive", lambda home, **kwargs: {"rows": [{"date":"2026-11-29"}]})
    for name in ("status", "status_fast", "report", "mine_status"):
        monkeypatch.setattr(ledger, name, lambda home, **kw: ledger.CliRead(data={}))
    for name in ("settings", "list_items"):
        monkeypatch.setattr(ledger, name, lambda home, **kw: ledger.CliRead(data=[]))
    monkeypatch.setattr(ledger, "host_state", lambda home: ledger.HostState(ok=True))
    monkeypatch.setattr(ledger, "user_model", lambda home: {"state": "empty"})
    monkeypatch.setattr(ledger, "user_findings", lambda home, **kw: {"state": "waiting"})
    client, app = make_client(make_env(tmp_path))

    async def deny_write(argv):
        raise AssertionError(f"Page GET invoked a verb: {argv}")

    monkeypatch.setattr(app.state.runner, "run", deny_write)
    pages = [("/", "Today"), ("/inbox", "Inbox"), ("/decisions", "Decisions"),
             ("/lessons", "Lessons"), ("/weekly-reports", "Weekly reports"),
             ("/report", "Health"), ("/you", "You"), ("/settings", "Settings")]
    # Inbox's full workspace read has its own fixture suite. The shell's
    # navigation works on a ledger whose most urgent item is already decided.
    for path, label in pages:
        if path == "/inbox":
            with monkeypatch.context() as patch:
                patch.setattr(ledger, "attention", lambda home: ledger.CliRead(data={"counts": {"needs_you": 0}, "items": []}))
                response = client.get(path)
        else:
            response = client.get(path)
        assert response.status_code == 200, path
        nav = response.text.split('aria-label="Pages">')[1].split("</nav>")[0]
        assert re.findall(r'<a[^>]*href="([^"]+)"', nav) == [p for p, _ in pages]
        expected = "Inbox (0)" if path == "/inbox" else label
        assert f'href="{path}" aria-current="page">{expected}</a>' in nav
        assert nav.count('aria-current="page"') == 1
        if path == "/lessons":
            assert "No lessons match this selection." in response.text
            assert calls == [("user", "user")]
        elif path == "/decisions":
            assert 'href="/inbox/decision-one"' in response.text
            assert "Keep the sample rule" in response.text
        elif path == "/weekly-reports":
            assert 'href="/overseer-report/2026-11-29"' in response.text


def test_unread_directories_offer_retry(tmp_path, monkeypatch):
    from self_learn_ui import ledger

    client, _ = make_client(make_env(tmp_path))
    def refuse(message):
        def reader(home, **kwargs):
            raise ledger.ReadFailed(message)
        return reader
    monkeypatch.setattr(ledger, "weekly_archive", refuse("The report could not be read"))
    monkeypatch.setattr(ledger, "decisions", refuse("Read refused"))
    for path, message in (("/decisions", "Read refused"), ("/weekly-reports", "The report could not be read")):
        result = client.get(path)
        assert result.status_code == 503
        assert 'role="alert"' in result.text and message in result.text
        assert f'<a href="{path}">Try again</a>' in result.text


def test_host_add_rechecks_adapter_before_running(tmp_path, monkeypatch):
    from self_learn_ui import ledger

    client, app = make_client(make_env(tmp_path))
    sample = str(tmp_path / "sample")
    info = {"path": sample, "default_mode": "git", "registered": False, "needs_init": True}
    calls = []
    def read(home, scope, name):
        calls.append((scope, name))
        return info
    monkeypatch.setattr(ledger, "host_add_info", read)
    uri = "/bucket/project/example/host-add"
    headers = {"HX-Request": "true", "HX-Target": "host-add-bar"}
    armed = client.post(uri + "/arm", headers=headers)
    assert armed.status_code == 200 and 'name="init_disclosed"' in armed.text
    info["registered"] = True
    refused = client.post(uri + "/confirm", data={"init_disclosed": "1"}, headers=headers)
    assert refused.status_code == 200 and 'id="host-add-bar"' in refused.text
    assert "already registered" in refused.text and 'href="/bucket/project/example"' in refused.text
    assert calls == [("project", "example")] * 2
    assert app.state.runner.calls == []


def test_failed_global_read_keeps_library_and_retry(tmp_path, monkeypatch):
    from self_learn_ui import ledger

    def unavailable(home, scope, name, **parts):
        assert (scope, name) == ("user", "user")
        raise ledger.ReadFailed("The host is busy")

    monkeypatch.setattr(ledger, "library", unavailable)
    client, _ = make_client(make_env(tmp_path))
    page = client.get("/lessons")
    assert page.status_code == 503
    assert 'href="/lessons" aria-current="page">Lessons</a>' in page.text
    assert 'href="/lessons">Try again</a>' in page.text and 'The host is busy' in page.text
    assert 'Your global place has no lessons yet.' not in page.text


def test_detail_and_dated_reader_select_their_parent(tmp_path, monkeypatch):
    from self_learn_ui import ledger
    from support import make_behavior, seed_record

    sb = make_env(tmp_path)
    rec = make_behavior(scope="skill:s")
    seed_record(sb.ledger, rec)
    example = ledger.record_page(sb.ledger, rec.id)
    monkeypatch.setattr(ledger, "record_page", lambda home, record_id: example)
    client, _ = make_client(sb)
    detail = client.get(f"/record/{rec.id}")
    assert detail.status_code == 200
    assert 'data-lesson-title' in detail.text and '<h1 class="resolved-title">' in detail.text
    assert 'href="/lessons" aria-current="page">Lessons</a>' in detail.text
    assert 'data-key-action="up" href="/bucket/skill/s"' in detail.text
    monkeypatch.setattr(ledger, "weekly_report", lambda home, date=None, **parts: ledger.WeeklyReport(
        None, "no such report", ()))
    report = client.get("/overseer-report/2026-11-29")
    assert report.status_code == 404 and "no such report" in report.text
    assert 'href="/weekly-reports" aria-current="page">Weekly reports</a>' in report.text


def test_legacy_archive_distinguishes_absence_from_unreadable_text(tmp_path, monkeypatch):
    from self_learn_ui import ledger

    client, _ = make_client(make_env(tmp_path))
    def older_host(home, **kwargs):
        raise ledger.ReadFailed("no read named weekly-archive")
    monkeypatch.setattr(ledger, "weekly_archive", older_host)
    for message, status in (("no weekly report has been written yet", 200),
                            ("the report could not be read: damaged text", 503)):
        monkeypatch.setattr(ledger, "weekly_report", lambda home: ledger.WeeklyReport(
            None, message, ("2026-11-22",), read=True))
        page = client.get("/weekly-reports")
        assert page.status_code == status and message in page.text
        assert 'href="/overseer-report/2026-11-22"' in page.text
        assert ('href="/weekly-reports">Try again</a>' in page.text) == (status == 503)


def test_decisions_requires_a_successfully_read_list(tmp_path, monkeypatch):
    from self_learn_ui import ledger

    client, _ = make_client(make_env(tmp_path))
    from test_decisions import DecisionReads
    reader = DecisionReads()
    reader.rows = []
    monkeypatch.setattr(ledger, "decisions", reader.decisions)
    page = client.get("/decisions")
    assert page.status_code == 200 and "There are no decisions in this date range." in page.text
    reader.fail_page = True
    page = client.get("/decisions")
    assert page.status_code == 503 and "sample read failed" in page.text


# Public routes shipped before the seven-destination UI. Count actual
# registrations because an OpenAPI document coalesces duplicate methods.
LEGACY_ROUTES = """
GET /
GET /bucket/{scope}/{name}
GET /bucket/{scope}/{name}/later
GET /bucket/{scope}/{name}/pane/panel
GET /bucket/{scope}/{name}/pane/view
GET /cluster/{scope}/{name}/{cluster_id}
GET /events
GET /header/jobs
GET /home/needs-you
GET /inbox
GET /inbox/case/{case_id}
GET /inbox/count
GET /inbox/list
GET /inbox/{item_id}
GET /inbox/{item_id}/change
GET /inbox/{item_id}/conversation
GET /inbox/{item_id}/evidence
GET /inbox/{item_id}/workspace
GET /overseer-report
GET /overseer-report/{date}
GET /record/{record_id}
GET /record/{record_id}/pane/panel
GET /record/{record_id}/pane/view
GET /report
GET /report/body
GET /settings
GET /summary/{kind}/{ref}
POST /bucket/{scope}/{name}/host-add/arm
POST /bucket/{scope}/{name}/host-add/confirm
POST /bucket/{scope}/{name}/host-add/disarm
POST /bucket/{scope}/{name}/pane/close
POST /bucket/{scope}/{name}/pane/interrupt
POST /bucket/{scope}/{name}/pane/resume
POST /bucket/{scope}/{name}/pane/retry
POST /bucket/{scope}/{name}/pane/send
POST /bucket/{scope}/{name}/pane/start
POST /bucket/{scope}/{name}/retire-bulk
POST /inbox/seen-all
POST /inbox/{item_id}/answer
POST /inbox/{item_id}/ask
POST /inbox/{item_id}/ask/stop
POST /inbox/{item_id}/check-login
POST /inbox/{item_id}/feedback
POST /inbox/{item_id}/fix
POST /inbox/{item_id}/provenance
POST /inbox/{item_id}/run
POST /inbox/{item_id}/seen
POST /inbox/{item_id}/stop
POST /inbox/{item_id}/undo
POST /mine/near-miss/promote
POST /mine/run
POST /navigate
POST /proposal/arm
POST /proposal/confirm
POST /proposal/disarm
POST /proposal/dismiss
POST /record/{record_id}/action/arm
POST /record/{record_id}/action/commit-drift/arm
POST /record/{record_id}/action/commit-drift/confirm
POST /record/{record_id}/action/commit-drift/disarm
POST /record/{record_id}/action/confirm
POST /record/{record_id}/action/cycle-destination
POST /record/{record_id}/action/disarm
POST /record/{record_id}/pane/close
POST /record/{record_id}/pane/interrupt
POST /record/{record_id}/pane/resume
POST /record/{record_id}/pane/retry
POST /record/{record_id}/pane/send
POST /record/{record_id}/pane/start
POST /settings/set
POST /summary/{kind}/{ref}
POST /summary/{kind}/{ref}/stop
POST /worker/kick
""".strip().splitlines()


def test_every_legacy_route_is_registered_once(tmp_path):
    from collections import Counter
    from fastapi.routing import _iter_routes_with_context
    from test_routes import make_client
    from support import make_env

    client, _ = make_client(make_env(tmp_path))
    counts = Counter(
        f"{method} {getattr(context or route, 'path', '')}"
        for route, context in _iter_routes_with_context(client.app.routes)
        for method in getattr(context or route, "methods", ())
    )
    assert {pair: counts[pair] for pair in LEGACY_ROUTES} == dict.fromkeys(LEGACY_ROUTES, 1)
