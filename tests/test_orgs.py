#!/usr/bin/env python3
"""Unit tests for swarmforge.orgs. Run: python3 tests/test_orgs.py"""

import os
import re
import unittest
from unittest import mock

from git_fixtures import LayoutCase, git, quiet
from make_argv_fixtures import MAKEFILE, make_assignments
from org_fixtures import OrgCase

from swarmforge import orgs, tongs, worktrees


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
            "    args: --profile work\n"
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
                             "args": "--profile work"},
            },
            repos={"api": "/home/me/code/api", "infra": "/src/acme-infra"},
        )})

    def test_projects_load_with_flow_or_block_repo_lists(self):
        self.write("acme.yaml", (
            "repos:\n  api: /a\n  web: /w\n"
            "projects:\n"
            "  shop:\n    root: ~/code/shop\n    repos: [web, api]\n"
            "  docs:\n    root: /p/docs/\n    repos:\n      - api\n"))
        with mock.patch.dict(os.environ, HOME="/home/me"):
            loaded = orgs.load_all(orgs.orgs_dir(self.env))
        self.assertEqual(loaded["acme"].projects, {
            "shop": orgs.Project("/home/me/code/shop", ("web", "api")),
            "docs": orgs.Project("/p/docs", ("api",))})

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
             "harnesses.claude.profile: not a claude setting (known: args, data_dir)"),
            ("acme.yaml", "harnesses:\n  opencode:\n    profile: work\n",
             "harnesses.opencode.profile: not a opencode setting "
             "(move it to args: --profile NAME)"),
            ("acme.yaml", "harnesses:\n  opencode:\n    args: 2024\n",
             "harnesses.opencode.args must be a string"),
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
            ("acme.yaml", "projects: /p\n", "projects must be a mapping"),
            ("acme.yaml", "projects:\n  a.b:\n    root: /p\n",
             "project name 'a.b' must be"),
            ("acme.yaml", "repos:\n  api: /a\nprojects:\n  api:\n    root: /p\n",
             "projects.api is also a repo's name"),
            ("acme.yaml", "projects:\n  shop: /p\n", "projects.shop must be a mapping"),
            ("acme.yaml", project("    root: /p\n    repos: [api]\n    branch: x\n"),
             "projects.shop: unknown key branch (known: root, repos)"),
            ("acme.yaml", "projects:\n  shop:\n", "projects.shop.root must be a path"),
            ("acme.yaml", project("    root: p\n"), "projects.shop.root must be absolute"),
            ("acme.yaml", project("    root: /p\n"),
             "projects.shop.repos must be a non-empty list"),
            ("acme.yaml", project("    root: /p\n    repos: []\n"),
             "projects.shop.repos must be a non-empty list"),
            ("acme.yaml", project("    root: /p\n    repos: api\n"),
             "projects.shop.repos must be a non-empty list"),
            ("acme.yaml", project("    root: /p\n    repos: [api, nope]\n"),
             "projects.shop.repos: no repo 'nope' (known: api)"),
            ("acme.yaml", project("    root: /p\n    repos: [api, api]\n"),
             "projects.shop.repos lists api twice"),
            ("acme.yaml", project("    root: /a/\n    repos: [api]\n"),
             "projects.shop.root /a overlaps checkout /a of repos.api in "),
            ("acme.yaml", project("    root: /a/sub\n    repos: [api]\n"),
             "projects.shop.root /a/sub overlaps checkout /a of repos.api in "),
            ("acme.yaml", project("    root: /\n    repos: [api]\n"),
             "projects.shop.root / overlaps checkout /a of repos.api in "),
            ("acme.yaml", project("    root: /p\n    repos: [api]\n"
                                  "  docs:\n    root: /p/docs\n    repos: [api]\n"),
             "projects.shop.root /p overlaps projects.docs.root /p/docs in "),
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
                                  "opencode": {"data_dir": "/d", "args": "--profile work"}})
        self.assertEqual(orgs.make_variables(org, "opencode"), {
            "SWARMFORGE_ORG_CONFIG_ROOT": "/r", "GITCONFIG_FILE": "/g",
            "DATA_DIR": "/d", "OPENCODE_ARGS": "--profile work"})
        self.assertEqual(orgs.make_variables(org, "claude"), {
            "SWARMFORGE_ORG_CONFIG_ROOT": "/r", "GITCONFIG_FILE": "/g",
            "DATA_DIR": "/c", "CLAUDE_ARGS": "--model opus"})

    def test_an_empty_org_sets_nothing(self):
        self.assertEqual(orgs.make_variables(orgs.Org("solo", "/o"), "codex"), {})


