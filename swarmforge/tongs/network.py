"""Planning the per-session docker network the anvil and its tongs share."""

from swarmforge.names import sanitize_token

from .mcp import tong_aliases
from .model import LIFECYCLES, is_run_tong, warn


# A per-session network keeps concurrent anvils off each other's `session` tongs.

SESSION_NET_PREFIX = "swarmforge-session"


def session_network_name(session_id):
    """Per-session docker network name derived from a unique `session_id`.

    `session_id` is the launcher's per-session handle (e.g. the anvil container
    name, which identifies one project directory -- see `swarmforge.names`). It
    is sanitized to the characters docker permits in a network name and prefixed
    so sessions never collide and the networks are recognizable as
    Swarmforge-managed.
    """
    token = sanitize_token(session_id)
    return "%s-%s" % (SESSION_NET_PREFIX, token) if token else SESSION_NET_PREFIX


def plan_network(merged, base_network, session_id):
    """Network wiring for one anvil launch.

    Returns a plan of plain data the launcher applies:

      * `network`         -- the per-session network, derived from `session_id`,
                             which the launcher creates and tears down. It is
                             the anvil's primary network, and the one `session`
                             tongs run on.
      * `extra_networks`  -- pre-existing networks the anvil also joins: the
                             `NETWORK=` escape hatch `base_network`, when set.
      * `session_aliases` -- `[(tong_name, [alias, ...])]` for each network-facing
                             `session` tong, attached to the per-session network
                             under its canonical alias and any declared extras.
      * `shared_connect`  -- `[(tong_name, [alias, ...])]` for each network-facing
                             `shared` tong, connected to the per-session network
                             under those aliases and disconnected on teardown.
                             The launcher skips an org's `shared` tongs, which
                             are reached only on their org's network.

    Every launch gets its own per-session network, tongs or not, so anvils of
    different launches never share it.
    """
    net = session_network_name(session_id)
    # Two tongs sharing an alias would resolve nondeterministically on one network.
    # One pass over both lifecycles keeps the winner the first by sorted name.
    session_aliases = []
    shared_connect = []
    seen = {}
    for name in sorted(merged):
        defn = merged[name]["definition"]
        lifecycle = defn.get("lifecycle")
        if lifecycle not in LIFECYCLES or is_run_tong(defn):
            continue
        aliases = []
        for alias in tong_aliases(name, defn):
            if alias in seen:
                warn(
                    "tong '%s' reuses network alias '%s' (already used by '%s'); "
                    "ignoring the duplicate" % (name, alias, seen[alias])
                )
                continue
            seen[alias] = name
            aliases.append(alias)
        if not aliases:
            continue
        (session_aliases if lifecycle == "session" else shared_connect).append((name, aliases))
    return {
        "network": net,
        "extra_networks": [base_network] if base_network else [],
        "session_aliases": session_aliases,
        "shared_connect": shared_connect,
    }
