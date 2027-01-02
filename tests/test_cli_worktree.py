#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.worktree. Run: python3 tests/test_cli_worktree.py"""

import copy
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the command's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge import anvil, cli, command, harness, names, orgs, tmux, worktrees
from swarmforge.anvil import DockerError
from swarmforge.cli import worktree

from anvil_fixtures import OPENING_TEXT, private_tempdir, write_message
from git_fixtures import git, quiet
from org_fixtures import OrgCase
from tmux_fixtures import SessionCase

CHECKOUT = "/opt/swarmforge"

BUFFER = "swarmforge-message-T0k_en-1"


class FakeDocker:
    """Docker holding each container named in `polls` for that many checks, and `mounts`, or raising `error`."""

    def __init__(self, polls=None, error=None):
        self.polls = dict(polls or {})
        self.error = error
        self.asked = []
        self.mounts = {}

    def mount_sources(self):
        self.asked.append(self.mount_sources)
        if self.error:
            raise self.error
        return self.mounts

    def container_exists(self, name):
        self.asked.append(name)
        if self.error:
            raise self.error
        if not self.polls.get(name):
            return False
        self.polls[name] -= 1
        return True


class WorktreeCommandCase(SessionCase, OrgCase):
    """An `init` layout at `repo` with one commit on `main`, run from its worktree.

    tmux is the fake server and docker a FakeDocker with no containers; no
    org applies until a test writes one.
    """

    def setUp(self):
        super().setUp()
        os.environ.pop(orgs.ORG_ENV, None)
        os.environ["GIT_CEILING_DIRECTORIES"] = self.tmp
        self.out, self.err = io.StringIO(), io.StringIO()
        self.attached = []
        self.docker = FakeDocker()
        for patch in (mock.patch.object(tmux, "attach", self.attached.append),
                      mock.patch.object(worktree, "DockerCLI", lambda: self.docker)):
            patch.start()
            self.addCleanup(patch.stop)
        self.root = self.path("repo")
        self.git_dir = os.path.join(self.root, ".git")
        self.main_tree = self.init(self.root, branch="main")
        git(self.main_tree, "commit", "-q", "--allow-empty", "-m", "root")
        self.chdir(self.main_tree)

    def new(self, *args):
        with quiet():
            return cli.main(["worktree", "new", *args], out=self.out,
                            err=self.err, checkout=CHECKOUT)

    def close(self, *args):
        with quiet():
            return cli.main(["worktree", "close", *args], out=self.out,
                            err=self.err, checkout=CHECKOUT)

    def tagged(self):
        return [window["options"].get(tmux.PATH_OPTION)
                for record in self.server.records for window in record["windows"]]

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


