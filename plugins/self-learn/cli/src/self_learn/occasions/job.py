"""The run that finds when lessons applied: apply what an earlier run left,
cut the new work, read it, search for the quiet lessons once a week, look again
at what went badly, and record the rest.

Each part saves what it finished, and one that fails never stops the others.
It runs after the night's mine, whose sweep says what each agent had been
shown, and before the steward, which acts on what is found here.
"""

from __future__ import annotations

import json
import sys
import time
import traceback
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import intents, miner, settings, skill_loads, usage
from ..primitives import chrono, fsops, locks
from ..accounts import money
from . import checker, land, pieces, questions, reader, search, shortlist, spend, states, store as storing
from .store import Store, cache_dir

RUNS_KEPT = 60


class Busy(Exception):
    pass


def _on(home: Path, name: str) -> bool:
    return bool(settings.resolve_setting(home, settings.by_name(name))[0])


def _state(home: Path) -> dict[str, Any]:
    try:
        found = json.loads((cache_dir(home) / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _note(home: Path, **changes: str) -> None:
    folder = cache_dir(home)
    fsops.ensure_private_parent(folder)
    fsops.private_write(folder / "state.json", json.dumps({**_state(home), **changes}))


def _alone(home: Path):
    folder = cache_dir(home)
    fsops.ensure_private_parent(folder)
    return locks.repo_section(folder / "job.lock", 0, "another look at finished work", timeout_error=Busy)


def _utc(now: float) -> datetime:
    return datetime.fromtimestamp(now, timezone.utc)


def _sweep(home: Path) -> None:
    """Bring the record of what each agent was shown up to the work just cut,
    under the miner's lock. A mine that is running has done it itself."""
    path = miner.miner_dir() / "miner.lock"
    with locks.open_lock(path, purpose="append") as fh:
        try:
            lease = locks.acquire(fh.fileno(), path=path, wait=0)
        except BlockingIOError:
            return
        with lease:
            skill_loads.nightly(home, log=miner.log)


def _search_is_due(home: Path, store: Store, now: datetime) -> bool:
    return _on(home, "occasions.search_enabled") and bool(search.is_due(home, store, now))


def _night(home: Path, now: float) -> str | None:
    """The day whose run may be made at *now*: that of the newest time the
    mine was due, once that mine has finished. When it never does, the
    steward's own wait ends it, so that no day is lost."""
    from .. import attention, serve  # serve runs this job

    target = serve._mine_target_today(attention.cache_dir(home), now, home)
    if now < target:
        target = serve._day_target(now, -1, home)
    mined = serve._mine_finished_epoch()
    if (mined is None or mined < target) and now < target + serve.STEWARD_MINE_GRACE_SECS:
        return None
    return _day(target)


def _day(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(at))


def is_due(home: Path, now: float) -> bool:
    """Once for each night: always while the reader is on, else only when the
    weekly search is due or something found earlier is still open."""
    reading = _on(home, "occasions.reader_enabled")
    if not reading and not _on(home, "occasions.search_enabled"):
        return False
    night, state = _night(home, now), _state(home)

    def taken(key: str) -> bool:
        # A day still to come was written by a clock that was wrong.
        return isinstance(day := state.get(key), str) and str(night) <= day <= _day(now)

    if (night is None or taken("day") or not reading and taken("asked") or not miner.transcripts_root(home).is_dir()
            or intents.classify_status(home).stopped):
        return False
    try:
        with _alone(home):  # a run by hand is going on: ask again later
            if reading:
                return True
            with Store.open(home) as store:
                due = bool(store.answers(landed=False) or store.occasions(status=["needs-check", "ready"])
                           or _search_is_due(home, store, _utc(now)))
            if not due:
                _note(home, asked=night)
            return due
    except Busy:
        return False


@usage.as_run("occasions")
def run(home: Path, now: float | None = None, *, only: str | None = None, calls: int | None = None,
        slot: float | None = None) -> dict[str, Any]:
    """One run. *only* (``read`` or ``search``) is a person asking for that
    part now, whether or not it is switched on; *calls* then limits it, and
    the second look as well. *slot* is when a night's run was found due."""
    now = time.time() if now is None else now
    at, by_hand = _utc(now), only is not None
    with _alone(home):
        if not by_hand and (night := _night(home, now if slot is None else slot)):
            _note(home, day=night)
        done: dict[str, Any] = {"at": chrono.now_iso(at), "by_hand": by_hand, "errors": []}

        def part(name: str, step: Callable[[], Any]) -> Any:
            done[name] = None
            try:
                done[name] = step()
            except Exception as exc:  # noqa: BLE001 -- one part's trouble never holds back the others
                # Its message and its source line can quote a session, so only
                # its kind and its place are kept.
                message = f"{_PARTS[name]} stopped on an error ({type(exc).__name__})."
                if name in ("questions", "cleared"):
                    done.setdefault("warnings", []).append(message)
                else:
                    done["errors"].append(message)
                last = traceback.extract_tb(exc.__traceback__)[-1]
                print(f"{type(exc).__name__} at {Path(last.filename).name}:{last.lineno}", file=sys.stderr)
            return done[name]

        def weekly(store: Store) -> dict[str, Any] | None:
            return search.run(home, store, at, calls, by_hand) if by_hand or _search_is_due(home, store, at) else None

        def parts() -> None:
            with Store.open(home) as store:
                def before_read(lessons, batches):
                    report = {}
                    try:
                        lists = shortlist.prepare(home, store, lessons, batches, report, command, keep)
                        lists.setup = done["setup"]
                        return lists
                    except Exception:  # The optional program must never prevent a reading.
                        report["error"] = "the rankings could not be prepared"
                        return shortlist.Lists(default=report["error"])
                    finally:
                        if report:
                            done["shortlist"] = report

                if failed := part("cleared", lambda: shortlist.prune(home)):
                    done.setdefault("warnings", []).append(f"Could not clear {_n(failed, 'ranking folder')}.")
                left = {"left_reading": reader, "left_search": search, "left_checks": checker}
                for name, module in left.items():
                    part(name, lambda module=module: module.finish(home, store, at))
                part("cut", lambda: pieces.refresh(home, store, at))
                part("shown", lambda: _sweep(home))
                part("ranked", lambda: reader.rank(home, store, at))
                if only == "read" or not by_hand and _on(home, "occasions.reader_enabled"):
                    if not by_hand:
                        command = shortlist.command(home)
                        keep = settings.resolve_int(home, "occasions.shortlist_keep")
                        share = settings.resolve_int(home, "occasions.shortlist_hold_back")
                        done["setup"] = shortlist.setup(command, keep, share)
                        part("questions", lambda: questions.run(home, store))
                    part("reader", lambda: reader.run(home, store, at, calls, by_hand, None if by_hand else before_read))
                if only != "read":
                    part("search", lambda: weekly(store))
                part("checker", lambda: checker.run(home, store, at, calls, by_hand))
                part("landed", lambda: land.run(home, store, at))
                part("pruned", lambda: store.prune(at))
                part("waiting", lambda: len(store.pieces(states=["new", "waiting", "failed"])))

        part("store", parts)
        if not by_hand and "reader" in done:
            done["comparison"] = storing.comparison(home, at)
        done["said"] = _say(done)
        done.update(_ending(done))
        done["finished_at"] = chrono.now_iso()
        _keep(home, done)
        return done


#: Each part as a sentence about its failure names it.
_PARTS = {"cleared": "Clearing old lesson rankings", "cut": "Splitting up the new work", "shown": "Noting what each agent was shown",
          "left_reading": "Finishing an earlier reading", "left_search": "Finishing an earlier search",
          "left_checks": "Finishing an earlier check", "store": "The run", "ranked": "Choosing what to read",
          "questions": "Writing lesson questions", "reader": "The reading",
          "search": "The weekly search", "checker": "Checking what went wrong",
          "landed": "Recording what was found", "pruned": "Clearing out old work", "waiting": "Counting what is left"}


def _n(count: int, thing: str) -> str:
    return f"{count} {thing}" + ("" if count == 1 else "s")


def _say(done: dict[str, Any], *, history: bool | None = None) -> list[str]:
    """In status, show the current comparison only once, above the history."""
    show = (shortlist.visible(bool((done.get("setup") or {}).get("command_hash")), done.get("comparison"))
            if history is None else history)
    out = []
    left = [row for name in ("left_reading", "left_search", "left_checks") if (row := done.get(name))]
    if found := sum(row["found"] for row in left):
        out.append(f"Finished what an earlier run had left: {_n(found, 'possible moment')}.")
    if aside := sum(row["set_aside"] for row in left):
        out.append(f"{_n(aside, 'saved answer')} could not be used and {'was' if aside == 1 else 'were'} set aside.")
    asked = done.get("questions") if show else None
    if asked and (asked["written"] or asked["left"] or asked.get("set_aside")):
        out.append(f"Wrote {_n(asked['written'], 'lesson question')} for the short list. {asked['left']} still to write.")
        if aside := asked.get("set_aside"):
            out.append(f"Kept {_n(aside, 'lesson')} open after three unusable questions. A wording change starts another try.")
        if asked["stopped"]:
            out.append(f"Writing questions stopped early. {asked['stopped']}")
    if (read := done.get("reader")) is not None:
        out.append(f"Read {_n(read['read'], 'piece')} of work in {_n(read['calls'], 'call')} "
                   f"and reported {_n(read['found'], 'possible moment')}.")
        if read["stopped"]:
            out.append(f"The reading stopped early. {read['stopped']}")
        if show and "lists" in read:
            out.extend(shortlist.tonight(read))
    if show and done.get("shortlist"):
        out.append(shortlist.program(done["shortlist"]))
    if (search := done.get("search")) is not None:
        out.append(f"Searched for {_n(search['searched'], 'lesson')} not seen to come up lately and reported "
                   f"{_n(search['found'], 'possible moment')}.")
        if search["stopped"]:
            out.append(f"The search stopped early. {search['stopped']}")
        if search["note"]:
            out.append(search["note"])
        if usd := search.get("embedding_usd"):
            out.append(f"Spent {'about $' + format(usd, '.2f') if usd >= 0.005 else 'less than a cent'} on embeddings.")
    if (check := done.get("checker")) is not None:
        if check["checked"]:
            out.append(f"Looked again at {_n(check['checked'], 'finding')}: {check['confirmed']} "
                       f"confirmed, {check['changed']} judged differently, {check['refuted']} mistaken.")
        if uncertain := check.get("cannot_tell"):
            out.append(f"For {_n(uncertain, 'finding')} self-learn could not tell whether the lesson applied.")
        if unavailable := check.get("unavailable"):
            out.append(f"For {_n(unavailable, 'finding')} the whole row was unavailable, so self-learn could not tell.")
        if check["stopped"]:
            out.append(f"Checking findings stopped early. {check['stopped']}")
        if check["left"]:
            out.append(f"{_n(check['left'], 'finding')} still to be looked at again.")
    if asked and asked["failed_calls"]:
        out.append(f"{_n(asked['failed_calls'], 'call')} to write lesson questions brought no usable answer.")
    if failed := sum(row["failed_calls"] for row in (read, search, check) if row):
        out.append(f"{_n(failed, 'call')} brought no usable answer. What they left open is taken up again another night.")
    if done.get("landed") is not None:
        out.append(f"Recorded {_n(done['landed'], 'moment')}.")
    if done.get("waiting") is not None:
        out.append(f"{_n(done['waiting'], 'piece')} of work left waiting to be read.")
    if history is None and show and done.get("comparison"):
        out.extend(shortlist.describe(done["comparison"]))
    return out + done.get("warnings", []) + done["errors"]


def _ending(done: dict[str, Any]) -> dict[str, str]:
    """``status`` and why, in the words the host's journal uses: ``ok`` when
    an answer was of use or nothing had to be asked, ``held`` when something
    outside kept every call from being answered."""
    ran = [row for row in (done.get("reader"), done.get("search"), done.get("checker")) if row]
    if done["errors"]:
        return {"status": "failed", "reason": done["errors"][0]}
    if any(row["usable"] for row in ran):
        return {"status": "ok"}
    if stopped := next((row["stopped"] for row in ran if row["stopped"]), None):
        return {"status": "held", "reason": stopped}
    if any(row["calls"] for row in ran):
        return {"status": "failed", "reason": "No call to the model brought a usable answer."}
    return {"status": "ok"}


def _keep(home: Path, done: dict[str, Any]) -> None:
    path = cache_dir(home) / "runs.jsonl"
    rows = [*runs(home, RUNS_KEPT - 1), done]
    fsops.private_write(path, "".join(json.dumps(row, default=str) + "\n" for row in rows))


def runs(home: Path, last: int) -> list[dict[str, Any]]:
    from .. import attention

    return attention._tail_jsonl(cache_dir(home) / "runs.jsonl", sys.maxsize)[-last:]


def status(home: Path, now: float | None = None) -> dict[str, Any]:
    """What a person asks about: how much was read, what waits, the last runs
    and what it costs. Writes nothing."""
    at = _utc(time.time() if now is None else now)
    counts = storing.coverage(home, now=at)
    billing = money.status(home, at)
    return {
        "reader_enabled": _on(home, "occasions.reader_enabled"), "search_enabled": _on(home, "occasions.search_enabled"),
        "shortlist_enabled": bool(shortlist.command(home)),
        "route": billing["route"], "comparison": storing.comparison(home, at),
        "coverage": None if counts is None else vars(counts), "embedding": spend.status(home, at),
        "runs": runs(home, 5)[::-1], "api": billing,
    }


def describe(status: dict[str, Any]) -> str:
    """:func:`status` for a terminal."""
    def money(row: dict[str, Any], what: str) -> str:
        usd = "an unknown amount" if row["usd"] is None else f"about ${row['usd']:.2f}"
        return f"{what} this month: {usd} of ${row['cap']:.2f}." + (f" {row['why']}" if row["why"] else "")

    out = [f"The nightly reader is {'on' if status['reader_enabled'] else 'off'}. "
           f"The weekly search is {'on' if status['search_enabled'] else 'off'}.",
           "The reader is waiting for an account." if status["route"] == "closed" else
           "The reader is paid for by " + ("an API key." if status["route"] == "api" else "the Claude plan login.")]
    if (seen := status["coverage"]) is None:
        out.append("No work has been looked at yet.")
    else:
        share = "" if seen["share"] is None else f" ({int(seen['share'] * 100)}%)"  # down, as the pages say it
        left = states.EARLIER_RULE.format(seen["skipped"])
        out.append(f"In 30 days {seen['read']} of {_n(seen['due'], 'piece')} of work due to be read were read{share}. "
                   f"{seen['waiting']} waiting, {seen['failed']} to be tried again, {seen['expired']} never read in time."
                   + (f" {left[0].upper()}{left[1:]}." if seen["skipped"] else ""))
        if seen["held"]:
            out.append(f"{_n(seen['held'], 'transcript')} could not be read yet, so the real share is not known.")
        if seen["reader_checked"]:
            out.append(f"The search looked where the reader had been and found {_n(seen['reader_checked'], 'moment')}; "
                       f"the reader had missed {seen['reader_missed']} of them.")
    show = shortlist.visible(status.get("shortlist_enabled", False), status.get("comparison"))
    if show and status.get("comparison"):
        out.extend(shortlist.describe(status["comparison"]))
    out.append(money(status["embedding"], "Search embeddings"))
    if status["route"] == "api" or status["api"]["usd"]:
        out.append(money(status["api"], "The API key"))
    for row in status["runs"]:
        said = _say(row, history=show) if "comparison" in row or (row.get("reader") or {}).get("lists") else row.get("said") or []
        out.append(f"\n{row.get('at')}{' (by hand)' if row.get('by_hand') else ''}: {' '.join(said)}")
    return "\n".join(out)
