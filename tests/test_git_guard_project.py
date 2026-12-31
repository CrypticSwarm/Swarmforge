#!/usr/bin/env python3
"""Unit tests for swarmforge.gitguard in a project workspace: `--repo`, repeated.

Run: python3 tests/test_git_guard_project.py
"""

import io
import os
import unittest

from git_fixtures import destination, source
from org_fixtures import OrgCase

from swarmforge import gitguard

REPOS = ("api", "web")


class ProjectWorkspaceCase(OrgCase):
    def setUp(self):
        super().setUp()
        self.use_scratch_temp_dir()
        self.shop = self.path("shop")
        self.lay_out_project(
            self.shop, {name: self.origin(name=name) for name in REPOS})
        self.ws = self.add_workspace(self.shop, "ws", REPOS)
        self.other = self.add_workspace(self.shop, "other", REPOS)

    def mounts(self, repos=REPOS, warn=None, targets=("/workspace",)):
        return gitguard.build_mounts(
            self.ws, list(targets), warn=warn, worktree_at="/workspace",
            repos=[os.path.join(self.ws, name) for name in repos])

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
