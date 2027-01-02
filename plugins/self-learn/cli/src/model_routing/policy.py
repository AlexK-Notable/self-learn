"""Fixed-order selection, retry and account rests."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from . import prices
from .ports import Rests
from .transport import Reply

CLAUDE = ("plan", "anthropic-key")
ACCOUNT = (
    "no-money",
    "out-of-usage",
    "refused-key",
    "no-login",
    "no-claude-code",
    "no-model",
    "quota",
    "launch-refused",
)
TRANSIENT = ("lost", "busy")

WORDS = {
    "undeclared-host": "The driver has not declared this HTTPS destination.",
    "cancelled": "The request was cancelled.",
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
    "wrong-destination": "the model or serving company did not match or could not be verified. Check the destination",
    "unknown": "The model could not answer.",
    "held-key": "The text contains a held API key. Nothing was sent.",
}


def words_for(route: str, reason: str, default: str = WORDS["unknown"]) -> str:
    if reason == "no-login" and route in ("codex", "agy"):
        return f"sign in to {'Codex' if route == 'codex' else 'agy'} in its private home"
    return WORDS.get(reason, default)


def rest_message(route: str, words: str, until: float | None) -> str:
    if not until or route not in ("codex", "agy", "openrouter"):
        return words.rstrip(".") + when(until)
    action = ("After correcting the problem, set the monthly limit again to end the rest early."
              if route == "openrouter" else "Try a job by hand. A successful answer ends the rest early.")
    return f"{words.rstrip('.')}. Resting{when(until)}. {action}"


def matches(scope: str | None, reason: str, model: str) -> bool:
    return (scope in (None, model)
            or (reason == "out-of-usage" and scope == prices._family(model))
            or (reason == "no-model" and scope == prices._full_name(model)))


def rest(
    rests: Rests | None, now: float, account: str, model: str, reason: str,
    reply: Reply, deadline: float, delay: float = 0,
) -> float | None:
    if rests is None:
        return None
    status = reply.refused_status
    other_4xx = account == "anthropic-key" and status is not None and status not in (401, 403)
    if reason == "no-claude-code":
        for name in CLAUDE:
            rests.leave(name, reason, now + 3600, model=None, deadline=deadline)
        return now + 3600
    if account == "openrouter" and reason == "no-money":
        # Every sent refusal keeps its booking. Avoid spending the cap on
        # repeated checks while still letting a new budget take effect.
        until = reply.reset if reply.reset and reply.reset > now else now + (reply.delay or 86400)
        until = max(now + 3600, until)  # A seconds-long reset would book another refusal every minute.
        scope = None
    elif reason == "out-of-usage":
        until = reply.reset if reply.reset and reply.reset > now else now + 3600
        scope = reply.limited_family
    else:
        seconds = {
            "lost": max(600, delay),
            "busy": max(600, delay),
            "quota": 43200,
            "refused-key": 3600 if other_4xx else 86400,
            "no-login": 3600,
            "wrong-destination": 86400,
            "no-model": 3600,
        }.get(reason)
        if not seconds:
            return None
        until, scope = now + seconds, model if reason == "no-model" else None
    rests.leave(account, reason, until, model=scope, deadline=deadline)
    return until


def when(at: float | None) -> str:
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

    def add(self, reply: Reply, cost: float | None, estimate: float | None):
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
