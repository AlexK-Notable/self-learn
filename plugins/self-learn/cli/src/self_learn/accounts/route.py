"""Self-learn entry point for fixed-order routing (02 §3a.22)."""

from __future__ import annotations

import functools
import time
import threading
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ruamel.yaml import YAMLError

from model_routing import Attempt, Failure, Text
from model_routing.policy import CLAUDE as _CLAUDE, Totals, when as _when, words_for

from .. import config, gitops, invocation, settings, usage
from ..invocation import failure_class
from ..primitives import locks, yamlio
from ..usage import record
from . import approvals, keys, money
from .errors import CallFailed

_halt: ContextVar[threading.Event | None] = ContextVar("halt", default=None)


def _sleep(seconds: float):
    halt = _halt.get()
    if halt is None:
        time.sleep(seconds)
    else:
        halt.wait(seconds)


_TEXT = ("talk.question", "talk.reply", "titles.lesson", "summaries.write")
Before = Callable[[], Callable[[], None] | None]
_before: ContextVar[Before | None] = ContextVar("before_send", default=None)
_release: ContextVar[Future[None] | None] = ContextVar("release_followers", default=None)


@contextmanager
def allowance(take: Before, halt: threading.Event | None = None, *, release: Future[None] | None = None):
    """Share a caller's remaining sends with every attempt, including corrections."""
    event = _halt.set(halt)
    token = _before.set(take)
    followers = _release.set(release)
    try:
        yield
    finally:
        _release.reset(followers)
        _before.reset(token)
        _halt.reset(event)


class Sending:
    """A list of requests that its caller sends, perhaps several at once: how many,
    the list's own name, and the prompt at any position from zero. Only the record
    of the share-out asks (`observe.py`). Made before the first is sent, since
    looking over all their texts takes a while."""

    def __init__(self, home: Path, total: int, batch: str, prompt: Callable[[int], str]):
        from . import observe

        self.total, self.batch = total, batch
        self.texts = observe.look_over(home, total, prompt)

    @contextmanager
    def at(self, position: int):
        """Around the one request at *position*."""
        token = _listed.set((self, position))
        try:
            yield
        finally:
            _listed.reset(token)


_listed: ContextVar[tuple[Sending, int] | None] = ContextVar("listed", default=None)


@dataclass
class Trial:
    """*spent* is what calls really cost, *held* the most that those could
    have cost whose real cost nobody can say. A trial makes one call at a
    time, so a call that fits keeps the real cost within *maximum*, as long as
    it costs no more than was booked for it. One that did is *over_booking*:
    its whole cost counts, and no call follows it."""

    account: str
    model: str
    maximum: Decimal | None
    spent: Decimal = Decimal(0)
    held: Decimal = Decimal(0)
    stopped: bool = False
    over_booking: bool = False
    #: A request of the exchange at hand was sent, as far as anybody can tell.
    posted: bool = False

    def fits(self, worst: Decimal) -> bool:
        if self.maximum is not None and self.spent + self.held + worst > self.maximum:
            self.stopped = True
        return not self.stopped

    def start(self, worst: Decimal) -> None:
        self.held += worst

    def settle(self, worst: Decimal, cost: float | None) -> None:
        if cost is not None:
            self.held -= worst
            self.spent += (real := Decimal(str(cost)))
            if real > worst:
                self.stopped = self.over_booking = True


@dataclass(frozen=True)
class Ask:
    step: str
    instructions: str
    prompt: str
    model: str
    timeout: float
    name: str
    group: str
    tag: usage.Tag
    wants_json: bool | None = None
    trial: Trial | None = None
    by_hand: bool = False
    before_send: Before | None = None
    on_event: Callable[[dict], None] | None = None
    spec: invocation.SessionSpec | None = None
    brief_limit: int | None = None
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    # Repeated text at the start of the user message, "" for just the
    # developer instructions, None when no reuse is planned.
    cache_prefix: str | None = None

    @classmethod
    def session(cls, spec: invocation.SessionSpec, **kwargs: Any) -> Ask:
        assert spec.usage and spec.model
        return cls(
            spec.usage.step,
            spec.doctrine or "",
            spec.prompt,
            spec.model,
            spec.timeout,
            spec.sidecar_key or spec.usage.request,
            spec.transcript_group or "short",
            spec.usage,
            spec=spec,
            on_event=spec.on_event,
            **kwargs,
        )


@dataclass(frozen=True)
class Answer:
    text: str
    model: str
    cost_usd: float | None
    duration_secs: float
    usage: dict | None = None
    estimated_usd: float | None = None
    used: Callable[[bool], None] | None = field(default=None, compare=False, repr=False)
    account: str = "plan"
    sent: bool = True
    sends: int = 1
    tag: usage.Tag | None = None
    outcome: Any = None


