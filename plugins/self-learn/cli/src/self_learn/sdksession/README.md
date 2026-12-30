# One SDK session, start to finish (`sdksession/`)

This is the lowest layer of the model-session code. It owns a single
Claude Agent SDK session: connecting, sending a turn, handing back the
messages as they arrive, and shutting the session down without leaving a
process behind.

It exists because two different programs need exactly that. The CLI's
background jobs use it through `../invocation_sdk/`, and the web UI's
chat pane uses it directly. Sharing it means the
shutdown steps and their timings are written once.

## What it does and does not decide

It handles mechanics only. What a session is allowed to do, how its
messages are shown, and which options it starts with are decided by the
caller and passed in as a policy object (`policy.py`). The library
contains no policy of its own.

To keep it usable from both programs it depends on nothing but the
Python standard library and the SDK, and imports no other self-learn
module.

## Files

| File | What it does |
|---|---|
| `session.py` | Connect, send a turn, yield the SDK's messages |
| `policy.py` | The interface a caller's policy meets |
| `teardown.py` | Stopping a session: a bounded interrupt, a disconnect that is never cut short, and ending the child process |
| `ladder.py` | The two timing values the shutdown steps share |
| `children.py` | Finding a session's child process, and ending ones a crashed run left behind |
| `_containment_windows.py` | Keeping the child process contained on Windows |
| `events.py` | The event log and its retention |
| `result.py` | Reads the error detail out of a result, and checks what options the installed SDK supports |
| `toolpaths.py` | Works out which file a write tool is about to touch |
| `fake.py` | A stand-in SDK client for tests |
