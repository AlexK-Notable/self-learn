"""Public values. Contents and callbacks are deliberately absent from repr."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Literal, TypeVar, dataclass_transform

T = TypeVar("T")
Object = Mapping[str, Any]


@dataclass_transform(kw_only_default=True, frozen_default=True)
def value(cls: type[T]) -> type[T]:
    return dataclass(frozen=True, slots=True, kw_only=True, repr=False)(cls)


def _json(item: Any) -> Any:
    if isinstance(item, Mapping) and all(isinstance(k, str) for k in item):
        return MappingProxyType({k: _json(v) for k, v in item.items()})
    if isinstance(item, (list, tuple)):
        return tuple(map(_json, item))
    if item is None or type(item) in (str, bool, int) or (type(item) is float and math.isfinite(item)):
        return item
    raise ValueError("Expected finite JSON.")


def _counts(*values: int | None) -> None:
    if any(n is not None and (type(n) is not int or n < 0) for n in values):
        raise ValueError("Invalid count.")


def _money(*values: Decimal | None) -> None:
    for n in values:
        if n is not None and (not isinstance(n, Decimal) or not n.is_finite() or n < 0):
            raise ValueError("Invalid dollar amount.")


def ids(*names: str) -> bool:
    return all(isinstance(n, str) and n and not any(c.isspace() or c in "/\\\0" for c in n) for n in names)


def _unique(names: tuple[str, ...]) -> bool:
    return ids(*names) and len(set(names)) == len(names)


@value
class Binding:
    route: str
    driver: str
    payer: str
    pool: str
    payment: Literal["subscription", "api", "local"]
    model: str
    effort: str | None = None
    endpoint_tag: str | None = None


@value
class Work:
    project: str
    run_id: str
    request_id: str
    step: str
    model_hint: str
    timeout_s: float
    block_id: str
    work_date: date | None = None
    tier: str | None = None
    manual: bool = False
    items: int | None = None
    allowed_routes: tuple[str, ...] | None = None

    def __post_init__(self):
        if self.allowed_routes is not None:
            object.__setattr__(self, "allowed_routes", tuple(self.allowed_routes))


@value
class One:
    work: Work
    instructions: str
    prompt: str
    output: Literal["text", "json_object"] = "text"
    cache_prefix: str | None = None


@value
class ToolReply:
    value: Any
    error: bool = False

    def __post_init__(self):
        object.__setattr__(self, "value", _json(self.value))


@value
class Tool:
    name: str
    description: str
    input_schema: Object
    effect: Literal["read", "write"]
    invoke: Callable[[str, Object, float], ToolReply]

    def __post_init__(self):
        object.__setattr__(self, "input_schema", _json(self.input_schema))


@value
class Resume:
    route: str
    driver: str
    payer: str
    model: str
    handle: str
    version: int


@value
class Tools:
    work: Work
    instructions: str
    prompt: str
    tools: tuple[Tool, ...]
    output_schema: Object | None
    max_turns: int
    max_tool_calls: int
    max_result_bytes: int
    resume: Resume | None = None

    def __post_init__(self):
        object.__setattr__(self, "tools", tuple(self.tools))
        object.__setattr__(self, "output_schema", _json(self.output_schema))


@value
class Candidate:
    id: str
    text: str


@value
class Case:
    id: str
    input: str
    candidates: tuple[str, ...]

    def __post_init__(self):
        object.__setattr__(self, "candidates", tuple(self.candidates))


@value
class Decision:
    work: Work
    op: Literal["rank", "score", "choose"]
    candidates: tuple[Candidate, ...]
    cases: tuple[Case, ...]

    def __post_init__(self):
        object.__setattr__(self, "cases", tuple(self.cases))
        object.__setattr__(self, "candidates", tuple(self.candidates))


@value
class Score:
    id: str
    value: Decimal

    def __post_init__(self):
        _money(self.value)
        if self.value > 1:
            raise ValueError("Invalid score.")


@value
class Rank:
    case_id: str
    ordered: tuple[Score, ...]

    def __post_init__(self):
        object.__setattr__(self, "ordered", tuple(self.ordered))


@value
class Scores:
    case_id: str
    values: tuple[Score, ...]

    def __post_init__(self):
        object.__setattr__(self, "values", tuple(self.values))


@value
class Choice:
    case_id: str
    selected: str


@value
class CaseFailure:
    case_id: str
    code: str


@value
class Judgements:
    rows: tuple[Rank | Scores | Choice | CaseFailure, ...]

    def __post_init__(self):
        object.__setattr__(self, "rows", tuple(self.rows))


@value
class Text:
    text: str


@value
class ToolAnswer:
    value: Any
    turns: int
    calls: int
    resume: Resume | None = None

    def __post_init__(self):
        object.__setattr__(self, "value", _json(self.value))
        _counts(self.turns, self.calls)


@value
class Paused:
    resume: Resume
    pending: tuple[str, ...]

    def __post_init__(self):
        object.__setattr__(self, "pending", tuple(self.pending))


@value
class Usage:
    input: int | None
    cache_read: int | None
    write_5m: int | None
    write_30m: int | None
    write_1h: int | None
    output: int | None
    reasoning: int | None
    extra: Mapping[str, int]

    def __post_init__(self):
        _counts(self.input, self.cache_read, self.write_5m, self.write_30m, self.write_1h,
                self.output, self.reasoning, *self.extra.values())
        object.__setattr__(self, "extra", MappingProxyType(dict(self.extra)))


@value
class Attempt:
    seq: int
    send_no: int | None
    id: str
    route: str
    driver: str
    payer: str
    pool: str
    asked: str | None
    actual: str | None
    disposition: Literal["skipped", "failed", "answered"]
    reason: str | None
    sent: bool
    usage: Usage | None
    reported_usd: Decimal | None
    estimated_usd: Decimal | None
    charged_usd: Decimal | None
    held_usd: Decimal | None
    booking_id: str | None
    provider_request_id: str | None
    session_id: str | None
    duration_s: float

    def __post_init__(self):
        _counts(self.seq, self.send_no)
        _money(self.reported_usd, self.estimated_usd, self.charged_usd, self.held_usd)
        if type(self.duration_s) not in (int, float) or not math.isfinite(self.duration_s) or self.duration_s < 0:
            raise ValueError("Invalid duration.")


@value
class Report:
    project: str
    run_id: str
    request_id: str
    step: str
    attempts: tuple[Attempt, ...]
    sends: int
    elapsed_s: float
    last_route: str | None
    last_model: str | None
    reported_usd: Decimal | None
    estimated_usd: Decimal | None
    accounting: Literal["complete", "partial", "unknown"]

    def __post_init__(self):
        object.__setattr__(self, "attempts", tuple(self.attempts))
        _counts(self.sends)
        _money(self.reported_usd, self.estimated_usd)
        if type(self.elapsed_s) not in (int, float) or not math.isfinite(self.elapsed_s) or self.elapsed_s < 0:
            raise ValueError("Invalid elapsed time.")


@value
class Success:
    value: Text | ToolAnswer | Paused | Judgements
    report: Report


@value
class Failure:
    code: str
    message: str
    environment: bool
    transient: bool
    fix: str | None
    retry_at: datetime | None
    report: Report

    def __post_init__(self):
        if self.retry_at is not None and self.retry_at.utcoffset() != timedelta(0):
            raise ValueError("Expected a UTC timestamp.")


@value
class Hooks:
    before_send: Callable[[], Callable[[], None] | None] | None = None
    on_event: Callable[[dict], None] | None = None
    cancelled: Callable[[], bool] | None = None


def valid(request: One | Tools | Decision) -> bool:
    """Check request semantics before consulting any host services."""
    w = request.work
    if not (isinstance(w, Work) and ids(w.project, w.run_id, w.request_id, w.step, w.block_id)
            and isinstance(w.model_hint, str) and w.model_hint.strip()
            and type(w.timeout_s) in (int, float) and math.isfinite(w.timeout_s) and w.timeout_s > 0
            and (w.work_date is None or type(w.work_date) is date)
            and (w.tier is None or ids(w.tier)) and type(w.manual) is bool
            and (w.items is None or type(w.items) is int and w.items >= 0)
            and (w.allowed_routes is None or _unique(w.allowed_routes))):
        return False
    if isinstance(request, Decision):
        candidates = tuple(c.id for c in request.candidates)
        return (request.op in ("rank", "score", "choose") and _unique(candidates)
                and all(isinstance(c, Candidate) and isinstance(c.text, str) for c in request.candidates)
                and bool(request.cases) and _unique(tuple(c.id for c in request.cases))
                and all(isinstance(c, Case) and isinstance(c.input, str) and c.candidates
                        and _unique(c.candidates) and set(c.candidates) <= set(candidates) for c in request.cases))
    if not isinstance(request.prompt, str) or not isinstance(request.instructions, str):
        return False
    if isinstance(request, One):
        return (request.output in ("text", "json_object")
                and (request.cache_prefix is None or isinstance(request.cache_prefix, str)))
    resume = request.resume
    return (all(type(n) is int and n > 0 for n in
                (request.max_turns, request.max_tool_calls, request.max_result_bytes))
            and (request.output_schema is None or isinstance(request.output_schema, Mapping))
            and (resume is None or isinstance(resume, Resume) and ids(resume.route, resume.driver, resume.payer)
                 and isinstance(resume.handle, str) and bool(resume.handle) and isinstance(resume.model, str)
                 and type(resume.version) is int and resume.version > 0)
            and _unique(tuple(t.name for t in request.tools))
            and all(isinstance(t, Tool) and isinstance(t.description, str) and isinstance(t.input_schema, Mapping)
                    and t.effect in ("read", "write") and callable(t.invoke) for t in request.tools))
