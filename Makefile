SHELL := /bin/bash

# Fails on a variable in $(1) whose origin is in $(3) (|-separated; default: command line).
refuse_removed = $(foreach removed,$(1),$(if $(findstring |$(origin $(removed))|,|$(or $(3),command line)|),$(error $(removed) was removed: $(2))))
# Every origin a user's own setting can have.
USER_ORIGINS := environment|environment override|command line
# Refuses a fragment's $(1)_DATA_DIR and $(1)_HOME_DIR, which DATA_DIR replaced.
refuse_removed_dirs = $(call refuse_removed,$(1)_DATA_DIR $(1)_HOME_DIR,set DATA_DIR instead; the home dir is DATA_DIR/home,$(USER_ORIGINS))
$(call refuse_removed,OPENCODE_CONFIG_DIR,set SWARMFORGE_REPO_CONFIG_DIR or use the user or org config layer)

# An extra pre-existing network the anvil also joins; the launcher gives it one of its own.
NETWORK      ?=
# Non-empty refuses an unapproved workspace tong instead of asking.
NO_PROMPT    ?=
# Non-empty mounts the clone layout's or project's plan repository at PLAN_MOUNT.
MOUNT_PLAN   ?=
# A file the harness takes as its opening prompt; only the path reaches a command line.
OPENING_MESSAGE_FILE ?=

SWARMFORGE_REPO_SLUG ?=
SWARMFORGE_REMOTE_NAME ?= origin
GITCONFIG_FILE ?= $(HOME)/.gitconfig
ENV_FILE ?= $(WORKSPACE_DIR)/.swarmforge/env
# Non-empty for the default above, read only where bin/workspace prints a tong layer.
ENV_FILE_DEFAULTED = $(filter file,$(origin ENV_FILE))

# Change the value to bust the install layer of the image being built.
SWARMFORGE_HARNESS_INSTALL_BUST ?= 0

# Harness $(1)'s data dir: DATA_DIR, unless unset or empty.
harness_data_dir = $(or $(DATA_DIR),$(HOME)/.local/share/$(1))

MODEL        ?=
EVAL_MODEL   ?= $(MODEL)
TEST_SKILL   ?=
TEST_DATA_DIR ?= $(call harness_data_dir,opencode)
TEST_ENABLE_JUDGE ?=
TEST_TIMEOUT_S ?= 600
DEBIAN_TAG   ?= trixie-slim
# Recursive, so the host is only asked when a recipe uses it.
TIMEZONE     ?= $(shell $(PYTHON) "$(SWARMFORGE_DIR)/bin/host-timezone")

# Passed into the container so what it writes stays owned by the invoking user.
UID          := $(shell id -u)
GID          := $(shell id -g)

# The host's python: the launcher and the unit suite run outside any image.
PYTHON ?= python3

SWARMFORGE_DIR := $(patsubst %/,%,$(dir $(abspath $(lastword $(MAKEFILE_LIST)))))
# Command line only: WORKSPACE_DIR, else PROJECT_DIR, else the current directory.
WORKSPACE_DIR := $(if $(filter command line,$(origin PROJECT_DIR)),$(PROJECT_DIR),$(CURDIR))
# Single-quoted: a `$` or a backtick in the path is shell syntax on a $(shell)
# command line, and not every make propagates an export there instead.
WORKSPACE_DIR_SQ := $(subst ','\'',$(WORKSPACE_DIR))
WORKSPACE_NAME := $(shell $(PYTHON) "$(SWARMFORGE_DIR)/bin/project-name" '$(WORKSPACE_DIR_SQ)')
ifeq ($(strip $(WORKSPACE_NAME)),)
$(error Could not name a container for $(WORKSPACE_DIR); see the error above from $(SWARMFORGE_DIR)/bin/project-name)
endif
# Not for overriding -- the entrypoint and docs name it; a variable only so the git-dir guard tracks it.
WORKSPACE_MOUNT := /workspace
# Not for overriding -- the docs name it; a variable only so the git-dir guard tracks it.
PLAN_MOUNT := /plan
# The entrypoint hardcodes this same path, so no overrides.
ANVIL_HOME := /home/anvil
SHARED_SKILLS_DIR ?= $(SWARMFORGE_DIR)/skills
SHARED_COMMAND_DIR ?= $(SWARMFORGE_DIR)/commands
SWARMFORGE_ORG_CONFIG_ROOT ?=
# Harness-neutral asset layers; unified agents live under <layer>/agents.
SWARMFORGE_USER_ASSETS_DIR ?= $(HOME)/.swarmforge
SWARMFORGE_ORG_ASSETS_DIR ?= $(if $(strip $(SWARMFORGE_ORG_CONFIG_ROOT)),$(SWARMFORGE_ORG_CONFIG_ROOT)/.swarmforge,)
# The repo layers name their one subdirectory so the rest of the checkout is never exposed.
SWARMFORGE_REPO_AGENTS_DIR ?= $(SWARMFORGE_DIR)/agents
SWARMFORGE_REPO_TONGS_DIR ?= $(SWARMFORGE_DIR)/tongs

