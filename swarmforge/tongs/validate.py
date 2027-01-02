"""Schema validation for tong definitions.

Permissive about unknown keys (forward compatibility) and strict about the
fields the launcher dispatches on, so a malformed definition becomes a list of
errors here rather than a docker failure mid-launch. Every check that would
otherwise restate launcher logic -- the mount grammar and its targets, secret
env names, readiness durations, GPU requests -- calls the same function the
launcher calls, so validation and assembly can never disagree.
"""

import re

from .model import (
    DEFAULT_READINESS_TIMEOUT_S,
    HOST_USER,
    INTERFACE_KINDS,
    LAUNCHER_ENV_PREFIX,
    LIFECYCLES,
    READINESS_MODES,
    SOCKET_MOUNT,
    TRANSPORTS,
    _is_int,
    is_launcher_env_name,
    is_run_tong,
    parse_duration,
    parse_gpus,
)
from .mounts import checked_mounts, mounts_word, tmux_secret_env_error
from .secrets import (
    ENV_NAME_RE,
    find_secret_refs,
    partition_secret_env,
    secret_selector_error,
)


# Anchored per label, so a leading/trailing hyphen or an empty label is rejected.
_DNS_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
DNS_NAME_MAX_LEN = 253


def _is_dns_name(value):
    """True if `value` is a hostname docker will accept as a network alias."""
    if not isinstance(value, str) or not value or len(value) > DNS_NAME_MAX_LEN:
        return False
    return all(_DNS_LABEL_RE.match(label) for label in value.split("."))


