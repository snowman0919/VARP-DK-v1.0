from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from varp import g06
from varp.g06_case import derive_ini
from varp.g06_trace import ChannelTraceMetrics


ROOT = Path(__file__).resolve().parents[1]
BASE = Path(
    os.environ.get("VARP_DRAMSIM3_ROOT", ROOT / "build/deps/DRAMsim3")
) / "configs/DDR3_4Gb_x8_1600.ini"


class G06UnitTest(unittest.TestCase):
    def test_derived_ini_changes_only_channel_count(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for channels in (1, 2, 4):
                result = derive_ini(
                    BASE, root / f"ch{channels}.ini", channels
                )
                self.assertEqual(result["channels"], channels)
                self.assertEqual(
                    len(result["differences"]), 0 if channels == 1 else 1
                )
                if channels != 1:
                    self.assertEqual(
                        result["differences"][0]["derived"],
                        f"channels = {channels}",
                    )
            forged = root / "forged.ini"
            forged.write_text(
                BASE.read_text(encoding="utf-8") + "\n# mutation\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                derive_ini(forged, root / "bad.ini", 2)
            with self.assertRaises(ValueError):
                derive_ini(BASE, root / "bad-channels.ini", 3)

    def test_case_identity_binds_channels_and_request_count(self) -> None:
        identities = {
            g06._case_id(channels, requests)
            for channels, requests in g06.CASE_REQUESTS.items()
        }
        self.assertEqual(len(identities), 3)
        self.assertTrue(
            all(
                len(value) == 64
                and set(value) <= set("0123456789abcdef")
                for value in identities
            )
        )

    def test_metric_rows_are_registry_valid_and_channel_scoped(self) -> None:
        summary = {
            "sim_time_fs": 100,
            "main_cycles": 10,
            "link_cycles": 9,
            "memory_fpga_cycles": 8,
            "dram_cycles": 12,
            "measurement_start_dram_cycle": 3,
            "accepted_requests": 1,
            "parent_requests_issued": 1,
            "internal_bursts_issued": 1,
            "completed_requests": 1,
            "requested_payload_bytes": 64,
            "completed_payload_bytes": 64,
            "delivered_payload_bytes": 64,
            "wire_bytes": 128,
            "memory_command_wait_cycles": 0,
            "link_wait_main_cycles": 0,
            "link_credit_stall_cycles": 0,
            "link_rx_fifo_stall_cycles": 0,
            "main_reorder_wait_main_cycles": 0,
            "starvation_main_cycles": 0,
            "consumer_active_main_cycles": 4,
            "memory_queue_peak_occupancy": 1,
            "memory_queue_occupancy_area": 4,
            "token_peak_occupancy": 1,
        }
        trace = {
            0: ChannelTraceMetrics(
                channel=0,
                num_cycles=12,
                read_commands=1,
                write_commands=0,
                row_hits=0,
                row_misses=1,
                row_hit_ratio=0.0,
                busy_cycles=1,
                busy_ratio=1 / 12,
            )
        }
        rows = g06._metric_rows("unit", 1, 1, summary, trace)
        busy = [
            row for row in rows if row["metric_name"] == "channel_busy_ratio"
        ]
        self.assertEqual(len(busy), 1)
        self.assertEqual(busy[0]["scope"], "channel")
        self.assertEqual(busy[0]["scope_id"], 0)

    def test_processed_figure_is_valid_svg(self) -> None:
        rows = [
            {
                "channels": 1,
                "channel_id": 0,
                "channel_busy_ratio": 0.25,
            },
            {
                "channels": 2,
                "channel_id": 1,
                "channel_busy_ratio": 0.5,
            },
        ]
        ET.fromstring(g06._channel_svg(rows))

    def test_summary_rejects_boolean_or_wrong_contract(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "summary.json"
            path.write_text(
                json.dumps(
                    {"contract_version": "2.0.0", "counter": True}
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                g06._summary(path)
            path.write_text(
                json.dumps(
                    {"contract_version": "1.0.0", "counter": 1}
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                g06._summary(path)

    def test_claim_boundary_remains_explicit(self) -> None:
        audit = g06.expected_claim_audit()
        self.assertEqual(len(audit["claims"]), 2)
        self.assertIn(
            "payload-data correctness or physical write completion",
            audit["prohibited_claims"],
        )


if __name__ == "__main__":
    unittest.main()