class LaunchOptionTests(WorktreeCommandCase):
    """The options `new` passes to the window's `swarmforge launch`."""

    def setUp(self):
        super().setUp()
        private_tempdir(self)
        self.private = anvil.opening_message_dir()
        self.feature = os.path.join(self.root, "feature", "x")

    def launched(self):
        _, window = self.window(self.feature)
        return window["argv"]

    def copies(self):
        return os.listdir(self.private) if os.path.exists(self.private) else []

    def run_launch(self, environment=None):
        """The make argv and message, None for none, the window's launch hands make.

        It runs with only `environment`, by default the window's own,
        telling it the temp dir, as when the tmux server's differs.
        """
        handed = []

        def run_make(make, on_hangup):
            name, _, path = make[-1].partition("=")
            data = None
            if name == "OPENING_MESSAGE_FILE":
                with open(path, "rb") as handle:
                    data = handle.read()
            handed.append((make, data))
            return 0

        _, window = self.window(self.feature)
        if environment is None:
            environment = dict(word.split("=", 1) for word in window["env"])
        self.chdir(self.feature)
        with mock.patch.object(command, "run_foreground", run_make), \
                mock.patch.object(tempfile, "tempdir", None), \
                mock.patch.dict(os.environ, environment):
            self.assertEqual(cli.main(window["argv"][1:], out=self.out,
                                      err=self.err, checkout=CHECKOUT), 0)
        return handed[0]

    def test_no_prompt_passes_through(self):
        self.assertEqual(self.new("feature/x", "--harness", "claude", "--no-prompt"), 0)
        self.assertEqual(self.launched()[1:], ["launch", "claude", "--no-prompt"])
        self.assertEqual(self.window(self.feature)[1]["env"], [])

    def test_plan_passes_through_only_when_given(self):
        self.assertEqual(self.new("feature/x", "--harness", "claude", "--plan", "-d"), 0)
        self.assertEqual(self.launched()[1:], ["launch", "claude", "--plan"])
        self.assertIn("MOUNT_PLAN=1", self.run_launch()[0])
        sibling = os.path.join(self.root, "feature", "y")
        self.assertEqual(self.new("feature/y", "--harness", "claude", "-d"), 0)
        self.assertEqual(self.window(sibling)[1]["argv"][1:], ["launch", "claude"])

    def test_launch_options_need_a_harness(self):
        for args in (["-m", "hi"], ["--message-file", write_message(self.path("m"))],
                     ["--no-prompt"], ["--plan"], ["--message-buffer", BUFFER]):
            with self.subTest(args=args[0]):
                self.err = io.StringIO()
                self.assertEqual(self.new("feature/x", *args), 2)
                self.assertIn("need --harness", self.err.getvalue())
        self.assertFalse(worktrees.has_branch(self.git_dir, "feature/x"))
        self.assertEqual(self.server.calls, [])
        self.assertEqual(self.copies(), [])

    def test_the_two_message_options_exclude_each_other(self):
        self.assertEqual(self.new("feature/x", "--harness", "claude", "-m", "hi",
                                  "--message-file", write_message(self.path("m"))), 2)
        self.assertIn("not allowed with", self.err.getvalue())

    def test_a_message_reaches_launch_only_as_a_private_copys_path(self):
        source = write_message(self.path("message"))
        for name, args in (("feature/x", ["-m", OPENING_TEXT]),
                           ("feature/y", ["--message-file", source])):
            with self.subTest(args=args[0]):
                self.server.calls.clear()
                self.feature = os.path.join(self.root, name)
                self.assertEqual(self.new(name, "--harness", "claude", *args), 0)
                argv = self.launched()
                self.assertEqual(argv[1:-1], ["launch", "claude", "--message-copy"])
                self.assertEqual(os.path.dirname(argv[-1]), self.private)
                self.assertEqual(self.window(self.feature)[1]["env"],
                                 ["TMPDIR=" + tempfile.gettempdir()])
                make, data = self.run_launch()
                self.assertEqual(self.err.getvalue(), "")
                self.assertEqual(data, OPENING_TEXT.encode())
                self.assertEqual(make[-1], "OPENING_MESSAGE_FILE=" + argv[-1])
                for word in [*make, *(w for call in self.server.calls for w in call)]:
                    self.assertNotIn("start here", word)
                self.assertEqual(self.copies(), [])
        self.assertTrue(os.path.exists(source))

    def test_the_windows_command_starts_a_session_once_its_copy_is_gone(self):
        self.assertEqual(self.new("feature/x", "--harness", "claude", "-m", OPENING_TEXT), 0)
        first, data = self.run_launch()
        self.assertEqual(data, OPENING_TEXT.encode())
        self.assertEqual(self.copies(), [])
        server_tmp = self.path("server-tmp")
        os.mkdir(server_tmp)
        for environment in (None, {"TMPDIR": server_tmp}):
            with self.subTest(environment=environment):
                self.err = io.StringIO()
                make, data = self.run_launch(environment)
                self.assertEqual((make, data), (first[:-1], None))
                self.assertEqual(self.err.getvalue(), "swarmforge: %s is gone, so its "
                                 "opening message was delivered or discarded already; "
                                 "starting without one\n" % self.launched()[-1])

    def test_an_unusable_message_is_refused_before_anything_is_made(self):
        for args in (["-m", "start here \udcff"],
                     ["--message-file", write_message(self.path("bad"), b"\xff")],
                     ["--message-file", self.path("missing")]):
            with self.subTest(args=args):
                self.err = io.StringIO()
                self.assertEqual(self.new("feature/x", "--harness", "claude", *args), 1)
                self.assertIn("opening message", self.err.getvalue())
                self.assertNotIn("start here", self.err.getvalue())
        self.assertFalse(worktrees.has_branch(self.git_dir, "feature/x"))
        self.assertEqual(self.server.calls, [])
        self.assertEqual(self.copies(), [])

    def set_buffer(self, text=OPENING_TEXT):
        self.server("set-buffer", "-b", BUFFER, "--", text)
        self.server.calls.clear()

    def test_a_buffers_message_reaches_launch_as_a_copy_and_the_buffer_is_gone(self):
        self.set_buffer()
        self.assertEqual(self.new("feature/x", "--harness", "claude",
                                  "--message-buffer", BUFFER), 0, self.err.getvalue())
        argv = self.launched()
        self.assertEqual(argv[1:-1], ["launch", "claude", "--message-copy"])
        self.assertEqual(self.server.buffers, {})
        self.assertEqual(self.server.calls[:2], [("show-buffer", "-b", BUFFER),
                                                 ("delete-buffer", "-b", BUFFER)])
        make, data = self.run_launch()
        self.assertEqual(self.err.getvalue(), "")
        self.assertEqual(data, OPENING_TEXT.encode())
        for word in [*make, *(w for call in self.server.calls for w in call)]:
            self.assertNotIn("start here", word)
        self.assertEqual(self.copies(), [])

    def test_a_buffer_is_consumed_even_when_its_message_is_refused(self):
        self.set_buffer("start here \udcff")
        self.assertEqual(self.new("feature/x", "--harness", "claude",
                                  "--message-buffer", BUFFER), 1)
        self.assertIn("the opening message is not UTF-8", self.err.getvalue())
        self.assertEqual(self.server.buffers, {})
        self.assertFalse(worktrees.has_branch(self.git_dir, "feature/x"))
        self.assertEqual(self.copies(), [])

    def test_a_missing_buffer_is_refused_before_anything_is_made(self):
        self.assertEqual(self.new("feature/x", "--harness", "claude",
                                  "--message-buffer", BUFFER), 1)
        self.assertIn("unknown buffer", self.err.getvalue())
        self.assertFalse(worktrees.has_branch(self.git_dir, "feature/x"))
        self.assertEqual(self.called("new-window"), [])
        self.assertEqual(self.copies(), [])

    def test_only_a_swarmforge_message_buffer_is_read(self):
        self.set_buffer()
        for name in ("buffer0", "swarmforge-message-", "swarmforge-message-a b",
                     "swarmforge-message-a\n", "swarmforge-message-a.b",
                     "swarmforge-message-" + "a" * 65):
            with self.subTest(name=name):
                self.err = io.StringIO()
                self.assertEqual(self.new("feature/x", "--harness", "claude",
                                          "--message-buffer", name), 2)
                self.assertIn("must be swarmforge-message-", self.err.getvalue())
        self.assertEqual(self.new("feature/x", "--harness", "claude", "-m", "hi",
                                  "--message-buffer", BUFFER), 2)
        self.assertIn("not allowed with", self.err.getvalue())
        self.assertEqual(self.server.calls, [])
        self.assertIn(BUFFER, self.server.buffers)

    def test_the_copy_is_discarded_when_no_launch_starts(self):
        failing = mock.Mock(side_effect=tmux.TmuxError("respawn failed"))
        with mock.patch.object(tmux, "respawn_window", failing):
            self.assertEqual(self.new("feature/x", "--harness", "claude", "-m", "hi"), 1)
        self.assertEqual(self.copies(), [])
        self.assertIn("respawn failed", self.err.getvalue())
        self.assertEqual(self.new("feature/x", "--harness", "claude"), 0)
        self.err = io.StringIO()
        self.assertEqual(self.new("feature/x", "--harness", "claude", "-m", "hi"), 0)
        self.assertEqual(self.err.getvalue(), "swarmforge: %s already has a window, "
                         "so the opening message was not delivered\n" % self.feature)
        self.assertEqual(len(self.called("respawn-window")), 1)
        self.assertEqual(self.copies(), [])

    def test_a_private_copy_given_as_the_file_is_copied_and_kept(self):
        own = anvil.write_opening_message_copy(OPENING_TEXT.encode())
        for _ in range(2):
            self.assertEqual(self.new("feature/x", "--harness", "claude",
                                      "--message-file", own), 0)
            self.assertNotEqual(self.launched()[-1], own)
            self.assertTrue(os.path.exists(own))

    def test_a_temp_dir_tmux_would_split_at_is_refused_before_anything_is_made(self):
        split = os.path.join(tempfile.gettempdir(), "x;")
        os.mkdir(split)
        with mock.patch.object(tempfile, "tempdir", split):
            self.assertEqual(self.new("feature/x", "--harness", "claude", "-m", "hi"), 1)
            self.assertEqual(os.listdir(anvil.opening_message_dir()), [])
        self.assertRegex(self.err.getvalue(), r"\Aswarmforge: .*may not end in ';'")
        self.assertFalse(worktrees.has_branch(self.git_dir, "feature/x"))
        self.assertEqual(self.called("new-window"), [])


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

    def test_a_worktree_without_a_window_or_anvil_gets_one_launched(self):
        alpha = os.path.join(self.root, "alpha")
        git(self.main_tree, "worktree", "add", "-q", "-b", "alpha", alpha)
        git(self.main_tree, "commit", "-q", "--allow-empty", "-m", "second")
        for name, path in (("alpha", alpha), ("main", self.main_tree)):
            with self.subTest(name=name):
                self.assertEqual(self.new(name, "--harness", "claude", "-d"), 0,
                                 self.err.getvalue())
                _, window = self.window(path)
                self.assertEqual(window["argv"][1:], ["launch", "claude"])
                self.assertEqual(set(self.docker.asked[-len(harness.names()):]), {
                    names.anvil_container_name(each, path) for each in harness.names()})
        self.assertEqual(self.server.window_list(), ["Repo", "Alpha", "Main"])
        self.assertEqual(git(alpha, "rev-parse", "HEAD"), self.commit_of("main~"))

    def test_a_worktree_without_a_window_but_with_an_anvil_is_refused(self):
        self.new("feature/x", "-d")
        container = names.anvil_container_name("codex", self.main_tree)
        self.docker.polls[container] = 100
        before = copy.deepcopy(self.server.records)
        self.assertEqual(self.new("main", "--harness", "claude"), 1)
        self.assertIn("container %s is there for %s, which has no tagged window, so "
                      "none was opened" % (container, self.main_tree), self.err.getvalue())
        self.assertEqual(self.server.records, before)
        self.assertEqual(self.attached, [])

    def test_a_docker_that_cannot_answer_refuses_before_tmux_is_changed(self):
        self.new("feature/x", "-d")
        self.docker.error = DockerError("could not run docker: No such file")
        before = copy.deepcopy(self.server.records)
        self.assertEqual(self.new("main", "--harness", "claude"), 1)
        self.assertIn("swarmforge: could not run docker", self.err.getvalue())
        self.assertEqual(self.server.records, before)

    def test_without_a_harness_docker_is_not_asked_and_a_shell_opens(self):
        self.docker.error = DockerError("could not run docker: No such file")
        for name, path in (("feature/x", os.path.join(self.root, "feature", "x")),
                           ("main", self.main_tree)):
            with self.subTest(name=name):
                self.assertEqual(self.new(name, "-d"), 0, self.err.getvalue())
                self.assertNotIn("argv", self.window(path)[1])
        self.assertEqual(self.docker.asked, [])

    def test_a_worktree_removed_while_its_anvil_runs_is_not_made_again(self):
        feature = os.path.join(self.root, "feature", "x")
        self.new("feature/x", "-d")
        _, window = self.window(feature)
        self.server("kill-window", "-t", window["window_id"])
        git(self.root, "worktree", "remove", feature)
        self.docker.polls[names.anvil_container_name("claude", feature)] = 100
        before = copy.deepcopy(self.server.records)
        self.assertEqual(self.new("feature/x", "--harness", "claude"), 1)
        self.assertIn("which has no tagged window, so none was opened", self.err.getvalue())
        self.assertFalse(os.path.exists(feature))
        self.assertEqual(self.server.records, before)

    def test_a_worktree_off_its_branch_is_refused_before_tmux_is_changed(self):
        alpha = os.path.join(self.root, "alpha")
        git(self.main_tree, "worktree", "add", "-q", "-b", "alpha", alpha)
        self.new("feature/x", "-d")
        before = copy.deepcopy(self.server.records)
        for args, on in ((["switch", "-q", "-c", "other"], "branch other"),
                         (["switch", "-q", "--detach"], "a detached HEAD")):
            with self.subTest(on=on):
                git(alpha, *args)
                self.err = io.StringIO()
                self.assertEqual(self.new("alpha", "--harness", "claude"), 1)
                self.assertIn("%s is on %s, not branch alpha, so no window was opened"
                              % (alpha, on), self.err.getvalue())
                self.assertEqual(self.server.records, before)
        self.assertEqual(self.docker.asked, [])

    def test_an_untagged_window_of_its_name_is_left_alone_and_another_opened(self):
        alpha = os.path.join(self.root, "alpha")
        git(self.main_tree, "worktree", "add", "-q", "-b", "alpha", alpha)
        record = self.server.add_session("repo", [("Repo", self.root), ("Alpha", alpha)])
        old = record["windows"][1]
        self.assertEqual(self.new("alpha", "--harness", "claude", "-d"), 0, self.err.getvalue())
        self.assertEqual(old["options"], {})
        self.assertNotIn("argv", old)
        self.assertEqual(self.server.tags(), (self.root, [self.root, None, alpha]))
        self.assertEqual(self.window(alpha)[1]["argv"][1:], ["launch", "claude"])

    def test_a_failed_launch_closes_the_window_it_opened_and_a_retry_launches(self):
        feature = os.path.join(self.root, "feature", "x")
        failing = mock.Mock(side_effect=tmux.TmuxError("respawn failed", 1))
        with mock.patch.object(tmux, "respawn_window", failing):
            self.assertEqual(self.new("feature/x", "--harness", "claude"), 1)
        self.assertIn("respawn failed; the window opened for %s was closed, and the "
                      "directory kept" % feature, self.err.getvalue())
        self.assertEqual(self.server.tags(), (None, [self.root]))
        self.assertEqual(self.attached, [])
        self.assertEqual(git(feature, "branch", "--show-current"), "feature/x")
        self.assertEqual(self.new("feature/x", "--harness", "claude"), 0, self.err.getvalue())
        _, window = self.window(feature)
        self.assertEqual(window["argv"][1:], ["launch", "claude"])
        self.assertEqual(self.server.tags(), (self.root, [self.root, feature]))
        self.assertEqual(self.attached, [self.target(feature)])

    def test_a_window_that_cannot_be_closed_after_a_failed_launch_is_reported(self):
        feature = os.path.join(self.root, "feature", "x")
        respawn = mock.Mock(side_effect=tmux.TmuxError("respawn failed", 1))
        kill = mock.Mock(side_effect=tmux.TmuxError("kill failed", 1))
        with mock.patch.object(tmux, "respawn_window", respawn), \
                mock.patch.object(tmux, "kill_window", kill):
            self.assertEqual(self.new("feature/x", "--harness", "claude"), 1)
        self.assertIn("respawn failed; the window opened for %s could not be closed "
                      "(kill failed), and the directory kept" % feature, self.err.getvalue())
        self.assertTrue(os.path.isdir(feature))


