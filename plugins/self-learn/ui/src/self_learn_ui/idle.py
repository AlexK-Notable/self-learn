"""idle.py — the Y-14 idle monitor (09 §3 "resident while in use";
10 §3 U13).

The server self-exits cleanly when a six-legged predicate holds — ALL
of (09 §3, as reworked at the Y-14 spec gate):

1. zero SSE subscribers (both hubs);
2. zero in-flight HTTP requests (delta F2's belt — a long bulk POST
   whose client vanished must still block);
3. the verb runner between verbs, and no mining run this server started
   detached still going (``app._detached_mine_alive``);
4. no live pane session in an INTERRUPTIBLE state (starting/streaming/
   interrupting — an agent mid-turn is work-in-flight; a session parked
   at awaiting-input does NOT block, it is torn down instead — Y-14
   decision 5);
5. the request-COMPLETION clock aged past the window (stamps at
   completion, never arrival — F2);
6. no inbox "ask about this" turn in flight (attention round, design r2
   §3.3: ``ask_busy``, the :class:`self_learn_ui.ask_runner.AskRunner`).

**Teardown and exit never share a step** (delta R1): a sample that
finds a parked session tears it down and DEFERS the exit decision to a
later sample; the signal fires only from a predicate read that reaches
the signal with no ``await`` in between. Everything here runs on the
request event loop, so that read-then-signal really is atomic with
respect to request handling.

Arming (Y-14 decision 6) lives in :func:`resolve_idle_window`: the
default 600 s window applies only under the systemd unit (detected via
``INVOCATION_ID``); a foreground ``serve`` — 10 §5's systemd-absent
playbook, where no launcher resurrection exists — stays resident
unless ``SELF_LEARN_UI_IDLE_EXIT_SECONDS`` is set explicitly. Any
value ≤ 0 disables (pinned: negatives never error — §4.4).
"""

from __future__ import annotations

import asyncio
import os
import signal
import time
import weakref
from collections.abc import Callable

from . import uilog
from .env import DEFAULT_UI_IDLE_EXIT_SECONDS, EnvConfig

__all__ = [
    "ActivityTracker",
    "IdleMonitor",
    "default_exit",
    "register_server",
    "resolve_idle_window",
]

#: Sample cadence (10 §3 U13: "~30 s sample").
SAMPLE_SECONDS = 30.0


def resolve_idle_window(
    env: EnvConfig, environ: dict[str, str] | None = None
) -> int:
    """The effective idle window in seconds; ``0`` means disabled.

    Explicit ``SELF_LEARN_UI_IDLE_EXIT_SECONDS`` always wins (clamped
    at 0 — ≤0 disables, never errors). Unset: the default arms ONLY
    under the systemd unit (``INVOCATION_ID`` is set by the manager for
    every unit invocation) — a foreground serve has no launcher
    resurrection path and must stay resident (Y-14 decision 6).
    """
    e = os.environ if environ is None else environ
    if env.ui_idle_exit_seconds is not None:
        return max(0, env.ui_idle_exit_seconds)
    if e.get("INVOCATION_ID"):
        return DEFAULT_UI_IDLE_EXIT_SECONDS
    return 0


class ActivityTracker:
    """In-flight request counter + last-request-COMPLETION monotonic
    stamp (predicate legs 2 and 5). Maintained by
    :class:`self_learn_ui.middleware.SecurityMiddleware` around every
    dispatched request — 403s and static files included: any local
    probe is activity (09 §3's accepted residual). The SSE generator
    additionally calls :meth:`mark_activity` on disconnect, so the
    idle window counts from last-tab-close, not from the page load
    that opened the stream.

    ``clock`` is injectable for tests; production uses
    :func:`time.monotonic` (suspend-safe: CLOCK_MONOTONIC excludes
    suspended time, so a laptop lid-close never fast-forwards the
    window).
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._in_flight = 0
        self._last_completion = clock()

    @property
    def in_flight(self) -> int:
        return self._in_flight

    def request_started(self) -> None:
        self._in_flight += 1

    def request_finished(self) -> None:
        """Decrement + stamp. Callers MUST invoke this from a
        ``finally`` (delta R3: a client-disconnect-cancelled handler
        that skipped the decrement would leak a permanent in-flight
        count and silently re-create resident-forever)."""
        self._in_flight = max(0, self._in_flight - 1)
        self.mark_activity()

    def mark_activity(self) -> None:
        self._last_completion = self._clock()

    def quiet_seconds(self) -> float:
        return self._clock() - self._last_completion


def default_exit() -> None:
    """Last-resort fallback ONLY — production never uses it. The real
    exit path (09 §3 as corrected at the U13 live trial) is the
    ``should_exit`` callback ``cli._build_server_app`` injects: uvicorn
    0.29+ ``capture_signals`` re-raises a captured SIGTERM after
    graceful shutdown, so a self-signal dies BY SIGNAL (parent reports
    143) and ``Restart=on-failure`` restarts the service — the exact
    opposite of stay-down. This SIGTERM fallback exists only so a
    caller that armed the monitor without wiring a callback still
    shuts down rather than silently never exiting.

    Windows: a signal sent to oneself there ends the process at once, with
    no graceful shutdown and a non-zero status, so the fallback sets
    ``should_exit`` on the uvicorn servers :func:`register_server` recorded
    instead (the same flag the production callback sets: a clean exit 0)."""
    if os.name == "nt":
        _windows_exit()
        return
    os.kill(os.getpid(), signal.SIGTERM)


#: Windows: the uvicorn servers this process runs (``cli._serve`` registers
#: its own), held weakly; the idle fallback asks them to exit.
_SERVERS: "weakref.WeakSet" = weakref.WeakSet()


def register_server(server) -> None:
    """Record a uvicorn ``Server`` for :func:`default_exit`'s Windows path."""
    _SERVERS.add(server)


