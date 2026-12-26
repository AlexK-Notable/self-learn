"""T17 — the hook compiler's pure half (08 §8.1 pins; 02 §1 hook extension).

Deterministic generation of PreToolUse guard scripts from a hook
proposal's structured compile input — ``hook: {tools, path_regex,
deny_message}`` — plus the pinned settings.json snippet and the M3-12
replay machinery. No git, no ledger I/O: the route verb (verbs.py) owns
placement, approval flow, and commits.

Pins implemented here, by row:

- **Filename (M3-6):** ``self-learn-<8hex-id>-<slug>.sh`` — id WITHOUT
  the ``lrn-`` prefix; slug = kebab-case of the first ≤4 Trigger words,
  ``[a-z0-9-]``, ≤32 chars.
- **Snippet template (M3-1/M3-14, literal):** ``"PreToolUse":
  [{"matcher": "Edit|Write", "hooks": [{"type": "command", "command":
  "$HOME/.claude/hooks/<name>"}]}]`` — the matcher is the TOOL-NAME set
  only (``hook.tools`` joined with ``|``); the path regex lives
  exclusively in-script (a path regex in the matcher field never fires).
- **Generated guard shape (ground-truthed against organizer-guard.sh):**
  read the hook JSON from stdin; decide on ``tool_name`` ∈ the pinned
  set plus a path regex applied to the NAMED ``tool_input`` field —
  ``Edit``/``Write`` → ``.tool_input.file_path``, ``Bash`` →
  ``.tool_input.command`` (M3-8; never regex the raw JSON blob); deny =
  exit 2 with a one-line stderr message citing the rule and the record
  id (``self-learn lrn-…: <message>``); allow = exit 0; malformed stdin
  fails closed (ERR trap, the precedent's pattern). One hardening beyond
  the precedent: ``grep -E`` returning ≥2 (regex error) is caught
  explicitly and FAILS CLOSED — inside an ``if`` condition it would
  otherwise fall through to allow.
- **Replay (M3-12):** analyst-authored allow/deny example inputs are run
  against the generated script; the route verb aborts on any mismatch
  BEFORE committing. :func:`replay_examples` is that machinery; the
  per-guard cases ride each proposal.

Determinism is load-bearing: the script text carries no timestamps and
reads no environment, so the bytes the human approved in the proposal
are reproducible from the structured input alone (recompile re-applies
the APPROVED bytes stored on the routing block — never a regeneration
from changed inputs; 08 §8.1 hook-apply pin, with its two exceptions: a
warning hook this compiler would write differently is regenerated, and a
deny guard's older blank-input test is replaced, :func:`updated_deny_script`).
"""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path

from .primitives import names, procs

__all__ = [
    "GUARDABLE_TOOLS",
    "INPUT_FIELD_RE",
    "MCP_TOOL_RE",
    "HOOK_EVENTS",
    "HOOK_MODES",
    "MODE_EVENTS",
    "MODE_MESSAGE_KEY",
    "MODE_VERDICTS",
    "TOOL_FIELDS",
    "WARN_MESSAGE_MAX",
    "WARN_OUTPUT_CAP",
    "COMMAND_VIEW_AWK",
    "COMMAND_VIEW_MAX_BYTES",
    "COMMAND_VIEW_MAX_HIDDEN_FILES",
    "hook_event",
    "hook_field",
    "hook_message",
    "hook_mode",
    "is_mcp_tool",
    "tool_covers",
    "tools_problem",
    "HookCompileError",
    "command_for",
    "command_root",
    "deny_breadth_problem",
    "generate_script",
    "replay_examples",
    "script_for_hook",
    "script_name",
    "settings_snippet",
    "trigger_slug",
    "validate_ere",
    "warn_context",
    "warn_output",
]

#: The built-in tools a guard may decide on — exactly the tools whose
#: ``tool_input`` field is pinned (M3-8). ``Read`` joined on 2026-12-07
#: (S-247): Claude Code hands a PreToolUse hook a Read call's
#: ``tool_input.file_path`` (always absolute) exactly as it does an Edit's
#: or a Write's, so a Read guard is the same path match. Beside these, a
#: guard may name MCP tools (:data:`MCP_TOOL_RE`); every other name is
#: refused at validation: a guard without a named field would have to
#: regex the raw JSON blob, which the pin forbids.
GUARDABLE_TOOLS = ("Edit", "Write", "Bash", "Read")

#: tool_name → the ``tool_input`` key the path regex applies to (M3-8).
TOOL_FIELDS = {"Edit": "file_path", "Write": "file_path", "Bash": "command", "Read": "file_path"}

#: S-247: an MCP tool a guard may name, as Claude Code names it in a hook
#: input (``mcp__<server>__<tool>``), or every tool of one server
#: (``mcp__<server>__.*``, the form Claude Code's own matcher documents).
#: The character set is closed (letters, digits, ``_``, ``-``), so a name is
#: never a shell word, a bash ``case`` glob or a regex beyond the one
#: trailing ``.*``; the in-script ``case`` re-checks the exact name (or the
#: server prefix), so a matcher that over-matches (Claude Code reads a
#: matcher holding ``.`` as an UNANCHORED regex) still allows the extra tools.
MCP_TOOL_RE = re.compile(r"mcp__[A-Za-z0-9_-]+__(?:[A-Za-z0-9_-]+|\.\*)")

#: S-247: the optional ``hook.field`` -- the ONE top-level ``tool_input``
#: key the regex reads for the block's MCP tools (an MCP tool has no pinned
#: field). Absent, the regex reads the MCP tool's own name, so a guard can
#: fire on every call of a tool or a server. A plain jq identifier only, so
#: ``.tool_input.<field>`` is embedded as it is, like the pinned fields.
INPUT_FIELD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

#: The arm key of the MCP tools that read their own name (no ``field``).
_NAME_SOURCE = "\0name"


def is_mcp_tool(tool: object) -> bool:
    """Whether *tool* is an MCP entry a guard may name (:data:`MCP_TOOL_RE`)."""
    return isinstance(tool, str) and MCP_TOOL_RE.fullmatch(tool) is not None


def tools_problem(tools: object, field: object = None) -> str | None:
    """What is wrong with a block's ``tools`` (and its optional ``field``),
    or ``None``: the ONE rule the compiler and the proposal validator share.
    Each tool is a built-in with a pinned field (:data:`GUARDABLE_TOOLS`) or
    an MCP entry (:data:`MCP_TOOL_RE`); no duplicates; ``field`` only beside
    an MCP tool, and a plain identifier."""
    if not isinstance(tools, list) or not tools:
        return "hook.tools must name at least one tool"
    bad = [t for t in tools if not (t in GUARDABLE_TOOLS or is_mcp_tool(t))]
    if bad:
        return (
            f"hook.tools may only name {list(GUARDABLE_TOOLS)} (the tools with a "
            "pinned tool_input field, M3-8) or an MCP tool as mcp__<server>__<tool> "
            f"or mcp__<server>__.* (letters, digits, _ and - only); got {bad}"
        )
    if len(set(tools)) != len(tools):
        return f"hook.tools has duplicates: {tools}"
    if field is not None:
        if not any(is_mcp_tool(t) for t in tools):
            return ("hook.field names the tool_input key read for an MCP tool; "
                    "this block names no MCP tool (a built-in tool's field is pinned)")
        if not isinstance(field, str) or INPUT_FIELD_RE.fullmatch(field) is None:
            return ("hook.field must be one tool_input key: a letter or _, then "
                    f"letters, digits or _ (at most 64 in all), got {field!r}")
    return None


def tool_covers(entry: str, tool_name: object) -> bool:
    """Whether the block's tool *entry* decides a call to *tool_name*: an
    exact name, or for ``mcp__<server>__.*`` any name with that prefix
    (the bash ``case`` glob :func:`_case_pattern` writes)."""
    if not isinstance(tool_name, str):
        return False
    if entry.endswith("__.*") and is_mcp_tool(entry):
        return tool_name.startswith(entry[:-2])
    return tool_name == entry


def _case_pattern(entry: str) -> str:
    """The bash ``case`` pattern for one tool entry: the name itself, or the
    server prefix and ``*`` for ``mcp__<server>__.*``."""
    if entry.endswith("__.*") and is_mcp_tool(entry):
        return entry[:-2] + "*"
    return entry


