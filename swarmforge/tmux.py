"""Open a repository or a project as one tmux session, with a window per worktree or workspace.

The session belongs to the repository's root (`worktrees.find_repository`),
so any path inside the repository opens the same session; a new one is named
for the root.
Its windows are:

    Repo        the root
    <default>   the default branch's worktree, when that is not Repo
    ...         every other worktree, in the order git lists them

A project's session belongs to its layout root instead, and its windows are:

    Project     the root
    ...         every workspace (`worktrees.project_workspaces`), sorted

A worktree's or workspace's window is named for its path under the root,
title-cased, so `feature/tmux-tui` opens as `Feature Tmux Tui`; a name
already taken gets a number. Those whose directory is gone are skipped.

Sessions and windows are known by tags, tmux user options: a session's
`@swarmforge-root` is its root and a window's `@swarmforge-path`
its directory, so renaming either, or renumbering colliding names, loses
nothing. An untagged session from an older run is matched by name instead,
and so are its untagged windows; each is tagged once adopted. In a tagged
session an untagged window is the user's own, and never taken for a worktree.
A session the caller opens for an org also gets `@swarmforge-org`, its name.

Opening is idempotent: it only adds windows for worktrees with none open, and
never types into a window; each starts in its worktree.
"""

import collections
import operator
import os
import re

from swarmforge import command, gitguard, worktrees

REPO_WINDOW = "Repo"
PROJECT_WINDOW = "Project"

ROOT_OPTION = "@swarmforge-root"
PATH_OPTION = "@swarmforge-path"
ORG_OPTION = "@swarmforge-org"

# For a worktree whose path holds no letters or digits.
FALLBACK_WINDOW = "Worktree"

# tmux rewrites these to `_` in a session name, so a target spelled with them misses.
_SESSION_RESERVED = re.compile(r"[.:]")

_WORD = re.compile(r"[^\W_]+")

Window = collections.namedtuple("Window", "name directory")

# `id` is tmux's `$N`, which keeps naming the session when its name changes.
Session = collections.namedtuple("Session", "id name")


class TmuxError(command.CommandError):
    """A tmux command failed; see `command.CommandError`."""


def tmux(*args, capture=False, quiet=False, **options):
    """Run tmux through `command.run`, which takes `options` too."""
    return command.run(["tmux"] + list(args), TmuxError,
                       capture=capture, quiet=quiet, **options)


def _literal(value):
    """`value` escaped for a tmux option that expands formats, as `-s` and `-c` do."""
    return value.replace("#", "##")


def window_name(root, path):
    """The worktree at `path` named from its place under `root`.

    A worktree outside `root` is named for its basename alone.
    """
    relative = os.path.relpath(path, root)
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        relative = os.path.basename(path)
    words = _WORD.findall(relative)
    return " ".join(word[:1].upper() + word[1:].lower()
                    for word in words) or FALLBACK_WINDOW


def session_name(root, name=None):
    """`name`, or the root's directory name, spelled the way tmux stores it."""
    return _SESSION_RESERVED.sub("_", name or os.path.basename(root))


def _default_first(entries, root_branch, candidates):
    """`entries` with the default branch's worktree moved to the front.

    Candidates are tried in order, stopping at `root_branch`, the main
    worktree's own branch, so a stale `master` beside a root on `main` stays
    where git listed it.
    """
    branches = [entry.branch for entry in entries]
    for candidate in candidates:
        if candidate in branches:
            index = branches.index(candidate)
            return [entries[index]] + entries[:index] + entries[index + 1:]
        if candidate == root_branch:
            break
    return entries


def _present(entries, directory=os.fspath):
    """The `entries` whose directory, as `directory` gives it, exists; a planner skips the rest."""
    return [entry for entry in entries if os.path.isdir(directory(entry))]


def _named_windows(first, root, paths):
    """Window `first` at `root`, then one per path in `paths`, named by `window_name` and numbered once taken."""
    windows = [Window(first, root)]
    taken = {first}
    for path in paths:
        base = name = window_name(root, path)
        number = 1
        while name in taken:
            number += 1
            name = "%s %d" % (base, number)
        taken.add(name)
        windows.append(Window(name, path))
    return windows


