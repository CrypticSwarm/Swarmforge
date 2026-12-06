#!/usr/bin/env python3
"""Unit tests for swarmforge.tmux. Run: python3 tests/test_tmux.py"""

import itertools
import os
import re
import shutil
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

from swarmforge import command
from swarmforge import tmux
from swarmforge import worktrees

from git_fixtures import LayoutCase, git

# Flags of the tmux commands the module runs that take a value.
VALUED_FLAGS = {"-t", "-s", "-n", "-c", "-F"}

# Flags whose value tmux expands as a format; targets are taken literally.
FORMAT_FLAGS = {"-s", "-c"}

# A `#` that is not part of a `##` escape.
_LONE_HASH = re.compile(r"(?<!#)#(?!#)")

_FIELD = re.compile(r"#\{([^}]*)\}")


class FakeServer:
    """A tmux server of sessions holding windows, each with its own options.

    It answers only the commands `swarmforge.tmux` is meant to run, which
    target sessions and windows by id, refuses a format value tmux would
    expand, and records every call.
    """

    def __init__(self):
        self.records = []
        self.calls = []
        self.ids = itertools.count()

    def __call__(self, *args, capture=False, quiet=False):
        self.calls.append(args)
        utf8 = args[0] == "-u"
        command_name, (flags, words) = args[utf8], self.parse(args[utf8 + 1:])
        if command_name.startswith("list-"):
            assert utf8, "%s must not let tmux mangle non-ASCII" % command_name
        if command_name == "list-sessions":
            # With no server, tmux says so on stderr.
            assert quiet, "list-sessions must be quiet"
            if not self.records:
                raise tmux.TmuxError("no server running", 1)
            return self.render(flags["-F"], self.records)
        if command_name == "list-windows":
            return self.render(flags["-F"], self.find(flags["-t"])["windows"])
        if command_name == "new-session":
            name = self.stored_name(flags["-s"])
            if name in self.sessions:
                raise tmux.TmuxError("duplicate session", 1)
            record = self.add_session(name, [(flags["-n"], flags["-c"])])
            return self.render(flags["-F"], [
                dict(record["windows"][0], session_id=record["session_id"],
                     session_name=name)])
        if command_name == "new-window":
            session_id, window_index = flags["-t"].split(":")
            assert window_index == "", "new-window takes the next free index"
            window = self.add_window(self.find(session_id), flags["-n"],
                                     flags["-c"])
            return self.render(flags["-F"], [window])
        if command_name == "set-option":
            option, value = words
            self.find(flags["-t"], window="-w" in flags)["options"][option] = value
            return None
        raise AssertionError("unexpected tmux command: %r" % (args,))

    @staticmethod
    def parse(words):
        flags, positional, words = {}, [], list(words)
        while words:
            word = words.pop(0)
            if not word.startswith("-"):
                positional.append(word)
            elif word not in VALUED_FLAGS:
                flags[word] = True
            else:
                value = words.pop(0)
                if word in FORMAT_FLAGS:
                    if _LONE_HASH.search(value):
                        raise AssertionError(
                            "%s %r would be expanded" % (word, value))
                    value = value.replace("##", "#")
                flags[word] = value
        return flags, positional

    @staticmethod
    def stored_name(name):
        """`name` as tmux 3.2+ stores it, here escaping only `\\` and tab."""
        return name.replace("\\", "\\\\").replace("\t", "\\t")

    @staticmethod
    def render(template, records):
        def field(record, key):
            return record[key] if key in record else record["options"].get(key, "")
        return "".join(
            _FIELD.sub(lambda match: field(record, match.group(1)), template) + "\n"
            for record in records)

    def add_session(self, name, windows, root=None):
        """A session of (name, directory[, path tag]) windows, tagged with `root`."""
        record = {"session_id": "$%d" % next(self.ids), "session_name": name,
                  "options": {}, "windows": []}
        if root:
            record["options"][tmux.ROOT_OPTION] = root
        self.records.append(record)
        for window in windows:
            self.add_window(record, *window)
        return record

    def add_window(self, record, name, directory, path=None):
        window = {"window_id": "@%d" % next(self.ids), "window_name": name,
                  "directory": directory, "options": {}}
        if path:
            window["options"][tmux.PATH_OPTION] = path
        record["windows"].append(window)
        return window

    def find(self, target, window=False):
        kind = "window_id" if window else "session_id"
        children = (record["windows"] if window else [record]
                    for record in self.records)
        for candidate in itertools.chain.from_iterable(children):
            if candidate[kind] == target:
                return candidate
        raise AssertionError("no %s %r" % (kind, target))

    @property
    def sessions(self):
        """Each session's name mapped to its windows' (name, directory)."""
        return {record["session_name"]: [(window["window_name"], window["directory"])
                                         for window in record["windows"]]
                for record in self.records}

    def tags(self, session="repo"):
        """The session's root tag and each of its windows' path tag."""
        record = next(record for record in self.records
                      if record["session_name"] == session)
        return (record["options"].get(tmux.ROOT_OPTION),
                [window["options"].get(tmux.PATH_OPTION)
                 for window in record["windows"]])

    def window_list(self, session="repo"):
        return [name for name, _ in self.sessions[session]]


