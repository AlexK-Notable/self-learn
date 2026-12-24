"""S-160: a conservative refusal filter, never a safety proof or approval.

S-259: the screen lists what it allows and refuses the rest. A Python syntax
node, a builtin, a shell construct or a git form it does not name is a refusal,
so a route nobody thought of fails closed instead of passing unseen.
"""
from __future__ import annotations

import ast
import builtins
import io
import pathlib
import re
import string
import types
import warnings
from dataclasses import dataclass
from functools import partial
from typing import Iterator, Sequence

#: Names that mean a credential wherever they appear in a script's strings.
_CREDENTIAL_ANYWHERE = r"\.env\b|\.ssh\b|hosts\.yml|\.aws\b|\.gnupg\b|\.netrc\b|/proc/(?:self|thread-self|[0-9]+)/environ\b|rclone\.conf|\.docker/config\.json|\.npmrc\b|\.pgpass\b|\.git-credentials\b|\.kube/config|\.password-store\b|\.config/gh\b|\bid_(?:rsa|dsa|ecdsa|ed25519)|/etc/g?shadow\b"
#: Words that mean one only as (part of) a path: "token" is also a dictionary
#: key, "age" a column and ".key" a jq filter.
_CREDENTIAL_PATH = r"credentials|token|(?:^|/)age(?:/|$)|(?:^|/)id_[a-z0-9_*?-]+|(?:^|/)shadow\b|\.(?:pem|key)\b"
CREDENTIAL_ANYWHERE = re.compile("(?i)" + _CREDENTIAL_ANYWHERE)
#: For a PATH (a file a script opens, a source path given to `draft`).
CREDENTIAL = re.compile("(?i)" + _CREDENTIAL_ANYWHERE + "|" + _CREDENTIAL_PATH)
DANGEROUS = frozenset("remove unlink rmdir removedirs rename renames truncate rmtree move write_text write_bytes touch mkdir makedirs chmod chown symlink link system exec execv execve execl execlp execvp execvpe spawn fork forkpty popen FileIO start_server open_connection create_connection connect bind listen send recv run Popen sleep fromhex read_pickle extract extractall".split())
# F1-F3: module members are positive lists, including from-import spellings.
MEMBERS = {
    "__future__": "annotations",
    "sys": "argv stdin stdout stderr exit",
    "json": "load loads dump dumps JSONDecodeError",
    "re": "compile search match fullmatch findall finditer split sub subn escape IGNORECASE MULTILINE DOTALL ASCII VERBOSE",
    "csv": "reader writer DictReader DictWriter Sniffer QUOTE_ALL QUOTE_MINIMAL QUOTE_NONE QUOTE_NONNUMERIC",
    "collections": "Counter defaultdict deque namedtuple OrderedDict ChainMap",
    "itertools": "chain combinations combinations_with_replacement permutations product accumulate islice takewhile dropwhile filterfalse groupby starmap zip_longest pairwise batched compress tee",
    "pathlib": "Path PurePath PurePosixPath PureWindowsPath",
    "os": "path listdir scandir walk stat lstat sep getcwd fspath",
    "os.path": "abspath basename commonpath commonprefix dirname exists isabs isdir isfile islink join normcase normpath realpath relpath split splitdrive splitext getsize getmtime getctime getatime",
    "datetime": "date datetime time timedelta timezone MINYEAR MAXYEAR",
    "math": "ceil floor trunc fabs factorial gcd lcm isclose isfinite isinf isnan sqrt isqrt pow exp log log2 log10 sin cos tan asin acos atan atan2 degrees radians hypot dist fsum prod comb perm pi e tau inf nan",
    "statistics": "mean fmean geometric_mean harmonic_mean median median_low median_high median_grouped mode multimode quantiles pstdev pvariance stdev variance covariance correlation linear_regression",
    "hashlib": "sha256 sha512 sha384 sha224 sha1 md5 blake2b blake2s shake_128 shake_256 file_digest",
    "difflib": "SequenceMatcher unified_diff context_diff ndiff get_close_matches Differ HtmlDiff",
    "fnmatch": "fnmatch fnmatchcase filter translate",
    "glob": "glob iglob escape",
    "textwrap": "wrap fill dedent indent shorten TextWrapper",
    "string": "ascii_letters ascii_lowercase ascii_uppercase digits hexdigits octdigits punctuation whitespace printable Template capwords",
    "typing": "Any Iterable Iterator Mapping Sequence Optional Union Literal NamedTuple TypedDict Callable TypeVar Generic",
    "dataclasses": "dataclass field fields asdict astuple replace is_dataclass",
    "enum": "Enum IntEnum StrEnum Flag IntFlag auto unique",
    "tomllib": "load loads TOMLDecodeError",
    "shlex": "split",
    "argparse": "ArgumentParser Namespace ArgumentError SUPPRESS RawDescriptionHelpFormatter RawTextHelpFormatter ArgumentDefaultsHelpFormatter",
    "io": "StringIO BytesIO open",
    "decimal": "Decimal Context localcontext getcontext",
    "fractions": "Fraction",
    "functools": "reduce partial cache lru_cache cmp_to_key",
    "pprint": "pprint pformat pp",
    "unicodedata": "normalize category name lookup combining decimal digit numeric",
    "calendar": "monthrange isleap leapdays monthcalendar day_name day_abbr month_name month_abbr",
}
MODULES = frozenset(MEMBERS)
# Methods of values (never module objects). No reflective/destructive methods.
# `copy` and `replace` are also pathlib writes: `_python` checks how they are called.
VALUE_MEMBERS = frozenset("path name suffix suffixes stem parent parents parts anchor drive root is_absolute is_relative_to relative_to with_name with_suffix with_stem as_posix resolve absolute exists is_file is_dir is_symlink stat lstat iterdir glob rglob read_text read_bytes open match joinpath read readline readlines write writelines flush close closed seek tell encoding getvalue keys values items get setdefault update copy clear pop popitem popleft append appendleft extend insert remove sort reverse count index add discard union intersection difference symmetric_difference issubset issuperset isdisjoint most_common elements total strip lstrip rstrip removeprefix removesuffix split rsplit splitlines join lower upper casefold title capitalize startswith endswith replace find rfind index rindex format format_map encode decode isdigit isalpha isalnum isnumeric isspace islower isupper zfill center ljust rjust partition rpartition rematch groups group groupdict start end span search fullmatch findall finditer sub subn hexdigest digest isoformat strftime strptime fromisoformat fromtimestamp today now utcnow date time timestamp total_seconds weekday isoweekday year month day hour minute second microsecond tzinfo days seconds writerow writerows writeheader fieldnames line_num dialect add_argument add_argument_group add_mutually_exclusive_group parse_args parse_known_args print_help format_help error add_subparsers add_parser set_defaults get_opcodes get_matching_blocks ratio quick_ratio real_quick_ratio get_close_matches st_mode st_size st_mtime st_ctime st_atime st_ino value args code errno strerror filename msg lineno".split())

#: The Python the screen understands. Anything else (`match` class patterns,
#: which read attributes no other rule sees; asynchronous code; syntax a later
#: Python adds) is refused by name.
SYNTAX = frozenset("""
Module Expr Assign AnnAssign AugAssign Delete For If With withitem Raise Try TryStar Assert Import ImportFrom
alias Global Nonlocal Pass Break Continue Return FunctionDef arguments arg keyword ClassDef Lambda Yield YieldFrom
Match match_case MatchValue MatchSingleton MatchSequence MatchMapping MatchStar MatchAs MatchOr ExceptHandler
BoolOp NamedExpr BinOp UnaryOp IfExp Dict Set ListComp SetComp DictComp GeneratorExp comprehension Compare Call
FormattedValue JoinedStr Constant Attribute Subscript Starred Name List Tuple Slice Load Store Del
And Or Add Sub Mult MatMult Div Mod Pow LShift RShift BitOr BitXor BitAnd FloorDiv Invert Not UAdd USub
Eq NotEq Lt LtE Gt GtE Is IsNot In NotIn
""".split())
_EXCEPTIONS = frozenset("BaseException Exception ArithmeticError AssertionError AttributeError EOFError FileExistsError FileNotFoundError ImportError IndexError IsADirectoryError KeyError KeyboardInterrupt LookupError NameError NotADirectoryError NotImplementedError OSError OverflowError PermissionError RecursionError RuntimeError StopIteration SystemExit TimeoutError TypeError UnicodeDecodeError UnicodeEncodeError UnicodeError ValueError Warning ZeroDivisionError".split())
#: Every builtin a script may name, called or handed to another function.
BUILTINS = _EXCEPTIONS | frozenset("abs all any ascii bin bool bytearray bytes chr classmethod complex dict divmod enumerate filter float format frozenset hash hex id int isinstance issubclass iter len list map max min next oct open ord pow print property range repr reversed round set slice sorted staticmethod str sum super tuple type zip object NotImplemented Ellipsis __name__ __doc__".split())
#: Refused by name even when the script also binds them (see `_python`).
_REFUSED_BUILTINS = (frozenset(dir(builtins)) | {"help", "exit", "quit"}) - BUILTINS - frozenset(n for n in dir(builtins) if n.startswith("_") or n.endswith(("Error", "Warning", "Exit", "Group", "Iteration")))  | {"__import__"}
#: Builtins whose arguments decide whether they are safe: never as a value.
DIRECT_ONLY = frozenset({"open", "io.open", "iter", "type", "range"})
_BASES = _EXCEPTIONS | frozenset("object enum.Enum enum.IntEnum enum.StrEnum enum.Flag enum.IntFlag typing.NamedTuple typing.TypedDict typing.Generic".split())
_DUNDERS = frozenset("__init__ __post_init__ __str__ __repr__ __eq__ __ne__ __lt__ __le__ __gt__ __ge__ __hash__ __len__ __bool__ __contains__ __add__ __enter__ __exit__".split())
_PATH_CLASSES = frozenset({"Path", "PurePath", "pathlib.Path", "pathlib.PurePath", "pathlib.PurePosixPath", "pathlib.PureWindowsPath"})
#: Names a script may not define for itself, because the same attribute on a
#: path, a file or a function object does something the screen refuses. Read
#: from the running Python as well, so a method a later version adds counts.
_RESERVED = (DANGEROUS | frozenset("copy_into move_into hardlink_to symlink_to link_to lchmod home cwd expanduser readlink type default_factory".split())
             | frozenset(name for kind in (type(pathlib.Path()), io.TextIOWrapper, io.BufferedReader, partial, types.FunctionType, types.MethodType,
                                           types.GeneratorType, types.CodeType, types.FrameType, types.TracebackType) for name in dir(kind))
             ) - VALUE_MEMBERS - _DUNDERS - frozenset("owner group info mode errors buffer raw newlines line_buffering".split()) | frozenset({"parse_args", "parse_known_args", "add_argument", "set_defaults"})

COMMANDS = frozenset("cat grep sed awk find sort uniq wc cut tr head tail jq date stat sha256sum printf echo test basename dirname realpath comm diff git true false exit".split())
GIT_READ = frozenset("log show diff rev-parse ls-files blame cat-file".split())
#: Work bounds for one screen: a script built to make the screen itself run
#: for hours, or fill memory, is refused instead.
_MAX_STEPS = 500_000
_MAX_FOLDED = 20_000
_MAX_RANGE = 1_000_000
_MAX_NESTED = 10_000_000


class _TooTangled(Exception):
    """The script's own references are too tangled to follow."""


@dataclass(frozen=True)
class Screen:
    language: str
    rules: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.rules

    def record(self) -> dict:
        return {"language": self.language, "ok": self.ok, "rules": list(self.rules)}


def screen(text: str) -> Screen:
    rules: list[str] = []
    if len(text.encode()) > 64_000:
        rules.append("size: scripts must be at most 64000 bytes")
    if re.search(r"base64|b64decode|fromhex|/dev/(?:tcp|udp)", text):
        rules.append("payload: encoded payloads and device networking are forbidden")
    # Only a line feed ends a line for Bash and for the kernel, so nothing else
    # may look like one here. Python drafts may carry Windows line endings.
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", text.replace("\r\n", "\n")):
        rules.append("syntax: control characters are refused")
    first = text.split("\n", 1)[0].removesuffix("\r")
    if first in ("#!/usr/bin/env python3", "#!/usr/bin/python3"):
        language, check = "python", _python
    elif first in ("#!/usr/bin/env bash", "#!/bin/bash", "#!/usr/bin/bash"):
        language, check = "bash", _bash
    else:
        return Screen("unknown", tuple(dict.fromkeys([*rules, "language: use a python3 or bash shebang"])))
    if len(text.encode()) <= 64_000:
        try:
            rules.extend(check(text))
        except (_TooTangled, RecursionError, MemoryError):
            rules.append("size: the script is too deeply nested or tangled to check")
    return Screen(language, tuple(dict.fromkeys(rules)))


