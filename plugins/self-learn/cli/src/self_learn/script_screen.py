"""S-160: a conservative refusal filter, never a safety proof or approval.

S-259: a first filter only; what enforces the owner's rule is run-time
containment, still to be built. Bash only, and the screen lists what it allows and refuses the rest. A
shell construct, a command, an option or a git form it does not name is a
refusal, so a route nobody thought of fails closed instead of passing unseen.
Python is refused whole until a script can be run inside limits that hold at
run time: two attempts to bound Python by reading it each left ways round.
"""
from __future__ import annotations

import ast
import re
import string
import warnings
from dataclasses import dataclass
from typing import Sequence

#: Names that mean a credential wherever they appear in a script's strings.
_CREDENTIAL_ANYWHERE = r"\.env\b|\.ssh\b|hosts\.yml|\.aws\b|\.gnupg\b|\.netrc\b|/proc/(?:self|thread-self|[0-9]+)/environ\b|rclone\.conf|\.docker/config\.json|\.npmrc\b|\.pgpass\b|\.git-credentials\b|\.kube/config|\.password-store\b|\.config/gh\b|\bid_(?:rsa|dsa|ecdsa|ed25519)|/etc/g?shadow\b"
#: Words that mean one only as (part of) a path: "token" is also a dictionary
#: key, "age" a column and ".key" a jq filter.
_CREDENTIAL_PATH = r"credentials|token|(?:^|/)age(?:/|$)|(?:^|/)id_[a-z0-9_*?-]+|(?:^|/)shadow\b|\.(?:pem|key)\b"
CREDENTIAL_ANYWHERE = re.compile("(?i)" + _CREDENTIAL_ANYWHERE)
#: For a PATH (a file a script opens, a source path given to `draft`).
CREDENTIAL = re.compile("(?i)" + _CREDENTIAL_ANYWHERE + "|" + _CREDENTIAL_PATH)
COMMANDS = frozenset("cat grep sed awk find sort uniq wc cut tr head tail jq date stat sha256sum printf echo test basename dirname realpath comm diff git true false exit".split())


@dataclass(frozen=True)
class Screen:
    language: str
    rules: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.rules

    def record(self) -> dict:
        return {"language": self.language, "ok": self.ok, "rules": list(self.rules)}


PYTHON = ("language: Python helper scripts are not accepted yet: self-learn cannot yet run them in a way that "
          "enforces the limits. Write this helper in Bash.")


def screen(text: str) -> Screen:
    first = text.split("\n", 1)[0]
    if "python" in first.lower() or _is_python(text):
        return Screen("python", (PYTHON,))
    rules: list[str] = []
    size = len(text.encode("utf-8", "surrogatepass"))
    if size > 64_000:
        rules.append("size: scripts must be at most 64000 bytes")
    if re.search(r"base64|b64decode|fromhex|/dev/(?:tcp|udp)", text):
        rules.append("payload: encoded payloads and device networking are forbidden")
    # Only a line feed ends a line for Bash and for the kernel, so nothing else
    # may look like one here.
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", text):
        rules.append("syntax: control characters and Windows line endings are refused")
    if first.removesuffix("\r") not in ("#!/usr/bin/env bash", "#!/bin/bash", "#!/usr/bin/bash"):
        return Screen("unknown", (*rules, "language: use a bash shebang"))
    if size <= 64_000:
        rules.extend(_bash(text))
    return Screen("bash", tuple(dict.fromkeys(rules)))


def _is_python(text: str) -> bool:
    """Python under another shebang gets the reason a person can act on.

    Only the wording depends on this: a Bash script must run ``set -o
    noclobber`` first, which no Python parser accepts, so nothing that is also
    Python can pass the Bash half."""
    if len(text) > 64_000:
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return any(isinstance(node, (ast.Import, ast.ImportFrom, ast.Call, ast.FunctionDef, ast.ClassDef)) for node in ast.walk(tree))


def _relative(text: str) -> bool:
    return not (text.startswith(("/", "~", "\\")) or re.match(r"[A-Za-z]:", text) or
        ".." in text.replace("\\", "/").split("/") or CREDENTIAL.search(text))


class _Word(str):
    """One word after quote removal. ``vars``: the variables expanded in it;
    ``whole``: it is one variable and nothing else but a closing slash;
    ``quotes``: its quoted pieces; ``plain``: no quote and no variable;
    ``assign``: the name, when Bash reads the word as an assignment; ``inner``: the
    commands of a ``name=$(...)`` whose output it holds."""

    vars: tuple[str, ...] = ()
    whole = False
    quotes = 0
    plain = False
    assign: str | None = None
    inner: tuple["_Command", ...] | None = None


