"""premises.py -- what a placed lesson rests on, and the read-only checks
that re-observe it (premise-check design, unit U1; decision row
S-104, assigned at landing).

A placed lesson can stay loaded long after the fact it rests on stopped
being true (the case that prompted this: a lesson saying "nothing binds
service X to the bus" stayed loaded for weeks after a drop-in bound it).
This module gives a lesson a short list of **premises** -- plain claims,
each optionally paired with a **probe** from a closed catalog of read-only
checks -- and the code that runs those probes. Nothing here calls a model,
writes the ledger, or takes a lock. The daily sweep, the steward input and
the sheet verb that writes the field are later units (U2, U3, U4); this
module is the schema, the catalog, the runner and the comparison they
share.

**The field.** ``premises`` on a record (frontmatter), a list of at most
:data:`MAX_PREMISES` mappings, at most :data:`MAX_PROBED` of them with a
probe::

    premises:
      - id: p1                    # p1..p4
        claim: the unit is not bound to the session bus
        probe: {kind: systemd-show, scope: user, unit: x.service, property: BindsTo}
        holds_if: absent          # changed (default) | present | absent | equals | version
        match: dbus-broker.service  # a literal; none for changed
        on_change: re-decide      # re-decide | refresh (refresh: changed only)
        source: case-0000000a#what_would_change[1]
        baseline: {state: holds, value_sha: <32 hex>, observed_at: <iso>}  # + shown
        decided_at: 2026-10-30
      - id: p2
        claim: the daemon can outlive a bus restart without reconnecting
        probe: null               # behavioural: written down, never probed

The shape follows 02 §3a.10.1 as the spec lane drafted it, with the
deviations this module's report names (literal matchers instead of
regular expressions; ``present``/``absent`` instead of ``true``/``false``;
``git rev-parse`` + ``git cat-file`` by object id instead of ``git show``;
``shown`` left out rather than ``""`` when there is nothing to show).

It is a metadata field (the ``env``/``follow_up`` class): mutable in every
status, carried over by ``replace`` (``cases.REWRITE_FIELDS``), and
validated by :meth:`records.Record.validate` through
:func:`validate_premises`. The checks come in two layers. The
**structure** (keys, kinds, shapes, limits) is checked on every load, and
a record that breaks it does not load, like any other field. The
**policy** (the secret scan, the credential-path rules, the refused key
names and systemd properties) is checked whenever premises are written
(:meth:`records.Record.set_premises`) and again before every probe runs.
A record written under an older, looser policy therefore still loads;
its refused probe is simply ``unavailable`` until a decision rewrites it.

**The probe catalog is closed** (:data:`PROBE_KINDS`). Every probe obeys,
by construction of this module rather than by convention:

- It never acts on the system. Only three programs are ever run --
  ``systemctl`` (``show`` only), ``pacman`` (``-Q`` only) and ``git``
  (``rev-parse --verify --quiet HEAD:<path>``, then ``cat-file -s`` and
  ``cat-file blob`` on the object id it printed) -- from argv lists built
  here from validated fields, and :func:`_check_argv` refuses any argv
  outside those exact shapes before the command runner is called,
  whatever runner is injected. No sudo, no pkexec, no ``busctl``/D-Bus
  method call, no network (``GIT_NO_LAZY_FETCH``), no shell, no running
  the tool a lesson is about. ``systemctl`` carries ``--no-ask-password``
  so it can never start a polkit conversation. A YAML or TOML file is
  parsed by self-learn's own Python in a second process that gets the
  file's bytes on stdin and opens nothing (:func:`_parse_apart`): a few
  hundred bytes of either can keep a parser busy, or eat memory, for
  hours, and only a process can be killed.
- stdin is ``/dev/null`` and every probe has a :data:`PROBE_TIMEOUT`
  (5 s) bound: a probe that blocks is ``unavailable``, never a hang
  (lrn-373f59d9). A command is bounded through :func:`procs.run_bounded`
  (the whole process group dies on expiry). A probe that reads the
  filesystem in this process (``path``, the file and key kinds, ``which``,
  ``git-file``'s repository lookup, ``ledger``) runs on a daemon worker
  thread that the caller stops waiting for at the bound
  (:func:`_call_bounded`): a stale NFS mount or a hung FUSE daemon can
  block a system call forever, and no thread can be killed, so the
  blocked thread is left behind and counted; at
  :data:`MAX_BLOCKED_PROBES` left-behind threads, further in-process
  probes are ``unavailable`` without starting. Children get a scrubbed
  environment (:func:`_child_env`): ``LC_ALL=C``, ``PATH``, ``HOME``,
  ``XDG_RUNTIME_DIR`` and the git safety switches -- no session bus
  address, no display, no agent sockets.
- Paths that look like credentials are refused when the premise is
  written and again, on the resolved path, when the probe runs
  (:func:`credential_path_problem`; lrn-19abaf40). The resolved path is
  checked BEFORE anything is opened, whether or not the target exists, so
  a probe cannot tell a present credential file from an absent one. File
  reads never follow a FIFO or device (``O_NONBLOCK`` + a regular-file
  check) and stop at :data:`READ_LIMIT`; a larger file is
  ``unavailable``, never a partial answer. The one exception is a
  ``file-match`` ``contains`` probe, which streams the file in chunks up
  to :data:`SEARCH_LIMIT` (so a large program file can be searched). A key probe may not name a key
  that marks a credential (``password``, ``api_key``, ``token`` ...), and
  a ``systemd-show`` probe may not read a property that carries an
  environment, a credential or a command line (``Environment``,
  ``LoadCredential``, ``ExecStart`` ...).
- File text is never stored or returned: a file probe yields a token
  (``present``/``absent``) or a hash of a line range, and an
  :class:`Observation` carries only a value hash plus a short display
  string that passed the secret scan and does not look like a random
  token (:func:`_shown`).
- A probe that cannot read its target yields ``unavailable``, which
  :func:`verdict` never reads as unchanged or as moved (the
  ``conditions.py`` fail-closed rule; lrn-6d21607e; design D3; 02
  §3a.10.2 rule 4). That includes a file that is gone, a ``git-file``
  path that is not in ``HEAD``, and a ``~/`` path when the home directory
  itself is missing: a wrong home or an unmounted filesystem must never
  look like a moved premise. Four answers ARE values, because the probe
  read its whole target and the absence is the observation: a ``path``
  probe's ``missing`` (the kind exists to report existence), a key that is
  not in a file that parsed (``<missing-key>``), a package pacman
  reports as not installed, and a ``which`` name not on the probe's PATH
  (``not-found``). A ``ledger`` reference that is not in the ledger is
  ``unavailable`` (lessons and statements are never deleted, so it means
  the wrong ledger), and so is a missing ``systemctl``, ``pacman`` or
  ``git`` (02 §3a.10.2 rule 4's "command missing").

**Placement premises (unit U8).** ``@reach``, ``@writable`` and
``@intact`` (:data:`PLACEMENT_PREMISE_IDS`) are implicit on every routed
lesson and derived by code from the lesson's placement; nobody writes
them. They are reserved here: a written premise may not use those names
as an id or as a probe kind (the id pattern ``p1..p4`` refuses them too).
U8 builds their observations with :func:`observation_from_value` (or
:func:`unavailable_observation` for "unmeasurable"), so they share the
same value hash and the same fail-closed state; they are judged by their
current state rather than a stored baseline, which is U8's comparison.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from . import scan
from .primitives import chrono, fsops, procs

__all__ = [
    "ABSENT",
    "ALLOWED_PROGRAMS",
    "BASELINE_STATES",
    "MISSING",
    "MISSING_KEY",
    "NOT_FOUND",
    "NOT_INSTALLED",
    "OUT_OF_RANGE",
    "PRESENT",
    "CLAIM_CONTRADICTED",
    "CLAIM_HOLDS",
    "CLAIM_UNJUDGED",
    "CommandResult",
    "CommandRunner",
    "HOLDS_IF_DEFAULT",
    "HOLDS_IF_VALUES",
    "MAX_BLOCKED_PROBES",
    "MAX_PREMISES",
    "MAX_PROBED",
    "ON_CHANGE_VALUES",
    "OBS_OK",
    "OBS_UNAVAILABLE",
    "Observation",
    "PLACEMENT_PREMISE_IDS",
    "PROBE_KINDS",
    "PROBE_TIMEOUT",
    "PremiseCheck",
    "PremiseError",
    "ProbeEnv",
    "ProbeRefused",
    "READ_LIMIT",
    "SEARCH_LIMIT",
    "SEARCH_CHUNK",
    "VERDICTS",
    "VERDICT_HOLDS",
    "VERDICT_MOVED",
    "VERDICT_NO_BASELINE",
    "VERDICT_NO_PROBE",
    "VERDICT_UNAVAILABLE",
    "CAUSE_MOUNT_ABSENT",
    "CAUSE_MOUNT_UNKNOWN",
    "MountTable",
    "blocked_probe_count",
    "check_record",
    "credential_path_problem",
    "default_runner",
    "intact_failing_value",
    "intact_value_sha",
    "make_baseline",
    "normalize_premises",
    "normalize_value",
    "observation_from_value",
    "observe",
    "plain_value",
    "read_mount_table",
    "run_probe",
    "unavailable_observation",
    "validate_premises",
    "validate_probe",
    "value_sha",
    "vercmp",
    "verdict",
]

# ------------------------------------------------------------- vocabulary

#: The closed probe catalog (design D3). Adding a kind is a decision, not
#: a widening: each kind is one read-only executor below.
PROBE_KINDS = frozenset(
    {
        "path", "file-match", "json-key", "yaml-key", "toml-key",
        "systemd-show", "package", "which", "git-file", "ledger",
    }
)
#: When a probed premise holds (02 §3a.10.1 as drafted by the spec lane).
#: ``changed`` (the default when ``holds_if`` is absent): while the value's
#: hash equals the baseline's. ``present``/``absent``: while ``match``
#: occurs / does not occur in the value (a literal, not a regular
#: expression -- see :func:`_matcher_problem`). ``equals``: while the
#: value equals ``match``. ``version`` (``package`` probes only): while the
#: version satisfies ``match``, up to four comma-separated
#: ``<op><version>`` clauses compared in pacman's vercmp order.
#:
#: **Key probes compare against canonical JSON.** A ``json-key`` /
#: ``yaml-key`` / ``toml-key`` value is the found node written as compact,
#: sorted-key JSON (:func:`_canonical`), so a string keeps its quotes: for
#: ``mode: plain``, ``equals`` needs ``match: '"plain"'`` -- ``match:
#: plain`` never equals it and records a ``contradicts-claim`` baseline at
#: once. ``present`` / ``absent`` look for ``match`` inside that JSON text.
#: The quotes are deliberate: a found string can then never collide with
#: the ``<missing-key>`` token.
HOLDS_IF_VALUES = frozenset({"changed", "present", "absent", "equals", "version"})
HOLDS_IF_DEFAULT = "changed"
#: ``re-decide``: a stable change puts the lesson in front of the steward.
#: ``refresh`` (only with ``holds_if: changed``): code re-records the
#: baseline with no model call (D7.4).
ON_CHANGE_VALUES = frozenset({"re-decide", "refresh"})
#: The claim judged against the value when the baseline was recorded.
#: ``contradicts-claim``: the first value already says the claim is false
#: (D10's disagreement-at-write); a ``changed`` premise's baseline always
#: ``holds`` (the value is, by definition, itself).
BASELINE_STATES = frozenset({"holds", "contradicts-claim"})
#: U8's implicit placement premises (02 §3a.10.3 as drafted): derived by
#: code, never written. The ``@`` keeps them apart from written ids.
#: `@budget` (S-147): derived only for a lesson placed in the user's
#: always-loaded CLAUDE.md (`always_budget.py`).
#: `@canon` (S-148): derived only for a placed lesson that text the user
#: wrote by hand in their own instruction files resembles (`canon_watch.py`).
#: `@disputed` (S-150): derived only for a placed lesson that an open
#: (pending or deferred) lesson is recorded as contradicting.
PLACEMENT_PREMISE_IDS = ("@reach", "@writable", "@intact", "@budget", "@canon", "@disputed")


def intact_failing_value(verdict: str, region_sha: str | None) -> str | None:
    """S-104: the value a failing ``@intact`` is observed as,
    from the compile record's verdict for a managed block and the sha256 of
    the block on disk -- ``edited:<sha256>`` for a hand-edited block,
    ``region-missing`` for one that is gone -- or ``None`` for every verdict
    that does not fail it. The ONE spelling: the sweep observes it
    (`premise_sweep`), and the verbs that fold or restore a block compare
    the block on disk with what the sweep confirmed through it, so the two
    can never disagree about which block a decision was about."""
    if verdict == "edited" and region_sha:
        return f"edited:{region_sha}"
    if verdict == "missing":
        return "region-missing"
    return None


def intact_value_sha(verdict: str, region_sha: str | None) -> str | None:
    """The stored hash (:func:`value_sha` of the normalized value) of
    :func:`intact_failing_value`, or ``None`` when the block does not fail."""
    value = intact_failing_value(verdict, region_sha)
    return value_sha(normalize_value(value)) if value is not None else None

MAX_PREMISES = 4
MAX_PROBED = 3
#: Per-probe wall-clock bound in seconds. A caller may ask for less
#: (:attr:`ProbeEnv.timeout`), never more.
PROBE_TIMEOUT = 5.0
#: In-process probes whose worker thread outlived its bound (a system call
#: blocked on a dead mount) and is still alive. At this many, further
#: in-process probes are ``unavailable`` without starting a thread, so a
#: dead mount costs at most this many stuck threads, never one per probe
#: per night.
MAX_BLOCKED_PROBES = 4
#: Timeouts in a row after which one env stops asking the same program.
GIVE_UP_AFTER = 3
#: The most a file probe reads, and the most command output kept.
READ_LIMIT = 256 * 1024
#: The most a ``file-match`` ``contains`` probe will stream through (it
#: holds one chunk at a time), and the piece size it reads. The installed
#: `claude` program is ~350 MB; 1 GiB leaves room to grow.
SEARCH_LIMIT = 1024 * 1024 * 1024
SEARCH_CHUNK = 1024 * 1024
#: Display strings longer than this are not stored (the hash still is).
SHOWN_LIMIT = 120
#: Value hashes are sha256 truncated to 32 hex characters (128 bits): the
#: secret scan's hex rule fires on runs of 48+ hex characters
#: (``scan._HEX_RUN``), so a full digest in a record would make every
#: whole-record scan (``replace``'s ``secret-record`` check) refuse it.
VALUE_SHA_CHARS = 32

OBS_OK = "ok"
OBS_UNAVAILABLE = "unavailable"
CLAIM_HOLDS = "holds"
CLAIM_CONTRADICTED = "contradicted"
CLAIM_UNJUDGED = "unjudged"

VERDICT_HOLDS = "holds"
VERDICT_MOVED = "moved"
VERDICT_UNAVAILABLE = "unavailable"
VERDICT_NO_PROBE = "no-probe"
VERDICT_NO_BASELINE = "no-baseline"
VERDICTS = frozenset(
    {VERDICT_HOLDS, VERDICT_MOVED, VERDICT_UNAVAILABLE, VERDICT_NO_PROBE, VERDICT_NO_BASELINE}
)

#: Tokens a probe yields for an observed absence or a match result. They
#: are never quoted, so no JSON-serialized key value can collide with
#: them (a found string value is always quoted by the canonical form).
#: ``missing`` is the ``path`` kind's answer for "nothing there"; the
#: kinds that read a file's content are ``unavailable`` instead when the
#: file is gone (02 §3a.10.2 rule 4).
MISSING = "missing"
PRESENT = "present"
ABSENT = "absent"
NOT_INSTALLED = "not-installed"
NOT_FOUND = "not-found"
MISSING_KEY = "<missing-key>"
OUT_OF_RANGE = "out-of-range"

#: Why an observation is ``unavailable``, when that is more than "could not
#: look" (``Observation.cause``; S-113, 02 §3a.10.2 rule 4).
#: ``mount-absent``: the target lies on a filesystem that is declared (fstab,
#: a ``.mount`` unit) or removable and is not mounted now -- the probe is
#: waiting for it, not broken (02 §3a.10.5 (3)). ``mount-unknown``: such a
#: filesystem covers the target but the mount table could not be read, so
#: whether it is mounted cannot be told; that one counts as broken like any
#: other unavailable answer (an unreadable mount table is an instrument
#: problem, not a disk that is away).
CAUSE_MOUNT_ABSENT = "mount-absent"
CAUSE_MOUNT_UNKNOWN = "mount-unknown"
#: ``platform``: the probe kind cannot run on this operating system at all
#: (:data:`WINDOWS_UNAVAILABLE` on Windows). Never broken: no fix to the
#: probe or the machine would make it answer (parity plan 6C).
CAUSE_PLATFORM = "platform"
#: The probe kinds that read Linux-only facts, and why each one cannot
#: answer on Windows. They are ``unavailable`` there (cause
#: :data:`CAUSE_PLATFORM`) before any command runs: a ``pacman.exe`` that
#: an MSYS2 install puts on PATH must not answer for this machine.
#: ``git-file`` runs on Windows (S-200, ``_premises_windows``):
#: only a repository path of Linux (``/x``) is platform-unavailable there.
WINDOWS_UNAVAILABLE = {
    "systemd-show": "unavailable on Windows: systemd-show reads systemd, which Windows does not have",
    "package": "unavailable on Windows: package asks pacman, which does not manage Windows",
}
__all__ += ["CAUSE_PLATFORM", "WINDOWS_UNAVAILABLE"]

_PREMISE_KEYS = (
    "id", "claim", "probe", "holds_if", "match", "on_change", "source",
    "baseline", "decided_at",
)
_BASELINE_KEYS = frozenset({"value_sha", "shown", "observed_at", "state"})
_PREMISE_ID_RE = re.compile(r"^p[1-%d]$" % 4)
_VALUE_SHA_RE = re.compile(r"^[0-9a-f]{%d}$" % VALUE_SHA_CHARS)
_RECORD_ID_RE = re.compile(r"^lrn-[0-9a-f]{8}$")
_STMT_ID_RE = re.compile(r"^stmt-[0-9a-f]{8}$")
_UNIT_RE = re.compile(
    r"^[A-Za-z0-9_][A-Za-z0-9:_.@\\-]{0,200}\."
    r"(service|socket|target|timer|mount|automount|path|slice|scope|swap|device)$"
)
_PROPERTY_RE = re.compile(r"^[A-Z][A-Za-z0-9]{0,63}$")
_PACKAGE_RE = re.compile(r"^[a-z0-9@_+][a-z0-9@._+-]{0,127}$")
_COMMAND_NAME_RE = re.compile(r"^[A-Za-z0-9_+][A-Za-z0-9._+-]{0,63}$")
_LINES_RE = re.compile(r"^([1-9][0-9]{0,6})(?:-([1-9][0-9]{0,6}))?$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)?$")
_VERSION_CLAUSE_RE = re.compile(r"^(>=|<=|==|!=|>|<)\s*([A-Za-z0-9:._+~-]{1,64})$")
#: A git object id (sha1 or sha256 repositories).
_OID_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
#: Display-string screens (:func:`_shown`). A run of 16+ letters, digits,
#: ``+`` or ``=`` holding both a letter and a digit looks like a key, a
#: hash or a random password; a URL with a user part can carry a password.
#: ``_``, ``-``, ``.`` and ``/`` end a run, so ordinary paths and names
#: (``x86_64-linux-gnu``, ``test_name0``) still show.
_TOKEN_RUN_RE = re.compile(r"[A-Za-z0-9+=]{16,}")
_URL_USERINFO_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/\s@]*@")
_LINES_TOKEN_RE = re.compile(r"^sha256:[0-9a-f]{%d}$" % VALUE_SHA_CHARS)

_CLAIM_LIMIT = 200
_TEXT_LIMIT = 200
_PATH_LIMIT = 512
_KEY_PART_LIMIT = 128
_KEY_DEPTH_LIMIT = 16
_MAX_LINE_SPAN = 1000
_MAX_VERSION_CLAUSES = 4
#: Canonical-form budget for a parsed key value: a YAML alias bomb is
#: cheap to load (aliases share one object) but explodes when written
#: out, so the serializer counts nodes and gives up.
_CANON_NODE_BUDGET = 10_000
_CANON_DEPTH_LIMIT = 64


def _member(value: object, allowed: frozenset[str]) -> bool:
    """``value in allowed`` that cannot raise: a list or mapping where a
    word belongs (a hand-edited record) is simply not a member."""
    return isinstance(value, str) and value in allowed


class PremiseError(ValueError):
    """A premise or probe breaks this module's schema. ``records`` turns it
    into a :class:`records.ValidationError` at load and write time."""


class ProbeRefused(PremiseError):
    """An argv outside the three allowed command shapes reached the command
    gate. Raised before any runner is called; :func:`observe` reports it
    as ``unavailable`` and nothing runs."""


# --------------------------------------------------------- text and paths


def _text_problem(
    value: object, what: str, *, limit: int = _TEXT_LIMIT, policy: bool = True
) -> str | None:
    """One line of printable text, at most *limit* characters, and (with
    *policy*) scan-clean."""
    if not isinstance(value, str) or not value.strip():
        return f"{what} must be non-empty text"
    if len(value) > limit:
        return f"{what} is longer than {limit} characters"
    if not value.isprintable():
        return f"{what} must be one line of printable text (no newline, tab or control character)"
    if policy and scan.scan(value):
        return f"{what} looks like it holds a secret (the secret scan matched it)"
    return None


#: Directory or file names that hold credentials or keys, compared
#: case-insensitively against EVERY component of a path.
_CREDENTIAL_COMPONENTS = frozenset(
    {
        ".ssh", ".gnupg", ".password-store", ".aws", ".azure", ".kube", ".pki",
        ".docker", "keyrings", "secrets", ".secrets", "gh", "bws", "bitwarden cli",
        "rclone", "sops", "age", ".env", ".netrc", ".pgpass", ".git-credentials",
        ".npmrc", ".pypirc", ".htpasswd", ".credentials.json", "credentials",
        "credentials.json", "hosts.yml", "hosts.yaml", "auth.json", "shadow",
        "gshadow", "sudoers", "authorized_keys", "known_hosts", "keys.txt",
        # Browser profiles and their stores: saved logins, cookies, keys.
        ".mozilla", "firefox", "librewolf", ".librewolf", "thunderbird", ".thunderbird",
        "google-chrome", "google-chrome-beta", "google-chrome-unstable", "chromium",
        "bravesoftware", "vivaldi", "microsoft-edge", "opera", "logins.json", "key3.db",
        "key4.db", "cert9.db", "login data", "login data for account", "web data",
        "cookies", "cookies.sqlite",
        # Network and cloud secrets: Wi-Fi keys, VPN profiles, CLI logins.
        "system-connections", "wpa_supplicant", "iwd", "gcloud", "doctl", ".terraform.d",
        "op", "kwalletd",
        # Integration 2026-10-31 (u1 gate MINOR): more stores of what was
        # typed or of logins -- vim's and less's histories, hub's GitHub
        # login, WireGuard's private keys.
        ".viminfo", ".lesshst", "hub", "wireguard",
        # S-259: files whose only job is to hold a login (mail, S3, MySQL,
        # Google Cloud, Docker's old format). Shell files stay readable:
        # refusing them would lose useful premises.
        ".authinfo", ".msmtprc", ".s3cfg", ".my.cnf", ".mylogin.cnf", ".boto",
        ".fetchmailrc", ".dockercfg", "_netrc",
    }
)
#: A component starting with one of these (``id_rsa``, ``id_ed25519``,
#: ``.env.local``) is refused.
_CREDENTIAL_PREFIXES = ("id_", ".env.")
#: A component ending with one of these (``token.env``, ``server.key``).
_CREDENTIAL_SUFFIXES = (
    ".env", ".pem", ".key", ".p12", ".pfx", ".kdbx", ".age", ".gpg", ".asc",
    ".keystore", ".jks", ".ovpn",
)
#: A component containing one of these words anywhere. ``history`` covers
#: shell and REPL histories (``.zsh_history``, ``fish_history``), which
#: hold whatever was once typed, passwords included.
_CREDENTIAL_WORDS = (
    "token", "secret", "credential", "password", "passwd", "apikey", "api_key",
    "api-key", "private", "bitwarden", "keepass", "1password", "history", "cookie",
    "wallet",
    # ``.histfile`` (zsh's HISTFILE as many configs name it) does not contain
    # "history" (integration 2026-10-31, u1 gate MINOR).
    "histfile",
)
#: Absolute trees no probe reads: process and device views (an
#: ``environ`` file, a tty that blocks), runtime sockets and agent
#: directories, root's home.
_DENIED_ROOTS = ("/proc", "/sys", "/dev", "/run", "/root", "/var/run")


def credential_path_problem(path: str, *, reads_content: bool = True) -> str | None:
    """Why *path* may not be probed, or ``None``. Lexical, case-insensitive,
    deliberately broad: a false refusal costs one premise its probe; a
    false pass could put a credential's existence or bytes in front of a
    model. ``~/`` counts as a home prefix, so ``~/.ssh/config`` is refused
    exactly like its absolute spelling. With *reads_content* (every kind
    that reads a file's bytes), a path inside a ``.git`` directory is also
    refused: a repository's ``config`` can carry a token in a remote URL.
    """
    if not isinstance(path, str) or not path:
        return "the path is empty"
    if os.name == "nt":
        return _windows_credential_problem(path, reads_content=reads_content)
    if path.startswith("/"):
        for root in _DENIED_ROOTS:
            # Removable drives are mounted under /run/media: files, not runtime state.
            if (path == root or path.startswith(root + "/")) and not path.startswith("/run/media/"):
                return f"paths under {root} are never probed"
    for part in PurePosixPath(path).parts:
        low = part.lower()
        if low in ("/", "~"):
            continue
        if low in _CREDENTIAL_COMPONENTS:
            return f"{part!r} names a credential or key location"
        if low.startswith(_CREDENTIAL_PREFIXES) or low.endswith(_CREDENTIAL_SUFFIXES):
            return f"{part!r} looks like a credential or key file"
        for word in _CREDENTIAL_WORDS:
            if word in low:
                return f"{part!r} contains {word!r}, which marks a credential"
        if reads_content and low == ".git":
            return "a file inside a .git directory may hold a credential (a remote URL)"
    return None


def _path_problem(
    value: object, what: str, *, reads_content: bool, policy: bool = True
) -> str | None:
    """An absolute or ``~/`` path: printable, no ``.``/``..``/empty
    segments, no ``~user`` form, and (with *policy*) not a credential
    location and scan-clean."""
    if not isinstance(value, str) or not value:
        return f"{what} must be a non-empty path"
    if len(value) > _PATH_LIMIT:
        return f"{what} is longer than {_PATH_LIMIT} characters"
    if not value.isprintable():
        return f"{what} must be printable, with no newline or control character"
    if os.name == "nt":
        return _windows_probe_path_problem(
            value, what, reads_content=reads_content, policy=policy
        )
    if value.startswith("/"):
        rest = value[1:]
    elif value.startswith("~/"):
        rest = value[2:]
    elif _WINDOWS_DRIVE_RE.match(value):
        # A premise a Windows machine wrote (extension 1): judged by the
        # string alone; its probe never runs here (`_drive_foreign_reason`).
        return _drive_path_problem(value, what, reads_content=reads_content, policy=policy)
    else:
        return f"{what} must be absolute or start with ~/ (got {value!r})"
    segments = rest.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        return f"{what} may not hold empty, '.' or '..' segments (got {value!r})"
    if not policy:
        return None
    problem = credential_path_problem(value, reads_content=reads_content)
    if problem is not None:
        return f"{what} is refused: {problem}"
    if scan.scan(value):
        return f"{what} looks like it holds a secret (the secret scan matched it)"
    return None


def _repo_relative_problem(value: object, what: str, *, policy: bool = True) -> str | None:
    """A path inside a repository, as git names it: relative, no
    ``.``/``..``/empty segments, and (with *policy*) not a credential
    location and scan-clean."""
    if not isinstance(value, str) or not value:
        return f"{what} must be a non-empty repository path"
    if len(value) > _PATH_LIMIT:
        return f"{what} is longer than {_PATH_LIMIT} characters"
    if not value.isprintable():
        return f"{what} must be printable, with no newline or control character"
    if value.startswith("/") or value.startswith("~"):
        return f"{what} must be relative to the repository (got {value!r})"
    if any(seg in ("", ".", "..") for seg in value.split("/")):
        return f"{what} may not hold empty, '.' or '..' segments (got {value!r})"
    if value.startswith("-"):
        return f"{what} may not start with '-'"
    if not policy:
        return None
    if os.name == "nt":
        # Only a git-file probe names a repository path, and git names it
        # with `/` on every system: Linux's rules judge it here too (the
        # Windows gate refuses a backslash in it, `_premises_windows`).
        return _posix_policy_problem(value, what, reads_content=True)
    problem = credential_path_problem(value, reads_content=True)
    if problem is not None:
        return f"{what} is refused: {problem}"
    if scan.scan(value):
        return f"{what} looks like it holds a secret (the secret scan matched it)"
    return None


# ---------------------------------------------------------- Windows paths
#
# Native Windows (parity plan, lane w6-paths). Everything below is reached
# only when ``os.name == "nt"`` at call time; the functions are pure
# (``ntpath`` and ``PureWindowsPath``, never the filesystem) so the Linux
# suite exercises them directly.
#
# A premise path on Windows is one of two shapes:
#
# - **native**: drive-rooted (``C:\x`` or ``C:/x``) or home-relative
#   (``~\x`` or ``~/x``), with no empty, ``.`` or ``..`` segment, and no
#   component Windows reads as something other than the name typed (a
#   reserved device name, an alternate data stream, a trailing dot or
#   space that Win32 strips, an 8.3 short name, a wildcard or a control
#   character). Probed here.
# - **foreign**: a path with the POSIX shape this module accepts on Linux
#   (``/x`` or ``~/x``) that cannot name a file on this machine: anything
#   starting with ``/``, or a ``~/`` path (no backslash) whose components
#   Windows cannot name. A record written on Linux must still load here,
#   so the structure accepts it; the probe answers ``unavailable`` with
#   cause ``platform`` and never runs (S-178's rule for the Linux-only
#   kinds, so such a row is never counted as broken).
#
# Network (UNC) paths are refused: opening ``\\server\share`` sends this
# machine's sign-in to that server, so a premise could leak it. Device paths
# (``\\?\``, ``\\.\``), drive-relative (``C:x``) and root-relative (``\x``)
# paths are refused: the first bypass name normalisation, the other two
# depend on a current folder or drive the sweep does not choose.

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_WINDOWS_DRIVE_RELATIVE_RE = re.compile(r"^[A-Za-z]:")
_WINDOWS_SEPARATORS_RE = re.compile(r"[\\/]")
#: The DOS device aliases, mirroring ``primitives/_names_windows._DEVICE``
#: (that module imports only on Windows; the Windows suite checks the two
#: agree). Matched against a component's stem, so ``nul.txt`` counts.
_WINDOWS_DEVICE_RE = re.compile(
    r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]", re.ASCII | re.I
)
_WINDOWS_FORBIDDEN_RE = re.compile(r'[<>"|?*\x00-\x1f]')
#: ``PROGRA~1``: an 8.3 alias names a file the credential rules cannot
#: read by its long name.
_WINDOWS_SHORT_NAME_RE = re.compile(r"~[0-9]")
#: Windows' credential and key stores, beside every name in
#: :data:`_CREDENTIAL_COMPONENTS` (a profile's ``.ssh``, ``.aws``, ``.claude``'s
#: ``.credentials.json`` keep their Linux names there). Compared
#: case-insensitively, like the Linux names.
_WINDOWS_CREDENTIAL_COMPONENTS = frozenset(
    {
        # DPAPI master keys, Credential Manager and the vaults, CryptoAPI keys.
        "protect", "vault", "crypto", "systemcertificates",
        # Browser profiles: Chromium-family "User Data", Firefox under Mozilla.
        "user data", "mozilla", "chrome", "edge", "brave-browser", "opera software",
        # GitHub CLI's login, Wi-Fi keys, OpenSSH's host keys (ProgramData\ssh).
        "github cli", "wlansvc", "ssh",
        # The registry hives of a profile; memory images and shadow copies.
        "ntuser.dat", "usrclass.dat", "pagefile.sys", "hiberfil.sys", "swapfile.sys",
        "system volume information",
        # Stored logins of the common file-transfer tools.
        "filezilla", "winscp.ini",
    }
)
_WINDOWS_CREDENTIAL_PREFIXES = ("ntuser.",)
_WINDOWS_CREDENTIAL_SUFFIXES = (".ppk", ".rdp", ".dmp")
#: Windows' ``/proc`` and ``/root``: the registry hives and the service
#: accounts' homes (``systemprofile`` lies under ``System32\config``).
#: Matched below any drive, case-insensitively.
_WINDOWS_DENIED_TREES = (
    ("windows", "system32", "config"),
    ("windows", "serviceprofiles"),
)


def _posix_shape_problem(value: str, what: str) -> str | None:
    """The shape :func:`_path_problem` accepts on Linux (``/x`` or ``~/x``,
    no empty, ``.`` or ``..`` segment), for Windows to accept a record a
    Linux machine wrote."""
    if value.startswith("/"):
        rest = value[1:]
    elif value.startswith("~/"):
        rest = value[2:]
    else:
        return f"{what} must be absolute or start with ~/ (got {value!r})"
    if any(seg in ("", ".", "..") for seg in rest.split("/")):
        return f"{what} may not hold empty, '.' or '..' segments (got {value!r})"
    return None


def _posix_credential_problem(path: str, *, reads_content: bool) -> str | None:
    """:func:`credential_path_problem`'s Linux rules, on any platform: how
    Windows judges a path that names a file on Linux (a ``/`` path, or a
    git-file's repository path), so a premise Linux accepted is accepted
    here too and ``replace`` carries it. A copy of the Linux body;
    ``test_windows_paths.py`` holds the two to the same verdicts."""
    if not isinstance(path, str) or not path:
        return "the path is empty"
    if path.startswith("/"):
        for root in _DENIED_ROOTS:
            # Removable drives are mounted under /run/media: files, not runtime state.
            if (path == root or path.startswith(root + "/")) and not path.startswith("/run/media/"):
                return f"paths under {root} are never probed"
    for part in PurePosixPath(path).parts:
        low = part.lower()
        if low in ("/", "~"):
            continue
        if low in _CREDENTIAL_COMPONENTS:
            return f"{part!r} names a credential or key location"
        if low.startswith(_CREDENTIAL_PREFIXES) or low.endswith(_CREDENTIAL_SUFFIXES):
            return f"{part!r} looks like a credential or key file"
        for word in _CREDENTIAL_WORDS:
            if word in low:
                return f"{part!r} contains {word!r}, which marks a credential"
        if reads_content and low == ".git":
            return "a file inside a .git directory may hold a credential (a remote URL)"
    return None


def _posix_policy_problem(value: str, what: str, *, reads_content: bool) -> str | None:
    """The Linux location policy and the secret scan, for a path of Linux."""
    problem = _posix_credential_problem(value, reads_content=reads_content)
    if problem is not None:
        return f"{what} is refused: {problem}"
    if scan.scan(value):
        return f"{what} looks like it holds a secret (the secret scan matched it)"
    return None


def _windows_rest(value: str) -> str | None:
    """What follows the root of a native-shaped path, or ``None``."""
    if _WINDOWS_DRIVE_RE.match(value):
        return value[3:]
    if value.startswith(("~\\", "~/")):
        return value[2:]
    return None


def _windows_shape_problem(value: str, what: str) -> str | None:
    """Why *value* is not native-shaped on Windows, or ``None``."""
    if value.startswith(("\\\\", "//")):
        if value[2:3] in ("?", "."):
            return (
                f"{what} is a Windows device path (\\\\?\\ or \\\\.\\): it bypasses "
                "the name rules, so a probe never opens one"
            )
        return (
            f"{what} is a network (UNC) path: opening one sends this machine's "
            "sign-in to the server, so a probe never does"
        )
    if value.startswith("~/") and "\\" in value:
        return (
            f"{what} mixes separators after ~/: on Linux a backslash is part of a "
            f"file name, so write ~\\... or ~/... with one separator (got {value!r})"
        )
    rest = _windows_rest(value)
    if rest is None:
        if _WINDOWS_DRIVE_RELATIVE_RE.match(value):
            return (
                f"{what} is drive-relative ({value[:2]} with no backslash after it): "
                "it depends on that drive's current folder; write "
                f"{value[:2]}\\... (got {value!r})"
            )
        if value.startswith(("\\", "/")):
            return (
                f"{what} has no drive letter, so on Windows it depends on the current "
                f"drive: write C:\\... or ~\\... (got {value!r})"
            )
        return f"{what} must start with a drive (C:\\...) or with ~\\ (got {value!r})"
    if any(seg in ("", ".", "..") for seg in _WINDOWS_SEPARATORS_RE.split(rest)):
        return f"{what} may not hold empty, '.' or '..' segments (got {value!r})"
    return None


def _windows_component_problem(part: str) -> str | None:
    """Why Windows would not open *part* as the name typed, or ``None``."""
    if ":" in part:
        return f"{part!r} names an alternate data stream (a ':' in a name)"
    if _WINDOWS_FORBIDDEN_RE.search(part):
        return f"{part!r} holds a character Windows does not allow in a name"
    if part.endswith((".", " ")):
        return (
            f"{part!r} ends in a dot or a space, which Windows strips, so it would "
            "name a different file"
        )
    if _WINDOWS_DEVICE_RE.fullmatch(part.partition(".")[0].rstrip(" ")):
        return f"{part!r} is a reserved Windows device name"
    if _WINDOWS_SHORT_NAME_RE.search(part):
        return f"{part!r} looks like an 8.3 short name (NAME~1): write the long name"
    return None


def _windows_native_problem(value: str, what: str) -> str | None:
    """Why *value* is not a native Windows path, or ``None``."""
    shape = _windows_shape_problem(value, what)
    if shape is not None:
        return shape
    for part in _WINDOWS_SEPARATORS_RE.split(_windows_rest(value) or ""):
        problem = _windows_component_problem(part)
        if problem is not None:
            return f"{what} is refused: {problem}"
    return None


def _windows_foreign_reason(value: object) -> str | None:
    """The platform reason a POSIX-shaped *value* is never probed on
    Windows (it names a file on another system), or ``None`` (native,
    malformed, or not a string)."""
    if not isinstance(value, str) or _posix_shape_problem(value, "the path") is not None:
        return None
    if value.startswith("/"):
        return "unavailable on Windows: the path names a file on Linux (it starts with /)"
    if "\\" in value:
        # ~/a\b: Windows never stores this spelling (it writes ~/a/b), so
        # Linux wrote it, and there the backslash is part of a name.
        return "unavailable on Windows: the path names a file on Linux (a backslash after ~/ is part of a Linux name)"
    problem = _windows_native_problem(value, "the path")
    if problem is not None:
        return f"unavailable on Windows: {problem}"
    return None


def _windows_probe_reason(probe: object) -> str | None:
    """:func:`_windows_foreign_reason` for the field of a probe that names
    a file of this machine (:data:`_PATH_FIELDS`: a ``path``, or a
    ``git-file``'s ``repo``)."""
    if not isinstance(probe, Mapping):
        return None
    for name in _PATH_FIELDS.get(str(probe.get("kind")), ()):
        reason = _windows_foreign_reason(probe.get(name))
        if reason is not None:
            return reason
    return None


def _windows_canonical_name(low: str) -> str:
    """The file a lower-cased component opens on NTFS: the name before a
    stream suffix (``name:stream``, ``name::$DATA``), without the dots and
    spaces Win32 strips from its end."""
    return low.partition(":")[0].rstrip(". ")


def _windows_credential_problem(path: str, *, reads_content: bool) -> str | None:
    """:func:`credential_path_problem` on Windows: every Linux rule, with
    the components split on both separators, plus the Windows stores, the
    Windows system trees, and a refusal of network and device paths.
    Case-insensitive, and compared on each component's canonical name as
    well as the name typed: the name before any stream suffix, without
    the dots and spaces Win32 strips from its end (``.ssh.``,
    ``.ssh::$INDEX_ALLOCATION`` and ``server.key::$DATA`` open ``.ssh`` and
    ``server.key``), for the stores and the system trees alike. The path
    rules (:func:`_windows_component_problem`) refuse such a name at write;
    this comparison is what keeps the credential rules right for every
    other caller (a resolved path, a ``look_at`` path)."""
    from pathlib import PureWindowsPath

    if path.startswith("/"):
        for root in _DENIED_ROOTS:
            # Removable drives are mounted under /run/media: files, not runtime state.
            if (path == root or path.startswith(root + "/")) and not path.startswith("/run/media/"):
                return f"paths under {root} are never probed"
    pure = PureWindowsPath(path)
    drive = pure.drive
    if drive.startswith("\\\\") and not re.fullmatch(r"\\\\\?\\[A-Za-z]:", drive):
        # A long-form drive path (\\?\C:\...) is a drive path; anything
        # else that starts with two separators is a share or a device.
        return "network (UNC) and device paths are never probed"
    parts = pure.parts[1:] if pure.anchor else pure.parts
    lows = [part.lower() for part in parts]
    canon = [_windows_canonical_name(low) for low in lows]
    if drive:
        for tree in _WINDOWS_DENIED_TREES:
            if tuple(canon[: len(tree)]) == tree:
                return "paths under " + "\\".join(tree) + " are never probed"
    components = _CREDENTIAL_COMPONENTS | _WINDOWS_CREDENTIAL_COMPONENTS
    prefixes = _CREDENTIAL_PREFIXES + _WINDOWS_CREDENTIAL_PREFIXES
    suffixes = _CREDENTIAL_SUFFIXES + _WINDOWS_CREDENTIAL_SUFFIXES
    for part, low, base in zip(parts, lows, canon):
        if low == "~":
            continue
        for name in {low, low.rstrip(". "), base} - {""}:
            if name in components:
                return f"{part!r} names a credential or key location"
            if name.startswith(prefixes) or name.endswith(suffixes):
                return f"{part!r} looks like a credential or key file"
            for word in _CREDENTIAL_WORDS:
                if word in name:
                    return f"{part!r} contains {word!r}, which marks a credential"
            if reads_content and name == ".git":
                return "a file inside a .git directory may hold a credential (a remote URL)"
    return None


def _windows_probe_path_problem(
    value: str, what: str, *, reads_content: bool, policy: bool
) -> str | None:
    """:func:`_path_problem` on Windows. The structure accepts a native
    path and the POSIX shape (a record from Linux loads). The policy judges
    a path by the system it belongs to: a ``/`` path names a file on Linux
    and gets Linux's rules (:func:`_posix_policy_problem`; it never runs
    here, and a premise Linux accepted must survive ``replace`` here); every
    other spelling (``C:\\``, ``C:/``, ``~\\``, ``~/``) is native and goes
    through the Windows component rules, then the Windows credential rules
    and the secret scan.

    Known limit: a ``~/`` premise written on Linux whose name Windows
    cannot hold (a ``:``, a reserved name, a trailing dot, ``NAME~1``, a
    backslash) loads here and answers ``unavailable`` (platform), but a
    Windows write that carries it (``replace``) refuses it by these rules;
    such a lesson is rewritten on Linux."""
    if _windows_shape_problem(value, what) is not None and _posix_shape_problem(value, what) is not None:
        return _windows_shape_problem(value, what)
    if not policy:
        return None
    if value.startswith("/"):
        return _posix_policy_problem(value, what, reads_content=reads_content)
    native = _windows_native_problem(value, what)
    if native is not None:
        return native
    problem = _windows_credential_problem(value, reads_content=reads_content)
    if problem is not None:
        return f"{what} is refused: {problem}"
    if scan.scan(value):
        return f"{what} looks like it holds a secret (the secret scan matched it)"
    return None


def windows_drive_path_problem(value: object, what: str = "the path") -> str | None:
    """Why *value* is not a drive-rooted Windows path (``C:\\x`` or
    ``C:/x``) whose every component Windows opens as typed, or ``None``.
    Pure: a function of the string alone, the same on every platform. The
    Windows-only checks of other modules (an overseer question's paths,
    ``look_at``) use it for "an absolute path"."""
    if not isinstance(value, str) or not value:
        return f"{what} must be a non-empty path"
    if not _WINDOWS_DRIVE_RE.match(value):
        return f"{what} must start with a drive (C:\\...) (got {value!r})"
    return _windows_native_problem(value, what)


def _drive_path_problem(
    value: str, what: str, *, reads_content: bool, policy: bool
) -> str | None:
    """A drive-rooted path on any platform, by the string alone (extension
    1: a Linux machine loads a premise a Windows machine wrote, and both
    agree on its verdict). The shape is structure; the component rules,
    the Windows credential rules and the secret scan are policy -- exactly
    what :func:`_windows_probe_path_problem` says of a drive path."""
    shape = _windows_shape_problem(value, what)
    if shape is not None:
        return shape
    if not policy:
        return None
    native = _windows_native_problem(value, what)
    if native is not None:
        return native
    problem = _windows_credential_problem(value, reads_content=reads_content)
    if problem is not None:
        return f"{what} is refused: {problem}"
    if scan.scan(value):
        return f"{what} looks like it holds a secret (the secret scan matched it)"
    return None


#: The probe fields that name a file of this machine, by kind.
_PATH_FIELDS = {
    "path": ("path",), "file-match": ("path",), "json-key": ("path",),
    "yaml-key": ("path",), "toml-key": ("path",), "git-file": ("repo",),
}


def _drive_foreign_reason(probe: object) -> str | None:
    """Off Windows: the platform reason a probe naming a drive-rooted path
    is never run (it names a file on Windows), or ``None``. Pure: no path
    is opened, statted or expanded to decide."""
    if not isinstance(probe, Mapping):
        return None
    for name in _PATH_FIELDS.get(str(probe.get("kind")), ()):
        value = probe.get(name)
        if isinstance(value, str) and _WINDOWS_DRIVE_RE.match(value):
            return "unavailable on Linux: the path names a file on Windows (it starts with a drive letter)"
    return None


def _platform_reason(probe: object) -> str | None:
    """Why *probe* belongs to the other system and never runs on this one,
    or ``None``. Pure: decided from the kind and the path strings alone.
    On Windows: a Linux-only kind (:data:`WINDOWS_UNAVAILABLE`) or a path
    on Linux (:func:`_windows_probe_reason`); elsewhere a drive-rooted path
    (:func:`_drive_foreign_reason`)."""
    if not isinstance(probe, Mapping):
        return None
    if os.name == "nt":
        kind = probe.get("kind")
        if isinstance(kind, str) and kind in WINDOWS_UNAVAILABLE:
            return WINDOWS_UNAVAILABLE[kind]
        return _windows_probe_reason(probe)
    return _drive_foreign_reason(probe)


def platform_label(probe: object, *, windows: bool | None = None) -> str | None:
    """A short label for why *probe* cannot run on this operating system
    (``doctor premises``' platform row), or ``None`` when it can.
    *windows* defaults to ``os.name == "nt"``; tests pass it. On Windows:
    the kind, for :data:`WINDOWS_UNAVAILABLE`, or ``a path on Linux``;
    elsewhere ``a path on Windows``."""
    if windows is None:
        windows = os.name == "nt"
    if not isinstance(probe, Mapping):
        return None
    if windows:
        kind = probe.get("kind")
        if isinstance(kind, str) and kind in WINDOWS_UNAVAILABLE:
            return kind
        return "a path on Linux" if _windows_probe_reason(probe) is not None else None
    return "a path on Windows" if _drive_foreign_reason(probe) is not None else None


__all__ += ["platform_label", "windows_drive_path_problem"]


def _windows_spelling(value: object) -> object:
    """The stored spelling of a native path: a home-relative path with
    ``/`` (``~\\a\\b`` -> ``~/a/b``, the one spelling Linux also loads and
    resolves against its own home), a drive path with its letter upper-case
    and ``\\`` (``c:/a/b`` -> ``C:\\a\\b``). Anything else unchanged."""
    if not isinstance(value, str):
        return value
    if value.startswith(("~\\", "~/")):
        return "~/" + "/".join(_WINDOWS_SEPARATORS_RE.split(value[2:]))
    if _WINDOWS_DRIVE_RE.match(value):
        return value[0].upper() + ":\\" + "\\".join(_WINDOWS_SEPARATORS_RE.split(value[3:]))
    return value


def _windows_respelled(premise: dict) -> dict:
    """*premise* with the probe fields that name a file of this machine
    (:data:`_PATH_FIELDS`) in :func:`_windows_spelling`. A ``git-file``'s
    ``path`` is a repository path git names, never rewritten."""
    probe = premise.get("probe")
    if not isinstance(probe, dict):
        return premise
    fields = _PATH_FIELDS.get(str(probe.get("kind")), ())
    respelled = {
        key: _windows_spelling(item) if key in fields else item
        for key, item in probe.items()
    }
    return {**premise, "probe": respelled}


def _windows_strip_long(path: str) -> str:
    """``\\\\?\\C:\\x`` -> ``C:\\x``: the long form realpath can return."""
    if re.match(r"^\\\\\?\\[A-Za-z]:", path):
        return path[4:]
    return path


def _windows_covers(point: str, target: str) -> bool:
    """:func:`_covers` for Windows paths: case-insensitive, either
    separator, ``C:\\x`` covering ``C:\\x\\a`` and ``C:\\x``, never ``C:\\xy``."""
    import ntpath

    fenced = ntpath.normcase(_windows_strip_long(point)).rstrip("\\")
    seen = ntpath.normcase(_windows_strip_long(target))
    return seen == fenced or seen.startswith(fenced + "\\")


def _windows_path_entries(path_env: str) -> tuple[list[str], list[str]]:
    """The ``PATH`` entries a Windows ``which`` probe looks in (drive-rooted
    only: a relative entry is the current folder, which is never searched)
    and the entries it will not look in (network and device paths)."""
    import ntpath

    usable: list[str] = []
    skipped: list[str] = []
    for entry in path_env.split(";"):
        entry = entry.strip().strip('"')
        if not entry:
            continue
        if entry.startswith(("\\\\", "//")):
            skipped.append(entry)
        elif _WINDOWS_DRIVE_RE.match(entry) and ntpath.isabs(entry):
            usable.append(entry)
    return usable, skipped


def _windows_which(name: str, env: "ProbeEnv") -> str | _Unavailable:
    """``which`` on Windows: the first ``PATH`` entry holding *name* (with
    each ``PATHEXT`` extension unless it has one), never the current
    folder (``shutil.which`` on Windows looks there first). An entry is
    looked in only when :func:`_windows_local_problem` passes it (a network
    or ``subst``-onto-a-share drive, or a link off this machine, is not), and
    a candidate that is itself a link is judged the same way before it is
    followed; a dangling link is not a program. ``not-found`` only when
    every entry could be looked in."""
    exts = [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
    low = name.lower()
    names = [name] if any(low.endswith(e.lower()) for e in exts) else [name + e for e in exts]
    usable, skipped = _windows_path_entries(env.path_env)
    for entry in usable:
        if _windows_local_problem(entry) is not None:
            skipped.append(entry)
            continue
        for candidate in names:
            full = os.path.join(entry, candidate)
            if not os.path.lexists(full):
                continue
            if _windows_local_problem(full) is not None:
                skipped.append(full)
                continue
            if os.path.exists(full) and not os.path.isdir(full):
                return full
    if skipped:
        return _Unavailable(
            f"{name} is not on the PATH, and the PATH directory {skipped[0]} is a network "
            "or device path, or on a drive or behind a link a probe never looks in"
        )
    return NOT_FOUND


#: ``GetDriveType``'s answers for a local disk: removable media and fixed
#: volumes (a Dev Drive, a VHD, an encrypted volume are fixed).
_WINDOWS_LOCAL_DRIVE_TYPES = {2: "removable", 3: "fixed"}
_WINDOWS_DRIVE_TYPE_NAMES = {
    0: "of an unknown type", 1: "not there", 4: "a network drive", 5: "an optical drive",
    6: "a RAM disk",
}
#: What a drive letter maps to (``QueryDosDevice``) when the files behind
#: it are on another machine: ``subst`` onto a share (``\\??\\UNC\\...``),
#: the network redirectors (SMB, WebDAV, remote desktop, the guest-folder
#: and WSL redirectors), and the multiple UNC provider.
_WINDOWS_NETWORK_TARGET_RE = re.compile(
    r"^\\\?\?\\unc\\|^\\device\\(?:mup|rdpdr|[^\\]*redirector|[^\\]*rdr)(?:\\|$)", re.I
)
#: A ``subst`` onto another drive (``\\??\\D:\\x``): that drive is classified too.
_WINDOWS_SUBST_TARGET_RE = re.compile(r"^\\\?\?\\([A-Za-z]:)")
#: How many links :func:`_windows_local_problem` follows before refusing.
_WINDOWS_LINK_DEPTH = 8


def _windows_drive_problem(drive: str, seen: frozenset[str] = frozenset()) -> str | None:
    """Windows: why the files on *drive* (``C:``) may not be touched by a
    probe, or ``None`` for a fixed or removable local drive. Asked of the
    drive letter only (``GetDriveType`` on its root and ``QueryDosDevice``
    on its name), which reaches no server. A network drive is refused (opening
    a file there sends this machine's sign-in to the server, the reason a
    UNC path is refused), so is any other drive type, and so is a letter
    mapped onto a share (``subst Z: \\\\server\\share``, a redirector device);
    a ``subst`` onto another drive is judged by that drive. When the drive
    cannot be classified, it is refused."""
    import win32file  # Windows only: pywin32

    drive = drive.upper()
    try:
        kind = win32file.GetDriveType(drive + "\\")
        targets = [t for t in win32file.QueryDosDevice(drive).split("\0") if t]
    except Exception as exc:  # noqa: BLE001 -- unclassifiable is refused
        return f"the drive {drive} cannot be classified ({type(exc).__name__}), so a probe never opens it"
    if kind not in _WINDOWS_LOCAL_DRIVE_TYPES:
        what = _WINDOWS_DRIVE_TYPE_NAMES.get(kind, f"of drive type {kind}")
        if kind == 4:
            return (
                f"the drive {drive} is a network drive: opening a file there sends this "
                "machine's sign-in to the server, so a probe never does"
            )
        return f"the drive {drive} is {what}, not a fixed or removable local drive, so a probe never opens it"
    if not targets:
        return f"the drive {drive} maps to no device, so a probe never opens it"
    for target in targets:
        if _WINDOWS_NETWORK_TARGET_RE.match(target):
            return (
                f"the drive {drive} is mapped onto a network folder ({target}): opening a file "
                "there sends this machine's sign-in to the server, so a probe never does"
            )
        other = _WINDOWS_SUBST_TARGET_RE.match(target)
        if other is not None:
            letter = other.group(1).upper()
            if letter == drive or letter in seen:
                return f"the drive {drive} is mapped in a loop ({target}), so a probe never opens it"
            problem = _windows_drive_problem(letter, seen | {drive})
            if problem is not None:
                return problem
    return None


def _windows_local_problem(path: str, depth: int = 0) -> str | None:
    """Windows, before a probe or a ``look_at`` check touches *path*: why it
    may not, or ``None``. *path* must be drive-rooted on a local drive
    (:func:`_windows_drive_problem`), and no link on the way to it may lead
    off this machine: each component is inspected without being followed
    (``fsops.is_link``), and a link's target is judged by this same rule
    before anything resolves through it. An application alias (a
    ``WindowsApps`` launcher) redirects nothing and passes. A component that
    cannot be inspected is refused."""
    import ntpath

    plain = _windows_strip_long(path)
    if plain.lower().startswith("\\\\?\\unc\\") or plain.startswith(("\\\\", "//")):
        return f"{path} is on a network share: opening it sends this machine's sign-in to the server, so a probe never does"
    if not _WINDOWS_DRIVE_RE.match(plain):
        return f"{path} is not on a drive letter, so a probe never opens it"
    problem = _windows_drive_problem(plain[:2])
    if problem is not None:
        return problem
    current = plain[:2] + "\\"
    for part in _WINDOWS_SEPARATORS_RE.split(plain[3:]):
        if not part:
            continue
        current = ntpath.join(current, part)
        try:
            linked = fsops.is_link(Path(current))
        except OSError as exc:
            return f"{current} cannot be checked for a link ({type(exc).__name__}), so a probe never opens it"
        if not linked:
            continue
        try:
            target = os.readlink(current)
        except OSError:
            try:
                # IO_REPARSE_TAG_APPEXECLINK (``stat`` names it on Windows only).
                alias = getattr(os.lstat(current), "st_reparse_tag", 0) == 0x8000001B
            except (OSError, AttributeError):
                alias = False
            if alias:
                continue
            return f"the link {current} cannot be read, so a probe never follows it"
        if target.startswith("\\??\\"):
            target = "\\\\?\\" + target[4:]
        if not ntpath.isabs(target) and not target.startswith(("\\", "/")):
            target = ntpath.join(ntpath.dirname(current), target)
        if depth >= _WINDOWS_LINK_DEPTH:
            return f"{path} goes through more than {_WINDOWS_LINK_DEPTH} links, so a probe never follows it"
        problem = _windows_local_problem(target, depth + 1)
        if problem is not None:
            return problem
    return None


def _expand(path: str, home: Path) -> str:
    """``~/x`` against *home*; an absolute path as it is."""
    if os.name == "nt" and path.startswith("~\\"):
        return str(home) + "\\" + path[2:]
    if path.startswith("~/"):
        return str(home) + "/" + path[2:]
    return path


#: Words that mark a config key as holding a credential, matched against
#: the key part's words (split on punctuation and camelCase): ``api_key``,
#: ``accessKey``, ``client_secret``, ``db.password``. A key part that is
#: one of these words, or holds one of :data:`_SECRET_KEY_STEMS` anywhere,
#: is refused, because a key probe's value could be stored as ``shown``
#: and the secret scan cannot recognise a short password or a bare hex
#: key once the key name is gone.
_SECRET_KEY_WORDS = frozenset(
    {
        "password", "passwords", "passwd", "passphrase", "pass", "pwd", "pw", "secret",
        "secrets", "token", "tokens", "credential", "credentials", "creds", "apikey",
        "key", "keys", "privkey", "private", "auth", "authorization", "cookie",
        "cookies", "bearer", "signature", "salt", "otp", "totp", "pin", "cert",
        "certificate", "dsn", "webhook", "psk", "passcode",
    }
)
#: Stems matched inside the key part with punctuation removed
#: (``clientSecret``, ``db-password``, ``x_api_key``). ``auth`` is a whole
#: word only (above): as a stem it would refuse ``author``.
_SECRET_KEY_STEMS = (
    "password", "passwd", "passphrase", "secret", "token", "credential", "apikey",
    "privatekey", "accesskey", "secretkey", "cookie", "bearer",
)
_KEY_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")


def _secret_key_word(part: str) -> str | None:
    """The word in a key part that marks a credential, or ``None``."""
    for word in _KEY_WORD_RE.findall(part):
        if word.lower() in _SECRET_KEY_WORDS:
            return word.lower()
    flat = re.sub(r"[^a-z0-9]", "", part.lower())
    for stem in _SECRET_KEY_STEMS:
        if stem in flat:
            return stem
    return None


#: systemd properties a ``systemd-show`` probe may never read: they carry
#: an environment (``Environment=API_KEY=...``), a credential
#: (``SetCredential=``, ``LoadCredential=``) or a command line that may
#: hold a token (``ExecStart=``), or raw input data. A lesson about a
#: unit's command line probes the unit FILE with ``file-match`` instead.
_SYSTEMD_REFUSED_PREFIXES = ("Exec", "StandardInput")
_SYSTEMD_REFUSED_PARTS = ("Environment", "Credential", "LogExtraFields")
_SYSTEMD_REFUSED_WORDS = ("password", "passwd", "passphrase", "secret", "token")


def _systemd_property_problem(prop: str) -> str | None:
    """Why a ``systemd-show`` probe may not read *prop*, or ``None``."""
    if (
        prop.startswith(_SYSTEMD_REFUSED_PREFIXES)
        or any(part in prop for part in _SYSTEMD_REFUSED_PARTS)
        or any(word in prop.lower() for word in _SYSTEMD_REFUSED_WORDS)
    ):
        return (
            f"systemd-show probe property {prop!r} is refused: it can carry an "
            "environment, a credential or a command line"
        )
    return None


# ------------------------------------------------------- probe validation


def _key_parts(value: object) -> list[str | int] | None:
    """The key path as a list, or ``None`` when malformed (structure only;
    :func:`_key_problem` adds the policy). A string is split on ``.`` (a
    key that itself holds a dot needs the list form)."""
    if isinstance(value, str):
        parts: list[Any] = value.split(".")
    elif isinstance(value, list):
        parts = list(value)
    else:
        return None
    if not 1 <= len(parts) <= _KEY_DEPTH_LIMIT:
        return None
    out: list[str | int] = []
    for part in parts:
        if isinstance(part, bool):
            return None
        if isinstance(part, int):
            if part < 0:
                return None
            out.append(int(part))
        elif isinstance(part, str):
            if _text_problem(part, "key", limit=_KEY_PART_LIMIT, policy=False) is not None:
                return None
            out.append(str(part))
        else:
            return None
    return out


def _key_problem(value: object, kind: str, *, policy: bool) -> str | None:
    parts = _key_parts(value)
    if parts is None:
        return (
            f"{kind} probe key must be a dotted string or a list of 1-"
            f"{_KEY_DEPTH_LIMIT} names and indexes"
        )
    if not policy:
        return None
    for part in parts:
        if not isinstance(part, str):
            continue
        if scan.scan(part):
            return f"{kind} probe key looks like it holds a secret (the secret scan matched it)"
        word = _secret_key_word(part)
        if word is not None:
            return (
                f"{kind} probe key {part!r} is refused: {word!r} marks a credential, "
                "and its value could be stored"
            )
    return None


def _line_span(value: object) -> tuple[int, int] | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return (int(value), int(value)) if value >= 1 else None
    if not isinstance(value, str):
        return None
    m = _LINES_RE.match(value)
    if m is None:
        return None
    first = int(m.group(1))
    last = int(m.group(2)) if m.group(2) else first
    if last < first or last - first >= _MAX_LINE_SPAN:
        return None
    return (first, last)


def _matcher_problem(probe: Mapping, kind: str, *, policy: bool = True) -> str | None:
    """A file-reading probe names exactly one of ``contains`` (a literal
    anywhere in the file), ``line`` (a line equal to it, ignoring the
    whitespace around it) or ``lines`` (``A`` or ``A-B``: the hash of that
    line range). No regular expressions: Python's ``re`` cannot be bounded
    in time, and a pattern written by a model over a 256 KiB file could
    hang the sweep."""
    given = [k for k in ("contains", "line", "lines") if k in probe]
    if len(given) != 1:
        return f"a {kind} probe names exactly one of contains, line or lines"
    key = given[0]
    if key == "lines":
        if _line_span(probe["lines"]) is None:
            return (
                f"{kind} probe lines must be 'A' or 'A-B' with 1 <= A <= B "
                f"and at most {_MAX_LINE_SPAN} lines"
            )
        return None
    return _text_problem(probe[key], f"{kind} probe {key}", policy=policy)


_PROBE_FIELDS: dict[str, frozenset[str]] = {
    "path": frozenset({"kind", "path"}),
    "file-match": frozenset({"kind", "path", "contains", "line", "lines"}),
    "json-key": frozenset({"kind", "path", "key"}),
    "yaml-key": frozenset({"kind", "path", "key"}),
    "toml-key": frozenset({"kind", "path", "key"}),
    "systemd-show": frozenset({"kind", "scope", "unit", "property"}),
    "package": frozenset({"kind", "name"}),
    "which": frozenset({"kind", "name"}),
    "git-file": frozenset({"kind", "repo", "path", "contains", "line", "lines"}),
    "ledger": frozenset({"kind", "ref"}),
}


def _probe_problem(
    probe: object, *, record_id: str | None = None, policy: bool = True
) -> str | None:
    """Why *probe* is not a catalog probe, or ``None``. *policy* adds the
    secret scan, the credential-path rules, the refused key names and the
    refused systemd properties to the structural checks (module
    docstring: structure at load, policy at write and before a run)."""
    if not isinstance(probe, Mapping):
        return f"probe must be a mapping or null, got {type(probe).__name__}"
    kind = probe.get("kind")
    if kind in PLACEMENT_PREMISE_IDS:
        return (
            f"probe kind {kind!r} is a placement premise: code derives it for every "
            "routed lesson, and it is never written"
        )
    if not isinstance(kind, str) or kind not in PROBE_KINDS:
        return f"probe kind must be one of {sorted(PROBE_KINDS)}, got {kind!r}"
    unknown = sorted(str(k) for k in probe if k not in _PROBE_FIELDS[kind])
    if unknown:
        return f"{kind} probe does not take {unknown} (allowed: {sorted(_PROBE_FIELDS[kind])})"
    if kind == "path":
        return _path_problem(
            probe.get("path"), "path probe path", reads_content=False, policy=policy
        )
    if kind == "file-match":
        return _path_problem(
            probe.get("path"), "file-match probe path", reads_content=True, policy=policy
        ) or _matcher_problem(probe, kind, policy=policy)
    if kind in ("json-key", "yaml-key", "toml-key"):
        problem = _path_problem(
            probe.get("path"), f"{kind} probe path", reads_content=True, policy=policy
        )
        if problem is not None:
            return problem
        return _key_problem(probe.get("key"), kind, policy=policy)
    if kind == "systemd-show":
        if probe.get("scope") not in ("user", "system"):
            return f"systemd-show probe scope must be user or system, got {probe.get('scope')!r}"
        unit = probe.get("unit")
        if not isinstance(unit, str) or not _UNIT_RE.match(unit):
            return f"systemd-show probe unit is not a unit name: {unit!r}"
        prop = probe.get("property")
        if not isinstance(prop, str) or not _PROPERTY_RE.match(prop):
            return f"systemd-show probe property is not a property name: {prop!r}"
        return _systemd_property_problem(prop) if policy else None
    if kind == "package":
        name = probe.get("name")
        if not isinstance(name, str) or not _PACKAGE_RE.match(name):
            return f"package probe name is not a package name: {name!r}"
        return None
    if kind == "which":
        name = probe.get("name")
        if not isinstance(name, str) or not _COMMAND_NAME_RE.match(name):
            return f"which probe name must be a bare command name, got {name!r}"
        return None
    if kind == "git-file":
        return (
            _path_problem(
                probe.get("repo"), "git-file probe repo", reads_content=True, policy=policy
            )
            or _repo_relative_problem(probe.get("path"), "git-file probe path", policy=policy)
            or _matcher_problem(probe, kind, policy=policy)
        )
    # kind == "ledger"
    ref = _ledger_ref(probe.get("ref"))
    if ref is None:
        return (
            "ledger probe ref must be lrn-<8 hex>, lrn-<8 hex>#follow_up or "
            f"stmt-<8 hex>, got {probe.get('ref')!r}"
        )
    if record_id is not None and ref[0] == record_id:
        return "a ledger probe may not name its own lesson"
    return None


def _ledger_ref(value: object) -> tuple[str, str | None] | None:
    """``(target id, part)`` for a ledger probe's ``ref``: a lesson
    (``part`` ``None``: its status), a lesson's follow-up (``part``
    ``"follow_up"``), or a statement. ``None`` when malformed."""
    if not isinstance(value, str):
        return None
    target, sep, part = value.partition("#")
    if _RECORD_ID_RE.match(target):
        if not sep:
            return (target, None)
        return (target, part) if part == "follow_up" else None
    if _STMT_ID_RE.match(target) and not sep:
        return (target, None)
    return None


def validate_probe(
    probe: object, *, record_id: str | None = None, policy: bool = True
) -> None:
    """Raise :class:`PremiseError` unless *probe* is one well-formed probe
    of the catalog. The steward's probe tool (U5) checks a probe it is
    writing with this same function. *policy* (the default) includes the
    secret scan and the credential rules; only a record load leaves it
    off."""
    problem = _probe_problem(probe, record_id=record_id, policy=policy)
    if problem is not None:
        raise PremiseError(problem)


def _version_clauses(match: str) -> list[tuple[str, str]] | None:
    clauses = [c.strip() for c in match.split(",")]
    if not 1 <= len(clauses) <= _MAX_VERSION_CLAUSES:
        return None
    out: list[tuple[str, str]] = []
    for clause in clauses:
        m = _VERSION_CLAUSE_RE.match(clause)
        if m is None:
            return None
        out.append((m.group(1), m.group(2)))
    return out


def _baseline_problem(baseline: object, *, policy: bool = True) -> str | None:
    if not isinstance(baseline, Mapping):
        return "baseline must be a mapping"
    unknown = sorted(str(k) for k in baseline if k not in _BASELINE_KEYS)
    if unknown:
        return f"baseline does not take {unknown}"
    sha = baseline.get("value_sha")
    if not isinstance(sha, str) or not _VALUE_SHA_RE.match(sha):
        return f"baseline value_sha must be {VALUE_SHA_CHARS} lowercase hex characters"
    if "shown" in baseline:
        # Absent when the value was not short and scan-clean (02 §3a.10.1).
        problem = _text_problem(
            baseline.get("shown"), "baseline shown", limit=SHOWN_LIMIT, policy=policy
        )
        if problem is not None:
            return problem
    observed_at = baseline.get("observed_at")
    if not isinstance(observed_at, (str, datetime)) or (
        isinstance(observed_at, str)
        and (not observed_at.strip() or len(observed_at) > 64 or not observed_at.isprintable())
    ):
        return "baseline needs observed_at, a timestamp"
    if not _member(baseline.get("state"), BASELINE_STATES):
        return f"baseline state must be one of {sorted(BASELINE_STATES)}"
    return None


def _file_match_problem(pid: str, probe: Mapping, effective: str, match: object) -> str | None:
    """The `holds_if` forms a `file-match`/`git-file` probe can honour."""
    if "lines" in probe:
        if effective != HOLDS_IF_DEFAULT:
            return (
                f"premise {pid}: a lines probe reads a hash, so only "
                "holds_if changed can be judged"
            )
        return None
    if effective == HOLDS_IF_DEFAULT:
        return None
    if effective == "equals" and match in (PRESENT, ABSENT):
        return None
    if effective in ("present", "absent") and match in (PRESENT, ABSENT):
        return (
            f"premise {pid}: a {probe.get('kind')} probe reads the token present "
            "or absent: write it as `holds_if: equals` with "
            f"`match: {match}`, not holds_if {effective}"
        )
    return (
        f"premise {pid}: a {probe.get('kind')} probe reads the token present "
        "or absent, never the file's text, so holds_if "
        f"{effective} with that match can never be judged: write "
        "`holds_if: equals` with `match: absent` (or `present`); the literal "
        "belongs in the probe's `contains` or `line`"
    )


def _premise_problem(premise: object, *, record_id: str | None, policy: bool) -> str | None:
    if not isinstance(premise, Mapping):
        return f"each premise must be a mapping, got {type(premise).__name__}"
    unknown = sorted(str(k) for k in premise if k not in _PREMISE_KEYS)
    if unknown:
        return f"a premise does not take {unknown} (allowed: {list(_PREMISE_KEYS)})"
    pid = premise.get("id")
    if pid in PLACEMENT_PREMISE_IDS:
        return (
            f"premise id {pid!r} is a placement premise: code derives it for every "
            "routed lesson, and it is never written"
        )
    if not isinstance(pid, str) or not _PREMISE_ID_RE.match(pid):
        return f"premise id must be p1..p{MAX_PREMISES}, got {pid!r}"
    claim = premise.get("claim")
    problem = _text_problem(claim, f"premise {pid} claim", limit=_CLAIM_LIMIT, policy=policy)
    if problem is not None:
        return problem
    if str(claim).lstrip().startswith("#"):
        # Briefs and cases render the claim as prose: no heading-shaped
        # text (the case writer's own D-i rule, `cases._refuse_headings`).
        return f"premise {pid} claim may not start with '#' (a heading-shaped line)"
    probe = premise.get("probe")
    if probe is not None:
        problem = _probe_problem(probe, record_id=record_id, policy=policy)
        if problem is not None:
            return f"premise {pid}: {problem}"
    holds_if = premise.get("holds_if")
    match = premise.get("match")
    if holds_if is not None or match is not None:
        if probe is None:
            return f"premise {pid}: holds_if and match need a probe"
        effective = HOLDS_IF_DEFAULT if holds_if is None else holds_if
        if not _member(effective, HOLDS_IF_VALUES):
            return f"premise {pid}: holds_if must be one of {sorted(HOLDS_IF_VALUES)}"
        if effective == HOLDS_IF_DEFAULT:
            if match is not None:
                return f"premise {pid}: holds_if changed takes no match"
        else:
            problem = _text_problem(match, f"premise {pid} match", policy=policy)
            if problem is not None:
                return problem
        if policy and probe.get("kind") in ("file-match", "git-file"):
            # Policy, not structure: a record written before this rule still
            # loads (`observe` reads it unavailable until rewritten). These
            # probes read the token present/absent (or a line-range hash),
            # never the file's text: a literal in `match` can never be found
            # in the value, so `absent` would always hold (a dead check) and
            # `present` would always be contradicted.
            problem = _file_match_problem(pid, probe, effective, match)
            if problem is not None:
                return problem
        if effective == "version":
            if probe.get("kind") != "package":
                return f"premise {pid}: holds_if version needs a package probe"
            if _version_clauses(str(match)) is None:
                return (
                    f"premise {pid}: a version match is up to "
                    f"{_MAX_VERSION_CLAUSES} comma-separated '<op><version>' clauses "
                    "(op: >= > <= < == !=)"
                )
    on_change = premise.get("on_change")
    if on_change is not None:
        if probe is None:
            return f"premise {pid}: on_change needs a probe"
        if not _member(on_change, ON_CHANGE_VALUES):
            return f"premise {pid}: on_change must be one of {sorted(ON_CHANGE_VALUES)}"
        if on_change == "refresh" and holds_if not in (None, HOLDS_IF_DEFAULT):
            return f"premise {pid}: on_change refresh is only for holds_if changed"
    source = premise.get("source")
    if source is not None:
        problem = _text_problem(source, f"premise {pid} source", policy=policy)
        if problem is not None:
            return problem
    baseline = premise.get("baseline")
    if baseline is not None:
        if probe is None:
            return f"premise {pid}: a premise with no probe has no baseline"
        problem = _baseline_problem(baseline, policy=policy)
        if problem is not None:
            return f"premise {pid}: {problem}"
    decided_at = premise.get("decided_at")
    if decided_at is not None and not (
        isinstance(decided_at, (date, datetime))
        or (isinstance(decided_at, str) and _DATE_RE.match(decided_at))
    ):
        return f"premise {pid}: decided_at must be a date"
    return None


def validate_premises(
    value: object, *, record_id: str | None = None, policy: bool = True
) -> None:
    """Raise :class:`PremiseError` unless *value* is a well-formed
    ``premises`` list. An empty list is valid: it says "this lesson rests
    on nothing checkable", so the backfill (U6) does not offer it again.
    *record_id*, when given, refuses a ledger probe on the lesson itself.

    *policy* (the default) adds the secret scan, the credential-path rules
    and the refused key names and systemd properties. Every write checks
    with it on. :meth:`records.Record.validate` checks with it OFF, so a
    record written under an older, looser policy still loads after the
    policy tightens; :func:`run_probe` checks with it on before running, so
    such a probe is ``unavailable`` rather than run."""
    if not isinstance(value, list):
        raise PremiseError(f"premises must be a list, got {type(value).__name__}")
    if len(value) > MAX_PREMISES:
        raise PremiseError(
            f"a lesson has at most {MAX_PREMISES} premises (got {len(value)}); "
            "one that needs more is about too many things"
        )
    seen: set[str] = set()
    probed = 0
    for premise in value:
        problem = _premise_problem(premise, record_id=record_id, policy=policy)
        if problem is not None:
            raise PremiseError(problem)
        pid = premise["id"]
        if pid in seen:
            raise PremiseError(f"duplicate premise id {pid!r}")
        seen.add(pid)
        if premise.get("probe") is not None:
            probed += 1
    if probed > MAX_PROBED:
        raise PremiseError(
            f"at most {MAX_PROBED} premises of a lesson carry a probe (got {probed})"
        )


def plain_value(value: Any) -> Any:
    """A plain-Python deep copy of a loaded YAML value: mappings, lists,
    str/int/float/bool/None, and dates as ISO text."""
    if isinstance(value, Mapping):
        return {str(k): plain_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain_value(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, datetime):
        moment = value if value.tzinfo is None else value.astimezone(timezone.utc)
        return moment.strftime(chrono.ISO_FORMAT)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return str(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    return value


def normalize_premises(value: object, *, record_id: str | None = None) -> list[dict]:
    """Validate *value* and return it as plain dicts in the field's
    canonical key order (``id, claim, probe, holds_if, match, on_change,
    source, baseline, decided_at``), dates as ISO text. What
    :meth:`records.Record.set_premises` stores."""
    validate_premises(value, record_id=record_id)
    out: list[dict] = []
    for premise in value:  # type: ignore[union-attr]  # validated a list above
        plain = plain_value(premise)
        out.append({k: plain[k] for k in _PREMISE_KEYS if k in plain})
    if os.name == "nt":
        out = [_windows_respelled(premise) for premise in out]
    return out


# ------------------------------------------------------------------ vercmp


def _rpmvercmp(a: str, b: str) -> int:
    """pacman's ``rpmvercmp`` (lib/libalpm/version.c), ASCII classes as in
    the C locale: alternating numeric and alphabetic segments, numeric
    beats alphabetic, a longer separator run wins, and a trailing
    alphabetic segment loses to nothing (``1.5b`` < ``1.5``)."""
    if a == b:
        return 0
    one = ptr1 = 0
    two = ptr2 = 0
    la, lb = len(a), len(b)
    while one < la and two < lb:
        while one < la and not _isalnum(a[one]):
            one += 1
        while two < lb and not _isalnum(b[two]):
            two += 1
        if not (one < la and two < lb):
            break
        if (one - ptr1) != (two - ptr2):
            return -1 if (one - ptr1) < (two - ptr2) else 1
        ptr1, ptr2 = one, two
        if _isdigit(a[ptr1]):
            while ptr1 < la and _isdigit(a[ptr1]):
                ptr1 += 1
            while ptr2 < lb and _isdigit(b[ptr2]):
                ptr2 += 1
            isnum = True
        else:
            while ptr1 < la and _isalpha(a[ptr1]):
                ptr1 += 1
            while ptr2 < lb and _isalpha(b[ptr2]):
                ptr2 += 1
            isnum = False
        if one == ptr1:
            return -1  # unreachable in practice; the C code's arbitrary answer
        if two == ptr2:
            return 1 if isnum else -1
        seg1, seg2 = a[one:ptr1], b[two:ptr2]
        if isnum:
            seg1 = seg1.lstrip("0")
            seg2 = seg2.lstrip("0")
            if len(seg1) != len(seg2):
                return 1 if len(seg1) > len(seg2) else -1
        if seg1 != seg2:
            return -1 if seg1 < seg2 else 1
        one, two = ptr1, ptr2
    if one >= la and two >= lb:
        return 0
    rest1 = a[one] if one < la else ""
    rest2 = b[two] if two < lb else ""
    if (not rest1 and not _isalpha(rest2)) or _isalpha(rest1):
        return -1
    return 1


def _isdigit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _isalpha(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z")


def _isalnum(ch: str) -> bool:
    return _isdigit(ch) or _isalpha(ch)


def _parse_evr(evr: str) -> tuple[str, str, str | None]:
    """``epoch:version-release`` as pacman's ``parseEVR`` splits it: the
    epoch is the leading digits before a ``:`` (else ``0``), the release
    follows the LAST ``-`` after the epoch."""
    s = 0
    while s < len(evr) and _isdigit(evr[s]):
        s += 1
    # `se = strrchr(s, '-')`: the last '-' at or after the epoch terminator.
    dash = evr.rfind("-", s)
    if s < len(evr) and evr[s] == ":":
        epoch = evr[:s] or "0"
        start = s + 1
    else:
        epoch = "0"
        start = 0
    if dash == -1:
        return epoch, evr[start:], None
    return epoch, evr[start:dash], evr[dash + 1:]


def vercmp(a: str, b: str) -> int:
    """``alpm_pkg_vercmp``: -1, 0 or 1. Releases are compared only when
    both versions carry one (``1.5`` equals ``1.5-1``)."""
    if a == b:
        return 0
    e1, v1, r1 = _parse_evr(a)
    e2, v2, r2 = _parse_evr(b)
    ret = _rpmvercmp(e1, e2)
    if ret == 0:
        ret = _rpmvercmp(v1, v2)
        if ret == 0 and r1 is not None and r2 is not None:
            ret = _rpmvercmp(r1, r2)
    return ret


def _version_holds(value: str, match: str) -> bool:
    clauses = _version_clauses(match)
    if clauses is None or not value or value in (NOT_INSTALLED, MISSING):
        return False
    for op, wanted in clauses:
        c = vercmp(value, wanted)
        ok = {
            ">=": c >= 0, ">": c > 0, "<=": c <= 0, "<": c < 0, "==": c == 0, "!=": c != 0,
        }[op]
        if not ok:
            return False
    return True


# ------------------------------------------------------------------ runner


@dataclass(frozen=True)
class CommandResult:
    """What a command runner returns: the exit status and raw output."""

    returncode: int
    stdout: bytes
    stderr: bytes


#: ``runner(argv, env, timeout) -> CommandResult``. May raise
#: :class:`subprocess.TimeoutExpired` or :class:`OSError`; either makes
#: the probe ``unavailable``. Tests inject one; the default runs the
#: command through :func:`procs.run_bounded`.
CommandRunner = Callable[[list[str], dict[str, str], float], CommandResult]


def default_runner(argv: list[str], env: dict[str, str], timeout: float) -> CommandResult:
    """Run *argv* with stdin ``/dev/null`` (``run_bounded`` passes
    ``DEVNULL`` when there is no input), cwd ``/``, the given environment,
    and the process group killed at *timeout*. Windows:
    :func:`_premises_windows.default_runner`."""
    if os.name == "nt":
        from . import _premises_windows

        return _premises_windows.default_runner(argv, env, timeout)
    proc = procs.run_bounded(argv, timeout=timeout, cwd="/", env=env, binary=True)
    return CommandResult(proc.returncode, proc.stdout or b"", proc.stderr or b"")


def _process_path() -> str:
    return os.environ.get("PATH") or os.defpath


def _process_home() -> Path:
    return Path(os.path.expanduser("~"))


@dataclass(frozen=True)
class MountTable:
    """What the mount table says, for telling a deleted path from one whose
    filesystem is not there (02 §3a.10.2 rule 4). ``current``: mount point
    -> filesystem type of the topmost mount there (an ``autofs`` entry with
    nothing mounted on top is an automount that did not mount).
    ``declared``: the mount points the system is configured to have
    (``/etc/fstab``'s second field, and ``Where=`` of the ``.mount`` and
    ``.automount`` units in ``/etc/systemd/system``). ``readable``: whether
    ``current`` could be read at all."""

    current: Mapping[str, str]
    declared: frozenset[str]
    readable: bool


_OCTAL_ESCAPE_RE = re.compile(r"\\([0-7]{3})")


def _unescape_mount(text: str) -> str:
    """``\\040`` and friends, as the kernel and fstab write a space, a tab,
    a newline or a backslash inside a mount point."""
    return _OCTAL_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 8)), text)


def _mount_point(text: str) -> str | None:
    point = _unescape_mount(text)
    if not point.startswith("/"):
        return None
    return os.path.normpath(point)


def _read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read(4 * 1024 * 1024)
    except OSError:
        return None


def read_mount_table(
    mountinfo: str = "/proc/self/mountinfo",
    fstab: str = "/etc/fstab",
    units_dir: str = "/etc/systemd/system",
) -> MountTable:
    """Read the mount table: three plain file reads, never a command and
    never a write, so the "never acts on the system" rule holds. Total:
    an unreadable piece is left empty (``readable`` false for the live
    table), never an exception."""
    if os.name == "nt":
        # Windows has no mount table; a C:\proc or C:\etc folder is not one.
        return MountTable(current={}, declared=frozenset(), readable=False)
    current: dict[str, str] = {}
    text = _read_text(mountinfo)
    readable = text is not None
    for line in (text or "").splitlines():
        fields = line.split(" ")
        try:
            sep = fields.index("-", 6)
        except ValueError:
            continue
        if len(fields) <= sep + 1:
            continue
        point = _mount_point(fields[4])
        if point is not None:
            # Later lines are mounted on top of earlier ones at the same point.
            current[point] = fields[sep + 1]
    declared: set[str] = set()
    for line in (_read_text(fstab) or "").splitlines():
        fields = line.split()
        if len(fields) < 2 or fields[0].startswith("#"):
            continue
        if fields[1] in ("none", "swap") or (len(fields) > 2 and fields[2] == "swap"):
            continue
        point = _mount_point(fields[1])
        if point is not None:
            declared.add(point)
    try:
        units = sorted(
            p for p in Path(units_dir).iterdir() if p.suffix in (".mount", ".automount")
        )
    except OSError:
        units = []
    for unit in units:
        for line in (_read_text(str(unit)) or "").splitlines():
            key, sep_, value = line.strip().partition("=")
            if sep_ and key.strip() == "Where":
                point = _mount_point(value.strip())
                if point is not None:
                    declared.add(point)
    return MountTable(current=current, declared=frozenset(declared), readable=readable)


_UNREADABLE_MOUNTS = MountTable(current={}, declared=frozenset(), readable=False)


@dataclass(frozen=True)
class ProbeEnv:
    """Everything a probe reads from outside its own fields.

    ``home``: what ``~/`` means. ``path_env``: the ``PATH`` the three
    programs and ``which`` are resolved on. ``runner``: the command runner.
    ``ledger_home``: the ledger ``ledger`` probes read (``None``: those
    probes are unavailable). ``runtime_dir``: ``XDG_RUNTIME_DIR`` for
    ``systemctl --user``. ``timeout``: per-probe bound in seconds, capped
    at :data:`PROBE_TIMEOUT`. ``now``: the clock observations are stamped
    with. ``mounts``: reads the :class:`MountTable` (tests inject one);
    it is read at most once per env (:meth:`mount_table`), and the sweep
    makes one env per sweep. ``denied_roots``: directories no probe of this
    env may read or stat (the steward's read fence on the kept session
    copies, S-113); checked on the resolved path."""

    home: Path = field(default_factory=_process_home)
    path_env: str = field(default_factory=_process_path)
    runner: CommandRunner = default_runner
    ledger_home: Path | None = None
    runtime_dir: str | None = field(default_factory=lambda: os.environ.get("XDG_RUNTIME_DIR"))
    timeout: float = PROBE_TIMEOUT
    now: Callable[[], str] = chrono.now_iso
    mounts: Callable[[], MountTable] = read_mount_table
    denied_roots: tuple[str, ...] = ()
    _mount_cache: list = field(default_factory=list, init=False, repr=False, compare=False)
    _timeouts: dict[str, int] = field(default_factory=dict, init=False, repr=False, compare=False)

    def gave_up(self, name: str) -> bool:
        """Has *name* (a program, or one file's parse) run out of time
        :data:`GIVE_UP_AFTER` times in a row for this env? Each probe is
        bounded, but a hung ``systemctl`` would cost its bound again for
        every premise of the sweep, with the steward waiting behind it."""
        return self._timeouts.get(name, 0) >= GIVE_UP_AFTER

    def timed_out(self, name: str) -> None:
        self._timeouts[name] = self._timeouts.get(name, 0) + 1

    def answered(self, name: str) -> None:
        self._timeouts.pop(name, None)

    def mount_table(self) -> MountTable:
        """The mount table, read on first use and kept for this env's life.
        A reader that raises reads as an unreadable table."""
        if not self._mount_cache:
            try:
                table = self.mounts()
            except Exception:  # noqa: BLE001 -- an injected reader must not take a probe down
                table = _UNREADABLE_MOUNTS
            self._mount_cache.append(table if isinstance(table, MountTable) else _UNREADABLE_MOUNTS)
        return self._mount_cache[0]

    def bounded_timeout(self) -> float:
        try:
            wanted = float(self.timeout)
        except (TypeError, ValueError):
            return PROBE_TIMEOUT
        if wanted != wanted or wanted <= 0:  # NaN or non-positive
            return PROBE_TIMEOUT
        return min(wanted, PROBE_TIMEOUT)


def _child_env(env: ProbeEnv) -> dict[str, str]:
    """The whole environment a probe command gets. Nothing is inherited:
    no ``DBUS_SESSION_BUS_ADDRESS``, ``DISPLAY``, ``WAYLAND_DISPLAY``,
    ``SSH_AUTH_SOCK``, ``SUDO_*`` or token variables reach the child."""
    out = {
        "PATH": env.path_env,
        "HOME": str(env.home),
        "LC_ALL": "C",
        "LANG": "C",
        "NO_COLOR": "1",
        "SYSTEMD_COLORS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    if env.runtime_dir and env.runtime_dir.startswith("/") and env.runtime_dir.isprintable():
        out["XDG_RUNTIME_DIR"] = env.runtime_dir
    return out


#: The only programs a probe ever runs, by bare name on ``PATH``.
ALLOWED_PROGRAMS = frozenset({"systemctl", "pacman", "git"})


def _systemctl_argv(scope: str, unit: str, prop: str) -> list[str]:
    return [
        "systemctl", "--user" if scope == "user" else "--system", "show",
        "--no-pager", "--no-ask-password", "--property", prop, "--value", "--", unit,
    ]


def _pacman_argv(name: str) -> list[str]:
    return ["pacman", "-Q", "--", name]


_GIT_PREFIX = ("--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C")


def _git_resolve_argv(repo: str, path: str) -> list[str]:
    """``git rev-parse``: the object id of ``HEAD:<path>`` (exit 1, silent,
    when there is none)."""
    return ["git", *_GIT_PREFIX, repo, "rev-parse", "--verify", "--quiet", f"HEAD:{path}"]


def _git_size_argv(repo: str, oid: str) -> list[str]:
    """``git cat-file -s``: an object's size, asked before its bytes are
    read, so a large committed file is never loaded into memory."""
    return ["git", *_GIT_PREFIX, repo, "cat-file", "-s", oid]


def _git_blob_argv(repo: str, oid: str) -> list[str]:
    """``git cat-file blob`` by object id: the same immutable object whose
    size was just checked, so nothing can grow between the two calls."""
    return ["git", *_GIT_PREFIX, repo, "cat-file", "blob", oid]


def _git_shape_ok(args: list[str]) -> bool:
    if len(args) < 8 or tuple(args[1:6]) != _GIT_PREFIX:
        return False
    repo, tail = args[6], args[7:]
    if not repo.startswith("/") or not repo.isprintable():
        return False
    if credential_path_problem(repo, reads_content=True) is not None:
        return False
    if len(tail) == 4 and tail[:3] == ["rev-parse", "--verify", "--quiet"]:
        return tail[3].startswith("HEAD:") and (
            _repo_relative_problem(tail[3][len("HEAD:"):], "path") is None
        )
    if len(tail) == 3 and tail[0] == "cat-file" and tail[1] in ("-s", "blob"):
        return bool(_OID_RE.match(tail[2]))
    return False


def _check_argv(argv: Sequence[str]) -> None:
    """Refuse every argv that is not exactly one of the catalog shapes
    (``systemctl show``, ``pacman -Q``, and git's ``rev-parse`` /
    ``cat-file -s`` / ``cat-file blob``). This is the gate; argv builders
    above are only conveniences. Raises :class:`ProbeRefused`, so nothing
    outside the catalog -- a ``systemctl start``, a ``sudo``, a ``busctl
    call``, a ``git fetch``, a ``systemctl show`` of ``Environment`` -- can
    reach any runner, injected or not. Windows has its own gate
    (:func:`_premises_windows.check_argv`: ``git.exe`` and a drive path)."""
    if os.name == "nt":
        from . import _premises_windows

        _premises_windows.check_argv(argv)
        return
    args = list(argv)
    if not args or not all(isinstance(a, str) for a in args):
        raise ProbeRefused("a probe command must be a non-empty list of strings")
    if any("\0" in a or "\n" in a for a in args):
        raise ProbeRefused("a probe command may not hold NUL or newline characters")
    program = args[0]
    if program not in ALLOWED_PROGRAMS:
        raise ProbeRefused(
            f"{program!r} is not a probe program (allowed: {sorted(ALLOWED_PROGRAMS)})"
        )
    if program == "systemctl":
        ok = (
            len(args) == 10
            and args[1] in ("--user", "--system")
            and args[2] == "show"
            and args[3:6] == ["--no-pager", "--no-ask-password", "--property"]
            and bool(_PROPERTY_RE.match(args[6]))
            and _systemd_property_problem(args[6]) is None
            and args[7:9] == ["--value", "--"]
            and bool(_UNIT_RE.match(args[9]))
        )
    elif program == "pacman":
        ok = (
            len(args) == 4
            and args[1:3] == ["-Q", "--"]
            and bool(_PACKAGE_RE.match(args[3]))
        )
    else:  # git
        ok = _git_shape_ok(args)
    if not ok:
        raise ProbeRefused(f"{program} argv is not the catalog's read-only shape: {args!r}")


def _run_command(
    argv: list[str], env: ProbeEnv, *, timeout: float | None = None
) -> CommandResult | str:
    """Gate, then run. Returns the result, or an ``unavailable`` reason
    (timeout, missing program, output over :data:`READ_LIMIT`). A refused
    argv raises :class:`ProbeRefused` before the runner is touched.
    *timeout* (what is left of a probe's bound when it runs several
    commands) can only shorten :meth:`ProbeEnv.bounded_timeout`."""
    _check_argv(argv)
    bound = env.bounded_timeout()
    if timeout is not None:
        if timeout <= 0:
            return "timed out"
        bound = min(bound, timeout)
    if env.gave_up(argv[0]):
        return f"{argv[0]} timed out {GIVE_UP_AFTER} times in a row; not asked again in this run"
    try:
        result = env.runner(list(argv), _child_env(env), bound)
    except subprocess.TimeoutExpired:
        env.timed_out(argv[0])
        return "timed out"
    except FileNotFoundError:
        return f"{argv[0]} is not installed"
    except OSError as exc:
        return f"{argv[0]} could not run ({type(exc).__name__})"
    env.answered(argv[0])
    if len(result.stdout) > READ_LIMIT:
        return "output too large"
    return result


# ---------------------------------------------------------- normalization


def normalize_value(text: str) -> str:
    """The canonical text a value is hashed from: CRLF as LF, trailing
    whitespace off each line, blank lines off both ends. A value that
    differs only in those ways is the same observation."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = [line.rstrip() for line in lines]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def value_sha(value: str) -> str:
    """The stored hash of a normalized value (see :data:`VALUE_SHA_CHARS`)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:VALUE_SHA_CHARS]


def _token_shaped(value: str) -> bool:
    """True when *value* holds a run of 16+ letters, digits, ``+`` or
    ``=`` with both a letter and a digit (a key, a hash, a random
    password), or a URL with a user part. The secret scan's own runs start at 40 (base64) and 48
    (hex) characters, so a 32-hex API key would pass it."""
    if _URL_USERINFO_RE.search(value):
        return True
    for m in _TOKEN_RUN_RE.finditer(value):
        run = m.group(0)
        if any(c.isdigit() for c in run) and any(c.isalpha() for c in run):
            return True
    return False


def _shown(value: str) -> str:
    """The value itself when it is short, one printable line, scan-clean
    and not token-shaped (:func:`_token_shaped`); otherwise the empty
    string (the hash still records it). This module's own line-range
    token (``sha256:<32 hex>``) is shown as it is."""
    if not value or len(value) > SHOWN_LIMIT or not value.isprintable():
        return ""
    if _LINES_TOKEN_RE.match(value):
        return value
    if scan.scan(value) or _token_shaped(value) or _names_a_secret(value):
        return ""
    if any(_secret_key_word(m.group(1)) for m in _NAMED_VALUE_RE.finditer(value)):
        return ""  # `SMTP_PASS=...`, `pin: ...`: the name a key probe would refuse
    if any(_secret_key_word(word) for word in value.split()[:-1]) or _LOGIN_OPTION_RE.search(value):
        return ""  # `--pin 4711`, `mysql -phunter2`, `curl -u bob:hunter2`
    return value


#: A shown value that names one of these is never shown, whatever follows
#: it (integration 2026-10-31, u1 gate MINOR): the secret scan only flags
#: ``password=`` followed by 8 or more characters, so a short password
#: inline in a libpq conninfo string or a mount's options passed both
#: screens. The hash still records the value.
_NAMED_VALUE_RE = re.compile(r"([A-Za-z_][\w.-]*)[\"']?\s*[=:]\s*\S")
#: The options that carry a password without naming it.
_LOGIN_OPTION_RE = re.compile(r"(?:^|[\s\"'])(?:-p\s*\S|(?:-[uU]|--user|--proxy-user)[\s=]*[^\s:]+:\S)")
_LOGIN_FLAGS = ("-p", "-P", "-a", "-u", "-U", "--user", "--proxy-user")
_SECRET_WORDS_IN_A_VALUE = (
    "password", "passwd", "secret", "token", "apikey", "api_key", "api-key",
    "credential",
)


def _names_a_secret(value: str) -> bool:
    low = value.lower()
    return any(word in low for word in _SECRET_WORDS_IN_A_VALUE)


class _Budget(Exception):
    pass


def _canonical(value: Any) -> str:
    """Sorted-key compact JSON with a node and depth budget; dates as ISO
    text. Raises :class:`_Budget` past the budget."""
    count = [0]

    def walk(node: Any, depth: int) -> Any:
        count[0] += 1
        if count[0] > _CANON_NODE_BUDGET or depth > _CANON_DEPTH_LIMIT:
            raise _Budget()
        if isinstance(node, Mapping):
            return {str(k): walk(v, depth + 1) for k, v in node.items()}
        if isinstance(node, (list, tuple)):
            return [walk(v, depth + 1) for v in node]
        if isinstance(node, bool) or node is None:
            return node
        if isinstance(node, (datetime, date)):
            return plain_value(node)
        if isinstance(node, str):
            return str(node)
        if isinstance(node, int):
            return int(node)
        if isinstance(node, float):
            return float(node)
        return str(node)

    return json.dumps(walk(value, 0), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


# ----------------------------------------------------------- the executors


@dataclass(frozen=True)
class _Unavailable:
    reason: str
    cause: str = ""
    mount: str = ""


class _Unshown(str):
    """A value whose hash is kept and whose text is never shown."""


def _home_problem(path: str, env: ProbeEnv) -> _Unavailable | None:
    """A ``~/`` path when the home directory itself is not there: a wrong
    :attr:`ProbeEnv.home` or an unmounted home must never read as "the
    file is gone" (and, for a ``path`` probe, never as ``missing``)."""
    if os.name == "nt" and path.startswith("~\\") and not os.path.isdir(env.home):
        return _Unavailable("the home directory does not exist")
    if path.startswith("~/") and not os.path.isdir(env.home):
        return _Unavailable("the home directory does not exist")
    return None


def _denied_problem(real: str, env: ProbeEnv) -> _Unavailable | None:
    """S-113: the caller's own read fence
    (:attr:`ProbeEnv.denied_roots`), checked on the RESOLVED path beside
    the credential rules, so a link into a fenced tree is refused like the
    tree itself. A refusal says only that the path is fenced, never
    whether anything is there."""
    if os.name == "nt":
        for root in env.denied_roots:
            try:
                fenced = os.path.realpath(root)
            except (OSError, ValueError):
                fenced = os.path.normpath(root)
            if _windows_covers(fenced, os.path.normpath(real)):
                return _Unavailable("refused: the path lies in a directory this caller may not read")
        return None
    for root in env.denied_roots:
        try:
            fenced = os.path.realpath(root)
        except (OSError, ValueError):
            fenced = os.path.normpath(root)
        if _covers(fenced, os.path.normpath(real)):
            return _Unavailable("refused: the path lies in a directory this caller may not read")
    return None


def _resolved_problem(real: str, *, reads_content: bool, env: ProbeEnv) -> _Unavailable | None:
    problem = credential_path_problem(real, reads_content=reads_content)
    if problem is not None:
        return _Unavailable(f"the path resolves to a refused location: {problem}")
    return _denied_problem(real, env)


def _covers(point: str, target: str) -> bool:
    """Is *point* a component-wise prefix of *target* (``/mnt/x`` covers
    ``/mnt/x/a`` and ``/mnt/x``, never ``/mnt/xy``)?"""
    return target == point or target.startswith(point.rstrip("/") + "/")


def _removable_root(target: str) -> str | None:
    """The removable-media mount root *target* lies under, if any:
    ``/run/media/<user>/<label>`` (udisks) or ``/media/<label>``."""
    parts = PurePosixPath(target).parts
    if len(parts) >= 5 and parts[1:3] == ("run", "media"):
        return str(PurePosixPath(*parts[:5]))
    if len(parts) >= 3 and parts[1] == "media":
        return str(PurePosixPath(*parts[:3]))
    return None


def _absent_mount(target: str, env: ProbeEnv) -> _Unavailable | None:
    """``unavailable`` (cause ``mount-absent``) when *target* lies on a
    filesystem that ought to be there and is not mounted now, else
    ``None`` (02 §3a.10.2 rule 4). Called only once the target was found
    not to exist, so a real deletion is never hidden: with its filesystem
    mounted, a gone path keeps its own answer.

    The filesystem is the longest mount point covering *target* that is
    declared (fstab, a ``.mount``/``.automount`` unit) or a removable-media
    root. It is absent when the live table does not list it, or lists only
    an ``autofs`` trap there (an automount that did not mount). When the
    live table cannot be read, a covering declared mount makes the answer
    ``unavailable`` too (cause ``mount-unknown``): whether it is mounted
    cannot be told. ``/`` never counts: the root filesystem is mounted
    while this process runs."""
    if not target.startswith("/"):
        return None
    norm = os.path.normpath(target)
    table = env.mount_table()
    candidates = {point for point in table.declared if point != "/" and _covers(point, norm)}
    removable = _removable_root(norm)
    if removable is not None:
        candidates.add(removable)
    if not candidates:
        return None
    point = max(candidates, key=len)
    if not table.readable:
        return _Unavailable(
            f"cannot tell whether the filesystem at {point} is mounted "
            "(the mount table could not be read)",
            cause=CAUSE_MOUNT_UNKNOWN, mount=point,
        )
    fstype = table.current.get(point)
    if fstype is None:
        return _Unavailable(
            f"the filesystem mounted at {point} is not mounted",
            cause=CAUSE_MOUNT_ABSENT, mount=point,
        )
    if fstype == "autofs":
        return _Unavailable(
            f"the filesystem mounted at {point} is not mounted (its automount did not mount it)",
            cause=CAUSE_MOUNT_ABSENT, mount=point,
        )
    return None


def _automount_ahead(path: str, env: ProbeEnv, *, enters: bool) -> _Unavailable | None:
    """``unavailable`` when looking at *path* would make the system mount
    something: an automount point that is not mounted now lies on the way
    (or is *path* itself, when the probe *enters* it). Walking below such a
    point mounts it, over the network when it is a share, which rule 1
    forbids; looking at the point itself does not (stat(2),
    ``AT_NO_AUTOMOUNT``). Links are followed one step at a time, so a link
    into an automount is seen before it is crossed."""
    table = env.mount_table()
    traps = {point for point, fstype in table.current.items() if fstype == "autofs"}
    if not traps or not path.startswith("/"):
        return None
    pending = [part for part in reversed(path.split("/")) if part]
    here, links = "/", 0
    while pending:
        part = pending.pop()
        if part in (".", ".."):
            here = os.path.dirname(here) if part == ".." else here
            continue
        here = os.path.join(here, part)
        if here in traps and (pending or enters):
            return _Unavailable(
                f"the filesystem mounted at {here} is not mounted, and looking further would make its automount mount it",
                cause=CAUSE_MOUNT_ABSENT, mount=here,
            )
        try:
            target = os.readlink(here)
        except (OSError, ValueError):
            continue  # not a link, or not there: the probe itself says which
        links += 1
        if links > 40:
            return None  # a loop; resolving it reports that
        pending.extend(p for p in reversed(target.split("/")) if p)
        here = "/" if target.startswith("/") else os.path.dirname(here)
    return None


def _open_regular(path: str, env: ProbeEnv) -> tuple[int, os.stat_result] | _Unavailable:
    """Open a regular file for reading, or ``_Unavailable``. Every path
    rule lives here, so a read and a stream search share them: the
    home-directory check, the resolved-path credential and denied-root
    rules (checked BEFORE anything is opened), ``O_NOFOLLOW``, and the
    refusal of FIFOs, devices and directories without blocking. The
    caller owns the returned descriptor.

    Windows: :func:`_windows_local_problem` judges the path first, before
    the home check or anything else touches it."""
    if os.name == "nt" and (remote := _windows_local_problem(_expand(path, env.home))) is not None:
        return _Unavailable(f"refused: {remote}")
    home = _home_problem(path, env)
    if home is not None:
        return home
    expanded = _expand(path, env.home)
    trap = _automount_ahead(expanded, env, enters=True)
    if trap is not None:
        return trap
    try:
        real = os.path.realpath(expanded)
    except (OSError, ValueError) as exc:
        return _Unavailable(f"cannot resolve the path ({type(exc).__name__})")
    refused = _resolved_problem(real, reads_content=True, env=env)
    if refused is not None:
        return refused
    try:
        fd = fsops.open_regular(real, policy="premise")
    except (FileNotFoundError, NotADirectoryError):
        absent = _absent_mount(real, env)
        return absent if absent is not None else _Unavailable("the file does not exist")
    except OSError as exc:
        return _Unavailable(f"cannot open the file ({type(exc).__name__})")
    try:
        st = os.fstat(fd)
    except OSError as exc:
        os.close(fd)
        return _Unavailable(f"cannot read the file ({type(exc).__name__})")
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        return _Unavailable("not a regular file")
    return fd, st


def _read_file(path: str, env: ProbeEnv) -> bytes | _Unavailable:
    """The bytes of a regular file, or ``_Unavailable`` -- a file that is
    gone included (02 §3a.10.2 rule 4). Path rules: :func:`_open_regular`.
    A file over :data:`READ_LIMIT` is unavailable rather than half-read."""
    opened = _open_regular(path, env)
    if isinstance(opened, _Unavailable):
        return opened
    fd, st = opened
    try:
        if st.st_size > READ_LIMIT:
            return _Unavailable("file larger than the read limit")
        chunks: list[bytes] = []
        total = 0
        while total <= READ_LIMIT:
            chunk = os.read(fd, min(65536, READ_LIMIT + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > READ_LIMIT:
            return _Unavailable("file larger than the read limit")
        return b"".join(chunks)
    except OSError as exc:
        return _Unavailable(f"cannot read the file ({type(exc).__name__})")
    finally:
        os.close(fd)


def _search_file(path: str, needle: bytes, env: ProbeEnv) -> str | _Unavailable:
    """``present``/``absent`` for a literal anywhere in a regular file of up
    to :data:`SEARCH_LIMIT` bytes, found by streaming it in
    :data:`SEARCH_CHUNK` pieces as bytes (never decoded, never held whole).
    Each piece is searched together with the last ``len(needle)`` bytes of
    the one before, so a literal that straddles a boundary is found. The
    answer is the same token :func:`_match_bytes` gives for a small file.
    Path rules: :func:`_open_regular`. A file over the bound, one that grows
    past it while read, or a search that outlives the probe's bound is
    ``unavailable``: never a partial answer."""
    opened = _open_regular(path, env)
    if isinstance(opened, _Unavailable):
        return opened
    fd, st = opened
    deadline = time.monotonic() + env.bounded_timeout() * 0.9
    try:
        if st.st_size > SEARCH_LIMIT:
            return _Unavailable("file larger than the search limit")
        if not needle:
            return PRESENT
        tail = b""
        total = 0
        while True:
            chunk = os.read(fd, SEARCH_CHUNK)
            if not chunk:
                return ABSENT
            total += len(chunk)
            if total > SEARCH_LIMIT:
                return _Unavailable("file larger than the search limit")
            window = tail + chunk
            if needle in window:
                return PRESENT
            tail = window[-len(needle):]
            if time.monotonic() > deadline:
                return _Unavailable("the search did not finish within the probe's time bound")
    except OSError as exc:
        return _Unavailable(f"cannot read the file ({type(exc).__name__})")
    finally:
        os.close(fd)


def _match_bytes(data: bytes, probe: Mapping) -> str:
    """``present``/``absent`` for ``contains``/``line``; for ``lines``, a
    hash of that line range (or ``out-of-range``). Never the text."""
    if "contains" in probe:
        return PRESENT if str(probe["contains"]).encode("utf-8") in data else ABSENT
    lines = [ln[:-1] if ln.endswith(b"\r") else ln for ln in data.split(b"\n")]
    if "line" in probe:
        wanted = str(probe["line"]).strip().encode("utf-8")
        return PRESENT if any(ln.strip() == wanted for ln in lines) else ABSENT
    span = _line_span(probe["lines"])
    assert span is not None  # validated
    first, last = span
    if data.endswith(b"\n"):
        lines = lines[:-1]
    if last > len(lines):
        return OUT_OF_RANGE
    digest = hashlib.sha256(b"\n".join(lines[first - 1:last])).hexdigest()
    return "sha256:" + digest[:VALUE_SHA_CHARS]


def _probe_path(probe: Mapping, env: ProbeEnv) -> str | _Unavailable:
    """Type and link target of a path, or ``missing``. Every directory on
    the way is resolved first and the result checked against the
    credential rules, so ``~/link/config`` with ``link`` pointing into
    ``~/.ssh`` is refused rather than reporting whether that file exists.
    The last component itself is not followed: a symlink is reported as
    one. Windows: :func:`_windows_local_problem` judges the folder first."""
    raw = str(probe["path"])
    if os.name == "nt":
        remote = _windows_local_problem(os.path.dirname(_expand(raw, env.home)))
        if remote is not None:
            return _Unavailable(f"refused: {remote}")
    home = _home_problem(raw, env)
    if home is not None:
        return home
    parent, name = os.path.split(_expand(raw, env.home))
    trap = _automount_ahead(_expand(raw, env.home), env, enters=False)
    if trap is not None:
        return trap
    try:
        target = os.path.join(os.path.realpath(parent), name)
    except (OSError, ValueError) as exc:
        return _Unavailable(f"cannot resolve the path ({type(exc).__name__})")
    refused = _resolved_problem(target, reads_content=False, env=env)
    if refused is not None:
        return refused
    try:
        st = os.lstat(target)
    except (FileNotFoundError, NotADirectoryError):
        # A gone path is the value `missing` only while its filesystem is
        # mounted: an absent disk must not read as a deletion.
        absent = _absent_mount(target, env)
        return absent if absent is not None else MISSING
    except OSError as exc:
        return _Unavailable(f"cannot stat the path ({type(exc).__name__})")
    if os.name == "nt" and not stat.S_ISLNK(st.st_mode):
        # lstat reports a junction as a folder: a name-surrogate link is
        # reported as a link here too, never as the folder it points at.
        try:
            linked = fsops.is_link(Path(target))
        except OSError as exc:
            return _Unavailable(f"cannot inspect the path ({type(exc).__name__})")
        if linked:
            try:
                return "symlink:" + os.readlink(target)
            except OSError:
                return "link"
    if stat.S_ISLNK(st.st_mode):
        try:
            return "symlink:" + os.readlink(target)
        except OSError as exc:
            return _Unavailable(f"cannot read the link ({type(exc).__name__})")
    if stat.S_ISREG(st.st_mode):
        return "file"
    if stat.S_ISDIR(st.st_mode):
        return "dir"
    return "other"


def _probe_file_match(probe: Mapping, env: ProbeEnv) -> str | _Unavailable:
    if "contains" in probe:
        # A literal anywhere is searched as a stream, so a large file (the
        # installed `claude` program) can be asked about; `line` and
        # `lines` need the text split and stay at READ_LIMIT.
        return _search_file(str(probe["path"]), str(probe["contains"]).encode("utf-8"), env)
    data = _read_file(str(probe["path"]), env)
    if isinstance(data, _Unavailable):
        return data
    return _match_bytes(data, probe)


def _walk_key(doc: Any, key: list[str | int]) -> tuple[bool, Any]:
    node = doc
    for part in key:
        if isinstance(node, Mapping):
            name = str(part)
            if name not in node:
                return False, None
            node = node[name]
        elif isinstance(node, list) and not isinstance(node, str):
            try:
                index = int(part)
            except (TypeError, ValueError):
                return False, None
            if not 0 <= index < len(node):
                return False, None
            node = node[index]
        else:
            return False, None
    return True, node


def _answer_key(kind: str, text: str, key: list[str | int]) -> str | _Unavailable:
    """Parse *text* and answer the value at *key*. Only a single value may be
    shown: a section or a list carries names and values the key's own check
    never saw (``db`` holds what ``db.pass`` is refused for), so it is
    :class:`_Unshown`. So is a value whose neighbours, at any level above it,
    name a secret: an earlier list item (``["--pin", "4711"]``) or a value
    beside it (``{"name": "SMTP_PASS", "value": {"raw": "4711"}}``). So is the
    list item after a login option, and ``name:value`` under a login key."""
    try:
        if kind == "json-key":
            doc = json.loads(text)
        elif kind == "toml-key":
            doc = tomllib.loads(text)
        else:
            from ruamel.yaml import YAML  # the safe loader: no tags, no objects

            doc = YAML(typ="safe", pure=True).load(text)
    except RecursionError:
        return _Unavailable("the file nests too deeply to parse")
    except MemoryError:
        return _Unavailable("the file needs too much memory to parse")
    except Exception as exc:  # noqa: BLE001 -- any parse failure is the same answer
        return _Unavailable(f"the file does not parse ({type(exc).__name__})")
    found, node = _walk_key(doc, key)
    if not found:
        return MISSING_KEY
    try:
        value = _canonical(node)
    except (_Budget, RecursionError):
        return _Unavailable("the value is too large to compare")
    if isinstance(node, (Mapping, list, tuple)) and node:
        return _Unshown(value)
    for depth in range(len(key)):
        _, holder = _walk_key(doc, key[:depth])
        _, inside = _walk_key(doc, key[:depth + 1])
        if isinstance(holder, list):
            beside = holder[:int(key[depth])]
            if beside and beside[-1] in _LOGIN_FLAGS:
                return _Unshown(value)
        else:
            beside = [other for other in holder.values() if other is not inside]
        if any(isinstance(other, str) and _secret_key_word(other) is not None for other in beside):
            return _Unshown(value)
    if isinstance(node, str) and re.fullmatch(r"[^\s:]+:\S+", node) and any(
        word.lower() in ("login", "user", "username", "account") for word in _KEY_WORD_RE.findall(str(key[-1]))
    ):
        return _Unshown(value)
    return value


#: What a parsing process may use. An ordinary file at :data:`READ_LIMIT`
#: takes about 2 s and well under half of this.
_PARSE_MEMORY = 1024 * 1024 * 1024
_PARSE_CODE = "import sys; sys.path.insert(0, sys.argv[1]); from self_learn import premises; premises._parse_child()"


def _parse_child() -> None:
    """The second process of :func:`_parse_apart`: one JSON question on
    stdin, one JSON answer on stdout, no file opened."""
    if sys.platform != "win32":
        import resource

        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = _PARSE_MEMORY if hard == resource.RLIM_INFINITY else min(_PARSE_MEMORY, hard)
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    asked = json.loads(sys.stdin.buffer.read())
    answer = _answer_key(asked["kind"], asked["text"], asked["key"])
    if isinstance(answer, _Unavailable):
        out = {"unavailable": answer.reason}
    else:
        out = {"value": str(answer), "shown": not isinstance(answer, _Unshown)}
    sys.stdout.write(json.dumps(out))


def _parse_apart(kind: str, text: str, key: list[str | int], path: str, env: ProbeEnv) -> str | _Unavailable:
    """:func:`_answer_key` in a process that is killed at the probe's bound.
    Both parsers can be made to work, or allocate, without end by a small
    file (YAML merge keys that double at every step; one long dotted TOML
    key), and in this process nothing could stop them."""
    argv = [sys.executable, "-I", "-c", _PARSE_CODE, str(Path(__file__).resolve().parents[1])]
    bound = env.bounded_timeout() * 0.9
    if env.gave_up("parse " + path):
        return _Unavailable("this file was not parsed in time earlier; not trying it again")
    try:
        done = procs.run_bounded(
            argv, timeout=bound, cwd=None if os.name == "nt" else "/", env=None if os.name == "nt" else _child_env(env),
            input=json.dumps({"kind": kind, "text": text, "key": key}).encode("ascii"), binary=True,
        )
        env.answered("parse " + path)
        answer = json.loads(done.stdout) if done.returncode == 0 else {"unavailable": "the file could not be parsed (its parser stopped)"}
    except subprocess.TimeoutExpired:
        env.timed_out("parse " + path)
        return _Unavailable(f"the file was not parsed within {bound:g} s")
    except (OSError, ValueError) as exc:
        return _Unavailable(f"the file's parser could not run ({type(exc).__name__})")
    if "unavailable" in answer:
        return _Unavailable(str(answer["unavailable"]))
    return str(answer["value"]) if answer["shown"] else _Unshown(answer["value"])


def _probe_key(probe: Mapping, env: ProbeEnv) -> str | _Unavailable:
    data = _read_file(str(probe["path"]), env)
    if isinstance(data, _Unavailable):
        return data
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return _Unavailable("the file is not UTF-8 text")
    key = _key_parts(probe["key"])
    assert key is not None  # validated
    if probe["kind"] == "json-key":
        return _answer_key("json-key", text, key)
    return _parse_apart(str(probe["kind"]), text, key, str(probe["path"]), env)


def _systemd_step(argv: list[str], env: ProbeEnv, deadline: float) -> CommandResult | _Unavailable:
    result = _run_command(argv, env, timeout=deadline - time.monotonic())
    if isinstance(result, str):
        return _Unavailable(result)
    if result.returncode != 0:
        return _Unavailable(f"systemctl exited {result.returncode}")
    return result


def _probe_systemd(probe: Mapping, env: ProbeEnv) -> str | _Unavailable:
    """A unit property's value. ``systemctl show`` prints an empty value
    and exits 0 for a unit it does not know, so the unit's ``LoadState``
    is read first (same command shape, same probe bound): a unit that is
    ``not-found`` is ``unavailable`` (02 §3a.10.2 rule 4, "unit unknown"),
    never an empty value that could read as a moved premise. A probe that
    asks for ``LoadState`` itself gets ``not-found`` as its value."""
    deadline = time.monotonic() + env.bounded_timeout()
    scope, unit, prop = str(probe["scope"]), str(probe["unit"]), str(probe["property"])
    if prop != "LoadState":
        loaded = _systemd_step(_systemctl_argv(scope, unit, "LoadState"), env, deadline)
        if isinstance(loaded, _Unavailable):
            return loaded
        if loaded.stdout.decode("utf-8", errors="replace").strip() == "not-found":
            return _Unavailable("the unit is not known to systemd")
    result = _systemd_step(_systemctl_argv(scope, unit, prop), env, deadline)
    if isinstance(result, _Unavailable):
        return result
    return result.stdout.decode("utf-8", errors="replace")


def _probe_package(probe: Mapping, env: ProbeEnv) -> str | _Unavailable:
    name = str(probe["name"])
    result = _run_command(_pacman_argv(name), env)
    if isinstance(result, str):
        return _Unavailable(result)
    out = result.stdout.decode("utf-8", errors="replace").strip()
    err = result.stderr.decode("utf-8", errors="replace")
    if result.returncode == 1 and "was not found" in err:
        return NOT_INSTALLED
    if result.returncode != 0:
        return _Unavailable(f"pacman exited {result.returncode}")
    fields = out.split()
    if len(fields) != 2 or fields[0] != name:
        return _Unavailable("pacman printed something other than '<name> <version>'")
    return fields[1]


def _probe_which(probe: Mapping, env: ProbeEnv) -> str | _Unavailable:
    name = str(probe["name"])
    if os.name == "nt":
        return _windows_which(name, env)
    entries = env.path_env.split(os.pathsep)
    # The program's own path too: it may be a link out of its folder.
    trapped = {entry: trap for entry in entries if (trap := _automount_ahead(os.path.join(entry, name), env, enters=True)) is not None}
    found = shutil.which(name, path=os.pathsep.join(entry for entry in entries if entry not in trapped))
    if found:
        return found
    # `not-found` is a value only when every PATH directory could be looked
    # in: one on a filesystem that is not mounted may hold the program.
    for entry in entries:
        absent = trapped.get(entry) or (_absent_mount(entry, env) if entry.startswith("/") else None)
        if absent is not None:
            return _Unavailable(
                f"{name} is not on the PATH, and the PATH directory {entry} cannot be "
                f"looked in: {absent.reason}",
                cause=absent.cause, mount=absent.mount,
            )
    return NOT_FOUND


def _git_step(argv: list[str], env: ProbeEnv, deadline: float) -> CommandResult | _Unavailable:
    """One git command of a ``git-file`` probe, with what is left of the
    probe's bound."""
    result = _run_command(argv, env, timeout=deadline - time.monotonic())
    if isinstance(result, str):
        return _Unavailable(result)
    return result


def _probe_git_file(probe: Mapping, env: ProbeEnv) -> str | _Unavailable:
    """A file as committed at ``HEAD``, in three bounded commands that
    share one probe bound: ``rev-parse`` names the object, ``cat-file -s``
    sizes it, and only an object within :data:`READ_LIMIT` is read
    (``cat-file blob`` by the same id). A path that is not in ``HEAD`` is
    ``unavailable`` (02 §3a.10.2 rule 4), like a file that is gone.
    Windows: :func:`_premises_windows.probe_git_file`."""
    if os.name == "nt":
        from . import _premises_windows

        return _premises_windows.probe_git_file(probe, env)
    deadline = time.monotonic() + env.bounded_timeout()
    raw_repo = str(probe["repo"])
    home = _home_problem(raw_repo, env)
    if home is not None:
        return home
    trap = _automount_ahead(_expand(raw_repo, env.home), env, enters=True)
    if trap is not None:
        return trap
    try:
        real_repo = os.path.realpath(_expand(raw_repo, env.home))
    except (OSError, ValueError) as exc:
        return _Unavailable(f"cannot resolve the repository path ({type(exc).__name__})")
    problem = credential_path_problem(real_repo, reads_content=True)
    if problem is not None:
        return _Unavailable(f"the repository resolves to a refused location: {problem}")
    denied = _denied_problem(real_repo, env)
    if denied is not None:
        return denied
    if not os.path.isdir(real_repo):
        absent = _absent_mount(real_repo, env) if not os.path.lexists(real_repo) else None
        return absent if absent is not None else _Unavailable("the repository path is not a directory")
    resolved = _git_step(_git_resolve_argv(real_repo, str(probe["path"])), env, deadline)
    if isinstance(resolved, _Unavailable):
        return resolved
    if resolved.returncode == 1:
        return _Unavailable("the file is not in HEAD")
    if resolved.returncode != 0:
        return _Unavailable(f"git rev-parse exited {resolved.returncode}")
    oid = resolved.stdout.decode("ascii", errors="replace").strip()
    if not _OID_RE.match(oid):
        return _Unavailable("git rev-parse printed something other than an object id")
    sized = _git_step(_git_size_argv(real_repo, oid), env, deadline)
    if isinstance(sized, _Unavailable):
        return sized
    if sized.returncode != 0:
        return _Unavailable(f"git cat-file -s exited {sized.returncode}")
    size = sized.stdout.decode("ascii", errors="replace").strip()
    if not size.isdigit():
        return _Unavailable("git cat-file -s printed something other than a size")
    if int(size) > READ_LIMIT:
        return _Unavailable("file larger than the read limit")
    blob = _git_step(_git_blob_argv(real_repo, oid), env, deadline)
    if isinstance(blob, _Unavailable):
        return blob
    if blob.returncode != 0:
        # A directory at that path names a tree, which is not a blob.
        return _Unavailable(f"git cat-file blob exited {blob.returncode} (not a file?)")
    if len(blob.stdout) > READ_LIMIT:
        return _Unavailable("file larger than the read limit")
    return _match_bytes(blob.stdout, probe)


#: Why a ledger reference that is not there is `unavailable`, not a value
#: (integration 2026-10-31, the u1 gate's MINOR): lessons are never
#: deleted and statements are append-only, so an id that cannot be found
#: almost always means the probe read the wrong ledger (a wrong or missing
#: home). As a value it would move every ledger premise at once (the
#: lrn-6d21607e class design D3 rules out for files).
_LEDGER_REF_GONE = "{ref} is not in this ledger (lessons and statements are never deleted)"


def _probe_ledger(probe: Mapping, env: ProbeEnv) -> str | _Unavailable:
    if env.ledger_home is None or not Path(env.ledger_home).is_dir():
        return _Unavailable("no ledger to read")
    ref = _ledger_ref(probe.get("ref"))
    assert ref is not None  # validated
    target, part = ref
    if _STMT_ID_RE.match(target):
        from . import statements

        try:
            rows = statements.list_statements(env.ledger_home)
        except (OSError, ValueError) as exc:
            return _Unavailable(f"cannot read the statements ({type(exc).__name__})")
        if not any(isinstance(r, Mapping) and r.get("id") == target for r in rows):
            return _Unavailable(_LEDGER_REF_GONE.format(ref=target))
        amended = sorted(
            str(r.get("id")) for r in rows if isinstance(r, Mapping) and r.get("amends") == target
        )
        return "amended-by:" + ",".join(amended) if amended else "current"
    from . import ledger_ops
    from .records import Record, RecordError

    try:
        path = ledger_ops.find_record_path(env.ledger_home, target)
    except ledger_ops.RecordNotFound:
        return _Unavailable(_LEDGER_REF_GONE.format(ref=target))
    except (ledger_ops.LedgerOpsError, OSError) as exc:
        return _Unavailable(f"cannot find the lesson ({type(exc).__name__})")
    try:
        record = Record.from_path(path)
    except (RecordError, OSError, UnicodeDecodeError) as exc:
        return _Unavailable(f"cannot read the lesson ({type(exc).__name__})")
    if part == "follow_up":
        if record.follow_up is not None:
            return "open"
        done = record.follow_up_done
        if done is not None:
            return f"done:{plain_value(done.get('done_at'))}"
        return "none"
    if record.status == "superseded":
        return f"superseded:{record.superseded_by}"
    return str(record.status)


_EXECUTORS: dict[str, Callable[[Mapping, ProbeEnv], str | _Unavailable]] = {
    "path": _probe_path,
    "file-match": _probe_file_match,
    "json-key": _probe_key,
    "yaml-key": _probe_key,
    "toml-key": _probe_key,
    "systemd-show": _probe_systemd,
    "package": _probe_package,
    "which": _probe_which,
    "git-file": _probe_git_file,
    "ledger": _probe_ledger,
}

#: The kinds that touch the filesystem in this process (``git-file``
#: resolves its repository here before its bounded commands). They run on
#: a worker thread with the probe's bound (:func:`_call_bounded`); the
#: command-only kinds are bounded by :func:`procs.run_bounded` alone.
_IN_PROCESS_KINDS = frozenset(
    {"path", "file-match", "json-key", "yaml-key", "toml-key", "which", "git-file", "ledger"}
)
_blocked_lock = threading.Lock()
#: Worker threads that outlived their bound. Pruned of finished threads
#: on every call; never more than :data:`MAX_BLOCKED_PROBES` alive.
_blocked_threads: list[threading.Thread] = []


class _Outcome:
    """What a worker thread hands back: the executor's answer or its
    exception, and an event set when either is in place."""

    __slots__ = ("value", "error", "done")

    def __init__(self) -> None:
        self.value: str | _Unavailable | None = None
        self.error: Exception | None = None
        self.done = threading.Event()


def _run_outcome(
    executor: Callable[[Mapping, ProbeEnv], str | _Unavailable],
    probe: Mapping,
    env: ProbeEnv,
    outcome: _Outcome,
) -> None:
    try:
        outcome.value = executor(probe, env)
    except Exception as exc:  # noqa: BLE001 -- handed back to the caller
        outcome.error = exc
    finally:
        outcome.done.set()


def blocked_probe_count() -> int:
    """Worker threads still stuck past their bound (for doctor rows and
    tests). Finished threads are dropped first."""
    with _blocked_lock:
        _blocked_threads[:] = [t for t in _blocked_threads if t.is_alive()]
        return len(_blocked_threads)


def _call_bounded(
    executor: Callable[[Mapping, ProbeEnv], str | _Unavailable],
    probe: Mapping,
    env: ProbeEnv,
) -> str | _Unavailable:
    """Run *executor* on a daemon worker thread and wait at most the
    probe's bound (02 §3a.10.2 rule 2: a probe that blocks fails, it never
    hangs the sweep). A system call blocked on a stale NFS mount, an
    unreachable automount or a hung FUSE daemon cannot be interrupted, so
    a thread that does not answer in time is left behind (a daemon thread
    never holds the process open at exit) and counted; at
    :data:`MAX_BLOCKED_PROBES` such threads, no new one is started and the
    probe is ``unavailable`` at once. An exception in the executor is
    raised here, in the caller."""
    timeout = env.bounded_timeout()
    with _blocked_lock:
        _blocked_threads[:] = [t for t in _blocked_threads if t.is_alive()]
        if len(_blocked_threads) >= MAX_BLOCKED_PROBES:
            return _Unavailable(
                f"{len(_blocked_threads)} earlier probes are still blocked on the "
                "filesystem; not starting another"
            )
    outcome = _Outcome()
    worker = threading.Thread(
        target=_run_outcome, args=(executor, probe, env, outcome),
        name="self-learn-premise-probe", daemon=True,
    )
    worker.start()
    if not outcome.done.wait(timeout):
        with _blocked_lock:
            _blocked_threads.append(worker)
        return _Unavailable(f"timed out after {timeout:g} s (the filesystem did not answer)")
    if outcome.error is not None:
        raise outcome.error
    if outcome.value is None:
        return _Unavailable("probe failed (no answer)")
    return outcome.value


# ------------------------------------------------------------ observations


@dataclass(frozen=True)
class Observation:
    """One probe run, as it may be kept: a value hash and a short display
    string, never the value's text. ``state`` is :data:`OBS_OK` or
    :data:`OBS_UNAVAILABLE`; ``claim`` is the premise's ``holds_if``
    judged against the value (:data:`CLAIM_UNJUDGED` with no
    ``holds_if``, or when unavailable); ``reason`` says why a probe was
    unavailable. ``cause`` names a kind of unavailability the readers treat
    apart (:data:`CAUSE_MOUNT_ABSENT`, :data:`CAUSE_MOUNT_UNKNOWN`; ``""``
    otherwise) and ``mount`` the mount point it is about."""

    state: str
    value_sha: str | None
    shown: str
    claim: str
    reason: str
    observed_at: str
    cause: str = ""
    mount: str = ""

    def as_dict(self) -> dict:
        return {
            "state": self.state,
            "value_sha": self.value_sha,
            "shown": self.shown,
            "claim": self.claim,
            "reason": self.reason,
            "observed_at": self.observed_at,
            "cause": self.cause,
            "mount": self.mount,
        }


def unavailable_observation(
    reason: str, *, observed_at: str | None = None, cause: str = "", mount: str = ""
) -> Observation:
    """An observation that could not be made (U8's ``unmeasurable`` too)."""
    return Observation(
        state=OBS_UNAVAILABLE, value_sha=None, shown="", claim=CLAIM_UNJUDGED,
        reason=reason or "unavailable", observed_at=observed_at or chrono.now_iso(),
        cause=cause, mount=mount,
    )


def _judge(premise: Mapping | None, value: str) -> str:
    """The claim judged against *value* alone. ``changed`` premises (the
    default) cannot be judged without a baseline: unjudged here, judged by
    :func:`verdict`."""
    if premise is None:
        return CLAIM_UNJUDGED
    holds_if = premise.get("holds_if")
    match = premise.get("match")
    if holds_if in (None, HOLDS_IF_DEFAULT) or not isinstance(match, str):
        return CLAIM_UNJUDGED
    if holds_if == "present":
        ok = match in value
    elif holds_if == "absent":
        ok = match not in value
    elif holds_if == "equals":
        ok = value == match
    elif holds_if == "version":
        ok = _version_holds(value, match)
    else:
        return CLAIM_UNJUDGED
    return CLAIM_HOLDS if ok else CLAIM_CONTRADICTED


def observation_from_value(
    value: str, *, premise: Mapping | None = None, observed_at: str | None = None
) -> Observation:
    """An :data:`OBS_OK` observation of *value* (normalized here). The
    value itself is dropped once hashed; only a scan-clean short display
    string survives, and none for a value marked :class:`_Unshown`. U8
    builds its placement observations with this."""
    norm = normalize_value(value)
    return Observation(
        state=OBS_OK, value_sha=value_sha(norm), shown="" if isinstance(value, _Unshown) else _shown(norm),
        claim=_judge(premise, norm), reason="", observed_at=observed_at or chrono.now_iso(),
    )


def run_probe(probe: Mapping, env: ProbeEnv, *, premise: Mapping | None = None) -> Observation:
    """Validate *probe* with the full policy (raising :class:`PremiseError`
    when it is not a catalog probe, or is one the current policy refuses),
    run it within :data:`PROBE_TIMEOUT`, and return the observation. Every
    failure to observe -- timeout, missing program, unreadable or missing
    file, a refused argv -- is an ``unavailable`` observation, never an
    exception.

    A probe of the other system (:func:`_platform_reason`) is decided
    first: only its structure is checked, never this system's location
    policy (it was judged by its own system's policy when written), and it
    answers ``unavailable`` with cause ``platform`` before anything runs."""
    if (foreign := _platform_reason(probe)) is not None:
        validate_probe(probe, policy=False)
        return unavailable_observation(foreign, observed_at=env.now(), cause=CAUSE_PLATFORM)
    validate_probe(probe)
    at = env.now()
    kind = str(probe["kind"])
    executor = _EXECUTORS[kind]
    try:
        if kind in _IN_PROCESS_KINDS:
            raw = _call_bounded(executor, probe, env)
        else:
            raw = executor(probe, env)
    except ProbeRefused as exc:
        return unavailable_observation(f"refused: {exc}", observed_at=at)
    except Exception as exc:  # noqa: BLE001 -- a probe never takes a sweep down
        return unavailable_observation(f"probe failed ({type(exc).__name__})", observed_at=at)
    if isinstance(raw, _Unavailable):
        return unavailable_observation(raw.reason, observed_at=at, cause=raw.cause, mount=raw.mount)
    return observation_from_value(raw, premise=premise, observed_at=at)


def observe(premise: Mapping, env: ProbeEnv) -> Observation | None:
    """The observation for one premise, or ``None`` for a premise with no
    probe. Total: never raises; a malformed probe is ``unavailable``."""
    probe = premise.get("probe") if isinstance(premise, Mapping) else None
    if probe is None:
        return None
    if isinstance(probe, Mapping) and probe.get("kind") in ("file-match", "git-file"):
        holds_if = premise.get("holds_if")
        effective = HOLDS_IF_DEFAULT if holds_if is None else holds_if
        problem = _file_match_problem(
            str(premise.get("id")), probe, str(effective), premise.get("match")
        )
        if problem is not None:
            # A record written before the rule: never judge it (a dead check).
            return unavailable_observation(f"invalid premise: {problem}", observed_at=env.now())
    try:
        return run_probe(probe, env, premise=premise)
    except PremiseError as exc:
        return unavailable_observation(f"invalid probe: {exc}", observed_at=env.now())


def verdict(premise: Mapping, observation: Observation | None) -> str:
    """Judge one premise by one observation (02 §3a.10.4 as drafted):

    - no probe -> ``no-probe``;
    - the probe could not observe -> ``unavailable`` -- NEVER ``holds``
      and never ``moved`` (fail-closed: a broken probe is neither a
      confirmation nor a trigger);
    - no baseline recorded yet -> ``no-baseline``;
    - ``holds_if: changed`` (the default): ``moved`` when the value's hash
      differs from the baseline's, else ``holds``;
    - any other ``holds_if``: ``moved`` when the claim is contradicted by
      the value (including a baseline recorded as ``contradicts-claim``,
      which therefore counts from the next sweep), else ``holds``.

    The input that a ``moved`` premise becomes is versioned by its value
    hash (U3/U4), so a decided state is not offered again. Stability across
    two sweeps (D7.2) is the sweep's job (U2), not this single comparison's."""
    if premise.get("probe") is None:
        return VERDICT_NO_PROBE
    if observation is None or observation.state != OBS_OK or not observation.value_sha:
        return VERDICT_UNAVAILABLE
    baseline = premise.get("baseline")
    if not isinstance(baseline, Mapping) or not baseline.get("value_sha"):
        return VERDICT_NO_BASELINE
    if premise.get("holds_if") in (None, HOLDS_IF_DEFAULT):
        if observation.value_sha != baseline.get("value_sha"):
            return VERDICT_MOVED
        return VERDICT_HOLDS
    if observation.claim == CLAIM_CONTRADICTED:
        return VERDICT_MOVED
    if observation.claim == CLAIM_HOLDS:
        return VERDICT_HOLDS
    # An observation made without this premise (no claim judged): read the
    # value hash instead of guessing a judgment.
    return VERDICT_MOVED if observation.value_sha != baseline.get("value_sha") else VERDICT_HOLDS


def make_baseline(observation: Observation) -> dict:
    """The ``baseline`` mapping to record from an observation. An
    unavailable observation has nothing to record and is refused: a
    baseline is a value seen, never a guess."""
    if observation.state != OBS_OK or not observation.value_sha:
        raise PremiseError(
            f"cannot record a baseline from an unavailable observation ({observation.reason})"
        )
    state = "contradicts-claim" if observation.claim == CLAIM_CONTRADICTED else "holds"
    out: dict = {"state": state, "value_sha": observation.value_sha}
    if observation.shown:
        out["shown"] = observation.shown
    out["observed_at"] = observation.observed_at
    return out


@dataclass(frozen=True)
class PremiseCheck:
    """One premise of one lesson, checked now: what ``premises check``
    (U2) prints and the sweep (U2) compares across days."""

    record_id: str
    premise_id: str
    claim: str
    verdict: str
    observation: Observation | None
    baseline: dict | None
    on_change: str

    def as_dict(self) -> dict:
        return {
            "record_id": self.record_id,
            "premise_id": self.premise_id,
            "claim": self.claim,
            "verdict": self.verdict,
            "observation": self.observation.as_dict() if self.observation else None,
            "baseline": self.baseline,
            "on_change": self.on_change,
        }


def check_record(record: Any, env: ProbeEnv) -> list[PremiseCheck]:
    """Run every probe of one record's premises (its ``premises``
    property) and judge each against its baseline. Read-only; never
    raises for a probe's sake."""
    out: list[PremiseCheck] = []
    for premise in record.premises or []:
        observation = observe(premise, env)
        baseline = premise.get("baseline")
        out.append(
            PremiseCheck(
                record_id=str(record.id),
                premise_id=str(premise.get("id")),
                claim=str(premise.get("claim")),
                verdict=verdict(premise, observation),
                observation=observation,
                baseline=dict(baseline) if isinstance(baseline, Mapping) else None,
                on_change=str(premise.get("on_change") or "re-decide"),
            )
        )
    return out
