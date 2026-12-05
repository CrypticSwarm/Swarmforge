"""Org definitions in the user layer, and which one applies to a workspace.

An org is one YAML file, `$SWARMFORGE_USER_ASSETS_DIR/orgs/<name>.yaml` (or
`.yml`):

    root: ~/code/acme/org-config/main   # the org config checkout
    gitconfig: ~/.gitconfig-acme        # commit identity
    harnesses:                          # settings each harness declares
      opencode:
        data_dir: ~/.local/share/opencode-acme
        profile: work
    repos:                              # name: repository root
      api: ~/code/acme/api

Every key is optional and any other is refused. A harness accepts the keys its
spec's `org_settings` declares; `data_dir`, like `root`, `gitconfig` and every
repo, is a path: `~` expands and a relative path is refused. Paths need not
exist. Every other harness setting is a string, passed verbatim.

Only the user layer and the listed repos are read, never the workspace: a
repository that could name its org would be handed that org's trusted tongs.
"""

import collections
import dataclasses
import os
import re

from swarmforge import harness, worktrees, yamlite

USER_ASSETS_ENV = "SWARMFORGE_USER_ASSETS_DIR"
ORG_ENV = "SWARMFORGE_ORG"

KEYS = ("root", "gitconfig", "harnesses", "repos")
PATH_VARIABLES = {"root": "SWARMFORGE_ORG_CONFIG_ROOT", "gitconfig": "GITCONFIG_FILE"}
PATH_SETTINGS = frozenset({"data_dir"})

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
NAME_RULE = "letters, digits and '-', starting with a letter or digit"


class OrgError(ValueError):
    """An org is invalid or unknown; str(exc) names the file, directory or path."""


@dataclasses.dataclass(frozen=True)
class Org:
    """One loaded org; paths absolute, absent keys None or empty."""

    name: str
    file: str
    root: str = None
    gitconfig: str = None
    harnesses: dict = dataclasses.field(default_factory=dict)
    repos: dict = dataclasses.field(default_factory=dict)


Resolution = collections.namedtuple("Resolution", "org repo")


def valid_name(text):
    """Whether `text` may name an org or a repo, per `NAME_RULE`."""
    return isinstance(text, str) and bool(_NAME.fullmatch(text))


def _require_name(file, label, text):
    if not valid_name(text):
        raise OrgError("%s: %s %r must be %s" % (file, label, text, NAME_RULE))


def user_assets_dir(env=None):
    """The user layer root, as the Makefile defaults it (~/.swarmforge)."""
    env = os.environ if env is None else env
    return env.get(USER_ASSETS_ENV) or os.path.join(
        os.path.expanduser("~"), ".swarmforge")


def orgs_dir(env=None):
    """Where the org definitions live: `orgs/` in the user layer."""
    return os.path.join(user_assets_dir(env), "orgs")


def _path(file, key, value):
    if not isinstance(value, str) or not value:
        raise OrgError("%s: %s must be a path" % (file, key))
    expanded = os.path.expanduser(value)
    if not os.path.isabs(expanded):
        raise OrgError("%s: %s must be absolute or start with ~, not %r"
                       % (file, key, value))
    return os.path.normpath(expanded)


