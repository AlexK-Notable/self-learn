"""U-bedrock — the provider surface: Bedrock as CONFIGURATION AND CONTRACT
ONLY. No AWS credentials exist on this host, and no live Bedrock call is
ever made from this module (`Doc-a`).

`P-a` (NORMATIVE): this module lives at ROOT, a sibling of `worker.py`,
NOT inside `invocation/`. Three forces: `model_for` must delegate into
`worker`/`miner`/`analyst`, which U-seam's `HY2` forbids `invocation/**`
from doing; U-sdk's backend (inside `invocation_sdk/`) imports this
module, so root placement crosses OUT of a package rather than reaching
into one; and root modules are inside the fail-closed write census
(`test_lock_invariant.py`'s `NOT_REPO_TRUTH`), which is the better side
of that trade for a module that must never write.

`P-b` (NORMATIVE): the `worker`/`miner`/`analyst` delegation imports are
DEFERRED — they live inside `model_for`'s own body, never at module
scope. `worker`/`miner`/`analyst` all import `invocation` at module
scope (`B-1`); a module-scope import here would close
`worker -> invocation -> (U-sdk) -> provider -> worker` into a cycle at
interpreter start.

Every credential check in this module is PRESENCE-ONLY (`SEC-1`): the
code learns THAT a mechanism exists, never WHAT it contains. Nothing
this module reads from `config.yaml` or writes to any file may be a
credential, and nothing here ever writes a file (`HY3`).
"""

from __future__ import annotations

import importlib
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from . import config, settings
from .invocation.contract import SELECTOR_FOR_SURFACE, SURFACES

__all__ = [
    "PROVIDERS",
    "DEFAULT_PROVIDER",
    "ProviderResolution",
    "ProviderRefused",
    "Row",
    "resolve",
    "model_for",
    "MODEL_KEY_FOR_SURFACE",
    "session_env",
    "BEDROCK_ENV_KEYS",
    "SMALL_FAST_ENV_VAR",
    "BEDROCK_ALIAS_RE",
    "preflight",
    "DOCTOR_ROWS",
    "VERDICTS",
]

# ===================================================================== #
# `Prov-1` -- the provider switch (SS 3.2)
# ===================================================================== #

PROVIDERS = ("anthropic", "bedrock")
DEFAULT_PROVIDER = "anthropic"


def _resolve_provider(home: Path | str) -> tuple[str, str]:
    """`Prov-1`/`Pv-a`/`Pv-b`, plus M-S's new override rung (S-58): FOUR
    rungs, first hit wins. An empty value falls through silently. An
    unknown value warns once and resolves to `DEFAULT_PROVIDER`,
    WITHOUT falling through to the next rung.

    `provider.name`'s own runtime resolution stays a SEPARATE,
    hand-written cascade from `settings.REGISTRY`'s `provider.name`
    entry (03-decisions.md row S-58, MAJOR-2's text: "`provider.name`'s
    own runtime resolution follows the same split" the backend family
    uses) -- this function's two `print`/`config._warn` calls stay the
    ONLY emitter for a live, unknown provider value, exactly as today;
    the registry entry's OWN `validate` clamps the SAME kind of value
    silently, for `doctor settings`/`config get`, via the `note` field
    instead. `config.settings_leaf` (the generic dotted-key reader
    `resolve_setting` itself uses) replaces the deleted `config.
    provider_setting` at the config rung -- a direct, behavior-
    preserving substitution (`provider_setting`'s own `PROVIDER_KEYS`
    membership check was never load-bearing for `key="name"`, which is
    always a member).

    Code-gate fold r1 (BLOCKER-1): the override rung now reads through
    `config.read_override` -- the SAME reader `settings._try_override`
    uses -- instead of a private `os.environ.get` + truthiness check.
    The two faces used to decide "is there an ambient answer?" by two
    DIFFERENT rules (this one truthiness, the registry's presence),
    and only the registry's `validate` silently clamped an unknown/
    empty value -- so an ambient EMPTY `SELF_LEARN_OVERRIDE_PROVIDER_
    NAME` used to brick a valid bedrock ledger to `"anthropic"` on the
    registry face while this face correctly fell through, two faces
    disagreeing on the same ambient state. Both faces now agree: an
    AMBIENT empty override reads as "no answer" (falls through,
    exactly as before this fold on THIS face); a DELIBERATE
    `settings.override("provider.name", "")` still round-trips (this
    function is never called with one active in practice, since
    nothing writes a deliberate `""` provider override, but the shared
    reader makes the two channels' behavior identical by construction
    rather than by two separate implementations staying in sync by
    coincidence). The two `print` literals below are UNCHANGED."""
    override_var = config.override_env_var("provider.name")
    override_result = config.read_override("provider.name")
    if override_result is not None:
        override_value, is_none = override_result
        if not is_none:
            if override_value not in PROVIDERS:
                print(
                    f"self-learn: unknown provider {override_value!r} in {override_var}"
                    ' — using "anthropic"',
                    file=sys.stderr,
                )
                return DEFAULT_PROVIDER, "override:provider.name"
            return override_value, "override:provider.name"
        # is_none: `override("provider.name", None)` -- provider.name's
        # own default is `DEFAULT_PROVIDER`, not `None`, so `settings.
        # override` itself refuses to ever write this marker for this
        # key (ValueError at write time); reachable here only if some
        # future caller bypassed that guard -- treat as no answer.

    value = os.environ.get("SELF_LEARN_PROVIDER")
    if value:
        if value not in PROVIDERS:
            print(
                f'self-learn: unknown provider {value!r} in SELF_LEARN_PROVIDER'
                ' — using "anthropic"',
                file=sys.stderr,
            )
            return DEFAULT_PROVIDER, "env:SELF_LEARN_PROVIDER"
        return value, "env:SELF_LEARN_PROVIDER"

    setting = config.settings_leaf(home, "provider", "name")
    if setting is not None:
        key, cfg_value = setting
        if isinstance(cfg_value, str) and cfg_value:
            if cfg_value not in PROVIDERS:
                config._warn(
                    "provider.name must be one of anthropic, bedrock; "
                    f'got {cfg_value!r} — using "anthropic"'
                )
                return DEFAULT_PROVIDER, f"config:provider.{key}"
            return cfg_value, f"config:provider.{key}"

    return DEFAULT_PROVIDER, "default"


# ===================================================================== #
# `Res-1` -- resolution, and the re-derived backend name (SS 3.5)
# ===================================================================== #


@dataclass(frozen=True)
class ProviderResolution:
    surface: str
    provider: str  # a member of PROVIDERS
    provider_source: str  # "env:SELF_LEARN_PROVIDER" | "config:provider.name" | "default"
    backend: str  # always sdk
    backend_source: str
    backend_refused: str | None  # always None; compatibility metadata
    region: str | None
    region_source: str | None
    profile: str | None
    profile_source: str | None
    cli_path: str | None
    cli_path_source: str | None
    refusal: str | None  # non-None => every consumer must refuse


def _resolve_registry_str(home: Path | str, setting_name: str) -> tuple[str | None, str]:
    """M-S (S-58): a thin, `cast`-only call-through to `settings.
    resolve_setting`, replacing the retired `_resolve_str_setting`
    (which hand-rolled the same env-then-config-then-default cascade
    `provider.bedrock.region`/`.profile`/`sdk.cli_path` now resolve
    through the registry instead, gaining an override rung and, for the
    two bedrock-scoped entries, `enabled_when` gating for free). Callers
    keep receiving `str | None` -- every entry this is used for has
    `kind="str"` and a `default=None`, so `resolve_setting`'s
    `SettingValue` is always one of those two types here."""
    value, source = settings.resolve_setting(home, settings.by_name(setting_name))
    return cast(str | None, value), source


_DOCTOR_POINTER = "then run `self-learn doctor invocation`"


def _cause1_message(surface: str) -> str:
    return (
        f'refused-config: provider=bedrock resolved no region — surface "{surface}", '
        f"backend \"sdk\"; set provider.bedrock.region or SELF_LEARN_BEDROCK_REGION, "
        f"{_DOCTOR_POINTER}"
    )


def _cause2_message(surface: str, model: str) -> str:
    key = MODEL_KEY_FOR_SURFACE[surface]
    selector = SELECTOR_FOR_SURFACE[surface]
    return (
        f"refused-config: provider=bedrock model {model!r} is an Anthropic alias, not a "
        f'Bedrock id — surface "{surface}", backend "sdk"; set provider.bedrock.models.{key} '
        f"or SELF_LEARN_{selector}_MODEL, {_DOCTOR_POINTER}"
    )


def _causes_for(region: str | None, model: str, surface: str) -> list[tuple[str, str]]:
    """`Rs-c`'s two causes, evaluated in fixed order. Callers gate this to
    `provider == "bedrock" and backend == "sdk"` — this helper itself does
    not re-check that gate, so it can be reused by both `resolve` (first
    cause only) and `preflight`'s `consistency` row (every firing cause)."""
    causes: list[tuple[str, str]] = []
    if region is None:
        causes.append(("bedrock-needs-region", _cause1_message(surface)))
    if BEDROCK_ALIAS_RE.match(model):
        causes.append(("bedrock-model-is-alias", _cause2_message(surface, model)))
    return causes


