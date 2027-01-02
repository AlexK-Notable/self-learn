"""Read-only account views. The doctor also refreshes Claude's saved payer answer."""

from __future__ import annotations

import json
import math
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ruamel.yaml import YAMLError

from model_routing import Denial
from model_routing.policy import rest_message, words_for

from .. import config, settings
from ..primitives import yamlio
from ..usage import db
from ..usage.context import ONE_TURN, STEPS
from . import approvals, destinations, keys, money, observe, payer, prices, proof, rests, route

LABELS = {money.CLAUDE: "Anthropic", "openai": "OpenAI", "plan": "Claude plan", "gemini": "Gemini",
          "codex": "ChatGPT", "agy": "Google", "openrouter": "OpenRouter"}


def month(home: Path, now: datetime, *, counts: bool = False) -> dict[str, dict[str, Any]]:
    key = money._month(now)
    result: dict[str, dict[str, Any]] = {}
    for account in LABELS:
        item = result[account] = dict(month=key, usd=0.0, limit=None, answered=0, went_on=0)
        if account in destinations.LOGINS:
            item["usd"] = None
            continue
        if account == "plan":
            continue
        item["limit"] = money._cap(home, account)
        path = money._path(home, account)
        try:
            data = money._read(path)
            row = money._row(data, key)
            item["usd"] = money._counted(row)
            item["provider_limit"] = row.get("provider_limit")
            item["kept"] = [v for v in row.get("kept", {}).values() if isinstance(v, dict)]
        except money._UNREADABLE:
            item["usd"] = None
        try:
            item["created"] = datetime.fromisoformat(path.with_suffix(".made").read_text(encoding="utf-8")).isoformat()
        except (OSError, ValueError):
            item["created"] = None
    if not db.path(home).exists():
        return result
    try:
        with closing(db.read_only(home)) as base:
            plan = base.execute(
                """SELECT sum(m.estimated_usd), count(distinct CASE WHEN m.estimated_usd IS NULL THEN c.id END)
                FROM calls c LEFT JOIN call_models m ON m.call_id=c.id WHERE c.payer='plan'
                AND c.started_at LIKE ? AND c.ending!='not-started'""",
                (key + "-%",),
            ).fetchone()
            result["plan"].update(usd=plan[0] if plan[1] else plan[0] or 0.0, missing=plan[1])
            if counts and base.execute("PRAGMA user_version").fetchone()[0] >= 2:
                for account, answered, onward in base.execute(
                    """
                    WITH sent AS (
                       SELECT request_id,account,max(result='answered') AS answered,max(seq) AS last_send
                       FROM call_routes WHERE at LIKE ? AND result!='skipped' GROUP BY request_id,account
                    ), requests AS (SELECT request_id,max(last_send) AS last FROM sent GROUP BY request_id)
                    SELECT account,sum(answered),sum(answered=0 AND last>last_send)
                    FROM sent JOIN requests USING(request_id) GROUP BY account
                """,
                    (key + "-%",),
                ):
                    if account in result:
                        result[account].update(answered=answered, went_on=onward)
    except sqlite3.Error:
        result["plan"]["usd"] = None
        for item in result.values():
            item.update(answered=None, went_on=None)
    return result


def estimate(account: str, item: dict[str, Any]) -> str:
    if account in destinations.LOGINS:
        return f"{LABELS[account]} subscription. No dollar estimate."
    dollars = "unknown" if item["usd"] is None else f"${item['usd']:.2f}"
    if account == "plan":
        missing = item.get("missing", 0)
        noun = "call" if missing == 1 else "calls"
        gap = f" ({missing} {noun} without a full estimate)" if missing else ""
        if item["usd"] is None:
            comparison = "The cost of plan calls at API prices is unknown"
        else:
            subject = "Priced plan calls" if missing else "Plan calls"
            comparison = f"{subject} would have cost about {dollars} at API prices"
        return f"{comparison}{gap}. This is only a comparison. No charge or limit is shown."
    return f"{LABELS[account]} estimate {dollars} of ${item['limit']:.2f}."


def presence(home: Path) -> dict[str, bool]:
    from .. import serve

    folder = money._host_cache(home)
    beat = serve.read_heartbeat(folder) or {}
    if beat.get("pid") != os.getpid() and serve.host_is_alive(folder):
        names = beat.get("keys")
        if not isinstance(names, dict):
            names = {keys.ANTHROPIC: beat.get("api_key")}
    else:
        names = keys.presence()
    return {account: names.get(name) is True for account, name in keys.ACCOUNT.items()}


