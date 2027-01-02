"""The OpenRouter route against made-up replies. Nothing here can connect."""

import io
import json
from contextlib import contextmanager
from dataclasses import fields, is_dataclass
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

import model_routing as mr
from model_routing import booking, prices, redaction, transport
from model_routing.drivers import openrouter
from model_routing.ports import Clock, Denial, Permit, Settlement
from test_routing_contract import WORK

MODEL, THERE = "meta/muse-ember-1.1", "google-vertex/global"
DATED = "meta/muse-ember-1.1-20261208"
KEY = "sk-or-v1-" + "5e1f" * 8
PROMPT = "a private question"
NOW = datetime(2027, 1, 3, tzinfo=timezone.utc)
GENERATION = "gen-1795430642-6gWd5yqNOcR4rpmZj49T"
USAGE = {
    "prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500, "cost": 0.000175, "is_byok": False,
    "prompt_tokens_details": {"cached_tokens": 200, "audio_tokens": 0},
    "completion_tokens_details": {"reasoning_tokens": 250},
}
ROUTING = {
    "requested": MODEL, "strategy": "direct", "region": "iad", "attempt": 1, "is_byok": False,
    "endpoints": {"total": 3, "available": [
        {"provider": "Azure", "model": DATED, "selected": False},
        {"provider": "Google", "model": DATED, "selected": True},
    ]},
}