class Launched(Exception):
    """Raised by the stand-in for exec, which never returns."""


class HereTests(WorktreeCommandCase):
    """`new --here` from the one window of session `home`, its exec recorded."""

    def setUp(self):
        super().setUp()
        private_tempdir(self)
        self.feature = os.path.join(self.root, "feature", "x")
        self.this = self.server.add_session("home", [("bash", "/home")])["windows"][0]
        self.execs = []
        for patch in (mock.patch.dict(os.environ, {"TMUX_PANE": self.this["pane_id"]}),
                      mock.patch.object(os, "execvp", self.execvp)):
            patch.start()
            self.addCleanup(patch.stop)

    def execvp(self, path, argv):
        message = None
        if "--message-copy" in argv:
            with open(argv[-1], "rb") as handle:
                message = handle.read()
        self.execs.append((path, argv, os.getcwd(), os.environ["PWD"], message))
        raise Launched()

    def here(self, *args):
        with self.assertRaises(Launched):
            self.new(*args, "--here", "--harness", "claude")

    def test_this_window_is_moved_named_and_tagged_as_a_new_one_would_be(self):
        self.write("acme.yaml", "repos:\n  repo: %s\n" % self.root)
        self.here("feature/x")
        sibling = os.path.join(self.root, "feature", "y")
        self.assertEqual(self.new("feature/y", "--harness", "claude", "-d"), 0)
        self.assertEqual(list(self.server.sessions), ["acme-repo"])
        self.assertEqual(self.server.window_list("acme-repo"),
                         ["Repo", "Feature X", "Feature Y"])
        self.assertEqual(self.server.tags("acme-repo"),
                         (self.root, [self.root, self.feature, sibling]))
        record, moved = self.window(self.feature)
        self.assertIs(moved, self.this)
        self.assertEqual(record["options"][tmux.ORG_OPTION], "acme")
        _, opened = self.window(sibling)
        self.assertEqual(moved["options"],
                         dict(opened["options"], **{tmux.PATH_OPTION: self.feature}))
        self.assertEqual(self.attached, [])

    def test_an_untagged_window_of_the_repos_own_session_moves_within_it(self):
        self.new("feature/y", "-d")
        record, _ = self.window(self.root)
        self.this = self.server.add_window(record, "python3", self.root)
        os.environ["TMUX_PANE"] = self.this["pane_id"]
        self.here("feature/x")
        self.assertEqual(list(self.server.sessions), ["home", "repo"])
        self.assertEqual(self.server.window_list(), ["Repo", "Feature Y", "Feature X"])
        self.assertIs(self.window(self.feature)[1], self.this)
        self.assertEqual(self.this["options"], {"remain-on-exit": "on",
                                                tmux.PATH_OPTION: self.feature})

    def test_kept_open_first_then_launch_replaces_this_process_in_the_worktree(self):
        self.server("set-buffer", "-b", BUFFER, "--", OPENING_TEXT)
        self.server.calls.clear()
        self.here("feature/x", "--no-prompt", "--plan", "--message-buffer", BUFFER)
        self.assertEqual(self.server.calls[:3], [
            ("display-message", "-p", "-t", self.this["pane_id"],
             "#{window_id}\t#{%s}" % tmux.PATH_OPTION),
            ("set-option", "-w", "-t", self.this["window_id"], "remain-on-exit", "on"),
            ("show-buffer", "-b", BUFFER)])
        (path, argv, cwd, pwd, message), = self.execs
        self.assertEqual(argv[:-1], [path, "launch", "claude", "--no-prompt",
                                     "--plan", "--message-copy"])
        self.assertEqual(path, os.path.join(CHECKOUT, "bin", "swarmforge"))
        self.assertEqual(os.path.dirname(argv[-1]), anvil.opening_message_dir())
        self.assertEqual(message, OPENING_TEXT.encode())
        self.assertEqual((os.path.realpath(cwd), pwd),
                         (os.path.realpath(self.feature), self.feature))
        self.assertEqual(self.called("new-window") + self.called("respawn-window"), [])
        for word in (word for call in self.server.calls for word in call):
            self.assertNotIn("start here", word)

    def test_refused_without_a_harness_or_with_detach(self):
        for args, reason in ((["--here"], "need --harness"),
                             (["--here", "-d", "--harness", "claude"], "not allowed with")):
            with self.subTest(args=args):
                self.err = io.StringIO()
                self.assertEqual(self.new("feature/x", *args), 2)
                self.assertIn(reason, self.err.getvalue())
        self.assertEqual(self.server.calls, [])

    def test_refused_outside_tmux(self):
        del os.environ["TMUX_PANE"]
        self.assertEqual(self.new("feature/x", "--here", "--harness", "claude"), 1)
        self.assertIn("TMUX_PANE is not set", self.err.getvalue())
        self.assertEqual(self.server.calls, [])
        self.assertFalse(worktrees.has_branch(self.git_dir, "feature/x"))

    def test_a_worktree_with_a_window_has_neither_window_touched(self):
        self.new("feature/x", "--harness", "claude", "-d")
        before = copy.deepcopy(self.server.records)
        self.assertEqual(self.new("feature/x", "--here", "--harness", "claude"), 1)
        self.assertIn("%s already has a window, so nothing was launched here"
                      % self.feature, self.err.getvalue())
        self.assertEqual(self.this["options"].pop("remain-on-exit"), "on")
        self.assertEqual(self.server.records, before)
        self.assertEqual(self.execs, [])

    def test_a_worktree_without_a_window_or_anvil_takes_this_one(self):
        self.new("feature/x", "-d")
        alpha = os.path.join(self.root, "alpha")
        git(self.main_tree, "worktree", "add", "-q", "-b", "alpha", alpha)
        self.here("alpha")
        self.assertEqual(self.server.window_list(), ["Repo", "Feature X", "Alpha"])
        self.assertIs(self.window(alpha)[1], self.this)
        (_, argv, cwd, _, _), = self.execs
        self.assertEqual(argv[1:], ["launch", "claude"])
        self.assertEqual(os.path.realpath(cwd), os.path.realpath(alpha))

    def test_a_worktree_without_a_window_but_with_an_anvil_is_refused(self):
        alpha = os.path.join(self.root, "alpha")
        git(self.main_tree, "worktree", "add", "-q", "-b", "alpha", alpha)
        self.docker.polls[names.anvil_container_name("claude", alpha)] = 100
        self.assertEqual(self.new("alpha", "--here", "--harness", "claude"), 1)
        self.assertIn("which has no tagged window, so none was opened", self.err.getvalue())
        self.assertEqual(self.called("move-window"), [])
        self.assertEqual(self.execs, [])

    def test_a_worktrees_own_window_of_any_repository_is_refused_untouched(self):
        self.new("feature/y", "-d")
        _, own = self.window(os.path.join(self.root, "feature", "y"))
        other = self.server.add_session("other", [("Feat", "/other/feat", "/other/feat")],
                                        root="/other")["windows"][0]
        for window, tag in ((own, own["options"][tmux.PATH_OPTION]),
                            (other, "/other/feat")):
            with self.subTest(tag=tag):
                before = copy.deepcopy(self.server.records)
                os.environ["TMUX_PANE"] = window["pane_id"]
                self.err = io.StringIO()
                self.assertEqual(self.new("feature/x", "--here", "--harness", "claude"), 1)
                self.assertIn("this window is %s's own; run --here from a new window"
                              % tag, self.err.getvalue())
                self.assertEqual(self.server.records, before)
        self.assertFalse(worktrees.has_branch(self.git_dir, "feature/x"))
        self.assertEqual(self.execs, [])

    def test_a_launch_tmux_would_split_is_refused_before_anything_is_made(self):
        split = os.path.join(tempfile.gettempdir(), "x;")
        os.mkdir(split)
        with mock.patch.object(tempfile, "tempdir", split):
            self.assertEqual(self.new("feature/x", "--here", "--harness", "claude",
                                      "-m", "hi"), 1)
        self.assertIn("may not end in ';'", self.err.getvalue())
        self.assertFalse(worktrees.has_branch(self.git_dir, "feature/x"))
        self.assertEqual((self.called("move-window"), self.execs), ([], []))

    def test_a_launch_that_cannot_run_is_reported_and_its_copy_discarded(self):
        missing = FileNotFoundError(2, "No such file or directory")
        with mock.patch.object(os, "execvp", side_effect=missing):
            self.assertEqual(self.new("feature/x", "--here", "--harness", "claude",
                                      "-m", "hi"), 1)
        self.assertIn("could not run %s" % os.path.join(CHECKOUT, "bin", "swarmforge"),
                      self.err.getvalue())
        self.assertEqual(os.listdir(anvil.opening_message_dir()), [])