def validate_tong(name, defn):
    """Validate one tong definition against the v1 schema.

    Returns a list of human-readable error strings (empty list == valid). This
    is intentionally permissive about unknown keys (forward compatibility) and
    strict about the fields the launcher must dispatch on.
    """
    errors = []

    def err(msg):
        errors.append("%s: %s" % (name, msg))

    if not isinstance(defn, dict):
        return ["%s: definition must be a mapping" % name]

    lifecycle = defn.get("lifecycle")
    if lifecycle is None:
        err("missing required 'lifecycle'")
    elif lifecycle not in LIFECYCLES:
        err("lifecycle %r must be one of %s" % (lifecycle, sorted(LIFECYCLES)))

    image = defn.get("image")
    if not image or not isinstance(image, str):
        err("missing required 'image' (string)")

    user = defn.get("user")
    if user is not None and user != HOST_USER:
        err("user %r must be %r, the user running the launcher" % (user, HOST_USER))
    elif user == HOST_USER and mounts_word(defn, SOCKET_MOUNT):
        err("user %r cannot mount '%s': --user drops the docker group, so the "
            "socket would be unreadable" % (HOST_USER, SOCKET_MOUNT))

    if "project" in defn and not isinstance(defn["project"], bool):
        err("project %r must be true or false" % (defn["project"],))

    run = is_run_tong(defn)
    interface = defn.get("interface")
    kind = None
    if not isinstance(interface, dict):
        if not run:
            err("missing required 'interface' mapping")
        elif interface is not None:
            err("'interface' must be a mapping")
    else:
        kind = interface.get("kind")
        if run and kind != "none":
            err("interface.kind %r: a 'run' tong serves no anvil, so its interface.kind "
                "must be 'none'" % (kind,))
        elif kind not in INTERFACE_KINDS:
            err("interface.kind %r must be one of %s" % (kind, sorted(INTERFACE_KINDS)))
        elif kind in ("mcp", "port"):
            if not _is_int(interface.get("port")):
                err("interface.kind=%s requires an integer 'port'" % kind)
            if kind == "mcp":
                if not interface.get("name"):
                    err("interface.kind=mcp requires 'name' (the MCP server name)")
                transport = interface.get("transport", "http")
                if transport not in TRANSPORTS:
                    err("interface.transport %r must be one of %s" % (transport, sorted(TRANSPORTS)))
        elif kind == "volume":
            if not interface.get("volume"):
                err("interface.kind=volume requires 'volume' (named volume)")
            if not interface.get("mountpoint"):
                err("interface.kind=volume requires 'mountpoint' (where the anvil sees it)")

        aliases = interface.get("aliases")
        if aliases is not None:
            if run:
                err("interface.aliases: a 'run' tong joins no session network, so it "
                    "takes no aliases")
            elif kind in ("volume", "none"):
                err("interface.aliases needs a network-facing tong; "
                    "interface.kind=%s has no listener" % kind)
            if not isinstance(aliases, list):
                err("interface.aliases must be a list of DNS names")
            else:
                for alias in aliases:
                    if not _is_dns_name(alias):
                        err("invalid interface.aliases entry %r (must be a DNS name: "
                            "letters, digits, hyphens and dots)" % (alias,))

    readiness = defn.get("readiness")
    if run:
        if readiness is not None:
            err("'readiness': a 'run' tong runs in the foreground with nothing waiting "
                "on it, so it takes no readiness")
        readiness = None
    elif readiness is not None and not isinstance(readiness, dict):
        err("'readiness' must be a mapping")
        readiness = None
    mode = readiness.get("mode") if isinstance(readiness, dict) else None
    if mode is not None and mode not in READINESS_MODES:
        err("readiness.mode %r must be one of %s" % (mode, sorted(READINESS_MODES)))
    if kind in ("volume", "none") and mode is None and not run:
        err("interface.kind=%s requires an explicit readiness.mode" % kind)
    if mode == "tcp" and kind not in ("mcp", "port"):
        err("readiness.mode=tcp needs a port; interface.kind=%s has none "
            "(use 'healthcheck' or 'none')" % kind)
    if isinstance(readiness, dict):
        try:
            parse_duration(readiness.get("timeout"), DEFAULT_READINESS_TIMEOUT_S)
        except ValueError as exc:
            err("readiness.timeout: %s" % exc)
        command = readiness.get("command")
        if command is not None and not (
            isinstance(command, list) and command and all(isinstance(c, str) for c in command)
        ):
            err("readiness.command must be a non-empty list of strings")

    env = defn.get("env")
    if env is not None and not isinstance(env, dict):
        err("'env' must be a mapping of name -> value")
    elif isinstance(env, dict):
        _, secret = partition_secret_env(env)
        for secret_name in sorted(secret):
            if not ENV_NAME_RE.match(secret_name):
                err("invalid secret env name %r (must be a valid identifier)" % secret_name)
            for found in find_secret_refs(secret[secret_name]):
                malformed = secret_selector_error(found)
                if malformed:
                    err("env %r: %s" % (secret_name, malformed))
        for launcher_name in sorted(filter(is_launcher_env_name, env)):
            err("env %r: the launcher owns the %s* names, so a definition may not "
                "set them" % (launcher_name, LAUNCHER_ENV_PREFIX))
        owned_secret = tmux_secret_env_error(defn)
        if owned_secret:
            err(owned_secret)

    for argvish in ("entrypoint", "command"):
        value = defn.get(argvish)
        if value is not None and not (
            isinstance(value, list) and all(isinstance(part, str) for part in value)
        ):
            err("'%s' must be a list of strings" % argvish)

    for listish in ("mounts", "networks"):
        value = defn.get(listish)
        if value is not None and not isinstance(value, list):
            err("'%s' must be a list" % listish)

    if isinstance(defn.get("mounts"), list):
        for checked in checked_mounts(defn):
            if checked.error:
                err(checked.error)

    networks = defn.get("networks")
    if isinstance(networks, list):
        for network in networks:
            if not isinstance(network, str):
                err("network entries must be strings, got %r" % (network,))

    resources = defn.get("resources")
    if resources is not None and not isinstance(resources, dict):
        err("'resources' must be a mapping")
    elif isinstance(resources, dict):
        memory = resources.get("memory")
        if memory is not None and not (
            isinstance(memory, str) or _is_int(memory) or isinstance(memory, float)
        ):
            err("resources.memory must be a string or number")
        try:
            parse_gpus(resources.get("gpus"))
        except ValueError as exc:
            err("resources.gpus: %s" % exc)

    return errors


def validate_tongs(entries):
    """Validate each definition in `entries`, a `{name: {"definition": ...}}` mapping.

    Returns every error, grouped by tong in name order (empty list == all valid).
    Only the given entries are checked, so a caller validating the tongs it is
    about to start is not blocked by a broken definition it left out.
    """
    errors = []
    for name in sorted(entries):
        errors.extend(validate_tong(name, entries[name]["definition"]))
    return errors
