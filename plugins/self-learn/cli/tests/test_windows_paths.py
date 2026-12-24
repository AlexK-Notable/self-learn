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
    # Fix round 1 (MAJOR 4): a stream suffix opens the file it is on, and
    # the system trees are compared on canonical names too.
    "C:\\Users\\me\\server.key::$DATA",
    "C:\\Users\\me\\.env::$DATA",
    "C:\\Users\\me\\.ssh::$INDEX_ALLOCATION\\config",
    "C:\\Users\\me\\.ssh:alt\\config",
    "C:\\Windows\\System32\\config.\\SAM",
    "C:\\Windows\\ServiceProfiles \\LocalService\\x",
    "C:\\Windows.\\System32\\config\\SAM",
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
        # Fix round 1 (MINOR 3): Windows writes ~/a/b, so ~/a\b came from Linux.
        ("~/a\\b", "a backslash after ~/ is part of a Linux name"),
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
        # A record written on Linux loads; a / path is judged by Linux's
        # rules at write (fix round 1, MAJOR 3): a "vault" folder is fine there.
        ("/home/me/notes.md", True, True),
        ("/home/me/vault/notes.md", True, True),
        ("/home/me/src/crypto/hash.py", True, True),
        # Every native spelling, ~/ included, goes through the component
        # rules at write (fix round 1, MAJOR 4); it still loads.
        ("~/notes/a:b", True, False),
        ("~/x/NUL", True, False),
        ("~/x/name.", True, False),
        ("~/PROGRA~1/x", True, False),
        ("~/x/a*b", True, False),
        ("~/server.key::$DATA", True, False),
        ("~/.ssh::$INDEX_ALLOCATION/config", True, False),
        ("~/a\\b", True, False),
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
    # Only the entry itself is inspected: a host inside a linked folder is
    # its own real folder (fix round 1, NIT 1).
    (real / "child").mkdir()
    assert hosts.host_path_problem(home, link / "child", "skills-root", mode="plain",
                                   check_marker=False) is None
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
from support import init_repo, make_behavior  # noqa: E402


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
                "\\\\srv\\share\\", "//srv/share/", "\\", "~\\", "/C:/", "1:\\", "Ä:/",
                "\\\\?\\C:\\"]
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
                    assert new is None or not new.startswith("p must be absolute"), value
                    if new != old:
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
        ({"kind": "git-file", "repo": "/repo", "path": "a", "contains": "x"}, True, "a path on Linux"),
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


def test_windows_plan_cwd_rule(monkeypatch):
    monkeypatch.setattr(overseer_run, "os", SimpleNamespace(name="nt"))
    plan, problem, refile = overseer_run._plan_problem(_plan_with("C:\\work\\repo"))  # noqa: SLF001
    assert (problem, refile) == (None, None) and plan is not None
    assert plan["cwd"] == "C:\\work\\repo"
    assert list(plan) == ["summary", "cwd", "checks", "steps", "files", "sudo"]
    for bad in ("/home/me/repo", "\\\\srv\\s\\x", "C:x", 4):
        assert overseer_run._plan_problem(_plan_with(bad))[1] == (  # noqa: SLF001
            "plan.cwd must be one absolute path, or null")
    # The other rules still apply to a plan with a Windows cwd.
    no_steps = {**_plan_with("C:\\work"), "steps": []}
    assert overseer_run._plan_problem(no_steps)[1] == "a plan needs at least one step"  # noqa: SLF001


def _look_at_ask(look_at) -> tuple[dict, dict]:
    item = {"id": "q1", "kind": "ask", "cases": ["case-12345678"], "text": "Look?",
            "why": "w", "needs": "user", "because": "foreign-history",
            "options": [{"id": "opt-a", "label": "A", "effect": "other"},
                        {"id": "opt-b", "label": "B", "effect": "other"}],
            "recommend": {"option": "opt-a", "reasoning": "r"},
            "statements": ["stmt-00000001"], "look_at": look_at}
    row = {k: item[k] for k in ("id", "kind", "cases", "text", "why")}
    return item, row


def _r2(item, row):
    return overseer_run._r2_ask(
        item, row, known_statements={"stmt-00000001"}, look_at_home=None,
        now="2026-11-28T00:00:00Z", notes=[], label="q1",
    )