def plan_windows(path):
    """The windows for `path`'s repository, Repo first."""
    repository = worktrees.find_repository(path)
    main, linked = repository.worktrees[0], repository.worktrees[1:]
    linked = _default_first(_present(linked, operator.attrgetter("path")), main.branch,
                            worktrees.default_branch_candidates(repository.git_dir))
    return _named_windows(REPO_WINDOW, repository.root,
                          [entry.path for entry in linked])


def plan_project_windows(root, repos):
    """The windows for the project at `root` of `repos`, Project first, at its real path.

    Only a workspace strictly below the root gets a window.
    """
    if not os.path.isdir(root):
        raise worktrees.LayoutError("%s is not a directory" % root)
    root = os.path.realpath(root)
    paths = [os.path.join(root, workspace)
             for workspace in worktrees.project_workspaces(root, repos)]
    return _named_windows(PROJECT_WINDOW, root, _present(
        [path for path in paths if gitguard.is_inside(path, root)]))


def _rows(*args, fields, quiet=False, argv=()):
    """The lines of a tmux command printing `fields`, each split into a tuple.

    Fields are tab-separated. tmux escapes the tabs in names and ids hold
    none, so only the last field can hold a tab, and it keeps it. A tag
    never holds a line break (see `_check_taggable`). `-u` stops tmux
    printing `_` for non-ASCII and control characters to a client whose
    locale it does not take for UTF-8. `argv`, if any, follows `--`.
    """
    trailing = ("--", *argv) if argv else ()
    listing = tmux("-u", *args, "-F", "\t".join(fields), *trailing,
                   capture=True, quiet=quiet)
    return [tuple(line.split("\t", len(fields) - 1))
            for line in listing.split("\n") if line]


def _new(command_name, *args, fields, argv=()):
    """Create a detached session or window, returning the ids in `fields`."""
    return _rows(command_name, "-d", "-P", *args, fields=fields, argv=argv)[0]


def _check_words(words, error=TmuxError):
    """Refuse, as `error` naming it, any of `words` that ends in `;`.

    tmux splits its argv into separate commands at any word ending in `;`,
    even after `--`. Such a word is refused rather than escaped, as tmux's
    escape rules differ between versions.
    """
    for word in words:
        if word.endswith(";"):
            raise error("a tmux word may not end in ';': %r" % word)


def _tag(option, target, value):
    """Set the tag `option` on the session, or for PATH_OPTION the window, `target`.

    Without -F, tmux stores `value` as given, `#` and all.
    """
    _check_words([value])
    scope = ("-w",) if option == PATH_OPTION else ()
    tmux("set-option", *scope, "-t", target, option, value)


def _check_openable(windows):
    """Refuse a window `_check_taggable` refuses, or whose name or directory `_check_words` does."""
    _check_taggable(windows)
    _check_words(word for window in windows
                 for word in (window.name, window.directory))


def _check_taggable(windows):
    """Refuse a directory a tag cannot hold.

    tmux lists one tag per line, and a captured `\r` reads as a line end too.
    """
    for window in windows:
        if "\n" in window.directory or "\r" in window.directory:
            raise TmuxError("cannot open %r in tmux: its path holds a line break"
                            % window.directory)


def find_session(root, name, fallback=None, need_tmux=False):
    """The Session tagged for `root` and True, or failing that (None, False).

    In between, an untagged session left by an older run comes back with
    False, still untagged: one named `name`, else one named `fallback`.
    Adopting either wins over refusing: only when neither is there is a
    session named `name` tagged for another root a TmuxError, as tmux would
    refuse a second session of that name. With `need_tmux`, a tmux that
    cannot be run is a TmuxError too, rather than no server.
    """
    try:
        sessions = _rows("list-sessions", quiet=True, fields=(
            "#{session_id}", "#{session_name}", "#{%s}" % ROOT_OPTION))
    except TmuxError as exc:
        if need_tmux and exc.returncode is None:
            raise
        # Usually no server is running; creating the session reports the rest.
        return None, False
    for session_id, session, tag in sessions:
        if tag == root:
            return Session(session_id, session), True
    by_name = {session: (session_id, tag) for session_id, session, tag in sessions}
    for candidate in (name, fallback):
        session_id, tag = by_name.get(candidate, (None, ""))
        if session_id and not tag:
            return Session(session_id, candidate), False
    tag = by_name.get(name, (None, ""))[1]
    if tag:
        raise TmuxError("tmux session %r is open for %s; give this one "
                        "another name with `swarmforge tmux open --name NAME`"
                        % (name, tag))
    return None, False


