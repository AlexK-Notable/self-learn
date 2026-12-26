"""What each column of the usage database may hold.

Decided column by column, before a row goes to the file, to a waiting file or
anywhere else: a name only from its list, an id only in the shape its maker
gives it, a model only in the shape of a model's name. No column takes free
text. What does not fit is left out and counted under the column's name, never
stored as something else.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from typing import Any

from .context import JOBS, STARTERS, STEPS

PAYERS: dict[str, tuple[bool | None, str]] = {
    "plan": (False, "Your Claude plan. Any dollars given are what the same work costs on an API key."),
    "api-key": (True, "An Anthropic API key."),
    "auth-token": (None, "A token set in ANTHROPIC_AUTH_TOKEN; whom it bills is not known here."),
    "header": (None, "A key or token in ANTHROPIC_CUSTOM_HEADERS; whom it bills is not known here."),
    "bedrock": (True, "Amazon Bedrock."),
    "vertex": (True, "Google Vertex AI."),
    "foundry": (True, "Microsoft Foundry."),
    "gemini": (True, "A Google Gemini API key, for embeddings."),
    "unknown": (None, "Not known."),
}

ENDINGS: dict[str, str] = {
    "ok": "A run that did its work.",
    "partial": "A run that did part of its work.",
    "failed": "A run or a call that failed.",
    "held": "A run that something kept from going on: a limit, a switch, a login.",
    "idle": "A run that found nothing to do.",
    "busy": "A run that found another one going on.",
    "interrupted": "A run or a call that was stopped from outside.",
    "answered": "A call that got its answer.",
    "timed-out": "A call that got no answer in time.",
    "not-started": "A call that was refused before anything was sent.",
}

#: Each job's own word for how a run ended, and which ending it is.
STATUSES: dict[str, str] = {
    **dict.fromkeys(("ok", "applied", "finished", "ran", "initialized", "preview", "dry-run", "reviewed"), "ok"),
    **dict.fromkeys(("partial", "landed-uncommitted", "stopped-ceiling", "a-incomplete"), "partial"),
    **dict.fromkeys(("held", "held-gate", "held-billing", "held-environment", "held-week-done", "disabled", "stopped",
                     "week-closed"), "held"),
    "idle": "idle", "busy": "busy", "too-soon": "held",
    **dict.fromkeys(("failed", "refused", "runaway", "timed-out", "closed", "crashed"), "failed"),
}
#: The limits on model use, by their settings' names, and what they count.
#: Filled with the code that records them.
LIMITS: tuple[str, ...] = ()
UNITS: tuple[str, ...] = ()
#: What the one-time import reads, by its place in the cache.
SOURCES = ("serve.journal", "miner.journal", "miner.runs", "miner.tasks", "steward.journal", "overseer.journal",
           "occasions.runs", "occasions.journal", "occasions.embedding", "titles.journal", "portrait.journal",
           "summaries.journal", "event-logs", "session-copies")
#: Why it left a row out.
LEFT = ("after", "same-second", "said-elsewhere", "unreadable", "unknown-status", "no-call", "nothing-known", "unsettled")
_EXIT = re.compile(r"exit-\d{1,3}")
#: Exceptions that say a run was stopped, not that it went wrong.
_STOPS = frozenset({"KeyboardInterrupt", "SystemExit", "CancelledError", "GeneratorExit", "_Interrupted", "_Stopped",
                    "_StopRequested"})


def ending(status: str | None, raised: str | None) -> str:
    """How a run ended, from its job's own word and what was raised."""
    if raised is not None:
        return "interrupted" if raised in _STOPS else "failed"
    if status is not None and _EXIT.fullmatch(status):
        return "failed"
    return STATUSES.get(status or "ok", "ok")


# ------------------------------------------------------------------ rules

Rule = Callable[[Any], bool]


def _one_of(*names: str) -> Rule:
    known = frozenset(names)
    return lambda v: isinstance(v, str) and v in known


def _like(pattern: str) -> Rule:
    shape = re.compile(pattern)
    return lambda v: isinstance(v, str) and shape.fullmatch(v) is not None


def _whole(v: Any) -> bool:
    return type(v) is int and 0 <= v < 2**53


def _number(v: Any) -> bool:
    return type(v) in (int, float) and math.isfinite(v) and 0 <= v < 1e15