_BLANK = " \t"
_BARE = frozenset(string.ascii_letters + string.digits + "_./,:=@%+^-!]#")
_NAME = r"[A-Za-z_][A-Za-z_0-9]*"
#: ``$0``, ``$#`` and ``$?`` are text or a number, never a file.
_EXPANSION = re.compile(rf"\$([0-9](?![0-9])|[#?]|{_NAME})")
_SUBSTITUTION = re.compile(rf'({_NAME})=("?)\$\(')
#: The value of a name that holds a command's output, or one of the three above.
_OUTPUT = "\0output"
_KEYWORDS = frozenset({"if", "then", "elif", "else", "fi", "!"})
_UNSUPPORTED = frozenset("eval exec source . while until for do done function trap case esac select time coproc in [[ let declare local readonly export unset shift read command builtin alias".split())
#: Shell and program control: a script that sets one changes what its commands
#: do (which program runs, which configuration git reads).
_CONTROL = re.compile(r"PATH|IFS|ENV|SHELLOPTS|BASHOPTS|CDPATH|GLOBIGNORE|HOME|PAGER|EDITOR|VISUAL|TMPDIR|LOCPATH|NLSPATH|POSIXLY_CORRECT|PS4|PROMPT_COMMAND|SHELL|OPT[A-Z]+|_[A-Z_0-9]*|RANDOM|SRANDOM|SECONDS|LINENO|EPOCH[A-Z]+|DIRSTACK|GROUPS|FUNCNAME|PIPESTATUS|E?UID|PPID|(?:OLD)?PWD|REPLY|MAPFILE|(?:BASH|COMP|COPROC|LD|GIT|XDG|LC|LANG|GREP|JQ|GLIBC|MALLOC|HIST|GCONV)[A-Z_]*")
#: Programs with an option that deletes, overwrites or runs a program. A
#: variable must not be able to supply one, not even the caller's own argument:
#: a helper that lists files must not delete them because it was given -delete.
_GUARDED = frozenset({"sort", "uniq", "sed", "find", "git", "date"})
_GIT_GLOBALS = ("--no-pager", "--no-optional-locks", "--no-lazy-fetch", "core.fsmonitor=false", "log.showSignature=false", "diff.submodule=short")


def _bash_tokens(text: str, rules: list[str], i: int = 0, nested: bool = False) -> tuple[list[tuple[str, _Word]], int]:
    """The words and operators from *i* on, and where reading stopped: the end,
    or the ``)`` that closes a ``name=$(...)`` when *nested*."""
    tokens: list[tuple[str, _Word]] = []
    shell = "shell-syntax: evaluation, functions, loops, escapes, expansions other than $1 and $name, and substitution other than name=$(command) on one line are refused"
    braces = 'shell-syntax: write $name, not ${...}; for a default, write n=10 and then if [ -n "$2" ]; then n="$2"; fi'
    continued = "shell-syntax: a backslash at a line end is refused; end the line with | or && instead, or write one line"
    effects = "shell-effects: background work, append and unsafe redirects are refused"
    end = len(text)
    while i < end:
        char = text[i]
        if char in _BLANK:
            i += 1
            continue
        if nested:
            if char == ")":
                return tokens, i
            if char in "#\n":
                rules.append(shell)
                return tokens, end
        if char == "#":
            while i < end and text[i] != "\n":
                i += 1
            continue
        if char in "\n;|&":
            pair = text[i:i + 2]
            if pair in {"&&", "||"}:
                tokens.append(("op", _Word(pair)))
                i += 2
                continue
            if char == "&":
                rules.append(effects)
                char = ";"
            if pair in {";;", ";&", "|&"}:
                rules.append(shell)
            tokens.append(("op", _Word(char)))
            i += 1
            continue
        descriptor = re.compile(r"([0-9]*)([<>])").match(text, i)
        if descriptor:
            i = descriptor.end()
            merge = re.compile(r"&[12](?=[\s;|&)]|$)").match(text, i)
            if descriptor[2] == ">" and descriptor[1] in {"", "1", "2"} and merge:
                i = merge.end()  # 2>&1: one open stream onto another
                continue
            if text[i:i + 1] in {"<", ">", "|", "&", "("} or descriptor[1] and descriptor[1] + descriptor[2] != "2>":
                rules.append(effects)
                i += 1
            tokens.append(("redirect", _Word(descriptor[0])))
            continue
        built: list[str] = []
        names: list[str] = []
        quotes, prefix = 0, ""
        substitution = None if nested else _SUBSTITUTION.match(text, i)
        if substitution:
            inner, i = _bash_tokens(text, rules, substitution.end(), nested=True)
            word = _Word(substitution[1] + "=")
            word.assign, word.inner = substitution[1], tuple(_bash_commands(inner, rules))
            tokens.append(("word", word))
            if text[i:i + 1 + len(substitution[2])] != ")" + substitution[2] or not word.inner:
                rules.append("syntax: name=$(command) must hold one closed command")
                return tokens, end
            i += 1 + len(substitution[2])
            if i < end and text[i] not in " \t\n;|&":
                rules.append(shell)
            continue
        while i < end and text[i] not in " \t\n;|&<>" and not (nested and text[i] == ")"):
            char = text[i]
            if char == "'":
                close = text.find("'", i + 1)
                if close < 0:
                    rules.append("syntax: invalid shell quoting")
                    return tokens, end
                built.append(text[i + 1:close])
                quotes, i = quotes + 1, close + 1
                continue
            if char == '"':
                quotes, i = quotes + 1, i + 1
                while i < end and text[i] != '"':
                    found = _EXPANSION.match(text, i)
                    if found:
                        built.append(found[0])
                        names.append(found[1])
                        i = found.end()
                        continue
                    if text.startswith("${", i):
                        rules.append(braces)
                    elif text[i] in "$`" or text[i] == "\\" and text[i + 1:i + 2] in {"$", "`", '"', "\\", "\n"}:
                        rules.append(shell)
                    built.append(text[i])
                    i += 1
                if i >= end:
                    rules.append("syntax: invalid shell quoting")
                    return tokens, end
                i += 1
                continue
            found = _EXPANSION.match(text, i)
            if found:
                built.append(found[0])
                names.append(found[1])
                rules.append(f'variables: write "{found[0]}" in double quotes; outside them Bash splits its value into several words')
                i = found.end()
                continue
            if char == "[" and not built and not quotes and text[i + 1:i + 2] in {" ", "\t"}:
                pass  # the [ command
            elif char in "*?[":
                rules.append("input-path: unquoted glob operands are refused")
            elif char == "~":
                rules.append("input-path: parent traversal and home expansion are refused")
            elif text.startswith("${", i):
                rules.append(braces)
            elif text.startswith("\\\n", i):
                rules.append(continued)
                i += 1
            elif char not in _BARE:
                rules.append(shell)
            if not quotes and not names:
                prefix += char
            built.append(char)
            i += 1
        word = _Word("".join(built))
        word.vars, word.quotes, word.plain = tuple(names), quotes, not quotes and not names
        word.whole = len(names) == 1 and word.removesuffix("/") == "$" + names[0]
        assignment = re.match(rf"({_NAME})=", prefix)
        word.assign = assignment[1] if assignment else None
        tokens.append(("word", word))
    return tokens, end