FILE_METHODS = frozenset("read_text read_bytes iterdir glob rglob stat lstat exists is_file is_dir is_symlink resolve absolute readlink open".split())
FILE_CALLS = frozenset("os.listdir os.scandir os.walk os.stat os.lstat glob.glob glob.iglob os.path.exists os.path.isdir os.path.isfile os.path.islink os.path.getsize os.path.getmtime os.path.getctime os.path.getatime os.path.realpath os.path.abspath".split())
#: Methods the path facts below trust to pass a path on unchanged. A script
#: that replaces one on an object could make any path look like the caller's.
_FLOW_METHODS = FILE_METHODS | frozenset("read joinpath with_name with_suffix with_stem strip rstrip readline parse_args parse_known_args add_argument set_defaults".split())
_ARGV_READERS = frozenset("len print sorted list tuple set enumerate str repr any all reversed zip min max bool".split())


def _relative(text: str) -> bool:
    return not (text.startswith(("/", "~", "\\")) or re.match(r"[A-Za-z]:", text) or
        ".." in text.replace("\\", "/").split("/") or CREDENTIAL.search(text))


# Path facts are separate from the syntax/effect allow-list above.
_READ, _CALLER, _ITEM_READ, _ITEM_CALLER = 1, 2, 4, 8


class _PathFlow:
    """Scope-aware, all-sources provenance; unknown bindings fail closed."""

    def __init__(self, tree: ast.AST):
        self.scopes: dict[ast.AST, ast.AST] = {}
        self.outer: dict[ast.AST, ast.AST] = {}
        self.sources: dict[tuple[ast.AST, str], list[tuple[ast.AST, str]]] = {}
        self.imports: dict[tuple[ast.AST, str], str] = {}
        self.functions: dict[tuple[ast.AST, str], ast.FunctionDef] = {}
        self.params: dict[ast.arg, tuple[ast.AST, str]] = {}
        self.invalid: set[tuple[ast.AST, str]] = set()
        self.approved: set[tuple[ast.AST, str]] = set()
        self.parameter_facts: dict[tuple[ast.AST, str], int] = {}
        self.safe_arguments: set[ast.AST] = set()
        self.steps = 0
        self.options: dict[str, int] | None = None
        self.tree = tree
        self._visit(tree, tree)
        self.parents = parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
        self.argv_intact = all(self._only_read(n) for n in ast.walk(tree) if isinstance(n, (ast.Name, ast.Attribute)) and self.canon(n) == 'sys.argv')
        # Mutation through an alias taints every name sharing that collection.
        aliases: list[tuple[tuple[ast.AST, str], tuple[ast.AST, str]]] = []
        for key, sources in self.sources.items():
            for value, mode in sources:
                if mode == 'value' and isinstance(value, ast.Name):
                    aliases.append((key, self._key(value)))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {
                'append', 'extend', 'insert', 'add', 'update', 'clear', 'pop', 'popitem', 'discard', 'setdefault', 'sort', 'reverse', 'remove'}:
                self._invalidate(node.func.value)
            if isinstance(node, (ast.AugAssign, ast.Delete)):
                for target in ([node.target] if isinstance(node, ast.AugAssign) else node.targets):
                    self._invalidate(target)
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                for key in self.sources:
                    if key[1] in node.names:
                        self.invalid.add(key)
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
                self._invalidate(node.value)
        self._spread(aliases, self.invalid)
        self.calls: dict[tuple[ast.AST, str], list[ast.Call]] = {k: [] for k in self.functions}
        escaped = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                for key in self._load_keys(node):
                    if key in self.functions:
                        parent = parents.get(node)
                        if isinstance(parent, ast.Call) and parent.func is node:
                            self.calls[key].append(parent)
                        else:
                            escaped.add(key)
        graph: dict[ast.AST, set[ast.AST]] = {fn: set() for fn in self.functions.values()}
        for key, calls in self.calls.items():
            for call in calls:
                owner = self.scopes[call]
                while owner not in graph and owner in self.outer:
                    owner = self.outer[owner]
                if owner in graph:
                    graph[owner].add(self.functions[key])
        self.recursive_generators = False
        for fn in graph:
            pending, reached = list(graph[fn]), set()
            while pending:
                callee = pending.pop()
                if callee in reached:
                    continue
                reached.add(callee)
                pending.extend(graph.get(callee, ()))
            if fn in reached and any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(fn)):
                self.recursive_generators = True
        self.traced = {key for key, fn in self.functions.items()
            if key not in escaped and key not in self.invalid and len(self.sources[key]) == 1 and self.calls[key] and not fn.decorator_list}
        # Optimistic parameter facts, then remove any contradicted by a call.
        # This admits recursive calls only while every edge remains derived.
        for key, fn in self.functions.items():
            if key in self.traced:
                self.approved.update(self.params[a] for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs)
        while True:
            changed = False
            self.safe_arguments.clear()
            self.options = None  # its defaults rest on the same parameter facts
            for key, fn in self.functions.items():
                args = fn.args.posonlyargs + fn.args.args
                defaults = dict(zip([a.arg for a in args[-len(fn.args.defaults):]] if fn.args.defaults else [], fn.args.defaults))
                defaults.update({a.arg: d for a, d in zip(fn.args.kwonlyargs, fn.args.kw_defaults) if d is not None})
                for param in args + fn.args.kwonlyargs:
                    binding = self.params[param]
                    if binding not in self.approved:
                        continue
                    default = defaults.get(param.arg)
                    facts = self.parameter_facts.get(binding, 15)
                    if default is not None:
                        facts &= self._argument_facts(default)
                    for call in self.calls[key]:
                        if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
                            facts = 0
                            continue
                        actual = call.args[args.index(param)] if param in args and args.index(param) < len(call.args) else default
                        keywords = [k.value for k in call.keywords if k.arg == param.arg]
                        if keywords:
                            if actual is not default or len(keywords) != 1 or param in fn.args.posonlyargs:
                                facts = 0
                            actual = keywords[0]
                        facts &= self._argument_facts(actual) if actual is not None else 0
                        if actual is not None and binding not in self.invalid:
                            self.safe_arguments.add(actual)
                    if binding in self.invalid:
                        facts = 0
                    if default is not None and facts:
                        self.safe_arguments.add(default)
                    if facts != self.parameter_facts.get(binding, 15):
                        self.parameter_facts[binding] = facts
                        changed = True
                    if not facts:
                        self.approved.discard(binding)
                        changed = True
            # Settle scalar versus collection facts before inspecting escapes.
            # Optimistic helper facts must not taint an ordinary scalar path.
            if changed:
                continue
            # An alias with mixed assignments can still reach the original list.
            # Escape uses possible aliases; read checks still require ALL sources.
            collections = {key for key in self.sources
                if self._binding_facts(key, frozenset()) & (_ITEM_READ | _ITEM_CALLER)}
            self._spread(aliases, collections)
            # Take a snapshot before invalidation so sibling escapes are all seen.
            escaping = {key for n in ast.walk(tree)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                for key in self._load_keys(n)
                if key in collections and self._collection_escapes(n, parents)}
            before = len(self.invalid)
            self.invalid.update(escaping)
            self._spread(aliases, self.invalid)
            if not changed and len(self.invalid) == before:
                break

    def _spread(self, aliases: list[tuple[tuple[ast.AST, str], tuple[ast.AST, str]]], marked: set[tuple[ast.AST, str]]) -> None:
        before = -1
        while len(marked) != before:
            before = len(marked)
            for a, b in aliases:
                self._step()
                if a in marked or b in marked:
                    marked.update((a, b))

    def _step(self) -> None:
        self.steps += 1
        if self.steps > _MAX_STEPS:
            raise _TooTangled

    def canon(self, node: ast.AST) -> str:
        """The dotted name of a builtin or an imported module member, or '' for
        the script's own values. A name with no binding at all is read as the
        builtin or module it names."""
        if isinstance(node, ast.Name):
            keys = self._load_keys(node)
            found = next((self.imports[k] for k in keys if k in self.imports), None)
            return found if found is not None else '' if any(k in self.sources for k in keys) else node.id
        if isinstance(node, ast.Attribute):
            head = self.canon(node.value)
            return head + '.' + node.attr if head else ''
        return ''

    def _only_read(self, node: ast.expr) -> bool:
        """Is a list the caller filled (`sys.argv`, a repeated option) only read
        here? Any other use could change it, or name it a second time."""
        parent = self.parents.get(node)
        if not isinstance(getattr(node, 'ctx', None), ast.Load):
            return False
        if isinstance(parent, ast.Subscript):
            return parent.value is node and isinstance(parent.ctx, ast.Load)
        if isinstance(parent, ast.Call):
            return node in parent.args and self.canon(parent.func) in _ARGV_READERS
        return isinstance(parent, (ast.Compare, ast.FormattedValue, ast.UnaryOp)) or isinstance(parent, (ast.If, ast.IfExp)) and parent.test is node or isinstance(parent, (ast.For, ast.comprehension)) and parent.iter is node

    def backward(self, node: ast.AST) -> Iterator[ast.AST]:
        """Every expression *node*'s value may have been built from."""
        seen: set[ast.AST] = set()
        pending = [node]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            self._step()
            yield current
            if isinstance(current, ast.Name):
                for key in self._load_keys(current):
                    for value, mode in self.sources.get(key, []):
                        if mode != 'parameter':
                            if isinstance(value, ast.expr):
                                pending.append(value)
                            continue
                        function = key[0]
                        for call in self.calls.get(next((k for k, f in self.functions.items() if f is function), key), []):
                            pending.extend([*call.args, *(k.value for k in call.keywords)])
                        if isinstance(function, ast.FunctionDef):
                            pending.extend(d for d in [*function.args.defaults, *function.args.kw_defaults] if d is not None)
            elif isinstance(current, ast.Call) and isinstance(current.func, ast.Attribute) and current.func.attr in {'with_suffix', 'strip', 'rstrip'}:
                pending.append(current.func.value)
            elif not (isinstance(current, (ast.Lambda, ast.Constant)) or isinstance(current, ast.Attribute) and self._namespace(current.value)):
                pending.extend(c for c in ast.iter_child_nodes(current) if isinstance(c, ast.expr))

    def _namespace(self, node: ast.AST, seen: frozenset[ast.AST] = frozenset()) -> bool:
        """Is *node* always what `ArgumentParser.parse_args` returned?"""
        self._step()
        if node in seen:
            return False
        seen |= {node}
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                return node.func.attr == 'parse_args'
            key = self._key(node.func) if isinstance(node.func, ast.Name) else None
            function = self.functions.get(key) if key is not None else None
            if key is None or function is None or key in self.invalid or len(self.sources[key]) != 1 or function.decorator_list:
                return False
            returned = [n.value for n in ast.walk(function) if isinstance(n, ast.Return) and self.scopes[n] is function]
            return bool(returned) and all(v is not None and self._namespace(v, seen) for v in returned)
        if not isinstance(node, ast.Name):
            return False
        key = self._key(node)
        if key in self.invalid or not self.sources.get(key):
            return False
        for value, mode in self.sources[key]:
            if mode == 'value' and self._namespace(value, seen):
                continue
            owner = next((k for k in self.traced if self.functions[k] is key[0]), None)
            if mode != 'parameter' or owner is None or not isinstance(key[0], ast.FunctionDef) or len(self.sources[key]) != 1:
                return False
            args = key[0].args.posonlyargs + key[0].args.args
            position = next((i for i, a in enumerate(args) if a.arg == key[1]), None)
            for call in self.calls[owner]:
                actual = [k.value for k in call.keywords if k.arg == key[1]] or (call.args[position:position + 1] if position is not None else [])
                if any(isinstance(a, ast.Starred) for a in call.args) or len(actual) != 1 or not self._namespace(actual[0], seen):
                    return False
        return True

    def _option_facts(self) -> dict[str, int]:
        """Which argparse options hold a path the caller typed. Every parser and
        option of the script counts together; anything that could put another
        value there (a set default, a file of arguments, a store) counts for all."""
        if self.options is not None:
            return self.options
        self.options = {}
        found: dict[str, int] = {}
        for node in ast.walk(self.tree):
            if (node.name if isinstance(node, (ast.FunctionDef, ast.ClassDef)) else node.id if isinstance(node, ast.Name) else None) in {'parse_args', 'parse_known_args', 'add_argument', 'set_defaults'}:
                return self.options
            if not isinstance(node, ast.Attribute):
                continue
            call = self.parents.get(node)
            if node.attr == 'set_defaults':
                return self.options
            if node.attr not in {'parse_args', 'parse_known_args', 'add_argument'}:
                continue
            if not isinstance(call, ast.Call) or call.func is not node or any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
                return self.options
            if node.attr != 'add_argument':
                if call.keywords or len(call.args) > 1 or any(not self._facts(a) & _ITEM_CALLER for a in call.args):
                    return self.options
                continue
            given = {k.arg: k.value for k in call.keywords}
            names = [a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            dest = given.get('dest')
            if len(names) != len(call.args) or not names or dest is not None and not (isinstance(dest, ast.Constant) and isinstance(dest.value, str)):
                return self.options
            long = [n for n in names if n.startswith('--')]
            name = str(dest.value) if isinstance(dest, ast.Constant) else (long or names)[0].lstrip('-').replace('-', '_')
            action = given.get('action')
            nargs = given.get('nargs')
            many = nargs is not None and not (isinstance(nargs, ast.Constant) and nargs.value == '?')
            facts = (_ITEM_READ | _ITEM_CALLER) if many else (_READ | _CALLER)
            if action is not None and not (isinstance(action, ast.Constant) and action.value == 'store'):
                facts = 0
            if given.get('type') is not None and self.canon(given['type']) not in _PATH_CLASSES | {'str'}:
                facts = 0
            for extra in (given.get('default'), given.get('const')):
                if extra is not None and not (isinstance(extra, ast.Constant) and extra.value is None):
                    facts &= self._facts(extra)
            found[name] = found.get(name, 15) & facts
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call) and self.canon(node.func) == 'argparse.ArgumentParser' and any(k.arg in {None, 'fromfile_prefix_chars', 'argument_default', 'parents'} for k in node.keywords):
                return self.options
            if isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load) and node.attr in found or self.canon(node) == 'argparse.Namespace':
                return self.options
            if isinstance(node, ast.Attribute) and found.get(node.attr, 0) & _ITEM_CALLER and not self._only_read(node):
                found[node.attr] = 0  # another name for the list could change it
        self.options = found
        return found

    def _argument_facts(self, node: ast.AST) -> int:
        facts = self._facts(node)
        return ((_READ | _CALLER) if facts & _CALLER else 0) | ((_ITEM_READ | _ITEM_CALLER) if facts & _ITEM_CALLER else 0)

    def _collection_escapes(self, node: ast.Name, parents: dict[ast.AST, ast.AST]) -> bool:
        scope = self.scopes[node]
        while scope in self.outer:
            if isinstance(scope, ast.Lambda):
                return True
            scope = self.outer[scope]
        current: ast.AST = node
        while current in parents:
            parent = parents[current]
            if isinstance(parent, (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Return, ast.Yield, ast.YieldFrom)):
                return True
            if isinstance(parent, ast.arguments):
                return current not in self.safe_arguments
            if isinstance(parent, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                return True
            if isinstance(parent, ast.Assign):
                return isinstance(self.scopes[parent], ast.ClassDef) or parent.value is not node or any(not isinstance(t, ast.Name) for t in parent.targets)
            if isinstance(parent, ast.AnnAssign):
                return isinstance(self.scopes[parent], ast.ClassDef) or parent.value is not node or not isinstance(parent.target, ast.Name)
            if isinstance(parent, ast.NamedExpr):
                # A walrus is an alias AND an expression; inspect its destination.
                if parent.value is not node or not isinstance(parent.target, ast.Name):
                    return True
            if isinstance(parent, (ast.BoolOp, ast.IfExp)):
                if isinstance(parent, ast.IfExp) and parent.test is current:
                    return False  # only the branches can return this collection
                expression: ast.AST = parent
                while isinstance(parents.get(expression), (ast.BoolOp, ast.IfExp)):
                    expression = parents[expression]
                owner = parents.get(expression)
                return not (isinstance(owner, (ast.If, ast.While)) and owner.test is expression)
            if isinstance(parent, ast.Call):
                if current in parent.args or any(k.value is current for k in parent.keywords) or isinstance(current, ast.keyword):
                    if self._canonical(parent.func) in {'sorted', 'len', 'print', 'reversed', 'enumerate', 'zip', 'str', 'any', 'all'}:
                        return False
                    return current not in self.safe_arguments and not (isinstance(current, ast.keyword) and current.value in self.safe_arguments)
                return True  # including collection-bound and unbound methods
            if isinstance(parent, ast.Attribute):
                return True
            if isinstance(parent, ast.Subscript) and parent.value is current:
                return False  # indexing a flat path collection yields a path
            if isinstance(parent, (ast.For, ast.comprehension)) and parent.iter is current:
                return False
            if isinstance(parent, (ast.Match, ast.BinOp, ast.Compare)):
                return True  # pattern aliases or implicit calls to user operators
            if isinstance(parent, (ast.If, ast.While, ast.UnaryOp)):
                return False  # truth testing does not expose the container
            current = parent
        return False

    def _component(self, node: ast.AST, seen: frozenset[tuple[ast.AST, str]]) -> bool:
        value = self._constant(node, seen)
        parts = [p for p in value.replace('\\', '/').split('/') if p not in {'', '.'}] if value is not None else []
        return value is not None and _relative(value) and (not parts or parts[0] not in {'dev', 'proc', 'sys'})

    def _bind(self, target: ast.AST, value: ast.AST, mode: str, scope: ast.AST) -> None:
        if isinstance(target, ast.Name):
            self.sources.setdefault((scope, target.id), []).append((value, mode))
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._bind(elt, value, 'element' if mode == 'value' else 'unknown', scope)
        elif isinstance(target, ast.Starred):
            self._bind(target.value, target, 'unknown', scope)

    def _visit(self, node: ast.AST, scope: ast.AST) -> None:
        self.scopes[node] = scope
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                key = (scope, node.name)
                self.sources.setdefault(key, []).append((node, 'unknown'))
                if isinstance(node, ast.FunctionDef):
                    self.functions[key] = node
            self.outer[node] = scope
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                for default in [*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]:
                    self._visit(default, scope)
                for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs, *([node.args.vararg] if node.args.vararg else []), *([node.args.kwarg] if node.args.kwarg else [])]:
                    self.params[arg] = (node, arg.arg)
                    self.sources.setdefault((node, arg.arg), []).append((arg, 'parameter'))
                    if arg.annotation is not None:
                        self._visit(arg.annotation, scope)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is not None:
                    self._visit(node.returns, scope)
                body = [node.body] if isinstance(node, ast.Lambda) else node.body
            else:
                body = node.body
                for base in [*node.bases, *(k.value for k in node.keywords)]:
                    self._visit(base, scope)
            for decorator in getattr(node, 'decorator_list', []):
                self._visit(decorator, scope)
            for child in body:
                self._visit(child, node)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            self.outer[node] = scope
            for index, generator in enumerate(node.generators):
                self._visit(generator.iter, scope if index == 0 else node)
                self._bind(generator.target, generator.iter, 'element', node)
                self._visit(generator.target, node)
                for condition in generator.ifs:
                    self._visit(condition, node)
            for elt in ([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]):
                self._visit(elt, node)
            return
        if isinstance(node, ast.Assign):
            for target in node.targets:
                self._bind(target, node.value, 'value', scope)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            binding_scope = scope
            if isinstance(node, ast.NamedExpr):
                while isinstance(binding_scope, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                    binding_scope = self.outer[binding_scope]
            self._bind(node.target, node.value, 'value', binding_scope)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            self.sources.setdefault((scope, node.name), []).append((node, 'unknown'))
        elif isinstance(node, ast.MatchMapping) and node.rest:
            self.sources.setdefault((scope, node.rest), []).append((node, 'unknown'))
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            self._bind(node.target, node.iter, 'element', scope)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                key = (scope, alias.asname or alias.name.split('.')[0])
                self.sources.setdefault(key, []).append((node, 'unknown'))
                self.imports[key] = ((node.module or '') + '.' + alias.name) if isinstance(node, ast.ImportFrom) else alias.name.split('.')[0]
        elif isinstance(node, ast.With):
            for item in node.items:
                if item.optional_vars is not None:
                    self._bind(item.optional_vars, node, 'unknown', scope)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            self.sources.setdefault((scope, node.name), []).append((node, 'unknown'))
        for child in ast.iter_child_nodes(node):
            self._visit(child, scope)

    def _key(self, node: ast.Name) -> tuple[ast.AST, str]:
        scope = self.scopes[node]
        while scope in self.outer:
            if (scope, node.id) in self.sources and not (isinstance(scope, ast.ClassDef) and scope is not self.scopes[node]):
                break
            # Functions/comprehensions do not close over a class namespace.
            scope = self.outer[scope]
        return scope, node.id

    def _load_keys(self, node: ast.Name) -> set[tuple[ast.AST, str]]:
        keys = {self._key(node)}
        scope = self.scopes[node]
        # A class can read an outer name before assigning the same name locally.
        # Both resolutions must satisfy the no-escape/all-calls rule.
        if isinstance(scope, ast.ClassDef):
            while scope in self.outer:
                scope = self.outer[scope]
                if (scope, node.id) in self.sources:
                    keys.add((scope, node.id))
                    break
        return keys

    def _invalidate(self, node: ast.AST) -> None:
        while isinstance(node, (ast.Subscript, ast.Attribute)):
            node = node.value
        if isinstance(node, ast.Name):
            self.invalid.add(self._key(node))

    def _canonical(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            key = self._key(node)
            if key in self.invalid:
                return ''
            if key not in self.sources:
                return node.id  # unshadowed builtin
            return self.imports.get(key, '') if len(self.sources[key]) == 1 else ''
        if isinstance(node, ast.Attribute):
            head = self._canonical(node.value)
            return head + '.' + node.attr if head else ''
        return ''

    def input(self, node: ast.AST) -> bool:
        return bool(self._facts(node) & _READ)

    def caller(self, node: ast.AST) -> bool:
        return bool(self._facts(node) & _CALLER)

    def _constant(self, node: ast.AST, seen: frozenset[tuple[ast.AST, str]] = frozenset()) -> str | None:
        self._step()
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            key = self._key(node)
            sources = self.sources.get(key, [])
            if key not in seen and key not in self.invalid and len(sources) == 1 and sources[0][1] == 'value':
                return self._constant(sources[0][0], seen | {key})
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            a, b = self._constant(node.left, seen), self._constant(node.right, seen)
            return a + b if a is not None and b is not None and len(a) + len(b) <= _MAX_FOLDED else None
        if isinstance(node, ast.JoinedStr):
            parts = [self._constant(n.value if isinstance(n, ast.FormattedValue) else n, seen) for n in node.values]
            return ''.join(v for v in parts if v is not None) if all(v is not None for v in parts) else None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'join' and len(node.args) == 1 and isinstance(node.args[0], (ast.List, ast.Tuple)):
            sep = self._constant(node.func.value, seen)
            parts = [self._constant(n, seen) for n in node.args[0].elts]
            return sep.join(v for v in parts if v is not None) if sep is not None and all(v is not None for v in parts) else None
        return None

    def _binding_facts(self, key: tuple[ast.AST, str], seen: frozenset[tuple[ast.AST, str]]) -> int:
        if key in seen or key in self.invalid or key not in self.sources:
            return 0
        facts = []
        for value, mode in self.sources[key]:
            if mode == 'parameter':
                facts.append(self.parameter_facts.get(key, 15) if key in self.approved else 0)
            elif mode == 'unknown':
                facts.append(0)
            else:
                fact = self._facts(value, seen | {key})
                facts.append((fact >> 2) if mode == 'element' else fact)
        return self._all(facts)

    def _facts(self, node: ast.AST, seen: frozenset[tuple[ast.AST, str]] = frozenset()) -> int:
        self._step()
        if isinstance(node, ast.Name):
            return self._binding_facts(self._key(node), seen)
        literal = self._constant(node, seen)
        if literal is not None:
            return _READ if _relative(literal) else 0
        if isinstance(node, ast.Subscript) and self._canonical(node.value) == 'sys.argv' and self.argv_intact:
            if isinstance(node.slice, ast.Constant) and type(node.slice.value) is int and node.slice.value > 0:
                return _READ | _CALLER
            lower = node.slice.lower if isinstance(node.slice, ast.Slice) and node.slice.step is None else None
            if isinstance(lower, ast.Constant) and type(lower.value) is int and lower.value > 0:
                return _ITEM_READ | _ITEM_CALLER
            return 0
        if isinstance(node, ast.Attribute) and self._namespace(node.value):
            return self._option_facts().get(node.attr, 0)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left, right = self._facts(node.left, seen), self._facts(node.right, seen)
            return left & (_READ | _CALLER) if right & _READ and self._component(node.right, seen) else 0
        if isinstance(node, ast.Attribute) and node.attr == 'path':
            return self._facts(node.value, seen) & (_READ | _CALLER)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return (self._all([self._facts(n, seen) for n in node.elts]) & (_READ | _CALLER)) << 2
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            return (self._facts(node.key if isinstance(node, ast.DictComp) else node.elt, seen) & (_READ | _CALLER)) << 2
        if isinstance(node, ast.Call):
            name = self._canonical(node.func)
            args = [self._facts(n, seen) for n in node.args]
            if name in {'sys.stdin.read', 'sys.stdin.readline'}:
                return _READ | _CALLER
            if name in {'Path', 'pathlib.Path', 'PurePath', 'pathlib.PurePath', 'os.path.join'} and not node.keywords:
                if not args:
                    return _READ
                return args[0] & (_READ | _CALLER) if all(a & _READ for a in args) and all(self._component(n, seen) for n in node.args[1:]) else 0
            if name in {'sorted', 'reversed', 'list', 'tuple', 'set'} and len(args) == 1:
                return args[0] & (_ITEM_READ | _ITEM_CALLER)
            if name == 'filter' and len(args) == 2 and (isinstance(node.args[0], ast.Lambda) or isinstance(node.args[0], ast.Name) and self._key(node.args[0]) in self.functions):
                return args[1] & (_ITEM_READ | _ITEM_CALLER)
            if name in {'os.listdir', 'os.scandir', 'glob.glob', 'glob.iglob'} and args:
                return (args[0] & (_READ | _CALLER)) << 2
            if isinstance(node.func, ast.Attribute):
                base = self._facts(node.func.value, seen)
                if node.func.attr in {'iterdir', 'glob', 'rglob'} and all(a & _READ for a in args):
                    return (base & (_READ | _CALLER)) << 2
                if node.func.attr in {'joinpath', 'with_name', 'with_suffix', 'with_stem', 'strip', 'rstrip', 'resolve', 'absolute'} and all(a & _READ for a in args):
                    if node.func.attr in {'joinpath', 'with_name', 'with_suffix', 'with_stem'} and not all(self._component(n, seen) for n in node.args):
                        return 0
                    return base & (_READ | _CALLER)
        return 0

    @staticmethod
    def _all(facts: list[int]) -> int:
        value = 15
        for fact in facts:
            value &= fact
        return value if facts else 0


#: What makes a list longer. A dictionary, set or deque that changes size
#: while it is iterated raises instead, so those methods cannot run forever.
_GROW = frozenset({"append", "extend", "insert"})
_LAZY = frozenset("enumerate zip reversed iter filter map".split())


class _Lists:
    """Which expressions may be the same list, so a loop that lengthens what it
    is iterating is seen through other names, containers, arguments, generators
    and helper functions. Every way a value can flow merges two labels and never
    separates them, so it can call two lists one, not the reverse. *skip*:
    assignments that only happen after the loop being asked about."""

    def __init__(self, tree: ast.Module, flow: _PathFlow, skip: frozenset[ast.AST] = frozenset()):
        self.tree, self.flow = tree, flow
        self.parent: list[int] = []
        self.inner: dict[int, int] = {}
        self.views: dict[int, set[int]] = {}
        self.named: dict[object, int] = {}
        self.memo: dict[ast.AST, int] = {}
        self.grown: dict[ast.AST, tuple[int, int | None]] = {}
        self.methods: dict[str, list[ast.FunctionDef]] = {}
        self.classes: dict[tuple[ast.AST, str], ast.ClassDef] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                self.classes[(flow.scopes[node], node.name)] = node
                for item in node.body:
                    if isinstance(item, ast.FunctionDef):
                        self.methods.setdefault(item.name, []).append(item)
        for node in ast.walk(tree):
            if node not in skip:
                self._statement(node)
            if isinstance(node, ast.expr) and isinstance(getattr(node, "ctx", ast.Load()), ast.Load):
                self.of(node)
        # A generator shows, one at a time, the lists its own body iterates.
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.GeneratorExp)):
                result = self._name(("return", node)) if isinstance(node, ast.FunctionDef) else self.of(node)
                if isinstance(node, ast.GeneratorExp) or any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(node)):
                    for _, source, _each in self._iterations(node):
                        self.views.setdefault(self.find(result), set()).add(source)

    # labels

    def _new(self) -> int:
        self.flow._step()
        self.parent.append(len(self.parent))
        return len(self.parent) - 1

    def _name(self, key: object) -> int:
        if key not in self.named:
            self.named[key] = self._new()
        return self.named[key]

    def find(self, a: int) -> int:
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def elem(self, a: int) -> int:
        a = self.find(a)
        if a not in self.inner:
            self.inner[a] = self._new()
        return self.inner[a]

    def merge(self, a: int, b: int) -> None:
        pending = [(a, b)]
        while pending:
            a, b = (self.find(x) for x in pending.pop())
            if a == b:
                continue
            self.flow._step()
            self.parent[b] = a
            if b in self.inner:
                if a in self.inner:
                    pending.append((self.inner[a], self.inner[b]))
                else:
                    self.inner[a] = self.inner[b]
            if b in self.views:
                self.views.setdefault(a, set()).update(self.views.pop(b))

    def _holding(self, *items: int) -> int:
        out = self._new()
        for item in items:
            self.merge(self.elem(out), item)
        return out

    def _view(self, *sources: int) -> int:
        out = self._new()
        self.views.setdefault(self.find(out), set()).update(sources)
        return out

    def live(self, a: int, *, itself: bool = True) -> set[int]:
        """The lists that iterating *a* reads as it goes."""
        seen: set[int] = set()
        pending = [a] if itself else list(self.views.get(self.find(a), ()))
        while pending:
            root = self.find(pending.pop())
            if root not in seen:
                self.flow._step()
                seen.add(root)
                pending.extend(self.views.get(root, ()))
        return seen

    # values

    def _variable(self, node: ast.Name) -> int:
        first, *rest = [self._name(k) for k in self.flow._load_keys(node)]
        for other in rest:
            self.merge(first, other)
        return first

    def _pass(self, function: ast.FunctionDef | ast.Lambda, args: Sequence[int], keywords: dict[str | None, int]) -> int:
        params = [a.arg for a in [*function.args.posonlyargs, *function.args.args]]
        for param, arg in zip(params, args):
            self.merge(self._name((function, param)), arg)
        if function.args.vararg:
            for arg in args[len(params):]:
                self.merge(self.elem(self._name((function, function.args.vararg.arg))), arg)
        for name, arg in keywords.items():
            for param in [name] if name else [*params, *(a.arg for a in function.args.kwonlyargs)]:
                self.merge(self._name((function, param)), arg if name else self.elem(arg))
        if isinstance(function, ast.Lambda):
            return self.of(function.body)
        return self._name(("return", function))

    def _callee(self, node: ast.AST) -> list[ast.FunctionDef | ast.Lambda]:
        """The script's own code *node* may run when it is called."""
        if isinstance(node, ast.Lambda):
            return [node]
        if isinstance(node, ast.Attribute):
            return list(self.methods.get(node.attr, ()))
        out: list[ast.FunctionDef | ast.Lambda] = []
        for key in self.flow._load_keys(node) if isinstance(node, ast.Name) else ():
            if key in self.flow.functions:
                out.append(self.flow.functions[key])
            if key in self.classes:
                out.extend(i for i in self.classes[key].body if isinstance(i, ast.FunctionDef))
            out.extend(v for v, mode in self.flow.sources.get(key, ()) if mode == "value" and isinstance(v, ast.Lambda))
        return out

    def of(self, node: ast.AST) -> int:
        if node not in self.memo:
            self.memo[node] = self._new()  # a value that contains itself
            self.merge(self.memo[node], self._of(node))
        return self.memo[node]

    def _of(self, node: ast.AST) -> int:
        if isinstance(node, ast.Name):
            return self._variable(node)
        if isinstance(node, ast.NamedExpr):
            self._assign(node.target, self.of(node.value))
            return self.of(node.value)
        if isinstance(node, ast.Attribute):
            return self._name(("attribute", node.attr))
        if isinstance(node, ast.Subscript):
            if isinstance(node.slice, ast.Slice):
                return self._holding(self.elem(self.of(node.value)))
            return self.elem(self.of(node.value))
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return self._holding(*(self.elem(self.of(e.value)) if isinstance(e, ast.Starred) else self.of(e) for e in node.elts))
        if isinstance(node, ast.Dict):
            return self._holding(*(self.of(v) if k is not None else self.elem(self.of(v)) for k, v in zip(node.keys, node.values)))
        if isinstance(node, (ast.BoolOp, ast.IfExp)):
            out = self._new()
            for value in node.values if isinstance(node, ast.BoolOp) else (node.body, node.orelse):
                self.merge(out, self.of(value))
            return out
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for generator in node.generators:
                self._assign(generator.target, self.elem(self.of(generator.iter)))
            return self._holding(self.of(node.value if isinstance(node, ast.DictComp) else node.elt))
        if isinstance(node, ast.BinOp):
            return self._holding(self.elem(self.of(node.left)), self.elem(self.of(node.right)))
        if isinstance(node, ast.Call):
            return self._call(node)
        return self._new()

    def _call(self, node: ast.Call) -> int:
        args = [self.elem(self.of(a.value)) if isinstance(a, ast.Starred) else self.of(a) for a in node.args]
        keywords = {k.arg: self.of(k.value) for k in node.keywords}
        name = self.flow.canon(node.func)
        if isinstance(node.func, ast.Attribute) and not name:
            attr, owner = node.func.attr, self.of(node.func.value)
            out = self._new()
            for method in self.methods.get(attr, ()):
                self.merge(out, self._pass(method, [owner, *args], keywords))
            held = self.elem(owner)
            if attr in {"append", "appendleft", "add", "setdefault", "insert", "get", "pop"}:
                for arg in args[-1:]:
                    self.merge(held, arg)
            if attr in {"extend", "extendleft", "update"}:
                for arg in args:
                    self.merge(held, self.elem(arg))
            if attr in _GROW:
                self.grown[node] = (owner, args[-1] if attr == "extend" and args else None)
            if attr in {"get", "setdefault", "pop", "popleft", "popitem"}:
                self.merge(out, held)
            elif attr in {"values", "items", "keys", "copy"}:
                out = self._holding(held if attr != "items" else self._holding(held))
            return out
        if isinstance(node.func, ast.Name) and not name:
            made = next((self.classes[k] for k in self.flow._load_keys(node.func) if k in self.classes), None)
            if made is not None:
                fields = [i.target.id for i in made.body if isinstance(i, ast.AnnAssign) and isinstance(i.target, ast.Name)]
                for field, arg in [*zip(fields, args), *((k, v) for k, v in keywords.items() if k)]:
                    self.merge(self._name(("attribute", field)), arg)
                for item in made.body:
                    if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                        self._pass(item, [self._new(), *args], keywords)
                return self._new()
            functions = self._callee(node.func)
            if functions:
                results = [self._pass(f, args, keywords) for f in functions]
                for other in results[1:]:
                    self.merge(results[0], other)
                return results[0]
        short = name.rpartition(".")[2]
        if name in _LAZY or name.startswith("itertools."):
            functions = [f for a in node.args for f in self._callee(a)]
            inner = [self.elem(a) for a in args]
            results = [self._pass(f, inner[1:] if short != "filterfalse" else inner, {}) for f in functions]
            if node.args and isinstance(node.args[0], ast.Attribute) and node.args[0].attr in _GROW and inner[1:]:
                self.merge(self.elem(self.of(node.args[0].value)), inner[-1])
            out = self._view(*args)
            for item in results if short in {"map", "starmap"} and results else inner:
                self.merge(self.elem(out), self._holding(item) if short in {"enumerate", "zip", "zip_longest", "product", "pairwise", "batched"} else item)
            return out
        if name in {"max", "min", "next", "sum", "functools.reduce"}:
            out = self._new()
            for arg in args:
                self.merge(out, self.elem(arg))
                if len(args) > 1:
                    self.merge(out, arg)
            return out
        return self._holding(*(self.elem(a) for a in args))

    # statements

    def _assign(self, target: ast.AST, value: int) -> None:
        if isinstance(target, ast.Name):
            self.merge(self._variable(target), value)
        elif isinstance(target, ast.Attribute):
            self.merge(self._name(("attribute", target.attr)), value)
        elif isinstance(target, ast.Subscript):
            owner = self.elem(self.of(target.value))
            self.merge(owner, self.elem(value) if isinstance(target.slice, ast.Slice) else value)
        elif isinstance(target, ast.Starred):
            self._assign(target.value, self._holding(self.elem(value)))
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self._assign(item, value if isinstance(item, ast.Starred) else self.elem(value))

    def _statement(self, node: ast.AST) -> None:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                self._assign(target, self.of(node.value))
                if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Slice):
                    self.grown[node] = (self.of(target.value), None)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            self._assign(node.target, self.of(node.value))
        elif isinstance(node, ast.AugAssign):
            value, target = self.of(node.value), self._new()
            self._assign(node.target, target)
            self.merge(self.elem(target), self.elem(value))
            if isinstance(node.op, ast.Add) or isinstance(node.op, ast.Mult):
                self.grown[node] = (target, value)
        elif isinstance(node, ast.For):
            self._assign(node.target, self.elem(self.of(node.iter)))
        elif isinstance(node, ast.With):
            for item in node.items:
                if item.optional_vars is not None:
                    self._assign(item.optional_vars, self.of(item.context_expr))
        elif isinstance(node, ast.Match):
            for case in node.cases:
                self._pattern(case.pattern, self.of(node.subject))
        elif isinstance(node, (ast.FunctionDef, ast.Lambda)):
            args = [*node.args.posonlyargs, *node.args.args]
            for arg, default in [*zip(args[len(args) - len(node.args.defaults):], node.args.defaults), *zip(node.args.kwonlyargs, node.args.kw_defaults)]:
                if default is not None:
                    self.merge(self._name((node, arg.arg)), self.of(default))
            for inner in ast.walk(node):
                if self.flow.scopes.get(inner) is node:
                    if isinstance(inner, ast.Return) and inner.value is not None:
                        self.merge(self._name(("return", node)), self.of(inner.value))
                    elif isinstance(inner, ast.Yield) and inner.value is not None:
                        self.merge(self.elem(self._name(("return", node))), self.of(inner.value))
                    elif isinstance(inner, ast.YieldFrom):
                        self.merge(self.elem(self._name(("return", node))), self.elem(self.of(inner.value)))

    def _pattern(self, pattern: ast.AST, value: int) -> None:
        if isinstance(pattern, ast.MatchAs):
            if pattern.name:
                self.merge(self._name((self.flow.scopes[pattern], pattern.name)), value)
            if pattern.pattern:
                self._pattern(pattern.pattern, value)
        elif isinstance(pattern, ast.MatchOr):
            for item in pattern.patterns:
                self._pattern(item, value)
        elif isinstance(pattern, (ast.MatchSequence, ast.MatchMapping)):
            for item in pattern.patterns:
                self._pattern(item, value if isinstance(item, ast.MatchStar) else self.elem(value))
            if isinstance(pattern, ast.MatchMapping) and pattern.rest:
                self.merge(self._name((self.flow.scopes[pattern], pattern.rest)), self._holding(self.elem(value)))
        elif isinstance(pattern, ast.MatchStar) and pattern.name:
            self.merge(self._name((self.flow.scopes[pattern], pattern.name)), self._holding(self.elem(value)))

    # the question

    def _iterations(self, root: ast.AST) -> Iterator[tuple[ast.AST, int, list[ast.AST]]]:
        """Each iteration under *root*: what it reads, and the code it runs per item."""
        for node in ast.walk(root):
            if isinstance(node, ast.For):
                yield node, self.of(node.iter), list(node.body)
            elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                each: list[ast.AST] = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
                for generator in reversed(node.generators):
                    each = [*generator.ifs, *each]
                    yield node, self.of(generator.iter), each
                    each = [generator.iter, *each]
            elif isinstance(node, ast.Call):
                # map, filter, reduce, sorted(key=...): a function handed over
                # with the values it will be run on.
                given = [*node.args, *(k.value for k in node.keywords)]
                run: list[ast.AST] = [a for a in given if isinstance(a, ast.Lambda) or isinstance(a, ast.Attribute) and a.attr in _GROW or self._callee(a)]
                if run:
                    for arg in given:
                        if arg not in run:
                            yield node, self.of(arg), run

    def _reached(self, roots: list[ast.AST]) -> Iterator[ast.AST]:
        seen: set[ast.AST] = set()
        pending = list(roots)
        while pending:
            root = pending.pop()
            for node in ast.walk(root):
                if node in seen:
                    continue
                self.flow._step()
                seen.add(node)
                yield node
                if isinstance(node, (ast.Name, ast.Attribute)):
                    pending.extend(self._callee(node))

    def endless(self) -> Iterator[ast.AST]:
        """The loops and calls that may lengthen the list they are reading."""
        for node, (owner, value) in self.grown.items():
            if value is not None and self.find(owner) in self.live(value, itself=False):
                yield node  # xs.extend(x for x in xs)
        for loop, source, each in self._iterations(self.tree):
            lists = self.live(source)
            for node in self._reached(each):
                if node in self.grown and self.find(self.grown[node][0]) in lists or (
                    isinstance(node, ast.Attribute) and node.attr in _GROW and self.find(self.of(node.value)) in lists):
                    yield loop
                    break


