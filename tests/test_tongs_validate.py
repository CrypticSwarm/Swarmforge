#!/usr/bin/env python3
"""Unit tests for swarmforge.tongs.validate. Run: python3 tests/test_tongs_validate.py"""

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

from tongs_fixtures import GITHUB_TONG, PORT_TONG, def_of


class ValidationTests(unittest.TestCase):
    def test_valid_mcp_tong(self):
        self.assertEqual(tongs.validate_tong("github", def_of(GITHUB_TONG)), [])

    def test_missing_lifecycle_and_image(self):
        errors = tongs.validate_tong("t", {"interface": {"kind": "none"}, "readiness": {"mode": "none"}})
        joined = " ".join(errors)
        self.assertIn("lifecycle", joined)
        self.assertIn("image", joined)

    def test_bad_lifecycle(self):
        errors = tongs.validate_tong("t", {"lifecycle": "forever", "image": "x", "interface": {"kind": "none"}, "readiness": {"mode": "none"}})
        self.assertTrue(any("lifecycle" in e for e in errors))

    def test_mcp_requires_port_and_name(self):
        errors = tongs.validate_tong("t", {"lifecycle": "session", "image": "x", "interface": {"kind": "mcp"}})
        joined = " ".join(errors)
        self.assertIn("port", joined)
        self.assertIn("name", joined)

    def test_mcp_rejects_non_http_transport(self):
        errors = tongs.validate_tong("t", {"lifecycle": "session", "image": "x", "interface": {"kind": "mcp", "port": 80, "name": "n", "transport": "stdio"}})
        self.assertTrue(any("transport" in e for e in errors))

    def test_port_requires_port(self):
        errors = tongs.validate_tong("t", {"lifecycle": "session", "image": "x", "interface": {"kind": "port"}})
        self.assertTrue(any("port" in e for e in errors))

    def test_tcp_readiness_rejected_for_portless_kind(self):
        # A portless tong's tcp probe could only ever time out at runtime.
        errors = tongs.validate_tong("t", {
            "lifecycle": "session", "image": "x",
            "interface": {"kind": "none"}, "readiness": {"mode": "tcp"},
        })
        self.assertTrue(any("tcp" in e for e in errors))

    def test_tcp_readiness_allowed_for_port_kind(self):
        self.assertEqual(
            tongs.validate_tong("t", def_of(PORT_TONG)), []
        )

    def _base(self, **extra):
        defn = {"lifecycle": "session", "image": "x",
                "interface": {"kind": "none"}, "readiness": {"mode": "none"}}
        defn.update(extra)
        return defn

    def test_bad_readiness_timeout_rejected(self):
        defn = self._base(interface={"kind": "port", "port": 5432},
                          readiness={"mode": "tcp", "timeout": "soon"})
        errors = tongs.validate_tong("t", defn)
        self.assertTrue(any("timeout" in e for e in errors))

    def test_bad_readiness_command_rejected(self):
        defn = self._base(readiness={"mode": "healthcheck", "command": "test -d /x"})
        errors = tongs.validate_tong("t", defn)
        self.assertTrue(any("command" in e for e in errors))

    def test_unknown_mount_word_rejected(self):
        errors = tongs.validate_tong("t", self._base(mounts=["/etc/passwd:/etc/passwd"]))
        self.assertTrue(any("unknown mount" in e for e in errors))

    def test_unknown_mount_word_reported_whatever_it_carries(self):
        # A word nobody recognizes has no meaningful target or mode to complain about.
        errors = tongs.validate_tong("t", self._base(mounts=["gpu:all"]))
        self.assertTrue(any("unknown mount" in e for e in errors))

    def test_non_string_mount_rejected(self):
        errors = tongs.validate_tong("t", self._base(mounts=[123]))
        self.assertTrue(any("mount" in e for e in errors))

    def test_known_mounts_accepted(self):
        self.assertEqual(tongs.validate_tong("t", self._base(mounts=["workspace:ro", "docker-socket"])), [])

    def test_rw_mount_mode_accepted(self):
        self.assertEqual(tongs.validate_tong("t", self._base(mounts=["workspace:rw"])), [])

    def test_workspace_target_path_accepted(self):
        # A custom mountpoint lets an image that expects its sources elsewhere run unmodified.
        self.assertEqual(tongs.validate_tong("t", self._base(mounts=["workspace:/work"])), [])
        self.assertEqual(tongs.validate_tong("t", self._base(mounts=["workspace:/work:ro"])), [])

    def test_relative_target_path_rejected(self):
        errors = tongs.validate_tong("t", self._base(mounts=["workspace:work"]))
        self.assertTrue(any("neither an absolute target path" in e for e in errors))

    def test_root_target_path_rejected(self):
        # Docker normalizes all of these to /, where a bind would bury the image's rootfs.
        for target in ("/", "//", "/.", "/..", "/opt/.."):
            errors = tongs.validate_tong("t", self._base(mounts=["workspace:" + target]))
            self.assertTrue(
                any("not a usable target path" in e for e in errors), target
            )

    def test_target_path_with_whitespace_rejected(self):
        errors = tongs.validate_tong("t", self._base(mounts=["workspace:/work "]))
        self.assertTrue(any("whitespace" in e for e in errors))

    def test_invalid_mount_mode_rejected(self):
        errors = tongs.validate_tong("t", self._base(mounts=["workspace:z"]))
        self.assertTrue(any("neither an absolute target path" in e for e in errors))

    def test_target_overlapping_the_secret_wiring_rejected(self):
        # The wiring is a tmpfs at /run/swarmforge and /bin/sh; `//run` cleans to `/run`.
        for target in ("/run/swarmforge", "/run/swarmforge/secret-env",
                       "/run/swarmforge/other", "/run", "//run", "/bin", "/bin/sh/x"):
            defn = self._base(mounts=["workspace:" + target])
            defn["env"] = {"TOKEN": "${secret:op:op://Work/t}"}
            errors = tongs.validate_tong("t", defn)
            self.assertTrue(any("overlaps" in e for e in errors), target)

    def test_target_overlapping_the_socket_mount_rejected(self):
        defn = self._base(mounts=["workspace:/var/run", "docker-socket"])
        errors = tongs.validate_tong("t", defn)
        self.assertTrue(any("overlaps" in e for e in errors))

    def test_target_only_reserved_for_the_tongs_that_use_it(self):
        for target in ("/run", "/bin", "/var/run"):
            self.assertEqual(
                tongs.validate_tong("t", self._base(mounts=["workspace:" + target])), [], target
            )

    def test_target_beside_a_launcher_path_accepted(self):
        defn = self._base(mounts=["workspace:/run/other"])
        defn["env"] = {"TOKEN": "${secret:op:op://Work/t}"}
        self.assertEqual(tongs.validate_tong("t", defn), [])
        self.assertEqual(tongs.validate_tong("t", self._base(mounts=["workspace:/runner"])), [])

    def test_two_mounts_on_the_same_destination_rejected(self):
        # Docker refuses a duplicate destination and nests a deeper one inside the outer bind.
        for mounts in (
            ["workspace", "workspace:/workspace"],
            ["workspace:/code", "workspace:/code:ro"],
            ["workspace:/code", "workspace:/code/sub"],
            ["docker-socket", "workspace:/var/run"],
        ):
            errors = tongs.validate_tong("t", self._base(mounts=mounts))
            self.assertTrue(any("overlaps" in e for e in errors), mounts)

    def test_two_mounts_on_separate_destinations_accepted(self):
        self.assertEqual(
            tongs.validate_tong(
                "t", self._base(mounts=["workspace:/code", "docker-socket"])
            ),
            [],
        )

    def test_mode_before_target_rejected(self):
        errors = tongs.validate_tong("t", self._base(mounts=["workspace:ro:/work"]))
        self.assertTrue(any("must be the last field" in e for e in errors))

    def test_two_target_paths_rejected(self):
        errors = tongs.validate_tong("t", self._base(mounts=["workspace:/a:/b"]))
        self.assertTrue(any("more than one target path" in e for e in errors))

    def test_socket_mount_target_rejected(self):
        # A docker client looks for the socket at its host path, so it cannot move.
        errors = tongs.validate_tong("t", self._base(mounts=["docker-socket:/run/d.sock"]))
        self.assertTrue(any(
            "only the 'workspace' and 'volume' mounts take a target path" in e for e in errors
        ))

    def test_volume_mount_accepted(self):
        for mount in ("volume:models:/root/.ollama", "volume:models:/data:ro"):
            self.assertEqual(tongs.validate_tong("t", self._base(mounts=[mount])), [], mount)

    def test_malformed_volume_mount_rejected(self):
        for mount, message in (
            ("volume:my_models:/data", "volume:<name>:/target"),
            ("volume:/data", "volume:<name>:/target"),
            ("volume:models", "needs an absolute target path"),
            ("volume:models:/", "not a usable target path"),
        ):
            errors = tongs.validate_tong("t", self._base(mounts=[mount]))
            self.assertTrue(any(message in e for e in errors), (mount, errors))

    def test_volume_target_overlapping_the_tongs_wiring_or_mounts_rejected(self):
        secret = self._base(mounts=["volume:v:/run"])
        secret["env"] = {"TOKEN": "${secret:op:op://Work/t}"}
        for defn in (
            secret,
            self._base(mounts=["docker-socket", "volume:v:/var/run"]),
            self._base(mounts=["workspace", "volume:v:/workspace/.cache"]),
            self._base(mounts=["volume:a:/data", "volume:b:/data/sub"]),
        ):
            errors = tongs.validate_tong("t", defn)
            self.assertTrue(any("overlaps" in e for e in errors), defn["mounts"])

    def test_one_volume_mounted_twice_rejected(self):
        errors = tongs.validate_tong(
            "t", self._base(mounts=["volume:models:/a", "volume:models:/b:ro"]))
        self.assertTrue(any("already mounted" in e for e in errors), errors)

    def test_shared_tong_may_not_mount_session_state(self):
        # A shared container is reused across sessions, so it would leak one into the next.
        for mount, what in (("workspace:ro", "workspace"), ("workspace:/code:ro", "workspace"),
                            ("tmux-socket", "tmux socket"), ("tmux-socket:ro", "tmux socket")):
            errors = tongs.validate_tong("t", self._base(lifecycle="shared", mounts=[mount]))
            self.assertTrue(
                any("'shared' tong may not mount the %s" % what in e for e in errors), errors)

    def test_shared_tong_may_mount_the_docker_socket(self):
        self.assertEqual(
            tongs.validate_tong("t", self._base(lifecycle="shared", mounts=["docker-socket"])), [])

    def test_tmux_socket_mount_accepted_read_only(self):
        for mount in ("tmux-socket", "tmux-socket:ro"):
            self.assertEqual(tongs.validate_tong("t", self._base(mounts=[mount])), [], mount)

    def test_tmux_socket_mount_rw_rejected(self):
        errors = tongs.validate_tong("t", self._base(mounts=["tmux-socket:rw"]))
        self.assertTrue(any("always read-only" in e for e in errors), errors)

    def test_tmux_socket_mount_target_rejected(self):
        errors = tongs.validate_tong("t", self._base(mounts=["tmux-socket:/tmux"]))
        self.assertTrue(any("only the 'workspace' and 'volume' mounts take a target path" in e for e in errors))

    def test_selector_accepted(self):
        defn = self._base(env={"ID": "${secret:sts:deploy#AccessKeyId}"})
        self.assertEqual(tongs.validate_tong("t", defn), [])

    def test_malformed_selector_rejected(self):
        for value, problem in (("${secret:sts:deploy#}", "needs a key after '#'"),
                               ("x ${secret:sts:#Id}", "needs a ref before '#'")):
            with self.subTest(value=value):
                errors = tongs.validate_tong("t", self._base(env={"ID": value}))
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("env 'ID'", errors[0])
                self.assertIn(problem, errors[0])

    def test_tmux_launcher_env_as_a_secret_rejected(self):
        # A FIFO-delivered secret is exported after `-e`, so it would beat the launcher.
        for name in ("TMUX", "TMUX_PANE"):
            defn = self._base(mounts=["tmux-socket"], env={name: "${secret:op:r}"})
            errors = tongs.validate_tong("t", defn)
            self.assertTrue(
                any("the launcher sets" in e and name in e for e in errors), (name, errors))

    def test_swarmforge_env_rejected_plain_or_secret(self):
        for env in ({"SWARMFORGE_WORKSPACE_HOST_PATH": "/"},
                    {"SWARMFORGE_WORKSPACE_HOST_PATH": "${secret:op:r}"},
                    {"SWARMFORGE_TONG_GITHUB_HOST": "evil"},
                    {"SWARMFORGE_WORKSPACE_REPOS": "[]"}):
            name = next(iter(env))
            errors = tongs.validate_tong("t", self._base(mounts=["docker-socket"], env=env))
            self.assertEqual(
                errors, ["t: env %r: the launcher owns the SWARMFORGE_* names, so a "
                         "definition may not set them" % name], env)

    def test_launcher_owned_secret_on_tmux_tong_reported_once(self):
        for name in ("SWARMFORGE_SESSION_HANDLE", "SWARMFORGE_BIN_HOST_PATH",
                     "SWARMFORGE_REPOSITORY_HOST_PATH"):
            defn = self._base(mounts=["tmux-socket"], env={name: "${secret:op:r}"})
            errors = tongs.validate_tong("t", defn)
            self.assertEqual(len(errors), 1, errors)
            self.assertIn("the launcher owns", errors[0])

    def test_non_swarmforge_env_accepted(self):
        for env in ({"SWARMFORGE": "1"}, {"MY_SWARMFORGE_TOKEN": "${secret:op:r}"},
                    {"LOG_LEVEL": "info"}):
            self.assertEqual(tongs.validate_tong("t", self._base(env=env)), [], env)

    def test_tmux_launcher_env_accepted_unless_a_secret_on_a_tmux_tong(self):
        for mounts, env in ((["tmux-socket"], {"TMUX_PANE": "%1"}),
                            ([], {"TMUX": "${secret:op:r}"}),
                            (["tmux-socket"], {"TOKEN": "${secret:op:r}"})):
            defn = self._base(mounts=mounts, env=env)
            self.assertEqual(tongs.validate_tong("t", defn), [], (mounts, env))

    def test_extra_aliases_accepted_on_network_facing_kinds(self):
        # A client matching a certificate CN dials the dotted name, not the canonical alias.
        defn = self._base(interface={
            "kind": "port", "port": 3000,
            "aliases": ["api", "console", "local.example.test"],
        })
        self.assertEqual(tongs.validate_tong("t", defn), [])

    def test_extra_aliases_rejected_without_a_listener(self):
        # A volume/none tong registers no DNS name for an alias to resolve to.
        errors = tongs.validate_tong("t", self._base(
            interface={"kind": "none", "aliases": ["api"]}))
        self.assertTrue(any("aliases" in e for e in errors))

    def test_non_list_aliases_rejected(self):
        errors = tongs.validate_tong("t", self._base(
            interface={"kind": "port", "port": 3000, "aliases": "api"}))
        self.assertTrue(any("aliases" in e for e in errors))

    def test_malformed_alias_rejected(self):
        for bad in ["-api", "api-", "ap i", "api..b", "under_score", "", 7, None]:
            errors = tongs.validate_tong("t", self._base(
                interface={"kind": "port", "port": 3000, "aliases": [bad]}))
            self.assertTrue(any("aliases" in e for e in errors), bad)

    def test_over_long_alias_rejected(self):
        # Per-label and total length are both bounded by what DNS accepts.
        errors = tongs.validate_tong("t", self._base(
            interface={"kind": "port", "port": 3000, "aliases": ["a" * 64]}))
        self.assertTrue(any("aliases" in e for e in errors))
        errors = tongs.validate_tong("t", self._base(
            interface={"kind": "port", "port": 3000,
                       "aliases": [".".join(["abcdefghij"] * 26)]}))
        self.assertTrue(any("aliases" in e for e in errors))

    def test_non_string_network_rejected(self):
        errors = tongs.validate_tong("t", self._base(networks=[{"name": "x"}]))
        self.assertTrue(any("network" in e for e in errors))

    def test_resources_must_be_mapping(self):
        errors = tongs.validate_tong("t", self._base(resources="512m"))
        self.assertTrue(any("resources" in e for e in errors))

    def test_resources_memory_type_checked(self):
        errors = tongs.validate_tong("t", self._base(resources={"memory": ["512m"]}))
        self.assertTrue(any("memory" in e for e in errors))
        self.assertEqual(tongs.validate_tong("t", self._base(resources={"memory": "512m"})), [])

    def test_resources_gpus_accepts_all_a_count_or_a_device_selector(self):
        for gpus in ("all", 2, "2", "device=0", '"device=0,1"'):
            with self.subTest(gpus=gpus):
                self.assertEqual(
                    tongs.validate_tong("t", self._base(resources={"gpus": gpus})), []
                )

    def test_resources_gpus_rejects_unusable_requests(self):
        for gpus in (True, 0, -2, 1.5, "", "  ", "0", ["all"], "count=2",
                     "driver=cdi,device=x", "device=0,1", "all\x1b[2K"):
            with self.subTest(gpus=gpus):
                errors = tongs.validate_tong("t", self._base(resources={"gpus": gpus}))
                self.assertTrue(any("resources.gpus" in e for e in errors), errors)

    def test_volume_requires_volume_mountpoint_and_readiness_mode(self):
        errors = tongs.validate_tong("t", {"lifecycle": "session", "image": "x", "interface": {"kind": "volume"}})
        joined = " ".join(errors)
        self.assertIn("volume", joined)
        self.assertIn("mountpoint", joined)
        self.assertIn("readiness", joined)

    def test_valid_volume_tong(self):
        ok = tongs.validate_tong("cache", {
            "lifecycle": "session",
            "image": "x",
            "interface": {"kind": "volume", "volume": "build-cache", "mountpoint": "/cache"},
            "readiness": {"mode": "healthcheck", "command": ["test", "-d", "/cache"]},
        })
        self.assertEqual(ok, [])

    def test_none_requires_explicit_readiness_mode(self):
        errors = tongs.validate_tong("t", {"lifecycle": "session", "image": "x", "interface": {"kind": "none"}})
        self.assertTrue(any("readiness" in e for e in errors))
        ok = tongs.validate_tong("t", {"lifecycle": "session", "image": "x", "interface": {"kind": "none"}, "readiness": {"mode": "none"}})
        self.assertEqual(ok, [])

    def test_bad_interface_kind(self):
        errors = tongs.validate_tong("t", {"lifecycle": "session", "image": "x", "interface": {"kind": "socket"}})
        self.assertTrue(any("interface.kind" in e for e in errors))

    def test_rejects_invalid_secret_env_name(self):
        errors = tongs.validate_tong("t", {
            "lifecycle": "session",
            "image": "x",
            "interface": {"kind": "none"},
            "readiness": {"mode": "none"},
            "env": {"a/b": "${secret:op:t}"},
        })
        self.assertTrue(any("a/b" in e for e in errors))

    def test_rejects_non_list_entrypoint_or_command(self):
        for field in ("entrypoint", "command"):
            errors = tongs.validate_tong("t", {
                "lifecycle": "session", "image": "x",
                "interface": {"kind": "none"}, "readiness": {"mode": "none"},
                field: "node server.js",
            })
            self.assertTrue(any(field in e for e in errors), field)

    def test_accepts_list_entrypoint_and_command(self):
        errors = tongs.validate_tong("t", {
            "lifecycle": "session", "image": "x",
            "interface": {"kind": "none"}, "readiness": {"mode": "none"},
            "entrypoint": ["node"], "command": ["server.js"],
        })
        self.assertEqual(errors, [])

    def test_user_host_accepted_on_every_lifecycle(self):
        for lifecycle in sorted(tongs.LIFECYCLES):
            defn = self._base(lifecycle=lifecycle, user="host")
            if lifecycle == tongs.RUN_LIFECYCLE:
                del defn["readiness"]
            self.assertEqual(tongs.validate_tong("t", defn), [], lifecycle)

    def test_any_other_user_refused(self):
        for user in ("root", "1000:1000", "Host", "", 1000, True, ["host"], {}):
            self.assertEqual(
                tongs.validate_tong("t", self._base(user=user)),
                ["t: user %r must be 'host', the user running the launcher" % (user,)],
                user)


    def test_user_host_with_the_docker_socket_refused(self):
        errors = tongs.validate_tong(
            "t", self._base(user="host", mounts=["docker-socket:ro"]))
        self.assertEqual(errors, ["t: user 'host' cannot mount 'docker-socket': --user "
                                  "drops the docker group, so the socket would be "
                                  "unreadable"])

    def test_project_is_true_or_false(self):
        for value in (True, False):
            self.assertEqual(tongs.validate_tong("t", self._base(project=value)), [])
        for value in ("true", 1, None, [True]):
            self.assertEqual(
                tongs.validate_tong("t", self._base(project=value)),
                ["t: project %r must be true or false" % (value,)], value)


