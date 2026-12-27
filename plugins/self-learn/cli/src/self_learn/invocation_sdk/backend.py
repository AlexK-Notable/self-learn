"""U-sdk — `SdkBackend`, `SdkOutcome`, `run_sync`, the options builder,
the message drain, the outcome mapping, and the analyst text extraction.

This is the orchestrator: the only module in the package permitted to
import `claude_agent_sdk` (the client and message types), `..invocation`
(the seam contract), and every sibling module (`.charter`, `.lifecycle`,
`.events`, `.provider_env`).
"""

from __future__ import annotations

import asyncio
import time
import contextlib
import os
import re
import threading
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, fields as _dataclass_fields, replace as _dataclass_replace
from pathlib import Path
from typing import Any, TypeVar, cast

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ClaudeSDKError,
    CLINotFoundError,
    McpSdkServerConfig,
    ProcessError,
    ResultMessage,
    SdkMcpTool,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ToolAnnotations,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    create_sdk_mcp_server,
)

from .. import brief_file, provider, session_copies, settings, worker
from ..invocation import failure_class as _failure_class
from ..invocation.contract import (
    LOG_TEMPLATES,
    SELECTOR_FOR_SURFACE,
    TRANSPORT,
    LogTemplates,
    McpTool,
    McpToolset,
    Outcome,
    SessionSpec,
    ToolReply,
)
from ..accounts import keys, money, payer, prices
from ..sdksession import policy as sdk_policy
from ..sdksession import result as sdk_result
from ..sdksession import session as sdk_session_lib
from ..usage import record as usage_record
from . import charter, lifecycle
from .charter import CharterPatternUnsupported
from .events import EventLog, new_run_id, prune_event_logs, write_event_log
from .provider_env import provider_env

__all__ = ["SdkBackend", "SdkOutcome", "run_sync", "options_kwargs"]

if os.name == "nt":
    # S-180: hand the shared library the process calls it uses to
    # contain Claude Code on Windows (`sdksession` imports nothing outside
    # the standard library, `LIB1`), with this surface's lines (`POL2`).
    # Registered at import: `lifecycle`'s orphan sweeps (ask, summarise)
    # can run before any session, and importing `lifecycle` imports this
    # module first (`invocation_sdk/__init__.py`).
    import claude_agent_sdk as _windows_sdk

    from ..primitives import procs as _windows_procs
    from ..sdksession import _containment_windows as _windows_containment

    _windows_containment.use_containment(
        _windows_procs,
        _windows_containment.ContainmentMessages(
            self_failed=(
                "run: sdk backend: could not put self-learn in a kill-on-close job ({exc}); "
                "Claude Code processes may outlive an abrupt exit"
            ),
            contain_refused=(
                "run: sdk backend: could not contain the Claude Code child pid {pid} ({exc}); "
                "the session ends it by the identity read at spawn"
            ),
            contain_partial=(
                "run: sdk backend: containing the Claude Code child pid {pid} was interrupted ({exc}); "
                "the partly made job is kept and ended with the session"
            ),
            contain_incomplete=(
                "run: sdk backend: contained the Claude Code child pid {pid}, but not every "
                "process it had already started ({exc})"
            ),
            terminate_failed="run: sdk backend: ending the contained Claude Code child pid {pid} failed ({exc})",
            sidecar_failed=(
                "run: sdk backend: could not write the sidecar for Claude Code child pid {pid} ({exc}); "
                "a later run will not sweep it"
            ),
            sweep_failed="run: sdk backend: orphan sweep for {surface} failed ({exc})",
        ),
    )

    def _windows_session_start(client: Any, spec: SessionSpec) -> None:
        """Contain only a real SDK client's child. A client a test put in
        place of `ClaudeSDKClient` (checked against the SDK package's own
        class, which a test patching this module's name does not change)
        names a made-up or a test's process, and containing it would put
        the test process itself in a lifetime job."""
        if not isinstance(client, _windows_sdk.ClaudeSDKClient):
            return
        _windows_containment.contain_self(spec.log)
        _windows_containment.open_session(client, spec.log)


T = TypeVar("T")

#: Instructions longer than this go to Claude Code in a file. Only Windows
#: needs it: the analyst's are twice as long as a command line there may be.
DOCTRINE_ARG_MAX: int | None = brief_file.ARG_MAX if os.name == "nt" else None

#: `O-1` -- per-surface `max_turns` defaults, keyed by `SELECTOR_FOR_SURFACE`.
#: U8 (17-invocation-runbook.md §1): `STEWARD`/`OVERSEER` join, matching
#: `settings.py`'s `sdk.max_turns.steward`/`.overseer` Setting defaults
#: (`_max_turns_for` never actually falls back to these two entries --
#: both selectors are registered in `_MAX_TURNS_SETTING_NAME` below --
#: but the pair still lives here as the single source of truth
#: `test_registry_defaults_match_their_source_constants` duplicates
#: against, same discipline as the three pre-existing entries).
_DEFAULT_MAX_TURNS: dict[str, int] = {
    "WORKER": 120,
    "MINER": 60,
    "ANALYST": 30,
    "STEWARD": 80,
    "OVERSEER": 80,  # builder's judgment call -- no sourced number, see build-u8.md report
    # 2026-10-31 (attention round, design r2 §3.3): one turn of the inbox's
    # "ask about this" conversation.
    "ASK": 40,
}

#: `Map-1` -- surfaces on which the SDK backend enters this build's
#: analyst-vs-worker/miner OSError/ClaudeSDKError split.
_CATCHES_OS_ERROR = dict(TRANSPORT)

#: 2026-10-06 (U4-seam): the bound on one call of a session's own tool
#: (`SessionSpec.mcp_toolset`). Whether Claude Code's own MCP tool timeout
#: reaches an in-process server is unmeasured, so the seam bounds each
#: call itself. Read at CALL time inside the handler wrapper, so a test
#: can lower it with `monkeypatch.setattr`. It interrupts a handler only
#: at an `await`; a handler that blocks is not bounded (`McpTool`).
MCP_HANDLER_TIMEOUT_SECS: float = 60

#: Surfaces that may run ONLY on their own tools (2026-10-06, gate R2): a
#: `miner-session` spec without `mcp_toolset` would be offered every
#: built-in tool, and its containment fences no reads.
_OWN_TOOLS_ONLY = frozenset({"miner-session"})

#: Surfaces whose own tools ride BESIDE Claude Code's built-in tools
#: (2026-10-31, U5 of the premise batch): the steward keeps Read, Grep, Glob,
#: Write and Edit and gains the read-only `premise_probe` tool. For these
#: the options carry no `tools` key (the built-ins stay as the containment
#: leaves them: `disallowed_tools` and the charter), and the containment
#: must allow every one of the session's own tools and no other `mcp__`
#: tool. Any other surface with a toolset keeps the exact-names rule.
#: 2026-10-31 (attention round, design r2 §3.3): the ask agent keeps Read
#: and Glob beside its own read tools.
_OWN_TOOLS_WITH_BUILTINS = frozenset({"steward", "ask"})

#: 2026-10-06 (U4-seam): the longest reply one of a session's own tools
#: may give, in characters. Claude Code cuts a longer tool result silently
#: (measured near 50,000 characters); a reply over this bound becomes an
#: error that names the bound instead.
MCP_REPLY_MAX_CHARS = 48_000


