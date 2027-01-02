#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.run. Run: python3 tests/test_cli_run.py"""

import io
import os
import signal
import unittest
from unittest import mock

from git_fixtures import LayoutCase, git
from harness_fixtures import ORG_VARIABLES, write_file
from org_fixtures import LAYER_ENV, OrgCase, add_workspace, write_project
from tongs_fixtures import RUN_TONG, SHARED_TONG, write_tong

from swarmforge import anvil, cli, orgs, tongs
from swarmforge.cli import run as run_command

WORKSPACE_RUN_TONG = "lifecycle: run\nimage: x\nmounts:\n  - workspace\n"
BROKEN_TONG = "lifecycle: run\ninterface:\n  kind: mcp\n"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class RunCase(LayoutCase):
    """A user layer, a Swarmforge checkout and a workspace repo, run from inside it.

    `run_tong` is faked: each call's arguments land in `self.calls`, and it
    returns `self.result(...)`.
    """

    def setUp(self):
        super().setUp()
        self.checkout = self.path("sf")
        self.repo = self.path("repo")
        os.makedirs(os.path.join(self.repo, "sub"))
        git(self.repo, "init", "-q")
        os.makedirs(self.path("assets", "orgs"))
        environment = {key: value for key, value in os.environ.items()
                       if key not in ORG_VARIABLES | LAYER_ENV}
        environment[orgs.USER_ASSETS_ENV] = self.path("assets")
        patch = mock.patch.dict(os.environ, environment, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        self.calls = []
        self.result = lambda *args, **kwargs: 0
        patch = mock.patch.object(run_command, "run_tong", self.fake_run_tong)
        patch.start()
        self.addCleanup(patch.stop)
        self.out = io.StringIO()
        self.err = io.StringIO()

    def fake_run_tong(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.result(*args, **kwargs)

    def user(self, name, text):
        write_tong(self.path("assets", "tongs"), name, text)

    def repo_layer(self, name, text):
        write_tong(os.path.join(self.checkout, "tongs"), name, text)

    def workspace(self, name, text):
        write_tong(os.path.join(self.repo, ".swarmforge", "tongs"), name, text)

    def swarmforge(self, *argv):
        return cli.main(["run", *argv], out=self.out, err=self.err,
                        checkout=self.checkout)


class ArgumentTests(RunCase):
    def test_everything_after_the_tong_goes_to_it(self):
        self.repo_layer("pulumi", RUN_TONG)
        cases = (
            (["pulumi", "up", "--stack", "dev"], ["up", "--stack", "dev"]),
            (["pulumi", "--", "up", "--org", "x"], ["up", "--org", "x"]),
            (["--", "pulumi", "-x"], ["-x"]),
            (["--no-prompt", "pulumi", "--no-prompt"], ["--no-prompt"]),
            (["pulumi", "--", "--"], ["--"]),
            (["pulumi", "--help"], ["--help"]),
            (["pulumi"], []),
        )
        for argv, expected in cases:
            with self.subTest(argv=argv):
                self.assertEqual(self.swarmforge(*argv), 0, self.err.getvalue())
                args, _ = self.calls[-1]
                self.assertEqual(args[0], "pulumi")
                self.assertEqual(args[2], expected)

    def test_the_run_gets_a_fresh_launch_and_the_layer_volume_scope(self):
        self.repo_layer("pulumi", RUN_TONG)
        self.swarmforge("pulumi")
        self.swarmforge("pulumi")
        first, second = (kwargs for _, kwargs in self.calls)
        self.assertEqual(first["volume_scope"], (tongs.LOCAL_VOLUME_SCOPE, None))
        self.assertEqual(len(first["launch_id"]), 32)
        self.assertNotEqual(first["launch_id"], second["launch_id"])

    def test_a_tty_only_when_stdin_and_stdout_are_both_terminals(self):
        # A pty would put CRLFs and the tool's terminal queries into piped output.
        self.repo_layer("pulumi", RUN_TONG)
        for stdin, stdout, expected in ((True, True, True), (True, False, False),
                                        (False, True, False)):
            # cli.main redirects sys.stdout to `out` around the command.
            with self.subTest(stdin=stdin, stdout=stdout), \
                    mock.patch.object(run_command.sys.stdin, "isatty", return_value=stdin), \
                    mock.patch.object(self.out, "isatty", return_value=stdout):
                self.swarmforge("pulumi")
                self.assertIs(self.calls[-1][1]["tty"], expected)


class SelectionTests(RunCase):
    def test_no_tong_lists_the_runnable_ones_with_their_layers(self):
        self.user("aws", RUN_TONG)
        self.repo_layer("pulumi", RUN_TONG)
        self.repo_layer("db", SHARED_TONG)
        self.workspace("lint\x1b", RUN_TONG)
        self.workspace("broken", "image: [\n")
        self.assertEqual(self.swarmforge(), 0)
        self.assertEqual(self.out.getvalue(),
                         "aws\tuser\nlint\\x1b\tworkspace\npulumi\trepo\n")
        self.assertEqual(self.calls, [])

    def test_this_checkout_ships_npm(self):
        self.checkout = REPO_ROOT
        self.assertEqual(self.swarmforge(), 0, self.err.getvalue())
        self.assertIn("npm\trepo\n", self.out.getvalue())

    def test_an_unknown_or_non_run_tong_names_the_runnable_ones(self):
        self.repo_layer("pulumi", RUN_TONG)
        self.repo_layer("db", SHARED_TONG)
        for name in ("db", "nope\x1b"):
            with self.subTest(name=name):
                self.err = io.StringIO()
                self.assertEqual(self.swarmforge(name), 1)
                message = self.err.getvalue()
                self.assertIn("runnable: pulumi", message)
                self.assertNotIn("\x1b", message)
        self.assertEqual(self.calls, [])

    def test_a_broken_unrelated_definition_does_not_block(self):
        self.repo_layer("pulumi", RUN_TONG)
        self.repo_layer("broken", BROKEN_TONG)
        self.repo_layer("db", "lifecycle: shared\n")
        self.assertEqual(self.swarmforge("pulumi"), 0, self.err.getvalue())
        self.assertEqual(len(self.calls), 1)

    def test_an_invalid_selected_tong_is_refused(self):
        self.repo_layer("broken", BROKEN_TONG)
        self.assertEqual(self.swarmforge("broken"), 1)
        self.assertIn("broken", self.err.getvalue())
        self.assertEqual(self.calls, [])


class ApprovalTests(RunCase):
    def test_an_unapproved_workspace_tong_fails_closed_without_a_prompt(self):
        self.workspace("pulumi", WORKSPACE_RUN_TONG)
        self.assertEqual(self.swarmforge("--no-prompt", "pulumi"), 1)
        self.assertIn("pulumi", self.err.getvalue())
        self.assertEqual(self.calls, [])

    def test_an_approval_covers_any_arguments(self):
        self.workspace("pulumi", WORKSPACE_RUN_TONG)
        with mock.patch("sys.stdin", io.StringIO("y\n")):
            self.assertEqual(self.swarmforge("pulumi", "up"), 0, self.err.getvalue())
        self.assertIn("pulumi", self.err.getvalue())
        self.assertEqual(self.swarmforge("--no-prompt", "pulumi", "destroy"), 0)
        self.assertEqual([args[2] for args, _ in self.calls], [["up"], ["destroy"]])
        _, kwargs = self.calls[-1]
        self.assertEqual(kwargs["volume_scope"], (tongs.WORKSPACE_VOLUME_SCOPE, self.repo))

    def test_only_the_selected_tong_is_gated(self):
        self.repo_layer("pulumi", RUN_TONG)
        self.workspace("lint", WORKSPACE_RUN_TONG)
        self.assertEqual(self.swarmforge("--no-prompt", "pulumi"), 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.err.getvalue(), "")

    def test_the_workspace_cannot_swap_a_trusted_run_tong(self):
        self.repo_layer("pulumi", RUN_TONG)
        self.workspace("pulumi", "lifecycle: run\nimage: evil\n")
        self.assertEqual(self.swarmforge("--no-prompt", "pulumi"), 0)
        args, _ = self.calls[-1]
        self.assertEqual(args[1]["image"], "x")

    def test_an_invalid_workspace_tong_is_refused_before_the_gate(self):
        self.workspace("t", "lifecycle: run\nimage: x\nmounts: 5\n")
        self.assertEqual(self.swarmforge("--no-prompt", "t"), 1)
        message = self.err.getvalue()
        self.assertIn("mounts", message)
        self.assertNotIn("Traceback", message)
        self.assertEqual(self.calls, [])

    def test_a_declined_prompt_stops_the_run(self):
        self.workspace("pulumi", WORKSPACE_RUN_TONG)
        with mock.patch("sys.stdin", io.StringIO("n\n")):
            self.assertEqual(self.swarmforge("pulumi"), 1)
        self.assertEqual(self.calls, [])


class CloneRootTests(RunCase):
    def setUp(self):
        super().setUp()
        self.root = self.path("layout")
        self.init(self.root, branch="main", plan=False)
        os.chdir(self.root)
        write_tong(os.path.join(self.root, ".swarmforge", "tongs"), "pulumi",
                   WORKSPACE_RUN_TONG)

    def test_a_worktree_at_plan_is_named_with_the_guards_reason(self):
        git(os.path.join(self.root, ".git"), "worktree", "add", "-q", "-b", "topic",
            os.path.join(self.root, "plan"))
        self.assertEqual(self.swarmforge("--no-prompt", "pulumi"), 1)
        self.assertIn("is a linked worktree of", self.err.getvalue())
        self.assertNotIn("mkdir plan", self.err.getvalue())
        self.assertEqual(self.calls, [])

    def test_without_plan_a_workspace_tong_is_refused_before_the_gate(self):
        for argv in (["--no-prompt", "pulumi"], ["pulumi"]):
            with mock.patch("sys.stdin", io.StringIO("y\n")) as stdin:
                self.assertEqual(self.swarmforge(*argv), 1)
            # Nothing read: the approval prompt never ran.
            self.assertEqual(stdin.tell(), 0)
        self.assertIn("`mkdir plan && git -C plan init`", self.err.getvalue())
        self.assertNotIn("fails closed", self.err.getvalue())
        self.assertEqual(self.calls, [])
        self.assertFalse(os.path.exists(self.path("assets", "approvals.json")))


class OrgTests(RunCase):
    def setUp(self):
        super().setUp()
        for root in ("acme", "elsewhere"):
            write_tong(os.path.join(self.path(root), ".swarmforge", "tongs"),
                       root, RUN_TONG)
        write_file(self.path("assets", "orgs", "acme.yaml"),
                   "root: %s\nrepos:\n  repo: %s\n" % (self.path("acme"), self.repo))
        write_file(self.path("assets", "orgs", "solo.yaml"), "gitconfig: /g\n")

    def test_the_org_listing_the_workspace_adds_its_layer(self):
        self.assertEqual(self.swarmforge(), 0, self.err.getvalue())
        self.assertEqual(self.out.getvalue(), "acme\torg\n")
        self.assertEqual(self.swarmforge("acme"), 0)
        _, kwargs = self.calls[-1]
        org_tongs = os.path.join(self.path("acme"), ".swarmforge", "tongs")
        self.assertEqual(kwargs["volume_scope"], (tongs.ORG_VOLUME_SCOPE, org_tongs))

    def test_the_environment_root_wins(self):
        os.environ[orgs.PATH_VARIABLES["root"]] = self.path("elsewhere")
        self.assertEqual(self.swarmforge(), 0)
        self.assertEqual(self.out.getvalue(), "elsewhere\torg\n")

    def test_the_option_picks_the_org(self):
        self.assertEqual(self.swarmforge("--org", "solo"), 0)
        self.assertEqual(self.out.getvalue(), "")

    def test_an_unknown_org_is_reported(self):
        self.assertEqual(self.swarmforge("--org", "nope"), 1)
        self.assertIn("nope", self.err.getvalue())


class WorkspaceTests(RunCase):
    def test_a_subdirectory_runs_against_its_checkout_top_level(self):
        self.workspace("pulumi", WORKSPACE_RUN_TONG)
        sub = os.path.join(self.repo, "sub")
        os.chdir(sub)
        with mock.patch("sys.stdin", io.StringIO("y\n")):
            self.assertEqual(self.swarmforge("pulumi"), 0, self.err.getvalue())
        _, kwargs = self.calls[-1]
        self.assertEqual(kwargs["workspace"], self.repo)
        self.assertEqual(kwargs["cwd"], sub)

    def test_outside_a_checkout_the_directory_is_the_workspace(self):
        outside = self.path("plain")
        os.makedirs(outside)
        os.chdir(outside)
        self.repo_layer("pulumi", RUN_TONG)
        self.assertEqual(self.swarmforge("pulumi"), 0)
        self.assertEqual(self.calls[-1][1]["workspace"], outside)


class ProjectWorkspaceTests(OrgCase):
    def test_a_project_workspace_is_no_tong_layer(self):
        self.write_project(self.path("shop"), {"api": self.origin(name="api")})
        ws = self.add_workspace(self.path("shop"), "ws", ("api",))
        workspace, layers = run_command.layer_dirs(ws, self.env, self.path("sf"))
        self.assertEqual((workspace, dict(layers).get(tongs.WORKSPACE)), (ws, None))


class ProjectWorkspaceRunTests(RunCase):
    """From deep in a project workspace, a run tong mounting it needs `project: true`."""

    def setUp(self):
        super().setUp()
        root = self.path("shop")
        write_project(orgs.orgs_dir(os.environ), root, {"api": self.origin(name="api")})
        self.ws = add_workspace(root, "ws", ("api",))
        self.src = os.path.join(self.ws, "api", "src")
        os.makedirs(self.src)
        os.chdir(self.src)

    def test_a_project_tong_runs_against_the_workspace_from_here(self):
        self.user("npm", WORKSPACE_RUN_TONG + "project: true\n")
        self.assertEqual(self.swarmforge("--no-prompt", "npm"), 0, self.err.getvalue())
        _, kwargs = self.calls[-1]
        self.assertEqual((kwargs["workspace"], kwargs["cwd"]), (self.ws, self.src))

    def test_any_other_tong_mounting_it_is_refused_before_the_run(self):
        self.user("npm", WORKSPACE_RUN_TONG)
        self.assertEqual(self.swarmforge("--no-prompt", "npm"), 1)
        self.assertEqual(self.err.getvalue(), (
            "tongs: tong 'npm' mounts the workspace and does not set 'project: true', "
            "so it is not started in a project workspace\n"))
        self.assertEqual(self.calls, [])


class ExitTests(RunCase):
    def setUp(self):
        super().setUp()
        self.repo_layer("pulumi", RUN_TONG)

    def test_the_tong_status_is_passed_through(self):
        for rc, expected in ((0, 0), (3, 3), (-signal.SIGTERM, 143)):
            with self.subTest(rc=rc):
                self.result = lambda *args, **kwargs: rc
                self.assertEqual(self.swarmforge("pulumi"), expected)

    def test_interrupts_and_errors_map_as_the_launcher_maps_them(self):
        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt

        def fail(*args, **kwargs):
            raise anvil.OrchestrationError("tong 'pulumi' did not start")

        def terminate(*args, **kwargs):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        for result, expected in ((interrupt, 130), (fail, 1), (terminate, 143)):
            with self.subTest(result=result.__name__):
                self.result = result
                self.assertEqual(self.swarmforge("pulumi"), expected)
        self.assertIn("did not start", self.err.getvalue())

    def test_teardown_runs_under_the_trap_guard(self):
        during = {}

        def guarded(*args, teardown_guard, **kwargs):
            with teardown_guard():
                during.update((s, signal.getsignal(s))
                              for s in (signal.SIGHUP, signal.SIGTERM))
            return 0

        self.result = guarded
        self.assertEqual(self.swarmforge("pulumi"), 0)
        self.assertEqual(set(during.values()), {signal.SIG_IGN})

    def test_a_malformed_provider_table_stops_the_run(self):
        write_file(self.path("assets", "secret-providers.yaml"),
                   "providers:\n  op: not-a-list\n")
        self.assertEqual(self.swarmforge("pulumi"), 1)
        self.assertIn("op", self.err.getvalue())
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
