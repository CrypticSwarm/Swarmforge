#!/usr/bin/env python3
"""Unit tests for swarmforge.command. Run: python3 tests/test_command.py"""

import contextlib
import os
import pty
import signal
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the CLI's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from process_fixtures import end_group, wait_status, wait_until

from swarmforge import command


class Failed(command.CommandError):
    pass


def python(source):
    return [sys.executable, "-c", source]


@contextlib.contextmanager
def fds_to_files():
    """Collect what reaches fds 1 and 2, which the child inherits, as text."""
    with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        collected = {}
        saved = [os.dup(1), os.dup(2)]
        os.dup2(out.fileno(), 1)
        os.dup2(err.fileno(), 2)
        try:
            yield collected
        finally:
            for fd, original in enumerate(saved, start=1):
                os.dup2(original, fd)
                os.close(original)
            for name, sink in (("out", out), ("err", err)):
                sink.seek(0)
                collected[name] = sink.read()


class Run(unittest.TestCase):
    def test_capture_returns_stdout(self):
        self.assertEqual(command.run(python("print('hi')"), capture=True), "hi\n")

    def test_capture_without_text_returns_the_bytes_as_written(self):
        raw = python("import sys; sys.stdout.buffer.write(b'a\\r\\n\\xff')")
        self.assertEqual(command.run(raw, capture=True, text=False), b"a\r\n\xff")

    def test_uncaptured_output_goes_to_stderr_not_stdout(self):
        """`$(swarmforge tmux open -d)` must hold only what the CLI prints."""
        with fds_to_files() as fds:
            self.assertIsNone(command.run(python("print('noise')")))
        self.assertEqual((fds["out"], fds["err"]), ("", "noise\n"))

    def test_quiet_discards_stderr(self):
        failing = python("import sys; sys.stderr.write('fatal'); sys.exit(1)")
        with fds_to_files() as fds:
            with self.assertRaises(Failed):
                command.run(failing, Failed, quiet=True)
        self.assertEqual(fds["err"], "")

    def test_a_nonzero_exit_raises_the_given_error_with_its_status(self):
        with self.assertRaises(Failed) as caught:
            command.run(python("import sys; sys.exit(3)"), Failed)
        self.assertEqual(caught.exception.returncode, 3)
        self.assertIn("exited 3", str(caught.exception))

    def test_a_command_that_cannot_start_has_no_status(self):
        with self.assertRaises(Failed) as caught:
            command.run(["/no/such/binary-xyz"], Failed)
        self.assertIsNone(caught.exception.returncode)
        self.assertIn("could not run /no/such/binary-xyz", str(caught.exception))


LEADER = """\
import sys
sys.path.insert(0, sys.argv[1])
from swarmforge import command
sys.exit(command.exit_status(command.run_foreground(sys.argv[2:])))
"""

# LEADER with a hangup cleanup that logs to argv[2].
CLEANING_LEADER = """\
import sys
sys.path.insert(0, sys.argv[1])
from swarmforge import command
def clean_up():
    with open(sys.argv[2], 'a') as log:
        log.write('cleanup\\n')
sys.exit(command.exit_status(command.run_foreground(sys.argv[3:], clean_up)))
"""

# Ignores SIGHUP, has its child send one, then prints whether the cleanup ran and SIGHUP is still ignored.
IGNORING_LEADER = """\
import signal, sys
sys.path.insert(0, sys.argv[1])
from swarmforge import command
signal.signal(signal.SIGHUP, signal.SIG_IGN)
ran = []
hang_up_parent = "import os, signal; os.kill(os.getppid(), signal.SIGHUP)"
command.run_foreground([sys.executable, "-c", hang_up_parent], lambda: ran.append(1))
print(ran, signal.getsignal(signal.SIGHUP) is signal.SIG_IGN)
"""

NOTE = "def note(text):\n    with open(sys.argv[1], 'a') as log:\n        log.write(text + '\\n')\n"

# Waits out a SIGHUP for its child, as make does, and never passes it on.
MAKE_LIKE = """\
import signal, subprocess, sys
signal.signal(signal.SIGHUP, lambda signum, frame: None)
sys.exit(subprocess.call([sys.executable, "-c", sys.argv[2], sys.argv[1]]))
"""

HANGUP_LOGGER = "import signal, sys\n" + NOTE + """\
def hangup(signum, frame):
    note("hangup")
    sys.exit(0)
signal.signal(signal.SIGHUP, hangup)
note("ready")
while True:
    signal.pause()
"""

