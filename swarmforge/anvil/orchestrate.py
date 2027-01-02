"""Starting the discovered tongs, running the anvil, and tearing down after it.

The policy layer of the launcher: what to start, in what order, on which
network, what to inject into the anvil argv, and what to remove on the way out.
It drives the docker seam and the secret channel rather than talking to either
directly, so the whole sequence can be unit-tested against a fake docker and a
fake channel.

A `shared` tong is one long-lived container reused across sessions while its
config hash still matches; a `session` tong lives and dies with the anvil, on a
per-session network torn down with it. Reachability is spliced into the anvil
argv before it runs: `port` env vars, and for `mcp` tongs the generated
per-harness config. A launch with no tongs still gets its per-session network,
so no two anvils share one. `run_tong` runs a `run` tong instead of an anvil:
one container in the foreground, removed when it exits.
"""

import collections
import contextlib
import json
import os
import posixpath
import shutil
import stat
import tempfile
import time

from swarmforge import tongs
from swarmforge import gitguard
from swarmforge import harness as harnesses
from swarmforge.harness.spec import WORKSPACE_REPOS_ENV, provided
from swarmforge.workspace import Kind
from swarmforge.workspace import resolve as resolve_workspace

from .docker import DockerError
from .errors import OrchestrationError
from .opening import opening_message_args
from .readiness import explain_unready, wait_ready
from .secretchan import DELIVERY_TIMEOUT_S, SecretChannel, make_secret_resolver


def _workspace_git_dir_specs(defn, workspace, warn=None, repos=()):
    """Git-dir mounts a workspace-mounting tong needs beyond the workspace bind.

    The anvil's workspace bind is always paired with the mounts
    `gitguard.build_mounts` works out: read-only guards over the config and
    hooks the *host's* git obeys, and -- when the workspace is a linked worktree
    or another checkout whose git dir lives outside it -- that git dir at its
    own absolute path, which is where the checkout's `.git` pointer file says to
    look. A tong that mounts the workspace needs the same set, or git inside it
    cannot resolve a worktree checkout at all ("fatal: not a git repository").
    The guard maps workspace-internal paths below every destination the
    definition mounts the workspace at. A tong keeps the host's worktree
    registration, since no harness resolves a project root inside one.

    When every workspace mount is read-only, the extra mounts are forced
    read-only too: build_mounts emits the git-dir binds writable (the anvil's
    workspace is writable), and left as-is they would open a write path a
    `workspace:ro` definition never asked for. `repos`, a project workspace's
    `(name, checkout)` pairs, are guarded as the anvil's are.

    Empty when the tong does not mount the workspace, no workspace path is
    known, or the workspace is not a git checkout and `repos` is empty. Raises `ValueError` for a
    malformed `mounts:` entry, like the argv builder, and `gitguard.GuardError`
    for a project workspace's root `.git` the guard cannot use.
    """
    if not workspace:
        return []
    placements = tongs.workspace_mount_placements(defn)
    if not placements:
        return []
    specs = gitguard.build_mounts(
        workspace, [destination for destination, _ in placements], warn=warn,
        repos=tuple(checkout for _, checkout in repos))
    if all(mode == "ro" for _, mode in placements):
        specs = [spec if spec.endswith(":ro") else spec + ":ro" for spec in specs]
    return specs


SessionSource = collections.namedtuple("SessionSource", "source missing root repos")


def session_source(workspace, env, org=None, warn=None):
    """`SessionSource(source, missing, root, repos)` for the tongs of a session at `workspace`.

    `source` is the host directory a tong's `workspace` mount binds:
    `workspace` itself anywhere but a clone or project root, and there the repository
    `swarmforge.workspace.resolve` gives with `env` and `org`; in a project
    workspace, its root. `root` is None, or at a clone root
    the layout's root with its symlinks resolved. `missing` is None, or at a
    clone or project root with no repository, why no tong can mount one: with the
    command that adds `plan` when there is none, else naming the `plan` that
    is not a repository of its own. `warn` gets the guard's reports only
    then, so no other workspace hears from it here. `repos` holds a project
    workspace's repos as the resolver names them, `(name, checkout)`, and is
    empty everywhere else.
    """
    if not workspace:
        return SessionSource(workspace, None, None, ())
    reports = []
    resolved = resolve_workspace(workspace, env, org, reports.append)
    if resolved.kind is Kind.PROJECT_WORKSPACE:
        return SessionSource(resolved.root, None, None, tuple(
            (name, os.path.realpath(path)) for name, path, _ in resolved.repos))
    return SessionSource(*_repository_source(workspace, resolved, reports, warn), ())


def _repository_source(workspace, resolved, reports, warn):
    """`session_source`'s `(source, missing, root)` anywhere but a project workspace."""
    if not resolved.read_only:
        return workspace, None, None
    root = os.path.realpath(resolved.root)
    clone_root = root if resolved.kind is Kind.CLONE_ROOT else None
    if resolved.repository:
        return resolved.repository, None, clone_root
    for report in reports if warn else ():
        warn(report)
    plan = os.path.join(root, gitguard.PLAN)
    if os.path.lexists(plan):
        return None, ("%s is not a repository of its own, so no tong can "
                      "mount the workspace" % plan), clone_root
    return None, (
        "%s has no %s repository, so no tong can mount the workspace; add "
        "one there with `mkdir %s && git -C %s init`"
        % (root, gitguard.PLAN, gitguard.PLAN, gitguard.PLAN)), clone_root


