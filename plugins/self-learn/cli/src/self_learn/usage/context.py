"""Which run and which step a model call belongs to.

A job opens a :func:`run`. Each session it asks for carries a :class:`Tag`
that names the step; an embedding request takes its step from :func:`step`.
Nothing here saves anything, and nothing here may fail a job: a name that is
not on the lists below is kept as it is, for the recorder to notice.

Standard library only, so that any module can import it.
"""

from __future__ import annotations

import dataclasses
import functools
import os
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple, ParamSpec, TypeVar

_P = ParamSpec("_P")
_R = TypeVar("_R")
_S = TypeVar("_S")

#: Every job, and what it does.
JOBS: dict[str, str] = {
    "trials": "Tries one job on a different model.",
    "mine": "Reads your finished sessions and writes down lessons and unfinished work.",
    "worker": "Drafts a suggestion for each new lesson.",
    "analyst": "Drafts a suggestion for one lesson, when asked.",
    "steward": "The nightly review: decides what happens to each lesson.",
    "overseer": "The weekly check of the nightly reviews.",
    "scripts": "Reviews one helper script, when asked.",
    "occasions": "Finds out when a lesson's situation came up, and what happened then.",
    "user-model": "Learns about you from what you typed, and keeps that right.",
    "talk": "Answers you in the You page's conversations.",
    "ask": "Answers a question about an inbox item.",
    "login": "Checks that the Claude login works.",
    "titles": "Writes titles for lessons and headlines for reports.",
    "summaries": "Summarises a report, when asked.",
    "chat": "The chat beside a lesson.",
    "index": "Builds the index that finds lessons by meaning, when asked.",
    "select": "Picks the lessons that bear on a task.",
    "premises": "Checks the facts that rules rest on. Calls no model.",
    "maintenance": "Rebuilds files whose record is missing. Calls no model.",
    "hosts": "Keeps each project's registration as you set it. Calls no model.",
    "unknown": "Work whose job was not named.",
}


class Step(NamedTuple):
    job: str
    words: str


#: Every step that calls a model or asks for embeddings, and what it is for.
STEPS: dict[str, Step] = {
    "mine.read-session": Step("mine", "Read one session and write down what it teaches."),
    "mine.check-tasks": Step("mine", "Check whether unfinished work found in sessions is still unfinished."),
    "mine.read-digest": Step("mine", "Read a digest of many sessions, as the reader used until November 2026 did."),
    "mine.embed-stretches": Step("mine", "Compare what was said in a session with the rules in force."),
    "worker.draft": Step("worker", "Draft suggestions for a group of new lessons."),
    "worker.repair": Step("worker", "Correct the drafts that were refused."),
    "analyst.suggest": Step("analyst", "Draft a suggestion for one lesson."),
    "steward.decide": Step("steward", "Decide what happens to a group of lessons."),
    "steward.repair": Step("steward", "Correct decisions that did not pass the check."),
    "overseer.first-look": Step("overseer", "Judge a sample of decisions without seeing the reasons given."),
    "overseer.find-skills": Step("overseer", "Look for lessons that together would make a skill."),
    "overseer.second-look": Step("overseer", "Compare the first look with the reasons, and decide."),
    "scripts.review": Step("scripts", "Review one helper script."),
    "occasions.read": Step("occasions", "Look in pieces of work for moments when a lesson applied."),
    "occasions.check": Step("occasions", "Look again at moments that seemed to go wrong."),
    "occasions.questions": Step("occasions", "Write questions to choose lessons for each piece of work."),
    "occasions.search": Step("occasions", "Word a search for lessons."),
    "occasions.judge": Step("occasions", "Judge the places the search found."),
    "occasions.embed": Step("occasions", "Compare pieces of work with lessons by meaning."),
    "user-model.read": Step("user-model", "Read a stretch of conversation for what it says about you."),
    "user-model.frame": Step("user-model", "Describe a decision of yours without what you decided."),
    "user-model.guess": Step("user-model", "Predict one decision of yours."),
    "user-model.compare": Step("user-model", "Compare the predictions with what you decided."),
    "user-model.misses": Step("user-model", "Learn from predictions that were wrong."),
    "user-model.distil": Step("user-model", "Rethink the whole model of you."),
    "user-model.case": Step("user-model", "Judge a case against something you settled."),
    "user-model.phrases": Step("user-model", "Say conclusions in a few words."),
    "user-model.fit": Step("user-model", "Judge again what the evidence says of a conclusion."),
    "user-model.reword": Step("user-model", "Word conclusions so that they speak to you."),
    "user-model.told": Step("user-model", "Say moments in words meant for you."),
    "user-model.sort": Step("user-model", "Sort the predictions."),
    "user-model.retell": Step("user-model", "Say predictions in words meant for you."),
    "user-model.links": Step("user-model", "Sort conclusions under principles."),
    "user-model.findings-write": Step("user-model", "Write findings about you."),
    "user-model.findings-rows": Step("user-model", "Judge the moments a finding rests on."),
    "user-model.findings-text": Step("user-model", "Check a finding's sentences."),
    "user-model.findings-repair": Step("user-model", "Mend a finding that failed its check."),
    "talk.question": Step("talk", "Answer a question about the model of you."),
    "talk.reply": Step("talk", "Reply in a conversation about changing the model of you."),
    "talk.fix": Step("talk", "Correct the draft that came with a reply."),
    "talk.outcomes": Step("talk", "Predict what a draft would change."),
    "ask.answer": Step("ask", "Answer a question about an inbox item."),
    "login.check": Step("login", "Ask for one word, to see that the login works."),
    "titles.lesson": Step("titles", "Title one lesson."),
    "titles.report": Step("titles", "Write a headline for one report."),
    "summaries.write": Step("summaries", "Summarise one report."),
    "chat.turn": Step("chat", "Answer one message in the chat beside a lesson."),
    "index.embed-lessons": Step("index", "Embed new and changed lessons for the index."),
    "index.embed-text": Step("index", "Embed one text to find the lessons nearest to it."),
    "select.embed-task": Step("select", "Embed a task to find the lessons that bear on it."),
    "unknown": Step("unknown", "Work whose step was not named."),
}