def resolve(home: Path | str, surface: str) -> ProviderResolution:
    """Resolve provider configuration for an SDK surface. Backend fields are
    fixed compatibility metadata; retired backend keys are only read by diagnostics.
    Bedrock region and model checks apply to every surface."""
    provider, provider_source = _resolve_provider(home)
    backend, backend_source, backend_refused = "sdk", "built-in", None
    region, region_source = _resolve_registry_str(home, "provider.bedrock.region")
    profile, profile_source = _resolve_registry_str(home, "provider.bedrock.profile")
    cli_path, cli_path_source = _resolve_registry_str(home, "sdk.cli_path")

    refusal: str | None = None
    if provider == "bedrock":
        model = model_for(surface, home=home)
        causes = _causes_for(region, model, surface)
        if causes:
            refusal = causes[0][1]

    return ProviderResolution(
        surface=surface,
        provider=provider,
        provider_source=provider_source,
        backend=backend,
        backend_source=backend_source,
        backend_refused=backend_refused,
        region=region,
        region_source=region_source,
        profile=profile,
        profile_source=profile_source,
        cli_path=cli_path,
        cli_path_source=cli_path_source,
        refusal=refusal,
    )


# ===================================================================== #
# `Mod-1` -- model_for, and delegation as construction (SS 3.6)
# ===================================================================== #

MODEL_KEY_FOR_SURFACE = {
    "worker": "worker",
    "worker-repair": "worker",
    "miner-reader": "miner",
    "analyst": "analyst",
    "steward": "steward",
    "overseer": "overseer",
    # 2026-10-06 (U4-seam): the session miner runs on the old miner's model.
    "miner-session": "miner",
    # 2026-10-31 (attention round, design r2 §3.3): the inbox's ask agent.
    "ask": "ask",
}


def _models_setting_name(surface: str) -> str:
    key = MODEL_KEY_FOR_SURFACE[surface]
    return f"models.{key}"


def _bedrock_models_setting_name(surface: str) -> str:
    key = MODEL_KEY_FOR_SURFACE[surface]
    return f"provider.bedrock.models.{key}"


def model_for(surface: str, *, home: Path | str) -> str:
    """`Mod-1`/`Mod-2`/`Mod-3`, corrected by BLOCKER-1/BLOCKER-2 (S-58):
    `models.<surface>` (env-first, override -> env -> its OWN config
    leaf -> the surface's shipped default function, CALLED, never
    copied, so CLI-path identity holds by construction under
    `provider=anthropic`) resolves FIRST; if its own source starts with
    `override:` or `env:`, that value is FINAL -- the bedrock leg below
    is never consulted. Otherwise `provider.bedrock.models.<surface>`
    (active only under `provider=bedrock`, via `enabled_when`) is
    checked: if IT resolves to a real config value (its own source
    starts with `config:`, which can only happen when active and set),
    that value wins, preserving today's exact bedrock behaviour;
    otherwise the `models.<surface>` result already in hand is used.
    Not a flat five-rung sequence -- a two-call, source-label-
    discriminated composition (r2-m3's correction of a naive reading)."""
    value, source = settings.resolve_setting(home, settings.by_name(_models_setting_name(surface)))
    if source.startswith("override:") or source.startswith("env:"):
        return cast(str, value)

    bedrock_value, bedrock_source = settings.resolve_setting(
        home, settings.by_name(_bedrock_models_setting_name(surface))
    )
    if bedrock_source.startswith("config:"):
        return cast(str, bedrock_value)

    return cast(str, value)


def _model_source(surface: str, home: Path | str) -> str:
    """Reporting-only mirror of `model_for`'s rung logic — `model_for`'s
    signature returns just the id, so the doctor's `models` row needs a
    second, read-only function to name the rung that answered."""
    _, source = settings.resolve_setting(home, settings.by_name(_models_setting_name(surface)))
    if source.startswith("override:") or source.startswith("env:"):
        return source

    _, bedrock_source = settings.resolve_setting(
        home, settings.by_name(_bedrock_models_setting_name(surface))
    )
    if bedrock_source.startswith("config:"):
        return bedrock_source

    return source


# ===================================================================== #
# `Asm-1` -- environment assembly (SS 3.7)
# ===================================================================== #

#: `VB-1` -- the current, non-deprecated name (confirmed against live
#: docs at build time; see the build report). `ANTHROPIC_SMALL_FAST_MODEL`
#: is documented as deprecated.
SMALL_FAST_ENV_VAR = "ANTHROPIC_DEFAULT_HAIKU_MODEL"

BEDROCK_ENV_KEYS: tuple[str, ...] = (
    "CLAUDE_CODE_USE_BEDROCK",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_PROFILE",
    SMALL_FAST_ENV_VAR,
)


class ProviderRefused(RuntimeError):
    """`EV6` -- `str(exc)` IS `resolution.refusal`, verbatim."""


def session_env(resolution: ProviderResolution, *, home: Path | str) -> dict[str, str]:
    """Anthropic needs no provider environment. Bedrock raises a real
    provider refusal before assembling its SDK environment."""
    if resolution.provider != "bedrock":
        return {}
    if resolution.refusal is not None:
        raise ProviderRefused(resolution.refusal)

    assert resolution.region is not None  # row 3 already refused bedrock-needs-region
    env: dict[str, str] = {
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "AWS_REGION": resolution.region,
        "AWS_DEFAULT_REGION": resolution.region,
    }
    if resolution.profile is not None:
        env["AWS_PROFILE"] = resolution.profile

    small_fast, _ = settings.resolve_setting(home, settings.by_name("provider.bedrock.models.small_fast"))
    if small_fast:
        env[SMALL_FAST_ENV_VAR] = cast(str, small_fast)
    return env


# ===================================================================== #
# `Doc-1` -- the doctor (SS 3.8)
# ===================================================================== #

DOCTOR_ROWS = (
    "retired",
    "switches",
    "provider",
    "config",
    "sdk",
    "rollout",
    "consistency",
    "region",
    "credentials",
    "models",
    "containment",
    "env",
    "orphans",
    "serve",
    "ui",
    "sessions",
    # S-203 (`os_fit.doctor_rows`): whether Git can commit to the
    # ledger (its name and email), and what is inactive on this machine
    # without being broken.
    "git-identity",
    "inactive-here",
    # S-263: how the nightly reader is paid for.
    "reader-billing",
    # S-107 amended 2026-10-31: present only when the overseer reads the
    # setting as off although nobody wrote off.
    "overseer.skill_writing",
)
VERDICTS = ("PASS", "WARN", "FAIL", "SKIP", "INFO")


@dataclass(frozen=True)
class Row:
    name: str  # a member of DOCTOR_ROWS
    verdict: str  # a member of VERDICTS
    detail: str
    surface: str | None = None  # set iff the row is per-surface (Doc-b)
    cause: str | None = None  # set iff the row is per-cause (Doc-b)


#: `Id-1` -- self-learn requires an explicit Bedrock model ID for Bedrock sessions.
BEDROCK_ALIAS_RE = re.compile(r"^(?:claude-|(?:haiku|sonnet|opus|fable)\Z)")

#: `Id-1a` -- advisory hints (never FAIL). Confirmed against live docs at
#: build time (`VB-5`): the five cross-region inference-profile prefixes
#: are exactly `us-gov.`, `us.`, `eu.`, `apac.`, `global.`.
_BEDROCK_ARN_RE = re.compile(r"^arn:aws[a-z-]*:bedrock:")
_BEDROCK_PROFILE_RE = re.compile(r"^(us|eu|apac|us-gov|global)\.[a-z0-9-]+\.")
_BEDROCK_MODEL_RE = re.compile(r"^[a-z0-9-]+\.[a-z0-9-]+")


def _id_verdict(model: str) -> tuple[str, str]:
    if BEDROCK_ALIAS_RE.match(model):
        return "FAIL", "Anthropic alias, not a Bedrock id"
    if (
        _BEDROCK_ARN_RE.match(model)
        or _BEDROCK_PROFILE_RE.match(model)
        or _BEDROCK_MODEL_RE.match(model)
    ):
        return "PASS", "recognized Bedrock id shape"
    return "WARN", "unrecognized Bedrock id shape"


# --------------------------------------------------------- Cred-1


def _profile_section_present(path: Path, profile: str, *, config_style: bool) -> bool:
    """`NS2`/`M19` -- a BOOLEAN only: does a line equal to `[<profile>]`
    (or `[profile <profile>]` in the AWS config-file style) exist.
    Nothing after the closing bracket, and nothing else in the file, is
    examined, matched, stored or returned."""
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    header = f"[profile {profile}]" if config_style else f"[{profile}]"
    return any(line.strip() == header for line in text.splitlines())


def _sso_cache_count(path: Path) -> int:
    """Counted, never opened (`NS4`)."""
    if not path.is_dir():
        return 0
    try:
        return sum(1 for _ in path.glob("*.json"))
    except OSError:
        return 0


