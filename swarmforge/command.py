"""Run the external commands the `swarmforge` CLI drives: git, tmux and make.

A leaf: nothing in the package is below it.
"""

import contextlib
import os
import signal
import subprocess


class CommandError(Exception):
    """A command failed; str(exc) names it and how it exited.

    `returncode` is its exit status, and None when it could not be run.
    """

    def __init__(self, message, returncode=None):
        super().__init__(message)
        self.returncode = returncode


def not_runnable(argv, exc):
    """The message for `argv` failing to start with the OSError `exc`."""
    return "could not run %s: %s" % (" ".join(argv), exc.strerror or exc)


def make_argv(checkout, target, variables, *flags):
    """`make` with `flags` running `target` from `checkout`'s Makefile.

    `variables` become `VAR=value` arguments. Make expands `$` even in a
    command-line value, so every value has it doubled.
    """
    return (["make", *flags, "-f", os.path.join(checkout, "Makefile"), target]
            + ["%s=%s" % (name, str(value).replace("$", "$$"))
               for name, value in variables.items()])


def run(argv, error=CommandError, capture=False, quiet=False, env=None, text=True):
    """Run `argv`, returning its stdout when `capture` is set, as bytes unless `text`.

    Failure raises `error`, a `CommandError` subclass. Only a captured result
    comes back on stdout; everything else the command says reaches the
    terminal on stderr, so a caller's own stdout holds only what it prints.
    `quiet` discards stderr, for a probe whose failure the caller reports
    itself. stdin is inherited, for ssh and credential prompts.
    """
    try:
        # Raw fd 2: a caller's `sys.stderr` may be a stream with no fileno.
        completed = subprocess.run(
            argv, text=text, env=env,
            stdout=subprocess.PIPE if capture else 2,
            stderr=subprocess.DEVNULL if quiet else None)
    except OSError as exc:
        raise error(not_runnable(argv, exc))
    if completed.returncode != 0:
        raise error("%s exited %d" % (" ".join(argv), completed.returncode),
                    completed.returncode)
    return completed.stdout if capture else None


@contextlib.contextmanager
def _handling(handlers):
    """Install `handlers`, a handler per signal, for the duration; a signal ignored on entry stays ignored."""
    previous = {}
    try:
        for signum, handler in handlers.items():
            current = signal.getsignal(signum)
            if current is signal.SIG_IGN:
                continue
            previous[signum] = current
            signal.signal(signum, handler)
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)


def _end_by(signum):
    """End this process by `signum`'s default action; returns only if that action does not end it."""
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def run_foreground(argv, on_hangup=None):
    """Run `argv` on this terminal as this process's child; its `Popen.returncode`.

    This process waits as `argv`'s parent rather than exec'ing it, for a
    hangup. When this process leads its session, as the command a tmux
    window runs, a hangup reaches it alone; its exit then hangs up the
    terminal's foreground group, `argv` and everything under it included.
    make neither passes a SIGHUP on nor exits before its children, so as
    the leader it would leave them running. A SIGHUP therefore ends this
    process by its default action, once `on_hangup`, if given, has run.
    SIGTERM is passed on to `argv`; SIGINT and SIGQUIT, which the terminal
    sends the whole group, only leave this waiting for it.
    """
    children = []

    def wait_on(signum, frame):
        pass

    def pass_on(signum, frame):
        for child in children:
            child.send_signal(signum)

    def hang_up(signum, frame):
        try:
            on_hangup()
        finally:
            _end_by(signum)

    handlers = {signal.SIGINT: wait_on, signal.SIGQUIT: wait_on,
                signal.SIGTERM: pass_on}
    if on_hangup is not None:
        handlers[signal.SIGHUP] = hang_up
    with _handling(handlers):
        try:
            children.append(subprocess.Popen(argv))
        except OSError as exc:
            raise CommandError(not_runnable(argv[:1], exc))
        return children[0].wait()


def exit_status(returncode):
    """The exit status for a child's `returncode`; for a signal's, this process ends by that signal instead.

    A caller then sees what it would have seen had this process exec'd the
    child. A signal whose default action does not end a process falls back
    to 128 + its number.
    """
    if returncode >= 0:
        return returncode
    signum = -returncode
    _end_by(signum)
    return 128 + signum
