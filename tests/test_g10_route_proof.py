from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from varp.g10_route_proof import derive_route_proof
from tests.test_g10_raw_evidence import RawEvidenceFixture


class G10RouteProofTests(unittest.TestCase):
    def execution_case(self) -> dict:
        return {
            "execution_case_id": "1" * 64,
            "backend_elaboration_key": {"topology": "direct"},
            "resolved_execution_config": {
                "experiment": {
                    "architecture": {
                        "structure": "A",
                        "double_buffer_depth": 0,
                    },
                    "links": {"count": 0},
                    "policies": {"prefetch": {"name": "none"}},
                }
            },
        }

    def test_direct_route_has_no_fabricated_link_stage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            RawEvidenceFixture(root)
            proof = derive_route_proof(root, self.execution_case())
        self.assertTrue(proof["valid"])
        self.assertEqual(proof["request_count"], 1)
        route = proof["routes"][0]
        self.assertIsNone(route["request_lane"])
        self.assertIsNone(route["return_lane"])
        self.assertEqual(route["internal_bursts"], 1)
        self.assertEqual(route["native_transactions"], 2)
        self.assertNotIn("request_link", route["stages"])
        self.assertNotIn("return_link", route["stages"])

    def test_missing_or_fabricated_route_stage_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = RawEvidenceFixture(root)
            fixture.write("consumer_events.csv", [])
            with self.assertRaisesRegex(ValueError, "cardinality"):
                derive_route_proof(root, self.execution_case())

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = RawEvidenceFixture(root)
            schema = fixture.schemas["link_events.csv"]["columns"]
            row = {name: 0 for name in schema}
            row.update(
                {
                    "event": "debit",
                    "epoch": 1,
                    "request_id": 0,
                    "sequence_id": 0,
                    "transport_ordinal": 0,
                    "payload_bytes": 128,
                    "wire_bytes": 128,
                    "beat_count": 1,
                    "link_count": 1,
                    "link_width_bits": 128,
                    "fixed_latency_cycles": 1,
                    "fifo_depth": 2,
                    "credit_depth": 1,
                    "credit_return_cycles": 1,
                    "run_phase": 4,
                }
            )
            fixture.write(
                "link_events.csv", [[row[name] for name in schema]]
            )
            with self.assertRaisesRegex(ValueError, "topology"):
                derive_route_proof(root, deepcopy(self.execution_case()))


if __name__ == "__main__":
    unittest.main()