# The portable .agents/{skills,commands} overlay, distinct from the .swarmforge asset layers above.
SWARMFORGE_USER_DOTAGENTS_DIR ?= $(HOME)/.agents
SWARMFORGE_ORG_DOTAGENTS_DIR ?= $(if $(strip $(SWARMFORGE_ORG_CONFIG_ROOT)),$(SWARMFORGE_ORG_CONFIG_ROOT)/.agents,)

# The one tool outside the stdlib this repo asks for, and only for `make lint`.
RUFF ?= ruff

SWARMFORGE_LAYER_MOUNTS = \
	-v "$(SWARMFORGE_USER_CONFIG_DIR)":/tmp/swarmforge-config/user:ro \
	$(if $(and $(strip $(SWARMFORGE_ORG_CONFIG_DIR)),$(wildcard $(SWARMFORGE_ORG_CONFIG_DIR))),-v "$(SWARMFORGE_ORG_CONFIG_DIR)":/tmp/swarmforge-config/org:ro,) \
	$(if $(and $(strip $(SWARMFORGE_REPO_CONFIG_DIR)),$(wildcard $(SWARMFORGE_REPO_CONFIG_DIR))),-v "$(SWARMFORGE_REPO_CONFIG_DIR)":/tmp/swarmforge-config/repo:ro,) \
	$(if $(and $(strip $(SWARMFORGE_USER_ASSETS_DIR)),$(wildcard $(SWARMFORGE_USER_ASSETS_DIR))),-v "$(SWARMFORGE_USER_ASSETS_DIR)":/tmp/swarmforge-assets/user:ro,) \
	$(if $(and $(strip $(SWARMFORGE_ORG_ASSETS_DIR)),$(wildcard $(SWARMFORGE_ORG_ASSETS_DIR))),-v "$(SWARMFORGE_ORG_ASSETS_DIR)":/tmp/swarmforge-assets/org:ro,) \
	$(if $(and $(strip $(SWARMFORGE_REPO_AGENTS_DIR)),$(wildcard $(SWARMFORGE_REPO_AGENTS_DIR))),-v "$(SWARMFORGE_REPO_AGENTS_DIR)":/tmp/swarmforge-assets/repo/agents:ro,) \
	$(if $(and $(strip $(SWARMFORGE_USER_DOTAGENTS_DIR)),$(wildcard $(SWARMFORGE_USER_DOTAGENTS_DIR))),-v "$(SWARMFORGE_USER_DOTAGENTS_DIR)":/tmp/swarmforge-dotagents/user:ro,) \
	$(if $(and $(strip $(SWARMFORGE_ORG_DOTAGENTS_DIR)),$(wildcard $(SWARMFORGE_ORG_DOTAGENTS_DIR))),-v "$(SWARMFORGE_ORG_DOTAGENTS_DIR)":/tmp/swarmforge-dotagents/org:ro,) \
	-v "$(SHARED_SKILLS_DIR)":$(ANVIL_HOME)/.swarmforge/skills:ro \
	-v "$(SHARED_COMMAND_DIR)":$(ANVIL_HOME)/.swarmforge/command:ro

SWARMFORGE_LAYER_ENV = \
	-e SWARMFORGE_CONFIG_USER_DIR=/tmp/swarmforge-config/user \
	-e SWARMFORGE_CONFIG_ORG_DIR=/tmp/swarmforge-config/org \
	-e SWARMFORGE_CONFIG_REPO_DIR=/tmp/swarmforge-config/repo \
	-e SWARMFORGE_ASSETS_USER_DIR=/tmp/swarmforge-assets/user \
	-e SWARMFORGE_ASSETS_ORG_DIR=/tmp/swarmforge-assets/org \
	-e SWARMFORGE_ASSETS_REPO_DIR=/tmp/swarmforge-assets/repo \
	-e SWARMFORGE_DOTAGENTS_USER_DIR=/tmp/swarmforge-dotagents/user \
	-e SWARMFORGE_DOTAGENTS_ORG_DIR=/tmp/swarmforge-dotagents/org \
	-e SWARMFORGE_CONFIG_DEST=$(SWARMFORGE_CONFIG_DEST) \
	-e SWARMFORGE_CONFIG_RESET=$(SWARMFORGE_CONFIG_RESET) \
	-e SWARMFORGE_SKILLS_DIR=$(ANVIL_HOME)/.swarmforge/skills \
	-e SWARMFORGE_COMMAND_DIR=$(ANVIL_HOME)/.swarmforge/command

