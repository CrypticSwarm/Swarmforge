#!/usr/bin/env python3
"""Tests for swarmforge.doctor.

Host checks must stay read-only, honor Make overrides, and hide secrets.
Run: python3 tests/test_doctor.py
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).absolute().parent
REPO_ROOT = HERE.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness_fixtures import ORG_VARIABLES
from swarmforge import doctor, harness, orgs
from swarmforge.tongs.secrets import UnmappedSecretError
from swarmforge.workspace import Kind, Workspace


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = {key: "" for key in ("image", "data_dir", "home_dir", "user_config", "org_config",
                         "repo_config", "user_assets", "org_assets", "repo_tongs", "org_root", "gitconfig", "env_file",
                         "env_file_defaulted")}
        self.settings.update(image="test:local", data_dir=str(self.root / "data"),
                             user_config=str(self.root / "config"), user_assets=str(self.root / "assets"),
                             skills=str(REPO_ROOT / "skills"), commands=str(REPO_ROOT / "commands"))
        self.commands = []
        environment = {key: value for key, value in os.environ.items()
                       if key not in ORG_VARIABLES}
        environment[orgs.USER_ASSETS_ENV] = str(self.root / "assets")
        patch = mock.patch.dict(os.environ, environment, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def fake_probe(self, argv, **kwargs):
        self.commands.append(argv)
        output = ""
        if argv[:2] == ["make", "--version"]:
            output = "GNU Make 3.81"
        elif argv[:2] == ["make", "--no-print-directory"]:
            output = json.dumps(self.settings)
        elif argv[:2] == ["docker", "info"]:
            output = "linux\n"
        elif argv[0] == "git":
            return subprocess.CompletedProcess(argv, 1, "", "")
        return subprocess.CompletedProcess(argv, 0, output, "")

    def inspect(self, harnesses=None, org=None):
        with mock.patch.object(doctor, "probe", side_effect=self.fake_probe), \
                mock.patch.object(doctor.shutil, "which", return_value="/bin/tool"):
            return doctor.inspect(REPO_ROOT, self.root, harnesses or ["codex"], org=org)

    def write_org(self, name, text):
        (self.root / "assets" / "orgs").mkdir(parents=True, exist_ok=True)
        (self.root / "assets" / "orgs" / (name + ".yaml")).write_text(text)

    def write_acme(self, repo):
        self.write_org("acme", "root: /org/root\nharnesses:\n  opencode:\n"
                       "    data_dir: /org/opencode\n    args: --profile work\n"
                       "repos:\n  api: %s\n" % repo)

    def check(self, report, name):
        return next(c for c in report.checks if c.name == name)

    def config_argv(self, harness):
        return next(cmd for cmd in self.commands if "doctor-config_" + harness in cmd)

    def test_checks_never_run_mutations_or_provider_commands(self):
        report = self.inspect()
        self.assertEqual(report.exit_code, 0)
        docker_commands = [cmd for cmd in self.commands if cmd[0] == "docker"]
        self.assertEqual([cmd[1] for cmd in docker_commands], ["info", "buildx", "image"])
        self.assertFalse((self.root / "data").exists())
        self.assertFalse((self.root / "config").exists())
        self.assertTrue(any(c.name == "codex.authentication" and c.status == "WARN" for c in report.checks))

    def test_shared_tong_layers_are_checked_once_across_harnesses(self):
        with mock.patch.object(doctor, "tong_checks", wraps=doctor.tong_checks) as checks:
            report = self.inspect(["codex", "claude"])
        self.assertEqual(set(report.settings), {"codex", "claude"})
        checks.assert_called_once()
        self.assertEqual(sum(c.name == "tongs" for c in report.checks), 1)
        for name in ("codex", "claude"):
            self.assertTrue(any(c.name == name + ".image" for c in report.checks))

    def test_distinct_tong_layers_are_each_checked(self):
        original = self.fake_probe

        def per_harness_settings(argv, **kwargs):
            result = original(argv, **kwargs)
            if "doctor-config_claude" in argv:
                settings = dict(self.settings, org_assets=str(self.root / "other-org"))
                result.stdout = json.dumps(settings)
            return result

        with mock.patch.object(doctor, "probe", side_effect=per_harness_settings), \
                mock.patch.object(doctor.shutil, "which", return_value="/bin/tool"), \
                mock.patch.object(doctor, "tong_checks", wraps=doctor.tong_checks) as checks:
            report = doctor.inspect(REPO_ROOT, self.root, ["codex", "claude"])
        self.assertEqual(checks.call_count, 2)
        self.assertEqual(sum(c.name == "tongs" for c in report.checks), 2)

    def test_missing_tools_fail_cleanly_and_skip_make(self):
        with mock.patch.object(doctor.shutil, "which", return_value=None), \
                mock.patch.object(doctor, "probe") as probe:
            report = doctor.inspect(REPO_ROOT, self.root, ["codex"])
        self.assertEqual(report.exit_code, 1)
        probe.assert_not_called()

    def test_failed_image_inspection_is_actionable(self):
        original = self.fake_probe

        def missing_image(argv, **kwargs):
            if argv[:3] == ["docker", "image", "inspect"]:
                return subprocess.CompletedProcess(argv, 1, "", "error")
            return original(argv, **kwargs)

        with mock.patch.object(doctor, "probe", side_effect=missing_image), \
                mock.patch.object(doctor.shutil, "which", return_value="/bin/tool"):
            report = doctor.inspect(REPO_ROOT, self.root, ["codex"])
        image = next(c for c in report.checks if c.name == "codex.image")
        self.assertEqual(image.status, "FAIL")
        self.assertIn("build_codex", image.remedy)

    def test_broken_directory_parent_fails_without_creating_anything(self):
        obstacle = self.root / "file"
        obstacle.write_text("file")
        self.assertFalse(doctor.writable_directory(obstacle / "child"))
        (self.root / "dangling").symlink_to(self.root / "absent")
        self.assertFalse(doctor.writable_directory(self.root / "dangling"))
        self.assertTrue(doctor.writable_directory(self.root / "new" / "nested"))
        self.assertFalse((self.root / "new").exists())

    def test_json_is_one_parseable_report(self):
        report = self.inspect()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            doctor.display(report, True)
        result = json.loads(out.getvalue())
        self.assertEqual(result["exit_code"], 0)
        self.assertIsInstance(result["checks"], list)

    def test_provider_is_checked_but_never_executed_or_disclosed(self):
        assets = self.root / "assets"
        (assets / "tongs").mkdir(parents=True)
        (assets / "tongs" / "service.yaml").write_text(
            'lifecycle: session\nimage: example:local\ninterface:\n  kind: none\n'
            'readiness:\n  mode: none\nenv:\n  TOKEN: "${secret:vault:private-reference}"\n')
        (assets / "secret-providers.yaml").write_text('providers:\n  vault: ["provider-tool", "{ref}"]\n')
        report = self.inspect()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            doctor.display(report, True)
        self.assertIn("Secret-provider executable found", out.getvalue())
        self.assertNotIn("private-reference", out.getvalue())
        self.assertNotIn("provider-tool", [cmd[0] for cmd in self.commands])

    def test_selectors_of_one_ref_check_its_provider_once(self):
        definition = {"lifecycle": "session", "image": "x", "interface": {"kind": "none"},
                      "readiness": {"mode": "none"},
                      "env": {"ID": "${secret:sts:deploy#Id}", "KEY": "${secret:sts:deploy#Key}",
                              "OTHER": "${secret:sts:audit#Id}"}}
        with mock.patch.object(doctor.tongs, "merge_tongs", return_value={
                "service": {"source": "user", "definition": definition}}), \
                mock.patch.object(doctor, "secret_provider_command",
                                  return_value=["provider-tool"]) as command:
            self.inspect()
        self.assertEqual([c.args[1:] for c in command.call_args_list],
                         [("sts", "deploy"), ("sts", "audit")])

    def test_unmapped_structured_provider_fails_without_disclosing_reference(self):
        definition = {"lifecycle": "session", "image": "x", "interface": {"kind": "none"},
                      "readiness": {"mode": "none"}, "env": {"TOKEN": "${secret:vault:private}"}}
        with mock.patch.object(doctor.tongs, "merge_tongs", return_value={
                "service": {"source": "user", "definition": definition}}), \
                mock.patch.object(doctor, "secret_provider_command", side_effect=UnmappedSecretError("vault", "private")):
            report = self.inspect()
        self.assertEqual(report.exit_code, 1)
        self.assertFalse(any("private" in c.detail for c in report.checks))

    def test_missing_provider_mapping_fails(self):
        with mock.patch.object(doctor.tongs, "discover", return_value=[]), \
                mock.patch.object(doctor.tongs, "merge_tongs", return_value={
                    "service": {"source": "user", "definition": {
                        "lifecycle": "session", "image": "x", "interface": {"kind": "none"},
                        "readiness": {"mode": "none"}, "env": {"TOKEN": "${secret:missing:private}"}}}}):
            report = self.inspect()
        self.assertEqual(report.exit_code, 1)
        self.assertTrue(any(c.name == "tong.service.provider" and c.status == "FAIL" for c in report.checks))

    def test_timeouts_and_missing_executables_are_clean_failures(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("docker", 15)):
            with self.subTest(error=error), mock.patch.object(subprocess, "run", side_effect=error):
                self.assertEqual(doctor.probe(["docker", "info"]).returncode, 1)

    def test_make_exports_actual_defaults_for_every_harness(self):
        env = {key: value for key, value in os.environ.items() if key != "DATA_DIR"}
        for name in harness.names():
            with self.subTest(harness=name):
                result = subprocess.run(doctor.make_command(REPO_ROOT, self.root, "doctor-config_" + name),
                                        capture_output=True, text=True, check=True, env=env)
                settings = json.loads(result.stdout)
                self.assertTrue(settings["image"])
                self.assertTrue(settings["data_dir"].endswith("/" + name))
                if settings["home_dir"]:
                    self.assertEqual(settings["home_dir"], settings["data_dir"] + "/home")

    def test_a_make_error_is_reported_with_the_failure(self):
        os.environ["CLAUDE_HOME_DIR"] = str(self.root)
        real_probe = doctor.probe

        def probe(argv, **kwargs):
            if "doctor-config_claude" in argv:
                return real_probe(argv, **kwargs)
            return self.fake_probe(argv, **kwargs)

        with mock.patch.object(doctor, "probe", side_effect=probe), \
                mock.patch.object(doctor.shutil, "which", return_value="/bin/tool"):
            report = doctor.inspect(REPO_ROOT, self.root, ["claude"])
        settings = self.check(report, "claude.settings")
        self.assertEqual(settings.status, "FAIL")
        self.assertEqual(settings.detail, "Could not resolve Makefile settings. CLAUDE_HOME_DIR "
                         "was removed: set DATA_DIR instead; the home dir is DATA_DIR/home.")

    def test_make_export_preserves_environment_overrides_and_shell_characters(self):
        strange_path = str(self.root / "space ' dollar $ backtick ` quote \"")
        env = dict(os.environ, DATA_DIR=strange_path.replace("$", "$$"),
                   CODEX_IMG="custom:tag", SWARMFORGE_USER_CONFIG_DIR=strange_path.replace("$", "$$"))
        result = subprocess.run(doctor.make_command(REPO_ROOT, self.root, "doctor-config_codex"),
                                capture_output=True, text=True, check=True, env=env)
        settings = json.loads(result.stdout)
        self.assertEqual(settings["data_dir"], strange_path)
        self.assertEqual(settings["home_dir"], strange_path + "/home")
        self.assertEqual(settings["user_config"], strange_path)
        self.assertEqual(settings["image"], "custom:tag")

    def test_the_org_listing_the_project_is_reported_and_applied(self):
        self.write_acme(self.root)
        report = self.inspect(["opencode", "codex"])
        org = self.check(report, "org")
        self.assertEqual(org.status, "PASS")
        self.assertEqual(org.detail, "acme (repo api): %s" % (self.root / "assets/orgs/acme.yaml"))
        self.assertEqual(self.config_argv("opencode")[-4:], [
            "WORKSPACE_DIR=" + str(self.root), "SWARMFORGE_ORG_CONFIG_ROOT=/org/root",
            "DATA_DIR=/org/opencode", "OPENCODE_ARGS=--profile work"])
        self.assertNotIn("OPENCODE_ARGS=--profile work", self.config_argv("codex"))

    def test_the_project_holding_the_directory_is_reported(self):
        self.write_org("acme", "repos:\n  api: %s\nprojects:\n  shop:\n"
                       "    root: %s\n    repos: [api]\n"
                       % (str(self.root) + "-api", self.root))
        report = self.inspect()
        self.assertEqual(self.check(report, "org").detail,
                         "acme (project shop): %s" % (self.root / "assets/orgs/acme.yaml"))
        project = self.check(report, "project")
        self.assertEqual((project.status, project.detail), ("PASS", str(self.root)))

    def test_a_project_workspace_is_launchable_with_no_workspace_tong_layer(self):
        (self.root / ".swarmforge" / "tongs").mkdir(parents=True)
        (self.root / ".swarmforge" / "tongs" / "gh.yaml").write_text("image: x\n")
        env_file = self.root / ".swarmforge" / "env"
        env_file.write_text("A=1\n")
        resolved = Workspace(Kind.PROJECT_WORKSPACE, str(self.root), False, None, ())
        for defaulted, status in (("file", "SKIP"), ("", "PASS")):
            self.settings.update(env_file=str(env_file), env_file_defaulted=defaulted)
            with self.subTest(defaulted=defaulted), \
                    mock.patch.object(doctor, "resolve_workspace", return_value=resolved), \
                    mock.patch.object(doctor, "tong_checks", wraps=doctor.tong_checks) as checks:
                report = self.inspect()
                self.assertEqual(self.check(report, "project").status, "PASS")
                self.assertEqual(self.check(report, "codex.env_file").status, status)
                self.assertIsNone(checks.call_args.args[2])
                self.assertFalse([c for c in report.checks if c.name.startswith("tong.gh")])

    def test_variables_the_environment_sets_are_left_to_it(self):
        self.write_acme(self.root)
        os.environ.update(DATA_DIR="/mine", SWARMFORGE_ORG_CONFIG_ROOT="")
        self.inspect(["opencode"])
        self.assertEqual(self.config_argv("opencode")[-2:], [
            "WORKSPACE_DIR=" + str(self.root), "OPENCODE_ARGS=--profile work"])

    def test_no_org_passes_and_adds_no_variables(self):
        self.write_acme(self.root / "elsewhere")
        report = self.inspect(["opencode"])
        self.assertEqual(self.check(report, "org").status, "PASS")
        self.assertIn("No org applies", self.check(report, "org").detail)
        self.assertEqual(self.config_argv("opencode")[-1], "WORKSPACE_DIR=" + str(self.root))

    def test_an_org_picked_by_name_says_how_it_was_picked(self):
        self.write_acme(self.root / "elsewhere")
        report = self.inspect(["opencode"], org="acme")
        self.assertIn("(picked by --org)", self.check(report, "org").detail)
        self.assertIn("OPENCODE_ARGS=--profile work", self.config_argv("opencode"))
        os.environ[orgs.ORG_ENV] = "acme"
        self.assertIn("(picked by SWARMFORGE_ORG)", self.check(self.inspect(), "org").detail)

    def test_a_broken_org_fails_and_the_rest_is_still_checked(self):
        self.write_org("acme", "bogus: key\n")
        report = self.inspect()
        org = self.check(report, "org")
        self.assertEqual(org.status, "FAIL")
        self.assertIn("acme.yaml: unknown key bogus", org.detail)
        self.assertIn(str(self.root / "assets/orgs"), org.remedy)
        self.assertEqual(self.check(report, "codex.settings").status, "PASS")
        self.assertEqual(report.exit_code, 1)

    def test_skipped_bad_tong_is_not_reported_as_success(self):
        def broken_discovery(layers):
            print("tongs: skipping malformed definition", file=sys.stderr)
            return []
        with mock.patch.object(doctor.tongs, "discover", side_effect=broken_discovery):
            report = self.inspect()
        self.assertEqual(report.exit_code, 1)


if __name__ == "__main__":
    unittest.main()