def _case_arms(tools: list[str], field: str | None, *, warn: bool) -> str:
    """The ``case "$TOOL"`` arms: one per distinct ``tool_input`` field,
    tools grouped (M3-8), in the order the tools are named. S-247: an MCP
    tool reads *field*, or with none its own name (``VALUE=$TOOL``). A block
    of built-in tools gives exactly the bytes it always has."""
    tail = " 2>/dev/null) || exit 0" if warn else ")"
    seen_fields: dict[str, list[str]] = {}
    for tool in tools:
        src = TOOL_FIELDS.get(tool) or field or _NAME_SOURCE
        seen_fields.setdefault(src, []).append(_case_pattern(tool))
    arms = []
    for fld, fld_tools in seen_fields.items():
        if fld == _NAME_SOURCE:
            read = "        VALUE=$TOOL\n"
        else:
            read = f"        VALUE=$(jq -r '.tool_input.{fld} // empty' <<<\"$INPUT\"{tail}\n"
        arms.append(f"    {'|'.join(fld_tools)})\n{read}        ;;")
    return "\n".join(arms)

#: S-73 (FW-161 items 1 and 2): what a hook does when its regex matches.
#: ``deny`` (the default, byte-unchanged) blocks the call: exit 2, a
#: one-line stderr message. ``warn`` lets the call through and hands the
#: model a message instead: exit 0 with one JSON line carrying
#: ``hookSpecificOutput.additionalContext``.
HOOK_MODES = ("deny", "warn")

#: The Claude Code hook events a generated script may register under.
HOOK_EVENTS = ("PreToolUse", "PostToolUse")

#: The events each mode may use. A deny after the call has run means
#: nothing, so ``PostToolUse`` is for ``warn`` only.
MODE_EVENTS = {"deny": ("PreToolUse",), "warn": ("PreToolUse", "PostToolUse")}

#: The hook-block key that carries each mode's message.
MODE_MESSAGE_KEY = {"deny": "deny_message", "warn": "warn_message"}

#: The two example verdicts each mode's replay checks.
MODE_VERDICTS = {"deny": ("allow", "deny"), "warn": ("allow", "warn")}

#: A warn message's own bound (newlines allowed).
WARN_MESSAGE_MAX = 2000

#: The bound on the JSON line a warn script prints, under Claude Code's own
#: cap on hook output (the hand-written precedent, git-stage-status.sh,
#: keeps the same 7,500).
WARN_OUTPUT_CAP = 7500

#: S-133: a Bash command longer than this many characters is matched raw, as
#: before S-133 -- the view below is linear, but a hook runs on every call.
COMMAND_VIEW_MAX_BYTES = 262144

#: How many A2 heredocs (a file written through a quoted heredoc) the
#: command view hides in one command before it gives the raw command back.
#: The awk program carries the same number as ``A2MAX``.
COMMAND_VIEW_MAX_HIDDEN_FILES = 64

