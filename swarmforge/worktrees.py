"""Build a repository as a bare git dir with its branches checked out beside it.

`clone` and `init` produce the same layout:

    PATH/
      .git/       the repository, bare
      <default>/  a linked worktree of the default branch
      plan/       a repository of its own, empty

Further branches are sibling directories from `git worktree add`, sharing the
objects and refs in `PATH/.git`.

`build_project` lays several repositories out under one root, none checked
out:

    PATH/
      <name>.git/  one per repo, bare, made as `clone` makes `PATH/.git`
      plan/        a repository of its own, empty

`clone_into_project` clones one more repo into it later. A workspace is a
directory below the root holding one linked worktree per repo:

    PATH/
      <workspace>/
        <name>/    a linked worktree of `PATH/<name>.git`

`project_worktree_git_dir` tells such a worktree from any other directory,
`build_project_workspace` makes a workspace or adds the worktrees it lacks,
and `project_workspaces` finds them all.

`core.bare` lives in each bare repository's `config.worktree` rather than its
`config` because the anvil's git guard (`swarmforge.gitguard`) plants a
read-only `commondir` in every git dir it mounts, and git ignores `core.bare`
in a git dir holding one -- a guarded `PATH/.git` would read as a checkout of
`PATH/`. Git reads `config.worktree` after that decision.

`gc.worktreePruneExpire` is `never` in each bare repository's config, so
`git gc` keeps a worktree whose checkout it cannot find, however old. Inside
an anvil the layout's other worktrees are host paths the container lacks, so
they read as prunable, and an automatic `gc` would drop their registration on
the host once it was old enough. The anvil mounts that config read-only, so a
session cannot turn the setting off.

`git clone --bare` is not what builds the clone: it records no
`remote.origin.fetch` refspec, so a later `git fetch` updates nothing, and it
copies every remote branch into `refs/heads/*`, taking the names the worktrees
want. `git init --bare` plus `remote add`, `fetch` and `remote set-head`
avoids both.

`init` needs git >= 2.42 for `git worktree add --orphan`.

`find_repository` reads back any repository's root and worktrees, this layout
or not.
"""

import collections
import contextlib
import os
import re
import shlex
import shutil

from swarmforge import command, gitenv, gitguard


class GitError(command.CommandError):
    """A git command failed; see `command.CommandError`."""


class LayoutError(ValueError):
    """The destination cannot hold the layout; str(exc) names the path."""


def git(cwd, *args, capture=False, quiet=False):
    """Run git in `cwd` through `command.run`, its stdout stripped if captured.

    Git is handed `gitenv.git_environment`, so `cwd` alone decides which
    repository the command lands in.
    """
    output = command.run(["git", "-C", cwd] + list(args), GitError,
                         capture=capture, quiet=quiet,
                         env=gitenv.git_environment())
    return output.strip() if capture else None


def guess_clone_dir(url):
    """The directory name git would clone `url` into.

    Git's own rule: drop trailing blanks and slashes, then a trailing `/.git`
    or `.git`, then take what follows the last `/` or `:`. Splitting on the
    colon too is what makes the scp-like `git@host:r.git` give `r`.
    """
    name = url.rstrip(" \t/")
    if name.endswith("/.git"):
        name = name[: -len("/.git")]
    elif name.endswith(".git"):
        name = name[: -len(".git")]
    for separator in ("/", ":"):
        name = name.rsplit(separator, 1)[-1]
    if not name:
        raise LayoutError("cannot work out a directory name from %r" % url)
    return name


def init_bare(git_dir, initial_branch=None):
    """Create `git_dir` as a bare repository whose `gc` prunes no worktree by age.

    Without `initial_branch`, HEAD follows `init.defaultBranch`, which
    `local_default_branch` reads back.
    """
    git_dir = os.path.abspath(git_dir)
    args = ["init", "-q", "--bare"]
    if initial_branch:
        args += ["--initial-branch", initial_branch]
    git(os.path.dirname(git_dir), *(args + [git_dir]))
    git(git_dir, "config", "gc.worktreePruneExpire", "never")


