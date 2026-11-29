"""Original skill installation operations, called under the caller's lock."""
from __future__ import annotations

import os
from pathlib import Path

from . import fsops


def create(link: Path, target: Path, *, directory: bool) -> None:
    os.symlink(str(target), link)


def replace_staged(staged: Path, link: Path) -> None:
    fsops.replace_staged(staged, link)


def is_managed(link: Path) -> bool:
    return link.is_symlink()


def is_any_link(path: Path) -> bool:
    return path.is_symlink()


def read_target(link: Path) -> str:
    return os.readlink(link)


def remove(link: Path) -> None:
    link.unlink()


def remove_junction_to(link: Path, target: Path) -> None:
    import errno

    from .links import UnmanagedLinkError

    if not os.path.islink(link):
        if not os.path.lexists(link):
            raise FileNotFoundError(errno.ENOENT, "no such entry", str(link))
        raise UnmanagedLinkError(errno.EEXIST, "refusing to remove an entry that is not a link", str(link))
    if os.path.normpath(os.readlink(link)) != os.path.normpath(str(target)):
        raise UnmanagedLinkError(errno.EEXIST, "refusing to remove a link to another target", str(link))
    os.unlink(link)
