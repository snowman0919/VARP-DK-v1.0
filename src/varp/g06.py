"""G06 Verilator/DRAMsim3 co-simulation evidence and replay validation."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
import fcntl
from functools import wraps
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Iterator, Mapping

from varp.contracts import (
    validate_g06_raw_event,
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
    validate_environment,
)
from varp.g05 import METRIC_FIELDS, RAW_EVENT_FIELDS
from varp.g06_case import (
    BASE_CONFIG_SHA256,
    DRAMSIM_COMMIT,
    _exclusive_lock,
    shared_lock_path,
)
from varp.g06_trace import (
    ChannelTraceMetrics,
    load_command_trace,
    load_final_stats,
    validate_dram_evidence,
)


ROOT = Path(__file__).resolve().parents[2]
DRAMSIM_ROOT = ROOT / "build/deps/DRAMsim3"
CANONICAL_RTL_ROOT = ROOT / "build/g06-canonical-rtl"
G06_LOCK_PATH = shared_lock_path(DRAMSIM_ROOT)
G06_ORCHESTRATION_LOCK = ROOT / "build/.g06-orchestration.lock"
DEFAULT_RUN_ID = "g06-dramsim-cosim"
CASE_REQUESTS = {1: 16, 2: 16, 4: 64}
STAGES = (
    "g06_rtl",
    "g04_memory_regression",
    "g05_rtl_regression",
    "schema_check",
    "full_python_regression",
    "g06_case_ch1",
    "g06_case_ch2",
    "g06_case_ch4",
    "g06_timeout_gate_ch1",
    "g06_deadlock_gate_ch1",
    "g06_fence_gate_ch2",
    "g06_repeat_ch2",
)
BASE_FILES = {
    "architecture.svg",
    "build_provenance.json",
    "cases.csv",
    "channel_metrics.csv",
    "channel_metrics.svg",
    "checksums.sha256",
    "claim_audit.json",
    "config.resolved.yaml",
    "correctness.json",
    "determinism.json",
    "environment.json",
    "git_state.json",
    "manifest.json",
    "metrics.csv",
    "report.md",
    "stage_events.csv",
    "stderr.log",
    "stdout.log",
    "waveform.fst",
    "waveform_provenance.json",
}
CASE_FILES = {
    f"{stem}_ch{channel}{suffix}"
    for channel in CASE_REQUESTS
    for stem, suffix in (
        ("summary", ".json"),
        ("raw_events", ".csv"),
        ("derived", ".ini"),
        ("ini_provenance", ".json"),
        ("dramsim_stats", ".json"),
        ("dramsim_text", ".txt"),
    )
} | {
    f"dramsim_cmd_ch{channels}_{channel}.trace"
    for channels in CASE_REQUESTS
    for channel in range(channels)
}
FENCE_FILES = {
    "fence_summary.json",
    "fence_raw_events.csv",
    "fence_derived.ini",
    "fence_ini_provenance.json",
    "fence_dramsim_stats.json",
    "fence_dramsim_cmd_0.trace",
    "fence_dramsim_cmd_1.trace",
}
FAILURE_FILES = {
    f"{event}_{name}{suffix}"
    for event in ("timeout", "deadlock")
    for name, suffix in (
        ("summary", ".json"),
        ("raw_events", ".csv"),
        ("dramsim_stats", ".json"),
    )
}
REQUIRED = BASE_FILES | CASE_FILES | FENCE_FILES | FAILURE_FILES
PROHIBITED_CLAIMS = [
    "FPGA synthesis, timing closure, resource, power, or thermal results",
    "PHY, signal-integrity, board, or physical DDR bandwidth",
    "payload-data correctness or physical write completion",
    "general deadlock freedom outside the recorded finite runs",
    "end-to-end NPU, model, application, or product performance",
]


def _inputs(clean_source: Path) -> list[str]:
    fixed = [
        "CMakeLists.txt",
        "Makefile",
        "docs/claim_audits/G06.md",
        "docs/decisions/G06_dramsim_cosim_contract.md",
        "docs/figures/G06_cosim_architecture.svg",
        "docs/stage_reports/G06.md",
        "hw/src/main/scala/varp/cosim/G06CosimTop.scala",
        "hw/src/test/scala/varp/G06CosimTopSpec.scala",
        "native/g06_adapter.cpp",
        "native/g06_adapter.hpp",
        "native/g06_adapter_test.cpp",
        "native/g06_cosim.cpp",
        "src/varp/g06.py",
        "src/varp/g06_case.py",
        "src/varp/g06_failure_case.py",
        "src/varp/g06_trace.py",
        "tests/test_g06.py",
        "tests/test_g06_trace.py",
    ]
    paths = sorted(set(g03_inputs(clean_source) + fixed))
    missing = [path for path in paths if not (clean_source / path).is_file()]
    if missing:
        raise ValueError(f"missing G06 inputs: {', '.join(missing)}")
    return paths


def _contract_identity(source: Path) -> tuple[str, str]:
    text = (source / "src/varp/generated_contract.py").read_text(
        encoding="utf-8"
    )
    version = re.search(
        r"^SCHEMA_VERSION = '([^']+)'$", text, re.MULTILINE
    )
    digest = re.search(
        r"^CONTRACT_SHA256 = '([0-9a-f]{64})'$", text, re.MULTILINE
    )
    if version is None or digest is None:
        raise ValueError("G06 generated contract identity is invalid")
    return version.group(1), digest.group(1)


def _case_id(channels: int, requests: int) -> str:
    payload = {
        "goal": "G06",
        "channels": channels,
        "requests": requests,
        "clocks_fs": {
            "main": 10_000_000,
            "link": 14_000_000,
            "memory_fpga": 11_000_000,
            "dram": 1_250_000,
        },
        "epoch": 6,
        "contract": "2.0.0",
        "dramsim_commit": DRAMSIM_COMMIT,
        "base_config_sha256": BASE_CONFIG_SHA256,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _read_raw_events(path: Path) -> list[dict[str, Any]]:
    integer_fields = set(RAW_EVENT_FIELDS) - {
        "schema_version",
        "domain",
        "event_type",
        "direction",
        "reason",
        "is_write",
    }
    rows: list[dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != RAW_EVENT_FIELDS:
            raise ValueError("G06 raw event columns are invalid")
        for raw in reader:
            row: dict[str, Any] = {}
            for key, value in raw.items():
                if value == "":
                    row[key] = None
                elif key in integer_fields:
                    row[key] = int(value)
                elif key == "is_write":
                    if value not in {"true", "false"}:
                        raise ValueError("G06 is_write is not canonical")
                    row[key] = value == "true"
                else:
                    row[key] = value
            validate_g06_raw_event(row)
            rows.append(row)
    validate_raw_event_ledger(rows)
    if [row["event_index"] for row in rows] != list(range(len(rows))):
        raise ValueError("G06 raw event indices are not contiguous")
    return rows


def _summary(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("G06 summary is not an object")
    for key, item in value.items():
        if key == "contract_version":
            if item != "2.0.0":
                raise ValueError("G06 summary contract mismatch")
        elif key == "dramsim_library_sha256":
            if (
                not isinstance(item, str)
                or re.fullmatch(r"[0-9a-f]{64}", item) is None
            ):
                raise ValueError("G06 summary library hash is invalid")
        elif isinstance(item, list):
            if any(
                not isinstance(entry, int) or isinstance(entry, bool)
                for entry in item
            ):
                raise ValueError(f"G06 summary list is invalid: {key}")
        elif not isinstance(item, int) or isinstance(item, bool) or item < 0:
            raise ValueError(f"G06 summary counter is invalid: {key}")
    return value


def _event_key(row: Mapping[str, Any]) -> tuple[int, int, int]:
    return (
        int(row["epoch"]),
        int(row["request_id"]),
        int(row["internal_burst_index"]),
    )


def _expected_native_dram_address(
    command: Mapping[str, Any],
    native_index: int,
    channels: int,
) -> int:
    channel_bits = {1: 0, 2: 1, 4: 2}[channels]
    burst = command["address_bytes"] // 128
    channel = burst % channels
    coordinate = burst // channels
    internal_column = coordinate % 64
    coordinate //= 64
    bank = coordinate % 8
    coordinate //= 8
    rank = coordinate % 2
    row = (coordinate // 2) % 65536
    if command["channel_id"] != channel:
        raise ValueError("G06 command channel differs from mapper reference")
    native_flat = (
        (((row * 2 + rank) * 8 + bank) * 128 + internal_column * 2)
        + (command["address_bytes"] % 128) // 64
        + native_index
    )
    native_column = native_flat % 128
    native_flat //= 128
    native_bank = native_flat % 8
    native_flat //= 8
    native_rank = native_flat % 2
    native_row = native_flat // 2
    if native_row >= 65536:
        raise ValueError("G06 native mapper reference overflow")
    packed_line = (
        native_column
        | (native_bank << 7)
        | (native_rank << 10)
        | (channel << 11)
        | (native_row << (11 + channel_bits))
    )
    return packed_line * 64


def _validate_raw_conservation(
    summary: Mapping[str, Any],
    rows: list[dict[str, Any]],
    *,
    channels: int,
    requests: int,
    allow_fences: bool,
) -> dict[str, list[dict[str, Any]]]:
    by_type: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row["domain"] in {"main", "memory_fpga", "dram"} and (
            row["domain_cycle"] is None
        ):
            raise ValueError("G06 clocked raw event lacks a domain cycle")
        if row["domain"] == "main":
            expected_time = (row["domain_cycle"] - 1) * 10_000_000
        elif row["domain"] == "memory_fpga":
            expected_time = (row["domain_cycle"] - 1) * 11_000_000
        elif row["domain"] == "dram":
            expected_time = (
                row["domain_cycle"]
                + summary["measurement_start_dram_cycle"]
            ) * 1_250_000
        else:
            continue
        if row["sim_time_fs"] != expected_time:
            raise ValueError(
                "G06 raw domain cycle differs from integer-fs schedule"
            )
    for row in rows:
        by_type.setdefault(row["event_type"], []).append(row)
    expected_event_types = {
        "accepted",
        "burst_issued",
        "dram_accepted",
        "dram_completed",
        "dequeued",
        "reorder_insert",
        "reorder_release",
        "consumed",
    }
    if set(by_type) != expected_event_types:
        raise ValueError("G06 successful raw event type set differs")
    accepted = by_type.get("accepted", [])
    bursts = by_type.get("burst_issued", [])
    dram_accepted = by_type.get("dram_accepted", [])
    dram_completed = by_type.get("dram_completed", [])
    dequeued = by_type.get("dequeued", [])
    consumed = by_type.get("consumed", [])
    for event_type, event_rows in (
        ("accepted", accepted),
        ("consumed", consumed),
        ("burst_issued", bursts),
        ("dequeued", dequeued),
    ):
        cycles = [row["domain_cycle"] for row in event_rows]
        if len(cycles) != len(set(cycles)):
            raise ValueError(
                f"G06 {event_type} fired twice on one domain edge"
            )
    expected_ids = set(range(1, requests + 1))
    accepted_by_id = {row["request_id"]: row for row in accepted}
    if (
        len(accepted) != requests
        or len(accepted_by_id) != requests
        or set(accepted_by_id) != expected_ids
    ):
        raise ValueError("G06 accepted request ledger is incomplete")
    expected_fence_ids = (
        {request_id for request_id in expected_ids if request_id % 3 == 0}
        if allow_fences
        else set()
    )
    lengths = (32, 64, 96, 128)
    for index, row in enumerate(accepted):
        request_id = index + 1
        burst = 0 if index == 1 else index
        expected = {
            "direction": "request",
            "epoch": 6,
            "transport_ordinal": index,
            "request_id": request_id,
            "sequence_id": 0x6000 + index,
            "tile_id": index % 4,
            "address_bytes": burst * 128 + (32 if index % 4 == 3 else 0),
            "length_bytes": (
                32
                if request_id in expected_fence_ids
                else lengths[index % len(lengths)]
            ),
        }
        if any(row[name] != value for name, value in expected.items()):
            raise ValueError("G06 accepted request differs from case generator")

    burst_by_key = {_event_key(row): row for row in bursts}
    dequeued_by_key = {_event_key(row): row for row in dequeued}
    if (
        len(burst_by_key) != len(bursts)
        or len(dequeued_by_key) != len(dequeued)
        or set(burst_by_key) != set(dequeued_by_key)
    ):
        raise ValueError("G06 command triple conservation failed")
    for key, issued in burst_by_key.items():
        completed = dequeued_by_key[key]
        if (
            issued["operation"] != completed["operation"]
            or issued["channel_id"] != completed["channel_id"]
            or completed["status"] != 0
            or completed["error_code"] != 0
            or completed["reason"] != "dram_completion"
        ):
            raise ValueError("G06 completion echo differs from command")
    fence_ids = {
        row["request_id"] for row in bursts if row["operation"] == 2
    }
    if fence_ids != expected_fence_ids:
        raise ValueError("G06 fence identities differ from case generator")
    if not allow_fences and fence_ids:
        raise ValueError("G06 non-fence case contains a fence")
    if any(row["operation"] not in {0, 2} for row in bursts):
        raise ValueError("G06 successful baseline contains unsupported write")
    if len(fence_ids) != summary["fence_commands"]:
        raise ValueError("G06 fence counter differs from raw commands")
    nonfence_ids = expected_ids - fence_ids
    consumed_ids = {row["request_id"] for row in consumed}
    if consumed_ids != nonfence_ids:
        raise ValueError("G06 consumed read-request ledger is incomplete")
    consumed_ordinals = [row["transport_ordinal"] for row in consumed]
    if consumed_ordinals != sorted(consumed_ordinals):
        raise ValueError("G06 payload consumption is out of transport order")
    main_release_by_ordinal = {
        row["transport_ordinal"]: row
        for row in rows
        if row["event_type"] == "reorder_release"
        and row["domain"] == "main"
        and row["direction"] == "response"
    }
    for request_id in nonfence_ids:
        parent = accepted_by_id[request_id]
        request_consumed = [
            row for row in consumed if row["request_id"] == request_id
        ]
        if (
            sum(row["wire_bytes"] for row in request_consumed)
            != parent["length_bytes"]
            or any(
                row["epoch"] != parent["epoch"]
                or row["transport_ordinal"]
                != parent["transport_ordinal"]
                for row in request_consumed
            )
        ):
            raise ValueError(
                "G06 consumed bytes or transport identity differ from request"
            )
        request_dequeued = [
            row for row in dequeued if row["request_id"] == request_id
        ]
        if (
            not request_dequeued
            or min(row["sim_time_fs"] for row in request_consumed)
            <= max(row["sim_time_fs"] for row in request_dequeued)
        ):
            raise ValueError(
                "G06 payload consumption is not later than completions"
            )
        release = main_release_by_ordinal.get(
            parent["transport_ordinal"]
        )
        if (
            release is None
            or min(row["sim_time_fs"] for row in request_consumed)
            <= release["sim_time_fs"]
        ):
            raise ValueError(
                "G06 payload consumption is not later than reorder release"
            )

    nonfence_useful = 0
    for request_id, parent in accepted_by_id.items():
        request_bursts_in_ledger = [
            row for row in bursts if row["request_id"] == request_id
        ]
        request_bursts = sorted(
            request_bursts_in_ledger,
            key=lambda row: row["internal_burst_index"],
        )
        if not request_bursts:
            raise ValueError("G06 accepted request has no command")
        if any(
            row["sim_time_fs"] <= parent["sim_time_fs"]
            for row in request_bursts
        ):
            raise ValueError("G06 command is not later than request acceptance")
        if any(
            row["epoch"] != parent["epoch"]
            or row["sequence_id"] != parent["sequence_id"]
            for row in request_bursts
        ):
            raise ValueError(
                "G06 command epoch or sequence differs from request"
            )
        indices = [row["internal_burst_index"] for row in request_bursts]
        if (
            indices != list(range(len(request_bursts)))
            or [
                row["internal_burst_index"]
                for row in request_bursts_in_ledger
            ]
            != indices
        ):
            raise ValueError("G06 request internal burst indices are incomplete")
        if request_id in fence_ids:
            fence = request_bursts[0]
            if (
                len(request_bursts) != 1
                or fence["operation"] != 2
                or fence["address_bytes"] != parent["address_bytes"]
                or fence["length_bytes"] != parent["length_bytes"]
                or fence["channel_id"]
                != (fence["address_bytes"] // 128) % channels
            ):
                raise ValueError("G06 fence command shape is invalid")
            continue
        if any(row["operation"] != 0 for row in request_bursts):
            raise ValueError("G06 request mixes command operations")
        intervals = sorted(
            (
                row["address_bytes"],
                row["address_bytes"] + row["length_bytes"],
            )
            for row in request_bursts
        )
        cursor = parent["address_bytes"]
        for start, end in intervals:
            if start != cursor or end <= start:
                raise ValueError("G06 command byte ranges do not partition request")
            cursor = end
        if cursor != parent["address_bytes"] + parent["length_bytes"]:
            raise ValueError("G06 command useful bytes differ from request")
        nonfence_useful += sum(
            row["length_bytes"] for row in request_bursts
        )

    native_by_key: dict[
        tuple[int, int, int], list[dict[str, Any]]
    ] = {}
    for row in dram_accepted:
        native_by_key.setdefault(_event_key(row), []).append(row)
        if (
            row["transaction_bytes"] != 64
            or row["channel_id"] not in range(channels)
            or row["is_write"] is not False
        ):
            raise ValueError("G06 native transaction shape is invalid")
    for key, command in burst_by_key.items():
        natives = native_by_key.get(key, [])
        if command["operation"] == 2:
            if natives:
                raise ValueError("G06 fence created a native transaction")
            continue
        if not natives:
            raise ValueError("G06 read command has no native transaction")
        count = (
            command["address_bytes"] % 64
            + command["length_bytes"]
            + 63
        ) // 64
        if (
            count != len(natives)
            or any(row["native_transaction_count"] != count for row in natives)
            or {row["native_transaction_index"] for row in natives}
            != set(range(count))
            or [row["native_transaction_index"] for row in natives]
            != list(range(count))
            or sum(row["length_bytes"] for row in natives)
            != command["length_bytes"]
        ):
            raise ValueError("G06 native split does not conserve command bytes")
        for row in natives:
            index = row["native_transaction_index"]
            logical_line = (
                command["address_bytes"] & ~63
            ) + index * 64
            useful_start = max(logical_line, command["address_bytes"])
            useful_end = min(
                logical_line + 64,
                command["address_bytes"] + command["length_bytes"],
            )
            if (
                row["address_bytes"] != useful_start
                or row["length_bytes"] != useful_end - useful_start
            ):
                raise ValueError(
                    "G06 native useful identity differs from split reference"
                )
            expected_dram_address = _expected_native_dram_address(
                command,
                index,
                channels,
            )
            if row["dram_address_bytes"] != expected_dram_address:
                raise ValueError(
                    "G06 native DRAM address differs from mapper geometry"
                )
        useful_intervals = sorted(
            (
                row["address_bytes"],
                row["address_bytes"] + row["length_bytes"],
            )
            for row in natives
        )
        cursor = command["address_bytes"]
        for start, end in useful_intervals:
            if start != cursor or end <= start:
                raise ValueError("G06 native useful ranges are not contiguous")
            cursor = end
        if cursor != command["address_bytes"] + command["length_bytes"]:
            raise ValueError("G06 native useful range differs from command")
        issued_at = command["sim_time_fs"]
        if any(row["sim_time_fs"] <= issued_at for row in natives):
            raise ValueError("G06 native transaction was not issued later")

    issues_by_serial = {
        row["issue_serial"]: row for row in dram_accepted
    }
    callbacks_by_issue = {
        row["issue_serial"]: row for row in dram_completed
    }
    callbacks_by_serial = {
        row["callback_serial"]: row for row in dram_completed
    }
    if (
        [row["issue_serial"] for row in dram_accepted]
        != list(range(len(dram_accepted)))
        or set(issues_by_serial) != set(range(len(dram_accepted)))
    ):
        raise ValueError("G06 issue serials are not contiguous")
    if (
        [row["callback_serial"] for row in dram_completed]
        != list(range(len(dram_completed)))
        or set(callbacks_by_serial) != set(range(len(dram_completed)))
    ):
        raise ValueError("G06 callback serials are not contiguous")
    if set(callbacks_by_issue) != set(issues_by_serial):
        raise ValueError("G06 callback issue identities are incomplete")
    identity_fields = (
        "epoch",
        "request_id",
        "internal_burst_index",
        "native_transaction_index",
        "native_transaction_count",
        "address_bytes",
        "length_bytes",
        "dram_address_bytes",
        "transaction_bytes",
        "operation",
        "is_write",
        "channel_id",
    )
    for serial, issue in issues_by_serial.items():
        callback = callbacks_by_issue[serial]
        if any(issue[name] != callback[name] for name in identity_fields):
            raise ValueError("G06 callback identity differs from issue")
        if callback["sim_time_fs"] <= issue["sim_time_fs"]:
            raise ValueError("G06 callback is not strictly later than issue")
    issue_cycles = [
        (row["channel_id"], row["domain_cycle"])
        for row in dram_accepted
    ]
    if len(issue_cycles) != len(set(issue_cycles)):
        raise ValueError("G06 channel accepted two transactions on one edge")
    fifo_issues: dict[tuple[bool, int], list[int]] = {}
    fifo_callbacks: dict[tuple[bool, int], list[int]] = {}
    for row in dram_accepted:
        fifo_issues.setdefault(
            (row["is_write"], row["dram_address_bytes"]), []
        ).append(row["issue_serial"])
    for row in sorted(
        dram_completed, key=lambda item: item["callback_serial"]
    ):
        fifo_callbacks.setdefault(
            (row["is_write"], row["dram_address_bytes"]), []
        ).append(row["issue_serial"])
        issue = issues_by_serial.get(row["issue_serial"])
        if issue is None or row["sim_time_fs"] <= issue["sim_time_fs"]:
            raise ValueError("G06 callback is not later than its issue")
    if fifo_callbacks != fifo_issues:
        raise ValueError("G06 same-address callback order is not FIFO")
    for key, command in burst_by_key.items():
        callback_times = [
            row["sim_time_fs"]
            for row in dram_completed
            if _event_key(row) == key
        ]
        if command["operation"] == 0 and (
            not callback_times
            or dequeued_by_key[key]["sim_time_fs"] <= max(callback_times)
        ):
            raise ValueError("G06 completion dequeued before native callbacks")

    requested_bytes = sum(row["length_bytes"] for row in accepted)
    scheduled_bytes = sum(
        row["transaction_bytes"] for row in dram_accepted
    )
    consumed_bytes = sum(row["wire_bytes"] for row in consumed)
    request_wire_bytes = requests * 48
    response_wire_bytes = sum(
        ((44 + (0 if request_id in fence_ids else row["length_bytes"]) + 7)
         // 8)
        * 8
        for request_id, row in accepted_by_id.items()
    )
    expected_wire_bytes = request_wire_bytes + response_wire_bytes
    final_time_fs = rows[-1]["sim_time_fs"]
    if (
        summary["measurement_start_fs"] != 42_000_000
        or summary["measurement_start_dram_cycle"] != 34
    ):
        raise ValueError("G06 measurement start differs from clock schedule")
    main_total_cycles = final_time_fs // 10_000_000 + 1
    link_total_cycles = final_time_fs // 14_000_000 + 1
    memory_total_cycles = final_time_fs // 11_000_000 + 1
    dram_total_cycles = final_time_fs // 1_250_000 + 1
    accepted_cycles = [row["domain_cycle"] for row in accepted]
    link_wait_cycles = (
        accepted_cycles[-1] - accepted_cycles[0] + 1 - len(accepted)
    )

    def reorder_wait(domain: str, direction: str) -> int:
        inserts = [
            row
            for row in rows
            if row["event_type"] == "reorder_insert"
            and row["domain"] == domain
            and row["direction"] == direction
        ]
        releases = [
            row
            for row in rows
            if row["event_type"] == "reorder_release"
            and row["domain"] == domain
            and row["direction"] == direction
        ]
        insert_by_ordinal = {
            row["transport_ordinal"]: row for row in inserts
        }
        release_by_ordinal = {
            row["transport_ordinal"]: row for row in releases
        }
        expected_ordinals = set(range(requests))
        if (
            len(inserts) != requests
            or len(releases) != requests
            or len({row["domain_cycle"] for row in inserts})
            != len(inserts)
            or len({row["domain_cycle"] for row in releases})
            != len(releases)
            or set(insert_by_ordinal) != expected_ordinals
            or set(release_by_ordinal) != expected_ordinals
            or [row["transport_ordinal"] for row in releases]
            != list(range(requests))
        ):
            raise ValueError("G06 reorder ledger is incomplete")
        for ordinal in expected_ordinals:
            inserted = insert_by_ordinal[ordinal]
            released = release_by_ordinal[ordinal]
            if (
                inserted["epoch"] != 6
                or released["epoch"] != 6
                or released["domain_cycle"] <= inserted["domain_cycle"]
            ):
                raise ValueError("G06 reorder identity or timing differs")
        for cycle in {
            row["domain_cycle"] for row in inserts + releases
        }:
            released_count = sum(
                row["domain_cycle"] <= cycle for row in releases
            )
            if domain == "main":
                accepted_count = sum(
                    row["domain_cycle"] <= cycle for row in accepted
                )
                expected_occupancy = accepted_count - released_count
            else:
                inserted_count = sum(
                    row["domain_cycle"] <= cycle for row in inserts
                )
                expected_occupancy = inserted_count - released_count
            if any(
                row["occupancy"] != expected_occupancy
                for row in inserts + releases
                if row["domain_cycle"] == cycle
            ):
                raise ValueError("G06 reorder occupancy differs from raw flow")
        insert_cycles = {
            ordinal: row["domain_cycle"]
            for ordinal, row in insert_by_ordinal.items()
        }
        wait = 0
        for ordinal, cycle in insert_cycles.items():
            blocking = [
                later_cycle
                for later, later_cycle in insert_cycles.items()
                if later > ordinal and later_cycle < cycle
            ]
            if blocking:
                wait += cycle - min(blocking)
        return wait

    memory_reorder_wait = reorder_wait("memory_fpga", "request")
    main_reorder_wait = reorder_wait("main", "response")
    raw_equalities = {
        "channels": channels,
        "requests": requests,
        "terminal": requests,
        "accepted_requests": requests,
        "parent_requests_issued": requests,
        "completed_requests": requests,
        "measurement_accepted": requests,
        "measurement_terminal": requests,
        "sim_time_fs": final_time_fs,
        "main_total_cycles": main_total_cycles,
        "main_cycles": main_total_cycles - 5,
        "link_total_cycles": link_total_cycles,
        "link_cycles": link_total_cycles - 4,
        "memory_fpga_cycles": memory_total_cycles - 4,
        "dram_cycles": (
            dram_total_cycles - summary["measurement_start_dram_cycle"]
        ),
        "consumer_active_main_cycles": main_total_cycles - 5,
        "starvation_main_cycles": main_total_cycles - 5 - len(consumed),
        "link_wait_main_cycles": link_wait_cycles,
        "main_reorder_wait_main_cycles": main_reorder_wait,
        "memory_ingress_reorder_wait_cycles": memory_reorder_wait,
        "link_credit_stall_cycles": 0,
        "link_rx_fifo_stall_cycles": 0,
        "memory_command_wait_cycles": 1 if allow_fences else 0,
        "memory_queue_occupancy_area": len(bursts),
        "memory_queue_peak_occupancy": 1,
        "token_peak_occupancy": 2,
        "raw_event_count": len(rows),
        "commands": len(bursts),
        "internal_bursts_issued": len(bursts),
        "completion_handshakes": len(dequeued),
        "requested_payload_bytes": requested_bytes,
        "useful_command_bytes": nonfence_useful,
        "scheduled_bytes": scheduled_bytes,
        "overfetch_bytes": scheduled_bytes - nonfence_useful,
        "completed_payload_bytes": nonfence_useful,
        "delivered_payload_bytes": nonfence_useful,
        "consumed_payload_bytes": consumed_bytes,
        "wire_bytes": expected_wire_bytes,
        "link_busy_beats": expected_wire_bytes // 8,
        "native_created": len(dram_accepted),
        "dram_accepted": len(dram_accepted),
        "dram_callbacks": len(dram_completed),
    }
    for name, expected in raw_equalities.items():
        if summary[name] != expected:
            raise ValueError(f"G06 raw replay differs from summary: {name}")
    if consumed_bytes != nonfence_useful:
        raise ValueError("G06 consumed logical bytes differ from read payload")
    channel_issues = [
        sum(row["channel_id"] == channel for row in dram_accepted)
        for channel in range(channels)
    ]
    channel_callbacks = [
        sum(row["channel_id"] == channel for row in dram_completed)
        for channel in range(channels)
    ]
    if (
        channel_issues != summary["channel_accepted"]
        or channel_callbacks != summary["channel_callbacks"]
        or any(count == 0 for count in channel_issues)
    ):
        raise ValueError("G06 per-channel raw conservation failed")
    return by_type


def validate_case(
    *,
    summary_path: Path,
    raw_path: Path,
    stats_path: Path,
    trace_paths: Mapping[int, Path],
    channels: int,
    requests: int,
) -> tuple[
    dict[str, Any],
    list[dict[str, Any]],
    dict[int, ChannelTraceMetrics],
]:
    summary = _summary(summary_path)
    rows = _read_raw_events(raw_path)
    if (
        "dramsim_library_sha256" not in summary
        or summary["channels"] != channels
        or summary["requests"] != requests
    ):
        raise ValueError("G06 case identity mismatch")
    if any(row["event_type"] in {"timeout", "deadlock"} for row in rows):
        raise ValueError("G06 successful case contains terminal failure")
    by_type = _validate_raw_conservation(
        summary,
        rows,
        channels=channels,
        requests=requests,
        allow_fences=False,
    )
    accepted = by_type.get("accepted", [])
    bursts = by_type.get("burst_issued", [])
    dram_accepted = by_type.get("dram_accepted", [])
    dram_completed = by_type.get("dram_completed", [])
    dequeued = by_type.get("dequeued", [])
    consumed = by_type.get("consumed", [])
    if len(accepted) != requests:
        raise ValueError("G06 accepted raw count mismatch")
    if {row["request_id"] for row in accepted} != set(
        range(1, requests + 1)
    ):
        raise ValueError("G06 accepted request identities are incomplete")
    if {row["request_id"] for row in consumed} != set(
        range(1, requests + 1)
    ):
        raise ValueError("G06 consumed request identities are incomplete")
    if len(bursts) != summary["commands"] or len(dequeued) != summary[
        "completion_handshakes"
    ]:
        raise ValueError("G06 command/completion ledger mismatch")
    if {_event_key(row) for row in bursts} != {
        _event_key(row) for row in dequeued
    }:
        raise ValueError("G06 command keys do not conserve")
    native = summary["native_created"]
    if (
        not (
            native
            == len(dram_accepted)
            == len(dram_completed)
        )
        or native != summary["dram_accepted"]
        or native != summary["dram_callbacks"]
    ):
        raise ValueError("G06 native transaction conservation failed")
    issues = {row["issue_serial"]: row for row in dram_accepted}
    callbacks = {row["issue_serial"]: row for row in dram_completed}
    if set(issues) != set(range(native)) or set(callbacks) != set(issues):
        raise ValueError("G06 issue/callback serial ledger is incomplete")
    if {row["callback_serial"] for row in dram_completed} != set(
        range(native)
    ):
        raise ValueError("G06 callback serial ledger is incomplete")
    compared = (
        "epoch",
        "request_id",
        "internal_burst_index",
        "native_transaction_index",
        "native_transaction_count",
        "address_bytes",
        "length_bytes",
        "dram_address_bytes",
        "transaction_bytes",
        "operation",
        "is_write",
        "channel_id",
    )
    for serial, issue in issues.items():
        callback = callbacks[serial]
        if any(issue[key] != callback[key] for key in compared):
            raise ValueError("G06 callback identity differs from issue")
        if callback["sim_time_fs"] <= issue["sim_time_fs"]:
            raise ValueError("G06 callback is not strictly later than issue")
    channel_issues = [
        sum(row["channel_id"] == channel for row in dram_accepted)
        for channel in range(channels)
    ]
    channel_callbacks = [
        sum(row["channel_id"] == channel for row in dram_completed)
        for channel in range(channels)
    ]
    if (
        channel_issues != summary["channel_accepted"]
        or channel_callbacks != summary["channel_callbacks"]
        or any(count == 0 for count in channel_issues)
    ):
        raise ValueError("G06 channel traffic conservation failed")
    scalar_equalities = {
        "terminal": requests,
        "accepted_requests": requests,
        "parent_requests_issued": requests,
        "completed_requests": requests,
        "measurement_accepted": requests,
        "measurement_terminal": requests,
        "requested_payload_bytes": summary["completed_payload_bytes"],
        "delivered_payload_bytes": summary["completed_payload_bytes"],
        "consumed_payload_bytes": summary["completed_payload_bytes"],
        "scheduled_bytes": summary["native_created"] * 64,
        "overfetch_bytes": (
            summary["scheduled_bytes"] - summary["useful_command_bytes"]
        ),
    }
    for key, expected in scalar_equalities.items():
        if summary[key] != expected:
            raise ValueError(f"G06 summary conservation failed: {key}")
    stats = load_final_stats(stats_path, channels)
    traces = {
        channel: load_command_trace(path, expected_channel=channel)
        for channel, path in trace_paths.items()
    }
    trace_metrics = validate_dram_evidence(
        stats,
        traces,
        channels=channels,
        measurement_start_cycle=summary[
            "measurement_start_dram_cycle"
        ],
    )
    if any(
        metric.num_cycles != summary["dram_cycles"]
        for metric in trace_metrics.values()
    ):
        raise ValueError("G06 RTL/DRAM measured window differs")
    return summary, rows, trace_metrics


def validate_fence_case(
    *,
    summary_path: Path,
    raw_path: Path,
    stats_path: Path,
    trace_paths: Mapping[int, Path],
) -> None:
    summary = _summary(summary_path)
    if "dramsim_library_sha256" not in summary:
        raise ValueError("G06 fence library provenance is missing")
    rows = _read_raw_events(raw_path)
    by_type = _validate_raw_conservation(
        summary,
        rows,
        channels=2,
        requests=8,
        allow_fences=True,
    )
    bursts = by_type.get("burst_issued", [])
    dequeued = by_type.get("dequeued", [])
    dram_rows = [
        row
        for row in rows
        if row["event_type"] in {"dram_accepted", "dram_completed"}
    ]
    fence_bursts = [row for row in bursts if row["operation"] == 2]
    fence_dequeued = [row for row in dequeued if row["operation"] == 2]
    fence_ids = {3, 6}
    if (
        summary["requests"] != 8
        or summary["terminal"] != 8
        or summary["commands"] != 8
        or summary["completion_handshakes"] != 8
        or summary["fence_commands"] != 2
        or {row["request_id"] for row in fence_bursts} != fence_ids
        or {row["request_id"] for row in fence_dequeued} != fence_ids
        or any(row["request_id"] in fence_ids for row in dram_rows)
    ):
        raise ValueError("G06 multiple-fence ordering gate failed")
    for request_id in fence_ids:
        issued = next(
            row["sim_time_fs"]
            for row in fence_bursts
            if row["request_id"] == request_id
        )
        completed = next(
            row["sim_time_fs"]
            for row in fence_dequeued
            if row["request_id"] == request_id
        )
        if completed <= issued:
            raise ValueError("G06 fence completion is not strictly later")
        earlier_callbacks = [
            row["sim_time_fs"]
            for row in dram_rows
            if row["event_type"] == "dram_completed"
            and row["request_id"] < request_id
        ]
        if earlier_callbacks and max(earlier_callbacks) >= completed:
            raise ValueError(
                "G06 fence dequeued before an earlier native callback"
            )
        later_commands = [
            row["sim_time_fs"]
            for row in bursts
            if row["request_id"] > request_id
        ]
        if later_commands and min(later_commands) <= completed:
            raise ValueError(
                "G06 post-fence command issued before fence completion"
            )
    stats = load_final_stats(stats_path, 2)
    traces = {
        channel: load_command_trace(path, expected_channel=channel)
        for channel, path in trace_paths.items()
    }
    metrics = validate_dram_evidence(
        stats,
        traces,
        channels=2,
        measurement_start_cycle=summary[
            "measurement_start_dram_cycle"
        ],
    )
    if any(
        item.num_cycles != summary["dram_cycles"]
        for item in metrics.values()
    ):
        raise ValueError("G06 fence DRAM window differs")


def validate_failure_case(
    *,
    summary_path: Path,
    raw_path: Path,
    stats_path: Path,
    expected_event: str,
) -> None:
    if expected_event not in {"timeout", "deadlock"}:
        raise ValueError("G06 failure event is unsupported")
    summary = json.loads(
        summary_path.read_text(encoding="utf-8"),
        parse_constant=lambda value: (_ for _ in ()).throw(
            ValueError(f"non-finite failure summary constant: {value}")
        ),
    )
    if (
        not isinstance(summary, dict)
        or summary.get("contract_version") != "2.0.0"
        or summary.get("status") != "failed"
        or summary.get("failure_event") != expected_event
        or not isinstance(summary.get("reason"), str)
        or not summary["reason"]
    ):
        raise ValueError("G06 preserved failure summary is invalid")
    counter_fields = {
        "sim_time_fs",
        "request_index",
        "terminal_count",
        "issue_queue_entries",
        "identity_outstanding",
        "aggregator_pending",
        "completion_queue_entries",
        "rtl_outstanding",
        "rtl_memory_ingress",
        "rtl_memory_queue",
        "rtl_token",
    }
    expected_fields = counter_fields | {
        "contract_version",
        "status",
        "failure_event",
        "reason",
        "dramsim_library_sha256",
    }
    if (
        set(summary) != expected_fields
        or not isinstance(summary["dramsim_library_sha256"], str)
        or re.fullmatch(
            r"[0-9a-f]{64}", summary["dramsim_library_sha256"]
        )
        is None
        or any(
            isinstance(summary[name], bool)
            or not isinstance(summary[name], int)
            or summary[name] < 0
            for name in counter_fields
        )
    ):
        raise ValueError("G06 failure queue/counter snapshot is invalid")
    rows = _read_raw_events(raw_path)
    expected_event_types = (
        {"accepted", "timeout"}
        if expected_event == "timeout"
        else {"deadlock"}
    )
    if {row["event_type"] for row in rows} != expected_event_types:
        raise ValueError("G06 failure raw event type set differs")
    terminal_rows = [
        row
        for row in rows
        if row["event_type"] in {"timeout", "deadlock"}
    ]
    if (
        not rows
        or len(terminal_rows) != 1
        or rows[-1]["event_type"] != expected_event
        or rows[-1]["reason"] != summary["reason"]
    ):
        raise ValueError("G06 failure raw ledger terminal row is invalid")
    for row in rows:
        if row["domain"] in {"main", "memory_fpga", "dram"} and (
            row["domain_cycle"] is None
        ):
            raise ValueError("G06 failure clocked event lacks a domain cycle")
        if row["domain"] == "main":
            expected_time = (row["domain_cycle"] - 1) * 10_000_000
        elif row["domain"] == "memory_fpga":
            expected_time = (row["domain_cycle"] - 1) * 11_000_000
        elif row["domain"] == "dram":
            expected_time = (row["domain_cycle"] + 34) * 1_250_000
        else:
            continue
        if row["sim_time_fs"] != expected_time:
            raise ValueError(
                "G06 failure domain cycle differs from integer-fs schedule"
            )
    if (
        summary["sim_time_fs"] != terminal_rows[0]["sim_time_fs"]
        or summary["sim_time_fs"] != rows[-1]["sim_time_fs"]
    ):
        raise ValueError("G06 failure summary time differs from terminal raw")
    accepted = [
        row for row in rows if row["event_type"] == "accepted"
    ]
    for event_type in (
        "accepted",
        "consumed",
        "burst_issued",
        "dequeued",
    ):
        cycles = [
            row["domain_cycle"]
            for row in rows
            if row["event_type"] == event_type
        ]
        if len(cycles) != len(set(cycles)):
            raise ValueError(
                f"G06 failure {event_type} fired twice on one edge"
            )
    if summary["request_index"] != len(accepted):
        raise ValueError("G06 failure request index differs from raw")
    for index, row in enumerate(accepted):
        burst = 0 if index == 1 else index
        expected = {
            "direction": "request",
            "epoch": 6,
            "transport_ordinal": index,
            "request_id": index + 1,
            "sequence_id": 0x6000 + index,
            "tile_id": index % 4,
            "address_bytes": burst * 128 + (32 if index % 4 == 3 else 0),
            "length_bytes": (32, 64, 96, 128)[index % 4],
        }
        if any(row[name] != value for name, value in expected.items()):
            raise ValueError(
                "G06 failure accepted prefix differs from case generator"
            )
    stats = load_final_stats(stats_path, 1)
    if set(stats) != {0}:
        raise ValueError("G06 failure DRAM final JSON channel differs")
    expected_snapshot = (
        {
            "reason": "maximum simulation time exceeded",
            "sim_time_fs": 101_250_000,
            "request_index": 4,
            "terminal_count": 0,
            "issue_queue_entries": 0,
            "identity_outstanding": 0,
            "aggregator_pending": 0,
            "completion_queue_entries": 0,
            "rtl_outstanding": 4,
            "rtl_memory_ingress": 0,
            "rtl_memory_queue": 0,
            "rtl_token": 0,
        }
        if expected_event == "timeout"
        else {
            "reason": "no committed progress inside deadlock window",
            "sim_time_fs": 42_500_000,
            "request_index": 0,
            "terminal_count": 0,
            "issue_queue_entries": 0,
            "identity_outstanding": 0,
            "aggregator_pending": 0,
            "completion_queue_entries": 0,
            "rtl_outstanding": 0,
            "rtl_memory_ingress": 0,
            "rtl_memory_queue": 0,
            "rtl_token": 0,
        }
    )
    if any(summary[name] != value for name, value in expected_snapshot.items()):
        raise ValueError("G06 failure snapshot differs from forced gate")
    expected_cycles = 47 if expected_event == "timeout" else 1
    command_counters = (
        "num_read_cmds",
        "num_write_cmds",
        "num_act_cmds",
        "num_pre_cmds",
        "num_ref_cmds",
        "num_refb_cmds",
        "num_srefe_cmds",
        "num_srefx_cmds",
    )
    if stats[0]["num_cycles"] != expected_cycles or any(
        stats[0][name] != 0 for name in command_counters
    ):
        raise ValueError("G06 failure DRAM counters differ from forced gate")


def _metric_rows(
    run_id: str,
    channels: int,
    requests: int,
    summary: Mapping[str, Any],
    trace: Mapping[int, ChannelTraceMetrics],
) -> list[dict[str, Any]]:
    case_id = _case_id(channels, requests)
    interval_seconds = summary["main_cycles"] * 10_000_000e-15
    active = summary["consumer_active_main_cycles"]
    definitions: list[
        tuple[str, int | float | None, str, str, str, int | None, str | None]
    ] = [
        ("sim_time_fs", summary["sim_time_fs"], "fs", "cosim_derived", "run", None, None),
        ("main_cycles", summary["main_cycles"], "cycles", "rtl_simulated", "run", None, None),
        ("memory_fpga_cycles", summary["memory_fpga_cycles"], "cycles", "rtl_simulated", "run", None, None),
        ("dram_cycles", summary["dram_cycles"], "cycles", "dram_simulated", "run", None, None),
        ("requests_offered", requests, "requests", "rtl_simulated", "run", None, None),
        ("requests_accepted", summary["accepted_requests"], "requests", "rtl_simulated", "run", None, None),
        ("requests_issued", summary["parent_requests_issued"], "requests", "rtl_simulated", "run", None, None),
        ("internal_bursts_issued", summary["internal_bursts_issued"], "requests", "rtl_simulated", "run", None, None),
        ("requests_completed", summary["completed_requests"], "requests", "rtl_simulated", "run", None, None),
        ("requests_canceled", 0, "requests", "cosim_derived", "run", None, None),
        ("requests_failed", 0, "requests", "cosim_derived", "run", None, None),
        ("requested_payload_bytes", summary["requested_payload_bytes"], "bytes", "rtl_simulated", "run", None, None),
        ("completed_payload_bytes", summary["completed_payload_bytes"], "bytes", "rtl_simulated", "run", None, None),
        ("delivered_payload_bytes", summary["delivered_payload_bytes"], "bytes", "rtl_simulated", "run", None, None),
        ("wire_bytes", summary["wire_bytes"], "bytes", "rtl_simulated", "run", None, None),
        (
            "effective_bandwidth_bytes_per_second",
            summary["delivered_payload_bytes"] / interval_seconds,
            "B/s",
            "cosim_derived",
            "run",
            None,
            None,
        ),
        ("memory_wait_memory_cycles", summary["memory_command_wait_cycles"], "cycles", "rtl_simulated", "run", None, None),
        ("main_reorder_wait_main_cycles", summary["main_reorder_wait_main_cycles"], "cycles", "rtl_simulated", "run", None, None),
        ("npu_starvation_main_cycles", summary["starvation_main_cycles"], "cycles", "rtl_simulated", "run", None, None),
        (
            "npu_starvation_ratio",
            summary["starvation_main_cycles"] / active if active else None,
            "ratio",
            "cosim_derived",
            "run",
            None,
            None if active else "consumer-active interval is zero",
        ),
        ("row_hits", sum(item.row_hits for item in trace.values()), "transactions", "dram_simulated", "run", None, None),
        ("row_misses", sum(item.row_misses for item in trace.values()), "transactions", "dram_simulated", "run", None, None),
        (
            "row_hit_ratio",
            (
                sum(item.row_hits for item in trace.values())
                / sum(item.row_hits + item.row_misses for item in trace.values())
            ),
            "ratio",
            "dram_simulated",
            "run",
            None,
            None,
        ),
        (
            "payload_efficiency",
            summary["delivered_payload_bytes"] / summary["wire_bytes"],
            "ratio",
            "cosim_derived",
            "run",
            None,
            None,
        ),
        ("queue_peak_occupancy", summary["memory_queue_peak_occupancy"], "entries", "rtl_simulated", "queue", 0, None),
        (
            "queue_mean_occupancy",
            summary["memory_queue_occupancy_area"] / summary["memory_fpga_cycles"],
            "entries",
            "cosim_derived",
            "queue",
            0,
            None,
        ),
        ("fifo_peak_occupancy", summary["token_peak_occupancy"], "entries", "rtl_simulated", "run", None, None),
    ]
    for channel, item in sorted(trace.items()):
        definitions.append(
            (
                "channel_busy_ratio",
                item.busy_ratio,
                "ratio",
                "dram_simulated",
                "channel",
                channel,
                None,
            )
        )
    rows = []
    for name, value, unit, evidence, scope, scope_id, reason in definitions:
        row = {
            "schema_version": "1.0.0",
            "run_id": run_id,
            "case_id": case_id,
            "repetition": 0,
            "seed": 0x606,
            "metric_name": name,
            "scope": scope,
            "scope_id": scope_id,
            "value": value,
            "unit": unit,
            "evidence_type": evidence,
            "aggregation": "raw",
            "valid": value is not None,
            "reason": reason,
        }
        validate_metric_row(row)
        rows.append(row)
    return rows


def _case_table(
    cases: Mapping[
        int, tuple[Mapping[str, Any], Mapping[int, ChannelTraceMetrics]]
    ],
) -> list[dict[str, Any]]:
    result = []
    for channels, (summary, trace) in sorted(cases.items()):
        hits = sum(item.row_hits for item in trace.values())
        misses = sum(item.row_misses for item in trace.values())
        result.append(
            {
                "channels": channels,
                "requests": summary["requests"],
                "native_transactions": summary["native_created"],
                "useful_bytes": summary["useful_command_bytes"],
                "scheduled_bytes": summary["scheduled_bytes"],
                "overfetch_bytes": summary["overfetch_bytes"],
                "dram_cycles": summary["dram_cycles"],
                "row_hits": hits,
                "row_misses": misses,
                "row_hit_ratio": hits / (hits + misses),
                "mean_channel_busy_ratio": sum(
                    item.busy_ratio for item in trace.values()
                )
                / channels,
                "evidence_type": "cosim_derived",
            }
        )
    return result


def _channel_table(
    cases: Mapping[
        int, tuple[Mapping[str, Any], Mapping[int, ChannelTraceMetrics]]
    ],
) -> list[dict[str, Any]]:
    return [
        {
            "channels": channels,
            "channel_id": channel,
            "dram_cycles": item.num_cycles,
            "read_commands": item.read_commands,
            "write_commands": item.write_commands,
            "row_hits": item.row_hits,
            "row_misses": item.row_misses,
            "row_hit_ratio": item.row_hit_ratio,
            "busy_cycles": item.busy_cycles,
            "channel_busy_ratio": item.busy_ratio,
            "evidence_type": "dram_simulated",
        }
        for channels, (_, trace) in sorted(cases.items())
        for channel, item in sorted(trace.items())
    ]


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        raise ValueError(f"cannot write empty G06 table: {path.name}")
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=tuple(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def _channel_svg(rows: list[dict[str, Any]]) -> str:
    width, height = 920, 500
    left, top, plot_height = 90, 80, 330
    count = len(rows)
    bar_width = 650 / max(count, 1)
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#f8fafc"/>',
        '<text x="460" y="38" text-anchor="middle" font-family="sans-serif" font-size="23" font-weight="700">G06 DRAM data-bus busy ratio by recorded channel</text>',
        f'<line x1="{left}" y1="{top + plot_height}" x2="840" y2="{top + plot_height}" stroke="#334155"/>',
        f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_height}" stroke="#334155"/>',
    ]
    for tick in range(6):
        ratio = tick / 5
        y = top + plot_height * (1 - ratio)
        lines.append(
            f'<text x="75" y="{y + 5:.1f}" text-anchor="end" font-family="sans-serif" font-size="12">{ratio:.1f}</text>'
        )
    colors = {1: "#2563eb", 2: "#7c3aed", 4: "#ea580c"}
    for index, row in enumerate(rows):
        x = left + 18 + index * bar_width
        bar_height = plot_height * row["channel_busy_ratio"]
        y = top + plot_height - bar_height
        lines.extend(
            [
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width - 12:.1f}" height="{bar_height:.1f}" fill="{colors[row["channels"]]}"/>',
                f'<text x="{x + (bar_width - 12) / 2:.1f}" y="{top + plot_height + 20}" text-anchor="middle" font-family="sans-serif" font-size="11">{row["channels"]}ch:{row["channel_id"]}</text>',
                f'<text x="{x + (bar_width - 12) / 2:.1f}" y="{max(y - 6, 64):.1f}" text-anchor="middle" font-family="sans-serif" font-size="10">{row["channel_busy_ratio"]:.3f}</text>',
            ]
        )
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def expected_correctness() -> dict[str, Any]:
    return {
        "all": True,
        "clean_git_archive": True,
        "pinned_clean_dramsim3": True,
        "scala_rtl_tests_passed": True,
        "adapter_tests_passed": True,
        "g04_memory_regression_passed": True,
        "g05_regression_passed": True,
        "schema_regression_passed": True,
        "full_python_regression_passed": True,
        "closed_loop_channels": [1, 2, 4],
        "all_channels_exercised": True,
        "request_conservation": True,
        "native_transaction_conservation": True,
        "callback_fifo_identity": True,
        "multiple_fence_ordering": True,
        "timeout_failure_preserved": True,
        "deadlock_failure_preserved": True,
        "strict_later_clock_visibility": True,
        "final_queues_drained": True,
        "dram_json_trace_replay": True,
        "deterministic_repeat_ch2": True,
        "representative_fst": True,
    }


def expected_claim_audit() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "claims": [
            {
                "id": "G06-C01",
                "status": "supported_cosim_claim",
                "claim": (
                    "The recorded generated RTL and pinned DRAMsim3 model "
                    "operated in a bounded callback-level closed loop for "
                    "the 1/2/4-channel cases."
                ),
                "evidence": [
                    "raw_events_ch1.csv",
                    "raw_events_ch2.csv",
                    "raw_events_ch4.csv",
                    "fence_raw_events.csv",
                    "timeout_raw_events.csv",
                    "deadlock_raw_events.csv",
                    "cases.csv",
                ],
            },
            {
                "id": "G06-C02",
                "status": "supported_dram_sim_claim",
                "claim": (
                    "Final DRAM JSON and command traces replay the recorded "
                    "command-level row and data-bus interval metrics."
                ),
                "evidence": [
                    "channel_metrics.csv",
                    "channel_metrics.svg",
                    "dramsim_stats_ch4.json",
                ],
            },
        ],
        "build_validation_checks": [
            {
                "id": "G06-B01",
                "status": "supported_build_claim",
                "check": (
                    "The producer was exported with git archive and linked "
                    "against the recorded clean pinned DRAMsim3 library."
                ),
                "evidence": [
                    "build_provenance.json",
                    "environment.json",
                    "git_state.json",
                ],
            }
        ],
        "prohibited_claims": PROHIBITED_CLAIMS,
    }


def _config(run_id: str, version: str, digest: str) -> str:
    return f"""goal: G06