# Read on the host, never mounted into the anvil; the workspace layer is appended at run time.
TONGS_LAYER_ARGS = \
	$(if $(and $(strip $(SWARMFORGE_USER_ASSETS_DIR)),$(wildcard $(SWARMFORGE_USER_ASSETS_DIR)/tongs)),--user-tongs "$(SWARMFORGE_USER_ASSETS_DIR)/tongs",) \
	$(if $(and $(strip $(SWARMFORGE_ORG_ASSETS_DIR)),$(wildcard $(SWARMFORGE_ORG_ASSETS_DIR)/tongs)),--org-tongs "$(SWARMFORGE_ORG_ASSETS_DIR)/tongs",) \
	$(if $(and $(strip $(SWARMFORGE_REPO_TONGS_DIR)),$(wildcard $(SWARMFORGE_REPO_TONGS_DIR))),--repo-tongs "$(SWARMFORGE_REPO_TONGS_DIR)",)

.PHONY: help build_harnesses gpu_stat clean test test-skills lint doctor setup

# bin/workspace prints KEY=VALUE lines; bin/git-guard the view's mode, then one docker -v per line; their docstrings have the why.
define run_agent_container
	@docker rm -f "$(1)" >/dev/null 2>&1 || true
	@set -euo pipefail; \
	workspace_output="$$($(PYTHON) "$(SWARMFORGE_DIR)/bin/workspace" "$(WORKSPACE_DIR)")"; \
	project_slug=; \
	workspace_tongs_flag=(); \
	workspace_guard_flags=(); \
	while IFS= read -r workspace_line; do \
		case "$$workspace_line" in \
			root=*) workspace_root="$${workspace_line#root=}" ;; \
			project=*) workspace_guard_flags+=(--project "$${workspace_line#project=}") ;; \
			slug=*) project_slug="$${workspace_line#slug=}" ;; \
			tongs=*) workspace_tongs_flag=(--workspace-tongs "$${workspace_line#tongs=}") ;; \
			repo=*) workspace_guard_flags+=(--repo "$${workspace_line#repo=}") ;; \
		esac; \
	done <<< "$$workspace_output"; \
	if [ -f "$(GITCONFIG_FILE)" ]; then \
		gitconfig_mount=(-v "$(GITCONFIG_FILE)":$(ANVIL_HOME)/.gitconfig:ro); \
	else \
		gitconfig_mount=(); \
	fi; \
	if [ -f "$(ENV_FILE)" ] && { [ -z "$(ENV_FILE_DEFAULTED)" ] || [ -n "$${workspace_tongs_flag[*]:-}" ]; }; then \
		env_file_flag=(--env-file "$(ENV_FILE)"); \
	else \
		env_file_flag=(); \
	fi; \
	if [ "$(6)" = "repo-slug" ]; then \
		repo_slug="$(SWARMFORGE_REPO_SLUG)"; \
		if [ -z "$$repo_slug" ]; then \
			repo_slug="$$project_slug"; \
		fi; \
		if [ -z "$$repo_slug" ]; then \
			remote_url="$$(git -C "$$workspace_root" remote get-url "$(SWARMFORGE_REMOTE_NAME)" 2>/dev/null || true)"; \
			if [ -n "$$remote_url" ]; then \
				remote_slug="$$remote_url"; \
				remote_slug="$${remote_slug%.git}"; \
				case "$$remote_slug" in \
					*://*) remote_slug="$${remote_slug#*://}" ;; \
				esac; \
				remote_slug="$${remote_slug#*@}"; \
				remote_slug="$${remote_slug/:/\/}"; \
				remote_slug="$${remote_slug#/}"; \
				case "$$remote_slug" in \
					github.com/*/*) repo_slug="$${remote_slug#github.com/}" ;; \
					*/*) repo_slug="$${remote_slug#*/}" ;; \
				esac; \
			fi; \
		fi; \
		if [ -z "$$repo_slug" ]; then \
			repo_slug="$$(basename "$$workspace_root")"; \
		fi; \
		repo_slug="$$(printf '%s' "$$repo_slug" | tr '\\\\' '/' | tr -cs '[:alnum:]._/-' '-')"; \
		while [ "$${repo_slug#/}" != "$$repo_slug" ]; do repo_slug="$${repo_slug#/}"; done; \
		while [ "$${repo_slug%/}" != "$$repo_slug" ]; do repo_slug="$${repo_slug%/}"; done; \
		if [ -z "$$repo_slug" ]; then \
			repo_slug="$$(basename "$$workspace_root")"; \
		fi; \
		repo_mount_path="/repos/$$repo_slug"; \
		workdir_flag=(-w "$$repo_mount_path"); \
	elif [ -z "$(6)" ]; then \
		workdir_flag=(); \
	else \
		printf '%s\n' "Unsupported workdir mode: $(6)" >&2; \
		exit 2; \
	fi; \
	git_guard_flags=(--view-mode --workspace "$$workspace_root" --target "$(WORKSPACE_MOUNT)"); \
	if [ -n "$${repo_mount_path:-}" ]; then git_guard_flags+=(--target "$$repo_mount_path"); fi; \
	git_guard_flags+=(--worktree-at "$${repo_mount_path:-$(WORKSPACE_MOUNT)}"); \
	git_guard_flags+=($${workspace_guard_flags[@]+"$${workspace_guard_flags[@]}"}); \
	$(if $(strip $(MOUNT_PLAN)),git_guard_flags+=(--plan-at "$(PLAN_MOUNT)");) \
	git_dir_mounts=(); \
	git_guard_output="$$($(PYTHON) "$(SWARMFORGE_DIR)/bin/git-guard" "$${git_guard_flags[@]}")"; \
	{ \
		IFS= read -r view_mode; \
		while IFS= read -r git_guard_spec; do \
			git_dir_mounts+=(-v "$$git_guard_spec"); \
		done; \
	} <<< "$$git_guard_output"; \
	case "$$view_mode" in \
		rw) view_suffix= ;; \
		ro) view_suffix=:ro ;; \
		*) printf '%s\n' "bin/git-guard reported view mode '$$view_mode', not ro or rw" >&2; exit 1 ;; \
	esac; \
	if [ -n "$${repo_mount_path:-}" ]; then \
		workspace_path_mount=(-v "$$workspace_root":"$$repo_mount_path$$view_suffix"); \
	else \
		workspace_path_mount=(); \
	fi; \
	set -x; \
	$(PYTHON) "$(SWARMFORGE_DIR)/bin/run-anvil" \
	  $(TONGS_LAYER_ARGS) \
	  $${workspace_tongs_flag[@]+"$${workspace_tongs_flag[@]}"} \
	  --workspace "$$workspace_root" \
	  --approvals "$(SWARMFORGE_USER_ASSETS_DIR)/approvals.json" \
	  --providers "$(SWARMFORGE_USER_ASSETS_DIR)/secret-providers.yaml" \
	  --harness "$(7)" \
	  --anvil-image "$(4)" \
	  $(if $(strip $(NO_PROMPT)),--no-prompt) \
	  $(if $(strip $(OPENING_MESSAGE_FILE)),--opening-message "$(OPENING_MESSAGE_FILE)") \
	  -- \
	  docker run -it --rm --name "$(1)" \
	  $(if $(strip $(NETWORK)),--network "$(NETWORK)") \
	  -e SWARMFORGE_UID="$(UID)" \
	  -e SWARMFORGE_GID="$(GID)" \
	  -e TZ="$(TIMEZONE)" \
	  -e TERM -e COLORTERM \
	  $(2) \
	  -v "$$workspace_root":"$(WORKSPACE_MOUNT)$$view_suffix" \
	  $${workspace_path_mount[@]+"$${workspace_path_mount[@]}"} \
	  $(3) \
	  $${git_dir_mounts[@]+"$${git_dir_mounts[@]}"} \
	  $${gitconfig_mount[@]+"$${gitconfig_mount[@]}"} \
	  $${env_file_flag[@]+"$${env_file_flag[@]}"} \
	  $${workdir_flag[@]+"$${workdir_flag[@]}"} \
	  $(4) $(5); \
	set +x
