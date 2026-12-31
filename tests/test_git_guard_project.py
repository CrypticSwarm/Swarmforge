#!/usr/bin/env python3
"""Unit tests for swarmforge.gitguard in a project: `--repo`, repeated, and `--project`.

Run: python3 tests/test_git_guard_project.py
"""

import io
import os
import shutil
import subprocess
import unittest
from unittest import mock

from git_fixtures import GIT_ENV, at_or_below, destination, git, plan_mounts, source
from org_fixtures import OrgCase

from swarmforge import gitguard

REPOS = ("api", "web")
TARGETS = ("/a", "/b")
PLAN_AT = "/plan"


class ProjectWorkspaceCase(OrgCase):
    def setUp(self):
        super().setUp()
        self.use_scratch_temp_dir()
        self.shop = self.path("shop")
        self.lay_out_project(
            self.shop, {name: self.origin(name=name) for name in REPOS})
        self.ws = self.add_workspace(self.shop, "ws", REPOS)
        self.other = self.add_workspace(self.shop, "other", REPOS)
        self.plan = os.path.join(self.shop, gitguard.PLAN)

    def mounts(self, repos=REPOS, warn=None, targets=("/workspace",), **options):
        return gitguard.build_mounts(
            self.ws, list(targets), warn=warn, worktree_at="/workspace",
            repos=[os.path.join(self.ws, name) for name in repos], **options)

    def nest_in_plan(self):
        """A worktree of web checked out at plan/nested."""
        self.add_workspace(self.shop, os.path.join(gitguard.PLAN, "nested"), ("web",))
        return os.path.join(self.plan, "nested", "web")

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = gitguard.main(
            ["--workspace", self.ws, "--target", "/workspace"] + list(argv),
            out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def admin(self, workspace, name):
        """The worktree git dir of repo `name` in `workspace`."""
        return gitguard.git_dir_of(os.path.join(workspace, name))


class Guarded(ProjectWorkspaceCase):
    def test_each_common_dir_is_mounted_at_its_host_path_with_config_read_only(self):
        mounts = self.mounts()
        for name in REPOS:
            common = os.path.join(self.shop, name + ".git")
            self.assertIn("%s:%s" % (common, common), mounts)
            for guarded in ("config", "hooks", "commondir"):
                path = os.path.join(common, guarded)
                self.assertIn("%s:%s:ro" % (path, path), mounts)

    def test_its_own_admin_dir_is_writable_and_another_workspaces_is_not(self):
        mounts = self.mounts()
        for name in REPOS:
            own, sibling = self.admin(self.ws, name), self.admin(self.other, name)
            self.assertIn("%s:%s" % (own, own), mounts)
            self.assertNotIn("%s:%s:ro" % (own, own), mounts)
            commondir = os.path.join(own, "commondir")
            self.assertIn("%s:%s:ro" % (commondir, commondir), mounts)
            self.assertIn("%s:%s:ro" % (sibling, sibling), mounts)

    def test_each_pointer_is_read_only_and_its_directory_bound_onto_itself(self):
        mounts = self.mounts()
        for name in REPOS:
            self.assertIn("%s/%s:/workspace/%s" % (self.ws, name, name), mounts)
            self.assertIn("%s/%s/.git:/workspace/%s/.git:ro"
                          % (self.ws, name, name), mounts)

    def test_each_registration_is_restated_under_worktree_at(self):
        mounts = self.mounts()
        for name in REPOS:
            record = os.path.join(self.admin(self.ws, name), "gitdir")
            spec, = [spec for spec in mounts if destination(spec) == record]
            with open(source(spec)) as handle:
                self.assertEqual(handle.read(), "/workspace/%s/.git\n" % name)

    def test_a_directory_that_is_no_work_tree_is_reported_and_left_out(self):
        notes = os.path.join(self.ws, "notes")
        os.makedirs(notes)
        warnings = []
        mounts = self.mounts(REPOS + ("notes",), warn=warnings.append)
        self.assertIn("%s is not the top of a work tree; its git configuration "
                      "is not guarded" % notes, warnings)
        self.assertEqual(mounts, self.mounts())


class RootPlaceholder(ProjectWorkspaceCase):
    def setUp(self):
        super().setUp()
        self.placeholder = os.path.join(self.ws, ".git")

    def test_it_is_created_empty_and_read_only_at_every_target(self):
        mounts = self.mounts(targets=("/workspace", "/repos/shop"))
        with open(self.placeholder) as handle:
            self.assertEqual(handle.read(), "")
        for target in ("/workspace", "/repos/shop"):
            self.assertIn("%s:%s/.git:ro" % (self.placeholder, target), mounts)

    def test_git_stops_at_it_and_each_repo_still_works(self):
        self.mounts()
        stopped = subprocess.run(["git", "-C", self.ws, "status"],
                                 capture_output=True, text=True, env=GIT_ENV)
        self.assertNotEqual(stopped.returncode, 0)
        self.assertIn("invalid gitfile format", stopped.stderr)
        for name in REPOS:
            git(os.path.join(self.ws, name), "status")

    def test_a_repository_above_does_not_take_a_repo_that_is_no_work_tree(self):
        git(self.shop, "init", "-q")
        notes = os.path.join(self.ws, "notes")
        os.makedirs(notes)
        mounts = self.mounts(REPOS + ("notes",))
        self.assertEqual(mounts, self.mounts())
        self.assertFalse([spec for spec in mounts if at_or_below(
            source(spec), os.path.join(self.shop, ".git"))], mounts)

    def assert_refused(self):
        code, out, err = self.main("--view-mode", "--repo", "api=%s/api" % self.ws)
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "git-guard: %s is not an empty file with no other "
                         "link, so host git run at the workspace root could obey "
                         "it; remove it\n" % self.placeholder)

    def test_an_empty_file_with_another_name_is_refused(self):
        writable = os.path.join(self.ws, "notes")
        open(writable, "x").close()
        os.link(writable, self.placeholder)
        self.assert_refused()

    def test_what_is_there_after_creating_it_is_what_is_checked(self):
        def symlink(path, contents, warn):
            os.symlink(os.devnull, path)

        def gitfile(path, contents, warn):
            with open(path, "x") as handle:
                handle.write("gitdir: evil\n")
            return True

        for planted in (symlink, gitfile):
            with mock.patch.object(gitguard, "ensure_present", planted):
                self.assert_refused()
            os.remove(self.placeholder)

    def test_a_gitfile_there_is_refused(self):
        git(self.shop, "init", "-q", "--bare", os.path.join(self.ws, "evil"))
        with open(self.placeholder, "w") as handle:
            handle.write("gitdir: evil\n")
        self.assert_refused()

    def test_a_directory_there_is_refused(self):
        os.makedirs(self.placeholder)
        self.assert_refused()

    def test_a_symlink_there_is_refused(self):
        os.symlink(os.devnull, self.placeholder)
        self.assert_refused()


