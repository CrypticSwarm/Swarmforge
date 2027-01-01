"""The workspace a launch from a directory works on.

Usage: workspace DIR

Prints what the Makefile launches DIR with, from `resolve(DIR, os.environ)`,
one `KEY=VALUE` line each, VALUE running to the end of the line:

  * `root=`, the root it mounts at `/workspace`;
  * in a `PROJECT_KINDS` kind, `project=` the project's root, for git-guard's `--project`;
  * anywhere in a project, its `plan/` checkout included, `slug=`
    `<org>-<project>`, the path under `/repos` every session of the project
    starts in;
  * `tongs=`, the workspace tong layer's directory, unless `tong_layer` gives None;
  * in a project workspace, `repo=NAME=PATH` per repo, in order.

In a project workspace it also says on stderr which repos `resolve` left out
and that neither workspace tongs nor a default `ENV_FILE` are read. Elsewhere
git-guard reports the layout, so nothing but a refusal is printed here.

`resolve` loads every org file, since only they name projects. Its `Workspace` holds:

  * `kind`, a `Kind`.
  * `root`, the directory mounted at `/workspace`: git's top level for the
    checkout or worktree holding the directory, symlinks resolved as git
    reports it; anywhere git finds no work tree -- outside git, at a clone
    root, in a directory of a clone layout that no worktree holds -- the
    directory as given; in a project, its root or workspace, symlinks resolved.
  * `read_only`, whether `root` is mounted read-only, as `gitguard.layout_of`
    decides, or at a project root, `gitguard.project_layout`.
  * `repository`, the session's writable repository: `root` itself, except at
    a clone root, where it is what `gitguard.plan_repository` gives, at a
    project root, `gitguard.project_layout`'s, and in a project workspace,
    which has none.
  * `repos`, a project workspace's repos as (name, path, worktree git dir); else empty.
  * `project`, anywhere under a project's root, (org name, project name,
    real root); else None.

A clone worktree is any workspace whose common git dir's
`gitguard.common_dir_layout` is a clone root.
"""

import collections
import enum
import os
import sys

from swarmforge import gitguard, orgs, worktrees


class Kind(enum.Enum):
    OUTSIDE_GIT = "outside git"
    CHECKOUT = "checkout"
    CLONE_ROOT = "clone root"
    CLONE_WORKTREE = "clone worktree"
    PROJECT_ROOT = "project root"
    PROJECT_WORKSPACE = "project workspace"


# Resolved from the org file alone, as no `.git` marks them.
PROJECT_KINDS = (Kind.PROJECT_ROOT, Kind.PROJECT_WORKSPACE)

Workspace = collections.namedtuple(
    "Workspace", "kind root read_only repository repos project", defaults=(None,))


class WorkspaceError(worktrees.LayoutError):
    """No session can work on a directory; str(exc) says why."""


def _top_level(directory):
    """`directory`'s work tree top level, as `git rev-parse --show-toplevel`; else `directory`."""
    try:
        return worktrees.git(directory, "rev-parse", "--show-toplevel",
                             capture=True, quiet=True)
    except worktrees.GitError:
        return directory


def _kind(common):
    """The kind of a workspace that is not a clone root, from its common git dir."""
    if common is None:
        return Kind.OUTSIDE_GIT
    if gitguard.common_dir_layout(common, gitguard.discard).view_read_only:
        return Kind.CLONE_WORKTREE
    return Kind.CHECKOUT


def _repo_git_dir(root, directory, name):
    """`gitguard.linked_worktree_git_dir` of `<directory>/<name>` in the project at `root`'s repo `name`, or None.

    It adds that the `.git` is a regular file, not a symlink, and that the
    worktree's `gitdir` record points back at it.
    """
    pointer = os.path.join(directory, name, ".git")
    if os.path.islink(pointer) or not os.path.isfile(pointer):
        return None
    git_dir = gitguard.linked_worktree_git_dir(
        os.path.dirname(pointer), worktrees.project_git_dir(root, name), gitguard.discard)
    if git_dir and gitguard.worktree_checkout_pointer(git_dir) == pointer:
        return git_dir
    return None