def _credential_mechanisms(home: Path | str, profile: str | None) -> list[str]:
    """`Cred-1` -- presence-only. No probe reads a credential VALUE; the
    profile-section probe (the one that touches a credential file's
    bytes) is bounded to a boolean (`_profile_section_present`)."""
    del home  # not needed: every path here comes from AWS_* env or ~/.aws
    found: list[str] = []
    if os.environ.get("AWS_ACCESS_KEY_ID") or os.environ.get("AWS_SECRET_ACCESS_KEY"):
        found.append("env-static")
    if os.environ.get("AWS_SESSION_TOKEN"):
        found.append("env-session")
    if os.environ.get("AWS_BEARER_TOKEN_BEDROCK"):
        found.append("env-bedrock-key")

    resolved_profile = profile or os.environ.get("AWS_PROFILE") or "default"
    creds_path = Path(
        os.environ.get("AWS_SHARED_CREDENTIALS_FILE") or (Path.home() / ".aws" / "credentials")
    )
    cfg_path = Path(os.environ.get("AWS_CONFIG_FILE") or (Path.home() / ".aws" / "config"))
    if creds_path.is_file() and cfg_path.is_file():
        if _profile_section_present(
            creds_path, resolved_profile, config_style=False
        ) or _profile_section_present(cfg_path, resolved_profile, config_style=True):
            found.append("profile-file")
    elif creds_path.is_file() and _profile_section_present(
        creds_path, resolved_profile, config_style=False
    ):
        found.append("profile-file")
    elif cfg_path.is_file() and _profile_section_present(
        cfg_path, resolved_profile, config_style=True
    ):
        found.append("profile-file")

    sso_cache = Path.home() / ".aws" / "sso" / "cache"
    if _sso_cache_count(sso_cache) > 0:
        found.append("sso-cache")

    if os.environ.get("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI") or os.environ.get(
        "AWS_CONTAINER_CREDENTIALS_FULL_URI"
    ):
        found.append("container")

    web_identity = os.environ.get("AWS_WEB_IDENTITY_TOKEN_FILE")
    if web_identity and Path(web_identity).is_file():
        found.append("web-identity")

    return found


# --------------------------------------------------------- Doc-a: the sdk row


def _default_sdk_importer() -> Any:
    return importlib.import_module("claude_agent_sdk")


def _bundled_cli_version(sdk_module: Any) -> str:
    cli_version_ns = getattr(sdk_module, "_cli_version", None)
    if cli_version_ns is None:
        module_name = getattr(sdk_module, "__name__", "claude_agent_sdk")
        try:
            cli_version_ns = importlib.import_module(f"{module_name}._cli_version")
        except ImportError:
            return "?"
    return str(getattr(cli_version_ns, "__cli_version__", "?"))


def _resolve_sdk_cli_path() -> tuple[str | None, str]:
    """The CLI path `claude_agent_sdk` itself would invoke, absent a
    `SELF_LEARN_SDK_CLI_PATH` override: constructs the SDK's own
    transport and calls its own `_find_cli` (bundled binary first, then
    PATH and the SDK's hardcoded fallback locations) -- the SAME
    resolution a real SDK invocation performs. No subprocess is spawned
    here (`_find_cli` is pure filesystem/`shutil.which` checks); every
    failure leg -> `(None, reason)`, never a traceback. Gate r1 NIT
    (recorded, not changed): narrowing this to `_find_cli`'s own
    `CLINotFoundError` was considered and rejected -- a future SDK
    release that asserts or raises something else inside `_find_cli`
    would then surface as an uncaught traceback out of `doctor
    invocation`, exactly what this docstring promises never to happen,
    which is worse than folding it into a SKIP row."""
    try:
        from claude_agent_sdk._internal.transport.subprocess_cli import (
            SubprocessCLITransport,
        )
        from claude_agent_sdk.types import ClaudeAgentOptions
    except ImportError:
        return None, "claude_agent_sdk transport not importable"
    try:
        transport = SubprocessCLITransport(prompt="", options=ClaudeAgentOptions())
        return transport._find_cli(), ""
    except Exception as exc:  # noqa: BLE001 - CLINotFoundError et al., never a traceback
        return None, f"sdk could not resolve a cli path ({exc})"


def _installed_cli_locations() -> tuple[Path, ...]:
    """U4c (S-70). The install locations `claude_agent_sdk` falls back to
    after PATH -- the ONE place this list is written down.

    MIRRORED from `claude_agent_sdk/_internal/transport/
    subprocess_cli.py` (`SubprocessCLITransport._find_cli`, the
    non-Windows branch) at claude_agent_sdk **0.2.134**, read
    2026-09-19. Mirrored rather than reached through the SDK's own
    private method for two reasons: this resolver has to LABEL its
    answer (`doctor invocation` names the rule and the location that
    chose the binary), and the SDK's method is bundled-copy-first by
    construction -- which is the one step this resolution deliberately
    skips. The cost is drift: a location a later SDK adds is one
    self-learn will not look in, and the answer then falls through to
    the SDK's own search, which still will. That degrades to today's
    behaviour, never to a wrong binary.

    Built per call, not frozen at import: `Path.home()` reads `HOME`,
    and the SDK rebuilds its own list per call for the same reason."""
    home = Path.home()
    return (
        home / ".npm-global/bin/claude",
        Path("/usr/local/bin/claude"),
        home / ".local/bin/claude",
        home / "node_modules/.bin/claude",
        home / ".yarn/bin/claude",
        home / ".claude/local/claude",
    )


def _installed_cli_path() -> tuple[str | None, str]:
    """The Claude Code this machine has INSTALLED, and the rule that
    found it: PATH first, then the locations above. Filesystem checks
    only -- `shutil.which` and `Path.exists`; nothing is executed here,
    and nothing may ever be (`17-invocation-runbook.md` §3d).

    `(None, "")` when there is none.

    S-180, Windows: :func:`_installed_cli_path_windows` instead,
    which only ever answers a native ``claude.exe`` (never a ``.cmd`` or
    ``.bat`` shim) and, when it finds none, says why in the second field."""
    if os.name == "nt":
        return _installed_cli_path_windows()
    hit = shutil.which("claude")
    if hit:
        return hit, "installed (PATH)"
    for path in _installed_cli_locations():
        if path.exists() and path.is_file():
            return str(path), f"installed ({path})"
    return None, ""


# S-180: the Windows installed-CLI search. MIRRORED from
# `claude_agent_sdk/_internal/transport/subprocess_cli.py` at 0.2.134
# (`_find_cli`'s Windows branch, `_is_windows_native_exe`,
# `_is_windows_batch_cli`), read 2026-11-28: the SDK runs only a native
# executable, probes `Path.home() / ".local/bin/claude.exe"` after PATH, and
# `connect()` refuses any path with a `.bat`/`.cmd` component ("Refusing to
# execute batch script ...: Windows runs .bat/.cmd files via cmd.exe, which can
# execute commands injected through CLI arguments"). Stricter than the SDK in
# two ways, both of which only make this search answer less: a bare name is
# looked up on PATH only (never the current folder, which `shutil.which` on
# Windows searches first, nor a relative or driveless PATH entry), and only
# `claude.exe` counts (the SDK would also take a `claude.com`).


def _windows_batch_path(path: str) -> bool:
    """`claude_agent_sdk`'s `_is_windows_batch_cli` rule, copied: a path any
    of whose components (each also split at ``:``, trailing dots and spaces
    stripped) ends in ``.bat`` or ``.cmd``. The SDK refuses to run such a
    path, so self-learn must never hand it one. (The SDK spells the
    separator fold ``.replace``; this module's no-write scan,
    `test_hy3_no_write_primitives`, refuses any ``.replace(`` call, so it is
    a split and join here.)"""
    return any(
        segment.rstrip(". ").lower().endswith((".bat", ".cmd"))
        for component in "/".join(path.split("\\")).split("/")
        for segment in component.split(":")
    )


def _windows_remote(entry: str) -> bool:
    """Whether a PATH folder is on the network (a UNC share, or a drive
    letter Windows reports as remote). Asked of the drive type only, which
    touches no share, so an unavailable server cannot stall the check."""
    from pathlib import PureWindowsPath

    drive = PureWindowsPath(entry).drive
    if drive.startswith(("\\\\", "//")):
        return True
    try:
        import ctypes

        return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 4  # type: ignore[attr-defined]  # DRIVE_REMOTE
    except Exception:  # noqa: BLE001 - unknown: treated as local
        return False


def _windows_path_dirs() -> list[str]:
    """The PATH entries a Windows search may use: absolute with a drive, on
    a local drive, in order, surrounding quotes removed. A relative entry, or
    a rooted one with no drive, names a folder that depends on the current
    folder or drive, so it is skipped. A network folder is skipped too: a
    file check there can stall a session's start on an unavailable server
    (an installed ``claude.exe`` on a share is then not chosen; the sdk's
    own copy or an explicit ``sdk.cli_path`` still is)."""
    from pathlib import PureWindowsPath

    dirs = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if entry and PureWindowsPath(entry).is_absolute() and not _windows_remote(entry):
            dirs.append(entry)
    return dirs


def _installed_cli_path_windows() -> tuple[str | None, str]:
    """The first ``claude.exe`` in a PATH folder, then
    ``%USERPROFILE%\\.local\\bin\\claude.exe`` (the native installer's place,
    the SDK's one fallback location). ``(None, why)`` when there is none: the
    second field names where it looked and any shim it passed over."""
    passed_over: list[str] = []
    for directory in _windows_path_dirs():
        candidate = os.path.join(directory, "claude.exe")
        if os.path.isfile(candidate):
            if _windows_batch_path(candidate):
                passed_over.append(f"{candidate} (a folder named like a batch file)")
                continue
            return candidate, "installed (PATH)"
        for shim in ("claude.cmd", "claude.bat"):
            shim_path = os.path.join(directory, shim)
            if os.path.isfile(shim_path):
                passed_over.append(f"{shim_path} (a batch shim the sdk refuses)")
    try:
        location: Path | None = Path.home() / ".local" / "bin" / "claude.exe"
    except (RuntimeError, KeyError):  # no resolvable home: the sdk's own answer stands
        location = None
    if location is not None and location.is_file():
        if not _windows_batch_path(str(location)):
            return str(location), f"installed ({location})"
        passed_over.append(f"{location} (a folder named like a batch file)")
    where = location if location is not None else "%USERPROFILE%\\.local\\bin (no home folder resolved)"
    why = f"no native claude.exe on PATH or at {where}"
    if passed_over:
        why += "; passed over " + ", ".join(passed_over)
    return None, why


