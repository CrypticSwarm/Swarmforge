#!/usr/bin/env python3
"""Fixtures shared by the test modules that build real git repositories."""

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the CLI's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarmforge import gitguard, worktrees


# Otherwise a developer's init.defaultBranch or signing key shapes these repos.
GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_GLOBAL="/dev/null",
    GIT_CONFIG_SYSTEM="/dev/null",
    GIT_AUTHOR_NAME="Test",
    GIT_AUTHOR_EMAIL="test@example.com",
    GIT_COMMITTER_NAME="Test",
    GIT_COMMITTER_EMAIL="test@example.com",
)


def git(cwd, *args):
    """Run a git command the test depends on, returning its stdout stripped."""
    return subprocess.run(
        ["git", "-C", cwd] + list(args), check=True,
        capture_output=True, text=True, env=GIT_ENV).stdout.strip()


@contextlib.contextmanager
def quiet():
    """Send the output the module's git commands inherit to /dev/null.

    Under the test runner that output is the runner's own, where a fatal error
    a test went looking for reads as something having gone wrong.
    """
    with open(os.devnull, "w") as sink:
        saved = [os.dup(1), os.dup(2)]
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
        try:
            yield
        finally:
            for fd, original in enumerate(saved, start=1):
                os.dup2(original, fd)
                os.close(original)


class LayoutCase(unittest.TestCase):
    """A scratch directory to build repositories in, with git's config neutered."""

    def setUp(self):
        # realpath: git reports resolved paths, and the guard compares them.
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="worktrees-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # worktrees.git() filters os.environ itself, so the neutering has to land there.
        environment = mock.patch.dict(os.environ, GIT_ENV)
        environment.start()
        self.addCleanup(environment.stop)

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def use_scratch_temp_dir(self):
        """Point the system temp dir, where the guard leaves worktree registrations, into the scratch dir."""
        os.makedirs(self.path("tmp"))
        temp = mock.patch.object(tempfile, "tempdir", self.path("tmp"))
        temp.start()
        self.addCleanup(temp.stop)

    def chdir(self, path):
        """Work from `path` for the rest of the test."""
        previous = os.getcwd()
        os.chdir(path)
        self.addCleanup(os.chdir, previous)

    def origin(self, default="main", others=("topic", "release"),
               name="origin"):
        """A repository to clone: one commit on `default`, plus `others`."""
        path = self.path(name)
        os.makedirs(path)
        git(path, "init", "-q", "--initial-branch", default)
        git(path, "commit", "-q", "--allow-empty", "-m", "root")
        for name in others:
            git(path, "branch", name)
        return path

    def clone(self, url, dest, branch=None):
        with quiet():
            return worktrees.clone(url, dest, branch=branch)

    def init(self, dest, branch=None, plan=True):
        # Not init_layout: its GIT_ENV would undo a test's own git config.
        with quiet():
            path = worktrees.init(dest, branch=branch)
        if not plan:
            _drop_plan(dest)
        return path

    def assert_plan_guarded_at(self, specs, plan, container):
        """`specs` mount `plan` writable at `container`, its config and hooks read-only."""
        self.assertIn("%s:%s" % (plan, container), specs)
        for name in ("config", "hooks"):
            self.assertIn("%s/.git/%s:%s/.git/%s:ro"
                          % (plan, name, container, name), specs)


def plan_mounts(plan, containers):
    """What the guard adds for `plan` at `containers`: a bind at each, then its checkout guard."""
    return (["%s:%s" % (plan, container) for container in containers]
            + gitguard.build_mounts(plan, list(containers)))


def _drop_plan(dest):
    """Remove the `plan` repository the build added at `dest`.

    For a test that decides what `plan` holds, or that there is none.
    """
    plan = os.path.join(dest, gitguard.PLAN)
    if os.path.isdir(os.path.join(plan, ".git")):
        shutil.rmtree(plan)


def init_layout(dest, branch=None, plan=True):
    """`worktrees.init` at `dest` under `GIT_ENV`, for a test outside `LayoutCase`."""
    with mock.patch.dict(os.environ, GIT_ENV), quiet():
        path = worktrees.init(dest, branch=branch)
    if not plan:
        _drop_plan(dest)
    return path


def source(spec):
    return spec.split(":")[0]


def destination(spec):
    return spec.split(":")[1]


def at_or_below(path, root):
    return path == root or gitguard.is_inside(path, root)
