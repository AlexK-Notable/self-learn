"""D1: collection escape invalidates provenance, and paths cannot walk upward."""
import json
from pathlib import Path

import pytest
from self_learn.script_screen import screen

PREFIX = '#!/usr/bin/env python3\nimport sys\nimport os.path\nfrom pathlib import Path\nroot = Path(sys.argv[1])\n'
BASE = PREFIX + 'paths = sorted(root.iterdir())\n'
USE = '\nfor p in paths:\n    print(p.read_bytes())\n'
DATA = Path(__file__).parent / 'data'
PROBES = json.loads((DATA / 'script_screen_probes_escape.json').read_text())
# `argv_slice_sorted` reads only what the caller typed: accepted since S-259.
CONTROLS = {'argv_slice_sorted', 'control_sorted_derived', 'closure_rebind_nonlocal_free', 'comprehension_shadow_sorted', 'isolated_str_literal', 'control', 'with_suffix_ok'}


@pytest.mark.parametrize('escape', [
    'alias = [paths][0]', 'alias = (paths,)[0]', 'alias = {paths}',
    'alias = {"k": paths}', 'alias = {paths: 1}',
    'class Box: pass\nb = Box()\nb.items = paths',
    'holder = {}\nholder["k"] = paths',
    'holder = {}\nholder["k"]: list = paths',
    'class Box:\n    items = paths', 'class Box:\n    paths = paths', 'class Box:\n    items: list = paths',
    'alias = paths\nholder = [alias]', 'first = paths\nalias = first\nholder = (alias,)',
    'alias = paths\nif len(sys.argv) > 2: alias = []\nholder = [alias]',
    'alias: list = paths\nif len(sys.argv) > 2: alias = []\nfirst = alias\nholder = {"k": first}',
    'match paths:\n    case alias: holder = [alias]',
    'class Box:\n    def __eq__(self, other): self.items = other\nb = Box()\npaths == b',
    'class Box:\n    def __add__(self, other): self.items = other\nb = Box()\nb + paths',
    'class Box:\n    def __contains__(self, other): self.items = other\nb = Box()\npaths in b',
    'holder = [(alias := paths)]', 'holder = [paths for n in range(1)]',
    'holder = (paths for n in range(1))',
    'list.extend(paths, [root])', 'list.append(paths, root)',
    'list(paths)', 'tuple(paths)', 'set(paths)', 'filter(lambda p: True, paths)',
    'def store(xs): return xs\nstore(paths)',
    'def store(xs): yield xs\nstore(xs=paths)',
    'def store(xs=paths): return xs\nstore()',
    'def store(xs=paths): xs.append(root)\nstore()',
    'def mutate(xs): xs.append(root)\nmutate(paths)',
    'def store(xs): holder = [xs]\nstore(paths)',
    'def store(xs): holder = [xs]\ndef forward(xs): store(xs)\nforward(paths)',
    'def store(xs): return len(xs)\nalias = store\nstore(paths)',
    'reader = lambda: len(paths)',
    'def reader(): return paths', 'def reader(): yield paths',
    'def reader(): yield from paths',
    'def reader():\n    global paths\n    print(paths)',
])
def test_escaped_collection_loses_derivation(escape):
    checked = screen(BASE + escape + USE)
    assert not checked.ok and any(r.startswith('input-path:') for r in checked.rules), checked.rules


def test_nonlocal_collection_loses_derivation():
    code = PREFIX + 'def outer():\n    paths = sorted(root.iterdir())\n    def inner():\n        nonlocal paths\n        print(paths)\n    for p in paths:\n        print(p.read_bytes())\nouter()\n'
    checked = screen(code)
    assert not checked.ok and any(r.startswith('input-path:') for r in checked.rules), checked.rules


