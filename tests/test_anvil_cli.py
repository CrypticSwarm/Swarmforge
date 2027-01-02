#!/usr/bin/env python3
"""Unit tests for swarmforge.anvil.cli. Run: python3 tests/test_anvil_cli.py"""

import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the launcher's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# `python3 -m unittest tests.<module>` does not put this directory on the path.
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# `anvil` is already these tests' word for the container the launcher wraps.
from swarmforge import anvil as launcher
from swarmforge import tongs

from anvil_fixtures import ANVIL_ARGV
from git_fixtures import LayoutCase
from org_fixtures import OrgCase


# The subprocess tests below drive the shim the Makefile launches.
LAUNCHER_BIN = os.path.join(REPO_ROOT, "bin", "run-anvil")


class ParseArgsTests(unittest.TestCase):
    def test_splits_layers_and_command_at_separator(self):
        opts, cmd = launcher.parse_args(
            ["--repo-tongs", "/r", "--workspace-tongs", "/w", "--", "docker", "run", "img"]
        )
        self.assertEqual(opts.layer_dirs, [(tongs.REPO, "/r"), (tongs.WORKSPACE, "/w")])
        self.assertEqual(cmd, ["docker", "run", "img"])

    def test_layers_ordered_canonically_regardless_of_flag_order(self):
        opts, _ = launcher.parse_args(
            ["--workspace-tongs", "/w", "--user-tongs", "/u", "--", "x"]
        )
        self.assertEqual(opts.layer_dirs, [(tongs.USER, "/u"), (tongs.WORKSPACE, "/w")])

    def test_no_layer_flags_is_valid(self):
        opts, cmd = launcher.parse_args(["--", "docker", "run", "img"])
        self.assertEqual(opts.layer_dirs, [])
        self.assertEqual(cmd, ["docker", "run", "img"])

    def test_approval_options_default_to_inert(self):
        opts, _ = launcher.parse_args(["--", "x"])
        self.assertIsNone(opts.workspace)
        self.assertIsNone(opts.approvals)
        self.assertIsNone(opts.providers)
        self.assertIsNone(opts.anvil_image)
        self.assertFalse(opts.no_prompt)

    def test_parses_workspace_approvals_and_no_prompt(self):
        opts, cmd = launcher.parse_args(
            ["--workspace", "/ws", "--approvals", "/a.json",
             "--providers", "/p.yaml", "--anvil-image", "anvil:img",
             "--no-prompt", "--", "x"]
        )
        self.assertEqual(opts.workspace, "/ws")
        self.assertEqual(opts.approvals, "/a.json")
        self.assertEqual(opts.providers, "/p.yaml")
        self.assertEqual(opts.anvil_image, "anvil:img")
        self.assertTrue(opts.no_prompt)
        self.assertEqual(cmd, ["x"])

    def test_tmux_options_come_from_the_environment(self):
        opts, _ = launcher.parse_args(
            ["--", "x"],
            environ={"TMUX": "/tmp/tmux-1000/default,4242,3", "TMUX_PANE": "%7"},
        )
        self.assertEqual((opts.tmux, opts.tmux_pane), ("/tmp/tmux-1000/default,4242,3", "%7"))
        opts, _ = launcher.parse_args(["--", "x"], environ={"TMUX": "", "TMUX_PANE": ""})
        self.assertEqual((opts.tmux, opts.tmux_pane), (None, None))
        with mock.patch.dict(os.environ, {"TMUX": "/tmp/tmux-1/s,1,0", "TMUX_PANE": "%1"}):
            opts, _ = launcher.parse_args(["--", "x"])
        self.assertEqual((opts.tmux, opts.tmux_pane), ("/tmp/tmux-1/s,1,0", "%1"))

    def test_parses_harness(self):
        opts, _ = launcher.parse_args(["--harness", "claude", "--", "x"])
        self.assertEqual(opts.harness, "claude")

    def test_each_parse_mints_its_own_launch_id(self):
        first = launcher.parse_args(["--", "x"])[0].launch_id
        second = launcher.parse_args(["--", "x"])[0].launch_id
        self.assertEqual(len(first), tongs.LAUNCH_ID_LENGTH)
        self.assertNotEqual(first, second)

    def test_harness_defaults_to_none(self):
        opts, _ = launcher.parse_args(["--", "x"])
        self.assertIsNone(opts.harness)

    def test_harness_without_value_raises(self):
        with self.assertRaises(launcher.UsageError):
            launcher.parse_args(["--harness"])

    def test_anvil_image_without_value_raises(self):
        with self.assertRaises(launcher.UsageError):
            launcher.parse_args(["--anvil-image"])

    def test_parses_opening_message(self):
        self.assertIsNone(launcher.parse_args(["--", "x"])[0].opening_message)
        opts, _ = launcher.parse_args(["--opening-message", "/m", "--", "x"])
        self.assertEqual(opts.opening_message, "/m")

    def test_opening_message_without_value_raises(self):
        with self.assertRaises(launcher.UsageError):
            launcher.parse_args(["--opening-message"])

    def test_workspace_without_value_raises(self):
        with self.assertRaises(launcher.UsageError):
            launcher.parse_args(["--workspace"])

    def test_approvals_without_value_raises(self):
        with self.assertRaises(launcher.UsageError):
            launcher.parse_args(["--approvals"])

    def test_providers_without_value_raises(self):
        with self.assertRaises(launcher.UsageError):
            launcher.parse_args(["--providers"])

    def test_missing_separator_raises(self):
        with self.assertRaises(launcher.UsageError):
            launcher.parse_args(["--repo-tongs", "/r", "docker", "run"])

    def test_empty_command_after_separator_raises(self):
        with self.assertRaises(launcher.UsageError):
            launcher.parse_args(["--repo-tongs", "/r", "--"])

    def test_flag_without_value_raises(self):
        with self.assertRaises(launcher.UsageError):
            launcher.parse_args(["--repo-tongs"])

    def test_unknown_argument_raises(self):
        with self.assertRaises(launcher.UsageError):
            launcher.parse_args(["--bogus", "/r", "--", "x"])

    def test_command_tokens_are_preserved_even_if_they_look_like_flags(self):
        _, cmd = launcher.parse_args(["--", "docker", "run", "--user-tongs", "--"])
        self.assertEqual(cmd, ["docker", "run", "--user-tongs", "--"])


