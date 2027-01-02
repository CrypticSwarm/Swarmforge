"""Add and remove worktrees of a clone or init layout, or a project's workspaces, each in its own tmux window."""

import argparse
import collections
import functools
import os
import re
import shlex
import sys
import time

from swarmforge import command, gitguard, harness, names, orgs, tmux, worktrees
from swarmforge.anvil import DockerCLI, discard_opening_message_copy
from swarmforge.privatefile import user_temp_dir_env
from swarmforge.workspace import Kind, find_project
from swarmforge.workspace import resolve as resolve_workspace

from .args import (
    configure_no_prompt,
    configure_opening_message,
    configure_plan,
    entry_point,
    nonempty,
    note,
)
from .launch import new_opening_message_copy
from .tmux import session_naming

NEW_DESCRIPTION = """\
Check NAME out as the worktree <root>/NAME and open a tmux window for it.

The layout is the one `swarmforge clone` or `init` built that holds the
current directory. NAME is also the branch: an existing local branch is
checked out, else it is created at --from REF, by default the repository's
default branch. The window opens in the repository's session, named and
tagged as `swarmforge tmux open` would, and runs `swarmforge launch HARNESS`
with --harness, staying open once that exits; without, a shell.

Anywhere under a project's root, <root>/NAME is a workspace instead, and
the project's session holds its window. Each repo it lacks gets a worktree
there on branch NAME, as above but with no upstream and by default at
origin/<default>. REF must be a commit in every repo before anything is
made, and if any repo fails, the worktrees and branches this run added are
removed. While any container docker has mounts the workspace or anything
in it, or while docker cannot say whether one does, the workspace gains no
repo, since a running session keeps the repos it started with.

--no-prompt, --plan and an opening message go to that launch. The
message, from -m, --message-file or --message-buffer, is checked and written
to a new private copy before anything is made, and only the copy's path is
passed on; the launch removes the copy once it is over, and FILE is left as
it is; the window's command, respawned later, starts the harness without
the message.
--message-buffer reads tmux buffer swarmforge-message-<token> and deletes it
as soon as it is read; once read, it is gone even if `new` then refuses.

--here takes over the tmux window this runs in, from TMUX_PANE, instead of
opening one, and needs --harness. A window tagged for a worktree, of any
repository, is refused untouched; any other is kept open once its command
exits, before anything can be made, so a later refusal stays readable. Once
the worktree is there, the window moves into the repository's session, named
and tagged as above, and this process is replaced by the launch, run in the
worktree.

For a worktree that already has a window, it switches to that window and
starts nothing, noting a message it did not deliver; with --here it fails,
moving and renaming no window. One without a window on branch NAME gets
one, as a new worktree would; on another branch or a detached HEAD, it is
refused. A workspace without a window gets one whatever its branches.
With --harness, a path without a window is refused while an anvil
container `swarmforge launch` names for it by default is there, or while
docker cannot say whether one is. A window this opened whose launch cannot
be started is closed again, and the directory kept.
"""

NEW_USAGE = ("%(prog)s NAME [--harness HARNESS [--no-prompt] [--plan] "
             "[-m TEXT | --message-file FILE | --message-buffer BUFFER]] "
             "[--from REF] [-d | --here]")

MESSAGE_BUFFER = re.compile(r"swarmforge-message-[A-Za-z0-9_-]{1,64}")

CLOSE_TIMEOUT = 60

POLL_INTERVAL = 0.5

CLOSE_DESCRIPTION = """\
Close the tmux window of the worktree <root>/NAME, then remove the worktree.

NAME is a linked worktree of the layout holding the current directory, and
not the default branch's; run this from another window than its own. One
with changes or untracked files is refused unless --force, and a locked one
until `git worktree unlock`. Closing its
window hangs up the session running there; the worktree is removed once
that session's anvil container is gone, waited for up to %d seconds, and if
it outlasts them nothing is removed until close is run again once it is
gone. An anvil running for a worktree with no window to close is refused at
once. Only the container's default name is
waited for, not one a `<PREFIX>_CTR` make variable overrides. The branch is
kept.

Anywhere under a project's root, NAME is a workspace, and each repo's
worktree there is checked and removed as above, none before every one is
checked. The containers are every one docker has that mounts the workspace
or anything in it. A worktree git refuses to remove is named once the others
are removed, and close run again finishes. Once no worktree is left, the
workspace's `.git` placeholder goes, then the directory and any parent left
empty; one holding anything else is kept.
""" % CLOSE_TIMEOUT