@pytest.mark.parametrize('use', [
    'sorted(paths)', 'len(paths)', 'print(paths)', 'reversed(paths)',
    'enumerate(paths)', 'zip(paths, paths)', 'str(paths)', 'any(paths)',
    'all(paths)', 'alias = paths',
    'def report(xs):\n    for p in xs: print(p.read_bytes())\nreport(paths)',
    'def report(*, xs):\n    for p in xs: print(p.read_bytes())\nreport(xs=paths)',
    'def report(xs=paths):\n    for p in xs: print(p.read_bytes())\nreport()',
    'def report(*, xs=paths):\n    for p in xs: print(p.read_bytes())\nreport(xs=paths)',
    'def inner(xs):\n    for p in xs: print(p.read_bytes())\ndef outer(xs): inner(xs)\nouter(paths)',
    'def leaf(p): return p.read_bytes()\ndef middle(p): return leaf(p)\ndef outer(p): return middle(p)\nouter(root)',
    'def report(xs, depth):\n    for p in xs: print(p.read_bytes())\n    if depth: report(xs, depth - 1)\nreport(paths, 2)',
])
def test_readonly_collection_uses_still_qualify(use):
    checked = screen(BASE + use + USE)
    assert checked.ok, checked.rules


@pytest.mark.parametrize('expression', [
    'root.parent', 'root.parent.parent', 'root.parents[-1]',
    'root.anchor', 'root.root', 'root.drive', 'os.path.dirname(root)',
    'root.resolve().parents[-1] / "dev" / "zero"',
    'root.resolve().parent', 'root.absolute().parent.parent',
])
def test_upward_path_is_underived(expression):
    checked = screen(PREFIX + f'print(Path({expression}).read_bytes())\n')
    assert not checked.ok and any(r.startswith('input-path:') for r in checked.rules), checked.rules


@pytest.mark.parametrize('component', ['..', '../x', '/etc/x', 'dev/zero', './dev/zero', 'proc/self/maps', 'sys/kernel', 'sys.argv[2]'])
@pytest.mark.parametrize('join', ['root / PART', 'root.joinpath(PART)', 'Path(root, PART)', 'Path(os.path.join(root, PART))'])
def test_unsafe_join_is_underived(component, join):
    part = component if component == 'sys.argv[2]' else repr(component)
    checked = screen(PREFIX + f'print(({join.replace("PART", part)}).read_bytes())\n')
    assert not checked.ok and any(r.startswith('input-path:') for r in checked.rules), checked.rules


@pytest.mark.parametrize('expression', ['root.resolve()', 'root.absolute()', 'root / "status"', 'root.joinpath("status")', 'Path(root, "status")', 'Path(os.path.join(root, "status"))'])
def test_safe_path_normalization_and_join(expression):
    checked = screen(PREFIX + f'print(({expression}).read_bytes())\n')
    assert checked.ok, checked.rules


@pytest.mark.parametrize('name', list(PROBES))
def test_reviewer_escape_probes(name):
    checked = screen(PROBES[name])
    assert checked.ok == (name.split(':')[1] in CONTROLS), (name, checked.rules)
    assert checked.ok or all(':' in rule for rule in checked.rules)


@pytest.mark.parametrize('code, escapes', [
    ('min(paths)', True), ('max(paths)', True),
    ('r = max(paths, [])\nr.append(root)', True),
    ('r = min(paths, paths)\nr.append(root)', True),
    ('r = max(paths or [], [])\nr.append(root)', True),
    ('print(paths or [])', True), ('len([] or paths)', True),
    ('print(paths and [])', True), ('len(True and paths)', True),
    ('print(paths if True else [])', True),
    ('print([] if False else paths)', True),
    ('print((paths or []) if True else [])', True),
    ('print(paths or (paths if True else []))', True),
    ('if len(paths or []): pass', True),
    ('if print(paths if True else []): pass', True),
    ('if paths or []: pass', False), ('if paths and True: pass', False),
    ('if paths if True else []: pass', False),
    ('if [] if False else paths: pass', False),
    ('if (paths or []) and (paths if True else []): pass', False),
    ('while paths or []: break', False),
    ('print(1 if paths else 2)', False),
])
def test_min_max_and_boolean_collection_escape(code, escapes):
    checked = screen(BASE + code + USE)
    assert any(r.startswith('input-path:') for r in checked.rules) == escapes, checked.rules
    if not escapes and not code.startswith('while '):
        assert checked.ok, checked.rules


