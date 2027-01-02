#!/usr/bin/env python3
"""Unit tests for swarmforge.worktrees. Run: python3 tests/test_worktrees.py"""

import contextlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the CLI's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge import gitguard
from swarmforge import worktrees

from git_fixtures import GIT_ENV, LayoutCase as BaseLayoutCase, git, quiet
from org_fixtures import add_workspace, lay_out_project


def git_status(cwd, *args):
    """The exit code of a git command that is allowed to fail."""
    return subprocess.run(
        ["git", "-C", cwd] + list(args),
        capture_output=True, text=True, env=GIT_ENV).returncode


def config_value(path, key):
    """A single value out of one config file, or None if it is not set there."""
    completed = subprocess.run(
        ["git", "config", "--file", path, "--get", key],
        capture_output=True, text=True, env=GIT_ENV)
    return completed.stdout.strip() if completed.returncode == 0 else None


@contextlib.contextmanager
def stdout_to(path):
    """Collect whatever reaches fd 1 in `path`.

    The module hands git a raw fd, so a `sys.stdout` the test replaced would
    not see it.
    """
    with open(path, "w") as sink:
        saved = os.dup(1)
        os.dup2(sink.fileno(), 1)
        try:
            yield
        finally:
            os.dup2(saved, 1)
            os.close(saved)


class LayoutCase(BaseLayoutCase):
    def is_bare(self, path):
        return git(path, "rev-parse", "--is-bare-repository") == "true"

    def refs(self, git_dir, namespace):
        return git(git_dir, "for-each-ref", "--format=%(refname)",
                   namespace).splitlines()

    def assert_bare_layout(self, dest, default):
        """The shape both commands build, whatever filled it."""
        git_dir = os.path.join(dest, ".git")
        worktree = os.path.join(dest, default)
        self.assertTrue(os.path.isdir(git_dir))
        self.assertTrue(os.path.isdir(worktree))
        self.assertFalse(self.is_bare(worktree))
        self.assert_bare_git_dir(git_dir, default)

    def assert_bare_git_dir(self, git_dir, default):
        """A bare `git_dir` whose HEAD names `default`, bare by its worktree config."""
        self.assertTrue(self.is_bare(git_dir))
        self.assertEqual(git(git_dir, "symbolic-ref", "HEAD"),
                         "refs/heads/%s" % default)
        # core.bare moved, not copied: under the extension the shared config makes worktrees bare.
        config = os.path.join(git_dir, "config")
        self.assertIsNone(config_value(config, "core.bare"))
        self.assertEqual(config_value(config, "extensions.worktreeConfig"),
                         "true")
        self.assertEqual(
            config_value(os.path.join(git_dir, "config.worktree"), "core.bare"),
            "true")


class GuessCloneDir(unittest.TestCase):
    def test_names_the_directory_git_would_clone_into(self):
        for url, expected in (
            ("git@github.com:o/r.git", "r"),
            # scp-like: only splitting on the colon too finds the repository.
            ("git@github.com:repo.git", "repo"),
            ("https://h/o/r.git ", "r"),
            ("https://h/o/r/", "r"),
            ("https://h/o/r//", "r"),
            ("https://h/o/r", "r"),
            ("ssh://git@host:2222/a/b.git", "b"),
            ("file:///x/y.git", "y"),
            ("/x/y/.git", "y"),
            ("/x/y/", "y"),
            ("r.git", "r"),
            ("r", "r"),
        ):
            with self.subTest(url=url):
                self.assertEqual(worktrees.guess_clone_dir(url), expected)

    def test_a_url_naming_nothing_is_rejected(self):
        for url in ("", "/", ".git", "/.git", "///"):
            with self.subTest(url=url):
                with self.assertRaises(worktrees.LayoutError):
                    worktrees.guess_clone_dir(url)


