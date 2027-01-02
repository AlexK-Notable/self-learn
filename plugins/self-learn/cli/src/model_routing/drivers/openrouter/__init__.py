"""OpenRouter Chat Completions, text only, at one named company (02 §3a.22).

The request fixes which company serves the inference. It cannot fix what the
OpenRouter account does with the text besides: a locked default plugin, an export
of prompts, a classifier or a shadow copy is set up there, and no request can
refuse it. An answer, however clean, does not show that no copy was made. The
host lets private text through only once the owner has checked the account; the
list is in 02 §3a.22.
"""

import math
import re
import time
from collections.abc import Callable
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, NamedTuple

from ... import transport as https, prices
from ...ports import Dispatch, Secrets
from ...prices import count
from ...types import One

URL = "https://openrouter.ai/api/v1/chat/completions"


class Destination(NamedTuple):
    """What an answer from one endpoint says about itself, and the efforts it takes."""

    company: str  # the response gives a display name, never the endpoint tag
    models: tuple[str, ...]  # the name asked for and its dated full name
    efforts: tuple[str, ...]


# Read on 2027-01-02 (UTC) from https://openrouter.ai/api/v1/models and its endpoints
# listing. A row says how to recognise a destination. It permits nothing: the
# host's binding does that. An endpoint without a row cannot be checked, so
# nothing is sent there.
DESTINATIONS = {
    ("meta/muse-ember-1.1", "google-vertex/global"): Destination(
        "Google",
        ("meta/muse-ember-1.1", "meta/muse-ember-1.1-20261208"),
        ("minimal", "low", "medium", "high", "xhigh", "max"),
    ),
}
# Account settings can switch these on for every request. Web search hands the
# prompt to one more company. The other two change the prompt or the answer. The
# request asks for them off, which an account that prevents overrides ignores.
PLUGINS = ("web", "context-compression", "response-healing")
# https://openrouter.ai/docs/api_reference/errors-and-debugging: `error_type` is
# the field to rely on, then the code.
TYPES = {
    "authentication": "refused-key",
    "payment_required": "no-money",
    "not_found": "no-model",
    "max_tokens_exceeded": "cut-off",
    **dict.fromkeys(("permission_denied", "content_policy_violation", "refusal"), "blocked"),
    **dict.fromkeys(
        ("rate_limit_exceeded", "provider_overloaded", "provider_unavailable", "server", "timeout", "unmapped"),
        "busy",
    ),
    **dict.fromkeys(
        (
            "context_length_exceeded",
            "token_limit_exceeded",
            "string_too_long",
            "invalid_request",
            "invalid_prompt",
            "precondition_failed",
            "payload_too_large",
            "unprocessable",
        ),
        "bad-request",
    ),
}
# A 403 is a guardrail, a moderation or regional refusal or a spent budget. A bad
# key is a 401. Unless it says that money ran out, treat it as a refusal of this
# text, which the router then offers to no account but a Claude one.
CODES = {
    400: "bad-request", 401: "refused-key", 402: "no-money", 403: "blocked", 404: "no-model", 408: "busy",
    412: "bad-request", 413: "bad-request", 422: "bad-request", 429: "busy",
}
LIMITS = {
    "openrouter_in_flight_budget": "busy",  # running requests fill it for a moment
    "openrouter_credits": "no-money",
    "openrouter_key_limit": "no-money",
    "openrouter_guardrail_budget": "no-money",
    "openrouter_workspace_budget": "no-money",
}
FINISHED = {"stop": "done", "length": "cut-off", "content_filter": "blocked"}
TIER = "default"


class Unsettled(Exception):
    """Why this usage cannot replace the booking."""


def _reset_at(headers: Any) -> float | None:
    """X-RateLimit-Reset is given in milliseconds since 1970."""
    value = next((v for k, v in headers.items() if k.lower() == "x-ratelimit-reset"), "")
    try:
        reset = float(value) / 1000
    except (TypeError, ValueError, OverflowError):
        return None
    return reset if 0 < reset < 253402300800 else None


def until_reset(headers: Any) -> float | None:
    left = (_reset_at(headers) or 0) - time.time()
    return min(left, 86400) if left > 0 else None


