# OpenCode's make interface for the targets harness_rules generates.
OPENCODE_IMG ?= opencode:local
OPENCODE_CTR ?= opencode-$(PROJECT_NAME)
PROFILE      ?=
OPENCODE_ARGS ?=
# Optional OpenCode version pin (example: 1.4.14)
OPENCODE_VERSION ?=

PROFILE_FLAG :=
ifneq ($(strip $(PROFILE)),)
PROFILE_FLAG := --profile $(PROFILE)
endif

OPENCODE_RUN_MOUNTS = \
	$(SWARMFORGE_LAYER_MOUNTS) \
	-v "$(OPENCODE_DATA_PATH)":$(ANVIL_HOME)/.local/share/opencode

OPENCODE_RUN_ENV = \
	$(SWARMFORGE_LAYER_ENV)

OPENCODE_EXTRA_BUILD_ARGS = --build-arg SWARMFORGE_HARNESS_VERSION=$(OPENCODE_VERSION)
OPENCODE_RUN_ARGS = $(PROFILE_FLAG) $(OPENCODE_ARGS)
OPENCODE_WORKDIR_MODE =
OPENCODE_USER_CONFIG_DIR = $(HOME)/.config/opencode
OPENCODE_ORG_CONFIG_DIR = $(if $(strip $(SWARMFORGE_ORG_CONFIG_ROOT)),$(SWARMFORGE_ORG_CONFIG_ROOT)/.opencode,)
OPENCODE_REPO_CONFIG_DIR =
OPENCODE_CONFIG_DEST = $(ANVIL_HOME)/.config/opencode
OPENCODE_CONFIG_RESET = 1
# $$-escaped: these expand in the run_opencode recipe, not here.
OPENCODE_MKDIRS = \
	$$(SWARMFORGE_USER_CONFIG_DIR) \
	$$(OPENCODE_DATA_PATH)

$(eval $(call harness_rules,opencode,OPENCODE))
