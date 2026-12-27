"""Container paths compared the way docker resolves a bind destination.

A leaf: nothing in the package is below it.
"""

import posixpath


def normalize_mount_target(path):
    """A mount target as docker resolves a bind destination.

    Collapses `.`/`..`/repeated separators so the spellings of one destination
    compare equal. `posixpath.normpath` keeps exactly two leading slashes; docker
    does not, so `//run` must not be told apart from `/run` here either.
    """
    return "/" + posixpath.normpath(path).lstrip("/")


def targets_overlap(one, other):
    """True if two mount destinations are the same path or nest inside each other."""
    one, other = normalize_mount_target(one), normalize_mount_target(other)
    return (
        one == other
        or one.startswith(other.rstrip("/") + "/")
        or other.startswith(one.rstrip("/") + "/")
    )
