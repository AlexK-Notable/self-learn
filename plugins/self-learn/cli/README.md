# The command-line program (`cli/`)

This folder is the Python project behind the `self-learn` command and
the background service. Almost everything self-learn does lives here:
capturing lessons, the nightly jobs, the ledger, and every check.
The web UI in `../ui/` is a separate project that calls into this one.

## What is in the folder

| Path | What it is |
|---|---|
| `src/self_learn/` | The code. Its own `README.md` maps every file by the job it belongs to |
| `tests/` | The test suite, about five hundred files |
| `scripts/suite` | The one sanctioned way to run the whole suite |
| `scripts/liveness-acceptance`, `scripts/liveness-acceptance-windows` | Acceptance checks that make real model calls. A person runs them by hand; an agent never does |
| `scripts/gen-hook-rules-ctype` | Regenerates one generated source file |
| `pyproject.toml`, `uv.lock`, `hatch_build.py` | The project definition, the pinned dependencies and the build step that bundles the skill's reference files |
| `_test_*.py`, `conftest.py`, `test-skip-reasons.toml` | Test plumbing: the guard that fails a run when a test silently stops running, and the short list of accepted reasons for a skip |

## Running it

Sync the project once, then run without re-syncing:

```bash
uv sync --project plugins/self-learn/cli
uv run --no-sync --project plugins/self-learn/cli self-learn --help
```

`install.sh` at the repository root links a `self-learn` command into
`~/.local/bin` that does the same, so the working tree is what runs.

The default ledger is your real data. For any experiment, point the
program at a scratch ledger by setting `SELF_LEARN_HOME` and
`XDG_CACHE_HOME` to temporary folders first.

Three read-only health views are safe to run at any time:
`self-learn --selftest`, `self-learn doctor settings` and
`self-learn doctor invocation`.

## Running the tests

```bash
plugins/self-learn/cli/scripts/suite            # the whole suite, in parallel
SUITE_WORKERS=4 plugins/self-learn/cli/scripts/suite
```

For one file:

```bash
uv run --no-sync --project plugins/self-learn/cli pytest tests/<file>.py -p no:cacheprovider -q
```

No test starts a real model session. The suite blocks that on purpose,
and tests use scripted stand-ins instead.

## Where the rules are

`CLAUDE.md` at the repository root holds the working rules for changing
this code, including which commands are reserved for a person. The
design is in `docs/specs/self-learn/`.
