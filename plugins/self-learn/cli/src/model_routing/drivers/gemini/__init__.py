"""Gemini Interactions API, text only (02 §3a.22)."""

from collections.abc import Callable

from ... import transport as https, prices
from ...ports import Dispatch
from ...redaction import Stream as Scrubber
from ...prices import count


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

    def __init__(self, model: str, on_event: Callable[[dict], None] | None, cleaner: Scrubber):
        super().__init__(model, on_event, cleaner)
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
        self.reply.reasoning = usage.get("total_thought_tokens")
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
    model: str, key: str, cleaner: Scrubber,
    instructions: str,
    prompt: str,
    *,
    wants_json: bool,
    deadline: float,
    on_event: Callable[[dict], None] | None = None,
    on_send: Callable[[], None] | None = None,
) -> https.Reply:
    body = dict(
        model=model,
        store=False,
        stream=True,
        service_tier="standard",
        system_instruction=instructions,
        input=prompt,
        cache_control={"mode": "off"},
        generation_config=dict(thinking_level="medium", max_output_tokens=prices.OUTPUT),
    )
    return https.send(
        Interactions(model, on_event, cleaner),
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        {"x-goog-api-key": key, "Api-Revision": "2026-05-20"},
        body,
        deadline,
        on_send,
    )


def run(call: "Dispatch") -> https.Reply:
    secrets = call.secrets
    assert secrets is not None
    one = call.one
    return secrets.use(call.binding.payer, lambda key: send(
        call.permit.model, key, secrets.stream(), one.instructions, one.prompt,
        wants_json=one.output == "json_object", deadline=call.deadline,
        on_event=call.on_event, on_send=call.on_send,
    ))
