#!/usr/bin/env python3
"""Unit tests for swarmforge.tmux's session and single-window helpers.

Run: python3 tests/test_tmux_windows.py
"""

import os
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

from swarmforge import tmux

from tmux_fixtures import SessionCase


class WindowCase(SessionCase):
    def session(self, root, **options):
        """The plan for `root`, then what `repo_session` returns for it."""
        windows = tmux.plan_windows(root)
        return (windows, *tmux.repo_session(windows, **options))


class FindingOrCreatingTheSession(WindowCase):
    def test_a_new_session_holds_only_its_repo_window_tagged(self):
        root = self.layout()
        _, session, opened, tag_session = self.session(
            root, org="acme", default="acme-repo")
        tag_session()
        self.assertEqual(session.name, "acme-repo")
        self.assertEqual(self.server.sessions, {"acme-repo": [("Repo", root)]})
        self.assertEqual(self.server.tags("acme-repo"), (root, [root]))
        self.assertEqual(self.server.records[0]["options"][tmux.ORG_OPTION], "acme")
        self.assertEqual(opened, {root: self.server.records[0]["windows"][0]["window_id"]})

    def test_a_tagged_session_is_found_without_topping_it_up(self):
        root = self.layout()
        self.server.add_session("work", [("Repo", root, root)], root=root)
        _, session, opened, tag_session = self.session(root)
        tag_session()
        self.assertEqual(session, tmux.Session("$0", "work"))
        self.assertEqual(opened, {root: "@1"})
        self.assertEqual([call[1] for call in self.server.calls],
                         ["list-sessions", "list-windows"])

    def test_an_untagged_session_is_adopted_with_its_planned_windows_only(self):
        root = self.layout(others=("alpha",))
        main = os.path.join(root, "main")
        self.server.add_session("repo", [("Repo", root), ("Main", main),
                                         ("Notes", self.path("notes"))])
        _, _, opened, tag_session = self.session(root)
        tag_session()
        self.assertEqual(self.server.window_list(), ["Repo", "Main", "Notes"])
        self.assertEqual(self.server.tags(), (root, [root, main, None]))
        self.assertEqual(opened, {root: "@1", main: "@2"})
        self.assertEqual([call[1] for call in self.server.calls].count("list-windows"), 1)

    def test_the_session_stays_untagged_until_the_caller_tags_it(self):
        root = self.layout(others=())
        _, session, _, tag_session = self.session(root, org="acme")
        record = self.server.find(session.id)
        self.assertEqual(record["options"], {})
        tag_session()
        self.assertEqual(record["options"], {tmux.ROOT_OPTION: root,
                                             tmux.ORG_OPTION: "acme"})

    def test_a_run_cut_short_at_a_new_windows_tag_opens_no_duplicate(self):
        root = self.layout()
        server = self.server

        def cut_short(*args, **kwargs):
            opened = any(call[1] == "new-window" for call in server.calls)
            if opened and args[0] == "set-option" and "-w" in args:
                raise KeyboardInterrupt
            return server(*args, **kwargs)
        with mock.patch.object(tmux, "tmux", cut_short), \
                self.assertRaises(KeyboardInterrupt):
            tmux.open_session(root)
        tmux.open_session(root)
        self.assertEqual(self.server.window_list(),
                         ["Repo", "Main", "Feature Tmux Tui"])
        self.assertEqual(self.server.tags(), (root, [
            root, os.path.join(root, "main"),
            os.path.join(root, "feature", "tmux-tui")]))


    def test_finding_the_session_creates_and_tags_nothing(self):
        root = self.layout(others=())
        self.assertEqual(tmux.find_repo_session(root, default="acme-repo"), (None, {}))
        self.server.add_session("acme-repo", [("Repo", root), ("Main", "/m", "/m")])
        self.assertEqual(tmux.find_repo_session(root, default="acme-repo"),
                         (tmux.Session("$0", "acme-repo"), {"/m": "@2"}))
        self.assertEqual(self.server.tags("acme-repo"), (None, [None, "/m"]))
        self.server.add_session("repo", [("Repo", "/x")], root="/x")
        with self.assertRaisesRegex(tmux.TmuxError,
                                    "open for /x; .*`swarmforge tmux open --name NAME`"):
            tmux.find_repo_session(root)
        self.assertEqual(list(self.server.sessions), ["acme-repo", "repo"])

    def test_finding_the_session_needs_a_tmux_that_runs(self):
        missing = mock.Mock(side_effect=tmux.TmuxError("could not run tmux"))
        with mock.patch.object(tmux, "tmux", missing):
            with self.assertRaisesRegex(tmux.TmuxError, "could not run tmux"):
                tmux.find_repo_session("/r")
            self.assertEqual(tmux.find_session("/r", "r"), (None, False))