def _needs_project_mode(defn, repos):
    """Whether `repos` are a project workspace's and `defn` does not declare project mode.

    Such a tong is handed no workspace path, and one that mounts the
    workspace is left out, so none reads the workspace as one repository.
    """
    return bool(repos) and not tongs.declares_project_mode(defn)


def _tong_workspace(defn, session):
    """`(workspace, repos)` a tong of `session` is handed."""
    if _needs_project_mode(defn, session.repos):
        return None, ()
    return session.source, session.repos


def _workspace_repos_env(repos, place):
    """`WORKSPACE_REPOS_ENV` naming each `(name, checkout)` of `repos` at `place(checkout)`."""
    return {WORKSPACE_REPOS_ENV: json.dumps(
        [{"name": name, "path": place(checkout)} for name, checkout in repos],
        separators=(",", ":"))}


def _tong_repos_env(defn, workspace, repos):
    """`_workspace_repos_env` under a tong's first `workspace` mount, if it is handed `repos`; else empty."""
    if not repos or not tongs.mounts_word(defn, tongs.WORKSPACE_MOUNT):
        return {}
    return _workspace_repos_env(repos, lambda checkout: _workspace_place(defn, workspace, checkout))


def _anvil_repos_env(anvil_cmd, session):
    """`_workspace_repos_env` under the anvil's start directory, its `-w` or else its workspace mount.

    Empty outside a project workspace.
    """
    if not session.repos:
        return {}
    # The Makefile mounts the workspace where a tong's lands by default.
    start = tongs.anvil_option_value(anvil_cmd, "-w") or tongs.DEFAULT_WORKSPACE_MOUNT_TARGET
    return _workspace_repos_env(
        session.repos, lambda checkout: _place_under(start, session.source, checkout))


def _needs_missing_repository(defn, missing):
    """Whether `defn` mounts the workspace that `missing` says has no repository."""
    return bool(missing) and tongs.mounts_word(defn, tongs.WORKSPACE_MOUNT)


def _unsourced_reason(name, defn, missing, repos):
    """Why `missing` or a project workspace's `repos` keep tong `name` from starting, or None."""
    if _needs_missing_repository(defn, missing):
        return "tong '%s' mounts the workspace, so it is not started" % name
    if tongs.mounts_word(defn, tongs.WORKSPACE_MOUNT) and _needs_project_mode(defn, repos):
        return ("tong '%s' mounts the workspace and does not set 'project: true', "
                "so it is not started in a project workspace" % name)
    return None


def leave_out_unsourced_tongs(merged, missing, repos=()):
    """`(startable, reasons)`: `merged` less each tong mounting a workspace `missing` rules out.

    With a project workspace's `repos`, it also leaves out each tong that
    mounts the workspace without project mode.
    Callers run it before the approval gate, so nothing that will not start
    is put up for approval. An invalid tong is kept, for validation to
    refuse in its own words.
    """
    startable, reasons = {}, []
    for name in sorted(merged):
        defn = merged[name]["definition"]
        reason = None
        if (missing or repos) and not tongs.validate_tong(name, defn):
            reason = _unsourced_reason(name, defn, missing, repos)
        if reason:
            reasons.append(reason)
        else:
            startable[name] = merged[name]
    return startable, reasons


def unsupported_tong_reasons(merged):
    """Reasons each discovered tong is outside what the launcher can start.

    The launcher starts `shared` and `session` tongs reached over the network
    (`mcp`/`port`) or with no anvil-facing surface (`none`), resolving any secret
    references and delivering them as env over a FIFO. Refused here:

      * a `volume` interface -- a shared named volume has no consumer yet, so it
        is not wired into either container;
      * a workspace-sourced `shared` tong that mounts a `volume` -- its volume
        is scoped to one checkout but its container is not.

    A refused tong is reported rather than started half-wired. Returns a list of
    human-readable reason strings (empty == every discovered tong is startable).
    """
    reasons = []
    for name in sorted(merged):
        defn = merged[name]["definition"]
        kind = (defn.get("interface") or {}).get("kind")
        if kind == "volume":
            reasons.append(
                "tong '%s' has a 'volume' interface, which this launcher does not "
                "wire up" % name
            )
        if (defn.get("lifecycle") == "shared"
                and tongs.is_workspace_sourced(merged[name]["source"])
                and tongs.mounts_word(defn, tongs.VOLUME_MOUNT)):
            reasons.append(
                "tong '%s' is a workspace 'shared' tong that mounts a volume; its "
                "volume belongs to this checkout but its container is reused by "
                "sessions in other checkouts, so it would leak this checkout's "
                "data into theirs (make it a 'session' tong)" % name
            )
    return reasons


