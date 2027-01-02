"""The docker names and command lines the launcher builds.

Turns a validated definition (plus the env, secret and network plans the rest of
the package produces) into the concrete argv for a tong -- `docker run -d` for a
sidecar, `docker create` for one started attached in the foreground -- and
rewrites the anvil's own argv so it reaches those tongs. The builders are pure --
they return argv lists and run no docker -- so the exact flags can be unit-tested;
`swarmforge.anvil` owns the side-effectful execution.
"""

import os
import uuid

from swarmforge.names import canonical_path, dir_hint, join_tokens, path_token

from .mcp import _is_network_facing, _ordered_aliases
from .model import (
    BIN_HOST_ENV,
    LABEL_CONFIG_HASH,
    LABEL_RUN_LAUNCH,
    LABEL_SESSION_HANDLE,
    LABEL_SESSION_LAUNCH,
    LABEL_TONG_NAME,
    REPOSITORY_HOST_ENV,
    SESSION_HANDLE_ENV,
    SOCKET_MOUNT,
    TMUX_MOUNT,
    WORKSPACE_HOST_ENV,
    parse_gpus,
    runs_as_host_user,
)
from .mounts import (
    DEFAULT_DOCKER_SOCKET,
    TMUX_LAUNCHER_ENV,
    mounts_word,
    tong_mount_specs,
)
from .secrets import SECRET_FIFO_TMPFS, declared_run_override


SHARED_CONTAINER_PREFIX = "swarmforge-shared"

SHARED_NETWORK_PREFIX = "swarmforge-shared-net"

RUN_CONTAINER_PREFIX = "swarmforge-run"

LAUNCH_ID_LENGTH = 8


def org_scope_token(org_tongs_dir):
    """Stable short token identifying one org by its tongs directory.

    A `shared` tong owned by the org layer must be partitioned per org: two orgs
    that ship the same tong (same filename, same `interface.name`) but different
    credentials would otherwise collide on one daemon-global container name --
    each launch tearing the other's container down -- and sit reachable side by
    side on the unscoped shared network. The token scopes both the container name and
    the isolating network so neither collides across orgs.

    Derived from the absolute org-tongs directory path, so every launch pointed
    at the same org (e.g. different repos under one org) shares a token while
    different orgs differ. The readable hint comes from the org root (the parent
    of `.swarmforge/`), not the tongs directory, whose basename is `tongs` for
    every org. Returns None when no org layer path is given, leaving a launch
    with no org tongs on today's global, unscoped naming.
    """
    if not org_tongs_dir:
        return None
    canonical = canonical_path(org_tongs_dir)
    org_root = os.path.dirname(os.path.dirname(canonical))
    return path_token(canonical, dir_hint(org_root))


def shared_container_name(name, scope=None):
    """Stable container name for a `shared` tong (session-independent).

    Sanitized to the characters docker permits in a container name and prefixed
    so the container is recognizable as a Swarmforge-managed shared tong. An
    optional `scope` token (see `org_scope_token`) partitions otherwise
    identically-named shared tongs owned by different scopes -- so two orgs
    shipping the same tong do not collide on one daemon-global container name.
    """
    return join_tokens(SHARED_CONTAINER_PREFIX, scope, name)


def shared_network_name(scope=None):
    """Swarmforge-owned docker network that is the home of `shared` tongs.

    Every unscoped `shared` tong lives on the one network named
    `SHARED_NETWORK_PREFIX`, which no anvil joins; the launcher connects each
    into the anvil's own network instead. A scoped one lives on its scope's own
    network, which only the matching scope's anvil joins -- so another scope's
    anvil has no interface on it and cannot reach the tong even by dialing a raw
    IP. The scope token (see `org_scope_token`) keeps two orgs' networks distinct.
    """
    return "%s-%s" % (SHARED_NETWORK_PREFIX, scope) if scope else SHARED_NETWORK_PREFIX


def new_launch_id():
    """A fresh id for one anvil launch, which its session names and labels carry.

    Hex, and `LAUNCH_ID_LENGTH` long so a session tong's container name stays
    within the DNS label budget `swarmforge.names` sets.
    """
    return uuid.uuid4().hex[:LAUNCH_ID_LENGTH]