def _grows_while_read(tree: ast.Module, flow: _PathFlow) -> bool:
    def around(node: ast.AST) -> set[ast.AST]:
        out = set()
        current: ast.AST | None = node
        while current is not None:
            if isinstance(current, ast.For):
                out.add(current)
            current = flow.parents.get(current)
        return out

    for loop in dict.fromkeys(_Lists(tree, flow).endless()):
        # `kept = []`, a loop that fills it, then `rows = kept`: the two names
        # meet only after the loop, unless a loop around both comes back.
        end = getattr(loop, "end_lineno", 0)
        later = frozenset(n for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.lineno > end
            and flow.scopes[n] is flow.scopes[loop] and not isinstance(flow.scopes[n], ast.ClassDef) and not around(n) & around(loop)
            and all(isinstance(t, ast.Name) for t in (n.targets if isinstance(n, ast.Assign) else [n.target])))
        if not later or loop in _Lists(tree, flow, later).endless():
            return True
    return False


def _whole_number(node: ast.AST, flow: _PathFlow, depth: int = 0) -> int | None:
    """The value of an integer expression made of literals, else None."""
    flow._step()
    if depth > 50:
        return None
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.Name):
        sources = flow.sources.get(flow._key(node), [])
        if len(sources) == 1 and sources[0][1] == "value" and flow._key(node) not in flow.invalid:
            return _whole_number(sources[0][0], flow, depth + 1)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = _whole_number(node.operand, flow, depth + 1)
        return None if value is None else -value
    if isinstance(node, ast.BinOp):
        a, b = _whole_number(node.left, flow, depth + 1), _whole_number(node.right, flow, depth + 1)
        if a is None or b is None:
            return None
        # Past any limit here the exact value no longer matters.
        huge = 1 << 200
        if isinstance(node.op, (ast.Pow, ast.LShift)):
            if not 0 <= b <= 64 or abs(a) > 1 << 64:
                return huge
            return a ** b if isinstance(node.op, ast.Pow) else a << b
        if max(abs(a), abs(b)) > huge:
            return huge
        if isinstance(node.op, ast.Add):
            return a + b
        if isinstance(node.op, ast.Sub):
            return a - b
        if isinstance(node.op, ast.Mult):
            return a * b
        if isinstance(node.op, ast.FloorDiv) and b:
            return a // b
    return None


