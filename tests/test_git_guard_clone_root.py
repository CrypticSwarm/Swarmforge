#!/usr/bin/env python3
"""Unit tests for swarmforge.gitguard at the root of a `swarmforge init` layout.

Run: python3 tests/test_git_guard_clone_root.py
"""

import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the guard's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge import gitguard

from git_fixtures import LayoutCase, git


def destination(spec):
    return spec.split(":")[1]


def covering_spec(specs, container_path):
    """The spec deciding `container_path`'s mode: the deepest one above it."""
    above = [spec for spec in specs
             if container_path == destination(spec)
             or gitguard.is_inside(container_path, destination(spec))]
    return max(above, key=lambda spec: len(destination(spec)), default=None)


class CloneRoot(LayoutCase):
    """A session at `repo/`, beside the worktrees, gets `repo/.git` read-only."""

    def setUp(self):
        super().setUp()
        self.root = self.path("repo")
        self.init(self.root, branch="main")
        self.common = os.path.join(self.root, ".git")

    def mounts(self, workspace=None, targets=("/workspace",)):
        return gitguard.build_mounts(workspace or self.root, list(targets))

    def add_worktree(self, name):
        git(self.common, "worktree", "add", "-q", "-b", name,
            os.path.join(self.root, name))

    def test_every_target_gets_the_read_only_git_dir(self):
        mounts = self.mounts(targets=("/a", "/b"))
        for target in ("/a", "/b"):
            self.assertIn("%s:%s/.git:ro" % (self.common, target), mounts)

    def test_no_writable_mount_sits_below_the_git_dir(self):
        self.add_worktree("topic")
        writable = [spec for spec in self.mounts(targets=("/a", "/b"))
                    if not spec.endswith(":ro")
                    and any(gitguard.is_inside(destination(spec), git_dir)
                            for git_dir in ("/a/.git", "/b/.git"))]
        self.assertEqual(writable, [])

    def test_no_writable_mount_sits_over_a_submodule_git_dir(self):
        checkout = os.path.join(self.root, "main")
        git(checkout, "-c", "protocol.file.allow=always", "submodule", "add",
            "-q", self.origin(), "sub")
        module = os.path.join(self.common, "worktrees", "main", "modules", "sub")
        self.assertTrue(os.path.isdir(module))
        writable = [spec for spec in self.mounts()
                    if not spec.endswith(":ro")
                    and (destination(spec) == "/workspace/.git"
                         or gitguard.is_inside(destination(spec),
                                               "/workspace/.git"))]
        self.assertEqual(writable, [])

    def test_a_worktree_added_after_launch_is_read_only(self):
        mounts = self.mounts()
        self.add_worktree("later")
        for path in ("", "/config.worktree", "/commondir"):
            container = "/workspace/.git/worktrees/later" + path
            spec = covering_spec(mounts, container)
            self.assertTrue(spec.endswith(":ro"), (container, spec))

    def test_checkouts_stay_writable_with_read_only_pointers(self):
        self.add_worktree("topic")
        mounts = self.mounts()
        for name in ("main", "topic"):
            checkout = os.path.join(self.root, name)
            self.assertIn("%s:/workspace/%s" % (checkout, name), mounts)
            self.assertIn("%s/.git:/workspace/%s/.git:ro" % (checkout, name),
                          mounts)
            spec = covering_spec(mounts, "/workspace/%s/src.py" % name)
            self.assertFalse(spec.endswith(":ro"), spec)

    def test_a_worktree_session_keeps_its_writable_git_dir(self):
        # Commits happen there, so only the root gets the read-only git dir.
        mounts = self.mounts(os.path.join(self.root, "main"))
        self.assertIn("%s:%s" % (self.common, self.common), mounts)
        self.assertIn("%s/worktrees/main:%s/worktrees/main"
                      % (self.common, self.common), mounts)

    def test_an_ignored_core_bare_is_not_a_clone_root(self):
        # Without the extension git ignores `config.worktree`, so `.git` is a checkout's.
        git(self.common, "config", "--unset", "extensions.worktreeConfig")
        self.assertIn("%s:/workspace/.git" % self.common, self.mounts())


if __name__ == "__main__":
    if shutil.which("git") is None:
        sys.stderr.write("git is required for these tests\n")
        sys.exit(1)
    unittest.main(verbosity=2)
