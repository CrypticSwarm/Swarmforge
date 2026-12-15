#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.worktree. Run: python3 tests/test_cli_worktree.py"""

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

if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge import cli, orgs, tmux, worktrees

from git_fixtures import git, quiet
from org_fixtures import OrgCase
from tmux_fixtures import SessionCase

CHECKOUT = "/opt/swarmforge"


class WorktreeCommandCase(SessionCase, OrgCase):
    """An `init` layout at `repo` with one commit on `main`, run from its worktree.

    tmux is the fake server; no org applies until a test writes one.
    """

    def setUp(self):
        super().setUp()
        os.environ.pop(orgs.ORG_ENV, None)
        os.environ["GIT_CEILING_DIRECTORIES"] = self.tmp
        self.out, self.err = io.StringIO(), io.StringIO()
        self.attached = []
        patch = mock.patch.object(tmux, "attach", self.attached.append)
        patch.start()
        self.addCleanup(patch.stop)
        self.root = self.path("repo")
        self.git_dir = os.path.join(self.root, ".git")
        self.main_tree = self.init(self.root, branch="main")
        git(self.main_tree, "commit", "-q", "--allow-empty", "-m", "root")
        self.chdir(self.main_tree)

    def chdir(self, path):
        previous = os.getcwd()
        os.chdir(path)
        self.addCleanup(os.chdir, previous)

    def new(self, *args):
        with quiet():
            return cli.main(["worktree", "new", *args], out=self.out,
                            err=self.err, checkout=CHECKOUT)

    def window(self, path):
        """The fake server's session and window tagged for `path`."""
        for record in self.server.records:
            for window in record["windows"]:
                if window["options"].get(tmux.PATH_OPTION) == path:
                    return record, window
        self.fail("no window tagged for %s" % path)

    def target(self, path, key="session_id"):
        record, window = self.window(path)
        return "%s:%s" % (record[key], window["window_id"])

    def commit_of(self, ref):
        return git(self.git_dir, "rev-parse", ref)

    def called(self, command_name):
        return [call for call in self.server.calls if command_name in call[:2]]


class LayoutTests(WorktreeCommandCase):
    def test_an_ordinary_checkout_is_refused_with_a_pointer_to_clone(self):
        plain = self.path("plain")
        os.makedirs(plain)
        git(plain, "init", "-q")
        git(plain, "commit", "-q", "--allow-empty", "-m", "root")
        self.chdir(plain)
        self.assertEqual(self.new("alpha"), 1)
        self.assertIn("`swarmforge clone`", self.err.getvalue())
        self.assertFalse(os.path.exists(os.path.join(plain, "alpha")))
        self.assertEqual(self.server.calls, [])

    def test_the_layouts_plan_repository_is_refused_as_such(self):
        self.chdir(os.path.join(self.root, "plan"))
        self.assertEqual(self.new("alpha"), 1)
        self.assertIn("is the layout's own repository", self.err.getvalue())
        self.assertNotIn("swarmforge clone", self.err.getvalue())
        self.assertEqual(self.server.calls, [])


