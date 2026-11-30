"""The host service's read listener (S-207, 02 §3a.10b): the service
gathers, a page asks.

The web UI shows what the ledger holds; gathering it is not its job. It
used to start ``self-learn <command> --json`` for every read, about 0.2 s
of start-up each time before any work, and for the inbox's list it had
taken to calling the reader inside its own process. The host service is
already running, already has the code loaded, and picks up new code by
itself between jobs: it answers the reads instead, over a socket only
this user can open (:mod:`reads_wire`).

Each read here is the value its command prints as JSON, made by the same
function, so the two cannot answer differently:

=========== ====================================================
read        the command
=========== ====================================================
attention   ``self-learn attention --json``
list        ``self-learn list --json`` and its flags
status      ``self-learn status --json`` (``fast``: ``--fast``)
report      ``self-learn report --json --no-flush``
mine-status ``self-learn mine status --json``
config      ``self-learn config get --json``
locate      ``self-learn read locate`` (where one lesson lives)
record      ``self-learn read record`` (one lesson's whole page)
lessons     ``self-learn read lessons`` (many lessons at once)
buckets     ``self-learn read buckets`` (every bucket)
bucket      ``self-learn read bucket`` (one bucket and its clusters)
=========== ====================================================

``self-learn read NAME --args JSON`` prints any read above, made by
:func:`answer_without_upkeep`; the last five have no other command.

Reads only. No read writes to the ledger, takes the commit lock, starts a
job or a model call. One piece of upkeep rides on the ``report`` read,
because it used to ride on the ``report`` command: usage events that wait
in the spool are filed (:func:`_file_usage_if_due`), by a
``telemetry flush`` command of its own, at most once every ten minutes
and only while someone is reading the report.

Requests are answered on their own threads,
a few at a time, beside whatever job the service is running; a read that
raises is that request's failed answer and nothing more. The listener is
gone for a moment whenever the service restarts itself on new code; a
client that finds nobody listening starts the command, as before.

``serve.reads`` (default on) is the switch: off, the service never
listens, and every read is a command again.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import socket
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import reads_wire as wire

#: Requests answered at once. More wait their turn for a moment and are
#: then told to ask the command.
MAX_AT_ONCE = 4
_TURN_WAIT_SECS = 5.0
_REQUEST_TIMEOUT_SECS = 5.0


class ReadRefused(Exception):
    """A read that cannot be made, with the kind the answer carries."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


# ------------------------------------------------------------------ the reads


def _flag(args: dict, name: str) -> bool:
    value = args.get(name, False)
    if not isinstance(value, bool):
        raise ReadRefused(wire.KIND_BAD_REQUEST, f"{name} must be true or false")
    return value


def _text(args: dict, name: str) -> str | None:
    value = args.get(name)
    if value is not None and not isinstance(value, str):
        raise ReadRefused(wire.KIND_BAD_REQUEST, f"{name} must be text")
    return value


def _only(args: dict, *known: str) -> None:
    extra = sorted(set(args) - set(known))
    if extra:
        # A newer client asking for something this code does not know:
        # the command it would start understands it or refuses it itself.
        raise ReadRefused(wire.KIND_BAD_REQUEST, f"unknown argument {extra[0]}")


def _gate(home: Path) -> None:
    """The command's own check of the ledger folder (``cli._home_gate``):
    a folder that is missing or is not a repository refuses, in the
    command's words; one never initialised still answers."""
    from .ledger import home_state, home_state_message

    state = home_state(home)
    if state not in ("ok", "uninitialized"):
        raise ReadRefused(wire.KIND_NO_HOME, f"self-learn: {home_state_message(state, home)}")


def _read_attention(home: Path, args: dict) -> Any:
    """``attention --json``. The reader never raises: a failed read is its
    own ``state: broken`` document, which is data."""
    _only(args)
    from . import attention

    return attention.read(home)


def _read_list(home: Path, args: dict) -> Any:
    """``list --json [--include-deferred] [--surface-fill] [--id ID]
    [--surface-fill-id ID]``."""
    _only(args, "include_deferred", "surface_fill", "record_id", "surface_fill_id")
    options = {
        "include_deferred": _flag(args, "include_deferred"),
        "surface_fill": _flag(args, "surface_fill"),
        "record_id": _text(args, "record_id"),
        "surface_fill_id": _text(args, "surface_fill_id"),
    }
    _gate(home)
    from . import cli

    return cli.list_json(home, **options)


