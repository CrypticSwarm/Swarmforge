"""Open repositories and projects as tmux sessions, with a window per worktree or workspace."""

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

A PATH under an org's project root opens the project instead, as a
session named `<org>-<project>`: a Project window for the root, then one
per workspace.

With --org, opens each REPO or PROJECT the org lists, or all its repos in
the file's order and then all its projects, skipping any that is missing,
is not a repository, or fails to open, then switches to the first. It
never clones.
"""

OPEN_USAGE = """\
%(prog)s [PATH] [--name NAME] [-d]
       %(prog)s --org NAME [REPO | PROJECT ...] [-d]"""


def configure(parser):
    actions = parser.add_subparsers(dest="tmux_action", metavar="ACTION",
                                    required=True)
    opener = actions.add_parser(
        "open", help=OPEN_DESCRIPTION.splitlines()[0],
        description=OPEN_DESCRIPTION, usage=OPEN_USAGE,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    opener.add_argument(
        "targets", metavar="PATH | NAME", nargs="*", type=nonempty,
        help="any directory inside the repository or project, defaulting to "
             "the current one; with --org, repo or project names").completer = _targets
    naming = opener.add_mutually_exclusive_group()
    naming.add_argument(
        "--name", metavar="NAME", type=nonempty,
        help="name for a new session, instead of the repository root's "
             "directory name")
    naming.add_argument(
        "--org", metavar="NAME", type=nonempty,
        help="open the repos and projects org NAME lists instead of PATH"
    ).completer = org_names
    opener.add_argument(
        "-d", "--detach", action="store_true",
        help="set the sessions up without switching, and print their names")


def _targets(parsed):
    """A completer of the org's repo and project names with --org, else of directories."""
    if not parsed.org:
        return DIRECTORIES
    return org_repos(parsed.org) + org_repos(parsed.org, field="projects")


def session_naming(resolution):
    """The `org` and `default` keyword arguments naming a session, from `resolution`.

    For an org resolution with a repo or a project, the session is named
    `<org>-<repo>` or `<org>-<project>` and tagged with its org; otherwise
    there are none.
    """
    held = resolution and (resolution.repo or resolution.project)
    if not held:
        return {}
    org = resolution.org.name
    return {"org": org, "default": "%s-%s" % (org, held)}


def open_resolved(path, resolution, name=None):
    """Open the project `resolution` names, else `path`'s repository, named and tagged by `session_naming`."""
    naming = session_naming(resolution)
    if resolution and resolution.project:
        project = resolution.org.projects[resolution.project]
        return tmux.open_project(project.root, project.repos, name=name, **naming)
    return tmux.open_session(path, name=name, **naming)


def open_org(name, targets):
    """The sessions opened for the repos and projects `targets` of org `name`, or for all of them.

    With no `targets`, every repo opens in the file's order, then every
    project. An unknown name is an OrgError before anything opens; one that
    is not a repository or a directory, or that tmux fails to open, is
    reported and skipped.
    """
    org = orgs.resolve(os.getcwd(), os.environ, name=name).org
    known = [*org.repos, *org.projects]
    unknown = [target for target in targets if target not in known]
    if unknown:
        raise orgs.OrgError("%s: no repo or project %s (known: %s)" % (
            org.file, ", ".join(map(repr, unknown)), ", ".join(known) or "none"))
    sessions = []
    for target in dict.fromkeys(targets or known):
        resolution = (orgs.Resolution(org, None, None, target) if target in org.projects
                      else orgs.Resolution(org, target))
        try:
            sessions.append(open_resolved(org.repos.get(target), resolution))
        except (worktrees.GitError, worktrees.LayoutError, tmux.TmuxError) as exc:
            print("swarmforge: skipping %s: %s" % (target, exc), file=sys.stderr)
    if not sessions:
        print("swarmforge: nothing of org %s opened" % name, file=sys.stderr)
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
        sessions = [open_resolved(path, orgs.resolve(path, os.environ), options.name)]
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
