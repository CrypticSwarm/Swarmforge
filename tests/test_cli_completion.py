#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.completion. Run: python3 tests/test_cli_completion.py"""

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the command's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from git_fixtures import git
from harness_fixtures import ORG_VARIABLES
from org_fixtures import LAYER_ENV, OrgCase
from tongs_fixtures import RUN_TONG, SHARED_TONG, write_tong

from swarmforge import cli, harness
from swarmforge.cli import completion
from swarmforge.cli.args import DIRECTORIES, FILES, WORDS


class DiskCase(OrgCase):
    """Completion run from an empty directory, with an empty user layer and no org picked."""

    def setUp(self):
        super().setUp()
        for key in ORG_VARIABLES | LAYER_ENV:
            os.environ.pop(key, None)
        os.environ["GIT_CEILING_DIRECTORIES"] = self.tmp
        self.checkout = self.path("sf")
        self.chdir(self.tmp)
        self.out = io.StringIO()
        self.err = io.StringIO()

    def main(self, argv, checkout=None):
        """`cli.main(argv)`'s exit code, its output in `self.out`; asserts no stderr."""
        process_err = io.StringIO()
        with mock.patch.object(sys, "stderr", process_err):
            code = cli.main(argv, out=self.out, err=self.err,
                            checkout=checkout or self.checkout)
        self.assertEqual(process_err.getvalue() + self.err.getvalue(), "")
        return code

    def complete(self, *words):
        return completion.complete(cli.build_parser(self.checkout), words)

    def check(self, cases):
        for words, expected in cases:
            with self.subTest(words=words):
                self.assertEqual(self.complete(*words), expected)

    def words(self, cases):
        """Check each (words, candidates) of cases, all of kind WORDS."""
        self.check([(words, (WORDS, found)) for words, found in cases])

    def silent(self, *words):
        """Assert completing `words` writes nothing, to the shell or to stderr."""
        self.out = io.StringIO()
        self.assertEqual(self.main([completion.HIDDEN, *words]), 0)
        self.assertEqual(self.out.getvalue(), "")