def session_label_flags(session_id, launch_id):
    """`--label` options setting `LABEL_SESSION_HANDLE` and `LABEL_SESSION_LAUNCH`."""
    return [
        "--label", "%s=%s" % (LABEL_SESSION_HANDLE, session_id),
        "--label", "%s=%s" % (LABEL_SESSION_LAUNCH, launch_id),
    ]


def session_container_name(session_id, name, launch_id):
    """Container name for a `session` tong: `<handle>-<launch_id>-<tong>`.

    Carries the session handle (the anvil container name, which identifies one
    project directory -- see `swarmforge.names`) and the launch id, so neither
    concurrent sessions nor two launches of one handle collide on a container
    name, while the tong's canonical alias -- not this name -- is what the
    anvil dials.
    """
    return join_tokens(session_id, launch_id, name)


def run_container_name(name, launch_id):
    """Container name for one foreground launch of a `run` tong.

    Carries `launch_id` so two runs of the same tong never collide on a name.
    """
    return join_tokens(RUN_CONTAINER_PREFIX, name, launch_id)


def tong_resource_flags(defn):
    """docker resource flags from a tong's `resources:` block.

    v1 understands `memory` (mapped to `--memory`) and `gpus` (mapped to `--gpus`
    verbatim once `parse_gpus` accepts it: `all`, a count, or a device
    selector). Unknown keys are ignored for forward compatibility. Raises
    `ValueError` if `resources` is present but not a mapping, or if `gpus` is
    not a request `parse_gpus` accepts.
    """
    resources = defn.get("resources")
    if resources is None:
        return []
    if not isinstance(resources, dict):
        raise ValueError("'resources' must be a mapping")
    flags = []
    memory = resources.get("memory")
    if memory is not None:
        flags += ["--memory", str(memory)]
    gpus = parse_gpus(resources.get("gpus"))
    if gpus is not None:
        flags += ["--gpus", gpus]
    return flags