def fetch_origin(git_dir, url):
    """Point `git_dir` at `url` as origin and fetch it.

    `remote set-head -a` records which remote branch is the default. A remote
    with no branches has none, so that step is allowed to fail and
    `remote_default_branch` is where the caller finds out.
    """
    git(git_dir, "remote", "add", "origin", url)
    git(git_dir, "fetch", "origin")
    try:
        git(git_dir, "remote", "set-head", "origin", "-a")
    except GitError:
        pass


def remote_default_branch(git_dir):
    """The branch name origin calls its default, from `refs/remotes/origin/HEAD`.

    Only the remote-tracking prefix is removed, so `release/1.0` comes back
    whole.
    """
    prefix = "refs/remotes/origin/"
    try:
        ref = git(git_dir, "symbolic-ref", "refs/remotes/origin/HEAD",
                  capture=True, quiet=True)
    except GitError:
        raise GitError("could not determine origin's default branch (it may "
                       "have no branches); pass --branch")
    if not ref.startswith(prefix):
        raise GitError("origin/HEAD does not name a branch: %s" % ref)
    return ref[len(prefix):]


def local_default_branch(git_dir):
    """The branch `git_dir`'s HEAD names, born or not."""
    return git(git_dir, "symbolic-ref", "--short", "HEAD", capture=True,
               quiet=True)


FALLBACK_DEFAULT_BRANCHES = ("main", "master")

Worktree = collections.namedtuple("Worktree", "path branch locked")

Repository = collections.namedtuple("Repository", "git_dir root worktrees")


def default_branch_candidates(git_dir):
    """Branch names that may be the default, most authoritative first.

    Origin's default leads; then the shared HEAD, which in a bare layout is the
    default branch and in a checkout is the main worktree's own branch.
    """
    candidates = []
    for probe in (remote_default_branch, local_default_branch):
        try:
            candidates.append(probe(git_dir))
        except GitError:
            pass
    return candidates + list(FALLBACK_DEFAULT_BRANCHES)


def common_dir(path):
    """The git dir every worktree of `path`'s repository shares."""
    if not os.path.isdir(path):
        raise LayoutError("%s is not a directory" % path)
    try:
        return git(path, "rev-parse", "--path-format=absolute",
                   "--git-common-dir", capture=True, quiet=True)
    except GitError as exc:
        if exc.returncode is None:
            raise
        raise GitError("%s is not inside a git repository" % path,
                       exc.returncode)


def list_worktrees(path):
    """Every worktree of `path`'s repository as git lists them, main first.

    `branch` is the short branch name, or None for a bare or detached entry;
    `locked` is whether `git worktree lock` holds it.
    """
    listing = git(path, "worktree", "list", "--porcelain", "-z", capture=True)
    entries = []
    for field in listing.split("\0"):
        if field.startswith("worktree "):
            entries.append(Worktree(field[len("worktree "):], None, False))
        elif field.startswith("branch refs/heads/") and entries:
            branch = field[len("branch refs/heads/"):]
            entries[-1] = entries[-1]._replace(branch=branch)
        elif (field == "locked" or field.startswith("locked ")) and entries:
            entries[-1] = entries[-1]._replace(locked=True)
    return entries


def _root(git_dir, first):
    """Where the repository lives, given the first worktree git lists."""
    if os.path.realpath(first.path) != os.path.realpath(git_dir):
        return first.path
    try:
        return git(git_dir, "rev-parse", "--show-toplevel", capture=True,
                   quiet=True)
    except GitError:
        return first.path


def find_repository(path):
    """`path`'s repository: its shared git dir, root, and worktrees, main first.

    The root is the first worktree git lists: the layout root of `clone` or
    `init`, or an ordinary clone's checkout. When that entry is only the git
    dir, the root is the checkout its `core.worktree` names, as a submodule's
    does; a `--separate-git-dir` clone names none, so its git dir stays root.
    Every path inside the repository finds the same root.
    """
    git_dir = common_dir(path)
    listed = list_worktrees(path)
    return Repository(git_dir, _root(git_dir, listed[0]), listed)


def set_head(git_dir, branch):
    """Point HEAD at `branch`: the default branch a clone of this repo gets."""
    git(git_dir, "symbolic-ref", "HEAD", "refs/heads/%s" % branch)