@dataclass
class _Command:
    words: list[_Word]
    redirects: list[tuple[str, _Word]]
    certain: bool = True  # always run, in this shell


def _bash_commands(tokens: list[tuple[str, _Word]], rules: list[str]) -> list[_Command]:
    """Every command, whichever branch or pipeline it is in."""
    broken = "syntax: this arrangement of commands is not one the screen reads"
    commands: list[_Command] = []
    statement: list[_Command] = []
    blocks: list[str] = []
    current = _Command([], [])
    joined = opened = closed = False  # after | && ||; after a keyword; after fi
    hollow = False  # since the last keyword, no command
    redirect: str | None = None
    follows = {"if": "", "then": "if elif", "elif": "then", "else": "then", "fi": "then else"}
    for kind, word in [*tokens, ("op", _Word("\n"))]:
        if redirect is not None:
            if kind == "word":
                current.redirects.append((redirect, word))
            else:
                rules.append(broken)
            redirect = None
            if kind == "word":
                continue
        if kind == "redirect":
            redirect = str(word)
            if closed:
                rules.append(broken)
        elif kind == "word":
            if closed or hollow and word.plain and word in {"then", "elif", "else", "fi"}:
                rules.append(broken)
            if not current.words and not current.redirects and word.plain and word in _KEYWORDS:
                current.certain = False
                if word == "!":
                    continue
                if follows[word] and (not blocks or blocks[-1] not in follows[word].split()):
                    rules.append(broken)
                elif word == "fi":
                    blocks.pop()
                    closed = True
                elif word == "if":
                    blocks.append("if")
                else:
                    blocks[-1] = str(word)
                joined, opened, hollow = False, True, word != "fi"
                continue
            current.words.append(word)
            hollow = False
        else:
            empty = not current.words and not current.redirects
            if empty and not opened:
                if word == "\n":
                    continue  # a blank line, or a line that ends after | && ||
                rules.append(broken)
            if empty and hollow and word != "\n":
                rules.append(broken)
            if not empty:
                current.certain = current.certain and not blocks
                statement.append(current)
            joined = word in {"|", "&&", "||"}
            if not joined:
                if len(statement) > 1:
                    for command in statement:
                        command.certain = False
                commands.extend(statement)
                statement = []
            current, opened, closed = _Command([], [], certain=not joined), False, False
    if blocks or joined or statement:
        rules.append(broken)
    return commands


