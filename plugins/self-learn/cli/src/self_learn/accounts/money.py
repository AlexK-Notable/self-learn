"""Monthly reservations under a per-account lock (02 §3a.18 and §3a.22)."""

from __future__ import annotations

import json
import threading
import time
import os
import re
import secrets
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from model_routing import booking
from model_routing.booking import valid_amount as _amount

from .. import settings, usage
from ..primitives import fsops, locks, names

from . import keys, payer, prices, rests
from .errors import CallFailed

CLAUDE = "anthropic-key"
CAP_SETTING = "occasions.api_monthly_usd"
LIMITS = {
    CLAUDE: CAP_SETTING,
    "openai": "accounts.openai_monthly_usd",
    "gemini": "accounts.gemini_monthly_usd",
    "openrouter": "accounts.openrouter_monthly_usd",
}
_API_JOBS = ("reader", "checker")
_manual_lock = threading.Lock()

_PAID_CHILD = {
    "ANTHROPIC_AUTH_TOKEN": "",
    "CLAUDE_CODE_OAUTH_TOKEN": "",
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(prices.OUTPUT),
    "CLAUDE_CODE_MAX_RETRIES": "0",
    "CLAUDE_CODE_RETRY_WATCHDOG": "",
    "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
    "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1",
    "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1",
    "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1",
}


def _setting(home: Path | str) -> str:
    return cast(str, settings.resolve_setting(home, settings.by_name("occasions.route"))[0])


@dataclass(frozen=True)
class Token:
    """One call that was let through: who pays, and the model it runs on.
    The launch uses it as it is."""

    month: str
    id: str
    route: str
    model: str
    account: str = CLAUDE
    price: prices.Price | None = None
    home: str = ""
    size: int = 0
    finish_by: float | None = None


_booked: dict[str, Token] = {}


def _month(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m")


def _host_cache(home: Path | str) -> Path:
    return names.home_cache_for(names.cache_root(), Path(home))


def _path(home: Path | str, account: str = CLAUDE) -> Path:
    if account in ("openai", "gemini", "openrouter"):
        return _host_cache(home) / "accounts" / f"{account}-spend.json"
    return _host_cache(home) / "occasions" / "api-spend.json"


def _read(path: Path) -> dict[str, Any]:
    """Every month on file. Anything unreadable raises: it is never zero."""
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        # The lock file holds a byte once a record has been written.
        lock = path.with_suffix(".lock")
        if path.is_symlink():
            raise ValueError("the record is missing") from None
        if not (lock.exists() and lock.stat().st_size):
            return {}
        # A look made without the lock can fall between the two: the first
        # record ever, and its byte, written after the read above. The record
        # is written before the byte, so a second read settles it.
        try:
            data = json.loads(path.read_bytes())
        except FileNotFoundError:
            raise ValueError("the record is missing") from None
    if not isinstance(data, dict) or not data or not all(_valid(*item) for item in data.items()):
        raise ValueError("not a record")
    return data


def _valid(month: str, row: Any) -> bool:
    return (
        re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month) is not None
        and isinstance(row, dict)
        and isinstance(row.get("kept", {}), dict)
        and isinstance(row.get("open"), dict)
        and all(map(_amount, row["open"].values()))
        and all(
            isinstance(paid := row.get(name), dict)
            and _amount(paid.get("usd"))
            and all(type(n) is int and n >= 0 for key, n in paid.items() if key != "usd")
            for name in ("api", "subscription")
        )
        and re.fullmatch(month + "-[0-3][0-9]", str(row.get("provider_limit", month + "-01"))) is not None
    )


def _row(data: dict[str, Any], month: str) -> dict[str, Any]:
    return data.setdefault(month, {"api": {"usd": 0.0}, "subscription": {"usd": 0.0}, "open": {}})


def _counted(row: Mapping[str, Any]) -> float:
    return row["api"]["usd"] + sum(row["open"].values())