def _windows_cli_choice(sdk_default: str | None, sdk_reason: str) -> "CliChoice":
    """`resolve_cli_choice` on Windows, after the explicit setting and the
    `sdk.prefer_installed_cli` opt-out (both as on POSIX): the installed
    native ``claude.exe`` when there is one, as on POSIX; otherwise nothing,
    and the rule names the program the SDK will run (its own resolver's
    answer, usually the wheel's bundled ``claude.exe``) or, when that answer
    is a batch shim the SDK refuses to run, says so and leaves no program for
    `doctor invocation` to probe."""
    if sdk_default is None:
        return CliChoice(
            None,
            f"sdk default order (the sdk's own resolver did not answer: {sdk_reason})",
            None,
            sdk_reason,
        )
    installed, why = _installed_cli_path()
    if installed:
        return CliChoice(installed, why, sdk_default, sdk_reason)
    if _windows_batch_path(sdk_default):
        refused = f"the sdk would run {sdk_default}, a batch shim it refuses to start"
        return CliChoice(None, f"no installed claude.exe found ({why}); {refused}", None, refused)
    return CliChoice(
        None, f"no installed claude.exe found ({why}); the sdk runs {sdk_default}", sdk_default, sdk_reason
    )


@dataclass(frozen=True)
class CliChoice:
    """U4c (S-70). WHICH Claude Code binary self-learn hands the SDK, and
    WHY -- the one answer both faces read, so `doctor invocation` can
    never name a binary different from the one a session launches (the
    2026-09-19 defect, one layer up from U4b's)."""

    #: What self-learn passes as `ClaudeAgentOptions.cli_path`. `None`
    #: means "pass nothing", and the SDK then resolves its own way --
    #: bundled copy first, exactly as before this unit existed.
    path: str | None
    #: The rule that decided, in the vocabulary `doctor invocation`
    #: prints: `explicit sdk.cli_path`, `installed (PATH)`,
    #: `installed (<location>)`, `bundled fallback (no installed claude
    #: found)`, or one of the `sdk default order (...)` reasons.
    rule: str
    #: What `claude_agent_sdk`'s own resolver answered, carried so the
    #: doctor's `--version` probe can reach the binary that WOULD run in
    #: the pass-nothing case without resolving a second time.
    sdk_default: str | None
    #: Why `sdk_default` is `None`, when it is.
    sdk_reason: str


def _prefer_installed_cli(home: Path | str | None) -> bool:
    """`sdk.prefer_installed_cli`, with the same `home=None` fallback
    `_operative_cli_version` has always used for `sdk.cli_path`: a bare
    env read, because `settings.resolve_setting` is not `None`-home-safe
    and there is no `config.yaml` to consult without a ledger. `"0"`
    is the only value that turns it off, matching the registry's own
    `1`/`0` env-boolean convention; anything else (including a typo)
    falls through to the shipped default, exactly as `resolve_setting`
    would."""
    if home is None:
        return os.environ.get("SELF_LEARN_SDK_PREFER_INSTALLED_CLI") != "0"
    value, _source = settings.resolve_setting(
        home, settings.by_name("sdk.prefer_installed_cli")
    )
    return bool(value)


def resolve_cli_choice(home: Path | str | None = None) -> CliChoice:
    """U4c (S-70). The ONE resolver for "which Claude Code binary", used
    by the session launcher (`invocation_sdk/backend.py`'s `cli_path`
    option) AND by `doctor invocation`'s `sdk` row. Two callers, one
    function, so the doctor cannot report one binary while a session
    launches another.

    The order, when `sdk.cli_path` is NOT set: the binary the PERSON has
    installed -- `shutil.which("claude")`, then the SDK's own install
    locations -- and only if there is none, nothing at all, leaving the
    SDK to fall back to its BUNDLED copy exactly as before. The bundled
    copy was 2.1.226 in the pinned SDK and `claude-fable-5-1` needs
    2.1.251, so before this unit a default install could not run the
    steward or the overseer at all: that is the 2026-09-14 outage.

    An explicit `sdk.cli_path` still wins, from `config.yaml` or
    `SELF_LEARN_SDK_CLI_PATH`, and `sdk.prefer_installed_cli: false`
    restores the SDK's own order.

    **Why the SDK's own resolver is consulted before self-learn
    substitutes its choice.** Two reasons, both true.

    1. In production it changes nothing: the wheel ships
       `claude_agent_sdk/_bundled/claude`, which `_find_cli` finds
       first, so it always answers. It can only fail to answer where the
       SDK's resolution is itself unavailable -- a wheel without the
       bundled copy AND no `claude` installed (in which case this
       function would find nothing either), or an SDK whose internals
       moved. Passing nothing there is the honest answer: the SDK then
       raises its own `CLINotFoundError`, with its own remediation, in
       place of a path it never sanctioned.

    2. `tests/conftest.py` hard-blocks that resolver for the whole test
       session, after a stray real spawn once ran an uncapped,
       credentialed session. Routing through it means this function
       inherits that block: no test can be handed the developer's own
       real, credentialed `claude` by accident. Without this leg every
       fake session in the suite would silently receive it, and the
       armored `test_invocation_sdk.py::test_op15_cli_path_from_env`
       (which asserts `cli_path is None` for an unset setting) would go
       red. That test is the mutation control for this leg: delete the
       leg and it fails.

    Windows (S-180): the same order, through
    :func:`_windows_cli_choice`, whose installed search mirrors the SDK's
    own Windows rule (a native ``claude.exe`` only, never a ``.cmd`` shim
    the SDK would refuse)."""
    if home is not None:
        explicit, _source = _resolve_registry_str(home, "sdk.cli_path")
    else:
        explicit = os.environ.get("SELF_LEARN_SDK_CLI_PATH")
    if explicit:
        return CliChoice(explicit, "explicit sdk.cli_path", None, "")

    sdk_default, sdk_reason = _resolve_sdk_cli_path()

    if not _prefer_installed_cli(home):
        return CliChoice(
            None,
            "sdk default order (sdk.prefer_installed_cli is false)",
            sdk_default,
            sdk_reason,
        )
    if platform.system() == "Windows":
        return _windows_cli_choice(sdk_default, sdk_reason)
    if sdk_default is None:
        return CliChoice(
            None,
            f"sdk default order (the sdk's own resolver did not answer: {sdk_reason})",
            None,
            sdk_reason,
        )

    installed, rule = _installed_cli_path()
    if installed:
        return CliChoice(installed, rule, sdk_default, sdk_reason)
    return CliChoice(
        None, "bundled fallback (no installed claude found)", sdk_default, sdk_reason
    )


def _cli_choice_text(choice: CliChoice) -> str:
    """The `sdk` row's account of WHICH binary and WHY. Deliberately
    placed after the row's `" — "` separator: `_parse_sdk_prefix` reads
    only the `key=value` tokens BEFORE it, so `sdk=`, `bundled-cli=` and
    `operative-cli=` stay exactly as parseable as they were."""
    if choice.path:
        return f"cli={choice.path} chosen by {choice.rule}"
    return f"cli=<none passed; the sdk chooses>: {choice.rule}"


def _operative_cli_version(home: Path | str | None = None) -> tuple[str | None, str]:
    """`Doc-a`'s ONE permitted subprocess: `[<operative claude>,
    "--version"]`, argv byte-pinned to two elements, `timeout=10`, every
    failure leg -> SKIP (never FAIL, never a traceback).

    `B-5`, as amended by U4c: the OPERATIVE cli path is whatever
    `resolve_cli_choice` decided -- the SAME function the session
    launcher calls, so this probe reports the version of the binary a
    session will actually launch, and cannot name a different one. When
    that choice is "pass nothing" (no installed binary, or the opt-out,
    or Windows), the binary that WOULD run is the SDK's own
    `_find_cli` answer, carried on the choice as `sdk_default`, so the
    bundled copy is still probed and a version floor below it still
    FAILs. It is never merely "whatever `claude` happens to be on PATH":
    that PATH lookup is a labeled context line only, in
    `_host_cli_context` below, never compared.

    (Before U4c this read `sdk.cli_path` and otherwise modelled
    `_find_cli` directly. The difference now is that the unset case
    prefers the installed binary, which is exactly what a session does.)

    `home=None` (this function's own tests, and any caller with no
    ledger home in hand) falls back to a bare env-var read, matching
    this function's behaviour before the registry existed -- the
    registry's config rung has nothing to add without a real ledger
    home to read `config.yaml` from, and `settings.resolve_setting`
    itself is not `None`-home-safe. `resolve_cli_choice` carries that
    same fallback for both settings it reads."""
    choice = resolve_cli_choice(home)
    cli_path = choice.path or choice.sdk_default
    skip_reason = "" if cli_path else choice.sdk_reason
    if not cli_path:
        return None, skip_reason or "sdk cli path not resolved"
    if os.name == "nt" and _windows_batch_path(cli_path):
        # S-180: whichever rule chose it (an explicit setting, the
        # opt-out, the sdk's own last-resort hit), the sdk refuses to start a
        # batch script, so the doctor never runs one either.
        return None, f"resolved cli {cli_path} is a .bat/.cmd batch script, which the sdk refuses to run"
    argv = [cli_path, "--version"]
    try:
        result = subprocess.run(
            argv, capture_output=True, encoding="utf-8", errors="replace", timeout=10,
        )
    except FileNotFoundError:
        return None, "resolved cli binary not found"
    except OSError as exc:
        return None, f"resolved cli --version failed ({exc})"
    except subprocess.TimeoutExpired:
        return None, "resolved cli --version timed out"
    if result.returncode != 0:
        return None, f"resolved cli --version exited {result.returncode}"
    tokens = (result.stdout or "").split()
    if not tokens:
        return None, "resolved cli --version produced no output"
    return tokens[0], ""


