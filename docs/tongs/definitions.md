# Definition format

```yaml
# ~/.swarmforge/tongs/github-creds.yaml
description: Holds GitHub credentials, exposes push/PR operations as MCP
lifecycle: session            # session | shared | run (required)
image: ghcr.io/example/github-tong@sha256:...   # required; pinned digest recommended
env:
  GITHUB_TOKEN: ${secret:op:op://Work/github/token}  # resolved on the host launcher
  LOG_LEVEL: info             # plain values pass through as ordinary -e env
interface:                    # required; how (or whether) the anvil reaches the tong
  kind: mcp                   # mcp | port | volume | none
  transport: http             # http only in v1
  port: 8080                  # the port the server listens on inside the container
  name: github                # canonical MCP server name the agent sees
# aliases: [gh, git.example]  # optional extra DNS names the tong also answers to
mounts:                       # opt-in magic words only, never raw host paths
  - workspace:ro              # or workspace:/code:ro to bind it somewhere else
# - volume:cache:/var/cache   # a persistent named volume, kept between containers
resources:
  memory: 512m                # string or number
  # gpus: all                 # optional host GPU access (see Resources)
networks:                     # optional extra pre-existing networks to also join
  - some-existing-net
# entrypoint: [...]           # optional argv override of the image ENTRYPOINT
# command: [...]              # optional argv override of the image CMD
# user: host                  # optional: run as you rather than the image's user (see User)
# project: true               # optional: start in a project workspace (see Project mode)
```

