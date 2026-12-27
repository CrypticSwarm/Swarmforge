#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.completion. Run: python3 tests/test_cli_completion.py"""

import io
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the command's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarmforge import cli, harness
from swarmforge.cli import completion
from swarmforge.cli.args import DIRECTORIES, FILES, WORDS


class CompleteTests(unittest.TestCase):
    """`complete` over the real parser; each case is (words, (kind, candidates))."""

    def check(self, cases):
        for words, expected in cases:
            with self.subTest(words=words):
                self.assertEqual(completion.complete(cli.build_parser(), words), expected)

    def test_subcommands_complete_at_every_level(self):
        self.check([
            ([""], (WORDS, sorted(cli.COMMANDS))),
            (["wo"], (WORDS, ["worktree"])),
            (["worktree", ""], (WORDS, ["new", "close"])),
            (["org", "repo", ""], (WORDS, ["add", "remove"])),
            (["tmux", "o"], (WORDS, ["open"])),
            (["bogus", ""], (WORDS, [])),
            (["org", "bogus", "-"], (WORDS, [])),
        ])

    def test_options_of_the_innermost_parser_that_can_still_be_given(self):
        self.check([
            (["--"], (WORDS, ["--help", "--version"])),
            (["worktree", "new", "x", "--h"], (WORDS, ["--help", "--harness", "--here"])),
            (["launch", "--no-prompt", "--n"], (WORDS, [])),
            (["launch", "-m", "hi", "--mes"], (WORDS, [])),
            (["doctor", "--harness", "claude", "--ha"], (WORDS, ["--harness"])),
        ])

    def test_an_option_value_is_consumed_rather_than_taken_as_positional(self):
        self.check([
            (["launch", "--org", "opencode", "op"], (WORDS, ["opencode"])),
            (["worktree", "new", "--from", "main", ""], (WORDS, [])),
        ])

    def test_choices_complete_a_positional_and_an_options_value(self):
        self.check([
            (["launch", ""], (WORDS, harness.names())),
            (["doctor", "--harness", "c"], (WORDS, ["claude", "codex"])),
            (["completion", ""], (WORDS, ["bash"])),
        ])

    def test_path_arguments_hand_completion_to_the_shell(self):
        self.check([(words, (kind, [])) for words, kind in [
            (["init", ""], DIRECTORIES),
            (["clone", "https://h/o/r", ""], DIRECTORIES),
            (["tmux", "open", "--name", "x", ""], DIRECTORIES),
            (["tmux", "open", "a", "b"], DIRECTORIES),
            (["org", "which", ""], DIRECTORIES),
            (["org", "repo", "add", "--org", "acme", ""], DIRECTORIES),
            (["org", "add", "--path", ""], DIRECTORIES),
            (["doctor", "--project", ""], DIRECTORIES),
            (["setup", "--checkout", "/o"], DIRECTORIES),
            (["launch", "--message-file", ""], FILES),
            (["worktree", "new", "x", "--message-file", ""], FILES),
        ]])

    def test_an_argument_with_neither_choices_nor_completer_completes_nothing(self):
        self.check([(words, (WORDS, [])) for words in [
            ["clone", ""], ["worktree", "new", ""], ["launch", "-m", ""]]])

    def test_bash_splits_at_equals_and_colons_are_put_back(self):
        self.check([
            (["doctor", "--harness", "="], (WORDS, harness.names())),
            (["doctor", "--harness", "=", "cl"], (WORDS, ["claude"])),
            (["launch", "--org", "=", "acme", "op"], (WORDS, ["opencode"])),
            (["launch", "--message-file", "=", "no"], (FILES, [])),
            (["launch", "--no-prompt", "=", ""], (WORDS, [])),
            (["clone", "git@host", ":", "o/r.git", ""], (DIRECTORIES, [])),
        ])

    def test_past_a_double_dash_positionals_still_complete_then_files(self):
        self.check([
            (["launch", "--", "op"], (WORDS, ["opencode"])),
            (["launch", "--", "-"], (WORDS, [])),
            (["worktree", "new", "--", ""], (WORDS, [])),
            (["run", "--", ""], (WORDS, [])),
            (["run", "--", "npm", "-"], (FILES, [])),
            (["tmux", "open", "--", ""], (DIRECTORIES, [])),
            (["launch", "opencode", "--", ""], (FILES, [])),
            (["launch", "--", "opencode", "-"], (FILES, [])),
            (["init", "--", "x", ""], (FILES, [])),
        ])

    def test_into_a_remainder_files_complete(self):
        self.check([
            (["run", "npm", "-"], (FILES, [])),
            (["run", "--org", "acme", "npm", "i", ""], (FILES, [])),
            (["run", "--n"], (WORDS, ["--no-prompt"])),
        ])