def _bash(text: str) -> list[str]:
    rules: list[str] = []
    tokens, _ = _bash_tokens(text.partition("\n")[2], rules)
    commands = _bash_commands(tokens, rules)
    first = commands[0] if commands else _Command([], [])
    if first.words != ["set", "-o", "noclobber"] or first.redirects or not first.certain or not all(w.plain for w in first.words):
        rules.append("noclobber: bash requires set -o noclobber as its first command")
    # Name -> the values it may hold; None is what the caller passed.
    values: dict[str, list[str | None]] = {}
    for command in commands:
        rules.extend(_bash_command(command, values))
    return rules


def _bash_command(command: _Command, values: dict[str, list[str | None]]) -> list[str]:
    rules: list[str] = []
    words = command.words
    for word in [*words, *(target for _, target in command.redirects)]:
        if CREDENTIAL_ANYWHERE.search(word):
            rules.append("credentials: a shell word names a credential")
        if word.inner is not None:
            for inner in word.inner:
                inner.certain = False  # its own shell: what it sets is gone after it
                rules.extend(_bash_command(inner, values))
            if len(words) != 1 or word is not words[0] or command.redirects:
                rules.append("shell-syntax: name=$(command) must stand on its own")
        for name in word.vars:
            if name in {"#", "?"} or name.isdigit():
                continue
            if name not in values:
                rules.append("variables: only positional or script-assigned variables may expand")
    if not words:
        return [*rules, "command: a redirect needs a command"] if command.redirects else rules
    if words[0].assign and len(words) == 1 and not command.redirects:
        return rules + _bash_assignment(words[0], command.certain, values)
    for operator, target in command.redirects:
        if target == "/dev/null" and not target.vars:
            continue
        # A name under /dev/tcp opens a connection, read or written, and a disk
        # is not a regular file, so noclobber would not spare it. An argument
        # can hold either.
        rules.append('input-path: read a file as cat -- "$1" | ..., not with <' if operator == "<" else
                     "output-path: print the result and let the caller redirect it; a script may redirect only to /dev/null and with >&2")
    name, args = words[0], words[1:]
    if name.plain and name == "[":
        if not args or not args[-1].plain or args[-1] != "]":
            return [*rules, "syntax: [ needs a closing ]"]
        name, args = _Word("test"), args[:-1]
    if name.plain and name in _UNSUPPORTED:
        return [*rules, "shell-syntax: this shell construct is refused: " + name]
    if name == "set":
        if not all(w.plain for w in words) or not re.fullmatch(r"-(?:[eu]+|[eu]*o (?:noclobber|pipefail|errexit|nounset))", " ".join(words[1:])):
            rules.append("command: set may only turn on noclobber, errexit, nounset and pipefail")
        return rules
    if name.vars or name not in COMMANDS:
        return [*rules, "command: not on the local read/report allow-list: " + name]
    printed = "variables: text taken from a command or from $0 may only be printed or compared, in double quotes"
    if name not in {"echo", "printf", "test"} and any(_holds_output(w, values) for w in args):
        rules.append(printed)
    joined = 'input-path: name a file with one literal or one whole variable ("$1"), not with pieces joined together'
    if name == "git" and any(w.vars and not w.whole for w in args):
        rules.append(joined)
    paths, problems = _command_rules(str(name), args)
    rules.extend(problems)
    for path in paths:
        if path.startswith("-") and isinstance(path, _Word) and path.vars:
            rules.append('options: write an option and its variable value as two words, such as -d "$2"')
        elif "$" in path and not (isinstance(path, _Word) and path.whole) or isinstance(path, _Word) and path.quotes > 1:
            rules.append(joined)
        if name == "test" and _OUTPUT in values.get(path[1:].removesuffix("/"), ()):
            rules.append(printed)
        if CREDENTIAL.search(path):
            rules.append("credentials: a path names a credential")
        if path.startswith(("/", "~")) and path != "/dev/null":
            rules.append("input-path: local file operands must come from caller arguments")
        if ".." in path.split("/"):
            rules.append("input-path: parent traversal and home expansion are refused")
        if re.search(r"(?:^|/)dev/+", path) and path != "/dev/null":
            rules.append("input-path: device files other than /dev/null are refused")
    return rules


def _holds_output(word: _Word, values: dict[str, list[str | None]]) -> bool:
    return any(name in {"0", "#", "?"} or _OUTPUT in values.get(name, ()) for name in word.vars)


