"""S-66 / ``13-hosting-and-separation.md`` §7.4 — the owned hook-
activation path.

A routed hook record carries an APPROVED guard script
(``routing.hook.script``) and its host-side path
(``routing.hook.script_path``), but two manual steps used to stand
between that record and a live guard: symlink the script into the
user's Claude runtime directory, and add the printed snippet to
``settings.json`` by hand. This module is the one mechanism BOTH
callers now share to perform those steps in code — the human's
``self-learn hook activate``/``hook deactivate`` (``verbs.py``, always
all three steps, never gated) and the overseer's own runner (O-2b,
gated by ``config.hook_activation_enabled``) — this module knows
neither caller; it only knows ``claude_dir``, resolved the same way
``selfcheck.claude_runtime_dir`` already does (``SELF_LEARN_CLAUDE_DIR``
first), so a test run never touches the real ``~/.claude``. Every entry
point anchors ``claude_dir`` to an absolute path first (fold r2, item E
/ Astra 13's relative-override half — :func:`hook_compiler._absolute`'s
same no-symlink-resolution rule), so the placed symlink and the command
this module writes into ``settings.json`` always name the SAME
directory.

Three receipted steps, each independently observable:

1. **placed** — a symlink ``<claude_dir>/hooks/<script_name>`` →
   the host's approved script, created atomically; refuses if a
   *different* target (or a plain file) already occupies the name;
   idempotent if the same target already does. Re-verified immediately
   after a fresh placement — a placement that does not read back as
   ``"matches"`` is undone and raises, rather than being trusted blind.
2. **registered** — parses ``settings.json`` with the same rules
   :func:`selfcheck._registered_hook_commands` already applies; an
   unparseable file is a hard refusal that leaves it byte-identical
   — never silently treated as empty; inserts the exact snippet bytes
   :func:`hook_compiler.settings_snippet` renders into the right event
   array, idempotent by (matcher, command) both matching. Except for
   a single handler proven to be our previous registration on a tool
   change (:func:`_owned_previous`), a command
   already registered under a DIFFERENT matcher (or one with a missing
   or null matcher — fold r2, item D / Astra 6's second hole) is a
   refusal naming both, checked BEFORE the same-matcher idempotence
   check so a mixed-item settings file (this command registered under
   both the right matcher and a wrong one) is never silently accepted;
   keeps a timestamped backup, pruned to the last five, built from the
   same bytes used for the merge and rechecked before registration. An idempotent match's receipt shows the entry AS
   ACTUALLY REGISTERED (fold r2, item F / Astra 9's second half — a
   grouped item with a sibling command or an extra key like
   ``timeout`` reads back exactly, never the freshly rendered snippet
   this call would have proposed had nothing been there).
3. **activation-checked** / **doctor-checked** — replays the hook's own
   preview examples, read from the record's OWN persisted
   ``routing.hook.examples`` first (written at route time by
   ``verbs._prepare_hook_route``/``_prepare_one_motion_hook``), falling
   back to a still-present ``proposals/<id>.yaml`` sibling for the
   narrow case where one happens to exist; against the placed SYMLINK
   path, so a dangling or wrong-target link fails here rather than
   silently later. The step's OWN label distinguishes whether a replay
   actually ran (``activation-checked``, ``replay: "ran"``) from a
   record with NOTHING to replay (``doctor-checked``, ``replay:
   "skipped-no-examples"`` — fold r2, item G / Astra 8: the label
   itself, not only the detail text, must never read as though a
   replay happened when none did). Both paths verify the guard's approved
   bytes and registration. The receipt reports unrelated installation-wide
   failures as warnings. Claude Code's own reload is unobserved (FW-154).

Before step 1 ever places anything, the script at the ledger path is
byte-compared against the record's own approved bytes
(``routing.hook.script``) — the same check
:func:`selfcheck._check_hooks` performs, run here BEFORE the symlink
exists rather than only after: a hand-edited or recompiled-but-unrouted
script must never get linked into a live runtime directory, and the
refusal names this specifically so it is never confused with unrelated
``settings.json`` drift.

``register=False`` performs step 1 only and returns a receipt saying
activation is delegated but switched off — the overseer's own path
when ``overseer.hook_activation`` reads ``false`` (``config.py``); the
human path never passes it. The byte check above still runs on this
path too — a delegated placement is still a placement.

**Fold r2 — prepare-first, independent cleanups, residual receipts.**
:func:`activate`/:func:`deactivate` each split into two phases: Phase 1
computes everything decidable WITHOUT touching disk — the byte check,
the symlink's current classification, the matcher/idempotence/conflict
rules above, the merged settings bytes, the backup path, the exact
command string — and can refuse outright with zero raw writes behind
it. Phase 2 performs the writes, in order — for ``activate``: the
backup file, the symlink placement (a check that requires the LIVE
symlink, the example replay, sits between placement and the settings
write — it must abort BEFORE registering, per this module's own stated
purpose above), the settings replace and the registration check. For
``deactivate``: the settings replace, THEN the symlink removal (the
REVERSE of ``activate``'s order — a half-state where the registration
is gone but the guard symlink still sits inert is strictly safer than
one where the symlink is gone but ``settings.json`` still names it,
which would leave Claude Code invoking a dangling command). Each raw
write is recorded on a small mutable :class:`_Progress` object
EAGERLY, right before the write is attempted — never only after the
call returns without raising (a replace that lands and then fails its
own trailing directory fsync still counts as WRITTEN; "the call didn't
raise" is not the boundary this module trusts). Undoing an effect that
was marked but never actually landed is always safe: restoring
identical bytes, or removing a path that was never created
(``missing_ok=True`` throughout — see :func:`_undo`), is a harmless
no-op.

On any raise once Phase 2 has begun, :func:`_undo` attempts each
cleanup INDEPENDENTLY in its own ``try`` — a failure restoring
``settings.json`` must never skip removing the symlink or the backup
this call made, and vice versa. The ORIGINAL exception stays the
primary error regardless of what cleanup does or does not manage;
residual effects a cleanup itself could not undo are attached to it as
notes (``BaseException.add_note`` — Python ≥3.11, this project's
floor), never swallowed into a different exception type or message.

Backup PRUNING moves out of this module entirely (fold r1 kept it
inside the same call that registers; fold r2 removes it): an
activation that registers something new only ever WRITES one backup
here — deciding which older ones are now stale, and removing them, is
the VERB's job, run only after its ledger commit has landed, and a
pruning failure is its own receipt line, never an activation failure
(an activation that already committed successfully must never read as
having failed because disk cleanup afterward hit an ``OSError``).

**The runtime-to-ledger handoff is part of the failure model too**
(fold r2, item B). :func:`activate`/:func:`deactivate` return their
:class:`_Progress` on :class:`ActivationResult` (as ``progress``) even
on SUCCESS — not only so this module's OWN except block can undo a
mid-call failure, but so the VERB (``verbs.hook_activate``/
``hook_deactivate``) can call :func:`_undo` itself if something AFTER
this call returns (``Record.write``, the ledger commit) fails. Because
that later failure might strike AFTER the commit has actually landed —
an exception raised while a subprocess's own output is still being
read, say, after ``git commit`` already created the object and moved
``HEAD`` — the verb checks whether the ledger's ``HEAD`` actually
advanced before deciding: if it did, the runtime change is KEPT (an
activated hook a ledger record fails to describe is a worse outcome
than an over-cautious one that stays live) and the uncertain outcome
is reported rather than silently undone.

No ledger write happens here. The verb's own ``hook-activated`` /
``hook-deactivated`` history entry and commit are written separately,
inside :func:`verbs._ledger_write`, by the caller — but the caller now
invokes THIS module's own writes from INSIDE that same lock span, so
``tests/test_lock_invariant.py``'s walker finds :func:`_write_claude_runtime`
— the ONLY function in this module whose body performs a raw
filesystem mutation, every other function here only decides WHAT
should happen — lock-reachable on its own, with no ``NOT_REPO_TRUTH``
exemption needed.

**Concurrent settings editors.** Activation checks the original bytes again
after replay, immediately before registration. Rollback restores the original
bytes when it still owns the latest version. After a later edit it reverses
only its event change where that change can still be identified. An external
editor can still race the final comparison and atomic replacement."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .hook_compiler import LOCALE_PIN_LINE, command_for, hook_event, locale_problem, replay_examples, settings_snippet
from .ledger_ops import read_proposal, require_status
from .primitives import fsops
from .records import Record

__all__ = [
    "ActivationResult",
    "HookActivationError",
    "StepReceipt",
    "activate",
    "deactivate",
]

#: The last N settings.json backups kept per activation (13 §7.4).
_BACKUP_KEEP = 5

#: Fold r2, item D (Astra 6's second hole): a sentinel distinguishing
#: "this command is not registered under ANY matcher in this event" from
#: "found, but its matcher key is itself missing or null" — both would
#: otherwise collapse onto plain ``None`` and be indistinguishable.
_NOT_FOUND = object()


class HookActivationError(Exception):
    """A step in the activation/deactivation path refused before (or
    instead of) writing anything further."""


def _absolute_claude_dir(claude_dir: Path | str) -> Path:
    """Anchor ``claude_dir`` to an absolute path once, at the top of
    :func:`activate`/:func:`deactivate` — see the module docstring's
    opening paragraph. Delegates to :func:`hook_compiler._absolute` so
    the placement path and the registered command (:func:`command_for`,
    same module) can never disagree about what "absolute" means."""
    from . import hook_compiler

    return hook_compiler._absolute(Path(claude_dir))  # noqa: SLF001


@dataclass(frozen=True)
class StepReceipt:
    """One step's own receipt line (13 §7.4: "each step produces its
    own receipt line")."""

    step: str
    detail: str

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.step}: {self.detail}"


@dataclass
class _Progress:
    """Fold r2, item A/B: which raw effects THIS :func:`activate`/
    :func:`deactivate` call has attempted — set EAGERLY by the call
    site, immediately before the write that would produce the effect,
    never only after that write returns without raising (see the
    module docstring). Carried on :class:`ActivationResult` so a LATER
    failure outside this module (the verb's own ledger write) can still
    call :func:`_undo` against exactly what this call did."""

    link: Path
    settings_path: Path
    link_target: Path | None = None
    link_placed: bool = False
    link_removed: bool = False
    start_bytes: bytes | None = None
    settings_written: bool = False
    settings_after: bytes | None = None
    settings_conflict: bool = False
    backup_path: Path | None = None
    backup_written: bool = False
    #: Native Windows only (the rule file stands where Linux places the
    #: symlink): the file, the bytes it held before this call (``None`` =
    #: it did not exist), and whether this call wrote or removed it.
    rule_path: Path | None = None
    rule_prior: bytes | None = None
    rule_written: bool = False
    rule_removed: bool = False


def _restore_landed(settings_path: Path, expected_bytes: bytes | None) -> bool:
    """Fold r3, N6: whether ``settings_path`` actually holds
    ``expected_bytes`` on disk (or, when ``expected_bytes`` is ``None``,
    is genuinely absent) — read back after the attempt, never inferred
    from whether the write call itself raised. The same boundary
    :class:`_Progress`'s own eager marking already draws for the
    FORWARD write ("a replace that lands and then fails its own
    trailing directory fsync still counts as WRITTEN") applies just as
    much to :func:`_undo`'s restore attempts: a call that raises AFTER
    genuinely landing the bytes must not be reported as a failed
    restore, and — the rarer direction — a call that returns cleanly
    but somehow left the wrong bytes on disk must not be reported as a
    success either way this function is ever called."""
    if expected_bytes is None:
        return not os.path.lexists(settings_path)
    try:
        return settings_path.read_bytes() == expected_bytes
    except OSError:
        return False


def _undo(progress: _Progress) -> list[str]:
    """Fold r2, item A: each cleanup attempted INDEPENDENTLY in its own
    ``try`` — a failure undoing one effect must never skip the others.
    Every cleanup here tolerates the marked effect never having actually
    landed (``missing_ok=True`` throughout, and restoring ``start_bytes``
    over a file that already holds those exact bytes is a harmless
    no-op) — see the module docstring's "eager marking" paragraph.
    Returns the list of effects a cleanup itself could NOT undo (empty =
    fully undone); the caller's ORIGINAL exception stays primary
    regardless — this function never raises, and never decides what the
    caller's error should be.

    Fold r3, N7: a pre-commit ledger failure (the verb's own
    ``record.write``/``_commit_ledger`` raising) leaves the ledger
    record on disk DIRTY with a ``hook-activated``/``hook-deactivated``
    history entry, by design — this function only ever touches the
    Claude runtime directory (the symlink, ``settings.json``, the
    backup file) and never the ledger record itself; the next call's
    recover-or-refuse path (§7.2a.5) is what reconciles that dirty
    record, not this function."""
    if os.name == "nt" and progress.rule_path is not None:
        return _undo_windows(progress)
    residual: list[str] = []
    if progress.settings_written:
        _restore_settings(progress, residual)
        if progress.settings_conflict:
            residual.append("kept the hook and backup because the edited registration may still run")
            return residual
    if progress.link_placed:
        try:
            _write_claude_runtime(link=progress.link, unlink=True)
        except Exception as exc:  # noqa: BLE001
            residual.append(
                f"symlink {progress.link} removal failed: {exc} — the "
                "link this call placed may still be present"
            )
    elif progress.link_removed:
        try:
            assert progress.link_target is not None
            _write_claude_runtime(link=progress.link, link_target=progress.link_target, unlink=False)
        except Exception as exc:  # noqa: BLE001
            residual.append(
                f"symlink {progress.link} restore failed: {exc} — the "
                "link this call removed was not put back"
            )
    if progress.backup_written and progress.backup_path is not None:
        try:
            _write_claude_runtime(remove_backup=progress.backup_path)
        except Exception as exc:  # noqa: BLE001
            residual.append(
                f"backup {progress.backup_path} removal failed: {exc} — "
                "a stray backup file may remain"
            )
    return residual