def _lstat(path, what):
    """`os.lstat(path)`, or `OrchestrationError` naming `what` could not be inspected."""
    try:
        return os.lstat(path)
    except OSError as exc:
        raise OrchestrationError("cannot inspect %s: %s" % (what, exc))


def check_tmux_socket_dir(host_dir, socket_path, uid=None, tmpdir=None):
    """Refuse a tmux socket directory that is not plainly the launcher's own.

    `tongs.resolve_tmux_server` judged only the spelling of `host_dir` and
    `socket_path`; this checks the host, since the whole directory is bound into
    the tong. It must be exactly `tmux-<uid>` in `tmpdir` (`$TMUX_TMPDIR` or
    `/tmp`, resolved as tmux resolves it), so no `-S` socket's parent is bound;
    reached through no symlink (docker would bind the target); a directory owned
    by `uid` (the launcher's by default) with no group or other bits; and
    holding `socket_path` as a socket. Every ancestor must pass OpenSSH's
    StrictModes rule -- owned by root or `uid`, not writable by group or others
    unless sticky -- so no other user can swap in a symlink before docker binds it.
    Raises `OrchestrationError` otherwise.
    """
    uid = os.getuid() if uid is None else uid
    tmpdir = tmpdir or os.environ.get("TMUX_TMPDIR") or "/tmp"
    tmux_dir = os.path.join(os.path.realpath(tmpdir), "tmux-%d" % uid)
    if host_dir != tmux_dir:
        raise OrchestrationError(
            "tmux socket directory %s is not tmux's own %s; a socket at a custom "
            "-S path is refused, since its whole directory would be mounted"
            % (host_dir, tmux_dir))
    if os.path.realpath(host_dir) != host_dir:
        raise OrchestrationError(
            "tmux socket directory %s is reached through a symlink; docker would "
            "bind whatever it points at" % host_dir)
    dir_stat = _lstat(host_dir, "the tmux socket directory")
    if not stat.S_ISDIR(dir_stat.st_mode):
        raise OrchestrationError("tmux socket directory %s is not a directory" % host_dir)
    if dir_stat.st_uid != uid:
        raise OrchestrationError(
            "tmux socket directory %s is owned by uid %d, not the launcher's uid %d"
            % (host_dir, dir_stat.st_uid, uid))
    if dir_stat.st_mode & 0o077:
        raise OrchestrationError(
            "tmux socket directory %s is open to group or others (mode %04o); "
            "tmux creates it 0700" % (host_dir, stat.S_IMODE(dir_stat.st_mode)))
    ancestor = os.path.dirname(host_dir)
    while True:
        ancestor_stat = _lstat(ancestor, "%s above the tmux socket" % ancestor)
        if ancestor_stat.st_uid not in (0, uid):
            raise OrchestrationError(
                "%s, above the tmux socket directory, is owned by uid %d, neither "
                "root nor the launcher's uid %d" % (ancestor, ancestor_stat.st_uid, uid))
        mode = ancestor_stat.st_mode
        if mode & (stat.S_IWGRP | stat.S_IWOTH) and not mode & stat.S_ISVTX:
            raise OrchestrationError(
                "%s, above the tmux socket directory, is writable by group or others "
                "without the sticky bit (mode %04o), so another user could swap the "
                "directory before docker binds it" % (ancestor, stat.S_IMODE(mode)))
        parent = os.path.dirname(ancestor)
        if parent == ancestor:
            break
        ancestor = parent
    socket_stat = _lstat(socket_path, "the tmux socket")
    if not stat.S_ISSOCK(socket_stat.st_mode):
        raise OrchestrationError("tmux socket %s is not a socket" % socket_path)


def ensure_mcp_harness_supported(merged, harness):
    """Refuse MCP tongs when no emitter exists for the selected harness."""
    mcp_names = [
        name for name in sorted(merged)
        if (merged[name]["definition"].get("interface") or {}).get("kind") == "mcp"
    ]
    module = harnesses.get(harness)
    if not mcp_names or (module is not None and provided(module.SPEC.mcp_fragment)):
        return
    supported = ", ".join(
        name for name in harnesses.names()
        if provided(harnesses.get(name).SPEC.mcp_fragment)
    )
    got = harness if harness else "none"
    raise OrchestrationError(
        "mcp tong(s) %s require --harness to be one of: %s (got %s)"
        % (", ".join(mcp_names), supported, got)
    )


def _tong_git_dir_specs(name, defn, workspace, repos=()):
    """`_workspace_git_dir_specs` for tong `name`, warning and refusing under its name."""
    try:
        return _workspace_git_dir_specs(
            defn, workspace,
            warn=lambda message: tongs.warn("tong '%s': %s" % (name, message)),
            repos=repos)
    except (ValueError, gitguard.GuardError) as exc:
        raise OrchestrationError("tong '%s': %s" % (name, exc))


