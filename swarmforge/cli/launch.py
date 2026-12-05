"""Run a harness on the current directory, with its org's settings.

    swarmforge launch HARNESS [--org NAME] [-- MAKE_ARGS...]

Runs `make run_HARNESS PROJECT_DIR=<current directory>` against this
checkout's Makefile, replacing this process so the terminal, signals and exit
status are make's. The org for the directory (`--org`, else SWARMFORGE_ORG,
else the org listing the repo) adds its config root, gitconfig and the
harness's own settings as make variables; a variable already set in the
environment is left to the environment. MAKE_ARGS come last, so they win.
"""

import os

from swarmforge import command, harness, orgs

from .args import nonempty


def configure(parser):
    """The harness to launch, an org override, and make's own arguments."""
    parser.add_argument("harness", choices=harness.names(), help="Harness to run")
    parser.add_argument("--org", type=nonempty,
                        help="Org to launch with (default: SWARMFORGE_ORG, else "
                             "the org listing this repo)")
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


def launch_argv(checkout, name, env, org=None, make_args=()):
    """The make command launching harness `name` from the working directory."""
    project = working_directory(env)
    resolution = orgs.resolve(project, env, name=org)
    variables = {"PROJECT_DIR": project}
    if resolution:
        variables.update(
            (variable, value)
            for variable, value in orgs.make_variables(resolution.org, name).items()
            if variable not in env)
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
                          options.org, options.make_args))
