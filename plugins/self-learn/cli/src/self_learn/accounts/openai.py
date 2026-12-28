"""OpenAI Responses API, text only (02 §3a.22)."""

import re
from collections.abc import Callable

from . import https, keys, money, prices
from .errors import CallFailed
from .prices import count


class Responses(https.Stream):
    codes = {
        **dict.fromkeys(
            (
                "credit_balance_exhausted",
                "organization_spend_limit_exceeded",
                "project_spend_limit_exceeded",
                "api_key_spend_limit_exceeded",
                "insufficient_quota",
            ),
            "no-money",
        ),
        **dict.fromkeys(("rate_limit_exceeded", "server_error", "overloaded", "slow_down"), "busy"),
        **dict.fromkeys(
            (
                "invalid_request",
                "parameter_unknown",
                "out_of_range",
                "invalid_request_error",
                "context_length_exceeded",
            ),
            "bad-request",
        ),
        "model_not_found": "no-model",
        "invalid_api_key": "refused-key",
        "permission_denied": "refused-key",
        "content_filter": "blocked",
        "content_policy_violation": "blocked",
    }

    def counts(self, usage: dict) -> dict:
        total, out = count(usage, "input_tokens"), count(usage, "output_tokens")
        detail = usage["input_tokens_details"]
        read, write = count(detail, "cached_tokens"), count(detail, "cache_write_tokens")
        if "cache_write_tokens_details" in detail:
            split = detail["cache_write_tokens_details"]
            if count(split, "ttl_12h_tokens"):
                self.reply.problem = "unexpected-12h-write"
                raise ValueError
            if count(split, "ttl_30m_tokens") != write:
                raise ValueError
        if total < read + write or total + out != count(usage, "total_tokens"):
            raise ValueError
        if count(usage.get("output_tokens_details") or {}, "reasoning_tokens", 0) > out:
            raise ValueError
        return dict(
            input_tokens=total - read - write,
            cache_read_input_tokens=read,
            cache_creation_input_tokens=write,
            cache_creation={"ttl_30m_tokens": write},
            output_tokens=out,
        )

    def provider_error(self, error: dict) -> str:
        if error.get("code") is None and error.get("type") == "invalid_request_error":
            return self.error("invalid_request_error")
        return super().provider_error(error)

    def event(self, event: dict) -> str | None:
        kind = event.get("type")
        if kind == "response.output_text.delta":
            self.piece(event["delta"])
        elif kind == "response.refusal.delta":
            return "blocked"
        elif kind == "error":
            return self.error(event.get("code"))
        elif kind == "response.failed":
            return self.provider_error(event["response"]["error"])
        elif kind == "response.incomplete":
            why = event["response"]["incomplete_details"].get("reason")
            return {"content_filter": "blocked", "max_output_tokens": "cut-off"}.get(why, "unknown")
        elif kind == "response.completed":
            result = event["response"]
            return self.complete(result) if result["status"] == "completed" else "unknown"
        elif kind not in (
            "response.created",
            "response.in_progress",
            "response.output_item.added",
            "response.output_item.done",
            "response.content_part.added",
            "response.content_part.done",
            "response.output_text.done",
            "response.queued",
        ):
            return "unknown"
        return None


def send(
    token: money.Token,
    instructions: str,
    prompt: str,
    *,
    wants_json: bool,
    cache_prefix: str | None = None,
    deadline: float,
    on_event: Callable[[dict], None] | None = None,
    on_send: Callable[[], None] | None = None,
) -> https.Reply:
    if len(instructions.encode()) + len(prompt.encode()) > token.size:
        raise CallFailed("The request exceeds its booking.")
    if keys.contains(instructions) or keys.contains(prompt):
        raise CallFailed("A held API key occurs in the request.")
    body: dict = dict(
        model=token.model,
        store=False,
        stream=True,
        service_tier="default",
        input=[dict(role="developer", content=instructions), dict(role="user", content=prompt)],
        reasoning={"effort": "medium"},
        max_output_tokens=prices.OUTPUT,
        prompt_cache_options={"mode": "explicit"},
    )
    # None leaves one-offs uncached. An empty prefix shares the developer
    # message alone. Only the provider knows the rendered token count.
    if cache_prefix is not None and instructions:
        def marked(text: str) -> dict:
            return dict(type="input_text", text=text, prompt_cache_breakpoint={"mode": "explicit"})

        body["input"][0]["content"] = [marked(instructions)]
        if cache_prefix and prompt.startswith(cache_prefix) and len(cache_prefix) < len(prompt):
            body["input"][1]["content"] = [
                marked(cache_prefix), dict(type="input_text", text=prompt[len(cache_prefix):])
            ]
    if wants_json and re.search(r"\bJSON\b", instructions, re.I):
        body["text"] = {"format": {"type": "json_object"}}
    return https.send(
        Responses(token.model, on_event),
        token,
        "https://api.openai.com/v1/responses",
        {"Authorization": "Bearer " + keys.get(keys.OPENAI)},
        body,
        deadline,
        "openai",
        on_send,
    )
