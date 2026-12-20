#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.tmux. Run: python3 tests/test_cli_tmux.py"""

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

from swarmforge import cli
from swarmforge import tmux
from swarmforge import worktrees

from git_fixtures import LayoutCase
from tmux_fixtures import FakeServer

OPEN_SESSION = tmux.open_session


class TmuxCommandCase(LayoutCase):
    """The session work is faked out on `swarmforge.tmux`; what is under test is the wiring.

    The user layer is an empty scratch one, so no org applies until a test writes one.
    """

    def setUp(self):
        super().setUp()
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.calls = []
        os.makedirs(self.path("assets", "orgs"))
        environment = {key: value for key, value in os.environ.items()
                       if key != "SWARMFORGE_ORG"}
        environment.update(SWARMFORGE_USER_ASSETS_DIR=self.path("assets"),
                           GIT_CEILING_DIRECTORIES=self.tmp)
        patch = mock.patch.dict(os.environ, environment, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

        def open_session(path, name=None, org=None, default=None):
            self.calls.append(("open", path, name, default, org))
            opened = sum(call[0] == "open" for call in self.calls)
            return tmux.Session("$%d" % opened, name or default or "repo")

        def attach(session_id):
            self.calls.append(("attach", session_id))

        for name, fake in (("open_session", open_session), ("attach", attach)):
            patch = mock.patch.object(tmux, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, argv):
        return cli.main(argv, out=self.out, err=self.err)


class OpenTests(TmuxCommandCase):
    def test_path_defaults_to_the_current_directory_and_attaches(self):
        self.assertEqual(self.main(["tmux", "open"]), 0)
        self.assertEqual(self.calls, [("open", ".", None, None, None), ("attach", "$1")])
        self.assertEqual(self.out.getvalue(), "")

    def test_path_and_name_are_passed_through(self):
        self.assertEqual(self.main(["tmux", "open", "~/r", "--name", "work"]), 0)
        self.assertEqual(self.calls[0], ("open", "~/r", "work", None, None))

    def test_detach_prints_the_session_instead_of_attaching(self):
        for flag in ("-d", "--detach"):
            with self.subTest(flag=flag):
                self.out, self.calls[:] = io.StringIO(), []
                self.assertEqual(self.main(["tmux", "open", flag]), 0)
                self.assertEqual(self.calls, [("open", ".", None, None, None)])
                self.assertEqual(self.out.getvalue(), "repo\n")

    def test_a_tmux_failure_is_one_line_and_exit_1(self):
        with mock.patch.object(tmux, "open_session",
                               side_effect=tmux.TmuxError("/x is not a directory")):
            self.assertEqual(self.main(["tmux", "open", "/x"]), 1)
        self.assertEqual(self.err.getvalue(), "swarmforge: /x is not a directory\n")

    def test_a_name_tmux_would_split_at_is_one_line_and_exit_1(self):
        self.clone(self.origin(others=()), self.path("repo"))
        server = FakeServer()
        with mock.patch.object(tmux, "open_session", OPEN_SESSION), \
                mock.patch.object(tmux, "tmux", server):
            self.assertEqual(self.main(["tmux", "open", self.path("repo"),
                                        "--name", "x;"]), 1)
        self.assertEqual(self.err.getvalue(),
                         "swarmforge: a tmux word may not end in ';': 'x;'\n")
        self.assertEqual(server.sessions, {})

    def test_an_empty_argument_is_a_usage_error(self):
        for argv in (["tmux", "open", ""], ["tmux", "open", "--name", ""]):
            with self.subTest(argv=argv):
                self.err = io.StringIO()
                self.assertEqual(self.main(argv), 2)
                self.assertIn("must not be empty", self.err.getvalue())
        self.assertEqual(self.calls, [])

    def test_an_action_is_required(self):
        self.assertEqual(self.main(["tmux"]), 2)
        self.assertIn("usage: swarmforge tmux", self.err.getvalue())

    def test_more_than_one_path_is_a_usage_error(self):
        self.assertEqual(self.main(["tmux", "open", "a", "b"]), 2)
        self.assertIn("give one PATH", self.err.getvalue())
        self.assertEqual(self.calls, [])


class OrgTests(TmuxCommandCase):
    """Org acme lists api and web, real layouts; a session opens only for a repository."""

    def setUp(self):
        super().setUp()
        for name in ("api", "web"):
            self.clone(self.origin(others=(), name=name + "-origin"),
                       self.path(name))
        self.write_org("api: %s\nweb: %s\n" % (self.path("api"), self.path("web")))
        fake = tmux.open_session

        def open_session(path, name=None, org=None, default=None):
            worktrees.find_repository(path)
            return fake(path, name, org, default)
        patch = mock.patch.object(tmux, "open_session", open_session)
        patch.start()
        self.addCleanup(patch.stop)

    def write_org(self, repos):
        with open(self.path("assets", "orgs", "acme.yaml"), "w") as handle:
            handle.write("repos:\n" + "".join("  " + line + "\n"
                                              for line in repos.splitlines()))

    def opened(self):
        return [call[1:] for call in self.calls if call[0] == "open"]

    def test_a_path_in_an_org_repo_is_prefixed_and_tagged(self):
        main = os.path.join(self.path("api"), "main")
        self.assertEqual(self.main(["tmux", "open", main]), 0)
        self.assertEqual(self.opened(), [(main, None, "acme-api", "acme")])

    def test_a_given_name_wins_on_the_path_route(self):
        self.assertEqual(self.main(["tmux", "open", self.path("api"),
                                    "--name", "work"]), 0)
        self.assertEqual(self.opened(), [(self.path("api"), "work", "acme-api", "acme")])

    def test_the_org_environment_variable_is_honoured(self):
        with mock.patch.dict(os.environ, SWARMFORGE_ORG="acme"):
            self.main(["tmux", "open", self.path("api")])
        with mock.patch.dict(os.environ, SWARMFORGE_ORG="nope"):
            self.assertEqual(self.main(["tmux", "open", self.path("api")]), 1)
        self.assertEqual(self.opened(), [(self.path("api"), None, "acme-api", "acme")])
        self.assertIn("no org 'nope'", self.err.getvalue())

    def test_both_routes_reach_the_same_session(self):
        self.main(["tmux", "open", "-d", self.path("api")])
        self.main(["tmux", "open", "-d", "--org", "acme", "api"])
        self.assertEqual(self.opened(), [(self.path("api"), None, "acme-api", "acme")] * 2)
        self.assertEqual(self.out.getvalue(), "acme-api\nacme-api\n")

    def test_every_repo_opens_detached_then_the_first_is_attached(self):
        self.assertEqual(self.main(["tmux", "open", "--org", "acme"]), 0)
        self.assertEqual(self.calls, [
            ("open", self.path("api"), None, "acme-api", "acme"),
            ("open", self.path("web"), None, "acme-web", "acme"),
            ("attach", "$1")])

    def test_named_repos_open_in_the_order_given(self):
        self.assertEqual(self.main(["tmux", "open", "--org", "acme", "-d",
                                    "web", "api"]), 0)
        self.assertEqual(self.out.getvalue(), "acme-web\nacme-api\n")
        self.assertNotIn("attach", [call[0] for call in self.calls])

    def test_an_unknown_repo_lists_the_valid_ones_before_opening(self):
        self.assertEqual(self.main(["tmux", "open", "--org", "acme",
                                    "api", "nope"]), 1)
        self.assertRegex(self.err.getvalue(),
                         r"acme.yaml: no repo 'nope' \(known: api, web\)\n")
        self.assertEqual(self.calls, [])

    def test_an_unknown_org_is_an_error(self):
        self.assertEqual(self.main(["tmux", "open", "--org", "nope"]), 1)
        self.assertIn("no org 'nope' (known: acme)", self.err.getvalue())

    def test_missing_and_non_repository_entries_are_skipped(self):
        os.makedirs(self.path("plain"))
        self.write_org("gone: %s\nplain: %s\nweb: %s\n" % (
            self.path("gone"), self.path("plain"), self.path("web")))
        self.assertEqual(self.main(["tmux", "open", "--org", "acme", "-d"]), 0)
        self.assertEqual(self.out.getvalue(), "acme-web\n")
        lines = self.err.getvalue().splitlines()
        self.assertEqual([line.split(":")[:2] for line in lines],
                         [["swarmforge", " skipping gone"],
                          ["swarmforge", " skipping plain"]])

    def test_a_repo_tmux_fails_to_open_is_skipped(self):
        fake = tmux.open_session

        def open_session(path, name=None, org=None, default=None):
            if default == "acme-api":
                raise tmux.TmuxError("duplicate session", 1)
            return fake(path, name, org, default)
        with mock.patch.object(tmux, "open_session", open_session):
            self.assertEqual(self.main(["tmux", "open", "--org", "acme"]), 0)
        self.assertEqual(self.err.getvalue(),
                         "swarmforge: skipping api: duplicate session\n")
        self.assertEqual(self.calls[-1], ("attach", "$1"))

    def test_nothing_opened_is_exit_1(self):
        self.write_org("gone: %s\n" % self.path("gone"))
        self.assertEqual(self.main(["tmux", "open", "--org", "acme"]), 1)
        self.assertIn("no repo of org acme opened", self.err.getvalue())
        self.assertEqual(self.calls, [])

    def test_a_name_with_an_org_is_a_usage_error(self):
        self.assertEqual(self.main(["tmux", "open", "--org", "acme",
                                    "--name", "x"]), 2)
        self.assertIn("not allowed with", self.err.getvalue())
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
