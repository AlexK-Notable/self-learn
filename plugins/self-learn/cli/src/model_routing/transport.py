"""One streaming POST. No proxies, redirect handling, implicit retries or error bodies in results."""

from __future__ import annotations

import http.client
import io
import json
import math
import os
import queue
import re
import socket
import ssl
import threading
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import SplitResult, urlsplit

from .redaction import Stream as Scrubber


# Scope the shared opener to one driver, including the compatibility clients.
_hosts: ContextVar[tuple[str, ...]] = ContextVar("driver_hosts", default=())


@contextmanager
def destinations(hosts: tuple[str, ...]) -> Iterator[None]:
    token = _hosts.set(hosts)
    try:
        yield
    finally:
        _hosts.reset(token)


class UndeclaredHost(ValueError):
    pass


def _destination(url: str) -> SplitResult:
    dest = urlsplit(url)
    if (dest.scheme != "https" or not dest.hostname or dest.hostname not in _hosts.get()
            or dest.username is not None or dest.port not in (None, 443)):
        raise UndeclaredHost("The driver has not declared this HTTPS destination.")
    return dest


def remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


class DeadlineReader(io.RawIOBase):
    """The buffer's *source*, below header, chunk-length and SSE parsing."""

    def __init__(self, sock: Any, deadline: float) -> None:
        self.sock = sock
        self.deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        self.sock.settimeout(remaining(self.deadline))
        return self.sock.recv_into(b)


def _dial(host: str, port: int, deadline: float) -> socket.socket:
    """getaddrinfo has no timeout. The resolver only sees the host and port,
    and cannot open a connection after the caller stops waiting."""
    answers: queue.Queue = queue.Queue(maxsize=1)

    def resolve() -> None:
        try:
            answers.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as exc:
            answers.put(exc)

    remaining(deadline)
    threading.Thread(target=resolve, daemon=True, name="account-dns").start()
    try:
        addresses = answers.get(timeout=remaining(deadline))
    except queue.Empty:
        raise TimeoutError from None
    if isinstance(addresses, OSError):
        raise addresses
    error: OSError = OSError("No address available")
    for family, kind, proto, _, address in addresses:
        remaining(deadline)
        try:
            sock = socket.socket(family, kind, proto)
        except OSError as exc:
            error = exc
            continue
        try:
            sock.settimeout(remaining(deadline))
            sock.connect(address)
            return sock
        except OSError as exc:
            sock.close()
            error = exc
    remaining(deadline)
    raise error


class _Connection(http.client.HTTPSConnection):
    def __init__(self, host: str, deadline: float) -> None:
        self.deadline = deadline
        self.context = ssl.create_default_context()
        self.context.set_alpn_protocols(["http/1.1"])
        super().__init__(host, timeout=remaining(deadline), context=self.context)

    def connect(self) -> None:
        raw = _dial(self.host, self.port, self.deadline)
        try:
            raw.settimeout(remaining(self.deadline))
            self.sock = self.context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


@contextmanager
def open_response(
    url: str, headers: dict[str, str], body: dict, deadline: float, reply: Reply
) -> Iterator[http.client.HTTPResponse]:
    if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
        raise RuntimeError("refusing a real connection under pytest")
    dest = _destination(url)
    assert dest.hostname is not None
    conn = _Connection(dest.hostname, deadline)
    try:
        with _post(conn, dest.path, headers, body, deadline, reply) as response:
            yield response
    finally:
        conn.close()


@contextmanager
def _post(
    conn: http.client.HTTPSConnection, path: str, headers: dict[str, str], body: dict, deadline: float, reply: Reply
) -> Iterator[http.client.HTTPResponse]:
    data = json.dumps(body, ensure_ascii=False).encode()
    conn.connect()
    assert conn.sock is not None
    conn.sock.settimeout(remaining(deadline))
    # From this point a lost connection cannot prove the request was unsent.
    if reply.on_send:
        reply.on_send()
    conn.sock.settimeout(remaining(deadline))
    reply.sent = True
    conn.request("POST", path, body=data, headers=headers)
    with _response(conn.sock, deadline) as response:
        yield response


@contextmanager
def _response(sock: Any, deadline: float) -> Iterator[http.client.HTTPResponse]:
    with http.client.HTTPResponse(sock, method="POST") as response:
        response.fp.close()
        response.fp = io.BufferedReader(DeadlineReader(sock, deadline))
        response.begin()
        yield response


def _events(response: Any, deadline: float) -> Iterator[dict]:
    fields = []
    while True:
        remaining(deadline)
        line = response.readline(1_000_001)
        if not line:
            return
        if len(line) > 1_000_000:
            raise ValueError
        line = line.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            fields.append(line[5:].lstrip())
        elif not line and fields:
            event = json.loads(b"\n".join(fields))
            if not isinstance(event, dict):
                raise ValueError
            fields.clear()
            yield event