def resolve_host_user(docker, defns):
    """The `--user` that runs each `user: host` tong in `defns` as the launcher's user.

    `defns` maps tong names to definitions. None when none declares it, and
    docker is not asked. A rootless daemon's container root already is the
    invoking user, so it gets `0:0`, which also overrides an image's non-root
    `USER`; any other daemon gets this process's `uid:gid`. Raises
    `OrchestrationError` under userns-remap, where no container uid maps to
    the invoking user.
    """
    names = sorted(name for name in defns if tongs.runs_as_host_user(defns[name]))
    if not names:
        return None
    options = docker.security_options()
    if "rootless" in options:
        return "0:0"
    if "userns" in options:
        raise OrchestrationError(
            "tong(s) %s declare 'user: %s', but the docker daemon remaps user "
            "namespaces, so no container user is you and the files they write "
            "would not be yours" % (", ".join(names), tongs.HOST_USER))
    return "%d:%d" % (os.getuid(), os.getgid())


def _tong_argv(name, defn, **options):
    """`tongs.tong_run_argv`, with a refused definition as an `OrchestrationError`."""
    try:
        return tongs.tong_run_argv(name, defn, **options)
    except ValueError as exc:
        raise OrchestrationError("tong '%s': %s" % (name, exc))


def _secret_wrapper(docker, defn, secrets):
    """`(argv options, payload)` that run `defn` behind the secret FIFO wrapper.

    The wrapper execs the tong's real entrypoint+command, read from the image
    unless the definition declares them; `payload` is what to deliver.
    """
    image_entrypoint, image_cmd = docker.image_exec_config(defn["image"])
    try:
        target = tongs.resolve_exec_target(defn, image_entrypoint, image_cmd)
    except ValueError as exc:
        raise OrchestrationError(str(exc))
    entrypoint, command = tongs.secret_inject_argv(target)
    options = {"secret_channel": True, "entrypoint": entrypoint, "command": command}
    return options, tongs.render_secret_exports(secrets)


def _start_one_tong(docker, name, defn, *, container, network, alias,
                    resolver, workspace, label_hash, make_channel, volume_scope,
                    tmux_server=None, session_handle=None, swarmforge_bin=None,
                    repository_root=None, host_user=None, label_flags=(), repos=()):
    """Start one tong container detached, delivering any secret env over a FIFO.

    Resolves the definition's secret references through `resolver` and splits the
    env into plain (`-e`) and secret. With no secret env the image's own entrypoint
    runs unchanged. With secret env, the tong's entrypoint is overridden with a
    `/bin/sh` wrapper (built from the image's real entrypoint+command, read via
    `docker inspect` or declared on the tong) that creates a FIFO on an
    in-container tmpfs, exports each `NAME=value` it reads from it into its
    environment, then execs the real process. The launcher streams the resolved
    values into the FIFO through `docker exec -i` (see `SecretChannel`), so the
    secrets are present in the environment before the real process starts, while
    the bytes live only in docker's API stream and the container kernel's pipe
    buffer -- never `-e`, argv, or disk.

    `tmux_server`, `session_handle`, `swarmforge_bin`, `repository_root`,
    `host_user` and `label_flags` pass through to `tongs.tong_run_argv`, and
    `repos` to `_tong_git_dir_specs` and `_tong_repos_env`.

    Once the argv is assembled, any existing container of the same name is removed
    so a stale or stopped one is replaced cleanly -- but a definition the argv
    builder refuses removes nothing here, since it started nothing (teardown still
    removes a `session` tong by name). If anything fails after the container
    starts -- a docker error, a delivery timeout, or a Ctrl-C -- the container is
    removed before re-raising, so a half-configured `shared` tong (stamped with its
    config-hash label) is not reused on the next session despite missing its secret.
    """
    plan = tongs.plan_tong_secrets(defn.get("env"), resolver)
    secrets = plan["secrets"]

    git_dir_specs = _tong_git_dir_specs(name, defn, workspace, repos)
    # The line above has already refused a malformed `mounts:` entry.
    plain_env = dict(plan["env"], **_tong_repos_env(defn, workspace, repos))

    def run_argv(**secret_wiring):
        return _tong_argv(
            name, defn,
            container_name=container, network=network, alias=alias,
            env=plain_env, label_hash=label_hash, workspace=workspace,
            extra_mount_specs=git_dir_specs, volume_scope=volume_scope,
            tmux_server=tmux_server, session_handle=session_handle,
            swarmforge_bin=swarmforge_bin, repository_root=repository_root,
            host_user=host_user, label_flags=label_flags, **secret_wiring,
        )

    if not secrets:
        argv = run_argv()
        docker.rm_force(container)
        docker.run_detached(argv)
        return

    secret_wiring, payload = _secret_wrapper(docker, defn, secrets)
    # Assembled before the rm_force below: a refused definition must remove nothing.
    argv = run_argv(**secret_wiring)
    try:
        docker.rm_force(container)
        docker.run_detached(argv)
        make_channel(docker, container).deliver(payload)
    except BaseException:
        docker.rm_force(container)
        raise


