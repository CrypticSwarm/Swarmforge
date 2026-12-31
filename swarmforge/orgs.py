"""Org definitions in the user layer, and which one applies to a workspace.

An org is one YAML file, `$SWARMFORGE_USER_ASSETS_DIR/orgs/<name>.yaml` (or
`.yml`):

    root: ~/code/acme/org-config/main   # the org config checkout
    gitconfig: ~/.gitconfig-acme        # commit identity
    harnesses:                          # settings each harness declares
      opencode:
        data_dir: ~/.local/share/opencode-acme
        args: --profile work
    repos:                              # name: repository root
      api: ~/code/acme/api
      web: ~/code/acme/web
    projects:                           # repos worked on together
      storefront:
        root: ~/code/acme/storefront    # the project's layout root
        repos: [api, web]               # its repos, ones the org lists

Every key is optional and any other is refused. A harness accepts the keys its
spec's `org_settings` declares; one its `removed_org_settings` names is refused
with that key's hint. `data_dir`, like `root`, `gitconfig`, every repo and
every project root, is a path: `~` expands and a relative path is refused.
Paths need not exist. Every other harness setting is a string, passed verbatim.

A project's name follows the repo-name rule and is no repo's name in its org.
Its root may not overlap, at, under or over, any repo checkout (as `resolve`
reads them) or other project root, in its org or any other, so no directory
is claimed by both a project and a checkout, or by two projects.

Only the user layer and the listed repos are read, never the workspace: a
repository that could name its org would be handed that org's trusted tongs.

It also states where each tong layer's directory defaults to, as the
Makefile does.

`create` writes a new file and never overwrites one. `add_repo` and
`remove_repo` change one `repos` entry, `add_project` adds one `projects`
entry, and `add_project_repo` and `remove_project_repo` change one line of
a project's `repos`, keeping every other line of the file as written, since
these files are edited by hand.
"""

import collections
import dataclasses
import os
import re
import stat
import tempfile

from swarmforge import harness, worktrees, yamlite

USER_ASSETS_ENV = "SWARMFORGE_USER_ASSETS_DIR"
ORG_ASSETS_ENV = "SWARMFORGE_ORG_ASSETS_DIR"
REPO_TONGS_ENV = "SWARMFORGE_REPO_TONGS_DIR"
ORG_ENV = "SWARMFORGE_ORG"

KEYS = ("root", "gitconfig", "harnesses", "repos", "projects")
PROJECT_KEYS = ("root", "repos")
PATH_VARIABLES = {"root": "SWARMFORGE_ORG_CONFIG_ROOT", "gitconfig": "GITCONFIG_FILE"}
PATH_SETTINGS = frozenset({"data_dir"})

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
NAME_RULE = "letters, digits and '-', starting with a letter or digit"


class OrgError(ValueError):
    """An org is invalid or unknown; str(exc) names the file, directory or path."""


@dataclasses.dataclass(frozen=True)
class Project:
    """One project of an org: its absolute layout root and its repos' names, in order."""

    root: str
    repos: tuple


@dataclasses.dataclass(frozen=True)
class Org:
    """One loaded org; paths absolute, absent keys None or empty."""

    name: str
    file: str
    root: str = None
    gitconfig: str = None
    harnesses: dict = dataclasses.field(default_factory=dict)
    repos: dict = dataclasses.field(default_factory=dict)
    projects: dict = dataclasses.field(default_factory=dict)


Resolution = collections.namedtuple("Resolution", "org repo checkout project",
                                    defaults=(None, None))


def valid_name(text):
    """Whether `text` may name an org or a repo, per `NAME_RULE`."""
    return isinstance(text, str) and bool(_NAME.fullmatch(text))


def _require_name(file, label, text, hint=""):
    if not valid_name(text):
        raise OrgError("%s: %s %r must be %s%s"
                       % (file, label, text, NAME_RULE, hint))