def _tagged_windows(session_id, adopting):
    """The session's window ids by the path each is tagged with.

    First, for each of the Windows `adopting` with none tagged for its
    path, the untagged window of its name is tagged.
    """
    listing = _rows("list-windows", "-t", session_id, fields=(
        "#{window_id}", "#{window_name}", "#{%s}" % PATH_OPTION))
    tagged = {tag: window_id for window_id, _, tag in listing if tag}
    untagged = {name: window_id for window_id, name, tag in listing if not tag}
    for window in adopting:
        if window.directory in tagged:
            continue
        window_id = untagged.pop(window.name, None)
        if window_id is not None:
            _tag(PATH_OPTION, window_id, window.directory)
            tagged[window.directory] = window_id
    return tagged


def _session_names(root, name, default):
    """The name `repo_session` finds or creates the session by, and its fallback."""
    fallback = None if name else session_name(root)
    return session_name(root, name or default), fallback


def find_repo_session(root, name=None, default=None):
    """The Session `repo_session` would find for `root`, or None, and its window ids by path tag.

    It creates and tags nothing. A session of that name tagged for another
    root, or a tmux that cannot be run, is a TmuxError.
    """
    session = find_session(root, *_session_names(root, name, default),
                           need_tmux=True)[0]
    return session, _tagged_windows(session.id, ()) if session else {}


def repo_session(windows, name=None, org=None, default=None):
    """The session for the root `windows` plans, its windows, and a function that tags it.

    `windows` is `plan_windows`'s or `plan_project_windows`'s list, its
    first window the root. The session is found or created,
    named `name`, else `default`, else for the root's directory. Unless
    `name` is given, an untagged session named for the root's directory, as
    older runs named every session, is adopted too. An untagged session
    found either way has its untagged windows named as planned adopted. No
    window but a new session's first is opened. Its windows come back as ids
    by the path each is tagged with.

    The function tags the session with its root, unless it was found by
    that tag, and with `org`, if given. Call it once the windows the caller
    opens are tagged: a session left untagged by a run cut short is adopted
    again, and resumed, by the next.

    The name a new session is given, and the root and `org` the function
    would tag, are checked by `_check_words` before anything is created.

    The session found by `find_session` keeps the name it has, and a new one
    has the name tmux stored, which escapes backslashes and control
    characters; either may not be `name`. A new session starts on its first
    window.
    """
    _check_taggable(windows)
    first, root = windows[0]
    name, fallback = _session_names(root, name, default)
    session, tagged = find_session(root, name, fallback)
    tagging = [org] if org else []
    if not tagged:
        tagging.append(root)
    _check_words(tagging)
    if session is None:
        _check_words([name])
        session_id, window_id, stored = _new(
            "new-session", "-s", _literal(name), "-n", first,
            "-c", _literal(root),
            fields=("#{session_id}", "#{window_id}", "#{session_name}"))
        session = Session(session_id, stored)
        _tag(PATH_OPTION, window_id, root)
        opened = {root: window_id}
    else:
        opened = _tagged_windows(session.id, () if tagged else windows)

    def tag_session():
        if org:
            _tag(ORG_OPTION, session.id, org)
        if not tagged:
            _tag(ROOT_OPTION, session.id, root)
    return session, opened, tag_session


def planned_window(windows, path):
    """The Window `windows` plans for the worktree at `path`."""
    target = os.path.realpath(path)
    for window in windows:
        if os.path.realpath(window.directory) == target:
            return window
    raise TmuxError("%s is not a worktree of %s" % (path, windows[0].directory))


def _assignments(env):
    """`env`'s entries as the `NAME=VALUE` words tmux's `-e` takes."""
    return ["%s=%s" % item for item in (env or {}).items()]


