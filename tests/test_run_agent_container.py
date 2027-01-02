#!/usr/bin/env python3
"""Tests for the Makefile's run_agent_container docker argv.

Run: python3 tests/test_run_agent_container.py

These drive `make run_opencode` / `make run_claude` for real against throwaway
git checkouts, with `docker` stubbed out on PATH and PYTHON pointed at a script
that records the argv the recipe hands the launcher. Nothing is started; the
assertions are about which `-v` flags the recipe builds, and which networks
it and the other docker-facing targets hand docker.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import make_argv_fixtures

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
MAKEFILE = os.path.join(REPO_ROOT, "Makefile")

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarmforge import names, orgs, tongs  # noqa: E402  (needs the path above)
from swarmforge.harness import names as harness_names  # noqa: E402
from swarmforge.anvil import (  # noqa: E402
    OPENING_MESSAGE_CONTAINER_PATH,
    opening_message_dir,
)
from swarmforge.harness.spec import OPENING_MESSAGE_FILE_ENV  # noqa: E402
from swarmforge.privatefile import write_private_file  # noqa: E402

from anvil_fixtures import OPENING_TEXT, write_message  # noqa: E402
from git_fixtures import at_or_below, destination, init_layout, source  # noqa: E402
from org_fixtures import add_workspace, write_project  # noqa: E402

DOCKER_STUB = "#!/bin/sh\nexit 0\n"

# Stands in for PYTHON except for the guard, workspace, name and zone helpers; GIT_GUARD_OUTPUT fakes the guard.
CAPTURE_STUB = """#!/bin/sh
case "$1" in
  */bin/git-guard)
    if [ -n "${GIT_GUARD_OUTPUT+set}" ]; then printf '%s\\n' "$GIT_GUARD_OUTPUT"; exit 0; fi
    exec "$PYTHON_REAL" "$@" ;;
  */bin/workspace|*/bin/project-name|*/bin/host-timezone) exec "$PYTHON_REAL" "$@" ;;
