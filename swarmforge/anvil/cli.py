"""The launcher's options, their defaults, and the entry point that sequences a run.

`parse_args` splits the launcher's own options from the anvil command at the
first `--`. `main` discovers tong definitions across the layers it was given,
leaving out `run` tongs, gates the workspace-sourced ones on approval, refuses
a set it cannot start, and then hands the launch to the orchestrator, which
gives it its own network even with no tongs left. Every failure the launcher
reports is mapped to a process exit code here.

While the orchestrator runs, SIGHUP and SIGTERM unwind it through its teardown
the way Ctrl-C does. An `--opening-message` file is checked before anything
else, and once the launch is over it is removed if it sits in the per-user
private directory.
"""

import collections
import contextlib
import os
import signal

from swarmforge import orgs, tongs
from swarmforge.workspace import WorkspaceError

from .approval import ApprovalDenied, gate_workspace_tongs
from .docker import DockerCLI, DockerError
from .errors import OrchestrationError, TerminationSignal
from .opening import (
    OpeningMessageError,
    discard_opening_message_copy,
    opening_message_source,
)
from .orchestrate import (
    ensure_mcp_harness_supported,
    leave_out_unsourced_tongs,
    run_with_tongs,
    session_repository,
    unsupported_tong_reasons,
)
from .secretchan import SecretResolutionError


USAGE = (
    "usage: run-anvil [--user-tongs DIR] [--org-tongs DIR] "
    "[--repo-tongs DIR] [--workspace-tongs DIR] [--workspace PATH] "
    "[--approvals PATH] [--providers PATH] [--harness NAME] "
    "[--anvil-image IMAGE] [--no-prompt] [--opening-message PATH] "
    "-- <anvil command>"
)

LAYER_FLAGS = {
    "--user-tongs": tongs.USER,
    "--org-tongs": tongs.ORG,
    "--repo-tongs": tongs.REPO,
    "--workspace-tongs": tongs.WORKSPACE,
}

# `anvil_image` is what the readiness prober runs; `no_prompt` fails the gate closed.
# `tmux`/`tmux_pane` are the launcher's own `$TMUX`/`$TMUX_PANE`, None outside tmux.
# `opening_message` is the host file the anvil's harness starts with, or None.
# `swarmforge_bin` is the host path of `bin/swarmforge`, from the shim.
LauncherOptions = collections.namedtuple(
    "LauncherOptions",
    ["layer_dirs", "workspace", "approvals", "providers", "harness", "anvil_image",
     "no_prompt", "tmux", "tmux_pane", "opening_message", "swarmforge_bin", "launch_id"],
    defaults=(None, None, None, None, None),
)


class UsageError(ValueError):
    """Raised for malformed launcher arguments (reported, then exit 2)."""


def parse_args(argv, environ=None, swarmforge_bin=None):
    """Split launcher options from the anvil command at the first ``--``.

    Returns ``(options, anvil_cmd)`` where ``options`` is a ``LauncherOptions``
    (its ``layer_dirs`` ordered by canonical precedence, only the layers that
    were given) and ``anvil_cmd`` is the argv after ``--``. ``tmux`` and
    ``tmux_pane`` are read unvalidated from ``environ`` (the process environment
    by default); the orchestrator checks them. ``swarmforge_bin`` is carried
    into the options as given, and ``launch_id`` is minted fresh. Raises ``UsageError``
    if the separator is missing, the command is empty, or an option is malformed.
    """
    environ = os.environ if environ is None else environ
    paths = {}
    workspace = None
    approvals = None
    providers = None
    harness = None
    anvil_image = None
    no_prompt = False
    opening_message = None
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            anvil_cmd = list(argv[index + 1:])
            if not anvil_cmd:
                raise UsageError("missing anvil command after '--'")
            layer_dirs = [(layer, paths[layer]) for layer in tongs.LAYERS if layer in paths]
            return (
                LauncherOptions(
                    layer_dirs, workspace, approvals, providers, harness,
                    anvil_image, no_prompt,
                    environ.get("TMUX") or None, environ.get("TMUX_PANE") or None,
                    opening_message, swarmforge_bin, tongs.new_launch_id(),
                ),
                anvil_cmd,
            )
        if token in LAYER_FLAGS:
            if index + 1 >= len(argv):
                raise UsageError("%s requires a directory argument" % token)
            paths[LAYER_FLAGS[token]] = argv[index + 1]
            index += 2
            continue
        if token == "--workspace":
            if index + 1 >= len(argv):
                raise UsageError("--workspace requires a path argument")
            workspace = argv[index + 1]
            index += 2
            continue
        if token == "--approvals":
            if index + 1 >= len(argv):
                raise UsageError("--approvals requires a path argument")
            approvals = argv[index + 1]
            index += 2
            continue
        if token == "--providers":
            if index + 1 >= len(argv):
                raise UsageError("--providers requires a path argument")
            providers = argv[index + 1]
            index += 2
            continue
        if token == "--harness":
            if index + 1 >= len(argv):
                raise UsageError("--harness requires a name argument")
            harness = argv[index + 1]
            index += 2
            continue
        if token == "--anvil-image":
            if index + 1 >= len(argv):
                raise UsageError("--anvil-image requires an image argument")
            anvil_image = argv[index + 1]
            index += 2
            continue
        if token == "--no-prompt":
            no_prompt = True
            index += 1
            continue
        if token == "--opening-message":
            if index + 1 >= len(argv):
                raise UsageError("--opening-message requires a path argument")
            opening_message = argv[index + 1]
            index += 2
            continue
        raise UsageError("unexpected argument %r" % token)
    raise UsageError("missing '--' separating launcher options from the anvil command")


