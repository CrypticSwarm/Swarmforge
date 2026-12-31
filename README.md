# Swarmforge

![Swarmforge: The foundation for forging robust systems and dependable tools](docs/images/swarmforge-banner.jpg)

Swarmforge is a builder-focused environment for designing, refining, and reusing processes and the tools they produce.
It emphasizes robustness, constraint-driven design, and interoperability over ad-hoc interaction or one-off execution.

## Installation

Check the [prerequisites](docs/installation.md#prerequisites) first.
On Windows, set up [WSL](docs/windows.md) and run everything below inside it.

For guided setup, run this from the checkout before installing the CLI:

```bash
python3 bin/swarmforge setup
```

The wizard checks host tools, lets you choose harnesses, and asks before adding
shell integration, building missing images, or running a temporary mount test.
For a read-only report, use `python3 bin/swarmforge doctor` (add `--json` for
machine-readable output). Both also have `make setup` / `make doctor` targets.
See [Setup and doctor](docs/installation.md#guided-setup-and-doctor) for scope and overrides.

The manual installation steps remain available:

1. Add the shell helper alias and link the `swarmforge` command:

```bash
bash ./install.sh
```

This appends an `oc` alias to your shell rc file that runs [`swarmforge launch opencode`](docs/cli.md#launching-a-harness), which runs `make run_opencode WORKSPACE_DIR=$(pwd)` against the repo's Makefile with the settings of the directory's org, if it has one.
It also links `bin/swarmforge` into `~/.local/bin` so you can run [`swarmforge`](docs/cli.md) by name, replacing a symlink already there but never a regular file, and turns on its [tab completion](docs/cli.md#shell-completion).

2. Build the container images you want:

```
make build_opencode
make build_claude
make build_grok
make build_codex
```

Or build them all at once with `make build_harnesses`.
The images share every stage below the harness install, so `make -j -O build_harnesses`
is worth it once one build has populated that cache (`-O` keeps the parallel logs apart).

3. Run from your project directory:

- OpenCode: `oc`
- Claude Code: `make run_claude WORKSPACE_DIR=$(pwd)`
- Grok Build: `make run_grok WORKSPACE_DIR=$(pwd)`
- Codex CLI: `make run_codex WORKSPACE_DIR=$(pwd)`
- Pass OpenCode overrides as arguments (`oc OPENCODE_ARGS='--profile work' DATA_DIR=...`) or env vars (`DATA_DIR=... oc`).
- Containers take the host's timezone, which git commit timestamps use; override it per run with `oc TIMEZONE=America/New_York`.

[Installation](docs/installation.md) carries the rest: which rc file `install.sh` writes, pinning OpenCode to a release, and pointing several aliases at one checkout.

## Documentation

[docs/](docs/README.md) is the index. The pages behind it:

- [Installation](docs/installation.md), [Windows (WSL)](docs/windows.md), [swarmforge CLI](docs/cli.md), [Orgs](docs/orgs.md), and [Git repos and worktrees](docs/git-guard.md) — getting a session running, and what the read-only git mounts change about it.
- [OpenCode](docs/harnesses/opencode.md), [Claude Code](docs/harnesses/claude-code.md), [Grok Build CLI](docs/harnesses/grok.md), [Codex CLI](docs/harnesses/codex.md) — one page per harness.
- [Configuration and assets](docs/configuration.md), [Agents](docs/authoring/agents.md), [Skills](docs/authoring/skills.md), [Commands](docs/authoring/commands.md) — what every harness picks up, and how to write it once.
- [Tongs](docs/tongs/README.md) — sidecar containers that hold what the agent must not, such as credentials, and tool containers you run by hand.
- [Harness lifecycle](docs/development/architecture.md) and [Testing](docs/development/testing.md) — working on Swarmforge itself.
- [Environment variables](docs/reference/environment.md) and [Make targets](docs/reference/make-targets.md) — every knob and every target, for looking one up.
