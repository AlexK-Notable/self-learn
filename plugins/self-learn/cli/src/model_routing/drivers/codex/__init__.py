"""Private, single-turn Codex exec. See README.md for required host proof."""

import re
from datetime import datetime, timezone
from pathlib import Path

from ... import launch
from ...ports import Dispatch, Driver
from ...transport import Reply

_ARGS = (
    "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules",
    "--skip-git-repo-check", "--sandbox", "read-only", "--web-search", "disabled",
    "--no-read-memories", "--no-subagents", "-c", 'approval_policy="never"',
    *(word for feature in ("shell_tool", "unified_exec", "view_image",
                           "image_generation", "multi_agent_v2", "apps", "plugins",
                           "hooks", "memories")
      for word in ("--disable", feature)),
    "-c", 'forced_login_method="chatgpt"', "-c", 'cli_auth_credentials_store="file"',
    "-c", 'model_provider="openai"', "-c", "project_doc_max_bytes=0",
    "-c", "skills.bundled.enabled=false", "-c", "cloud.skills.enabled=false",
    "-c", "orchestrator.mcp.enabled=false",
    "-c", "tools.update_plan.enabled=false", "-c", "tools.experimental_request_user_input.enabled=false",
)


def arguments(model: str, effort: str) -> tuple[str, ...]:
    return (*_ARGS, "--model", model, "--effort", effort, "-")


def driver(*, program: Path, home: Path, verify: launch.Verify | None = None,
           observe: launch.Observe | None = None) -> Driver:
    def run(call: Dispatch) -> Reply:
        model, effort = call.permit.model, call.binding.effort
        if not re.fullmatch(r"gpt-[a-z0-9][a-z0-9.-]*", model) or effort not in (
            "low", "medium", "high", "xhigh", "max"
        ):
            return Reply(model, reason="no-model")
        args = arguments(model, effort)
        prompt = (call.one.instructions + "\n\n" + call.one.prompt).encode()
        return launch.subscription(call, program, home, verify, args, prompt, _decode, codex=True, observe=observe)

    return run


def _reset(message: str) -> float | None:
    # protocol/src/error.rs formats the retry minute in the CLI's local zone (TZ=UTC).
    match = re.search(r"try again at (?:(\w{3}) (\d{1,2})(?:st|nd|rd|th), (\d{4}) )?"
                      r"(\d{1,2}):(\d{2}) (AM|PM)\.", message, re.I)
    if not match:
        return None
    month, day, year, hour, minute, meridiem = match.groups()
    date = datetime.now(timezone.utc).date()
    if not 1 <= int(hour) <= 12 or int(minute) >= 60:
        return None
    if month:
        months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
        by_name = {name: i for i, name in enumerate(months, 1)}
        try:
            date = date.replace(year=int(year), month=by_name[month.title()], day=int(day))
        except (ValueError, KeyError):
            return None
    h = int(hour) % 12 + 12 * (meridiem.upper() == "PM")
    return datetime(date.year, date.month, date.day, h, int(minute), tzinfo=timezone.utc).timestamp()


def _failure(model: str, message: str) -> Reply:
    message = message.removeprefix("Error: ").replace("’", "'")
    if message.startswith("You've hit your usage limit"):
        # policy.matches accepts the exact model. Do not use an opaque limit
        # label as a scope, since that would fail to rest even this model.
        scope = model if message.startswith("You've hit your usage limit for ") else None
        return Reply(model, sent=True, reason="out-of-usage", reset=_reset(message), limited_family=scope)
    if message.startswith("ChatGPT login is required, but an API key"):
        reason = "launch-refused"
    elif message.startswith(("Not logged in.", "Your access token could not be refreshed", "Unauthorized",
                             "unexpected status 401 ")):
        reason = "no-login"
    elif message.startswith("Quota exceeded."):
        reason = "out-of-usage"
    elif message.lower().startswith(("rate limit exceeded", "selected model is at capacity",
                                     "we're currently experiencing high demand")):
        reason = "busy"
    elif "reason: content_filter" in message:
        reason = "blocked"
    elif message.startswith("stream disconnected before completion:"):
        reason = "lost"
    elif message.startswith("Codex ran out of room"):
        reason = "bad-request"
    else:
        reason = "unknown"
    return Reply(model, sent=True, reason=reason)


def _decode(model: str, raw: launch.Result) -> Reply:
    # collect_warning can run before turn.started or after turn.completed.
    rows = [row for row in launch.events(raw.stdout) if not (
        row.get("type") == "item.completed" and row["item"].get("type") == "error"
        and row["item"].get("severity") == "warning"
    )]
    if not rows:
        if raw.stderr and raw.status:
            return _failure(model, raw.stderr.decode().strip())
        return Reply(model, sent=True, reason="lost")
    if rows[-1]["type"] == "turn.failed":
        return _failure(model, rows[-1]["error"]["message"])
    if rows[-1]["type"] == "error":
        return _failure(model, rows[-1]["message"])
    # A transport reconnect emits a top-level error and can still complete.
    rows = [row for row in rows if row["type"] != "error"]
    if (len(rows) < 3 or rows[0]["type"] != "thread.started" or not rows[0]["thread_id"]
            or rows[1] != {"type": "turn.started"}):
        raise ValueError
    if rows[0].keys() != {"type", "thread_id"}:
        return Reply(model, sent=True, reason="launch-refused")
    text = None
    for row in rows[2:]:
        if row["type"] == "turn.completed" and row is rows[-1]:
            if (row.keys() != {"type", "usage"} or row["usage"].keys() - {
                    "input_tokens", "output_tokens", "cached_input_tokens",
                    "cache_write_input_tokens", "reasoning_output_tokens"}):
                return Reply(model, sent=True, reason="launch-refused")
            return launch.answer(model, "" if text is None else text, row["usage"],
                                 cached="cached_input_tokens", thinking="reasoning_output_tokens")
        if row["type"] in ("item.started", "item.updated", "item.completed") and row["item"]["type"] in (
                "tool_call", "command_execution", "file_change", "mcp_tool_call", "web_search", "collab_tool_call"):
            return Reply(model, sent=True, reason="blocked", code="tool-attempt")
        if row["type"] != "item.completed" or row.keys() != {"type", "item"}:
            return Reply(model, sent=True, reason="blocked")
        item = row["item"]
        if item["type"] == "error" and item.get("message", "").startswith("model rerouted:"):
            return Reply(model, sent=True, reason="no-model", problem="unexpected-model")
        if item.keys() - {"id", "type", "text", "phase"}:
            return Reply(model, sent=True, reason="blocked")
        if item["type"] == "reasoning" or (
            item["type"] == "agent_message" and item.get("phase") in ("commentary", "partial_answer")
        ):
            continue
        if item["type"] != "agent_message" or item.get("phase", "final_answer") != "final_answer" or text is not None:
            return Reply(model, sent=True, reason="blocked")
        text = item["text"]
    return Reply(model, sent=True, reason="lost")
