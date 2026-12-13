# Testing

The full variable list for each target is in [Environment variables](../reference/environment.md#tests-and-tooling).

## Unit Tests

The launcher, the tongs layer, and the container-side translators are covered by stdlib `unittest` tests in `tests/test_*.py`. A test module is named for the source module it covers — `tests/test_tongs_<module>.py` for `swarmforge/tongs/<module>.py`, `tests/test_anvil_<module>.py` for `swarmforge/anvil/<module>.py` — so the file that covers a change is the one named after it. Two modules have no namesake file because they have nothing to assert on their own: `swarmforge/anvil/readiness.py` is exercised through `run_with_tongs`, and `swarmforge/anvil/errors.py` holds the launcher's shared exception classes. Fixtures that more than one test module needs live in `tests/tongs_fixtures.py`, `tests/anvil_fixtures.py`, `tests/harness_fixtures.py` and `tests/git_fixtures.py`, which the discovery glob skips.

Four files assert on the shape of the repo rather than on any one module. `tests/test_image_layout.py` holds the Dockerfile and the entrypoint to the same import root, `tests/test_package_layering.py` keeps the package's imports acyclic and keeps loading a module from a file path out of everything but the `bin/` shims, `tests/test_harness_conformance.py` holds every registered harness to the contract described under [Harness lifecycle](architecture.md), and `tests/test_docs_links.py` keeps every relative link in this tree and in the root `README.md` resolving, and every page reachable from [the index](../README.md). All four fail the way a build should — before anything reaches a container.

- Run them: `make test`

The target is `python3 -m unittest discover -s tests -p 'test_*.py'` with the repo root on `PYTHONPATH`, and CI runs the same discovery. Nothing names test modules by hand, so a new `tests/test_*.py` file runs the moment it lands. It needs only a host python — no Docker, no network, no model.

## Lint

- Run it: `make lint`

`ruff check` over every Python file in the repo, configured in `pyproject.toml` — including the extensionless commands in `bin/`, which ruff would otherwise skip. The rule set is ruff's default — the pycodestyle checks that catch mistakes plus all of pyflakes — and stops there on purpose: line length, import order, and whitespace are left to the author, so turning the linter on does not reflow files a change never touched. Only `ruff check` is ever run; `ruff format` is not part of this repo. Install ruff with `pipx install ruff` (CI pins the version), or point the target at another copy with `make lint RUFF=<path>`.

Ruff is a contributor tool, not a dependency: the harness image installs no third-party Python, and every module under `swarmforge/` stays stdlib-only.

## CI

`.github/workflows/tests.yml` runs the unit tests, the lint, and the docker-broker's tests on every pull request. Its token is read-only. Every action it uses is pinned to a full commit SHA with the release tag in a trailing comment (`uses: actions/checkout@<sha> # v7.0.1`), so a moved or hijacked tag cannot change what CI runs. Write a new `uses:` line the same way. Dependabot (`.github/dependabot.yml`) bumps those pins, the broker's npm dependencies, and the shipped tongs' node image weekly, and only proposes a release once it is 14 days old. Each directory gets one PR for its minor and patch bumps, and a major bump gets its own PR. Node's major version is the exception: Dependabot ignores it, and a person moves it everywhere at once, in the anvil's `NODE_MAJOR`, the broker's `NODE_TAG`, `@types/node` and image allowlist, the CI `node-version`, and `tongs/images/Dockerfile`. Security updates are switched on in the repository settings. They skip the cooldown and arrive as one `security-fixes` PR per directory.

## Skill Tests

A lightweight skill test harness runs scenario prompts against a chosen model and verifies expected behavior. It drives a real model inside the OpenCode image, which is why it is a separate target from the unit suite.

- Run them: `make test-skills MODEL=<provider/model>`

Tests live in `skills/<skill-name>/tests/*.json`; the runner is `scripts/skill_eval.py`, with its own OpenCode config in `scripts/skill_eval_opencode.json`.
Assertions can be:

- Output patterns: `expect.must_match` and `expect.must_not_match` (regex against formatted output)
- Tool calls: `expect.must_tool` and `expect.must_not_tool` (extracted from `opencode run --format json` events)