def _bash_assignment(word: _Word, certain: bool, values: dict[str, list[str | None]]) -> list[str]:
    name = word.assign or ""
    value = word[len(name) + 1:]
    rules = []
    if _CONTROL.fullmatch(name):
        rules.append("variables: shell control variables cannot be assigned")
    held: str | None = value
    if word.inner is not None or re.fullmatch(r"\$[0#?]", value):
        held = _OUTPUT
    elif word.vars:
        held = None
        if not re.fullmatch(r"\$[1-9]", value):
            rules.append("input-path: assigned values must be relative literals or a positional parameter")
    elif not _relative(value) or value.startswith("-"):
        rules.append("input-path: assigned values must be relative literals or a positional parameter, and may not start with -")
    if not certain and name not in values:
        # Not run, the name would keep whatever the caller's environment holds.
        rules.append("variables: give a variable a value on a line of its own before changing it in a branch or list")
    values.setdefault(name, []).append(held)
    return rules


# F2: exact options only. No getopt abbreviation; every short cluster is parsed.
# (short flags, short flags taking a value, long flags, long value flags, min/max operands)
OPTIONS = {
    "cat": ("AbenstuvET", "", "show-all number-nonblank number squeeze-blank show-ends show-tabs show-nonprinting", "", 0, None),
    "grep": ("EFGPivwxyzcLlnHhoqsr", "efmABC", "recursive extended-regexp fixed-strings perl-regexp ignore-case invert-match word-regexp line-regexp count files-without-match files-with-matches line-number with-filename no-filename only-matching quiet silent", "regexp max-count after-context before-context context include exclude exclude-dir", 1, None),
    "sort": ("bdfgimnhrRsuVz", "kSt", "ignore-leading-blanks dictionary-order ignore-case general-numeric-sort ignore-nonprinting month-sort numeric-sort human-numeric-sort reverse random-sort stable unique zero-terminated check", "key buffer-size field-separator parallel", 0, None),
    "uniq": ("cduiz", "fsw", "count repeated unique ignore-case zero-terminated", "skip-fields skip-chars check-chars", 0, 1),
    "wc": ("clmwL", "", "bytes chars lines words max-line-length", "", 0, None),
    "cut": ("nsz", "bcdf", "complement only-delimited zero-terminated", "bytes characters fields delimiter output-delimiter", 0, None),
    "tr": ("cdsCt", "", "complement delete squeeze-repeats truncate-set", "", 1, 2),
    "head": ("qvz", "nc", "quiet silent verbose zero-terminated", "lines bytes", 0, None),
    "tail": ("qvz", "nc", "quiet silent verbose zero-terminated", "lines bytes", 0, None),
    "jq": ("nrcsCeajMSR", "", "null-input raw-output compact-output slurp color-output monochrome-output exit-status ascii-output join-output sort-keys raw-input", "indent", 1, None),
    "date": ("uR", "d", "utc universal rfc-email", "date iso-8601 rfc-3339", 0, 1),
    "stat": ("Lft", "c", "dereference file-system", "format printf", 1, None),
    "sha256sum": ("btcz", "", "binary text check zero tag ignore-missing quiet status strict warn", "", 0, None),
    "printf": ("", "", "", "", 1, None),
    "echo": ("nE", "", "", "", 0, None),
    "test": ("", "", "", "", 1, 3),
    "basename": ("az", "s", "multiple zero", "suffix", 1, 2),
    "dirname": ("z", "", "zero", "", 1, None),
    "realpath": ("eLmPqsz", "", "canonicalize-existing canonicalize-missing logical physical quiet strip no-symlinks zero", "relative-to relative-base", 1, None),
    "comm": ("123z", "", "check-order nocheck-order zero-terminated total", "output-delimiter", 2, 2),
    "diff": ("abBiEwZyqrsuN", "UC", "text ignore-space-change ignore-blank-lines ignore-case ignore-tab-expansion ignore-all-space ignore-trailing-space side-by-side brief recursive report-identical-files new-file", "unified context width", 2, 2),
}
_JQ_WORDS = frozenset("length keys values sort unique reverse flatten map select true false null type tostring tonumber add min max has".split())
#: Commands whose operands are text or names, never a file they open.
_TEXT_ONLY = frozenset({"echo", "printf", "tr", "basename", "dirname", "true", "false", "exit"})
_SED = re.compile(r"s/(?:[^/\n\\]|\\[^\n])*/(?:[^/\n\\]|\\[^\n])*/[gIp0-9]*|(?:[0-9]+(?:,[0-9]+)?|/(?:[^/\n\\]|\\[^\n])*/)?[pdq]")


@dataclass
class _Parsed:
    operands: list[_Word]
    values: list[tuple[str, str]]  # option, its value
    flags: set[str]
    ok: bool = True
    loose: bool = False  # a variable stands where it could be read as an option


