from __future__ import annotations

import unittest

from varp.doctor import observed_version


class DoctorUnitTest(unittest.TestCase):
    def test_extracts_tool_versions(self) -> None:
        self.assertEqual(
            observed_version(
                'openjdk version "21.0.11" 2026-04-21',
                r'version "([^"]+)',
            ),
            "21.0.11",
        )
        self.assertEqual(
            observed_version(
                "Verilator 5.020 2024-01-01 rev",
                r"Verilator ([0-9.]+)",
            ),
            "5.020",
        )

    def test_missing_version_is_none(self) -> None:
        self.assertIsNone(observed_version(None, r"(.*)"))