endef

# Generates one harness's build/update/run/stop/name targets. $(1) is the harness
# name (target names, --build-arg AGENT); $(2) is its harness.mk variable
# prefix (CLAUDE, OPENCODE, ...). Fragment knobs are referenced by name and
# expand when a recipe runs, so overrides behave as on a rule written out in
# full. $(2)_MKDIRS is the one knob spliced verbatim at eval time, so its
# entries must carry $$-escaped references.
define harness_rules
.PHONY: build_$(1) update_$(1) run_$(1) stop_$(1) name_$(1) doctor-config_$(1)

build_$(1):
	docker build --target harness-runtime --build-arg AGENT=$(1)$(if $($(2)_EXTRA_BUILD_ARGS), $$($(2)_EXTRA_BUILD_ARGS)) --build-arg DEBIAN_TAG=$$(DEBIAN_TAG) --build-arg SWARMFORGE_HARNESS_INSTALL_BUST=$$(SWARMFORGE_HARNESS_INSTALL_BUST) -f "$$(SWARMFORGE_DIR)/anvil/Dockerfile" -t $$($(2)_IMG) "$$(SWARMFORGE_DIR)"

# Rebuild only from the harness install step onward.
update_$(1):
	$$(MAKE) build_$(1) SWARMFORGE_HARNESS_INSTALL_BUST=$$(shell date +%s)

