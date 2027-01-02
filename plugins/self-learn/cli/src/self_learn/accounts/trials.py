"""Replay private exchanges on exactly one named model. Never publish an answer."""

from __future__ import annotations

import argparse
import sys
import signal
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .. import grants, settings, usage
from ..reader_prompt import PIECE, PLACED, PROJECT, READER_OPENING, STILL_OPEN
from ..usage.context import ONE_TURN
from . import additions, destinations, exchanges, keys, route
from .errors import CallFailed


def parser(sub: Any) -> None:
    accounts = sub.add_parser("accounts", help="try a short job on another model")
    verbs = accounts.add_subparsers(dest="accounts_command", required=True)
    prove = verbs.add_parser("prove", allow_abbrev=False, help="use subscription allowance for four invented checks")
    prove.add_argument("account", choices=tuple(destinations.LOGINS))
    prove.add_argument("--note", help="reason for these launches (required for agents)")
    trial = verbs.add_parser(
        "trial", allow_abbrev=False, help="use credit or subscription allowance to try one model on kept exchanges"
    )
    trial.add_argument("step", choices=sorted(ONE_TURN))
    trial.add_argument("--on", required=True, metavar="ACCOUNT:MODEL",
                       help="include the serving company for OpenRouter (model~company) or effort for "
                            "Codex (gpt-6.2-sol~medium). For agy use gemini-4-neon-medium.")
    source = trial.add_mutually_exclusive_group()
    source.add_argument("--count", type=int, default=5, help="newest exchanges to try (default 5, maximum 30)")
    source.add_argument("--file", type=Path, help="one JSON exchange or a list of up to 30")
    trial.add_argument("--max-usd", help="maximum dollars to spend across all tries (required for agents on keys)")
    trial.add_argument("--note", help="reason for this trial (required for agents)")


def summary(answers: int, failures: Counter[str]) -> str:
    reasons = ", ".join(f"{n} {reason}" for reason, n in sorted(failures.items()))
    return f"{answers} answered, {sum(failures.values())} failed" + (f" ({reasons})" if reasons else "")


@dataclass
class _Stop:
    code: int = 0
    calling: bool = False

    def receive(self, signum, frame):
        # Unwind a blocking send now. Let a comparison or run record finish writing.
        if not self.code:
            self.code = 128 + signum
            if self.calling:
                raise KeyboardInterrupt(signum)


@contextmanager
def _interruptible():
    stop = _Stop()
    saved = {}
    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                saved[sig] = signal.signal(sig, stop.receive)
        yield stop
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)


def _prefixes(step: str, samples: list[dict]) -> list[str | None]:
    """Trials run serially. Compare exactly what OpenAI would see, including
    the account's addition and the choice of reply format. Old samples have
    no separate field for the project list, so stop at the first variable
    section of a reader prompt we recognise."""
    groups = []
    for sample in samples:
        instructions = additions.told(step, "openai", sample["instructions"])
        prompt = sample["prompt"]
        project = ""
        if step == "occasions.read" and prompt.startswith(READER_OPENING):
            opening, boundary, _ = prompt.partition("\n\n" + PIECE)
            opening = opening.partition("\n\n" + PLACED)[0].partition("\n\n" + STILL_OPEN)[0]
            if boundary and "\n" + PROJECT in opening:
                project = opening
        groups.append(((instructions, sample["options"]["wants_json"]), project))
    common = Counter(key for key, _ in groups)
    projects = Counter(groups)
    prefixes = []
    for key, project in groups:
        prefix = project if projects[key, project] > 1 else ""
        # Even one token per byte would fall short of the provider minimum.
        enough = len(key[0].encode()) + len(prefix.encode()) >= 1024
        prefixes.append(prefix if common[key] > 1 and enough else None)
    return prefixes


