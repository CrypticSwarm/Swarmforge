#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.org. Run: python3 tests/test_cli_org.py"""

import io
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the command's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarmforge import cli
from swarmforge import orgs


class OrgCommandCase(unittest.TestCase):
    """The file edits are faked out on `swarmforge.orgs`; what is under test is the wiring."""

    def setUp(self):
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.calls = []

        def add_repo(env, org, path, name=None):
            self.calls.append(("add", env is os.environ, org, path, name))
            return name or "api", "/code/api"

        def remove_repo(env, org, name):
            self.calls.append(("remove", env is os.environ, org, name))

        for name, fake in (("add_repo", add_repo), ("remove_repo", remove_repo)):
            patch = mock.patch.object(orgs, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, argv):
        return cli.main(argv, out=self.out, err=self.err)


class RepoTests(OrgCommandCase):
    def test_add_prints_the_name_and_root(self):
        self.assertEqual(self.main(["org", "repo", "add", "acme", "~/api"]), 0)
        self.assertEqual(self.main(["org", "repo", "add", "b", ".", "--name", "svc"]), 0)
        self.assertEqual(self.calls, [("add", True, "acme", "~/api", None),
                                      ("add", True, "b", ".", "svc")])
        self.assertEqual(self.out.getvalue(), "api: /code/api\nsvc: /code/api\n")

    def test_remove_prints_nothing(self):
        self.assertEqual(self.main(["org", "repo", "remove", "acme", "api"]), 0)
        self.assertEqual(self.calls, [("remove", True, "acme", "api")])
        self.assertEqual(self.out.getvalue(), "")

    def test_an_org_failure_is_one_line_and_exit_1(self):
        with mock.patch.object(orgs, "remove_repo",
                               side_effect=orgs.OrgError("/o/acme.yaml: no repo 'x'")):
            self.assertEqual(self.main(["org", "repo", "remove", "acme", "x"]), 1)
        self.assertEqual(self.err.getvalue(), "swarmforge: /o/acme.yaml: no repo 'x'\n")

    def test_missing_or_empty_arguments_are_usage_errors(self):
        for argv in (["org"], ["org", "repo"], ["org", "repo", "add", "acme"],
                     ["org", "repo", "add", "acme", ""],
                     ["org", "repo", "add", "acme", ".", "--name", ""],
                     ["org", "repo", "remove", "acme"]):
            with self.subTest(argv=argv):
                self.err = io.StringIO()
                self.assertEqual(self.main(argv), 2)
                self.assertIn("usage: swarmforge org", self.err.getvalue())
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
