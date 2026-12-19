"""Add worktrees to a clone or init layout, each in its own tmux window."""

import argparse
import os

from swarmforge import gitguard, harness, orgs, tmux, worktrees

from .args import nonempty
from .tmux import session_naming

NEW_DESCRIPTION = """\
Check NAME out as the worktree <root>/NAME and open a tmux window for it.

The layout is the one `swarmforge clone` or `init` built that holds the
current directory. NAME is also the branch: an existing local branch is
checked out, else it is created at --from REF, by default the repository's
default branch. The window opens in the repository's session, named and
tagged as `swarmforge tmux open` would, and runs `swarmforge launch HARNESS`
with --harness, staying open once that exits; without, a shell.

For a worktree that already has a window, it switches to that window and
starts nothing; one without a window is refused.
"""

NEW_USAGE = "%(prog)s NAME [--harness HARNESS] [--from REF] [-d]"


def start_point(value):
    """An argparse `type` for a ref, refusing one git would read as an option."""
    if nonempty(value).startswith("-"):
        raise argparse.ArgumentTypeError("must not start with '-'")
    return value


def configure(parser):
    actions = parser.add_subparsers(dest="worktree_action", metavar="ACTION",
                                    required=True)
    new = actions.add_parser(
        "new", help=NEW_DESCRIPTION.splitlines()[0],
        description=NEW_DESCRIPTION, usage=NEW_USAGE,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    new.add_argument(
        "name", metavar="NAME", type=nonempty,
        help="the branch, and the worktree's directory under the layout root")
    new.add_argument(
        "--harness", choices=harness.names(),
        help="run `swarmforge launch HARNESS` in the window")
    new.add_argument(
        "--from", dest="start", metavar="REF", type=start_point,
        help="where a new branch starts (default: the default branch)")
    new.add_argument(
        "-d", "--detach", action="store_true",
        help="open the window without switching to it, and print it")


def clone_layout(path):
    """The Repository holding `path`, refused unless `clone` or `init` built it.

    The layout's `plan/` repository is refused as well: worktrees go beside
    it, at the root.
    """
    repository = worktrees.find_repository(path)
    if gitguard.workspace_layout(repository.root).view_read_only:
        return repository
    outer = gitguard.workspace_layout(os.path.dirname(repository.root))
    if outer.view_read_only and \
            outer.repository == os.path.realpath(repository.root):
        raise worktrees.LayoutError(
            "%s is the layout's own repository, not a worktree; run this "
            "from the layout root or one of its worktrees" % repository.root)
    raise worktrees.LayoutError(
        "%s is not a layout built by `swarmforge clone` or `init`, so it "
        "has no place for worktrees beside it; clone it with "
        "`swarmforge clone`" % repository.root)


def check_out(git_dir, name, path, start):
    """Check out the local branch `name` at `path`, else create it at `start` or the default branch."""
    if worktrees.has_branch(git_dir, name):
        worktrees.add_worktree(git_dir, name, path)
    else:
        worktrees.add_worktree(
            git_dir, name, path,
            start=start or worktrees.local_default_branch(git_dir))


def without_window(path):
    return worktrees.LayoutError(
        "%s already exists without a window; open it with `swarmforge tmux "
        "open`, or run `swarmforge launch` in it" % path)


def new_action(options):
    """Add worktree NAME and open its window, or switch to the window it has.

    Checks that can refuse come first. A worktree added here has no window
    yet, so none is adopted for it.
    """
    cwd = os.getcwd()
    repository = clone_layout(cwd)
    worktrees.check_worktree_name(repository.git_dir, options.name)
    path, registered = worktrees.worktree_place(repository, options.name)
    argv = None
    if options.harness:
        argv = [os.path.join(options.checkout, "bin", "swarmforge"),
                "launch", options.harness]
        tmux.check_command(argv)
    naming = session_naming(orgs.resolve(cwd, os.environ))
    found, tagged = tmux.find_repo_session(repository.root,
                                           default=naming.get("default"))
    if registered and found is None:
        raise without_window(path)
    if not registered and path in tagged:
        raise worktrees.LayoutError(
            "a tmux window is still open for %s; close it first" % path)
    if not registered:
        check_out(repository.git_dir, options.name, path, options.start)
    windows = tmux.plan_windows(repository.root)
    window = tmux.planned_window(windows, path)
    adopting = windows if registered else [
        other for other in windows if other != window]
    session, opened, tag_session = tmux.repo_session(adopting, **naming)
    window_id = opened.get(window.directory)
    if window_id is None:
        if registered:
            raise without_window(path)
        window_id = tmux.open_window(session.id, window)
        if argv:
            tmux.remain_on_exit(window_id)
            tmux.respawn_window(window_id, window, argv)
    tag_session()
    if options.detach:
        print("%s:%s" % (session.name, window_id))
    else:
        tmux.attach("%s:%s" % (session.id, window_id))
    return 0


ACTIONS = {
    "new": new_action,
}


def run(options):
    return ACTIONS[options.worktree_action](options)
