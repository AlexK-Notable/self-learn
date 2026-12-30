# Hooks

Most lessons are text that an agent reads and may or may not act on. A
hook is the other kind of placement: a small script Claude Code runs
around a tool call, which either blocks the call or hands the agent a
message at that moment. It suits a lesson whose trigger can be
recognised mechanically, such as "about to edit this file" or "about to
run this command".

Code: `plugins/self-learn/cli/src/self_learn/hook_compiler.py` (writes
the script), `hook_rules.py` (the same rule in a form that needs no
shell) and `hook_activation.py` (switches a hook on and off).

## What a hook is made from

A lesson placed as a hook carries a short description, not a script:

- **which tools** it watches: `Edit`, `Write`, `Bash`, `Read`, or a tool
  of an MCP server;
- **a pattern** matched against one field of the call: the file path for
  `Edit`, `Write` and `Read`, the command for `Bash`;
- **a message**;
- **a mode**: `deny` blocks the call and shows the message, `warn` lets
  the call through and gives the agent the message. A warning may also
  run after the call; a block only makes sense before it.

Code turns that description into the script. The same description always
gives the same bytes, so the script that was approved is the script that
runs.

## Checks before a hook is placed

- Each hook comes with example calls it should let through and example
  calls it should catch. The script is run against all of them, and one
  wrong answer stops the placement before anything is committed.
- A blocking hook must not be able to block everything. Its pattern may
  not match an empty value, and it must have at least one real example
  of a call it allows.
- If the script cannot read its input or its pattern is broken, a
  blocking hook blocks and a warning hook stays silent.

## Switching it on

A placed hook is a file in the project it was written for. Claude Code
does not run it until two more things are true, and
`hook_activation.py` does both and then checks the result:

1. **Linked.** A link is made from Claude's `hooks` directory to the
   approved script. An existing file or a link to something else under
   that name is a refusal, not an overwrite.
2. **Registered.** One entry is added to Claude's `settings.json`. A
   file that cannot be parsed is left untouched and the step refuses. A
   timestamped backup is kept, the last five of them.
3. **Checked.** The examples are run again through the link, so a broken
   link fails here and not silently later.

`self-learn hook activate <id>` does all three; `hook deactivate <id>`
removes the link and only that hook's own entry. The overseer may do the
same when it places a hook, if `overseer.hook_activation` is on. That
setting ships off, and off is the rollback.

self-learn cannot observe Claude Code reloading its settings. A session
started after the hook is registered has it; whether a session that is
already running picks it up is not checked.

## Without a shell

The generated script needs Bash, `jq` and `grep`, which a Windows
machine may not have. Each hook is therefore also written as a rule
file, and `hook_rules.py` decides a call from that file exactly as the
script would: the same output and the same exit code. Where it cannot
prove it would behave identically, it refuses the pattern when the rule
is built, and for an input it cannot reproduce exactly a blocking rule
blocks. It never allows what the script would block.

## Where the design is written down

`docs/specs/self-learn/13-hosting-and-separation.md` §7.4 (switching a
hook on), `08-build-plan.md` §8.1 (the script's shape) and §8.4
(Windows), and decisions S-66 and S-73 in `03-decisions.md`.
