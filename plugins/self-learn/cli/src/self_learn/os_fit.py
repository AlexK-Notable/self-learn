"""What is inactive on this machine because of the operating system
(S-203), or because a guard was switched off or belongs to another machine
(W-453).

A ledger can be shared between a Linux and a Windows machine. Each side
treats what belongs to the other side as "inactive on this machine", with the
reason, never as a failure, a warning about breakage, or a repair to make
here. This module is the one place that decides it and the one list of it:

- a **guard** (a hook-routed lesson) whose activation history shows it was
  activated on the other system and never activated or deactivated on this
  one; the ledger can tell only for entries written since this change, which
  record the system (``platform``) beside each ``hook-activated`` and
  ``hook-deactivated`` entry. An older entry carries no system, so a guard
  with one keeps the verdict it had before (the ledger cannot tell "belongs
  to the other machine" from "switched off here");
- a guard activated on another machine of this system and never here (told
  by the ``installation`` each entry records since W-453), and a guard that
  was switched off (:func:`guard_history_reason`);
- a guard whose skills root in ``hosts.yaml`` is a path spelled for the other
  system (a registry written there): its script cannot be found here;
- any other placed lesson (SKILL.md, CLAUDE.md, a new skill, a reference)
  whose host is a path spelled for the other system: the skills root for a
  skill bucket, the recorded path for a project bucket (kind ``other``);
- on Windows, a guard whose rule the Windows evaluator cannot build (S-193's
  "inactive on this machine"): Windows runs a guard only through its rule;
- a **premise probe** this system cannot run (``premises.platform_label``,
  S-178/S-186/S-200: cause ``platform``);
- an active **skill script** where helpers cannot run at all: Windows, macOS
  (S-261, :func:`helper_platform_problem`).

A guard this machine activated whose registration is gone, or one routed and
never activated anywhere, is not listed: it should act here and does not, so
it stays unreachable.

Read-only; nothing here raises for a record it cannot read (it is skipped).
"""

from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

#: The history payload key recording which system wrote a hook-activated /
#: hook-deactivated entry; its values are :func:`this_platform`'s.
PLATFORM_KEY = "platform"
#: Beside it, the machine's name when it wrote the entry
#: (``telemetry.actor()``), for a person to read. A name can change.
MACHINE_KEY = "machine"
#: And what tells one machine from another: :func:`this_installation`.
INSTALLATION_KEY = "installation"

#: Where Linux keeps the identifier it gives each installation (machine-id(5)).
MACHINE_ID_FILES = ("/etc/machine-id", "/var/lib/dbus/machine-id")

KIND_GUARD = "guard"
KIND_PREMISE = "premise probe"
KIND_SCRIPT = "skill script"
KIND_OTHER = "other"

_HOOK_EVENTS = ("hook-activated", "hook-deactivated")


@dataclass(frozen=True)
class InactiveItem:
    id: str  # a lesson id, ``<lesson>/<premise>``, or ``<skill>/<script>``
    kind: str  # KIND_GUARD | KIND_PREMISE | KIND_SCRIPT | KIND_OTHER
    reason: str

    def as_dict(self) -> dict:
        return asdict(self)


def this_platform() -> str:
    """``windows`` on Windows, ``linux`` everywhere else (the value a new
    activation entry records)."""
    return "windows" if os.name == "nt" else "linux"


def system_name(platform: str | None = None) -> str:
    """The person's name for a platform value (default: this machine's)."""
    platform = this_platform() if platform is None else platform
    return "Windows" if platform == "windows" else "Linux"


