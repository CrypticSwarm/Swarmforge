#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.launch. Run: python3 tests/test_cli_launch.py"""

import io
import os
import unittest
from unittest import mock

from git_fixtures import LayoutCase
from harness_fixtures import ORG_VARIABLES

from swarmforge import cli, command
from swarmforge.cli import launch

REAL_EXEC = launch.exec_make


class LaunchCase(LayoutCase):
    """A user layer with org acme listing `repo`, run from inside it; exec is faked."""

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
        self.execs = []
        patch = mock.patch.object(launch, "exec_make", self.execs.append)
        patch.start()
        self.addCleanup(patch.stop)
        self.err = io.StringIO()

    def write_org(self, name, text):
        with open(self.path("assets", "orgs", name + ".yaml"), "w") as handle:
            handle.write(text)

    def launch(self, *argv):
        code = cli.main(["launch", *argv], out=io.StringIO(), err=self.err,
                        checkout="/sf")
        return code, self.execs[-1] if self.execs else None

    def argv(self, name, project, *variables):
        return ["make", "-f", "/sf/Makefile", "run_" + name,
                "PROJECT_DIR=" + project, *variables]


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
            "opencode", self.tmp, "GITCONFIG_FILE=/other/gitconfig"))

    def test_no_prompt_sets_its_variable_after_the_org_ones(self):
        self.assertEqual(self.launch("opencode", "--no-prompt")[1], self.argv(
            "opencode", self.repo, "SWARMFORGE_ORG_CONFIG_ROOT=/org/root",
            "GITCONFIG_FILE=/org/git$$config", "DATA_DIR=/org/opencode",
            "OPENCODE_ARGS=--profile work", "NO_PROMPT=1"))
        argv = self.launch("opencode", "--no-prompt", "--", "NO_PROMPT=")[1]
        self.assertEqual(argv[-2:], ["NO_PROMPT=1", "NO_PROMPT="])

    def test_make_arguments_after_the_separator_come_last(self):
        argv = self.launch("opencode", "--", "-n", "OPENCODE_ARGS=--profile mine")[1]
        self.assertEqual(argv[-3:], ["OPENCODE_ARGS=--profile work", "-n",
                                     "OPENCODE_ARGS=--profile mine"])


class ProjectDirTests(LaunchCase):
    def test_pwd_is_kept_when_it_names_the_current_directory(self):
        os.symlink(self.repo, self.path("link"))
        os.environ["PWD"] = self.path("link")
        argv = self.launch("opencode")[1]
        self.assertEqual(argv[4], "PROJECT_DIR=" + self.path("link"))
        self.assertIn("OPENCODE_ARGS=--profile work", argv)

    def test_a_stale_or_relative_pwd_falls_back_to_getcwd(self):
        for pwd in (self.path("repo", "sub"), "repo", self.path("repo", ".")):
            with self.subTest(pwd=pwd):
                os.environ["PWD"] = pwd
                self.assertEqual(self.launch("opencode")[1][4],
                                 "PROJECT_DIR=" + self.repo)


class RefusalTests(LaunchCase):
    def test_an_unknown_harness_is_a_usage_error(self):
        self.assertEqual(self.launch("bogus"), (2, None))
        self.assertIn("invalid choice", self.err.getvalue())

    def test_an_org_error_is_one_line_and_exit_1(self):
        self.assertEqual(self.launch("opencode", "--org", "nope"), (1, None))
        self.assertRegex(self.err.getvalue(), r"\Aswarmforge: .*no org 'nope'.*\n\Z")

    def test_make_that_cannot_run_is_a_command_error(self):
        missing = FileNotFoundError(2, "No such file or directory")
        with mock.patch.object(os, "execvp", side_effect=missing):
            with self.assertRaisesRegex(command.CommandError,
                                        r"\Acould not run make: No such file or directory\Z"):
                REAL_EXEC(["make", "-f", "/sf/Makefile"])


if __name__ == "__main__":
    unittest.main()