class OrgRootTests(unittest.TestCase):
    def test_the_environment_wins_even_when_empty(self):
        resolution = orgs.Resolution(orgs.Org("acme", "/o", root="/r"), None)
        variable = orgs.PATH_VARIABLES["root"]
        self.assertEqual(orgs.org_root(resolution, {}), "/r")
        self.assertEqual(orgs.org_root(resolution, {variable: "/env"}), "/env")
        self.assertEqual(orgs.org_root(resolution, {variable: ""}), "")
        self.assertIsNone(orgs.org_root(None, {}))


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

    def test_the_checkout_holding_cwd_is_named(self):
        env = dict(self.env, SWARMFORGE_ORG="acme")
        self.assertEqual(orgs.resolve(self.path("api", "main", "sub"), env).checkout,
                         self.main)
        self.assertEqual(orgs.resolve(self.feature, env).checkout, self.feature)
        self.assertIsNone(orgs.resolve(self.path("elsewhere"), env).checkout)

    def test_only_a_repository_root_or_worktree_is_a_checkout(self):
        for path, expected in ((self.path("link"), True), (self.main, True),
                               (self.feature, True), (self.path("api", "main", "sub"), False),
                               (self.path("planted"), False), (self.path("web"), False),
                               (self.path("nowhere"), False)):
            with self.subTest(path=path):
                self.assertIs(orgs.is_checkout(path), expected)

    def test_what_picked_the_org_is_named(self):
        self.assertEqual(orgs.picked_by("acme", {orgs.ORG_ENV: "x"}), "picked by --org")
        self.assertEqual(orgs.picked_by(None, {orgs.ORG_ENV: "x"}),
                         "picked by SWARMFORGE_ORG")
        self.assertIsNone(orgs.picked_by(None, {orgs.ORG_ENV: ""}))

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
        self.assertEqual(orgs.get(self.env, "other"), self.loaded["other"])
        with self.assertRaisesRegex(orgs.OrgError, r"no org 'nope' \(known: acme, other\)"):
            orgs.get(self.env, "nope")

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

    def found(self, cwd, name=None):
        found = orgs.resolve(cwd, self.env, name)
        return found.org.name, found.repo, found.checkout, found.project

    def test_a_directory_under_a_project_root_gets_its_project(self):
        self.write("other.yaml", "repos:\n  web: %s\nprojects:\n  shop:\n"
                   "    root: %s\n    repos: [web]\n" % (self.path("web"), self.path("shop")))
        os.makedirs(self.path("shop", "ws", "web"))
        for cwd in (self.path("shop"), self.path("shop", "ws", "web")):
            with self.subTest(cwd=cwd):
                self.assertEqual(self.found(cwd), ("other", None, None, "shop"))
                self.assertEqual(self.found(cwd, "other"), ("other", None, None, "shop"))
                self.assertEqual(self.found(cwd, "acme"), ("acme", None, None, None))
        self.assertEqual(self.found(self.main, "other"), ("other", None, None, None))


class ProjectOverlapTests(OrgCase):
    """acme lists `api`, with a worktree outside its root; other has a project."""

    def setUp(self):
        super().setUp()
        self.api = self.origin(name="api")
        git(self.api, "worktree", "add", "-q", self.path("wts", "api-wt"), "topic")
        self.write("acme.yaml", "repos:\n  api: %s\n" % self.api)

    def test_a_root_overlapping_another_orgs_checkout_or_root_is_refused(self):
        worktree = self.path("wts", "api-wt")
        checkout = ("other.yaml: projects.shop.root %s overlaps checkout "
                    + worktree + " of repos.api in ")
        self.write("third.yaml", "repos:\n  site: /s\nprojects:\n  docs:\n"
                   "    root: %s\n    repos: [site]\n" % self.path("docs"))
        cases = [
            (worktree, checkout % worktree),
            (self.path("wts", "api-wt", "sub"), checkout % self.path("wts", "api-wt", "sub")),
            (self.path("wts"), checkout % self.path("wts")),
            (self.path("docs", "sub"), "other.yaml: projects.shop.root %s overlaps "
             "projects.docs.root %s in " % (self.path("docs", "sub"), self.path("docs"))),
            (self.tmp, "other.yaml: projects.shop.root %s overlaps checkout " % self.tmp),
        ]
        for shop, message in cases:
            with self.subTest(shop=shop):
                self.write("other.yaml", project("    root: %s\n    repos: [api]\n"
                                                 % shop, root="/w"))
                for call in (lambda: orgs.load_all(orgs.orgs_dir(self.env)),
                             lambda: orgs.get(self.env, "acme"),
                             lambda: orgs.resolve(self.path("elsewhere"), self.env)):
                    with self.assertRaises(orgs.OrgError) as caught:
                        call()
                    self.assertIn(message, str(caught.exception))
        self.assertEqual(orgs.load_one(self.env, "other").projects["shop"].root,
                         self.tmp)