def test_windows_look_at_rule(monkeypatch):
    monkeypatch.setattr(overseer_run, "os", SimpleNamespace(name="nt"))
    item, row = _look_at_ask(["C:\\work\\repo\\notes.md", "c:/work/b.md"])
    result, problem = _r2(item, row)  # noqa: SLF001
    assert problem is None and result is not None, problem
    assert result["look_at"] == ["C:\\work\\repo\\notes.md", "c:/work/b.md"]
    keys = list(result)
    assert keys.index("look_at") == keys.index("statements") - 1
    for bad in (["/home/me/x"], ["\\\\srv\\s\\x"], "C:\\x", [3], ["~\\x"]):
        item, row = _look_at_ask(bad)
        assert _r2(item, row) == (  # noqa: SLF001
            None, "look_at must be a list of absolute paths")
    item, row = _look_at_ask(["C:\\work\\ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"])
    result, problem = _r2(item, row)  # noqa: SLF001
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
    assert _r2(item, row) == (None, "look_at must be a list of absolute paths")  # noqa: SLF001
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
    result, problem = _r2(item, row)  # noqa: SLF001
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
        "C:\\: the whole of / or $HOME",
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


# ============================================================= fix round 1
#
# The gate's findings on 059e53f4: a host verb that resolved a link before
# the link check, a typed yes that matched a parent of the path shown, a
# premise of the other system judged by this system's policy, spellings
# that skipped the Windows name rules, network drives reached before any
# check, and copies of Linux functions with nothing holding them to it.

import sys  # noqa: E402
import types  # noqa: E402

from self_learn import consent  # noqa: E402

_TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


@pytest.mark.parametrize(
    "text, named",
    [
        ("Register C:\\Users\\me as a plain host?", True),
        ("Register c:/users/ME as a plain host?", True),
        ("Register C:\\USERS/me, as a plain host?", True),
        ('Register "C:\\Users\\me".', True),
        ("Register C:\\Users\\me\\sandbox as a plain host?", False),
        ("Register C:\\Users\\me/sandbox as a plain host?", False),
        ("Register C:\\Users\\me-old as a plain host?", False),
        ("Register C:\\Users\\me.old as a plain host?", False),
        ("Register D:\\x\\C:\\Users\\me as a plain host?", False),
        ("Register XC:\\Users\\me as a plain host?", False),
        ("Register C:\\Users as a plain host?", False),
    ],
)
def test_windows_typed_yes_names_a_whole_path_with_either_separator(text, named):
    assert consent._names_windows_path(text, "C:\\Users\\me") is named  # noqa: SLF001


@windows
def test_windows_typed_yes_never_registers_a_parent_of_the_path_shown():
    text = "Register C:\\Users\\me\\sandbox as a plain host?"
    assert conversation.normalize_register({"path": "C:\\Users\\me", "mode": "plain"}, text) == (
        None, "the ask's text must name register.path exactly and its mode")
    assert consent.names_path(text, "c:/users/ME/Sandbox") is True  # a control: the whole path


@windows
def test_windows_set_mode_never_follows_a_link_at_the_host(base):
    home = base / "ledger"
    init_repo(home)  # set-mode takes the ledger's commit lock before it judges the path (2987dfcb)
    victim = base / "victim"
    victim.mkdir()
    repo = base / "repo"
    repo.mkdir()
    hosts.save_hosts(home, hosts.Hosts(projects=[repo]))
    repo.rmdir()  # registered as a folder, then swapped for a junction
    _junction(repo, victim)
    # A control: the folder behind the link is itself an acceptable host path.
    assert hosts.host_path_problem(home, victim, "project", mode="plain", check_marker=False) is None
    for named in (repo, victim, str(repo).replace("\\", "/")):
        with pytest.raises(hosts.HostsError, match="junction or symbolic link"):
            hosts._host_set_mode(home, named, "plain", note="w6 fix round 1")  # noqa: SLF001
    assert not (victim / hosts.MARKER_FILENAME).exists()
    assert not (victim / ".git").exists()


# ---------------------------------------- MAJOR 3: the platform is decided first


