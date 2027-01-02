#!/usr/bin/env python3
"""Tests for swarmforge.atomicfile.

Run: python3 tests/test_atomicfile.py
"""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarmforge.atomicfile import replace_file


class ReplaceFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="swarmforge-atomicfile-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "file.md")

    def read_bytes(self, path):
        with open(path, "rb") as handle:
            return handle.read()

    def test_the_text_is_written_as_utf8_without_newline_translation(self):
        replace_file(self.path, "caf\xe9\r\n")
        self.assertEqual(self.read_bytes(self.path), b"caf\xc3\xa9\r\n")

    def test_a_named_mode_is_applied_and_none_leaves_the_file_private(self):
        replace_file(self.path, "a", mode=0o644)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o644)
        replace_file(self.path, "b")
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_a_symlink_is_replaced_and_its_target_left_alone(self):
        target = os.path.join(self.tmp, "target")
        replace_file(target, "target")
        os.symlink(target, self.path)
        replace_file(self.path, "new")
        self.assertFalse(os.path.islink(self.path))
        self.assertEqual(self.read_bytes(self.path), b"new")
        self.assertEqual(self.read_bytes(target), b"target")

    def test_surrogateescape_writes_back_the_bytes_it_read(self):
        replace_file(self.path, "caf\udce9", errors="surrogateescape")
        self.assertEqual(self.read_bytes(self.path), b"caf\xe9")

    def test_a_failed_write_leaves_the_original_and_no_temporary_file(self):
        replace_file(self.path, "original")
        with self.assertRaises(UnicodeEncodeError):
            replace_file(self.path, "caf\udce9")
        self.assertEqual(self.read_bytes(self.path), b"original")
        self.assertEqual(os.listdir(self.tmp), ["file.md"])

    def test_an_interrupted_write_is_cleaned_up_and_reraised(self):
        replace_file(self.path, "original")
        with mock.patch("os.chmod", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                replace_file(self.path, "new", mode=0o644)
        self.assertEqual(self.read_bytes(self.path), b"original")
        self.assertEqual(os.listdir(self.tmp), ["file.md"])

    def test_a_failed_rename_leaves_no_temporary_file(self):
        with mock.patch("os.replace", side_effect=OSError("refused")):
            with self.assertRaises(OSError):
                replace_file(self.path, "text")
        self.assertEqual(os.listdir(self.tmp), [])


if __name__ == "__main__":
    unittest.main()