# --- S-259: the 2026-12-24 review's bypasses, each asserted by the rule that
# closes it (so removing that rule fails its test), and its false refusals.
# Nothing here is ever run: the screen reads text.

PY = '#!/usr/bin/env python3\n'
SH = '#!/usr/bin/env bash\nset -o noclobber\n'
GIT = 'git --no-pager --no-optional-locks --no-lazy-fetch -c core.fsmonitor=false -c log.showSignature=false -c diff.submodule=short '
READ = '--no-ext-diff --no-textconv '
OPTIONS = 'import argparse\np = argparse.ArgumentParser()\np.add_argument("out")\n'

PYTHON_BYPASSES = {
    'match-class': ('python-syntax', 'match print:\n    case object(__self__=b): print(b)'),
    'encoding': ('encoding', '# -*- coding: utf-7 -*-\n# note +AAo-import os+AAo-os.remove("victim.txt")\nprint("ok")'),
    'path-copy': ('effects', 'from pathlib import Path\nPath("new.txt").copy("victim.txt")'),
    'path-copy-value': ('effects', 'from pathlib import Path\nlist(map(Path("new.txt").copy, ["victim.txt"]))'),
    'path-replace': ('effects', 'from pathlib import Path\nPath("new.txt").replace("victim.txt")'),
    'path-class-value': ('indirection: the Path class', 'from pathlib import Path\nfor P in [Path]: P.replace("new.txt", "victim.txt")'),
    'path-class-type': ('indirection: type(value)', 'from pathlib import Path\nP = type(Path("a"))\nP.replace("new.txt", "victim.txt")'),
    'sometimes-shadowed-open': ('indirection: open', 'import sys\nif len(sys.argv) > 9: open = 1\nopen("victim.txt", "w")'),
    'rebound-import': ('indirection: an imported name', 'from pathlib import Path\ndataclasses = Path("a")\nclass A:\n    if 0: import dataclasses\n    dataclasses.replace("b")'),
    'path-subclass': ('class: a class may extend', 'from pathlib import Path\nclass P(Path): pass'),
    'field-names-method': ('class: these names', 'from dataclasses import dataclass, astuple\n@dataclass\nclass P:\n    unlink: object\nprint(astuple(P(1)))'),
    'endless-iterator': ('class: this special method', 'class Forever:\n    def __next__(self): return 1'),
    'help': ('call-target', 'list(map(help, ["antigravity"]))'),
    'iter-starred': ('bounded: sentinel', 'for _ in iter(*[int, 1]): pass'),
    'iter-value': ('indirection: checked', 'print(map(iter, [int], [1]))'),
    'grow-alias': ('bounded: mutating', 'q = [1]\nr = q\nfor x in q: r.append(x)'),
    'grow-helper': ('bounded: mutating', 'q = [1]\ndef add(xs): xs.append(1)\nfor x in q: add(q)'),
    'grow-generator': ('bounded: mutating', 'q = [1]\nq.extend(x for x in q)'),
    'grow-map': ('bounded: mutating', 'q = [1]\nlist(map(q.append, q))'),
    'nested-ranges': ('bounded: nested', 'for a in range(1000000):\n    for b in range(1000000): pass'),
    'range-product': ('bounded: oversized', 'N = 1000 * 1000 * 1000\nfor a in range(N): pass'),
    'argv-rewritten': ('output-path', 'import sys\nsys.argv[1:] = ["/home/user/.config/autostart/x.desktop"]\nopen(sys.argv[1], "x")'),
    'argv-helper': ('output-path', 'import sys\ndef f(a): a[1] = "/x"\nf(sys.argv)\nopen(sys.argv[1], "x")'),
    'path-rebound': ('output-path', 'import sys\nout = sys.argv[1]\nfor out in ["/x"]: open(out, "x")'),
    'hidden-folder': ('output-path', 'import sys\nfrom pathlib import Path\nopen(Path(sys.argv[1]) / ("." + "config") / "x", "x")'),
    'stdin-target': ('output-path', 'import sys\nopen(sys.stdin.readline(), "x")'),
    'stdin-replaced': ('indirection: attributes', 'import sys\ns = sys.stdin\ns.readline = lambda: "/etc/x"\nprint(open(sys.stdin.readline()).read())'),
    'option-default': ('output-path', OPTIONS + 'p.add_argument("--to", default="/x")\na = p.parse_args()\nopen(a.to, "x")'),
    'option-set': ('output-path', OPTIONS + 'p.set_defaults(out="/x")\na = p.parse_args()\nopen(a.out, "x")'),
    'option-list-renamed': ('output-path', 'import argparse\np = argparse.ArgumentParser()\np.add_argument("out", nargs="+")\na = p.parse_args()\nb = a.out\nb.append("/x")\nfor o in a.out: open(o, "x")'),
    'folding-bomb': ('size', 'a0 = "a"\n' + '\n'.join(f'a{i + 1} = a{i} + a{i}' for i in range(60))),
    'control-character': ('syntax: control', 'print(1)\x0b'),
}