#: S-133: the command view a WARNING hook on Bash matches instead of the
#: raw command, so a commit message or a file written through a heredoc
#: that only mentions a pattern no longer fires the warning. POSIX awk, run
#: under ``LC_ALL=C``, reading the command on stdin, one linear pass.
#:
#: Gate r3's rule, the orchestrator's: an EXACT-SHAPE ALLOWLIST. The view
#: hides only:
#:
#: - A1, a message argument: the word after ``-m``, ``-am`` or ``--message``
#:   of ``git commit``, or after ``-t``, ``-b``, ``--title`` or ``--body`` of
#:   ``gh pr|issue create|comment``, when that command's words are the
#:   first words of a segment (no prefix: ``env``, ``sudo``, ``bash -c``,
#:   an assignment) and the argument is exactly one of: a single-quoted
#:   string; a double-quoted string with no ``$``, backtick or backslash; or
#:   the commit idiom ``"$(cat <<'D'`` (or ``<<"D"``, ``<<\D``, ``<<-``), a
#:   newline, the body, a line that is exactly ``D`` (leading tabs only for
#:   ``<<-``), ``)"``. The segment must not pipe on (``|``, ``|&``).
#: - A2, a heredoc written to a file: a segment that is exactly
#:   ``cat > FILE <<'D'``, ``cat >> FILE <<'D'``, ``tee FILE <<'D'`` or
#:   ``tee -a FILE <<'D'`` (a quoted delimiter; FILE one plain word or one
#:   quoted string; nothing after the delimiter word on that line), whose
#:   terminator line is found, and whose FILE's base name appears nowhere
#:   else in the command, before or after (a file written, then run, or
#:   read by a reader started earlier); the rest of the command holds no
#:   glob (``*``, ``?``, ``[``) and no ``$``; and FILE is not one that runs
#:   without being named (a git hook, a ``hooks/`` or ``profile.d/``
#:   directory, a shell startup file such as ``.bashrc`` or ``.profile``).
#:   At most :data:`COMMAND_VIEW_MAX_HIDDEN_FILES` such heredocs are hidden
#:   in one command; one more ends the scan (the RAW command, below). Each
#:   one costs a search of the whole command for its file's name, so
#:   without the bound a command of thousands of them, each to a different
#:   file, took time quadratic in its size (about 2 s at the size cap
#:   under gawk on a desktop, 5 to 9 s on a CI runner).
#:
#: To find those shapes the scan tokenizes a small, exact subset of the
#: shell: words, single quotes, double quotes holding no ``$(``, ``${`` or
#: backtick, backslash escapes, comments, ``; & && | || ( )`` and plain
#: redirections. Anything else anywhere in the command -- a substitution,
#: backticks, ``$'...'``, arithmetic, any other heredoc, a here-string, a
#: process substitution, a ``git``, ``gh``, ``cat`` or ``tee`` redefined
#: in the command (a function, ``alias git=``, ``function gh``), an unterminated
#: quote -- ends the scan, and the view is the RAW
#: command: the behaviour before S-133. No single quote appears in the
#: program, so the generator embeds it as one bash single-quoted word.
COMMAND_VIEW_AWK = r"""
function bail() {
    BAIL = 1
    I = N + 1
}
function newseg() {
    endword()
    WN = 0; CMD = 0; OK = 0; NEXTMSG = 0; HIDSEG = 0
}
function startword() {
    if (INW) return
    INW = 1; WS = I; WPL = 1
}
function endword(    t) {
    if (!INW) return
    INW = 0; WN++; NEXTMSG = 0
    t = substr(S, WS, I - WS)
    if (!WPL) {
        if (!OK) CMD = 0
        return
    }
    if (WN == 1) {
        CMD = (t == "git") ? 1 : ((t == "gh") ? 2 : 0)
    } else if (WN == 2 && !OK) {
        if (CMD == 1 && t == "commit") OK = 1
        else if (!(CMD == 2 && (t == "pr" || t == "issue"))) CMD = 0
    } else if (WN == 3 && !OK) {
        if (CMD == 2 && (t == "create" || t == "comment")) OK = 1
        else CMD = 0
    } else if (OK) {
        if (CMD == 1 && (t == "-m" || t == "-am" || t == "--message")) NEXTMSG = 1
        if (CMD == 2 && (t == "-t" || t == "-b" || t == "--title" || t == "--body")) NEXTMSG = 1
    }
}
function term(e) {
    return e > N || index(" \t\n;&|)<>", substr(S, e, 1)) > 0
}
function catdoc(    j, q, d, strip, k, line, cmp) {
    if (substr(S, I + 1, 5) != "$(cat") return 0
    j = I + 6
    while (j <= N && index(" \t", substr(S, j, 1)) > 0) j++
    if (substr(S, j, 2) != "<<") return 0
    j += 2; strip = 0
    if (substr(S, j, 1) == "-") { strip = 1; j++ }
    while (j <= N && index(" \t", substr(S, j, 1)) > 0) j++
    q = substr(S, j, 1)
    if (q == "\047" || q == "\"") j++
    else if (q == "\\") { j++; q = "" }
    else return 0
    k = j
    while (k <= N && substr(S, k, 1) ~ /[A-Za-z0-9_]/) k++
    if (k == j) return 0
    d = substr(S, j, k - j)
    if (q != "") { if (substr(S, k, 1) != q) return 0; k++ }
    if (substr(S, k, 1) != "\n") return 0
    CDBS = k + 1; j = CDBS
    while (j <= N) {
        k = j
        while (k <= N && substr(S, k, 1) != "\n") k++
        line = substr(S, j, k - j); cmp = line
        if (strip) sub(/^\t+/, "", cmp)
        if (cmp == d) break
        j = k + 1
    }
    if (substr(S, k, 3) != "\n)\"") return 0
    CDLINE = line
    return k + 3
}
function trymsg(    c, k, e, plain) {
    c = substr(S, I, 1)
    if (c == "\047") {
        k = I + 1
        while (k <= N && substr(S, k, 1) != "\047") k++
        if (k > N || !term(k + 1)) return 0
        OUT = OUT "\047\047"; e = k + 1
    } else {
        e = catdoc()
        if (e) {
            if (!term(e)) return 0
            OUT = OUT substr(S, I, CDBS - I) CDLINE "\n)\""
        } else {
            k = I + 1; plain = 1
            while (k <= N && substr(S, k, 1) != "\"") {
                if (index("$`\\", substr(S, k, 1)) > 0) plain = 0
                k++
            }
            if (k > N || !plain || !term(k + 1)) return 0
            OUT = OUT "\"\""; e = k + 1
        }
    }
    I = e; WN++; NEXTMSG = 0; HIDSEG = 1
    return 1
}
function lineinfo(    k, line) {
    LS = I
    while (LS > 1 && substr(S, LS - 1, 1) != "\n") LS--
    k = I
    while (k <= N && substr(S, k, 1) != "\n") k++
    LE = k
    line = substr(S, LS, LE - LS)
    A2AT = match(line, A2RE) ? LS + RSTART - 1 : 0
}
function a2(    t, d, base, j, k, line, rest) {
    if (I > LE) lineinfo()
    if (I != A2AT) return 0
    if (A2N >= A2MAX) { bail(); return 0 }
    t = substr(S, I, LE - I)
    d = t; sub(/.*<</, "", d); gsub(/[ \t\047"\\]/, "", d)
    sub(A2CMD, "", t); sub(/[ \t]+<<.*$/, "", t); gsub(/[\047"]/, "", t)
    base = t; sub(/.*\//, "", base)
    if (base == "") return 0
    j = LE + 1
    while (j <= N) {
        k = j
        while (k <= N && substr(S, k, 1) != "\n") k++
        line = substr(S, j, k - j)
        if (line == d) break
        j = k + 1
    }
    if (j > N) return 0
    rest = substr(S, 1, I - 1) substr(S, k)
    if (index(rest, base) > 0 || rest ~ /[*?$]/ || index(rest, "[") > 0) return 0
    if (t ~ /(^|\/)(\.git|\.husky|hooks|profile\.d|\.config\/(fish|bash|zsh))\//) return 0
    if (base ~ /^\.[A-Za-z0-9_.-]*(rc|profile|env|login|logout)$/ || base ~ /\.fish$/) return 0
    OUT = OUT substr(S, I, LE - I) "\n" line
    I = k; A2N++
    return 1
}
function lex(    c, d, k) {
    while (I <= N) {
        c = substr(S, I, 1); d = substr(S, I + 1, 1)
        if (c == " " || c == "\t") { endword(); OUT = OUT c; I++; continue }
        if (c == "\n" || c == ";" || c == ")") { newseg(); OUT = OUT c; I++; continue }
        if (c == "&") {
            if (d == ">") {
                endword(); OUT = OUT "&>"; I += 2
                if (substr(S, I, 1) == ">") { OUT = OUT ">"; I++ }
                continue
            }
            newseg(); OUT = OUT c; I++; continue
        }
        if (c == "|") {
            if (d != "|" && HIDSEG) { bail(); return }
            newseg(); OUT = OUT c; I++; continue
        }
        if (c == "(") {
            if (d == "(") { bail(); return }
            newseg(); OUT = OUT c; I++; continue
        }
        if (c == "<" || c == ">") {
            endword()
            if (c == "<" && d == "<") { bail(); return }
            OUT = OUT c; I++
            if (d != "" && index((c == ">") ? ">&|" : "&>", d) > 0) { OUT = OUT d; I++ }
            if (substr(S, I, 1) == "(") { bail(); return }
            continue
        }
        if (c == "`") { bail(); return }
        if (c == "#" && !INW) {
            k = I
            while (k <= N && substr(S, k, 1) != "\n") k++
            OUT = OUT substr(S, I, k - I); I = k
            continue
        }
        if (c == "\\" && d == "\n") {
            OUT = OUT c d; I += 2
            if (INW) WPL = 0
            continue
        }
        if (!INW) {
            if (NEXTMSG && (c == "\047" || c == "\"") && trymsg()) continue
            if (WN == 0 && (c == "c" || c == "t") && a2()) continue
        }
        startword()
        if (c == "\047") {
            k = I + 1
            while (k <= N && substr(S, k, 1) != "\047") k++
            if (k > N) { bail(); return }
            WPL = 0; OUT = OUT substr(S, I, k - I + 1); I = k + 1
            continue
        }
        if (c == "\"") {
            k = I + 1
            while (k <= N) {
                c = substr(S, k, 1)
                if (c == "\"") break
                if (c == "`") { bail(); return }
                if (c == "$" && (substr(S, k + 1, 1) == "(" || substr(S, k + 1, 1) == "{")) { bail(); return }
                if (c == "\\") k++
                k++
            }
            if (k > N) { bail(); return }
            WPL = 0; OUT = OUT substr(S, I, k - I + 1); I = k + 1
            continue
        }
        if (c == "$") {
            if (d != "" && index("({\047\"", d) > 0) { bail(); return }
            WPL = 0; OUT = OUT c; I++
            continue
        }
        if (c == "\\") {
            WPL = 0; OUT = OUT c d; I += 2
            continue
        }
        OUT = OUT c; I++
    }
}
BEGIN {
    RS = "\001"
    A2MAX = 64
    FILEW = "([^ \t\n\047\"\\\\$`<>|;&()#]+|\047[^\047\n]*\047|\"[^\"$`\\\\\n]*\")"
    DELIMQ = "(\047[A-Za-z0-9_]+\047|\"[A-Za-z0-9_]+\"|\\\\[A-Za-z0-9_]+)"
    A2CMD = "^(cat[ \t]+>>?[ \t]*|tee([ \t]+-a)?[ \t]+)"
    REDEF = "(^|[^A-Za-z0-9_.-])(git|gh|cat|tee)[ \t]*[(]|(git|gh|cat|tee)=|function[ \t]+(git|gh|cat|tee)([^A-Za-z0-9_.-]|$)"
    A2RE = "(cat[ \t]+>>?[ \t]*|tee([ \t]+-a)?[ \t]+)" FILEW "[ \t]+<<[ \t]*" DELIMQ "[ \t]*$"
}
{ BUF = (NR == 1) ? $0 : BUF RS $0 }
END {
    S = BUF; N = length(S); I = 1; OUT = ""; BAIL = 0; LE = 0
    INW = 0; WN = 0; CMD = 0; OK = 0; NEXTMSG = 0; HIDSEG = 0; A2N = 0
    if (S ~ REDEF) BAIL = 1
    else lex()
    endword()
    if (BAIL) printf "%s\n", S
    else printf "%s\n", OUT
}
"""


#: Decision 180 (the orchestrator's, lane w5-activation): every generated
#: script pins one locale, so bash's ``[[:space:]]`` test, jq and grep
#: decide as under ``C.UTF-8`` whatever locale Claude Code hands the hook,
#: which is how :mod:`hook_rules` (the native evaluator) decides. Under the
#: caller's ``en_US.UTF-8`` a range such as ``[a-z]`` also matched ``é``;
#: under ``LC_ALL=C`` a ``.`` matched one byte of it.
SCRIPT_LOCALE = "C.UTF-8"


#: M-G: `grep -qE` against an empty stdin is a pattern-syntax check only
#: with no data to scan. Five seconds (the bound for quick Git checks too)
#: catches a genuine hang without pressuring routine work.
VALIDATE_ERE_TIMEOUT_S = 5.0


#: bash reports and sets its address-space limit in KiB. Keep any tighter
#: inherited limit. Run this in a child so jq and the caller keep theirs.
GREP_MEMORY_KIB = 128 * 1024
# Prove that a child can set the limit and run a fixed one-byte match
# before applying it to a caller's pattern. A shell with a large locale
# mapping can fail after ulimit succeeds but before exec starts grep.
# Keep that probe in its own subshell and never retry the caller's match.
_GREP_LIMIT = (
    'current=$(ulimit -Sv 2>/dev/null) || current=; '
    f'if [[ "$current" == unlimited ]] || (( current > {GREP_MEMORY_KIB} )); then '
    'if { ( builtin ulimit -Sc 0 || :; '
    f'ulimit -Sv {GREP_MEMORY_KIB} && exec grep -qx -- x <<< x ); }} '
    '>/dev/null 2>&1; then '
    f'ulimit -Sv {GREP_MEMORY_KIB} 2>/dev/null || :; fi; fi; '
    'exec grep "$@"'
)
# The locale probe uses this function, so define it before the pin. Use the
# existing blank line above set/trap to keep diagnostics' line numbers stable.
_GREP_FUNCTION = 'grep() ( ' + _GREP_LIMIT + '; )\n'
GREP_MEMORY_REFUSAL = "the pattern needs more memory than a guard may use"


