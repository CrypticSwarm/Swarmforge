#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.project. Run: python3 tests/test_cli_project.py"""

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

from git_fixtures import git, quiet
from org_fixtures import OrgCase

from swarmforge import cli, orgs, worktrees


class ProjectCase(OrgCase):
    """A checkout cloned from a local remote per `UPSTREAMS` entry, name to
    `origin` arguments; `main` runs `project COMMAND...`, and `self.acme`
    is the org file subclasses write."""

    COMMAND = ()
    UPSTREAMS = {}

    def setUp(self):
        super().setUp()
        self.upstreams = {name: self.origin(name=name + "-upstream", **arguments)
                          for name, arguments in self.UPSTREAMS.items()}
        for name, upstream in self.upstreams.items():
            git(self.tmp, "clone", "-q", upstream, self.path(name))
        self.out = io.StringIO()
        self.err = io.StringIO()

    def main(self, *argv):
        with quiet():
            return cli.main(["project", *self.COMMAND, *argv], out=self.out, err=self.err)

    def org_text(self):
        with open(self.acme, encoding="utf-8") as handle:
            return handle.read()

    def assertRefused(self, argv, message):
        """`main(*argv)` fails with `message` on stderr, leaving the org file as `self.text`."""
        self.err = io.StringIO()
        self.assertEqual(self.main(*argv), 1)
        self.assertRegex(self.err.getvalue(), message)
        self.assertEqual(self.org_text(), self.text)


class NewTests(ProjectCase):
    """Org acme lists checkouts api (of main) and web (of trunk), cloned from
    local remotes, lone, which has no origin, and absent, which is missing;
    run from the scratch dir."""

    COMMAND = ("new",)
    UPSTREAMS = {"api": {}, "web": {"default": "trunk", "others": ()}}

    def setUp(self):
        super().setUp()
        git(self.tmp, "init", "-q", self.path("lone"))
        self.text = ("# acme's repos\nrepos:\n  api: %s\n  web: %s\n  lone: %s\n"
                     "  absent: %s\n" % (self.path("api"), self.path("web"),
                                         self.path("lone"), self.path("absent")))
        self.acme = self.write("acme.yaml", self.text)
        self.chdir(self.tmp)

    def test_lays_out_the_repos_and_plan_then_lists_the_project(self):
        dest = self.path("shop")
        self.assertEqual(self.main("shop", "--org", "acme", "api", "web"), 0, self.err.getvalue())
        self.assertEqual(self.out.getvalue(), dest + "\n")
        self.assertEqual(sorted(os.listdir(dest)), ["api.git", "plan", "web.git"])
        for name, upstream in self.upstreams.items():
            with self.subTest(repo=name):
                self.assertEqual(worktrees.origin_url(os.path.join(dest, name + ".git")),
                                 upstream)
        self.assertEqual(orgs.load("acme", self.acme).projects,
                         {"shop": orgs.Project(dest, ("api", "web"))})
        self.assertTrue(self.org_text().startswith(self.text))

    def test_path_places_the_layout_and_is_printed_resolved(self):
        os.symlink(self.tmp, self.path("link"))
        self.assertEqual(self.main("shop", "--org", "acme", "--path",
                                   os.path.join("link", "sub", "shop"), "web"), 0)
        dest = self.path("sub", "shop")
        self.assertEqual(self.out.getvalue(), dest + "\n")
        self.assertTrue(os.path.isdir(os.path.join(dest, "web.git")))
        self.assertEqual(orgs.load("acme", self.acme).projects["shop"].root, dest)

    def test_refusals_come_before_anything_is_made(self):
        os.makedirs(self.path("taken"))
        os.symlink(self.path("target", "shop"), self.path("dangling"))
        cases = [
            (["--org", "nope", "api"], "shop", r"no org 'nope'"),
            (["--org", "acme", "api", "nope"], "shop", r"no repo 'nope'"),
            (["--org", "acme", "api", "api"], "shop", r"lists api twice"),
            (["--org", "acme", "--path", self.path("x"), "web"], "api",
             r"projects\.api is also a repo's name"),
            (["--org", "acme", "--path", self.path("api", "sub"), "web"], "shop",
             r"overlaps checkout"),
            (["--org", "acme", "api", "lone"], "shop",
             r"repos\.lone's checkout %s has no origin" % self.path("lone")),
            (["--org", "acme", "api", "absent"], "shop",
             r"repos\.absent's checkout %s is missing" % self.path("absent")),
            (["--org", "acme", "--path", self.path("taken"), "api"], "shop",
             r"taken already exists"),
            (["--org", "acme", "--path", self.path("dangling"), "api"], "shop",
             r"dangling already exists"),
        ]
        for argv, name, message in cases:
            with self.subTest(argv=argv):
                self.assertRefused([name, *argv], message)
                self.assertEqual(os.listdir(self.path("taken")), [])
                for path in (self.path("shop"), self.path("x"), self.path("api", "sub"),
                             self.path("target")):
                    self.assertFalse(os.path.lexists(path))

    def test_a_failing_clone_removes_the_layout_and_leaves_the_org_file(self):
        git(self.path("web"), "remote", "set-url", "origin", self.path("gone"))
        self.assertEqual(self.main("shop", "--org", "acme", "api", "web"), 1)
        self.assertIn("git", self.err.getvalue())
        self.assertFalse(os.path.lexists(self.path("shop")))
        self.assertEqual(self.org_text(), self.text)

    def test_a_listing_that_fails_after_building_keeps_the_layout(self):
        dest = self.path("shop")
        with mock.patch.object(orgs, "_replace",
                               side_effect=orgs.OrgError("acme.yaml: busy")):
            self.assertEqual(self.main("shop", "--org", "acme", "api"), 1)
        self.assertEqual(self.err.getvalue(), "swarmforge: %s was created but not "
                         "listed in org acme: acme.yaml: busy\n" % dest)
        self.assertTrue(os.path.isdir(os.path.join(dest, "api.git")))

    def test_org_and_a_repo_are_required(self):
        for argv in (["shop", "api"], ["shop", "--org", "acme"]):
            with self.subTest(argv=argv):
                self.err = io.StringIO()
                self.assertEqual(self.main(*argv), 2)
                self.assertIn("usage: swarmforge project new", self.err.getvalue())
        self.assertFalse(os.path.lexists(self.path("shop")))


