from copy import deepcopy
from pathlib import Path
import unittest

from varp.g10_calibration import (
    MAX_PILOT_NS,
    PILOT_REQUESTS,
    build_calibration,
    build_calibration_policy,
    calibration_execution_case,
    select_reproduction_space,
    validate_calibration,
    validate_calibration_policy,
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
                    "elaboration_key_sha256": (
                        f"{len(cls.pilots) + 1:x}" * 64
                    ),
                    "compile_ns": len(cls.pilots) + 1,
                    "compile_cache_hit": False,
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

    def test_pilot_policy_locks_three_a_presets_and_crossed_stress(self) -> None:
        policy = build_calibration_policy(ROOT, self.cases)
        self.assertEqual(
            [row["pilot_id"] for row in policy["pilots"]],
            [
                "g10-cal-a-attention-v1",
                "g10-cal-a-lm-head-v1",
                "g10-cal-a-mlp-v1",
                "g10-cal-stress-v1",
            ],
        )
        execution_ids = {row["execution_case_id"] for row in self.cases}
        self.assertTrue(
            all(
                row["pilot_identity_sha256"] not in execution_ids
                and row["scientific_observation"] is False
                for row in policy["pilots"]
            )
        )
        for pilot in policy["pilots"][:3]:
            source = next(
                row
                for row in self.cases
                if row["execution_case_id"]
                == pilot["base_execution_case_id"]
            )
            self.assertEqual(
                pilot["elaboration_key_sha256"],
                source["backend_elaboration_key_sha256"],
            )
        for pilot in policy["pilots"]:
            source = next(
                row
                for row in self.cases
                if row["execution_case_id"]
                == pilot["base_execution_case_id"]
            )
            execution = calibration_execution_case(pilot, source)
            self.assertEqual(
                execution["execution_case_id"],
                pilot["pilot_identity_sha256"],
            )
            self.assertNotIn(
                execution["execution_case_id"],
                execution_ids,
            )
            self.assertEqual(
                execution["execution_identity"]["domain"],
                "varp.g10.calibration-pilot.v1",
            )

        stress = policy["pilots"][3]["resolved_experiment"]
        self.assertEqual(
            stress["architecture"],
            {"structure": "E", "double_buffer_depth": 2},
        )
        self.assertEqual(stress["memory"]["channels"], 4)
        self.assertEqual(stress["memory"]["data_rate_mtps"], 800)
        self.assertEqual(stress["memory"]["queue_depth"], 32)
        self.assertEqual(stress["policies"]["queue"]["name"], "priority")
        self.assertEqual(
            stress["policies"]["mapping"]["name"], "bank_aware"
        )
        self.assertEqual(
            stress["policies"]["prefetch"],
            {
                "name": "fixed_distance",
                "api_version": "1.0.0",
                "implementation_version": "1.0.0",
                "params": {"distance_tiles": 8},
            },
        )
        self.assertEqual(
            {
                name: stress["links"][name]
                for name in (
                    "count",
                    "width_bits",
                    "fixed_latency_cycles",
                    "fifo_depth",
                    "credit_depth",
                )
            },
            {
                "count": 4,
                "width_bits": 32,
                "fixed_latency_cycles": 8,
                "fifo_depth": 2,
                "credit_depth": 2,
            },
        )
        self.assertEqual(
            stress["consumer"]["bytes_per_main_cycle_numerator"], 3
        )
        self.assertEqual(
            stress["consumer"]["bytes_per_main_cycle_denominator"], 2
        )
        self.assertEqual(stress["clocks"]["link"]["period_fs"], 20_000_000)
        validate_calibration_policy(ROOT, self.cases, policy)

        changed = deepcopy(policy)
        changed["pilots"][3]["resolved_experiment"]["links"][
            "width_bits"
        ] = 64
        with self.assertRaisesRegex(ValueError, "pilot policy"):
            validate_calibration_policy(ROOT, self.cases, changed)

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