# override, so an empty DATA_DIR from the command line falls back too.
run_$(1) doctor-config_$(1): override DATA_DIR := $$(call harness_data_dir,$(1))
run_$(1) doctor-config_$(1): SWARMFORGE_USER_CONFIG_DIR ?= $$($(2)_USER_CONFIG_DIR)
run_$(1) doctor-config_$(1): SWARMFORGE_ORG_CONFIG_DIR ?= $$($(2)_ORG_CONFIG_DIR)
run_$(1) doctor-config_$(1): SWARMFORGE_REPO_CONFIG_DIR ?= $$($(2)_REPO_CONFIG_DIR)
run_$(1) doctor-config_$(1): SWARMFORGE_CONFIG_DEST ?= $$($(2)_CONFIG_DEST)
run_$(1) doctor-config_$(1): SWARMFORGE_CONFIG_RESET ?= $$($(2)_CONFIG_RESET)

# Export resolved values without passing paths through shell syntax.
doctor-config_$(1): export SWARMFORGE_DOCTOR_IMAGE = $$($(2)_IMG)
doctor-config_$(1): export SWARMFORGE_DOCTOR_DATA_DIR = $$(DATA_DIR)
doctor-config_$(1): export SWARMFORGE_DOCTOR_HOME_DIR = $$($(2)_HOME_PATH)
doctor-config_$(1): export SWARMFORGE_DOCTOR_USER_CONFIG = $$(SWARMFORGE_USER_CONFIG_DIR)
doctor-config_$(1): export SWARMFORGE_DOCTOR_ORG_CONFIG = $$(SWARMFORGE_ORG_CONFIG_DIR)
doctor-config_$(1): export SWARMFORGE_DOCTOR_REPO_CONFIG = $$(SWARMFORGE_REPO_CONFIG_DIR)
doctor-config_$(1): export SWARMFORGE_DOCTOR_USER_ASSETS = $$(SWARMFORGE_USER_ASSETS_DIR)
doctor-config_$(1): export SWARMFORGE_DOCTOR_ORG_ASSETS = $$(SWARMFORGE_ORG_ASSETS_DIR)
doctor-config_$(1): export SWARMFORGE_DOCTOR_REPO_TONGS = $$(SWARMFORGE_REPO_TONGS_DIR)
doctor-config_$(1): export SWARMFORGE_DOCTOR_ORG_ROOT = $$(SWARMFORGE_ORG_CONFIG_ROOT)
doctor-config_$(1): export SWARMFORGE_DOCTOR_GITCONFIG = $$(GITCONFIG_FILE)
doctor-config_$(1): export SWARMFORGE_DOCTOR_SKILLS = $$(SHARED_SKILLS_DIR)
doctor-config_$(1): export SWARMFORGE_DOCTOR_COMMANDS = $$(SHARED_COMMAND_DIR)
doctor-config_$(1): export SWARMFORGE_DOCTOR_ENV_FILE = $$(ENV_FILE)
doctor-config_$(1): export SWARMFORGE_DOCTOR_ENV_FILE_DEFAULTED = $$(ENV_FILE_DEFAULTED)
doctor-config_$(1):
	@$$(PYTHON) -c 'import json,os; print(json.dumps({k[18:].lower(): v for k,v in os.environ.items() if k.startswith("SWARMFORGE_DOCTOR_")}))'

