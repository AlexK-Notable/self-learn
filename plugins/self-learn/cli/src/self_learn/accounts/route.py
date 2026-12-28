"""The one-turn route (02 §3a.22). Only this loop retries a send."""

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

from .. import config, gitops, invocation, settings, usage
from ..invocation import failure_class
from ..primitives import locks, yamlio
from ..scan import scan
from ..usage import db, record
from . import additions, approvals, claude, exchanges, gemini, https, keys, money, openai, prices, rests
from .errors import CallFailed

_halt: ContextVar[threading.Event | None] = ContextVar("halt", default=None)


def _sleep(seconds: float):
    halt = _halt.get()
    if halt is None:
        time.sleep(seconds)
    else:
        halt.wait(seconds)


_CLAUDE = ("plan", money.CLAUDE)
_ACCOUNT = (
    "no-money",
    "out-of-usage",
    "refused-key",
    "no-login",
    "no-claude-code",
    "no-model",
    "quota",
    "launch-refused",
)
_TRANSIENT = ("lost", "busy")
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


def _choice(
    home: Path, req: Ask, rules: Policy, account: str, tier: str | None, sensitive: bool
) -> tuple[str | None, str | None]:
    model = req.model if account in _CLAUDE else None
    if req.trial and (account not in ("openai", "gemini") or account not in rules.order):
        return None, "policy"
    if rules.invalid and account != "plan":
        return model, "policy"
    if account != "plan" and req.step.startswith("occasions.") and rules.occasions == "subscription":
        return model, "kept-to-plan"
    if account != "plan" and not keys.get(keys.ACCOUNT[account]):
        return model, "no-key"
    if account not in _CLAUDE:
        if sensitive:
            return None, "secret-scan"
        if account == "gemini" and not rules.google:
            return None, "not-confirmed"
        if not tier:
            return None, "no-price"
        model = req.trial.model if req.trial else approved(home, req.step, tier, account)
        if not model:
            return None, "not-opened"
    return model, None


_WORDS = {
    "policy": "the settings could not be used",
    "no-key": "no key is set",
    "not-confirmed": "billing at Google is unconfirmed",
    "not-opened": "no trial has opened this job",
    "secret-scan": "the text may contain a secret",
    "kept-to-plan": "this job stays on the plan",
    "no-price": "the model has no known price",
    "lost": "the connection was lost",
    "busy": "the service was busy",
    "no-money": "the credit or spending limit ran out",
    "out-of-usage": "the plan has reached its usage limit",
    "refused-key": "the key was refused",
    "no-login": "sign in to Claude Code",
    "no-claude-code": "Claude Code is missing or needs an update",
    "no-model": "the model is unavailable",
    "launch-refused": "the final payer or booking check refused the launch",
    "quota": "the quota ran out",
    "timed-out": "the model did not answer in time",
    "bad-request": "the provider rejected this request",
    "blocked": "the answer was blocked",
    "cut-off": "the answer was cut off",
    "no-text": "the model answered with nothing",
    "unknown": "The model could not answer.",
    "held-key": keys.HELD,
}


def _rest(
    home: Path,
    account: str,
    model: str,
    reason: str,
    call: record.Call,
    deadline: float,
    delay: float = 0,
    *,
    other_4xx: bool = False,
) -> float | None:
    now = time.time()
    if reason == "no-claude-code":
        for name in _CLAUDE:
            rests.leave(home, name, reason, now + 3600, deadline=deadline)
        return now + 3600
    if reason == "out-of-usage":
        until = call.reset if call.reset and call.reset > now else now + 3600
        scope = call.limited_family
    else:
        seconds = {
            "lost": max(600, delay),
            "busy": max(600, delay),
            "quota": 43200,
            "refused-key": 3600 if other_4xx else 86400,
            "no-login": 3600,
            "no-model": 3600,
        }.get(reason)
        if not seconds:
            return None
        until, scope = now + seconds, model if reason == "no-model" else None
    rests.leave(home, account, reason, until, model=scope, deadline=deadline)
    return until