def _bounded_rules(tree: ast.Module, flow: _PathFlow) -> list[str]:
    rules = []
    if _grows_while_read(tree, flow):
        rules.append("bounded: mutating the collection being iterated is refused")

    def size(node: ast.AST) -> int:
        """How often a loop over a constant range runs (1 when not constant)."""
        if isinstance(node, ast.Call) and flow.canon(node.func) == "range":
            values = [_whole_number(a, flow) for a in node.args]
            known = [v for v in values if v is not None]
            if known and len(known) == len(values) and len(known) <= 3 and 0 not in known[2:]:
                span = range(*known)
                return max(1, (span[-1] - span[0]) // span.step + 1) if span else 1
        return 1

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and flow.canon(node.func) == "range":
            for arg in node.args:
                value = _whole_number(arg, flow)
                if value is not None and abs(value) > _MAX_RANGE or value is None and any(
                    isinstance(n, (ast.Pow, ast.LShift)) or isinstance(n, ast.Constant) and type(n.value) is int and abs(n.value) > _MAX_RANGE for n in ast.walk(arg)):
                    rules.append("bounded: oversized constant ranges are refused")
        loops: list[ast.AST] = []
        if isinstance(node, ast.For):
            loops = [node.iter]
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            loops = [g.iter for g in node.generators]
        if not loops:
            continue
        times, current = 1, flow.parents.get(node)
        for loop in loops:
            times *= size(loop)
        while current is not None:
            flow._step()
            if isinstance(current, ast.For):
                times *= size(current.iter)
            elif isinstance(current, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                for generator in current.generators:
                    times *= size(generator.iter)
            current = flow.parents.get(current)
        if times > _MAX_NESTED:
            rules.append("bounded: nested constant ranges that run more than 10000000 times are refused")
    return rules


def _defined_attributes(tree: ast.Module, flow: _PathFlow) -> tuple[set[str], list[str]]:
    """Attribute names the script's own classes, named tuples and argparse
    options define, and what is wrong with a class that defines them."""
    names: set[str] = set()
    rules: list[str] = []
    local = {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                base = base.value if isinstance(base, ast.Subscript) else base
                if not (flow.canon(base) in _BASES or isinstance(base, ast.Name) and base.id in local and not flow.canon(base)):
                    rules.append("class: a class may extend only its own classes, exceptions, enums and named tuples")
            if any(not (k.arg == "total" and isinstance(k.value, ast.Constant)) for k in node.keywords):
                rules.append("class: class keywords are refused")
            bound = {name for (scope, name) in flow.sources if scope is node}
            bound |= {i.target.id for i in node.body if isinstance(i, ast.AnnAssign) and isinstance(i.target, ast.Name)}
            names |= bound
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    first = next((a.arg for a in [*item.args.posonlyargs, *item.args.args]), None)
                    names |= {n.attr for n in ast.walk(item) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) and isinstance(n.value, ast.Name) and n.value.id == first}
        elif isinstance(node, ast.Call) and flow.canon(node.func) == "collections.namedtuple" and len(node.args) == 2:
            given = node.args[1]
            words = given.elts if isinstance(given, (ast.List, ast.Tuple)) else [given]
            for word in words:
                if isinstance(word, ast.Constant) and isinstance(word.value, str):
                    names.update(word.value.replace(",", " ").split())
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {"add_argument", "add_subparsers"}:
            for word in [*node.args, *(k.value for k in node.keywords if k.arg == "dest")]:
                if isinstance(word, ast.Constant) and isinstance(word.value, str):
                    names.add(word.value.lstrip("-").replace("-", "_"))
    if names & _RESERVED:
        rules.append("class: these names belong to paths, files or functions; choose others: " + ", ".join(sorted(names & _RESERVED)))
    return names - _RESERVED, rules


def _attribute_rules(node: ast.Attribute, flow: _PathFlow, defined: set[str]) -> list[str]:
    rules = []
    parent, call = flow.canon(node.value), flow.parents.get(node)
    direct = call if isinstance(call, ast.Call) and call.func is node else None
    module = parent in MODULES
    if module:
        if node.attr not in MEMBERS[parent].split():
            rules.append("module-member: attribute is not on this module's allow-list")
    elif node.attr not in VALUE_MEMBERS and node.attr not in defined:
        rules.append("value-member: method or attribute is not on the read/report allow-list")
    if node.attr.startswith("_") or node.attr in DANGEROUS and (module or node.attr != "remove"):
        rules.append("effects: mutation, process, or hidden attribute is forbidden")
    if node.attr == "replace" and flow.canon(node) != "dataclasses.replace":
        # `str.replace` takes two texts and a date's takes named fields; a
        # path's takes one target and overwrites it.
        texts = direct is not None and len(direct.args) >= 2 and not any(isinstance(a, ast.Starred) for a in direct.args) and all(k.arg == "count" for k in direct.keywords)
        dates = direct is not None and not direct.args and bool(direct.keywords) and all(k.arg in {"year", "month", "day", "hour", "minute", "second", "microsecond", "tzinfo", "fold"} for k in direct.keywords)
        if module or not (texts or dates):
            rules.append("effects: replace is allowed only as text.replace(old, new) or with named date fields")
    if node.attr == "copy" and not module and (direct is None or direct.args or direct.keywords):
        rules.append("effects: copy is allowed only on a list or dictionary, with no argument")
    if node.attr in _GROW and flow.canon(node.value) and not module:
        rules.append("bounded: list methods must be called on a list, not on the class")
    if not isinstance(node.ctx, ast.Load) and (parent or node.attr in _FLOW_METHODS):
        rules.append("indirection: attributes of modules, files, paths and classes cannot be replaced")
    return rules


def _path_class_rules(tree: ast.Module, flow: _PathFlow) -> list[str]:
    """The Path class itself (unlike a path) must not become a value: called
    through another name, `P.replace(a, b)` looks like text."""
    annotations = {n for node in ast.walk(tree) for root in (getattr(node, "annotation", None), getattr(node, "returns", None))
                   if isinstance(root, ast.AST) for n in ast.walk(root)}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Name, ast.Attribute)) or node in annotations or flow.canon(node) not in _PATH_CLASSES:
            continue
        parent = flow.parents.get(node)
        outer = flow.parents.get(parent) if isinstance(parent, ast.Tuple) else parent
        if isinstance(parent, ast.Call) and (parent.func is node or flow.canon(parent.func) == "map" and parent.args[:1] == [node]):
            continue
        if isinstance(outer, ast.Call) and flow.canon(outer.func) in {"isinstance", "issubclass"}:
            continue
        call = flow.parents.get(parent) if isinstance(parent, ast.keyword) and parent.arg == "type" else None
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "add_argument":
            continue
        return ["indirection: the Path class may only be called, or named in isinstance, map, an annotation or add_argument(type=...)"]
    return []