class SessionCase(LayoutCase):
    def setUp(self):
        super().setUp()
        self.server = FakeServer()
        fake = mock.patch.object(tmux, "tmux", self.server)
        fake.start()
        self.addCleanup(fake.stop)

    def layout(self, default="main", others=("feature/tmux-tui",), name="repo"):
        """A `swarmforge clone` with a worktree for each of `others`."""
        origin = self.origin(default=default, others=others)
        main = self.clone(origin, self.path(name))
        for branch in others:
            git(main, "worktree", "add", "-q", self.path(name, branch), branch)
        return self.path(name)


class OpeningALayout(SessionCase):
    def test_every_path_in_the_repository_opens_the_same_session(self):
        root = self.layout()
        expected = [("Repo", root),
                    ("Main", os.path.join(root, "main")),
                    ("Feature Tmux Tui", os.path.join(root, "feature", "tmux-tui"))]
        for path in (root, os.path.join(root, ".git"),
                     os.path.join(root, "main"),
                     os.path.join(root, "feature", "tmux-tui")):
            with self.subTest(path=path):
                self.server.records.clear()
                self.assertEqual(tmux.open_session(path).name, "repo")
                self.assertEqual(self.server.sessions, {"repo": expected})

    def test_the_default_branch_comes_before_worktrees_git_lists_first(self):
        root = self.layout(others=("alpha", "beta"))
        tmux.open_session(root)
        self.assertEqual(self.server.window_list(),
                         ["Repo", "Main", "Alpha", "Beta"])

    def test_origins_default_outranks_the_bare_head(self):
        root = self.layout(default="trunk", others=("main",))
        worktrees.set_head(os.path.join(root, ".git"), "main")
        tmux.open_session(root)
        self.assertEqual(self.server.window_list(), ["Repo", "Trunk", "Main"])

    def test_without_origin_the_bare_head_names_the_default_quietly(self):
        main = self.init(self.path("repo"), branch="trunk")
        git(main, "worktree", "add", "-q", "--orphan", "-b", "alpha",
            self.path("repo", "alpha"))
        with mock.patch.object(command, "run", wraps=command.run) as run:
            tmux.open_session(main)
        self.assertEqual(self.server.window_list(), ["Repo", "Trunk", "Alpha"])
        probes = [call for call in run.call_args_list
                  if "symbolic-ref" in call.args[0]]
        self.assertEqual(len(probes), 2)
        self.assertTrue(all(call.kwargs["quiet"] for call in probes))

    def test_windows_open_detached_in_their_directory(self):
        root = self.layout()
        tmux.open_session(root)
        self.assertIn(("-u", "new-window", "-d", "-P", "-t", "$0:", "-n", "Main",
                       "-c", os.path.join(root, "main"), "-F", "#{window_id}"),
                      self.server.calls)

    def test_a_worktree_whose_directory_is_gone_is_skipped(self):
        root = self.layout(others=("alpha", "beta"))
        shutil.rmtree(os.path.join(root, "alpha"))
        tmux.open_session(root)
        self.assertEqual(self.server.window_list(), ["Repo", "Main", "Beta"])

    def test_worktrees_whose_names_collide_each_get_a_window(self):
        root = self.layout(others=("feature/x", "feature-x", "repo"))
        tmux.open_session(root)
        self.assertEqual(sorted(self.server.window_list()),
                         ["Feature X", "Feature X 2", "Main", "Repo", "Repo 2"])


