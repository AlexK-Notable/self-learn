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
from typing import Any, NamedTuple

from .context import JOBS, STARTERS, STEPS

PAYERS: dict[str, tuple[bool | None, str]] = {
    "plan": (False, "Your Claude plan. Any dollars given are what the same work costs on an API key."),
    "api-key": (True, "An Anthropic API key."),
    "auth-token": (None, "A token set in ANTHROPIC_AUTH_TOKEN; whom it bills is not known here."),
    "header": (None, "A key or token in ANTHROPIC_CUSTOM_HEADERS; whom it bills is not known here."),
    "bedrock": (True, "Amazon Bedrock."),
    "vertex": (True, "Google Vertex AI."),
    "foundry": (True, "Microsoft Foundry."),
    "gemini": (True, "A Google Gemini API key, for answers and embeddings."),
    "codex": (False, "The ChatGPT login in the private Codex home."),
    "agy": (False, "The Google login in the private Antigravity home."),
    "openrouter": (True, "An OpenRouter API key."),
    "openai": (True, "An OpenAI API key."),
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


class Limit(NamedTuple):
    """What a setting that bounds model work counts, over what, and what is
    left undone when it is reached."""

    unit: str
    per: str
    left: str


#: By the settings' own names. Their words are `settings_plain`'s.
LIMITS: dict[str, Limit] = {
    "miner.max_sessions_per_run": Limit("sessions", "run", "sessions"),
    "miner.max_run_usd": Limit("usd", "run", "sessions"),
    "miner.parallel": Limit("calls", "moment", "sessions"),
    "miner.cap_max": Limit("lessons", "run", "lessons"),
    "miner.cap_per_session": Limit("lessons", "session", "lessons"),
    "miner.pending_gate": Limit("lessons", "moment", "sessions"),
    "miner.read_tokens": Limit("tokens", "item", "sessions"),
    "miner.spine_tokens": Limit("tokens", "item", "sessions"),
    "miner.tasks_per_night": Limit("tasks", "night", "tasks"),
    "miner.tasks_checked_per_night": Limit("tasks", "night", "tasks"),
    "miner.tasks_tries": Limit("tries", "item", "tasks"),
    "miner.failed_runs_per_night": Limit("runs", "night", "runs"),
    "occasions.calls_per_night": Limit("calls", "run", "pieces"),
    "occasions.pieces_per_call": Limit("pieces", "call", "pieces"),
    "occasions.shortlist_keep": Limit("lessons", "night", "lessons"),
    "occasions.shortlist_secs": Limit("seconds", "run", "pieces"),
    "occasions.shortlist_hold_back": Limit("percent", "run", "pieces"),
    "occasions.wait_days": Limit("days", "item", "pieces"),
    "occasions.checks_per_call": Limit("findings", "call", "findings"),
    "occasions.search_calls": Limit("calls", "run", "lessons"),
    "occasions.question_calls": Limit("calls", "night", "lessons"),
    "occasions.parallel": Limit("calls", "moment", "calls"),
    "accounts.openrouter_monthly_usd": Limit("usd", "month", "calls"),
    "accounts.openai_monthly_usd": Limit("usd", "month", "calls"),
    "accounts.gemini_monthly_usd": Limit("usd", "month", "calls"),
    "occasions.api_monthly_usd": Limit("usd", "month", "calls"),
    "occasions.embed_monthly_usd": Limit("usd", "month", "requests"),
    "user_model.stretches_per_night": Limit("stretches", "run", "stretches"),
    "user_model.predictions_per_night": Limit("predictions", "run", "predictions"),
    "user_model.upkeep_calls_per_night": Limit("calls", "run", "conclusions"),
    "user_model.miss_calls_per_night": Limit("calls", "run", "predictions"),
    "user_model.miss_tries": Limit("tries", "item", "predictions"),
    "user_model.cases_per_night": Limit("cases", "night", "cases"),
    "user_model.rethink_after_moments": Limit("moments", "moment", "runs"),
    "user_model.rethink_after_days": Limit("days", "moment", "runs"),
    "user_model.rethink_tries": Limit("tries", "run", "runs"),
    "user_model.sorted_per_night": Limit("conclusions", "run", "conclusions"),
    "user_model.sorting_calls_per_night": Limit("calls", "night", "conclusions"),
    "user_model.tries": Limit("tries", "item", "items"),
    "user_model.findings_calls_per_night": Limit("calls", "night", "calls"),
    "user_model.findings_calls_by_hand": Limit("calls", "day", "calls"),
    "user_model.findings_runs_per_week": Limit("runs", "week", "runs"),
    "user_model.findings_tries": Limit("tries", "item", "findings"),
    "worker.batch_cap": Limit("lessons", "call", "lessons"),
    "worker.tries_per_lesson": Limit("tries", "item", "lessons"),
    "steward.packet_size": Limit("lessons", "call", "lessons"),
    "steward.turns_per_lesson": Limit("steps", "call", "calls"),
    "steward.cooldown_secs": Limit("seconds", "moment", "runs"),
    "runs.attempt_cap": Limit("tries", "item", "items"),
    "premises.changed_per_night": Limit("rules", "run", "rules"),
    "premises.backfill_per_night": Limit("rules", "run", "rules"),
    "premises.rotation_per_night": Limit("rules", "run", "rules"),
    "overseer.max_model_calls": Limit("calls", "run", "calls"),
    "overseer.script_reviews_per_run": Limit("reviews", "run", "reviews"),
    "scripts.reviews_per_day": Limit("reviews", "day", "reviews"),
    "ask.at_once": Limit("calls", "moment", "calls"),
    "titles.tries": Limit("tries", "item", "titles"),
    "sdk.max_turns.worker": Limit("steps", "call", "calls"),
    "sdk.max_turns.analyst": Limit("steps", "call", "calls"),
    "sdk.max_turns.miner": Limit("steps", "call", "calls"),
    "sdk.max_turns.steward": Limit("steps", "call", "calls"),
    "sdk.max_turns.overseer": Limit("steps", "call", "calls"),
    "sdk.max_turns.ask": Limit("steps", "call", "calls"),
    "sdk.max_budget_usd": Limit("usd", "call", "calls"),
    "pane.max_turns": Limit("steps", "call", "calls"),
    "pane.max_budget_usd": Limit("usd", "session", "calls"),
}
UNITS = tuple(sorted({k.left for k in LIMITS.values()}))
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
#: Ones that say another run was going on.
_BUSY = frozenset({"Busy", "TitlePassBusy"})


def ending(status: str | None, raised: str | None) -> str:
    """How a run ended, from its job's own word and what was raised."""
    if raised is not None:
        return "interrupted" if raised in _STOPS else "busy" if raised in _BUSY else "failed"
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


def count(v: Any) -> bool:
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
    r"|(?:gpt-6(?:-luna|\.1-terra|\.2-sol|\.3-astra)|gemini-(?:3\.5-flash-lite|helium|4-neon|4-carbon))"
    r"(?:-(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|v?[0-9]{1,8}(?:\.[0-9]{1,4}){0,3}))?"
    r"|meta/muse-ember-1\.1(?:-20261208)?|gemini-4-neon-medium"
    r"|gemini-embedding-\d{1,3}|text-embedding-\d{3}")

