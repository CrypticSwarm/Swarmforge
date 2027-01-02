#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.launch. Run: python3 tests/test_cli_launch.py"""

import io
import os
import signal
import sys
import unittest
from unittest import mock

from anvil_fixtures import OPENING_TEXT, private_tempdir, write_message
from git_fixtures import LayoutCase
from harness_fixtures import ORG_VARIABLES
from process_fixtures import end_group, wait_status, wait_until

from swarmforge import anvil, cli, command

REAL_RUN = command.run_foreground

# Stands in for a make whose run-anvil has not yet trapped a hangup.
WAITER = "import sys, time\nopen(sys.argv[1], 'w').close()\ntime.sleep(60)\n"


class LaunchCase(LayoutCase):
    """A user layer with org acme listing `repo`, run from inside it; running make is faked."""

    def setUp(self):
        super().setUp()
        self.repo = self.path("repo")
        os.makedirs(os.path.join(self.repo, "sub"))
        os.makedirs(self.path("assets", "orgs"))
        self.write_org("acme", (
            "root: /org/root\n"
            "gitconfig: /org/git$config\n"
            "harnesses:\n"
            "  claude:\n"
            "    data_dir: /org/claude\n"
            "    args: --model opus\n"
            "  opencode:\n"
            "    data_dir: /org/opencode\n"
            "    args: --profile work\n"
            "repos:\n"
            "  repo: %s\n" % self.repo))
        self.write_org("other", "gitconfig: /other/gitconfig\n")
        environment = {key: value for key, value in os.environ.items()
                       if key not in ORG_VARIABLES}
        environment.update(SWARMFORGE_USER_ASSETS_DIR=self.path("assets"),
                           PWD=self.repo)
        patch = mock.patch.dict(os.environ, environment, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        self.makes = []
        self.hangup_cleanups = []
        patch = mock.patch.object(command, "run_foreground", self.run_make)
        patch.start()
        self.addCleanup(patch.stop)
        self.err = io.StringIO()

    def run_make(self, argv, on_hangup):
        self.makes.append(argv)
        self.hangup_cleanups.append(on_hangup)
        return 0

    def write_org(self, name, text):
        with open(self.path("assets", "orgs", name + ".yaml"), "w") as handle:
            handle.write(text)

    def launch(self, *argv):
        code = cli.main(["launch", *argv], out=io.StringIO(), err=self.err,
                        checkout="/sf")
        return code, self.makes[-1] if self.makes else None

    def argv(self, name, workspace, *variables):
        return ["make", "-f", "/sf/Makefile", "run_" + name,
                "WORKSPACE_DIR=" + workspace, *variables]


class ArgvTests(LaunchCase):
    def test_no_org_is_the_plain_run_target(self):
        os.chdir(self.tmp)
        os.environ["PWD"] = self.tmp
        self.assertEqual(self.launch("codex")[1], self.argv("codex", self.tmp))

    def test_the_org_sets_its_paths_and_the_launched_harness_settings(self):
        self.assertEqual(self.launch("opencode")[1], self.argv(
            "opencode", self.repo, "SWARMFORGE_ORG_CONFIG_ROOT=/org/root",
            "GITCONFIG_FILE=/org/git$$config", "DATA_DIR=/org/opencode",
            "OPENCODE_ARGS=--profile work"))
        self.assertEqual(self.launch("claude")[1][-2:], [
            "DATA_DIR=/org/claude", "CLAUDE_ARGS=--model opus"])

    def test_a_variable_the_environment_sets_is_left_out(self):
        os.environ.update(DATA_DIR="/mine", GITCONFIG_FILE="")
        self.assertEqual(self.launch("opencode")[1], self.argv(
            "opencode", self.repo, "SWARMFORGE_ORG_CONFIG_ROOT=/org/root",
            "OPENCODE_ARGS=--profile work"))
        self.assertEqual(self.launch("claude")[1][-1], "CLAUDE_ARGS=--model opus")

    def test_the_environment_replaces_the_org_args(self):
        os.environ["CLAUDE_ARGS"] = "--model sonnet"
        self.assertEqual(self.launch("claude")[1], self.argv(
            "claude", self.repo, "SWARMFORGE_ORG_CONFIG_ROOT=/org/root",
            "GITCONFIG_FILE=/org/git$$config", "DATA_DIR=/org/claude"))

    def test_dollars_are_doubled_in_every_value(self):
        project = self.path("a$b")
        os.mkdir(project)
        os.chdir(project)
        os.environ["PWD"] = project
        self.assertEqual(self.launch("grok")[1],
                         self.argv("grok", self.path("a$$b")))

    def test_the_org_can_be_named_by_option_or_environment(self):
        os.chdir(self.tmp)
        os.environ.update(PWD=self.tmp, SWARMFORGE_ORG="acme")
        self.assertIn("OPENCODE_ARGS=--profile work", self.launch("opencode")[1])
        self.assertEqual(self.launch("opencode", "--org", "other")[1], self.argv(
            "opencode", self.tmp, "SWARMFORGE_ORG=other",
            "GITCONFIG_FILE=/other/gitconfig"))

    def test_no_prompt_sets_its_variable_after_the_org_ones(self):
        self.assertEqual(self.launch("opencode", "--no-prompt")[1], self.argv(
            "opencode", self.repo, "SWARMFORGE_ORG_CONFIG_ROOT=/org/root",
            "GITCONFIG_FILE=/org/git$$config", "DATA_DIR=/org/opencode",
            "OPENCODE_ARGS=--profile work", "NO_PROMPT=1"))
        argv = self.launch("opencode", "--no-prompt", "--", "NO_PROMPT=")[1]
        self.assertEqual(argv[-2:], ["NO_PROMPT=1", "NO_PROMPT="])

    def test_plan_sets_its_variable_only_when_given(self):
        self.assertEqual(self.launch("opencode", "--plan")[1][-1], "MOUNT_PLAN=1")
        self.assertFalse([word for word in self.launch("opencode")[1]
                          if word.startswith("MOUNT_PLAN=")])

    def test_make_arguments_after_the_separator_come_last(self):
        argv = self.launch("opencode", "--", "-n", "OPENCODE_ARGS=--profile mine")[1]
        self.assertEqual(argv[-3:], ["OPENCODE_ARGS=--profile work", "-n",
                                     "OPENCODE_ARGS=--profile mine"])


class WorkspaceDirTests(LaunchCase):
    def test_pwd_is_kept_when_it_names_the_current_directory(self):
        os.symlink(self.repo, self.path("link"))
        os.environ["PWD"] = self.path("link")
        argv = self.launch("opencode")[1]
        self.assertEqual(argv[4], "WORKSPACE_DIR=" + self.path("link"))
        self.assertIn("OPENCODE_ARGS=--profile work", argv)

    def test_a_stale_or_relative_pwd_falls_back_to_getcwd(self):
        for pwd in (self.path("repo", "sub"), "repo", self.path("repo", ".")):
            with self.subTest(pwd=pwd):
                os.environ["PWD"] = pwd
                self.assertEqual(self.launch("opencode")[1][4],
                                 "WORKSPACE_DIR=" + self.repo)

    def test_a_project_dir_in_the_make_arguments_replaces_it(self):
        os.chdir(self.tmp)
        os.environ["PWD"] = self.tmp
        self.assertEqual(self.launch("codex", "--", "PROJECT_DIR=/other")[1], [
            "make", "-f", "/sf/Makefile", "run_codex", "PROJECT_DIR=/other"])


class OpeningMessageTests(LaunchCase):
    """`-m`, `--message-file` and `--message-copy` hand make only the path of a private copy."""

    def setUp(self):
        super().setUp()
        private_tempdir(self)
        self.private = anvil.opening_message_dir()
        self.copies = []

    def run_make(self, argv, on_hangup):
        name, _, path = argv[-1].partition("=")
        if name == "OPENING_MESSAGE_FILE":
            with open(path, "rb") as handle:
                self.copies.append((path, handle.read()))
        return super().run_make(argv, on_hangup)

    def message_file(self, data=OPENING_TEXT.encode()):
        return write_message(self.path("message"), data)

    def assert_handed_over(self, *argv):
        make = self.launch("claude", *argv)[1]
        self.assertEqual(self.err.getvalue(), "")
        self.assertEqual(make[:-1], self.launch("claude")[1])
        ((path, data),) = self.copies
        self.assertEqual(make[-1], "OPENING_MESSAGE_FILE=" + path)
        self.assertEqual(os.path.dirname(path), self.private)
        self.assertEqual(data, OPENING_TEXT.encode())
        for word in make:
            self.assertNotIn("start here", word)

    def test_text_reaches_make_only_as_a_private_copy(self):
        self.assert_handed_over("--message=" + OPENING_TEXT)

    def test_a_file_reaches_make_only_as_a_private_copy(self):
        path = self.message_file()
        self.assert_handed_over("--message-file", path)
        self.assertTrue(os.path.exists(path))

    def test_a_private_copy_as_the_file_is_copied_and_kept(self):
        copy = anvil.write_opening_message_copy(OPENING_TEXT.encode())
        self.assert_handed_over("--message-file", copy)
        self.assertNotEqual(self.copies[0][0], copy)
        self.assertEqual(os.listdir(self.private), [os.path.basename(copy)])

    def test_a_private_copy_named_as_one_is_handed_over_and_removed(self):
        copy = anvil.write_opening_message_copy(OPENING_TEXT.encode())
        self.assert_handed_over("--message-copy", os.path.relpath(copy))
        self.assertEqual(self.copies[0][0], copy)
        self.assertEqual(os.listdir(self.private), [])

    def test_a_copy_that_is_gone_starts_without_a_message(self):
        os.mkdir(self.private)
        for path in (os.path.join(self.private, "message-gone"), self.path("gone")):
            with self.subTest(path=path):
                self.err = io.StringIO()
                self.assertEqual(self.launch("claude", "--message-copy", path),
                                 (0, self.launch("claude")[1]))
                self.assertEqual(self.err.getvalue(), "swarmforge: %s is gone, so its "
                                 "opening message was delivered or discarded already; "
                                 "starting without one\n" % path)
        self.assertEqual(self.copies, [])

    def test_anything_but_a_private_copy_named_as_one_is_refused_and_kept(self):
        os.mkdir(self.private, 0o700)
        outside = self.message_file()
        link = os.path.join(self.private, "message-link")
        os.symlink(outside, link)
        for path in (outside, link, self.private):
            with self.subTest(path=path):
                self.err = io.StringIO()
                self.assertEqual(self.launch("claude", "--message-copy", path), (1, None))
                self.assertEqual(self.err.getvalue(), "swarmforge: the opening message "
                                 "%s is not a private copy, so it was left alone\n" % path)
        self.assertTrue(os.path.exists(outside))
        self.assertTrue(os.path.islink(link))

    def test_a_dangling_symlink_named_as_a_copy_is_refused_not_gone(self):
        os.mkdir(self.private, 0o700)
        links = (os.path.join(self.private, "message-dangling"), self.path("dangling"))
        for link in links:
            os.symlink(self.path("nowhere"), link)
            with self.subTest(link=link):
                self.err = io.StringIO()
                self.assertEqual(self.launch("claude", "--message-copy", link), (1, None))
                self.assertIn("is not a private copy, so it was left alone",
                              self.err.getvalue())
                self.assertTrue(os.path.islink(link))
        self.assertEqual(os.listdir(self.private), ["message-dangling"])

    def test_the_private_copy_is_removed_once_make_exits(self):
        self.launch("claude", "-m", "hi")
        self.assertEqual(len(self.copies), 1)
        self.assertEqual(os.listdir(self.private), [])

    def test_the_private_copy_is_removed_if_make_cannot_start(self):
        for argv in (("--message-copy", anvil.write_opening_message_copy(b"hi")),
                     ("-m", "hi")):
            with self.subTest(argv=argv[0]):
                with mock.patch.object(command, "run_foreground",
                                       side_effect=command.CommandError("no make")):
                    self.assertEqual(self.launch("claude", *argv), (1, None))
                self.assertEqual(os.listdir(self.private), [])

    def test_only_a_launch_with_a_copy_has_a_hangup_cleanup(self):
        self.launch("claude")
        self.launch("claude", "-m", "hi")
        self.assertIsNone(self.hangup_cleanups[0])
        self.assertIsNotNone(self.hangup_cleanups[1])

    def test_a_hangup_removes_the_private_copy_and_still_ends_the_launch(self):
        ready = self.path("ready")

        def run_waiter(argv, on_hangup):
            return REAL_RUN([sys.executable, "-c", WAITER, ready], on_hangup)

        pid = os.fork()
        if pid == 0:
            try:
                os.setpgid(0, 0)
                # The runner may have been started with SIGHUP ignored.
                signal.signal(signal.SIGHUP, signal.SIG_DFL)
                with mock.patch.object(command, "run_foreground", run_waiter):
                    self.launch("claude", "-m", "hi")
            finally:
                os._exit(70)
        self.addCleanup(end_group, pid)
        wait_until(self, lambda: os.path.exists(ready), "started make")
        self.assertEqual(len(os.listdir(self.private)), 1)
        os.kill(pid, signal.SIGHUP)
        status = wait_status(self, pid)
        self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGHUP)
        self.assertEqual(os.listdir(self.private), [])

    def test_a_refused_message_writes_nothing_and_never_quotes_it(self):
        fifo = self.path("fifo")
        os.mkfifo(fifo)
        too_big = b"start here" * 7000
        for argv in (("-m", "start here \udcff"),
                     ("--message-file", self.message_file(too_big)),
                     ("--message-file", self.message_file(b"start here \xff")),
                     ("--message-file", self.message_file(b"start here \x00")),
                     ("--message-file", fifo),
                     ("--message-file", self.path("missing"))):
            with self.subTest(argv=argv[0]):
                self.err = io.StringIO()
                self.assertEqual(self.launch("claude", *argv), (1, None))
                self.assertRegex(self.err.getvalue(), r"\Aswarmforge: .*opening message")
                self.assertNotIn("start here", self.err.getvalue())
                self.assertFalse(os.path.exists(self.private))

    def test_the_message_options_exclude_each_other(self):
        for other in (("--message-file", self.message_file()),
                      ("--message-copy", self.path("gone"))):
            with self.subTest(other=other[0]):
                self.assertEqual(self.launch("claude", "-m", "hi", *other), (2, None))


class ExitTests(LaunchCase):
    def test_make_exit_status_is_the_launch_exit_status(self):
        with mock.patch.object(command, "run_foreground", return_value=3):
            self.assertEqual(self.launch("claude")[0], 3)


class RefusalTests(LaunchCase):
    def test_an_unknown_harness_is_a_usage_error(self):
        self.assertEqual(self.launch("bogus"), (2, None))
        self.assertIn("invalid choice", self.err.getvalue())

    def test_an_org_error_is_one_line_and_exit_1(self):
        self.assertEqual(self.launch("opencode", "--org", "nope"), (1, None))
        self.assertRegex(self.err.getvalue(), r"\Aswarmforge: .*no org 'nope'.*\n\Z")

    def test_make_that_cannot_run_is_one_line_and_exit_1(self):
        os.environ["PATH"] = self.tmp
        with mock.patch.object(command, "run_foreground", REAL_RUN):
            self.assertEqual(self.launch("claude"), (1, None))
        self.assertRegex(self.err.getvalue(), r"\Aswarmforge: could not run make: .*\n\Z")


if __name__ == "__main__":
    unittest.main()