class Completions(https.Stream):
    """Holds the text back until the whole answer has named its model and company."""

    def __init__(self, model: str, there: Destination, on_event: Callable[[dict], None] | None, secrets: Secrets,
                 one: One):
        super().__init__(model, on_event, secrets.stream())
        self.there, self.secrets, self.one = there, secrets, one
        self.parts: list[str] = []
        self.given: Any = None
        # Everything named, by failed tries too, must be the destination.
        self.models: set[Any] = set()
        self.companies: set[Any] = set()
        self.tiers: set[Any] = set()
        # Only a success says who answered.
        self.vouched = self.unclear = False
        self.finishes: set[Any] = set()
        self.refused = self.altered = self.broken = False
        self.bill: tuple[dict, float, int | None] | None = None
        self.unsettled: str | None = None

    def error(self, code: Any = None) -> str:
        return self.provider_error({})

    def provider_error(self, error: dict) -> str:
        detail = error.get("metadata")
        if not isinstance(detail, dict):
            detail = {}
        code: Any = error.get("code")
        kind: Any = detail.get("error_type")
        limit: Any = detail.get("limit_source")
        # OpenRouter's 403 budget metadata gives a UTC instant, or null.
        if LIMITS.get(limit) == "no-money" and isinstance(reset := detail.get("resets_at"), str):
            try:
                instant = datetime.fromisoformat(reset)
                if instant.tzinfo == timezone.utc and instant.timestamp() > time.time():
                    self.reply.reset = instant.timestamp()
            except (ValueError, OSError, OverflowError):
                pass
        if type(code) is not int:
            code = self.reply.status or 0
        # Our own words or a number, never a string the provider chose.
        known = limit if limit in LIMITS else kind if kind in TYPES else None
        self.reply.code = known or (str(code) if 400 <= code < 600 else "unrecognised")
        return (LIMITS.get(limit) or TYPES.get(kind) or CODES.get(code)
                or ("busy" if 500 <= code < 600 else "unknown"))

    def name(self, model: Any, company: Any) -> bool:
        if model is not None:
            self.models.add(model)
        if company is not None:
            self.companies.add(company)
        return model is not None and company is not None

    def routing(self, told: dict) -> None:
        """OpenRouter's own record: the endpoint it selected and each try."""
        rows = [e for e in (told.get("endpoints") or {}).get("available") or () if e.get("selected")]
        tries = list(told.get("attempts") or ())
        named = [self.name(row.get("model"), row.get("provider")) for row in rows + tries]
        won = [row.get("status") == 200 for row in tries]
        number = told.get("attempt")
        self.unclear = self.unclear or not all(named) or len(rows) > 1
        if tries or number not in (None, 1):  # the last try, and no other, succeeded
            self.unclear = self.unclear or sum(won) != 1 or not won[-1] or number not in (None, len(tries))
        self.vouched = self.vouched or bool(rows or won and won[-1])
        self.altered = self.altered or any(s.get("type") != "guardrail" for s in told.get("pipeline") or ())
        if told.get("is_byok"):
            self.unsettled = self.unsettled or "own-provider-key"

    def event(self, event: dict) -> str | None:
        self.vouched = self.name(event.get("model"), event.get("provider")) or self.vouched
        if event.get("service_tier") is not None:
            self.tiers.add(event["service_tier"])
        if event.get("openrouter_metadata"):
            self.routing(event["openrouter_metadata"])
        if "id" in event and event["id"] != self.given:  # every chunk repeats it, and the text can be long
            self.given = event["id"]
            self.reply.provider_request_id = self.receipt(event["id"])
        if event.get("usage") is not None:
            self.account(event["usage"])
        if event.get("error"):
            return self.provider_error(event["error"])
        for choice in event.get("choices") or ():
            delta = choice.get("delta") or {}
            if delta.get("content"):
                self.parts.append(delta["content"])
            self.refused = self.refused or bool(delta.get("refusal"))
            if choice.get("finish_reason"):
                self.finishes.add(choice["finish_reason"])
        return None

    def receipt(self, given: Any) -> str | None:
        """The generation ID, for OpenRouter's Logs page, if it can be nothing else."""
        shape = re.fullmatch(r"gen-([0-9]{10})-([A-Za-z0-9]{20})", given) if isinstance(given, str) else None
        if not shape:
            return None
        # Five characters in a row from the text are too many. The number is a time,
        # which text with times in it shares the start of, so it counts as a whole.
        parts = [shape[1], *(shape[2][i : i + 5] for i in range(16))]
        if any(part in text for part in parts for text in (self.one.instructions, self.one.prompt)):
            return None
        return None if self.secrets.contains(given) or self.secrets.clean(given) != given else given

    def account(self, usage: dict) -> None:
        """Keep a frame aside. One that fails or differs spoils them all."""
        try:
            bill = self.settled(usage)
            if self.bill not in (None, bill):
                raise Unsettled("conflicting-usage")
            self.bill = bill
        except Unsettled as why:
            self.unsettled = self.unsettled or str(why)
        except (AttributeError, TypeError, ValueError):
            self.unsettled = self.unsettled or "incomplete-usage"

    def settled(self, usage: dict) -> tuple[dict, float, int | None]:
        cost: Any = usage.get("cost")
        if usage.get("is_byok"):  # then `cost` leaves out what the company charges
            raise Unsettled("own-provider-key")
        if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
            raise Unsettled("no-cost")
        total, out = count(usage, "prompt_tokens"), count(usage, "completion_tokens")
        detail = {k: v for k, v in (usage.get("prompt_tokens_details") or {}).items() if v is not None}
        thought = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        read = count(detail, "cached_tokens", 0)
        if count(detail, "cache_write_tokens", 0):  # the endpoint lists no price for one
            raise Unsettled("unexpected-cache-write")
        if total < read or total + out != count(usage, "total_tokens"):
            raise ValueError
        if thought is not None and count({"n": thought}, "n") > out:
            raise ValueError
        return dict(
            input_tokens=total - read, cache_read_input_tokens=read, cache_creation_input_tokens=0, output_tokens=out
        ), cost, thought

    def elsewhere(self, reason: str) -> str | None:
        """Why this answer may not be from the destination, or None."""
        if self.companies - {self.there.company}:
            return "wrong-provider"
        if self.models - set(self.there.models):
            return "wrong-model"
        if self.tiers - {TIER}:
            return "wrong-tier"
        if self.altered:
            return "plugin-ran"
        if reason == "done" and not self.vouched:
            return "unnamed-destination"
        return "unclear-destination" if reason == "done" and self.unclear else None

    def ending(self) -> str:
        if self.refused:
            return "blocked"
        if self.broken or len(self.finishes) != 1:
            return "unknown"
        return FINISHED.get(*self.finishes) or "unknown"

    def read(self, response: Any, deadline: float) -> str:
        ended = pending = False

        def readline(limit: int) -> bytes:
            nonlocal ended, pending
            line = response.readline(limit)
            if not line.startswith(b"data:"):
                pending = pending and bool(line.rstrip(b"\r\n"))  # as the shared parser ends an event
            elif line[5:].strip() == b"[DONE]":
                ended, self.broken = True, pending
                return b""
            else:
                pending = True
            return line

        reply = self.reply
        reason = super().read(SimpleNamespace(
            status=response.status, headers=response.headers, read=response.read, readline=readline,
        ), deadline)
        if ended:  # without this last line the connection was cut
            reason = self.ending()
        if reason == "no-money" and not reply.reset and not reply.delay:
            # Unlike the delay before a second try, a budget reset can be
            # more than a day away. Keep the absolute time when supplied.
            reply.reset = _reset_at(response.headers)
        if reply.status == 429 and reply.delay is None:
            reply.delay = until_reset(response.headers)
        if reply.code == "openrouter_in_flight_budget" and reply.delay is None:
            reply.retry = False  # OpenRouter says to wait only when it says how long
        if self.unsettled:
            reply.problem = self.unsettled
        elif self.bill:
            reply.usage, reply.reported_usd, reply.reasoning = self.bill
        if problem := self.elsewhere(reason):
            reply.problem = problem
            return "wrong-destination"
        if self.models:
            reply.actual_model = max(self.models)
        if reason == "done":
            self.piece("".join(self.parts))
        return reason