def clone_bare(git_dir, url, branch=None):
    """Create `git_dir` as a bare repository fetched from `url`; return its default branch.

    That is `branch`, or else origin's default, and HEAD names it.
    `core.bare` is kept in the worktree config. No worktree is added.
    """
    init_bare(git_dir)
    fetch_origin(git_dir, url)
    default = branch or remote_default_branch(git_dir)
    set_head(git_dir, default)
    make_bare_by_worktree_config(git_dir)
    return default


def make_bare_by_worktree_config(git_dir):
    """Move `core.bare` into `git_dir`'s worktree config, keeping it bare.

    Running it over a git dir that already carries the config changes nothing.
    """
    for step in gitguard.BARE_REPAIR_STEPS:
        try:
            git(git_dir, *step)
        except GitError as exc:
            # Exit 5 from `config --unset` is git's "key not present".
            if "--unset" not in step or exc.returncode != 5:
                raise


def add_worktree(git_dir, branch, path, start=None, orphan=False, track=True):
    """Check `branch` out at `path` as a linked worktree of `git_dir`.

    `orphan` creates the branch unborn. `start` is the commit-ish a new branch
    is created at, and sets up tracking when it is a remote-tracking ref and
    `track` holds. With neither, `branch` is one the repository already has.
    git resolves a relative `path` against its own working directory, not the
    repository.
    """
    args = ["worktree", "add"]
    if orphan:
        args += ["--orphan", "-b", branch, path]
    elif start is not None:
        args += ["-b", branch] + ([] if track else ["--no-track"]) + [path, start]
    else:
        args += [path, branch]
    git(git_dir, *args)


def remove_worktree(git_dir, path, force=False):
    """Remove the linked worktree at `path`, keeping its branch.

    Git refuses one with changes or untracked files unless `force`.
    """
    git(git_dir, "worktree", "remove", *(["--force"] if force else []), path)


def has_changes(path, git_dir=None):
    """Whether the worktree at `path` has changes or untracked files, in submodules too.

    A worktree whose directory is gone has none, as `git worktree remove` sees it.
    Given its own `git_dir`, git reads that instead of `path`'s `.git`.
    """
    if not os.path.isdir(path):
        return False
    located = ["--git-dir=" + git_dir, "--work-tree=" + path] if git_dir else []
    return bool(git(path, *located, "status", "--porcelain", "--ignore-submodules=none",
                    capture=True, quiet=True))


def is_registered(git_dir, path):
    """Whether `git_dir`'s repository has a worktree registered at `path`."""
    return _registered_at(list_worktrees(git_dir), path) is not None


WORKTREE_NAME_LIMIT = 100

_WORKTREE_NAME = re.compile(r"[A-Za-z0-9._/-]+")


def usable_worktree_name(name):
    """Whether `name` suits a worktree directory, as far as can be told without git.

    It uses only `[A-Za-z0-9._/-]`, holds at most WORKTREE_NAME_LIMIT
    characters, and has no empty segment and none starting with `-` or `.`.
    """
    return (len(name) <= WORKTREE_NAME_LIMIT and bool(_WORKTREE_NAME.fullmatch(name))
            and not any(segment[:1] in ("", "-", ".") for segment in name.split("/")))


def check_worktree_name(git_dir, name):
    """Refuse `name` unless it can be both a branch of `git_dir` and a directory under its root.

    A LayoutError unless `usable_worktree_name` and `git check-ref-format
    --branch` both accept it.
    """
    if not usable_worktree_name(name):
        raise LayoutError(
            "%r is not a usable worktree name: use at most %d characters, "
            "only letters, digits, `.`, `_`, `-` and `/`, with no empty "
            "segment and none starting with `-` or `.`"
            % (name, WORKTREE_NAME_LIMIT))
    if not _succeeds(git_dir, "check-ref-format", "--branch", name):
        raise LayoutError("%r is not a valid branch name" % name)


def _unresolved(path):
    """`path` with its directory resolved but not its last component."""
    return os.path.join(os.path.realpath(os.path.dirname(path)),
                        os.path.basename(path))


def in_plan_slot(name):
    """Whether worktree `name` starts in the `plan` slot the layout keeps for its own repository."""
    return name.split("/")[0] == gitguard.PLAN


