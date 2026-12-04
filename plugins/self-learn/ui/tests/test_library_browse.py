"""The real Lessons router with bounded, read-only host projections."""
import re
from html import unescape
from types import SimpleNamespace

import pytest

from self_learn_ui import ledger
from support import make_env
from test_routes import make_client

ID = "lrn-00000001"


@pytest.fixture
def client(tmp_path, monkeypatch):
    sb = make_env(tmp_path)
    test, runner = make_client(sb)

    async def deny_write(argv):
        pytest.fail(f"GET invoked a verb: {argv}")

    monkeypatch.setattr(runner, "run", deny_write)
    return test


def place(scope, name, label, active, **extra):
    return dict(scope=scope, name=name, label=label, counts={"active": active, "pending": 2},
                folder_state="present", **extra)


def project_read(scope="user", name="user", view="place", kind=None, cursor=None, **kw):
    places = [place("user", "user", "Your instructions", 81),
              place("project", "atlas", "/example/worktrees/winter", 0,
                    full_path="/example/worktrees/winter", parent="/example/worktrees"),
              place("skill", "atlas", "Indexing", 3)]
    totals = {"active": 84, "seen": 2, "replaced": 1, "rejected": 2, "retired": 3,
              "postponed": 6, "pending": 2}
    matching = ({"user": 81, "project": 0, "skill": 3}[scope] if view == "place" else totals[view])
    if kind:
        matching = min(2, matching)
    start = 50 if cursor == "next" else 0
    rows = [dict(id=f"lrn-{i + 1:08x}", kind=kind or "surface-rule", name=name, scope=scope,
                 display_title="Keep the `<raw>` scan" if i else "Before moving the print",
                 title_origin="model" if i else "fallback", original_excerpt="Before editing…",
                 destination="claude-md:local") for i in range(start, min(start+50, matching))]
    return dict(rows=rows, places=places, totals=totals, place_count=3, matching=matching,
                next_cursor="next" if matching > start+50 else None, restarted=cursor == "changed")


def test_first_page_filters_and_generation_restart(client, monkeypatch):
    calls = []

    def read(home, **args):
        calls.append(args)
        return project_read(**args)

    monkeypatch.setattr(ledger, "library", read)
    html = client.get("/lessons").text
    assert "84 active lessons across 3 places" in html and "81 matching" in html
    assert 'href="/bucket/user/user?queue=1"' in html
    assert html.count("data-lesson-id=") == 50 and 'data-lesson-id="lrn-00000032"' in html
    assert 'title="surface-rule">A rule for one place</span>' in html
    assert 'title="Original wording"' in html and "<small>Original wording</small>" not in html and "<code>&lt;raw&gt;</code>" in html
    url = unescape(re.search(r'hx-get="([^"]+cursor=next)"', html)[1])
    headers = {"HX-Request": "true"}
    more = client.get(url, headers=headers).text
    assert more.count("data-lesson-id=") == 31
    assert 'data-lesson-id="lrn-00000033"' in more and 'data-lesson-id="lrn-00000051"' in more
    assert "Show more" not in more
    changed = client.get(url.replace("next", "changed"), headers=headers)
    assert "HX-Retarget" not in changed.headers
    assert "Your displayed lessons are still here" in changed.text and changed.text.count("data-lesson-id=") == 0
    filtered = client.get("/lessons?kind=knowledge")
    assert calls[-1]["kind"] == "knowledge" and calls[-1]["cursor"] is None
    assert "2 matching" in filtered.text and filtered.text.count("data-lesson-id=") == 2


def test_scoped_quiet_places_sort_and_history(client, monkeypatch):
    monkeypatch.setattr(ledger, "library", lambda home, **args: project_read(**args))
    empty = client.get("/bucket/project/atlas?sort=pending").text
    assert '<h2 id="library-selection">winter</h2>' in empty and "example/worktrees" in empty
    assert "<code>/example/worktrees/winter</code>" in empty and "No lessons match" in empty
    skill = client.get("/bucket/skill/atlas").text
    assert '<h2 id="library-selection">Indexing</h2>' in skill and "3 matching" in skill
    for view in ("active", "seen", "pending", "retired", "replaced", "rejected", "postponed"):
        assert f'href="/lessons?view={view}"' in skill
        selected = client.get(f"/lessons?view={view}").text
        assert f'data-focus-key="view-{view}" aria-current="page"' in selected
        assert selected.count("data-lesson-id=") == min(50, project_read(view=view)["matching"])
        if view == "seen":
            assert f'href="/#action-bar-{ID}"' in selected


