"""Create an empty bare repo with an unborn default branch as a worktree.

`swarmforge init PATH [--branch NAME]` creates `PATH/`, initializes the bare
repository `PATH/.git`, adds `PATH/<branch>` as a linked worktree on a branch
with no commits yet, and creates the empty repository `PATH/plan`. The
worktree path is printed on success; a `plan` the worktree occupies is
skipped with a note on stderr.
"""

from swarmforge import worktrees

from .args import DIRECTORIES, nonempty, note


def configure(parser):
    parser.add_argument("path", metavar="PATH", type=nonempty,
                        help="directory to create").completer = DIRECTORIES
    parser.add_argument(
        "--branch", metavar="NAME", type=nonempty,
        help="name for the default branch, instead of git's "
             "init.defaultBranch")


def run(options):
    print(worktrees.init(options.path, branch=options.branch, warn=note))
    return 0