def _check_place(root, name, is_workspace=None):
    """Refuse, as a LayoutError, a `name` under `root` that is `in_plan_slot` or would nest.

    It nests when anything on the way down from `root` is a symlink, not a
    directory, holds a `.git`, which would put it inside another checkout,
    or passes `is_workspace`.
    """
    if in_plan_slot(name):
        raise LayoutError("%s is kept for the layout's own repository"
                          % os.path.join(root, gitguard.PLAN))
    segments = name.split("/")
    for depth in range(1, len(segments)):
        parent = os.path.join(root, *segments[:depth])
        if os.path.islink(parent) or os.path.lexists(os.path.join(parent, ".git")) \
                or (os.path.lexists(parent) and not os.path.isdir(parent)) \
                or (is_workspace is not None and is_workspace(parent)):
            raise LayoutError("%s is a symlink, a checkout%s or not a directory, "
                              "so %s cannot go inside it" % (
                                  parent, "" if is_workspace is None else ", a workspace", name))


def _registered_at(entries, path):
    """The Worktree among `entries` registered at `path`, or None."""
    return next((entry for entry in entries
                 if _unresolved(entry.path) == _unresolved(path)), None)


def worktree_place(repository, name):
    """The path `<root>/<name>` for a checked name, and the Worktree registered there or None.

    A LayoutError if `_check_place` refuses `name` or anything else is at
    that path.
    """
    root = repository.root
    path = os.path.join(root, name)
    _check_place(root, name)
    registered = _registered_at(repository.worktrees, path)
    if os.path.lexists(path) and registered is None:
        raise LayoutError("%s already exists and is not a worktree" % path)
    return path, registered


def has_branch(git_dir, branch):
    """True if `git_dir` holds the local branch `branch`."""
    return _succeeds(git_dir, "show-ref", "--verify", "--quiet",
                     "refs/heads/" + branch)


def ref_names(git_dir, field, *patterns):
    """`git_dir`'s refs under `patterns`, each as for-each-ref's `field` gives it.

    Symbolic refs, such as `origin/HEAD`, are left out.
    """
    listing = git(git_dir, "for-each-ref", "--format=%(" + field + ") %(symref)",
                  *patterns, capture=True, quiet=True)
    lines = (line.partition(" ") for line in listing.splitlines())
    return [name for name, _, symref in lines if not symref]


def _probe(cwd, *args):
    """Git `args`' stripped stdout in `cwd`, or None when it exits non-zero; a git that cannot run is a GitError."""
    try:
        return git(cwd, *args, capture=True, quiet=True)
    except GitError as exc:
        if exc.returncode is None:
            raise
        return None


def _succeeds(cwd, *args):
    """Whether git `args` exits 0 in `cwd`; see `_probe`."""
    return _probe(cwd, *args) is not None


def origin_url(path):
    """The `remote.origin.url` the repository holding `path` sets, as written; None without one or a repository."""
    return _probe(path, "config", "--local", "--get", "remote.origin.url") or None


def add_plan(dest, warn=None):
    """Create `dest/plan` as a repository of its own beside the layout.

    A session launched at `dest` writes only there. Called once the rest of
    the layout is in a `dest` that started empty, so anything already at that
    path is a worktree of the layout or holds it, however the filesystem
    folds case; then nothing is created and `warn`, if given, is told why.
    """
    plan = os.path.join(dest, gitguard.PLAN)
    if os.path.lexists(plan):
        if warn:
            warn("%s holds the default branch's worktree, so no %s "
                 "repository was created" % (plan, gitguard.PLAN))
        return
    git(dest, "init", "-q", plan)


def _claim(dest):
    """Create `dest`, returning the topmost path `_release` may remove.

    Anything already at `dest` is someone else's -- an empty directory
    included, since `_release` deletes what this created. That is `dest` plus
    any parent `makedirs` brought with it, so a failed `clone URL a/b/c`
    leaves no `a` behind.
    """
    if os.path.exists(dest) or os.path.islink(dest):
        raise LayoutError("%s already exists" % dest)
    claimed = dest
    parent = os.path.dirname(claimed)
    while parent and not os.path.exists(parent):
        claimed = parent
        parent = os.path.dirname(parent)
    try:
        os.makedirs(dest)
    except OSError as exc:
        raise LayoutError("cannot create %s: %s" % (dest, exc.strerror))
    return claimed


