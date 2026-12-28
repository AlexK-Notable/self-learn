"""Fake HTTPS only. The opener itself cannot connect under pytest."""

import io
import json
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from test_accounts_money import DAY, OPEN, GOOGLE
from test_occasions_billing import home, CallFailed

KEY = "test-" + "q" * 16
OA = dict(
    input_tokens=12000,
    input_tokens_details=dict(cached_tokens=4000, cache_write_tokens=7000),
    output_tokens=1186,
    output_tokens_details=dict(reasoning_tokens=900),
    total_tokens=13186,
)
GG = dict(
    total_input_tokens=62, total_output_tokens=171, total_thought_tokens=297, total_cached_tokens=50, total_tokens=530
)


def start(text=None, index=0, kind="model_output"):
    return dict(
        event_type="step.start",
        index=index,
        step=dict(type=kind, content=[] if text is None else [dict(type="text", text=text)]),
    )


def delta(text, index=0):
    return dict(event_type="step.delta", index=index, delta=dict(type="text", text=text))


def complete(account, counts):
    if account == "openai":
        return dict(type="response.completed", response=dict(status="completed", model=OPEN, usage=counts))
    return dict(event_type="interaction.completed", interaction=dict(status="completed", model=GOOGLE, usage=counts))


@pytest.fixture
def wire(home, monkeypatch):
    from self_learn.accounts import https, money, openai, gemini

    sent = []

    def run(account, events, status=200, instructions="return JSON", headers=None, **options):
        monkeypatch.setenv(f"SELF_LEARN_{account.upper()}_API_KEY", KEY)
        client, model = (openai, OPEN) if account == "openai" else (gemini, GOOGLE)
        token = money.reserve(home, "reader", model, max(1000, len((instructions + "question").encode())), DAY, account=account)
        seen = []

        @contextmanager
        def fake(url, head, body, deadline, reply):
            reply.sent = True
            sent.append((url, head, body))
            data = (
                "".join("data: " + json.dumps(e) + "\r\n\r\n" for e in events) if status == 200 else json.dumps(events)
            )
            yield SimpleNamespace(
                status=status,
                headers=headers or {},
                read=io.BytesIO(data.encode()).read,
                readline=io.BytesIO(data.encode()).readline,
            )

        monkeypatch.setattr(https, "open_response", fake)
        reply = client.send(
            token, instructions, "question", wants_json=True, deadline=time.monotonic() + 3, on_event=seen.append, **options
        )
        money.finish(home, token, reply, DAY)
        row = json.loads(money._path(home, account).read_text())["2026-12"]
        return reply, "".join(e["text"] for e in seen), sent[-1], row, token.id

    return run


@pytest.mark.parametrize("initial", ["{", None])
def test_google(wire, initial):
    r, seen, (url, head, body), row, key = wire(
        "gemini",
        [
            start("private", 0, "thought"),
            delta("more private", 0),
            start(initial, 1),
            delta('"a":1}' if initial else '{"a":1}', 1),
            complete("gemini", GG),
        ],
    )
    assert seen == r.text == '{"a":1}' and not r.reason and r.visible
    assert url == "https://generativelanguage.googleapis.com/v1beta/interactions"
    assert head["x-goog-api-key"] == KEY and head["Api-Revision"] == "2026-05-20"
    assert body == dict(
        input="question",
        system_instruction="return JSON",
        model=GOOGLE,
        stream=True,
        store=False,
        service_tier="standard",
        cache_control={"mode": "off"},
        generation_config={"thinking_level": "medium", "max_output_tokens": 60000},
    )
    assert row["api"]["usd"] == pytest.approx((12 * 1.5 + 50 * 0.075 + 468 * 7.5) / 1e6) and key not in row["open"]


