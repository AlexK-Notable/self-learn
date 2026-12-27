"""ask_runner.py — the inbox's "ask about this" turns and the login check
(attention round, design r2 §3.3 "Streaming to the page", "Timeouts",
"Stop", "Concurrency with the host's jobs"; contracts §4.7 and §4.8).

One ask turn is one ``self-learn ask <id> --message-file - --stream``
subprocess. Its stdout is NDJSON (§4.8); each line is relayed as an SSE
envelope ``{"type": "ask", "item": <id>, <the CLI event's fields>}``
through the app's :class:`self_learn_ui.sse.AppEventHub`, and kept in an
in-memory buffer so a page reopened mid-turn shows the text so far.

This runner is deliberately NOT the :class:`self_learn_ui.runner.VerbRunner`:
that one runs one verb at a time server-wide, and an answer can take
minutes. A click on an option must never wait behind a model call (design
r2 critique 17), so ask turns and ``attention check-login`` run here:

- at most one turn per item (a second start is refused: the route's 409);
- at most ``ask.at_once`` across the UI (S-290), questions and summaries together;
- a watchdog: the turn's own ``ask.timeout_secs`` plus 30 s, then SIGTERM
  to the verb's process group, then SIGKILL after 5 s;
- Stop: the person's Stop leaves the verb's stop marker
  (``self_learn.ask.request_stop``) BEFORE the signal, so the verb records
  "stopped by you"; an unmarked SIGTERM (the watchdog, a restart) is
  recorded as what it is.

:class:`FakeAskRunner` is the scripted twin for tests and for the walk
world (``SELF_LEARN_UI_FAKE_ASK=1``, §4.7 "Sandbox switch"). It never
spawns anything. With ``seal=True`` (the walk world only) it writes the
rows the real verb would write, into the scratch ledger, so the page reads
back a real transcript; it still makes no model call.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from abc import ABC, abstractmethod
from asyncio import subprocess as asyncio_subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from self_learn import settings, usage
from self_learn.primitives import procs
from self_learn.usage import limits as usage_limits

from . import uilog
from .chat_usage import aside
from .runner import release_after, resolve_self_learn_argv_prefix, stop_windows, windows_stopped_code

__all__ = [
    "SUMMARY_PREFIX",
    "summary_key",
    "AskRunner",
    "AskTurn",
    "FAKE_ASK_ENV",
    "FakeAskRunner",
    "LoginCheck",
    "RealAskRunner",
    "SANDBOX_SCRIPT",
    "build_ask_runner",
]

#: §4.7 "Sandbox switch": the walk world sets it; nothing else may.
FAKE_ASK_ENV = "SELF_LEARN_UI_FAKE_ASK"
#: Humane UI lane 5: a summary turn's key in the runner, never an item id.
SUMMARY_PREFIX = "summary:"


def summary_key(kind: str, ref: str) -> str:
    return f"{SUMMARY_PREFIX}{kind}:{ref}"
#: §3.3 "Timeouts": the UI's watchdog is the turn's own timeout plus this.
WATCHDOG_GRACE_SECS = 30.0
#: Then SIGTERM, then SIGKILL after this.
KILL_GRACE_SECS = 5.0
#: ``attention check-login`` is one tiny turn bounded at 120 s inside the
#: CLI; the UI's own bound sits above it.
CHECK_LOGIN_TIMEOUT_SECS = 150.0
_DEFAULT_ASK_TIMEOUT_SECS = 300.0


@dataclass
class AskTurn:
    """One in-flight turn's state, as the page needs it on a reload."""

    item: str
    message: str
    started: float
    text: str = ""
    tool: str | None = None
    drafts: list[dict] = field(default_factory=list)
    finished: bool = False
    #: Humane UI lane 5: the SSE envelope type this turn's events go out
    #: under -- ``ask`` for a question, ``summary`` for "Summarise this".
    channel: str = "ask"
    #: The turn's last ``done`` or ``error`` event, kept after it ends so a
    #: page reopened later can show what happened.
    result: dict | None = None
    #: A ``drafting`` event came: the reply is written and the answer is
    #: being put right (the "You" page's conversations, S-254).
    drafting: bool = False

    def view(self) -> dict[str, Any]:
        return {"item": self.item, "message": self.message, "text": self.text,
                "tool": self.tool, "drafts": list(self.drafts)}

    def absorb(self, event: dict) -> None:
        ev = event.get("ev")
        if ev in ("done", "error"):
            self.result = dict(event)
        elif ev == "drafting":
            self.drafting = True
        if ev == "delta" and isinstance(event.get("text"), str):
            self.text += event["text"]
        elif ev == "done" and isinstance(event.get("text"), str):
            self.text = event["text"]
        elif ev == "tool":
            target = event.get("target")
            name = str(event.get("name") or "")
            self.tool = f"{_tool_words(name)} {target}" if target else _tool_words(name)
        elif ev == "draft":
            self.drafts.append({k: event.get(k) for k in ("draft_id", "option", "text")})


