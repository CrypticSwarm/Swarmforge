#!/usr/bin/env python3
"""Unit tests for swarmforge.workspace.

Run: python3 tests/test_workspace.py
"""

import io
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge import workspace
from swarmforge.workspace import Kind, Workspace

from git_fixtures import LayoutCase, git


class ResolveCase(LayoutCase):
    def directory(self, *parts):
        path = self.path(*parts)
        os.makedirs(path, exist_ok=True)
        return path

    def link(self, name, target):
        path = self.path(name)
        os.symlink(target, path)
        return path

    def assert_resolves(self, directory, kind, root, repository=None):
        """`directory` gives a writable `root`, its own repository unless named."""
        self.assertEqual(workspace.resolve(directory),
                         Workspace(kind, root, False, repository or root, ()))


class OutsideGit(ResolveCase):
    def test_the_directory_is_its_own_writable_root(self):
        plain = self.directory("plain")
        self.assert_resolves(plain, Kind.OUTSIDE_GIT, plain)

    def test_a_subdirectory_is_its_own_root(self):
        sub = self.directory("plain", "sub")
        self.assert_resolves(sub, Kind.OUTSIDE_GIT, sub)

    def test_a_symlinked_path_is_kept_as_given(self):
        link = self.link("link", self.directory("plain"))
        self.assert_resolves(link, Kind.OUTSIDE_GIT, link)


class Checkout(ResolveCase):
    def setUp(self):
        super().setUp()
        self.checkout = self.origin()

    def test_the_checkout_is_the_writable_root(self):
        self.assert_resolves(self.checkout, Kind.CHECKOUT, self.checkout)

    def test_a_subdirectory_resolves_to_the_top_level(self):
        sub = self.directory("origin", "src", "deep")
        self.assert_resolves(sub, Kind.CHECKOUT, self.checkout)

    def test_a_symlinked_path_resolves_to_the_real_top_level(self):
        self.directory("origin", "src")
        link = self.link("link", self.checkout)
        self.assert_resolves(os.path.join(link, "src"), Kind.CHECKOUT,
                             self.checkout)

    def test_a_linked_worktree_is_a_checkout_of_its_own(self):
        linked = self.path("linked")
        git(self.checkout, "worktree", "add", "-q", "-b", "side", linked)
        self.assert_resolves(self.directory("linked", "src"), Kind.CHECKOUT,
                             linked)

    def test_an_exported_repository_does_not_move_the_root(self):
        other = self.origin(name="other")
        plain = self.directory("plain")
        sub = self.directory("origin", "src")
        with mock.patch.dict(os.environ, GIT_DIR=os.path.join(other, ".git"),
                             GIT_WORK_TREE=other):
            self.assertEqual(workspace.resolve(sub).root, self.checkout)
            self.assertEqual(workspace.resolve(plain).root, plain)


class CloneLayout(ResolveCase):
    def setUp(self):
        super().setUp()
        self.root = self.path("repo")
        self.init(self.root, branch="main")
        self.plan = os.path.join(self.root, "plan")
        self.main = os.path.join(self.root, "main")

    def test_the_root_is_a_read_only_view_with_plan_its_repository(self):
        self.assertEqual(workspace.resolve(self.root),
                         Workspace(Kind.CLONE_ROOT, self.root, True, self.plan, ()))

    def test_without_plan_the_root_has_no_repository(self):
        root = self.path("bare")
        self.init(root, branch="main", plan=False)
        self.assertEqual(workspace.resolve(root),
                         Workspace(Kind.CLONE_ROOT, root, True, None, ()))

    def test_reports_from_the_guard_reach_warn(self):
        root = self.path("bare")
        self.init(root, branch="main", plan=False)
        os.mkdir(os.path.join(root, "plan"))
        warnings = []
        self.assertIsNone(workspace.resolve(root, warnings.append).repository)
        self.assertIn("is not a repository of its own", "".join(warnings))

    def test_a_symlinked_root_is_kept_as_given(self):
        link = self.link("link", self.root)
        self.assertEqual(workspace.resolve(link),
                         Workspace(Kind.CLONE_ROOT, link, True, self.plan, ()))

    def test_a_directory_no_worktree_holds_is_its_own_writable_root(self):
        notes = self.directory("repo", "notes")
        self.assert_resolves(notes, Kind.CLONE_WORKTREE, notes)

    def test_a_worktree_is_its_own_writable_root(self):
        self.assert_resolves(self.main, Kind.CLONE_WORKTREE, self.main)

    def test_a_worktree_subdirectory_resolves_to_the_worktree(self):
        sub = self.directory("repo", "main", "src")
        self.assert_resolves(sub, Kind.CLONE_WORKTREE, self.main)

    def test_a_symlinked_worktree_path_resolves_to_the_real_worktree(self):
        link = self.link("link", self.root)
        self.assert_resolves(os.path.join(link, "main"), Kind.CLONE_WORKTREE,
                             self.main)

    def test_plan_is_a_checkout_of_its_own(self):
        sub = self.directory("repo", "plan", "notes")
        self.assert_resolves(sub, Kind.CHECKOUT, self.plan)


class Command(ResolveCase):
    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        return workspace.main(argv, out, err), out.getvalue(), err.getvalue()

    def test_it_prints_the_root(self):
        checkout = self.origin()
        sub = self.directory("origin", "src")
        self.assertEqual(self.run_main([sub]), (0, checkout + "\n", ""))

    def test_naming_no_directory_is_a_usage_error(self):
        for argv in ([], [""], ["a", "b"]):
            code, out, err = self.run_main(argv)
            self.assertEqual((code, out), (2, ""), argv)
            self.assertIn("usage", err, argv)


if __name__ == "__main__":
    unittest.main()