def retry_delay(headers: Mapping[str, str]) -> float | None:
    for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        if not (value := headers.get(name)):
            continue
        try:
            try:
                seconds = float(value) * scale
            except ValueError:
                if scale != 1:
                    continue
                seconds = max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
            if math.isfinite(seconds) and seconds >= 0:
                return seconds
        except (ValueError, TypeError, OverflowError):
            continue
    return None


@dataclass(repr=False)
class Reply:
    model: str
    sent: bool = False
    status: int | None = None
    code: str | None = None
    reason: str | None = None
    problem: str | None = None
    text: str = ""
    usage: dict[str, Any] | None = None
    visible: bool = False
    retry: bool = True
    delay: float | None = None
    on_send: Callable[[], None] | None = None
    actual_model: str | None = None
    provider_request_id: str | None = None
    session_id: str | None = None
    reported_usd: float | None = None
    reasoning: int | None = None
    reset: float | None = None
    limited_family: str | None = None
    overage: bool = False
    refused_status: int | None = None
    first_refusal: bool = False


def _matches(asked: str, answered: Any) -> bool:
    if asked == answered:
        return True
    if not isinstance(answered, str) or not answered.startswith(asked + "-"):
        return False
    suffix = answered[len(asked) + 1 :]
    if re.fullmatch(r"v?[0-9]+(?:\.[0-9]+)*", suffix):
        return True
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", suffix):
        return False
    try:
        date.fromisoformat(suffix)
        return True
    except ValueError:
        return False


class Stream:
    codes: dict[str, str] = {}

    def __init__(self, model: str, on_event: Callable[[dict], None] | None, cleaner: Scrubber) -> None:
        self.reply = Reply(model)
        self.on_event = on_event
        self.cleaner = cleaner

    def piece(self, value: str, *, final: bool = False) -> None:
        if not isinstance(value, str):
            raise ValueError
        if text := self.cleaner.feed(value, final=final):
            self.reply.text += text
            if self.on_event:
                self.reply.visible = True
                self.on_event({"ev": "delta", "text": text})

    def error(self, code: Any = None) -> str:
        if code is not None:
            if isinstance(code, str) and code in self.codes:
                self.reply.code = code
                return self.codes[code]
            self.reply.code = "unrecognised"
            return "unknown"
        status = self.reply.status or 0
        if status == 429 or status >= 500:
            return "busy"
        return {401: "refused-key", 403: "refused-key", 402: "no-money", 413: "bad-request"}.get(status, "unknown")

    def provider_error(self, error: dict) -> str:
        return self.error(error.get("code"))

    def event(self, event: dict) -> str | None:
        raise NotImplementedError

    def counts(self, usage: dict) -> dict:
        raise NotImplementedError

    def complete(self, result: dict) -> str:
        if not _matches(self.reply.model, result.get("model")):
            self.reply.problem = "unexpected-model"
        else:
            try:
                self.reply.model = self.reply.actual_model = result["model"]
                self.reply.usage = self.counts(result["usage"])
            except (KeyError, AttributeError, TypeError, ValueError):
                self.reply.problem = self.reply.problem or "incomplete-usage"
        return "done"

    def read(self, response: Any, deadline: float) -> str:
        reply = self.reply
        reply.status = response.status
        headers = {k.lower(): v for k, v in response.headers.items()}
        reply.retry = headers.get("x-should-retry", "").strip().lower() != "false"
        reply.delay = retry_delay(headers)
        if response.status != 200:
            try:
                error = json.loads(response.read(65536)).get("error", {})
                return self.provider_error(error)
            except (ValueError, AttributeError):
                return self.error()
        for event in _events(response, deadline):
            if reason := self.event(event):
                return reason
        return "lost"


def send(
    stream: Stream, url: str, headers: dict[str, str], body: dict, deadline: float,
    on_send: Callable[[], None] | None = None,
) -> Reply:
    reply = stream.reply
    reply.on_send = on_send
    try:
        remaining(deadline)
        _destination(url)  # Reject before calling even an injected opener.
        with open_response(
            url, {"Content-Type": "application/json", "Accept": "text/event-stream", **headers}, body, deadline, reply
        ) as response:
            reason = stream.read(response, deadline)
    except UndeclaredHost:
        reason = "undeclared-host"
    except TimeoutError:
        reason = "timed-out"
    except (OSError, http.client.HTTPException):
        reason = "lost"
    except (AttributeError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        reason = "unknown"
    stream.piece("", final=True)
    reply.reason = reason if reason != "done" else None if reply.text.strip() else "no-text"
    return reply