class OpeningAgain(SessionCase):
    def test_only_windows_for_new_worktrees_are_added(self):
        root = self.layout(others=("alpha",))
        tmux.open_session(root)
        git(os.path.join(root, "main"), "worktree", "add", "-q",
            os.path.join(root, "beta"), "-b", "beta")
        tmux.open_session(root)
        self.assertEqual(self.server.window_list(),
                         ["Repo", "Main", "Alpha", "Beta"])
        self.assertEqual(
            [call for call in self.server.calls if call[1] == "new-session"],
            [("-u", "new-session", "-d", "-P", "-s", "repo", "-n", "Repo",
              "-c", root, "-F", "#{session_id}\t#{window_id}\t#{session_name}")])

    def test_a_session_missing_its_repo_window_gets_one(self):
        root = self.layout(others=())
        self.server.add_session("repo", [("Main", os.path.join(root, "main"))])
        tmux.open_session(root)
        self.assertEqual(self.server.sessions["repo"],
                         [("Main", os.path.join(root, "main")), ("Repo", root)])

    def test_a_rerun_changes_nothing(self):
        root = self.layout(others=("alpha",))
        tmux.open_session(root)
        before, self.server.calls[:] = self.server.sessions, []
        self.assertEqual(tmux.open_session(root).name, "repo")
        self.assertEqual(self.server.sessions, before)
        self.assertEqual([call[1] for call in self.server.calls],
                         ["list-sessions", "list-windows"])


class FindingByTag(SessionCase):
    def plans(self, *plans):
        """`open_session` sees each of `plans` in turn as its windows."""
        windows = [[tmux.Window(*window) for window in plan] for plan in plans]
        return mock.patch.object(tmux, "plan_windows", side_effect=windows)

    def test_every_session_and_window_opened_is_tagged(self):
        root = self.layout()
        tmux.open_session(root)
        self.assertEqual(self.server.tags(), (root, [
            root, os.path.join(root, "main"),
            os.path.join(root, "feature", "tmux-tui")]))

    def test_a_name_renumbered_by_a_worktree_ahead_keeps_its_window(self):
        with self.plans([("Repo", "/r"), ("Feature X", "/r/feature-x")],
                        [("Repo", "/r"), ("Feature X", "/r/feature/x"),
                         ("Feature X 2", "/r/feature-x")]):
            tmux.open_session("/r")
            tmux.open_session("/r")
        self.assertEqual(self.server.sessions["r"], [
            ("Repo", "/r"), ("Feature X", "/r/feature-x"),
            ("Feature X", "/r/feature/x")])

    def test_untagged_sessions_and_windows_are_adopted_and_tagged(self):
        root = self.layout(others=("alpha",))
        main = os.path.join(root, "main")
        self.server.add_session("repo", [("Repo", root), ("Main", main),
                                         ("Old", self.path("gone"))])
        tmux.open_session(root)
        self.assertEqual(self.server.window_list(),
                         ["Repo", "Main", "Old", "Alpha"])
        self.assertEqual(self.server.tags(), (root, [
            root, main, None, os.path.join(root, "alpha")]))

    def test_an_adoption_cut_short_resumes_on_the_next_run(self):
        root = self.layout(others=())
        main = os.path.join(root, "main")
        self.server.add_session("repo", [("Repo", root), ("Main", main)])
        server = self.server

        def cut_short(*args, **kwargs):
            if args[0] == "set-option" and "-w" in args:
                raise KeyboardInterrupt
            return server(*args, **kwargs)
        with mock.patch.object(tmux, "tmux", cut_short), \
                self.assertRaises(KeyboardInterrupt):
            tmux.open_session(root)
        self.assertEqual(self.server.tags(), (None, [None, None]))
        tmux.open_session(root)
        self.assertEqual(self.server.window_list(), ["Repo", "Main"])
        self.assertEqual(self.server.tags(), (root, [root, main]))

    def test_in_a_tagged_session_an_untagged_window_is_the_users_own(self):
        root = self.layout(others=())
        main = os.path.join(root, "main")
        self.server.add_session("repo", [("Repo", root, root),
                                         ("Main", self.path("notes"))], root=root)
        tmux.open_session(root)
        self.assertEqual(self.server.sessions["repo"], [
            ("Repo", root), ("Main", self.path("notes")), ("Main", main)])
        self.assertEqual(self.server.tags(), (root, [root, None, main]))

    def test_a_renamed_session_is_found_by_its_tag(self):
        root = self.layout(others=())
        tmux.open_session(root)
        self.server.records[0]["session_name"] = "work"
        for name in (None, "other"):
            with self.subTest(name=name):
                self.assertEqual(tmux.open_session(root, name=name),
                                 tmux.Session("$0", "work"))
        self.assertEqual(list(self.server.sessions), ["work"])

    def test_a_session_of_that_name_for_another_root_is_refused(self):
        root = self.layout(others=())
        self.server.add_session("repo", [("Repo", "/x/repo", "/x/repo")],
                                root="/x/repo")
        with self.assertRaisesRegex(tmux.TmuxError,
                                    "'repo' is open for /x/repo"):
            tmux.open_session(root)
        self.assertEqual([call[1] for call in self.server.calls],
                         ["list-sessions"])

    def test_a_tag_holding_a_tab_or_a_unicode_line_break_reads_back_whole(self):
        root = "/a\tb\x85c/repo"
        with self.plans(*[[("Repo", root), ("Alpha", root + "/alpha")]] * 2):
            tmux.open_session(root)
            tmux.open_session(root)
        self.assertEqual(self.server.sessions,
                         {"repo": [("Repo", root), ("Alpha", root + "/alpha")]})

    def test_a_path_holding_a_line_break_is_refused_before_tmux_runs(self):
        """Captured output reads `\r` as a line end as well as `\n`."""
        for directory in ("/r/a\nb", "/r/a\rb"):
            with self.subTest(directory=directory), \
                    self.plans([("Repo", "/r"), ("Alpha", directory)]):
                with self.assertRaisesRegex(tmux.TmuxError, "holds a line break"):
                    tmux.open_session("/r")
        self.assertEqual(self.server.calls, [])