@contextmanager
def _changing(home: Path | str, account: str = CLAUDE, deadline: float | None = None):
    """The record, locked, and written back when the block ends well."""
    path = _path(home, account)
    fsops.ensure_private_parent(path.parent)
    lock = path.with_suffix(".lock")
    wait = 10 if deadline is None else max(0.0, min(10.0, deadline - time.monotonic()))
    with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=wait):
        data = _read(path)
        fresh = not data
        yield data
        if fresh:
            made = path.with_suffix(".made")
            if not made.exists():
                fsops.private_write(made, datetime.now(timezone.utc).isoformat())
        fsops.private_write(path, json.dumps(data))
        fh.seek(0)
        fh.write(b"1")


_UNREADABLE = (OSError, ValueError, RecursionError)


_NO_KEY = (
    f"The nightly reader is set to pay with an API key, but {keys.ANTHROPIC} is not set for self-learn's "
    "background service. Set it there and restart the service, or set occasions.route to subscription."
)
_NO_RECORD = (
    "This month's record of API spending cannot be read or saved, so nothing may be spent. Check the real "
    "spending in the Claude Console; to start counting from zero, delete api-spend.json and api-spend.lock in the "
    "occasions folder of self-learn's cache."
)


def _provider_spent(day: str, account: str = CLAUDE) -> str:
    if account != CLAUDE:
        return (
            f"{account} refused the key on {day} for lack of credit. Check the account and set {LIMITS[account]} again."
        )
    return (
        f"Anthropic refused the API key on {day}: its monthly limit is reached or its credit is gone. The reader "
        "waits for the next month (UTC). To try sooner, raise the limit or add credit in the Claude Console, then "
        f"set {CAP_SETTING} again."
    )


def refused_words(detail: str) -> str:
    """The sentence for a refusal nobody has described: what Anthropic said,
    short, and with nothing of a key in it."""
    from ..scan import redact

    said = " ".join(detail.split())
    said = keys.clean(said)
    said = redact(re.sub(r"\bsk-\S+", "[key]", said))[0]
    return "Anthropic refused a call on the API key. It said: " + (
        said[:247] + "..." if len(said) > 250 else said or "nothing"
    )


def _no_price(model: str) -> str | None:
    if prices._family(model) is not None:
        return None
    return (
        f"No price is known for the model {model}, so it may not run on the API key. Use "
        + ", ".join(prices._PRICES)
        + "."
    )


def _cap(home: Path | str, account: str = CLAUDE) -> float:
    return settings.resolve_float(home, LIMITS[account])


def _spent(
    home: Path | str, row: Mapping[str, Any], *, by_hand: bool = False, more: float = 0.0, account: str = CLAUDE
) -> str | None:
    cap, counted = _cap(home, account), _counted(row)
    over = booking.over_limit(cap, counted, more)
    if over or by_hand or not row.get("provider_limit"):  # else it is Anthropic's own limit that holds
        usage.limit(
            LIMITS[account],
            counted,
            counted + (0 if over else more),
            reached=over,
            home=home,
            **usage.this_month(datetime.now(timezone.utc)),
        )
    if cap == 0:
        return f"{LIMITS[account]} is 0 or cannot be read, so nothing may be spent on the API key."
    if row.get("provider_limit") and not by_hand:
        return _provider_spent(row["provider_limit"], account)
    if over and account != CLAUDE:
        return f"This call would exceed {LIMITS[account]} (${cap:.2f})."
    if more > cap and counted < cap:
        return (
            f"{LIMITS[account]} is ${cap:.2f} and one call could cost ${more:.2f}, so nothing can run on the API key. "
            "Raise it, or set occasions.route to subscription."
        )
    if counted >= cap:
        return (
            f"This month's limit for the API key is reached: about ${counted:.2f} of ${cap:.2f}. The reader waits "
            f"for the next month (UTC), or until {LIMITS[account]} is raised."
        )
    if counted + more > cap:
        return (
            f"This month's limit for the API key is nearly reached: about ${counted:.2f} of ${cap:.2f}, and one more "
            f"call could cost ${more:.2f}. The reader waits for the next month (UTC), or until {LIMITS[account]} is raised."
        )
    return None