@pytest.mark.parametrize("instructions", ["answer", "use JSON"])
def test_openai(wire, instructions):
    r, seen, (url, head, body), row, key = wire(
        "openai",
        [{"type": "response.output_text.delta", "delta": p} for p in ("before " + KEY[:9], KEY[9:] + " after")]
        + [complete("openai", OA)],
        instructions=instructions,
    )
    assert seen == r.text == "before [key] after" and not r.reason
    assert url == "https://api.openai.com/v1/responses" and head["Authorization"] == "Bearer " + KEY
    assert body.pop("text", None) == ({"format": {"type": "json_object"}} if "JSON" in instructions else None)
    assert body == dict(
        input=[dict(role="developer", content=instructions), dict(role="user", content="question")],
        store=False,
        model=OPEN,
        stream=True,
        service_tier="default",
        max_output_tokens=60000,
        reasoning={"effort": "medium"},
        prompt_cache_options={"mode": "explicit"},
    )
    assert (
        row["api"]["usd"] == pytest.approx((1000 * 2 + 7000 * 2.5 + 4000 * 0.1 + 1186 * 10) / 1e6)
        and key not in row["open"]
    )


@pytest.mark.parametrize(
    "account,status,code,reason,refund",
    [
        ("openai", 429, "credit_balance_exhausted", "no-money", False),
        ("openai", 401, "mystery", "unknown", False),
        ("openai", 503, None, "busy", False),
        ("gemini", 402, "payment_required", "no-money", True),
        ("gemini", 500, "safety", "blocked", True),
        ("gemini", 429, "quota_exceeded", "quota", True),
        ("gemini", 503, None, "busy", True),
        ("gemini", 307, None, "unknown", False),
    ],
)
def test_http_error(wire, account, status, code, reason, refund):
    r, text, _, row, key = wire(
        account,
        {"error": {"code": code, "message": KEY + " private prompt"}},
        status,
        headers={"Retry-After-Ms": "90000", "Retry-After": "3", "Location": KEY},
    )
    assert r.reason == reason and r.status == status and r.delay == 90 and not text
    assert (key not in row["open"]) == refund
    assert ("provider_limit" in row) == (reason == "no-money")
    assert KEY not in repr((r, row)) and "private prompt" not in repr(r)


@pytest.mark.parametrize(
    "account,events,reason",
    [
        ("gemini", [start("{"), dict(event_type="error", error=dict(code="aborted", message=KEY))], "busy"),
        ("gemini", [start("{")], "lost"),
        (
            "gemini",
            [start("{"), dict(event_type="interaction.completed", interaction={"status": "incomplete"})],
            "cut-off",
        ),
        ("openai", [dict(type="error", code="server_error", message=KEY)], "busy"),
        ("openai", [dict(type="response.refusal.delta", delta=KEY)], "blocked"),
        (
            "openai",
            [dict(type="response.incomplete", response={"incomplete_details": {"reason": "content_filter"}})],
            "blocked",
        ),
        (
            "openai",
            [dict(type="response.incomplete", response={"incomplete_details": {"reason": "max_output_tokens"}})],
            "cut-off",
        ),
        ("openai", [dict(type="response.failed", response={"error": {"code": "model_not_found"}})], "no-model"),
        ("openai", [dict(type="a_future_event")], "unknown"),
    ],
)
def test_stream_failure(wire, account, events, reason):
    r, text, _, row, key = wire(account, events)
    assert r.reason == reason and key in row["open"] and KEY not in repr(r)
    if account == "gemini":
        assert text == "{" and r.visible


@pytest.mark.parametrize(
    "account,counts,reason",
    [
        ("gemini", dict(GG, total_tokens=12), "usage"),
        ("gemini", dict(GG, total_tool_use_tokens=3, total_tokens=533), "tool"),
        ("openai", dict(OA, input_tokens_details={"cached_tokens": 0}), "usage"),
        (
            "openai",
            dict(
                OA,
                input_tokens_details=dict(
                    OA["input_tokens_details"], cache_write_tokens_details=dict(ttl_30m_tokens=0, ttl_12h_tokens=7000)
                ),
            ),
            "12h",
        ),
    ],
)
def test_incomplete_usage(wire, account, counts, reason):
    r, _, _, row, key = wire(
        account,
        ([start("ok")] if account == "gemini" else [{"type": "response.output_text.delta", "delta": "ok"}])
        + [complete(account, counts)],
    )
    assert r.text == "ok" and key in row["open"]
    assert reason in row["kept"][key]["reason"] and row["kept"][key]["at"].startswith("2026-12-27")


