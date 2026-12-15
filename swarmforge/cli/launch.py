"""Run a harness on the current directory, with its org's settings.

    swarmforge launch HARNESS [--org NAME] [--no-prompt]
                      [-m TEXT | --message-file FILE] [-- MAKE_ARGS...]

Runs `make run_HARNESS PROJECT_DIR=<current directory>` against this
checkout's Makefile, replacing this process so the terminal, signals and exit
status are make's. The org for the directory (`--org`, else SWARMFORGE_ORG,
else the org listing the repo) adds the make variables
`orgs.launch_variables` gives, and `--no-prompt` adds `NO_PROMPT=1`, so an
unapproved workspace tong refuses the launch instead of asking. `-m` or
`--message-file` gives the harness an opening prompt: the text is written to
a private copy, unless FILE is one already, and only its path goes to make,
as OPENING_MESSAGE_FILE.
MAKE_ARGS come last, so they win.
"""

import os

from swarmforge import command, harness, orgs
from swarmforge.anvil import (
    OpeningMessageError,
    check_opening_message,
    discard_opening_message_copy,
    private_opening_message_copy,
    read_opening_message_file,
    write_opening_message_copy,
)

from .args import configure_no_prompt, configure_org, nonempty


def configure(parser):
    """The harness to launch, an org override, the approval posture, and make's own arguments."""
    parser.add_argument("harness", choices=harness.names(), help="Harness to run")
    configure_org(parser, "Org to launch with")
    configure_no_prompt(parser)
    message = parser.add_mutually_exclusive_group()
    message.add_argument("-m", "--message", metavar="TEXT", type=nonempty,
                         help="Start the harness with TEXT as its opening prompt")
    message.add_argument("--message-file", metavar="FILE", type=nonempty,
                         help="Start the harness with FILE's text as its opening prompt")
    parser.add_argument("make_args", nargs="*", metavar="MAKE_ARGS",
                        help="Extra make arguments, after --")


def working_directory(env):
    """The shell's `$(pwd)`: `$PWD` when it names the current directory, else getcwd."""
    physical = os.getcwd()
    logical = env.get("PWD", "")
    if os.path.isabs(logical) and os.path.normpath(logical) == logical:
        try:
            if os.path.samefile(logical, physical):
                return logical
        except OSError:
            pass
    return physical


def launch_argv(checkout, name, env, org=None, make_args=(), no_prompt=False,
                opening_message_file=None):
    """The make command launching harness `name` from the working directory.

    `opening_message_file` is the path of the file holding the opening prompt.
    """
    project = working_directory(env)
    resolution = orgs.resolve(project, env, name=org)
    variables = {"PROJECT_DIR": project,
                 **orgs.launch_variables(resolution, name, env)}
    if no_prompt:
        variables["NO_PROMPT"] = "1"
    if opening_message_file:
        variables["OPENING_MESSAGE_FILE"] = opening_message_file
    return command.make_argv(checkout, "run_" + name, variables) + list(make_args)


def opening_message(options):
    """The checked bytes `-m` or `--message-file` gives, or None for neither."""
    if options.message is not None:
        # The argv's own bytes, so a non-UTF-8 one is refused rather than re-encoded.
        return check_opening_message(os.fsencode(options.message))
    if options.message_file is not None:
        return read_opening_message_file(options.message_file)
    return None


def new_opening_message_copy(options):
    """A new private copy of the message `-m` or `--message-file` gives, or None for neither."""
    try:
        data = opening_message(options)
        return None if data is None else write_opening_message_copy(data)
    except OpeningMessageError as exc:
        raise command.CommandError(str(exc)) from None


def opening_message_copy(options):
    """The private copy holding the message `-m` or `--message-file` gives, or None for neither.

    A `--message-file` that is a private copy already is that copy, taken
    over as it is; any other message gets a new one.
    """
    if options.message_file is not None:
        own = private_opening_message_copy(options.message_file)
        if own:
            return own
    return new_opening_message_copy(options)


def exec_make(argv):
    """Replace this process with `argv`; returns only by raising."""
    try:
        os.execvp(argv[0], argv)
    except OSError as exc:
        raise command.CommandError(command.not_runnable(argv[:1], exc))


def run(options):
    """Exec make; a message, org or exec failure raises for main to report.

    The message's private copy is in hand before make is resolved.
    """
    path = opening_message_copy(options)
    try:
        exec_make(launch_argv(options.checkout, options.harness, os.environ,
                              options.org, options.make_args, options.no_prompt,
                              path))
    finally:
        # Reached only when make never started, so run-anvil will not remove it.
        discard_opening_message_copy(path)