@linux
def test_linux_rules_copy_for_windows_matches_the_linux_function():
    for value in _path_corpus():
        for reads_content in (True, False):
            assert premises._posix_credential_problem(value, reads_content=reads_content) == (  # noqa: SLF001
                premises.credential_path_problem(value, reads_content=reads_content)), value  # type: ignore[arg-type]


@linux
def test_linux_drive_probe_is_decided_before_any_policy(tmp_path):
    env = premises.ProbeEnv(home=tmp_path)
    stored = {"kind": "path", "path": "C:\\Users\\x\\AppData\\Local\\Microsoft\\Vault\\n"}
    with pytest.raises(premises.PremiseError):
        premises.validate_probe(stored)  # a control: today's policy refuses it
    obs = premises.observe({"id": "p1", "claim": "c", "probe": stored}, env)
    assert obs is not None and (obs.state, obs.cause) == (premises.OBS_UNAVAILABLE, premises.CAUSE_PLATFORM)
    assert obs.reason.startswith("unavailable on Linux: "), obs.reason
    with pytest.raises(premises.PremiseError, match="does not take"):
        premises.run_probe({**stored, "extra": 1}, env)  # structure is still checked
    with pytest.raises(premises.PremiseError, match="credential"):
        premises.run_probe({"kind": "path", "path": "/home/me/.ssh/config"}, env)  # Linux's own, as before


@linux
def test_linux_write_carries_a_windows_premise_its_own_policy_accepted():
    path = "C:\\Users\\x\\.ssh-notes\\readme"
    assert premises._windows_probe_path_problem(path, "p", reads_content=False, policy=True) is None  # noqa: SLF001
    premise = [{"id": "p1", "claim": "c", "probe": {"kind": "path", "path": path}}]
    first = make_behavior(record_id="lrn-0000000b")
    first.set_premises(premise)
    again = make_behavior(record_id="lrn-0000000c")
    again.set_premises(Record.from_text(first.to_text()).premises)  # what `replace` does
    assert again.premises == premise


_LINUX_ONLY_PREMISES = [
    {"id": "p1", "claim": "c", "probe": {"kind": "path", "path": "/home/me/vault/notes.md"}},
    {"id": "p2", "claim": "c", "probe": {"kind": "git-file", "repo": "/home/me/repo",
                                         "path": "src/crypto/hash.py", "contains": "sha256"}},
]


@windows
def test_windows_linux_premises_are_decided_by_platform_and_survive_a_write(base):
    env = premises.ProbeEnv(home=base)
    for premise in _LINUX_ONLY_PREMISES:
        obs = premises.observe(premise, env)
        assert obs is not None and (obs.state, obs.cause) == (
            premises.OBS_UNAVAILABLE, premises.CAUSE_PLATFORM), (premise, obs)
        sig = premise_sweep._premise_sig(premise)  # noqa: SLF001
        rows = [premise_sweep._row(f"2026-11-2{n}T00:00:00Z", "lrn-00000001", premise["id"],  # noqa: SLF001
                                   "probe", obs, sig=sig) for n in range(premise_sweep.BROKEN_PROBE_SWEEPS)]
        assert premise_sweep.broken_tail(premise, rows) is None
    record = make_behavior(record_id="lrn-0000000d")
    record.set_premises(_LINUX_ONLY_PREMISES)  # `replace` on Windows carries them
    assert record.premises == _LINUX_ONLY_PREMISES
    for refused in ("/home/me/.ssh/config", "~/x/NUL", "~/server.key::$DATA", "~/a\\b"):
        with pytest.raises(premises.PremiseError):
            premises.validate_premises([{"id": "p1", "claim": "c", "probe": _probe("path", refused)}])
    # A native probe today's policy refuses is still invalid, as before.
    with pytest.raises(premises.PremiseError):
        premises.run_probe(_probe("path", "C:\\x\\Vault\\n"), env)


def test_windows_respelling_leaves_a_git_repository_path_alone():
    premise = {"id": "p1", "claim": "c",
               "probe": {"kind": "git-file", "repo": "c:/repo", "path": "c:/foo", "contains": "x"}}
    out = premises._windows_respelled(premise)  # noqa: SLF001
    assert out["probe"] == {"kind": "git-file", "repo": "C:\\repo", "path": "c:/foo", "contains": "x"}


