# One answer on a ChatGPT login

Use the owner's own [non-interactive CLI](https://learn.chatgpt.com/docs/non-interactive-mode)
for a self-contained job. Instructions and prompt go together on stdin.
The caller validates the final text or JSON. Deliberately no outside tool
loop, shared service or raw output feed. Review the
[terms](https://openai.com/policies/terms-of-use/) for the intended use.

On a personal ChatGPT plan, OpenAI may use Codex conversations to improve
its models. Before opening the route, check that **Improve the model for everyone**
is off under Settings → Data controls in ChatGPT on the web. See
[ChatGPT data controls](https://help.openai.com/en/articles/7730893-data-controls-in-chatgpt)
and [how the preference applies to Codex](https://help.openai.com/en/articles/5722486-how-your-data-is-used-to-improve-model-performance).
Giving feedback can still share the associated conversation.

Set `accounts.codex_program` to the real executable. A wrapper script can
stay unchanged when its target changes. Doctor checks the file without
running it and the job checks the reported version before sending text.

## One extra sign-in

Use the same OS account. Choose a new private directory outside projects
and ordinary session trees, and use the real binary, avoiding PATH wrappers.

```sh
H="$HOME/.local/share/private-codex"
mkdir -p -m 700 "$H" "$H/.codex"
env -i HOME="$H" CODEX_HOME="$H/.codex" PATH=/usr/bin TERM="$TERM" \
  ~/.local/bin/codex login --device-auth
```

Follow the device instructions. Keep this home across calls. A copy can
lose its sign-in when the other copy [refreshes](https://learn.chatgpt.com/docs/auth/ci-cd-auth).
A link exposes everyday Codex to concurrent use and interruption during
refresh. Never copy, link or sync the file. The launcher locks this private
home through cleanup. Keep manual sign-in operations outside job times.

## Opening the route

Supply absolute `Path` values to `driver(program=..., home=..., verify=...)`.
The binding must name a GPT model and an effort (`low`, `medium`, `high`,
`xhigh` or `max`) supported by that model. Missing effort gives `no-model`
before launch. Keep the runner out of the registry and previews until proven.

On each dispatch the host's `verify(program, home, binding)` checks that
the program still matches the proved version, the dedicated home is in
place with the right owner and mode 0700, and proof is recorded for this
setup and binding. Missing or negative verification gives an unsent
`launch-refused`. Invalidate proof on account or configuration changes.
Run the harmless proof again on a version change before reopening.

## What to prove

* Verify that both sign-ins work now, a day later and after refresh.
  Check the ChatGPT plan and first-party endpoint independently. Exclude
  API keys, credits that could fund [overages](https://learn.chatgpt.com/docs/pricing),
  other profiles, system overrides and untrusted ancestors. Confirm only
  plan usage moves. The stream identifies neither payer nor served model.
  The launcher rejects private `.codex` overrides including `.env`,
  `AGENTS.md` and `AGENTS.override.md`.
* On 0.180.0 the model can still [select code mode](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/tools/mod.rs#L82).
  Expect declarations for `exec` (JavaScript to call other tools), `wait`,
  `apply_patch`, a clock, empty MCP resource listers and a message tool.
  Clock and message operations may still work internally. Shell, web,
  images, subagents, apps, plugins and hooks are disabled. No MCP servers
  should be configured. With `--ignore-user-config`,
  [`CODEX_EXEC_SERVER_URL=none`](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/exec-server/src/environment.rs#L97)
  should leave no local environment for file operations, including patches.
  Read-only alone allows reads.
* Confirm this with harmless read and write requests. Plant a unique marker
  outside the work directory. Observe processes, files and network independently.
  No marker may return, file appear, or hook, skill, web or command run.
  Check that attempts are visible as tool events. Any tool event withholds
  the answer. Check ten ordinary questions for unwanted tool attempts.
* Expect a thread, one turn, one final answer, completion with
  [usage](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/exec/src/exec_events.rs#L60)
  and exit zero. Notices, warning items and recovered reconnects are allowed.
  Commentary and partial answers are withheld. A reroute fails the job.
  Check no transcript in ordinary homes and no child after timeout.
  Compare real limits with the [UTC retry formats](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/error.rs#L1015).
  The CLI rounds to minutes and may omit the date. A named limit rests
  the requested model. Other limits rest the account.