def _env_dir(env, variable, default):
    """The directory `env` names in `variable`; `default` when unset or empty."""
    return env.get(variable) or default


def assets_dir(root):
    """The `.swarmforge` dir under `root`: a home, an org root or a workspace."""
    return os.path.join(root, ".swarmforge")


def tongs_dir(root):
    """The tong definitions under `root`; "" when `root` is ""."""
    return os.path.join(root, "tongs") if root else ""


def user_assets_dir(env=None):
    """The user layer root, as the Makefile defaults it (~/.swarmforge)."""
    env = os.environ if env is None else env
    return _env_dir(env, USER_ASSETS_ENV, assets_dir(os.path.expanduser("~")))


def org_assets_dir(org_root, env=None):
    """The org layer root for `org_root`, as the Makefile defaults it.

    The default is `assets_dir(org_root)`, or "" when there is no org root.
    """
    env = os.environ if env is None else env
    return _env_dir(env, ORG_ASSETS_ENV,
                    assets_dir(org_root) if org_root else "")


def repo_tongs_dir(checkout, env=None):
    """The repo layer's tongs dir, `tongs/` in the Swarmforge `checkout`."""
    env = os.environ if env is None else env
    return _env_dir(env, REPO_TONGS_ENV, tongs_dir(checkout))


def tong_layer_dirs(env, org_root, checkout, workspace):
    """The (layer, directory) pairs a launch discovers tongs in, lowest first.

    The layers are those `swarmforge.tongs.LAYERS` names, filtered as the
    Makefile's launch passes them: user, org and repo only when their
    directory is set and exists, the workspace layer unless `workspace` is
    None. `workspace` is the root `swarmforge.workspace.resolve` gives.
    """
    trusted = (
        ("user", tongs_dir(user_assets_dir(env))),
        ("org", tongs_dir(org_assets_dir(org_root, env))),
        ("repo", repo_tongs_dir(checkout, env)),
    )
    present = [(layer, directory) for layer, directory in trusted
               if directory and os.path.exists(directory)]
    if workspace is None:
        return present
    return present + [("workspace", tongs_dir(assets_dir(workspace)))]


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


def shared_data_dir(home, harness_name):
    """The data dir a harness uses for every org without its own, under `home`.

    The Makefile's `harness_data_dir` falls back to this, with `$(HOME)`,
    when `DATA_DIR` is unset or empty.
    """
    return "%s/.local/share/%s" % (home, harness_name)


def org_data_dir(harness_name, org_name):
    """The conventional data dir of `harness_name` for org `org_name`.

    It is the shared one with `-<org>` appended, so per-org dirs already in
    that layout are picked up as they are.
    """
    return os.path.expanduser(shared_data_dir("~", harness_name)) + "-" + org_name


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
            hint = module.SPEC.removed_org_settings.get(
                setting, "known: " + ", ".join(sorted(declared)))
            raise OrgError("%s: %s: not a %s setting (%s)" % (file, key, name, hint))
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


def org_root(resolution, env):
    """The org config root a launch uses: the environment's, else the org's.

    `env` setting `PATH_VARIABLES["root"]`, even to "", wins as it does in
    `launch_variables`; otherwise the resolved org's `root`, or None.
    """
    variable = PATH_VARIABLES["root"]
    if variable in env:
        return env[variable]
    return resolution.org.root if resolution else None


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


def _require_known(file, prefix, data, known):
    """Refuse a key of `data` outside `known`; `prefix` leads the key's label."""
    unknown = sorted(set(data) - set(known))
    if unknown:
        raise OrgError("%s: %sunknown key %s (known: %s)"
                       % (file, prefix, ", ".join(unknown), ", ".join(known)))