def test_transport_fuse(monkeypatch):
    from self_learn.accounts import https

    monkeypatch.setattr(https.http.client.HTTPSConnection, "connect", lambda *a: pytest.fail("opened"))
    with pytest.raises(RuntimeError, match="pytest"):
        with https.open_response("https://example.invalid", {}, {}, time.monotonic() + 10, https.Reply(OPEN)):
            pytest.fail("opened")


def test_trickle(monkeypatch):
    from self_learn.accounts import https

    ticks = iter([2, 3, 5, 6])
    monkeypatch.setattr(https.time, "monotonic", lambda: next(ticks))
    limits = []
    sock = SimpleNamespace(settimeout=limits.append, recv_into=lambda buf: 1)
    stream = https.DeadlineReader(sock, 5)
    with pytest.raises(TimeoutError):
        for _ in range(3):
            stream.readinto(bytearray(2))
    assert limits == [3, 2]


@pytest.mark.parametrize("prefix", [b"HTTP/1.1 200 OK\r\nX-Test: ", b"HTTP/1.1 200 OK\r\n\r\ndata: "])
def test_unfinished_line(monkeypatch, prefix):
    from self_learn.accounts import https

    elapsed = [0]

    def recv(buf):
        if elapsed[0] > 10:
            pytest.fail("the socket outlived its deadline")
        data = prefix if not elapsed[0] else b"a"
        buf[: len(data)] = data
        elapsed[0] += 1
        return len(data)

    limits = []
    sock = SimpleNamespace(makefile=lambda *a: io.BytesIO(), settimeout=limits.append, recv_into=recv)
    monkeypatch.setattr(https, "time", SimpleNamespace(monotonic=lambda: elapsed[0]))
    with pytest.raises(TimeoutError):
        with https._response(sock, 4) as response:
            list(https._events(response, 4))
    assert limits == [4, 3, 2, 1]


def test_bytes_bound_before_send(home, monkeypatch):
    from self_learn.accounts import money, openai, https

    monkeypatch.setenv("SELF_LEARN_OPENAI_API_KEY", KEY)
    token = money.reserve(home, "reader", OPEN, 2, DAY, account="openai")
    monkeypatch.setattr(https, "open_response", lambda *a: pytest.fail("unbooked bytes sent"))
    with pytest.raises(CallFailed):
        openai.send(token, "a", "🐙", wants_json=False, deadline=time.monotonic() + 3)


@pytest.mark.parametrize("account", ["gemini", "openai"])
@pytest.mark.parametrize(
    "suffix, accept",
    [
        ("-2026-12-25", True),
        ("-001", True),
        ("-v2", True),
        ("-larger", False),
        ("-001-more", False),
        ("-2026-18-01", False),
    ],
)
def test_model_suffix(wire, account, suffix, accept):
    oa = account == "openai"
    end = complete(account, OA if oa else GG)
    end["response" if oa else "interaction"]["model"] += suffix
    event = {"type": "response.output_text.delta", "delta": "OK"} if oa else start("OK")
    reply, _, _, row, k = wire(account, [event, end])
    if accept:
        assert not reply.problem and k not in row["open"]
        assert row["api"]["usd"] == pytest.approx(
            (1000 * 2 + 7000 * 2.5 + 4000 * 0.1 + 1186 * 10 if oa else 12 * 1.5 + 50 * 0.075 + 468 * 7.5) / 1e6
        )
    else:
        assert reply.problem == "unexpected-model" and k in row["open"]


@pytest.mark.parametrize(
    "code,reason", [(None, "bad-request"), ("rate_limit_exceeded", "busy"), ("unknown", "unknown")]
)
def test_openai_error_type(wire, code, reason):
    reply, _, _, row, k = wire(
        "openai", {"error": {"code": code, "type": "invalid_request_error", "message": KEY}}, 400
    )
    assert reply.reason == reason and k in row["open"]