def _when(at: float | None) -> str:
    if not at:
        return ""
    try:
        return " until " + datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, OSError, OverflowError):
        return " until the provider’s delay ends"


@dataclass
class Totals:
    account: str = "plan"
    model: str = ""
    sends: int = 0
    usage: dict[str, Any] = field(default_factory=dict)
    cost_usd: float | None = None
    estimated_usd: float | None = None

    def add(self, reply: https.Reply, cost: float | None, estimate: float | None):
        self.sends += int(reply.sent)
        if cost is not None:
            self.cost_usd = (self.cost_usd or 0) + cost
        if estimate is not None:
            self.estimated_usd = (self.estimated_usd or 0) + estimate
        for k, v in (reply.usage or {}).items():
            if type(v) is int:
                self.usage[k] = self.usage.get(k, 0) + v
            elif k == "cache_creation" and isinstance(v, dict):
                split = self.usage.setdefault(k, {})
                for name, n in v.items():
                    if type(n) is int:
                        split[name] = split.get(name, 0) + n

    def attach(self, exc: BaseException):
        for key, value in vars(self).items():
            setattr(exc, key, value or None if key == "usage" else value)
        setattr(exc, "sent", bool(self.sends))


def answer(home: Path, req: Ask) -> Answer:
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
    if here and usage.context.fits(req.step, here.job) and usage.context.same_ledger(here.home, home):
        return _answer(home, req)
    with usage.run(usage.STEPS.get(req.step, usage.STEPS["unknown"]).job, home=home):
        return _answer(home, req)


_probe_lock = threading.Lock()


def _manual_probe(account: str) -> bool:
    run = usage.current()
    if account not in _CLAUDE or run is None:
        return False
    with _probe_lock:
        if account in run.probed_accounts:
            return False
        run.probed_accounts.add(account)
        return True


