# Git repos and worktrees

`.git/config` and `.git/hooks` are mounted read-only wherever the git dir is visible in the container.
Both execute on the *host* — hooks run on your next commit or checkout, and config carries `core.hooksPath`, `core.pager`, `core.sshCommand` and aliases — so the agent gets no write access to them.
`swarmforge/gitguard.py` builds those mounts, covering every git dir reachable from the workspace: the repo's own, a linked worktree's shared common dir, and the git dirs of initialized submodules — each with their own submodules and worktrees, including a submodule initialized inside a worktree, whose git dir git keeps under that worktree rather than the repository.
`remotes/` and `branches/`, the pre-config way to define a remote, are read-only for the same reason as `config`.
It also guards the pointers that say where config and hooks live (`commondir`, a `.git` that is a `gitdir:` file, and `config.worktree` where `extensions.worktreeConfig` is on), and binds every directory on the way down onto itself, since a plain directory containing a read-only mount can still be renamed aside and recreated writable.
A guarded path that is absent is created on the host first so there is no gap to slip through — a repo with no `config` works fine, which makes its absence room to write one rather than a sign there is nothing to guard.
The placeholders are inert, though a repo that gains a `commondir` starts answering `git rev-parse --git-common-dir` with an absolute path instead of `.git`.
In a bare git dir the `commondir` placeholder is not inert: git takes any git dir holding one for a linked worktree's and ignores `core.bare`, so a bare `repo/.git` with sibling worktrees reads as a checkout of `repo/`, where `git status` lists the worktrees as untracked and `git clean` would remove them.
The guard warns and prints the fix, which moves `core.bare` into `config.worktree` under `extensions.worktreeConfig`; git reads that file after deciding, so the repo stays bare and its worktrees stay checkouts.
`swarmforge clone` and `swarmforge init` apply it at creation, so a layout they build stays bare under the guard.
Wherever the workspace is writable, only git dirs that exist when the session starts are covered — a repo the agent clones or `git init`s inside the workspace, or an unrelated checkout vendored there, is not.
A `.git` written into an existing subdirectory shadows the guarded repo for anything run from inside that directory: `git status` at the root neither reports it nor executes it, and a git-aware shell prompt or editor entering the directory is enough to run what its config says. `safe.directory`, git's gate for this, keys on ownership, and the container runs as your own uid.

When the workspace is a linked worktree, one mount goes the other way.
The worktree's git dir records the checkout it belongs to in `gitdir`, by the path that checkout has on the host — and the container gets the git dirs at their host paths but never a checkout there.
Git still finds the worktree root by walking up from the working directory, so `git rev-parse --show-toplevel` is unaffected; what goes wrong is everything that reads the record.
`git worktree list` names that worktree by its host path and calls it `prunable`, and a harness that resolves its project root from the record — folder trust, in particular, is usually keyed on it — answers with a directory the container does not have.
A read-only mount over the record spells the checkout the way the session reaches it, `/workspace` or `/repos/<slug>`, so those answers match the directory the agent starts in.
The host's record is neither written nor moved: `git worktree list` and `git worktree prune` read it on the host, where a container path reads as a worktree that has gone away.
Only the workspace's own record is restated, so the repository's other linked worktrees read `prunable` inside the container.

Every linked worktree's git dir under the repository's `.git/worktrees/` is mounted read-only, except the session's own and those of worktrees checked out inside the workspace, whose files the session can reach anyway.
In a session at the main checkout, that is every worktree checked out elsewhere.
Writable, those git dirs would let a session corrupt a sibling's `HEAD` or `index`, and let `git worktree prune`, which an automatic `gc` runs, unlink a sibling's registration on the host.
`.git/worktrees/` itself stays writable, so `git worktree add` works in the container.
Nothing below a read-only git dir is mounted again, including a submodule initialized inside a sibling worktree, since a writable mount there would reopen it.
Commands that write a sibling's git dir fail in the container.
`git worktree prune` reports failing to delete a sibling, and `git gc` stops at expiring a sibling's reflog, before it reaches the prune.
`git worktree lock`, `unlock`, `move` and `remove` fail on a sibling, as does `repair` when a sibling's record needs fixing.
`git branch -m` on a branch checked out in a sibling renames the ref and then fails to update that sibling's `HEAD`, which is left naming the old branch on the host until the branch is renamed back.
The guard covers the worktrees registered at launch: one the host adds mid-session, with `swarmforge worktree new` or by spawning a session, stays writable and prunable.
In a linked-worktree session, the main checkout's own `HEAD` and `index` sit in the writable common dir and stay writable; a `clone` or `init` layout has a bare common dir, so there is no main checkout to expose.
A submodule's own linked worktrees are not covered by this and stay writable.

