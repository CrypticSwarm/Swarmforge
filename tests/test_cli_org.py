#!/usr/bin/env python3
"""Unit tests for swarmforge.cli.org. Run: python3 tests/test_cli_org.py"""

import io
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the command's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from org_fixtures import OrgCase

from swarmforge import cli
from swarmforge import orgs


class OrgCommandCase(unittest.TestCase):
    """The file edits are faked out on `swarmforge.orgs`; what is under test is the wiring."""

    def setUp(self):
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.calls = []

        def add_repo(env, org, path, name=None):
            self.calls.append(("add", env is os.environ, org, path, name))
            return name or "api", "/code/api"

        def remove_repo(env, org, name):
            self.calls.append(("remove", env is os.environ, org, name))

        def create(env, name, **settings):
            self.calls.append(("create", env is os.environ, name, settings))
            return "/orgs/%s.yaml" % name

        for name, fake in (("add_repo", add_repo), ("remove_repo", remove_repo),
                           ("create", create)):
            patch = mock.patch.object(orgs, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, argv):
        return cli.main(argv, out=self.out, err=self.err)


class AddTests(OrgCommandCase):
    def test_settings_are_split_at_the_first_equals_and_the_file_printed(self):
        self.assertEqual(self.main([
            "org", "add", "--name", "acme", "--path", "~/cfg",
            "--data-dir", "claude", "--data-dir", "opencode=~/a=b",
            "--repo", "api", "--repo", "web=~/w=x"]), 0)
        self.assertEqual(self.main(["org", "add", "--name", "solo"]), 0)
        self.assertEqual(self.calls, [
            ("create", True, "acme", {
                "root": "~/cfg",
                "data_dirs": [("claude", None), ("opencode", "~/a=b")],
                "repos": [(None, "api"), ("web", "~/w=x")]}),
            ("create", True, "solo", {"root": None, "data_dirs": [], "repos": []})])
        self.assertEqual(self.out.getvalue(), "/orgs/acme.yaml\n/orgs/solo.yaml\n")

    def test_missing_or_empty_settings_are_usage_errors(self):
        for extra in (["--name", ""], ["--path", ""], ["--data-dir", "claude="],
                      ["--data-dir", "=/d"], ["--repo", "api="], ["--repo", "=api"],
                      ["--repo", ""]):
            with self.subTest(extra=extra):
                self.err = io.StringIO()
                argv = ["org", "add"] + (extra if extra[0] == "--name"
                                         else ["--name", "acme"] + extra)
                self.assertEqual(self.main(argv), 2)
                self.assertIn("usage: swarmforge org add", self.err.getvalue())
        self.assertEqual(self.main(["org", "add"]), 2)
        self.assertEqual(self.calls, [])


