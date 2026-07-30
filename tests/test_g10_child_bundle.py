from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from varp.g10_child_bundle import (
    AUXILIARY_LEDGERS,
    PRODUCTION_LEDGERS,
    REQUIRED_SINGLETON_ROLES,
    materialize_full_child,
    validate_full_child,
)
from varp.g10_execution import build_successor_plan
from varp.g10_metrics import load_and_validate
from varp.g10_raw_evidence import validate_raw_evidence
from tests.test_g10_raw_evidence import RawEvidenceFixture


ROOT = Path(__file__).resolve().parents[1]


class G10ChildBundleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        plan = build_successor_plan(ROOT, "b" * 64, "c" * 64)
        cls.execution_case = next(
            row
            for row in plan["cases"]
            if (
                row["resolved_execution_config"]["original"]["family"],
                row["resolved_execution_config"]["original"]["level"],
                row["resolved_execution_config"]["original"]["workload"],
                row["resolved_execution_config"]["original"]["seed"],
                row["resolved_execution_config"]["original"]["repetition"],
            )
            == ("S", "A", "attention", 7, 0)
        )

    def fixture(
        self,
    ) -> tuple[
        tempfile.TemporaryDirectory[str],
        Path,
        list[tuple[str, Path, str]],
    ]:
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        staging = root / "staging"
        sources = root / "sources"
        staging.mkdir()
        sources.mkdir()
        for name in PRODUCTION_LEDGERS | AUXILIARY_LEDGERS | {"backend.json"}:
            (staging / name).write_bytes(f"{name}\n".encode("ascii"))
        (staging / "g07").mkdir()
        (staging / "g07" / "fixture").write_bytes(b"g07\n")
        artifacts = []
        for role in sorted(REQUIRED_SINGLETON_ROLES):
            source = sources / role
            source.write_bytes(f"{role}\n".encode("ascii"))
            artifacts.append((f"provenance/{role}", source, role))
        trace = sources / "command_trace"
        trace.write_bytes(b"trace\n")
        artifacts.append(("dram/channel_0.trace", trace, "command_trace"))
        return temporary, staging, artifacts

    def rows(self) -> list[dict]:
        case = self.execution_case
        registry = load_and_validate(ROOT)
        names = sorted(
            {
                *registry["inherited"]["definitions"],
                *registry["additions"]["definitions"],
            }
        )
        return [
            {
                "schema_version": "varp.g10.metric-row.v1",
                "execution_case_id": case["execution_case_id"],
                "original_case_id": case["original_case_id"],
                "repetition": 0,
                "seed": 7,
                "metric_name": name,
                "scope": "run",
                "scope_id": None,
                "traffic_class": None,
                "value_kind": "integer",
                "integer_value": index,
                "numerator": None,
                "denominator": None,
                "decimal": None,
                "unit": "count",
                "evidence_type": "cosim_derived",
                "valid": True,
                "reason": None,
            }
            for index, name in enumerate(names)
        ]

    def report(self) -> dict:
        return {
            "channels": 1,
            "normalized_profile_sha256": "d" * 64,
            "metric_counters": {"measurement_main_cycles": 4},
            "factor_proof": {"family": "S", "valid": True},
            "route_proof": {"request_count": 1, "valid": True},
            "g07_replay": {"records": 1, "valid": True},
        }

    def test_materializes_and_revalidates_exact_full_inventory(self) -> None:
        temporary, staging, artifacts = self.fixture()
        self.addCleanup(temporary.cleanup)
        destination = Path(temporary.name) / "full"
        with (
            patch(
                "varp.g10_child_bundle.validate_raw_evidence_for_case",
                return_value=self.report(),
            ),
            patch(
                "varp.g10_child_bundle.derive_child_metrics",
                return_value=self.rows(),
            ),
        ):
            result = materialize_full_child(
                ROOT,
                staging,
                destination,
                self.execution_case,
                artifacts,
            )
            self.assertEqual(result["status"], "succeeded_full")
            self.assertEqual(result["metric_names"], 56)
            (destination / "extra").write_bytes(b"forged")
            with self.assertRaisesRegex(ValueError, "top-level inventory"):
                validate_full_child(
                    ROOT, destination, self.execution_case
                )

    def test_simulator_digest_and_role_cardinality_are_enforced(self) -> None:
        temporary, staging, artifacts = self.fixture()
        self.addCleanup(temporary.cleanup)
        destination = Path(temporary.name) / "full"
        with (
            patch(
                "varp.g10_child_bundle.validate_raw_evidence_for_case",
                return_value=self.report(),
            ),
            patch(
                "varp.g10_child_bundle.derive_child_metrics",
                return_value=self.rows(),
            ),
        ):
            materialize_full_child(
                ROOT,
                staging,
                destination,
                self.execution_case,
                artifacts,
            )
            target = (
                destination
                / "simulator/files/provenance/generated_verilog"
            )
            target.write_bytes(b"changed\n")
            with self.assertRaisesRegex(ValueError, "digest"):
                validate_full_child(
                    ROOT, destination, self.execution_case
                )

    def test_invalid_staging_is_never_published(self) -> None:
        temporary, staging, artifacts = self.fixture()
        self.addCleanup(temporary.cleanup)
        destination = Path(temporary.name) / "full"
        artifacts = [
            artifact
            for artifact in artifacts
            if artifact[2] != "generated_verilog"
        ]
        with (
            patch(
                "varp.g10_child_bundle.validate_raw_evidence_for_case",
                return_value=self.report(),
            ),
            patch(
                "varp.g10_child_bundle.derive_child_metrics",
                return_value=self.rows(),
            ),
        ):
            with self.assertRaisesRegex(ValueError, "singleton role"):
                materialize_full_child(
                    ROOT,
                    staging,
                    destination,
                    self.execution_case,
                    artifacts,
                )
        self.assertFalse(destination.exists())

    def test_raw_validator_reads_archived_auxiliary_ledgers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            RawEvidenceFixture(root)
            archived = root / "simulator/files/raw"
            archived.mkdir(parents=True)
            for name in AUXILIARY_LEDGERS:
                shutil.move(root / name, archived / name)
            report = validate_raw_evidence(ROOT, root)
            self.assertTrue(report["valid"])
            shutil.copyfile(
                archived / "occupancy_events.csv",
                root / "occupancy_events.csv",
            )
            with self.assertRaisesRegex(ValueError, "duplicate"):
                validate_raw_evidence(ROOT, root)


if __name__ == "__main__":
    unittest.main()
