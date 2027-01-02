"""Compatibility entry point for a single booked gemini attempt."""

from collections.abc import Callable

from model_routing.drivers import gemini
from model_routing.drivers.gemini import Interactions
from model_routing.registry import BUILTINS, ROUTES
from model_routing.transport import destinations

from . import https, keys, money


def send(
    token: money.Token,
    instructions: str,
    prompt: str,
    *,
    wants_json: bool,
    deadline: float,
    on_event: Callable[[dict], None] | None = None,
    on_send: Callable[[], None] | None = None,
) -> https.Reply:
    key = money.take_web(token, "gemini", instructions, prompt)
    with destinations(BUILTINS[ROUTES["gemini"]].hosts):
        return gemini.send(
            token.model, key, keys.Stream(), instructions, prompt, wants_json=wants_json,
            deadline=deadline, on_event=on_event, on_send=on_send,
        )