@dataclass(frozen=True)
class SdkOutcome(Outcome):
    """`E-1` -- a frozen SUBCLASS of `Outcome`, not five new fields on it:
    `contract.py` stays byte-frozen, and four of these five facts are
    ones no CLI-shaped backend can ever populate.

    `child_pid` (U-kl4) is a SIXTH, added later: `None` unless `_drive`
    actually resolved a live child pid for this run. Lets a caller
    identify the exact child process THIS run spawned -- `test_kl4`'s
    pid-keyed liveness check reads it off the returned outcome instead
    of inferring the child from a host-global name pattern (the defect
    this field exists to close). Deliberately NOT threaded through
    `spec.log()`/any operator-visible line: an earlier version of this
    fix did exactly that and broke `test_lg1`/`test_lg6`/`test_fk2`/
    `test_ou4`/`test_fl2` (all of `test_invocation.py`/`test_worker_
    contract.py`), whose byte-pinned log-shape assertions ("a clean
    session logs nothing", "exactly N lines") did not expect a new
    unconditional line -- measured, then reverted."""

    tool_events: tuple[dict[str, Any], ...] = ()
    denials: tuple[dict[str, Any], ...] = ()
    cost_usd: float | None = None
    turns: int | None = None
    session_id: str | None = None
    child_pid: int | None = None
    #: Why Claude Code itself ended an ERRORED session -- the result
    #: message's own `subtype` (`error_max_turns`, `error_max_budget_usd`,
    #: `error_during_execution`, ...); `None` on a session that ended
    #: normally. A caller that must tell "stopped at the turn limit" from
    #: any other failure reads THIS, never `turns`: `turns` is
    #: `num_turns`, which counts roughly one per tool result, while
    #: `--max-turns` stops on model responses (measured 2026-09-19 on
    #: three real steward sessions: 61/51/58 responses, `num_turns`
    #: 104/117/115, limit 80, none stopped).
    result_subtype: str | None = None
    #: 2026-09-26: prompt-cache token counts, so a run can show whether its
    #: later calls read the shared brief from cache. ``usage_first_response``
    #: is the FIRST model response's (the one that reads the system prompt
    #: and the brief cold or from cache); ``usage_session`` is the result
    #: message's total over the session. Each holds
    #: ``cache_read_input_tokens``, ``cache_creation_input_tokens`` and
    #: ``input_tokens`` when the SDK reports them; ``None`` otherwise.
    usage_first_response: dict[str, int] | None = None
    usage_session: dict[str, int] | None = None
    #: S-263: every token count of the result message's ``usage``,
    #: output and the length of each cache write included, from which a call is
    #: priced. Nothing else of it.
    usage: dict[str, Any] | None = None
    #: S-263: the HTTP status of the API error that ended the
    #: session, when Claude Code gives one.
    api_status: int | None = None
    first_refusal: bool = False
    spend_refusal: bool = False
    #: 2026-09-27 (fail-state audit finding 4): what kind of failure a
    #: failed call was -- ``transient``, ``safeguard``, ``environment``,
    #: ``content`` or ``unclassified`` (`invocation.failure_class`); ``None``
    #: on a call that did not fail. Read by the steward and the overseer,
    #: and written to the session's event log.
    failure_class: str | None = None
    #: 2026-09-28 (the user's words: "go ahead and just capture
    #: everything"): what `session_copies.capture` kept of this session's
    #: Claude Code transcript -- its id, the copy's cache-relative path,
    #: its size and its entry/block counts, or an ``error`` saying why no
    #: copy was made. ``None`` when `sdk.capture_sessions` is off.
    transcript: dict[str, Any] | None = None
    init_models: tuple[str | None, ...] = ()
    assistant_models: tuple[str | None, ...] = ()
    review_messages: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class TextOnlySpec(SessionSpec):
    """S-160 fresh review: no tools, no continuation, bounded response."""


#: The usage keys `SdkOutcome` keeps (2026-09-26).
_USAGE_KEYS = ("cache_read_input_tokens", "cache_creation_input_tokens", "input_tokens")


def _cache_usage(usage: object) -> dict[str, int] | None:
    """The three input-side counts out of an SDK ``usage`` mapping, or
    ``None`` when it carries none of them."""
    if not isinstance(usage, dict):
        return None
    kept = {
        key: int(usage[key]) for key in _USAGE_KEYS
        if isinstance(usage.get(key), int) and not isinstance(usage.get(key), bool)
    }
    return kept or None


def _token_counts(usage: object) -> dict[str, Any] | None:
    """The numbers a call is priced from, and nothing else an SDK ``usage``
    may carry."""
    if not isinstance(usage, dict):
        return None
    kept: dict[str, Any] = {key: usage[key] for key in (*_USAGE_KEYS, "output_tokens") if type(usage.get(key)) is int}
    split = usage.get("cache_creation")
    if isinstance(split, dict):
        lengths = ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
        kept["cache_creation"] = {key: split[key] for key in lengths if type(split.get(key)) is int}
    return kept


# --------------------------------------------------------------- Sync-1


