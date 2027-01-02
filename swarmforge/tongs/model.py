"""Vocabulary of a tong definition, and the resolution of its declared values.

The leaf of the package: it imports nothing else from `swarmforge.tongs`, so
every other module can depend on it. It holds the constant sets the launcher
dispatches on (layers, lifecycles, interface kinds, readiness modes), the docker
labels it stamps, and the pure resolution of a definition's `readiness:` block
and `resources.gpus` request.
`warn` lives here too, so the one `tongs: ` stderr prefix has a single home, and
every message passes through `printable` beside it.
"""

import os
import re
import sys


# Lowest to highest precedence; the workspace (the checkout you launched in) is untrusted.
USER, ORG, REPO, WORKSPACE = "user", "org", "repo", "workspace"
LAYERS = (USER, ORG, REPO, WORKSPACE)
TRUSTED_LAYERS = frozenset({USER, ORG, REPO})

# A one-off foreground tool rather than a sidecar.
RUN_LIFECYCLE = "run"
LIFECYCLES = frozenset({"session", "shared", RUN_LIFECYCLE})
INTERFACE_KINDS = frozenset({"mcp", "port", "volume", "none"})
READINESS_MODES = frozenset({"tcp", "healthcheck", "none"})
TRANSPORTS = frozenset({"http"})  # http only in v1 (stdio defeats the purpose)

LABEL_TONG_NAME = "swarmforge.tong.name"
LABEL_CONFIG_HASH = "swarmforge.tong.config-hash"
# One foreground run's container, so a killed run's leftover can be found.
LABEL_RUN_LAUNCH = "swarmforge.run.launch"
LABEL_SESSION_HANDLE = "swarmforge.session.handle"
LABEL_SESSION_LAUNCH = "swarmforge.session.launch"

ENV_PREFIX = "SWARMFORGE_TONG"

# The env namespace the launcher sets on tongs and the anvil.
LAUNCHER_ENV_PREFIX = "SWARMFORGE_"

# The mount word granting docker control; here so every module spells it one way.
SOCKET_MOUNT = "docker-socket"

# The mount word granting the launcher's tmux server: host command execution, like the socket.
TMUX_MOUNT = "tmux-socket"

# A container cannot re-share a bind mount, so a broker needs the workspace's host path.
WORKSPACE_HOST_ENV = "SWARMFORGE_WORKSPACE_HOST_PATH"

# A tmux-socket tong's handle on the session it serves: the anvil's `--name`.
SESSION_HANDLE_ENV = "SWARMFORGE_SESSION_HANDLE"

# Host paths a tmux-socket tong cannot compute: `bin/swarmforge` and the clone root.
BIN_HOST_ENV = "SWARMFORGE_BIN_HOST_PATH"
REPOSITORY_HOST_ENV = "SWARMFORGE_REPOSITORY_HOST_PATH"

# The one `user:` value: run as the user running the launcher.
HOST_USER = "host"


def is_launcher_env_name(name):
    """True if `name` is in the `LAUNCHER_ENV_PREFIX` namespace, which no definition may set.

    The launcher's values there steer what a tong reaches: a broker mounts
    `WORKSPACE_HOST_ENV` into its workers, so a definition setting it to `/` would
    hand them the host root. A plain value could stand in where the launcher sets
    none, and a secret one, exported after docker's `-e` values, beats the
    launcher's own, so both are refused.
    """
    return isinstance(name, str) and name.startswith(LAUNCHER_ENV_PREFIX)


def workspace_key(workspace):
    """A checkout's path, symlinks resolved."""
    return os.path.realpath(workspace)


def is_run_tong(defn):
    """True if a definition declares `lifecycle: run`."""
    return isinstance(defn, dict) and defn.get("lifecycle") == RUN_LIFECYCLE


def runs_as_host_user(defn):
    """True if a definition declares `user: host`."""
    return isinstance(defn, dict) and defn.get("user") == HOST_USER


def declares_project_mode(defn):
    """True if a definition declares `project: true`, serving every repo of a project workspace."""
    return isinstance(defn, dict) and defn.get("project") is True


def warn(message):
    """Print `message` to stderr through `printable`, since it may quote definition-sourced text."""
    print("tongs: %s" % printable(message), file=sys.stderr)


