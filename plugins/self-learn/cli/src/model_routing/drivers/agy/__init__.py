"""One Gemini job via the official Antigravity CLI. See README.md before use."""

import json
import re
import time
from pathlib import Path

from ... import launch
from ...ports import Dispatch, Driver
from ...transport import Reply

_SETTINGS = json.dumps({
    "modelProvider": "", "useG1Credits": False, "historySize": 0, "agentMode": "",
    "allowNonWorkspaceAccess": False,
    "permissions": {"deny": ["command(*)", "read_file(*)", "write_file(*)", "read_url(*)",
                             "execute_url(*)", "mcp(*)"]},
})
# Use the full catalogue slug including effort. Never pass a second selector.
_GEMINI = re.compile(r"gemini-(?:\d+(?:\.\d+)?-)?[a-z][a-z0-9-]*-(low|medium|high|xhigh|max)")


def arguments(model: str, ms: int | str) -> tuple[str, ...]:
    return ("--no-server", "--input-format", "stream-json", "--output-format", "stream-json",
            "--disable-slash-commands", "--sandbox", "--agent", "one-answer",
            "--settings", _SETTINGS, "--model", model, "--print-timeout", f"{ms}ms")


def driver(*, program: Path, home: Path, verify: launch.Verify | None = None,
           bus_address: str = launch.DEFAULT_BUS, observe: launch.Observe | None = None) -> Driver:
    if not bus_address.strip() or "\0" in bus_address:
        raise ValueError("An explicit D-Bus address is required.")

    def run(call: Dispatch) -> Reply:
        model = call.permit.model
        match = _GEMINI.fullmatch(model)
        if not match or "orchestrator" in model or call.binding.effort not in (None, match[1]):
            return Reply(model, reason="no-model")
        ms = max(1, int((call.deadline - time.monotonic()) * 1000))
        args = arguments(model, ms)
        content = call.one.instructions + "\n\n" + call.one.prompt
        line = json.dumps({"event": "user", "message": {"content": content}}) + "\n"
        return launch.subscription(call, program, home, verify, args, line.encode(), _decode,
                                   bus_address=bus_address, observe=observe)

    return run


def _failure(model: str, error: dict, result: dict, notices: list[str]) -> Reply:
    # agy 1.6.7 printmode.agentErrorPayload and the headless changelog.
    # A resource shortage alone does not identify a subscription window.
    status = error.get("status", "").upper().replace("_", "")
    code = error.get("error_code")
    finish = result.get("finished_reason")
    if status == "UNAUTHENTICATED" or code in (401, 16):
        reason = "no-login"
    elif status == "DEADLINEEXCEEDED" or code == 4 or finish == "print_timeout":
        reason = "timed-out"
    elif finish == "interrupted":
        reason = "cancelled"
    elif status == "UNAVAILABLE" or code in (14, 503):
        reason = "busy"
    else:
        reason = "unknown"
        for message in (error.get("short_error", ""), result.get("error", ""), *notices):
            lower = message.lower()
            if any(word in lower for word in ("5-hour usage limit reached", "individual quota reached",
                                              "agent model quota exhausted.")):
                reason = "out-of-usage"
            elif "authentication required" in lower or "authentication expired." in lower:
                reason = "no-login"
            elif "the response was blocked by content safety filters." in lower:
                reason = "blocked"
            elif "invalid model selection" in lower:
                reason = "no-model"
            elif "print timeout after " in lower:
                reason = "timed-out"
            if reason != "unknown":
                break
        if reason == "unknown" and (status == "RESOURCEEXHAUSTED" or code in (8, 429)):
            if error.get("retryable") is True:
                reason = "busy"
            elif error.get("retryable") is False:
                reason = "out-of-usage"
    return Reply(model, sent=True, reason=reason, retry=error.get("retryable") is not False)


def _decode(model: str, raw: launch.Result) -> Reply:
    notices = []
    error = None
    for line in raw.stderr.splitlines():
        if line.startswith(b"AGY_ERROR:"):
            error, = launch.events(line.removeprefix(b"AGY_ERROR:"))
        else:
            notices.append(line.decode(errors="replace"))
    rows = launch.events(raw.stdout)
    result = rows[-1]["result"] if rows and rows[-1].get("event") == "result" else None
    failed = result is not None and (result.get("status") != "SUCCESS" or result.get("finished_reason"))
    if error is not None or failed or (raw.status and notices):
        return _failure(model, error or {}, result or {}, notices)
    if result is None:
        return Reply(model, sent=True, reason="lost")
    first, last = rows[0], rows[-1]
    init = first["init"]
    if (first["event"] != "init" or first.keys() != {"event", "conversation_id", "init"}
            or init.keys() - {"model", "agent", "tools", "cwd", "permission_mode"}
            or init.get("agent") != "one-answer" or init.get("tools", []) != []
            or init.get("permission_mode") != "request-review"
            or last.keys() != {"event", "result"} or result.keys() - {
                "conversation_id", "status", "response", "num_turns", "duration_seconds", "usage"}
            or result["usage"].keys() - {
                "input_tokens", "output_tokens", "cache_read_tokens", "thinking_tokens", "total_tokens"}):
        return Reply(model, sent=True, reason="launch-refused")
    if init["model"] != model:
        return Reply(model, sent=True, reason="no-model", problem="unexpected-model")
    session = first["conversation_id"]
    if (not session or session != result["conversation_id"] or type(result["num_turns"]) is not int
            or result["num_turns"] != 1):
        raise ValueError
    for row in rows[1:-1]:
        if row["event"] != "step_update" or row.keys() != {"event", "step_update"}:
            return Reply(model, sent=True, reason="blocked")
        step = row["step_update"]
        if (step["conversation_id"] == session and step["state"] in ("ACTIVE", "DONE")
                and step["step_type"] in ("tool", "tool_call")):
            return Reply(model, sent=True, reason="blocked", code="tool-attempt")
        if (step["conversation_id"] != session or step["state"] not in ("ACTIVE", "DONE")
                or step["step_type"] not in ("user_input", "agent_response", "checkpoint")
                or step.keys() - {"conversation_id", "step_index", "state", "step_type",
                                  "text_delta", "duration_seconds", "usage"}):
            return Reply(model, sent=True, reason="blocked")
    return launch.answer(model, result["response"], result["usage"],
                         cached="cache_read_tokens", thinking="thinking_tokens")