def run_guard_grep(
    args: list[str],
    *,
    input: str | bytes,
    env: dict[str, str] | None = None,
    timeout: float = VALIDATE_ERE_TIMEOUT_S,
):
    """Run the same capped grep as a generated guard, with bounded cleanup."""
    child_env = dict(os.environ if env is None else env)
    child_env.pop("BASH_ENV", None)
    if env is None:
        child_env["LC_ALL"] = SCRIPT_LOCALE
    return procs.run_bounded(
        ["bash", "-c", _GREP_LIMIT, "guard-grep", *args],
        input=input, env=child_env, timeout=timeout,
    )


#: The lines both emitters put after the ERR trap, before the jq check
#: and ``INPUT=$(cat)``. ``2>/dev/null`` keeps bash's own
#: "cannot change locale" warning off stderr; the probe then sees the plain
#: ``C`` locale (``é`` is two bytes there, so ``^.$`` counts 0 lines) and the
#: script takes its fallback branch: a deny guard fails closed with its
#: :data:`LOCALE_FAILURE` line, a warning stays silent. The probe cannot
#: trip the ERR trap: a command substitution does not inherit it (no
#: ``set -E``) and the test sits behind ``||``. ``{fail}`` is that branch.
#: The probe sends ``é`` as one complete line (POSIX leaves a last line
#: without its newline unspecified for grep), the same input as
#: :func:`locale_problem`, so the doctor and the guard test the same thing.
_LOCALE_PIN = (
    "# One locale whatever the caller's: bash's [[:space:]] test, jq and grep\n"
    "# decide as under " + SCRIPT_LOCALE + ", as self-learn's native rule evaluator does.\n"
    "# A host without that locale cannot decide the same way: {verdict}.\n"
    "export LC_ALL=" + SCRIPT_LOCALE + " 2>/dev/null\n"
    "[ \"$(printf 'é\\n' | grep -c '^.$' 2>/dev/null)\" = 1 ] || {fail}\n"
)


def _locale_pin(record_id: str, mode: str) -> str:
    """The :data:`_LOCALE_PIN` lines for one script."""
    if mode == "warn":
        return _LOCALE_PIN.format(verdict="stay silent", fail="exit 0")
    return _LOCALE_PIN.format(
        verdict="fail closed",
        fail=(
            "{\n"
            f'    echo "self-learn {record_id}: {LOCALE_FAILURE} — failing closed" >&2\n'
            "    exit 2\n"
            "}"
        ),
    )


#: What a pinned guard says when its locale probe fails (fix round 1, m2):
#: the prerequisite by name, never the generic "guard regex failed".
LOCALE_FAILURE = (
    "this host's grep cannot match under " + SCRIPT_LOCALE
    + " (the locale is missing, or grep is not multibyte-aware)"
)

#: The pin's own export line: a script that carries it needs the probe to pass.
LOCALE_PIN_LINE = "export LC_ALL=" + SCRIPT_LOCALE + " 2>/dev/null\n"


def locale_problem() -> str | None:
    """Run the pinned scripts' own probe here (Linux; fix round 1, m1/m2):
    ``None`` when ``grep`` under ``LC_ALL=C.UTF-8`` reads ``é`` as one
    character, else why not. Every pinned guard on a host that fails it
    takes its fallback branch on every call (a deny guard blocks, a warning
    is silent)."""
    try:
        proc = run_guard_grep(["-c", "^.$"], input="é\n".encode("utf-8"))
    except procs.BoundedTimeout:
        return f"grep did not finish within {VALIDATE_ERE_TIMEOUT_S:g}s"
    except OSError as exc:
        return f"grep cannot run ({exc})"
    if proc.stdout.strip() != b"1":
        return LOCALE_FAILURE
    return None


def previous_emitter_script(script: str, record_id: str, mode: str) -> str | None:
    """The generated bytes before decision 180's locale pin, including
    removal of the later grep wrapper. Return None if the pin is absent."""
    pin = _locale_pin(record_id, mode)
    if script.count(pin) != 1:
        return None
    return pre_ceiling_script(script).replace(pin, "", 1)


#: A deny guard's test for a blank input (finding UI-B10). The regex match
#: stops at the first character that is not whitespace. The test it replaced
#: rewrote the whole input without its spaces, which took seconds on a Write
#: of 256 KB with a space every few characters. The reason stands here and not
#: in the script, whose line count must not change: guards placed before this
#: get the one line replaced (:func:`updated_deny_script`), and their ERR trap
#: and the rule evaluator name script lines by number.
_DENY_BLANK_TEST = 'if [[ ! "$INPUT" =~ [^[:space:]] ]]; then'
_DENY_BLANK_TEST_BEFORE = 'if [[ -z "${INPUT//[[:space:]]/}" ]]; then'


def _deny_blank_check(record_id: str, test: str) -> str:
    """A deny guard's lines that read stdin and fail closed on a blank
    input, with *test* as the condition. Every emitter so far wrote exactly
    these lines around it."""
    return f"""INPUT=$(cat)
# Empty stdin is malformed input, not "no tool" — fail closed. (jq exits 0
# with no output on empty input, which would otherwise fall through to
# the allow arm below.)
{test}
    echo "self-learn {record_id}: empty hook input — failing closed" >&2
    exit 2
fi
"""


def previous_blank_test_script(script: str, record_id: str, mode: str) -> str | None:
    """*script*, a generated deny guard, with the blank-input test the
    emitter wrote before UI-B10. ``None`` for a warning hook, whose older
    form is regenerated whole."""
    now = _deny_blank_check(record_id, _DENY_BLANK_TEST)
    if mode == "warn" or script.count(now) != 1:
        return None
    return script.replace(now, _deny_blank_check(record_id, _DENY_BLANK_TEST_BEFORE))


def pre_ceiling_script(script: str) -> str:
    """The same locale-pinned script as emitted before the grep ceiling."""
    # The wrapper replaces the blank line above set/trap, with no other
    # changes. Replace only there, even when a pattern contains its text.
    setup = "set -uo pipefail\n"
    return script.replace(_GREP_FUNCTION + setup, "\n" + setup, 1)


def earlier_emitter_scripts(script: str, record_id: str, mode: str) -> list[str]:
    """Every form an earlier emitter gave the hook block that *script*, the
    current emitter's bytes, was made from: without the grep ceiling, the
    locale pin or the newer deny blank-input test. A stored script equal
    to one of them is a guard self-learn wrote byte for byte."""
    uncapped = pre_ceiling_script(script)
    older = previous_blank_test_script(uncapped, record_id, mode)
    forms = [uncapped] if older is None else [uncapped, older]
    unpinned = [previous_emitter_script(form, record_id, mode) for form in forms]
    return [form for form in [*forms, *unpinned] if form is not None and form != script]


def updated_deny_script(script: str, record_id: str, name: str) -> str:
    """*script*, the stored bytes of the deny guard *name* of *record_id*,
    with the older blank-input test replaced by the current one and every
    other byte kept. This is the only change self-learn makes to a deny
    guard's approved bytes (08 §8.1 M3-2): any other difference from the
    current emitter is no reason to touch it, so a script without the older
    test is returned as it is. Raises :class:`HookCompileError` when the
    older test is there but the script is not this record's deny guard, or
    the test is not the one line in the generator's own place."""
    if _DENY_BLANK_TEST_BEFORE not in script:
        return script
    now = _deny_blank_check(record_id, _DENY_BLANK_TEST)
    before = _deny_blank_check(record_id, _DENY_BLANK_TEST_BEFORE)
    if f"\n{now}" in script:
        return script  # up to date; the older text is in its pattern or message
    header = f"# {name} — PreToolUse guard, generated by self-learn from {record_id}."
    if script.split("\n", 2)[1:2] != [header]:
        raise HookCompileError(f"its stored script is not the deny guard {name} of {record_id}")
    found = script.count(_DENY_BLANK_TEST_BEFORE)
    if found != 1 or f"\n{before}" not in script:
        raise HookCompileError(
            f"its stored script holds the older blank-input test {found} time(s), not once "
            "in the place self-learn writes it"
        )
    return script.replace(before, now)


def hook_mode(hook: dict) -> str:
    """The block's mode; a block (or an old placed hook's routing.hook)
    that records none is ``deny``."""
    return hook.get("mode") or "deny"


