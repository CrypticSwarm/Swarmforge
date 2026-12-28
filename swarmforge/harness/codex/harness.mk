# Codex CLI's make interface for the targets harness_rules generates.
CODEX_IMG   ?= codex-cli:local
CODEX_CTR   ?= codex-$(WORKSPACE_NAME)
$(call refuse_removed_dirs,CODEX)
# The home dir doctor-config reports, mounted below.
CODEX_HOME_PATH = $(DATA_DIR)/home
CODEX_ARGS ?=

CODEX_RUN_ENV = \
	-e SWARMFORGE_AGENT_BIN=codex \
	$(SWARMFORGE_LAYER_ENV)

# tmpfs masks codex's native skills dir so per-repo assets never accumulate in
# the persistent home; exec, because skill packages ship scripts.
CODEX_RUN_MOUNTS = \
	-v "$(DATA_DIR)/home":$(ANVIL_HOME) \
	--tmpfs $(ANVIL_HOME)/.agents/skills:exec \
	$(SWARMFORGE_LAYER_MOUNTS)

CODEX_EXTRA_BUILD_ARGS =
CODEX_RUN_ARGS = $(CODEX_ARGS)
CODEX_WORKDIR_MODE = repo-slug
CODEX_USER_CONFIG_DIR = $(HOME)/.codex
CODEX_ORG_CONFIG_DIR = $(if $(strip $(SWARMFORGE_ORG_CONFIG_ROOT)),$(SWARMFORGE_ORG_CONFIG_ROOT)/.codex,)
CODEX_REPO_CONFIG_DIR = $(SWARMFORGE_DIR)/codex
CODEX_CONFIG_DEST =
CODEX_CONFIG_RESET = 0
# $$-escaped: these expand in the run_codex recipe, not here.
CODEX_MKDIRS = \
	$$(DATA_DIR)/home \
	$$(SWARMFORGE_USER_CONFIG_DIR) \
	$$(DATA_DIR)/home/.swarmforge \
	$$(DATA_DIR)/home/.swarmforge/skills \
	$$(DATA_DIR)/home/.swarmforge/command \
	$$(DATA_DIR)/home/.agents/skills \
	$$(DATA_DIR)/home/.codex

$(eval $(call harness_rules,codex,CODEX))
