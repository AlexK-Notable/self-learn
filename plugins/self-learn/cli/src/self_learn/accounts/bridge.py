"""One Ask's services and private handles. No session objects cross into public reports."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from uuid import uuid4
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, TypeVar

import model_routing as mr
from model_routing import booking
from model_routing.policy import CLAUDE
from model_routing.redaction import Stream
from model_routing.registry import ROUTES
from model_routing.router import Invocation

from .. import invocation, settings, usage
from ..invocation import failure_class
from ..scan import scan
from ..usage import db, record
from . import additions, claude, destinations, exchanges, keys, money, observe, prices, proof, rests, route
from .errors import CallFailed

T = TypeVar("T")


def suspect(text: str) -> bool:
    """Whether *text* may hold a secret, for the record of the share-out only. A
    real call searches its own text (:meth:`Services.sensitive`)."""
    return bool(scan(text))


def preview(home: Path, req: route.Ask, suspicious: bool) -> list[tuple[mr.Binding, int]]:
    """The routes that may answer *req* now, in order, each with the bytes of its
    instructions. Nothing is booked. For the record of the share-out."""
    return _Preview(home, req, suspicious).invocation(False).preview()


def priced(routes: list[tuple[mr.Binding, int]], prompt_bytes: int, now: datetime) -> list[observe.Route]:
    """The same with the model and the amount that a booking there would hold."""
    found = []
    for choice, told in routes:
        if choice.payment == "subscription":
            found.append(observe.Route(choice.route, choice.model, pool=choice.pool))
            continue
        try:
            price, worst = booking.bound(choice.route, choice.model, told + prompt_bytes, now, choice.endpoint_tag)
        except ValueError:  # no known price: no booking either
            continue
        found.append(observe.Route(choice.route, price.model, usd=worst, pool=choice.pool))
    return found


class Services(mr.Clock):
    def __init__(self, home: Path, req: route.Ask):
        self.home, self.req = home, req
        self.spec: invocation.SessionSpec | None = None
        self.outcome: Any = None
        self.token: money.Token | None = None
        self.login: tuple[mr.Permit, mr.Binding] | None = None
        self.taken = False
        self.trial_amount = Decimal(0)
        self.rules: route.Policy
        self.call: record.Call
        self.row: dict[str, Any]

    def invocation(self, wants_json: bool) -> Invocation:
        req = self.req
        current = usage.current()
        assert current is not None
        work = mr.Work(project="self-learn", run_id=current.id, request_id=req.tag.request, step=req.step,
                       model_hint=req.model, timeout_s=req.timeout, block_id=req.tag.request,
                       tier=prices.tier(req.model), manual=req.by_hand, items=req.tag.items)
        one = mr.One(work=work, instructions=req.instructions, prompt=req.prompt,
                     output="json_object" if wants_json else "text", cache_prefix=req.cache_prefix)
        ports = mr.Ports(policy=self, clock=self, privacy=self, secrets=self, funds=self,
                         rests=self, recorder=self, bridge=self)
        def before_send():
            take = req.before_send or route._before.get()
            return take() if take else None

        hooks = mr.Hooks(before_send=before_send, on_event=req.on_event)
        runner = partial(proof.driver, self.home)
        registry = mr.Registry(codex=runner, agy=runner)
        return Invocation(mr.Router(ports, registry), one, hooks, seq=req.tag.progress.routes,
                          sends=req.tag.progress.attempts, trial=req.trial.account if req.trial else None, legacy=True)

    def utc(self) -> datetime:
        return self.req.now()

    def wall_seconds(self) -> float:
        return route.time.time()

    def monotonic(self) -> float:
        return route.time.monotonic()

    def wait(self, seconds: float, cancelled: Callable[[], bool] | None) -> None:
        route._sleep(seconds)

    def guard(self, work: mr.Work) -> None:
        # The wrapper also checks this before entering a usage run.
        route.guard(self.home, self.req)

    def sensitive(self, instructions: str, prompt: str) -> bool:
        # Decides whether the text may leave for another company's model: always
        # its own search, never an answer that somebody else found.
        self.suspect = bool(scan(instructions) or scan(prompt))
        return self.suspect

    def redact(self, text: str) -> str:
        # Diagnostic fields have already passed the legacy key scrubber.
        return text

    def permits(self, work: mr.Work, binding: mr.Binding) -> bool:
        if binding.route in destinations.NEW:
            return binding == self.resolve(work, binding.route)
        return ROUTES.get(binding.route) == binding.driver

    def present(self, payer: str) -> bool:
        return bool(keys.get(keys.ANTHROPIC if payer == "api-key" else keys.ACCOUNT[payer]))

    def use(self, payer: str, callback: Callable[[str], T]) -> T:
        key = keys.get(keys.ACCOUNT[payer])
        if not key:
            raise CallFailed("This call has no booking or API key.", environment=True)
        return callback(key)

    def contains(self, text: str) -> bool:
        return keys.contains(text)

    def clean(self, text: str) -> str:
        return keys.clean(text)

    def stream(self) -> Stream:
        return keys.Stream()

    def read(self, work: mr.Work) -> mr.Policy:
        rules = self.rules = route.policy(self.home)
        order = settings.account_order(settings.ACCOUNT_ORDER) if rules.invalid else rules.order
        restricted = work.step.startswith("occasions.") and rules.occasions == "subscription"
        return mr.Policy(order=order, invalid=rules.invalid, scope="subscription" if restricted else "auto",
                         google_paid=rules.google)

    def resolve(self, work: mr.Work, route_id: str) -> mr.Binding | mr.Denial:
        req, rules = self.req, self.rules
        model = req.model if route_id in CLAUDE else None
        if route_id in destinations.NEW and route_id not in rules.order:
            return mr.Denial(code="policy", message=f"add {route_id} to accounts.order")
        if req.trial and (route_id not in ("openai", "gemini", *destinations.NEW) or route_id not in rules.order):
            return mr.Denial(code="policy")
        if rules.invalid and route_id != "plan":
            return mr.Denial(code="policy", model=model)
        if route_id != "plan" and req.step.startswith("occasions.") and rules.occasions == "subscription":
            return mr.Denial(code="kept-to-plan", model=model)
        if route_id in money.LIMITS and not keys.get(keys.ACCOUNT[route_id]):
            if route_id == "openrouter":
                return mr.Denial(code="no-key", message=f"set {keys.OPENROUTER} for self-learn")
            return mr.Denial(code="no-key", model=model)
        if route_id not in CLAUDE:
            if self.suspect:
                return mr.Denial(code="secret-scan")
            if route_id == "gemini" and not rules.google:
                return mr.Denial(code="not-confirmed")
            if not work.tier:
                return mr.Denial(code="no-price")
            if route_id in destinations.NEW:
                if route_id == "openrouter":
                    choice = destinations.broker(self.home, self.utc())
                else:
                    candidate = proof.proven(self.home, route_id)
                    choice = candidate if isinstance(candidate, mr.Denial) else candidate.binding
                if isinstance(choice, mr.Denial):
                    return choice
                target = req.trial.model if req.trial else route.approved(self.home, req.step, work.tier, route_id)
                if target != destinations.name(choice):
                    return mr.Denial(code="not-opened", message=f"run and approve a trial on {route_id}:{destinations.name(choice)}")
                return choice
            model = req.trial.model if req.trial else route.approved(self.home, req.step, work.tier, route_id)
        if not model:
            return mr.Denial(code="not-opened")
        return mr.Binding(route=route_id, driver=ROUTES[route_id], model=model,
                          payment="subscription" if route_id == "plan" else "api",
                          payer="api-key" if route_id == money.CLAUDE else route_id, pool=route_id)

    def instructions(self, one: mr.One, route: str) -> str:
        self.instructions_for_send = additions.told(one.work.step, route, one.instructions)
        return self.instructions_for_send

    def active(self, binding: mr.Binding, now: float) -> mr.Rest | None:
        r = rests.active(self.home, binding.route, binding.model, now)
        return mr.Rest(scope=r.account, reason=r.reason, until=r.until, revision=r) if r else None

    def claim_probe(self, run: str, payer: str, kind: str) -> bool:
        return route._manual_probe(money.CLAUDE if payer == "api-key" else payer)

    def leave(self, scope: str, reason: str, until: float, *, model: str | None, deadline: float) -> None:
        rests.leave(self.home, scope, reason, until, model=model, deadline=deadline)

    def recover(self, exact_rest: mr.Rest, deadline: float) -> None:
        assert isinstance(exact_rest.revision, rests.Rest)
        rests.recovered(self.home, tested=exact_rest.revision, deadline=deadline)

    def reserve(self, binding: mr.Binding, work: mr.Work, size: int, now: datetime,
                deadline: float, finish_by: float) -> mr.Permit | mr.Denial:
        req = self.req
        if binding.route in destinations.LOGINS:
            permit = mr.Permit(id=uuid4().hex, model=binding.model)
            self.login, self.taken = (permit, binding), False
            return permit
        if req.trial:
            try:
                self.trial_amount = Decimal(str(prices.worst(binding.model, size, now, binding.endpoint_tag)))
            except ValueError:
                return mr.Denial(code="no-price")
            if not req.trial.fits(self.trial_amount):
                return mr.Denial(code="limit", message="this call could take the trial past --max-usd")
        try:
            token = money.reserve(self.home, work.step, binding.model, size, now, account=binding.route,
                                  by_hand=work.manual, extra_env=dict(req.spec.extra_env) if req.spec else None,
                                  deadline=deadline, finish_by=finish_by, endpoint=binding.endpoint_tag)
        except CallFailed as exc:
            return mr.Denial(code=exc.reason or "record", message=str(exc))
        self.token = token
        self.call.model_asked = token.model
        if binding.route != "openrouter":
            self.row["model"] = token.model
        held = Decimal(str(token.price.worst(size))) if token.price else None
        return mr.Permit(id=token.id, model=token.model, held_usd=held)

    def _token(self, permit: mr.Permit) -> money.Token:
        if self.token is None or self.token.id != permit.id:
            raise CallFailed("This call was not booked.", environment=True)
        return self.token

    def take(self, permit: mr.Permit, binding: mr.Binding) -> None:
        self.outcome = None
        if self.login:
            if (self.taken or self.login != (permit, binding) or keys.contains(self.instructions_for_send)
                    or keys.contains(self.req.prompt)):
                raise CallFailed("Invalid login permit or private text contains a key.")
            self.taken = True
            return
        if binding.route == "openrouter" and (permit.model != binding.model or self._token(permit).model != binding.model):
            raise CallFailed("The model does not match the booking.")
        if self.req.trial:
            self.req.trial.start(self.trial_amount)
        money.take_web(self._token(permit), binding.route, self.instructions_for_send, self.req.prompt,
                       endpoint=binding.endpoint_tag)

    def release(self, permit: mr.Permit, proof: str) -> None:
        if self.login and self.login[0] == permit:
            self.login = None
            return
        money.release(self.home, self._token(permit))
        self.token = None

    def _settled(self, permit: mr.Permit, estimate: float | None) -> mr.Settlement:
        paid = self._token(permit).route == "api"
        self.token = None
        usd = Decimal(str(estimate)) if estimate is not None else None
        return mr.Settlement(estimated_usd=usd, charged_usd=usd if paid else None,
                             held_usd=permit.held_usd if usd is None else None)

    def finish(self, permit: mr.Permit, evidence: mr.Reply, now: datetime) -> mr.Settlement:
        if self.login and self.login[0] == permit:
            self.login = None
            return mr.Settlement()
        token = self._token(permit)
        if token.account in CLAUDE:  # an exception escaped before the native adapter returned
            self._window(evidence)
            money.settle(self.home, token, None, now, reason="lost")
            return self._settled(permit, None)
        try:
            estimate = money.finish(self.home, token, evidence, now)
            if self.req.trial:
                self.req.trial.settle(self.trial_amount, estimate)
            return self._settled(permit, estimate)
        except BaseException:
            # Mark only a still-open booking. A completed charge stays put.
            money.settle(self.home, token, None, self.utc(), reason="lost")
            raise

    def prepare(self, one: mr.One, binding: mr.Binding, permit: mr.Permit) -> invocation.SessionSpec:
        if self.spec is None:
            self.spec = claude.prepare(self.home, self.req)
        return self.spec

    def ready(self, handle: invocation.SessionSpec, permit: mr.Permit) -> mr.Denial | None:
        try:
            claude.ready(handle, self._token(permit))
        except CallFailed as exc:
            if exc.reason != "would-bill":
                raise
            return mr.Denial(code="would-bill", message=str(exc))
        return None

    def first_usable(self, route_id: str) -> None:
        release = route._release.get()
        if release is not None and not release.done():
            release.set_result(None)

    def _window(self, reply: mr.Reply) -> None:
        reply.reset, reply.overage, reply.limited_family = self.call.reset, self.call.overage, self.call.limited_family

    def launch(self, handle: invocation.SessionSpec, permit: mr.Permit,
               callbacks: mr.Dispatch, deadline: float) -> mr.NativeResult:
        self.outcome = None
        reply, self.outcome, estimate = claude.send(
            self.home, handle, self._token(permit), self.call, callbacks.on_event, deadline, self.req.now
        )
        settled = self._settled(permit, estimate)
        self.outcome_model = reply.model
        reply.reported_usd = getattr(self.outcome, "cost_usd", None)
        reply.refused_status = failure_class.refused_status(self.outcome) if self.outcome else None
        reply.session_id = getattr(self.outcome, "session_id", None)
        self._window(reply)
        return mr.NativeResult(reply=reply, settled=settled)

    def consider(self, work: mr.Work, seq: int, route: str, choice: mr.Binding | mr.Denial) -> record.Call:
        progress = self.req.tag.progress
        tag = replace(self.req.tag, attempt=progress.attempts + 1)
        who = "api-key" if route == money.CLAUDE else route
        self.call = record.call(tag, self.home, model_asked=choice.model, payer=who, prompt_chars=len(self.req.prompt))
        self.call.tag = tag
        progress.routes = seq
        self.row = dict(request_id=tag.request, seq=seq, run_id=self.call.run.id, step=work.step,
                        at=db.stamp(), account=route, tier=work.tier,
                        model=destinations.name(choice) if isinstance(choice, mr.Binding) else choice.model)
        return self.call

    def begin(self, handle: record.Call) -> None:
        handle.begin()
        if self.req.trial:
            self.req.trial.posted = True

    def end(self, handle: record.Call, attempt: mr.Attempt, evidence: mr.Reply | None, raised: BaseException | None) -> None:
        row = dict(self.row, result=attempt.disposition, reason=attempt.reason)
        if not attempt.sent:
            handle.skipped(dict(row, call_id=None))
            return
        handle.sent = True
        handle.route_row = dict(row, call_id=handle.id)
        if raised:
            handle.finish(raised=raised)
            return
        self.req.tag.progress.attempts += 1
        if attempt.route in CLAUDE:
            handle.finish(self.outcome)
        else:
            handle.response(evidence, float(attempt.estimated_usd) if attempt.estimated_usd is not None else None)

    def turned_down(self, work: mr.Work, reason: str) -> None:
        # route.answer owns the single refusal receipt (including pre-run denials).
        pass

    def sample(self, one: mr.One, result: mr.Success) -> None:
        if (self.row["account"] in CLAUDE and one.work.tier
                and prices.tier(self.outcome_model) and isinstance(result.value, mr.Text)):
            exchanges.keep(self.home, self.req, result.value.text, one.output == "json_object")


class _Preview(Services):
    """For :func:`preview` alone, which sends nothing: told whether the text may
    hold a secret, since the record asks about the same text several times."""

    def __init__(self, home: Path, req: route.Ask, suspicious: bool):
        super().__init__(home, req)
        self.told = suspicious

    def sensitive(self, instructions: str, prompt: str) -> bool:
        self.suspect = self.told
        return self.suspect
