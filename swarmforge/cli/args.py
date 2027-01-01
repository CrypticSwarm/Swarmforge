"""Argument types, option groups and notes the subcommand modules share.

Shell completion answers with a kind: WORDS for the candidate words it
gives, FILES or DIRECTORIES for the shell's own file or directory completion.
An argument's `completer` attribute, FILES or DIRECTORIES, picks that kind
for its value. It may instead be a callable taking an argparse Namespace of
what the command line holds so far, each entered parser's defaults overlaid
with the option values given, unconverted; it returns FILES, DIRECTORIES or
the candidate words, which completion then narrows to the typed prefix. A
completer only reads, running nothing but read-only git.
"""

import argparse
import contextlib
import os
import sys

from swarmforge import harness, orgs

WORDS = "words"
FILES = "files"
DIRECTORIES = "dirs"


def entry_point(checkout):
    """The `bin/swarmforge` of `checkout`."""
    return os.path.join(checkout, "bin", "swarmforge")


def note(message):
    """Report `message` on stderr, leaving stdout to the command's result."""
    print("swarmforge: %s" % message, file=sys.stderr)


def nonempty(value):
    """An argparse `type` that refuses an empty argument.

    An empty URL, path or branch would otherwise reach git as a real argument
    and fail somewhere in the middle of the build.
    """
    if not value:
        raise argparse.ArgumentTypeError("must not be empty")
    return value


def org_names(parsed):
    """A completer of org names, from file names alone, so a broken file hides no other org."""
    return sorted(filter(orgs.valid_name, orgs.org_files(orgs.orgs_dir())))


def org_repos(name, field="repos"):
    """The names under org `name`'s `field`, its repos by default, reading only its own file."""
    return list(getattr(orgs.load_one(os.environ, name), field))


@contextlib.contextmanager
def listing_made(path, made, org_name):
    """Re-raise an OrgError raised inside as `path` having been `made` but not listed in org `org_name`."""
    try:
        yield
    except orgs.OrgError as exc:
        raise orgs.OrgError("%s was %s but not listed in org %s: %s"
                            % (path, made, org_name, exc)) from None


def held_by(org_name):
    """(cwd, its Resolution) with `org_name`, not SWARMFORGE_ORG, picking the org."""
    cwd = os.getcwd()
    unpicked = {key: value for key, value in os.environ.items()
                if key != orgs.ORG_ENV}
    return cwd, orgs.resolve(cwd, unpicked, name=org_name)


def unheld(resolution, path, held):
    """Why nothing applies to `path`: no `held`, of the org `resolution` gives or else any org, holds it."""
    return "no %s of %s holds %s" % (
        held, resolution.org.name if resolution else "any org", path)


def listed_repos(parsed, field="repos"):
    """A completer of the `org_repos` of the `--org` given; none without --org."""
    return org_repos(parsed.org, field) if parsed.org else []


def configure_org(parser, help_prefix):
    """Register `--org NAME`, which picks the org instead of resolving it."""
    parser.add_argument(
        "--org", type=nonempty,
        help=help_prefix + " (default: SWARMFORGE_ORG, else the org listing this repo)"
    ).completer = org_names


def configure_no_prompt(parser):
    """Register `--no-prompt`, which fails the workspace tong approval gate closed."""
    parser.add_argument(
        "--no-prompt", action="store_true",
        help="Refuse an unapproved workspace tong instead of asking")


def configure_plan(parser):
    """Register `--plan`, which mounts the layout's plan repository at /plan."""
    parser.add_argument(
        "--plan", action="store_true",
        help="Mount the clone layout's or project's plan repository at /plan, if it has one")


def configure_opening_message(parser):
    """Register `-m TEXT` and `--message-file FILE` in the exclusive group returned."""
    message = parser.add_mutually_exclusive_group()
    message.add_argument("-m", "--message", metavar="TEXT", type=nonempty,
                         help="Start the harness with TEXT as its opening prompt")
    message.add_argument("--message-file", metavar="FILE", type=nonempty,
                         help="Start the harness with FILE's text as its opening prompt").completer = FILES
    return message


def configure_readiness(parser, harness_help):
    """Register checkout, project, org, and harness options for setup checks."""
    parser.add_argument(
        "--checkout", type=nonempty,
        help="Swarmforge checkout (default: entry point's checkout)").completer = DIRECTORIES
    parser.add_argument(
        "--project", type=nonempty, default=".",
        help="Project directory (default: current directory)").completer = DIRECTORIES
    parser.add_argument("--harness", action="append", choices=harness.names(),
                        help=harness_help)
    configure_org(parser, "Org a launch would use")
