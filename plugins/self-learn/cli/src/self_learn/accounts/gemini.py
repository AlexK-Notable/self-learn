"""Gemini Interactions API, text only (02 §3a.22)."""

from collections.abc import Callable

from . import https, keys, money, prices
from .errors import CallFailed
from .prices import count


class Interactions(https.Stream):
    codes = {
        **dict.fromkeys(
            ("safety", "recitation", "language", "prohibited_content", "spii", "blocklist", "content_blocked"),
            "blocked",
        ),
        **dict.fromkeys(
            (
                "aborted",
                "gateway_timeout",
                "deadline_exceeded",
                "rate_limit_exceeded",
                "unavailable",
                "internal",
                "resource_exhausted",
            ),
            "busy",
        ),
        **dict.fromkeys(("failed_precondition", "unauthenticated", "permission_denied"), "refused-key"),
        **dict.fromkeys(("out_of_range", "invalid_argument", "invalid_request", "parameter_unknown"), "bad-request"),
        "payment_required": "no-money",
        "quota_exceeded": "quota",
        "model_not_found": "no-model",
        "not_found": "unknown",
    }

    def __init__(self, model: str, on_event: Callable[[dict], None] | None):
        super().__init__(model, on_event)
        self.steps: dict[int, str] = {}

    def counts(self, usage: dict) -> dict:
        total = count(usage, "total_input_tokens")
        read = count(usage, "total_cached_tokens", 0)
        out = count(usage, "total_output_tokens", 0) + count(usage, "total_thought_tokens", 0)
        if count(usage, "total_tool_use_tokens", 0):
            self.reply.problem = "unexpected-tool-use"
            raise ValueError
        if total < read or total + out != count(usage, "total_tokens"):
            raise ValueError
        return dict(
            input_tokens=total - read, cache_read_input_tokens=read, cache_creation_input_tokens=0, output_tokens=out
        )

    def event(self, event: dict) -> str | None:
        kind = event.get("event_type")
        if kind == "step.start":
            index, step = count(event, "index"), event["step"]
            if index in self.steps:
                return "unknown"
            self.steps[index] = step["type"]
            if step["type"] == "model_output":
                for item in step.get("content", []):
                    if item["type"] == "text":
                        self.piece(item["text"])
        elif kind == "step.delta":
            if self.steps[count(event, "index")] == "model_output" and event["delta"]["type"] == "text":
                self.piece(event["delta"]["text"])
        elif kind == "interaction.completed":
            result = event["interaction"]
            if result["status"] == "completed":
                return self.complete(result)
            if result["status"] == "incomplete":
                return "cut-off"
            return self.error(result.get("error", {}).get("code"))
        elif kind == "error":
            return self.error(event["error"].get("code"))
        elif kind not in ("interaction.created", "interaction.status_update", "step.stop"):
            return "unknown"
        return None


def send(
    token: money.Token,
    instructions: str,
    prompt: str,
    *,
    wants_json: bool,
    deadline: float,
    on_event: Callable[[dict], None] | None = None,
    on_send: Callable[[], None] | None = None,
) -> https.Reply:
    if len(instructions.encode()) + len(prompt.encode()) > token.size:
        raise CallFailed("The request exceeds its booking.")
    if keys.contains(instructions) or keys.contains(prompt):
        raise CallFailed("A held API key occurs in the request.")
    body = dict(
        model=token.model,
        store=False,
        stream=True,
        service_tier="standard",
        system_instruction=instructions,
        input=prompt,
        cache_control={"mode": "off"},
        generation_config=dict(thinking_level="medium", max_output_tokens=prices.OUTPUT),
    )
    return https.send(
        Interactions(token.model, on_event),
        token,
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        {"x-goog-api-key": keys.get(keys.GEMINI), "Api-Revision": "2026-05-20"},
        body,
        deadline,
        "gemini",
        on_send,
    )
