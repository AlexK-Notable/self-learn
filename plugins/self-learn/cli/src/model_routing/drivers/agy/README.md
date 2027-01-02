# One Gemini answer on a Google login

Use only for the owner's self-contained jobs through the unmodified
[headless CLI](https://antigravity.google/docs/cli/headless/). One JSON
user message contains the instructions and prompt. EOF ends input.
The caller validates the final text or JSON. Deliberately no outside
tool loop, shared service or raw output feed. Review
[terms §§4–6](https://antigravity.google/terms/) and the account's
data controls before enabling the route.

On a personal plan, Google may use interactions to improve its models
and people may review them. Before opening the route, check that **Telemetry**
is off in Antigravity settings. Service, feedback and safety uses remain.
[Google’s terms §§5–6](https://antigravity.google/terms/) permit supported
headless use of the unmodified CLI and restrict using it as a raw model
proxy for external agent loops or inference backends. Keep the route closed
until the owner has reviewed the intended use.

Set `accounts.agy_program` to the real executable. A wrapper script can
stay unchanged when its target changes. Doctor checks the file without
running it and the job checks the reported version before sending text.

## Choose the sign-in store

Use the same OS account and a new private directory outside projects and
ordinary session trees. Never copy or link credentials. Try the driver's
default D-Bus address first. It points to a nonexistent socket so the CLI
can fall back to a private file. Check this behaviour before relying on it.

```sh
H="$HOME/.local/share/private-agy"
mkdir -p -m 700 "$H"
env -i HOME="$H" PATH=/usr/bin TERM="$TERM" \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/nonexistent ~/.local/bin/agy login --status
```

If signed out, sign in once via the [personal Google login](https://antigravity.google/docs/install/).

```sh
env -i HOME="$H" PATH=/usr/bin TERM="$TERM" \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/nonexistent ~/.local/bin/agy login --no-browser
```

Repeat the status check in a fresh process. Verify private file storage,
continued sign-in after refresh and no effect on everyday agy. If the dead
address fails to isolate storage, keep the self-learn route closed. Other
hosts that support the desktop store can keep the private home and explicitly pass
the desktop session address as `bus_address` instead. Use that same address
for the status check. Verify the existing keyring login and intended plan
are recognised without a second sign-in, and everyday agy still works.
Do not log out of a shared store to test it. Keep the route closed if the
store is uncertain. The launcher serializes jobs in one private home only.

## Opening the route

Supply absolute `Path` values to
`driver(program=..., home=..., verify=..., bus_address=...)`.
Keep the runner out of the registry and previews until proven. On each
dispatch the host's `verify(program, home, binding)` checks that the
program still matches the proved version, the home has the right owner
and mode 0700, and proof is recorded for this setup, store and binding.
Missing or negative verification gives an unsent `launch-refused`.
Invalidate proof on account or configuration changes. Run the harmless
proof again after upgrades before reopening.

Pin this [agent](https://antigravity.google/docs/subagents/?tab=cli)
at `.gemini/config/agents/one-answer.md` in the private home.

```markdown
---
name: one-answer
description: Answer one question from the supplied text alone.
mainAgent: true
subagent: false
commandExecutionPolicy: "off"
excludeDefaultComponents: true
tools: []
---
Answer using only the supplied text.
```

## What to prove

* Check the Gemini catalogue slug including effort, chosen agent,
  `request-review` mode, one turn, usage and exit zero. The init model
  identifies configuration only. Notices on stderr are allowed.
  Require `init.tools` empty or omitted. Version 1.6.7 declares
  `tools,omitempty`. If omitted, independently establish that the agent has
  no tools, including a control showing a declared tool would be listed.
  Null or populated lists fail. Any tool step withholds the answer.
* Confirm no hooks, plugins, skills, subagents, MCP, commands, model file
  access or web access with harmless probes and independent observation.
  Check that a planted file cannot be read and no file can be written.
  Inspect the [settings](https://antigravity.google/docs/settings/) created
  at sign-in and after the first job. Under `.gemini`, the launcher allows
  empty `config/mcp_config.json` objects or empty `mcpServers` maps and a
  narrow set of `antigravity-cli/settings.json` preferences (schema, history,
  colour, tips, survey, empty provider and credits off). It names unexpected
  files in the driver refusal. Check the session denials take effect.
* Verify only the intended plan moves and AI credits stay unchanged.
  Exclude keys, ADC, Cloud projects and endpoint overrides. Neither stream
  proves the payer. Check ordinary homes for transcripts and verify no
  process survives timeout. Session history may remain in the private home.
* Check real `AGY_ERROR` fields, finish reasons and allowance wording
  against the fixtures. They use binary strings and field names in simulated
  combinations. Unknown failures stay unknown. No reset format is assumed.
