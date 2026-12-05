"""Open a repository as one tmux session, with a window per worktree.

The session belongs to the repository's root (`worktrees.find_repository`),
so any path inside the repository opens the same session; a new one is named
for the root.
Its windows are:

    Repo        the root
    <default>   the default branch's worktree, when that is not Repo
    ...         every other worktree, in the order git lists them

A worktree's window is named for its path under the root, title-cased, so
`feature/tmux-tui` opens as `Feature Tmux Tui`; a name already taken gets a
number. Worktrees whose directory is gone are skipped.

Sessions and windows are known by tags, tmux user options: a session's
`@swarmforge-root` is its repository root and a window's `@swarmforge-path`
its worktree, so renaming either, or renumbering colliding names, loses
nothing. An untagged session from an older run is matched by name instead,
and so are its untagged windows; each is tagged once adopted. In a tagged
session an untagged window is the user's own, and never taken for a worktree.
A session the caller opens for an org also gets `@swarmforge-org`, its name.

Opening is idempotent: it only adds windows for worktrees with none open, and
never types into a window; each starts in its worktree.
"""

import collections
import os
import re

from swarmforge import command, worktrees

REPO_WINDOW = "Repo"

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


def tmux(*args, capture=False, quiet=False):
    """Run tmux through `command.run`."""
    return command.run(["tmux"] + list(args), TmuxError,
                       capture=capture, quiet=quiet)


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


def plan_windows(path):
    """The windows for `path`'s repository, Repo first."""
    repository = worktrees.find_repository(path)
    main, linked = repository.worktrees[0], repository.worktrees[1:]
    linked = _default_first(
        [entry for entry in linked if os.path.isdir(entry.path)], main.branch,
        worktrees.default_branch_candidates(repository.git_dir))
    root = repository.root
    windows = [Window(REPO_WINDOW, root)]
    taken = {REPO_WINDOW}
    for entry in linked:
        base = name = window_name(root, entry.path)
        number = 1
        while name in taken:
            number += 1
            name = "%s %d" % (base, number)
        taken.add(name)
        windows.append(Window(name, entry.path))
    return windows


def _rows(*args, fields, quiet=False):
    """The lines of a tmux command printing `fields`, each split into a tuple.

    Fields are tab-separated. tmux escapes the tabs in names and ids hold
    none, so only the last field can hold a tab, and it keeps it. A tag
    never holds a line break (see `_check_taggable`). `-u` stops tmux
    printing `_` for non-ASCII and control characters to a client whose
    locale it does not take for UTF-8.
    """
    listing = tmux("-u", *args, "-F", "\t".join(fields), capture=True,
                   quiet=quiet)
    return [tuple(line.split("\t", len(fields) - 1))
            for line in listing.split("\n") if line]


def _new(command_name, *args, fields):
    """Create a detached session or window, returning the ids in `fields`."""
    return _rows(command_name, "-d", "-P", *args, fields=fields)[0]


def _tag(option, target, value):
    """Set the tag `option` on the session, or for PATH_OPTION the window, `target`.

    Without -F, tmux stores `value` as given, `#` and all.
    """
    scope = ("-w",) if option == PATH_OPTION else ()
    tmux("set-option", *scope, "-t", target, option, value)


def _check_taggable(windows):
    """Refuse a directory a tag cannot hold.

    tmux lists one tag per line, and a captured `\r` reads as a line end too.
    """
    for window in windows:
        if "\n" in window.directory or "\r" in window.directory:
            raise TmuxError("cannot open %r in tmux: its path holds a line break"
                            % window.directory)


def find_session(root, name, fallback=None):
    """The Session tagged for `root` and True, or failing that (None, False).

    In between, an untagged session left by an older run comes back with
    False, still untagged: one named `name`, else one named `fallback`.
    Adopting either wins over refusing: only when neither is there is a
    session named `name` tagged for another root a TmuxError, as tmux would
    refuse a second session of that name.
    """
    try:
        sessions = _rows("list-sessions", quiet=True, fields=(
            "#{session_id}", "#{session_name}", "#{%s}" % ROOT_OPTION))
    except TmuxError:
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
                        "another name" % (name, tag))
    return None, False


def _open_windows(session_id, windows, adopting):
    """Open each of `windows` the session lacks, tagging each new one.

    When `adopting`, an untagged window named as planned is taken and tagged
    instead of opening another.
    """
    listing = _rows("list-windows", "-t", session_id, fields=(
        "#{window_id}", "#{window_name}", "#{%s}" % PATH_OPTION))
    tagged = {tag for _, _, tag in listing if tag}
    untagged = {name: window_id for window_id, name, tag in listing
                if adopting and not tag}
    for window in windows:
        if window.directory in tagged:
            continue
        window_id = untagged.pop(window.name, None)
        if window_id is None:
            window_id, = _new(
                "new-window", "-t", session_id + ":", "-n", window.name,
                "-c", _literal(window.directory), fields=("#{window_id}",))
        _tag(PATH_OPTION, window_id, window.directory)


def open_session(path, name=None, org=None, default=None):
    """Create or top up the session for `path`'s repository, returning it.

    The session is named `name`, else `default`, else for the root's
    directory. Unless `name` is given, an untagged session named for the
    root's directory, as older runs named every session, is adopted too.
    With `org`, the session is tagged with it, even one found or adopted.

    The session found by `find_session` keeps the name it has, and a new one
    has the name tmux stored, which escapes backslashes and control
    characters; either may not be `name`. A new session starts on its Repo
    window; windows added to an existing one do not take focus.

    An adopted session is tagged after its windows, so a run cut short is
    adopted again, and resumed, by the next.
    """
    windows = plan_windows(path)
    _check_taggable(windows)
    root = windows[0].directory
    fallback = None if name else session_name(root)
    name = session_name(root, name or default)
    session, tagged = find_session(root, name, fallback)
    adopting = session is not None and not tagged
    if session is None:
        session_id, window_id, stored = _new(
            "new-session", "-s", _literal(name), "-n", REPO_WINDOW,
            "-c", _literal(root),
            fields=("#{session_id}", "#{window_id}", "#{session_name}"))
        session = Session(session_id, stored)
        _tag(PATH_OPTION, window_id, root)
    _open_windows(session.id, windows, adopting)
    if org:
        _tag(ORG_OPTION, session.id, org)
    if not tagged:
        _tag(ROOT_OPTION, session.id, root)
    return session


def attach(session_id):
    """Put this terminal on the session `session_id`.

    Inside tmux that is switching the client; outside, this process is replaced
    by `tmux attach-session`, so it does not return.
    """
    if os.environ.get("TMUX"):
        tmux("switch-client", "-t", session_id)
        return
    argv = ["tmux", "attach-session", "-t", session_id]
    try:
        os.execvp(argv[0], argv)
    except OSError as exc:
        raise TmuxError(command.not_runnable(argv, exc))
