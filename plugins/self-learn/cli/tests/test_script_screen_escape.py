"""S-259: the helper-script screen. Python is refused whole; Bash is read
against a list of what it allows. Each refusal is asserted by the rule that
makes it, so removing that rule fails its test.
Nothing here is ever run: the screen reads text."""
import json
import time
from pathlib import Path

import pytest
from self_learn.script_screen import PYTHON, screen

PROBES = json.loads((Path(__file__).parent / 'data/script_screen_probes.json').read_text())
PY = '#!/usr/bin/env python3\n'
SH = '#!/usr/bin/env bash\nset -o noclobber\n'
GIT = 'git --no-pager --no-optional-locks --no-lazy-fetch -c core.fsmonitor=false -c log.showSignature=false -c diff.submodule=short '
READ = '--no-ext-diff --no-textconv '


@pytest.mark.parametrize('script', [
    pytest.param(PY + 'print(1)\n', id='plain'),
    pytest.param(PY.replace('\n', '\r\n') + 'print(1)\r\n', id='windows-lines'),
    pytest.param('#!/opt/tools/python3.13 -I\nprint(1)\n', id='another-python'),
    pytest.param(PY + 'def f[T: str](x: T): return x\n', id='bounded-type-parameter'),
    pytest.param(PY + 'print(', id='broken'),
    pytest.param(PY + '#' * 70_000, id='long'),
    pytest.param('#!/usr/bin/env bash\nimport sys\nprint(len(sys.argv))\n', id='bash-shebang'),
    pytest.param('#!/usr/bin/env bash\n"""\nset -o noclobber\necho a\n"""\nprint(1)\n', id='bash-inside-a-string'),
    pytest.param('import sys\nprint(len(sys.argv))\n', id='no-shebang'),
])
def test_python_is_refused_with_one_plain_reason(script):
    checked = screen(script)
    assert (checked.language, checked.rules) == ('python', (PYTHON,)) and not checked.ok
    assert 'Write this helper in Bash' in PYTHON


@pytest.mark.parametrize('body', [
    'python3 -c "print(1)"', 'exec python3 "$1"', '/usr/bin/python3 "$1"', 'python3 < "$1"', 'cat "$1" | python3',
    'if test -f "$1"; then python3 "$1"; fi', 'x=$(python3 "$1")', '"python3" "$1"', "python3 <<'EOF'\nprint(1)\nEOF",
])
def test_bash_that_starts_python_is_refused(body):
    checked = screen(SH + body + '\n')
    assert checked.language == 'bash'
    assert any(r.startswith(('command: not on the local', 'shell-syntax: this shell construct is refused: exec')) for r in checked.rules), checked.rules


@pytest.mark.parametrize('script', ['', '\n', '#!', SH, SH + '\ud800', SH + 'x=$(', SH + 'x=$(echo', SH + 'x="$(echo a)', SH + '[', SH + 'awk', SH + 'if', SH + 'fi',
                                    SH + 'grep', SH + '"' * 30_001, SH + '$(' * 30_000, SH + 'x=$(' * 15_000, SH + 'if ' * 20_000, 'x' * 70_000])
def test_the_screen_answers_and_never_raises(script):
    assert screen(script).ok == (script == SH)


@pytest.mark.parametrize('name', list(PROBES))
def test_earlier_reviews_probes(name):
    rule, script = PROBES[name]
    rules = screen(script).rules
    assert any(r.startswith(rule + ':') for r in rules) if rule else rules == (), rules


