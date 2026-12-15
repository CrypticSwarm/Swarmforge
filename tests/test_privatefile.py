#!/usr/bin/env python3
"""Tests for writing a file into a directory only this user can write.

Run: python3 tests/test_privatefile.py

Each refusal is a way another user on the host could steer the write: by owning
the directory, by being able to add to it, or by planting a symlink at the
directory or at the file's name.
"""

import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the launcher's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarmforge.privatefile import (
    PrivateFileError,
    check_private_directory,
    user_temp_dir,
    user_temp_dir_env,
    write_private_file,
)


class UserTempDir(unittest.TestCase):
    def test_one_directory_per_user_and_purpose_under_the_temp_dir(self):
        with mock.patch.object(tempfile, "tempdir", "/scratch"):
            gitdir = user_temp_dir("gitdir")
            other = user_temp_dir("other")
        self.assertEqual(os.path.dirname(gitdir), "/scratch")
        self.assertIn(str(os.getuid()), os.path.basename(gitdir))
        self.assertNotEqual(gitdir, other)

    def test_its_environment_gives_a_new_process_the_same_directory(self):
        scratch = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, scratch)
        with mock.patch.object(tempfile, "tempdir", scratch):
            env, mine = user_temp_dir_env(), user_temp_dir("gitdir")
        with mock.patch.object(tempfile, "tempdir", None), \
                mock.patch.dict(os.environ, env):
            self.assertEqual(user_temp_dir("gitdir"), mine)


class PrivateFileCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="privatefile-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.directory = os.path.join(self.tmp, "private")
        self.path = os.path.join(self.directory, "file")

    def assert_refused(self, reason):
        with self.assertRaises(PrivateFileError) as raised:
            write_private_file(self.path, "text")
        self.assertIn(reason, str(raised.exception))


class Writes(PrivateFileCase):
    def test_creates_the_directory_and_the_file_private(self):
        write_private_file(self.path, "text\n")
        self.assertEqual(stat.S_IMODE(os.lstat(self.directory).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.lstat(self.path).st_mode), 0o600)
        with open(self.path) as handle:
            self.assertEqual(handle.read(), "text\n")

    def test_bytes_are_written_as_given(self):
        write_private_file(self.path, b"\xff\x00raw")
        with open(self.path, "rb") as handle:
            self.assertEqual(handle.read(), b"\xff\x00raw")

    def test_a_rerun_replaces_the_contents(self):
        write_private_file(self.path, "a longer first version")
        write_private_file(self.path, "second")
        with open(self.path) as handle:
            self.assertEqual(handle.read(), "second")

    def test_an_existing_private_directory_is_accepted(self):
        os.makedirs(self.directory, mode=0o700)
        check_private_directory(self.directory)


class Refusals(PrivateFileCase):
    def test_a_symlinked_directory_is_refused(self):
        target = os.path.join(self.tmp, "planted")
        os.makedirs(target, mode=0o700)
        os.symlink(target, self.directory)
        self.assert_refused("is not a plain directory this user alone can write")
        self.assertEqual(os.listdir(target), [])

    def test_a_directory_owned_by_another_user_is_refused(self):
        os.makedirs(self.directory, mode=0o700)
        with mock.patch.object(os, "getuid", return_value=os.getuid() + 1):
            self.assert_refused(
                "is not a plain directory this user alone can write")
        self.assertEqual(os.listdir(self.directory), [])

    def test_a_group_writable_directory_is_refused(self):
        os.makedirs(self.directory, mode=0o700)
        os.chmod(self.directory, 0o770)
        self.assert_refused("is not a plain directory this user alone can write")
        self.assertEqual(os.listdir(self.directory), [])

    def test_an_other_writable_directory_is_refused(self):
        os.makedirs(self.directory, mode=0o700)
        os.chmod(self.directory, 0o707)
        self.assert_refused("is not a plain directory this user alone can write")

    def test_a_file_in_place_of_the_directory_is_refused(self):
        with open(self.directory, "w"):
            pass
        self.assert_refused("could not prepare %s" % self.directory)

    def test_a_symlink_planted_at_the_file_name_is_not_followed(self):
        os.makedirs(self.directory, mode=0o700)
        target = os.path.join(self.tmp, "victim")
        with open(target, "w") as handle:
            handle.write("untouched")
        os.symlink(target, self.path)
        self.assert_refused("could not write %s" % self.path)
        with open(target) as handle:
            self.assertEqual(handle.read(), "untouched")


if __name__ == "__main__":
    unittest.main()
