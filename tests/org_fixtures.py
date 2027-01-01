#!/usr/bin/env python3
"""Fixtures shared by the test modules that write org files."""

import os
from unittest import mock

from git_fixtures import LayoutCase, git, quiet

from swarmforge import orgs, worktrees

# The tong layer directories an environment can set instead of their defaults.
LAYER_ENV = {orgs.ORG_ASSETS_ENV, orgs.REPO_TONGS_ENV}


class OrgCase(LayoutCase):
    """A user layer in the scratch directory, with orgs written into it.

    `self.env` names it, and `os.environ` does too for code that reads that.
    """

    def setUp(self):
        super().setUp()
        self.env = {orgs.USER_ASSETS_ENV: self.path("assets")}
        environment = mock.patch.dict(os.environ, self.env)
        environment.start()
        self.addCleanup(environment.stop)
        os.makedirs(orgs.orgs_dir(self.env))

    def write(self, name, text):
        file = os.path.join(orgs.orgs_dir(self.env), name)
        with open(file, "w", encoding="utf-8") as handle:
            handle.write(text)
        return file

    def lay_out_project(self, root, upstreams):
        lay_out_project(root, upstreams)

    def write_project(self, root, upstreams):
        write_project(orgs.orgs_dir(self.env), root, upstreams)

    def add_workspace(self, root, workspace, repos):
        return add_workspace(root, workspace, repos)


def lay_out_project(root, upstreams):
    """Build the project layout at `root`, one bare clone per (repo, upstream) in `upstreams`."""
    with quiet():
        worktrees.build_project(root, list(upstreams.items()))


def write_project(orgs_dir, root, upstreams):
    """`lay_out_project`, then write `orgs_dir`'s org acme listing each repo at its upstream and project shop at `root`."""
    lay_out_project(root, upstreams)
    with open(os.path.join(orgs_dir, "acme.yaml"), "w", encoding="utf-8") as handle:
        handle.write("repos:\n%sprojects:\n  shop:\n    root: %s\n    repos: [%s]\n" % (
            "".join("  %s: %s\n" % item for item in upstreams.items()), root,
            ", ".join(upstreams)))


def add_workspace(root, workspace, repos):
    """`<root>/<workspace>` holding a worktree of each of `repos` at `origin/main`, on a branch named for its last component."""
    for repo in repos:
        git(worktrees.project_git_dir(root, repo), "worktree", "add", "-q", "-b",
            os.path.basename(workspace), os.path.join(root, workspace, repo),
            "origin/main")
    return os.path.join(root, workspace)
