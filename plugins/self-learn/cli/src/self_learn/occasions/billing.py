"""Who pays for the nightly reader, and how much it may spend.

`occasions.route` sends the reader and the agent that re-checks its findings
either to the plan login or to an API key. The key is read from this
process's `SELF_LEARN_ANTHROPIC_API_KEY` and is never stored, logged or shown:
everything here says only whether there is one.

Real money rules the counting: a call's worst cost is booked before it starts
and replaced by the estimate when it ends, so whatever goes wrong the month's
total is too high, never too low.
"""

from __future__ import annotations

import json
import math
import os
import re
import secrets
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from .. import settings
from ..primitives import fsops, locks, names

__all__ = ["KEY_ENV", "child_env", "estimate", "forget_provider_limit", "give_key", "hold_key", "key_present",
           "note_provider_limit", "refusal", "refused_words", "reserve", "route", "sentence", "settle", "status"]

KEY_ENV = "SELF_LEARN_ANTHROPIC_API_KEY"
_CHILD_KEY = "ANTHROPIC_API_KEY"
CAP_SETTING = "occasions.api_monthly_usd"
#: The only jobs the key may pay for.
_API_JOBS = ("reader", "checker")

#: USD per million tokens: input, 5-minute cache write, 1-hour cache write,
#: cache read, output. The one price table; from
#: https://platform.claude.com/docs/en/about-claude/pricing, read 2026-12-24.
_PRICES = {
    "sonnet": (2.0, 2.5, 4.0, 0.10, 10.0),
    "opus": (4.0, 5.0, 8.0, 0.20, 20.0),
    "fable": (8.0, 10.0, 16.0, 0.20, 40.0),
    "haiku": (0.10, 0.125, 0.20, 0.01, 0.50),
}
_CURRENT = {"claude-sonnet-5-6": "sonnet", "claude-opus-5-6": "opus", "claude-fable-5-2": "fable",
            "claude-haiku-5-5": "haiku"}
#: Haiku 5.5 costs five times as much once a prompt is over 100,000 tokens.
_LONG_PROMPT = {"haiku": (100_000, 5)}

#: What a reservation assumes. A token per character (English is nearer four
#: characters to a token), Claude Code's own instructions, and ten times the
#: longest answer measured (5,942 tokens, 2026-12-24).
_OWN_PROMPT_TOKENS = 20_000
_OUTPUT_TOKENS = 60_000

_held: str | None = None


# ------------------------------------------------------------------ the key


def hold_key() -> None:
    """Take the key out of this process's environment and keep it in memory,
    so that nothing the process starts (git, a hook, a detached run) inherits
    it. Called as every command starts. A standard key beside it goes too:
    a detached run could no longer tell that it must be taken out."""
    global _held
    value = os.environ.pop(KEY_ENV, "").strip()
    if value:
        _held = value
        os.environ.pop(_CHILD_KEY, None)


def give_key(env: dict[str, str]) -> None:
    """Put the held key back for the host's restart of itself."""
    if _held:
        env[KEY_ENV] = _held


def _key() -> str | None:
    return _held or os.environ.get(KEY_ENV, "").strip() or None


def key_present() -> bool:
    return _key() is not None


def _setting(home: Path | str) -> str:
    return cast(str, settings.resolve_setting(home, settings.by_name("occasions.route"))[0])


def route(home: Path | str, job: str | None) -> str:
    return _setting(home) if job in _API_JOBS else "subscription"


def child_env(home: Path | str, job: str | None = None) -> dict[str, str]:
    """The variables to lay over this process's environment for one agent, so
    that only the reader and its re-checker are ever paid for by the key.
    Claude Code treats an empty key as none and uses its login (2.1.358,
    measured 2026-12-24)."""
    env = {KEY_ENV: ""} if KEY_ENV in os.environ else {}
    if route(home, job) == "api":
        key = _key()
        if key is None:
            from ..provider import ProviderRefused

            # Without this the agent would quietly run on the plan login.
            raise ProviderRefused(_NO_KEY)
        return {**env, _CHILD_KEY: key, "ANTHROPIC_AUTH_TOKEN": "", "CLAUDE_CODE_OAUTH_TOKEN": ""}
    # With no key of ours and no API route nothing is taken out: a person who
    # signs in to Claude Code with an exported ANTHROPIC_API_KEY keeps working.
    if _CHILD_KEY in os.environ and (key_present() or _setting(home) == "api"):
        env[_CHILD_KEY] = ""
    return env


