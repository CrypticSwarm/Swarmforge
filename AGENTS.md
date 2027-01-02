# AGENTS.md

## Scope
- These instructions apply to the entire repository until a nested `AGENTS.md` overrides them.
- Follow this file whenever you add or modify source, scripts, Docker assets, or skills anywhere in the repo.

## Repo Overview
- `Makefile` orchestrates the local containers (`build_opencode`, `run_opencode`, etc.) and is the preferred entry point for automation.
- `install.sh` appends an `oc` helper alias that runs `<repo>/bin/swarmforge launch opencode`, which calls `make -f <repo>/Makefile run_opencode WORKSPACE_DIR=$(pwd)` with the directory's org settings, then a line loading `swarmforge completion` for a bash or zsh rc file; keep it POSIX-compliant because it is sourced in user shells.
- `anvil/` holds the container-side assets shared by every harness image: the Dockerfile and the container entrypoint. Per-harness image assets — each harness's binary install script, and Claude's status line (`statusline.sh`) with the image config layer that turns it on (`claude-settings.json`) — live in `swarmforge/harness/<name>/` and ride into the image with the package. The images build from the repo root (`-f anvil/Dockerfile`) so `swarmforge/` can be copied in; `.dockerignore` keeps everything else out of the context.
- `swarmforge/` is the Python for both sides of the container boundary: the host launcher (`anvil`, `tongs`, `gitguard`, `privatefile`, `mountpath`, `names`, `timezone`, `cli`, `command`, `worktrees`, `workspace`, `tmux`, `orgs`), and the container lifecycle drivers the entrypoint runs with `python3 -m` (`swarmforge.harness.init` as root, then `swarmforge.harness.execute` as the anvil user), where the config merging, the agent translation, and the asset install happen. It is stdlib-only: the image installs no third-party Python and the launcher runs on the host's `python3`.
- `bin/` holds the launcher entry points (`run-anvil`, `tongs`, `git-guard`, `workspace`, `project-name`, `host-timezone`, `swarmforge`). Each is a shim that puts the checkout on `sys.path` and calls its module's `main()` — the only files that resolve a path, so nothing under `swarmforge/` needs to know where it sits on disk.
- Harness-neutral assets live at the top level in `skills/`, `commands/`, and `agents/`. The checkout ships no repo config layer for any harness.
- `docs/` holds the prose, one file per subject, indexed by `docs/README.md`; embedded images live in `docs/images/`; `README.md` keeps the pitch, the install and run steps, and a map of that tree. Every page is reachable from the index and every relative link resolves, which `tests/test_docs_links.py` holds to.