class RefusedBeforeAnythingIsMade(WorktreeCommandCase):
    def test_a_bad_name_an_occupied_path_or_an_option_like_ref(self):
        open(os.path.join(self.root, "notes"), "w").close()
        for args, code, reason in (
                (["--", "a b"], 1, "not a usable worktree name"),
                (["plan"], 1, "own repository"),
                (["notes/x"], 1, "cannot go inside"),
                (["fork", "--from=--orphan"], 2, "must not start with '-'")):
            with self.subTest(args=args):
                self.err = io.StringIO()
                self.assertEqual(self.new(*args), code)
                self.assertIn(reason, self.err.getvalue())
        self.assertEqual(git(self.git_dir, "for-each-ref", "--format=%(refname)",
                             "refs/heads"), "refs/heads/main")
        self.assertEqual(len(worktrees.list_worktrees(self.root)), 2)
        self.assertEqual(self.server.calls, [])

    def test_a_session_name_held_by_another_root(self):
        self.server.add_session("repo", [("Repo", "/x", "/x")], root="/x")
        self.assertEqual(self.new("feature/x"), 1)
        self.assertIn("`swarmforge tmux open --name NAME`", self.err.getvalue())
        self.assertFalse(worktrees.has_branch(self.git_dir, "feature/x"))
        self.assertEqual(len(self.server.records[0]["windows"]), 1)

    def test_a_window_left_open_for_a_removed_worktree(self):
        feature = os.path.join(self.root, "feature", "x")
        self.new("feature/x", "-d")
        git(self.root, "worktree", "remove", feature)
        self.assertEqual(self.new("feature/x", "--harness", "claude"), 1)
        self.assertIn("window is still open for %s" % feature, self.err.getvalue())
        self.assertFalse(os.path.exists(feature))
        self.assertEqual(len(self.called("new-window")), 1)
        self.assertEqual(self.called("respawn-window"), [])

    def test_a_tmux_that_cannot_run(self):
        missing = mock.Mock(side_effect=tmux.TmuxError("could not run tmux"))
        with mock.patch.object(tmux, "tmux", missing):
            self.assertEqual(self.new("alpha"), 1)
        self.assertIn("could not run tmux", self.err.getvalue())
        self.assertFalse(worktrees.has_branch(self.git_dir, "alpha"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "alpha")))


class BranchTests(WorktreeCommandCase):
    """`topic` is at the root commit; `main` is one commit past it."""

    def setUp(self):
        super().setUp()
        git(self.main_tree, "branch", "topic")
        git(self.main_tree, "commit", "-q", "--allow-empty", "-m", "second")

    def test_a_slashed_name_works_from_a_subdirectory(self):
        os.makedirs(os.path.join(self.main_tree, "sub", "dir"))
        self.chdir(os.path.join(self.main_tree, "sub", "dir"))
        self.assertEqual(self.new("feature/x", "-d"), 0, self.err.getvalue())
        feature = os.path.join(self.root, "feature", "x")
        self.assertEqual(git(feature, "branch", "--show-current"), "feature/x")

    def test_an_existing_branch_is_checked_out_as_it_stands(self):
        self.assertEqual(self.new("topic", "-d"), 0)
        topic = os.path.join(self.root, "topic")
        self.assertEqual(git(topic, "rev-parse", "HEAD"), self.commit_of("topic"))
        self.assertEqual(git(topic, "branch", "--show-current"), "topic")

    def test_a_new_branch_starts_at_the_default_branch_wherever_it_runs(self):
        self.new("topic", "-d")
        self.chdir(os.path.join(self.root, "topic"))
        self.assertEqual(self.new("fresh", "-d"), 0)
        self.assertEqual(self.commit_of("fresh"), self.commit_of("main"))

    def test_from_picks_where_a_new_branch_starts(self):
        self.assertEqual(self.new("fork", "--from", "topic", "-d"), 0)
        self.assertEqual(self.commit_of("fork"), self.commit_of("topic"))
        self.assertNotEqual(self.commit_of("fork"), self.commit_of("main"))


