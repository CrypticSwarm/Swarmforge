# Grok Build's make interface for the targets harness_rules generates.
GROK_IMG    ?= grok-build:local
GROK_CTR    ?= grok-$(WORKSPACE_NAME)
$(call refuse_removed_dirs,GROK)
# The home dir doctor-config reports, mounted below.
GROK_HOME_PATH = $(DATA_DIR)/home
GROK_ARGS ?=

GROK_RUN_ENV = \
	-e SWARMFORGE_AGENT_BIN=grok \
	$(SWARMFORGE_LAYER_ENV)

# tmpfs masks grok's native asset dirs so per-repo assets never accumulate in
# the persistent home; exec, because skill packages ship scripts.
GROK_RUN_MOUNTS = \
	-v "$(DATA_DIR)/home":$(ANVIL_HOME) \
	--tmpfs $(ANVIL_HOME)/.grok/skills:exec \
	--tmpfs $(ANVIL_HOME)/.grok/commands \
	$(SWARMFORGE_LAYER_MOUNTS)

GROK_EXTRA_BUILD_ARGS =
GROK_RUN_ARGS = $(GROK_ARGS)
GROK_WORKDIR_MODE = repo-slug
GROK_USER_CONFIG_DIR = $(HOME)/.grok
GROK_ORG_CONFIG_DIR = $(if $(strip $(SWARMFORGE_ORG_CONFIG_ROOT)),$(SWARMFORGE_ORG_CONFIG_ROOT)/.grok,)
GROK_REPO_CONFIG_DIR = $(SWARMFORGE_DIR)/grok
GROK_CONFIG_DEST = $(ANVIL_HOME)/.grok
GROK_CONFIG_RESET = 0
# $$-escaped: these expand in the run_grok recipe, not here.
GROK_MKDIRS = \
	$$(DATA_DIR)/home \
	$$(SWARMFORGE_USER_CONFIG_DIR) \
	$$(DATA_DIR)/home/.swarmforge \
	$$(DATA_DIR)/home/.swarmforge/skills \
	$$(DATA_DIR)/home/.swarmforge/command \
	$$(DATA_DIR)/home/.grok/skills \
	$$(DATA_DIR)/home/.grok/commands

$(eval $(call harness_rules,grok,GROK))
