#!/usr/bin/env python3
"""Unit tests for swarmforge.gitguard at the root of a `swarmforge init` layout.

Run: python3 tests/test_git_guard_clone_root.py
"""

import io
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

from git_fixtures import LayoutCase, at_or_below, destination, git, source

TARGETS = ("/a", "/b")


def covering_spec(specs, container_path):
    """The spec deciding `container_path`'s mode: the deepest one above it."""
    above = [spec for spec in specs
             if at_or_below(container_path, destination(spec))]
    return max(above, key=lambda spec: len(destination(spec)), default=None)


class CloneRootCase(LayoutCase):
    branch = "main"

    def setUp(self):
        super().setUp()
        self.root = self.path("repo")
        self.init(self.root, branch=self.branch, plan=False)
        self.common = os.path.join(self.root, ".git")
        self.plan = os.path.join(self.root, "plan")
        self.warnings = []

    def mounts(self, workspace=None, targets=TARGETS):
        return gitguard.build_mounts(workspace or self.root, list(targets),
                                     warn=self.warnings.append)

    def add_worktree(self, name):
        git(self.common, "worktree", "add", "-q", "-b", name,
            os.path.join(self.root, name))

    def assert_git_dir_read_only_and_alone(self, specs):
        for target in TARGETS:
            git_dir = target + "/.git"
            self.assertIn("%s:%s:ro" % (self.common, git_dir), specs)
            self.assertEqual(
                [s for s in specs if gitguard.is_inside(destination(s), git_dir)],
                [])
        self.assertEqual(
            [s for s in specs if gitguard.is_inside(source(s), self.common)
             or (source(s) == self.common and not s.endswith(":ro"))], [])

    def assert_no_repository(self, specs):
        self.assertIsNone(gitguard.workspace_layout(self.root).repository)
        self.assert_git_dir_read_only_and_alone(specs)
        self.assertEqual([s for s in specs if not s.endswith(":ro")], [])


class WithoutPlan(CloneRootCase):
    def test_the_git_dir_is_read_only_with_nothing_under_it(self):
        self.add_worktree("topic")
        git(os.path.join(self.root, "main"), "-c", "protocol.file.allow=always",
            "submodule", "add", "-q", self.origin(), "sub")
        self.assertTrue(os.path.isdir(
            os.path.join(self.common, "worktrees", "main", "modules", "sub")))
        specs = self.mounts()
        self.assert_no_repository(specs)
        self.assertEqual(self.warnings, [])

    def test_checkouts_are_bound_read_only_with_their_pointers(self):
        self.add_worktree("topic")
        specs = self.mounts()
        for target in TARGETS:
            for name in ("main", "topic"):
                checkout = os.path.join(self.root, name)
                self.assertIn("%s:%s/%s:ro" % (checkout, target, name), specs)
                self.assertIn("%s/.git:%s/%s/.git:ro"
                              % (checkout, target, name), specs)

    def test_the_repo_stays_bare_and_its_worktrees_stay_checkouts(self):
        self.mounts()
        self.assertTrue(os.path.isfile(os.path.join(self.common, "commondir")))
        self.assertEqual(git(self.root, "rev-parse", "--is-bare-repository"),
                         "true")
        self.assertEqual(git(os.path.join(self.root, "main"), "rev-parse",
                             "--is-bare-repository"), "false")
        self.assertEqual(self.warnings, [])

    def test_a_worktree_added_after_launch_is_left_to_the_view(self):
        specs = self.mounts()
        self.add_worktree("later")
        for target in TARGETS:
            self.assertEqual(
                covering_spec(specs, target + "/.git/worktrees/later/config"),
                "%s:%s/.git:ro" % (self.common, target))
            self.assertIsNone(covering_spec(specs, target + "/later/.git"))

    def test_a_worktree_session_keeps_its_writable_git_dir(self):
        mounts = self.mounts(os.path.join(self.root, "main"), ("/workspace",))
        self.assertIn("%s:%s" % (self.common, self.common), mounts)
        self.assertIn("%s/worktrees/main:%s/worktrees/main"
                      % (self.common, self.common), mounts)

    def test_an_ignored_core_bare_is_not_a_clone_root(self):
        # Without the extension git ignores `config.worktree`, so `.git` is a checkout's.
        git(self.common, "config", "--unset", "extensions.worktreeConfig")
        self.assertIn("%s:/a/.git" % self.common, self.mounts())


class WithPlan(CloneRootCase):
    def setUp(self):
        super().setUp()
        git(self.root, "init", "-q", self.plan)
        self.add_worktree("topic")

    def test_plan_is_writable_with_its_config_and_hooks_read_only(self):
        specs = self.mounts()
        for target in TARGETS:
            self.assertIn("%s:%s/plan" % (self.plan, target), specs)
            for name in ("config", "hooks"):
                self.assertIn("%s/.git/%s:%s/plan/.git/%s:ro"
                              % (self.plan, name, target, name), specs)

    def test_plan_gets_the_ordinary_checkout_guard(self):
        plan_targets = [target + "/plan" for target in TARGETS]
        ordinary = gitguard.build_mounts(self.plan, plan_targets)
        specs = self.mounts()
        self.assertEqual(
            [s for s in specs
             if any(gitguard.is_inside(destination(s), t) for t in plan_targets)],
            ordinary)

    def test_nothing_but_plan_is_writable(self):
        specs = self.mounts()
        self.assert_git_dir_read_only_and_alone(specs)
        self.assertEqual([s for s in specs if not s.endswith(":ro")
                          and not at_or_below(source(s), self.plan)], [])
        self.assertEqual(self.warnings, [])

    def test_a_worktree_added_after_launch_gets_no_spec_of_its_own(self):
        specs = self.mounts()
        self.add_worktree("later")
        self.assertIsNone(covering_spec(specs, "/a/later/.git"))