esac
: > "$CAPTURE_FILE"
for arg in "$@"; do printf '%s\\0' "$arg" >> "$CAPTURE_FILE"; done
"""


def _write_exec(path, text):
    with open(path, "w") as handle:
        handle.write(text)
    os.chmod(path, 0o755)


# Otherwise a developer's signing key, templateDir, or hooksPath shapes these repos.
GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_GLOBAL="/dev/null",
    GIT_CONFIG_SYSTEM="/dev/null",
    GIT_AUTHOR_NAME="Test",
    GIT_AUTHOR_EMAIL="test@example.com",
    GIT_COMMITTER_NAME="Test",
    GIT_COMMITTER_EMAIL="test@example.com",
)


def _git(cwd, *args):
    subprocess.run(
        ["git", "-C", cwd] + list(args),
        check=True, capture_output=True, text=True, env=GIT_ENV,
    )


class MakeRecipeCase(unittest.TestCase):
    """Runs a make target and exposes the docker argv it assembled."""

    def setUp(self):
        # realpath: make resolves CURDIR and git the worktree root, so a symlinked TMPDIR misses.
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="swarmforge-make-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.home)
        os.makedirs(self.bin)
        _write_exec(os.path.join(self.bin, "docker"), DOCKER_STUB)
        self.capture_path = os.path.join(self.tmp, "argv")
        self.capture = os.path.join(self.bin, "capture-argv")
        _write_exec(self.capture, CAPTURE_STUB)

    def make_repo(self, name=make_argv_fixtures.PROJECT_SUBDIR):
        """A git checkout with one commit, so `git worktree add` works."""
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        _git(path, "init", "-q")
        _git(path, "config", "user.email", "test@example.com")
        _git(path, "config", "user.name", "Test")
        _git(path, "commit", "-q", "--allow-empty", "-m", "root")
        return path

    def run_make(self, target, project_dir, make_args=(), **environ):
        """Run `target` with the capture stub as PYTHON and return the result.

        `TIMEZONE` is pinned, so the host's zone never reaches the recorded
        argv; `environ` overrides it, and a value of None unsets the name.
        `make_args` go on the make command line, where a later assignment
        wins. Stdin is empty, so a prompt reads end-of-file rather than a terminal.
        """
        env = {
            "TIMEZONE": "Etc/UTC",
            "PATH": self.bin + os.pathsep + os.environ.get("PATH", ""),
            "HOME": self.home,
            # The guard leaves a worktree registration in the temp dir.
            "TMPDIR": self.tmp,
            "CAPTURE_FILE": self.capture_path,
            "PYTHON_REAL": sys.executable,
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
        }
        env.update(environ)
        env = {name: value for name, value in env.items() if value is not None}
        # Minimal env: inherited SWARMFORGE_* vars would shadow the target defaults under test.
        return subprocess.run(
            ["make", "-C", project_dir, "-f", MAKEFILE, target,
             "PYTHON=" + self.capture] + list(make_args),
            env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        )

    def launched(self, target, project_dir, make_args=(), **environ):
        """(the whole argv the recipe handed PYTHON, launcher path included, make's stderr)."""
        completed = self.run_make(target, project_dir, make_args, **environ)
        self.assertEqual(
            completed.returncode, 0,
            "make failed:\n%s\n%s" % (completed.stdout, completed.stderr),
        )
        with open(self.capture_path) as handle:
            return handle.read().split("\0")[:-1], completed.stderr

    def launcher_argv(self, target, project_dir, make_args=(), **environ):
        """The whole argv the recipe handed PYTHON, launcher path included."""
        return self.launched(target, project_dir, make_args, **environ)[0]

    def make_output(self, target, project_dir):
        """The stdout of a target that only prints, with no docker to stub."""
        completed = subprocess.run(
            ["make", "-s", "-C", project_dir, "-f", MAKEFILE, target],
            env={
                "PATH": self.bin + os.pathsep + os.environ.get("PATH", ""),
                "HOME": self.home,
            },
            capture_output=True, text=True,
        )
        self.assertEqual(
            completed.returncode, 0,
            "make failed:\n%s\n%s" % (completed.stdout, completed.stderr),
        )
        return completed.stdout.strip()

    def docker_argv(self, target, project_dir, make_args=(), **environ):
        """The argv after the launcher's `--`, i.e. the anvil's `docker run`."""
        recorded = self.launcher_argv(target, project_dir, make_args, **environ)
        self.assertIn("--", recorded, "launcher argv had no `--` separator")
        return recorded[recorded.index("--") + 1:]

    def mounts(self, argv):
        """Every `-v` value passed to `docker run`, in order.

        Stops at the image, so a mount that drifted past it -- where it would
        be an argument to the harness rather than to docker -- is not counted.
        """
        image = next(
            i for i, word in enumerate(argv) if word.endswith(":local"))
        return [argv[i + 1] for i, word in enumerate(argv[:image])
                if word == "-v"]


class LauncherEntryPoint(MakeRecipeCase):
    """The recipe reaches the launcher through the shim, not a module path.

    The shim is what puts the checkout's `swarmforge` package on the import
    path, so a recipe that named a module file directly would fail to import
    at launch -- and only on a machine where the package is not installed.
    """

    def test_recipe_invokes_the_run_anvil_shim(self):
        argv = self.launcher_argv("run_opencode", self.make_repo())
        self.assertEqual(argv[0], os.path.join(REPO_ROOT, "bin", "run-anvil"))


class Timezone(MakeRecipeCase):
    """The container's `TZ`: `TIMEZONE` when set, else the host's zone."""

    def tz(self, **environ):
        argv = self.docker_argv("run_opencode", self.make_repo(), **environ)
        return [word for word in argv if word.startswith("TZ=")]

    def test_an_unset_timezone_is_read_from_the_host(self):
        self.assertEqual(self.tz(TIMEZONE=None, TZ="Asia/Tokyo"), ["TZ=Asia/Tokyo"])

    def test_a_set_timezone_wins_over_the_host(self):
        self.assertEqual(self.tz(TIMEZONE="Europe/Paris", TZ="Asia/Tokyo"),
                         ["TZ=Europe/Paris"])


class GitDirMounts(MakeRecipeCase):
    """The git guard's mounts reach the docker argv, for every workspace path."""

    def test_workspace_git_dir_is_anchored_with_its_readonly_paths(self):
        repo = self.make_repo()
        mounts = self.mounts(self.docker_argv("run_opencode", repo))
        self.assertIn("%s:/workspace" % repo, mounts)
        self.assertIn("%s/.git:/workspace/.git" % repo, mounts)
        for name in ("config", "hooks", "commondir"):
            self.assertIn(
                "%s/.git/%s:/workspace/.git/%s:ro" % (repo, name, name),
                mounts,
            )

    def test_repo_slug_path_gets_its_own_readonly_paths(self):
        # run_claude mounts the workspace twice; a read-only mount on one leaves the other open.
        repo = self.make_repo()
        mounts = self.mounts(self.docker_argv("run_claude", repo))
        slug_path = "/repos/proj"
        self.assertIn("%s:%s" % (repo, slug_path), mounts)
        self.assertIn("%s/.git:%s/.git" % (repo, slug_path), mounts)
        self.assertIn(
            "%s/.git/config:%s/.git/config:ro" % (repo, slug_path), mounts)

    def test_subdirectory_project_dir_still_guards_the_repo_root(self):
        repo = self.make_repo()
        nested = os.path.join(repo, "src", "deep")
        os.makedirs(nested)
        mounts = self.mounts(self.docker_argv("run_opencode", nested))
        self.assertIn("%s/.git/config:/workspace/.git/config:ro" % repo, mounts)

    def test_non_git_project_dir_gets_no_git_dir_mounts(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        mounts = self.mounts(self.docker_argv("run_opencode", plain))
        self.assertIn("%s:/workspace" % plain, mounts)
        self.assertEqual([m for m in mounts if "/.git" in m], [])


class WorktreeGitDirMounts(MakeRecipeCase):
    """A linked worktree keeps config/hooks in the shared common git dir."""

    def setUp(self):
        super().setUp()
        self.repo = self.make_repo()
        self.worktree = os.path.join(self.tmp, "wt")
        _git(self.repo, "worktree", "add", "-q", "-b", "topic", self.worktree)
        self.common = os.path.join(self.repo, ".git")

    def test_common_dir_config_and_hooks_are_readonly(self):
        mounts = self.mounts(self.docker_argv("run_opencode", self.worktree))
        self.assertIn("%s:%s" % (self.common, self.common), mounts)
        self.assertIn(
            "%s/config:%s/config:ro" % (self.common, self.common), mounts)
        self.assertIn(
            "%s/hooks:%s/hooks:ro" % (self.common, self.common), mounts)

    def test_gitdir_pointer_file_is_readonly(self):
        # In a linked worktree `.git` is a file; read-only stops the container repointing it.
        self.assertTrue(os.path.isfile(os.path.join(self.worktree, ".git")))
        mounts = self.mounts(self.docker_argv("run_opencode", self.worktree))
        self.assertIn("%s/.git:/workspace/.git:ro" % self.worktree, mounts)
        self.assertNotIn("%s/.git:/workspace/.git" % self.worktree, mounts)

    def test_the_registration_names_the_path_the_session_starts_in(self):
        record = os.path.join(self.common, "worktrees", "wt", "gitdir")
        # The image's WORKDIR, then the `-w` of repo-slug mode.
        for target, workdir in (("run_opencode", "/workspace"),
                                ("run_claude", "/repos/wt")):
            mounts = self.mounts(self.docker_argv(target, self.worktree))
            spec, = [m for m in mounts if m.split(":")[1] == record]
            self.assertTrue(spec.endswith(":ro"), spec)
            with open(spec.split(":")[0]) as handle:
                self.assertEqual(handle.read(), workdir + "/.git\n")
        with open(record) as handle:
            self.assertEqual(handle.read(), "%s/.git\n" % self.worktree)


class CloneRootView(MakeRecipeCase):
    """At a clone root the workspace is a read-only view at both of its paths."""

    TARGETS = {"run_claude": ("/workspace", "/repos/repo"),
               "run_opencode": ("/workspace",)}

    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp, "repo")
        self.plan = os.path.join(self.root, "plan")
        init_layout(self.root, branch="main", plan=False)

    def test_the_view_is_read_only_at_every_target(self):
        for target_name, targets in self.TARGETS.items():
            mounts = self.mounts(self.docker_argv(target_name, self.root))
            for target in targets:
                self.assertIn("%s:%s:ro" % (self.root, target), mounts)
                self.assertNotIn("%s:%s" % (self.root, target), mounts)

    def test_only_plan_is_writable_in_the_view(self):
        _git(self.root, "init", "-q", "plan")
        for target_name, targets in self.TARGETS.items():
            mounts = self.mounts(self.docker_argv(target_name, self.root))
            for target in targets:
                self.assertIn("%s:%s/plan" % (self.plan, target), mounts)
            # Plan's own guard keeps a writable `.git` under it, as any checkout's does.
            for spec in mounts:
                if spec.endswith(":ro"):
                    continue
                if at_or_below(source(spec), self.root):
                    self.assertTrue(at_or_below(source(spec), self.plan), spec)
                for target in targets:
                    if at_or_below(destination(spec), target):
                        self.assertTrue(
                            at_or_below(destination(spec), target + "/plan"), spec)

    def test_tongs_and_approvals_stay_keyed_on_the_root(self):
        argv = self.launcher_argv("run_claude", self.root)
        self.assertEqual(argv[argv.index("--workspace") + 1], self.root)
        self.assertEqual(argv[argv.index("--workspace-tongs") + 1],
                         os.path.join(self.root, ".swarmforge", "tongs"))

    def test_an_unexpected_view_mode_stops_the_launch(self):
        completed = self.run_make(
            "run_opencode", self.make_repo(),
            GIT_GUARD_OUTPUT="/x/.git:/workspace/.git:ro")
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("view mode '/x/.git:/workspace/.git:ro'", completed.stderr)
        self.assertFalse(os.path.exists(self.capture_path))


class PlanMount(MakeRecipeCase):
    """`MOUNT_PLAN` mounts the layout's plan repository at `/plan` with its guard."""

    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp, "repo")
        self.plan = os.path.join(self.root, "plan")

    def plan_mounts(self, project, make_args=("MOUNT_PLAN=1",)):
        """The `/plan` mounts and make's stderr, from a launch that went ahead."""
        argv, stderr = self.launched("run_claude", project, make_args)
        mounts = self.mounts(argv[argv.index("--") + 1:])
        return [m for m in mounts if at_or_below(destination(m), "/plan")], stderr

    def assert_plan_guarded(self, mounts):
        self.assertIn("%s:/plan" % self.plan, mounts)
        for name in ("config", "hooks"):
            self.assertIn("%s/.git/%s:/plan/.git/%s:ro" % (self.plan, name, name),
                          mounts)

    def test_a_worktree_of_the_layout_gets_the_plan(self):
        worktree = init_layout(self.root, branch="main")
        self.assert_plan_guarded(self.plan_mounts(worktree)[0])

    def test_the_clone_root_gets_it_too_beside_its_own_plan_mounts(self):
        init_layout(self.root, branch="main")
        mounts = self.mounts(
            self.docker_argv("run_claude", self.root, ("MOUNT_PLAN=1",)))
        self.assert_plan_guarded(mounts)
        for target in ("/workspace", "/repos/repo"):
            self.assertIn("%s:%s/plan" % (self.plan, target), mounts)

    def test_unset_or_empty_mounts_nothing_there(self):
        worktree = init_layout(self.root, branch="main")
        for make_args in ((), ("MOUNT_PLAN=",)):
            with self.subTest(make_args=make_args):
                self.assertEqual(self.plan_mounts(worktree, make_args)[0], [])

    def test_without_a_plan_the_launch_goes_ahead_without_it(self):
        worktree = init_layout(self.root, branch="main", plan=False)
        mounts, stderr = self.plan_mounts(worktree)
        self.assertEqual(mounts, [])
        self.assertIn("no plan repository to mount", stderr)

    def test_outside_a_clone_layout_the_launch_goes_ahead_without_it(self):
        mounts, stderr = self.plan_mounts(self.make_repo())
        self.assertEqual(mounts, [])
        self.assertIn("is not part of a clone layout", stderr)


