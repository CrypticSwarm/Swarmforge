---
description: Update an existing skill package
agent: build
---
Activate the skill-writer skill before taking any other action.

Update request:
$ARGUMENTS

Expected arguments:
- Skill name (or explicit path)
- Requested change(s)
- Optional scope hint: `global` or `local`

If the target skill is not clearly identifiable from the arguments, ask for the exact skill name and whether it is global or local, then stop.

Current working tree:
!`git status --short`

Available global skills (if present):
!`ls skills 2>/dev/null || ls ~/.agents/skills 2>/dev/null || true`

Available local skills (if present):
!`test -d .agents/skills && ls .agents/skills || true`

Locate the target skill directory and apply the requested changes.
- Global skills live in `skills/<skill-name>/SKILL.md` when the workspace has a top-level `skills/` directory (the Swarmforge checkout), otherwise `~/.agents/skills/<skill-name>/SKILL.md`.
- Local skills live in `.agents/skills/<skill-name>/SKILL.md`.

Constraints:
- Keep `SKILL.md` YAML frontmatter to `name` and `description` only.
- Make minimal, focused edits consistent with the repo style.

If the change implies a new or updated slash command, locate and update the corresponding command prompt:
- Global: `commands/<command-name>.md` when the workspace has that top-level directory (the Swarmforge checkout), otherwise `~/.agents/commands/<command-name>.md`
- Local: `.agents/commands/<command-name>.md`

If no command exists but one is warranted, ask before creating it (confirm command name + expected `$ARGUMENTS`).