def hook_event(hook: dict) -> str:
    """The block's event; one that records none is ``PreToolUse``."""
    return hook.get("event") or "PreToolUse"


def hook_message(hook: dict) -> str:
    """The block's message, read from its mode's key."""
    return str(hook.get(MODE_MESSAGE_KEY.get(hook_mode(hook), "deny_message")) or "")

_SLUG_WORD_RE = re.compile(r"[a-z0-9]+")


class HookCompileError(Exception):
    """The structured compile input violates a §8.1 pin."""


def trigger_slug(trigger: str) -> str:
    """M3-6 slug: kebab-case of the first ≤4 Trigger words, charset
    ``[a-z0-9-]``, ≤32 chars. Refuses a trigger with no sluggable words —
    a Trigger that yields none is not a firing condition (doctrine §6)."""
    words = _SLUG_WORD_RE.findall(trigger.lower())[:4]
    slug = "-".join(words)[:32].strip("-")
    if not slug:
        raise HookCompileError(
            f"cannot derive a slug from trigger {trigger!r} — no [a-z0-9] words"
        )
    return slug


def _id8(record_id: str) -> str:
    """The 8-hex id without the ``lrn-`` prefix (M3-6)."""
    return record_id.removeprefix("lrn-")


def script_name(record_id: str, trigger: str) -> str:
    return f"self-learn-{_id8(record_id)}-{trigger_slug(trigger)}.sh"


def command_root(claude_dir: Path | None) -> str:
    """13 §7.4 fold r1, D-d (Astra 7 — a registered command must name
    the directory the symlink actually went into): the portable
    ``$HOME/.claude`` form when ``claude_dir`` is ``None`` or the
    default runtime directory (no ``SELF_LEARN_CLAUDE_DIR`` override —
    matches the spec snippet and the doctor's own basename-only
    detection either way); the literal ``claude_dir`` path otherwise,
    so an OVERRIDE runtime directory's own registered command names
    where the symlink really lives rather than a ``$HOME`` form that
    resolves somewhere else entirely on that machine. Compares against
    ``Path("~/.claude").expanduser()`` freshly on every call (never
    cached at import time) so a test that points ``$HOME`` itself at a
    scratch directory can exercise the default branch without ever
    reading or writing the real ``~/.claude``."""
    if claude_dir is None:
        return "$HOME/.claude"
    default = names.claude_root(use="default")
    if claude_dir == default:
        return "$HOME/.claude"
    return str(claude_dir)


def _absolute(p: Path) -> Path:
    """*p*, anchored to an absolute path WITHOUT resolving symlinks
    (fold r2, item E / Astra 13's relative-override half): a plain
    ``Path.cwd() / p`` join for a relative path, never
    ``Path.resolve()`` — resolving would chase a symlink component and
    could name a REAL path different from the one
    :func:`hook_activation.activate`/``.deactivate`` actually placed
    the guard symlink under (those functions anchor ``claude_dir`` the
    SAME way, once, at their own entry point — see their docstrings),
    which would make the registered command point somewhere the
    symlink itself does not live."""
    p = p.expanduser()
    return p if p.is_absolute() else Path.cwd() / p


def command_for(name: str, claude_dir: Path | None) -> str:
    """The exact command string a registration for hook ``name`` under
    ``claude_dir`` names — :func:`command_root`'s D-d root selection,
    plus fold r2, item E (Astra 13): the portable default
    (``$HOME/.claude/...``) is NEVER shell-quoted — a shell must still
    expand ``$HOME``; single-quoting it would break that expansion
    outright — emitted byte-identical to before this fold. An OVERRIDE
    directory is anchored to an absolute path (:func:`_absolute` — a
    relative ``SELF_LEARN_CLAUDE_DIR`` must still name where the
    symlink really is, regardless of the current process's cwd at
    doctor-check time) and the WHOLE command (root + ``/hooks/`` +
    name) is emitted as ONE shell argument via ``shlex.quote`` — a
    directory containing a space or any other shell metacharacter
    still names exactly the placed symlink when Claude Code's own
    shell invokes it. ``shlex.quote`` is a no-op (returns the string
    unchanged, no quotes added) for any path built only from the
    "safe" charset (letters, digits, ``@%+=:,./-``), so every existing
    override path used in this tree's own tests is unaffected."""
    root = command_root(claude_dir)
    if claude_dir is None or root == "$HOME/.claude":
        return f"{root}/hooks/{name}"
    resolved_root = str(_absolute(Path(claude_dir)))
    return shlex.quote(f"{resolved_root}/hooks/{name}")


def settings_snippet(
    tools: list[str],
    name: str,
    claude_dir: Path | None = None,
    event: str = "PreToolUse",
) -> str:
    """The M3-1 literal registration snippet. The matcher is the tool-name
    set ONLY (M3-14) — ``hook.tools`` joined with ``|``; the path regex
    lives exclusively in-script. ``event`` (S-73) is the hook event the
    entry registers under — ``PreToolUse`` unless a warning hook names
    ``PostToolUse``; the default keeps every deny snippet byte-identical.
    ``claude_dir`` (D-d, default ``None``)
    selects the command's root via :func:`command_for` — every route-
    time caller leaves it ``None`` (the printed two-step snippet stays
    the portable ``$HOME`` form, unchanged from before this amendment);
    only :mod:`hook_activation` ever passes a resolved directory, at
    the moment it actually writes the command into ``settings.json``."""
    matcher = "|".join(tools)
    command = command_for(name, claude_dir)
    if event not in HOOK_EVENTS:
        raise HookCompileError(f"event must be one of {list(HOOK_EVENTS)}, got {event!r}")
    hooks = json.dumps([{"type": "command", "command": command}])
    return f'{json.dumps(event)}: [{{"matcher": {json.dumps(matcher)}, "hooks": {hooks}}}]'


def validate_ere(pattern: str) -> str | None:
    """Validate ``pattern`` against the ENGINE that will run it — grep -E
    on this machine, not Python's ``re`` approximation. Returns the error
    text, or None when the pattern is usable. (grep exits 1 for
    "no match", ≥2 for a broken pattern; a `grep -qE` that somehow wedges
    on a pathological pattern — M-G's ``VALIDATE_ERE_TIMEOUT_S`` bound —
    is reported the same way, as a rejected pattern, rather than
    propagating a bounded-child exception through a validator whose whole
    contract is "return the problem, or None.")

    Fix round 1 (m1): grep runs in the locale every generated guard pins
    (:data:`SCRIPT_LOCALE`, decision 180), never the caller's, so a range
    such as ``[a-Z]`` is judged as the guard will read it; a host whose
    grep cannot match under that locale is named as such, never reported
    as a bad pattern. On native Windows no program is spawned: the
    pattern is compiled by the rule evaluator, the engine that runs it
    there (M3)."""
    if os.name == "nt":
        from . import hook_rules

        try:
            hook_rules.compile_pattern(pattern)
        except hook_rules.RuleError as exc:
            return " ".join(str(exc).split())
        return None
    unusable = locale_problem()
    if unusable is not None:
        return f"cannot check the pattern: {unusable}, and every guard needs it"
    try:
        proc = run_guard_grep(["-qE", "--", pattern], input="")
    except procs.BoundedTimeout:
        return f"grep -E did not finish within {VALIDATE_ERE_TIMEOUT_S:g}s — pattern rejected"
    if proc.returncode not in (0, 1):
        if any(line.casefold().endswith(": memory exhausted") for line in proc.stderr.splitlines()):
            return GREP_MEMORY_REFUSAL
        return (proc.stderr.strip() or "grep -E rejected the pattern").splitlines()[0]
    return None


def matches_empty(pattern: str) -> bool:
    """Whether the ERE matches an empty value, judged by the engine that
    runs it (`grep -E` under :data:`SCRIPT_LOCALE`; the rule evaluator on
    native Windows). An empty line is the input: grep reads no line at all
    from an empty one. Anything that cannot be judged reads as False; the
    pattern's own validation (:func:`validate_ere`) reports it."""
    if os.name == "nt":
        from . import hook_rules

        try:
            return bool(hook_rules.compile_pattern(pattern).search(""))
        except Exception:  # noqa: BLE001 -- validate_ere names a bad pattern
            return False
    if locale_problem() is not None:
        return False
    try:
        proc = run_guard_grep(["-qE", "--", pattern], input="\n")
    except procs.BoundedTimeout:
        return False
    return proc.returncode == 0


