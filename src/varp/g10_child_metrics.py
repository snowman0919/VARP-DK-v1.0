"""Derive the twelve G10-specific full-child metrics from raw ledgers."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from varp.g10_metrics import (
    canonical_ratio,
    load_and_validate,
    nearest_rank,
    validate_row,
)
from varp.g10_raw_evidence import validate_raw_evidence_for_case


ADDITION_ORDER = (
    "request_latency_p50_main_cycles",
    "request_latency_p95_main_cycles",
    "request_latency_max_main_cycles",
    "queue_wait_p50_memory_cycles",
    "queue_wait_p95_memory_cycles",
    "queue_wait_max_memory_cycles",
    "bank_conflicts",
    "channel_transactions",
    "max_channel_fraction",
    "channel_fraction_range",
    "prefetch_queue_pressure",
    "prefetch_buffer_peak_tiles",
)


def _read(root: Path, name: str) -> list[dict[str, str]]:
    primary = root / name
    archived = root / "simulator" / "files" / "raw" / name
    if primary.exists() and archived.exists():
        raise ValueError(f"duplicate G10 metric ledger: {name}")
    path = primary if primary.exists() else archived
    with path.open("r", encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if not reader.fieldnames:
            raise ValueError(f"G10 metric ledger lacks a header: {name}")
        return list(reader)


def _base(
    execution_case: dict[str, Any],
    name: str,
    definition: dict[str, Any],
    *,
    scope: str = "run",
    scope_id: int | None = None,
    traffic_class: str | None = None,
) -> dict[str, Any]:
    config = execution_case["resolved_execution_config"]
    return {
        "schema_version": "varp.g10.metric-row.v1",
        "execution_case_id": execution_case["execution_case_id"],
        "original_case_id": execution_case["original_case_id"],
        "repetition": config["original"]["repetition"],
        "seed": config["original"]["seed"],
        "metric_name": name,
        "scope": scope,
        "scope_id": scope_id,
        "traffic_class": traffic_class,
        "value_kind": None,
        "integer_value": None,
        "numerator": None,
        "denominator": None,
        "decimal": None,
        "unit": definition["unit"],
        "evidence_type": definition["evidence_type"],
        "valid": None,
        "reason": None,
    }


def _integer(
    execution_case: dict[str, Any],
    name: str,
    definition: dict[str, Any],
    value: int,
    **dimensions: Any,
) -> dict[str, Any]:
    return {
        **_base(execution_case, name, definition, **dimensions),
        "value_kind": "integer",
        "integer_value": value,
        "valid": True,
    }


def _ratio(
    execution_case: dict[str, Any],
    name: str,
    definition: dict[str, Any],
    numerator: int,
    denominator: int,
    **dimensions: Any,
) -> dict[str, Any]:
    exact = canonical_ratio(numerator, denominator)
    return {
        **_base(execution_case, name, definition, **dimensions),
        "value_kind": "ratio",
        "numerator": exact["numerator"],
        "denominator": exact["denominator"],
        "decimal": exact["decimal"],
        "valid": True,
    }


def _null(
    execution_case: dict[str, Any],
    name: str,
    definition: dict[str, Any],
    reason: str,
    **dimensions: Any,
) -> dict[str, Any]:
    return {
        **_base(execution_case, name, definition, **dimensions),
        "value_kind": "null",
        "valid": False,
        "reason": reason,
    }


def _request_latencies(
    demands: list[dict[str, str]],
    responses: list[dict[str, str]],
) -> list[int]:
    accepted = {
        int(row["request_id"]): int(row["main_cycle"])
        for row in demands
    }
    terminal = {
        int(row["request_id"]): int(row["main_cycle"])
        for row in responses
    }
    if set(accepted) != set(terminal):
        raise ValueError("G10 metric request populations differ")
    latencies = [
        terminal[request_id] - accepted[request_id]
        for request_id in sorted(accepted)
    ]
    if not latencies or any(value < 0 for value in latencies):
        raise ValueError("G10 request latency population is invalid")
    return latencies


def _queue_waits(rows: list[dict[str, str]]) -> list[int]:
    waits = [
        int(row["selected_age"])
        for row in rows
        if row["event"] == "select"
    ]
    if not waits or any(value < 0 for value in waits):
        raise ValueError("G10 queue wait population is invalid")
    return waits


def _channel_counts(
    rows: list[dict[str, str]], channels: int
) -> tuple[list[int], list[int]]:
    demand = [0] * channels
    prefetch = [0] * channels
    for row in rows:
        channel = int(row["channel"])
        traffic = int(row["traffic_class"])
        if channel not in range(channels) or traffic not in (0, 1):
            raise ValueError("G10 metric channel transaction is invalid")
        (demand if traffic == 0 else prefetch)[channel] += 1
    if sum(demand) == 0:
        raise ValueError("G10 demand channel population is empty")
    return demand, prefetch


def _prefetch_pressure(
    queue_rows: list[dict[str, str]],
    occupancy_rows: list[dict[str, str]],
    queue_depth: int,
) -> tuple[int, int, int]:
    memory_edges = sorted(
        int(row["edge_index"])
        for row in occupancy_rows
        if row["domain"] == "memory"
    )
    if not memory_edges or memory_edges != list(
        range(memory_edges[0], memory_edges[-1] + 1)
    ):
        raise ValueError("G10 prefetch pressure memory edges are not closed")
    events: dict[int, list[dict[str, str]]] = {}
    for row in queue_rows:
        events.setdefault(int(row["domain_cycle"]), []).append(row)
    active = 0
    area = 0
    for edge in memory_edges:
        for row in events.get(edge, []):
            if int(row["traffic_class"]) != 1:
                continue
            if row["event"] == "select":
                active -= 1
            elif row["event"] == "accept":
                active += 1
            else:
                raise ValueError("unknown G10 queue metric event")
            if active < 0 or active > queue_depth:
                raise ValueError("G10 prefetch queue occupancy is invalid")
        area += active
    if active != 0 or set(events) - set(memory_edges):
        raise ValueError("G10 prefetch queue metric does not drain")
    peak_tiles = max(
        int(row["prefetch_active_tiles"])
        for row in occupancy_rows
        if row["domain"] == "memory"
    )
    if peak_tiles not in (0, 1, 2):
        raise ValueError("G10 prefetch tile peak is invalid")
    return area, queue_depth * len(memory_edges), peak_tiles


def derive_addition_metrics(
    project_root: Path,
    evidence_root: Path,
    execution_case: dict[str, Any],
) -> list[dict[str, Any]]:
    """Produce validated tidy rows for all twelve G10 metric additions."""

    report = validate_raw_evidence_for_case(
        project_root, evidence_root, execution_case
    )
    if not isinstance(report.get("g07_replay"), dict) or not report[
        "g07_replay"
    ].get("valid"):
        raise ValueError("G10 full-child metrics require G07 evidence")
    registry = load_and_validate(project_root)
    definitions = registry["additions"]["definitions"]
    demands = _read(evidence_root, "demand_ledger.csv")
    responses = _read(evidence_root, "response_events.csv")
    queue_rows = _read(evidence_root, "queue_events.csv")
    mapping_rows = _read(evidence_root, "mapping_events.csv")
    occupancy_rows = _read(evidence_root, "occupancy_events.csv")
    request_latencies = _request_latencies(demands, responses)
    queue_waits = _queue_waits(queue_rows)
    channels = report["channels"]
    demand_counts, prefetch_counts = _channel_counts(
        mapping_rows, channels
    )

    rows = [
        _integer(
            execution_case,
            "request_latency_p50_main_cycles",
            definitions["request_latency_p50_main_cycles"],
            nearest_rank(request_latencies, 50),
        ),
        _integer(
            execution_case,
            "request_latency_p95_main_cycles",
            definitions["request_latency_p95_main_cycles"],
            nearest_rank(request_latencies, 95),
        ),
        _integer(
            execution_case,
            "request_latency_max_main_cycles",
            definitions["request_latency_max_main_cycles"],
            max(request_latencies),
        ),
        _integer(
            execution_case,
            "queue_wait_p50_memory_cycles",
            definitions["queue_wait_p50_memory_cycles"],
            nearest_rank(queue_waits, 50),
        ),
        _integer(
            execution_case,
            "queue_wait_p95_memory_cycles",
            definitions["queue_wait_p95_memory_cycles"],
            nearest_rank(queue_waits, 95),
        ),
        _integer(
            execution_case,
            "queue_wait_max_memory_cycles",
            definitions["queue_wait_max_memory_cycles"],
            max(queue_waits),
        ),
        _integer(
            execution_case,
            "bank_conflicts",
            definitions["bank_conflicts"],
            report["measured_bank_conflicts"],
        ),
    ]
    for channel in range(channels):
        for traffic_class, counts in (
            ("demand", demand_counts),
            ("prefetch", prefetch_counts),
        ):
            rows.append(
                _integer(
                    execution_case,
                    "channel_transactions",
                    definitions["channel_transactions"],
                    counts[channel],
                    scope="channel",
                    scope_id=channel,
                    traffic_class=traffic_class,
                )
            )
    demand_total = sum(demand_counts)
    rows.extend(
        (
            _ratio(
                execution_case,
                "max_channel_fraction",
                definitions["max_channel_fraction"],
                max(demand_counts),
                demand_total,
            ),
            _ratio(
                execution_case,
                "channel_fraction_range",
                definitions["channel_fraction_range"],
                max(demand_counts) - min(demand_counts),
                demand_total,
            ),
        )
    )
    prefetch_enabled = (
        execution_case["resolved_execution_config"]["experiment"][
            "policies"
        ]["prefetch"]["name"]
        != "none"
    )
    if prefetch_enabled:
        area, denominator, peak = _prefetch_pressure(
            queue_rows,
            occupancy_rows,
            report["memory_queue_depth"],
        )
        rows.extend(
            (
                _ratio(
                    execution_case,
                    "prefetch_queue_pressure",
                    definitions["prefetch_queue_pressure"],
                    area,
                    denominator,
                ),
                _integer(
                    execution_case,
                    "prefetch_buffer_peak_tiles",
                    definitions["prefetch_buffer_peak_tiles"],
                    peak,
                ),
            )
        )
    else:
        rows.extend(
            (
                _null(
                    execution_case,
                    "prefetch_queue_pressure",
                    definitions["prefetch_queue_pressure"],
                    "prefetch_inapplicable",
                ),
                _null(
                    execution_case,
                    "prefetch_buffer_peak_tiles",
                    definitions["prefetch_buffer_peak_tiles"],
                    "prefetch_inapplicable",
                ),
            )
        )
    for row in rows:
        validate_row(project_root, row)
    observed = {row["metric_name"] for row in rows}
    if observed != set(ADDITION_ORDER):
        raise ValueError("G10 addition metric inventory is incomplete")
    return rows


def _native_reorder_latencies(
    rows: list[dict[str, str]],
) -> list[int]:
    issued = {
        int(row["native_transaction_id"]): int(row["dram_cycle"])
        for row in rows
        if row["event"] == "issue"
    }
    callbacks = {
        int(row["native_transaction_id"]): int(row["dram_cycle"])
        for row in rows
        if row["event"] == "callback"
    }
    if not issued or set(issued) != set(callbacks):
        raise ValueError("G10 native reorder population is not closed")
    values = [
        callbacks[identity] - issued[identity]
        for identity in sorted(issued)
    ]
    if any(value < 0 for value in values):
        raise ValueError("G10 native reorder latency is negative")
    return values


def _prefetch_metrics(
    rows: list[dict[str, str]],
) -> tuple[int, int, int, int]:
    issued = sum(row["event"] == "issue" for row in rows)
    results = [row for row in rows if row["event"] == "result"]
    useful = sum(int(row["useful"]) for row in results)
    wasted = sum(int(row["wasted_lines"]) for row in results)
    deduplicated = sum(int(row["deduplicated"]) for row in results)
    return issued, useful, wasted, deduplicated


def derive_inherited_metrics(
    project_root: Path,
    evidence_root: Path,
    execution_case: dict[str, Any],
) -> list[dict[str, Any]]:
    """Produce the complete 44-name inherited G10 metric inventory."""

    report = validate_raw_evidence_for_case(
        project_root, evidence_root, execution_case
    )
    if not isinstance(report.get("g07_replay"), dict) or not report[
        "g07_replay"
    ].get("valid"):
        raise ValueError("G10 full-child metrics require G07 evidence")
    registry = load_and_validate(project_root)
    definitions = registry["inherited"]["definitions"]
    counters = report["metric_counters"]
    demands = _read(evidence_root, "demand_ledger.csv")
    responses = _read(evidence_root, "response_events.csv")
    consumers = _read(evidence_root, "consumer_events.csv")
    dram_rows = _read(evidence_root, "dram_events.csv")
    queue_rows = _read(evidence_root, "queue_events.csv")
    occupancy_rows = _read(evidence_root, "occupancy_events.csv")
    prefetch_rows = _read(evidence_root, "prefetch_events.csv")
    link_rows = _read(evidence_root, "link_events.csv")

    measurement_fs = (
        counters["measurement_end_fs"] - counters["measurement_start_fs"]
    )
    dram_cycles = (
        counters["final_dram_cycle"]
        - counters["warmup_boundary_dram_cycle"]
    )
    if measurement_fs <= 0 or dram_cycles <= 0:
        raise ValueError("G10 metric measurement interval is empty")
    requested_bytes = sum(int(row["length_bytes"]) for row in demands)
    completed_bytes = sum(
        int(row["length_bytes"])
        for row in responses
        if int(row["status"]) == 0
    )
    delivered_bytes = sum(int(row["payload_bytes"]) for row in consumers)
    if (
        requested_bytes != counters["rtl_delivered_payload_bytes"]
        or completed_bytes != counters["rtl_delivered_payload_bytes"]
        or delivered_bytes != counters["rtl_delivered_payload_bytes"]
    ):
        raise ValueError("G10 metric payload counters are not conserved")

    projection_start_fs = min(int(row["time_fs"]) for row in demands)
    projection_end_fs = max(int(row["time_fs"]) for row in responses)
    projection_start_cycle = min(int(row["main_cycle"]) for row in demands)
    projection_end_cycle = max(int(row["main_cycle"]) for row in responses)
    projection_fs = projection_end_fs - projection_start_fs
    projection_cycles = projection_end_cycle - projection_start_cycle
    if projection_fs < 0 or projection_cycles < 0:
        raise ValueError("G10 projection latency is negative")

    queue_waits = _queue_waits(queue_rows)
    reorder_latencies = _native_reorder_latencies(dram_rows)
    queue_peak = max(
        int(row["memory_queue"]) for row in occupancy_rows
    )
    outstanding_peak = max(
        int(row["outstanding"]) for row in occupancy_rows
    )
    fifo_peak = max(int(row["token"]) for row in occupancy_rows)
    if queue_peak != report["measured_queue_peak_occupancy"]:
        raise ValueError("G10 RTL queue peaks differ")
    prefetch_issued, prefetch_useful, prefetch_wasted, prefetch_dedup = (
        _prefetch_metrics(prefetch_rows)
    )
    row_hits = sum(counters["dram_channel_row_hits"])
    row_misses = sum(counters["dram_channel_row_misses"])
    row_total = row_hits + row_misses
    if row_total != report["measured_native_transactions"]:
        raise ValueError("G10 DRAM row metrics do not conserve transactions")

    integers = {
        "sim_time_fs": measurement_fs,
        "main_cycles": counters["measurement_main_cycles"],
        "link_cycles": counters["measurement_link_cycles"],
        "memory_fpga_cycles": counters[
            "measurement_memory_fpga_cycles"
        ],
        "dram_cycles": dram_cycles,
        "requests_offered": len(demands),
        "requests_accepted": counters["rtl_requests_accepted"],
        "requests_issued": counters["rtl_requests_issued"],
        "internal_bursts_issued": counters[
            "rtl_internal_bursts_issued"
        ],
        "requests_completed": counters["rtl_requests_completed"],
        "requests_canceled": 0,
        "requests_failed": 0,
        "outstanding_peak": outstanding_peak,
        "requested_payload_bytes": requested_bytes,
        "completed_payload_bytes": completed_bytes,
        "delivered_payload_bytes": delivered_bytes,
        "wire_bytes": counters["rtl_wire_bytes"],
        "projection_latency_fs": projection_fs,
        "projection_latency_main_cycles": projection_cycles,
        "memory_wait_memory_cycles": counters[
            "rtl_memory_command_wait_cycles"
        ],
        "link_wait_main_cycles": counters["rtl_link_wait_main_cycles"],
        "link_credit_stall_link_cycles": counters[
            "rtl_link_credit_stall_cycles"
        ],
        "link_rx_fifo_stall_link_cycles": counters[
            "rtl_link_rx_fifo_stall_cycles"
        ],
        "main_reorder_wait_main_cycles": counters[
            "rtl_main_reorder_wait_main_cycles"
        ],
        "queue_wait_memory_cycles": sum(queue_waits),
        "npu_starvation_main_cycles": counters[
            "rtl_npu_starvation_main_cycles"
        ],
        "row_hits": row_hits,
        "row_misses": row_misses,
        "fifo_peak_occupancy": fifo_peak,
        "prefetch_issued": prefetch_issued,
        "prefetch_useful": prefetch_useful,
        "prefetch_wasted": prefetch_wasted,
        "prefetch_deduplicated": prefetch_dedup,
        "reorder_latency_p50_memory_cycles": nearest_rank(
            reorder_latencies, 50
        ),
        "reorder_latency_p95_memory_cycles": nearest_rank(
            reorder_latencies, 95
        ),
        "reorder_latency_max_memory_cycles": max(reorder_latencies),
    }
    rows = [
        _integer(execution_case, name, definitions[name], value)
        for name, value in integers.items()
    ]
    rows.append(
        _integer(
            execution_case,
            "queue_peak_occupancy",
            definitions["queue_peak_occupancy"],
            queue_peak,
            scope="queue",
            scope_id=0,
        )
    )
    rows.extend(
        (
            _ratio(
                execution_case,
                "effective_bandwidth_bytes_per_second",
                definitions["effective_bandwidth_bytes_per_second"],
                delivered_bytes * 1_000_000_000_000_000,
                measurement_fs,
            ),
            _ratio(
                execution_case,
                "npu_starvation_ratio",
                definitions["npu_starvation_ratio"],
                counters["rtl_npu_starvation_main_cycles"],
                counters["consumer_active_main_cycles"],
            ),
            _ratio(
                execution_case,
                "row_hit_ratio",
                definitions["row_hit_ratio"],
                row_hits,
                row_total,
            ),
            _ratio(
                execution_case,
                "queue_mean_occupancy",
                definitions["queue_mean_occupancy"],
                counters["rtl_memory_queue_occupancy_area"],
                counters["measurement_memory_fpga_cycles"],
                scope="queue",
                scope_id=0,
            ),
        )
    )
    channels = report["channels"]
    for channel in range(channels):
        rows.append(
            _ratio(
                execution_case,
                "channel_busy_ratio",
                definitions["channel_busy_ratio"],
                counters["dram_channel_busy_cycles"][channel],
                dram_cycles,
                scope="channel",
                scope_id=channel,
            )
        )
    if report["topology"] == "direct":
        rows.extend(
            (
                _null(
                    execution_case,
                    "link_wire_busy_ratio",
                    definitions["link_wire_busy_ratio"],
                    "link_inapplicable",
                ),
                _null(
                    execution_case,
                    "payload_efficiency",
                    definitions["payload_efficiency"],
                    "link_inapplicable",
                ),
            )
        )
    else:
        link_count = report["measured_link_configuration"]["link_count"]
        busy_by_link = [0] * link_count
        for row in link_rows:
            if row["event"] == "beat":
                busy_by_link[int(row["lane"])] += 1
        for link in range(link_count):
            rows.append(
                _ratio(
                    execution_case,
                    "link_wire_busy_ratio",
                    definitions["link_wire_busy_ratio"],
                    busy_by_link[link],
                    2 * counters["measurement_link_cycles"],
                    scope="link",
                    scope_id=link,
                )
            )
        rows.append(
            _ratio(
                execution_case,
                "payload_efficiency",
                definitions["payload_efficiency"],
                delivered_bytes,
                counters["rtl_wire_bytes"],
            )
        )
    for row in rows:
        validate_row(project_root, row)
    if {row["metric_name"] for row in rows} != set(definitions):
        raise ValueError("G10 inherited metric inventory is incomplete")
    return rows


def derive_child_metrics(
    project_root: Path,
    evidence_root: Path,
    execution_case: dict[str, Any],
) -> list[dict[str, Any]]:
    """Produce one complete 56-name full-child metric bundle."""

    inherited = derive_inherited_metrics(
        project_root, evidence_root, execution_case
    )
    additions = derive_addition_metrics(
        project_root, evidence_root, execution_case
    )
    rows = inherited + additions
    registry = load_and_validate(project_root)
    expected = {
        *registry["inherited"]["definitions"],
        *registry["additions"]["definitions"],
    }
    if {row["metric_name"] for row in rows} != expected:
        raise ValueError("G10 full-child metric inventory is incomplete")
    return rows
