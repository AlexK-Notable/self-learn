"""One tool-free answer. No credentials in process-wide changes, errors or journals."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .. import ask, attention_packet, gitops, invocation, settings
from ..invocation import failure_class
from ..portrait.call import CallFailed, model
from ..primitives import chrono, fsops, locks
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


def _route(spec, route):
    # On the API route test the provider with the API key masked. A key
    # must never make an account selector or a second token acceptable.
    env = dict(spec.extra_env)
    if route == "api":
        env["ANTHROPIC_API_KEY"] = ""
    refusal = ask.spec_billing(replace(spec, extra_env=tuple(env.items())))
    if refusal:
        if "bedrock" in refusal.lower():
            raise CallFailed("Finding occasions cannot use Amazon Bedrock.", environment=True)
        raise CallFailed("Cannot use this billing route. " + refusal, environment=True)
    if (os.environ.get("ANTHROPIC_BASE_URL") or
            os.environ.get("CLAUDE_CODE_USE_FOUNDRY", "").lower() not in ask._FALSE_VALUES):
        raise CallFailed("These calls require a direct connection to Anthropic.", environment=True)
    if route == "api":
        key = os.environ.get("SELF_LEARN_ANTHROPIC_API_KEY", "").strip()
        if not key:
            raise CallFailed("Set SELF_LEARN_ANTHROPIC_API_KEY to use the API route.", environment=True)
        env.update(ANTHROPIC_API_KEY=key, CLAUDE_CODE_OAUTH_TOKEN="")
    return replace(spec, extra_env=tuple(env.items()))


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


def answer(home: Path, *, name: str, doctrine: str, prompt: str, job: str) -> Answer:
    if locks.held_here(gitops.commit_lock_path(home)):
        raise RuntimeError("a model call must not hold the ledger lock")
    from ..invocation_sdk import lifecycle

    route, _ = settings.resolve_setting(home, settings.by_name("occasions.route"))
    if job == "search":
        route = "subscription"
    elif job not in ("reader", "checker"):
        raise CallFailed("Unknown job.", environment=True)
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
        sidecar_key=sidecar, skip_orphan_sweep=True,
    )
    started = time.monotonic()
    ok, cost = False, None
    try:
        spec = _route(spec, route)
        lifecycle.sweep_orphan("ask", sidecar, spec.log)
        outcome: Any = ask.summary_session(spec)
        cost = getattr(outcome, "cost_usd", None)
        if not outcome.ok:
            if outcome.failure == "timeout":
                raise CallFailed(f"The model did not answer within {timeout:g} seconds.")
            kind = failure_class.outcome_class(outcome)
            raise CallFailed("The model could not answer.", environment=kind == "environment",
                             transient=kind == "transient")
        text = str(outcome.stdout or "").strip()
        if not text:
            raise CallFailed("The model answered with nothing.")
        ok = True
    except CallFailed:
        raise
    except Exception:
        # Transport exceptions may contain credentials or request text.
        raise CallFailed("Could not run the model session.", environment=True) from None
    finally:
        seconds = round(time.monotonic() - started, 3)
        try:
            _journal(home, dict(at=chrono.now_iso(), name=name, model=chosen, route=route,
                                ok=ok, cost_usd=cost, duration_secs=seconds))
        except OSError:
            logging.getLogger(__name__).warning("Could not write the occasions call journal.")
    return Answer(text, chosen, cost, seconds, getattr(outcome, "usage_session", None))