def _names_credential(node: ast.AST, flow: _PathFlow) -> bool:
    """Does the path *node* is built from name a credential in one piece?"""
    return any((value := flow._constant(part)) is not None and CREDENTIAL.search(value) for part in flow.backward(node))


def _creates_visibly(target: ast.AST, flow: _PathFlow) -> bool:
    """A new file goes beneath a path the caller typed, never into a hidden
    folder the script names (an autostart or configuration folder)."""
    if not flow.caller(target):
        return False
    for part in flow.backward(target):
        if flow.canon(part).startswith("sys.stdin"):
            return False
        text = flow._constant(part)
        if text is not None and any(piece.startswith(".") and piece != "." for piece in text.replace("\\", "/").split("/")):
            return False
    return True


def _path_rules(tree: ast.Module, flow: _PathFlow) -> list[str]:
    rules = []
    prose = {n.value for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.expr) or node in prose:
            continue
        folded = flow._constant(node)
        if folded is not None and CREDENTIAL_ANYWHERE.search(folded):
            rules.append("credentials: a text names a credential")
        if not isinstance(node, ast.Call):
            continue
        name = flow.canon(node.func)
        targets: list[ast.AST] = []
        if name in FILE_CALLS or name in _PATH_CLASSES:
            targets = list(node.args) or [ast.Constant(".")]
            targets += [k.value for k in node.keywords if k.arg in {"path", "pathname", "root_dir"}]
            if any(k.arg not in {"path", "pathname", "root_dir", "recursive", "include_hidden", "follow_symlinks", "topdown", "onerror"} for k in node.keywords):
                rules.append("input-path: unsupported filesystem keyword")
        elif isinstance(node.func, ast.Attribute) and node.func.attr in FILE_METHODS and name != "io.open":
            targets = [node.func.value]
            if node.func.attr in {"glob", "rglob"}:
                targets += list(node.args)
        elif name in {"open", "io.open"}:
            targets = list(node.args[:1])
        if any(_names_credential(n, flow) for n in targets):
            rules.append("credentials: a path names a credential")
        if name not in {"open", "io.open"} and any(not flow.input(n) for n in targets):
            rules.append("input-path: file access requires caller/stdin input or a relative path without parent traversal")
    return rules


