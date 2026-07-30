from pathlib import Path
import unittest

from varp.g10_child_metrics import (
    _channel_counts,
    _prefetch_pressure,
    _queue_waits,
    _request_latencies,
)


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


if __name__ == "__main__":
    unittest.main()
