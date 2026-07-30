from copy import deepcopy
from pathlib import Path
import unittest

from varp.g10_calibration import (
    MAX_PILOT_NS,
    PILOT_REQUESTS,
    build_calibration,
    select_reproduction_space,
    validate_calibration,
)
from varp.g10_execution import build_successor_plan


ROOT = Path(__file__).resolve().parents[1]


class G10CalibrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cases = build_successor_plan(
            ROOT, "b" * 64, "c" * 64
        )["cases"]
        cls.pilots = []
        for pilot_id, (workload, requests) in PILOT_REQUESTS.items():
            cls.pilots.append(
                {
                    "pilot_id": pilot_id,
                    "workload": workload,
                    "demand_requests": requests,
                    "native_commands": 2 * requests,
                    "prefetch_commands": (
                        requests // 2
                        if pilot_id == "g10-cal-stress-v1"
                        else 0
                    ),
                    "runtime_ns": 101 * requests - 1,
                    "peak_rss_bytes": 100_000_000,
                    "normalized_evidence_bytes": 1001 * requests - 1,
                    "completed": True,
                }
            )
        cls.compiles = [
            {
                "elaboration_key_sha256": key,
                "compile_ns": index + 1,
                "cache_hit": False,
                "verified": True,
            }
            for index, key in enumerate(
                sorted(
                    {
                        row["backend_elaboration_key_sha256"]
                        for row in cls.cases
                    }
                )
            )
        ]

    def test_projects_all_66_cells_with_integer_ceilings(self) -> None:
        artifact = build_calibration(
            self.cases, self.pilots, self.compiles
        )
        self.assertTrue(artifact["valid"])
        self.assertEqual(artifact["rates"]["runtime_ns_per_request"], 101)
        self.assertEqual(
            artifact["rates"]["normalized_bytes_per_request"], 1001
        )
        self.assertEqual(len(artifact["cells"]), 66)
        self.assertEqual(artifact["unique_elaboration_keys"], 47)
        self.assertEqual(
            sum(row["compile_ns"] > 0 for row in artifact["cells"]), 47
        )
        validate_calibration(self.cases, artifact)

        changed = deepcopy(artifact)
        changed["cells"][0]["cell_bytes"] += 1
        with self.assertRaisesRegex(ValueError, "projection"):
            validate_calibration(self.cases, changed)

    def test_long_pilot_limit_and_compile_cache_rules_are_closed(self) -> None:
        pilots = deepcopy(self.pilots)
        next(
            row
            for row in pilots
            if row["pilot_id"] == "g10-cal-a-mlp-v1"
        )["runtime_ns"] = MAX_PILOT_NS + 1
        with self.assertRaisesRegex(ValueError, "30 minutes"):
            build_calibration(self.cases, pilots, self.compiles)

        compiles = deepcopy(self.compiles)
        compiles[0]["cache_hit"] = True
        with self.assertRaisesRegex(ValueError, "compile record"):
            build_calibration(self.cases, self.pilots, compiles)

    def test_reproduction_mode_uses_exact_space_and_memory_bounds(self) -> None:
        calibration = build_calibration(
            self.cases, self.pilots, self.compiles
        )
        baseline = select_reproduction_space(
            calibration,
            free_bytes=10**15,
            worktree_build_bytes=2_000_000_000,
            physical_cores=16,
            available_memory_bytes=4_000_000_000,
        )
        self.assertEqual(baseline["mode"], "retained")
        self.assertEqual(baseline["parallel_workers"], 4)

        streaming = select_reproduction_space(
            calibration,
            free_bytes=baseline["streaming_required_bytes"],
            worktree_build_bytes=2_000_000_000,
            physical_cores=16,
            available_memory_bytes=4_000_000_000,
        )
        self.assertEqual(streaming["mode"], "streaming")
        blocked = select_reproduction_space(
            calibration,
            free_bytes=streaming["streaming_required_bytes"] - 1,
            worktree_build_bytes=2_000_000_000,
            physical_cores=16,
            available_memory_bytes=4_000_000_000,
        )
        self.assertEqual(blocked["mode"], "blocked")
        self.assertFalse(blocked["valid"])


if __name__ == "__main__":
    unittest.main()
