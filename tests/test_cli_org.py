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

from org_fixtures import OrgCase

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

        def create(env, name, **settings):
            self.calls.append(("create", env is os.environ, name, settings))
            return "/orgs/%s.yaml" % name

        for name, fake in (("add_repo", add_repo), ("remove_repo", remove_repo),
                           ("create", create)):
            patch = mock.patch.object(orgs, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, argv):
        return cli.main(argv, out=self.out, err=self.err)


class AddTests(OrgCommandCase):
    def test_settings_are_split_at_the_first_equals_and_the_file_printed(self):
        self.assertEqual(self.main([
            "org", "add", "--name", "acme", "--path", "~/cfg",
            "--data-dir", "claude", "--data-dir", "opencode=~/a=b",
            "--repo", "api", "--repo", "web=~/w=x"]), 0)
        self.assertEqual(self.main(["org", "add", "--name", "solo"]), 0)
        self.assertEqual(self.calls, [
            ("create", True, "acme", {
                "root": "~/cfg",
                "data_dirs": [("claude", None), ("opencode", "~/a=b")],
                "repos": [(None, "api"), ("web", "~/w=x")]}),
            ("create", True, "solo", {"root": None, "data_dirs": [], "repos": []})])
        self.assertEqual(self.out.getvalue(), "/orgs/acme.yaml\n/orgs/solo.yaml\n")

    def test_missing_or_empty_settings_are_usage_errors(self):
        for extra in (["--name", ""], ["--path", ""], ["--data-dir", "claude="],
                      ["--data-dir", "=/d"], ["--repo", "api="], ["--repo", "=api"],
                      ["--repo", ""]):
            with self.subTest(extra=extra):
                self.err = io.StringIO()
                argv = ["org", "add"] + (extra if extra[0] == "--name"
                                         else ["--name", "acme"] + extra)
                self.assertEqual(self.main(argv), 2)
                self.assertIn("usage: swarmforge org add", self.err.getvalue())
        self.assertEqual(self.main(["org", "add"]), 2)
        self.assertEqual(self.calls, [])


class AddFileTests(OrgCase):
    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, HOME=self.path("home")):
            code = cli.main(["org", "add", "--name", "acme"] + list(argv),
                            out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_the_created_file_is_printed_and_never_overwritten(self):
        repo = self.origin(name="api")
        code, out, _ = self.main("--data-dir", "grok", "--repo", "svc=" + repo)
        self.assertEqual(code, 0)
        file = out.strip()
        self.assertEqual(orgs.load("acme", file), orgs.Org(
            "acme", file, repos={"svc": repo}, harnesses={
                "grok": {"data_dir": self.path("home", ".local", "share", "grok-acme")}}))
        code, out, err = self.main("--path", self.tmp)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("acme.yaml: org acme already exists", err)
        self.assertIsNone(orgs.load("acme", file).root)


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
