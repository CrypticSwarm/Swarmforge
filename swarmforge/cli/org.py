"""Create an org file, and edit its repos keeping the rest as written."""

import argparse
import os

from swarmforge import orgs

from .args import nonempty

ADD_DESCRIPTION = """\
List the repository holding PATH in org ORG, and print `NAME: ROOT`.

The repository's root is stored, named for its directory unless --name is
given. A repo whose checkouts overlap one any org already lists is refused.
"""

CREATE_DESCRIPTION = """\
Write a new org file and print its path.

--path is the org config checkout. --data-dir HARNESS gives the harness the
org's own data dir, ~/.local/share/HARNESS-NAME, or DIR when given, and makes
it if missing. --repo lists the repository holding PATH, named for its root's
directory unless NAME is given. An existing org is never overwritten.
"""

REMOVE_DESCRIPTION = """\
Drop repo NAME from org ORG; its checkout is left alone.
"""


def _add_parser(actions, name, description):
    return actions.add_parser(
        name, help=description.splitlines()[0], description=description,
        formatter_class=argparse.RawDescriptionHelpFormatter)


def _data_dir(value):
    """`HARNESS[=DIR]` as (HARNESS, DIR or None)."""
    harness_name, sep, directory = value.partition("=")
    return nonempty(harness_name), nonempty(directory) if sep else None


def _repo(value):
    """`[NAME=]PATH` as (NAME or None, PATH); the first `=` splits."""
    name, sep, path = value.partition("=")
    return (nonempty(name), nonempty(path)) if sep else (None, nonempty(value))


def configure(parser):
    subjects = parser.add_subparsers(dest="org_subject", metavar="SUBJECT",
                                     required=True)
    creator = _add_parser(subjects, "add", CREATE_DESCRIPTION)
    creator.set_defaults(org_action=None)
    creator.add_argument("--name", required=True, type=nonempty, help="org name")
    creator.add_argument("--path", metavar="ORG_ROOT", type=nonempty,
                         help="the org config checkout, stored as root")
    creator.add_argument("--data-dir", metavar="HARNESS[=DIR]", type=_data_dir,
                         action="append", default=[],
                         help="give HARNESS the org's own data dir (repeatable)")
    creator.add_argument("--repo", metavar="[NAME=]PATH", type=_repo,
                         action="append", default=[],
                         help="list the repository holding PATH (repeatable)")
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


def create(options):
    print(orgs.create(os.environ, options.name, root=options.path,
                      data_dirs=options.data_dir, repos=options.repo))
    return 0


def repo_remove(options):
    orgs.remove_repo(os.environ, options.org, options.name)
    return 0


ACTIONS = {
    ("add", None): create,
    ("repo", "add"): repo_add,
    ("repo", "remove"): repo_remove,
}


def run(options):
    return ACTIONS[options.org_subject, options.org_action](options)
