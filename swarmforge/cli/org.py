"""Create, inspect and edit org files; edits keep the rest as written."""

import argparse
import os

from swarmforge import orgs

from .args import DIRECTORIES, nonempty, org_names, org_repos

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

LIST_DESCRIPTION = """\
List every org, one line each, sorted by name.

The columns are the name, the root, the harnesses with settings of their own,
and the repo and project counts; - marks none.
"""

REMOVE_DESCRIPTION = """\
Drop a repo from an org; its checkout is left alone.

Repo NAME needs --org. Without NAME, the repo with a checkout holding the
current directory is dropped from the org listing it, which --org restricts
to that org, and printed as `NAME: PATH`; SWARMFORGE_ORG is ignored.
"""

SHOW_DESCRIPTION = """\
Print an org's file, settings, repos and projects.

Each repo is printed as NAME  PATH, marked (missing) when PATH does not exist
and (not a repository) when it is no repository's root or worktree. Each
project is printed as NAME  ROOT  REPOS, its members comma-joined, marked
(missing) when ROOT does not exist.
"""

WHICH_DESCRIPTION = """\
Print the org PATH resolves to, and the repo checkout or project that matched.

PATH defaults to the current directory, and SWARMFORGE_ORG picks the org as it
does for a launch; a root of one of that org's projects holding PATH is printed
however the org was picked. When no org, repo or project applies, the output
says why.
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
                         help="the org config checkout, stored as root").completer = DIRECTORIES
    creator.add_argument("--data-dir", metavar="HARNESS[=DIR]", type=_data_dir,
                         action="append", default=[],
                         help="give HARNESS the org's own data dir (repeatable)")
    creator.add_argument("--repo", metavar="[NAME=]PATH", type=_repo,
                         action="append", default=[],
                         help="list the repository holding PATH (repeatable)")
    _add_parser(subjects, "list", LIST_DESCRIPTION).set_defaults(org_action=None)
    shower = _add_parser(subjects, "show", SHOW_DESCRIPTION)
    shower.set_defaults(org_action=None)
    shower.add_argument("name", metavar="NAME", type=nonempty,
                        help="org to show").completer = org_names
    whicher = _add_parser(subjects, "which", WHICH_DESCRIPTION)
    whicher.set_defaults(org_action=None)
    whicher.add_argument("path", metavar="PATH", nargs="?", default=".",
                         type=nonempty, help="directory to resolve (default: .)").completer = DIRECTORIES
    repo = subjects.add_parser("repo", help="Add or remove the repos an org lists.")
    actions = repo.add_subparsers(dest="org_action", metavar="ACTION",
                                  required=True)
    adder = _add_parser(actions, "add", ADD_DESCRIPTION)
    adder.add_argument("--org", metavar="ORG", required=True, type=nonempty,
                       help="org to edit").completer = org_names
    adder.add_argument("path", metavar="PATH", nargs="?", default=".",
                       type=nonempty,
                       help="any directory inside the repository (default: .)").completer = DIRECTORIES
    adder.add_argument(
        "--name", metavar="NAME", type=nonempty,
        help="repo name, instead of the root's directory name")
    remover = _add_parser(actions, "remove", REMOVE_DESCRIPTION)
    remover.add_argument("--org", metavar="ORG", type=nonempty,
                         help="org to edit (required with NAME)").completer = org_names
    remover.add_argument("name", metavar="NAME", nargs="?", type=nonempty,
                         help="repo to drop (default: the one holding .)"
                         ).completer = _removable_repos


def repo_add(options):
    name, root = orgs.add_repo(os.environ, options.org, options.path,
                               name=options.name)
    print("%s: %s" % (name, root))
    return 0


def create(options):
    print(orgs.create(os.environ, options.name, root=options.path,
                      data_dirs=options.data_dir, repos=options.repo))
    return 0


def _unheld(org_name, path, projects=False):
    """Why nothing applies to `path`, in org `org_name` or else in any org.

    That is no repo checkout, nor with `projects` any project root, holding it.
    """
    held = "repo checkout or project root" if projects else "repo checkout"
    return "no %s of %s holds %s" % (held, org_name or "any org", path)


def _removable_repos(parsed):
    """A completer of the repos --org lists; none without --org, which NAME needs."""
    return org_repos(parsed.org) if parsed.org else []


def repo_remove(options):
    if options.name:
        if not options.org:
            raise orgs.OrgError("give --org ORG to remove repo %s by name"
                                % options.name)
        orgs.remove_repo(os.environ, options.org, options.name)
        return 0
    cwd = os.getcwd()
    unpicked = {key: value for key, value in os.environ.items()
                if key != orgs.ORG_ENV}
    resolution = orgs.resolve(cwd, unpicked, name=options.org)
    if resolution is None or resolution.repo is None:
        raise orgs.OrgError(_unheld(
            None if resolution is None else resolution.org.name, cwd))
    org, name = resolution.org, resolution.repo
    orgs.remove_repo(os.environ, org.name, name)
    print("%s: %s" % (name, org.repos[name]))
    return 0


def _columns(rows, indent=""):
    """Print `rows`, each column padded to its widest cell, two spaces apart."""
    widths = [max(len(cell) for cell in column) for column in zip(*rows)]
    for row in rows:
        print((indent + "  ".join(cell.ljust(width)
                                  for cell, width in zip(row, widths))).rstrip())


def _count(items, noun):
    """`N noun`, plural unless N is 1."""
    return "%d %s%s" % (len(items), noun, "" if len(items) == 1 else "s")


def list_orgs(options):
    _columns([(org.name, org.root or "-",
               ",".join(name for name, settings in org.harnesses.items()
                        if settings) or "-",
               _count(org.repos, "repo"), _count(org.projects, "project"))
              for _, org in sorted(orgs.load_all(orgs.orgs_dir()).items())])
    return 0


def _missing(path):
    return "" if os.path.exists(path) else "(missing)"


def _presence(path):
    """No mark for a repository at `path`, else why it is not one."""
    return _missing(path) or ("" if orgs.is_checkout(path) else "(not a repository)")


def show(options):
    org = orgs.get(os.environ, options.name)
    print("file: " + org.file)
    print("root: " + (org.root or "-"))
    print("gitconfig: " + (org.gitconfig or "-"))
    for harness_name, settings in org.harnesses.items():
        for key, value in settings.items():
            print("harnesses.%s.%s: %s" % (harness_name, key, value))
    print("repos:" if org.repos else "repos: -")
    _columns([(name, path, _presence(path)) for name, path in org.repos.items()],
             indent="  ")
    print("projects:" if org.projects else "projects: -")
    _columns([(name, project.root, ",".join(project.repos), _missing(project.root))
              for name, project in org.projects.items()], indent="  ")
    return 0


def which(options):
    path = os.path.abspath(options.path)
    resolution = orgs.resolve(path, os.environ)
    if resolution is None:
        reason = (_unheld(None, path, projects=True) if orgs.load_all(orgs.orgs_dir())
                  else "no orgs are defined in " + orgs.orgs_dir())
        print("org: - (%s)" % reason)
        return 0
    org = resolution.org
    picked = orgs.picked_by(None, os.environ)
    print("org: " + org.name + (" (%s)" % picked if picked else ""))
    print("file: " + org.file)
    if resolution.project is not None:
        print("project: " + resolution.project)
        print("root: " + org.projects[resolution.project].root)
        return 0
    if resolution.repo is None:
        print("repo: - (%s)" % _unheld(org.name, path, projects=True))
        return 0
    print("repo: " + resolution.repo)
    print("path: " + org.repos[resolution.repo])
    print("checkout: " + resolution.checkout)
    return 0


ACTIONS = {
    ("add", None): create,
    ("list", None): list_orgs,
    ("show", None): show,
    ("which", None): which,
    ("repo", "add"): repo_add,
    ("repo", "remove"): repo_remove,
}


def run(options):
    return ACTIONS[options.org_subject, options.org_action](options)
