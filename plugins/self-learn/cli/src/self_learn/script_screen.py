"""S-160, S-261: a quick check of a helper script, before a review is paid for.

It is not what keeps a script harmless: ``script_box``'s container does that
at the moment one runs, whatever this module missed. It refuses a script that
is not one (language, size, broken text), one that cannot work inside the
container (it needs a network, a socket or a service), and two signs of a
script that should not exist: credential names and encoded payloads.
"""
from __future__ import annotations

import ast
import re
import warnings
from collections.abc import Iterable
from dataclasses import dataclass

#: Names that mean a credential wherever they appear in a script's strings.
_CREDENTIAL_ANYWHERE = r"\.env\b|\.ssh\b|hosts\.yml|\.aws\b|\.gnupg\b|\.netrc\b|/proc/(?:self|thread-self|[0-9]+)/environ\b|rclone\.conf|\.docker/config\.json|\.npmrc\b|\.pgpass\b|\.git-credentials\b|\.kube/config|\.password-store\b|\.config/gh\b|\bid_(?:rsa|dsa|ecdsa|ed25519)|/etc/g?shadow\b"
#: Words that mean one only as (part of) a path: "token" is also a dictionary
#: key, "age" a column and ".key" a jq filter.
_CREDENTIAL_PATH = r"credentials|token|(?:^|/)age(?:/|$)|(?:^|/)id_[a-z0-9_*?-]+|(?:^|/)shadow\b|\.(?:pem|key)\b"
CREDENTIAL_ANYWHERE = re.compile("(?i)" + _CREDENTIAL_ANYWHERE)
#: For a PATH (a file a script opens, a source path given to `draft`).
CREDENTIAL = re.compile("(?i)" + _CREDENTIAL_ANYWHERE + "|" + _CREDENTIAL_PATH)

#: Programs that need a network, a socket, a service or another user: none of
#: that exists in the container, so the script could only fail there.
_ABSENT = ("curl wget aria2c nc ncat netcat telnet ftp sftp ssh scp ping dig nslookup pip pip3 pipx uv npm npx pnpm yarn "
           "cargo pacman paru yay apt apt-get dnf brew flatpak gh aws sudo su doas pkexec systemctl systemd-run loginctl "
           "crontab at notify-send hyprctl docker podman").split()
_COMMAND = re.compile(
    r"(?:^|[|;&(`]|\b(?:if|elif|while|until|then|do|else|exec|command|env|time|nohup|xargs)[ \t])[ \t]*(?:[\w./-]*/)?(" + "|".join(map(re.escape, _ABSENT))
    + r")(?![\w./-])", re.MULTILINE)
#: Python modules for the same reason. `asyncio` opens a socket pair for its
#: own event loop, which the container refuses.
_MODULES = frozenset("socket ssl http urllib3 requests httpx aiohttp websockets websocket ftplib smtplib imaplib poplib "
                     "telnetlib xmlrpc socketserver paramiko asyncio".split())
_BASH = ("#!/usr/bin/env bash", "#!/bin/bash", "#!/usr/bin/bash")
_PYTHON = ("#!/usr/bin/env python3", "#!/usr/bin/python3", "#!/bin/python3")


@dataclass(frozen=True)
class Screen:
    language: str
    rules: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.rules

    def record(self) -> dict:
        return {"language": self.language, "ok": self.ok, "rules": list(self.rules)}


def screen(text: str) -> Screen:
    first = text.split("\n", 1)[0].rstrip()
    language = "bash" if first in _BASH else "python" if first in _PYTHON else "unknown"
    rules: list[str] = []
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        return Screen(language, ("syntax: the text is not valid Unicode",))
    if language == "unknown":
        rules.append(f"language: begin with {_BASH[0]} or {_PYTHON[0]}")
    if size > 64_000:
        return Screen(language, (*rules, "size: scripts must be at most 64000 bytes"))
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", text):
        rules.append("syntax: control characters and Windows line endings are refused")
    if re.search(r"base64|b64decode|fromhex", text):
        rules.append("payload: encoded payloads are refused")
    if "/dev/tcp/" in text or "/dev/udp/" in text:
        rules.append(_network("/dev/tcp and /dev/udp"))
    if language == "python":
        rules += _python(text)
    else:
        code = re.sub(r"(?m)^[ \t]*#.*$", "", text)
        rules += [_network(name) for name in dict.fromkeys(_COMMAND.findall(code))]
        rules += _credentials([code], [word for word in re.split(r"[\s'\"`;|&()<>=$]+", code) if "/" in word])
    return Screen(language, tuple(dict.fromkeys(rules)))


def _network(name: str) -> str:
    return f"container: {name} cannot work where helpers run: no network, sockets, services or administrator rights"


def _credentials(texts: Iterable[str], paths: Iterable[str]) -> list[str]:
    if any(CREDENTIAL_ANYWHERE.search(text) for text in texts) or any(CREDENTIAL.search(path) for path in paths):
        return ["credentials: known credential names are refused"]
    return []


def _python(text: str) -> list[str]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            nodes = list(ast.walk(ast.parse(text)))
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        return [f"syntax: Python cannot read it ({type(exc).__name__}: {exc})"]
    modules: list[str] = []
    for node in nodes:
        if isinstance(node, ast.Import):
            modules += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            modules += [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
    absent = [name for name in modules if name.split(".")[0] in _MODULES or name == "urllib.request"]
    strings = [node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    return ([_network(f"the Python module {name}") for name in dict.fromkeys(absent)]
            + _credentials(strings, [value for value in strings if "/" in value and not re.search(r"\s", value)]))
