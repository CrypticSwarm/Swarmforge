# Environment variables

Every knob, its default, and where it is read. The reasoning behind a knob is on the page that owns its subject: [Configuration and assets](../configuration.md) for the layers, the [harness pages](../README.md#harnesses) for a harness, [Make targets](make-targets.md) for which target takes what.

Three kinds, set three different ways:

- **Make variables** — `make run_claude DATA_DIR=/srv/claude`, or exported before the call. Nearly all are `?=`, so either wins over the default.
- **Host environment** — read by [`install.sh`](../installation.md), `bin/swarmforge`, or the launcher; exporting is the only way to set them.
- **Container environment** — set for you, and read inside the anvil by the [lifecycle drivers](../development/architecture.md).

## Values that are not knobs

Computed with `:=`, which ignores an exported value. A command-line assignment still wins, and for the last two that breaks the container.

| Variable | Value |
| --- | --- |
| `SWARMFORGE_DIR` | the directory holding the `Makefile`, which every checkout-relative default derives from |
| `WORKSPACE_NAME` | the repository, the worktree and a digest of `WORKSPACE_DIR` resolved, which [names the container](make-targets.md#container-names) |
| `UID` `GID` | `id -u` and `id -g`, so session files come out owned by you |
| `PLAN_MOUNT` | `/plan`, where `MOUNT_PLAN` mounts the plan repository |
| `WORKSPACE_MOUNT` | `/workspace`, named by the entrypoint, the layer env, and the [git-dir guard](../git-guard.md) alike |
| `ANVIL_HOME` | `/home/anvil`, hardcoded again in `anvil/entrypoint.sh` |

## Running a session

Read by every `run_<harness>` target.

| Variable | Default | What it does |
| --- | --- | --- |
| `WORKSPACE_DIR` | `$(CURDIR)` | The directory the session launches in. A command-line `PROJECT_DIR` is read when `WORKSPACE_DIR` is not given on the command line. Computed with `:=`, so only a command-line value of either counts and an exported one is ignored. |
| `GITCONFIG_FILE` | `$(HOME)/.gitconfig` | Mounted read-only at `/home/anvil/.gitconfig` when it is a file, and skipped when it is not, so an agent commits under your `user.name` and `user.email`. |
| `ENV_FILE` | `$(WORKSPACE_DIR)/.swarmforge/env` | Passed as `docker run --env-file` when the file exists. The route for anything the harness wants in its environment that no make variable names. In a [project workspace](../cli.md#launching-in-a-project), which agents write and no repository tracks, the default is not read; a value you set is. |
| `TIMEZONE` | the host's zone | Arrives as `TZ`. The default is read from the host: `TZ`, the `/etc/localtime` link or `/etc/timezone`, else `Etc/UTC`. A name with no file under `/usr/share/zoneinfo` keeps the image default and warns on stderr. |
| `NETWORK` | empty | An extra pre-existing docker network the anvil joins, such as one a host service like Ollama is reachable on. The anvil always runs on a network of its own, which no other anvil joins. You create and remove this one; `make clean` leaves it alone. `test-skills` runs on it when set, and on docker's default bridge otherwise. |
| `NO_PROMPT` | empty | Non-empty passes `--no-prompt` to the launcher, so a workspace tong that needs [approval](../tongs/approval.md) refuses the launch instead of asking. |
| `MOUNT_PLAN` | empty | Non-empty passes `--plan-at $(PLAN_MOUNT)` to the [git-dir guard](../git-guard.md), which mounts the clone layout's or project's `plan/` repository read-write at `/plan` with its guard, or says why it cannot and lets the launch go ahead. [`swarmforge launch --plan`](../cli.md#launching-a-harness) sets it. |
| `OPENING_MESSAGE_FILE` | empty | A file whose text the harness starts with as its opening prompt. Passed to the launcher as `--opening-message`, which mounts it read-only into the anvil; only the path is on any command line. The launcher refuses a file over 64 KiB, not UTF-8, or holding a NUL byte before anything starts. [`swarmforge launch -m` or `--message-file`](../cli.md#launching-a-harness) sets it to a new private copy of the message, and `--message-copy` to the private copy it names. Afterwards the launcher removes the file only when it sits in your own `swarmforge-opening-message-<uid>` directory under the system temp dir, where those copies go. |
| `SWARMFORGE_REPO_SLUG` | empty | The path under `/repos` the workspace mounts at; empty derives it from the remote URL, then the basename, and in a [project](../cli.md#launching-in-a-project) is `<org>-<project>`. Slug-mounting harnesses only, not `run_opencode`. |
| `SWARMFORGE_REMOTE_NAME` | `origin` | Which remote's URL the slug comes from. |

## Per-harness storage and arguments

| Harness | Image | Container | Extra arguments |
| --- | --- | --- | --- |
| [OpenCode](../harnesses/opencode.md) | `OPENCODE_IMG` = `opencode:local` | `OPENCODE_CTR` = `opencode-$(WORKSPACE_NAME)` | `OPENCODE_ARGS` |
| [Claude Code](../harnesses/claude-code.md) | `CLAUDE_IMG` = `claude-code:local` | `CLAUDE_CTR` = `claude-$(WORKSPACE_NAME)` | `CLAUDE_ARGS` |
| [Grok Build CLI](../harnesses/grok.md) | `GROK_IMG` = `grok-build:local` | `GROK_CTR` = `grok-$(WORKSPACE_NAME)` | `GROK_ARGS` |
| [Codex CLI](../harnesses/codex.md) | `CODEX_IMG` = `codex-cli:local` | `CODEX_CTR` = `codex-$(WORKSPACE_NAME)` | `CODEX_ARGS` |

| Variable | Default | What it does |
| --- | --- | --- |
| `DATA_DIR` | `$(HOME)/.local/share/<harness>` | The launched harness's login and session state, for every harness. OpenCode mounts it at `/home/anvil/.local/share/opencode`; Claude Code, Grok and Codex mount its `home/` as the whole `/home/anvil`. [One per harness](../installation.md#multiple-aliases-workpersonal). |
| `*_ARGS` | empty | Appended to the harness binary's argv, word-split by the shell. |

## Asset layers

The roots the four skill, command, and agent layers resolve against; [Asset layers](../configuration.md#asset-layers) has the precedence.

| Variable | Default | What it points at |
| --- | --- | --- |
| `SWARMFORGE_ORG_CONFIG_ROOT` | empty | A checked-out org config repo. Every org default derives from it and stays empty while it is. |
| `SWARMFORGE_USER_ASSETS_DIR` | `$(HOME)/.swarmforge` | The user `.swarmforge` root: `agents/`, `tongs/`, [`orgs/`](../orgs.md), [`approvals.json`](../tongs/approval.md), [`secret-providers.yaml`](../tongs/secrets.md). |
| `SWARMFORGE_ORG_ASSETS_DIR` | `$(SWARMFORGE_ORG_CONFIG_ROOT)/.swarmforge` | The same for the org layer. |
| `SWARMFORGE_REPO_AGENTS_DIR` | `$(SWARMFORGE_DIR)/agents` | The repo layer's agents, pointed at directly so the rest of the checkout is never mounted. |
| `SWARMFORGE_USER_DOTAGENTS_DIR` | `$(HOME)/.agents` | The user layer's portable `skills/` and `commands/`. |
| `SWARMFORGE_ORG_DOTAGENTS_DIR` | `$(SWARMFORGE_ORG_CONFIG_ROOT)/.agents` | The same for the org layer. |
| `SHARED_SKILLS_DIR` | `$(SWARMFORGE_DIR)/skills` | The repo layer's skills. |
| `SHARED_COMMAND_DIR` | `$(SWARMFORGE_DIR)/commands` | The repo layer's commands. |
| `SWARMFORGE_REPO_TONGS_DIR` | `$(SWARMFORGE_DIR)/tongs` | The repo layer's [tong](../tongs/README.md) definitions, read on the host. |

Both org defaults are empty while `SWARMFORGE_ORG_CONFIG_ROOT` is. Every asset mount but the two `SHARED_` ones is skipped when its directory is absent, rather than created empty. The workspace layer has no variable: it is `.agents` and `.swarmforge` under the resolved workspace.

## Config layers

Where a harness's config is merged from and where it lands; [Config layers](../configuration.md#config-layers) has the precedence and the per-harness directories.

All five are target-specific `?=` assignments on each `run_<harness>` rule, defaulted from that harness's `harness.mk`. An environment or command-line value replaces the default — so a `make` run from inside an anvil inherits `SWARMFORGE_CONFIG_DEST` and `SWARMFORGE_CONFIG_RESET` from the session around it.

| Variable | Default | What it does |
| --- | --- | --- |
| `SWARMFORGE_USER_CONFIG_DIR` | per harness | Mounted at `/tmp/swarmforge-config/user`. This mount alone is unconditional, so the run target creates the directory. |
| `SWARMFORGE_ORG_CONFIG_DIR` | per harness | Mounted at `/tmp/swarmforge-config/org` when present. |
| `SWARMFORGE_REPO_CONFIG_DIR` | per harness | Mounted at `/tmp/swarmforge-config/repo` when present. |
| `SWARMFORGE_CONFIG_DEST` | per harness, below | Where the merge lands in the container. Empty skips the config phase. |
| `SWARMFORGE_CONFIG_RESET` | per harness, below | `1` deletes the destination before merging. |

| Harness | Config destination | From `SWARMFORGE_CONFIG_DEST`? | Reset | From `SWARMFORGE_CONFIG_RESET`? |
| --- | --- | --- | --- | --- |
| OpenCode | `/home/anvil/.config/opencode` | yes | on | yes |
| Grok | `/home/anvil/.grok` | yes | off | yes |
| Claude Code | `/run/swarmforge/claude-config` | no, the spec pins it | off | yes |
| Codex CLI | `/run/swarmforge/codex-config` | no, the spec pins it | on | no, the spec forces it on |

Each harness also has plain-`=` `<PREFIX>_`-named defaults in its fragment: `CLAUDE_USER_CONFIG_DIR=/srv/x` overrides one harness, the `SWARMFORGE_` name whichever is running.

`scripts/skill_eval.py` sets its own `OPENCODE_CONFIG_DIR` inside the eval container: a throwaway directory assembled once per run from `scripts/skill_eval_opencode.json` and the checkout's `skills/` and `commands/`.

## Building images

| Variable | Default | What it does |
| --- | --- | --- |
| `DEBIAN_TAG` | `trixie-slim` | The `debian:` tag every stage builds from. |
| `SWARMFORGE_HARNESS_INSTALL_BUST` | `0` | Invalidates one image's harness install layer. `update_<harness>` sets it to `date +%s`. |
| `OPENCODE_VERSION` | empty | The OpenCode release to pin; empty installs the installer's latest. |

`anvil/Dockerfile`'s own build args. The targets supply `AGENT` and map `OPENCODE_VERSION` onto the version pin; the rest are for a hand-run `docker build`.

| Build arg | Default | What it does |
| --- | --- | --- |
| `AGENT` | `opencode` | The harness to install. A name with no `swarmforge/harness/<name>/install.sh` fails the build. |
| `SWARMFORGE_HARNESS_VERSION` | empty | The version pin that harness's `install.sh` reads; `OPENCODE_VERSION` maps onto it. |
| `PYTHON_VERSION` | `3.12.7` | The CPython release built into `/opt/python`. |
| `RUBY_VERSION` | `3.2.11` | The Ruby release built into `/opt/ruby`. |
| `RUBY_SHA256` | the `3.2.11` tarball's | The checksum the Ruby tarball must match. Change it together with `RUBY_VERSION`, or the build fails. |
| `BUNDLER_VERSION` | `2.6.9` | The Bundler release installed alongside Ruby's default one. |
| `NODE_MAJOR` | `26` | The NodeSource major version. |
| `PLAYWRIGHT_VERSION` | `1.63.0` | The Playwright release whose chromium is installed. |
| `COREPACK_VERSION` | `0.36.0` | The Corepack release, installed from npm, behind the image's `yarn`. |
| `COREPACK_SHA256` | the `0.36.0` tarball's | The checksum the Corepack tarball must match. Change it together with `COREPACK_VERSION`, or the build fails. |

## Tests and tooling

What each target runs is in [Testing](../development/testing.md).

| Variable | Default | Read by |
| --- | --- | --- |
| `DOCTOR_ARGS` | empty | `make doctor`, as CLI options such as `--harness codex --json` |
| `SETUP_ARGS` | empty | `make setup`, as CLI options such as `--harness claude` |
| `PYTHON` | `python3` | Every invocation: `make` derives `WORKSPACE_NAME` through it, and `make test` and the `run_*` launcher shims run on it. |
| `RUFF` | `ruff` | `make lint`, as the path to the ruff binary. |
| `MODEL` | empty | `make test-skills`, which requires it. |
| `EVAL_MODEL` | `$(MODEL)` | The judge model, when judging is on. |
| `TEST_ENABLE_JUDGE` | empty | Non-empty adds `--enable-judge`. |
| `TEST_SKILL` | empty | Non-empty adds `--skill <name>`. |
| `TEST_TIMEOUT_S` | `600` | The per-scenario timeout. |
| `TEST_DATA_DIR` | `DATA_DIR`, else `$(HOME)/.local/share/opencode` | The OpenCode data dir the eval container gets. |
| `FORCE_COLOR` | unset | Host environment. `make test-skills` passes `--color always` and forwards nothing, so `1` reaches a hand-run `scripts/skill_eval.py --color auto` only. |

## On the host

[`install.sh`](../installation.md) reads four variables from your shell rather than from `make`:

| Variable | What it does |
| --- | --- |
| `OC_RC_FILE` | The rc file to append the `oc` alias and the completion line to, skipping the per-platform search. |
| `HOME` | Both halves of the install write under it, and the rc candidates derive from it. Unset, the script exits. |
| `SHELL` | Its basename picks which rc candidates are tried first. |
| `PATH` | Only to warn when `~/.local/bin` is not on it. |

The launcher reads `SWARMFORGE_USER_ASSETS_DIR` from its own environment too, as the fallback root for `approvals.json` and `secret-providers.yaml` when a call passes neither `--approvals` nor `--providers`. It also reads `TMUX`, `TMUX_PANE`, and `TMUX_TMPDIR`, which only a [`tmux-socket`](../tongs/definitions.md#mounts) tong uses; `make` passes them through unchanged.

`swarmforge launch`, `run`, `doctor`, and `setup` read `SWARMFORGE_ORG`, which names the [org](../orgs.md) to use, and look for org files in `orgs/` under `SWARMFORGE_USER_ASSETS_DIR`, which is also where `swarmforge org repo` edits them.
`swarmforge run` reads the tong layer variables, `SWARMFORGE_USER_ASSETS_DIR`, `SWARMFORGE_ORG_CONFIG_ROOT`, `SWARMFORGE_ORG_ASSETS_DIR`, and `SWARMFORGE_REPO_TONGS_DIR`, from its environment, with the defaults a launch gives them.

[`swarmforge clone` and `swarmforge init`](../cli.md) drop `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_COMMON_DIR`, `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`, and `GIT_NAMESPACE` from the environment they hand git, since `git -C` does not override them.

## Inside the container

| Variable | Value | Read by |
| --- | --- | --- |
| `SWARMFORGE_UID` `SWARMFORGE_GID` | the host `id -u` / `id -g` | `anvil/entrypoint.sh`, which creates the `anvil` user at those ids. Both fall back to `1000`. |
| `SWARMFORGE_AGENT_BIN` | the harness name | The entrypoint, which execs `/usr/local/bin/$SWARMFORGE_AGENT_BIN`. Baked into the image as `ENV` from `AGENT`, and passed again by the Claude, Grok, and Codex run targets. Falls back to `opencode`. |
| `HOME` | `/home/anvil` | Set by the user-phase driver before the exec. `make test-skills` sets the same value with `-e HOME`, since it runs the eval script in place of the entrypoint. |
| `TZ` | `TIMEZONE` | The entrypoint's timezone step. |
| `TERM` `COLORTERM` | forwarded from your shell | The harness binary. |
| `PATH` | `/opt/python/bin` and `/opt/ruby/bin` ahead of the image default, `$GEM_HOME/bin` after it, since the session can write there and root resolves commands through the same `PATH` | Every process in the container. Claude's `pre_exec` prepends the git-wrapper directory on top of it when the root phase installed one. |
| `GEM_HOME` | `/home/anvil/.gem` | RubyGems and Bundler, as where gems install. `/opt/ruby` belongs to root, and the anvil home persists for every harness but OpenCode. |
| `PLAYWRIGHT_BROWSERS_PATH` | `/ms-playwright` | Playwright, for the chromium the image installs. |
| `COREPACK_ENABLE_DOWNLOAD_PROMPT` `COREPACK_ENABLE_AUTO_PIN` | `0` | Corepack, behind the image's `yarn`: it fetches the release a project's `packageManager` names, or Yarn 1 when there is none, without waiting on a prompt or writing that field into `package.json`. |
| `SWARMFORGE_CONFIG_{USER,ORG,REPO}_DIR` | `/tmp/swarmforge-config/{user,org,repo}` | `swarmforge.harness.init`, as the three config layers. |
| `SWARMFORGE_ASSETS_{USER,ORG,REPO}_DIR` | `/tmp/swarmforge-assets/{user,org,repo}` | `swarmforge.harness.init`, as the agent-definition layers. |
| `SWARMFORGE_DOTAGENTS_{USER,ORG}_DIR` | `/tmp/swarmforge-dotagents/{user,org}` | `swarmforge.harness.init`, as the portable skill and command layers. |
| `SWARMFORGE_SKILLS_DIR` | `/home/anvil/.swarmforge/skills` | `swarmforge.harness.init`, as the repo skill layer. |
| `SWARMFORGE_COMMAND_DIR` | `/home/anvil/.swarmforge/command` | `swarmforge.harness.init`, as the repo command layer. |
| `SWARMFORGE_CONFIG_DEST` `SWARMFORGE_CONFIG_RESET` | the make variables, passed through | `swarmforge.harness.init`. |
| `SWARMFORGE_TONG_MCP_FILE` | `/tmp/swarmforge-tong-mcp.json` | `swarmforge.harness.init`, as the generated MCP fragment to merge. Set only for a session with MCP tongs and a harness whose spec takes the path by environment variable; one that takes a flag gets the same mount on its command line. |
| `SWARMFORGE_OPENING_MESSAGE_FILE` | `/tmp/swarmforge-opening-message` | `swarmforge.harness.execute`, which puts the file's text on the harness argv through the spec's `opening_prompt` hook. Set only when `OPENING_MESSAGE_FILE` names a file. |
| `SWARMFORGE_TONG_<NAME>_HOST` `_PORT` `_PATH` | the tong's alias and port, or its mountpoint | The agent. One set per `port` or `volume` [tong](../tongs/definitions.md#interface-kinds). |
| `SWARMFORGE_WORKSPACE_HOST_PATH` | the host path a `workspace` mount binds: the workspace, or at a clone root its `plan` repository, unset without one; in a project workspace, its root, for a [`project: true`](../tongs/definitions.md#project-mode) tong only | A `session` tong that mounts [`docker-socket` or `tmux-socket`](../tongs/definitions.md#mounts). Never a `shared` tong. A definition may not set it, or any other `SWARMFORGE_*` name. |
| `SWARMFORGE_WORKSPACE_REPOS` | a compact JSON array of `{"name", "path"}`, one per repo of the project workspace in the org file's order, `path` the repo's container path under the tong's first `workspace` mount, or under the anvil's start directory (`/repos/<slug>` for the harnesses that start there, the slug `SWARMFORGE_REPO_SLUG` may override; else `/workspace`) | In a [project workspace](../tongs/definitions.md#project-mode) only: the anvil, and each tong that mounts `workspace` and sets `project: true`. |
| `TMUX` | the launcher's `$TMUX`, with the socket re-pointed under `/run/swarmforge-tmux` | A `session` tong that mounts [`tmux-socket`](../tongs/definitions.md#mounts), so a stock `tmux` client reaches the host server. This and `TMUX_PANE` override any plain value the definition sets, and a secret reference to either is refused at validation; a definition may not set `SWARMFORGE_SESSION_HANDLE` at all. |
| `TMUX_PANE` | the launcher's `$TMUX_PANE` | The same tong, as tmux's default target, not a restriction: the tong can still name any pane. Set only when the launcher has one; the definition's own value is dropped either way. |
| `SWARMFORGE_SESSION_HANDLE` | the anvil's container name (`--name`) | The same tong, as the session it serves. |
| `SWARMFORGE_BIN_HOST_PATH` | the host path of the launching checkout's `bin/swarmforge`, resolved by `bin/run-anvil` | The same tong, as the command to run on the host through tmux. |
| `SWARMFORGE_REPOSITORY_HOST_PATH` | the host path of the `clone`/`init` layout's root, which holds its bare `.git` and worktrees; set only when the session runs at that root | The same tong, as the repository it can reach no other way: there `SWARMFORGE_WORKSPACE_HOST_PATH` is the `plan` repository. |
| `CLAUDE_CONFIG_DIR` | [the merged config dir](../harnesses/claude-code.md#the-config-directory) | `claude`, set by its `pre_exec` hook. |
| `CLAUDE_SECURESTORAGE_CONFIG_DIR` | `/home/anvil/.claude` | `claude`, set by the same hook. |
| `PYTHONPATH` | `/usr/local/lib/swarmforge` | Both lifecycle drivers, so the copied package imports. Dropped before the harness is exec'd. |
| `PYTHONCOERCECLOCALE` | `0` | The user-phase driver alone, so the interpreter does not put `LC_CTYPE` into the environment the harness inherits. Dropped before the exec. |
