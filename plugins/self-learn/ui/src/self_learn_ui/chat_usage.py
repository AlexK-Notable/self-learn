"""What the chat beside a lesson uses, for the usage database (S-NEXT-usage):
one run for the chat, one call for each message. The page never waits for the
end of a save, and nothing here fails a turn."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from self_learn import usage
from self_learn.usage import record

__all__ = ["ChatUsage"]


def _aside(save: Callable[[], None]) -> None:
    try:
        asyncio.get_running_loop().run_in_executor(None, save)
    except RuntimeError:  # the loop is closing, or its threads are gone
        save()


class ChatUsage:
    """One chat, from its first message to its close."""

    def __init__(self, home: Path | str, model: str, env: Mapping[str, str]) -> None:
        self._home, self._model, self._env = Path(home), model, env
        self._run = usage.Run("chat", usage.by_hand(), home=self._home)
        self._turn: record.Call | None = None
        #: What broke a turn that nothing was raised for.
        self._broke: BaseException | None = None

    @contextmanager
    def turn(self, text: str) -> Iterator[record.Call]:
        """One message and its answer, ended however the turn ends, also when
        nobody listens any more."""
        before = self._turn
        call = self._turn = record.Call(usage.Tag("chat.turn"), self._home, self._run, prompt_chars=len(text))
        if before is not None:
            call.resumes, call.total_before = before.session_id, getattr(before.result, "total_cost_usd", None)
        self._broke = raised = None
        try:
            yield call
        except BaseException as exc:
            raised = exc
            raise
        finally:
            result, stopped = call.result, raised or self._broke or asyncio.CancelledError()
            if result is None:
                _aside(lambda: call.finish(raised=stopped))
            else:
                call.session_id = result.session_id
                ended = SimpleNamespace(ok=not result.is_error, failure="exit" if result.is_error else None,
                                        session_id=result.session_id, denials=result.permission_denials)
                _aside(lambda: call.finish(ended))

    async def launch(self, call: record.Call, *, resumes: str | None = None) -> None:
        """Save the row of *call*, before anything of it is sent."""
        await asyncio.to_thread(call.launch, self._model, self._env, resumes=resumes or call.resumes)

    def heard(self, message: object) -> None:
        if self._turn is not None:
            self._turn.heard(message)

    def broke(self, exc: BaseException) -> None:
        self._broke = exc

    def close(self) -> None:
        if self._run.ended_at is not None:
            return
        self._run.ended_at, self._run.status = datetime.now(timezone.utc), "ok"
        _aside(lambda: record.run_row(self._run))