class PlanIsAWorktree(CloneRootCase):
    """`init --branch plan` checks the default branch out where `plan` goes."""

    branch = "plan"

    def test_it_is_no_repository_and_the_clash_is_named_once(self):
        self.assert_no_repository(self.mounts())
        self.assertEqual(len(self.warnings), 1, self.warnings)
        self.assertIn("a default branch named plan", self.warnings[0])


class PlanHoldsAWorktree(PlanIsAWorktree):
    """`init --branch plan/x` checks the default branch out under `plan`."""

    branch = "plan/x"

    def test_it_is_no_repository_and_the_clash_is_named_once(self):
        super().test_it_is_no_repository_and_the_clash_is_named_once()
        self.assertIn("a default branch named plan/x", self.warnings[0])


class PlanIsNotItsOwnRepository(CloneRootCase):
    """Whatever the session leaves at `plan`, it never reaches another git dir."""

    def other(self):
        return os.path.join(self.origin(name="other"), ".git")

    def refused(self):
        specs = self.mounts()
        self.assert_no_repository(specs)
        self.assertEqual(len(self.warnings), 1, self.warnings)
        return self.warnings[0]

    def test_a_git_dir_without_head(self):
        git(self.root, "init", "-q", self.plan)
        os.remove(os.path.join(self.plan, ".git", "HEAD"))
        self.assertIn("not a repository of its own", self.refused())

    def test_an_empty_git_dir(self):
        os.makedirs(os.path.join(self.plan, ".git"))
        self.refused()

    def test_a_commondir_aimed_at_the_root(self):
        git(self.root, "init", "-q", self.plan)
        with open(os.path.join(self.plan, ".git", "commondir"), "w") as handle:
            handle.write("../../.git\n")
        self.refused()

    def test_plan_as_a_symlink(self):
        os.symlink(os.path.dirname(self.other()), self.plan)
        self.refused()

    def test_its_git_dir_as_a_symlink(self):
        os.makedirs(self.plan)
        os.symlink(self.other(), os.path.join(self.plan, ".git"))
        self.refused()

    def test_its_git_dir_as_a_file(self):
        os.makedirs(self.plan)
        with open(os.path.join(self.plan, ".git"), "w") as handle:
            handle.write("gitdir: %s\n" % self.other())
        self.refused()

    def test_a_worktree_on_another_branch_names_no_default_branch(self):
        git(self.common, "worktree", "add", "-q", "-b", "topic", self.plan)
        warning = self.refused()
        self.assertIn("linked worktree", warning)
        self.assertNotIn("default branch", warning)


class WorkspaceLayout(CloneRootCase):
    def test_a_clone_root_is_a_read_only_view_with_plan_as_its_repository(self):
        git(self.root, "init", "-q", self.plan)
        self.assertEqual(gitguard.workspace_layout(self.root),
                         (self.root, self.plan, True))

    def test_a_clone_root_without_plan_has_no_repository(self):
        self.assertEqual(gitguard.workspace_layout(self.root),
                         (self.root, None, True))

    def test_a_plan_without_its_own_git_dir_is_reported(self):
        os.makedirs(self.plan)
        layout = gitguard.workspace_layout(self.root, self.warnings.append)
        self.assertIsNone(layout.repository)
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("not a repository of its own", self.warnings[0])

    def test_anything_else_is_its_own_writable_view_and_repository(self):
        plain = self.path("plain")
        os.makedirs(plain)
        for workspace in (os.path.join(self.root, "main"), self.origin(), plain):
            with self.subTest(workspace=workspace):
                self.assertEqual(gitguard.workspace_layout(workspace),
                                 (workspace, workspace, False))


class ViewModeOption(CloneRootCase):
    def main(self, workspace):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--workspace", workspace, "--target", "/a", "--target", "/b",
                "--view-mode"]
        self.assertEqual(gitguard.main(argv, out=out, err=err), 0)
        return out.getvalue().splitlines(), err.getvalue()

    def test_the_mode_line_precedes_the_mounts(self):
        for workspace, mode in ((self.root, "ro"), (self.origin(), "rw")):
            with self.subTest(workspace=workspace):
                lines, _ = self.main(workspace)
                self.assertEqual(lines, [mode] + gitguard.build_mounts(
                    workspace, list(TARGETS)))

    def test_a_plan_worktree_is_reported_once(self):
        git(self.common, "worktree", "add", "-q", "-b", "plan", self.plan)
        _, err = self.main(self.root)
        self.assertEqual(err.count(self.plan), 1, err)
        self.assertNotIn("default branch", err)


if __name__ == "__main__":
    if shutil.which("git") is None:
        sys.stderr.write("git is required for these tests\n")
        sys.exit(1)
    unittest.main(verbosity=2)
