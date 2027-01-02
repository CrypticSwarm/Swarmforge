"""Run git against exactly the repository `-C` names.

A leaf: nothing in the package is below it.
"""

import os
import subprocess

# `-C` does not override these: exported, they point git at another repository.
REPO_ENVIRONMENT = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
)


def git_environment():
    """`os.environ` less `REPO_ENVIRONMENT`, so `-C` alone picks the repository."""
    return {key: value for key, value in os.environ.items()
            if key not in REPO_ENVIRONMENT}


def git_output(cwd, *args, options=(), errors="strict"):
    """Stdout of a git command run with `git_environment`, or None if git failed or is not installed.

    `options` are git's own, placed before `-C`; `errors` is how output that
    does not decode is read. Stdin is /dev/null.
    """
    try:
        completed = subprocess.run(
            ["git", *options, "-C", cwd] + list(args), capture_output=True,
            text=True, errors=errors, stdin=subprocess.DEVNULL,
            env=git_environment())
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()
