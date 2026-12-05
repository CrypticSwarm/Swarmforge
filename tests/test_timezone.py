#!/usr/bin/env python3
"""Unit tests for swarmforge.timezone. Run: python3 tests/test_timezone.py"""

import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the launcher's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarmforge import timezone


class HostTimezone(unittest.TestCase):
    """Each source in turn, read from a temp dir rather than the host."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="swarmforge-tz-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.localtime = os.path.join(self.tmp, "localtime")
        self.timezone_file = os.path.join(self.tmp, "timezone")

    def link(self, target):
        os.symlink(target, self.localtime)

    def write(self, text):
        with open(self.timezone_file, "w") as handle:
            handle.write(text)

    def detect(self, **environ):
        return timezone.host_timezone(environ, self.localtime, self.timezone_file)

    def test_tz_comes_first(self):
        self.link("/usr/share/zoneinfo/Europe/Berlin")
        self.write("America/Chicago\n")
        self.assertEqual(self.detect(TZ="Asia/Tokyo"), "Asia/Tokyo")

    def test_a_colon_before_a_zone_name_is_dropped(self):
        self.assertEqual(self.detect(TZ=":Asia/Tokyo"), "Asia/Tokyo")

    def test_a_tz_path_into_zoneinfo_names_its_zone(self):
        self.link("/usr/share/zoneinfo/Europe/Berlin")
        for tz in ("/usr/share/zoneinfo/America/New_York",
                   ":/usr/share/zoneinfo/America/New_York"):
            with self.subTest(tz=tz):
                self.assertEqual(self.detect(TZ=tz), "America/New_York")

    def test_tz_naming_no_zone_falls_through_to_the_symlink(self):
        self.link("/usr/share/zoneinfo/Europe/Berlin")
        for tz in ("", ":/etc/localtime", "/etc/localtime", "/usr/share/zoneinfo/",
                   "EST5EDT,M3.2.0,M11.1.0", "../etc/passwd", "posixrules"):
            with self.subTest(tz=tz):
                self.assertEqual(self.detect(TZ=tz), "Europe/Berlin")

    def test_the_symlink_names_the_zone_after_the_last_zoneinfo(self):
        for target, zone in (
                ("/usr/share/zoneinfo/Europe/Berlin", "Europe/Berlin"),
                ("/var/db/timezone/zoneinfo/America/New_York", "America/New_York"),
                ("../usr/share/zoneinfo/Etc/GMT+5", "Etc/GMT+5"),
                ("/usr/share/zoneinfo/UTC", "UTC")):
            with self.subTest(target=target):
                self.link(target)
                self.assertEqual(self.detect(), zone)
                os.unlink(self.localtime)

    def test_the_timezone_file_follows_a_symlink_naming_no_zone(self):
        self.write("America/Chicago\nignored\n")
        for target in (None, "/etc/zone-copy", "/usr/share/zoneinfo/posixrules"):
            with self.subTest(target=target):
                if target:
                    self.link(target)
                self.assertEqual(self.detect(), "America/Chicago")
                if target:
                    os.unlink(self.localtime)

    def test_a_regular_file_at_localtime_is_not_a_name(self):
        self.write("America/Chicago\n")
        with open(self.localtime, "w") as handle:
            handle.write("TZif")
        self.assertEqual(self.detect(), "America/Chicago")

    def test_nothing_naming_a_zone_falls_back_to_utc(self):
        self.assertEqual(self.detect(), "Etc/UTC")
        self.link("/usr/share/zoneinfo/../../etc/passwd")
        self.write("../../etc/shadow\n")
        self.assertEqual(self.detect(TZ=":/etc/localtime"), "Etc/UTC")

    def test_an_unreadable_timezone_file_falls_back_to_utc(self):
        with open(self.timezone_file, "wb") as handle:
            handle.write(b"\xff\xfe\n")
        self.assertEqual(self.detect(), "Etc/UTC")


class Command(unittest.TestCase):
    """`bin/host-timezone`, which the Makefile calls for `TIMEZONE`'s default."""

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(timezone, "host_timezone", return_value="Asia/Tokyo"), \
                redirect_stdout(out), redirect_stderr(err):
            code = timezone.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_it_prints_the_zone_alone(self):
        self.assertEqual(self.run_main([]), (0, "Asia/Tokyo\n", ""))

    def test_an_argument_is_a_usage_error(self):
        code, out, err = self.run_main(["Europe/Paris"])
        self.assertEqual((code, out), (2, ""))
        self.assertIn("usage", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