ONE_TURN = frozenset(name for name, step in STEPS.items()
                     if step.job in ("occasions", "talk", "titles", "summaries", "user-model")
                     and name != "occasions.embed")


#: The steps that belong to no job alone: whichever job needs lessons found
#: by meaning asks for them. A script is reviewed in the weekly check too.
SHARED = frozenset({"mine.embed-stretches", "index.embed-lessons", "index.embed-text", "select.embed-task",
                    "scripts.review", "unknown"})

#: Who started a run, and whether that was by hand.
STARTERS: dict[str, tuple[bool | None, str]] = {
    "host": (False, "self-learn's background service, on its schedule."),
    "timer": (False, "The system timer used before the background service."),
    "person": (True, "You, by a command or a click."),
    "agent": (True, "An agent, by a command."),
    "chain": (False, "Other work of self-learn's that led to it."),
    "unknown": (None, "Not known."),
}


@dataclass
class Progress:
    """These counts follow corrections as well as retries of the same request."""
    attempts: int = 0
    routes: int = 0


@dataclass(frozen=True)
class Tag:
    """What one session is for. *items*: how many lessons, sessions or
    reports it was given, where the caller knows."""

    step: str
    attempt: int = 1
    items: int | None = None
    #: The same for every attempt at one piece of work.
    request: str = field(default_factory=lambda: uuid.uuid4().hex, compare=False)
    progress: Progress = field(default_factory=Progress, compare=False, hash=False, repr=False)


@dataclass
class Run:
    """One run of a job, open or ended."""

    job: str
    started_by: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    parent_id: str | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    pid: int = field(default_factory=os.getpid)
    ended_at: datetime | None = None
    #: The job's own id of the run, and its own word for how it ended.
    own_id: str | None = None
    status: str | None = None
    #: The class of the exception that ended it.
    raised: str | None = None
    #: The ledger it is about, and the night or day it was meant for.
    home: Path | None = None
    work_date: str = field(default_factory=lambda: time.strftime("%Y-%m-%d"))
    #: Rows about its limits (`limits.limit`) that its next save takes along.
    checks: deque[dict[str, Any]] = field(default_factory=deque)

    # One manual exception per account across every thread carried into this run.
    retried_accounts: set[str] = field(default_factory=set)
    probed_accounts: set[str] = field(default_factory=set)

    def result(self, value: Any) -> None:
        """Take the job's status and own id from what it returned: an object
        or a mapping with a ``status``, or a command's exit code, alone or first."""
        def of(name: str) -> str | None:
            got = value.get(name) if isinstance(value, dict) else getattr(value, name, None)
            return got if isinstance(got, str) and got else None

        code = value[0] if isinstance(value, tuple) and value else value
        if type(code) is int:
            self.status = "ok" if code == 0 else f"exit-{code}"
        else:
            self.status = of("status") or self.status
            self.own_id = of("run_id") or of("run") or self.own_id


_RUN: ContextVar[Run | None] = ContextVar("self_learn_usage_run", default=None)
#: The step of embedding requests, and the ledger whose texts they are.
_STEP: ContextVar[tuple[str | None, Path | None]] = ContextVar("self_learn_usage_step", default=(None, None))
#: The attempt, how many items it is given, and the request it is one of.
_TRY: ContextVar[tuple[int, int | None, str | None]] = ContextVar("self_learn_usage_try", default=(1, None, None))


def fits(step: str, job: str) -> bool:
    """Whether *step* may happen in a run of *job*."""
    if job == "trials":
        return step in ONE_TURN
    return step in SHARED or step in STEPS and STEPS[step].job == job


