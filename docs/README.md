# Swarmforge documentation

## Running a session

- [Installation](installation.md) — prerequisites, the install script, pinning an OpenCode release, several aliases against one checkout.
- [Windows (WSL)](windows.md) — Ubuntu under WSL 2 with Docker Desktop, set up to run the installation steps.
- [swarmforge CLI](cli.md) — `swarmforge clone` and `swarmforge init`, the worktree layout they create, creating a project with `swarmforge project new` and changing its members, `swarmforge tmux open`, `swarmforge worktree new` and `close`, `swarmforge run`, and shell completion.
- [Orgs](orgs.md) — one file per org setting its config repo, git identity, and per-harness settings, and which org a launch picks.
- [Git repos and worktrees](git-guard.md) — the read-only git mounts every session gets, what they stop, and what they do not.

## Harnesses

- [OpenCode](harnesses/opencode.md)
- [Claude Code](harnesses/claude-code.md)
- [Grok Build CLI](harnesses/grok.md)
- [Codex CLI](harnesses/codex.md)

## Configuration and assets

- [Configuration and assets](configuration.md) — the four layers skills, commands, and agents are collected from, the three a harness's config is merged from, and why this checkout ranks differently in each.
- [Agents](authoring/agents.md) — the unified subagent format and what each harness makes of it.
- [Skills](authoring/skills.md)
- [Commands](authoring/commands.md)

## Tongs

- [Tongs](tongs/README.md) — what a sidecar tong is, running one, the `run` tongs you start by hand, and where definitions live.
- [Definition format](tongs/definitions.md)
- [Secret providers](tongs/secrets.md)
- [First-run approval](tongs/approval.md)

## Working on Swarmforge

- [Harness lifecycle](development/architecture.md) — what a harness directory holds and the phases every run walks.
- [Setup requirements](development/setup-requirements.md) — source map, readiness checks, and remaining runtime validation.
- [Testing](development/testing.md) — the unit suite, the linter, and the skill evals.

## Reference

- [Environment variables](reference/environment.md) — every knob, its default, and whether it is a `make` variable, a host variable, or one the container is given.
- [Make targets](reference/make-targets.md) — the build, run, update, stop, and name families, how a container is named, the test targets, and what each one accepts.

## Reading paths

- **First session in a container** — [Windows (WSL)](windows.md) if you are on Windows, [Installation](installation.md), then your harness's page, then [Git repos and worktrees](git-guard.md) for what the read-only mounts change about git.
- **Giving an agent a credential without handing it over** — [Tongs](tongs/README.md), [Definition format](tongs/definitions.md), [Secret providers](tongs/secrets.md).
- **Sharing skills, commands, and agents across repos** — [Configuration and assets](configuration.md), then [Agents](authoring/agents.md).
- **Adding a harness or changing startup** — [Harness lifecycle](development/architecture.md), then [Testing](development/testing.md).