def _refusal(
    home: Path | str,
    job: str,
    now: datetime,
    *,
    env: Mapping[str, str],
    present: bool,
    by_hand: bool = False,
    setting: str | None = None,
    model: str | None = None,
) -> str | None:
    """*env* is the environment of the process that would make the call."""
    if why := payer.elsewhere(home, env):
        return why
    setting = setting or _setting(home)
    if setting != "api" or job not in _API_JOBS:
        from .. import ask

        # As the seam leaves it: with a key of ours, an exported one is taken out.
        left = {**env, keys.EXPORTED: ""} if present or setting == "api" else env
        why = ask.billing_route(left)
        return f"These calls are set to use the plan login, but {why}." if why else None
    if not present:
        return _NO_KEY
    model = model or cast(str, settings.resolve_setting(home, settings.by_name("models.occasions"))[0])
    if why := _no_price(model):
        return why
    try:
        return _spent(home, _row(_read(_path(home)), _month(now)), by_hand=by_hand, more=prices.worst(model, 0))
    except _UNREADABLE:
        return _NO_RECORD


def refusal(home: Path | str, job: str, now: datetime, *, by_hand: bool = False) -> str | None:
    """Why no call of *job* may start now, or None. A run started by hand
    may try a key Anthropic refused earlier this month."""
    return _refusal(home, job, now, env=os.environ, present=bool(keys.get(keys.ANTHROPIC)), by_hand=by_hand)


# ------------------------------------------------------------- what is shown


def _reader_process(home: Path | str) -> tuple[Mapping[str, str], bool]:
    """The environment of the process that runs the reader, as far as this one
    can tell, and whether it has the key. The host says in its heartbeat that
    it has one; with no host running, this process answers."""
    from .. import serve

    folder = _host_cache(home)
    beat = serve.read_heartbeat(folder) or {}
    if beat.get("pid") == os.getpid() or not serve.host_is_alive(folder):
        return os.environ, bool(keys.get(keys.ANTHROPIC))
    return {}, beat.get("api_key") is True


def status(home: Path | str, now: datetime) -> dict[str, Any]:
    """The reader's route and this month's estimate, for a person."""
    env, present = _reader_process(home)
    try:
        usd: float | None = _counted(_row(_read(_path(home)), _month(now)))
    except _UNREADABLE:
        usd = None
    from .route import policy

    rules = policy(Path(home))
    model = cast(str, settings.resolve_setting(home, settings.by_name("models.occasions"))[0])
    selected, why = "closed", "No Claude account is available in the order."
    for account in rules.order:
        if account == CLAUDE and rules.occasions != "subscription":
            mode = "api"
        elif account == "plan":
            mode = "subscription"
        else:
            continue
        why = _refusal(home, "reader", now, env=env, present=present, setting=mode, model=model)
        if why is None and rests.active(home, account, model, now.timestamp()):
            why = "This account is resting."
        if why is None:
            selected = mode
            break
    return {
        "route": selected,
        "key_present": present,
        "month": _month(now),
        "usd": usd,
        "cap": _cap(home),
        "stopped": why is not None,
        "why": why,
    }


def sentence(home: Path | str, now: datetime) -> str:
    """:func:`status` in plain words."""
    now_ = status(home, now)
    spent = "an unknown amount" if now_["usd"] is None else f"about ${now_['usd']:.2f}"
    selected = {"api": "the API key", "subscription": "the plan login", "closed": "no account"}
    text = (
        f"In use: {selected[now_['route']]}. "
        f"API key present: {'yes' if now_['key_present'] else 'no'}. "
        f"Spent on the key this month: {spent} of ${now_['cap']:.2f}."
    )
    return f"{text} {now_['why']}" if now_["why"] else text


def _overlay(env: Mapping[str, str], paid: bool, legacy: bool) -> dict[str, str]:
    over = {name: "" for name in keys.NAMES if name in env and name != keys.EXPORTED}
    if paid:
        over.update(_PAID_CHILD)
        over[keys.EXPORTED] = keys.get(keys.ANTHROPIC)
    elif keys.EXPORTED in env and (keys.get(keys.ANTHROPIC) or legacy):
        over[keys.EXPORTED] = ""
    return over


