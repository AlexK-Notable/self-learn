"""One fixed-order loop for all programs. State lives for one invocation."""

from __future__ import annotations

import uuid
from dataclasses import replace
from decimal import Decimal
from itertools import count
from typing import Any

from . import prices
from .policy import ACCOUNT, CLAUDE, TRANSIENT, WORDS, Totals, rest, rest_message, words_for
from .ports import Denial, Dispatch, NativeResult, Permit, Policy, Ports, Rest, Settlement
from .registry import DriverSpec, Registry
from .transport import Reply, destinations
from .types import (
    Attempt, Binding, Decision, Failure, Hooks, One, Report, Success, Text, Tools, Usage, Work, ids, valid,
)


def _number(n: Any) -> Decimal | None:
    if type(n) in (float, int, Decimal):
        amount = Decimal(str(n))
        if amount.is_finite() and amount >= 0:
            return amount
    return None


def _usage(reply: Reply) -> Usage | None:
    raw = reply.usage
    if not isinstance(raw, dict) or not raw:
        return None
    writes = raw.get("cache_creation")
    parts = writes if isinstance(writes, dict) else {}

    def count(n):
        return n if type(n) is int and n >= 0 else None

    default = 0 if count(raw.get("cache_creation_input_tokens")) == 0 else None
    return Usage(input=count(raw.get("input_tokens")), cache_read=count(raw.get("cache_read_input_tokens")),
                 write_5m=count(parts.get("ephemeral_5m_input_tokens", default)),
                 write_30m=count(parts.get("ttl_30m_tokens", default)),
                 write_1h=count(parts.get("ephemeral_1h_input_tokens", default)),
                 output=count(raw.get("output_tokens")), reasoning=count(reply.reasoning), extra={})


def _report(work: Work, attempts: list[Attempt], elapsed: float) -> Report:
    sent = [a for a in attempts if a.sent]
    reported = [a.reported_usd for a in sent if a.reported_usd is not None]
    estimates = [a.estimated_usd for a in sent if a.estimated_usd is not None]
    known = sum(a.reported_usd is not None or a.estimated_usd is not None for a in sent)
    return Report(
        project=work.project, run_id=work.run_id, request_id=work.request_id, step=work.step,
        attempts=tuple(attempts), sends=len(sent), elapsed_s=elapsed,
        last_route=sent[-1].route if sent else None, last_model=sent[-1].actual if sent else None,
        reported_usd=sum(reported, Decimal(0)) if reported else None,
        estimated_usd=sum(estimates, Decimal(0)) if estimates else None,
        accounting="unknown" if not known else "complete" if known == len(sent) else "partial",
    )


class Router:
    def __init__(self, ports: Ports, registry: Registry | None = None):
        self.ports = ports
        self.registry = registry or Registry()
        # Retain only logical IDs and counters across corrections. The legacy
        # host supplies its own offsets when it creates a fresh router.
        self._numbers: dict[tuple[str, str], tuple[count[int], count[int]]] = {}

    def run(self, request: One | Tools | Decision, *, hooks: Hooks = Hooks()) -> Success | Failure:
        def refuse(code: str, message: str) -> Failure:
            work = getattr(request, "work", None)
            if not isinstance(work, Work) or not ids(work.project, work.run_id, work.request_id, work.step):
                work = Work(project="unknown", run_id="unknown", request_id="unknown", step="unknown",
                            model_hint="unknown", timeout_s=1, block_id="unknown")
            return Failure(code=code, message=message, environment=False, transient=False, fix=None,
                           retry_at=None, report=_report(work, [], 0))

        try:
            ok = isinstance(request, (One, Tools, Decision)) and valid(request)
            if ok and request.work.tier and (tier := prices.tier(request.work.model_hint)):
                ok = request.work.tier == tier
        except (AttributeError, TypeError, ValueError, OverflowError):
            ok = False
        if not ok:
            return refuse("invalid-request", "The routing request is invalid.")
        if isinstance(request, Tools):
            return refuse("tools-not-installed", "Tool routing is not installed. No tools ran.")
        if isinstance(request, Decision):
            return refuse("decision-not-installed", "Decision routing is not installed. The local ranking job is unchanged.")
        if self.ports.bridge:
            self.ports.bridge.guard(request.work)
        return Invocation(self, request, hooks).run()