# ------------------------------------------- MAJOR 5: only local drives are read


class _Drives:
    """A stand-in for pywin32's ``win32file``: drive types and DOS-device
    targets by letter. A letter it does not know raises, as an unreadable
    one does."""

    def __init__(self, table: dict[str, tuple[int, list[str]]]):
        self.table = table

    def GetDriveType(self, root: str) -> int:  # noqa: N802 -- pywin32's spelling
        return self.table[root[:2].upper()][0]

    def QueryDosDevice(self, name: str) -> str:  # noqa: N802
        return "\0".join(self.table[name.upper()][1]) + "\0\0"


_DRIVE_TABLE = {
    "C:": (3, ["\\Device\\HarddiskVolume3"]),
    "D:": (2, ["\\Device\\HarddiskVolume7"]),
    "E:": (3, ["\\Device\\HarddiskVolume9"]),  # a Dev Drive is a fixed volume
    "V:": (3, ["\\Device\\VeraCryptVolumeV"]),  # another local volume
    "S:": (3, ["\\??\\C:\\work"]),  # subst onto a local folder
    "Z:": (4, ["\\Device\\LanmanRedirector\\;Z:0000000000012345\\srv\\share"]),
    "Y:": (3, ["\\??\\UNC\\srv\\share"]),  # subst onto a share
    "W:": (3, ["\\Device\\Mup\\srv\\share"]),
    "T:": (3, ["\\??\\Z:\\x"]),  # subst onto a network drive
    "L:": (3, ["\\??\\L:\\x"]),
    "R:": (5, ["\\Device\\CdRom0"]),
    "Q:": (1, []),
    "N:": (3, []),
}


@pytest.fixture
def drives(monkeypatch):
    fake = types.ModuleType("win32file")
    table = _Drives(_DRIVE_TABLE)
    fake.GetDriveType = table.GetDriveType  # type: ignore[attr-defined]
    fake.QueryDosDevice = table.QueryDosDevice  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "win32file", fake)
    return fake


@pytest.mark.parametrize(
    "drive, refused",
    [
        ("C:", None), ("d:", None), ("E:", None), ("V:", None), ("S:", None),
        ("Z:", "is a network drive"),
        ("Y:", "mapped onto a network folder"),
        ("W:", "mapped onto a network folder"),
        ("T:", "Z: is a network drive"),
        ("L:", "mapped in a loop"),
        ("R:", "an optical drive"),
        ("Q:", "not there"),
        ("N:", "maps to no device"),
        ("U:", "cannot be classified"),
    ],
)
def test_windows_drive_rule(drives, drive, refused):
    problem = premises._windows_drive_problem(drive)  # noqa: SLF001
    if refused is None:
        assert problem is None
    else:
        assert problem is not None and refused in problem, problem


def test_windows_local_rule_refuses_links_off_the_machine(drives, monkeypatch):
    links = {"C:\\a\\share": "\\\\srv\\share", "C:\\a\\long": "\\\\?\\UNC\\srv\\share",
             "C:\\a\\mapped": "Z:\\x", "C:\\a\\local": "\\\\?\\C:\\real",
             "C:\\a\\rel": "..\\real", "C:\\a\\self": "C:\\a\\self", "C:\\a\\alias": None}

    def is_link(path):
        return str(path).replace("/", "\\") in links

    def readlink(path):
        target = links[str(path).replace("/", "\\")]
        if target is None:
            raise OSError("not a link it can read")
        return target

    local = premises._windows_local_problem  # noqa: SLF001
    with monkeypatch.context() as patch:
        patch.setattr(premises.fsops, "is_link", is_link)
        patch.setattr(premises.os, "readlink", readlink)
        assert local("C:\\a\\b\\c.md") is None
        assert local("\\\\?\\C:\\a\\b") is None
        assert local("C:\\a\\local\\x") is None
        assert local("C:\\a\\rel\\x") is None
        assert "network share" in (local("C:\\a\\share\\x") or "")
        assert "network share" in (local("C:\\a\\long\\x") or "")
        assert "network drive" in (local("C:\\a\\mapped\\x") or "")
        assert "more than" in (local("C:\\a\\self\\x") or "")
        assert "cannot be read" in (local("C:\\a\\alias\\x") or "")
    assert "network drive" in (local("Z:\\x\\y") or "")
    assert "network share" in (local("\\\\srv\\share\\x") or "")
    assert "not on a drive letter" in (local("x\\y") or "")


