# swarmforge CLI

`swarmforge`, the command [`install.sh`](../README.md) puts on your `PATH`, checks
setup, creates git repos laid out for worktrees, opens them in tmux, and launches harnesses.

- `swarmforge doctor` reports readiness without changing the host; add `--json` for structured output.
- `swarmforge setup` guides installation with confirmation before each action.
- Both accept `--project`, `--checkout`, `--org`, and repeated `--harness` options; details are in [Setup and doctor](installation.md#guided-setup-and-doctor).

The repository commands:

```bash
swarmforge clone git@github.com:owner/repo.git             # -> ./repo
swarmforge clone https://host/owner/repo.git checkouts/repo
swarmforge clone git@github.com:owner/repo.git --branch release
swarmforge init newproject --branch main
```

`clone` fetches a remote and checks out its default branch; `init` starts an empty repo whose default branch has no commits yet.
Both print the worktree they created and nothing else on stdout, so `cd "$(swarmforge clone URL)"` works, and both refuse a `PATH` that already exists.
`PATH` defaults to the name git would pick for the URL, so a one-argument `swarmforge clone` lands in the same directory `git clone` would.
`--branch` names the branch to check out instead of the remote's default, and for `init` the name to use instead of `init.defaultBranch`.
`clone --org NAME` also lists the new repo in [org](orgs.md#repos) `NAME`, named for `PATH`; anything that would stop the listing is refused before cloning.

The result is the repository with its branches checked out beside it:

```
repo/
  .git/    the repository, shared by every worktree
  main/    a checkout of main
```

`repo/main` is an ordinary working copy: it tracks `origin/main`, and `git fetch`, `git pull`, and `git push` work there as they do in a clone.
Add a branch from inside it with `git worktree add -b feature ../feature`, which puts the checkout at `repo/feature`; a slashed name nests, so `release/1.0` lands at `repo/release/1.0`.
Removing one is `git worktree remove ../feature`.

## Opening a repo in tmux

```bash
swarmforge tmux open                      # the repo holding the current directory
swarmforge tmux open ~/code/notes --name notes
swarmforge tmux open --detach ~/code/notes   # set it up, print the session name
swarmforge tmux open --org acme           # a session per repo the org lists
```

`tmux open` gives a repo one tmux session with a window per worktree, then switches your terminal to it (`switch-client` inside tmux, `attach-session` outside).
`PATH` is any directory inside the repo and defaults to `.`, so an alias that `cd`s into a repo composes with it: `cdnotes && swarmforge tmux open`.
The session is named for the repo's root directory, so `repo/`, `repo/.git`, and every worktree under it open the same session; `--name` picks another for a new session.
A repo an [org](orgs.md#repos) lists is named `<org>-<repo>` instead, such as `acme-api`, and its session is tagged `@swarmforge-org acme`; unless you give `--name`, an untagged `api` session from an older run is adopted under its old name.
The session and its windows are tagged with the paths they belong to, so a re-run finds them even after you rename them; a session by that name that belongs to another repo is refused, so give this one another with `--name`.

The first window, `Repo`, is the root itself; the default branch's worktree comes next, then the rest in the order `git worktree list` gives them.
A window is named for its worktree's path under the root, title-cased: `repo/onboarding-tui` opens as `Onboarding Tui` and `repo/release/1.0` as `Release 1 0`; a name already taken gets a number.
Running it again only adds windows for worktrees that have none, and never types into an open window; each new window starts in its worktree.

`tmux open --org NAME [REPO]...` opens a session for each named repo of the org, or for every one in the file's order, then switches to the first; with `--detach` it prints the session names instead.
An unknown repo is an error before anything opens, and one whose path is missing, is not a repository, or fails to open is reported and skipped; it never clones.
`--name` cannot be combined with `--org`.

## Launching a harness

```bash
swarmforge launch opencode
swarmforge launch claude --org acme
swarmforge launch opencode PROFILE=work   # extra make variables
swarmforge launch opencode -- -n          # make options go after --
```

`launch HARNESS` runs `make run_HARNESS PROJECT_DIR=$(pwd)` against this checkout's Makefile, replacing itself with make.
When the directory belongs to an [org](orgs.md#which-org-applies), it adds [that org's variables](orgs.md#what-each-key-sets).
The `oc` alias that `install.sh` adds is `swarmforge launch opencode`, so make options need `--` there too: `oc -- -n`, while `oc PROFILE=x` works as before.

## Creating and editing an org

`swarmforge org add --name NAME [--path ORG_ROOT] [--data-dir HARNESS[=DIR]]... [--repo [NAME=]PATH]...` writes a new [org file](orgs.md#creating-an-org) and prints its path.
`swarmforge org repo add --org ORG [PATH] [--name NAME]` and `swarmforge org repo remove [--org ORG] [NAME]` change the repos an [org](orgs.md#repos) lists; both default to the repo holding the current directory.
`swarmforge org list`, `swarmforge org show NAME`, and `swarmforge org which [PATH]` print what the org files hold and which org a directory gets; see [Checking it](orgs.md#checking-it).

## Running a harness from a worktree

The `run_*` harness targets auto-detect the git root from `PROJECT_DIR` and mount it at `/workspace`.
For a linked git worktree they also mount the shared git common directory so git operations keep working inside the container.
So `oc` works from repo roots, subdirectories, and linked worktrees such as `repo/main` with no extra flags, and the other `run_*` targets from the same places with their usual `PROJECT_DIR=$(pwd)`.
Each session sees the one branch you launched it from.
The layout is safe under the [git guard](git-guard.md).
