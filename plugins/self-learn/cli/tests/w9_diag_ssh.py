"""TEMPORARY w9-flakes diagnostic (removed before the lane ends).

Repeats test_windows_ssh_override[default]: a push over ssh to a loopback
port that is bound but not listening. Each iteration times (a) a plain Python
connect to the port, (b) the git push through gitops._git, split by trace2
into git start -> ssh start -> ssh exit, and (c) ssh -vvv run directly, with
the arrival time of each stderr line. Slow iterations are printed in full.
"""
from __future__ import annotations

import json
import os
import socket
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from self_learn import gitops


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          timeout=60).stdout


def stamp(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def timed_lines(argv, env):
    start = time.perf_counter()
    proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env)
    lines = []

    def pump():
        for line in proc.stderr:
            lines.append((round(time.perf_counter() - start, 3), line.decode(errors="replace").rstrip()))
    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        code = "killed"
    reader.join(5)
    return round(time.perf_counter() - start, 3), code, lines


def main():
    iterations = int(sys.argv[1])
    work = Path(sys.argv[2])
    profile = work / "profile"
    root = work / "ledger space"
    profile.mkdir(parents=True)
    root.mkdir()
    for key in ("HOME", "USERPROFILE"):
        os.environ[key] = str(profile)
    os.environ["GIT_CONFIG_GLOBAL"] = str(profile / ".gitconfig")
    os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
    os.environ.pop("GIT_SSH_COMMAND", None)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Fixture")
    git(root, "config", "user.email", "fixture@example.invalid")
    git(root, "commit", "--allow-empty", "-qm", "local")
    exec_path = Path(git(root, "--exec-path").decode().strip())
    git_root = exec_path.parents[2]
    sh = git_root / "usr" / "bin" / "sh.exe"
    print("EXEC-PATH", exec_path, "GIT-ROOT", git_root, flush=True)
    print("WHERE ssh", subprocess.run(["where", "ssh"], capture_output=True, text=True).stdout.split(), flush=True)
    print("SH command -v ssh", subprocess.run([str(sh), "-c", "command -v ssh; ssh -V"], capture_output=True,
                                             text=True).__dict__, flush=True)
    git_ssh = git_root / "usr" / "bin" / "ssh.exe"
    rows = []
    started = time.monotonic()
    for i in range(iterations):
        trace = work / f"trace{i}.jsonl"
        os.environ["GIT_TRACE2_EVENT"] = trace.as_posix()
        row = {"i": i}
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
            remote = f"ssh://127.0.0.1:{port}/unreachable"
            t0 = time.perf_counter()
            try:
                socket.create_connection(("127.0.0.1", port), timeout=30).close()
                row["connect"] = "connected?!"
            except OSError as exc:
                row["connect"] = f"winerror {getattr(exc, 'winerror', None)} {type(exc).__name__}"
            row["connect_s"] = round(time.perf_counter() - t0, 3)
            t0 = time.perf_counter()
            try:
                result = gitops._git(root, "push", remote, "HEAD", timeout=40)
                row["push_rc"] = result.returncode
                row["push_err"] = result.stderr.strip()[-300:]
            except gitops.GitOpsError as exc:
                row["push_rc"] = f"timeout {exc}"
            row["push_s"] = round(time.perf_counter() - t0, 3)
            del os.environ["GIT_TRACE2_EVENT"]
            try:
                events = [json.loads(line) for line in trace.read_bytes().splitlines()]
                first = stamp(events[0]["time"])
                for e in events:
                    if e["event"] in ("child_start", "child_exit"):
                        row.setdefault("children", []).append(
                            [e["event"], e.get("child_id"), round(stamp(e["time"]) - first, 3),
                             e.get("argv", [None])[0], e.get("code")])
            except Exception as exc:  # noqa: BLE001 - diagnostics only
                row["trace_error"] = repr(exc)
            env = dict(os.environ)
            row["direct_s"], row["direct_rc"], lines = timed_lines(
                [str(git_ssh), "-vvv", "-o", "BatchMode=yes", "-p", str(port), "127.0.0.1"], env)
        rows.append(row)
        slow = row["push_s"] > 3 or row["direct_s"] > 3 or row["connect_s"] > 3
        print(("SLOW " if slow else "ROW ") + json.dumps(row), flush=True)
        if slow:
            for line in lines:
                print("   ", line, flush=True)
    for key in ("connect_s", "push_s", "direct_s"):
        values = sorted(r[key] for r in rows)
        print("STAT", key, "min", values[0], "median", statistics.median(values),
              "p90", values[int(len(values) * .9) - 1], "max", values[-1], flush=True)
    print("TOTAL", iterations, f"{time.monotonic() - started:.0f}s", flush=True)


if __name__ == "__main__":
    main()