class LayerDirTests(unittest.TestCase):
    def test_the_defaults_hang_off_their_roots(self):
        self.assertEqual(orgs.org_assets_dir("/org", {}), "/org/.swarmforge")
        self.assertEqual(orgs.repo_tongs_dir("/sf", {}), "/sf/tongs")
        with mock.patch.dict(os.environ, HOME="/home/me"):
            self.assertEqual(orgs.user_assets_dir({}), "/home/me/.swarmforge")

    def test_no_org_root_is_no_org_assets_dir(self):
        self.assertEqual(orgs.org_assets_dir(None, {}), "")

    def test_the_environment_wins(self):
        env = {orgs.ORG_ASSETS_ENV: "/elsewhere", orgs.REPO_TONGS_ENV: "/elsewhere"}
        self.assertEqual(orgs.org_assets_dir("/org", env), "/elsewhere")
        self.assertEqual(orgs.org_assets_dir(None, env), "/elsewhere")
        self.assertEqual(orgs.repo_tongs_dir("/sf", env), "/elsewhere")

    def test_an_empty_environment_value_is_unset(self):
        env = {orgs.ORG_ASSETS_ENV: "", orgs.REPO_TONGS_ENV: ""}
        self.assertEqual(orgs.org_assets_dir("/org", env), "/org/.swarmforge")
        self.assertEqual(orgs.org_assets_dir(None, env), "")
        self.assertEqual(orgs.repo_tongs_dir("/sf", env), "/sf/tongs")

    def test_the_os_environment_is_read_when_none_is_given(self):
        with mock.patch.dict(os.environ, {orgs.REPO_TONGS_ENV: "/env"}):
            self.assertEqual(orgs.repo_tongs_dir("/sf"), "/env")


class TongLayerDirTests(LayoutCase):
    def setUp(self):
        super().setUp()
        home = mock.patch.dict(os.environ, HOME=self.path("home"))
        home.start()
        self.addCleanup(home.stop)
        self.workspace_tongs = self.path("ws", ".swarmforge", "tongs")

    def make(self, *parts):
        os.makedirs(self.path(*parts))
        return self.path(*parts)

    def test_every_present_layer_in_the_order_tongs_merges_them(self):
        user = self.make("home", ".swarmforge", "tongs")
        org = self.make("org", ".swarmforge", "tongs")
        repo = self.make("sf", "tongs")
        found = orgs.tong_layer_dirs(
            {}, self.path("org"), self.path("sf"), self.path("ws"))
        self.assertEqual(found, [
            ("user", user), ("org", org), ("repo", repo),
            ("workspace", self.workspace_tongs)])
        self.assertEqual(tuple(layer for layer, _ in found), tongs.LAYERS)

    def test_missing_directories_leave_only_the_workspace(self):
        self.make("org", ".swarmforge")
        found = orgs.tong_layer_dirs(
            {}, self.path("org"), self.path("sf"), self.path("ws"))
        self.assertEqual(found, [("workspace", self.workspace_tongs)])

    def test_no_org_root_drops_the_org_layer(self):
        self.make("home", ".swarmforge", "tongs")
        found = orgs.tong_layer_dirs({}, None, self.path("sf"), self.path("ws"))
        self.assertEqual([layer for layer, _ in found], ["user", "workspace"])

    def test_the_environment_moves_each_trusted_layer(self):
        user = self.make("u", "tongs")
        org = self.make("o", "tongs")
        repo = self.make("r")
        self.make("home", ".swarmforge", "tongs")
        env = {orgs.USER_ASSETS_ENV: self.path("u"),
               orgs.ORG_ASSETS_ENV: self.path("o"),
               orgs.REPO_TONGS_ENV: repo}
        found = orgs.tong_layer_dirs(env, None, self.path("sf"), self.path("ws"))
        self.assertEqual(found, [
            ("user", user), ("org", org), ("repo", repo),
            ("workspace", self.workspace_tongs)])

    def test_an_empty_environment_value_keeps_the_default(self):
        user = self.make("home", ".swarmforge", "tongs")
        org = self.make("org", ".swarmforge", "tongs")
        repo = self.make("sf", "tongs")
        env = dict.fromkeys(
            (orgs.USER_ASSETS_ENV, orgs.ORG_ASSETS_ENV, orgs.REPO_TONGS_ENV), "")
        found = orgs.tong_layer_dirs(
            env, self.path("org"), self.path("sf"), self.path("ws"))
        self.assertEqual(found, [
            ("user", user), ("org", org), ("repo", repo),
            ("workspace", self.workspace_tongs)])


