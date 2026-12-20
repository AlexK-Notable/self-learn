"""Platform requirements for CLI tests. Keep reasons in test-skip-reasons.toml."""

import os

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
