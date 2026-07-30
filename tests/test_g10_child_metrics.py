from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from varp.g10_child_metrics import (
    _channel_counts,
    _native_reorder_latencies,
    _prefetch_metrics,
    _prefetch_pressure,
    _queue_waits,
    _request_latencies,
    derive_child_metrics,
)
from varp.g10_raw_evidence import validate_raw_evidence
from tests.test_g10_raw_evidence import RawEvidenceFixture


ROOT = Path(__file__).resolve().parents[1]


class G10ChildMetricTests(unittest.TestCase):
    def test_request_and_queue_populations_use_exact_integer_cycles(
        self,
    ) -> None:
        demands = [
            {"request_id": "0", "main_cycle": "2"},
            {"request_id": "1", "main_cycle": "5"},
        ]
        responses = [
            {"request_id": "0", "main_cycle": "8"},
            {"request_id": "1", "main_cycle": "9"},
        ]
        self.assertEqual(
            _request_latencies(demands, responses), [6, 4]
        )
        self.assertEqual(
            _queue_waits(
                [
                    {"event": "accept", "selected_age": "0"},
                    {"event": "select", "selected_age": "7"},
                    {"event": "select", "selected_age": "0"},
                ]
            ),
            [7, 0],
        )
        with self.assertRaisesRegex(ValueError, "populations"):
            _request_latencies(demands, responses[:1])

    def test_channel_counts_keep_explicit_zero_traffic_rows(self) -> None:
        demand, prefetch = _channel_counts(
            [
                {"channel": "0", "traffic_class": "0"},
                {"channel": "0", "traffic_class": "0"},
                {"channel": "1", "traffic_class": "0"},
                {"channel": "1", "traffic_class": "1"},
            ],
            2,
        )
        self.assertEqual(demand, [2, 1])
        self.assertEqual(prefetch, [0, 1])

    def test_prefetch_pressure_replays_every_memory_edge(self) -> None:
        queue = [
            {
                "domain_cycle": "0",
                "traffic_class": "1",
                "event": "accept",
            },
            {
                "domain_cycle": "2",
                "traffic_class": "1",
                "event": "select",
            },
        ]
        occupancy = [
            {
                "domain": "memory",
                "edge_index": str(edge),
                "prefetch_active_tiles": str(peak),
            }
            for edge, peak in ((0, 1), (1, 2), (2, 1))
        ]
        self.assertEqual(
            _prefetch_pressure(queue, occupancy, 4), (2, 12, 2)
        )
        with self.assertRaisesRegex(ValueError, "edges"):
            _prefetch_pressure(queue, occupancy[::2], 4)

    def test_native_and_prefetch_populations_are_closed(self) -> None:
        self.assertEqual(
            _native_reorder_latencies(
                [
                    {
                        "event": "issue",
                        "native_transaction_id": "4",
                        "dram_cycle": "7",
                    },
                    {
                        "event": "callback",
                        "native_transaction_id": "4",
                        "dram_cycle": "12",
                    },
                ]
            ),
            [5],
        )
        self.assertEqual(
            _prefetch_metrics(
                [
                    {
                        "event": "issue",
                        "useful": "0",
                        "wasted_lines": "0",
                        "deduplicated": "0",
                    },
                    {
                        "event": "result",
                        "useful": "1",
                        "wasted_lines": "2",
                        "deduplicated": "1",
                    },
                ]
            ),
            (1, 1, 2, 1),
        )

    def test_full_child_derivation_covers_all_56_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            RawEvidenceFixture(evidence)
            report = {
                **validate_raw_evidence(ROOT, evidence),
                "g07_replay": {"valid": True},
            }
            execution_case = {
                "execution_case_id": "1" * 64,
                "original_case_id": "2" * 64,
                "resolved_execution_config": {
                    "original": {"repetition": 0, "seed": 7},
                    "experiment": {
                        "policies": {"prefetch": {"name": "none"}}
                    },
                },
            }
            with patch(
                "varp.g10_child_metrics.validate_raw_evidence_for_case",
                return_value=report,
            ):
                rows = derive_child_metrics(
                    ROOT, evidence, execution_case
                )
        self.assertEqual(
            len({row["metric_name"] for row in rows}), 56
        )
        self.assertEqual(len(rows), 57)
        self.assertEqual(
            next(
                row
                for row in rows
                if row["metric_name"] == "queue_peak_occupancy"
            )["scope"],
            "queue",
        )


if __name__ == "__main__":
    unittest.main()
