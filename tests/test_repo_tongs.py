#!/usr/bin/env python3
"""Tests for the tongs this checkout ships in its repo layer, `tongs/`.

Run: python3 tests/test_repo_tongs.py
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the launcher's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarmforge import anvil, orgs, tongs

REPO_TONGS = orgs.repo_tongs_dir(REPO_ROOT, {})
DEPENDABOT_IMAGES = os.path.join(REPO_TONGS, "images", "Dockerfile")


def dockerfile_images(path):
    """The image of every `FROM` line in the Dockerfile at `path`."""
    with open(path, encoding="utf-8") as f:
        return [words[1] for words in map(str.split, f) if words[:1] == ["FROM"]]


class ShippedTongImageTests(unittest.TestCase):
    """Dependabot reads Dockerfiles, not tong YAML, so it bumps the pins in
    `tongs/images/Dockerfile` and these tests hold the shipped tongs to them."""

    def setUp(self):
        self.images = {name: defn["image"] for name, defn in tongs.load_tong_dir(REPO_TONGS).items()}
        self.pinned = dockerfile_images(DEPENDABOT_IMAGES)

    def test_covers_the_node_and_npm_tongs(self):
        self.assertLessEqual({"node", "npm"}, set(self.images))

    def test_every_shipped_tong_runs_an_image_dependabot_bumps(self):
        for name, image in self.images.items():
            with self.subTest(tong=name):
                self.assertIn(image, self.pinned)

    def test_dependabot_bumps_only_images_a_shipped_tong_runs(self):
        self.assertLessEqual(set(self.pinned), set(self.images.values()))


class NpmTongTests(unittest.TestCase):
    def setUp(self):
        self.defn = tongs.load_tong_file(os.path.join(REPO_TONGS, "npm.yaml"))

    def test_is_a_valid_run_tong_with_no_secrets(self):
        self.assertTrue(tongs.is_run_tong(self.defn))
        self.assertEqual(tongs.validate_tong("npm", self.defn), [])
        self.assertEqual(tongs.find_secret_refs(self.defn), [])

    def test_image_is_pinned_by_digest(self):
        self.assertRegex(self.defn["image"], r"^[^@\s]+@sha256:[0-9a-f]{64}$")

    def test_runs_npm_as_the_host_user_with_only_the_checkout(self):
        argv = tongs.tong_run_argv(
            "npm", dict(self.defn, command=["install"]), container_name="c",
            network=None, alias=None, env=self.defn["env"], workspace="/home/me/proj",
            attach="i", run_launch_id="ab12", host_user="1000:100",
        )
        self.assertEqual(argv[argv.index("--entrypoint") + 1], "npm")
        self.assertEqual(argv[argv.index("--user") + 1], "1000:100")
        self.assertIn("HOME=/tmp", argv)
        self.assertEqual([argv[i + 1] for i, flag in enumerate(argv) if flag == "-v"],
                         ["/home/me/proj:/workspace"])
        self.assertEqual(argv[-2:], [self.defn["image"], "install"])


class ProjectModeTests(unittest.TestCase):
    def test_node_and_npm_validate_and_declare_project_mode(self):
        for name in ("node", "npm"):
            defn = tongs.load_tong_file(os.path.join(REPO_TONGS, name + ".yaml"))
            self.assertEqual(tongs.validate_tong(name, defn), [], name)
            self.assertTrue(tongs.declares_project_mode(defn), name)


class AnvilLaunchTests(unittest.TestCase):
    def test_an_anvil_launch_starts_none_of_the_run_tongs(self):
        layers = [(tongs.REPO, REPO_TONGS)]
        shipped = tongs.merge_tongs(tongs.discover(layers))
        self.assertIn("npm", shipped)
        started = anvil.discover_tongs(layers)
        self.assertEqual(
            [name for name in started if tongs.is_run_tong(started[name]["definition"])], [])
        self.assertNotIn("npm", started)


if __name__ == "__main__":
    unittest.main()
