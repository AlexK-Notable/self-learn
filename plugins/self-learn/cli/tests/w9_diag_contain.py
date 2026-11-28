"""TEMPORARY w9-flakes diagnostic (removed before the lane ends).

Loops the stand-in containment of test_platform_procs_contain and, whenever
contain_child reports anything in left_out or uncovered, prints every fact
about the reported PIDs: the snapshot row (image name and parent column), the
process's own creation time and recorded parent read on a limited handle, and
how those compare with the stand-in child's. Before each iteration it also
records which PIDs are named as a parent by a snapshot row whose parent is
not alive (or is younger than the row's process): the "stale parent" numbers.
"""
from __future__ import annotations

import ctypes
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pywintypes  # noqa: E402
import win32api  # noqa: E402
import win32con  # noqa: E402

from self_learn.primitives import _procs_windows as backend  # noqa: E402
from self_learn.primitives import procs  # noqa: E402
import test_platform_procs_contain as t  # noqa: E402


def rows():
    snap = backend._snapshot(backend._TH32CS_SNAPPROCESS, 0)
    out = []
    entry = backend._ProcessEntry()
    entry.dwSize = ctypes.sizeof(backend._ProcessEntry)
    more = backend._first_entry(snap, ctypes.byref(entry))
    while more:
        out.append((entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile))
        more = backend._next_entry(snap, ctypes.byref(entry))
    backend._close_handle(snap)
    return out


def facts(pid):
    """Creation time, recorded parent and image of *pid*, on a limited handle."""
    try:
        h = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    except pywintypes.error as exc:
        return {"open_limited": f"winerror {exc.winerror}"}
    try:
        out = {}
        for key, fn in (("created", backend._created_of), ("parent", backend._parent_of),
                        ("image", backend._image_of)):
            try:
                out[key] = fn(h)
            except OSError as exc:
                out[key] = f"error {getattr(exc, 'winerror', exc)}"
        try:
            win32api.CloseHandle(win32api.OpenProcess(backend._PROCESS_CONTAIN, False, pid))
            out["open_contain"] = "ok"
        except pywintypes.error as exc:
            out["open_contain"] = f"winerror {exc.winerror}"
        return out
    finally:
        win32api.CloseHandle(h)


def created(pid):
    f = facts(pid)
    return f.get("created") if isinstance(f.get("created"), int) else None


def stale_parents(table):
    """Parent numbers that a row names but that do not denote that row's real,
    older parent: the number is dead, or now belongs to a younger process."""
    alive = {pid for pid, _, _ in table}
    born = {}
    stale = {}
    for pid, parent, exe in table:
        if parent == 0 or pid in (0, 4):
            continue
        if parent not in alive:
            stale.setdefault(parent, []).append((pid, exe, "parent-dead"))
            continue
        if parent not in born:
            born[parent] = created(parent)
        mine = created(pid)
        if born[parent] is not None and mine is not None and mine <= born[parent]:
            stale.setdefault(parent, []).append((pid, exe, "parent-younger"))
    return stale


def main():
    iterations = int(sys.argv[1])
    work = Path(sys.argv[2])
    work.mkdir(parents=True, exist_ok=True)
    table = rows()
    stale = stale_parents(table)
    print("CENSUS processes", len(table), "stale-parent numbers", len(stale), flush=True)
    for parent, kids in sorted(stale.items()):
        print("  STALE", parent, kids, flush=True)
    counts = Counter()
    started = time.monotonic()
    for i in range(iterations):
        if i % 50 == 0 and i:
            table = rows()
            stale = stale_parents(table)
            print(f"[{i}] {dict(counts)} stale-parent numbers {len(stale)} "
                  f"elapsed {time.monotonic() - started:.0f}s", flush=True)
        d = work / f"i{i}"
        d.mkdir()
        proc, (child, grandchild) = t._standin(d)
        hit = [p for p in (child, grandchild) if p in stale]
        if hit:
            counts["pid-is-a-stale-parent"] += 1
        handle = None
        try:
            handle = procs.contain_child(child)
            bad = handle.left_out or handle.uncovered or handle.adopted != (grandchild,) or not handle.complete
            counts["reported"] += bool(handle.left_out or handle.uncovered)
            counts["left_out"] += len(handle.left_out)
            counts["uncovered"] += len(handle.uncovered)
            if len(sys.argv) > 3:  # round 3: the tests' own assertions
                strays = t._strays(handle, [child, grandchild])
                counts["strays"] += len(strays)
                counts["assertion-would-fail"] += bool(strays or handle.uncovered or handle.adopted != (grandchild,))
            if bad or hit:
                snap = {pid: (parent, exe) for pid, parent, exe in rows()}
                report = {
                    "iteration": i, "child": child, "grandchild": grandchild,
                    "child_created": created(child), "grandchild_created": created(grandchild),
                    "child_in_stale_set": stale.get(child), "grandchild_in_stale_set": stale.get(grandchild),
                    "adopted": handle.adopted, "left_out": handle.left_out,
                    "uncovered": handle.uncovered, "complete": handle.complete,
                    "reported": {},
                }
                for pid, _ in (*handle.left_out, *handle.uncovered):
                    report["reported"][pid] = {"row": snap.get(pid), **facts(pid)}
                print("DIAG", json.dumps(report, default=str), flush=True)
        finally:
            if handle is not None:
                procs.terminate_contained(handle)
            else:
                t._kill_tree(proc.pid)
            proc.wait(timeout=5)
    print("TOTAL", iterations, dict(counts), f"{time.monotonic() - started:.0f}s", flush=True)


if __name__ == "__main__":
    main()