def _ensure_shared_tong(docker, name, defn, *, container, network, alias,
                        resolver, workspace, label_hash, make_channel,
                        volume_scope, host_user=None):
    """Start a `shared` tong, or reuse the running one, recreating it if stale.

    A `shared` tong is one long-lived container keyed by `shared_container_name`.
    Its config-hash label answers "did the definition change since it started?":
    a missing container, a stopped one, a hash mismatch, or one not attached to
    `network` triggers a fresh start (removing any old container first); a
    running container with a matching hash on `network` is reused untouched. The
    network is checked on its own because the hash does not cover it.

    The hash is over the merged (pre-resolution) definition, so the same
    long-lived container is reused across sessions while the definition is
    stable, and deciding to reuse one never runs a secret-provider CLI: a rotated
    secret behind an unchanged reference does not churn it.
    """
    state = docker.inspect_state(container)
    if (state and state["running"] and state["label"] == label_hash
            and network in (docker.network_aliases(container) or {})):
        return
    _start_one_tong(
        docker, name, defn,
        container=container, network=network, alias=alias,
        resolver=resolver, workspace=workspace, label_hash=label_hash,
        make_channel=make_channel, volume_scope=volume_scope, host_user=host_user,
    )


def _injection_pre_image_args(injection):
    """`-e`/`-v` options the discovered tongs add to the anvil before the image.

    A `port` tong contributes the env vars the anvil reads to reach it. The
    named-volume mount path is a faithful consumer of `plan_injection`'s shape but
    stays empty here, since `volume` tongs are refused before this runs.
    """
    args = []
    for key in sorted(injection["env"]):
        args += ["-e", "%s=%s" % (key, injection["env"][key])]
    for mount in injection["mounts"]:
        args += ["-v", "%s:%s" % (mount["volume"], mount["mountpoint"])]
    return args


MCP_CONFIG_CONTAINER_PATH = "/tmp/swarmforge-tong-mcp.json"
MCP_FILE_ENV = "SWARMFORGE_TONG_MCP_FILE"


def _mcp_injection(mcp_config, harness, mcp_dir):
    """Write the generated MCP config and return its `(pre, post)` anvil args.

    `mcp_config` is the per-harness fragment from `tongs.plan_injection` (already
    shaped for the harness). It is written into `mcp_dir` on the host and mounted
    read-only into the anvil; the harness spec's `mcp_delivery` decides how the
    harness is told where it landed. A `("flag", FLAG)` harness gets `FLAG <path>`
    appended as a harness arg after the image; an `("env", VAR)` harness gets the
    mount paired with `VAR=<path>`, which the container's config driver
    (`swarmforge.harness.init`) reads to merge the fragment into that harness's
    config the way its spec's `mcp_merge` names. An unregistered harness falls
    back to the env-var delivery. With an empty fragment nothing is written,
    mounted, or appended, so the anvil argv is unchanged.
    """
    if not mcp_config:
        return [], []
    host_path = os.path.join(mcp_dir, "tong-mcp.json")
    with open(host_path, "w", encoding="utf-8") as handle:
        json.dump(mcp_config, handle)
    mount = ["-v", "%s:%s:ro" % (host_path, MCP_CONFIG_CONTAINER_PATH)]
    delivery = ("env", MCP_FILE_ENV)
    module = harnesses.get(harness)
    if module is not None:
        delivery = module.SPEC.mcp_delivery
    kind, name = delivery
    if kind == "flag":
        return mount, [name, MCP_CONFIG_CONTAINER_PATH]
    return mount + ["-e", "%s=%s" % (name, MCP_CONFIG_CONTAINER_PATH)], []


def _sweep_other_launches(docker, session_id, launch_id):
    """Remove the session tongs and networks of `session_id`'s launches but `launch_id`.

    Run once this launch's anvil is created: docker's name uniqueness then
    proves no other anvil of the handle exists, so whatever another launch
    left is garbage, a concurrent launch's included, since only one anvil of
    the handle can exist. Containers still attached to a swept network, such
    as `shared` tongs, are disconnected first. Nothing here fails the launch:
    a query docker fails is reported in one line and skips what it would have
    found, and removals are attempted without checking that they took, so
    whatever survives waits for a later launch.
    """
    for container, launch in _swept(docker.session_tongs, session_id) or []:
        if launch != launch_id:
            _swept(docker.rm_force, container)
    for network, launch in _swept(docker.session_networks, session_id) or []:
        if launch != launch_id:
            for container in _swept(docker.network_containers, network) or []:
                _swept(docker.network_disconnect, network, container)
            _swept(docker.network_rm, network)


def _swept(step, *args):
    """`step(*args)`, or None with a one-line note if docker fails it."""
    try:
        return step(*args)
    except (DockerError, OSError) as exc:
        tongs.warn("could not sweep what another launch left: %s" % exc)
        return None


