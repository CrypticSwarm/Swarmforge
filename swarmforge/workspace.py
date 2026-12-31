"""The workspace a launch from a directory works on.

Usage: workspace DIR

Prints `resolve(DIR).root`, which the Makefile mounts at `/workspace`.

`resolve` reads git and the filesystem only, never an org file, so a launch
still resolves when an org file does not load. Its `Workspace` holds:

  * `kind`, a `Kind`.
  * `root`, the directory mounted at `/workspace`: git's top level for the
    checkout or worktree holding the directory, symlinks resolved as git
    reports it; anywhere git finds no work tree -- outside git, at a clone
    root, in a directory of a clone layout that no worktree holds -- the
    directory as given.
  * `read_only`, whether `root` is mounted read-only, as `gitguard.layout_of`
    decides.
  * `repository`, the session's writable repository: `root` itself, except at
    a clone root, where it is what `gitguard.plan_repository` gives.
  * `repos`, a project workspace's repos: always empty.

A clone worktree is any workspace whose common git dir's
`gitguard.common_dir_layout` is a clone root.
"""

import collections
import enum
import sys

from swarmforge import gitguard, worktrees


class Kind(enum.Enum):
    OUTSIDE_GIT = "outside git"
    CHECKOUT = "checkout"
    CLONE_ROOT = "clone root"
    CLONE_WORKTREE = "clone worktree"
    PROJECT_ROOT = "project root"
    PROJECT_WORKSPACE = "project workspace"


Workspace = collections.namedtuple(
    "Workspace", "kind root read_only repository repos")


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


def resolve(directory, warn=None):
    """The `Workspace` a launch from `directory` works on.

    `warn` gets what `gitguard.layout_with_common_dir` reports for the root.
    """
    root = _top_level(directory)
    layout, common = gitguard.layout_with_common_dir(root, warn)
    if layout.view_read_only:
        return Workspace(Kind.CLONE_ROOT, root, True, layout.repository, ())
    return Workspace(_kind(common), root, False, root, ())


def main(argv, out=sys.stdout, err=sys.stderr):
    """Print the root of the workspace for the one directory in `argv`."""
    if len(argv) != 1 or not argv[0].strip():
        err.write("usage: workspace <directory>\n")
        return 2
    out.write("%s\n" % resolve(argv[0]).root)
    return 0
