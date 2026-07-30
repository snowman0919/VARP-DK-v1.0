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
    path = root / name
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
) -> dict[str, Any]:
    exact = canonical_ratio(numerator, denominator)
    return {
        **_base(execution_case, name, definition),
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
) -> dict[str, Any]:
    return {
        **_base(execution_case, name, definition),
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
