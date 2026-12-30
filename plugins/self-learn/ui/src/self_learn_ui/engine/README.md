# The chat pane's engine (`engine/`)

The web UI can open a chat with an agent beside a lesson. This folder is
what runs that agent: it starts a Claude Agent SDK session, passes your
messages in, and hands the agent's replies back to the page as a stream
of events.

The agent in the pane is deliberately limited. It has no shell, cannot
start other agents and cannot browse the web. It may read and search
only the ledger, the files self-learn has placed lessons into, and the
plugin's own reference files; anything else is refused with the reason
(`charter.py`). It cannot change a lesson. It can only propose an
action, which you confirm on the page.

## Files

| File | What it does |
|---|---|
| `base.py` | The interface an engine meets, and the events it sends to the page |
| `sdk.py` | The engine that uses the Claude Agent SDK. It is the only one built |
| `charter.py` | The check on every tool call the agent makes |

The session mechanics underneath (connecting, shutting down, ending a
leftover process) are shared with the command-line program and live in
`plugins/self-learn/cli/src/self_learn/sdksession/`.

`SELF_LEARN_PANE_ENGINE` selects the engine. `sdk` is the default; `cli`
is reserved for an engine that is designed but not built, and choosing
it stops with a message saying so.

## Where the design is written down

`docs/specs/self-learn/09-surface-spec.md` §4.