def _projects(file, projects, repos):
    out = {}
    for name, entry in _map(file, "projects", projects).items():
        key = "projects." + name
        _require_name(file, "project name", name)
        if name in repos:
            raise OrgError("%s: %s is also a repo's name" % (file, key))
        entry = _map(file, key, entry)
        _require_known(file, key + ": ", entry, PROJECT_KEYS)
        root = _path(file, key + ".root", entry.get("root"))
        listed = entry.get("repos")
        if not isinstance(listed, list) or not listed:
            raise OrgError("%s: %s.repos must be a non-empty list of repo names"
                           % (file, key))
        for repo in listed:
            _require_listed("%s: %s.repos" % (file, key), "repo", repos, repo)
            if listed.count(repo) > 1:
                raise OrgError("%s: %s.repos lists %s twice" % (file, key, repo))
        out[name] = Project(root, tuple(listed))
    return out


def load(name, file):
    """The org `name`, as `file` defines it; OrgError if invalid."""
    _require_name(file, "org name", name)
    try:
        with open(file, encoding="utf-8") as handle:
            text = handle.read()
    except (OSError, ValueError) as exc:
        raise OrgError("%s: %s" % (file, exc))
    return _parse(name, file, text)


def _parse(name, file, text):
    try:
        data = yamlite.parse_document(text, unique=True)
    except ValueError as exc:
        raise OrgError("%s: %s" % (file, exc))
    _require_known(file, "", data, KEYS)
    paths = {key: _path(file, key, data[key])
             for key in ("root", "gitconfig") if key in data}
    harnesses = {
        name: _harness_settings(file, name, settings)
        for name, settings in _map(file, "harnesses", data.get("harnesses")).items()
    }
    repos = _repos(file, data.get("repos"))
    return Org(name, file, harnesses=harnesses, repos=repos,
               projects=_projects(file, data.get("projects"), repos), **paths)


def _require_listed(where, kind, known, name):
    """`known[name]`; else an OrgError at `where` listing the `kind` names `known` has."""
    if not isinstance(name, str) or name not in known:
        raise OrgError("%s: no %s %r (known: %s)"
                       % (where, kind, name, ", ".join(known) or "none"))
    return known[name]


def _require_org(env, known, name):
    """The org `name` among `known`; OrgError listing the known ones."""
    return _require_listed(orgs_dir(env), "org", known, name)


def get(env, name):
    """The org `name`; OrgError listing the known ones when there is none."""
    return _require_org(env, load_all(orgs_dir(env)), name)


def load_one(env, name):
    """The org `name` as `get` finds it, reading no other org's file.

    A project root overlapping a checkout or another project root, which
    `load_all` refuses across every org, goes unchecked here, even within
    this one.
    """
    return load(name, _require_org(env, org_files(orgs_dir(env)), name))


def org_files(directory):
    """Each org file in `directory` by org name, unread; {} when it does not exist.

    Files are found as `yamlite.definition_files` finds tongs; one name in
    two files is an OrgError.
    """
    try:
        files = yamlite.definition_files(directory)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise OrgError("%s: %s" % (directory, exc.strerror or exc))
    found = {}
    for name, path in files:
        if name in found:
            raise OrgError("%s: org %s is also defined by %s"
                           % (path, name, found[name]))
        found[name] = path
    return found


def load_all(directory):
    """Every org `org_files` finds in `directory`, by name; one invalid file fails the whole load.

    Beyond what `load` refuses, a project root overlapping a repo checkout
    or another project root, in any of the orgs, fails it too.
    """
    loaded = {name: load(name, path) for name, path in org_files(directory).items()}
    _refuse_overlaps(loaded.values())
    return loaded


def _overlaps(path, other):
    return _within(path, other) or _within(other, path)


def _project_overlapping(listing, paths, skip=None):
    """The first project root in `listing` overlapping one of `paths`, or None.

    It is given as (org, project name, root, path), `root` and `path` real
    paths, one at or under the other. `skip`, an (org file, project name)
    pair, is passed over.
    """
    for org in listing:
        for name, project in org.projects.items():
            root = os.path.realpath(project.root)
            if (org.file, name) == skip:
                continue
            for path in paths:
                if _overlaps(root, path):
                    return org, name, root, path
    return None


