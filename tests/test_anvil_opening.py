#!/usr/bin/env python3
"""Unit tests for swarmforge.anvil.opening. Run: python3 tests/test_anvil_opening.py"""

import contextlib
import errno
import io
import os
import signal
import stat
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the launcher's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# `python3 -m unittest tests.<module>` does not put this directory on the path.
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# `anvil` is already these tests' word for the container the launcher wraps.
from swarmforge import anvil as launcher
from swarmforge.harness.spec import OPENING_MESSAGE_MAX_BYTES
from swarmforge.privatefile import write_private_file

from anvil_fixtures import ANVIL_ARGV, OPENING_TEXT, private_tempdir, write_message


class OpeningCase(unittest.TestCase):
    def setUp(self):
        self.tmp = private_tempdir(self)
        self.outside = os.path.join(self.tmp, "outside")
        os.mkdir(self.outside)

    def enter(self, directory):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory)

    def private_copy(self, data, name="message-test"):
        path = os.path.join(launcher.opening_message_dir(), name)
        write_private_file(path, data)
        return path

    def assert_refused(self, call, *args):
        with self.assertRaises(launcher.OpeningMessageError) as caught:
            call(*args)
        self.assertNotIn("start here", str(caught.exception))
        return str(caught.exception)


class CheckTests(OpeningCase):
    def test_a_message_file_reads_as_its_bytes(self):
        path = write_message(os.path.join(self.outside, "message"))
        self.assertEqual(launcher.read_opening_message_file(path), OPENING_TEXT.encode())

    def test_refusals_never_quote_the_message(self):
        big = write_message(os.path.join(self.outside, "big"),
                            b"start here" * (OPENING_MESSAGE_MAX_BYTES // 10 + 1))
        for call, arg, reason in (
                (launcher.read_opening_message_file, big, "over 65536 bytes"),
                (launcher.check_opening_message, b"start here \xff", "not UTF-8"),
                (launcher.check_opening_message, b"start here \x00", "NUL byte")):
            with self.subTest(reason=reason):
                self.assertIn(reason, self.assert_refused(call, arg))

    def test_each_copy_is_a_new_owner_only_file_in_the_private_directory(self):
        first = launcher.write_opening_message_copy(b"one")
        second = launcher.write_opening_message_copy(b"two")
        self.assertNotEqual(first, second)
        for path, data in ((first, b"one"), (second, b"two")):
            self.assertEqual(os.path.dirname(path), launcher.opening_message_dir())
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), data)

    def test_a_refused_message_writes_nothing(self):
        self.assert_refused(launcher.write_opening_message_copy, b"start here \x00")
        self.assertFalse(os.path.exists(launcher.opening_message_dir()))

    def test_a_write_that_fails_part_way_leaves_no_copy(self):
        def full_disk(descriptor, mode):
            os.close(descriptor)
            raise OSError(errno.ENOSPC, "No space left on device")

        with mock.patch.object(os, "fdopen", side_effect=full_disk):
            self.assertIn("No space left", self.assert_refused(
                launcher.write_opening_message_copy, b"x"))
        self.assertEqual(os.listdir(launcher.opening_message_dir()), [])


class SourceTests(OpeningCase):
    def test_a_mount_source_is_absolute_and_spellable(self):
        path = write_message(os.path.join(self.outside, "message"))
        self.enter(self.outside)
        self.assertEqual(launcher.opening_message_source("message"), path)
        colon = write_message(os.path.join(self.outside, "a:b"))
        self.assertIn("cannot be expressed as a docker mount",
                      self.assert_refused(launcher.opening_message_source, colon))

    def test_a_fifo_is_refused_without_blocking(self):
        fifo = os.path.join(self.outside, "fifo")
        os.mkfifo(fifo)
        self.assertIn("not a regular file",
                      self.assert_refused(launcher.opening_message_source, fifo))

    def test_a_directory_or_missing_file_is_refused(self):
        self.assert_refused(launcher.opening_message_source, self.outside)
        self.assertIn("cannot read", self.assert_refused(
            launcher.opening_message_source, os.path.join(self.outside, "nope")))