class ProjectLaunch(MakeRecipeCase):
    """Org acme's project shop of repos api and web, with workspace ws holding a worktree of each."""

    SLUG_PATH = "/repos/acme-shop"

    def setUp(self):
        super().setUp()
        upstreams = {name: self.make_repo(name) for name in ("api", "web")}
        for upstream in upstreams.values():
            _git(upstream, "branch", "-M", "main")
        self.root = os.path.join(self.tmp, "shop")
        orgs_dir = os.path.join(self.home, ".swarmforge", "orgs")
        os.makedirs(orgs_dir)
        with mock.patch.dict(os.environ, GIT_ENV):
            write_project(orgs_dir, self.root, upstreams)
        self.ws = add_workspace(self.root, "ws", upstreams)

    def launch(self, directory, make_args=()):
        """(launcher options, docker argv, mounts, stderr) of a run_claude that went ahead."""
        argv, stderr = self.launched("run_claude", directory, make_args)
        split = argv.index("--")
        docker = argv[split + 1:]
        return argv[:split], docker, self.mounts(docker), stderr

    def env_file(self, directory):
        """An empty `.swarmforge/env` in `directory`, the default ENV_FILE of a launch there."""
        path = os.path.join(directory, ".swarmforge", "env")
        os.makedirs(os.path.dirname(path))
        open(path, "w").close()
        return path

    def test_a_workspace_session_guards_each_repo_and_loads_no_workspace_tongs(self):
        options, docker, mounts, stderr = self.launch(os.path.join(self.ws, "web"))
        self.assertEqual(docker[docker.index("-w") + 1], self.SLUG_PATH)
        for target in ("/workspace", self.SLUG_PATH):
            self.assertIn("%s:%s" % (self.ws, target), mounts)
            self.assertIn("%s/.git:%s/.git:ro" % (self.ws, target), mounts)
            for name in ("api", "web"):
                self.assertIn("%s/%s/.git:%s/%s/.git:ro" % (self.ws, name, target, name), mounts)
        self.assertNotIn("--workspace-tongs", options)
        self.assertIn("no .swarmforge/tongs of it or its repos, and no default "
                      "ENV_FILE, is read", stderr)

    def test_a_workspace_session_reads_only_an_env_file_it_is_given(self):
        env_file = self.env_file(self.ws)
        self.assertNotIn("--env-file", self.launch(self.ws)[1])
        _, docker, _, _ = self.launch(self.ws, ("ENV_FILE=" + env_file,))
        self.assertEqual(docker[docker.index("--env-file") + 1], env_file)

    def test_the_root_session_is_a_read_only_view_with_plan_writable(self):
        env_file = self.env_file(self.root)
        options, docker, mounts, _ = self.launch(self.root)
        self.assertEqual(docker[docker.index("-w") + 1], self.SLUG_PATH)
        for target in ("/workspace", self.SLUG_PATH):
            self.assertIn("%s:%s:ro" % (self.root, target), mounts)
            self.assertIn("%s/plan:%s/plan" % (self.root, target), mounts)
        self.assertEqual(options[options.index("--workspace-tongs") + 1],
                         os.path.join(self.root, ".swarmforge", "tongs"))
        self.assertEqual(docker[docker.index("--env-file") + 1], env_file)

    def test_a_plan_session_is_a_checkout_at_the_projects_path(self):
        plan = os.path.join(self.root, "plan")
        options, docker, mounts, _ = self.launch(plan)
        self.assertEqual(docker[docker.index("-w") + 1], self.SLUG_PATH)
        for target in ("/workspace", self.SLUG_PATH):
            self.assertIn("%s:%s" % (plan, target), mounts)
            self.assertIn("%s/.git/config:%s/.git/config:ro" % (plan, target), mounts)
        self.assertEqual(options[options.index("--workspace-tongs") + 1],
                         os.path.join(plan, ".swarmforge", "tongs"))

    def test_plan_in_a_workspace_mounts_the_projects_plan(self):
        _, _, mounts, _ = self.launch(self.ws, ("MOUNT_PLAN=1",))
        self.assertIn("%s/plan:/plan" % self.root, mounts)

    def test_a_given_slug_still_wins(self):
        _, docker, _, _ = self.launch(self.ws, ("SWARMFORGE_REPO_SLUG=mine",))
        self.assertEqual(docker[docker.index("-w") + 1], "/repos/mine")