def _host_cli_context() -> str:
    """`B-5`: the `claude` on PATH is NEVER part of the operative pair --
    a labeled context line only (no subprocess: path only, never
    executed, never a WARN source)."""
    return shutil.which("claude") or "not found on PATH"


# ------------------------------------------- U4 (S-68): per-model floors


def _parse_cli_version(text: str) -> tuple[int, ...] | None:
    """A dotted Claude Code version as a tuple of integers, or `None` when
    the string is not one.

    Comparison is NUMERIC per component, never lexicographic: `2.1.251 >
    2.1.226`, `2.1.30 < 2.1.251` (a string compare gets this one exactly
    backwards), `2.10.0 > 2.9.9`. Every component must be digits only --
    a pre-release or build suffix (`2.1.251-rc1`) is deliberately NOT
    parsed into something guessable, because guessing wrong here means
    reporting PASS on a binary that cannot run the selected model. An
    unparseable string is "could not be verified", never PASS."""
    parts = text.strip().split(".")
    if not parts or any((not part.isdigit()) for part in parts):
        return None
    return tuple(int(part) for part in parts)


def _version_older(left: tuple[int, ...], right: tuple[int, ...]) -> bool:
    """`left < right`, padding the shorter one with zeros first so `2.1`
    and `2.1.0` compare equal rather than by length."""
    width = max(len(left), len(right))
    padded_left = left + (0,) * (width - len(left))
    padded_right = right + (0,) * (width - len(right))
    return padded_left < padded_right


def _parse_model_cli_floors(raw: str) -> tuple[dict[str, str], list[str]]:
    """`sdk.model_cli_floors`'s string encoding -> `({model: floor},
    [malformed fragments])`. The registry's `kind` vocabulary has no map,
    so the map rides one comma-separated `<model>=<version>` string.
    A malformed fragment is REPORTED, never silently dropped:
    a typo in a floor the operator meant to enforce must not read as
    "no floor"."""
    floors: dict[str, str] = {}
    malformed: list[str] = []
    for fragment in (raw or "").split(","):
        text = fragment.strip()
        if not text:
            continue
        model, sep, version = text.partition("=")
        model = model.strip()
        version = version.strip()
        if not sep or not model or not version:
            malformed.append(text)
            continue
        floors[model] = version
    return floors, malformed


def _retired_surfaces(home: Path | str) -> tuple[str, ...]:
    return () if settings.worker_enabled(home) else ("worker", "worker-repair")