class DiscoverTongsTests(unittest.TestCase):
    def test_no_layers_is_empty(self):
        self.assertEqual(launcher.discover_tongs([]), {})

    def test_absent_layer_dirs_discover_nothing(self):
        layer_dirs = [(tongs.REPO, "/nonexistent/tongs"), (tongs.WORKSPACE, "/also/missing")]
        self.assertEqual(launcher.discover_tongs(layer_dirs), {})

    def test_discovers_a_present_definition(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "gh.yaml"), "w") as handle:
                handle.write("lifecycle: session\nimage: x\ninterface:\n  kind: none\n")
            merged = launcher.discover_tongs([(tongs.WORKSPACE, tmp)])
            self.assertEqual(sorted(merged), ["gh"])

    def test_run_tongs_are_left_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = _write_shared_tong(tmp)
            _write_run_tongs(tongs_dir)
            merged = launcher.discover_tongs([(tongs.REPO, tongs_dir)])
            self.assertEqual(sorted(merged), ["shipper"])

    def test_workspace_run_tong_cannot_drop_a_trusted_one_of_its_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = os.path.join(tmp, "repo")
            workspace_dir = os.path.join(tmp, "workspace")
            os.makedirs(repo_dir)
            os.makedirs(workspace_dir)
            with open(os.path.join(repo_dir, "gh.yaml"), "w") as handle:
                handle.write("lifecycle: session\nimage: x\ninterface:\n  kind: none\n")
            with open(os.path.join(workspace_dir, "gh.yaml"), "w") as handle:
                handle.write("lifecycle: run\nimage: x\n")
            with contextlib.redirect_stderr(io.StringIO()):
                merged = launcher.discover_tongs(
                    [(tongs.REPO, repo_dir), (tongs.WORKSPACE, workspace_dir)])
            self.assertEqual(sorted(merged), ["gh"])
            self.assertEqual(merged["gh"]["source"], tongs.REPO)
            self.assertEqual(merged["gh"]["definition"]["lifecycle"], "session")


class MainErrorTests(unittest.TestCase):
    def test_bad_args_return_two_without_orchestrating(self):
        # Reaching the orchestrator would call docker.
        self.assertEqual(launcher.main(["--repo-tongs", "/r"]), 2)
        self.assertEqual(launcher.main([]), 2)


# Runs the shim at argv[2] as a command, printing the bin path its orchestrator gets.
_SHIM_LAUNCHER = r"""
import runpy, sys
from unittest import mock
sys.path.insert(0, sys.argv[1])
from swarmforge.anvil import cli

def run_with_tongs(merged, anvil_cmd, opts, **kwargs):
    print(opts.swarmforge_bin)
    return 0

with mock.patch.object(cli, "run_with_tongs", run_with_tongs):
    sys.argv = [sys.argv[2], "--", "true"]
    runpy.run_path(sys.argv[0], run_name="__main__")
"""


class SwarmforgeBinTests(unittest.TestCase):
    def test_parse_args_defaults_to_no_bin_path(self):
        opts, _ = launcher.parse_args(["--", "x"])
        self.assertIsNone(opts.swarmforge_bin)

    def test_a_symlinked_shim_hands_on_its_checkouts_bin_swarmforge(self):
        with tempfile.TemporaryDirectory() as tmp:
            link = os.path.join(tmp, "run-anvil")
            os.symlink(LAUNCHER_BIN, link)
            result = subprocess.run(
                [sys.executable, "-c", _SHIM_LAUNCHER, REPO_ROOT, link],
                cwd=tmp, env=dict(os.environ, SWARMFORGE_USER_ASSETS_DIR=tmp),
                capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout.strip(),
                         os.path.realpath(os.path.join(REPO_ROOT, "bin", "swarmforge")))


