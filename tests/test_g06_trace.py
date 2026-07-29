from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import tempfile
import unittest

from varp import g06_trace


def trace_line(
    cycle: int,
    command: str,
    channel: int,
    *,
    rank: int = 0,
    bankgroup: int = 0,
    bank: int = 0,
    row: int = 0x10,
    column: int = 0,
) -> str:
    return (
        f"{cycle} {command} {channel} {rank} {bankgroup} {bank} "
        f"{row:#x} {column:#x}"
    )


def valid_trace(channel: int) -> str:
    if channel == 0:
        return "\n".join(
            [
                trace_line(0, "activate", 0),
                trace_line(11, "read", 0),
                trace_line(15, "read", 0, column=1),
                trace_line(20, "precharge", 0),
                trace_line(31, "activate", 0, row=0x11),
                trace_line(42, "write", 0, row=0x11),
            ]
        )
    return "\n".join(
        [
            trace_line(0, "activate", 1, row=0x20),
            trace_line(11, "read", 1, row=0x20),
            trace_line(20, "precharge", 1, row=0x20),
        ]
    )


def channel_stats(channel: int) -> dict[str, object]:
    if channel == 0:
        reads, writes, read_hits, write_hits = 2, 1, 1, 0
    else:
        reads, writes, read_hits, write_hits = 1, 0, 0, 0
    return {
        "channel": channel,
        "num_cycles": 60,
        "num_read_cmds": reads,
        "num_write_cmds": writes,
        "num_act_cmds": 2 if channel == 0 else 1,
        "num_pre_cmds": 1,
        "num_ref_cmds": 0,
        "num_refb_cmds": 0,
        "num_srefe_cmds": 0,
        "num_srefx_cmds": 0,
        "num_read_row_hits": read_hits,
        "num_write_row_hits": write_hits,
        "average_bandwidth": 1.25,
        "read_latency": {"15": reads},
    }


def final_stats(channels: int = 2) -> dict[str, object]:
    return {
        str(channel): channel_stats(channel)
        for channel in range(channels)
    }