class RepoTests(ProjectCase):
    """Org acme lists checkouts api, web and lib of local remotes, and project
    shop of repos api and web, laid out at shop/; run from inside it."""

    COMMAND = ("repo",)
    UPSTREAMS = dict.fromkeys(("api", "web", "lib"), {})

    def setUp(self):
        super().setUp()
        self.shop = self.path("shop")
        with quiet():
            worktrees.build_project(self.shop, [(name, self.upstreams[name])
                                                for name in ("api", "web")])
        self.text = ("repos:\n  api: %s\n  web: %s\n  lib: %s\n"
                     "projects:   # together\n  shop:\n    root: %s\n"
                     "    repos:\n      - api\n      - web\n") % (
            self.path("api"), self.path("web"), self.path("lib"), self.shop)
        self.acme = self.write("acme.yaml", self.text)
        self.chdir(self.shop)

    def project_repos(self):
        return orgs.load("acme", self.acme).projects["shop"].repos

    def assertAdded(self, *argv):
        git_dir = os.path.join(self.shop, "lib.git")
        self.assertEqual(self.main(*argv), 0, self.err.getvalue())
        self.assertEqual(self.out.getvalue(), git_dir + "\n")
        self.assertEqual(git(git_dir, "rev-parse", "--is-bare-repository"), "true")
        self.assertEqual(worktrees.origin_url(git_dir), self.upstreams["lib"])
        self.assertEqual(self.project_repos(), ("api", "web", "lib"))

    def test_add_from_inside_the_project_clones_the_repo_bare_and_lists_it(self):
        self.assertAdded("add", "lib")

    def test_add_by_project_and_org_works_from_anywhere(self):
        self.chdir(self.tmp)
        self.assertAdded("add", "--project", "shop", "--org", "acme", "lib")

    def test_add_refusals_make_nothing_and_leave_the_org_file(self):
        os.makedirs(self.path("elsewhere"))
        self.chdir(self.path("elsewhere"))
        self.assertRefused(["add", "lib"], r"no project root of any org holds %s"
                           % self.path("elsewhere"))
        self.assertRefused(["add", "--project", "shop", "lib"],
                           r"give --org ORG to name project shop")
        self.assertRefused(["add", "--project", "shop", "--org", "acme", "web"],
                           r"projects\.shop\.repos lists web twice")
        git(self.path("lib"), "remote", "set-url", "origin", self.path("gone"))
        self.assertRefused(["add", "--project", "shop", "--org", "acme", "lib"],
                           r"lib\.git fetch origin exited \d+")
        self.assertFalse(os.path.lexists(os.path.join(self.shop, "lib.git")))
        os.makedirs(os.path.join(self.shop, "lib.git"))
        self.assertRefused(["add", "--project", "shop", "--org", "acme", "lib"],
                           r"lib\.git already exists")
        self.assertEqual(os.listdir(os.path.join(self.shop, "lib.git")), [])

    def test_a_listing_that_fails_after_the_clone_keeps_the_git_dir(self):
        git_dir = os.path.join(self.shop, "lib.git")
        with mock.patch.object(orgs, "_replace",
                               side_effect=orgs.OrgError("acme.yaml: busy")):
            self.assertEqual(self.main("add", "lib"), 1)
        self.assertEqual(self.err.getvalue(), "swarmforge: %s was cloned but not "
                         "listed in org acme: acme.yaml: busy\n" % git_dir)
        self.assertTrue(os.path.isdir(git_dir))
        self.assertEqual(self.org_text(), self.text)

    def test_remove_drops_the_repo_and_prints_its_git_dir_left_on_disk(self):
        git_dir = os.path.join(self.shop, "web.git")
        self.assertEqual(self.main("remove", "web"), 0, self.err.getvalue())
        self.assertEqual(self.out.getvalue(), git_dir + "\n")
        self.assertTrue(os.path.isdir(git_dir))
        self.assertEqual(self.project_repos(), ("api",))

    def test_remove_is_refused_while_a_workspace_has_a_worktree_of_the_repo(self):
        git_dir = os.path.join(self.shop, "web.git")
        for workspace in ("v2", "v3"):
            git(git_dir, "worktree", "add", "-q", "-b", workspace,
                os.path.join(self.shop, workspace, "web"), "origin/main")
        self.assertRefused(["remove", "web"],
                           r"%s: workspaces with a worktree of web: v2, v3$" % self.shop)

    def test_a_missing_git_dir_does_not_block_removal(self):
        os.rename(os.path.join(self.shop, "web.git"), self.path("moved.git"))
        self.assertEqual(self.main("remove", "web"), 0, self.err.getvalue())
        self.assertEqual(self.project_repos(), ("api",))


if __name__ == "__main__":
    unittest.main(verbosity=2)
