"""Host services. No implicit discovery of credentials, state or launchers."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal, Protocol, TypeVar

from .redaction import Stream
from .transport import Reply
from .types import Attempt, Binding, One, Success, Work, _money, value

T = TypeVar("T")


@value
class Policy:
    order: tuple[str, ...]
    invalid: bool = False
    scope: Literal["auto", "subscription"] = "auto"
    google_paid: bool = False

    def __post_init__(self):
        object.__setattr__(self, "order", tuple(self.order))


@value
class Denial:
    code: str
    message: str = ""
    model: str | None = None


@value
class Permit:
    id: str
    model: str
    held_usd: Decimal | None = None

    def __post_init__(self):
        _money(self.held_usd)


@value
class Settlement:
    estimated_usd: Decimal | None = None
    charged_usd: Decimal | None = None
    held_usd: Decimal | None = None

    def __post_init__(self):
        _money(self.estimated_usd, self.charged_usd, self.held_usd)
        if self.held_usd is not None and self.charged_usd is not None:
            raise ValueError("A held booking cannot also be settled.")


@value
class Rest:
    scope: str
    reason: str
    until: float
    revision: object


class PolicySource(Protocol):
    def read(self, work: Work) -> Policy: ...
    def resolve(self, work: Work, route: str, /) -> Binding | Denial: ...
    def instructions(self, one: One, route: str) -> str: ...
    def cap(self, pool: str, period: str) -> Decimal | None: ...


class Secrets(Protocol):
    def present(self, payer: str) -> bool: ...
    def use(self, payer: str, callback: Callable[[str], T]) -> T: ...
    def contains(self, text: str) -> bool: ...
    def clean(self, text: str) -> str: ...
    def stream(self) -> Stream: ...


class Privacy(Protocol):
    def sensitive(self, instructions: str, prompt: str) -> bool: ...
    def redact(self, text: str) -> str: ...
    def permits(self, work: Work, binding: Binding) -> bool: ...


class Clock:
    def utc(self) -> datetime:
        return datetime.now(timezone.utc)

    def wall_seconds(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

    def wait(self, seconds: float, cancelled: Callable[[], bool] | None) -> None:
        if cancelled is None:
            time.sleep(seconds)
            return
        end = self.monotonic() + seconds
        while (left := end - self.monotonic()) > 0 and not cancelled():
            time.sleep(min(left, 0.1))


class Funds(Protocol):
    def reserve(self, binding: Binding, work: Work, size: int, now: datetime,
                deadline: float, finish_by: float) -> Permit | Denial: ...
    def take(self, permit: Permit, binding: Binding) -> None: ...
    def finish(self, permit: Permit, evidence: Reply, now: datetime) -> Settlement: ...
    def release(self, permit: Permit, proof: str) -> None: ...


class Rests(Protocol):
    def active(self, binding: Binding, now: float) -> Rest | None: ...
    def leave(self, scope: str, reason: str, until: float, *, model: str | None, deadline: float) -> None: ...
    def recover(self, exact_rest: Rest, deadline: float) -> None: ...
    def claim_probe(self, run: str, payer: str, kind: str) -> bool: ...


class Recorder(Protocol):
    def consider(self, work: Work, seq: int, route: str, choice: Binding | Denial) -> Any: ...
    def begin(self, handle: Any) -> None: ...
    def end(self, handle: Any, attempt: Attempt, evidence: Reply | None, raised: BaseException | None) -> None: ...
    def turned_down(self, work: Work, reason: str) -> None: ...
    def usable(self, request_id: str, attempt_no: int, used: bool) -> None: ...
    def sample(self, one: One, result: Success) -> None: ...


class Bridge(Protocol):
    def guard(self, work: Work) -> None: ...
    def prepare(self, one: One, binding: Binding, permit: Permit) -> Any: ...
    def ready(self, handle: Any, permit: Permit) -> Denial | None: ...
    def launch(self, handle: Any, permit: Permit, callbacks: Dispatch, deadline: float) -> NativeResult: ...
    def first_usable(self, route: str, /) -> None: ...


@value
class Ports:
    policy: PolicySource
    privacy: Privacy
    secrets: Secrets | None = None
    clock: Clock = field(default_factory=Clock)
    funds: Funds | None = None
    rests: Rests | None = None
    recorder: Recorder | None = None
    bridge: Bridge | None = None


@value
class Dispatch:
    one: One
    binding: Binding
    permit: Permit
    deadline: float
    on_send: Callable[[], None]
    on_event: Callable[[dict], None] | None
    secrets: Secrets | None
    bridge: Bridge | None
    native: Any = None


@value
class NativeResult:
    """The native adapter already accounted for this launch."""
    reply: Reply
    settled: Settlement


Driver = Callable[[Dispatch], Reply | NativeResult]
