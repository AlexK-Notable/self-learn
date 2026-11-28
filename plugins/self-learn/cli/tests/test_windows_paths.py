"""Lane w6-paths: Windows paths in premises and in host matching.

- A premise path on Windows may be drive-rooted (``C:\\x``, ``C:/x``) or
  home-relative (``~\\x``, ``~/x``). Network (UNC), device (``\\\\?\\``,
  ``\\\\.\\``), drive-relative (``C:x``) and root-relative (``\\x``) paths
  are refused, and so is a component Windows would not open as the name
  typed: a reserved device name, an alternate data stream, a trailing dot
  or space, an 8.3 short name, a wildcard.
- The credential rules hold on Windows: every Linux name, split on both
  separators and compared case-insensitively, plus the Windows stores and
  system trees.
- A path from Linux (``/x``, or a ``~/`` path Windows cannot name) still
  loads on Windows and its probe is ``unavailable`` with cause ``platform``
  (S-178's rule): never run, never broken.
- A removed worktree whose recorded path differs in case files under its
  registered host; a junction at a host's own entry is refused at the gate
  every write passes.

The pure rules (``PureWindowsPath`` and ``ntpath``, no filesystem) run on
both platforms; the tests that touch the real filesystem run on Windows.
The Linux tests pin the unchanged Linux answers.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from self_learn import hosts, premise_sweep, premises

windows = pytest.mark.skipif(os.name != "nt", reason="native Windows path contract")
linux = pytest.mark.skipif(os.name == "nt", reason="Linux path contract")

# ------------------------------------------------------- pure: both platforms

_NATIVE_SHAPES = [
    ("C:\\Users\\me\\notes.txt", None),
    ("C:/Users/me/notes.txt", None),
    ("c:\\x\\y", None),
    ("~\\notes\\a.md", None),
    ("~/notes/a.md", None),
    ("C:\\Program Files\\Git\\cmd\\git.exe", None),
    ("C:\\x\\console", None),  # a control: not a device name
    ("\\\\server\\share\\x", "network (UNC) path"),
    ("//server/share/x", "network (UNC) path"),
    ("\\\\?\\C:\\x", "device path"),
    ("\\\\.\\COM1", "device path"),
    ("//./pipe/x", "device path"),
    ("C:foo\\bar", "drive-relative"),
    ("\\foo\\bar", "no drive letter"),
    ("/home/me/x", "no drive letter"),
    ("~user\\x", "must start with a drive"),
    ("relative\\x", "must start with a drive"),
    ("C:\\x\\..\\y", "'.' or '..' segments"),
    ("C:\\x\\\\y", "'.' or '..' segments"),
    ("C:\\", "'.' or '..' segments"),
    ("C:\\x\\CON", "reserved Windows device name"),
    ("C:\\x\\nul.txt", "reserved Windows device name"),
    ("C:\\x\\COM1.log", "reserved Windows device name"),
    ("C:\\x\\LPT¹", "reserved Windows device name"),
    ("C:\\x\\CONIN$", "reserved Windows device name"),
    ("C:\\x\\file.txt:secret", "alternate data stream"),
    ("C:\\x\\file.txt::$DATA", "alternate data stream"),
    ("C:\\x\\name.", "ends in a dot or a space"),
    ("C:\\x\\name ", "ends in a dot or a space"),
    ("C:\\PROGRA~1\\x", "8.3 short name"),
    ("~\\APPDAT~1\\x", "8.3 short name"),
    ("C:\\x\\a*b", "character Windows does not allow"),
    ("C:\\x\\a?b", "character Windows does not allow"),
    ('C:\\x\\a"b', "character Windows does not allow"),
]


@pytest.mark.parametrize("value, refused", _NATIVE_SHAPES)
def test_windows_native_path_rules(value, refused):
    problem = premises._windows_native_problem(value, "path")  # noqa: SLF001
    if refused is None:
        assert problem is None
    else:
        assert problem is not None and refused in problem, problem


_REFUSED_CREDENTIALS = [
    "C:\\Users\\me\\.ssh\\config",
    "c:/users/me/.SSH/config",
    "~\\.aws\\credentials",
    "~/.claude/.credentials.json",
    "C:\\Users\\me\\.claude\\.CREDENTIALS.JSON",
    "C:\\Users\\me\\AppData\\Roaming\\Microsoft\\Protect\\S-1-5-21\\key",
    "C:\\Users\\me\\AppData\\Local\\Microsoft\\Credentials\\ABC",
    "C:\\Users\\me\\AppData\\Local\\Microsoft\\Vault\\4BF4C442",
    "C:\\Users\\me\\AppData\\Roaming\\Microsoft\\Crypto\\RSA\\x",
    "C:\\Users\\me\\AppData\\Roaming\\Microsoft\\SystemCertificates\\My\\x",
    "C:\\Users\\me\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\Preferences",
    "C:\\Users\\me\\AppData\\Local\\Microsoft\\Edge\\User Data\\Local State",
    "C:\\Users\\me\\AppData\\Roaming\\Mozilla\\Firefox\\Profiles\\a.default\\prefs.js",
    "C:\\Users\\me\\AppData\\Roaming\\GitHub CLI\\hosts.yml",
    "C:\\Users\\me\\AppData\\Roaming\\Microsoft\\Windows\\PowerShell\\PSReadLine\\ConsoleHost_history.txt",
    "C:\\Windows\\System32\\config\\SAM",
    "c:\\windows\\SERVICEPROFILES\\NetworkService\\x",
    "C:\\ProgramData\\ssh\\sshd_config",
    "C:\\ProgramData\\Microsoft\\Wlansvc\\Profiles\\x.xml",
    "C:\\Users\\me\\NTUSER.DAT",
    "C:\\Users\\me\\ntuser.dat.LOG1",
    "C:\\pagefile.sys",
    "C:\\keys\\server.ppk",
    "C:\\x\\.ssh.\\config",
    "C:\\x\\.ssh \\config",
    "\\\\server\\share\\x",
    "\\\\?\\UNC\\server\\share\\x",
    "\\\\.\\pipe\\x",
    "\\\\?\\C:\\Users\\me\\.ssh\\id_rsa",
    "C:\\repo\\.git\\config",
    "/proc/self/environ",
    "/home/me/.ssh/config",
]


@pytest.mark.parametrize("path", _REFUSED_CREDENTIALS)
def test_windows_credential_locations_are_refused(path):
    assert premises._windows_credential_problem(path, reads_content=True) is not None  # noqa: SLF001


@pytest.mark.parametrize(
    "path",
    [
        "C:\\Users\\me\\notes\\plan.md",
        "~/.claude/settings.json",
        "~\\.claude\\settings.json",
        "C:\\Program Files\\Git\\cmd\\git.exe",
        "\\\\?\\C:\\Users\\me\\notes.md",
        "C:\\Windows\\System32\\drivers\\etc\\hosts",
        "/home/me/notes.md",
    ],
)
def test_windows_ordinary_locations_pass_the_credential_rules(path):
    assert premises._windows_credential_problem(path, reads_content=True) is None  # noqa: SLF001


def test_windows_git_directory_is_refused_only_for_content():
    path = "C:\\repo\\.git\\config"
    assert premises._windows_credential_problem(path, reads_content=False) is None  # noqa: SLF001
    assert premises._windows_credential_problem(path, reads_content=True) is not None  # noqa: SLF001


@pytest.mark.parametrize("name", sorted(premises._CREDENTIAL_COMPONENTS))  # noqa: SLF001
def test_windows_refuses_every_linux_credential_name(name):
    # Upper-cased and between backslashes: case- and separator-insensitive.
    path = f"C:\\Users\\me\\{name.upper()}\\x"
    assert premises._windows_credential_problem(path, reads_content=False) is not None  # noqa: SLF001


@pytest.mark.parametrize(
    "value, foreign",
    [
        ("/home/me/.config/x.conf", "names a file on Linux"),
        ("/etc/fstab", "names a file on Linux"),
        ("~/notes/a:b", "alternate data stream"),
        ("~/x/NUL", "reserved Windows device name"),
        ("~/x/name.", "ends in a dot or a space"),
        ("~/notes/plan.md", None),
        ("C:\\x\\y", None),
        ("C:/x/NUL", None),  # written on Windows: refused by the policy, not foreign
        ("~\\x\\a:b", None),  # a backslash: written on Windows, refused
        ("\\\\server\\share\\x", None),
        (None, None),
    ],
)
def test_windows_foreign_paths(value, foreign):
    reason = premises._windows_foreign_reason(value)  # noqa: SLF001
    if foreign is None:
        assert reason is None
    else:
        assert reason is not None and reason.startswith("unavailable on Windows: ")
        assert foreign in reason


@pytest.mark.parametrize(
    "value, structure, policy",
    [
        ("C:\\Users\\me\\notes.md", True, True),
        ("~\\notes.md", True, True),
        ("~/notes.md", True, True),
        # A record written on Linux loads, and its probe is never refused.
        ("/home/me/notes.md", True, True),
        ("~/notes/a:b", True, True),
        # Shape is structure; the component rules are policy.
        ("C:\\x\\NUL", True, False),
        ("~\\a:b", True, False),
        ("C:\\Users\\me\\.ssh\\config", True, False),
        ("/home/me/.ssh/config", True, False),
        ("\\\\server\\share\\x", False, False),
        ("C:foo", False, False),
        ("\\foo", False, False),
        ("relative\\x", False, False),
    ],
)
def test_windows_probe_path_structure_and_policy(value, structure, policy):
    def ok(with_policy: bool) -> bool:
        return premises._windows_probe_path_problem(  # noqa: SLF001
            value, "path", reads_content=True, policy=with_policy) is None

    assert (ok(False), ok(True)) == (structure, policy)


@pytest.mark.parametrize(
    "value, stored",
    [
        ("~\\a\\b.md", "~/a/b.md"),
        ("~/a\\b.md", "~/a/b.md"),
        ("~/a/b.md", "~/a/b.md"),
        ("c:/a/b.md", "C:\\a\\b.md"),
        ("C:\\a/b.md", "C:\\a\\b.md"),
        ("/home/me/x", "/home/me/x"),
        (42, 42),
    ],
)
def test_windows_stored_spelling(value, stored):
    assert premises._windows_spelling(value) == stored  # noqa: SLF001


def test_windows_respelling_keeps_every_other_field():
    premise = {"id": "p1", "claim": "c", "probe": {"kind": "file-match", "path": "~\\a",
                                                    "contains": "c:/x"}, "holds_if": "equals"}
    out = premises._windows_respelled(premise)  # noqa: SLF001
    assert out == {**premise, "probe": {"kind": "file-match", "path": "~/a", "contains": "c:/x"}}
    assert list(out["probe"]) == ["kind", "path", "contains"]
    assert premises._windows_respelled({"id": "p2", "probe": None}) == {"id": "p2", "probe": None}  # noqa: SLF001


@pytest.mark.parametrize(
    "point, target, covered",
    [
        ("C:\\Fence", "c:\\fence\\a.txt", True),
        ("C:\\fence", "C:\\FENCE", True),
        ("C:\\fence\\", "C:/fence/a", True),
        ("\\\\?\\C:\\fence", "C:\\fence\\a", True),
        ("C:\\", "C:\\a", True),
        ("C:\\fence", "C:\\fencexy\\a", False),
        ("C:\\fence", "D:\\fence\\a", False),
    ],
)
def test_windows_fence_covers(point, target, covered):
    assert premises._windows_covers(point, target) is covered  # noqa: SLF001


def test_windows_which_looks_only_in_drive_rooted_path_entries():
    usable, skipped = premises._windows_path_entries(  # noqa: SLF001
        'C:\\bin;.;relative;\\\\srv\\share\\bin;"C:\\Program Files\\x";;D:/tools')
    assert usable == ["C:\\bin", "C:\\Program Files\\x", "D:/tools"]
    assert skipped == ["\\\\srv\\share\\bin"]


@pytest.mark.parametrize(
    "parts, found",
    [
        (("C:\\", "Repo", ".Claude", "Worktrees", "w1"), [2]),
        (("C:\\", "repo", ".claude", "worktrees", "w1", "sub"), [2]),
        (("C:\\", "repo", ".claude", "worktrees"), []),
        (("C:\\", "a", ".claude", "worktrees", "b", ".CLAUDE", "WORKTREES", "c"), [5, 2]),
        (("C:\\", ".claude", "worktrees", "x"), [1]),
        (("C:\\", "repo", ".claude", "work", "x"), []),
    ],
)
def test_windows_worktree_segments_match_case_insensitively(parts, found):
    assert hosts._worktree_segments_at(parts) == found  # noqa: SLF001


# ------------------------------------------------------------ Linux controls


@linux
def test_linux_premise_paths_unchanged():
    refused = premises._path_problem("Users\\me\\x", "p", reads_content=True)  # noqa: SLF001
    assert refused == "p must be absolute or start with ~/ (got 'Users\\\\me\\\\x')"
    # Extension 1: a drive path is a premise from Windows, judged by its string.
    assert premises._path_problem("C:\\Users\\me\\x", "p", reads_content=True) is None  # noqa: SLF001
    assert premises._path_problem("/home/me/notes.md", "p", reads_content=True) is None  # noqa: SLF001
    assert premises._path_problem("~/notes.md", "p", reads_content=True) is None  # noqa: SLF001
    # Linux has no Windows credential names: a folder named "vault" stays probeable.
    assert premises.credential_path_problem("/home/me/vault/notes.md") is None
    assert premises._expand("~\\x", Path("/h")) == "~\\x"  # noqa: SLF001


@linux
def test_linux_removed_worktree_match_stays_case_sensitive(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    registry = hosts.Hosts(projects=[repo])
    gone = repo / ".claude" / "worktrees" / "gone"
    assert hosts._removed_worktree_host(registry, gone) == repo.resolve()  # noqa: SLF001
    assert hosts._removed_worktree_host(registry, repo / ".Claude" / "Worktrees" / "gone") is None  # noqa: SLF001


# ------------------------------------------------- real filesystem: Windows


def _junction(link: Path, target: Path) -> None:
    import _winapi  # type: ignore[import-not-found]

    _winapi.CreateJunction(str(target), str(link))


def _sha(value: str) -> str | None:
    return premises.value_sha(premises.normalize_value(value))


@pytest.fixture
def base(tmp_path):
    """The temporary folder by its long name: a runner's TEMP can be an
    8.3 alias (RUNNER~1), which the premise rules refuse by design."""
    return tmp_path.resolve()


def _probe(kind: str, path: str, **extra) -> dict:
    return {"kind": kind, "path": path, **extra}


@windows
def test_windows_device_rule_agrees_with_the_names_facade():
    from self_learn.primitives import _names_windows

    for name in ("CON", "con.txt", "NUL", "nul.tar.gz", "COM1", "LPT9", "COM¹", "CONIN$",
                 "conout$.log", "AUX", "PRN", "console", "COM0", "LPT10", "nul_", "CON .txt",
                 "notes.md", "x.", "a:b", "a*b"):
        try:
            _names_windows._check_component(name)  # noqa: SLF001
            facade_refuses = False
        except ValueError:
            facade_refuses = True
        assert (premises._windows_component_problem(name) is not None) is facade_refuses, name  # noqa: SLF001


@windows
def test_windows_premises_validate_and_store_native_spellings():
    def premise(path: str, pid: str = "p1") -> dict:
        return {"id": pid, "claim": "the file is there", "probe": _probe("path", path)}

    for path in ("C:\\Users\\me\\notes.md", "c:/Users/me/notes.md", "~\\notes.md",
                 "~/notes.md", "/home/me/notes.md"):
        premises.validate_premises([premise(path)])
        premises.validate_premises([premise(path)], policy=False)
    for path in ("\\\\server\\share\\x", "C:notes.md", "\\notes.md", "C:\\x\\NUL",
                 "C:\\x\\a.txt:s", "~\\.ssh\\config", "C:\\Users\\me\\AppData\\Local\\Microsoft\\Vault\\x"):
        with pytest.raises(premises.PremiseError):
            premises.validate_premises([premise(path)])
    stored = premises.normalize_premises([premise("~\\notes\\a.md", "p1"), premise("c:/x/y.md", "p2"),
                                          premise("/home/me/z.md", "p3")])
    assert [p["probe"]["path"] for p in stored] == ["~/notes/a.md", "C:\\x\\y.md", "/home/me/z.md"]


@windows
def test_windows_native_paths_are_probed(base):
    (base / "notes.txt").write_text("hello premise\n", encoding="utf-8")
    (base / "conf.json").write_text(json.dumps({"mode": "plain"}), encoding="utf-8")
    env = premises.ProbeEnv(home=base)
    native = str(base / "notes.txt")
    for path in (native, native.replace("\\", "/"), "~\\notes.txt", "~/notes.txt"):
        obs = premises.run_probe(_probe("path", path), env)
        assert (obs.state, obs.shown) == (premises.OBS_OK, "file"), (path, obs.reason)
    assert premises.run_probe(_probe("path", str(base / "gone.txt")), env).shown == premises.MISSING
    found = premises.run_probe(_probe("file-match", "~\\notes.txt", contains="premise"), env)
    assert (found.state, found.shown) == (premises.OBS_OK, premises.PRESENT)
    key = premises.run_probe(_probe("json-key", str(base / "conf.json"), key="mode"), env)
    assert (key.state, key.shown) == (premises.OBS_OK, '"plain"')


@windows
def test_windows_home_path_with_the_home_gone_is_unavailable(base):
    # A ~\ path with the home folder gone is unavailable, never "missing".
    gone_home = premises.ProbeEnv(home=base / "no-such-home")
    obs = premises.run_probe(_probe("path", "~\\notes.txt"), gone_home)
    assert obs.state == premises.OBS_UNAVAILABLE and "home directory does not exist" in obs.reason


@windows
def test_windows_foreign_paths_are_platform_unavailable_and_never_broken(base):
    env = premises.ProbeEnv(home=base)
    for path in ("/home/me/notes.md", "~/x/NUL", "~/notes/a:b"):
        premise = {"id": "p1", "claim": "x", "probe": _probe("path", path)}
        obs = premises.observe(premise, env)
        assert obs is not None
        assert (obs.state, obs.cause) == (premises.OBS_UNAVAILABLE, premises.CAUSE_PLATFORM), path
        assert obs.reason.startswith("unavailable on Windows: "), obs.reason
        sig = premise_sweep._premise_sig(premise)  # noqa: SLF001
        rows = [premise_sweep._row(f"2026-11-2{n}T00:00:00Z", "lrn-00000001", "p1", "probe",  # noqa: SLF001
                                   obs, sig=sig) for n in range(premise_sweep.BROKEN_PROBE_SWEEPS)]
        assert premise_sweep.broken_tail(premise, rows) is None


@windows
def test_windows_ssh_folder_reached_through_a_junction_is_refused(base):
    secret = base / ".ssh"
    secret.mkdir()
    (secret / "config").write_text("Host x\n", encoding="utf-8")
    _junction(base / "innocent", secret)
    env = premises.ProbeEnv(home=base)
    for probe in (_probe("path", str(base / "innocent" / "config")),
                  _probe("file-match", "~\\innocent\\config", contains="Host")):
        obs = premises.run_probe(probe, env)
        assert obs.state == premises.OBS_UNAVAILABLE
        assert "resolves to a refused location" in obs.reason, obs.reason


@windows
def test_windows_junction_is_reported_as_a_link(base):
    real = base / "real"
    real.mkdir()
    _junction(base / "linked", real)
    env = premises.ProbeEnv(home=base)
    assert premises.run_probe(_probe("path", str(real)), env).shown == "dir"
    link = base / "linked"
    obs = premises.run_probe(_probe("path", str(link)), env)
    assert obs.state == premises.OBS_OK, obs.reason
    assert obs.value_sha == _sha("symlink:" + os.readlink(link)), obs.shown


@windows
def test_windows_read_fence_covers_children_in_any_case(base):
    for folder in ("Fence", "other"):
        (base / folder).mkdir()
        (base / folder / "a.txt").write_text("x", encoding="utf-8")
    env = premises.ProbeEnv(home=base, denied_roots=(str(base / "Fence"),))
    for path in (str(base / "Fence" / "a.txt"), str(base / "fence" / "A.TXT"),
                 str(base / "FENCE" / "a.txt").replace("\\", "/")):
        obs = premises.run_probe(_probe("path", path), env)
        assert obs.state == premises.OBS_UNAVAILABLE and "may not read" in obs.reason, (path, obs)
    assert premises.run_probe(_probe("path", str(base / "other" / "a.txt")), env).shown == "file"


@windows
def test_windows_which_never_answers_from_the_current_folder(base, monkeypatch):
    cwd, bin_dir = base / "cwd", base / "bin"
    cwd.mkdir()
    bin_dir.mkdir()
    (cwd / "tool.exe").write_bytes(b"")
    monkeypatch.chdir(cwd)
    probe = {"kind": "which", "name": "tool"}
    for path_env in (str(bin_dir), f".;{bin_dir}", f"cwd;{bin_dir}"):
        obs = premises.run_probe(probe, premises.ProbeEnv(home=base, path_env=path_env))
        assert obs.shown == premises.NOT_FOUND, (path_env, obs)
    (bin_dir / "tool.exe").write_bytes(b"")
    obs = premises.run_probe(probe, premises.ProbeEnv(home=base, path_env=f".;{bin_dir}"))
    # Windows matches PATHEXT case-insensitively, so the answer carries its spelling.
    exts = [e for e in os.environ.get("PATHEXT", ".EXE").split(";") if e]
    assert obs.value_sha in {_sha(str(bin_dir / ("tool" + e))) for e in exts}, obs


@windows
def test_windows_link_at_a_skills_root_is_refused_where_writes_resolve_it(base):
    from self_learn import skill_writer

    home = base / "ledger"
    home.mkdir()
    real = base / "skills"
    real.mkdir()
    link = base / "skills-link"
    _junction(link, real)
    assert hosts.host_path_problem(home, real, "skills-root", mode="plain", check_marker=False) is None
    problem = hosts.host_path_problem(home, link, "skills-root", mode="plain", check_marker=False)
    assert problem is not None and "junction or symbolic link" in problem
    with pytest.raises(hosts.HostsError, match="junction or symbolic link"):
        hosts.validate_host_path(home, link, "skills-root", mode="git")
    hosts.save_hosts(home, hosts.Hosts(skills_root=link))
    with pytest.raises(skill_writer._Refused, match="junction or symbolic link"):  # noqa: SLF001
        skill_writer._skills_root(home)  # noqa: SLF001


@windows
def test_windows_removed_worktree_in_another_case_files_under_its_host(base):
    home = base / "ledger"
    home.mkdir()
    repo = base / "Repo"
    repo.mkdir()
    hosts.save_hosts(home, hosts.Hosts(projects=[repo]))
    gone = base / "repo" / ".Claude" / "Worktrees" / "gone" / "sub"
    spelled = str(gone)
    for path in (spelled, spelled.replace("\\", "/"), spelled[0].lower() + spelled[1:]):
        assert hosts.capture_host_path(home, path) == repo.resolve(), path
    elsewhere = base / "other" / ".Claude" / "Worktrees" / "gone"
    assert hosts.capture_host_path(home, elsewhere) == elsewhere


# ===================================================== extension 1 (both ways)
#
# A premise a Windows machine wrote (a drive path) loads on Linux and its
# probe answers "unavailable on Linux" with cause `platform`; the doctor row
# counts it; it is never broken. Every other path gets the verdict and the
# message it got before.

from pathlib import PurePosixPath as _PurePosixPath  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from self_learn import attention_packet, skill_registration  # noqa: E402
from self_learn import verbs  # noqa: E402
from self_learn.overseer import conversation  # noqa: E402
from self_learn.overseer import run as overseer_run  # noqa: E402
from self_learn.records import Record  # noqa: E402
from support import make_behavior  # noqa: E402


def _old_credential_path_problem(path, *, reads_content=True):
    """`premises.credential_path_problem` as it was at `6ab17661` (Linux)."""
    if not isinstance(path, str) or not path:
        return "the path is empty"
    if path.startswith("/"):
        for root in premises._DENIED_ROOTS:  # noqa: SLF001
            if path == root or path.startswith(root + "/"):
                return f"paths under {root} are never probed"
    for part in _PurePosixPath(path).parts:
        low = part.lower()
        if low in ("/", "~"):
            continue
        if low in premises._CREDENTIAL_COMPONENTS:  # noqa: SLF001
            return f"{part!r} names a credential or key location"
        if low.startswith(premises._CREDENTIAL_PREFIXES) or low.endswith(premises._CREDENTIAL_SUFFIXES):  # noqa: SLF001
            return f"{part!r} looks like a credential or key file"
        for word in premises._CREDENTIAL_WORDS:  # noqa: SLF001
            if word in low:
                return f"{part!r} contains {word!r}, which marks a credential"
        if reads_content and low == ".git":
            return "a file inside a .git directory may hold a credential (a remote URL)"
    return None


def _old_path_problem(value, what, *, reads_content, policy=True):
    """`premises._path_problem` as it was at `6ab17661` (Linux), verbatim."""
    if not isinstance(value, str) or not value:
        return f"{what} must be a non-empty path"
    if len(value) > premises._PATH_LIMIT:  # noqa: SLF001
        return f"{what} is longer than {premises._PATH_LIMIT} characters"  # noqa: SLF001
    if not value.isprintable():
        return f"{what} must be printable, with no newline or control character"
    if value.startswith("/"):
        rest = value[1:]
    elif value.startswith("~/"):
        rest = value[2:]
    else:
        return f"{what} must be absolute or start with ~/ (got {value!r})"
    segments = rest.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        return f"{what} may not hold empty, '.' or '..' segments (got {value!r})"
    if not policy:
        return None
    problem = _old_credential_path_problem(value, reads_content=reads_content)
    if problem is not None:
        return f"{what} is refused: {problem}"
    if premises.scan.scan(value):
        return f"{what} looks like it holds a secret (the secret scan matched it)"
    return None


def _path_corpus() -> list[object]:
    token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    prefixes = ["/", "~/", "", "~", "~user/", "./", "../", "C:\\", "c:/", "C:", "Z:/",
                "\\\\srv\\share\\", "//srv/share/", "\\", "~\\", "/C:/", "1:\\"]
    bodies = ["x", "a/b", "a//b", "a/./b", "a/../b", "a\\b", ".ssh/config", "notes/plan.md",
              "repo/.git/config", "proc", "proc/self/environ", "token.env", "a b/c", "x/",
              "Users/me/.SSH/config", "x/NUL", "x/a:b", "x/name.", "PROGRA~1/x", token,
              "x\ny", "x\tz", "é/ü", "", "a" * 600, ".zsh_history", "AppData/Roaming/Microsoft/Protect/k"]
    corpus: list[object] = [prefix + body for prefix in prefixes for body in bodies]
    corpus += [None, 3, ["x"], "", "/", "~", "~/", "/proc", "/dev/null", "/root", "/run/user/1000"]
    return corpus


@linux
def test_linux_every_path_keeps_its_verdict_and_message_except_the_drive_shape():
    changed = 0
    for value in _path_corpus():
        for reads_content in (True, False):
            for policy in (True, False):
                old = _old_path_problem(value, "p", reads_content=reads_content, policy=policy)
                new = premises._path_problem(value, "p", reads_content=reads_content, policy=policy)  # noqa: SLF001
                drive = isinstance(value, str) and premises._WINDOWS_DRIVE_RE.match(value)  # noqa: SLF001
                if drive and old is not None and old.startswith("p must be absolute"):
                    changed += 1
                    continue
                assert new == old, (value, reads_content, policy)
    assert changed > 0  # a control: the drive shape is in the corpus and is new


@pytest.mark.parametrize("value", [
    "C:\\Users\\me\\notes.md", "c:/Users/me/notes.md", "C:\\x\\NUL", "C:\\x\\a.txt:s",
    "C:\\Users\\me\\.ssh\\config", "C:\\Windows\\System32\\config\\SAM", "C:\\x\\..\\y",
    "C:\\", "C:\\PROGRA~1\\x", "C:\\repo\\.git\\config", "C:\\keys\\a.ppk",
])
def test_both_platforms_agree_on_a_drive_path(value):
    for reads_content in (True, False):
        for policy in (True, False):
            linux_view = premises._drive_path_problem(  # noqa: SLF001
                value, "p", reads_content=reads_content, policy=policy)
            windows_view = premises._windows_probe_path_problem(  # noqa: SLF001
                value, "p", reads_content=reads_content, policy=policy)
            assert linux_view == windows_view, (value, reads_content, policy)


@linux
def test_linux_drive_paths_follow_the_policy_by_the_string_alone():
    def premise(path):
        return [{"id": "p1", "claim": "c", "probe": {"kind": "path", "path": path}}]

    premises.validate_premises(premise("C:\\Users\\me\\notes.md"))
    premises.validate_premises(premise("c:/Users/me/notes.md"))
    for refused in ("C:\\Users\\me\\.ssh\\config", "C:\\x\\NUL", "C:\\x\\a.txt:s",
                    "C:\\Users\\me\\AppData\\Local\\Microsoft\\Vault\\x"):
        premises.validate_premises(premise(refused), policy=False)  # it loads
        with pytest.raises(premises.PremiseError):
            premises.validate_premises(premise(refused))
    for malformed in ("\\\\srv\\share\\x", "C:foo", "C:\\x\\\\y"):
        with pytest.raises(premises.PremiseError):
            premises.validate_premises(premise(malformed), policy=False)


_DRIVE_PROBES = [
    {"kind": "path", "path": "C:\\Users\\me\\notes.md"},
    {"kind": "file-match", "path": "C:\\Users\\me\\notes.md", "contains": "x"},
    {"kind": "json-key", "path": "C:/Users/me/a.json", "key": "mode"},
    {"kind": "yaml-key", "path": "C:\\a.yaml", "key": "mode"},
    {"kind": "toml-key", "path": "C:\\a.toml", "key": "mode"},
    {"kind": "git-file", "repo": "C:\\repo", "path": "README.md", "contains": "x"},
]


@linux
@pytest.mark.parametrize("probe", _DRIVE_PROBES, ids=lambda p: p["kind"])
def test_linux_drive_probe_is_platform_unavailable_and_touches_nothing(probe, tmp_path, monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("a drive path reached the filesystem")

    calls: list = []
    env = premises.ProbeEnv(home=tmp_path, runner=lambda argv, e, t: calls.append(argv))
    premise = {"id": "p1", "claim": "c", "probe": probe}
    with monkeypatch.context() as patch:  # undone before any fixture's teardown
        for owner, name in ((premises.os.path, "realpath"), (premises.os.path, "isdir"),
                            (premises.os, "lstat"), (premises.os, "open"), (premises.os, "stat"),
                            (premises.os.path, "expanduser"), (premises.fsops, "open_regular"),
                            (premises.shutil, "which"), (premises, "_expand")):
            patch.setattr(owner, name, refuse)
        obs = premises.observe(premise, env)
    assert obs is not None
    assert (obs.state, obs.cause) == (premises.OBS_UNAVAILABLE, premises.CAUSE_PLATFORM)
    assert obs.reason.startswith("unavailable on Linux: "), obs.reason
    assert calls == []


@pytest.mark.parametrize(
    "probe, windows, label",
    [
        ({"kind": "path", "path": "C:\\x"}, False, "a path on Windows"),
        ({"kind": "git-file", "repo": "c:/repo", "path": "a", "contains": "x"}, False, "a path on Windows"),
        ({"kind": "path", "path": "/home/me/x"}, False, None),
        ({"kind": "systemd-show", "scope": "user", "unit": "x.service", "property": "A"}, False, None),
        ({"kind": "path", "path": "/home/me/x"}, True, "a path on Linux"),
        ({"kind": "systemd-show", "scope": "user", "unit": "x.service", "property": "A"}, True, "systemd-show"),
        ({"kind": "git-file", "repo": "/repo", "path": "a", "contains": "x"}, True, "git-file"),
        ({"kind": "path", "path": "C:\\x"}, True, None),
        ({"kind": "path", "path": "~/x"}, True, None),
        ({"kind": "path", "path": "~/x"}, False, None),
        (None, True, None),
        (None, False, None),
    ],
)
def test_platform_label(probe, windows, label):
    assert premises.platform_label(probe, windows=windows) == label


def _platform_rows_for(paths: list[str]):
    premises_list = [{"id": f"p{i}", "claim": "c", "probe": {"kind": "path", "path": path}}
                     for i, path in enumerate(paths, start=1)]
    record = SimpleNamespace(id="lrn-00000001", premises=premises_list)
    return premise_sweep._platform_rows([(None, record)])  # noqa: SLF001


@linux
def test_linux_doctor_counts_windows_paths_and_never_calls_them_broken(tmp_path):
    assert _platform_rows_for(["/home/me/a.md", "~/b.md"]) == []
    shown = _platform_rows_for(["C:\\Users\\me\\a.md", "/home/me/b.md", "c:/x/y.md"])
    assert [(r.verdict, r.name) for r in shown] == [("INFO", "platform-unavailable")]
    assert shown[0].detail == ("2 probe(s) cannot run on Linux (a path on Windows); "
                               "they are never counted as broken")
    premise = {"id": "p1", "claim": "c", "probe": {"kind": "path", "path": "C:\\x\\a.md"}}
    obs = premises.observe(premise, premises.ProbeEnv(home=tmp_path))
    sig = premise_sweep._premise_sig(premise)  # noqa: SLF001
    rows = [premise_sweep._row(f"2026-11-2{n}T00:00:00Z", "lrn-00000001", "p1", "probe",  # noqa: SLF001
                               obs, sig=sig) for n in range(premise_sweep.BROKEN_PROBE_SWEEPS)]
    assert premise_sweep.broken_tail(premise, rows) is None
    # A control: the same rows without the platform cause are broken.
    plain = [{**row, "cause": ""} for row in rows]
    assert premise_sweep.broken_tail(premise, plain) is not None


@windows
def test_windows_doctor_counts_linux_paths_beside_the_platform_kinds():
    shown = _platform_rows_for(["/home/me/a.md", "C:\\x\\b.md"])
    assert shown[0].detail == ("1 probe(s) cannot run on Windows (a path on Linux); "
                               "they are never counted as broken")


# ---------------------------------------------------- the record round trip
#
# Each platform pins the premises block it writes; each reads the other's.

_LINUX_BLOCK = """premises:
  - id: p1
    claim: the notes file is there
    probe:
      kind: path
      path: /home/me/notes.md
  - id: p2
    claim: the settings name the plain mode
    probe:
      kind: file-match
      path: ~/settings.txt
      contains: plain
    holds_if: equals
    match: present
