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

========== =====================================================
read       the command
========== =====================================================
attention  ``self-learn attention --json``
list       ``self-learn list --json`` and its flags
========== =====================================================

Reads only. Nothing here writes to the ledger, takes the commit lock,
starts a job or a model call. Requests are answered on their own threads,
a few at a time, beside whatever job the service is running; a read that
raises is that request's failed answer and nothing more. The listener is
gone for a moment whenever the service restarts itself on new code; a
client that finds nobody listening starts the command, as before.

``serve.reads`` (default on) is the switch: off, the service never
listens, and every read is a command again.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import socketserver
import sys
import threading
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


READS: dict[str, Callable[[Path, dict], Any]] = {
    "attention": _read_attention,
    "list": _read_list,
}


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
