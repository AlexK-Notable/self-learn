"""One tool-free answer. No credentials in process-wide changes, errors or journals."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import ask, attention_packet, gitops, invocation, settings
from ..invocation import failure_class
from ..portrait.call import CallFailed, model
from ..primitives import chrono, fsops, locks
from . import billing
from .store import cache_dir

__all__ = ["answer", "Answer", "CallFailed"]

DOCTRINE_ARG_MAX = 16_000


@dataclass(frozen=True)
class Answer:
    text: str
    model: str
    cost_usd: float | None
    duration_secs: float
    usage: dict | None = None
    estimated_usd: float | None = None


def _journal(home, row):
    path = cache_dir(home) / "journal.jsonl"
    with locks.open_lock(path, purpose="private") as fh, locks.acquire(fh.fileno(), path=path, wait=5):
        fh.seek(0, os.SEEK_END)
        fh.write((json.dumps(row) + "\n").encode())


def _doctrine_file(work: Path, doctrine: str) -> Path:
    """One file for the same words, so calls beside each other share it."""
    path = work / f"doctrine-{hashlib.sha256(doctrine.encode()).hexdigest()[:24]}.md"
    if not path.exists():
        for old in work.glob("doctrine-*.md"):
            if time.time() - old.stat().st_mtime > 86400:
                old.unlink(missing_ok=True)
        fsops.private_write(path, doctrine)
    return path


def answer(home: Path, *, name: str, doctrine: str, prompt: str, job: str, by_hand: bool = False) -> Answer:
    """*by_hand*: a person started this run, so a key Anthropic refused
    earlier this month may be tried once more."""
    if locks.held_here(gitops.commit_lock_path(home)):
        raise RuntimeError("a model call must not hold the ledger lock")
    from ..invocation_sdk import lifecycle

    if job not in ("reader", "checker", "search"):
        raise CallFailed("Unknown job.", environment=True)
    route = billing.route(home, job)
    chosen = model(home, "occasions")
    timeout = settings.resolve_float(home, "occasions.timeout_secs")
    work = cache_dir(home) / "work"
    fsops.ensure_private_parent(work.parent)
    fsops.ensure_private_parent(work)
    # A long one does not fit on a command line (128 KiB for one argument on
    # Linux, less on Windows), which is how the SDK would hand it over.
    shared = _doctrine_file(work, doctrine) if len(doctrine.encode()) > DOCTRINE_ARG_MAX else None
    sidecar = "occasions-" + hashlib.sha256(name.encode()).hexdigest()[:24]
    spec = invocation.SessionSpec(
        surface="ask", prompt=prompt, cwd=work, timeout=timeout,
        containment=invocation.containment_for(
            "ask", allowed_tools="", read_roots=(str(work),), read_denied=ask.read_denied(home),
            read_denied_names=attention_packet.SECRET_DENY.names,
        ),
        log=lambda _line: None, ledger_home=home, max_turns=1,
        doctrine=None if shared else doctrine, append_system_prompt_file=shared,
        extra_env=invocation.NO_AUTO_MEMORY_ENV, model=chosen, transcript_group="occasions",
        sidecar_key=sidecar, skip_orphan_sweep=True, exclude_dynamic_sections=True,
    )
    started, now = time.monotonic(), datetime.now(timezone.utc)
    ok, sent, cost, usage, estimate = False, False, None, None, None
    try:
        token = billing.reserve(home, job, chosen, len(doctrine) + len(prompt), now, by_hand=by_hand)
        route, spec = token.route, replace(spec, model=token.model, billing_token=token)
        lifecycle.sweep_orphan("ask", sidecar, spec.log)
        sent = True
        outcome: Any = ask.summary_session(spec)
        cost, usage = getattr(outcome, "cost_usd", None), getattr(outcome, "usage", None)
        sent = outcome.failure not in ("not-found", "unavailable")  # else no session was started
        detail = str(outcome.detail or "")
        if route == "api" and not outcome.ok and failure_class.is_spend_refusal(detail):
            raise CallFailed(billing.note_provider_limit(home, token, datetime.now(timezone.utc)), environment=True)
        if outcome.ok or route != "api":
            estimate = billing.settle(home, token, usage, now, reported_usd=cost)
        elif not sent or failure_class.refused_status(outcome):
            estimate = billing.release(home, token)  # nothing was asked, or the API turned the call away
        if not outcome.ok:
            if outcome.failure == "timeout":
                raise CallFailed(f"The model did not answer within {timeout:g} seconds.")
            if route == "api" and failure_class.is_refused_call(outcome):
                raise CallFailed(billing.refused_words(detail), environment=True)
            kind = failure_class.outcome_class(outcome)
            raise CallFailed("The model could not answer.", environment=kind == "environment",
                             transient=kind == "transient")
        text = str(outcome.stdout or "").strip()
        if not text:
            raise CallFailed("The model answered with nothing.")
        ok = True
    except Exception as exc:
        # Transport exceptions may contain credentials or request text.
        failed = exc if isinstance(exc, CallFailed) else CallFailed("Could not run the model session.", environment=True)
        failed.sent, failed.usage, failed.cost_usd = sent, usage, estimate if cost is None else cost
        raise failed from None
    finally:
        seconds = round(time.monotonic() - started, 3)
        try:
            _journal(home, dict(at=chrono.now_iso(), name=name, job=job, model=chosen, route=route, ok=ok,
                                usage=usage, estimated_usd=estimate, cost_usd=cost, duration_secs=seconds))
        except OSError:
            logging.getLogger(__name__).warning("Could not write the occasions call journal.")
    return Answer(text, chosen, cost, seconds, usage, estimate)