# ---------------------------------------------------------------- the prices


def _family(model: str) -> str | None:
    name = re.sub(r"\[[^\]]*\]$|-\d{8}$", "", model.strip().lower())
    return name if name in _PRICES else _CURRENT.get(name)


def _rates(model: str, prompt_tokens: int) -> tuple[float, ...]:
    family = _family(model)
    if family is None:
        raise ValueError(f"no price is known for the model {model}")
    over, times = _LONG_PROMPT.get(family, (math.inf, 1))
    return tuple(rate * (times if prompt_tokens > over else 1) for rate in _PRICES[family])


def _tokens(usage: Mapping[str, Any]) -> tuple[int, ...]:
    """The five priced counts. A cache write whose length is not given is
    taken as an hour's, the dearer one."""
    def count(source: Mapping[str, Any], key: str, default: object = None) -> int:
        n = source.get(key, default)
        if type(n) is not int or n < 0:
            raise ValueError(f"the usage has no {key}")
        return n

    split = usage.get("cache_creation")
    five = count(split, "ephemeral_5m_input_tokens", 0) if isinstance(split, Mapping) else 0
    written = count(usage, "cache_creation_input_tokens", 0)
    five = min(five, written)
    return (count(usage, "input_tokens"), five, written - five,
            count(usage, "cache_read_input_tokens", 0), count(usage, "output_tokens"))


def estimate(model: str, usage: Mapping[str, Any]) -> float:
    """Dollars for one call's usage, as the API reports it."""
    tokens = _tokens(usage)
    return sum(n * rate for n, rate in zip(tokens, _rates(model, sum(tokens[:4])))) / 1_000_000


# ---------------------------------------------------------------- the record


@dataclass(frozen=True)
class Token:
    """One started call. Opaque to the caller."""

    month: str
    id: str
    route: str
    model: str


def _month(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m")


def _host_cache(home: Path | str) -> Path:
    return names.home_cache_for(names.cache_root(), Path(home))


def _path(home: Path | str) -> Path:
    # As `store.cache_dir`, which every session would be slowed by importing.
    return _host_cache(home) / "occasions" / "api-spend.json"


def _amount(value: object) -> bool:
    return type(value) in (int, float) and 0 <= cast(float, value) < 1e9


def _read(path: Path) -> dict[str, Any]:
    """Every month on file. Anything unreadable raises: it is never zero."""
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        # The lock file holds a byte once a record has been written.
        lock = path.with_suffix(".lock")
        if path.is_symlink() or (lock.exists() and lock.stat().st_size):
            raise ValueError("the record is missing") from None
        return {}
    if not isinstance(data, dict):
        raise ValueError("not a record")
    for month, row in data.items():
        if (not re.fullmatch(r"\d{4}-\d{2}", month) or not isinstance(row, dict)
                or not isinstance(row.get("open"), dict) or not all(map(_amount, row["open"].values()))
                or not all(isinstance(row.get(r), dict) and _amount(row[r].get("usd"))
                           for r in ("api", "subscription"))):
            raise ValueError("not a record")
    return data


def _row(data: dict[str, Any], month: str) -> dict[str, Any]:
    return data.setdefault(month, {"api": {"usd": 0.0}, "subscription": {"usd": 0.0}, "open": {}})


def _counted(row: Mapping[str, Any]) -> float:
    return row["api"]["usd"] + sum(row["open"].values())


@contextmanager
def _changing(home: Path | str):
    """The record, locked, and written back when the block ends well."""
    path = _path(home)
    fsops.ensure_private_parent(path.parent)
    lock = path.with_suffix(".lock")
    with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=10):
        data = _read(path)
        yield data
        fsops.private_write(path, json.dumps(data))
        fh.write(b"1")


_UNREADABLE = (OSError, ValueError, RecursionError)


def reserve(home: Path | str, job: str, model: str, chars: int, now: datetime, *, by_hand: bool = False) -> Token:
    """Book the most one call may cost, before it starts. *chars* is
    everything sent to the model. Raises :class:`CallFailed` with a plain
    sentence when it may not start, on either route."""
    from ..portrait.call import CallFailed

    token = Token(_month(now), secrets.token_hex(8), route(home, job), model)
    why = refusal(home, job, now, by_hand=by_hand)
    if token.route == "api" and why is None and (why := _no_price(model)) is None:
        prompt = chars + _OWN_PROMPT_TOKENS
        rates = _rates(model, prompt)
        worst = (prompt * max(rates[:4]) + _OUTPUT_TOKENS * rates[4]) / 1_000_000
        try:
            with _changing(home) as data:
                row = _row(data, token.month)
                # Checked again under the lock: another call may have booked,
                # or been refused by Anthropic, since the check above.
                why = _spent(home, row, by_hand=by_hand, more=worst)
                if why is None:
                    row["open"][token.id] = worst
        except _UNREADABLE:
            why = _NO_RECORD
    if why is not None:
        raise CallFailed(why, environment=True)
    return token