def test_a_long_printf_format_is_screened_quickly():
    began = time.monotonic()
    rules = screen(SH + "printf '%" + '0' * 30_000 + "'\n").rules
    assert any(r.startswith('printf-format') for r in rules) and time.monotonic() - began < 2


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
    'argument-words': ('variables: write', 'uniq -- $1'),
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
    'set-writes-a-file': ('output-path', 'set -e > victim.txt'),
    'branch': ('command', 'if test -f "$1"; then rm x; fi'),
    'misplaced-keyword': ('syntax', 'then echo x'),
    'control-character': ('syntax: control', 'echo a\x0b'),
    'windows-lines': ('syntax: control', 'echo a\r'),
    # Second review, 2026-12-24: an option that takes no value hid the next word.
    'git-blame-hidden-option': ('options: unsupported git', GIT + 'blame --no-textconv -n --textconv HEAD -- a.txt'),
    'git-blame-hidden-file': ('options: unsupported git', GIT + 'blame --no-textconv -n --contents=/etc/fstab HEAD -- a.txt'),
    'git-blame-log-option': ('options: unsupported git', GIT + 'blame --no-textconv --grep --textconv HEAD -- a.txt'),
    'git-cat-file-filters': ('options: unsupported git', GIT + 'cat-file -n --filters HEAD:a.txt'),
    'git-log-count-word': ('git', GIT + 'log ' + READ + '--oneline -n --ext-diff -p'),
    'git-diff-count-word': ('options: unsupported git', GIT + 'diff ' + READ + '-n --ext-diff --cached'),
    'stat-hidden-path': ('input-path: local', 'stat -t /etc/fstab other'),
    'stat-hidden-credential': ('credentials: a path', 'stat -t sub/token other'),
    'grep-directories': ('options: unsupported', 'grep --directories=recurse x sub/'),
    'grep-devices': ('options: unsupported', 'grep -D read x sub/'),
    'grep-tree-literal': ('input-path: grep -r', 'grep -r x sub/'),
    'grep-tree-nothing': ('input-path: grep -r', 'grep -rn x'),
    'grep-tree-assigned': ('input-path: grep -r', 'd=sub\ngrep --recursive x "$d"'),
    'empty-condition': ('syntax', 'if then echo a; fi'),
    'empty-branch': ('syntax', 'if true; then\nfi'),
    'special-variable': ('variables: shell control', 'DIRSTACK=x\ncat "$DIRSTACK/notes"'),
    'coreutils-variable': ('variables: shell control', '_POSIX2_VERSION=199209\nuniq a'),
    'tail-follows': ('bounded', 'tail -f -- "$1"'),
    # What `name=$(...)`, `[`, `$0`, `$#` and awk must not open.
    'output-command': ('command', 'x=$(rm victim.txt)'),
    'output-quoted-command': ('command', 'x="$(echo a; rm victim.txt)"'),
    'output-later-command': ('command', 'x=$(echo a)\nrm victim.txt'),
    'output-redirect': ('output-path', 'x=$(echo a > victim.txt)'),
    'output-comment': ('shell-syntax', 'x=$(echo a # )\nrm victim.txt\n)'),
    'output-nested': ('shell-syntax: evaluation', 'x=$(y=$(echo a) )'),
    'output-argument': ('shell-syntax: name=$(command) must', 'echo x=$(echo a)'),
    'output-for-one-command': ('shell-syntax: name=$(command) must', 'x=$(echo a) cat "$1"'),
    'output-unclosed': ('syntax: name=', 'x=$(echo a'),
    'output-empty': ('syntax: name=', 'x=$()'),
    'output-as-file': ('variables: text taken', 'x=$(echo /etc/passwd)\ncat "$x"'),
    'output-as-tested-file': ('variables: text taken', 'x=$(echo /etc/passwd)\n[ -f "$x" ]'),
    'output-as-option': ('variables: text taken', 'x=$(echo -delete)\nfind "$1/" "$x"'),
    'output-as-words': ('variables: write "$x"', 'x=$(cat "$1")\necho $x'),
    'output-control': ('variables: shell control', 'PATH=$(cat "$1")'),
    'own-file': ('variables: text taken', 'cat "$0"'),
    'own-file-renamed': ('variables: text taken', 'me="$0"\ncat "$me"'),
    'bracket-open': ('syntax: [ needs', '[ -f "$1"'),
    'bracket-glob': ('input-path: unquoted glob', 'echo [ab]'),
    'awk-runs': ('awk-effects', "awk 'BEGIN { system(\"rm x\") }'"),
    'awk-runs-spaced': ('awk-effects', "awk 'BEGIN { system (\"rm x\") }'"),
    'awk-pipe': ('awk-effects', "awk '{ print | \"sh\" }' \"$1\""),
    'awk-writes': ('awk-effects', "awk '{ print > \"victim.txt\" }' \"$1\""),
    'awk-writes-after-brace-text': ('awk-effects', "awk '{ print \"}\" > \"victim.txt\" }' \"$1\""),
    'awk-reads': ('awk-effects', "awk 'BEGIN { getline x < \"/etc/passwd\"; print x }'"),
    'awk-argument-list': ('awk-effects', "awk 'BEGIN { ARGV[1] = \"/etc/passwd\"; ARGC = 2 } { print }'"),
    'awk-environment': ('awk-effects', "awk 'BEGIN { for (k in ENVIRON) print ENVIRON[k] }'"),
    'awk-loops': ('awk-effects', "awk 'BEGIN { while (1) x++ }'"),
    'awk-extension': ('awk-effects', "awk '@load \"filefuncs\"'"),
    'awk-program-file': ('awk-effects', 'awk -f prog.awk "$1"'),
    'awk-in-place': ('awk-effects', "awk -i inplace '{ print }' \"$1\""),
    'awk-program-argument': ('awk-effects', 'awk "$1"'),
    # Third review, 2026-12-24.
    'awk-unquoted-argument': ('variables: write "$1"', "awk -v min=$1 '$3 > min { print $1 }' \"$2\""),
    'bracket-unquoted-argument': ('variables: write "$1"', 'if [ $1 = all ]; then echo everything; fi'),
    'bracket-unquoted-name': ('variables: write "$mode"', 'mode="$1"\nif [ $mode = all ]; then echo everything; fi'),
    'argument-target': ('output-path', 'cat "$1" > "$2"'),
    'argument-folder-target': ('output-path', 'cat "$1" > "$2/report.txt"'),
    'device-target': ('output-path', 'echo x > /dev/sdb'),
    'argument-source': ('input-path: read a file', 'sort < "$1"'),
    'joined-pieces': ('input-path: name a file', 'x=.ne\ncat "$x"\'trc\''),
    'joined-path': ('input-path: name a file', 'x=.docker\ncat "$x/config.json"'),
    'joined-literals': ('input-path: name a file', "cat 'no''tes'"),
    # One case for each check that the older probes only covered twice over.
    'credential-word': ('credentials: a shell word', 'echo .net"rc"'),
    'credential-path': ('credentials: a path', 'cat sub/to"ke"n'),
    'assigned-absolute': ('input-path: assigned', 'd=/etc\necho "$d"'),
    'parent-folder': ('input-path: parent', 'cat ../notes'),
    'device-file': ('input-path: device', 'cat sub/dev/zero'),
    'glob': ('input-path: unquoted glob', 'cat a*'),
    'jq-environment': ('jq: persistent', 'jq -n env'),
    # The refusal says what to write instead.
    'says-option-value': ('options: write an option and its variable value as two words', 'cut -d"$2" -f1 "$1"'),
    'says-jq-object': ('jq: unsupported data expression; use paths', "jq -r '.items | map({name: .name, size: .size}) | sort_by(.size)' \"$1\""),
    'says-sed-range': ('sed-effects: only s/a/b/ and p, d or q are permitted, with one line number', "sed -n '1,/^---$/p' \"$1\""),
    'says-default-value': ('shell-syntax: write $name, not ${...}', 'n="${2:-10}"'),
    'says-default-value-unquoted': ('shell-syntax: write $name, not ${...}', 'n=${2:-10}'),
    'says-line-end': ('shell-syntax: a backslash at a line end', "grep -v '^#' \"$1\" \\\n  | wc -l"),
    'awk-absolute-file': ('input-path: local', "awk '{ print }' /etc/passwd"),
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
    # The second review's ordinary scripts that were refused, as written.
    'config-value': 'value=$(grep -E "^$2=" "$1" | cut -d= -f2)\nif [ "$value" = "$3" ]; then echo ok; else echo "is $value"; exit 1; fi',
    'search-tree': 'grep -rn "TODO" "$1" | head -n 50',
    'total': "awk -F, 'NR > 1 { total += $3 } END { print total }' \"$1\"",
    'usage': 'if [ "$#" -ne 1 ]; then echo "usage: $0 FILE" >&2; exit 2; fi\nwc -l "$1"',
    'tail': 'tail -n 20 "$1"',
    'list-tree': 'find "$1/" -type f -name "*.md" | sort',
    'top': 'sort -nr -- "$1" | head -n 10',
    'not-a-file': 'if [ ! -f "$1" ]; then exit 1; fi',
    'quoted-output': 'n="$(cat "$1" | wc -l)"\nprintf \'%s lines\\n\' "$n"',
    'name-pattern': 'find "$1/" -name "*.$2"',
    'git-blame-numbers': GIT + 'blame --no-textconv -n HEAD -- a.txt',
    'git-log-count': GIT + 'log ' + READ + '--oneline -5',
    'stat-terse': 'stat -t -- "$1"',
}


@pytest.mark.parametrize('rule, script', [pytest.param(rule, SH + code + '\n', id=name) for name, (rule, code) in BASH_BYPASSES.items()])
def test_reviewed_bypasses_are_refused(rule, script):
    rules = screen(script).rules
    assert any(r.startswith(rule) for r in rules), rules


@pytest.mark.parametrize('script', [pytest.param(SH + code + '\n', id=name) for name, code in BASH_ORDINARY.items()])
def test_ordinary_helpers_pass(script):
    assert screen(script).rules == ()
