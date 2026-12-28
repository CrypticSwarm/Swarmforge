# Make targets

`make` is the entry point for everything that builds or runs a container. Every variable named here is defined in [Environment variables](environment.md).

Run the targets from your project directory, against the checkout's `Makefile`:

```bash
make -C /path/to/Swarmforge run_claude WORKSPACE_DIR=$(pwd)
```

`WORKSPACE_DIR` has to be passed under `-C`, because `make` changes directory before reading anything.

## The harness families

Twenty targets, five per harness:

| Harness | Build | Update | Run | Stop | Name |
| --- | --- | --- | --- | --- | --- |
| [Claude Code](../harnesses/claude-code.md) | `build_claude` | `update_claude` | `run_claude` | `stop_claude` | `name_claude` |
| [Codex CLI](../harnesses/codex.md) | `build_codex` | `update_codex` | `run_codex` | `stop_codex` | `name_codex` |
| [Grok Build CLI](../harnesses/grok.md) | `build_grok` | `update_grok` | `run_grok` | `stop_grok` | `name_grok` |
| [OpenCode](../harnesses/opencode.md) | `build_opencode` | `update_opencode` | `run_opencode` | `stop_opencode` | `name_opencode` |

A `harness_rules` macro generates all twenty from the knobs each [`harness.mk`](../development/architecture.md) declares, so the table below uses `<harness>` for the name and `<PREFIX>_` for that fragment's variable prefix (`CLAUDE_`, `OPENCODE_`, …).

| Target | What it does | Accepts |
| --- | --- | --- |
| `build_<harness>` | Builds the `harness-runtime` stage of `anvil/Dockerfile` with `--build-arg AGENT=<harness>` and tags it `$(<PREFIX>_IMG)`. | `DEBIAN_TAG`, `SWARMFORGE_HARNESS_INSTALL_BUST`, `<PREFIX>_IMG`, and for OpenCode `OPENCODE_VERSION` — see [Building images](environment.md#building-images) |
| `update_<harness>` | Re-runs `build_<harness>` from the harness install step onward, leaving the shared stages below it cached. | the same, except `SWARMFORGE_HARNESS_INSTALL_BUST`, which it sets |
| `run_<harness>` | Creates the host directories that harness needs, then hands the `docker run` command line to the [launcher](../tongs/README.md). Replaces a container of the same name, and runs with `--rm`. | [the session variables](environment.md#running-a-session), [that harness's storage knobs](environment.md#per-harness-storage-and-arguments), [the asset roots](environment.md#asset-layers), [the config layer variables](environment.md#config-layers) |
| `stop_<harness>` | `docker rm -f` on that harness's container, silent if there is none. | `<PREFIX>_CTR` |
| `name_<harness>` | Prints that harness's container name for this `WORKSPACE_DIR` and does nothing else, so `make -s` output can be handed straight to `docker`. | `<PREFIX>_CTR` |
| `build_harnesses` | Builds all four images. | as `build_<harness>` |
| `clean` | Stops every harness container for this `WORKSPACE_DIR`, then removes `swarmforge-shared-net`, every `swarmforge-shared-net-<scope>`, and any leftover `swarmforge-session-*` network. Best-effort: docker keeps a network a running tong or anvil is still attached to, so stop a `shared` tong first to have its network removed. `$(NETWORK)` is never removed. | `<PREFIX>_CTR` |

## Container names

A session's container is named `<harness>-<repository>-<worktree>-<digest>` — `claude-Swarmforge-master-3f9a1c72` — where the digest is the first eight hex digits of the SHA-256 of `WORKSPACE_DIR` resolved to an absolute path with its symlinks followed. The basename alone would not identify a session: the [worktree layout](../cli.md) puts each branch in a sibling directory, so `repo1/master` and `repo2/master` share one, and `run_<harness>` removes a container of the name it is about to use before it starts. The same `WORKSPACE_DIR` always reproduces the name — and so do two spellings of one directory.

The repository is named ahead of the worktree because that is the order they are read in: `master` alone does not say which of several checkouts a session belongs to. It is prefixed only when `WORKSPACE_DIR`'s parent is the directory holding the repository, which covers a worktree beside its bare root and a subdirectory of a checkout, but not a repository root itself — whose parent is wherever the user keeps their code and says nothing about the session.

Everything the launcher derives afterwards carries that name, and the launch id: eight hex digits the launcher picks fresh for each launch, so two launches of one directory never share a network or a tong. The per-session docker network is `swarmforge-session-<container>-<launch>`, and each `session` [tong](../tongs/README.md)'s container is `<container>-<launch>-<tong>`. That last one docker registers as a DNS label, which may not exceed 63 characters, so the repository is cut to 12 characters and the worktree to 11. That holds the container name to 42 and leaves 21 for `-<launch>-<tong>`, so a name of any length fits and a tong named in 11 characters or fewer does too. The digest is what identifies the directory; the cuts cost only readability.

The anvil, its `session` tongs and its network are labelled `swarmforge.session.handle=<container>` and `swarmforge.session.launch=<launch>`. `docker ps -a --filter label=swarmforge.session.handle=<container>` lists a directory's session containers, and `docker network ls --filter` takes the same labels.

Once a launch's anvil is created, docker's name uniqueness proves no other anvil of that directory exists, so the launcher sweeps what other launches of it left: it removes their `session` tongs, disconnects whatever is still attached to their networks, `shared` tongs included, and removes those networks. A launch of that directory that started alongside it and is still coming up loses them too; only one of the two can create its anvil, though racing launches can disturb each other while both are starting. The sweep is best-effort and never fails the launch: a docker query that fails is reported in one line and skips what it would have found, and removals are attempted without checking that they took, so whatever survives waits for a later launch. A signal during the sweep ends the launch as it would at any other point, leaving the rest for the next launch. It never touches another directory's leftovers.

Each launch runs its anvil on a docker bridge network of its own. Docker's default address pools allow roughly 30 bridge networks, so many concurrent launches, or networks left behind by killed ones (the next launch in that directory sweeps them, and `make clean` removes them all), can exhaust them; raise the limit with `default-address-pools` in the docker daemon config.

Rather than reconstructing it, ask for it with the same `WORKSPACE_DIR` the session was started with:

```bash
docker exec -it "$(make -s -C /path/to/Swarmforge name_claude WORKSPACE_DIR=$(pwd))" bash
```

Set `<PREFIX>_CTR` to name the container yourself; `run_<harness>`, `stop_<harness>`, and `name_<harness>` all read it, so the three stay in agreement.

## Other targets

| Target | What it does |
| --- | --- |
| `help` | Lists the run, build, and stop targets of every registered harness and the other main targets. It is the default goal, so a bare `make` runs it. |
| `gpu_stat` | `nvidia-smi`. |
| `doctor` | Read-only readiness report; accepts `DOCTOR_ARGS`, such as `--harness codex --json`. |
| `setup` | Interactive setup wizard; accepts `SETUP_ARGS`, such as `--harness claude`. |
| `doctor-config_<harness>` | Prints resolved setup paths and image tag as JSON, without creating directories, networks, or containers. |

## Tests and lint

What each one runs is in [Testing](../development/testing.md).

| Target | Accepts |
| --- | --- |
| `test` | `PYTHON` |
| `lint` | `RUFF` |
| `test-skills` | `MODEL` (required), `EVAL_MODEL`, `TEST_SKILL`, `TEST_ENABLE_JUDGE`, `TEST_TIMEOUT_S`, `TEST_DATA_DIR`, `OPENCODE_IMG`, `WORKSPACE_DIR`, `NETWORK` |