def _selected_model_floors(
    home: Path | str,
) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Every `(surface, model, floor)` triple this ledger's SELECTED
    models actually have a registered floor for, plus any malformed
    fragments of the setting.

    Surfaces whose model has no registered floor contribute nothing -- they are not a WARN and
    not a FAIL, because an unregistered model means "no floor is known",
    which is a different fact from "the floor is satisfied"."""
    raw, _source = _resolve_registry_str(home, "sdk.model_cli_floors")
    floors, malformed = _parse_model_cli_floors(raw or "")
    selected: list[tuple[str, str, str]] = []
    if floors:
        retired = _retired_surfaces(home)
        for surface in SURFACES:
            if surface in retired:
                continue
            model = model_for(surface, home=home)
            floor = floors.get(model)
            if floor is not None:
                selected.append((surface, model, floor))
    return selected, malformed


def _floor_requirements_text(rows: list[tuple[str, str, str]]) -> str:
    """One readable clause per `(surface, model, floor)` triple, so the
    row names the surface, the model AND the floor rather than leaving a
    reader to work out which surface is the problem."""
    return "; ".join(
        f"{surface} needs Claude Code >= {floor} for model {model}"
        for surface, model, floor in rows
    )


def _sdk_row(
    home: Path | str | None = None, *, importer: Callable[[], Any] = _default_sdk_importer
) -> Row:
    try:
        sdk_module = importer()
    except ImportError:
        return Row(name="sdk", verdict="SKIP", detail="claude_agent_sdk not importable")

    sdk_version = str(getattr(sdk_module, "__version__", "?"))
    bundled = _bundled_cli_version(sdk_module)
    resolved, skip_reason = _operative_cli_version(home)
    # Gate r1 NIT: this field carries a PATH now (`_host_cli_context`
    # returns `shutil.which("claude")` or a not-found label), not a
    # version string the way the old `host-cli=` name implied. Renamed
    # to `host-cli-path=` rather than restored to a version -- probing a
    # version would mean running `--version` on the host binary, a
    # second subprocess spawn this row deliberately never makes (B-5;
    # `test_dc10_no_network_no_extra_spawn`'s "ONE permitted spawn"
    # invariant).
    host_context = f"host-cli-path={_host_cli_context()} (context, not compared)"

    # U4c (S-70): the row says WHICH binary and by WHICH rule, so a
    # reader can tell an explicit pin from an installed binary from the
    # SDK's bundled fallback without guessing. Resolved here rather than
    # returned by `_operative_cli_version` so that function keeps the
    # `(version, reason)` shape every doctor test stubs; both calls are
    # pure filesystem reads and produce the same answer by construction
    # (one resolver, no cached state).
    choice = resolve_cli_choice(home)
    context = f"{_cli_choice_text(choice)}; {host_context}"

    # U4 (S-68). `home=None` -- this function's own unit tests, and any
    # caller with no ledger home in hand -- skips the floor check
    # entirely, for the same reason `_operative_cli_version` falls back
    # to a bare env read there: `model_for` and `settings.resolve_
    # setting` are not `None`-home-safe, and there is no config.yaml to
    # read a floor from. `preflight` always passes a real home, so the
    # live doctor row always checks.
    floors: list[tuple[str, str, str]] = []
    malformed: list[str] = []
    if home is not None:
        floors, malformed = _selected_model_floors(home)

    malformed_note = (
        f"; `sdk.model_cli_floors` has unreadable entries ({', '.join(malformed)}) "
        "— expected comma-separated <model>=<version>"
        if malformed
        else ""
    )

    if resolved is None:
        # Never PASS with a floor in play: an unprobed operative binary
        # means the floor was NOT checked, which is not the same fact as
        # the floor being met (2026-09-14: the row said PASS while the
        # selected model could not run at all).
        if floors or malformed:
            return Row(
                name="sdk",
                verdict="WARN",
                detail=(
                    f"sdk={sdk_version} bundled-cli={bundled} — operative cli version not probed "
                    f"({skip_reason}), so a selected model's minimum Claude Code version could "
                    f"NOT be verified: {_floor_requirements_text(floors)}"
                    f"{malformed_note}; {context}"
                ),
            )
        return Row(
            name="sdk",
            verdict="SKIP",
            detail=(
                f"sdk={sdk_version} bundled-cli={bundled} — operative cli version not probed "
                f"({skip_reason}); {context}"
            ),
        )

    operative = _parse_cli_version(resolved)
    unreadable_floors = [row for row in floors if _parse_cli_version(row[2]) is None]
    violations = [
        row
        for row in floors
        if operative is not None
        and (parsed := _parse_cli_version(row[2])) is not None
        and _version_older(operative, parsed)
    ]

    if violations:
        return Row(
            name="sdk",
            verdict="FAIL",
            detail=(
                f"sdk={sdk_version} bundled-cli={bundled} operative-cli={resolved} — the "
                f"operative Claude Code binary ({resolved}) is OLDER than a selected model's "
                # U4c (S-70): "install or update Claude Code" comes
                # FIRST now. With the installed binary preferred by
                # default, the ordinary cause of this FAIL is that the
                # machine has no Claude Code installed (or an old one)
                # and the SDK's bundled copy is carrying the session --
                # pinning `sdk.cli_path` is the answer only when a
                # specific binary is wanted.
                f"minimum: {_floor_requirements_text(violations)} — FIX: install or update "
                f"Claude Code, or set `sdk.cli_path` to a newer claude binary "
                f"(config.yaml `sdk: cli_path:`, or SELF_LEARN_SDK_CLI_PATH)"
                f"{malformed_note}; {context}"
            ),
        )

    if operative is None and (floors or malformed):
        return Row(
            name="sdk",
            verdict="WARN",
            detail=(
                f"sdk={sdk_version} bundled-cli={bundled} operative-cli={resolved} — that is not "
                f"a dotted numeric version, so a selected model's minimum Claude Code version "
                f"could NOT be verified: {_floor_requirements_text(floors)}"
                f"{malformed_note}; {context}"
            ),
        )

    if unreadable_floors or malformed:
        return Row(
            name="sdk",
            verdict="WARN",
            detail=(
                f"sdk={sdk_version} bundled-cli={bundled} operative-cli={resolved} — a registered "
                f"minimum is not a dotted numeric version, so it could NOT be verified: "
                f"{_floor_requirements_text(unreadable_floors)}"
                f"{malformed_note}; {context}"
            ),
        )

    floors_text = f" (checked: {_floor_requirements_text(floors)})" if floors else ""
    if resolved != bundled:
        # U4: bundled-vs-operative inequality ALONE is INFO, not WARN.
        # Pointing `sdk.cli_path` at a newer system binary than the wheel
        # bundles is the NORMAL, and on this machine the REQUIRED, state
        # -- a WARN here trained the reader to ignore the one row that
        # should have been loud on 2026-09-14.
        return Row(
            name="sdk",
            verdict="INFO",
            detail=(
                f"sdk={sdk_version} bundled-cli={bundled} operative-cli={resolved} — versions "
                f"differ; the operative binary is what runs{floors_text}; {context}"
            ),
        )
    return Row(
        name="sdk",
        verdict="PASS",
        detail=(
            f"sdk={sdk_version} bundled-cli={bundled} operative-cli={resolved} — versions match"
            f"{floors_text}; {context}"
        ),
    )


# --------------------------------------------------------- Doc-e: orphans


def _serve_row(home: Path | str) -> Row:
    """`Doc-g` / U-engine Phase 2 (spec Sec 5.6) -- the staleness alarm
    lives OUTSIDE the daemon: this row is what makes a dead `serve` LOUD
    even when nothing else is watching (`SUP2`/`SUP3`). Local imports of
    `serve`/`worker` (the pattern `_orphan_report_row` right below
    already uses for `invocation_sdk`) -- `provider.py` stays import-light
    at module load, and neither `serve` nor `worker` import `provider`,
    so there is no cycle either way.

    Four verdicts (`SUP2`): heartbeat fresh -> PASS naming the next job;
    heartbeat present but stale (`serve.heartbeat_is_fresh`: older than the
    daemon's own tick interval, and either its process is gone or a second
    interval has passed) -> FAIL naming the age; no heartbeat and `serve` not
    configured -> SKIP (this machine does not use it); no heartbeat but
    `serve` IS configured -> FAIL. `SUP4`: when BOTH `self-learn-
    host.service` and `self-learn-miner.timer` are systemd-enabled, a
    PASS is downgraded to WARN naming the deliberate belt-and-braces poke
    configuration (Sec 5.7) -- never FAIL, because that pairing is
    supported, not broken."""
    from . import serve as serve_mod
    from . import steward as steward_mod
    from .overseer import run as overseer_mod

    # `Doc-0`'s own contract: `preflight` "computes no verdict... and
    # PRINTS NOTHING" -- and, pinned by `test_ns5_doctor_writes_nothing`,
    # WRITES nothing either. `worker.cache_dir()` creates the cache
    # directory as a side effect (`mkdir(parents=True, exist_ok=True)`
    # plus a migration shim); `cache_dir_readonly()` resolves the SAME
    # path without ever touching the filesystem.
    cache_dir = serve_mod.cache_dir_readonly(home)
    steward_last_run_at = steward_mod.last_run_iso_from_cache(cache_dir)
    steward_detail = f"; steward_last_run_at={steward_last_run_at or 'never'}"
    overseer_last_run = overseer_mod.last_run_iso_from_cache(cache_dir)
    overseer_detail = f"; overseer_last_run={overseer_last_run or 'never'}"
    run_detail = steward_detail + overseer_detail
    if os.name == "nt":
        windows_row = _windows_host_row("serve", "the background host", run_detail)
        if windows_row is not None:
            return windows_row
        from . import _serve_windows

        unread = _serve_windows.doctor_no_heartbeat(home, cache_dir)
        if unread is not None:
            return Row(name="serve", verdict=unread[0], detail=unread[1] + run_detail)
    both_enabled = serve_mod.is_enabled(
        "self-learn-host.service", "default.target"
    ) and serve_mod.is_enabled("self-learn-miner.timer", "timers.target")

    record = serve_mod.read_heartbeat(cache_dir)
    if record is None:
        if serve_mod.is_configured():
            # Gate r2 N-6': `read_heartbeat` returns `None` for TWO
            # different facts -- the file is genuinely absent, or it
            # exists but failed to parse (`OSError`/`ValueError`,
            # e.g. a write caught mid-flight before N-2's atomic
            # rename, or a corrupted file). The verdict is FAIL either
            # way, but the diagnosis must not claim "never seen" when
            # the file is sitting right there, unreadable.
            heartbeat_exists = serve_mod.heartbeat_path(cache_dir).is_file()
            detail = (
                "self-learn-host.service is linked but its heartbeat file "
                "exists and could not be parsed -- is `self-learn serve` "
                "writing a valid one?"
                if heartbeat_exists
                else (
                    "self-learn-host.service is linked but no heartbeat was "
                    "ever seen -- is `self-learn serve` running?"
                )
            )
            return Row(
                name="serve", verdict="FAIL", detail=detail + run_detail
            )
        return Row(
            name="serve",
            verdict="SKIP",
            detail="serve is not configured on this machine" + run_detail,
        )

    age = serve_mod.heartbeat_age_secs(cache_dir)
    tick_secs = record.get("tick_secs")
    tick_secs = tick_secs if isinstance(tick_secs, (int, float)) and tick_secs > 0 else serve_mod.DEFAULT_TICK_SECS
    if age is None or not serve_mod.heartbeat_is_fresh(cache_dir):
        age_detail = "unknown" if age is None else f"{age:.0f}s"
        task_detail = ""
        if os.name == "nt":
            from . import _serve_windows

            stale_verdict, task_detail = _serve_windows.doctor_stale(home)
            if stale_verdict is not None:
                return Row(name="serve", verdict=stale_verdict, detail=task_detail + run_detail)
        return Row(
            name="serve",
            verdict="FAIL",
            detail=(
                f"heartbeat is stale (age={age_detail}, tick={tick_secs:.0f}s) "
                f"-- serve may have died{task_detail}{run_detail}"
            ),
        )

    next_job = record.get("next_job") or "idle"
    if both_enabled:
        return Row(
            name="serve",
            verdict="WARN",
            detail=(
                f"heartbeat fresh (age={age:.1f}s) -- next: {next_job}; "
                "self-learn-miner.timer is ALSO enabled -- deliberate "
                "belt-and-braces poke configuration (Sec 5.7), not a fault"
                f"{run_detail}"
            ),
        )
    return Row(
        name="serve",
        verdict="PASS",
        detail=(
            f"heartbeat fresh (age={age:.1f}s) -- next: {next_job}{run_detail}"
        ),
    )


def _windows_host_row(name: str, what: str, detail: str, capability: str = "supervisor") -> Row | None:
    """Windows only: while *capability* is off nothing runs *what* here
    (the host needs ``supervisor``, the web UI service ``desktop``), so its
    row says it is not installed instead of reading systemd unit files that
    never exist here; ``None`` once the capability is on (the row then does
    its own work)."""
    from .primitives import capabilities

    if capabilities.AVAILABLE[capability]:
        return None
    return Row(
        name=name,
        verdict="SKIP",
        detail=f"not installed: {what} is not available on this machine yet{detail}",
    )


def _windows_jobs_row() -> Row:
    """Windows only: whether a program this process starts to outlive it
    could leave its job (``procs.breakaway_allowed``). Inside a job that
    forbids breakaway (some terminals and agent shells start commands in
    one) a detached worker or host started from here would end with this
    command. INFO only: nothing in a foreground command needs breakaway."""
    from .primitives import procs

    try:
        allowed = procs.breakaway_allowed()
    except Exception as exc:  # noqa: BLE001 -- a broken probe must not end the doctor
        return Row(name="jobs", verdict="INFO", detail=f"could not be determined ({type(exc).__name__})")
    if allowed is True:
        detail = "a program started from here to outlive it would leave this process's job"
    elif allowed is False:
        detail = ("this process is in a job that forbids breakaway: a program started from here "
                  "ends when this command's job ends")
    else:
        detail = "could not be determined"
    return Row(name="jobs", verdict="INFO", detail=detail)


def _orphan_report_row() -> Row:
    """`Doc-e` -- consumes an OPTIONAL hook U-sdk may export, and never
    acts on it. This build of U-sdk exports no such symbol (`R-6`), so
    this row SKIPs unconditionally today; a future U-sdk revision that
    exports `invocation_sdk.orphan_report` will be rendered here without
    a further change to this function."""
    try:
        module = importlib.import_module("self_learn.invocation_sdk")
    except ImportError:
        return Row(name="orphans", verdict="SKIP", detail="sdk backend package not importable")
    hook = getattr(module, "orphan_report", None)
    if hook is None or not callable(hook):
        return Row(
            name="orphans", verdict="SKIP", detail="no orphan report hook exported by the sdk backend"
        )
    try:
        report = hook()
    except Exception as exc:  # noqa: BLE001 - a broken hook must not crash the doctor
        return Row(name="orphans", verdict="SKIP", detail=f"orphan report hook raised: {exc}")
    return Row(name="orphans", verdict="INFO", detail=str(report))


def _ui_row() -> Row:
    """M-N -- `self-learn-ui.service`'s sibling to `_serve_row` above,
    minus the heartbeat legs: the UI service writes no heartbeat (10
    §1; U7), so this row can only report the unit's linked/enabled
    state, and says so plainly rather than implying a liveness check it
    cannot make. Local import of `serve` -- same reasoning as
    `_serve_row`: `provider.py` stays import-light at module load, and
    `serve` does not import `provider`, so there is no cycle either
    way.

    Three verdicts: not linked -> SKIP (this machine does not use it,
    same posture as `_serve_row`'s unconfigured leg); linked but not
    enabled -> WARN (a stopped/never-started convenience, not a fault);
    linked and enabled -> PASS."""
    from . import serve as serve_mod

    unit_name = "self-learn-ui.service"
    if os.name == "nt":
        windows_row = _windows_host_row("ui", "the web UI service", "", "desktop")
        if windows_row is not None:
            return windows_row
        # The web UI and the tray as Task Scheduler tasks (registered by
        # `self-learn-install --register-desktop`), never a unit file.
        from . import _desktop_windows

        verdict, detail = _desktop_windows.doctor_row()
        return Row(name="ui", verdict=verdict, detail=detail)
    if not serve_mod.is_configured(unit_name):
        return Row(name="ui", verdict="SKIP", detail=f"{unit_name} is not linked on this machine")
    if serve_mod.is_enabled(unit_name, "default.target"):
        return Row(
            name="ui",
            verdict="PASS",
            detail=f"{unit_name} is linked and enabled — state only, it writes no heartbeat",
        )
    return Row(
        name="ui",
        verdict="WARN",
        detail=f"{unit_name} is linked but not enabled — state only, it writes no heartbeat",
    )


def _steward_containment_row(home: Path | str) -> Row:
    """Build doctor output from the runner's actual SessionSpec builder."""
    from . import steward as steward_mod

    resolved_home = Path(home)
    run_dir = resolved_home / ".steward-doctor-run"
    spec = steward_mod._session_spec(
        resolved_home,
        run_dir,
        "doctor containment probe",
        label="steward-doctor-containment",
    )
    containment = spec.containment
    expected_glob = (f"{run_dir}/steward/**",)
    matches = (
        spec.cwd == run_dir
        and containment.write_globs == expected_glob
        and containment.write_exact == ()
        and containment.strict_mcp is True
        and containment.allowed_tools
        == "Read,Grep,Glob,Write,Edit,mcp__premises__premise_probe"
        and containment.disallowed_tools
        == "Bash,NotebookEdit,Task,WebFetch,WebSearch"
        # 2026-10-31 (U5): the steward's one tool of its own, read-only,
        # and exactly that one: the containment names it and the spec serves it.
        and spec.mcp_toolset is not None
        and spec.mcp_toolset.qualified_names == ("mcp__premises__premise_probe",)
        and all(tool.read_only for tool in spec.mcp_toolset.tools)
    )
    if matches:
        return Row(
            name="containment",
            verdict="PASS",
            detail=(
                "steward: Read/Grep/Glob plus file writes confined to the run "
                "directory and the read-only premise_probe tool; Bash, task "
                "delegation, notebooks, and web tools refused"
            ),
        )
    return Row(
        name="containment",
        verdict="FAIL",
        detail=(
            "steward containment does not match the required run-directory shape: "
            f"cwd={spec.cwd}; write_globs={list(containment.write_globs)!r}; "
            f"write_exact={list(containment.write_exact)!r}; "
            f"strict_mcp={containment.strict_mcp!r}; "
            f"allowed_tools={containment.allowed_tools!r}; "
            f"disallowed_tools={containment.disallowed_tools!r}; "
            f"own_tools={None if spec.mcp_toolset is None else list(spec.mcp_toolset.qualified_names)!r}"
        ),
    )


# --------------------------------------------------------- preflight


def preflight(home: Path | str) -> list[Row]:
    """`Doc-0` -- computes the COMPLETE list of rows and PRINTS NOTHING.
    The single source of every verdict this unit renders; `_cmd_doctor`
    is a thin printer over this function's return value alone."""
    resolutions = {surface: resolve(home, surface) for surface in SURFACES}
    # install-wide facts: identical across every surface's resolution.
    any_res = resolutions[SURFACES[0]]
    provider, provider_source = any_res.provider, any_res.provider_source
    region, region_source = any_res.region, any_res.region_source

    rows: list[Row] = [
        Row(name="retired", verdict="WARN", detail=settings.retired_key_detail(key))
        for key in settings.retired_keys(home)
    ]

    switches_detail = "; ".join(f"{s}: backend=sdk (built-in)" for s in SURFACES)
    rows.append(Row(name="switches", verdict="INFO", detail=switches_detail))

    # provider
    rows.append(
        Row(name="provider", verdict="INFO", detail=f"provider={provider} ({provider_source})")
    )

    # config
    unknown_keys = config.provider_unknown_keys(home)
    if unknown_keys:
        rows.append(
            Row(
                name="config",
                verdict="WARN",
                detail="unknown provider config key(s): " + ", ".join(unknown_keys),
            )
        )
    else:
        rows.append(Row(name="config", verdict="PASS", detail="no unknown provider config keys"))

    # sdk
    sdk_row = _sdk_row(home)
    rows.append(sdk_row)

    # rollout
    rows.extend(_rollout_rows(resolutions, home))

    # The ask agent refuses to run on Bedrock before opening a session.
    retired = _retired_surfaces(home)
    for surface in SURFACES:
        if surface in retired:
            continue
        res = resolutions[surface]
        if res.provider != "bedrock" or surface == "ask":
            continue
        model = model_for(surface, home=home)
        for cause_name, message in _causes_for(res.region, model, surface):
            rows.append(
                Row(name="consistency", verdict="FAIL", detail=message, surface=surface, cause=cause_name)
            )

    # region
    if provider != "bedrock":
        rows.append(Row(name="region", verdict="SKIP", detail="provider=anthropic — region not applicable"))
    elif region is None:
        rows.append(
            Row(
                name="region",
                verdict="FAIL",
                detail="no region resolved — set provider.bedrock.region or SELF_LEARN_BEDROCK_REGION",
            )
        )
    else:
        rows.append(
            Row(
                name="region",
                verdict="PASS",
                detail=f"region={region} ({region_source}) — becomes AWS_REGION, AWS_DEFAULT_REGION",
            )
        )

    # credentials
    rows.append(_credentials_row(home, provider, resolutions))

    # models (per-surface, plus one small_fast line)
    rows.extend(_models_rows(resolutions, home))
    rows.append(_small_fast_row(home, provider))

    rows.append(_steward_containment_row(home))

    # env (per-surface)
    env_rows, env_details = _env_rows(resolutions, home)
    rows.extend(env_rows)

    # orphans
    rows.append(_orphan_report_row())
    if os.name == "nt":
        rows.append(_windows_jobs_row())

    # serve (U-engine Phase 2, Doc-g)
    rows.append(_serve_row(home))

    # ui (M-N) — self-learn-ui.service's linked/enabled state
    rows.append(_ui_row())

    # sessions (2026-09-28, follow-up 6) — the kept transcript copies
    rows.append(_sessions_row(home))

    # S-203: Git's identity (its two `git var` reads are the one
    # sanctioned addition to `Doc-a`'s single subprocess) and what is
    # inactive on this machine because of the operating system.
    from . import os_fit

    rows.extend(Row(name=name, verdict=verdict, detail=detail)
                for verdict, name, detail in os_fit.doctor_rows(home))
    rows.append(_reader_billing_row(home))

    # S-107 amended 2026-10-31 (S-107 part 6): an overseer.skill_writing the
    # overseer reads as off although nobody wrote off -- an unknown value
    # or an unreadable config.yaml -- is named here too, as in `doctor
    # settings` and `--selftest`'s owned_skills row.
    misread = settings.skill_writing_misread(home)
    if misread is not None:
        rows.append(Row(name="overseer.skill_writing", verdict="WARN", detail=misread))

    return rows


def _sessions_row(home: Path | str) -> Row:
    """2026-09-28 (follow-up 6): how big the kept model-session copies
    (`session_copies`, `<cache>/sessions/`) are -- their file count and
    total size. INFO only, never FAIL: the copies are never pruned, so this
    row is how a person sees them grow. Resolved without creating the
    cache (`serve.cache_dir_readonly`, `Doc-0`'s writes-nothing rule); a
    directory it cannot walk is said, not failed."""
    from . import serve as serve_mod

    root = serve_mod.cache_dir_readonly(home) / "sessions"
    if not root.is_dir():
        return Row(name="sessions", verdict="INFO", detail=f"none kept ({root})")
    count = size = 0
    try:
        for path in root.rglob("*"):
            try:
                if path.is_file() and not path.is_symlink():
                    count += 1
                    size += path.stat().st_size
            except OSError:
                continue
    except OSError as exc:
        return Row(name="sessions", verdict="INFO",
                   detail=f"could not walk {root}: {type(exc).__name__}")
    return Row(
        name="sessions", verdict="INFO",
        detail=f"{count} file(s), {_human_size(size)} kept in {root}",
    )


def _human_size(n: int) -> str:
    value = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} B"


