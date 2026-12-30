# Running a session with the Agent SDK (`invocation_sdk/`)

`../invocation/` defines what it means to ask for a model session. This
folder carries the request out, using the Claude Agent SDK to run a
Claude Code session inside self-learn's own process. It is the only
backend there is; start with `../invocation/README.md` for the overall
picture.

## What it takes care of

- **Building the session** from a request: the model, the instructions,
  the tools, the turn limit (`backend.py`).
- **Enforcing what the session may touch.** Every tool call the model
  makes passes a permission check first, which refuses anything outside
  the tools and paths the request allowed and says why (`charter.py`).
- **Keeping a record** of what the session did, as a log of events with
  a retention limit (`events.py`).
- **Shutting down cleanly.** A session that overruns is interrupted,
  then disconnected, then its child process is ended, in that order and
  each with a time limit. A start-of-run sweep ends child processes that
  an earlier crashed run left behind (`lifecycle.py`).
- **Provider settings**, such as running through Amazon Bedrock, in one
  place (`provider_env.py`).

## Files

| File | What it does |
|---|---|
| `backend.py` | Runs a request as an SDK session and turns the result into an outcome |
| `charter.py` | The permission check on every tool call |
| `events.py` | The event log of a session |
| `lifecycle.py` | Stopping a session and cleaning up its child process |
| `provider_env.py` | The environment a provider other than Anthropic needs |

## Where the design is written down

`docs/specs/self-learn/17-invocation-runbook.md`.
