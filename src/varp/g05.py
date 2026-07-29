"""G05 chip-link RTL evidence generation and independent replay validation."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any

from varp.contracts import (
    validate_g05_raw_event,
    validate_metric_row,
    validate_raw_event_ledger,
)
from varp.doctor import doctor_payload, strict_failures
from varp.g01 import extract_clean_source, git, run_stage, sha256, write_json
from varp.g03 import (
    TOOL_LOCATORS,
    _environment,
    _inputs as g03_inputs,
    parse_checksum_index,
    portable_environment,
    resolve_tool_locator,
    validate_environment,
)
from varp.g04 import (
    _plugin_expectations,
    validate_plugin_result,
    validate_rtl_log as validate_g04_rtl_log,
)
from varp.generated_contract import CONTRACT_SHA256


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUN_ID = "g05-chip-link"
STAGES = (
    "g05_rtl",
    "g04_rtl_regression",
    "schema_check",
    "plugin_check",
    "full_python_regression",
)
RTL_MARKER = (
    "G05_LINK_RTL PASS no_loss=1 backpressure=1 reorder=1 "
    "request_crc=1 response_crc=1 reset=1 multi_clock=1 "
    "ordinal_nonwrap=1 rational_consumer=1 measurement=1 sweep_cases=19"
)
RTL_SUCCESS_SUMMARY = (
    "[info] Tests: succeeded 14, failed 0, canceled 0, ignored 0, pending 0"
)
RTL_ALL_PASSED = "[info] All tests passed."
SWEEP_PREFIX = "G05_LINK_SWEEP "
COUNTER_PREFIX = "G05_INTEGRATION_COUNTERS "
EVENT_PREFIX = "G05_RAW "
SWEEP_KEYS = (
    "links",
    "width_bits",
    "sweep_axis",
    "fixed_latency_cycles",
    "fifo_depth",
    "credit_depth",
    "credit_return_cycles",
    "packets",
    "observed_link_cycles",
    "busy_beats",
    "wire_bytes",
    "credit_stall_cycles",
    "rx_fifo_stall_cycles",
)
INTEGRATION_KEYS = (
    "link_cycles",
    "measurement_cycles",
    "consumer_active_cycles",
    "accepted",
    "terminal",
    "buffered",
    "delivered",
    "consumed",
    "token_peak",
    "starvation",
    "link_wait",
    "main_reorder_wait",
    "ingress_reorder_wait",
    "request_wire",
    "response_wire",
    "request_busy",
    "response_busy",
    "request_credit_stall",
    "response_credit_stall",
    "rx_fifo_stall",
    "ingress_duplicates",
    "ingress_invalid",
    "ingress_old_epoch",
    "main_duplicates",
    "main_invalid",
    "main_old_epoch",
)
RAW_EVENT_FIELDS = (
    "schema_version",
    "event_index",
    "sim_time_fs",
    "domain",
    "domain_cycle",
    "event_type",
    "direction",
    "epoch",
    "transport_ordinal",
    "request_id",
    "sequence_id",
    "tile_id",
    "address_bytes",
    "length_bytes",
    "internal_burst_index",
    "native_transaction_index",
    "native_transaction_count",
    "dram_address_bytes",
    "transaction_bytes",
    "operation",
    "is_write",
    "issue_serial",
    "callback_serial",
    "channel_id",
    "link_id",
    "queue_id",
    "occupancy",
    "credit_available",
    "beat_index",
    "wire_bytes",
    "status",
    "error_code",
    "reason",
)
METRIC_FIELDS = (
    "schema_version",
    "run_id",
    "case_id",
    "repetition",
    "seed",
    "metric_name",
    "scope",
    "scope_id",
    "value",
    "unit",
    "evidence_type",
    "aggregation",
    "valid",
    "reason",
)
REQUIRED = {
    "architecture.svg",
    "checksums.sha256",
    "claim_audit.json",
    "config.resolved.yaml",
    "correctness.json",
    "counters.json",
    "environment.json",
    "git_state.json",
    "link_contract.json",
    "link_sweep.csv",
    "link_sweep.svg",
    "manifest.json",
    "metrics.csv",
    "raw_events.csv",
    "report.md",
    "stage_events.csv",
    "stderr.log",
    "stdout.log",
    "waveform.vcd",
    "waveform_provenance.json",
}
PROHIBITED_CLAIMS = [
    "physical FPGA-to-FPGA latency, signal integrity, or board bandwidth",
    "hardware CRC throughput or error-detection coverage",
    "FPGA synthesis, timing closure, resource, power, or thermal results",
    "DRAM timing, row-buffer, refresh, or DDR bandwidth correctness",
    "end-to-end LLM or product performance",
    "general superiority outside the recorded packet-level model",
]


def crc32c(data: bytes) -> int:
    """Reflected Castagnoli CRC with init/xorout 0xffffffff."""

    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82F63B78 if crc & 1 else 0)
    return crc ^ 0xFFFFFFFF


def packet_crc32c(
    *,
    epoch: int,
    transport_ordinal: int,
    record: bytes,
    header_bytes: int = 8,
) -> int:
    if not 0 <= epoch <= 0xFFFFFFFF:
        raise ValueError("epoch is outside u32")
    if not 0 <= transport_ordinal <= 0xFFFFFFFF:
        raise ValueError("transport ordinal is outside u32")
    if len(record) != 32:
        raise ValueError("link record must be exactly 32 bytes")
    if header_bytes < 8:
        raise ValueError("link header must be at least eight bytes")
    header = (
        epoch.to_bytes(4, "little")
        + transport_ordinal.to_bytes(4, "little")
        + bytes(header_bytes - 8)
    )
    return crc32c(header + record)


def expected_claim_audit() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "claims": [
            {
                "id": "G05-C01",
                "status": "supported_rtl_sim_claim",
                "claim": (
                    "The recorded packet-level RTL sweep compares 1/2/4 "
                    "links, 32/64/128/256-bit widths, fixed latency, and "
                    "FIFO/credit depth for one frozen 32-packet workload."
                ),
                "evidence": [
                    "link_sweep.csv",
                    "link_sweep.svg",
                    "stdout.log",
                ],
            }
        ],
        "build_validation_checks": [
            {
                "id": "G05-B01",
                "status": "supported_rtl_sim_claim",
                "check": (
                    "The bounded SpinalHDL/Verilator suite passes transport, "
                    "credit, reorder, CDC/reset, CRC, ordinal, consumer, and "
                    "measurement properties."
                ),
                "evidence": [
                    "correctness.json",
                    "counters.json",
                    "raw_events.csv",
                    "waveform.vcd",
                ],
            }
        ],
        "prohibited_claims": PROHIBITED_CLAIMS,
    }


def expected_correctness() -> dict[str, Any]:
    return {
        "all": True,
        "clean_git_archive": True,
        "spinal_verilator_passed": True,
        "g04_regression_passed": True,
        "schema_regression_passed": True,
        "plugin_regression_passed": True,
        "full_python_regression_passed": True,
        "no_loss": True,
        "no_duplicate": True,
        "whole_packet_striping": True,
        "backpressure": True,
        "credit_timing": True,
        "reorder": True,
        "request_crc_terminal": True,
        "response_crc_reconstruction": True,
        "multi_clock_cdc": True,
        "async_full_integration": True,
        "coordinated_reset_flush": True,
        "ordinal_nonwrap": True,
        "rational_consumer": True,
        "measurement_completion": True,
        "sweep_cases": 19,
        "count_width_sweep_cases": 12,
        "latency_sensitivity_cases": 4,
        "fifo_sensitivity_cases": 3,
        "sweep_rx_fifo_stalls": 0,
    }


def _parse_pairs(line: str, prefix: str) -> dict[str, int]:
    if not line.startswith(prefix):
        raise ValueError(f"line lacks {prefix.strip()} prefix")
    result: dict[str, int] = {}
    for token in line[len(prefix) :].split():
        if token.count("=") != 1:
            raise ValueError("G05 marker token is malformed")
        key, value = token.split("=")
        if key in result or re.fullmatch(r"\d+", value) is None:
            raise ValueError("G05 marker value is malformed")
        result[key] = int(value)
    return result


def parse_rtl_log(
    log: str,
) -> tuple[list[dict[str, int]], dict[str, int], list[dict[str, int]]]:
    match = re.search(r"Total number of tests run: (\d+)", log)
    if (
        log.count(RTL_MARKER) != 1
        or match is None
        or int(match.group(1)) != 14
        or log.count(RTL_SUCCESS_SUMMARY) != 1
        or log.count(RTL_ALL_PASSED) != 1
        or re.search(r"(?m)(?:\*{3}.*FAILED|\[error\])", log) is not None
    ):
        raise ValueError("G05 RTL log does not prove a successful suite")

    sweep = [
        _parse_pairs(line, SWEEP_PREFIX)
        for line in log.splitlines()
        if line.startswith(SWEEP_PREFIX)
    ]
    expected_pairs = {
        (links, width)
        for links in (1, 2, 4)
        for width in (32, 64, 128, 256)
    }
    if (
        len(sweep) != 19
        or {tuple(row) for row in sweep} != {SWEEP_KEYS}
        or {
            (row["links"], row["width_bits"])
            for row in sweep
            if row["sweep_axis"] == 0
        }
        != expected_pairs
        or {
            row["fixed_latency_cycles"]
            for row in sweep
            if row["sweep_axis"] == 1
        }
        != {1, 2, 4, 8}
        or {
            row["fifo_depth"]
            for row in sweep
            if row["sweep_axis"] == 2
        }
        != {2, 4, 8}
        or sum(row["sweep_axis"] == 0 for row in sweep) != 12
        or sum(row["sweep_axis"] == 1 for row in sweep) != 4
        or sum(row["sweep_axis"] == 2 for row in sweep) != 3
    ):
        raise ValueError("G05 RTL sweep coverage is invalid")
    sweep.sort(
        key=lambda row: (
            row["sweep_axis"],
            row["links"],
            row["width_bits"],
            row["fixed_latency_cycles"],
            row["fifo_depth"],
        )
    )
    for row in sweep:
        beat_bytes = row["width_bits"] // 8
        packet_bytes = (
            (8 + 32 + 128 + 4 + beat_bytes - 1) // beat_bytes
        ) * beat_bytes
        lane_cycle_capacity = (
            row["links"] * row["observed_link_cycles"]
        )
        if (
            row["packets"] != 32
            or row["credit_depth"] > row["fifo_depth"]
            or row["wire_bytes"] != 32 * packet_bytes
            or row["busy_beats"] != row["wire_bytes"] // beat_bytes
            or row["observed_link_cycles"] <= 0
            or row["busy_beats"] > lane_cycle_capacity
            or row["credit_stall_cycles"] > lane_cycle_capacity
            or row["rx_fifo_stall_cycles"] > lane_cycle_capacity
            or row["rx_fifo_stall_cycles"] != 0
        ):
            raise ValueError("G05 RTL sweep counter conservation failed")
        if row["sweep_axis"] == 0 and (
            row["fixed_latency_cycles"] != 1
            or row["fifo_depth"] != 2
            or row["credit_depth"] != 1
            or row["credit_return_cycles"] != 4
            or row["credit_stall_cycles"] <= 0
        ):
            raise ValueError("G05 count/width sweep baseline is invalid")
        if row["sweep_axis"] == 1 and (
            row["links"] != 2
            or row["width_bits"] != 64
            or row["fifo_depth"] != 4
            or row["credit_depth"] != 4
            or row["credit_return_cycles"] != 4
        ):
            raise ValueError("G05 latency sensitivity baseline is invalid")
        if row["sweep_axis"] == 2 and (
            row["links"] != 2
            or row["width_bits"] != 64
            or row["fixed_latency_cycles"] != 2
            or row["credit_depth"] != row["fifo_depth"]
            or row["credit_return_cycles"] != 4
        ):
            raise ValueError("G05 FIFO sensitivity baseline is invalid")

    counter_lines = [
        line for line in log.splitlines() if line.startswith(COUNTER_PREFIX)
    ]
    if len(counter_lines) != 1:
        raise ValueError("G05 integration counter marker is missing")
    counters = _parse_pairs(counter_lines[0], COUNTER_PREFIX)
    if tuple(counters) != INTEGRATION_KEYS:
        raise ValueError("G05 integration counter shape is invalid")
    fixed = {
        "accepted": 3,
        "terminal": 3,
        "buffered": 0,
        "delivered": 224,
        "consumed": 224,
        "request_wire": 144,
        "response_wire": 368,
        "request_busy": 18,
        "response_busy": 46,
        "rx_fifo_stall": 0,
        "ingress_duplicates": 0,
        "ingress_invalid": 0,
        "ingress_old_epoch": 0,
        "main_duplicates": 0,
        "main_invalid": 0,
        "main_old_epoch": 0,
    }
    if any(counters[key] != value for key, value in fixed.items()):
        raise ValueError("G05 integration counters violate conservation")
    if (
        counters["measurement_cycles"] <= 0
        or counters["consumer_active_cycles"] <= 0
        or counters["token_peak"] <= 0
    ):
        raise ValueError("G05 measurement interval counters are invalid")

    marker_rows: list[tuple[int, dict[str, Any]]] = []
    text_fields = {"event_type", "domain", "direction", "reason"}
    aliases = {"ordinal": "transport_ordinal"}
    for source_index, line in enumerate(log.splitlines()):
        if not line.startswith(EVENT_PREFIX):
            continue
        parsed: dict[str, Any] = {}
        for token in line[len(EVENT_PREFIX) :].split():
            if token.count("=") != 1:
                raise ValueError("G05 raw event token is malformed")
            key, value = token.split("=")
            key = aliases.get(key, key)
            if key in parsed or key not in RAW_EVENT_FIELDS:
                raise ValueError("G05 raw event key is invalid")
            if key in text_fields:
                if not value:
                    raise ValueError("G05 raw event text is empty")
                parsed[key] = value
            elif re.fullmatch(r"\d+", value) is None:
                raise ValueError("G05 raw event integer is malformed")
            else:
                parsed[key] = int(value)
        row = {field: None for field in RAW_EVENT_FIELDS}
        row.update(parsed)
        row["schema_version"] = "1.0.0"
        marker_rows.append((source_index, row))
    marker_rows.sort(
        key=lambda item: (item[1]["sim_time_fs"], item[0])
    )
    events = []
    for event_index, (_, row) in enumerate(marker_rows):
        row["event_index"] = event_index
        validate_g05_raw_event(row)
        events.append(row)
    validate_raw_event_ledger(events)
    if Counter(row["event_type"] for row in events) != {
        "accepted": 3,
        "link_tx": 64,
        "link_rx": 6,
        "credit_debit": 6,
        "credit_return": 6,
        "reorder_insert": 6,
        "reorder_release": 6,
        "consumed": 14,
    }:
        raise ValueError("G05 raw event-type histogram is invalid")
    base_event_fields = {
        "schema_version",
        "event_index",
        "sim_time_fs",
        "domain",
        "domain_cycle",
        "event_type",
    }
    event_value_fields = {
        "accepted": {
            "direction",
            "epoch",
            "transport_ordinal",
            "request_id",
            "sequence_id",
            "address_bytes",
            "length_bytes",
        },
        "link_tx": {
            "direction",
            "epoch",
            "transport_ordinal",
            "link_id",
            "beat_index",
            "wire_bytes",
        },
        "link_rx": {
            "direction",
            "epoch",
            "transport_ordinal",
            "link_id",
            "wire_bytes",
        },
        "credit_debit": {
            "direction",
            "epoch",
            "transport_ordinal",
            "link_id",
            "credit_available",
        },
        "credit_return": {
            "direction",
            "epoch",
            "transport_ordinal",
            "link_id",
            "credit_available",
        },
        "reorder_insert": {
            "direction",
            "epoch",
            "transport_ordinal",
            "occupancy",
        },
        "reorder_release": {
            "direction",
            "epoch",
            "transport_ordinal",
            "occupancy",
        },
        "consumed": {
            "epoch",
            "transport_ordinal",
            "request_id",
            "wire_bytes",
        },
    }
    for row in events:
        allowed = base_event_fields | event_value_fields[row["event_type"]]
        if any(
            value is not None and field not in allowed
            for field, value in row.items()
        ):
            raise ValueError("G05 raw event has noncanonical extra fields")
        period_fs, monitor_phase_fs = {
            "main": (10_000, 1_000),
            "link": (14_000, 225_000),
            "memory_fpga": (22_000, 1_000),
        }[row["domain"]]
        if (
            row["domain_cycle"] is None
            or row["sim_time_fs"]
            != row["domain_cycle"] * period_fs + monitor_phase_fs
        ):
            raise ValueError("G05 raw event clock coordinates are invalid")

    accepted = [
        row for row in events if row["event_type"] == "accepted"
    ]
    expected_accepted = [
        {
            "transport_ordinal": 0,
            "request_id": 1,
            "sequence_id": 101,
            "address_bytes": 0x1000,
            "length_bytes": 64,
        },
        {
            "transport_ordinal": 1,
            "request_id": 2,
            "sequence_id": 102,
            "address_bytes": 0x2000,
            "length_bytes": 128,
        },
        {
            "transport_ordinal": 2,
            "request_id": 3,
            "sequence_id": 103,
            "address_bytes": 0x3000,
            "length_bytes": 32,
        },
    ]
    if (
        len(accepted) != 3
        or [
            {
                key: row[key]
                for key in (
                    "transport_ordinal",
                    "request_id",
                    "sequence_id",
                    "address_bytes",
                    "length_bytes",
                )
            }
            for row in accepted
        ]
        != expected_accepted
        or any(
            row["epoch"] != 3
            or row["domain"] != "main"
            or row["direction"] != "request"
            for row in accepted
        )
        or sum(row["length_bytes"] for row in accepted) != counters["delivered"]
    ):
        raise ValueError("G05 accepted-event conservation failed")
    expected_packet_wire = {
        "request": {0: 48, 1: 48, 2: 48},
        "response": {0: 112, 1: 176, 2: 80},
    }
    for direction, wire_key in (
        ("request", "request_wire"),
        ("response", "response_wire"),
    ):
        tx = [
            row
            for row in events
            if row["event_type"] == "link_tx"
            and row["direction"] == direction
        ]
        rx = [
            row
            for row in events
            if row["event_type"] == "link_rx"
            and row["direction"] == direction
        ]
        debits = [
            row
            for row in events
            if row["event_type"] == "credit_debit"
            and row["direction"] == direction
        ]
        returns = [
            row
            for row in events
            if row["event_type"] == "credit_return"
            and row["direction"] == direction
        ]
        if (
            sum(row["wire_bytes"] for row in tx) != counters[wire_key]
            or sum(row["wire_bytes"] for row in rx)
            != counters[wire_key]
            or any(row["wire_bytes"] != 8 for row in tx)
            or len(debits) != 3
            or len(returns) != 3
            or [
                (
                    row["domain"],
                    row["transport_ordinal"],
                    row["epoch"],
                    row["link_id"],
                    row["credit_available"],
                )
                for row in debits
            ]
            != [
                ("link", 0, 3, 0, 1),
                ("link", 1, 3, 1, 1),
                ("link", 2, 3, 0, 0),
            ]
            or [
                (
                    row["domain"],
                    row["transport_ordinal"],
                    row["epoch"],
                    row["link_id"],
                    row["credit_available"],
                )
                for row in returns
            ]
            != [
                ("link", 0, 3, 0, 1),
                ("link", 1, 3, 1, 2),
                ("link", 2, 3, 0, 2),
            ]
        ):
            raise ValueError("G05 link-event conservation failed")
        for ordinal in range(3):
            packet_tx = [
                row
                for row in tx
                if row["transport_ordinal"] == ordinal
            ]
            packet_rx = [
                row
                for row in rx
                if row["transport_ordinal"] == ordinal
            ]
            if (
                [row["beat_index"] for row in packet_tx]
                != list(range(len(packet_tx)))
                or len(packet_rx) != 1
                or packet_rx[0]["wire_bytes"]
                != expected_packet_wire[direction][ordinal]
                or any(
                    row["epoch"] != 3
                    or row["link_id"] != ordinal % 2
                    for row in packet_tx + packet_rx
                )
                or len(packet_tx) != packet_rx[0]["wire_bytes"] // 8
                or sum(row["wire_bytes"] for row in packet_tx)
                != packet_rx[0]["wire_bytes"]
            ):
                raise ValueError("G05 packet trace reconstruction failed")
    consumed = [
        row for row in events if row["event_type"] == "consumed"
    ]
    accepted_lengths = {
        row["transport_ordinal"]: row["length_bytes"]
        for row in accepted
    }
    accepted_request_ids = {
        row["transport_ordinal"]: row["request_id"]
        for row in accepted
    }
    if (
        sum(row["wire_bytes"] for row in consumed) != counters["consumed"]
        or any(row["wire_bytes"] != 16 for row in consumed)
        or any(
            row["domain"] != "main"
            or row["direction"] is not None
            or row["epoch"] != 3
            for row in consumed
        )
        or any(
            row["request_id"]
            != accepted_request_ids[row["transport_ordinal"]]
            for row in consumed
        )
        or {
            ordinal: sum(
                row["wire_bytes"]
                for row in consumed
                if row["transport_ordinal"] == ordinal
            )
            for ordinal in accepted_lengths
        }
        != accepted_lengths
    ):
        raise ValueError("G05 consumer-event conservation failed")
    for domain, direction in (
        ("memory_fpga", "request"),
        ("main", "response"),
    ):
        expected_occupancies = {
            ("memory_fpga", "reorder_insert"): [1, 1, 1],
            ("memory_fpga", "reorder_release"): [1, 0, 0],
            ("main", "reorder_insert"): [3, 2, 1],
            ("main", "reorder_release"): [2, 1, 0],
        }
        for event_type in ("reorder_insert", "reorder_release"):
            reorder_rows = [
                row
                for row in events
                if row["event_type"] == event_type
                and row["domain"] == domain
                and row["direction"] == direction
            ]
            if [
                (
                    row["transport_ordinal"],
                    row["epoch"],
                    row["occupancy"],
                )
                for row in reorder_rows
            ] != list(
                zip(
                    (0, 1, 2),
                    (3, 3, 3),
                    expected_occupancies[(domain, event_type)],
                )
            ):
                raise ValueError("G05 reorder-event conservation failed")

    def event_rows(
        event_type: str,
        ordinal: int,
        direction: str | None = None,
        domain: str | None = None,
    ) -> list[dict[str, Any]]:
        return [
            row
            for row in events
            if row["event_type"] == event_type
            and row["transport_ordinal"] == ordinal
            and (direction is None or row["direction"] == direction)
            and (domain is None or row["domain"] == domain)
        ]

    def only_time(
        event_type: str,
        ordinal: int,
        direction: str | None = None,
        domain: str | None = None,
    ) -> int:
        rows = event_rows(event_type, ordinal, direction, domain)
        if len(rows) != 1:
            raise ValueError("G05 causal event identity is ambiguous")
        return rows[0]["sim_time_fs"]

    for ordinal in range(3):
        accepted_time = only_time("accepted", ordinal, "request", "main")
        request_debit = only_time(
            "credit_debit", ordinal, "request", "link"
        )
        request_tx = [
            row["sim_time_fs"]
            for row in event_rows("link_tx", ordinal, "request", "link")
        ]
        request_rx = only_time("link_rx", ordinal, "request", "link")
        request_return = only_time(
            "credit_return", ordinal, "request", "link"
        )
        memory_insert = only_time(
            "reorder_insert", ordinal, "request", "memory_fpga"
        )
        memory_release = only_time(
            "reorder_release", ordinal, "request", "memory_fpga"
        )
        response_debit = only_time(
            "credit_debit", ordinal, "response", "link"
        )
        response_tx = [
            row["sim_time_fs"]
            for row in event_rows("link_tx", ordinal, "response", "link")
        ]
        response_rx = only_time("link_rx", ordinal, "response", "link")
        response_return = only_time(
            "credit_return", ordinal, "response", "link"
        )
        main_insert = only_time(
            "reorder_insert", ordinal, "response", "main"
        )
        main_release = only_time(
            "reorder_release", ordinal, "response", "main"
        )
        consumed_times = [
            row["sim_time_fs"]
            for row in event_rows("consumed", ordinal, domain="main")
        ]
        chain = [
            accepted_time,
            request_debit,
            *request_tx,
            request_rx,
            request_return,
            memory_insert,
            memory_release,
            response_debit,
            *response_tx,
            response_rx,
            response_return,
            main_insert,
            main_release,
            *consumed_times,
        ]
        if any(left >= right for left, right in zip(chain, chain[1:])):
            raise ValueError("G05 raw event causal order is invalid")
    main_releases = [
        only_time("reorder_release", ordinal, "response", "main")
        for ordinal in range(3)
    ]
    if min(row["sim_time_fs"] for row in consumed) <= max(main_releases):
        raise ValueError("G05 consumption begins before all terminals")
    return sweep, counters, events


def _raw_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = [dict(event) for event in events]
    for row in rows:
        validate_g05_raw_event(row)
    validate_raw_event_ledger(rows)
    return rows


def _case_id() -> str:
    value = {
        "schema_fingerprint": CONTRACT_SHA256,
        "seed": 0x506,
        "repetition": 0,
        "resolved_config": {
            "goal": "G05",
            "structure": "D",
            "providers": {
                "queue": "fifo@1.0.0",
                "mapping": "burst_interleaved@1.0.0",
                "prefetch": "none@1.0.0",
            },
            "links": {
                "count": 2,
                "width_bits": 64,
                "fixed_latency_cycles": 1,
                "fifo_depth": 4,
                "credit_depth": 2,
                "credit_return_cycles": 1,
                "reorder_depth": 8,
                "cdc_depth": 4,
                "header_bytes": 8,
                "crc_bytes": 4,
                "error_rate_ppm": 0,
                "error_seed": 17,
            },
            "requests": [
                {
                    "request_id": 1,
                    "sequence_id": 101,
                    "address_bytes": 0x1000,
                    "length_bytes": 64,
                },
                {
                    "request_id": 2,
                    "sequence_id": 102,
                    "address_bytes": 0x2000,
                    "length_bytes": 128,
                },
                {
                    "request_id": 3,
                    "sequence_id": 103,
                    "address_bytes": 0x3000,
                    "length_bytes": 32,
                },
            ],
            "consumer": {
                "numerator": 16,
                "denominator": 1,
                "fifo_depth": 8,
            },
            "memory": {
                "queue_depth": 4,
                "burst_bytes": 128,
                "geometry": {
                    "channels": 2,
                    "ranks": 1,
                    "banks": 2,
                    "rows": 64,
                    "columns": 4,
                    "burst_bytes": 128,
                },
                "completion_stub_latency_memory_cycles": 3,
                "command_ready": True,
            },
            "clock_period_fs": {
                "main": 10_000,
                "link": 14_000,
                "memory_fpga": 22_000,
            },
            "raw_event_monitor_phase_fs": {
                "main": 1_000,
                "link": 225_000,
                "memory_fpga": 1_000,
            },
            "epoch": 3,
            "measurement_enable": True,
            "consumer_enable_after_all_terminals": True,
            "terminal_ready": True,
        },
    }
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _metric_rows(
    run_id: str, counters: dict[str, int]
) -> list[dict[str, Any]]:
    case_id = _case_id()
    interval_seconds = counters["measurement_cycles"] * 10_000e-15
    active_cycles = counters["consumer_active_cycles"]
    starvation_ratio = (
        counters["starvation"] / active_cycles
        if active_cycles > 0
        else None
    )
    definitions = [
        ("main_cycles", counters["measurement_cycles"], "cycles", "rtl_simulated"),
        ("requests_accepted", 3, "requests", "rtl_simulated"),
        ("requests_issued", 3, "requests", "rtl_simulated"),
        ("internal_bursts_issued", 3, "requests", "rtl_simulated"),
        ("requests_completed", 3, "requests", "rtl_simulated"),
        ("requested_payload_bytes", 224, "bytes", "rtl_simulated"),
        ("completed_payload_bytes", 224, "bytes", "rtl_simulated"),
        ("delivered_payload_bytes", 224, "bytes", "rtl_simulated"),
        ("wire_bytes", 512, "bytes", "rtl_simulated"),
        (
            "effective_bandwidth_bytes_per_second",
            224 / interval_seconds,
            "B/s",
            "cosim_derived",
        ),
        (
            "main_reorder_wait_main_cycles",
            counters["main_reorder_wait"],
            "cycles",
            "rtl_simulated",
        ),
        (
            "npu_starvation_main_cycles",
            counters["starvation"],
            "cycles",
            "rtl_simulated",
        ),
        (
            "npu_starvation_ratio",
            starvation_ratio,
            "ratio",
            "cosim_derived",
        ),
        ("payload_efficiency", 224 / 512, "ratio", "cosim_derived"),
        (
            "fifo_peak_occupancy",
            counters["token_peak"],
            "entries",
            "rtl_simulated",
        ),
    ]
    rows = []
    for name, value, unit, evidence_type in definitions:
        row = {
            "schema_version": "1.0.0",
            "run_id": run_id,
            "case_id": case_id,
            "repetition": 0,
            "seed": 0x506,
            "metric_name": name,
            "scope": "run",
            "scope_id": None,
            "value": value,
            "unit": unit,
            "evidence_type": evidence_type,
            "aggregation": "raw",
            "valid": value is not None,
            "reason": (
                None
                if value is not None
                else "consumer-active denominator is zero"
            ),
        }
        validate_metric_row(row)
        rows.append(row)
    return rows


def _sweep_rows(sweep: list[dict[str, int]]) -> list[dict[str, Any]]:
    rows = []
    for row in sweep:
        value = dict(row)
        value["payload_bytes"] = row["packets"] * 128
        value["payload_bytes_per_link_cycle"] = round(
            value["payload_bytes"] / row["observed_link_cycles"], 12
        )
        busy_ratio = round(
            row["busy_beats"]
            / (row["links"] * row["observed_link_cycles"]),
            12,
        )
        if not 0.0 <= busy_ratio <= 1.0:
            raise ValueError("G05 sweep busy ratio is outside [0, 1]")
        value["mean_lane_wire_busy_ratio"] = busy_ratio
        value["evidence_type"] = "rtl_simulated"
        rows.append(value)
    return rows


def _sweep_svg(rows: list[dict[str, Any]]) -> str:
    width, height = 960, 560
    left, top, plot_width, plot_height = 90, 70, 800, 400
    matrix_rows = [row for row in rows if row["sweep_axis"] == 0]
    maximum = max(row["observed_link_cycles"] for row in matrix_rows)
    colors = {1: "#1769aa", 2: "#2e7d32", 4: "#c45100"}
    widths = (32, 64, 128, 256)
    lines = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
            f'height="{height}" viewBox="0 0 {width} {height}" role="img">'
        ),
        "<title>G05 RTL link sweep observed cycles</title>",
        (
            "<desc>Observed packet-level link cycles for 32 packets, grouped "
            "by one, two, and four links across four beat widths.</desc>"
        ),
        '<rect width="960" height="560" fill="white"/>',
        (
            '<text x="480" y="35" text-anchor="middle" '
            'font-family="sans-serif" font-size="22" font-weight="700">'
            "G05 RTL sweep: observed link cycles</text>"
        ),
        (
            f'<line x1="{left}" y1="{top + plot_height}" '
            f'x2="{left + plot_width}" y2="{top + plot_height}" '
            'stroke="#263238" stroke-width="2"/>'
        ),
        (
            f'<line x1="{left}" y1="{top}" x2="{left}" '
            f'y2="{top + plot_height}" stroke="#263238" stroke-width="2"/>'
        ),
    ]
    for tick in range(5):
        value = maximum * tick / 4
        y = top + plot_height - plot_height * tick / 4
        lines.extend(
            [
                (
                    f'<line x1="{left}" y1="{y:.2f}" '
                    f'x2="{left + plot_width}" y2="{y:.2f}" '
                    'stroke="#e0e0e0"/>'
                ),
                (
                    f'<text x="{left - 12}" y="{y + 5:.2f}" '
                    'text-anchor="end" font-family="sans-serif" '
                    f'font-size="13">{value:.0f}</text>'
                ),
            ]
        )
    x_positions = {
        width_value: left + 90 + index * 220
        for index, width_value in enumerate(widths)
    }
    for width_value, x in x_positions.items():
        lines.append(
            f'<text x="{x}" y="500" text-anchor="middle" '
            f'font-family="sans-serif" font-size="14">{width_value}</text>'
        )
    lines.append(
        '<text x="490" y="535" text-anchor="middle" '
        'font-family="sans-serif" font-size="15">Link width (bits)</text>'
    )
    for link_count in (1, 2, 4):
        points = []
        for row in matrix_rows:
            if row["links"] != link_count:
                continue
            x = x_positions[row["width_bits"]]
            y = top + plot_height * (
                1 - row["observed_link_cycles"] / maximum
            )
            points.append(f"{x},{y:.2f}")
            lines.extend(
                [
                    (
                        f'<circle cx="{x}" cy="{y:.2f}" r="6" '
                        f'fill="{colors[link_count]}"/>'
                    ),
                    (
                        f'<text x="{x}" y="{y - 10:.2f}" '
                        'text-anchor="middle" font-family="sans-serif" '
                        f'font-size="12">{row["observed_link_cycles"]}</text>'
                    ),
                ]
            )
        lines.append(
            f'<polyline points="{" ".join(points)}" fill="none" '
            f'stroke="{colors[link_count]}" stroke-width="3"/>'
        )
        legend_x = 675 + (link_count.bit_length() - 1) * 90
        lines.extend(
            [
                (
                    f'<line x1="{legend_x}" y1="52" '
                    f'x2="{legend_x + 25}" y2="52" '
                    f'stroke="{colors[link_count]}" stroke-width="3"/>'
                ),
                (
                    f'<text x="{legend_x + 31}" y="57" '
                    f'font-family="sans-serif" font-size="13">{link_count} link'
                    f'{"s" if link_count > 1 else ""}</text>'
                ),
            ]
        )
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def _inputs(clean_source: Path) -> list[str]:
    fixed = [
        "docs/chip_link.md",
        "docs/claim_audits/G05.md",
        "docs/decisions/G05_link_transport_contract.md",
        "docs/figures/G05_link_transport.svg",
        "docs/stage_reports/G05.md",
        "hw/src/main/scala/varp/link/ChipLink.scala",
        "hw/src/test/scala/varp/ChipLinkSpec.scala",
        "src/varp/g05.py",
        "tests/test_g05.py",
    ]
    paths = sorted(set(g03_inputs(clean_source) + fixed))
    missing = [path for path in paths if not (clean_source / path).is_file()]
    if missing:
        raise ValueError(f"missing G05 inputs: {', '.join(missing)}")
    return paths


def _portable_command(command: list[str]) -> list[str]:
    if not command:
        raise ValueError("G05 stage command is empty")
    executable = Path(command[0])
    python = resolve_tool_locator(TOOL_LOCATORS["python"])
    sbt = resolve_tool_locator(TOOL_LOCATORS["sbt_wrapper"])
    if executable.is_absolute() and executable.resolve() == python.resolve():
        return [TOOL_LOCATORS["python"], *command[1:]]
    resolved = shutil.which(command[0])
    if resolved is not None and Path(resolved).resolve() == sbt.resolve():
        return [TOOL_LOCATORS["sbt_wrapper"], *command[1:]]
    raise ValueError("G05 stage used an unlocked executable")


def _checksums(run_dir: Path) -> None:
    content = "".join(
        f"{sha256(path)}  {path.name}\n"
        for path in sorted(run_dir.iterdir())
        if path.is_file() and path.name != "checksums.sha256"
    )
    (run_dir / "checksums.sha256").write_text(content, encoding="utf-8")


def _contract_identity(source: Path) -> tuple[str, str]:
    generated = (source / "src/varp/generated_contract.py").read_text(
        encoding="utf-8"
    )
    version = re.search(
        r"^SCHEMA_VERSION = '([^']+)'$", generated, re.MULTILINE
    )
    digest = re.search(
        r"^CONTRACT_SHA256 = '([0-9a-f]{64})'$",
        generated,
        re.MULTILINE,
    )
    if version is None or digest is None:
        raise ValueError("G05 producer contract identity is invalid")
    return version.group(1), digest.group(1)


def _config(run_id: str, version: str, digest: str) -> str:
    return (
        "goal: G05\n"
        f"run_id: {run_id}\n"
        f"contract_version: {version}\n"
        f"contract_sha256: {digest}\n"
        "source: git_archive\n"
        "structures: [C, D]\n"
        "prefetch: none\n"
        "link_counts_tested: [1, 2, 4]\n"
        "link_width_bits_tested: [32, 64, 128, 256]\n"
        "fixed_latency_cycles_tested: [1, 2, 4, 8]\n"
        "fifo_depths_tested: [2, 4, 8]\n"
        "numerical_sweep_fixed_latency_cycles: 1\n"
        "numerical_sweep_fifo_depth: 2\n"
        "numerical_sweep_credit_depth: 1\n"
        "numerical_sweep_credit_return_cycles: 4\n"
        "numerical_sweep_packets: 32\n"
        "numerical_sweep_payload_bytes_per_packet: 128\n"
        "latency_sensitivity_cycles: [1, 2, 4, 8]\n"
        "latency_sensitivity_links: 2\n"
        "latency_sensitivity_width_bits: 64\n"
        "latency_sensitivity_fifo_credit_depth: 4\n"
        "fifo_sensitivity_depths: [2, 4, 8]\n"
        "fifo_sensitivity_links: 2\n"
        "fifo_sensitivity_width_bits: 64\n"
        "fifo_sensitivity_fixed_latency_cycles: 2\n"
        "integration_links: 2\n"
        "integration_width_bits: 64\n"
        "integration_fixed_latency_cycles: 1\n"
        "integration_fifo_depth: 4\n"
        "integration_credit_depth: 2\n"
        "integration_credit_return_cycles: 1\n"
        "integration_cdc_depth: 4\n"
        "integration_reorder_depth: 8\n"
        "integration_memory_queue_depth: 4\n"
        "integration_memory_geometry: "
        "{channels: 2, ranks: 1, banks: 2, rows: 64, columns: 4, "
        "burst_bytes: 128}\n"
        "integration_completion_stub_latency_memory_cycles: 3\n"
        "integration_command_ready: true\n"
        "integration_weight_fifo_depth: 8\n"
        "integration_header_bytes: 8\n"
        "integration_crc_bytes: 4\n"
        "integration_error_rate_ppm: 0\n"
        "integration_error_seed: 17\n"
        "integration_queue_provider: fifo@1.0.0\n"
        "integration_mapping_provider: burst_interleaved@1.0.0\n"
        "integration_prefetch_provider: none@1.0.0\n"
        "integration_requests: "
        "[{request_id: 1, sequence_id: 101, address_bytes: 4096, "
        "length_bytes: 64}, {request_id: 2, sequence_id: 102, "
        "address_bytes: 8192, length_bytes: 128}, {request_id: 3, "
        "sequence_id: 103, address_bytes: 12288, length_bytes: 32}]\n"
        "integration_main_clock_period_fs: 10000\n"
        "integration_link_clock_period_fs: 14000\n"
        "integration_memory_clock_period_fs: 22000\n"
        "integration_raw_event_monitor_phase_fs: "
        "{main: 1000, link: 225000, memory_fpga: 1000}\n"
        "integration_consumer_rate: [16, 1]\n"
        "integration_epoch: 3\n"
        "integration_measurement_enable: true\n"
        "integration_consumer_enable_after_all_terminals: true\n"
        "integration_terminal_ready: true\n"
        "integration_seed: 1286\n"
        "waveform_seed: 1286\n"
    )


def _link_contract(source: Path) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "decision": "docs/decisions/G05_link_transport_contract.md",
        "decision_sha256": sha256(
            source / "docs/decisions/G05_link_transport_contract.md"
        ),
        "boundary": "RequestV1/ResponseV1 whole-packet full-duplex",
        "header_bytes": 8,
        "crc": "CRC-32C reflected Castagnoli init/xorout 0xffffffff",
        "crc_virtual_payload_protected": False,
        "credit_unit": "receiver packet FIFO entry",
        "ordinal": "contiguous nonwrapping u32 per reset epoch",
        "reset": "coordinated all-domain flush",
        "evidence_model": "deterministic packet-level RTL",
    }


def _report(
    producer: str,
    version: str,
    digest: str,
    scala_tests: int,
    python_tests: int,
    sweep: list[dict[str, int]],
    counters: dict[str, int],
) -> str:
    fastest = min(
        (row for row in sweep if row["sweep_axis"] == 0),
        key=lambda row: row["observed_link_cycles"],
    )
    return f"""# G05 Chip-Link and Main-Side Consumer

