#!/usr/bin/env python3
"""Fixtures shared by more than one swarmforge.anvil test module."""

import os
import shutil
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the launcher's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarmforge import tongs


# Shaped like a run_agent_container invocation with NETWORK=user-net set.
ANVIL_ARGV = [
    "docker", "run", "-it", "--rm", "--name", "claude-myproject",
    "--network", "user-net",
    "-e", "SWARMFORGE_UID=1000",
    "-e", "TZ=Etc/UTC",
    "-v", "/home/me/proj:/workspace",
    # A path with a space proves one argv word is forwarded whole, never re-split.
    "-v", "/home/me/my proj:/repos/me/my proj",
    "claude-code:local",
    "--some-harness-arg",
]


def _merged(name, defn, source=tongs.WORKSPACE):
    """A one-entry merged set as merge_tongs would return it."""
    return {name: {"source": source, "definition": defn}}


# Quoting and `$` that a shell or make would act on, were it ever on a command line.
OPENING_TEXT = "-start here: echo $HOME `id` 'quoted' \"more\"\n"


def write_message(path, data=OPENING_TEXT.encode()):
    """Write `data` to a new file at `path`; returns `path`."""
    with open(path, "wb") as handle:
        handle.write(data)
    return path


def private_tempdir(case):
    """Put the system temp dir, so every private directory, in a fresh dir for `case`."""
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="swarmforge-tmpdir-"))
    case.addCleanup(shutil.rmtree, tmp, True)
    patch = mock.patch.object(tempfile, "tempdir", tmp)
    patch.start()
    case.addCleanup(patch.stop)
    return tmp
