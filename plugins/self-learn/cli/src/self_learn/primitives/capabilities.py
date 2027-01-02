"""Windows dispatch profile. Basic capture has no optional dependencies.

Each row names the capabilities one command form needs; a form runs on
Windows only when every capability it needs is switched on in AVAILABLE.

- A plain verb (``status``) has one row.
- A verb with subcommands has a row for every subcommand path
  (``doctor settings``, ``skill script list``). The path is read from the
  parser itself (:func:`command_path`), so the most specific path always
  decides: a subcommand's own row replaces the verb's row, and a
  subcommand with no row of its own is refused (a subcommand added later,
  at any depth, stays off on Windows until someone lists it). The verb's
  own row is what the bare verb (``doctor`` with no subcommand) needs.
- Options that change what a verb needs (the ``teach`` route options)
  have additive rows: the verb's row and every option row must all be
  available.
- A destination chosen at run time (a lesson routed to a hook) cannot be
  read from the command line; :func:`hook_destination_refusal` is the
  run-time check the verbs make before their first write.
"""

import argparse
from argparse import Namespace

AVAILABLE = {
    "ledger": True,  # general ledger administration beyond basic capture
    "canon": True,
    "hooks": True,
    "sdk": True,
    "background": True,
    "supervisor": True,
    "desktop": True,
}

_L = frozenset({"ledger"})
_LC = frozenset({"ledger", "canon"})

# A command may need several capabilities. Keep each requirement explicit.
REQUIRES = {
    **dict.fromkeys("init host teach show list".split(), frozenset()),
    **dict.fromkeys((
        "bucket canary case config confirm-held confirm-recurrence defer "
        "dismiss-suspect followup grant index link note notice accounts occasions proposal provenance push "
        "read reclassify reconcile reconsider rehome reject reopen report rescope "
        "revise select sentinel statement status supersede telemetry title undefer usage user-model"
    ).split(), _L),
    **dict.fromkeys("batch import prune-memory recompile replace reroute retire route skill".split(), _LC),
    "hook": frozenset({"canon", "hooks"}),
    "doctor": frozenset({"ledger", "hooks", "sdk", "supervisor"}),
    **dict.fromkeys("mine overseer steward worker".split(), frozenset({"ledger", "sdk", "background"})),
    **dict.fromkeys("ask premises summarise".split(), frozenset({"sdk"})),
    "serve": frozenset({"background", "supervisor"}),
    # The inbox (S-197). The list reads the ledger and, on
    # Windows, asks Task Scheduler about the host task, so it needs the
    # supervisor; every other row names what that one subcommand touches.
    "attention": frozenset({"ledger", "supervisor", "desktop"}),
    # Subcommand rows: the most specific path decides.
    **dict.fromkeys(("host add", "host list"), frozenset()),
    **dict.fromkeys(("host rebind", "host remove", "host set-mode"), _L),
    "host commit-drift": _LC,  # commits a target file in the host repository
    # Rename edits ledger metadata. Backfill may also invoke the subscription SDK.
    "title rename": _L,
    "title backfill": frozenset({"ledger", "sdk"}),
    "link contradicts": _L,
    **dict.fromkeys(("hook activate", "hook deactivate"), frozenset({"canon", "hooks"})),
    **dict.fromkeys(("followup done", "followup add"), _L),
    "provenance warm": _L,
    **dict.fromkeys(("usage status", "usage import", "doctor usage", "accounts trial", "accounts prove"), _L),
    "premises check": frozenset({"sdk"}),
    **dict.fromkeys(("notice list", "notice done"), _L),
    **dict.fromkeys(("telemetry note", "telemetry flush", "telemetry read-observed"), _L),
    "worker kick": frozenset({"ledger", "background"}),
    "worker run": frozenset({"ledger", "sdk"}),
    "overseer run": frozenset({"ledger", "sdk"}),
    **dict.fromkeys(("overseer status", "overseer report", "overseer open", "overseer respond"), _L),
    **dict.fromkeys(("index status", "index build", "index related", "index groups"), _L),
    **dict.fromkeys(("skill write", "skill retire", "skill rename", "skill veto",
                     "skill register", "skill unregister"), _LC),
    "skill list": _L,
    **dict.fromkeys(("skill request build", "skill request change", "skill request withdraw"), _L),
    **dict.fromkeys(("skill reference show", "skill reference check", "skill reference status"), _L),
    # S-261: `run`, `review` and `activate` refuse on Windows with their own
    # sentence (`os_fit.helper_platform_problem`), so they stay released here.
    **dict.fromkeys(("skill script list", "skill script show", "skill script draft",
                     "skill script run"), _L),
    **dict.fromkeys(("skill script activate", "skill script deactivate"), _LC),
    "skill script review": frozenset({"ledger", "canon", "sdk"}),
    # `seen` and `packet` read the ledger (`seen` writes a cache file only);
    # `feedback` commits a row and a setting.
    **dict.fromkeys(("attention seen", "attention answer-notice", "attention packet", "attention feedback"),
                    frozenset({"ledger", "desktop"})),
    # An answer or an undo applies the decision through the ledger and canon
    # verbs in process (a retire, a route, a skill change).
    **dict.fromkeys(("attention answer", "attention undo"), frozenset({"ledger", "canon", "desktop"})),
    # `run` starts a terminal that outlives it; `stop` ends that terminal's
    # job; `claim` and `done` are the session's own calls about that run.
    **dict.fromkeys(("attention run", "attention stop", "attention claim", "attention done"),
                    frozenset({"ledger", "background", "desktop"})),
    # The host's own repair: a restart through the service manager.
    "attention fix": frozenset({"ledger", "background", "supervisor", "desktop"}),
    # The login check is a model call made for the inbox (a desktop page),
    # and its success ends a login hold.
    "attention check-login": frozenset({"ledger", "sdk", "desktop"}),
    "steward run": frozenset({"ledger", "sdk"}),
    "mine kick": frozenset({"ledger", "sdk", "background"}),
    **dict.fromkeys(("mine run", "mine status", "mine tasks", "mine backfill-tasks"),
                    frozenset({"ledger", "sdk"})),
    "canary plant": _L,
    **dict.fromkeys(("case record", "case show", "case list", "case observe", "case receipt",
                     "case index", "case refreeze"), _L),
    **dict.fromkeys(("statement add", "statement list"), _L),
    **dict.fromkeys(("grant add", "grant revoke", "grant list"), _L),
    **dict.fromkeys(("user-model show", "user-model add", "user-model lapse",
                     "user-model tell", "user-model answer", "user-model restore",
                     "user-model place", "user-model take-off", "user-model put-away"), _L),
    # All are model calls on the person's own conversations (S-253).
    **dict.fromkeys(("user-model learn", "user-model refresh-words", "user-model ask", "user-model discuss",
                     "user-model findings"),
                    frozenset({"ledger", "sdk"})),
    "occasions status": _L,
    # Both read past sessions with a model.
    **dict.fromkeys(("occasions read", "occasions search"), frozenset({"ledger", "sdk"})),
    "doctor accounts": frozenset({"ledger", "sdk"}),
    "doctor settings": _L,
    **dict.fromkeys(("doctor invocation", "doctor miner", "doctor premises"), frozenset({"sdk"})),
    **dict.fromkeys(("config get", "config set", "config unset"), _L),
    "bucket prune": _L,
    "proposal validate": _L,
    # Option rows, additive to the verb's row.
    **dict.fromkeys(("teach --dest", "teach --note", "teach --allow-empty-glob",
                     "teach --rules-path", "teach --allow-unpathed", "teach --follow-up",
                     "teach --unblocks-on", "teach --follow-up-note"), _LC),
    # A direct route writes its resolved record and may retire a predecessor.
    "teach --route": frozenset({"ledger", "canon", "sdk"}),
    "teach --hook-input": frozenset({"ledger", "canon", "hooks"}),
    # Its hooks row says "not available on this machine" while hooks are off.
    "--selftest": frozenset({"ledger", "sdk"}),
}

