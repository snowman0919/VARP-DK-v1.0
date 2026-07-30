from __future__ import annotations

import csv
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from varp.g10_raw_evidence import (
    REGISTRY,
    _classify_mapping_policy,
    _validate_link,
    _validate_prefetch,
    _validate_queue,
    validate_mapping_factor,
    validate_c_factor,
    validate_cr_factor,
    validate_l_factor,
    validate_lf_factor,
    validate_ll_factor,
    validate_lr_factor,
    validate_p_factor,
    validate_qd_factor,
    validate_r_factor,
    validate_raw_evidence,
    validate_qp_factor,
    validate_s_factor,
)
from varp.generated_contract import Request
from varp.plugins.api import Geometry
from varp.plugins.registry import PluginRegistry


ROOT = Path(__file__).resolve().parents[1]


class RawEvidenceFixture:
    def __init__(self, root: Path) -> None:
        self.root = root
        registry = json.loads((ROOT / REGISTRY).read_text(encoding="utf-8"))
        self.schemas = registry["ledgers"]
        backend = {
            "status": "succeeded_component",
            "execution_case_id": "1" * 64,
            "original_case_id": "2" * 64,
            "resolved_execution_config_sha256": "3" * 64,
            "backend_elaboration_key_sha256": "4" * 64,
            "backend_runtime_key_sha256": "5" * 64,
            "repetition": 0,
            "topology": "direct",
            "channels": 1,
            "profile_rate_mtps": 1600,
            "config_sha256": "1" * 64,
            "normalized_profile_sha256": "1" * 64,
            "main_period_fs": 1,
            "main_phase_fs": 0,
            "link_period_fs": 1,
            "link_phase_fs": 0,
            "memory_period_fs": 1,
            "memory_phase_fs": 0,
            "dram_period_fs": 1,
            "dram_phase_fs": 0,
            "workload": "attention",
            "seed": 7,
            "max_in_flight": 64,
            "native_bridge_capacity": 2,
            "memory_queue_depth": 8,
            "consumer_numerator": 16,
            "consumer_denominator": 1,
            "consumer_fifo_depth": 16,
            "reorder_depth": 16,
            "mapping_policy_id": 0,
            "prefetch_policy_id": 0,
            "prefetch_distance_tiles": 0,
            "double_buffer_depth": 0,
            "link_header_bytes": 0,
            "link_crc_bytes": 0,
            "link_error_rate_ppm": 0,
            "link_error_seed": 0,
            "warmup_requests": 1,
            "measured_requests": 1,
            "measured_payload_bytes": 128,
            "scheduler_warmup_transactions": 2,
            "scheduler_measured_transactions": 2,
            "measured_bank_conflicts": 0,
            "scheduler_trace_validated": True,
            "dram_final_stats_validated": True,
            "warmup_boundary_dram_cycle": 8,
            "final_dram_cycle": 12,
            "measurement_start_fs": 8,
            "measurement_end_fs": 12,
            "measurement_main_cycles": 4,
            "measurement_link_cycles": 0,
            "measurement_memory_fpga_cycles": 4,
            "rtl_requests_accepted": 1,
            "rtl_requests_issued": 1,
            "rtl_internal_bursts_issued": 1,
            "rtl_requests_completed": 1,
            "rtl_delivered_payload_bytes": 128,
            "rtl_consumed_payload_bytes": 128,
            "consumer_active_main_cycles": 4,
            "rtl_npu_starvation_main_cycles": 0,
            "rtl_link_wait_main_cycles": 0,
            "rtl_main_reorder_wait_main_cycles": 0,
            "rtl_memory_ingress_reorder_wait_cycles": 0,
            "rtl_wire_bytes": 0,
            "rtl_link_busy_beats": 0,
            "rtl_link_credit_stall_cycles": 0,
            "rtl_link_rx_fifo_stall_cycles": 0,
            "rtl_memory_command_wait_cycles": 0,
            "rtl_memory_queue_occupancy_area": 1,
            "dram_channel_busy_cycles": [2],
            "dram_channel_row_hits": [0],
            "dram_channel_row_misses": [2],
            "main_cycles": 12,
            "link_cycles": 12,
            "memory_cycles": 12,
        }
        self.write_backend(backend)
        warmup_rows: list[list[object]] = []
        for edge_index, time_fs in enumerate(range(4, 8)):
            phase = 3 if edge_index == 3 else 2
            for domain in ("main", "link", "memory", "dram"):
                warmup_rows.append(
                    [
                        f"clock_{domain}",
                        time_fs,
                        edge_index,
                        0,
                        0,
                        0,
                        0,
                        0,
                        0,
                        0,
                        0,
                        0,
                        0,
                        phase,
                    ]
                )
        warmup_rows.extend(
            [
                [
                    "request_accept",
                    4,
                    0,
                    0,
                    2147483647,
                    2147483647,
                    0,
                    0,
                    0,
                    0,
                    128,
                    0,
                    99,
                    1,
                ],
                [
                    "burst_command",
                    4,
                    0,
                    0,
                    2147483647,
                    2147483647,
                    0,
                    0,
                    0,
                    0,
                    128,
                    0,
                    0,
                    2,
                ],
                [
                    "dram_issue",
                    4,
                    0,
                    0,
                    2147483647,
                    0,
                    0,
                    0,
                    0,
                    0,
                    64,
                    0,
                    0,
                    2,
                ],
                [
                    "dram_schedule",
                    4,
                    0,
                    0,
                    2147483647,
                    0,
                    0,
                    0,
                    0,
                    0,
                    64,
                    0,
                    0,
                    2,
                ],
                [
                    "dram_issue",
                    5,
                    1,
                    0,
                    2147483647,
                    0,
                    0,
                    0,
                    1,
                    64,
                    64,
                    0,
                    0,
                    2,
                ],
                [
                    "dram_schedule",
                    5,
                    1,
                    0,
                    2147483647,
                    0,
                    0,
                    0,
                    1,
                    64,
                    64,
                    0,
                    0,
                    2,
                ],
                [
                    "dram_callback",
                    6,
                    2,
                    0,
                    2147483647,
                    0,
                    0,
                    0,
                    0,
                    0,
                    64,
                    0,
                    0,
                    2,
                ],
                [
                    "dram_callback",
                    6,
                    2,
                    0,
                    2147483647,
                    0,
                    0,
                    0,
                    1,
                    64,
                    64,
                    0,
                    0,
                    2,
                ],
                [
                    "terminal",
                    7,
                    3,
                    0,
                    2147483647,
                    2147483647,
                    0,
                    0,
                    0,
                    0,
                    128,
                    0,
                    99,
                    2,
                ],
            ]
        )
        self.write(
            "warmup_events.csv",
            warmup_rows,
        )
        self.write(
            "demand_ledger.csv",
            [[8, 4, 1, 0, 0, 0, 0, 128, 0, 0, 0, 1, 0, 0, 0, 77]],
        )
        self.write(
            "burst_events.csv",
            [[8, 4, 1, 0, 0, 0, 1, 0, 128, 0, 0, 0, 0, 0, 0, 0]],
        )
        self.write(
            "mapping_events.csv",
            [
                [8, 4, 1, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0],
                [9, 5, 1, 0, 0, 1, 2, 0, 64, 64, 0, 0, 0, 0, 1],
            ],
        )
        self.write(
            "dram_events.csv",
            [
                ["issue", 8, 4, 1, 0, 0, 0, 0, 0, 0, 0, -1, -1, -1, -1, 0, -1, 0],
                ["schedule", 8, 4, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, -1, 0],
                ["issue", 9, 5, 1, 1, 0, 0, 1, 0, 64, 0, -1, -1, -1, -1, 0, -1, 0],
                ["schedule", 9, 5, 1, 1, 0, 0, 1, 0, 64, 0, 0, 0, 0, 0, 0, -1, 0],
                ["callback", 10, 6, 1, 0, 0, 0, 0, 0, 0, 0, -1, -1, -1, -1, 0, -1, 0],
                ["callback", 10, 6, 1, 1, 0, 0, 1, 0, 64, 0, -1, -1, -1, -1, 0, -1, 0],
            ],
        )
        self.write(
            "response_events.csv",
            [[11, 7, 1, 0, 0, 0, 0, 128, 77, 0, 0, 0, 0]],
        )
        self.write(
            "consumer_events.csv",
            [[11, 7, 1, 0, 0, 128, 77]],
        )
        clock_rows: list[list[object]] = []
        for edge_index, time_fs in enumerate(range(8, 12), 4):
            phase = 4 if edge_index < 7 else 6
            for domain in ("main", "link", "memory", "dram"):
                clock_rows.append(
                    [time_fs, domain, edge_index, 1, phase]
                )
        self.write(
            "clock_events.csv",
            clock_rows,
        )
        self.write(
            "occupancy_events.csv",
            [
                [8, "main", 4, 1, 4, 1, 1, 0, 0, 0, 0, 0, 0, 1, 0],
                [8, "memory", 4, 1, 4, 1, 1, 0, 0, 0, 0, 0, 0, 1, 0],
            ],
        )
        self.write(
            "queue_warmup_events.csv",
            [
                [
                    "accept", 4, 0, 0, 0, 2147483647, 2147483647,
                    0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 1, 0, 2,
                ],
                [
                    "select", 5, 1, 1, 0, 2147483647, 2147483647,
                    0, 0, 0, 0, 1, 0, 1, 1, 0, 0, 0, 1, 2,
                ],
            ],
        )
        self.write(
            "queue_events.csv",
            [
                [
                    "accept", 8, 4, 4, 1, 0, 0, 0, 0, 0,
                    4, 0, 0, 0, 0, 1, 0, 1, 0, 4,
                ],
                [
                    "select", 9, 5, 5, 1, 0, 0, 0, 0, 0,
                    4, 1, 0, 1, 1, 0, 0, 0, 1, 4,
                ],
            ],
        )
        self.write("prefetch_warmup_events.csv", [])
        self.write("prefetch_events.csv", [])
        self.write("link_warmup_events.csv", [])
        self.write("link_events.csv", [])

    def write_backend(self, backend: dict[str, object]) -> None:
        (self.root / "backend.json").write_text(
            json.dumps(backend, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def write(self, name: str, rows: list[list[object]]) -> None:
        with (self.root / name).open(
            "w", encoding="utf-8", newline=""
        ) as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(self.schemas[name]["columns"])
            writer.writerows(rows)

    def read(self, name: str) -> list[list[str]]:
        with (self.root / name).open(
            "r", encoding="utf-8", newline=""
        ) as stream:
            return list(csv.reader(stream))

    def rewrite(self, name: str, rows: list[list[str]]) -> None:
        with (self.root / name).open(
            "w", encoding="utf-8", newline=""
        ) as stream:
            csv.writer(stream, lineterminator="\n").writerows(rows)


class G10RawEvidenceTests(unittest.TestCase):
    def fixture(self) -> tuple[tempfile.TemporaryDirectory[str], RawEvidenceFixture]:
        temporary = tempfile.TemporaryDirectory()
        return temporary, RawEvidenceFixture(Path(temporary.name))

    def test_closed_fixture_reconstructs_lifecycle(self) -> None:
        temporary, _fixture = self.fixture()
        self.addCleanup(temporary.cleanup)
        report = validate_raw_evidence(ROOT, Path(temporary.name))
        self.assertTrue(report["valid"])
        self.assertEqual(report["measured_requests"], 1)
        self.assertEqual(report["measured_native_transactions"], 2)
        self.assertEqual(report["measured_channel_transactions"], [2])
        self.assertTrue(validate_c_factor(report, 1)["valid"])
        self.assertTrue(validate_cr_factor(report, 16, 1)["valid"])
        self.assertTrue(validate_p_factor(report, "none")["valid"])
        with self.assertRaisesRegex(ValueError, "identity"):
            validate_c_factor(report, 2)
        self.assertEqual(report["measured_dram_events"], 6)
        self.assertEqual(report["measured_queue_events"], 2)
        self.assertEqual(report["measured_queue_peak_occupancy"], 1)
        self.assertTrue(validate_qd_factor(report, 8)["valid"])
        with self.assertRaisesRegex(ValueError, "elaborated depth"):
            validate_qd_factor(report, 4)
        with self.assertRaisesRegex(ValueError, "bounded"):
            validate_qd_factor(
                {
                    **report,
                    "measured_queue_peak_occupancy": 9,
                },
                8,
            )
        self.assertGreaterEqual(
            len(report["measured_mapping_matching_policies"]), 1
        )
        self.assertEqual(report["measured_mapping_observations"], 1)
        self.assertEqual(
            report["measured_clock_edges"],
            {"main": 4, "link": 4, "memory": 4, "dram": 4},
        )

    def test_backend_metric_counter_mutations_fail_closed(self) -> None:
        for name, mutate, message in (
            (
                "window",
                lambda backend: backend.update(
                    measurement_end_fs=backend["measurement_start_fs"]
                ),
                "backend summary",
            ),
            (
                "direct_wire",
                lambda backend: backend.update(rtl_wire_bytes=1),
                "backend summary",
            ),
            (
                "row_total",
                lambda backend: backend[
                    "dram_channel_row_hits"
                ].__setitem__(0, 1),
                "scheduler summary",
            ),
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as d:
                fixture = RawEvidenceFixture(Path(d))
                backend = json.loads(
                    (Path(d) / "backend.json").read_text(encoding="utf-8")
                )
                mutate(backend)
                fixture.write_backend(backend)
                with self.assertRaisesRegex(ValueError, message):
                    validate_raw_evidence(ROOT, Path(d))

    def test_mapping_factor_uniquely_classifies_all_providers(self) -> None:
        registry = PluginRegistry.discover()
        geometry = Geometry(
            channels=2,
            ranks=2,
            banks=8,
            rows=65_536,
            columns=64,
            burst_bytes=128,
        )
        policies = (
            "linear",
            "burst_interleaved",
            "output_partition",
            "lane_affine",
            "bank_aware",
        )
        policy_ids = {name: index for index, name in enumerate(policies)}
        demands: dict[int, dict[str, int]] = {}
        requests: dict[int, Request] = {}
        for request_id in range(1_024):
            request = Request(
                request_id=request_id,
                sequence_id=request_id,
                address_bytes=request_id * 128,
                length_bytes=128,
                tile_id=request_id // 32,
                stream_id=request_id % 7,
                burst_index=request_id % 32,
                burst_count=32,
                operation=0,
                traffic_class=0,
                flags=0,
                reserved=0,
            )
            requests[request_id] = request
            demands[request_id] = {
                "tile_id": request.tile_id,
                "stream_id": request.stream_id,
                "burst_index": request.burst_index,
            }
        for policy in policies:
            with self.subTest(policy=policy):
                mapper = registry.create("mapping", policy)
                bursts = {}
                for request_id, request in requests.items():
                    location = mapper.map(request, geometry)
                    bursts[(0, request_id, 0)] = {
                        "address_bytes": request.address_bytes,
                        "channel": location.channel,
                        "rank": location.rank,
                        "bank": location.bank,
                        "row": location.row,
                        "column": location.column,
                    }
                matching, observations = _classify_mapping_policy(
                    bursts, demands, geometry.channels
                )
                report = {
                    "measured_mapping_matching_policies": list(matching),
                    "measured_mapping_observations": observations,
                    "mapping_policy_id": policy_ids[policy],
                }
                self.assertEqual(matching, (policy,))
                self.assertTrue(
                    validate_mapping_factor(report, policy)["valid"]
                )

                first = bursts[(0, 0, 0)]
                first["channel"] = 1 - int(first["channel"])
                mutated, _ = _classify_mapping_policy(
                    bursts, demands, geometry.channels
                )
                with self.assertRaisesRegex(ValueError, "uniquely"):
                    validate_mapping_factor(
                        {
                            "measured_mapping_matching_policies": list(
                                mutated
                            ),
                            "measured_mapping_observations": observations,
                        },
                        policy,
                    )

    def test_registered_profile_factor_binds_all_four_levels(self) -> None:
        expected_periods = {
            800: 2_500_000,
            1066: 1_875_000,
            1333: 1_500_000,
            1600: 1_250_000,
        }
        profiles = json.loads(
            (ROOT / "configs/dram/g10_profiles.json").read_text(
                encoding="utf-8"
            )
        )["profiles"]
        for profile in profiles:
            rate = profile["rate_mtps"]
            with self.subTest(rate=rate):
                report = {
                    "profile_rate_mtps": rate,
                    "normalized_profile_sha256": profile["sha256"],
                    "dram_period_fs": expected_periods[rate],
                }
                proof = validate_r_factor(ROOT, report, rate)
                self.assertTrue(proof["valid"])
                self.assertEqual(
                    proof["timing_cycles"], profile["timing_cycles"]
                )
                with self.assertRaisesRegex(ValueError, "identity"):
                    validate_r_factor(
                        ROOT,
                        {
                            **report,
                            "normalized_profile_sha256": "0" * 64,
                        },
                        rate,
                    )

    def test_channel_factor_requires_every_direct_channel(self) -> None:
        for channels in (1, 2, 4):
            with self.subTest(channels=channels):
                counts = [index + 1 for index in range(channels)]
                report = {
                    "topology": "direct",
                    "channels": channels,
                    "measured_channel_transactions": counts,
                    "measured_channel_schedules": counts,
                }
                self.assertTrue(
                    validate_c_factor(report, channels)["valid"]
                )
                with self.assertRaisesRegex(ValueError, "coverage"):
                    validate_c_factor(
                        {
                            **report,
                            "measured_channel_transactions": [
                                *counts[:-1],
                                0,
                            ],
                            "measured_channel_schedules": [
                                *counts[:-1],
                                0,
                            ],
                        },
                        channels,
                    )
                with self.assertRaisesRegex(ValueError, "identity"):
                    validate_c_factor(
                        {**report, "topology": "linked"},
                        channels,
                    )

    def test_consumer_factor_accepts_only_registered_rates(self) -> None:
        for numerator, denominator in ((3, 2), (16, 1), (48, 1)):
            with self.subTest(rate=(numerator, denominator)):
                report = {
                    "consumer_numerator": numerator,
                    "consumer_denominator": denominator,
                    "consumer_fifo_depth": 16,
                    "reorder_depth": 16,
                    "measured_requests": 12,
                    "measured_consumer_events": 12,
                }
                self.assertTrue(
                    validate_cr_factor(
                        report, numerator, denominator
                    )["valid"]
                )
                with self.assertRaisesRegex(ValueError, "lifecycle"):
                    validate_cr_factor(
                        {**report, "measured_consumer_events": 11},
                        numerator,
                        denominator,
                    )

    def test_prefetch_factor_binds_policy_distance_and_buffer(self) -> None:
        levels = (
            ("none", None, (0, 0, 0), {}),
            (
                "sequential_next_tile",
                None,
                (1, 1, 2),
                {"command": 3, "result": 3, "issue": 1},
            ),
            (
                "fixed_distance",
                2,
                (2, 2, 2),
                {"command": 3, "result": 3, "issue": 1},
            ),
            (
                "fixed_distance",
                4,
                (2, 4, 2),
                {"command": 3, "result": 3, "issue": 1},
            ),
            (
                "fixed_distance",
                8,
                (2, 8, 2),
                {"command": 3, "result": 3, "issue": 1},
            ),
            (
                "adaptive_threshold",
                None,
                (3, 1, 2),
                {"command": 3, "result": 3, "issue": 1},
            ),
        )
        for policy, distance, identity, counts in levels:
            with self.subTest(policy=policy, distance=distance):
                report = {
                    "prefetch_policy_id": identity[0],
                    "prefetch_distance_tiles": identity[1],
                    "double_buffer_depth": identity[2],
                    "measured_prefetch_event_counts": counts,
                }
                proof = validate_p_factor(
                    report,
                    policy,
                    distance_tiles=distance,
                )
                self.assertTrue(proof["valid"])
                with self.assertRaisesRegex(ValueError, "configuration"):
                    validate_p_factor(
                        {
                            **report,
                            (
                                "prefetch_policy_id"
                                if policy == "none"
                                else "double_buffer_depth"
                            ): 1 if policy == "none" else 0,
                        },
                        policy,
                        distance_tiles=distance,
                    )

    def test_structure_factor_binds_atomic_a_through_e_presets(self) -> None:
        common = {
            "profile_rate_mtps": 1600,
            "normalized_profile_sha256":
                "aa322d3b2ec00df7afeb8a574c235b3978bb3f9094bd3dfbe2658fe80a19c370",
            "dram_period_fs": 1_250_000,
            "main_period_fs": 10_000_000,
            "link_period_fs": 10_000_000,
            "memory_period_fs": 10_000_000,
            "main_phase_fs": 0,
            "link_phase_fs": 0,
            "memory_phase_fs": 0,
            "dram_phase_fs": 0,
            "memory_queue_depth": 8,
            "measured_queue_events": 2,
            "measured_queue_peak_occupancy": 1,
            "measured_queue_policy_id": 0,
            "consumer_numerator": 16,
            "consumer_denominator": 1,
            "consumer_fifo_depth": 16,
            "reorder_depth": 16,
            "measured_requests": 1,
            "measured_consumer_events": 1,
            "measured_mapping_matching_policies": ["linear"],
            "measured_mapping_observations": 1,
            "mapping_policy_id": 0,
        }
        linked = {
            "link_width_bits": 128,
            "fixed_latency_cycles": 2,
            "fifo_depth": 16,
            "credit_depth": 16,
            "credit_return_cycles": 2,
            "header_bytes": 8,
            "crc_bytes": 0,
            "error_rate_ppm": 0,
            "error_seed": 1,
        }
        for structure, topology, channels, links, prefetch in (
            ("A", "direct", 1, 0, (0, 0, 0)),
            ("B", "direct", 4, 0, (0, 0, 0)),
            ("C", "linked", 4, 1, (0, 0, 0)),
            ("D", "linked", 4, 2, (0, 0, 0)),
            ("E", "linked", 4, 2, (1, 1, 2)),
        ):
            with self.subTest(structure=structure):
                report = {
                    **common,
                    "topology": topology,
                    "channels": channels,
                    "measured_channel_transactions": [1] * channels,
                    "measured_channel_schedules": [1] * channels,
                    "prefetch_policy_id": prefetch[0],
                    "prefetch_distance_tiles": prefetch[1],
                    "double_buffer_depth": prefetch[2],
                    "measured_prefetch_event_counts": (
                        {}
                        if structure != "E"
                        else {"command": 1, "result": 1, "issue": 1}
                    ),
                    "measured_link_configuration": (
                        None
                        if topology == "direct"
                        else {"link_count": links, **linked}
                    ),
                    "measured_link_event_counts": (
                        {} if topology == "direct" else {"debit": 2}
                    ),
                }
                proof = validate_s_factor(ROOT, report, structure)
                self.assertTrue(proof["valid"])
                self.assertEqual(proof["structure"], structure)
                with self.assertRaisesRegex(ValueError, "clock anchor"):
                    validate_s_factor(
                        ROOT,
                        {**report, "main_period_fs": 9_000_000},
                        structure,
                    )

    def test_structure_factor_rejects_cross_preset_mutations(self) -> None:
        report = {
            "topology": "linked",
            "channels": 4,
            "measured_channel_transactions": [1, 1, 1, 1],
            "measured_channel_schedules": [1, 1, 1, 1],
            "main_period_fs": 10_000_000,
            "link_period_fs": 10_000_000,
            "memory_period_fs": 10_000_000,
            "dram_period_fs": 1_250_000,
            "main_phase_fs": 0,
            "link_phase_fs": 0,
            "memory_phase_fs": 0,
            "dram_phase_fs": 0,
            "profile_rate_mtps": 1600,
            "normalized_profile_sha256":
                "aa322d3b2ec00df7afeb8a574c235b3978bb3f9094bd3dfbe2658fe80a19c370",
            "memory_queue_depth": 8,
            "measured_queue_events": 2,
            "measured_queue_peak_occupancy": 1,
            "measured_queue_policy_id": 0,
            "consumer_numerator": 16,
            "consumer_denominator": 1,
            "consumer_fifo_depth": 16,
            "reorder_depth": 16,
            "measured_requests": 1,
            "measured_consumer_events": 1,
            "prefetch_policy_id": 0,
            "prefetch_distance_tiles": 0,
            "double_buffer_depth": 0,
            "measured_prefetch_event_counts": {},
            "measured_mapping_matching_policies": ["linear"],
            "measured_mapping_observations": 1,
            "mapping_policy_id": 0,
            "measured_link_configuration": {
                "link_count": 2,
                "link_width_bits": 128,
                "fixed_latency_cycles": 2,
                "fifo_depth": 16,
                "credit_depth": 16,
                "credit_return_cycles": 2,
                "header_bytes": 8,
                "crc_bytes": 0,
                "error_rate_ppm": 0,
                "error_seed": 1,
            },
            "measured_link_event_counts": {"debit": 2},
        }
        mutations = (
            ("channels", 2, "channel identity"),
            ("measured_queue_policy_id", 1, "not FIFO"),
            (
                "measured_mapping_matching_policies",
                ["burst_interleaved"],
                "linear evidence",
            ),
        )
        for key, value, message in mutations:
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, message):
                    validate_s_factor(ROOT, {**report, key: value}, "D")
        changed_link = {
            **report,
            "measured_link_configuration": {
                **report["measured_link_configuration"],
                "link_count": 1,
            },
        }
        with self.assertRaisesRegex(ValueError, "link anchor"):
            validate_s_factor(ROOT, changed_link, "D")

    def test_registry_digest_is_pinned(self) -> None:
        temporary, _fixture = self.fixture()
        self.addCleanup(temporary.cleanup)
        project = Path(temporary.name) / "project"
        (project / REGISTRY.parent).mkdir(parents=True)
        shutil.copy2(ROOT / REGISTRY, project / REGISTRY)
        with (project / REGISTRY).open("a", encoding="utf-8") as stream:
            stream.write(" ")
        with self.assertRaisesRegex(ValueError, "registry digest"):
            validate_raw_evidence(project, Path(temporary.name))

    def test_schema_and_partition_mutations_fail(self) -> None:
        mutations = (
            ("header", "header mismatch"),
            ("epoch", "epoch partition"),
            ("integer", "integer lexeme"),
            ("signed_negative_zero", "integer lexeme"),
        )
        for mutation, message in mutations:
            with self.subTest(mutation=mutation):
                temporary, fixture = self.fixture()
                self.addCleanup(temporary.cleanup)
                rows = fixture.read("demand_ledger.csv")
                if mutation == "header":
                    rows[0][0] = "different"
                elif mutation == "epoch":
                    rows[1][2] = "0"
                elif mutation == "integer":
                    rows[1][0] = "030"
                if mutation == "signed_negative_zero":
                    rows = fixture.read("dram_events.csv")
                    rows[1][11] = "-0"
                    fixture.rewrite("dram_events.csv", rows)
                else:
                    fixture.rewrite("demand_ledger.csv", rows)
                with self.assertRaisesRegex(ValueError, message):
                    validate_raw_evidence(ROOT, Path(temporary.name))

    def test_lifecycle_mutations_fail(self) -> None:
        mutations = (
            ("orphan_mapping", "orphan or inconsistent"),
            ("missing_callback", "cardinality|order"),
            ("response_tag", "request semantics"),
            ("clock_gap", "clock sequence"),
            ("summary_count", "scheduler summary"),
            ("duplicate_warmup", "warmup native lifecycle"),
            ("clock_period", "clock sequence"),
            ("summary_final", "final clock aggregate"),
            ("boolean_summary", "backend integer"),
            ("inflight_window", "invalid G10 backend summary"),
            ("bridge_capacity", "invalid G10 backend summary"),
            ("queue_depth_summary", "invalid G10 backend summary"),
            ("consumer_config", "invalid G10 backend summary"),
            ("mapping_config", "invalid G10 backend summary"),
            ("prefetch_config", "invalid G10 backend summary"),
            ("link_framing", "invalid G10 backend summary"),
            ("case_identity", "invalid G10 backend summary"),
            ("relabel_direct", "prefetch|direct demand"),
            ("schedule_coordinate", "native lifecycle semantics"),
            ("burst_coordinate_range", "invalid G10 burst evidence"),
            (
                "native_coordinate_range",
                "orphan or inconsistent G10 native mapping",
            ),
            ("warmup_phase", "warmup lifecycle phase"),
            ("occupancy_phase", "occupancy.*phase"),
            ("linked_uncovered_hit", "prefetch"),
            ("queue_age", "queue selection semantics"),
            ("queue_orphan", "queue evidence leaves live entries"),
            ("queue_clock", "canonical clock edge"),
            ("queue_external_index", "queue provider selection"),
            ("queue_policy", "queue lifecycle semantics"),
        )
        for mutation, message in mutations:
            with self.subTest(mutation=mutation):
                temporary, fixture = self.fixture()
                self.addCleanup(temporary.cleanup)
                if mutation == "orphan_mapping":
                    rows = fixture.read("mapping_events.csv")
                    rows[1][3] = "9"
                    fixture.rewrite("mapping_events.csv", rows)
                elif mutation == "missing_callback":
                    rows = fixture.read("dram_events.csv")
                    fixture.rewrite("dram_events.csv", rows[:-1])
                elif mutation == "response_tag":
                    rows = fixture.read("response_events.csv")
                    rows[1][8] = "78"
                    fixture.rewrite("response_events.csv", rows)
                elif mutation == "clock_gap":
                    rows = fixture.read("clock_events.csv")
                    rows[1][2] = "3"
                    fixture.rewrite("clock_events.csv", rows)
                elif mutation == "duplicate_warmup":
                    rows = fixture.read("warmup_events.csv")
                    duplicate = next(
                        row for row in rows[1:] if row[0] == "dram_issue"
                    )
                    rows.append(duplicate)
                    fixture.rewrite("warmup_events.csv", rows)
                elif mutation == "clock_period":
                    rows = fixture.read("clock_events.csv")
                    target = next(
                        row
                        for row in rows[1:]
                        if row[1] == "main" and row[2] == "7"
                    )
                    target[0] = "12"
                    fixture.rewrite("clock_events.csv", rows)
                    for name in (
                        "response_events.csv",
                        "consumer_events.csv",
                    ):
                        joined = fixture.read(name)
                        joined[1][0] = "12"
                        fixture.rewrite(name, joined)
                elif mutation in (
                    "summary_count",
                    "summary_final",
                    "boolean_summary",
                    "inflight_window",
                    "bridge_capacity",
                    "queue_depth_summary",
                    "consumer_config",
                    "mapping_config",
                    "prefetch_config",
                    "link_framing",
                    "case_identity",
                ):
                    backend = json.loads(
                        (Path(temporary.name) / "backend.json").read_text(
                            encoding="utf-8"
                        )
                    )
                    if mutation == "summary_count":
                        backend["scheduler_measured_transactions"] = 3
                    elif mutation == "summary_final":
                        backend["main_cycles"] = 13
                    elif mutation == "boolean_summary":
                        backend["warmup_requests"] = True
                    elif mutation == "inflight_window":
                        backend["max_in_flight"] = 0
                    elif mutation == "bridge_capacity":
                        backend["native_bridge_capacity"] = 3
                    elif mutation == "queue_depth_summary":
                        backend["memory_queue_depth"] = 3
                    elif mutation == "consumer_config":
                        backend["consumer_numerator"] = 4
                    elif mutation == "mapping_config":
                        backend["mapping_policy_id"] = 5
                    elif mutation == "prefetch_config":
                        backend["prefetch_policy_id"] = 4
                    elif mutation == "link_framing":
                        backend["link_header_bytes"] = 8
                    else:
                        backend["execution_case_id"] = "not-a-digest"
                    fixture.write_backend(backend)
                elif mutation == "relabel_direct":
                    rows = fixture.read("burst_events.csv")
                    rows[1][10] = "1"
                    fixture.rewrite("burst_events.csv", rows)
                    rows = fixture.read("mapping_events.csv")
                    for row in rows[1:]:
                        row[7] = "1"
                    fixture.rewrite("mapping_events.csv", rows)
                    rows = fixture.read("dram_events.csv")
                    for row in rows[1:]:
                        row[8] = "1"
                    fixture.rewrite("dram_events.csv", rows)
                elif mutation == "schedule_coordinate":
                    rows = fixture.read("dram_events.csv")
                    schedule = next(
                        row for row in rows[1:] if row[0] == "schedule"
                    )
                    schedule[13] = "1"
                    fixture.rewrite("dram_events.csv", rows)
                elif mutation == "burst_coordinate_range":
                    rows = fixture.read("burst_events.csv")
                    rows[1][15] = "64"
                    fixture.rewrite("burst_events.csv", rows)
                elif mutation == "native_coordinate_range":
                    rows = fixture.read("mapping_events.csv")
                    rows[1][14] = "128"
                    fixture.rewrite("mapping_events.csv", rows)
                elif mutation == "warmup_phase":
                    rows = fixture.read("warmup_events.csv")
                    request = next(
                        row
                        for row in rows[1:]
                        if row[0] == "request_accept"
                    )
                    request[13] = "3"
                    fixture.rewrite("warmup_events.csv", rows)
                elif mutation == "occupancy_phase":
                    rows = fixture.read("occupancy_events.csv")
                    rows[1][4] = "7"
                    fixture.rewrite("occupancy_events.csv", rows)
                elif mutation == "linked_uncovered_hit":
                    backend = json.loads(
                        (Path(temporary.name) / "backend.json").read_text(
                            encoding="utf-8"
                        )
                    )
                    backend["topology"] = "linked"
                    backend["link_header_bytes"] = 8
                    backend["link_error_seed"] = 1
                    backend["measurement_link_cycles"] = 4
                    backend["rtl_wire_bytes"] = 272
                    fixture.write_backend(backend)
                    rows = fixture.read("burst_events.csv")
                    rows[1][3] = str(1 << 31)
                    rows[1][4] = str(1 << 31)
                    rows[1][7] = "128"
                    rows[1][10] = "1"
                    fixture.rewrite("burst_events.csv", rows)
                    rows = fixture.read("mapping_events.csv")
                    for index, row in enumerate(rows[1:]):
                        row[3] = str(1 << 31)
                        row[7] = "1"
                        row[8] = str(128 + 64 * index)
                        row[9] = str(128 + 64 * index)
                    fixture.rewrite("mapping_events.csv", rows)
                    rows = fixture.read("dram_events.csv")
                    for row in rows[1:]:
                        native_index = int(row[7])
                        row[5] = str(1 << 31)
                        row[8] = "1"
                        row[9] = str(128 + 64 * native_index)
                    fixture.rewrite("dram_events.csv", rows)
                    rows = fixture.read("queue_events.csv")
                    for row in rows[1:]:
                        row[5] = str(1 << 31)
                        row[6] = str(1 << 31)
                        row[8] = "1"
                    fixture.rewrite("queue_events.csv", rows)
                elif mutation == "queue_age":
                    rows = fixture.read("queue_events.csv")
                    rows[2][11] = "2"
                    fixture.rewrite("queue_events.csv", rows)
                elif mutation == "queue_orphan":
                    rows = fixture.read("queue_events.csv")
                    fixture.rewrite("queue_events.csv", rows[:-1])
                elif mutation == "queue_clock":
                    rows = fixture.read("queue_events.csv")
                    rows[2][1] = "10"
                    fixture.rewrite("queue_events.csv", rows)
                elif mutation == "queue_external_index":
                    rows = fixture.read("queue_events.csv")
                    rows[2][7] = "1"
                    fixture.rewrite("queue_events.csv", rows)
                elif mutation == "queue_policy":
                    rows = fixture.read("queue_events.csv")
                    rows[2][16] = "1"
                    fixture.rewrite("queue_events.csv", rows)
                with self.assertRaisesRegex(ValueError, message):
                    validate_raw_evidence(ROOT, Path(temporary.name))

    def test_required_ledger_cannot_be_missing(self) -> None:
        temporary, _fixture = self.fixture()
        self.addCleanup(temporary.cleanup)
        (Path(temporary.name) / "mapping_events.csv").unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            validate_raw_evidence(ROOT, Path(temporary.name))

    def test_prefetch_lifecycle_mutations_fail(self) -> None:
        def row(event: str, cycle: int, operation: int, **values: int):
            result = {
                "event": event,
                "time_fs": cycle,
                "domain_cycle": cycle,
                "rtl_cycle": cycle if event == "command" else cycle - 1,
                "epoch": 1,
                "request_id_valid": 0,
                "request_id": 0,
                "demand_request_valid": 0,
                "demand_request_id": 0,
                "stream_id": 2,
                "tile_id": 3,
                "address_bytes": 128,
                "length_bytes": 128,
                "line_index": 1,
                "slot_id": 0,
                "generation": 1,
                "buffer_operation": operation,
                "accepted": 0,
                "deduplicated": 0,
                "no_slot": 0,
                "invalid": 0,
                "hit": 0,
                "joined": 0,
                "miss": 0,
                "useful": 0,
                "id_exhausted": 0,
                "drain_violation": 0,
                "wasted_lines": 0,
                "external_deduplicate": 0,
                "data_tag": 0,
                "run_phase": 4,
            }
            result.update(values)
            return result

        rows = [
            row("command", 1, 0),
            row("result", 2, 0, accepted=1),
            row("issue", 3, 0, request_id_valid=1, request_id=99),
            row("command", 4, 2, request_id_valid=1, request_id=99),
            row(
                "result", 5, 2, request_id_valid=1,
                request_id=99, accepted=1,
            ),
            row("command", 6, 1, demand_request_valid=1),
            row(
                "result", 7, 1, demand_request_valid=1,
                hit=1, useful=1,
            ),
            row("command", 8, 3),
            row("result", 9, 3, accepted=1),
        ]
        _validate_prefetch(rows, epoch=1)
        mutations = (
            ("missing_result", "command lacks result"),
            ("fill_id", "fill lacks issue"),
            ("useful", "lifecycle conservation"),
            ("candidate", "candidate outcome"),
            ("identity", "command/result identity"),
        )
        for mutation, message in mutations:
            changed = [dict(item) for item in rows]
            if mutation == "missing_result":
                changed.pop()
            elif mutation == "fill_id":
                changed[4]["request_id"] = 100
            elif mutation == "useful":
                changed[6]["useful"] = 0
            elif mutation == "candidate":
                changed[1]["accepted"] = 0
            else:
                changed[4]["address_bytes"] = 256
            with self.subTest(mutation=mutation):
                with self.assertRaisesRegex(ValueError, message):
                    _validate_prefetch(changed, epoch=1)

    def test_link_lifecycle_mutations_fail(self) -> None:
        def packet(direction: int, start: int) -> list[dict[str, int | str]]:
            result: list[dict[str, int | str]] = []
            state = {
                "debit": (2, 1, 0, 0),
                "beat": (1, 1, 0, 0),
                "rx_enqueue": (1, 1, 0, 1),
                "rx_dequeue": (1, 1, 1, 0),
                "credit_return": (1, 2, 0, 0),
            }
            schedule = (
                ("debit", start, 0),
                ("beat", start + 1, 0),
                ("beat", start + 2, 1),
                ("beat", start + 3, 2),
                ("rx_enqueue", start + 5, 0),
                ("rx_dequeue", start + 6, 0),
                ("credit_return", start + 8, 0),
            )
            for event, cycle, beat_index in schedule:
                before_credit, after_credit, before_fifo, after_fifo = (
                    state[event]
                )
                result.append(
                    {
                        "event": event,
                        "time_fs": cycle,
                        "link_cycle": cycle,
                        "epoch": 1,
                        "direction": direction,
                        "lane": 0,
                        "request_id": 7,
                        "sequence_id": 9,
                        "transport_ordinal": 0,
                        "payload_bytes": 0 if direction == 0 else 128,
                        "wire_bytes": 24,
                        "crc_bad": 0,
                        "beat_index": beat_index,
                        "beat_count": 3,
                        "credits_before": before_credit,
                        "credits_after": after_credit,
                        "rx_fifo_before": before_fifo,
                        "rx_fifo_after": after_fifo,
                        "link_count": 1,
                        "link_width_bits": 64,
                        "fixed_latency_cycles": 2,
                        "fifo_depth": 4,
                        "credit_depth": 2,
                        "credit_return_cycles": 2,
                        "run_phase": 4,
                    }
                )
            return result

        rows = packet(0, 1) + packet(1, 10)
        _, _, _, configuration = _validate_link(
            rows,
            epoch=1,
            topology="linked",
            expected_packets_per_direction=1,
        )
        report = {
            "topology": "linked",
            "link_period_fs": 14_000_000,
            "measured_link_configuration": {
                **configuration,
                "header_bytes": 8,
                "crc_bytes": 0,
                "error_rate_ppm": 0,
                "error_seed": 1,
            },
        }
        self.assertTrue(validate_l_factor(report, 1, 64)["valid"])
        self.assertTrue(validate_ll_factor(report, 2)["valid"])
        self.assertTrue(validate_lf_factor(report, 4)["valid"])
        self.assertTrue(validate_lr_factor(report, 14_000_000)["valid"])
        for validator, arguments in (
            (validate_l_factor, (2, 64)),
            (validate_ll_factor, (4,)),
            (validate_lf_factor, (8,)),
            (validate_lr_factor, (10_000_000,)),
        ):
            with self.assertRaisesRegex(ValueError, "mismatch"):
                validator(report, *arguments)
        mutations = (
            ("missing_return", "packet lifecycle"),
            ("beat_gap", "packet lifecycle"),
            ("latency", "packet lifecycle"),
            ("state", "state transition"),
            ("continuity", "state continuity"),
            ("config", "configuration"),
            ("cardinality", "packet conservation"),
            ("selection", "row semantics"),
            ("direct", "direct topology"),
        )
        for mutation, message in mutations:
            changed = [dict(item) for item in rows]
            topology = "linked"
            if mutation == "missing_return":
                changed.pop(6)
            elif mutation == "beat_gap":
                changed[2]["beat_index"] = 2
            elif mutation == "latency":
                changed[4]["link_cycle"] = 5
                changed[4]["time_fs"] = 5
            elif mutation == "state":
                changed[0]["credits_after"] = 2
            elif mutation == "continuity":
                changed[1]["credits_before"] = 2
                changed[1]["credits_after"] = 2
            elif mutation == "config":
                changed[-1]["fixed_latency_cycles"] = 3
            elif mutation == "cardinality":
                changed = changed[:7]
            elif mutation == "selection":
                for row in changed:
                    row["lane"] = 1
                    row["link_count"] = 2
            else:
                topology = "direct"
            with self.subTest(mutation=mutation):
                with self.assertRaisesRegex(ValueError, message):
                    _validate_link(
                        changed,
                        epoch=1,
                        topology=topology,
                        expected_packets_per_direction=1,
                    )

    def test_queue_provider_replay_and_qp_gate(self) -> None:
        def row(
            event: str,
            cycle: int,
            request_id: int,
            burst_index: int,
            index: int,
            before: int,
            after: int,
            policy_id: int,
            *,
            accepted_cycle: int,
        ) -> dict[str, int | str]:
            return {
                "event": event,
                "time_fs": cycle,
                "domain_cycle": cycle,
                "rtl_cycle": cycle,
                "epoch": 1,
                "request_id": request_id,
                "sequence_id": request_id,
                "external_burst_index": burst_index,
                "traffic_class": 0,
                "index": index,
                "accepted_rtl_cycle": accepted_cycle,
                "selected_age": (
                    0 if event == "accept" else cycle - accepted_cycle
                ),
                "priority": burst_index,
                "eligible_count": before,
                "occupancy_before": before,
                "occupancy_after": after,
                "policy_id": policy_id,
                "accept_fire": int(event == "accept"),
                "select_fire": int(event == "select"),
                "run_phase": 4,
            }

        for policy, policy_id, first_id, first_index in (
            ("fifo", 0, 10, 0),
            ("age_aware_fifo", 1, 10, 0),
            ("priority", 2, 11, 1),
        ):
            second_id = 11 if first_id == 10 else 10
            rows = [
                row("accept", 1, 10, 0, 0, 0, 1, policy_id,
                    accepted_cycle=1),
                row("accept", 2, 11, 3, 1, 1, 2, policy_id,
                    accepted_cycle=2),
                row(
                    "select", 3, first_id, 0 if first_id == 10 else 3,
                    first_index, 2, 1, policy_id,
                    accepted_cycle=1 if first_id == 10 else 2,
                ),
                row(
                    "select", 4, second_id, 3 if second_id == 11 else 0,
                    0, 1, 0, policy_id,
                    accepted_cycle=2 if second_id == 11 else 1,
                ),
            ]
            with self.subTest(policy=policy):
                result = _validate_queue(
                    rows,
                    epoch=1,
                    topology="direct",
                    bursts=None,
                )
                report = {
                    "measured_queue_contention_selections": result[3],
                    "measured_queue_distinct_priority_contention_selections":
                    result[4],
                    "measured_queue_policy_id": result[5],
                }
                self.assertTrue(validate_qp_factor(report, policy)["valid"])
                changed = [dict(item) for item in rows]
                changed[2]["index"] = 1 - first_index
                with self.assertRaisesRegex(
                    ValueError, "provider selection"
                ):
                    _validate_queue(
                        changed,
                        epoch=1,
                        topology="direct",
                        bursts=None,
                    )

        with self.assertRaisesRegex(ValueError, "lacks a measured"):
            validate_qp_factor(
                {
                    "measured_queue_contention_selections": 0,
                    "measured_queue_distinct_priority_contention_selections":
                    0,
                    "measured_queue_policy_id": 0,
                },
                "fifo",
            )
        with self.assertRaisesRegex(ValueError, "distinct-priority"):
            validate_qp_factor(
                {
                    "measured_queue_contention_selections": 1,
                    "measured_queue_distinct_priority_contention_selections":
                    0,
                    "measured_queue_policy_id": 2,
                },
                "priority",
            )


if __name__ == "__main__":
    unittest.main()