class CommandLine(ProjectWorkspaceCase):
    def test_repos_reach_the_guard_after_a_rw_mode_line(self):
        code, out, _ = self.main(
            "--view-mode", "--worktree-at", "/workspace",
            "--repo", "api=%s/api" % self.ws, "--repo", "web=%s/web" % self.ws)
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["rw"] + self.mounts())

    def test_a_malformed_repo_or_one_outside_the_workspace_is_refused(self):
        for value in ("api", "=%s/api" % self.ws, "api=", "api=%s/api" % self.other,
                      "web=%s/api" % self.ws, "ws/api=%s/api" % self.shop,
                      "..=%s" % self.shop, "api=%s/api/" % self.shop):
            code, out, err = self.main("--view-mode", "--repo", value)
            self.assertEqual(code, 2, value)
            self.assertEqual(out, "")
            self.assertIn("--repo", err)
        self.assertEqual(self.main("--repo")[0], 2)

    def test_a_project_that_is_not_the_root_or_above_the_workspace_is_refused(self):
        for argv in (("--project", self.shop),
                     ("--project", self.ws, "--repo", "api=%s/api" % self.ws),
                     ("--project", "", "--repo", "api=%s/api" % self.ws),
                     ("--project",)):
            code, out, err = self.main("--view-mode", *argv)
            self.assertEqual((code, out), (2, ""), argv)
            self.assertIn("--project", err)

    def test_a_project_reaches_the_guard_after_a_rw_mode_line(self):
        code, out, _ = self.main(
            "--view-mode", "--worktree-at", "/workspace", "--plan-at", PLAN_AT,
            "--project", self.shop, "--repo", "api=%s/api" % self.ws,
            "--repo", "web=%s/web" % self.ws)
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["rw"] + self.mounts(
            plan_at=PLAN_AT, project=self.shop))