INTERRUPT_WAITER = "import signal, sys, time\n" + NOTE + """\
def interrupted(signum, frame):
    time.sleep(0.2)
    note("done")
    sys.exit(7)
signal.signal(signal.SIGINT, interrupted)
note("ready")
while True:
    signal.pause()
"""

TERM_DEFAULT = "import signal, sys\n" + NOTE + """\
signal.signal(signal.SIGTERM, signal.SIG_DFL)
note("ready")
while True:
    signal.pause()
"""


class Foreground(unittest.TestCase):
    """`run_foreground` led by a session leader on a pty, as a tmux window runs its command."""

    def setUp(self):
        handle, self.log = tempfile.mkstemp()
        os.close(handle)
        self.addCleanup(os.unlink, self.log)

    def lead(self, *argv, leader=LEADER):
        """Fork a session leader running `argv` through `run_foreground`; its pid and the pty's master."""
        pid, master = pty.fork()
        if pid == 0:
            # The runner may have been started with SIGHUP ignored.
            signal.signal(signal.SIGHUP, signal.SIG_DFL)
            os.execv(sys.executable, [sys.executable, "-c", leader, REPO_ROOT, *argv])
        self.addCleanup(end_group, pid)
        return pid, master

    def logged(self):
        with open(self.log) as log:
            return log.read().split()

    def wait_for(self, line):
        wait_until(self, lambda: line in self.logged(), "logged %r" % line)

    def hang_up(self, master):
        """Close the pty's `master` once "ready" is logged, failing or not."""
        try:
            self.wait_for("ready")
        finally:
            os.close(master)

    def test_a_hangup_reaches_what_a_make_like_child_waits_on(self):
        _, master = self.lead(sys.executable, "-c", MAKE_LIKE, self.log, HANGUP_LOGGER)
        self.hang_up(master)
        self.wait_for("hangup")

    def test_a_hangup_runs_the_cleanup_then_ends_the_leader_by_it(self):
        pid, master = self.lead(self.log, sys.executable, "-c", MAKE_LIKE, self.log,
                                HANGUP_LOGGER, leader=CLEANING_LEADER)
        self.hang_up(master)
        status = wait_status(self, pid)
        self.wait_for("hangup")
        self.assertEqual(self.logged(), ["ready", "cleanup", "hangup"])
        self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGHUP)

    def test_ctrl_c_leaves_the_leader_waiting_and_exiting_as_the_child_does(self):
        pid, master = self.lead(sys.executable, "-c", INTERRUPT_WAITER, self.log)
        self.addCleanup(os.close, master)
        self.wait_for("ready")
        os.killpg(pid, signal.SIGINT)
        status = wait_status(self, pid)
        self.assertEqual(self.logged(), ["ready", "done"])
        self.assertEqual(os.waitstatus_to_exitcode(status), 7)

    def test_sigterm_is_passed_on_and_the_leader_ends_by_it_as_the_child_did(self):
        pid, master = self.lead(sys.executable, "-c", TERM_DEFAULT, self.log)
        self.addCleanup(os.close, master)
        self.wait_for("ready")
        os.kill(pid, signal.SIGTERM)
        self.assertEqual(os.waitstatus_to_exitcode(wait_status(self, pid)), -signal.SIGTERM)

    def test_a_command_that_cannot_start_is_a_command_error(self):
        with self.assertRaisesRegex(command.CommandError,
                                    r"\Acould not run /no/such/binary-xyz: "):
            command.run_foreground(["/no/such/binary-xyz"])
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)

    def test_a_hangup_cleanup_gives_back_the_previous_handler_on_return(self):
        def previous(signum, frame):
            pass

        self.addCleanup(signal.signal, signal.SIGHUP,
                        signal.signal(signal.SIGHUP, previous))
        self.assertEqual(command.run_foreground(python("pass"), self.fail), 0)
        self.assertIs(signal.getsignal(signal.SIGHUP), previous)

    def test_an_ignored_hangup_stays_ignored_and_never_runs_the_cleanup(self):
        leader = [sys.executable, "-c", IGNORING_LEADER, REPO_ROOT]
        self.assertEqual(command.run(leader, capture=True), "[] True\n")


class MakeArgv(unittest.TestCase):
    def test_flags_precede_the_makefile_and_values_double_dollars(self):
        self.assertEqual(
            command.make_argv("/sf", "run_x", {"A": "$x", "B": "y$$"}, "-s"),
            ["make", "-s", "-f", "/sf/Makefile", "run_x", "A=$$x", "B=y$$$$"])


if __name__ == "__main__":
    unittest.main()
