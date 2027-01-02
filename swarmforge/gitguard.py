#!/usr/bin/env python3
"""Docker mounts that keep the anvil out of a repo's git configuration.

Usage: git-guard --workspace DIR [--target CONTAINER_PATH]...
                 [--worktree-at CONTAINER_PATH] [--plan-at CONTAINER_PATH]
                 [--view-mode] [--repo NAME=PATH]... [--project ROOT]

Prints one docker `-v` value per line (the caller supplies the `-v` itself), for
the workspace mounted at each `--target`. Without `--repo`, no mounts are
printed when the workspace is not a git repo, and with `--view-mode` a first
line of `ro` or `rw` comes before them: the mode `workspace_layout` reports
for the workspace itself.

A workspace reported `rw` is mounted read-write, but a few paths inside a git
dir are not project files -- they are instructions the *host's* git obeys
later, outside the container:

  * `config` -- aliases, `core.hooksPath`, `core.pager`, `core.sshCommand`,
    `core.fsmonitor`; several of these run a command on almost any git
    invocation.
  * `hooks/` -- scripts git runs on the user's next commit, checkout or push.
  * `commondir` -- one line naming where `config` and `hooks/` actually live.
    Git reads it in every repository, not just worktrees, so leaving it writable
    would let the container point git at a directory of its own and hand back
    the two paths above.
  * `config.worktree` -- a second config file, read when `extensions.worktreeConfig`
    is on for that repo. The container cannot turn the extension on (config is
    read-only), but `git sparse-checkout` turns it on for its own reasons, so
    repos that have it enabled are not unusual.
  * `remotes/` and `branches/` -- the pre-config way to define a remote, still
    read when config defines no remote of that name, so a planted file there
    decides where a `git fetch <name>` goes and what it runs to get there.

Each of those is bind-mounted read-only, for the workspace's git dir and for
every git dir reachable from it: the git dirs of initialized submodules
(`modules/`) and of linked worktrees (`worktrees/`), and the same again from
each of those, since a submodule initialized inside a linked worktree keeps its
git dir under that worktree rather than under the repository. A `.git` that is
a pointer file rather than a directory -- a linked worktree, a submodule
checkout, `--separate-git-dir` -- is mounted read-only too, so the container
cannot repoint itself at a git dir none of these mounts cover.

The common dir's linked worktree git dirs are read-only whole, except the
workspace's own and those whose checkout lies inside the workspace, which the
session can reach anyway. Writable, they would let a session corrupt a
sibling's `HEAD` or `index`, and let a `git worktree prune` -- which an
automatic `gc` runs, and to which every sibling reads `prunable` -- unlink
their registration on the host. `worktrees/` itself stays writable for `git
worktree add`. Nothing under a read-only directory is bound again, since a
writable bind there would reopen it.

Three things make read-only actually hold:

  * A read-only mount covers one path. The same host file reached through
    another mount of the workspace is still writable, so every guarded path is
    emitted once per `--target`.
  * A mount point cannot be renamed or removed, but a plain directory that
    merely *contains* one can: the submounts follow it, and the vacated path can
    be recreated writable, which is what the host reads afterwards. So every
    directory on the way down to a guarded path -- `.git`, `.git/modules`, a
    submodule's checkout -- is bound onto itself to make it a mount point too.
  * A read-only mount needs something on the host to cover, so a guarded path
    that is absent is created first rather than left as a gap -- a repo with no
    `config` works fine, and the container writing one is the whole problem.
    They are inert: empty directories are what `git init` produces, an empty
    `config` says nothing, and a `commondir` of `.` resolves to the git dir
    that contains it, which is where git looks anyway. Not quite invisible,
    though -- `git rev-parse --git-common-dir` answers with an absolute path
    where it used to answer `.git`, because git resolves the pointer it now
    finds. In a bare git dir it is not inert at all: a git dir holding a
    `commondir` is a linked worktree's as far as git is concerned, and there
    git ignores `core.bare`, so the repository reads as a checkout of the
    directory above it. The guard warns and names the fix -- `core.bare`
    moved into `config.worktree`, which git reads after that decision.

A linked worktree's `gitdir` record names its checkout by host path, which the
container does not have, so `git worktree list` there calls it `prunable` and a
harness that resolves its project root from the record finds none.
`--worktree-at` names the container path the session starts in, and the guard
mounts a replacement record holding `<path>/.git` read-only over the
workspace's own; the host's copy stays as the host's git needs it. The
replacement lives under the system temp dir, in a directory only this user can
write, at a name derived from the paths it stands for: nothing removes it, since
the guard exits before the container starts. It is refused inside anything the
container mounts, where the source of a read-only mount is still writable.

Symlinks are refused rather than followed. A guarded path that is a symlink is
skipped, and the walk never descends through one: otherwise a container that
writes `.git/modules/x/HEAD` and points `.git/modules/x/config` at a host file
would have the next session mount that file in for it to read.

A workspace `is_clone_root` accepts is a view rather than a repository, which
`workspace_layout` reports read-only. The guard emits its `.git` read-only
with nothing under it, the checkouts of the worktrees that exist at launch
read-only along with their `.git` pointer files, and `plan/`, when that is a
repository of its own, read-write at `<target>/plan` with the guard any
checkout gets.

With `--repo`, the workspace is a directory of repositories rather than one,
reported `rw`: a project workspace, where each PATH is the directory NAME in
the workspace and is commonly a linked worktree of a common git dir outside
it. Each is guarded as a workspace of its own would be, with its registration
restated as `<worktree_at>/NAME/.git`, and nothing reads the workspace itself
as a repository. A PATH that is not the top of a work tree is reported and
left unguarded. The workspace's own `.git` is created as an empty file when
absent and emitted read-only at every target: git refuses an empty `.git` as
an invalid gitfile and stops there, so neither a `.git` the container writes
at the root nor a repository above it can direct host git run in the
workspace. Anything else there once it is created -- a gitfile, a directory,
a symlink, an empty file with a second, writable name -- could, so the guard
refuses it, printing nothing and exiting 1.

`--project ROOT` says the workspace is part of the project rooted at ROOT,
which no `.git` marks, so only the caller can tell. Without `--repo`, ROOT is
the workspace: the project root, a view as `project_layout` gives it,
reported `ro` and read as no repository, not even one above it. The guard
emits only `plan/`, read-write at `<target>/plan` with the checkout guard;
every `<repo>.git` and workspace beneath the view, including those the host
adds later, is the view's to keep read-only. With `--repo`, ROOT is a
directory above the workspace, and its plan is the one `--plan-at` mounts.

`--plan-at` mounts the plan repository `layout_plan` finds read-write at that
container path, with the same guard. At the root that is a second place the
plan is reachable, and both are guarded. The path is refused when it overlaps
a target or another mount printed here, is not absolute, or cannot be
expressed as a docker mount, and so is the plan when a worktree of the layout
is checked out at or under it, since the plan's guard would leave that
worktree's `.git` pointer writable. Whatever stops the mount is reported, and
the launch goes on.

Outside a clone or project root, everything else in the workspace's git dirs
stays writable -- objects, refs, index, logs -- so commits, branches and
fetches work as usual. Writes that do land in config
report `could not write config file ...: Device or resource busy`, which is the
point; note that git treats failing to record branch tracking as non-fatal, so
`git push -u` and `git switch <remote-branch>` still exit 0 and still say they
set up tracking that is not there.

Where this stops:

  * Outside a clone root's `.git`, only git dirs that exist when the session
    starts are covered. A repo the agent clones or `git init`s inside the
    workspace, or a submodule or worktree it adds mid-session, has an
    ordinary writable config and hooks -- as does an unrelated checkout
    already vendored inside the workspace, which is not reachable from the
    workspace's own git dir and is not searched for. Note
    what that allows: a `.git` written into an existing subdirectory shadows
    the guarded repo for anything run from inside that directory, is invisible
    to `git status`, `git clean` and `git diff` at the root (git skips entries
    named `.git` when scanning), and needs no git command from the user -- a
    prompt or editor that shells out to git in that directory is enough, and
    `core.fsmonitor` runs on the index refresh a dirty-state check does. Git's
    own gate for this, `safe.directory`, keys on ownership, and the anvil runs
    as the user's own uid so it never fires.
  * A path carrying a colon or a newline cannot be spelled as a docker `-v`
    value, so it is reported and left unguarded rather than turned into some
    other mount. Nothing is created on the host for such a path either.
  * Only each guarded checkout's own worktree registration is restated. Sibling
    worktrees still read `prunable` in the container, so `git worktree prune`
    there reports failing to delete them, and `git gc` stops at expiring their
    reflogs. `git worktree lock`, `unlock`, `move`, `remove` and `repair` aimed
    at a sibling fail, and `git branch -m` on a branch a sibling has checked
    out renames the ref, then fails to update that sibling's `HEAD`, leaving it
    dangling on the host until the branch is renamed back.
  * Only worktrees registered at launch are read-only: one the host adds
    mid-session stays writable and prunable. In a linked worktree, the main
    checkout's `HEAD` and `index` sit in the writable common dir; a clone
    layout's common dir is bare, with no main checkout to expose. A
    submodule's own linked worktrees stay writable.
  * Hooks and commands that config already points *outside* the git dir
    (`core.hooksPath = .githooks`, husky's `.husky/`, an `include.path` into the
    worktree) live in the workspace, as do attribute-driven filter and diff
    commands, which a tracked `.gitattributes` invokes just as well as
    `.git/info/attributes`.

The workspace is not a trust boundary: an agent that can edit `package.json`, a
`Makefile` or `.pre-commit-config.yaml` can already run code on the host by
other means. The point of these mounts is to close the paths that need no such
cooperation -- the ones that fire on a bare `git status` in a repo the user has
no reason to distrust.
"""