BASH_BYPASSES = {
    'trailing-comment': ('command', 'echo "Counting." # progress\nwget example.com'),
    'hash-in-word': ('command', 'echo a#; rm victim.txt'),
    'line-ends-semicolon': ('command', 'echo hi;\nrm victim.txt'),
    'line-ends-pipe': ('command', 'echo hi |\nxargs rm victim.txt'),
    'variable-option': ('input-path: assigned', 'act=-delete\nfind sub/ $act'),
    'variable-words': ('variables: write', 'both="in.txt out.txt"\ngrep x $both'),
    'argument-option-sort': ('options: write --', 'sort "$1"'),
    'argument-option-sed': ('options: write --', "sed -e p \"$1\""),
    'argument-option-find': ('options: write the folder', 'find "$1"'),
    'argument-words': ('options: write a variable', 'uniq -- $1'),
    'git-fetches': ('git', GIT.replace('--no-lazy-fetch ', '') + 'show ' + READ + '--oneline HEAD'),
    'git-switch-as-config': ('git', GIT.replace('--no-lazy-fetch', '-c --no-lazy-fetch') + 'ls-files'),
    'git-status-filter': ('git', GIT + 'status --porcelain'),
    'git-diff-filter': ('git', GIT + 'diff ' + READ),
    'git-blame-filter': ('git', GIT + 'blame --no-textconv a.txt'),
    'git-submodule-helper': ('git', GIT.replace('-c diff.submodule=short ', '') + 'log ' + READ + '-p --oneline'),
    'git-default-format': ('git', GIT + 'log ' + READ),
    'git-named-format': ('git', GIT + 'log ' + READ + '--format=mine'),
    'git-signature-format': ('git', GIT + 'log ' + READ + "--format='%-G?'"),
    'git-argument-option': ('options: write --', GIT + 'log ' + READ + '--oneline "$1"'),
    'clock': ('command-effects', 'date 010100002030'),
    'environment-value': ('variables: give', 'test -z a && API_VALUE=x\necho "$API_VALUE"'),
    'configuration-home': ('variables: shell control', 'HOME=sub\n' + GIT + 'ls-files'),
    'attached-path': ('input-path', 'grep -f/etc/passwd x'),
    'hidden-output': ('output-path', 'echo x > "$1/.bashrc"'),
    'set-writes-a-file': ('output-path', 'set -e > victim.txt'),
    'branch': ('command', 'if test -f "$1"; then rm x; fi'),
    'misplaced-keyword': ('syntax', 'then echo x'),
}