class ProjectRoot(ProjectWorkspaceCase):
    def root_mounts(self, plan_at=None):
        self.warnings = []
        return gitguard.build_mounts(self.shop, list(TARGETS), warn=self.warnings.append,
                                     plan_at=plan_at, project=self.shop)

    def test_only_plan_is_mounted_writable_with_the_checkout_guard(self):
        containers = [target + "/plan" for target in TARGETS]
        mounts = self.root_mounts()
        self.assertEqual(mounts, plan_mounts(self.plan, containers))
        for container in containers:
            self.assert_plan_guarded_at(mounts, self.plan, container)
        self.assertEqual(self.warnings, [])

    def test_a_repository_above_the_root_is_not_read(self):
        before = self.root_mounts()
        git(os.path.dirname(self.shop), "init", "-q")
        self.assertEqual(self.root_mounts(), before)

    def test_without_plan_nothing_is_mounted(self):
        shutil.rmtree(self.plan)
        self.assertEqual(self.root_mounts(), [])

    def assert_not_its_own_repository(self):
        self.assertEqual(self.root_mounts(PLAN_AT), [])
        self.assertIn("%s is not a repository of its own" % self.plan,
                      "\n".join(self.warnings))

    def test_a_plain_plan_directory_leaves_nothing_mounted(self):
        shutil.rmtree(self.plan)
        os.makedirs(os.path.join(self.plan, "notes"))
        self.assert_not_its_own_repository()

    def test_a_plan_that_is_a_repos_worktree_leaves_nothing_mounted(self):
        shutil.rmtree(self.plan)
        git(os.path.join(self.shop, "api.git"), "worktree", "add", "-q", "-b",
            "planned", self.plan, "origin/main")
        self.assert_not_its_own_repository()

    def test_a_repos_worktree_in_plan_leaves_nothing_mounted(self):
        nested = self.nest_in_plan()
        self.assertEqual(self.root_mounts(PLAN_AT), [])
        self.assertIn("%s is a worktree checked out in %s" % (nested, self.plan),
                      "\n".join(self.warnings))

    def test_plan_at_mounts_plan_there_too(self):
        without = self.root_mounts()
        self.assertEqual(self.root_mounts(PLAN_AT), without + plan_mounts(self.plan, [PLAN_AT]))

    def assert_view_mode_ro(self):
        argv = ["--workspace", self.shop, "--target", TARGETS[0], "--target", TARGETS[1],
                "--project", self.shop, "--view-mode"]
        out = io.StringIO()
        self.assertEqual(gitguard.main(argv, out=out, err=io.StringIO()), 0)
        self.assertEqual(out.getvalue().splitlines(), ["ro"] + self.root_mounts())

    def test_the_view_mode_is_ro_with_or_without_plan(self):
        self.assert_view_mode_ro()
        shutil.rmtree(self.plan)
        self.assert_view_mode_ro()


class PlanAtInAWorkspace(ProjectWorkspaceCase):
    def plan_at(self, plan_at=PLAN_AT):
        self.warnings = []
        return self.mounts(warn=self.warnings.append, plan_at=plan_at, project=self.shop)

    def test_the_projects_plan_is_mounted_with_its_guard(self):
        self.assertEqual(self.plan_at(), self.mounts() + plan_mounts(self.plan, [PLAN_AT]))

    def test_a_repos_worktree_in_plan_refuses_it(self):
        nested = self.nest_in_plan()
        self.assertEqual(self.plan_at(), self.mounts())
        self.assertIn("%s is a worktree checked out in %s" % (nested, self.plan),
                      "\n".join(self.warnings))

    def test_a_path_overlapping_another_mount_is_refused(self):
        for plan_at in ("/workspace/plan", os.path.join(self.shop, "api.git")):
            with self.subTest(plan_at=plan_at):
                self.assertEqual(self.plan_at(plan_at), self.mounts())
                self.assertIn("%s overlaps" % plan_at, "\n".join(self.warnings))

    def test_a_missing_plan_is_reported(self):
        shutil.rmtree(self.plan)
        self.assertEqual(self.plan_at(), self.mounts())
        self.assertIn("%s does not exist" % self.plan, "\n".join(self.warnings))


if __name__ == "__main__":
    unittest.main(verbosity=2)
