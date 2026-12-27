"""Open repositories as tmux sessions, with a window per worktree."""

import argparse
import os
import sys

from swarmforge import orgs, tmux, worktrees

from .args import DIRECTORIES, nonempty, org_names, org_repos

OPEN_DESCRIPTION = """\
Open the repository holding PATH as a tmux session, one window per worktree.

A new session is named for the repository's root directory, or
`<org>-<repo>` for a repo an org lists. Running it again finds the session
even if renamed, and only adds windows for worktrees that have none.

With --org, opens each REPO the org lists, or all of them in the file's
order, skipping any that is missing, is not a repository, or fails to
open, then switches to the first. It never clones.
"""

OPEN_USAGE = """\
%(prog)s [PATH] [--name NAME] [-d]
       %(prog)s --org NAME [REPO ...] [-d]"""


def configure(parser):
    actions = parser.add_subparsers(dest="tmux_action", metavar="ACTION",
                                    required=True)
    opener = actions.add_parser(
        "open", help=OPEN_DESCRIPTION.splitlines()[0],
        description=OPEN_DESCRIPTION, usage=OPEN_USAGE,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    opener.add_argument(
        "targets", metavar="PATH | REPO", nargs="*", type=nonempty,
        help="any directory inside the repository, defaulting to the current "
             "one; with --org, repo names").completer = _targets
    naming = opener.add_mutually_exclusive_group()
    naming.add_argument(
        "--name", metavar="NAME", type=nonempty,
        help="name for a new session, instead of the repository root's "
             "directory name")
    naming.add_argument(
        "--org", metavar="NAME", type=nonempty,
        help="open the repos org NAME lists instead of PATH").completer = org_names
    opener.add_argument(
        "-d", "--detach", action="store_true",
        help="set the sessions up without switching, and print their names")


def _targets(parsed):
    """A completer of the org's repo names with --org, else of directories."""
    return org_repos(parsed.org) if parsed.org else DIRECTORIES


def session_naming(resolution):
    """The `org` and `default` keyword arguments naming a repo's session, from `resolution`.

    For an org resolution with a repo, the session is named `<org>-<repo>`
    and tagged with its org; otherwise there are none.
    """
    if resolution is None or resolution.repo is None:
        return {}
    org = resolution.org.name
    return {"org": org, "default": "%s-%s" % (org, resolution.repo)}


def open_repo(path, resolution, name=None):
    """Open `path`, named and tagged by `session_naming`."""
    return tmux.open_session(path, name=name, **session_naming(resolution))


def open_org(name, repos):
    """The sessions opened for `repos` of org `name`, or for all its repos.

    An unknown repo is an OrgError before anything opens; one that is not a
    repository, or that tmux fails to open, is reported and skipped.
    """
    org = orgs.resolve(os.getcwd(), os.environ, name=name).org
    unknown = [repo for repo in repos if repo not in org.repos]
    if unknown:
        raise orgs.OrgError("%s: no repo %s (known: %s)" % (
            org.file, ", ".join(map(repr, unknown)),
            ", ".join(org.repos) or "none"))
    sessions = []
    for repo in dict.fromkeys(repos or org.repos):
        try:
            sessions.append(open_repo(org.repos[repo], orgs.Resolution(org, repo)))
        except (worktrees.GitError, worktrees.LayoutError, tmux.TmuxError) as exc:
            print("swarmforge: skipping %s: %s" % (repo, exc), file=sys.stderr)
    if not sessions:
        print("swarmforge: no repo of org %s opened" % name, file=sys.stderr)
    return sessions


def open_action(options):
    if options.org:
        sessions = open_org(options.org, options.targets)
    elif len(options.targets) > 1:
        print("swarmforge tmux open: error: give one PATH, or repos with --org",
              file=sys.stderr)
        return 2
    else:
        path = options.targets[0] if options.targets else "."
        sessions = [open_repo(path, orgs.resolve(path, os.environ), options.name)]
    if not sessions:
        return 1
    if options.detach:
        for session in sessions:
            print(session.name)
    else:
        tmux.attach(sessions[0].id)
    return 0


ACTIONS = {
    "open": open_action,
}


def run(options):
    return ACTIONS[options.tmux_action](options)
