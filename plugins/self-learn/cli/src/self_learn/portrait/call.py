"""One model answer for the portrait's jobs, on the subscription only."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from .. import ask, attention_packet, gitops, invocation, job_days, settings, usage
from ..primitives import chrono, locks, names
from ..usage import record as usage_record

#: How the prompt of every session started here begins, so that neither the
#: miner nor the occasions reader takes it for work (`miner.SELF_PROMPT_HEADERS`).
SESSION_OPENING = "self-learn session for the You page."


class CallFailed(Exception):
    """``environment``: nothing was wrong with the request (no login, no
    quota left), so it should not count against the text that was sent.
    ``transient``: an overload or a lost connection, worth one more try."""

    #: What the failed call came to, where the caller knows: whether anything
    #: was sent at all, its token counts and its cost.
    sent: bool = True
    usage: dict | None = None
    cost_usd: float | None = None

    def __init__(self, why: str, *, environment: bool = False, transient: bool = False) -> None:
        super().__init__(why)
        self.environment = environment
        self.transient = transient


def cache_dir(home: Path) -> Path:
    return names.home_cache_for(names.cache_root(), home) / "portrait"


def model(home: Path, which: str) -> str:
    value, _source = settings.resolve_setting(home, settings.by_name(f"models.{which}"))
    return cast(str, value)


def _journal(home: Path, row: dict) -> None:
    with (cache_dir(home) / "journal.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row) + "\n")


_TALKS = {"talk": "talk.question", "discuss": "talk.reply", "outcomes": "talk.outcomes"}


def tag_for(name: str) -> usage.Tag:
    """The step that a call's *name* begins with. The names are the callers'
    own; the journal's rows are told apart by them too."""
    first, _, rest = name.partition("-")
    if first == "findings":
        step = f"user-model.findings-{rest.partition('-')[0]}"
    elif first in _TALKS:
        step = "talk.fix" if name.endswith("-fix") else _TALKS[first]
    else:
        step = f"user-model.{first}"
    tag = usage.Tag(step if step in usage.STEPS else first)
    same, _, last = name.rpartition("-")
    if first == "distil" and last.isdigit():  # `distil` asks again under the same name with the next number
        return replace(tag, attempt=int(last), request=hashlib.md5(same.encode(), usedforsecurity=False).hexdigest())
    return tag


def answer(home: Path, *, task: str, name: str, doctrine: str, prompt: str, timeout: float,
           on_event: Callable[[dict], None] | None = None) -> str:
    """The model's answer to *prompt*. *task* is the ``models.*`` setting
    that picks the model; *name* keeps parallel calls apart; *on_event* is
    given the answer as it is written."""
    if locks.held_here(gitops.commit_lock_path(home)):
        raise RuntimeError("a model call must not hold the ledger lock")
    from ..invocation import failure_class
    from ..invocation_sdk import lifecycle

    try:
        work = cache_dir(home) / "work"
        work.mkdir(parents=True, exist_ok=True)
        chosen = model(home, task)
        spec = invocation.SessionSpec(
            surface="ask", prompt=f"{SESSION_OPENING}\n\n{prompt}", cwd=work, timeout=timeout,
            containment=invocation.containment_for(
                "ask", allowed_tools="", read_roots=(str(work),), read_denied=ask.read_denied(home),
                read_denied_names=attention_packet.SECRET_DENY.names,
            ),
            log=lambda _line: None, ledger_home=home, doctrine=doctrine, max_turns=1,
            extra_env=invocation.NO_AUTO_MEMORY_ENV, model=chosen, transcript_group="portrait",
            sidecar_key="portrait-" + name, skip_orphan_sweep=True, on_event=on_event,
            usage=tag_for(name),
        )
        refused = ask.spec_billing(spec)
        if refused is not None:
            usage_record.refused(home, spec.usage, chosen, lambda: usage_record.payer_of(spec))
            raise CallFailed(f"It runs only on a Claude subscription: {refused}", environment=True)
        lifecycle.sweep_orphan("ask", "portrait-" + name, spec.log)
    except OSError as exc:
        failed = CallFailed(f"The session could not be prepared: {exc}", environment=True)
        failed.sent = False
        raise failed from exc
    except Exception as exc:  # there was no session yet, so whatever this is, nothing was sent
        setattr(exc, "sent", False)
        raise
    started = time.monotonic()
    outcome: Any = ask.summary_session(spec)
    ok = bool(getattr(outcome, "ok", False))
    row = {"at": chrono.now_iso(), "name": name, "model": chosen, "ok": ok,
           **job_days.models(chosen, outcome),
           "cost_usd": getattr(outcome, "cost_usd", None),
           "duration_secs": round(time.monotonic() - started, 1)}
    _journal(home, row)
    text = str(getattr(outcome, "stdout", "") or "").strip()
    if not ok:
        if getattr(outcome, "failure", None) == "timeout":
            raise CallFailed(f"The model did not answer within {timeout:g} seconds.")
        raise CallFailed(ask._failure(outcome, home)[2],  # noqa: SLF001
                         environment=failure_class.outcome_class(outcome) == "environment")
    if not text:
        raise CallFailed("The model answered with nothing.")
    return text


_FENCED = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.S)


def as_json(text: str, *, pairs: Callable[[list[tuple[str, Any]]], Any] | None = None) -> dict:
    """The JSON object in *text*, with or without a fence or words around.
    *pairs* makes each object of its keys and values, for who minds a key given twice."""
    tries = [m.group(1) for m in _FENCED.finditer(text)]
    if "{" in text:
        tries.append(text[text.index("{"):text.rindex("}") + 1] if "}" in text else text)
    for attempt in tries:
        try:
            value = json.loads(attempt, object_pairs_hook=pairs)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise CallFailed("The answer was not the JSON asked for.")