class MakefileLayerDefaults(unittest.TestCase):
    """The Makefile's `?=` defaults and layer args spell the Python values.

    A direct `make run_*` launch reads the Makefile's; anything launched from
    Python reads these, and with the defaults both find the same tongs (make
    keeps an empty environment value that Python treats as unset).
    """

    def setUp(self):
        self.assigned = make_assignments(MAKEFILE)

    def test_each_root_defaults_as_the_python_does(self):
        org_root = "$(SWARMFORGE_ORG_CONFIG_ROOT)"
        self.assertEqual(self.assigned[orgs.USER_ASSETS_ENV],
                         [orgs.assets_dir("$(HOME)")])
        self.assertEqual(
            self.assigned[orgs.ORG_ASSETS_ENV],
            ["$(if $(strip %s),%s,)" % (org_root, orgs.assets_dir(org_root))])
        self.assertEqual(self.assigned[orgs.REPO_TONGS_ENV],
                         [orgs.tongs_dir("$(SWARMFORGE_DIR)")])

    def test_each_trusted_layer_is_filtered_and_passed_as_the_python_does(self):
        args = self.assigned["TONGS_LAYER_ARGS"][0]
        for flag, variable, directory in (
                ("--user-tongs", orgs.USER_ASSETS_ENV,
                 orgs.tongs_dir("$(%s)" % orgs.USER_ASSETS_ENV)),
                ("--org-tongs", orgs.ORG_ASSETS_ENV,
                 orgs.tongs_dir("$(%s)" % orgs.ORG_ASSETS_ENV)),
                ("--repo-tongs", orgs.REPO_TONGS_ENV,
                 "$(%s)" % orgs.REPO_TONGS_ENV)):
            with self.subTest(flag=flag):
                self.assertIn(
                    '$(if $(and $(strip $(%s)),$(wildcard %s)),%s "%s",)'
                    % (variable, directory, flag, directory), args)

    def test_the_workspace_layer_is_passed_the_python_tongs_dir(self):
        with open(MAKEFILE, encoding="utf-8") as handle:
            self.assertIn('--workspace-tongs "%s"'
                          % orgs.tongs_dir(orgs.assets_dir("$$workspace_root")),
                          handle.read())


class EditCase(OrgCase):
    """An `api` repository with a subdirectory, and helpers for org file text."""

    def setUp(self):
        super().setUp()
        self.root = self.origin(name="api")
        os.mkdir(self.path("api", "sub"))

    def read(self, file):
        with open(file, encoding="utf-8") as handle:
            return handle.read()

    def assertRefused(self, call, message, *files):
        before = [self.read(file) for file in files]
        with self.assertRaisesRegex(orgs.OrgError, message):
            call()
        self.assertEqual([self.read(file) for file in files], before)