def start_point(value):
    """An argparse `type` for a ref, refusing one git would read as an option."""
    if nonempty(value).startswith("-"):
        raise argparse.ArgumentTypeError("must not start with '-'")
    return value


def message_buffer(value):
    """An argparse `type` for a tmux buffer name MESSAGE_BUFFER matches."""
    if not MESSAGE_BUFFER.fullmatch(value):
        raise argparse.ArgumentTypeError(
            "must be swarmforge-message- and 1 to 64 of A-Z, a-z, 0-9, _ and -")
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
        help="the branch, and the worktree's or workspace's directory under the root"
    ).completer = _unchecked_out_branches
    new.add_argument(
        "--harness", choices=harness.names(),
        help="run `swarmforge launch HARNESS` in the window")
    configure_no_prompt(new)
    configure_plan(new)
    configure_opening_message(new).add_argument(
        "--message-buffer", metavar="BUFFER", type=message_buffer,
        help="Start the harness with tmux buffer BUFFER's text, deleting the buffer")
    new.add_argument(
        "--from", dest="start", metavar="REF", type=start_point,
        help="where a new branch starts, in every repo of a project (default: "
             "the default branch; in a project, origin/<default>)"
    ).completer = _start_points
    placement = new.add_mutually_exclusive_group()
    placement.add_argument(
        "-d", "--detach", action="store_true",
        help="open the window without switching to it, and print it")
    placement.add_argument(
        "--here", action="store_true",
        help="take over the tmux window this runs in instead of opening one")
    close = actions.add_parser(
        "close", help=CLOSE_DESCRIPTION.splitlines()[0],
        description=CLOSE_DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    close.add_argument(
        "name", metavar="NAME", type=nonempty,
        help="the worktree's or workspace's directory under the root"
    ).completer = _closable_worktrees
    close.add_argument(
        "--force", action="store_true",
        help="remove the worktrees even with changes or untracked files")


def clone_layout(path):
    """The Repository holding `path`, refused unless `clone` or `init` built it.

    It is built that way where `swarmforge.workspace.resolve` gives a clone
    root or a clone worktree. The layout's `plan/` repository is refused as
    well: worktrees go beside it, at the root.
    """
    repository = worktrees.find_repository(path)
    if resolve_workspace(path, os.environ).kind in (Kind.CLONE_ROOT, Kind.CLONE_WORKTREE):
        return repository
    outer = resolve_workspace(os.path.dirname(repository.root), os.environ)
    if outer.kind is Kind.CLONE_ROOT and \
            outer.repository == os.path.realpath(repository.root):
        raise worktrees.LayoutError(
            "%s is the layout's own repository, not a worktree; run this "
            "from the layout root or one of its worktrees" % repository.root)
    raise worktrees.LayoutError(
        "%s is not a layout built by `swarmforge clone` or `init`, so it "
        "has no place for worktrees beside it; clone it with "
        "`swarmforge clone`" % repository.root)


def _placeable(name):
    """Whether `new` can place `name`, as far as the name alone says."""
    return worktrees.usable_worktree_name(name) and not worktrees.in_plan_slot(name)


def _completion_source():
    """(root, repos, git dirs) a completer reads for the current directory.

    In the project `held_project` finds, they are its root, its repos and
    each `<root>/<repo>.git`; elsewhere, `clone_layout`'s root, no repos and
    its git dir. Git never runs in the current directory, where a `.git`
    may be an agent's.
    """
    held = held_project(os.getcwd())
    if held:
        root, repos = held
        return root, repos, [worktrees.project_git_dir(root, repo) for repo in repos]
    repository = clone_layout(os.getcwd())
    return repository.root, (), [repository.git_dir]


def _unchecked_out_branches(parsed):
    """A completer of the NAMEs `new` can place, sorted.

    They are the project's workspaces lacking a repo, and the local branches
    of any git dir `_completion_source` gives that no worktree of any of them
    has checked out and that name nothing under the root.
    """
    root, repos, git_dirs = _completion_source()
    lacking = {workspace for workspace, present in
               worktrees.project_workspace_repos(root, repos).items() if len(present) < len(repos)}
    taken, branches = set(), set()
    for git_dir in git_dirs:
        taken.update(entry.branch for entry in worktrees.list_worktrees(git_dir))
        branches.update(worktrees.ref_names(git_dir, "refname:lstrip=2", "refs/heads"))
    free = {branch for branch in branches - taken
            if not os.path.lexists(os.path.join(root, branch))}
    return sorted(name for name in lacking | free if _placeable(name))


def _start_points(parsed):
    """A completer of the local branches, remote-tracking branches and tags every git dir `_completion_source` gives has, in the first one's order."""
    found = [worktrees.ref_names(git_dir, "refname:short", "refs/heads", "refs/remotes",
                                 "refs/tags") for git_dir in _completion_source()[2]]
    everywhere = set(found[0]).intersection(*found[1:])
    return [ref for ref in found[0] if ref in everywhere]


def _is_default_worktree(default, name, registered):
    """Whether worktree `name`, registered as `registered`, is default branch `default`'s."""
    return default in (registered.branch, name)


def _closable_worktrees(parsed):
    """A completer of the NAMEs `close` takes: usably named linked worktrees, but the default branch's; in a project, its workspaces."""
    held = held_project(os.getcwd())
    if held:
        return [name for name in worktrees.project_workspaces(*held)
                if worktrees.usable_worktree_name(name)]
    repository = clone_layout(os.getcwd())
    default = worktrees.local_default_branch(repository.git_dir)
    root = os.path.realpath(repository.root)
    named = [(os.path.relpath(os.path.realpath(entry.path), root), entry)
             for entry in repository.worktrees[1:]]
    return [name for name, entry in named
            if worktrees.usable_worktree_name(name)
            and not _is_default_worktree(default, name, entry)]


def check_out(git_dir, name, path, start):
    """Check out the local branch `name` at `path`, else create it at `start` or the default branch."""
    if worktrees.has_branch(git_dir, name):
        worktrees.add_worktree(git_dir, name, path)
    else:
        worktrees.add_worktree(
            git_dir, name, path,
            start=start or worktrees.local_default_branch(git_dir))


Place = collections.namedtuple(
    "Place", "repository path registered naming tagged check make plan")


def _place(cwd, root, repository, path, registered, check, make, plan):
    """The Place of `path` under `root`, its session found as `tmux.find_repo_session` finds it.

    `naming` is the session naming for `cwd`'s org, and `tagged` the window
    ids by path tag of the session it names for `root`. `check(windowed)`
    refuses before anything is made, told whether `path` has a tagged window.
    """
    naming = session_naming(orgs.resolve(cwd, os.environ))
    _, tagged = tmux.find_repo_session(root, default=naming.get("default"))
    return Place(repository, path, registered, naming, tagged, check, make, plan)


def mounting(docker, path):
    """The containers docker has, in any state, with a mount whose source is real path `path` or below it.

    An empty source, as a tmpfs mount has, is none. A docker that cannot say
    is a DockerError.
    """
    return {name for name, sources in docker.mount_sources().items()
            if any(gitguard.is_at_or_below(os.path.realpath(source), path)
                   for source in sources if source)}


def check_no_session(found, windowed):
    """Refuse to add WorkspacePlace `found`'s lacking repos to its workspace while any container is `mounting` it.

    A session's guard is fixed at its launch, so a repo added under it would
    have a writable, unguarded `.git` pointer.
    """
    if not (found.present and found.lacking):
        return
    running = mounting(DockerCLI(), found.path)
    if running:
        raise session_in_the_way("container", running, "mounts %s, whose session keeps "
                                 "the repos it started with, so %s was not added"
                                 % (found.path, ", ".join(found.lacking)))


def repo_place(cwd, name):
    """Worktree `name`'s Place in the layout holding `cwd`.

    `path` and `registered` are `worktrees.worktree_place`'s, once
    `clone_layout` and `worktrees.check_worktree_name` accept the layout
    and `name`. `check` is `check_on_branch`, `make(start)` runs
    `check_out` there unless it is registered, and `plan()` is
    `tmux.plan_windows`'s.
    """
    repository = clone_layout(cwd)
    worktrees.check_worktree_name(repository.git_dir, name)
    path, registered = worktrees.worktree_place(repository, name)

    def make(start):
        if not registered:
            check_out(repository.git_dir, name, path, start)

    return _place(cwd, repository.root, repository, path, registered,
                  functools.partial(check_on_branch, path, registered, name), make,
                  functools.partial(tmux.plan_windows, repository.root))


def held_project(cwd):
    """(real root, repos) of the project `find_project` finds holding `cwd`, or None."""
    held = find_project(cwd, os.environ)
    if not held:
        return None
    owner, project, root = held
    return root, owner.projects[project].repos


def find_place(name):
    """The Place `new` makes for `name` from the current directory.

    Under the root of the project `held_project` gives, it is workspace
    `name` of that project, with no `repository`: `path` is
    `worktrees.project_workspace_place`'s, `registered` that WorkspacePlace
    once it holds a worktree, `check` is `check_no_session`, `make(start)`
    is `worktrees.build_project_workspace`, and `plan()` is
    `tmux.plan_project_windows`'s. Elsewhere it is `repo_place`'s.
    """
    cwd = os.getcwd()
    held = held_project(cwd)
    if not held:
        return repo_place(cwd, name)
    root, repos = held
    found = worktrees.project_workspace_place(root, repos, name)
    return _place(cwd, root, None, found.path, found if found.present else None,
                  functools.partial(check_no_session, found),
                  functools.partial(worktrees.build_project_workspace, root, repos, name),
                  functools.partial(tmux.plan_project_windows, root, repos))


def launch_command(options, message):
    """The window's `swarmforge launch` argv and environment, as `tmux.check_command` accepts them.

    The opening message is named only by its private copy's path, as
    `--message-copy`, so the command still starts a session once the
    launch has removed the copy. tmux starts the command in its server's
    environment, so the environment points it at this process's temp dir,
    where that copy is.
    """
    argv = [entry_point(options.checkout), "launch", options.harness]
    env = None
    if options.no_prompt:
        argv.append("--no-prompt")
    if options.plan:
        argv.append("--plan")
    if message:
        argv += ["--message-copy", message]
        env = user_temp_dir_env()
    try:
        tmux.check_command(argv, env)
    except ValueError as exc:
        raise command.CommandError(str(exc)) from None
    return argv, env


def message_copy(options):
    """A new private copy of the opening message, from --message-buffer, -m or --message-file; None for none."""
    if options.message_buffer is None:
        return new_opening_message_copy(options)
    return new_opening_message_copy(options, tmux.take_buffer(options.message_buffer))


def this_window():
    """The id of the untagged window this runs in, from TMUX_PANE, once it is set to stay open after its command exits.

    A window tagged for any worktree, of any repository, is refused untouched.
    """
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        raise tmux.TmuxError("--here takes over the tmux window it runs in, "
                             "but TMUX_PANE is not set")
    window_id, tag = tmux.pane_window(pane)
    if tag:
        raise worktrees.LayoutError(
            "this window is %s's own; run --here from a new window" % tag)
    tmux.remain_on_exit(window_id)
    return window_id


def exec_launch(path, argv):
    """Replace this process with `argv` run in `path`; returns only by raising.

    `argv` keeps this process's environment, so it finds a private copy
    in the temp dir the copy was written to.
    """
    os.chdir(path)
    # launch takes $PWD as the project, as tmux sets it in a window it opens.
    os.environ["PWD"] = path
    try:
        os.execvp(argv[0], argv)
    except OSError as exc:
        raise command.CommandError(command.not_runnable(argv[:1], exc))


def check_on_branch(path, registered, name, windowed):
    """Refuse the Worktree `registered` at `path` unless it is None, `windowed` holds, or it is on branch `name`."""
    if registered and not windowed and registered.branch != name:
        on = ("branch " + registered.branch if registered.branch
              else "a detached HEAD")
        raise worktrees.LayoutError(
            "%s is on %s, not branch %s, so no window was opened for it"
            % (path, on, name))


def launch_in(window_id, window, argv, env):
    """Run `argv` in the window `window_id` just opened, kept open once it exits.

    If it cannot be started, that window, which holds only the shell tmux
    opened it with, is closed again; the error says whether that worked.
    """
    try:
        tmux.remain_on_exit(window_id)
        tmux.respawn_window(window_id, window, argv, env)
    except tmux.TmuxError as exc:
        try:
            tmux.kill_window(window_id)
            closed = "was closed"
        except tmux.TmuxError as kill_exc:
            closed = "could not be closed (%s)" % kill_exc
        raise tmux.TmuxError(
            "%s; the window opened for %s %s, and the directory kept"
            % (exc, window.directory, closed), exc.returncode) from None


def new_action(options):
    """Make or extend `find_place`'s NAME and open its window, or switch to the window it has.

    Checks that can refuse come first, after only --here's `this_window`. No
    window is adopted for the worktree: one tagged for it is switched to,
    else one is opened for it, as for a worktree added here. With --here,
    this window is moved and tagged in place of a new one, and the launch
    replaces this process.
    The message's private copy passes to the launch once that starts; until
    then it is discarded on any exit.
    """
    if not options.harness and (
            options.here or options.no_prompt or options.plan
            or options.message or options.message_file
            or options.message_buffer):
        print("swarmforge worktree new: error: --here, --no-prompt, --plan, "
              "-m, --message-file and --message-buffer need --harness",
              file=sys.stderr)
        return 2
    here = this_window() if options.here else None
    message = message_copy(options)
    try:
        place = find_place(options.name)
        path, registered, tagged = place.path, place.registered, place.tagged
        argv, env = (launch_command(options, message) if options.harness
                     else (None, None))
        if not registered and path in tagged:
            raise worktrees.LayoutError(
                "a tmux window is still open for %s; close it first" % path)
        if here and path in tagged:
            raise worktrees.LayoutError(
                "%s already has a window, so nothing was launched here" % path)
        place.check(path in tagged)
        running = anvils(DockerCLI(), path) if argv and path not in tagged else ()
        if running:
            raise without_window("anvil container", running, path, ", so none was opened")
        place.make(options.start)
        windows = place.plan()
        window = tmux.planned_window(windows, path)
        session, opened, tag_session = tmux.repo_session(
            [other for other in windows if other != window], **place.naming)
        if here:
            tmux.move_window(here, session.id, window)
            tag_session()
            exec_launch(path, argv)
        window_id = opened.get(window.directory)
        if window_id is None:
            window_id = tmux.open_window(session.id, window)
            if argv:
                launch_in(window_id, window, argv, env)
                message = None
        elif message:
            note("%s already has a window, so the opening message was not "
                 "delivered" % path)
        tag_session()
    finally:
        discard_opening_message_copy(message)
    if options.detach:
        print("%s:%s" % (session.name, window_id))
    else:
        tmux.attach("%s:%s" % (session.id, window_id))
    return 0


def present(docker, containers):
    """The `containers` docker has."""
    return {name for name in containers if docker.container_exists(name)}


def anvils(docker, path):
    """The anvil containers docker has under the name `swarmforge launch` gives one for `path` by default, under any harness."""
    return present(docker, {names.anvil_container_name(each, path)
                            for each in harness.names()})


def removal_hint(containers):
    """How to clear `containers` left behind by a session that no longer runs."""
    return "if it is not running, remove it with `docker rm %s`" % " ".join(sorted(containers))


def session_in_the_way(kind, containers, clause):
    """The CommandError for the `kind` containers `containers`, `clause` saying why they are in the way."""
    return command.CommandError(
        "the %s %s %s; if it is still stopping, run this again once it is gone; "
        "otherwise stop that session first, or %s"
        % (kind, ", ".join(sorted(containers)), clause, removal_hint(containers)))


def without_window(kind, running, path, outcome):
    """`session_in_the_way` for the `kind` containers `running` for `path`, which has no tagged window; `outcome` follows that."""
    return session_in_the_way(kind, running, "is there for %s, which has no "
                              "tagged window%s" % (path, outcome))


def wait_until_gone(docker, containers):
    """The `containers` docker still has after polling up to CLOSE_TIMEOUT seconds; empty once all are gone."""
    deadline = time.monotonic() + CLOSE_TIMEOUT
    left = present(docker, containers)
    while left and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL)
        left = present(docker, left)
    return left


