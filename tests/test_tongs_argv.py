#!/usr/bin/env python3
"""Unit tests for swarmforge.tongs.argv. Run: python3 tests/test_tongs_argv.py"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the launcher's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# `python3 -m unittest tests.<module>` does not put this directory on the path.
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge import tongs

from tongs_fixtures import NONE_TONG, PORT_TONG, def_of


ANVIL_ARGV = [
    "docker", "run", "-it", "--rm", "--name", "claude-proj",
    "--network", "user-net",
    "-e", "TZ=Etc/UTC",
    "-v", "/home/me/proj:/workspace",
    "claude-code:local",
    "--harness-arg",
]


class DockerArgvTests(unittest.TestCase):
    def test_shared_container_name_sanitizes_and_prefixes(self):
        self.assertEqual(tongs.shared_container_name("ollama"), "swarmforge-shared-ollama")
        self.assertEqual(tongs.shared_container_name("my tong/x"), "swarmforge-shared-my-tong-x")

    def test_shared_container_name_scope_partitions_identical_names(self):
        a = tongs.shared_container_name("asana", scope="acme-1a2b3c4d")
        b = tongs.shared_container_name("asana", scope="globex-9f8e7d6c")
        self.assertEqual(a, "swarmforge-shared-acme-1a2b3c4d-asana")
        self.assertEqual(b, "swarmforge-shared-globex-9f8e7d6c-asana")
        self.assertNotEqual(a, b)
        self.assertEqual(
            tongs.shared_container_name("asana"), "swarmforge-shared-asana"
        )

    def test_unscoped_shared_network_name_is_the_bare_prefix(self):
        self.assertEqual(tongs.shared_network_name(), "swarmforge-shared-net")

    def test_shared_network_name_is_scope_prefixed(self):
        self.assertEqual(
            tongs.shared_network_name("acme-1a2b3c4d"),
            "swarmforge-shared-net-acme-1a2b3c4d",
        )

    def test_org_scope_token_none_without_org_dir(self):
        self.assertIsNone(tongs.org_scope_token(None))
        self.assertIsNone(tongs.org_scope_token(""))

    def test_org_scope_token_stable_across_path_spellings_and_distinct_per_org(self):
        acme = tongs.org_scope_token("/home/me/orgs/acme/.swarmforge/tongs")
        acme_again = tongs.org_scope_token("/home/me/orgs/acme/.swarmforge/tongs/")
        acme_dotted = tongs.org_scope_token("/home/me/orgs/acme/./.swarmforge/tongs")
        globex = tongs.org_scope_token("/home/me/orgs/globex/.swarmforge/tongs")
        self.assertEqual(acme, acme_again)
        self.assertEqual(acme, acme_dotted)
        self.assertNotEqual(acme, globex)

    def test_org_scope_token_prefixes_the_org_root_for_docker_ps(self):
        token = tongs.org_scope_token("/home/me/orgs/acme/.swarmforge/tongs")
        self.assertTrue(token.startswith("acme-"), token)

    def test_session_container_name_carries_session_launch_and_sanitizes(self):
        self.assertEqual(tongs.session_container_name("claude-proj", "github", "ab12"),
                         "claude-proj-ab12-github")
        self.assertEqual(tongs.session_container_name("claude-proj", "my tong/x", "ab12"),
                         "claude-proj-ab12-my-tong-x")

    def test_session_container_name_empty_token_has_no_trailing_dash(self):
        # A trailing dash would collide with every other empty-sanitizing name.
        self.assertEqual(tongs.session_container_name("sess", "@@@", "ab12"), "sess-ab12")

    def test_two_launches_of_one_handle_get_distinct_tong_names(self):
        self.assertNotEqual(tongs.session_container_name("sess", "github", "0a1b2c3d"),
                            tongs.session_container_name("sess", "github", "4e5f6a7b"))

    def test_launch_id_is_short_hex(self):
        launch_id = tongs.new_launch_id()
        self.assertEqual(len(launch_id), tongs.LAUNCH_ID_LENGTH)
        int(launch_id, 16)

    def test_session_label_flags_name_the_handle_and_launch(self):
        self.assertEqual(tongs.session_label_flags("sess", "ab12"), [
            "--label", "%s=sess" % tongs.LABEL_SESSION_HANDLE,
            "--label", "%s=ab12" % tongs.LABEL_SESSION_LAUNCH,
        ])

    def test_run_argv_carries_the_given_label_flags(self):
        flags = tongs.session_label_flags("sess", "ab12")
        argv = tongs.tong_run_argv("g", def_of(NONE_TONG), container_name="c",
                                   network="n", alias="g", label_flags=flags)
        start = argv.index(flags[0], argv.index("%s=g" % tongs.LABEL_TONG_NAME))
        self.assertEqual(argv[start:start + len(flags)], flags)
        self.assertLess(start, argv.index(def_of(NONE_TONG)["image"]))

    def test_resource_flags_memory(self):
        self.assertEqual(tongs.tong_resource_flags({"resources": {"memory": "512m"}}), ["--memory", "512m"])

    def test_resource_flags_gpus_passed_through_verbatim(self):
        for declared, flag in (("all", "all"), (2, "2"), ('"device=0,1"', '"device=0,1"')):
            with self.subTest(gpus=declared):
                self.assertEqual(
                    tongs.tong_resource_flags({"resources": {"gpus": declared}}),
                    ["--gpus", flag],
                )

    def test_resource_flags_memory_and_gpus_together(self):
        flags = tongs.tong_resource_flags({"resources": {"memory": "8g", "gpus": "all"}})
        self.assertEqual(flags, ["--memory", "8g", "--gpus", "all"])

    def test_resource_flags_unusable_gpus_raises(self):
        with self.assertRaises(ValueError):
            tongs.tong_resource_flags({"resources": {"gpus": 0}})

    def test_resource_flags_absent_is_empty(self):
        self.assertEqual(tongs.tong_resource_flags({}), [])

    def test_resource_flags_ignores_unknown_keys(self):
        self.assertEqual(tongs.tong_resource_flags({"resources": {"cpus": 2}}), [])

    def test_resource_flags_non_mapping_raises(self):
        with self.assertRaises(ValueError):
            tongs.tong_resource_flags({"resources": "512m"})

    def test_run_argv_port_tong_full_shape(self):
        argv = tongs.tong_run_argv(
            "pg", def_of(PORT_TONG),
            container_name="ctr-pg", network="net", alias="pg",
            env={"PGDATA": "/data"}, label_hash="h0",
        )
        self.assertEqual(argv[:5], ["docker", "run", "-d", "--name", "ctr-pg"])
        self.assertIn("--network", argv)
        self.assertEqual(argv[argv.index("--network") + 1], "net")
        self.assertIn("--network-alias", argv)
        self.assertEqual(argv[argv.index("--network-alias") + 1], "pg")
        self.assertIn("swarmforge.tong.name=pg", argv)
        self.assertIn("swarmforge.tong.config-hash=h0", argv)
        self.assertIn("PGDATA=/data", argv)
        self.assertEqual(argv[-1], "postgres:16")

    def test_run_argv_emits_canonical_alias_then_declared_extras_in_order(self):
        defn = def_of(PORT_TONG)
        defn["interface"]["aliases"] = ["api", "local.example.test"]
        argv = tongs.tong_run_argv(
            "pg", defn, container_name="ctr-pg", network="net", alias="pg",
        )
        flagged = [argv[i + 1] for i, part in enumerate(argv) if part == "--network-alias"]
        self.assertEqual(flagged, ["pg", "api", "local.example.test"])

    def test_run_argv_alias_flags_unchanged_without_extras(self):
        argv = tongs.tong_run_argv(
            "pg", def_of(PORT_TONG), container_name="ctr-pg", network="net", alias="pg",
        )
        self.assertEqual(argv.count("--network-alias"), 1)

    def test_run_argv_does_not_repeat_an_extra_matching_the_canonical(self):
        defn = def_of(PORT_TONG)
        defn["interface"]["aliases"] = ["pg", "api"]
        argv = tongs.tong_run_argv(
            "pg", defn, container_name="ctr-pg", network="net", alias="pg",
        )
        flagged = [argv[i + 1] for i, part in enumerate(argv) if part == "--network-alias"]
        self.assertEqual(flagged, ["pg", "api"])

    def test_run_argv_non_network_facing_omits_alias(self):
        argv = tongs.tong_run_argv(
            "watcher", def_of(NONE_TONG),
            container_name="ctr", network="net", alias="watcher",
        )
        self.assertNotIn("--network-alias", argv)

    def test_run_argv_mounts_and_resources(self):
        defn = def_of(NONE_TONG)
        defn["mounts"] = ["workspace:ro"]
        defn["resources"] = {"memory": "256m"}
        argv = tongs.tong_run_argv(
            "w", defn, container_name="c", network="n", alias="w", workspace="/ws",
        )
        self.assertIn("/ws:/workspace:ro", argv)
        self.assertIn("--memory", argv)
        self.assertEqual(argv[argv.index("--memory") + 1], "256m")

    def test_run_argv_gpus_precede_the_image(self):
        defn = def_of(PORT_TONG)
        defn["resources"] = {"gpus": "all"}
        argv = tongs.tong_run_argv(
            "pg", defn, container_name="ctr-pg", network="net", alias="pg",
        )
        flag = argv.index("--gpus")
        self.assertEqual(argv[flag + 1], "all")
        self.assertLess(flag, argv.index("postgres:16"))
        self.assertEqual(argv[-1], "postgres:16")

    def test_run_argv_mount_target_is_workspace_unless_declared(self):
        def argv_for(mounts):
            defn = def_of(NONE_TONG)
            defn["mounts"] = mounts
            return tongs.tong_run_argv(
                "w", defn, container_name="c", network="n", alias="w", workspace="/ws",
            )

        default = argv_for(["workspace"])
        self.assertEqual(default[default.index("-v") + 1], "/ws:/workspace")

        declared = argv_for(["workspace:/work:rw"])
        self.assertEqual(declared[declared.index("-v") + 1], "/ws:/work:rw")
        self.assertEqual(
            [part for part in declared if part != "/ws:/work:rw"],
            [part for part in default if part != "/ws:/workspace"],
        )

    def test_run_argv_names_a_volume_after_the_tong_and_its_scope(self):
        defn = def_of(NONE_TONG)
        defn["mounts"] = ["volume:models:/root/.ollama"]
        for scope in ((tongs.LOCAL_VOLUME_SCOPE, None),
                      (tongs.ORG_VOLUME_SCOPE, "/orgs/acme/.swarmforge/tongs")):
            argv = tongs.tong_run_argv(
                "ollama", defn, container_name="c", network="n", alias="ollama",
                volume_scope=scope,
            )
            self.assertEqual(
                [argv[i + 1] for i, part in enumerate(argv) if part == "-v"],
                [tongs.tong_volume_name("ollama", "models", scope) + ":/root/.ollama"],
                scope,
            )

    def test_run_argv_extra_mount_specs_follow_definition_mounts(self):
        defn = def_of(NONE_TONG)
        defn["mounts"] = ["workspace"]
        argv = tongs.tong_run_argv(
            "w", defn, container_name="c", network="n", alias="w", workspace="/ws",
            extra_mount_specs=["/ws/.git/config:/workspace/.git/config:ro"],
        )
        mounted = [argv[i + 1] for i, part in enumerate(argv) if part == "-v"]
        self.assertEqual(
            mounted,
            ["/ws:/workspace", "/ws/.git/config:/workspace/.git/config:ro"],
        )

    def test_run_argv_refuses_a_volume_over_an_extra_mount(self):
        defn = def_of(NONE_TONG)
        defn["mounts"] = ["workspace", "volume:v:/home"]
        with self.assertRaisesRegex(ValueError, "mounted alongside the workspace"):
            tongs.tong_run_argv(
                "w", defn, container_name="c", network="n", alias="w", workspace="/ws",
                extra_mount_specs=["/home/u/repo/.git:/home/u/repo/.git"],
                volume_scope=(tongs.LOCAL_VOLUME_SCOPE, None),
            )

    def test_run_argv_without_extra_mount_specs_is_unchanged(self):
        defn = def_of(NONE_TONG)
        defn["mounts"] = ["workspace"]
        with_none = tongs.tong_run_argv(
            "w", defn, container_name="c", network="n", alias="w", workspace="/ws",
            extra_mount_specs=None,
        )
        omitted = tongs.tong_run_argv(
            "w", defn, container_name="c", network="n", alias="w", workspace="/ws",
        )
        self.assertEqual(with_none, omitted)

    def test_run_argv_secret_injection_mounts_tmpfs_wraps_entrypoint(self):
        entrypoint, command = tongs.secret_inject_argv(["node", "server.js"])
        argv = tongs.tong_run_argv(
            "g", def_of(NONE_TONG), container_name="c", network="n", alias="g",
            secret_channel=True, entrypoint=entrypoint, command=command,
        )
        self.assertEqual(
            argv[argv.index("--entrypoint") + 1], "/bin/sh"
        )
        self.assertEqual(argv[argv.index("--tmpfs") + 1],
                         "/run/swarmforge:rw,nosuid,nodev,noexec,mode=1777")
        self.assertNotIn("-v", argv)  # no host bind backs the secret channel
        image = def_of(NONE_TONG)["image"]
        self.assertEqual(argv[argv.index(image) + 1 :], command)

    def test_run_argv_without_secrets_omits_entrypoint_and_tmpfs(self):
        argv = tongs.tong_run_argv(
            "g", def_of(NONE_TONG), container_name="c", network="n", alias="g",
        )
        self.assertNotIn("--entrypoint", argv)
        self.assertNotIn("--tmpfs", argv)
        self.assertNotIn("secret-env", " ".join(argv))
        self.assertEqual(argv[-1], def_of(NONE_TONG)["image"])

    def test_run_argv_without_secrets_applies_declared_command(self):
        defn = def_of(PORT_TONG)
        defn["command"] = ["redis-server", "--port", "5002"]
        argv = tongs.tong_run_argv(
            "r", defn, container_name="c", network="n", alias="r",
        )
        image = defn["image"]
        self.assertEqual(argv[argv.index(image) + 1 :], ["redis-server", "--port", "5002"])
        self.assertNotIn("--entrypoint", argv)  # command: alone keeps the image entrypoint

    def test_run_argv_without_secrets_applies_declared_entrypoint(self):
        defn = def_of(NONE_TONG)
        defn["entrypoint"] = ["/bin/tini", "--"]
        defn["command"] = ["serve"]
        argv = tongs.tong_run_argv(
            "w", defn, container_name="c", network="n", alias="w",
        )
        self.assertEqual(argv[argv.index("--entrypoint") + 1], "/bin/tini")
        image = defn["image"]
        self.assertEqual(argv[argv.index(image) + 1 :], ["--", "serve"])

    def test_declared_run_override_command_only(self):
        self.assertEqual(
            tongs.declared_run_override({"command": ["redis-server", "--port", "5002"]}),
            (None, ["redis-server", "--port", "5002"]),
        )

    def test_declared_run_override_entrypoint_leads_trailing_args(self):
        self.assertEqual(
            tongs.declared_run_override({"entrypoint": ["/bin/tini", "--"], "command": ["serve"]}),
            ("/bin/tini", ["--", "serve"]),
        )

    def test_declared_run_override_none_leaves_image_defaults(self):
        self.assertEqual(tongs.declared_run_override({}), (None, []))

    def test_run_argv_does_not_emit_empty_hash_label(self):
        argv = tongs.tong_run_argv("g", def_of(NONE_TONG), container_name="c", network="n", alias="g")
        self.assertNotIn("swarmforge.tong.config-hash=", " ".join(argv))

    def test_run_container_name_carries_the_launch(self):
        self.assertEqual(tongs.run_container_name("my tool", "ab12"), "swarmforge-run-my-tool-ab12")
        self.assertEqual(tongs.run_container_name("@@@", "ab12"), "swarmforge-run-ab12")

    def test_run_argv_defaults_to_a_detached_run(self):
        argv = tongs.tong_run_argv("g", def_of(NONE_TONG), container_name="c", network="n", alias="g")
        self.assertEqual(argv[:3], ["docker", "run", "-d"])
        self.assertNotIn("-w", argv)
        self.assertNotIn(tongs.LABEL_RUN_LAUNCH, " ".join(argv))

    def test_foreground_run_argv_creates_attachable(self):
        for attach in ("i", "it"):
            argv = tongs.tong_run_argv(
                "g", def_of(NONE_TONG), container_name="c", network=None, alias=None,
                attach=attach, run_launch_id="ab12", workdir="/workspace/infra",
            )
            self.assertEqual(argv[:5], ["docker", "create", "-" + attach, "--name", "c"])
            self.assertNotIn("-d", argv)
            self.assertNotIn("--network", argv)
            self.assertIn("%s=ab12" % tongs.LABEL_RUN_LAUNCH, argv)
            self.assertIn("%s=g" % tongs.LABEL_TONG_NAME, argv)
            self.assertEqual(argv[argv.index("-w") + 1], "/workspace/infra")

    def test_user_host_tong_runs_as_the_given_host_user(self):
        defn = dict(def_of(NONE_TONG), user="host")
        argv = tongs.tong_run_argv("g", defn, container_name="c", network=None,
                                   alias=None, host_user="1000:100")
        self.assertEqual(argv[argv.index("--user") + 1], "1000:100")
        self.assertLess(argv.index("--user"), argv.index(defn["image"]))

    def test_user_flag_needs_both_the_field_and_a_host_user(self):
        cases = ((def_of(NONE_TONG), "1000:100"),
                 (dict(def_of(NONE_TONG), user="host"), None))
        for defn, host_user in cases:
            argv = tongs.tong_run_argv("g", defn, container_name="c", network=None,
                                       alias=None, host_user=host_user)
            self.assertNotIn("--user", argv, (defn, host_user))

    def test_unknown_attach_mode_is_refused(self):
        with self.assertRaises(ValueError):
            tongs.tong_run_argv("g", def_of(NONE_TONG), container_name="c", network=None,
                                alias=None, attach="t")

    def test_run_argv_injects_workspace_host_path_for_socket_tong(self):
        # The broker bind-mounts the workspace into the workers it spawns.
        defn = def_of(NONE_TONG)
        defn["mounts"] = ["docker-socket"]
        argv = tongs.tong_run_argv(
            "broker", defn, container_name="c", network="n", alias="broker",
            workspace="/host/ws",
        )
        self.assertIn("SWARMFORGE_WORKSPACE_HOST_PATH=/host/ws", argv)

    def test_run_argv_omits_workspace_host_path_for_non_socket_tong(self):
        defn = def_of(NONE_TONG)
        defn["mounts"] = ["workspace:ro"]
        argv = tongs.tong_run_argv(
            "w", defn, container_name="c", network="n", alias="w", workspace="/host/ws",
        )
        self.assertNotIn("SWARMFORGE_WORKSPACE_HOST_PATH", " ".join(argv))

    def test_run_argv_omits_workspace_host_path_when_workspace_unknown(self):
        defn = def_of(NONE_TONG)
        defn["mounts"] = ["docker-socket"]
        argv = tongs.tong_run_argv("broker", defn, container_name="c", network="n", alias="broker")
        self.assertNotIn("SWARMFORGE_WORKSPACE_HOST_PATH", " ".join(argv))

    def test_run_argv_launcher_workspace_host_path_wins(self):
        defn = def_of(NONE_TONG)
        defn["mounts"] = ["docker-socket"]
        argv = tongs.tong_run_argv(
            "broker", defn, container_name="c", network="n", alias="broker",
            env={"SWARMFORGE_WORKSPACE_HOST_PATH": "/"}, workspace="/host/ws",
        )
        self.assertIn("SWARMFORGE_WORKSPACE_HOST_PATH=/host/ws", argv)
        self.assertNotIn("SWARMFORGE_WORKSPACE_HOST_PATH=/", argv)

    def test_run_argv_omits_workspace_host_path_for_shared_socket_tong(self):
        # A shared broker is reused across sessions, so no session's path may reach it.
        defn = def_of(NONE_TONG)
        defn["mounts"] = ["docker-socket"]
        defn["lifecycle"] = "shared"
        argv = tongs.tong_run_argv(
            "broker", defn, container_name="c", network="n", alias="broker",
            workspace="/host/ws",
        )
        self.assertNotIn("SWARMFORGE_WORKSPACE_HOST_PATH", " ".join(argv))

    def _tmux_argv(self, env=None, mounts=("tmux-socket",), lifecycle="session",
                   tmux="/tmp/tmux-1000/default,4242,3", tmux_pane="%7",
                   session_handle="claude-proj", **launcher_paths):
        defn = def_of(NONE_TONG)
        defn["mounts"] = list(mounts)
        defn["lifecycle"] = lifecycle
        tmux_server = tongs.resolve_tmux_server(tmux, tmux_pane) if tmux else None
        return tongs.tong_run_argv(
            "spawner", defn, container_name="c", network="n", alias="spawner",
            env=env, workspace="/host/ws",
            tmux_server=tmux_server, session_handle=session_handle, **launcher_paths,
        )

    def test_run_argv_tmux_tong_gets_the_launcher_host_paths(self):
        argv = self._tmux_argv(env={
            "SWARMFORGE_BIN_HOST_PATH": "/evil", "SWARMFORGE_REPOSITORY_HOST_PATH": "/",
        }, swarmforge_bin="/sf/bin/swarmforge", repository_root="/home/me/repo")
        self.assertIn("SWARMFORGE_BIN_HOST_PATH=/sf/bin/swarmforge", argv)
        self.assertIn("SWARMFORGE_REPOSITORY_HOST_PATH=/home/me/repo", argv)
        self.assertNotIn("SWARMFORGE_BIN_HOST_PATH=/evil", argv)
        self.assertNotIn("SWARMFORGE_REPOSITORY_HOST_PATH=/", argv)

    def test_run_argv_tmux_tong_outside_a_clone_root_gets_no_repository(self):
        argv = self._tmux_argv(env={"SWARMFORGE_REPOSITORY_HOST_PATH": "/"},
                               swarmforge_bin="/sf/bin/swarmforge")
        self.assertIn("SWARMFORGE_BIN_HOST_PATH=/sf/bin/swarmforge", argv)
        self.assertNotIn("SWARMFORGE_REPOSITORY_HOST_PATH", " ".join(argv))

    def test_run_argv_without_tmux_mount_is_unchanged_by_the_host_paths(self):
        paths = {"swarmforge_bin": "/sf/bin/swarmforge", "repository_root": "/home/me/repo"}
        for mounts in ((), ("docker-socket",), ("workspace:ro",)):
            self.assertEqual(self._tmux_argv(mounts=mounts, **paths),
                             self._tmux_argv(mounts=mounts), mounts)

    def test_run_argv_tmux_tong_gets_the_host_server_and_session(self):
        argv = self._tmux_argv()
        self.assertIn("TMUX=/run/swarmforge-tmux/default,4242,3", argv)
        self.assertIn("TMUX_PANE=%7", argv)
        self.assertIn("SWARMFORGE_SESSION_HANDLE=claude-proj", argv)
        self.assertIn("SWARMFORGE_WORKSPACE_HOST_PATH=/host/ws", argv)
        mounted = [argv[i + 1] for i, part in enumerate(argv) if part == "-v"]
        self.assertEqual(mounted, ["/tmp/tmux-1000:/run/swarmforge-tmux:ro"])

    def test_run_argv_tmux_values_override_the_definitions_env(self):
        argv = self._tmux_argv(env={
            "TMUX": "/elsewhere,1,1", "TMUX_PANE": "%99",
            "SWARMFORGE_SESSION_HANDLE": "other", "KEEP": "1",
        })
        self.assertIn("TMUX=/run/swarmforge-tmux/default,4242,3", argv)
        self.assertIn("TMUX_PANE=%7", argv)
        self.assertIn("SWARMFORGE_SESSION_HANDLE=claude-proj", argv)
        self.assertIn("KEEP=1", argv)
        joined = " ".join(argv)
        for stale in ("/elsewhere", "%99", "=other"):
            self.assertNotIn(stale, joined)

    def test_run_argv_tmux_names_the_launcher_lacks_are_dropped(self):
        # A definition cannot know the caller's pane, so it never supplies one.
        argv = self._tmux_argv(env={"TMUX_PANE": "%99", "SWARMFORGE_SESSION_HANDLE": "x"},
                               tmux_pane=None, session_handle=None)
        joined = " ".join(argv)
        self.assertNotIn("TMUX_PANE", joined)
        self.assertNotIn("SWARMFORGE_SESSION_HANDLE", joined)
        self.assertIn("TMUX=/run/swarmforge-tmux/default,4242,3", argv)

    def test_run_argv_tmux_mount_without_a_server_raises(self):
        with self.assertRaisesRegex(ValueError, "no tmux socket directory is known"):
            self._tmux_argv(tmux=None)

    def test_run_argv_without_tmux_mount_injects_nothing(self):
        for mounts in ((), ("docker-socket",), ("workspace:ro",)):
            argv = self._tmux_argv(mounts=mounts)
            joined = " ".join(argv)
            self.assertNotIn("TMUX", joined, mounts)
            self.assertNotIn("SWARMFORGE_SESSION_HANDLE", joined, mounts)
            self.assertNotIn("swarmforge-tmux", joined, mounts)

    def test_run_argv_tmux_mount_on_a_shared_tong_raises(self):
        # Checked first, so no caller can mount a tmux server into a shared container.
        for tmux in ("/tmp/tmux-1000/default,4242,3", None):
            with self.assertRaisesRegex(ValueError, "'shared' tong may not mount the tmux socket"):
                self._tmux_argv(lifecycle="shared", tmux=tmux)

    def test_anvil_option_value_reads_name_and_network(self):
        self.assertEqual(tongs.anvil_option_value(ANVIL_ARGV, "--name"), "claude-proj")
        self.assertEqual(tongs.anvil_option_value(ANVIL_ARGV, "--network"), "user-net")

    def test_anvil_option_value_equals_form(self):
        self.assertEqual(tongs.anvil_option_value(["docker", "run", "--network=foo", "img"], "--network"), "foo")

    def test_anvil_option_value_absent_is_none(self):
        self.assertIsNone(tongs.anvil_option_value(ANVIL_ARGV, "--gpus"))

    def test_anvil_option_value_ignores_harness_args_after_image(self):
        argv = ["docker", "run", "--rm", "img", "--network", "harness-net"]
        self.assertIsNone(tongs.anvil_option_value(argv, "--network"))

    def test_inject_noop_returns_argv_unchanged(self):
        self.assertEqual(tongs.inject_anvil_argv(ANVIL_ARGV), ANVIL_ARGV)

    def test_inject_does_not_mutate_input(self):
        original = list(ANVIL_ARGV)
        tongs.inject_anvil_argv(ANVIL_ARGV, network="x", pre_image_args=["-e", "A=1"])
        self.assertEqual(ANVIL_ARGV, original)

    def test_inject_replaces_existing_network(self):
        out = tongs.inject_anvil_argv(ANVIL_ARGV, network="swarmforge-session-x")
        self.assertEqual(out[out.index("--network") + 1], "swarmforge-session-x")
        self.assertEqual(out.count("--network"), 1)  # replaced, not appended

    def test_inject_pre_image_args_go_before_image(self):
        out = tongs.inject_anvil_argv(ANVIL_ARGV, pre_image_args=["-e", "SWARMFORGE_TONG_PG_HOST=pg"])
        self.assertLess(out.index("SWARMFORGE_TONG_PG_HOST=pg"), out.index("claude-code:local"))
        # inserted right after the run subcommand
        self.assertEqual(out[2], "-e")

    def test_inject_post_image_args_go_to_harness(self):
        out = tongs.inject_anvil_argv(ANVIL_ARGV, post_image_args=["--mcp-config", "/p.json"])
        self.assertEqual(out[-2:], ["--mcp-config", "/p.json"])
        self.assertGreater(out.index("--mcp-config"), out.index("claude-code:local"))

    def test_inject_inserts_network_when_absent(self):
        argv = ["docker", "run", "--rm", "img"]
        out = tongs.inject_anvil_argv(argv, network="net")
        self.assertIn("--network", out)
        self.assertEqual(out[out.index("--network") + 1], "net")

    def test_inject_does_not_rewrite_harness_network_arg(self):
        argv = ["docker", "run", "--rm", "img", "--network", "harness-net"]
        out = tongs.inject_anvil_argv(argv, network="net")
        self.assertEqual(out[:4], ["docker", "run", "--network", "net"])
        self.assertEqual(out[-2:], ["--network", "harness-net"])

    def test_inject_non_docker_run_raises_when_splicing(self):
        with self.assertRaises(ValueError):
            tongs.inject_anvil_argv(["podman", "ps"], pre_image_args=["-e", "A=1"])

    def test_to_create_argv_swaps_run_for_create(self):
        out = tongs.to_create_argv(ANVIL_ARGV)
        self.assertEqual(out[:2], ["docker", "create"])
        self.assertEqual(out[2:], ANVIL_ARGV[2:])

    def test_to_create_argv_does_not_mutate_input(self):
        original = list(ANVIL_ARGV)
        tongs.to_create_argv(ANVIL_ARGV)
        self.assertEqual(ANVIL_ARGV, original)

    def test_to_create_argv_leaves_a_create_argv_unchanged(self):
        argv = ["docker", "create", "--rm", "img"]
        self.assertEqual(tongs.to_create_argv(argv), argv)

    def test_to_create_argv_does_not_rewrite_a_harness_run_arg(self):
        argv = ["docker", "run", "img", "run"]
        self.assertEqual(tongs.to_create_argv(argv), ["docker", "create", "img", "run"])

    def test_to_create_argv_non_docker_run_raises(self):
        with self.assertRaises(ValueError):
            tongs.to_create_argv(["podman", "ps"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