class AddRepoTests(EditCase):
    def test_the_entry_goes_after_the_block_keeping_every_other_line(self):
        file = self.write("acme.yaml", (
            "# acme\n"
            "root: /r   # config\n"
            "repos:   # name: root\n"
            "    web: /w   # site\n"
            "    # trailing comment\n"
            "\n"
            "gitconfig: /g\n"))
        os.chmod(file, 0o600)
        self.assertEqual(orgs.add_repo(self.env, "acme", self.path("api", "sub")),
                         ("api", self.root))
        self.assertEqual(self.read(file), (
            "# acme\n"
            "root: /r   # config\n"
            "repos:   # name: root\n"
            "    web: /w   # site\n"
            '    api: "%s"\n'
            "    # trailing comment\n"
            "\n"
            "gitconfig: /g\n") % self.root)
        self.assertEqual(os.stat(file).st_mode & 0o777, 0o600)
        self.assertEqual(os.listdir(orgs.orgs_dir(self.env)), ["acme.yaml"])

    def test_a_missing_block_is_appended(self):
        file = self.write("acme.yaml", "root: /r")
        orgs.add_repo(self.env, "acme", self.root, name="svc")
        self.assertEqual(self.read(file),
                         'root: /r\nrepos:\n  svc: "%s"\n' % self.root)

    def test_an_empty_block_gets_the_entry_before_its_comments(self):
        file = self.write("acme.yaml", "repos:\n# later\nroot: /r\n")
        orgs.add_repo(self.env, "acme", self.root)
        self.assertEqual(self.read(file),
                         'repos:\n  api: "%s"\n# later\nroot: /r\n' % self.root)

    def test_a_path_with_double_quotes_is_single_quoted(self):
        root = self.origin(name='say"hi')
        file = self.write("acme.yaml", "")
        orgs.add_repo(self.env, "acme", root, name="hi")
        self.assertEqual(self.read(file), "repos:\n  hi: '%s'\n" % root)
        self.assertEqual(orgs.load("acme", file).repos, {"hi": root})

    def test_a_symlinked_file_has_its_target_edited(self):
        target = self.path("acme-org.yaml")
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("root: /r\n")
        link = os.path.join(orgs.orgs_dir(self.env), "acme.yaml")
        os.symlink(target, link)
        orgs.add_repo(self.env, "acme", self.root)
        self.assertTrue(os.path.islink(link))
        self.assertIn("api: ", self.read(target))

    def test_refusals_leave_every_file_unchanged(self):
        acme = self.write("acme.yaml", "repos:\n  web: /w\n")
        other = self.write("other.yaml", "repos:\n  svc: %s/\n" % self.root)
        os.makedirs(self.path("plain"))
        dotted = self.origin(name="my.repo")
        both = self.origin(name="it's \"q\"")
        cases = [
            (self.root, "web", "acme", r"acme\.yaml: repos\.web is already /w"),
            (self.root, None, "acme", r"other\.yaml: repos\.svc already lists"),
            (self.path("plain"), None, "acme", "plain is not inside a git repository"),
            (self.path("nowhere"), None, "acme", "not inside a git repository"),
            (dotted, None, "acme", r"repo name 'my\.repo' must be .*--name"),
            (dotted, "a.b", "acme", r"repo name 'a\.b' must be [^;]*$"),
            (both, "q", "acme", "both quote kinds"),
            (self.root, None, "nope", r"no org 'nope' \(known: acme, other\)"),
        ]
        for path, name, org, message in cases:
            with self.subTest(path=path, name=name, org=org):
                self.assertRefused(
                    lambda: orgs.add_repo(self.env, org, path, name=name),
                    message, acme, other)

    def test_a_root_sharing_a_checkout_with_a_listed_repo_is_refused(self):
        git(self.root, "worktree", "add", "-q", self.path("api-wt"), "topic")
        for org in ("acme", "other"):
            with self.subTest(org=org):
                self.write("acme.yaml", "")
                file = self.write(org + ".yaml", "repos:\n  wt: %s\n" % self.path("api-wt"))
                self.assertRefused(lambda: orgs.add_repo(self.env, "acme", self.root),
                                   r"%s\.yaml: repos\.wt already lists a checkout" % org, file)
                os.remove(file)

    def test_a_root_whose_checkouts_overlap_a_project_root_is_refused(self):
        git(self.root, "worktree", "add", "-q", self.path("wts", "api-wt"), "topic")
        acme = self.write("acme.yaml", "")
        for shop, checkout in ((self.path("api", "sub"), self.root),
                               (self.path("wts"), self.path("wts", "api-wt"))):
            with self.subTest(shop=shop):
                other = self.write("other.yaml", project(
                    "    root: %s\n    repos: [api]\n" % shop, root="/w"))
                message = re.escape("other.yaml: projects.shop.root %s overlaps "
                                    "checkout %s of %s" % (shop, checkout, self.root))
                self.assertRefused(lambda: orgs.add_repo(self.env, "acme", self.root),
                                   message, acme, other)
                with self.assertRaisesRegex(orgs.OrgError, message):
                    orgs.create(self.env, "new", repos=[(None, self.root)])

    def test_a_project_name_is_refused_as_a_repo_name(self):
        file = self.write("acme.yaml", "repos:\n  web: /w\nprojects:\n  api:\n"
                          "    root: /p\n    repos: [web]\n")
        self.assertRefused(lambda: orgs.add_repo(self.env, "acme", self.root),
                           r"acme\.yaml: projects\.api already uses the name api; "
                           r"choose one with --name", file)

    def test_projects_survive_a_repo_edit(self):
        text = ("repos:\n  web: /w\n"
                "projects:\n  shop:\n    root: /p\n    repos:\n      - web\n")
        file = self.write("acme.yaml", text)
        orgs.add_repo(self.env, "acme", self.root)
        self.assertEqual(self.read(file),
                         text.replace("/w\n", '/w\n  api: "%s"\n' % self.root, 1))
        orgs.remove_repo(self.env, "acme", "api")
        self.assertEqual(self.read(file), text)

    def test_an_inline_repos_value_is_refused(self):
        file = self.write("acme.yaml", "repos: ~   # none yet\n")
        self.assertRefused(lambda: orgs.add_repo(self.env, "acme", self.root),
                           "repos has an inline value; edit the file by hand", file)

    def test_an_edit_that_misreads_the_file_is_not_written(self):
        file = self.write("acme.yaml", "repos:\n  web: /w\n")
        with mock.patch.object(orgs, "_add_lines", lambda lines, block, entry: None):
            self.assertRefused(lambda: orgs.add_repo(self.env, "acme", self.root),
                               "could not edit repos safely", file)


class RemoveRepoTests(EditCase):
    TEXT = ("root: /r\n"
            "repos:\n"
            "    # the API\n"
            "    api: /a\n"
            "    web: /w   # site\n"
            "# end\n")

    def test_only_the_entry_goes(self):
        file = self.write("acme.yaml", self.TEXT)
        os.makedirs(self.path("a"))
        orgs.remove_repo(self.env, "acme", "api")
        self.assertEqual(self.read(file), self.TEXT.replace("    api: /a\n", ""))
        self.assertTrue(os.path.isdir(self.path("a")))

    def test_a_comment_indented_under_the_entry_stays(self):
        file = self.write("acme.yaml", "repos:\n  api: /a\n      # web: site\n  web: /w\n")
        orgs.remove_repo(self.env, "acme", "api")
        self.assertEqual(self.read(file), "repos:\n      # web: site\n  web: /w\n")

    def test_an_emptied_block_keeps_its_key(self):
        file = self.write("acme.yaml", "repos:\n  api: /a\n# end\n")
        orgs.remove_repo(self.env, "acme", "api")
        self.assertEqual(self.read(file), "repos:\n# end\n")
        self.assertEqual(orgs.load("acme", file).repos, {})

    def test_unknown_names_list_the_valid_ones(self):
        file = self.write("acme.yaml", self.TEXT)
        self.assertRefused(lambda: orgs.remove_repo(self.env, "acme", "nope"),
                           r"no repo 'nope' \(known: api, web\)", file)
        self.assertRefused(lambda: orgs.remove_repo(self.env, "nope", "api"),
                           r"no org 'nope' \(known: acme\)", file)

    def test_a_repo_a_project_lists_is_kept(self):
        file = self.write("acme.yaml", self.TEXT + (
            "projects:\n  shop:\n    root: /p\n    repos: [web]\n"))
        self.assertRefused(lambda: orgs.remove_repo(self.env, "acme", "web"),
                           r"acme\.yaml: projects\.shop lists repo web; drop it there first",
                           file)