def _options(command: str, args: list[_Word]) -> _Parsed:
    flags, valued, longs, longvalues, minimum, maximum = OPTIONS[command]
    out = _Parsed([], [], set())
    i, options = 0, True
    while i < len(args):
        word = args[i]
        i += 1
        if options and word.vars:
            out.loose = True
            out.operands.append(word)
        elif word == "--" and options:
            options = False
        elif options and word.startswith("--"):
            key, equal, value = word[2:].partition("=")
            if key in longvalues.split():
                if not equal:
                    if i == len(args):
                        out.ok = False
                        return out
                    value = args[i]
                    i += 1
                out.values.append((key, value))
            elif key not in longs.split() or equal:
                out.ok = False
                return out
            out.flags.add(key)
        elif options and word.startswith("-") and word != "-":
            cluster = word[1:]
            for at, char in enumerate(cluster):
                if char in valued:
                    value = cluster[at + 1:]
                    if command in {"tail", "head"} and value and not re.fullmatch(r"[+-]?[0-9]+[bBkKmMgG]?", value):
                        out.ok = False
                        return out
                    if not value:
                        if i == len(args):
                            out.ok = False
                            return out
                        value = args[i]
                        i += 1
                    out.values.append((char, value))
                    break
                if char not in flags:
                    out.ok = False
                    return out
                out.flags.add(char)
        else:
            out.operands.append(word)
    out.ok = len(out.operands) >= minimum and (maximum is None or len(out.operands) <= maximum)
    return out


def _command_rules(name: str, args: list[_Word]) -> tuple[Sequence[str], list[str]]:
    """The files this command may open, and what is wrong with it."""
    guard = [f'options: write -- before a variable given to {name}, so its value cannot be an option']
    if name in {"true", "false", "exit"}:
        fine = not args or name == "exit" and len(args) == 1 and re.fullmatch(r"[0-9]{1,3}", args[0])
        return [], [] if fine else ["options: unsupported argument for " + name]
    if name == "test":
        if args[:1] == ["!"] and len(args) > 1:
            args = args[1:]
        unary = {"-e", "-f", "-d", "-r", "-w", "-x", "-s", "-L", "-z", "-n"}
        binary = {"=", "!=", "-eq", "-ne", "-lt", "-le", "-gt", "-ge", "-nt", "-ot", "-ef"}
        if len(args) == 2 and args[0] in unary:
            return [] if args[0] in {"-z", "-n"} else args[1:], []
        if len(args) == 3 and args[1] in binary:
            return [args[0], args[2]] if args[1] in {"-nt", "-ot", "-ef"} else [], []
        return [], [] if len(args) == 1 else ["options: unsupported test expression"]
    if name == "awk":
        return _awk(args)
    if name == "sed":
        return _sed(args, guard)
    if name == "find":
        return _find(args)
    if name == "git":
        return _git(args)
    if name == "tail" and any(t.startswith(("-f", "-F", "--follow", "--retry")) for t in args):
        return [], ["bounded: follow modes start persistent work"]
    if name == "date" and any(t.startswith(("-s", "--set")) for t in args):
        return [], ["command-effects: setting the clock is forbidden"]
    if name == "sort" and any(t.startswith("--compress-program") for t in args):
        return [], ["command-effects: external compression programs are forbidden"]
    if name == "sort" and any(t.startswith(("-o", "--output")) for t in args):
        return [], ["command-output: output files must use checked exclusive redirects"]
    parsed = _options(name, args)
    operands = parsed.operands
    if not parsed.ok:
        return [], ["options: unsupported option, option bundle, or operand count for " + name]
    if name == "date":
        # A bare number would set the clock.
        return [], [] if all(w.startswith("+") and not w.vars for w in operands) else ["command-effects: date takes only a +format"]
    if name == "printf" and (operands[0].vars or not re.fullmatch(r"(?:[^%$]|%%|%[-+ #0]*(?:[1-9][0-9]{0,3})?(?:\.[0-9]{1,4})?[diouxXfFeEgGaAcspbq])*", operands[0])):
        return [], ["printf-format: require a literal read/report format; no variable assignments"]
    if name in _TEXT_ONLY:
        return [], []
    problems = guard if parsed.loose and name in _GUARDED else []
    paths: list[str] = [*operands]
    if name == "jq":
        # Small data-expression language: no file programs, environment, input
        # streams, recursion, loops or user-defined filters.
        words = set(re.findall(r"(?<![.\w])[A-Za-z_][A-Za-z_0-9]*", operands[0]))
        if not words <= _JQ_WORDS:
            problems = [*problems, f"jq: unsupported data expression; use paths such as .items[] | .name, .size with {' '.join(sorted(_JQ_WORDS))}, not an object {{...}}"]
        if operands[0].vars or re.search(r"\.\.|\b(?:env|input|inputs|repeat|recurse|while|until|def)\b|\$", operands[0]):
            problems = [*problems, "jq: persistent, environment or indirect program access"]
        return paths[1:], problems
    if name == "grep":
        pattern = any(option in {"e", "f", "regexp"} for option, _ in parsed.values)
        if parsed.flags & {"r", "recursive"}:
            # The folder it reads must be one the caller chose; with none
            # given it would read all of the current one.
            folders = paths if pattern else paths[1:]
            if not folders or not all(re.match(r"\$[1-9]", f) for f in folders):
                problems = [*problems, 'input-path: grep -r needs its folder from a caller argument, such as "$1"']
        return [*(paths if pattern else paths[1:]), *(value for option, value in parsed.values if option == "f")], problems
    return paths, problems