class PlanningOneWindow(WindowCase):
    def test_a_colliding_name_is_numbered_as_tmux_open_numbers_it(self):
        root = self.layout(others=("feature/x", "feature-x"))
        windows = tmux.plan_windows(root)
        names = {tmux.planned_window(windows, os.path.join(root, branch)).name
                 for branch in ("feature/x", "feature-x")}
        self.assertEqual(names, {"Feature X", "Feature X 2"})
        self.assertEqual(tmux.planned_window(windows, root),
                         tmux.Window("Repo", root))

    def test_a_path_through_a_symlink_finds_its_worktree(self):
        root = self.layout(others=("alpha",))
        os.symlink(root, self.path("link"))
        window = tmux.planned_window(tmux.plan_windows(root),
                                     self.path("link", "alpha"))
        self.assertEqual(window, tmux.Window("Alpha", os.path.join(root, "alpha")))

    def test_a_path_that_is_no_worktree_is_refused(self):
        root = self.layout(others=())
        with self.assertRaisesRegex(tmux.TmuxError, "is not a worktree"):
            tmux.planned_window(tmux.plan_windows(root), os.path.join(root, "x"))


class OpeningOneWindow(WindowCase):
    def test_a_command_follows_the_double_dash_word_by_word(self):
        root = self.layout(others=("alpha",))
        windows, session, _, tag_session = self.session(root)
        alpha = tmux.planned_window(windows, os.path.join(root, "alpha"))
        argv = ["swarmforge", "launch", "claude"]
        window_id = tmux.open_window(session.id, alpha, argv)
        tag_session()
        self.assertIn(("-u", "new-window", "-d", "-P", "-t", session.id + ":",
                       "-n", "Alpha", "-c", alpha.directory,
                       "-F", "#{window_id}", "--", *argv), self.server.calls)
        window = self.server.find(window_id, window=True)
        self.assertEqual(window["argv"], argv)
        self.assertEqual(self.server.tags(), (root, [root, alpha.directory]))

    def test_without_a_command_the_window_runs_the_default_shell(self):
        root = self.layout(others=("alpha",))
        windows, session, _, tag_session = self.session(root)
        alpha = tmux.planned_window(windows, os.path.join(root, "alpha"))
        window_id = tmux.open_window(session.id, alpha)
        tag_session()
        self.assertIn(("-u", "new-window", "-d", "-P", "-t", session.id + ":",
                       "-n", "Alpha", "-c", alpha.directory,
                       "-F", "#{window_id}"), self.server.calls)
        self.assertNotIn("argv", self.server.find(window_id, window=True))

    def test_a_command_tmux_would_not_run_as_given_is_refused(self):
        window = tmux.Window("Alpha", "/r/alpha")
        for argv, reason in (
                (["swarmforge launch claude"], "two or more words"),
                ([], "two or more words"),
                ("swarmforge launch", "two or more words"),
                (["swarmforge", "launch;", "run-shell", "touch /tmp/x"],
                 "may not end in ';'"),
                (["swarmforge", "launch\\;"], "may not end in ';'")):
            with self.subTest(argv=argv), \
                    self.assertRaisesRegex(ValueError, reason):
                tmux.open_window("$0", window, argv)
            with self.subTest(argv=argv, respawn=True), \
                    self.assertRaisesRegex(ValueError, reason):
                tmux.respawn_window("@1", window, argv)
        self.assertEqual(self.server.calls, [])

    def test_a_name_or_directory_tmux_would_split_at_is_refused(self):
        for window, word in ((tmux.Window("A;", "/r/a"), "A;"),
                             (tmux.Window("A", "/r/a;"), "/r/a;")):
            pattern = "may not end in ';': %r" % word
            with self.subTest(word=word), \
                    self.assertRaisesRegex(tmux.TmuxError, pattern):
                tmux.open_window("$0", window, ["true", "1"])
            with self.subTest(word=word, move=True), \
                    self.assertRaisesRegex(tmux.TmuxError, pattern):
                tmux.move_window("@1", "$0", window)
        with self.assertRaisesRegex(tmux.TmuxError, "may not end in ';': '/r/a;'"):
            tmux.respawn_window("@1", tmux.Window("A", "/r/a;"), ["true", "1"])
        self.assertEqual(self.server.calls, [])

    def test_a_root_tmux_would_split_at_is_refused_before_a_session_is_made(self):
        windows = [tmux.Window("Repo", "/r;"), tmux.Window("Alpha", "/r;/a")]
        with self.assertRaisesRegex(tmux.TmuxError, "may not end in ';': '/r;'"):
            tmux.repo_session(windows, name="work")
        self.assertEqual(self.server.sessions, {})
        self.assertEqual([call[1] for call in self.server.calls], ["list-sessions"])

    def test_an_adopted_window_tmux_would_split_at_is_left_untagged(self):
        self.server.add_session("r", [("Repo", "/r"), ("Alpha", "/r/a;")])
        windows = [tmux.Window("Repo", "/r"), tmux.Window("Alpha", "/r/a;")]
        with self.assertRaisesRegex(tmux.TmuxError, "may not end in ';': '/r/a;'"):
            tmux.repo_session(windows)
        self.assertEqual(self.server.tags("r"), (None, ["/r", None]))

    def test_a_respawned_window_runs_its_command_kept_open_in_its_directory(self):
        root = self.layout(others=("alpha",))
        windows, session, _, _ = self.session(root)
        alpha = tmux.planned_window(windows, os.path.join(root, "alpha"))
        window_id = tmux.open_window(session.id, alpha)
        tmux.remain_on_exit(window_id)
        tmux.respawn_window(window_id, alpha, ["true", "1"])
        window = self.server.find(window_id, window=True)
        self.assertEqual((window["argv"], window["directory"], window["env"]),
                         (["true", "1"], alpha.directory, []))
        self.assertEqual(window["options_at_start"], {
            tmux.PATH_OPTION: alpha.directory, "remain-on-exit": "on"})

    def test_a_respawned_command_gets_the_environment_given(self):
        root = self.layout(others=("alpha",))
        windows, session, _, _ = self.session(root)
        alpha = tmux.planned_window(windows, os.path.join(root, "alpha"))
        window_id = tmux.open_window(session.id, alpha)
        with self.assertRaisesRegex(ValueError, "may not end in ';'"):
            tmux.respawn_window(window_id, alpha, ["true", "1"], {"A": "x;"})
        tmux.respawn_window(window_id, alpha, ["true", "1"],
                            {"TMPDIR": "/t #1", "B": "2"})
        window = self.server.find(window_id, window=True)
        self.assertEqual((window["argv"], window["env"]),
                         (["true", "1"], ["TMPDIR=/t #1", "B=2"]))

    def test_tmux_open_then_recognises_the_window(self):
        root = self.layout()
        windows, session, _, tag_session = self.session(root)
        main = tmux.planned_window(windows, os.path.join(root, "main"))
        tmux.open_window(session.id, main, ["true", "1"])
        tag_session()
        tmux.open_session(root)
        self.assertEqual(self.server.window_list(),
                         ["Repo", "Main", "Feature Tmux Tui"])


