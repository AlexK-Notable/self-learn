# The `self_learn_ui` package: a map

The server behind the web UI. It is a FastAPI app that renders HTML on
the server and updates parts of a page in place, so there is very little
JavaScript state to keep in step.

Two rules shape the code:

- **A page never reads the ledger directly.** All reading goes through
  `ledger.py`, which asks the background service or the `self-learn`
  command for data.
- **A page never changes the ledger directly.** Every action is a
  `self-learn` command run through `runner.py`.

## The app itself

| File | What it does |
|---|---|
| `app.py` | Builds the app: the routes, the security layer, the live-update channel |
| `cli.py` | The `self-learn-ui` command (`serve` is what the service runs) |
| `env.py` | Reads the environment variables the UI understands |
| `middleware.py` | The security layer: local requests only, and the token every page needs |
| `idle.py` | Exits the server after it has been idle for a while |
| `sse.py` | The channel that pushes live updates to an open page |
| `uilog.py` | The UI's own capped log file |
| `_package_data.py` | Where the templates and static files are |

## Reading and acting

| File | What it does |
|---|---|
| `ledger.py` | The one module that fetches data for pages |
| `readcache.py` | A short-lived cache of those reads, shared by the pages |
| `prefetch.py` | Fetches the next lesson ahead of time while you read the current one |
| `runner.py` | Runs a `self-learn` command for an action and reports what happened |
| `models.py` | Works out what each screen should show from the data, with no input or output of its own |
| `rendering.py` | Turns Markdown into safe HTML |
| `keymap.py` | The one table of keyboard shortcuts, used by the footer, the help overlay and the page scripts |
| `place_names.py` | Plain names for places a lesson can go |

## The pages

| Page | Files |
|---|---|
| Today, a bucket, one lesson, and the confirm-before-acting bar | `routes.py`, `today_routes.py`, `today_view.py`, `title_routes.py` |
| Inbox and the workspace for one item | `inbox_routes.py`, `ask_runner.py` |
| Decisions | `decision_routes.py` |
| Lessons | `library_routes.py`, `library_view.py` |
| Weekly reports | `weekly_routes.py`, `report_view.py`, `summary_routes.py` |
| Health | `health_routes.py`, `health.py`, `charts.py` |
| You: the findings | `you_findings_routes.py`, `you_findings_view.py` |
| You: the model behind them | `you_routes.py`, `you_view.py`, `you_model_view.py`, `you_links.py` |
| You: a conversation about the model | `you_talk_routes.py`, `you_talk_view.py` |
| Settings | `settings_routes.py`, `settings_view.py` |

A `*_routes.py` file answers requests for a page; the matching
`*_view.py` or plain module shapes the data for the template.

## The chat pane beside a lesson

On a lesson's page you can open a chat with an agent that can read the
lesson and its surroundings and propose an action, which you then
confirm or drop.

| File or folder | What it does |
|---|---|
| `pane.py` | Manages the one live chat session |
| `engine/` | Runs that session with the Claude Agent SDK. **Has a README.** |
| `proposals.py` | An action the agent proposes, held until you confirm it |
| `doctrine.py` | Assembles the instructions the chat agent is given |
| `store.py` | Saves the chat so it can be shown again later |
| `chat_usage.py` | Records what the chat used in the usage database |

## Windows

`open_windows.py` is the launcher and `tray_windows.py` the tray icon on
Windows; `tray_icons/` holds the icon files. On Linux those two jobs are
done by the scripts in `plugins/self-learn/scripts/`.
