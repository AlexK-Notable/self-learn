"""W-431: collect a killed SDK child before closing its event loop."""

import os

import pytest

from self_learn.invocation_sdk import backend as backend_mod
from self_learn.invocation_sdk import lifecycle as lifecycle_mod


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX process groups")
def test_closing_loop_reaps_killed_child_without_watcher():
    """No watcher will collect this direct child, even on a threaded build."""
    import subprocess
    import sys

    class Client:
        async def interrupt(self):
            pass

        async def disconnect(self):
            pass

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        backend_mod.run_sync(lambda: lifecycle_mod.run_kill_ladder(Client(), proc.pid, lambda _: None))
        with pytest.raises(ChildProcessError):
            os.waitpid(proc.pid, os.WNOHANG)
    finally:
        proc.kill()
        proc.wait()