def tong_run_argv(
    name,
    defn,
    container_name,
    network,
    alias,
    env=None,
    label_hash=None,
    workspace=None,
    socket_path=DEFAULT_DOCKER_SOCKET,
    secret_channel=False,
    entrypoint=None,
    command=None,
    extra_mount_specs=None,
    volume_scope=None,
    tmux_server=None,
    session_handle=None,
    swarmforge_bin=None,
    repository_root=None,
    attach=None,
    run_launch_id=None,
    workdir=None,
    host_user=None,
    label_flags=(),
):
    """Full argv that creates one tong container: detached, or to start attached.

    Assumes a validated definition. The container is detached (the launcher
    manages its lifecycle explicitly rather than tying it to the launcher's tty),
    named `container_name`, joined to `network` under `alias` -- plus any extra
    `interface.aliases` the definition declares -- as `--network-alias` flags (only
    for network-facing tongs; `volume`/`none` tongs need no DNS name), and stamped
    with the tong-name and config-hash labels so a later launch can detect a stale
    `shared` container. `env` (the tong's plain,
    non-secret values from `plan_tong_secrets`) is passed as `-e` in sorted order;
    resolved secret values never appear here -- they arrive over the in-container
    FIFO instead.
    A `session` tong that mounts `docker-socket` (a broker) or `tmux-socket` also
    receives `SWARMFORGE_WORKSPACE_HOST_PATH` so the workers it spawns can be
    given the session workspace, over any value the definition sets (validation
    refuses it there). A `shared` tong does not get it -- its container is reused
    across sessions, so a per-session workspace path would be stale (and a leak)
    for later ones.

    Only a `tmux-socket` tong uses `tmux_server` (from `resolve_tmux_server`),
    `session_handle`, `swarmforge_bin` (the host path of `bin/swarmforge`) and
    `repository_root` (the clone or project root the session runs at, else None), as its
    mount source and its `TMUX_LAUNCHER_ENV`. Those describe a host and session
    the definition cannot know, so its own values for those names are dropped,
    even where the launcher has none to give.
    Raises `ValueError` for any mount `tong_mount_specs` refuses, including a
    `tmux-socket` mount with no `tmux_server`.

    When the tong has secret env, the launcher passes `secret_channel=True` (which
    mounts a tmpfs at `SECRET_FIFO_DIR` for the wrapper's FIFO), `entrypoint`
    (`/bin/sh`), and `command` (the wrapper that creates and reads the FIFO, then
    execs the image's real argv) -- see
    `secret_inject_argv`. With no secrets all three are omitted; the tong's declared
    `entrypoint:`/`command:` are then applied as ordinary docker overrides (via
    `declared_run_override`) so a secret-free tong still honors them, falling back
    to the image's own entrypoint/command when it declares neither. `mounts:` magic
    words and `resources:` are appended, then the image, then the trailing argv.

    `extra_mount_specs` are fully-formed `-v` values the orchestrator computed
    outside the definition (today the git-dir mounts that ride along with a
    `workspace` mount -- see swarmforge.anvil); they are appended after the
    definition's own mounts, mirroring how the Makefile orders the anvil's.

    `volume_scope` names the tong's `volume:` mounts (see `volume_scope`).

    With `attach` unset the argv is `docker run -d`. `attach` of `"i"` or
    `"it"` builds `docker create -i`/`-it` instead, for a container started
    attached; any other value is a `ValueError`. `run_launch_id` labels the
    container with `LABEL_RUN_LAUNCH` and `workdir` is its `-w`.
    `label_flags` are further `--label` options, a `session` tong's
    `session_label_flags`.

    A `user: host` tong runs as `host_user`, from
    `swarmforge.anvil.resolve_host_user`; None passes no `--user`.
    """
    if entrypoint is None and command is None:
        entrypoint, command = declared_run_override(defn)
    command = list(command or [])
    if attach is None:
        argv = ["docker", "run", "-d"]
    elif attach in ("i", "it"):
        argv = ["docker", "create", "-" + attach]
    else:
        raise ValueError("attach must be 'i' or 'it', not %r" % (attach,))
    argv += ["--name", container_name]
    if network:
        argv += ["--network", network]
    if alias and _is_network_facing(defn):
        for dns_name in _ordered_aliases(alias, defn):
            argv += ["--network-alias", dns_name]
    if entrypoint:
        argv += ["--entrypoint", entrypoint]
    argv += ["--label", "%s=%s" % (LABEL_TONG_NAME, name)]
    if label_hash:
        argv += ["--label", "%s=%s" % (LABEL_CONFIG_HASH, label_hash)]
    if run_launch_id:
        argv += ["--label", "%s=%s" % (LABEL_RUN_LAUNCH, run_launch_id)]
    argv += list(label_flags)
    if workdir:
        argv += ["-w", workdir]
    if host_user and runs_as_host_user(defn):
        argv += ["--user", host_user]
    if secret_channel:
        argv += ["--tmpfs", SECRET_FIFO_TMPFS]
    effective_env = dict(env or {})
    mounts_tmux = mounts_word(defn, TMUX_MOUNT)
    if mounts_tmux and tmux_server:
        launcher_env = dict(tmux_server.env, **{
            SESSION_HANDLE_ENV: session_handle,
            BIN_HOST_ENV: swarmforge_bin,
            REPOSITORY_HOST_ENV: repository_root,
        })
        for key in TMUX_LAUNCHER_ENV:
            effective_env.pop(key, None)
            if launcher_env.get(key):
                effective_env[key] = launcher_env[key]
    has_socket = mounts_tmux or mounts_word(defn, SOCKET_MOUNT)
    if workspace and has_socket and defn.get("lifecycle") == "session":
        effective_env[WORKSPACE_HOST_ENV] = workspace
    for key in sorted(effective_env):
        argv += ["-e", "%s=%s" % (key, effective_env[key])]
    tmux_socket_dir = tmux_server.host_dir if tmux_server else None
    for spec in tong_mount_specs(defn, workspace, socket_path=socket_path,
                                 tong_name=name, volume_scope=volume_scope,
                                 extra_mount_specs=extra_mount_specs or (),
                                 tmux_socket_dir=tmux_socket_dir):
        argv += ["-v", spec]
    for spec in extra_mount_specs or []:
        argv += ["-v", spec]
    argv += tong_resource_flags(defn)
    argv.append(defn["image"])
    argv += list(command)
    return argv


