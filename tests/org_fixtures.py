#!/usr/bin/env python3
"""Fixtures shared by the test modules that write org files."""

import os
from unittest import mock

from git_fixtures import LayoutCase

from swarmforge import orgs

# The tong layer directories an environment can set instead of their defaults.
LAYER_ENV = {orgs.ORG_ASSETS_ENV, orgs.REPO_TONGS_ENV}


class OrgCase(LayoutCase):
    """A user layer in the scratch directory, with orgs written into it.

    `self.env` names it, and `os.environ` does too for code that reads that.
    """

    def setUp(self):
        super().setUp()
        self.env = {orgs.USER_ASSETS_ENV: self.path("assets")}
        environment = mock.patch.dict(os.environ, self.env)
        environment.start()
        self.addCleanup(environment.stop)
        os.makedirs(orgs.orgs_dir(self.env))

    def write(self, name, text):
        file = os.path.join(orgs.orgs_dir(self.env), name)
        with open(file, "w", encoding="utf-8") as handle:
            handle.write(text)
        return file