@windows
def test_windows_probe_refuses_a_drive_mapped_onto_a_share(base, monkeypatch):
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    taken = kernel32.GetLogicalDrives()
    letter = next(c for c in "QRSTUVWXYZ"[::-1] if not taken & (1 << (ord(c) - ord("A"))))
    drive = letter + ":"
    raw = 1  # DDD_RAW_TARGET_PATH
    remove = raw | 2 | 4  # | DDD_REMOVE_DEFINITION | DDD_EXACT_MATCH_ON_REMOVE

    def refuse(*_a, **_k):
        raise AssertionError("a path on a mapped share reached the filesystem")

    env = premises.ProbeEnv(home=base)
    share = "\\??\\UNC\\self-learn-test.invalid\\share"
    assert kernel32.DefineDosDeviceW(raw, drive, share)
    try:
        with monkeypatch.context() as patch:
            for owner, name in ((premises.os.path, "realpath"), (premises.os, "lstat"),
                                (premises.os.path, "isdir"), (premises.fsops, "open_regular")):
                patch.setattr(owner, name, refuse)
            for probe in (_probe("path", drive + "\\x\\a.md"),
                          _probe("file-match", drive + "\\x\\a.md", contains="x")):
                obs = premises.run_probe(probe, env)
                assert obs.state == premises.OBS_UNAVAILABLE and "sign-in" in obs.reason, obs
    finally:
        assert kernel32.DefineDosDeviceW(remove, drive, share)
    # A letter mapped onto a local folder is a local drive by another name.
    (base / "a.md").write_text("x", encoding="utf-8")
    local = "\\??\\" + str(base)
    assert kernel32.DefineDosDeviceW(raw, drive, local)
    try:
        obs = premises.run_probe(_probe("path", drive + "\\a.md"), env)
        assert (obs.state, obs.shown) == (premises.OBS_OK, "file"), obs
    finally:
        assert kernel32.DefineDosDeviceW(remove, drive, local)


@windows
def test_windows_probe_never_follows_a_link_off_the_machine(base, monkeypatch):
    link = base / "share-link"
    os.symlink("\\\\self-learn-test.invalid\\share", link, target_is_directory=True)
    env = premises.ProbeEnv(home=base)

    def refuse(*_a, **_k):
        raise AssertionError("a link off the machine was resolved")

    with monkeypatch.context() as patch:
        patch.setattr(premises.os.path, "realpath", refuse)
        for probe in (_probe("path", str(link / "a.md")),
                      _probe("file-match", str(link / "a.md"), contains="x")):
            obs = premises.run_probe(probe, env)
            assert obs.state == premises.OBS_UNAVAILABLE and "network share" in obs.reason, obs
    # The link itself is still reported, without being followed.
    obs = premises.run_probe(_probe("path", str(link)), env)
    assert obs.state == premises.OBS_OK and obs.shown.startswith("symlink:"), obs


@windows
def test_windows_which_reports_entries_it_cannot_look_in_and_skips_dangling_links(base):
    bin_dir = base / "bin"
    bin_dir.mkdir()
    probe = {"kind": "which", "name": "tool"}
    unc = premises.run_probe(probe, premises.ProbeEnv(
        home=base, path_env=f"{bin_dir};\\\\self-learn-test.invalid\\bin"))
    assert unc.state == premises.OBS_UNAVAILABLE and "network" in unc.reason, unc
    os.symlink(str(base / "gone.exe"), bin_dir / "tool.exe")  # a dangling link
    dangling = premises.run_probe(probe, premises.ProbeEnv(home=base, path_env=str(bin_dir)))
    assert dangling.shown == premises.NOT_FOUND, dangling


# ------------------------------------------------ MINOR 2 and 4: the copies