@dataclass(frozen=True)
class ActivationResult:
    """What :func:`activate`/:func:`deactivate` did.

    ``backup_note`` (02 §2 amendment, fold r2: an ``activate`` entry's
    ``note`` carries the settings-file backup path or a truthful
    no-backup string; a ``deactivate`` entry's names the removed
    registration and the symlink path instead — see each function's own
    computation) is the exact text the caller's ``hook-activated``/
    ``hook-deactivated`` history entry should record — computed HERE,
    not inferred by the caller from ``backup_path is None``, because
    that single boolean collapses several genuinely different truths.
    ``backup_path`` stays the literal path for the one case a backup
    file actually landed on disk; ``None`` in every other case,
    INCLUDING every :func:`deactivate` call — D-a's surgical removal
    never restores from a backup, so deactivation never has one to name.

    ``hook_registered_entry``/``hook_script_path``/``hook_script_sha256``
    (fold r1, D-f / Astra 9; fold r2, item F fixes what
    ``hook_registered_entry`` shows on an idempotent match) are the
    exact hook entry (``PreToolUse``, or ``PostToolUse`` for a warning
    hook, S-73) :func:`activate` wrote (or found already
    registered — the ACTUAL registered item, siblings and all, not the
    freshly rendered snippet this call would have proposed), the
    ledger-side script path, and its sha256; ``None`` for a delegated
    (``register=False``) activation and always for :func:`deactivate`.

    ``replay``/``reload_caveat`` (fold r2, item G / Astra 8): the
    STRUCTURED form of step 3's own receipt — ``replay`` is
    ``"ran"``/``"skipped-no-examples"``/``None`` (delegated activation
    or ``deactivate``, where no replay step exists at all);
    ``reload_caveat`` is the FW-154 sentence, carried separately so a
    ``--json`` consumer can read it without parsing prose out of a
    receipt string.

    ``progress`` (fold r2, item B) is the mutable record of this call's
    own raw effects — see :func:`_undo`; the verb calls it directly if
    a LATER failure (outside this function) needs to reverse what THIS
    call did."""

    steps: tuple[StepReceipt, ...]
    backup_path: Path | None = None
    backup_note: str = "no settings.json change (already registered)"
    hook_registered_entry: str | None = None
    hook_script_path: str | None = None
    hook_script_sha256: str | None = None
    replay: Literal["ran", "skipped-no-examples"] | None = None
    reload_caveat: str | None = None
    progress: _Progress | None = field(default=None, compare=False)

    @property
    def receipts(self) -> tuple[str, ...]:
        return tuple(str(s) for s in self.steps)


# --------------------------------------------------------- pure helpers


def _classify_symlink(link: Path, target: Path) -> str:
    """Non-mutating: ``"absent"`` (nothing at the name), ``"matches"``
    (already the right target — idempotent), or ``"conflict"`` (a
    plain file/dir, or a symlink to a DIFFERENT target, occupies the
    name)."""
    if not link.is_symlink():
        return "conflict" if link.exists() else "absent"
    try:
        raw = os.readlink(link)
    except OSError:
        return "conflict"
    current = Path(raw)
    if not current.is_absolute():
        current = link.parent / current
    try:
        matches = current.resolve() == target.resolve()
    except OSError:
        matches = False
    return "matches" if matches else "conflict"


def _snippet_fragment(snippet: str) -> tuple[str, dict]:
    """Parse a :func:`hook_compiler.settings_snippet` fragment into its
    ``(event, entry)`` pair — shared by :func:`_merge_snippet` (what to
    insert), :func:`_remove_command`'s caller (what to remove), and
    :func:`activate`'s own receipt (the exact bytes the D-f/Astra 9
    fix shows)."""
    fragment = json.loads("{" + snippet + "}")
    ((event, new_entries),) = fragment.items()
    return event, new_entries[0]


def _command_for(name: str, claude_dir: Path) -> str:
    """The exact command string a registration for hook ``name`` under
    ``claude_dir`` keys on — a thin pass-through to
    :func:`hook_compiler.command_for` (fold r2, item E: the shared
    quoting/absolutizing function :func:`hook_compiler.settings_snippet`
    itself now also calls), so merge/removal always compares against
    exactly what got written."""
    return command_for(name, claude_dir)


def _registered_matcher_for(data: dict, event: str, command: str):
    """Every matcher ``command`` is registered under, in ``event``'s
    array — fold r2, item D, mirrored on the removal side; fold r3,
    item S4: collect-ALL, matching :func:`_merge_snippet`'s write-side
    scan. The round-2 shape returned only the FIRST matching item's
    matcher and stopped, so whether :func:`deactivate` refused depended
    on array ORDER (gate round-3 SHOULD-FIX 4, probes M7/M8/M9): the
    reachable sequence — activate normally, hand-add a foreign-matcher
    entry for the SAME command, deactivate — silently removed the
    OWNED entry and left a dangling foreign registration pointing at
    the symlink this call had just deleted, its own receipt claiming
    "every other registration untouched". Returns the module-level
    :data:`_NOT_FOUND` sentinel when ``command`` is not registered
    anywhere in this event's array; otherwise a list of EVERY matcher
    found (duplicates included; a missing or null ``matcher`` key
    normalizes to ``None``, same as the write side) — the caller
    refuses whenever anything besides its own matcher appears in that
    list, regardless of which element came first."""
    hooks_cfg = data.get("hooks") or {}
    found: list = []
    for item in hooks_cfg.get(event) or []:
        if not isinstance(item, dict):
            continue
        for h in item.get("hooks") or []:
            if isinstance(h, dict) and h.get("command") == command:
                found.append(item.get("matcher"))
    if not found:
        return _NOT_FOUND
    return found


def _registered_item(data: dict, event: str, matcher, command: str) -> dict | None:
    """Fold r2, item F (Astra 9's second half): the ACTUAL item dict
    currently sitting in ``settings.json`` for ``(event, matcher,
    command)`` — siblings, a hand-added ``timeout`` key, whatever else
    is really there — never the freshly rendered snippet
    :func:`activate` would have PROPOSED had nothing already existed.
    ``None`` only when nothing matches (should not happen when this is
    called after confirming an idempotent hit, but never asserted —
    the caller falls back to the proposed entry rather than crash)."""
    hooks_cfg = data.get("hooks") or {}
    for item in hooks_cfg.get(event) or []:
        if not isinstance(item, dict) or item.get("matcher") != matcher:
            continue
        for h in item.get("hooks") or []:
            if isinstance(h, dict) and h.get("command") == command:
                return item
    return None


def _other_events_for(data: dict, event: str, command: str) -> list[str]:
    """S-73: every hook event OTHER than *event* whose array registers
    *command* — a warning hook may be ``PostToolUse``, so the same
    script can now be registered under the wrong event, a conflict both
    :func:`_merge_snippet` and :func:`deactivate` refuse rather than
    silently adding a second registration or reporting "absent"."""
    hooks_cfg = data.get("hooks") or {}
    if not isinstance(hooks_cfg, dict):
        return []
    found: list[str] = []
    for other, items in hooks_cfg.items():
        if other == event or not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            if any(
                isinstance(h, dict) and h.get("command") == command
                for h in item.get("hooks") or []
            ):
                found.append(str(other))
                break
    return found


def _written_matcher(path: Path, record: Record, meta: dict, claude_dir: Path,
                     handler: dict, candidate: str) -> str | None:
    """Use the last settings write here. For older activations only, walk
    displaced routes back within the same resolution. A fresh route after
    reopening need not have saved the previous routing block.
    """
    from . import os_fit

    block = (record.routing or {}).get("hook")
    for row in reversed(record.history):
        event = row.get("event")
        if event == "resolution":
            block = None
            continue
        if event == "routing" and block is not None:
            routing = row.get("routing")
            if not isinstance(routing, dict):
                return None
            block = routing.get("hook") if routing.get("destination") == "hook" else None
            continue
        if event not in ("hook-activated", "hook-deactivated") or os_fit._known_elsewhere(row):
            continue
        if event == "hook-deactivated":
            return None
        note = str(row.get("note") or "")
        if note == "no settings.json change (already registered)" or note.startswith(
            ("activation is delegated", "registration left unchanged")
        ):
            continue
        if "registered_matcher" in row or "registered_event" in row:
            matcher = row.get("registered_matcher")
            if not isinstance(matcher, str) or row.get("registered_event") != hook_event(meta):
                return None
        else:
            if (not isinstance(block, dict) or block.get("script_path") != meta.get("script_path")
                    or hook_event(block) != hook_event(meta) or not block.get("tools")):
                return None
            # A tool change can also drop Bash. Check the earlier Windows
            # form of the displaced block before inferring its current form.
            matcher = candidate if _earlier_windows(block, candidate) else _matcher(block)
        if note == "settings.json created — no prior file to back up":
            # No backup path identifies the profile. The commit that added
            # the creation note also recorded the exact command it inserted.
            from . import gitops

            receipts = gitops.log_entries(
                path.parent, "-1", "--format=%b", f"--grep=^self-learn: hook activate {record.id}$",
                "-Ssettings.json created", "--", path.name,
            )
            entry = json.dumps({"matcher": matcher, "hooks": [handler]}, sort_keys=True)
            if not receipts or not any(
                line.startswith(f"registered: inserted the {hook_event(meta)} entry for ")
                and f": {entry} (script " in line for line in receipts[0].splitlines()
            ):
                return None
        else:
            backup = Path(note)
            if backup.parent != claude_dir or not re.fullmatch(
                r"settings[.]json[.]self-learn-bak[.][0-9]+", backup.name
            ):
                return None
        return matcher
    return None


def _matcher(meta: dict) -> str:
    return registered_matcher(meta) if os.name == "nt" else "|".join(meta["tools"])


def _earlier_windows(meta: dict, matcher: object) -> bool:
    return os.name == "nt" and isinstance(matcher, str) and matcher == earlier_matcher(meta)


def same_registration(previous: dict, meta: dict) -> bool:
    return hook_event(previous) == hook_event(meta) and _matcher(previous) == _matcher(meta)


def _registrations(data: dict, meta: dict, claude_dir: Path) -> list[tuple[str, dict, dict]]:
    name = Path(meta["script_path"]).name
    if os.name == "nt":
        return _mentions(data, claude_dir / "hooks" / rule_file_name(name))
    command = _command_for(name, claude_dir)
    return [(event, item, handler)
            for event, items in data.get("hooks", {}).items() for item in items
            for handler in item.get("hooks", []) if handler.get("command") == command]


def needs_rematch(data: dict, meta: dict, claude_dir: Path) -> bool:
    """Daily repair leaves missing and already covering registrations alone.
    An older Windows Bash registration needs its PowerShell companion.
    """
    from .reachability import _matcher_covers

    wanted = _matcher(meta)
    for event, item, _ in _registrations(data, meta, claude_dir):
        matcher = item.get("matcher", "")
        if event != hook_event(meta) or not isinstance(matcher, str):
            return True
        if matcher == wanted:
            continue
        if _earlier_windows(meta, matcher):
            return True
        if not all(_matcher_covers(matcher, tool) for tool in wanted.split("|")):
            return True
    return False


def _expected_handler(record: Record, meta: dict, claude_dir: Path) -> dict:
    name = Path(meta["script_path"]).name
    if os.name == "nt":
        from .hook_compiler import hook_mode

        rule = claude_dir / "hooks" / rule_file_name(name)
        return rule_hook_entry(hook_program(), rule, hook_mode(meta), record.id)
    return {"type": "command", "command": _command_for(name, claude_dir)}


def _activation_settings(path: Path, claude_dir: Path, record: Record, meta: dict, register: bool,
                         unchanged: bool) -> tuple[bytes | None, dict, str | None, bool, bool]:
    """A script-only correction may still place and replay the guard when
    settings cannot be verified. Never treat that as a settings write."""
    if not register:
        return None, {}, None, False, False
    raw, data, problem, bom, crlf = _read_settings_style(claude_dir / "settings.json")
    if problem and (not unchanged or _written_matcher(
        path, record, meta, claude_dir, _expected_handler(record, meta, claude_dir), _matcher(meta),
    ) is None):
        raise HookActivationError(f"{problem} — settings.json left untouched")
    if unchanged and not problem:
        mentions = _registrations(data, meta, claude_dir)
        if mentions and _owned_previous(path, record, meta, claude_dir, mentions) is None:
            event, item, handler = mentions[0]
            if (len(mentions) != 1 or event != hook_event(meta)
                    or item.get("matcher") != _matcher(meta)
                    or handler != _expected_handler(record, meta, claude_dir)):
                problem = f"check settings.json for an edit or duplicate (expected {hook_event(meta)} {_matcher(meta)!r})"
    return raw, data, problem, bom, crlf