def run(home: Path, args: argparse.Namespace) -> int:
    if args.accounts_command == "prove":
        from . import proof
        return proof.run(home, args.account, args.note)
    account, _, model = args.on.partition(":")
    login = account in destinations.LOGINS
    try:
        if not destinations.valid(account, model):
            raise ValueError
        maximum = Decimal(args.max_usd) if args.max_usd is not None else None
        if maximum is not None and (not maximum.is_finite() or maximum < 0):
            raise ValueError
        if not 1 <= args.count <= exchanges.KEEP:
            raise ValueError
    except (ValueError, InvalidOperation):
        print(
            "Choose a supported destination, 1 to 30 exchanges and a finite nonnegative dollar limit for keys.",
            file=sys.stderr,
        )
        return 64
    if settings.agent_caller() and not login and maximum is None:
        print("An agent must give the agreed limit with --max-usd.", file=sys.stderr)
        return 64
    try:
        note = grants.clean_note(args.note, "accounts trial")
        authority = grants.authorize(home, "accounts trial", note=note)
        if settings.agent_caller() and (not note or not authority or authority.kind != "grant"):
            raise grants.GrantError("An agent needs a standing grant and --note for a trial.")
    except grants.GrantError as exc:
        print(keys.clean(str(exc)), file=sys.stderr)
        return exc.exit_code
    try:
        exchanges.prune(home)
        samples = exchanges.select(home, args.step, args.count, args.file)
    except (OSError, ValueError, RecursionError, OverflowError):
        print(
            "No usable batch. Check the step, exchange format, and whether the text contains a secret.", file=sys.stderr
        )
        return 1
    trial = route.Trial(account, model, maximum)
    failures: Counter[str] = Counter()
    results: list[dict[str, Any]] = []
    report = dict(account=account, model=model, step=args.step, note=note, maximum=args.max_usd, exchanges=results)
    with _interruptible() as stop, usage.run("trials", home=home) as run:
        path = None
        prefixes = _prefixes(args.step, samples) if account == "openai" else [None] * len(samples)
        for sample, prefix in zip(samples, prefixes, strict=True):
            tag = usage.Tag(args.step)
            options = sample["options"]
            req = route.Ask(
                args.step,
                sample["instructions"],
                sample["prompt"],
                {"small": "haiku", "standard": "sonnet", "strong": "opus"}[sample["tier"]],
                options["timeout"],
                tag.request,
                "trials",
                tag,
                wants_json=options["wants_json"],
                trial=trial,
                cache_prefix=prefix,
                by_hand=True,
            )
            own, added = additions.parts(args.step, account, sample["instructions"])
            result = dict(sample, request=tag.request, instructions=own)
            trial.posted = False
            try:
                stop.calling = True
                if stop.code:
                    break
                reply = route.answer(home, req)
                result.update(reply=reply.text, model=None if login else reply.model, sends=reply.sends)
                if login:
                    result["usage"] = reply.usage
            except CallFailed as exc:
                result.update(failure=exc.reason or "unknown", why=str(exc), sends=exc.sends)
            except KeyboardInterrupt as exc:
                stop.code = stop.code or 130
                result.update(failure="interrupted", sends=getattr(exc, "sends", 0))
            finally:
                stop.calling = False
            results.append(result)
            if trial.posted:
                result["addition"] = added
            if "failure" in result:
                failures[result["failure"]] += 1
            try:
                data = dict(report, spent=str(trial.spent), held=str(trial.held), over_booking=trial.over_booking, interrupted=bool(stop.code))
                if login:
                    data.update(spent=None, held=None, maximum=None)
                path = exchanges.save(home, run.id, data)
                if stop.code and not data["interrupted"]:
                    exchanges.save(home, run.id, dict(data, interrupted=True))
            except (OSError, ValueError):
                print("Could not save the trial comparison. Stopped before another call.", file=sys.stderr)
                run.status = "failed"
                return stop.code or 1
            if trial.stopped or stop.code:
                break
        print(f"Trial {run.id} on {account}:{model}. " + summary(len(results) - sum(failures.values()), failures) + ".")
        if not login:
            print(f"The calls cost ${trial.spent:.4f}.")
        if trial.held:
            print(f"Another ${trial.held:.4f} counts for calls whose cost is not known, at the most they could have cost.")
        if trial.over_booking:
            print("Stopped because a call cost more than the most it should have cost, so --max-usd cannot be relied on.")
        elif trial.stopped:
            print("Stopped because the next call could have taken the cost past --max-usd.")
        if path:
            print(f"Compare the answers in {path}")
        if stop.code:
            run.raised = "KeyboardInterrupt"
            print("Trial cut short. The comparison includes the answers received so far.")
            return stop.code
        bad = bool(failures) or trial.over_booking
        run.status = "failed" if bad else "ok"
        return int(bad)
