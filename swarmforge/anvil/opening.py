"""An opening message's way from the host into the anvil, as a file.

The text never rides a host command line, where `ps` shows it and a recipe's
shell would expand it; only the file's path does. run-anvil mounts the file
read-only at OPENING_MESSAGE_CONTAINER_PATH, names that path in
OPENING_MESSAGE_FILE_ENV, and once the launch is over removes it if it is a
private copy: a file in this user's own directory under the system temp dir,
where `write_opening_message_copy` writes every one. A file anywhere else is
mounted the same way and never removed.
"""

import os
import secrets
import stat

from swarmforge.gitguard import UNSPELLABLE, spellable
from swarmforge.harness.spec import (
    OPENING_MESSAGE_FILE_ENV,
    decode_opening_message,
    read_opening_message,
)
from swarmforge.privatefile import (
    PrivateFileError,
    check_private_directory,
    user_temp_dir,
    write_private_file,
)

OPENING_MESSAGE_CONTAINER_PATH = "/tmp/swarmforge-opening-message"


class OpeningMessageError(Exception):
    """An opening message refused on the host; str(exc) never quotes it."""


def opening_message_dir():
    """The directory holding private copies."""
    return user_temp_dir("opening-message")


def check_opening_message(data):
    """`data` if `decode_opening_message` accepts it; else raises OpeningMessageError."""
    try:
        decode_opening_message(data)
    except ValueError as exc:
        raise OpeningMessageError(str(exc)) from None
    return data


def read_opening_message_file(path):
    """The UTF-8 bytes `read_opening_message` gives for `path`, refusing as OpeningMessageError."""
    try:
        return read_opening_message(path).encode("utf-8")
    except ValueError as exc:
        raise OpeningMessageError(str(exc)) from None


def write_opening_message_copy(data):
    """Write `data` to a new unguessable name in `opening_message_dir()`; its path.

    A write that fails part way leaves no copy behind.
    """
    path = os.path.join(opening_message_dir(), "message-" + secrets.token_hex(16))
    try:
        write_private_file(path, check_opening_message(data))
    except PrivateFileError as exc:
        discard_opening_message_copy(path)
        raise OpeningMessageError(str(exc)) from None
    return path


def opening_message_source(path):
    """`path` made absolute, once a docker `-v` can name it and its message reads."""
    path = os.path.abspath(path)
    if not spellable(path):
        raise OpeningMessageError("the opening message %s %s" % (path, UNSPELLABLE))
    read_opening_message_file(path)
    return path


def opening_message_args(path):
    """The `docker run` options handing the anvil the message at `path`, if any."""
    if not path:
        return []
    return ["-v", "%s:%s:ro" % (path, OPENING_MESSAGE_CONTAINER_PATH),
            "-e", "%s=%s" % (OPENING_MESSAGE_FILE_ENV, OPENING_MESSAGE_CONTAINER_PATH)]


def private_opening_message_copy(path):
    """`path` resolved, if it is a private copy: a regular file directly in `opening_message_dir()`.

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


def take_opening_message_copy(path):
    """The private copy at `path`, as `private_opening_message_copy` resolves it; None if nothing is there.

    Anything else at `path` is refused as OpeningMessageError and left alone.
    """
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        pass
    own = private_opening_message_copy(path)
    if not own:
        raise OpeningMessageError(
            "the opening message %s is not a private copy, so it was left alone"
            % path)
    return own


def discard_opening_message_copy(path):
    """Remove `path` if it is a private copy; anything else is left alone."""
    resolved = private_opening_message_copy(path) if path else None
    if resolved:
        try:
            os.unlink(resolved)
        except OSError:
            pass
