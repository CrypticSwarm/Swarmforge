#!/usr/bin/env python3
"""Unit tests for swarmforge.orgs. Run: python3 tests/test_orgs.py"""

import os
import unittest
from unittest import mock

from git_fixtures import LayoutCase

from swarmforge import orgs


class OrgCase(LayoutCase):
    """A user layer in the scratch directory, with orgs written into it."""

    def setUp(self):
        super().setUp()
        self.env = {orgs.USER_ASSETS_ENV: self.path("assets")}
        os.makedirs(orgs.orgs_dir(self.env))

    def write(self, name, text):
        file = os.path.join(orgs.orgs_dir(self.env), name)
        with open(file, "w", encoding="utf-8") as handle:
            handle.write(text)
        return file


class LoadTests(OrgCase):
    def test_every_key_loads_with_home_expanded(self):
        file = self.write("acme.yaml", (
            "root: ~/acme/config\n"
            "gitconfig: /etc/gitconfig-acme\n"
            "harnesses:\n"
            "  claude:\n"
            "    data_dir: ~/.local/share/claude-acme\n"
            "  opencode:\n"
            "    data_dir: /data/opencode-acme/\n"
            "    profile: work\n"
            "repos:\n"
            "  api: ~/code/api\n"
            "  infra: /src/acme-infra\n"))
        with mock.patch.dict(os.environ, HOME="/home/me"):
            loaded = orgs.load_all(orgs.orgs_dir(self.env))
        self.assertEqual(loaded, {"acme": orgs.Org(
            "acme", file,
            root="/home/me/acme/config",
            gitconfig="/etc/gitconfig-acme",
            harnesses={
                "claude": {"data_dir": "/home/me/.local/share/claude-acme"},
                "opencode": {"data_dir": "/data/opencode-acme",
                             "profile": "work"},
            },
            repos={"api": "/home/me/code/api", "infra": "/src/acme-infra"},
        )})

    def test_every_key_is_optional(self):
        file = self.write("solo.yaml", "# nothing yet\n")
        self.assertEqual(orgs.load("solo", file), orgs.Org("solo", file))

    def test_yaml_and_yml_files_are_definitions(self):
        self.write("notes.txt", "not: an org\n")
        file = self.write("acme.yml", "")
        os.mkdir(os.path.join(orgs.orgs_dir(self.env), "dir.yaml"))
        self.assertEqual(orgs.load_all(orgs.orgs_dir(self.env)),
                         {"acme": orgs.Org("acme", file)})

    def test_one_name_in_both_suffixes_is_refused(self):
        self.write("acme.yaml", "")
        self.write("acme.yml", "")
        with self.assertRaisesRegex(orgs.OrgError, r"acme\.yml: org acme is also"):
            orgs.load_all(orgs.orgs_dir(self.env))

    def test_a_missing_directory_means_no_orgs(self):
        self.assertEqual(orgs.load_all(self.path("nowhere")), {})

    def test_the_user_layer_defaults_to_home(self):
        with mock.patch.dict(os.environ, HOME="/home/me"):
            self.assertEqual(orgs.orgs_dir({}), "/home/me/.swarmforge/orgs")

    def test_refusals_name_the_file_and_key(self):
        cases = [
            ("-acme.yaml", "", "org name '-acme' must be letters"),
            ("a.b.yml", "", "org name 'a.b' must be letters"),
            ("acme.yaml", "network: host\n", "unknown key network"),
            ("acme.yaml", "harnesses:\n  vim:\n    data_dir: /x\n",
             "harnesses.vim: unknown harness"),
            ("acme.yaml", "harnesses:\n  claude:\n    profile: work\n",
             "harnesses.claude.profile: not a claude setting"),
            ("acme.yaml", "harnesses:\n  opencode:\n    profile: 2024\n",
             "harnesses.opencode.profile must be a string"),
            ("acme.yaml", "harnesses:\n  claude: /x\n",
             "harnesses.claude must be a mapping"),
            ("acme.yaml", "root: acme/config\n", "root must be absolute"),
            ("acme.yaml", "repos:\n  api: code/api\n",
             "repos.api must be absolute"),
            ("acme.yaml", "harnesses:\n  grok:\n    data_dir: data\n",
             "harnesses.grok.data_dir must be absolute"),
            ("acme.yaml", "root: /a\nroot: /b\n", "duplicate key 'root'"),
            ("acme.yaml", "repos:\n  api: /a\n  api: /b\n",
             "duplicate key 'api'"),
            ("acme.yaml", "repos:\n  api: /a\n  api2: /a/\n",
             "repos.api and repos.api2 are the same path"),
            ("acme.yaml", "repos:\n  a.b: /a\n", "repo name 'a.b' must be"),
            ("acme.yaml", "root: 123\n", "root must be a path"),
            ("acme.yaml", "gitconfig: true\n", "gitconfig must be a path"),
            ("acme.yaml", "repos:\n  api:\n", "repos.api must be a path"),
            ("acme.yaml", "repos: /a\n", "repos must be a mapping"),
        ]
        for name, text, message in cases:
            with self.subTest(name=name, text=text):
                file = self.write(name, text)
                with self.assertRaises(orgs.OrgError) as caught:
                    orgs.load_all(orgs.orgs_dir(self.env))
                self.assertTrue(str(caught.exception).startswith(file + ": "))
                self.assertIn(message, str(caught.exception))
                os.remove(file)


if __name__ == "__main__":
    unittest.main()