class ProjectTests(WorktreeCommandCase):
    """Org acme's project shop of repos api and web at `shop/`, run from its root."""

    def setUp(self):
        super().setUp()
        private_tempdir(self)
        self.shop = self.path("shop")
        self.write_project(self.shop, {name: self.origin(others=(), name=name)
                                       for name in ("api", "web")})
        self.chdir(self.shop)

    def workspace(self, name):
        return os.path.join(self.shop, name)

    def branch_of(self, workspace, repo):
        return git(os.path.join(workspace, repo), "branch", "--show-current")

    def test_a_new_workspace_from_the_root_or_plan_opens_in_the_project_session(self):
        for cwd, name in ((self.shop, "v1"), (os.path.join(self.shop, "plan"), "v2")):
            with self.subTest(cwd=cwd):
                self.chdir(cwd)
                self.assertEqual(self.new(name, "-d"), 0, self.err.getvalue())
                for repo in ("api", "web"):
                    self.assertEqual(self.branch_of(self.workspace(name), repo), name)
        v1, v2 = self.workspace("v1"), self.workspace("v2")
        self.assertEqual(self.server.sessions, {"acme-shop": [
            ("Project", self.shop), ("V1", v1), ("V2", v2)]})
        self.assertEqual(self.server.tags("acme-shop"), (self.shop, [self.shop, v1, v2]))
        record, _ = self.window(v2)
        self.assertEqual(record["options"][tmux.ORG_OPTION], "acme")
        self.assertEqual(self.out.getvalue().splitlines()[-1],
                         self.target(v2, "session_name"))

    def test_deep_in_a_workspaces_repo_it_makes_a_workspace_not_a_worktree_of_that_repo(self):
        deep = os.path.join(self.add_workspace(self.shop, "v1", ("api", "web")), "web", "src")
        os.makedirs(deep)
        self.chdir(deep)
        self.assertEqual(self.new("v2", "-d"), 0, self.err.getvalue())
        self.assertEqual(sorted(os.listdir(self.workspace("v2"))), ["api", "web"])
        self.assertFalse(os.path.exists(os.path.join(deep, "v2")))
        self.assertEqual(git(self.workspace("v2"), "-C", "web", "rev-parse", "HEAD"),
                         git(self.path("web"), "rev-parse", "main"))

    def test_an_existing_workspace_gains_the_repo_it_lacks_and_a_window_whatever_its_branch(self):
        v1 = self.add_workspace(self.shop, "v1", ("api",))
        git(os.path.join(v1, "api"), "switch", "-q", "-c", "other")
        self.assertEqual(self.new("v1", "-d"), 0, self.err.getvalue())
        self.assertEqual((self.branch_of(v1, "api"), self.branch_of(v1, "web")), ("other", "v1"))
        self.window(v1)

    def test_a_workspace_with_a_window_gains_a_lacking_repo_then_is_switched_to(self):
        v1 = self.workspace("v1")
        self.new("v1", "--harness", "claude")
        git(self.shop, "-C", "web.git", "worktree", "remove", os.path.join(v1, "web"))
        self.assertEqual(self.new("v1", "--harness", "claude", "-m", "hi"), 0)
        self.assertIn("%s already has a window, so the opening message was not delivered"
                      % v1, self.err.getvalue())
        self.assertEqual(self.branch_of(v1, "web"), "v1")
        self.assertEqual((len(self.called("new-window")), len(self.called("respawn-window"))),
                         (1, 1))
        self.assertEqual(self.attached, [self.target(v1)] * 2)
        self.assertEqual(self.docker.asked[len(harness.names()):], [self.docker.mount_sources])

    def test_a_workspace_any_container_mounts_gains_no_repo_and_the_copy_is_discarded(self):
        v1 = self.workspace("v1")
        self.new("v1", "--harness", "claude")
        git(self.shop, "-C", "web.git", "worktree", "remove", os.path.join(v1, "web"))
        self.docker.mounts = {"claude-api": ["/home", os.path.join(v1, "api")],
                              "root": [self.shop], "v10": [v1 + "0"], "tmpfs": [""]}
        self.chdir(os.path.join(v1, "api"))
        for args in (["--harness", "claude", "-m", "hi"], []):
            with self.subTest(args=args):
                self.err = io.StringIO()
                self.assertEqual(self.new("v1", *args), 1)
                self.assertIn("the container claude-api mounts %s, whose session keeps the "
                              "repos it started with, so web was not added;" % v1,
                              self.err.getvalue())
                self.assertIn("`docker rm claude-api`", self.err.getvalue())
                self.assertFalse(os.path.exists(os.path.join(v1, "web")))
                self.assertEqual(os.listdir(anvil.opening_message_dir()), [])
        self.assertEqual(len(self.attached), 1)

    def test_a_docker_that_cannot_say_refuses_extending_with_nothing_made(self):
        v1 = self.add_workspace(self.shop, "v1", ("api",))
        self.docker.error = DockerError("could not run docker: No such file")
        self.assertEqual(self.new("v1", "-m", "hi", "--harness", "claude"), 1)
        self.assertIn("could not run docker", self.err.getvalue())
        self.assertFalse(os.path.exists(os.path.join(v1, "web")))
        self.assertEqual(os.listdir(anvil.opening_message_dir()), [])
        self.assertEqual(self.server.records, [])

    def test_a_new_name_whose_path_still_has_a_tagged_window_is_refused(self):
        v1 = self.workspace("v1")
        self.new("v1", "-d")
        for repo in ("api", "web"):
            git(self.shop, "-C", repo + ".git", "worktree", "remove", os.path.join(v1, repo))
        os.rmdir(v1)
        self.assertEqual(self.new("v1"), 1)
        self.assertIn("a tmux window is still open for %s" % v1, self.err.getvalue())
        self.assertFalse(os.path.exists(v1))

    def test_a_start_point_missing_in_one_repo_is_refused_with_nothing_made(self):
        git(self.shop, "-C", "api.git", "branch", "only-api", "origin/main")
        self.assertEqual(self.new("v1", "--from", "only-api"), 1)
        self.assertIn("only-api is not a commit in web", self.err.getvalue())
        self.assertFalse(os.path.exists(self.workspace("v1")))
        self.assertFalse(worktrees.has_branch(os.path.join(self.shop, "api.git"), "v1"))
        self.assertEqual(self.server.records, [])

    def test_a_harness_launches_in_the_workspace_unless_an_anvil_is_there_for_it(self):
        v1, v2 = self.workspace("v1"), self.workspace("v2")
        self.assertEqual(self.new("v1", "--harness", "claude", "-d"), 0, self.err.getvalue())
        _, window = self.window(v1)
        self.assertEqual((window["argv"][1:], window["directory"]), (["launch", "claude"], v1))
        self.docker.polls[names.anvil_container_name("codex", v2)] = 100
        self.assertEqual(self.new("v2", "--harness", "claude"), 1)
        self.assertIn("is there for %s, which has no tagged window, so none was opened" % v2,
                      self.err.getvalue())
        self.assertFalse(os.path.exists(v2))

    def test_here_takes_this_window_into_the_session_but_not_from_a_tagged_one(self):
        this = self.server.add_session("home", [("bash", "/home")])["windows"][0]
        execvp = mock.Mock(side_effect=Launched)
        with mock.patch.dict(os.environ, {"TMUX_PANE": this["pane_id"]}), \
                mock.patch.object(os, "execvp", execvp), self.assertRaises(Launched):
            self.new("v1", "--here", "--harness", "claude")
        self.assertEqual(os.getcwd(), self.workspace("v1"))
        self.assertEqual(execvp.call_args[0][1][1:], ["launch", "claude"])
        self.assertEqual(self.server.window_list("acme-shop"), ["Project", "V1"])
        self.assertIs(self.window(self.workspace("v1"))[1], this)
        _, project = self.window(self.shop)
        with mock.patch.dict(os.environ, {"TMUX_PANE": project["pane_id"]}):
            self.assertEqual(self.new("v2", "--here", "--harness", "claude"), 1)
        self.assertIn("this window is %s's own" % self.shop, self.err.getvalue())

    def test_another_org_picked_is_refused(self):
        os.environ[orgs.ORG_ENV] = "other"
        self.assertEqual(self.new("v1"), 1)
        self.assertIn("is in project shop of org acme, not of org other, picked by "
                      "SWARMFORGE_ORG", self.err.getvalue())
        self.assertFalse(os.path.exists(self.workspace("v1")))