class RunLifecycleTests(unittest.TestCase):
    """A `run` tong serves no anvil, so it drops the anvil-facing fields."""

    def _run(self, **extra):
        defn = {"lifecycle": "run", "image": "x"}
        defn.update(extra)
        return defn

    def _errors_mention(self, defn, text):
        errors = tongs.validate_tong("t", defn)
        self.assertTrue(any(text in e for e in errors), errors)

    def test_minimal_run_tong_valid(self):
        self.assertEqual(tongs.validate_tong("t", self._run()), [])

    def test_kind_none_interface_valid(self):
        self.assertEqual(tongs.validate_tong("t", self._run(interface={"kind": "none"})), [])

    def test_anvil_facing_interface_kind_refused(self):
        for interface in ({"kind": "mcp", "port": 80, "name": "n"},
                          {"kind": "port", "port": 80},
                          {"kind": "volume", "volume": "v", "mountpoint": "/v"},
                          {}):
            self._errors_mention(self._run(interface=interface),
                                 "a 'run' tong serves no anvil")

    def test_non_mapping_interface_refused(self):
        self._errors_mention(self._run(interface="none"), "'interface' must be a mapping")

    def test_readiness_refused(self):
        for readiness in ({"mode": "none"}, {"mode": "tcp"}, "soon"):
            self._errors_mention(self._run(readiness=readiness), "takes no readiness")

    def test_aliases_refused(self):
        self._errors_mention(
            self._run(interface={"kind": "none", "aliases": ["pulumi"]}), "takes no aliases")

    def test_other_checks_still_apply(self):
        for field, value in (("image", None), ("env", "A=1"), ("command", "up"),
                             ("mounts", ["home"]), ("resources", {"gpus": -1})):
            defn = self._run(**{field: value})
            self.assertNotEqual(tongs.validate_tong("t", defn), [], field)

    def test_workspace_volume_and_socket_mounts_accepted(self):
        defn = self._run(networks=["egress"], mounts=[
            "workspace", "volume:plugins:/home/pulumi/.pulumi/plugins", "docker-socket"])
        self.assertEqual(tongs.validate_tong("t", defn), [])

    def test_tmux_socket_refused(self):
        self._errors_mention(self._run(mounts=["tmux-socket"]),
                             "'run' tong may not mount the tmux socket")

    def test_session_tong_still_requires_an_interface(self):
        self._errors_mention({"lifecycle": "session", "image": "x"},
                             "missing required 'interface' mapping")



class ValidateTongsTests(unittest.TestCase):
    BROKEN = {"lifecycle": "forever"}

    def _entries(self, **definitions):
        return {name: {"source": tongs.REPO, "definition": defn}
                for name, defn in definitions.items()}

    def test_errors_are_grouped_by_tong_in_name_order(self):
        errors = tongs.validate_tongs(self._entries(zed=self.BROKEN, abe=self.BROKEN))
        self.assertTrue(errors)
        names = [error.split(":", 1)[0] for error in errors]
        self.assertEqual(names, sorted(names))
        self.assertEqual(set(names), {"abe", "zed"})

    def test_valid_entries_have_no_errors(self):
        self.assertEqual(tongs.validate_tongs({}), [])
        self.assertEqual(tongs.validate_tongs(self._entries(github=def_of(GITHUB_TONG))), [])

    def test_a_broken_definition_outside_the_subset_is_not_checked(self):
        merged = self._entries(github=def_of(GITHUB_TONG), broken=self.BROKEN)
        self.assertTrue(tongs.validate_tongs(merged))
        subset = {"github": merged["github"]}
        self.assertEqual(tongs.validate_tongs(subset), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
