"""Which guards show only a Unix spelling of a command PowerShell spells
another way (native Windows doctor, lane w13-prompts).

On native Windows a guard on Bash also watches Claude Code's PowerShell tool
(:func:`hook_rules.registered_tools`), with the one pattern its lesson
carries. Whether that pattern also matches the PowerShell spelling of the
command is not something self-learn can decide: it would need every way
PowerShell can say the same thing. What it can say honestly, and cheaply, is
what the guard's own approved examples show. When a firing example (deny or
warn) holds a command, the part the guard's own pattern fires on, that starts
with a Unix shell built-in PowerShell spells as a cmdlet (``rm`` for
``Remove-Item``), and no firing example names that cmdlet,
nothing the guard was proven against shows it catches the PowerShell form,
so its pattern may only ever match the Bash spelling. The doctor names such a
guard; it never claims any guard covers PowerShell.

Programs that are not shell built-ins (``git``, ``gh``, ``docker``) are
spelled the same in both shells and are not named. Standard library only;
imported only on Windows.
"""

from __future__ import annotations

import re

__all__ = ["CMDLETS", "unix_only_spellings"]

#: Unix shell built-ins (or the Unix programs Bash users type for them) and
#: the PowerShell cmdlet that does the same; PowerShell's own aliases for
#: some of them (``rm``, ``ls``) run the cmdlet with PowerShell's options, so
#: ``rm -rf`` is not a PowerShell spelling of ``Remove-Item -Recurse -Force``.
CMDLETS = {
    "rm": "Remove-Item",
    "rmdir": "Remove-Item",
    "cp": "Copy-Item",
    "mv": "Move-Item",
    "ls": "Get-ChildItem",
    "cat": "Get-Content",
    "mkdir": "New-Item",
    "touch": "New-Item",
    "kill": "Stop-Process",
    "pkill": "Stop-Process",
    "ps": "Get-Process",
    "echo": "Write-Output",
    "sleep": "Start-Sleep",
    "cd": "Set-Location",
    "tee": "Tee-Object",
    "sort": "Sort-Object",
    "grep": "Select-String",
}

_SEGMENT = re.compile(r"&&|\|\||[;|&\n]")
_PREFIXES = frozenset({"sudo", "command", "builtin", "exec", "time", "nohup"})


def _fired_words(command: str, matcher) -> list[str]:
    """The first word of each part of *command* (split at ``;``, ``&``,
    ``|``, ``&&``, ``||`` and newlines) that the guard's pattern matches on
    its own, past ``sudo``-like prefixes and variable assignments."""
    words: list[str] = []
    for segment in _SEGMENT.split(command):
        if not matcher.search(segment):
            continue
        tokens = segment.split()
        while tokens and (tokens[0] in _PREFIXES or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=\S*", tokens[0])):
            tokens.pop(0)
        if tokens:
            words.append(tokens[0].rsplit("/", 1)[-1])
    return words


def unix_only_spellings(hook: dict, examples: object) -> list[str]:
    """For a guard on Bash, each Unix built-in that starts a part of a
    firing example the guard's pattern fires on, and whose PowerShell cmdlet
    no firing example names, as ``"rm (PowerShell: Remove-Item)"``, sorted;
    empty when there is nothing to say (no Bash, no examples, no such
    built-in, the cmdlet shown, or a pattern the evaluator cannot compile).
    Never raises."""
    if "Bash" not in (hook.get("tools") or []) or not isinstance(examples, dict):
        return []
    from . import hook_rules

    try:
        matcher = hook_rules.compile_pattern(str(hook.get("path_regex") or ""))
    except Exception:  # noqa: BLE001 - a doctor row never raises; say nothing
        return []
    firing = examples.get("warn" if hook.get("mode") == "warn" else "deny")
    commands: list[str] = []
    for example in firing if isinstance(firing, list) else []:
        tool_input = example.get("tool_input") if isinstance(example, dict) else None
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if isinstance(command, str):
            commands.append(command)
    try:
        seen = {w for c in commands for w in _fired_words(c, matcher) if w in CMDLETS}
    except Exception:  # noqa: BLE001 - a doctor row never raises; say nothing
        return []
    text = "\n".join(commands).lower()
    return sorted(f"{w} (PowerShell: {CMDLETS[w]})" for w in seen
                  if CMDLETS[w].lower() not in text)