def _release(dest, claimed):
    """Undo a `_claim` whose build failed, back up to `claimed`, with `_remove_empty_dirs`."""
    shutil.rmtree(dest, ignore_errors=True)
    _remove_empty_dirs(dest, os.path.dirname(claimed))


def _remove_empty_dirs(path, stop):
    """Remove `path` and each parent below its ancestor `stop`, one at a time with `os.rmdir`.

    A missing one counts as removed; the first that cannot go, such as one
    something else has filled, ends it.
    """
    while path != stop:
        try:
            os.rmdir(path)
        except FileNotFoundError:
            pass
        except OSError:
            return
        path = os.path.dirname(path)


@contextlib.contextmanager
def _building(dest):
    """`_claim` `dest` for the build run inside, and `_release` it should the build raise."""
    claimed = _claim(dest)
    try:
        yield
    except BaseException:
        _release(dest, claimed)
        raise


def clone(url, dest, branch=None, warn=None):
    """Build the layout at `dest` from `url`, returning the worktree path.

    `branch` chooses what is checked out and what the bare HEAD names; without
    it both follow the remote's default. `add_plan` adds `dest/plan`, and
    `warn` hears when it cannot.
    """
    dest = os.path.abspath(dest)
    with _building(dest):
        git_dir = os.path.join(dest, ".git")
        default = clone_bare(git_dir, url, branch)
        path = os.path.join(dest, default)
        add_worktree(git_dir, default, path, start="origin/%s" % default)
        add_plan(dest, warn)
        return path


def init(dest, branch=None, warn=None):
    """Build an empty layout at `dest`, returning the worktree path.

    The default branch is `branch`, or whatever `init.defaultBranch` gives the
    new repository; it is unborn either way, so the worktree starts empty.
    `dest/plan` and `warn` are as for `clone`.
    """
    dest = os.path.abspath(dest)
    with _building(dest):
        git_dir = os.path.join(dest, ".git")
        init_bare(git_dir, initial_branch=branch)
        default = branch or local_default_branch(git_dir)
        make_bare_by_worktree_config(git_dir)
        path = os.path.join(dest, default)
        add_worktree(git_dir, default, path, orphan=True)
        add_plan(dest, warn)
        return path


def build_project(dest, repos):
    """Build the project layout at `dest`, one `<name>.git` per (name, url) in `repos`.

    Each is made by `clone_bare` and none is checked out; `add_plan` adds
    `dest/plan`. A failure anywhere removes everything this made.
    """
    dest = os.path.abspath(dest)
    with _building(dest):
        for name, url in repos:
            clone_bare(project_git_dir(dest, name), url)
        add_plan(dest)


def project_git_dir(root, name):
    """The bare repository of repo `name` in the project laid out at `root`."""
    return os.path.join(root, name + gitguard.REPO_GIT_SUFFIX)


def project_worktree_git_dir(root, directory, name):
    """`gitguard.linked_worktree_git_dir` of `<directory>/<name>` in the project at `root`'s repo `name`, or None.

    It adds that the `.git` is a regular file, not a symlink, and that the
    worktree's `gitdir` record points back at it. Both paths are compared as
    given, so `root` and `directory` are real paths.
    """
    pointer = os.path.join(directory, name, ".git")
    if os.path.islink(pointer) or not os.path.isfile(pointer):
        return None
    git_dir = gitguard.linked_worktree_git_dir(
        os.path.dirname(pointer), project_git_dir(root, name), gitguard.discard)
    if git_dir and gitguard.worktree_checkout_pointer(git_dir) == pointer:
        return git_dir
    return None


def project_worktree_git_dirs(root, directory, repos):
    """Each of `repos` with its `project_worktree_git_dir` at `directory`, or None, in order.

    `directory` is a workspace when any of them is not None.
    """
    return [(name, project_worktree_git_dir(root, directory, name)) for name in repos]


WorkspacePlace = collections.namedtuple("WorkspacePlace", "path present lacking")


def _check_workspace_name(root, repos, name):
    """Refuse, as a LayoutError, a workspace `name` of the project at real path `root` with `repos`.

    It is refused when `check_worktree_name` refuses it for the first repo,
    when its first segment ends in `.git`, or when `_check_place` refuses it
    with any workspace on the way down.
    """
    check_worktree_name(project_git_dir(root, repos[0]), name)
    top = name.split("/")[0]
    if top.endswith(gitguard.REPO_GIT_SUFFIX):
        raise LayoutError("%s is kept for a repo's git dir" % os.path.join(root, top))
    _check_place(root, name, lambda parent: any(
        git_dir for _, git_dir in project_worktree_git_dirs(root, parent, repos)))


