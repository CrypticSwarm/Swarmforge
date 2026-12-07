#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.clone. Run: python3 tests/test_cli_clone.py"""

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

from git_fixtures import quiet
from org_fixtures import OrgCase

from swarmforge import cli
from swarmforge import orgs
from swarmforge import worktrees


class CloneCase(unittest.TestCase):
    """The layout work is faked out; what is under test is the wiring.

    The fakes go on `swarmforge.worktrees`, the module that owns these names,
    not on the command module that imported it: `cli.clone` reaches them
    through the module object, so one fake covers every caller.
    """

    def setUp(self):
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.calls = []

    def main(self, argv):
        return cli.main(argv, out=self.out, err=self.err)

    def fake_clone(self, result="/repos/r/main", error=None, note=None):
        def clone(url, dest, branch=None, warn=None):
            self.calls.append((url, dest, branch))
            if error is not None:
                raise error
            if note is not None:
                warn(note)
            return result
        return mock.patch.object(worktrees, "clone", clone)

    def fake_guess(self, result="guessed"):
        def guess_clone_dir(url):
            self.calls.append(("guess", url))
            return result
        return mock.patch.object(worktrees, "guess_clone_dir", guess_clone_dir)


class ArgumentTests(CloneCase):
    def test_path_defaults_to_the_name_git_would_pick(self):
        with self.fake_guess("r"), self.fake_clone():
            self.assertEqual(self.main(["clone", "git@host:o/r.git"]), 0)
        self.assertEqual(self.calls,
                         [("guess", "git@host:o/r.git"), ("git@host:o/r.git", "r", None)])

    def test_an_explicit_path_is_used_as_given(self):
        with self.fake_guess(), self.fake_clone():
            self.assertEqual(self.main(["clone", "https://h/o/r", "work/r"]), 0)
        self.assertEqual(self.calls, [("https://h/o/r", "work/r", None)])

    def test_branch_is_passed_through(self):
        with self.fake_guess("r"), self.fake_clone():
            self.assertEqual(
                self.main(["clone", "https://h/o/r", "--branch", "release"]), 0)
        self.assertEqual(self.calls[-1], ("https://h/o/r", "r", "release"))

    def test_url_is_required(self):
        self.assertEqual(self.main(["clone"]), 2)
        self.assertIn("usage: swarmforge clone", self.err.getvalue())

    def test_an_empty_argument_is_a_usage_error(self):
        """Empty is not a URL, a directory or a branch; git would take it as one."""
        for argv in (["clone", ""],
                     ["clone", "https://h/o/r", ""],
                     ["clone", "https://h/o/r", "--branch", ""]):
            with self.subTest(argv=argv):
                self.err = io.StringIO()
                self.assertEqual(self.main(argv), 2)
                self.assertIn("must not be empty", self.err.getvalue())
        self.assertEqual(self.calls, [])

    def test_help_names_the_default_for_path(self):
        self.assertEqual(self.main(["clone", "--help"]), 0)
        self.assertIn("the name git would pick", " ".join(self.out.getvalue().split()))