def _python(text: str) -> list[str]:
    # Python obeys a source-encoding line when it runs the file, so text that
    # reads as a comment here could run as code there. The bytes are parsed,
    # as Python parses them, and any encoding but UTF-8 is refused.
    rules: list[str] = []
    for line in re.split(r"\r\n|\r|\n", text)[:2]:
        cookie = re.match(r"[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)", line)
        if cookie and cookie[1].lower().replace("_", "-") not in {"utf-8", "utf8"}:
            rules.append("encoding: only UTF-8 source is accepted")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text.encode())
    except (SyntaxError, ValueError):
        return [*rules, "syntax: invalid Python"]
    flow = _PathFlow(tree)
    if flow.recursive_generators:
        rules.append("bounded: recursive generators are refused")
    defined, class_rules = _defined_attributes(tree, flow)
    rules.extend(class_rules)
    local_calls = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef))} | {name for _, name in flow.imports}
    shared = {name for n in ast.walk(tree) if isinstance(n, (ast.Global, ast.Nonlocal)) for name in n.names}
    imported = {name for _, name in flow.imports}
    # A class body falls back to the outer name wherever its own is not bound.
    if any(isinstance(scope, ast.ClassDef) and name in imported for scope, name in flow.sources) or any(name in shared or len(flow.sources[scope, name]) != sum(1 for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) and flow.scopes[n] is scope
            for a in n.names if (a.asname or a.name.split(".")[0]) == name) for scope, name in flow.imports):
        rules.append("indirection: an imported name cannot be bound to anything else")
    # A name bound only on some path falls back to the builtin on the others.
    if shared & BUILTINS or any(name in DIRECT_ONLY for _, name in flow.sources):
        rules.append("indirection: open, iter, type and range cannot be redefined, nor any builtin through global")
    for node in ast.walk(tree):
        kind = type(node).__name__
        if isinstance(node, (ast.While, ast.AsyncFor, ast.AsyncWith, ast.Await, ast.AsyncFunctionDef)) or isinstance(node, ast.comprehension) and node.is_async:
            rules.append("bounded: while loops and asynchronous work are refused")
        elif kind not in SYNTAX:
            rules.append(f"python-syntax: {kind} is not supported in a helper script")
        if isinstance(node, (ast.Name, ast.Attribute)):
            name, parent = flow.canon(node), flow.parents.get(node)
            called = isinstance(parent, ast.Call) and parent.func is node
            if name in FILE_CALLS and not called:
                rules.append("indirection: filesystem functions must be called directly")
            if name in MODULES and not (isinstance(parent, ast.Attribute) and parent.value is node) and isinstance(node.ctx, ast.Load):
                rules.append("indirection: module objects cannot be used as values or rebound")
            if not called and (name in DIRECT_ONLY or isinstance(node, ast.Attribute) and node.attr in FILE_METHODS | {"format", "format_map"}):
                rules.append("indirection: checked open/format methods, iter, type and range must be called directly")
            if isinstance(node, ast.Name):
                if node.id.startswith("__") and node.id not in {"__name__", "__doc__"}:
                    rules.append("indirection: hidden namespace access is refused")
                if node.id in _REFUSED_BUILTINS:
                    rules.append("indirection: dynamic execution or introspection is forbidden")
                if isinstance(node.ctx, ast.Load) and name == node.id and node.id not in BUILTINS and node.id not in MODULES and not any(k in flow.imports for k in flow._load_keys(node)):
                    rules.append("call-target: only declared functions and allowed builtins/imports may be called or named")
        if isinstance(node, ast.FunctionDef) and node.name.startswith("__") and node.name not in _DUNDERS:
            rules.append("class: this special method is not on the allow-list: " + node.name)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            if any(m not in MODULES for m in modules) or (isinstance(node, ast.ImportFrom) and node.level):
                rules.append("imports: only the read/report standard-library allow-list is permitted")
            if isinstance(node, ast.ImportFrom) and any(a.name not in MEMBERS.get(node.module or "", "").split() for a in node.names):
                rules.append("imports: member is not on this module's allow-list")
            if isinstance(node, ast.ImportFrom) and any(a.name in DANGEROUS or a.name == "replace" for a in node.names):
                rules.append("effects: destructive or process imports are forbidden")
            if any(a.asname or a.name == "*" for a in node.names):
                rules.append("indirection: aliased and wildcard imports are refused")
        if isinstance(node, ast.Attribute):
            rules.extend(_attribute_rules(node, flow, defined))
        if isinstance(node, ast.Call):
            name = flow.canon(node.func)
            if isinstance(node.func, ast.Name) and node.func.id not in BUILTINS | local_calls:
                rules.append("call-target: only declared functions and allowed builtins/imports may be called")
            if not isinstance(node.func, (ast.Name, ast.Attribute)):
                rules.append("call-target: indirect call expressions are refused")
            if isinstance(node.func, ast.Attribute) and node.func.attr in {"format", "format_map"}:
                fmt = node.func.value
                valid = False
                if isinstance(fmt, ast.Constant) and isinstance(fmt.value, str):
                    try:
                        valid = all(field is None or (
                            re.fullmatch(r"[A-Za-z0-9_]*", field) is not None
                            and "{" not in (spec or "") and "}" not in (spec or "")
                            and conversion in {None, "r", "s", "a"})
                            for _literal, field, spec, conversion in string.Formatter().parse(fmt.value))
                    except ValueError:
                        pass
                if not valid:
                    rules.append("format: require literal fields without attribute/index lookup")
            if name == "iter" and (len(node.args) != 1 or isinstance(node.args[0], ast.Starred) or node.keywords):
                rules.append("bounded: sentinel iterators are refused")
            if name == "type":
                parent = flow.parents.get(node)
                shown = isinstance(parent, (ast.Compare, ast.FormattedValue)) or isinstance(parent, ast.Call) and flow.canon(parent.func) in {"print", "str", "repr"}
                if len(node.args) != 1 or isinstance(node.args[0], ast.Starred) or node.keywords or not shown:
                    rules.append("indirection: type(value) may only be compared or printed")
            if name in {"open", "io.open"} or isinstance(node.func, ast.Attribute) and node.func.attr == "open":
                method = isinstance(node.func, ast.Attribute) and name != "io.open"
                index = 0 if method else 1
                mode = node.args[index] if len(node.args) > index else ast.Constant("r")
                mode = next((k.value for k in node.keywords if k.arg == "mode"), mode)
                if not isinstance(mode, ast.Constant) or mode.value not in ("r", "rb", "rt", "x", "xb", "xt") or any(k.arg in ("opener", None) for k in node.keywords):
                    rules.append("open-mode: only read or exclusive create is permitted")
                else:
                    target = node.func.value if method and isinstance(node.func, ast.Attribute) else (node.args[0] if node.args else ast.Constant(None))
                    if not (_creates_visibly(target, flow) if str(mode.value).startswith("x") else flow.input(target)):
                        rules.append("output-path: a new file must go beneath a path argument, in no hidden folder; a read must derive from caller/stdin or a relative path")
            if name.startswith("os.") and name not in {"os.stat", "os.lstat", "os.listdir", "os.scandir", "os.walk", "os.getcwd", "os.fspath"} and not name.startswith("os.path."):
                rules.append("os-effects: only local read operations are permitted")
            if name.startswith("itertools.") and name.split(".")[-1] in {"count", "cycle", "repeat"}:
                rules.append("bounded: potentially infinite iterators are refused")
    rules.extend(_path_class_rules(tree, flow))
    rules.extend(_path_rules(tree, flow))
    rules.extend(_bounded_rules(tree, flow))
    return rules


# --- Bash -------------------------------------------------------------------
#
# The screen reads Bash with its own small lexer. It knows plain words, quotes,
# `$1` and `$name`, comments, `;` `|` `&&` `||`, if/then/elif/else/fi and a few
# redirects. Every other character with a meaning to Bash is a refusal, so what
# is checked below is what Bash runs.


class _Word(str):
    """One word after quote removal. ``vars``: the variables expanded in it;
    ``unquoted``: one of them outside double quotes; ``plain``: no quote and no variable;
    ``assign``: the name, when Bash reads the word as an assignment."""

    vars: tuple[str, ...] = ()
    unquoted = False
    plain = False
    assign: str | None = None