def _ntpath_spelling(parts: tuple[str, ...]) -> str:
    return "C:\\" + "\\".join(parts)


def _posix_spelling(parts: tuple[str, ...]) -> str:
    return "/" + "/".join(parts)


#: One table, spelled per system: each entry is the components below the
#: root, or a non-path value given as it is.
_LOOK_AT_TABLE: list[object] = [
    (), ("home", "me"), ("home", "me", "notes", "a.md"), ("home", "me", "notes"),
    ("home", "me", "a", "b", "c"), ("home", "me", ".ssh", "config"), ("home", "me", "proj", ".env"),
    ("home", "me", "proj", "link"), ("home", "me", "missing", "x"), ("opt", "tool", "x"), ("opt",),
    "relative", 5, ("home", "me", "a", "b", "c"), ("home", "me", "a", "b", "c"),
    ("home", "me", "a", "b", "c"), ("home", "me", "a", "b", "c"),
]
_LOOK_AT_EXISTING = [
    (), ("home", "me"), ("home", "me", "notes", "a.md"), ("home", "me", "notes"),
    ("home", "me", "a", "b", "c"), ("home", "me", ".ssh", "config"), ("home", "me", ".ssh", "id"),
    ("home", "me", "proj", ".env"), ("home", "me", "proj", "link"), ("opt", "tool", "x"), ("opt",),
]


def _look_at_verdicts(spell, sep: str, monkeypatch) -> list[str]:
    existing = {spell(p) for p in _LOOK_AT_EXISTING}
    real = {spell(("home", "me", "proj", "link")): spell(("home", "me", ".ssh", "id"))}
    raw = [spell(e) if isinstance(e, tuple) else (f"rel{sep}x" if e == "relative" else e)
           for e in _LOOK_AT_TABLE]
    with monkeypatch.context() as patch:
        patch.setattr(attention_packet.os.path, "exists", lambda p: p in existing)
        patch.setattr(attention_packet.os.path, "realpath", lambda p: real.get(p, p))
        patch.setattr(attention_packet.Path, "home", classmethod(lambda cls: spell(("home", "me"))))
        patch.setattr(attention_packet, "deny_paths", lambda home: (spell(("home", "me", ".ssh")),))
        patch.setattr(premises, "_windows_local_problem", lambda path: None)
        run = attention_packet._filter_look_at_windows if sep == "\\" else attention_packet.filter_look_at  # noqa: SLF001
        kept, dropped = run(Path("ledger"), raw)
    texts = [str(v) if isinstance(v, str) else repr(v) for v in raw]
    out = []
    for text, value in zip(texts, raw):
        hit = next((d for d in dropped if d.startswith(text + ": ")), None)
        if hit is not None:
            dropped.remove(hit)
            out.append(hit[len(text) + 2:])
        else:
            out.append("kept")
    assert not dropped
    assert len(kept) == out.count("kept")
    return out


@linux
def test_linux_and_windows_look_at_filters_give_the_same_verdicts(monkeypatch):
    linux_view = _look_at_verdicts(_posix_spelling, "/", monkeypatch)
    windows_view = _look_at_verdicts(_ntpath_spelling, "\\", monkeypatch)
    assert linux_view == windows_view
    # A control: the table reaches every rule.
    assert {v.split(" (")[0] for v in linux_view} == {
        "kept", "the whole of / or $HOME", "too shallow", "under a secret path",
        "a secret file name", "does not exist", "not an absolute path", "over the limit of 5 paths"}


_REGISTER_ROWS = [
    ({"mode": "plain"}, "Register {P} as a plain host?"),
    ({"mode": "plain"}, 'Register "{P}" in plain mode.'),
    ({"mode": "plain"}, "Register {P}{S}sub as a plain host?"),
    ({"mode": "plain"}, "Register {P}-old as a plain host?"),
    ({"mode": "plain"}, "Register {P} in git mode?"),
    ({"mode": "plain"}, "Register {P} as a plain host, not in git mode?"),
    ({"mode": "loud"}, "Register {P} as a loud host?"),
    ({"mode": "plain", "kind": "planet"}, "Register {P} as a plain host?"),
    ({"mode": "git", "kind": "skills-root"}, "Make {P} the git skills root?"),
    ({"mode": "plain", "action": "set-mode"}, "Switch {P} to plain mode?"),
    ({"mode": "plain", "path": " {P}"}, "Register {P} as a plain host?"),
    ({"mode": "plain", "path": "{P} "}, "Register {P} as a plain host?"),
    ({"mode": "plain", "path": "{P}\n"}, "Register {P} as a plain host?"),
    ({"mode": "plain", "path": "repo"}, "Register repo as a plain host?"),
    ({"mode": "plain", "path": 3}, "Register 3 as a plain host?"),
]


