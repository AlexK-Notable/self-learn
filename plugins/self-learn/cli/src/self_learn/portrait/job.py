"""The nightly run: read what is new, guess, learn, and put it in words.

It runs before the steward, so the night's decisions are made from what the
person said that day. Each step saves what it finished; one that fails says
why on the page and is tried again the next night."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, ContextManager, Literal

from .. import attribution, intents, miner, settings, usage, user_model
from ..primitives import fsops, locks
from . import discuss, findings_write, fit, foresight, framing, links, misses, moments, reader, view
from .call import CallFailed, cache_dir
from .distil import distil
from .page import _state

class Busy(Exception):
    pass


def enabled(home: Path) -> bool:
    return bool(settings.resolve_setting(home, settings.by_name("user_model.enabled"))[0])


def _number(home: Path, name: str) -> int:
    return settings.resolve_int(home, f"user_model.{name}")


def _night_start(home: Path, now: float) -> float | None:
    """When the night that may be read at *now* began: the newest time the
    mine was due, once that mine has finished, or once the steward's own wait
    for it is over (as `occasions.job._night` has it). None before that."""
    from .. import attention, serve  # serve runs this job

    target = serve._mine_target_today(attention.cache_dir(home), now, home)
    if now < target:
        target = serve._day_target(now, -1, home)
    mined = serve._mine_finished_epoch()
    if (mined is None or mined < target) and now < target + serve.STEWARD_MINE_GRACE_SECS:
        return None
    return target


def is_due(home: Path, now: float) -> bool:
    """Once for each night, in its place among the night's jobs. It was due
    22 hours after its last start until 2026-12-27, and so began two hours
    earlier every day, into the person's own working hours."""
    if (not enabled(home) or intents.classify_status(home).stopped
            or not miner.transcripts_root(home).is_dir()):
        return False
    last = _state(home).get("attempt")
    if not isinstance(last, (int, float)) or last > now:
        return True
    night = _night_start(home, now)
    return night is not None and last < night


def _epoch(at: Any) -> float:
    from ..provenance import _epoch as parse

    return parse(at) or 0.0


def worth_distilling(home: Path, now: float) -> bool:
    """New evidence enough, or the person answered something."""
    doc = view.portrait(home)
    if not doc.get("learned"):
        return bool(moments.load(home).moments)
    new = sum(str(m["at"]) > doc["learned"] for m in moments.load(home).moments.values())
    fm = user_model.show(home)["frontmatter"]
    answered = _epoch(fm.get("answered_at")) > _epoch(doc.get("at"))
    days = (now - _epoch(doc.get("at"))) / 86400
    due = (new >= _number(home, "rethink_after_moments") or answered
           or discuss.talked_since(home, str(doc.get("heard") or doc.get("at"))) or (new > 0 and days >= _number(home, "rethink_after_days")))
    # Two thresholds: they put the rethink off until one of them is met.
    usage.limit("user_model.rethink_after_moments", new, reached=new > 0 and not due, home=home)
    usage.limit("user_model.rethink_after_days", max(days, 0), reached=new > 0 and not due, home=home)
    return due


def _alone(home: Path) -> ContextManager[Any]:
    """One reading at a time of a ledger, by whatever name it is called."""
    lock = findings_write.pass_lock(home)
    lock.parent.mkdir(parents=True, exist_ok=True)
    return locks.repo_section(lock, 0, "another reading", timeout_error=Busy)


def _findings(home: Path, say: Callable[[str], Any]) -> dict[str, Any]:
    """The last step of a night. What goes wrong in it says nothing against
    the night's learning, and is kept in the findings' own record."""
    try:
        return findings_write.run(home, kind="night", say=say)
    except Exception as exc:
        problem = f"The findings stopped on an error: {type(exc).__name__}: {exc}"[:500]
        _not_reached(home, "error", say)
        findings_write.softly(say)(problem)
        return {"problem": problem}


def _not_reached(home: Path, reason: str, say: Callable[[str], Any]) -> None:
    try:
        findings_write.skipped(home, reason)
    except Exception as exc:
        findings_write.softly(say)(f"what became of the findings could not be noted: {type(exc).__name__}: {exc}"[:500])


def _catch_up(home: Path, done: dict[str, Any], say: Callable[[str], Any]) -> None:
    """Whatever still lacks its words or its check (S-264), oldest first, with the
    calls the others left of the night's share."""
    words = done["words"] = fit.refresh(home, calls=_calls_left(home, done), after=(done["distilled"] or {}).get("fit"), say=say)
    done["problem"] = words["problem"] or done["looked"]["problem"] or (done["distilled"] or {}).get("problem")
    calls = fit.a_night(home) - _calls_left(home, done) + ((done["distilled"] or {}).get("fit") or {}).get("calls", 0) + words.get("calls", 0)
    left = sum((words.get("left") or {}).values())
    usage.limit("user_model.upkeep_calls_per_night", 0, calls, left=left if calls >= fit.a_night(home) else 0, of="items", home=home)


def _cut_off(done: dict[str, Any]) -> bool:
    """Whether some step of this run found no login or no quota, also one that
    went on without what it had asked for."""
    distilled, looked = done["distilled"] or {}, done["looked"] or {}
    return bool(done["cut_off"] or looked.get("stopped") or looked.get("unheard") or distilled.get("unheard")
                or (distilled.get("fit") or {}).get("stopped") or (done["words"] or {}).get("stopped"))