class Clone(LayoutCase):
    def setUp(self):
        super().setUp()
        self.url = self.origin()
        self.dest = self.path("work")

    def test_builds_a_bare_repo_with_the_default_branch_beside_it(self):
        path = self.clone(self.url, self.dest)
        self.assertEqual(path, os.path.join(self.dest, "main"))
        self.assert_bare_layout(self.dest, "main")

    def test_the_worktree_holds_the_only_local_branch(self):
        self.clone(self.url, self.dest)
        git_dir = os.path.join(self.dest, ".git")
        # `git clone --bare` would copy every remote branch here, claiming the worktree names.
        self.assertEqual(self.refs(git_dir, "refs/heads"), ["refs/heads/main"])
        self.assertEqual(self.refs(git_dir, "refs/remotes/origin"), [
            "refs/remotes/origin/HEAD",
            "refs/remotes/origin/main",
            "refs/remotes/origin/release",
            "refs/remotes/origin/topic",
        ])

    def test_the_worktree_tracks_the_branch_it_came_from(self):
        path = self.clone(self.url, self.dest)
        self.assertEqual(git(path, "config", "--get", "branch.main.remote"),
                         "origin")
        self.assertEqual(git(path, "config", "--get", "branch.main.merge"),
                         "refs/heads/main")
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_fetching_from_the_worktree_works(self):
        path = self.clone(self.url, self.dest)
        # The refspec `git clone --bare` omits: without it a fetch succeeds and updates nothing.
        git(self.url, "commit", "-q", "--allow-empty", "-m", "later")
        git(path, "fetch", "-q", "origin")
        self.assertEqual(
            git(path, "rev-parse", "origin/main"),
            git(self.url, "rev-parse", "main"))

    def test_a_default_branch_with_a_slash_keeps_its_whole_name(self):
        url = self.origin(default="release/1.0", others=(), name="slashed")
        dest = self.path("slashed-work")
        path = self.clone(url, dest)
        self.assertEqual(path, os.path.join(dest, "release", "1.0"))
        self.assert_bare_layout(dest, "release/1.0")
        self.assertEqual(
            git(path, "config", "--get", "branch.release/1.0.remote"),
            "origin")
        self.assertEqual(
            git(path, "config", "--get", "branch.release/1.0.merge"),
            "refs/heads/release/1.0")

    def test_an_existing_branch_is_checked_out_as_it_stands(self):
        self.clone(self.url, self.dest)
        git_dir = os.path.join(self.dest, ".git")
        git(git_dir, "branch", "topic", "origin/topic")
        path = os.path.join(self.dest, "topic")
        with quiet():
            worktrees.add_worktree(git_dir, "topic", path)
        self.assertEqual(git(path, "symbolic-ref", "--short", "HEAD"), "topic")
        self.assertEqual(git(path, "rev-parse", "HEAD"),
                         git(git_dir, "rev-parse", "refs/heads/topic"))

    def test_branch_option_checks_out_that_branch_instead(self):
        path = self.clone(self.url, self.dest, branch="topic")
        self.assertEqual(path, os.path.join(self.dest, "topic"))
        self.assert_bare_layout(self.dest, "topic")
        git_dir = os.path.join(self.dest, ".git")
        self.assertEqual(self.refs(git_dir, "refs/heads"), ["refs/heads/topic"])

    def test_a_remote_with_no_branches_is_reported_as_such(self):
        empty = self.path("empty.git")
        os.makedirs(empty)
        git(empty, "init", "-q", "--bare")
        with self.assertRaises(worktrees.GitError) as caught:
            self.clone(empty, self.dest)
        self.assertIn("no branches", str(caught.exception))

    def test_a_failing_clone_leaves_nothing_behind(self):
        with self.assertRaises(worktrees.GitError):
            self.clone(self.path("nowhere"), self.dest)
        self.assertFalse(os.path.exists(self.dest))

    def test_a_failing_clone_removes_the_parents_it_created(self):
        with self.assertRaises(worktrees.GitError):
            self.clone(self.path("nowhere"), self.path("a", "b", "c"))
        self.assertFalse(os.path.exists(self.path("a")))

    def test_a_failing_clone_keeps_a_parent_it_found(self):
        os.makedirs(self.path("existing"))
        with self.assertRaises(worktrees.GitError):
            self.clone(self.path("nowhere"), self.path("existing", "c"))
        self.assertEqual(os.listdir(self.path("existing")), [])

    def test_nothing_the_build_prints_lands_on_stdout(self):
        # The path the CLI prints is all its caller should be able to pipe.
        log = self.path("stdout")
        with quiet():
            with stdout_to(log):
                worktrees.clone(self.url, self.dest)
        with open(log) as handle:
            self.assertEqual(handle.read(), "")


