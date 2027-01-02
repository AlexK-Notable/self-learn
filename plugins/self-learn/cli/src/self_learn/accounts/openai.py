"""Compatibility entry point for a single booked openai attempt."""

from collections.abc import Callable

from model_routing.drivers import openai
from model_routing.drivers.openai import Responses
from model_routing.registry import BUILTINS, ROUTES
from model_routing.transport import destinations

from . import https, keys, money


def send(
    token: money.Token,
    instructions: str,
    prompt: str,
    *,
    wants_json: bool,
    cache_prefix: str | None = None,
    deadline: float,
    on_event: Callable[[dict], None] | None = None,
    on_send: Callable[[], None] | None = None,
) -> https.Reply:
    key = money.take_web(token, "openai", instructions, prompt)
    with destinations(BUILTINS[ROUTES["openai"]].hosts):
        return openai.send(
            token.model, key, keys.Stream(), instructions, prompt, wants_json=wants_json,
            cache_prefix=cache_prefix, deadline=deadline, on_event=on_event, on_send=on_send,
        )
