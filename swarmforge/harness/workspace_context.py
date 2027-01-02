"""The workspace-context phase: tell the harness its workspace holds several repos.

It runs as the anvil user, after the root phases, so a file or directory the
agent could plant in the persistent home reaches nothing the agent could not
write itself.
"""

import json
import os
import stat
import sys

from swarmforge.atomicfile import replace_file
from swarmforge.config.merge_toml_mcp import strip_block
from swarmforge.gitenv import git_output
from swarmforge.harness.init import resolve_dest
from swarmforge.harness.spec import provided

REPOS_ENV = "SWARMFORGE_WORKSPACE_REPOS"

BEGIN = "<!-- swarmforge:workspace-context:begin -->"
END = "<!-- swarmforge:workspace-context:end -->"

RULES = """\
Each repo keeps its own `AGENTS.md`: read it before working in that repo.
Commits are per repo: commit in each repo you changed, separately.
Swarmforge tong tools that act on a repository take a `repo` argument naming one of these repos.
Put nothing at the workspace root, outside the repos: it belongs to none of them.
"""


def parse_repos(value):
    """The `(name, path)` pairs a SWARMFORGE_WORKSPACE_REPOS value lists.

    The value is a non-empty JSON array of `{"name", "path"}` objects, each
    name and path non-empty and free of control characters, and each path the
    repo's absolute container path. Raises ValueError for anything else.
    """
    try:
        entries = json.loads(value)
    except ValueError as err:
        raise ValueError("%s is not JSON: %s" % (REPOS_ENV, err)) from None
    if not isinstance(entries, list) or not entries:
        raise ValueError("%s is not a non-empty JSON array" % REPOS_ENV)
    repos = []
    for entry in entries:
        name = entry.get("name") if isinstance(entry, dict) else None
        path = entry.get("path") if isinstance(entry, dict) else None
        if not all(isinstance(text, str) and text and text.isprintable()
                   for text in (name, path)) or not os.path.isabs(path):
            raise ValueError(
                "%s holds an entry that is not a name and an absolute path: %s"
                % (REPOS_ENV, json.dumps(entry)))
        repos.append((name, path))
    return repos


def starting_head(path):
    """What the repo at `path` has checked out, as the section words it.

    Reads HEAD with plumbing that runs no hooks and no fsmonitor, through the
    command-line safe.directory so git reads a repo another uid owns. A HEAD
    that cannot be read is reported as such, with a warning, rather than
    failing a session git itself can still explain.
    """
    def git(*args):
        return git_output(path, *args, options=("-c", "safe.directory=" + path),
                          errors="replace")

    branch = git("symbolic-ref", "--quiet", "--short", "HEAD")
    if branch:
        return "on branch `%s`" % branch
    commit = git("rev-parse", "--verify", "--quiet", "--short", "HEAD")
    if commit:
        return "detached at `%s`" % commit
    print("Warning: cannot read the HEAD of the repo at %s" % path,
          file=sys.stderr)
    return "with a HEAD that could not be read"


def section(heads):
    """The section for `(name, path, head)` triples, from the BEGIN line to the END line."""
    lines = [
        BEGIN,
        "",
        "## Multi-repo workspace",
        "",
        "This session's workspace holds several git repos, not one checkout:",
        "",
    ]
    lines += ["- `%s` at `%s`, %s at session start" % head for head in heads]
    return "\n".join(lines) + "\n\n" + RULES + END + "\n"


def with_section(text, heads):
    """`text` with the section after it, starting on a line of its own."""
    kept = strip_block(text, BEGIN, END)
    if kept and not kept.endswith("\n"):
        kept += "\n"
    return kept + section(heads)


def read_text(path):
    """The text of `path`, None when nothing is there; bytes survive a round trip."""
    try:
        with open(path, encoding="utf-8", errors="surrogateescape",
                  newline="") as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def write_text(path, text):
    """Replace `path` with `text`, keeping a regular file's mode, else 0644."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        status = None
    mode = (stat.S_IMODE(status.st_mode)
            if status and stat.S_ISREG(status.st_mode) else 0o644)
    replace_file(path, text, mode=mode, errors="surrogateescape")


def apply(spec, ctx, environ, head=starting_head):
    """Bring the instructions file `spec` declares in line with this session.

    With SWARMFORGE_WORKSPACE_REPOS set, the file gets one section, the same
    text for every harness, naming each repo, its path, and the HEAD it starts
    on, after whatever the config layers put there; a relaunch replaces the
    section rather than adding one. The file is written with `replace_file`. A malformed value raises ValueError and a
    file that cannot be written raises OSError, either of which stops the
    session: the launcher sets the variable only in a workspace session, and
    an agent started with no word of its repos would treat the workspace as
    one.

    Without the variable, the lines of a section an earlier session left in a
    file that outlives the container are removed and the rest kept, and a
    removal that fails is a warning, since a single-repo session does not need
    it. A file with no section, or none at all, is not touched.
    """
    if not provided(spec.instructions_file):
        return
    path = resolve_dest(spec.instructions_file, ctx.home, ctx.config_dest)
    value = environ.get(REPOS_ENV) or ""
    if not value:
        try:
            text = read_text(path)
            kept = strip_block(text or "", BEGIN, END)
            if text is not None and kept != text:
                write_text(path, kept)
        except OSError as err:
            print("Warning: cannot remove the workspace context from %s: %s"
                  % (path, err), file=sys.stderr)
        return
    heads = [(name, repo, head(repo)) for name, repo in parse_repos(value)]
    write_text(path, with_section(read_text(path) or "", heads))
