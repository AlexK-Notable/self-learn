"""One tool-free answer. No credentials in process-wide changes, errors or journals."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from .. import ask, attention_packet, brief_file, gitops, invocation, settings
from ..accounts import route
from ..accounts.route import Answer
from ..portrait.call import CallFailed, model
from ..primitives import chrono, fsops, locks
from ..usage import tag
from .store import cache_dir

__all__ = ["answer", "Answer", "CallFailed"]

DOCTRINE_ARG_MAX = brief_file.ARG_MAX


def _journal(home, row):
    path = cache_dir(home) / "journal.jsonl"
    with locks.open_lock(path, purpose="private") as fh, locks.acquire(fh.fileno(), path=path, wait=5):
        fh.seek(0, os.SEEK_END)
        fh.write((json.dumps(row) + "\n").encode())


def answer(home: Path, *, name: str, doctrine: str, prompt: str, job: str, by_hand: bool = False,
           cache_prefix: str | None = None) -> Answer:
    """*by_hand*: a person started this run, so a key Anthropic refused
    earlier this month may be tried once more."""
    if locks.held_here(gitops.commit_lock_path(home)):
        raise RuntimeError("a model call must not hold the ledger lock")
    if job not in ("reader", "checker", "search", "judge", "questions"):
        raise CallFailed("Unknown job.", environment=True)
    chosen = model(home, "occasions")
    timeout = settings.resolve_float(home, "occasions.timeout_secs")
    work = cache_dir(home) / "work"
    fsops.ensure_private_parent(work.parent)
    fsops.ensure_private_parent(work)
    sidecar = "occasions-" + hashlib.sha256(name.encode()).hexdigest()[:24]
    spec = invocation.SessionSpec(
        surface="ask", prompt=prompt, cwd=work, timeout=timeout,
        containment=invocation.containment_for(
            "ask", allowed_tools="", read_roots=(str(work),), read_denied=ask.read_denied(home),
            read_denied_names=attention_packet.SECRET_DENY.names,
        ),
        log=lambda _line: None, ledger_home=home, max_turns=1,
        doctrine=doctrine,
        extra_env=invocation.NO_AUTO_MEMORY_ENV, model=chosen, transcript_group="occasions",
        sidecar_key=sidecar, skip_orphan_sweep=True, exclude_dynamic_sections=True,
        # The step names stay written out inside this call: a test reads them from here.
        usage=tag({"reader": "occasions.read", "checker": "occasions.check", "search": "occasions.search",
                   "judge": "occasions.judge", "questions": "occasions.questions"}[job]),
    )
    started = time.monotonic()
    result = None
    try:
        result = route.answer(home, route.Ask.session(
            spec, by_hand=by_hand, cache_prefix=cache_prefix, brief_limit=DOCTRINE_ARG_MAX,
            now=lambda: datetime.now(timezone.utc)))
        return result
    except Exception as exc:
        result = exc
        raise
    finally:
        account = getattr(result, "account", "plan")
        paid = "api" if account == "anthropic-key" else "subscription" if account == "plan" else account
        try:
            _journal(home, dict(at=chrono.now_iso(), name=name, job=job, model=getattr(result, "model", chosen),
                                route=paid, account=account, ok=isinstance(result, Answer),
                                usage=getattr(result, "usage", None), estimated_usd=getattr(result, "estimated_usd", None),
                                cost_usd=getattr(result, "cost_usd", None), duration_secs=round(time.monotonic()-started,3)))
        except OSError:
            logging.getLogger(__name__).warning("Could not write the occasions call journal.")
