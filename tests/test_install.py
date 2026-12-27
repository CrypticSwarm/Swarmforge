#!/usr/bin/env python3
"""Tests for install.sh, run against a temporary HOME. Run: python3 tests/test_install.py"""

import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
MARKER = "# Added by Swarmforge installer"


class InstallTests(unittest.TestCase):
    """install.sh copied into a checkout whose path holds a space, `bin` linked to this one's."""

    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        self.home = os.path.join(tmp, "home")
        os.makedirs(self.home)
        checkout = os.path.join(tmp, "s f")
        os.makedirs(checkout)
        self.script = shutil.copy(os.path.join(REPO_ROOT, "install.sh"), checkout)
        os.symlink(os.path.join(REPO_ROOT, "bin"), os.path.join(checkout, "bin"))
        self.env = {"HOME": self.home, "PATH": os.environ.get("PATH", "/usr/bin:/bin")}

    def install(self, shell, rc_file=None):
        env = dict(self.env, SHELL=shell)
        if rc_file:
            env["OC_RC_FILE"] = os.path.join(self.home, rc_file)
        return subprocess.run(["bash", self.script], env=env, capture_output=True,
                              text=True, timeout=60, check=True)

    def rc(self, name):
        with open(os.path.join(self.home, name)) as handle:
            return handle.read()

    def assertBlocks(self, text, *suffixes):
        """`text` is one marked block per suffix: the alias, then each completion line."""
        lines = text.split("\n")
        self.assertEqual(lines[-1], "")
        blocks = [lines[i:i + 3] for i in range(0, len(lines) - 1, 3)]
        self.assertEqual(len(blocks), len(suffixes))
        for block, suffix in zip(blocks, suffixes):
            self.assertEqual(block[:2], ["", MARKER])
            self.assertTrue(block[2].endswith(suffix), block[2])

    def test_a_bash_rc_gets_the_alias_and_bash_completion_that_load(self):
        self.install("/bin/bash")
        self.assertBlocks(self.rc(".bashrc"), " launch opencode'", ' completion bash)"')
        loaded = subprocess.run(
            ["bash", "--norc", "--noprofile", "-c",
             'source "$1"; complete -p swarmforge; alias oc', "bash",
             os.path.join(self.home, ".bashrc")],
            env=self.env, capture_output=True, text=True, timeout=60, check=True)
        self.assertEqual(loaded.stdout.splitlines()[0],
                         "complete -F _swarmforge_complete swarmforge")
        self.assertIn("/s\\ f/bin/swarmforge launch opencode'", loaded.stdout)

    def test_a_zsh_rc_gets_zsh_completion(self):
        self.install("/usr/bin/zsh")
        self.assertBlocks(self.rc(".zshrc"), " launch opencode'", ' completion zsh)"')
        self.assertIn('eval "$(', self.rc(".zshrc"))

    def test_rerunning_adds_only_what_is_missing(self):
        self.install("/bin/bash")
        full = self.rc(".bashrc")
        with open(os.path.join(self.home, ".bashrc"), "w") as handle:
            handle.write("\n".join(full.split("\n")[:3]) + "\n")
        second = self.install("/bin/bash")
        self.assertIn("Alias already configured", second.stdout)
        self.assertIn("Completion added", second.stdout)
        third = self.install("/bin/bash")
        self.assertIn("Completion already configured", third.stdout)
        self.assertEqual(self.rc(".bashrc"), full)

    def test_an_rc_of_neither_shell_gets_the_alias_but_no_completion(self):
        result = self.install("/bin/bash", rc_file=".profile")
        self.assertBlocks(self.rc(".profile"), " launch opencode'")
        self.assertIn("Not enabling shell completion", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