import collections
import hashlib
import os
import stat
import subprocess
import sys

from swarmforge.mountpath import targets_overlap
from swarmforge.privatefile import PrivateFileError, user_temp_dir, write_private_file

# Made read-only in every git dir that holds a repository's config and hooks.
# The value is written when the file is absent: an empty `config` is inert, and
# a missing one is a hole to fill rather than a sign there is nothing to guard.
REPOSITORY_FILES = {"config": "", "commondir": ".\n"}

# `hooks/` holds scripts git runs; `remotes/` and `branches/` define a remote
# when config names none, so a file there redirects a `git fetch <name>`.
REPOSITORY_DIRS = ("hooks", "remotes", "branches")

# A worktree git dir has no config or hooks of its own, only the `commondir`
# naming the common dir that holds them. Never created: a real relative path.
WORKTREE_FILES = {"commondir": None}

# Guarded only where `extensions.worktreeConfig` is on; an empty one is inert.
WORKTREE_CONFIG = {"config.worktree": ""}

# The directory at a clone root that holds the session's own repository.
PLAN = "plan"

# Ends the name of each repo's common git dir in a project root.
REPO_GIT_SUFFIX = ".git"

Layout = collections.namedtuple("Layout", "view repository view_read_only")


class UsageError(Exception):
    """The command line could not be parsed."""