run_$(1):
	$(if $($(2)_MKDIRS),@mkdir -p $(foreach dir,$($(2)_MKDIRS),"$(dir)"))
	$$(call run_agent_container,$$($(2)_CTR),$$($(2)_RUN_ENV),$$($(2)_RUN_MOUNTS),$$($(2)_IMG),$$($(2)_RUN_ARGS),$$($(2)_WORKDIR_MODE),$(1))

stop_$(1):
	@docker rm -f $$($(2)_CTR) >/dev/null 2>&1 || true

# The name carries a path digest; this prints the one run_$(1) uses, and nothing else, so it composes.
name_$(1):
	@echo "$$($(2)_CTR)"

# No image depends on another, so `make -j build_harnesses` builds them in parallel.
build_harnesses: build_$(1)

clean: stop_$(1)

HARNESS_NAMES += $(1)
endef

# Read when the recipe runs, so it lists every harness the fragments below register.
help:
	@printf '%s\n' \
	  'Usage: make <target> [VAR=value ...]' \
	  '' \
	  'Run a session:  $(addprefix run_,$(HARNESS_NAMES))' \
	  'Build an image: $(addprefix build_,$(HARNESS_NAMES)) build_harnesses' \
	  'Stop a session: $(addprefix stop_,$(HARNESS_NAMES))' \
	  'Other:          setup doctor clean test lint test-skills gpu_stat' \
	  '' \
	  'Every target and variable: docs/reference/make-targets.md'

# Included after the macros the fragments use, and after help so it stays the default goal.
HARNESS_FRAGMENTS := $(wildcard $(SWARMFORGE_DIR)/swarmforge/harness/*/harness.mk)
# An empty glob would silently drop every harness target.
ifeq ($(strip $(HARNESS_FRAGMENTS)),)
$(error No harness fragments found under $(SWARMFORGE_DIR)/swarmforge/harness)
endif
include $(HARNESS_FRAGMENTS)

gpu_stat:
	nvidia-smi

# Best-effort: docker refuses a network a running tong or anvil is still attached to.
clean:
	@docker network ls --format '{{.Name}}' 2>/dev/null \
	  | grep -E '^swarmforge-(shared-net(-.+)?|session-.+)$$' \
	  | while read -r net; do docker network rm "$$net" >/dev/null 2>&1 || true; done

# PYTHONPATH makes swarmforge importable regardless of where make was invoked from.
test:
	PYTHONPATH="$(SWARMFORGE_DIR)" $(PYTHON) -m unittest discover -s "$(SWARMFORGE_DIR)/tests" -p 'test_*.py'

# `check` never edits a file, so this is safe over a dirty tree.
lint:
	$(RUFF) check "$(SWARMFORGE_DIR)"

# Drives a real model in the opencode image; OPENCODE_IMG comes from its harness.mk fragment.
test-skills:
	@if [ -z "$(strip $(MODEL))" ]; then \
		printf '%s\n' "MODEL is required (example: make test-skills MODEL=openai/gpt-5.3-codex)"; \
		exit 2; \
	fi
	@mkdir -p "$(TEST_DATA_DIR)"
	docker run --rm \
	  $(if $(strip $(NETWORK)),--network "$(NETWORK)") \
	  -e HOME=$(ANVIL_HOME) \
	  -v "$(WORKSPACE_DIR)":/workspace \
	  -v "$(TEST_DATA_DIR)":$(ANVIL_HOME)/.local/share/opencode \
	  --entrypoint python \
	  $(OPENCODE_IMG) /workspace/scripts/skill_eval.py \
	    --model "$(MODEL)" \
	    --eval-model "$(EVAL_MODEL)" \
	    --timeout-s "$(TEST_TIMEOUT_S)" \
	    --color always \
	    --report-cost \
	    $(if $(TEST_ENABLE_JUDGE),--enable-judge,) \
	    $(if $(TEST_SKILL),--skill "$(TEST_SKILL)",)

doctor:
	$(PYTHON) "$(SWARMFORGE_DIR)/bin/swarmforge" doctor --project "$(WORKSPACE_DIR)" $(DOCTOR_ARGS)

setup:
	$(PYTHON) "$(SWARMFORGE_DIR)/bin/swarmforge" setup --project "$(WORKSPACE_DIR)" $(SETUP_ARGS)
