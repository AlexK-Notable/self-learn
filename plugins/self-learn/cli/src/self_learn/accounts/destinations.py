"""Exact trial names for the three opt-in one-answer routes."""

from datetime import date, datetime, timezone
from pathlib import Path

import model_routing as mr
from model_routing.drivers.openrouter import DESTINATIONS
from model_routing.registry import ROUTES

from .. import settings
from . import money, prices

LOGINS = {"codex": "gpt-6.2-sol~medium", "agy": "gemini-4-neon-medium"}
NEW = (*LOGINS, "openrouter")


def valid(account: str, target: str) -> bool:
    if account in LOGINS:
        return target == LOGINS[account]
    if account == "openrouter":
        model, _, endpoint = target.partition("~")
        return (model, endpoint) in DESTINATIONS
    return account in ("openai", "gemini") and prices.price(target).account == account


def checked(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        day = date.fromisoformat(value)
        return day.isoformat() == value and day <= datetime.now(timezone.utc).date()
    except ValueError:
        return False


def binding(account: str, target: str) -> mr.Binding:
    model, _, extra = target.partition("~")
    return mr.Binding(route=account, driver=ROUTES[account], payer=account, pool=account, model=model,
                      payment="subscription" if account in LOGINS else "api",
                      endpoint_tag=extra if account == "openrouter" else None,
                      effort=model.rsplit("-", 1)[1] if account == "agy" else "medium")


def configured(home: Path, key: str) -> str:
    return str(settings.resolve_setting(home, settings.by_name("accounts." + key))[0])


def broker(home: Path, now: datetime) -> mr.Binding | mr.Denial:
    target = configured(home, "openrouter_destination")
    if not valid("openrouter", target):
        return mr.Denial(code="no-destination", message="set accounts.openrouter_destination to the model and company")
    if not checked(configured(home, "openrouter_account_checked")):
        return mr.Denial(code="unchecked", message="review the checklist and date accounts.openrouter_account_checked")
    if not money._cap(home, "openrouter"):
        return mr.Denial(code="limit", message="set accounts.openrouter_monthly_usd above zero to allow spending")
    choice = binding("openrouter", target)
    try:
        prices.price(choice.model, now, choice.endpoint_tag)
    except ValueError:
        return mr.Denial(code="no-price", message="check the price for this model at this company")
    return choice


def name(choice: mr.Binding) -> str:
    if choice.route == "openrouter":
        return f"{choice.model}~{choice.endpoint_tag}"
    if choice.route == "codex":
        return f"{choice.model}~{choice.effort}"
    return choice.model