class Invocation:
    """The compatibility wrapper can seed counters and recover exact legacy totals."""

    def __init__(self, router: Router, one: One, hooks: Hooks, *, seq: int = 0, sends: int = 0,
                 trial: str | None = None, legacy: bool = False):
        self.ports, self.registry = router.ports, router.registry
        self.one, self.work, self.hooks = one, one.work, hooks
        self.trial, self.legacy = trial, legacy
        self.routes, self.sends = router._numbers.setdefault(
            (self.work.project, self.work.request_id), (count(seq + 1), count(sends + 1))
        )
        self.clock = self.ports.clock
        self.preparation_error: OSError | None = None
        self.start = self.clock.monotonic()
        self.cutoff = self.start + self.work.timeout_s
        self.finish_by = self.cutoff + self.work.timeout_s
        self.attempts: list[Attempt] = []
        self.totals = Totals(model=self.work.model_hint)
        self.notes: dict[str, str] = {}
        self.visited: set[str] = set()
        self.retries: set[str] = set()
        self.last_reason = "unknown"
        self.only_claude = self.visible = False

    def report(self) -> Report:
        return _report(self.work, self.attempts, self.clock.monotonic() - self.start)

    def failure(self, why: str, message: str, environment: bool = False) -> Failure:
        if not self.totals.sends and self.ports.recorder:
            self.ports.recorder.turned_down(self.work, why)
        if self.ports.secrets:
            message = self.ports.secrets.clean(message)
        return Failure(code=why, message=self.ports.privacy.redact(message), environment=environment,
                       transient=False, fix=None, retry_at=None, report=self.report())

    def event(self, event: dict) -> None:
        if self.hooks.on_event:
            if event.get("text") or event.get("delta"):
                self.visible = True
            self.hooks.on_event(event)

    def cancelled(self) -> bool:
        return bool(self.hooks.cancelled and self.hooks.cancelled())

    def eligible(self, rules: Policy, route: str, choice: Binding, sensitive: bool) -> Denial | None:
        driver = self.registry.drivers.get(choice.driver)
        if (choice.route != route or not ids(route, choice.driver, choice.payer, choice.pool)
                or not isinstance(choice.model, str) or not choice.model.strip()
                or not driver or not driver.run or driver.capability != "one"
                or driver.payment != choice.payment or driver.native and not self.ports.bridge):
            return Denial(code="unsupported")
        if rules.invalid and choice.payment != "subscription":
            return Denial(code="policy")
        if rules.scope == "subscription" and choice.payment != "subscription":
            return Denial(code="kept-to-plan")
        if not self.ports.privacy.permits(self.work, choice):
            return Denial(code="policy")
        if choice.payment == "api":
            if not self.ports.secrets or not self.ports.secrets.present(choice.payer):
                return Denial(code="no-key")
            if not self.ports.funds:
                return Denial(code="record")
        if sensitive and not driver.native and choice.payment != "local":
            return Denial(code="secret-scan")
        if choice.driver == "gemini-interactions" and not rules.google_paid:
            return Denial(code="not-confirmed")
        return None

    def order(self, rules: Policy) -> tuple[str, ...]:
        # A trial may try only its own route. The explanation of a failure
        # still depends on whether the configured order includes Claude.
        allowed = self.work.allowed_routes
        return tuple(r for r in ((self.trial,) if self.trial is not None else rules.order) if allowed is None or r in allowed)

    def preview(self) -> list[tuple[Binding, int]]:
        """Every route this request may take now, in order, with the bytes of the
        instructions it would send there. It asks what :meth:`run` asks before it books, of all
        routes instead of up to the first that answers, and it books, sends and
        records nothing. Only booking finds a spent limit or an unclear payer.
        Use an invocation of its own, since hosts may keep what they were asked."""
        ports, found = self.ports, []
        sensitive = ports.privacy.sensitive(self.one.instructions, self.one.prompt)
        rules = ports.policy.read(self.work)
        for route in self.order(rules):
            choice = ports.policy.resolve(self.work, route)
            if (isinstance(choice, Denial) or self.eligible(rules, route, choice, sensitive)
                    or ports.rests and ports.rests.active(choice, self.clock.wall_seconds())):
                continue
            found.append((choice, len(ports.policy.instructions(self.one, route).encode())))
        return found

    def run(self) -> Success | Failure:
        one, ports = self.one, self.ports
        if not self.legacy and ports.secrets and (
            ports.secrets.contains(one.instructions) or ports.secrets.contains(one.prompt)
        ):
            return self.failure("held-key", WORDS["held-key"])
        sensitive = ports.privacy.sensitive(one.instructions, one.prompt)
        while True:
            if self.cancelled():
                return self.failure("cancelled", "The request was cancelled.")
            rules = ports.policy.read(self.work)
            route = next((r for r in self.order(rules) if r not in self.visited
                          and (not self.only_claude or r in CLAUDE)), None)
            if route is None:
                break
            self.visited.add(route)
            self.seq = next(self.routes)
            choice = ports.policy.resolve(self.work, route)
            handle = ports.recorder.consider(self.work, self.seq, route, choice) if ports.recorder else None
            now = self.clock.utc()
            if isinstance(choice, Denial):
                self.skip(handle, route, choice, choice)
                continue
            if denial := self.eligible(rules, route, choice, sensitive):
                self.skip(handle, route, choice, denial)
                continue
            probe = None
            if ports.rests and (held := ports.rests.active(choice, self.clock.wall_seconds())):
                if self.work.manual and ports.rests.claim_probe(self.work.run_id, choice.payer, "rest"):
                    probe = held
                else:
                    if self.last_reason == "unknown":
                        self.last_reason, self.totals.account = held.reason, route
                    self.notes[route] = rest_message(route, words_for(route, held.reason, "resting"), held.until)
                    self.skip(handle, route, choice, Denial(code="resting"))
                    continue
            if self.clock.monotonic() >= self.cutoff:
                self.skip(handle, route, choice, Denial(code="timed-out"))
                return self.failure("timed-out", WORDS["timed-out"])
            told = ports.policy.instructions(one, route)
            if not self.legacy and ports.secrets and ports.secrets.contains(told):
                self.skip(handle, route, choice, Denial(code="held-key"))
                continue
            size = len(told.encode()) + len(one.prompt.encode())
            if ports.funds:
                permit = ports.funds.reserve(choice, self.work, size, now, self.cutoff, self.finish_by)
                if isinstance(permit, Denial):
                    self.skip(handle, route, choice, permit)
                    continue
            else:
                permit = Permit(id=uuid.uuid4().hex, model=choice.model)
            driver = self.registry.drivers[choice.driver]
            result = self.dispatch(handle, choice, permit, driver, replace(one, instructions=told))
            if isinstance(result, Failure):
                return result
            if result is None:
                continue
            if not result.reason and probe and ports.rests:
                ports.rests.recover(probe, self.finish_by)
            if route == "plan" and result.overage and not (probe and result.reason):
                rest(ports.rests, self.clock.wall_seconds(), route, permit.model, "out-of-usage", result, self.finish_by)
            if not result.reason:
                success = Success(value=Text(text=result.text.strip()), report=self.report())
                if ports.recorder and not sensitive:
                    ports.recorder.sample(one, success)
                return success
            if failure := self.failed(rules, choice, permit, result, probe):
                return failure
        text = "No account could answer. " + " ".join(f"{k}: {v.rstrip('.')}." for k, v in self.notes.items())
        why = self.last_reason
        if not self.legacy and not self.totals.sends and why == "unknown":
            why = "no-eligible-route"
        return self.failure(why, text, True)

    def skip(self, handle: Any, route: str, choice: Binding | Denial, denial: Denial,
             permit: Permit | None = None) -> None:
        why = denial.code
        if denial.message:
            self.notes[route] = denial.message
        self.notes.setdefault(route, WORDS.get(why, "unavailable"))
        if self.trial or self.last_reason == "unknown" and why == "would-bill":
            self.last_reason = why
        self.record(handle, route, choice, permit, Reply(permit.model if permit else choice.model or "", reason=why))

    def record(self, handle: Any, route: str, choice: Binding | Denial, permit: Permit | None,
               reply: Reply, settled: Settlement = Settlement(), duration: float = 0,
               raised: BaseException | None = None) -> None:
        binding = choice if isinstance(choice, Binding) else None
        attempt = Attempt(
            seq=self.seq, send_no=next(self.sends) if reply.sent else None, id=uuid.uuid4().hex,
            route=route, driver=binding.driver if binding else "unknown",
            payer=binding.payer if binding else "unknown", pool=binding.pool if binding else "unknown",
            asked=permit.model if permit else choice.model, actual=reply.actual_model,
            disposition="skipped" if not reply.sent else "failed" if reply.reason else "answered",
            reason=reply.reason, sent=reply.sent, usage=_usage(reply), reported_usd=_number(reply.reported_usd),
            estimated_usd=settled.estimated_usd, charged_usd=settled.charged_usd, held_usd=settled.held_usd,
            booking_id=permit.id if permit and binding and binding.driver not in ("codex-login", "agy-login") else None,
            provider_request_id=reply.provider_request_id,
            session_id=reply.session_id, duration_s=duration,
        )
        self.attempts.append(attempt)
        if self.ports.recorder:
            self.ports.recorder.end(handle, attempt, reply if reply.sent else None, raised)

    def dispatch(self, handle: Any, binding: Binding, permit: Permit, driver: DriverSpec,
                 one: One) -> Reply | Failure | None:
        ports, route = self.ports, binding.route
        funds, bridge = ports.funds, ports.bridge

        def release() -> None:
            if funds:
                funds.release(permit, "unsent")

        native = None
        try:
            if driver.native and bridge:
                native = bridge.prepare(one, binding, permit)
                denial = bridge.ready(native, permit)
                if denial:
                    release()
                    self.skip(handle, route, binding, denial, permit)
                    self.last_reason = denial.code
                    return None
        except OSError as exc:
            self.preparation_error = exc
            release()
            return self.failure("unknown", "The session could not be prepared.", True)
        except BaseException as exc:
            release()
            self.totals.attach(exc)
            raise

        def stop() -> str | None:
            if self.cancelled():
                return "cancelled"
            if self.clock.monotonic() >= self.cutoff:
                return "timed-out"
            return None

        undo = None
        try:
            stopped = stop()
            if not stopped and self.hooks.before_send:
                undo = self.hooks.before_send()
            if not stopped:
                stopped = stop()
        except BaseException as exc:
            release()
            self.totals.attach(exc)
            if self.totals.sends:
                setattr(exc, "last_problem", WORDS.get(self.last_reason, WORDS["unknown"]))
            raise
        if stopped:
            release()
            if undo:
                undo()
            self.skip(handle, route, binding, Denial(code=stopped), permit)
            return self.failure(stopped, WORDS[stopped])
        if bridge and not self.totals.sends and route != "openai":
            bridge.first_usable(route)
        self.totals.account, self.totals.model = route, permit.model
        started = self.clock.monotonic()

        def begin() -> None:
            if ports.recorder:
                ports.recorder.begin(handle)

        call = Dispatch(one=one, binding=binding, permit=permit, native=native,
                        deadline=self.cutoff if driver.native else started + self.work.timeout_s,
                        on_event=self.event if self.hooks.on_event else None, on_send=begin,
                        secrets=ports.secrets, bridge=bridge)
        raised = None
        settling = False
        try:
            if funds and not driver.native:
                funds.take(permit, binding)
            assert driver.run is not None
            with destinations(driver.hosts):
                result = driver.run(call)
            if isinstance(result, NativeResult):
                reply, settled = result.reply, result.settled
            else:
                reply = result
                if not reply.sent and reply.code == "home-busy":
                    reply.reason = "launch-refused"
                if not reply.reason and (not reply.sent or not reply.text.strip()):
                    reply.reason = "no-text"
                if self.trial and reply.problem == "unexpected-model":
                    reply.reason = "unknown"
                if funds:
                    now = self.clock.utc()
                    settling = True
                    settled = funds.finish(permit, reply, now)
                else:
                    settled = Settlement()
        except BaseException as exc:
            # Once settlement starts the funds backend owns the hold. Never
            # run that settlement twice, even if a signal interrupted it.
            reply = Reply(permit.model, sent=True, reason="lost")
            if funds and not settling:
                settled = funds.finish(permit, reply, self.clock.utc())
            else:
                settled = Settlement(held_usd=permit.held_usd)
            if not isinstance(exc, OSError):
                raised = exc
        if not reply.sent and undo:
            undo()
        self.totals.model = reply.model
        estimate = float(settled.estimated_usd) if settled.estimated_usd is not None else None
        self.totals.add(reply, reply.reported_usd, estimate)
        self.record(handle, route, binding, permit, reply, settled, self.clock.monotonic() - started, raised)
        if raised:
            self.totals.attach(raised)
            if not isinstance(raised, Exception) or type(raised).__name__ == "_Interrupted":
                raise raised
            return self.failure("unknown", "Could not run the model session.")
        return reply

    def failed(self, rules: Policy, binding: Binding, permit: Permit,
               reply: Reply, probe: Rest | None) -> Failure | None:
        route, reason = binding.route, reply.reason
        assert reason
        self.last_reason = reason
        account_fault = reason in ACCOUNT or reason in TRANSIENT
        delay = reply.delay if reply.delay is not None else 5
        if (reason in TRANSIENT and not probe and route not in self.retries and reply.retry
                and not self.visible and self.clock.monotonic() + delay < self.cutoff):
            self.clock.wait(delay, self.hooks.cancelled)
            self.visited.remove(route)
            self.retries.add(route)
            return None
        until = probe.until if probe else rest(
            self.ports.rests, self.clock.wall_seconds(), route, permit.model, reason, reply, self.finish_by, delay
        )
        words = reply.problem if route in CLAUDE and reply.problem else words_for(route, reason)
        if binding.driver in ("codex-login", "agy-login") and reason == "launch-refused":
            if reply.code == "home-busy":
                words = "the private home is busy. Try again later"
            elif reply.problem and reply.problem.startswith("Unexpected file "):
                words = reply.problem
            else:
                words = f"check the private {route} home and run accounts prove {route}"
        if reason == "timed-out":
            words = f"The model did not answer within {self.work.timeout_s:g} seconds."
        self.notes[route] = rest_message(route, words, until)
        if until and route in ("openrouter", "codex", "agy"):
            words = self.notes[route]
        if self.visible or reason in ("bad-request", "timed-out", "undeclared-host"):
            return self.failure(reason, words, account_fault)
        if not account_fault:
            if route in CLAUDE or not any(a in CLAUDE and a not in self.visited for a in rules.order):
                return self.failure(reason, words)
            self.only_claude = True
        return None
