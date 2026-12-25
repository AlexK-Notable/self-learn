"""Platform requirements for CLI tests. Keep reasons in test-skip-reasons.toml."""

import json
import os
import shutil
import stat
from datetime import datetime, timezone

import pytest


def _unix(reason: str):
    return pytest.mark.skipif(os.name == "nt", reason=reason)


posix_shell = _unix("requires a POSIX shell and Unix executables")
generated_hook = _unix("Linux differential: runs the generated Bash script")
unix_socket = _unix("the read listener uses a Unix socket")
posix_permissions = _unix("requires POSIX permission bits")
directory_fsync = _unix("requires fsync on a directory descriptor")
posix_locks = _unix("POSIX lock semantics or product integration")
fifo = _unix("POSIX FIFO")
process_group = _unix("requires POSIX process groups")
signals = _unix("requires POSIX signal delivery")
procfs = _unix("requires /proc process identity")
supervisor = _unix("Linux supervisor contract")
notification = _unix("Linux notification contract")
mount_table = _unix("requires Linux mountinfo and fstab")
systemd = _unix("requires the systemctl probe")
pacman = _unix("requires the pacman probe")
posix_filename = _unix("POSIX filename")
transcript_folders = _unix("Linux transcript discovery")
linked_cache = _unix("Linux capture contract")

#: The exit status of a child that ran ``os.kill(os.getpid(), 9)``. Windows
#: has no signals: there the call ends the process at once with status 9.
KILLED = 9 if os.name == "nt" else -9

#: What a command with an option it does not know returns. Windows keeps the
#: argument parser's own status, 2.
UNKNOWN_OPTION = 2 if os.name == "nt" else 64

#: The mode `stat` gives for a file only its owner may read. On Windows the
#: access list says so instead (tests/test_platform_fsops.py checks it).
PRIVATE_MODE = 0o666 if os.name == "nt" else 0o600


def set_user_home(monkeypatch, folder) -> None:
    """Make *folder* the user's home: Unix reads HOME, Windows USERPROFILE."""
    monkeypatch.setenv("HOME", str(folder))
    if os.name == "nt":
        monkeypatch.setenv("USERPROFILE", str(folder))


def remove_tree(path) -> None:
    """`shutil.rmtree` that also removes a Git repository on Windows, where
    Git's object files are read-only and a read-only file cannot be deleted."""
    if os.name == "nt":
        for folder, _dirs, files in os.walk(path):
            for name in files:
                os.chmod(os.path.join(folder, name), stat.S_IWRITE)
    shutil.rmtree(path)


def set_own_times(path, stamp: float) -> None:
    """Set the times of *path* itself, also when it is a link. Python can do
    that to a link only on Unix."""
    if os.name != "nt":
        os.utime(path, (stamp, stamp), follow_symlinks=False)
    elif not os.path.islink(path):
        os.utime(path, (stamp, stamp))
    else:
        import win32con
        import win32file

        write_attributes = 0x100  # FILE_WRITE_ATTRIBUTES
        handle = win32file.CreateFile(
            str(path), write_attributes, win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE, None,
            win32con.OPEN_EXISTING,
            win32con.FILE_FLAG_OPEN_REPARSE_POINT | win32con.FILE_FLAG_BACKUP_SEMANTICS, None)
        try:
            when = datetime.fromtimestamp(stamp, timezone.utc)
            win32file.SetFileTime(handle, None, when, when, True)
        finally:
            handle.Close()


def is_folder_link(path) -> bool:
    """Whether *path* is a link to a folder as self-learn makes one: a
    symbolic link, or on Windows a junction."""
    return path.is_symlink() or (os.name == "nt" and path.is_junction())


def recorded(session_id: str, lines: list[str]) -> list[str]:
    """Transcript *lines* with the session's id in the first row, as Claude
    Code writes it. On Windows self-learn reads a transcript only when a row
    names the session its file name gives."""
    for n, line in enumerate(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            return [*lines[:n], json.dumps({"sessionId": session_id, **row}, ensure_ascii=False), *lines[n + 1:]]
    return lines
