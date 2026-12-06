"""Run a harness on the current directory, with its org's settings.

    swarmforge launch HARNESS [--org NAME] [--no-prompt] [-- MAKE_ARGS...]

Runs `make run_HARNESS PROJECT_DIR=<current directory>` against this
checkout's Makefile, replacing this process so the terminal, signals and exit
status are make's. The org for the directory (`--org`, else SWARMFORGE_ORG,
else the org listing the repo) adds the make variables
`orgs.launch_variables` gives, and `--no-prompt` adds `NO_PROMPT=1`, so an
unapproved workspace tong refuses the launch instead of asking. MAKE_ARGS
come last, so they win.
"""

import os

from swarmforge import command, harness, orgs

from .args import configure_no_prompt, configure_org


def configure(parser):
    """The harness to launch, an org override, the approval posture, and make's own arguments."""
    parser.add_argument("harness", choices=harness.names(), help="Harness to run")
    configure_org(parser, "Org to launch with")
    configure_no_prompt(parser)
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


def launch_argv(checkout, name, env, org=None, make_args=(), no_prompt=False):
    """The make command launching harness `name` from the working directory."""
    project = working_directory(env)
    resolution = orgs.resolve(project, env, name=org)
    variables = {"PROJECT_DIR": project,
                 **orgs.launch_variables(resolution, name, env)}
    if no_prompt:
        variables["NO_PROMPT"] = "1"
    return command.make_argv(checkout, "run_" + name, variables) + list(make_args)


def exec_make(argv):
    """Replace this process with `argv`; returns only by raising."""
    try:
        os.execvp(argv[0], argv)
    except OSError as exc:
        raise command.CommandError(command.not_runnable(argv[:1], exc))


def run(options):
    """Exec make; an org or exec failure raises for main to report."""
    exec_make(launch_argv(options.checkout, options.harness, os.environ,
                          options.org, options.make_args, options.no_prompt))