def _refuse_overlaps(listing):
    """Refuse a project root in `listing` overlapping another or a repo checkout.

    The OrgError names both real paths.
    """
    listing = list(listing)
    if not any(org.projects for org in listing):
        return
    for org in listing:
        for name, project in org.projects.items():
            clash = _project_overlapping(
                listing, [os.path.realpath(project.root)], (org.file, name))
            if clash:
                other, other_name, other_root, root = clash
                raise OrgError("%s: projects.%s.root %s overlaps projects.%s.root %s in %s"
                               % (org.file, name, root, other_name, other_root, other.file))
        for repo, path in org.repos.items():
            clash = _project_overlapping(listing, _checkouts(path))
            if clash:
                other, other_name, root, checkout = clash
                raise OrgError("%s: projects.%s.root %s overlaps checkout %s of repos.%s in %s"
                               % (other.file, other_name, root, checkout, repo, org.file))


def _repository_checkouts(path):
    """(root, root and every worktree) of the repository holding `path`, as real paths.

    (None, empty set) when `path` is in no repository.
    """
    try:
        repository = worktrees.find_repository(path)
    except (worktrees.GitError, worktrees.LayoutError):
        return None, set()
    root = os.path.realpath(repository.root)
    return root, {root} | {os.path.realpath(entry.path)
                           for entry in repository.worktrees}


def _checkouts(listed):
    """A repo's checkouts, as `resolve` defines them, as real paths."""
    real = os.path.realpath(listed)
    root, checkouts = _repository_checkouts(listed)
    return checkouts if root == real else {real}


def is_checkout(path):
    """Whether `path` is a repository's root or one of its worktrees."""
    return os.path.realpath(path) in _repository_checkouts(path)[1]


def _within(path, directory):
    return os.path.commonpath([path, directory]) == directory


def project_holding(listing, path):
    """(org, project name, real root) of the project in `listing` whose real root holds `path`'s, or None."""
    real = os.path.realpath(path)
    for org in listing:
        for name, entry in org.projects.items():
            root = os.path.realpath(entry.root)
            if _within(real, root):
                return org, name, root
    return None


def _innermost(candidates, cwd):
    """The longest checkout or project root holding `cwd`, and the Resolutions claiming it."""
    real = os.path.realpath(cwd)
    claims = collections.defaultdict(list)
    for org in candidates.values():
        for repo, path in org.repos.items():
            for checkout in _checkouts(path):
                if _within(real, checkout):
                    claims[checkout].append(Resolution(org, repo, checkout))
    held = project_holding(candidates.values(), real)
    if held:
        org, project, root = held
        claims[root].append(Resolution(org, None, None, project))
    if not claims:
        return None, []
    checkout = max(claims, key=len)
    return checkout, claims[checkout]


def resolve(cwd, env, name=None):
    """The org for a command run in `cwd`, as a Resolution, or None.

    `picked_name(name, env)` picks the org outright; an unknown
    name is an OrgError. Otherwise `cwd` belongs to the org with a repo
    checkout or project root holding it: a repo's checkouts are its listed
    path and, when that path is a repository root, the worktrees git lists for
    it. The innermost checkout wins, and one claimed by more than one repo is
    an OrgError. `repo` names the repo whose checkout holds `cwd`, and `checkout`
    that checkout's real path; `project` names the project whose root holds
    it instead. Each is set also for an org picked by name, and None when
    nothing of that org holds `cwd`. Only paths are compared; nothing in `cwd`
    is run or read.
    """
    known = load_all(orgs_dir(env))
    name = picked_name(name, env)
    if name:
        _require_org(env, known, name)
    candidates = {name: known[name]} if name else known
    if not candidates:
        return None
    checkout, claims = _innermost(candidates, cwd)
    if len(claims) > 1:
        raise OrgError("%s is a checkout of more than one repo: %s" % (
            checkout, ", ".join("repos.%s in %s" % (claim.repo, claim.org.file)
                                for claim in claims)))
    if claims:
        return claims[0]
    return Resolution(known[name], None) if name else None


