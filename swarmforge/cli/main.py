"""Argument parsing and dispatch for the `swarmforge` command.

`COMMANDS` maps a subcommand name to the module that implements it, which
exposes `configure(parser)` and `run(options)` returning an exit code. Adding a
subcommand is adding a module and an entry here.

Exit codes: 2 for a usage error (argparse's own), 1 for a layout, git, tmux,
docker or org failure reported as one line rather than a traceback, 130 for an
interrupt, 0 otherwise; `run` exits with the tong's status, 128 + n for a
signal.
"""

import argparse
import contextlib
import os
import sys

from swarmforge import __version__, command, orgs, worktrees
from swarmforge.anvil import DockerError

from . import clone, completion, doctor, init, launch, org, project, run, setup, tmux, worktree

COMMANDS = {
    "clone": clone,
    "completion": completion,
    "init": init,
    "launch": launch,
    "org": org,
    "project": project,
    "run": run,
    "doctor": doctor,
    "setup": setup,
    "tmux": tmux,
    "worktree": worktree,
}


def version_line(checkout):
    """`swarmforge VERSION (COMMIT)`, COMMIT being `checkout`'s short HEAD.

    COMMIT ends in `-dirty` when tracked files have uncommitted changes, and
    is left out, parentheses and all, when `checkout` is None, is not the top
    of a git checkout with a commit, or git cannot run. A checkout inside some
    other repository reports none, rather than that repository's. Tags are
    ignored, so COMMIT is always a bare hash.
    """
    line = "swarmforge " + __version__
    if checkout is None:
        return line
    try:
        top = worktrees.git(checkout, "rev-parse", "--show-toplevel",
                            capture=True, quiet=True)
        if os.path.realpath(top) != os.path.realpath(checkout):
            return line
        commit = worktrees.git(checkout, "describe", "--always", "--dirty",
                               "--exclude=*", capture=True, quiet=True)
    except command.CommandError:
        return line
    return "%s (%s)" % (line, commit)


class _VersionAction(argparse.Action):
    """`--version`: print `version_line` to stdout and exit 0, running git only then."""

    def __init__(self, option_strings, dest, checkout=None, help=None):
        super().__init__(option_strings, dest=argparse.SUPPRESS,
                         default=argparse.SUPPRESS, nargs=0, help=help)
        self.checkout = checkout

    def __call__(self, parser, namespace, values, option_string=None):
        sys.stdout.write(version_line(self.checkout) + "\n")
        parser.exit()


def build_parser(checkout=None):
    """The `swarmforge` parser, with one subparser per entry in `COMMANDS`.

    A subcommand's module docstring is its help text, so the two cannot drift;
    it is already wrapped into paragraphs, which the raw formatter prints as
    written. `--version` reports `checkout`'s commit, and none without one:
    the working directory is the user's project, not Swarmforge's checkout.
    """
    parser = argparse.ArgumentParser(
        prog="swarmforge",
        description="Set up Swarmforge, check readiness, manage worktree "
                    "repositories, open them in tmux, launch harnesses, "
                    "and run tongs.",
    )
    parser.add_argument("--version", action=_VersionAction, checkout=checkout,
                        help="print the version and the checkout's commit, "
                             "then exit")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND",
                                       required=True)
    for name in sorted(COMMANDS):
        module = COMMANDS[name]
        summary = module.__doc__.strip().splitlines()[0]
        subparser = subparsers.add_parser(
            name, help=summary, description=module.__doc__.strip(),
            formatter_class=argparse.RawDescriptionHelpFormatter)
        module.configure(subparser)
        subparser.set_defaults(checkout=checkout or os.getcwd())
    return parser


def main(argv, out=sys.stdout, err=sys.stderr, checkout=None):
    """Parse `argv`, run the subcommand it names, and return its exit code.

    argparse writes help and usage to the process streams and exits, so both
    are redirected onto `out`/`err` for the whole run; that carries a
    subcommand's plain `print` too. A first word of `completion.HIDDEN` goes
    to `completion.respond` before argparse, so it never shows in help.
    """
    if argv[:1] == [completion.HIDDEN]:
        return completion.respond(lambda: build_parser(checkout), argv[1:], out)
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            options = build_parser(checkout).parse_args(argv)
        except SystemExit as exc:
            return exc.code or 0

        try:
            return COMMANDS[options.command].run(options)
        except (command.CommandError, DockerError, orgs.OrgError,
                worktrees.LayoutError) as exc:
            err.write("swarmforge: %s\n" % exc)
            return 1
        except KeyboardInterrupt:
            err.write("swarmforge: interrupted\n")
            return 130