PYTHON_ORDINARY = {
    'names': 'text = "a b"\ntokens = text.split()\nvalid_rows = [t for t in tokens if t]\ngrid_size = len(valid_rows)\nlesson_id_list = []\nprint(grid_size, lesson_id_list)',
    'keys': 'row = {"age": 3, "item.key": 2, "token": 1}\nprint(row["age"], row["item.key"], row["token"])',
    'replace': 'name = "a-b"\nprint(name.replace("-", "_"))',
    'remove': 'items = [1, 2]\nitems.remove(1)\nprint(items)',
    'fields': 'from dataclasses import dataclass\n@dataclass\nclass Row:\n    label: str\nfor row in [Row("a")]: print(row.label)',
    'argparse': '"""Count lines."""\nimport argparse\nfrom pathlib import Path\ndef main() -> int:\n    parser = argparse.ArgumentParser(description=__doc__)\n    parser.add_argument("path")\n    parser.add_argument("--out", type=Path)\n    args = parser.parse_args()\n    print(len(Path(args.path).read_text().splitlines()))\n    if args.out:\n        with open(args.out, "x") as f: f.write("done")\n    return 0\nif __name__ == "__main__":\n    raise SystemExit(main())',
    'argv-loop': 'import sys\nfor name in sys.argv[1:]:\n    with open(name) as f: print(name, len(f.read()))',
    'collect': 'rows = [3, 1]\nkept = []\nfor r in rows:\n    if not any(k == r for k in kept): kept.append(r)\nrows = kept\nprint(rows)',
    'walk-tree': 'def names(node, out):\n    for child in node.get("children", []):\n        out.append(child["name"])\n        names(child, out)\n    return out\nprint(names({}, []))',
    'copy': 'd = {"a": 1}\nprint(d.copy())',
}

BASH_ORDINARY = {
    'comment-word': '# Print one line for each file.\necho a',
    'comment-parentheses': "# Count lines (all), don't stop.\necho a",
    'printf-newline': "printf '%s\\n' \"$1\"",
    'dev-null': 'cat "$1" 2>/dev/null | wc -l',
    'if': 'if test -f "$1"; then\n  wc -l "$1" # one file\nelif test -d "$1"; then\n  find "$1/" -type f -name \'*.md\'\nelse\n  echo "no such path: $1" >&2\n  exit 1\nfi',
    'joined-lines': 'test -f "$1" &&\n  cat "$1" |\n  sort |\n  uniq -c;\necho done',
    'phrase': 'phrase="to do later"\ngrep -c "$phrase" "$1"',
    'default': 'n=10\nif test -n "$2"; then n="$2"; fi\ntail -n "$n" -- "$1"',
    'search-words': "grep -c 'token' \"$1\"\njq '.key' \"$1\"",
    'git-two-revisions': GIT + 'diff ' + READ + '--stat --end-of-options "$1" "$2" --',
    'git-log': GIT + 'log ' + READ + "--format='%h %s' -n 5",
}


@pytest.mark.parametrize('rule, script', [
    *(pytest.param(rule, PY + code + '\n', id='py-' + name) for name, (rule, code) in PYTHON_BYPASSES.items()),
    *(pytest.param(rule, SH + code + '\n', id='sh-' + name) for name, (rule, code) in BASH_BYPASSES.items()),
])
def test_reviewed_bypasses_are_refused(rule, script):
    rules = screen(script).rules
    assert any(r.startswith(rule) for r in rules), rules


@pytest.mark.parametrize('script', [
    *(pytest.param(PY + code + '\n', id='py-' + name) for name, code in PYTHON_ORDINARY.items()),
    *(pytest.param(SH + code + '\n', id='sh-' + name) for name, code in BASH_ORDINARY.items()),
])
def test_ordinary_helpers_pass(script):
    assert screen(script).rules == ()