def picked_name(name, env):
    """The org picked outright: `name`, else a non-empty `SWARMFORGE_ORG` in `env`, else None."""
    return name or env.get(ORG_ENV) or None


def picked_by(name, env):
    """What picks the org outright, as `resolve` reads `name` and `env`.

    "picked by --org" for `name`, else "picked by SWARMFORGE_ORG" when `env`
    sets it, else None.
    """
    if name:
        return "picked by --org"
    return "picked by " + ORG_ENV if picked_name(None, env) else None


def check_new_repo(env, org_name, name, root, hint=""):
    """The org `org_name`, after checking it may list `root` as repo `name`.

    The org must exist and `_check_repo` allow it beside every org.
    """
    known = load_all(orgs_dir(env))
    org = _require_org(env, known, org_name)
    _check_repo(org, known.values(), name, root, hint)
    return org


def _check_repo(org, listing, name, root, hint):
    """Refuse listing `root` as repo `name` in `org`, beside the orgs `listing`.

    `name` must be valid and no repo's or project's name in `org`, and no
    repo listed in `listing` may have checkouts overlapping `root`'s, as
    `resolve` reads them, nor any project root there overlap one of `root`'s
    checkouts. A `root` that does not exist yet also refuses any listed path
    at or under it, since that path's checkouts can only appear once `root`
    does. `hint` is appended to the error for an invalid name or one a
    project uses. OrgError otherwise.
    """
    _require_name(org.file, "repo name", name, hint)
    if name in org.repos:
        raise OrgError("%s: repos.%s is already %s"
                       % (org.file, name, org.repos[name]))
    if name in org.projects:
        raise OrgError("%s: projects.%s already uses the name %s%s"
                       % (org.file, name, name, hint))
    checkouts = _checkouts(root)
    unborn = os.path.realpath(root) if not os.path.lexists(root) else None
    for other in listing:
        for repo, path in other.repos.items():
            if checkouts & _checkouts(path) or (
                    unborn and _within(os.path.realpath(path), unborn)):
                raise OrgError("%s: repos.%s already lists a checkout of %s"
                               % (other.file, repo, root))
    clash = _project_overlapping(listing, checkouts)
    if clash:
        other, project, project_root, checkout = clash
        raise OrgError("%s: projects.%s.root %s overlaps checkout %s of %s"
                       % (other.file, project, project_root, checkout, root))


def add_repo(env, org_name, path, name=None):
    """List the repository holding `path` in org `org_name`; (name, root).

    The root `worktrees.find_repository` gives is stored, under `name` or else
    the root's basename, once `check_add_repo` allows it; see `_edited`.
    """
    name, root, hint = _repository(path, name, "--name")
    _replace(*check_add_repo(env, org_name, name, root, hint))
    return name, root


def _repository(path, name, naming):
    """(name, root, hint) for listing the repository holding `path`.

    `root` is `worktrees.find_repository`'s. `name` defaults to its basename,
    with a `hint` to pick another with `naming` should that be invalid.
    """
    path = _absolute(path)
    try:
        root = worktrees.find_repository(path).root
    except (worktrees.GitError, worktrees.LayoutError):
        raise OrgError("%s is not inside a git repository" % path) from None
    if name is not None:
        return name, root, ""
    return os.path.basename(root), root, "; choose one with " + naming


def check_add_repo(env, org_name, name, root, hint=""):
    """The (file, text) `add_repo` would write to list `root` as repo `name`.

    Every refusal `add_repo` makes for that pair is made here, as an OrgError,
    and nothing is written; `root` need not exist yet. See `check_new_repo`.
    """
    org = check_new_repo(env, org_name, name, root, hint)
    entry = ["%s: %s" % (name, _quote(root))]
    expected = dataclasses.replace(
        org, repos={**org.repos, name: os.path.normpath(root)})
    return _edited(org, "repos",
                   lambda lines, block: _add_lines(lines, block, entry), expected)