def _windows_exit() -> None:
    """Set ``should_exit`` on every registered server; log when there is none
    (an embedder that armed the monitor without running a server): nothing
    graceful can be stopped then, and a self-signal is never sent."""
    servers = list(_SERVERS)
    if not servers:
        uilog.log("idle monitor: exit requested but no uvicorn server is registered -- nothing to stop")
        return
    for server in servers:
        server.should_exit = True


class IdleMonitor:
    """One background task sampling the predicate every
    :data:`SAMPLE_SECONDS`. Constructor takes callables/objects rather
    than the app so tests drive it with fakes and an injected clock;
    ``exit_callback`` defaults to :func:`default_exit` and is NEVER a
    real SIGTERM in-suite (10 §3 U13).
    """

    def __init__(
        self,
        *,
        tracker: ActivityTracker,
        subscriber_count: Callable[[], int],
        runner_busy: Callable[[], bool],
        pane_manager,
        window_seconds: float,
        exit_callback: Callable[[], None] | None = None,
        sample_seconds: float = SAMPLE_SECONDS,
        ask_busy: Callable[[], bool] | None = None,
    ) -> None:
        self._tracker = tracker
        # Leg 6 (attention round, design r2 §3.3): an "ask about this" turn
        # in flight is work-in-flight exactly like a pane turn — the answer
        # streams for minutes with no HTTP request open, so legs 1-5 can
        # all read idle while the agent is still answering.
        self._ask_busy = ask_busy if ask_busy is not None else (lambda: False)
        self._subscriber_count = subscriber_count
        self._runner_busy = runner_busy
        self._pane_manager = pane_manager
        self._window = window_seconds
        self._exit = exit_callback if exit_callback is not None else default_exit
        self._sample = sample_seconds

    def predicate(self) -> bool:
        """The six legs, all sync reads — callers rely on there being
        NO await between this returning True and the signal (09 §3)."""
        return (
            self._subscriber_count() == 0
            and self._tracker.in_flight == 0
            and not self._runner_busy()
            and not self._pane_manager.has_interruptible_session()
            and not self._ask_busy()
            and self._tracker.quiet_seconds() >= self._window
        )

    async def sample_once(self) -> bool:
        """One sample. Returns True iff the exit signal fired.

        Delta R1 pin: if a parked pane session exists, tear it down and
        DEFER — the teardown awaits engine calls, so this sample never
        signals; the next sample re-reads the full predicate (a request
        that completed during the teardown is seen before any exit).
        """
        if not self.predicate():
            return False
        if await self._pane_manager.teardown_parked():
            return False  # defer: never tear down and signal in one step
        if not self.predicate():  # pure sync re-read; no await after this
            return False
        uilog.log(
            f"idle monitor: predicate held for {self._window:.0f}s window — "
            "clean self-exit (09 §3 Y-14)"
        )
        self._exit()
        return True

    async def run(self) -> None:
        """The task :func:`self_learn_ui.app.create_app` starts when the
        resolved window is > 0. Cancellation (app shutdown) is the only
        exit besides the signal itself.

        An unexpected exception from a sample must never kill this task
        silently (code-review MINOR): a dead monitor is resident-forever
        with no symptom — the exact failure Y-14 exists to remove, in
        its least observable form. Log and keep sampling.
        (``CancelledError`` is a ``BaseException`` — the guard below
        never swallows shutdown.)"""
        while True:
            await asyncio.sleep(self._sample)
            try:
                if await self.sample_once():
                    return
            except Exception as exc:  # noqa: BLE001 - deliberate keep-alive
                uilog.log(f"idle monitor: sample failed, continuing: {exc}")