_BLANK = " \t"
_BARE = frozenset(string.ascii_letters + string.digits + "_./,:=@%+^-!]#")
_NAME = r"[A-Za-z_][A-Za-z_0-9]*"
_EXPANSION = re.compile(rf"\$([1-9](?![0-9])|{_NAME})")
_KEYWORDS = frozenset({"if", "then", "elif", "else", "fi", "!"})
_UNSUPPORTED = frozenset("eval exec source . while until for do done function trap case esac select time coproc in [[ [ let declare local readonly export unset shift read command builtin alias".split())
#: Shell and program control: a script that sets one changes what its commands
#: do (which program runs, which configuration git reads).
_CONTROL = re.compile(r"PATH|IFS|ENV|SHELLOPTS|BASHOPTS|CDPATH|GLOBIGNORE|HOME|PAGER|EDITOR|VISUAL|TMPDIR|LOCPATH|NLSPATH|POSIXLY_CORRECT|PS4|PROMPT_COMMAND|SHELL|OPT[A-Z]+|_|(?:BASH|LD|GIT|XDG|LC|LANG|GREP|JQ|GLIBC|MALLOC|HIST|GCONV)[A-Z_]*")
_SIMPLE = re.compile(r"[A-Za-z0-9_.,:=@%+/-]+")
_COMPONENT = r"[A-Za-z0-9_-][A-Za-z0-9_.-]*"
#: A whole variable, or a path beneath one.
_VARIABLE_WORD = re.compile(rf"\$(?:[1-9]|{_NAME})(?:/{_COMPONENT})*/?")
_CALLER_TARGET = re.compile(rf"\$[1-9](?:/{_COMPONENT})?")
#: Programs with an option that deletes, overwrites, runs a program or never
#: ends. A variable must not be able to supply one.
_GUARDED = frozenset({"sort", "uniq", "sed", "tail", "find", "git", "date"})
_GIT_GLOBALS = ("--no-pager", "--no-optional-locks", "--no-lazy-fetch", "core.fsmonitor=false", "log.showSignature=false", "diff.submodule=short")


def _bash_tokens(text: str, rules: list[str]) -> list[tuple[str, _Word]]:
    tokens: list[tuple[str, _Word]] = []
    shell = "shell-syntax: substitution, evaluation, functions, loops, escapes and expansions other than $1 and $name are refused"
    effects = "shell-effects: background work, append and unsafe redirects are refused"
    i, end = 0, len(text)
    while i < end:
        char = text[i]
        if char in _BLANK:
            i += 1
            continue
        if char == "#":
            while i < end and text[i] != "\n":
                i += 1
            continue
        if char in "\n;|&":
            pair = text[i:i + 2]
            if pair in {"&&", "||"}:
                tokens.append(("op", _Word(pair)))
                i += 2
                continue
            if char == "&":
                rules.append(effects)
                char = ";"
            if pair in {";;", ";&", "|&"}:
                rules.append(shell)
            tokens.append(("op", _Word(char)))
            i += 1
            continue
        descriptor = re.compile(r"([0-9]*)([<>])").match(text, i)
        if descriptor:
            i = descriptor.end()
            merge = re.compile(r"&[12](?=[\s;|&]|$)").match(text, i)
            if descriptor[2] == ">" and descriptor[1] in {"", "1", "2"} and merge:
                i = merge.end()  # 2>&1: one open stream onto another
                continue
            if text[i:i + 1] in {"<", ">", "|", "&", "("} or descriptor[1] and descriptor[1] + descriptor[2] != "2>":
                rules.append(effects)
                i += 1
            tokens.append(("redirect", _Word(descriptor[0])))
            continue
        built: list[str] = []
        names: list[str] = []
        unquoted, quoted, prefix = False, False, ""
        while i < end and text[i] not in " \t\n;|&<>":
            char = text[i]
            if char == "'":
                close = text.find("'", i + 1)
                if close < 0:
                    rules.append("syntax: invalid shell quoting")
                    return tokens
                built.append(text[i + 1:close])
                quoted, i = True, close + 1
                continue
            if char == '"':
                quoted, i = True, i + 1
                while i < end and text[i] != '"':
                    found = _EXPANSION.match(text, i)
                    if found:
                        built.append(found[0])
                        names.append(found[1])
                        i = found.end()
                        continue
                    if text[i] in "$`" or text[i] == "\\" and text[i + 1:i + 2] in {"$", "`", '"', "\\", "\n"}:
                        rules.append(shell)
                    built.append(text[i])
                    i += 1
                if i >= end:
                    rules.append("syntax: invalid shell quoting")
                    return tokens
                i += 1
                continue
            found = _EXPANSION.match(text, i)
            if found:
                built.append(found[0])
                names.append(found[1])
                unquoted, i = True, found.end()
                continue
            if char in "*?[":
                rules.append("input-path: unquoted glob operands are refused")
            elif char == "~":
                rules.append("input-path: parent traversal and home expansion are refused")
            elif char not in _BARE:
                rules.append(shell)
            if not quoted and not names:
                prefix += char
            built.append(char)
            i += 1
        word = _Word("".join(built))
        word.vars, word.unquoted, word.plain = tuple(names), unquoted, not quoted and not names
        assignment = re.match(rf"({_NAME})=", prefix)
        word.assign = assignment[1] if assignment else None
        tokens.append(("word", word))
    return tokens


@dataclass
class _Command:
    words: list[_Word]
    redirects: list[tuple[str, _Word]]
    certain: bool = True  # always run, in this shell


def _bash_commands(tokens: list[tuple[str, _Word]], rules: list[str]) -> list[_Command]:
    """Every command, whichever branch or pipeline it is in."""
    broken = "syntax: this arrangement of commands is not one the screen reads"
    commands: list[_Command] = []
    statement: list[_Command] = []
    blocks: list[str] = []
    current = _Command([], [])
    joined = opened = closed = False  # after | && ||; after a keyword; after fi
    redirect: str | None = None
    follows = {"if": "", "then": "if elif", "elif": "then", "else": "then", "fi": "then else"}
    for kind, word in [*tokens, ("op", _Word("\n"))]:
        if redirect is not None:
            if kind == "word":
                current.redirects.append((redirect, word))
            else:
                rules.append(broken)
            redirect = None
            if kind == "word":
                continue
        if kind == "redirect":
            redirect = str(word)
            if closed:
                rules.append(broken)
        elif kind == "word":
            if closed:
                rules.append(broken)
            if not current.words and not current.redirects and word.plain and word in _KEYWORDS:
                current.certain = False
                if word == "!":
                    continue
                if follows[word] and (not blocks or blocks[-1] not in follows[word].split()):
                    rules.append(broken)
                elif word == "fi":
                    blocks.pop()
                    closed = True
                elif word == "if":
                    blocks.append("if")
                else:
                    blocks[-1] = str(word)
                joined, opened = False, True
                continue
            current.words.append(word)
        else:
            empty = not current.words and not current.redirects
            if empty and not opened:
                if word == "\n":
                    continue  # a blank line, or a line that ends after | && ||
                rules.append(broken)
            if not empty:
                current.certain = current.certain and not blocks
                statement.append(current)
            joined = word in {"|", "&&", "||"}
            if not joined:
                if len(statement) > 1:
                    for command in statement:
                        command.certain = False
                commands.extend(statement)
                statement = []
            current, opened, closed = _Command([], [], certain=not joined), False, False
    if blocks or joined or statement:
        rules.append(broken)
    return commands


def _bash(text: str) -> list[str]:
    rules: list[str] = []
    commands = _bash_commands(_bash_tokens(text.partition("\n")[2], rules), rules)
    first = commands[0] if commands else _Command([], [])
    if first.words != ["set", "-o", "noclobber"] or first.redirects or not first.certain or not all(w.plain for w in first.words):
        rules.append("noclobber: bash requires set -o noclobber as its first command")
    # Name -> the values it may hold; None is what the caller passed.
    values: dict[str, list[str | None]] = {}
    for command in commands:
        rules.extend(_bash_command(command, values))
    return rules


def _bash_command(command: _Command, values: dict[str, list[str | None]]) -> list[str]:
    rules: list[str] = []
    words = command.words
    for word in [*words, *(target for _, target in command.redirects)]:
        if CREDENTIAL_ANYWHERE.search(word):
            rules.append("credentials: a shell word names a credential")
        for name in word.vars:
            if not name.isdigit() and name not in values:
                rules.append("variables: only positional or script-assigned variables may expand")
            elif word.unquoted and any(v is not None and not _SIMPLE.fullmatch(v) for v in values.get(name, ())):
                rules.append(f'variables: write "${name}" in double quotes; its value would be split or expanded')
    if not words:
        return [*rules, "command: a redirect needs a command"] if command.redirects else rules
    if words[0].assign and len(words) == 1 and not command.redirects:
        return rules + _bash_assignment(words[0], command.certain, values)
    for operator, target in command.redirects:
        if target == "/dev/null" and not target.vars:
            continue
        if operator not in {"<", ">"} or not target.vars or not _CALLER_TARGET.fullmatch(target):
            rules.append("output-path: redirects must name a caller argument")
        if CREDENTIAL.search(target):
            rules.append("credentials: a path names a credential")
    name = words[0]
    if name.plain and name in _UNSUPPORTED:
        return [*rules, "shell-syntax: this shell construct is refused: " + name]
    if name == "set":
        if not all(w.plain for w in words) or not re.fullmatch(r"-(?:[eu]+|[eu]*o (?:noclobber|pipefail|errexit|nounset))", " ".join(words[1:])):
            rules.append("command: set may only turn on noclobber, errexit, nounset and pipefail")
        return rules
    if name.vars or name not in COMMANDS:
        return [*rules, "command: not on the local read/report allow-list: " + name]
    args = words[1:]
    if name not in _TEXT_ONLY | {"test"} and any(w.vars and not _VARIABLE_WORD.fullmatch(w) for w in args):
        rules.append("input-path: composed variable operands are refused")
    if name in _GUARDED and any(w.unquoted for w in args):
        rules.append(f"options: write a variable given to {name} in double quotes, so it stays one argument")
    paths, problems = _command_rules(str(name), args)
    rules.extend(problems)
    for path in paths:
        if CREDENTIAL.search(path):
            rules.append("credentials: a path names a credential")
        if path.startswith(("/", "~")) and path != "/dev/null":
            rules.append("input-path: local file operands must come from caller arguments")
        if ".." in path.split("/"):
            rules.append("input-path: parent traversal and home expansion are refused")
        if re.search(r"(?:^|/)dev/+", path) and path != "/dev/null":
            rules.append("input-path: device files other than /dev/null are refused")
    return rules


def _bash_assignment(word: _Word, certain: bool, values: dict[str, list[str | None]]) -> list[str]:
    name = word.assign or ""
    value = word[len(name) + 1:]
    rules = []
    if _CONTROL.fullmatch(name):
        rules.append("variables: shell control variables cannot be assigned")
    if word.vars:
        if not re.fullmatch(r"\$[1-9]", value):
            rules.append("input-path: assigned values must be relative literals or a positional parameter")
    elif not _relative(value) or value.startswith("-"):
        rules.append("input-path: assigned values must be relative literals or a positional parameter, and may not start with -")
    if not certain and name not in values:
        # Not run, the name would keep whatever the caller's environment holds.
        rules.append("variables: give a variable a value on a line of its own before changing it in a branch or list")
    values.setdefault(name, []).append(None if word.vars else value)
    return rules


# F2: exact options only. No getopt abbreviation; every short cluster is parsed.
# (short flags, short flags taking a value, long flags, long value flags, min/max operands)
OPTIONS = {
    "cat": ("AbenstuvET", "", "show-all number-nonblank number squeeze-blank show-ends show-tabs show-nonprinting", "", 0, None),
    "grep": ("EFGPivwxyzcLlnHhoqs", "efmABCD", "extended-regexp fixed-strings perl-regexp ignore-case invert-match word-regexp line-regexp count files-without-match files-with-matches line-number with-filename no-filename only-matching quiet silent", "regexp max-count after-context before-context context directories", 1, None),
    "sort": ("bdfgimnhrRsuVz", "kSt", "ignore-leading-blanks dictionary-order ignore-case general-numeric-sort ignore-nonprinting month-sort numeric-sort human-numeric-sort reverse random-sort stable unique zero-terminated check", "key buffer-size field-separator parallel", 0, None),
    "uniq": ("cduiz", "fsw", "count repeated unique ignore-case zero-terminated", "skip-fields skip-chars check-chars", 0, 1),
    "wc": ("clmwL", "", "bytes chars lines words max-line-length", "", 0, None),
    "cut": ("nsz", "bcdf", "complement only-delimited zero-terminated", "bytes characters fields delimiter output-delimiter", 0, None),
    "tr": ("cdsCt", "", "complement delete squeeze-repeats truncate-set", "", 1, 2),
    "head": ("qvz", "nc", "quiet silent verbose zero-terminated", "lines bytes", 0, None),
    "tail": ("qvz", "nc", "quiet silent verbose zero-terminated", "lines bytes", 0, None),
    "jq": ("nrcsCeajMSR", "", "null-input raw-output compact-output slurp color-output monochrome-output exit-status ascii-output join-output sort-keys raw-input", "indent", 1, None),
    "date": ("uR", "d", "utc universal rfc-email", "date iso-8601 rfc-3339", 0, 1),
    "stat": ("Lf", "ct", "dereference file-system", "format printf", 1, None),
    "sha256sum": ("btcz", "", "binary text check zero tag ignore-missing quiet status strict warn", "", 0, None),
    "printf": ("", "", "", "", 1, None),
    "echo": ("nE", "", "", "", 0, None),
    "test": ("", "", "", "", 1, 3),
    "basename": ("az", "s", "multiple zero", "suffix", 1, 2),
    "dirname": ("z", "", "zero", "", 1, None),
    "realpath": ("eLmPqsz", "", "canonicalize-existing canonicalize-missing logical physical quiet strip no-symlinks zero", "relative-to relative-base", 1, None),
    "comm": ("123z", "", "check-order nocheck-order zero-terminated total", "output-delimiter", 2, 2),
    "diff": ("abBiEwZyqrsuN", "UC", "text ignore-space-change ignore-blank-lines ignore-case ignore-tab-expansion ignore-all-space ignore-trailing-space side-by-side brief recursive report-identical-files new-file", "unified context width", 2, 2),
}
#: Commands whose operands are text or names, never a file they open.
_TEXT_ONLY = frozenset({"echo", "printf", "tr", "basename", "dirname", "true", "false", "exit"})
_SED = re.compile(r"s/(?:[^/\n\\]|\\[^\n])*/(?:[^/\n\\]|\\[^\n])*/[gIp0-9]*|(?:[0-9]+(?:,[0-9]+)?|/(?:[^/\n\\]|\\[^\n])*/)?[pdq]")


