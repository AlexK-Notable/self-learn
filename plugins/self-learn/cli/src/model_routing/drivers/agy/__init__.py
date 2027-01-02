"""One Gemini job via the official Antigravity CLI. See README.md before use."""

import json
import re
import time
from datetime import datetime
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


def driver(*, program: Path, home: Path, verify: launch.Verify | None = None) -> Driver:
    def run(call: Dispatch) -> Reply:
        model = call.permit.model
        match = _GEMINI.fullmatch(model)
        if not match or "orchestrator" in model or call.binding.effort not in (None, match[1]):
            return Reply(model, reason="no-model")
        ms = max(1, int((call.deadline - time.monotonic()) * 1000))
        args = ("--no-server", "--input-format", "stream-json", "--output-format", "stream-json",
                "--disable-slash-commands", "--sandbox", "--agent", "one-answer",
                "--settings", _SETTINGS, "--model", model, "--print-timeout", f"{ms}ms")
        content = call.one.instructions + "\n\n" + call.one.prompt
        line = json.dumps({"event": "user", "message": {"content": content}}) + "\n"
        return launch.subscription(call, program, home, verify, args, line.encode(), _decode)

    return run


def _failure(model: str, message: str) -> Reply:
    # The CLI documents an error string, not a stable quota code. Match only
    # explicit evidence. In particular, a bare 429 doesn't identify a window.
    lower = message.lower()
    if lower.startswith(("weekly quota exhausted", "five-hour quota exhausted", "5-hour quota exhausted")):
        reset = None
        if match := re.search(r"resets at (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)", message):
            reset = datetime.fromisoformat(match[1]).timestamp()
        return Reply(model, sent=True, reason="out-of-usage", reset=reset)
    if lower.startswith(("unauthenticated", "not signed in", "sign-in required")):
        reason = "no-login"
    elif lower.startswith(("rate limit exceeded", "too many requests")):
        reason = "busy"
    elif lower.startswith(("content blocked", "blocked by safety")):
        reason = "blocked"
    elif lower.startswith("invalid model selection"):
        reason = "no-model"
    elif lower.startswith(("deadline exceeded", "print timeout")):
        reason = "timed-out"
    else:
        reason = "unknown"
    return Reply(model, sent=True, reason=reason)


def _decode(model: str, raw: launch.Result) -> Reply:
    rows = launch.events(raw.stdout)
    if not rows:
        if raw.stderr and raw.status:
            return _failure(model, raw.stderr.decode().strip())
        return Reply(model, sent=True, reason="lost")
    first, last = rows[0], rows[-1]
    if last["event"] != "result":
        return Reply(model, sent=True, reason="lost")
    result = last["result"]
    if result["status"] == "ERROR":
        return _failure(model, result["error"])
    if result["status"] != "SUCCESS":
        return Reply(model, sent=True, reason="unknown")
    init = first["init"]
    if (first["event"] != "init" or first.keys() != {"event", "conversation_id", "init"}
            or init.keys() - {"model", "agent", "tools", "cwd", "permission_mode"}
            or init.get("agent") != "one-answer" or init.get("tools") != []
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
        if (step["conversation_id"] != session or step["state"] not in ("ACTIVE", "DONE")
                or step["step_type"] not in ("user_input", "agent_response", "checkpoint")
                or step.keys() - {"conversation_id", "step_index", "state", "step_type",
                                  "text_delta", "duration_seconds", "usage"}):
            return Reply(model, sent=True, reason="blocked")
    return launch.answer(model, result["response"], result["usage"],
                         cached="cache_read_tokens", thinking="thinking_tokens")