#: Words an awk program may use besides its own lower-case names. No loops, no
#: getline or system(), nothing that opens a file or names the environment.
_AWK_NAMES = frozenset("BEGIN END NR NF FNR FS OFS RS ORS FILENAME OFMT CONVFMT SUBSEP RSTART RLENGTH".split())
_AWK_REFUSED = frozenset("getline system close fflush while for do function func extension".split())
_AWK_CALLS = frozenset("if print printf return in delete exit length substr index split sub gsub match tolower toupper sprintf int sqrt exp log".split())


def _awk(args: list[_Word]) -> tuple[Sequence[str], list[str]]:
    """The checks read the program's raw text, not a parse of it: a word hidden
    from them would have to be hidden from awk as well."""
    refused = ["awk-effects: only -F, -v name=value and one literal program without loops, pipes, getline, system() or output files are "
               "permitted; > may only stand in a pattern before the first {"]
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        word = args[i]
        i += 1
        if word == "--":
            break
        if word in {"-F", "-v"}:
            if i == len(args):
                return [], refused
            if word == "-v" and not re.match(r"[a-z][a-z_0-9]*=", args[i]):
                return [], refused
            i += 1
        elif not word.startswith("-F"):
            return [], refused
    if i == len(args) or args[i].vars:
        return [], refused
    program, files = str(args[i]), args[i + 1:]
    words = set(re.findall(r"[A-Za-z_][A-Za-z_0-9]*", program))
    calls = set(re.findall(r"([A-Za-z_][A-Za-z_0-9]*)\s*\(", program))
    if ("|" in program.replace("||", "") or "@" in program or "\\\n" in program or ">" in program.partition("{")[2].replace(">=", "")
            or words & _AWK_REFUSED or calls - _AWK_CALLS or any(w not in _AWK_NAMES and re.match(r"_*[A-Z]", w) for w in words)):
        return files, refused
    return files, []


def _sed(args: list[_Word], guard: list[str]) -> tuple[Sequence[str], list[str]]:
    """Do not parse a second programming language optimistically.

    sed d deletes pattern space, not disk data. File scripts, extensions and
    unknown flags refuse. Every -e expression is checked independently.
    """
    refused = ["sed-effects: only s/a/b/ and p, d or q are permitted, with one line number, two line numbers (1,20p) or one /pattern/ before p, d or q; a range that starts or ends at a pattern is refused"]
    expressions: list[_Word] = []
    files: list[_Word] = []
    expected, options, loose = False, True, False
    for arg in args:
        if expected:
            expressions.append(arg)
            expected = False
        elif options and arg == "--":
            options = False
        elif options and arg == "-e":
            expected = True
        elif options and arg in {"-n", "-E", "-r", "--quiet", "--silent", "--posix", "--sandbox"}:
            continue
        elif options and arg.startswith("-"):
            return [], refused
        elif not expressions:
            expressions.append(arg)
        else:
            loose = loose or options and bool(arg.vars)
            files.append(arg)
    if expected or not expressions or any(e.vars or not _SED.fullmatch(e) for e in expressions):
        return files, refused
    return files, guard if loose else []


