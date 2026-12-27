#!/usr/bin/env python3
"""Unit tests for swarmforge.tongs.approvals. Run: python3 tests/test_tongs_approvals.py"""

import os
import sys
import tempfile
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

from tongs_fixtures import GITHUB_TONG, def_of


class ConfigHashTests(unittest.TestCase):
    def test_order_independent_and_stable(self):
        a = tongs.config_hash({"image": "x", "lifecycle": "session"})
        b = tongs.config_hash({"lifecycle": "session", "image": "x"})
        self.assertEqual(a, b)
        self.assertEqual(len(a), 64)  # sha256 hex

    def test_changes_when_definition_changes(self):
        base = def_of(GITHUB_TONG)
        changed = def_of(GITHUB_TONG)
        changed["image"] = "ghcr.io/crypticswarm/github-tong@sha256:DIFFERENT"
        self.assertNotEqual(tongs.config_hash(base), tongs.config_hash(changed))


class PrivilegeSummaryTests(unittest.TestCase):
    def test_summary_reports_requested_privileges(self):
        defn = def_of(GITHUB_TONG)
        defn["mounts"] = ["workspace:ro", "docker-socket"]
        summary = tongs.privilege_summary(defn)
        self.assertEqual(summary["image"], defn["image"])
        self.assertEqual(summary["secrets"],
                         [{"provider": "op", "ref": "op://Work/github/token", "key": None}])
        self.assertEqual(summary["networks"], ["some-existing-net"])
        self.assertTrue(summary["socket"])

    def test_summary_lists_each_selected_key(self):
        defn = {"env": {"ID": "${secret:sts:deploy#Id}", "KEY": "${secret:sts:deploy#Key}"}}
        self.assertEqual(tongs.privilege_summary(defn)["secrets"],
                         [{"provider": "sts", "ref": "deploy", "key": "Id"},
                          {"provider": "sts", "ref": "deploy", "key": "Key"}])

    def test_no_socket_without_mount(self):
        self.assertFalse(tongs.privilege_summary(def_of(GITHUB_TONG))["socket"])

    def test_summary_reports_requested_gpus(self):
        defn = def_of(GITHUB_TONG)
        defn["resources"] = {"memory": "8g", "gpus": "all"}
        self.assertEqual(tongs.privilege_summary(defn)["gpus"], "all")

    def test_no_gpus_without_request(self):
        defn = def_of(GITHUB_TONG)
        self.assertIsNone(tongs.privilege_summary(defn)["gpus"])
        defn["resources"] = {"memory": "8g"}
        self.assertIsNone(tongs.privilege_summary(defn)["gpus"])

    def test_non_mapping_resources_reports_no_gpus(self):
        for resources in ("8g", ["gpus"]):
            with self.subTest(resources=resources):
                defn = def_of(GITHUB_TONG)
                defn["resources"] = resources
                self.assertIsNone(tongs.privilege_summary(defn)["gpus"])

    def test_summary_reports_an_unvalidated_gpus_value_as_declared(self):
        # The gate runs before validation, so a value is shown rather than parsed.
        defn = def_of(GITHUB_TONG)
        defn["resources"] = {"gpus": 0}
        self.assertEqual(tongs.privilege_summary(defn)["gpus"], 0)

    def test_summary_names_each_declared_volume(self):
        defn = def_of(GITHUB_TONG)
        defn["mounts"] = ["workspace:ro", "volume:models:/a", "volume:cache:/c:ro"]
        self.assertEqual(tongs.privilege_summary(defn)["volumes"], [
            {"name": "models", "target": "/a", "docker": None},
            {"name": "cache", "target": "/c", "docker": None},
        ])
        self.assertEqual(tongs.privilege_summary(def_of(GITHUB_TONG))["volumes"], [])

    def test_summary_names_the_docker_volume_given_its_scope(self):
        defn = dict(def_of(GITHUB_TONG), mounts=["volume:models:/a"])
        scope = (tongs.WORKSPACE_VOLUME_SCOPE, "/home/me/proj")
        self.assertEqual(
            tongs.privilege_summary(defn, "cache", scope)["volumes"][0]["docker"],
            tongs.tong_volume_name("cache", "models", scope),
        )

    def test_summary_tolerates_malformed_mounts(self):
        # The gate runs before validation, which refuses these on its own.
        defn = def_of(GITHUB_TONG)
        defn["mounts"] = ["volume:bad_name:/a", "volume:v", 7, "/etc:/etc", "volume:ok:/b"]
        summary = tongs.privilege_summary(defn)
        self.assertEqual([v["name"] for v in summary["volumes"]], ["ok"])
        self.assertEqual(summary["mounts"], defn["mounts"])

    def test_summary_reports_tmux_socket_access(self):
        defn = def_of(GITHUB_TONG)
        self.assertFalse(tongs.privilege_summary(defn)["tmux"])
        defn["mounts"] = ["tmux-socket:ro"]
        summary = tongs.privilege_summary(defn)
        self.assertTrue(summary["tmux"])
        self.assertFalse(summary["socket"])