def _own_ledger(home: Path) -> None:
    """Refuse a read that uses this process's own cache folder (the
    worker's and the miner's journals are found through the environment,
    not through *home*) when the environment names another ledger than
    the one served. The command, started with the right environment,
    answers instead."""
    from .ledger import resolve_home

    if Path(resolve_home()).expanduser().resolve() != Path(home).expanduser().resolve():
        raise ReadRefused(wire.KIND_WRONG_HOME, "this process's environment names another ledger")


def _read_status(home: Path, args: dict) -> Any:
    """``status --json``, or with ``fast`` ``status --json --fast``."""
    _only(args, "fast")
    from . import cli

    if _flag(args, "fast"):
        # The fast form prints its payload whatever the folder's state and
        # exits non-zero on a folder nobody can use; a caller of the
        # command then has only the error.
        data = cli.status_fast_data(home)
        if data.get("home_state") not in ("ok", "uninitialized"):
            _gate(home)
        return data
    _gate(home)
    _own_ledger(home)
    return cli.status_json(home)


def _read_report(home: Path, args: dict) -> Any:
    """``report --json --no-flush``: what is already filed, counted, with
    ``telemetry_filing`` saying what waits."""
    _only(args)
    _gate(home)
    _own_ledger(home)
    from . import report

    data = json.loads(report.render_json(report.gather(home, flush_state="not-attempted")))
    _file_usage_if_due(home, data)
    return data


def _read_mine_status(home: Path, args: dict) -> Any:
    """``mine status --json``."""
    _only(args)
    _own_ledger(home)
    from . import cli

    return cli.mine_status_json()


def _read_config(home: Path, args: dict) -> Any:
    """``config get --json``: every setting, as this service sees it."""
    _only(args)
    _own_ledger(home)
    from . import cli

    return cli.config_rows(home)


# ----------------------------------------------- the lesson page's reads
#
# What the web UI used to read out of the ledger folder itself to show a
# lesson (S-NEXT-host-reads-3; `record_page`). Unlike the reads above, these
# have no older command of their own: `self-learn read <name>` prints them.
#
# None of them applies `_gate`: the UI code they replace answered "no such
# lesson" (or no buckets) for a ledger folder that is missing or is not a
# repository, and so do they. The one part that is a command's answer, the
# queue rows inside `record`, carries that command's own refusal instead
# (`record_page._queue`). None applies `_own_ledger` either: they read only
# under *home* (and, inside the queue rows, what the `list` read reads,
# which does not apply it), never this process's cache folder.


def _record_id(args: dict) -> str:
    value = _text(args, "record_id")
    if value is None:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "record_id is required")
    return value


def _record_ids(args: dict) -> list[str]:
    value = args.get("record_ids")
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ReadRefused(wire.KIND_BAD_REQUEST, "record_ids must be a list of text")
    return value


def _read_locate(home: Path, args: dict) -> Any:
    """Where one lesson lives, or null."""
    _only(args, "record_id")
    from . import record_page

    return record_page.location(home, _record_id(args))


def _read_record(home: Path, args: dict) -> Any:
    """Everything one lesson's page shows, or null (`record_page.
    record_page`); ``queue: false`` leaves out the queue rows."""
    _only(args, "record_id", "queue")
    queue = _flag(args, "queue") if "queue" in args else True
    from . import record_page

    return record_page.record_page(home, _record_id(args), queue=queue)


def _read_lessons(home: Path, args: dict) -> Any:
    """Many lessons at once (`record_page.lessons`)."""
    _only(args, "record_ids", "records", "proposals")
    from . import record_page

    return record_page.lessons(home, _record_ids(args), records=_flag(args, "records"),
                               proposals=_flag(args, "proposals"))


def _read_buckets(home: Path, args: dict) -> Any:
    """Every bucket (`record_page.bucket_rows`)."""
    _only(args)
    from . import record_page

    return record_page.bucket_rows(home)


def _read_bucket(home: Path, args: dict) -> Any:
    """One bucket with its merge clusters, or null."""
    _only(args, "scope", "name")
    scope, name = _text(args, "scope"), _text(args, "name")
    if scope is None or name is None:
        raise ReadRefused(wire.KIND_BAD_REQUEST, "scope and name are required")
    from . import record_page

    return record_page.bucket_page(home, scope, name)