def _left_registration(steps: list[StepReceipt], progress: _Progress, problem: str,
                       n_examples: int) -> ActivationResult:
    note = f"registration left unchanged — {problem}"
    steps.append(StepReceipt("warning", note))
    return ActivationResult(
        steps=tuple(steps), progress=progress, backup_note=note,
        replay="ran" if n_examples else "skipped-no-examples",
    )


def _owned_previous(path: Path, record: Record, meta: dict, claude_dir: Path,
                    mentions: list[tuple[str, dict, dict]]) -> str | None:
    """Only move a single, unchanged handler. Siblings keep their matcher."""
    if len(mentions) != 1:
        return None
    event, item, handler = mentions[0]
    old = item.get("matcher")
    if (event != hook_event(meta) or not old or old == _matcher(meta)
            or set(item) != {"matcher", "hooks"}):
        return None
    if handler != _expected_handler(record, meta, claude_dir):
        return None
    if _earlier_windows(meta, old):
        return old
    return old if old == _written_matcher(path, record, meta, claude_dir, handler, old) else None


def check_rematch(path: Path, record: Record, meta: dict, claude_dir: Path) -> None:
    """Catch a known conflict before a sheet commits its route. Activation
    checks again against the bytes it is about to replace."""
    claude_dir = _absolute_claude_dir(claude_dir)
    _, data, problem, _, _ = _read_settings_style(claude_dir / "settings.json")
    if problem:
        raise HookActivationError(problem)
    # A real tool change needs permission to move the exact entry, even
    # when the old matcher would still cover every tool after narrowing.
    mentions = _registrations(data, meta, claude_dir)
    if any(event != hook_event(meta) or item.get("matcher") != _matcher(meta)
           for event, item, _ in mentions):
        if _owned_previous(path, record, meta, claude_dir, mentions) is None:
            event, item, _ = mentions[0]
            if event != hook_event(meta):
                raise HookActivationError(
                    f"{record.id}: the hook event changed from {event} to {hook_event(meta)}. "
                    "Deactivate the old registration before changing the event."
                )
            raise HookActivationError(
                f"{record.id}: cannot move the {event} registration under matcher "
                f"{item.get('matcher')!r} to {hook_event(meta)} {_matcher(meta)!r} — "
                "check settings.json for a hand edit or duplicate"
            )


def _merge_snippet(data: dict, snippet: str, command: str) -> tuple[dict, bool]:
    """Insert ``snippet``'s event entry into ``data["hooks"][event]``
    unless (matcher, command) is ALREADY registered together, ANYWHERE
    in that event's array: idempotent only when both match; the same
    ``command`` found under a DIFFERENT matcher — including an item
    whose ``matcher`` key is itself missing or null (fold r2, item D /
    Astra 6's second hole) — is a refusal naming both, CHECKED BEFORE
    the same-matcher idempotence check (fold r2: Astra 6's first hole —
    a MIXED settings array carrying this command under both the right
    matcher and a wrong one, in either array order, must never read as
    "already registered" just because a same-matcher hit also exists).
    Never silently accepted (it would leave the guard registered for
    the wrong tool set) and never silently rewritten (that would touch
    a registration this call does not own). Returns ``(data, False)``
    unchanged when already present under the SAME matcher."""
    event, new_entry = _snippet_fragment(snippet)
    matcher = new_entry.get("matcher")
    other_events = _other_events_for(data, event, command)
    if other_events:
        raise HookActivationError(
            f"{command} is already registered under {', '.join(other_events)}, "
            f"expected {event} — deactivate first"
        )
    hooks_cfg = dict(data.get("hooks") or {})
    event_list = list(hooks_cfg.get(event) or [])
    same_matcher_hit = False
    conflict_desc: str | None = None
    for item in event_list:
        if not isinstance(item, dict):
            continue
        item_matcher = item.get("matcher")
        for h in item.get("hooks") or []:
            if isinstance(h, dict) and h.get("command") == command:
                if item_matcher == matcher:
                    same_matcher_hit = True
                elif conflict_desc is None:
                    conflict_desc = repr(item_matcher) if isinstance(item_matcher, str) else "no matcher"
    if conflict_desc is not None:
        raise HookActivationError(
            f"{command} is already registered under matcher {conflict_desc}, "
            f"expected {matcher!r} — deactivate first"
        )
    if same_matcher_hit:
        return data, False
    event_list = event_list + [new_entry]
    hooks_cfg[event] = event_list
    merged = dict(data)
    merged["hooks"] = hooks_cfg
    return merged, True


def _remove_command(data: dict, event: str, matcher: str, command: str) -> tuple[dict, bool]:
    """The deactivate-side twin of :func:`_merge_snippet` (D-a — deactivate
    is surgical, never a whole-file restore): removes exactly the hook
    dict whose ``command`` equals ``command``, inside the ``event`` item
    whose ``matcher`` equals ``matcher`` — this record's own
    registration, and only it. If that item's ``hooks`` list still has
    other commands afterwards, the item stays with the survivors; it is
    dropped only when its list empties, and the ``event`` key itself is
    dropped only when ITS list empties (so a deactivation that undoes
    the only entry ever added restores the file to exactly what it
    looked like before — no stray empty containers). Every other item,
    every other event, and every other key on ``data`` is untouched
    byte-for-byte in content. Callers must confirm (via
    :func:`_registered_matcher_for`) that ``command`` really IS
    registered under ``matcher`` before calling this — it silently
    reports "unchanged" for a matcher mismatch, exactly like a genuine
    absence, which is why :func:`deactivate` never calls this without
    that check first (fold r2, item D's removal-side half)."""
    hooks_cfg = data.get("hooks")
    if not isinstance(hooks_cfg, dict):
        return data, False
    event_list = hooks_cfg.get(event)
    if not isinstance(event_list, list):
        return data, False
    new_event_list = []
    changed = False
    for item in event_list:
        if not (isinstance(item, dict) and item.get("matcher") == matcher):
            new_event_list.append(item)
            continue
        hooks_list = item.get("hooks")
        if not isinstance(hooks_list, list):
            new_event_list.append(item)
            continue
        survivors = [
            h for h in hooks_list
            if not (isinstance(h, dict) and h.get("command") == command)
        ]
        if len(survivors) == len(hooks_list):
            new_event_list.append(item)  # this item never had our command
            continue
        changed = True
        if survivors:
            new_item = dict(item)
            new_item["hooks"] = survivors
            new_event_list.append(new_item)
        # else: the item's hooks list emptied -- drop the whole item.
    if not changed:
        return data, False
    new_hooks_cfg = dict(hooks_cfg)
    if new_event_list:
        new_hooks_cfg[event] = new_event_list
    else:
        del new_hooks_cfg[event]
    merged = dict(data)
    if new_hooks_cfg:
        merged["hooks"] = new_hooks_cfg
    else:
        del merged["hooks"]
    return merged, True


def _examples_for(record: Record, bucket_dir: Path) -> dict:
    """The hook's own allow/deny preview examples, for replay (fold
    r1, D-e / Astra 8). The record's OWN persisted
    ``routing.hook.examples`` (written at route time by
    ``verbs._prepare_hook_route``/``_prepare_one_motion_hook``) is read
    FIRST; ``proposals/<id>.yaml`` is a fallback for the narrow case
    where that sibling still happens to exist (a re-authored proposal,
    or a hand-seeded test fixture) — NOT the normal case:
    ``resolve_record`` sweeps every destination's proposal sibling as
    part of a successful ``route()`` (confirmed in
    ``tests/test_route_hook.py::test_two_phase_route_lands_a_working_guard``,
    which asserts the file is gone immediately after ``verbs.route()``
    returns), and one-motion routing never writes one at all. ``{}``
    when NEITHER source carries examples — for a record routed before
    this amendment persisted them, this is the honest "nothing to
    replay" state; :func:`activate` reports it explicitly rather than
    ever claiming a clean replay it never ran."""
    meta = (record.routing or {}).get("hook") or {}
    examples = meta.get("examples")
    if isinstance(examples, dict):
        return examples
    proposal_path = bucket_dir / "proposals" / f"{record.id}.yaml"
    if not proposal_path.is_file():
        return {}
    data = read_proposal(proposal_path)
    examples = data.get("examples")
    return examples if isinstance(examples, dict) else {}


# ---------------------------------------------------- the one raw writer


def _write_claude_runtime(
    *,
    link: Path | None = None,
    link_target: Path | None = None,
    unlink: bool = False,
    settings_path: Path | None = None,
    settings_bytes: bytes | None = None,
    unlink_settings: bool = False,
    backup_path: Path | None = None,
    backup_bytes: bytes | None = None,
    remove_backup: Path | None = None,
    prune_backups: tuple[Path, ...] = (),
) -> None:
    """THE single function that performs every raw filesystem mutation
    under the user's Claude runtime directory. Every other function in
    this module only computes WHAT should happen; this is the only
    place any of it actually lands on disk. The caller
    (``verbs.hook_activate``/``hook_deactivate``) invokes this module's
    calls from INSIDE the same ``with _ledger_write(home)`` span the
    ledger's own history-entry write uses, so ``tests/
    test_lock_invariant.py``'s walker finds this function lock-reachable
    directly — no ``NOT_REPO_TRUTH`` exemption needed (these writes
    still are never ledger TRUTH in content — the ledger's own receipt
    is the separate history-entry write below — but "not ledger truth"
    and "not lock-reachable" are different questions; only the second
    one is what that exemption list is for).

    Each of ``link``/``settings_path``/``backup_path``/``remove_backup``/
    ``prune_backups`` is its OWN independent effect — a single call may
    combine them, but :func:`activate`/:func:`deactivate` (fold r2) each
    fire them as SEPARATE calls in a deliberate order (see the module
    docstring), never bundled, so a caller's own eager progress-marking
    lines up one-to-one with one raw effect per call. ``backup_bytes``
    is the CALLER's already-read bytes to preserve as the backup — this
    function never reads ``settings_path`` itself to decide what the
    backup should contain, closing the late-read lost-update window a
    re-read would open. ``unlink_settings``/``remove_backup`` are undo
    primitives ("this call created a file and must now un-create it")
    — never used on any success path; both are ``missing_ok=True``
    underneath (via ``Path.unlink(missing_ok=True)``), tolerating a
    marked-but-never-landed effect (see the module docstring's eager-
    marking paragraph)."""
    if link is not None:
        link.parent.mkdir(parents=True, exist_ok=True)
        if unlink:
            link.unlink(missing_ok=True)
        else:
            assert link_target is not None
            tmp = link.parent / f".{link.name}.tmp-{os.getpid()}-{time.time_ns()}"
            os.symlink(link_target, tmp)
            try:
                fsops.replace_staged(tmp, link)
            except OSError:
                # Opus N10 (ii): an `os.replace` failure must never
                # leave the temp symlink littering `hooks/` for the
                # doctor (and every future listing) to trip over.
                tmp.unlink(missing_ok=True)
                raise
    if settings_path is not None:
        if unlink_settings:
            settings_path.unlink(missing_ok=True)
        elif settings_bytes is not None:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(settings_path, settings_bytes)
    if backup_path is not None and backup_bytes is not None:
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        fsops.atomic_write(backup_path, backup_bytes)
    if remove_backup is not None:
        remove_backup.unlink(missing_ok=True)
    for stale in prune_backups:
        stale.unlink(missing_ok=True)


# --------------------------------------------------------------- verbs


def _report_hook_health(home: Path, claude_dir: Path, steps: list[StepReceipt]) -> None:
    """The whole-installation report is advisory once this guard has verified."""
    from . import selfcheck

    try:
        verdict, message = selfcheck._check_hooks(home, claude_dir)
    except (OSError, ValueError) as exc:
        message = f"could not complete the hooks check: {exc}"
    else:
        if verdict is selfcheck.Verdict.PASS:
            return
    steps.append(StepReceipt("warning", f"Installation-wide hook warning: {message}"))