class GuardError(Exception):
    """The workspace cannot be guarded as it stands; str(exc) says why."""


def repo_checkout(workspace, value):
    """The resolved checkout a `--repo NAME=PATH` value names, else a UsageError.

    PATH must be the directory NAME directly in `workspace`, so the repo's
    container path is NAME under each target.
    """
    name, _, path = value.partition("=")
    checkout = os.path.realpath(path)
    if name in ("", os.curdir, os.pardir) or os.sep in name or not path \
            or checkout != os.path.join(os.path.realpath(workspace), name):
        raise UsageError("--repo %s is not NAME=PATH with PATH the directory "
                         "NAME in the workspace %s" % (value, workspace))
    return checkout


def project_root(workspace, value, repos):
    """The resolved `--project` root, else a UsageError.

    It must be `workspace` itself without `repos`, and a directory above it with.
    """
    root = os.path.realpath(value) if value else None
    workspace = os.path.realpath(workspace)
    if repos:
        holds = root and is_inside(workspace, root)
        place = "a directory above"
    else:
        holds = root == workspace
        place = "the directory of"
    if holds:
        return root
    raise UsageError("--project %s is not %s the workspace %s"
                     % (value, place, workspace))


def parse_args(argv):
    """Return (workspace, targets, worktree_at, view_mode, plan_at, repos, project) from argv.

    `repos` holds each `--repo` as `repo_checkout` gives it, and `project`
    the `--project` root as `project_root` gives it, or None.
    """
    workspace = None
    targets = []
    worktree_at = None
    plan_at = None
    view_mode = False
    repos = []
    project = None
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--project":
            if index + 1 >= len(argv):
                raise UsageError("--project requires a path argument")
            project = argv[index + 1]
            index += 2
            continue
        if token == "--repo":
            if index + 1 >= len(argv):
                raise UsageError("--repo requires a NAME=PATH argument")
            repos.append(argv[index + 1])
            index += 2
            continue
        if token == "--workspace":
            if index + 1 >= len(argv):
                raise UsageError("--workspace requires a path argument")
            workspace = argv[index + 1]
            index += 2
            continue
        if token == "--target":
            if index + 1 >= len(argv):
                raise UsageError("--target requires a path argument")
            targets.append(argv[index + 1].rstrip("/") or "/")
            index += 2
            continue
        if token == "--worktree-at":
            if index + 1 >= len(argv):
                raise UsageError("--worktree-at requires a path argument")
            worktree_at = argv[index + 1].rstrip("/") or "/"
            index += 2
            continue
        if token == "--plan-at":
            if index + 1 >= len(argv):
                raise UsageError("--plan-at requires a path argument")
            plan_at = argv[index + 1].rstrip("/") or "/"
            index += 2
            continue
        if token == "--view-mode":
            view_mode = True
            index += 1
            continue
        raise UsageError("unrecognized argument: %s" % token)
    if not workspace:
        raise UsageError("--workspace is required")
    if not targets:
        raise UsageError("at least one --target is required")
    repos = [repo_checkout(workspace, value) for value in repos]
    if project is not None:
        project = project_root(workspace, project, repos)
    return workspace, targets, worktree_at, view_mode, plan_at, repos, project


# --- Reading the repo ---------------------------------------------------------


# `-C` does not override these: exported, they point git at another repository.
REPO_ENVIRONMENT = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
)


def git_environment():
    """`os.environ` less `REPO_ENVIRONMENT`, so `-C` alone picks the repository."""
    return {key: value for key, value in os.environ.items()
            if key not in REPO_ENVIRONMENT}


