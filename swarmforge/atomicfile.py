"""Replace a file's contents in one rename, so no reader sees it half-written.

A leaf: nothing in the package is below it.
"""

import os
import tempfile


def replace_file(path, text, mode=None, errors="strict"):
    """Put `text` at `path` through a temporary file beside it, renamed over it.

    The rename replaces a file or a symlink at `path`, the link itself rather
    than what it names; a directory there raises. The text is written as UTF-8
    with no newline translation, encoding per `errors`. The file is mode 0600,
    or `mode` when one is named. On any failure the temporary file is removed
    and the error raised.
    """
    directory, base = os.path.split(os.path.abspath(path))
    descriptor, temporary = tempfile.mkstemp(
        prefix="." + base + ".", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", errors=errors,
                       newline="") as handle:
            handle.write(text)
        if mode is not None:
            os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        if os.path.lexists(temporary):
            os.unlink(temporary)
        raise
