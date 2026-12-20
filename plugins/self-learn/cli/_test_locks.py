"""Independent, nonblocking lock holders for CLI contention tests."""

import os
from contextlib import contextmanager
from pathlib import Path

from self_learn.primitives import locks


@contextmanager
def hold_lock(path: Path):
    """Contend like another process, bypassing repo_section's reentrancy."""
    if os.name == "nt":
        # The Windows backend locks a sidecar chosen by logical path.
        with locks.open_lock(path, purpose="append-read") as fh:
            with locks.acquire(fh.fileno(), path=path, wait=0):
                yield fh
    else:
        import fcntl

        with path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield fh
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
