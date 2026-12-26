"""What the chat beside a lesson uses, for the usage database (S-NEXT-usage):
one run for the chat, one call for each message. The page never waits for the
end of a save, and nothing here fails a turn or its cleaning up."""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from self_learn import provider, usage
from self_learn.usage import record

__all__ = ["ChatUsage", "aside"]


def aside(save: Callable[[], None]) -> None:
    """Off the page's loop. Where no thread is to be had, the row goes
    without its end: the page is worth more."""
    try:
        asyncio.get_running_loop().run_in_executor(None, save)
    except Exception:  # noqa: BLE001 -- the loop is closing, its threads are gone, or there can be no more
        try:
            threading.Thread(target=save).start()
        except Exception:  # noqa: BLE001 -- as above
            pass


class ChatUsage:
    """One chat, from its first message to its close."""

    def __init__(self, home: Path | str, model: str, env: Mapping[str, str], *, max_turns: int | None = None,
                 max_budget_usd: float | None = None) -> None:
        self._home, self._model, self._env = home, model, env
        self._bounds = {name: (value, 1) for name, value in (
            ("pane.max_turns", max_turns), ("pane.max_budget_usd", max_budget_usd)) if value is not None}
        self._run: usage.Run | None = None
        self._turn: record.Call | None = None
        #: What broke a turn that nothing was raised for, and how the last one ended.
        self._broke: BaseException | None = None
        self._ended = "ok"
        #: A turn is going on; the chat was closed in the middle of one.
        self._active = self._cut = False

    @staticmethod
    def refused(home: Path | str, model: str, env: Mapping[str, str], text: str) -> None:
        """A chat that was turned down over who would pay, before anything was sent."""
        def save() -> None:
            try:
                who = record.payer({**os.environ, **env}, provider.resolve(home, "ask").provider)
                record.turned_down(usage.Tag("chat.turn"), home, model=model, who=who, chars=len(text))
            except Exception:  # noqa: BLE001 -- see the module
                pass

        aside(save)

    def _next(self, text: str) -> record.Call:
        """The call of the next message. It goes on with the turn before,
        also when that one lost its answer: then what it cost is not known,
        and neither is this one's part of the running total."""
        before = self._turn
        try:
            if self._run is None:
                self._run = usage.Run("chat", usage.by_hand(), home=Path(self._home))
            call = record.Call(usage.Tag("chat.turn"), Path(self._home), self._run, prompt_chars=len(text))
            if before is not None and before.sent is True:
                call.continues, call.resumes = True, before.session_id
                call.total_before = getattr(before.result, "total_cost_usd", None)
            return call
        except Exception:  # noqa: BLE001 -- see the module
            return record.nothing()

    @contextmanager
    def turn(self, text: str) -> Iterator[record.Call]:
        """One message and its answer, ended however the turn ends, also when
        nobody listens any more."""
        call = self._turn = self._next(text)
        self._broke = raised = None
        self._active = True
        try:
            yield call
        except BaseException as exc:
            raised = exc
            raise
        finally:
            self._active = False
            try:
                self._finish(call, raised)
            except Exception:  # noqa: BLE001 -- see the module
                pass

    def _finish(self, call: record.Call, raised: BaseException | None) -> None:
        result: Any = call.result
        if self._cut or result is None:  # what a stream says after it was cut off is not how the turn ended
            stopped = asyncio.CancelledError() if self._cut else raised or self._broke or asyncio.CancelledError()
            self._ended = "failed" if isinstance(stopped, Exception) else "stopped"
            aside(lambda: call.finish(raised=stopped))
            return
        self._ended = "failed" if result.is_error else "ok"
        ended = SimpleNamespace(ok=not result.is_error, failure="exit" if result.is_error else None,
                                session_id=result.session_id, denials=result.permission_denials)
        aside(lambda: call.finish(ended))

    async def launch(self, call: record.Call, *, resumes: str | None = None) -> None:
        """Save the row of *call*, before anything of it is sent."""
        try:
            await asyncio.to_thread(call.launch, self._model, self._env, resumes=resumes, bounds=self._bounds)
        except Exception:  # noqa: BLE001 -- no thread to be had
            pass

    def heard(self, message: object) -> None:
        if self._turn is not None:
            self._turn.heard(message)

    def broke(self, exc: BaseException) -> None:
        self._broke = exc

    def close(self) -> None:
        """The chat is over. Nothing here keeps its session from being ended."""
        run = self._run
        if run is None or run.ended_at is not None:
            return
        try:
            result = self._turn.result if self._active and self._turn is not None else None
            if result is not None:  # its answer was there; only the page had not read to the end
                self._ended = "failed" if result.is_error else "ok"
            self._cut = self._active and result is None
            run.ended_at = datetime.now(timezone.utc)
            if self._cut or self._ended == "stopped":
                run.raised = "CancelledError"
            else:
                run.status = self._ended
            aside(lambda: record.run_row(run))
        except Exception:  # noqa: BLE001 -- see the module
            pass