def chunk(text="", finish=None, **more):
    return {"id": GENERATION, "object": "chat.completion.chunk", "model": MODEL, "provider": "Google",
            "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish}], **more}


def answer(*texts, usage=USAGE, routing=ROUTING, finish="stop"):
    return [*map(chunk, texts), chunk(finish=finish),
            chunk(finish=finish, usage=usage, openrouter_metadata=routing)]


def stream(events, end="data: [DONE]\n\n"):
    return ": OPENROUTER PROCESSING\n\n" + "".join(f"data: {json.dumps(e)}\n\n" for e in events) + end


class App(Clock):
    """A small program with one booked OpenRouter route and a local one behind it."""

    def __init__(self):
        self.binding = dict(model=MODEL, endpoint_tag=THERE)
        self.sent, self.replies, self.waits, self.rested = [], [], [], []
        self.seen, self.evidence, self.released, self.open = [], [], [], {}
        self.charged, self.desk = [], 0

    # what the program decides
    def read(self, work):
        return mr.Policy(order=("openrouter", "desk"))

    def resolve(self, work, route):
        if route == "desk":
            return mr.Binding(route=route, driver="desk", payer="local", pool="free", payment="local", model="desk-1")
        return mr.Binding(route=route, driver="under-test", payer="broker", pool="broker", payment="api", **self.binding)

    def instructions(self, one, route):
        return one.instructions

    def sensitive(self, instructions, prompt):
        return False

    def permits(self, work, binding):
        return True

    def redact(self, text):
        return text

    # the key
    def present(self, payer):
        return True

    def use(self, payer, callback):
        return callback(KEY)

    def contains(self, text):
        return KEY in text

    def clean(self, text):
        return self.stream().feed(text, final=True)

    def stream(self):
        return redaction.Stream([KEY])

    # time
    def utc(self):
        return NOW

    def wall_seconds(self):
        return NOW.timestamp()

    def wait(self, seconds, cancelled):
        self.waits.append(seconds)

    # money, booked and settled by the library's own rules
    def reserve(self, binding, work, size, now, deadline, finish_by):
        if binding.payment == "local":
            return Permit(id="free", model=binding.model)
        try:
            self.price = prices.price(binding.model, now, endpoint=binding.endpoint_tag)
        except ValueError:
            return Denial(code="no-price")
        permit = Permit(id=f"b{len(self.open)}", model=self.price.model, held_usd=Decimal(str(self.price.worst(size))))
        self.open[permit.id] = permit.held_usd
        return permit

    def take(self, permit, binding):
        pass

    def finish(self, permit, evidence, now):
        if permit.id == "free":
            return Settlement()
        if booking.refundable("openrouter", evidence.sent, evidence.status):
            self.release(permit, "unsent")
            return Settlement()
        done = None if evidence.reason else booking.settlement(
            "openrouter", permit.model, self.price, True, evidence.usage, evidence.reported_usd)
        if done is None:
            return Settlement(held_usd=permit.held_usd)
        del self.open[permit.id]
        self.charged.append(done[1])
        return Settlement(estimated_usd=Decimal(str(done[1])), charged_usd=Decimal(str(done[1])))

    def release(self, permit, proof):
        self.released.append(permit.id)
        del self.open[permit.id]

    # rests and receipts
    def active(self, binding, now):
        return None

    def leave(self, scope, reason, until, *, model, deadline):
        self.rested.append((scope, reason, model, until - NOW.timestamp()))

    def consider(self, work, seq, route, choice):
        return None

    def begin(self, handle):
        pass

    def end(self, handle, attempt, evidence, raised):
        assert raised is None
        if evidence:
            self.evidence.append(evidence)

    def turned_down(self, work, reason):
        pass

    def sample(self, one, result):
        pass

    def ask(self, *replies, effort=None, **options):
        self.replies = list(replies)
        self.binding["effort"] = effort

        def desk(call):
            self.desk += 1
            return mr.Reply("desk-1", sent=True, text="from the desk")

        registry = mr.Registry({
            "under-test": mr.DriverSpec(payment="api", run=openrouter.run, hosts=("openrouter.ai",)),
            "desk": mr.DriverSpec(payment="local", run=desk),
        })
        ports = mr.Ports(policy=self, privacy=self, secrets=self, clock=self, funds=self, rests=self, recorder=self)
        one = mr.One(**{"work": WORK, "instructions": "Answer in JSON", "prompt": PROMPT, **options})
        return mr.Router(ports, registry).run(one, hooks=mr.Hooks(on_event=self.seen.append))


@pytest.fixture
def app(monkeypatch):
    app = App()

    @contextmanager
    def fake(url, headers, body, deadline, reply):
        app.sent.append((url, headers, body))
        reply.on_send()
        reply.sent = True
        status, data, head = app.replies.pop(0)
        if isinstance(data, Exception):
            raise data
        raw = io.BytesIO((data if isinstance(data, str) else json.dumps(data)).encode())
        yield SimpleNamespace(status=status, headers=head, read=raw.read, readline=raw.readline)

    monkeypatch.setattr(transport, "open_response", fake)
    return app


def good(events, **options):
    return 200, stream(events, **options), {}


def said(value):
    """Everything a result or a receipt holds, as text."""
    if is_dataclass(value):
        return " ".join(said(getattr(value, f.name)) for f in fields(value))
    return " ".join(map(said, value)) if isinstance(value, tuple) else str(value)


def test_named_destination(app):
    result = app.ask(good(answer('{"a"', ":1}")), output="json_object")
    assert isinstance(result, mr.Success) and result.value.text == '{"a":1}'
    (url, headers, body), = app.sent
    assert url == "https://openrouter.ai/api/v1/chat/completions"
    assert headers["Authorization"] == "Bearer " + KEY and headers["X-OpenRouter-Metadata"] == "enabled"
    assert body == {
        "model": "meta/muse-ember-1.1",
        "provider": {"only": ["google-vertex/global"], "order": ["google-vertex/global"], "allow_fallbacks": False,
                     "require_parameters": True},
        "service_tier": "default",
        "plugins": [{"id": "web", "enabled": False}, {"id": "context-compression", "enabled": False},
                    {"id": "response-healing", "enabled": False}],
        "messages": [{"role": "system", "content": "Answer in JSON"}, {"role": "user", "content": PROMPT}],
        "reasoning": {"effort": "medium"},
        "response_format": {"type": "json_object"},
        "max_tokens": 60000,
        "stream": True,
    }
    attempt, = result.report.attempts
    assert (attempt.asked, attempt.actual) == (MODEL, DATED)  # the most exact name it gave
    assert attempt.provider_request_id == GENERATION
    counts = attempt.usage
    assert (counts.input, counts.cache_read, counts.output, counts.reasoning) == (1000, 200, 300, 250)
    # The provider's own figure is on the receipt. The month is charged the larger of it and our table's.
    assert attempt.reported_usd == Decimal("0.000175") and attempt.held_usd is None and not app.open
    assert app.charged == [pytest.approx((1000 * 0.07 + 200 * 0.002 + 300 * 0.35) / 1e6)]
    assert "".join(e["text"] for e in app.seen) == '{"a":1}'


def changed(events, at, **fields):
    events[at] = {k: v for k, v in {**events[at], **fields}.items() if v is not None}
    return events


def every(events, **fields):
    for i in range(len(events)):
        changed(events, i, **fields)
    return events


def routed(**more):
    return {**ROUTING, **more}


def served(company, model=DATED):
    return routed(endpoints={"total": 1, "available": [{"provider": company, "model": model, "selected": True}]})


def tries(*rows, **more):
    """Nobody is marked as selected; each row is a company and the status it gave."""
    return routed(**{"endpoints": {"total": 1, "available": []}, "attempt": len(rows), "attempts": [
        {"provider": who, "model": DATED, "status": status} for who, status in rows], **more})


PARTS = ("the answer", " itself")


@pytest.mark.parametrize("events,problem", [
    (answer(*PARTS), None),
    (answer(*PARTS, routing=None), None),
    (every(answer(*PARTS), model=DATED), None),
    (every(answer(*PARTS), provider="Azure"), "wrong-provider"),
    (every(answer(*PARTS), provider="Google AI Studio"), "wrong-provider"),
    (changed(answer(*PARTS), 1, provider="Meta"), "wrong-provider"),
    (answer(*PARTS, routing=served("Azure")), "wrong-provider"),
    (answer(*PARTS, routing=routed(attempts=[{"provider": "Azure", "model": DATED, "status": 502}])), "wrong-provider"),
    (every(answer(*PARTS), model="meta/muse-ember"), "wrong-model"),
    (every(answer(*PARTS), model=MODEL + "-2"), "wrong-model"),
    (answer(*PARTS, routing=served("Google", "google/gemini-helium")), "wrong-model"),
    (every(answer(*PARTS, routing=None), provider=None), "unnamed-destination"),
    (every(answer(*PARTS, routing=None), model=None), "unnamed-destination"),
    (answer(*PARTS, routing=routed(pipeline=[{"type": "plugin", "name": "web-search"}])), "plugin-ran"),
    # Only a success says who answered.
    (every(answer(*PARTS), provider=None), None),
    (every(answer(*PARTS, routing=tries(("Google", 200))), provider=None), None),
    (answer(*PARTS, routing=tries(("Google", 502), ("Google", 200))), None),
    (every(answer(*PARTS, routing=tries(("Google", 502))), provider=None), "unnamed-destination"),
    (every(answer(*PARTS, routing=tries(("Google", 502))), model=None), "unnamed-destination"),
    (answer(*PARTS, routing=tries(("Google", 502))), "unclear-destination"),
    (answer(*PARTS, routing=tries(("Google", 200), ("Google", 502))), "unclear-destination"),
    (answer(*PARTS, routing=tries(("Google", 200), attempt=2)), "unclear-destination"),
    (answer(*PARTS, routing=routed(attempt=2)), "unclear-destination"),
    (answer(*PARTS, routing=tries((None, 502), ("Google", 200))), "unclear-destination"),
    (answer(*PARTS, routing=served(None)), "unclear-destination"),
    (answer(*PARTS, routing=tries(("Azure", 502), ("Google", 200))), "wrong-provider"),
    # The tier is part of which endpoint it was. None reported is fine.
    (every(answer(*PARTS), service_tier="default"), None),
    (changed(answer(*PARTS), -1, service_tier="priority"), "wrong-tier"),
    (changed(answer(*PARTS), 1, service_tier="flex"), "wrong-tier"),
])
def test_who_answered(app, events, problem):
    result = app.ask(good(events))
    assert len(app.sent) == 1
    evidence, = app.evidence
    assert evidence.problem == problem
    if problem is None:
        assert isinstance(result, mr.Success) and result.value.text == "the answer itself" and app.seen
        return
    assert isinstance(result, mr.Failure) and result.code == "wrong-destination"
    assert result.report.attempts[0].reason == "wrong-destination"
    assert app.seen == [] and evidence.text == "" and "itself" not in said(result)
    # It is not passed on to one more company, and the booking stays.
    assert app.desk == 0 and len(app.open) == 1 and not app.charged


def http(status, head=None, **meta):
    return status, {"error": {"code": status, "message": f"{KEY} {PROMPT}", "metadata": meta}}, head or {}


def midway(code, **meta):
    error = {"code": code, "message": f"{KEY} {PROMPT}", "metadata": {"provider_code": KEY, **meta}}
    return good([chunk("half an answer"), chunk(finish="error", error=error)])


@pytest.mark.parametrize("reply,reason,does", [
    (http(402, limit_source="openrouter_credits", reason="weight_exceeds_budget"), "no-money", "rests"),
    (http(402), "no-money", "rests"),
    (http(403, limit_source="openrouter_key_limit", scope="key_limit"), "no-money", "rests"),
    (midway(402, error_type="payment_required"), "no-money", "rests"),
    (http(402, {"Retry-After": "3"}, limit_source="openrouter_in_flight_budget"), "busy", 3),
    (http(402, limit_source="openrouter_in_flight_budget"), "busy", "rests"),
    (http(401), "refused-key", "rests"),
    (http(404), "no-model", "rests"),
    (midway(404, error_type="not_found"), "no-model", "rests"),
    (http(403, reasons=["violence"], flagged_input=PROMPT, provider_name="Google"), "blocked", "stops"),
    (http(403, patterns=[PROMPT]), "blocked", "stops"),
    ((403, "<html>", {}), "blocked", "stops"),
    (midway(403, error_type="content_policy_violation"), "blocked", "stops"),
    (midway(403, error_type="refusal"), "blocked", "stops"),
    (good([chunk("I will not", "content_filter")]), "blocked", "stops"),
    (http(400, error_type="context_length_exceeded"), "bad-request", "stops"),
    (http(413), "bad-request", "stops"),
    (good([chunk("half", "length")]), "cut-off", "stops"),
    (midway(400, error_type="max_tokens_exceeded"), "cut-off", "stops"),
    (http(429, {"Retry-After": "2"}), "busy", 2),
    (http(408), "busy", 5),
    (http(503), "busy", 5),
    (http(524), "busy", 5),
    (midway(429, error_type="rate_limit_exceeded"), "busy", 5),
    (midway(504, error_type="timeout"), "busy", 5),
    (midway(502, error_type="provider_unavailable"), "busy", 5),
    (good([chunk("half an answer")], end=""), "lost", 5),
    ((200, TimeoutError(), {}), "timed-out", "stops"),
])
def test_failures(app, reply, reason, does):
    result = app.ask(reply, reply)
    first = result.report.attempts[0]
    assert (first.route, first.reason, first.sent) == ("openrouter", reason, True)
    assert app.seen == [] and not app.charged
    waits = type(does) is int
    assert app.waits == ([does] if waits else [])
    # A second send is the router's own, to the same company.
    assert len(app.sent) == (2 if waits else 1) and all(s == app.sent[0] for s in app.sent)
    # A spent budget rests the account for a day when OpenRouter names no reset (S-319): each
    # refused send keeps its booking, and repeated ones would use up the month.
    seconds = {"refused-key": 86400, "no-money": 86400, "no-model": 3600}.get(reason, 600)
    assert app.rested == ([("openrouter", reason, MODEL if reason == "no-model" else None, seconds)]
                          if waits or does == "rests" else [])
    # "stops": no Claude route is left here. With one, all but bad-request and timed-out may go on to it.
    if does == "stops":
        assert isinstance(result, mr.Failure) and result.code == reason and app.desk == 0
    else:
        assert isinstance(result, mr.Success) and result.value.text == "from the desk" and app.desk == 1


@pytest.mark.parametrize("headers,waits,rest", [
    ({"X-RateLimit-Reset": "+4"}, [4], 600),
    ({"X-RateLimit-Reset": "+45"}, [], 600),  # later than this request can wait
    ({"X-RateLimit-Reset": "+900"}, [], 900),
    ({"X-RateLimit-Reset": "+4", "Retry-After": "2"}, [2], 600),
    ({"X-RateLimit-Reset": "+4", "X-Should-Retry": "false"}, [], 600),
    ({"X-RateLimit-Reset": "-4"}, [5], 600),
    ({"X-RateLimit-Reset": "soon"}, [5], 600),
    ({"X-RateLimit-Reset": "+9999999999"}, [], 86400),  # not the unit we expect
])
def test_when_to_try_again(app, monkeypatch, headers, waits, rest):
    monkeypatch.setattr(openrouter, "time", SimpleNamespace(time=NOW.timestamp), raising=False)
    reset = headers["X-RateLimit-Reset"]
    if reset != "soon":
        headers = {**headers, "X-RateLimit-Reset": str(int((NOW.timestamp() + int(reset)) * 1000))}
    reply = http(429, headers)
    result = app.ask(reply, reply)
    assert app.waits == [pytest.approx(w) for w in waits] and len(app.sent) == 1 + len(waits)
    assert app.rested == [("openrouter", "busy", None, pytest.approx(rest))] and result.value.text == "from the desk"


def test_nothing_private_in_a_failure(app):
    replies = [http(403, reasons=[PROMPT], flagged_input=PROMPT, error_type=PROMPT, limit_source=KEY),
               midway(503, error_type=KEY), good([{**chunk(), "id": KEY, "error": {"code": KEY, "message": PROMPT}}])]
    for reply in replies:
        assert KEY in str(reply) and PROMPT in str(reply)
        result = app.ask(reply, reply)
        told = said(result) + "".join(str(vars(e)) for e in app.evidence)
        assert "openrouter" in told and KEY not in told and PROMPT not in told


@pytest.mark.parametrize("held,id,kept", [
    (KEY, GENERATION, True),
    (KEY, "gen-of-some-other-shape-altogether", False),
    (KEY, "gen-" + KEY, False),
    (KEY, "gen-1795430642-" + KEY[9:29], False),  # part of the key, in the right shape
    (KEY, "gen-" + PROMPT.replace(" ", "-"), False),
    (GENERATION[15:], GENERATION, False),  # a held key that fits where the random part goes
])
@pytest.mark.parametrize("late_error", [False, True])
def test_receipt_id(app, monkeypatch, held, id, kept, late_error):
    monkeypatch.setitem(globals(), "KEY", held)
    events = every(answer("yes"), id=id)
    if late_error:
        changed(events, -1, error={"code": 503, "message": ""})
    result = app.ask(good(events), good(events))
    assert isinstance(result, mr.Success) and len(app.sent) == 1 + late_error
    for attempt in result.report.attempts[:len(app.sent)]:
        assert attempt.provider_request_id == (id if kept else None)
    assert kept or id not in said(result) + "".join(str(vars(e)) for e in app.evidence)


@pytest.mark.parametrize("id,kept", [
    (GENERATION, True),
    ("gen-1795430642-PrivateSessionText42", False),
    ("gen-1795430642-xxAliceMoorexxxxxxxx", False),  # a shorter word inside the random part
    ("gen-5550123456-6gWd5yqNOcR4rpmZj49T", False),
])
@pytest.mark.parametrize("place", ["prompt", "instructions"])
def test_receipt_id_repeats_nothing_sent(app, id, kept, place):
    result = app.ask(good(every(answer("yes"), id=id)),
                     **{place: "PrivateSessionText42 from AliceMoore, call 5550123456, at 1795430001"})
    assert result.report.attempts[0].provider_request_id == (id if kept else None)
    assert app.evidence[0].provider_request_id == (id if kept else None)


def test_last_receipt_id_decides(app):
    events = changed(answer("yes"), -1, id="gen-1795430642-PrivateSessionText42")
    result = app.ask(good(events), prompt="PrivateSessionText42")
    assert isinstance(result, mr.Success) and result.report.attempts[0].provider_request_id is None


def test_key_in_an_answer(app):
    result = app.ask(good(answer("it is " + KEY[:12], KEY[12:] + ".")))
    assert result.value.text == "it is [key]." and KEY not in str(app.seen)


@pytest.mark.parametrize("change,reason", [
    (dict(endpoint_tag=None), "no-price"),
    (dict(endpoint_tag="azure"), "no-price"),
    (dict(endpoint_tag="google-vertex"), "no-price"),
    (dict(model="meta/muse-ember"), "no-price"),
    (dict(model=MODEL + ":online"), "no-price"),
    (dict(effort="none"), "policy"),
    (dict(effort=""), "policy"),
    (dict(), None),
])
def test_refused_before_sending(app, change, reason):
    effort = change.pop("effort", None)
    app.binding.update(change)
    result = app.ask(good(answer("yes")), effort=effort)
    first = result.report.attempts[0]
    assert (first.reason, first.sent, len(app.sent)) == (reason, not reason, 0 if reason else 1)
    assert not app.open


@pytest.mark.parametrize("change,reason", [
    (dict(endpoint_tag=None), "policy"), (dict(endpoint_tag="azure"), "policy"),
    (dict(), "no-price"),
])
def test_driver_refuses_without_the_host(app, monkeypatch, change, reason):
    """Even where the program's own booking lets the request through."""
    def careless(binding, *rest):
        app.open["b0"] = Decimal(1)
        return Permit(id="b0", model=binding.model, held_usd=Decimal(1))

    app.reserve = careless
    if not change:
        monkeypatch.delitem(prices._ENDPOINTS, (MODEL, THERE))
    app.binding.update(change)
    first = app.ask(good(answer("yes"))).report.attempts[0]
    assert (first.reason, first.sent, app.sent) == (reason, False, []) and app.released == ["b0"]


@pytest.mark.parametrize("effort", ["low", "max"])
def test_effort(app, effort):
    app.ask(good(answer("yes")), effort=effort)
    assert app.sent[0][2]["reasoning"] == {"effort": effort}


def test_endpoint_without_thinking(app, monkeypatch):
    there = openrouter.DESTINATIONS[MODEL, THERE]._replace(efforts=())
    monkeypatch.setitem(openrouter.DESTINATIONS, (MODEL, THERE), there)
    app.ask(good(answer("yes")))
    assert "reasoning" not in app.sent[0][2]


@pytest.mark.parametrize("change,problem,charged", [
    (dict(cost=0.5), None, 0.5),
    (dict(cost=None), "no-cost", None),
    (dict(cost="0.1"), "no-cost", None),
    (dict(cost=-1), "no-cost", None),
    (dict(is_byok=True), "own-provider-key", None),
    (dict(total_tokens=9), "incomplete-usage", None),
    (dict(prompt_tokens_details={"cache_write_tokens": 5}), "unexpected-cache-write", None),
    (dict(prompt_tokens_details=None, completion_tokens_details=None), None, pytest.approx(0.000189)),
])
def test_cost(app, change, problem, charged):
    """The answer counts either way. Without a figure to trust, the whole booking stays."""
    result = app.ask(good(answer("yes", usage={**USAGE, **change})))
    assert isinstance(result, mr.Success) and app.evidence[0].problem == problem
    attempt, = result.report.attempts
    if charged is None:
        assert not app.charged and attempt.charged_usd is None
        size = len(("Answer in JSON" + PROMPT).encode())
        assert float(attempt.held_usd) == pytest.approx(((size + 1000) * 0.07 + 60000 * 0.35) / 1e6)
    else:
        assert app.charged == [charged] and attempt.held_usd is None


def paid(**change):
    return chunk(finish="stop", usage={**USAGE, **change})


@pytest.mark.parametrize("events,problem", [
    ([paid(), paid()], None),
    ([paid(), paid(cost=None)], "no-cost"),
    ([paid(), paid(total_tokens=9)], "incomplete-usage"),
    ([paid(), paid(cost=0.5)], "conflicting-usage"),
    ([paid(), chunk(finish="stop", usage={})], "no-cost"),
    ([paid(cost=None), paid()], "no-cost"),
    ([paid(), chunk(finish="stop", openrouter_metadata=routed(is_byok=True))], "own-provider-key"),
    ([chunk(finish="stop", usage={k: v for k, v in USAGE.items() if k != "is_byok"},
            openrouter_metadata=routed(is_byok=True))], "own-provider-key"),
])
def test_usage_counts_once_and_whole(app, events, problem):
    result = app.ask(good([chunk("yes"), *events]))
    assert isinstance(result, mr.Success) and result.value.text == "yes"
    attempt, = result.report.attempts
    if problem is None:
        assert attempt.usage.input == 1000 and attempt.reported_usd and app.charged and not app.open
        return
    assert app.evidence[0].problem == problem
    assert attempt.usage is attempt.reported_usd is attempt.charged_usd is None
    assert not app.charged and app.open == {"b0": attempt.held_usd}


@pytest.mark.parametrize("data,answered", [
    (stream([chunk("yes"), chunk(finish="stop"), paid()]), True),
    (stream([chunk("yes"), chunk(finish="length"), paid()]), False),
    (stream([chunk("yes"), chunk(finish="content_filter"), paid()]), False),
    (stream([chunk("yes"), chunk(finish="error"), paid()]), False),
    (stream([chunk("yes"), paid(), chunk(finish="length")]), False),
    (stream([chunk("yes"), paid()], end="data: {}\n\ndata: [DONE]\n\n"), True),
    # No blank line after the last data, so its event was never finished.
    (stream([chunk("yes"), paid()], end="data: {}\ndata: [DONE]\n\n"), False),
    (stream([chunk("yes"), paid()], end='data: {"provider": "Azure"}\ndata: [DONE]\n\n'), False),
    # The shared parser ends an event at an empty line only, not at one of spaces.
    (stream([chunk("yes"), paid()], end='data: {"provider": "Azure"}\n  \ndata: [DONE]\n\n'), False),
    (stream([chunk("yes"), paid()], end="data: {}\r\n\r\ndata: [DONE]\r\n\r\n"), True),
], ids=["stop-twice", "length", "filtered", "error", "length-last", "finished-event", "pending", "pending-foreign",
        "pending-spaces", "finished-crlf"])
def test_endings(app, data, answered):
    result = app.ask((200, data, {}))
    assert len(app.sent) == 1 and isinstance(result, mr.Success) == answered
    if answered:
        assert result.value.text == "yes"
    else:
        assert app.seen == [] and app.evidence[0].text == "" and not app.charged and len(app.open) == 1


def test_price_belongs_to_one_endpoint():
    paid = prices.price(MODEL, NOW, THERE)
    assert (paid.account, paid.model, paid.endpoint) == ("openrouter", MODEL, THERE)
    assert prices.worst(MODEL, 1000, NOW, THERE) == pytest.approx((2000 * 0.07 + 60000 * 0.35) / 1e6)
    for model, endpoint in [(MODEL, None), (MODEL, "azure"), (MODEL, ""), (DATED, THERE), ("claude-opus-5-6", THERE),
                            ("gpt-6-luna", THERE)]:
        with pytest.raises(ValueError):
            prices.price(model, NOW, endpoint)
    with pytest.raises(ValueError):
        prices.price(MODEL, datetime(2027, 1, 1, tzinfo=timezone.utc), THERE)