run_id: {run_id}
contract_version: {version}
contract_sha256: {digest}
source: git_archive
channels: [1, 2, 4]
requests: {{1: 16, 2: 16, 4: 64}}
epoch: 6
main_clock_period_fs: 10000000
link_clock_period_fs: 14000000
memory_fpga_clock_period_fs: 11000000
dram_clock_period_fs: 1250000
dramsim3_commit: {DRAMSIM_COMMIT}
base_config: configs/DDR3_4Gb_x8_1600.ini
base_config_sha256: {BASE_CONFIG_SHA256}
runtime_ranks: 2
runtime_banks: 8
runtime_rows: 65536
runtime_native_columns: 128
g04_internal_columns: 64
native_transaction_bytes: 64
rtl_memory_queue_depth: 8
dramsim_transaction_queue_depth: 32
cmd_trace: true
address_trace: false
thermal: false
representative_fst_channels: 2
deterministic_repeat_channels: 2
"""


def _portable_command(command: list[str], source: Path) -> list[str]:
    result = []
    for argument in command:
        value = argument.replace(str(source), "$CLEAN_SOURCE")
        value = value.replace(str(ROOT), "$PROJECT_ROOT")
        result.append(value)
    return result


@contextmanager
def _orchestration_lock() -> Iterator[None]:
    G06_ORCHESTRATION_LOCK.parent.mkdir(parents=True, exist_ok=True)
    lock_path = G06_ORCHESTRATION_LOCK
    with lock_path.open("w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _serialized_g06(function: Any) -> Any:
    @wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        with _orchestration_lock():
            return function(*args, **kwargs)

    return wrapped


def _compile_provenance(clean_source: Path) -> dict[str, Any]:
    build_dir = clean_source / "build/g06-native-ch4"
    cache = (build_dir / "CMakeCache.txt").read_text(encoding="utf-8")
    compiler_match = re.search(
        r"^CMAKE_CXX_COMPILER:FILEPATH=(.+)$", cache, re.MULTILINE
    )
    if compiler_match is None:
        raise RuntimeError("G06 CMake compiler provenance is missing")
    compiler = Path(compiler_match.group(1))
    if not compiler.is_file():
        raise RuntimeError("G06 recorded CMake compiler is unavailable")
    database = json.loads(
        (build_dir / "compile_commands.json").read_text(encoding="utf-8")
    )
    if not isinstance(database, list):
        raise RuntimeError("G06 compile command database is invalid")
    source = (clean_source / "native/g06_cosim.cpp").resolve()
    records = [
        record
        for record in database
        if isinstance(record, dict)
        and isinstance(record.get("file"), str)
        and Path(record["file"]).resolve() == source
    ]
    if len(records) != 1:
        raise RuntimeError("G06 cosim compile command is not unique")
    record = records[0]
    if isinstance(record.get("arguments"), list) and all(
        isinstance(item, str) for item in record["arguments"]
    ):
        arguments = list(record["arguments"])
    elif isinstance(record.get("command"), str):
        arguments = shlex.split(record["command"])
    else:
        raise RuntimeError("G06 cosim compile command is invalid")
    command_compiler = Path(arguments[0])
    if command_compiler.absolute() != compiler.absolute():
        raise RuntimeError("G06 compile command compiler differs from CMake")
    version = subprocess.run(
        [str(compiler), "--version"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()[0]
    compiler_locator = _portable_command([str(compiler)], clean_source)[0]
    portable_arguments = [
        compiler_locator,
        *_portable_command(arguments[1:], clean_source),
    ]
    return {
        "compiler_path": compiler_locator,
        "compiler_version": version,
        "cosim_compile_command": portable_arguments,
    }


def _checksums(run_dir: Path) -> None:
    content = "".join(
        f"{sha256(path)}  {path.name}\n"
        for path in sorted(run_dir.iterdir())
        if path.is_file() and path.name != "checksums.sha256"
    )
    (run_dir / "checksums.sha256").write_text(content, encoding="utf-8")


def _build_provenance_unlocked(clean_source: Path) -> dict[str, Any]:
    executable = clean_source / "build/g06-native-ch4/varp_g06_cosim"
    library = DRAMSIM_ROOT / "libdramsim3.so"
    if not executable.is_file() or not library.is_file():
        raise RuntimeError("G06 built executable or DRAMsim3 library is missing")
    ldd = subprocess.run(
        ["ldd", str(executable)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    match = re.search(r"libdramsim3\.so => (\S+)", ldd)
    if match is None:
        raise RuntimeError("G06 loaded DRAMsim3 library is not visible")
    loaded = Path(match.group(1)).resolve()
    if loaded != library.resolve():
        raise RuntimeError("G06 loaded an unexpected DRAMsim3 library")
    notes = subprocess.run(
        ["readelf", "-n", str(library)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    build_id = re.search(r"Build ID: ([0-9a-f]+)", notes)
    if build_id is None:
        raise RuntimeError("G06 DRAMsim3 ELF build ID is missing")
    commit = subprocess.run(
        ["git", "-C", str(DRAMSIM_ROOT), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    status = subprocess.run(
        ["git", "-C", str(DRAMSIM_ROOT), "status", "--short"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    compile_provenance = _compile_provenance(clean_source)
    return {
        "schema_version": 1,
        "dramsim3_commit": commit,
        "dramsim3_tracked_status": status,
        "library_realpath": "$PROJECT_ROOT/build/deps/DRAMsim3/libdramsim3.so",
        "library_sha256": sha256(library),
        "library_elf_build_id": build_id.group(1),
        "loaded_library_realpath": "$PROJECT_ROOT/build/deps/DRAMsim3/libdramsim3.so",
        "executable_sha256": sha256(executable),
        "cmake_version": subprocess.run(
            [str(ROOT / ".venv/bin/cmake"), "--version"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()[0],
        **compile_provenance,
        "verilator_version": subprocess.run(
            ["verilator", "--version"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip(),
        "cmake_build_type": "Release",
        "cxx_standard": 17,
        "adapter_compile_flags": [
            "-Wall",
            "-Wextra",
            "-Wpedantic",
            "-Werror",
        ],
        "canonical_rtl_path": (
            "$PROJECT_ROOT/build/g06-canonical-rtl/ch4/G06CosimTop.v"
        ),
        "verilator_args": ["--threads", "1", "-Wno-fatal", "--trace-fst"],
        "dramsim_cmake": {
            "CMD_TRACE": True,
            "ADDR_TRACE": False,
            "THERMAL": False,
        },
        "generated_rtl_sha256": {
            str(channel): sha256(
                clean_source
                / f"build/g06-rtl/ch{channel}/G06CosimTop.v"
            )
            for channel in CASE_REQUESTS
        },
    }


def _build_provenance(clean_source: Path) -> dict[str, Any]:
    with _exclusive_lock(G06_LOCK_PATH):
        return _build_provenance_unlocked(clean_source)


def _validate_build_provenance_shape(provenance: Any) -> None:
    keys = {
        "schema_version",
        "dramsim3_commit",
        "dramsim3_tracked_status",
        "library_realpath",
        "library_sha256",
        "library_elf_build_id",
        "loaded_library_realpath",
        "executable_sha256",
        "cmake_version",
        "compiler_path",
        "compiler_version",
        "cosim_compile_command",
        "verilator_version",
        "cmake_build_type",
        "cxx_standard",
        "adapter_compile_flags",
        "canonical_rtl_path",
        "verilator_args",
        "dramsim_cmake",
        "generated_rtl_sha256",
    }
    if not isinstance(provenance, dict) or set(provenance) != keys:
        raise ValueError("G06 build provenance fields are invalid")
    generated = provenance["generated_rtl_sha256"]
    if not isinstance(generated, dict) or set(generated) != {"1", "2", "4"}:
        raise ValueError("G06 generated RTL provenance is invalid")
    hashes = [
        provenance["library_sha256"],
        provenance["executable_sha256"],
        *generated.values(),
    ]
    if any(
        not isinstance(value, str)
        or re.fullmatch(r"[0-9a-f]{64}", value) is None
        for value in hashes
    ):
        raise ValueError("G06 build provenance hashes are invalid")
    build_id = provenance["library_elf_build_id"]
    if (
        not isinstance(build_id, str)
        or re.fullmatch(r"[0-9a-f]+", build_id) is None
        or not isinstance(provenance["cmake_version"], str)
        or not provenance["cmake_version"]
        or not isinstance(provenance["verilator_version"], str)
        or not provenance["verilator_version"]
    ):
        raise ValueError("G06 build tool provenance is invalid")
    command = provenance["cosim_compile_command"]
    compiler_locator = provenance["compiler_path"]
    locator_is_valid = isinstance(compiler_locator, str) and (
        Path(compiler_locator).is_absolute()
        or compiler_locator.startswith("$PROJECT_ROOT/")
        or compiler_locator.startswith("$CLEAN_SOURCE/")
    )
    required_arguments = {
        "-DVARP_G06_CHANNELS=4",
        "-ffile-prefix-map=$CLEAN_SOURCE=/varp/source",
        (
            "-ffile-prefix-map=$CLEAN_SOURCE/build/g06-native-ch4="
            "/varp/build"
        ),
        "-Wall",
        "-Wextra",
        "-Wpedantic",
        "-Werror",
        "$CLEAN_SOURCE/native/g06_cosim.cpp",
    }
    if (
        provenance["schema_version"] != 1
        or provenance["dramsim3_commit"] != DRAMSIM_COMMIT
        or provenance["dramsim3_tracked_status"] != ""
        or provenance["library_realpath"]
        != "$PROJECT_ROOT/build/deps/DRAMsim3/libdramsim3.so"
        or provenance["loaded_library_realpath"]
        != "$PROJECT_ROOT/build/deps/DRAMsim3/libdramsim3.so"
        or not locator_is_valid
        or not isinstance(provenance["compiler_version"], str)
        or not provenance["compiler_version"]
        or not isinstance(command, list)
        or not command
        or not all(isinstance(item, str) for item in command)
        or command[0] != provenance["compiler_path"]
        or not required_arguments.issubset(command)
        or provenance["cmake_build_type"] != "Release"
        or provenance["cxx_standard"] != 17
        or provenance["adapter_compile_flags"]
        != ["-Wall", "-Wextra", "-Wpedantic", "-Werror"]
        or provenance["canonical_rtl_path"]
        != "$PROJECT_ROOT/build/g06-canonical-rtl/ch4/G06CosimTop.v"
        or provenance["verilator_args"]
        != ["--threads", "1", "-Wno-fatal", "--trace-fst"]
        or provenance["dramsim_cmake"]
        != {"ADDR_TRACE": False, "CMD_TRACE": True, "THERMAL": False}
    ):
        raise ValueError("G06 build provenance is invalid")


def _validate_case_library_provenance(
    run_dir: Path, provenance: Mapping[str, Any]
) -> None:
    summaries = [
        _summary(run_dir / f"summary_ch{channels}.json")
        for channels in CASE_REQUESTS
    ]
    summaries.append(_summary(run_dir / "fence_summary.json"))
    hashes = {
        summary.get("dramsim_library_sha256") for summary in summaries
    }
    for expected_event in ("timeout", "deadlock"):
        failure = json.loads(
            (
                run_dir / f"{expected_event}_summary.json"
            ).read_text(encoding="utf-8")
        )
        hashes.add(failure.get("dramsim_library_sha256"))
    if hashes != {provenance["library_sha256"]}:
        raise ValueError(
            "G06 case library hashes differ from build provenance"
        )


def _report(
    producer: str,
    version: str,
    digest: str,
    cases: Mapping[
        int, tuple[Mapping[str, Any], Mapping[int, ChannelTraceMetrics]]
    ],
    python_tests: int,
) -> str:
    lines = [
        "# G06 Verilator–DRAMsim3 Closed-Loop Co-simulation",
        "",
        f"Producer commit `{producer}` was exported with `git archive`. "
        f"Contract `{version}` / `{digest}` was used throughout.",
        "",
        "The generated RTL and pinned DRAMsim3 model completed the recorded "
        "1/2/4-channel matrix with traffic on every configured channel:",
        "",
        "| Channels | Requests | Native transactions | DRAM cycles | Row-hit ratio | Mean busy ratio |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for channels, (summary, trace) in sorted(cases.items()):
        hits = sum(item.row_hits for item in trace.values())
        commands = sum(
            item.row_hits + item.row_misses for item in trace.values()
        )
        busy = sum(item.busy_ratio for item in trace.values()) / channels
        lines.append(
            f"| {channels} | {summary['requests']} | "
            f"{summary['native_created']} | {summary['dram_cycles']} | "
            f"{hits / commands:.6f} | {busy:.6f} |"
        )
    lines.extend(
        [
            "",
            f"The clean source passed the G06 Scala/Verilator suite, G04 "
            f"memory and G05 link RTL regressions, schema validation, and "
            f"{python_tests} Python tests. The adapter's 139 checks passed "
            "in every native build. "
            "A separate 2-channel gate completed two ordered fences without "
            "creating a DRAM transaction for either fence. Independent "
            "one-channel gates preserved timeout and deadlock terminal "
            "summaries, raw rows, and final DRAM JSON. "
            "The 2-channel case repeated byte-for-byte for its summary, raw "
            "ledger, final JSON, and command traces.",
            "",
            "The raw ledgers conserve accepted parent requests, mapped "
            "commands, successful 64-byte submissions, FIFO-matched "
            "callbacks, memory completions, and terminal consumption. Row "
            "metrics count issued DRAM commands. Channel busy ratios replay "
            "only clipped READ/WRITE data intervals from immutable command "
            "traces; they are not inferred from average bandwidth.",
            "",
            "This is bounded callback-level simulation evidence. It does not "
            "claim FPGA timing closure, PHY or board bandwidth, signal "
            "integrity, power, thermal behavior, payload-data correctness, "
            "physical write completion, or end-to-end product performance.",
            "",
        ]
    )
    return "\n".join(lines)


def _case_command(
    clean_source: Path,
    case_dir: Path,
    channels: int,
    *,
    fst: bool,
    requests: int | None = None,
    fence_every: int = 0,
) -> list[str]:
    command = [
        str(ROOT / ".venv/bin/python"),
        "-m",
        "varp.g06_case",
        "--source-root",
        str(clean_source),
        "--dramsim-root",
        str(DRAMSIM_ROOT),
        "--rtl-source",
        str(clean_source / f"build/g06-rtl/ch{channels}/G06CosimTop.v"),
        "--canonical-rtl-root",
        str(CANONICAL_RTL_ROOT),
        "--case-dir",
        str(case_dir),
        "--channels",
        str(channels),
        "--requests",
        str(CASE_REQUESTS[channels] if requests is None else requests),
        "--cmake",
        str(ROOT / ".venv/bin/cmake"),
        "--ninja",
        str(ROOT / ".venv/bin/ninja"),
    ]
    if fst:
        command.append("--fst")
    if fence_every:
        command += ["--fence-every", str(fence_every)]
    return command


def _failure_command(
    clean_source: Path,
    case_dir: Path,
    expected_event: str,
) -> list[str]:
    if expected_event == "timeout":
        max_time_fs, deadlock_fs = 100_000_000, 50_000_000
    elif expected_event == "deadlock":
        max_time_fs, deadlock_fs = 100_000_000, 1
    else:
        raise ValueError("unsupported G06 failure gate")
    return [
        str(ROOT / ".venv/bin/python"),
        "-m",
        "varp.g06_failure_case",
        "--executable",
        str(clean_source / "build/g06-native-ch1/varp_g06_cosim"),
        "--config",
        str(case_dir.parent / "ch1/derived.ini"),
        "--case-dir",
        str(case_dir),
        "--dramsim-root",
        str(DRAMSIM_ROOT),
        "--expected-event",
        expected_event,
        "--max-time-fs",
        str(max_time_fs),
        "--deadlock-fs",
        str(deadlock_fs),
    ]


def _copy_case(case: Path, run_dir: Path, channels: int) -> None:
    mappings = {
        "summary.json": f"summary_ch{channels}.json",
        "raw_events.csv": f"raw_events_ch{channels}.csv",
        "derived.ini": f"derived_ch{channels}.ini",
        "ini_provenance.json": f"ini_provenance_ch{channels}.json",
        "dram/dramsim3.json": f"dramsim_stats_ch{channels}.json",
        "dram/dramsim3.txt": f"dramsim_text_ch{channels}.txt",
    }
    for source, destination in mappings.items():
        shutil.copy2(case / source, run_dir / destination)
    for channel in range(channels):
        shutil.copy2(
            case / f"dram/dramsim3ch_{channel}cmd.trace",
            run_dir / f"dramsim_cmd_ch{channels}_{channel}.trace",
        )


def _copy_fence_case(case: Path, run_dir: Path) -> None:
    mappings = {
        "summary.json": "fence_summary.json",
        "raw_events.csv": "fence_raw_events.csv",
        "derived.ini": "fence_derived.ini",
        "ini_provenance.json": "fence_ini_provenance.json",
        "dram/dramsim3.json": "fence_dramsim_stats.json",
        "dram/dramsim3ch_0cmd.trace": "fence_dramsim_cmd_0.trace",
        "dram/dramsim3ch_1cmd.trace": "fence_dramsim_cmd_1.trace",
    }
    for source, destination in mappings.items():
        shutil.copy2(case / source, run_dir / destination)


def _copy_failure_case(
    case: Path, run_dir: Path, expected_event: str
) -> None:
    mappings = {
        "summary.json": f"{expected_event}_summary.json",
        "raw_events.csv": f"{expected_event}_raw_events.csv",
        "dram/dramsim3.json": f"{expected_event}_dramsim_stats.json",
    }
    for source, destination in mappings.items():
        shutil.copy2(case / source, run_dir / destination)


def _determinism(primary: Path, repeat: Path) -> dict[str, Any]:
    files = [
        "summary.json",
        "raw_events.csv",
        "derived.ini",
        "ini_provenance.json",
        "dram/dramsim3.json",
        "dram/dramsim3.txt",
        "dram/dramsim3ch_0cmd.trace",
        "dram/dramsim3ch_1cmd.trace",
    ]
    records = []
    for relative in files:
        left = sha256(primary / relative)
        right = sha256(repeat / relative)
        if left != right:
            raise RuntimeError(f"G06 repeat differs: {relative}")
        records.append({"path": relative, "sha256": left})
    return {
        "schema_version": 1,
        "channels": 2,
        "byte_identical": True,
        "files": records,
    }


@_serialized_g06
def generate(run_id: str = DEFAULT_RUN_ID) -> Path:
    if re.fullmatch(r"[A-Za-z0-9_-]+", run_id) is None:
        raise ValueError("run-id may contain only letters, digits, '-' and '_'")
    if git("status", "--short"):
        raise RuntimeError("G06 evidence requires a clean producer worktree")
    producer = git("rev-parse", "HEAD")
    clean_parent = ROOT / "build/g06-clean-room"
    if clean_parent.exists():
        shutil.rmtree(clean_parent)
    clean_source = clean_parent / "source"
    extract_clean_source(producer, clean_source)
    environment = _environment(clean_source)
    python = str(ROOT / ".venv/bin/python")
    cases_root = clean_source / "build/g06-cases"
    stages = [
        run_stage(
            "g06_rtl",
            [
                "sbt",
                "testOnly varp.G06CosimTopSpec",
                "runMain varp.cosim.GenerateG06CosimTop build/g06-rtl",
            ],
            clean_source,
            environment=environment,
        ),
        run_stage(
            "g04_memory_regression",
            ["sbt", "testOnly varp.MemoryFpgaSpec"],
            clean_source,
            environment=environment,
        ),
        run_stage(
            "g05_rtl_regression",
            ["sbt", "testOnly varp.ChipLinkSpec"],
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
            "full_python_regression",
            [python, "-m", "unittest", "discover", "-s", "tests", "-v"],
            clean_source,
            environment=environment,
        ),
    ]
    for channels in CASE_REQUESTS:
        stages.append(
            run_stage(
                f"g06_case_ch{channels}",
                _case_command(
                    clean_source,
                    cases_root / f"ch{channels}",
                    channels,
                    fst=channels == 2,
                ),
                clean_source,
                environment=environment,
            )
        )
    for expected_event in ("timeout", "deadlock"):
        stages.append(
            run_stage(
                f"g06_{expected_event}_gate_ch1",
                _failure_command(
                    clean_source,
                    cases_root / f"ch1-{expected_event}",
                    expected_event,
                ),
                clean_source,
                environment=environment,
            )
        )
    stages.append(
        run_stage(
            "g06_fence_gate_ch2",
            _case_command(
                clean_source,
                cases_root / "ch2-fence",
                2,
                fst=False,
                requests=8,
                fence_every=3,
            ),
            clean_source,
            environment=environment,
        )
    )
    stages.append(
        run_stage(
            "g06_repeat_ch2",
            _case_command(
                clean_source,
                cases_root / "ch2-repeat",
                2,
                fst=False,
            ),
            clean_source,
            environment=environment,
        )
    )
    failures = [stage["stage"] for stage in stages if stage["returncode"]]
    if failures:
        raise RuntimeError(
            "clean-room G06 stages failed: " + ", ".join(failures)
        )
    version, digest = _contract_identity(clean_source)
    schema_result = json.loads(stages[3]["stdout"])
    if (
        schema_result.get("status") != "pass"
        or schema_result.get("contract_version") != version
        or schema_result.get("contract_sha256") != digest
    ):
        raise RuntimeError("G06 schema regression identity mismatch")
    python_match = re.search(
        r"Ran (\d+) tests?",
        stages[4]["stdout"] + stages[4]["stderr"],
    )
    if python_match is None or "\nOK\n" not in stages[4]["stderr"]:
        raise RuntimeError("G06 Python regression result is invalid")
    python_tests = int(python_match.group(1))
    determinism = _determinism(
        cases_root / "ch2", cases_root / "ch2-repeat"
    )

    run_dir = ROOT / "results/runs" / run_id
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    shutil.copy2(
        clean_source / "docs/figures/G06_cosim_architecture.svg",
        run_dir / "architecture.svg",
    )
    shutil.copy2(
        cases_root / "ch2/waveform.fst", run_dir / "waveform.fst"
    )
    for channels in CASE_REQUESTS:
        _copy_case(cases_root / f"ch{channels}", run_dir, channels)
    for expected_event in ("timeout", "deadlock"):
        _copy_failure_case(
            cases_root / f"ch1-{expected_event}",
            run_dir,
            expected_event,
        )
    _copy_fence_case(cases_root / "ch2-fence", run_dir)

    cases: dict[
        int, tuple[dict[str, Any], dict[int, ChannelTraceMetrics]]
    ] = {}
    all_metrics: list[dict[str, Any]] = []
    for channels, requests in CASE_REQUESTS.items():
        summary, _, trace = validate_case(
            summary_path=run_dir / f"summary_ch{channels}.json",
            raw_path=run_dir / f"raw_events_ch{channels}.csv",
            stats_path=run_dir / f"dramsim_stats_ch{channels}.json",
            trace_paths={
                channel: run_dir
                / f"dramsim_cmd_ch{channels}_{channel}.trace"
                for channel in range(channels)
            },
            channels=channels,
            requests=requests,
        )
        cases[channels] = (summary, trace)
        all_metrics.extend(
            _metric_rows(run_id, channels, requests, summary, trace)
        )
    validate_fence_case(
        summary_path=run_dir / "fence_summary.json",
        raw_path=run_dir / "fence_raw_events.csv",
        stats_path=run_dir / "fence_dramsim_stats.json",
        trace_paths={
            channel: run_dir / f"fence_dramsim_cmd_{channel}.trace"
            for channel in range(2)
        },
    )
    for expected_event in ("timeout", "deadlock"):
        validate_failure_case(
            summary_path=run_dir / f"{expected_event}_summary.json",
            raw_path=run_dir / f"{expected_event}_raw_events.csv",
            stats_path=run_dir / f"{expected_event}_dramsim_stats.json",
            expected_event=expected_event,
        )
    _write_csv(run_dir / "metrics.csv", all_metrics)
    case_rows = _case_table(cases)
    channel_rows = _channel_table(cases)
    _write_csv(run_dir / "cases.csv", case_rows)
    _write_csv(run_dir / "channel_metrics.csv", channel_rows)
    (run_dir / "channel_metrics.svg").write_text(
        _channel_svg(channel_rows), encoding="utf-8"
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
    write_json(
        run_dir / "manifest.json",
        {
            "schema_version": 1,
            "goal": "G06",
            "run_id": run_id,
            "producer_commit": producer,
            "contract_version": version,
            "contract_sha256": digest,
            "clean_source": True,
            "reproduce": f"make g06 G06_RUN_ID={run_id}",
            "inputs": inputs,
            "cases": [
                {
                    "channels": channels,
                    "requests": requests,
                    "case_id": _case_id(channels, requests),
                }
                for channels, requests in CASE_REQUESTS.items()
            ],
            "visualizations": [
                "architecture.svg",
                "channel_metrics.svg",
            ],
            "processed_tables": ["cases.csv", "channel_metrics.csv"],
            "raw_ledgers": [
                f"raw_events_ch{channel}.csv"
                for channel in CASE_REQUESTS
            ]
            + [
                "fence_raw_events.csv",
                "timeout_raw_events.csv",
                "deadlock_raw_events.csv",
            ],
            "waveform": "waveform.fst",
        },
    )
    (run_dir / "config.resolved.yaml").write_text(
        _config(run_id, version, digest), encoding="utf-8"
    )
    write_json(run_dir / "correctness.json", expected_correctness())
    write_json(run_dir / "claim_audit.json", expected_claim_audit())
    write_json(run_dir / "determinism.json", determinism)
    provenance = _build_provenance(clean_source)
    _validate_build_provenance_shape(provenance)
    _validate_case_library_provenance(run_dir, provenance)
    write_json(run_dir / "build_provenance.json", provenance)
    write_json(
        run_dir / "waveform_provenance.json",
        {
            "schema_version": 1,
            "waveform": "waveform.fst",
            "sha256": sha256(run_dir / "waveform.fst"),
            "format": "FST",
            "simulator": "Verilator",
            "channels": 2,
            "requests": CASE_REQUESTS[2],
            "producer_commit": producer,
        },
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
                        _portable_command(stage["command"], clean_source)
                    ),
                }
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
        _report(producer, version, digest, cases, python_tests),
        encoding="utf-8",
    )
    _checksums(run_dir)
    reports = ROOT / "results/reports"
    figures = ROOT / "results/figures/svg"
    tables = ROOT / "results/tables"
    reports.mkdir(parents=True, exist_ok=True)
    figures.mkdir(parents=True, exist_ok=True)
    tables.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        run_dir / "report.md", reports / "G06_dramsim_cosim_report.md"
    )
    shutil.copy2(
        run_dir / "channel_metrics.svg",
        figures / "G06_channel_metrics.svg",
    )
    shutil.copy2(
        run_dir / "channel_metrics.csv",
        tables / "G06_channel_metrics.csv",
    )
    return run_dir


def _read_csv_typed(path: Path) -> list[dict[str, Any]]:
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    result: list[dict[str, Any]] = []
    for row in rows:
        converted: dict[str, Any] = {}
        for key, value in row.items():
            if key == "evidence_type":
                converted[key] = value
            elif any(character in value for character in ".eE"):
                converted[key] = float(value)
            else:
                converted[key] = int(value)
        result.append(converted)
    return result


def _read_metrics(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != METRIC_FIELDS:
            raise ValueError("G06 metric columns are invalid")
        for raw in reader:
            row: dict[str, Any] = dict(raw)
            row["repetition"] = int(raw["repetition"])
            row["seed"] = int(raw["seed"])
            row["scope_id"] = (
                None if raw["scope_id"] == "" else int(raw["scope_id"])
            )
            row["value"] = (
                None
                if raw["value"] == ""
                else (
                    float(raw["value"])
                    if any(item in raw["value"] for item in ".eE")
                    else int(raw["value"])
                )
            )
            row["valid"] = raw["valid"] == "True"
            row["reason"] = raw["reason"] or None
            validate_metric_row(row)
            rows.append(row)
    return rows


def _section(log: str, stage: str) -> str:
    marker = f"===== {stage} =====\n"
    start = log.find(marker)
    if start < 0 or log.count(marker) != 1:
        raise ValueError("G06 stage log framing is invalid")
    start += len(marker)
    later = [
        log.find(f"===== {other} =====\n", start)
        for other in STAGES
        if log.find(f"===== {other} =====\n", start) >= 0
    ]
    return log[start : min(later) if later else len(log)]


def _replay_cases(
    clean_source: Path,
    recorded: Path,
    environment: dict[str, str],
) -> None:
    rtl = run_stage(
        "replay_g06_rtl",
        [
            "sbt",
            "testOnly varp.G06CosimTopSpec",
            "runMain varp.cosim.GenerateG06CosimTop build/g06-rtl",
        ],
        clean_source,
        environment=environment,
    )
    if rtl["returncode"]:
        raise ValueError("G06 producer RTL replay failed")
    replay_root = clean_source / "build/g06-replay-cases"
    for channels in CASE_REQUESTS:
        replay = run_stage(
            f"replay_g06_ch{channels}",
            _case_command(
                clean_source,
                replay_root / f"ch{channels}",
                channels,
                fst=False,
            ),
            clean_source,
            environment=environment,
        )
        if replay["returncode"]:
            raise ValueError(f"G06 replay ch{channels} failed")
        pairs = [
            (
                replay_root / f"ch{channels}/summary.json",
                recorded / f"summary_ch{channels}.json",
            ),
            (
                replay_root / f"ch{channels}/raw_events.csv",
                recorded / f"raw_events_ch{channels}.csv",
            ),
            (
                replay_root / f"ch{channels}/dram/dramsim3.json",
                recorded / f"dramsim_stats_ch{channels}.json",
            ),
            (
                replay_root / f"ch{channels}/dram/dramsim3.txt",
                recorded / f"dramsim_text_ch{channels}.txt",
            ),
            (
                replay_root / f"ch{channels}/derived.ini",
                recorded / f"derived_ch{channels}.ini",
            ),
            (
                replay_root / f"ch{channels}/ini_provenance.json",
                recorded / f"ini_provenance_ch{channels}.json",
            ),
        ]
        pairs.extend(
            (
                replay_root
                / f"ch{channels}/dram/dramsim3ch_{channel}cmd.trace",
                recorded / f"dramsim_cmd_ch{channels}_{channel}.trace",
            )
            for channel in range(channels)
        )
        for observed, expected in pairs:
            if observed.read_bytes() != expected.read_bytes():
                raise ValueError(
                    f"G06 clean replay differs: {expected.name}"
                )
    repeat = run_stage(
        "replay_g06_repeat_ch2",
        _case_command(
            clean_source,
            replay_root / "ch2-repeat",
            2,
            fst=False,
        ),
        clean_source,
        environment=environment,
    )
    if repeat["returncode"]:
        raise ValueError("G06 repeat replay failed")
    replay_determinism = _determinism(
        replay_root / "ch2", replay_root / "ch2-repeat"
    )
    if replay_determinism != json.loads(
        (recorded / "determinism.json").read_text(encoding="utf-8")
    ):
        raise ValueError("G06 deterministic replay record differs")
    fence = run_stage(
        "replay_g06_fence",
        _case_command(
            clean_source,
            replay_root / "ch2-fence",
            2,
            fst=False,
            requests=8,
            fence_every=3,
        ),
        clean_source,
        environment=environment,
    )
    if fence["returncode"]:
        raise ValueError("G06 fence replay failed")
    fence_pairs = {
        "summary.json": "fence_summary.json",
        "raw_events.csv": "fence_raw_events.csv",
        "derived.ini": "fence_derived.ini",
        "ini_provenance.json": "fence_ini_provenance.json",
        "dram/dramsim3.json": "fence_dramsim_stats.json",
        "dram/dramsim3ch_0cmd.trace": "fence_dramsim_cmd_0.trace",
        "dram/dramsim3ch_1cmd.trace": "fence_dramsim_cmd_1.trace",
    }
    for observed, expected in fence_pairs.items():
        if (
            replay_root.joinpath("ch2-fence", observed).read_bytes()
            != recorded.joinpath(expected).read_bytes()
        ):
            raise ValueError(f"G06 clean replay differs: {expected}")
    for expected_event in ("timeout", "deadlock"):
        failure = run_stage(
            f"replay_g06_{expected_event}",
            _failure_command(
                clean_source,
                replay_root / f"ch1-{expected_event}",
                expected_event,
            ),
            clean_source,
            environment=environment,
        )
        if failure["returncode"]:
            raise ValueError(f"G06 {expected_event} replay failed")
        failure_pairs = {
            "summary.json": f"{expected_event}_summary.json",
            "raw_events.csv": f"{expected_event}_raw_events.csv",
            "dram/dramsim3.json": f"{expected_event}_dramsim_stats.json",
        }
        for observed, expected in failure_pairs.items():
            if (
                replay_root.joinpath(
                    f"ch1-{expected_event}", observed
                ).read_bytes()
                != recorded.joinpath(expected).read_bytes()
            ):
                raise ValueError(f"G06 clean replay differs: {expected}")


@_serialized_g06
def validate(
    run_id: str = DEFAULT_RUN_ID, *, replay: bool = True
) -> dict[str, Any]:
    run_dir = ROOT / "results/runs" / run_id
    if not run_dir.is_dir():
        raise ValueError(f"run does not exist: {run_dir}")
    names = {path.name for path in run_dir.iterdir() if path.is_file()}
    if names != REQUIRED:
        raise ValueError(
            "G06 evidence file set mismatch: "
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
        raise ValueError("G06 producer provenance is invalid")
    git_state = json.loads(
        (run_dir / "git_state.json").read_text(encoding="utf-8")
    )
    if git_state != {
        "producer_commit": producer,
        "producer_status": "",
        "clean_source_kind": "git archive",
        "clean_source_commit": producer,
    }:
        raise ValueError("G06 git provenance is inconsistent")
    with tempfile.TemporaryDirectory(
        prefix="varp-g06-validate-"
    ) as temporary:
        clean_source = Path(temporary) / "source"
        extract_clean_source(producer, clean_source)
        version, digest = _contract_identity(clean_source)
        expected_inputs = [
            {"path": path, "sha256": sha256(clean_source / path)}
            for path in _inputs(clean_source)
        ]
        source_architecture_hash = sha256(
            clean_source / "docs/figures/G06_cosim_architecture.svg"
        )
        producer_lock = json.loads(
            (clean_source / "configs/toolchains/versions.json").read_text(
                encoding="utf-8"
            )
        )
        expected_provenance: dict[str, Any] | None = None
        if replay:
            _replay_cases(clean_source, run_dir, _environment(clean_source))
            expected_provenance = _build_provenance(clean_source)
    expected_manifest = {
        "schema_version": 1,
        "goal": "G06",
        "run_id": run_id,
        "producer_commit": producer,
        "contract_version": version,
        "contract_sha256": digest,
        "clean_source": True,
        "reproduce": f"make g06 G06_RUN_ID={run_id}",
        "inputs": expected_inputs,
        "cases": [
            {
                "channels": channels,
                "requests": requests,
                "case_id": _case_id(channels, requests),
            }
            for channels, requests in CASE_REQUESTS.items()
        ],
        "visualizations": ["architecture.svg", "channel_metrics.svg"],
        "processed_tables": ["cases.csv", "channel_metrics.csv"],
        "raw_ledgers": [
            f"raw_events_ch{channel}.csv" for channel in CASE_REQUESTS
        ]
        + [
            "fence_raw_events.csv",
            "timeout_raw_events.csv",
            "deadlock_raw_events.csv",
        ],
        "waveform": "waveform.fst",
    }
    if manifest != expected_manifest:
        raise ValueError("G06 manifest identity or input closure is invalid")
    if sha256(run_dir / "architecture.svg") != source_architecture_hash:
        raise ValueError("G06 architecture differs from producer")
    environment = json.loads(
        (run_dir / "environment.json").read_text(encoding="utf-8")
    )
    validate_environment(environment, producer_lock)
    if (run_dir / "config.resolved.yaml").read_text(
        encoding="utf-8"
    ) != _config(run_id, version, digest):
        raise ValueError("G06 resolved config is invalid")
    if json.loads(
        (run_dir / "correctness.json").read_text(encoding="utf-8")
    ) != expected_correctness():
        raise ValueError("G06 correctness record is invalid")
    if json.loads(
        (run_dir / "claim_audit.json").read_text(encoding="utf-8")
    ) != expected_claim_audit():
        raise ValueError("G06 claim audit is invalid")

    cases: dict[
        int, tuple[dict[str, Any], dict[int, ChannelTraceMetrics]]
    ] = {}
    expected_metrics: list[dict[str, Any]] = []
    for channels, requests in CASE_REQUESTS.items():
        summary, _, trace = validate_case(
            summary_path=run_dir / f"summary_ch{channels}.json",
            raw_path=run_dir / f"raw_events_ch{channels}.csv",
            stats_path=run_dir / f"dramsim_stats_ch{channels}.json",
            trace_paths={
                channel: run_dir
                / f"dramsim_cmd_ch{channels}_{channel}.trace"
                for channel in range(channels)
            },
            channels=channels,
            requests=requests,
        )
        cases[channels] = (summary, trace)
        expected_metrics.extend(
            _metric_rows(run_id, channels, requests, summary, trace)
        )
    validate_fence_case(
        summary_path=run_dir / "fence_summary.json",
        raw_path=run_dir / "fence_raw_events.csv",
        stats_path=run_dir / "fence_dramsim_stats.json",
        trace_paths={
            channel: run_dir / f"fence_dramsim_cmd_{channel}.trace"
            for channel in range(2)
        },
    )
    for expected_event in ("timeout", "deadlock"):
        validate_failure_case(
            summary_path=run_dir / f"{expected_event}_summary.json",
            raw_path=run_dir / f"{expected_event}_raw_events.csv",
            stats_path=run_dir / f"{expected_event}_dramsim_stats.json",
            expected_event=expected_event,
        )
    if _read_metrics(run_dir / "metrics.csv") != expected_metrics:
        raise ValueError("G06 metric table differs from raw evidence")
    case_rows = _case_table(cases)
    channel_rows = _channel_table(cases)
    if _read_csv_typed(run_dir / "cases.csv") != case_rows:
        raise ValueError("G06 case table differs from raw evidence")
    if _read_csv_typed(run_dir / "channel_metrics.csv") != channel_rows:
        raise ValueError("G06 channel table differs from DRAM evidence")
    if (run_dir / "channel_metrics.svg").read_text(
        encoding="utf-8"
    ) != _channel_svg(channel_rows):
        raise ValueError("G06 figure differs from processed table")
    determinism_files = {
        "summary.json": "summary_ch2.json",
        "raw_events.csv": "raw_events_ch2.csv",
        "derived.ini": "derived_ch2.ini",
        "ini_provenance.json": "ini_provenance_ch2.json",
        "dram/dramsim3.json": "dramsim_stats_ch2.json",
        "dram/dramsim3.txt": "dramsim_text_ch2.txt",
        "dram/dramsim3ch_0cmd.trace": "dramsim_cmd_ch2_0.trace",
        "dram/dramsim3ch_1cmd.trace": "dramsim_cmd_ch2_1.trace",
    }
    expected_determinism = {
        "schema_version": 1,
        "channels": 2,
        "byte_identical": True,
        "files": [
            {
                "path": relative,
                "sha256": sha256(run_dir / evidence),
            }
            for relative, evidence in determinism_files.items()
        ],
    }
    if json.loads(
        (run_dir / "determinism.json").read_text(encoding="utf-8")
    ) != expected_determinism:
        raise ValueError("G06 determinism record is invalid")
    waveform = json.loads(
        (run_dir / "waveform_provenance.json").read_text(encoding="utf-8")
    )
    if waveform != {
        "schema_version": 1,
        "waveform": "waveform.fst",
        "sha256": sha256(run_dir / "waveform.fst"),
        "format": "FST",
        "simulator": "Verilator",
        "channels": 2,
        "requests": CASE_REQUESTS[2],
        "producer_commit": producer,
    }:
        raise ValueError("G06 waveform provenance is invalid")
    provenance = json.loads(
        (run_dir / "build_provenance.json").read_text(encoding="utf-8")
    )
    _validate_build_provenance_shape(provenance)
    _validate_case_library_provenance(run_dir, provenance)
    current_library_sha: str | None = None
    if expected_provenance is None:
        with _exclusive_lock(G06_LOCK_PATH):
            current_library_sha = sha256(
                DRAMSIM_ROOT / "libdramsim3.so"
            )
    if expected_provenance is not None:
        if provenance != expected_provenance:
            raise ValueError(
                "G06 build provenance differs from the independent rebuild"
            )
    elif (
        provenance.get("dramsim3_commit") != DRAMSIM_COMMIT
        or provenance.get("dramsim3_tracked_status") != ""
        or provenance.get("library_sha256") != current_library_sha
        or provenance.get("dramsim_cmake")
        != {"ADDR_TRACE": False, "CMD_TRACE": True, "THERMAL": False}
    ):
        raise ValueError("G06 build provenance is invalid")
    stdout = (run_dir / "stdout.log").read_text(encoding="utf-8")
    stderr = (run_dir / "stderr.log").read_text(encoding="utf-8")
    sections = {stage: _section(stdout, stage) for stage in STAGES}
    error_sections = {stage: _section(stderr, stage) for stage in STAGES}
    if "Tests: succeeded 3, failed 0" not in sections["g06_rtl"]:
        raise ValueError("G06 RTL stage result is invalid")
    if "Tests: succeeded" not in sections["g04_memory_regression"] or (
        "failed 0" not in sections["g04_memory_regression"]
    ):
        raise ValueError("G06 G04 memory regression result is invalid")
    if "Tests: succeeded 14, failed 0" not in sections[
        "g05_rtl_regression"
    ]:
        raise ValueError("G06 G05 regression result is invalid")
    schema_result = json.loads(sections["schema_check"])
    if (
        schema_result.get("status") != "pass"
        or schema_result.get("contract_version") != version
        or schema_result.get("contract_sha256") != digest
    ):
        raise ValueError("G06 schema stage result is invalid")
    python_match = re.search(
        r"Ran (\d+) tests?",
        sections["full_python_regression"]
        + error_sections["full_python_regression"],
    )
    if python_match is None or "\nOK\n" not in error_sections[
        "full_python_regression"
    ]:
        raise ValueError("G06 Python stage result is invalid")
    python_tests = int(python_match.group(1))
    for channels in CASE_REQUESTS:
        if (
            "G06_ADAPTER_TEST PASS contract=2.0.0 checks=139"
            not in sections[f"g06_case_ch{channels}"]
            or f'"channels": {channels}' not in sections[
                f"g06_case_ch{channels}"
            ]
        ):
            raise ValueError(f"G06 ch{channels} stage result is invalid")
    if '"fence_commands": 2' not in sections["g06_fence_gate_ch2"]:
        raise ValueError("G06 multiple-fence stage result is invalid")
    for expected_event in ("timeout", "deadlock"):
        if (
            f'"expected_event": "{expected_event}"'
            not in sections[f"g06_{expected_event}_gate_ch1"]
        ):
            raise ValueError(
                f"G06 {expected_event} failure stage result is invalid"
            )
    with (run_dir / "stage_events.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        reader = csv.DictReader(stream)
        stage_rows = list(reader)
    if (
        reader.fieldnames
        != ["stage", "returncode", "duration_ms", "command"]
        or tuple(row["stage"] for row in stage_rows) != STAGES
        or any(int(row["returncode"]) != 0 for row in stage_rows)
        or any(
            not math.isfinite(float(row["duration_ms"]))
            or float(row["duration_ms"]) < 0
            for row in stage_rows
        )
    ):
        raise ValueError("G06 stage provenance is invalid")
    expected_report = _report(
        producer, version, digest, cases, python_tests
    )
    if (run_dir / "report.md").read_text(
        encoding="utf-8"
    ) != expected_report:
        raise ValueError("G06 report differs from evidence")
    return {
        "goal": "G06",
        "run_id": run_id,
        "status": "valid",
        "checksums": len(checksum_lines),
        "inputs": len(expected_inputs),
        "stages": len(stage_rows),
        "scala_tests": 3,
        "python_tests": python_tests,
        "channels": [1, 2, 4],
        "producer_commit": producer,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--run-id", default=DEFAULT_RUN_ID)
    validate_parser = subparsers.add_parser("validate")
    validate_parser.add_argument("--run-id", default=DEFAULT_RUN_ID)
    validate_parser.add_argument("--no-replay", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            print(generate(args.run_id))
        else:
            print(
                json.dumps(
                    validate(args.run_id, replay=not args.no_replay),
                    indent=2,
                    sort_keys=True,
                )
            )
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"G06 FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
