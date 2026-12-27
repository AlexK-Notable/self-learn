"""Check Claude's final environment and cache only the public status fields."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import notices, settings
from ..primitives import fsops, locks, names, procs
from . import keys

_now = time.time
_FIELDS = ("authMethod", "apiProvider", "apiKeySource")
_UNKNOWN = "Self-learn could not confirm who pays for Claude Code"
_OTHER = "Claude Code would charge another account instead of the plan login."


def elsewhere(home: Path | str, env: Mapping[str, str]) -> str | None:
    from .. import ask, provider

    for name, value in env.items():
        if value and (name == "CLAUDE_CODE_EXTRA_BODY" or name.startswith("ANTHROPIC_") and name.endswith("_BASE_URL")):
            return f"The call needs a direct connection to Anthropic, and {name} is set."
    bare = {k: v for k, v in env.items() if not k.startswith("ANTHROPIC_") or k == "ANTHROPIC_CUSTOM_HEADERS"}
    found = ask.payer(bare, provider.resolve(home, "ask").provider)
    return found.reason if found else None


def by_name(home: Path | str, env: Mapping[str, str], paid: bool) -> str | None:
    from .. import ask

    if why := elsewhere(home, env):
        return why
    if not paid and (why := ask.billing_route(env)):
        return f"These calls are set to use the plan login, but {why}."
    return None


def other_sign_in(home: Path | str) -> bool:
    return settings.resolve_setting(home, settings.by_name("accounts.other_sign_in"))[0] is True


def auth_status(cli: str | None, env: Mapping[str, str], timeout: float) -> dict[str, Any]:
    if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
        raise RuntimeError("no real auth check under pytest")
    if not cli:
        raise FileNotFoundError
    result = procs.run_bounded([cli, "auth", "status", "--json"], env=env, timeout=timeout, input="")
    data = json.loads(result.stdout)
    if not isinstance(data, dict) or (result.returncode and data.get("authMethod") != "none"):
        raise ValueError
    return data


def path(home: Path | str) -> Path:
    return names.home_cache_for(names.cache_root(), Path(home)) / "accounts" / "payer.cache"


def _slot(env: Mapping[str, str]) -> str:
    return (
        ",".join(
            sorted(
                k
                for k, v in env.items()
                if v
                and (
                    k.startswith("CLAUDE_CODE_USE_")
                    or k
                    in (
                        "ANTHROPIC_API_KEY",
                        "ANTHROPIC_AUTH_TOKEN",
                        "ANTHROPIC_PROFILE",
                        "ANTHROPIC_ORGANIZATION_ID",
                        "ANTHROPIC_FEDERATION_RULE_ID",
                        "CLAUDE_CODE_OAUTH_TOKEN",
                        "ANTHROPIC_CUSTOM_HEADERS",
                        "CLAUDE_CODE_EXTRA_BODY",
                    )
                    or k.startswith("ANTHROPIC_")
                    and k.endswith("_BASE_URL")
                )
            )
        )
        or "login"
    )


def _probe(cli: str | None, env: Mapping[str, str], deadline: float | None) -> dict[str, Any]:
    try:
        left = 20 if deadline is None else min(20, deadline - time.monotonic())
        if left <= 0:
            raise TimeoutError
        result = auth_status(cli, env, left)
        if not isinstance(result, dict):
            raise ValueError
        return {
            k: "".join(c if c.isprintable() else " " for c in keys.clean(result[k])[:40])
            if isinstance(result[k], str)
            else "unknown"
            for k in _FIELDS
            if k in result
        }
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError, RecursionError) as exc:
        return {"error": type(exc).__name__}


def _decision(row: Mapping[str, Any], env: Mapping[str, str], account: str) -> tuple[str | None, bool]:
    """Return a reason to hold, if any, and whether the status was conclusive."""
    method, provider, source = (row.get(k) for k in _FIELDS)
    if account == "anthropic-key":
        if (method, provider, source) == ("api_key", "firstParty", "ANTHROPIC_API_KEY"):
            return None, True
        return _UNKNOWN + " on the API key.", False
    if account == "bedrock":
        if provider == "bedrock":
            return None, True
        if provider in ("firstParty", "vertex", "foundry", "mantle", "anthropicAws", "anthropicGoogleCloud"):
            return "Claude Code selected a provider other than Amazon Bedrock.", True
        return None, False
    other = (
        "apiKeySource" in row
        or method in ("api_key", "api_key_helper", "third_party")
        or method == "oauth_token"
        and not env.get("CLAUDE_CODE_OAUTH_TOKEN")
    )
    clear = other or method == "none" or provider == "firstParty" and method in ("claude.ai", "oauth_token")
    return _OTHER if other else None, clear


def _notice(home: Path | str, data: Mapping[str, Any]) -> None:
    """One notice, including when a login check follows an unresolved key check."""
    from .. import ask

    project = ask.checkout_root() or home
    pending = {
        r["uncertain"]: r
        for r in data.values()
        if isinstance(r, dict)
        and r.get("uncertain") in ("anthropic-key", "plan", "bedrock")
        and type(r.get("at")) in (int, float)
        and 0 <= _now() - r["at"] < 86400
    }
    if not pending:
        notices.clear_health(home, project=project, key="claude-payer")
        return
    labels = {"anthropic-key": "API key held", "plan": "login jobs continue", "bedrock": "Bedrock jobs continue"}
    # Show the paid failure first, since that is the one which stops work.
    row = pending.get("anthropic-key") or next(iter(pending.values()))
    got = ", ".join(f"{k}={keys.clean(str(row[k]))[:40]}" for k in (*_FIELDS, "error") if k in row)
    text = "Could not confirm who pays. " + ", ".join(labels[k] for k in labels if k in pending)
    detail = f"{text}. Received {got or 'no recognised fields'}."
    notices.set_health(
        home, project=project, key="claude-payer", text=detail if not notices.text_problem(detail) else text + "."
    )


def check(
    home: Path | str,
    cli: str | None,
    env: Mapping[str, str],
    account: str,
    *,
    deadline: float | None = None,
    force: bool = False,
    notify: bool = True,
) -> str | None:
    target = path(home)
    lock = target.with_suffix(".lock")
    slot = _slot(env)
    try:
        fsops.ensure_private_parent(target.parent)
        wait = 20 if deadline is None else max(0.0, min(20.0, deadline - time.monotonic()))
        with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=wait):
            try:
                data = json.loads(target.read_bytes())
                if not isinstance(data, dict):
                    data = {}
            except (OSError, ValueError, RecursionError):
                data = {}
            row = data.get(slot)
            if not force and isinstance(row, dict) and type(row.get("at")) in (float, int):
                reason, clear = _decision(row, env, account)
                if 0 <= _now() - row["at"] < (14400 if clear else 300):
                    return reason
            if not cli:
                # No cli_path means the SDK chooses its own bundled binary.
                from .. import provider

                cli = provider.resolve_cli_choice(home).sdk_default
            row = {**_probe(cli, env, deadline), "at": _now()}
            reason, clear = _decision(row, env, account)
            if not clear:
                row["uncertain"] = account
            data[slot] = row
            try:
                fsops.private_write(target, json.dumps(data))
            except OSError:
                # A failure to cache must not turn a definite answer into permission.
                pass
            if notify:
                _notice(home, data)
            return reason
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        if notify:
            _notice(home, {slot: {"uncertain": account, "error": type(exc).__name__, "at": _now()}})
        return _decision({}, env, account)[0]


def startup(home: Path | str) -> None:
    from .. import provider
    from . import rests

    rests.recovered(home, login=True)

    env = {**os.environ, "ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": ""}
    check(home, provider.resolve_cli_choice(home).path, env, "plan", force=True)


def warning(home: Path | str) -> str | None:
    """Read the current warning without sending, storing or clearing a notice."""
    try:
        data = json.loads(path(home).read_bytes())
        if not isinstance(data, dict):
            return None
        rows = []
        for row in data.values():
            if (
                not isinstance(row, dict)
                or type(row.get("at")) not in (float, int)
                or not 0 <= _now() - row["at"] < 86400
            ):
                continue
            account = row.get("uncertain")
            if account in ("anthropic-key", "plan", "bedrock"):
                got = ", ".join(f"{k}={str(row[k])[:40]}" for k in (*_FIELDS, "error") if k in row)
                rows.append(f"{'Bedrock' if account == 'bedrock' else account} ({got or 'no recognised fields'})")
        if rows:
            return keys.clean("Could not confirm who pays for " + ", ".join(rows) + ".")
    except (OSError, ValueError, RecursionError, OverflowError):
        pass
    return None


def saved(home: Path | str, env: Mapping[str, str]) -> tuple[dict[str, Any], int]:
    try:
        row = json.loads(path(home).read_bytes())[_slot(env)]
        age = _now() - row["at"]
        if isinstance(row, dict) and age >= 0:
            return row, int(age)
    except (ValueError, TypeError, OSError, KeyError, OverflowError, RecursionError):
        pass
    return {}, 0