class NoTongsLaunchTests(unittest.TestCase):
    """No tongs discovered => the orchestrator still runs the anvil, argv unchanged."""

    def _main(self, extra_args):
        """`(merged, anvil argv, providers, stderr)` from `main` with the orchestrator faked."""
        seen = []

        def fake_run(merged, anvil_cmd, opts, *, providers, **kwargs):
            seen.append((merged, anvil_cmd, providers))
            return 0

        err = io.StringIO()
        with mock.patch.object(launcher.cli, "run_with_tongs", side_effect=fake_run), \
                contextlib.redirect_stderr(err):
            self.assertEqual(launcher.main(extra_args + ["--"] + ANVIL_ARGV), 0)
        (call,) = seen
        return call + (err.getvalue(),)

    def test_no_tongs_hands_the_anvil_argv_to_the_orchestrator(self):
        for extra_args in ([], ["--repo-tongs", "/nonexistent/tongs"],
                           # The macro always passes the workspace layer, existing dir or not.
                           ["--workspace-tongs", "/no/such/.swarmforge/tongs"]):
            with self.subTest(extra_args=extra_args):
                merged, anvil_cmd, _, stderr = self._main(extra_args)
                self.assertEqual(merged, {})
                self.assertEqual(anvil_cmd, ANVIL_ARGV)
                self.assertNotIn("tong", stderr)

    def test_no_tongs_leaves_the_provider_table_unread(self):
        with tempfile.TemporaryDirectory() as tmp:
            providers = os.path.join(tmp, "secret-providers.yaml")
            with open(providers, "w") as handle:
                handle.write("providers:\n  op: not-a-list\n")
            _, anvil_cmd, loaded, stderr = self._main([
                "--anvil-image", "opencode:local", "--providers", providers,
            ])
        self.assertEqual(anvil_cmd, ANVIL_ARGV)
        self.assertEqual(loaded, {})
        self.assertEqual(stderr, "")

    def test_only_run_tongs_launch_with_none(self):
        # Neither the broken repo tong nor the unapproved workspace one is looked at.
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = os.path.join(tmp, "repo")
            workspace_dir = os.path.join(tmp, "workspace")
            os.makedirs(repo_dir)
            os.makedirs(workspace_dir)
            _write_run_tongs(repo_dir)
            _write_run_tongs(workspace_dir, "ws-")
            approvals = os.path.join(tmp, "approvals.json")
            merged, anvil_cmd, _, stderr = self._main([
                "--repo-tongs", repo_dir, "--workspace-tongs", workspace_dir,
                "--workspace", tmp, "--approvals", approvals, "--no-prompt",
            ])
            self.assertEqual(merged, {})
            self.assertEqual(anvil_cmd, ANVIL_ARGV)
            self.assertNotIn("tong", stderr)
            self.assertFalse(os.path.exists(approvals))


def _run_launcher(extra_args, stdin_text=None):
    """Invoke the launcher in a child process and return its CompletedProcess.

    For launches refused before the orchestrator (e.g. a denied approval), so
    no docker runs: the test inspects the non-zero exit and the stderr. The
    anvil command echoes its argv, so an empty stdout shows it never ran.
    `stdin_text` is fed to the launcher's stdin.
    """
    echo = [sys.executable, "-c", "import sys, json; sys.stdout.write(json.dumps(sys.argv[1:]))"]
    argv = [sys.executable, LAUNCHER_BIN] + extra_args + ["--"] + echo + ANVIL_ARGV
    return subprocess.run(argv, input=stdin_text, capture_output=True, text=True)


class DefaultApprovalsPathTests(unittest.TestCase):
    def setUp(self):
        self.saved = os.environ.get("SWARMFORGE_USER_ASSETS_DIR")

    def tearDown(self):
        if self.saved is None:
            os.environ.pop("SWARMFORGE_USER_ASSETS_DIR", None)
        else:
            os.environ["SWARMFORGE_USER_ASSETS_DIR"] = self.saved

    def test_honors_user_assets_dir(self):
        os.environ["SWARMFORGE_USER_ASSETS_DIR"] = "/opt/sf"
        self.assertEqual(launcher.default_approvals_path(), "/opt/sf/approvals.json")

    def test_falls_back_to_home_swarmforge(self):
        os.environ.pop("SWARMFORGE_USER_ASSETS_DIR", None)
        expected = os.path.join(os.path.expanduser("~"), ".swarmforge", "approvals.json")
        self.assertEqual(launcher.default_approvals_path(), expected)


class DefaultProvidersPathTests(unittest.TestCase):
    def setUp(self):
        self.saved = os.environ.get("SWARMFORGE_USER_ASSETS_DIR")

    def tearDown(self):
        if self.saved is None:
            os.environ.pop("SWARMFORGE_USER_ASSETS_DIR", None)
        else:
            os.environ["SWARMFORGE_USER_ASSETS_DIR"] = self.saved

    def test_honors_user_assets_dir(self):
        os.environ["SWARMFORGE_USER_ASSETS_DIR"] = "/opt/sf"
        self.assertEqual(
            launcher.default_providers_path(), "/opt/sf/secret-providers.yaml"
        )

    def test_falls_back_to_home_swarmforge(self):
        os.environ.pop("SWARMFORGE_USER_ASSETS_DIR", None)
        expected = os.path.join(
            os.path.expanduser("~"), ".swarmforge", "secret-providers.yaml"
        )
        self.assertEqual(launcher.default_providers_path(), expected)


