"""Lay out projects, several of an org's repos worked on together."""

import argparse
import os

from swarmforge import orgs, worktrees

from .args import DIRECTORIES, listed_repos, listing_made, nonempty, org_names

NEW_DESCRIPTION = """\
Lay out project NAME of org ORG at DIR, list it in ORG, and print DIR.

DIR defaults to ./NAME. Each REPO, one ORG lists, is cloned bare into
DIR/REPO.git from the origin of ORG's checkout of it, and DIR/plan is created
as an empty repository of its own; nothing is checked out. An existing DIR, a
member whose checkout is missing or has no origin, and anything ORG's file
would refuse with the project in place are refused before anything is made.
A failing clone removes DIR and leaves the org file as it was.
"""


def configure(parser):
    actions = parser.add_subparsers(dest="project_action", metavar="ACTION",
                                    required=True)
    new = actions.add_parser(
        "new", help=NEW_DESCRIPTION.splitlines()[0], description=NEW_DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    new.add_argument("name", metavar="NAME", type=nonempty, help="project name")
    new.add_argument("--org", metavar="ORG", required=True, type=nonempty,
                     help="org to list the project in").completer = org_names
    new.add_argument("--path", metavar="DIR", type=nonempty,
                     help="directory to create (default: ./NAME)").completer = DIRECTORIES
    new.add_argument("repos", metavar="REPO", nargs="+", type=nonempty,
                     help="member repo, one the org lists").completer = listed_repos


def _member_url(org, repo):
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
    members = [(repo, _member_url(org, repo)) for repo in options.repos]
    worktrees.build_project(dest, members)
    with listing_made(root, "created", options.org):
        orgs.add_project(os.environ, options.org, options.name, root,
                         options.repos)
    print(root)
    return 0


ACTIONS = {
    "new": new_action,
}


def run(options):
    return ACTIONS[options.project_action](options)