class ClaudeSharedHomeMounts(MakeRecipeCase):
    """Nothing under the shared .claude is mounted except plugins/, read-only:
    a session must not rewrite what the next container executes."""

    def shared(self, *parts):
        return os.path.join(
            self.home, ".local", "share", "claude", "home", ".claude", *parts)

    def test_plugins_are_bound_read_only(self):
        mounts = self.mounts(self.docker_argv("run_claude", self.make_repo()))
        self.assertIn(
            "%s:/home/anvil/.claude/plugins:ro" % self.shared("plugins"),
            mounts)

    def test_nothing_else_under_the_shared_claude_dir_reaches_the_container(self):
        argv = self.docker_argv("run_claude", self.make_repo())
        targets = [m.split(":")[1] for m in self.mounts(argv)]
        self.assertEqual(
            [t for t in targets if t.startswith("/home/anvil/.claude")],
            ["/home/anvil/.claude/plugins"])
        self.assertNotIn("--tmpfs", argv)


class MaskedAssetDirs(MakeRecipeCase):
    """A persistent-home harness masks the dirs the entrypoint fills with assets.

    Those destinations are native to the harness, so they sit inside the home
    mount rather than in a config dir rebuilt each run. Without the mask, one
    repo's skills would be left in the home for every later session, against
    any other repo.
    """

    def masked(self, argv):
        image = next(
            i for i, word in enumerate(argv) if word.endswith(":local"))
        return [argv[i + 1].split(":")[0]
                for i, word in enumerate(argv[:image]) if word == "--tmpfs"]

    def test_grok_masks_its_native_skills_and_commands(self):
        masked = self.masked(self.docker_argv("run_grok", self.make_repo()))
        self.assertIn("/home/anvil/.grok/skills", masked)
        self.assertIn("/home/anvil/.grok/commands", masked)

    def test_codex_masks_the_dotagents_skills_dir_it_reads(self):
        # Codex reads the harness-neutral user skills location, not a codex-named one.
        masked = self.masked(self.docker_argv("run_codex", self.make_repo()))
        self.assertIn("/home/anvil/.agents/skills", masked)


