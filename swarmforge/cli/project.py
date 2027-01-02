"""Lay out projects, several of an org's repos worked on together."""

import argparse
import functools
import os

from swarmforge import orgs, worktrees

from .args import (DIRECTORIES, held_by, listed_repos, listing_made, nonempty,
                   org_names, unheld)

NEW_DESCRIPTION = """\
Lay out project NAME of org ORG at DIR, list it in ORG, and print DIR.

DIR defaults to ./NAME. Each REPO, one ORG lists, is cloned bare into
DIR/REPO.git from the origin of ORG's checkout of it, and DIR/plan is created
as an empty repository of its own; nothing is checked out. An existing DIR, a
REPO whose checkout is missing or has no origin, and anything ORG's file
would refuse with the project in place are refused before anything is made.
A failing clone removes DIR and leaves the org file as it was.
"""

REPO_ADD_DESCRIPTION = """\
Clone REPO into a project, list it there, and print its git dir.

The project is the one whose root holds the current directory, or else
--project NAME of --org ORG. REPO, one the org lists and the project does not,
is cloned bare into ROOT/REPO.git as `project new` clones each repo; no
workspace is touched. An existing ROOT/REPO.git is refused, and a failing
clone removes it again and leaves the org file as it was.
"""

REPO_REMOVE_DESCRIPTION = """\
Drop REPO from a project, and print ROOT/REPO.git, left on disk.

The project is found as for `repo add`. It is refused while any workspace
has a worktree of REPO, naming each, and for the project's last repo.
"""


def _target(options):
    """(org, project name) a `project repo` action edits; the project need not exist.

    With --project, it is that name in the org --org names, `orgs.load_one`
    reading only its file; else the project whose root holds the cwd, in the
    org `held_by` resolves, every org file read.
    """
    if options.project:
        if not options.org:
            raise orgs.OrgError("give --org ORG to name project %s" % options.project)
        return orgs.load_one(os.environ, options.org), options.project
    cwd, resolution = held_by(options.org)
    if resolution is None or resolution.project is None:
        raise orgs.OrgError(unheld(resolution, cwd, "project root"))
    return resolution.org, resolution.project


def _loaded(options):
    """The (org, Project) `_target` names."""
    org, name = _target(options)
    return org, org.projects[name]


def _addable(parsed):
    """A completer of the repos the project's org lists that the project does not."""
    org, project = _loaded(parsed)
    return [repo for repo in org.repos if repo not in project.repos]


def _project_repos(parsed):
    """A completer of the project's repos."""
    return list(_loaded(parsed)[1].repos)


def configure(parser):
    actions = parser.add_subparsers(dest="project_action", metavar="ACTION",
                                    required=True)
    new = actions.add_parser(
        "new", help=NEW_DESCRIPTION.splitlines()[0], description=NEW_DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    new.set_defaults(repo_action=None)
    new.add_argument("name", metavar="NAME", type=nonempty, help="project name")
    new.add_argument("--org", metavar="ORG", required=True, type=nonempty,
                     help="org to list the project in").completer = org_names
    new.add_argument("--path", metavar="DIR", type=nonempty,
                     help="directory to create (default: ./NAME)").completer = DIRECTORIES
    new.add_argument("repos", metavar="REPO", nargs="+", type=nonempty,
                     help="repo of the project, one the org lists").completer = listed_repos
    repo = actions.add_parser("repo", help="Add or remove a project's repos.")
    repo_actions = repo.add_subparsers(dest="repo_action", metavar="ACTION",
                                       required=True)
    for action, description, completer in (("add", REPO_ADD_DESCRIPTION, _addable),
                                           ("remove", REPO_REMOVE_DESCRIPTION, _project_repos)):
        editor = repo_actions.add_parser(
            action, help=description.splitlines()[0], description=description,
            formatter_class=argparse.RawDescriptionHelpFormatter)
        editor.add_argument("--org", metavar="ORG", type=nonempty,
                            help="org of the project (required with --project)"
                            ).completer = org_names
        editor.add_argument("--project", metavar="NAME", type=nonempty,
                            help="project to edit (default: the one holding .)"
                            ).completer = functools.partial(listed_repos, field="projects")
        editor.add_argument("repo", metavar="REPO", type=nonempty,
                            help="repo of the project").completer = completer


def _repo_url(org, repo):
    """The origin URL of `org`'s checkout of its repo `repo`; OrgError when it has none."""
    checkout = org.repos[repo]
    url = worktrees.origin_url(checkout)
    if url is None:
        reason = ("has no origin to clone it from" if os.path.isdir(checkout)
                  else "is missing")
        raise orgs.OrgError("%s: repos.%s's checkout %s %s"
                            % (org.file, repo, checkout, reason))
    return url


def new_action(options):
    """Check everything, build the layout, then list the project, in that order."""
    dest = options.path or options.name
    # Resolved, as the checkouts it is checked against are.
    root = os.path.realpath(dest)
    orgs.check_add_project(os.environ, options.org, options.name, root,
                           options.repos)
    org = orgs.get(os.environ, options.org)
    worktrees.build_project(dest, [(repo, _repo_url(org, repo)) for repo in options.repos])
    with listing_made(root, "created", options.org):
        orgs.add_project(os.environ, options.org, options.name, root,
                         options.repos)
    print(root)
    return 0


def repo_add(options):
    """Check the org edit, clone the repo, then list it, in that order."""
    org, project = _target(options)
    orgs.check_add_project_repo(os.environ, org.name, project, options.repo)
    git_dir = worktrees.clone_into_project(org.projects[project].root, options.repo,
                                           _repo_url(org, options.repo))
    with listing_made(git_dir, "cloned", org.name):
        orgs.add_project_repo(os.environ, org.name, project, options.repo)
    print(git_dir)
    return 0


def repo_remove(options):
    """Check the org edit, refuse while a workspace has the repo, then drop it."""
    org, project = _target(options)
    orgs.check_remove_project_repo(os.environ, org.name, project, options.repo)
    root = org.projects[project].root
    held = worktrees.project_workspaces(root, [options.repo])
    if held:
        raise orgs.OrgError("%s: workspaces with a worktree of %s: %s"
                            % (root, options.repo, ", ".join(held)))
    orgs.remove_project_repo(os.environ, org.name, project, options.repo)
    print(worktrees.project_git_dir(root, options.repo))
    return 0


ACTIONS = {
    ("new", None): new_action,
    ("repo", "add"): repo_add,
    ("repo", "remove"): repo_remove,
}


def run(options):
    return ACTIONS[options.project_action, options.repo_action](options)
