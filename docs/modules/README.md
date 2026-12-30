# Subject pages

Plain-language pages for parts of self-learn that are spread over
several large files and so have no folder README of their own. Each says
what the part is for, how it behaves, which settings steer it, and where
its design is written down.

| Page | What it explains |
|---|---|
| [lesson-life.md](lesson-life.md) | The states a lesson can be in, the actions that move it, and what one action does in order |
| [steward.md](steward.md) | The nightly job that decides what happens to each lesson |
| [hooks.md](hooks.md) | Lessons placed as scripts that block a tool call or warn the agent |
| [inbox.md](inbox.md) | How self-learn reaches you, and what your answer does |
| [premise-check.md](premise-check.md) | The daily check that the facts behind placed lessons still hold |
| [owned-skills.md](owned-skills.md) | The skills self-learn writes, renames and retires |
| [background-service.md](background-service.md) | The one process that runs every nightly job, and their order |
| [settings.md](settings.md) | Where a setting's value comes from, and who may change it |
| [registered-projects.md](registered-projects.md) | The places self-learn is allowed to write instruction files |

For a folder of code, read the `README.md` inside that folder. The map of
the whole command-line package is
[`plugins/self-learn/cli/src/self_learn/README.md`](../../plugins/self-learn/cli/src/self_learn/README.md).