def _watched_value(tools: list[str], field: str | None, example: object) -> object:
    """The value a guard over *tools* would match for *example*: the pinned
    ``tool_input`` field of the built-in tool it names, the block's
    ``field`` for an MCP tool, or the MCP tool's own name when the block
    names no field; ``None`` when no tool of the block covers it."""
    if not isinstance(example, dict):
        return None
    name = example.get("tool_name")
    tool_input = example.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    for entry in tools:
        if not tool_covers(entry, name):
            continue
        if entry in TOOL_FIELDS:
            return tool_input.get(TOOL_FIELDS[entry])
        return tool_input.get(field) if field else name
    return None


def deny_breadth_problem(hook: dict, examples: dict) -> str | None:
    """S-247 fix round (blind review MINOR-2): why a NEW deny guard is too
    broad to place, or ``None``. A deny guard blocks a tool call outright,
    so what it may not match is bounded by two checks the code can make:

    * its pattern must not match an empty value (``x*``, ``^``, ``(a|)``):
      such a pattern matches every call's value;
    * it must carry at least one ``allow`` example whose watched value (the
      field the guard reads) is not empty -- the replay then shows a real
      call it lets through. Without one, an allow set of empty inputs (which
      every guard lets through unread) vouches for a pattern like ``.``
      that denies every Read in every session.

    A warning guard never blocks, so it is not bounded here. Placed guards
    are never re-judged: this runs where a guard is about to be placed."""
    if hook_mode(hook) != "deny":
        return None
    pattern = hook.get("path_regex")
    if isinstance(pattern, str) and matches_empty(pattern):
        return (
            f"hook.path_regex {pattern!r} matches an empty value, so it would deny every call "
            "of its tools: a deny guard's pattern must name what it blocks"
        )
    tools = [t for t in hook.get("tools") or [] if isinstance(t, str)]
    field = hook_field(hook)
    allows = examples.get("allow") if isinstance(examples, dict) else None
    for example in allows if isinstance(allows, list) else []:
        value = _watched_value(tools, field, example)
        if value is not None and value != "":
            return None
    return (
        "a deny guard needs at least one `allow` example whose watched value is not empty "
        "(a real command, path or field the guard reads and lets through), so the replay "
        "shows what it does NOT block"
    )


def _sq(text: str) -> str:
    """Embed ``text`` in a bash single-quoted string."""
    return "'" + text.replace("'", "'\\''") + "'"


def _validate_inputs(
    record_id: str,
    tools: list[str],
    path_regex: str,
    deny_message: str,
    *,
    mode: str = "deny",
    event: str = "PreToolUse",
    field: str | None = None,
) -> None:
    if mode not in HOOK_MODES:
        raise HookCompileError(f"hook.mode must be one of {list(HOOK_MODES)}, got {mode!r}")
    if event not in MODE_EVENTS[mode]:
        raise HookCompileError(
            f"a {mode} hook runs on {' or '.join(MODE_EVENTS[mode])} only, got {event!r}"
        )
    problem = tools_problem(list(tools) if isinstance(tools, (list, tuple)) else tools, field)
    if problem is not None:
        raise HookCompileError(problem)
    if not path_regex or not path_regex.strip():
        raise HookCompileError("hook.path_regex must be non-empty")
    if mode == "warn":
        if not deny_message.strip() or len(deny_message) > WARN_MESSAGE_MAX:
            raise HookCompileError(
                f"hook.warn_message must be non-empty text of at most "
                f"{WARN_MESSAGE_MAX} characters (S-73)"
            )
    elif "\n" in deny_message or not deny_message.strip():
        raise HookCompileError(
            "hook.deny_message must be non-empty and one line — the pinned "
            "deny is a ONE-line stderr message (08 §8.1)"
        )
    if not re.fullmatch(r"lrn-[0-9a-f]{8}", record_id):
        raise HookCompileError(f"not a record id: {record_id!r}")


def generate_script(
    record_id: str,
    trigger: str,
    tools: list[str],
    path_regex: str,
    deny_message: str,
    *,
    mode: str = "deny",
    event: str = "PreToolUse",
    field: str | None = None,
) -> str:
    """The deterministic guard script (08 §8.1 Generated-guard-shape pin).

    Byte-stable for identical inputs: no timestamps, no environment reads.

    S-73: *deny_message* is the block's message whatever its mode (the
    parameter keeps its name so every deny caller is unchanged). Placed
    guards are re-derived and byte-compared (verbs m-5); ``mode: warn``
    produces :func:`_warn_script`.
    """
    _validate_inputs(record_id, tools, path_regex, deny_message, mode=mode, event=event,
                     field=field)
    if mode == "warn":
        return _warn_script(record_id, trigger, tools, path_regex, deny_message, event,
                            field=field)
    name = script_name(record_id, trigger)
    matcher = "|".join(tools)

    # One case arm per distinct tool_input field, tools grouped (M3-8);
    # S-247: an MCP tool reads hook.field, or its own name.
    case_arms = _case_arms(tools, field, warn=False)

    regex_sq = _sq(path_regex)
    deny_line = _sq(prefixed_message(record_id, deny_message))
    locale_pin = _locale_pin(record_id, "deny")

    return f"""#!/usr/bin/env bash
# {name} — PreToolUse guard, generated by self-learn from {record_id}.
# Register manually in ~/.claude/settings.json (matcher: "{matcher}");
# the symlink into ~/.claude/hooks/ materializes via ./install.sh.
# NEVER hand-edit this file — supersede the record instead (08 §8.1
# rollback pin); a hand edit silently drifts from its record.
# DENY = exit 2 (stderr shown) · ALLOW = exit 0 · malformed input FAILS
# CLOSED (precedent: universal-directory-organizer/organizer-guard.sh).
{_GREP_FUNCTION}set -uo pipefail
trap 'echo "self-learn {record_id}: guard error on line $LINENO — failing closed" >&2; exit 2' ERR
{locale_pin}
if ! command -v jq &>/dev/null; then
    echo "self-learn {record_id}: jq required but not found — failing closed" >&2
    exit 2
fi

{_deny_blank_check(record_id, _DENY_BLANK_TEST)}TOOL=$(jq -r '.tool_name // empty' <<<"$INPUT")

case "$TOOL" in
{case_arms}
    *)
        # Not a guarded tool — the matcher should prevent this; allow.
        trap - ERR
        exit 0
        ;;
esac

# Named field absent/empty: nothing to match against — allow (precedent).
if [[ -z "$VALUE" ]]; then
    trap - ERR
    exit 0
fi

# Pre-flight the pattern itself: grep -E rc ≥ 2 = broken regex. Inside an
# `if` a grep error would fall through to ALLOW — catch it and fail closed.
PROBE_RC=0
grep -qE -- {regex_sq} <<<"" || PROBE_RC=$?
if [[ "$PROBE_RC" -ge 2 ]]; then
    echo "self-learn {record_id}: guard regex is invalid — failing closed" >&2
    exit 2
fi

MATCH_RC=0
grep -qE -- {regex_sq} <<<"$VALUE" || MATCH_RC=$?
if [[ "$MATCH_RC" -eq 0 ]]; then
    echo {deny_line} >&2
    exit 2
fi
if [[ "$MATCH_RC" -ge 2 ]]; then
    echo "self-learn {record_id}: guard regex failed — failing closed" >&2
    exit 2
fi

trap - ERR
exit 0
"""


def prefixed_message(record_id: str, message: str) -> str:
    """*message* behind ONE ``self-learn <record_id>: `` prefix, so the model
    can name the lesson a guard or warning came from.

    Congruence n5 (attention round): a stored message that already begins
    with that exact prefix (the deciding agent wrote it in) is stripped of
    it once before the prefix is added, so the guard never says
    ``self-learn lrn-…: self-learn lrn-…: …``. Only one leading copy is
    stripped, and only this record's own id."""
    prefix = f"self-learn {record_id}: "
    if message.startswith(prefix):
        message = message[len(prefix):]
    return f"{prefix}{message}"


def warn_context(record_id: str, message: str) -> str:
    """The text a warning hands the model: the block's message behind the
    same ``self-learn lrn-…:`` prefix a deny message carries
    (:func:`prefixed_message`), so the model can name the lesson it came
    from."""
    return prefixed_message(record_id, message)