#: Who stopped, in an error with no words of its own, by channel.
_WHO = {"summary": "summary", "talk": "conversation"}


def _tool_words(name: str) -> str:
    """``mcp__selflearn_ask__case`` -> "reading case"; Read -> "reading"."""
    short = name.rsplit("__", 1)[-1] if name else "a tool"
    if short in ("Read", "Glob", "list_dir", "search"):
        return "looking at"
    return f"reading {short}"


async def _read_line(stream: asyncio.StreamReader) -> bytes:
    """One line of any length (``b""`` at the end). ``readline`` refuses a
    line longer than the stream's limit (64 KiB unless the child is started
    with another), and a ``done`` event carries a whole answer in one."""
    parts: list[bytes] = []
    while True:
        try:
            parts.append(await stream.readuntil(b"\n"))
        except asyncio.IncompleteReadError as exc:
            parts.append(exc.partial)
        except asyncio.LimitOverrunError as exc:
            parts.append(await stream.readexactly(exc.consumed))
            continue
        return b"".join(parts)


@dataclass(frozen=True)
class LoginCheck:
    """``attention check-login``'s outcome: its exit code and its words."""

    exit_code: int
    message: str

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


Publish = Callable[[dict], None]


class AskRunner(ABC):
    """The seam both runners satisfy. ``publish`` relays one SSE envelope
    (the app's ``AppEventHub.publish_nowait``)."""

    def __init__(self, *, publish: Publish, home: Path | None = None) -> None:
        self._publish = publish
        self.home = Path(home) if home is not None else None
        self._turns: dict[str, AskTurn] = {}

    # -- state

    @property
    def busy(self) -> bool:
        """Any turn in flight: the idle monitor's ask leg (§3.3, ``idle.py``)."""
        return any(not t.finished for t in self._turns.values())

    def in_flight(self, item_id: str) -> dict | None:
        turn = self._turns.get(item_id)
        return turn.view() if turn is not None and not turn.finished else None

    def refusal(self, item_id: str) -> str | None:
        """Why a new turn on *item_id* cannot start now, or ``None``. A
        summary's key (:func:`summary_key`) shares the cap with questions."""
        summary = item_id.startswith(SUMMARY_PREFIX)
        turn = self._turns.get(item_id)
        if turn is not None and not turn.finished:
            return ("A summary of this report is already being written." if summary
                    else "Still answering your last question.")
        if self._live() >= (most := self._at_once()):
            many = {2: "Two", 3: "Three", 4: "Four", 5: "Five", 6: "Six"}.get(most, str(most))
            if summary:
                return ("An answer or summary is already being written; try again when it is finished." if most == 1
                        else f"{many} answers or summaries are already being written; try again when one finishes.")
            return ("A question is already being answered on another item; ask again when it is finished." if most == 1
                    else f"{many} questions are already being answered on other items; ask again when one finishes.")
        return None

    def turned_down(self, key: str, job: str = "ask") -> str | None:
        """:meth:`refusal` for a turn that was asked for. One too many leaves a
        run of *job* in the usage database that says so."""
        refused, turn, home = self.refusal(key), self._turns.get(key), self.home
        if refused is not None and home is not None and (turn is None or turn.finished):
            live, most = self._live(), self._at_once()
            aside(lambda: usage.held(job, home, uuid.uuid4(), "ask.at_once", live, started_by=usage.by_hand(), value=most, left=1))
        return refused

    def _live(self) -> int:
        return sum(1 for t in self._turns.values() if not t.finished)

    def _at_once(self) -> int:
        """How many turns the UI may have in flight, asked anew each time."""
        name = "ask.at_once"
        return settings.resolve_int(self.home, name) if self.home is not None else cast(int, settings.by_name(name).default)

    def summary_view(self, key: str) -> dict[str, Any] | None:
        """Humane UI lane 5: the summary turn under *key*, for the page:
        ``{running, seconds, text, result}``; ``None`` when there was none
        since the UI started."""
        turn = self._turns.get(key)
        if turn is None:
            return None
        seconds = None
        if not turn.finished:
            try:
                seconds = max(0, int(asyncio.get_running_loop().time() - turn.started))
            except RuntimeError:
                seconds = 0
        return {"running": not turn.finished, "seconds": seconds, "text": turn.text,
                "result": turn.result, "message": turn.message, "drafting": turn.drafting}

    def _relay(self, turn: AskTurn, event: dict) -> None:
        turn.absorb(event)
        self._publish({**event, "type": turn.channel, "item": turn.item})

    def _begin(self, item_id: str, message: str, *, channel: str = "ask") -> AskTurn:
        turn = AskTurn(item=item_id, message=message, started=asyncio.get_running_loop().time(),
                       channel=channel)
        self._turns[item_id] = turn
        return turn

    def _end(self, turn: AskTurn, exit_code: int | None) -> None:
        turn.finished = True
        self._publish({"type": turn.channel, "item": turn.item, "ev": "end", "exit": exit_code})

    # -- the three operations

    @abstractmethod
    async def start(self, item_id: str, message: str, *, header: dict | None = None) -> str | None:
        """Start one turn. Returns ``None`` when it started, else the
        refusal in words (the route answers 409 with it)."""

    @abstractmethod
    async def stop(self, item_id: str) -> bool:
        """The person's Stop. ``False`` when nothing was in flight."""

    @abstractmethod
    async def check_login(self) -> LoginCheck:
        """``self-learn attention check-login``, never behind the verb runner."""

    async def start_summary(self, kind: str, ref: str, *, again: bool = False) -> str | None:
        """Humane UI lane 5: start ``self-learn summarise <kind>:<ref>``
        under :func:`summary_key`. ``None`` when it started, else the
        refusal in words (the route answers 409). Only a click calls this;
        a page view never does. :meth:`stop` with the key stops it."""
        raise NotImplementedError

    async def start_command(self, key: str, argv: list[str], *, message: str = "",
                            stream: bool = False, channel: str = "command") -> str | None:
        """The "You" page's model calls: run ``self-learn <argv>`` once in
        the background under *key*, sharing the cap, the watchdog and Stop
        with the other turns, its events sent out under *channel*. Without
        *stream* the command prints one JSON object at the end; it is
        relayed as one ``done`` event (``text`` = its ``answer``, ``data`` =
        the whole object), or as an ``error`` event with the command's own
        sentence when it exits non-zero. With *stream* it prints NDJSON
        events, relayed as they come, as an ask turn's are. *message* is
        kept on the turn, so a page reopened meanwhile can say what was
        asked. ``None`` when it started, else the refusal in words."""
        raise NotImplementedError

    async def shutdown(self) -> None:  # noqa: B027 - optional hook
        """Stop every turn (the app is shutting down)."""