def _calls_left(home: Path, done: dict[str, Any]) -> int:
    return max(0, fit.a_night(home) - done["looked"]["calls"])


@attribution.as_job("distiller")
@usage.as_run("user-model")
def refresh_words(home: Path, *, say: Callable[[str], Any] = lambda _line: None) -> dict[str, Any]:
    """Bring everything stored up to date at once, by hand, also what the
    nights gave up on. Each batch is saved as it comes, so a run cut short is
    started again and goes on. The predictions that were not right come first:
    what is changed for them needs its words and its check too."""
    with _alone(home):
        before = {r["moment"] for r in misses.waiting(home)}
        looked = misses.look(home, again=True, say=say)
        # Without a login or quota nothing more is asked; what was answered before is still put away.
        done = fit.refresh(home, again=True, calls=0 if looked["stopped"] else None, say=say)
        # Counted when all is done: the fit check may have taken off all that a case had led to.
        still = {r["moment"] for r in misses.waiting(home)}
        looked.update(looked_at=len(before - still), left=len(still))
    if still and not looked["problem"]:
        looked["problem"] = "What was changed for some of these cases did not last. Run this again to look at them again."
    done["problem"] = done["problem"] or looked["problem"]
    said = [misses.describe(looked["looked_at"], looked["left"]), fit.describe(done)]
    return {**done, "looked": looked, "message": "\n".join(s for s in said if s)}


@attribution.as_job("distiller")
@usage.as_run("user-model")
def run(home: Path, *, now: float | None = None, chunks: int | None | Literal["night"] = "night",
        distilling: bool | None = None, nightly: bool = False,
        say: Callable[[str], Any] = lambda _line: None) -> dict[str, Any]:
    """One run. *distilling* None lets the evidence decide. Only the *nightly*
    one, which the host starts, sorts conclusions under principles (`links.py`)
    and then looks at the findings (`findings_write.py`), or says that it did not get to them.
    *chunks* are the stretches it may read: a ``night``'s number
    (``user_model.stretches_per_night``), so a long backlog cannot hold up the
    other jobs, or None for all there are, as `self-learn user-model learn` does."""
    now = time.time() if now is None else now
    folder = cache_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    with _alone(home):
        state = {"attempt": now, "problem": None}
        fsops.private_write(folder / "state.json", json.dumps(state))
        done: dict[str, Any] = {"read": None, "guessed": 0, "looked": None, "distilled": None, "words": None,
                                "links": None, "findings": None, "cut_off": False, "problem": None}
        reached = False
        try:
            done["read"] = reader.read(home, limit=_number(home, "stretches_per_night") if chunks == "night" else chunks, say=say)
            done["problem"] = done["read"]["problem"]
            if done["problem"] is None:
                untested = None
                try:
                    done["guessed"] = foresight.guess(home, limit=_number(home, "predictions_per_night"), done=done)
                    say(f"guessed {done['guessed']} decisions" + "".join(
                        f"; {n} not guessed: {why}" for why, n in (done.get("not_guessed") or {}).items()))
                except CallFailed as exc:  # a missed test never stops the learning
                    untested = f"The model could not be tested: {exc}"
                    done["cut_off"] = exc.environment
                    if exc.fix:
                        done["fix"] = exc.fix
                    say(untested)
                if distilling is not False:
                    done["looked"] = misses.look(home, calls=misses.a_night(home), say=say)
                    if done["looked"]["stopped"]:
                        raise CallFailed(done["looked"]["problem"], environment=True)
                if worth_distilling(home, now) if distilling is None else distilling:
                    say("rethinking the model")
                    done["distilled"] = distil(home, calls=_calls_left(home, done))
                    for line in done["distilled"].get("left_out", []):
                        say(f"left out, {line}")
                    framing.settle(home)  # what it learned from cannot be tested any more
                if distilling is not False:
                    _catch_up(home, done, say)
                done["problem"] = done["problem"] or untested
                if nightly and distilling is not False and not _cut_off(done):
                    done["links"] = links.refresh(home, say=say)
                    done["problem"] = done["problem"] or done["links"]["problem"]
                    # Part of what was said passed over: the model does not have the whole day yet.
                    if not done["links"]["stopped"] and not done["read"].get("skipped"):
                        reached = True
                        done["findings"] = _findings(home, say)
        except CallFailed as exc:
            done["problem"] = str(exc)
            if exc.fix:
                done["fix"] = exc.fix
        except Exception as exc:
            done["problem"] = f"The reading stopped on an error: {type(exc).__name__}: {exc}"[:500]
            raise
        finally:
            if done["problem"]:
                for part in ("read","looked","words","links"):
                    if fix := (done[part] or {}).get("fix"):
                        done["fix"] = fix
                        break
                if done.get("fix"):
                    done["problem"] = f"{done['problem']} Next step — {done['fix']}."
            fsops.private_write(folder / "state.json", json.dumps({**state, "problem": done["problem"]}))
            if nightly and not reached:
                _not_reached(home, "earlier_step", say)
        # The host journals these, and the inbox reads them there.
        if done["problem"]:
            done.update(status="failed", reason=done["problem"])
        else:
            done["status"] = "ok"
        return done
