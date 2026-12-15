"""Write a file into a directory only this user can write.

A new file is created mode 0600, and a symlink at its name is refused rather
than followed. For files the host keeps under a shared location such as the
system temp dir, where another user could plant the directory or a symlink at a
predictable name before the first write.

A leaf: nothing in the package is below it.
"""

import os
import stat
import tempfile


class PrivateFileError(Exception):
    """A private file could not be written; str(exc) says why."""


def user_temp_dir(purpose):
    """This user's directory for `purpose` under the system temp dir.

    Named by the uid, so users sharing the temp dir never share it. Only the
    path is computed: `check_private_directory` creates and checks it.
    """
    return os.path.join(tempfile.gettempdir(),
                        "swarmforge-%s-%d" % (purpose, os.getuid()))


def user_temp_dir_env():
    """The environment that gives a process this one's `user_temp_dir`s.

    TMPDIR is the first place `tempfile.gettempdir` looks.
    """
    return {"TMPDIR": tempfile.gettempdir()}


def check_private_directory(directory):
    """Create `directory` mode 0700 if absent; check only this user can write it.

    It must be a plain directory, not a symlink to one, owned by this user and
    writable by neither group nor others; read and search bits are not checked.
    Raises PrivateFileError otherwise, or when it cannot be created or examined.
    """
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        info = os.lstat(directory)
    except OSError as exc:
        raise PrivateFileError("could not prepare %s (%s)"
                               % (directory, exc.strerror or exc)) from exc
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() \
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise PrivateFileError(
            "%s is not a plain directory this user alone can write" % directory)


def write_private_file(path, data):
    """Write `data` to `path`, mode 0600 when created, replacing what was there.

    An existing file is truncated and keeps its mode. `data` is str or bytes.
    The directory holding `path` is checked first, as `check_private_directory`
    does, and a symlink at `path` fails the write rather than being followed.
    Raises PrivateFileError on any refusal.
    """
    check_private_directory(os.path.dirname(path))
    mode = "wb" if isinstance(data, bytes) else "w"
    try:
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, mode) as handle:
            handle.write(data)
    except OSError as exc:
        raise PrivateFileError("could not write %s (%s)"
                               % (path, exc.strerror or exc)) from exc