_ID = _like(r"[0-9a-f]{32}")
_TIME = _like(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")
_SESSION = _like(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_DAY = _like(r"\d{4}-\d\d-\d\d")
_FLAG: Rule = lambda v: type(v) is int and v in (0, 1)  # noqa: E731
_KNOWN = _one_of("complete", "partial", "none")
_RATE = _one_of("allowed", "allowed_warning", "rejected")
#: ``opus``, ``claude-opus-5-6[1m]``, ``us.anthropic.claude-...-v1:0``,
#: ``gemini-embedding-2``: the aliases, and each provider's ids, whose parts
#: after the family are numbers. A new kind of name is left out and counted.
_KIND = "(?:opus|sonnet|haiku|fable|mythos)"
_MODEL = _like(
    rf"(?:default|best|opusplan|{_KIND})(?:\[1m\])?"
    r"|(?:(?:(?:us|eu|ap|apac|jp|au|ca|us-gov|global)\.)?anthropic\.)?"
    rf"claude-(?:{_KIND}-\d{{1,2}}(?:-\d{{1,2}})?|\d(?:-\d)?-{_KIND})(?:[-@]\d{{8}}|-latest)?(?:-v\d(?::\d)?)?(?:\[1m\])?"
    r"|gemini-embedding-\d{1,3}|text-embedding-\d{3}")

RULES: dict[str, dict[str, Rule]] = {
    "runs": {
        "id": _ID, "job": _one_of(*JOBS), "own_id": _like(r"(?:run-)?[0-9a-f]{8,32}"), "parent_run_id": _ID,
        "started_by": _one_of(*STARTERS), "work_date": _DAY, "started_at": _TIME, "ended_at": _TIME,
        "ending": _one_of(*ENDINGS), "job_status": lambda v: isinstance(v, str) and (v in STATUSES or bool(_EXIT.fullmatch(v))),
        "pid": _whole, "import_id": _whole,
    },
    "calls": {
        "id": _ID, "run_id": _ID, "job": _one_of(*JOBS), "step": _one_of(*STEPS), "kind": _one_of("session", "embedding"),
        "request_id": _ID, "attempt": lambda v: _whole(v) and v >= 1, "model_asked": _MODEL, "payer": _one_of(*PAYERS),
        "key_source": _one_of("none", "ANTHROPIC_API_KEY", "apiKeyHelper", "managed-key", "user", "project", "org",
                              "temporary", "oauth"),
        "started_at": _TIME, "ended_at": _TIME, "duration_ms": _whole, "api_ms": _whole, "ending": _one_of(*ENDINGS),
        "failure": _one_of("exit", "timeout", "not-found", "os-error", "unavailable", "http", "network"),
        "failure_class": _one_of("transient", "safeguard", "environment", "content", "unclassified"),
        "result_subtype": _one_of("success", "error_max_turns", "error_max_budget_usd", "error_during_execution",
                                  "error_max_structured_output_retries"),
        "http_status": lambda v: _whole(v) and 100 <= v < 600, "usable": _FLAG,
        "claude_session_id": _SESSION, "resumed": _FLAG, "goes_on_with": _SESSION,
        "session_total_usd": _number, "reported_usd": _number, "cost_known": _KNOWN, "tokens_known": _KNOWN,
        "usage_from": _one_of("result", "messages", "response", "journal", "none"), "turns": _whole,
        "tool_calls": _whole, "tool_denials": _whole, "items": _whole, "prompt_chars": _whole,
        "covers": lambda v: _whole(v) and v >= 1, "import_id": _whole,
    },
    "call_models": {
        "call_id": _ID, "slot": _whole, "model": _MODEL, "role": _one_of("answer", "side", "unknown"),
        **dict.fromkeys(("input_tokens", "cache_write_5m", "cache_write_1h", "cache_write_other", "cache_read",
                         "output_tokens", "web_searches"), _whole),
        "reported_usd": _number, "estimated_usd": _number, "price_list": _DAY,
    },
    "limit_checks": {
        "id": _ID, "run_id": _ID, "limit_name": _one_of(*LIMITS), "call_id": _ID,
        "item_id": _like(r"(?:[a-z]{2,8}-)?[0-9a-f]{4,32}"), "at": _TIME, "period_start": _TIME, "period_end": _TIME,
        "value": _number, "value_from": _one_of("config", "env", "override", "default", "fixed"),
        "used_before": _number, "used_after": _number, "filled": _FLAG, "reached": _FLAG, "left_undone": _whole,
        "left_unit": _one_of(*UNITS), "left_as": _one_of("waits", "dropped", "shortened"), "import_id": _whole,
    },
    "plan_windows": {
        "id": _ID, "call_id": _ID, "at": _TIME,
        "plan_window": _one_of("five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet", "overage"),
        "status": _RATE, "used_fraction": _number, "resets_at": _TIME, "overage_status": _RATE,
    },
    "period_totals": {
        "id": _ID, "job": _one_of(*JOBS), "step": _one_of(*STEPS), "payer": _one_of(*PAYERS), "period_start": _TIME,
        "period_end": _TIME, "reported_usd": _number, "estimated_usd": _number, "input_tokens": _whole,
        "covers": _whole, "import_id": _whole,
    },
    "imports": {
        "id": _whole, "source": _one_of(*SOURCES), "imported_at": _TIME, "before": _TIME, "rows_read": _whole,
        "rows_added": _whole, "rows_left": _whole, "left_because": _one_of(*LEFT),
    },
    "imported_sessions": {"claude_session_id": _SESSION, "import_id": _whole},
    #: Not a table: what a job says afterwards of an answer it was given.
    "usable": {"request_id": _ID, "attempt": _whole, "usable": _FLAG},
}
#: Counted here, so a waiting file may hold such a row too.
RULES["refused_values"] = {"column_name": _one_of(*(f"{t}.{c}" for t, columns in RULES.items() for c in columns)), "last_at": _TIME}
#: What stands in where a name is needed and the one given is on no list.
_INSTEAD = {"job": "unknown", "step": "unknown", "started_by": "unknown", "payer": "unknown"}


def fitting(table: str, row: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """*row* with only what its columns may hold, and the names of the columns
    whose value was left out."""
    rules, kept, refused = RULES[table], {}, []
    for name, value in row.items():
        value = int(value) if isinstance(value, bool) else value
        if value is None or rules[name](value):
            kept[name] = value
        else:
            kept[name] = _INSTEAD.get(name)
            refused.append(f"{table}.{name}")
    return kept, refused
