"""The host's timezone as an IANA name, for the container's `TZ`.

Read without asking a daemon, from the first of these naming a plain zone:
`TZ` (a zone name, or a path into a zoneinfo tree), then what the
`/etc/localtime` symlink points at, then the first line of `/etc/timezone`.
None does on a host with no zone set, or one too unusual to name, and that
falls back to `Etc/UTC`. The name is not checked against the host's zoneinfo --
the container's own is what counts, and its entrypoint warns about a name it
lacks.

A leaf: nothing in the package is below it.
"""

import os
import re
import sys

FALLBACK = "Etc/UTC"
LOCALTIME = "/etc/localtime"
TIMEZONE_FILE = "/etc/timezone"

# Path segments of letters, digits, `_`, `+` and `-`: no `..`, no absolute path.
_ZONE_NAME = re.compile(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*\Z")

# Files zoneinfo holds that are not zones.
_NOT_ZONES = {"posixrules", "localtime"}

# Linux, macOS and NixOS all link /etc/localtime into a tree of this name.
_ZONEINFO_DIR = "zoneinfo/"


def _is_zone_name(name):
    """Whether `name` reads as a zone under a zoneinfo directory."""
    return bool(_ZONE_NAME.match(name)) and name not in _NOT_ZONES


def _zone_in_path(path):
    """What follows the last `zoneinfo/` in `path`, or empty when none does."""
    _, found, zone = path.rpartition(_ZONEINFO_DIR)
    return zone if found else ""


def _env_zone(environ):
    """`TZ` without the colon glibc allows first, a path read as its zone."""
    tz = environ.get("TZ", "").removeprefix(":")
    return _zone_in_path(tz) if tz.startswith("/") else tz


def _linked_zone(localtime):
    """The zone the symlink `localtime` points at."""
    try:
        return _zone_in_path(os.readlink(localtime))
    except OSError:
        return ""


def _first_line(path):
    """The first line of `path`, stripped, or empty when it cannot be read."""
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.readline().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def host_timezone(environ=None, localtime=LOCALTIME, timezone_file=TIMEZONE_FILE):
    """The host's zone name from the first source naming one, else `FALLBACK`."""
    environ = os.environ if environ is None else environ
    for name in (_env_zone(environ), _linked_zone(localtime), _first_line(timezone_file)):
        if _is_zone_name(name):
            return name
    return FALLBACK


def main(argv):
    """Print the host's zone name, for the Makefile's `TIMEZONE` default."""
    if argv:
        sys.stderr.write("usage: host-timezone\n")
        return 2
    sys.stdout.write("%s\n" % host_timezone())
    return 0
