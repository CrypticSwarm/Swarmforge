#!/usr/bin/env python3
"""Tests for swarmforge.gitenv.

Run: python3 tests/test_gitenv.py
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge.gitenv import git_output

from git_fixtures import GIT_ENV, git


class GitOutput(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="swarmforge-gitenv-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        git(self.tmp, "init", "-q", "-b", "trunk", self.repo)

    def test_an_exported_git_dir_does_not_pick_the_repository(self):
        other = os.path.join(self.tmp, "other")
        git(self.tmp, "init", "-q", "-b", "elsewhere", other)
        with mock.patch.dict(os.environ, {"GIT_DIR": other + "/.git"}):
            self.assertEqual(
                git_output(self.repo, "symbolic-ref", "--short", "HEAD"), "trunk")

    def test_options_reach_git_ahead_of_the_command(self):
        self.assertEqual(
            git_output(self.repo, "config", "--get", "probe.value",
                       options=("-c", "probe.value=set")), "set")

    def test_output_that_is_not_utf8_is_read_as_errors_says(self):
        subprocess.run(
            [b"git", b"-C", os.fsencode(self.repo), b"symbolic-ref", b"HEAD",
             b"refs/heads/caf\xe9"], check=True, env=GIT_ENV)
        self.assertEqual(
            git_output(self.repo, "symbolic-ref", "--short", "HEAD",
                       errors="replace"), "caf�")

    def test_a_failed_command_is_none(self):
        missing = os.path.join(self.tmp, "missing")
        self.assertIsNone(git_output(missing, "rev-parse", "--git-dir"))


if __name__ == "__main__":
    unittest.main()