def _system_machine_id() -> str:
    """The operating system's own identifier of this installation, or an
    empty string."""
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            ) as key:
                return str(winreg.QueryValueEx(key, "MachineGuid")[0]).strip()
        except OSError:
            return ""
    for path in MACHINE_ID_FILES:
        try:
            found = Path(path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if found:
            return found
    return ""


def _signature(machine: str, account: str) -> str:
    return hashlib.sha256(f"self-learn:{machine}:{account}".encode()).hexdigest()[:16]


def this_installation() -> str | None:
    """What tells this machine's hook entries from another's in a shared
    ledger: a digest of the system's own identifier and the account (the uid,
    or on Windows its SID), whose Claude settings hold the registrations. It
    outlives a new host name or a new ``ledger.actor``. A digest, because the
    ledger may be shared. ``None`` when either cannot be read (macOS has no
    such identifier): then no entry is known to be this machine's or
    another's, and nothing is excused on that ground."""
    found = _system_machine_id()
    if not found:
        return None
    from .primitives import fsops

    try:
        return _signature(found, fsops.current_account())
    except OSError:
        return None


def _family(platform: str) -> str:
    return "windows" if platform == "windows" else "posix"


def guard_other_system(record) -> str | None:
    """The other system's name when *record*'s activation history shows it
    activated there and nothing of it on this system: every
    ``hook-activated``/``hook-deactivated`` entry names its system, none
    names this one, and the latest names the other one and is an
    activation. ``None`` otherwise, including whenever an entry names no
    system (written before the system was recorded: the ledger cannot
    tell)."""
    entries = [h for h in (getattr(record, "history", None) or [])
               if isinstance(h, dict) and h.get("event") in _HOOK_EVENTS]
    if not entries:
        return None
    platforms = [h.get(PLATFORM_KEY) for h in entries]
    if not all(isinstance(p, str) and p for p in platforms):
        return None
    here = _family(this_platform())
    if any(_family(p) == here for p in platforms):  # type: ignore[arg-type]
        return None
    last = entries[-1]
    if last.get("event") != "hook-activated":
        return None
    return system_name(str(last[PLATFORM_KEY]))


def _known_here(entry: dict) -> bool:
    """Whether a hook-activated/-deactivated *entry* is certainly this
    machine's."""
    written = entry.get(INSTALLATION_KEY)
    return isinstance(written, str) and bool(written) and written == this_installation()


def _known_elsewhere(entry: dict) -> bool:
    """Whether *entry* is certainly another machine's or another account's:
    it names the other system, or another installation. An older entry, which
    says neither, is not known to be anyone's; nor is one that names this
    machine and no account."""
    platform, written = entry.get(PLATFORM_KEY), entry.get(INSTALLATION_KEY)
    if isinstance(platform, str) and platform and _family(platform) != _family(this_platform()):
        return True
    here = this_installation()
    if not isinstance(written, str) or not written or here is None:
        return False
    return written not in (here, _signature(_system_machine_id(), ""))


def guard_history_reason(record) -> str | None:
    """Why the guard of *record* has nothing registered here, when its own
    history shows that is as it should be (W-453), else ``None``: a guard
    this machine activated and lost must not pass for one it never had.

    An activation that may be this machine's -- any that is not known to be
    another's -- is answered only by a later deactivation KNOWN to be this
    machine's: a deactivation that does not say where it was written may be
    another machine switching its own copy off. (Such a guard is settled by
    running ``self-learn hook deactivate`` here again, which signs its
    entry.) With no such activation open, the guard is off here, or was only
    ever activated elsewhere. Also ``None`` when nobody ever activated it,
    and when it was placed again after being switched off."""
    history = [h for h in (getattr(record, "history", None) or []) if isinstance(h, dict)]
    entries = [h for h in history if h.get("event") in _HOOK_EVENTS]
    if not entries:
        return None
    off_here = None
    open_here = False
    for entry in entries:
        if entry["event"] == "hook-deactivated":
            if _known_here(entry):
                off_here, open_here = entry, False
        elif not _known_elsewhere(entry):
            open_here = True
    if open_here:
        return None
    last = off_here if off_here is not None else entries[-1]
    if last.get("event") == "hook-deactivated":
        after = history[history.index(last) + 1:]
        if any(h.get("event") in ("routing", "resolution") for h in after):
            return None
        return (f"switched off on {str(last.get('at'))[:10]}; "
                f"`self-learn hook activate {record.id}` turns it on")
    other = guard_other_system(record)
    if other is not None:
        return other_system_reason(other)
    return (f"activated on another machine ({last.get(MACHINE_KEY) or system_name(str(last.get(PLATFORM_KEY)))}); "
            "nothing of it is activated on this one")


def skills_root_other_system(home: Path) -> str | None:
    """The other system's name when ``hosts.yaml``'s skills root is a path
    spelled for it (a pure string test, as the shared-registry guard reads
    it); ``None`` otherwise or when the file cannot be read."""
    from .hosts import _yaml, hosts_path  # noqa: PLC2701

    path = hosts_path(home)
    if not path.is_file():
        return None
    try:
        data = _yaml().load(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 -- unreadable: load_hosts reports it
        return None
    if not isinstance(data, dict):
        return None
    value = data.get("skills_root")
    value = value.get("path") if isinstance(value, dict) else value
    return _other_system_of(value)


def _other_system_of(value: object) -> str | None:
    """The other system's name when *value* is a path spelled for it (the
    shared-registry guard's pure string test), else ``None``."""
    from .hosts import _other_platform_path  # noqa: PLC2701

    if isinstance(value, str) and value.strip() and _other_platform_path(value.strip()):
        return "Linux" if os.name == "nt" else "Windows"
    return None


def _bucket_recorded_path(bucket_dir: Path) -> object:
    """A project bucket's ``meta.yaml`` ``path`` as written (no platform
    filtering: ``ledger_ops.bucket_project_path`` drops a Unix path on
    Windows, which is exactly the case asked about here)."""
    from .hosts import _yaml  # noqa: PLC2701

    meta = Path(bucket_dir) / "meta.yaml"
    try:
        data = _yaml().load(meta.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 -- unreadable: decided as before
        return None
    return data.get("path") if isinstance(data, dict) else None


def lesson_host_reason(home: Path, bucket, record) -> str | None:
    """Why a placed lesson (any destination) cannot be placed or checked on
    this machine because the host it compiles into is a path spelled for the
    other system: the skills root for a skill bucket, the recorded path for
    a project bucket. ``None`` otherwise (its verdict is decided as before).
    Asked only once its target is already unresolvable or unreachable."""
    scope = getattr(bucket, "scope", None)
    if scope == "skill" and not (bucket.path / "meta.yaml").exists():
        other, where = skills_root_other_system(home), "the skills root in hosts.yaml"
    elif scope in ("project", "skill"):
        other, where = _other_system_of(_bucket_recorded_path(bucket.path)), "its project's recorded path"
    else:
        return None
    if other is None:
        return None
    return f"{where} is a path on {other}, so this machine cannot place or check it"


def inactive_text(reason: str) -> str:
    """The one wording every surface uses for an item of the list."""
    return f"inactive on this machine — {reason}"


def rule_unavailable_reason(reason: str) -> str:
    """Windows: a guard whose rule the evaluator cannot build."""
    return f"Windows runs a guard only through its rule, and this one has none: {reason}"


def other_system_reason(other: str) -> str:
    return (f"activated on {other} only; nothing of it is activated on this "
            f"machine ({system_name()})")


def skills_root_reason(root_system: str) -> str:
    return (f"the skills root in hosts.yaml is a path on {root_system}, so its "
            "script cannot be found here")


def guard_reason(home: Path, record, meta: dict, script_name: str | None) -> str | None:
    """Why the guard of hook-routed *record* is inactive on this machine
    and not broken, or ``None`` when it is not (its verdict is then decided
    as before). Callers ask only for a guard with nothing of it registered
    here."""
    told = guard_history_reason(record)
    if told is not None:
        return told
    root_system = skills_root_other_system(home)
    if root_system is not None:
        return skills_root_reason(root_system)
    if os.name == "nt" and script_name:
        from . import hook_activation

        examples = meta.get("examples") if isinstance(meta.get("examples"), dict) else None
        try:
            hook_activation.rule_for_record(record, meta, script_name, examples)
        except hook_activation.RuleUnavailable as exc:
            return rule_unavailable_reason(exc.reason)
        except Exception:  # noqa: BLE001 -- unknown: decided as before
            return None
    return None


def _guards(home: Path, reach_rows=None) -> list[InactiveItem]:
    """The guards :func:`reachability.reachability_rows` set aside as
    inactive here (the one predicate; it asks :func:`guard_reason` only for
    a guard with nothing of it registered on this machine). *reach_rows*: a
    walk the caller already made."""
    rows = reach_rows
    if rows is None:
        from .reachability import reachability_rows
        from .selfcheck import claude_runtime_dir

        rows = reachability_rows(home, claude_runtime_dir())
    return [InactiveItem(v.record_id, KIND_GUARD if v.destination == "hook" else KIND_OTHER, v.detail)
            for v in getattr(rows, "inactive", ())]


def _premise_probes(home: Path) -> list[InactiveItem]:
    from . import premises
    from .premise_sweep import _premise_by_id, routed_lessons  # noqa: PLC2701

    out: list[InactiveItem] = []
    placed, _unparseable = routed_lessons(home)
    for _bucket, record in placed:
        for pid, premise in _premise_by_id(record).items():
            label = premises.platform_label(premise.get("probe"))
            if label is not None:
                out.append(InactiveItem(
                    f"{record.id}/{pid}", KIND_PREMISE,
                    f"its probe cannot run on {system_name()} ({label})",
                ))
    return out


def helper_platform_problem() -> str | None:
    """Why no helper script can run on this kind of machine, or None.
    Here, not in ``script_box``: the `report` read asks it on every machine,
    and a read must not import the modules that review and run scripts."""
    if sys.platform == "win32":
        return ("helper scripts do not run on Windows: nothing here can keep a script off the network and away "
                "from your files. Follow the skill's written steps, or use self-learn inside WSL2")
    if sys.platform != "linux":
        return (f"helper scripts do not run on {'macOS' if sys.platform == 'darwin' else sys.platform}: self-learn "
                "can contain a script only on Linux. Follow the skill's written steps")
    return None


def _skill_scripts(home: Path) -> list[InactiveItem]:
    problem = helper_platform_problem()
    if problem is None or not (home / "skill-scripts.json").exists():
        return []
    from . import skill_scripts

    return [InactiveItem(f"{row['skill']}/{row['name']}", KIND_SCRIPT, problem)
            for row in skill_scripts.rows(home) if row.get("state") == "active"]


def helper_scripts_row(home: Path | str, *, run_one: bool = False) -> tuple[str, str]:
    """``(verdict, detail)``: whether helper scripts can run on this machine
    (S-261). `doctor` starts and writes nothing, so it only says what is
    plainly missing; with *run_one* (``--selftest``) one harmless script runs
    in the container. A machine that cannot is only a warning when a helper
    is in use."""
    from . import script_box, skill_scripts

    problem = script_box.check(home) if run_one else script_box.missing()
    if problem is None:
        return "PASS", ("a test script ran contained: no network, read-only files" if run_one else
                        "bubblewrap is installed; `self-learn --selftest` runs a test script in it")
    try:
        active = sum(row["state"] == "active" for row in skill_scripts.rows(home))
    except Exception:  # noqa: BLE001 -- an unreadable index is the integrity check's to report
        active = 0
    if not active:
        return "INFO", f"no helper script is in use, and none could run here: {problem}"
    return "WARN", f"{active} active helper script(s) refuse to run here: {problem}"


def doctor_rows(home: Path | str) -> list[tuple[str, str, str]]:
    """``(verdict, name, detail)`` rows ``self-learn doctor`` prints after
    the provider's (S-203): ``git-identity`` (PASS, or a WARN
    naming the cause and the two commands; never a FAIL: self-learn never
    sets an identity) and ``inactive-here`` (INFO, the count and the list;
    ``self-learn report --json``'s ``inactive_here`` carries it), and
    ``helper-scripts`` (:func:`helper_scripts_row`). Reads
    only; ``git var`` is the one process it starts."""
    from . import gitops

    home = Path(home)
    rows: list[tuple[str, str, str]] = []
    if not home.is_dir():
        rows.append(("SKIP", "git-identity", f"no ledger at {home}"))
    elif gitops.identity_missing(home):
        first, second = gitops.IDENTITY_COMMANDS
        rows.append(("WARN", "git-identity", (
            "Git has no name or email set, so no lesson can be committed to "
            f"the ledger; self-learn leaves that choice to you: `{first}` and "
            f"`{second}`, then `self-learn reconcile`")))
    else:
        rows.append(("PASS", "git-identity", "Git has a name and email for ledger commits"))
    if home.is_dir():
        verdict, detail = helper_scripts_row(home)
        rows.append((verdict, "helper-scripts", detail))
    try:
        items = inactive_here(home)
    except Exception as exc:  # noqa: BLE001 -- a list view never raises
        rows.append(("INFO", "inactive-here", f"could not be listed ({type(exc).__name__})"))
        return rows
    if not items:
        rows.append(("INFO", "inactive-here", f"nothing is inactive on this machine ({system_name()})"))
        return rows
    kinds = sorted({item.kind for item in items})
    rows.append(("INFO", "inactive-here", (
        f"{len(items)} inactive on this machine ({system_name()}) "
        f"({', '.join(kinds)}): "
        + "; ".join(f"{item.id}: {item.reason}" for item in items)
        + " -- never counted as broken; `self-learn report --json` lists them")))
    return rows


def inactive_here(home: Path | str, *, reach_rows=None) -> list[InactiveItem]:
    """THE list: lessons and guards inactive on this machine and not broken
    (module docstring), each with its kind and reason. Each part that cannot
    be read is left out rather than raising (a list view never fails).
    *reach_rows*: a :func:`reachability.reachability_rows` result the caller
    already has (``report`` passes its own, so the ledger is walked once)."""
    home = Path(home)
    if not home.is_dir():
        return []
    items: list[InactiveItem] = []
    parts = (lambda h: _guards(h, reach_rows), _premise_probes, _skill_scripts)
    for part in parts:
        try:
            items.extend(part(home))
        except Exception:  # noqa: BLE001 -- one unreadable part must not hide the rest
            continue
    return items


__all__ = [
    "InactiveItem", "MACHINE_KEY", "PLATFORM_KEY", "doctor_rows", "guard_history_reason", "guard_other_system", "guard_reason", "helper_scripts_row",
    "inactive_here",
    "inactive_text", "lesson_host_reason", "other_system_reason", "rule_unavailable_reason",
    "skills_root_reason",
    "skills_root_other_system", "system_name", "this_platform",
]