# argparse's destinations are authoritative, including abbreviated options
# and explicitly empty string values. Boolean flags have False as their default.
TEACH_OPTIONS = {
    "route": "--route", "dest": "--dest", "note": "--note", "rules_paths": "--rules-path",
    "allow_empty_glob": "--allow-empty-glob", "allow_unpathed": "--allow-unpathed",
    "follow_up": "--follow-up", "unblocks_on": "--unblocks-on", "follow_up_note": "--follow-up-note",
    "hook_input": "--hook-input",
}


def _available(form: str) -> bool:
    return form in REQUIRES and all(AVAILABLE[cap] for cap in REQUIRES[form])


def hint(*forms: str) -> str:
    """A printable addendum for suggested commands this profile cannot run."""
    unavailable = [f"self-learn {form}" for form in forms if not _available(form)]
    if not unavailable:
        return ""
    noun = "is" if len(unavailable) == 1 else "are"
    return f"{' and '.join(unavailable)} {noun} not available on Windows yet.\n"


def command_path(args: Namespace, parser: argparse.ArgumentParser) -> str:
    """The full command path the parsed arguments select, read from the
    parser itself: each level's subparsers action, the choice argparse
    stored for it, and that choice's own parser, down to the leaf. A level
    whose choice cannot be read back gives ``?``, a form no row names."""
    path: list[str] = []
    node = parser
    while True:
        action = next(
            (a for a in node._actions if isinstance(a, argparse._SubParsersAction)), None
        )
        if action is None:
            break
        value = getattr(args, action.dest, None) if action.dest != argparse.SUPPRESS else "?"
        if value is None:
            break
        child = action.choices.get(value) if isinstance(value, str) else None
        if child is None:
            path.append("?")
            break
        path.append(next(name for name, p in action.choices.items() if p is child))
        node = child
    return " ".join(path)


def refused(args: Namespace, parser: argparse.ArgumentParser) -> str | None:
    verb = "--selftest" if args.selftest else args.command
    if verb is None:
        return None
    forms = [command_path(args, parser) if verb != "--selftest" else verb]
    if verb == "teach":
        for dest, option in TEACH_OPTIONS.items():
            if dest == "route" and args.dest is not None:
                continue  # An explicit destination bypasses the analyst.
            value = getattr(args, dest)
            if value is not None and value is not False:
                forms.append("teach " + option)
        if args.dest == "hook":
            forms.append("teach --hook-input")
    for form in forms:
        if not _available(form):
            return verb
    return None


def hook_destination_refusal(record_id: str) -> str | None:
    """The refusal for a command that would write, move or remove a lesson's
    hook while the hooks capability is off; ``None`` when hooks are on."""
    if AVAILABLE["hooks"]:
        return None
    return f"{record_id}: the hook destination is unavailable in Windows capture mode"
