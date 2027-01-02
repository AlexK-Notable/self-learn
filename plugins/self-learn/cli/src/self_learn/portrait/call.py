"""One model answer for the portrait's jobs, through the accounts in order."""

from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from ..accounts.errors import CallFailed
from .. import ask, attention_packet, gitops, invocation, job_days, settings, usage
from ..primitives import chrono, locks, names
from ..accounts import route

#: How the prompt of every session started here begins, so that neither the
#: miner nor the occasions reader takes it for work (`miner.SELF_PROMPT_HEADERS`).
SESSION_OPENING = "self-learn session for the You page."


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
    last = name.rpartition("-")[2]
    if first == "distil" and last.isdigit():  # `distil` asks again under the same name with the next number
        return replace(tag, attempt=int(last))
    return tag


class CallsUsed(Exception):
    """End this job's work when it cannot afford the next send."""

    last_problem: str | None = None


def counted(done: dict, limit: int | None):
    """Reserve one send against the job's remaining calls."""
    if limit is not None and done["calls"] >= limit:
        raise CallsUsed
    done["calls"] += 1

    def undo():
        done["calls"] -= 1

    return undo


@contextmanager
def reserved(take: route.Before):
    """Book before entering the job's session seam, even if interrupted
    there. The router claims that booking once and takes another per retry."""
    back = take()
    claimed = False

    def claim():
        nonlocal claimed
        if claimed:
            return take()
        claimed = True
        return back

    with route.allowance(claim):
        try:
            yield
        except BaseException as exc:
            if not claimed and back and getattr(exc, "sent", True) is False:
                back()
            raise


def opened(prompt: str) -> str:
    return f"{SESSION_OPENING}\n\n{prompt}"


def sending(home: Path, total: int, batch: str, prompt: Callable[[int], str]) -> route.Sending:
    """:class:`.route.Sending` for the *prompt* that :func:`answer` is given."""
    return route.Sending(home, total, batch, lambda n: opened(prompt(n)))


def answer(home: Path, *, task: str, name: str, doctrine: str, prompt: str, timeout: float,
           on_event: Callable[[dict], None] | None = None, before_send: route.Before | None = None,
           request: usage.Tag | None = None) -> str:
    """The model's answer to *prompt*. *task* is the ``models.*`` setting
    that picks the model; *name* keeps parallel calls apart; *on_event* is
    given the answer as it is written."""
    if locks.held_here(gitops.commit_lock_path(home)):
        raise RuntimeError("a model call must not hold the ledger lock")

    try:
        work = cache_dir(home) / "work"
        work.mkdir(parents=True, exist_ok=True)
        chosen = model(home, task)
        spec = invocation.SessionSpec(
            surface="ask", prompt=opened(prompt), cwd=work, timeout=timeout,
            containment=invocation.containment_for(
                "ask", allowed_tools="", read_roots=(str(work),), read_denied=ask.read_denied(home),
                read_denied_names=attention_packet.SECRET_DENY.names,
            ),
            log=lambda _line: None, ledger_home=home, doctrine=doctrine, max_turns=1,
            extra_env=invocation.NO_AUTO_MEMORY_ENV, model=chosen, transcript_group="portrait",
            sidecar_key="portrait-" + name, skip_orphan_sweep=True, on_event=on_event,
            usage=tag_for(name),
        )
        if request:
            spec = replace(spec, usage=replace(request, step=tag_for(name).step))
    except OSError as exc:
        failed = CallFailed(f"The session could not be prepared: {exc}", environment=True)
        failed.sent = False
        raise failed from exc
    except Exception as exc:  # there was no session yet, so whatever this is, nothing was sent
        setattr(exc, "sent", False)
        raise
    started = time.monotonic()
    outcome: Any = None
    try:
        run = usage.current()
        by_hand = run is None or run.started_by in ("person", "agent")
        outcome = route.answer(home, route.Ask.session(spec, by_hand=by_hand, before_send=before_send))
        return outcome.text
    except CallFailed as exc:
        outcome = exc
        raise
    finally:
        if outcome is not None and outcome.sent:
            _journal(home, {"at": chrono.now_iso(), "name": name, "model": getattr(outcome, "model", chosen),
                            "ok": isinstance(outcome, route.Answer), **job_days.models(chosen, outcome.outcome),
                            "cost_usd": outcome.cost_usd, "duration_secs": round(time.monotonic() - started, 1)})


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