"""
_WINDOWS_BLOCK = _LINUX_BLOCK.replace("/home/me/notes.md", "C:\\Users\\me\\notes.md")


def _typed_premises() -> list[dict]:
    notes = "c:/Users/me/notes.md" if os.name == "nt" else "/home/me/notes.md"
    settings = "~\\settings.txt" if os.name == "nt" else "~/settings.txt"
    return [
        {"id": "p1", "claim": "the notes file is there", "probe": {"kind": "path", "path": notes}},
        {"id": "p2", "claim": "the settings name the plain mode",
         "probe": {"kind": "file-match", "path": settings, "contains": "plain"},
         "holds_if": "equals", "match": "present"},
    ]


def _block_of(text: str) -> str:
    start = text.index("premises:\n")
    return text[start:text.index("---", start)]


def _written_text() -> str:
    record = make_behavior(record_id="lrn-0000000a")
    record.set_premises(_typed_premises())
    return record.to_text()


def test_round_trip_this_platform_writes_its_pinned_block():
    expected = _WINDOWS_BLOCK if os.name == "nt" else _LINUX_BLOCK
    assert _block_of(_written_text()) == expected


def test_round_trip_this_platform_reads_the_other_platforms_record(tmp_path):
    other = _LINUX_BLOCK if os.name == "nt" else _WINDOWS_BLOCK
    # The other system's block, put into a record this system wrote with an
    # empty list (independent of this system's own spelling rules).
    record = make_behavior(record_id="lrn-0000000a")
    record.set_premises([])
    text = record.to_text()
    assert "premises: []\n" in text  # a control: the line being swapped is there
    loaded = Record.from_text(text.replace("premises: []\n", other))
    assert loaded.premises is not None
    (base := tmp_path.resolve()).joinpath("settings.txt").write_text("mode plain\n", encoding="utf-8")
    env = premises.ProbeEnv(home=base)
    foreign, portable = (premises.observe(p, env) for p in loaded.premises)
    assert foreign is not None and portable is not None
    assert (foreign.state, foreign.cause) == (premises.OBS_UNAVAILABLE, premises.CAUSE_PLATFORM)
    system = "Windows" if os.name == "nt" else "Linux"
    assert foreign.reason.startswith(f"unavailable on {system}: "), foreign.reason
    # The home-relative premise is portable: it runs against this machine's home.
    assert (portable.state, portable.shown, portable.claim) == (
        premises.OBS_OK, premises.PRESENT, premises.CLAIM_HOLDS)
    shown = premise_sweep._platform_rows([(None, loaded)])  # noqa: SLF001
    assert [r.name for r in shown] == ["platform-unavailable"]
    assert shown[0].detail.startswith(f"1 probe(s) cannot run on {system} (a path on ")


# ================================= extension 2: other Windows-path hazards


_REGISTER_TEXT = "Register {path} as a plain host? Yes registers it in plain mode."


@pytest.mark.parametrize(
    "path, ok",
    [
        ("C:\\Users\\me\\repo", True),
        ("C:/Users/me/repo", True),
        ("/home/me/repo", False),
        ("\\\\srv\\share\\repo", False),
        ("C:repo", False),
        ("C:\\x\\NUL", False),
        (" C:\\x", False),
        ("~\\repo", False),
        (3, False),
    ],
)
def test_windows_register_path_rule(path, ok):
    text = _REGISTER_TEXT.format(path=path)
    register, problem = conversation._normalize_register_windows(  # noqa: SLF001
        path, "plain", "project", "add", text)
    if ok:
        assert problem is None and register == {"kind": "project", "path": path, "mode": "plain"}
    else:
        assert (register, problem) == (None, "register.path must be one absolute path")


def test_windows_register_keeps_the_other_rules():
    path = "C:\\Users\\me\\repo"
    text = _REGISTER_TEXT.format(path=path)
    norm = conversation._normalize_register_windows  # noqa: SLF001
    assert norm(path, "loud", "project", "add", text)[1].startswith("register.mode must be one of")
    assert norm(path, "plain", "planet", "add", text)[1].startswith("register.kind must be one of")
    assert norm(path, "plain", "project", "add", "Register it?")[1] == (
        "the ask's text must name register.path exactly and its mode")
    assert norm(path, "plain", "project", "set-mode", text)[0]["action"] == "set-mode"


def _plan_with(cwd) -> dict:
    return {
        "summary": "Add a drop-in.",
        "cwd": cwd,
        "checks": [{"say": "check", "command": "true"}],
        "steps": [{"say": "step", "command": "true", "sudo": False}],
        "files": [],
    }


def test_windows_plan_cwd_rule():
    plan, problem, refile = overseer_run._plan_problem_windows(_plan_with("C:\\work\\repo"))  # noqa: SLF001
    assert (problem, refile) == (None, None) and plan is not None
    assert plan["cwd"] == "C:\\work\\repo"
    assert list(plan) == ["summary", "cwd", "checks", "steps", "files", "sudo"]
    for bad in ("/home/me/repo", "\\\\srv\\s\\x", "C:x", 4):
        assert overseer_run._plan_problem_windows(_plan_with(bad))[1] == (  # noqa: SLF001
            "plan.cwd must be one absolute path, or null")
    # The other rules still apply to a plan with a Windows cwd.
    no_steps = {**_plan_with("C:\\work"), "steps": []}
    assert overseer_run._plan_problem_windows(no_steps)[1] == "a plan needs at least one step"  # noqa: SLF001


def _look_at_ask(look_at) -> tuple[dict, dict]:
    item = {"id": "q1", "kind": "ask", "cases": ["case-12345678"], "text": "Look?",
            "why": "w", "needs": "user", "because": "foreign-history",
            "options": [{"id": "opt-a", "label": "A", "effect": "other"},
                        {"id": "opt-b", "label": "B", "effect": "other"}],
            "recommend": {"option": "opt-a", "reasoning": "r"},
            "statements": ["stmt-00000001"], "look_at": look_at}
    row = {k: item[k] for k in ("id", "kind", "cases", "text", "why")}
    return item, row


def _r2(item, row, fn):
    return fn(item, row, known_statements={"stmt-00000001"}, look_at_home=None,
              now="2026-11-28T00:00:00Z", notes=[], label="q1")


def test_windows_look_at_rule():
    item, row = _look_at_ask(["C:\\work\\repo\\notes.md", "c:/work/b.md"])
    result, problem = _r2(item, row, overseer_run._r2_ask_windows)  # noqa: SLF001
    assert problem is None and result is not None, problem
    assert result["look_at"] == ["C:\\work\\repo\\notes.md", "c:/work/b.md"]
    keys = list(result)
    assert keys.index("look_at") == keys.index("statements") - 1
    for bad in (["/home/me/x"], ["\\\\srv\\s\\x"], "C:\\x", [3], ["~\\x"]):
        item, row = _look_at_ask(bad)
        assert _r2(item, row, overseer_run._r2_ask_windows) == (  # noqa: SLF001
            None, "look_at must be a list of absolute paths")
    item, row = _look_at_ask(["C:\\work\\ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"])
    result, problem = _r2(item, row, overseer_run._r2_ask_windows)  # noqa: SLF001
    assert result is None and problem is not None and problem.startswith("look_at matched the secret scan")


@pytest.mark.parametrize(
    "root, path, under",
    [
        ("C:\\Repo", "c:\\repo\\a", True),
        ("C:\\repo\\", "C:/REPO/a/b", True),
        ("\\\\?\\C:\\repo", "C:\\repo\\a", True),
        ("C:\\repo", "C:\\repo", False),
        ("C:\\repo", "c:\\REPO\\", False),
        ("C:\\repo", "C:\\repo2\\a", False),
        ("C:\\repo\\a", "C:\\repo", False),
    ],
)
def test_windows_strictly_under(root, path, under):
    assert hosts.windows_strictly_under(root, path) is under


@linux
def test_linux_overseer_and_ancestry_paths_unchanged(tmp_path):
    path = "C:\\Users\\me\\repo"
    text = _REGISTER_TEXT.format(path=path)
    assert conversation.normalize_register({"path": path, "mode": "plain"}, text) == (
        None, "register.path must be one absolute path")
    good = "/home/me/repo"
    assert conversation.normalize_register({"path": good, "mode": "plain"},
                                           _REGISTER_TEXT.format(path=good))[1] is None
    assert overseer_run._plan_problem(_plan_with("C:\\work"))[1] == (  # noqa: SLF001
        "plan.cwd must be one absolute path, or null")
    item, row = _look_at_ask(["C:\\work\\a.md"])
    assert _r2(item, row, overseer_run._r2_ask) == (None, "look_at must be a list of absolute paths")  # noqa: SLF001
    kept, dropped = attention_packet.filter_look_at(tmp_path / "h", ["C:\\work\\a.md"])
    assert (kept, dropped) == ([], ["C:\\work\\a.md: not an absolute path"])
    parent = tmp_path / "Parent"
    registry = hosts.Hosts(projects=[parent])
    assert hosts.ancestors_of(registry, tmp_path / "parent" / "child") == []
    assert hosts.ancestors_of(registry, parent / "child") == [parent.resolve()]


@windows
def test_windows_overseer_takes_drive_paths_through_its_entry_points(base):
    path = "C:\\Users\\me\\repo"
    register, problem = conversation.normalize_register(
        {"path": path, "mode": "plain"}, _REGISTER_TEXT.format(path=path))
    assert problem is None and register == {"kind": "project", "path": path, "mode": "plain"}
    plan, problem, _refile = overseer_run._plan_problem(_plan_with("C:\\work"))  # noqa: SLF001
    assert problem is None and plan is not None and plan["cwd"] == "C:\\work"
    assert overseer_run._plan_problem(_plan_with("/home/me"))[1] == (  # noqa: SLF001
        "plan.cwd must be one absolute path, or null")
    item, row = _look_at_ask(["C:\\work\\a.md"])
    result, problem = _r2(item, row, overseer_run._r2_ask)  # noqa: SLF001
    assert problem is None and result is not None and result["look_at"] == ["C:\\work\\a.md"]


@windows
def test_windows_look_at_filter_reads_drive_paths(base, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(base / "cache"))
    notes = base / "proj" / "notes"
    notes.mkdir(parents=True)
    (notes / "a.md").write_text("x", encoding="utf-8")
    secret = base / "proj" / ".ssh"
    secret.mkdir()
    (secret / "config").write_text("x", encoding="utf-8")
    good = str(notes / "a.md")
    # The profile by its long name: the runner's is configured as an 8.3 alias.
    profile = os.path.realpath(Path.home())
    kept, dropped = attention_packet.filter_look_at(base / "ledger", [
        good, good.replace("\\", "/"), "/etc/passwd", "C:\\", profile,
        str(secret / "config"), str(base / "gone.md"), "C:\\Windows",
    ])
    assert kept == [good, good], dropped
    assert dropped == [
        "/etc/passwd: not an absolute path",
        "C:\\: not an absolute path",
        f"{profile}: the whole of / or $HOME",
        f"{secret / 'config'}: under a secret path",
        f"{base / 'gone.md'}: does not exist",
        "C:\\Windows: too shallow (at least two components deep)",
    ]


@windows
def test_windows_skill_registration_reads_a_backslash_path(base, monkeypatch):
    home = base / "ledger"
    home.mkdir()
    root = base / "skills"
    root.mkdir()
    (root / hosts.MARKER_FILENAME).write_text("x\n", encoding="utf-8")
    hosts.save_hosts(home, hosts.Hosts(skills_root=root, skills_root_mode="plain"))
    loose = base / "loose" / "my-skill"
    loose.mkdir(parents=True)
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(base / "claude"))
    monkeypatch.chdir(base)
    # A relative path with only backslashes: read as a name before, it was
    # looked for under the Claude skills folder and not found.
    got_root, got = skill_registration._resolve(home, "loose\\my-skill")  # noqa: SLF001
    assert (got_root, got) == (root.resolve(), loose)
    assert skill_registration._resolve(home, str(loose))[1] == loose  # absolute: a control  # noqa: SLF001
    with pytest.raises(skill_registration.RegistrationError, match="does not exist"):
        skill_registration._resolve(home, "loose\\nope")  # noqa: SLF001


@windows
def test_windows_ancestry_compares_names_case_insensitively(base):
    # Below a folder that does not exist, resolve() keeps each name as typed.
    parent = base / "Gone" / "Parent"
    registry = hosts.Hosts(projects=[parent])
    assert hosts.ancestors_of(registry, base / "gone" / "PARENT" / "child") == [parent.resolve()]
    assert hosts.ancestors_of(registry, base / "gone" / "parent") == []


@windows
def test_windows_descendant_check_compares_names_case_insensitively(base):
    registry = hosts.Hosts(projects=[base / "Gone" / "Parent"])
    home = base / "ledger"
    home.mkdir()
    hosts.save_hosts(home, registry)
    spec = SimpleNamespace(scope_kind="project", pointer_surface=base / "gone" / "CLAUDE.md")
    assert verbs._pointer_names_base(home, spec) is True  # noqa: SLF001
    elsewhere = SimpleNamespace(scope_kind="project", pointer_surface=base / "other" / "CLAUDE.md")
    assert verbs._pointer_names_base(home, elsewhere) is False  # noqa: SLF001


def _seed_routed(ledger: Path, rid: str, probe: dict) -> dict:
    resolved = ledger / "skills" / "s" / "resolved"
    resolved.mkdir(parents=True, exist_ok=True)
    record = make_behavior(scope="skill:s", record_id=rid)
    record.set_routing({"routed_at": "2026-09-22T06:24:50Z", "destination": "skill-md", "by": "human"})
    record.set_status("routed")
    record.set_premises([{"id": "p1", "claim": "the file is there", "probe": probe}])
    record.write(resolved / f"{rid}.md")
    return (Record.from_path(resolved / f"{rid}.md").premises or [])[0]


@linux
def test_linux_doctor_rows_count_a_windows_premise_and_break_only_the_other(tmp_path, monkeypatch):
    from support import commit_all, make_env

    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    windows_premise = _seed_routed(env.ledger, "lrn-0000d001", {"kind": "path", "path": "C:\\x\\a.md"})
    linux_premise = _seed_routed(env.ledger, "lrn-0000d002", {"kind": "path", "path": "/x/a.md"})
    commit_all(env.ledger, "seed two lessons")
    obs = premises.observe(windows_premise, premises.ProbeEnv(home=tmp_path))
    assert obs is not None and obs.cause == premises.CAUSE_PLATFORM
    history = {}
    for rid, premise, cause in (("lrn-0000d001", windows_premise, obs.cause),
                                ("lrn-0000d002", linux_premise, "")):
        sig = premise_sweep._premise_sig(premise)  # noqa: SLF001
        history[(rid, "p1")] = [
            {**premise_sweep._row(f"2026-11-2{n}T00:00:00Z", rid, "p1", "probe", obs, sig=sig),  # noqa: SLF001
             "record": rid, "cause": cause}
            for n in range(premise_sweep.BROKEN_PROBE_SWEEPS)
        ]
    cache = premise_sweep.default_cache_dir(env.ledger)
    cache.mkdir(parents=True, exist_ok=True)
    premise_sweep._store_history(cache, history)  # noqa: SLF001
    found = {r.name: r for r in premise_sweep.doctor_rows(env.ledger)}
    assert found["platform-unavailable"].detail.startswith("1 probe(s) cannot run on Linux (a path on Windows)")
    assert "lrn-0000d002/p1" in found["broken-probes"].detail
    assert "lrn-0000d001" not in found["broken-probes"].detail


@linux
def test_linux_skill_argument_with_a_backslash_is_still_a_name(tmp_path, monkeypatch):
    home = tmp_path / "ledger"
    home.mkdir()
    root = tmp_path / "skills"
    root.mkdir()
    (root / hosts.MARKER_FILENAME).write_text("x\n", encoding="utf-8")
    hosts.save_hosts(home, hosts.Hosts(skills_root=root, skills_root_mode="plain"))
    (tmp_path / "lo\\ose").mkdir()  # a folder whose Linux name holds a backslash
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(tmp_path / "claude"))
    with pytest.raises(skill_registration.RegistrationError, match="does not exist"):
        skill_registration._resolve(home, "lo\\ose")  # noqa: SLF001
    assert skill_registration._resolve(home, "./lo\\ose")[1] == (tmp_path / "lo\\ose")  # control  # noqa: SLF001


@linux
def test_linux_descendant_check_stays_case_sensitive(tmp_path):
    home = tmp_path / "ledger"
    home.mkdir()
    hosts.save_hosts(home, hosts.Hosts(projects=[tmp_path / "Gone" / "Parent"]))
    differently_cased = SimpleNamespace(scope_kind="project", pointer_surface=tmp_path / "gone" / "CLAUDE.md")
    assert verbs._pointer_names_base(home, differently_cased) is False  # noqa: SLF001
    same = SimpleNamespace(scope_kind="project", pointer_surface=tmp_path / "Gone" / "CLAUDE.md")
    assert verbs._pointer_names_base(home, same) is True  # control  # noqa: SLF001