Removal = collections.namedtuple("Removal", "repo git_dir path registered own_git_dir")

Closing = collections.namedtuple("Closing", "place removals kind containers tidy")


def repo_closing(cwd, name):
    """The Closing of worktree `name`: `repo_place`'s, once it is a linked worktree other than the default branch's.

    Its one Removal has no `repo` and no `own_git_dir`, its containers are
    those `anvils` finds, and nothing is left to tidy.
    """
    place = repo_place(cwd, name)
    path, registered = place.path, place.registered
    if registered is None:
        raise worktrees.LayoutError("%s is not a worktree of %s"
                                    % (path, place.repository.root))
    default = worktrees.local_default_branch(place.repository.git_dir)
    if _is_default_worktree(default, name, registered):
        raise worktrees.LayoutError(
            "%s is the default branch %s's worktree, which stays checked out"
            % (path, default))
    return Closing(place, [Removal(None, place.repository.git_dir, path, registered, None)],
                   "anvil container", lambda docker: anvils(docker, path), lambda: None)


def workspace_closing(cwd, held, name):
    """The Closing of workspace `name` of the project `held`, as `held_project` gives it.

    Each repo `worktrees.project_workspace_worktrees` finds is a Removal,
    with the worktree git dir it gives as `own_git_dir`. Its containers are
    those `mounting` the workspace, and once they are removed
    `worktrees.tidy_workspace` runs, noting a workspace it keeps.
    """
    root, repos = held
    path, registered = worktrees.project_workspace_worktrees(root, repos, name)

    def tidy():
        if not worktrees.tidy_workspace(root, path):
            note("%s was kept: it holds more than an empty `.git` placeholder, "
                 "or that could not be removed" % path)

    return Closing(_place(cwd, root, None, path, None, None, None, None),
                   [Removal(repo, worktrees.project_git_dir(root, repo), os.path.join(path, repo),
                            entry, own) for repo, entry, own in registered],
                   "container", lambda docker: mounting(docker, path), tidy)