def remove_repo(env, org_name, repo_name):
    """Drop repo `repo_name` from org `org_name`; the checkout is not touched.

    Refused while a project of the org lists the repo.
    """
    org = get(env, org_name)
    _require_listed(org.file, "repo", org.repos, repo_name)
    for project, entry in org.projects.items():
        if repo_name in entry.repos:
            raise OrgError("%s: projects.%s lists repo %s; drop it there first"
                           % (org.file, project, repo_name))
    expected = dataclasses.replace(org, repos={
        name: path for name, path in org.repos.items() if name != repo_name})
    _replace(*_edited(
        org, "repos", lambda lines, block: _remove_line(lines, block, repo_name),
        expected))


def add_project(env, org_name, name, root, repos):
    """Add project `name` to org `org_name` once `check_add_project` allows it."""
    _replace(*check_add_project(env, org_name, name, root, repos))


def check_add_project(env, org_name, name, root, repos):
    """The (file, text) `add_project` would write for project `name`.

    `root` is written as given and need not exist yet; `repos` are the
    project's repo names, in order, written one per line. Whatever
    `load_all` would refuse with the project in place is refused here, as an
    OrgError, and nothing is written.
    """
    known = load_all(orgs_dir(env))
    org = _require_org(env, known, org_name)
    _require_name(org.file, "project name", name)
    key = "projects." + name
    if name in org.projects:
        raise OrgError("%s: %s already exists" % (org.file, key))
    project = Project(_path(org.file, key + ".root", root), tuple(repos))
    expected = dataclasses.replace(org, projects={**org.projects, name: project})
    entry = ([name + ":", "  root: " + _quote(root), "  repos:"]
             + ["    - " + _quote(repo) for repo in repos])
    edited = _edited(org, "projects",
                     lambda lines, block: _add_lines(lines, block, entry), expected)
    _refuse_overlaps({**known, org_name: expected}.values())
    return edited


def add_project_repo(env, org_name, project, repo):
    """Add `repo` to project `project`'s repos once `check_add_project_repo` allows it."""
    _replace(*check_add_project_repo(env, org_name, project, repo))


def check_add_project_repo(env, org_name, project, repo):
    """The (file, text) `add_project_repo` would write, `repo` last among the project's repos.

    Whatever loading would refuse with `repo` in the list is refused here, as
    an OrgError, and nothing is written.
    """
    org, entry, key = _project_entry(env, org_name, project)
    return _edited_project_repos(org, project, key, entry.repos + (repo,),
                                 lambda lines, block: _add_lines(lines, block, ["- " + _quote(repo)]))


def remove_project_repo(env, org_name, project, repo):
    """Drop `repo` from project `project`'s repos once `check_remove_project_repo` allows it.

    Nothing on disk but the org file is touched.
    """
    _replace(*check_remove_project_repo(env, org_name, project, repo))


def check_remove_project_repo(env, org_name, project, repo):
    """The (file, text) `remove_project_repo` would write.

    A repo the project does not list, and its last repo, are refused as an
    OrgError, and nothing is written.
    """
    org, entry, key = _project_entry(env, org_name, project)
    if repo not in entry.repos:
        raise OrgError("%s: %s does not list %s" % (org.file, key, repo))
    if len(entry.repos) == 1:
        raise OrgError("%s: %s is the only repo of projects.%s, and a project "
                       "needs at least one repo" % (org.file, repo, project))
    return _edited_project_repos(
        org, project, key, tuple(listed for listed in entry.repos if listed != repo),
        lambda lines, block: _remove_line(lines, block, repo))


def _project_entry(env, org_name, project):
    """(org, its Project `project`, the key of its repo list); OrgError when either is unknown."""
    org = get(env, org_name)
    entry = _require_listed(org.file, "project", org.projects, project)
    return org, entry, "projects.%s.repos" % project


