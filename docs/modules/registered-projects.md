# Registered projects

self-learn records a lesson from anywhere, but it writes instruction
files only into places you have registered. No background job ever
writes into a folder that is not on the list. The code calls a
registered place a "host".

Code: `plugins/self-learn/cli/src/self_learn/hosts.py`. The list is
`hosts.yaml` in the ledger.

## What can be registered

- **One skills root**: the folder that holds your skills as plugins.
  Lessons that belong to a skill, and the skills self-learn writes, land
  here.
- **Any number of projects**: a lesson that belongs to a project is
  written into that project's own instruction files.

Lessons that apply to every session go to your own Claude instruction
files, which need no registration.

## The commands

```
self-learn host add <path> [--skills-root] [--mode git|plain]
self-learn host list
self-learn host set-mode <path> git|plain
self-learn host rebind <old-path> <new-path>
self-learn host remove <path> [--skills-root | --project]
```

Each one checks the path, rewrites `hosts.yaml` and commits it in the
ledger. `rebind` is for a project that moved on disk. These commands are
yours; an agent runs them only under your standing grant, with a reason.

## Two modes

| Mode | What self-learn does there |
|---|---|
| `git` (the default) | Writes the file, commits it in that repository and pushes |
| `plain` | Writes the file and nothing else. Nothing is staged, committed or pushed, and the folder need not be a repository |

A plain project is marked by a `.self-learn-host` file that the
registering command writes. That file, not the fact that the folder is
writable, is what allows a write there. Plain mode suits a repository
whose history you do not want self-learn to touch, a public one for
example.

Only `hosts.py` decides which mode applies. No other code guesses it
from whether a `.git` folder happens to be present.

## Checked at every write, not only at registration

The path is checked when it is registered and again each time something
is about to be written. A `hosts.yaml` edited by hand with a wrong path
therefore cannot cause a file to be created somewhere unexpected.

A broken entry, such as a project that was deleted, does not stop the
list from loading: `host list` shows it marked as broken. An entry with
a key the code does not recognise is refused outright, since silently
ignoring it could change where files are written.

## How lessons find their project

Each project gets an identifier made from its full path plus a short
hash of that path. The hash is there because two different paths can
otherwise produce the same readable name, which would file one project's
lessons under another.

## What the overseer may register

The overseer can register a project itself, in plain mode only, when it
decides lessons belong to a folder that is not on the list. The folder
must be strictly inside your home directory; a folder elsewhere is
reachable only under a root you have listed in `hosts.extra_roots`. Its
report lists each registration with the command that undoes it, and a
project you remove is never registered again.

One rule is applied by code, at most once a day: a folder that is
registered both as the skills root and as a project has one mode, the
skills root's.

## Where the design is written down

`docs/specs/self-learn/13-hosting-and-separation.md` §3 (what the ledger
holds) and §4 (placing lessons across projects), and decisions S-64 and S-112 in
`03-decisions.md`.