class RepoConfigMount(MakeRecipeCase):
    """A repo config dir that exists is mounted read-only as the repo layer."""

    def test_an_existing_repo_config_dir_is_mounted_read_only(self):
        layer = os.path.join(self.tmp, "repo-layer")
        os.makedirs(layer)
        mounts = self.mounts(self.docker_argv(
            "run_opencode", self.make_repo(), SWARMFORGE_REPO_CONFIG_DIR=layer))
        self.assertIn("%s:/tmp/swarmforge-config/repo:ro" % layer, mounts)


class DataDir(MakeRecipeCase):
    """Every harness mounts DATA_DIR, else its own dir under ~/.local/share.

    A harness whose doctor-config reports a home dir mounts the dir's home/
    as the whole home; any other mounts the dir as its ~/.local/share/<name>.
    """

    def data_mount(self, project, name, data_dir):
        settings = json.loads(self.make_output("doctor-config_" + name, project))
        if settings["home_dir"]:
            return "%s/home:/home/anvil" % data_dir
        return "%s:/home/anvil/.local/share/%s" % (data_dir, name)

    def test_data_dir_replaces_the_default_for_every_harness(self):
        project = self.make_repo()
        data_dir = os.path.join(self.tmp, "data")
        for name in harness_names():
            default = orgs.shared_data_dir(self.home, name)
            for make_args, environ in ((["DATA_DIR=" + data_dir], {}),
                                       ((), {"DATA_DIR": data_dir})):
                with self.subTest(harness=name, environment=bool(environ)):
                    mounts = self.mounts(self.docker_argv(
                        "run_" + name, project, make_args, **environ))
                    self.assertIn(self.data_mount(project, name, data_dir), mounts)
                    self.assertFalse([m for m in mounts if default in m], mounts)

    def test_an_unset_data_dir_mounts_the_harness_default(self):
        project = self.make_repo()
        for name in harness_names():
            with self.subTest(harness=name):
                default = orgs.shared_data_dir(self.home, name)
                mounts = self.mounts(self.docker_argv("run_" + name, project))
                self.assertIn(self.data_mount(project, name, default), mounts)

    def test_an_empty_data_dir_mounts_the_harness_default(self):
        project = self.make_repo()
        for name in harness_names():
            default = orgs.shared_data_dir(self.home, name)
            for make_args, environ in ((["DATA_DIR="], {}), ((), {"DATA_DIR": ""})):
                with self.subTest(harness=name, environment=bool(environ)):
                    mounts = self.mounts(self.docker_argv(
                        "run_" + name, project, make_args, **environ))
                    self.assertIn(self.data_mount(project, name, default), mounts)


class WorkspaceDir(MakeRecipeCase):
    """A command-line WORKSPACE_DIR, else PROJECT_DIR, replaces make's directory."""

    def setUp(self):
        super().setUp()
        self.cwd = self.make_repo("cwd")
        self.chosen = self.make_repo("chosen")
        self.other = self.make_repo("other")

    def workspace_mount(self, target, make_args=(), **environ):
        mounts = self.mounts(self.docker_argv(target, self.cwd, make_args, **environ))
        return [m for m in mounts if m.endswith(":/workspace")]

    def test_workspace_dir_is_mounted(self):
        self.assertEqual(
            self.workspace_mount("run_opencode", ["WORKSPACE_DIR=" + self.chosen]),
            [self.chosen + ":/workspace"])

    def test_project_dir_is_mounted_for_every_harness(self):
        for name in harness_names():
            with self.subTest(harness=name):
                self.assertEqual(
                    self.workspace_mount("run_" + name, ["PROJECT_DIR=" + self.chosen]),
                    [self.chosen + ":/workspace"])

    def test_workspace_dir_wins_over_project_dir(self):
        for make_args in (["WORKSPACE_DIR=" + self.chosen, "PROJECT_DIR=" + self.other],
                          ["PROJECT_DIR=" + self.other, "WORKSPACE_DIR=" + self.chosen]):
            with self.subTest(make_args=make_args):
                self.assertEqual(self.workspace_mount("run_opencode", make_args),
                                 [self.chosen + ":/workspace"])

    def test_an_exported_value_is_ignored(self):
        for variable in ("WORKSPACE_DIR", "PROJECT_DIR"):
            with self.subTest(variable=variable):
                self.assertEqual(
                    self.workspace_mount("run_opencode", **{variable: self.chosen}),
                    [self.cwd + ":/workspace"])