class MovingAWindow(WindowCase):
    def test_a_window_is_moved_tagged_and_renamed_as_planned(self):
        root = self.layout(others=("alpha",))
        home = self.server.add_session("home", [("bash", "/home")])
        window_id = home["windows"][0]["window_id"]
        windows, session, _, tag_session = self.session(root)
        alpha = tmux.planned_window(windows, os.path.join(root, "alpha"))
        tmux.move_window(window_id, session.id, alpha)
        tag_session()
        self.assertEqual(self.server.window_list(), ["Repo", "Alpha"])
        self.assertNotIn("home", self.server.sessions)
        self.assertEqual(self.server.tags(), (root, [root, alpha.directory]))
        self.assertIn(("move-window", "-d", "-s", window_id,
                       "-t", session.id + ":"), self.server.calls)
        tmux.open_session(root)
        self.assertEqual(self.server.window_list(), ["Repo", "Alpha", "Main"])

    def test_a_path_holding_a_line_break_is_refused_before_tmux_runs(self):
        with self.assertRaisesRegex(tmux.TmuxError, "holds a line break"):
            tmux.move_window("@1", "$0", tmux.Window("A", "/r/a\nb"))
        self.assertEqual(self.server.calls, [])


class TakingABuffer(WindowCase):
    def test_a_buffer_is_read_as_bytes_then_deleted(self):
        self.server.buffers["swarmforge-message-a"] = b"hi\r\n\xff"
        self.assertEqual(tmux.take_buffer("swarmforge-message-a"), b"hi\r\n\xff")
        self.assertEqual(self.server.buffers, {})
        self.assertEqual(self.server.calls, [
            ("show-buffer", "-b", "swarmforge-message-a"),
            ("delete-buffer", "-b", "swarmforge-message-a")])

    def test_a_missing_buffer_is_an_error(self):
        with self.assertRaisesRegex(tmux.TmuxError, "unknown buffer"):
            tmux.take_buffer("swarmforge-message-a")

    def test_a_name_tmux_would_split_at_is_refused_before_tmux_runs(self):
        with self.assertRaisesRegex(tmux.TmuxError, "may not end in ';': 'a;'"):
            tmux.take_buffer("a;")
        self.assertEqual(self.server.calls, [])


class KillingAWindow(WindowCase):
    def test_only_the_window_named_is_closed(self):
        record = self.server.add_session("repo", [("Repo", "/r"), ("Alpha", "/r/a")])
        tmux.kill_window(record["windows"][1]["window_id"])
        self.assertEqual(self.server.window_list(), ["Repo"])

    def test_a_pane_is_traced_to_its_window_and_its_tag(self):
        repo, alpha = self.server.add_session(
            "repo", [("Repo", "/r"), ("Alpha", "/r/a\tb", "/r/a\tb")])["windows"]
        self.assertEqual(tmux.pane_window(alpha["pane_id"]), (alpha["window_id"], "/r/a\tb"))
        self.assertEqual(tmux.pane_window(repo["pane_id"]), (repo["window_id"], ""))
        self.assertIn(("display-message", "-p", "-t", alpha["pane_id"],
                       "#{window_id}\t#{%s}" % tmux.PATH_OPTION), self.server.calls)


if __name__ == "__main__":
    unittest.main()
