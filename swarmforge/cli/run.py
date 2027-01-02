"""Run a tong as a one-off container attached to this terminal.

    swarmforge run [--org NAME] [--no-prompt] [TONG [ARGS...]]

TONG is looked up in the tongs a launch from here sees: the user, org,
Swarmforge repo and workspace layers, merged. Only a `lifecycle: run` tong
runs. Everything after TONG goes to it, replacing its command as with
`docker run IMAGE ARGS`, so a `--` before ARGS is optional. With no TONG, it
lists the runnable tongs and the layer each comes from.

The org is picked as `launch` picks it. A workspace tong asks for approval
first, as at a launch, and `--no-prompt` refuses an unapproved one instead;
ARGS are not part of what is approved. At a clone root with no `plan`
repository, a tong that mounts the workspace is refused before any of that,
and so is one in a project workspace that does not set `project: true`.
Exits with the tong's status.
"""

import argparse
import os
import sys
import uuid

from swarmforge import orgs, tongs
from swarmforge.anvil import (
    ApprovalDenied,
    DockerCLI,
    default_approvals_path,
    default_providers_path,
    gate_workspace_tongs,
    leave_out_unsourced_tongs,
    make_secret_resolver,
    run_tong,
    run_trapped,
    session_source,
)
from swarmforge.workspace import resolve as resolve_workspace
from swarmforge.workspace import tong_layer

from .args import configure_no_prompt, configure_org


def configure(parser):
    """The org, the approval posture, the tong, and its arguments."""
    configure_org(parser, "Org whose tongs to use")
    configure_no_prompt(parser)
    parser.add_argument("tong", nargs="?", metavar="TONG",
                        help="Tong to run; omit it to list the runnable ones"
                        ).completer = _runnable_names
    parser.add_argument("args", nargs=argparse.REMAINDER, metavar="ARGS",
                        help="Arguments for the tong")


def layer_dirs(cwd, env, checkout, org=None):
    """`(workspace, [(layer, directory), ...])` for a launch from `cwd`.

    The workspace is the root `swarmforge.workspace` resolves for `cwd`; the
    org is resolved as `launch` does, and the workspace layer is `tong_layer`'s.
    """
    resolved = resolve_workspace(cwd, env, org)
    root = orgs.org_root(orgs.resolve(cwd, env, name=org), env)
    return resolved.root, orgs.tong_layer_dirs(env, root, checkout, tong_layer(resolved))


def _runnable_names(parsed):
    """A completer of the tongs `run` with no TONG lists."""
    _, layers = layer_dirs(os.getcwd(), os.environ, parsed.checkout, parsed.org)
    return sorted(tongs.discover_split(layers)[1])


def exit_status(rc):
    """`rc` as a shell reports it: a client killed by signal n gives 128 + n."""
    return 128 - rc if rc < 0 else rc


def run(options):
    """List the runnable tongs, or validate, gate and run the named one."""
    env = os.environ
    cwd = os.getcwd()
    workspace, layers = layer_dirs(cwd, env, options.checkout, options.org)
    _, runnable = tongs.discover_split(layers)
    if options.tong is None:
        for name in sorted(runnable):
            print("%s\t%s" % (tongs.printable(name), runnable[name]["source"]))
        return 0

    entry = runnable.get(options.tong)
    if entry is None:
        tongs.warn("%r is not a runnable tong; runnable: %s"
                   % (options.tong, ", ".join(sorted(runnable)) or "none"))
        return 1
    selected = {options.tong: entry}
    # Validated first: the approval summary assumes a well-formed definition.
    errors = tongs.validate_tongs(selected)
    for error in errors:
        tongs.warn(error)
    if errors:
        return 1
    session = session_source(workspace, env, options.org, warn=tongs.warn)
    _, left_out = leave_out_unsourced_tongs(selected, session.missing, session.repos)
    if left_out:
        if session.missing:
            tongs.warn(session.missing)
        for reason in left_out:
            tongs.warn(reason)
        return 1
    try:
        gate_workspace_tongs(selected, workspace, default_approvals_path(),
                             prompt=not options.no_prompt)
    except ApprovalDenied as exc:
        tongs.warn(str(exc))
        return 1
    try:
        providers = tongs.load_secret_providers(default_providers_path())
    except ValueError as exc:
        tongs.warn(str(exc))
        return 1

    volume_scope = tongs.volume_scope(
        entry["source"], org_tongs_dir=dict(layers).get(tongs.ORG),
        workspace=workspace)
    return run_trapped(lambda teardown_guard: exit_status(run_tong(
        options.tong, entry["definition"], options.args, docker=DockerCLI(),
        resolver=make_secret_resolver(providers), workspace=workspace,
        org=options.org, cwd=cwd, volume_scope=volume_scope,
        tty=sys.stdin.isatty() and sys.stdout.isatty(),
        launch_id=uuid.uuid4().hex, teardown_guard=teardown_guard,
    )))