def activate(
    home: Path | str,
    record_id: str,
    *,
    claude_dir: Path,
    register: bool = True,
    rematch_only: bool = False,
    unchanged_registration: bool = False,
) -> ActivationResult:
    """Place the symlink; when ``register`` (the human path always
    passes the default, ``True``), also register + verify. See the
    module docstring for the three steps, the prepare-first phase
    split, and the undo-on-failure guarantee."""
    home = Path(home)
    claude_dir = _absolute_claude_dir(claude_dir)
    path, record = require_status(
        home, record_id, frozenset({"routed"}), verb="hook activate"
    )
    routing = record.routing or {}
    if routing.get("destination") != "hook":
        raise HookActivationError(
            f"record {record_id} is routed to {routing.get('destination')!r}, "
            "not hook — hook activate needs a hook-routed record"
        )
    meta = routing.get("hook") or {}
    tools = meta.get("tools")
    if not meta.get("script_path") or not tools:
        raise HookActivationError(
            f"record {record_id}'s hook routing is incomplete (no "
            "script_path/tools) — re-route before activating"
        )

    # Deferred: verbs.py imports THIS module at its own top level (to
    # call activate/deactivate), so an equally top-level import back
    # from here would be a real circular import — the same "same
    # module family" deferred-import precedent verbs.py itself already
    # uses for `.ledger_ops._generate_hook_script`. `selfcheck` is
    # deferred for the identical reason one hop further out:
    # `selfcheck.py` imports names FROM `verbs` at its own top level.
    from . import verbs

    warnings: list[str] = []
    location = verbs._hook_script_location(home, record, warnings)  # noqa: SLF001
    if location is None:
        raise HookActivationError(
            f"cannot locate {record_id}'s hook script — "
            + ("; ".join(warnings) if warnings else "no routing.hook.script_path")
        )
    _host_repo, script_abs, _rel, _mode = location
    if not script_abs.is_file():
        raise HookActivationError(
            f"hook script {script_abs} is missing — run `self-learn recompile`"
        )

    name = script_abs.name
    link = claude_dir / "hooks" / name
    settings_path = claude_dir / "settings.json"
    steps: list[StepReceipt] = []
    if os.name == "nt":
        return _activate_rule(
            home, record, path, meta, list(tools), script_abs, claude_dir, register,
            rematch_only, unchanged_registration,
        )

    # ------------------------------------------------- Phase 1: prepare
    # Fold r2, item A: everything decidable WITHOUT touching disk lives
    # here — the byte check, the symlink's current classification, the
    # merge/matcher decision, the backup path. Zero raw writes below
    # this point until Phase 2 begins.
    try:
        current_script = script_abs.read_text(encoding="utf-8")
    except OSError as exc:
        raise HookActivationError(f"cannot read {script_abs}: {exc}") from exc
    if current_script != meta.get("script"):
        raise HookActivationError(
            f"hook script {script_abs} no longer matches its approved "
            "bytes (drifted since routing) — never hand-edit a "
            "generated guard; run `self-learn recompile` before "
            "activating (13 §7.4 byte check)"
        )

    classification = _classify_symlink(link, script_abs)
    if classification == "conflict":
        raise HookActivationError(
            f"{link} already exists and does not point at {script_abs} — "
            "refusing to overwrite (a different hook or a hand-edit owns it)"
        )
    needs_placement = classification == "absent"
    if rematch_only and needs_placement:
        raise HookActivationError(f"{link} is missing — left the registration alone")

    command: str | None = None
    entry_json: str | None = None
    script_sha256: str | None = None
    entry_event: str | None = None
    snippet: str | None = None
    matcher = None
    changed = False
    new_settings_bytes: bytes | None = None
    backup_path: Path | None = None
    old: str | None = None
    start_bytes, data, warning, bom, crlf = _activation_settings(
        path, claude_dir, record, meta, register, unchanged_registration,
    )
    if register and warning is None:
        command = _command_for(name, claude_dir)
        snippet = settings_snippet(
            list(tools), name, claude_dir=claude_dir, event=hook_event(meta)
        )
        entry_event, entry = _snippet_fragment(snippet)
        matcher = entry.get("matcher")
        entry_json = json.dumps(entry, sort_keys=True)
        script_sha256 = hashlib.sha256(current_script.encode("utf-8")).hexdigest()
        # May raise HookActivationError (matcher conflict) -- still
        # Phase 1, zero writes so far.
        mentions = _registrations(data, meta, claude_dir)
        old = _owned_previous(path, record, meta, claude_dir, mentions)
        if old is not None:
            merged, changed = _bring_forward(data, entry_event, mentions, old, entry)
        elif rematch_only:
            raise HookActivationError(
                f"cannot verify a single previous registration for matcher {matcher!r} — "
                "check settings.json for an edit, deletion or duplicate"
            )
        else:
            merged, changed = _merge_snippet(data, snippet, command)
        if changed:
            new_settings_bytes = _render_settings(merged, bom, crlf, original=start_bytes)
            if start_bytes is not None:
                backup_path = claude_dir / f"settings.json.self-learn-bak.{time.time_ns()}"
        else:
            # Idempotent: fold r2, item F (Astra 9) -- the receipt must
            # show the ACTUAL registered item, not the proposed one.
            actual = _registered_item(data, entry_event, matcher, command)
            if actual is not None:
                entry_json = json.dumps(actual, sort_keys=True)

    # -------------------------------------------------- Phase 2: writes
    progress = _Progress(link=link, settings_path=settings_path, start_bytes=start_bytes)
    try:
        # (1) backup file -- independent of the symlink; every logical
        # refusal above already fired in Phase 1, so by the time we are
        # here writing it is safe.
        if changed and backup_path is not None:
            progress.backup_path = backup_path
            progress.backup_written = True
            assert start_bytes is not None
            _write_claude_runtime(backup_path=backup_path, backup_bytes=start_bytes)

        # (2) symlink placement
        if needs_placement:
            progress.link_placed = True
            _write_claude_runtime(link=link, link_target=script_abs, unlink=False)
            verify = _classify_symlink(link, script_abs)
            if verify != "matches":
                raise HookActivationError(
                    f"placed symlink {link} did not verify as pointing at "
                    f"{script_abs} immediately after placement"
                )
            steps.append(StepReceipt("placed", f"symlinked {link} -> {script_abs}"))
        else:
            steps.append(
                StepReceipt("placed", f"{link} already points at {script_abs} (idempotent)")
            )

        if not register:
            # O-2b: `ActivationResult.backup_note` is what the CALLER's
            # own `hook-activated` history entry records (`verbs.
            # _hook_commit_or_undo` writes `result.backup_note` verbatim
            # as the entry's `note`) — left at its dataclass default here
            # before this fix, this branch's history entry read "no
            # settings.json change (already registered)" on a record
            # that was never registered at all, a false statement no
            # caller had ever exercised (`hook_activate` hardcoded
            # `register=True`, so this early return was unreached until
            # O-2b's `batch._dispatch` became the first caller to pass
            # `register=False`). The step's own detail text is the same
            # truthful sentence, reused so the two can never drift.
            #
            # Fold r1 (F1): every reader of this SAME string --
            # `ItemResult.detail` (via `hook_result.post_notes`), the
            # `hook-activated` history entry's own `note`, and the CLI's
            # printed line (which just echoes `ItemResult.detail`) --
            # must name what a human still owes (route's own Apply text
            # names it for the human path; `verbs._hook_manual_steps` is the
            # one place that renders it, reused here so the two can never
            # drift apart). Since S-102 that is ONE step here: the
            # symlink is already placed.
            manual_snippet = settings_snippet(
                list(tools), name, claude_dir=claude_dir, event=hook_event(meta)
            )
            # S-102: the symlink was just placed (step 1 above), so
            # "run ./install.sh" is no longer owed -- only the settings.json
            # registration is, and the text says ONE step.
            manual_steps = verbs._hook_manual_steps(  # noqa: SLF001
                manual_snippet, name, placed=True
            )
            delegated_note = (
                "activation is delegated but switched off "
                "(overseer.hook_activation is false) — placed only; "
                "registration is the one manual step left, and anyone may "
                f"take it, an agent included: run `self-learn hook activate {record_id}` "
                "(from an agent's shell add --note \"<why>\"), which registers and "
                "verifies it. For reference, it does: "
                + " ".join(manual_steps[1:])
            )
            steps.append(StepReceipt("delegated", delegated_note))
            return ActivationResult(
                steps=tuple(steps), progress=progress, backup_note=delegated_note,
            )

        # [CHECK] replay against the placed SYMLINK, BEFORE registering
        # -- a dangling or wrong-target link (or a broken guard) must
        # never be written into settings.json.
        bucket_dir = path.parent.parent
        examples = _examples_for(record, bucket_dir)
        n_examples = sum(
            len(examples.get(verdict, []) or []) for verdict in ("allow", "deny", "warn")
        )
        mismatches = replay_examples(link, examples, meta, record_id)
        if mismatches:
            raise HookActivationError(
                "guard replay failed against the placed symlink — aborting "
                "before registering (13 §7.4):\n  " + "\n  ".join(mismatches)
            )

        if warning:
            return _left_registration(steps, progress, warning, n_examples)

        # Replays run external examples. A permission approval or another
        # editor may have changed the file while they ran.
        if not _restore_landed(settings_path, start_bytes):
            raise HookActivationError("settings.json changed during activation; retry with its new contents")
        # (3) settings replace
        if changed:
            assert new_settings_bytes is not None
            progress.settings_after = new_settings_bytes
            progress.settings_written = True
            _write_claude_runtime(settings_path=settings_path, settings_bytes=new_settings_bytes)
            backup_note = str(backup_path) if backup_path is not None else (
                "settings.json created — no prior file to back up"
            )
            steps.append(
                StepReceipt(
                    "registered",
                    (f"moved from matcher {old!r} to the " if old else "inserted the ")
                    + f"{entry_event} entry for {name}: {entry_json} "
                    f"(script {script_abs}, sha256 {script_sha256})",
                )
            )
        else:
            backup_note = "no settings.json change (already registered)"
            steps.append(
                StepReceipt(
                    "registered",
                    f"{command} already registered (idempotent): {entry_json} "
                    f"(script {script_abs}, sha256 {script_sha256})",
                )
            )

        # Read the registered event and matcher back from disk. A global PASS
        # alone cannot prove that this command is present.
        assert command is not None and snippet is not None and entry_event is not None
        _report_hook_health(home, claude_dir, steps)
        _raw, registered, problem, _, _ = _read_settings_style(settings_path)
        if problem is None:
            _, missing = _merge_snippet(registered, snippet, command)
            if missing:
                problem = f"{command} is missing from {entry_event}"
            elif not any(
                h.get("type") == "command" and h.get("command") == command
                for item in registered["hooks"][entry_event]
                if isinstance(item, dict) and item.get("matcher") == matcher
                for h in item.get("hooks", []) if isinstance(h, dict)
            ):
                problem = f"{command} has no command handler under {matcher!r}"
            elif _classify_symlink(link, script_abs) != "matches" or not link.is_file():
                problem = f"{link} does not resolve to {script_abs}"
            elif not link.stat().st_mode & 0o100 or not os.access(link, os.X_OK):
                problem = f"{link} is not executable"
            elif link.read_bytes() != current_script.encode("utf-8"):
                problem = f"{link} differs from the approved bytes"
            elif LOCALE_PIN_LINE in current_script:
                problem = locale_problem()
        if not problem and steps[-1].step == "warning":
            # The doctor may have failed on this guard's replay. Only treat
            # its report as advisory once the same guard still passes.
            problem = "; ".join(replay_examples(link, examples, meta, record_id))
        if problem:
            raise HookActivationError(f"registration did not verify as live: {problem}")

        reload_caveat = "Claude Code's own reload of settings.json was NOT observed (FW-154)"
        if n_examples:
            step_label = "activation-checked"
            replay_status: Literal["ran", "skipped-no-examples"] = "ran"
            replay_note = f"{n_examples} example(s) replayed clean against the symlink"
        else:
            # Fold r1, D-e; fold r2, item G: honest either way -- a
            # record with no persisted examples never reads as "replay
            # clean", and the STEP LABEL itself (not only the detail
            # text) says a replay never ran.
            step_label = "doctor-checked"
            replay_status = "skipped-no-examples"
            replay_note = (
                "no examples recorded on this record — replay skipped; "
                "registration and script checks govern"
            )
        steps.append(
            StepReceipt(
                step_label,
                f"{replay_note}; verified the registration, executable link and approved "
                "bytes through the link; " + reload_caveat,
            )
        )
        return ActivationResult(
            steps=tuple(steps),
            backup_path=backup_path,
            backup_note=backup_note,
            hook_registered_entry=entry_json,
            hook_script_path=str(script_abs),
            hook_script_sha256=script_sha256,
            replay=replay_status,
            reload_caveat=reload_caveat,
            progress=progress,
        )
    except BaseException as exc:
        residual = _undo(progress)
        for line in residual:
            exc.add_note(line)
        raise