def git_output(cwd, *args):
    """Stdout of a git command run with `git_environment`, or None if git failed or is not installed."""
    try:
        completed = subprocess.run(
            ["git", "-C", cwd] + list(args), capture_output=True, text=True,
            env=git_environment())
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def common_git_dir(workspace, warn):
    """The git dir holding `workspace`'s config and hooks, or None.

    Resolved through the filesystem so it can be compared against the workspace
    and its `.git` without a symlink in the path changing the answer.
    """
    found = git_output(
        workspace, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not found:
        if os.path.exists(os.path.join(workspace, ".git")):
            warn("%s looks like a git repo but git would not read it; its git "
                 "configuration is writable in the container" % workspace)
        return None
    return os.path.realpath(found)


def read_config(git_dir, name="config"):
    """A repository git dir's own config file `name` as a dict, or {}.

    NUL-separated so a value carrying a newline cannot pass itself off as
    another setting -- the config of a fabricated git dir is not trustworthy
    input. Keys arrive lowercased, as `git config --list` reports them.
    """
    config = os.path.join(git_dir, name)
    if not os.path.isfile(config):
        return {}
    listed = git_output(git_dir, "config", "--file", config, "--list", "-z")
    if not listed:
        return {}
    values = {}
    for record in listed.split("\0"):
        if not record:
            continue
        key, newline, value = record.partition("\n")
        # A key written with no `=` has no value part, which git reads as true.
        values[key] = value if newline else None
    return values


def git_int(value):
    """A config value as git reads an integer, or None if it is not one.

    Git accepts what C's `strtoimax` with base 0 does -- decimal, `0x` hex, a
    leading `0` for octal -- plus a `k`/`m`/`g` size suffix.
    """
    text = value
    scale = 1
    if text and text[-1] in "kKmMgG":
        scale = 1024 ** ("kmg".index(text[-1].lower()) + 1)
        text = text[:-1]
    if "_" in text:
        # Python reads these as digit separators; C stops at the underscore.
        return None
    for base in (0, 8):
        try:
            return int(text, base) * scale
        except ValueError:
            continue
    return None


def is_true(config, key):
    """Read `key` the way git reads a boolean: a bool word or a nonzero int."""
    if key not in config:
        return False
    raw = config[key]
    if raw is None:
        return True
    value = raw.strip().lower()
    if value in ("true", "yes", "on"):
        return True
    if value in ("false", "no", "off", ""):
        return False
    number = git_int(value)
    return number is not None and number != 0


# Extension first: `--worktree` is `--local` without it, undoing step 2.
BARE_REPAIR_STEPS = (
    ["config", "extensions.worktreeConfig", "true"],
    ["config", "--unset", "core.bare"],
    ["config", "--worktree", "core.bare", "true"],
)


def bare_repair(git_dir):
    """The commands that keep a bare `git_dir` reading as bare, as argv lists.

    A git dir holding a `commondir` is a linked worktree's as far as git is
    concerned, and there `core.bare` from the shared config is ignored, so the
    read-only sentinel turns a bare repository into a checkout: `git status`
    in the directory above it lists the sibling worktrees as untracked, and
    `git clean` there would delete them. `config.worktree` is read after that
    decision, so `core.bare` moved there holds. Moved, not copied: once the
    extension is on, the linked worktrees honor the shared config's
    `core.bare` too and would read as bare themselves.
    """
    return [["git", "-C", git_dir] + step for step in BARE_REPAIR_STEPS]


def bare_flip_warning(git_dir):
    """What the guard has done to a bare repository, and the repair for it.

    The commands are `BARE_REPAIR_STEPS`, which `swarmforge.worktrees` runs
    when it builds a bare repo, so the warning cannot drift from what the
    tooling does.
    """
    return (
        "%s is bare, and the read-only commondir guarding it makes git read it "
        "as a checkout; keep it bare by moving core.bare into its worktree "
        "config:\n%s"
        % (git_dir,
           "\n".join("  " + " ".join(command)
                     for command in bare_repair(git_dir))))


def worktree_config_enabled(config):
    """True if git reads `config.worktree` for the repository `config` is from.

    The extension is per-repository, so each repository git dir answers for
    itself and for its own worktrees: a submodule that has had
    `git sparse-checkout` run in it has the extension on when the superproject
    does not. A worktree git dir has no config of its own, so asking it
    directly would always answer no.
    """
    return is_true(config, "extensions.worktreeconfig")


def _child_dirs(parent):
    """Directory entries of `parent`, skipping symlinks and unreadable paths."""
    if os.path.islink(parent):
        return []
    try:
        entries = sorted(os.scandir(parent), key=lambda entry: entry.name)
    except OSError:
        return []
    return [entry.path for entry in entries
            if entry.is_dir(follow_symlinks=False)]


def submodule_git_dirs(git_dir):
    """The initialized submodule git dirs `git_dir` hosts.

    They live under `modules/`, keyed by submodule name -- which may itself
    contain slashes, so the intermediate directories are walked rather than
    assumed to be one level deep. A submodule's own submodules are not returned
    here: each hit is a repository, and the caller comes back round for it.
    """
    found = []
    pending = [os.path.join(git_dir, "modules")]
    while pending:
        for path in _child_dirs(pending.pop()):
            if os.path.isfile(os.path.join(path, "HEAD")):
                found.append(path)
            else:
                pending.append(path)
    return found


def worktree_git_dirs(git_dir):
    """Every linked worktree's git dir below `git_dir`."""
    return _child_dirs(os.path.join(git_dir, "worktrees"))


def submodule_checkout(git_dir, config):
    """The checkout a submodule git dir belongs to, or None.

    `core.worktree` is written relative to the git dir when git creates the
    submodule, so it is resolved against it.
    """
    worktree = config.get("core.worktree")
    if not worktree:
        return None
    return os.path.realpath(os.path.join(git_dir, worktree))


def repo_common_dir(checkout, warn):
    """`common_git_dir` of `checkout`; None, reported, if it is not the top of a work tree."""
    top = git_output(checkout, "rev-parse", "--show-toplevel")
    if not top or os.path.realpath(top) != checkout:
        warn("%s is not the top of a work tree; its git configuration is not "
             "guarded" % checkout)
        return None
    return common_git_dir(checkout, warn)


def git_dir_of(path):
    """The git dir git finds for `path`, resolved through the filesystem, or None."""
    found = git_output(path, "rev-parse", "--path-format=absolute", "--git-dir")
    return os.path.realpath(found) if found else None


def linked_worktree_git_dir(workspace, common, warn):
    """`workspace`'s own git dir when it is a linked worktree's, else None.

    Checked against the unresolved `<common>/worktrees`, so a symlinked
    `worktrees`, which the walk leaves unguarded, is refused, not mounted into.
    """
    git_dir = git_dir_of(workspace)
    if git_dir is None or git_dir == common:
        return None
    if os.path.dirname(git_dir) != os.path.join(common, "worktrees"):
        warn(registration_refused(
            "%s is a linked worktree whose git dir is not under %s/worktrees"
            % (workspace, common)))
        return None
    return git_dir


def is_clone_root(workspace, common, warn):
    """True if `workspace` is the root of a `clone`/`init` layout.

    The layout `swarmforge.worktrees` builds: `<workspace>/.git` is the common
    git dir, bare by its `config.worktree`, and the workspace is no worktree.
    """
    if common != os.path.join(workspace, ".git"):
        return False
    if bare_config_file(common) != "config.worktree":
        return False
    return linked_worktree_git_dir(workspace, common, warn) is None


def bare_config_file(git_dir):
    """The config file of `git_dir` setting `core.bare` true, or None.

    `config.worktree` is asked first, and only where `extensions.worktreeConfig`
    has git read it; then `config`, which git ignores in a git dir holding a
    `commondir`.
    """
    config = read_config(git_dir)
    if worktree_config_enabled(config) and \
            is_true(read_config(git_dir, "config.worktree"), "core.bare"):
        return "config.worktree"
    return "config" if is_true(config, "core.bare") else None


def plan_repository(workspace, common, warn):
    """`<workspace>/plan` if it is a repository of its own, else None.

    It counts only when git resolves both its git dir and its common git dir
    to `plan/.git` itself, a real directory: git skips an invalid `.git` and
    follows a `commondir` or `gitdir:` file, which would land the guard on
    the read-only `.git` or another repository. Anything else at that path is
    reported, once per call, naming a default branch checked out at or under
    it. `common` is the layout's common git dir, or None for one without.
    """
    plan = os.path.join(workspace, PLAN)
    if not os.path.lexists(plan):
        return None
    own = os.path.join(plan, ".git")
    real = not os.path.islink(plan) and not os.path.islink(own)
    resolved = real and common_git_dir(plan, lambda message: None)
    if real and os.path.isdir(own) and resolved == own \
            and git_dir_of(plan) == own:
        return plan
    if real and common and os.path.isfile(own) and resolved == common:
        reason = "is a linked worktree of %s" % common
    else:
        reason = "is not a repository of its own"
    default = common and git_output(common, "symbolic-ref", "--short", "HEAD") or ""
    if default == PLAN or default.startswith(PLAN + "/"):
        reason += " (a default branch named %s is checked out at %s)" % (
            default, os.path.join(workspace, default))
    warn("%s %s; it is not mounted" % (plan, reason))
    return None


def layout_of(workspace, common, warn):
    """`workspace_layout` for a resolved workspace and its common git dir.

    The one place a clone root is told from any other workspace.
    """
    if common is None or not is_clone_root(workspace, common, warn):
        return Layout(workspace, workspace, False)
    return Layout(workspace, plan_repository(workspace, common, warn), True)


def project_common_dirs(root):
    """The `<repo>.git` directories directly in the project at `root`."""
    return [path for path in _child_dirs(root) if path.endswith(REPO_GIT_SUFFIX)]


def root_plan(plan, commons, warn):
    """`plan`, a plan repository or None; None, reported, when `worktree_in_plan` finds a worktree of `commons` in it."""
    if plan and worktree_in_plan(commons, plan, warn):
        return None
    return plan


def project_layout(root, warn):
    """`workspace_layout` of the project at `root`, which the caller names.

    The view is `root`, read-only, and the repository is `plan_repository`'s,
    with no layout common dir, through `root_plan` over `project_common_dirs`.
    """
    plan = root_plan(plan_repository(root, None, warn), project_common_dirs(root), warn)
    return Layout(root, plan, True)


def discard(message):
    """A `warn` that drops what it is given."""


def layout_with_common_dir(workspace, warn=None):
    """`(workspace_layout(workspace), its common git dir or None)`.

    Both `common_git_dir` and `layout_of` report to `warn`.
    """
    report = warn or discard
    workspace = os.path.realpath(workspace)
    common = common_git_dir(workspace, report)
    return layout_of(workspace, common, report), common


def workspace_layout(workspace, warn=None):
    """`workspace`'s view, its writable repository or None, and the view's mode.

    Delegates to `layout_of`. Anywhere but a clone root the view and the
    repository are the workspace itself, writable. At a clone root the view
    is the whole layout, read-only, and the repository is `plan/` when that
    is a repository of its own.
    """
    return layout_with_common_dir(workspace, warn)[0]


def common_dir_layout(common, warn):
    """`layout_of` the directory holding `common`, the layout root it may be.

    Read-only when `common` is a clone layout's, so every worktree of that
    layout finds the same layout root.
    """
    return layout_of(os.path.dirname(common), common, warn)


def layout_plan(layout, common, warn):
    """The plan repository of the clone layout a workspace is part of, or None.

    `layout` is `layout_of` the workspace and `common`, its common git dir. The
    layout root is `common_dir_layout`'s, so a linked worktree and the root
    itself find the same `plan/`; at the root, `layout` already answers.
    Outside a clone layout, or when `plan/` is missing or `root_plan` over
    `common` refuses it, the reason goes to `warn`. A `project_layout`
    passed with no `common` answers as the root does.
    """
    workspace = layout.view
    if common and not layout.view_read_only:
        layout = common_dir_layout(common, warn)
    if not layout.view_read_only:
        warn("%s is not part of a clone layout; there is no plan repository "
             "to mount" % workspace)
        return None
    plan = os.path.join(layout.view, PLAN)
    if layout.repository is None and not os.path.lexists(plan):
        warn("%s does not exist; there is no plan repository to mount" % plan)
    if common:
        return root_plan(layout.repository, [common], warn)
    return layout.repository


def worktree_checkout_pointer(worktree_git_dir):
    """The `.git` pointer file of a linked worktree, from its `gitdir` file.

    A relative record, as `worktree.useRelativePaths` writes, is relative to
    the worktree's git dir, not to wherever the guard runs.
    """
    record = os.path.join(worktree_git_dir, "gitdir")
    if not os.path.isfile(record):
        return None
    try:
        with open(record) as handle:
            named = handle.read().strip()
    except OSError:
        return None
    if not named:
        return None
    return os.path.realpath(os.path.join(worktree_git_dir, named))


def worktree_checkout(worktree_git_dir):
    """A linked worktree's checkout, or None when its `.git` pointer is gone."""
    pointer = worktree_checkout_pointer(worktree_git_dir)
    if not pointer or not os.path.isfile(pointer):
        return None
    return os.path.dirname(pointer)


# --- Placing the mounts -------------------------------------------------------


def is_inside(path, root):
    """True if `path` is strictly below `root`. Both must be resolved."""
    if not root:
        return False
    relative = os.path.relpath(path, root)
    return relative != os.curdir and relative != os.pardir \
        and not relative.startswith(os.pardir + os.sep)


def is_at_or_below(path, root):
    """True if `path` is `root` or `is_inside` it. Both must be resolved."""
    return bool(root) and (path == root or is_inside(path, root))


def ensure_present(path, contents, warn):
    """Create `path` if absent so a read-only mount has something to cover.

    `contents` of None means a directory. A git dir this user cannot write is
    reported and left alone: the container runs as the same user, so it cannot
    write there either, and failing the launch over it would help no one.
    """
    if os.path.islink(path):
        warn("%s is a symlink; leaving it writable in the container" % path)
        return False
    if os.path.exists(path):
        return True
    try:
        if contents is None:
            os.mkdir(path)
        else:
            with open(path, "x") as handle:
                handle.write(contents)
    except OSError as exc:
        warn("could not create %s (%s); leaving it writable in the container"
             % (path, exc.strerror or exc))
        return False
    return True


def is_placeholder(path):
    """Whether `path` is an empty regular file with no other link, as a workspace root's `.git` must be."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(status.st_mode) and not status.st_size and status.st_nlink == 1


def root_placeholder(workspace, warn):
    """`<workspace>/.git`, created empty if absent, or None if it cannot be; a GuardError unless it then `is_placeholder`."""
    path = os.path.join(workspace, ".git")
    if not mountable(path, warn):
        return None
    if not os.path.lexists(path):
        ensure_present(path, "", warn)
    if not is_placeholder(path):
        if not os.path.lexists(path):
            return None
        raise GuardError("%s is not an empty file with no other link, so host "
                         "git run at the workspace root could obey it; remove it"
                         % path)
    return path


def guarded_paths(git_dir, files, dirs, worktree_config, warn):
    """Host paths inside one git dir to make read-only, creating what is due."""
    wanted = dict(files)
    if worktree_config:
        wanted.update(WORKTREE_CONFIG)
    paths = []
    for name, contents in wanted.items():
        path = os.path.join(git_dir, name)
        if contents is None:
            if os.path.islink(path) or not os.path.isfile(path):
                continue
        elif not ensure_present(path, contents, warn):
            continue
        paths.append(path)
    for name in dirs:
        path = os.path.join(git_dir, name)
        if ensure_present(path, None, warn):
            paths.append(path)
    return paths


def spellable(path):
    """True if `path` survives the trip to docker as part of a `-v` value.

    A `-v` value is colon-separated and the caller reads one mount per line, so
    a path carrying either would be split into a different mount.
    """
    return ":" not in path and "\n" not in path


# Follows the path a `spellable` check refused.
UNSPELLABLE = "cannot be expressed as a docker mount (it contains a colon or newline)"


def mountable(path, warn):
    """True if `path` can be guarded, reporting it when it cannot.

    Directories inside a git dir are the container's to name, so an unspellable
    one is left alone rather than turned into some other mount. Callers check
    this before creating anything, so a path that cannot be guarded is also not
    modified.
    """
    if not spellable(path):
        warn("%s %s; leaving it writable in the container" % (path, UNSPELLABLE))
        return False
    return True


def registration_refused(reason):
    """A refusal to restate the workspace's worktree registration."""
    return ("%s; the container reads the registration the host wrote, which "
            "names a checkout it does not have" % reason)


def gitdir_record_source(workspace, container_checkout):
    """The host file holding the replacement `gitdir` for one pair of paths.

    Named by the pair, so a rerun overwrites its own file rather than adding one.
    """
    key = "%s\0%s" % (workspace, container_checkout)
    return os.path.join(
        user_temp_dir("gitdir"),
        hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest())


def write_gitdir_record(path, container_checkout, warn):
    """Write the `.git` of `container_checkout` to `path`. True if it landed.

    The system temp dir is shared, so the directory must be this user's alone.
    """
    try:
        write_private_file(path, "%s/.git\n" % container_checkout)
    except PrivateFileError as exc:
        warn(registration_refused(str(exc)))
        return False
    return True


# The container's mounts: `workspace` at each target, each `outside` at its own path.
Reach = collections.namedtuple("Reach", "workspace targets outside")


def mount_root(reach, host):
    """The workspace if `host` is below it, else the `outside` dir at or above `host`, or None."""
    if is_inside(host, reach.workspace):
        return reach.workspace
    return next((root for root in reach.outside
                 if host == root or is_inside(host, root)), None)


def mounted_root(reach, host):
    """The mounted directory at or above `host`, the workspace first, or None."""
    return reach.workspace if host == reach.workspace else mount_root(reach, host)


def container_paths(reach, host):
    """Every container path at which `reach` makes `host` visible."""
    root = mounted_root(reach, host)
    if root is None:
        return []
    if root != reach.workspace:
        return [host]
    if host == reach.workspace:
        return list(reach.targets)
    relative = os.path.relpath(host, reach.workspace)
    return [os.path.join(target, relative) for target in reach.targets]


def ancestors_between(path, root):
    """The directories from `root` down to `path`, both ends excluded."""
    if not is_inside(path, root):
        return []
    parts = os.path.relpath(path, root).split(os.sep)
    return [os.path.join(root, *parts[:depth])
            for depth in range(1, len(parts))]


def gitdir_records(reach, checkout, common, worktree_at, warn):
    """(container path, replacement file) for the own `gitdir` of `checkout`.

    `checkout` is the workspace or a directory in it, and its record names its
    place under `worktree_at`. Empty unless it is a linked worktree of `common`
    and `worktree_at` is given. Every refusal precedes the write, so a refused
    one leaves nothing on the host.
    """
    if not worktree_at:
        return []
    git_dir = linked_worktree_git_dir(checkout, common, warn)
    if git_dir is None:
        return []
    if worktree_at not in reach.targets:
        warn(registration_refused(
            "%s is not one of the paths the workspace is mounted at (%s)"
            % (worktree_at, ", ".join(reach.targets))))
        return []
    at, = container_paths(reach._replace(targets=(worktree_at,)), checkout)
    if not spellable(at):
        warn(registration_refused("%s %s" % (at, UNSPELLABLE)))
        return []
    record = os.path.join(git_dir, "gitdir")
    if os.path.islink(record):
        warn(registration_refused("%s is a symlink" % record))
        return []
    if not os.path.isfile(record):
        warn(registration_refused("%s has no gitdir record" % git_dir))
        return []
    if not mountable(record, warn):
        return []
    destinations = [container for container in container_paths(reach, record)
                    if mountable(container, warn)]
    if not destinations:
        return []
    source = gitdir_record_source(checkout, at)
    if not spellable(source):
        warn(registration_refused("%s %s" % (source, UNSPELLABLE)))
        return []
    # TMPDIR may sit in the workspace, where the container could rewrite the
    # source and a host `git clean -fdx` could delete it mid-session.
    root = mounted_root(reach, os.path.realpath(os.path.dirname(source)))
    if root:
        warn(registration_refused(
            "%s is inside %s, which the container mounts" % (source, root)))
        return []
    if not write_gitdir_record(source, at, warn):
        return []
    return [(container, source) for container in destinations]


def worktree_in_plan(commons, plan, warn):
    """True if a worktree of a common git dir in `commons` is checked out at or under `plan`, reported.

    Read from each worktree's `gitdir` record, counting only a checkout whose
    pointer file is still there, as the pointer guard does. `swarmforge.worktrees`
    refuses such a name, but plain `git worktree add` does not.
    """
    for worktree in (path for common in commons for path in worktree_git_dirs(common)):
        checkout = worktree_checkout(worktree)
        if checkout and (checkout == plan or is_inside(checkout, plan)):
            warn("%s is a worktree checked out in %s, where the plan's guard "
                 "would leave its .git pointer writable; the plan repository "
                 "is not mounted" % (checkout, plan))
            return True
    return False


def plan_at_free(plan_at, taken, warn):
    """True if `plan_at` can hold the plan beside the container paths `taken`.

    A refusal is reported.
    """
    if not os.path.isabs(plan_at):
        reason = "is not an absolute path"
    elif not spellable(plan_at):
        reason = UNSPELLABLE
    else:
        clash = next((path for path in taken if targets_overlap(plan_at, path)),
                     None)
        if clash is None:
            return True
        reason = "overlaps %s, which the container already mounts" % clash
    warn("%s %s; the plan repository is not mounted there" % (plan_at, reason))
    return False


def add_plan_mounts(specs, plan, containers, warn):
    """Add `plan` read-write at each of `containers`, with the checkout guard.

    Of the guard's mounts only plan's own paths are kept, which catches a
    `plan/.git` swapped after `plan_repository` checked it. A destination
    already in `specs` keeps the spec it has.
    """
    for container in containers:
        if mountable(container, warn):
            specs.setdefault(container, "%s:%s" % (plan, container))
    for spec in build_mounts(plan, containers, warn=warn):
        source = spec.split(":")[0]
        if source == plan or is_inside(source, plan):
            specs.setdefault(spec.split(":")[1], spec)


def build_mounts(workspace, targets, warn=None, worktree_at=None,
                 plan_at=None, repos=(), project=None):
    """Every mount that guards `workspace`'s git configuration.

    Each host path is placed at every container path it is reachable from:
    below a `--target` when it lives in the workspace, and at its own absolute
    path when it does not -- which is where the pointer file naming it says to
    look. Two paths landing on the same container path keep the first, since
    docker refuses a repeated mount destination.

    `worktree_at`, one of `targets`, is where the session starts; a linked
    worktree then also gets its registration restated for that path.

    `plan_at` is a container path for `layout_plan`'s repository, mounted
    after everything else unless `plan_at_free` refuses.

    `repos`, as `repo_checkout` gives them, are guarded in place of
    `workspace`, which gets `root_placeholder`.

    `project` is a root `project_root` accepts: the workspace's layout is
    `project_layout` without `repos`, and with them `plan_at` takes the plan
    from `project_layout(project)`.
    """
    report = warn or (lambda message: None)
    reported = set()

    def warn(message):
        # An unguardable directory is reached once per path below it.
        if message not in reported:
            reported.add(message)
            report(message)

    workspace = os.path.realpath(workspace)
    if repos:
        # First, so git looking for a repo above a `--repo` stops at it.
        placeholder = root_placeholder(workspace, warn)
        common = None
        passes = [(checkout, repo_common_dir(checkout, warn)) for checkout in repos]
    else:
        placeholder = None
        common = None if project else common_git_dir(workspace, warn)
        passes = [(workspace, common)]
    passes = [(checkout, git_dir) for checkout, git_dir in passes if git_dir]

    # A git dir outside the workspace is mounted at its own path.
    outside = tuple(git_dir for _, git_dir in passes
                    if git_dir != workspace and not is_inside(git_dir, workspace))
    for git_dir in outside:
        warn("Detected a git dir outside the workspace; mounting it: %s"
             % git_dir)
    reach = Reach(workspace, tuple(targets), outside)

    if project and not repos:
        layout = project_layout(workspace, warn)
    else:
        layout = layout_of(workspace, common, warn)
    sealed = common if layout.view_read_only else None
    # Quiet: a refused registration is reported only when one is restated.
    own = {linked_worktree_git_dir(checkout, git_dir, lambda message: None)
           for checkout, git_dir in passes}

    # A directory precedes what hangs off it; the first spec per container wins.
    plan = []

    def guard(host, read_only):
        for ancestor in ancestors_between(host, mount_root(reach, host)):
            plan.append((ancestor, False))
        plan.append((host, read_only))

    if placeholder:
        guard(placeholder, True)

    # Guarding a git dir is moot if its pointer can be repointed elsewhere.
    pointers = [os.path.join(checkout, ".git") for checkout, _ in passes]
    for pointer in pointers:
        if os.path.islink(pointer):
            warn("%s is a symlink; the container can repoint it at a git dir "
                 "none of these mounts cover" % pointer)

    # Each submodule is a repository in its own right. A queue, not a walk:
    # one sits under a repository's `modules/` or a linked worktree's.
    commons = [git_dir for _, git_dir in passes]
    pending = commons[::-1]
    seen = set()
    while pending:
        repository = pending.pop()
        if repository in seen or not mountable(repository, warn):
            continue
        seen.add(repository)
        config = read_config(repository)
        worktree_config = worktree_config_enabled(config)
        if is_true(config, "core.bare"):
            warn(bare_flip_warning(repository))
        if repository != workspace:
            # A bare repo is its own workspace mount, already a mount point.
            guard(repository, repository == sealed)
        for path in guarded_paths(repository, REPOSITORY_FILES,
                                  REPOSITORY_DIRS, worktree_config, warn):
            guard(path, True)
        # A submodule's or separate-git-dir checkout, whose `.git` points here.
        checkout = submodule_checkout(repository, config)
        if checkout:
            pointers.append(os.path.join(checkout, ".git"))
        pending += submodule_git_dirs(repository)
        for worktree in worktree_git_dirs(repository):
            if not mountable(worktree, warn):
                continue
            checked_out = worktree_checkout(worktree)
            # A checkout in the workspace is within the session's reach anyway.
            guard(worktree, repository in commons and worktree not in own
                  and not (checked_out and is_inside(checked_out, workspace)))
            # The extension is the repository's, not the worktree's.
            for path in guarded_paths(worktree, WORKTREE_FILES, (),
                                      worktree_config, warn):
                guard(path, True)
            pointers.append(worktree_checkout_pointer(worktree))
            pending += submodule_git_dirs(worktree)

    for pointer in pointers:
        if pointer and os.path.isfile(pointer) and not os.path.islink(pointer) \
                and container_paths(reach, pointer) and mountable(pointer, warn):
            guard(pointer, True)

    read_only_hosts = {host for host, read_only in plan if read_only}
    specs = {}
    for host, read_only in plan:
        # A bind under a read-only dir pins an inode; a writable one reopens it.
        if read_only_hosts.intersection(ancestors_between(host, os.sep)):
            continue
        read_only = read_only or sealed is not None
        for container in container_paths(reach, host):
            if not mountable(container, warn):
                continue
            spec = "%s:%s:ro" % (host, container) if read_only \
                else "%s:%s" % (host, container)
            specs.setdefault(container, spec)
    for checkout, repo_common in passes:
        for container, source in gitdir_records(
                reach, checkout, repo_common, worktree_at, warn):
            specs.setdefault(container, "%s:%s:ro" % (source, container))
    if layout.view_read_only and layout.repository:
        add_plan_mounts(specs, layout.repository,
                        [os.path.join(target, PLAN) for target in targets], warn)
    if plan_at:
        plan_layout = project_layout(project, warn) if project and repos else layout
        plan_repo = layout_plan(plan_layout, common, warn)
        if plan_repo and plan_at_free(plan_at, list(targets) + list(specs), warn):
            add_plan_mounts(specs, plan_repo, [plan_at], warn)
    return list(specs.values())


def main(argv, out=sys.stdout, err=sys.stderr):
    try:
        workspace, targets, worktree_at, view_mode, plan_at, repos, project = \
            parse_args(argv)
    except UsageError as exc:
        err.write("git-guard: %s\n" % exc)
        return 2

    def warn(message):
        err.write("%s\n" % message)

    lines = []
    if view_mode:
        # Quiet: build_mounts reports whatever deciding the layout finds.
        read_only = not repos and (
            project is not None or workspace_layout(workspace).view_read_only)
        lines.append("ro" if read_only else "rw")

    try:
        lines += build_mounts(workspace, targets, warn=warn,
                              worktree_at=worktree_at, plan_at=plan_at,
                              repos=repos, project=project)
    except GuardError as exc:
        err.write("git-guard: %s\n" % exc)
        return 1
    for line in lines:
        out.write("%s\n" % line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
