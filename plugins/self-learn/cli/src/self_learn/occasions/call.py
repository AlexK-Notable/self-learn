"""One tool-free answer. No credentials in process-wide changes, errors or journals."""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import ask, attention_packet, brief_file, gitops, invocation, settings
from ..invocation import failure_class
from ..portrait.call import CallFailed, model
from ..primitives import chrono, fsops, locks
from ..usage import record as usage_record
from ..usage import tag
from ..accounts import keys, money
from .store import cache_dir

__all__ = ["answer", "Answer", "CallFailed"]

DOCTRINE_ARG_MAX = brief_file.ARG_MAX


@dataclass(frozen=True)
class Answer:
    text: str
    model: str
    cost_usd: float | None
    duration_secs: float
    usage: dict | None = None
    estimated_usd: float | None = None
    #: Told whether the job could use it, for the usage record.
    used: Callable[[bool], None] | None = field(default=None, compare=False, repr=False)


def _journal(home, row):
    path = cache_dir(home) / "journal.jsonl"
    with locks.open_lock(path, purpose="private") as fh, locks.acquire(fh.fileno(), path=path, wait=5):
        fh.seek(0, os.SEEK_END)
        fh.write((json.dumps(row) + "\n").encode())


def answer(home: Path, *, name: str, doctrine: str, prompt: str, job: str, by_hand: bool = False) -> Answer:
    """*by_hand*: a person started this run, so a key Anthropic refused
    earlier this month may be tried once more."""
    if locks.held_here(gitops.commit_lock_path(home)):
        raise RuntimeError("a model call must not hold the ledger lock")
    from ..invocation_sdk import lifecycle

    if job not in ("reader", "checker", "search"):
        raise CallFailed("Unknown job.", environment=True)
    if keys.contains(prompt) or keys.contains(doctrine):
        failed = CallFailed("A held API key occurs in the request.")
        failed.sent = False
        raise failed
    route = money.route(home, job)
    chosen = model(home, "occasions")
    timeout = settings.resolve_float(home, "occasions.timeout_secs")
    work = cache_dir(home) / "work"
    fsops.ensure_private_parent(work.parent)
    fsops.ensure_private_parent(work)
    # A long one does not fit on a command line (128 KiB for one argument on
    # Linux, less on Windows), which is how the SDK would hand it over.
    shared = brief_file.write(work, doctrine) if len(doctrine.encode()) > DOCTRINE_ARG_MAX else None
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
        usage=tag({"reader": "occasions.read", "checker": "occasions.check", "search": "occasions.search"}[job]),
    )
    started, now = time.monotonic(), datetime.now(timezone.utc)
    token = None
    ok, asked, sent, cost, usage, estimate = False, False, False, None, None, None
    try:
        token = money.reserve(home, job, chosen, len(doctrine.encode()) + len(prompt.encode()), now,
                              by_hand=by_hand, extra_env=dict(spec.extra_env))
        route, spec = token.route, replace(spec, model=token.model, billing_token=token)
        lifecycle.sweep_orphan("ask", sidecar, spec.log)
        asked = sent = True
        outcome: Any = ask.summary_session(spec)
        cost, usage = getattr(outcome, "cost_usd", None), getattr(outcome, "usage", None)
        sent = outcome.failure not in ("not-found", "unavailable")  # else no session was started
        detail = str(outcome.detail or "")
        if route == "api" and not outcome.ok and (getattr(outcome, "spend_refusal", False)
                                                    or failure_class.is_spend_refusal(detail)):
            raise CallFailed(money.note_provider_limit(
                home, token, datetime.now(timezone.utc), refund=getattr(outcome, "first_refusal", False),
                reason="later-refusal" if getattr(outcome, "api_status", None) else "spend-without-status"), environment=True)
        if outcome.ok or route != "api":
            estimate = money.settle(home, token, usage, now, reported_usd=cost)
        elif not sent or getattr(outcome, "first_refusal", False):
            estimate = money.release(home, token)  # nothing was asked, or the API turned the call away
        else:
            money.settle(home, token, None, now, reason="uncertain-failure")
        if not outcome.ok:
            if outcome.failure == "timeout":
                raise CallFailed(f"The model did not answer within {timeout:g} seconds.")
            if route == "api" and failure_class.is_refused_call(outcome):
                raise CallFailed(money.refused_words(detail), environment=True)
            kind = failure_class.outcome_class(outcome)
            raise CallFailed("The model could not answer.", environment=kind == "environment",
                             transient=kind == "transient")
        text = keys.clean(str(outcome.stdout or "")).strip()
        if not text:
            raise CallFailed("The model answered with nothing.")
        ok = True
    except Exception as exc:
        if not asked:  # a session that was asked for says itself how it went
            usage_record.refused(spec, who="api-key" if route == "api" else None)
        if token is not None and not asked:
            money.release(home, token)
        elif token is not None and not isinstance(exc, CallFailed):
            money.settle(home, token, None, now, reason="lost")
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
    return Answer(text, chosen, cost, seconds, usage, estimate, functools.partial(usage_record.usable, home, spec.usage))
