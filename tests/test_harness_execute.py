#!/usr/bin/env python3
"""Behavior tests for swarmforge.harness.execute, the pre-exec driver.

The driver is the last thing that runs before the session's harness does, and
what it hands to execve is the whole of what that harness knows about itself:
the environment carries claude's config directory and its credential store, and
the argv carries the settings file that decides whose permissions, hooks, and
env the session runs under. An env delta lost here is a session that cannot
find its secrets or silently runs on the checkout's own settings.

Those deltas are claude's alone, and this file pins them one at a time and
then all together, as a run on a linked worktree has them. The rest is what
the driver owns whatever it starts: the argv it accepts, which harness may
shape its own exec, and the signal dispositions it clears. Whether a harness
on the default hook is exec'd byte-identically to a direct exec of its binary
is a question about the registry rather than about claude, and
tests/test_harness_conformance.py asks it of every registered harness.

Every guarantee here is checked by running the driver with a recording execve
and reading the call it made, so a dropped variable or a reordered argv fails a
test rather than surfacing as a session that lost its history.

Nothing here may write outside the temporary directory, and nothing may read
the live /run/swarmforge the development host has:
`harness_fixtures.redirected` replaces every path the harness under test pins
-- its config destination, the destinations it names outright, and the paths
it hands to the anvil uid -- along with the three paths claude names as module
constants, for the duration of each run.

Run: python3 tests/test_harness_execute.py
"""

import contextlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the launcher's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# `python3 -m unittest tests.<module>` does not put this directory on the path.
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge import harness
from swarmforge.harness import claude, execute, init, spec, workspace_context

from harness_fixtures import (
    fake_spec,
    read_file,
    redirected,
    refused_exec,
    staged,
    write_file,
)


class ExecuteCase(unittest.TestCase):
    """Runs the driver with a recording execve over a staged container.

    The settings file, the wrapper directory, and the config destination
    claude's hook names all stand in the staging tree, so a test never reads
    the live /run/swarmforge the development host has. The execve stub returns
    instead of replacing the process, which is the one thing the real call
    cannot do.
    """

    ARGS = ["--model", "sonnet", "run the thing"]

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="swarmforge-exec-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.shared = os.path.join(self.home, ".claude")
        self.dest = staged(self.tmp, "config_dest")
        self.wrapper = staged(self.tmp, "wrapper_dir")
        self.settings = staged(self.tmp, "settings_file")
        self.libdir = os.path.join(self.tmp, "lib")
        self.recorded = []
        # The driver defaults these and the stubbed execve returns, so EPIPE would kill the suite.
        for sig in execute.IGNORED_SIGNALS:
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))

    def env(self, **overrides):
        """The environment the container hands the driver's launch.

        The two PYTHON* variables are the launch's own: the entrypoint sets
        them so the module can be imported and so interpreter startup leaves
        the locale alone.
        """
        environ = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/root",
            "TERM": "xterm-256color",
            "SWARMFORGE_CONFIG_ORG_DIR": "/run/swarmforge/config/org",
            "SWARMFORGE_TONG_MCP_FILE": "/run/swarmforge/tong-mcp.json",
            "PYTHONPATH": self.libdir,
            "PYTHONCOERCECLOCALE": "0",
        }
        environ.update(overrides)
        return {name: value for name, value in environ.items() if value is not None}

    def passed_through(self, environ):
        """The container environment as the harness must inherit it."""
        expected = dict(environ)
        for var in execute.LAUNCH_VARS:
            expected.pop(var, None)
        expected["HOME"] = self.home
        return expected

    def execute(self, name, args=None, environ=None):
        """Run the driver for `name`, recording the exec it performs."""
        environ = self.env() if environ is None else environ
        with redirected(name, self.tmp):
            status = execute.run(
                name, self.home, self.ARGS if args is None else args,
                environ, execv=self.record)
        self.assertEqual(status, 0)
        self.assertEqual(len(self.recorded), 1)
        return self.recorded[-1]

    def record(self, file, argv, env):
        """Stand in for execve, which never returns to its caller."""
        self.recorded.append((file, argv, env))

    def stage_settings(self):
        return write_file(self.settings, "{}\n")

    def stage_wrapper(self, mode=0o755):
        return write_file(
            os.path.join(self.wrapper, "git"), "#!/bin/sh\nexec git \"$@\"\n",
            mode=mode)


