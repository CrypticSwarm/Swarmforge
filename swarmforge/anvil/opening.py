"""An opening message's way from the host into the anvil, as a file.

The text never rides a host command line, where `ps` shows it and a recipe's
shell would expand it; only the file's path does. run-anvil mounts the file
read-only at OPENING_MESSAGE_CONTAINER_PATH, names that path in
OPENING_MESSAGE_FILE_ENV, and once the launch is over removes it if it is a
private copy: a file in this user's own directory under the system temp dir.
A file anywhere else is mounted the same way and never removed.
"""

import os
import stat

from swarmforge.gitguard import UNSPELLABLE, spellable
from swarmforge.harness.spec import OPENING_MESSAGE_FILE_ENV
from swarmforge.privatefile import (
    PrivateFileError,
    check_private_directory,
    user_temp_dir,
)

OPENING_MESSAGE_CONTAINER_PATH = "/tmp/swarmforge-opening-message"


class OpeningMessageError(Exception):
    """An opening message refused on the host; str(exc) never quotes it."""


def opening_message_dir():
    """The directory holding private copies."""
    return user_temp_dir("opening-message")


def _check_readable_regular_file(path):
    """Raise OpeningMessageError unless `path` opens for reading as a regular file.

    Opened without blocking, so a FIFO named here cannot hang the launch.
    """
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            regular = stat.S_ISREG(os.fstat(descriptor).st_mode)
        finally:
            os.close(descriptor)
    except OSError as exc:
        raise OpeningMessageError("cannot read the opening message %s (%s)"
                                  % (path, exc.strerror or exc)) from None
    if not regular:
        raise OpeningMessageError(
            "the opening message %s is not a regular file" % path)


def opening_message_source(path):
    """`path` made absolute, once it is a readable regular file a docker `-v` can name."""
    path = os.path.abspath(path)
    if not spellable(path):
        raise OpeningMessageError("the opening message %s %s" % (path, UNSPELLABLE))
    _check_readable_regular_file(path)
    return path


def opening_message_args(path):
    """The `docker run` options handing the anvil the message at `path`, if any."""
    if not path:
        return []
    return ["-v", "%s:%s:ro" % (path, OPENING_MESSAGE_CONTAINER_PATH),
            "-e", "%s=%s" % (OPENING_MESSAGE_FILE_ENV, OPENING_MESSAGE_CONTAINER_PATH)]


def _private_copy(path):
    """`path` resolved, if it is a regular file directly in `opening_message_dir()`.

    None otherwise. The directory part is resolved the way the kernel walks it,
    symlinks before `..`, and the directory must still pass
    `check_private_directory`; the file itself must not be a symlink.
    """
    name = os.path.basename(path)
    if name in ("", os.curdir, os.pardir):
        return None
    directory = opening_message_dir()
    parent = os.path.realpath(os.path.dirname(path) or os.curdir)
    if parent != os.path.realpath(directory):
        return None
    resolved = os.path.join(parent, name)
    try:
        check_private_directory(directory)
        if stat.S_ISREG(os.lstat(resolved).st_mode):
            return resolved
    except (OSError, PrivateFileError):
        pass
    return None


def discard_opening_message_copy(path):
    """Remove `path` if it is a private copy; anything else is left alone."""
    resolved = _private_copy(path) if path else None
    if resolved:
        try:
            os.unlink(resolved)
        except OSError:
            pass