class RemovedVariables(MakeRecipeCase):
    """A removed variable fails wherever a user could have set it, unless it
    names something else outside Swarmforge."""

    PER_HARNESS_DIRS = ("CLAUDE_DATA_DIR", "CLAUDE_HOME_DIR", "CODEX_DATA_DIR",
                        "CODEX_HOME_DIR", "GROK_DATA_DIR", "GROK_HOME_DIR")

    def test_a_per_harness_dir_is_refused_from_the_command_line_and_environment(self):
        project = self.make_repo()
        for variable in self.PER_HARNESS_DIRS:
            target = "run_" + variable.split("_")[0].lower()
            for make_args, environ in ((["%s=/srv/x" % variable], {}),
                                       ((), {variable: "/srv/x"})):
                with self.subTest(variable=variable, environment=bool(environ)):
                    completed = self.run_make(target, project, make_args, **environ)
                    self.assertNotEqual(completed.returncode, 0)
                    self.assertIn("%s was removed" % variable, completed.stderr)
                    self.assertIn("set DATA_DIR", completed.stderr)

    def test_opencode_config_dir_on_the_command_line_is_refused(self):
        completed = self.run_make(
            "run_opencode", self.make_repo(), ["OPENCODE_CONFIG_DIR=/srv/x"])
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("OPENCODE_CONFIG_DIR was removed", completed.stderr)
        self.assertIn("SWARMFORGE_REPO_CONFIG_DIR", completed.stderr)

    def test_opencode_config_dir_in_the_environment_is_accepted(self):
        # OpenCode reads this name itself, so a native install exports it.
        layer = os.path.join(self.tmp, "native-opencode")
        os.makedirs(layer)
        mounts = self.mounts(self.docker_argv(
            "run_opencode", self.make_repo(), OPENCODE_CONFIG_DIR=layer))
        self.assertFalse([m for m in mounts if m.startswith(layer + ":")], mounts)

    def test_profile_is_refused_from_the_command_line_and_environment(self):
        project = self.make_repo()
        for make_args, environ in ((["PROFILE=work"], {}), ((), {"PROFILE": "work"})):
            with self.subTest(environment=bool(environ)):
                completed = self.run_make("run_opencode", project, make_args, **environ)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn(
                    "PROFILE was removed: use OPENCODE_ARGS='--profile NAME'",
                    completed.stderr)

    def test_a_profile_in_opencode_args_reaches_opencode(self):
        argv = self.docker_argv("run_opencode", self.make_repo(),
                                ["OPENCODE_ARGS=--profile work"])
        image = argv.index("opencode:local")
        self.assertEqual(argv[image + 1:], ["--profile", "work"])


class CodexConfigMounts(MakeRecipeCase):
    """Codex config and native state use the writable persistent home."""

    def test_config_is_not_an_individual_bind_mount(self):
        mounts = self.mounts(self.docker_argv("run_codex", self.make_repo()))
        home = os.path.join(self.home, ".local", "share", "codex", "home")
        self.assertIn("%s:/home/anvil" % home, mounts)
        targets = [mount.split(":", 2)[1] for mount in mounts]
        self.assertNotIn("/home/anvil/.codex/config.toml", targets)

    def test_native_state_paths_are_not_individually_mounted(self):
        mounts = self.mounts(self.docker_argv("run_codex", self.make_repo()))
        targets = [mount.split(":", 2)[1] for mount in mounts]
        for state in ("auth.json", "sessions", "history.jsonl", "log"):
            self.assertNotIn("/home/anvil/.codex/%s" % state, targets)

class HostTerminalEnv(MakeRecipeCase):
    """run_* forwards host TERM/COLORTERM via docker `-e NAME` passthrough.

    Values are not baked into argv; docker copies them from run-anvil's
    environment at start time.
    """

    def env_flags(self, argv):
        image = next(
            i for i, word in enumerate(argv) if word.endswith(":local"))
        return [argv[i + 1] for i, word in enumerate(argv[:image])
                if word == "-e"]

    def test_term_and_colorterm_are_passthrough_flags(self):
        repo = self.make_repo()
        for target in ("run_opencode", "run_claude", "run_grok", "run_codex"):
            flags = self.env_flags(self.docker_argv(target, repo))
            self.assertIn("TERM", flags, target)
            self.assertIn("COLORTERM", flags, target)
            self.assertFalse(
                any(flag.startswith("TERM=") for flag in flags), target)
            self.assertFalse(
                any(flag.startswith("COLORTERM=") for flag in flags), target)


class GeneratedNamesIdentifyOneDirectory(MakeRecipeCase):
    """Two checkouts with the same basename get different docker names.

    The worktree layout makes `repo1/master` and `repo2/master` share a
    basename, and the run recipe removes a container of the name it is about to
    use, so a shared name means the second session kills the first. The
    per-session network and each session tong are built from this name, so they
    are checked here too, and the same `WORKSPACE_DIR` has to reproduce it.
    """

    def container_name(self, target, project_dir):
        argv = self.docker_argv(target, project_dir)
        self.assertIn("--name", argv)
        return argv[argv.index("--name") + 1]

    def derived_names(self, name):
        """The docker names the launcher builds out of a container name."""
        return [
            tongs.session_network_name(name, "0a1b2c3d"),
            tongs.session_container_name(name, "github", "0a1b2c3d"),
        ]

    def test_same_basename_under_different_parents_gets_distinct_names(self):
        first = self.container_name("run_claude", self.make_repo("repo1/master"))
        second = self.container_name("run_claude", self.make_repo("repo2/master"))
        self.assertNotEqual(first, second)
        # Every other session name carries the container name, so it separates with it.
        for name in (first, second):
            for derived in self.derived_names(name):
                self.assertIn(name, derived)
        self.assertEqual(
            set(self.derived_names(first)) & set(self.derived_names(second)),
            set())

    def test_the_name_still_reads_as_the_directory_it_is_for(self):
        name = self.container_name("run_claude", self.make_repo("repo1/master"))
        self.assertTrue(
            name.startswith("claude-master-"),
            "%s does not name the harness and the directory" % name)

    def test_a_subdirectory_of_a_repo_is_named_for_that_subdirectory(self):
        # WORKSPACE_DIR is what the name identifies, not the workspace root the recipe resolves.
        nested = os.path.join(self.make_repo("repo1/master"), "src")
        os.makedirs(nested)
        self.assertTrue(
            self.container_name("run_claude", nested).startswith("claude-master-src-"))

    def test_a_directory_inside_a_repository_is_named_for_that_repository_too(self):
        # A `master` in several repositories is unreadable without the repository name.
        self.make_repo("repo1")
        project = self.make_repo("repo1/master")
        self.assertTrue(
            self.container_name("run_claude", project).startswith("claude-repo1-master-"))

    def test_a_path_a_shell_would_reparse_names_its_own_directory(self):
        # make derives the name through $(shell), which must not rewrite the path first.
        for branch in ("dol$lar", "back`tick", "quo'te", "sub$(id)", "a b"):
            project = self.make_repo(os.path.join("repo1", branch))
            self.assertEqual(
                self.make_output("name_claude", project),
                names.anvil_container_name("claude", project),
                branch)

    def test_the_same_directory_gets_the_same_name_every_run(self):
        project = self.make_repo("repo1/master")
        self.assertEqual(
            self.container_name("run_claude", project),
            self.container_name("run_claude", project))

    def test_the_name_target_prints_the_name_the_run_target_used(self):
        project = self.make_repo("repo1/master")
        started = self.container_name("run_claude", project)
        self.assertEqual(self.make_output("name_claude", project), started)

    def test_every_harness_names_its_own_container_for_the_directory(self):
        # Read off the recording, so a harness added later is held to this for free.
        harnesses = [target[len("run_"):] for target in make_argv_fixtures.RUN_ARGV]
        self.assertTrue(harnesses)
        project = self.make_repo("repo1/master")
        containers = {
            harness: self.container_name("run_%s" % harness, project)
            for harness in harnesses
        }
        self.assertEqual(len(set(containers.values())), len(containers))
        for harness, name in containers.items():
            self.assertTrue(name.startswith("%s-master-" % harness), name)
            self.assertEqual(name, names.anvil_container_name(harness, project))


