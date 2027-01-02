"""Host-side launcher that wraps an anvil (harness container) run.

The Makefile resolves the docker-run argv for an anvil (`run_opencode` /
`run_claude`) and the host paths of the four tong definition layers, then
delegates the actual launch to this package:

    run-anvil [--user-tongs DIR] [--org-tongs DIR] [--repo-tongs DIR]
              [--workspace-tongs DIR] [--workspace PATH] [--approvals PATH]
              [--anvil-image IMAGE] [--no-prompt] [--opening-message PATH]
              -- docker run -it --rm ... <image> ...

Tongs are sibling containers that must be orchestrated from the host (they are
started alongside the anvil, not from inside it), which is why this wrapper sits
between Make and `docker run`. It discovers tong definitions across the four
layers using the pure core in `swarmforge.tongs`, then runs the anvil.

Package layout
--------------
One module per concern, in the order a launch passes through them:

    cli         options, their defaults, and the entry point that sequences a run
    opening     mounting the opening message file, and removing a private one after
    approval    the first-run gate for workspace-sourced tongs
    secretchan  resolving secret references, and the channel that delivers them
    docker      the one seam every docker invocation goes through
    readiness   waiting for a started tong to report ready
    orchestrate starting the tongs, running the anvil, tearing down after it,
                and running a `run` tong in the foreground
    errors      the failures and interruptions raised from more than one of the above

Every public name is re-exported below, so a caller imports `swarmforge.anvil`
and never has to know which module a function sits in; a module's own private
helpers stay on it. Each re-export is a fresh binding rather than an alias, so
anything that redirects a name -- a test replacing a function with a fake --
has to redirect it on the module that owns it, not on this one.

Tong lifecycles
---------------
When a tong is discovered, the launcher starts it before the anvil, waits for it
to report ready, makes it reachable from the anvil, then runs the anvil in the
foreground. Every launch gets its own per-session network, which the anvil
runs on (also joining the base `NETWORK=` network when one is given). A `session`
tong is per-session: it starts on that network under its canonical aliases. A
`shared` tong is one long-lived container keyed by a stable name, living on a
Swarmforge-owned home network: a running one on that network whose config-hash
label still matches is reused untouched, a missing/stopped/stale one is
(re)started there, and it is left running afterwards. An unscoped one is
connected into each launch's network under its aliases; an org's is reached only
on its org's network, which the anvil joins. On exit -- including SIGINT,
SIGHUP, and SIGTERM -- the `session` tongs and the per-session network are torn
down (and the connected `shared` tongs disconnected) while the long-lived
`shared` tongs keep running. A
`port` tong's reachability is injected into the anvil as environment; an `mcp`
tong's as generated MCP config (see "MCP config"); a `none` tong has no
anvil-facing surface. A `run` tong is never started beside an anvil:
`run_tong` runs one on its own, attached to the terminal, passes its exit code
through, and removes its container afterwards.

A tong's secret references are resolved on the host (see "Secret delivery") and
handed to the tong as environment, so the launcher starts `shared` and `session`
tongs reached over the network (`mcp`/`port`) or with no anvil-facing surface
(`none`), with or without secrets. A `volume` interface, or a `shared` tong that
mounts the workspace or the tmux socket, is refused with a clear message rather
than started half-wired.

MCP config
----------
An `mcp` tong is an HTTP MCP server reachable at its canonical alias on the
network the anvil reaches it on. The launcher shapes the discovered `mcp` tongs into the
fragment the harness's spec declares, writes it to a host temp file mounted
read-only into the anvil, and points the harness at it by the spec's delivery:
for a harness delivering by `SWARMFORGE_TONG_MCP_FILE` the container's config
driver merges the fragment into its config (OpenCode's `opencode.json` `mcp`
entries, the managed `[mcp_servers]` block for Grok Build and Codex CLI),
while Claude Code is passed `--mcp-config <path>`. With no `mcp` tongs
nothing is written, mounted, or appended, so the anvil argv is unchanged.

Secret delivery
---------------
A tong's `env:` values may carry `${secret:<provider>:<ref>}` references. The
launcher resolves them on the host by shelling out to the provider CLIs declared
in the user-layer table passed as `--providers` (defaulting to
`~/.swarmforge/secret-providers.yaml`), so interactive unlocks happen in the
user's terminal before the anvil starts. A resolved secret is never passed to a
tong as a docker `-e` env var (anything holding the docker socket could read it
back via `docker inspect`), never a command-line argument, and never written to
disk. Instead the launcher overrides the tong's entrypoint with a `/bin/sh`
wrapper that creates a FIFO on a tmpfs inside the container, reads it, exports
each `NAME=value` into its environment, then execs the image's real
entrypoint+command (looked up via `docker inspect`, or declared as
`entrypoint:`/`command:` on the tong). The launcher streams the resolved values
into that FIFO over `docker exec -i` stdin, so the secrets reach the real
process as ordinary environment variables -- present before it starts, since the
wrapper blocks on the FIFO until delivery -- while the bytes only ever live in
docker's API stream and the container kernel's pipe buffer. Because nothing in
the path crosses the host filesystem boundary, delivery works the same under
Docker Desktop's VM (macOS/Windows) as on native Linux. A tong with secret env
therefore needs `/bin/sh`, `mkfifo`, `cat`, and `rm` in its image; one without
secrets runs its image entrypoint unchanged.

First-run approval
------------------
The user, org, and Swarmforge-repo layers are installed deliberately and are
trusted. The workspace is any repo you happened to clone, so a workspace-sourced
tong -- which may request secrets, host mounts, the docker socket, the
launcher's tmux server, or host GPUs -- is gated: before the anvil starts, the
launcher prints the privilege summary and asks the user to approve it.
`gate_workspace_tongs` says what an approval is keyed by; it persists in the
user-layer store passed as `--approvals`. The scripted `--no-prompt` mode
fails closed (refusing the run) rather than auto-approving an unapproved tong.

Launches without tongs
----------------------
With **no tong definitions discovered across all four layers**, the launch
still goes through the orchestrator, so the anvil gets its own per-session
network, which no other anvil joins. Discovery is empty, the approval gate
sees nothing to gate, the secret provider table is never read, and the anvil
argv (everything after `--`) is forwarded unchanged apart from its
`--network`. The anvil keeps the controlling tty, and the network is removed
on every exit the teardown covers.
"""