def default_approvals_path():
    """Path to the approvals store in the user layer when none is passed.

    Under `orgs.user_assets_dir`, so the launcher and Make agree on where
    approvals live even if Make does not pass `--approvals` explicitly.
    """
    return os.path.join(orgs.user_assets_dir(), "approvals.json")


def default_providers_path():
    """Path to the secret-provider table in the user layer when none is passed.

    Under `orgs.user_assets_dir`, so the launcher finds `secret-providers.yaml`
    even if Make does not pass `--providers` explicitly. A missing file means no
    providers configured, which only matters if a tong actually references a
    secret.
    """
    return os.path.join(orgs.user_assets_dir(), "secret-providers.yaml")


def discover_tongs(layer_dirs):
    """The tongs an anvil launch starts, merged across the given layers ({} when none).

    `run` tongs are dropped here, before the approval gate and validation, since
    a launch never starts one: a broken or unapproved one cannot stop it either.
    """
    started, _ = tongs.discover_split(layer_dirs)
    return started


_TERMINATION_SIGNALS = (signal.SIGHUP, signal.SIGTERM)


class _TerminationTrap:
    """SIGHUP/SIGTERM handler that raises `TerminationSignal`, or only records it.

    Only the first signal is kept in `received`; later ones are dropped. It
    raises unless `deferred` is entering or leaving, when it is only recorded
    for `run_trapped` to turn into the exit status. SIGINT is left alone.
    """

    def __init__(self):
        self.received = None
        self._deferring = False

    def handle(self, signum, frame):
        if self.received is not None:
            return
        self.received = signum
        if not self._deferring:
            raise TerminationSignal(signum)

    @contextlib.contextmanager
    def deferred(self):
        """Teardown guard: ignore SIGHUP/SIGTERM until the block has finished.

        Ignored rather than blocked, because teardown's `docker` children
        inherit it: a Go program clears an inherited signal mask but keeps an
        inherited SIGHUP ignore, so a later hangup cannot cut a `docker rm`
        short. Go does not keep SIGTERM ignored. A signal ignored here is lost.
        """
        self._deferring = True
        trapped = [s for s in _TERMINATION_SIGNALS if signal.getsignal(s) == self.handle]
        try:
            for signum in trapped:
                signal.signal(signum, signal.SIG_IGN)
            yield
        finally:
            for signum in trapped:
                signal.signal(signum, self.handle)
            self._deferring = False


@contextlib.contextmanager
def _termination_signals_raise():
    """Install a `_TerminationTrap` on SIGHUP/SIGTERM for the duration; yields it.

    Python's default action for both skips every `finally`, where the
    orchestrator tears down. A signal ignored on entry (`nohup`) stays ignored,
    and the previous handlers are put back on the way out.
    """
    trap = _TerminationTrap()
    previous = {}
    try:
        for signum in _TERMINATION_SIGNALS:
            handler = signal.getsignal(signum)
            if handler is signal.SIG_IGN:
                continue
            previous[signum] = handler
            signal.signal(signum, trap.handle)
        yield trap
    finally:
        for signum, handler in previous.items():
            # None means a handler installed outside Python; the default is the best match.
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)