Producer commit `{producer}` was exported with `git archive`. The clean source
passed {scala_tests} G05 SpinalHDL/Verilator tests, the G04 RTL regression,
schema and plugin checks, and {python_tests} Python tests.

- Contract: `{version}` / `{digest}`
- Numerical RTL sweep: 19 cases (12 link-count/width matrix cases,
  4 fixed-latency cases, and 3 FIFO/credit-depth cases)
- Sweep workload: 32 packets, 128 abstract payload bytes per packet
- Integration conservation: 3 accepted = {counters["terminal"]} terminal,
  {counters["delivered"]} delivered = {counters["consumed"]} consumed bytes
- Integration wire bytes: {counters["request_wire"]} request +
  {counters["response_wire"]} response
- Integration receiver-FIFO stalls: {counters["rx_fifo_stall"]}
- Lowest observed sweep cycle count: {fastest["observed_link_cycles"]}
  ({fastest["links"]} links, {fastest["width_bits"]} bits)

The count/width matrix records the observed cycle count for every case without
assuming a monotonic trend. The sensitivity rows retain fixed baselines while
varying propagation latency or FIFO/credit depth. These are not DRAM or
end-to-end accelerator results, and they do not establish that the widest,
deepest, or most numerous physical link is preferable after cost, timing, CDC,
board, or memory constraints.

