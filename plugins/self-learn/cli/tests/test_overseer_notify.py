"""Only a login hold can open a popup."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import _test_platform as requires
from self_learn.overseer import notify


# The real companion script invokes each of these.  Keeping this list in the
# CLI harness prevents a hermetic PATH from accidentally testing a missing
# utility instead of the notification behavior.
_REQUIRED_REAL_BINS = (
    "bash",
    "env",
    "readlink",
    "dirname",
    "timeout",
    "notify-send",
)


def _spawns(monkeypatch):
    calls = []
    monkeypatch.delenv("SELF_LEARN_NO_NOTIFY", raising=False)
    monkeypatch.setattr(notify.worker, "_notifications_suppressed", lambda actual: False)
    monkeypatch.setattr(notify.shutil, "which", lambda name: "/shim/self-learn-notify")
    monkeypatch.setattr(notify.subprocess, "Popen", lambda argv, **kwargs: calls.append((argv, kwargs)))
    return calls


@requires.notification
def test_only_a_credentials_hold_pops_up_and_it_opens_the_inbox(monkeypatch, tmp_path):
    """Attention round test 2 (design r2 §3.9, answer 1): `notify.send` with
    `kind="hold.credentials"` spawns once (the control, asserted first), and
    its action opens `self-learn-ui-open --page /inbox`. Any other kind, or
    none, spawns nothing. Mutation: default the kind to credentials."""
    home = tmp_path / "ledger"
    home.mkdir()
    calls = _spawns(monkeypatch)
    notify.send(home, "routine", "the steward is held — log in", ["run-1"], kind="hold.credentials")
    assert len(calls) == 1
    assert calls[0][0] == ["/shim/self-learn-notify", "--line", "the steward is held — log in",
                           "--page", "/inbox"]
    assert calls[0][1]["start_new_session"] is True
    for kind in ("hold.money", "broken.host", "decided.hook-activated", "silent"):
        notify.send(home, "hook-activated", "x", ["lrn-0123abcd"], kind=kind)
    notify.send(home, "routine", "no kind given", ["run-2"])
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("cause", "kind"),
    [
        ("Failed to authenticate: OAuth session expired and could not be refreshed", "hold.credentials"),
        ("API Error: 401 invalid x-api-key", "hold.credentials"),
        ("Your credit balance is too low", "silent"),
        ("Please update Claude Code", "silent"),
        ("something odd", "silent"),
    ],
)
def test_hold_kind_is_credentials_only_for_a_login_step(cause, kind):
    assert notify.hold_kind(cause) == kind


@requires.notification
def test_o6_cli_harness_accounts_for_every_companion_binary():
    missing = [name for name in _REQUIRED_REAL_BINS if shutil.which(name) is None]
    assert missing == []
