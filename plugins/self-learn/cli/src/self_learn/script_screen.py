"""S-160, S-261: a quick check of a helper script, before a review is paid for.

It is not what keeps a script harmless: ``script_box``'s container does that
at the moment one runs, whatever this module missed. So it may miss things,
and must not refuse an ordinary log or summary helper: it reads commands, not
quoted text or here-documents. It refuses a script that is not one (language,
size, broken text), one that plainly needs what the container does not have (a
network, a service, administrator rights), and two signs of a script that
should not exist: credential names and encoded payloads.
"""
from __future__ import annotations

import ast
import re
import warnings
from dataclasses import dataclass

#: Names that mean a credential wherever they appear in a script's strings.
_CREDENTIAL_ANYWHERE = r"\.env\b|\.ssh\b|hosts\.yml|\.aws\b|\.gnupg\b|\.netrc\b|/proc/(?:self|thread-self|[0-9]+)/environ\b|rclone\.conf|\.docker/config\.json|\.npmrc\b|\.pgpass\b|\.git-credentials\b|\.kube/config|\.password-store\b|\.config/gh\b|\bid_(?:rsa|dsa|ecdsa|ed25519)|/etc/g?shadow\b"
#: Words that mean one only as (part of) a path: "token" is also a dictionary
#: key, "age" a column and ".key" a jq filter.
_CREDENTIAL_PATH = r"credentials|token|(?:^|/)age(?:/|$)|(?:^|/)id_[a-z0-9_*?-]+|(?:^|/)shadow\b|\.(?:pem|key)\b"
CREDENTIAL_ANYWHERE = re.compile("(?i)" + _CREDENTIAL_ANYWHERE)
#: For the source path given to `draft`.
CREDENTIAL = re.compile("(?i)" + _CREDENTIAL_ANYWHERE + "|" + _CREDENTIAL_PATH)

#: Programs that need a network, a service or another user: none of that
#: exists in the container, so the script could only fail there.
_ABSENT = ("curl wget aria2c nc ncat netcat telnet ftp sftp ssh scp ping dig nslookup pip pip3 pipx uv npm npx pnpm yarn "
           "cargo pacman paru yay apt apt-get dnf brew flatpak gh aws sudo su doas pkexec systemctl systemd-run loginctl "
           "crontab at notify-send hyprctl docker podman").split()
_COMMAND = re.compile(
    r"(?:^|[|;&(`]|\b(?:if|elif|while|until|then|do|else|exec|command|env|time|nohup|xargs)[ \t])[ \t]*(?:[\w./-]*/)?(" + "|".join(map(re.escape, _ABSENT))
    + r")(?![\w./()=+\[-])", re.MULTILINE)
#: What is not a command, in the order it is taken out: comments, quoted text
#: and escaped characters in one pass, then arithmetic, a regex after `=~`,
#: and the labels of a `case`.
_QUOTED = re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|(?<!\S)#[^\n]*""", re.DOTALL)
_OTHER_TEXT = re.compile(r"\(\([^()]*\)\)|=~[ \t]*\S+|(?:^|;;)[ \t]*\(?[^\s()|;&]+(?:[ \t]*\|[ \t]*[^\s()|;&]+)*[ \t]*\)", re.MULTILINE)
_HERE_DOCUMENT = re.compile(r"<<-?[ \t]*['\"\\]?(\w+)")
#: Python modules that do nothing without a network.
_MODULES = frozenset("http.client http.server urllib.request urllib3 requests httpx aiohttp websockets websocket ftplib smtplib "
                     "imaplib poplib telnetlib xmlrpc socketserver paramiko".split())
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
        rules += [_network(name) for name in dict.fromkeys(_COMMAND.findall(_commands(text)))]
        rules += _credentials(re.sub(r"(?m)^[ \t]*#.*$", "", text))
    return Screen(language, tuple(dict.fromkeys(rules)))


def _commands(text: str) -> str:
    """A Bash script without the parts that are text, not commands."""
    lines = text.split("\n")
    ends = {line.strip() for line in lines}
    kept: list[str] = []
    end = None
    for line in lines:
        if end is not None:
            end = None if line.strip() == end else end
            continue
        kept.append(line)
        if "<<<" not in line and (found := _HERE_DOCUMENT.search(line)) and found[1] in ends:
            end = found[1]
    code = _QUOTED.sub(lambda part: " " if part[0][0] in "\\#" else "_", "\n".join(kept))
    return _OTHER_TEXT.sub("_", code)


def _network(name: str) -> str:
    return f"container: {name} cannot work where helpers run: no network, services or administrator rights"


def _credentials(text: str) -> list[str]:
    return ["credentials: known credential names are refused"] if CREDENTIAL_ANYWHERE.search(text) else []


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
    absent = [name for name in modules if name in _MODULES or name.split(".")[0] in _MODULES]
    strings = [node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    return ([_network(f"the Python module {name}") for name in dict.fromkeys(absent)]
            + _credentials("\n".join(strings)))
