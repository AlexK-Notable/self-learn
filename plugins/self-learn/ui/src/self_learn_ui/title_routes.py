"""Title edit fragments. Reads and writes go through the ledger and verb clients."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from . import ledger

router = APIRouter()
_ID = re.compile(r"lrn-[0-9a-f]{8}")
_ORIGINS = ("fallback", "model", "owner")


async def _current(request: Request, record_id: str) -> dict[str, Any] | None:
    page = await run_in_threadpool(
        ledger.record_page, request.app.state.env.self_learn_home, record_id, queue=False,
    )
    record = page.record if page else None
    if record is None or record.id != record_id:
        return None
    # An old listener can omit every title field. Only revision zero
    # explicitly supplied by the host identifies a legacy record.
    revision = getattr(record, "title_revision", None)
    origin = getattr(record, "title_origin", None)
    title = getattr(record, "display_title", None)
    if type(revision) is not int or origin not in _ORIGINS or not isinstance(title, str):
        return None
    return {"id": record_id, "title": title, "revision": revision, "origin": origin}


def _render(request: Request, state: dict[str, Any], *, draft: str | None = None,
            error: str = "", receipt: str = "") -> HTMLResponse:
    # htmx swaps this same fragment for a refusal, preserving the editor.
    return request.app.state.templates.TemplateResponse(
        request, "partials/lesson_title.html",
        {"lesson_title": state, "title_draft": draft, "title_error": error, "title_receipt": receipt},
    )


@router.post("/record/{record_id}/title", response_class=HTMLResponse)
async def rename_title(request: Request, record_id: str,
                       expected_revision: int = Form(...), title: str = Form(...)) -> HTMLResponse:
    if not _ID.fullmatch(record_id):
        return HTMLResponse("Invalid lesson ID.", status_code=404)
    unavailable = {"id": record_id, "title": "", "revision": None, "origin": "fallback"}
    try:
        current = await _current(request, record_id)
    except ledger.ReadFailed:
        current = None
    if current is None:
        return _render(request, unavailable, draft=title,
                       error="The current title could not be read. Reload the lesson before saving.")
    draft = title.strip()
    if current["revision"] != expected_revision:
        if (current["revision"] == expected_revision + 1
                and current["origin"] == "owner" and current["title"] == draft):
            return _render(request, current, receipt="Title saved.")
        return _render(request, current, draft=title, error="The title changed. Review it before saving.")
    if not draft or len(title) > 160 or not title.isprintable() or expected_revision < 0:
        return _render(request, current, draft=title, error="Enter a title on one line, up to 160 characters.")

    result = await request.app.state.runner.run([
        "title", "rename", record_id, "--expected-revision", str(expected_revision),
        "--json", "--", draft,
    ])
    saved = result.evidence
    if (result.ok and isinstance(saved, dict) and saved.get("id") == record_id
            and saved.get("title") == draft and saved.get("origin") == "owner"
            and type(saved.get("revision")) is int and saved["revision"] in (expected_revision, expected_revision + 1)):
        return _render(request, saved, receipt="Title saved.")

    if result.exit_code == 7:  # the CLI's ledger recovery exit
        return _render(request, current, draft=title,
                       error="The ledger could not finish the title update. Run self-learn reconcile, then reload.")

    # The write may have landed with a lost receipt or raced a different
    # writer. Read back once and retain the draft if it is still unresolved.
    try:
        latest = await _current(request, record_id)
    except ledger.ReadFailed:
        latest = None
    if latest and latest["origin"] == "owner" and latest["title"] == draft:
        return _render(request, latest, receipt="Title saved.")
    if latest and latest["revision"] != expected_revision:
        return _render(request, latest, draft=title, error="The title changed. Review it before saving.")
    if result.ok or latest is None:
        return _render(request, latest or unavailable, draft=title,
                       error="The save could not be verified. Reload the lesson before saving again.")
    # CLI refusal messages can contain paths or inputs. This small set
    # covers validation feedback callers can correct directly.
    reason = result.stderr.strip().removeprefix("self-learn title: ")
    if reason not in ("Use one pair of backticks around each literal.", "The title matched the secret scan."):
        reason = "The title could not be saved. Try again."
    return _render(request, latest, draft=title, error=reason)