class ApprovalKeyingTests(unittest.TestCase):
    def setUp(self):
        self.ws = "/home/me/project"
        self.defn = def_of(GITHUB_TONG)

    def test_unapproved_then_recorded(self):
        approvals = {}
        self.assertFalse(tongs.is_approved(approvals, self.ws, "github", self.defn))
        tongs.record_approval(approvals, self.ws, "github", self.defn)
        self.assertTrue(tongs.is_approved(approvals, self.ws, "github", self.defn))

    def test_definition_change_reprompts(self):
        approvals = {}
        tongs.record_approval(approvals, self.ws, "github", self.defn)
        changed = def_of(GITHUB_TONG)
        changed["image"] = "ghcr.io/crypticswarm/github-tong@sha256:MOVED"
        self.assertFalse(tongs.is_approved(approvals, self.ws, "github", changed))

    def test_gpu_request_reprompts(self):
        approvals = {}
        tongs.record_approval(approvals, self.ws, "github", self.defn)
        changed = def_of(GITHUB_TONG)
        changed["resources"] = {"gpus": "all"}
        self.assertFalse(tongs.is_approved(approvals, self.ws, "github", changed))

    def test_keyed_by_workspace_path(self):
        approvals = {}
        tongs.record_approval(approvals, self.ws, "github", self.defn)
        self.assertFalse(tongs.is_approved(approvals, "/other/ws", "github", self.defn))

    def test_a_symlinked_checkout_shares_its_approvals_and_volumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = os.path.join(tmp, "checkout")
            os.mkdir(checkout)
            link = os.path.join(tmp, "link")
            os.symlink(checkout, link)
            approvals = tongs.record_approval({}, link, "github", self.defn)
            self.assertTrue(tongs.is_approved(approvals, checkout, "github", self.defn))
            self.assertEqual(list(approvals),
                             [tongs.volume_scope(tongs.WORKSPACE, workspace=link)[1]])

    def test_load_save_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "approvals.json")
            approvals = tongs.record_approval({}, self.ws, "github", self.defn)
            tongs.save_approvals(path, approvals)
            self.assertTrue(tongs.is_approved(tongs.load_approvals(path), self.ws, "github", self.defn))

    def test_is_approved_tolerates_a_non_dict_workspace_value(self):
        self.assertFalse(tongs.is_approved({self.ws: "junk"}, self.ws, "github", self.defn))

    def test_load_missing_or_corrupt_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(tongs.load_approvals(os.path.join(tmp, "nope.json")), {})
            bad = os.path.join(tmp, "bad.json")
            with open(bad, "w") as f:
                f.write("{not json")
            self.assertEqual(tongs.load_approvals(bad), {})


class SharedKeyTests(unittest.TestCase):
    def setUp(self):
        self.key = "/home/me/repo/.git"
        self.defn = def_of(GITHUB_TONG)

    def approved(self, approvals, workspace, key, defn=None):
        return tongs.is_approved(approvals, workspace, "github", defn or self.defn, key)

    def test_an_approval_covers_every_workspace_given_its_key(self):
        approvals = tongs.record_approval({}, "/home/me/repo/a", "github", self.defn, self.key)
        self.assertEqual(list(approvals), [self.key])
        self.assertTrue(self.approved(approvals, "/home/me/repo/b", self.key))
        self.assertFalse(self.approved(approvals, "/home/me/repo/b", None))

    def test_a_changed_definition_is_unapproved_under_a_shared_key(self):
        approvals = tongs.record_approval({}, "/home/me/repo/a", "github", self.defn, self.key)
        changed = dict(self.defn, image="ghcr.io/crypticswarm/github-tong@sha256:MOVED")
        self.assertFalse(self.approved(approvals, "/home/me/repo/b", self.key, changed))

    def test_an_entry_under_a_workspace_path_counts_beside_its_key(self):
        approvals = tongs.record_approval({}, "/home/me/repo/a", "github", self.defn)
        self.assertTrue(self.approved(approvals, "/home/me/repo/a", self.key))
        self.assertFalse(self.approved(approvals, "/home/me/repo/b", self.key))


if __name__ == "__main__":
    unittest.main(verbosity=2)