@linux
def test_linux_and_windows_register_checks_give_the_same_verdicts(monkeypatch):
    linux_path, windows_path = "/srv/app/repo", "C:\\srv\\app\\repo"
    seen = set()
    for fields, template in _REGISTER_ROWS:
        def spelled(path, sep):
            raw = {"path": "{P}", **fields}
            raw = {k: (v.replace("{P}", path) if isinstance(v, str) else v) for k, v in raw.items()}
            return raw, template.replace("{P}", path).replace("{S}", sep)

        raw, text = spelled(linux_path, "/")
        linux_view = conversation.normalize_register(raw, text)
        raw, text = spelled(windows_path, "\\")
        with monkeypatch.context() as patch:
            patch.setattr(conversation, "_names_path", consent._names_windows_path)  # noqa: SLF001
            windows_view = conversation._normalize_register_windows(  # noqa: SLF001
                raw.get("path"), raw.get("mode"), raw.get("kind", "project"), raw.get("action", "add"), text)
        neutral = (None if windows_view[0] is None
                   else {**windows_view[0], "path": linux_path})
        assert (neutral, windows_view[1]) == linux_view, (fields, template)
        seen.add(linux_view[1])
    assert None in seen and len(seen) >= 5  # a control: the table reaches every rule


def _r2_rows() -> list[tuple[str, object]]:
    return [
        ("good", lambda item: item),
        ("options secret", lambda item: {**item, "options": [
            {"id": "opt-a", "label": _TOKEN, "effect": "other"}, *item["options"][1:]]}),
        ("look_at secret too", lambda item: {**item, "options": [
            {"id": "opt-a", "label": _TOKEN, "effect": "other"}, *item["options"][1:]],
            "look_at": [*item["look_at"], "{R}work{S}" + _TOKEN]}),
        ("look_at secret", lambda item: {**item, "look_at": [*item["look_at"], "{R}work{S}" + _TOKEN]}),
        ("bad recommend", lambda item: {**item, "recommend": {"option": "opt-z", "reasoning": "r"}}),
        ("bad recommend and look_at", lambda item: {**item, "look_at": "x",
                                                    "recommend": {"option": "opt-z", "reasoning": "r"}}),
        ("one option", lambda item: {**item, "options": item["options"][:1], "recommend": None}),
        ("bad look_at", lambda item: {**item, "look_at": ["rel{S}x"]}),
        ("unknown statement", lambda item: {**item, "statements": ["stmt-0000dead"]}),
        ("all gone", lambda item: {**item, "look_at": ["{R}work{S}gone.md"]}),
        ("no reasoning", lambda item: {**item, "recommend": {"option": "opt-a", "reasoning": ""}}),
        ("conflict", lambda item: {**item, "because": "conflict"}),
    ]


def _r2_view(root: str, sep: str, monkeypatch, change):
    def spell(value):
        if isinstance(value, str):
            return value.replace("{R}", root).replace("{S}", sep)
        if isinstance(value, list):
            return [spell(v) for v in value]
        return value

    base_look = [f"{root}work{sep}repo{sep}notes.md", f"{root}work{sep}gone.md"]
    item, row = _look_at_ask(base_look)
    item = change(item)
    item = {k: spell(v) for k, v in item.items() if v is not None}

    def fake_filter(home, paths):
        kept = [p for p in paths if "gone" not in p]
        return kept, [f"{p}: does not exist" for p in paths if "gone" in p]

    notes: list[str] = []
    with monkeypatch.context() as patch:
        patch.setattr(attention_packet, "filter_look_at", fake_filter)
        if sep == "\\":
            patch.setattr(overseer_run, "os", SimpleNamespace(name="nt"))
        result, problem = overseer_run._r2_ask(
            item, dict(row), known_statements={"stmt-00000001"},
            look_at_home=Path("ledger"), now="2026-11-28T00:00:00Z", notes=notes, label="q1",
        )

    def neutral(value):
        if isinstance(value, str):
            return value.replace(root, "/").replace(sep, "/")
        if isinstance(value, list):
            return [neutral(v) for v in value]
        if isinstance(value, dict):
            return {k: neutral(v) for k, v in value.items()}
        return value

    shown = None if result is None else (list(result), neutral(result))
    return shown, problem, neutral(notes)