def child_env(
    home: Path | str, token: Token | None = None, *, extra_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The last overlay, after the caller and provider have set their variables."""
    from ..provider import ProviderRefused

    env = {**os.environ, **(extra_env or {})}
    paid = token is not None and token.route == "api"
    over = _overlay(env, paid, _setting(home) == "api")
    if token is not None:
        if paid:
            if token.account != CLAUDE or not booked(token, CLAUDE) or token.home != str(home):
                raise ProviderRefused("This call was not booked, so it may not use the API key.")
            if not over[keys.EXPORTED]:
                raise ProviderRefused(_NO_KEY)
        if why := payer.by_name(home, {**env, **over}, paid):
            raise ProviderRefused(why)
    return over


def booked(token: Token, account: str) -> bool:
    return token.account == account and _booked.get(token.id) is token


def take(token: Token, account: str) -> None:
    """One paid launch per token, even before settlement."""
    if not booked(token, account) or _booked.pop(token.id, None) is not token:
        raise CallFailed("This call was not booked.", environment=True)


def take_web(token: Token, account: str, instructions: str, prompt: str, *,
             endpoint: str | None = None) -> str:
    """Check the final web request before consuming its one-use token."""
    if account == "openrouter" and (not endpoint or not token.price or token.price.endpoint != endpoint):
        raise CallFailed("The serving company does not match the booking.")
    if len(instructions.encode()) + len(prompt.encode()) > token.size:
        raise CallFailed("The request exceeds its booking.")
    if keys.contains(instructions) or keys.contains(prompt):
        raise CallFailed("A held API key occurs in the request.")
    key = keys.get(keys.ACCOUNT[account])
    if not key or not booked(token, account):
        raise CallFailed("This call has no booking or API key.", environment=True)
    take(token, account)
    return key


def reserve(
    home: Path | str,
    job: str,
    model: str,
    size: int,
    now: datetime,
    *,
    by_hand: bool = False,
    account: str | None = None,
    endpoint: str | None = None,
    extra_env: Mapping[str, str] | None = None,
    deadline: float | None = None,
    finish_by: float | None = None,
) -> Token:
    """Book all possible requests. Size counts UTF-8 bytes, including the brief."""
    from .. import provider

    setting = _setting(home)
    if account is None:
        account = CLAUDE if setting == "api" and job in _API_JOBS else "plan"
    paid = account != "plan"
    if paid and (account not in LIMITS or not keys.get(keys.ACCOUNT[account])):
        raise CallFailed(_NO_KEY if account == CLAUDE else "The account has no API key.", environment=True, reason="no-key")
    if account in ("plan", CLAUDE):
        env = {**os.environ, **(extra_env or {})}
        final = {**env, **_overlay(env, paid, setting == "api")}
        why = payer.by_name(home, final, paid)
        if why is None:
            why = payer.check(home, provider.resolve_cli_choice(home).path, final, account, deadline=deadline)
            if why:
                raise CallFailed(why, environment=True, reason="payer-unknown" if paid else "would-bill")
        if why:
            raise CallFailed(why, environment=True, reason="would-bill")
    if not paid:
        return Token(_month(now), secrets.token_hex(8), "subscription", model, account, home=str(home), finish_by=finish_by)
    try:
        price, worst = booking.bound(account, model, size, now, endpoint)
    except ValueError:
        raise CallFailed(f"No price is known for the model {model} on {account}.", environment=True, reason="no-price") from None
    token = Token(_month(now), secrets.token_hex(8), "api", price.model, account, price, str(home), size, finish_by)
    try:
        with _changing(home, account, deadline) as data:
            if deadline is not None and time.monotonic() >= deadline:
                raise CallFailed("The time for starting the call ran out.", environment=True)
            row = _row(data, token.month)
            if why := _spent(home, row, by_hand=by_hand, more=worst, account=account):
                held = row.get("provider_limit") and not by_hand
                raise CallFailed(why, environment=True, reason="provider-limit" if held else "limit")
            if by_hand and row.get("provider_limit") and (run := usage.current()):
                with _manual_lock:
                    if account in run.retried_accounts:
                        raise CallFailed(_provider_spent(row["provider_limit"], account), environment=True, reason="provider-limit")
                    run.retried_accounts.add(account)
            row["open"][token.id] = worst
    except _UNREADABLE:
        raise CallFailed(
            _NO_RECORD if account == CLAUDE else f"Cannot read or save the {account} spending record.", environment=True, reason="record"
        ) from None
    _booked[token.id] = token
    return token


def _keep(row: dict, token: Token, now: datetime, reason: str) -> None:
    if token.id in row["open"]:
        row.setdefault("kept", {})[token.id] = {"at": now.astimezone(timezone.utc).isoformat(), "reason": reason}


def settle(
    home: Path | str,
    token: Token,
    usage: Mapping[str, Any] | None,
    now: datetime,
    *,
    reported_usd: float | None = None,
    reason: str = "incomplete-usage",
) -> float | None:
    """Only complete, consistent counts can replace a paid reservation."""
    _booked.pop(token.id, None)
    paid = token.route == "api"
    result = booking.settlement(token.account, token.model, token.price, paid, usage, reported_usd)
    if result is None:
        if paid:
            try:
                with _changing(home, token.account, token.finish_by) as data:
                    _keep(_row(data, token.month), token, now, reason)
            except _UNREADABLE:
                pass
        return None
    counts, usd = result
    try:
        with _changing(home, token.account, token.finish_by) as data:
            row = _row(data, token.month)
            if paid and (token.id in row.get("kept", {}) or row["open"].pop(token.id, None) is None):
                return None
            total = row[token.route]
            total["usd"] += usd
            total["calls"] = total.get("calls", 0) + 1
            short_write = "cache_write_30m" if token.account == "openai" else "cache_write_5m"
            for name, n in zip(("input", short_write, "cache_write_1h", "cache_read", "output"), counts):
                total[name] = total.get(name, 0) + n
    except _UNREADABLE:
        return None
    return usd


def release(home: Path | str, token: Token) -> float | None:
    """Only for a provably unsent or unbilled call."""
    _booked.pop(token.id, None)
    if token.route == "api":
        try:
            with _changing(home, token.account, token.finish_by) as data:
                row = _row(data, token.month)
                if token.id not in row.get("kept", {}):
                    row["open"].pop(token.id, None)
        except _UNREADABLE:
            return None
    return 0.0


def note_provider_limit(
    home: Path | str, token: Token, now: datetime, *, refund: bool = False, reason: str = "spend-without-status"
) -> str:
    """Stop the month of refusal even if the earlier booking has to stay."""
    _booked.pop(token.id, None)
    day = now.astimezone(timezone.utc).date().isoformat()
    try:
        with _changing(home, token.account, token.finish_by) as data:
            row = _row(data, token.month)
            if refund and token.id not in row.get("kept", {}):
                row["open"].pop(token.id, None)
            else:
                _keep(row, token, now, reason)
            _row(data, _month(now))["provider_limit"] = day
    except _UNREADABLE:
        return f"The provider refused the key on {day}. That could not be saved, so a later run may ask once more."
    return _provider_spent(day, token.account)


def forget_provider_limit(home: Path | str, account: str = CLAUDE) -> None:
    rests.clear(home, account=account)
    try:
        if any("provider_limit" in row for row in _read(_path(home, account)).values()):
            with _changing(home, account) as data:
                for row in data.values():
                    row.pop("provider_limit", None)
    except _UNREADABLE:
        pass


def finish(home: Path | str, token: Token, reply: Any, now: datetime) -> float | None:
    """A stream error after HTTP 200 is never an HTTP refusal."""
    refund = booking.refundable(token.account, reply.sent, reply.status)
    # OpenRouter can refuse a single oversized request or a shorter budget.
    # None of its limit sources establishes exhaustion for the whole month.
    if reply.reason == "no-money" and token.account != "openrouter":
        note_provider_limit(home, token, now, refund=refund, reason="provider-limit")
        return 0.0 if refund else None
    if refund:
        return release(home, token)
    return settle(
        home,
        token,
        reply.usage if not reply.reason else None,
        now,
        reported_usd=reply.reported_usd if token.account == "openrouter" else None,
        reason=reply.problem or reply.reason or "incomplete-usage",
    )