def _edited_project_repos(org, project, key, repos, edit):
    """`_edited` on project `project`'s repo list `key`, expecting `repos` after `edit`."""
    entry = dataclasses.replace(org.projects[project], repos=repos)
    expected = dataclasses.replace(org, projects={**org.projects, project: entry})
    return _edited(org, key, edit, expected)


def create(env, name, root=None, data_dirs=(), repos=()):
    """Write org `name` as a new file and return its path.

    `root`, when given, must be an existing directory. Each (harness, dir) in
    `data_dirs` sets that harness's `data_dir`, `org_data_dir`'s when dir is
    None, once per harness. Each (name, path) in `repos` lists the repository
    holding path as `add_repo` would, the name defaulting to its root's
    basename, beside every org and the repos before it. Paths are stored
    absolute with `~` expanded. Only once all of that passes are missing data
    dirs made and the file written; an existing `.yaml` or `.yml` is refused.
    """
    directory = orgs_dir(env)
    file = os.path.join(directory, name + ".yaml")
    _require_name(file, "org name", name)
    for suffix in yamlite.DEFINITION_SUFFIXES:
        existing = os.path.join(directory, name + suffix)
        if os.path.lexists(existing):
            raise OrgError("%s: org %s already exists" % (existing, name))
    org = Org(name, file, root=root and _existing_directory(root))
    for harness_name, data_dir in data_dirs:
        if harness_name in org.harnesses:
            raise OrgError("%s: harnesses.%s.data_dir is given twice"
                           % (file, harness_name))
        data_dir = _absolute(data_dir or org_data_dir(harness_name, name))
        if os.path.lexists(data_dir) and not os.path.isdir(data_dir):
            raise OrgError("%s is not a directory" % data_dir)
        org.harnesses[harness_name] = _harness_settings(
            file, harness_name, {"data_dir": data_dir})
    listing = list(load_all(directory).values()) + [org]
    for repo_name, path in repos:
        repo_name, repo_root, hint = _repository(path, repo_name, "--repo NAME=PATH")
        _check_repo(org, listing, repo_name, repo_root, hint)
        org.repos[repo_name] = os.path.normpath(repo_root)
    text = _text(org)
    _require_loads_as(org, text, "write the org")
    try:
        for settings in org.harnesses.values():
            os.makedirs(settings["data_dir"], exist_ok=True)
        os.makedirs(directory, exist_ok=True)
        with open(file, "x", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        raise OrgError("%s: %s" % (file, exc))
    return file


def _absolute(path):
    return os.path.abspath(os.path.expanduser(path))


def _existing_directory(path):
    path = _absolute(path)
    if not os.path.isdir(path):
        raise OrgError("%s is not a directory" % path)
    return path


def _text(org):
    """`org` as file text, every value quoted; only the keys `create` sets."""
    lines = ["root: " + _quote(org.root)] if org.root else []
    if org.harnesses:
        lines.append("harnesses:")
        for harness_name, settings in org.harnesses.items():
            lines.append("  %s:" % harness_name)
            lines += ["    %s: %s" % (key, _quote(value))
                      for key, value in settings.items()]
    if org.repos:
        lines.append("repos:")
        lines += ["  %s: %s" % (repo, _quote(path))
                  for repo, path in org.repos.items()]
    return "".join(line + "\n" for line in lines)


def _quote(path):
    """`path` as a quoted YAML scalar the reader gives back unchanged."""
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise OrgError("%r cannot be listed: it holds a control character"
                       % path)
    for quote in "\"'":
        if quote not in path:
            return quote + path + quote
    raise OrgError("%s cannot be listed: it holds both quote kinds" % path)


def _indent(line):
    return len(line) - len(line.lstrip(" "))


_Block = collections.namedtuple("_Block", "key start end indent")


def _entry_name(line):
    """The key a structural line opens, or the scalar a `- ` item holds; None for neither."""
    stripped = line.strip()
    if stripped.startswith("#"):
        return None
    if stripped.startswith("- "):
        return yamlite.parse_scalar(yamlite.strip_inline_comment(stripped[2:]))
    name, sep, _ = stripped.partition(":")
    return name.strip() if sep else None


def _block(file, lines, key):
    """The `key:` block of `lines`, `key` a dotted path from the top level, as a `_Block`.

    `lines[start]` is the path's last key, `end` follows its last structural
    line, and `indent` is its children's, two past its own when it has none;
    `start` and `end` are None when there is no such block. An inline value
    on any key of the path is refused.
    """
    start, end, indent = -1, len(lines), 0
    names = key.split(".")
    for depth, name in enumerate(names):
        start = next((index for index in range(start + 1, end)
                      if _indent(lines[index]) == indent
                      and _entry_name(lines[index]) == name), None)
        if start is None:
            return _Block(name, None, None, indent + 2)
        if yamlite.strip_inline_comment(lines[start].partition(":")[2]).strip():
            raise OrgError("%s: %s has an inline value; edit the file by hand"
                           % (file, ".".join(names[:depth + 1])))
        own, last, indent = indent, start + 1, None
        for index in range(start + 1, end):
            if yamlite.is_comment_or_blank(lines[index]):
                continue
            if _indent(lines[index]) <= own:
                break
            last, indent = index + 1, indent or _indent(lines[index])
        end, indent = last, indent or own + 2
    return _Block(name, start, end, indent)


def _add_lines(lines, block, entry):
    """Put the lines `entry` after `block`'s children, indented as `block`'s children are.

    A missing block is appended to the file, holding only `entry`.
    """
    indented = [" " * block.indent + line for line in entry]
    if block.start is None:
        if lines[-1]:
            lines.append("")
        lines[-1:] = [block.key + ":"] + indented + [""]
    else:
        lines[block.end:block.end] = indented


def _remove_line(lines, block, name):
    """Drop `block`'s child whose `_entry_name` is `name`."""
    for index in range(block.start + 1, block.end):
        if _indent(lines[index]) == block.indent and _entry_name(lines[index]) == name:
            del lines[index]
            return


def _edited(org, key, edit, expected):
    """`org`'s file after `edit(lines, block)` on its `key` block (see `_block`), keeping every other line.

    Returns (real path, text) for `_replace`, once `_require_loads_as` passes
    it as the Org `expected`. The real path is a symlinked file's target.
    """
    real = os.path.realpath(org.file)
    try:
        with open(real, encoding="utf-8", newline="") as handle:
            lines = handle.read().split("\n")
    except (OSError, ValueError) as exc:
        raise OrgError("%s: %s" % (org.file, exc))
    edit(lines, _block(org.file, lines, key))
    text = "\n".join(lines)
    _require_loads_as(expected, text, "edit " + key, "; edit the file by hand")
    return real, text


def _require_loads_as(org, text, action, hint=""):
    """Refuse `text` unless it loads as exactly `org`, checked before any write.

    A refusal loading makes is raised as it is; any other reading is an
    OrgError that could not `action` safely, with `hint` appended.
    """
    if _parse(org.name, org.file, text) != org:
        raise OrgError("%s: could not %s safely%s" % (org.file, action, hint))


def _replace(file, text):
    """Write `text` over `file` through a temporary file beside it, keeping its mode."""
    directory, base = os.path.split(file)
    try:
        mode = stat.S_IMODE(os.stat(file).st_mode)
        fd, temp = tempfile.mkstemp(prefix="." + base + ".", suffix=".tmp",
                                    dir=directory)
    except OSError as exc:
        raise OrgError("%s: %s" % (file, exc))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.chmod(temp, mode)
        os.replace(temp, file)
    except OSError as exc:
        raise OrgError("%s: %s" % (file, exc))
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)
