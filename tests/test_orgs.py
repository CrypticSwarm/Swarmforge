#!/usr/bin/env python3
"""Unit tests for swarmforge.orgs. Run: python3 tests/test_orgs.py"""

import os
import unittest
from unittest import mock

from git_fixtures import LayoutCase, quiet

from swarmforge import orgs, worktrees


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
            "    args: --model opus --effort high\n"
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
                "claude": {"data_dir": "/home/me/.local/share/claude-acme",
                           "args": "--model opus --effort high"},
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
            ("acme.yaml", "harnesses:\n  codex:\n    args: [--model, o3]\n",
             "harnesses.codex.args must be a string"),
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


class MakeVariablesTests(unittest.TestCase):
    def test_paths_and_the_launched_harness_settings_map_to_variables(self):
        org = orgs.Org("acme", "/o/acme.yaml", root="/r", gitconfig="/g",
                       harnesses={"claude": {"data_dir": "/c",
                                             "args": "--model opus"},
                                  "opencode": {"data_dir": "/d", "profile": "work"}})
        self.assertEqual(orgs.make_variables(org, "opencode"), {
            "SWARMFORGE_ORG_CONFIG_ROOT": "/r", "GITCONFIG_FILE": "/g",
            "DATA_DIR": "/d", "PROFILE": "work"})
        self.assertEqual(orgs.make_variables(org, "claude"), {
            "SWARMFORGE_ORG_CONFIG_ROOT": "/r", "GITCONFIG_FILE": "/g",
            "CLAUDE_DATA_DIR": "/c", "CLAUDE_ARGS": "--model opus"})

    def test_an_empty_org_sets_nothing(self):
        self.assertEqual(orgs.make_variables(orgs.Org("solo", "/o"), "codex"), {})


class ResolveTests(OrgCase):
    """Two orgs: acme lists a worktree-layout clone, by a symlink; other a plain dir."""

    def setUp(self):
        super().setUp()
        self.main = self.clone(self.origin(), self.path("api"))
        self.topic = self.path("api", "topic")
        self.feature = self.path("api-feature")
        with quiet():
            for branch, path in (("topic", self.topic), ("release", self.feature)):
                worktrees.add_worktree(self.path("api", ".git"), branch, path,
                                       start="origin/" + branch)
        os.symlink(self.path("api"), self.path("link"))
        for directory in ("web", "elsewhere", "api-evil", "planted",
                          os.path.join("api", "main", "sub")):
            os.makedirs(self.path(directory), exist_ok=True)
        with open(self.path("planted", ".git"), "w") as handle:
            handle.write("gitdir: %s\n" % self.path("api", ".git"))
        self.write("acme.yaml", "repos:\n  api: %s\n" % self.path("link"))
        self.write("other.yaml", "repos:\n  web: %s\n" % self.path("web"))
        self.loaded = orgs.load_all(orgs.orgs_dir(self.env))

    def resolve(self, cwd, name=None, **env):
        found = orgs.resolve(cwd, dict(self.env, **env), name)
        return found and (found.org.name, found.repo)

    def test_every_checkout_and_subdirectory_matches(self):
        for cwd in (self.path("api"), self.main, self.path("api", "main", "sub"),
                    self.topic, self.path("link", "topic"), self.feature):
            with self.subTest(cwd=cwd):
                self.assertEqual(self.resolve(cwd), ("acme", "api"))

    def test_a_listed_plain_directory_matches(self):
        self.assertEqual(self.resolve(self.path("web")), ("other", "web"))

    def test_nothing_outside_a_checkout_matches(self):
        for cwd in ("elsewhere", "api-evil", "planted"):
            with self.subTest(cwd=cwd):
                self.assertIsNone(self.resolve(self.path(cwd)))

    def test_the_innermost_listing_wins(self):
        self.write("inner.yaml", "repos:\n  sub: %s\n" % self.path("api", "main", "sub"))
        self.assertEqual(self.resolve(self.path("api", "main", "sub")), ("inner", "sub"))
        self.assertEqual(self.resolve(self.main), ("acme", "api"))

    def test_the_environment_picks_the_org(self):
        self.assertEqual(self.resolve(self.path("elsewhere"), SWARMFORGE_ORG="acme"),
                         ("acme", None))
        self.assertEqual(self.resolve(self.topic, SWARMFORGE_ORG="acme"),
                         ("acme", "api"))
        self.assertEqual(self.resolve(self.topic, SWARMFORGE_ORG="other"),
                         ("other", None))

    def test_an_explicit_name_wins_over_the_environment(self):
        self.assertEqual(self.resolve(self.main, "other", SWARMFORGE_ORG="acme"),
                         ("other", None))

    def test_an_unknown_name_lists_the_known_ones(self):
        with self.assertRaisesRegex(orgs.OrgError, r"no org 'nope' \(known: acme, other\)"):
            self.resolve(self.main, SWARMFORGE_ORG="nope")

    def test_a_repo_in_two_orgs_is_refused_naming_both(self):
        third = self.write("third.yaml", "repos:\n  site: %s/\n" % self.path("web"))
        with self.assertRaises(orgs.OrgError) as caught:
            self.resolve(self.path("web"))
        self.assertIn(self.loaded["other"].file, str(caught.exception))
        self.assertIn(third, str(caught.exception))
        self.assertEqual(self.resolve(self.path("web"), "third"), ("third", "site"))

    def test_a_checkout_two_repos_of_one_org_claim_is_refused(self):
        self.write("acme.yaml", "repos:\n  api: %s\n  m: %s\n"
                   % (self.path("link"), self.main))
        with self.assertRaisesRegex(orgs.OrgError, r"main is a checkout of more "
                                    r"than one repo: repos\.api in .*repos\.m in"):
            self.resolve(self.main, "acme")
        self.assertEqual(self.resolve(self.topic), ("acme", "api"))

    def test_a_missing_directory_resolves_to_no_org(self):
        env = {orgs.USER_ASSETS_ENV: self.path("nowhere")}
        self.assertIsNone(orgs.resolve(self.main, env))
        with self.assertRaisesRegex(orgs.OrgError, r"known: none"):
            orgs.resolve(self.main, env, "acme")


if __name__ == "__main__":
    unittest.main()