def _in_project(real, root, project, warn):
    """The `Workspace` for real path `real` under `project`'s real `root`; None to leave it to git.

    By the first component below `root`: none is the project root; `plan` is
    left to git once `gitguard.plan_repository` accepts it, else refused; a
    `<repo>.git` is refused. Elsewhere the workspace is the outermost
    directory holding a worktree `_repo_git_dir` accepts, so nothing written
    inside one makes a smaller one; its repos are those, in the project's
    order, the rest going to `warn`. A directory holding none is refused.
    """
    parts = os.path.relpath(real, root).split(os.sep)
    if parts == [os.curdir]:
        layout = gitguard.project_layout(root, warn)
        return Workspace(Kind.PROJECT_ROOT, root, layout.view_read_only,
                         layout.repository, ())
    if parts[0] == gitguard.PLAN:
        if gitguard.plan_repository(root, None, warn):
            return None
        raise WorkspaceError("%s is not a repository of its own" % os.path.join(root, gitguard.PLAN))
    top = os.path.join(root, parts[0])
    if top in {worktrees.project_git_dir(root, name) for name in project.repos}:
        raise WorkspaceError("%s is in a repo's git dir %s, not in a workspace" % (real, top))
    for depth in range(1, len(parts) + 1):
        directory = os.path.join(root, *parts[:depth])
        found = [(name, _repo_git_dir(root, directory, name)) for name in project.repos]
        if not any(git_dir for _, git_dir in found):
            continue
        for name, git_dir in found:
            if git_dir is None:
                warn("%s is not a worktree of %s, so it is left out" % (
                    os.path.join(directory, name), worktrees.project_git_dir(root, name)))
        return Workspace(Kind.PROJECT_WORKSPACE, directory, False, None, tuple(
            (name, os.path.join(directory, name), git_dir)
            for name, git_dir in found if git_dir))
    raise WorkspaceError("%s is in no workspace of the project at %s: no directory "
                         "on the way holds a worktree of its repos %s"
                         % (real, root, ", ".join(project.repos)))


def resolve(directory, env, org=None, warn=None):
    """The `Workspace` a launch from `directory` works on.

    Every org file in `env`'s orgs dir is loaded, and one that does not load
    is a WorkspaceError. A directory under the root of a project of any org
    is resolved by `_in_project`, and refused when `org` and `env` pick
    another org, as `orgs.resolve` reads them. `warn` gets what
    `_in_project` and `gitguard.layout_with_common_dir` report.
    """
    report = warn or gitguard.discard
    try:
        known = orgs.load_all(orgs.orgs_dir(env))
    except orgs.OrgError as exc:
        raise WorkspaceError(str(exc)) from None
    held = orgs.project_holding(known.values(), directory)
    project = None
    if held:
        owner, name, root = held
        picked = orgs.picked_name(org, env)
        if picked and picked != owner.name:
            raise WorkspaceError("%s is in project %s of org %s, not of org %s, %s" % (
                directory, name, owner.name, picked, orgs.picked_by(org, env)))
        project = (owner.name, name, root)
        resolved = _in_project(os.path.realpath(directory), root,
                               owner.projects[name], report)
        if resolved:
            return resolved._replace(project=project)
    root = _top_level(directory)
    layout, common = gitguard.layout_with_common_dir(root, report)
    if layout.view_read_only:
        return Workspace(Kind.CLONE_ROOT, root, True, layout.repository, (), project)
    return Workspace(_kind(common), root, False, root, (), project)


def tong_layer(resolved):
    """The root whose `.swarmforge/tongs` is `resolved`'s workspace tong layer, or None.

    That is `resolved.root`, except in a project workspace: its root is
    written by agents and tracked by no repository, so it is no layer, and
    its repos' own layers are left out with it. Callers read no defaulted
    `ENV_FILE` where this is None.
    """
    return None if resolved.kind is Kind.PROJECT_WORKSPACE else resolved.root


def main(argv, out=sys.stdout, err=sys.stderr, env=None):
    """Print the lines the module docstring lists for the one directory in `argv`, resolved with `env`, os.environ by default."""
    if len(argv) != 1 or not argv[0].strip():
        err.write("usage: workspace <directory>\n")
        return 2
    reports = []
    try:
        resolved = resolve(argv[0], os.environ if env is None else env,
                           warn=reports.append)
    except WorkspaceError as exc:
        err.write("workspace: %s\n" % exc)
        return 1
    lines = ["root=" + resolved.root]
    if resolved.project:
        org, name, root = resolved.project
        if resolved.kind in PROJECT_KINDS:
            lines.append("project=" + root)
        lines.append("slug=%s-%s" % (org, name))
    layer = tong_layer(resolved)
    if layer:
        lines.append("tongs=" + orgs.tongs_dir(orgs.assets_dir(layer)))
    lines += ["repo=%s=%s" % (repo, path) for repo, path, _ in resolved.repos]
    if resolved.kind is Kind.PROJECT_WORKSPACE:
        reports.append("%s is a project workspace, so no .swarmforge/tongs of it or "
                       "its repos, and no default ENV_FILE, is read" % resolved.root)
        err.writelines(report + "\n" for report in reports)
    out.writelines(line + "\n" for line in lines)
    return 0