class AddFileTests(OrgCase):
    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, HOME=self.path("home")):
            code = cli.main(["org", "add", "--name", "acme"] + list(argv),
                            out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_the_created_file_is_printed_and_never_overwritten(self):
        repo = self.origin(name="api")
        code, out, _ = self.main("--data-dir", "grok", "--repo", "svc=" + repo)
        self.assertEqual(code, 0)
        file = out.strip()
        self.assertEqual(orgs.load("acme", file), orgs.Org(
            "acme", file, repos={"svc": repo}, harnesses={
                "grok": {"data_dir": self.path("home", ".local", "share", "grok-acme")}}))
        code, out, err = self.main("--path", self.tmp)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("acme.yaml: org acme already exists", err)
        self.assertIsNone(orgs.load("acme", file).root)


class InspectTests(OrgCase):
    def setUp(self):
        super().setUp()
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(orgs.ORG_ENV, None)

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["org"] + list(argv), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_list_prints_one_aligned_line_per_org_by_name(self):
        self.assertEqual(self.main("list"), (0, "", ""))
        self.write("zeta.yaml", "repos:\n  x: /x\n")
        self.write("acme.yaml", "root: /cfg/acme\nharnesses:\n  claude:\n"
                   "    data_dir: /d/claude\n  grok:\n  opencode:\n"
                   "    args: --profile work\nrepos:\n  a: /a\n  b: /b\n"
                   "projects:\n  shop:\n    root: /p\n    repos: [a, b]\n")
        self.assertEqual(self.main("list"), (0, (
            "acme  /cfg/acme  claude,opencode  2 repos  1 project\n"
            "zeta  -          -                1 repo   0 projects\n"), ""))

    def test_show_marks_repos_that_are_missing_or_not_repositories(self):
        api = self.origin(name="api")
        inner = os.path.join(api, "x")
        os.makedirs(inner)
        os.makedirs(self.path("plain"))
        file = self.write("acme.yaml", (
            "gitconfig: /g\nharnesses:\n  opencode:\n    args: --profile work\n"
            "repos:\n  api: %s\n  gone: %s\n  plain: %s\n  inner: %s\n")
            % (api, self.path("gone"), self.path("plain"), inner))
        self.assertEqual(self.main("show", "acme"), (0, (
            "file: %s\nroot: -\ngitconfig: /g\nharnesses.opencode.args: --profile work\n"
            "repos:\n  api    %s\n  gone   %s   (missing)\n"
            "  plain  %s  (not a repository)\n  inner  %s  (not a repository)\n"
            "projects: -\n")
            % (file, api, self.path("gone"), self.path("plain"), inner), ""))
        self.write("bare.yaml", "")
        self.assertEqual(self.main("show", "bare")[1],
                         "file: %s\nroot: -\ngitconfig: -\nrepos: -\nprojects: -\n"
                         % self.path("assets", "orgs", "bare.yaml"))

    def test_show_lists_projects_with_their_members_and_marks_a_missing_root(self):
        os.makedirs(self.path("shop"))
        file = self.write("acme.yaml", (
            "repos:\n  api: /a\n  web: /w\nprojects:\n"
            "  shop:\n    root: %s\n    repos: [web, api]\n"
            "  docs:\n    root: %s\n    repos: [api]\n")
            % (self.path("shop"), self.path("nowhere")))
        self.assertEqual(self.main("show", "acme"), (0, (
            "file: %s\nroot: -\ngitconfig: -\n"
            "repos:\n  api  /a  (missing)\n  web  /w  (missing)\n"
            "projects:\n  shop  %s     web,api\n  docs  %s  api      (missing)\n")
            % (file, self.path("shop"), self.path("nowhere")), ""))

    def test_show_of_an_unknown_org_lists_the_known_ones(self):
        self.write("acme.yaml", "")
        self.assertEqual(self.main("show", "nope"), (1, "", (
            "swarmforge: %s: no org 'nope' (known: acme)\n" % orgs.orgs_dir())))

    def test_which_names_the_repo_and_checkout_holding_the_directory(self):
        main = self.clone(self.origin(), self.path("api"))
        os.makedirs(os.path.join(main, "sub"))
        file = self.write("acme.yaml", "repos:\n  api: %s\n" % self.path("api"))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(os.path.join(main, "sub"))
        self.assertEqual(self.main("which"), (0, (
            "org: acme\nfile: %s\nrepo: api\npath: %s\ncheckout: %s\n")
            % (file, self.path("api"), main), ""))

    def test_which_names_the_project_whose_root_holds_the_directory(self):
        os.makedirs(self.path("shop", "ws"))
        acme = self.write("acme.yaml", "repos:\n  api: /a\nprojects:\n  shop:\n"
                          "    root: %s\n    repos: [api]\n" % self.path("shop"))
        beta = self.write("beta.yaml", "")
        expected = "file: %s\nproject: shop\nroot: %s\n" % (acme, self.path("shop"))
        self.assertEqual(self.main("which", self.path("shop", "ws")),
                         (0, "org: acme\n" + expected, ""))
        os.environ[orgs.ORG_ENV] = "acme"
        self.assertEqual(self.main("which", self.path("shop")),
                         (0, "org: acme (picked by SWARMFORGE_ORG)\n" + expected, ""))
        os.environ[orgs.ORG_ENV] = "beta"
        self.assertEqual(self.main("which", self.path("shop")), (0, (
            "org: beta (picked by SWARMFORGE_ORG)\nfile: %s\n"
            "repo: - (no repo checkout or project root of beta holds %s)\n")
            % (beta, self.path("shop")), ""))

    def test_which_says_why_no_org_or_repo_applies(self):
        elsewhere = self.path("elsewhere")
        self.assertEqual(self.main("which", elsewhere), (0, (
            "org: - (no orgs are defined in %s)\n" % orgs.orgs_dir()), ""))
        file = self.write("acme.yaml", "repos:\n  web: %s\n" % self.path("web"))
        self.assertEqual(self.main("which", elsewhere), (0, (
            "org: - (no repo checkout or project root of any org holds %s)\n"
            % elsewhere), ""))
        os.environ[orgs.ORG_ENV] = "acme"
        self.assertEqual(self.main("which", elsewhere), (0, (
            "org: acme (picked by SWARMFORGE_ORG)\nfile: %s\n"
            "repo: - (no repo checkout or project root of acme holds %s)\n")
            % (file, elsewhere), ""))


class RepoTests(OrgCommandCase):
    def test_add_lists_path_or_else_the_current_directory(self):
        self.assertEqual(self.main(["org", "repo", "add", "--org", "acme", "~/api"]), 0)
        self.assertEqual(self.main(["org", "repo", "add", "--org", "b", "--name", "svc"]), 0)
        self.assertEqual(self.calls, [("add", True, "acme", "~/api", None),
                                      ("add", True, "b", ".", "svc")])
        self.assertEqual(self.out.getvalue(), "api: /code/api\nsvc: /code/api\n")

    def test_remove_by_name_prints_nothing(self):
        self.assertEqual(self.main(["org", "repo", "remove", "--org", "acme", "api"]), 0)
        self.assertEqual(self.calls, [("remove", True, "acme", "api")])
        self.assertEqual(self.out.getvalue(), "")

    def test_an_org_failure_is_one_line_and_exit_1(self):
        with mock.patch.object(orgs, "remove_repo",
                               side_effect=orgs.OrgError("/o/acme.yaml: no repo 'x'")):
            self.assertEqual(self.main(["org", "repo", "remove", "x", "--org", "acme"]), 1)
        self.assertEqual(self.err.getvalue(), "swarmforge: /o/acme.yaml: no repo 'x'\n")

    def test_missing_or_empty_arguments_are_usage_errors(self):
        for argv in (["org"], ["org", "repo"], ["org", "repo", "add"],
                     ["org", "repo", "add", "."],
                     ["org", "repo", "add", "--org", ""],
                     ["org", "repo", "add", "--org", "acme", ""],
                     ["org", "repo", "add", "--org", "acme", "--name", ""],
                     ["org", "repo", "remove", "--org", ""],
                     ["org", "repo", "remove", "--org", "acme", ""]):
            with self.subTest(argv=argv):
                self.err = io.StringIO()
                self.assertEqual(self.main(argv), 2)
                self.assertIn("usage: swarmforge org", self.err.getvalue())
        self.assertEqual(self.calls, [])

    def test_a_name_without_org_is_refused(self):
        self.assertEqual(self.main(["org", "repo", "remove", "api"]), 1)
        self.assertEqual(self.err.getvalue(),
                         "swarmforge: give --org ORG to remove repo api by name\n")
        self.assertEqual(self.calls, [])


class RemoveHereTests(OrgCase):
    """`org repo remove` without NAME, against real org files and checkouts."""

    def setUp(self):
        super().setUp()
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(orgs.ORG_ENV, None)
        self.addCleanup(os.chdir, os.getcwd())
        self.main_checkout = self.clone(self.origin(), self.path("api"))
        self.text = "repos:\n  api: %s\n  web: /web\n" % self.path("api")
        self.acme = self.write("acme.yaml", self.text)
        self.write("beta.yaml", "repos:\n  docs: /docs\n")

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["org", "repo", "remove"] + list(argv), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def contents(self):
        with open(self.acme, encoding="utf-8") as handle:
            return handle.read()

    def test_the_repo_holding_a_worktree_subdirectory_is_dropped_and_printed(self):
        os.makedirs(os.path.join(self.main_checkout, "sub"))
        os.chdir(os.path.join(self.main_checkout, "sub"))
        self.assertEqual(self.main(), (0, "api: %s\n" % self.path("api"), ""))
        self.assertEqual(self.contents(), "repos:\n  web: /web\n")

    def test_org_restricts_it_to_the_org_it_names(self):
        os.chdir(self.main_checkout)
        cwd = os.getcwd()
        self.assertEqual(self.main("--org", "beta"), (1, "", (
            "swarmforge: no repo checkout of beta holds %s\n" % cwd)))
        self.assertEqual(self.contents(), self.text)
        self.assertEqual(self.main("--org", "acme")[:2],
                         (0, "api: %s\n" % self.path("api")))
        self.assertEqual(self.contents(), "repos:\n  web: /web\n")

    def test_swarmforge_org_does_not_pick_the_org(self):
        os.environ[orgs.ORG_ENV] = "beta"
        os.chdir(self.main_checkout)
        self.assertEqual(self.main(), (0, "api: %s\n" % self.path("api"), ""))
        self.assertEqual(self.contents(), "repos:\n  web: /web\n")

    def test_a_directory_in_no_listed_repo_is_refused(self):
        os.makedirs(self.path("elsewhere"))
        os.chdir(self.path("elsewhere"))
        self.assertEqual(self.main(), (1, "", (
            "swarmforge: no repo checkout of any org holds %s\n"
            % os.getcwd())))
        self.assertEqual(self.contents(), self.text)


if __name__ == "__main__":
    unittest.main()
