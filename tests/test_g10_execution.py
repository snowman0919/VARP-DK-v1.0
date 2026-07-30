from copy import deepcopy
from collections import Counter
import hashlib
from pathlib import Path
import tempfile
import unittest

from varp.g10_execution import (
    build_config_consumption,
    build_successor_plan,
    native_runtime_command,
    original_to_execution_csv,
    validate_resolved_execution_config,
    validate_config_consumption,
    validate_runtime_key,
    validate_successor_plan,
    validate_successor_plan_against_root,
)
from varp.g10_profiles import derive_channel_profile
from varp.workbench_support import canonical_json


ROOT = Path(__file__).resolve().parents[1]
LOCK_SHA = "b" * 64
SOURCE_SHA = "c" * 64


class G10ExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.plan = build_successor_plan(ROOT, LOCK_SHA, SOURCE_SHA)

    def row(
        self,
        family: str,
        level: str,
        *,
        workload: str = "attention",
        seed: int = 7,
        repetition: int = 0,
    ) -> dict:
        return next(
            row
            for row in self.plan["cases"]
            if (
                row["resolved_execution_config"]["original"]["family"],
                row["resolved_execution_config"]["original"]["level"],
                row["resolved_execution_config"]["original"]["workload"],
                row["resolved_execution_config"]["original"]["seed"],
                row["resolved_execution_config"]["original"]["repetition"],
            )
            == (family, level, workload, seed, repetition)
        )

    def test_successor_plan_is_a_bijection_over_all_original_cases(self) -> None:
        self.assertEqual(len(self.plan["cases"]), 990)
        self.assertEqual(
            len(
                {
                    row["original_case_id"]
                    for row in self.plan["cases"]
                }
            ),
            990,
        )
        self.assertEqual(
            len(
                {
                    row["execution_case_id"]
                    for row in self.plan["cases"]
                }
            ),
            990,
        )
        self.assertEqual(
            Counter(row["source_kind"] for row in self.plan["cases"]),
            {"attempted_input": 135, "resolved_config": 855},
        )

    def test_historical_invalid_inputs_transform_without_relabeling(self) -> None:
        rate = self.row("R", "800")
        mapping = self.row("M", "bank_aware")
        fixed = self.row("P", "fixed_distance:8")
        self.assertEqual(rate["source_kind"], "attempted_input")
        self.assertEqual(mapping["source_kind"], "attempted_input")
        self.assertEqual(fixed["source_kind"], "attempted_input")
        self.assertEqual(
            rate["resolved_execution_config"]["experiment"]["memory"][
                "data_rate_mtps"
            ],
            800,
        )
        self.assertEqual(
            mapping["backend_elaboration_key"]["mapping"]["name"],
            "bank_aware",
        )
        self.assertEqual(
            fixed["backend_elaboration_key"]["prefetch"]["name"],
            "fixed_distance",
        )
        self.assertEqual(
            fixed["backend_elaboration_key"]["prefetch"]["params"][
                "distance_tiles"
            ],
            8,
        )

    def test_every_rate_uses_the_matched_geometry_profile_atomically(self) -> None:
        rates = Counter(
            row["resolved_execution_config"]["experiment"]["memory"][
                "data_rate_mtps"
            ]
            for row in self.plan["cases"]
        )
        self.assertEqual(
            rates, {800: 15, 1066: 15, 1333: 15, 1600: 945}
        )
        for level, period in (
            ("800", 2_500_000),
            ("1066", 1_875_000),
            ("1333", 1_500_000),
            ("1600", 1_250_000),
        ):
            with self.subTest(level=level):
                config = self.row("R", level)[
                    "resolved_execution_config"
                ]
                memory = config["experiment"]["memory"]
                self.assertEqual(
                    memory["geometry"],
                    {
                        "ranks": 2,
                        "banks": 8,
                        "rows": 65_536,
                        "columns": 1_024,
                    },
                )
                self.assertEqual(
                    config["experiment"]["clocks"]["dram"]["period_fs"],
                    period,
                )
                self.assertEqual(
                    memory["config_sha256"],
                    config["dram_profile"]["derived_sha256"],
                )

    def test_compile_reuse_does_not_alias_runtime_observations(self) -> None:
        rows = [
            self.row("QD", "8", seed=seed, repetition=repetition)
            for seed in (7, 19, 43)
            for repetition in range(5)
        ]
        self.assertEqual(
            len(
                {
                    row["backend_elaboration_key_sha256"]
                    for row in rows
                }
            ),
            1,
        )
        self.assertEqual(
            len({row["backend_runtime_key_sha256"] for row in rows}),
            15,
        )
        self.assertEqual(
            len({row["execution_case_id"] for row in rows}), 15
        )
        self.assertEqual(
            len(
                {
                    row["backend_elaboration_key_sha256"]
                    for row in self.plan["cases"]
                }
            ),
            47,
        )
        self.assertEqual(
            len(
                {
                    row["backend_runtime_key_sha256"]
                    for row in self.plan["cases"]
                }
            ),
            990,
        )

    def test_lock_identity_changes_only_successor_execution_identity(self) -> None:
        changed = build_successor_plan(ROOT, "d" * 64, SOURCE_SHA)
        first = self.plan["cases"][0]
        second = changed["cases"][0]
        self.assertEqual(
            first["resolved_execution_config_sha256"],
            second["resolved_execution_config_sha256"],
        )
        self.assertEqual(
            first["backend_elaboration_key_sha256"],
            second["backend_elaboration_key_sha256"],
        )
        self.assertEqual(
            first["backend_runtime_key_sha256"],
            second["backend_runtime_key_sha256"],
        )
        self.assertNotEqual(
            first["execution_case_id"], second["execution_case_id"]
        )

    def test_closed_boundaries_reject_profile_and_cross_binding_tampering(
        self,
    ) -> None:
        config = deepcopy(
            self.row("R", "1333")["resolved_execution_config"]
        )
        config["experiment"]["memory"]["geometry"]["rows"] = 16_384
        with self.assertRaisesRegex(ValueError, "profile|atomic"):
            validate_resolved_execution_config(ROOT, config)

        runtime = deepcopy(
            self.plan["cases"][0]["backend_runtime_key"]
        )
        runtime["repetition"] = True
        with self.assertRaisesRegex(ValueError, "runtime"):
            validate_runtime_key(runtime)

        plan = deepcopy(self.plan)
        plan["cases"][0]["backend_runtime_key"][
            "original_case_id"
        ] = "f" * 64
        plan["cases"][0]["backend_runtime_key_sha256"] = hashlib.sha256(
            canonical_json(plan["cases"][0]["backend_runtime_key"])
        ).hexdigest()
        with self.assertRaisesRegex(
            ValueError, "digest|cross-binding|identity"
        ):
            validate_successor_plan(plan)

        plan = deepcopy(self.plan)
        plan["cases"][0]["resolved_execution_config"]["experiment"][
            "consumer"
        ]["bytes_per_main_cycle_numerator"] = 48
        with self.assertRaisesRegex(ValueError, "digest|transform"):
            validate_successor_plan_against_root(ROOT, plan)

    def test_original_to_execution_csv_is_exact_ordered_lf_text(self) -> None:
        payload = original_to_execution_csv(self.plan)
        self.assertNotIn(b"\r", payload)
        self.assertTrue(payload.endswith(b"\n"))
        lines = payload.decode("utf-8").splitlines()
        self.assertEqual(
            lines[0],
            (
                "original_order_ordinal,original_case_id,source_kind,"
                "resolved_execution_config_sha256,"
                "backend_elaboration_key_sha256,"
                "backend_runtime_key_sha256,execution_case_id"
            ),
        )
        self.assertEqual(len(lines), 991)
        self.assertTrue(lines[1].startswith("0,"))
        self.assertTrue(lines[-1].startswith("989,"))

    def test_native_command_binds_one_fresh_physical_observation(self) -> None:
        row = self.row("R", "800", seed=19, repetition=4)
        profile = row["resolved_execution_config"]["dram_profile"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "varp_g10_cosim"
            executable.write_bytes(b"fixture")
            executable.chmod(0o700)
            derived = root / "profile.ini"
            derive_channel_profile(
                ROOT,
                derived,
                profile["rate_mtps"],
                profile["channels"],
            )
            evidence = root / "evidence"
            output = root / "dramsim"
            evidence.mkdir()
            output.mkdir()
            command = native_runtime_command(
                row, executable, derived, evidence, output
            )
            pairs = dict(
                zip(command[1::2], command[2::2], strict=True)
            )
            self.assertEqual(
                pairs["--execution-case-id"],
                row["execution_case_id"],
            )
            self.assertEqual(
                pairs["--runtime-key-sha256"],
                row["backend_runtime_key_sha256"],
            )
            self.assertEqual(pairs["--repetition"], "4")
            self.assertEqual(pairs["--seed"], "19")
            self.assertEqual(pairs["--profile-rate"], "800")
            self.assertEqual(
                pairs["--summary"], str(evidence / "backend.json")
            )
            (output / "shared-state").write_text(
                "not empty\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "empty"):
                native_runtime_command(
                    row, executable, derived, evidence, output
                )

    def test_config_consumption_accounts_for_every_leaf_once(self) -> None:
        direct = self.row("S", "A")
        linked = self.row("S", "D")
        direct_proof = build_config_consumption(direct)
        linked_proof = build_config_consumption(linked)
        direct_entries = {
            entry["path"]: entry for entry in direct_proof["entries"]
        }
        linked_entries = {
            entry["path"]: entry for entry in linked_proof["entries"]
        }
        self.assertEqual(
            len(direct_entries), len(direct_proof["entries"])
        )
        self.assertEqual(
            direct_entries["$.experiment.links.width_bits"]["status"],
            "inapplicable",
        )
        self.assertEqual(
            direct_entries["$.experiment.links.width_bits"]["reason"],
            "link_inapplicable",
        )
        self.assertEqual(
            direct_entries["$.experiment.links.count"]["consumer"],
            "rtl_elaboration",
        )
        self.assertEqual(
            linked_entries["$.experiment.links.width_bits"]["status"],
            "consumed",
        )
        self.assertEqual(
            linked_entries["$.dram_profile.timing_cycles.CL"][
                "consumer"
            ],
            "native_runtime",
        )

        changed = deepcopy(direct_proof)
        changed["entries"][0]["path"] = "$.forged"
        with self.assertRaisesRegex(ValueError, "leaf"):
            validate_config_consumption(direct, changed)


if __name__ == "__main__":
    unittest.main()