def run_with_tongs(merged, anvil_cmd, opts, *, docker, providers=None,
                   make_channel=SecretChannel, teardown_guard=contextlib.nullcontext,
                   check_tmux_dir=check_tmux_socket_dir,
                   sleep=time.sleep, monotonic=time.monotonic):
    """Start the discovered tongs, run the anvil, and tear down session state.

    `merged` is the anvil's tongs, run tongs already left out, and may be empty;
    unsupported tongs are refused before this runs, and so are those
    `leave_out_unsourced_tongs` drops. A tong's `workspace` mount binds
    what `_tong_workspace` hands it from `session_source`.

    Each tong's secret references are resolved through the provider CLIs in
    `providers` (the user-layer table) and delivered as env over the tong's
    in-container FIFO (via `make_channel`) as the tong starts; a tong without
    secrets gets none of that machinery. Each `shared` tong is ensured on its
    Swarmforge-owned home network (`tongs.shared_network_name`), reusing a
    running one on that network whose config hash still matches (which never
    re-resolves its secrets). Every launch gets its own per-session network: the
    `session` tongs start on it under their canonical aliases, each
    network-facing unscoped `shared` tong is connected into it for this launch,
    and the anvil runs on it, also joining the base network (the `NETWORK=`
    escape hatch) when one is given. An org's `shared` tongs are never connected
    into it; the anvil joins their org's network instead. Each tong's readiness
    is probed on the network the anvil dials it on, then reachability is
    injected into the anvil argv -- `port` env vars and, for `mcp` tongs, the
    per-harness MCP config -- and the anvil is created, joined to its extra
    networks, and started in the foreground. An `opts.opening_message` file is
    mounted into it read-only, and in a project workspace it gets
    `_anvil_repos_env`. The per-session network and the `session` tongs
    are named for the anvil's `--name` and `opts.launch_id`, and they and the
    anvil are labelled with both (`tongs.session_label_flags`). Once the anvil
    is created, `_sweep_other_launches` collects what other launches of its
    handle left, outside `teardown_guard()`, so a signal during it ends the
    launch through teardown.

    On exit -- including SIGINT, and SIGHUP/SIGTERM once `cli.main` makes them
    raise -- the anvil, the `session` tongs and the per-session network are
    torn down (and the connected `shared` tongs disconnected) while the
    long-lived `shared` tongs are left running; removing an org's network is
    best-effort, which docker refuses while one of its tongs is still attached.
    Teardown runs inside the caller's `teardown_guard()`, which keeps signals
    from cutting it short; the default guards nothing.

    When a tong mounts `tmux-socket`, `opts.tmux`/`opts.tmux_pane` are resolved
    once and checked on disk by `check_tmux_dir` before anything starts. Such a
    tong is also handed `opts.swarmforge_bin` and, at a clone root, the
    layout's root.

    Returns the anvil's exit code. Raises `OrchestrationError` if a tong never
    becomes ready (the anvil does not run against a half-up environment), the
    anvil has no `--name` or `opts` no `launch_id` to name its session by, a
    network of the session network's name already exists (it is left alone), the
    launcher's tmux server fails those checks, or `resolve_host_user` refuses, and
    `SecretResolutionError` if a secret reference cannot be resolved.
    """
    ensure_mcp_harness_supported(merged, opts.harness)
    session = session_source(opts.workspace, os.environ)
    clone_root = session.root
    resolver = make_secret_resolver(providers or {})
    base_network = tongs.anvil_option_value(anvil_cmd, "--network")
    session_id = tongs.anvil_option_value(anvil_cmd, "--name")

    if not session_id:
        # Checked before plan_network, which derives the network name from the handle.
        raise OrchestrationError(
            "the anvil needs '--name' as the handle of the launch's per-session network"
        )
    if not opts.launch_id:
        raise OrchestrationError("the launch needs a launch id to name its session by")
    session_labels = tongs.session_label_flags(session_id, opts.launch_id)

    tmux_names = [
        name for name in sorted(merged)
        if tongs.mounts_word(merged[name]["definition"], tongs.TMUX_MOUNT)
    ]
    tmux_server = None
    if tmux_names:
        try:
            tmux_server = tongs.resolve_tmux_server(opts.tmux, opts.tmux_pane)
            check_tmux_dir(tmux_server.host_dir, tmux_server.socket_path)
        except (ValueError, OrchestrationError) as exc:
            raise OrchestrationError("tong(s) %s mount '%s': %s"
                                     % (", ".join(tmux_names), tongs.TMUX_MOUNT, exc))

    # No org layer means no token, and every shared tong keeps its global unscoped name.
    org_tongs_dir = dict(opts.layer_dirs).get(tongs.ORG)
    org_token = tongs.org_scope_token(org_tongs_dir)

    host_user = resolve_host_user(
        docker, {name: merged[name]["definition"] for name in merged})
    volume_scopes = {
        name: tongs.volume_scope(merged[name]["source"], org_tongs_dir=org_tongs_dir,
                                 workspace=opts.workspace)
        for name in merged
    }

    plan = tongs.plan_network(merged, base_network, session_id, opts.launch_id)
    injection = tongs.plan_injection(merged, opts.harness)
    injection["env"].update(_anvil_repos_env(anvil_cmd, session))

    started_sessions = []
    connected_shared = []
    joined_shared_networks = []
    ensured_shared_networks = []
    created_anvil = []
    session_network = [plan["network"]]
    mcp_dir = None
    # Tongs and networks are recorded before creation: an interrupt can land mid-create.
    try:
        if not docker.create_network(plan["network"], label_flags=session_labels):
            session_network.clear()
            raise OrchestrationError(
                "session network '%s' already exists; a launch never joins another's"
                % plan["network"])

        ready_checks = []  # (name, defn, alias, container, probe_network)
        for name in sorted(merged):
            defn = merged[name]["definition"]
            alias = tongs.canonical_alias(name, defn)
            tong_workspace, repos = _tong_workspace(defn, session)
            if defn.get("lifecycle") == "session":
                container = tongs.session_container_name(session_id, name, opts.launch_id)
                started_sessions.append(container)
                _start_one_tong(
                    docker, name, defn,
                    container=container, network=plan["network"], alias=alias,
                    resolver=resolver, workspace=tong_workspace,
                    label_hash=tongs.config_hash(defn), make_channel=make_channel,
                    volume_scope=volume_scopes[name],
                    tmux_server=tmux_server, session_handle=session_id,
                    swarmforge_bin=opts.swarmforge_bin,
                    repository_root=clone_root, host_user=host_user,
                    label_flags=session_labels, repos=repos,
                )
                probe_network = plan["network"]
            else:
                scope = org_token if merged[name]["source"] == tongs.ORG else None
                container = tongs.shared_container_name(name, scope=scope)
                tong_network = tongs.shared_network_name(scope)
                # The anvil joins an org's network; an unscoped tong is connected into the anvil's.
                if scope and tong_network not in joined_shared_networks:
                    joined_shared_networks.append(tong_network)
                if tong_network not in ensured_shared_networks:
                    ensured_shared_networks.append(tong_network)
                    docker.ensure_network(tong_network)
                probe_network = tong_network if scope else plan["network"]
                _ensure_shared_tong(
                    docker, name, defn,
                    container=container, network=tong_network, alias=alias,
                    resolver=resolver, workspace=tong_workspace,
                    label_hash=tongs.config_hash(defn), make_channel=make_channel,
                    volume_scope=volume_scopes[name], host_user=host_user,
                )
            ready_checks.append((name, defn, alias, container, probe_network))
        # Every tong has its secrets now; hold no provider output while the anvil runs.
        resolver.clear()

        # Network-facing shared tongs only; a `none` tong has no alias to connect under.
        for name, aliases in plan["shared_connect"]:
            if org_token and merged[name]["source"] == tongs.ORG:
                # Reached only over its own org network, never the session fabric.
                continue
            container = tongs.shared_container_name(name)
            connected_shared.append((plan["network"], container))
            # A stale endpoint from a hard-killed session would fail the connect.
            docker.network_disconnect(plan["network"], container)
            docker.network_connect(plan["network"], container, aliases=aliases)

        # A scoped shared tong lives only on its org network, so probe where the anvil dials.
        for name, defn, alias, container, probe_network in ready_checks:
            if not wait_ready(
                docker, container, defn, alias, probe_network,
                anvil_image=opts.anvil_image, sleep=sleep, monotonic=monotonic,
            ):
                reasons = explain_unready(
                    docker, container, defn, alias, probe_network,
                    anvil_image=opts.anvil_image,
                )
                raise OrchestrationError(
                    "tong '%s' did not become ready in time%s"
                    % (name, "".join("\n  " + reason for reason in reasons))
                )

        pre_image_args = (session_labels + _injection_pre_image_args(injection)
                          + opening_message_args(opts.opening_message))
        post_image_args = []
        if injection["mcp"]:
            mcp_dir = tempfile.mkdtemp(prefix="swarmforge-mcp-")
            mcp_pre, mcp_post = _mcp_injection(injection["mcp"], opts.harness, mcp_dir)
            pre_image_args += mcp_pre
            post_image_args += mcp_post
        injected = tongs.inject_anvil_argv(
            anvil_cmd, network=plan["network"],
            pre_image_args=pre_image_args, post_image_args=post_image_args,
        )
        # plan["extra_networks"] is the base network, when the anvil was given one.
        extra_networks = []
        for network in list(plan["extra_networks"]) + joined_shared_networks:
            # `NETWORK=` may name an org's network; docker refuses a second connect.
            if network != plan["network"] and network not in extra_networks:
                extra_networks.append(network)

        def on_created():
            created_anvil.append(session_id)
            _sweep_other_launches(docker, session_id, opts.launch_id)

        # Created, not run: a killed client would leave a `--rm` anvil holding the network.
        return docker.run_foreground_multi(
            injected, extra_networks, session_id, on_created=on_created)
    finally:
        with teardown_guard():
            # Order matters: docker refuses to remove a network while endpoints remain.
            for container in started_sessions:
                docker.rm_force(container)
            # rm_force covers a create path that failed before its own --rm could fire.
            for container in created_anvil:
                docker.rm_force(container)
            for network, container in connected_shared:
                docker.network_disconnect(network, container)
            for network in session_network:
                docker.network_rm(network)
            # Best-effort: docker refuses while the long-lived shared tong is still attached.
            for network in joined_shared_networks:
                docker.network_rm(network)
            if mcp_dir:
                shutil.rmtree(mcp_dir, ignore_errors=True)


