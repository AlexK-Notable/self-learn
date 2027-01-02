"""The rows of runs and calls, made from what the jobs and Claude Code say.

A call's row is saved before anything is sent and once more when it is over,
each time in one short attempt that waits for nobody. Everything here is
caught: a mistake in the record costs a row, never the work it is about.
"""

from __future__ import annotations

import functools
import os
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, ParamSpec, cast

from . import db, limits, shape
from .context import STEPS, Run, Tag, by_hand, current, current_step, fits, new_request, same_ledger

__all__ = ["Call", "call", "embedding", "estimate_again", "nothing", "payer", "payer_of", "refused", "run_row", "usable"]

_P = ParamSpec("_P")
#: What `ask.payer` calls whoever pays when the plan does not.
_PAYERS = {"Amazon Bedrock": "bedrock", "Google Vertex AI": "vertex", "Microsoft Foundry": "foundry",
           "ANTHROPIC_API_KEY": "api-key", "ANTHROPIC_AUTH_TOKEN": "auth-token", "ANTHROPIC_CUSTOM_HEADERS": "header"}
_COUNTS = ("input_tokens", "cache_write_5m", "cache_write_1h", "cache_write_other", "cache_read", "output_tokens")


def _never_fails(fn: Callable[_P, None]) -> Callable[_P, None]:
    @functools.wraps(fn)
    def inner(*args: _P.args, **kwargs: _P.kwargs) -> None:
        try:
            fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 -- see the module
            db._say(f"something about a call was not understood ({type(exc).__name__})")  # noqa: SLF001

    return inner


def _of(run: Run) -> dict[str, Any]:
    over = run.ended_at is not None
    return {
        "id": run.id, "job": run.job, "own_id": run.own_id, "parent_run_id": run.parent_id, "started_by": run.started_by,
        "work_date": run.work_date, "started_at": db.stamp(run.started_at),
        "ended_at": db.stamp(run.ended_at) if run.ended_at else None,
        "ending": shape.ending(run.status, run.raised) if over else None, "job_status": run.status, "pid": run.pid,
    }


def _checks(run: Run) -> list[db.Row]:
    """What was noted about limits since the last save. A pop is safe with
    other threads of the run adding to it."""
    rows: list[db.Row] = []
    while run.checks:
        try:
            rows.append(("limit_checks", run.checks.popleft()))
        except IndexError:
            break
    return rows


def run_row(run: Run) -> None:
    """Save *run* as it stands. One without a ledger is nobody's."""
    if run.home is not None:
        db.save(run.home, [("runs", _of(run)), *_checks(run)], soon=run.ended_at is None)


def payer(env: Mapping[str, str], provider: str = "anthropic") -> str:
    """Who is billed for a session started with *env*, its whole environment,
    by the one decision of `ask.payer`. *provider*: the one that is set, where
    its switches are not in *env* yet."""
    from .. import ask

    found = ask.payer(env, provider)
    return "plan" if found is None else _PAYERS.get(found.name, "unknown")


def payer_of(spec: Any) -> str:
    """Who would be billed for a session that has not been started."""
    from ..provider import ProviderRefused, resolve

    try:
        try:
            from ..invocation_sdk import backend
        except ImportError:  # the Agent SDK is not there, which may be why it was not started
            from ..accounts import money

            env = {**dict(spec.extra_env), **money.child_env(spec.settings_home, spec.billing_token)}
            return payer({**os.environ, **env}, resolve(spec.settings_home, spec.surface).provider)
        return payer({**os.environ, **backend.CliSessionPolicy(spec).env()})
    except ProviderRefused:
        return "bedrock" if resolve(spec.settings_home, spec.surface).provider == "bedrock" else "unknown"
    except Exception:  # noqa: BLE001 -- the refusal counts, whoever would have paid
        return "unknown"


def _int(source: Mapping[str, Any], name: str) -> int | None:
    """A count, if a column can hold it."""
    value = source.get(name)
    return value if shape.count(value) else None