def current() -> Run | None:
    return _RUN.get()


def current_step() -> tuple[str | None, Path | None]:
    return _STEP.get()


def same_ledger(one: Path | None, other: Path | None) -> bool:
    """Whether both are of one ledger, as far as each is known."""
    return one is None or other is None or os.path.abspath(one) == os.path.abspath(other)


def tag(step: str) -> Tag:
    """The tag of a call whose attempt and items its caller gave to :func:`trying`."""
    number, items, request = _TRY.get()
    return Tag(step, number, items, request) if request else Tag(step, number, items)


def by_hand() -> str:
    """Who is at this command: ``agent`` or ``person``."""
    from .. import settings  # late: this module is imported below settings

    return "agent" if settings.agent_caller() else "person"


def _path(home: Path | str | None) -> Path | None:
    return None if home is None else Path(home)


def _record(here: Run) -> None:
    try:
        from . import record  # late: it needs modules that import this one

        record.run_row(here)
    except Exception:  # noqa: BLE001 -- recording never fails a job
        pass


@contextmanager
def run(job: str, *, home: Path | str | None = None, started_by: str | None = None, alone: bool = True,
        work_date: str | None = None) -> Iterator[Run]:
    """The run of *job* that everything inside belongs to. Inside a run of the
    same job and ledger it is that run: the host opens one for each job it starts, and the
    job's own entry point then says who really asked for it. *alone* False:
    inside any other run it is a step of that one and opens none."""
    outer = _RUN.get()
    if outer is not None and not same_ledger(outer.home, _path(home)):
        outer = None  # a run belongs to one ledger, and so does the run it is part of
    if outer is not None and (outer.job == job or not alone):
        if outer.job == job and started_by is not None and outer.started_by == "host":
            outer.started_by = started_by
        outer.home = outer.home or _path(home)
        yield outer
        return
    here = Run(job, started_by or by_hand(), parent_id=outer.id if outer else None,
               home=_path(home) or (outer.home if outer else None))
    here.work_date = work_date or here.work_date
    if outer is None:
        from .limits import brought  # late: it needs this module

        brought(here)
    token = _RUN.set(here)
    _record(here)
    try:
        yield here
    except BaseException as exc:
        here.raised = type(exc).__name__
        raise
    finally:
        _RUN.reset(token)
        here.ended_at = datetime.now(timezone.utc)
        _record(here)


#: The same under a name that the check of child processes does not take for
#: ``subprocess.run`` (``test_bounded_children.py``): nothing is started here.
_opened = run


def as_run(job: str, *, alone: bool = True) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """:func:`run` around a job's entry point, whose first argument is the
    ledger, ended as its result says."""
    def wrap(fn: Callable[_P, _R]) -> Callable[_P, _R]:
        @functools.wraps(fn)
        def inner(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            home = kwargs.get("home", args[0] if args else None)
            if home is None:
                from ..ledger import resolve_home  # late: it is above this module

                home = resolve_home()  # as the job itself will
            with _opened(job, home=home if isinstance(home, (str, Path)) else None, alone=alone) as here:
                value = fn(*args, **kwargs)
                if here.job == job:
                    here.result(value)
                return value

        return inner

    return wrap


@contextmanager
def step(name: str, *, home: Path | str | None = None) -> Iterator[None]:
    """The step that embedding requests made inside belong to, and the
    ledger whose texts they are."""
    token = _STEP.set((name, _path(home)))
    try:
        yield
    finally:
        _STEP.reset(token)


@contextmanager
def trying(number: int, items: int | None = None, request: str | None = None) -> Iterator[None]:
    """Which attempt at *request* the calls inside are, and how many items
    each is given."""
    token = _TRY.set((number, items, request))
    try:
        yield
    finally:
        _TRY.reset(token)


def carry(fn: Callable[_P, _R]) -> Callable[_P, _R]:
    """*fn* for another thread, belonging to the run and step of here and now.
    Only those go along: who acts on the ledger, and under whose authority,
    stays with the thread that has it."""
    here, name, trial = _RUN.get(), _STEP.get(), _TRY.get()

    @functools.wraps(fn)
    def inner(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        tokens = _RUN.set(here), _STEP.set(name), _TRY.set(trial)
        try:
            return fn(*args, **kwargs)
        finally:
            _RUN.reset(tokens[0])
            _STEP.reset(tokens[1])
            _TRY.reset(tokens[2])

    return inner


def new_request() -> str:
    return uuid.uuid4().hex


def again(spec: _S) -> _S:
    """The same session once more: *spec*, counted as the next attempt."""
    tag = getattr(spec, "usage", None)
    if not isinstance(tag, Tag):
        return spec
    changed: Any = dataclasses.replace(spec, usage=dataclasses.replace(tag, attempt=tag.attempt + 1))  # type: ignore[type-var]
    return changed