def close_action(options):
    """Close NAME's window, wait for its session's containers to go, and remove its worktrees.

    NAME is `workspace_closing`'s in a project, else `repo_closing`'s. The
    checks here, every worktree's lock and changes and docker answering
    included, refuse before the window is closed; git's own refusals of
    `worktree remove` come after it, leave the other worktrees to be removed,
    and then fail naming what was left. The branches are kept.
    """
    cwd = os.getcwd()
    held = held_project(cwd)
    closing = workspace_closing(cwd, held, options.name) if held \
        else repo_closing(cwd, options.name)
    path = closing.place.path
    for removal in closing.removals:
        if removal.registered.locked:
            raise worktrees.LayoutError(
                "%s is locked; unlock it with `git %sworktree unlock %s` first"
                % (removal.path, "-C %s " % shlex.quote(removal.git_dir) if removal.repo
                   else "", shlex.quote(removal.path)))
    window_id = closing.place.tagged.get(path)
    pane = os.environ.get("TMUX_PANE")
    if window_id and pane and tmux.pane_window(pane)[0] == window_id:
        raise worktrees.LayoutError(
            "this runs in %s's own window, which closing would end; run "
            "close from another window" % path)
    for removal in closing.removals:
        # A workspace repo gone when checked has no verified git dir to read it through.
        unverified = removal.repo and not removal.own_git_dir
        if not (options.force or unverified) and \
                worktrees.has_changes(removal.path, removal.own_git_dir):
            raise worktrees.LayoutError(
                "%s has changes or untracked files; commit or remove them, or "
                "pass --force" % removal.path)
    docker = DockerCLI()
    running = closing.containers(docker)
    if running and not window_id:
        raise without_window(closing.kind, running, path, " to close")
    if window_id:
        tmux.kill_window(window_id)
    left = wait_until_gone(docker, running)
    if left:
        raise command.CommandError(
            "the %s %s is still there after %d seconds, so %s "
            "was not removed; run close again once it is gone, or %s"
            % (closing.kind, ", ".join(sorted(left)), CLOSE_TIMEOUT, path, removal_hint(left)))
    failed = []
    for removal in closing.removals:
        try:
            worktrees.remove_worktree(removal.git_dir, removal.path, force=options.force)
        except worktrees.GitError as exc:
            reason = "%s: %s" % (removal.repo or removal.path, exc)
            try:
                unregistered = os.path.lexists(removal.path) and \
                    not worktrees.is_registered(removal.git_dir, removal.path)
            except worktrees.GitError:
                unregistered = False
            if unregistered:
                reason += "; git no longer has it registered, so remove %s by hand" % removal.path
            failed.append(reason)
    if failed:
        raise worktrees.GitError("could not remove %s; run close again once that is fixed"
                                 % "; ".join(failed))
    closing.tidy()
    return 0


ACTIONS = {
    "new": new_action,
    "close": close_action,
}


def run(options):
    return ACTIONS[options.worktree_action](options)