def _settings(home: Path) -> tuple[list[str], list[approvals.Entry]]:
    bad: list[str] = []
    entries = []
    try:
        path = config.config_path(home)
        try:
            doc = yamlio.load_text(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            if path.is_symlink():
                raise
            return [], []
        if doc is None:
            return [], []
        if not isinstance(doc, dict):
            raise ValueError
        for name in (
            "accounts.order",
            "accounts.opened",
            "accounts.gemini_paid_project",
            "accounts.other_sign_in",
            "occasions.route",
            *money.LIMITS.values(),
        ):
            group, key = name.split(".")
            section = doc.get(group, {})
            if not isinstance(section, dict):
                bad.append(name)
                continue
            if key not in section:
                continue
            val = section[key]
            if name == "accounts.opened":
                try:
                    entries = approvals.opened(home, val)
                except (OSError, ValueError, RecursionError):
                    bad.append(name)
                continue
            if name in money.LIMITS.values():
                valid = isinstance(val, (int, float)) and not isinstance(val, bool) and 0 <= val < math.inf
            elif name == "accounts.order":
                valid = bool(settings.account_order(val))
            elif name == "occasions.route":
                valid = val in ("subscription", "auto", "api")
            else:
                valid = type(val) is bool
            if not valid:
                bad.append(name)
    except (YAMLError, ValueError, TypeError, OSError, RecursionError, OverflowError):
        bad.append("config.yaml")
    return bad, entries


def _model_setting(step: str) -> str:
    job, part = step.split(".")
    if job == "titles":
        return "title"
    if job == "summaries":
        return "summary"
    if job == "occasions":
        return "occasions"
    if part in (
        "read",
        "frame",
        "compare",
        "fit",
        "told",
        "sort",
        "retell",
        "findings-rows",
        "findings-text",
        "outcomes",
    ):
        return "user_reader"
    return "user_distiller"


def _routes(
    home: Path,
    rules: route.Policy,
    entries: list[approvals.Entry],
    funds: dict[str, dict[str, Any]],
    held: dict[str, str],
    now: datetime,
) -> tuple[dict[str, list[str]], dict[str, str]]:
    options: dict[str, list[str]] = {}
    reasons = dict(held)
    choices = {}
    for account in destinations.NEW:
        if account not in rules.order or account in held:
            continue
        if account == "openrouter":
            choice = destinations.broker(home, now)
        else:
            check = proof.proven(home, account)
            choice = check if isinstance(check, Denial) else check.binding
        if isinstance(choice, Denial):
            reasons[account] = choice.message
        else:
            choices[account] = choice
    models = {}
    cheapest: dict[str, float] = {}
    for step in sorted(ONE_TURN):
        task = _model_setting(step)
        if task not in models:
            models[task] = str(settings.resolve_setting(home, settings.by_name("models." + task))[0])
        model = models[task]
        tier = prices.tier(model)
        options[step] = []
        for account in rules.order:
            if account in held or account in destinations.NEW and account not in choices:
                continue
            if step.startswith("occasions.") and rules.occasions == "subscription" and account != "plan":
                reasons.setdefault(account, "The search stays on the plan.")
                continue
            chosen = model
            endpoint = None
            if account in choices:
                choice = choices[account]
                if not any(e[:4] == (step, tier, account, destinations.name(choice)) for e in entries):
                    reasons.setdefault(account, f"Run accounts trial for {account}:{destinations.name(choice)} "
                                                "and approve it in accounts.opened.")
                    continue
                chosen, endpoint = choice.model, choice.endpoint_tag
            elif account in ("openai", "gemini"):
                found = next((e.model for e in entries if e[:3] == (step, tier, account)), None)
                if not found:
                    reasons.setdefault(account, "No matching trial approval.")
                    continue
                chosen = found
            if rest := rests.active(home, account, chosen, now.timestamp()):
                reasons[account] = (rest_message(account, words_for(account, rest.reason), rest.until)
                                    if account in choices else "Resting.")
                continue
            if account in money.LIMITS:
                item = funds[account]
                try:
                    minimum = prices.worst(chosen, 0, now, endpoint)
                except ValueError:
                    reasons[account] = "No price."
                    continue
                if item["usd"] is None or item.get("provider_limit") or item["usd"] + minimum > item["limit"]:
                    reasons[step] = f"{account} — one call could cost ${minimum:.2f}."
                    minimum = cheapest[account] = min(cheapest.get(account, minimum), minimum)
                    reasons[account] = (
                        "Cannot read the spending record."
                        if item["usd"] is None
                        else "The provider stopped spending this month."
                        if item.get("provider_limit")
                        else f"Even one call could cost ${minimum:.2f}. Raise the limit only if you want to spend more."
                    )
                    continue
            options[step].append(account)
    return options, reasons


def now_line(home: Path) -> str:
    now = datetime.now(timezone.utc)
    funds = month(home, now)
    present = presence(home)
    rules = route.policy(home)
    _, entries = _settings(home)
    held = {a: "no key" for a, v in present.items() if not v}
    if not rules.google:
        held["gemini"] = "paid project not confirmed"
    options, _ = _routes(home, rules, entries, funds, held, now)
    order = ", ".join(options["occasions.read"]) or "none available"
    host_keys = ", ".join(LABELS[a] for a, has in present.items() if has) or "none"
    return " ".join(
        [
            f"Host keys — {host_keys}. Reader order with the current keys and limits — {order}. This month (UTC).",
            *(estimate(a, item) for a, item in funds.items()),
        ]
    )


def _age(seconds: int) -> str:
    if seconds < 3600:
        return f"{seconds} second" + ("" if seconds == 1 else "s")
    hours = seconds // 3600
    return f"{hours} hour" + ("" if hours == 1 else "s")


def _check(home: Path, account: str) -> tuple[str | None, str, bool, str]:
    from .. import provider

    paid = account == money.CLAUDE
    env = {**os.environ, **money._overlay(os.environ, paid, money._setting(home) == "api")}
    if paid and not env.get(keys.EXPORTED):
        # Only the host has the key. Its next send rechecks stale answers.
        env[keys.EXPORTED] = "present"
        row, age = payer.saved(home, env)
        if not row:
            return None, "The host has not reported its payer yet.", True, " (not yet confirmed)"
        reason, clear = payer._decision(row, env, account)
        if reason or not clear:
            got = ", ".join(f"{k}={row[k]}" for k in (*payer._FIELDS, "error") if k in row)
            return (
                None,
                f"The host’s saved answer {_age(age)} ago did not confirm the key ({got or 'unknown'}).",
                True,
                " (unconfirmed)",
            )
        return (
            None,
            f"The host’s saved answer confirmed the key {_age(age)} ago.",
            False,
            f" (last confirmed {_age(age)} ago)",
        )
    if reason := payer.by_name(home, env, paid):
        return reason, reason, True, ""
    else:
        reason = payer.check(home, provider.resolve_cli_choice(home).path, env, account, force=True, notify=False)
        row, _ = payer.saved(home, env)
        _, clear = payer._decision(row, env, account)
    if row.get("authMethod") == "none":
        reason = "Sign in to Claude Code."
    if not clear:
        got = ", ".join(f"{k}={row[k]}" for k in (*payer._FIELDS, "error") if k in row) or "no recognised fields"
        return reason, f"Could not confirm who pays ({got}). Check Claude Code sign-in.", True, ""
    return reason, reason or "Payer confirmed.", bool(reason), ""


def doctor_lines(home: Path) -> list[str]:
    """Keep warnings separate even if every other short job has the same route."""
    lines = []
    groups: dict[str, list[str]] = {}
    for verdict, name, detail in doctor_rows(home):
        if name in ONE_TURN:
            if verdict == "OK":
                groups.setdefault(detail, []).append(STEPS[name].words)
                continue
            name = STEPS[name].words
        lines.append(f"doctor: {verdict} {name} — {detail}")
    for order, jobs in groups.items():
        if len(jobs) == len(ONE_TURN):
            lines.append(f"doctor: OK Every short job would use: {order}")
        else:
            subject = "This job" if len(jobs) == 1 else "These jobs"
            lines.append(f"doctor: OK {subject} would use: {order} — {' '.join(jobs)}")
    return lines


def doctor_rows(home: Path) -> list[tuple[str, str, str]]:
    now = datetime.now(timezone.utc)
    funds = month(home, now)
    present = presence(home)
    rules = route.policy(home)
    bad, entries = _settings(home)
    rows = [
        ("WARN", name, "Invalid or unreadable setting or missing approval. Check it with config get.") for name in bad
    ]
    held = {a: f"The host has no {keys.ACCOUNT[a]}." for a, has in present.items() if not has}
    if not rules.google and present["gemini"]:
        held["gemini"] = "Confirm the paid project before using Google."
    payers = {}
    annotations = {}
    for account in ("plan", money.CLAUDE):
        if account not in held:
            reason, text, warn, annotations[account] = _check(home, account)
            payers[account] = (text, warn)
            if reason:
                held[account] = reason
    if warning_text := payer.warning(home):
        rows.append(("WARN", "payer", warning_text))
    options, reasons = _routes(home, rules, entries, funds, held, now)
    active = {account for order in options.values() for account in order}
    current = rests._read(rests._path(home))
    for account, item in funds.items():
        detail = []
        warning = False
        if account in money.LIMITS:
            detail.append("Host key present." if present[account] else "No host key.")
        if account in payers:
            text, warning = payers[account]
            detail.append(text)
        detail.append(estimate(account, item))
        if account in money.LIMITS:
            detail.append(f"Spending record since {item.get('created') or 'unknown'}.")
        elif account == "plan":
            detail.append("No monthly spending record for the plan.")
        if item.get("provider_limit"):
            detail.append(f"Spending stopped by provider on {item['provider_limit']}.")
        for kept in item.get("kept", []):
            detail.append(f"Booking kept on {kept.get('at')} ({kept.get('reason')}).")
        resting = [r for r in current if r.account == account and r.until > now.timestamp()]
        if resting and account in destinations.NEW:
            detail.extend(rest_message(account, words_for(account, r.reason), r.until) for r in resting)
            if account == "openrouter":
                detail.append("Use config set accounts.openrouter_monthly_usd with the agreed limit.")
        else:
            labels = [f"{r.model or 'account'} ({r.reason})" + route._when(r.until) for r in resting]
            detail.append("Resting — " + ", ".join(labels) + "." if labels else "No rest.")
        if account in ("openai", "gemini", *destinations.NEW):
            opened = [
                f"{STEPS[e.step].words} ({e.tier} on {e.model}, trial {e.run})" for e in entries if e.account == account
            ]
            detail.append("Opened — " + (", ".join(opened) or "none") + ".")
            for entry in entries:
                if entry.account == account:
                    try:
                        approvals.evidence(home, entry)
                    except settings.InvalidSettingValueError:
                        warning = True
                        detail.append(f"Trial {entry.run} has no matching answer on record. Check usage status.")
        if account not in rules.order:
            if account == "agy":
                detail.append("Closed. Google’s terms restrict this use. Read drivers/agy/README.md before "
                              "deciding whether to add agy to accounts.order.")
            else:
                detail.append(f"Closed. Add {account} to accounts.order." if account in destinations.NEW else "Outside the order.")
        elif account in active and account in destinations.NEW:
            detail.append("Can answer approved jobs provided the program version still matches the proof."
                          if account in destinations.LOGINS else "Can answer approved jobs now.")
        elif account not in active:
            warning = warning or present.get(account, True) or len(rules.order) == 1
            if account in money.LIMITS and not present[account] and item["usd"]:
                warning = True
                detail.append("This key was used this month. Calls go on to the next account if available.")
            if account in destinations.NEW:
                detail.insert(0, "Closed.")
            if reasons.get(account) not in detail:
                detail.append(reasons.get(account, "No available step."))
        rows.append(("WARN" if warning else "OK", account, keys.clean(" ".join(detail))))
    from .. import serve  # late: it is above this module

    folder = money._host_cache(home)
    working = serve.host_is_alive(folder) and bool((serve.read_heartbeat(folder) or {}).get("running"))
    well, text = observe.last_night(home, serve._work_date(home, now.timestamp()), working)
    rows.append(("OK" if well else "WARN", "share-out", text))
    names = {account: f"the {label} key" for account, label in LABELS.items()}
    names.update(codex="Codex on the ChatGPT login", agy="agy on the Google login")
    names["plan"] = "the plan login"
    for step in STEPS:
        if step not in options:
            continue
        order = options[step]
        detail = ", then ".join(names[a] + annotations.get(a, "") for a in order) or "No account can take this job."
        if not order and step in reasons:
            detail += " " + reasons[step]
        rows.append(("OK" if order else "WARN", step, detail))
    return rows
