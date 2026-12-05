"""Edit an org's repos, keeping the rest of its file as written."""

import argparse
import os

from swarmforge import orgs

from .args import nonempty

ADD_DESCRIPTION = """\
List the repository holding PATH in org ORG, and print `NAME: ROOT`.

The repository's root is stored, named for its directory unless --name is
given. A root any org already lists is refused.
"""

REMOVE_DESCRIPTION = """\
Drop repo NAME from org ORG; its checkout is left alone.
"""


def _add_parser(actions, name, description):
    return actions.add_parser(
        name, help=description.splitlines()[0], description=description,
        formatter_class=argparse.RawDescriptionHelpFormatter)


def configure(parser):
    subjects = parser.add_subparsers(dest="org_subject", metavar="SUBJECT",
                                     required=True)
    repo = subjects.add_parser("repo", help="Add or remove the repos an org lists.")
    actions = repo.add_subparsers(dest="org_action", metavar="ACTION",
                                  required=True)
    adder = _add_parser(actions, "add", ADD_DESCRIPTION)
    adder.add_argument("org", metavar="ORG", type=nonempty, help="org to edit")
    adder.add_argument("path", metavar="PATH", type=nonempty,
                       help="any directory inside the repository")
    adder.add_argument(
        "--name", metavar="NAME", type=nonempty,
        help="repo name, instead of the root's directory name")
    remover = _add_parser(actions, "remove", REMOVE_DESCRIPTION)
    remover.add_argument("org", metavar="ORG", type=nonempty, help="org to edit")
    remover.add_argument("name", metavar="NAME", type=nonempty,
                         help="repo to drop")


def repo_add(options):
    name, root = orgs.add_repo(os.environ, options.org, options.path,
                               name=options.name)
    print("%s: %s" % (name, root))
    return 0


def repo_remove(options):
    orgs.remove_repo(os.environ, options.org, options.name)
    return 0


ACTIONS = {
    ("repo", "add"): repo_add,
    ("repo", "remove"): repo_remove,
}


def run(options):
    return ACTIONS[options.org_subject, options.org_action](options)
