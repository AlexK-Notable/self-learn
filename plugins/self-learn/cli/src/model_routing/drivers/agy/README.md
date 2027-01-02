# One Gemini answer on a Google login

Closed by default. Supply absolute `Path` values to
`driver(program=..., home=..., verify=...)`. The host pins the official
binary and a dedicated mode 0700 home outside projects and ordinary session
trees. Its `verify(program, home, binding)` must confirm the proof below on
every dispatch. Omit it until proven. Missing or negative proof returns
an unsent `launch-refused`. Keep an unproved runner out of previews too.

This deliberately uses the owner's unmodified [headless CLI](https://antigravity.google/docs/cli/headless/)
for one self-contained job. One JSON user message on stdin contains the
instructions and prompt. EOF ends the input. The caller validates the answer,
including JSON. No external tool results, persistent service, raw output
proxy or shared use. Review [terms §§4–6](https://antigravity.google/terms/)
and the account's data controls before sending any private material.

## Proof before opening

* Use an isolated OS identity and credential store. Authenticate afresh via
  the official [personal Google login](https://antigravity.google/docs/install/)
  in this home. Never copy or link credentials or expose the everyday keyring.
  Verify refresh, storage and ordinary login independence. Keep keys, ADC,
  Cloud projects, endpoint overrides, credit overages and inherited settings
  absent. Verify the chosen plan before sending. Prove the session
  [settings](https://antigravity.google/docs/settings/) take effect in time.
  If this setup needs a shared keyring or ambient configuration, stay closed.
* Provision only the following host-controlled
  [agent](https://antigravity.google/docs/subagents/?tab=cli) at
  `.gemini/config/agents/one-answer.md` in that home. Pin its contents.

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

* Check the exact Gemini catalogue slug including effort. Prove this agent
  selection works for the main turn. Require an empty tool list and
  request-review mode. With harmless probes and independent observation,
  confirm no hooks, plugins, skills, subagents, MCP, commands, file access by
  the model or web access. Check the ordinary homes stay untouched and no
  process survives the deadline. Recheck after upgrades or state changes.
  Session history may remain in the private home. The CLI has no documented
  equivalent of Codex ephemeral mode.
* Confirm single-turn success, usage totals and actual failure strings on
  this version. The init model identifies configuration only. The error
  examples in the tests are synthetic. Check both allowance windows and
  reset syntax separately from pacing. Unknown errors stay unknown.