def project_workspace_place(root, repos, name):
    """Where workspace `name` of the project at `root` with `repos` goes, as a WorkspacePlace.

    That is the real path `<root>/<name>`, the repos holding a worktree there
    and the ones lacking one, each in `repos`' order. A LayoutError, before
    anything is made, when `_check_workspace_name` refuses `name`, when
    `<root>/<name>` exists and is no workspace, or when a lacking repo's path
    there exists or is still registered with its repo.
    """
    root = os.path.realpath(root)
    _check_workspace_name(root, repos, name)
    path = os.path.join(root, name)
    found = project_worktree_git_dirs(root, path, repos)
    present = [repo for repo, git_dir in found if git_dir]
    if os.path.lexists(path) and not present:
        raise LayoutError("%s already exists and is not a workspace" % path)
    lacking = [repo for repo, git_dir in found if not git_dir]
    for repo in lacking:
        git_dir, worktree = project_git_dir(root, repo), os.path.join(path, repo)
        if os.path.lexists(worktree):
            raise LayoutError("%s already exists and is not a worktree of %s" % (worktree, git_dir))
        stale = _registered_at(list_worktrees(git_dir), worktree)
        if stale:
            raise LayoutError("%s is gone but still registered with %s; clear it with "
                              "`git -C %s worktree remove %s%s`" % (
                                  worktree, git_dir, shlex.quote(git_dir),
                                  "-f -f " if stale.locked else "", shlex.quote(worktree)))
    return WorkspacePlace(path, present, lacking)


def is_emptied_workspace(path):
    """Whether `path` is a directory holding nothing, or only a `gitguard.is_placeholder` `.git`."""
    try:
        entries = os.listdir(path)
    except OSError:
        return False
    return not entries or (entries == [".git"]
                           and gitguard.is_placeholder(os.path.join(path, ".git")))


def project_workspace_worktrees(root, repos, name):
    """Workspace `name` of the project at `root` with `repos`, to be taken apart.

    That is the real path `<root>/<name>` and, in `repos`' order, each
    (repo, Worktree, worktree git dir) registered with the repo's git dir at
    `<path>/<repo>`, the last being `project_worktree_git_dir`'s, or None
    when the directory is gone. A LayoutError when `_check_workspace_name`
    refuses `name`, when `<root>/<name>` is a symlink, when a registered
    worktree's directory is there but `project_worktree_git_dir` does not
    accept it, or when none is registered and `<root>/<name>` is not
    `is_emptied_workspace`.
    """
    root = os.path.realpath(root)
    _check_workspace_name(root, repos, name)
    path = os.path.join(root, name)
    if os.path.islink(path):
        raise LayoutError("%s is a symlink, not a workspace" % path)
    registered = []
    for repo in repos:
        git_dir, worktree = project_git_dir(root, repo), os.path.join(path, repo)
        entry = _registered_at(list_worktrees(git_dir), worktree)
        if not entry:
            continue
        own = project_worktree_git_dir(root, path, repo)
        if os.path.lexists(worktree) and not own:
            raise LayoutError("%s is registered with %s but its .git does not point "
                              "back there" % (worktree, git_dir))
        registered.append((repo, entry, own))
    if not registered and not is_emptied_workspace(path):
        raise LayoutError("%s is not a workspace of the project at %s" % (path, root))
    return path, registered


def tidy_workspace(root, path):
    """Remove workspace `path` of the project at real path `root` unless it is there and not `is_emptied_workspace`; return whether it is gone.

    Its `.git` goes first, then `_remove_empty_dirs` takes the directory and
    each parent below `root`. A `.git` that cannot be removed keeps them all.
    """
    if os.path.lexists(path) and not is_emptied_workspace(path):
        return False
    try:
        os.unlink(os.path.join(path, ".git"))
    except FileNotFoundError:
        pass
    except OSError:
        return False
    _remove_empty_dirs(path, root)
    return not os.path.lexists(path)