def test_broken_directory_and_continuation_keep_retry_and_queue(client, monkeypatch):
    def broken(home, **args):
        raise ledger.ReadFailed("Library offline")

    monkeypatch.setattr(ledger, "library", broken)
    response = client.get("/bucket/skill/atlas?kind=knowledge")
    assert response.status_code == 503 and "Library offline" in response.text
    assert 'href="/bucket/skill/atlas?kind=knowledge"' in response.text
    assert 'href="/bucket/skill/atlas?queue=1"' in response.text and "0 matching" not in response.text
    more = client.get("/lessons?kind=knowledge&cursor=next", headers={"HX-Request": "true"})
    assert 'role="alert"' in more.text and "Retry loading more" in more.text
    assert 'hx-get="/lessons?kind=knowledge&amp;cursor=next"' in more.text


def test_wording_and_verified_record_links(client, monkeypatch):
    calls = []

    def read(home, rid, *, queue):
        calls.append((rid, queue))
        return SimpleNamespace(record=SimpleNamespace(body="## Instruction\n\nUse the `site_id` column, including zeroes."),
                               links={"placement": {"run_id": "run-1", "case_id": "case-2",
                                                    "reason_excerpt": "The daily export trims zeroes."},
                                      "rechecks": [{"date": "2026-11-22", "anchor": None},
                                                   {"date": "2026-11-29", "anchor": "column-check"}],
                                      "source_refs": [{"kind": "session", "value": "sample-session"}]})

    monkeypatch.setattr(ledger, "record_page", read)
    wording = client.get(f"/record/{ID}/wording").text
    assert "<code>site_id</code> column, including zeroes." in wording
    refs = client.get(f"/record/{ID}/references").text
    assert "The daily export trims zeroes." in refs and "sample-session" in refs
    assert "/decisions?run=run-1&amp;case=case-2#case-case-2" in refs
    assert "/overseer-report/2026-11-29#column-check" in refs
    assert refs.index("#column-check") < refs.index("Other rechecks (1)") < refs.index("Report of Sun 22 Nov")
    assert calls == [(ID, False), (ID, False)]
    monkeypatch.setattr(ledger, "record_page", lambda *a, **kw: None)
    assert "Original wording unavailable" in client.get(f"/record/{ID}/wording").text
    assert "Placement references unavailable" in client.get(f"/record/{ID}/references").text


def test_project_registration_bar_uses_selected_scope_and_eligible_folder(client, monkeypatch):
    page = project_read(scope="project", name="atlas")
    selected = page["places"][1]
    selected["registered"] = False
    monkeypatch.setattr(ledger, "library", lambda home, **kw: page)
    route = "/bucket/project/atlas"
    assert 'hx-post="/bucket/project/atlas/host-add/arm"' in client.get(route).text
    selected["folder_state"] = "missing"
    missing = client.get(route).text
    assert "Folder missing on this machine." in missing and "host-add/arm" not in missing


@pytest.mark.parametrize("status", ["pending", "routed", "rejected"])
def test_normal_record_page_uses_projected_revision_and_full_wording(client, monkeypatch, tmp_path, status):
    record = ledger.LessonView(dict(id=ID, type="behavior", status=status, source="teach",
                                    sightings=1, scope="user", title="Before editing the stock card",
                                    body="## Trigger\nBefore editing the stock card\n\n## Instruction\nPreserve line 9.",
                                    display_title="Keep the `lot` column", title_revision=3, title_origin="owner"))
    location = ledger.RecordLocation(tmp_path / "example", tmp_path, "user", "user", status != "pending")
    page = ledger.RecordPage(location, {"label": "Your instructions"}, record, None, queue=ledger.CliRead(data=[]))
    reads = []
    def read(home, rid, **kw):
        reads.append(rid)
        return page
    monkeypatch.setattr(ledger, "record_page", read)
    monkeypatch.setattr(ledger, "read_registry", lambda: [])
    html = client.get(f"/record/{ID}").text
    assert reads == [ID]
    assert "<h1" in html and "Keep the <code>lot</code> column" in html
    assert 'name="expected_revision" value="3"' in html
    assert "Before editing the stock card" in html and "Preserve line 9." in html
    assert f'data-key-action="up" href="/bucket/user/user"' in html
    from_queue = client.get(f"/record/{ID}?queue=1").text
    assert 'data-key-action="up" href="/bucket/user/user?queue=1"' in from_queue
    assert from_queue.count("<h1") == 1
    if status == "pending":
        assert 'data-key-action="route"' in html
    elif status == "routed":
        assert 'data-key-action="retire"' in html and 'data-key-action="route"' not in html
    else:
        assert '<h2>Where it lives</h2>' in html and 'data-key-action="retire"' not in html


@pytest.fixture
def browser(_browser_gate):
    from conftest import _browser_or_sentinel
    yield from _browser_or_sentinel(_browser_gate)