RULES: dict[str, dict[str, Rule]] = {
    "runs": {
        "id": _ID, "job": _one_of(*JOBS), "own_id": _like(r"(?:f?run-)?[0-9a-f]{8,32}"), "parent_run_id": _ID,
        "started_by": _one_of(*STARTERS), "work_date": _DAY, "started_at": _TIME, "ended_at": _TIME,
        "ending": _one_of(*ENDINGS), "job_status": lambda v: isinstance(v, str) and (v in STATUSES or bool(_EXIT.fullmatch(v))),
        "pid": count, "import_id": count,
    },
    "call_routes": {
        "request_id": _ID, "seq": lambda v: count(v) and v >= 1, "run_id": _ID, "step": _one_of(*STEPS),
        "at": _TIME, "account": _one_of("anthropic-key", "openai", "plan", "gemini", "openrouter", "agy", "codex"),
        "tier": _one_of("small", "standard", "strong"),
        "model": lambda v: _MODEL(v) or v in ("meta/muse-ember-1.1~google-vertex/global", "gpt-6.2-sol~medium"),
        "result": _one_of("answered", "failed", "skipped"), "call_id": _ID,
        "reason": _one_of("policy", "no-key", "not-confirmed", "not-opened", "no-price", "would-bill",
                          "payer-unknown", "secret-scan", "kept-to-plan", "limit", "provider-limit", "record",
                          "resting", "launch-refused", "lost", "busy", "no-money", "out-of-usage", "refused-key", "no-login",
                          "no-claude-code", "no-model", "cut-off", "blocked", "no-text", "bad-request",
                          "held-key", "timed-out", "quota", "unknown", "wrong-destination", "cancelled",
                          "no-program", "no-home", "unproved", "no-destination", "unchecked"),
    },
    "calls": {
        "id": _ID, "run_id": _ID, "job": _one_of(*JOBS), "step": _one_of(*STEPS), "kind": _one_of("session", "embedding"),
        "request_id": _ID, "attempt": lambda v: count(v) and v >= 1, "model_asked": _MODEL, "payer": _one_of(*PAYERS),
        "key_source": _one_of("none", "ANTHROPIC_API_KEY", "apiKeyHelper", "managed-key", "user", "project", "org",
                              "temporary", "oauth"),
        "started_at": _TIME, "ended_at": _TIME, "duration_ms": count, "api_ms": count, "ending": _one_of(*ENDINGS),
        "failure": _one_of("exit", "timeout", "not-found", "os-error", "unavailable", "http", "network"),
        "failure_class": _one_of("transient", "safeguard", "environment", "content", "unclassified"),
        "result_subtype": _one_of("success", "error_max_turns", "error_max_budget_usd", "error_during_execution",
                                  "error_max_structured_output_retries"),
        "http_status": lambda v: count(v) and 100 <= v < 600, "usable": _FLAG,
        "claude_session_id": _SESSION, "resumed": _FLAG, "goes_on_with": _SESSION,
        "session_total_usd": _number, "reported_usd": _number, "cost_known": _KNOWN, "tokens_known": _KNOWN,
        "usage_from": _one_of("result", "messages", "response", "journal", "none"), "turns": count,
        "tool_calls": count, "tool_denials": count, "items": count, "prompt_chars": count,
        "covers": lambda v: count(v) and v >= 1, "import_id": count,
    },
    "call_models": {
        "call_id": _ID, "slot": count, "model": _MODEL, "role": _one_of("answer", "side", "unknown"),
        **dict.fromkeys(("input_tokens", "cache_write_5m", "cache_write_1h", "cache_write_other", "cache_read",
                         "output_tokens", "web_searches"), count),
        "reported_usd": _number, "estimated_usd": _number, "price_list": _DAY,
    },
    "limit_checks": {
        "id": _ID, "run_id": _ID, "limit_name": _one_of(*LIMITS), "step": _one_of(*STEPS), "call_id": _ID,
        "item_id": _like(r"(?:[a-z]{2,8}-)?[0-9a-f]{4,32}"), "at": _TIME, "period_start": _TIME, "period_end": _TIME,
        "value": _number, "value_from": _one_of("config", "env", "override", "default", "fixed"),
        "used_before": _number, "used_after": _number, "filled": _FLAG, "reached": _FLAG, "left_undone": count,
        "left_unit": _one_of(*UNITS), "left_as": _one_of("waits", "dropped", "shortened"), "import_id": count,
    },
    "plan_windows": {
        "id": _ID, "call_id": _ID, "at": _TIME,
        "plan_window": _one_of("five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet", "overage"),
        "status": _RATE, "used_fraction": _number, "resets_at": _TIME, "overage_status": _RATE,
    },
    "period_totals": {
        "id": _ID, "job": _one_of(*JOBS), "step": _one_of(*STEPS), "payer": _one_of(*PAYERS), "period_start": _TIME,
        "period_end": _TIME, "reported_usd": _number, "estimated_usd": _number, "input_tokens": count,
        "covers": count, "import_id": count,
    },
    "imports": {
        "id": count, "source": _one_of(*SOURCES), "imported_at": _TIME, "before": _TIME, "rows_read": count,
        "rows_added": count, "rows_left": count, "left_because": _one_of(*LEFT),
    },
    "imported_sessions": {"claude_session_id": _SESSION, "import_id": count},
    #: Not a table: what a job says afterwards of an answer it was given.
    "usable": {"request_id": _ID, "attempt": count, "usable": _FLAG},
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
