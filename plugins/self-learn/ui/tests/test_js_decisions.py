"""Exercise Decisions navigation and HTMX with the real ASGI routes."""
from urllib.parse import urlsplit

import pytest

from conftest import _browser_or_sentinel
from test_decisions import LAST_CASE, LAST_LINK, RUN, RUN_KIND, YESTERDAY, decision_client

expect = pytest.importorskip("playwright.sync_api").expect
pytestmark = pytest.mark.js
ORIGIN = "http://decisions.example.invalid"


@pytest.fixture
def browser(_browser_gate):
    yield from _browser_or_sentinel(_browser_gate)


@pytest.fixture
def page(browser, decision_client):
    client, _, _ = decision_client
    context = browser.new_context(viewport={"width": 1024, "height": 768})

    def render(route):
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.path == "/events":
            route.abort()
            return
        headers = {key: value for key, value in request.headers.items() if key != "host"}
        if "origin" in headers:
            headers["origin"] = str(client.base_url)
        response = client.request(request.method, parsed.path + ("?" + parsed.query if parsed.query else ""),
                                  headers=headers, content=request.post_data, follow_redirects=False)
        route.fulfill(status=response.status_code, content_type=response.headers.get("content-type"),
                      body=response.content)

    context.route(ORIGIN + "/**", render)
    try:
        yield context.new_page()
    finally:
        context.close()


def test_nested_why_pages_by_eight_and_keeps_focus(page):
    page.goto(ORIGIN + "/decisions")
    # A visible group must already be wired when the first Why receives Enter.
    page.evaluate("htmx.config.defaultSettleDelay = 1000")
    run = page.locator(f"#run-{RUN}")
    run.locator("summary").first.press("Enter")
    expect(run.get_by_role("heading", name="Decisions 1–8 of 73")).to_be_visible()
    expect(run.locator(".decision-case")).to_have_count(8)
    first = run.locator(".decision-case").first
    first.get_by_text("Why?", exact=True).press("Enter")
    expect(first.locator("[data-run-case]")).to_contain_text("The paper proof agrees.")
    expect(first.locator("[data-run-case]")).to_contain_text("Refused by the ledger")
    missing = run.locator(".decision-case").nth(1)
    missing.get_by_text("Why?", exact=True).click()
    expect(missing.locator("[data-run-case-error]")).to_be_visible()

    run.get_by_role("link", name="Next eight").click()
    heading = run.get_by_role("heading", name="Decisions 9–16 of 73")
    expect(heading).to_be_focused()
    expect(run.locator(".decision-case")).to_have_count(8)
    run.get_by_role("link", name="Previous eight").click()
    expect(run.get_by_role("heading", name="Decisions 1–8 of 73")).to_be_focused()


def test_permalink_unfolds_case_and_back_restores_filter_on_phone(page):
    page.set_viewport_size({"width": 390, "height": 768})
    page.goto(ORIGIN + f"/decisions?day={YESTERDAY}")
    page.locator("#decision-kind").select_option("weekly-report")
    page.wait_for_url(lambda url: "kind=weekly-report" in url, wait_until="domcontentloaded")
    expect(page.get_by_role("link", name="Sunday paper proof")).to_be_visible()
    prior = page.url
    page.goto(ORIGIN + LAST_LINK)
    expect(page.locator("#decision-kind")).to_have_value(RUN_KIND)
    expect(page.locator(f"#case-{LAST_CASE} [data-run-case]")).to_be_in_viewport()
    expect(page.get_by_role("heading", name="Decisions 73–73 of 73")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") == 390
    page.go_back()
    assert page.url == prior
    expect(page.locator("#decision-kind")).to_have_value("weekly-report")
    expect(page.get_by_role("link", name="Sunday paper proof")).to_be_visible()


def test_seen_receipt_delegates_the_exact_verb(page, decision_client):
    _, reads, runner = decision_client
    page.goto(ORIGIN + "/decisions")
    row = page.locator('[data-decision-kind-row="decided.hook-activated"]')
    expect(row.get_by_text("Unseen")).to_be_visible()
    # The next read sees the new persisted state; the fake runner supplies
    # only the acknowledged verb result.
    reads.rows[1]["seen"] = True
    row.get_by_role("button", name="Mark seen").click()
    expect(page.get_by_text("Decision marked seen.", exact=True)).to_be_visible()
    expect(row.get_by_role("link", name="Enabled the sample hook")).to_be_visible()
    expect(row.get_by_text("Unseen")).to_have_count(0)
    assert runner.calls == [["attention", "seen", reads.rows[1]["item_id"]]]