class WindowTests(WorktreeCommandCase):
    def setUp(self):
        super().setUp()
        self.feature = os.path.join(self.root, "feature", "x")

    def test_a_shell_window_is_named_tagged_and_switched_to(self):
        self.assertEqual(self.new("feature/x"), 0)
        self.assertEqual(self.server.sessions, {"repo": [
            ("Repo", self.root), ("Feature X", self.feature)]})
        self.assertEqual(self.server.tags(), (self.root, [self.root, self.feature]))
        _, window = self.window(self.feature)
        self.assertNotIn("argv", window)
        self.assertNotIn("remain-on-exit", window["options"])
        self.assertEqual(self.called("respawn-window"), [])
        self.assertEqual(self.attached, [self.target(self.feature)])
        self.assertEqual(self.out.getvalue(), "")

    def test_tmux_open_then_recognises_the_window(self):
        self.new("feature/x")
        tmux.open_session(self.root)
        self.assertEqual(self.server.window_list(), ["Repo", "Feature X", "Main"])

    def test_an_org_repo_opens_in_its_org_session(self):
        self.write("acme.yaml", "repos:\n  repo: %s\n" % self.root)
        self.assertEqual(self.new("feature/x", "-d"), 0)
        self.assertEqual(list(self.server.sessions), ["acme-repo"])
        record, _ = self.window(self.feature)
        self.assertEqual(record["options"][tmux.ORG_OPTION], "acme")
        self.assertEqual(self.out.getvalue(),
                         self.target(self.feature, "session_name") + "\n")

    def test_a_users_window_of_that_name_is_left_alone_and_detach_prints_an_id(self):
        record = self.server.add_session("repo", [("Repo", self.root),
                                                  ("Feature X", "/home")])
        users = record["windows"][1]
        self.assertEqual(self.new("feature/x", "--detach"), 0)
        self.assertEqual(users["options"], {})
        self.assertEqual(self.server.tags(), (self.root, [self.root, None, self.feature]))
        self.assertEqual(self.out.getvalue(), "repo:%s\n" % record["windows"][2]["window_id"])
        self.assertEqual(self.attached, [])

    def test_a_harness_starts_once_the_window_is_tagged_and_kept_open(self):
        self.assertEqual(self.new("feature/x", "--harness", "claude"), 0)
        argv = [os.path.join(CHECKOUT, "bin", "swarmforge"), "launch", "claude"]
        opened, = self.called("new-window")
        self.assertNotIn("--", opened)
        respawn, = self.called("respawn-window")
        self.assertEqual(list(respawn[respawn.index("--") + 1:]), argv)
        _, window = self.window(self.feature)
        self.assertEqual((window["argv"], window["directory"]), (argv, self.feature))
        self.assertEqual(window["options_at_start"], {
            tmux.PATH_OPTION: self.feature, "remain-on-exit": "on"})


class RunningTwiceTests(WorktreeCommandCase):
    def test_a_worktree_with_a_window_is_switched_to_and_nothing_launched(self):
        self.new("feature/x", "--harness", "claude")
        self.assertEqual(self.new("feature/x", "--harness", "claude"), 0)
        self.assertEqual(len(self.called("new-window")), 1)
        self.assertEqual(len(self.called("respawn-window")), 1)
        target = self.target(os.path.join(self.root, "feature", "x"))
        self.assertEqual(self.attached, [target, target])
        self.assertEqual(self.new("feature/x", "-d"), 0)
        self.assertEqual(self.attached, [target, target])
        self.assertEqual(self.out.getvalue(), "repo:%s\n" % target.split(":")[1])

    def test_a_worktree_without_a_window_is_refused_and_no_session_made(self):
        alpha = os.path.join(self.root, "alpha")
        git(self.main_tree, "worktree", "add", "-q", "-b", "alpha", alpha)
        for name in ("alpha", "main"):
            with self.subTest(name=name):
                self.assertEqual(self.new(name, "--harness", "claude"), 1)
                self.assertIn("run `swarmforge launch` in it", self.err.getvalue())
                self.assertEqual(self.server.sessions, {})
        self.assertEqual(git(alpha, "rev-parse", "HEAD"), self.commit_of("main"))

    def test_a_worktree_missing_from_an_open_session_is_refused(self):
        self.new("feature/x", "-d")
        self.assertEqual(self.new("main", "--harness", "claude"), 1)
        self.assertIn("run `swarmforge launch` in it", self.err.getvalue())
        self.assertEqual(self.server.window_list(), ["Repo", "Feature X"])
        self.assertEqual(len(self.called("new-window")), 1)
        self.assertEqual(self.attached, [])


if __name__ == "__main__":
    unittest.main()