def _find(args: list[_Word]) -> tuple[Sequence[str], list[str]]:
    if any(t in {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"} for t in args):
        return [], ["find-effects: only traversal and printing are permitted"]
    unsupported = ["options: unsupported find option"]
    valued = {"-name", "-iname", "-path", "-ipath", "-type", "-size", "-mtime", "-maxdepth", "-mindepth"}
    plain = {"-print", "-print0", "-empty", "-readable", "-writable", "-executable", "-a", "-o", "-not", "!"}
    i, starts = 0, list[str]()
    while i < len(args) and args[i] in {"-H", "-L", "-P"}:
        i += 1
    while i < len(args) and not args[i].startswith("-") and args[i] != "!":
        if args[i].vars and "/" not in args[i]:
            return [], ['options: write the folder given to find as "$1/", so its value cannot be an action such as -delete']
        starts.append(args[i])
        i += 1
    while i < len(args):
        word = args[i]
        if word.vars or word not in valued | plain or word in valued and i + 1 == len(args):
            return starts, unsupported
        i += 2 if word in valued else 1
    return starts, [] if args else unsupported


#: Each subcommand's own options: those that stand alone, and those that take
#: the next word. One list for all let `blame -n`, which takes no value, hide
#: the option after it.
_GIT_DIFFS = "--oneline --stat --name-only --name-status --numstat --no-renames --no-ext-diff --no-textconv -p -s -z -b"
_GIT_LOGS = "-n --max-count --since --until --author --grep"
_GIT_OPTIONS = {
    "log": (_GIT_DIFFS + " --all --reverse --follow --check", _GIT_LOGS),
    "show": (_GIT_DIFFS + " --check", _GIT_LOGS),
    "diff": (_GIT_DIFFS.replace("--oneline ", "") + " --check --cached --staged", ""),
    "blame": ("--no-textconv -n -s -l -e -t -b", ""),
    "cat-file": ("-p -t -s -e", ""),
    "ls-files": ("-z -s -t --cached", ""),
    "rev-parse": ("--short --abbrev-ref --show-toplevel --show-prefix --verify --is-inside-work-tree --all", ""),
}


def _git(args: list[_Word]) -> tuple[Sequence[str], list[str]]:
    """Git's ostensibly read-only commands can fetch missing objects, refresh the
    index, or run programs the repository's own configuration names: a clean
    filter on any comparison with working files, an external diff inside a
    submodule, a signature check behind a named or default log format."""
    refused = ["git: require git --no-pager --no-optional-locks --no-lazy-fetch -c core.fsmonitor=false -c log.showSignature=false "
               "-c diff.submodule=short and one of log/show (--no-ext-diff --no-textconv and --oneline or a literal --format=%...), "
               "diff (--no-ext-diff --no-textconv, with --cached or two revisions before --), blame (--no-textconv REVISION -- FILE), "
               "rev-parse, ls-files, cat-file; status and other comparisons with working files can run a configured filter"]
    given: set[str] = set()
    at = 0
    while at < len(args):
        if args[at] in {"--no-pager", "--no-optional-locks", "--no-lazy-fetch"}:
            given.add(args[at])
            at += 1
        elif args[at] == "-c" and at + 1 < len(args) and "=" in args[at + 1] and args[at + 1] in _GIT_GLOBALS:
            given.add(args[at + 1])
            at += 2
        else:
            break
    if given != set(_GIT_GLOBALS) or at >= len(args) or args[at] not in _GIT_OPTIONS:
        return [], refused
    subcommand, rest = args[at], args[at + 1:]
    plain, valued = (set(words.split()) for words in _GIT_OPTIONS[subcommand])
    flags: set[str] = set()
    formats: list[str] = []
    revisions: list[_Word] = []
    files: list[str] = []
    options, separated = True, False
    i = 0
    while i < len(rest):
        word = rest[i]
        i += 1
        if separated:
            files.append(word)
        elif word == "--":
            separated = True
        elif options and word.vars:
            return files, ['options: write -- before a file, or --end-of-options before a revision, that comes from a variable given to git']
        elif options and word == "--end-of-options":
            options = False
        elif options and word.startswith("-"):
            key, equal, value = word.partition("=")
            if key in {"--format", "--pretty"} and equal:
                formats.append(value)
            elif key in valued:
                if not equal:
                    if i == len(rest) or rest[i].startswith("-"):
                        return files, refused
                    i += 1
            elif not (valued and re.fullmatch(r"-n?[0-9]+", word)) and (key not in plain or equal):
                return files, ["options: unsupported git option"]
            flags.add(key)
        else:
            revisions.append(word)
    helpers = {"--no-ext-diff", "--no-textconv"} <= flags
    # A bare name could be one the configuration defines; %G runs the
    # configured signature program.
    literal = all("%" in f or f in {"oneline", "short", "medium", "full", "fuller", "reference", "email", "raw"} for f in formats)
    if not literal or any(re.search(r"%[-+ ]?G", f) for f in formats):
        return files, refused
    if subcommand in {"log", "show"} and not (helpers and (formats or "--oneline" in flags)):
        return files, refused
    if subcommand == "diff" and not (helpers and (flags & {"--cached", "--staged"} or separated and (
            len(revisions) == 2 or len(revisions) == 1 and ".." in revisions[0]))):
        return files, refused
    if subcommand == "blame" and not ("--no-textconv" in flags and separated and len(revisions) == 1 and files):
        return files, refused
    # `HEAD:path` names a committed file; a path rule applies to its path too.
    return [*files, *(part for r in revisions if not r.vars for part in r.split(":"))], []
