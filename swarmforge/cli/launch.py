"""Run a harness on the current directory, with its org's settings.

    swarmforge launch HARNESS [--org NAME] [--no-prompt] [--plan]
                      [-m TEXT | --message-file FILE | --message-copy PATH]
                      [-- MAKE_ARGS...]

Runs `make run_HARNESS WORKSPACE_DIR=<current directory>` against this
checkout's Makefile on this terminal, waiting for it and exiting as it does;
closing the terminal ends the launch, even run directly as a tmux window's
command. The org for the directory (`--org`, else SWARMFORGE_ORG,
else the org listing the repo) adds the make variables
`orgs.launch_variables` gives, and `--org NAME` adds `SWARMFORGE_ORG=NAME`,
so the run target resolves its workspace with the same org.
`--no-prompt` adds `NO_PROMPT=1`, so an
unapproved workspace tong refuses the launch instead of asking. `--plan`
adds `MOUNT_PLAN=1`, mounting the clone layout's or project's plan repository at `/plan`
when there is one. `-m` or `--message-file` gives the harness an opening
prompt: the text is written to a new private copy, and only its path goes
to make, as OPENING_MESSAGE_FILE.
`--message-copy` hands over a private copy PATH already made, removed like
one made here; with nothing at PATH, its message was delivered or discarded
already, and the harness starts without one.
MAKE_ARGS come last, so they win.
"""

import functools
import os

from swarmforge import command, harness, orgs
from swarmforge.anvil import (
    OpeningMessageError,
    check_opening_message,
    discard_opening_message_copy,
    read_opening_message_file,
    take_opening_message_copy,
    write_opening_message_copy,
)

from .args import (
    configure_no_prompt,
    configure_opening_message,
    configure_org,
    configure_plan,
    nonempty,
    note,
)


def configure(parser):
    """The harness to launch, an org override, the approval posture, and make's own arguments."""
    parser.add_argument("harness", choices=harness.names(), help="Harness to run")
    configure_org(parser, "Org to launch with")
    configure_no_prompt(parser)
    configure_plan(parser)
    configure_opening_message(parser).add_argument(
        "--message-copy", metavar="PATH", type=nonempty,
        help="Start the harness with the private copy PATH's text, removing it; "
             "without one if PATH is gone")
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
                opening_message_file=None, plan=False):
    """The make command launching harness `name` from the working directory.

    `opening_message_file` is the path of the file holding the opening prompt.
    """
    project = working_directory(env)
    resolution = orgs.resolve(project, env, name=org)
    # Left out for a PROJECT_DIR in make_args, which it would otherwise beat.
    project_dir_given = any(arg.startswith("PROJECT_DIR=") for arg in make_args)
    variables = {} if project_dir_given else {"WORKSPACE_DIR": project}
    if org:
        variables[orgs.ORG_ENV] = org
    variables.update(orgs.launch_variables(resolution, name, env))
    if no_prompt:
        variables["NO_PROMPT"] = "1"
    if plan:
        variables["MOUNT_PLAN"] = "1"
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


def new_opening_message_copy(options, data=None):
    """A new private copy of the message bytes `data`, else of the one `-m` or `--message-file` gives; None for neither."""
    try:
        if data is None:
            data = opening_message(options)
        return None if data is None else write_opening_message_copy(data)
    except OpeningMessageError as exc:
        raise command.CommandError(str(exc)) from None


def opening_message_copy(options):
    """The private copy holding the opening message, or None for none.

    `--message-copy` is `take_opening_message_copy`'s, noting a path with
    nothing there; `-m` and `--message-file` get a new copy.
    """
    if options.message_copy is None:
        return new_opening_message_copy(options)
    try:
        own = take_opening_message_copy(options.message_copy)
    except OpeningMessageError as exc:
        raise command.CommandError(str(exc)) from None
    if own is None:
        note("%s is gone, so its opening message was delivered or discarded "
             "already; starting without one" % options.message_copy)
    return own


def run(options):
    """Run make and exit as it does; a message, org or start failure raises for main to report.

    The message's private copy is in hand before make is resolved, and is
    removed once make is over, or by a hangup while make runs, whether or
    not run-anvil removed it already.
    """
    path = opening_message_copy(options)
    discard = functools.partial(discard_opening_message_copy, path) if path else None
    try:
        returncode = command.run_foreground(launch_argv(
            options.checkout, options.harness, os.environ, options.org,
            options.make_args, options.no_prompt, path, options.plan), discard)
    finally:
        discard_opening_message_copy(path)
    return command.exit_status(returncode)
