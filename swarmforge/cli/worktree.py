"""Add and remove worktrees of a clone or init layout, each in its own tmux window."""

import argparse
import collections
import os
import time

from swarmforge import command, gitguard, harness, names, orgs, tmux, worktrees
from swarmforge.anvil import DockerCLI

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

CLOSE_TIMEOUT = 60

POLL_INTERVAL = 0.5

CLOSE_DESCRIPTION = """\
Close the tmux window of the worktree <root>/NAME, then remove the worktree.

NAME is a linked worktree of the layout holding the current directory, and
not the default branch's; run this from another window than its own. One
with changes or untracked files is refused unless --force. Closing its
window hangs up the session running there; the worktree is removed once
that session's anvil container is gone, waited for up to %d seconds, and if
it outlasts them nothing is removed. An anvil running for a worktree with no
window to close is refused at once. Only the container's default name is
waited for, not one a `<PREFIX>_CTR` make variable overrides. The branch is
kept.
""" % CLOSE_TIMEOUT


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
    close = actions.add_parser(
        "close", help=CLOSE_DESCRIPTION.splitlines()[0],
        description=CLOSE_DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    close.add_argument(
        "name", metavar="NAME", type=nonempty,
        help="the worktree's directory under the layout root")
    close.add_argument(
        "--force", action="store_true",
        help="remove the worktree even with changes or untracked files")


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


Place = collections.namedtuple(
    "Place", "repository path registered naming session tagged")


def find_place(name):
    """Worktree `name`'s Place in the layout holding the current directory.

    `path` and `registered` are `worktrees.worktree_place`'s, once
    `clone_layout` and `worktrees.check_worktree_name` accept the layout
    and `name`. `naming` is the session naming for the directory's org, and
    `session` and `tagged` what `tmux.find_repo_session` finds with it.
    """
    cwd = os.getcwd()
    repository = clone_layout(cwd)
    worktrees.check_worktree_name(repository.git_dir, name)
    path, registered = worktrees.worktree_place(repository, name)
    naming = session_naming(orgs.resolve(cwd, os.environ))
    session, tagged = tmux.find_repo_session(repository.root,
                                             default=naming.get("default"))
    return Place(repository, path, registered, naming, session, tagged)


def new_action(options):
    """Add worktree NAME and open its window, or switch to the window it has.

    Checks that can refuse come first. A worktree added here has no window
    yet, so none is adopted for it.
    """
    argv = None
    if options.harness:
        argv = [os.path.join(options.checkout, "bin", "swarmforge"),
                "launch", options.harness]
        tmux.check_command(argv)
    repository, path, registered, naming, found, tagged = find_place(options.name)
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


def present(docker, containers):
    """The `containers` docker has."""
    return {name for name in containers if docker.container_exists(name)}


def removal_hint(containers):
    """How to clear `containers` left behind by a session that no longer runs."""
    return "if it is not running, remove it with `docker rm %s`" % " ".join(sorted(containers))


def wait_until_gone(docker, containers):
    """The `containers` docker still has after polling up to CLOSE_TIMEOUT seconds; empty once all are gone."""
    deadline = time.monotonic() + CLOSE_TIMEOUT
    left = present(docker, containers)
    while left and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL)
        left = present(docker, left)
    return left


def close_action(options):
    """Close worktree NAME's window, wait for its anvil to stop, and remove the worktree.

    The checks here, docker answering included, refuse before the window is
    closed; git's own refusals of `worktree remove`, such as of a locked
    worktree, come after it. The anvil's container is the one `swarmforge
    launch` names for the worktree by default, under any harness.
    """
    place = find_place(options.name)
    path, registered = place.path, place.registered
    if registered is None:
        raise worktrees.LayoutError("%s is not a worktree of %s"
                                    % (path, place.repository.root))
    default = worktrees.local_default_branch(place.repository.git_dir)
    if default in (registered.branch, options.name):
        raise worktrees.LayoutError(
            "%s is the default branch %s's worktree, which stays checked out"
            % (path, default))
    window_id = place.tagged.get(path)
    pane = os.environ.get("TMUX_PANE")
    if window_id and pane and tmux.pane_window(pane) == window_id:
        raise worktrees.LayoutError(
            "this runs in %s's own window, which closing would end; run "
            "close from another window" % path)
    if not options.force and worktrees.has_changes(path):
        raise worktrees.LayoutError(
            "%s has changes or untracked files; commit or remove them, or "
            "pass --force" % path)
    docker = DockerCLI()
    running = present(docker, {names.anvil_container_name(each, path)
                               for each in harness.names()})
    if running and not window_id:
        raise command.CommandError(
            "the anvil container %s is there for %s, which has no tagged "
            "window to close; stop that session first, or %s"
            % (", ".join(sorted(running)), path, removal_hint(running)))
    if window_id:
        tmux.kill_window(window_id)
    left = wait_until_gone(docker, running)
    if left:
        raise command.CommandError(
            "the anvil container %s is still there after %d seconds, so %s "
            "was not removed; %s" % (", ".join(sorted(left)), CLOSE_TIMEOUT,
                                     path, removal_hint(left)))
    worktrees.remove_worktree(place.repository.git_dir, path, force=options.force)
    return 0


ACTIONS = {
    "new": new_action,
    "close": close_action,
}


def run(options):
    return ACTIONS[options.worktree_action](options)