_ANVIL_DOCKER_VALUE_FLAGS = frozenset({
    "--name", "--network", "--tmpfs", "--env-file", "-e", "-v", "-w",
})


def _docker_option_end_index(argv):
    """Index of the image token, so scans ignore harness args after it.

    This only needs to understand the docker-run flags emitted by the Makefile
    wrapper; unknown options are treated as valueless rather than attempting to
    be a complete Docker CLI parser.
    """
    index = _docker_run_index(argv)
    while index < len(argv):
        token = argv[index]
        if token == "--":
            return min(index + 1, len(argv))
        if not token.startswith("-") or token == "-":
            return index
        option, sep, _ = token.partition("=")
        index += 1
        if not sep and option in _ANVIL_DOCKER_VALUE_FLAGS:
            index += 1
    return len(argv)


def anvil_option_value(argv, flag):
    """Value of a `--flag value` or `--flag=value` option in an argv, or None.

    Used to read the anvil's `--name` (the per-session handle) and `--network`
    out of the docker-run argv the Makefile hands the launcher. Only the docker
    options before the image are scanned, so a same-named harness argument after
    the image is not mistaken for a docker option.
    """
    start = _docker_run_index(argv)
    end = _docker_option_end_index(argv)
    prefix = flag + "="
    for index in range(start, end):
        token = argv[index]
        if token == flag and index + 1 < len(argv):
            return argv[index + 1]
        if token.startswith(prefix):
            return token[len(prefix):]
    return None


def _docker_run_index(argv):
    """Index just after the `run` (or `create`) subcommand token.

    Injected options precede the image, so this is where the launcher splices
    them in. Raises `ValueError` if the argv is not a docker run/create command.
    """
    for index, token in enumerate(argv):
        if token in ("run", "create"):
            return index + 1
    raise ValueError("anvil argv is not a 'docker run' command: %r" % (argv,))


def _replace_network(argv, network):
    out = list(argv)
    end = _docker_option_end_index(out)
    for index in range(_docker_run_index(out), end):
        token = out[index]
        if token == "--network" and index + 1 < len(out):
            out[index + 1] = network
            return out
        if token.startswith("--network="):
            out[index] = "--network=" + network
            return out
    insert_at = _docker_run_index(out)
    return out[:insert_at] + ["--network", network] + out[insert_at:]


def to_create_argv(anvil_argv):
    """Rewrite a `docker run ...` argv into the equivalent `docker create ...`.

    `docker run` attaches only one network when it creates the container, so the
    anvil is instead created on its per-session network, connected to any extra
    networks (such as the pre-existing `NETWORK=` network), then started. Only
    the `run` subcommand token is swapped for
    `create`; every other token (flags, image, harness args) is preserved, so the
    created container is byte-for-byte what `docker run` would have made. Returns a
    new argv (the input is never mutated). Raises `ValueError` if the argv is not a
    docker run/create command.
    """
    out = list(anvil_argv)
    # _docker_run_index points past the subcommand, so -1 is the token to rewrite.
    out[_docker_run_index(out) - 1] = "create"
    return out


def inject_anvil_argv(anvil_argv, network=None, pre_image_args=(), post_image_args=()):
    """Rewrite the anvil's docker-run argv to reach the discovered tongs.

    Returns a new argv (the input is never mutated):

      * `network`         -- replaces the existing `--network` value (or inserts
                             one) so the anvil joins the network the tongs are on.
      * `pre_image_args`  -- options spliced in right after the `run` subcommand,
                             before the image: injected `-e`/`-v` for `port`/
                             `volume` tongs and the OpenCode MCP fragment mount.
      * `post_image_args` -- appended after everything, i.e. passed to the harness
                             binary: Claude's `--mcp-config <path>`.

    With all arguments empty/None the argv is returned unchanged.
    """
    argv = list(anvil_argv)
    if network:
        argv = _replace_network(argv, network)
    if pre_image_args:
        insert_at = _docker_run_index(argv)
        argv = argv[:insert_at] + list(pre_image_args) + argv[insert_at:]
    if post_image_args:
        argv = argv + list(post_image_args)
    return argv
