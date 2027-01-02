#!/usr/bin/env python3
"""Unit tests for swarmforge.anvil.orchestrate. Run: python3 tests/test_anvil_orchestrate.py"""

import contextlib
import io
import json
import os
import shutil
import signal
import socket
import stat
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
from swarmforge.harness.spec import OPENING_MESSAGE_FILE_ENV, WORKSPACE_REPOS_ENV

from anvil_fixtures import ANVIL_ARGV, _merged
from org_fixtures import OrgCase


class UnsupportedTongReasonsTests(unittest.TestCase):
    """The single chokepoint that refuses tongs the launcher cannot start yet."""

    def _reasons(self, defn):
        return launcher.unsupported_tong_reasons(_merged("t", defn, source=tongs.REPO))

    def test_startable_port_tong_has_no_reasons(self):
        self.assertEqual(
            self._reasons({
                "lifecycle": "shared", "image": "x",
                "interface": {"kind": "port", "port": 5432}, "readiness": {"mode": "none"},
            }),
            [],
        )

    def test_startable_none_tong_has_no_reasons(self):
        self.assertEqual(self._reasons(SHARED_NONE), [])

    def test_startable_session_tong_has_no_reasons(self):
        self.assertEqual(
            self._reasons({
                "lifecycle": "session", "image": "x",
                "interface": {"kind": "port", "port": 5432}, "readiness": {"mode": "none"},
            }),
            [],
        )

    def test_volume_interface_is_refused(self):
        # A shared named volume has no anvil-side consumer.
        self.assertTrue(self._reasons(
            {"lifecycle": "shared", "image": "x",
             "interface": {"kind": "volume", "volume": "v", "mountpoint": "/m"},
             "readiness": {"mode": "none"}}))

    def test_mcp_tong_startable_on_either_lifecycle(self):
        self.assertEqual(self._reasons(
            {"lifecycle": "shared", "image": "x",
             "interface": {"kind": "mcp", "name": "g", "port": 8080},
             "readiness": {"mode": "none"}}), [])
        self.assertEqual(self._reasons(
            {"lifecycle": "session", "image": "x",
             "interface": {"kind": "mcp", "name": "g", "port": 8080},
             "readiness": {"mode": "none"}}), [])

    def test_secret_tong_startable_on_either_lifecycle(self):
        self.assertEqual(self._reasons(
            {"lifecycle": "shared", "image": "x", "env": {"T": "${secret:op:r}"},
             "interface": {"kind": "none"}, "readiness": {"mode": "none"}}), [])
        self.assertEqual(self._reasons(
            {"lifecycle": "session", "image": "x", "env": {"T": "${secret:op:r}"},
             "interface": {"kind": "port", "port": 5432}, "readiness": {"mode": "none"}}), [])

    def test_workspace_shared_tong_with_a_volume_refused(self):
        # Its container is shared by every checkout while its volume belongs to one.
        defn = {
            "lifecycle": "shared", "image": "x", "mounts": ["volume:v:/data"],
            "interface": {"kind": "none"}, "readiness": {"mode": "none"},
        }
        reasons = launcher.unsupported_tong_reasons(_merged("t", defn))
        self.assertTrue(
            any("workspace 'shared' tong that mounts a volume" in r for r in reasons), reasons
        )

    def test_volume_allowed_where_container_and_volume_scope_agree(self):
        shared = {
            "lifecycle": "shared", "image": "x", "mounts": ["volume:v:/data"],
            "interface": {"kind": "none"}, "readiness": {"mode": "none"},
        }
        for source in (tongs.USER, tongs.ORG, tongs.REPO):
            self.assertEqual(
                launcher.unsupported_tong_reasons(_merged("t", shared, source=source)),
                [], source,
            )
        session = dict(shared, lifecycle="session")
        self.assertEqual(launcher.unsupported_tong_reasons(_merged("t", session)), [])

    def test_session_tmux_socket_mount_startable(self):
        self.assertEqual(
            self._reasons({
                "lifecycle": "session", "image": "x", "mounts": ["tmux-socket"],
                "interface": {"kind": "none"}, "readiness": {"mode": "none"},
            }),
            [],
        )

    def test_workspace_refusal_is_shared_scoped(self):
        # A `session` tong is torn down with the anvil, so it cannot leak.
        self.assertEqual(
            self._reasons({
                "lifecycle": "session", "image": "x", "mounts": ["workspace:ro"],
                "interface": {"kind": "none"}, "readiness": {"mode": "none"},
            }),
            [],
        )


class FakeDocker:
    """In-process stand-in for DockerCLI that records calls and returns canned
    results, so orchestration is tested without a docker daemon."""

    def __init__(self, states=None, ready=True, anvil_rc=0,
                 image_config=(["app"], []), probe_error="refused", networks=None,
                 security_options=()):
        self.calls = []
        self._security_options = frozenset(security_options)
        self._states = states or {}
        self._ready = ready
        self._probe_error = probe_error
        self._networks = networks or {}
        self._anvil_rc = anvil_rc
        self._image_config = image_config
        self.run_argvs = []
        self.inspected_images = []
        self.anvil_argv = None
        self.anvil_extra_networks = None
        self.wait_error = None
        self.statuses = {}
        self.network_labels = {}
        self.existing_networks = set()
        # What the sweep's queries answer, never recorded in `calls`.
        self.labelled_tongs = {}
        self.labelled_networks = {}
        self.attached = {}

    def session_tongs(self, handle):
        return self.labelled_tongs.get(handle, [])

    def session_networks(self, handle):
        return self.labelled_networks.get(handle, [])

    def network_containers(self, network):
        return self.attached.get(network, [])

    def rm_force(self, container):
        self.calls.append(("rm_force", container))

    def run_detached(self, argv):
        self.run_argvs.append(argv)
        container = argv[argv.index("--name") + 1] if "--name" in argv else None
        self.calls.append(("run_detached", container))

    def create(self, argv):
        self.run_argvs.append(argv)
        self.calls.append(("create", argv[argv.index("--name") + 1]))

    def start_attached(self, container, on_start=None):
        self.calls.append(("start_attached", container))
        if on_start is not None:
            on_start(lambda: True)
        self.calls.append(("wait", container))
        if self.wait_error is not None:
            raise self.wait_error
        return self._anvil_rc

    def security_options(self):
        self.calls.append(("security_options",))
        return self._security_options

    def exec_stdin(self, container, command, payload, timeout=None):
        self.calls.append(("exec_stdin", container))
        return 0, ""

    def container_status(self, container):
        """The next of `statuses[container]`, the last one repeating; `running` by default."""
        statuses = self.statuses.get(container, ["running"])
        self.calls.append(("container_status", container))
        return statuses.pop(0) if len(statuses) > 1 else statuses[0]

    def image_exec_config(self, image):
        self.inspected_images.append(image)
        return self._image_config

    def ensure_network(self, name):
        self.calls.append(("ensure_network", name))

    def create_network(self, name, label_flags=()):
        self.calls.append(("create_network", name))
        self.network_labels[name] = list(label_flags)
        return name not in self.existing_networks

    def network_connect(self, network, container, aliases=()):
        self.calls.append(("network_connect", network, container, tuple(aliases)))

    def network_disconnect(self, network, container):
        self.calls.append(("network_disconnect", network, container))

    def network_rm(self, network):
        self.calls.append(("network_rm", network))

    def run_foreground_multi(self, argv, extra_networks, container, on_created=None):
        self.anvil_argv = argv
        self.anvil_extra_networks = list(extra_networks)
        self.calls.append(("run_foreground_multi", argv, tuple(extra_networks), container))
        if on_created is not None:
            on_created()
        return self._anvil_rc

    def inspect_state(self, container):
        return self._states.get(container)

    def health_status(self, container):
        return "healthy" if self._ready else "starting"

    def exec_ok(self, container, command):
        return self._ready

    def tcp_probe(self, network, host, port, image):
        self.calls.append(("tcp_probe", network, host, port, image))
        return self._ready

    def tcp_probe_error(self, network, host, port, image):
        return None if self._ready else self._probe_error

    def network_aliases(self, container):
        return self._networks.get(container)


class FakeChannels:
    """A `make_channel` stand-in that records secret deliveries without docker.

    Records the container each channel is opened for and every payload delivered,
    so a test can assert what reached the tong (and that the secret never went
    through `-e`/argv) without invoking docker exec. `deliver_error`, if set, is
    raised from `deliver` to exercise the failure path.
    """

    def __init__(self, deliver_error=None):
        self.containers = []
        self.payloads = []
        self._deliver_error = deliver_error

    def __call__(self, docker, container):
        self.containers.append(container)
        return self

    def deliver(self, payload):
        self.payloads.append(payload)
        if self._deliver_error is not None:
            raise self._deliver_error


LAUNCH = "0a1b2c3d"


def _opts(workspace=None, anvil_image="anvil:img", harness="opencode",
          tmux=None, tmux_pane=None, swarmforge_bin=None):
    return launcher.LauncherOptions(
        layer_dirs=[], workspace=workspace, approvals=None, providers=None,
        harness=harness, anvil_image=anvil_image, no_prompt=False,
        tmux=tmux, tmux_pane=tmux_pane, swarmforge_bin=swarmforge_bin,
        launch_id=LAUNCH,
    )


# A counter clock, so readiness loops never sleep on the wall clock.
class _Clock:
    def __init__(self, step=1.0):
        self.t = 0.0
        self.step = step

    def __call__(self):
        self.t += self.step
        return self.t


SHARED_NET = tongs.shared_network_name()

SESSION_NET = tongs.session_network_name("claude-myproject", LAUNCH)

SESSION_LABELS = tongs.session_label_flags("claude-myproject", LAUNCH)

SHARED_OLLAMA = {
    "lifecycle": "shared",
    "image": "ollama/ollama",
    "interface": {"kind": "port", "port": 11434},
    "readiness": {"mode": "tcp"},
}

SHARED_NONE = {
    "lifecycle": "shared",
    "image": "log-shipper",
    "interface": {"kind": "none"},
    "readiness": {"mode": "none"},
}

SHARED_MCP = {
    "lifecycle": "shared",
    "image": "github-tong",
    "interface": {"kind": "mcp", "name": "github", "port": 8080},
    "readiness": {"mode": "none"},
}

# Two orgs ship this same file with different credentials.
ORG_ASANA = {
    "lifecycle": "shared",
    "image": "asana-mcp:latest",
    "interface": {"kind": "mcp", "name": "asana-mcp", "port": 3000},
    "readiness": {"mode": "none"},
}

SESSION_PORT = {
    "lifecycle": "session",
    "image": "fixture-pg",
    "interface": {"kind": "port", "port": 5432},
    "readiness": {"mode": "none"},
}

# These tests' `$TMUX` names no real socket; the on-disk check has tests of its own.
def _skip_tmux_dir_check(host_dir, socket_path):
    return None


SESSION_TMUX = {
    "lifecycle": "session",
    "image": "spawner",
    "mounts": ["tmux-socket"],
    "interface": {"kind": "none"},
    "readiness": {"mode": "none"},
}

TMUX = "/tmp/tmux-1000/default,4242,3"

# Built on the test interpreter, so no op/pass need be installed; it echoes the {ref}.
ECHO_PROVIDERS = {
    "echo": [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", "{ref}"]
}


def _counting_mint(tmp):
    """A provider that prints two keys and records each run in `tmp`/runs."""
    runs = os.path.join(tmp, "runs")
    script = ("import sys; open(sys.argv[1], 'a').write('x'); "
              "sys.stdout.write('{\"A\": \"a\", \"B\": \"b\"}')")
    return {"mint": [sys.executable, "-c", script, runs, "{ref}"]}, runs


SHARED_SECRET = {
    "lifecycle": "shared",
    "image": "github-tong",
    "env": {"GITHUB_TOKEN": "${secret:echo:s3cr3t}"},
    "interface": {"kind": "none"},
    "readiness": {"mode": "none"},
}


class McpInjectionTests(unittest.TestCase):
    """_mcp_injection writes the generated config and shapes the anvil args."""

    FRAGMENT = {"mcp": {"github": {"type": "remote", "url": "http://github:8080/mcp"}}}

    def test_empty_fragment_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            pre, post = launcher.orchestrate._mcp_injection({}, "opencode", tmp)
            self.assertEqual((pre, post), ([], []))
            self.assertEqual(os.listdir(tmp), [])

    def test_opencode_mounts_and_sets_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            pre, post = launcher.orchestrate._mcp_injection(self.FRAGMENT, "opencode", tmp)
            host_path = os.path.join(tmp, "tong-mcp.json")
            self.assertEqual(post, [])  # OpenCode reads it via the entrypoint
            self.assertEqual(
                pre,
                ["-v", "%s:%s:ro" % (host_path, launcher.MCP_CONFIG_CONTAINER_PATH),
                 "-e", "%s=%s" % (launcher.MCP_FILE_ENV, launcher.MCP_CONFIG_CONTAINER_PATH)],
            )
            with open(host_path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), self.FRAGMENT)

    def test_toml_harnesses_mount_and_set_env(self):
        # Delivered through the entrypoint, so the harness argv stays untouched.
        fragment = {"mcp_servers": {"github": {"url": "http://github:8080/mcp"}}}
        for harness in ("grok", "codex"):
            with tempfile.TemporaryDirectory() as tmp:
                pre, post = launcher.orchestrate._mcp_injection(fragment, harness, tmp)
                host_path = os.path.join(tmp, "tong-mcp.json")
                self.assertEqual(post, [], harness)
                self.assertEqual(
                    pre,
                    ["-v", "%s:%s:ro" % (host_path, launcher.MCP_CONFIG_CONTAINER_PATH),
                     "-e", "%s=%s" % (launcher.MCP_FILE_ENV, launcher.MCP_CONFIG_CONTAINER_PATH)],
                    harness,
                )
                with open(host_path, encoding="utf-8") as handle:
                    self.assertEqual(json.load(handle), fragment)

    def test_claude_mounts_and_appends_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            pre, post = launcher.orchestrate._mcp_injection(self.FRAGMENT, "claude", tmp)
            host_path = os.path.join(tmp, "tong-mcp.json")
            self.assertEqual(
                pre, ["-v", "%s:%s:ro" % (host_path, launcher.MCP_CONFIG_CONTAINER_PATH)]
            )
            self.assertEqual(post, ["--mcp-config", launcher.MCP_CONFIG_CONTAINER_PATH])
            with open(host_path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), self.FRAGMENT)


