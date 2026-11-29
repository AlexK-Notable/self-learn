"""Windows only: the state of the web UI's and the tray's Task Scheduler
tasks for the doctor's ``ui`` row and ``--selftest``'s ``desktop`` row
(S-NEXT-w12-desktop). Imported only inside ``os.name == "nt"`` branches.

``self-learn-install --register-desktop`` registers both tasks (the web UI
started on demand, the tray at logon); registering them is opt-in, so "not
registered" is reported as a state, never as a failure. Each row asks Task
Scheduler once per task, bounded, reads nothing else and never raises."""

from __future__ import annotations

from pathlib import Path

from .primitives import names, supervisor

#: One Task Scheduler query per task; the doctor's host row uses the same.
STATUS_SECS = 5.0

_WHAT = {"ui": "the web UI task", "tray": "the tray task"}


def task_names(home: Path | str) -> dict[str, str]:
    """``{"ui": ..., "tray": ...}`` for the ledger at *home*."""
    from .primitives import _supervisor_tasks

    path = Path(home)
    return {"ui": _supervisor_tasks.ui_name(path), "tray": _supervisor_tasks.tray_name(path)}


def states(home: Path | str | None = None) -> dict[str, tuple[str, supervisor.ServiceStatus | None, str]]:
    """``{role: (task name, status or None, why it could not be asked)}``.
    Never raises: a failure to name or ask is the third field."""
    out: dict[str, tuple[str, supervisor.ServiceStatus | None, str]] = {}
    try:
        tasks = task_names(names.ledger_home() if home is None else home)
    except Exception as exc:  # noqa: BLE001 -- a status view never raises
        cause = " ".join(f"{type(exc).__name__}: {exc}".split())[:200]
        return {role: ("?", None, cause) for role in _WHAT}
    for role, name in tasks.items():
        try:
            found = supervisor.status(name, timeout=STATUS_SECS)
        except Exception as exc:  # noqa: BLE001 -- a status view never raises
            out[role] = (name, None, " ".join(f"{type(exc).__name__}: {exc}".split())[:200])
            continue
        if found.state == "unknown":
            out[role] = (name, None, found.raw)
        else:
            out[role] = (name, found, "")
    return out


def _phrase(role: str, name: str, found: supervisor.ServiceStatus) -> str:
    what = _WHAT[role]
    if found.state == "missing":
        return f"{what} is not registered"
    result = "" if found.last_result is None else f", last result {found.last_result}"
    if found.state == "running":
        return f"{what} {name} is registered and running"
    if found.state == "failed":
        return f"{what} {name} is registered and gave up ({found.raw}{result})"
    if role == "ui":
        return f"{what} {name} is registered and not running (the opener starts it when a page is opened)"
    return f"{what} {name} is registered and not running ({found.raw}{result}; it starts at logon)"


def summary(home: Path | str | None = None) -> tuple[str, str]:
    """``(verdict, detail)``: ``none`` (neither registered), ``ok``,
    ``failed`` (a registered task's launcher gave up) or ``unknown`` (Task
    Scheduler could not be asked about one of them)."""
    found = states(home)
    unknown = [f"{_WHAT[r]} ({why})" for r, (_n, s, why) in found.items() if s is None]
    if unknown:
        return "unknown", "could not ask Task Scheduler about " + " and ".join(unknown)
    parts = [_phrase(role, name, status) for role, (name, status, _why) in found.items() if status is not None]
    if all(status is not None and status.state == "missing" for _n, status, _w in found.values()):
        return "none", ("no web UI or tray task is registered for this ledger on this machine; "
                        "`self-learn-install --register-desktop` registers them (meanwhile the opener "
                        "starts the web UI itself)")
    failed = any(status is not None and status.state == "failed" for _n, status, _w in found.values())
    return ("failed" if failed else "ok"), "; ".join(parts)


def doctor_row(home: Path | str | None = None) -> tuple[str, str]:
    """The doctor's ``ui`` row on Windows: SKIP when neither task is
    registered, PASS for any state read, FAIL when a registered task gave
    up, WARN when Task Scheduler could not be asked."""
    kind, detail = summary(home)
    return {"none": "SKIP", "ok": "PASS", "failed": "FAIL", "unknown": "WARN"}[kind], detail


def selftest_row(home: Path | str | None = None) -> tuple[str, str]:
    """``--selftest``'s ``desktop`` row on Windows, as a verdict name: PASS
    for any state read (not registered included: the tasks are opt-in),
    FAIL when a registered task gave up, UNMEASURED when Task Scheduler
    could not be asked."""
    kind, detail = summary(home)
    return {"none": "PASS", "ok": "PASS", "failed": "FAIL", "unknown": "UNMEASURED"}[kind], detail