class InheritedDispositions(ExecuteCase):
    """What the interpreter's own startup leaves behind for the exec.

    The driver is a python module standing between the container and the
    binary, and an interpreter arranges its process for itself before any of
    this runs. What survives the exec is what the harness lives with, so the
    driver has to undo the arrangement rather than pass it on.
    """

    def test_the_ignored_signal_dispositions_are_defaulted_for_the_exec(self):
        """The interpreter ignores SIGPIPE and SIGXFSZ at startup, and an
        ignored disposition survives exec: left in place, every harness --
        and every process it spawns -- would see EPIPE write errors where a
        direct exec died silently on a closed pipe."""
        self.assertEqual(
            execute.IGNORED_SIGNALS, (signal.SIGPIPE, signal.SIGXFSZ))
        for sig in execute.IGNORED_SIGNALS:
            signal.signal(sig, signal.SIG_IGN)

        seen = {}

        def record(file, argv, env):
            for sig in execute.IGNORED_SIGNALS:
                seen[sig] = signal.getsignal(sig)

        with redirected("grok", self.tmp):
            status = execute.run(
                "grok", self.home, [], self.env(), execv=record)

        self.assertEqual(status, 0)
        self.assertEqual(
            seen,
            {sig: signal.SIG_DFL for sig in execute.IGNORED_SIGNALS})


class ClaudeSettingsArgv(ExecuteCase):
    """The settings file and the scopes claude reads it beside.

    Settings named on the command line outrank every file, which is how the
    org layer beats the checkout's own .claude/settings.json. The flags lead
    the session's arguments, and the sources are the three scopes claude may
    still discover for itself -- `user` among them because that scope carries
    skills, commands, and agents discovery. A run whose settings file was never
    built has to be left alone rather than pointed at a path that is not there.
    """

    def test_the_settings_flags_lead_the_session_arguments(self):
        self.stage_settings()

        _, argv, _ = self.execute("claude")

        self.assertEqual(argv, [
            "/usr/local/bin/claude",
            "--settings", self.settings,
            "--setting-sources", "user,project,local",
        ] + self.ARGS)

    def test_the_setting_sources_name_exactly_three_scopes(self):
        """One word, comma-separated: a stray space would make it two
        arguments and claude would read the rest as a prompt."""
        self.stage_settings()

        _, argv, _ = self.execute("claude")

        self.assertEqual(
            argv[argv.index("--setting-sources") + 1].split(","),
            ["user", "project", "local"])

    def test_a_run_without_a_settings_file_keeps_its_argv(self):
        _, argv, _ = self.execute("claude")

        self.assertEqual(argv, ["/usr/local/bin/claude"] + self.ARGS)


class ClaudeGitWrapperPath(ExecuteCase):
    """The wrapper directory leads PATH exactly when a wrapper stands there.

    Every git command the session runs goes through whatever stands first on
    PATH, so the directory is prepended only for the workspace whose worktree
    paths the root phase decided to rewrite. A directory placed ahead of the
    real git with nothing runnable in it is worse than useless: it is a PATH
    entry the session pays for on every lookup and a rewrite nobody asked for
    the moment something lands there.
    """

    def test_an_installed_wrapper_leads_the_path(self):
        self.stage_wrapper()

        _, _, env = self.execute("claude")

        self.assertEqual(env["PATH"], self.wrapper + ":" + self.env()["PATH"])

    def test_a_run_without_a_wrapper_keeps_its_path(self):
        _, _, env = self.execute("claude")

        self.assertEqual(env["PATH"], self.env()["PATH"])

    def test_a_wrapper_nothing_may_run_keeps_its_path(self):
        """The shell reaches a file on PATH only if it may execute it, so a
        wrapper without the bits is a rewrite that never happens."""
        self.stage_wrapper(mode=0o644)

        _, _, env = self.execute("claude")

        self.assertEqual(env["PATH"], self.env()["PATH"])


