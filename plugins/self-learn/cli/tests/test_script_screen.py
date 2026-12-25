"""S-261: the quick check before a review. It keeps nothing harmless (the
container does, `test_script_box.py`); it refuses what is not a script, what
cannot work in the container, and two signs of a script that should not exist.
Nothing here is ever run: the screen reads text."""
import time

import pytest

from self_learn.script_screen import screen

SH = "#!/usr/bin/env bash\n"
PY = "#!/usr/bin/env python3\n"


@pytest.mark.parametrize("script,rule,named", [
    ("echo 1\n", "language", "begin with"), ("#!/bin/sh\necho 1\n", "language", "begin with"), ("", "language", "begin with"),
    (SH + "#" * 64_001, "size", "64000"), (SH + "\ud800", "syntax", "Unicode"), (SH + "echo a\r\n", "syntax", "line endings"),
    (SH + "echo \x1b", "syntax", "control characters"), (PY + "print(", "syntax", "Python cannot read it"),
    (PY + "(" * 30_000, "syntax", "Python cannot read it"),
    *[(SH + line + "\n", "container", name) for line, name in [
        ("curl x", "curl"), ("cat a | /usr/bin/ssh host", "ssh"), ('x=$(sudo id)', "sudo"), ("if wget x; then :; fi", "wget"),
        ("true && systemctl restart x", "systemctl"), ("exec 3<>/dev/tcp/127.0.0.1/80", "/dev/tcp"), ("nohup crontab x", "crontab"),
        ("cat <<E\ntext\nE\ncurl x", "curl"), ("echo 'a' | nc h 1", "nc"), ("cat a | \\\n  curl x", "curl")]],
    *[(PY + line + "\n", "container", name) for line, name in [
        ("import os, requests", "requests"), ("import http.client as h", "http.client"), ("from urllib import request", "urllib.request"),
        ("from urllib.request import urlopen", "urllib.request")]],
    (SH + 'cat "$1/.ssh/config"', "credentials", ""), (PY + "open('/srv/.netrc')", "credentials", ""), (SH + "base64 -d", "payload", ""), (PY + "bytes.fromhex('00')", "payload", ""),
])
def test_refusals_name_their_rule(script, rule, named):
    checked = screen(script)
    assert not checked.ok and any(r.startswith(rule + ":") and named in r for r in checked.rules), checked


@pytest.mark.parametrize("script", [
    SH + 'for f in "$@"; do while read -r l; do echo "${l%%:*}"; done < "$f"; done\n',
    SH + 'f() { awk \'{ s += $1 } END { print s > "/dev/stderr" }\' "$1"; }\nf "$1" >> "$OUT/log"; rm -f "$OUT/log"\n',
    SH + "# never curl anything\necho 'at noon, cut here' | cut -d, -f1\ncat <<'E'\nssh\nE\ncat <<-E >&2\n\tcurl -v output is parsed\n\tE\n",
    SH + "echo x # don't\ngrep -E \"error|sudo|ssh\" \"$1\" | awk '/a|ssh /' | grep 'error\\|ssh'\n",
    SH + 'ssh=$(grep -c sshd "$1" || true)\nssh+=1\nif (( ssh > 3 )); then echo "ssh: $ssh"; fi\n',
    SH + 'case "$1" in\n  docker) echo 1;;\n  ssh|curl | sudo) echo 2;; at) echo 3;;\nesac\n[[ $1 =~ (error|sudo|ssh) ]] && echo 4\n',
    SH + "git -C \"$1\" log --oneline | sort -rn | head\n",
    PY + "import csv, json, re, subprocess, sys\nfrom urllib.parse import quote\nprint({'token': 1, 'age': 2}, quote('a b'))\n",
    PY + "from pathlib import Path\nwhile True:\n    break\n",
    PY + "import asyncio, socket, sys\nfrom http import HTTPStatus\nfrom pathlib import Path\nprint(*Path(sys.argv[1]).glob('*/tokens.json'))\n",
])
def test_ordinary_scripts_pass(script):
    assert screen(script).ok, screen(script).rules
    assert screen(script).language == ("python" if script.startswith(PY) else "bash")


def test_a_long_line_is_screened_quickly():
    began = time.monotonic()
    for body in ("a/" * 30_000, " " * 60_000, "$(" * 30_000, "'" * 60_000, "\n" * 60_000, "id_" * 20_000, "exec " * 12_000,
                 "\"\\\"" * 20_000, "((" * 30_000, "=~" * 30_000, "a|" * 30_000, ";;a|" * 15_000, "<<a\n" * 15_000, " #" * 30_000):
        screen(SH + body)
    assert time.monotonic() - began < 2
