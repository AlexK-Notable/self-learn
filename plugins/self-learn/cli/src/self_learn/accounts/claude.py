"""One Claude attempt. The router owns retries and the usage record."""

from __future__ import annotations

from dataclasses import replace
import re
from pathlib import Path
from typing import Any

from .. import ask, attention_packet, brief_file, invocation, usage
from ..invocation import failure_class as failures
from ..primitives import fsops, names
from . import keys, money
from .https import Reply


def tag_for(req: Any) -> usage.Tag:
    return req.tag


def prepare(home: Path, req: Any) -> invocation.SessionSpec:
    if req.spec is not None:
        spec = req.spec
    else:
        work = names.home_cache_for(names.cache_root(), home) / "accounts" / "work"
        spec = invocation.SessionSpec(
            surface="ask",
            cwd=work,
            prompt=req.prompt,
            timeout=req.timeout,
            model=req.model,
            containment=invocation.containment_for(
                "ask",
                allowed_tools="",
                read_roots=(str(work),),
                read_denied=ask.read_denied(home),
                read_denied_names=attention_packet.SECRET_DENY.names,
            ),
            log=lambda _: None,
            ledger_home=home,
            doctrine=req.instructions,
            max_turns=1,
            extra_env=invocation.NO_AUTO_MEMORY_ENV,
            transcript_group=req.group,
            sidecar_key=req.name,
            skip_orphan_sweep=True,
            usage=tag_for(req),
        )
    if spec.prompt != req.prompt or (spec.doctrine or "") != req.instructions or spec.settings_home != home:
        raise ValueError("The request changed before it was booked.")
    fsops.ensure_private_parent(spec.cwd)
    if len(req.instructions.encode()) > (req.brief_limit or brief_file.ARG_MAX):
        spec = replace(spec, doctrine=None, append_system_prompt_file=brief_file.write(spec.cwd, req.instructions))
    return replace(spec, no_tools=True)


def ready(spec: invocation.SessionSpec, token: money.Token) -> None:
    from ..invocation_sdk import lifecycle
    from .errors import CallFailed

    if token.account == "plan" and (why := ask.spec_billing(replace(spec, billing_token=token))):
        raise CallFailed(why, environment=True, reason="would-bill")
    if spec.sidecar_key:
        lifecycle.sweep_orphan("ask", spec.sidecar_key, spec.log)


def reason(out: Any, paid: bool) -> str | None:
    from ..provider import ProviderRefused

    if isinstance(getattr(out, "exc", None), ProviderRefused):
        return "launch-refused"
    detail = str(getattr(out, "detail", "") or "")
    if out.ok:
        return None if str(out.stdout or "").strip() else "no-text"
    if getattr(out, "failure", None) == "timeout":
        return "timed-out"
    status = getattr(out, "api_status", None) or failures.refused_status(out)
    kind = failures.outcome_class(out)
    if paid and (getattr(out, "spend_refusal", False) or failures.is_spend_refusal(detail) or status == 402):
        return "no-money"
    if not paid and (failures._QUOTA.search(detail) or failures.is_spend_refusal(detail)):
        return "out-of-usage"
    if kind == "safeguard":
        return "blocked"
    if status in (401, 403) or failures.is_login_failure(detail) or failures._API_KEY.search(detail):
        return "refused-key" if paid else "no-login"
    if status == 404 or "model not found" in detail.lower() or "not_found_error" in detail:
        return "no-model"
    if paid and status != 429 and failures.is_refused_call(out):
        return "refused-key"
    if getattr(out, "failure", None) in ("not-found", "unavailable") or kind == "environment":
        return "no-claude-code"
    if getattr(out, "result_subtype", None) == "error_max_turns":
        return "cut-off"
    if getattr(out, "failure", None) == "os-error":
        return "lost"
    if status == 429 or status and status >= 500 or kind == "transient":
        return "busy" if status or "overload" in detail.lower() else "lost"
    return "unknown"


def send(
    home: Path, spec: invocation.SessionSpec, token: money.Token, call: Any, on_event: Any, deadline: float, now: Any
) -> tuple[Reply, Any, float | None]:
    paid = token.account == money.CLAUDE
    spec = replace(
        spec,
        model=token.model,
        billing_token=token,
        routed_call=call,
        usage=call.tag,
        on_event=on_event,
        start_deadline=deadline,
    )
    out: Any = ask.summary_session(spec)
    names = [m for m in getattr(out, "assistant_models", ()) or () if m and m != "<synthetic>"]
    model = names[-1] if names else token.model
    reply = Reply(
        keys.clean(model),
        actual_model=keys.clean(model) if names else None,
        first_refusal=getattr(out, "first_refusal", False),
        sent=call.sent if call.tracks_send else getattr(out, "failure", None) not in ("not-found", "unavailable"),
        status=getattr(out, "api_status", None),
        reason=reason(out, paid),
        text=keys.clean(str(getattr(out, "stdout", "") or "")).strip(),
        usage=getattr(out, "usage", None),
    )
    if reply.reason == "out-of-usage" and not call.limited_family:
        family = re.search(r"\b(opus|sonnet|haiku|fable)\b[^.\n]*limit", str(getattr(out, "detail", "")), re.I)
        if family:
            call.limited_family = family[1].lower()
    if reply.reason == "no-money":
        refund = getattr(out, "first_refusal", False)
        note = money.note_provider_limit(
            home, token, now(), refund=refund, reason="later-refusal" if reply.status else "spend-without-status"
        )
        reply.problem = note
        estimate = 0.0 if refund else None
    elif not reply.sent or not out.ok and getattr(out, "first_refusal", False):
        estimate = money.release(home, token)
    else:
        estimate = money.settle(
            home,
            token,
            reply.usage if out.ok or not paid else None,
            now(),
            reported_usd=getattr(out, "cost_usd", None),
            reason="incomplete-usage" if out.ok else "uncertain-failure",
        )
    if paid and reply.reason == "refused-key" and failures.is_refused_call(out):
        reply.problem = money.refused_words(str(getattr(out, "detail", "")))
    return reply, out, estimate
