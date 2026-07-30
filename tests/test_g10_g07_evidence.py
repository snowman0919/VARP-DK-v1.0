from __future__ import annotations

import csv
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest

from varp.g07_trace import build_trace, canonical_json, contract_sha256
from varp.generated_contract import Request
from varp.g10_g07_evidence import (
    DEMAND_COLUMNS,
    materialize_g07_evidence,
    validate_g07_evidence,
)


ROOT = Path(__file__).resolve().parents[1]


class G10G07EvidenceTests(unittest.TestCase):
    def fixture(self) -> tempfile.TemporaryDirectory[str]:
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        (root / "backend.json").write_bytes(
            canonical_json({"workload": "attention", "seed": 7})
        )
        trace = build_trace(
            "attention",
            "sequential",
            7,
            contract_sha256(ROOT),
        ).payload
        with (root / "demand_ledger.csv").open(
            "w", encoding="utf-8", newline=""
        ) as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(DEMAND_COLUMNS)
            for request_id, start in enumerate(range(0, len(trace), 40)):
                request = Request.unpack(trace[start : start + 32])
                tag = int.from_bytes(
                    trace[start + 32 : start + 40], "little"
                )
                writer.writerow(
                    [
                        request_id,
                        request_id,
                        1,
                        request.request_id,
                        request.sequence_id,
                        request_id,
                        request.address_bytes,
                        request.length_bytes,
                        request.tile_id,
                        request.stream_id,
                        request.burst_index,
                        request.burst_count,
                        request.operation,
                        request.traffic_class,
                        request.flags,
                        tag,
                    ]
                )
        return temporary

    def test_materialized_trace_replays_to_locked_direct_result(self) -> None:
        temporary = self.fixture()
        self.addCleanup(temporary.cleanup)
        report = materialize_g07_evidence(ROOT, Path(temporary.name))
        self.assertTrue(report["valid"])
        self.assertEqual(report["records"], 9216)
        self.assertEqual(
            report["result_sha256"],
            "99e462f0c303754352766c419feb5129d826f273070ad0ebb00a56db30de304b",
        )
        with self.assertRaisesRegex(ValueError, "already exists"):
            materialize_g07_evidence(ROOT, Path(temporary.name))

    def test_demand_and_artifact_mutations_fail(self) -> None:
        temporary = self.fixture()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        with (root / "demand_ledger.csv").open(
            "r", encoding="utf-8", newline=""
        ) as stream:
            rows = list(csv.reader(stream))
        rows[1][-1] = str(int(rows[1][-1]) + 1)
        with (root / "demand_ledger.csv").open(
            "w", encoding="utf-8", newline=""
        ) as stream:
            csv.writer(stream, lineterminator="\n").writerows(rows)
        with self.assertRaisesRegex(ValueError, "locked G07 trace"):
            materialize_g07_evidence(ROOT, root)

        rows[1][-1] = str(int(rows[1][-1]) - 1)
        with (root / "demand_ledger.csv").open(
            "w", encoding="utf-8", newline=""
        ) as stream:
            csv.writer(stream, lineterminator="\n").writerows(rows)
        materialize_g07_evidence(ROOT, root)
        for name in (
            "request_trace.bin",
            "replay_result.bin",
            "correctness.json",
        ):
            with self.subTest(name=name):
                clone = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, clone)
                shutil.copytree(root, clone, dirs_exist_ok=True)
                path = clone / "g07" / name
                payload = bytearray(path.read_bytes())
                payload[-1] ^= 1
                path.write_bytes(payload)
                with self.assertRaisesRegex(ValueError, "evidence differs"):
                    validate_g07_evidence(ROOT, clone)

        clone = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, clone)
        shutil.copytree(root, clone, dirs_exist_ok=True)
        (clone / "g07" / "extra").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "inventory"):
            validate_g07_evidence(ROOT, clone)

    def test_trace_digest_is_request_bits_plus_payload_tags(self) -> None:
        temporary = self.fixture()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        report = materialize_g07_evidence(ROOT, root)
        self.assertEqual(
            report["trace_sha256"],
            hashlib.sha256(
                (root / "g07" / "request_trace.bin").read_bytes()
            ).hexdigest(),
        )


if __name__ == "__main__":
    unittest.main()