All cycle, busy, credit, reorder, FIFO, and starvation values are bounded
packet-level RTL-simulation evidence. Physical transceiver latency, signal
integrity, hardware CRC rate, board bandwidth, synthesis, power, thermal, and
DRAM timing claims are prohibited at this stage.
"""


def generate(run_id: str = DEFAULT_RUN_ID) -> Path:
    if re.fullmatch(r"[A-Za-z0-9_-]+", run_id) is None:
        raise ValueError("run-id may contain only letters, digits, '-' and '_'")
    if git("status", "--short"):
        raise RuntimeError("G05 evidence requires a clean producer worktree")
    producer = git("rev-parse", "HEAD")
    clean_parent = ROOT / "build/g05-clean-room"
    if clean_parent.exists():
        shutil.rmtree(clean_parent)
    clean_source = clean_parent / "source"
    extract_clean_source(producer, clean_source)
    environment = _environment(clean_source)
    python = str(ROOT / ".venv/bin/python")
    stages = [
        run_stage(
            "g05_rtl",
            ["sbt", "testOnly varp.ChipLinkSpec"],
            clean_source,
            environment=environment,
        ),
        run_stage(
            "g04_rtl_regression",
            ["sbt", "testOnly varp.MemoryFpgaSpec"],
            clean_source,
            environment=environment,
        ),
        run_stage(
            "schema_check",
            [python, "-m", "varp.schema_check"],
            clean_source,
            environment=environment,
        ),
        run_stage(
            "plugin_check",
            [python, "-m", "varp.plugin_check"],
            clean_source,
            environment=environment,
        ),
        run_stage(
            "full_python_regression",
            [python, "-m", "unittest", "discover", "-s", "tests", "-v"],
            clean_source,
            environment=environment,
        ),
    ]
    failures = [stage["stage"] for stage in stages if stage["returncode"]]
    if failures:
        raise RuntimeError(
            "clean-room G05 stages failed: " + ", ".join(failures)
        )
    rtl_log = stages[0]["stdout"] + stages[0]["stderr"]
    sweep, integration, accepted_events = parse_rtl_log(rtl_log)
    python_match = re.search(
        r"Ran (\d+) tests?",
        stages[-1]["stdout"] + stages[-1]["stderr"],
    )
    if python_match is None:
        raise RuntimeError("G05 Python test count could not be parsed")
    python_tests = int(python_match.group(1))
    schema_result = json.loads(stages[2]["stdout"])
    plugin_result = json.loads(stages[3]["stdout"])
    if (
        schema_result.get("status") != "pass"
        or plugin_result.get("status") != "pass"
    ):
        raise RuntimeError("G05 prerequisite regression did not report pass")
    version, digest = _contract_identity(clean_source)
    if (
        schema_result.get("contract_version") != version
        or schema_result.get("contract_sha256") != digest
    ):
        raise RuntimeError("G05 contract identity differs across stages")
    waveform_source = (
        clean_source
        / "build/g05-simWorkspace/AsyncLinkSystemProbe/test/wave.vcd"
    )
    if not waveform_source.is_file():
        raise RuntimeError("G05 deterministic waveform is missing")

    run_dir = ROOT / "results/runs" / run_id
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    shutil.copy2(waveform_source, run_dir / "waveform.vcd")
    shutil.copy2(
        clean_source / "docs/figures/G05_link_transport.svg",
        run_dir / "architecture.svg",
    )

    doctor = doctor_payload()
    doctor["strict_failures"] = strict_failures(doctor)
    if doctor["strict_failures"]:
        raise RuntimeError(
            f"producer strict doctor failures: {doctor['strict_failures']}"
        )
    write_json(run_dir / "environment.json", portable_environment(doctor))
    write_json(
        run_dir / "git_state.json",
        {
            "producer_commit": producer,
            "producer_status": "",
            "clean_source_kind": "git archive",
            "clean_source_commit": producer,
        },
    )
    inputs = [
        {"path": path, "sha256": sha256(clean_source / path)}
        for path in _inputs(clean_source)
    ]
    waveform_hash = sha256(run_dir / "waveform.vcd")
    write_json(
        run_dir / "manifest.json",
        {
            "schema_version": 1,
            "goal": "G05",
            "run_id": run_id,
            "producer_commit": producer,
            "contract_version": version,
            "contract_sha256": digest,
            "clean_source": True,
            "reproduce": f"make g05 G05_RUN_ID={run_id}",
            "inputs": inputs,
            "visualizations": ["architecture.svg", "link_sweep.svg"],
            "processed_table": "link_sweep.csv",
            "waveform": "waveform.vcd",
        },
    )
    (run_dir / "config.resolved.yaml").write_text(
        _config(run_id, version, digest), encoding="utf-8"
    )

    with (run_dir / "stage_events.csv").open(
        "w", newline="", encoding="utf-8"
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=("stage", "returncode", "duration_ms", "command"),
            lineterminator="\n",
        )
        writer.writeheader()
        for stage in stages:
            writer.writerow(
                {
                    "stage": stage["stage"],
                    "returncode": stage["returncode"],
                    "duration_ms": stage["duration_ms"],
                    "command": json.dumps(
                        _portable_command(stage["command"])
                    ),
                }
            )
    raw_rows = _raw_events(accepted_events)
    with (run_dir / "raw_events.csv").open(
        "w", newline="", encoding="utf-8"
    ) as stream:
        writer = csv.DictWriter(
            stream, fieldnames=RAW_EVENT_FIELDS, lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(raw_rows)
    metric_rows = _metric_rows(run_id, integration)
    with (run_dir / "metrics.csv").open(
        "w", newline="", encoding="utf-8"
    ) as stream:
        writer = csv.DictWriter(
            stream, fieldnames=METRIC_FIELDS, lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(metric_rows)
    sweep_rows = _sweep_rows(sweep)
    with (run_dir / "link_sweep.csv").open(
        "w", newline="", encoding="utf-8"
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=tuple(sweep_rows[0]),
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(sweep_rows)
    (run_dir / "link_sweep.svg").write_text(
        _sweep_svg(sweep_rows), encoding="utf-8"
    )

    counters = {
        "scala_rtl_tests": 14,
        "python_tests": python_tests,
        "sweep_cases": 19,
        "count_width_sweep_cases": 12,
        "latency_sensitivity_cases": 4,
        "fifo_sensitivity_cases": 3,
        "random_packets": 64,
        **integration,
    }
    write_json(run_dir / "counters.json", counters)
    write_json(run_dir / "correctness.json", expected_correctness())
    write_json(run_dir / "claim_audit.json", expected_claim_audit())
    write_json(run_dir / "link_contract.json", _link_contract(clean_source))
    write_json(
        run_dir / "waveform_provenance.json",
        {
            "schema_version": 1,
            "waveform": "waveform.vcd",
            "sha256": waveform_hash,
            "format": "VCD",
            "timescale": "1ps",
            "simulator": "Verilator",
            "test": (
                "asynchronous main-link-memory loop is lossless across "
                "10/14/22-period clocks with a fixed-latency stub"
            ),
            "seed": 1286,
            "producer_commit": producer,
        },
    )
    (run_dir / "stdout.log").write_text(
        "".join(
            f"===== {stage['stage']} =====\n{stage['stdout']}"
            for stage in stages
        ),
        encoding="utf-8",
    )
    (run_dir / "stderr.log").write_text(
        "".join(
            f"===== {stage['stage']} =====\n{stage['stderr']}"
            for stage in stages
        ),
        encoding="utf-8",
    )
    (run_dir / "report.md").write_text(
        _report(
            producer,
            version,
            digest,
            14,
            python_tests,
            sweep,
            integration,
        ),
        encoding="utf-8",
    )
    _checksums(run_dir)

    reports = ROOT / "results/reports"
    figures = ROOT / "results/figures/svg"
    tables = ROOT / "results/tables"
    reports.mkdir(parents=True, exist_ok=True)
    figures.mkdir(parents=True, exist_ok=True)
    tables.mkdir(parents=True, exist_ok=True)
    shutil.copy2(run_dir / "report.md", reports / "G05_chip_link_report.md")
    shutil.copy2(run_dir / "link_sweep.svg", figures / "G05_link_sweep.svg")
    shutil.copy2(run_dir / "link_sweep.csv", tables / "G05_link_sweep.csv")
    return run_dir


def _section(log: str, stage: str) -> str:
    marker = f"===== {stage} =====\n"
    start = log.find(marker)
    if start < 0 or log.count(marker) != 1:
        raise ValueError("G05 stage log framing is invalid")
    start += len(marker)
    later = [
        log.find(f"===== {other} =====\n", start)
        for other in STAGES
        if log.find(f"===== {other} =====\n", start) >= 0
    ]
    return log[start : min(later) if later else len(log)]


def _read_raw_events(path: Path) -> list[dict[str, Any]]:
    integer_fields = set(RAW_EVENT_FIELDS) - {
        "schema_version",
        "domain",
        "event_type",
        "direction",
        "reason",
    }
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != RAW_EVENT_FIELDS:
            raise ValueError("G05 raw-event columns are invalid")
        rows = []
        for raw in reader:
            row: dict[str, Any] = {}
            for key, value in raw.items():
                if value == "":
                    row[key] = None
                elif key in integer_fields:
                    row[key] = int(value)
                else:
                    row[key] = value
            validate_g05_raw_event(row)
            rows.append(row)
    validate_raw_event_ledger(rows)
    return rows


def _read_metrics(path: Path) -> list[dict[str, Any]]:
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != METRIC_FIELDS:
            raise ValueError("G05 metric columns are invalid")
        rows = []
        for raw in reader:
            row: dict[str, Any] = dict(raw)
            row["repetition"] = int(raw["repetition"])
            row["seed"] = int(raw["seed"])
            row["scope_id"] = (
                None if raw["scope_id"] == "" else int(raw["scope_id"])
            )
            value = raw["value"]
            row["value"] = (
                None
                if value == ""
                else (
                    float(value)
                    if any(character in value for character in ".eE")
                    else int(value)
                )
            )
            row["valid"] = raw["valid"] == "True"
            row["reason"] = raw["reason"] or None
            validate_metric_row(row)
            rows.append(row)
    return rows


def _read_sweep(path: Path) -> list[dict[str, Any]]:
    integer_fields = set(SWEEP_KEYS) | {"payload_bytes"}
    float_fields = {
        "payload_bytes_per_link_cycle",
        "mean_lane_wire_busy_ratio",
    }
    expected_fields = SWEEP_KEYS + (
        "payload_bytes",
        "payload_bytes_per_link_cycle",
        "mean_lane_wire_busy_ratio",
        "evidence_type",
    )
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != expected_fields:
            raise ValueError("G05 sweep columns are invalid")
        rows = []
        for raw in reader:
            row: dict[str, Any] = {}
            for key, value in raw.items():
                if key in integer_fields:
                    row[key] = int(value)
                elif key in float_fields:
                    row[key] = float(value)
                else:
                    row[key] = value
            rows.append(row)
    return rows


def validate(run_id: str = DEFAULT_RUN_ID) -> dict[str, Any]:
    run_dir = ROOT / "results/runs" / run_id
    if not run_dir.is_dir():
        raise ValueError(f"run does not exist: {run_dir}")
    names = {path.name for path in run_dir.iterdir() if path.is_file()}
    if names != REQUIRED:
        raise ValueError(
            "G05 evidence file set mismatch: "
            f"missing={sorted(REQUIRED - names)} "
            f"extra={sorted(names - REQUIRED)}"
        )
    checksum_lines = (
        run_dir / "checksums.sha256"
    ).read_text(encoding="utf-8").splitlines()
    records = parse_checksum_index(
        checksum_lines, REQUIRED - {"checksums.sha256"}
    )
    for expected, relative in records:
        if sha256(run_dir / relative) != expected:
            raise ValueError(f"checksum mismatch: {relative}")

    manifest = json.loads(
        (run_dir / "manifest.json").read_text(encoding="utf-8")
    )
    producer = manifest.get("producer_commit")
    if not isinstance(producer, str) or re.fullmatch(
        r"[0-9a-f]{40}", producer
    ) is None:
        raise ValueError("G05 producer provenance is invalid")
    git_state = json.loads(
        (run_dir / "git_state.json").read_text(encoding="utf-8")
    )
    if git_state != {
        "producer_commit": producer,
        "producer_status": "",
        "clean_source_kind": "git archive",
        "clean_source_commit": producer,
    }:
        raise ValueError("G05 git provenance is inconsistent")

    with tempfile.TemporaryDirectory(
        prefix="varp-g05-validate-"
    ) as temporary:
        clean_source = Path(temporary) / "source"
        extract_clean_source(producer, clean_source)
        version, digest = _contract_identity(clean_source)
        expected_inputs = [
            {"path": path, "sha256": sha256(clean_source / path)}
            for path in _inputs(clean_source)
        ]
        producer_lock = json.loads(
            (clean_source / "configs/toolchains/versions.json").read_text(
                encoding="utf-8"
            )
        )
        source_architecture_hash = sha256(
            clean_source / "docs/figures/G05_link_transport.svg"
        )
        producer_link_contract = _link_contract(clean_source)
        expected_plugins, fixture_sha256, fixture_counts = (
            _plugin_expectations(clean_source)
        )
        trace_stage = run_stage(
            "recompute_model_trace",
            [
                str(ROOT / ".venv/bin/python"),
                "-c",
                (
                    "from varp.plugins.golden import golden_sha256;"
                    "print(golden_sha256())"
                ),
            ],
            clean_source,
            environment=_environment(clean_source),
        )
        expected_trace_sha256 = trace_stage["stdout"].strip()
        if (
            trace_stage["returncode"] != 0
            or re.fullmatch(r"[0-9a-f]{64}", expected_trace_sha256)
            is None
        ):
            raise ValueError("G05 plugin trace could not be recomputed")
        replay = run_stage(
            "replay_g05_rtl",
            ["sbt", "testOnly varp.ChipLinkSpec"],
            clean_source,
            environment=_environment(clean_source),
        )
        if replay["returncode"] != 0:
            raise ValueError("G05 producer RTL replay failed")
        replay_sweep, replay_integration, replay_events = parse_rtl_log(
            replay["stdout"] + replay["stderr"]
        )
        replay_waveform = (
            clean_source
            / "build/g05-simWorkspace/AsyncLinkSystemProbe/test/wave.vcd"
        )
        if not replay_waveform.is_file():
            raise ValueError("G05 replay waveform is missing")
        replay_waveform_hash = sha256(replay_waveform)

    expected_manifest = {
        "schema_version": 1,
        "goal": "G05",
        "run_id": run_id,
        "producer_commit": producer,
        "contract_version": version,
        "contract_sha256": digest,
        "clean_source": True,
        "reproduce": f"make g05 G05_RUN_ID={run_id}",
        "inputs": expected_inputs,
        "visualizations": ["architecture.svg", "link_sweep.svg"],
        "processed_table": "link_sweep.csv",
        "waveform": "waveform.vcd",
    }
    if manifest != expected_manifest:
        raise ValueError("G05 manifest identity or input closure is invalid")
    if sha256(run_dir / "architecture.svg") != source_architecture_hash:
        raise ValueError("G05 architecture figure differs from producer")

    environment = json.loads(
        (run_dir / "environment.json").read_text(encoding="utf-8")
    )
    validate_environment(environment, producer_lock)
    if (run_dir / "config.resolved.yaml").read_text(
        encoding="utf-8"
    ) != _config(run_id, version, digest):
        raise ValueError("G05 resolved configuration is invalid")

    stdout = (run_dir / "stdout.log").read_text(encoding="utf-8")
    stderr = (run_dir / "stderr.log").read_text(encoding="utf-8")
    sections = {stage: _section(stdout, stage) for stage in STAGES}
    error_sections = {stage: _section(stderr, stage) for stage in STAGES}
    sweep, integration, accepted_events = parse_rtl_log(
        sections["g05_rtl"] + error_sections["g05_rtl"]
    )
    if (
        sweep != replay_sweep
        or integration != replay_integration
        or accepted_events != replay_events
    ):
        raise ValueError("G05 recorded RTL counters differ from replay")
    g04_log = (
        sections["g04_rtl_regression"]
        + error_sections["g04_rtl_regression"]
    )
    validate_g04_rtl_log(g04_log)
    schema_result = json.loads(sections["schema_check"])
    plugin_result = json.loads(sections["plugin_check"])
    if (
        schema_result.get("status") != "pass"
        or schema_result.get("contract_version") != version
        or schema_result.get("contract_sha256") != digest
    ):
        raise ValueError("G05 prerequisite regression evidence is invalid")
    validate_plugin_result(
        plugin_result,
        expected_plugins=expected_plugins,
        fixture_sha256=fixture_sha256,
        fixture_counts=fixture_counts,
        trace_sha256=expected_trace_sha256,
    )
    python_match = re.search(
        r"Ran (\d+) tests?",
        sections["full_python_regression"]
        + error_sections["full_python_regression"],
    )
    if (
        python_match is None
        or "\nOK\n" not in error_sections["full_python_regression"]
    ):
        raise ValueError("G05 Python regression evidence is invalid")
    python_tests = int(python_match.group(1))

    with (run_dir / "stage_events.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        reader = csv.DictReader(stream)
        stage_events = list(reader)
    if (
        reader.fieldnames
        != ["stage", "returncode", "duration_ms", "command"]
        or tuple(event["stage"] for event in stage_events) != STAGES
        or any(int(event["returncode"]) != 0 for event in stage_events)
    ):
        raise ValueError("G05 clean-room stage events are invalid")
    expected_commands = [
        [TOOL_LOCATORS["sbt_wrapper"], "testOnly varp.ChipLinkSpec"],
        [TOOL_LOCATORS["sbt_wrapper"], "testOnly varp.MemoryFpgaSpec"],
        [TOOL_LOCATORS["python"], "-m", "varp.schema_check"],
        [TOOL_LOCATORS["python"], "-m", "varp.plugin_check"],
        [
            TOOL_LOCATORS["python"],
            "-m",
            "unittest",
            "discover",
            "-s",
            "tests",
            "-v",
        ],
    ]
    for event, command in zip(stage_events, expected_commands, strict=True):
        duration = float(event["duration_ms"])
        if (
            not math.isfinite(duration)
            or duration < 0
            or json.loads(event["command"]) != command
        ):
            raise ValueError("G05 stage event provenance is invalid")

    if _read_raw_events(run_dir / "raw_events.csv") != _raw_events(
        accepted_events
    ):
        raise ValueError("G05 raw events differ from RTL markers")
    if _read_metrics(run_dir / "metrics.csv") != _metric_rows(
        run_id, integration
    ):
        raise ValueError("G05 metrics differ from integration counters")
    sweep_rows = _read_sweep(run_dir / "link_sweep.csv")
    if sweep_rows != _sweep_rows(sweep):
        raise ValueError("G05 processed sweep differs from RTL counters")
    if (run_dir / "link_sweep.svg").read_text(
        encoding="utf-8"
    ) != _sweep_svg(sweep_rows):
        raise ValueError("G05 sweep figure differs from processed table")

    expected_counters = {
        "scala_rtl_tests": 14,
        "python_tests": python_tests,
        "sweep_cases": 19,
        "count_width_sweep_cases": 12,
        "latency_sensitivity_cases": 4,
        "fifo_sensitivity_cases": 3,
        "random_packets": 64,
        **integration,
    }
    if json.loads(
        (run_dir / "counters.json").read_text(encoding="utf-8")
    ) != expected_counters:
        raise ValueError("G05 counters are invalid")
    if json.loads(
        (run_dir / "correctness.json").read_text(encoding="utf-8")
    ) != expected_correctness():
        raise ValueError("G05 correctness record is invalid")
    if json.loads(
        (run_dir / "claim_audit.json").read_text(encoding="utf-8")
    ) != expected_claim_audit():
        raise ValueError("G05 claim audit is invalid")
    if json.loads(
        (run_dir / "link_contract.json").read_text(encoding="utf-8")
    ) != producer_link_contract:
        raise ValueError("G05 link contract snapshot is invalid")

    waveform_hash = sha256(run_dir / "waveform.vcd")
    provenance = json.loads(
        (run_dir / "waveform_provenance.json").read_text(encoding="utf-8")
    )
    if (
        waveform_hash != replay_waveform_hash
        or provenance
        != {
            "schema_version": 1,
            "waveform": "waveform.vcd",
            "sha256": waveform_hash,
            "format": "VCD",
            "timescale": "1ps",
            "simulator": "Verilator",
            "test": (
                "asynchronous main-link-memory loop is lossless across "
                "10/14/22-period clocks with a fixed-latency stub"
            ),
            "seed": 1286,
            "producer_commit": producer,
        }
    ):
        raise ValueError("G05 waveform provenance differs from RTL replay")
    expected_report = _report(
        producer,
        version,
        digest,
        14,
        python_tests,
        sweep,
        integration,
    )
    if (run_dir / "report.md").read_text(
        encoding="utf-8"
    ) != expected_report:
        raise ValueError("G05 report is inconsistent with evidence")
    return {
        "goal": "G05",
        "run_id": run_id,
        "status": "valid",
        "checksums": len(checksum_lines),
        "stages": len(stage_events),
        "scala_rtl_tests": 14,
        "python_tests": python_tests,
        "sweep_cases": 19,
        "inputs": len(expected_inputs),
        "producer_commit": producer,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--run-id", default=DEFAULT_RUN_ID)
    validate_parser = subparsers.add_parser("validate")
    validate_parser.add_argument("--run-id", default=DEFAULT_RUN_ID)
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            print(generate(args.run_id))
        else:
            print(json.dumps(validate(args.run_id), indent=2, sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"G05 FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
