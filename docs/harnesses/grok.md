# Grok Build CLI

`make run_grok` starts a [Grok Build](https://x.ai/news/grok-build-cli) container with the same workspace, git-worktree, and repo-slug mounting as `make run_claude`.
The image installs the official xAI CLI via `curl -fsSL https://x.ai/cli/install.sh | bash` and relocates the binary to `/usr/local/bin/grok`.
Grok state persists by mounting [`$DATA_DIR`](../reference/environment.md#per-harness-storage-and-arguments)`/home` (by default `~/.local/share/grok/home`) to `/home/anvil`, keeping `~/.grok/` (account and session files such as `config.toml` and the credentialed user-settings JSON).

Grok reads the repo-root `AGENTS.md` family natively from the git root down, so it picks up this repo's instructions with no extra config.
Folder trust keys on that same root, and Grok records it — and with it project instructions, skills, MCP and hooks — only when the root matches the directory it was started in.
In a linked worktree the root Grok resolves comes from the worktree's registration, which the [git guard](../git-guard.md) restates for the container.
Shared skills arrive through the [asset pipeline](../configuration.md#asset-layers).
Subagent definitions are not translated for Grok; the unified-agent pipeline covers OpenCode, Claude, and Codex.
MCP tongs reach Grok as `[mcp_servers.<name>]` entries in a managed block of the merged `~/.grok/config.toml` — user-level config, so no folder-trust prompt. That file is in the persistent home, so the block is rewritten every run and stripped when a session has no MCP tongs; a server the user already defines under the same name wins over the generated entry.

The three [config layers](../configuration.md#config-layers) merge into `~/.grok` in the container at startup, with reset disabled so credentials survive the run. Rebuild only the Grok install layer with `make update_grok`.
