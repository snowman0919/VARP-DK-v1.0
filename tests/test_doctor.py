from __future__ import annotations

import copy
import unittest

from varp.doctor import doctor_payload, observed_version, strict_failures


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

    def test_sbt_wrapper_version_is_strictly_locked(self) -> None:
        payload = doctor_payload()
        self.assertEqual(strict_failures(payload), [])
        forged = copy.deepcopy(payload)
        forged["tools"]["sbt_wrapper"]["version"] = (
            "forged-wrapper-version"
        )
        self.assertTrue(
            any(
                failure.startswith("sbt_wrapper:")
                for failure in strict_failures(forged)
            )
        )