def _place_under(destination, root, host):
    """Host path `host`'s place under `destination`, where `root` is mounted, or None outside `root`.

    `<root>/infra` maps to `<destination>/infra`, symlinks resolved on both sides.
    """
    root = os.path.realpath(root)
    here = os.path.realpath(host)
    if here != root and not gitguard.is_inside(here, root):
        return None
    relative = os.path.relpath(here, root)
    return destination if relative == os.curdir else posixpath.join(destination, relative)


def _workspace_place(defn, workspace, host):
    """`_place_under` the tong's first `workspace` mount, or None when it mounts none.

    As a working directory, None leaves the image's own to apply.
    """
    if not workspace or not host:
        return None
    placements = tongs.workspace_mount_placements(defn)
    return _place_under(placements[0][0], workspace, host) if placements else None


def _await_running(docker, container, client_running, poll=0.05):
    """Wait while `container` is still `created` and its attached client is up.

    Bounded by the secret delivery timeout. Raises `OrchestrationError`
    unless the container ends up running.
    """
    deadline = time.monotonic() + DELIVERY_TIMEOUT_S
    status = docker.container_status(container)
    while status == "created" and client_running() and time.monotonic() < deadline:
        time.sleep(poll)
        status = docker.container_status(container)
    if status != "running":
        raise OrchestrationError(
            "tong container did not start (status: %s), so its secrets were not "
            "delivered" % (status or "gone"))


