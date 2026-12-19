"""The config hash, the privileges a definition asks for, and approval keying.

Only a workspace-sourced tong -- one that came from a repo you happened to clone
-- gates on approval. The gate needs three things: a stable hash of the
definition, a summary of what it asks for so a reviewer can judge it, and a
store that remembers the answer per workspace and tong. Rendering the summary
and prompting are the caller's job.
"""

import hashlib
import json
import os

from .model import SOCKET_MOUNT, TMUX_MOUNT, WORKSPACE, workspace_key
from .mounts import mounts_word, parse_mount, tong_volume_name
from .secrets import find_secret_refs


def config_hash(defn):
    """Stable SHA-256 hex digest of a definition.

    Canonical JSON (sorted keys) makes the hash independent of mapping order.
    The same function serves two callers: the approval hash is taken over the
    merged definition before secret resolution, and the staleness label hash
    over the resolved definition. Callers choose the input.
    """
    canonical = json.dumps(defn, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def privilege_summary(defn, name=None, volume_scope=None):
    """Structured summary of what a definition asks for, for the approval gate.

    Gathers the privileges a reviewer must see before approving a
    workspace-sourced tong: image, secret references, mounts, volumes, networks,
    docker-socket access, tmux-socket access, and host GPU access. Each volume is
    `{"name", "target", "docker"}`; `docker` is None unless `name` and
    `volume_scope` are given.
    Rendering and prompting are the caller's job; this just assembles the facts.
    """
    return {
        "image": defn.get("image"),
        "secrets": [found._asdict() for found in find_secret_refs(defn)],
        "mounts": list(defn.get("mounts") or []),
        "volumes": _declared_volumes(defn, name, volume_scope),
        "networks": list(defn.get("networks") or []),
        "socket": mounts_word(defn, SOCKET_MOUNT),
        "tmux": mounts_word(defn, TMUX_MOUNT),
        "gpus": _requested_gpus(defn),
    }


def _requested_gpus(defn):
    """The raw `resources.gpus` a definition declares, or None.

    The gate runs before validation, so the value is reported as declared
    rather than parsed: anything that might reach docker is shown.
    """
    resources = defn.get("resources")
    return resources.get("gpus") if isinstance(resources, dict) else None


def _declared_volumes(defn, name, volume_scope):
    """The volumes a definition's well-formed `volume:` mounts declare.

    The gate runs before validation, so a malformed entry is skipped here rather
    than raised: it is still listed among the raw mounts, and validation refuses
    it before anything starts.
    """
    volumes = []
    for mount in defn.get("mounts") or []:
        if not isinstance(mount, str):
            continue
        try:
            _, volume, target, _ = parse_mount(mount)
        except ValueError:
            continue
        if volume:
            docker = (tong_volume_name(name, volume, volume_scope)
                      if name and volume_scope else None)
            volumes.append({"name": volume, "target": target, "docker": docker})
    return volumes


def is_workspace_sourced(source_layer):
    """True if a tong's winning layer is the (untrusted) workspace and so gates."""
    return source_layer == WORKSPACE


def load_approvals(path):
    """Load the approvals store, returning {} when it is absent or unreadable."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_approvals(path, approvals):
    """Persist the approvals store as pretty JSON, creating parent dirs."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(approvals, handle, indent=2, sort_keys=True)
        handle.write("\n")


def is_approved(approvals, workspace_path, name, defn, key=None):
    """True if `defn` (by its config hash) is approved for this workspace+tong.

    `key` is the workspace's approval key, its `workspace_key` when None; an
    entry under either counts. Fails closed (returns False) on a missing or
    malformed store entry rather than raising -- a hand-edited approvals.json
    must never crash the gate.
    """
    wanted = config_hash(defn)
    path = workspace_key(workspace_path)
    for candidate in (key or path, path):
        entry = approvals.get(candidate)
        if isinstance(entry, dict) and entry.get(name) == wanted:
            return True
    return False


def record_approval(approvals, workspace_path, name, defn, key=None):
    """Return `approvals` updated to approve `defn` for this workspace+tong.

    Recorded under `key`, as for `is_approved`. Mutates and returns the store
    (same object) so callers can persist it.
    """
    approvals.setdefault(key or workspace_key(workspace_path), {})[name] = config_hash(defn)
    return approvals