def check_start_point(root, repos, ref):
    """Refuse, as a GitError naming them, the `repos` of the project at `root` where `ref` is no commit."""
    unresolved = [repo for repo in repos if not _succeeds(
        project_git_dir(root, repo), "rev-parse", "--verify", "--quiet",
        "--end-of-options", ref + "^{commit}")]
    if unresolved:
        raise GitError("%s is not a commit in %s" % (ref, ", ".join(unresolved)))


def _undo_additions(added, name):
    """Undo `build_project_workspace`'s `added`, newest first; return what is left behind.

    Each entry is (repo, git dir, path, whether the run creates branch
    `name`): a registered worktree is removed, and a branch the run created
    is deleted whether or not that removal worked.
    """
    left = []
    for repo, git_dir, path, created in reversed(added):
        try:
            if _registered_at(list_worktrees(git_dir), path):
                remove_worktree(git_dir, path, force=True)
        except GitError:
            left.append("%s's worktree at %s" % (repo, path))
        try:
            if created and has_branch(git_dir, name):
                git(git_dir, "branch", "-q", "-D", name)
        except GitError:
            left.append("%s's branch %s" % (repo, name))
    return left


def build_project_workspace(root, repos, name, start=None):
    """Make or extend workspace `name` of the project at `root` with `repos`; return the (repo, path) added.

    `project_workspace_place`, and `check_start_point` over every repo when
    `start` is given, refuse first. Each lacking repo, in order, then gets a
    worktree at `<root>/<name>/<repo>` on its local branch `name`, or on a new
    branch `name` with no upstream at `start`, by default `origin/<default>`
    for the branch its HEAD names. A repo that fails is a GitError naming it,
    raised once `_undo_additions` undoes this run's repos and, if this run
    made `<root>/<name>`, that and any parents go too; the error also names
    whatever the undo left behind.
    """
    place = project_workspace_place(root, repos, name)
    root = os.path.realpath(root)
    if start is not None:
        check_start_point(root, repos, start)
    added = []
    # Claimed whenever placement found it absent, so a racing run's directory is refused.
    made = contextlib.nullcontext() if place.present else _building(place.path)
    with made:
        try:
            for repo in place.lacking:
                git_dir, path = project_git_dir(root, repo), os.path.join(place.path, repo)
                created = not has_branch(git_dir, name)
                added.append((repo, git_dir, path, created))
                try:
                    if created:
                        add_worktree(git_dir, name, path, track=False,
                                     start=start or "origin/" + local_default_branch(git_dir))
                    else:
                        add_worktree(git_dir, name, path)
                except GitError as exc:
                    raise GitError("could not add %s's worktree at %s: %s" % (repo, path, exc),
                                   exc.returncode) from exc
        except BaseException as exc:
            left = _undo_additions(added, name)
            if left and isinstance(exc, Exception):
                raise GitError("%s; rolling back left %s" % (exc, ", ".join(left)),
                               getattr(exc, "returncode", None)) from exc
            raise
    return [(repo, path) for repo, _, path, _ in added]


def clone_into_project(root, name, url):
    """Clone repo `name` into the project at `root` from `url`; return its git dir.

    It is made as `build_project` makes one. A missing `root` or an existing
    git dir is refused, and a failing clone removes the git dir again.
    """
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        raise LayoutError("%s is not a directory" % root)
    git_dir = project_git_dir(root, name)
    with _building(git_dir):
        clone_bare(git_dir, url)
    return git_dir


def project_workspace_repos(root, names):
    """`{workspace: {repo, ...}}` for the project at `root`, each repo of `names` under the workspaces it has a worktree in.

    A workspace is a registered worktree's parent directory relative to
    `root`, whether or not its checkout still exists; a repo without its
    git dir adds none.
    """
    real_root = os.path.realpath(root)
    found = collections.defaultdict(set)
    for name in names:
        git_dir = project_git_dir(root, name)
        if os.path.isdir(git_dir):
            for entry in list_worktrees(git_dir)[1:]:
                found[os.path.relpath(os.path.dirname(os.path.realpath(entry.path)),
                                      real_root)].add(name)
    return dict(found)


def project_workspaces(root, names):
    """The workspaces `project_workspace_repos` finds, sorted."""
    return sorted(project_workspace_repos(root, names))
