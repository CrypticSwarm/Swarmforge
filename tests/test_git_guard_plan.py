#!/usr/bin/env python3
"""Unit tests for swarmforge.gitguard's `--plan-at` mount of a layout's plan.

Run: python3 tests/test_git_guard_plan.py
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

PLAN_AT = "/plan"


class PlanCase(LayoutCase):
    plan_repository = True

    def setUp(self):
        super().setUp()
        self.root = self.path("repo")
        self.worktree = self.init(self.root, branch="main",
                                  plan=self.plan_repository)
        self.plan = os.path.join(self.root, gitguard.PLAN)
        self.warnings = []

    def mounts(self, workspace, targets=("/workspace",), plan_at=PLAN_AT):
        return gitguard.build_mounts(workspace, list(targets),
                                     warn=self.warnings.append, plan_at=plan_at)

    def assert_plan_guarded_at(self, specs, container):
        self.assertIn("%s:%s" % (self.plan, container), specs)
        for name in ("config", "hooks"):
            self.assertIn("%s/.git/%s:%s/.git/%s:ro"
                          % (self.plan, name, container, name), specs)

    def assert_only_adds_mounts(self, workspace, targets=("/workspace",),
                                plan_at=PLAN_AT):
        without = gitguard.build_mounts(workspace, list(targets))
        specs = self.mounts(workspace, targets, plan_at)
        self.assertEqual(specs[:len(without)], without)
        return specs[len(without):]


class FromAWorktree(PlanCase):
    def test_plan_is_writable_with_its_config_and_hooks_read_only(self):
        self.assert_plan_guarded_at(self.mounts(self.worktree), PLAN_AT)

    def test_it_gets_the_ordinary_checkout_guard_and_nothing_else(self):
        added = self.assert_only_adds_mounts(self.worktree)
        self.assertEqual(added, ["%s:%s" % (self.plan, PLAN_AT)]
                         + gitguard.build_mounts(self.plan, [PLAN_AT]))

    def test_without_the_option_nothing_reaches_the_plan(self):
        specs = self.mounts(self.worktree, plan_at=None)
        self.assertEqual([s for s in specs if at_or_below(source(s), self.plan)],
                         [])

    def test_a_path_overlapping_a_target_is_refused(self):
        for plan_at in ("/workspace", "/workspace/plan", "/", "/x/../workspace",
                        "//workspace"):
            with self.subTest(plan_at=plan_at):
                self.warnings.clear()
                self.assertEqual(
                    self.assert_only_adds_mounts(self.worktree, plan_at=plan_at),
                    [])
                self.assertIn("%s overlaps /workspace" % plan_at,
                              "\n".join(self.warnings))

    def add_nested_worktree(self):
        nested = os.path.join(self.plan, "nested")
        git(os.path.join(self.root, ".git"), "worktree", "add", "-q", "-b",
            "nested", nested)
        return nested

    def assert_nested_refused(self, nested):
        for workspace, targets in ((self.worktree, ("/workspace",)),
                                   (self.root, ("/a",))):
            with self.subTest(workspace=workspace):
                self.warnings.clear()
                specs = self.mounts(workspace, targets)
                self.assertEqual(
                    [s for s in specs if at_or_below(destination(s), PLAN_AT)],
                    [])
                self.assertEqual(self.assert_only_adds_mounts(workspace, targets),
                                 [])
                self.assertIn("%s is a worktree checked out in %s"
                              % (nested, self.plan), "\n".join(self.warnings))

    def test_a_layout_worktree_inside_the_plan_refuses_the_mount(self):
        self.assert_nested_refused(self.add_nested_worktree())

    def test_a_relative_gitdir_record_inside_the_plan_refuses_the_mount(self):
        nested = self.add_nested_worktree()
        record = os.path.join(self.root, ".git", "worktrees", "nested", "gitdir")
        with open(record, "w") as handle:
            handle.write(os.path.relpath(os.path.join(nested, ".git"),
                                         os.path.dirname(record)) + "\n")
        self.chdir(self.tmp)
        self.assert_nested_refused(nested)

    def test_a_stale_record_inside_the_plan_does_not_refuse(self):
        shutil.rmtree(self.add_nested_worktree())
        self.assert_plan_guarded_at(self.mounts(self.worktree), PLAN_AT)
        self.assertNotIn("is a worktree checked out in",
                         "\n".join(self.warnings))

    def test_a_path_overlapping_another_mount_is_refused(self):
        common = os.path.join(self.root, ".git")
        self.assertEqual(
            self.assert_only_adds_mounts(self.worktree, plan_at=self.root), [])
        self.assertIn("overlaps %s" % common, "\n".join(self.warnings))

    def test_a_path_docker_cannot_take_is_refused(self):
        for plan_at, reason in (("plan", "is not an absolute path"),
                                ("/pl:an", gitguard.UNSPELLABLE)):
            with self.subTest(plan_at=plan_at):
                self.warnings.clear()
                self.assertEqual(
                    self.assert_only_adds_mounts(self.worktree, plan_at=plan_at),
                    [])
                self.assertIn("%s %s" % (plan_at, reason),
                              "\n".join(self.warnings))


class AtTheRoot(PlanCase):
    targets = ("/a", "/b")

    def test_plan_is_guarded_at_each_path_that_reaches_it(self):
        specs = self.mounts(self.root, self.targets)
        for container in ("/a/plan", "/b/plan", PLAN_AT):
            self.assert_plan_guarded_at(specs, container)

    def test_nothing_but_plan_is_writable(self):
        specs = self.assert_only_adds_mounts(self.root, self.targets)
        self.assertTrue(specs)
        self.assertEqual([s for s in specs if not s.endswith(":ro")
                          and not at_or_below(source(s), self.plan)], [])


class Skipped(PlanCase):
    plan_repository = False

    def assert_skipped(self, workspace, note):
        self.warnings.clear()
        self.assertEqual(self.assert_only_adds_mounts(workspace), [])
        self.assertIn(note, "\n".join(self.warnings))

    def test_a_plain_checkout_is_no_clone_layout(self):
        origin = self.origin()
        linked = self.path("linked")
        git(origin, "worktree", "add", "-q", "-b", "other", linked)
        for workspace in (origin, linked):
            with self.subTest(workspace=workspace):
                self.assert_skipped(workspace, "%s is not part of a clone layout"
                                    % workspace)

    def test_a_directory_outside_git_is_no_clone_layout(self):
        plain = self.path("plain")
        os.makedirs(plain)
        self.assert_skipped(plain, "%s is not part of a clone layout" % plain)

    def test_a_missing_plan_from_a_worktree_and_the_root(self):
        for workspace in (self.worktree, self.root):
            with self.subTest(workspace=workspace):
                self.assert_skipped(workspace, "%s does not exist" % self.plan)

    def test_a_plan_that_is_not_its_own_repository(self):
        os.makedirs(os.path.join(self.plan, "notes"))
        self.assert_skipped(self.worktree, "not a repository of its own")


class CommandLine(PlanCase):
    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = gitguard.main(list(argv), out=out, err=err)
        return code, out.getvalue().splitlines(), err.getvalue()

    def test_the_plan_mounts_follow_the_mode_line_and_the_rest(self):
        code, lines, _ = self.main("--workspace", self.worktree, "--target",
                                   "/workspace", "--plan-at", "/plan/",
                                   "--view-mode")
        self.assertEqual(code, 0)
        self.assertEqual(lines, ["rw"] + gitguard.build_mounts(
            self.worktree, ["/workspace"], plan_at=PLAN_AT))
        self.assert_plan_guarded_at(lines, PLAN_AT)

    def test_a_skipped_plan_is_a_note_not_a_failure(self):
        shutil.rmtree(self.plan)
        code, lines, err = self.main("--workspace", self.worktree, "--target",
                                     "/workspace", "--plan-at", PLAN_AT)
        self.assertEqual(code, 0)
        self.assertEqual(lines, gitguard.build_mounts(self.worktree,
                                                      ["/workspace"]))
        self.assertIn("%s does not exist" % self.plan, err)


if __name__ == "__main__":
    if shutil.which("git") is None:
        sys.stderr.write("git is required for these tests\n")
        sys.exit(1)
    unittest.main(verbosity=2)