def run_trapped(start):
    """Call `start(teardown_guard)` and map how it ends to an exit code.

    SIGHUP/SIGTERM unwind `start` through its teardown (see
    `_termination_signals_raise`); `teardown_guard` is the trap's `deferred`.
    Its return value is the exit code; a trapped signal gives 128 + signum,
    Ctrl-C gives 130 even if a signal followed, and an `OrchestrationError`,
    `DockerError` or `SecretResolutionError` is reported in one line and gives
    1, or the signal's code if one arrived first.
    """
    # Outermost, so a signal landing in an except clause is caught too.
    try:
        with _termination_signals_raise() as trap:
            try:
                rc = start(trap.deferred)
            except (OrchestrationError, DockerError, SecretResolutionError) as exc:
                # Nothing written after a hangup: the terminal may be gone.
                if trap.received is not None:
                    return 128 + trap.received
                tongs.warn(str(exc))
                return 1
            except KeyboardInterrupt:
                return 130
            if trap.received is not None:
                return 128 + trap.received
            return rc
    except TerminationSignal as exc:
        return 128 + exc.signum


def main(argv, swarmforge_bin=None):
    try:
        opts, anvil_cmd = parse_args(argv, swarmforge_bin=swarmforge_bin)
    except UsageError as exc:
        tongs.warn(str(exc))
        tongs.warn(USAGE)
        return 2
    try:
        return _launch(opts, anvil_cmd)
    finally:
        # Reached on a refusal, a normal exit, and the unwinding `run_trapped` does.
        discard_opening_message_copy(opts.opening_message)


def _launch(opts, anvil_cmd):
    """Everything `main` does once the arguments parse; returns the exit code."""
    if opts.opening_message:
        try:
            opts = opts._replace(
                opening_message=opening_message_source(opts.opening_message))
        except OpeningMessageError as exc:
            tongs.warn(str(exc))
            return 1

    merged = discover_tongs(opts.layer_dirs)
    # Reports exist only for a `plan` that is no repository; git-guard printed them.
    reports = []
    try:
        _, missing, _ = session_repository(opts.workspace, os.environ,
                                           warn=reports.append)
    except WorkspaceError as exc:
        tongs.warn(str(exc))
        return 1
    merged, left_out = leave_out_unsourced_tongs(merged, missing)
    if missing and (left_out or not reports):
        tongs.warn(missing)
    for reason in left_out:
        tongs.warn(reason)

    # Gated first: an unapproved or declined workspace tong stops the launch.
    try:
        gate_workspace_tongs(
            merged,
            opts.workspace,
            opts.approvals or default_approvals_path(),
            prompt=not opts.no_prompt,
        )
    except ApprovalDenied as exc:
        tongs.warn(str(exc))
        return 1

    # Validate before touching docker: a bad definition must not fail mid-orchestration.
    errors = tongs.validate_tongs(merged)
    if errors:
        for error in errors:
            tongs.warn(error)
        return 1

    unsupported = unsupported_tong_reasons(merged)
    if unsupported:
        for reason in unsupported:
            tongs.warn(reason)
        return 1

    # A shared alias makes DNS -- and so readiness, env, and MCP wiring -- nondeterministic.
    collisions = tongs.alias_collisions(merged)
    if collisions:
        for alias, names in sorted(collisions.items()):
            tongs.warn(
                "tongs %s all resolve to network alias '%s'; rename or set a "
                "distinct interface.name" % (", ".join(names), alias)
            )
        return 1

    try:
        ensure_mcp_harness_supported(merged, opts.harness)
    except OrchestrationError as exc:
        tongs.warn(str(exc))
        return 1

    # A malformed table stops a launch with tongs; a missing one is fine until a secret is used.
    providers = {}
    if merged:
        try:
            providers = tongs.load_secret_providers(opts.providers or default_providers_path())
        except ValueError as exc:
            tongs.warn(str(exc))
            return 1

    return run_trapped(lambda teardown_guard: run_with_tongs(
        merged, anvil_cmd, opts, docker=DockerCLI(), providers=providers,
        teardown_guard=teardown_guard,
    ))