class ClaudeEnvironment(ExecuteCase):
    """The two directories claude is told about, and nothing besides.

    One names the config destination the root phases merged, the other the
    credential store. The store is named rather than linked because
    credentials are written by rename, which replaces a link with a
    container-local file, and claude's token-refresh lock sits in the same
    directory, so concurrent containers rotate the shared token one at a time.
    A session that inherits neither reads an unmerged config and logs in again.
    """

    def test_the_environment_gains_exactly_the_two_directories(self):
        environ = self.env()

        _, _, env = self.execute("claude", environ=environ)

        expected = self.passed_through(environ)
        expected["CLAUDE_CONFIG_DIR"] = self.dest
        expected["CLAUDE_SECURESTORAGE_CONFIG_DIR"] = self.shared
        self.assertEqual(env, expected)

    def test_the_credential_store_is_named_and_nothing_more(self):
        """The hook only says where the store is. Standing a link there, or
        a directory the shared home did not already have, is what a
        rename-based write would replace with a container-local file, taking
        the token with it when the container ends."""
        _, _, env = self.execute("claude")

        store = env["CLAUDE_SECURESTORAGE_CONFIG_DIR"]
        self.assertFalse(os.path.islink(store))
        self.assertFalse(os.path.exists(store))

    def test_the_credential_store_is_where_the_state_links_point(self):
        """The links the root phase makes and the directory the exec names are
        the same shared home; a disagreement puts the session's history in one
        directory and its token in another."""
        with redirected("claude", self.tmp):
            staged = harness.get("claude").SPEC
            init.link_state(staged, init.asset_context(staged, self.home, {}))
        _, _, env = self.execute("claude")

        parents = {
            os.path.dirname(os.readlink(os.path.join(self.dest, entry)))
            for entry in claude.STATE_DIRS + claude.STATE_FILES
        }
        self.assertEqual(parents, {env["CLAUDE_SECURESTORAGE_CONFIG_DIR"]})

    def test_the_whole_exec_with_every_delta_active(self):
        """Every claude delta at once, argv and environment compared whole.

        The deltas are exercised one at a time above; a run on a linked
        worktree has them all live together, and this is the exec that run
        performs -- so an interaction between them, or a delta the piecewise
        tests missed, fails here.
        """
        self.stage_settings()
        self.stage_wrapper()
        environ = self.env()

        file, argv, env = self.execute("claude", environ=environ)

        self.assertEqual(file, "/usr/local/bin/claude")
        self.assertEqual(argv, [
            "/usr/local/bin/claude",
            "--settings", self.settings,
            "--setting-sources", "user,project,local",
        ] + self.ARGS)
        expected = self.passed_through(environ)
        expected["PATH"] = self.wrapper + ":" + environ["PATH"]
        expected["CLAUDE_CONFIG_DIR"] = self.dest
        expected["CLAUDE_SECURESTORAGE_CONFIG_DIR"] = self.shared
        self.assertEqual(env, expected)