class CloseTests(WorktreeCommandCase):
    """`feature/x` is open in its window, with no anvil container until a test adds one."""

    def setUp(self):
        super().setUp()
        self.feature = os.path.join(self.root, "feature", "x")
        self.new("feature/x", "-d")
        self.container = names.anvil_container_name("claude", self.feature)
        os.environ.pop("TMUX_PANE", None)
        patch = mock.patch.object(worktree, "POLL_INTERVAL", 0)
        patch.start()
        self.addCleanup(patch.stop)

    def assert_untouched(self):
        """Neither the window nor the worktree was closed."""
        self.assertEqual(self.called("kill-window"), [])
        self.assertIn(self.feature, self.tagged())
        self.assertTrue(os.path.isdir(self.feature))

    def test_refused_before_the_window_is_closed(self):
        os.makedirs(os.path.join(self.root, "stray"))
        elsewhere = self.path("elsewhere")
        git(self.main_tree, "worktree", "add", "-q", "-b", "elsewhere", elsewhere)
        for name, reason in (
                ("unknown", "is not a worktree of"),
                ("elsewhere", "is not a worktree of"),
                ("stray", "already exists and is not a worktree"),
                (".", "not a usable worktree name"),
                ("plan", "own repository"),
                ("main", "the default branch main's worktree")):
            with self.subTest(name=name):
                self.err = io.StringIO()
                self.assertEqual(self.close(name), 1)
                self.assertIn(reason, self.err.getvalue())
        self.assert_untouched()
        self.assertEqual(self.docker.asked, [])
        self.assertEqual(len(worktrees.list_worktrees(self.root)), 4)

    def test_the_default_branchs_place_is_refused_on_a_detached_head(self):
        git(self.main_tree, "switch", "-q", "--detach")
        self.assertEqual(self.close("main"), 1)
        self.assertIn("the default branch main's worktree", self.err.getvalue())
        self.assertTrue(os.path.isdir(self.main_tree))
        self.assertEqual(self.docker.asked, [])

    def test_run_from_the_window_it_would_close_it_is_refused(self):
        _, window = self.window(self.feature)
        with mock.patch.dict(os.environ, {"TMUX_PANE": window["pane_id"]}):
            self.assertEqual(self.close("feature/x"), 1)
        self.assertIn("run close from another window", self.err.getvalue())
        self.assert_untouched()
        self.assertEqual(self.docker.asked, [])

    def test_run_from_another_window_it_closes(self):
        _, repo_window = self.window(self.root)
        with mock.patch.dict(os.environ, {"TMUX_PANE": repo_window["pane_id"]}):
            self.assertEqual(self.close("feature/x"), 0, self.err.getvalue())
        self.assertFalse(os.path.exists(self.feature))

    def test_a_locked_worktree_is_refused_before_the_window_is_closed(self):
        git(self.main_tree, "worktree", "lock", self.feature)
        for args in ((), ("--force",)):
            with self.subTest(args=args):
                self.err = io.StringIO()
                self.assertEqual(self.close("feature/x", *args), 1)
                self.assertIn("%s is locked; unlock it with `git worktree unlock %s` first"
                              % (self.feature, self.feature), self.err.getvalue())
                self.assert_untouched()
        self.assertEqual(self.docker.asked, [])
        git(self.main_tree, "worktree", "unlock", self.feature)
        self.assertEqual(self.close("feature/x"), 0, self.err.getvalue())
        self.assertFalse(os.path.exists(self.feature))

    def test_a_docker_that_cannot_answer_refuses_before_the_window_is_closed(self):
        self.docker.error = DockerError("could not run docker: No such file")
        self.assertEqual(self.close("feature/x"), 1)
        self.assertIn("swarmforge: could not run docker", self.err.getvalue())
        self.assert_untouched()

    def test_an_ordinary_checkout_is_refused(self):
        plain = self.path("plain")
        os.makedirs(plain)
        git(plain, "init", "-q")
        self.chdir(plain)
        self.assertEqual(self.close("main"), 1)
        self.assertIn("`swarmforge clone`", self.err.getvalue())
        self.assertEqual(self.docker.asked, [])

    def test_the_window_is_closed_and_the_worktree_removed_keeping_its_branch(self):
        self.assertEqual(self.close("feature/x"), 0, self.err.getvalue())
        self.assertEqual(len(self.called("kill-window")), 1)
        self.assertEqual(self.tagged(), [self.root])
        self.assertEqual(set(self.docker.asked), {
            names.anvil_container_name(each, self.feature)
            for each in harness.names()})
        self.assertFalse(os.path.exists(self.feature))
        self.assertTrue(worktrees.has_branch(self.git_dir, "feature/x"))

    def test_a_worktree_without_a_window_is_removed_all_the_same(self):
        alpha = os.path.join(self.root, "alpha")
        git(self.main_tree, "worktree", "add", "-q", "-b", "alpha", alpha)
        self.assertEqual(self.close("alpha"), 0, self.err.getvalue())
        self.assertEqual(self.called("kill-window"), [])
        self.assertIn(self.feature, self.tagged())
        self.assertFalse(os.path.exists(alpha))

    def test_an_anvil_with_no_window_to_close_is_refused_at_once(self):
        alpha = os.path.join(self.root, "alpha")
        git(self.main_tree, "worktree", "add", "-q", "-b", "alpha", alpha)
        container = names.anvil_container_name("codex", alpha)
        self.docker.polls[container] = 100
        self.assertEqual(self.close("alpha"), 1)
        self.assertIn("container %s is there for %s, which has no tagged window to close; "
                      "if it is still stopping, run this again once it is gone; otherwise "
                      "stop that session first" % (container, alpha), self.err.getvalue())
        self.assertTrue(os.path.isdir(alpha))
        self.assert_untouched()

    def test_removal_waits_until_the_anvil_container_is_gone(self):
        self.docker.polls[self.container] = 3
        self.assertEqual(self.close("feature/x"), 0, self.err.getvalue())
        self.assertEqual(self.docker.asked.count(self.container), 4)
        self.assertFalse(os.path.exists(self.feature))

    def test_a_container_that_outlasts_the_wait_leaves_the_worktree(self):
        self.docker.polls[self.container] = 5
        with mock.patch.object(worktree, "CLOSE_TIMEOUT", 0):
            self.assertEqual(self.close("feature/x"), 1)
        self.assertIn("the anvil container %s is still there" % self.container,
                      self.err.getvalue())
        self.assertIn("%s was not removed; run close again once it is gone, or if it is "
                      "not running, remove it with `docker rm %s`"
                      % (self.feature, self.container), self.err.getvalue())
        self.assertTrue(os.path.isdir(self.feature))

    def test_a_dirty_worktree_keeps_its_window_unless_forced(self):
        open(os.path.join(self.feature, "notes"), "w").close()
        self.assertEqual(self.close("feature/x"), 1)
        self.assertIn("has changes or untracked files", self.err.getvalue())
        self.assert_untouched()
        self.assertEqual(self.docker.asked, [])
        self.assertEqual(self.close("feature/x", "--force"), 0, self.err.getvalue())
        self.assertEqual(len(self.called("kill-window")), 1)
        self.assertFalse(os.path.exists(self.feature))
        self.assertTrue(worktrees.has_branch(self.git_dir, "feature/x"))

    def test_gits_refusal_after_the_window_is_closed_says_to_run_close_again(self):
        with mock.patch.object(worktrees, "remove_worktree",
                               mock.Mock(side_effect=worktrees.GitError("fatal: busy"))):
            self.assertEqual(self.close("feature/x"), 1)
        self.assertIn("could not remove %s: fatal: busy; run close again once that is fixed"
                      % self.feature, self.err.getvalue())
        self.assertEqual(len(self.called("kill-window")), 1)
        self.assertTrue(os.path.isdir(self.feature))


