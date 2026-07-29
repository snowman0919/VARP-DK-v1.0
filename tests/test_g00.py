from __future__ import annotations

import csv
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from varp.g00 import (
    EXPECTED_OUTPUTS,
    cpu_reference,
    file_manifest,
    load_board_rows,
    resolve_roots,
)


class G00UnitTest(unittest.TestCase):
    def test_cpu_reference(self) -> None:
        self.assertEqual(cpu_reference(), EXPECTED_OUTPUTS)

    def test_manifest_detects_change(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = root / "input.bin"
            payload.write_bytes(b"before")
            before = file_manifest(root)
            payload.write_bytes(b"after")
            after = file_manifest(root)
            self.assertNotEqual(
                before["manifest_sha256"], after["manifest_sha256"]
            )

    def test_board_validation_rejects_non_65_cycle_row(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fieldnames = [
                "input_dim",
                "output_dim",
                "compute_cycles",
                "correctness_pass",
                "run_status",
                "reference",
                "result",
            ]
            with (root / "fpga_jtag_matvec.csv").open(
                "w", newline="", encoding="utf-8"
            ) as stream:
                writer = csv.DictWriter(stream, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerow(
                    {
                        "input_dim": 16,
                        "output_dim": 4,
                        "compute_cycles": 66,
                        "correctness_pass": "True",
                        "run_status": "pass",
                        "reference": "-271 239 287 797",
                        "result": "-271 239 287 797",
                    }
                )
            with self.assertRaisesRegex(ValueError, "non-65-cycle"):
                load_board_rows(root)

    def test_roots_reject_project_nested_in_legacy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            legacy = base / "legacy"
            project = legacy / "project"
            data = base / "data"
            project.mkdir(parents=True)
            data.mkdir()
            env = {
                "PROJECT_ROOT": str(project),
                "LEGACY_HDL_ROOT": str(legacy),
                "LEGACY_DATA_ROOT": str(data),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                with self.assertRaisesRegex(ValueError, "nested"):
                    resolve_roots()