# ===================================================================== #
# The real runner
# ===================================================================== #


class RealAskRunner(AskRunner):
    """Spawns the CLI verb per turn (production)."""

    def __init__(
        self,
        *,
        home: Path,
        publish: Publish,
        argv_prefix: list[str] | None = None,
        env: dict[str, str] | None = None,
        ask_timeout: float | None = None,
        watchdog_grace: float = WATCHDOG_GRACE_SECS,
        kill_grace: float = KILL_GRACE_SECS,
    ) -> None:
        super().__init__(publish=publish, home=home)
        self._home = Path(home)
        self._argv_prefix = argv_prefix if argv_prefix is not None else resolve_self_learn_argv_prefix(env)
        self._env = env
        self._ask_timeout = ask_timeout
        self._watchdog_grace = watchdog_grace
        self._kill_grace = kill_grace
        self._procs: dict[str, asyncio_subprocess.Process] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._login_lock = asyncio.Lock()

    def _full_env(self) -> dict[str, str]:
        full = dict(self._env if self._env is not None else os.environ)
        from self_learn.accounts import keys

        keys.child(full, embed=False)
        full["SELF_LEARN_HOME"] = str(self._home)
        return full

    def _turn_env(self) -> dict[str, str]:
        """For a turn that has just begun: its usage record says which one of
        those the settings allow at once it is."""
        return {**self._full_env(), usage_limits.AT_ONCE_ENV: str(self._live())}

    def _turn_timeout(self) -> float:
        if self._ask_timeout is not None:
            return self._ask_timeout
        try:
            value, _source = settings.resolve_setting(self._home, settings.by_name("ask.timeout_secs"))
            if isinstance(value, (int, float)) and value > 0:
                return float(value)
        except Exception:  # noqa: BLE001 - the default bound still applies
            pass
        return _DEFAULT_ASK_TIMEOUT_SECS

    async def start(self, item_id: str, message: str, *, header: dict | None = None) -> str | None:
        refused = self.turned_down(item_id)
        if refused is not None:
            return refused
        turn = self._begin(item_id, message)
        try:
            proc = await procs.async_owned_child(
                *self._argv_prefix, "ask", item_id, "--message-file", "-", "--stream",
                env=self._turn_env(), stdin=asyncio_subprocess.PIPE,
                stdout=asyncio_subprocess.PIPE, stderr=asyncio_subprocess.PIPE,
            )
        except OSError as exc:
            self._relay(turn, {"ev": "error", "code": "failed",
                               "message": f"the ask agent could not be started: {exc}", "fix": None})
            self._end(turn, None)
            return None
        self._procs[item_id] = proc
        if os.name == "nt":
            return await self._feed_windows(turn, proc, message)
        try:
            assert proc.stdin is not None
            proc.stdin.write(message.encode("utf-8"))
            try:
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            proc.stdin.close()
        except BaseException:
            # Cancelled, or the write failed: the child stops and the turn
            # ends, so no child runs without a driver.
            try:
                await self._terminate(proc)
            finally:
                self._procs.pop(item_id, None)
                self._end(turn, None)
            raise
        self._tasks[item_id] = asyncio.ensure_future(self._drive(turn, proc))
        return None

    async def start_summary(self, kind: str, ref: str, *, again: bool = False) -> str | None:
        key = summary_key(kind, ref)
        refused = self.turned_down(key, "summaries")
        if refused is not None:
            return refused
        turn = self._begin(key, "", channel="summary")
        try:
            proc = await procs.async_owned_child(
                *self._argv_prefix, "summarise", f"{kind}:{ref}", "--stream",
                *(["--again"] if again else []),
                env=self._turn_env(), stdin=asyncio_subprocess.DEVNULL,
                stdout=asyncio_subprocess.PIPE, stderr=asyncio_subprocess.PIPE,
            )
        except OSError as exc:
            self._relay(turn, {"ev": "error", "code": "failed",
                               "message": f"the summary could not be started: {exc}", "fix": None})
            self._end(turn, None)
            return None
        self._procs[key] = proc
        self._tasks[key] = asyncio.ensure_future(self._drive(turn, proc))
        return None

    async def start_command(self, key: str, argv: list[str], *, message: str = "",
                            stream: bool = False, channel: str = "command") -> str | None:
        refused = self.turned_down(key, "talk" if argv[:2] == ["user-model", "discuss"] else "user-model")
        if refused is not None:
            return refused
        turn = self._begin(key, message, channel=channel)
        try:
            proc = await procs.async_owned_child(
                *self._argv_prefix, *argv,
                env=self._turn_env(), stdin=asyncio_subprocess.DEVNULL,
                stdout=asyncio_subprocess.PIPE, stderr=asyncio_subprocess.PIPE,
            )
        except OSError as exc:
            self._relay(turn, {"ev": "error", "code": "failed",
                               "message": f"it could not be started: {exc}", "fix": None})
            self._end(turn, None)
            return None
        self._procs[key] = proc
        self._tasks[key] = asyncio.ensure_future(
            self._drive(turn, proc) if stream else self._drive_once(turn, proc))
        return None

    async def _drive_once(self, turn: AskTurn, proc: asyncio_subprocess.Process) -> None:
        """:meth:`start_command`'s rest: wait for the one JSON answer."""
        deadline = self._turn_timeout() + self._watchdog_grace
        try:
            timed_out = False
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=deadline)
            except TimeoutError:
                uilog.log(f"command {turn.item}: watchdog after {deadline:.0f}s; terminating")
                timed_out = True
                await self._terminate(proc)
                out, err = b"", b""
            code = await proc.wait()
            if os.name == "nt":
                code = windows_stopped_code(proc, code)
            data = None
            if code == 0:
                try:
                    data = json.loads(out.decode("utf-8", "replace").strip() or "null")
                except ValueError:
                    data = None
            if isinstance(data, dict):
                answer = data.get("answer")
                self._relay(turn, {"ev": "done", "text": answer if isinstance(answer, str) else "",
                                   "data": data})
            else:
                lines = [ln for ln in err.decode("utf-8", "replace").strip().splitlines() if ln.strip()]
                if timed_out:
                    words = f"it took longer than {deadline:.0f} seconds and was stopped"
                elif code == 0:
                    words = "it finished without giving an answer"
                else:
                    words = lines[-1].strip()[-600:] if lines else f"it stopped (exit {code})"
                self._relay(turn, {"ev": "error",
                                   "code": "interrupted" if code in (-15, -9, 7) else "failed",
                                   "message": words, "fix": None})
            self._end(turn, code)
        except asyncio.CancelledError:
            await self._terminate(proc)
            self._end(turn, None)
            raise
        except Exception as exc:  # noqa: BLE001 - whatever broke, the turn ends and the child stops
            await self._broke_off(turn, proc, exc)
        finally:
            self._procs.pop(turn.item, None)
            self._tasks.pop(turn.item, None)
            if os.name == "nt":
                try:
                    procs.release_owned(proc)
                except Exception as exc:  # noqa: BLE001 - never replaces how the turn ended
                    uilog.log(f"command {turn.item}: releasing the job of PID {proc.pid}: {exc!r}")

    async def _feed_windows(self, turn: AskTurn, proc: asyncio_subprocess.Process,
                            message: str) -> str | None:
        """Windows: :meth:`start`'s rest. The message goes in as UTF-8 (the
        CLI reads its standard input as UTF-8 there); if writing it is
        interrupted, the turn ends and the child's job is released before
        the exception leaves, so no child runs without a driver."""
        try:
            assert proc.stdin is not None
            proc.stdin.write(message.encode("utf-8"))
            try:
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            proc.stdin.close()
        except BaseException as leaving:
            self._procs.pop(turn.item, None)
            self._end(turn, None)
            release_after(proc, leaving)
            raise
        self._tasks[turn.item] = asyncio.ensure_future(self._drive(turn, proc))
        return None

    async def _drive(self, turn: AskTurn, proc: asyncio_subprocess.Process) -> None:
        deadline = self._turn_timeout() + self._watchdog_grace
        terminal_seen = False
        try:
            try:
                async with asyncio.timeout(deadline):
                    terminal_seen = await self._pump(turn, proc)
            except TimeoutError:
                uilog.log(f"ask {turn.item}: watchdog after {deadline:.0f}s; terminating")
                await self._terminate(proc)
                terminal_seen = await self._pump(turn, proc, drain_only=True) or terminal_seen
            code = await proc.wait()
            if os.name == "nt":
                code = windows_stopped_code(proc, code)
            stderr = b""
            if proc.stderr is not None:
                try:
                    stderr = await asyncio.wait_for(proc.stderr.read(), timeout=1.0)
                except (TimeoutError, OSError):
                    stderr = b""
            if not terminal_seen and code != 0:
                tail = stderr.decode("utf-8", "replace").strip()[-600:]
                self._relay(turn, {
                    "ev": "error", "code": "interrupted" if code in (-15, -9, 7) else "failed",
                    "message": tail or (f"the {_WHO.get(turn.channel, 'ask agent')}"
                                        f" stopped (exit {code})"), "fix": None,
                })
            self._end(turn, code)
        except asyncio.CancelledError:
            await self._terminate(proc)
            self._end(turn, None)
            raise
        except Exception as exc:  # noqa: BLE001 - whatever broke, the turn ends and the child stops
            await self._broke_off(turn, proc, exc)
        finally:
            self._procs.pop(turn.item, None)
            self._tasks.pop(turn.item, None)
            if os.name == "nt":
                try:
                    procs.release_owned(proc)
                except Exception as exc:  # noqa: BLE001 - never replaces how the turn ended
                    uilog.log(f"ask {turn.item}: releasing the job of PID {proc.pid}: {exc!r}")

    async def _broke_off(self, turn: AskTurn, proc: asyncio_subprocess.Process,
                         exc: Exception) -> None:
        """An error of this runner's own while a turn was read: stop the
        child, say so on the page (unless the turn already gave its answer
        or its error), and always end the turn: an unended one refuses every
        later question on its item and holds a place of the cap."""
        uilog.log(f"ask {turn.item}: reading it failed: {exc!r}")
        try:
            await self._terminate(proc)
            if turn.result is None:
                self._relay(turn, {
                    "ev": "error", "code": "failed",
                    "message": f"the {_WHO.get(turn.channel, 'ask agent')}'s answer could not be"
                               f" read: {exc}", "fix": None})
        except Exception as again:  # noqa: BLE001 - the turn still ends
            uilog.log(f"ask {turn.item}: stopping it failed: {again!r}")
        finally:
            if not turn.finished:
                self._end(turn, None)

    async def _pump(self, turn: AskTurn, proc: asyncio_subprocess.Process, *,
                    drain_only: bool = False) -> bool:
        """Relay stdout lines until EOF; ``True`` once a ``done`` or
        ``error`` event was relayed."""
        terminal = False
        assert proc.stdout is not None
        while True:
            try:
                line = (await asyncio.wait_for(_read_line(proc.stdout), timeout=self._kill_grace * 2)
                        if drain_only else await _read_line(proc.stdout))
            except TimeoutError:
                return terminal
            if not line:
                return terminal
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict) or not isinstance(event.get("ev"), str):
                continue
            self._relay(turn, event)
            if event["ev"] in ("done", "error"):
                terminal = True

    async def _terminate(self, proc: asyncio_subprocess.Process) -> None:
        """SIGTERM to the verb's process group, ``kill_grace`` to exit, then
        SIGKILL and ``kill_grace`` again, whether or not the SIGKILL found a
        process (S-189: the interface's ``terminate_owned`` with
        ``wait_after_lost_kill=True`` is this method's former body, copied).
        Windows: the soft stop is a stop request ``ask`` and ``summarise``
        honour (a stop file, ``self_learn.stop_request``); the job is
        terminated after the grace."""
        if os.name == "nt":
            await self._terminate_windows(proc)
            return
        await procs.terminate_owned(proc, kill_grace=self._kill_grace, wait_after_lost_kill=True)

    async def _terminate_windows(self, proc: asyncio_subprocess.Process) -> None:
        """Only an ``ask`` or ``summarise`` turn watches for a stop request;
        the login check gets none (it would only leave a file behind)."""
        soft = None
        if any(running is proc for running in self._procs.values()):
            from self_learn import stop_request

            soft = stop_request.request_stop
        await stop_windows(proc, kill_grace=self._kill_grace, wait_after_lost_kill=True,
                           soft_request=soft)

    async def stop(self, item_id: str) -> bool:
        proc = self._procs.get(item_id)
        if proc is None or proc.returncode is not None:
            return False
        try:
            from self_learn import ask as sl_ask

            sl_ask.request_stop(self._home, item_id)
        except Exception as exc:  # noqa: BLE001 - the stop still happens, unmarked
            uilog.log(f"ask {item_id}: stop marker not written ({exc}); stopping anyway")
        await self._terminate(proc)
        return True

    async def check_login(self) -> LoginCheck:
        if self._login_lock.locked():
            return LoginCheck(75, "A login check is already running.")
        async with self._login_lock:
            try:
                proc = await procs.async_owned_child(
                    *self._argv_prefix, "attention", "check-login", env=self._full_env(),
                    stdin=asyncio_subprocess.DEVNULL, stdout=asyncio_subprocess.PIPE,
                    stderr=asyncio_subprocess.PIPE,
                )
            except OSError as exc:
                return LoginCheck(1, f"the login check could not be started: {exc}")
            if os.name == "nt":
                return await self._login_windows(proc)
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=CHECK_LOGIN_TIMEOUT_SECS)
            except TimeoutError:
                await self._terminate(proc)
                return LoginCheck(1, f"the login check took longer than {CHECK_LOGIN_TIMEOUT_SECS:.0f}s")
            code = proc.returncode if proc.returncode is not None else 1
            words = (out if code == 0 else err or out).decode("utf-8", "replace").strip()
            return LoginCheck(code, words)

    async def _login_windows(self, proc: asyncio_subprocess.Process) -> LoginCheck:
        """Windows: :meth:`check_login`'s rest, with the child's job released
        on every way out; a cancelled check ends its child at once (the
        release terminates the job)."""
        try:
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=CHECK_LOGIN_TIMEOUT_SECS)
            except TimeoutError:
                await self._terminate(proc)
                result = LoginCheck(1, f"the login check took longer than {CHECK_LOGIN_TIMEOUT_SECS:.0f}s")
            else:
                code = proc.returncode if proc.returncode is not None else 1
                words = (out if code == 0 else err or out).decode("utf-8", "replace").strip()
                result = LoginCheck(code, words)
        except BaseException as leaving:
            release_after(proc, leaving)
            raise
        release_after(proc, None)
        return result

    async def shutdown(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        for task in list(self._tasks.values()):
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


# ===================================================================== #
# The scripted fake
# ===================================================================== #


#: The walk world's scripted answer (``SELF_LEARN_UI_FAKE_ASK=1``). It says
#: what it is, so a walker never mistakes it for a real agent's reading.
SANDBOX_ANSWER = (
    "(Sandbox: this answer is scripted. No model was called.)\n\n"
    "From the packet: this item is waiting on you, and nothing has changed while it waits. "
    "A real agent would answer from the evidence on this page first, then read further "
    "(the case, your recorded words, the files the change would touch) and say where it "
    "looked.\n\nI drafted a reply below that you can edit and send."
)
SANDBOX_DRAFT = "Yes, but only if it does not restart my desktop session."


def _sandbox_script() -> list[dict]:
    chunks = [SANDBOX_ANSWER[i:i + 48] for i in range(0, len(SANDBOX_ANSWER), 48)]
    return [
        {"ev": "start", "turn": None, "session": None, "resumed": False, "reinjected": False,
         "model": "sandbox-fake"},
        {"ev": "tool", "name": "Read", "target": "packet.md"},
        *({"ev": "delta", "text": c} for c in chunks),
        {"ev": "draft", "draft_id": None, "option": None, "text": SANDBOX_DRAFT},
        {"ev": "done", "turn": None, "text": SANDBOX_ANSWER, "session": None, "sealed": []},
    ]


SANDBOX_SCRIPT = _sandbox_script()

#: Humane UI lane 5: the walk world's scripted summary. It says what it is.
SANDBOX_SUMMARY = ("(Sandbox: this summary is scripted. No model was called.) The report was "
                   "checked and nothing in it needs you.")


#: The walk world's scripted answer to a question on the "You" page.
SANDBOX_COMMAND_ANSWER = ("(Sandbox: this answer is scripted. No model was called.) A real answer "
                          "would come from what it has read of your conversations.")


def _summary_script(text: str = SANDBOX_SUMMARY) -> list[dict]:
    return [
        {"ev": "start", "model": "sandbox-fake"},
        *({"ev": "delta", "text": text[i:i + 40]} for i in range(0, len(text), 40)),
        {"ev": "done", "text": text, "written": True, "summary": None},
    ]


class FakeAskRunner(AskRunner):
    """Scripted playback. Records every start (``calls``), stop
    (``stops``) and login check (``login_checks``); publishes ``script`` in
    order. ``hold=True`` keeps each turn in flight until :meth:`release`
    or :meth:`stop` (tests 6 and 7). ``seal=True`` with ``home`` writes the
    rows the real verb writes (the walk world only)."""

    def __init__(
        self,
        *,
        publish: Publish,
        script: list[dict] | None = None,
        hold: bool = False,
        login: LoginCheck | None = None,
        home: Path | None = None,
        seal: bool = False,
    ) -> None:
        super().__init__(publish=publish, home=home)
        self.script = list(script) if script is not None else list(SANDBOX_SCRIPT)
        self.hold = hold
        self.login = login if login is not None else LoginCheck(
            0, "attention check-login: the login works; held jobs run on their next schedule")
        self.seal = seal
        self.calls: list[tuple[str, str]] = []
        #: Humane UI lane 5: every summary start, ``(kind, ref, again)``.
        self.summary_calls: list[tuple[str, str, bool]] = []
        self.summary_script: list[dict] = _summary_script()
        #: Every :meth:`start_command`, ``(key, argv)``, and what it plays.
        self.command_calls: list[tuple[str, list[str]]] = []
        self.command_script: list[dict] = [
            {"ev": "done", "text": SANDBOX_COMMAND_ANSWER, "data": {"answer": SANDBOX_COMMAND_ANSWER}}]
        self.stops: list[str] = []
        self.login_checks = 0
        self._release: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    async def start(self, item_id: str, message: str, *, header: dict | None = None) -> str | None:
        refused = self.refusal(item_id)
        if refused is not None:
            return refused
        self.calls.append((item_id, message))
        turn = self._begin(item_id, message)
        self._release[item_id] = asyncio.Event()
        self._tasks[item_id] = asyncio.ensure_future(self._play(turn, header))
        return None

    async def start_summary(self, kind: str, ref: str, *, again: bool = False) -> str | None:
        key = summary_key(kind, ref)
        refused = self.refusal(key)
        if refused is not None:
            return refused
        self.summary_calls.append((kind, ref, again))
        turn = self._begin(key, "", channel="summary")
        self._release[key] = asyncio.Event()
        self._tasks[key] = asyncio.ensure_future(self._play_summary(turn, kind, ref))
        return None

    async def start_command(self, key: str, argv: list[str], *, message: str = "",
                            stream: bool = False, channel: str = "command") -> str | None:
        refused = self.refusal(key)
        if refused is not None:
            return refused
        self.command_calls.append((key, list(argv)))
        turn = self._begin(key, message, channel=channel)
        self._release[key] = asyncio.Event()
        self._tasks[key] = asyncio.ensure_future(self._play_command(turn))
        return None

    async def _play_command(self, turn: AskTurn) -> None:
        try:
            for event in self.command_script:
                if event.get("ev") in ("done", "error") and self.hold:
                    await self._release[turn.item].wait()
                    if turn.item in self.stops:
                        self._relay(turn, {"ev": "error", "code": "interrupted",
                                           "message": "stopped by you", "fix": None})
                        self._end(turn, 7)
                        return
                self._relay(turn, dict(event))
                await asyncio.sleep(0)
            self._end(turn, 0)
        except asyncio.CancelledError:
            self._end(turn, None)
            raise

    async def _play_summary(self, turn: AskTurn, kind: str, ref: str) -> None:
        try:
            for event in self.summary_script:
                if event.get("ev") in ("done", "error") and self.hold:
                    await self._release[turn.item].wait()
                    if turn.item in self.stops:
                        self._relay(turn, {"ev": "error", "code": "interrupted",
                                           "message": "stopped before the summary was written",
                                           "fix": None})
                        self._end(turn, 7)
                        return
                event = dict(event)
                if event.get("ev") == "done":
                    event["summary"] = await self._fake_record(kind, ref, str(event.get("text")))
                self._relay(turn, event)
                await asyncio.sleep(0)
            self._end(turn, 0)
        except asyncio.CancelledError:
            self._end(turn, None)
            raise
        except Exception as exc:  # noqa: BLE001 - a turn always ends, with its reason
            self._relay(turn, {"ev": "error", "code": "failed",
                               "message": f"the summary could not be saved: {exc}", "fix": None})
            self._end(turn, 1)

    async def _fake_record(self, kind: str, ref: str, text: str) -> dict | None:
        """The record the real verb would print; saved into the scratch
        ledger only in the walk world (``seal``)."""
        if self.home is None:
            return None
        from self_learn import summarise
        from self_learn.primitives import chrono

        try:
            src = await asyncio.to_thread(summarise.source, self.home, kind, ref)
        except Exception:  # noqa: BLE001 - the fake still plays
            return None
        record = {"schema": summarise.SCHEMA, "kind": kind, "ref": src.ref,
                  "source_sha256": src.sha256, "source_chars": len(src.text), "text": text,
                  "model": "sandbox-fake", "created_at": chrono.now_iso(),
                  "by": summarise.BY_PERSON, "cost_usd": None, "duration_secs": 0.0,
                  "session": None}
        if self.seal:
            await asyncio.to_thread(summarise.save, self.home, record)
        return record

    def release(self, item_id: str) -> None:
        event = self._release.get(item_id)
        if event is not None:
            event.set()

    async def wait(self, item_id: str) -> None:
        task = self._tasks.get(item_id)
        if task is not None:
            await task

    async def _seal(self, item_id: str, rows: list[dict], header: dict | None) -> list[int]:
        if not (self.seal and self.home is not None):
            return []
        from self_learn import workspace

        return await asyncio.to_thread(workspace.append, self.home, item_id, rows, header=header)

    async def _play(self, turn: AskTurn, header: dict | None) -> None:
        stopped = False
        try:
            await self._seal(turn.item, [{"role": "user", "origin": "typed", "kind": "question",
                                          "text": turn.message}], header)
            drafts: list[dict] = []
            for event in self.script:
                if event.get("ev") in ("done", "error") and self.hold:
                    await self._release[turn.item].wait()
                    if turn.item in self.stops:
                        stopped = True
                        break
                event = dict(event)
                if event.get("ev") == "draft":
                    event["draft_id"] = event.get("draft_id") or "drf-" + uuid.uuid4().hex[:8]
                    drafts.append(event)
                self._relay(turn, event)
                await asyncio.sleep(0)
            if stopped:
                await self._seal(turn.item, [{"role": "system", "origin": "system", "kind": "note",
                                              "text": "stopped by you"}], None)
                self._relay(turn, {"ev": "error", "code": "interrupted", "message": "stopped by you",
                                   "fix": None})
                self._end(turn, 7)
                return
            answer = next((e.get("text") for e in self.script if e.get("ev") == "done"), None)
            rows: list[dict] = []
            if isinstance(answer, str):
                rows.append({"role": "agent", "origin": "agent", "kind": "answer", "text": answer,
                             "model": "sandbox-fake", "session": None, "status": "ok"})
            rows += [{"role": "agent", "origin": "agent", "kind": "draft",
                      "draft_id": d["draft_id"], "option": d.get("option"), "text": d.get("text")}
                     for d in drafts]
            if rows:
                await self._seal(turn.item, rows, None)
            self._end(turn, 0)
        except asyncio.CancelledError:
            self._end(turn, None)
            raise

    async def stop(self, item_id: str) -> bool:
        turn = self._turns.get(item_id)
        if turn is None or turn.finished:
            return False
        self.stops.append(item_id)
        self.release(item_id)
        return True

    async def check_login(self) -> LoginCheck:
        self.login_checks += 1
        if self.seal and self.home is not None and self.login.ok:
            from self_learn import ask as sl_ask
            from self_learn.primitives import chrono, fsops

            target = sl_ask.login_ok_path(self.home)
            target.parent.mkdir(parents=True, exist_ok=True)
            # The same cache write the real check makes (ask._write_cache).
            fsops.atomic_write(target, json.dumps({"at": chrono.now_iso()}) + "\n", fsync=False)
        return self.login

    async def shutdown(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()


def build_ask_runner(*, home: Path, publish: Publish, environ: dict[str, str] | None = None) -> AskRunner:
    """The app's runner: the real one, or (``SELF_LEARN_UI_FAKE_ASK=1``,
    the walk world only) the scripted fake writing into that world's
    scratch ledger. Logs one line when the fake is on (§4.7)."""
    e = os.environ if environ is None else environ
    if e.get(FAKE_ASK_ENV) == "1":
        uilog.log(f"{FAKE_ASK_ENV}=1: every ask answers from a scripted fake; no model is called")
        return FakeAskRunner(publish=publish, home=home, seal=True)
    return RealAskRunner(home=home, publish=publish)