def deactivate(
    home: Path | str,
    record_id: str,
    *,
    claude_dir: Path,
) -> ActivationResult:
    """Reverse :func:`activate`: surgically remove only this hook's own
    registration from ``settings.json`` (every other registration —
    this record's siblings, another record's, or a human's own hand-
    edit — is left byte-for-byte untouched, D-a), THEN remove the
    symlink (only if it still points at the expected target) — fold r2,
    item C's deliberately REVERSED write order relative to
    :func:`activate` (settings first, symlink second): a half-state
    where the registration is gone but the (now-inert, unreferenced)
    symlink still sits in ``hooks/`` is strictly safer than one where
    the symlink is gone but ``settings.json`` still names it, which
    would leave Claude Code invoking a dangling command. Never restores
    a whole-file backup: the settings.json backup a REGISTRATION wrote
    is kept purely as a human/rollback artefact, never read back by
    this function. A command found registered under a DIFFERENT
    matcher than this record's own is a refusal naming the matcher
    found — fold r2, item D's removal-side half — never silently
    reported as "already absent". A ``settings.json`` that does not
    parse is a refusal too, before anything is changed: the entry could
    not be removed, so removing the symlink would leave exactly that
    dangling command."""
    home = Path(home)
    claude_dir = _absolute_claude_dir(claude_dir)
    path, record = require_status(
        home, record_id, frozenset({"routed"}), verb="hook deactivate"
    )
    routing = record.routing or {}
    if routing.get("destination") != "hook":
        raise HookActivationError(
            f"record {record_id} is routed to {routing.get('destination')!r}, "
            "not hook — hook deactivate needs a hook-routed record"
        )
    meta = routing.get("hook") or {}
    tools = meta.get("tools")
    # Fold r2, item H (Opus N9): the same two-key completeness check
    # `activate` has always required -- deactivate used to accept a
    # record with `script_path` but no `tools`, which yields an empty
    # matcher (`"|".join([])`) and takes the exact silent-absence path
    # item D's own fix closes below for a DIFFERENT reason.
    if not meta.get("script_path") or not tools:
        raise HookActivationError(
            f"record {record_id}'s hook routing is incomplete (no "
            "script_path/tools) — re-route before deactivating"
        )

    from . import verbs  # deferred: see activate()

    warnings: list[str] = []
    location = verbs._hook_script_location(home, record, warnings)  # noqa: SLF001
    if location is None:
        raise HookActivationError(
            f"cannot locate {record_id}'s hook script — "
            + ("; ".join(warnings) if warnings else "no routing.hook.script_path")
        )
    _host_repo, script_abs, _rel, _mode = location
    name = script_abs.name
    link = claude_dir / "hooks" / name
    settings_path = claude_dir / "settings.json"
    steps: list[StepReceipt] = []
    if os.name == "nt":
        return _deactivate_rule(record, meta, list(tools), script_abs, claude_dir)

    # ------------------------------------------------- Phase 1: prepare
    classification = _classify_symlink(link, script_abs)

    command = _command_for(name, claude_dir)
    snippet = settings_snippet(list(tools), name, claude_dir=claude_dir, event=hook_event(meta))
    event, entry = _snippet_fragment(snippet)
    matcher = entry.get("matcher")
    # `settings_snippet` always sets a string "matcher" key -- narrows
    # the type for pyright, not a runtime-load-bearing check.
    assert isinstance(matcher, str)

    start_bytes, data, problem, bom, crlf = _read_settings_style(settings_path)
    if problem is not None:
        raise HookActivationError(
            f"{problem} — cannot tell whether settings.json still runs {command}; "
            "nothing was changed (fix settings.json, then deactivate again)"
        )
    settings_changed = False
    new_settings_bytes: bytes | None = None
    other_events = _other_events_for(data, event, command)
    if other_events:
        raise HookActivationError(
            f"{command} is registered under {', '.join(other_events)}, "
            f"expected {event} — refusing to remove a registration this "
            "call does not own (fix settings.json by hand)"
        )
    found_matchers = _registered_matcher_for(data, event, command)
    if isinstance(found_matchers, list):
        # Fold r3, S4: collect-all — refuse when ANY entry names a
        # matcher other than this record's own, even when the own
        # matcher ALSO appears elsewhere in the same array (D-a's
        # ownership boundary must not depend on array order).
        foreign = [m for m in found_matchers if m != matcher]
        if foreign:
            desc = repr(foreign[0]) if isinstance(foreign[0], str) else "no matcher"
            raise HookActivationError(
                f"{command} is also registered under matcher {desc}, "
                f"expected {matcher!r} — refusing to remove a "
                "registration this call does not own (deactivate the "
                "record that owns it, or fix settings.json by hand)"
            )
        merged, settings_changed = _remove_command(data, event, matcher, command)
        if settings_changed:
            new_settings_bytes = _render_settings(merged, bom, crlf, original=start_bytes)

    # -------------------------------------------------- Phase 2: writes
    # (settings replace THEN symlink removal -- see this function's own
    # docstring for why the order is reversed relative to activate())
    progress = _Progress(link=link, settings_path=settings_path, start_bytes=start_bytes)
    try:
        if settings_changed:
            assert new_settings_bytes is not None
            progress.settings_after = new_settings_bytes
            progress.settings_written = True
            _write_claude_runtime(settings_path=settings_path, settings_bytes=new_settings_bytes)
            steps.append(
                StepReceipt(
                    "unregistered",
                    f"removed the {event} entry for {name} (surgical — "
                    "every other registration untouched)",
                )
            )
            backup_note = f"removed the {matcher!r} registration for {command}; symlink {link}"
        else:
            steps.append(StepReceipt("unregistered", f"{command} already absent (idempotent)"))
            backup_note = "no settings.json change (already absent)"

        if classification == "matches":
            progress.link_removed = True
            progress.link_target = script_abs
            _write_claude_runtime(link=link, unlink=True)
            steps.append(StepReceipt("unplaced", f"removed {link}"))
        elif classification == "absent":
            steps.append(StepReceipt("unplaced", f"{link} already absent (idempotent)"))
        else:
            steps.append(
                StepReceipt(
                    "unplaced",
                    f"{link} does not point at {script_abs} — left in place "
                    "(not this record's symlink)",
                )
            )

        return ActivationResult(
            steps=tuple(steps), backup_path=None, backup_note=backup_note, progress=progress
        )
    except BaseException as exc:
        residual = _undo(progress)
        for line in residual:
            exc.add_note(line)
        raise


# ============================================================ native Windows
#
# Lane w5-activation (parity plan 1.4, row 5A of 3.3, choice 6.1). Windows has
# no Bash to run a generated guard, so activation there writes the guard's
# RULE FILE (:mod:`hook_rules`, built by :func:`hook_compiler.rule_artifact_for_hook`)
# where Linux places the symlink, and registers it in exec form: Claude Code
# spawns ``self-learn-hook.exe evaluate --rule <file> --mode <mode> --record <id>``
# directly, no shell (plan 2.2). The registration itself carries the mode and
# the record, so a damaged rule file cannot choose its own policy (fix round
# 1, M5). An entry is self-learn's only when its event, matcher and whole
# handler are exactly what self-learn writes now; any other handler that
# refers to the rule file, in any spelling, is a reference self-learn does
# not own, and both activation and deactivation refuse while one exists
# (M7). The guarantees are the Linux path's: everything decidable is decided
# before the first write, the writes land in the same order (backup,
# placement, replay, settings, doctor; the reverse for deactivation), each is
# marked before it is attempted, and any failure undoes exactly what this
# call did, in an order that never leaves a registration without its rule
# (:func:`_undo_windows`, M8). Nothing here runs on Linux: :func:`activate`,
# :func:`deactivate` and :func:`_undo` branch to it only when
# ``os.name == "nt"``.

#: The exec-form entry's ``timeout`` (Claude Code reads it in seconds). The
#: evaluator bounds its own reading and deciding to 4 s (``hook_entry``).
RULE_HOOK_TIMEOUT_S = 5

#: The console script Claude Code runs for a rule (``[project.scripts]``).
HOOK_PROGRAM = "self-learn-hook.exe"

_UTF8_BOM = b"\xef\xbb\xbf"


class RuleUnavailable(HookActivationError):
    """This guard cannot run on this machine; ``reason`` says why (shown as
    "inactive on this machine" by the doctor's hooks row)."""

    def __init__(self, reason: str):
        super().__init__(f"this guard cannot run on Windows: {reason} — nothing was written")
        self.reason = reason


def hook_program() -> Path:
    """Where this self-learn's ``self-learn-hook.exe`` is: the console-script
    folder of the environment running now (a venv's ``Scripts``), never a
    PATH search, so the registration names the program installed with the
    code that wrote it."""
    import sysconfig

    return Path(sysconfig.get_path("scripts")) / HOOK_PROGRAM


def rule_file_name(script_name: str) -> str:
    """``self-learn-<id8>-<slug>.rule.json`` beside the script's name
    (:func:`hook_compiler.rule_artifact_name`, from the placed name)."""
    return script_name.removesuffix(".sh") + ".rule.json"


def rule_for_record(
    record: Record, meta: dict, script_name: str, examples: dict | None = None
) -> tuple[dict, str | None]:
    """The rule artifact for a hook-routed record, and a note when its
    approved script has an earlier emitter's form: no locale pin (decision
    180), or a deny guard's older blank-input test (UI-B10).

    Raises :class:`RuleUnavailable` when the evaluator refuses the pattern
    (or disagrees with an approved example), when the Trigger no longer
    names the placed file, or when the approved script is neither what the
    current compiler makes from the stored hook block nor one of those forms
    of it (:func:`hook_compiler.earlier_emitter_scripts`): only then can the
    rule vouch for deciding what the approved script decides."""
    from . import hook_rules
    from .hook_compiler import (
        HookCompileError,
        earlier_emitter_scripts,
        hook_mode,
        pre_ceiling_script,
        rule_artifact_for_hook,
        script_for_hook,
    )
    from .ledger_ops import record_title

    try:
        trigger = record_title(record)
        artifact = rule_artifact_for_hook(record.id, trigger, meta, examples or None,
                                          powershell=True)
        current = script_for_hook(record.id, trigger, meta)
    except (HookCompileError, hook_rules.RuleError) as exc:
        raise RuleUnavailable(" ".join(str(exc).split())) from exc
    if artifact["script_name"] != script_name:
        raise RuleUnavailable(
            f"its Trigger now names the file {artifact['script_name']}, not "
            f"{script_name}; route the lesson again"
        )
    stored = meta.get("script")
    if stored == current:
        return artifact, None
    if stored == pre_ceiling_script(current):
        return artifact, (
            "its approved script predates the grep memory ceiling; "
            "the native rule uses its own matching limits"
        )
    if stored in earlier_emitter_scripts(current, record.id, hook_mode(meta)):
        return artifact, (
            "its approved script predates the grep memory ceiling and either the "
            "locale pin or the current blank-input test; the native rule uses its "
            "own matching limits"
        )
    raise RuleUnavailable(
        "its approved script is not what the current compiler makes from its "
        "hook block, so the rule cannot vouch for it — run `self-learn "
        "recompile` (a warning hook is regenerated) or route the lesson again"
    )


def rule_hook_entry(program: Path, rule_path: Path, mode: str, record_id: str) -> dict:
    """The exec-form handler (plan 2.2, 2.3). ``--mode`` and ``--record``
    tell the evaluator which policy applies when the rule file cannot
    decide (M5). ``onFailure: block`` for a deny rule, so a program that
    cannot start or times out blocks the call as the guard would (Claude
    Code 2.1.295 or later; an older one runs the call); a warning keeps the
    default, which lets the call through."""
    entry: dict = {
        "type": "command",
        "command": str(program),
        "args": ["evaluate", "--rule", str(rule_path), "--mode", mode, "--record", record_id],
        "timeout": RULE_HOOK_TIMEOUT_S,
    }
    if mode == "deny":
        entry["onFailure"] = "block"
    return entry


def registered_matcher(meta: dict) -> str:
    """The matcher a guard registers under on native Windows (lane
    w13-prompts): its recorded tools with Claude Code's PowerShell tool
    after Bash (:func:`hook_rules.registered_tools`), so a guard on Bash
    also sees the commands Claude Code runs through PowerShell. A guard on
    Edit or Write alone registers under its recorded tools, as before. The
    record itself is never changed: it names Bash only, as on Linux."""
    from . import hook_rules

    return "|".join(hook_rules.registered_tools(list(meta.get("tools") or [])))


def earlier_matcher(meta: dict) -> str | None:
    """The matcher self-learn registered this guard under before it
    watched PowerShell (its recorded tools joined), or ``None`` when that
    is the current matcher (a guard not on Bash). An entry under it whose
    handler is exactly self-learn's is self-learn's own earlier
    registration, which activation and recompile bring forward."""
    old = "|".join(meta.get("tools") or [])
    return None if old == registered_matcher(meta) else old


def _earlier_script_digests(record: Record, meta: dict) -> set[str]:
    """The ``script_sha256`` a rule for this guard holds when an earlier
    emitter wrote its script (:func:`hook_compiler.earlier_emitter_scripts`)."""
    from .hook_compiler import earlier_emitter_scripts, hook_mode, script_for_hook
    from .ledger_ops import record_title

    current = script_for_hook(record.id, record_title(record), meta)
    return {
        hashlib.sha256(form.encode("utf-8")).hexdigest()
        for form in earlier_emitter_scripts(current, record.id, hook_mode(meta))
    }


def _without_twins(view: dict) -> dict:
    """A rule's comparable view as it was built before the PowerShell twin:
    the same rule with ``PowerShell`` left out of its tools and fields."""
    from . import hook_rules

    twins = set(hook_rules.SHELL_TWINS.values())
    out = dict(view)
    out["tools"] = [t for t in view["tools"] if t not in twins]
    out["fields"] = {t: f for t, f in view["fields"].items() if t not in twins}
    return out


def _bring_forward(data: dict, event: str, mentions: list, earlier: str | None,
                   item: dict) -> tuple[dict, bool]:
    """settings.json's data with this guard's registration made current:
    every handler of self-learn's earlier registration (under *earlier*)
    removed, exactly as :func:`_remove_handlers` removes one, and *item*
    appended unless a current registration remains. *mentions* are all
    self-learn's own (the caller refused anything else). Every other item
    and handler, the person's own under the earlier matcher included, is
    left as it was."""
    stale = [m[2] for m in mentions if earlier is not None and m[1].get("matcher") == earlier]
    current = [m for m in mentions if not any(m[2] is h for h in stale)]
    merged, changed = data, False
    if stale:
        merged, changed = _remove_handlers(data, event, stale)
    if not current:
        hooks_cfg = dict(merged.get("hooks") or {})
        hooks_cfg[event] = list(hooks_cfg.get(event) or []) + [item]
        merged = dict(merged)
        merged["hooks"] = hooks_cfg
        changed = True
    return merged, changed