class CompleteTests(DiskCase):
    """`complete` over the real parser; each case is (words, (kind, candidates))."""

    def test_subcommands_complete_at_every_level(self):
        self.check([
            ([""], (WORDS, sorted(cli.COMMANDS))),
            (["wo"], (WORDS, ["worktree"])),
            (["worktree", ""], (WORDS, ["new", "close"])),
            (["org", "repo", ""], (WORDS, ["add", "remove"])),
            (["project", ""], (WORDS, ["new", "repo"])),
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
            (["clone", "--branch", "main", ""], (WORDS, [])),
        ])

    def test_choices_complete_a_positional_and_an_options_value(self):
        self.check([
            (["launch", ""], (WORDS, harness.names())),
            (["doctor", "--harness", "c"], (WORDS, ["claude", "codex"])),
            (["completion", ""], (WORDS, ["bash", "zsh"])),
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
            ["clone", ""], ["clone", "--branch", ""], ["launch", "-m", ""]]])

    def test_bash_splits_at_equals_and_colons_are_put_back(self):
        self.check([
            (["doctor", "--harness", "="], (WORDS, harness.names())),
            (["doctor", "--harness", "=", "cl"], (WORDS, ["claude"])),
            (["launch", "--org", "=", "acme", "op"], (WORDS, ["opencode"])),
            (["launch", "--message-file", "=", "no"], (FILES, [])),
            (["launch", "--no-prompt", "=", ""], (WORDS, [])),
            (["clone", "git@host", ":", "o/r.git", ""], (DIRECTORIES, [])),
        ])

    def test_an_unsplit_option_value_completes_with_its_option(self):
        self.check([
            (["doctor", "--harness=c"], (WORDS, ["--harness=claude", "--harness=codex"])),
            (["launch", "--message-file=no"], (FILES, [])),
            (["launch", "--no-prompt=x"], (WORDS, [])),
            (["clone", "git@host:o/r.git", ""], (DIRECTORIES, [])),
        ])

    def test_past_a_double_dash_positionals_still_complete_then_files(self):
        self.check([
            (["launch", "--", "op"], (WORDS, ["opencode"])),
            (["launch", "--", "-"], (WORDS, [])),
            (["clone", "--", ""], (WORDS, [])),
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


class WorktreeValueTests(DiskCase):
    """A clone of main, topic and release with tag v1, completed from main.

    Worktrees main, feature/x, and away and dots at `<root>/../away` and
    `<root>/..x`; branches spare, plan/notes and odd+name unchecked-out.
    """

    def setUp(self):
        super().setUp()
        root = self.path("repo")
        main = self.clone(self.origin(), root)
        self.git_dir = os.path.join(root, ".git")
        for branch, path in (("feature/x", "feature/x"), ("away", "../away"),
                             ("dots", "..x")):
            git(self.git_dir, "worktree", "add", "-q", "-b", branch,
                os.path.join(root, path))
        for branch in ("spare", "plan/notes", "odd+name"):
            git(self.git_dir, "branch", branch)
        git(self.git_dir, "tag", "v1")
        self.chdir(main)

    def test_close_offers_linked_worktrees_it_takes_but_the_default_branchs(self):
        self.words([
            (["worktree", "close", ""], ["feature/x"]),
            (["worktree", "close", "--force", "f"], ["feature/x"]),
            (["worktree", "close", "m"], []),
        ])

    def test_new_offers_the_branches_no_worktree_has_that_it_can_place(self):
        self.words([(["worktree", "new", ""], ["spare"])])

    def test_from_offers_branches_remote_branches_and_tags_but_origin_head(self):
        self.words([
            (["worktree", "new", "x", "--from", ""],
             ["away", "dots", "feature/x", "main", "odd+name", "plan/notes",
              "spare", "origin/main", "origin/release", "origin/topic", "v1"]),
            (["worktree", "new", "--from=origin/"],
             ["--from=origin/main", "--from=origin/release", "--from=origin/topic"]),
        ])

    def test_outside_a_layout_nothing_is_offered(self):
        plain = self.path("plain")
        os.makedirs(plain)
        git(plain, "init", "-q")
        for path in (plain, self.tmp):
            self.chdir(path)
            for words in (["worktree", "close", ""], ["worktree", "new", ""],
                          ["worktree", "new", "--from", ""]):
                with self.subTest(path=path, words=words):
                    self.silent(*words)


class ProjectWorktreeValueTests(DiskCase):
    """Org acme's project shop of api and web: workspace v1 has both, v2 only api;
    api has branches spare and docs, which names a directory under the root,
    and web has branches solo and plan/notes and tag t1."""

    def setUp(self):
        super().setUp()
        self.shop = self.path("shop")
        self.write_project(self.shop, {name: self.origin(others=(), name=name)
                                       for name in ("api", "web")})
        self.add_workspace(self.shop, "v1", ("api", "web"))
        self.add_workspace(self.shop, "v2", ("api",))
        os.makedirs(os.path.join(self.shop, "docs"))
        for branch in ("spare", "docs"):
            git(os.path.join(self.shop, "api.git"), "branch", branch, "origin/main")
        for branch in ("solo", "plan/notes"):
            git(os.path.join(self.shop, "web.git"), "branch", branch, "origin/main")
        git(os.path.join(self.shop, "web.git"), "tag", "t1", "origin/main")

    def test_new_close_and_from_offer_the_projects_not_the_repo_holding_the_directory(self):
        for cwd in (self.shop, os.path.join(self.shop, "plan"),
                    os.path.join(self.shop, "v1", "api")):
            self.chdir(cwd)
            with self.subTest(cwd=cwd):
                self.words([
                    (["worktree", "close", ""], ["v1", "v2"]),
                    (["worktree", "new", ""], ["solo", "spare", "v2"]),
                    (["worktree", "new", "x", "--from", ""], ["v1", "origin/main"]),
                ])


class OrgValueTests(DiskCase):
    """Orgs acme (repos api, web) and corp (repo lib, with an org tong
    layer), and a user and a repo layer of tongs."""

    def setUp(self):
        super().setUp()
        self.api = self.path("api")
        os.makedirs(self.api)
        self.write("acme.yaml", "repos:\n  api: %s\n  web: %s\n"
                   % (self.api, self.path("web")))
        self.write("corp.yml", "root: %s\nrepos:\n  lib: %s\n"
                   % (self.path("corp"), self.path("lib")))
        write_tong(self.path("assets", "tongs"), "pulumi", RUN_TONG)
        write_tong(self.path("assets", "tongs"), "npm", SHARED_TONG)
        write_tong(os.path.join(self.checkout, "tongs"), "terraform", RUN_TONG)
        write_tong(self.path("corp", ".swarmforge", "tongs"), "deploy", RUN_TONG)

    def test_org_options_and_org_show_offer_the_org_files_names(self):
        self.words([(words, ["acme", "corp"]) for words in (
            ["org", "show", ""], ["launch", "--org", ""], ["doctor", "--org", ""],
            ["clone", "--org", ""],
            ["run", "--org", ""], ["org", "repo", "add", "--org", ""],
            ["org", "repo", "remove", "--org", ""], ["tmux", "open", "--org", ""],
            ["project", "new", "shop", "--org", ""],
            ["project", "repo", "add", "--org", ""],
            ["project", "repo", "remove", "--org", ""])]
            + [(["org", "show", "c"], ["corp"]), (["run", "--org=a"], ["--org=acme"])])

    def test_a_broken_org_file_still_names_its_org_but_an_invalid_name_none(self):
        self.write("broken.yaml", "bogus: 1\n")
        self.write("not_an_org.yaml", "")
        self.words([(["org", "show", ""], ["acme", "broken", "corp"]),
                    (["tmux", "open", "--org", "acme", ""], ["api", "web"])])

    def test_tmux_open_offers_the_repos_of_org_or_else_directories(self):
        self.check([
            (["tmux", "open", "--org", "acme", ""], (WORDS, ["api", "web"])),
            (["tmux", "open", "--org=acme", "api", "w"], (WORDS, ["web"])),
            (["tmux", "open", "--org", "corp", "--", ""], (WORDS, ["lib"])),
            (["tmux", "open", ""], (DIRECTORIES, [])),
        ])

    def test_tmux_open_offers_the_projects_of_org_after_its_repos(self):
        os.makedirs(self.path("shop"))
        self.write("acme.yaml", "repos:\n  api: %s\nprojects:\n  shop:\n    root: %s\n"
                   "    repos: [api]\n" % (self.api, self.path("shop")))
        self.words([(["tmux", "open", "--org", "acme", ""], ["api", "shop"]),
                    (["tmux", "open", "--org=acme", "api", "s"], ["shop"])])

    def test_repo_remove_offers_the_repos_of_org_and_without_it_none(self):
        self.chdir(self.api)
        self.words([
            (["org", "repo", "remove", "--org", "corp", ""], ["lib"]),
            (["org", "repo", "remove", "--org=acme", "w"], ["web"]),
            (["org", "repo", "remove", ""], []),
        ])

    def test_project_new_offers_the_repos_of_org_for_each_repo_and_without_it_none(self):
        self.words([
            (["project", "new", "shop", "--org", "acme", ""], ["api", "web"]),
            (["project", "new", "shop", "--org=acme", "api", "w"], ["web"]),
            (["project", "new", "--org", "corp", "shop", "l"], ["lib"]),
            (["project", "new", "shop", ""], []),
        ])

    def test_project_repo_offers_the_projects_and_the_repos_each_action_takes(self):
        shop = self.path("shop")
        os.makedirs(shop)
        self.write("acme.yaml", "repos:\n  api: %s\n  web: %s\nprojects:\n"
                   "  shop:\n    root: %s\n    repos: [api]\n" % (self.api, self.path("web"), shop))
        self.chdir(shop)
        self.words([
            (["project", "repo", ""], ["add", "remove"]),
            (["project", "repo", "add", "--org", "acme", "--project", ""], ["shop"]),
            (["project", "repo", "add", "--project", ""], []),
            (["project", "repo", "add", ""], ["web"]),
            (["project", "repo", "remove", ""], ["api"]),
            (["project", "repo", "remove", "--org=acme", "--project", "shop", ""], ["api"]),
        ])
        for words in (["project", "repo", "remove", "--project", "shop", ""],
                      ["project", "repo", "add", "--org", "acme", "--project", "nope", ""]):
            with self.subTest(words=words):
                self.silent(*words)
        self.chdir(self.tmp)
        self.silent("project", "repo", "remove", "")

    def test_run_offers_the_runnable_tongs_of_the_layers_run_lists(self):
        self.words([
            (["run", ""], ["pulumi", "terraform"]),
            (["run", "--org", "corp", ""], ["deploy", "pulumi", "terraform"]),
            (["run", "--no-prompt", "--org=corp", "d"], ["deploy"]),
        ])

    def test_an_unknown_or_broken_org_offers_nothing(self):
        self.write("broken.yaml", "bogus: 1\n")
        for words in (["tmux", "open", "--org", "nope", ""],
                      ["tmux", "open", "--org", "broken", ""],
                      ["org", "repo", "remove", "--org", "nope", ""],
                      ["project", "new", "shop", "--org", "nope", ""],
                      ["run", "--org", "nope", ""]):
            with self.subTest(words=words):
                self.silent(*words)


class EntryTests(DiskCase):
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

    def test_the_zsh_script_registers_with_compdef_and_sends_the_current_word_last(self):
        self.assertEqual(self.main(["completion", "zsh"], checkout="/opt/s f"), 0)
        script = self.out.getvalue()
        self.assertIn("'/opt/s f/bin/swarmforge' __complete \"${(@)words[2,CURRENT]}\"",
                      script)
        self.assertTrue(script.endswith("compdef _swarmforge swarmforge\n"))


class ScriptCase(unittest.TestCase):
    """The completion script SHELL prints for this checkout, in `self.script`."""

    @classmethod
    def setUpClass(cls):
        out = io.StringIO()
        cli.main(["completion", cls.SHELL], out=out, checkout=REPO_ROOT)
        cls.script = out.getvalue()


@unittest.skipIf(shutil.which("bash") is None, "needs bash")
class BashTests(ScriptCase):
    """The generated script, sourced in a real bash and called as completion would."""

    SHELL = "bash"
    # The real compopt works only inside readline completion, so a stand-in records it.
    DRIVER = ('eval "$1"; shift; compopt() { recorded="$*"; }; '
              'COMP_WORDS=("$@"); COMP_CWORD=$(($# - 1)); _swarmforge_complete; '
              'printf "%s\\n" "${COMPREPLY[@]}" "compopt: $recorded"')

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


@unittest.skipIf(shutil.which("zsh") is None, "needs zsh")
class ZshTests(ScriptCase):
    """The generated script, sourced in a real zsh and called as completion would."""

    SHELL = "zsh"
    # Outside a completion widget the completion builtins refuse to run, so stand-ins record them.
    DRIVER = ('compdef() { print -r -- "compdef $*"; }; '
              'compadd() { print -r -- "compadd $*"; }; '
              'compset() { print -r -- "compset $*"; }; '
              '_files() { print -r -- "_files $*"; }; '
              'eval "$1"; shift; words=("$@"); CURRENT=$#; PREFIX=$words[CURRENT]; '
              '_swarmforge')

    def zsh(self, driver, *args):
        """`driver` run in `zsh -f` with the script as `$1`, from an empty home; asserts exit 0."""
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home)
        env = dict(os.environ, HOME=home, ZDOTDIR=home)
        result = subprocess.run(
            ["zsh", "-f", "-c", driver, "zsh", self.script, *args], env=env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def calls(self, *words):
        """The stand-ins' calls completing `words`, after the script's compdef."""
        lines = self.zsh(self.DRIVER, "swarmforge", *words).stdout.splitlines()
        self.assertEqual(lines[0], "compdef _swarmforge swarmforge")
        return lines[1:]

    def test_words_go_to_compadd_whole_even_after_an_equals(self):
        self.assertEqual(self.calls("launch", "op"), ["compadd -- opencode"])
        self.assertEqual(self.calls(""), ["compadd -- " + " ".join(sorted(cli.COMMANDS))])
        self.assertEqual(self.calls("doctor", "--harness=cl"), ["compadd -- --harness=claude"])

    def test_paths_go_to_files_after_an_options_equals(self):
        self.assertEqual(self.calls("init", ""), ["_files -/"])
        self.assertEqual(self.calls("launch", "--message-file=fo"),
                         ["compset -P 1 *=", "_files "])
        self.assertEqual(self.calls("doctor", "--project="), ["compset -P 1 *=", "_files -/"])

    def test_without_compdef_sourcing_loads_compinit_and_registers(self):
        result = self.zsh('eval "$1"; print -r -- $_comps[swarmforge]')
        self.assertEqual(result.stdout.splitlines(), ["_swarmforge"], result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
