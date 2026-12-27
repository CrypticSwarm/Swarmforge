#!/usr/bin/env python3
"""Waiting on and ending the processes a test forks."""

import contextlib
import os
import signal
import time

DEADLINE_S = 10


def end_group(pid):
    """SIGKILL process group `pid` and reap `pid`, whatever is left of either."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)
    with contextlib.suppress(ChildProcessError):
        os.waitpid(pid, 0)


def wait_until(case, done, what):
    """Poll `done()` until it is true; fail `case` with "never `what`" after DEADLINE_S."""
    deadline = time.monotonic() + DEADLINE_S
    while not done():
        case.assertLess(time.monotonic(), deadline, "never " + what)
        time.sleep(0.05)


def wait_status(case, pid):
    """Child `pid`'s wait status once it exits, failing `case` if it outlasts DEADLINE_S."""
    statuses = []

    def exited():
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            statuses.append(status)
        return done

    wait_until(case, exited, "exited")
    return statuses[0]