def settle(home: Path | str, token: Token, usage: Mapping[str, Any] | None, now: datetime, *,
           reported_usd: float | None = None) -> float | None:
    """Replace a call's reservation by its estimated cost and return that.
    *reported_usd* is what Claude Code says the call cost; the larger of the
    two counts, since it includes any other model Claude Code used. With no
    usage, or when the record cannot be written, the reservation stays."""
    del now  # a call belongs to the month it started in
    if usage is None:
        return None
    try:
        counts = _tokens(usage)
        try:
            usd = estimate(token.model, usage)
        except ValueError:  # an unpriced model, which only the plan login may run
            usd = 0.0
        if _amount(reported_usd):
            usd = max(usd, cast(float, reported_usd))
        with _changing(home) as data:
            row = _row(data, token.month)
            if token.route == "api" and row["open"].pop(token.id, None) is None:
                return None  # already settled
            total = row[token.route]
            total["usd"] += usd
            total["calls"] = total.get("calls", 0) + 1
            for name, n in zip(("input", "cache_write_5m", "cache_write_1h", "cache_read", "output"), counts):
                total[name] = total.get(name, 0) + n
    except _UNREADABLE:
        return None
    return usd


def note_provider_limit(home: Path | str, now: datetime) -> str:
    """Anthropic refused the key because its limit is reached or its credit
    is gone: no more calls this month. Returns the sentence that says so."""
    day = now.astimezone(timezone.utc).date().isoformat()
    try:
        with _changing(home) as data:
            _row(data, _month(now))["provider_limit"] = day
    except _UNREADABLE:
        pass  # an unreadable record stops the calls too
    return _provider_spent(day)


def forget_provider_limit(home: Path | str) -> None:
    """A person set the monthly limit again, so the key may be tried again."""
    try:
        if any("provider_limit" in row for row in _read(_path(home)).values()):
            with _changing(home) as data:
                for row in data.values():
                    row.pop("provider_limit", None)
    except _UNREADABLE:
        pass


# --------------------------------------------------------- why it may not run

_NO_KEY = (f"The nightly reader is set to pay with an API key, but {KEY_ENV} is not set for self-learn's "
           "background service. Set it there and restart the service, or set occasions.route to subscription.")
_NO_RECORD = ("Cannot read this month's record of API spending, so nothing may be spent. Check the real spending in "
              "the Claude Console; to start counting from zero, delete api-spend.json and api-spend.lock in the "
              "occasions folder of self-learn's cache.")


def _provider_spent(day: str) -> str:
    return (f"Anthropic refused the API key on {day}: its monthly limit is reached or its credit is gone. The reader "
            "waits for the next month (UTC). To try sooner, raise the limit or add credit in the Claude Console, then "
            f"set {CAP_SETTING} again.")


def refused_words(detail: str) -> str:
    """The sentence for a refusal nobody has described: what Anthropic said,
    short, and with nothing of a key in it."""
    from ..scan import redact

    said = " ".join(detail.split())
    if key := _key():
        said = said.replace(key, "[key]")
    said = redact(re.sub(r"\bsk-\S+", "[key]", said))[0]
    return ("Anthropic refused a call on the API key, so this run stops here. It said: "
            + (said[:297] + "..." if len(said) > 300 else said or "nothing"))


def _no_price(model: str) -> str | None:
    if _family(model) is not None:
        return None
    return f"No price is known for the model {model}, so it may not run on the API key. Use " + ", ".join(_PRICES) + "."


def _cap(home: Path | str) -> float:
    return settings.resolve_float(home, CAP_SETTING)