class RunWithTongsTests(unittest.TestCase):
    def _run(self, docker, merged, anvil=None, workspace=None, harness="opencode"):
        return launcher.run_with_tongs(
            merged, anvil or ANVIL_ARGV, _opts(workspace=workspace, harness=harness),
            docker=docker, sleep=lambda _s: None, monotonic=_Clock(),
        )

    def test_shared_tong_starts_when_absent_and_runs_anvil(self):
        docker = FakeDocker()
        rc = self._run(docker, _merged("ollama", SHARED_OLLAMA, source=tongs.REPO))
        self.assertEqual(rc, 0)
        self.assertEqual(len(docker.run_argvs), 1)
        started = docker.run_argvs[0]
        self.assertIn("swarmforge-shared-ollama", started)
        self.assertEqual(started[started.index("--network") + 1], SHARED_NET)
        self.assertIn("ollama", started)  # network-alias
        # The anvil reaches it on its own network, never on the shared one.
        self.assertIn(
            ("network_connect", SESSION_NET, "swarmforge-shared-ollama", ("ollama",)),
            docker.calls,
        )
        self.assertEqual(
            docker.anvil_argv[docker.anvil_argv.index("--network") + 1], SESSION_NET
        )
        self.assertEqual(docker.anvil_extra_networks, ["user-net"])

    def test_host_user_tongs_run_as_the_launcher_after_one_daemon_check(self):
        merged = dict(_merged("pg", dict(SESSION_PORT, user="host")),
                      **_merged("log", dict(SHARED_NONE, user="host"), source=tongs.REPO))
        docker = FakeDocker()
        with mock.patch.object(os, "getuid", return_value=1234), \
                mock.patch.object(os, "getgid", return_value=99):
            self._run(docker, merged)
        self.assertEqual(docker.calls.count(("security_options",)), 1)
        self.assertEqual(len(docker.run_argvs), 2)
        for argv in docker.run_argvs:
            self.assertEqual(argv[argv.index("--user") + 1], "1234:99")

    def test_shared_tong_reused_when_running_hash_matches_and_on_its_network(self):
        defn = SHARED_OLLAMA
        states = {"swarmforge-shared-ollama": {"running": True, "label": tongs.config_hash(defn)}}
        networks = {"swarmforge-shared-ollama": {SHARED_NET: ["ollama"]}}
        docker = FakeDocker(states=states, networks=networks)
        self._run(docker, _merged("ollama", defn, source=tongs.REPO))
        self.assertEqual(docker.run_argvs, [])
        self.assertNotIn(("rm_force", "swarmforge-shared-ollama"), docker.calls)

    def test_matching_shared_tong_on_another_network_is_recreated_on_its_own(self):
        # The hash covers the definition, not the network it was started on.
        for name, defn, source, scope in (
                ("ollama", SHARED_OLLAMA, tongs.REPO, None),
                ("asana", ORG_ASANA, tongs.ORG, tongs.org_scope_token(self._ACME))):
            with self.subTest(source=source):
                container = tongs.shared_container_name(name, scope=scope)
                states = {container: {"running": True, "label": tongs.config_hash(defn)}}
                networks = {container: {"user-net": [name]}}
                docker = FakeDocker(states=states, networks=networks)
                self._run_org(docker, _merged(name, defn, source=source), self._ACME)
                self.assertIn(("rm_force", container), docker.calls)
                (started,) = docker.run_argvs
                self.assertEqual(started[started.index("--network") + 1],
                                 tongs.shared_network_name(scope))

    def test_unusable_mount_reported_as_a_config_error_naming_the_tong(self):
        defn = dict(SHARED_OLLAMA, mounts=["docker-socket", "docker-socket"])
        docker = FakeDocker()
        with self.assertRaisesRegex(launcher.OrchestrationError, "tong 'ollama'.*overlaps"):
            self._run(docker, _merged("ollama", defn, source=tongs.REPO))
        self.assertEqual(docker.run_argvs, [])
        self.assertNotIn(("rm_force", "swarmforge-shared-ollama"), docker.calls)
        self.assertIsNone(docker.anvil_argv)

    def test_shared_tong_recreated_when_hash_differs(self):
        states = {"swarmforge-shared-ollama": {"running": True, "label": "stale"}}
        docker = FakeDocker(states=states)
        self._run(docker, _merged("ollama", SHARED_OLLAMA, source=tongs.REPO))
        self.assertIn(("rm_force", "swarmforge-shared-ollama"), docker.calls)
        self.assertEqual(len(docker.run_argvs), 1)

    def test_shared_tong_recreated_with_gpus_when_a_request_is_added(self):
        states = {"swarmforge-shared-ollama":
                  {"running": True, "label": tongs.config_hash(SHARED_OLLAMA)}}
        docker = FakeDocker(states=states)
        defn = dict(SHARED_OLLAMA, resources={"gpus": "all"})
        self._run(docker, _merged("ollama", defn, source=tongs.REPO))
        self.assertIn(("rm_force", "swarmforge-shared-ollama"), docker.calls)
        self.assertEqual(len(docker.run_argvs), 1)
        started = docker.run_argvs[0]
        flag = started.index("--gpus")
        self.assertEqual(started[flag + 1], "all")
        self.assertLess(flag, started.index("ollama/ollama"))

    def test_shared_tong_recreated_when_absent(self):
        # rm_force clears any stopped leftover before the fresh start.
        docker = FakeDocker()
        self._run(docker, _merged("ollama", SHARED_OLLAMA, source=tongs.REPO))
        self.assertIn(("rm_force", "swarmforge-shared-ollama"), docker.calls)
        self.assertEqual(len(docker.run_argvs), 1)

    def test_stopped_shared_tong_is_recreated_despite_a_matching_hash(self):
        states = {"swarmforge-shared-ollama":
                  {"running": False, "label": tongs.config_hash(SHARED_OLLAMA)}}
        docker = FakeDocker(states=states)
        self._run(docker, _merged("ollama", SHARED_OLLAMA, source=tongs.REPO))
        self.assertIn(("rm_force", "swarmforge-shared-ollama"), docker.calls)
        self.assertEqual(len(docker.run_argvs), 1)

    def test_multiple_shared_tongs_started_and_injected(self):
        pg = {
            "lifecycle": "shared", "image": "pg",
            "interface": {"kind": "port", "port": 5432}, "readiness": {"mode": "none"},
        }
        redis = {
            "lifecycle": "shared", "image": "redis",
            "interface": {"kind": "port", "port": 6379}, "readiness": {"mode": "none"},
        }
        docker = FakeDocker()
        merged = {
            "pg": {"source": tongs.REPO, "definition": pg},
            "redis": {"source": tongs.REPO, "definition": redis},
        }
        self._run(docker, merged)
        self.assertEqual(len(docker.run_argvs), 2)
        argv = docker.anvil_argv
        self.assertIn("SWARMFORGE_TONG_PG_HOST=pg", argv)
        self.assertIn("SWARMFORGE_TONG_PG_PORT=5432", argv)
        self.assertIn("SWARMFORGE_TONG_REDIS_HOST=redis", argv)
        self.assertIn("SWARMFORGE_TONG_REDIS_PORT=6379", argv)

    def test_tcp_readiness_probes_alias_with_anvil_image(self):
        # On the anvil's own network, once the shared tong is connected into it.
        docker = FakeDocker()
        self._run(docker, _merged("ollama", SHARED_OLLAMA, source=tongs.REPO))
        probe = ("tcp_probe", SESSION_NET, "ollama", 11434, "anvil:img")
        self.assertIn(probe, docker.calls)
        self.assertLess(
            docker.calls.index(
                ("network_connect", SESSION_NET, "swarmforge-shared-ollama", ("ollama",))),
            docker.calls.index(probe),
        )

    def test_port_tong_injects_host_and_port_env_into_anvil(self):
        defn = {
            "lifecycle": "shared", "image": "pg",
            "interface": {"kind": "port", "port": 5432}, "readiness": {"mode": "none"},
        }
        docker = FakeDocker()
        self._run(docker, _merged("pg", defn, source=tongs.REPO))
        argv = docker.anvil_argv
        self.assertIn("SWARMFORGE_TONG_PG_HOST=pg", argv)
        self.assertIn("SWARMFORGE_TONG_PG_PORT=5432", argv)

    def test_none_tong_leaves_anvil_argv_unchanged(self):
        docker = FakeDocker()
        self._run(docker, _merged("shipper", SHARED_NONE, source=tongs.REPO))
        self.assertEqual(docker.anvil_argv, tongs.inject_anvil_argv(
            ANVIL_ARGV, network=SESSION_NET, pre_image_args=SESSION_LABELS))

    def test_an_opening_message_is_mounted_read_only_and_named_in_the_env(self):
        docker = FakeDocker()
        launcher.run_with_tongs(
            {}, ANVIL_ARGV, _opts()._replace(opening_message="/host/message"),
            docker=docker, sleep=lambda _s: None, monotonic=_Clock())
        path = launcher.OPENING_MESSAGE_CONTAINER_PATH
        self.assertEqual(docker.anvil_argv, tongs.inject_anvil_argv(
            ANVIL_ARGV, network=SESSION_NET, pre_image_args=SESSION_LABELS + [
                "-v", "/host/message:%s:ro" % path,
                "-e", "%s=%s" % (OPENING_MESSAGE_FILE_ENV, path)]))

    def _mcp_mount_host_path(self, argv):
        """Host path of the read-only MCP-config bind mount in an anvil argv."""
        suffix = ":%s:ro" % launcher.MCP_CONFIG_CONTAINER_PATH
        for index, token in enumerate(argv):
            if token == "-v" and argv[index + 1].endswith(suffix):
                return argv[index + 1][: -len(suffix)]
        self.fail("no MCP-config mount found in anvil argv")

    def test_opencode_mcp_tong_mounts_config_and_sets_env(self):
        docker = FakeDocker()
        self._run(docker, _merged("github-creds", SHARED_MCP, source=tongs.REPO),
                  harness="opencode")
        argv = docker.anvil_argv
        self.assertIn("github", docker.run_argvs[0])  # tong started under its alias
        self.assertIn(
            "%s=%s" % (launcher.MCP_FILE_ENV, launcher.MCP_CONFIG_CONTAINER_PATH), argv
        )
        self._mcp_mount_host_path(argv)
        self.assertNotIn("--mcp-config", argv)

    def test_claude_mcp_tong_mounts_config_and_appends_flag(self):
        # The flag lands after the image so it reaches the harness binary.
        docker = FakeDocker()
        self._run(docker, _merged("github-creds", SHARED_MCP, source=tongs.REPO),
                  harness="claude")
        argv = docker.anvil_argv
        self.assertEqual(argv[-2:], ["--mcp-config", launcher.MCP_CONFIG_CONTAINER_PATH])
        self.assertNotIn("%s=%s" % (launcher.MCP_FILE_ENV, launcher.MCP_CONFIG_CONTAINER_PATH),
                         argv)
        self._mcp_mount_host_path(argv)

    def test_mcp_tong_with_unknown_harness_raises_before_docker(self):
        for harness in (None, "opencdoe"):
            with self.subTest(harness=harness):
                docker = FakeDocker()
                with self.assertRaisesRegex(launcher.OrchestrationError, "--harness"):
                    self._run(docker, _merged("github-creds", SHARED_MCP, source=tongs.REPO),
                              harness=harness)
                self.assertEqual(docker.calls, [])
                self.assertEqual(docker.run_argvs, [])
                self.assertIsNone(docker.anvil_argv)

    def test_mcp_config_tempfile_cleaned_up_after_run(self):
        docker = FakeDocker()
        self._run(docker, _merged("github-creds", SHARED_MCP, source=tongs.REPO),
                  harness="opencode")
        host_path = self._mcp_mount_host_path(docker.anvil_argv)
        self.assertFalse(os.path.exists(host_path))

    def test_unready_tong_raises_and_anvil_never_runs(self):
        docker = FakeDocker(ready=False)
        defn = {
            "lifecycle": "shared", "image": "pg",
            "interface": {"kind": "port", "port": 5432},
            "readiness": {"mode": "tcp", "timeout": "1s"},
        }
        with self.assertRaises(launcher.OrchestrationError):
            self._run(docker, _merged("pg", defn, source=tongs.REPO))
        self.assertIsNone(docker.anvil_argv)

    def _unready_error(self, **docker_kwargs):
        defn = {
            "lifecycle": "shared", "image": "pg",
            "interface": {"kind": "port", "port": 5432},
            "readiness": {"mode": "tcp", "timeout": "1s"},
        }
        states = {"swarmforge-shared-pg": {"running": True, "label": tongs.config_hash(defn)}}
        docker = FakeDocker(states=states, ready=False, **docker_kwargs)
        with self.assertRaises(launcher.OrchestrationError) as caught:
            self._run(docker, _merged("pg", defn, source=tongs.REPO))
        return str(caught.exception)

    def test_unready_error_carries_the_probe_error(self):
        message = self._unready_error(
            probe_error="connect to pg:5432 failed: [Errno 111] Connection refused",
            networks={"swarmforge-shared-pg": {SHARED_NET: ["pg"], SESSION_NET: ["pg"]}},
        )
        self.assertIn("did not become ready in time", message)
        self.assertIn("probe from anvil:img: connect to pg:5432 failed", message)
        self.assertNotIn("alias", message)

    def test_unready_error_names_a_missing_network(self):
        message = self._unready_error(
            networks={"swarmforge-shared-pg": {SHARED_NET: ["pg"]}},
        )
        self.assertIn("is not on network %s (it is on: %s)" % (SESSION_NET, SHARED_NET),
                      message)

    def test_unready_error_names_a_missing_alias(self):
        message = self._unready_error(
            networks={"swarmforge-shared-pg": {SHARED_NET: ["pg"], SESSION_NET: ["other"]}},
        )
        self.assertIn("has no alias 'pg' on %s (aliases: other)" % SESSION_NET, message)

    def test_anvil_exit_code_is_returned(self):
        docker = FakeDocker(anvil_rc=42)
        rc = self._run(docker, _merged("ollama", SHARED_OLLAMA, source=tongs.REPO))
        self.assertEqual(rc, 42)

    def test_no_anvil_image_degrades_tcp_to_running_check(self):
        # Without an anvil image there is no container to dial the port from.
        states = {"swarmforge-shared-ollama": {"running": True, "label": tongs.config_hash(SHARED_OLLAMA)}}
        docker = FakeDocker(states=states,
                            networks={"swarmforge-shared-ollama": {SHARED_NET: ["ollama"]}})
        rc = launcher.run_with_tongs(
            _merged("ollama", SHARED_OLLAMA, source=tongs.REPO), ANVIL_ARGV,
            _opts(anvil_image=None), docker=docker,
            sleep=lambda _s: None, monotonic=_Clock(),
        )
        self.assertEqual(rc, 0)
        self.assertNotIn("tcp_probe", [c[0] for c in docker.calls])

    # --- Secret resolution + channel env delivery ---------------------------

    def _run_secret(self, docker, merged, providers, channels=None):
        return launcher.run_with_tongs(
            merged, ANVIL_ARGV, _opts(), docker=docker, providers=providers,
            make_channel=channels or FakeChannels(),
            sleep=lambda _s: None, monotonic=_Clock(),
        )

    def test_secret_delivered_as_env_via_channel_never_in_argv(self):
        docker = FakeDocker(image_config=(["node"], ["server.js"]))
        channels = FakeChannels()
        rc = self._run_secret(
            docker, _merged("gh", SHARED_SECRET, source=tongs.REPO), ECHO_PROVIDERS,
            channels=channels,
        )
        self.assertEqual(rc, 0)
        started = docker.run_argvs[0]
        self.assertEqual(started[started.index("--entrypoint") + 1], "/bin/sh")
        self.assertEqual(started[started.index("--tmpfs") + 1],
                         "/run/swarmforge:rw,nosuid,nodev,noexec,mode=1777")
        # The wrapper execs the image's real argv, after the image token.
        self.assertEqual(started[started.index("github-tong") + 1:],
                         ["-c", started[started.index("-c") + 1],
                          "swarmforge-tong", "node", "server.js"])
        self.assertNotIn("s3cr3t", " ".join(started))
        self.assertNotIn("GITHUB_TOKEN=s3cr3t", started)
        self.assertEqual(channels.payloads, ["export GITHUB_TOKEN='s3cr3t'\n"])

    def test_secret_tong_reads_exec_target_from_image(self):
        docker = FakeDocker(image_config=(["entry"], ["arg"]))
        self._run_secret(
            docker, _merged("gh", SHARED_SECRET, source=tongs.REPO), ECHO_PROVIDERS
        )
        self.assertEqual(docker.inspected_images, ["github-tong"])

    def test_unresolvable_secret_stops_launch_before_anvil(self):
        docker = FakeDocker()
        with self.assertRaises(launcher.SecretResolutionError):
            self._run_secret(docker, _merged("gh", SHARED_SECRET, source=tongs.REPO), {})
        self.assertEqual(docker.run_argvs, [])
        self.assertIsNone(docker.anvil_argv)

    def test_delivery_failure_removes_half_configured_container(self):
        # Left behind, its config-hash label marks a secret-less container reusable.
        docker = FakeDocker()
        channels = FakeChannels(deliver_error=launcher.DockerError("boom"))
        with self.assertRaises(launcher.DockerError):
            self._run_secret(
                docker, _merged("gh", SHARED_SECRET, source=tongs.REPO), ECHO_PROVIDERS,
                channels=channels,
            )
        # Twice: the leftover clear before start, then the failed delivery.
        self.assertEqual(docker.calls.count(("rm_force", "swarmforge-shared-gh")), 2)
        self.assertIsNone(docker.anvil_argv)

    def test_unusable_mount_target_reported_and_starts_nothing(self):
        defn = dict(SHARED_SECRET, mounts=["workspace:/run"])
        docker = FakeDocker()
        channels = FakeChannels()
        with self.assertRaisesRegex(launcher.OrchestrationError, "tong 'gh'.*overlaps"):
            self._run_secret(
                docker, _merged("gh", defn, source=tongs.REPO), ECHO_PROVIDERS,
                channels=channels,
            )
        self.assertEqual(docker.run_argvs, [])
        self.assertNotIn(("rm_force", "swarmforge-shared-gh"), docker.calls)
        self.assertEqual(channels.payloads, [])
        self.assertIsNone(docker.anvil_argv)

    def test_interrupt_during_delivery_removes_half_configured_container(self):
        # Ctrl-C too: a `shared` tong is not tracked for session teardown.
        docker = FakeDocker()
        channels = FakeChannels(deliver_error=KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self._run_secret(
                docker, _merged("gh", SHARED_SECRET, source=tongs.REPO), ECHO_PROVIDERS,
                channels=channels,
            )
        self.assertEqual(docker.calls.count(("rm_force", "swarmforge-shared-gh")), 2)
        self.assertIsNone(docker.anvil_argv)

    def test_reused_shared_tong_never_resolves_or_delivers_secrets(self):
        # Invoking the provider CLI could prompt for an unlock every session.
        states = {"swarmforge-shared-gh":
                  {"running": True, "label": tongs.config_hash(SHARED_SECRET)}}
        docker = FakeDocker(states=states, networks={"swarmforge-shared-gh": {SHARED_NET: []}})
        channels = FakeChannels()
        boom = {"echo": [sys.executable, "-c", "import sys; sys.exit(1)"]}
        rc = self._run_secret(
            docker, _merged("gh", SHARED_SECRET, source=tongs.REPO), boom,
            channels=channels,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(docker.run_argvs, [])
        self.assertEqual(channels.payloads, [])
        self.assertEqual(docker.inspected_images, [])

    def _two_key_tongs(self):
        defns = {name: dict(SHARED_SECRET, env={key: "${secret:mint:deploy#%s}" % key})
                 for name, key in (("one", "A"), ("two", "B"))}
        return {name: _merged(name, defn, source=tongs.REPO)[name]
                for name, defn in defns.items()}

    def test_tongs_selecting_keys_of_one_ref_share_one_provider_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            providers, runs = _counting_mint(tmp)
            channels = FakeChannels()
            rc = self._run_secret(FakeDocker(), self._two_key_tongs(), providers,
                                  channels=channels)
            with open(runs, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "x")
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(channels.payloads), ["export A='a'\n", "export B='b'\n"])

    def test_resolver_forgets_outputs_before_the_anvil_runs(self):
        made = []

        def make_resolver(providers):
            made.append(launcher.make_secret_resolver(providers))
            return made[-1]

        class ResolvesAtAnvil(FakeDocker):
            def run_foreground_multi(self, argv, extra_networks, container, **kwargs):
                made[0]("mint", "deploy", "A")
                return super().run_foreground_multi(argv, extra_networks, container, **kwargs)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(launcher.orchestrate, "make_secret_resolver", make_resolver):
            providers, runs = _counting_mint(tmp)
            self._run_secret(ResolvesAtAnvil(), self._two_key_tongs(), providers)
            with open(runs, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "xx")

    def test_session_secret_tong_delivered_over_channel(self):
        defn = {
            "lifecycle": "session", "image": "creds",
            "env": {"TOKEN": "${secret:echo:abc}"},
            "interface": {"kind": "none"}, "readiness": {"mode": "none"},
        }
        docker = FakeDocker()
        channels = FakeChannels()
        rc = self._run_secret(
            docker, _merged("creds", defn, source=tongs.REPO), ECHO_PROVIDERS,
            channels=channels,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(channels.payloads, ["export TOKEN='abc'\n"])

    def test_channel_factory_gets_the_started_container(self):
        # Delivery is a `docker exec` into that container.
        docker = FakeDocker()
        channels = FakeChannels()
        self._run_secret(
            docker, _merged("gh", SHARED_SECRET, source=tongs.REPO), ECHO_PROVIDERS,
            channels=channels,
        )
        self.assertEqual(channels.containers, ["swarmforge-shared-gh"])

    # --- Session lifecycle + per-session networks ---------------------------

    def test_shared_only_launch_gets_its_own_network_and_tears_it_down(self):
        docker = FakeDocker()
        self._run(docker, _merged("ollama", SHARED_OLLAMA, source=tongs.REPO))
        self.assertEqual(docker.calls.count(("create_network", SESSION_NET)), 1)
        self.assertEqual(docker.calls.count(("ensure_network", SHARED_NET)), 1)
        self.assertEqual(docker.anvil_extra_networks, ["user-net"])
        teardown = docker.calls[[c[0] for c in docker.calls].index("run_foreground_multi") + 1:]
        # The shared network is the tong's home, so it outlives the launch.
        self.assertEqual(teardown, [
            ("rm_force", "claude-myproject"),
            ("network_disconnect", SESSION_NET, "swarmforge-shared-ollama"),
            ("network_rm", SESSION_NET),
        ])

    def test_launch_without_a_base_network_runs_the_anvil_on_its_own(self):
        anvil = ["docker", "run", "-it", "--rm", "--name", "claude-myproject", "img"]
        docker = FakeDocker()
        self._run(docker, _merged("ollama", SHARED_OLLAMA, source=tongs.REPO), anvil=anvil)
        self.assertEqual(docker.anvil_extra_networks, [])
        self.assertEqual(docker.anvil_argv[docker.anvil_argv.index("--network") + 1],
                         SESSION_NET)
        # Removed before its network, which a killed client's `--rm` anvil would hold.
        self.assertLess(docker.calls.index(("rm_force", "claude-myproject")),
                        docker.calls.index(("network_rm", SESSION_NET)))

    def test_launch_without_tongs_gets_its_own_network_and_tears_it_down(self):
        anvil = ["docker", "run", "-it", "--rm", "--name", "claude-myproject", "img"]
        for base, extra in ((anvil, []), (ANVIL_ARGV, ["user-net"])):
            with self.subTest(extra=extra):
                docker = FakeDocker()
                self.assertEqual(self._run(docker, {}, anvil=base), 0)
                self.assertEqual(docker.calls[0], ("create_network", SESSION_NET))
                self.assertEqual(docker.network_labels[SESSION_NET], SESSION_LABELS)
                self.assertEqual(
                    docker.anvil_argv,
                    tongs.inject_anvil_argv(
                        base, network=SESSION_NET, pre_image_args=SESSION_LABELS))
                self.assertEqual(docker.anvil_extra_networks, extra)
                self.assertEqual(docker.run_argvs, [])
                teardown = docker.calls[
                    [c[0] for c in docker.calls].index("run_foreground_multi") + 1:]
                self.assertEqual(teardown, [
                    ("rm_force", "claude-myproject"),
                    ("network_rm", SESSION_NET),
                ])

    def test_launch_without_tongs_tears_down_on_a_signal(self):
        for interrupt in (KeyboardInterrupt, launcher.TerminationSignal(signal.SIGTERM)):
            with self.subTest(interrupt=interrupt):
                docker = FakeDocker()

                def interrupted(argv, extra_networks, container, on_created):
                    on_created()
                    raise interrupt

                docker.run_foreground_multi = interrupted
                with self.assertRaises((KeyboardInterrupt, launcher.TerminationSignal)):
                    self._run(docker, {})
                self.assertEqual(docker.calls[-2:], [
                    ("rm_force", "claude-myproject"),
                    ("network_rm", SESSION_NET),
                ])

    def test_session_tong_creates_network_starts_on_it_and_tears_down(self):
        docker = FakeDocker()
        rc = self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        self.assertEqual(rc, 0)
        net = SESSION_NET
        self.assertIn(("create_network", net), docker.calls)
        self.assertEqual(len(docker.run_argvs), 1)
        started = docker.run_argvs[0]
        self.assertIn("claude-myproject-0a1b2c3d-pg", started)
        self.assertEqual(started[started.index("--network") + 1], net)
        self.assertEqual(started[started.index("--network-alias") + 1], "pg")
        self.assertEqual(docker.anvil_argv[docker.anvil_argv.index("--network") + 1], net)
        self.assertEqual(docker.anvil_extra_networks, ["user-net"])
        self.assertIn("SWARMFORGE_TONG_PG_HOST=pg", docker.anvil_argv)
        # docker refuses a network rm while its endpoints are still attached.
        self.assertIn(("rm_force", "claude-myproject-0a1b2c3d-pg"), docker.calls)
        self.assertIn(("rm_force", "claude-myproject"), docker.calls)
        self.assertIn(("network_rm", net), docker.calls)
        self.assertLess(
            docker.calls.index(("rm_force", "claude-myproject")),
            docker.calls.index(("network_rm", net)),
        )
        self.assertLess(
            docker.calls.index(("rm_force", "claude-myproject-0a1b2c3d-pg")),
            docker.calls.index(("network_rm", net)),
        )

    def test_two_launches_of_one_handle_share_no_network_or_tong(self):
        names = []
        for launch_id in ("0a1b2c3d", "4e5f6a7b"):
            docker = FakeDocker()
            launcher.run_with_tongs(
                _merged("pg", SESSION_PORT, source=tongs.REPO), ANVIL_ARGV,
                _opts()._replace(launch_id=launch_id),
                docker=docker, sleep=lambda _s: None, monotonic=_Clock())
            started = docker.run_argvs[0]
            names.append((started[started.index("--network") + 1],
                          started[started.index("--name") + 1]))
            self.assertEqual(docker.calls[-1], ("network_rm", names[-1][0]))
            self.assertIn(("rm_force", "claude-myproject"), docker.calls)
        (first_net, first_tong), (second_net, second_tong) = names
        self.assertNotEqual(first_net, second_net)
        self.assertNotEqual(first_tong, second_tong)

    def test_session_tongs_network_and_anvil_carry_the_session_labels(self):
        docker = FakeDocker()
        merged = {
            "pg": {"source": tongs.REPO, "definition": SESSION_PORT},
            "ollama": {"source": tongs.REPO, "definition": SHARED_OLLAMA},
        }
        self._run(docker, merged)
        self.assertEqual(docker.network_labels, {SESSION_NET: SESSION_LABELS})
        labelled = [argv[argv.index("--name") + 1] for argv in docker.run_argvs
                    + [docker.anvil_argv]
                    if all(flag in argv for flag in SESSION_LABELS[1::2])]
        self.assertEqual(labelled, ["claude-myproject-0a1b2c3d-pg", "claude-myproject"])

    def test_an_existing_session_network_is_refused_and_left_alone(self):
        docker = FakeDocker()
        docker.existing_networks.add(SESSION_NET)
        with self.assertRaises(launcher.OrchestrationError) as caught:
            self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        self.assertIn(SESSION_NET, str(caught.exception))
        self.assertEqual(docker.calls, [("create_network", SESSION_NET)])

    OLD_TONGS = ["claude-myproject-4e5f6a7b-pg", "claude-myproject-9c8d7e6f-pg"]
    OLD_NETS = [tongs.session_network_name("claude-myproject", launch)
                for launch in ("4e5f6a7b", "9c8d7e6f")]

    def _with_leftovers(self):
        """A docker holding this launch's tong and network and two other launches'."""
        docker = FakeDocker()
        launches = [LAUNCH, "4e5f6a7b", "9c8d7e6f"]
        docker.labelled_tongs["claude-myproject"] = list(
            zip(["claude-myproject-0a1b2c3d-pg"] + self.OLD_TONGS, launches))
        docker.labelled_networks["claude-myproject"] = list(
            zip([SESSION_NET] + self.OLD_NETS, launches))
        docker.attached = {SESSION_NET: ["claude-myproject"],
                           self.OLD_NETS[0]: ["swarmforge-shared-ollama"],
                           self.OLD_NETS[1]: ["swarmforge-shared-ollama"]}
        return docker

    def test_other_launches_leftovers_are_swept_outside_the_guard_once_the_anvil_is_created(self):
        docker = self._with_leftovers()

        @contextlib.contextmanager
        def guard():
            docker.calls.append("guard-enter")
            yield
            docker.calls.append("guard-exit")

        launcher.run_with_tongs(
            _merged("pg", SESSION_PORT, source=tongs.REPO), ANVIL_ARGV, _opts(),
            docker=docker, teardown_guard=guard, sleep=lambda _s: None, monotonic=_Clock())
        after_create = docker.calls[[c[0] for c in docker.calls].index("run_foreground_multi") + 1:]
        self.assertEqual(after_create, [
            ("rm_force", self.OLD_TONGS[0]),
            ("rm_force", self.OLD_TONGS[1]),
            ("network_disconnect", self.OLD_NETS[0], "swarmforge-shared-ollama"),
            ("network_rm", self.OLD_NETS[0]),
            ("network_disconnect", self.OLD_NETS[1], "swarmforge-shared-ollama"),
            ("network_rm", self.OLD_NETS[1]),
            "guard-enter",
            ("rm_force", "claude-myproject-0a1b2c3d-pg"),
            ("rm_force", "claude-myproject"),
            ("network_rm", SESSION_NET),
            "guard-exit",
        ])

    def test_leftovers_are_left_alone_when_the_anvil_create_fails(self):
        docker = self._with_leftovers()

        def name_conflict(argv, extra_networks, container, on_created):
            raise launcher.DockerError("docker command failed (exit 125): docker create")

        docker.run_foreground_multi = name_conflict
        with self.assertRaises(launcher.DockerError):
            self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        swept = [("rm_force", tong) for tong in self.OLD_TONGS] + [
            ("network_rm", net) for net in self.OLD_NETS]
        self.assertFalse(set(swept) & set(docker.calls))

    def test_a_docker_failure_in_the_sweep_does_not_fail_the_launch(self):
        docker = self._with_leftovers()

        def unanswered(handle):
            raise launcher.DockerError("docker did not answer within 10 seconds")

        docker.session_networks = unanswered
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        self.assertEqual(rc, 0)
        self.assertIn(("rm_force", self.OLD_TONGS[1]), docker.calls)
        self.assertIn("did not answer", stderr.getvalue())
        self.assertEqual(docker.calls[-1], ("network_rm", SESSION_NET))

    def test_a_failed_sweep_step_still_sweeps_the_rest(self):
        docker = self._with_leftovers()
        remove = docker.rm_force

        def rm_force(container):
            remove(container)
            if container == self.OLD_TONGS[0]:
                raise OSError("docker went away")

        def network_containers(network):
            if network == self.OLD_NETS[0]:
                raise launcher.DockerError("docker command failed (exit 1)")
            return docker.attached.get(network, [])

        docker.rm_force = rm_force
        docker.network_containers = network_containers
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        self.assertEqual(rc, 0)
        self.assertEqual(len(stderr.getvalue().splitlines()), 2)
        for call in [("rm_force", self.OLD_TONGS[1]), ("network_rm", self.OLD_NETS[0]),
                     ("network_disconnect", self.OLD_NETS[1], "swarmforge-shared-ollama"),
                     ("network_rm", self.OLD_NETS[1])]:
            self.assertIn(call, docker.calls)

    def test_a_signal_during_the_sweep_ends_the_launch_through_teardown(self):
        docker = self._with_leftovers()

        def hang_up(handle):
            raise launcher.TerminationSignal(signal.SIGTERM)

        docker.session_networks = hang_up
        with self.assertRaises(launcher.TerminationSignal):
            self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        self.assertNotIn(("network_rm", self.OLD_NETS[0]), docker.calls)
        self.assertEqual(docker.calls[-3:], [
            ("rm_force", "claude-myproject-0a1b2c3d-pg"),
            ("rm_force", "claude-myproject"),
            ("network_rm", SESSION_NET),
        ])

    def test_a_launch_without_an_id_raises_before_any_docker_call(self):
        docker = FakeDocker()
        with self.assertRaises(launcher.OrchestrationError):
            launcher.run_with_tongs(
                {}, ANVIL_ARGV, _opts()._replace(launch_id=None),
                docker=docker, sleep=lambda _s: None, monotonic=_Clock())
        self.assertEqual(docker.calls, [])

    def test_declared_aliases_reach_the_session_and_shared_tongs(self):
        # A session tong registers its aliases at start, a shared tong at connect.
        docker = FakeDocker()
        session = dict(SESSION_PORT)
        session["interface"] = dict(SESSION_PORT["interface"],
                                    aliases=["db", "local.example.test"])
        shared = dict(SHARED_OLLAMA)
        shared["interface"] = dict(SHARED_OLLAMA["interface"], aliases=["models"])
        merged = {
            "pg": {"source": tongs.REPO, "definition": session},
            "ollama": {"source": tongs.REPO, "definition": shared},
        }
        self._run(docker, merged)
        net = SESSION_NET
        started = next(argv for argv in docker.run_argvs
                       if "claude-myproject-0a1b2c3d-pg" in argv)
        flagged = [started[i + 1] for i, part in enumerate(started)
                   if part == "--network-alias"]
        self.assertEqual(flagged, ["pg", "db", "local.example.test"])
        self.assertIn(
            ("network_connect", net, "swarmforge-shared-ollama", ("ollama", "models")),
            docker.calls,
        )
        # The anvil is still pointed at the canonical alias, not an extra.
        self.assertIn("SWARMFORGE_TONG_PG_HOST=pg", docker.anvil_argv)

    def test_shared_tong_connected_to_session_network_and_left_running(self):
        docker = FakeDocker()
        merged = {
            "pg": {"source": tongs.REPO, "definition": SESSION_PORT},
            "ollama": {"source": tongs.REPO, "definition": SHARED_OLLAMA},
        }
        self._run(docker, merged)
        net = SESSION_NET
        self.assertIn(
            ("network_connect", net, "swarmforge-shared-ollama", ("ollama",)), docker.calls
        )
        self.assertIn(
            ("network_disconnect", net, "swarmforge-shared-ollama"), docker.calls
        )
        # A best-effort disconnect precedes the connect, for a reused network.
        self.assertLess(
            docker.calls.index(("network_disconnect", net, "swarmforge-shared-ollama")),
            docker.calls.index(("network_connect", net, "swarmforge-shared-ollama", ("ollama",))),
        )
        # The one rm_force is the start-time leftover clear, not a teardown step.
        self.assertEqual(
            docker.calls.count(("rm_force", "swarmforge-shared-ollama")), 1
        )

    def test_session_tong_readiness_probes_on_session_network(self):
        docker = FakeDocker()
        defn = {
            "lifecycle": "session", "image": "pg",
            "interface": {"kind": "port", "port": 5432}, "readiness": {"mode": "tcp"},
        }
        self._run(docker, _merged("pg", defn, source=tongs.REPO))
        net = SESSION_NET
        self.assertIn(("tcp_probe", net, "pg", 5432, "anvil:img"), docker.calls)

    def test_session_teardown_runs_on_keyboard_interrupt(self):
        docker = FakeDocker()

        def interrupt(argv, extra_networks, container, on_created):
            docker.calls.append(("run_foreground_multi", argv, tuple(extra_networks), container))
            on_created()
            raise KeyboardInterrupt

        docker.run_foreground_multi = interrupt
        net = SESSION_NET
        with self.assertRaises(KeyboardInterrupt):
            self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        self.assertIn(("rm_force", "claude-myproject-0a1b2c3d-pg"), docker.calls)
        self.assertIn(("rm_force", "claude-myproject"), docker.calls)
        self.assertIn(("network_rm", net), docker.calls)

    def test_teardown_runs_inside_the_callers_guard(self):
        docker = FakeDocker()
        net = SESSION_NET

        @contextlib.contextmanager
        def guard():
            docker.calls.append("guard-enter")
            yield
            docker.calls.append("guard-exit")

        launcher.run_with_tongs(
            _merged("pg", SESSION_PORT, source=tongs.REPO), ANVIL_ARGV, _opts(),
            docker=docker, teardown_guard=guard, sleep=lambda _s: None, monotonic=_Clock(),
        )
        guarded = docker.calls[docker.calls.index("guard-enter"):]
        self.assertEqual(guarded[-1], "guard-exit")
        self.assertIn(("rm_force", "claude-myproject-0a1b2c3d-pg"), guarded)
        self.assertIn(("network_rm", net), guarded)

    def test_session_teardown_runs_on_termination_signal(self):
        docker = FakeDocker()

        def hang_up(argv, extra_networks, container, on_created):
            on_created()
            raise launcher.TerminationSignal(signal.SIGHUP)

        docker.run_foreground_multi = hang_up
        net = SESSION_NET
        with self.assertRaises(launcher.TerminationSignal):
            self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        self.assertIn(("rm_force", "claude-myproject-0a1b2c3d-pg"), docker.calls)
        self.assertIn(("rm_force", "claude-myproject"), docker.calls)
        self.assertIn(("network_rm", net), docker.calls)

    def test_anvil_whose_create_fails_is_not_removed(self):
        # The name may belong to another live session of the same project.
        docker = FakeDocker()

        def name_conflict(argv, extra_networks, container, on_created):
            raise launcher.DockerError("docker command failed (exit 125): docker create")

        docker.run_foreground_multi = name_conflict
        with self.assertRaises(launcher.DockerError):
            self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        self.assertNotIn(("rm_force", "claude-myproject"), docker.calls)
        self.assertIn(("rm_force", "claude-myproject-0a1b2c3d-pg"), docker.calls)

    def test_tong_whose_docker_run_is_cut_short_is_removed(self):
        # The daemon may have started it before the client was killed.
        docker = FakeDocker()
        container = "claude-myproject-0a1b2c3d-pg"

        def cut_short(argv):
            docker.calls.append(("run_detached", container))
            raise launcher.TerminationSignal(signal.SIGTERM)

        docker.run_detached = cut_short
        with self.assertRaises(launcher.TerminationSignal):
            self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        started = docker.calls.index(("run_detached", container))
        self.assertIn(("rm_force", container), docker.calls[started:])

    def test_network_whose_create_is_cut_short_is_removed(self):
        docker = FakeDocker()
        net = SESSION_NET

        def cut_short(name, label_flags=()):
            raise launcher.TerminationSignal(signal.SIGHUP)

        docker.create_network = cut_short
        with self.assertRaises(launcher.TerminationSignal):
            self._run(docker, _merged("pg", SESSION_PORT, source=tongs.REPO))
        self.assertIn(("network_rm", net), docker.calls)

    def test_session_tong_without_anvil_name_raises_before_any_docker_call(self):
        docker = FakeDocker()
        anvil = ["docker", "run", "-it", "--rm", "--network", "user-net", "img"]
        with self.assertRaises(launcher.OrchestrationError):
            launcher.run_with_tongs(
                _merged("pg", SESSION_PORT, source=tongs.REPO), anvil, _opts(),
                docker=docker, sleep=lambda _s: None, monotonic=_Clock(),
            )
        self.assertEqual(docker.calls, [])  # nothing created => nothing to tear down

    def _run_tmux(self, docker, tmux, tmux_pane=None, workspace=None,
                  check_tmux_dir=_skip_tmux_dir_check):
        merged = {
            "pg": {"source": tongs.REPO, "definition": SESSION_PORT},
            "spawner": {"source": tongs.REPO, "definition": SESSION_TMUX},
        }
        return launcher.run_with_tongs(
            merged, ANVIL_ARGV,
            _opts(workspace=workspace, tmux=tmux, tmux_pane=tmux_pane,
                  swarmforge_bin="/sf/bin/swarmforge"),
            docker=docker, check_tmux_dir=check_tmux_dir,
            sleep=lambda _s: None, monotonic=_Clock(),
        )

    def test_tmux_tong_outside_tmux_raises_before_any_docker_call(self):
        docker = FakeDocker()
        with self.assertRaisesRegex(launcher.OrchestrationError, "not running inside tmux"):
            self._run_tmux(docker, tmux=None)
        self.assertEqual(docker.calls, [])

    def test_malformed_tmux_raises_before_any_docker_call(self):
        for tmux, pane in (
            ("tmux-1000/default,1,0", None),
            ("/tmp/tmux-1000/default,1", None),
            ("/tmp/tmux-1000/default,1,0", "7"),
        ):
            docker = FakeDocker()
            with self.assertRaisesRegex(launcher.OrchestrationError, "tong\\(s\\) spawner"):
                self._run_tmux(docker, tmux=tmux, tmux_pane=pane)
            self.assertEqual(docker.calls, [], tmux)

    def test_tmux_values_reach_a_tong_started_over_the_secret_channel(self):
        docker = FakeDocker()
        channels = FakeChannels()
        defn = dict(SESSION_TMUX, env={"TOKEN": "${secret:echo:s3cr3t}"})
        launcher.run_with_tongs(
            _merged("spawner", defn, source=tongs.REPO), ANVIL_ARGV,
            _opts(tmux="/tmp/tmux-1000/default,4242,3", tmux_pane="%7"),
            docker=docker, providers=ECHO_PROVIDERS, make_channel=channels,
            check_tmux_dir=_skip_tmux_dir_check,
            sleep=lambda _s: None, monotonic=_Clock(),
        )
        self.assertEqual(channels.payloads, ["export TOKEN='s3cr3t'\n"])
        (started,) = docker.run_argvs
        self.assertIn("--tmpfs", started)
        self.assertIn("TMUX=/run/swarmforge-tmux/default,4242,3", started)
        self.assertIn("TMUX_PANE=%7", started)
        self.assertIn("SWARMFORGE_SESSION_HANDLE=claude-myproject", started)
        self.assertEqual(
            started[started.index("/tmp/tmux-1000:/run/swarmforge-tmux:ro") - 1], "-v")

    def test_tmux_values_reach_only_the_tmux_tongs_argv(self):
        docker = FakeDocker()
        rc = self._run_tmux(
            docker, tmux="/tmp/tmux-1000/default,4242,3", tmux_pane="%7",
            workspace="/home/me/proj",
        )
        self.assertEqual(rc, 0)
        spawner = next(argv for argv in docker.run_argvs
                       if "claude-myproject-0a1b2c3d-spawner" in argv)
        self.assertIn("TMUX=/run/swarmforge-tmux/default,4242,3", spawner)
        self.assertIn("TMUX_PANE=%7", spawner)
        self.assertIn("SWARMFORGE_SESSION_HANDLE=claude-myproject", spawner)
        self.assertIn("SWARMFORGE_WORKSPACE_HOST_PATH=/home/me/proj", spawner)
        self.assertIn("SWARMFORGE_BIN_HOST_PATH=/sf/bin/swarmforge", spawner)
        self.assertNotIn(tongs.REPOSITORY_HOST_ENV, " ".join(spawner))
        self.assertIn("/tmp/tmux-1000:/run/swarmforge-tmux:ro", spawner)
        pg = next(argv for argv in docker.run_argvs if "claude-myproject-0a1b2c3d-pg" in argv)
        for argv in (pg, docker.anvil_argv):
            self.assertNotIn("TMUX", " ".join(argv))
            self.assertNotIn("/sf/bin/swarmforge", " ".join(argv))

    def test_tmux_socket_dir_checked_on_disk_before_any_docker_call(self):
        parent = _tmux_test_dir(self)
        tmux_dir, socket_path = _tmux_socket_dir(parent)
        tmux = "%s,4242,3" % socket_path
        os.chmod(tmux_dir, 0o755)
        docker = FakeDocker()
        with mock.patch.dict(os.environ, {"TMUX_TMPDIR": parent}):
            with self.assertRaisesRegex(
                    launcher.OrchestrationError,
                    "tong\\(s\\) spawner mount 'tmux-socket': .*open to group or others"):
                self._run_tmux(docker, tmux=tmux, check_tmux_dir=launcher.check_tmux_socket_dir)
            self.assertEqual(docker.calls, [])

            os.chmod(tmux_dir, 0o700)
            docker = FakeDocker()
            self._run_tmux(docker, tmux=tmux, check_tmux_dir=launcher.check_tmux_socket_dir)
        spawner = next(argv for argv in docker.run_argvs
                       if "claude-myproject-0a1b2c3d-spawner" in argv)
        self.assertIn("%s:/run/swarmforge-tmux:ro" % tmux_dir, spawner)

    # --- Per-org isolation of `shared` tongs --------------------------------

    _ACME = "/orgs/acme/.swarmforge/tongs"
    _GLOBEX = "/orgs/globex/.swarmforge/tongs"

    def _run_org(self, docker, merged, org_dir, harness="opencode", anvil=None):
        """Drive run_with_tongs with an org layer dir wired into the options."""
        opts = launcher.LauncherOptions(
            layer_dirs=[(tongs.ORG, org_dir)], workspace=None, approvals=None,
            providers=None, harness=harness, anvil_image="anvil:img", no_prompt=False,
            launch_id=LAUNCH,
        )
        return launcher.run_with_tongs(
            merged, anvil or ANVIL_ARGV, opts,
            docker=docker, sleep=lambda _s: None, monotonic=_Clock(),
        )

    def test_org_shared_tong_isolated_on_per_org_network(self):
        docker = FakeDocker()
        merged = {"asana": {"source": tongs.ORG, "definition": ORG_ASANA}}
        self._run_org(docker, merged, self._ACME)
        token = tongs.org_scope_token(self._ACME)
        net = tongs.shared_network_name(token)
        container = tongs.shared_container_name("asana", scope=token)
        self.assertIn(("ensure_network", net), docker.calls)
        started = docker.run_argvs[0]
        self.assertIn(container, started)
        self.assertEqual(started[started.index("--network") + 1], net)
        self.assertEqual(docker.anvil_extra_networks, ["user-net", net])
        self.assertEqual(
            docker.anvil_argv[docker.anvil_argv.index("--network") + 1], SESSION_NET
        )
        # Never connected into the launch's network, where session tongs live.
        self.assertNotIn("network_connect", [c[0] for c in docker.calls])

    def test_base_network_naming_an_org_network_is_joined_once(self):
        net = tongs.shared_network_name(tongs.org_scope_token(self._ACME))
        anvil = ["docker", "run", "-it", "--rm", "--name", "claude-myproject",
                 "--network", net, "img"]
        docker = FakeDocker()
        merged = {"asana": {"source": tongs.ORG, "definition": ORG_ASANA}}
        self._run_org(docker, merged, self._ACME, anvil=anvil)
        self.assertEqual(docker.anvil_extra_networks, [net])

    def test_org_shared_tong_readiness_probes_on_org_network(self):
        # The org network is the only one a scoped shared tong lives on.
        docker = FakeDocker()
        defn = {
            "lifecycle": "shared", "image": "asana-mcp:latest",
            "interface": {"kind": "mcp", "name": "asana-mcp", "port": 3000},
            "readiness": {"mode": "tcp"},
        }
        merged = {"asana": {"source": tongs.ORG, "definition": defn}}
        self._run_org(docker, merged, self._ACME)
        net = tongs.shared_network_name(tongs.org_scope_token(self._ACME))
        self.assertIn(("tcp_probe", net, "asana-mcp", 3000, "anvil:img"), docker.calls)

    def test_two_orgs_partition_into_distinct_containers_and_networks(self):
        merged = {"asana": {"source": tongs.ORG, "definition": ORG_ASANA}}
        d1 = FakeDocker()
        self._run_org(d1, merged, self._ACME)
        d2 = FakeDocker()
        self._run_org(d2, merged, self._GLOBEX)

        s1, s2 = d1.run_argvs[0], d2.run_argvs[0]
        self.assertNotEqual(
            s1[s1.index("--name") + 1], s2[s2.index("--name") + 1]
        )
        self.assertNotEqual(d1.anvil_extra_networks, d2.anvil_extra_networks)
        # Same agent-facing MCP name on each org's isolated network.
        self.assertEqual(s1[s1.index("--network-alias") + 1], "asana-mcp")
        self.assertEqual(s2[s2.index("--network-alias") + 1], "asana-mcp")

    def test_non_org_shared_tong_stays_global_even_with_org_layer(self):
        docker = FakeDocker()
        merged = {"ollama": {"source": tongs.REPO, "definition": SHARED_OLLAMA}}
        self._run_org(docker, merged, self._ACME)
        started = docker.run_argvs[0]
        self.assertIn("swarmforge-shared-ollama", started)
        self.assertEqual(started[started.index("--network") + 1], SHARED_NET)
        self.assertEqual(docker.anvil_extra_networks, ["user-net"])

    def test_org_and_unscoped_shared_tongs_reach_the_anvil_differently(self):
        docker = FakeDocker()
        merged = {"asana": {"source": tongs.ORG, "definition": ORG_ASANA},
                  "ollama": {"source": tongs.REPO, "definition": SHARED_OLLAMA}}
        self._run_org(docker, merged, self._ACME)
        org_net = tongs.shared_network_name(tongs.org_scope_token(self._ACME))
        self.assertEqual(docker.anvil_extra_networks, ["user-net", org_net])
        connects = [c for c in docker.calls if c[0] == "network_connect"]
        self.assertEqual(connects, [
            ("network_connect", SESSION_NET, "swarmforge-shared-ollama", ("ollama",))])

    def test_org_shared_network_pruned_best_effort_and_tong_left_running(self):
        # The prune is best-effort: docker refuses while the tong is attached.
        docker = FakeDocker()
        merged = {"asana": {"source": tongs.ORG, "definition": ORG_ASANA}}
        self._run_org(docker, merged, self._ACME)
        token = tongs.org_scope_token(self._ACME)
        net = tongs.shared_network_name(token)
        container = tongs.shared_container_name("asana", scope=token)
        self.assertIn(("network_rm", net), docker.calls)
        self.assertEqual(docker.calls.count(("rm_force", container)), 1)

    def test_shared_tong_without_anvil_name_raises_before_any_docker_call(self):
        anvil = ["docker", "run", "-it", "--rm", "--network", "user-net", "img"]
        for source, defn in ((tongs.ORG, ORG_ASANA), (tongs.REPO, SHARED_OLLAMA)):
            with self.subTest(source=source):
                docker = FakeDocker()
                with self.assertRaisesRegex(launcher.OrchestrationError, "--name"):
                    self._run_org(docker, _merged("t", defn, source=source), self._ACME,
                                  anvil=anvil)
                self.assertEqual(docker.calls, [])


SESSION_VOLUME = {
    "lifecycle": "session",
    "image": "model-cache",
    "mounts": ["volume:models:/models"],
    "interface": {"kind": "none"},
    "readiness": {"mode": "none"},
}


def _mounted(argv):
    return [argv[i + 1] for i, part in enumerate(argv) if part == "-v"]


class VolumeScopeTests(unittest.TestCase):
    """A tong's named volumes are scoped by the layer it came from, and kept."""

    _ACME = "/orgs/acme/.swarmforge/tongs"

    def _run(self, docker, merged, workspace=None, org_dir=None, anvil=None):
        layer_dirs = [(tongs.ORG, org_dir)] if org_dir else []
        opts = launcher.LauncherOptions(
            layer_dirs=layer_dirs, workspace=workspace, approvals=None,
            providers=None, harness="opencode", anvil_image="anvil:img", no_prompt=False,
            launch_id=LAUNCH,
        )
        return launcher.run_with_tongs(
            merged, anvil or ANVIL_ARGV, opts,
            docker=docker, sleep=lambda _s: None, monotonic=_Clock(),
        )

    def test_user_and_repo_tong_volumes_share_the_local_scope(self):
        local = [tongs.tong_volume_name("cache", "models", (tongs.LOCAL_VOLUME_SCOPE, None))
                 + ":/models"]
        for source in (tongs.USER, tongs.REPO):
            docker = FakeDocker()
            self._run(docker, _merged("cache", SESSION_VOLUME, source=source),
                      workspace="/home/me/proj")
            self.assertEqual(_mounted(docker.run_argvs[0]), local, source)

    def test_org_tong_volume_scoped_by_its_org_on_either_lifecycle(self):
        org = [tongs.tong_volume_name("cache", "models", (tongs.ORG_VOLUME_SCOPE, self._ACME))
               + ":/models"]
        shared = dict(SESSION_VOLUME, lifecycle="shared")
        for defn in (SESSION_VOLUME, shared):
            docker = FakeDocker()
            self._run(docker, _merged("cache", defn, source=tongs.ORG), org_dir=self._ACME)
            self.assertEqual(_mounted(docker.run_argvs[0]), org, defn["lifecycle"])

    def test_workspace_tong_volume_scoped_by_its_checkout(self):
        mounted = []
        for workspace in ("/home/me/proj", "/home/me/fork"):
            docker = FakeDocker()
            self._run(docker, _merged("cache", SESSION_VOLUME), workspace=workspace)
            mounted.append(_mounted(docker.run_argvs[0]))
        scope = (tongs.WORKSPACE_VOLUME_SCOPE, os.path.realpath("/home/me/proj"))
        self.assertEqual(mounted[0], [tongs.tong_volume_name("cache", "models", scope)
                                      + ":/models"])
        self.assertNotEqual(mounted[0], mounted[1])

    def test_volume_without_a_directory_to_scope_it_starts_no_tong(self):
        # Never the local scope: that would share the volume across orgs or checkouts.
        for source in (tongs.WORKSPACE, tongs.ORG):
            docker = FakeDocker()
            with self.assertRaisesRegex(launcher.OrchestrationError,
                                        "tong 'cache'.*name and scope", msg=source):
                self._run(docker, _merged("cache", SESSION_VOLUME, source=source))
            self.assertEqual(docker.run_argvs, [], source)

    def test_workspace_tong_without_a_volume_needs_no_workspace_path(self):
        docker = FakeDocker()
        self.assertEqual(self._run(docker, _merged("pg", SESSION_PORT)), 0)

    def test_recreated_shared_tong_mounts_the_same_volume(self):
        # A changed definition recreates the container, never the volume.
        defn = dict(SESSION_VOLUME, lifecycle="shared")
        states = {"swarmforge-shared-cache": {"running": True, "label": "stale"}}
        docker = FakeDocker(states=states)
        self._run(docker, _merged("cache", defn, source=tongs.REPO))
        self.assertIn(("rm_force", "swarmforge-shared-cache"), docker.calls)
        self.assertEqual(
            _mounted(docker.run_argvs[0]),
            [tongs.tong_volume_name("cache", "models", (tongs.LOCAL_VOLUME_SCOPE, None))
             + ":/models"],
        )

    def test_teardown_only_force_removes_the_container_and_network(self):
        # No volume step: a named volume outlives `docker rm` of its container.
        docker = FakeDocker()
        self._run(docker, _merged("cache", SESSION_VOLUME, source=tongs.REPO))
        teardown = docker.calls[[c[0] for c in docker.calls].index("run_foreground_multi") + 1:]
        self.assertEqual(teardown, [
            ("rm_force", "claude-myproject-0a1b2c3d-cache"),
            ("rm_force", "claude-myproject"),
            ("network_rm", SESSION_NET),
        ])


def _tmux_test_dir(test):
    """A fresh directory under a short root the ancestor rule accepts, or skip `test`.

    Kept off TMPDIR: a long one overflows AF_UNIX's socket path limit at bind(),
    and a group-writable one fails `check_tmux_socket_dir`'s ancestor rule.
    """
    root = os.path.realpath("/tmp")
    probe = root
    while True:
        try:
            probe_stat = os.lstat(probe)
        except OSError:
            test.skipTest("%s is missing on this host" % probe)
        mode = probe_stat.st_mode
        if (not stat.S_ISDIR(mode) or probe_stat.st_uid not in (0, os.getuid())
                or (mode & (stat.S_IWGRP | stat.S_IWOTH) and not mode & stat.S_ISVTX)):
            test.skipTest("%s fails the tmux ancestor rule on this host" % probe)
        if os.path.dirname(probe) == probe:
            break
        probe = os.path.dirname(probe)
    path = tempfile.mkdtemp(dir=root)
    test.addCleanup(shutil.rmtree, path)
    return path


def _tmux_socket_dir(parent, uid=None):
    """A `tmux-<uid>` directory at 0700 holding a bound socket, as tmux leaves it."""
    uid = os.getuid() if uid is None else uid
    tmux_dir = os.path.join(os.path.realpath(parent), "tmux-%d" % uid)
    os.mkdir(tmux_dir, 0o700)
    os.chmod(tmux_dir, 0o700)
    socket_path = os.path.join(tmux_dir, "default")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(socket_path)
    server.close()
    return tmux_dir, socket_path


class TmuxSocketDirCheckTests(unittest.TestCase):
    """The on-disk check of the socket directory a tmux-socket tong is bound."""

    def setUp(self):
        self.tmp = _tmux_test_dir(self)
        self.tmux_dir, self.socket_path = _tmux_socket_dir(self.tmp)

    def _check(self, host_dir=None, socket_path=None, uid=None):
        host_dir = host_dir or self.tmux_dir
        launcher.check_tmux_socket_dir(
            host_dir, socket_path or self.socket_path, uid=uid,
            tmpdir=os.path.dirname(host_dir))

    def test_tmuxs_own_directory_accepted(self):
        self._check()

    def test_tmux_tmpdir_defaults_to_the_environment_then_tmp(self):
        with mock.patch.dict(os.environ, {"TMUX_TMPDIR": self.tmp}):
            launcher.check_tmux_socket_dir(self.tmux_dir, self.socket_path)
        with mock.patch.dict(os.environ, {"TMUX_TMPDIR": ""}), \
                self.assertRaisesRegex(launcher.OrchestrationError,
                                       "not tmux's own %s/tmux-" % os.path.realpath("/tmp")):
            launcher.check_tmux_socket_dir(self.tmux_dir, self.socket_path)

    def test_directory_other_than_tmuxs_own_refused(self):
        # Binding a -S socket's parent could mount an arbitrary host directory.
        custom = os.path.join(os.path.realpath(self.tmp), "custom")
        os.mkdir(custom, 0o700)
        for host_dir, tmpdir in ((custom, self.tmp), (self.tmux_dir, custom)):
            with self.assertRaisesRegex(launcher.OrchestrationError, "custom -S path"):
                launcher.check_tmux_socket_dir(
                    host_dir, os.path.join(host_dir, "default"), tmpdir=tmpdir)
        with self.assertRaisesRegex(launcher.OrchestrationError, "custom -S path"):
            launcher.check_tmux_socket_dir(
                self.tmux_dir, self.socket_path, uid=os.getuid() + 1, tmpdir=self.tmp)

    def test_writable_non_sticky_ancestor_refused(self):
        # Another user could swap tmux-<uid> for a symlink between the check and the bind.
        for mode in (0o777, 0o775, 0o757):
            parent = tempfile.mkdtemp(dir=self.tmp)
            tmux_dir, socket_path = _tmux_socket_dir(parent)
            os.chmod(parent, mode)
            with self.assertRaisesRegex(launcher.OrchestrationError,
                                        "writable by group or others without the sticky bit"):
                self._check(tmux_dir, socket_path)

    def test_sticky_world_writable_ancestor_accepted(self):
        parent = tempfile.mkdtemp(dir=self.tmp)
        tmux_dir, socket_path = _tmux_socket_dir(parent)
        os.chmod(parent, 0o1777)
        self._check(tmux_dir, socket_path)

    def test_symlinked_directory_refused(self):
        link_parent = os.path.join(os.path.realpath(self.tmp), "elsewhere")
        os.mkdir(link_parent)
        link = os.path.join(link_parent, os.path.basename(self.tmux_dir))
        os.symlink(self.tmux_dir, link)
        with self.assertRaisesRegex(launcher.OrchestrationError, "symlink"):
            self._check(link, os.path.join(link, "default"))

    def test_directory_open_to_group_or_others_refused(self):
        for mode in (0o755, 0o750, 0o701):
            os.chmod(self.tmux_dir, mode)
            with self.assertRaisesRegex(launcher.OrchestrationError, "open to group or others"):
                self._check()

    def test_directory_owned_by_another_uid_refused(self):
        other = os.getuid() + 1
        tmux_dir, socket_path = _tmux_socket_dir(tempfile.mkdtemp(dir=self.tmp), uid=other)
        with self.assertRaisesRegex(launcher.OrchestrationError, "owned by uid"):
            self._check(tmux_dir, socket_path, uid=other)

    def test_regular_file_in_place_of_the_socket_refused(self):
        os.unlink(self.socket_path)
        with open(self.socket_path, "w") as handle:
            handle.write("")
        with self.assertRaisesRegex(launcher.OrchestrationError, "is not a socket"):
            self._check()

    def test_missing_socket_refused(self):
        os.unlink(self.socket_path)
        with self.assertRaisesRegex(launcher.OrchestrationError, "cannot inspect the tmux socket:"):
            self._check()

    def test_regular_file_in_place_of_the_directory_refused(self):
        parent = tempfile.mkdtemp(dir=self.tmp)
        not_a_dir = os.path.join(os.path.realpath(parent), "tmux-%d" % os.getuid())
        with open(not_a_dir, "w") as handle:
            handle.write("")
        with self.assertRaisesRegex(launcher.OrchestrationError, "not a directory"):
            self._check(not_a_dir, os.path.join(not_a_dir, "default"))


class WorkspaceGitDirSpecTests(unittest.TestCase):
    """_workspace_git_dir_specs: the git-dir mounts riding along with `workspace`."""

    def test_no_workspace_path_is_empty(self):
        defn = {"mounts": ["workspace"]}
        self.assertEqual(launcher.orchestrate._workspace_git_dir_specs(defn, None), [])

    def test_no_workspace_mount_never_calls_the_guard(self):
        defn = {"mounts": ["docker-socket"]}
        with mock.patch.object(launcher.orchestrate.gitguard, "build_mounts") as guard:
            self.assertEqual(launcher.orchestrate._workspace_git_dir_specs(defn, "/ws"), [])
        guard.assert_not_called()

    def test_guard_receives_every_workspace_destination(self):
        defn = {"mounts": ["workspace:/a", "workspace:/b:ro"]}
        with mock.patch.object(launcher.orchestrate.gitguard, "build_mounts",
                               return_value=[]) as guard:
            launcher.orchestrate._workspace_git_dir_specs(defn, "/ws")
        guard.assert_called_once_with("/ws", ["/a", "/b"], warn=None, repos=())

    def test_read_write_workspace_keeps_guard_modes(self):
        defn = {"mounts": ["workspace"]}
        specs = ["/ws/.git:/workspace/.git",
                 "/ws/.git/config:/workspace/.git/config:ro"]
        with mock.patch.object(launcher.orchestrate.gitguard, "build_mounts",
                               return_value=list(specs)):
            self.assertEqual(launcher.orchestrate._workspace_git_dir_specs(defn, "/ws"), specs)

    def test_read_only_workspace_forces_every_spec_read_only(self):
        # build_mounts emits writable binds; a `ro` workspace must get no write path.
        defn = {"mounts": ["workspace:ro"]}
        with mock.patch.object(
            launcher.orchestrate.gitguard, "build_mounts",
            return_value=["/ws/.git:/workspace/.git",
                          "/ws/.git/config:/workspace/.git/config:ro"],
        ):
            self.assertEqual(
                launcher.orchestrate._workspace_git_dir_specs(defn, "/ws"),
                ["/ws/.git:/workspace/.git:ro",
                 "/ws/.git/config:/workspace/.git/config:ro"],
            )

    def test_mixed_modes_keep_guard_modes(self):
        # One writable workspace mount means the git dir must stay writable too.
        defn = {"mounts": ["workspace:/a:ro", "workspace:/b"]}
        with mock.patch.object(launcher.orchestrate.gitguard, "build_mounts",
                               return_value=["/x/.git:/x/.git"]):
            self.assertEqual(
                launcher.orchestrate._workspace_git_dir_specs(defn, "/ws"),
                ["/x/.git:/x/.git"],
            )


# Otherwise a developer's global signing key or templateDir shapes these repos.
_GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_GLOBAL="/dev/null",
    GIT_CONFIG_SYSTEM="/dev/null",
    GIT_AUTHOR_NAME="Test",
    GIT_AUTHOR_EMAIL="test@example.com",
    GIT_COMMITTER_NAME="Test",
    GIT_COMMITTER_EMAIL="test@example.com",
)


def _git(cwd, *args):
    subprocess.run(["git", "-C", cwd] + list(args), check=True,
                   capture_output=True, text=True, env=_GIT_ENV)


class _TongMounts:
    """What a session tong, or with `_run_tool` a run tong, at `self.workspace` starts with.

    `self.anvil_argv` is then the anvil's argv from the last `_started`.
    """

    def _started(self, mounts, tmux=None, anvil_cmd=ANVIL_ARGV, **extra):
        defn = {
            "lifecycle": "session",
            "image": "git-signing",
            "mounts": mounts,
            "interface": {"kind": "none"},
            "readiness": {"mode": "none"},
            **extra,
        }
        docker = FakeDocker()
        rc = launcher.run_with_tongs(
            _merged("sign", defn, source=tongs.USER), anvil_cmd,
            _opts(workspace=self.workspace, tmux=tmux),
            docker=docker, check_tmux_dir=_skip_tmux_dir_check,
            sleep=lambda _s: None, monotonic=_Clock(),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(docker.run_argvs), 1)
        self.anvil_argv = docker.anvil_argv
        return docker.run_argvs[0]

    def _mounted(self, mounts, **extra):
        started = self._started(mounts, **extra)
        return [started[i + 1] for i, part in enumerate(started) if part == "-v"]

    def _run_tool(self, docker, cwd, **extra):
        return launcher.run_tong(
            "tool", dict(RUN_TOOL, **{"mounts": ["workspace"], **extra}), [],
            docker=docker, resolver=launcher.make_secret_resolver({}),
            workspace=self.workspace, cwd=cwd, volume_scope=None, tty=False,
            launch_id="ab12")

    def assert_project_mode_changes_nothing(self):
        hash_label = tongs.LABEL_CONFIG_HASH + "="
        for mounts in (["workspace:/src"], ["workspace:ro"], ["docker-socket"]):
            with_key, without = (
                [part for part in self._started(mounts, **extra)
                 if not part.startswith(hash_label)]
                for extra in ({"project": True}, {}))
            self.assertEqual(with_key, without, mounts)

    def assert_no_workspace_repos(self):
        for mounts in (["workspace"], ["docker-socket"]):
            for extra in ({"project": True}, {}):
                started = self._started(mounts, **extra)
                for argv in (started, self.anvil_argv):
                    self.assertNotIn(WORKSPACE_REPOS_ENV, " ".join(argv))
        docker = FakeDocker()
        self._run_tool(docker, self.workspace, project=True)
        self.assertNotIn(WORKSPACE_REPOS_ENV, " ".join(docker.run_argvs[0]))


class WorktreeTongMountTests(_TongMounts, unittest.TestCase):
    """A tong mounting a linked-worktree workspace sees the external git dir.

    The worktree's `.git` is a pointer file naming a git dir under the main
    checkout, so the workspace bind alone leaves git inside the tong with
    "fatal: not a git repository". The launcher must pair the bind with the
    same git-dir mounts the anvil gets: the external git dir at its own host
    path, plus the read-only guards.
    """

    def setUp(self):
        # realpath: git reports resolved paths, and the guard compares them.
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="tong-worktree-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        _git(self.repo, "init", "-q")
        _git(self.repo, "commit", "-q", "--allow-empty", "-m", "root")
        self.worktree = os.path.join(self.tmp, "wt")
        _git(self.repo, "worktree", "add", "-q", self.worktree)
        self.common = os.path.join(self.repo, ".git")
        self.workspace = self.worktree

    def test_external_git_dir_mounted_at_its_own_path(self):
        mounted = self._mounted(["workspace"])
        self.assertIn("%s:/workspace" % self.worktree, mounted)
        # The git dir the worktree's `.git` pointer names, at the path it names.
        self.assertIn("%s:%s" % (self.common, self.common), mounted)
        # The guards ride along: host-obeyed config stays read-only in the tong.
        self.assertIn("%s/config:%s/config:ro" % (self.common, self.common), mounted)
        self.assertIn("%s/.git:/workspace/.git:ro" % self.worktree, mounted)

    def test_read_only_workspace_gets_read_only_git_dir(self):
        mounted = self._mounted(["workspace:ro"])
        self.assertIn("%s:/workspace:ro" % self.worktree, mounted)
        self.assertIn("%s:%s:ro" % (self.common, self.common), mounted)

    def test_a_tmux_tong_gets_no_repository_root(self):
        started = self._started(["tmux-socket"], tmux=TMUX)
        self.assertIn("%s=%s" % (tongs.WORKSPACE_HOST_ENV, self.worktree), started)
        self.assertNotIn(tongs.REPOSITORY_HOST_ENV, " ".join(started))

    def test_project_mode_changes_nothing_in_a_checkout(self):
        self.assert_project_mode_changes_nothing()
        self.assert_no_workspace_repos()


BACKFILL = "`mkdir plan && git -C plan init`"


class CloneRootTongMountTests(_TongMounts, OrgCase):
    """At a clone root a tong's `workspace` is the `plan` repository, never the view."""

    def setUp(self):
        super().setUp()
        self.workspace = self.path("repo")
        self.init(self.workspace, branch="main", plan=False)
        self.plan = os.path.join(self.workspace, "plan")

    def test_the_mount_is_plan_with_plans_own_guard(self):
        _git(self.workspace, "init", "-q", "plan")
        mounted = self._mounted(["workspace:/src"])
        guarded = launcher.orchestrate.gitguard.build_mounts(self.plan, ["/src"])
        self.assertEqual(mounted, ["%s:/src" % self.plan] + guarded)
        self.assertIn("%s/.git/config:/src/.git/config:ro" % self.plan, mounted)

    def test_a_read_only_mount_is_plan_read_only(self):
        _git(self.workspace, "init", "-q", "plan")
        mounted = self._mounted(["workspace:ro"])
        self.assertIn("%s:/workspace:ro" % self.plan, mounted)
        self.assertEqual([spec for spec in mounted if not spec.endswith(":ro")], [])

    def test_a_socket_tong_is_handed_plan_as_the_workspace(self):
        _git(self.workspace, "init", "-q", "plan")
        self.assertIn("%s=%s" % (tongs.WORKSPACE_HOST_ENV, self.plan),
                      self._started(["docker-socket"]))

    def test_project_mode_changes_nothing_at_a_clone_root(self):
        _git(self.workspace, "init", "-q", "plan")
        self.assert_project_mode_changes_nothing()
        self.assert_no_workspace_repos()

    def test_without_plan_a_socket_tong_starts_with_no_workspace(self):
        self.assertNotIn(tongs.WORKSPACE_HOST_ENV, " ".join(self._started(["docker-socket"])))

    def test_a_tmux_tong_is_handed_the_root_with_or_without_plan(self):
        root = "%s=%s" % (tongs.REPOSITORY_HOST_ENV, self.workspace)
        self.assertIn(root, self._started(["tmux-socket"], tmux=TMUX))
        _git(self.workspace, "init", "-q", "plan")
        started = self._started(["tmux-socket"], tmux=TMUX)
        self.assertIn(root, started)
        self.assertIn("%s=%s" % (tongs.WORKSPACE_HOST_ENV, self.plan), started)

    def test_without_plan_the_reason_is_the_backfill(self):
        missing = launcher.orchestrate.session_source(self.workspace, self.env).missing
        self.assertIn(self.workspace, missing)
        self.assertIn(BACKFILL, missing)

    def test_a_plan_that_is_no_repository_is_named_without_the_backfill(self):
        os.makedirs(self.plan)
        warnings = []
        source, missing, _, _ = launcher.orchestrate.session_source(
            self.workspace, self.env, warn=warnings.append)
        self.assertIsNone(source)
        self.assertIn(self.plan, missing)
        self.assertNotIn(BACKFILL, missing)
        (reason,) = warnings
        self.assertIn("not a repository of its own", reason)

    def test_a_run_tong_mounts_plan_and_starts_in_it(self):
        _git(self.workspace, "init", "-q", "plan")
        os.makedirs(os.path.join(self.plan, "notes"))
        for cwd, workdir in ((os.path.join(self.plan, "notes"), "/workspace/notes"),
                             (self.workspace, None)):
            docker = FakeDocker()
            self._run_tool(docker, cwd)
            argv = docker.run_argvs[0]
            self.assertIn("%s:/workspace" % self.plan, argv)
            self.assertEqual(argv[argv.index("-w") + 1] if "-w" in argv else None,
                             workdir)

    def test_without_plan_a_run_tong_is_refused_with_the_backfill(self):
        docker = FakeDocker()
        with self.assertRaises(launcher.OrchestrationError) as caught:
            self._run_tool(docker, self.workspace)
        self.assertIn(BACKFILL, str(caught.exception))
        self.assertEqual(docker.calls, [])

    def test_a_run_tong_names_a_worktree_at_plan_without_the_backfill(self):
        _git(self.workspace + "/.git", "worktree", "add", "-q", "-b", "topic", self.plan)
        docker = FakeDocker()
        with mock.patch.object(tongs, "warn") as warn, \
                self.assertRaises(launcher.OrchestrationError) as caught:
            self._run_tool(docker, self.workspace)
        self.assertNotIn(BACKFILL, str(caught.exception))
        self.assertIn(self.plan, str(caught.exception))
        self.assertEqual(warn.call_args_list, [])


class ProjectTongMountTests(_TongMounts, OrgCase):
    """At a project root a tong's `workspace` is `plan`."""

    def setUp(self):
        super().setUp()
        self.workspace = self.path("shop")
        self.write_project(self.workspace, {"api": self.origin(name="api")})
        self.plan = os.path.join(self.workspace, "plan")

    def test_at_the_root_the_mount_is_plan_and_no_layout_root_is_handed_on(self):
        self.assertIn("%s:/src" % self.plan, self._mounted(["workspace:/src"]))
        self.assertEqual(launcher.orchestrate.session_source(self.workspace, self.env),
                         (self.plan, None, None, ()))

    def test_at_the_root_nothing_is_told_of_workspace_repos(self):
        self.assert_no_workspace_repos()

    def test_at_a_root_without_plan_the_reason_is_the_backfill(self):
        os.rename(self.plan, self.path("moved"))
        source, missing, _, _ = launcher.orchestrate.session_source(self.workspace, self.env)
        self.assertIsNone(source)
        self.assertIn(BACKFILL, missing)


REPOS_JSON = '[{"name":"api","path":"%s/api"},{"name":"web","path":"%s/web"}]'
NOT_PROJECT = ("tong '%s' mounts the workspace and does not set 'project: true', so "
               "it is not started in a project workspace")


class ProjectWorkspaceTongTests(_TongMounts, OrgCase):
    """In a project workspace only a tong declaring project mode mounts it, with every repo guarded."""

    def setUp(self):
        super().setUp()
        root = self.path("shop")
        self.write_project(root, {"api": self.origin(name="api"),
                                  "web": self.origin(name="web")})
        self.workspace = self.add_workspace(root, "ws", ("api", "web"))
        self.add_workspace(root, "other", ("api",))
        self.common = {name: os.path.join(root, name + ".git") for name in ("api", "web")}

    def test_the_tongs_source_is_the_workspace_root_with_its_repos(self):
        self.assertEqual(launcher.orchestrate.session_source(self.workspace, self.env), (
            self.workspace, None, None,
            tuple((name, os.path.join(self.workspace, name)) for name in ("api", "web"))))

    def test_a_project_tong_mounts_the_root_and_guards_every_repo(self):
        mounted = self._mounted(["workspace:/src"], project=True)
        self.assertEqual(mounted[:2], ["%s:/src" % self.workspace,
                                       "%s/.git:/src/.git:ro" % self.workspace])
        for name, common in self.common.items():
            for spec in ("%s:%s" % (common, common),
                         "%s/config:%s/config:ro" % (common, common),
                         "%s/hooks:%s/hooks:ro" % (common, common),
                         "%s/worktrees/%s:%s/worktrees/%s" % (common, name, common, name),
                         "%s/%s:/src/%s" % (self.workspace, name, name),
                         "%s/%s/.git:/src/%s/.git:ro" % (self.workspace, name, name)):
                self.assertIn(spec, mounted)
        other = "%s/worktrees/api1" % self.common["api"]
        self.assertIn("%s:%s:ro" % (other, other), mounted)

    def assert_told_repos_under(self, argv, under):
        value = "%s=%s" % (WORKSPACE_REPOS_ENV, REPOS_JSON % (under, under))
        self.assertEqual(argv[argv.index(value) - 1], "-e")

    def test_a_project_tong_is_told_its_repos_under_its_first_workspace_mount(self):
        started = self._started(["workspace:/src", "workspace:/mirror:ro"], project=True)
        self.assert_told_repos_under(started, "/src")

    def test_the_anvil_is_told_its_repos_under_its_start_directory(self):
        self._started(["docker-socket"])
        self.assert_told_repos_under(self.anvil_argv, "/workspace")
        slug = ANVIL_ARGV[:2] + ["-w", "/repos/acme-shop"] + ANVIL_ARGV[2:]
        self._started(["docker-socket"], anvil_cmd=slug)
        self.assert_told_repos_under(self.anvil_argv, "/repos/acme-shop")

    def test_a_run_tong_is_told_its_repos_under_its_workspace_mount(self):
        docker = FakeDocker()
        self._run_tool(docker, self.workspace, mounts=["workspace:/code"], project=True)
        self.assert_told_repos_under(docker.run_argvs[0], "/code")

    def test_the_repos_come_in_the_org_files_order(self):
        root = self.path("store")
        self.write_project(root, {"web": self.path("web"), "api": self.path("api")})
        self.workspace = self.add_workspace(root, "ws", ("api", "web"))
        docker = FakeDocker()
        self._run_tool(docker, self.workspace, project=True)
        self.assertIn('%s=[{"name":"web","path":"/workspace/web"},{"name":"api",'
                      '"path":"/workspace/api"}]' % WORKSPACE_REPOS_ENV, docker.run_argvs[0])

    def test_a_tong_not_mounting_the_workspace_is_not_told_of_the_repos(self):
        for extra in ({}, {"project": True}):
            started = " ".join(self._started(["docker-socket"], **extra))
            self.assertNotIn(WORKSPACE_REPOS_ENV, started, extra)

    def test_a_read_only_project_tong_gets_only_read_only_mounts(self):
        mounted = self._mounted(["workspace:ro"], project=True)
        self.assertIn("%s:/workspace:ro" % self.workspace, mounted)
        self.assertIn("%s/api/.git:/workspace/api/.git:ro" % self.workspace, mounted)
        self.assertEqual([spec for spec in mounted if not spec.endswith(":ro")], [])

    def test_only_a_tong_declaring_project_mode_is_handed_the_workspace(self):
        with self.assertRaisesRegex(launcher.OrchestrationError, "no workspace path"):
            self._started(["workspace"])
        self.assertNotIn(tongs.WORKSPACE_HOST_ENV,
                         " ".join(self._started(["docker-socket"])))
        self.assertIn("%s=%s" % (tongs.WORKSPACE_HOST_ENV, self.workspace),
                      self._started(["docker-socket"], project=True))

    def test_only_tongs_mounting_it_without_project_mode_are_left_out(self):
        base = {"lifecycle": "session", "image": "x", "interface": {"kind": "none"},
                "readiness": {"mode": "none"}}
        merged = {name: {"definition": dict(base, **extra), "source": tongs.USER}
                  for name, extra in (
                      ("plain", {"mounts": ["workspace"]}),
                      ("off", {"mounts": ["workspace:ro"], "project": False}),
                      ("served", {"mounts": ["workspace"], "project": True}),
                      ("socket", {"mounts": ["docker-socket"]}),
                      ("bad", {"mounts": ["workspace"], "project": "yes"}))}
        startable, reasons = launcher.leave_out_unsourced_tongs(
            merged, None, ("/ws/api",))
        self.assertEqual(sorted(startable), ["bad", "served", "socket"])
        self.assertEqual(reasons, [NOT_PROJECT % "off", NOT_PROJECT % "plain"])
        self.assertEqual(launcher.leave_out_unsourced_tongs(merged, None), (merged, []))

    def test_a_project_run_tong_mounts_the_workspace_and_starts_in_cwds_place(self):
        src = os.path.join(self.workspace, "web", "src")
        os.makedirs(src)
        repos = tuple(os.path.join(self.workspace, name) for name in ("api", "web"))
        guarded = launcher.orchestrate.gitguard.build_mounts(
            self.workspace, ["/workspace"], repos=repos)
        docker = FakeDocker()
        self._run_tool(docker, src, project=True)
        argv = docker.run_argvs[0]
        self.assertEqual(argv[argv.index("-w") + 1], "/workspace/web/src")
        mounted = _mounted(argv)
        self.assertEqual(mounted, ["%s:/workspace" % self.workspace] + guarded)
        self.assertIn("%s/web/.git:/workspace/web/.git:ro" % self.workspace, mounted)

    def test_a_read_only_project_run_tong_at_the_root_gets_only_read_only_mounts(self):
        docker = FakeDocker()
        self._run_tool(docker, self.workspace, mounts=["workspace:/src:ro"], project=True)
        argv = docker.run_argvs[0]
        self.assertEqual(argv[argv.index("-w") + 1], "/src")
        mounted = _mounted(argv)
        self.assertIn("%s:/src:ro" % self.workspace, mounted)
        self.assertIn("%s/api/.git:/src/api/.git:ro" % self.workspace, mounted)
        self.assertEqual([spec for spec in mounted if not spec.endswith(":ro")], [])

    def test_a_run_tong_not_declaring_project_mode_is_refused(self):
        docker = FakeDocker()
        with self.assertRaises(launcher.OrchestrationError) as caught:
            self._run_tool(docker, self.workspace)
        self.assertEqual(str(caught.exception), NOT_PROJECT % "tool")
        self.assertEqual(docker.calls, [])


RUN_TOOL = {"lifecycle": "run", "image": "tool", "entrypoint": ["/bin/tool"],
            "command": ["--help"]}


class RunTongTests(unittest.TestCase):
    """run_tong: one `run` tong in the foreground, removed on every way out."""

    def _run(self, docker, defn=RUN_TOOL, args=(), workspace=None, cwd=None,
             tty=False, deliver_error=None, make_channel=None, launch_id="ab12",
             resolver=None):
        @contextlib.contextmanager
        def guard():
            docker.calls.append("guard-enter")
            yield
            docker.calls.append("guard-exit")

        class Channel:
            def __init__(self, _docker, container):
                self.container = container

            def deliver(self, payload):
                docker.calls.append(("deliver", self.container, payload))
                if deliver_error is not None:
                    raise deliver_error

        return launcher.run_tong(
            "tool", defn, list(args), docker=docker,
            resolver=resolver or launcher.make_secret_resolver(ECHO_PROVIDERS),
            workspace=workspace, cwd=cwd, volume_scope=None,
            tty=tty, launch_id=launch_id,
            make_channel=make_channel or Channel, teardown_guard=guard,
        )

    CONTAINER = "swarmforge-run-tool-ab12"

    def test_creates_attachable_starts_and_removes_passing_the_exit_code_through(self):
        docker = FakeDocker(anvil_rc=3)
        self.assertEqual(self._run(docker), 3)
        c = self.CONTAINER
        self.assertEqual(docker.calls, [("create", c), ("start_attached", c), ("wait", c),
                                        "guard-enter", ("rm_force", c), "guard-exit"])
        (argv,) = docker.run_argvs
        self.assertEqual(argv[:5], ["docker", "create", "-i", "--name", c])
        self.assertIn("%s=tool" % tongs.LABEL_TONG_NAME, argv)
        self.assertIn("%s=ab12" % tongs.LABEL_RUN_LAUNCH, argv)
        for absent in ("-t", "--network", "--network-alias", "-w"):
            self.assertNotIn(absent, argv)
        self.assertEqual(argv[-2:], ["tool", "--help"])

    def test_a_host_user_tong_runs_as_the_launcher_or_as_rootless_root(self):
        # Rootless container root already is the invoking user; a host uid would map elsewhere.
        for options, expected in (((), "1234:99"), (("rootless",), "0:0")):
            docker = FakeDocker(security_options=options)
            with mock.patch.object(os, "getuid", return_value=1234), \
                    mock.patch.object(os, "getgid", return_value=99):
                self._run(docker, defn=dict(RUN_TOOL, user="host"))
            argv = docker.run_argvs[0]
            self.assertEqual(argv[argv.index("--user") + 1], expected, options)
            self.assertEqual(docker.calls.count(("security_options",)), 1)

    def test_a_host_user_tong_is_refused_under_userns_remap(self):
        docker = FakeDocker(security_options=("seccomp", "userns"))
        with self.assertRaisesRegex(launcher.OrchestrationError, "tool.*remaps user"):
            self._run(docker, defn=dict(RUN_TOOL, user="host"))
        self.assertEqual(docker.run_argvs, [])

    def test_a_terminal_gets_a_tty(self):
        docker = FakeDocker()
        self._run(docker, tty=True)
        self.assertEqual(docker.run_argvs[0][:3], ["docker", "create", "-it"])

    def test_args_replace_the_command_and_keep_the_entrypoint(self):
        docker = FakeDocker()
        self._run(docker, args=["plan", "-x"])
        argv = docker.run_argvs[0]
        self.assertEqual(argv[argv.index("--entrypoint") + 1], "/bin/tool")
        self.assertEqual(argv[-3:], ["tool", "plan", "-x"])

    def test_secrets_are_delivered_after_the_start_and_args_reach_the_wrapper(self):
        docker = FakeDocker(image_config=(["app"], ["serve"]))
        defn = {"lifecycle": "run", "image": "tool", "env": {"TOKEN": "${secret:echo:s3cr3t}"}}
        self._run(docker, defn=defn, args=["plan"])
        c = self.CONTAINER
        self.assertEqual([call[0] for call in docker.calls if isinstance(call, tuple)],
                         ["create", "start_attached", "container_status", "deliver",
                          "wait", "rm_force"])
        self.assertIn("s3cr3t", docker.calls[3][2])
        argv = docker.run_argvs[0]
        self.assertNotIn("s3cr3t", " ".join(argv))
        self.assertEqual(argv[argv.index("--entrypoint") + 1], "/bin/sh")
        self.assertEqual(argv[-2:], ["app", "plan"])
        self.assertIn(("rm_force", c), docker.calls)

    def test_resolver_forgets_outputs_before_the_tong_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            providers, runs = _counting_mint(tmp)
            resolver = launcher.make_secret_resolver(providers)

            class ResolvesAtStart(FakeDocker):
                def start_attached(self, container, on_start=None):
                    resolver("mint", "deploy", "A")
                    return super().start_attached(container, on_start)

            defn = dict(RUN_TOOL, env={"TOKEN": "${secret:mint:deploy#A}"})
            self._run(ResolvesAtStart(), defn=defn, resolver=resolver)
            with open(runs, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "xx")

    def test_args_keep_the_image_entrypoint_when_none_is_declared(self):
        docker = FakeDocker()
        self._run(docker, defn={"lifecycle": "run", "image": "tool", "command": ["--help"]},
                  args=["plan"])
        argv = docker.run_argvs[0]
        self.assertNotIn("--entrypoint", argv)
        self.assertEqual(argv[-2:], ["tool", "plan"])

    def _deliver_after(self, statuses):
        c = self.CONTAINER
        docker = FakeDocker()
        docker.statuses[c] = list(statuses)
        defn = dict(RUN_TOOL, env={"TOKEN": "${secret:echo:x}"})
        self._run(docker, defn=defn, make_channel=launcher.SecretChannel)
        return [call for call in docker.calls if call[0] in ("container_status", "exec_stdin")]

    def test_delivery_waits_for_a_created_container_to_run(self):
        c = self.CONTAINER
        self.assertEqual(self._deliver_after(["created", "running"]),
                         [("container_status", c), ("container_status", c), ("exec_stdin", c)])

    def test_an_exited_container_fails_without_delivery(self):
        with self.assertRaisesRegex(launcher.OrchestrationError, "status: exited"):
            self._deliver_after(["exited"])

    def test_secret_wrapper_keeps_the_command_without_args(self):
        docker = FakeDocker(image_config=(["app"], ["serve"]))
        defn = {"lifecycle": "run", "image": "tool", "env": {"TOKEN": "${secret:echo:x}"}}
        self._run(docker, defn=defn)
        self.assertEqual(docker.run_argvs[0][-2:], ["app", "serve"])

    def test_failed_delivery_removes_the_container_and_reraises(self):
        docker = FakeDocker()
        defn = dict(RUN_TOOL, env={"TOKEN": "${secret:echo:x}"})
        with self.assertRaises(launcher.OrchestrationError):
            self._run(docker, defn=defn, deliver_error=launcher.OrchestrationError("no"))
        self.assertNotIn(("wait", self.CONTAINER), docker.calls)
        # Removed before re-raising, so the attached client sees its stream end.
        self.assertEqual(docker.calls[4:7], ["guard-enter", ("rm_force", self.CONTAINER),
                                             "guard-exit"])
        self.assertEqual(docker.calls[-2:], [("rm_force", self.CONTAINER), "guard-exit"])

    def test_failed_create_or_connect_still_removes_the_container(self):
        def fail(*_args, **_kwargs):
            raise launcher.DockerError("boom")

        for step in ("create", "network_connect"):
            docker = FakeDocker()
            setattr(docker, step, fail)
            with self.assertRaises(launcher.DockerError):
                self._run(docker, defn=dict(RUN_TOOL, networks=["a", "b"]))
            self.assertEqual(docker.calls[-3:], ["guard-enter", ("rm_force", self.CONTAINER),
                                                 "guard-exit"])

    def test_an_empty_launch_id_is_refused(self):
        docker = FakeDocker()
        with self.assertRaises(ValueError):
            self._run(docker, launch_id="")
        self.assertEqual(docker.calls, [])

    def test_interrupts_remove_the_container(self):
        for error in (KeyboardInterrupt(), launcher.TerminationSignal(signal.SIGTERM)):
            docker = FakeDocker()
            docker.wait_error = error
            with self.assertRaises(type(error)):
                self._run(docker)
            self.assertEqual(docker.calls[-2:], [("rm_force", self.CONTAINER), "guard-exit"])

    def test_first_network_at_create_and_the_rest_connected_before_start(self):
        docker = FakeDocker()
        self._run(docker, defn=dict(RUN_TOOL, networks=["a", "b"]))
        argv = docker.run_argvs[0]
        self.assertEqual(argv[argv.index("--network") + 1], "a")
        self.assertEqual(docker.calls[1], ("network_connect", "b", self.CONTAINER, ()))

    def test_refused_definition_creates_nothing(self):
        docker = FakeDocker()
        with self.assertRaises(launcher.OrchestrationError):
            self._run(docker, defn=dict(RUN_TOOL, mounts=["tmux-socket"]))
        self.assertEqual(docker.calls, [])

    def _workdir(self, cwd_of, mounts=("workspace",)):
        """The `-w` a workspace tong gets for the cwd `cwd_of(tmp, workspace)` picks."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        workspace = os.path.join(tmp, "ws")
        os.makedirs(os.path.join(workspace, "infra", "net"))
        os.makedirs(os.path.join(tmp, "ws-other"))
        docker = FakeDocker()
        with mock.patch.object(launcher.orchestrate.gitguard, "build_mounts",
                               return_value=["/g/.git:/g/.git"]):
            self._run(docker, defn=dict(RUN_TOOL, mounts=list(mounts)),
                      workspace=workspace, cwd=cwd_of(tmp, workspace))
        argv = docker.run_argvs[0]
        self.assertTrue(any(spec.startswith("/g/.git:/g/.git") for spec in argv))
        return argv[argv.index("-w") + 1] if "-w" in argv else None

    def test_cwd_maps_under_the_workspace_mount(self):
        self.assertEqual(self._workdir(lambda tmp, ws: ws), "/workspace")
        self.assertEqual(self._workdir(lambda tmp, ws: os.path.join(ws, "infra", "net")),
                         "/workspace/infra/net")
        self.assertEqual(self._workdir(lambda tmp, ws: os.path.join(ws, "infra"),
                                       mounts=("workspace:/src:ro",)), "/src/infra")

    def test_an_unreadable_git_dir_is_reported_only_for_the_mounting_tong(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        os.makedirs(os.path.join(tmp, ".git"))
        for defn, expected in ((dict(RUN_TOOL, mounts=["workspace"]), 1), (RUN_TOOL, 0)):
            with mock.patch.object(tongs, "warn") as warn:
                self._run(FakeDocker(), defn=defn, workspace=tmp, cwd=tmp)
            self.assertEqual(len(warn.call_args_list), expected)
            for call in warn.call_args_list:
                self.assertTrue(call.args[0].startswith("tong 'tool': "), call.args[0])
                self.assertIn("git would not read it", call.args[0])

    def test_cwd_outside_the_workspace_sets_no_workdir(self):
        self.assertIsNone(self._workdir(lambda tmp, ws: os.path.join(tmp, "ws-other")))
        self.assertIsNone(self._workdir(lambda tmp, ws: tmp))

    def test_cwd_through_a_symlink_resolves_before_mapping(self):
        def linked(tmp, ws):
            os.symlink(os.path.join(ws, "infra"), os.path.join(tmp, "link"))
            return os.path.join(tmp, "link", "net")

        def escaping(tmp, ws):
            os.symlink(os.path.join(tmp, "ws-other"), os.path.join(ws, "out"))
            return os.path.join(ws, "out")

        self.assertEqual(self._workdir(linked), "/workspace/infra/net")
        self.assertIsNone(self._workdir(escaping))


if __name__ == "__main__":
    unittest.main(verbosity=2)
