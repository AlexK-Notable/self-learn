"""Compatibility entry point for a single booked gemini attempt."""

from collections.abc import Callable

from model_routing.drivers import gemini
from model_routing.drivers.gemini import Interactions

from . import https, keys, money
from .errors import CallFailed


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
    if len(instructions.encode()) + len(prompt.encode()) > token.size:
        raise CallFailed("The request exceeds its booking.")
    if keys.contains(instructions) or keys.contains(prompt):
        raise CallFailed("A held API key occurs in the request.")
    key = keys.get(keys.GEMINI)
    if not key or not money.booked(token, "gemini"):
        raise CallFailed("This call has no booking or API key.", environment=True)
    money.take(token, "gemini")
    return gemini.send(
        token.model, key, keys.Stream(), instructions, prompt, wants_json=wants_json,
        deadline=deadline, on_event=on_event, on_send=on_send,
    )