def _bring_forward_settings(record: Record, meta: dict, claude_dir: Path,
                            rule_path: Path) -> str | None:
    """Recompile's half of bringing an earlier registration forward (lane
    w13-prompts): rewrite settings.json so this guard is registered under
    :func:`registered_matcher`, after a backup of the bytes it read, and
    only when the file still holds those bytes immediately before the
    replace. Returns why it did not, else ``None``. Callers hold the ledger
    lock and have already placed the current rule file."""
    from .hook_compiler import hook_mode

    settings_path = claude_dir / "settings.json"
    start, data, problem, bom, crlf = _read_settings_style(settings_path)
    if problem is not None:
        return problem
    if start is None:
        return None
    event = hook_event(meta)
    entry = rule_hook_entry(hook_program(), rule_path, hook_mode(meta), record.id)
    matcher, earlier = registered_matcher(meta), earlier_matcher(meta)
    mentions = _mentions(data, rule_path)
    if any(not (m[0] == event and m[1].get("matcher") in (matcher, earlier)
                and _kind(m[2], entry) == "exact") for m in mentions):
        return (f"settings.json refers to {rule_path} in a form self-learn did not write; "
                "its registration was not brought forward")
    merged, changed = _bring_forward(data, event, mentions, earlier,
                                     {"matcher": matcher, "hooks": [entry]})
    if not changed:
        return None
    new_bytes = _render_settings(merged, bom, crlf, original=start)
    backup = claude_dir / f"settings.json.self-learn-bak.{time.time_ns()}"
    _write_claude_runtime(backup_path=backup, backup_bytes=start)
    try:
        now = settings_path.read_bytes()
    except OSError as exc:
        now = None
        why = f"cannot read {settings_path} again: {exc.strerror or exc}"
    else:
        why = "settings.json changed while its registration was being brought forward"
    if now != start:
        _write_claude_runtime(remove_backup=backup)
        return f"{why}; nothing was written — the next recompile tries again"
    _write_claude_runtime(settings_path=settings_path, settings_bytes=new_bytes)
    return None