@pytest.mark.parametrize("failure", ["dns", "connect", "request"])
def test_request_start_is_the_commit_point(home, monkeypatch, failure):
    from self_learn.accounts import money, https, openai

    monkeypatch.setenv("SELF_LEARN_OPENAI_API_KEY", KEY)
    token = money.reserve(home, "reader", OPEN, 100, DAY, account="openai")
    calls = []

    class Connection:
        sock = SimpleNamespace(settimeout=lambda _: None)

        def connect(self):
            calls.append("connect")
            if failure == "dns":
                import socket

                raise socket.gaierror
            if failure == "connect":
                raise ConnectionRefusedError

        def request(self, *a, **kw):
            calls.append("request")
            raise ConnectionResetError

    @contextmanager
    def fake(url, head, body, deadline, reply):
        with https._post(Connection(), "/", head, body, deadline, reply) as response:
            yield response

    monkeypatch.setattr(https, "open_response", fake)
    reply = openai.send(token, "answer", "question", wants_json=False, deadline=time.monotonic() + 2)
    money.finish(home, token, reply, DAY)
    row = json.loads(money._path(home, "openai").read_text())["2026-12"]
    assert calls == (["connect", "request"] if failure == "request" else ["connect"])
    assert reply.reason == "lost" and reply.sent == (failure == "request")
    assert (token.id in row["open"]) == reply.sent


def test_dns_time_is_bounded(monkeypatch):
    import threading
    import socket
    from self_learn.accounts import https

    release = threading.Event()
    finished = threading.Event()

    def resolve(*args, **kwargs):
        release.wait(2)
        finished.set()
        return []

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    start_time = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            https._dial("example.invalid", 443, start_time + 0.08)
        assert time.monotonic() - start_time < 1
    finally:
        release.set()
    assert finished.wait(1)


def test_addresses_share_one_deadline(monkeypatch):
    import socket
    from self_learn.accounts import https

    now = [0]
    seen = []

    class Socket:
        def __init__(self, *args):
            pass

        def settimeout(self, limit):
            seen.append(limit)

        def connect(self, address):
            now[0] += 2
            raise ConnectionRefusedError()

        def close(self):
            pass

    monkeypatch.setattr(https, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(1, 1, 0, "", ("127.0.0.1", 443))] * 4)
    monkeypatch.setattr(socket, "socket", Socket)
    with pytest.raises(TimeoutError):
        https._dial("example.invalid", 443, 4)
    assert seen == [4, 2]


def test_openai_explicit_breakpoints_preserve_roles_and_text(wire):
    instructions = "Shared instructions. " * 600
    events = [dict(type="response.output_text.delta", delta="ok"), complete("openai", OA)]
    _, _, (_, _, body), _, _ = wire("openai", events, instructions=instructions, cache_prefix="ques")
    mark = {"mode": "explicit"}
    assert body["prompt_cache_options"] == mark
    assert body["input"] == [
        dict(role="developer", content=[dict(type="input_text", text=instructions, prompt_cache_breakpoint=mark)]),
        dict(role="user", content=[dict(type="input_text", text="ques", prompt_cache_breakpoint=mark),
                                   dict(type="input_text", text="tion")]),
    ]
    _, _, (_, _, single), _, _ = wire("openai", events, instructions=instructions)
    assert single["input"] == [dict(role="developer", content=instructions), dict(role="user", content="question")]


@pytest.mark.parametrize("instructions,prefix", [("", "ques"), ("Shared. " * 600, "question")],
                         ids=["empty-instructions", "whole-prompt"])
def test_openai_empty_instructions_or_whole_prompt(wire, instructions, prefix):
    events = [dict(type="response.output_text.delta", delta="ok"), complete("openai", OA)]
    reply, _, (_, _, body), _, _ = wire("openai", events, instructions=instructions, cache_prefix=prefix)
    assert reply.text == "ok"
    developer = [dict(type="input_text", text=instructions, prompt_cache_breakpoint={"mode": "explicit"})] if instructions else ""
    assert body["input"] == [dict(role="developer", content=developer), dict(role="user", content="question")]


def test_openai_mismatched_short_write_keeps_booking(wire):
    detail = dict(OA["input_tokens_details"], cache_write_tokens_details=dict(ttl_30m_tokens=6999, ttl_12h_tokens=0))
    reply, _, _, row, key = wire("openai", [
        dict(type="response.output_text.delta", delta="ok"), complete("openai", dict(OA, input_tokens_details=detail))
    ])
    assert reply.text == "ok" and reply.usage is None
    assert key in row["open"] and row["kept"][key]["reason"] == "incomplete-usage"