class DriverArgv(ExecuteCase):
    """The entrypoint's invocation is unguarded, so its argv has to hold.

    The separator is what keeps the session's own arguments out of the
    driver's: a harness invoked with none is the ordinary interactive case, and
    a driver that mistook an argument for its own would exec the wrong binary
    or none at all.
    """

    def test_too_few_arguments_are_refused(self):
        for argv in ([], ["one"], ["one", "two"]):
            with self.subTest(argv=argv):
                captured = io.StringIO()
                with contextlib.redirect_stderr(captured):
                    self.assertEqual(execute.main(argv), 2)
                self.assertIn(execute.USAGE, captured.getvalue())

    def test_arguments_without_the_separator_are_refused(self):
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            self.assertEqual(execute.main(["grok", self.home, "-x"]), 2)
        self.assertIn(execute.USAGE, captured.getvalue())

    def test_a_separator_with_nothing_after_it_starts_a_bare_harness(self):
        seen = []
        with mock.patch.object(
                execute, "run", lambda *call: seen.append(call) or 0):
            self.assertEqual(execute.main(["grok", self.home, "--"]), 0)

        name, home, args, environ = seen[0]
        self.assertEqual((name, home, args), ("grok", self.home, []))
        self.assertIs(environ, os.environ)

        _, argv, _ = self.execute("grok", args=[])
        self.assertEqual(argv, ["/usr/local/bin/grok"])

    def test_an_unregistered_harness_is_refused(self):
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            status = execute.run(
                "nosuch", self.home, [], self.env(), execv=self.record)

        self.assertEqual(status, 2)
        self.assertIn("unknown harness: nosuch", captured.getvalue())
        self.assertEqual(self.recorded, [])

    def test_the_driver_runs_against_the_staged_package(self):
        """The image copies the package under an import root and invokes the
        driver out of it with `python3 -P -m`. This stages that shape, with the
        checkout off both sys.path and the working directory, so a module that
        only resolves its imports from the repo fails here. It is run with no
        arguments, which is refused before anything is exec'd."""
        os.makedirs(self.libdir)
        shutil.copytree(
            os.path.join(REPO_ROOT, "swarmforge"),
            os.path.join(self.libdir, "swarmforge"),
            ignore=shutil.ignore_patterns("__pycache__"),
        )

        completed = subprocess.run(
            [sys.executable, "-P", "-m", "swarmforge.harness.execute"],
            env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": self.libdir},
            cwd=self.tmp, capture_output=True, text=True,
        )

        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertIn(execute.USAGE, completed.stderr)


class OpeningMessage(ExecuteCase):
    """The message file the environment names becomes the opening prompt.

    Each harness's CLI reads a word starting with `-` as an option unless
    the hook puts it out of reach, so each one is pinned with such a message.
    A message the driver cannot hand over whole refuses the session rather
    than starting it without one.
    """

    def message(self, data):
        path = os.path.join(self.tmp, "message")
        with open(path, "wb") as handle:
            handle.write(data)
        return self.env(**{spec.OPENING_MESSAGE_FILE_ENV: path})

    def refused(self, name, environ):
        return refused_exec(self, name, self.home, environ, self.tmp)

    def test_a_message_starting_with_a_dash_stays_the_prompt(self):
        environ = self.message(b"--help me fix it")
        expected = {
            "claude": ["--", "--help me fix it"],
            "codex": ["--", "--help me fix it"],
            "grok": ["--", "--help me fix it"],
            "opencode": ["--prompt=--help me fix it"],
        }
        for name, words in expected.items():
            with self.subTest(harness=name):
                self.recorded = []
                _, argv, _ = self.execute(name, args=[], environ=environ)
                self.assertEqual(argv, [execute.BIN_DIR + "/" + name] + words)

    def test_claude_never_reads_a_one_word_message_as_a_subcommand(self):
        _, argv, _ = self.execute("claude", args=[], environ=self.message(b"doctor"))

        self.assertEqual(argv, ["/usr/local/bin/claude", "--", "doctor\n"])

    def test_claude_s_settings_flags_still_lead_the_message(self):
        self.stage_settings()

        _, argv, _ = self.execute("claude", environ=self.message(b"fix it"))

        self.assertEqual(argv, [
            "/usr/local/bin/claude",
            "--settings", self.settings,
            "--setting-sources", "user,project,local",
        ] + self.ARGS + ["--", "fix it"])

    def test_a_message_at_the_size_cap_is_carried(self):
        text = "a b" + "c" * (spec.OPENING_MESSAGE_MAX_BYTES - 3)
        _, argv, _ = self.execute(
            "codex", args=[], environ=self.message(text.encode()))

        self.assertEqual(argv[-1], text)

    def test_a_message_over_the_size_cap_is_refused(self):
        data = b"a" * (spec.OPENING_MESSAGE_MAX_BYTES + 1)

        self.assertIn("over 65536 bytes", self.refused("codex", self.message(data)))

    def test_a_message_that_is_not_utf8_is_refused_without_quoting_it(self):
        printed = self.refused("codex", self.message(b"secret \xff"))

        self.assertIn("not UTF-8", printed)
        self.assertNotIn("secret", printed)
        self.assertNotIn("xff", printed)

    def test_a_message_holding_a_nul_byte_is_refused_without_quoting_it(self):
        printed = self.refused("codex", self.message(b"secret\x00"))

        self.assertIn("NUL byte", printed)
        self.assertNotIn("secret", printed)

    def test_a_message_file_that_cannot_be_read_is_refused(self):
        missing = os.path.join(self.tmp, "missing")
        environ = self.env(**{spec.OPENING_MESSAGE_FILE_ENV: missing})

        self.assertIn(missing, self.refused("codex", environ))

    def test_a_fifo_or_directory_is_refused_without_blocking(self):
        fifo = os.path.join(self.tmp, "fifo")
        os.mkfifo(fifo)
        for path in (fifo, self.tmp):
            with self.subTest(path=path):
                environ = self.env(**{spec.OPENING_MESSAGE_FILE_ENV: path})
                self.assertIn("not a regular file", self.refused("codex", environ))

    def test_a_harness_that_waives_the_prompt_refuses_a_message(self):
        waived = fake_spec(
            opening_prompt=spec.Waiver("its CLI takes no prompt"))
        module = types.SimpleNamespace(SPEC=waived)
        with mock.patch.dict(harness._REGISTRY, {"fake": module}):
            printed = self.refused("fake", self.message(b"fix it"))

        self.assertIn(
            "fake takes no opening message: its CLI takes no prompt", printed)

    def test_an_empty_variable_names_no_message(self):
        environ = self.env(**{spec.OPENING_MESSAGE_FILE_ENV: ""})

        _, argv, _ = self.execute("codex", environ=environ)

        self.assertEqual(argv, ["/usr/local/bin/codex"] + self.ARGS)