class OutputTests(CloneCase):
    def test_the_worktree_path_is_printed(self):
        with self.fake_guess("r"), self.fake_clone("/repos/r/main"):
            self.assertEqual(self.main(["clone", "https://h/o/r"]), 0)
        self.assertEqual(self.out.getvalue(), "/repos/r/main\n")
        self.assertEqual(self.err.getvalue(), "")

    def test_a_skipped_plan_is_noted_on_err_alone(self):
        with self.fake_guess("r"), \
                self.fake_clone("/repos/r/plan", note="plan skipped"):
            self.assertEqual(self.main(["clone", "https://h/o/r"]), 0)
        self.assertEqual(self.out.getvalue(), "/repos/r/plan\n")
        self.assertEqual(self.err.getvalue(), "swarmforge: plan skipped\n")

    def test_a_git_failure_is_one_line_on_err(self):
        error = worktrees.GitError("git fetch origin: repository not found")
        with self.fake_guess("r"), self.fake_clone(error=error):
            self.assertEqual(self.main(["clone", "https://h/o/r"]), 1)
        self.assertEqual(self.out.getvalue(), "")
        self.assertEqual(self.err.getvalue(),
                         "swarmforge: git fetch origin: repository not found\n")

    def test_a_refused_destination_is_one_line_on_err(self):
        error = worktrees.LayoutError("/repos/r already exists")
        with self.fake_guess("r"), self.fake_clone(error=error):
            self.assertEqual(self.main(["clone", "https://h/o/r"]), 1)
        self.assertEqual(self.out.getvalue(), "")
        self.assertIn("/repos/r already exists", self.err.getvalue())

    def test_a_url_with_no_directory_name_is_one_line_on_err(self):
        """`guess_clone_dir` refuses rather than creating a nameless directory."""
        self.assertEqual(self.main(["clone", "/"]), 1)
        self.assertEqual(self.out.getvalue(), "")
        self.assertIn("swarmforge: ", self.err.getvalue())


class OrgTests(OrgCase):
    """Real clones of a local remote, listed in orgs in a scratch user layer."""

    def setUp(self):
        super().setUp()
        self.url = "file://" + self.origin()
        self.acme = self.write("acme.yaml", "root: /r\n")
        self.out = io.StringIO()
        self.err = io.StringIO()

    def main(self, *argv):
        with quiet():
            return cli.main(["clone", self.url] + list(argv), out=self.out, err=self.err)

    def test_the_clone_is_listed_under_its_root_named_for_path(self):
        dest = self.path("code", "svc")
        self.assertEqual(self.main(dest, "--org", "acme"), 0)
        self.assertEqual(self.out.getvalue(), os.path.join(dest, "main") + "\n")
        self.assertEqual(orgs.load("acme", self.acme).repos, {"svc": dest})
        self.assertEqual(worktrees.find_repository(os.path.join(dest, "main")).root, dest)

    def test_refusals_come_before_anything_is_cloned(self):
        self.write("other.yaml", "repos:\n  web: %s\n  old: %s\n"
                   % (self.path("taken"), self.path("svc3", "main")))
        self.write("acme.yaml", "repos:\n  svc: /elsewhere\n")
        self.write("inline.yaml", "repos: ~\n")
        cases = [
            ("nope", self.path("api"), r"no org 'nope'"),
            ("acme", self.path("svc"), r"repos\.svc is already /elsewhere"),
            ("acme", self.path("taken"), r"repos\.web already lists a checkout"),
            ("acme", self.path("svc3"), r"repos\.old already lists a checkout"),
            ("acme", self.path("my.repo"), r"repo name 'my\.repo' .*choose another PATH"),
            ("acme", self.path("it's \"q\"", "api"), "both quote kinds"),
            ("inline", self.path("api"), "repos has an inline value"),
        ]
        for org, dest, message in cases:
            with self.subTest(org=org, dest=dest):
                self.err = io.StringIO()
                self.assertEqual(self.main(dest, "--org", org), 1)
                self.assertRegex(self.err.getvalue(), message)
                self.assertFalse(os.path.lexists(dest))

    def test_a_listing_that_fails_after_cloning_keeps_the_clone(self):
        dest = self.path("svc")
        with mock.patch.object(orgs, "_replace",
                               side_effect=orgs.OrgError("acme.yaml: busy")):
            self.assertEqual(self.main(dest, "--org", "acme"), 1)
        self.assertEqual(self.err.getvalue(), "swarmforge: %s was cloned but not "
                         "listed in org acme: acme.yaml: busy\n" % dest)
        self.assertTrue(os.path.isdir(os.path.join(dest, "main")))

    def test_without_org_no_org_file_is_touched(self):
        dest = self.path("svc")
        self.assertEqual(self.main(dest), 0)
        self.assertEqual(self.out.getvalue(), os.path.join(dest, "main") + "\n")
        with open(self.acme, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "root: /r\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