class EntryTests(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.err = io.StringIO()

    def main(self, argv, checkout=None):
        process_err = io.StringIO()
        with mock.patch.object(sys, "stderr", process_err):
            code = cli.main(argv, out=self.out, err=self.err, checkout=checkout)
        self.assertEqual(process_err.getvalue() + self.err.getvalue(), "")
        return code

    def test_hidden_entry_prints_the_kind_then_a_candidate_per_line(self):
        self.assertEqual(self.main(["__complete", "doctor", "--harness", "c"]), 0)
        self.assertEqual(self.out.getvalue(), "words\nclaude\ncodex\n")

    def test_garbage_gives_no_candidates_and_no_stderr(self):
        for argv in (["__complete", "org", "--=", "=", ":"],
                     ["__complete", "launch", "--harness", "--", "\n"],
                     ["__complete", "bogus", "-h", "--x=y", "\x00"]):
            with self.subTest(argv=argv):
                self.out = io.StringIO()
                self.assertEqual(self.main(argv), 0)
                self.assertEqual(self.out.getvalue().splitlines()[1:], [])

    def test_a_failure_while_completing_prints_nothing(self):
        with mock.patch.object(completion, "complete", side_effect=RuntimeError("bug")):
            self.assertEqual(self.main(["__complete", ""]), 0)
        self.assertEqual(self.out.getvalue(), "")

    def test_the_hidden_entry_is_not_in_help(self):
        self.assertEqual(self.main(["--help"]), 0)
        self.assertNotIn(completion.HIDDEN, self.out.getvalue())

    def test_the_bash_script_calls_its_checkouts_entry_point(self):
        self.assertEqual(self.main(["completion", "bash"], checkout="/opt/s f"), 0)
        script = self.out.getvalue()
        self.assertIn("'/opt/s f/bin/swarmforge' __complete ", script)
        self.assertTrue(script.endswith("complete -F _swarmforge_complete swarmforge\n"))


@unittest.skipIf(shutil.which("bash") is None, "needs bash")
class BashTests(unittest.TestCase):
    """The generated script, sourced in a real bash and called as completion would."""

    # The real compopt works only inside readline completion, so a stand-in records it.
    DRIVER = ('eval "$1"; shift; compopt() { recorded="$*"; }; '
              'COMP_WORDS=("$@"); COMP_CWORD=$(($# - 1)); _swarmforge_complete; '
              'printf "%s\\n" "${COMPREPLY[@]}" "compopt: $recorded"')

    @classmethod
    def setUpClass(cls):
        out = io.StringIO()
        cli.main(["completion", "bash"], out=out, checkout=REPO_ROOT)
        cls.script = out.getvalue()

    def reply(self, *words):
        """The sorted COMPREPLY, and the compopt arguments given."""
        lines = subprocess.run(
            ["bash", "--norc", "--noprofile", "-c", self.DRIVER, "bash",
             self.script, "swarmforge", *words],
            capture_output=True, text=True, timeout=60, check=True).stdout.splitlines()
        return sorted(lines[:-1]), lines[-1]

    def test_words_fill_compreply_with_the_value_after_an_equals(self):
        self.assertEqual(self.reply("launch", "op"), (["opencode"], "compopt: "))
        self.assertEqual(self.reply("doctor", "--harness", "=", "cl"), (["claude"], "compopt: "))
        self.assertEqual(self.reply("doctor", "--harness", "="), (harness.names(), "compopt: "))

    def test_paths_are_left_to_readline(self):
        self.assertEqual(self.reply("init", "my\\ d"), ([], "compopt: -o dirnames"))
        self.assertEqual(self.reply("launch", "--message-file", "=", '"my f'),
                         ([], "compopt: -o default"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