def _rollout_rows(resolutions: dict[str, ProviderResolution], home: Path | str) -> list[Row]:
    """SDK is the sole backend; only provider setup remains to be checked."""
    if resolutions[SURFACES[0]].provider != "bedrock":
        return [Row(name="rollout", verdict="SKIP", detail="provider=anthropic — rollout state not applicable")]
    return [Row(name="rollout", verdict="PASS",
                detail=f"all {len(SURFACES)} surfaces resolve backend=sdk: " + ", ".join(SURFACES))]


def _reader_billing_row(home: Path | str) -> Row:
    """How the nightly reader is paid for, and why it would not run: a
    warning only while it is switched on."""
    from datetime import datetime, timezone

    from .accounts import money, payer

    now = datetime.now(timezone.utc)
    on = settings.resolve_setting(home, settings.by_name("occasions.reader_enabled"))[0]
    verdict = "INFO" if not on else "WARN" if money.status(home, now)["stopped"] else "PASS"
    detail = money.sentence(home, now) + ("" if on else " The reader is switched off.")
    if warning := payer.warning(home):
        verdict, detail = "WARN", f"{detail} {warning}"
    return Row(name="reader-billing", verdict=verdict, detail=detail)


def _credentials_row(
    home: Path | str, provider: str, resolutions: dict[str, ProviderResolution]
) -> Row:
    if provider != "bedrock":
        return Row(name="credentials", verdict="SKIP", detail="provider=anthropic — credentials not applicable")
    profile = resolutions[SURFACES[0]].profile
    mechanisms = _credential_mechanisms(home, profile)
    if mechanisms:
        return Row(name="credentials", verdict="PASS", detail="mechanism(s) found: " + ", ".join(mechanisms))
    return Row(
        name="credentials",
        verdict="WARN",
        detail="no mechanism found (IMDS not probed — see R-4)",
    )