@pytest.mark.js
def test_keyboard_disclosure_and_append_in_a_narrow_browser(client, monkeypatch, browser):
    from urllib.parse import urlsplit
    from playwright.sync_api import expect

    calls = []
    monkeypatch.setattr(ledger, "library", lambda home, **kw: project_read(**kw))

    def read(home, rid, *, queue):
        calls.append(rid)
        return SimpleNamespace(record=SimpleNamespace(body="Preserve the complete stock card."))

    monkeypatch.setattr(ledger, "record_page", read)
    page = browser.new_page(viewport={"width": 390, "height": 844})

    def serve(route):
        url = urlsplit(route.request.url)
        if url.path in ("/events", "/inbox/count", "/header/jobs"):
            route.fulfill(status=204)
            return
        response = client.get(url.path + ("?" + url.query if url.query else ""),
                              headers={"HX-Request": route.request.headers.get("hx-request", "")})
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

    page.route("**/*", serve)
    page.goto("http://library.test/lessons")
    first = page.locator(".library-row summary").first
    assert page.locator(".library-row").count() == 50
    assert not calls and not page.locator("[data-library-directory]").evaluate("e=>e.open")
    first.focus()
    first.press("Enter")
    page.get_by_text("Preserve the complete stock card.").wait_for()
    assert calls == [ID]
    more = page.get_by_role("button", name="Show more")
    more.focus()
    more.press("Enter")
    expect(page.locator(".library-row")).to_have_count(81)
    assert page.locator(".library-row[open] .library-wording").is_visible()
    assert page.locator(".library-row").nth(50).get_attribute("data-lesson-id") == "lrn-00000033"
    assert not more.count()
    expect(page.locator(".library-row summary").nth(50)).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    page.locator("select[name=kind]").select_option("knowledge")
    page.get_by_role("button", name="Filter", exact=True).click()
    expect(page.locator(".library-row")).to_have_count(2)
    expect(page.locator(".library-filter")).to_contain_text("2 matching")
    assert "kind=knowledge" in page.url and "cursor=" not in page.url
    page.locator("[data-library-directory] > summary").click()
    page.locator("select[name=sort]").select_option("pending")
    page.locator("#library-sort").click()
    expect(page.locator(".library-place").nth(1)).to_contain_text("2 waiting")
    assert page.locator("[data-library-directory]").evaluate("e=>e.open")
    assert "sort=pending" in page.url and "kind=knowledge" in page.url
    page.close()


def test_registered_place_without_a_ledger_queue_stays_in_lessons(client, monkeypatch):
    monkeypatch.setattr(ledger, "bucket_page", lambda *args, **kw: None)
    monkeypatch.setattr(ledger, "library", lambda home, **kw: project_read(**kw))
    html = client.get("/bucket/project/atlas?queue=1").text
    assert '<h2 id="library-selection">winter</h2>' in html and "Nothing is waiting here." in html
    assert 'href="/bucket/project/atlas?queue=1"' not in html



def test_waiting_queue_keeps_homogeneous_bulk_members_scoped(client, monkeypatch, tmp_path):
    ids = ("lrn-a0000001", "lrn-a0000002")
    foreign = "lrn-b0000001"
    buckets = ledger.Bucket(tmp_path, "skill", "atlas")
    items = [{"id": rid, "has_proposal": True, "already_canon": True, "destination": "skill-md",
              "proposal_fresh": True, "title": "Keep the original"} for rid in (*ids, foreign)]
    page = ledger.BucketPage(buckets, ledger.BucketQueue(ledger.CliRead(data=items), ids,
                             {rid: {"destination": "skill-md", "already_canon": True} for rid in ids}))
    monkeypatch.setattr(ledger, "bucket_page", lambda *a, **kw: page)
    monkeypatch.setattr(ledger, "read_registry", lambda: [])
    html = client.get("/bucket/skill/atlas?queue=1").text
    bulk = re.search(r'<form hx-post="/bucket/skill/atlas/retire-bulk".*?</form>', html, re.S)
    assert bulk and "Acknowledge all as canon" in bulk[0]
    assert 'name="covered_by"' in bulk[0] and ",".join(ids) in bulk[0]
    assert foreign not in bulk[0] and 'data-key-action="retire"' not in bulk[0]
    assert 'id="bucket-later"' in html and "/bucket/skill/atlas/pane" in html


def test_place_disappearing_between_pages_navigates_out_of_the_list(client, monkeypatch):
    page = project_read()
    monkeypatch.setattr(ledger, "library", lambda home, **kw: page)
    selected = client.get("/bucket/project/atlas")
    assert 'id="library-selection">winter' in selected.text
    page["places"].pop(1)
    gone = client.get("/bucket/project/atlas?cursor=old", headers={"HX-Request": "true"})
    assert "HX-Redirect" not in gone.headers and "HX-Retarget" not in gone.headers
    assert "Your displayed lessons are still here" in gone.text and "Reload the list" in gone.text
    page["places"][0]["counts"] = {}
    broken = client.get("/lessons")
    assert broken.status_code == 503 and "A lesson place is incomplete" in broken.text
    assert "No lessons match" not in broken.text
