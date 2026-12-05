#!/usr/bin/env python3
"""Unit tests for swarmforge.yamlite. Run: python3 tests/test_yamlite.py"""

import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Standing in for the PYTHONPATH the image sets keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarmforge import yamlite


class DocumentTests(unittest.TestCase):
    """A whole document is a map; a repeated key overwrites unless refused."""

    def test_a_blank_document_is_empty(self):
        self.assertEqual(yamlite.parse_document("# nothing\n"), {})

    def test_a_repeated_key_overwrites_by_default(self):
        self.assertEqual(yamlite.parse_document("a: 1\na: 2\n"), {"a": 2})

    def test_unique_refuses_a_repeat_at_any_depth(self):
        for text in ("a: 1\nb: 2\na: 3\n", "a:\n  x: 1\n  y:\n    z: 1\n    z: 2\n"):
            with self.assertRaisesRegex(ValueError, "duplicate key"):
                yamlite.parse_document(text, unique=True)

    def test_unique_allows_one_name_in_two_maps(self):
        self.assertEqual(
            yamlite.parse_document("a:\n  x: 1\nb:\n  x: 2\n", unique=True),
            {"a": {"x": 1}, "b": {"x": 2}})


class DefinitionFilesTests(unittest.TestCase):
    """Top-level YAML files in a directory, each named by its stem."""

    def test_only_top_level_yaml_files_count_named_by_stem(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        for name in ("b.yml", "a.yaml", "notes.txt"):
            open(os.path.join(tmp, name), "w").close()
        os.mkdir(os.path.join(tmp, "dir.yaml"))
        self.assertEqual(yamlite.definition_files(tmp), [
            ("a", os.path.join(tmp, "a.yaml")), ("b", os.path.join(tmp, "b.yml"))])


if __name__ == "__main__":
    unittest.main()
