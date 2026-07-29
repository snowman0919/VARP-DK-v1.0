from __future__ import annotations

import copy
import unittest

from varp.doctor import LOCK, observed_version, strict_failures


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
        configured_names = (
            "sbt_build",
            "scala",
            "spinalhdl",
            "scalatest",
            "pip",
            "setuptools",
            "wheel",
        )
        payload = {
            "host": {"lock_key": LOCK["platform"]},
            "tools": {
                "python": {"version": LOCK["python"]},
                "java": {
                    "version": f'openjdk version "{LOCK["java"]}"'
                },
                "sbt_wrapper": {"version": LOCK["sbt_wrapper"]},
                "verilator": {
                    "version": f'Verilator {LOCK["verilator"]}'
                },
                "cmake": {
                    "version": f'cmake version {LOCK["cmake"]}'
                },
                "ninja": {"version": LOCK["ninja"]},
                "configured": {
                    name: LOCK[name] for name in configured_names
                },
            },
            "dramsim3": {
                "commit": LOCK["dramsim3"]["commit"],
                "license_present": True,
                "remote": LOCK["dramsim3"]["remote"],
                "license_sha256": LOCK["dramsim3"][
                    "license_sha256"
                ],
                "api_sha256": LOCK["dramsim3"]["api_sha256"],
                "reference_config_sha256": LOCK["dramsim3"][
                    "reference_config_sha256"
                ],
                "tracked_status": "",
            },
        }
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