class PrivateCopyTests(OpeningCase):
    def test_a_private_copy_is_discarded(self):
        path = self.private_copy(b"x")
        launcher.discard_opening_message_copy(path)
        self.assertFalse(os.path.exists(path))

    def test_nothing_outside_the_private_directory_is_discarded(self):
        self.private_copy(b"x")
        private = launcher.opening_message_dir()
        victim = write_message(os.path.join(self.outside, "victim"))
        os.symlink(self.outside, os.path.join(private, "link"))
        os.symlink(victim, os.path.join(private, "victim-link"))
        for path in (victim,
                     os.path.join(private, "..", "outside", "victim"),
                     os.path.join(private, "link", "victim"),
                     os.path.join(private, "link", "..", "outside", "victim"),
                     os.path.join(private, "victim-link")):
            with self.subTest(path=path):
                launcher.discard_opening_message_copy(path)
                self.assertTrue(os.path.exists(victim))
        self.assertTrue(os.path.islink(os.path.join(private, "victim-link")))

    def test_a_copy_is_taken_if_there_none_if_gone_and_else_refused(self):
        path = self.private_copy(b"x")
        self.enter(launcher.opening_message_dir())
        self.assertEqual(launcher.take_opening_message_copy("message-test"), path)
        os.unlink(path)
        self.assertIsNone(launcher.take_opening_message_copy(path))
        victim = write_message(os.path.join(self.outside, "victim"))
        os.symlink(victim, path)
        for other in (victim, path, launcher.opening_message_dir()):
            with self.subTest(path=other):
                self.assertIn("is not a private copy", self.assert_refused(
                    launcher.take_opening_message_copy, other))
        self.assertTrue(os.path.exists(victim))

    def test_nothing_is_discarded_through_a_symlinked_private_directory(self):
        os.symlink(self.outside, launcher.opening_message_dir())
        victim = write_message(os.path.join(self.outside, "message"))
        launcher.discard_opening_message_copy(
            os.path.join(launcher.opening_message_dir(), "message"))
        self.assertTrue(os.path.exists(victim))


class RunAnvilTests(OpeningCase):
    """`run-anvil --opening-message`, with the orchestrator faked."""

    def main(self, path, fake_run=lambda *args, **kwargs: 0):
        self.seen = []

        def record(merged, anvil_cmd, opts, **kwargs):
            self.seen.append(opts.opening_message)
            return fake_run()

        err = io.StringIO()
        with mock.patch.object(launcher.cli, "run_with_tongs", side_effect=record), \
                contextlib.redirect_stderr(err):
            code = launcher.main(["--opening-message", path, "--"] + ANVIL_ARGV)
        self.assertNotIn("start here", err.getvalue())
        return code, err.getvalue()

    def test_the_orchestrator_gets_the_absolute_path(self):
        path = write_message(os.path.join(self.outside, "message"))
        self.enter(self.outside)
        self.assertEqual(self.main("message")[0], 0)
        self.assertEqual(self.seen, [path])

    def test_a_private_copy_is_removed_once_the_anvil_exits(self):
        path = self.private_copy(OPENING_TEXT.encode())
        self.assertEqual(self.main(path)[0], 0)
        self.assertEqual(self.seen, [path])
        self.assertFalse(os.path.exists(path))

    def test_a_private_copy_is_removed_after_a_hangup(self):
        path = self.private_copy(OPENING_TEXT.encode())

        def hang_up():
            signal.getsignal(signal.SIGHUP)(signal.SIGHUP, None)

        self.assertEqual(self.main(path, hang_up)[0], 129)
        self.assertFalse(os.path.exists(path))

    def test_a_file_named_elsewhere_is_kept(self):
        path = write_message(os.path.join(self.outside, "message"))
        self.assertEqual(self.main(path)[0], 0)
        self.assertTrue(os.path.exists(path))

    def test_a_refused_file_stops_the_launch_and_a_private_one_is_removed(self):
        fifo = os.path.join(self.outside, "fifo")
        os.mkfifo(fifo)
        unmountable = self.private_copy(b"start here", name="message:x")
        nul = self.private_copy(b"start here \x00")
        for path in (fifo, os.path.join(self.outside, "missing"), unmountable, nul):
            with self.subTest(path=path):
                code, err = self.main(path)
                self.assertEqual((code, self.seen), (1, []))
                self.assertIn("opening message", err)
        self.assertFalse(os.path.exists(unmountable))
        self.assertFalse(os.path.exists(nul))


if __name__ == "__main__":
    unittest.main(verbosity=2)