def _read_settings_style(
    settings_path: Path,
) -> tuple[bytes | None, dict, str | None, bool, bool]:
    """Read the bytes, object and file form, including whether it starts with a
    UTF-8 byte-order mark and whether it uses CRLF line endings, which a
    rewrite keeps (Windows editors write both). Every level a hook lives at
    is checked once, here (m4, fix round 2): a ``hooks`` key, when present,
    is an object (an explicit ``null`` is not an absent key), each event a
    list, each item an object whose ``hooks``, when present, is a list of
    objects. Any other shape, and a file that exists but cannot be read, is
    a problem naming where it is, never guessed at."""
    if not settings_path.exists() and not settings_path.is_symlink():
        return None, {}, None, False, False
    try:
        raw = settings_path.read_bytes()
    except OSError as exc:
        return None, {}, f"cannot read {settings_path}: {exc.strerror or exc}", False, False
    bom = raw.startswith(_UTF8_BOM)
    crlf = b"\r\n" in raw
    try:
        data = json.loads(raw[len(_UTF8_BOM):].decode("utf-8") if bom else raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return raw, {}, f"unparseable {settings_path}: {exc}", bom, crlf
    if not isinstance(data, dict):
        return raw, {}, f"{settings_path} top level must be a JSON object", bom, crlf
    if "hooks" in data and not isinstance(data["hooks"], dict):
        return raw, {}, f'{settings_path}: "hooks" is not a JSON object', bom, crlf
    for event, items in (data.get("hooks") or {}).items():
        where = f'{settings_path}: "hooks"."{event}"'
        if not isinstance(items, list):
            return raw, {}, f"{where} is not a list", bom, crlf
        for n, item in enumerate(items):
            if not isinstance(item, dict):
                return raw, {}, f"{where}[{n}] is not an object", bom, crlf
            if "hooks" not in item:
                continue
            handlers = item["hooks"]
            if not isinstance(handlers, list):
                return raw, {}, f'{where}[{n}]."hooks" is not a list', bom, crlf
            for k, handler in enumerate(handlers):
                if not isinstance(handler, dict):
                    return raw, {}, f'{where}[{n}]."hooks"[{k}] is not an object', bom, crlf
    return raw, data, None, bom, crlf


def _render_settings(data: dict, bom: bool, crlf: bool, *, original: bytes | None = None) -> bytes:
    """Keep the file's indentation, line endings, final newline and BOM.
    New files get two spaces and a final newline."""
    indent = "  "
    if original and (match := re.search(rb'\n([ \t]+)"', original)):
        indent = match[1].decode("ascii")
    text = json.dumps(data, indent=indent)
    if not original or original.endswith(b"\n"):
        text += "\n"
    if crlf:
        text = text.replace("\n", "\r\n")
    return (_UTF8_BOM if bom else b"") + text.encode("utf-8")


#: Windows path prefixes that name the same file as the plain spelling
#: (fix round 2, M7): the extended-length and device namespaces.
_LONG_UNC = ("\\\\?\\UNC\\", "//?/UNC/")
_LONG = ("\\\\?\\", "//?/", "\\\\.\\", "//./")


def _canonical(text: str) -> str:
    """*text* as one comparable path: an extended-length or device-namespace
    spelling (``\\\\?\\C:\\…``, ``\\\\?\\UNC\\server\\…``,
    ``\\\\.\\C:\\…``) as its plain form, then normalised and case-folded the
    way this system compares paths."""
    for prefix in _LONG_UNC:
        if text[:len(prefix)].upper() == prefix.upper():
            text = "\\\\" + text[len(prefix):]
            break
    else:
        for prefix in _LONG:
            if text.startswith(prefix):
                text = text[len(prefix):]
                break
    return os.path.normcase(os.path.normpath(text))


def _same_path(text: str, rule_path: Path) -> bool:
    return bool(text) and _canonical(text) == _canonical(str(rule_path))


def _operands(values: list) -> list[str]:
    """Each string operand, and the value of each ``--option=<value>``."""
    out: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        out.append(value.strip("\"'"))
        if value.startswith("--") and "=" in value:
            out.append(value.split("=", 1)[1].strip("\"'"))
    return out


def _reference(handler: dict, rule_path: Path) -> str | None:
    """How *handler* refers to this rule file, in any spelling (M7), or
    ``None``: an argument or ``--option=`` value that is the same path, or a
    shell command one of whose parsed words is. A shell command that cannot
    be parsed but names the rule file is counted as a reference, and said
    to be one, rather than guessed safe. Detection only; ownership is
    :func:`_kind`'s."""
    import shlex

    args = handler.get("args")
    if isinstance(args, list) and any(_same_path(v, rule_path) for v in _operands(args)):
        return "names it as an argument"
    command = handler.get("command")
    if not isinstance(command, str):
        return None
    try:
        words = shlex.split(command, posix=os.name != "nt")
    except ValueError:
        if rule_path.name.lower() in command.lower():
            return "a shell command self-learn cannot parse names the rule file"
        return None
    if any(_same_path(v, rule_path) for v in _operands(words)):
        return "runs it from a shell command"
    return None


def _refers_to_rule(handler: dict, rule_path: Path) -> bool:
    return _reference(handler, rule_path) is not None


def _mentions(data: dict, rule_path: Path) -> list[tuple[str, dict, dict]]:
    """Every ``(event, item, handler)`` in settings.json whose handler refers
    to this rule file, under ANY event and matcher, in ANY spelling."""
    found: list[tuple[str, dict, dict]] = []
    for event, items in (data.get("hooks") or {}).items():
        for item in items:
            for handler in item.get("hooks") or []:
                if _refers_to_rule(handler, rule_path):
                    found.append((str(event), item, handler))
    return found


def _kind(handler: dict, entry: dict) -> str:
    """``exact``: the handler self-learn writes now. ``edited``: anything
    else, including the same handler run by another ``self-learn-hook.exe``
    (an install that moved): nothing proves that program was self-learn's,
    so it is never removed automatically (M7)."""
    return "exact" if handler == entry else "edited"


def _describe(mention: tuple[str, dict, dict], event: str, matcher: str, entry: dict,
              earlier: str | None = None) -> str:
    """Why *mention* is not self-learn's entry. *earlier* (S-198):
    the matcher an earlier self-learn registered under, which is
    self-learn's too, so a handler under it is judged by the handler."""
    other_event, item, handler = mention
    if other_event != event:
        return f"registered under {other_event}, expected {event}"
    found = item.get("matcher")
    if found != matcher and (earlier is None or found != earlier):
        shown = repr(found) if isinstance(found, str) else "no matcher"
        return f"registered under matcher {shown}, expected {matcher!r}"
    keys = sorted(set(handler) | set(entry))
    differ = [k for k in keys if handler.get(k) != entry.get(k)]
    text = "its " + ", ".join(differ) + " differ from what self-learn writes"
    rule_args = entry.get("args") or []
    how = _reference(handler, Path(rule_args[2])) if len(rule_args) > 2 else None
    return f"{text}; {how}" if how and "cannot parse" in how else text


def _remove_handlers(data: dict, event: str, targets: list[dict]) -> tuple[dict, bool]:
    """:func:`_remove_command` for exec-form handlers: removes exactly the
    given handler objects from ``event``'s array, dropping an item, the
    event and ``hooks`` only when they empty."""
    hooks_cfg = data.get("hooks") or {}
    event_list = hooks_cfg.get(event) or []
    new_event_list = []
    changed = False
    for item in event_list:
        if not isinstance(item.get("hooks"), list):
            new_event_list.append(item)
            continue
        survivors = [h for h in item["hooks"] if not any(h is t for t in targets)]
        if len(survivors) == len(item["hooks"]):
            new_event_list.append(item)
            continue
        changed = True
        if survivors:
            new_item = dict(item)
            new_item["hooks"] = survivors
            new_event_list.append(new_item)
    if not changed:
        return data, False
    new_hooks_cfg = dict(hooks_cfg)
    if new_event_list:
        new_hooks_cfg[event] = new_event_list
    else:
        del new_hooks_cfg[event]
    merged = dict(data)
    if new_hooks_cfg:
        merged["hooks"] = new_hooks_cfg
    else:
        del merged["hooks"]
    return merged, True


def _classify_rule(rule_path: Path, want: bytes | None, record_id: str) -> tuple[str, bytes | None]:
    """Non-mutating, the rule file's twin of :func:`_classify_symlink`:
    ``absent``; ``matches`` (already *want*, byte for byte); ``ours`` (a rule
    self-learn wrote for this record, byte for byte as self-learn writes a
    rule, but an older one); ``conflict`` (a link, a folder, a file whose
    digest fails, a valid rule whose bytes are not self-learn's layout, i.e.
    a hand reformat, or another record's rule). Byte identity, not only the
    digest, is what protects a hand edit (m5). Returns the bytes found."""
    from . import hook_rules

    if fsops.is_link(rule_path):
        return "conflict", None
    if not rule_path.exists():
        return "absent", None
    if not rule_path.is_file():
        return "conflict", None
    try:
        prior = rule_path.read_bytes()
    except OSError:
        return "conflict", None
    if want is not None and prior == want:
        return "matches", prior
    try:
        loaded = hook_rules.load_rule(prior)
    except hook_rules.RuleError:
        return "conflict", prior
    if loaded.record_id != record_id or hook_rules.dumps_rule(loaded.data) != prior:
        return "conflict", prior
    return "ours", prior


def approved_script_bytes(data: bytes | None, approved: object) -> bool:
    """Native Windows (lane w5-activation): THE test of "this placed file
    is our approved script", used wherever Windows decides eligibility
    (activation, the doctor, regeneration): its bytes are the approved
    text's, or, on native Windows only, exactly those with every LF turned
    into CRLF (Git for Windows' ``core.autocrlf=true`` checkout). Any other
    difference, a partial CRLF change included, is a hand edit. Callers
    keep the bytes they observed for write safety."""
    if data is None or not isinstance(approved, str):
        return False
    want = approved.encode("utf-8")
    return data == want or (os.name == "nt" and data == want.replace(b"\n", b"\r\n"))


def _script_bytes_match(script_abs: Path, approved: object) -> bool:
    """The Windows hand-edit check on the host script (m5): its bytes are the
    approved bytes, or exactly those with every LF turned into CRLF (the
    form Git for Windows' ``core.autocrlf=true`` checks a shared repository
    out in). Anything else, a CRLF-only edit of another shape included, is a
    hand edit."""
    try:
        data = script_abs.read_bytes()
    except OSError:
        return False
    return approved_script_bytes(data, approved)


def _write_rule_runtime(rule_path: Path, *, rule_bytes: bytes | None = None,
                        unlink: bool = False) -> None:
    """The rule file's raw writer (native Windows), the twin of
    :func:`_write_claude_runtime`'s symlink branch: an atomic write through
    ``fsops`` (a link at the name is refused), or a removal that tolerates
    a file that is not there."""
    rule_path.parent.mkdir(parents=True, exist_ok=True)
    if unlink:
        rule_path.unlink(missing_ok=True)
    else:
        assert rule_bytes is not None
        fsops.atomic_write(rule_path, rule_bytes)


def _restore_rule(progress: _Progress, residual: list[str]) -> bool:
    """Put the rule file back as it was before this call (its prior bytes,
    or absent), decided by reading back. Returns whether it landed."""
    assert progress.rule_path is not None
    write_exc: Exception | None = None
    try:
        if progress.rule_prior is None:
            _write_rule_runtime(progress.rule_path, unlink=True)
        else:
            _write_rule_runtime(progress.rule_path, rule_bytes=progress.rule_prior)
    except Exception as exc:  # noqa: BLE001 - reported, never raised
        write_exc = exc
    if _restore_landed(progress.rule_path, progress.rule_prior):
        return True
    detail = write_exc if write_exc is not None else "the file on disk is not as it was"
    residual.append(f"rule file {progress.rule_path} restore failed: {detail}")
    return False


def _undo_settings_bytes(progress: _Progress) -> bytes | None:
    """Inverse of this write against the file currently on disk."""
    before = progress.start_bytes
    after = progress.settings_after
    path = progress.settings_path
    if after is None or _restore_landed(path, after) or _restore_landed(path, before):
        return before
    raw, current, problem, bom, crlf = _read_settings_style(path)
    if problem:
        raise HookActivationError(problem)
    if raw is None:
        return None  # the editor deliberately removed the file
    prior = json.loads(before) if before else {}
    old_hooks = prior.get("hooks", {})
    written = json.loads(after).get("hooks", {})
    hooks = dict(current.get("hooks", {}))
    for event in old_hooks.keys() | written.keys():
        old = old_hooks.get(event, [])
        new = written.get(event, [])
        if old == new:
            continue
        actual = hooks.get(event, [])
        if actual == old:
            continue
        if actual == new:
            restored = list(old)
        elif new[:len(old)] == old and len(new) == len(old) + 1 and actual.count(new[-1]) == 1:
            # Activation appends an event item. Later independent items survive.
            restored = list(actual)
            restored.remove(new[-1])
        else:
            raise HookActivationError(f"another editor changed the {event} registration; kept its version")
        if restored or event in old_hooks:
            hooks[event] = restored
        else:
            hooks.pop(event, None)
    if hooks or "hooks" in prior:
        current["hooks"] = hooks
    else:
        current.pop("hooks", None)
    if not _restore_landed(path, raw):
        raise HookActivationError("settings.json changed during rollback; kept its latest version")
    return _render_settings(current, bom, crlf, original=raw)


def _restore_settings(progress: _Progress, residual: list[str]) -> bool:
    """Restore our settings change and confirm the resulting bytes."""
    try:
        expected = _undo_settings_bytes(progress)
    except (ValueError, OSError, HookActivationError) as exc:
        progress.settings_conflict = True
        residual.append(f"settings.json restore failed: {exc}")
        return False
    write_exc: Exception | None = None
    try:
        if expected is not None:
            _write_claude_runtime(settings_path=progress.settings_path, settings_bytes=expected)
        else:
            _write_claude_runtime(settings_path=progress.settings_path, unlink_settings=True)
    except Exception as exc:
        write_exc = exc
    if _restore_landed(progress.settings_path, expected):
        return True
    detail = write_exc or "the file on disk does not match the expected restored bytes"
    residual.append(f"settings.json restore failed: {detail}")
    return False


def _undo_windows(progress: _Progress) -> list[str]:
    """:func:`_undo` on native Windows, ordered so a registration is never
    left without its rule (M8):

    - after an ACTIVATION, the settings are restored first, and only once
      they read back as before is the new rule removed and the backup
      deleted; if the settings restore fails, the rule and the backup stay
      (the registration this call wrote still runs a working rule, and the
      backup's path is named);
    - after a DEACTIVATION, the rule file is put back first, and only once it
      reads back is the removed registration restored; if the rule cannot be
      put back, the registration stays removed."""
    residual: list[str] = []
    if progress.rule_removed:
        rule_back = _restore_rule(progress, residual)
        if progress.settings_written:
            if rule_back:
                _restore_settings(progress, residual)
            else:
                residual.append(
                    "settings.json left without the registration this call "
                    "removed: its rule file could not be put back, and a "
                    "registration without its rule would fail every call it matches"
                )
        return residual
    settings_back = True
    if progress.settings_written:
        settings_back = _restore_settings(progress, residual)
    if not settings_back:
        kept = [f"the rule file {progress.rule_path}"]
        if progress.backup_written and progress.backup_path is not None:
            kept.append(f"the settings backup {progress.backup_path}")
        residual.append(
            "kept " + " and ".join(kept) + ": the registration this call "
            "wrote may still be live, and it must keep a rule to run"
        )
        return residual
    if progress.rule_written:
        _restore_rule(progress, residual)
    if progress.backup_written and progress.backup_path is not None:
        try:
            _write_claude_runtime(remove_backup=progress.backup_path)
        except Exception as exc:  # noqa: BLE001
            residual.append(
                f"backup {progress.backup_path} removal failed: {exc} — "
                "a stray backup file may remain"
            )
    return residual


def record_registration(
    record: Record, meta: dict, script_name: str, claude_dir: Path, data: dict,
    *, artifact: dict | None = None,
) -> tuple[str, str]:
    """One record's registration state on this machine, read-only (M4):
    ``(state, detail)`` with state one of

    - ``registered``: the rule file is this guard's current rule (or that
      rule naming the digest of the script an earlier emitter wrote), laid
      out byte for byte as self-learn writes it, a regular file, replays
      clean, and settings.json holds exactly self-learn's entry for it (event, matcher,
      program, every argument, timeout, failure policy) and nothing else
      refers to it;
    - ``outdated`` (S-198): registered as an earlier self-learn
      registered it, for the Bash tool only: the entry under the guard's
      recorded tools, or the rule file without the PowerShell tool, and
      otherwise exactly as ``registered``; it still guards Bash calls;
    - ``placed``: the rule file is placed and current, nothing refers to it;
    - ``absent``: neither the rule file nor any reference;
    - ``broken``: anything else: a reference self-learn did not write, an
      entry whose rule is missing, a link, a stale or hand-edited rule, a
      program that is missing, or a failed replay.

    *data* is settings.json as read by :func:`_read_settings_style`."""
    from . import hook_rules
    from .hook_compiler import hook_event, hook_mode

    rule_path = claude_dir / "hooks" / rule_file_name(script_name)
    mentions = _mentions(data, rule_path)
    if artifact is None:
        artifact, _note = rule_for_record(record, meta, script_name, meta.get("examples"))
    entry = rule_hook_entry(hook_program(), rule_path, hook_mode(meta), record.id)
    event, matcher = hook_event(meta), registered_matcher(meta)
    earlier = earlier_matcher(meta)
    foreign = [m for m in mentions
               if not (m[0] == event and m[1].get("matcher") in (matcher, earlier)
                       and m[2] == entry)]
    if foreign:
        return "broken", (f"settings.json refers to {rule_path} in a form self-learn did "
                          f"not write ({_describe(foreign[0], event, matcher, entry, earlier)})")
    if fsops.is_link(rule_path):
        return "broken", f"{rule_path} is a link, not self-learn's rule file"
    if not rule_path.exists():
        if mentions:
            return "broken", f"settings.json runs {rule_path}, which is missing"
        return "absent", "not activated on this machine"
    try:
        placed = rule_path.read_bytes()
        loaded = hook_rules.load_rule(placed)
    except (OSError, hook_rules.RuleError) as exc:
        return "broken", (f"rule file {rule_path} does not load ({exc}) — a hand edit; "
                          f"remove it, then `self-learn hook activate {record.id}`")
    if hook_rules.dumps_rule(loaded.data) != placed:
        return "broken", (f"rule file {rule_path} is not laid out as self-learn writes it "
                          f"(a hand edit) — remove it, then `self-learn hook activate {record.id}`")
    keep = lambda art: {k: v for k, v in art.items() if k not in ("examples", "digest")}  # noqa: E731
    earlier_rule = False
    have = keep(loaded.data)
    if have["script_sha256"] in _earlier_script_digests(record, meta):
        # Built when the compiler wrote this guard's script an earlier way
        # (UI-B10's blank-input test): the same rule in everything it decides.
        have["script_sha256"] = artifact["script_sha256"]
    if have != keep(artifact):
        if earlier is None or have != _without_twins(keep(artifact)):
            return "broken", (f"rule file {rule_path} is not this guard's current rule — run "
                              f"`self-learn hook activate {record.id}`, which replaces it")
        earlier_rule = True
    mismatches = hook_rules.check_examples(loaded)
    if mismatches:
        return "broken", f"rule file {rule_path} failed its replay — " + "; ".join(mismatches)
    if not mentions:
        return "placed", f"{rule_path} placed but not registered"
    if not Path(entry["command"]).is_file():
        return "broken", f"settings.json runs {entry['command']}, which is missing — reinstall self-learn (`uv sync`)"
    if earlier_rule or any(m[1].get("matcher") == earlier for m in mentions):
        return "outdated", (f"{rule_path} registered by an earlier self-learn for the Bash tool "
                            f"only (matcher {earlier!r}) — `self-learn recompile` or `self-learn "
                            f"hook activate {record.id}` brings it forward to {matcher!r}")
    return "registered", f"{rule_path} registered under {event} (matcher {matcher!r})"


def refresh_rule_file(home: Path, record: Record, claude_dir: Path) -> str | None:
    """One guard's rule file on Windows, checked by every recompile there
    (:func:`verbs._refresh_rule_files`; S-133, M3, made stateless in fix
    round 3): an activated guard runs its RULE FILE, not the host script,
    so the rule file is what must follow. When this record's rule
    file is self-learn's older rule (``ours``) it is rewritten from the
    record's current approved block; then the rule and its registration
    are verified as the doctor verifies them (:func:`record_registration`:
    placed, or registered exactly, and replaying clean). A guard not
    activated here stays unactivated. Returns why the rule is not right,
    naming the reactivation owed (the caller reports it; nothing is kept:
    the next recompile checks again), else ``None``. A rule file missing while settings.json still runs it,
    and a settings.json that cannot be read, are failures. Never raises on
    a read or write. Callers hold the ledger lock."""
    from . import hook_rules
    from . import verbs

    rid = record.id
    meta = (record.routing or {}).get("hook") or {}
    try:
        location = verbs._hook_script_location(home, record, [])  # noqa: SLF001
    except verbs.VerbError as exc:
        return f"{rid}: its rule file could not be located ({exc})"
    if location is None:
        return None
    name = location[1].name
    rule_path = claude_dir / "hooks" / rule_file_name(name)
    _raw, data, problem, _bom, _crlf = _read_settings_style(claude_dir / "settings.json")
    runs = bool(_mentions(data, rule_path)) if problem is None else False
    owed = f"run `self-learn hook activate {rid}`"
    try:
        artifact, _note = rule_for_record(record, meta, name, meta.get("examples"))
    except RuleUnavailable as exc:
        if runs or rule_path.exists() or fsops.is_link(rule_path):
            return (f"{rid}: its rule file was not refreshed — {exc.reason}; the old rule "
                    f"still runs: `self-learn hook deactivate {rid}`")
        return None
    try:
        want = hook_rules.dumps_rule(artifact)
        state, _prior = _classify_rule(rule_path, want, rid)
        if state == "absent":
            if problem is not None:
                return f"{rid}: {problem} — cannot tell whether its rule file is owed"
            if runs:
                return f"{rid}: settings.json runs {rule_path}, which is missing — {owed}"
            return None
        if state == "conflict":
            return (f"{rid}: its rule file {rule_path} is not self-learn's — not refreshed; "
                    f"remove it, then `self-learn hook activate {rid}`")
        if state == "ours":
            _write_rule_runtime(rule_path, rule_bytes=want)
        if problem is not None:
            return f"{rid}: {problem} — its registration could not be verified"
        own, detail = record_registration(record, meta, name, claude_dir, data, artifact=artifact)
        if own == "outdated":
            why = _bring_forward_settings(record, meta, claude_dir, rule_path)
            if why is not None:
                return f"{rid}: {why} — {owed}"
            _raw, data, problem, _bom, _crlf = _read_settings_style(claude_dir / "settings.json")
            if problem is not None:
                return f"{rid}: {problem} — its registration could not be verified"
            own, detail = record_registration(record, meta, name, claude_dir, data,
                                              artifact=artifact)
    except (OSError, hook_rules.RuleError) as exc:
        return f"{rid}: its rule file {rule_path} could not be refreshed ({exc}) — {owed}"
    if own in ("registered", "placed"):
        return None
    return f"{rid}: {detail} — {owed}"


def _activate_rule(
    home: Path,
    record: Record,
    path: Path,
    meta: dict,
    tools: list[str],
    script_abs: Path,
    claude_dir: Path,
    register: bool,
    rematch_only: bool = False,
    unchanged_registration: bool = False,
) -> ActivationResult:
    """:func:`activate` on native Windows: the rule file instead of the
    symlink, the exec-form entry instead of the shell command."""
    from . import hook_rules, verbs
    from .hook_compiler import hook_mode

    record_id = record.id
    name = script_abs.name
    rule_path = claude_dir / "hooks" / rule_file_name(name)
    settings_path = claude_dir / "settings.json"
    steps: list[StepReceipt] = []

    # ------------------------------------------------- Phase 1: prepare
    try:
        current_script = script_abs.read_text(encoding="utf-8")
    except OSError as exc:
        raise HookActivationError(f"cannot read {script_abs}: {exc}") from exc
    if not _script_bytes_match(script_abs, meta.get("script")):
        raise HookActivationError(
            f"hook script {script_abs} no longer matches its approved "
            "bytes (drifted since routing) — never hand-edit a "
            "generated guard; run `self-learn recompile` before "
            "activating (13 §7.4 byte check)"
        )
    bucket_dir = path.parent.parent
    artifact, emitter_note = rule_for_record(record, meta, name, _examples_for(record, bucket_dir))
    want = hook_rules.dumps_rule(artifact)
    program = hook_program()
    if not program.is_file():
        raise HookActivationError(
            f"cannot find {HOOK_PROGRAM} at {program}, where this self-learn's "
            "console scripts are installed — reinstall self-learn (`uv sync`); "
            "nothing was written"
        )
    state, prior = _classify_rule(rule_path, want, record_id)
    if state == "conflict":
        raise HookActivationError(
            f"{rule_path} already exists and is not a rule self-learn wrote for "
            f"{record_id} — refusing to overwrite (a hand-edit or another record owns it)"
        )
    mode = hook_mode(meta)
    event = hook_event(meta)
    matcher = registered_matcher(meta)
    earlier = earlier_matcher(meta)
    entry = rule_hook_entry(program, rule_path, mode, record_id)
    item = {"matcher": matcher, "hooks": [entry]}
    entry_json = json.dumps(item, sort_keys=True)
    script_sha256 = hashlib.sha256(current_script.encode("utf-8")).hexdigest()

    changed = False
    brought_forward = False
    new_settings_bytes: bytes | None = None
    backup_path: Path | None = None
    old: str | None = None
    start_bytes, data, warning, bom, crlf = _activation_settings(
        path, claude_dir, record, meta, register, unchanged_registration,
    )
    if register and warning is None:
        mentions = _mentions(data, rule_path)
        old = _owned_previous(path, record, meta, claude_dir, mentions)
        if rematch_only and (state == "absent" or old is None):
            raise HookActivationError("no owned earlier matcher and placed rule to update")
        if old is not None:
            earlier = old
        foreign = [
            m for m in mentions
            if not (m[0] == event and m[1].get("matcher") in (matcher, earlier)
                    and _kind(m[2], entry) == "exact")
        ]
        if foreign:
            desc = _describe(foreign[0], event, matcher, entry, earlier)
            raise HookActivationError(
                f"{rule_path} is already registered in settings.json in a form "
                f"self-learn did not write ({desc}) — refusing to change a "
                "registration this call does not own (fix settings.json by hand: "
                "remove that entry, then activate again)"
            )
        brought_forward = earlier is not None and any(
            m[1].get("matcher") == earlier for m in mentions)
        if mentions and not brought_forward:
            entry_json = json.dumps(mentions[0][1], sort_keys=True)
        else:
            merged, changed = _bring_forward(data, event, mentions, earlier, item)
            new_settings_bytes = _render_settings(merged, bom, crlf, original=start_bytes)
            if start_bytes is not None:
                backup_path = claude_dir / f"settings.json.self-learn-bak.{time.time_ns()}"

    # -------------------------------------------------- Phase 2: writes
    progress = _Progress(
        link=claude_dir / "hooks" / name, settings_path=settings_path,
        start_bytes=start_bytes, rule_path=rule_path,
    )
    try:
        # (1) backup file
        if changed and backup_path is not None:
            progress.backup_path = backup_path
            progress.backup_written = True
            assert start_bytes is not None
            _write_claude_runtime(backup_path=backup_path, backup_bytes=start_bytes)

        # (2) rule placement
        tail = f"; {emitter_note}" if emitter_note else ""
        if state in ("absent", "ours"):
            progress.rule_prior = prior
            progress.rule_written = True
            _write_rule_runtime(rule_path, rule_bytes=want)
            if not _restore_landed(rule_path, want):
                raise HookActivationError(
                    f"placed rule file {rule_path} did not read back as the rule "
                    "immediately after placement"
                )
            what = "replaced this record's older rule file" if state == "ours" else "wrote the rule file"
            steps.append(StepReceipt("placed", f"{what} {rule_path} ({artifact['digest']}){tail}"))
        else:
            steps.append(
                StepReceipt("placed", f"{rule_path} already holds this rule "
                            f"({artifact['digest']}, idempotent){tail}")
            )

        if not register:
            snippet = f"{json.dumps(event)}: [{json.dumps(item)}]"
            manual_steps = verbs._hook_manual_steps(snippet, name, placed=True)  # noqa: SLF001
            delegated_note = (
                "activation is delegated but switched off "
                "(overseer.hook_activation is false) — placed only; "
                "registration is the one manual step left, and anyone may "
                f"take it, an agent included: run `self-learn hook activate {record_id}` "
                "(from an agent's shell add --note \"<why>\"), which registers and "
                "verifies it. For reference, it does: "
                + " ".join(manual_steps[1:])
            )
            steps.append(StepReceipt("delegated", delegated_note))
            return ActivationResult(
                steps=tuple(steps), progress=progress, backup_note=delegated_note,
            )

        # [CHECK] replay through the evaluator against the PLACED rule file,
        # BEFORE registering (the Linux replay runs the placed symlink).
        try:
            placed = hook_rules.load_rule(rule_path.read_bytes())
        except (OSError, hook_rules.RuleError) as exc:
            raise HookActivationError(
                f"the placed rule file {rule_path} does not load: {exc} — aborting "
                "before registering"
            ) from exc
        mismatches = hook_rules.check_examples(placed)
        if mismatches:
            raise HookActivationError(
                "guard replay failed against the placed rule file — aborting "
                "before registering (13 §7.4):\n  " + "\n  ".join(mismatches)
            )
        n_examples = len(placed.examples)

        if warning:
            return _left_registration(steps, progress, warning, n_examples)

        # Replays run external examples. A permission approval or another
        # editor may have changed the file while they ran.
        if not _restore_landed(settings_path, start_bytes):
            raise HookActivationError("settings.json changed during activation; retry with its new contents")
        # (3) settings replace
        if changed:
            assert new_settings_bytes is not None
            progress.settings_after = new_settings_bytes
            progress.settings_written = True
            _write_claude_runtime(settings_path=settings_path, settings_bytes=new_settings_bytes)
            backup_note = str(backup_path) if backup_path is not None else (
                "settings.json created — no prior file to back up"
            )
            what = (f"moved the {event} entry for {rule_path.name} from matcher {old!r} to"
                    if old and old != earlier_matcher(meta) else
                    f"brought forward the {event} entry for {rule_path.name} from the "
                    f"Bash tool only (matcher {earlier!r}) to" if brought_forward
                    else f"inserted the {event} entry for {rule_path.name}:")
            steps.append(
                StepReceipt(
                    "registered",
                    f"{what} {entry_json} "
                    f"(script {script_abs}, sha256 {script_sha256})",
                )
            )
        else:
            backup_note = "no settings.json change (already registered)"
            steps.append(
                StepReceipt(
                    "registered",
                    f"{rule_path} already registered (idempotent): {entry_json} "
                    f"(script {script_abs}, sha256 {script_sha256})",
                )
            )

        # Verify the exact registration first. Other hooks have a separate
        # installation-wide diagnostic below.
        _raw, after, problem, _bom, _crlf = _read_settings_style(settings_path)
        if problem is not None:
            raise HookActivationError(f"registration did not verify as live: {problem}")
        own, own_detail = record_registration(record, meta, name, claude_dir, after, artifact=artifact)
        if own != "registered":
            raise HookActivationError(f"registration did not verify as live: {own_detail}")
        if not _script_bytes_match(script_abs, meta.get("script")):
            raise HookActivationError(f"registration did not verify as live: {script_abs} drifted")
        # A second shell-form invocation of this very guard would still run
        # alongside its Windows evaluator. Other guards have their own check.
        import shlex
        for items in after.get("hooks", {}).values():
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                for handler in item.get("hooks", []):
                    cmd = handler.get("command") if isinstance(handler, dict) else None
                    if isinstance(cmd, str) and cmd.strip():
                        try:
                            token = shlex.split(cmd)[0]
                        except ValueError:
                            token = cmd
                        if Path(token).name == name:
                            raise HookActivationError(
                                f"registration did not verify as live: {cmd} uses Linux's shell form"
                            )
        _report_hook_health(home, claude_dir, steps)

        reload_caveat = "Claude Code's own reload of settings.json was NOT observed (FW-154)"
        if n_examples:
            step_label = "activation-checked"
            replay_status: Literal["ran", "skipped-no-examples"] = "ran"
            replay_note = (
                f"{n_examples} example(s) replayed clean through the rule evaluator "
                "against the placed rule file"
            )
        else:
            step_label = "doctor-checked"
            replay_status = "skipped-no-examples"
            replay_note = (
                "no examples recorded on this record — replay skipped; "
                "registration and script checks govern"
            )
        steps.append(
            StepReceipt(
                step_label,
                f"{replay_note}; verified the approved bytes at the "
                "host path, the rule file, the exact entry and the program it "
                "runs; " + reload_caveat,
            )
        )
        return ActivationResult(
            steps=tuple(steps),
            backup_path=backup_path,
            backup_note=backup_note,
            hook_registered_entry=entry_json,
            hook_script_path=str(script_abs),
            hook_script_sha256=script_sha256,
            replay=replay_status,
            reload_caveat=reload_caveat,
            progress=progress,
        )
    except BaseException as exc:
        residual = _undo(progress)
        for line in residual:
            exc.add_note(line)
        raise


def _deactivate_rule(
    record: Record, meta: dict, tools: list[str], script_abs: Path, claude_dir: Path
) -> ActivationResult:
    """:func:`deactivate` on native Windows: remove only this rule's own
    exec-form entries, THEN the rule file (the Linux order). Refused, with
    nothing changed, when settings.json is unparseable or misshapen (a deny
    entry left naming a removed rule file would block every call it
    matches), when any handler refers to the rule file in a form self-learn
    did not write (M7: removing the rule would leave that handler failing,
    and removing the handler is not provably self-learn's to do), and when
    the rule file is not self-learn's (m5)."""
    from .hook_compiler import hook_mode

    record_id = record.id
    name = script_abs.name
    rule_path = claude_dir / "hooks" / rule_file_name(name)
    settings_path = claude_dir / "settings.json"
    steps: list[StepReceipt] = []
    mode = hook_mode(meta)
    event = hook_event(meta)
    matcher = registered_matcher(meta)
    earlier = earlier_matcher(meta)
    entry = rule_hook_entry(hook_program(), rule_path, mode, record_id)

    # ------------------------------------------------- Phase 1: prepare
    state, prior = _classify_rule(rule_path, None, record_id)
    start_bytes, data, problem, bom, crlf = _read_settings_style(settings_path)
    if problem is not None:
        raise HookActivationError(
            f"{problem} — cannot tell whether settings.json still runs {rule_path}; "
            "nothing was changed (fix settings.json, then deactivate again)"
        )
    mentions = _mentions(data, rule_path)
    foreign = [
        m for m in mentions
        if not (m[0] == event and m[1].get("matcher") in (matcher, earlier)
                and _kind(m[2], entry) == "exact")
    ]
    if foreign:
        desc = _describe(foreign[0], event, matcher, entry, earlier)
        raise HookActivationError(
            f"{rule_path} is referred to in settings.json in a form self-learn did "
            f"not write ({desc}) — refusing to remove a registration this call "
            "cannot prove is its own, or the rule it still runs; nothing was "
            "changed (fix settings.json by hand)"
        )
    if state == "conflict":
        raise HookActivationError(
            f"{rule_path} is not a rule self-learn wrote for {record_id} (a hand edit "
            "or another record's file) — nothing was changed; remove or restore it by "
            "hand, then deactivate again"
        )
    settings_changed = False
    new_settings_bytes: bytes | None = None
    if mentions:
        merged, settings_changed = _remove_handlers(data, event, [m[2] for m in mentions])
        if settings_changed:
            new_settings_bytes = _render_settings(merged, bom, crlf, original=start_bytes)

    # -------------------------------------------------- Phase 2: writes
    progress = _Progress(
        link=claude_dir / "hooks" / name, settings_path=settings_path,
        start_bytes=start_bytes, rule_path=rule_path,
    )
    try:
        if settings_changed:
            assert new_settings_bytes is not None
            progress.settings_after = new_settings_bytes
            progress.settings_written = True
            _write_claude_runtime(settings_path=settings_path, settings_bytes=new_settings_bytes)
            steps.append(
                StepReceipt(
                    "unregistered",
                    f"removed the {event} entry for {rule_path.name} (surgical — "
                    "every other registration untouched)",
                )
            )
            backup_note = f"removed the {matcher!r} registration for {rule_path}; rule file {rule_path}"
        else:
            steps.append(StepReceipt("unregistered", f"{rule_path} already absent (idempotent)"))
            backup_note = "no settings.json change (already absent)"

        if state == "ours":
            progress.rule_prior = prior
            progress.rule_removed = True
            _write_rule_runtime(rule_path, unlink=True)
            steps.append(StepReceipt("unplaced", f"removed {rule_path}"))
        else:
            steps.append(StepReceipt("unplaced", f"{rule_path} already absent (idempotent)"))
        return ActivationResult(
            steps=tuple(steps), backup_path=None, backup_note=backup_note, progress=progress
        )
    except BaseException as exc:
        residual = _undo(progress)
        for line in residual:
            exc.add_note(line)
        raise
