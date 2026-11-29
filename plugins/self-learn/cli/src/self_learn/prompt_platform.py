"""Which system's prompts an agent is sent (lane w13-prompts).

The owner's ruling, 2026-11-28: "windows gets its own prompt for the lesson
analyst, and any other agent that requires windows specific instruction".
Every composer that has a Windows variant asks :func:`windows` at the
moment it composes, so the variant follows the system the agent RUNS on,
never the one a lesson was captured on. On Linux it is false and nothing
Windows-only is imported; tests set it to compose the Windows text on Linux.
"""

from __future__ import annotations

import os

__all__ = ["windows"]


def windows() -> bool:
    """True on native Windows: the composers then apply
    :mod:`self_learn.prompts_windows` to what they send."""
    return os.name == "nt"
