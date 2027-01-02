"""The Grok Build harness."""

from swarmforge.harness.spec import (
    HarnessSpec,
    Waiver,
    prompt_operand,
    toml_mcp_fragment,
)

SPEC = HarnessSpec(
    name="grok",
    config_dest=Waiver(
        "the run's SWARMFORGE_CONFIG_DEST names the destination, and an unset "
        "variable skips the config phase"
    ),
    config_reset=False,
    # bin, downloads, completions: host installer artifacts, never the image's.
    layer_excludes=("./skills", "./commands", "./bin", "./downloads", "./completions"),
    skills_dest="{home}/.grok/skills",
    commands_dest="{home}/.grok/commands",
    agents_dest=Waiver(
        "no destination is declared and unified agent definitions are not "
        "delivered to grok"
    ),
    instructions_file="{home}/.grok/AGENTS.md",
    mcp_fragment=toml_mcp_fragment,
    mcp_delivery=("env", "SWARMFORGE_TONG_MCP_FILE"),
    mcp_merge="toml-managed-block",
    agent_emitter=Waiver(
        "no emitter is defined, so the translator rejects grok as a target"
    ),
    extra_chown_paths=(),
    opening_prompt=prompt_operand,
    org_settings={"data_dir": "DATA_DIR", "args": "GROK_ARGS"},
)
