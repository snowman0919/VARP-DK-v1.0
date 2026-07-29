from __future__ import annotations

import copy
from pathlib import Path
import re
import unittest
import xml.etree.ElementTree as ET

from varp import g05
from varp.contracts import validate_g05_raw_event, validate_metric_row


ROOT = Path(__file__).resolve().parents[1]


def valid_rtl_log() -> str:
    lines = []
    for links in (1, 2, 4):
        for width in (32, 64, 128, 256):
            beat_bytes = width // 8
            packet_bytes = (
                (8 + 32 + 128 + 4 + beat_bytes - 1) // beat_bytes
            ) * beat_bytes
            wire_bytes = 32 * packet_bytes
            lines.append(
                "G05_LINK_SWEEP "
                f"links={links} width_bits={width} "
                "sweep_axis=0 fixed_latency_cycles=1 fifo_depth=2 "
                "credit_depth=1 credit_return_cycles=4 packets=32 "
                f"observed_link_cycles={2000 // links + 256 // width} "
                f"busy_beats={wire_bytes // beat_bytes} "
                f"wire_bytes={wire_bytes} credit_stall_cycles=1 "
                "rx_fifo_stall_cycles=0"
            )
    for latency in (1, 2, 4, 8):
        lines.append(
            "G05_LINK_SWEEP links=2 width_bits=64 sweep_axis=1 "
            f"fixed_latency_cycles={latency} fifo_depth=4 "
            "credit_depth=4 credit_return_cycles=4 packets=32 "
            f"observed_link_cycles={400 + latency} busy_beats=704 "
            "wire_bytes=5632 credit_stall_cycles=0 "
            "rx_fifo_stall_cycles=0"
        )
    for depth in (2, 4, 8):
        lines.append(
            "G05_LINK_SWEEP links=2 width_bits=64 sweep_axis=2 "
            "fixed_latency_cycles=2 "
            f"fifo_depth={depth} credit_depth={depth} "
            "credit_return_cycles=4 packets=32 "
            f"observed_link_cycles={500 - depth} busy_beats=704 "
            "wire_bytes=5632 credit_stall_cycles=0 "
            "rx_fifo_stall_cycles=0"
        )
    def raw(event: str, domain: str, cycle: int, fields: str) -> None:
        period, phase = {
            "main": (10_000, 1_000),
            "link": (14_000, 225_000),
            "memory_fpga": (22_000, 1_000),
        }[domain]
        lines.append(
            f"G05_RAW event_type={event} "
            f"sim_time_fs={cycle * period + phase} "
            f"domain={domain} domain_cycle={cycle} {fields}"
        )

    requests = (
        (0, 1, 101, 4096, 64),
        (1, 2, 102, 8192, 128),
        (2, 3, 103, 12288, 32),
    )
    for ordinal, request_id, sequence_id, address, length in requests:
        raw(
            "accepted",
            "main",
            18 + ordinal,
            f"direction=request epoch=3 ordinal={ordinal} "
            f"request_id={request_id} sequence_id={sequence_id} "
            f"address_bytes={address} length_bytes={length}",
        )

    request_debit_cycles = (5, 6, 12)
    request_tx_starts = (6, 7, 13)
    request_rx_cycles = (13, 14, 20)
    request_return_cycles = (17, 18, 24)
    response_debit_cycles = (35, 37, 50)
    response_tx_starts = (36, 38, 51)
    response_rx_cycles = (51, 61, 62)
    response_return_cycles = (55, 65, 66)
    for direction, packet_bytes, debit_cycles, tx_starts, rx_cycles, return_cycles in (
        (
            "request",
            (48, 48, 48),
            request_debit_cycles,
            request_tx_starts,
            request_rx_cycles,
            request_return_cycles,
        ),
        (
            "response",
            (112, 176, 80),
            response_debit_cycles,
            response_tx_starts,
            response_rx_cycles,
            response_return_cycles,
        ),
    ):
        for ordinal, wire_bytes in enumerate(packet_bytes):
            raw(
                "credit_debit",
                "link",
                debit_cycles[ordinal],
                f"direction={direction} epoch=3 ordinal={ordinal} "
                f"link_id={ordinal % 2} "
                f"credit_available={0 if ordinal == 2 else 1}",
            )
            for beat_index in range(wire_bytes // 8):
                raw(
                    "link_tx",
                    "link",
                    tx_starts[ordinal] + beat_index,
                    f"direction={direction} epoch=3 ordinal={ordinal} "
                    f"link_id={ordinal % 2} beat_index={beat_index} "
                    "wire_bytes=8",
                )
            raw(
                "link_rx",
                "link",
                rx_cycles[ordinal],
                f"direction={direction} epoch=3 ordinal={ordinal} "
                f"link_id={ordinal % 2} wire_bytes={wire_bytes}",
            )
            raw(
                "credit_return",
                "link",
                return_cycles[ordinal],
                f"direction={direction} epoch=3 ordinal={ordinal} "
                f"link_id={ordinal % 2} "
                f"credit_available={1 if ordinal == 0 else 2}",
            )

    reorder_schedules = (
        (
            "memory_fpga",
            "request",
            "reorder_insert",
            (23, 24, 27),
            (1, 1, 1),
        ),
        (
            "memory_fpga",
            "request",
            "reorder_release",
            (24, 25, 28),
            (1, 0, 0),
        ),
        ("main", "response", "reorder_insert", (101, 115, 116), (3, 2, 1)),
        ("main", "response", "reorder_release", (102, 116, 117), (2, 1, 0)),
    )
    for domain, direction, event_type, cycles, occupancies in reorder_schedules:
        for ordinal in range(3):
            raw(
                event_type,
                domain,
                cycles[ordinal],
                f"direction={direction} epoch=3 ordinal={ordinal} "
                f"occupancy={occupancies[ordinal]}",
            )

    consume_cycle = 119
    for ordinal, request_id, _, _, length in requests:
        for _ in range(length // 16):
            raw(
                "consumed",
                "main",
                consume_cycle,
                f"epoch=3 ordinal={ordinal} request_id={request_id} "
                "wire_bytes=16",
            )
            consume_cycle += 1
    lines.extend(
        [
            (
                "G05_INTEGRATION_COUNTERS link_cycles=63 "
                "measurement_cycles=62 consumer_active_cycles=14 "
                "accepted=3 terminal=3 buffered=0 delivered=224 "
                "consumed=224 token_peak=3 starvation=0 link_wait=5 "
                "main_reorder_wait=0 ingress_reorder_wait=0 "
                "request_wire=144 response_wire=368 request_busy=18 "
                "response_busy=46 request_credit_stall=0 "
                "response_credit_stall=0 rx_fifo_stall=0 "
                "ingress_duplicates=0 ingress_invalid=0 "
                "ingress_old_epoch=0 main_duplicates=0 main_invalid=0 "
                "main_old_epoch=0"
            ),
            g05.RTL_MARKER,
            "[info] Total number of tests run: 14",
            g05.RTL_SUCCESS_SUMMARY,
            g05.RTL_ALL_PASSED,
        ]
    )
    return "\n".join(lines)


class G05UnitTest(unittest.TestCase):
    def test_crc32c_known_vector_and_packet_shape(self) -> None:
        self.assertEqual(g05.crc32c(b"123456789"), 0xE3069283)
        record = bytes(range(32))
        self.assertEqual(
            g05.packet_crc32c(
                epoch=1,
                transport_ordinal=2,
                record=record,
            ),
            g05.crc32c(
                b"\x01\x00\x00\x00\x02\x00\x00\x00" + record
            ),
        )
        with self.assertRaises(ValueError):
            g05.packet_crc32c(epoch=0, transport_ordinal=0, record=b"x")
        with self.assertRaises(ValueError):
            g05.packet_crc32c(
                epoch=0,
                transport_ordinal=0,
                record=record,
                header_bytes=7,
            )

    def test_rtl_log_parses_complete_conserved_sweep(self) -> None:
        sweep, counters, events = g05.parse_rtl_log(valid_rtl_log())
        self.assertEqual(len(sweep), 19)
        self.assertEqual(
            {
                (row["links"], row["width_bits"])
                for row in sweep
                if row["sweep_axis"] == 0
            },
            {
                (links, width)
                for links in (1, 2, 4)
                for width in (32, 64, 128, 256)
            },
        )
        self.assertEqual(counters["delivered"], 224)
        accepted = [
            event
            for event in events
            if event["event_type"] == "accepted"
        ]
        self.assertEqual(
            [event["transport_ordinal"] for event in accepted],
            [0, 1, 2],
        )

    def test_rtl_log_rejects_marker_only_and_counter_forgery(self) -> None:
        with self.assertRaises(ValueError):
            g05.parse_rtl_log(
                "\n".join(
                    (
                        g05.RTL_MARKER,
                        "[info] Total number of tests run: 14",
                        g05.RTL_SUCCESS_SUMMARY,
                        g05.RTL_ALL_PASSED,
                    )
                )
            )
        forged = valid_rtl_log().replace(
            "wire_bytes=5504 credit_stall_cycles=1",
            "wire_bytes=5500 credit_stall_cycles=1",
            1,
        )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log(forged)
        impossible_busy = valid_rtl_log().replace(
            "observed_link_cycles=2008 busy_beats=1376",
            "observed_link_cycles=1 busy_beats=1376",
            1,
        )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log(impossible_busy)
        impossible_stall = valid_rtl_log().replace(
            "wire_bytes=5504 credit_stall_cycles=1",
            "wire_bytes=5504 credit_stall_cycles=999999",
            1,
        )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log(impossible_stall)
        failed = valid_rtl_log().replace(
            g05.RTL_SUCCESS_SUMMARY,
            (
                "[info] Tests: succeeded 13, failed 1, canceled 0, "
                "ignored 0, pending 0"
            ),
        )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log(failed)

    def test_raw_events_are_full_g05_rows(self) -> None:
        _, _, events = g05.parse_rtl_log(valid_rtl_log())
        rows = g05._raw_events(events)
        self.assertGreater(len(rows), 80)
        self.assertEqual(tuple(rows[0]), g05.RAW_EVENT_FIELDS)
        for row in rows:
            validate_g05_raw_event(row)
        forged = copy.deepcopy(rows[0])
        forged["transport_ordinal"] = None
        with self.assertRaises(ValueError):
            validate_g05_raw_event(forged)
        with self.assertRaises(ValueError):
            g05._raw_events([rows[1], rows[0]])

    def test_raw_event_payload_conservation_is_enforced(self) -> None:
        forged = (
            valid_rtl_log()
            .replace("length_bytes=64", "length_bytes=32", 1)
            .replace("length_bytes=128", "length_bytes=160", 1)
        )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log(forged)
        beat_lines = valid_rtl_log().splitlines()
        final_beat = next(
            line
            for line in beat_lines
            if (
                "event_type=link_tx" in line
                and "direction=request" in line
                and "ordinal=0" in line
                and "beat_index=5" in line
            )
        )
        beat_lines.remove(final_beat)
        for index, line in enumerate(beat_lines):
            if (
                "event_type=link_tx" in line
                and "direction=request" in line
                and "ordinal=0" in line
                and "beat_index=0" in line
            ):
                beat_lines[index] = line.replace(
                    "wire_bytes=8", "wire_bytes=16"
                )
                break
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(beat_lines))

        consume_lines = valid_rtl_log().splitlines()
        consumed_indices = [
            index
            for index, line in enumerate(consume_lines)
            if "event_type=consumed" in line and "ordinal=1" in line
        ]
        del consume_lines[consumed_indices[-1]]
        first = consumed_indices[0]
        consume_lines[first] = consume_lines[first].replace(
            "wire_bytes=16", "wire_bytes=32"
        )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(consume_lines))

        moved_consume = valid_rtl_log().splitlines()
        for index, line in enumerate(moved_consume):
            if "event_type=consumed" in line and "ordinal=0" in line:
                moved_consume[index] = line.replace(
                    "ordinal=0 request_id=1",
                    "ordinal=1 request_id=2",
                )
                break
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(moved_consume))

        moved_response = valid_rtl_log().splitlines()
        for index, line in enumerate(moved_response):
            if (
                "event_type=link_tx" in line
                and "direction=response" in line
                and "ordinal=1" in line
                and "beat_index=21" in line
            ):
                moved_response[index] = (
                    line.replace("ordinal=1", "ordinal=0")
                    .replace("link_id=1", "link_id=0")
                    .replace("beat_index=21", "beat_index=14")
                )
                break
        for index, line in enumerate(moved_response):
            if (
                "event_type=link_rx" in line
                and "direction=response" in line
                and "ordinal=0" in line
            ):
                moved_response[index] = line.replace(
                    "wire_bytes=112", "wire_bytes=120"
                )
            elif (
                "event_type=link_rx" in line
                and "direction=response" in line
                and "ordinal=1" in line
            ):
                moved_response[index] = line.replace(
                    "wire_bytes=176", "wire_bytes=168"
                )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(moved_response))

        wrong_lane = valid_rtl_log().splitlines()
        for index, line in enumerate(wrong_lane):
            if (
                "event_type=link_tx" in line
                and "direction=response" in line
                and "ordinal=0" in line
            ):
                wrong_lane[index] = line.replace("link_id=0", "link_id=1")
                break
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(wrong_lane))

        wrong_epoch = [
            (
                line.replace("epoch=3", "epoch=4")
                if (
                    "direction=response" in line
                    and "ordinal=1" in line
                    and (
                        "event_type=link_tx" in line
                        or "event_type=link_rx" in line
                    )
                )
                else line
            )
            for line in valid_rtl_log().splitlines()
        ]
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(wrong_epoch))

        wrong_credit = []
        for line in valid_rtl_log().splitlines():
            if (
                "event_type=credit_" in line
                and "direction=request" in line
            ):
                line = re.sub(r"ordinal=\d+", "ordinal=0", line)
                line = re.sub(r"link_id=\d+", "link_id=7", line)
            wrong_credit.append(line)
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(wrong_credit))

        wrong_reorder = [
            (
                re.sub(r"ordinal=\d+", "ordinal=0", line)
                if "event_type=reorder_" in line
                else line
            )
            for line in valid_rtl_log().splitlines()
        ]
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(wrong_reorder))

        extra_events = (
            "G05_RAW event_type=link_stall sim_time_fs=9999999 "
            "domain=link domain_cycle=999 direction=request epoch=3 "
            "ordinal=0 link_id=0 credit_available=0 reason=no_credit",
            "G05_RAW event_type=fifo_stall sim_time_fs=9999999 "
            "domain=link domain_cycle=999 direction=response epoch=3 "
            "ordinal=0 link_id=0 occupancy=1 reason=full_fifo",
            "G05_RAW event_type=failed sim_time_fs=9999999 "
            "domain=main domain_cycle=999 direction=response epoch=3 "
            "ordinal=0 request_id=1 sequence_id=101 status=3 "
            "error_code=2 reason=crc",
        )
        for extra in extra_events:
            with self.assertRaises(ValueError):
                g05.parse_rtl_log(valid_rtl_log() + "\n" + extra)

        for old, new in (
            ("epoch=3", "epoch=4"),
            ("domain=main", "domain=link"),
            ("domain=main", "domain=main direction=response"),
        ):
            mutated = valid_rtl_log().splitlines()
            first_consumed = next(
                index
                for index, line in enumerate(mutated)
                if "event_type=consumed" in line
            )
            mutated[first_consumed] = mutated[first_consumed].replace(
                old, new, 1
            )
            with self.assertRaises(ValueError):
                g05.parse_rtl_log("\n".join(mutated))

        wrong_credit_domain = valid_rtl_log().splitlines()
        first_debit = next(
            index
            for index, line in enumerate(wrong_credit_domain)
            if "event_type=credit_debit" in line
        )
        wrong_credit_domain[first_debit] = wrong_credit_domain[
            first_debit
        ].replace("domain=link", "domain=main", 1)
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(wrong_credit_domain))

        extra_field = valid_rtl_log().splitlines()
        first_consumed = next(
            index
            for index, line in enumerate(extra_field)
            if "event_type=consumed" in line
        )
        extra_field[first_consumed] += " sequence_id=999"
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(extra_field))

        missing_cycle = valid_rtl_log().splitlines()
        first_accepted = next(
            index
            for index, line in enumerate(missing_cycle)
            if "event_type=accepted" in line
        )
        missing_cycle[first_accepted] = re.sub(
            r" domain_cycle=\d+", "", missing_cycle[first_accepted], count=1
        )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(missing_cycle))

        wrong_cycle = valid_rtl_log().splitlines()
        wrong_cycle[first_accepted] = re.sub(
            r"domain_cycle=\d+",
            "domain_cycle=999",
            wrong_cycle[first_accepted],
            count=1,
        )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(wrong_cycle))

        consume_before = valid_rtl_log().splitlines()
        moved_cycle = 1
        for index, line in enumerate(consume_before):
            if "event_type=consumed" in line:
                line = re.sub(
                    r"sim_time_fs=\d+",
                    f"sim_time_fs={moved_cycle * 10_000 + 1_000}",
                    line,
                )
                consume_before[index] = re.sub(
                    r"domain_cycle=\d+",
                    f"domain_cycle={moved_cycle}",
                    line,
                )
                moved_cycle += 1
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(consume_before))

        return_before = valid_rtl_log().splitlines()
        for index, line in enumerate(return_before):
            if "event_type=credit_return" in line:
                line = re.sub(
                    r"sim_time_fs=\d+", "sim_time_fs=225000", line
                )
                return_before[index] = re.sub(
                    r"domain_cycle=\d+", "domain_cycle=0", line
                )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(return_before))

        release_before = valid_rtl_log().splitlines()
        for index, line in enumerate(release_before):
            if "event_type=reorder_release" not in line:
                continue
            if "domain=memory_fpga" in line:
                time_fs = 1_000
            else:
                time_fs = 1_000
            line = re.sub(
                r"sim_time_fs=\d+", f"sim_time_fs={time_fs}", line
            )
            release_before[index] = re.sub(
                r"domain_cycle=\d+", "domain_cycle=0", line
            )
        with self.assertRaises(ValueError):
            g05.parse_rtl_log("\n".join(release_before))

    def test_metrics_follow_registry_and_null_rules(self) -> None:
        _, counters, _ = g05.parse_rtl_log(valid_rtl_log())
        rows = g05._metric_rows("unit-run", counters)
        self.assertGreaterEqual(len(rows), 10)
        for row in rows:
            validate_metric_row(row)
        efficiency = next(
            row for row in rows if row["metric_name"] == "payload_efficiency"
        )
        self.assertEqual(efficiency["value"], 224 / 512)
        starvation = next(
            row
            for row in rows
            if row["metric_name"] == "npu_starvation_ratio"
        )
        self.assertEqual(starvation["value"], 0)
        nonzero = copy.deepcopy(counters)
        nonzero["starvation"] = 7
        nonzero["consumer_active_cycles"] = 14
        nonzero_ratio = next(
            row
            for row in g05._metric_rows("unit-run", nonzero)
            if row["metric_name"] == "npu_starvation_ratio"
        )
        self.assertEqual(nonzero_ratio["value"], 0.5)
        zero = copy.deepcopy(counters)
        zero["consumer_active_cycles"] = 0
        null_ratio = next(
            row
            for row in g05._metric_rows("unit-run", zero)
            if row["metric_name"] == "npu_starvation_ratio"
        )
        self.assertIsNone(null_ratio["value"])
        self.assertFalse(null_ratio["valid"])
        self.assertTrue(null_ratio["reason"])
        self.assertEqual(len(g05._case_id()), 64)
        forged = copy.deepcopy(efficiency)
        forged["evidence_type"] = "physical_measured"
        with self.assertRaises(ValueError):
            validate_metric_row(forged)

    def test_sweep_figure_is_accessible_and_table_driven(self) -> None:
        sweep, _, _ = g05.parse_rtl_log(valid_rtl_log())
        rows = g05._sweep_rows(sweep)
        svg = g05._sweep_svg(rows)
        root = ET.fromstring(svg)
        namespace = {"svg": "http://www.w3.org/2000/svg"}
        self.assertIsNotNone(root.find("svg:title", namespace))
        self.assertIsNotNone(root.find("svg:desc", namespace))
        self.assertEqual(len(root.findall("svg:circle", namespace)), 12)
        mutated = copy.deepcopy(rows)
        mutated[0]["observed_link_cycles"] += 1
        self.assertNotEqual(svg, g05._sweep_svg(mutated))

    def test_architecture_svg_and_documents_are_explicit(self) -> None:
        architecture = ROOT / "docs/figures/G05_link_transport.svg"
        root = ET.parse(architecture).getroot()
        namespace = {"svg": "http://www.w3.org/2000/svg"}
        self.assertIsNotNone(root.find("svg:title", namespace))
        self.assertIsNotNone(root.find("svg:desc", namespace))
        stage = (ROOT / "docs/stage_reports/G05.md").read_text(
            encoding="utf-8"
        )
        audit = (ROOT / "docs/claim_audits/G05.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("twelve", stage.lower())
        self.assertIn("physical", audit)
        self.assertIn("rtl_simulated", audit)

    def test_source_exposes_required_counters_and_boundaries(self) -> None:
        rtl = (
            ROOT / "hw/src/main/scala/varp/link/ChipLink.scala"
        ).read_text(encoding="utf-8")
        test = (
            ROOT / "hw/src/test/scala/varp/ChipLinkSpec.scala"
        ).read_text(encoding="utf-8")
        for token in (
            "requestCreditStallCycles",
            "responseCreditStallCycles",
            "memoryIngressInvalidPackets",
            "measurementIntervalMainCycles",
            "ordinalExhausted",
            "tokenPeakOccupancy",
            "G05AsyncLinkSystem",
            "transactionLock",
        ):
            self.assertIn(token, rtl)
        self.assertIn(g05.RTL_MARKER, test.replace('" +\n            "', ""))
        self.assertIn("G05_LINK_SWEEP", test)
        self.assertIn("stalledPayload", test)
        self.assertIn("G05_RAW event_type=link_tx", test)

    def test_claim_boundary_and_correctness_are_closed(self) -> None:
        audit = g05.expected_claim_audit()
        self.assertEqual(audit["claims"][0]["status"], "supported_rtl_sim_claim")
        self.assertIn("board bandwidth", " ".join(audit["prohibited_claims"]))
        correctness = g05.expected_correctness()
        self.assertTrue(correctness["all"])
        self.assertEqual(correctness["sweep_cases"], 19)
        self.assertEqual(correctness["count_width_sweep_cases"], 12)
        self.assertEqual(correctness["sweep_rx_fifo_stalls"], 0)

    def test_input_closure_includes_g05_sources(self) -> None:
        paths = set(g05._inputs(ROOT))
        for path in (
            "docs/chip_link.md",
            "docs/claim_audits/G05.md",
            "docs/decisions/G05_link_transport_contract.md",
            "docs/figures/G05_link_transport.svg",
            "docs/stage_reports/G05.md",
            "hw/src/main/scala/varp/link/ChipLink.scala",
            "hw/src/test/scala/varp/ChipLinkSpec.scala",
            "src/varp/g05.py",
            "tests/test_g05.py",
        ):
            self.assertIn(path, paths)


if __name__ == "__main__":
    unittest.main()