def warn_output(event: str, record_id: str, message: str) -> str:
    """The one JSON line a warn script prints on a match: Claude Code
    hands ``additionalContext`` (:func:`warn_context`) to the model
    (verified live on 2.1.284 for both events, misc probe 2026-09-28).
    ``ensure_ascii=False`` keeps a multibyte message near its own size
    rather than six bytes a character. The generator and the replay both
    build it here."""
    context = warn_context(record_id, message)
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _warn_script(
    record_id: str,
    trigger: str,
    tools: list[str],
    path_regex: str,
    message: str,
    event: str,
    *,
    field: str | None = None,
) -> str:
    """S-73: the warning script. The same input handling as the deny
    guard — the tool name, the NAMED ``tool_input`` field (M3-8), the ERE
    through ``grep -E`` — but it FAILS OPEN: a missing jq, empty or
    malformed stdin, a regex error, or any other error exits 0 and prints
    nothing. A warning must never block a call. On a match it prints
    :func:`warn_output` and exits 0; on no match it exits 0, silent.

    The JSON line is built here, at generation, and embedded as one
    single-quoted literal (the deny guard's quoting), so the script needs
    no jq to print it and its bytes stay deterministic.

    S-133: when ``tools`` names Bash, the command is matched through
    :data:`COMMAND_VIEW_AWK`, which hides only the exact allowlisted shapes
    (a commit or gh message argument, a heredoc written to a file) and
    leaves every other command raw; any trouble there matches the raw
    text, as before.
    A deny guard never gets the view: quoting must not get a command past
    a guard, so a deny guard keeps matching the raw command, false
    positives included."""
    output = warn_output(event, record_id, message)
    if len(output.encode("utf-8")) > WARN_OUTPUT_CAP:
        raise HookCompileError(
            f"the warning's JSON line is {len(output.encode('utf-8'))} bytes — "
            f"over the {WARN_OUTPUT_CAP}-byte hook output cap; shorten warn_message"
        )
    name = script_name(record_id, trigger)
    matcher = "|".join(tools)
    case_arms = _case_arms(tools, field, warn=True)
    regex_sq = _sq(path_regex)
    output_sq = _sq(output)
    # S-133: only Bash commands are matched through the command view.
    # The view does not apply to file paths.
    view_block = ""
    if "Bash" in tools:
        view_block = f"""
# S-133: hide only a commit or gh message argument and a heredoc written
# to a file, in their exact shapes (COMMAND_VIEW_AWK); any other command is
# matched raw. No awk, a command over {COMMAND_VIEW_MAX_BYTES} characters or any awk
# failure: match the raw text instead.
if [[ "$TOOL" == Bash ]] && (( ${{#VALUE}} <= {COMMAND_VIEW_MAX_BYTES} )) && command -v awk &>/dev/null; then
    VIEW=$(LC_ALL=C awk {_sq(COMMAND_VIEW_AWK)} <<<"$VALUE" 2>/dev/null) || VIEW=$VALUE
    VALUE=$VIEW
fi
"""

    return f"""#!/usr/bin/env bash
# {name} — {event} warning hook, generated by self-learn from {record_id}.
# Register manually in ~/.claude/settings.json under {event} (matcher: "{matcher}");
# the symlink into ~/.claude/hooks/ materializes via ./install.sh.
# NEVER hand-edit this file — supersede the record instead (08 §8.1
# rollback pin); a hand edit silently drifts from its record.
# WARN = exit 0 + one JSON line on stdout (additionalContext) · NO MATCH =
# exit 0, silent · any error FAILS OPEN (exit 0, silent): a warning must
# never block a call (S-73).
{_GREP_FUNCTION}set -uo pipefail
trap 'exit 0' ERR
{_locale_pin(record_id, "warn")}
command -v jq &>/dev/null || exit 0

INPUT=$(cat) || exit 0
# All whitespace is no input. A regex match stops at the first other
# character; the substitution this replaces rewrote the whole input, and
# took seconds on a command of 256 KB with a space every few characters.
[[ "$INPUT" =~ [^[:space:]] ]] || exit 0
TOOL=$(jq -r '.tool_name // empty' <<<"$INPUT" 2>/dev/null) || exit 0

case "$TOOL" in
{case_arms}
    *)
        exit 0
        ;;
esac

[[ -n "$VALUE" ]] || exit 0
{view_block}
# grep -E: 0 = match, 1 = no match, >= 2 = a broken regex -- only a match warns.
MATCH_RC=0
grep -qE -- {regex_sq} <<<"$VALUE" 2>/dev/null || MATCH_RC=$?
[[ "$MATCH_RC" -eq 0 ]] || exit 0

printf '%s\\n' {output_sq} || exit 0
exit 0
"""


def script_for_hook(record_id: str, trigger: str, hook: dict) -> str:
    """:func:`generate_script` for a hook block (or a routing.hook
    payload): mode, event and message read the way an old placed hook
    reads (no ``mode`` = deny, no ``event`` = PreToolUse)."""
    return generate_script(
        record_id,
        trigger,
        list(hook.get("tools") or []),
        str(hook.get("path_regex") or ""),
        hook_message(hook),
        mode=hook_mode(hook),
        event=hook_event(hook),
        field=hook_field(hook),
    )


def hook_field(hook: dict) -> str | None:
    """The block's ``field`` (S-247), or ``None`` when it names none."""
    value = hook.get("field")
    return value if isinstance(value, str) else None


#: M-G: the guard script is a compiled bash script of fixed, small size —
#: string comparisons and `grep -qE` against ONE value, nothing that
#: scales with repo/ledger size. 10s catches a genuine hang (a
#: pathological regex, a wedged shell) without pressuring the replay of
#: several examples in a row.
REPLAY_EXAMPLE_TIMEOUT_S = 10.0


def _replay_env() -> dict[str, str]:
    # Bash's exported-function format lets older scripts inherit the same
    # cap while running their own shebang, including normal exec failures.
    env = dict(os.environ)
    env.pop("BASH_ENV", None)
    env["BASH_FUNC_grep%%"] = '() { ( ' + _GREP_LIMIT + '; )\n}'
    return env


def replay_examples(
    script_path: Path,
    examples: dict,
    hook: dict | None = None,
    record_id: str | None = None,
) -> list[str]:
    """M3-12: run the analyst's allow/deny example inputs against the
    generated script. Returns one human sentence per MISMATCH (empty =
    replay clean); the route verb aborts on any. An unexpected exit code
    (neither 0 nor 2) is always a mismatch — a guard may only allow or
    deny. A guard that does not finish within
    ``REPLAY_EXAMPLE_TIMEOUT_S`` (M-G) counts as a mismatch too — a
    wedged guard is exactly the kind of guard the replay must abort a
    route over, not one hung request that hangs the whole verb.

    S-73: *hook* is the block (or routing.hook) the script came from; a
    ``mode: warn`` block replays through :func:`_replay_warn`. ``None``,
    or a block that records no mode, replays as deny, unchanged. A warn
    replay needs *record_id*: the expected text carries the lesson's id.

    On native Windows (fix round 1, M3) no program is spawned: the script's
    examples are decided by the rule evaluator (:func:`replay_examples_native`)."""
    if os.name == "nt":
        return replay_examples_native(
            script_path.read_text(encoding="utf-8"), examples, hook, record_id
        )
    if hook is not None and hook_mode(hook) == "warn":
        if record_id is None:
            raise HookCompileError("a warning hook's replay needs its record id")
        return _replay_warn(
            script_path, examples, hook_event(hook), record_id, hook_message(hook)
        )
    mismatches: list[str] = []
    for verdict, expected_rc in (("allow", 0), ("deny", 2)):
        for i, example in enumerate(examples.get(verdict, [])):
            try:
                proc = procs.run_bounded(
                    [str(script_path)],
                    input=json.dumps(example),
                    env=_replay_env(),
                    timeout=REPLAY_EXAMPLE_TIMEOUT_S,
                )
            except procs.BoundedTimeout:
                mismatches.append(
                    f"{verdict}[{i}] the guard did not finish within "
                    f"{REPLAY_EXAMPLE_TIMEOUT_S:g}s: {json.dumps(example)}"
                )
                continue
            if proc.returncode != expected_rc:
                got = {0: "allowed", 2: "denied"}.get(
                    proc.returncode, f"exit {proc.returncode}"
                )
                mismatches.append(
                    f"{verdict}[{i}] expected {verdict} but the guard "
                    f"{got}: {json.dumps(example)}"
                    + (f" (stderr: {proc.stderr.strip()})" if proc.stderr.strip() else "")
                )
    return mismatches


