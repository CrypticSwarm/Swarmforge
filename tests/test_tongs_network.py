#!/usr/bin/env python3
"""Unit tests for swarmforge.tongs.network. Run: python3 tests/test_tongs_network.py"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the launcher's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# `python3 -m unittest tests.<module>` does not put this directory on the path.
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge import tongs

from tongs_fixtures import (
    GITHUB_TONG,
    NONE_TONG,
    PORT_TONG,
    VOLUME_TONG,
    def_of,
)


# A long-lived `shared` tong reached over the network: the ollama shape.
SHARED_PORT_TONG = """\
lifecycle: shared
image: ollama/ollama
interface:
  kind: port
  port: 11434
readiness:
  mode: tcp
"""


LAUNCH = "0a1b2c3d"


class SessionNetworkTests(unittest.TestCase):
    def test_session_network_name_sanitizes_and_prefixes(self):
        self.assertEqual(
            tongs.session_network_name("claude-myproject", LAUNCH),
            "swarmforge-session-claude-myproject-0a1b2c3d",
        )
        self.assertEqual(
            tongs.session_network_name("opencode-my proj/wt:1", LAUNCH),
            "swarmforge-session-opencode-my-proj-wt-1-0a1b2c3d",
        )

    def test_two_launches_of_one_handle_get_distinct_networks(self):
        merged = {"pg": {"source": tongs.REPO, "definition": def_of(PORT_TONG)}}
        first = tongs.plan_network(merged, "", "wt", LAUNCH)
        second = tongs.plan_network(merged, "", "wt", "4e5f6a7b")
        self.assertNotEqual(first["network"], second["network"])

    def test_shared_only_gets_a_per_session_network_and_connects_the_tong(self):
        merged = {"ollama": {"source": tongs.REPO, "definition": def_of(SHARED_PORT_TONG)}}
        plan = tongs.plan_network(merged, "user-net", "claude-myproject", LAUNCH)
        self.assertEqual(
            plan,
            {
                "network": "swarmforge-session-claude-myproject-0a1b2c3d",
                "extra_networks": ["user-net"],
                "session_aliases": [],
                "shared_connect": [("ollama", ["ollama"])],
            },
        )

    def test_session_tong_is_aliased_on_the_per_session_network_beside_the_base(self):
        merged = {"github-creds": {"source": tongs.REPO, "definition": def_of(GITHUB_TONG)}}
        plan = tongs.plan_network(merged, "user-net", "claude-myproject", LAUNCH)
        net = "swarmforge-session-claude-myproject-0a1b2c3d"
        self.assertEqual(plan["network"], net)
        # The anvil also joins the pre-existing base network (the NETWORK= hatch).
        self.assertEqual(plan["extra_networks"], ["user-net"])
        # Aliased by the MCP server name, not the tong's own name.
        self.assertEqual(plan["session_aliases"], [("github-creds", ["github"])])

    def test_shared_tong_joins_the_session_network_under_its_canonical_alias(self):
        merged = {
            "github-creds": {"source": tongs.REPO, "definition": def_of(GITHUB_TONG)},
            "ollama": {"source": tongs.REPO, "definition": def_of(SHARED_PORT_TONG)},
        }
        plan = tongs.plan_network(merged, "user-net", "wt", LAUNCH)
        self.assertEqual(plan["session_aliases"], [("github-creds", ["github"])])
        self.assertEqual(plan["shared_connect"], [("ollama", ["ollama"])])

    def test_run_tong_is_neither_aliased_nor_connected(self):
        run = {"lifecycle": "run", "image": "x", "interface": {"kind": "port", "port": 80}}
        merged = {
            "github-creds": {"source": tongs.REPO, "definition": def_of(GITHUB_TONG)},
            "tool": {"source": tongs.REPO, "definition": run},
        }
        plan = tongs.plan_network(merged, "user-net", "wt", LAUNCH)
        self.assertEqual(plan["session_aliases"], [("github-creds", ["github"])])
        self.assertEqual(plan["shared_connect"], [])

    def test_portless_session_tongs_get_no_alias(self):
        merged = {
            "watcher": {"source": tongs.REPO, "definition": def_of(NONE_TONG)},
            "cache": {"source": tongs.REPO, "definition": def_of(VOLUME_TONG)},
            "pg": {"source": tongs.REPO, "definition": def_of(PORT_TONG)},
        }
        plan = tongs.plan_network(merged, "user-net", "wt", LAUNCH)
        self.assertEqual(plan["network"], "swarmforge-session-wt-0a1b2c3d")
        self.assertEqual(plan["session_aliases"], [("pg", ["pg"])])

    def test_empty_base_network_yields_no_extras(self):
        merged = {"pg": {"source": tongs.REPO, "definition": def_of(PORT_TONG)}}
        plan = tongs.plan_network(merged, "", "wt", LAUNCH)
        self.assertEqual(plan["extra_networks"], [])

    def test_alias_collision_on_session_network_keeps_the_first_by_sorted_name(self):
        # The winner is the same whichever side of the session/shared split it is on.
        merged = {
            "a-creds": {"source": tongs.REPO, "definition": def_of(GITHUB_TONG)},
            "github": {"source": tongs.REPO, "definition": def_of(SHARED_PORT_TONG)},
        }
        plan = tongs.plan_network(merged, "user-net", "wt", LAUNCH)
        self.assertEqual(plan["session_aliases"], [("a-creds", ["github"])])
        self.assertEqual(plan["shared_connect"], [])

    def test_plan_carries_every_declared_alias(self):
        defn = def_of(GITHUB_TONG)
        defn["interface"]["aliases"] = ["api", "local.example.test"]
        merged = {"github-creds": {"source": tongs.REPO, "definition": defn}}
        plan = tongs.plan_network(merged, "user-net", "wt", LAUNCH)
        self.assertEqual(
            plan["session_aliases"],
            [("github-creds", ["github", "api", "local.example.test"])],
        )

    def test_contested_alias_drops_only_that_name_and_keeps_the_rest(self):
        first = def_of(GITHUB_TONG)
        first["interface"]["aliases"] = ["api"]
        second = def_of(SHARED_PORT_TONG)
        second["interface"]["aliases"] = ["api", "console"]
        merged = {
            "a-creds": {"source": tongs.REPO, "definition": first},
            "ollama": {"source": tongs.REPO, "definition": second},
        }
        plan = tongs.plan_network(merged, "user-net", "wt", LAUNCH)
        self.assertEqual(plan["session_aliases"], [("a-creds", ["github", "api"])])
        self.assertEqual(plan["shared_connect"], [("ollama", ["ollama", "console"])])


if __name__ == "__main__":
    unittest.main(verbosity=2)