@dataclass
class _Parsed:
    operands: list[_Word]
    values: list[tuple[str, str]]  # option, its value
    ok: bool = True
    loose: bool = False  # a variable stands where it could be read as an option


def _options(command: str, args: list[_Word]) -> _Parsed:
    flags, valued, longs, longvalues, minimum, maximum = OPTIONS[command]
    out = _Parsed([], [])
    i, options = 0, True
    while i < len(args):
        word = args[i]
        i += 1
        if options and word.vars:
            out.loose = True
            out.operands.append(word)
        elif word == "--" and options:
            options = False
        elif options and word.startswith("--"):
            key, equal, value = word[2:].partition("=")
            if key in longvalues.split():
                if not equal:
                    if i == len(args):
                        out.ok = False
                        return out
                    value = args[i]
                    i += 1
                out.values.append((key, value))
            elif key not in longs.split() or equal:
                out.ok = False
                return out
        elif options and word.startswith("-") and word != "-":
            cluster = word[1:]
            for at, char in enumerate(cluster):
                if char in valued:
                    value = cluster[at + 1:]
                    if command in {"tail", "head"} and value and not re.fullmatch(r"[+-]?[0-9]+[bBkKmMgG]?", value):
                        out.ok = False
                        return out
                    if not value:
                        if i == len(args):
                            out.ok = False
                            return out
                        value = args[i]
                        i += 1
                    out.values.append((char, value))
                    break
                if char not in flags:
                    out.ok = False
                    return out
        else:
            out.operands.append(word)
    out.ok = len(out.operands) >= minimum and (maximum is None or len(out.operands) <= maximum)
    return out


def _command_rules(name: str, args: list[_Word]) -> tuple[Sequence[str], list[str]]:
    """The files this command may open, and what is wrong with it."""
    guard = [f'options: write -- before a variable given to {name}, so its value cannot be an option']
    if name in {"true", "false", "exit"}:
        fine = not args or name == "exit" and len(args) == 1 and re.fullmatch(r"[0-9]{1,3}", args[0])
        return [], [] if fine else ["options: unsupported argument for " + name]
    if name == "test":
        unary = {"-e", "-f", "-d", "-r", "-w", "-x", "-s", "-L", "-z", "-n"}
        binary = {"=", "!=", "-eq", "-ne", "-lt", "-le", "-gt", "-ge", "-nt", "-ot", "-ef"}
        if len(args) == 2 and args[0] in unary:
            return [] if args[0] in {"-z", "-n"} else args[1:], []
        if len(args) == 3 and args[1] in binary:
            return [args[0], args[2]] if args[1] in {"-nt", "-ot", "-ef"} else [], []
        return [], [] if len(args) == 1 else ["options: unsupported test expression"]
    if name == "awk":
        return args, ["awk-effects: awk programs require unsupported embedded-language analysis"]
    if name == "sed":
        return _sed(args, guard)
    if name == "find":
        return _find(args)
    if name == "git":
        return _git(args)
    if name == "tail" and any(t.startswith(("-f", "-F", "--follow", "--retry")) for t in args):
        return [], ["bounded: follow modes start persistent work"]
    if name == "date" and any(t.startswith(("-s", "--set")) for t in args):
        return [], ["command-effects: setting the clock is forbidden"]
    if name == "sort" and any(t.startswith("--compress-program") for t in args):
        return [], ["command-effects: external compression programs are forbidden"]
    if name == "sort" and any(t.startswith(("-o", "--output")) for t in args):
        return [], ["command-output: output files must use checked exclusive redirects"]
    parsed = _options(name, args)
    operands = parsed.operands
    if not parsed.ok:
        return [], ["options: unsupported option, option bundle, or operand count for " + name]
    if name == "date":
        # A bare number would set the clock.
        return [], [] if all(w.startswith("+") and not w.vars for w in operands) else ["command-effects: date takes only a +format"]
    if name == "printf" and (operands[0].vars or not re.fullmatch(r"(?:[^%$]|%%|%[-+ #0]*[0-9]*(?:\.[0-9]+)?[diouxXfFeEgGaAcspbq])*", operands[0])):
        return [], ["printf-format: require a literal read/report format; no variable assignments"]
    if name in _TEXT_ONLY:
        return [], []
    problems = guard if parsed.loose and name in _GUARDED else []
    paths: list[str] = [str(w) for w in operands]
    if name == "jq":
        # Small data-expression language: no file programs, environment, input
        # streams, recursion, loops or user-defined filters.
        words = set(re.findall(r"(?<![.\w])[A-Za-z_][A-Za-z_0-9]*", operands[0]))
        if not words <= {"length", "keys", "values", "sort", "unique", "reverse", "flatten", "map", "select", "true", "false", "null", "type", "tostring", "tonumber", "add", "min", "max", "has"}:
            problems = [*problems, "jq: unsupported data expression"]
        if operands[0].vars or re.search(r"\.\.|\b(?:env|input|inputs|repeat|recurse|while|until|def)\b|\$", operands[0]):
            problems = [*problems, "jq: persistent, environment or indirect program access"]
        return paths[1:], problems
    if name == "grep":
        pattern = any(option in {"e", "f", "regexp"} for option, _ in parsed.values)
        return [*(paths if pattern else paths[1:]), *(value for option, value in parsed.values if option == "f")], problems
    return paths, problems


def _sed(args: list[_Word], guard: list[str]) -> tuple[Sequence[str], list[str]]:
    """Do not parse a second programming language optimistically.

    sed d deletes pattern space, not disk data. File scripts, extensions and
    unknown flags refuse. Every -e expression is checked independently.
    """
    refused = ["sed-effects: only simple substitutions and print/delete/quit expressions are permitted"]
    expressions: list[_Word] = []
    files: list[str] = []
    expected, options, loose = False, True, False
    for arg in args:
        if expected:
            expressions.append(arg)
            expected = False
        elif options and arg == "--":
            options = False
        elif options and arg == "-e":
            expected = True
        elif options and arg in {"-n", "-E", "-r", "--quiet", "--silent", "--posix", "--sandbox"}:
            continue
        elif options and arg.startswith("-"):
            return [], refused
        elif not expressions:
            expressions.append(arg)
        else:
            loose = loose or options and bool(arg.vars)
            files.append(arg)
    if expected or not expressions or any(e.vars or not _SED.fullmatch(e) for e in expressions):
        return files, refused
    return files, guard if loose else []


def _find(args: list[_Word]) -> tuple[Sequence[str], list[str]]:
    if any(t in {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"} for t in args):
        return [], ["find-effects: only traversal and printing are permitted"]
    unsupported = ["options: unsupported find option"]
    valued = {"-name", "-iname", "-path", "-ipath", "-type", "-size", "-mtime", "-maxdepth", "-mindepth"}
    plain = {"-print", "-print0", "-empty", "-readable", "-writable", "-executable", "-a", "-o", "-not", "!"}
    i, starts = 0, []
    while i < len(args) and args[i] in {"-H", "-L", "-P"}:
        i += 1
    while i < len(args) and not args[i].startswith("-") and args[i] != "!":
        if args[i].vars and "/" not in args[i]:
            return [], ['options: write the folder given to find as "$1/", so its value cannot be an action such as -delete']
        starts.append(str(args[i]))
        i += 1
    while i < len(args):
        word = args[i]
        if word.vars or word not in valued | plain or word in valued and i + 1 == len(args):
            return starts, unsupported
        i += 2 if word in valued else 1
    return starts, [] if args else unsupported


def _git(args: list[_Word]) -> tuple[Sequence[str], list[str]]:
    """Git's ostensibly read-only commands can fetch missing objects, refresh the
    index, or run programs the repository's own configuration names: a clean
    filter on any comparison with working files, an external diff inside a
    submodule, a signature check behind a named or default log format."""
    refused = ["git: require git --no-pager --no-optional-locks --no-lazy-fetch -c core.fsmonitor=false -c log.showSignature=false "
               "-c diff.submodule=short and one of log/show (--no-ext-diff --no-textconv and --oneline or a literal --format=%...), "
               "diff (--no-ext-diff --no-textconv, with --cached or two revisions before --), blame (--no-textconv REVISION -- FILE), "
               "rev-parse, ls-files, cat-file; status and other comparisons with working files can run a configured filter"]
    given: set[str] = set()
    at = 0
    while at < len(args):
        if args[at] in {"--no-pager", "--no-optional-locks", "--no-lazy-fetch"}:
            given.add(args[at])
            at += 1
        elif args[at] == "-c" and at + 1 < len(args) and "=" in args[at + 1] and args[at + 1] in _GIT_GLOBALS:
            given.add(args[at + 1])
            at += 2
        else:
            break
    if given != set(_GIT_GLOBALS) or at >= len(args) or args[at] not in GIT_READ:
        return [], refused
    subcommand, rest = args[at], args[at + 1:]
    common = {"--oneline", "--stat", "--name-only", "--name-status", "--short", "--cached", "--staged", "--numstat", "--check", "--abbrev-ref",
              "--show-toplevel", "--show-prefix", "--verify", "--is-inside-work-tree", "--all", "--reverse", "--no-renames", "--follow",
              "--no-ext-diff", "--no-textconv", "-p", "-s", "-z", "-b", "-l", "-e", "-t"}
    valued = {"-n", "--max-count", "--since", "--until", "--author", "--grep"}
    flags: set[str] = set()
    formats: list[str] = []
    revisions: list[_Word] = []
    files: list[str] = []
    options, separated = True, False
    i = 0
    while i < len(rest):
        word = rest[i]
        i += 1
        if separated:
            files.append(word)
        elif word == "--":
            separated = True
        elif options and word.vars:
            return files, ['options: write -- before a file, or --end-of-options before a revision, that comes from a variable given to git']
        elif options and word == "--end-of-options":
            options = False
        elif options and word.startswith("-"):
            key, equal, value = word.partition("=")
            if key in {"--format", "--pretty"} and equal:
                formats.append(value)
            elif key in valued:
                if not equal:
                    if i == len(rest):
                        return files, refused
                    i += 1
            elif key not in common or equal:
                return files, ["options: unsupported git option"]
            flags.add(key)
        else:
            revisions.append(word)
    helpers = {"--no-ext-diff", "--no-textconv"} <= flags
    # A bare name could be one the configuration defines; %G runs the
    # configured signature program.
    literal = all("%" in f or f in {"oneline", "short", "medium", "full", "fuller", "reference", "email", "raw"} for f in formats)
    if not literal or any(re.search(r"%[-+ ]?G", f) for f in formats):
        return files, refused
    if subcommand in {"log", "show"} and not (helpers and (formats or "--oneline" in flags)):
        return files, refused
    if subcommand == "diff" and not (helpers and (flags & {"--cached", "--staged"} or separated and (
            len(revisions) == 2 or len(revisions) == 1 and ".." in revisions[0]))):
        return files, refused
    if subcommand == "blame" and not ("--no-textconv" in flags and separated and len(revisions) == 1 and files):
        return files, refused
    # `HEAD:path` names a committed file; a path rule applies to its path too.
    return [*files, *(part for r in revisions if not r.vars for part in r.split(":"))], []
