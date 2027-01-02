#!/usr/bin/env python3
"""Tests for swarmforge.harness.workspace_context.

Run: python3 tests/test_harness_workspace_context.py
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge import harness
from swarmforge.harness import workspace_context as wc
from swarmforge.harness.spec import Context

from git_fixtures import git
from harness_fixtures import fake_spec, write_file

LAYER_TEXT = "# From the layers\r\nkeep \xe9 this"


class WorkspaceContextCase(unittest.TestCase):
    REPOS = [{"name": "web", "path": "/repos/acme-shop/web"},
             {"name": "api", "path": "/repos/acme-shop/api"}]

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="swarmforge-wc-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.spec = fake_spec(instructions_file="{home}/.fake/AGENTS.md")
        self.ctx = Context("fake", self.home, self.tmp + "/cfg", "", "", "", "")
        self.path = os.path.join(self.home, ".fake", "AGENTS.md")

    def apply(self, repos=None, branch="main"):
        environ = {} if repos is None else {wc.REPOS_ENV: json.dumps(repos)}
        wc.apply(self.spec, self.ctx, environ,
                 head=lambda path: "on branch `%s`" % branch)

    def read_bytes(self):
        with open(self.path, "rb") as handle:
            return handle.read()


class Section(WorkspaceContextCase):
    def test_the_section_follows_what_the_layers_wrote(self):
        write_file(self.path, LAYER_TEXT)
        self.apply(self.REPOS)
        text = wc.read_text(self.path)
        self.assertTrue(text.startswith(LAYER_TEXT + "\n" + wc.BEGIN))
        self.assertIn("- `web` at `/repos/acme-shop/web`, on branch `main`", text)
        self.assertIn("- `api` at `/repos/acme-shop/api`, on branch `main`", text)
        self.assertIn("`AGENTS.md`", text)
        self.assertIn("`repo` argument", text)
        self.assertTrue(text.endswith(wc.END + "\n"))

    def test_a_relaunch_replaces_the_section_rather_than_adding_one(self):
        write_file(self.path, LAYER_TEXT)
        self.apply(self.REPOS, branch="main")
        self.apply(self.REPOS, branch="feature")
        text = wc.read_text(self.path)
        self.assertEqual(text.count(wc.BEGIN), 1)
        self.assertIn("on branch `feature`", text)
        self.assertNotIn("on branch `main`", text)

    def test_a_session_without_repos_removes_the_section_byte_for_byte(self):
        for original in (LAYER_TEXT + "\n", "one\r\ntwo\r\n", ""):
            with self.subTest(original=original):
                write_file(self.path, original)
                self.apply(self.REPOS)
                self.apply()
                self.assertEqual(self.read_bytes(), original.encode("utf-8"))

    def test_removal_never_joins_the_lines_around_the_section(self):
        """The section starts on a line of its own, so text with no final
        newline keeps the one added before it, and whatever was written
        after the section keeps its own line."""
        for before, after in (("A", "A\nB\n"), ("A\n", "A\nB\n"), ("", "B\n")):
            with self.subTest(before=before):
                write_file(self.path, before)
                self.apply(self.REPOS)
                with open(self.path, "a", encoding="utf-8") as handle:
                    handle.write("B\n")
                self.apply()
                self.assertEqual(wc.read_text(self.path), after)

    def test_bytes_that_are_not_utf8_survive_the_add_and_the_removal(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "wb") as handle:
            handle.write(b"caf\xe9\r\n")
        self.apply(self.REPOS)
        self.assertTrue(self.read_bytes().startswith(
            b"caf\xe9\r\n" + wc.BEGIN.encode()))
        self.apply()
        self.assertEqual(self.read_bytes(), b"caf\xe9\r\n")

    def test_claude_s_missing_config_gets_a_file_of_the_section_alone(self):
        """Claude's config destination holds no CLAUDE.md unless a layer
        brings one, and may not exist yet when no layer brings anything."""
        self.spec = harness.get("claude").SPEC
        self.path = os.path.join(self.ctx.config_dest, "CLAUDE.md")
        self.apply(self.REPOS)
        self.assertEqual(wc.read_text(self.path), wc.section([
            ("web", "/repos/acme-shop/web", "on branch `main`"),
            ("api", "/repos/acme-shop/api", "on branch `main`")]))
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o644)
        self.apply()
        self.assertNotIn(wc.BEGIN, wc.read_text(self.path))

    def test_a_session_without_repos_leaves_a_file_with_no_section_untouched(self):
        write_file(self.path, LAYER_TEXT)
        before = os.stat(self.path)
        self.apply()
        after = os.stat(self.path)
        self.assertEqual((before.st_ino, before.st_mtime_ns),
                         (after.st_ino, after.st_mtime_ns))

    def test_a_session_without_repos_creates_nothing(self):
        self.apply()
        self.assertFalse(os.path.lexists(os.path.dirname(self.path)))

    def test_a_symlinked_file_is_replaced_and_its_target_left_alone(self):
        """The link may name a file the persistent home shares with another
        harness or the host; the session reads the same text either way."""
        target = write_file(os.path.join(self.tmp, "shared.md"), LAYER_TEXT)
        os.makedirs(os.path.dirname(self.path))
        os.symlink(target, self.path)
        self.apply(self.REPOS)
        self.assertFalse(os.path.islink(self.path))
        self.assertTrue(wc.read_text(self.path).startswith(LAYER_TEXT + "\n"))
        self.assertEqual(wc.read_text(target), LAYER_TEXT)

    def test_a_regular_file_keeps_its_mode(self):
        write_file(self.path, LAYER_TEXT, mode=0o600)
        self.apply(self.REPOS)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_a_waived_file_is_never_written(self):
        self.spec = fake_spec()
        self.apply(self.REPOS)
        self.assertFalse(os.path.lexists(self.home))


class MalformedRepos(WorkspaceContextCase):
    def test_a_malformed_value_is_refused_before_the_file_is_touched(self):
        write_file(self.path, LAYER_TEXT)
        for value in ("{", "{}", "[]", '["web"]', '[{"name": "web"}]',
                      '[{"name": "web", "path": "web"}]',
                      '[{"name": "", "path": "/repos/web"}]',
                      '[{"name": "we\\nb", "path": "/repos/web"}]'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    wc.apply(self.spec, self.ctx, {wc.REPOS_ENV: value})
                self.assertEqual(wc.read_text(self.path), LAYER_TEXT)


class StartingHead(unittest.TestCase):
    """HEAD is read with git itself, from a real repository."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="swarmforge-wc-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "web")
        git(self.tmp, "init", "-q", "-b", "trunk", self.repo)

    def test_a_branch_not_yet_born_is_the_branch(self):
        self.assertEqual(wc.starting_head(self.repo), "on branch `trunk`")

    def test_a_detached_head_is_a_short_commit(self):
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "one")
        commit = git(self.repo, "rev-parse", "--short", "HEAD")
        git(self.repo, "checkout", "-q", "--detach")
        self.assertEqual(wc.starting_head(self.repo),
                         "detached at `%s`" % commit)

    def test_git_dir_in_the_environment_cannot_redirect_the_read(self):
        other = os.path.join(self.tmp, "other")
        git(self.tmp, "init", "-q", "-b", "elsewhere", other)
        with mock.patch.dict(os.environ, {"GIT_DIR": other + "/.git"}):
            self.assertEqual(wc.starting_head(self.repo), "on branch `trunk`")

    def test_an_unreadable_head_is_said_and_warned_about(self):
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            head = wc.starting_head(os.path.join(self.tmp, "missing"))
        self.assertEqual(head, "with a HEAD that could not be read")
        self.assertIn("missing", captured.getvalue())


if __name__ == "__main__":
    unittest.main()
