from copy import deepcopy
from pathlib import Path
import os
import tempfile
import unittest

from varp.g10_attestation import (
    allocated_tree_bytes,
    build_capacity_attestation,
    capture_host,
    capture_statvfs,
    prove_process_isolation,
    validate_capacity_attestation,
)


PILOTS = (
    "g10-cal-a-attention-v1",
    "g10-cal-a-lm-head-v1",
    "g10-cal-a-mlp-v1",
    "g10-cal-stress-v1",
)


class G10AttestationTests(unittest.TestCase):
    def calibration(self) -> dict:
        return {
            "valid": True,
            "total_bytes": 10_000_000,
            "cells": [{"cell_bytes": 15_000_000}],
            "rates": {"peak_rss_bytes": 100_000_000},
        }

    def isolation_fixture(
        self, root: Path
    ) -> dict[str, tuple[Path, Path]]:
        runs = {}
        for pilot in PILOTS:
            evidence = root / pilot / "evidence"
            output = root / pilot / "dramsim"
            evidence.mkdir(parents=True)
            output.mkdir()
            (evidence / "backend.json").write_bytes(b"{}\n")
            (output / "stats.json").write_bytes(b"{}\n")
            runs[pilot] = (evidence, output)
        return runs

    def test_capacity_attestation_is_host_bound_and_unreviewed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            isolation = prove_process_isolation(
                self.isolation_fixture(root)
            )
            host = {
                "schema_version": "varp.g10.host-attestation.v1",
                "hostname": "fixture",
                "system": "Linux",
                "release": "fixture",
                "machine": "x86_64",
                "physical_cores": 16,
                "available_memory_bytes": 8_000_000_000,
                "page_size_bytes": 4096,
            }
            statvfs = {
                "schema_version": "varp.g10.statvfs-attestation.v1",
                "path": str(root),
                "block_size_bytes": 4096,
                "fragment_size_bytes": 4096,
                "blocks": 1_000_000,
                "blocks_free": 900_000,
                "blocks_available": 800_000,
                "free_bytes": 800_000 * 4096,
            }
            artifact = build_capacity_attestation(
                self.calibration(),
                host,
                statvfs,
                isolation,
                worktree_build_bytes=1_000_000,
            )
            self.assertEqual(artifact["capacity"]["mode"], "retained")
            self.assertEqual(
                artifact["review_status"], "pending_human_review"
            )
            self.assertFalse(artifact["production_ready"])
            validate_capacity_attestation(self.calibration(), artifact)

            changed = deepcopy(artifact)
            changed["capacity"]["production_bytes"] += 1
            with self.assertRaisesRegex(ValueError, "projection"):
                validate_capacity_attestation(
                    self.calibration(), changed
                )

    def test_process_roots_and_allocated_bytes_are_measured(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runs = self.isolation_fixture(root)
            proof = prove_process_isolation(runs)
            self.assertTrue(proof["valid"])
            duplicate = deepcopy(runs)
            duplicate[PILOTS[-1]] = duplicate[PILOTS[0]]
            self.assertFalse(prove_process_isolation(duplicate)["valid"])

            payload = root / "allocated"
            payload.write_bytes(b"x" * 8192)
            hardlink = root / "hardlink"
            os.link(payload, hardlink)
            self.assertEqual(
                allocated_tree_bytes((payload, hardlink)),
                payload.stat().st_blocks * 512,
            )

    def test_live_capture_uses_existing_filesystem(self) -> None:
        host = capture_host()
        stats = capture_statvfs(Path(__file__).resolve().parent)
        self.assertGreaterEqual(host["physical_cores"], 1)
        self.assertGreater(host["available_memory_bytes"], 0)
        self.assertEqual(
            stats["free_bytes"],
            stats["blocks_available"] * stats["fragment_size_bytes"],
        )


if __name__ == "__main__":
    unittest.main()
