from __future__ import annotations

import json
import copy
from pathlib import Path
import tempfile
import unittest

from varp.plugins.api import Geometry, QueueEntry
from varp.plugins.golden import golden_lines, golden_sha256, request
from varp.plugins.fixture import validate_policy_fixture
from varp.plugins.queue import ReferenceQueue
from varp.plugins.registry import PluginRegistry


ROOT = Path(__file__).resolve().parents[1]


class PluginSdkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = PluginRegistry.discover()

    def test_registry_discovers_initial_and_documented_example_plugins(self) -> None:
        self.assertEqual(len(self.registry.keys()), 16)
        self.assertIn(("queue", "priority"), self.registry.keys())
        self.assertIn(("mapping", "xor_interleaved"), self.registry.keys())
        self.assertIn(
            "plugins/examples/priority",
            str(
                self.registry.record(
                    "queue", "priority"
                ).manifest_path.relative_to(ROOT)
            ),
        )
        expected_method = {
            "queue": "select",
            "mapping": "map",
            "prefetch": "candidates",
            "workload": "generate",
        }
        for kind, name in self.registry.keys():
            implementation = self.registry.create(kind, name)
            self.assertTrue(
                callable(getattr(implementation, expected_method[kind]))
            )
            if kind == "queue":
                for method in (
                    "can_accept",
                    "push",
                    "pop",
                    "age_metadata",
                    "reset",
                ):
                    self.assertTrue(
                        callable(getattr(implementation, method))
                    )
        xor_record = self.registry.record("mapping", "xor_interleaved")
        self.assertEqual(
            xor_record.manifest["python_entrypoint"],
            "./implementation.py:XorInterleavedMapper",
        )
        self.assertIn(
            "plugins/examples/xor_interleaved",
            str(xor_record.manifest_path.relative_to(ROOT)),
        )

    def test_queue_policy_determinism_and_empty_rejection(self) -> None:
        entries = [
            QueueEntry(request(1, 0), 10, 1),
            QueueEntry(request(2, 128), 5, 3),
            QueueEntry(request(3, 256), 10, 2),
        ]
        self.assertEqual(
            self.registry.create("queue", "fifo").select(entries, 20), 0
        )
        self.assertEqual(
            self.registry.create("queue", "age_aware_fifo").select(
                entries, 20
            ),
            1,
        )
        self.assertEqual(
            self.registry.create("queue", "priority").select(entries, 20), 1
        )
        with self.assertRaisesRegex(ValueError, "empty"):
            self.registry.create("queue", "fifo").select([], 20)

    def test_queue_state_supports_full_same_edge_pop_push_and_reset(self) -> None:
        queue = ReferenceQueue(
            self.registry.create("queue", "fifo"), capacity=2
        )
        first = QueueEntry(request(1, 0), 10)
        second = QueueEntry(request(2, 128), 11)
        replacement = QueueEntry(request(3, 256), 12)
        queue.push(first)
        queue.push(second)
        self.assertFalse(queue.can_accept())
        self.assertTrue(queue.can_accept(will_pop=True))
        self.assertEqual(queue.age_metadata(20), (10, 9))
        self.assertEqual(
            queue.step(now=20, push_entry=replacement, pop=True),
            first,
        )
        self.assertEqual(queue.occupancy, 2)
        self.assertEqual(queue.selected(20), second)
        queue.reset()
        self.assertEqual(queue.occupancy, 0)
        with self.assertRaisesRegex(ValueError, "empty"):
            queue.pop(20)

    def test_mapping_range_and_prefetch_demand_immutability(self) -> None:
        geometry = Geometry(4, 1, 8, 1024, 16, 128)
        demand = request(7, 0x2000)
        for name in (
            "linear",
            "burst_interleaved",
            "xor_interleaved",
            "output_partition",
            "lane_affine",
            "bank_aware",
        ):
            location = self.registry.create("mapping", name).map(
                demand, geometry
            )
            self.assertIn(location.channel, range(geometry.channels))
            self.assertIn(location.bank, range(geometry.banks))
            self.assertIn(location.row, range(geometry.rows))
            self.assertIn(location.column, range(geometry.columns))
        canonical_geometry = Geometry(4, 1, 2, 64, 4, 128)
        for name in (
            "linear",
            "burst_interleaved",
            "xor_interleaved",
            "output_partition",
            "lane_affine",
            "bank_aware",
        ):
            mapper = self.registry.create("mapping", name)
            locations = {
                mapper.map(request(index, index * 128), canonical_geometry)
                for index in range(32)
            }
            self.assertEqual(len(locations), 32)
        before = demand.pack()
        policy = self.registry.create(
            "prefetch", "sequential_next_tile"
        )
        self.assertTrue(policy.observe(demand))
        candidates = policy.candidates()
        self.assertEqual(demand.pack(), before)
        self.assertEqual(len(candidates), 1)
        self.assertFalse(hasattr(candidates[0], "request_id"))
        self.assertEqual(candidates[0].address_bytes, 0x2080)
        self.assertEqual(policy.candidates(), candidates)
        self.assertFalse(policy.observe(request(8, 0x3000)))
        policy.observe(demand)
        self.assertEqual(policy.candidates(), candidates)
        policy.observe(demand, is_prefetch=True)
        self.assertEqual(policy.candidates(), candidates)
        policy.accept(candidates[0])
        self.assertEqual(policy.candidates(), ())
        policy.observe(demand)
        self.assertEqual(policy.candidates(), ())
        policy.reset()
        policy.observe(demand)
        self.assertEqual(len(policy.candidates()), 1)

    def test_g10_mapping_policies_consume_request_metadata(self) -> None:
        geometry = Geometry(4, 1, 2, 64, 4, 128)
        base = request(0, 512)
        demand = base.__class__(
            request_id=0,
            sequence_id=0,
            address_bytes=512,
            length_bytes=128,
            tile_id=5,
            stream_id=2,
            burst_index=3,
            burst_count=4,
            operation=0,
            traffic_class=0,
            flags=0,
            reserved=0,
        )
        output = self.registry.create("mapping", "output_partition").map(
            demand, geometry
        )
        lane = self.registry.create("mapping", "lane_affine").map(
            demand, geometry
        )
        bank = self.registry.create("mapping", "bank_aware").map(
            demand, geometry
        )
        self.assertEqual(
            (output.channel, output.bank, output.column), (1, 1, 0)
        )
        self.assertEqual(
            (lane.channel, lane.bank, lane.column), (2, 1, 0)
        )
        self.assertEqual(
            (bank.channel, bank.bank, bank.column), (2, 1, 0)
        )
        with self.assertRaisesRegex(ValueError, "128-byte"):
            self.registry.create("mapping", "bank_aware").map(
                demand, Geometry(4, 1, 2, 64, 4, 64)
            )

    def test_g10_prefetch_distances_and_adaptive_threshold(self) -> None:
        demand = request(7, 0x2000)
        for distance, expected_address in (
            (2, 0x4000),
            (4, 0x6000),
            (8, 0xA000),
        ):
            policy = self.registry.create(
                "prefetch",
                "fixed_distance",
                params={
                    "distance_tiles": distance,
                    "tile_stride_bytes": 4096,
                    "address_limit": 1 << 20,
                },
            )
            self.assertTrue(policy.observe(demand))
            candidate = policy.candidates()[0]
            self.assertEqual(candidate.address_bytes, expected_address)
            self.assertEqual(candidate.tile_id, 7 + distance)
        with self.assertRaises(ValueError):
            self.registry.create(
                "prefetch",
                "fixed_distance",
                params={"distance_tiles": 3},
            )

        adaptive = self.registry.create(
            "prefetch",
            "adaptive_threshold",
            params={
                "tile_stride_bytes": 4096,
                "address_limit": 1 << 20,
            },
        )
        self.assertTrue(
            adaptive.observe(
                demand,
                memory_queue_occupancy=4,
                memory_queue_depth=8,
            )
        )
        self.assertEqual(adaptive.candidates()[0].address_bytes, 0x3000)
        adaptive.accept(adaptive.candidates()[0])
        self.assertTrue(
            adaptive.observe(
                request(8, 0x4000),
                memory_queue_occupancy=5,
                memory_queue_depth=8,
            )
        )
        self.assertEqual(adaptive.candidates(), ())
        with self.assertRaisesRegex(ValueError, "out of range"):
            adaptive.observe(
                demand,
                memory_queue_occupancy=9,
                memory_queue_depth=8,
            )

    def test_prefetch_python_matches_bounded_last_accepted_history(self) -> None:
        policy = self.registry.create(
            "prefetch", "sequential_next_tile"
        )
        produced = []
        for demand in (
            request(7, 0x2000),
            request(7, 0x3000),
            request(7, 0x2000),
        ):
            self.assertTrue(policy.observe(demand))
            candidate = policy.candidates()[0]
            produced.append(candidate.address_bytes)
            policy.accept(candidate)
        self.assertEqual(produced, [0x2080, 0x3080, 0x2080])

    def test_workload_shapes_and_repeatability(self) -> None:
        expected = {
            "attention": (1024, 1152, 9216),
            "lm_head": (1152, 4096, 36864),
            "mlp": (1152, 6912, 62208),
        }
        for name, shape in expected.items():
            workload = self.registry.create("workload", name)
            self.assertEqual((workload.k, workload.n), shape[:2])
            self.assertEqual(workload.request_count, shape[2])
            first = workload.generate(limit=3)
            second = workload.generate(limit=3)
            self.assertEqual(first, second)
            self.assertEqual(len(first), 3)
            self.assertEqual(
                [item.request_id for item in first], [0, 1, 2]
            )
            self.assertEqual([item.tile_id for item in first], [0, 0, 0])
            self.assertEqual(
                [item.burst_index for item in first], [0, 1, 2]
            )
            self.assertEqual(
                workload.expected_data_tag(first[0]),
                workload.expected_data_tag(second[0]),
            )
            workload.reset()
            streamed = tuple(workload.next_request() for _ in range(3))
            self.assertEqual(streamed, first)
            self.assertTrue(workload.has_next())

    def test_workload_tile_boundaries_and_exhaustion(self) -> None:
        workload = self.registry.create("workload", "attention")
        chunks = workload.k * workload.tile_n * workload.element_bytes
        chunks //= workload.request_bytes
        items = workload.generate(limit=chunks + 1)
        self.assertEqual(items[chunks - 1].tile_id, 0)
        self.assertEqual(items[chunks - 1].flags & 1, 1)
        self.assertEqual(items[chunks].tile_id, 1)
        self.assertEqual(items[chunks].burst_index, 0)
        workload.reset()
        for _ in range(workload.request_count):
            last = workload.next_request()
        self.assertFalse(workload.has_next())
        self.assertEqual(last.tile_id, workload.tile_count - 1)
        self.assertEqual(last.flags & 1, 1)
        with self.assertRaises(StopIteration):
            workload.next_request()

    def test_golden_trace_is_stable(self) -> None:
        lines = golden_lines(self.registry)
        self.assertEqual(len(lines), len(self.registry.keys()) + 1)
        self.assertEqual(golden_sha256(lines), golden_sha256(lines))

    def test_canonical_fixture_covers_and_matches_every_plugin(self) -> None:
        result = validate_policy_fixture(self.registry)
        self.assertEqual(
            result["counts"],
            {"mapping": 30, "queue": 3, "prefetch": 7, "workload": 3},
        )

    def test_resolved_config_binds_workload_geometry_and_seed(self) -> None:
        config = json.loads(
            (ROOT / "configs/examples/g02_reference.json").read_text(
                encoding="utf-8"
            )
        )
        plugins = self.registry.create_from_resolved_config(config)
        workload = plugins["workload"]
        self.assertEqual(workload.element_bytes, 1)
        self.assertEqual(workload.tile_n, 4)
        self.assertEqual(workload.tile_k, 16)
        self.assertEqual(workload.request_count, 9216)
        first = workload.generate(limit=1)[0]
        seed_one_tag = workload.expected_data_tag(first)
        workload.configure(seed=2)
        self.assertNotEqual(
            workload.expected_data_tag(workload.generate(limit=1)[0]),
            seed_one_tag,
        )
        sequential_config = copy.deepcopy(config)
        sequential_config["policies"]["prefetch"] = {
            "name": "sequential_next_tile",
            "api_version": "1.0.0",
            "implementation_version": "1.0.0",
            "params": {},
        }
        sequential = self.registry.create_from_resolved_config(
            sequential_config
        )["prefetch"]
        self.assertEqual(sequential.tile_stride_bytes, 4096)
        self.assertEqual(sequential.address_limit, 1024 * 1152)

    def test_workload_batch_and_small_shapes_are_valid(self) -> None:
        workload = self.registry.create("workload", "attention")
        workload.configure(
            seed=3,
            k=1,
            n=1,
            batch=2,
            dtype="int8",
            element_bytes=1,
            tile_k=1,
            tile_n=1,
            request_bytes=32,
        )
        generated = workload.generate()
        self.assertEqual(workload.request_count, 2)
        self.assertEqual([item.stream_id for item in generated], [0, 1])
        self.assertEqual([item.address_bytes for item in generated], [0, 32])
        self.assertTrue(all(item.is_valid() for item in generated))

    def test_duplicate_manifest_is_rejected_without_registry_edit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = self.registry.record("queue", "fifo").manifest
            for directory in ("one", "two"):
                target = root / directory
                target.mkdir()
                (target / "manifest.json").write_text(
                    json.dumps(manifest), encoding="utf-8"
                )
            with self.assertRaisesRegex(ValueError, "duplicate plugin"):
                PluginRegistry.discover(root)

    def test_declared_plugin_source_digest_is_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "mapping"
            target.mkdir()
            manifest = copy.deepcopy(
                self.registry.record("mapping", "bank_aware").manifest
            )
            manifest["source_digests"][0]["sha256"] = "0" * 64
            (target / "manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "source digest mismatch"):
                PluginRegistry.discover(root)


if __name__ == "__main__":
    unittest.main()