def request(one: One, model: str, endpoint: str, effort: str | None) -> dict:
    messages = [dict(role="system", content=one.instructions)] if one.instructions else []
    body: dict = dict(
        model=model,
        messages=messages + [dict(role="user", content=one.prompt)],
        # `only` and `order` name the one endpoint. `order` alone would leave private
        # endpoints eligible. This decides who serves the answer, and nothing else.
        provider=dict(only=[endpoint], order=[endpoint], allow_fallbacks=False, require_parameters=True),
        # The tag alone also matches the endpoint's dearer priority tier.
        service_tier=TIER,
        plugins=[dict(id=name, enabled=False) for name in PLUGINS],
        max_tokens=prices.OUTPUT,
        stream=True,
    )
    if effort:
        body["reasoning"] = {"effort": effort}
    if one.output == "json_object":
        body["response_format"] = {"type": "json_object"}
    return body


def run(call: Dispatch) -> https.Reply:
    secrets, asked = call.secrets, call.binding
    assert secrets is not None
    model, endpoint = asked.model, asked.endpoint_tag
    there = DESTINATIONS.get((model, endpoint or ""))
    if there is None or endpoint is None or call.permit.model != model:
        return https.Reply(model, reason="policy", problem="unknown-destination")
    # Left alone, the model may think at its highest effort.
    effort = asked.effort
    if effort is None and "medium" in there.efforts:
        effort = "medium"
    if effort is not None and effort not in there.efforts:
        return https.Reply(model, reason="policy", problem="unsupported-effort")
    try:
        prices.price(model, endpoint=endpoint)
    except ValueError:
        return https.Reply(model, reason="no-price")
    return secrets.use(asked.payer, lambda key: https.send(
        Completions(model, there, call.on_event, secrets, call.one), URL,
        {"Authorization": "Bearer " + key, "X-OpenRouter-Metadata": "enabled"},
        request(call.one, model, endpoint, effort), call.deadline, call.on_send,
    ))