@linux
def test_linux_and_windows_overseer_asks_give_the_same_verdicts_and_notes(monkeypatch):
    problems = set()
    for name, change in _r2_rows():
        linux_view = _r2_view("/", "/", monkeypatch, change)
        windows_view = _r2_view("C:\\", "\\", monkeypatch, change)
        assert windows_view == linux_view, name
        problems.add(linux_view[1])
    assert None in problems and len(problems) >= 8  # a control: the rows reach distinct rules


@windows
def test_windows_overseer_filters_look_at_against_the_home(base, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(base / "cache"))
    notes_dir = base / "proj" / "notes"
    notes_dir.mkdir(parents=True)
    (notes_dir / "a.md").write_text("x", encoding="utf-8")
    good, gone = str(notes_dir / "a.md"), str(base / "gone.md")
    item, row = _look_at_ask([good, gone])
    notes: list[str] = []
    result, problem = overseer_run._r2_ask(  # noqa: SLF001
        item, row, known_statements={"stmt-00000001"}, look_at_home=base / "ledger",
        now="2026-11-28T00:00:00Z", notes=notes, label="q1")
    assert problem is None and result is not None and result["look_at"] == [good], problem
    assert notes == [f"question q1: look_at {gone}: does not exist"]
    # An ask dropped before its look_at is read leaves no note, as on Linux.
    item, row = _look_at_ask([good, gone])
    item["recommend"] = {"option": "opt-z", "reasoning": "r"}
    notes = []
    result, problem = overseer_run._r2_ask(  # noqa: SLF001
        item, row, known_statements={"stmt-00000001"}, look_at_home=base / "ledger",
        now="2026-11-28T00:00:00Z", notes=notes, label="q1")
    assert result is None and problem is not None and problem.startswith("recommend must be")
    assert notes == []


@windows
def test_windows_look_at_deny_path_counts_by_its_long_name(base, monkeypatch):
    import ctypes

    runtime = base / "rt"
    (runtime / "self-learn").mkdir(parents=True)
    (runtime / "self-learn" / "state.json").write_text("{}", encoding="utf-8")
    buffer = ctypes.create_unicode_buffer(1024)
    assert ctypes.windll.kernel32.GetShortPathNameW(str(runtime), buffer, 1024)  # type: ignore[attr-defined]
    short = buffer.value
    assert short != str(runtime) and "~" in short  # a control: the 8.3 spelling is in use
    monkeypatch.setenv("XDG_CACHE_HOME", str(base / "cache"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", short)
    long_name = str(runtime / "self-learn" / "state.json")
    kept, dropped = attention_packet.filter_look_at(base / "ledger", [long_name])
    assert (kept, dropped) == ([], [f"{long_name}: under a secret path"])


@windows
def test_windows_vanished_worktree_with_an_unkeyable_prefix_keeps_its_path(base):
    home = base / "ledger"
    home.mkdir()
    repo = base / "Repo"
    repo.mkdir()
    hosts.save_hosts(home, hosts.Hosts(projects=[repo]))
    odd = str(base / "NUL" / ".Claude" / "Worktrees" / "w1")
    assert hosts.capture_host_path(home, odd) == Path(odd)
    # A registered host that is gone from disk answers with its registered spelling.
    gone = base / "Gone" / "Host"
    hosts.save_hosts(home, hosts.Hosts(projects=[gone]))
    vanished = base / "gone" / "host" / ".claude" / "worktrees" / "w2"
    assert str(hosts.capture_host_path(home, vanished)) == str(gone.resolve())
