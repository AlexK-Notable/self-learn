"""Hard deadline for blocking tests on Windows, where SIGALRM is absent."""

import faulthandler
import os
import sys
import threading
from contextlib import contextmanager


@contextmanager
def windows_watchdog(seconds: float):
    # A timer cannot raise in the blocked thread. Fail the xdist worker
    # with stacks, leaving any pytest faulthandler deadline alone.
    def expired():
        try:
            os.write(2, f"Test watchdog expired after {seconds}s\n".encode())
            faulthandler.dump_traceback(file=sys.__stderr__)
        finally:
            os._exit(1)

    timer = threading.Timer(seconds, expired)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()