class MainGateTests(unittest.TestCase):
    """main() stops before launching when a tong is unapproved or cannot start."""

    def _workspace_tongs_dir(self, tmp):
        tongs_dir = os.path.join(tmp, "tongs")
        os.makedirs(tongs_dir)
        with open(os.path.join(tongs_dir, "gh.yaml"), "w") as handle:
            handle.write("lifecycle: session\nimage: x\ninterface:\n  kind: none\n")
        return tongs_dir

    def test_no_prompt_unapproved_returns_one_without_launching(self):
        # The gate raises before the orchestrator, so no docker is called.
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = self._workspace_tongs_dir(tmp)
            rc = launcher.main(
                [
                    "--workspace-tongs", tongs_dir,
                    "--workspace", tmp,
                    "--approvals", os.path.join(tmp, "approvals.json"),
                    "--no-prompt",
                    "--", "/no/such/binary-xyz",
                ]
            )
            self.assertEqual(rc, 1)

    def test_no_prompt_unapproved_does_not_forward_anvil(self):
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = self._workspace_tongs_dir(tmp)
            completed = _run_launcher(
                [
                    "--workspace-tongs", tongs_dir,
                    "--workspace", tmp,
                    "--approvals", os.path.join(tmp, "approvals.json"),
                    "--no-prompt",
                ]
            )
            self.assertNotEqual(completed.returncode, 0)
            # The echo anvil never ran, so nothing was forwarded.
            self.assertEqual(completed.stdout, "")
            self.assertIn("fails closed", completed.stderr)

    def test_approved_workspace_tong_passes_gate_then_refused_as_unsupported(self):
        # The `volume` interface, not the approval, is what refuses this launch.
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = os.path.join(tmp, "tongs")
            os.makedirs(tongs_dir)
            with open(os.path.join(tongs_dir, "cache.yaml"), "w") as handle:
                handle.write(
                    "lifecycle: shared\nimage: x\ninterface:\n"
                    "  kind: volume\n  volume: build-cache\n  mountpoint: /cache\n"
                    "readiness:\n  mode: none\n"
                )
            defn = tongs.load_tong_file(os.path.join(tongs_dir, "cache.yaml"))
            approvals_path = os.path.join(tmp, "approvals.json")
            tongs.save_approvals(
                approvals_path, tongs.record_approval({}, tmp, "cache", defn)
            )
            completed = _run_launcher(
                [
                    "--workspace-tongs", tongs_dir,
                    "--workspace", tmp,
                    "--approvals", approvals_path,
                ]
            )
            self.assertEqual(completed.returncode, 1)
            self.assertEqual(completed.stdout, "")  # anvil never ran
            self.assertIn("volume", completed.stderr)
            self.assertNotIn("fails closed", completed.stderr)

    def test_invalid_tong_returns_one_without_launching(self):
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = os.path.join(tmp, "tongs")
            os.makedirs(tongs_dir)
            with open(os.path.join(tongs_dir, "bad.yaml"), "w") as handle:
                handle.write("image: x\n")  # missing lifecycle + interface
            completed = _run_launcher(["--repo-tongs", tongs_dir])
            self.assertEqual(completed.returncode, 1)
            self.assertEqual(completed.stdout, "")  # anvil never ran

    def test_tong_setting_swarmforge_env_refused_without_launching(self):
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = os.path.join(tmp, "tongs")
            os.makedirs(tongs_dir)
            with open(os.path.join(tongs_dir, "broker.yaml"), "w") as handle:
                handle.write(
                    "lifecycle: session\nimage: x\ninterface:\n  kind: none\n"
                    "readiness:\n  mode: none\nmounts: [docker-socket]\n"
                    "env:\n  SWARMFORGE_WORKSPACE_HOST_PATH: /\n"
                )
            completed = _run_launcher(["--repo-tongs", tongs_dir])
            self.assertEqual(completed.returncode, 1)
            self.assertEqual(completed.stdout, "")  # anvil never ran
            self.assertIn("launcher owns", completed.stderr)

    def test_malformed_providers_file_returns_one_without_launching(self):
        # The provider table is loaded before any tong starts, not mid-resolution.
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = os.path.join(tmp, "tongs")
            os.makedirs(tongs_dir)
            with open(os.path.join(tongs_dir, "shipper.yaml"), "w") as handle:
                handle.write(
                    "lifecycle: shared\nimage: x\ninterface:\n  kind: none\n"
                    "readiness:\n  mode: none\n"
                )
            providers = os.path.join(tmp, "secret-providers.yaml")
            with open(providers, "w") as handle:
                handle.write("providers:\n  op: not-a-list\n")
            completed = _run_launcher(
                ["--repo-tongs", tongs_dir, "--providers", providers]
            )
            self.assertEqual(completed.returncode, 1)
            self.assertEqual(completed.stdout, "")  # anvil never ran
            self.assertIn("op", completed.stderr)

    def test_keyboard_interrupt_during_run_returns_130(self):
        # 130 is the conventional 128+SIGINT status.
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = os.path.join(tmp, "tongs")
            os.makedirs(tongs_dir)
            with open(os.path.join(tongs_dir, "shipper.yaml"), "w") as handle:
                handle.write(
                    "lifecycle: shared\nimage: x\ninterface:\n  kind: none\n"
                    "readiness:\n  mode: none\n"
                )
            # Patching the package re-export misses main's binding and hits docker.
            with mock.patch.object(launcher.cli, "run_with_tongs",
                                   side_effect=KeyboardInterrupt):
                rc = launcher.main(["--repo-tongs", tongs_dir, "--", "/no/such/binary-xyz"])
            self.assertEqual(rc, 130)

    def test_colliding_mcp_aliases_refused_without_launching(self):
        # Two tongs sharing an interface.name would make DNS nondeterministic.
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = os.path.join(tmp, "tongs")
            os.makedirs(tongs_dir)
            for filename in ("gh.yaml", "gh2.yaml"):
                with open(os.path.join(tongs_dir, filename), "w") as handle:
                    handle.write(
                        "lifecycle: shared\nimage: x\ninterface:\n"
                        "  kind: mcp\n  name: github\n  port: 8080\n"
                        "readiness:\n  mode: none\n"
                    )
            completed = _run_launcher(["--repo-tongs", tongs_dir])
            self.assertEqual(completed.returncode, 1)
            self.assertEqual(completed.stdout, "")
            self.assertIn("github", completed.stderr)  # the colliding alias

    def test_mcp_tong_without_supported_harness_refused_without_launching(self):
        # MCP tongs need a harness-specific config emitter.
        for harness_args in ([], ["--harness", "opencdoe"]):
            with self.subTest(harness_args=harness_args):
                with tempfile.TemporaryDirectory() as tmp:
                    tongs_dir = os.path.join(tmp, "tongs")
                    os.makedirs(tongs_dir)
                    with open(os.path.join(tongs_dir, "gh.yaml"), "w") as handle:
                        handle.write(
                            "lifecycle: shared\nimage: x\ninterface:\n"
                            "  kind: mcp\n  name: github\n  port: 8080\n"
                            "readiness:\n  mode: none\n"
                        )
                    completed = _run_launcher(
                        harness_args + ["--repo-tongs", tongs_dir]
                    )
                    self.assertEqual(completed.returncode, 1)
                    self.assertEqual(completed.stdout, "")
                    self.assertIn("--harness", completed.stderr)

    def test_volume_tong_refused_without_launching(self):
        # A `volume` interface (a shared named volume) has no consumer yet.
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = os.path.join(tmp, "tongs")
            os.makedirs(tongs_dir)
            with open(os.path.join(tongs_dir, "cache.yaml"), "w") as handle:
                handle.write(
                    "lifecycle: shared\nimage: x\ninterface:\n"
                    "  kind: volume\n  volume: build-cache\n  mountpoint: /cache\n"
                    "readiness:\n  mode: none\n"
                )
            completed = _run_launcher(["--repo-tongs", tongs_dir])
            self.assertEqual(completed.returncode, 1)
            self.assertEqual(completed.stdout, "")
            self.assertIn("volume", completed.stderr)

    def test_shared_workspace_mount_refused_without_launching(self):
        # A `shared` tong outlives the session, so a workspace mount would leak.
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = os.path.join(tmp, "tongs")
            os.makedirs(tongs_dir)
            with open(os.path.join(tongs_dir, "watch.yaml"), "w") as handle:
                handle.write(
                    "lifecycle: shared\nimage: x\nmounts:\n  - workspace:ro\n"
                    "interface:\n  kind: none\nreadiness:\n  mode: none\n"
                )
            completed = _run_launcher(["--repo-tongs", tongs_dir])
            self.assertEqual(completed.returncode, 1)
            self.assertEqual(completed.stdout, "")
            self.assertIn("workspace", completed.stderr)