from .approval import (
    ApprovalDenied,
    approval_key,
    gate_workspace_tongs,
    render_privilege_summary,
)
from .cli import (
    LAYER_FLAGS,
    USAGE,
    LauncherOptions,
    UsageError,
    default_approvals_path,
    default_providers_path,
    discover_tongs,
    main,
    parse_args,
    run_trapped,
)
from .docker import DockerCLI, DockerError
from .errors import OrchestrationError, TerminationSignal
from .opening import (
    OPENING_MESSAGE_CONTAINER_PATH,
    OpeningMessageError,
    check_opening_message,
    discard_opening_message_copy,
    opening_message_args,
    opening_message_dir,
    opening_message_source,
    read_opening_message_file,
    take_opening_message_copy,
    write_opening_message_copy,
)
from .orchestrate import (
    MCP_CONFIG_CONTAINER_PATH,
    MCP_FILE_ENV,
    check_tmux_socket_dir,
    ensure_mcp_harness_supported,
    leave_out_unsourced_tongs,
    resolve_host_user,
    run_tong,
    run_with_tongs,
    session_repository,
    session_source,
    unsupported_tong_reasons,
)
from .readiness import explain_unready, wait_ready
from .secretchan import (
    SecretChannel,
    SecretResolutionError,
    make_secret_resolver,
)

__all__ = [
    "ApprovalDenied",
    "approval_key",
    "gate_workspace_tongs",
    "render_privilege_summary",
    "LAYER_FLAGS",
    "USAGE",
    "LauncherOptions",
    "UsageError",
    "default_approvals_path",
    "default_providers_path",
    "discover_tongs",
    "main",
    "parse_args",
    "run_trapped",
    "DockerCLI",
    "DockerError",
    "OrchestrationError",
    "TerminationSignal",
    "OPENING_MESSAGE_CONTAINER_PATH",
    "OpeningMessageError",
    "check_opening_message",
    "discard_opening_message_copy",
    "opening_message_args",
    "opening_message_dir",
    "opening_message_source",
    "read_opening_message_file",
    "take_opening_message_copy",
    "write_opening_message_copy",
    "MCP_CONFIG_CONTAINER_PATH",
    "MCP_FILE_ENV",
    "check_tmux_socket_dir",
    "ensure_mcp_harness_supported",
    "leave_out_unsourced_tongs",
    "resolve_host_user",
    "run_tong",
    "run_with_tongs",
    "session_repository",
    "session_source",
    "unsupported_tong_reasons",
    "explain_unready",
    "wait_ready",
    "SecretChannel",
    "SecretResolutionError",
    "make_secret_resolver",
]