def _networks(argv):
    return [argv[i + 1] for i, word in enumerate(argv) if word == "--network"]


class NetworkFlag(MakeRecipeCase):
    """`NETWORK` reaches the launcher as `--network` only when set; it owns the rest."""

    def test_an_unset_or_empty_network_passes_no_flag(self):
        project = self.make_repo()
        for make_args in ((), ("NETWORK=",)):
            with self.subTest(make_args=make_args):
                argv = self.docker_argv("run_claude", project, make_args)
                self.assertEqual(_networks(argv), [])

    def test_a_set_network_is_passed_on(self):
        argv = self.docker_argv("run_claude", self.make_repo(), ("NETWORK=ollama-net",))
        self.assertEqual(_networks(argv), ["ollama-net"])


# Logs each call; `network ls` lists $DOCKER_NETWORKS.
RECORDING_DOCKER = """#!/bin/sh
printf '%s\\n' "$*" >> "$DOCKER_LOG"
if [ "$1 $2" = "network ls" ]; then printf '%s\\n' $DOCKER_NETWORKS; fi
"""


class RecordingDockerCase(MakeRecipeCase):
    """A `docker` on PATH that logs each call to `docker_log` instead of running it."""

    def setUp(self):
        super().setUp()
        _write_exec(os.path.join(self.bin, "docker"), RECORDING_DOCKER)
        self.docker_log = os.path.join(self.tmp, "docker.log")

    def docker_calls(self):
        if not os.path.exists(self.docker_log):
            return []
        with open(self.docker_log) as handle:
            return handle.read().splitlines()