A session launched at the root of a `swarmforge clone` or `init` layout, `repo/` itself rather than a worktree under it, gets a read-only view of the layout and one repository of its own.
The guard recognizes the layout by `core.bare` in `repo/.git/config.worktree`.
The view is `repo/`, mounted read-only as a whole: `repo/.git`, every checkout, and anything the host adds later, such as a worktree created mid-session, its git dir and the `.git` pointer file in its checkout.
The repository is `repo/plan/`, mounted writable over the view and guarded like any checkout, with its own `.git/config` and `.git/hooks` read-only.
It is the one writable path in the workspace, and it counts only as a repository of its own, whose `.git` is a directory; anything else at `plan/` is reported at launch and leaves the session with nothing writable.
Tongs that mount `workspace` get `repo/plan/` and its guard rather than the view ([launching at a clone root](cli.md#launching-at-a-clone-root)).

The root session reads and coordinates: `git log`, `git show`, `git branch` and `git worktree list` work in the code repository.
Code is committed from a session launched in a worktree.
In the code repository, `git commit` fails because the bare root has no work tree, and fetching, creating branches and `git worktree add` or `remove` fail on the read-only view.
That is by design: any writable path into `repo/` would let the session plant what the host's git later obeys, such as a worktree's `.git` pointer aimed at a git dir with its own config, so those commands run in a shell on the host.
Running git inside a worktree from the root session fails too, because each worktree's `.git` names its git dir by host path, which the container does not mount.

A project workspace is a directory that is not a repository itself, holding one linked worktree per repo, each a checkout of the repo's bare `<repo>.git` beside the workspace.
`git-guard --repo NAME=PATH`, repeated, guards each repo the way it guards a linked-worktree session.
With `--worktree-at`, each registration is restated as `<worktree-at>/<repo>/.git`.
The workspace root itself belongs to no repository and is writable, so a `.git` the session wrote there would have host git obey its config in every shell opened at the root.
The guard creates an empty `.git` file there on the host and mounts it read-only.
Git refuses it with `invalid gitfile format` and stops looking, so `git status` at the workspace root fails while each repo, which has its own `.git`, works as usual.
Anything else already at `<workspace>/.git`, such as a `gitdir:` file, a directory, a symlink, or a hard link to a file the session can write, could still steer host git, so git-guard refuses it and exits non-zero with no mounts until it is removed.

`git-guard --project ROOT` says the workspace belongs to the project at `ROOT`, which no `.git` marks, so only the caller can say so.
Without `--repo`, `ROOT` is guarded as a clone root is: the view is the whole project, every `<repo>.git` and workspace included, no repository above `ROOT` is read, and `ROOT/plan/` is its repository, also left out when a worktree of a project `<repo>.git` is checked out inside it.

Anywhere else, the rest of the session's own git dirs stays writable, so committing, branching, fetching, and `git worktree add` work as usual.
Commands that write config do not, by design: `git config --local`, `git remote add`, `git submodule update --init`, and `git sparse-checkout` fail with `could not write config file ...: Device or resource busy`, and hook installers like `pre-commit install` or husky fail on the read-only `.git/hooks`.
`git worktree repair` and `git worktree move` fail the same way on the read-only registration above, which `status`, `commit` and `worktree list` never write.
Branch tracking is the sharp edge: `git push -u` and `git switch <remote-branch>` exit 0 and still report "set up to track", but the tracking config is silently not recorded — git treats that write failing as non-fatal. Use `git push origin HEAD:<branch>` and `git switch -c <name> --no-track origin/<branch>`, and set a repo up on the host when it needs to stick.
This narrows the git-specific surface; it does not make the workspace a trust boundary. Hooks that config already points *outside* the git dir (`core.hooksPath = .githooks`, husky) and attribute-driven filter commands live in the workspace, as do `package.json` scripts and `Makefile`s — anything you run on the host from a directory an agent could write is still yours to trust.

With `MOUNT_PLAN` set, as [`swarmforge launch --plan`](cli.md#launching-a-harness) sets it, a session in a worktree of a `clone` or `init` layout or at its root also gets `repo/plan/` at `/plan`.
It is mounted read-write with the guard any checkout gets, `.git/config` and `.git/hooks` read-only, and it sits outside every path the workspace is mounted at.
The guard leaves it out, and says why, when the workspace is not part of a layout, when `plan/` is not a repository of its own, or when a worktree of the layout is checked out inside `plan/`, where the plan's guard would leave that worktree's `.git` pointer writable.
In a project workspace, `git-guard --plan-at PATH` with `--repo` and `--project ROOT` mounts `ROOT/plan/` at `PATH` the same way, and leaves it out for the same reasons, counting a worktree of any project `<repo>.git`.