class AddProjectTests(EditCase):
    """acme lists `api` and `web` and has project `site`; other lists `svc` and project `docs`."""

    def setUp(self):
        super().setUp()
        git(self.root, "worktree", "add", "-q", self.path("wts", "api-wt"), "topic")
        self.acme = self.write("acme.yaml", (
            "repos:\n  api: %s\n  web: /w\n"
            "projects:   # worked on together\n"
            "    site:\n"
            "        root: /s   # the site\n"
            "        repos: [web]\n"
            "    # trailing\n"
            "root: /r\n") % self.root)
        self.other = self.write("other.yaml", (
            "repos:\n  svc: %s\nprojects:\n  docs:\n    root: %s\n    repos: [svc]\n"
        ) % (self.path("svc"), self.path("docs")))

    def test_the_entry_goes_after_the_block_keeping_every_other_line(self):
        before = self.read(self.acme)
        shop = self.path("shop")
        file, text = orgs.check_add_project(self.env, "acme", "shop", shop, ["web", "api"])
        self.assertEqual((file, self.read(self.acme)), (self.acme, before))
        orgs.add_project(self.env, "acme", "shop", shop, ["web", "api"])
        self.assertEqual(self.read(self.acme), text)
        self.assertEqual(text, before.replace("    # trailing\n", (
            "    shop:\n"
            '      root: "%s"\n'
            "      repos:\n"
            '        - "web"\n'
            '        - "api"\n'
            "    # trailing\n") % shop))
        self.assertEqual(orgs.get(self.env, "acme").projects["shop"],
                         orgs.Project(shop, ("web", "api")))
        self.assertFalse(os.path.exists(shop))

    def test_a_missing_block_is_appended(self):
        file = self.write("solo.yaml", "# solo\nrepos:\n  one: /o   # first\n")
        orgs.add_project(self.env, "solo", "pair", "/p/", ["one"])
        self.assertEqual(self.read(file), (
            "# solo\nrepos:\n  one: /o   # first\n"
            'projects:\n  pair:\n    root: "/p/"\n    repos:\n      - "one"\n'))
        self.assertEqual(orgs.load("solo", file).projects,
                         {"pair": orgs.Project("/p", ("one",))})

    def test_a_repo_named_like_another_scalar_loads_as_its_name(self):
        file = self.write("solo.yaml", "repos:\n  2024: /y\n  true: /t\n")
        orgs.add_project(self.env, "solo", "pair", "/p", ["2024", "true"])
        self.assertIn('      - "2024"\n      - "true"\n', self.read(file))
        self.assertEqual(orgs.load("solo", file).projects["pair"].repos,
                         ("2024", "true"))

    def test_a_root_overlapping_a_project_root_in_the_same_org_is_refused(self):
        self.write("acme.yaml", self.read(self.acme).replace("/s ", self.path("s") + " "))
        message = re.escape("%s: projects.site.root %s overlaps projects.shop.root %s in %s"
                            % (self.acme, self.path("s"), self.path("s", "in"), self.acme))
        self.assertRefused(
            lambda: orgs.add_project(self.env, "acme", "shop", self.path("s", "in"), ["api"]),
            message, self.acme, self.other)

    def test_refusals_leave_every_file_unchanged(self):
        acme, other = re.escape(self.acme), re.escape(self.other)
        overlap = r"^%s: projects\.shop\.root %s overlaps "
        cases = [
            (dict(org_name="nope"), r"no org 'nope' \(known: acme, other\)"),
            (dict(name="a.b"), r"acme\.yaml: project name 'a\.b' must be"),
            (dict(name="web"), r"acme\.yaml: projects\.web is also a repo's name"),
            (dict(name="site"), r"acme\.yaml: projects\.site already exists"),
            (dict(repos=["api", "nope"]),
             r"acme\.yaml: projects\.shop\.repos: no repo 'nope' \(known: api, web\)"),
            (dict(repos=["api", "api"]), r"projects\.shop\.repos lists api twice"),
            (dict(repos=[]), r"projects\.shop\.repos must be a non-empty list"),
            (dict(root="shop"), r"projects\.shop\.root must be absolute or start with ~"),
            (dict(root=self.path("wts")), (overlap + "checkout %s of repos\\.api in %s$") % (
                acme, re.escape(self.path("wts")),
                re.escape(self.path("wts", "api-wt")), acme)),
            (dict(root=self.path("api", "sub")), (overlap + "checkout %s of repos\\.api in %s$") % (
                acme, re.escape(self.path("api", "sub")), re.escape(self.root), acme)),
            (dict(root=self.path("svc", "in")), (overlap + "checkout %s of repos\\.svc in %s$") % (
                acme, re.escape(self.path("svc", "in")), re.escape(self.path("svc")), other)),
            (dict(root=self.path("docs", "sub")), (overlap + "projects\\.docs\\.root %s in %s$") % (
                acme, re.escape(self.path("docs", "sub")), re.escape(self.path("docs")), other)),
        ]
        for arguments, message in cases:
            arguments = dict({"org_name": "acme", "name": "shop",
                              "root": self.path("shop"), "repos": ["api"]}, **arguments)
            with self.subTest(**arguments):
                self.assertRefused(lambda: orgs.add_project(self.env, **arguments),
                                   message, self.acme, self.other)

    def test_an_inline_projects_value_is_refused(self):
        file = self.write("acme.yaml", "repos:\n  web: /w\nprojects: ~   # none yet\n")
        self.assertRefused(
            lambda: orgs.add_project(self.env, "acme", "shop", "/p", ["web"]),
            "projects has an inline value; edit the file by hand", file)