class G06TraceValidationTest(unittest.TestCase):
    def test_valid_multichannel_evidence_and_metrics(self) -> None:
        traces = {
            channel: g06_trace.parse_command_trace(
                valid_trace(channel),
                expected_channel=channel,
            )
            for channel in range(2)
        }
        metrics = g06_trace.validate_dram_evidence(
            final_stats(),
            traces,
            channels=2,
        )
        self.assertEqual(set(metrics), {0, 1})
        self.assertEqual(metrics[0].read_commands, 2)
        self.assertEqual(metrics[0].write_commands, 1)
        self.assertEqual(metrics[0].row_hits, 1)
        self.assertEqual(metrics[0].row_misses, 2)
        self.assertEqual(metrics[0].row_hit_ratio, 1 / 3)
        self.assertEqual(metrics[0].busy_cycles, 12)
        self.assertEqual(metrics[0].busy_ratio, 0.2)
        self.assertEqual(metrics[1].row_hits, 0)
        self.assertEqual(metrics[1].row_misses, 1)
        self.assertEqual(metrics[1].busy_cycles, 4)

    def test_all_command_counters_are_trace_backed(self) -> None:
        records = g06_trace.parse_command_trace(
            valid_trace(0), expected_channel=0
        )
        forged = channel_stats(0)
        forged["num_act_cmds"] = 999
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "num_act_cmds trace count"
        ):
            g06_trace.validate_channel_trace(
                forged, records, channel=0
            )

    def test_busy_intervals_are_latency_shifted_and_clipped(self) -> None:
        records = g06_trace.parse_command_trace(
            valid_trace(0),
            expected_channel=0,
        )
        stats = channel_stats(0)
        stats.update(
            {
                "num_cycles": 28,
                "num_read_cmds": 0,
                "num_write_cmds": 1,
                "num_act_cmds": 1,
                "num_pre_cmds": 0,
                "num_read_row_hits": 0,
                "num_write_row_hits": 0,
            }
        )
        metrics = g06_trace.validate_channel_trace(
            stats,
            records,
            channel=0,
            measurement_start_cycle=24,
            measurement_end_cycle=52,
        )
        # READ@11 contributes [24,26), READ@15 [26,30), and WRITE@42
        # contributes [50,52). Commands before the window affect bus state
        # without being counted as commands in reset-window final statistics.
        self.assertEqual(metrics.busy_cycles, 8)
        self.assertEqual(metrics.busy_ratio, 8 / 28)
        self.assertEqual(metrics.read_commands, 0)
        self.assertEqual(metrics.write_commands, 1)

    def test_no_data_commands_has_undefined_row_ratio(self) -> None:
        stats = {
            "channel": 0,
            "num_cycles": 10,
            "num_read_cmds": 0,
            "num_write_cmds": 0,
            "num_act_cmds": 0,
            "num_pre_cmds": 0,
            "num_ref_cmds": 0,
            "num_refb_cmds": 0,
            "num_srefe_cmds": 0,
            "num_srefx_cmds": 0,
            "num_read_row_hits": 0,
            "num_write_row_hits": 0,
        }
        metrics = g06_trace.validate_channel_trace(
            stats,
            (),
            channel=0,
        )
        self.assertIsNone(metrics.row_hit_ratio)
        self.assertEqual(metrics.busy_cycles, 0)
        self.assertEqual(metrics.busy_ratio, 0)

    def test_final_json_requires_exact_channels_and_finite_values(self) -> None:
        missing = final_stats()
        del missing["1"]
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "channels differ"
        ):
            g06_trace.validate_final_stats(missing, 2)

        extra = final_stats()
        extra["2"] = channel_stats(2)
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "channels differ"
        ):
            g06_trace.validate_final_stats(extra, 2)

        wrong_identity = final_stats()
        wrong_identity["1"]["channel"] = 0
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "embedded channel"
        ):
            g06_trace.validate_final_stats(wrong_identity, 2)

        nonfinite = final_stats()
        nonfinite["0"]["average_bandwidth"] = math.inf
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "finite numeric"
        ):
            g06_trace.validate_final_stats(nonfinite, 2)

        undefined = final_stats()
        undefined["0"]["write_latency"] = None
        g06_trace.validate_final_stats(undefined, 2)

        noninteger = final_stats()
        noninteger["0"]["num_cycles"] = 60.0
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "nonnegative integer"
        ):
            g06_trace.validate_final_stats(noninteger, 2)

    def test_loader_rejects_duplicate_keys_and_nan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            duplicate = Path(directory) / "duplicate.json"
            duplicate.write_text(
                '{"0":{"channel":0},"0":{"channel":0}}',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                g06_trace.TraceEvidenceError, "duplicate JSON key"
            ):
                g06_trace.load_final_stats(duplicate, 1)

            nan = Path(directory) / "nan.json"
            nan.write_text(
                json.dumps(final_stats(1)).replace("1.25", "NaN"),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                g06_trace.TraceEvidenceError, "non-finite JSON"
            ):
                g06_trace.load_final_stats(nan, 1)

    def test_loaded_final_stats_compose_with_complete_validator(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "final.json"
            path.write_text(json.dumps(final_stats()), encoding="utf-8")
            loaded = g06_trace.load_final_stats(path, 2)
            traces = {
                channel: g06_trace.parse_command_trace(
                    valid_trace(channel),
                    expected_channel=channel,
                )
                for channel in range(2)
            }
            metrics = g06_trace.validate_dram_evidence(
                loaded,
                traces,
                channels=2,
            )
            self.assertEqual(metrics[0].busy_cycles, 12)

    def test_parser_rejects_malformed_and_wrong_channel_trace(self) -> None:
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "eight fields"
        ):
            g06_trace.parse_command_trace("0 read 0 0 0 0 0x10")
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "unknown command"
        ):
            g06_trace.parse_command_trace(
                trace_line(0, "invented", 0)
            )
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "strictly increase"
        ):
            g06_trace.parse_command_trace(
                "\n".join(
                    [
                        trace_line(1, "activate", 0),
                        trace_line(1, "read", 0),
                    ]
                )
            )
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "trace file channel"
        ):
            g06_trace.parse_command_trace(
                trace_line(0, "activate", 1),
                expected_channel=0,
            )
        refresh = g06_trace.parse_command_trace(
            trace_line(
                1,
                "refresh",
                -1,
                bankgroup=-1,
                bank=-1,
                row=-1,
                column=-1,
            ),
            expected_channel=0,
        )
        self.assertEqual(refresh[0].row, -1)

    def test_read_write_counter_forgery_is_rejected(self) -> None:
        records = g06_trace.parse_command_trace(
            valid_trace(0),
            expected_channel=0,
        )
        stats = channel_stats(0)
        stats["num_read_cmds"] = 3
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "num_read_cmds trace count"
        ):
            g06_trace.validate_channel_trace(
                stats,
                records,
                channel=0,
            )

        stats = channel_stats(0)
        stats["num_write_cmds"] = 0
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "num_write_cmds trace count"
        ):
            g06_trace.validate_channel_trace(
                stats,
                records,
                channel=0,
            )

    def test_row_hit_counter_and_open_row_forgery_are_rejected(self) -> None:
        records = g06_trace.parse_command_trace(
            valid_trace(0),
            expected_channel=0,
        )
        stats = channel_stats(0)
        stats["num_read_row_hits"] = 0
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "read row hits"
        ):
            g06_trace.validate_channel_trace(
                stats,
                records,
                channel=0,
            )

        wrong_row = valid_trace(0).replace(
            trace_line(15, "read", 0, column=1),
            trace_line(15, "read", 0, row=0x12, column=1),
        )
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "not to the open row"
        ):
            g06_trace.validate_channel_trace(
                channel_stats(0),
                g06_trace.parse_command_trace(
                    wrong_row,
                    expected_channel=0,
                ),
                channel=0,
            )

    def test_overlapping_data_intervals_are_rejected(self) -> None:
        forged = "\n".join(
            [
                trace_line(0, "activate", 0),
                trace_line(11, "read", 0),
                # READ data is [22,26); WRITE data is [24,28).
                trace_line(16, "write", 0),
            ]
        )
        stats = {
            "channel": 0,
            "num_cycles": 40,
            "num_read_cmds": 1,
            "num_write_cmds": 1,
            "num_act_cmds": 1,
            "num_pre_cmds": 0,
            "num_ref_cmds": 0,
            "num_refb_cmds": 0,
            "num_srefe_cmds": 0,
            "num_srefx_cmds": 0,
            "num_read_row_hits": 0,
            "num_write_row_hits": 1,
        }
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "overlapping data intervals"
        ):
            g06_trace.validate_channel_trace(
                stats,
                g06_trace.parse_command_trace(
                    forged,
                    expected_channel=0,
                ),
                channel=0,
            )

    def test_forged_refresh_address_shape_is_rejected(self) -> None:
        stats = {
            "channel": 0,
            "num_cycles": 10,
            "num_read_cmds": 0,
            "num_write_cmds": 0,
            "num_act_cmds": 0,
            "num_pre_cmds": 0,
            "num_ref_cmds": 1,
            "num_refb_cmds": 0,
            "num_srefe_cmds": 0,
            "num_srefx_cmds": 0,
            "num_read_row_hits": 0,
            "num_write_row_hits": 0,
        }
        forged = g06_trace.parse_command_trace(
            trace_line(1, "refresh", -1),
            expected_channel=0,
        )
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "invalid refresh"
        ):
            g06_trace.validate_channel_trace(
                stats,
                forged,
                channel=0,
            )

    def test_refresh_precharge_all_shape_closes_rank(self) -> None:
        records = g06_trace.parse_command_trace(
            "\n".join(
                [
                    trace_line(1, "activate", 0),
                    trace_line(
                        2,
                        "precharge",
                        -1,
                        row=-1,
                        column=-1,
                    ),
                    trace_line(
                        3,
                        "refresh",
                        -1,
                        bankgroup=-1,
                        bank=-1,
                        row=-1,
                        column=-1,
                    ),
                ]
            ),
            expected_channel=0,
        )
        stats = {
            "channel": 0,
            "num_cycles": 10,
            "num_read_cmds": 0,
            "num_write_cmds": 0,
            "num_act_cmds": 1,
            "num_pre_cmds": 1,
            "num_ref_cmds": 1,
            "num_refb_cmds": 0,
            "num_srefe_cmds": 0,
            "num_srefx_cmds": 0,
            "num_read_row_hits": 0,
            "num_write_row_hits": 0,
        }
        metrics = g06_trace.validate_channel_trace(
            stats, records, channel=0
        )
        self.assertEqual(metrics.busy_cycles, 0)

    def test_measurement_and_trace_channel_sets_are_conserved(self) -> None:
        records = {
            0: g06_trace.parse_command_trace(
                valid_trace(0),
                expected_channel=0,
            )
        }
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "trace channels differ"
        ):
            g06_trace.validate_dram_evidence(
                final_stats(),
                records,
                channels=2,
            )

        stats = channel_stats(0)
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "measurement window"
        ):
            g06_trace.validate_channel_trace(
                stats,
                records[0],
                channel=0,
                measurement_start_cycle=0,
                measurement_end_cycle=59,
            )

        late = g06_trace.parse_command_trace(
            valid_trace(0) + "\n" + trace_line(60, "activate", 0, row=0x30),
            expected_channel=0,
        )
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "after final DRAM cycle"
        ):
            g06_trace.validate_channel_trace(
                channel_stats(0),
                late,
                channel=0,
            )

    def test_cross_channel_cycle_count_mismatch_is_rejected(self) -> None:
        stats = copy.deepcopy(final_stats())
        stats["1"]["num_cycles"] = 59
        traces = {
            channel: g06_trace.parse_command_trace(
                valid_trace(channel),
                expected_channel=channel,
            )
            for channel in range(2)
        }
        with self.assertRaisesRegex(
            g06_trace.TraceEvidenceError, "disagree on num_cycles"
        ):
            g06_trace.validate_dram_evidence(
                stats,
                traces,
                channels=2,
            )


if __name__ == "__main__":
    unittest.main()