def check_command(argv, env=None):
    """Refuse a window command tmux would not run as the words given.

    It must be a sequence of two or more words, as tmux runs a one-word
    command through `$SHELL -c`, and `_check_words` must accept each of
    them and each `env` entry as `NAME=VALUE`; else it is a ValueError.
    """
    if isinstance(argv, str) or len(argv) < 2:
        raise ValueError("a window command needs two or more words, not %r"
                         % (argv,))
    _check_words([*argv, *_assignments(env)], ValueError)


def open_window(session_id, window, argv=None):
    """Open `window` detached at the session's next free index, tagged; return its id.

    It starts in its directory running `argv`, passed after `--` and checked
    by `check_command`, or without one tmux's default shell.
    """
    if argv is not None:
        check_command(argv)
    _check_openable([window])
    window_id, = _new(
        "new-window", "-t", session_id + ":", "-n", window.name,
        "-c", _literal(window.directory), fields=("#{window_id}",),
        argv=argv or ())
    _tag(PATH_OPTION, window_id, window.directory)
    return window_id


def remain_on_exit(window_id):
    """Keep window `window_id` open, its last output showing, once its command exits."""
    tmux("set-option", "-w", "-t", window_id, "remain-on-exit", "on")


def respawn_window(window_id, window, argv, env=None):
    """Kill what window `window_id` runs and start `argv` there, in `window`'s directory.

    `argv` goes after `--`, and each name in `env` is set to its value in
    its environment; `check_command` checks both.
    """
    check_command(argv, env)
    _check_words([window.directory])
    tmux("respawn-window", "-k", "-t", window_id,
         "-c", _literal(window.directory),
         *(word for entry in _assignments(env) for word in ("-e", entry)),
         "--", *argv)


def kill_window(window_id):
    """Close window `window_id`; tmux sends SIGHUP to what runs in it."""
    tmux("kill-window", "-t", window_id)


def pane_window(pane_id):
    """The id of the window holding pane `pane_id`, such as `$TMUX_PANE`, and its path tag or ''."""
    window_id, _, tag = tmux(
        "display-message", "-p", "-t", pane_id,
        "#{window_id}\t#{%s}" % PATH_OPTION, capture=True).rstrip("\n").partition("\t")
    return window_id, tag


def take_buffer(name):
    """The bytes of paste buffer `name`, which is deleted once read; a missing one is a TmuxError."""
    _check_words([name])
    data = tmux("show-buffer", "-b", name, capture=True, text=False)
    tmux("delete-buffer", "-b", name)
    return data


def move_window(window_id, session_id, window):
    """Move window `window_id` to the session's next free index, tagged and named as `window`.

    The move leaves the session's current window selected.
    """
    _check_openable([window])
    tmux("move-window", "-d", "-s", window_id, "-t", session_id + ":")
    _tag(PATH_OPTION, window_id, window.directory)
    tmux("rename-window", "-t", window_id, window.name)


def open_session(path, name=None, org=None, default=None):
    """Create or top up the session for `path`'s repository, returning it, as `_open` does."""
    return _open(plan_windows(path), name, org, default)


def open_project(root, repos, name=None, org=None, default=None):
    """Create or top up the session for the project at `root` of `repos`, returning it, as `_open` does."""
    return _open(plan_project_windows(root, repos), name, org, default)


def _open(windows, name, org, default):
    """Create or top up the session for the planned `windows`, returning it.

    The session is found or created by `repo_session`, then given each
    window with none tagged for its directory, then tagged. Windows added to
    an existing session do not take focus. Any window `_check_openable`
    refuses is refused before tmux runs.
    """
    _check_openable(windows)
    session, opened, tag_session = repo_session(windows, name=name, org=org,
                                                default=default)
    for window in windows:
        if window.directory not in opened:
            open_window(session.id, window)
    tag_session()
    return session


def attach(target):
    """Put this terminal on the session `target`, at its window if it names one.

    Inside tmux that is switching the client; outside, this process is replaced
    by `tmux attach-session`, so it does not return.
    """
    if os.environ.get("TMUX"):
        tmux("switch-client", "-t", target)
        return
    argv = ["tmux", "attach-session", "-t", target]
    try:
        os.execvp(argv[0], argv)
    except OSError as exc:
        raise TmuxError(command.not_runnable(argv, exc))
