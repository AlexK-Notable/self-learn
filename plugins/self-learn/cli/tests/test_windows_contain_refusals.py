"""Containment of a child whose sweep meets a process that refuses the rights
an assignment needs (S-174, Windows only).

A protected system process (csrss.exe, wininit.exe) refuses those rights.
Its snapshot row names one of our processes whenever its own long-dead
parent's number has passed to it, which the runner showed in 4 of 1500
stand-in containments. The helpers are the containment contract's own.
"""

from __future__ import annotations

import sys
import time

import pytest

from self_learn.primitives import procs
from test_platform_procs_contain import _Watch, _standin

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows process contract")


def _refusing_system_process(younger_than):
    """A live process older than *younger_than* (a FILETIME) that refuses the
    rights an assignment needs but answers a query: csrss.exe, which every
    Windows session runs. (Minimal processes such as Registry answer no image
    query at all, so they are skipped.)"""
    import pywintypes
    import win32api
    from self_learn.primitives import _procs_windows as backend

    for pid, _ in backend._process_parents():
        if pid in (0, 4):
            continue
        try:
            win32api.CloseHandle(win32api.OpenProcess(backend._PROCESS_CONTAIN, False, pid))
            continue
        except pywintypes.error as exc:
            if exc.winerror != 5:  # ERROR_ACCESS_DENIED
                continue
        try:
            identity = procs.process_identity(pid)
        except OSError:
            continue
        if (identity is not None and identity.image.lower().endswith("\\csrss.exe")
                and identity.created < younger_than):
            return pid
    raise AssertionError("no csrss.exe found that refuses the contain rights and answers a query")


@windows
@pytest.mark.parametrize("case", ["protected-and-older", "ours-and-refused"])
def test_windows_a_refused_candidate_is_uncovered_only_if_it_may_be_ours(tmp_path, monkeypatch, case):
    """A candidate that refuses the rights an assignment needs is judged on a
    query handle. A protected system process whose row names our child (its
    own parent died at boot and the number passed to our child, as measured
    on the runner for csrss.exe) is older than the child: it is left out like
    any older process, never reported uncovered. The refusal is the kernel's
    own; only the row and the recorded parent are injected. A real grandchild
    that refuses the same rights is still reported uncovered."""
    import pywintypes
    import win32process
    from self_learn.primitives import _procs_windows as backend

    proc, (child, grandchild) = _standin(tmp_path)
    watch = _Watch([child, grandchild])
    real_parent, real_rows, real_open = backend._parent_of, backend._process_parents, backend._open_process
    if case == "protected-and-older":
        refusing = _refusing_system_process(procs.process_identity(child).created)
        monkeypatch.setattr(backend, "_process_parents", lambda: real_rows() + [(refusing, child)])
        monkeypatch.setattr(backend, "_parent_of", lambda process: (
            child if win32process.GetProcessId(process) == refusing else real_parent(process)))
    else:
        def refuse(pid, rights):
            if pid == grandchild and rights == backend._PROCESS_CONTAIN:
                raise pywintypes.error(5, "OpenProcess", "injected")
            return real_open(pid, rights)
        monkeypatch.setattr(backend, "_open_process", refuse)
    try:
        handle = procs.contain_child(child)
        assert handle.complete
        if case == "protected-and-older":
            assert handle.adopted == (grandchild,)  # control: the real grandchild is taken
            assert handle.uncovered == ()
            assert (refusing, "not-younger-than-parent") in handle.left_out
            procs.terminate_contained(handle)
            assert watch.alive() == [False, False]
            assert procs.process_identity(refusing) is not None
        else:
            assert handle.adopted == () and handle.uncovered == ((grandchild, 5),)
            procs.terminate_contained(handle)
            time.sleep(0.2)
            assert watch.alive() == [False, True]
    finally:
        watch.kill()
        proc.wait(timeout=5)