class ProjectRepoTests(EditCase):
    """acme has projects shop (api, lib), site (a flow list) and solo (web alone)."""

    TEXT = ("repos:\n  api: /a\n  web: /w\n  lib: /l\n"
            "projects:   # together\n"
            "  shop:\n"
            "    repos:   # its own\n"
            '      - "api"   # first\n'
            "      - lib\n"
            "      # more to come\n"
            "    root: /s\n"
            "  site:\n    root: /t\n    repos: [web, lib]   # by hand\n"
            "  solo:\n    root: /o\n    repos:\n      - web\n")

    def setUp(self):
        super().setUp()
        self.acme = self.write("acme.yaml", self.TEXT)

    def project_repos(self, project):
        return orgs.get(self.env, "acme").projects[project].repos

    def test_add_puts_the_repo_last_keeping_every_other_line(self):
        file, text = orgs.check_add_project_repo(self.env, "acme", "shop", "web")
        self.assertEqual((file, self.read(self.acme)), (self.acme, self.TEXT))
        orgs.add_project_repo(self.env, "acme", "shop", "web")
        self.assertEqual(self.read(self.acme), text)
        self.assertEqual(text, self.TEXT.replace("      - lib\n", '      - lib\n      - "web"\n'))
        self.assertEqual(self.project_repos("shop"), ("api", "lib", "web"))

    def test_remove_drops_the_repos_line_alone(self):
        orgs.remove_project_repo(self.env, "acme", "shop", "api")
        self.assertEqual(self.read(self.acme),
                         self.TEXT.replace('      - "api"   # first\n', ""))
        self.assertEqual(self.project_repos("shop"), ("lib",))

    def test_refusals_leave_the_file_unchanged(self):
        add, remove = orgs.add_project_repo, orgs.remove_project_repo
        flow = r"acme\.yaml: projects\.site\.repos has an inline value; edit the file by hand"
        cases = [
            (add, "nope", "shop", "web", r"no org 'nope'"),
            (add, "acme", "nope", "web", r"acme\.yaml: no project 'nope' \(known: shop, site, solo\)"),
            (remove, "acme", "nope", "web", r"no project 'nope'"),
            (add, "acme", "shop", "nope",
             r"acme\.yaml: projects\.shop\.repos: no repo 'nope' \(known: api, web, lib\)"),
            (add, "acme", "shop", "api", r"acme\.yaml: projects\.shop\.repos lists api twice"),
            (remove, "acme", "shop", "web", r"acme\.yaml: projects\.shop\.repos does not list web"),
            (remove, "acme", "solo", "web",
             r"acme\.yaml: web is the only repo of projects\.solo, and a project needs at least one repo"),
            (add, "acme", "site", "api", flow),
            (remove, "acme", "site", "web", flow),
        ]
        for edit, org_name, project, repo, message in cases:
            with self.subTest(edit=edit.__name__, org=org_name, project=project, repo=repo):
                self.assertRefused(lambda: edit(self.env, org_name, project, repo),
                                   message, self.acme)


