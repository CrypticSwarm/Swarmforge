#!/usr/bin/env python3
"""The container's user-phase pre-exec driver.

Runs as the anvil user once the root phases are done, sets HOME to the anvil
home, drops the variables its own launch added, hands the argv and the
environment to the harness's `pre_exec` hook, and replaces itself with the
harness binary through execve. A harness that keeps the default hook is exec'd
byte-identically to a direct exec of the binary. When the environment names an
opening-message file, the harness's `opening_prompt` hook puts the message on
the argv first. Invoked as
`HARNESS HOME -- [ARG...]`, where everything after the separator is the
session's own arguments.

The launch sets PYTHONCOERCECLOCALE=0 because the image sets no LANG or LC_*:
CPython's C-locale coercion would otherwise put LC_CTYPE in this process's
environment at interpreter startup, and the exec below would pass it on to the
harness as though the container had been given it.
"""

import os
import signal
import sys

from swarmforge import harness
from swarmforge.harness import init
from swarmforge.harness.spec import (
    OPENING_MESSAGE_FILE_ENV,
    OPENING_MESSAGE_MAX_BYTES,
    provided,
)

USAGE = "usage: python3 -m swarmforge.harness.execute HARNESS HOME -- [ARG...]"

BIN_DIR = "/usr/local/bin"

# Added by this driver's own launch; the exec drops them, run-supplied or not.
LAUNCH_VARS = ("PYTHONPATH", "PYTHONCOERCECLOCALE")

# CPython ignores these at startup, and an ignored disposition survives exec.
IGNORED_SIGNALS = (signal.SIGPIPE, signal.SIGXFSZ)


class OpeningMessageRefused(Exception):
    """The opening message cannot reach the harness, so the session must not start."""


def read_opening_message(path):
    """The text of the opening-message file at `path`.

    Refused when the file cannot be read, holds more than
    OPENING_MESSAGE_MAX_BYTES, is not UTF-8, or holds a NUL byte, which no
    argv word can carry. A refusal never quotes the file's contents.
    """
    try:
        with open(path, "rb") as handle:
            data = handle.read(OPENING_MESSAGE_MAX_BYTES + 1)
    except OSError as err:
        raise OpeningMessageRefused(
            "cannot read the opening message %s: %s" % (path, err.strerror)
        ) from None
    if len(data) > OPENING_MESSAGE_MAX_BYTES:
        raise OpeningMessageRefused(
            "the opening message is over %d bytes" % OPENING_MESSAGE_MAX_BYTES)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise OpeningMessageRefused("the opening message is not UTF-8") from None
    if "\x00" in text:
        raise OpeningMessageRefused("the opening message holds a NUL byte")
    return text


def with_opening_message(spec, argv, path):
    """`argv` with the message in the file at `path` as its opening prompt.

    A harness that waives `opening_prompt` is refused rather than started
    without the message.
    """
    if not provided(spec.opening_prompt):
        raise OpeningMessageRefused(
            "%s takes no opening message: %s"
            % (spec.name, spec.opening_prompt.reason))
    return spec.opening_prompt(argv, read_opening_message(path))


def run(name, home, args, environ, execv=os.execve):
    """Exec the harness registered as `name` with the environment it expects.

    The file exec'd is always BIN_DIR plus the harness's own name, the path
    the entrypoint checked for executability; the hook has the last word on
    the argv and the environment it starts with.
    """
    module = harness.get(name)
    if module is None:
        print("unknown harness: %s" % name, file=sys.stderr)
        return 2
    spec = module.SPEC

    env = dict(environ)
    for var in LAUNCH_VARS:
        env.pop(var, None)
    env["HOME"] = home

    binary = BIN_DIR + "/" + spec.name
    argv = [binary] + list(args)
    message_file = environ.get(OPENING_MESSAGE_FILE_ENV) or ""
    if message_file:
        try:
            argv = with_opening_message(spec, argv, message_file)
        except OpeningMessageRefused as refusal:
            print(refusal, file=sys.stderr)
            return 1
    ctx = init.asset_context(spec, home, environ, cwd=os.getcwd())
    argv, env = spec.pre_exec(ctx, argv, env)
    for sig in IGNORED_SIGNALS:
        signal.signal(sig, signal.SIG_DFL)
    execv(binary, argv, env)
    return 0


def main(argv):
    if len(argv) < 3 or argv[2] != "--":
        print(USAGE, file=sys.stderr)
        return 2
    return run(argv[0], argv[1], argv[3:], os.environ)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