class OpeningACheckout(SessionCase):
    def test_the_checkout_is_repo_and_outside_worktrees_use_basenames(self):
        checkout = self.origin(others=("topic",), name="plain")
        git(checkout, "worktree", "add", "-q",
            self.path("elsewhere", "topic-wt"), "topic")
        self.assertEqual(tmux.open_session(checkout).name, "plain")
        self.assertEqual(self.server.sessions["plain"],
                         [("Repo", checkout),
                          ("Topic Wt", self.path("elsewhere", "topic-wt"))])

    def test_a_fallback_branch_does_not_outrank_the_checkouts_own(self):
        """A stale `master` beside a checkout on `main` stays in git's order."""
        checkout = self.origin(others=("alpha", "master"), name="plain")
        for branch in ("alpha", "master"):
            git(checkout, "worktree", "add", "-q", self.path("wt", branch), branch)
        tmux.open_session(checkout)
        self.assertEqual(self.server.window_list("plain"),
                         ["Repo", "Alpha", "Master"])

    def test_a_detached_checkout_falls_back_to_main_then_master(self):
        checkout = self.origin(default="trunk", others=("alpha", "main", "master"),
                               name="plain")
        git(checkout, "checkout", "-q", "--detach")
        for branch in ("alpha", "main", "master"):
            git(checkout, "worktree", "add", "-q", self.path("wt", branch), branch)
        tmux.open_session(checkout)
        self.assertEqual(self.server.window_list("plain"),
                         ["Repo", "Main", "Alpha", "Master"])

    def test_a_bare_clone_is_the_root_from_any_worktree(self):
        bare = self.path("r.git")
        git(self.tmp, "clone", "-q", "--bare", self.origin(others=("topic",)), bare)
        git(bare, "worktree", "add", "-q", self.path("wt"), "topic")
        expected = {"r_git": [("Repo", bare), ("Wt", self.path("wt"))]}
        for path in (bare, self.path("wt")):
            with self.subTest(path=path):
                self.server.records.clear()
                with mock.patch.object(command, "run", wraps=command.run) as run:
                    tmux.open_session(path)
                self.assertEqual(self.server.sessions, expected)
                # The checkout probe fails for a bare repo; git must not say so.
                probes = [call for call in run.call_args_list
                          if "--show-toplevel" in call.args[0]]
                self.assertEqual([call.kwargs["quiet"] for call in probes], [True])

    def test_a_submodule_opens_at_its_checkout_from_any_worktree(self):
        source = self.origin(others=(), name="subsource")
        outer = self.origin(others=(), name="outer")
        git(outer, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
            source, "sub")
        checkout = os.path.join(outer, "sub")
        git(checkout, "worktree", "add", "-q", "-b", "side", self.path("subwt"))
        expected = {"sub": [("Repo", checkout), ("Subwt", self.path("subwt"))]}
        for path in (checkout, self.path("subwt")):
            with self.subTest(path=path):
                self.server.records.clear()
                tmux.open_session(path)
                self.assertEqual(self.server.sessions, expected)

    def test_a_separate_git_dir_opens_one_session_from_any_worktree(self):
        """Its git dir names no checkout, so the git dir stays the root."""
        work = self.path("work")
        os.makedirs(self.path("store"))
        git(self.tmp, "init", "-q", "--separate-git-dir",
            self.path("store", "sep.git"), work)
        git(work, "commit", "-q", "--allow-empty", "-m", "root")
        git(work, "worktree", "add", "-q", "-b", "side", self.path("side"))
        sessions = []
        for path in (work, self.path("side")):
            self.server.records.clear()
            sessions.append((tmux.open_session(path).name,
                             self.server.sessions))
        self.assertEqual(sessions[0], sessions[1])