class ProjectCloseTests(WorktreeCommandCase):
    """Workspace v1 of org acme's project shop, of repos api and web, open in its window
    with the placeholder a launch leaves, run from the root with no container."""

    def setUp(self):
        super().setUp()
        self.shop = self.path("shop")
        self.write_project(self.shop, {name: self.origin(others=(), name=name)
                                       for name in ("api", "web")})
        self.chdir(self.shop)
        self.v1 = os.path.join(self.shop, "v1")
        self.new("v1", "-d")
        open(os.path.join(self.v1, ".git"), "x").close()
        os.environ.pop("TMUX_PANE", None)
        patch = mock.patch.object(worktree, "POLL_INTERVAL", 0)
        patch.start()
        self.addCleanup(patch.stop)

    def repo_git(self, repo):
        return worktrees.project_git_dir(self.shop, repo)

    def assert_untouched(self):
        self.assertEqual(self.called("kill-window"), [])
        self.assertEqual(sorted(os.listdir(self.v1)), [".git", "api", "web"])

    def test_every_repos_worktree_the_placeholder_and_empty_parents_go_keeping_branches(self):
        self.add_workspace(self.shop, "team/v2", ("api", "web"))
        for name in ("v1", "team/v2"):
            self.assertEqual(self.close(name), 0, self.err.getvalue())
        self.assertEqual(sorted(os.listdir(self.shop)), ["api.git", "plan", "web.git"])
        for repo in ("api", "web"):
            self.assertEqual(len(worktrees.list_worktrees(self.repo_git(repo))), 1)
            self.assertTrue(worktrees.has_branch(self.repo_git(repo), "v1"))
        self.assertEqual(len(self.called("kill-window")), 1)
        self.assertEqual(self.tagged(), [self.shop])

    def test_refused_before_the_window_is_closed(self):
        os.makedirs(os.path.join(self.shop, "stray", "x"))
        os.symlink(self.v1, os.path.join(self.shop, "alias"))
        web = os.path.join(self.v1, "web")
        _, window = self.window(self.v1)
        for name, env, reason in (
                ("nope", {}, "%s is not a workspace of the project at %s"
                 % (os.path.join(self.shop, "nope"), self.shop)),
                ("stray", {}, "is not a workspace"),
                ("alias", {}, "%s is a symlink, not a workspace" % os.path.join(self.shop, "alias")),
                ("api.git", {}, "kept for a repo's git dir"),
                ("plan", {}, "own repository"),
                ("v1", {"TMUX_PANE": window["pane_id"]}, "run close from another window"),
                ("v1", {}, "%s is locked; unlock it with `git -C %s worktree unlock %s` first"
                 % (web, self.repo_git("web"), web))):
            with self.subTest(name=name, reason=reason), mock.patch.dict(os.environ, env):
                if "locked" in reason:
                    git(self.repo_git("web"), "worktree", "lock", web)
                self.err = io.StringIO()
                self.assertEqual(self.close(name, "--force"), 1)
                self.assertIn(reason, self.err.getvalue())
        self.assert_untouched()
        self.assertEqual(self.docker.asked, [])

    def test_changes_in_any_repo_refuse_before_anything_is_removed_unless_forced(self):
        open(os.path.join(self.v1, "web", "notes"), "w").close()
        self.assertEqual(self.close("v1"), 1)
        self.assertIn("%s has changes or untracked files" % os.path.join(self.v1, "web"),
                      self.err.getvalue())
        self.assert_untouched()
        self.assertEqual(self.docker.asked, [])
        self.assertEqual(self.close("v1", "--force"), 0, self.err.getvalue())
        self.assertFalse(os.path.exists(self.v1))

    def test_a_container_mounting_a_workspace_with_no_window_is_refused(self):
        v2 = self.add_workspace(self.shop, "v2", ("api", "web"))
        self.docker.mounts = {"renamed": [os.path.join(v2, "web", "src")], "root": [self.shop]}
        self.assertEqual(self.close("v2"), 1)
        self.assertIn("the container renamed is there for %s, which has no tagged window "
                      "to close" % v2, self.err.getvalue())
        self.assertEqual(sorted(os.listdir(v2)), ["api", "web"])

    def test_the_window_is_closed_then_removal_waits_for_the_mounting_container(self):
        self.docker.mounts = {"session": [self.v1]}
        self.docker.polls["session"] = 3
        self.assertEqual(self.close("v1"), 0, self.err.getvalue())
        self.assertEqual(len(self.called("kill-window")), 1)
        self.assertEqual(self.docker.asked.count("session"), 4)
        self.assertFalse(os.path.exists(self.v1))

    def test_a_container_that_outlasts_the_wait_leaves_every_repo(self):
        self.docker.mounts = {"session": [self.v1]}
        self.docker.polls["session"] = 5
        with mock.patch.object(worktree, "CLOSE_TIMEOUT", 0):
            self.assertEqual(self.close("v1"), 1)
        self.assertIn("the container session is still there after 0 seconds, so %s was not "
                      "removed" % self.v1, self.err.getvalue())
        self.assertEqual(len(self.called("kill-window")), 1)
        self.assertEqual(sorted(os.listdir(self.v1)), [".git", "api", "web"])

    def test_a_partial_failure_names_the_repo_left_and_a_rerun_finishes(self):
        remove = worktrees.remove_worktree

        def refuse_api(git_dir, path, force=False):
            if os.path.basename(path) == "api":
                raise worktrees.GitError("fatal: busy")
            remove(git_dir, path, force)

        with mock.patch.object(worktrees, "remove_worktree", refuse_api):
            self.assertEqual(self.close("v1"), 1)
        self.assertIn("could not remove api: fatal: busy; run close again once that is fixed",
                      self.err.getvalue())
        self.assertEqual(sorted(os.listdir(self.v1)), [".git", "api"])
        self.assertEqual(self.close("v1"), 0, self.err.getvalue())
        self.assertFalse(os.path.exists(self.v1))

    def test_a_directory_git_unregistered_but_left_is_named_to_remove_by_hand(self):
        api, remove = os.path.join(self.v1, "api"), worktrees.remove_worktree

        def unregister_and_leave(git_dir, path, force=False):
            remove(git_dir, path, force)
            os.makedirs(path, exist_ok=True)
            open(os.path.join(path, "stuck"), "w").close()
            raise worktrees.GitError("error: failed to delete '%s'" % path)

        with mock.patch.object(worktrees, "remove_worktree", unregister_and_leave):
            self.assertEqual(self.close("v1"), 1)
        self.assertIn("; git no longer has it registered, so remove %s by hand" % api,
                      self.err.getvalue())
        self.assertTrue(os.path.exists(os.path.join(api, "stuck")))

    def test_a_registration_that_cannot_be_read_loses_no_reason_and_skips_no_repo(self):
        refuse = mock.Mock(side_effect=worktrees.GitError("fatal: busy"))
        unreadable = mock.Mock(side_effect=worktrees.GitError("fatal: no listing"))
        with mock.patch.object(worktrees, "remove_worktree", refuse), \
                mock.patch.object(worktrees, "is_registered", unreadable):
            self.assertEqual(self.close("v1"), 1)
        self.assertIn("could not remove api: fatal: busy; web: fatal: busy; run close again",
                      self.err.getvalue())
        self.assertEqual(refuse.call_count, 2)

    def test_a_workspace_deleted_by_hand_has_its_registrations_and_empty_parents_cleared(self):
        shutil.rmtree(self.add_workspace(self.shop, "team/v2", ("api", "web")))
        self.assertEqual(self.close("team/v2"), 0, self.err.getvalue())
        self.assertEqual(self.err.getvalue(), "")
        self.assertFalse(os.path.lexists(os.path.join(self.shop, "team")))
        self.assertEqual(len(worktrees.list_worktrees(self.repo_git("api"))), 2)

    def test_a_gone_repo_or_a_lone_placeholder_is_finished_but_any_other_git_kept(self):
        shutil.rmtree(os.path.join(self.v1, "web"))
        os.remove(os.path.join(self.v1, ".git"))
        os.symlink("elsewhere", os.path.join(self.v1, ".git"))
        with mock.patch.object(worktrees, "has_changes", mock.Mock(return_value=False)) as checked:
            self.assertEqual(self.close("v1"), 0, self.err.getvalue())
        self.assertEqual([call.args[0] for call in checked.call_args_list],
                         [os.path.join(self.v1, "api")])
        self.assertEqual(len(worktrees.list_worktrees(self.repo_git("web"))), 1)
        self.assertIn("%s was kept: it holds more than an empty `.git` placeholder" % self.v1,
                      self.err.getvalue())
        os.remove(os.path.join(self.v1, ".git"))
        open(os.path.join(self.v1, ".git"), "x").close()
        self.assertEqual(self.close("v1"), 0, self.err.getvalue())
        self.assertFalse(os.path.exists(self.v1))


if __name__ == "__main__":
    unittest.main()