def deny_guard_problem(script_path: Path, record_id: str) -> str | None:
    """What the deny guard at *script_path* gets wrong whatever it guards,
    or ``None``: it must parse, block an empty and a blank input with its
    own line for that (exit 2), and let a tool it does not watch through.
    Proves a changed guard that stores no examples to replay. Runs Bash, so
    never on native Windows."""
    blank = f"self-learn {record_id}: empty hook input"
    guard = str(script_path)
    for what, argv, text, code, says in (
        ("parse", ["bash", "-n", guard], "", 0, ""),
        ("fail closed on an empty input", [guard], "", 2, blank),
        ("fail closed on a blank input", [guard], " \t\n ", 2, blank),
        ("allow a tool it does not watch", [guard], '{"tool_name": "self-learn-probe"}', 0, ""),
    ):
        try:
            proc = procs.run_bounded(argv, input=text, env=_replay_env(),
                                     timeout=REPLAY_EXAMPLE_TIMEOUT_S)
        except procs.BoundedTimeout:
            return f"does not {what}: no answer within {REPLAY_EXAMPLE_TIMEOUT_S:g}s"
        if proc.returncode != code or not proc.stderr.startswith(says):
            return " ".join(f"does not {what}: exit {proc.returncode} {proc.stderr}".split())
    return None


def _replay_warn(
    script_path: Path, examples: dict, event: str, record_id: str, message: str
) -> list[str]:
    """S-73: a warning hook's replay. Both verdicts exit 0, so the exit
    code alone proves nothing: an ``allow`` example must print nothing,
    and a ``warn`` example must print exactly :func:`warn_output`'s line
    for this event and message — anything else (another exit code, stray
    output, a different event or text, a timeout) is a mismatch, named
    per example."""
    mismatches: list[str] = []
    expected = json.loads(warn_output(event, record_id, message))
    for verdict in ("allow", "warn"):
        for i, example in enumerate(examples.get(verdict, [])):
            where = f"{verdict}[{i}]"
            try:
                proc = procs.run_bounded(
                    [str(script_path)],
                    input=json.dumps(example),
                    env=_replay_env(),
                    timeout=REPLAY_EXAMPLE_TIMEOUT_S,
                )
            except procs.BoundedTimeout:
                mismatches.append(
                    f"{where} the hook did not finish within "
                    f"{REPLAY_EXAMPLE_TIMEOUT_S:g}s: {json.dumps(example)}"
                )
                continue
            if proc.returncode != 0:
                mismatches.append(
                    f"{where} expected exit 0 but the warning hook exited "
                    f"{proc.returncode}: {json.dumps(example)}"
                )
                continue
            out = proc.stdout.strip()
            if verdict == "allow":
                if out:
                    mismatches.append(
                        f"{where} expected no warning but the hook warned: "
                        f"{json.dumps(example)}"
                    )
                continue
            if not out:
                mismatches.append(
                    f"{where} expected a warning but the hook printed nothing: "
                    f"{json.dumps(example)}"
                )
                continue
            try:
                got = json.loads(out)
            except ValueError:
                got = None
            if got != expected:
                mismatches.append(
                    f"{where} expected the {event} warning with the block's "
                    f"message but the hook printed {out[:200]!r}: {json.dumps(example)}"
                )
    return mismatches


def replay_examples_native(
    script: str, examples: dict, hook: dict | None, record_id: str | None
) -> list[str]:
    """:func:`replay_examples` with no program spawned (native Windows, fix
    round 1, M3): the script must be exactly what this compiler, or an
    earlier one (:func:`earlier_emitter_scripts`), makes from *hook* (its
    header names the file, whose slug is the only part of the Trigger a
    script carries), the rule built from the same block must be one the
    evaluator can decide exactly, and each example is decided by the
    evaluator. One sentence per mismatch, as the Bash replay gives."""
    from . import hook_rules

    if hook is None or record_id is None:
        raise HookCompileError("a native replay needs the hook block and its record id")
    header = re.compile(r"# (self-learn-[0-9a-f]{8}-([a-z0-9-]{1,32})\.sh) — ")
    lines = script.splitlines()
    found = header.match(lines[1]) if len(lines) > 1 else None
    if found is None:
        return ["the script's header names no self-learn hook file, so the rule "
                "evaluator cannot replay it"]
    trigger = found.group(2).replace("-", " ")
    try:
        current = script_for_hook(record_id, trigger, hook)
        artifact = rule_artifact_for_hook(record_id, trigger, hook, {})
    except (HookCompileError, hook_rules.RuleError) as exc:
        return ["the rule evaluator cannot decide this guard exactly: "
                + " ".join(str(exc).split())]
    if artifact["script_name"] != found.group(1) or script not in (
        current, *earlier_emitter_scripts(current, record_id, hook_mode(hook))
    ):
        return ["the script is not what self-learn generates from its hook block, "
                "so the rule evaluator cannot replay it"]
    rule = hook_rules.load_rule(artifact)
    verdicts = ("allow", "warn") if hook_mode(hook) == "warn" else ("allow", "deny")
    mismatches: list[str] = []
    for verdict in verdicts:
        for i, example in enumerate(examples.get(verdict, [])):
            got = hook_rules.evaluate(rule, json.dumps(example).encode("utf-8"))
            if got.verdict != verdict:
                mismatches.append(
                    f"{verdict}[{i}] expected {verdict} but the rule evaluator "
                    f"decided {got.verdict} ({got.reason}): {json.dumps(example)}"
                )
    return mismatches


# ---------------------------------------------------------------------------
# Rule artifacts (native Windows, lane 5R). New emitters BESIDE the Bash
# emitter above, which they call and never change: the artifact names the
# script's digest, the exact line the script prints on a match, and the
# line numbers its ERR trap reports. Native Windows activation, its doctor
# row and warning-hook regeneration build rules through them (lane
# w5-activation); Linux runs the Bash script and never reads a rule.


def rule_artifact_name(record_id: str, trigger: str) -> str:
    """The artifact's file name: the script's name with ``.rule.json``."""
    return script_name(record_id, trigger).removesuffix(".sh") + ".rule.json"


def rule_artifact(
    record_id: str,
    trigger: str,
    tools: list[str],
    path_regex: str,
    deny_message: str,
    *,
    mode: str = "deny",
    event: str = "PreToolUse",
    examples: dict | None = None,
    powershell: bool = False,
    field: str | None = None,
) -> dict:
    """The versioned JSON rule artifact for the script :func:`generate_script`
    makes from the same inputs (:mod:`hook_rules`). Raises
    :class:`HookCompileError` where the script would be refused, and
    ``hook_rules.RuleError`` where the evaluator cannot decide exactly what
    the script decides (a pattern grep reads in an unspecified or
    locale-bound way, or an example the evaluator decides differently).

    *powershell* (native Windows activation, S-198): the rule
    lists the PowerShell tool after Bash (:func:`hook_rules.registered_tools`),
    so a guard on Bash also decides Claude Code's PowerShell tool there. The
    script, made from *tools* alone, is unchanged."""
    from . import hook_rules

    if field is not None or any(is_mcp_tool(t) for t in tools):
        # S-247: the native evaluator models the pinned fields of the
        # built-in tools only. A guard on an MCP tool is refused here,
        # never approximated (hook_rules' own rule), so native Windows
        # neither replays nor places it.
        raise hook_rules.RuleError(
            "the native Windows rule evaluator does not decide MCP tools; a guard "
            "on an MCP tool runs only where its Bash script runs"
        )
    script = generate_script(record_id, trigger, tools, path_regex, deny_message,
                             mode=mode, event=event)
    if mode == "warn":
        output = warn_output(event, record_id, deny_message)
    else:
        output = prefixed_message(record_id, deny_message)
    if powershell:
        return hook_rules.build_rule(
            record_id=record_id,
            tools=hook_rules.registered_tools(tools),
            path_regex=path_regex,
            message=deny_message,
            mode=mode,
            event=event,
            script=script,
            script_name=script_name(record_id, trigger),
            output=output,
            examples=examples,
        )
    return hook_rules.build_rule(
        record_id=record_id,
        tools=list(tools),
        path_regex=path_regex,
        message=deny_message,
        mode=mode,
        event=event,
        script=script,
        script_name=script_name(record_id, trigger),
        output=output,
        examples=examples,
    )


def rule_artifact_for_hook(record_id: str, trigger: str, hook: dict,
                           examples: dict | None = None, *, powershell: bool = False) -> dict:
    """:func:`rule_artifact` for a hook block, read the way
    :func:`script_for_hook` reads it. Without *examples*, a placed hook's
    own stored ``examples`` are carried (``routing.hook.examples``); pass
    *examples* for a proposal block, whose examples sit beside it."""
    if examples is None and isinstance(hook.get("examples"), dict):
        examples = hook["examples"]
    return rule_artifact(
        record_id,
        trigger,
        list(hook.get("tools") or []),
        str(hook.get("path_regex") or ""),
        hook_message(hook),
        mode=hook_mode(hook),
        event=hook_event(hook),
        examples=examples,
        powershell=powershell,
        field=hook_field(hook),
    )