class SessionNames(SessionCase):
    def test_a_given_name_is_used(self):
        root = self.layout(others=())
        self.assertEqual(tmux.open_session(root, name="work").name, "work")
        self.assertIn("work", self.server.sessions)

    def test_a_new_session_has_the_name_tmux_stored(self):
        """tmux 3.2+ escapes a backslash or control character in a name."""
        root = self.layout(others=(), name="a\\b")
        session = tmux.open_session(root)
        self.assertEqual(session.name, "a\\\\b")
        self.assertIn(session.name, self.server.sessions)

    def test_the_characters_tmux_rewrites_are_rewritten_first(self):
        """tmux stores `a.b` as `a_b`, so a target of `=a.b` would miss it."""
        self.assertEqual(tmux.session_name("/x/my.repo"), "my_repo")
        self.assertEqual(tmux.session_name("/x/r", "a.b:c"), "a_b_c")

    def test_a_hash_in_a_name_or_path_reaches_tmux_literally(self):
        """tmux expands formats in `-s` and `-c`; `#(cmd)` would run cmd."""
        root = self.layout(others=("alpha",), name="x#(true)")
        self.assertEqual(tmux.open_session(root, name="a#b").name, "a#b")
        self.assertEqual(self.server.sessions["a#b"],
                         [("Repo", root), ("Main", os.path.join(root, "main")),
                          ("Alpha", os.path.join(root, "alpha"))])
        self.assertEqual(self.server.tags("a#b")[0], root)


class OrgSessions(SessionCase):
    def org_tags(self):
        return {record["session_name"]: record["options"].get(tmux.ORG_OPTION)
                for record in self.server.records}

    def test_the_org_tags_a_new_session_and_one_found_by_its_tag(self):
        root = self.layout(others=())
        for _ in range(2):
            self.assertEqual(
                tmux.open_session(root, default="acme-repo", org="acme").name,
                "acme-repo")
        self.assertEqual(self.org_tags(), {"acme-repo": "acme"})
        self.server.records[0]["options"][tmux.ORG_OPTION] = "old"
        tmux.open_session(root, default="acme-repo", org="acme")
        self.assertEqual(self.org_tags(), {"acme-repo": "acme"})

    def test_an_untagged_session_named_for_the_root_is_adopted(self):
        root = self.layout(others=())
        main = os.path.join(root, "main")
        self.server.add_session("repo", [("Repo", root), ("Main", main)])
        session = tmux.open_session(root, default="acme-repo", org="acme")
        self.assertEqual(session.name, "repo")
        self.assertEqual(self.server.window_list(), ["Repo", "Main"])
        self.assertEqual(self.server.tags(), (root, [root, main]))
        self.assertEqual(self.org_tags(), {"repo": "acme"})

    def test_an_untagged_session_of_the_given_name_comes_first(self):
        root = self.layout(others=())
        self.server.add_session("repo", [("Repo", root)])
        self.server.add_session("acme-repo", [("Repo", root)])
        self.assertEqual(tmux.open_session(root, default="acme-repo").name,
                         "acme-repo")

    def test_a_chosen_name_never_adopts_a_session_named_for_the_root(self):
        """Another repo's old session may share the directory name."""
        root = self.layout(others=())
        self.server.add_session("repo", [("Repo", "/a/repo")])
        self.assertEqual(tmux.open_session(root, name="b-repo").name, "b-repo")
        self.assertEqual(self.server.tags(), (None, [None]))

    def test_adopting_a_session_named_for_the_root_beats_refusing(self):
        root = self.layout(others=())
        self.server.add_session("acme-repo", [("Repo", "/x/repo", "/x/repo")],
                                root="/x/repo")
        self.server.add_session("repo", [("Repo", root)])
        self.assertEqual(tmux.open_session(root, default="acme-repo").name,
                         "repo")
        self.assertEqual(self.server.tags()[0], root)
        self.assertEqual(self.server.tags("acme-repo")[0], "/x/repo")

    def test_a_session_named_for_the_root_but_tagged_elsewhere_is_left(self):
        root = self.layout(others=())
        self.server.add_session("repo", [("Repo", "/x/repo", "/x/repo")],
                                root="/x/repo")
        tmux.open_session(root, default="acme-repo")
        self.assertEqual(list(self.server.sessions), ["repo", "acme-repo"])
        self.assertEqual(self.server.tags("acme-repo")[0], root)


