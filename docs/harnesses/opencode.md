# OpenCode

A coding-agent harness that exposes a standard set of code-editing tools to the LLM.

`make run_opencode` merges the [config layers](../configuration.md#config-layers) into `/home/anvil/.config/opencode`. Skills and commands come separately, through the [asset pipeline](../configuration.md#asset-layers).

OpenCode's own flags, such as `--profile work`, go in `OPENCODE_ARGS` or an [org's](../orgs.md#what-each-key-sets) `harnesses.opencode.args`.

`opencode.json` is merged by key (not file overwrite), so org-level MCP servers survive even when the user layer also defines `opencode.json`.

Swarmforge ships no default model, provider list or theme; OpenCode's own defaults apply until a layer sets them. An example for your `~/.config/opencode/opencode.json`, or an org's `.opencode/opencode.json`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "model": "openai/gpt-5.3-codex",
  "disabled_providers": ["opencode"],
  "theme": "tokyonight"
}
```

You can also define MCP servers in a project-local `.opencode/opencode.json` — often the cleanest place to attach them to a specific repo:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "org-server": {
      "type": "remote",
      "url": "https://mcp.example.com",
      "enabled": true
    }
  }
}
```

`opencode.json` in the user or org layer also supports an `instructions` array for global instruction files, which load in full — a `SKILL.md` listed there is in context for every session instead of loading on demand.