def _spent(home: Path | str, row: Mapping[str, Any], *, by_hand: bool = False, more: float = 0.0) -> str | None:
    cap, counted = _cap(home), _counted(row)
    if cap == 0:
        return f"{CAP_SETTING} is 0 or cannot be read, so nothing may be spent on the API key."
    if row.get("provider_limit") and not by_hand:
        return _provider_spent(row["provider_limit"])
    if counted >= cap:
        return (f"This month's limit for the API key is reached: about ${counted:.2f} of ${cap:.2f}. The reader waits "
                f"for the next month (UTC), or until {CAP_SETTING} is raised.")
    if counted + more > cap:
        return (f"This month's limit for the API key is nearly reached: about ${counted:.2f} of ${cap:.2f}, and one more "
                f"call could cost ${more:.2f}. The reader waits for the next month (UTC), or until {CAP_SETTING} is raised.")
    return None


def _elsewhere(home: Path | str, env: Mapping[str, str]) -> str | None:
    """Why these calls would not go straight to Anthropic."""
    from .. import ask, provider

    clouds = {**env, _CHILD_KEY: "", "ANTHROPIC_AUTH_TOKEN": ""}  # whose key it is comes later
    if (ask.billing_route(clouds, provider=provider.resolve(home, "ask").provider)
            or env.get("CLAUDE_CODE_USE_FOUNDRY", "").strip().lower() not in ask._FALSE_VALUES):  # noqa: SLF001
        return ("Finding when lessons applied cannot use Amazon Bedrock, Google Vertex AI or Microsoft Foundry, and "
                "one of them is switched on.")
    if env.get("ANTHROPIC_BASE_URL"):
        return "Finding when lessons applied needs a direct connection to Anthropic, and ANTHROPIC_BASE_URL is set."
    return None


def _refusal(home: Path | str, job: str, now: datetime, *, env: Mapping[str, str], present: bool,
             by_hand: bool = False) -> str | None:
    """*env* is the environment of the process that would make the call."""
    if why := _elsewhere(home, env):
        return why
    if route(home, job) != "api":
        from .. import ask

        # As the seam leaves it: with a key of ours, an exported one is taken out.
        left = {**env, _CHILD_KEY: ""} if present or _setting(home) == "api" else env
        why = ask.billing_route(left)
        return f"These calls are set to use the plan login, but {why}." if why else None
    if not present:
        return _NO_KEY
    why = _no_price(cast(str, settings.resolve_setting(home, settings.by_name("models.occasions"))[0]))
    if why:
        return why
    try:
        return _spent(home, _row(_read(_path(home)), _month(now)), by_hand=by_hand)
    except _UNREADABLE:
        return _NO_RECORD


def refusal(home: Path | str, job: str, now: datetime, *, by_hand: bool = False) -> str | None:
    """Why no call of *job* may start now, or None. A run started by hand
    may try a key Anthropic refused earlier this month."""
    return _refusal(home, job, now, env=os.environ, present=key_present(), by_hand=by_hand)


# ------------------------------------------------------------- what is shown


def _reader_process(home: Path | str) -> tuple[Mapping[str, str], bool]:
    """The environment of the process that runs the reader, as far as this one
    can tell, and whether it has the key. The host says in its heartbeat that
    it has one; with no host running, this process answers."""
    from .. import serve

    folder = _host_cache(home)
    beat = serve.read_heartbeat(folder) or {}
    if beat.get("pid") == os.getpid() or not serve.host_is_alive(folder):
        return os.environ, key_present()
    return {}, beat.get("api_key") is True


def status(home: Path | str, now: datetime) -> dict[str, Any]:
    """The reader's route and this month's estimate, for a person."""
    env, present = _reader_process(home)
    try:
        usd: float | None = _counted(_row(_read(_path(home)), _month(now)))
    except _UNREADABLE:
        usd = None
    why = _refusal(home, "reader", now, env=env, present=present)
    return {"route": route(home, "reader"), "key_present": present, "month": _month(now), "usd": usd,
            "cap": _cap(home), "stopped": why is not None, "why": why}


def sentence(home: Path | str, now: datetime) -> str:
    """:func:`status` in plain words."""
    now_ = status(home, now)
    if now_["route"] == "api":
        spent = "an unknown amount" if now_["usd"] is None else f"about ${now_['usd']:.2f}"
        text = (f"In use: the API key. Key present: {'yes' if now_['key_present'] else 'no'}. "
                f"Spent this month: {spent} of ${now_['cap']:.2f}.")
    else:
        text = "In use: the plan login."
        if now_["usd"]:
            text += f" The API key was used earlier this month: about ${now_['usd']:.2f} of ${now_['cap']:.2f}."
    return f"{text} {now_['why']}" if now_["why"] else text