class WindowNames(unittest.TestCase):
    def test_a_path_under_the_root_is_title_cased_word_by_word(self):
        for path, name in (("/r/onboarding-tui", "Onboarding Tui"),
                           ("/r/feature/tmux_SUPPORT", "Feature Tmux Support"),
                           ("/r/release/1.0", "Release 1 0")):
            with self.subTest(path=path):
                self.assertEqual(tmux.window_name("/r", path), name)

    def test_a_path_outside_the_root_uses_its_basename(self):
        self.assertEqual(tmux.window_name("/r", "/elsewhere/side-quest"),
                         "Side Quest")

    def test_a_path_with_no_words_falls_back(self):
        self.assertEqual(tmux.window_name("/r", "/r/---"), "Worktree")


class NotARepository(SessionCase):
    def test_a_directory_outside_git_is_refused_quietly(self):
        os.makedirs(self.path("plain"))
        # Stops discovery at the scratch dir, which may sit inside a checkout.
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": self.tmp}), \
                mock.patch.object(command, "run", wraps=command.run) as run:
            with self.assertRaisesRegex(worktrees.GitError,
                                        "not inside a git repository"):
                tmux.open_session(self.path("plain"))
        self.assertTrue(run.call_args.kwargs["quiet"])
        self.assertEqual(self.server.calls, [])

    def test_git_that_cannot_run_is_not_reported_as_a_missing_repository(self):
        broken = worktrees.GitError("could not run git: No such file")
        with mock.patch.object(command, "run", side_effect=broken):
            with self.assertRaisesRegex(worktrees.GitError, "could not run git"):
                tmux.open_session(self.tmp)

    def test_a_missing_directory_is_refused(self):
        with self.assertRaisesRegex(worktrees.LayoutError, "not a directory"):
            tmux.open_session(self.path("missing"))


class RunningTmux(unittest.TestCase):
    def test_tmux_runs_through_the_shared_runner_as_a_tmux_error(self):
        with mock.patch.object(command, "run", return_value="out") as run:
            self.assertEqual(tmux.tmux("list-windows", capture=True), "out")
        run.assert_called_once_with(["tmux", "list-windows"], tmux.TmuxError,
                                    capture=True, quiet=False)


class Attaching(unittest.TestCase):
    def test_inside_tmux_the_client_switches(self):
        with mock.patch.object(tmux, "tmux") as run, \
                mock.patch.dict(os.environ, {"TMUX": "/tmp/tmux-1/default,1,0"}):
            tmux.attach("$1")
        run.assert_called_once_with("switch-client", "-t", "$1")

    def test_outside_tmux_this_process_becomes_tmux_attach(self):
        environment = {key: value for key, value in os.environ.items()
                       if key != "TMUX"}
        with mock.patch.object(os, "execvp") as execvp, \
                mock.patch.dict(os.environ, environment, clear=True):
            tmux.attach("$1")
        execvp.assert_called_once_with(
            "tmux", ["tmux", "attach-session", "-t", "$1"])

    def test_a_missing_tmux_is_an_error_not_a_traceback(self):
        with mock.patch.object(os, "execvp",
                               side_effect=FileNotFoundError(2, "No such file")), \
                mock.patch.object(tmux, "tmux") as run, \
                mock.patch.dict(os.environ, {"TMUX": ""}):
            with self.assertRaisesRegex(tmux.TmuxError, "could not run tmux"):
                tmux.attach("$1")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
