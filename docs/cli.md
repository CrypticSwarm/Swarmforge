# swarmforge CLI

`swarmforge`, the command [`install.sh`](../README.md) puts on your `PATH`, checks
setup, creates git repos laid out for worktrees, opens them in tmux, adds and closes worktrees, lays out projects of an org's repos, launches harnesses, and runs tool tongs.
`swarmforge --version` prints the version and the short commit of the checkout it runs from, such as `swarmforge 0.1.0 (abc1234)`, with `-dirty` after the commit when tracked files have uncommitted changes.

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

The result is the repository with its branches checked out beside it, and an empty repository of its own at `plan/` for a session [launched at the clone root](cli.md#launching-at-a-clone-root):

```
repo/
  .git/    the repository, shared by every worktree
  main/    a checkout of main
  plan/    a separate repository, the one a session at repo/ writes to
```

When the default branch's worktree would sit at or under `plan/`, as a branch named `plan` does, `clone` and `init` create no `plan/` and say so on stderr.

`repo/main` is an ordinary working copy: it tracks `origin/main`, and `git fetch`, `git pull`, and `git push` work there as they do in a clone.
Add a branch from inside it with `git worktree add -b feature ../feature`, which puts the checkout at `repo/feature`; a slashed name nests, so `release/1.0` lands at `repo/release/1.0`.
Removing one is `git worktree remove ../feature`.
[`swarmforge worktree new` and `close`](cli.md#adding-and-closing-worktrees) do both with a tmux window for each worktree.

`clone` and `init` set `gc.worktreePruneExpire` to `never` in `repo/.git/config`, and [`project new`](cli.md#creating-a-project) in each `<repo>.git/config`, so `git gc` keeps a worktree whose checkout it cannot find, however old.
In a session, the layout's other worktrees are host paths the container lacks, so they read as `prunable` (see [Git repos and worktrees](git-guard.md)), and without the setting an automatic `gc` there would drop their registration on the host after three months.
That config is read-only in the session, so the session cannot change the setting.
For a layout made before, set it on the host in `repo/`:

```bash
git -C .git config gc.worktreePruneExpire never
```

With the setting, unregister a worktree whose checkout you deleted by hand with `git worktree remove PATH` on the host, which works with the checkout gone.
`git worktree prune` on the host instead drops every worktree whose path is missing there, including those added in a session, which are recorded under container paths.

## Opening a repo in tmux

```bash
swarmforge tmux open                      # the repo holding the current directory
swarmforge tmux open ~/code/notes --name notes
swarmforge tmux open --detach ~/code/notes   # set it up, print the session name
swarmforge tmux open --org acme           # a session per repo the org lists, then per project
swarmforge tmux open ~/code/acme/storefront   # a project: its root and a window per workspace
```

`tmux open` gives a repo one tmux session with a window per worktree, then switches your terminal to it (`switch-client` inside tmux, `attach-session` outside).
`PATH` is any directory inside the repo and defaults to `.`, so an alias that `cd`s into a repo composes with it: `cdnotes && swarmforge tmux open`.
The session is named for the repo's root directory, so `repo/`, `repo/.git`, and every worktree under it open the same session; `--name` picks another for a new session.
A repo an [org](orgs.md#repos) lists is named `<org>-<repo>` instead, such as `acme-api`, and its session is tagged `@swarmforge-org acme`; unless you give `--name`, an untagged `api` session from an older run is adopted under its old name.
The session and its windows are tagged with the paths they belong to, so a re-run finds them even after you rename them; a session by that name that belongs to another repo is refused, so give this one another with `--name`.
tmux splits its command line into separate commands at any word ending in `;`, so a root or worktree path, or a new session's `--name`, ending in `;` is refused before tmux gets it.

The first window, `Repo`, is the root itself; the default branch's worktree comes next, then the rest in the order `git worktree list` gives them.
A window is named for its worktree's path under the root, title-cased: `repo/onboarding-tui` opens as `Onboarding Tui` and `repo/release/1.0` as `Release 1 0`; a name already taken gets a number.
Running it again only adds windows for worktrees that have none, and never types into an open window; each new window starts in its worktree.
To add a worktree and its window in one step, use [`swarmforge worktree new`](cli.md#adding-and-closing-worktrees).

A `PATH` anywhere under a [project](orgs.md#projects)'s root, `plan/` and a workspace's repos included, opens the project's session instead, named `<org>-<project>`, such as `acme-storefront`, and tagged with the project root and its org.
Its first window, `Project`, is the root, followed by one window per workspace, sorted, each named for its path under the root as a worktree's window is.
A workspace is a directory below the root holding a worktree of any of the project's repos; one whose directory is gone is skipped.

`tmux open --org NAME [REPO | PROJECT]...` opens a session for each named repo or project of the org, or for every repo in the file's order and then every project, then switches to the first; with `--detach` it prints the session names instead.
An unknown name is an error before anything opens, and one whose path is missing, is not a repository, or fails to open is reported and skipped; it never clones.
`--name` cannot be combined with `--org`.

## Launching a harness

```bash
swarmforge launch opencode
swarmforge launch claude --org acme
swarmforge launch opencode TIMEZONE=UTC   # extra make variables
swarmforge launch opencode -- -n          # make options go after --
swarmforge launch claude --no-prompt      # never stop to ask for approval
swarmforge launch claude --plan           # the layout's plan repository at /plan
swarmforge launch claude -m "Fix the failing test"
swarmforge launch codex --message-file task.md
swarmforge launch opencode --message='-v is broken; look at the parser'
```

`launch HARNESS` runs `make run_HARNESS WORKSPACE_DIR=$(pwd)` against this checkout's Makefile and exits as make does.
It stays make's parent, so closing its terminal ends the session even when it is a tmux window's own command, as `worktree new --harness` runs it.
When the directory belongs to an [org](orgs.md#which-org-applies), it adds [that org's variables](orgs.md#what-each-key-sets), and `--org NAME` adds `SWARMFORGE_ORG=NAME`.
`--no-prompt` adds `NO_PROMPT=1`, so a workspace tong that needs [approval](tongs/approval.md) refuses the launch instead of asking; use it when no one is at the terminal to answer.
`--plan` adds `MOUNT_PLAN=1`, which mounts the `plan/` repository of the `clone` or `init` layout or the [project](cli.md#launching-in-a-project) the directory belongs to at `/plan`, read-write, with the [git guard](git-guard.md) any checkout gets.
When there is no plan repository to mount, the launch says why and goes ahead without `/plan`.
Tongs never mount `/plan`, so in a worktree session no tong signs or pushes what you commit there; push it from the host.
`-m TEXT` or `--message-file FILE` starts the harness with that text as its opening prompt; a message starting with `-` needs the `=` form, `--message=-...`.
The text never reaches make's, run-anvil's or docker's command line: `launch` writes a new private copy into a directory only you can write under the system temp dir, even of a FILE that is such a copy already, passes make only its path as `OPENING_MESSAGE_FILE`, and the copy is removed when the session ends, even when closing the terminal ends it.
`--message-copy PATH` hands over a private copy already made, as `worktree new` does, and that copy is removed the same way.
When nothing is at PATH, its message was delivered or discarded already: `launch` says so and starts the harness without one.
Anything else at PATH is refused and left alone; a private copy is one in that directory under the temp dir `launch`'s own environment gives.
`-m TEXT` is still on `swarmforge`'s own command line, in `ps` until it hands over to make and in your shell history; `--message-file` keeps the text off every command line.
A message over 64 KiB, one that is not UTF-8 or holds a NUL byte, and a FILE that is not a readable regular file are refused before anything starts.
The `oc` alias that `install.sh` adds is `swarmforge launch opencode`, so make options need `--` there too: `oc -- -n`, while `oc TIMEZONE=UTC` works as before.

## Adding and closing worktrees

```bash
swarmforge worktree new feature/parser                  # a shell in repo/feature/parser
swarmforge worktree new fix-login --harness claude -m "Fix the login redirect"
swarmforge worktree new spike --from origin/release -d  # stay put, print the window
swarmforge worktree close fix-login
```

`worktree new NAME` checks out `<root>/NAME` as a worktree of the `clone` or `init` layout holding the current directory, and opens a tmux window for it.
Under a project root it makes a workspace instead, as [Workspaces in a project](cli.md#workspaces-in-a-project) describes.
Any other checkout is refused, and so is a NAME that is `plan` or starts with `plan/`.
NAME is also the branch: a valid branch name of at most 100 characters, using only letters, digits, `.`, `_`, `-` and `/`, with no segment empty or starting with `-` or `.`.
An existing local branch NAME is checked out; otherwise the branch is created at `--from REF`, by default the repository's default branch.

The window opens in the repo's session, named and tagged as [`tmux open`](cli.md#opening-a-repo-in-tmux) would, so a later `tmux open` finds it rather than adding another.
`new` switches to it, or with `-d` prints `SESSION:WINDOW_ID`, the session name and tmux window id such as `repo:@7`, and stays put.
Without `--harness` the window is a shell.
With `--harness HARNESS` it runs [`swarmforge launch HARNESS`](cli.md#launching-a-harness) in the worktree, as in [Running a harness from a worktree](cli.md#running-a-harness-from-a-worktree), with `--no-prompt` and `--plan` if given, and stays open once the launch exits.
If the launch cannot be started, the window `new` opened for it is closed again and the directory kept, so running `new` again retries.
Running `new` again for a worktree that has a window switches to that window and starts nothing; with `--here` it is refused.
A worktree without a window gets one, as a new worktree would, `--here` included, if it is on branch NAME; on another branch or a detached HEAD it is refused.
With `--harness`, a path without a window is refused while an anvil container is there under the name `launch` gives it by default, whether or not the worktree exists, and when docker cannot say whether one is.
A new NAME whose path still has a tagged window is refused until you close that window.

`-m TEXT`, `--message-file FILE`, or `--message-buffer BUFFER` gives the launch an opening message; these, `--no-prompt`, `--plan`, and `--here` need `--harness`.
The message is checked and written to a private copy, as `launch` does, before anything is made, and only the copy's path reaches the window's command; the launch removes the copy once it is over, and FILE is left as it is.
For a worktree that already has a window, the message is not delivered, and `new` says so.
The window's command names the copy with `--message-copy`, so respawning the pane after its launch ended starts a session without the message, since the copy is gone.

`--here` takes over the tmux window `new` runs in instead of opening one, so it runs inside tmux and needs `TMUX_PANE`.
Once the worktree is there, that window is moved into the repo's session, renamed and tagged as above, and the launch replaces `new`.
A window already tagged for a worktree of any repository is refused untouched; any other is kept open once its command exits, before anything can be made, so a refusal stays readable.
`--message-buffer` reads the message from tmux buffer `swarmforge-message-TOKEN` and deletes it as soon as it is read, so it is gone even if `new` then refuses.

A tong with the [`tmux-socket` mount](tongs/definitions.md#mounts) can start a worktree session with one fixed command.
Its program is `SWARMFORGE_BIN_HOST_PATH`, the host path of the launching checkout's `bin/swarmforge`, and its `-c` directory is `SWARMFORGE_REPOSITORY_HOST_PATH`, the clone or project root.
The launcher sets both on that tong, the second only for a session [at the clone root](cli.md#launching-at-a-clone-root) or [at a project root](cli.md#launching-in-a-project); see the [environment reference](reference/environment.md#inside-the-container).
At a project root the command makes the workspace `<root>/NAME`.

```bash
tmux new-window -d -c "$SWARMFORGE_REPOSITORY_HOST_PATH" -- "$SWARMFORGE_BIN_HOST_PATH" worktree new NAME --here --no-prompt --harness HARNESS --message-buffer swarmforge-message-TOKEN
```

A window opened this way keeps `worktree new NAME --here ...` as its command once the launch replaces `new`, whereas a window `new` opens records a `launch` that starts a session again.
Respawning it after its launch ended runs `new` again, which refuses, since the window is now that worktree's own.
To start a session there again, close the window with tmux's `kill-window` and run `worktree new NAME --harness HARNESS` from another; the worktree, now without a window, gets a new one.

`worktree close NAME` closes the worktree's window, waits up to 60 seconds for its session's anvil container to go, then runs `git worktree remove`; the branch is kept.
Before closing the window it refuses a NAME that is not a linked worktree of the layout, the default branch's worktree, a run from the worktree's own window, a worktree with changes or untracked files unless `--force`, a locked worktree until `git worktree unlock`, and an anvil running for a worktree with no window to close.
Only the container's default name for each harness is waited for, not one a [`<PREFIX>_CTR`](reference/make-targets.md#container-names) make variable overrides.
A container that outlasts the wait stops `close` after the window is closed, and nothing is removed.
Git refusing to remove the worktree stops it there too.
If git has unregistered a worktree but left its directory, `close` says to remove that by hand.
Running `close` again once the container is gone, or git's refusal is fixed, removes the worktree.
Ignored files are removed with the worktree, even without `--force`.
Outside a project, `close` takes only a worktree of a `clone` or `init` layout; under a project root it closes a workspace, as [Workspaces in a project](cli.md#workspaces-in-a-project) describes.

### Workspaces in a project

```bash
cd ~/code/acme/storefront/checkout-v2/web/src
swarmforge worktree new payments --harness claude   # storefront/payments/api and storefront/payments/web
swarmforge worktree close payments
```

Anywhere under a [project](orgs.md#projects) root, deep in a workspace's repo included, `worktree new NAME` makes or extends the workspace `<root>/NAME/`, never a worktree of one repo alone.
NAME follows the rules above, and is also refused when its first segment ends in `.git`, when `<root>/NAME` exists and is not a workspace, and under another org, as [Launching in a project](cli.md#launching-in-a-project) refuses it.
Each repo the workspace lacks gets a worktree at `<root>/NAME/<repo>` on branch NAME, as above, but with no upstream and by default at `origin/<default>`.
`--from REF` must be a commit in every repo, checked before anything is made.
If any repo fails, the worktrees this run added and the branches it created are removed, along with `<root>/NAME/` if this run made it.
An existing workspace gains a worktree of each repo it lacks, then gets its window as a single repo's worktree does, whatever branch each repo is on.
It gains no repo while any container docker has, in any state, mounts the workspace or anything in it, as a running session keeps the repos it started with; stop that session first.
Docker failing to answer refuses as above.
The window opens in the project's session, `<org>-<project>`, as [`tmux open`](cli.md#opening-a-repo-in-tmux) opens it, and a launch there works on the whole workspace, as [Launching in a project](cli.md#launching-in-a-project) describes.
`--harness`, the opening message, `--plan`, `--here` and `-d` work as above.

`worktree close NAME` anywhere under the root closes the workspace `<root>/NAME/` as a single repo's worktree is closed above, applying each refusal to every repo's worktree, and removes none before all are checked.
The containers it waits for, and refuses with no window to close, are those that mount the workspace, as above.
Each repo's worktree is removed with `git worktree remove` run in its `<repo>.git`, whether or not its directory is still there.
One that git refuses is named once the others are removed, and running `close` again finishes.
With no worktree left, the workspace's empty `.git` placeholder goes, then `<root>/NAME/` and any parent left empty, even when `<root>/NAME/` is already gone; a workspace holding anything else is kept, and `close` says so.

## Running a tong

```bash
swarmforge run                            # list the runnable tongs and their layers
swarmforge run npm install
swarmforge run npm ci
swarmforge run --org acme npm run build
cd web && swarmforge run npm install      # installs into /workspace/web
swarmforge run npm ls --json > deps.json
```

`run [--org NAME] [--no-prompt] [TONG [ARGS...]]` runs a [`lifecycle: run` tong](tongs/definitions.md#run-tongs) as a one-off container attached to your terminal, and removes it when it exits.
TONG is looked up in the tongs a launch from the current directory sees: the user, org, repo, and workspace [layers](tongs/README.md#where-definitions-live), merged, with the org picked as `launch` picks it or named by `--org`.
With no TONG it lists the runnable tongs, each with the layer it comes from; the repo layer ships [`npm` and `node`](tongs/definitions.md#run-tongs), so the examples above work in any checkout.
Only TONG is validated, so a broken definition elsewhere does not stop it.

Options go before TONG; everything after it goes to the tong, so `--` is optional.
ARGS and the working directory are mapped as [Run tongs](tongs/definitions.md#run-tongs) describes, with the workspace being the checkout holding the current directory, or the current directory itself outside a checkout.
Under a [project](orgs.md#projects) root, tongs that mount `workspace` get `plan/`. In a project workspace they are left out, and the workspace root is no tong layer. Anywhere else under the root but its `plan/` checkout, `run` refuses.
A workspace tong asks for [approval](tongs/approval.md) as at a launch, and `--no-prompt` refuses an unapproved one instead.
Secrets are resolved on the host, where your provider CLI can prompt, and delivered as they are to a sidecar ([Secret providers](tongs/secrets.md)).

The container gets `-it` when stdin and stdout are both terminals and `-i` otherwise, so input can be piped in and piped output stays clean.
With `-t` the tong's stderr is merged into its stdout with CRLF line endings.
`run` exits with the tong's status, or 128 + n when signal n ends the run; it exits 1 when it refuses or fails around the run: TONG not runnable or invalid, not approved, a bad provider table, or a docker or secret error.

Each run's container is named `swarmforge-run-<tong>-<id>`, with `<tong>` made docker-safe, and labelled `swarmforge.tong.name` with the exact name and `swarmforge.run.launch=<id>`.
It is removed on every way out except those that [skip teardown](tongs/README.md#quick-start-run-a-tong).
`docker ps -a --filter label=swarmforge.run.launch` lists every run's container, live ones included, so remove with `docker rm -f` only those whose run is gone.

`run` is meant for you at a terminal, not for agents.

## Creating and editing an org

`swarmforge org add --name NAME [--path ORG_ROOT] [--data-dir HARNESS[=DIR]]... [--repo [NAME=]PATH]...` writes a new [org file](orgs.md#creating-an-org) and prints its path.
`swarmforge org repo add --org ORG [PATH] [--name NAME]` and `swarmforge org repo remove [--org ORG] [NAME]` change the repos an [org](orgs.md#repos) lists; both default to the repo holding the current directory.
`swarmforge org list`, `swarmforge org show NAME`, and `swarmforge org which [PATH]` print what the org files hold and which org a directory gets; see [Checking it](orgs.md#checking-it).

## Creating a project

```bash
swarmforge project new storefront --org acme api web               # -> ./storefront
swarmforge project new storefront --org acme --path ~/code/acme/storefront api web
```

`project new NAME --org ORG [--path DIR] REPO...` lays out a [project](orgs.md#projects) of ORG's repos at `DIR`, by default `./NAME`, lists it under ORG's `projects`, and prints `DIR`:

```
storefront/
  api.git/   a bare repository of api
  web.git/   a bare repository of web
  plan/      a separate repository, empty
```

Each `<repo>.git` is made as `clone` makes `repo/.git`: fetched from the `origin` of the checkout ORG lists for that repo, with HEAD at the remote's default branch.
It shares no objects with that checkout.
`plan/` is made as `clone` makes it.
[`tmux open`](cli.md#opening-a-repo-in-tmux) anywhere under `DIR` opens the project's session, and [`worktree new NAME`](cli.md#workspaces-in-a-project) adds a workspace to it.

These are refused before anything is made: a `DIR` that exists, a `REPO` whose checkout is missing or has no `origin`, and anything [ORG's file would refuse](orgs.md#projects) with the project in it.
If a clone fails, `DIR` is removed and the org file is left as it was; it is written last, keeping its comments.

### Changing a project's repos

```bash
swarmforge project repo add lib                                    # in the project
swarmforge project repo remove web --project storefront --org acme
```

`project repo add|remove [--project NAME --org ORG] REPO` changes the repos of the project whose root, `ROOT`, holds the current directory, or of the one `--project NAME --org ORG` names.

`add` clones `REPO` into `ROOT/REPO.git` as `project new` clones each repo, adds it to the project's `repos`, and prints that path; no workspace is touched.
An existing `ROOT/REPO.git` is refused, and if the clone fails it is removed and the org file is left as it was.

`remove` drops `REPO` from the project's `repos` and prints `ROOT/REPO.git`, which it leaves on disk.
It is refused while any workspace in the project still has a worktree of `REPO`, and the refusal names each one.
A project keeps at least one repo, so removing its last repo is refused too.

Both edit the project's `repos` list in place, keeping the org file's comments; a list written in flow style, such as `repos: [api, web]`, is refused, to be edited by hand.

## Shell completion

```bash
eval "$(swarmforge completion bash)"     # in ~/.bashrc
eval "$(swarmforge completion zsh)"      # in ~/.zshrc
```

[`install.sh`](installation.md#the-install-script) adds one of these for you.
`swarmforge completion bash` prints a bash completion script; `source <(swarmforge completion bash)` loads it too, and it needs no bash-completion package.
`swarmforge completion zsh` prints a zsh one that registers with `compdef`, running `compinit -i`, which skips insecure directories without asking, first if nothing has yet.
TAB then completes subcommands at every level, such as `worktree new` and `org repo add`, the options of the subcommand being typed, and the values an argument takes: harness names for `launch` and `--harness`, and paths for path arguments, such as `init PATH` or `--message-file`, with the shell's own quoting and `~`.
An option already given is not offered again unless it repeats, such as `--harness`, and `--opt=value` completes the value after the `=`.
Once make's or a tong's own arguments begin, past `launch HARNESS --` or `run TONG`, it completes file names.
The script runs the checkout's own `bin/swarmforge` by its absolute path, so it works without that being on `PATH`; an argument such as a URL or `-m TEXT` completes nothing.

Some values complete from what is on disk, read at each TAB:

- `worktree close NAME`: the layout's linked worktrees that `close` takes, less the default branch's.
  In a project: its workspaces.
- `worktree new NAME`: the layout's local branches that no worktree has checked out and `new` can place; `--from REF`: its local branches, remote-tracking branches and tags, less symbolic refs such as `origin/HEAD`.
  In a project: for NAME, the workspaces lacking a repo and the local branches of any repo that no worktree of any repo has checked out and that name nothing under the root; for `--from`, the refs every repo has.
- `--org` and `org show NAME`: the org names, from the org files' names, so an org whose file does not load is still offered.
- `tmux open --org ORG NAME...`: the repos ORG lists, then its projects; without `--org`, directories.
- `org repo remove --org ORG NAME`: the repos ORG lists; without `--org`, which NAME needs, nothing.
- `project new --org ORG REPO...`: the repos ORG lists.
- `project repo add|remove`: ORG's projects for `--project`; for `REPO`, the org's repos the project lacks (`add`) or has (`remove`), in the project named or holding the current directory.
- `run TONG`: the runnable tongs `swarmforge run` lists, from the same layers and `--org`.

These only read files and run read-only git; where they cannot answer, such as outside a layout or for an unknown org, nothing is offered.
Path completion needs bash 4 or later; under bash 3.2, the macOS default, path arguments complete nothing.

## Running a harness from a worktree

The `run_*` harness targets ask `bin/workspace` for the workspace root of `WORKSPACE_DIR` and mount it at `/workspace`: git's top level in a checkout or worktree, and `WORKSPACE_DIR` itself outside git and at a clone root.
In a [project](orgs.md#projects), the root is the project root or the workspace holding `WORKSPACE_DIR`, as in [Launching in a project](cli.md#launching-in-a-project).
For a linked git worktree they also mount the shared git common directory so git operations keep working inside the container.
So `oc` works from repo roots, subdirectories, and linked worktrees such as `repo/main` with no extra flags, and the other `run_*` targets from the same places with their usual `WORKSPACE_DIR=$(pwd)`.
A session launched in a worktree sees that one branch.
[`swarmforge worktree new --harness`](cli.md#adding-and-closing-worktrees) adds a worktree and launches there in its own tmux window.
The layout is safe under the [git guard](git-guard.md).

## Launching at a clone root

Launching at the root of a `clone` or `init` layout, `repo/` itself, starts a session that sees every worktree beside it.
`repo/` is [read-only](git-guard.md) as a whole, worktrees the host adds mid-session included.
The session can run `git log` and `git worktree list` there but commits nothing to the code repository; commit from a session launched in the worktree.

`repo/plan/`, the session's own repository, is the one writable path, and the session commits there.
A tong that mounts `workspace`, such as one you define to sign or push commits, mounts `repo/plan/` instead of `repo/`, so it acts on the plan repository.
`clone` and `init` create `plan/`; for a layout without one, run this on the host in `repo/`:

```bash
mkdir plan && git -C plan init
```

`plan/` starts with no remote, and its config is read-only in the session, so add one on the host, also in `repo/`:

```bash
git -C plan remote add origin URL
```

Without `plan/` as a repository of its own, the session starts with nothing writable, and the launcher says why and leaves out every tong that mounts `workspace`; `swarmforge run` refuses to run one there.

## Launching in a project

A launch anywhere in a [project](orgs.md#projects) works on the whole project root or on one whole workspace, never on a single repo.
It takes the project's org; one that `--org` or `SWARMFORGE_ORG` picks otherwise is refused, and so is a launch inside a `<repo>.git` or in a directory under the root that no workspace holds.
Harnesses that start in `/repos/<slug>` start in `/repos/<org>-<project>` in every session of the project, one in `plan/` included, unless `SWARMFORGE_REPO_SLUG` names another.

At the project root, the session is like one at a [clone root](cli.md#launching-at-a-clone-root): the [git guard](git-guard.md) keeps the root read-only, and `plan/` is the one writable repository, which tongs that mount `workspace` mount.
A launch in `plan/` itself is a session in that checkout.

In a workspace, even from deep in one of its repos, the session mounts the workspace, with each repo's worktree writable and guarded as the [git guard](git-guard.md) guards a linked worktree, so `git status`, `commit` and `switch -c` work in each repo.
A repo whose `.git` does not point into its `<repo>.git` is left out, and the launch says so.
The workspace root belongs to no repository, and git fails there, as the git guard describes.
Agents write that root, so neither its `.swarmforge/tongs` nor its repos' are loaded, and the launch says so; nor is the default [`ENV_FILE`](reference/environment.md#running-a-session).
Every tong that mounts `workspace` is left out, with a reason at launch.
`--plan` mounts the project's `plan/` at `/plan`.
