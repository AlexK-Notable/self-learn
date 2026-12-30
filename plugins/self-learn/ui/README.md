# The web UI (`ui/`)

A small web app that runs on your own machine and shows what self-learn
has been doing: what is waiting for your answer, what was decided for
you and why, every lesson, the weekly reports, and the model it has
built of how you decide. You can step in on any of it.

It is a separate Python project from the command-line program in
`../cli/`, and it never changes the ledger itself. Every change goes
through a `self-learn` command, the same ones you could type, so the UI
and the command line cannot disagree about what an action does.

It listens on `127.0.0.1` only. In a Chromium-family browser it opens as
its own window; in other browsers it opens as an ordinary tab.

## What is in the folder

| Path | What it is |
|---|---|
| `src/self_learn_ui/` | The server code. Its own `README.md` maps the files |
| `templates/` | The HTML of each page and page fragment |
| `static/` | The page scripts and styles, one pair per page, plus the htmx library |
| `tests/` | The test suite, including tests that drive the pages in a real browser |
| `scripts/suite` | The sanctioned way to run the whole suite |
| `tools/` | A sandbox for having an agent use the real UI and report what it was like. It has its own README |
| `pyproject.toml`, `uv.lock`, `hatch_build.py` | The project definition, pinned dependencies and build step |

## Running it

Normally you do not start it yourself. `self-learn-ui-open` starts the
service if it is not running and opens or focuses the window, and the
tray icon does the same. The server exits by itself after about ten
idle minutes, so finding it stopped is normal.

To run it in the foreground:

```bash
uv sync --project plugins/self-learn/ui
uv run --no-sync --project plugins/self-learn/ui self-learn-ui serve
```

The pages need a token cookie that the launcher sets, so open the UI
with the launcher rather than by typing the address.

## Running the tests

```bash
plugins/self-learn/ui/scripts/suite
```

For one file, run pytest from this folder so it does not collect the
CLI's tests:

```bash
cd plugins/self-learn/ui && uv run --no-sync pytest tests/<file>.py -q -p no:cacheprovider
```

The browser tests need Playwright's Chromium, installed once with
`uv run --no-sync playwright install chromium-headless-shell`. They fail
loudly when it is missing; `SELF_LEARN_UI_NO_BROWSER=1` is the explicit
way to leave them out.

## Where the design is written down

`docs/specs/self-learn/09-surface-spec.md` and
`docs/specs/self-learn/10-surface-build-plan.md`, and
`docs/ui-data-flow.md` for how a page gets its data.