class CreateTests(EditCase):
    """`HOME` is a scratch directory, so data dirs land inside the test's tree."""

    def setUp(self):
        super().setUp()
        self.home = self.path("home")
        os.mkdir(self.home)
        home = mock.patch.dict(os.environ, HOME=self.home)
        home.start()
        self.addCleanup(home.stop)

    def tree(self):
        return {os.path.join(top, name) for top, dirs, files in os.walk(self.tmp)
                for name in dirs + files if ".git" not in top.split(os.sep)}

    def test_the_file_loads_as_the_org_it_was_given(self):
        os.mkdir(self.path("home", "config"))
        web = self.origin(name="web")
        file = orgs.create(self.env, "acme", root="~/config",
                           data_dirs=[("claude", None), ("opencode", "~/oc")],
                           repos=[(None, self.path("api", "sub")), ("site", web)])
        self.assertEqual(file, os.path.join(orgs.orgs_dir(self.env), "acme.yaml"))
        self.assertEqual(self.read(file), (
            'root: "{home}/config"\n'
            "harnesses:\n"
            "  claude:\n"
            '    data_dir: "{home}/.local/share/claude-acme"\n'
            "  opencode:\n"
            '    data_dir: "{home}/oc"\n'
            "repos:\n"
            '  api: "{api}"\n'
            '  site: "{web}"\n').format(home=self.home, api=self.root, web=web))
        self.assertEqual(orgs.load("acme", file), orgs.Org(
            "acme", file, root=self.path("home", "config"),
            harnesses={"claude": {"data_dir": org_dir(self.home, "claude-acme")},
                       "opencode": {"data_dir": self.path("home", "oc")}},
            repos={"api": self.root, "site": web}))
        self.assertTrue(os.path.isdir(org_dir(self.home, "claude-acme")))
        self.assertTrue(os.path.isdir(self.path("home", "oc")))

    def test_an_existing_data_dir_and_a_bare_name_are_kept(self):
        os.makedirs(org_dir(self.home, "codex-solo", "keep"))
        file = orgs.create(self.env, "solo", data_dirs=[("codex", None)])
        self.assertTrue(os.path.isdir(org_dir(self.home, "codex-solo", "keep")))
        self.assertEqual(orgs.load("solo", file).harnesses,
                         {"codex": {"data_dir": org_dir(self.home, "codex-solo")}})
        self.assertEqual(self.read(orgs.create(self.env, "bare")), "")

    def test_refusals_create_nothing_and_overwrite_nothing(self):
        existing = self.write("taken.yml", "root: /r\n")
        self.write("other.yaml", "repos:\n  svc: %s/\n" % self.root)
        os.makedirs(self.path("plain"))
        with open(self.path("home", "file"), "w"):
            pass
        os.symlink(self.path("nowhere"), self.path("home", "dangling"))
        dotted = self.origin(name="my.repo")
        both = self.path("it's \"q\"")
        os.mkdir(both)
        cases = [
            (dict(name="a.b"), r"org name 'a\.b' must be"),
            (dict(name="taken"), r"taken\.yml: org taken already exists"),
            (dict(root="~/nowhere"), "home/nowhere is not a directory"),
            (dict(root=self.path("home", "file")), "file is not a directory"),
            (dict(root=both), "both quote kinds"),
            (dict(data_dirs=[("vim", None)]), r"harnesses\.vim: unknown harness \(known: claude"),
            (dict(data_dirs=[("grok", None), ("grok", "/g")]), r"harnesses\.grok\.data_dir is given twice"),
            (dict(data_dirs=[("grok", "~/file")]), "home/file is not a directory"),
            (dict(data_dirs=[("claude", None), ("grok", "~/dangling")]),
             "home/dangling is not a directory"),
            (dict(repos=[(None, self.path("plain"))]), "plain is not inside a git repository"),
            (dict(repos=[(None, dotted)]), r"'my\.repo' must be .*--repo NAME=PATH"),
            (dict(repos=[("a", dotted), ("a", self.root)]), r"repos\.a is already"),
            (dict(repos=[("a", dotted), ("b", dotted + "/")]), r"new\.yaml: repos\.a already lists"),
            (dict(repos=[("api", self.path("api", "sub"))]), r"other\.yaml: repos\.svc already lists"),
        ]
        before = self.tree()
        for arguments, message in cases:
            arguments = dict({"data_dirs": [("claude", None)], "name": "new"}, **arguments)
            with self.subTest(**arguments):
                with self.assertRaisesRegex(orgs.OrgError, message):
                    orgs.create(self.env, **arguments)
                self.assertEqual(self.tree(), before)
        self.assertEqual(self.read(existing), "root: /r\n")

    def test_a_file_that_would_load_differently_is_not_written(self):
        with mock.patch.object(orgs, "_text", lambda org: ""):
            with self.assertRaisesRegex(orgs.OrgError, "could not write the org safely"):
                orgs.create(self.env, "acme", data_dirs=[("claude", None)])
        self.assertEqual(os.listdir(orgs.orgs_dir(self.env)), [])
        self.assertFalse(os.path.exists(org_dir(self.home, "claude-acme")))


def org_dir(home, *parts):
    return os.path.normpath(os.path.join(home, ".local", "share", *parts))


def project(body, root="/a"):
    """Org text listing repo `api` at `root` and project `shop` as `body` gives it."""
    return "repos:\n  api: %s\nprojects:\n  shop:\n%s" % (root, body)


if __name__ == "__main__":
    unittest.main()