READS: dict[str, Callable[[Path, dict], Any]] = {
    "attention": _read_attention,
    "list": _read_list,
    "status": _read_status,
    "report": _read_report,
    "mine-status": _read_mine_status,
    "config": _read_config,
    "locate": _read_locate,
    "record": _read_record,
    "lessons": _read_lessons,
    "buckets": _read_buckets,
    "bucket": _read_bucket,
}


# ------------------------------------------------------- filing usage events
#
# `report` is a flushing verb (11 §4.2): run as a command it files the usage
# events that wait in the spool before it counts them. The read above does
# not, so that reading never writes; this is where the filing went. It is a
# `telemetry flush` command, not a call: the flush commits to the ledger
# under the commit lock and pushes, and a command does that exactly as it
# always has, beside whatever job this process is running, and can be
# stopped if the push hangs.

USAGE_FILING_EVERY_SECS = 600.0
_USAGE_FILING_TIMEOUT_SECS = 120.0
_usage_clock = time.monotonic
_USAGE_DUE_LOCK = threading.Lock()
_USAGE_FILING_LOCK = threading.Lock()
_usage_last_started: dict[str, float] = {}
#: Off inside ``self-learn read``: a command that only reads must not file
#: anything, and a process that ends as soon as it has printed is no place
#: to start a filing that commits and pushes.
_UPKEEP: contextvars.ContextVar[bool] = contextvars.ContextVar("self_learn_reads_upkeep", default=True)


