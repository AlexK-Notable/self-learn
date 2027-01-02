# One answer on a ChatGPT login

Closed by default. Supply absolute `Path` values to
`driver(program=..., home=..., verify=...)`. The host owns the real, pinned
Codex binary (no shell wrapper or PATH lookup), a dedicated mode 0700 home
outside projects and normal session trees, and the decision to enable it.
The host's `verify(program, home, binding)` must confirm the proof below
on every dispatch. Omit the verifier until proven. A missing or negative
check returns an unsent `launch-refused`. Keep an unproved runner out of
the registry so previews also skip it.

Use only for the owner's own self-contained jobs through the unmodified
[non-interactive CLI](https://learn.chatgpt.com/docs/non-interactive-mode).
One launch reads instructions and prompt together on stdin. The caller
validates the answer, including JSON. Deliberately no external tool loop,
daemon, shared credentials, output feed or raw inference service.
Review the [terms](https://openai.com/policies/terms-of-use/) for the intended use.

## Proof before opening

* Sign in afresh to ChatGPT through Codex under the private HOME with
  CODEX_HOME at its `.codex` directory and file storage. Serialize access.
  Keep this state across launches. Never seed, link or synchronize a login
  with the everyday one. [Refresh can replace the token](https://learn.chatgpt.com/docs/auth/ci-cd-auth).
  Even a failed login check can [clear saved credentials](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/login/src/auth/manager.rs#L1544).
* Verify the personal plan, overages off, default first-party endpoint,
  exact model and explicit effort. Exclude keys, alternate auth, shared
  state, other profiles, managed overrides, dotenv and untrusted ancestors.
  Repeat after refresh and confirm the everyday login still works. The
  forced login option admits several auth modes. JSONL proves no payer.
* With harmless input and independent process, file and network observation,
  verify no other config, hooks, skills, MCP, plugins, subagents, web or file
  operations by the model. Require effective tool denial, including patching.
  Exercise a request for each operation and check no effect. Read-only allows
  reads. Even an uneventful stream can hide [hook activity](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/exec/src/event_processor_with_jsonl_output.rs#L659).
  Check no transcript in ordinary homes, no spill outside the job and no
  child after timeout. Revoke proof on binary, configuration or account change.

The parser accepts a single completed turn, withholds all deltas, rejects
reroutes and tool items, and uses the terminal
[usage counters](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/exec/src/exec_events.rs#L60).
The requested model is not evidence of the served model. Check real errors
against the [UTC retry time formats](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/error.rs#L1015)
before relying on rest times. The CLI rounds to minutes and may omit the date.
