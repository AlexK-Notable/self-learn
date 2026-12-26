"""app.py — the FastAPI app factory (10 §3 U3: "Front/Bucket/Detail routes
+ partials ... security middleware, SSE endpoint"). One function,
:func:`create_app`, wires every U3 piece together; nothing constructs its
own ad hoc FastAPI instance elsewhere (:mod:`self_learn_ui.cli`'s
``serve`` subcommand is the only other caller, at U9/U10 wiring — out of
this track's scope beyond exposing this factory).
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import markupsafe
from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from starlette.staticfiles import StaticFiles

from self_learn import verbs
from self_learn.primitives import procs

from . import _package_data, charts, ledger, models, pane, rendering
from . import decision_routes, health_routes, inbox_routes, library_routes
from . import settings_routes, summary_routes, today_routes, title_routes, weekly_routes, you_routes
from . import you_findings_routes, you_links, you_talk_routes
from .ask_runner import AskRunner, build_ask_runner
from .env import EnvConfig
from .idle import ActivityTracker, IdleMonitor
from .middleware import SecurityMiddleware
from .prefetch import DetailPrefetchCache
from .routes import read_failed_response, router
from .runner import RealRunner, VerbRunner
from .sse import AppEventHub

__all__ = ["create_app"]


def _resource_dir(name: str) -> Path:
    """The ``templates`` or ``static`` folder. On a checkout (decided from
    this package's own location, :func:`self_learn_ui._package_data.
    checkout_project`) the folder beside ``src/``, exactly the path this
    module always used, so a live checkout serves and reloads its own files
    as before; on an installed wheel, the copy it carries as package data,
    ``self_learn_ui/_data/<name>``."""
    project = _package_data.checkout_project()
    if project is not None and (project / name).is_dir():
        return project / name
    return _package_data.packaged(name)


TEMPLATES_DIR = _resource_dir("templates")
STATIC_DIR = _resource_dir("static")


def _build_templates() -> Jinja2Templates:
    # AUTOESCAPE MARKER (09 §3 W-1): explicit autoescape=True, constructed
    # here and ONLY here — never `{% autoescape false %}` anywhere in the
    # template tree (enforced by convention + tests/test_templates.py).
    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)
    env.filters["markdown"] = lambda text: markupsafe.Markup(rendering.render_markdown(text))
    env.filters["pygments_diff"] = lambda text: markupsafe.Markup(rendering.render_diff(text))
    env.filters["pygments_yaml"] = lambda text: markupsafe.Markup(rendering.render_yaml(text))
    env.filters["pygments_bash"] = lambda text: markupsafe.Markup(rendering.render_bash(text))
    env.filters["humanize_ts"] = lambda value: markupsafe.Markup(rendering.humanize_ts(value))
    # Walk fixes (S-130), items 5 and 6: a verb's sentence with its
    # instants humanized; an instant written out whole.
    env.filters["plain_times"] = lambda value: markupsafe.Markup(rendering.plain_times(value))
    from .library_view import lesson_kind
    env.filters["lesson_kind"] = lesson_kind
    env.filters["calendar_prose"] = rendering.calendar_prose
    env.filters["calendar_words"] = rendering.calendar_words
    env.filters["exact_time"] = rendering.exact_time
    # F5-9 (feedback round 5, U19 §1.5): the ONE label map (models.py's
    # _GROUP_LABELS, already Bucket's group-header source) — Detail's
    # action bar + Why region gloss through this same filter, never a
    # second map.
    env.filters["destination_label"] = models.destination_label
    # A1 (labels-only claude-md spec, P-A12): the resolved-path
    # counterpart to destination_label above — rendered alongside the
    # label at the two identity/decision surfaces (detail.html,
    # action_bar.html's cycle button).
    env.filters["destination_path"] = models.destination_path
    # A2 §11: the plain-words firing-condition gloss beside a variant
    # label (pathed rule vs. unpathed vs. local) — same single-source
    # discipline as the two filters above.
    env.filters["rules_firing_note"] = models.rules_firing_note
    # F5-1 (feedback round 5, U19 §1.2 gate M1): detail_degraded.html has
    # no DetailModel/BucketModel to carry a pre-computed destination_cycle
    # (a degraded record's frontmatter may not even parse) — the one
    # other site threading `scope` straight into the cycle-length check
    # this global exposes. Every other action_bar.html include threads a
    # model-computed tuple instead (single source: models.py's own
    # function, never a second one).
    env.globals["destinations_for_scope"] = models.destinations_for_scope
    # U-verbs S-54 §4.9 (UIP3): the holding card's Dismiss control needs
    # the CLI's own closed reason set (`verbs.DISMISS_REASONS`) — a
    # GLOBAL, not threaded through every "kind: holding" context builder
    # (action_arm/action_confirm/the GET detail render all reach this
    # partial through different call sites; a global is the one place
    # this cannot drift from the CLI's own enum).
    env.globals["dismiss_reasons"] = verbs.DISMISS_REASONS
    # Humane lane 2 (S-137): the server-side SVG charts (charts.py)
    # -- home_charts.html and report.html call these by name.
    env.globals.update(charts.TEMPLATE_GLOBALS)
    env.globals["you_links"] = you_links
    return Jinja2Templates(env=env)


def _detached_mine_alive(app: FastAPI) -> bool:
    """Whether the mining run this server's "Run now" started detached (no
    host was up) still goes. It lives in this server's systemd unit, and the
    unit's end ends it, so the idle exit waits for it."""
    pid = app.state.detached_mine_pid
    if pid is not None and not procs.pid_alive(pid):
        pid = app.state.detached_mine_pid = None
    return pid is not None


def create_app(
    *,
    env: EnvConfig,
    token: str,
    runner: VerbRunner | None = None,
    refresh_hub: ledger.RefreshHub | None = None,
    app_hub: AppEventHub | None = None,
    start_watcher: bool = True,
    idle_exit_seconds: float = 0,
    idle_exit_callback=None,
    ask_runner: AskRunner | None = None,
) -> FastAPI:
    """Construct one server instance. ``token`` is minted by the caller
    (production: :mod:`self_learn_ui.cli`'s ``serve`` at process start,
    written 0600 via :func:`self_learn_ui.middleware.write_token_file`;
    tests: any fixed string) — the middleware needs it at construction
    time, before any request arrives. ``runner`` defaults to
    :class:`self_learn_ui.runner.RealRunner` (U4's serialized async
    subprocess queue, wired to this app's own ``refresh_hub`` so every
    verb forces a push on completion) — the injectable seam stays live
    for tests, which pass :class:`self_learn_ui.runner.FakeRunner`
    explicitly.

    ``idle_exit_seconds`` (Y-14, 09 §3): > 0 starts the idle monitor in
    the lifespan — the caller (``cli.serve``) resolves the arming rule
    via :func:`self_learn_ui.idle.resolve_idle_window`; the default 0
    keeps every existing test construction resident. The tracker is
    built unconditionally (cheap; the middleware and SSE generator use
    it either way). ``idle_exit_callback`` is the injectable exit seam
    — production ``None`` means SIGTERM-to-self; tests inject a flag
    setter (never a real SIGTERM in-suite, 10 §3 U13)."""
    refresh_hub = refresh_hub if refresh_hub is not None else ledger.RefreshHub()
    app_hub = app_hub if app_hub is not None else AppEventHub()
    runner = (
        runner
        if runner is not None
        else RealRunner(home=env.self_learn_home, refresh_callback=refresh_hub.force_refresh)
    )
    stop_event = asyncio.Event()
    tracker = ActivityTracker()
    # Attention round (design r2 §4.7): the inbox's ask turns and login
    # check run beside the verb runner, never behind it.
    ask_runner = ask_runner if ask_runner is not None else build_ask_runner(
        home=env.self_learn_home, publish=app_hub.publish_nowait)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        watch_task: asyncio.Task | None = None
        idle_task: asyncio.Task | None = None
        app.state.idle_task = None
        if start_watcher:
            watch_task = asyncio.ensure_future(
                ledger.watch_ledger(env.self_learn_home, refresh_hub, stop_event=stop_event)
            )
        if idle_exit_seconds > 0:
            monitor = IdleMonitor(
                tracker=tracker,
                subscriber_count=lambda: (
                    refresh_hub.subscriber_count + app_hub.subscriber_count
                ),
                runner_busy=lambda: runner.busy or _detached_mine_alive(app),
                pane_manager=app.state.pane_manager,
                window_seconds=idle_exit_seconds,
                exit_callback=idle_exit_callback,
                ask_busy=lambda: ask_runner.busy,
            )
            idle_task = asyncio.ensure_future(monitor.run())
            app.state.idle_task = idle_task
        ticker = asyncio.ensure_future(inbox_routes.attention_ticker(app))
        try:
            yield
        finally:
            ticker.cancel()
            await ask_runner.shutdown()
            stop_event.set()
            if watch_task is not None:
                watch_task.cancel()
            if idle_task is not None:
                idle_task.cancel()
            # Y-15 (code-review MINOR-2): the background pane drain no
            # longer lives inside any request uvicorn's graceful
            # shutdown waits for — tear the live session down with the
            # app so shutdown never leaks a free-floating drain task or
            # an open engine child.
            manager = getattr(app.state, "pane_manager", None)
            if manager is not None:
                await manager.shutdown()

    app = FastAPI(lifespan=lifespan)
    app.state.env = env
    app.state.runner = runner
    app.state.detached_mine_pid = None  # routes.mine_run
    app.state.refresh_hub = refresh_hub
    app.state.app_hub = app_hub
    app.state.ask_runner = ask_runner
    app.state.templates = _build_templates()
    app.state.watch_stop_event = stop_event
    app.state.activity_tracker = tracker
    app.state.pane_manager = pane.build_pane_manager(
        env=env, runner=runner, app_hub=app_hub, refresh_hub=refresh_hub
    )
    # 09 §11 Y-19 item 1: the next-record prefetch cache. One instance per
    # server (same lifetime as refresh_hub, which it is generation-gated
    # against — self_learn_ui.prefetch's module docstring has the full
    # staleness contract).
    app.state.detail_prefetch = DetailPrefetchCache()

    @app.exception_handler(ledger.ReadFailed)
    async def _read_failed(request, exc: ledger.ReadFailed):
        """A lesson read neither the host service nor the command could
        make (S-209): the page or action says the ledger could not be
        read, never "not found" or "nothing waiting", and nothing was
        done (`routes.read_failed_response`: the bar itself for an htmx
        action, a 503 page otherwise)."""
        return read_failed_response(request, exc)

    app.add_middleware(SecurityMiddleware, port=env.ui_port, token=token, tracker=tracker)
    app.include_router(router)
    for pages in (today_routes, library_routes, decision_routes, weekly_routes,
                  health_routes, settings_routes, you_findings_routes, you_routes, you_talk_routes):
        app.include_router(pages.router)
    app.include_router(inbox_routes.router)
    app.include_router(title_routes.router)
    app.include_router(summary_routes.router)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    return app