def printable(text):
    """`text` with every non-printable character replaced by its Python escape.

    For echoing untrusted text to a terminal. Control characters (C0 including
    ESC, CR, newline and tab; DEL; C1), bidi overrides, zero-width and other
    format characters, and every space but U+0020 come back as visible escapes
    such as `\\x1b` or `\\u202e`, so nothing returned can move the cursor,
    restyle, break a line, or override the text direction. Everything Python
    counts as printable passes through unchanged, non-ASCII letters included;
    a few of those are blank or confusable, so lookalikes are not caught.
    """
    return "".join(
        ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii")
        for ch in text
    )


# `True` is an `int`, so a bare isinstance check would accept `port: true`.
def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


DEFAULT_READINESS_TIMEOUT_S = 30.0
_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)(ms|s|m|h)?$")
_DURATION_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, None: 1.0}


def parse_duration(value, default=None):
    """Parse a `30s`/`500ms`/`2m` (or bare-number seconds) duration to float seconds.

    A plain int/float is taken as seconds. `None` yields `default`. Raises
    `ValueError` for anything else, so a typo in `readiness.timeout` stops the
    launch rather than silently falling back.
    """
    if value is None:
        return default
    if _is_int(value) or isinstance(value, float):
        seconds = float(value)
    elif not isinstance(value, str):
        raise ValueError("duration must be a string or number, got %r" % (value,))
    else:
        match = _DURATION_RE.match(value.strip())
        if not match:
            raise ValueError("invalid duration %r" % (value,))
        seconds = float(match.group(1)) * _DURATION_UNITS[match.group(2)]
    if seconds <= 0:
        raise ValueError("duration must be positive, got %r" % (value,))
    return seconds


# Of docker's --gpus keys only `device`: driver/capabilities/options reach beyond GPUs.
_GPU_ID = r"[A-Za-z0-9][A-Za-z0-9._:-]*"
_GPU_COUNT_RE = re.compile(r"[0-9]+")
# Docker reads a count with Go's Atoi; a 32-bit int fits on every platform it builds for.
GPU_COUNT_MAX = 2**31 - 1
_GPU_DEVICE_RE = re.compile(r'device=%s|"device=%s(?:,%s)*"' % (_GPU_ID, _GPU_ID, _GPU_ID))
_GPU_UNQUOTED_LIST_RE = re.compile(r"device=%s(?:,%s)+" % (_GPU_ID, _GPU_ID))
_GPU_FORMS = (
    "'all', a positive GPU count, 'device=<id>', or '\"device=<id>,<id>,...\"'"
)


def parse_gpus(value):
    """Resolve a `resources.gpus` declaration to its `docker run --gpus` value.

    `None` (no GPUs requested) yields None. Accepted, and returned verbatim as
    a string: `all`; a count from 1 to `GPU_COUNT_MAX`, as an int or a string
    of ASCII digits; or a device selector, `device=<id>` or the docker-quoted
    list `"device=<id>,<id>,..."` (literal double quotes, since docker reads
    the value as CSV), each id starting with a letter or digit followed by
    letters, digits, and `._:-`. Raises `ValueError`
    for anything else -- including docker's other `--gpus` keys, which can
    reach devices beyond GPUs -- so validation and argv assembly share one
    definition of a usable request.
    """
    if value is None:
        return None
    if _is_int(value) and 0 < value <= GPU_COUNT_MAX:
        return str(value)
    if isinstance(value, str):
        if value == "all" or _GPU_DEVICE_RE.fullmatch(value):
            return value
        if _GPU_COUNT_RE.fullmatch(value) and 0 < int(value) <= GPU_COUNT_MAX:
            return value
        if _GPU_UNQUOTED_LIST_RE.fullmatch(value):
            raise ValueError(
                "a device list needs literal double quotes because docker reads "
                "--gpus as CSV; write gpus: '\"%s\"', got %r" % (value, value)
            )
    raise ValueError("must be %s, got %r" % (_GPU_FORMS, value))


def readiness_settings(defn):
    """Resolve a tong's readiness declaration to `(mode, command, timeout_s)`.

    `mode` defaults to `tcp` for the network-facing kinds (mcp/port) when not
    declared; `command` is the optional exec used by `healthcheck`; `timeout_s`
    is the parsed `readiness.timeout` (default 30s). Assumes a validated
    definition, so a portless kind already carries an explicit mode.
    """
    interface = defn.get("interface") or {}
    readiness = defn.get("readiness") or {}
    mode = readiness.get("mode")
    if mode is None:
        mode = "tcp" if interface.get("kind") in ("mcp", "port") else "none"
    timeout_s = parse_duration(readiness.get("timeout"), DEFAULT_READINESS_TIMEOUT_S)
    return mode, readiness.get("command"), timeout_s
