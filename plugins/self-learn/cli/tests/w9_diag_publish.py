"""TEMPORARY w9-flakes diagnostic (removed before the lane ends).

Measures the stand-in's publish-by-rename protocol: a writer process
publishes file i with the test's own publish() (write a sibling, os.replace),
then waits for the reader's ack. The reader spins on exists() and opens the
file the moment the name appears, alternating a plain open() (no
FILE_SHARE_DELETE) with a CreateFile that shares delete. Every failed open is
counted by winerror.
"""
from __future__ import annotations

import subprocess
import sys
import textwrap
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pywintypes  # noqa: E402
import win32file  # noqa: E402

import test_platform_procs_contain as t  # noqa: E402

WRITER = t._PUBLISH + r"""
import sys, time
from pathlib import Path
d, n = Path(sys.argv[1]), int(sys.argv[2])
for i in range(n):
    publish(d / f"f{i}", "x" * 20)
    ack = d / f"a{i}"
    while not ack.exists():
        time.sleep(.001)
"""


def share_delete_read(path):
    h = win32file.CreateFile(str(path), win32file.GENERIC_READ,
                             win32file.FILE_SHARE_READ | win32file.FILE_SHARE_WRITE | win32file.FILE_SHARE_DELETE,
                             None, win32file.OPEN_EXISTING, 0, None)
    try:
        return win32file.ReadFile(h, 100)[1].decode()
    finally:
        h.Close()


def main():
    n = int(sys.argv[1])
    d = Path(sys.argv[2])
    d.mkdir(parents=True)
    writer = subprocess.Popen([sys.executable, "-c", textwrap.dedent(WRITER), str(d), str(n)])
    outcome = Counter()
    first_try_fail = Counter()
    started = time.monotonic()
    for i in range(n):
        f = d / f"f{i}"
        while not f.exists():
            pass
        mode = ("plain", "share-delete", "read_published")[i % 3]
        tries = 0
        while True:
            try:
                text = {"plain": f.read_text, "share-delete": lambda: share_delete_read(f),
                        "read_published": lambda: t._read_published(f)}[mode]()
                if text != "x" * 20:
                    outcome[f"{mode}:partial"] += 1
                break
            except PermissionError as exc:
                key = f"{mode}:PermissionError winerror {getattr(exc, 'winerror', None)}"
            except pywintypes.error as exc:
                key = f"{mode}:pywintypes winerror {exc.winerror}"
            except OSError as exc:
                key = f"{mode}:{type(exc).__name__} winerror {getattr(exc, 'winerror', None)}"
            if tries == 0:
                first_try_fail[key] += 1
            tries += 1
            if tries > 10000:
                outcome[f"{mode}:gave-up"] += 1
                break
        outcome[f"{mode}:read"] += 1
        outcome[f"{mode}:tries>0"] += tries > 0
        (d / f"a{i}").write_text("")
    writer.wait(timeout=60)
    print("PUBLISH", n, dict(outcome), "first-open failures", dict(first_try_fail),
          f"{time.monotonic() - started:.0f}s", flush=True)


if __name__ == "__main__":
    main()