def _answer(home: Path, req: Ask) -> Answer:
    start = time.monotonic()
    cutoff = start + req.timeout
    finish_by = cutoff + req.timeout
    tier = prices.tier(req.model)
    wants_json = req.step not in _TEXT if req.wants_json is None else req.wants_json
    sensitive = bool(scan(req.instructions) or scan(req.prompt))
    progress = req.tag.progress
    totals = Totals(model=req.model)
    notes: dict[str, str] = {}
    visited: set[str] = set()
    only_claude = False
    visible = False
    last: Any = None
    last_reason = "unknown"
    spec = None
    retries: set[str] = set()

    def event(e: dict):
        nonlocal visible
        if req.on_event:
            if e.get("text") or e.get("delta"):
                visible = True
            req.on_event(e)

    def failure(why: str, text: str, environment: bool = False) -> CallFailed:
        if not totals.sends:
            progress.attempts += 1
            tag = replace(req.tag, attempt=progress.attempts)
            payer = "api-key" if money.CLAUDE in visited else "unknown"
            if req.spec and "plan" in visited:
                payer = record.payer_of(req.spec)
            record.turned_down(tag, home, model=req.model, who=payer, chars=len(req.prompt))
        exc = CallFailed(keys.clean(text), environment=environment, reason=why)
        if environment:
            exc.fix = {
                "no-login": failure_class.LOGIN_FIX,
                "out-of-usage": failure_class.QUOTA_FIX,
                "refused-key": failure_class.DEDICATED_KEY_FIX if totals.account == money.CLAUDE else None,
            }.get(why)
        exc.outcome = last
        totals.attach(exc)
        return exc

    while True:
        rules = policy(home)
        order = settings.account_order(settings.ACCOUNT_ORDER) if rules.invalid else rules.order
        if req.trial:
            order = (req.trial.account,)
        options = [a for a in order if a not in visited and (not only_claude or a in _CLAUDE)]
        if not options:
            break
        account = options[0]
        repeated = account in retries
        visited.add(account)
        tag = replace(req.tag, attempt=progress.attempts + 1)
        who = "api-key" if account == money.CLAUDE else account
        model, skip = _choice(home, req, rules, account, tier, sensitive)
        call = record.call(tag, home, model_asked=model, payer=who, prompt_chars=len(req.prompt))
        call.tag = tag
        progress.routes += 1
        row = dict(
            request_id=tag.request,
            seq=progress.routes,
            run_id=call.run.id,
            step=req.step,
            at=db.stamp(),
            account=account,
            tier=tier,
            model=model,
        )
        now = req.now()
        probe = None
        if not skip and model:
            held = rests.active(home, account, model, time.time())
            if held and req.by_hand and _manual_probe(account):
                probe = held
            elif held:
                if last_reason == "unknown":
                    last_reason = held.reason
                    totals.account = account
                skip = "resting"
                notes[account] = _WORDS.get(held.reason, "resting") + _when(held.until)
        if not skip and time.monotonic() >= cutoff:
            call.skipped(dict(row, result="skipped", reason="timed-out", call_id=None))
            raise failure("timed-out", _WORDS["timed-out"])
        told = additions.told(req.step, account, req.instructions)
        size = len(told.encode()) + len(req.prompt.encode())
        token = None
        amount = Decimal(0)
        if req.trial and model and not skip:
            try:
                amount = Decimal(str(prices.worst(model, size, now)))
                if not req.trial.fits(amount):
                    skip = "limit"
                    notes[account] = "this call could take the trial past --max-usd"
            except ValueError:
                skip = "no-price"
        if not skip and model:
            try:
                token = money.reserve(
                    home,
                    req.step,
                    model,
                    size,
                    now,
                    account=account,
                    by_hand=req.by_hand,
                    extra_env=dict(req.spec.extra_env) if req.spec else None,
                    deadline=cutoff,
                    finish_by=finish_by,
                )
            except CallFailed as exc:
                skip = exc.reason or "record"
                notes[account] = str(exc)
        if token is None:
            notes.setdefault(account, _WORDS.get(skip or "", "unavailable"))
            if skip and (req.trial or (last_reason == "unknown" and skip == "would-bill")):
                last_reason = skip
            call.skipped(dict(row, result="skipped", reason=skip, call_id=None))
            continue
        row["model"] = call.model_asked = token.model
        try:
            if account in _CLAUDE and spec is None:
                spec = claude.prepare(home, req)
            if spec is not None and account in _CLAUDE:
                claude.ready(spec, token)
            if time.monotonic() >= cutoff:
                call.skipped(dict(row, result="skipped", reason="timed-out", call_id=None))
                raise failure("timed-out", _WORDS["timed-out"])
        except CallFailed as exc:
            money.release(home, token)
            if exc.reason != "would-bill":
                raise
            notes[account] = str(exc)
            last_reason = "would-bill"
            call.skipped(dict(row, result="skipped", reason="would-bill", call_id=None))
            continue
        except OSError as exc:
            money.release(home, token)
            raise failure("unknown", "The session could not be prepared.", True) from exc
        except BaseException as exc:
            money.release(home, token)
            totals.attach(exc)
            raise
        try:
            reserve = req.before_send or _before.get()
            undo = reserve() if reserve else None
        except BaseException as exc:
            money.release(home, token)
            totals.attach(exc)
            if totals.sends:
                setattr(exc, "last_problem", _WORDS.get(last_reason, _WORDS["unknown"]))
            raise
        if time.monotonic() >= cutoff:
            money.release(home, token)
            if undo:
                undo()
            call.skipped(dict(row, result="skipped", reason="timed-out", call_id=None))
            raise failure("timed-out", _WORDS["timed-out"])
        # Only the first usable route decides whether an OpenAI cache
        # write is worth waiting for. This includes the real booking check.
        release = _release.get()
        if release is not None and account != "openai" and not totals.sends and not release.done():
            release.set_result(None)
        totals.account, totals.model = account, token.model
        if req.trial:
            req.trial.start(amount)
        started = time.monotonic()

        def begin() -> None:
            call.begin()
            if req.trial:
                req.trial.posted = True

        listen = event if req.on_event else None
        last = None
        try:
            if spec is not None and account in _CLAUDE:
                reply, last, estimate = claude.send(home, spec, token, call, listen, cutoff, req.now)
            else:
                send = functools.partial(openai.send, cache_prefix=req.cache_prefix) if account == "openai" else gemini.send
                reply = send(
                    token,
                    told,
                    req.prompt,
                    wants_json=wants_json,
                    deadline=started + req.timeout,
                    on_event=listen,
                    on_send=begin,
                )
                if req.trial and reply.problem == "unexpected-model":
                    reply.reason = "unknown"
                estimate = money.finish(home, token, reply, req.now())
                if req.trial:
                    req.trial.settle(amount, estimate)
        except OSError:
            money.settle(home, token, None, req.now(), reason="lost")
            reply = https.Reply(token.model, sent=True, reason="lost")
            estimate = None
        except BaseException as exc:
            money.settle(home, token, None, req.now(), reason="lost")
            totals.sends += 1
            totals.attach(exc)
            call.route_row = dict(row, result="failed", reason="lost", call_id=call.id)
            call.sent = True
            call.finish(raised=exc)
            if not isinstance(exc, Exception) or type(exc).__name__ == "_Interrupted":
                raise
            raise failure("unknown", "Could not run the model session.") from None
        if not reply.sent and undo:
            undo()
        totals.model = reply.model
        totals.add(reply, getattr(last, "cost_usd", None), estimate)
        reason = reply.reason
        if reply.sent:
            progress.attempts += 1
            call.sent = True
            call.route_row = dict(row, result="failed" if reason else "answered", reason=reason, call_id=call.id)
            if account in _CLAUDE:
                call.finish(last)
            else:
                call.response(reply, estimate)
        else:
            call.skipped(dict(row, result="skipped", reason=reason, call_id=None))
        if not reason and probe:
            rests.recovered(home, tested=probe, deadline=finish_by)
        if account == "plan" and call.overage and not (probe and reason):
            _rest(home, account, token.model, "out-of-usage", call, finish_by)
        if not reason:
            if account in _CLAUDE and not sensitive and tier and prices.tier(reply.model):
                exchanges.keep(home, req, reply.text.strip(), wants_json)
            return Answer(
                reply.text.strip(),
                reply.model,
                totals.cost_usd,
                round(time.monotonic() - start, 3),
                totals.usage or None,
                totals.estimated_usd,
                functools.partial(record.usable, home, tag),
                account,
                bool(totals.sends),
                totals.sends,
                tag,
                last,
            )
        last_reason = reason
        account_fault = reason in _ACCOUNT or reason in _TRANSIENT
        delay = reply.delay if reply.delay is not None else 5
        if (
            reason in _TRANSIENT
            and not probe
            and not repeated
            and reply.retry
            and not visible
            and time.monotonic() + delay < cutoff
        ):
            _sleep(delay)
            visited.remove(account)
            retries.add(account)
            continue
        status = failure_class.refused_status(last) if last else None
        other_4xx = account == money.CLAUDE and status is not None and status not in (401, 403)
        until = (
            probe.until
            if probe
            else _rest(home, account, token.model, reason, call, finish_by, delay, other_4xx=other_4xx)
        )
        words = reply.problem if account in _CLAUDE and reply.problem else _WORDS[reason]
        if reason == "timed-out":
            words = f"The model did not answer within {req.timeout:g} seconds."
        notes[account] = words.rstrip(".") + _when(until)
        if visible or reason in ("bad-request", "timed-out"):
            raise failure(reason, words, account_fault)
        if not account_fault:
            if account in _CLAUDE or not any(a in _CLAUDE and a not in visited for a in rules.order):
                raise failure(reason, words)
            only_claude = True

    text = "No account could answer. " + " ".join(f"{key}: {value.rstrip('.')}." for key, value in notes.items())
    raise failure(last_reason, text, True)
