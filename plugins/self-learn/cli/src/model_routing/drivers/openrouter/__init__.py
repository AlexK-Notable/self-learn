"""OpenRouter Chat Completions, text only, at one named company (02 §3a.22)."""

import math
import re
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, NamedTuple

from ... import transport as https, prices
from ...ports import Dispatch
from ...prices import count
from ...redaction import Stream as Scrubber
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
# prompt to one more company. The other two change the prompt or the answer.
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
# text, which then goes to no other company.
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


class Completions(https.Stream):
    """Holds the text back until the whole answer has named its model and company."""

    def __init__(self, model: str, there: Destination, on_event: Callable[[dict], None] | None, cleaner: Scrubber):
        super().__init__(model, on_event, cleaner)
        self.there = there
        self.parts: list[str] = []
        self.models: set[Any] = set()
        self.companies: set[Any] = set()
        self.finish: Any = None
        self.refused = self.altered = False

    def error(self, code: Any = None) -> str:
        return self.provider_error({})

    def provider_error(self, error: dict) -> str:
        detail = error.get("metadata")
        if not isinstance(detail, dict):
            detail = {}
        code: Any = error.get("code")
        kind: Any = detail.get("error_type")
        limit: Any = detail.get("limit_source")
        if type(code) is not int:
            code = self.reply.status or 0
        # Our own words or a number, never a string the provider chose.
        known = limit if limit in LIMITS else kind if kind in TYPES else None
        self.reply.code = known or (str(code) if 400 <= code < 600 else "unrecognised")
        return (LIMITS.get(limit) or TYPES.get(kind) or CODES.get(code)
                or ("busy" if 500 <= code < 600 else "unknown"))

    def name(self, model: Any, company: Any) -> None:
        if model is not None:
            self.models.add(model)
        if company is not None:
            self.companies.add(company)

    def event(self, event: dict) -> str | None:
        self.name(event.get("model"), event.get("provider"))
        routing = event.get("openrouter_metadata") or {}
        chosen = [e for e in (routing.get("endpoints") or {}).get("available", ()) if e.get("selected")]
        for tried in chosen + list(routing.get("attempts") or ()):
            self.name(tried["model"], tried["provider"])
        self.altered = self.altered or any(s.get("type") != "guardrail" for s in routing.get("pipeline") or ())
        if re.fullmatch(r"gen-[\w-]{1,80}", str(event.get("id"))):
            self.reply.provider_request_id = event["id"]
        if event.get("usage"):
            self.account(event["usage"])
        if event.get("error"):
            return self.provider_error(event["error"])
        for choice in event.get("choices") or ():
            delta = choice.get("delta") or {}
            if delta.get("content"):
                self.parts.append(delta["content"])
            self.refused = self.refused or bool(delta.get("refusal"))
            self.finish = choice.get("finish_reason") or self.finish
        return None

    def account(self, usage: dict) -> None:
        try:
            self.reply.usage = self.counts(usage)
        except (AttributeError, TypeError, ValueError):
            self.reply.problem = self.reply.problem or "incomplete-usage"

    def counts(self, usage: dict) -> dict:
        cost: Any = usage.get("cost")
        if usage.get("is_byok"):  # then `cost` leaves out what the company charges
            self.reply.problem = "own-provider-key"
            raise ValueError
        if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
            self.reply.problem = "no-cost"
            raise ValueError
        self.reply.reported_usd = cost
        total, out = count(usage, "prompt_tokens"), count(usage, "completion_tokens")
        detail = {k: v for k, v in (usage.get("prompt_tokens_details") or {}).items() if v is not None}
        thought = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        read = count(detail, "cached_tokens", 0)
        if count(detail, "cache_write_tokens", 0):  # the endpoint lists no price for one
            self.reply.problem = "unexpected-cache-write"
            raise ValueError
        if total < read or total + out != count(usage, "total_tokens"):
            raise ValueError
        if thought is not None and count({"n": thought}, "n") > out:
            raise ValueError
        self.reply.reasoning = thought
        return dict(
            input_tokens=total - read, cache_read_input_tokens=read, cache_creation_input_tokens=0, output_tokens=out
        )

    def elsewhere(self, reason: str) -> str | None:
        """Why this answer may not be from the destination, or None."""
        if self.companies - {self.there.company}:
            return "wrong-provider"
        if self.models - set(self.there.models):
            return "wrong-model"
        if self.altered:
            return "plugin-ran"
        return "unnamed-destination" if reason == "done" and not (self.companies and self.models) else None

    def read(self, response: Any, deadline: float) -> str:
        ended = False

        def readline(limit: int) -> bytes:
            nonlocal ended
            line = response.readline(limit)
            ended = line.startswith(b"data:") and line[5:].strip() == b"[DONE]"
            return b"" if ended else line

        reason = super().read(SimpleNamespace(
            status=response.status, headers=response.headers, read=response.read, readline=readline,
        ), deadline)
        if ended:  # without this last line the connection was cut
            reason = "blocked" if self.refused else FINISHED.get(self.finish, "unknown")
        if problem := self.elsewhere(reason):
            self.reply.problem = problem
            return "wrong-destination"
        if self.models:
            self.reply.actual_model = max(self.models)
        if reason == "done":
            self.piece("".join(self.parts))
        return reason


def request(one: One, model: str, endpoint: str, effort: str | None) -> dict:
    messages = [dict(role="system", content=one.instructions)] if one.instructions else []
    body: dict = dict(
        model=model,
        messages=messages + [dict(role="user", content=one.prompt)],
        # `only` and `order` name the one endpoint. `order` alone would leave private
        # endpoints eligible, and account settings are merged into `only`.
        provider=dict(only=[endpoint], order=[endpoint], allow_fallbacks=False, require_parameters=True),
        # The tag alone also matches the endpoint's dearer priority tier.
        service_tier="default",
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
    effort = asked.effort or ("medium" if "medium" in there.efforts else None)
    if effort and effort not in there.efforts:
        return https.Reply(model, reason="policy", problem="unsupported-effort")
    try:
        prices.price(model, endpoint=endpoint)
    except ValueError:
        return https.Reply(model, reason="no-price")
    return secrets.use(asked.payer, lambda key: https.send(
        Completions(model, there, call.on_event, secrets.stream()), URL,
        {"Authorization": "Bearer " + key, "X-OpenRouter-Metadata": "enabled"},
        request(call.one, model, endpoint, effort), call.deadline, call.on_send,
    ))