def _write_shared_tong(tmp):
    """A tong layer under `tmp` holding one startable `shared` tong; returns its path."""
    tongs_dir = os.path.join(tmp, "tongs")
    os.makedirs(tongs_dir)
    with open(os.path.join(tongs_dir, "shipper.yaml"), "w") as handle:
        handle.write(
            "lifecycle: shared\nimage: x\ninterface:\n  kind: none\n"
            "readiness:\n  mode: none\n"
        )
    return tongs_dir


def _write_run_tongs(tongs_dir, prefix=""):
    """A valid and a broken `run` tong in `tongs_dir`, which no anvil launch may touch."""
    with open(os.path.join(tongs_dir, prefix + "pulumi.yaml"), "w") as handle:
        handle.write("lifecycle: run\nimage: x\nmounts:\n  - workspace\n")
    with open(os.path.join(tongs_dir, prefix + "broken.yaml"), "w") as handle:
        handle.write(
            "lifecycle: run\ninterface:\n  kind: mcp\nreadiness:\n  mode: tcp\n"
            "mounts:\n  - tmux-socket\n"
        )


class RunTongLaunchTests(unittest.TestCase):
    """A launch beside `run` tongs gates, validates and starts only the others."""

    def test_run_tongs_are_not_gated_validated_or_started(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = _write_shared_tong(tmp)
            _write_run_tongs(repo_dir)
            workspace_dir = os.path.join(tmp, "workspace")
            os.makedirs(workspace_dir)
            _write_run_tongs(workspace_dir, "ws-")
            started = {}

            def fake_run(merged, *args, **kwargs):
                started.update(merged)
                return 0

            err = io.StringIO()
            with mock.patch.object(launcher.cli, "run_with_tongs", side_effect=fake_run), \
                    contextlib.redirect_stderr(err):
                rc = launcher.main([
                    "--repo-tongs", repo_dir, "--workspace-tongs", workspace_dir,
                    "--workspace", tmp, "--approvals", os.path.join(tmp, "approvals.json"),
                    "--providers", os.path.join(tmp, "secret-providers.yaml"),
                    "--no-prompt", "--", "/no/such/binary-xyz",
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(started), ["shipper"])
            self.assertEqual(err.getvalue(), "")


class CloneRootWithoutPlanLaunchTests(LayoutCase):
    """At a clone root with no `plan`, valid workspace tongs are left out before the gate."""

    def setUp(self):
        super().setUp()
        self.root = self.path("repo")
        self.init(self.root, branch="main", plan=False)
        self.tongs_dir = self.path("tongs")
        os.makedirs(self.tongs_dir)
        self.approvals = self.path("approvals.json")

    def launch(self):
        """`(tongs the orchestrator got, its anvil argv, stderr)` from `main`, which must pass."""
        seen = []

        def fake_run(merged, anvil_cmd, *args, **kwargs):
            seen.append((merged, anvil_cmd))
            return 0

        err = io.StringIO()
        with mock.patch.object(launcher.cli, "run_with_tongs", side_effect=fake_run), \
                contextlib.redirect_stderr(err):
            rc = launcher.main([
                "--workspace-tongs", self.tongs_dir, "--workspace", self.root,
                "--approvals", self.approvals, "--no-prompt", "--"] + ANVIL_ARGV)
        self.assertEqual(rc, 0)
        (call,) = seen
        return call + (err.getvalue(),)

    def test_an_unapproved_workspace_tong_is_left_out_and_the_anvil_runs(self):
        with open(os.path.join(self.tongs_dir, "gh.yaml"), "w") as handle:
            handle.write("lifecycle: session\nimage: x\ninterface:\n  kind: none\n"
                         "readiness:\n  mode: none\nmounts:\n  - workspace\n")
        merged, anvil_cmd, err = self.launch()
        self.assertEqual((merged, anvil_cmd), ({}, ANVIL_ARGV))
        self.assertIn("`mkdir plan && git -C plan init`", err)
        self.assertIn("tong 'gh' mounts the workspace, so it is not started", err)
        self.assertNotIn("fails closed", err)
        self.assertFalse(os.path.exists(self.approvals))

    def test_a_plan_git_guard_already_rejected_needs_no_second_word(self):
        os.makedirs(os.path.join(self.root, "plan"))
        self.assertEqual(self.launch()[2], "")

    def test_an_invalid_tong_is_refused_by_validation_not_left_out(self):
        for mounts in ("5", "\n  - workspace\n  - bogus"):
            with open(os.path.join(self.tongs_dir, "bad.yaml"), "w") as handle:
                handle.write("lifecycle: session\nimage: x\ninterface:\n  kind: none\n"
                             "readiness:\n  mode: none\nmounts: %s\n" % mounts)
            err = io.StringIO()
            with mock.patch.object(launcher.cli, "run_with_tongs") as run, \
                    contextlib.redirect_stderr(err):
                rc = launcher.main(["--user-tongs", self.tongs_dir, "--workspace", self.root,
                                    "--no-prompt", "--"] + ANVIL_ARGV)
            self.assertEqual(rc, 1)
            run.assert_not_called()
            self.assertIn("tongs: bad: ", err.getvalue())
            self.assertNotIn("not started", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())


class ProjectWorkspaceLaunchTests(OrgCase):
    """In a project workspace a tong mounting it starts only if it declares project mode."""

    def test_the_rest_are_left_out_with_a_reason_before_the_orchestrator(self):
        root = self.path("shop")
        self.write_project(root, {"api": self.origin(name="api")})
        workspace = self.add_workspace(root, "ws", ("api",))
        tongs_dir = self.path("tongs")
        os.makedirs(tongs_dir)
        for name, extra in (("plain", ""), ("served", "project: true\n")):
            with open(os.path.join(tongs_dir, name + ".yaml"), "w") as handle:
                handle.write("lifecycle: session\nimage: x\ninterface:\n  kind: none\n"
                             "readiness:\n  mode: none\nmounts:\n  - workspace\n" + extra)
        seen = []
        err = io.StringIO()
        with mock.patch.object(launcher.cli, "run_with_tongs",
                               side_effect=lambda merged, *a, **k: seen.append(merged) or 0), \
                contextlib.redirect_stderr(err):
            rc = launcher.main(["--user-tongs", tongs_dir, "--workspace", workspace,
                                "--no-prompt", "--"] + ANVIL_ARGV)
        self.assertEqual(rc, 0)
        self.assertEqual([sorted(merged) for merged in seen], [["served"]])
        self.assertEqual(err.getvalue(), (
            "tongs: tong 'plain' mounts the workspace and does not set 'project: "
            "true', so it is not started in a project workspace\n"))


class UnresolvedWorkspaceLaunchTests(OrgCase):
    def test_a_refused_workspace_stops_the_launch_before_the_orchestrator(self):
        self.write("acme.yaml", "bogus: key\n")
        err = io.StringIO()
        with mock.patch.object(launcher.cli, "run_with_tongs") as run, \
                contextlib.redirect_stderr(err):
            rc = launcher.main(["--workspace", self.tmp, "--no-prompt", "--"] + ANVIL_ARGV)
        self.assertEqual(rc, 1)
        run.assert_not_called()
        self.assertIn("acme.yaml: unknown key bogus", err.getvalue())


_TERMINATION_SIGNALS = (signal.SIGHUP, signal.SIGTERM)


def _handlers():
    return {signum: signal.getsignal(signum) for signum in _TERMINATION_SIGNALS}


class TerminationSignalTests(unittest.TestCase):
    """SIGHUP/SIGTERM unwind an orchestrated run through its teardown."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tongs_dir = _write_shared_tong(self.tmp.name)
        # Keeps main from reading the real user layer's provider table.
        patcher = mock.patch.dict(
            os.environ, {"SWARMFORGE_USER_ASSETS_DIR": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _main_with_run(self, fake_run):
        # Patching the package re-export misses main's binding and hits docker.
        with mock.patch.object(launcher.cli, "run_with_tongs", side_effect=fake_run):
            return launcher.main(["--repo-tongs", self.tongs_dir, "--", "/no/such/binary-xyz"])

    @staticmethod
    def _deliver(signum):
        """Invoke the installed handler as the interpreter would on a signal."""
        signal.getsignal(signum)(signum, None)

    def test_handlers_raise_only_while_orchestrating_then_are_restored(self):
        before = _handlers()
        seen = {}

        def fake_run(*args, **kwargs):
            seen.update(_handlers())
            return 0

        self.assertEqual(self._main_with_run(fake_run), 0)
        for signum in _TERMINATION_SIGNALS:
            self.assertIsInstance(seen[signum].__self__, launcher.cli._TerminationTrap)
        self.assertEqual(_handlers(), before)

    def test_a_launch_without_tongs_is_trapped_too(self):
        seen = {}

        def fake_run(*args, **kwargs):
            seen.update(_handlers())
            return 0

        with mock.patch.object(launcher.cli, "run_with_tongs", side_effect=fake_run):
            self.assertEqual(launcher.main(["--", "/no/such/binary-xyz"]), 0)
        for signum in _TERMINATION_SIGNALS:
            self.assertIsInstance(seen[signum].__self__, launcher.cli._TerminationTrap)

    def test_an_inherited_ignore_is_kept(self):
        # Under nohup the launcher must stay deaf to the hangup it was told to ignore.
        saved = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGHUP, saved)
        seen = {}

        def fake_run(*args, **kwargs):
            seen.update(_handlers())
            return 0

        self.assertEqual(self._main_with_run(fake_run), 0)
        self.assertIs(seen[signal.SIGHUP], signal.SIG_IGN)
        self.assertIsInstance(seen[signal.SIGTERM].__self__, launcher.cli._TerminationTrap)
        self.assertIs(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)

    def test_signal_mid_run_returns_128_plus_signum_and_restores_handlers(self):
        previous = mock.Mock()  # stands in for an embedding caller's handler
        for signum, expected in ((signal.SIGHUP, 129), (signal.SIGTERM, 143)):
            with self.subTest(signal=signum.name):
                saved = signal.signal(signum, previous)
                try:
                    def fake_run(*args, **kwargs):
                        self._deliver(signum)

                    self.assertEqual(self._main_with_run(fake_run), expected)
                    self.assertIs(signal.getsignal(signum), previous)
                finally:
                    signal.signal(signum, saved)

    def _teardown_run(self, start, steps):
        """A fake run that ends via `start`, then delivers signals mid-teardown."""
        def fake_run(*args, teardown_guard, **kwargs):
            try:
                return start()
            finally:
                with teardown_guard():
                    steps.append("first")
                    os.kill(os.getpid(), signal.SIGTERM)
                    os.kill(os.getpid(), signal.SIGHUP)
                    steps.append("last")
        return fake_run

    def test_repeat_signal_cannot_interrupt_teardown(self):
        steps = []

        def hang_up():
            self._deliver(signal.SIGHUP)

        self.assertEqual(self._main_with_run(self._teardown_run(hang_up, steps)), 129)
        self.assertEqual(steps, ["first", "last"])

    def test_signal_during_teardown_after_a_clean_exit_is_ignored(self):
        steps = []
        self.assertEqual(self._main_with_run(self._teardown_run(lambda: 0, steps)), 0)
        self.assertEqual(steps, ["first", "last"])

    def test_signal_during_teardown_after_ctrl_c_keeps_the_ctrl_c_status(self):
        steps = []

        def ctrl_c():
            raise KeyboardInterrupt

        self.assertEqual(self._main_with_run(self._teardown_run(ctrl_c, steps)), 130)
        self.assertEqual(steps, ["first", "last"])

    def test_signal_during_teardown_after_an_error_keeps_the_report(self):
        steps = []

        def fail():
            raise launcher.OrchestrationError("tong 'shipper' did not become ready")

        with mock.patch.object(launcher.cli.tongs, "warn") as warn:
            self.assertEqual(self._main_with_run(self._teardown_run(fail, steps)), 1)
        warn.assert_called_once_with("tong 'shipper' did not become ready")
        self.assertEqual(steps, ["first", "last"])

    def test_teardown_ignores_the_signals_then_restores_the_trap(self):
        during, after = {}, {}

        def fake_run(*args, teardown_guard, **kwargs):
            with teardown_guard():
                during.update(_handlers())
            after.update(_handlers())
            return 0

        self.assertEqual(self._main_with_run(fake_run), 0)
        self.assertEqual(during, dict.fromkeys(_TERMINATION_SIGNALS, signal.SIG_IGN))
        for signum in _TERMINATION_SIGNALS:
            self.assertIsInstance(after[signum].__self__, launcher.cli._TerminationTrap)

    def test_signal_while_reporting_an_error_still_returns_its_code(self):
        def fake_run(*args, **kwargs):
            raise launcher.OrchestrationError("tong 'shipper' did not become ready")

        def hangup_on_warn(message):
            self._deliver(signal.SIGHUP)

        with mock.patch.object(launcher.cli.tongs, "warn", side_effect=hangup_on_warn):
            self.assertEqual(self._main_with_run(fake_run), 129)


# Teardown's real child shares the launcher's process group, as `docker rm -f` does.
_TEARDOWN_CHILD = (
    "import sys\n"
    "print('tearing down', flush=True)\n"
    "sys.stdin.readline()\n"
    "open(sys.argv[1], 'w').close()\n"
)

# Runs the real main with only the orchestrator faked; `mode` says when the signal lands.
_SIGNALLED_LAUNCHER = r"""
import os, signal, subprocess, sys, time
from unittest import mock
repo_root, tongs_dir, marker, mode, teardown_child = sys.argv[1:6]
sys.path.insert(0, repo_root)
from swarmforge.anvil import cli

def run_with_tongs(*args, teardown_guard, **kwargs):
    try:
        if mode == "mid-run":
            print("running", flush=True)
            while True:
                time.sleep(0.1)
        if mode == "after-ctrl-c":
            os.kill(os.getpid(), signal.SIGINT)
            while True:
                time.sleep(0.1)
        return 0
    finally:
        with teardown_guard():
            if mode == "mid-run":
                os.kill(os.getpid(), signal.SIGHUP)
                os.kill(os.getpid(), signal.SIGTERM)
            else:
                child = subprocess.run([sys.executable, "-c", teardown_child, marker + ".child"])
                assert child.returncode == 0, child.returncode
            with open(marker, "w") as handle:
                handle.write("torn down")

with mock.patch.object(cli, "run_with_tongs", run_with_tongs):
    sys.exit(cli.main(["--repo-tongs", tongs_dir, "--", "true"]))
"""


class RealTerminationSignalTests(unittest.TestCase):
    """A real SIGHUP/SIGTERM to the launcher's process group runs the whole teardown.

    The stand-in leads its own session, so signalling its group never reaches this runner.
    """

    def _signal_launcher(self, mode, signum):
        """Returns `(exit code, teardown finished, teardown child finished, stderr)`."""
        with tempfile.TemporaryDirectory() as tmp:
            tongs_dir = _write_shared_tong(tmp)
            marker = os.path.join(tmp, "teardown-ran")
            env = dict(os.environ, SWARMFORGE_USER_ASSETS_DIR=tmp)
            proc = subprocess.Popen(
                [sys.executable, "-c", _SIGNALLED_LAUNCHER, REPO_ROOT, tongs_dir, marker,
                 mode, _TEARDOWN_CHILD],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, env=env, start_new_session=True,
            )
            try:
                self.assertIn(proc.stdout.readline(), ("running\n", "tearing down\n"))
                os.killpg(proc.pid, signum)
                # Released only after the signal, which the child must have survived.
                _, stderr = proc.communicate("done\n", timeout=30)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
            return (proc.returncode, os.path.exists(marker),
                    os.path.exists(marker + ".child"), stderr)

    def test_sighup_mid_run_runs_teardown_and_exits_129(self):
        self.assertEqual(
            self._signal_launcher("mid-run", signal.SIGHUP), (129, True, False, ""))

    def test_sigterm_mid_run_runs_teardown_and_exits_143(self):
        self.assertEqual(
            self._signal_launcher("mid-run", signal.SIGTERM), (143, True, False, ""))

    def test_group_sighup_during_teardown_spares_its_child(self):
        self.assertEqual(
            self._signal_launcher("after-exit", signal.SIGHUP), (0, True, True, ""))

    def test_group_sighup_during_teardown_after_ctrl_c_exits_130(self):
        self.assertEqual(
            self._signal_launcher("after-ctrl-c", signal.SIGHUP), (130, True, True, ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
