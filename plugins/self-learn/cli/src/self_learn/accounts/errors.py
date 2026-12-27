"""Who pays for a model call (02 §3a.22)."""

from __future__ import annotations


class CallFailed(Exception):
    """``environment``: nothing was wrong with the request (no login, no
    quota left), so it should not count against the text that was sent.
    ``transient``: an overload or a lost connection, worth one more try."""

    #: What the failed call came to, where the caller knows: whether anything
    #: was sent at all, its token counts and its cost.
    sent: bool = True
    sends: int = 1
    estimated_usd: float | None = None
    outcome: object = None
    reason: str | None = None
    fix: str | None = None
    usage: dict | None = None
    cost_usd: float | None = None

    def __init__(self, why: str, *, environment: bool = False, transient: bool = False, reason: str | None = None) -> None:
        self.reason = reason
        super().__init__(why)
        self.environment = environment
        self.transient = transient