## Coding Conventions
- A comment is at most one short line, in every language here. Delete what restates the code, narrates history, or labels an obvious block — history belongs in the commit message. Where a comment explains *what* something is, give it a name instead: a named local, a private helper, a named constant. Write more than one line only for a constraint the code cannot carry — an ordering requirement, an external-system quirk, a security property — and make it obvious why that comment earned the space. Docstrings hold the module and function contracts and are not bound by this.
- Default to Bash or POSIX shell for scripts and include `set -euo pipefail` (or equivalent) when modifying shell entrypoints.
- Prefer `make` variables and targets over ad-hoc scripts so contributors can compose workflows via the existing Makefile.
- Keep Dockerfiles Debian-based (see `DEBIAN_TAG`) and avoid pinning GPU driver versions inside the image; rely on host NVIDIA tooling instead.
- When editing skills under `skills/`, ensure YAML frontmatter only contains `name` and `description`, and keep the detailed guidance in the corresponding `SKILL.md` body.
- Per-harness behavior is declared in `swarmforge/harness/<name>/` — a `HarnessSpec` with its hook functions, plus `harness.mk` and `install.sh` — and registered in `swarmforge/harness/__init__.py`. Core code never branches on a harness name: extend a spec or add a hook instead, and `tests/test_harness_conformance.py` holds every registered harness to that generically.
- `swarmforge/` is layered rather than a bag of modules: `yamlite` and `atomicfile` are leaves both sides of the container boundary import, `names`, `command`, `timezone`, `privatefile`, `mountpath` and `gitenv` are others with nothing below them, the `tongs` modules build on each other in one direction, `orgs` sits on `yamlite`, `atomicfile`, `worktrees` and `harness`, `workspace` sits on `orgs`, `gitguard` and `worktrees` and below `anvil` and `cli`, and the `anvil` modules sit on top of `tongs` and `orgs`. The unit suite fails on an import cycle, and on any file outside `bin/` that loads python from a file path instead of importing it by name.
- Subagent definitions under `agents/` use the unified agent format documented in `docs/authoring/agents.md`; container startup rewrites them per harness (`swarmforge/agents/translate.py`, dispatching through the emitter each harness's spec declares), so never hand-write harness-specific dialects there.

## Build, Test, and Run
- Build the OpenCode image with `make build_opencode` after changing anything under `anvil/` or `swarmforge/`; `make build_harnesses` builds every harness image instead of one at a time.
- Launch a development session via `make run_opencode DATA_DIR=<path?>` (defaults are fine for local work); `DATA_DIR` is every `run_<harness>`'s data dir. The target automatically mounts project files and skills.
- Run the Python unit tests with `make test`. They are stdlib `unittest` collected by discovery over `tests/test_*.py`, so add a test file and it runs — never wire one up by name. A test module is named for the source module it covers: `tests/test_tongs_<module>.py`, `tests/test_anvil_<module>.py`; suites that span the repo rather than one module (`tests/test_harness_conformance.py`, `tests/test_image_layout.py`, `tests/test_package_layering.py`, `tests/test_docs_links.py`) are named for what they hold together. Fixtures more than one of them needs live in `tests/tongs_fixtures.py` / `tests/anvil_fixtures.py` / `tests/harness_fixtures.py` / `tests/git_fixtures.py` / `tests/org_fixtures.py` / `tests/tmux_fixtures.py`, which the glob deliberately skips.
- Lint the Python with `make lint` (`ruff check`, configured in `pyproject.toml`). It is a linter only — never run `ruff format`, which would reflow files the change did not touch. Ruff is the one tool outside the stdlib this repo asks for, and it is a contributor tool: no image installs it and nothing under `swarmforge/` imports it.
- Running `make` from inside an anvil inherits `SWARMFORGE_CONFIG_DEST` and `SWARMFORGE_CONFIG_RESET`, which shadow the Makefile's `?=` defaults (see [Config layers](docs/reference/environment.md#config-layers)); strip them with `env -u SWARMFORGE_CONFIG_DEST -u SWARMFORGE_CONFIG_RESET make <target>`.
- Run the skill eval harness via `make test-skills MODEL=<provider/model>`. It drives a real model in the OpenCode image, so it is a separate target from the unit suite.
- Filter skill evals with `TEST_SKILL=<skill-name>` and adjust timeouts with `TEST_TIMEOUT_S=<seconds>`.
- Use `gpu_stat` (wraps `nvidia-smi`) to confirm GPU availability before starting a tong that requests GPUs.

## Additional Notes
- Keep secrets, API keys, and downloaded models out of version control; anything mounted into containers should be reproducible from repo contents.
- If you add new tooling, document the invocation on the page under `docs/` that owns it so contributors understand how it integrates with `make`.
- Prefer small, surgical edits—do not reformat or restructure unrelated files when touching scripts or skills.
- Inside a container the workspace's `.git/config` and `.git/hooks` are mounted read-only, because both run commands on the host later. Committing, branching, fetching, stashing, and `git worktree add` work. Anything that writes config reports `error: could not write config file <path>: Device or resource busy`:
  - `git config --local`, `git remote add`, `git submodule update --init`, and `git sparse-checkout` fail outright.
  - `git push -u` and `git switch <remote-branch>` **exit 0 and still print "set up to track"**, but no tracking is recorded — check `git config --get branch.<name>.remote` rather than trusting the message. Use `git push origin HEAD:<branch>` and `git switch -c <name> --no-track origin/<branch>`.
  - Hook installers (`pre-commit install`, husky, lefthook) fail: `.git/hooks` is read-only.
  - Configure the repo on the host when you need any of this to stick.