def run_tong(name, defn, args, *, docker, resolver, workspace, cwd, volume_scope,
             tty, launch_id, org=None, make_channel=SecretChannel,
             teardown_guard=contextlib.nullcontext):
    """Run one validated `run` tong attached to this terminal; return its exit code.

    Non-empty `args` replace the tong's `command:` (the image CMD) and keep its
    entrypoint, as `docker run IMAGE ARGS` does; with secrets they are what the
    FIFO wrapper execs after the entrypoint. The container is created with `-i`
    (plus `-t` when `tty`), labelled with `launch_id` (required, so
    the name is never shared), named uniquely for it, and given no network
    alias: it joins the first of `networks:` at creation and the rest before
    it starts, or docker's default bridge without any. A tong mounting
    `workspace` starts in `cwd`'s place under that mount (see
    `_workspace_place`), which binds what `run_with_tongs` hands a tong,
    or is refused where `leave_out_unsourced_tongs` would leave it out.
    `resolver` is one `make_secret_resolver` built, cleared once the secret
    payload is rendered.
    `org` is the org `swarmforge run` picked, for resolving the workspace.

    The client is started with `docker start --attach --interactive`; any
    secret env is delivered through `make_channel` once the container is
    running, while the wrapper blocks on its FIFO, so no output is lost; a
    failed delivery removes the container first, so the client sees its
    stream end and restores the terminal. Signals are handled as in
    `DockerCLI._wait_foreground`. The container is removed on every way out,
    under `teardown_guard()`. Raises `OrchestrationError`,
    `DockerError` or `SecretResolutionError` like `run_with_tongs`.
    """
    if not launch_id:
        raise ValueError("run_tong needs a non-empty launch_id")
    if args:
        defn = dict(defn, command=list(args))
    # A backstop: `swarmforge run` has already reported and refused such a tong.
    session = session_source(workspace, os.environ, org)
    reason = _unsourced_reason(name, defn, session.missing, session.repos)
    if reason:
        raise OrchestrationError(
            "%s: %s" % (reason, session.missing) if session.missing else reason)
    workspace, repos = _tong_workspace(defn, session)
    host_user = resolve_host_user(docker, {name: defn})
    plan = tongs.plan_tong_secrets(defn.get("env"), resolver)
    secrets = plan["secrets"]
    git_dir_specs = _tong_git_dir_specs(name, defn, workspace, repos)
    # The line above has already refused a malformed `mounts:` entry.
    workdir = _workspace_place(defn, workspace, cwd)
    secret_wiring, payload = (
        _secret_wrapper(docker, defn, secrets) if secrets else ({}, None))
    # The payload is all delivery needs; hold no provider output while the tong runs.
    resolver.clear()
    networks = list(defn.get("networks") or [])
    container = tongs.run_container_name(name, launch_id)
    argv = _tong_argv(
        name, defn,
        container_name=container, network=networks[0] if networks else None,
        alias=None, env=dict(plan["env"], **_tong_repos_env(defn, workspace, repos)),
        workspace=workspace,
        extra_mount_specs=git_dir_specs, volume_scope=volume_scope,
        attach="it" if tty else "i", run_launch_id=launch_id, workdir=workdir,
        host_user=host_user, **secret_wiring,
    )

    def deliver(client_running):
        try:
            _await_running(docker, container, client_running)
            make_channel(docker, container).deliver(payload)
        except BaseException:
            with teardown_guard():
                docker.rm_force(container)
            raise

    try:
        docker.create(argv)
        for network in networks[1:]:
            docker.network_connect(network, container)
        return docker.start_attached(container, on_start=deliver if secrets else None)
    finally:
        with teardown_guard():
            docker.rm_force(container)