def _run_flush(home: Path) -> str | None:
    """One ``telemetry flush`` for *home*; ``None`` when it worked, else
    one line. The one call the tests stub."""
    env = dict(os.environ, SELF_LEARN_HOME=str(home))
    try:
        done = subprocess.run(
            [sys.executable, "-m", "self_learn.cli", "telemetry", "flush"],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=_USAGE_FILING_TIMEOUT_SECS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"{type(exc).__name__}: {exc}"[:300]
    if done.returncode == 0:
        return None
    last = (done.stderr or "").strip().splitlines()[-1:] or [""]
    return f"exit {done.returncode}: {last[0]}"[:300]


def _file_usage(home: Path) -> None:
    if not _USAGE_FILING_LOCK.acquire(blocking=False):
        return  # one is running
    try:
        problem = _run_flush(home)
        if problem:
            print(f"serve: usage events were not filed: {problem}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - upkeep never takes a thread down loudly
        print(f"serve: usage events were not filed: {type(exc).__name__}: {exc}", file=sys.stderr)
    finally:
        _USAGE_FILING_LOCK.release()


def _file_usage_if_due(home: Path, report_data: object) -> bool:
    """Start filing, on a thread of its own, when *report_data* says events
    wait and the last attempt for *home* is old enough. True when started.
    Never raises, and never delays the answer. Never in ``self-learn
    read`` (:func:`answer_without_upkeep`)."""
    if not _UPKEEP.get():
        return False
    try:
        filing =report_data.get("telemetry_filing") if isinstance(report_data, dict) else None
        if not isinstance(filing, dict) or not filing.get("waiting"):
            return False
        key = str(home)
        with _USAGE_DUE_LOCK:
            now = _usage_clock()
            last = _usage_last_started.get(key)
            if last is not None and now - last < USAGE_FILING_EVERY_SECS:
                return False
            _usage_last_started[key] = now
        threading.Thread(target=_file_usage, args=(home,), name="self-learn-file-usage", daemon=True).start()
        return True
    except Exception:  # noqa: BLE001
        return False


def answer(home: Path, request: object) -> dict:
    """The answer to one decoded request. Never raises."""
    try:
        if not isinstance(request, dict) or request.get("v") != wire.VERSION:
            raise ReadRefused(wire.KIND_BAD_REQUEST, "not a request this listener understands")
        asked_home, name, args = request.get("home"), request.get("read"), request.get("args", {})
        if not isinstance(asked_home, str) or not isinstance(name, str) or not isinstance(args, dict):
            raise ReadRefused(wire.KIND_BAD_REQUEST, "home and read must be text, args an object")
        if Path(asked_home).expanduser().resolve() != Path(home).expanduser().resolve():
            raise ReadRefused(wire.KIND_WRONG_HOME, "this service serves another ledger")
        reader = READS.get(name)
        if reader is None:
            raise ReadRefused(wire.KIND_UNKNOWN_READ, f"no read named {name}")
        data = reader(Path(home), args)
        # As the command's JSON would parse: the same types, nothing shared.
        return {"v": wire.VERSION, "ok": True, "data": json.loads(json.dumps(data, ensure_ascii=False))}
    except ReadRefused as exc:
        return {"v": wire.VERSION, "ok": False, "kind": exc.kind, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - one request's failure, never the service's
        return {"v": wire.VERSION, "ok": False, "kind": wire.KIND_FAILED,
                "error": f"the read failed: {type(exc).__name__}: {exc}"[:500]}


def answer_without_upkeep(home: Path, request: object) -> dict:
    """:func:`answer`, made exactly as the listener makes it, but with no
    upkeep beside it (no usage filing after a ``report`` read): what
    ``self-learn read`` prints. Never raises."""
    token = _UPKEEP.set(False)
    try:
        return answer(home, request)
    finally:
        _UPKEEP.reset(token)


# --------------------------------------------------------------- the listener


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server: _Server = self.server  # type: ignore[assignment]
        sock: socket.socket = self.request
        try:
            sock.settimeout(_REQUEST_TIMEOUT_SECS)
            line = wire.read_line(sock, wire.MAX_REQUEST_BYTES)
            if line is None:
                return
            try:
                request = json.loads(line)
            except ValueError:
                request = None
            if not server.turns.acquire(timeout=_TURN_WAIT_SECS):
                reply = {"v": wire.VERSION, "ok": False, "kind": wire.KIND_BUSY, "error": "busy"}
            else:
                try:
                    reply = answer(server.home, request)
                finally:
                    server.turns.release()
            sock.settimeout(30.0)
            sock.sendall(wire.encode(reply))
        except Exception:  # noqa: BLE001 - a client that went away is not news
            pass


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, where: str, home: Path) -> None:
        self.home = home
        self.turns = threading.BoundedSemaphore(MAX_AT_ONCE)
        super().__init__(where, _Handler)

    def handle_error(self, request: Any, client_address: Any) -> None:  # noqa: ARG002
        pass  # `_Handler.handle` already swallowed everything it could


class Listener:
    """A running listener. :meth:`close` stops it and removes its socket."""

    def __init__(self, server: _Server, path: Path) -> None:
        self._server = server
        self.path = path
        self._thread = threading.Thread(target=server.serve_forever, name="self-learn-reads",
                                        kwargs={"poll_interval": 0.5}, daemon=True)
        self._thread.start()

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._server.shutdown()
        with contextlib.suppress(Exception):
            self._server.server_close()
        with contextlib.suppress(OSError):
            self.path.unlink()


def _switch_on(home: Path) -> bool:
    """The ``serve.reads`` setting; one that cannot be read is on, as the
    default is."""
    try:
        from . import settings

        value, _source = settings.resolve_setting(home, settings.by_name("serve.reads"))
        return bool(value)
    except Exception:  # noqa: BLE001
        return True


def _someone_listens(where: str) -> bool:
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(wire.CONNECT_TIMEOUT_SECS)
        probe.connect(where)
        return True
    except OSError:
        return False
    finally:
        probe.close()


def start(home: Path | str) -> Listener | None:
    """Start listening for *home*, or return ``None`` and say why on
    stderr: the setting is off, the platform has no Unix sockets, another
    process already listens there, or the socket could not be made. The
    service runs the same either way. Never raises."""
    home = Path(home)
    if os.name == "nt" or not hasattr(socket, "AF_UNIX"):
        return None
    try:
        if not _switch_on(home):
            return None
        path = wire.socket_path(home)
        path.parent.mkdir(parents=True, exist_ok=True)
        with wire.address(path) as where:
            if where is None:
                print(f"serve: not answering reads: no socket address for {path}", file=sys.stderr)
                return None
            if path.exists() or path.is_symlink():
                if _someone_listens(where):
                    print(f"serve: not answering reads: another process listens on {path}", file=sys.stderr)
                    return None
                path.unlink()  # left by a process that is gone
            # Made private from its first instant: the folder's other
            # entries are this user's already, and the mask covers the gap
            # between bind and chmod.
            mask = os.umask(0o177)
            try:
                server = _Server(where, home)
            finally:
                os.umask(mask)
        os.chmod(path, 0o600)
        return Listener(server, path)
    except Exception as exc:  # noqa: BLE001 - the scheduler matters more than the listener
        print(f"serve: not answering reads: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None