Required fields: `lifecycle`, `image`, and `interface` (with a valid `kind`); a [`run` tong](definitions.md#run-tongs) may leave out `interface`. Unknown keys are tolerated for forward compatibility.

`env` may not set any `SWARMFORGE_*` name, as a plain value or a secret reference: the launcher owns that namespace and sets [its values](../reference/environment.md#inside-the-container) on tongs and the anvil.

## Interface kinds

The `interface:` block drives what gets injected into the anvil, how readiness is checked, and what plumbing is wired up:

- **`mcp`** — an HTTP MCP server (the common case). Requires `port` and `name`; `transport` defaults to `http`. Injects per-harness MCP config pointing at `http://<name>:<port>/mcp` on the network the anvil reaches it on (`interface.path` overrides the `/mcp` suffix). TCP readiness probe by default.
- **`port`** — a non-MCP network service. Requires `port`; optional `protocol` is informational. Injects `SWARMFORGE_TONG_<NAME>_HOST` (the canonical alias) and `SWARMFORGE_TONG_<NAME>_PORT` so the anvil composes its own connection string. TCP readiness probe by default.
- **`volume`** — a shared named volume, no network. Requires `volume` and `mountpoint`; readiness must be declared. The schema accepts it, but **the launcher does not wire it up yet** and refuses to start such a tong with a clear message.
- **`none`** — a background side-effect with no anvil-facing surface. Injects nothing. Readiness must be declared.

`<NAME>` is the filename uppercased with hyphens turned into underscores (`github-creds` → `SWARMFORGE_TONG_GITHUB_CREDS_*`).
The MCP server name and the `port` alias are docker network aliases (not container names), so generated config is identical regardless of where the workspace is mounted.

### Extra aliases

A network-facing tong (`mcp` or `port`) may declare additional DNS names it answers to on the networks it is reached on:

```yaml
interface:
  kind: port
  port: 3000
  aliases: [api, console, local.example.test]
```

Use this when something dialing the tong hardcodes a hostname of its own — a vhost another container expects, or the CN on a TLS certificate a client must match. Each entry must be a valid DNS name (letters, digits, hyphens and dots) and is registered as a further `--network-alias`; the canonical alias is unaffected and stays the name injected into the anvil (`SWARMFORGE_TONG_<NAME>_HOST`, the MCP URL). Extra aliases participate in the same collision check as canonical ones — two tongs on the session network may not claim the same name, whether canonical or extra. `volume` and `none` tongs have no listener and reject the field.

## Readiness

```yaml
readiness:
  mode: healthcheck           # tcp | healthcheck | none
  command: ["test", "-S", "/run/agent.sock"]   # for mode: healthcheck (docker exec)
  timeout: 30s                # 30s / 500ms / 2m, or a bare number of seconds (default 30s)
```

`tcp` is the implicit default for `mcp` and `port`. `volume` and `none` have no port to probe, so `mode` is **required** for them; use `mode: none` to deliberately skip the gate.

A `tcp` probe dials the tong's alias from a throwaway container of the anvil image on the network the anvil reaches it on: the session network, or an org `shared` tong's org network. When a tong times out, the error re-runs that probe once and prints its connect error, along with whether the tong is on that network under its alias.

## Mounts

Mounts are opt-in **magic words**, never raw host paths. Only four are recognized, each spelled as shown below with the optional access mode (`ro`/`rw`) last:

- `workspace[:/target][:mode]` — bind-mounts the session workspace, at `/workspace` unless an absolute `target` says otherwise (e.g. `workspace:ro`, `workspace:/code`, `workspace:/code:ro`). A custom target lets an image that expects its sources elsewhere be used unmodified (it does not set the working directory — the process still starts in the image's own `WORKDIR` — except in a [`run` tong](definitions.md#run-tongs)). A target is refused unless it is an absolute path free of whitespace, and refused if it resolves to `/`, overlaps another of the tong's mounts, or overlaps a path the tong's own wiring occupies — the secret-delivery tmpfs at `/run/swarmforge` and the `/bin/sh` its wrapper execs (for a tong with secret references), the docker socket (for a tong that mounts it), or `/run/swarmforge-tmux` (for a tong that mounts the tmux socket). The workspace bind is paired with the same git-dir mounts the anvil gets from `swarmforge/gitguard.py`: read-only guards over the config and hooks the host's git obeys, and — when the workspace is a linked worktree or another checkout whose git dir lives outside it — that git dir at its own absolute path, which is where the checkout's `.git` pointer file says to look (without it, git inside the tong fails with "not a git repository"). The one mount the anvil gets and a tong does not is the restated worktree registration — a tong keeps the host's copy, so `git worktree list` inside one names the checkout by its host path (the [git guard](../git-guard.md) has the rest). When every `workspace` mount is `ro`, the ride-along git-dir mounts are forced read-only too. At the root of a `swarmforge clone` or `init` layout, the bind is that layout's `plan` repository, with its own guard; without one, a tong that mounts `workspace` is not started and the launcher says why. In a project workspace, it is started only in [project mode](definitions.md#project-mode).
- `docker-socket[:mode]` — bind-mounts the host docker socket onto the same path inside the container (so it takes no target). This is full host docker control and is always called out explicitly in the workspace approval prompt. A `session` tong that mounts it gets `SWARMFORGE_WORKSPACE_HOST_PATH` ([environment reference](../reference/environment.md#inside-the-container)), so the containers it starts can mount the workspace.
- `volume:<name>:/target[:mode]` — mounts a docker **named volume** at `target`, for state the tong keeps between containers (a model store, a cache). The name comes first and is at most 64 letters, digits, `.` and `-`, starting with a letter or digit; the target is required and held to the same rules as a `workspace` target, may not overlap the git dir that a `workspace` mount brings along, and a tong mounts each volume only once. Docker creates the volume on first use and seeds a new, empty one with whatever the image has at `target`. Only that first seeding happens: a later image's files at `target` never replace what the volume holds, so point `target` at a data directory, not at files the image ships. The launcher never removes a volume; remove one by hand with `docker volume rm <volume>` (`docker volume ls --filter name=swarmforge-volume-` lists them). A `volume:` mount is private to its tong; it is unrelated to `interface.kind: volume`, which would share a volume with the anvil and is not wired up yet.
- `tmux-socket[:ro]` — binds the directory holding the launcher's tmux socket at `/run/swarmforge-tmux`. Through it the tong reaches every tmux server you run there (the launcher's, and any you started with `-L`) and can run any command on the host as you: as strong a grant as the docker socket, and the approval prompt calls it out the same way. It is always read-only (`tmux-socket:rw` is refused), which only stops the tong replacing the sockets; it limits nothing done through a server. It takes no target, and binding the directory rather than the socket survives a tmux server restart. It is `session`-only (see [Lifecycle](README.md#lifecycle)). The launcher must run in a tmux pane whose socket sits in tmux's own `tmux-<uid>` directory under `$TMUX_TMPDIR` or `/tmp`; a socket at a custom `-S` path is refused, since binding its directory could expose any host directory. That directory must be as tmux leaves it: reached through no symlink, owned by you, mode `0700`, and holding the socket `$TMUX` names, with every directory above it owned by root or you and not writable by group or others unless sticky (as `/tmp` is), so no other user can swap it before docker binds it. Any failure stops the launch before anything starts. The check runs on the launcher's filesystem, so a remote `DOCKER_HOST` is not supported for this mount. The tong gets `TMUX`, `TMUX_PANE`, `SWARMFORGE_SESSION_HANDLE`, `SWARMFORGE_WORKSPACE_HOST_PATH`, `SWARMFORGE_BIN_HOST_PATH` (the host path of `bin/swarmforge`), and, at a clone root, `SWARMFORGE_REPOSITORY_HOST_PATH` (the layout's root) ([environment reference](../reference/environment.md#inside-the-container)), and its process must run as your host uid or as root to connect.

### Volume naming and scope

The docker volume is named `swarmforge-volume-[<hint>-]<digest>_<name>`. The hint is the tong's filename made docker-safe and cut to 32 characters, only for reading. The digest, a 128-bit SHA-256 prefix over the tong's exact filename and its scope, is the identity, so two tongs share a volume only with the same filename and scope. The scope depends on the tong's layer:

- **org** — the org's tongs directory, whatever the lifecycle.
- **workspace** — the checkout's top-level path, with symlinks resolved. A clone or worktree at another path gets its own volume; a later checkout at the same path, even of a different repository, inherits it. Unlike its [approvals](approval.md), a volume is not shared by the worktrees of a repository. Deleting a checkout leaves its volumes behind. A workspace tong that mounts a volume may not be `shared`: its container would be reused by other checkouts, still mounting this one's volume.
- **user** and **repo** — this machine, across every checkout, so anything such a tong copies from one workspace is visible in the others. A repo tong and the same-named user tong it replaces use one volume.

A volume belongs to the tong's name, not to one definition or one session: an edited definition reuses its data, and concurrent sessions of a `session` tong mount it read-write at once. Keep state there that tolerates that, or that the program locks itself.

## Resources

```yaml
resources:
  memory: 8g                  # docker --memory: a string or number
  gpus: all                   # docker --gpus: all, a count, or devices
```

Both are optional and passed to `docker run` as written. `gpus` grants the tong the host's GPUs and accepts exactly these forms:

- `all` — every GPU on the host.
- A positive count, e.g. `2` (at most 2147483647).
- `device=<id>` for one device, or `"device=<id>,<id>,..."` — double quotes included — for several, where an id is an index or a `GPU-`/`MIG-` UUID: a letter or digit, then letters, digits, and `._:-`. Docker reads the `--gpus` value as CSV, so a list needs those literal double quotes inside the value, which in YAML means wrapping it in single quotes: `gpus: '"device=0,1"'`. An unquoted `device=0,1` is refused with that hint.

Docker's other `--gpus` keys are deliberately refused. `driver=`, `capabilities=`, and `options=` can grant more than GPU access — `driver=cdi`, for one, injects any device registered on the host — and `count=` is redundant with a plain count.
GPU access needs a docker host set up for GPU containers — the NVIDIA Container Toolkit on Linux; Docker Desktop's WSL 2 backend provides GPU support itself. Without it `docker run` fails and the launch stops.
A workspace tong's GPU request is called out in its [approval prompt](approval.md).

## User

`user: host`, the only value, runs the tong as you, so what it writes into the workspace is yours rather than the image user's: docker gets the launcher's `--user <uid>:<gid>`, or `--user 0:0` under rootless docker, where container root already maps to you (the uid if `docker info` fails).
A daemon with userns-remap maps no container user to you, so such a launch is refused, as is `user: host` with a `docker-socket` mount, since `--user` drops the docker group the socket needs.
That uid may have no writable home in the image, so set `HOME` to a writable path such as `/tmp`.

## Project mode

`project: true` declares that the tong serves a project workspace, which holds one worktree of each of the project's repos and is no repository itself.
It is `true` or `false`, and left out it is `false`.

In a project workspace, in a session or under `swarmforge run`, a tong that mounts `workspace` without `project: true` is not started, and the launcher names it, so no tong reads the workspace as a single repository.
A tong that declares it mounts the whole workspace, with every repo guarded as the anvil's are, as the [git guard](../git-guard.md) describes for a project workspace.
A `workspace:ro` mount makes all of these read-only.
A tong that does not mount `workspace` still starts, and gets `SWARMFORGE_WORKSPACE_HOST_PATH` for its `docker-socket` or `tmux-socket` mount only with `project: true`, as that path is the whole workspace.
A `run` tong that declares it sees the whole workspace too, so run from `<workspace>/web` it sees `../api`.
A tong that declares it and mounts `workspace` is told the repos in [`SWARMFORGE_WORKSPACE_REPOS`](../reference/environment.md#inside-the-container), such as `[{"name":"api","path":"/workspace/api"},{"name":"web","path":"/workspace/web"}]`, with each path under its first `workspace` mount.
The launcher names them from the org file, so a repository the agent creates in the workspace is never among them; a tong learns its repos from this value rather than by walking the mount.
Outside a project workspace the key changes nothing.

## Example: a GPU model server

A `shared` `port` tong that serves models from the host's GPUs and keeps its multi-GB model store in a volume, so a recreated container does not download it again:

```yaml
# ~/.swarmforge/tongs/models.yaml
lifecycle: shared
image: ghcr.io/example/model-server@sha256:...
interface:
  kind: port
  port: 8000
mounts:
  - volume:store:/var/lib/models
resources:
  gpus: all
```

The anvil gets `SWARMFORGE_TONG_MODELS_HOST=models` and `SWARMFORGE_TONG_MODELS_PORT=8000`, and the store lives in the volume `swarmforge-volume-models-<digest>_store`.

## Run tongs

A `lifecycle: run` tong is a tool you run by hand with [`swarmforge run`](../cli.md#running-a-tong), not a sidecar.
Package installs are the common case: the install scripts they run, a compromised dependency's included, see only the tong's mounts, not your home directory, SSH keys, cloud credentials, or browser profiles.
Swarmforge ships two in its repo layer, [`tongs/npm.yaml`](../../tongs/npm.yaml) and [`tongs/node.yaml`](../../tongs/node.yaml), with entrypoints `npm` and `node`.
Both run the same digest-pinned Alpine `node` image, with the checkout as their only mount (the whole workspace in a project workspace, as they set [`project: true`](definitions.md#project-mode)), no secrets, and [`user: host`](definitions.md#user) with `HOME: /tmp`, so `node_modules` is yours and npm's cache is dropped with the container.
Dependabot doesn't read tong YAML, so it bumps that digest in [`tongs/images/Dockerfile`](../../tongs/images/Dockerfile), and a unit test fails until every shipped tong's `image:` matches a `FROM` line there.
That image has no git, python, make or g++, so git-URL dependencies and node-gyp source builds fail, and its native packages are musl builds, so a `node_modules` it installs is not for running directly on a glibc host or macOS: run the project's scripts through it too, as `swarmforge run npm run build` or `swarmforge run node script.js`.

No anvil reaches a `run` tong, so its definition is narrower:

- `interface` is optional and, if present, must be `kind: none`.
- `readiness` and `interface.aliases` are refused.
- `networks` is optional. Without it the tong is on docker's default bridge, which gives it outbound access; with it the tong joins every network listed, under no alias.
- `workspace`, `volume:`, and `docker-socket` mounts are allowed, and volumes are named and scoped [as above](definitions.md#volume-naming-and-scope). `tmux-socket` is refused: there is no anvil session for the grant to name.

The arguments after the tong's name replace `command:` (or the image CMD when it declares none) and keep the entrypoint, as `docker run IMAGE ARGS` does; with none, `command:` applies. So `swarmforge run npm install` reaches npm because that tong declares `entrypoint: [npm]`; under the `node` image's own entrypoint, `install` is a command of its own and would run instead.

A tong that mounts `workspace` starts in the current directory's place under the first such mount: run from `<workspace>/web`, it starts in `/workspace/web`.
