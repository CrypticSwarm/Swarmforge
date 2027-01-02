# Orgs

An org is the set of settings you work under for one organization: its config repo, the git identity agents commit as, each harness's login, and the repos that belong to it.
One file per org replaces a shell alias per org: [`swarmforge launch`](cli.md#launching-a-harness), and the `oc` alias that runs it, work out the org from the directory you run in and pass its settings to `make`.
When no org applies, a launch uses the defaults it always has.

## The org file

Each org is `$SWARMFORGE_USER_ASSETS_DIR/orgs/<name>.yaml` (`~/.swarmforge/orgs/` by default; `.yml` works too), and the filename is the org's name:

```yaml
# ~/.swarmforge/orgs/acme.yaml
root: ~/code/acme/org-config/main      # the org config checkout
gitconfig: ~/.gitconfig-acme           # commit identity
harnesses:                             # per harness, for this org
  claude:
    data_dir: ~/.local/share/claude-acme
    args: --model opus
  opencode:
    data_dir: ~/.local/share/opencode-acme
    args: --profile work
repos:                                 # name: repository root
  api: ~/code/acme/api
  infra: ~/src/acme-infra
```

Every key is optional.
Paths may start with `~` and need not exist; `$HOME` is not expanded, so a path starting with it is refused as relative.
Org and repo names are letters, digits, and `-`, starting with a letter or digit.
Every org file is loaded by each command that resolves a directory (launch, `make run_<harness>`, `run`, `worktree`, `tmux open`, `doctor`), and one invalid file fails them until it is fixed.
A file is refused for:

- a key other than `root`, `gitconfig`, `harnesses`, `repos`, and [`projects`](orgs.md#projects), or a key repeated within one mapping;
- a harness that does not exist, or a setting that harness does not declare;
- a relative path, or a non-string `args` (quote it);
- the same path under two repo names;
- the same org name in both a `.yaml` and a `.yml` file.

## Creating an org

`swarmforge org add` writes a new org file and prints its path; it never overwrites one:

```bash
swarmforge org add --name acme --path ~/code/acme/org-config/main \
  --data-dir claude --data-dir opencode=~/data/opencode-acme \
  --repo ~/code/acme/api --repo infra=~/src/acme-infra
```

- `--path`, optional, is the org's `root`, an existing directory; without it the org has no `root`.
- `--data-dir HARNESS` gives that harness the [conventional](orgs.md#data-dirs) `~/.local/share/<harness>-<org>`, and `HARNESS=DIR` any other dir; it is made if missing.
- `--repo` lists a repository as [`org repo add`](orgs.md#repos) does, named for its root's directory unless `NAME=` comes first; the first `=` splits, so a name never holds one.
- Paths are stored absolute, `~` expanded even after `=`.

Anything `org repo add` or loading would refuse is refused before any file or dir is made.
Other keys, such as `gitconfig` or a harness's `args`, are added to the file by hand.

## What each key sets

| Key | Make variable | What it sets |
| --- | --- | --- |
| `root` | `SWARMFORGE_ORG_CONFIG_ROOT` | The org config checkout, from which the org's [asset layers](configuration.md#asset-layers), [config layers](configuration.md#config-layers), and [tongs](tongs/README.md#where-definitions-live) derive. |
| `gitconfig` | `GITCONFIG_FILE` | The git config mounted into the container, so commits carry the org's identity. |
| `harnesses.<harness>.data_dir` | `DATA_DIR` | The harness's login and state: OpenCode's data dir, and the parent of the container home for the others. |
| `harnesses.<harness>.args` | `CLAUDE_ARGS`, `CODEX_ARGS`, `GROK_ARGS`, `OPENCODE_ARGS` | Extra flags for the harness binary. |
| `repos` | none | Which directories belong to the org; see below. |
| `projects` | none | Which project roots belong to the org; see [Projects](orgs.md#projects). |

A launch passes only the launched harness's own settings, and a key the file leaves out sets nothing, so its variable keeps its default.
`args` lands in the run recipe as the variable does, so the shell parses its quoting and metacharacters.
The YAML reader strips a matching outer pair of quotes, so wrap a value that holds quotes whole in the other style: `args: '--name "a b"'`.
[Environment variables](reference/environment.md) has each variable's default.

### Data dirs

A data dir holds a harness's login, history, and state, so it belongs to both a harness and an org.
A harness the org does not list keeps its shared default, `~/.local/share/<harness>`, the same dir every org without its own uses, unless `DATA_DIR` is set in the environment.
Giving a harness its own dir is a deliberate line in the org file, and a dir that is new means logging in again there.
For a separate dir, `~/.local/share/<harness>-<org>` is the recommended name: it is the layout per-org aliases already use, so an existing dir is picked up as it is.
The file always holds the full path.

## Repos

`repos` maps a name to a path.
List the repository root: for an ordinary clone its checkout, and for a [`swarmforge clone`](cli.md) layout the layout root.
Every worktree git lists for that repository then belongs to the org too, including ones added outside the root.
Listing a worktree instead, such as `~/code/acme/api/main`, covers only that worktree.

`swarmforge org repo add` and `remove` change one entry and keep the rest of the file, comments included, as written:

```bash
cd ~/code/acme/api/main
swarmforge org repo add --org acme         # prints: api: /home/me/code/acme/api
swarmforge org repo remove                 # prints: api: /home/me/code/acme/api
swarmforge org repo remove --org acme api  # by name, from anywhere
```

`add` takes any directory in the repository, `.` by default, and lists its root, named for its directory unless `--name` picks another; a repo whose checkouts overlap one any org already lists is refused.
`remove` leaves the checkout alone. Given `NAME` it needs `--org`; without `NAME` it drops the repo with a checkout holding the current directory, from whichever org lists it (`--org` restricts it to one; `SWARMFORGE_ORG` does not), and prints it.
`swarmforge clone --org acme URL [PATH]` clones and lists the new layout root in one step, named for `PATH`; to pick another name, pick another `PATH`.

[`swarmforge tmux open`](cli.md#opening-a-repo-in-tmux) names a listed repo's session `<org>-<repo>`, such as `acme-api`, and `swarmforge tmux open --org acme` opens a session for each repo the org lists.

## Projects

A project is a set of the org's repos worked on together, laid out under one root directory.
`projects` maps a name to that root and its repos, in order:

```yaml
repos:
  api: ~/code/acme/api
  web: ~/code/acme/web
projects:
  storefront:
    root: ~/code/acme/storefront
    repos:
      - api
      - web
```

[`swarmforge project new`](cli.md#creating-a-project) lays a project out and adds its entry, and [`project repo add` and `remove`](cli.md#changing-a-projects-repos) change its repos; you can also edit the file by hand.
[Launching in a project](cli.md#launching-in-a-project) says what a session there sees.
[`swarmforge tmux open`](cli.md#opening-a-repo-in-tmux) opens a project as one session.
A file is refused for:

- a project name that breaks the repo-name rule, or that is also a repo's name in that org;
- a key other than `root` and `repos` in a project;
- a missing or relative `root`;
- `repos` that is not a non-empty list of distinct names the org lists under `repos`;
- a `root` at, under, or over any repo checkout or another project's root, in this org or any other.

A repo's checkouts are as [Repos](orgs.md#repos) describes, worktrees outside its root included.
`org repo add` and `remove` keep `projects` as written: `add` refuses a repo whose checkouts overlap a project root or whose name a project uses, and `remove` refuses a repo a project still lists, naming the project.

## Which org applies

1. `--org NAME`, when given.
2. Otherwise `SWARMFORGE_ORG`, when set and not empty.
3. Otherwise the org with a repo checkout or a [project](orgs.md#projects) root holding the directory you run in.
   The innermost checkout wins, and a checkout claimed by more than one repo, in one org or in two, is an error.
4. Otherwise no org.

An unknown name in the first two is an error.
A directory under one of that org's project roots also gets the project, however the org was picked.
Only the files in `orgs/` and the repos they list are read; nothing in the workspace can name its org, since that would hand a repository the org's trusted tongs.

A variable already set in the environment, even to an empty value, beats the org's, and make arguments given to `swarmforge launch` come after both; either replaces the org's value rather than adding to it:

```bash
GITCONFIG_FILE=$HOME/.gitconfig-personal oc  # the org's other settings still apply
swarmforge launch opencode OPENCODE_ARGS='--profile review'  # replaces the org's args
```

## Checking it

Three read-only commands print plain text to stdout:

```bash
swarmforge org list          # acme  /home/me/code/acme/org-config/main  claude,opencode  2 repos  1 project
swarmforge org show acme     # the file, each setting, each repo as NAME  PATH, and each project as NAME  ROOT  REPOS
swarmforge org which [PATH]  # the org PATH (default .) gets, and the repo checkout or project that matched
```

- `list` prints one line per org, sorted by name: the name, `root`, the harnesses with settings of their own, and the repo and project counts; `-` marks none.
- `show` marks a repo `(missing)` when its path does not exist and `(not a repository)` when it is no repository's root or worktree, and a project `(missing)` when its root does not exist; none is an error.
- `which` honours `SWARMFORGE_ORG` as a launch does, and under a project root prints `project: NAME` and `root: ROOT` in place of the repo lines; when no org, repo or project applies, it says why and still exits 0.

[`swarmforge doctor`](installation.md#guided-setup-and-doctor) shows the org a launch from the project would use.

## From per-org aliases

Aliases like these:

```bash
alias oca='make -C ~/Swarmforge run_opencode WORKSPACE_DIR=$(pwd) DATA_DIR=$HOME/.local/share/opencode-acme GITCONFIG_FILE=$HOME/.gitconfig-acme'
alias cca='make -C ~/Swarmforge run_claude WORKSPACE_DIR=$(pwd) DATA_DIR=$HOME/.local/share/claude-acme GITCONFIG_FILE=$HOME/.gitconfig-acme'
```

become one file holding the same paths, plus the repos they were run in:

```yaml
# ~/.swarmforge/orgs/acme.yaml
gitconfig: ~/.gitconfig-acme
harnesses:
  claude:
    data_dir: ~/.local/share/claude-acme
  opencode:
    data_dir: ~/.local/share/opencode-acme
repos:
  api: ~/code/acme/api
```

Then `oc` or `swarmforge launch claude` from any listed repo picks up the same logins with nothing moved.
