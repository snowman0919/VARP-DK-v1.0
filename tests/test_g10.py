"""G10 matrix expansion and semantic evidence validation tests."""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from varp.g08 import _all_regular_files
from varp.plugins.registry import PluginRegistry
from varp.g10 import (
    BASE_FILE_SHA256,
    CONTRACT_FILE_SHA256,
    _case_csv,
    _json_digest,
    _manager_recover,
    _manager_lock,
    _operations_probe,
    _ProbeInterrupted,
    _probe_failpoint_phase,
    _probe_reconcile_interrupted,
    _snapshot,
    _terminal_failure_probe,
    _verify_case,
    _verify_digest_record,
    _verify_probe,
    _verify_state,
    _verify_subplans,
    _write_recursive_checksums,
    _write_case,
    expand_cases,
)
from varp.workbench_support import (
    sha256_file,
    strict_json_bytes,
    write_atomic,
    write_canonical,
)


ROOT = Path(__file__).resolve().parents[1]


class G10MatrixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.spec, cls.cases = expand_cases(ROOT)

    def test_exact_expansion_and_dispositions(self) -> None:
        self.assertEqual(len(self.spec["levels"]), 56)
        self.assertEqual(len(self.spec["cells"]), 66)
        self.assertEqual(len(self.cases), 990)
        self.assertEqual(len({row["case_id"] for row in self.cases}), 990)
        self.assertEqual(
            sum(row["status"] == "invalid_config" for row in self.cases),
            135,
        )
        self.assertEqual(
            sum(row["status"] == "unsupported_backend" for row in self.cases),
            855,
        )
        invalid = {
            (row["family"], row["level"], row["error_code"])
            for row in self.cases
            if row["status"] == "invalid_config"
        }
        self.assertEqual(
            invalid,
            {
                ("R", "800", "CONFIG_SCHEMA"),
                ("R", "1066", "CONFIG_SCHEMA"),
                ("M", "output_partition", "CONFIG_PLUGIN"),
                ("M", "lane_affine", "CONFIG_PLUGIN"),
                ("M", "bank_aware", "CONFIG_PLUGIN"),
                ("P", "fixed_distance:2", "CONFIG_PLUGIN"),
                ("P", "fixed_distance:4", "CONFIG_PLUGIN"),
                ("P", "fixed_distance:8", "CONFIG_PLUGIN"),
                ("P", "adaptive_threshold", "CONFIG_PLUGIN"),
            },
        )

    def test_historical_plugin_snapshot_is_separate_from_live_registry(
        self,
    ) -> None:
        registry = PluginRegistry.discover(ROOT / "plugins")
        for kind, name in (
            ("mapping", "output_partition"),
            ("mapping", "lane_affine"),
            ("mapping", "bank_aware"),
            ("prefetch", "fixed_distance"),
            ("prefetch", "adaptive_threshold"),
        ):
            self.assertIn((kind, name), registry.keys())
        repeated_spec, repeated_cases = expand_cases(ROOT)
        self.assertEqual(
            _json_digest(repeated_spec), _json_digest(self.spec)
        )
        self.assertEqual(
            [_json_digest(row) for row in repeated_cases],
            [_json_digest(row) for row in self.cases],
        )

    def test_atomic_presets_and_locked_base(self) -> None:
        self.assertEqual(sha256_file(ROOT / "configs/experiments/g10_base.json"), BASE_FILE_SHA256)
        self.assertEqual(
            sha256_file(
                ROOT / "docs/decisions/G10_experiment_matrix_contract.md"
            ),
            CONTRACT_FILE_SHA256,
        )
        direct = {
            row["level"]: row
            for row in self.cases
            if row["family"] == "C"
            and row["seed"] == 7
            and row["repetition"] == 0
        }
        self.assertEqual(
            (
                direct["1"]["resolved_config"]["architecture"]["structure"],
                direct["1"]["resolved_config"]["memory"]["channels"],
                direct["1"]["resolved_config"]["links"]["count"],
            ),
            ("A", 1, 0),
        )
        self.assertEqual(
            (
                direct["4"]["resolved_config"]["architecture"]["structure"],
                direct["4"]["resolved_config"]["memory"]["channels"],
                direct["4"]["resolved_config"]["links"]["count"],
            ),
            ("B", 4, 0),
        )
        rate = next(
            row
            for row in self.cases
            if row["family"] == "R"
            and row["level"] == "1333"
            and row["seed"] == 7
            and row["repetition"] == 0
        )
        self.assertEqual(rate["resolved_config"]["memory"]["geometry"]["rows"], 16_384)
        self.assertEqual(rate["resolved_config"]["clocks"]["dram"]["period_fs"], 1_500_000)

    def test_case_semantics_reject_rechecksummed_payload_tamper(self) -> None:
        case = self.cases[0]
        with tempfile.TemporaryDirectory() as room:
            bundle = Path(room)
            _write_case(bundle, case)
            observed = next(csv.DictReader(io.StringIO(_case_csv([case]).decode())))
            attempt = _verify_case(bundle, case, observed)
            _verify_digest_record(attempt, "test attempt")
            payload = bundle / "cases" / case["case_id"] / "attempts/00000000/unsupported.json"
            value = strict_json_bytes(payload.read_bytes())
            value["reason"] = "tampered but rechecksummed"
            write_canonical(payload, value)
            attempt_root = payload.parent
            artifact = strict_json_bytes((attempt_root / "artifact_manifest.json").read_bytes())
            artifact["payload_sha256"] = sha256_file(payload)
            write_canonical(attempt_root / "artifact_manifest.json", artifact)
            _write_recursive_checksums(attempt_root)
            with self.assertRaisesRegex(ValueError, "terminal payload"):
                _verify_case(bundle, case, observed)

    def test_subplan_and_state_semantics_reject_rechecksummed_tamper(self) -> None:
        with tempfile.TemporaryDirectory() as room:
            bundle = Path(room)
            (bundle / "subplans").mkdir()
            spec_sha = _json_digest(self.spec)
            for index, start in enumerate(range(0, 990, 198)):
                name = f"subplan-{index:02d}"
                root = bundle / "subplans" / name
                root.mkdir()
                ids = [
                    row["case_id"]
                    for row in self.cases[start : start + 198]
                ]
                write_canonical(
                    root / "plan.json",
                    {
                        "schema_version": "varp.g10.subplan.v1",
                        "subplan_id": name,
                        "matrix_spec_sha256": spec_sha,
                        "first_ordinal": start,
                        "case_ids": ids,
                    },
                )
                write_atomic(
                    root / "cases.sha256",
                    "".join(f"{case_id}\n" for case_id in ids).encode(),
                )
            _verify_subplans(bundle, self.cases, spec_sha)
            plan = strict_json_bytes(
                (bundle / "subplans/subplan-00/plan.json").read_bytes()
            )
            plan["first_ordinal"] = 1
            write_canonical(bundle / "subplans/subplan-00/plan.json", plan)
            with self.assertRaisesRegex(ValueError, "plan mismatch"):
                _verify_subplans(bundle, self.cases, spec_sha)

            attempts = []
            for case in self.cases:
                record = {
                    "schema_version": "varp.g10.attempt.v1",
                    "case_id": case["case_id"],
                    "logical_attempt": 0,
                    "physical_reservation": None,
                    "status": case["status"],
                    "error_code": case["error_code"] or None,
                    "payload": "error.json" if case["status"] == "invalid_config" else "unsupported.json",
                    "previous_digest": None,
                }
                record["digest"] = _json_digest(record)
                attempts.append(record)
            manifest_sha = "a" * 64
            subplans_sha = "b" * 64
            _snapshot(
                bundle,
                0,
                self.cases,
                attempts,
                manifest_sha,
                subplans_sha,
                pending=True,
            )
            _verify_state(
                bundle,
                0,
                self.cases,
                attempts,
                manifest_sha,
                subplans_sha,
            )
            summary_path = bundle / "states/00000000/summary.json"
            summary = strict_json_bytes(summary_path.read_bytes())
            summary["pending"] = 989
            write_canonical(summary_path, summary)
            _write_recursive_checksums(summary_path.parent)
            with self.assertRaisesRegex(ValueError, "summary mismatch"):
                _verify_state(
                    bundle,
                    0,
                    self.cases,
                    attempts,
                    manifest_sha,
                    subplans_sha,
                )

    def test_probe_semantics_reject_rechecksummed_tamper(self) -> None:
        def reference_fixture(
            root: Path, target: Path, run_id: str
        ) -> list[dict[str, object]]:
            target.mkdir(parents=True)
            names = (
                "manifest.json",
                "config.resolved.json",
                "correctness.json",
                "config.input.json",
                "counters.json",
                "events.jsonl",
                "metrics.csv",
                "raw_events.csv",
                "report.md",
                "request.trace.bin",
                "result.i32le.bin",
            )
            for name in names:
                write_atomic(target / name, f"{run_id}:{name}\n".encode())
            _write_recursive_checksums(target)
            return [
                {
                    "path": relative,
                    "byte_count": (target / relative).stat().st_size,
                    "sha256": sha256_file(target / relative),
                }
                for relative in _all_regular_files(target)
            ]

        with tempfile.TemporaryDirectory() as room:
            root = Path(room) / "project"
            output = Path(room) / "bundle"
            root.mkdir()
            output.mkdir()
            with patch("varp.g10._reference_fixture", reference_fixture):
                _operations_probe(root, output)
            probe = output / "operations_probe"
            _verify_probe(probe)
            state_path = probe / "states/00000000/state.json"
            state = strict_json_bytes(state_path.read_bytes())
            state["status"] = "succeeded_reference"
            write_canonical(state_path, state)
            _write_recursive_checksums(state_path.parent)
            _write_recursive_checksums(probe)
            with self.assertRaisesRegex(ValueError, "probe state mismatch"):
                _verify_probe(probe)
            state["status"] = "running"
            write_canonical(state_path, state)
            _write_recursive_checksums(state_path.parent)
            counters = (
                probe
                / "terminal_failure/attempts/00000000"
                / "failure/counters.partial.json"
            )
            value = strict_json_bytes(counters.read_bytes())
            value["outstanding"] = 2
            write_canonical(counters, value)
            payload_root = counters.parent
            payload_digest = _json_digest(
                [
                    {
                        "path": relative,
                        "sha256": sha256_file(payload_root / relative),
                    }
                    for relative in _all_regular_files(payload_root)
                ]
            )
            attempt_root = payload_root.parent
            artifact = strict_json_bytes(
                (attempt_root / "artifact_manifest.json").read_bytes()
            )
            artifact["payload_sha256"] = payload_digest
            write_canonical(attempt_root / "artifact_manifest.json", artifact)
            _write_recursive_checksums(attempt_root)
            failure_root = probe / "terminal_failure"
            failure = strict_json_bytes(
                (failure_root / "failure.json").read_bytes()
            )
            failure["failure_payload_digest"] = payload_digest
            write_canonical(failure_root / "failure.json", failure)
            _write_recursive_checksums(failure_root)
            _write_recursive_checksums(probe)
            with self.assertRaisesRegex(
                ValueError, "terminal payload mismatch"
            ):
                _verify_probe(probe)

    def test_failpoint_and_resume_are_separate_durable_phases(self) -> None:
        with tempfile.TemporaryDirectory() as room:
            probe = Path(room) / "probe"
            (probe / "states").mkdir(parents=True)
            (probe / "attempts").mkdir()
            with self.assertRaises(_ProbeInterrupted):
                _probe_failpoint_phase(probe)
            reservation = probe / ".reservations/00000000.json"
            self.assertTrue(reservation.is_file())
            self.assertFalse((probe / "attempts/00000000").exists())
            self.assertEqual(
                strict_json_bytes(
                    (probe / "states/00000000/state.json").read_bytes()
                )["status"],
                "running",
            )
            record = _probe_reconcile_interrupted(probe)
            self.assertEqual(record["status"], "process_interrupted")
            self.assertFalse((probe / ".reservations").exists())
            self.assertTrue(
                (probe / "attempts/00000000/checksums.sha256").is_file()
            )

    def test_recovery_closes_publish_and_staging_crash_windows(self) -> None:
        with tempfile.TemporaryDirectory() as room:
            root = Path(room)
            source = root / "source"
            (source / "states").mkdir(parents=True)
            (source / "attempts").mkdir()
            with self.assertRaises(_ProbeInterrupted):
                _probe_failpoint_phase(source)
            record = _probe_reconcile_interrupted(source)

            # Crash after atomic publication but before reservation cleanup.
            reservation_root = source / ".reservations"
            reservation_root.mkdir()
            write_canonical(
                reservation_root / "00000000.json",
                {
                    "schema_version": "varp.g10.reservation.v1",
                    "logical_attempt": 0,
                    "physical_reservation": "00000000",
                    "previous_digest": None,
                    "resume_context_sha256": "0" * 64,
                },
            )
            status, recovered = _manager_recover(source / "attempts")
            self.assertEqual(status, "published")
            self.assertEqual(recovered, record)
            self.assertFalse(reservation_root.exists())

            # Crash with a valid closed staging attempt and durable marker.
            target = root / "target"
            (target / "states").mkdir(parents=True)
            (target / "attempts").mkdir()
            with self.assertRaises(_ProbeInterrupted):
                _probe_failpoint_phase(target)
            shutil.copytree(
                source / "attempts/00000000",
                target / "attempts/.00000000.staging",
            )
            status, recovered = _manager_recover(target / "attempts")
            self.assertEqual(status, "published")
            self.assertEqual(recovered, record)
            self.assertTrue((target / "attempts/00000000").is_dir())
            self.assertFalse((target / ".reservations").exists())

            # Empty journals and invalid staging are deterministically cleaned.
            empty = root / "empty"
            (empty / "attempts").mkdir(parents=True)
            (empty / ".reservations").mkdir()
            self.assertEqual(
                _manager_recover(empty / "attempts"), ("none", None)
            )
            self.assertFalse((empty / ".reservations").exists())

            partial = root / "partial"
            (partial / "states").mkdir(parents=True)
            (partial / "attempts").mkdir()
            with self.assertRaises(_ProbeInterrupted):
                _probe_failpoint_phase(partial)
            staging = partial / "attempts/.00000000.staging"
            staging.mkdir()
            write_atomic(staging / "partial.log", b"incomplete\n")
            status, reservation = _manager_recover(
                partial / "attempts"
            )
            self.assertEqual(status, "reserved")
            self.assertEqual(reservation["logical_attempt"], 0)
            self.assertFalse(staging.exists())
            self.assertTrue(
                (partial / ".reservations/00000000.json").is_file()
            )
            _probe_reconcile_interrupted(partial)
            self.assertTrue(
                (partial / "attempts/00000000").is_dir()
            )

    def test_recovery_preserves_retained_failure_exactly_once(self) -> None:
        with tempfile.TemporaryDirectory() as room:
            failure = Path(room) / "terminal_failure"
            _terminal_failure_probe(failure)
            attempt = failure / "attempts/00000000"
            before = {
                relative: sha256_file(attempt / relative)
                for relative in _all_regular_files(attempt)
            }
            record = strict_json_bytes(
                (attempt / "attempt.json").read_bytes()
            )
            reservation_root = failure / ".reservations"
            reservation_root.mkdir()
            write_canonical(
                reservation_root / "00000000.json",
                {
                    "schema_version": "varp.g10.reservation.v1",
                    "logical_attempt": 0,
                    "physical_reservation": "00000000",
                    "previous_digest": None,
                    "resume_context_sha256": "0" * 64,
                },
            )
            status, recovered = _manager_recover(failure / "attempts")
            self.assertEqual(status, "published")
            self.assertEqual(recovered, record)
            self.assertEqual(
                before,
                {
                    relative: sha256_file(attempt / relative)
                    for relative in _all_regular_files(attempt)
                },
            )
            self.assertFalse(reservation_root.exists())
            self.assertEqual(
                _manager_recover(failure / "attempts"), ("none", None)
            )

    def test_recovery_rejects_resume_context_mismatch_first(self) -> None:
        with tempfile.TemporaryDirectory() as room:
            probe = Path(room) / "probe"
            (probe / "states").mkdir(parents=True)
            (probe / "attempts").mkdir()
            with self.assertRaises(_ProbeInterrupted):
                _probe_failpoint_phase(probe)
            marker = probe / ".reservations/00000000.json"
            value = strict_json_bytes(marker.read_bytes())
            value["resume_context_sha256"] = "1" * 64
            write_canonical(marker, value)
            with self.assertRaisesRegex(ValueError, "resume context"):
                _manager_recover(probe / "attempts")
            self.assertTrue(marker.is_file())
            self.assertFalse((probe / "attempts/00000000").exists())

    def test_manager_lock_inode_is_stable_and_publication_is_absent_only(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as room:
            requested = Path(room) / "ephemeral.lock"
            key = hashlib.sha256(
                str(requested.resolve()).encode()
            ).hexdigest()
            stable = (
                Path(tempfile.gettempdir())
                / "varp-g10-manager-locks"
                / f"{key}.lock"
            )
            with _manager_lock(requested):
                first_inode = stable.stat().st_ino
                self.assertFalse(requested.exists())
            with _manager_lock(requested):
                self.assertEqual(stable.stat().st_ino, first_inode)
            source = (ROOT / "src/varp/g10.py").read_text(encoding="utf-8")
            self.assertIn("shutil.copytree(source / output, staging)", source)
            self.assertIn("rename_absent(staging, target)", source)
            self.assertNotIn("shutil.copytree(source / output, target)", source)


if __name__ == "__main__":
    unittest.main()