class WorkspaceContextWrite(ExecuteCase):
    """A workspace context the driver cannot write stops only a workspace session."""

    def setUp(self):
        super().setUp()
        self.file = os.path.join(self.home, ".config", "opencode", "AGENTS.md")
        section = workspace_context.section([("web", "/w", "on branch `b`")])
        write_file(self.file, "layers\n" + section)
        failing = mock.patch.object(
            workspace_context, "replace_file", side_effect=OSError("read-only"))
        failing.start()
        self.addCleanup(failing.stop)

    def test_a_workspace_session_that_cannot_write_it_is_refused(self):
        environ = self.env(**{workspace_context.REPOS_ENV: '[{"name": "web", '
                              '"path": "/repos/web"}]'})
        stderr = refused_exec(self, "opencode", self.home, environ, self.tmp)
        self.assertIn("read-only", stderr)

    def test_a_single_repo_session_that_cannot_remove_it_warns_and_starts(self):
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            self.execute("opencode")
        self.assertIn("read-only", captured.getvalue())
        self.assertIn(workspace_context.BEGIN, read_file(self.file))


class PreExecDescriptor(unittest.TestCase):
    """Which harnesses shape their own exec at all.

    The hook is the only place a harness can speak for the process it becomes,
    and it is claude's alone: a harness that picked one up would start with an
    environment built for somebody else's config directory.
    """

    def test_claude_shapes_its_own_exec(self):
        self.assertIs(harness.get("claude").SPEC.pre_exec, claude.pre_exec)

    def test_every_other_harness_starts_as_invoked(self):
        """Read from the registry rather than a list of names, so the
        conformance suite's filter on the default hook stands for "everything
        but claude" however many harnesses are registered."""
        for name in harness.names():
            if name == "claude":
                continue
            with self.subTest(harness=name):
                self.assertIs(harness.get(name).SPEC.pre_exec, spec.pre_exec)


if __name__ == "__main__":
    unittest.main()