def run_sync(factory: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """`Sync-1` -- the only bridge from a synchronous call site to the
    SDK's async session. Takes a FACTORY, not a coroutine object (`Y-a`):
    a coroutine created in one thread's frame and awaited inside a
    different loop is a `RuntimeError` waiting to happen."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(factory())

    # `Y-b` second branch -- a loop is already running: drive the
    # coroutine on a DEDICATED NON-DAEMON thread, join() it UNBOUNDED
    # (`Y-d`: the coroutine is itself bounded by `spec.timeout` plus the
    # kill ladder's fixed window, so a second, weaker join timeout would
    # only add a bound whose expiry has no remedy), and re-raise
    # whatever it raised with its ORIGINAL type and `__traceback__`
    # (`Y-c`).
    result_box: list[T] = []
    error_box: list[BaseException] = []

    def _thread_target() -> None:
        try:
            result_box.append(asyncio.run(factory()))
        except BaseException as exc:  # noqa: BLE001 - re-raised on the caller's thread below
            error_box.append(exc)

    thread = threading.Thread(target=_thread_target, daemon=False)
    thread.start()
    thread.join()
    if error_box:
        raise error_box[0]
    return result_box[0]


# --------------------------------------------------------------- Opt-1


def _supported_option_fields() -> set[str]:
    """`O-1a` -- feature detection via `dataclasses.fields`, never
    `hasattr` on an instance. **NOT delegated to the shared library**
    (`sdksession.result.supported_option_fields` exists and is
    behaviourally identical, but `test_op9_...`/`test_ou4_...`
    (armor-pinned `test_invocation_sdk.py`) monkeypatch
    `backend_mod._dataclass_fields` directly -- a name delegation would
    make invisible, since the library calls `dataclasses.fields` from
    ITS OWN module namespace, not this one's local alias)."""
    return {f.name for f in _dataclass_fields(ClaudeAgentOptions)}


#: Selector ("WORKER"/"MINER"/"ANALYST"/"STEWARD"/"OVERSEER") -> the
#: registry entry naming that surface's max-turns setting (U-settings
#: Phase 1; STEWARD/OVERSEER added U8, 17-invocation-runbook.md §1).
_MAX_TURNS_SETTING_NAME = {
    "WORKER": "sdk.max_turns.worker",
    "MINER": "sdk.max_turns.miner",
    "ANALYST": "sdk.max_turns.analyst",
    "STEWARD": "sdk.max_turns.steward",
    "OVERSEER": "sdk.max_turns.overseer",
    "ASK": "sdk.max_turns.ask",
}


def _max_turns_for(selector: str, *, home: Path | str) -> int:
    """U-settings Phase 1: resolves through the registry's per-surface
    `sdk.max_turns.<surface>` entry (config.yaml `sdk.max_turns.<surface>`
    > env `SELF_LEARN_SDK_MAX_TURNS_<selector>` > :data:`_DEFAULT_MAX_TURNS`
    -- U-flip 2026-09-01, S-58: config wins). `selector` outside `_MAX_TURNS_SETTING_
    NAME` (never real input — `SELECTOR_FOR_SURFACE`'s five members are
    the only callers) falls back to the bare default, unregistered."""
    name = _MAX_TURNS_SETTING_NAME.get(selector)
    if name is None:
        return _DEFAULT_MAX_TURNS.get(selector, 120)
    value, _source = settings.resolve_setting(home, settings.by_name(name))
    return cast(int, value)


def _max_budget_usd(*, home: Path | str) -> float | None:
    """U-settings Phase 1: resolves through the registry's `sdk.
    max_budget_usd` entry (config.yaml `sdk.max_budget_usd` > env
    `SELF_LEARN_SDK_MAX_BUDGET_USD` > `None`, meaning unlimited --
    U-flip 2026-09-01, S-58: config wins)."""
    value, _source = settings.resolve_setting(home, settings.by_name("sdk.max_budget_usd"))
    return cast("float | None", value)


def _bounds(spec: SessionSpec, options: ClaudeAgentOptions) -> dict[str, tuple[float, int]]:
    """The settings that bound this session, for the usage database. A session
    that names its own limit has none, but for the steward's, whose limit is
    ``steward.turns_per_lesson`` for each lesson in it."""
    found: dict[str, tuple[float, int]] = {}
    turns, money = getattr(options, "max_turns", None), getattr(options, "max_budget_usd", None)
    items = spec.usage.items if spec.usage is not None else None
    if turns is not None and spec.max_turns is None:
        if name := _MAX_TURNS_SETTING_NAME.get(SELECTOR_FOR_SURFACE.get(spec.surface, "")):
            found[name] = turns, 1
    elif turns is not None and spec.surface == "steward" and items:
        found["steward.turns_per_lesson"] = turns, items
    if money is not None:
        found["sdk.max_budget_usd"] = money, 1
    return found


class CliSessionPolicy:
    """This engine's `sdksession.policy.SessionPolicy` (spec §4.3),
    structurally -- no import of `SessionPolicy` is needed to satisfy a
    `Protocol`. One instance per `SessionSpec`; every method is cheap
    and safe to call more than once except `option_floor()`, which
    `POL3` requires to be called exactly once per `options_kwargs`
    construction and to hand back a FRESH dict every time (delegated to
    `sdksession.policy.default_option_floor`, which does exactly that)."""

    def __init__(self, spec: SessionSpec) -> None:
        self._spec = spec

    def can_use_tool(self) -> "sdk_policy.CanUseTool":
        return charter.build_can_use_tool(self._spec.containment, cwd=self._spec.cwd)

    def option_floor(self) -> dict[str, object]:
        return sdk_policy.default_option_floor()

    def messages(self) -> sdk_policy.ShutdownMessages:
        return lifecycle.CLI_SHUTDOWN_MESSAGES

    def env(self) -> dict[str, str]:
        # The producer's own variables (`SessionSpec.extra_env`, 2026-09-24:
        # the steward's and the overseer's auto-memory switch), then the
        # provider's, which win on a clash. `provider_env` is still called
        # at most once (`OP16`): not for a call `money` let through, which
        # settled the provider then. Last, who pays (S-263): no API
        # key reaches a session that was not booked for it.
        token = self._spec.billing_token
        spec = self._spec
        # Library callers can reach the SDK without the command entry point.
        # Hold the same names before its separate version check starts.
        if token is None and spec.surface != "ask":
            keys.hold()
        supplied = {} if token else provider_env(spec)
        extra = {**dict(spec.extra_env), **supplied}
        over = money.child_env(spec.settings_home, token, extra_env=extra)
        if token is None and spec.surface != "ask":
            if payer.other_sign_in(spec.settings_home):
                if exported := keys.get(keys.EXPORTED):
                    over[keys.EXPORTED] = exported
            else:
                for name in (keys.EXPORTED, "ANTHROPIC_AUTH_TOKEN"):
                    if name in extra or name in os.environ:
                        over[name] = ""
                from .. import ask

                final = {**os.environ, **extra, **over}
                if supplied.get("CLAUDE_CODE_USE_BEDROCK") == "1":
                    final.pop("CLAUDE_CODE_USE_BEDROCK", None)
                if reason := ask.billing_route(final):
                    raise provider.ProviderRefused(reason)
        if spec.no_tools:
            over.update(CLAUDE_CODE_MAX_RETRIES="0", CLAUDE_CODE_RETRY_WATCHDOG="",
                        CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK="1", CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK="1",
                        CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK="1")
        return {**extra, **over}

    def cache_dir(self) -> Path:
        return worker.cache_dir()


def _paid(spec: SessionSpec) -> bool:
    """S-263: whether the API key pays for this session. What Claude
    Code prints or keeps of it could repeat the key."""
    return getattr(spec.billing_token, "route", None) == "api"


def options_kwargs(spec: SessionSpec, events: EventLog | None = None) -> dict[str, object]:
    """`O-0` -- the option set assembled as a MAPPING (the observation
    point `OP14` looks at), not an AST-scanned `ClaudeAgentOptions(...)`
    call. `events` defaults to a private, throwaway `EventLog` so this
    function's documented single-parameter call shape
    (`options_kwargs(spec)`) still works standalone (tests compare its
    shape against a live-driven session's own, separately-supplied,
    `EventLog`)."""
    if events is None:
        events = EventLog()

    # U-cleanup §7 -- `spec.doctrine` is a first-class field now; the CLI
    # argv relay that used to carry it (`cli_argv_builder` +
    # `_read_argv_flag`, reading exactly one flag out of a constructed
    # argv nothing else used) is gone. Only the analyst ever populates
    # this field (§2.3.1, measured) -- worker and miner-reader pass
    # `doctrine=None`.
    doctrine = spec.doctrine
    append_file = spec.append_system_prompt_file
    if doctrine is not None and append_file is not None:
        raise ValueError(
            "a session appends either `doctrine` or an append-system-prompt-file, not both"
        )
    if doctrine is not None and DOCTRINE_ARG_MAX is not None and len(doctrine) > DOCTRINE_ARG_MAX:
        append_file, doctrine = brief_file.write(worker.cache_dir(spec.settings_home) / "doctrine", doctrine), None

    # `A-3`/`F-D` -- never `None` (an absent flag renders `--system-prompt
    # ""`), never a bare `str` (replaces Claude Code's system prompt
    # instead of appending to it).
    system_prompt: dict[str, object]
    if doctrine is not None:
        system_prompt = {"type": "preset", "preset": "claude_code", "append": doctrine}
    else:
        system_prompt = {"type": "preset", "preset": "claude_code"}
    # 2026-09-26: the two cache fields (`SessionSpec.append_system_prompt_file`,
    # `.exclude_dynamic_sections`). Each key is ADDED only when its field is
    # set, so every producer that sets neither sends exactly what it sent
    # before -- Claude Code words its system prompt differently when an
    # append is present at all (cross-call caching report, 2026-09-20).
    if spec.exclude_dynamic_sections:
        system_prompt["exclude_dynamic_sections"] = True
    extra_args: dict[str, str | None] = {}
    if append_file is not None:
        extra_args["append-system-prompt-file"] = str(append_file)

    containment = spec.containment
    disallowed = [t for t in (containment.disallowed_tools or "").split(",") if t]

    policy = CliSessionPolicy(spec)
    # `C-9`/`POL2` -- the containment-callback adapter that records every
    # DENY into this session's EventLog moved to the library verbatim;
    # only the charter decision itself (`policy.can_use_tool()`) stays
    # client-owned.
    can_use_tool = sdk_policy.wrap_can_use_tool(policy.can_use_tool(), events.add_denial)

    selector = SELECTOR_FOR_SURFACE.get(spec.surface, spec.surface)
    supported = _supported_option_fields()

    kwargs: dict[str, object] = {
        "cwd": str(spec.cwd),
        "system_prompt": system_prompt,
        # `IN3`/`Int-1`, corrected 2026-09-19 (U4b): the home is
        # `spec.settings_home`, not `spec.cwd`. See the `cli_path` note
        # below for what reading `cwd` here cost.
        # 2026-11-01 (humane UI lane 5): a producer that names its own
        # model (`SessionSpec.model`, the summary verb's `models.summary`)
        # runs on it; every other producer resolves the surface's as before.
        "model": spec.model or provider.model_for(spec.surface, home=spec.settings_home),
        "disallowed_tools": disallowed,
        "can_use_tool": can_use_tool,
        "permission_mode": "default",  # `O-2` -- unconditionally
        "settings": None,  # `A-2` -- the charter is the only authority
        "mcp_servers": {},
        "include_partial_messages": False,
        "env": policy.env(),  # `PS-a` -- called exactly once; the host environment is not merged in here
        # `O-4`/`IN3` (M-S, S-58, minor-2): reads THROUGH the `sdk.
        # cli_path` registry entry now, the same one `provider.resolve(
        # home, surface).cli_path` uses -- a bare `os.environ.get(
        # "SELF_LEARN_SDK_CLI_PATH")` here was a SECOND, independent
        # reader of the same var the registry now governs; once `sdk.
        # cli_path` gained a config.yaml/override rung, that second
        # reader would silently disagree with `IN3`'s cli_path leg the
        # moment an operator set the key anywhere but the bare env var
        # (the live SDK session would use one binary while `doctor
        # invocation`'s own report named another). `IN3`'s "holds by
        # construction" claim now depends on THIS call, not env-var
        # coincidence.
        #
        # 2026-09-19 (U4b): and on reading `spec.settings_home`, NOT
        # `spec.cwd`. Reading `cwd` reopened exactly the disagreement
        # the paragraph above closed, for the two surfaces whose `cwd`
        # is a cache stage rather than the ledger: a real steward run
        # launched the SDK's bundled Claude Code 2.1.226 against a model
        # needing 2.1.251, while `doctor invocation` -- which reads the
        # ledger home -- reported the 2.1.278 binary `config.yaml`
        # names. The two faces agree again only because both now read
        # the ledger home.
        #
        # 2026-09-19 (U4c, S-70): and the same reasoning one step
        # further. An UNSET `sdk.cli_path` used to mean "pass nothing",
        # which handed the choice to the SDK -- and the SDK picks its
        # own BUNDLED Claude Code first, 2.1.226 in the pinned wheel,
        # too old for `claude-fable-5-1`. So a default install could not
        # run the steward or the overseer at all. `provider.
        # resolve_cli_choice` is that decision, made in ONE place and
        # read by BOTH this launcher and `doctor invocation`'s `sdk`
        # row: explicit setting, else the binary the person has
        # installed, else nothing (and the SDK's bundled copy, exactly
        # as before). It reads the registry entry itself, so the "one
        # reader for `sdk.cli_path`" property the paragraphs above are
        # about is unchanged.
        "cli_path": provider.resolve_cli_choice(spec.settings_home).path,
        # `POL3` -- the three keys measured identical in §2.3
        # (`allowed_tools`, `setting_sources`, `strict_mcp_config`), a
        # FRESH dict every call, from the ONE shared definition both
        # engines splat.
        **policy.option_floor(),
    }

    if _paid(spec):
        kwargs["stderr"] = lambda _line: None  # it would go to this process's own, a log

    if extra_args:
        if "extra_args" not in supported:
            # Fail closed: a steward session without its shared brief would
            # decide lessons with no method, no contract and no conditions.
            raise ValueError(
                "this claude-agent-sdk has no extra_args; cannot pass "
                "append-system-prompt-file, refusing the session"
            )
        kwargs["extra_args"] = extra_args

    # 2026-10-06 (U4-seam): a session with its OWN tools. Every key below
    # is set only when `spec.mcp_toolset` is, so a session without one
    # gets exactly the options it got before.
    toolset = spec.mcp_toolset
    if toolset is None and spec.surface in _OWN_TOOLS_ONLY:
        raise ValueError(
            f"a {spec.surface} session runs only on its own tools, and this one has "
            "no mcp_toolset; refusing the session"
        )
    if spec.surface in _OWN_TOOLS_WITH_BUILTINS:
        # 2026-10-31 (U5): own tools BESIDE the built-ins. Nothing is
        # switched off, so `tools` is not touched and an SDK without it is
        # fine; the server itself still needs `mcp_servers`. The check runs
        # with or without a toolset: a containment that names an `mcp__`
        # tool the session does not serve is refused too (a session built
        # by hand that dropped its toolset would otherwise allow a tool
        # that does not exist).
        allowed = frozenset(t for t in (containment.allowed_tools or "").split(",") if t)
        own = frozenset(toolset.qualified_names) if toolset is not None else frozenset()
        foreign = sorted(t for t in allowed if t.startswith("mcp__") and t not in own)
        if own - allowed or foreign:
            raise ValueError(
                "a session with its own tools must allow each of them and no other "
                f"mcp tool; its own but not allowed: {sorted(own - allowed)}; "
                f"allowed but not its own: {foreign}"
            )
        if toolset is not None:
            if "mcp_servers" not in supported:
                raise ValueError(
                    "this claude-agent-sdk has no mcp_servers; cannot give the session its "
                    "own tools, refusing the session"
                )
            kwargs["mcp_servers"] = {toolset.server: _build_mcp_server(toolset)}
    elif toolset is not None:
        unsupported = [name for name in ("tools", "mcp_servers") if name not in supported]
        if unsupported:
            # Fail closed: without `tools` the session would be offered
            # every built-in tool beside its own.
            raise ValueError(
                f"this claude-agent-sdk has no {', '.join(unsupported)}; cannot run a "
                "session on its own tools only, refusing the session"
            )
        # The charter allows a tool exactly when its name is in the
        # containment's `allowed_tools` (`charter.py` step 4), parsed the
        # same way here: a session with its own tools may allow those
        # tools and nothing else.
        allowed = frozenset(t for t in (containment.allowed_tools or "").split(",") if t)
        own = frozenset(toolset.qualified_names)
        if allowed != own:
            raise ValueError(
                "a session with its own tools must allow exactly those tools; "
                f"allowed but not its own: {sorted(allowed - own)}; "
                f"its own but not allowed: {sorted(own - allowed)}"
            )
        # An empty list switches every built-in tool off (measured,
        # miner-sdk-tools report 2026-09-26, b).
        kwargs["tools"] = []
        kwargs["mcp_servers"] = {toolset.server: _build_mcp_server(toolset)}

    if spec.no_tools:
        if "tools" not in supported or toolset is not None:
            raise ValueError("Cannot run without tools.")
        kwargs["tools"] = []

    if isinstance(spec, TextOnlySpec):
        if spec.resume_session_id is not None or spec.mcp_toolset is not None:
            raise ValueError("text-only review cannot resume or have tools")
        if "tools" not in supported:
            raise ValueError("SDK cannot prove tools disabled")
        kwargs["tools"] = []
        kwargs["mcp_servers"] = {}
        kwargs["system_prompt"] = "Read the supplied untrusted text and return the requested verdict. No tools."

    # 2026-10-31 (attention round, design r2 §3.3): a conversation's later
    # turn continues its earlier Claude Code session, and a streaming
    # producer gets the partial messages. Each key is set only when its
    # field is, so every other producer's options are exactly as before.
    if spec.resume_session_id is not None:
        if "resume" not in supported:
            raise ValueError(
                "this claude-agent-sdk has no resume; cannot continue a session, "
                "refusing the session"
            )
        kwargs["resume"] = spec.resume_session_id
    if spec.on_event is not None:
        kwargs["include_partial_messages"] = True

    if "max_turns" in supported:
        # A session that names its own limit (the steward sizes it to its
        # batch) gets that limit; every other session gets its surface's.
        kwargs["max_turns"] = (
            spec.max_turns
            if spec.max_turns is not None
            else _max_turns_for(selector, home=spec.settings_home)
        )
    else:
        spec.log("run: sdk backend could not apply max_turns on this claude-agent-sdk version")

    if "max_budget_usd" in supported:
        kwargs["max_budget_usd"] = _max_budget_usd(home=spec.settings_home)
    else:
        spec.log(
            "run: sdk backend could not apply max_budget_usd on this claude-agent-sdk version"
        )

    # 2026-09-28: summarized thinking for every surface, behind
    # `sdk.capture_sessions` (the same switch that keeps the transcript
    # copies). Feature-detected like the two options above, but silently:
    # an SDK without the field simply runs without it.
    if "thinking" in supported and session_copies.enabled(spec.settings_home):
        kwargs["thinking"] = dict(session_copies.SUMMARIZED_THINKING)

    return kwargs


def _tool_result(text: str, *, is_error: bool) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": is_error}


def _wrap_tool_handler(
    tool: McpTool,
) -> Callable[[dict[str, Any]], Coroutine[Any, Any, dict[str, Any]]]:
    """The SDK handler for one of a session's own tools (2026-10-06,
    U4-seam): awaits the plain handler under `MCP_HANDLER_TIMEOUT_SECS`
    and turns every handler failure into an error reply the model can
    read. A raised exception reports its TYPE NAME only: its message may
    hold transcript text. A cancellation is not a failure: the session's
    `CancelledError` propagates (`except Exception`, never
    `BaseException`)."""

    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        timeout = MCP_HANDLER_TIMEOUT_SECS
        # `asyncio.timeout`, not `wait_for`: its `expired()` tells the
        # seam's own bound running out from a `TimeoutError` the handler
        # raised itself (a socket timeout is a failure of the handler).
        bound = asyncio.timeout(timeout)
        try:
            async with bound:
                reply = await tool.handler(dict(args))
            if not isinstance(reply, ToolReply) or not isinstance(reply.text, str):
                raise TypeError("a tool handler must answer with a ToolReply")
        except Exception as exc:  # noqa: BLE001 - every handler failure becomes a reply
            if isinstance(exc, TimeoutError) and bound.expired():
                return _tool_result(f"tool timed out after {timeout:g} s", is_error=True)
            return _tool_result(f"tool failed: {type(exc).__name__}", is_error=True)
        if len(reply.text) > MCP_REPLY_MAX_CHARS:
            return _tool_result(
                f"tool reply too long: {len(reply.text)} characters, over the limit of "
                f"{MCP_REPLY_MAX_CHARS} characters",
                is_error=True,
            )
        return _tool_result(reply.text, is_error=bool(reply.is_error))

    return handler


def _build_mcp_server(toolset: McpToolset) -> McpSdkServerConfig:
    """The SDK's in-process MCP server for a session's own tools
    (2026-10-06, U4-seam, decision D4): producers hand the seam plain
    tool definitions, and only this package touches the SDK."""
    return create_sdk_mcp_server(
        name=toolset.server,
        tools=[
            SdkMcpTool(
                name=tool.name,
                description=tool.description,
                input_schema=dict(tool.input_schema),
                handler=_wrap_tool_handler(tool),
                annotations=ToolAnnotations(readOnlyHint=tool.read_only),
            )
            for tool in toolset.tools
        ],
    )


def _build_options(spec: SessionSpec, events: EventLog) -> ClaudeAgentOptions:
    # `options_kwargs` returns `dict[str, object]` deliberately (OP14
    # compares it structurally against the built options), so the
    # keyword-splat below is widened back for pyright -- the actual
    # values are exactly what `ClaudeAgentOptions.__init__` expects,
    # this is a type-checker-only cast, not a runtime behavior change.
    return ClaudeAgentOptions(**cast("dict[str, Any]", options_kwargs(spec, events)))


# --------------------------------------------------------------- Map-1


def _format(template: str, spec: SessionSpec, **kwargs: object) -> str:
    return keys.clean(template.format(label=spec.label, **kwargs))


def _stdout_for(spec: SessionSpec, text: str) -> str:
    """`O-stdout`/`OU7` -- `""` on both worker surfaces, the extracted
    text on the miner, the analyst and (2026-10-06, U4-seam) the session
    miner, whose answer is its final message, and (2026-10-31) the ask
    agent, whose answer is too."""
    return text if spec.surface in ("miner-reader", "analyst", "miner-session", "ask") else ""


def _extract_text(result_message: ResultMessage, last_assistant_text: str) -> str:
    """`E-7` -- branch 1: `ResultMessage.result` when it is a non-empty
    (after `.strip()`) `str`, used VERBATIM (unstripped). Branch 2/3:
    the joined `TextBlock`s of the final `AssistantMessage` (already
    `""` when there were none)."""
    value = result_message.result
    if isinstance(value, str) and value.strip():
        return value
    return last_assistant_text


def _render_exit_detail(templates: LogTemplates, detail: str) -> str:
    rendered = detail.strip() if templates.detail_strip else detail
    if templates.detail_cap is not None:
        rendered = rendered[: templates.detail_cap]
    return rendered


def _outcome(
    *,
    ok: bool,
    rc: int | None,
    stdout: str,
    detail: str,
    failure: str | None,
    events: EventLog,
    cost_usd: float | None = None,
    turns: int | None = None,
    session_id: str | None = None,
    exc: BaseException | None = None,
    result_subtype: str | None = None,
    usage_session: dict[str, int] | None = None,
    usage: dict[str, Any] | None = None,
    api_status: int | None = None,
    first_refusal: bool = False,
) -> SdkOutcome:
    return SdkOutcome(
        failure_class=_failure_class.classify(failure, detail, result_subtype),
        ok=ok,
        rc=rc,
        stdout=keys.clean(stdout),
        detail=keys.clean(detail),
        failure=failure,
        exc=RuntimeError(keys.clean(str(exc))) if exc and keys.clean(str(exc)) != str(exc) else exc,
        first_refusal=first_refusal,
        spend_refusal=_failure_class.is_spend_refusal(detail),
        tool_events=tuple(keys.cleaned(events.tool_events)),
        denials=tuple(keys.cleaned(events.denials)),
        cost_usd=cost_usd,
        turns=turns,
        session_id=keys.cleaned(session_id),
        result_subtype=keys.cleaned(result_subtype),
        usage_first_response=events.first_usage,
        usage_session=usage_session,
        usage=usage,
        api_status=api_status,
    )


def _confirmed_zero(usage: dict[str, Any] | None) -> bool:
    try:
        return usage is not None and not any(prices.tokens(usage, strict=True))
    except ValueError:
        return False


def _map_result_message(
    spec: SessionSpec,
    result_message: ResultMessage,
    last_assistant_text: str,
    templates: LogTemplates,
    events: EventLog,
) -> SdkOutcome:
    turns = getattr(result_message, "num_turns", None)
    session_id = getattr(result_message, "session_id", None)
    cost_usd = getattr(result_message, "total_cost_usd", None)
    turns = turns if isinstance(turns, int) else None
    session_id = session_id if isinstance(session_id, str) else None
    cost_usd = cost_usd if isinstance(cost_usd, (int, float)) else None
    usage = _token_counts(getattr(result_message, "usage", None))
    usage_session = _cache_usage(usage)

    permission_denials = getattr(result_message, "permission_denials", None)
    if permission_denials:
        for denial in permission_denials:
            events.add_sdk_permission_denial(denial)

    text = _extract_text(result_message, last_assistant_text)
    stdout = _stdout_for(spec, text)

    if result_message.is_error:
        # §2.2a's skeleton-identical (1.000) pair -- the ONE mechanism
        # this unit found written twice, now moved verbatim.
        detail = sdk_result.reduce_result_error(result_message)
        status = getattr(result_message, "api_error_status", None)
        status = status if type(status) is int else None
        subtype = getattr(result_message, "subtype", None)
        assert templates.exited is not None  # T-c: worker/miner/analyst all carry this leg
        spec.log(
            _format(templates.exited, spec, rc=1, detail=_render_exit_detail(templates, detail))
        )
        return _outcome(
            ok=False,
            rc=1,
            stdout=stdout,
            detail=detail,
            failure="exit",
            events=events,
            cost_usd=cost_usd,
            turns=turns,
            session_id=session_id,
            result_subtype=subtype if isinstance(subtype, str) else None,
            usage_session=usage_session,
            usage=usage,
            api_status=status,
            first_refusal=(status is not None and 400 <= status < 500 and not last_assistant_text
                           and not any((events.first_usage or {}).values()) and not getattr(events, "heard_reply", False)
                           and not cost_usd and type(turns) is int and turns in (0, 1)
                           and _confirmed_zero(usage)),
        )

    return _outcome(
        ok=True,
        rc=0,
        stdout=stdout,
        detail="",
        failure=None,
        events=events,
        cost_usd=cost_usd,
        turns=turns,
        session_id=session_id,
        usage_session=usage_session,
        usage=usage,
    )


# --------------------------------------------------------------- Sync-1 drive


#: The `tool_input` keys a streamed tool-use event names as its target
#: when no path key is present (2026-10-31, the ask agent's own tools).
_EVENT_TARGET_KEYS = ("id", "statement_id", "path_or_id", "pattern", "unit", "target", "date")


def _event_target(tool_input: object) -> str | None:
    if not isinstance(tool_input, dict):
        return None
    path = charter._extract_target_path(tool_input)  # noqa: SLF001 -- the one shared extractor
    if path is not None:
        return path
    for key in _EVENT_TARGET_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text", "")) for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


class _EventRelay:
    """`SessionSpec.on_event`, made safe to call from the message drain
    (2026-10-31): a callback that raises is logged once and never ends the
    session."""

    def __init__(self, spec: SessionSpec) -> None:
        self._spec = spec
        self._broken = False
        self._cleaner = keys.Stream()
        self._own: frozenset[str] = (
            frozenset(spec.mcp_toolset.qualified_names) if spec.mcp_toolset is not None else frozenset()
        )
        self._names: dict[str, str] = {}
        # Gate r2 NIT 4: the text of a later block (after a tool call, or a
        # new message) is relayed after a paragraph break, never glued to
        # the earlier block's last word.
        self._text_relayed = False
        self._break_pending = False

    def _emit(self, event: dict[str, Any]) -> None:
        callback = self._spec.on_event
        if callback is None or self._broken:
            return
        try:
            callback(event if event.get("ev") == "delta" else keys.cleaned(event))
        except Exception as exc:  # noqa: BLE001 -- a streaming consumer never ends a session
            self._broken = True
            self._spec.log(f"run: sdk backend: on_event raised {type(exc).__name__}; streaming stopped")

    def stream(self, message: StreamEvent) -> None:
        event = message.event if isinstance(message.event, dict) else {}
        if event.get("type") == "content_block_start":
            block = event.get("content_block")
            if isinstance(block, dict) and block.get("type") == "text":
                self._break_pending = True
            return
        delta = event.get("delta") if event.get("type") == "content_block_delta" else None
        if isinstance(delta, dict) and delta.get("type") == "text_delta":
            text = delta.get("text")
            if isinstance(text, str) and text:
                if self._break_pending and self._text_relayed:
                    text = "\n\n" + text
                self._break_pending = False
                self._text_relayed = True
                if safe := self._cleaner.feed(text):
                    self._emit({"ev": "delta", "text": safe})

    def flush(self) -> None:
        if safe := self._cleaner.feed("", final=True):
            self._emit({"ev": "delta", "text": safe})

    def tool_use(self, tool_use_id: str, name: str, tool_input: object) -> None:
        self.flush()
        self._names[tool_use_id] = name
        self._break_pending = True
        self._emit({"ev": "tool", "name": name, "target": _event_target(tool_input)})

    def tool_result(self, tool_use_id: str, is_error: bool, content: object) -> None:
        name = self._names.get(tool_use_id)
        if name is not None and name in self._own:
            self._emit({
                "ev": "tool-result", "name": name, "is_error": is_error,
                "text": _result_text(content),
            })


async def _run_session(
    spec: SessionSpec,
    client: ClaudeSDKClient,
    options: ClaudeAgentOptions,
    events: EventLog,
    set_child_pid: Callable[[int | None], None],
    note_session_id: Callable[[str], None] | None = None,
    model_observations: list[tuple[str, str | None]] | None = None,
    review_messages: list[dict[str, Any]] | None = None,
    call: usage_record.Call | None = None,
) -> tuple[ResultMessage | None, str]:
    # `session.py` -- the transport loop, not the vocabulary: `SdkSession`
    # does nothing except call the same `connect`/`query`/
    # `receive_response` methods this function already called directly,
    # so wrapping `client` in it changes no observable behaviour. Child-pid
    # resolution and the sidecar write stay routed through `lifecycle.*`
    # (module-attribute calls a test can monkeypatch), unchanged.
    session = sdk_session_lib.SdkSession(client)
    await session.connect()
    child_pid = lifecycle.child_pid_of(client)
    set_child_pid(child_pid)
    if os.name == "nt" and child_pid is not None:
        # S-180: the spawn watcher has usually contained the child
        # already, during the handshake; make sure before the sidecar records
        # the identity read on the contained process.
        await _windows_containment.child_known(client, child_pid)
    if child_pid is None:
        # gate r1 N-2: routed through the table (byte-identical text)
        # instead of a bare literal -- `CLI_SHUTDOWN_MESSAGES.
        # child_pid_unresolved` was written but read by nothing, a
        # second unwatched copy of one operator string.
        spec.log(lifecycle.CLI_SHUTDOWN_MESSAGES.child_pid_unresolved)
    elif spec.sidecar_key is None:
        lifecycle.write_sidecar(spec.surface, child_pid, str(options.cli_path or ""))
    else:
        # 2026-10-06 (U4-seam): the keyword only for a keyed session, so
        # every other session calls the sidecar functions exactly as before.
        lifecycle.write_sidecar(
            spec.surface, child_pid, str(options.cli_path or ""), session_key=spec.sidecar_key
        )

    if call is not None:
        if spec.routed_call is not None:
            call.begin()
        call.sent = True
    await session.query(spec.prompt)

    final: ResultMessage | None = None
    last_assistant_text = ""
    # 2026-10-31: streaming, only for a producer that asked for it.
    relay = _EventRelay(spec) if spec.on_event is not None else None
    async for message in session.drive():
        if call is not None:
            call.heard(message)
        if review_messages is not None:
            if isinstance(message, SystemMessage) and message.subtype == "init":
                review_messages.append({"type": "init", "model": message.data.get("model"), "session": message.data.get("session_id")})
            elif isinstance(message, AssistantMessage):
                review_messages.append({"type": "assistant", "model": getattr(message, "model", None),
                    "text": "".join(b.text for b in message.content if isinstance(b, TextBlock)),
                    "tool_use": any(isinstance(b, ToolUseBlock) for b in message.content)})
        if model_observations is not None:
            if isinstance(message, SystemMessage) and message.subtype == "init":
                value = message.data.get("model") if isinstance(message.data, dict) else None
                model_observations.append(("init", value if isinstance(value, str) else None))
            elif isinstance(message, AssistantMessage):
                value = getattr(message, "model", None)
                model_observations.append(("assistant", value if isinstance(value, str) else None))
        # 2026-09-28: the session id as soon as any message carries it, so
        # a session that times out or is killed before its result still
        # has a transcript `session_copies` can find.
        if note_session_id is not None:
            if isinstance(message, SystemMessage):
                noted = message.data.get("session_id") if isinstance(message.data, dict) else None
            else:
                noted = getattr(message, "session_id", None)
            if isinstance(noted, str) and noted:
                note_session_id(noted)
        if isinstance(message, AssistantMessage):
            usage = getattr(message, "usage", None)
            if getattr(message, "model", None) == "<synthetic>":
                # Claude Code presents its own API diagnostic as an assistant
                # message. It neither answers the request nor erases a reply.
                if usage and not _confirmed_zero(_token_counts(usage)):
                    setattr(events, "heard_reply", True)
            else:
                setattr(events, "heard_reply", True)
                events.note_first_usage(_cache_usage(usage))
                last_assistant_text = "".join(
                    block.text for block in message.content if isinstance(block, TextBlock)
                )
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    events.add_tool_use(block.id, block.name, block.input)
                    if relay is not None:
                        relay.tool_use(block.id, block.name, block.input)
        elif isinstance(message, UserMessage):
            content = message.content
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, ToolResultBlock):
                        events.add_tool_result(
                            block.tool_use_id, bool(block.is_error), block.content
                        )
                        if relay is not None:
                            relay.tool_result(block.tool_use_id, bool(block.is_error), block.content)
        elif isinstance(message, ResultMessage):
            final = message
        elif isinstance(message, StreamEvent):
            if isinstance(message.event, dict) and message.event.get("type") in ("message_start", "content_block_delta"):
                setattr(events, "heard_reply", True)
            if relay is not None:
                relay.stream(message)
        # `O-drain` -- every other message type (StreamEvent, SystemMessage,
        # HookEventMessage, RateLimitEvent, Task*...) is tolerated by
        # skipping, never raised.
    if relay is not None:
        relay.flush()
    return final, last_assistant_text


def _check_launch(spec: SessionSpec, options: ClaudeAgentOptions) -> None:
    """Check the actual options that will be handed to the SDK."""
    from .. import ask
    from ..accounts.errors import CallFailed

    home = spec.settings_home
    token = spec.billing_token
    env = {**os.environ, **options.env}
    account = "plan"
    if token is not None:
        if _paid(spec):
            size = len(spec.prompt.encode()) + len((spec.doctrine or "").encode())
            if spec.append_system_prompt_file:
                size += spec.append_system_prompt_file.stat().st_size
            if (token.model != options.model or spec.surface != "ask" or spec.max_turns != 1
                    or not spec.no_tools or spec.containment.allowed_tools
                    or spec.mcp_toolset or size > token.size):
                raise provider.ProviderRefused("The session does not match the booking.")
            account = money.CLAUDE
        if why := payer.by_name(home, env, _paid(spec)):
            raise provider.ProviderRefused(why)
    elif spec.surface != "ask" and payer.other_sign_in(home):
        return
    elif spec.surface != "ask" and options.env.get("CLAUDE_CODE_USE_BEDROCK") == "1" and (
            provider.resolve(home, spec.surface).provider == "bedrock"):
        account = "bedrock"
    elif spec.surface == "ask" and spec.max_turns == 1:
        if why := payer.by_name(home, env, False):
            raise provider.ProviderRefused(why)
    elif why := ask.billing_route(env):
        raise provider.ProviderRefused(why)
    if why := payer.check(home, str(options.cli_path) if options.cli_path else None, env, account, deadline=spec.start_deadline):
        raise provider.ProviderRefused(why)
    if _paid(spec):
        try:
            money.take(token, account)
        except CallFailed as exc:
            raise provider.ProviderRefused(str(exc)) from None


async def _drive(spec: SessionSpec, call: usage_record.Call | None = None) -> SdkOutcome:
    if os.name == "nt":
        # S-180: a log that cannot fail a session (start-up, the
        # sweep, teardown and containment lines all go through it).
        spec = _dataclass_replace(spec, log=_windows_containment.safe_log(spec.log))
    original_log = spec.log
    spec = _dataclass_replace(spec, log=lambda line: original_log(keys.clean(line)))
    events = EventLog()
    run_id = new_run_id()
    surface = spec.surface
    templates = LOG_TEMPLATES[surface]

    # `K-5` -- before connecting. 2026-10-06 (U4-seam): unless this
    # session's batch already swept (`SessionSpec.skip_orphan_sweep`).
    if not spec.skip_orphan_sweep:
        lifecycle.sweep_orphans(surface, spec.log)

    try:
        if keys.contains(spec.prompt) or keys.contains(spec.doctrine or ""):
            return _outcome(ok=False, rc=None, stdout="", detail=keys.HELD, failure="exit",
                            result_subtype="held-key", events=events)
        options = _build_options(spec, events)
        _check_launch(spec, options)
        if spec.start_deadline is not None and time.monotonic() >= spec.start_deadline:
            return _outcome(ok=False, rc=None, stdout="", detail="", failure="timeout", events=events)
    except (CharterPatternUnsupported, brief_file.BriefFileError) as exc:
        # `C-7`/`CH7` -- the session never starts: no `ClaudeSDKClient` is
        # ever constructed. FW-108/M-1 (gate r1): this handler renders the
        # same template under the same surface guard as its neighbours
        # below, and unlike them never re-raises because no session exists
        # yet.
        if _CATCHES_OS_ERROR.get(surface, True) and templates.os_error is not None:
            spec.log(_format(templates.os_error, spec, exc=exc))
        return _outcome(
            ok=False, rc=None, stdout="", detail=str(exc), failure="os-error", events=events, exc=exc
        )
    except provider.ProviderRefused as exc:
        # `In-d`/`IN5` -- the guarded call. `_build_options` reaches
        # `provider_env(spec)` (via `options_kwargs`), which raises
        # `ProviderRefused` on a refusing bedrock+sdk resolution. Caught
        # HERE, narrowly (`ProviderRefused` only -- a different exception
        # from the same position is NOT this branch and keeps propagating,
        # `IN5`'s narrowness leg): no `ClaudeSDKClient` is ever
        # constructed, so the transport is never reached (`RT3`, `IN5`).
        # `In-c`'s shape: `failure="unavailable"`, `detail` carries
        # `Rs-d`'s two pinned tokens verbatim (`str(exc)` IS
        # `resolution.refusal`), `exc` is the `ProviderRefused` instance.
        return _outcome(
            ok=False, rc=None, stdout="", detail=str(exc), failure="unavailable", events=events, exc=exc
        )

    if call is not None:
        if spec.routed_call is None:
            call.launch(options.model, options.env, resumes=options.resume, bounds=_bounds(spec, options))
    client = ClaudeSDKClient(options=options)
    if os.name == "nt":
        # S-180: the one place every CLI model-backed command passes
        # before its Claude Code child is spawned (the only
        # `ClaudeSDKClient(...)` in the CLI is above): join the self job
        # (once per process), and watch for the child so it is contained
        # during the SDK's handshake.
        _windows_session_start(client, spec)
    child_pid_holder: list[int | None] = [None]
    session_id_holder: list[str] = []
    model_observations: list[tuple[str, str | None]] = []
    review_messages: list[dict[str, Any]] = []

    outcome: SdkOutcome | None = None
    try:
        result_message, last_assistant_text = await asyncio.wait_for(
            _run_session(
                spec, client, options, events, child_pid_holder.append,
                session_id_holder.append, model_observations, review_messages, call,
            ),
            timeout=spec.timeout,
        )
    except asyncio.TimeoutError:
        timeout_value = spec.timeout_display if spec.timeout_display is not None else spec.timeout
        assert templates.timed_out is not None
        spec.log(_format(templates.timed_out, spec, timeout=timeout_value))
        outcome = _outcome(ok=False, rc=None, stdout="", detail="", failure="timeout", events=events)
    except CLINotFoundError as exc:
        assert templates.not_found is not None
        spec.log(_format(templates.not_found, spec))
        outcome = _outcome(
            ok=False, rc=None, stdout="", detail="", failure="not-found", events=events, exc=exc
        )
    except ProcessError as exc:
        rc = exc.exit_code if isinstance(exc.exit_code, int) else 1
        assert templates.exited is not None
        spec.log(_format(templates.exited, spec, rc=rc, detail=_render_exit_detail(templates, str(exc))))
        outcome = _outcome(
            ok=False, rc=rc, stdout="", detail=str(exc), failure="exit", events=events, exc=exc
        )
    except ClaudeSDKError as exc:
        # `T-c` parity: this leg (JSON decode / connection / protocol
        # errors that are not a bare OSError) is only caught on the
        # surfaces whose transport catches OSError too -- the analyst's
        # missing `os_error` template (`R-1`) means this must re-raise
        # there exactly as a bare OSError does, rather than crash on the
        # template assertion below.
        if not _CATCHES_OS_ERROR.get(surface, True):
            raise
        assert templates.os_error is not None
        spec.log(_format(templates.os_error, spec, exc=exc))
        outcome = _outcome(
            ok=False, rc=None, stdout="", detail=str(exc), failure="os-error", events=events, exc=exc
        )
    except OSError as exc:
        if not _CATCHES_OS_ERROR.get(surface, True):
            raise  # `T-c`/`OU5`/`R-1` -- the analyst's bare OSError escapes uncaught
        assert templates.os_error is not None
        spec.log(_format(templates.os_error, spec, exc=exc))
        outcome = _outcome(
            ok=False, rc=None, stdout="", detail=str(exc), failure="os-error", events=events, exc=exc
        )
    except Exception as exc:  # noqa: BLE001 - narrowed below to the SDK's wrapped-ProcessError shape
        # `Map-1`'s "ProcessError (nonzero CLI exit)" row, reached via its
        # ACTUAL shape on the resolved SDK: `Query`'s internal read task
        # catches `ProcessError` itself (query.py's message-reader loop)
        # and re-raises it as a bare `Exception` carrying only the
        # rendered text, so `except ProcessError` above never fires in
        # practice -- verified empirically while building this unit (not
        # in any probe memo). `MAJOR-3`: the catch is narrowed to THAT
        # specific shape -- a message containing "exit code N" is the one
        # thing `ProcessError.__str__` always appends
        # (`f"{message} (exit code: {exit_code})"`), so it is a reliable
        # discriminator between a genuine wrapped CLI exit and a
        # programming error (`AttributeError`/`TypeError`/`KeyError`/...)
        # raised anywhere in `_run_session`, the drain, or the outcome
        # mapping -- those must PROPAGATE, not be rendered to the operator
        # as a fake "claude exited N" line. Applied UNIFORMLY across every
        # surface when it IS the wrapped shape, never re-raised there
        # (Map-1's row carries no analyst exception, unlike the OSError
        # row above it). `rc` is recovered best-effort from the wrapped
        # message text; `O-rc`'s synthetic `1` is the fallback when it
        # cannot be.
        match = re.search(r"exit code (-?\d+)", str(exc))
        if match is None:
            raise
        rc = int(match.group(1))
        assert templates.exited is not None
        spec.log(
            _format(templates.exited, spec, rc=rc, detail=_render_exit_detail(templates, str(exc)))
        )
        outcome = _outcome(
            ok=False, rc=rc, stdout="", detail=str(exc), failure="exit", events=events, exc=exc
        )
    else:
        if result_message is None:
            detail = "sdk session ended without a result"
            assert templates.exited is not None
            spec.log(
                _format(templates.exited, spec, rc=1, detail=_render_exit_detail(templates, detail))
            )
            outcome = _outcome(
                ok=False, rc=1, stdout="", detail=detail, failure="exit", events=events
            )
        else:
            outcome = _map_result_message(
                spec, result_message, last_assistant_text, templates, events
            )
    finally:
        with contextlib.suppress(Exception):  # the client is closed whatever the record does
            if call is not None:
                call.over()
        child_pid = child_pid_holder[-1]
        await lifecycle.run_kill_ladder(client, child_pid, spec.log)
        if spec.sidecar_key is None:
            lifecycle.clear_sidecar(surface)
        else:
            lifecycle.clear_sidecar(surface, session_key=spec.sidecar_key)
        # 2026-09-28: the child has exited, so Claude Code's transcript is
        # complete -- keep a copy in the cache. Never raises (a failure is
        # a record with an `error`), so it cannot mask the outcome above.
        transcript = None if _paid(spec) else session_copies.capture(
            home=spec.settings_home,
            surface=surface,
            session_id=(
                outcome.session_id if outcome is not None and outcome.session_id
                else (session_id_holder[-1] if session_id_holder else None)
            ),
            group=spec.transcript_group,
            fallback_group=run_id,
            cwd=spec.cwd,
        )
        try:
            events.tool_events[:] = keys.cleaned(events.tool_events)
            events.denials[:] = keys.cleaned(events.denials)
            write_event_log(
                surface,
                run_id,
                meta={
                    "surface": surface,
                    "model_observations": keys.cleaned(model_observations),
                    "run_id": run_id,
                    "session_id": outcome.session_id if outcome is not None else None,
                    "cost_usd": outcome.cost_usd if outcome is not None else None,
                    "turns": outcome.turns if outcome is not None else None,
                    "failure": outcome.failure if outcome is not None else "exit",
                    # 2026-09-27 (fail-state audit finding 4).
                    "failure_class": outcome.failure_class if outcome is not None else None,
                    # 2026-09-26: prompt-cache counts (`SdkOutcome.usage_*`).
                    "usage_first_response": (
                        outcome.usage_first_response if outcome is not None else None
                    ),
                    "usage_session": outcome.usage_session if outcome is not None else None,
                    # 2026-09-28: the transcript copy (`session_copies`).
                    "transcript": transcript,
                },
                events=events,
            )
            # `E-5`/`F-3`/`MS4` -- retention now runs at session END, not
            # START: a STARTING session must never unlink a running
            # session's in-flight log. The CLI's own call site never has a
            # second in-flight run in this process (`run_sync` blocks), so
            # this is a pure timing move, not a behaviour change to what
            # ends up retained.
            prune_event_logs(surface)
        except OSError as exc:
            try:
                spec.log(f"run: sdk backend: event log I/O failed ({exc})")
            except OSError:
                pass  # the diagnostic may use the same unavailable disk

    assert outcome is not None
    # U-kl4: attach the resolved child pid (if any) to the outcome the
    # caller sees -- `child_pid` is a plain local, set by `finally`
    # above, still in scope here (Python has no block scoping); every
    # early-return branch above this point (`CharterPatternUnsupported`/
    # `ProviderRefused`) exits BEFORE a client/child ever exists, so its
    # `_outcome(...)` call correctly leaves `child_pid` at the
    # dataclass's own `None` default instead of reaching this line.
    return _dataclass_replace(outcome, child_pid=child_pid, transcript=transcript,
        init_models=tuple(keys.cleaned(m) for kind, m in model_observations if kind == "init"),
        assistant_models=tuple(keys.cleaned(m) for kind, m in model_observations if kind == "assistant"),
        review_messages=tuple(keys.cleaned(review_messages)))


# --------------------------------------------------------------- SdkBackend


class SdkBackend:
    """Implements `U-seam`'s two-operation `Backend` protocol via a
    `ClaudeSDKClient` session instead of a `claude` subprocess. Both
    operations delegate to `self._run` -- neither may call
    `write_session(`/`text_session(` (`L-d`/`PL5`: no module under
    `src/self_learn/` other than `worker.py`/`miner.py`/`analyst.py` may
    CALL either seam function; these are DEFINITIONS, not counted)."""

    def write_session(self, spec: SessionSpec) -> Outcome:
        return self._run(spec)

    def text_session(self, spec: SessionSpec) -> Outcome:
        return self._run(spec)

    def _run(self, spec: SessionSpec) -> Outcome:
        if spec.routed_call is not None:
            spec.routed_call.tracks_send = True
            return run_sync(lambda: _drive(spec, spec.routed_call))
        call = usage_record.call(spec.usage, spec.settings_home, model_asked=spec.model, prompt_chars=len(spec.prompt))
        try:
            outcome = run_sync(lambda: _drive(spec, call))
        except BaseException as exc:
            call.finish(raised=exc)
            if isinstance(exc, Exception) and (_paid(spec) or keys.clean(str(exc)) != str(exc)):
                raise RuntimeError(keys.clean(str(exc))) from None
            raise
        call.finish(outcome)
        return outcome
