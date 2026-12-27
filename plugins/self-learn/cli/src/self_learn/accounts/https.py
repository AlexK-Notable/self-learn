"""One streaming POST. No proxies, redirect handling, implicit retries or error bodies in results."""

from __future__ import annotations

import http.client
import io
import json
import math
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

from . import keys, money
from .errors import CallFailed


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


@contextmanager
def open_response(url: str, headers: dict[str, str], body: dict, deadline: float) -> Iterator[http.client.HTTPResponse]:
    if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
        raise RuntimeError("refusing a real connection under pytest")
    dest = urlsplit(url)
    if dest.scheme != "https" or dest.hostname not in ("api.openai.com", "generativelanguage.googleapis.com"):
        raise ValueError("unknown provider")
    # Keep ownership of the socket through the last read, including HTTP/1.0
    # and Connection: close. HTTPResponse normally uses a buffered makefile.
    conn = http.client.HTTPSConnection(dest.hostname, timeout=remaining(deadline))
    try:
        data = json.dumps(body, ensure_ascii=False).encode()
        conn.connect()
        assert conn.sock is not None
        conn.sock.settimeout(remaining(deadline))
        conn.request("POST", dest.path, body=data, headers=headers)
        with _response(conn.sock, deadline) as response:
            yield response
    finally:
        conn.close()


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


@dataclass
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


class Stream:
    codes: dict[str, str] = {}

    def __init__(self, model: str, on_event: Callable[[dict], None] | None) -> None:
        self.reply = Reply(model)
        self.on_event = on_event
        self.cleaner = keys.Stream()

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

    def event(self, event: dict) -> str | None:
        raise NotImplementedError

    def counts(self, usage: dict) -> dict:
        raise NotImplementedError

    def complete(self, result: dict) -> str:
        if result.get("model") != self.reply.model:
            self.reply.problem = "unexpected-model"
        else:
            try:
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
                code = json.loads(response.read(65536)).get("error", {}).get("code")
            except (ValueError, AttributeError):
                code = None
            return self.error(code)
        for event in _events(response, deadline):
            if reason := self.event(event):
                return reason
        return "lost"


def send(
    stream: Stream, token: money.Token, url: str, headers: dict[str, str], body: dict, deadline: float, account: str
) -> Reply:
    reply = stream.reply
    if not keys.get(keys.ACCOUNT[account]) or not money.booked(token, account):
        raise CallFailed("This call has no booking or API key.", environment=True)
    money.take(token, account)
    try:
        remaining(deadline)
        reply.sent = True  # once the transport has it, a lost connection proves nothing
        with open_response(
            url, {"Content-Type": "application/json", "Accept": "text/event-stream", **headers}, body, deadline
        ) as response:
            reason = stream.read(response, deadline)
    except TimeoutError:
        reason = "timed-out"
    except (OSError, http.client.HTTPException):
        reason = "lost"
    except (AttributeError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        reason = "unknown"
    stream.piece("", final=True)
    reply.reason = reason if reason != "done" else None if reply.text.strip() else "no-text"
    return reply