def _map(file, key, value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise OrgError("%s: %s must be a mapping" % (file, key))
    return value


def _harness_settings(file, name, settings):
    module = harness.get(name)
    if module is None:
        raise OrgError("%s: harnesses.%s: unknown harness (known: %s)"
                       % (file, name, ", ".join(harness.names())))
    declared = module.SPEC.org_settings
    out = {}
    for setting, value in _map(file, "harnesses." + name, settings).items():
        key = "harnesses.%s.%s" % (name, setting)
        if setting not in declared:
            raise OrgError("%s: %s: not a %s setting (known: %s)"
                           % (file, key, name, ", ".join(sorted(declared))))
        if setting in PATH_SETTINGS:
            out[setting] = _path(file, key, value)
        elif isinstance(value, str):
            out[setting] = value
        else:
            raise OrgError("%s: %s must be a string; quote it" % (file, key))
    return out


def make_variables(org, name):
    """The make variables `org` sets to launch harness `name`, by variable.

    `root` and `gitconfig` go to `PATH_VARIABLES`; each of the harness's own
    settings goes to the variable its spec's `org_settings` names. Absent keys
    set nothing, and other harnesses' settings never appear.
    """
    variables = {variable: getattr(org, key)
                 for key, variable in PATH_VARIABLES.items()
                 if getattr(org, key) is not None}
    declared = harness.get(name).SPEC.org_settings
    for setting, value in org.harnesses.get(name, {}).items():
        variables[declared[setting]] = value
    return variables


def launch_variables(resolution, name, env):
    """The org variables a launch of harness `name` passes to make.

    These are `make_variables` for the resolved org less every variable `env`
    sets, even to "", so the environment wins; no `resolution` sets nothing.
    """
    if resolution is None:
        return {}
    return {variable: value
            for variable, value in make_variables(resolution.org, name).items()
            if variable not in env}


def _repos(file, repos):
    out = {}
    seen = {}
    for name, value in _map(file, "repos", repos).items():
        _require_name(file, "repo name", name)
        out[name] = _path(file, "repos." + name, value)
        real = os.path.realpath(out[name])
        if real in seen:
            raise OrgError("%s: repos.%s and repos.%s are the same path %s"
                           % (file, seen[real], name, real))
        seen[real] = name
    return out


def load(name, file):
    """The org `name`, as `file` defines it; OrgError if invalid."""
    _require_name(file, "org name", name)
    try:
        with open(file, encoding="utf-8") as handle:
            data = yamlite.parse_document(handle.read(), unique=True)
    except (OSError, ValueError) as exc:
        raise OrgError("%s: %s" % (file, exc))
    unknown = sorted(set(data) - set(KEYS))
    if unknown:
        raise OrgError("%s: unknown key %s (known: %s)"
                       % (file, ", ".join(unknown), ", ".join(KEYS)))
    paths = {key: _path(file, key, data[key])
             for key in ("root", "gitconfig") if key in data}
    harnesses = {
        name: _harness_settings(file, name, settings)
        for name, settings in _map(file, "harnesses", data.get("harnesses")).items()
    }
    return Org(name, file, harnesses=harnesses,
               repos=_repos(file, data.get("repos")), **paths)


def load_all(directory):
    """Every org in `directory` by name; {} when it does not exist.

    Files are found as `yamlite.definition_files` finds tongs; one invalid
    file, or one name in two files, fails the whole load.
    """
    try:
        files = yamlite.definition_files(directory)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise OrgError("%s: %s" % (directory, exc.strerror or exc))
    orgs = {}
    for name, path in files:
        if name in orgs:
            raise OrgError("%s: org %s is also defined by %s"
                           % (path, name, orgs[name].file))
        orgs[name] = load(name, path)
    return orgs


def _checkouts(listed):
    """A repo's checkouts, as `resolve` defines them, as real paths."""
    real = os.path.realpath(listed)
    try:
        repository = worktrees.find_repository(listed)
    except (worktrees.GitError, worktrees.LayoutError):
        return {real}
    if os.path.realpath(repository.root) != real:
        return {real}
    return {real} | {os.path.realpath(entry.path) for entry in repository.worktrees}


def _innermost(candidates, cwd):
    """The longest checkout holding `cwd`, and the (org, repo) pairs claiming it."""
    real = os.path.realpath(cwd)
    claims = collections.defaultdict(list)
    for org in candidates.values():
        for repo, path in org.repos.items():
            for checkout in _checkouts(path):
                if os.path.commonpath([real, checkout]) == checkout:
                    claims[checkout].append((org, repo))
    if not claims:
        return None, []
    checkout = max(claims, key=len)
    return checkout, claims[checkout]


def resolve(cwd, env, name=None):
    """The org for a command run in `cwd`, as a Resolution, or None.

    `name`, else `SWARMFORGE_ORG` in `env`, picks the org outright; an unknown
    name is an OrgError. Otherwise `cwd` belongs to the org with a repo
    checkout holding it: a repo's checkouts are its listed path and, when that
    path is a repository root, the worktrees git lists for it. The innermost
    checkout wins, and one claimed by more than one repo is an OrgError. `repo` names
    the repo whose checkout holds `cwd`, also for an org picked by name, and
    is None when none does. Only paths are compared; nothing in `cwd` is run
    or read.
    """
    directory = orgs_dir(env)
    known = load_all(directory)
    name = name or env.get(ORG_ENV)
    if name and name not in known:
        raise OrgError("%s: no org %r (known: %s)"
                       % (directory, name, ", ".join(known) or "none"))
    candidates = {name: known[name]} if name else known
    if not candidates:
        return None
    checkout, claims = _innermost(candidates, cwd)
    if len(claims) > 1:
        raise OrgError("%s is a checkout of more than one repo: %s" % (
            checkout, ", ".join("repos.%s in %s" % (repo, org.file)
                                for org, repo in claims)))
    if claims:
        return Resolution(*claims[0])
    return Resolution(known[name], None) if name else None