class OtherTargets(RecordingDockerCase):
    """The default goal, `clean` and `test-skills`, against a docker that records its calls."""

    def setUp(self):
        super().setUp()
        self.project = os.path.join(self.tmp, make_argv_fixtures.PROJECT_SUBDIR)
        os.makedirs(self.project)

    def make(self, *args, **environ):
        """stdout of `make -s ARGS`; the docker calls it made are in `docker_calls`."""
        if os.path.exists(self.docker_log):
            os.remove(self.docker_log)
        env = dict(PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
                   HOME=self.home, DOCKER_LOG=self.docker_log, **environ)
        completed = subprocess.run(
            ["make", "-s", "-C", self.project, "-f", MAKEFILE] + list(args),
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(completed.returncode, 0,
                         "make failed:\n%s\n%s" % (completed.stdout, completed.stderr))
        return completed.stdout

    def test_help_is_the_default_goal_and_touches_no_docker(self):
        out = self.make()
        self.assertEqual(out, self.make("help"))
        for name in harness_names():
            self.assertIn("run_" + name, out)
        self.assertEqual(self.docker_calls(), [])

    def test_clean_removes_the_swarmforge_networks_after_the_anvils(self):
        ours = [tongs.shared_network_name(), tongs.shared_network_name("acme-1a2b3c4d"),
                tongs.session_network_name("claude-proj-1a2b3c4d", "0a1b2c3d")]
        theirs = ["bridge", "ollama-net", tongs.shared_network_name() + "x"]
        self.make("clean", "NETWORK=ollama-net", DOCKER_NETWORKS=" ".join(theirs + ours))
        calls = self.docker_calls()
        removed = [call.split()[-1] for call in calls if call.startswith("network rm ")]
        self.assertEqual(removed, ours)
        first_rm = next(i for i, call in enumerate(calls) if call.startswith("network "))
        self.assertEqual(len([c for c in calls[:first_rm] if c.startswith("rm -f ")]),
                         len(harness_names()))

    def test_skills_run_on_the_default_bridge_unless_network_is_set(self):
        for make_args, expected in (((), []), (("NETWORK=ollama-net",), ["ollama-net"])):
            with self.subTest(make_args=make_args):
                self.make("test-skills", "MODEL=provider/model", *make_args)
                (run,) = [c.split() for c in self.docker_calls() if c.startswith("run ")]
                self.assertEqual(_networks(run), expected)


class NoPromptFlag(MakeRecipeCase):
    """`NO_PROMPT` reaches the launcher as `--no-prompt` only when set."""

    def launcher_options(self, project, make_args):
        argv = self.launcher_argv("run_claude", project, make_args)
        return argv[:argv.index("--")]

    def test_an_unset_or_empty_no_prompt_passes_no_flag(self):
        project = self.make_repo()
        for make_args in ((), ("NO_PROMPT=",)):
            with self.subTest(make_args=make_args):
                self.assertNotIn("--no-prompt", self.launcher_options(project, make_args))

    def test_a_set_no_prompt_is_a_launcher_option(self):
        self.assertIn("--no-prompt", self.launcher_options(self.make_repo(), ("NO_PROMPT=1",)))


class NoPromptGate(RecordingDockerCase):
    """With the real launcher, `NO_PROMPT` refuses an unapproved workspace tong before docker run."""

    def setUp(self):
        super().setUp()
        self.project = self.make_repo()
        tongs_dir = os.path.join(self.project, ".swarmforge", "tongs")
        os.makedirs(tongs_dir)
        with open(os.path.join(tongs_dir, "gh.yaml"), "w") as handle:
            handle.write("lifecycle: session\nimage: x\ninterface:\n  kind: none\n")

    def refusal(self, *make_args):
        """make's stderr from a run that must fail without starting the anvil."""
        completed = self.run_make(
            "run_opencode", self.project, ("PYTHON=" + sys.executable,) + make_args,
            DOCKER_LOG=self.docker_log)
        self.assertNotEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual([c for c in self.docker_calls() if c.startswith("run ")], [])
        return completed.stderr

    def test_no_prompt_fails_closed(self):
        self.assertIn("'gh' is unapproved and --no-prompt fails closed",
                      self.refusal("NO_PROMPT=1"))

    def test_without_it_the_gate_asks_and_reads_no(self):
        stderr = self.refusal()
        self.assertIn("Approve workspace tong 'gh'?", stderr)
        self.assertNotIn("fails closed", stderr)


class OpeningMessageFile(MakeRecipeCase):
    """`OPENING_MESSAGE_FILE` reaches the launcher as `--opening-message` only when set."""

    def test_an_unset_or_empty_file_passes_no_option(self):
        project = self.make_repo()
        for make_args in ((), ("OPENING_MESSAGE_FILE=",)):
            with self.subTest(make_args=make_args):
                argv = self.launcher_argv("run_codex", project, make_args)
                self.assertNotIn("--opening-message", argv)

    def test_a_set_file_is_a_launcher_option(self):
        argv = self.launcher_argv("run_codex", self.make_repo(),
                                  ("OPENING_MESSAGE_FILE=/m/message",))
        options = argv[:argv.index("--")]
        self.assertEqual(options[-2:], ["--opening-message", "/m/message"])


class OpeningMessageLaunch(RecordingDockerCase):
    """With the real launcher, the message reaches docker as a read-only mount, never as text."""

    def launch(self, path):
        """The docker calls of a `run_grok` naming `path`, with the text in no argv."""
        project = self.make_repo()
        completed = self.run_make(
            "run_grok", project, ("PYTHON=" + sys.executable, "OPENING_MESSAGE_FILE=" + path),
            DOCKER_LOG=self.docker_log)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--opening-message " + path, completed.stderr)
        for output in (completed.stderr, completed.stdout, *self.docker_calls()):
            self.assertNotIn("start here", output)
        (create,) = [c for c in self.docker_calls() if c.startswith("create ")]
        return create.split()

    def test_a_private_copy_is_mounted_then_removed(self):
        # The run gets TMPDIR=self.tmp, so its private directory is there too.
        with mock.patch.object(tempfile, "tempdir", self.tmp):
            path = os.path.join(opening_message_dir(), "message-1")
        write_private_file(path, OPENING_TEXT)
        create = self.launch(path)
        mount = create.index("%s:%s:ro" % (path, OPENING_MESSAGE_CONTAINER_PATH))
        self.assertEqual(create[mount - 1], "-v")
        self.assertIn("%s=%s" % (OPENING_MESSAGE_FILE_ENV, OPENING_MESSAGE_CONTAINER_PATH),
                      create[:create.index("grok-build:local")])
        self.assertFalse(os.path.exists(path))

    def test_a_file_named_elsewhere_is_kept(self):
        path = write_message(os.path.join(self.tmp, "message"))
        self.launch(path)
        self.assertTrue(os.path.exists(path))


class RunArgvBaseline(MakeRecipeCase):
    """Every word of every run_* target's launcher argv, against a recording.

    The classes above pin the properties that carry a rationale; this one
    pins everything else -- flag order, env values, mount list, image name --
    so an accidental change to any recipe or shared block surfaces as a diff
    against `make_argv_fixtures.RUN_ARGV` rather than passing silently.
    """

    maxDiff = None

    def assert_argv_matches_recording(self, target):
        argv = self.launcher_argv(target, self.make_repo())
        self.assertEqual(
            make_argv_fixtures.normalize(argv, self.tmp),
            make_argv_fixtures.RUN_ARGV[target],
        )

    def test_run_opencode_argv_matches_recording(self):
        self.assert_argv_matches_recording("run_opencode")

    def test_run_claude_argv_matches_recording(self):
        self.assert_argv_matches_recording("run_claude")

    def test_run_grok_argv_matches_recording(self):
        self.assert_argv_matches_recording("run_grok")

    def test_run_codex_argv_matches_recording(self):
        self.assert_argv_matches_recording("run_codex")


if __name__ == "__main__":
    if shutil.which("make") is None or shutil.which("git") is None:
        sys.stderr.write("make and git are required for these tests\n")
        sys.exit(1)
    unittest.main(verbosity=2)
