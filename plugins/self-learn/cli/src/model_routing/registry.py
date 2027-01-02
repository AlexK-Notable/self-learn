"""Explicit drivers only. A declaration without a runner cannot dispatch."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

from .drivers import claude
from .drivers import gemini
from .drivers import openai
from .drivers import openrouter
from .ports import Driver
from .types import value


@value
class DriverSpec:
    payment: Literal["subscription", "api", "local"]
    run: Driver | None = None
    native: bool = False
    capability: Literal["one", "decision"] = "one"
    hosts: tuple[str, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "hosts", tuple(self.hosts))


ROUTES = MappingProxyType({
    "plan": "claude-login",
    "anthropic-key": "claude-key-compat",
    "openai": "openai-responses",
    "gemini": "gemini-interactions",
    "codex": "codex-login",
    "agy": "agy-login",
    "openrouter": "openrouter-chat",
    "local-ranker": "local-rank-v1",
})


BUILTINS = MappingProxyType({
    "claude-login": DriverSpec(payment="subscription", run=claude.run, native=True),
    "claude-key-compat": DriverSpec(payment="api", run=claude.run, native=True),
    "anthropic-messages": DriverSpec(payment="api"),
    "openai-responses": DriverSpec(payment="api", run=openai.run, hosts=("api.openai.com",)),
    "gemini-interactions": DriverSpec(payment="api", run=gemini.run, hosts=("generativelanguage.googleapis.com",)),
    "codex-login": DriverSpec(payment="subscription"),
    "agy-login": DriverSpec(payment="subscription"),
    "openrouter-chat": DriverSpec(payment="api", run=openrouter.run, hosts=("openrouter.ai",)),
    "local-rank-v1": DriverSpec(payment="local", capability="decision"),
})


class Registry:
    def __init__(self, extra: Mapping[str, DriverSpec] | None = None, *,
                 codex: Driver | None = None, agy: Driver | None = None):
        if extra and BUILTINS.keys() & extra.keys():
            raise ValueError("A built-in driver cannot be replaced.")
        drivers = {**BUILTINS, **(extra or {})}
        for name, run in (("codex-login", codex), ("agy-login", agy)):
            if run is not None:
                drivers[name] = DriverSpec(payment="subscription", run=run)
        self.drivers = MappingProxyType(drivers)