def approved(home: Path, step: str, tier: str, account: str) -> str | None:
    try:
        doc = yamlio.load_text(config.config_path(home).read_text(encoding="utf-8"))
        if isinstance(doc, dict) and isinstance(section := doc.get("accounts"), dict):
            entries = approvals.opened(home, section.get("opened", ""))
            return next((e.model for e in entries if e[:3] == (step, tier, account)), None)
    except (YAMLError, OSError, ValueError, TypeError, OverflowError, RecursionError):
        pass
    return None


@dataclass(frozen=True)
class Policy:
    order: tuple[str, ...]
    occasions: str
    google: bool
    invalid: bool


def policy(home: Path) -> Policy:
    """Read a fresh snapshot. Malformed input must never select a paid default."""
    path = config.config_path(home)
    try:
        try:
            doc = yamlio.load_text(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            if path.is_symlink():
                raise
            doc = {}
        if doc is None:
            doc = {}
        if not isinstance(doc, dict) or not isinstance(accounts := doc.get("accounts", {}), dict):
            raise ValueError
        order = settings.account_order(accounts.get("order", settings.ACCOUNT_ORDER))
        occasions = doc.get("occasions", {})
        mode = occasions.get("route", "auto") if isinstance(occasions, dict) else None
        return Policy(
            order or ("plan",),
            mode if mode in ("api", "auto") else "subscription",
            accounts.get("gemini_paid_project") is True,
            not order,
        )
    except (YAMLError, OSError, ValueError, TypeError, OverflowError, RecursionError):
        return Policy(("plan",), "subscription", False, True)


def guard(home: Path, req: Ask) -> None:
    if locks.held_here(gitops.commit_lock_path(home)):
        raise RuntimeError("a model call must not hold the ledger lock")
    if keys.contains(req.instructions) or keys.contains(req.prompt):
        failure = CallFailed(keys.HELD, reason="held-key")
        Totals(model=req.model).attach(failure)
        req.tag.progress.attempts += 1
        tag = replace(req.tag, attempt=req.tag.progress.attempts)
        record.turned_down(tag, home, model=req.model, who="unknown", chars=len(req.prompt))
        raise failure
    here = usage.current()
    if req.trial and (
        not here
        or here.job != "trials"
        or not usage.context.fits(req.step, "trials")
        or not usage.context.same_ledger(here.home, home)
    ):
        raise CallFailed("Only an accounts trial may try an unopened model.")


def answer(home: Path, req: Ask) -> Answer:
    guard(home, req)
    here = usage.current()
    if here and usage.context.fits(req.step, here.job) and usage.context.same_ledger(here.home, home):
        return _answer(home, req)
    with usage.run(usage.STEPS.get(req.step, usage.STEPS["unknown"]).job, home=home):
        return _answer(home, req)


_probe_lock = threading.Lock()


def _manual_probe(account: str) -> bool:
    run = usage.current()
    if account not in (*_CLAUDE, "codex", "agy") or run is None:
        return False
    with _probe_lock:
        if account in run.probed_accounts:
            return False
        run.probed_accounts.add(account)
        return True


def _answer(home: Path, req: Ask) -> Answer:
    from . import observe

    # Outside the call itself, so that its time limit and its duration are its own.
    # The call is given nothing by the record: it only writes into *done* at its end.
    done: list[Attempt] = []
    with observe.asking(home, req, _listed.get(), done):
        return _ask(home, req, done)


def _ask(home: Path, req: Ask, done: list[Attempt]) -> Answer:
    from .bridge import Services

    host = Services(home, req)
    run = host.invocation(req.step not in _TEXT if req.wants_json is None else req.wants_json)
    try:
        result = run.run()
    finally:
        done.extend(run.attempts)
    totals = run.totals
    if isinstance(result, Failure):
        if not totals.sends:
            req.tag.progress.attempts += 1
            tag = replace(req.tag, attempt=req.tag.progress.attempts)
            payer = "api-key" if money.CLAUDE in run.visited else "unknown"
            if req.spec and "plan" in run.visited:
                payer = record.payer_of(req.spec)
            record.turned_down(tag, home, model=req.model, who=payer, chars=len(req.prompt))
        exc = CallFailed(result.message, environment=result.environment, transient=result.transient, reason=result.code)
        if result.environment:
            exc.fix = {
                "no-login": failure_class.LOGIN_FIX,
                "out-of-usage": failure_class.QUOTA_FIX,
                "refused-key": failure_class.DEDICATED_KEY_FIX if totals.account == money.CLAUDE else None,
            }.get(result.code)
            if totals.account in ("codex", "agy"):
                exc.fix = words_for(totals.account, result.code) if result.code == "no-login" else None
        exc.outcome = host.outcome
        totals.attach(exc)
        if run.preparation_error is not None:
            raise exc from run.preparation_error
        raise exc
    assert isinstance(result.value, Text)
    tag = host.call.tag
    return Answer(
        result.value.text, totals.model, totals.cost_usd, round(time.monotonic() - run.start, 3),
        totals.usage or None, totals.estimated_usd, functools.partial(record.usable, home, tag),
        totals.account, bool(totals.sends), totals.sends, tag, host.outcome,
    )
