"""Agent-available S-160 commands. There is deliberately no approve verb."""
import argparse
import json
import signal
import sys
import threading
from pathlib import Path
from . import script_box, skill_scripts

#: `skill script run`: the runner stopped the script, or never started it.
#: Any other status is the script's own.
EXIT_NOT_RUN = 125


def add_parser(commands):
    parser = commands.add_parser("script", help="draft local helpers; only a proven Fable review activates")
    subs = parser.add_subparsers(dest="script_command", required=True)
    subs.add_parser("list", help="all versions, states and approval evidence")
    show = subs.add_parser("show", help="held source and lifecycle evidence")
    show.add_argument("id")
    draft = subs.add_parser("draft", help="hold a draft (Bash or Python); it runs only after review, and only inside a container")
    draft.add_argument("skill")
    draft.add_argument("--file", required=True, type=Path)
    draft.add_argument("--name", required=True)
    draft.add_argument("--usage", required=True)
    draft.add_argument("--note", required=True)
    for verb in ("review", "deactivate", "activate"):
        sub = subs.add_parser(verb, help={"review": "run one fresh Fable review", "activate": "retry an existing exact approval; never approve", "deactivate": "take it out of use and remove its usage entry"}[verb])
        sub.add_argument("id")
        sub.add_argument("--note", required=verb != "activate")
    run = subs.add_parser(
        "run", help="run an active script in a container: no network, read-only files, a time limit (Linux)",
        usage="self-learn skill script run [--read PATH]... [--timeout SECONDS] SKILL/NAME [-- ARGS ...]",
        description="Options go before SKILL/NAME; everything after it (and after an optional --) is the script's. "
                    "The script sees the programs in /usr and the paths named with --read, read-only, and nothing "
                    "else; it has no network; piped input does not reach it; it can write files only in a new folder, $OUT, whose path is printed "
                    f"on stderr when it holds any. With --read it starts in the current folder, so relative paths work. Exit status: the script's own, 124 when it was stopped at a limit, "
                    f"{EXIT_NOT_RUN} when it was not run.")
    run.add_argument("--read", action="append", default=[], metavar="PATH",
                     help="a file or folder the script may read; repeat it for more")
    run.add_argument("--timeout", type=float, default=script_box.DEFAULT_TIMEOUT,
                     help=f"stop the script after this many seconds (default {script_box.DEFAULT_TIMEOUT:g}, "
                          f"at most {script_box.MAX_TIMEOUT:g})")
    run.add_argument("script", metavar="SKILL/NAME")
    run.add_argument("args", nargs=argparse.REMAINDER)


def dispatch(home, args):
    if args.script_command == "run":
        return _run(home, args)
    try:
        command = args.script_command
        if command == "list":
            result = skill_scripts.listed(home)
        elif command == "show":
            result = _show(home, args.id)
        elif command == "draft":
            from .skill_cli import default_by
            from .script_screen import CREDENTIAL
            if CREDENTIAL.search(str(args.file)) or CREDENTIAL.search(str(args.file.resolve())):
                raise ValueError("credentials: refusing credential source path")
            result = skill_scripts.draft(home, args.skill, text=args.file.read_bytes().decode("utf-8"), name=args.name, usage=args.usage, note=args.note, by=default_by())
        elif command == "review":
            result = skill_scripts.review(home, args.id, note=args.note)
        elif command == "activate":
            result = skill_scripts.activate(home, args.id)
            print(json.dumps(result, indent=2))
            return 1 if "activation_error" in result else 0
        else:
            result = skill_scripts.deactivate(home, args.id, note=args.note)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        print(f"self-learn skill script: {exc}", file=sys.stderr)
        return 1


def _say(line):
    print(f"self-learn skill script: {line}", file=sys.stderr)


def _run(home, args):
    # argparse has already consumed the separator; every remaining word,
    # including a literal "--", belongs to the script.
    def leave(number, _frame):
        raise SystemExit(128 + number)

    before = {}
    if threading.current_thread() is threading.main_thread() and sys.platform != "win32":
        # The caller's own time limit ends this command with a signal: leave
        # by the ordinary way, so the output folder is cleaned.
        before = {number: signal.signal(number, leave) for number in (signal.SIGTERM, signal.SIGHUP)}
    try:
        done = skill_scripts.run(home, args.script, list(args.args), reads=args.read, timeout=args.timeout, say=_say)
    except script_box.NotRun as exc:
        _say(f"not run: {exc}")
        return EXIT_NOT_RUN
    except Exception as exc:  # noqa: BLE001 -- never the script's own status for a fault of the runner
        _say(f"the run could not be completed ({type(exc).__name__}: {exc})")
        return EXIT_NOT_RUN
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
    for stream, data in ((sys.stdout, done.stdout), (sys.stderr, done.stderr)):
        stream.flush()
        buf = stream.buffer
        buf.write(data)
        buf.flush()
    if done.stopped is not None:
        _say(f"stopped {args.script}: {done.stopped}")
    if done.output is not None:
        _say(f"files written by the script: {done.output} (removed after {script_box.KEEP_DAYS} days)")
    return done.returncode


def _show(home, ident):
    """One row with the held source, its exact UTF-8 bytes from a checked path."""
    home = Path(home)
    result = next((r for r in skill_scripts.listed(home) if r["id"] == ident), None)
    if result is None:
        raise ValueError("unknown script id: " + ident)
    held = skill_scripts._held(home, result)
    skill_scripts._safe(home, held)
    result["script"] = held.read_bytes().decode("utf-8")
    return result