def _models_rows(resolutions: dict[str, ProviderResolution], home: Path | str) -> list[Row]:
    rows: list[Row] = []
    retired = _retired_surfaces(home)
    for surface in SURFACES:
        if surface in retired:
            detail = f"{surface}: {settings.DRAFTING_RETIRED}"
            rows.append(Row(name="models", verdict="SKIP", detail=detail, surface=surface))
            continue
        res = resolutions[surface]
        if res.provider == "bedrock" and surface == "ask":
            rows.append(Row(name="models", verdict="SKIP",
                            detail="ask: subscription only — Bedrock model does not apply",
                            surface=surface))
            continue
        model = model_for(surface, home=home)
        source = _model_source(surface, home)
        if res.provider != "bedrock":
            rows.append(
                Row(
                    name="models",
                    verdict="SKIP",
                    detail=(
                        f"{surface}: {model} ({source}) — provider=anthropic — Bedrock id shapes "
                        "not applicable"
                    ),
                    surface=surface,
                )
            )
            continue
        verdict, note = _id_verdict(model)
        rows.append(
            Row(
                name="models",
                verdict=verdict,
                detail=f"{surface}: {model} ({source}) — {note}",
                surface=surface,
            )
        )
    return rows


def _small_fast_row(home: Path | str, provider: str) -> Row:
    if provider != "bedrock":
        return Row(name="models", verdict="SKIP", detail="small_fast: provider=anthropic — not applicable")
    value, source = settings.resolve_setting(home, settings.by_name("provider.bedrock.models.small_fast"))
    if not value:
        return Row(
            name="models",
            verdict="WARN",
            detail=(
                "small_fast: unset — set provider.bedrock.models.small_fast (unset falls back to "
                "the default Sonnet model on Bedrock, not fatal — R-3)"
            ),
        )
    verdict, note = _id_verdict(cast(str, value))
    return Row(
        name="models", verdict=verdict, detail=f"small_fast: {value} ({source}) — {note}"
    )


def _env_rows(
    resolutions: dict[str, ProviderResolution], home: Path | str
) -> tuple[list[Row], dict[str, str]]:
    """`Doc-h`. Returns the rows AND a surface->detail map, so the
    handoff block (`Doc-d1`) can reuse the exact same strings rather than
    re-deriving them."""
    rows: list[Row] = []
    details: dict[str, str] = {}
    retired = _retired_surfaces(home)
    for surface in SURFACES:
        if surface in retired:
            detail = f"{surface}: {settings.DRAFTING_RETIRED}"
            rows.append(Row(name="env", verdict="SKIP", detail=detail, surface=surface))
            details[surface] = detail
            continue
        res = resolutions[surface]
        if res.provider == "bedrock" and surface == "ask":
            detail = "ask: subscription only — Bedrock environment does not apply"
            rows.append(Row(name="env", verdict="SKIP", detail=detail, surface=surface))
            details[surface] = detail
            continue
        try:
            env = session_env(res, home=home)
        except ProviderRefused as exc:
            # `Doc-h`'s FAIL line IS the refusal string, verbatim (`Rs-d`
            # already embeds `surface "{surface}"` in it) — no prefix added.
            detail = str(exc)
            rows.append(Row(name="env", verdict="FAIL", detail=detail, surface=surface))
            details[surface] = detail
            continue
        if env:
            detail = f"{surface}: " + ", ".join(f"{k}=<redacted>" for k in sorted(env))
            rows.append(Row(name="env", verdict="PASS", detail=detail, surface=surface))
        elif res.provider == "bedrock":
            # U-cleanup-B (§8.1, MAJOR-5 extension): same "backend=cli"
            # -> "backend=REFUSED (cli retired)" correction as above.
            detail = f"{surface}: backend=REFUSED (cli retired) — provider does not apply"
            rows.append(Row(name="env", verdict="SKIP", detail=detail, surface=surface))
        else:
            # `A-0` row 1 (provider=anthropic): `DC7`/`A-f` -- an ambient
            # BEDROCK_ENV_KEYS member in the operator's shell reaches the
            # child on the anthropic leg too and `options.env={}` cannot
            # prevent it. Reported, never neutralized (`D-9`).
            ambient = sorted(k for k in BEDROCK_ENV_KEYS if os.environ.get(k))
            if ambient:
                detail = f"{surface}: ambient " + ", ".join(ambient) + " set (not neutralized — provider=anthropic)"
                rows.append(Row(name="env", verdict="WARN", detail=detail, surface=surface))
            else:
                detail = f"{surface}: provider=anthropic"
                rows.append(Row(name="env", verdict="PASS", detail=detail, surface=surface))
        details[surface] = detail
    return rows, details


# ===================================================================== #
# `Doc-d` -- the handoff block (built by `cli.py`'s `_cmd_doctor`, not by
# `preflight` itself -- `DC15`'s monkeypatch leg requires the handoff
# block to render independently of whatever `preflight` returned).
# ===================================================================== #


def _parse_sdk_prefix(detail: str) -> dict[str, str]:
    """The `sdk` row's `detail` always leads with `key=value` tokens
    (`sdk=`, `bundled-cli=`, `host-cli=`) before a `" — "` separator, or
    carries none of them at all (`"claude_agent_sdk not importable"`).
    Parsed rather than recomputed so the handoff block never triggers a
    SECOND `Doc-a` subprocess call (`DC10`'s exactly-once count)."""
    prefix = detail.split(" — ", 1)[0]
    fields: dict[str, str] = {}
    for token in prefix.split():
        if "=" in token:
            key, _, value = token.partition("=")
            fields[key] = value
    return fields


def _handoff_sdk_fields(rows: list[Row]) -> tuple[str, str, str]:
    """`Doc-d0` -- `(sdk_version, cli_bundled, cli_host)`, with the
    documented placeholders whenever the `sdk` row is absent (e.g.
    `DC15`'s synthetic single-row `preflight`) or SKIPped."""
    sdk_rows = [r for r in rows if r.name == "sdk"]
    if not sdk_rows:
        return (
            "(not probed — sdk not installed)",
            "(not probed — sdk not installed)",
            "(not probed — sdk row skipped)",
        )
    fields = _parse_sdk_prefix(sdk_rows[0].detail)
    sdk_version = fields.get("sdk", "(not probed — sdk not installed)")
    bundled = fields.get("bundled-cli", "(not probed — sdk not installed)")
    host = fields.get("host-cli", "(not probed — sdk row skipped)")
    return sdk_version, bundled, host


def _handoff_fields(home: Path | str, rows: list[Row]) -> list[tuple[str, str]]:
    """`Doc-d`. The fixed field set, one value each, always defined
    (`Doc-d0`). `env-keys.<surface>` is read from the `env` rows already
    in `rows` when present (`Doc-d1` — byte-identical by construction,
    not by re-derivation); every other field is a fresh call to the same
    pure resolution functions the rows above were built from, which is
    safe to repeat (no subprocess involved) and produces identical
    values by construction."""
    resolutions = {s: resolve(home, s) for s in SURFACES}
    any_res = resolutions[SURFACES[0]]

    fields: list[tuple[str, str]] = [("provider", any_res.provider)]
    for s in SURFACES:
        fields.append((f"backend.{s}", resolutions[s].backend))
    fields.append(("region", any_res.region or "(unset)"))
    fields.append(("profile", any_res.profile or "(unset)"))

    mechanisms = (
        _credential_mechanisms(home, any_res.profile) if any_res.provider == "bedrock" else []
    )
    fields.append(("credential-mechanisms", ", ".join(mechanisms) if mechanisms else "(none found)"))

    for s in SURFACES:
        fields.append((f"model.{s}", model_for(s, home=home)))
    small_fast_value, _ = settings.resolve_setting(
        home, settings.by_name("provider.bedrock.models.small_fast")
    )
    fields.append(("model.small_fast", cast(str, small_fast_value) if small_fast_value else "(unset)"))

    env_by_surface = {r.surface: r.detail for r in rows if r.name == "env" and r.surface is not None}
    for s in SURFACES:
        if s in env_by_surface:
            fields.append((f"env-keys.{s}", env_by_surface[s]))
            continue
        try:
            env = session_env(resolutions[s], home=home)
        except ProviderRefused as exc:
            fields.append((f"env-keys.{s}", str(exc)))
            continue
        if env:
            fields.append((f"env-keys.{s}", ", ".join(f"{k}=<redacted>" for k in sorted(env))))
        else:
            # U-cleanup-B (§8.1, MAJOR-5 extension): same correction.
            detail = (
                "backend=REFUSED (cli retired) — provider does not apply"
                if resolutions[s].provider == "bedrock"
                else "provider=anthropic"
            )
            fields.append((f"env-keys.{s}", detail))

    sdk_version, cli_bundled, cli_host = _handoff_sdk_fields(rows)
    fields.append(("sdk-version", sdk_version))
    fields.append(("cli-version.bundled", cli_bundled))
    fields.append(("cli-version.host", cli_host))
    return fields
