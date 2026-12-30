# Starting a model session (`invocation/`)

The miner, the steward, the overseer and a few smaller jobs each need to
start a Claude Code session, give it instructions and a limited set of
tools, and get its result back. This module is the one door all of them
use. No other part of the CLI starts a `claude` process.

Having one door means the rules are stated once: which tools a session
may use and which folders it may read or write, how long it may run, how
a failure is classified, and what gets logged.

Three folders work together:

- **`invocation/`** (this one) is the contract: what a caller asks for
  and what it gets back.
- **`../invocation_sdk/`** carries a request out with the Claude Agent
  SDK. It is the only way a request is carried out today.
- **`../sdksession/`** is the lower layer that owns one SDK session from
  connecting to shutting it down. The web UI's chat pane uses it too.

One-turn calls that need no tools (the occasions reader, titles,
summaries) do not come through here. They go through `../accounts/`,
which can send them to other accounts.

## What a caller states

Each kind of caller is a named **surface**, listed in `contract.py`: the
miner, the steward, the overseer, the inbox's "ask about this" agent,
the analyst that picks a place for `teach --route`, and the retired
drafting worker. A request says which surface it is, the instructions,
the model, and its **containment**: the tools allowed and the paths it
may touch. Containment is plain data in the request, so a test can read
exactly what a session was allowed to do.

## What comes back

An outcome: the result text, what the session used, and, if it failed,
what kind of failure it was (`failure_class.py`). The kind matters
because callers react differently: a lost connection is worth one more
try, an expired login holds the job until someone signs in, and a fault
in the request itself is not retried.

## Files

| File | What it does |
|---|---|
| `contract.py` | The surfaces, the request and outcome shapes, containment, and the interface a backend meets |
| `registry.py` | Hands a request to the backend |
| `failure_class.py` | Sorts a failed call into a kind |
| `fake.py` | A scripted stand-in backend for tests, so no test starts a real model session |

## Where the design is written down

`docs/specs/self-learn/17-invocation-runbook.md`, which also records the
traps that were measured on real machines.