class Init(LayoutCase):
    def setUp(self):
        super().setUp()
        self.dest = self.path("work")

    def global_config(self, *settings):
        """Point git's global config at a temp file holding `settings`."""
        path = self.path("gitconfig")
        with open(path, "w") as handle:
            handle.write("".join(settings))
        environment = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": path})
        environment.start()
        self.addCleanup(environment.stop)

    def test_builds_the_layout_with_an_unborn_default_branch(self):
        self.global_config("[init]\n\tdefaultBranch = main\n")
        path = self.init(self.dest)
        self.assertEqual(path, os.path.join(self.dest, "main"))
        self.assert_bare_layout(self.dest, "main")
        self.assertTrue(os.path.isdir(
            os.path.join(self.dest, ".git", "worktrees", "main")))
        self.assertEqual(git(path, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertNotEqual(git_status(path, "rev-parse", "--verify", "HEAD"), 0)
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_the_first_commit_in_the_worktree_creates_the_branch(self):
        path = self.init(self.dest)
        default = os.path.basename(path)
        with open(os.path.join(path, "file"), "w") as handle:
            handle.write("hello\n")
        git(path, "add", "file")
        git(path, "commit", "-q", "-m", "root")
        self.assertEqual(git(path, "rev-parse", "HEAD"),
                         git(os.path.join(self.dest, ".git"), "rev-parse",
                             "refs/heads/%s" % default))

    def test_init_default_branch_names_the_branch(self):
        self.global_config("[init]\n\tdefaultBranch = trunk\n")
        path = self.init(self.dest)
        self.assertEqual(path, os.path.join(self.dest, "trunk"))
        self.assert_bare_layout(self.dest, "trunk")

    def test_branch_option_wins_over_init_default_branch(self):
        self.global_config("[init]\n\tdefaultBranch = trunk\n")
        path = self.init(self.dest, branch="dev")
        self.assertEqual(path, os.path.join(self.dest, "dev"))
        self.assert_bare_layout(self.dest, "dev")


class ExistingDestination(LayoutCase):
    def build(self, dest):
        with self.assertRaises(worktrees.LayoutError) as caught:
            self.init(dest)
        self.assertIn(dest, str(caught.exception))
        with self.assertRaises(worktrees.LayoutError):
            self.clone(self.origin(), dest)

    def test_a_file_is_refused_and_left_alone(self):
        dest = self.path("work")
        with open(dest, "w") as handle:
            handle.write("mine\n")
        self.build(dest)
        with open(dest) as handle:
            self.assertEqual(handle.read(), "mine\n")

    def test_an_empty_directory_is_refused_and_left_alone(self):
        dest = self.path("work")
        os.makedirs(dest)
        self.build(dest)
        self.assertEqual(os.listdir(dest), [])


class Claiming(LayoutCase):
    """What the build creates, and what it takes back when it fails."""

    def test_a_destination_under_a_file_is_reported_as_such(self):
        blocker = self.path("file")
        with open(blocker, "w") as handle:
            handle.write("mine\n")
        with self.assertRaises(worktrees.LayoutError) as caught:
            self.init(os.path.join(blocker, "work"))
        self.assertIn(blocker, str(caught.exception))

    def test_a_failing_build_keeps_a_parent_filled_while_it_ran(self):
        sibling = self.path("a", "other")

        def make_sibling_then_fail(git_dir, initial_branch=None):
            os.makedirs(sibling)
            raise worktrees.GitError("no")

        with mock.patch.object(worktrees, "init_bare",
                               make_sibling_then_fail):
            with self.assertRaises(worktrees.GitError):
                self.init(self.path("a", "b"))
        self.assertTrue(os.path.isdir(sibling))
        self.assertFalse(os.path.exists(self.path("a", "b")))


class InheritedGitEnvironment(LayoutCase):
    """The build lands where it was told, not where `GIT_DIR` points.

    `git -C` does not override the variables that name a repository, so a
    build run from a hook would otherwise configure and fetch into whichever
    repo invoked it.
    """

    def test_a_clone_ignores_an_inherited_git_dir(self):
        url = self.origin()
        dest = self.path("work")
        with mock.patch.dict(os.environ,
                             {"GIT_DIR": os.path.join(url, ".git")}):
            path = self.clone(url, dest)
        self.assertEqual(path, os.path.join(dest, "main"))
        self.assert_bare_layout(dest, "main")
        self.assertEqual(git(url, "remote"), "")

    def test_a_clone_ignores_inherited_alternate_object_directories(self):
        url = self.origin()
        dest = self.path("work")
        objects = os.path.join(url, ".git", "objects")
        with mock.patch.dict(
                os.environ,
                {"GIT_ALTERNATE_OBJECT_DIRECTORIES": objects}):
            path = self.clone(url, dest)
        # Otherwise the fetch transfers nothing and the clone works only while the var is set.
        self.assertEqual(git_status(path, "cat-file", "-e", "HEAD"), 0)

    def test_a_clone_ignores_an_inherited_namespace(self):
        url = self.origin()
        dest = self.path("work")
        with mock.patch.dict(os.environ, {"GIT_NAMESPACE": "ns"}):
            path = self.clone(url, dest)
        self.assertEqual(path, os.path.join(dest, "main"))
        self.assert_bare_layout(dest, "main")
        self.assertIn("refs/remotes/origin/HEAD",
                      self.refs(os.path.join(dest, ".git"), "refs/remotes"))


class Repair(LayoutCase):
    """`make_bare_by_worktree_config` over a repo that already has it."""

    def config_files(self, git_dir):
        contents = []
        for name in ("config", "config.worktree"):
            path = os.path.join(git_dir, name)
            with open(path) as handle:
                contents.append(handle.read())
        return contents

    def test_a_second_run_on_a_bare_dir_leaves_the_same_config(self):
        git_dir = self.path("bare.git")
        worktrees.init_bare(git_dir)
        worktrees.make_bare_by_worktree_config(git_dir)
        before = self.config_files(git_dir)
        # `config --unset core.bare` exits 5 once the key is gone; the run treats that as done.
        worktrees.make_bare_by_worktree_config(git_dir)
        self.assertEqual(self.config_files(git_dir), before)

    def test_a_second_run_on_a_built_layout_keeps_it_bare(self):
        dest = self.path("work")
        self.clone(self.origin(), dest)
        worktrees.make_bare_by_worktree_config(os.path.join(dest, ".git"))
        self.assert_bare_layout(dest, "main")


class Plan(LayoutCase):
    """The `plan` repository both builds add beside the layout."""

    def builds(self):
        """Each build as a function of its destination, named for subTest."""
        url = self.origin()
        return (("init", worktrees.init),
                ("clone", lambda dest, **kw: worktrees.clone(url, dest, **kw)))

    def test_both_builds_create_a_repository_of_its_own(self):
        for name, build in self.builds():
            with self.subTest(build=name):
                dest = self.path(name)
                with quiet():
                    build(dest)
                layout = gitguard.workspace_layout(dest)
                self.assertTrue(layout.view_read_only)
                self.assertEqual(layout.repository,
                                 os.path.join(dest, gitguard.PLAN))
                self.assertTrue(self.is_bare(os.path.join(dest, ".git")))

    def test_a_default_branch_at_or_under_plan_skips_it_with_a_note(self):
        for index, branch in enumerate(("plan", "plan/x")):
            with self.subTest(branch=branch):
                dest = self.path("work%d" % index)
                notes = []
                with quiet():
                    path = worktrees.init(dest, branch=branch,
                                          warn=notes.append)
                self.assertEqual(path, os.path.join(dest, branch))
                self.assertEqual(notes, [
                    "%s holds the default branch's worktree, so no plan "
                    "repository was created" % os.path.join(dest, "plan")])
                self.assertIsNone(gitguard.workspace_layout(dest).repository)
                self.assertFalse(self.is_bare(path))

    def test_a_worktree_that_folds_onto_plan_skips_it(self):
        real_add = worktrees.add_worktree

        def add_then_fold(git_dir, branch, path, **kwargs):
            real_add(git_dir, branch, path, **kwargs)
            # What a case-insensitive filesystem shows for a `Plan` worktree.
            fold = os.path.join(os.path.dirname(path), gitguard.PLAN)
            if not os.path.lexists(fold):
                os.makedirs(fold)

        dest = self.path("work")
        notes = []
        with mock.patch.object(worktrees, "add_worktree", add_then_fold), \
                quiet():
            worktrees.init(dest, branch="Plan", warn=notes.append)
        self.assertEqual(len(notes), 1, notes)
        self.assertFalse(
            os.path.isdir(os.path.join(dest, gitguard.PLAN, ".git")))

    def test_a_branch_that_only_starts_with_plan_keeps_it(self):
        dest = self.path("work")
        notes = []
        with quiet():
            worktrees.init(dest, branch="planner", warn=notes.append)
        self.assertEqual(notes, [])
        self.assertEqual(gitguard.workspace_layout(dest).repository,
                         os.path.join(dest, gitguard.PLAN))

    def test_a_failing_plan_leaves_nothing_behind(self):
        real_git = worktrees.git

        def fail_on_plan(cwd, *args, **kwargs):
            if args[:1] == ("init",) and gitguard.PLAN in map(
                    os.path.basename, args):
                raise worktrees.GitError("no")
            return real_git(cwd, *args, **kwargs)

        for name, build in self.builds():
            with self.subTest(build=name):
                dest = self.path(name)
                with mock.patch.object(worktrees, "git", fail_on_plan), \
                        quiet():
                    with self.assertRaises(worktrees.GitError):
                        build(dest)
                self.assertFalse(os.path.lexists(dest))


class BuildProject(LayoutCase):
    """Repos api, on main, and web, on trunk, laid out at `work/`."""

    def setUp(self):
        super().setUp()
        self.urls = {"api": self.origin(name="api"),
                     "web": self.origin(default="trunk", others=(), name="web")}
        self.dest = self.path("work")

    def build(self, repos):
        with quiet():
            worktrees.build_project(self.dest, repos)

    def test_each_repo_is_a_bare_clone_with_no_worktree_beside_plan(self):
        self.build(sorted(self.urls.items()))
        self.assertEqual(sorted(os.listdir(self.dest)), ["api.git", "plan", "web.git"])
        for name, default in (("api", "main"), ("web", "trunk")):
            with self.subTest(repo=name):
                git_dir = os.path.join(self.dest, name + ".git")
                self.assert_bare_git_dir(git_dir, default)
                config = os.path.join(git_dir, "config")
                self.assertEqual(config_value(config, "gc.worktreePruneExpire"), "never")
                self.assertEqual(config_value(config, "remote.origin.url"), self.urls[name])
                self.assertEqual(git(git_dir, "rev-parse", "origin/" + default),
                                 git(self.urls[name], "rev-parse", default))
                self.assertEqual(len(worktrees.list_worktrees(git_dir)), 1)
        plan = os.path.join(self.dest, gitguard.PLAN)
        self.assertEqual(git(plan, "rev-parse", "--show-toplevel"), plan)

    def test_a_failing_later_repo_removes_everything(self):
        with self.assertRaises(worktrees.GitError):
            self.build([("api", self.urls["api"]), ("web", self.path("nowhere"))])
        self.assertFalse(os.path.lexists(self.dest))

    def test_an_existing_destination_is_refused_and_left_alone(self):
        os.makedirs(self.dest)
        with self.assertRaisesRegex(worktrees.LayoutError, "already exists"):
            self.build(sorted(self.urls.items()))
        self.assertEqual(os.listdir(self.dest), [])

    def test_workspaces_are_the_parents_of_any_named_repos_worktrees(self):
        self.build(sorted(self.urls.items()))
        for repo, branch, workspace in (("api", "main", "v1"), ("api", "main", "group/v2"),
                                        ("web", "trunk", "v1"), ("web", "trunk", "v3")):
            git(os.path.join(self.dest, repo + ".git"), "worktree", "add", "-q", "-b",
                "w-" + workspace.replace("/", "-"), os.path.join(self.dest, workspace, repo),
                "origin/" + branch)
        shutil.rmtree(self.path("work", "v3"))
        self.assertEqual(worktrees.project_workspaces(self.dest, ["api", "web", "gone"]),
                         ["group/v2", "v1", "v3"])
        self.assertEqual(worktrees.project_workspaces(self.dest, ["web"]), ["v1", "v3"])
        self.assertEqual(worktrees.project_workspace_repos(self.dest, ["api", "web", "gone"]),
                         {"v1": {"api", "web"}, "group/v2": {"api"}, "v3": {"web"}})
        self.assertEqual(worktrees.project_workspace_repos(self.dest, []), {})


class ProjectWorkspace(LayoutCase):
    """Project `my shop/` with repos api, with origin/topic, and web, both on main."""

    def setUp(self):
        super().setUp()
        self.root = self.path("my shop")
        lay_out_project(self.root, {"api": self.origin(name="api"),
                                    "web": self.origin(others=(), name="web")})
        self.repos = ["api", "web"]

    def git_dir(self, repo):
        return worktrees.project_git_dir(self.root, repo)

    def build(self, name, start=None):
        with quiet():
            return worktrees.build_project_workspace(self.root, self.repos, name, start)

    def commit_on(self, repo, ref):
        """A new commit in `repo` on top of origin/main, which `ref` is made to name."""
        git_dir = self.git_dir(repo)
        tree = git(git_dir, "rev-parse", "origin/main^{tree}")
        commit = git(git_dir, "commit-tree", "-p", "origin/main", "-m", "more", tree)
        git(git_dir, "update-ref", ref, commit)
        return commit

    def assert_on_untracked(self, path, name, commit):
        self.assertEqual(git(path, "symbolic-ref", "--short", "HEAD"), name)
        self.assertEqual(git(path, "rev-parse", "HEAD"), commit)
        self.assertEqual(git_status(path, "config", "--get", "branch.%s.remote" % name), 1)

    def fail_checkout(self, repo):
        """Make `repo`'s post-checkout hook fail, after git has added the worktree."""
        hook = os.path.join(self.git_dir(repo), "hooks", "post-checkout")
        with open(hook, "w") as handle:
            handle.write("#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)

    def assert_untouched(self, name, top):
        self.assertFalse(os.path.lexists(os.path.join(self.root, top)))
        for repo in self.repos:
            self.assertEqual(len(worktrees.list_worktrees(self.git_dir(repo))), 1)
            self.assertFalse(worktrees.has_branch(self.git_dir(repo), name))

    def test_a_new_workspace_has_each_repo_on_an_untracked_branch_at_origin_default(self):
        paths = [(repo, os.path.join(self.root, "feat", repo)) for repo in self.repos]
        self.assertEqual(self.build("feat"), paths)
        for repo, path in paths:
            with self.subTest(repo=repo):
                self.assert_on_untracked(path, "feat", git(self.git_dir(repo), "rev-parse", "origin/main"))
        self.assertEqual(worktrees.project_workspace_place(self.root, self.repos, "feat"),
                         (os.path.join(self.root, "feat"), self.repos, []))

    def test_an_existing_local_branch_is_checked_out_and_from_starts_the_rest(self):
        existing = self.commit_on("api", "refs/heads/feat")
        tagged = self.commit_on("web", "refs/tags/v1")
        git(self.git_dir("api"), "tag", "v1", "origin/main")
        self.build("feat", start="v1")
        self.assertEqual(git(os.path.join(self.root, "feat", "api"), "rev-parse", "HEAD"), existing)
        self.assert_on_untracked(os.path.join(self.root, "feat", "web"), "feat", tagged)

    def test_a_start_point_missing_in_one_repo_is_refused_before_anything_is_made(self):
        with self.assertRaisesRegex(worktrees.GitError, r"origin/topic is not a commit in web$"):
            self.build("feat", start="origin/topic")
        self.assert_untouched("feat", "feat")

    def test_a_failing_later_repo_removes_what_this_run_added(self):
        git(self.git_dir("web"), "worktree", "add", "-q", "-b", "nest/feat",
            self.path("elsewhere"), "origin/main")
        with self.assertRaisesRegex(worktrees.GitError, "could not add web's worktree"):
            self.build("nest/feat")
        self.assertFalse(os.path.lexists(os.path.join(self.root, "nest")))
        self.assertEqual(len(worktrees.list_worktrees(self.git_dir("api"))), 1)
        self.assertFalse(worktrees.has_branch(self.git_dir("api"), "nest/feat"))

    def test_a_repo_failing_after_git_added_its_worktree_is_undone_too(self):
        self.fail_checkout("web")
        with self.assertRaisesRegex(worktrees.GitError, "could not add web's worktree"):
            self.build("feat")
        self.assert_untouched("feat", "feat")

    def test_a_branch_that_existed_before_survives_the_undo(self):
        existing = self.commit_on("api", "refs/heads/feat")
        self.fail_checkout("web")
        with self.assertRaises(worktrees.GitError):
            self.build("feat")
        self.assertEqual(git(self.git_dir("api"), "rev-parse", "feat"), existing)
        self.assertEqual(len(worktrees.list_worktrees(self.git_dir("api"))), 1)
        self.assertFalse(worktrees.has_branch(self.git_dir("web"), "feat"))

    def test_a_failed_extend_keeps_the_workspace_and_its_worktrees(self):
        workspace = add_workspace(self.root, "feat", ["api"])
        self.fail_checkout("web")
        with self.assertRaises(worktrees.GitError):
            self.build("feat")
        self.assertEqual(worktrees.project_workspace_place(self.root, self.repos, "feat"),
                         (workspace, ["api"], ["web"]))
        self.assertEqual(len(worktrees.list_worktrees(self.git_dir("web"))), 1)

    def test_what_the_undo_leaves_behind_is_named_beside_the_failure(self):
        self.fail_checkout("web")
        with mock.patch.object(worktrees, "remove_worktree",
                               side_effect=worktrees.GitError("refused")), \
                self.assertRaisesRegex(worktrees.GitError,
                                       "could not add web's worktree.*; rolling back left "
                                       "web's worktree at .*, web's branch feat, api's worktree"):
            self.build("feat")

    def test_a_directory_a_racing_run_made_after_the_checks_is_refused_and_kept(self):
        place = worktrees.project_workspace_place

        def place_then_race(*args):
            found = place(*args)
            add_workspace(self.root, "feat", ["api"])
            return found

        with mock.patch.object(worktrees, "project_workspace_place", place_then_race), \
                self.assertRaisesRegex(worktrees.LayoutError, "already exists"):
            self.build("feat")
        self.assertEqual(worktrees.project_workspace_place(self.root, self.repos, "feat").present,
                         ["api"])
        self.assertTrue(worktrees.has_branch(self.git_dir("api"), "feat"))

    def test_an_existing_workspace_gains_only_the_repos_it_lacks(self):
        workspace = add_workspace(self.root, "feat", ["api"])
        place = worktrees.project_workspace_place(self.root, self.repos, "feat")
        self.assertEqual((place.present, place.lacking), (["api"], ["web"]))
        self.assertEqual(self.build("feat"), [("web", os.path.join(workspace, "web"))])
        self.assertEqual(len(worktrees.list_worktrees(self.git_dir("api"))), 2)

    def test_a_name_that_cannot_be_a_workspace_is_refused_before_anything_is_made(self):
        workspace = add_workspace(self.root, "ws", ["api"])
        os.makedirs(os.path.join(self.root, "stray"))
        os.makedirs(os.path.join(workspace, "web"))
        os.makedirs(os.path.join(self.root, "checkout"))
        open(os.path.join(self.root, "checkout", ".git"), "w").close()
        open(os.path.join(self.root, "notes"), "w").close()
        os.symlink(self.path("elsewhere"), os.path.join(self.root, "link"))
        os.symlink(workspace, os.path.join(self.root, "alias"))
        shutil.rmtree(add_workspace(self.root, "gone", ["web"]))
        before = sorted(os.listdir(self.root))
        for name, reason in (("a b", "not a usable worktree name"),
                             ("plan", "own repository"), ("plan/x", "own repository"),
                             ("api.git", "repo's git dir"), ("web.git/x", "repo's git dir"),
                             ("old.git/x", "repo's git dir"),
                             ("gone", re.escape("still registered with %s; clear it with `git -C %s "
                                                "worktree remove %s`" % (
                                                    self.git_dir("web"), shlex.quote(self.git_dir("web")),
                                                    shlex.quote(os.path.join(self.root, "gone", "web"))))),
                             ("ws/x", "a workspace or not a directory"),
                             ("checkout/x", "cannot go inside"), ("notes/x", "cannot go inside"),
                             ("link/x", "cannot go inside"),
                             ("stray", "is not a workspace"), ("alias", "is not a workspace"),
                             ("ws", "is not a worktree of %s" % self.git_dir("web"))):
            with self.subTest(name=name), \
                    self.assertRaisesRegex(worktrees.LayoutError, reason):
                self.build(name)
        self.assertEqual(sorted(os.listdir(self.root)), before)
        self.assertEqual(os.listdir(os.path.join(workspace, "web")), [])

    def write(self, *parts, text=""):
        with open(os.path.join(self.root, *parts), "w") as handle:
            handle.write(text)

    def test_a_workspaces_registered_repos_come_with_their_own_git_dir_or_none_once_gone(self):
        workspace = add_workspace(self.root, "ws", self.repos)
        shutil.rmtree(os.path.join(workspace, "web"))
        path, registered = worktrees.project_workspace_worktrees(self.root, self.repos, "ws")
        self.assertEqual(path, os.path.realpath(workspace))
        self.assertEqual([(repo, own) for repo, _, own in registered], [
            ("api", os.path.join(os.path.realpath(self.git_dir("api")), "worktrees", "api")),
            ("web", None)])
        self.write("ws", "api", ".git", text="gitdir: %s\n" % self.path("elsewhere"))
        with self.assertRaisesRegex(worktrees.LayoutError, "does not point back there"):
            worktrees.project_workspace_worktrees(self.root, self.repos, "ws")
        os.symlink(workspace, os.path.join(self.root, "alias"))
        with self.assertRaisesRegex(worktrees.LayoutError, "is a symlink, not a workspace"):
            worktrees.project_workspace_worktrees(self.root, self.repos, "alias")

    def test_changes_are_read_through_the_given_git_dir_not_the_worktrees_dot_git(self):
        api = os.path.join(add_workspace(self.root, "ws", ["api"]), "api")
        own = worktrees.project_worktree_git_dir(os.path.realpath(self.root),
                                                 os.path.realpath(os.path.dirname(api)), "api")
        self.write("ws", "api", ".git", text="gitdir: %s\n" % self.path("elsewhere"))
        with quiet(), self.assertRaises(worktrees.GitError):
            worktrees.has_changes(api)
        self.assertFalse(worktrees.has_changes(api, own))
        self.write("ws", "api", "notes")
        self.assertTrue(worktrees.has_changes(api, own))

    def test_an_emptied_workspace_holds_nothing_or_only_a_placeholder(self):
        os.makedirs(os.path.join(self.root, "ws"))
        self.assertTrue(worktrees.is_emptied_workspace(os.path.join(self.root, "ws")))
        for text, linked, expected in (("", False, True), ("x", False, False), ("", True, False)):
            with self.subTest(text=text, linked=linked):
                self.write("ws", ".git", text=text)
                if linked:
                    os.link(os.path.join(self.root, "ws", ".git"), os.path.join(self.root, "link"))
                self.assertIs(worktrees.is_emptied_workspace(os.path.join(self.root, "ws")),
                              expected)
        os.remove(os.path.join(self.root, "link"))
        self.write("ws", "notes")
        self.assertFalse(worktrees.is_emptied_workspace(os.path.join(self.root, "ws")))
        self.assertFalse(worktrees.is_emptied_workspace(os.path.join(self.root, "missing")))

    def test_tidying_removes_empty_parents_up_to_the_root_but_not_what_holds_anything(self):
        root = self.path("empty root")
        for name in ("a/b/ws", "c/ws", "kept"):
            os.makedirs(os.path.join(root, name))
        open(os.path.join(root, "a", "b", "ws", ".git"), "x").close()
        open(os.path.join(root, "c", "notes"), "x").close()
        open(os.path.join(root, "kept", "notes"), "x").close()
        for name, gone in (("a/b/ws", True), ("c/ws", True), ("d/ws", True), ("kept", False)):
            with self.subTest(name=name):
                self.assertIs(worktrees.tidy_workspace(root, os.path.join(root, name)), gone)
        self.assertEqual(sorted(os.listdir(root)), ["c", "kept"])
        self.assertEqual(os.listdir(os.path.join(root, "c")), ["notes"])
        os.remove(os.path.join(root, "c", "notes"))
        self.assertTrue(worktrees.tidy_workspace(root, os.path.join(root, "c")))
        self.assertEqual(os.listdir(root), ["kept"])

    def test_a_placeholder_that_cannot_be_removed_keeps_the_workspace(self):
        workspace = os.path.join(self.root, "ws")
        os.makedirs(workspace)
        open(os.path.join(workspace, ".git"), "x").close()
        with mock.patch.object(os, "unlink", side_effect=PermissionError("busy")):
            self.assertFalse(worktrees.tidy_workspace(self.root, workspace))
        self.assertEqual(os.listdir(workspace), [".git"])

    def test_a_worktree_is_registered_until_git_removes_it(self):
        api = os.path.join(add_workspace(self.root, "ws", ["api"]), "api")
        self.assertTrue(worktrees.is_registered(self.git_dir("api"), api))
        self.assertFalse(worktrees.is_registered(self.git_dir("web"), api))
        worktrees.remove_worktree(self.git_dir("api"), api)
        self.assertFalse(worktrees.is_registered(self.git_dir("api"), api))


class OriginUrl(LayoutCase):
    def test_the_url_is_read_as_configured_from_any_checkout(self):
        url = self.origin()
        self.clone(url, self.path("repo"))
        for path in (self.path("repo"), self.path("repo", "main")):
            with self.subTest(path=path):
                self.assertEqual(worktrees.origin_url(path), url)

    def test_no_origin_or_no_repository_is_none(self):
        os.makedirs(self.path("plain"))
        for path in (self.origin(), self.path("plain"), self.path("missing")):
            with self.subTest(path=path):
                self.assertIsNone(worktrees.origin_url(path))


class WorktreeNames(LayoutCase):
    def setUp(self):
        super().setUp()
        self.clone(self.origin(), self.path("repo"))
        self.repository = worktrees.find_repository(self.path("repo"))

    def test_a_name_breaking_a_rule_is_refused(self):
        unusable = ("a b", "café", "a~b", "a:b", "a//b", "/a", "a/", "a/./b",
                    "a/../b", "..", ".", "-x", "a/-x", ".x", "a/.x",
                    "x" * (worktrees.WORKTREE_NAME_LIMIT + 1))
        invalid = ("a..b", "a.lock", "a/b.lock", "a.")
        for names, reason in ((unusable, "not a usable worktree name"),
                              (invalid, "not a valid branch name")):
            for name in names:
                with self.subTest(name=name), \
                        self.assertRaisesRegex(worktrees.LayoutError, reason):
                    worktrees.check_worktree_name(self.repository.git_dir, name)

    def test_a_slashed_name_and_one_at_the_limit_are_accepted(self):
        for name in ("feature/x", "a.b_c-D9", "y" * worktrees.WORKTREE_NAME_LIMIT):
            with self.subTest(name=name):
                worktrees.check_worktree_name(self.repository.git_dir, name)

    def test_only_local_branches_count(self):
        git_dir = self.repository.git_dir
        self.assertTrue(worktrees.has_branch(git_dir, "main"))
        self.assertFalse(worktrees.has_branch(git_dir, "topic"))
        self.assertTrue(git(git_dir, "rev-parse", "origin/topic"))

    def test_a_free_or_registered_place_is_returned(self):
        root = self.repository.root
        main, = [entry for entry in self.repository.worktrees if entry.branch == "main"]
        for name, registered in (("main", main), ("feature/x", None)):
            with self.subTest(name=name):
                self.assertEqual(worktrees.worktree_place(self.repository, name),
                                 (os.path.join(root, name), registered))

    def test_a_place_inside_a_checkout_a_symlink_or_a_file_is_refused(self):
        os.makedirs(self.path("elsewhere"))
        os.symlink(self.path("elsewhere"), self.path("repo", "link"))
        open(self.path("repo", "notes"), "w").close()
        for name in ("main/x", "main/sub/x", "link/x", "notes/x", "notes/a/b"):
            with self.subTest(name=name), \
                    self.assertRaisesRegex(worktrees.LayoutError, "cannot go inside"):
                worktrees.worktree_place(self.repository, name)

    def test_the_plan_slot_is_refused_whether_or_not_plan_exists(self):
        for present in (True, False):
            if not present:
                shutil.rmtree(self.path("repo", "plan"))
            for name in ("plan", "plan/x"):
                with self.subTest(name=name, present=present), \
                        self.assertRaisesRegex(worktrees.LayoutError, "own repository"):
                    worktrees.worktree_place(self.repository, name)

    def test_a_path_that_is_not_a_worktree_is_refused(self):
        os.symlink(self.path("repo", "main"), self.path("repo", "alias"))
        os.makedirs(self.path("repo", "stray"))
        for name in ("alias", "stray"):
            with self.subTest(name=name), \
                    self.assertRaisesRegex(worktrees.LayoutError, "is not a worktree"):
                worktrees.worktree_place(self.repository, name)


class RemovingAWorktree(LayoutCase):
    def setUp(self):
        super().setUp()
        self.clone(self.origin(), self.path("repo"))
        self.git_dir = self.path("repo", ".git")
        self.alpha = self.path("repo", "alpha")
        with quiet():
            worktrees.add_worktree(self.git_dir, "alpha", self.alpha, start="main")

    def test_a_clean_worktree_goes_and_its_branch_stays(self):
        self.assertFalse(worktrees.has_changes(self.alpha))
        with quiet():
            worktrees.remove_worktree(self.git_dir, self.alpha)
        self.assertFalse(os.path.exists(self.alpha))
        self.assertTrue(worktrees.has_branch(self.git_dir, "alpha"))

    def test_a_worktree_whose_directory_is_gone_is_clean_and_removable(self):
        shutil.rmtree(self.alpha)
        self.assertFalse(worktrees.has_changes(self.alpha))
        with quiet():
            worktrees.remove_worktree(self.git_dir, self.alpha)
        self.assertEqual(len(worktrees.list_worktrees(self.path("repo"))), 2)

    def test_an_untracked_file_is_a_change_git_removes_only_with_force(self):
        notes = os.path.join(self.alpha, "notes")
        open(notes, "w").close()
        self.assertTrue(worktrees.has_changes(self.alpha))
        with quiet(), self.assertRaises(worktrees.GitError):
            worktrees.remove_worktree(self.git_dir, self.alpha)
        self.assertTrue(os.path.exists(notes))
        with quiet():
            worktrees.remove_worktree(self.git_dir, self.alpha, force=True)
        self.assertFalse(os.path.exists(self.alpha))
        self.assertTrue(worktrees.has_branch(self.git_dir, "alpha"))

    def test_a_lock_is_listed_with_or_without_a_reason(self):
        for args in ([], ["--reason", "on a stick\nbranch refs/heads/x"]):
            with self.subTest(args=args):
                git(self.git_dir, "worktree", "lock", *args, self.alpha)
                listed = {entry.path: entry for entry in
                          worktrees.list_worktrees(self.path("repo"))}
                self.assertEqual(listed[self.alpha], (self.alpha, "alpha", True))
                self.assertEqual({entry.locked for entry in listed.values()},
                                 {True, False})
                git(self.git_dir, "worktree", "unlock", self.alpha)


class WorktreePruning(LayoutCase):
    """`git gc` and a worktree whose checkout is gone, as inside an anvil."""

    PRUNE_SETTING = "gc.worktreePruneExpire"
    # Well past the three months `gc.worktreePruneExpire` defaults to.
    STALE_SECONDS = 365 * 24 * 60 * 60

    def setUp(self):
        super().setUp()
        self.clone(self.origin(), self.path("repo"))
        self.git_dir = self.path("repo", ".git")
        self.admin = os.path.join(self.git_dir, "worktrees", "alpha")
        alpha = self.path("repo", "alpha")
        with quiet():
            worktrees.add_worktree(self.git_dir, "alpha", alpha, start="main")
        shutil.rmtree(alpha)
        # Prune age keys on the admin dir's `index`; dating every file covers it.
        stale = os.stat(self.admin).st_mtime - self.STALE_SECONDS
        for parent, _, names in os.walk(self.admin):
            for name in names:
                os.utime(os.path.join(parent, name), (stale, stale))

    def collect_garbage(self):
        git(self.git_dir, "gc", "-q")

    def test_clone_and_init_set_it_in_the_shared_config(self):
        self.init(self.path("empty"))
        for dest in (self.path("repo"), self.path("empty")):
            with self.subTest(dest=dest):
                self.assertEqual(
                    config_value(os.path.join(dest, ".git", "config"),
                                 self.PRUNE_SETTING),
                    "never")

    def test_gc_keeps_the_worktree(self):
        self.collect_garbage()
        self.assertTrue(os.path.isdir(self.admin))

    def test_without_the_setting_gc_prunes_it(self):
        git(self.git_dir, "config", "--unset", self.PRUNE_SETTING)
        self.collect_garbage()
        self.assertFalse(os.path.exists(self.admin))


class GuardedByGitGuard(LayoutCase):
    """The layout survives the mounts an anvil session puts over it.

    The read-only `commondir` the guard plants in every git dir is what would
    otherwise flip the bare repository to reading as a checkout of `work/`.
    """

    def test_the_guard_has_nothing_to_warn_about(self):
        path = self.clone(self.origin(), self.path("work"))
        warnings = []
        gitguard.build_mounts(path, ["/workspace"], warn=warnings.append)
        self.assertFalse([w for w in warnings if "core.bare" in w], warnings)
        self.assertTrue(os.path.isfile(
            os.path.join(self.path("work"), ".git", "commondir")))
        self.assertTrue(self.is_bare(os.path.join(self.path("work"), ".git")))
        self.assertFalse(self.is_bare(path))


if __name__ == "__main__":
    if shutil.which("git") is None:
        sys.stderr.write("git is required for these tests\n")
        sys.exit(1)
    unittest.main(verbosity=2)