def _dollars(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def _counts(usage: Mapping[str, Any]) -> dict[str, int | None]:
    """The token counts of a ``usage`` as the API words it."""
    split = usage.get("cache_creation")
    split = split if isinstance(split, Mapping) else {}
    five, hour = _int(split, "ephemeral_5m_input_tokens"), _int(split, "ephemeral_1h_input_tokens")
    written = _int(usage, "cache_creation_input_tokens")
    told = five is not None or hour is not None
    return {"input_tokens": _int(usage, "input_tokens"), "cache_write_5m": five, "cache_write_1h": hour,
            "cache_write_other": max(written - (five or 0) - (hour or 0), 0) if told and written is not None else written,
            "cache_read": _int(usage, "cache_read_input_tokens"), "output_tokens": _int(usage, "output_tokens")}


def estimated(model: str | None, counts: Mapping[str, int | None], turns: int | None) -> tuple[float | None, str | None]:
    """What *counts* cost on an API key by self-learn's own list, and its date.
    None when no price is known, something needed is missing, or the price
    goes by the length of each prompt and only the sum of several is known."""
    from ..accounts import prices

    if model is None or counts["input_tokens"] is None or counts["output_tokens"] is None:
        return None, None
    five, hour, other = (counts[n] or 0 for n in ("cache_write_5m", "cache_write_1h", "cache_write_other"))
    prompt = counts["input_tokens"] + five + hour + other + (counts["cache_read"] or 0)
    if turns != 1 and prompt > prices.long_prompt(model):
        return None, None
    try:
        usd = prices.estimate(model, {
            "input_tokens": counts["input_tokens"], "output_tokens": counts["output_tokens"],
            "cache_read_input_tokens": counts["cache_read"] or 0, "cache_creation_input_tokens": five + hour + other,
            "cache_creation": {"ephemeral_5m_input_tokens": five}})
    except ValueError:
        return None, None
    return usd, prices.PRICES_OF


def _to_estimate(base: Any) -> list[tuple[float, str | None, str, int]]:
    """Each model's part of a call that has all its counts and no estimate,
    with the one the price list has for it by now. A part with a count
    missing was left without one on purpose."""
    out = []
    for ident, slot, model, turns, *counts in base.execute(
            f"SELECT m.call_id, m.slot, m.model, c.turns, {', '.join('m.' + n for n in _COUNTS)} FROM call_models m "
            "JOIN calls c ON c.id = m.call_id WHERE m.estimated_usd IS NULL AND m.model IS NOT NULL "
            "AND m.input_tokens IS NOT NULL AND m.output_tokens IS NOT NULL AND m.cache_read IS NOT NULL "
            "AND coalesce(m.cache_write_5m, m.cache_write_1h, m.cache_write_other) IS NOT NULL"):
        usd, listed = estimated(model, dict(zip(_COUNTS, counts)), turns)
        if usd is not None:
            out.append((usd, listed, ident, slot))
    return out


def estimate_again(home: Path | str) -> int:
    """Give each model's part of a call that was saved with its tokens and
    without an estimate the one the price list knows by now: a model's price
    can come onto the list after its calls were saved, as with the sessions
    brought in from the kept copies. An estimate that is there is never
    changed, and no database is made for it. With nothing to give, the file
    is only read: nobody who writes to it is waited for. How many were given.
    Raises as :func:`db.read_only` and :func:`db.filling` do."""
    if not db.path(home).exists():
        return 0
    with closing(db.read_only(home)) as base:
        if not _to_estimate(base):
            return 0
    with db.filling(home) as (base, _add, _where):
        return sum(base.execute("UPDATE call_models SET estimated_usd = ?, price_list = ? WHERE call_id = ? AND slot = ? "
                                "AND estimated_usd IS NULL", row).rowcount for row in _to_estimate(base))


def _same_model(one: str, other: str) -> bool:
    one, other = (n.partition("[")[0] for n in (one, other))
    return one == other or one.startswith(other + "-") or other.startswith(one + "-")


@dataclass
class Call:
    """One session or one embedding request, from before it is sent."""

    tag: Tag
    home: Path
    run: Run
    kind: str = "session"
    #: The run was made for this call alone and ends with it.
    own_run: bool = False
    id: str = field(default_factory=new_request)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    model_asked: str | None = None
    payer: str = "unknown"
    prompt_chars: int | None = None
    #: It goes on with an earlier turn: of which session, and that session's
    #: total before it, each where it is known for certain.
    continues: bool = False
    resumes: str | None = None
    total_before: float | None = None
    sent: bool = False
    tracks_send: bool = False
    #: What was heard while it ran.
    key_source: str | None = None
    session_id: str | None = None
    answered_by: list[str] = field(default_factory=list)
    replies: dict[str, tuple[str, Mapping[str, Any]]] = field(default_factory=dict)
    tool_calls: int = 0
    tool_denials: int = 0
    result: Any = None
    windows: list[dict[str, Any]] = field(default_factory=list)
    #: The settings that bound this one session: what each came to for it,
    #: and for how many of what the setting counts by (`steward.turns_per_lesson`).
    bounds: dict[str, tuple[float, int]] = field(default_factory=dict)
    _began: float = field(default_factory=time.monotonic)
    _over: float | None = None
    route_row: dict[str, Any] | None = None
    reset: float | None = None
    overage: bool = False
    limited_family: str | None = None

    @classmethod
    def of(cls, tag: Tag | None, home: Path | str, **more: Any) -> Call:
        """A call of the run that is going on here. Where there is none, or it
        is of a job that has no such step, a run is made for the call alone."""
        tag, here = tag or Tag("unknown"), current()
        if tag.step not in STEPS:
            tag = replace(tag, step="unknown")
        if here is not None and not same_ledger(here.home, Path(home)):
            here = None
        if here is not None and fits(tag.step, here.job):
            return cls(tag, Path(home), here, **more)
        own = Run(STEPS[tag.step].job, here.started_by if here else by_hand(), home=Path(home),
                  parent_id=here.id if here else None)
        return cls(tag, Path(home), own, own_run=True, **more)

    # -------------------------------------------------- while it runs

    @_never_fails
    def launch(self, model: str | None, env: Mapping[str, str], *, resumes: str | None = None,
               bounds: Mapping[str, tuple[float, int]] | None = None) -> None:
        """All is ready and nothing is sent. *env*: what the session's
        environment adds to this process's."""
        self.model_asked, self.bounds = model, dict(bounds or {})
        try:
            self.payer = payer({**os.environ, **env})
        except Exception:  # noqa: BLE001 -- the call counts, whoever pays
            self.payer = "unknown"
        self.begin(resumes=resumes)

    @_never_fails
    def begin(self, *, resumes: str | None = None) -> None:
        if resumes is not None:
            self.continues, self.resumes, self.session_id = True, resumes, resumes
        self.started_at, self._began = datetime.now(timezone.utc), time.monotonic()
        self._save()

    @_never_fails
    def heard(self, message: Any) -> None:
        """What a message of the Agent SDK's says of the cost and of who
        pays. By the name of its class: nothing here needs the SDK itself."""
        kind = type(message).__name__
        if kind == "SystemMessage" and message.subtype == "init":
            self._heard_start(message.data)
        elif kind == "AssistantMessage":
            self._noted(message.session_id)
            self._heard_reply(message.model, message.message_id, message.usage,
                              sum(type(block).__name__ == "ToolUseBlock" for block in message.content))
        elif kind == "RateLimitEvent":
            self._heard_window(message.rate_limit_info)
        elif kind == "ResultMessage":
            self.result = message
            self._noted(message.session_id)
            self.over()

    def _noted(self, session: Any) -> None:
        """The session's id as soon as anything names it: a turn that never
        ends still has one."""
        if isinstance(session, str) and session:
            self.session_id = session

    def _heard_start(self, data: Any) -> None:
        """Claude Code's first message."""
        self._noted(data.get("session_id") if isinstance(data, Mapping) else None)
        source = data.get("apiKeySource") if isinstance(data, Mapping) else None
        self.key_source = "managed-key" if source == "/login managed key" else source if isinstance(source, str) else None

    def _heard_reply(self, model: Any, message_id: Any, usage: Any, tools: int) -> None:
        """One message of the model's. Several can belong to one reply: they
        repeat its usage."""
        self.tool_calls += tools
        if not isinstance(model, str) or model == "<synthetic>":
            return
        if model not in self.answered_by:
            self.answered_by.append(model)
        if isinstance(usage, Mapping) and isinstance(message_id, str):
            self.replies[message_id] = (model, usage)

    def _heard_window(self, info: Any) -> None:
        """What Claude Code says of one of the plan's own limits."""
        def when(at: Any) -> str | None:
            return db.stamp(datetime.fromtimestamp(at, timezone.utc)) if isinstance(at, (int, float)) else None

        overage = (getattr(info, "raw", None) or {}).get("isUsingOverage") is True
        if overage or info.status == "rejected":
            self.overage |= overage
            if type(info.resets_at) in (int, float):
                self.reset = float(info.resets_at)
            self.limited_family = {"seven_day_opus": "opus", "seven_day_sonnet": "sonnet"}.get(info.rate_limit_type)
        self.windows.append({
            "id": new_request(), "call_id": self.id, "at": db.stamp(), "plan_window": info.rate_limit_type,
            "status": info.status, "used_fraction": info.utilization, "resets_at": when(info.resets_at),
            "overage_status": info.overage_status})

    @_never_fails
    def over(self) -> None:
        """The answer is there, or never comes: what follows is clearing up."""
        self._over = self._over or time.monotonic()

    # ---------------------------------------------------------- its end

    @_never_fails
    def finish(self, outcome: Any = None, raised: BaseException | None = None) -> None:
        """It is over, with what the seam made of it or what was raised."""
        self.over()
        failure = getattr(outcome, "failure", None)
        if raised is not None:
            ending = shape.ending(None, type(raised).__name__)
        else:
            ending = "answered" if getattr(outcome, "ok", False) else "timed-out" if failure == "timeout" else "failed"
        if ending == "answered" and self.route_row and self.route_row.get("result") == "failed":
            ending = "failed"
        if not self.sent and ending != "answered":
            ending = "interrupted" if ending == "interrupted" else "not-started"
        self.session_id = getattr(outcome, "session_id", None) or self.session_id
        self.tool_denials = len(getattr(outcome, "denials", None) or ())
        row, models = self._used()
        self._save({**row, "ending": ending, "failure": failure, "failure_class": getattr(outcome, "failure_class", None),
                    "result_subtype": getattr(self.result, "subtype", None),
                    "http_status": getattr(self.result, "api_error_status", None)}, models, self._bounded())

    @_never_fails
    def answer(self, *, input_tokens: int | None, whole: bool) -> None:
        """An embedding request came back. *whole*: the count covers every text."""
        from ..occasions import spend

        self.over()
        counts = dict.fromkeys(_COUNTS)
        counts["input_tokens"] = input_tokens
        usd = None if input_tokens is None else input_tokens * spend._USD_PER_MILLION / 1_000_000  # noqa: SLF001
        known = "none" if input_tokens is None else "complete" if whole else "partial"
        self._save({"ending": "answered", "tokens_known": known, "usage_from": "response"},
                   [{"model": self.model_asked, "role": "answer", **counts, "estimated_usd": usd,
                     "price_list": spend.PRICE_OF if usd is not None else None}])

    @_never_fails
    def fail(self, failure: str, *, http_status: int | None = None, raised: BaseException | None = None) -> None:
        """An embedding request that brought nothing."""
        self.over()
        ending = "timed-out" if failure == "timeout" else "failed"
        if raised is not None and not isinstance(raised, Exception):
            ending = "interrupted"
        self._save({"ending": ending, "failure": failure, "http_status": http_status})

    @_never_fails
    def skipped(self, route: dict[str, Any]) -> None:
        db.save(self.home, [("runs", _of(self.run)), ("call_routes", route)], soon=True)

    @_never_fails
    def response(self, reply: Any, estimate: float | None) -> None:
        from model_routing.prices import OPENROUTER_PRICES_OF, PRICES_OF

        login = self.payer in ("codex", "agy")
        broker = self.payer == "openrouter"
        reported = reply.reported_usd if broker else None
        models = []
        if reply.usage:
            models.append({"model": reply.actual_model if login or broker else reply.model,
                           "role": "answer", **_counts(reply.usage), "reported_usd": reported,
                           "estimated_usd": estimate,
                           "price_list": None if login else OPENROUTER_PRICES_OF if broker else PRICES_OF})
        ending = "timed-out" if reply.reason == "timed-out" else "failed" if reply.reason else "answered"
        self._save({"ending": ending, "http_status": reply.status, "usage_from": "response",
                    "reported_usd": reported, "cost_known": "complete" if reported is not None else "none",
                    "tokens_known": "complete" if models else "none"}, models)

    def _used(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """What the call cost and used, from the best that is there: the
        result's split by model, else the result's own turn, else the
        replies that arrived."""
        result = self.result
        total = _dollars(getattr(result, "total_cost_usd", None))
        usage = getattr(result, "usage", None)
        split = getattr(result, "model_usage", None)
        lost = bool(getattr(result, "is_error", False)) and not total and not self._any(usage)  # a crash reports zeros
        row: dict[str, Any] = {"api_ms": getattr(result, "duration_api_ms", None), "turns": getattr(result, "num_turns", None)}
        if result is None or lost:
            models = self._from_replies()
            return {**row, "tokens_known": "partial" if models else "none", "usage_from": "messages" if models else "none"}, models
        row["usage_from"], row["session_total_usd"] = "result", total
        if total is not None:
            own = total if not self.continues else None if self.total_before is None else round(total - self.total_before, 9)
            if own is not None and own >= 0:  # less than before is another count: this call's part is not known
                row["reported_usd"], row["cost_known"] = own, "complete"
        if not self.continues and isinstance(split, Mapping) and split:
            models = [self._split(name, used if isinstance(used, Mapping) else {}, usage if len(split) == 1 else None)
                      for name, used in split.items()]
            whole = all(m[n] is not None for m in models for n in ("input_tokens", "output_tokens", "cache_read", "cache_write_other"))
            return {**row, "tokens_known": "complete" if whole else "partial"}, models
        if isinstance(usage, Mapping) and self.answered_by:
            # The running split of a resumed session counts its earlier turns
            # too; this turn's own usage leaves out only work done on the side.
            return {**row, "tokens_known": "partial"}, [self._priced(self.answered_by[-1], "answer", _counts(usage))]
        return row, []

    @staticmethod
    def _any(usage: Any) -> bool:
        return isinstance(usage, Mapping) and any(_counts(usage).values())

    def _from_replies(self) -> list[dict[str, Any]]:
        sums: dict[str, dict[str, int | None]] = {}
        for model, usage in self.replies.values():
            here, found = sums.setdefault(model, dict.fromkeys(_COUNTS)), _counts(usage)
            for name in _COUNTS[:-1]:  # a reply's count of its output is a placeholder
                if (more := found[name]) is not None:
                    here[name] = (here[name] or 0) + more
        return [self._priced(model, "answer", counts) for model, counts in sums.items()]

    def _bounded(self) -> list[db.Row]:
        """Where it stood against the settings that bound it, once it is over.
        Claude Code says itself which one stopped it. A turn limit stops a
        session on the model's replies, so those are what is counted: the
        `num_turns` Claude Code reports goes up with every tool result, and
        a session with many tool calls in a reply passes the limit's number
        there without ever reaching the limit (README, 2026-09-20)."""
        rows: list[db.Row] = []
        subtype = getattr(self.result, "subtype", None)
        for name, (value, of) in self.bounds.items():
            money = name.endswith("_usd")
            stopped = subtype == ("error_max_budget_usd" if money else "error_max_turns")
            if money:
                used = _dollars(getattr(self.result, "total_cost_usd", None))
            else:
                used = value if stopped else len(self.replies) or None
            rows.append(("limit_checks", limits.row(
                self.run, name, None if used is None else 0, None if used is None else used / of, value=value / of,
                left=int(stopped), left_as="dropped", call_id=self.id, home=self.home)))
        return rows

    def _split(self, name: str, used: Mapping[str, Any], usage: Any) -> dict[str, Any]:
        written = _int(used, "cacheCreationInputTokens")
        five, hour = _int(used, "cacheCreationEphemeral5mInputTokens"), _int(used, "cacheCreationEphemeral1hInputTokens")
        if five is None and hour is None and isinstance(usage, Mapping):
            own = _counts(usage)
            if (own["cache_write_5m"] or 0) + (own["cache_write_1h"] or 0) == written:
                five, hour = own["cache_write_5m"], own["cache_write_1h"]
        told = five is not None or hour is not None
        counts = {"input_tokens": _int(used, "inputTokens"), "cache_write_5m": five, "cache_write_1h": hour,
                  "cache_write_other": max(written - (five or 0) - (hour or 0), 0) if told and written is not None else written,
                  "cache_read": _int(used, "cacheReadInputTokens"), "output_tokens": _int(used, "outputTokens")}
        real = used.get("canonicalModel")
        role = "answer" if any(_same_model(name, a) or isinstance(real, str) and _same_model(real, a) for a in self.answered_by) else "side"
        return {**self._priced(real if isinstance(real, str) else name, role if self.answered_by else "unknown", counts),
                "model": name, "web_searches": _int(used, "webSearchRequests"),
                "reported_usd": _dollars(used.get("costUSD"))}

    def _priced(self, model: str, role: str, counts: dict[str, int | None]) -> dict[str, Any]:
        usd, listed = estimated(model, counts, getattr(self.result, "num_turns", None))
        return {"model": model, "role": role, **counts, "estimated_usd": usd, "price_list": listed}

    def _save(self, end: Mapping[str, Any] | None = None, models: list[dict[str, Any]] | None = None,
              checks: Iterable[db.Row] = ()) -> None:
        row = {
            "id": self.id, "run_id": self.run.id, "job": self.run.job, "step": self.tag.step, "kind": self.kind,
            "request_id": self.tag.request, "attempt": self.tag.attempt, "model_asked": self.model_asked, "payer": self.payer,
            "key_source": self.key_source, "started_at": db.stamp(self.started_at), "claude_session_id": self.session_id,
            "resumed": self.continues, "goes_on_with": self.resumes, "items": self.tag.items, "prompt_chars": self.prompt_chars, "covers": 1,
            "cost_known": "none", "tokens_known": "none", "usage_from": "none",
        }
        if end is not None:
            row.update(end, ended_at=db.stamp(), duration_ms=round(((self._over or time.monotonic()) - self._began) * 1000),
                       tool_calls=self.tool_calls if self.kind == "session" else None,
                       tool_denials=self.tool_denials if self.kind == "session" else None)
            if self.own_run:
                self.run.ended_at = datetime.now(timezone.utc)
                self.run.status = "ok" if row["ending"] == "answered" else "failed"
        from ..accounts import keys

        # A provider can echo text in the session, model or sign-in fields.
        for name in ("model_asked", "key_source", "claude_session_id", "goes_on_with"):
            if isinstance(row.get(name), str):
                row[name] = keys.clean(row[name])
        for model in models or ():
            if isinstance(model.get("model"), str):
                model["model"] = keys.clean(model["model"])
        db.save(self.home, [
            ("runs", _of(self.run)), ("calls", row),
            *(("call_models", {"call_id": self.id, "slot": n, **m}) for n, m in enumerate(models or ())),
            *(("plan_windows", w) for w in (self.windows if end is not None else ())),
            *([("call_routes", self.route_row)] if end and self.route_row else []),
            *checks, *_checks(self.run),
        ], soon=True)


class _Nothing:
    """In place of a :class:`Call` that could not be made: takes every word
    and does nothing."""

    result = session_id = reset = limited_family = None
    sent = tracks_send = overage = False

    def __init__(self) -> None:
        self.run = current()
        self.id = ""

    def __getattr__(self, _name: str) -> Callable[..., None]:
        return lambda *_a, **_k: None


def nothing() -> Call:
    return cast(Call, _Nothing())


def call(tag: Tag | None, home: Path | str, **more: Any) -> Call:
    """:meth:`Call.of` for the hooks: whatever goes wrong with the record,
    they get something they can talk to."""
    try:
        return Call.of(tag, home, **more)
    except Exception as exc:  # noqa: BLE001 -- see the module
        db._say(f"a call could not be recorded ({type(exc).__name__})")  # noqa: SLF001
        return nothing()


@_never_fails
def refused(spec: Any, *, model: str | None = None, who: str | None = None) -> None:
    """The session of *spec* was turned down before anything was sent. *who*
    would have paid, where that is not what its environment says."""
    # A routed call can continue on another account. The router records
    # one refusal only after it knows nobody could take the request.
    if getattr(spec, "routed_call", None) is None:
        turned_down(spec.usage, spec.settings_home, model=model or spec.model, who=who or payer_of(spec), chars=len(spec.prompt))


def turned_down(tag: Tag | None, home: Path | str, *, model: str | None, who: str, chars: int) -> None:
    here = Call.of(tag, home, model_asked=model, payer=who, prompt_chars=chars)
    here._save({"ending": "not-started", "failure": "unavailable", "failure_class": "environment"})  # noqa: SLF001


@_never_fails
def usable(home: Path | str, tag: Tag | None, could: bool) -> None:
    """Whether the job could use the answer to the call with *tag*."""
    if tag is not None:
        db.save(home, [("usable", {"request_id": tag.request, "attempt": tag.attempt, "usable": could})], soon=True)


def embedding(model: str, request: str, attempt: int, texts: int, chars: int) -> Call:
    """One embedding request about to be sent, for the step it is made in."""
    try:
        name, home = current_step()
        here = current()
        if home is None and here is not None:
            home = here.home
        if home is None:
            from ..ledger import resolve_home

            home = resolve_home()
        one = Call.of(Tag(name or "unknown", attempt, texts, request), home, kind="embedding",
                      model_asked=model, payer="gemini", prompt_chars=chars, sent=True)
    except Exception as exc:  # noqa: BLE001 -- see the module
        db._say(f"a call could not be recorded ({type(exc).__name__})")  # noqa: SLF001
        return nothing()
    one.begin()
    return one
