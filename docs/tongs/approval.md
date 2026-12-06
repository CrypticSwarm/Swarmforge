# First-run approval

The user, org, and repo layers are installed deliberately and are trusted; they skip the gate.
A **workspace**-sourced tong (from a repo you cloned) could otherwise request your secrets, host mounts, the docker socket, your tmux server, or the host's GPUs simply by being present, so the launcher gates it:

- Before starting, it prints exactly what the tong requests — image, secret references, mounts, networks, docker-socket access, tmux-socket access, and GPU access — and asks you to approve. Both sockets get a line of their own, since each lets the tong run anything on your host. Control and formatting characters in those values are shown as escapes such as `\x1b` or `\n`, so a value cannot move the cursor, restyle, or hide any part of the summary. Every `tongs:` warning escapes them the same way. Each volume is listed with its target and docker volume name, with a note that its data persists and is shared by concurrent sessions.
- Approval is keyed by workspace path (symlinks resolved, as for its [volumes](definitions.md#volume-naming-and-scope)) + tong name + a hash of the merged definition, stored in `~/.swarmforge/approvals.json`. Any change to the definition re-prompts.
- The gate defaults to **No**, and a non-interactive stdin reads as No. A scripted `--no-prompt` run (`swarmforge launch --no-prompt`, or `NO_PROMPT=1` on a `make run_<harness>`) **fails closed** rather than auto-approving.
- [`swarmforge run`](../cli.md#running-a-tong) gates a workspace `run` tong the same way, but only the one it runs; its arguments are not part of what is approved.
- Approving `image: foo:latest` approves a moving target; **pinned digests are the recommended convention** for workspace tongs.
