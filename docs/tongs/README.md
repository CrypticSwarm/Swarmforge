# Tongs (sidecar processes)

A **tong** is a Swarmforge-managed sidecar container started alongside the anvil (the harness container you work in).
The name captures the primary use case: holding something hot — usually credentials — so the agent never touches it directly.
A credential-holding tong runs as a sibling container exposing an **MCP server** the agent calls over the network the anvil reaches it on; the secret material lives only in the tong's process space.
Tongs can also be plain network services (a throwaway Postgres, a fixture server), volume providers, or background side-effect processes.
A `run` tong is the exception: a one-off tool container you run in the foreground, never beside an anvil.

Tongs are YAML files discovered across the same four [asset layers](../configuration.md#asset-layers).
The host-side launcher (`swarmforge/anvil/`, run through `bin/run-anvil`) discovers, approves, starts, and tears them down; `make run_opencode` / `make run_claude` already delegate to it.

## Quick start: run a tong

1. (Only if the tong needs secrets) configure the secret-provider table (see [Secret providers](secrets.md)).
2. Drop a tong definition into a layer directory, e.g. `~/.swarmforge/tongs/<name>.yaml` (personal) or `<workspace>/.swarmforge/tongs/<name>.yaml` (project).
3. Run the anvil as usual (`oc`, or `make run_claude WORKSPACE_DIR=$(pwd)`). A **workspace**-sourced tong prints a privilege summary and asks for approval on first run (see [First-run approval](approval.md)). The launcher resolves secrets (which may prompt your provider CLI to unlock), starts the tong, waits for readiness, injects reachability into the anvil, then runs the anvil in the foreground.
4. On exit — Ctrl-C, a closed terminal or tmux pane (SIGHUP), or a plain `kill` (SIGTERM) — the anvil, the `session` tongs and the per-session network are removed. Every launch gets a per-session network of its own, with or without tongs. Only `kill -9`, `Ctrl-\` (SIGQUIT), the OOM killer, a launcher crash, or a host reboot skips teardown; the next launch in that directory [sweeps](../reference/make-targets.md#container-names) the `session` tongs and network such a launch left.

## Where definitions live

One YAML file per tong under `.swarmforge/tongs/`, merged **by name** (filename = identity) lowest to highest precedence:

- **user** — `~/.swarmforge/tongs/` (override the root with `SWARMFORGE_USER_ASSETS_DIR`)
- **org** — `$(SWARMFORGE_ORG_CONFIG_ROOT)/.swarmforge/tongs/` (override with `SWARMFORGE_ORG_ASSETS_DIR`)
- **repo** — `tongs/` in the checkout (override with `SWARMFORGE_REPO_TONGS_DIR`, which points directly at the directory)
- **workspace** — `<workspace>/.swarmforge/tongs/`, except in a [project workspace](../cli.md#launching-in-a-project), where neither the workspace's nor its repos' are loaded

A higher layer replaces a same-named tong wholesale, except the workspace, which may only `disable: true` one it inherits.
The workspace layer is gated by [first-run approval](approval.md).

## Lifecycle

- **`session`** — started with the anvil, torn down when it exits. Per-session isolation; the default for credential tongs. Each launch starts its own, on its own network, both named for the launch ([container names](../reference/make-targets.md#container-names)), so a later launch in the same directory never joins or reuses them.
- **`shared`** — long-lived, survives across anvil sessions. Started on first use on its home network, `swarmforge-shared-net`, and left running on teardown (no refcounting). It is connected to each session's network via a network alias, so the anvil and that session's `session` tongs reach it there; the anvil never joins `swarmforge-shared-net`, so sessions do not share a network through it. An org's `shared` tong instead lives on `swarmforge-shared-net-<scope>`, which only that org's anvils join, and is never connected to a session's network. A running `shared` container on its home network whose config-hash docker label still matches the current definition is reused untouched; a missing, stopped, or stale one, or one on another network, is recreated automatically. A rotated secret behind an unchanged reference does **not** churn it — force a restart with `docker rm -f <container>`. Recreating the container loses what the tong wrote inside it; state worth keeping, such as a model store, belongs in a [`volume:` mount](definitions.md#mounts). A `shared` tong may not mount the `workspace` or the `tmux-socket`, since its container would carry one session's workspace or tmux server into the next; use a `session` tong for either.
- **`run`** — a one-off foreground tool, started by [`swarmforge run`](../cli.md#running-a-tong) and removed when it exits. An anvil launch drops `run` tongs before approval and validation, so one never starts beside an anvil and never prompts on, or blocks, an anvil launch. It gets the same discovery, approval, mounts, volumes, and secret delivery as a sidecar; [Run tongs](definitions.md#run-tongs) covers what one may declare.

## Reference

- [Definition format](definitions.md) — every field a tong YAML accepts.
- [Secret providers](secrets.md) — how `${secret:...}` references are resolved and delivered.
- [First-run approval](approval.md) — the gate on workspace-sourced tongs.
