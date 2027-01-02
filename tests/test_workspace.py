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

from swarmforge import orgs, workspace
from swarmforge.workspace import Kind, Workspace, WorkspaceError

from git_fixtures import git
from org_fixtures import OrgCase


class ResolveCase(OrgCase):
    def resolve(self, directory, warn=None, org=None):
        return workspace.resolve(directory, self.env, org, warn)

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        return workspace.main(argv, out, err), out.getvalue(), err.getvalue()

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
        self.assertEqual(self.resolve(directory),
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
            self.assertEqual(self.resolve(sub).root, self.checkout)
            self.assertEqual(self.resolve(plain).root, plain)


class CloneLayout(ResolveCase):
    def setUp(self):
        super().setUp()
        self.root = self.path("repo")
        self.init(self.root, branch="main")
        self.plan = os.path.join(self.root, "plan")
        self.main = os.path.join(self.root, "main")

    def test_the_root_is_a_read_only_view_with_plan_its_repository(self):
        self.assertEqual(self.resolve(self.root),
                         Workspace(Kind.CLONE_ROOT, self.root, True, self.plan, ()))

    def test_without_plan_the_root_has_no_repository(self):
        root = self.path("bare")
        self.init(root, branch="main", plan=False)
        self.assertEqual(self.resolve(root),
                         Workspace(Kind.CLONE_ROOT, root, True, None, ()))

    def test_reports_from_the_guard_reach_warn(self):
        root = self.path("bare")
        self.init(root, branch="main", plan=False)
        os.mkdir(os.path.join(root, "plan"))
        warnings = []
        self.assertIsNone(self.resolve(root, warnings.append).repository)
        self.assertIn("is not a repository of its own", "".join(warnings))

    def test_a_symlinked_root_is_kept_as_given(self):
        link = self.link("link", self.root)
        self.assertEqual(self.resolve(link),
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


class InProject(ResolveCase):
    """Org acme's project shop of repos api and web, laid out at shop/, with
    workspace ws holding a worktree of each."""

    ROOT = "shop"

    def setUp(self):
        super().setUp()
        self.shop = self.path(self.ROOT)
        self.write_project(self.shop, {name: self.origin(name=name)
                                       for name in ("api", "web")})
        self.ws = self.add_workspace(self.shop, "ws", ("api", "web"))
        self.project = ("acme", "shop", self.shop)

    def repo(self, workspace_dir, name):
        path = os.path.join(workspace_dir, name)
        return name, path, git(path, "rev-parse", "--absolute-git-dir")

    def in_ws(self, *repos):
        return Workspace(Kind.PROJECT_WORKSPACE, self.ws, False, None,
                         tuple(self.repo(self.ws, name) for name in repos), self.project)

    def ws_lines(self, *repos):
        """What the command prints for workspace ws holding `repos`."""
        return ("root=%s\nproject=%s\nslug=acme-shop\n"
                % (self.ws, self.shop)) + "".join(
                    "repo=%s=%s/%s\n" % (name, self.ws, name) for name in repos)


class ProjectRoot(InProject):
    def test_the_root_is_a_read_only_view_with_plan_its_repository(self):
        self.assertEqual(self.resolve(self.shop), Workspace(
            Kind.PROJECT_ROOT, self.shop, True, os.path.join(self.shop, "plan"), (),
            self.project))

    def test_a_symlinked_root_resolves_to_the_real_root(self):
        self.assertEqual(self.resolve(self.link("link", self.shop)).root, self.shop)

    def test_plan_is_a_checkout_of_its_own_in_the_project(self):
        plan = os.path.join(self.shop, "plan")
        self.assertEqual(self.resolve(self.directory("shop", "plan", "notes")),
                         Workspace(Kind.CHECKOUT, plan, False, plan, (), self.project))

    def test_the_command_gives_plan_the_projects_slug_and_no_guard_project(self):
        self.assertEqual(self.run_main([os.path.join(self.shop, "plan")]), (0, (
            "root={0}/plan\nslug=acme-shop\ntongs={0}/plan/.swarmforge/tongs\n"
        ).format(self.shop), ""))

    def test_without_plan_the_root_has_no_repository_and_plan_is_refused(self):
        os.rename(os.path.join(self.shop, "plan"), self.path("moved"))
        self.assertIsNone(self.resolve(self.shop).repository)
        with self.assertRaisesRegex(WorkspaceError, r"plan is not a repository of its own"):
            self.resolve(self.directory("shop", "plan", "notes"))

    def test_a_repos_worktree_in_plan_leaves_the_root_no_repository(self):
        self.add_workspace(self.shop, os.path.join("plan", "nested"), ("api",))
        warnings = []
        self.assertIsNone(self.resolve(self.shop, warnings.append).repository)
        self.assertIn("is a worktree checked out in", "\n".join(warnings))

    def test_a_repos_git_dir_is_refused(self):
        with self.assertRaisesRegex(WorkspaceError, r"in a repo's git dir"):
            self.resolve(os.path.join(self.shop, "web.git", "refs"))

    def test_a_directory_holding_no_repo_is_refused(self):
        with self.assertRaisesRegex(WorkspaceError, r"notes is in no workspace"):
            self.resolve(self.directory("shop", "notes"))

    def test_another_orgs_project_is_refused_when_an_org_is_picked(self):
        self.write("other.yaml", "")
        with self.assertRaisesRegex(WorkspaceError, r"not of org other, picked by --org"):
            self.resolve(self.ws, org="other")
        self.env[orgs.ORG_ENV] = "other"
        with self.assertRaisesRegex(WorkspaceError, r"picked by SWARMFORGE_ORG"):
            self.resolve(self.shop)
        self.assertEqual(self.resolve(self.shop, org="acme").kind, Kind.PROJECT_ROOT)

    def test_the_command_prints_the_project_and_its_tong_layer(self):
        self.assertEqual(self.run_main([self.shop]), (0, (
            "root={0}\nproject={0}\nslug=acme-shop\n"
            "tongs={0}/.swarmforge/tongs\n").format(self.shop), ""))


class ProjectWorkspace(InProject):
    def test_the_workspace_holds_its_repos_in_the_projects_order(self):
        self.assertEqual(self.resolve(self.ws), self.in_ws("api", "web"))

    def test_deep_inside_a_repo_resolves_to_the_workspace(self):
        self.assertEqual(self.resolve(self.directory("shop", "ws", "web", "src")),
                         self.in_ws("api", "web"))

    def test_the_outermost_directory_holding_a_repo_wins(self):
        inner = self.add_workspace(self.shop, os.path.join("ws", "inner"), ("web",))
        self.assertEqual(self.resolve(os.path.join(inner, "web")),
                         self.in_ws("api", "web"))

    def assert_web_left_out(self):
        warnings = []
        self.assertEqual(self.resolve(self.ws, warnings.append), self.in_ws("api"))
        self.assertEqual(warnings, ["%s/web is not a worktree of %s/web.git, so it "
                                    "is left out" % (self.ws, self.shop)])

    def repoint_web(self, git_dir):
        with open(os.path.join(self.ws, "web", ".git"), "w") as handle:
            handle.write("gitdir: %s\n" % git_dir)

    def test_a_repointed_repo_is_reported_and_left_out(self):
        other = self.add_workspace(self.shop, "other", ("web",))
        self.repoint_web(self.repo(other, "web")[2])
        self.assert_web_left_out()

    def test_a_pointer_into_another_repos_worktrees_is_left_out(self):
        self.repoint_web(self.repo(self.ws, "api")[2])
        self.assert_web_left_out()

    def test_a_symlinked_pointer_is_left_out(self):
        pointer = os.path.join(self.ws, "web", ".git")
        os.rename(pointer, self.path("pointer"))
        os.symlink(self.path("pointer"), pointer)
        self.assert_web_left_out()

    def test_the_command_prints_the_repos_and_says_no_tongs_or_env_are_read(self):
        self.assertEqual(self.run_main([self.directory("shop", "ws", "web", "src")]), (
            0, self.ws_lines("api", "web"), "%s is a project workspace, so no "
            ".swarmforge/tongs of it or its repos, and no default ENV_FILE, is read\n"
            % self.ws))

    def test_the_command_reports_a_left_out_repo(self):
        self.repoint_web(self.repo(self.add_workspace(self.shop, "other", ("web",)), "web")[2])
        code, out, err = self.run_main([self.ws])
        self.assertEqual((code, out), (0, self.ws_lines("api")))
        self.assertIn("%s/web is not a worktree of %s/web.git, so it is left out\n"
                      % (self.ws, self.shop), err)


class SpacedProject(InProject):
    ROOT = "my shop"

    def test_the_command_keeps_spaces_in_every_path(self):
        self.assertEqual(self.run_main([self.ws])[1], self.ws_lines("api", "web"))
        self.assertTrue(self.run_main([self.shop])[1].startswith(
            "root=%s\nproject=%s\n" % (self.shop, self.shop)))


class Command(ResolveCase):
    def test_it_prints_the_root_and_tong_layer(self):
        checkout = self.origin()
        sub = self.directory("origin", "src")
        self.assertEqual(self.run_main([sub]), (0, (
            "root={0}\ntongs={0}/.swarmforge/tongs\n").format(checkout), ""))

    def test_the_layout_is_left_for_the_guard_to_report(self):
        root = self.path("bare")
        self.init(root, branch="main", plan=False)
        os.mkdir(os.path.join(root, "plan"))
        self.assertEqual(self.run_main([root])[2], "")

    def test_a_refusal_is_reported(self):
        self.write("acme.yaml", "bogus: key\n")
        code, out, err = self.run_main([self.directory("plain")])
        self.assertEqual((code, out), (1, ""))
        self.assertIn("unknown key bogus", err)

    def test_naming_no_directory_is_a_usage_error(self):
        for argv in ([], [""], ["a", "b"]):
            code, out, err = self.run_main(argv)
            self.assertEqual((code, out), (2, ""), argv)
            self.assertIn("usage", err, argv)


if __name__ == "__main__":
    unittest.main()
