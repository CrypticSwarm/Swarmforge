"""The first-run approval gate for workspace-sourced tongs.

The gate itself is described in `swarmforge.anvil` ("First-run approval").
Deciding what a definition asks for and remembering the answer are the pure core's
job; asking git for the approval key, rendering the question and reading the
reply are this module's.
"""

import os
import sys

from swarmforge import gitguard, tongs, worktrees


class ApprovalDenied(Exception):
    """A workspace-sourced tong was not approved; the launch must not proceed."""


def render_privilege_summary(name, summary):
    """Human-readable block describing what a workspace tong requests.

    `summary` is the structured output of `tongs.privilege_summary`. Only the
    privileges actually requested are shown, and the two host-command grants --
    the docker socket and the tmux socket -- each get a line of their own so
    neither can be approved unseen, as does a GPU request. Every line passes
    through `tongs.printable`, so a definition value cannot move the cursor,
    erase, or forge a line of this block.
    """
    lines = ["Workspace tong %r requests approval:" % name]
    lines.append("  image:    %s" % (summary.get("image") or "(none declared)"))
    secrets = summary.get("secrets") or []
    if secrets:
        rendered = ", ".join(tongs.secret_ref_label(**s) for s in secrets)
        lines.append("  secrets:  %s" % rendered)
    mounts = summary.get("mounts") or []
    if mounts:
        lines.append("  mounts:   %s" % ", ".join(str(m) for m in mounts))
    volumes = summary.get("volumes") or []
    for volume in volumes:
        where = "%s at %s" % (volume["name"], volume["target"])
        if volume["docker"]:
            where += " (docker volume %s)" % volume["docker"]
        lines.append("  volume:   %s" % where)
    if volumes:
        lines.append("            persistent: outlives the tong, is mounted by each of its "
                     "concurrent sessions, and reuses any data left by an earlier "
                     "definition or checkout at this path")
    networks = summary.get("networks") or []
    if networks:
        lines.append("  networks: %s" % ", ".join(str(n) for n in networks))
    if summary.get("socket"):
        lines.append("  docker socket: full host docker control")
    if summary.get("tmux"):
        lines.append(
            "  tmux socket: every tmux server in your socket directory -- any "
            "command on the host as you (read-only does not limit this)")
    if summary.get("gpus") is not None:
        lines.append("  gpus:     %s (host GPU access)" % summary["gpus"])
    return "\n".join(tongs.printable(line) for line in lines)


def _prompt_yes_no(question, out, inp):
    """Ask a yes/no question on `out`/`inp`, defaulting to No.

    EOF (a closed or non-interactive stdin) reads as No, so a gate that cannot
    actually ask the user never silently approves.
    """
    out.write("%s [y/N]: " % question)
    out.flush()
    answer = inp.readline()
    if not answer:
        out.write("\n")
        return False
    return answer.strip().lower() in ("y", "yes")


def approval_key(workspace):
    """The key `workspace`'s approvals are recorded under.

    The top of a work tree gets the realpath of its repository's common git
    dir, which the main checkout and every linked worktree share. Anything
    else keeps `tongs.workspace_key`: a directory outside git, in no work tree
    or below the top of one, and a bare repository's root, a clone root among
    them, whose `.swarmforge/tongs` belongs to no branch. A root counts as
    bare when its `.git` resolves to the common git dir with `core.bare` in
    either config file, though git reads it as a checkout once the guard
    plants a `commondir`. A git that fails falls back to the path too.
    """
    path = tongs.workspace_key(workspace)
    try:
        toplevel = os.path.realpath(worktrees.git(
            path, "rev-parse", "--show-toplevel", capture=True, quiet=True))
        common = os.path.realpath(worktrees.common_dir(path))
    except (worktrees.GitError, ValueError):
        return path
    if toplevel != path:
        return path
    if os.path.realpath(os.path.join(toplevel, ".git")) == common \
            and gitguard.bare_config_file(common):
        return path
    return common


def gate_workspace_tongs(merged, workspace, approvals_path, prompt=True, out=None, inp=None):
    """Gate the workspace-sourced tongs in `merged`, the tongs about to start.

    `merged` is all or part of a merged set; only the tongs in it are gated, so
    an unapproved tong left out of it cannot stop the start.

    The user/org/repo layers are trusted and skip the gate; only the workspace
    layer (any repo you happened to clone) is gated. For each workspace tong that
    is not already approved, the privilege summary is printed and the user is
    asked to approve it. Approval is keyed by `approval_key`, worked out once
    per call, + tong name + a hash of the merged definition, so any change to
    the definition re-prompts; newly granted approvals are persisted to
    `approvals_path` (the user layer). Where that key is shared by every
    worktree of a repository, the summary says so.

    With no workspace-sourced tongs the gate is a no-op, so a launch with zero
    (or only trusted) tongs never prompts.

    Raises `ApprovalDenied` -- the launch must not proceed -- when a workspace
    tong is unapproved and the user declines, when `prompt` is False (the
    scripted `--no-prompt` posture fails closed rather than auto-approving), or
    when there is no workspace path to key the approval by.
    """
    out = sys.stderr if out is None else out
    inp = sys.stdin if inp is None else inp

    pending = [
        (name, merged[name]["definition"])
        for name in sorted(merged)
        if tongs.is_workspace_sourced(merged[name]["source"])
    ]
    if not pending:
        return

    if not workspace:
        raise ApprovalDenied(
            "refusing to evaluate workspace tong approval without a workspace path"
        )

    key = approval_key(workspace)
    covers = ("" if key == tongs.workspace_key(workspace) else
              "  covers:   every worktree of the repository at %s\n" % tongs.printable(key))
    approvals = tongs.load_approvals(approvals_path)
    recorded = False
    for name, defn in pending:
        if tongs.is_approved(approvals, workspace, name, defn, key):
            continue
        summary = tongs.privilege_summary(
            defn, name, tongs.volume_scope(tongs.WORKSPACE, workspace=workspace))
        out.write(render_privilege_summary(name, summary) + "\n" + covers)
        if not prompt:
            raise ApprovalDenied(
                "workspace tong %r is unapproved and --no-prompt fails closed" % name
            )
        if not _prompt_yes_no("Approve workspace tong %r?" % name, out, inp):
            raise ApprovalDenied("workspace tong %r was not approved" % name)
        tongs.record_approval(approvals, workspace, name, defn, key)
        recorded = True

    if recorded:
        tongs.save_approvals(approvals_path, approvals)
