"""Derive the request-by-request ordered route proof for a G10 child."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any


def _read(root: Path, name: str) -> list[dict[str, str]]:
    primary = root / name
    archived = root / "simulator" / "files" / "raw" / name
    if primary.exists() and archived.exists():
        raise ValueError(f"duplicate G10 route ledger: {name}")
    path = primary if primary.exists() else archived
    with path.open("r", encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if not reader.fieldnames:
            raise ValueError(f"G10 route ledger lacks a header: {name}")
        return list(reader)


def _group(
    rows: list[dict[str, str]],
    *,
    traffic_class: str | None = None,
) -> dict[int, list[dict[str, str]]]:
    grouped: dict[int, list[dict[str, str]]] = {}
    for row in rows:
        if traffic_class is not None and row.get("traffic_class") != (
            traffic_class
        ):
            continue
        grouped.setdefault(int(row["request_id"]), []).append(row)
    return grouped


def derive_route_proof(
    evidence_root: Path,
    execution_case: dict[str, Any],
) -> dict[str, Any]:
    """Join validated raw ledgers into one explicit route per demand."""

    config = execution_case["resolved_execution_config"]
    experiment = config["experiment"]
    structure = experiment["architecture"]["structure"]
    topology = execution_case["backend_elaboration_key"]["topology"]
    link_count = experiment["links"]["count"]
    prefetch_name = experiment["policies"]["prefetch"]["name"]
    double_buffer_depth = experiment["architecture"][
        "double_buffer_depth"
    ]

    demands = _read(evidence_root, "demand_ledger.csv")
    bursts = _group(_read(evidence_root, "burst_events.csv"), traffic_class="0")
    mappings = _group(
        _read(evidence_root, "mapping_events.csv"), traffic_class="0"
    )
    queues = _group(
        _read(evidence_root, "queue_events.csv"), traffic_class="0"
    )
    dram = _group(_read(evidence_root, "dram_events.csv"), traffic_class="0")
    links = _group(_read(evidence_root, "link_events.csv"))
    responses = _group(_read(evidence_root, "response_events.csv"))
    consumers = _group(_read(evidence_root, "consumer_events.csv"))
    prefetch = _read(evidence_root, "prefetch_events.csv")

    request_ids = [int(row["request_id"]) for row in demands]
    if (
        request_ids != list(range(len(request_ids)))
        or topology == "direct" and (link_count != 0 or links)
        or topology == "linked" and link_count not in (1, 2, 4)
    ):
        raise ValueError("G10 route population or topology mismatch")

    routes = []
    for demand in demands:
        request_id = int(demand["request_id"])
        ordinal = int(demand["transport_ordinal"])
        request_bursts = bursts.get(request_id, [])
        request_mappings = mappings.get(request_id, [])
        request_queues = queues.get(request_id, [])
        request_dram = dram.get(request_id, [])
        request_links = links.get(request_id, [])
        request_responses = responses.get(request_id, [])
        request_consumers = consumers.get(request_id, [])
        queue_events = [row["event"] for row in request_queues]
        dram_events = [row["event"] for row in request_dram]
        native_ids = {
            int(row["native_transaction_id"]) for row in request_dram
        }
        if (
            not request_bursts
            or not request_mappings
            or queue_events.count("accept") != len(request_bursts)
            or queue_events.count("select") != len(request_bursts)
            or dram_events.count("issue") != len(request_mappings)
            or dram_events.count("schedule") != len(request_mappings)
            or dram_events.count("callback") != len(request_mappings)
            or len(native_ids) != len(request_mappings)
            or len(request_responses) != 1
            or len(request_consumers) != 1
        ):
            raise ValueError("G10 demand route stage cardinality mismatch")

        stages = [
            "demand_accept",
            "burst_split_and_mapping",
        ]
        request_lane = None
        return_lane = None
        if topology == "linked":
            direction_lanes = {
                direction: {
                    int(row["lane"])
                    for row in request_links
                    if int(row["direction"]) == direction
                }
                for direction in (0, 1)
            }
            expected_lane = ordinal % link_count
            if (
                direction_lanes != {
                    0: {expected_lane},
                    1: {expected_lane},
                }
                or {
                    row["event"]
                    for row in request_links
                    if int(row["direction"]) == 0
                }
                != {
                    "debit",
                    "beat",
                    "rx_enqueue",
                    "rx_dequeue",
                    "credit_return",
                }
                or {
                    row["event"]
                    for row in request_links
                    if int(row["direction"]) == 1
                }
                != {
                    "debit",
                    "beat",
                    "rx_enqueue",
                    "rx_dequeue",
                    "credit_return",
                }
            ):
                raise ValueError("G10 linked demand route mismatch")
            request_lane = expected_lane
            return_lane = expected_lane
            stages.append("request_link")
        elif request_links:
            raise ValueError("G10 direct demand route contains a link stage")
        stages.extend(("memory_queue", "dramsim3"))
        if topology == "linked":
            stages.append("return_link")
        if structure == "E":
            stages.append("prefetch_double_buffer")
        stages.extend(("terminal_response", "consumer_delivery"))
        routes.append(
            {
                "request_id": request_id,
                "sequence_id": int(demand["sequence_id"]),
                "transport_ordinal": ordinal,
                "request_lane": request_lane,
                "return_lane": return_lane,
                "internal_bursts": len(request_bursts),
                "native_transactions": len(request_mappings),
                "stages": stages,
            }
        )

    if structure == "E":
        if (
            topology != "linked"
            or double_buffer_depth != 2
            or prefetch_name == "none"
            or not prefetch
        ):
            raise ValueError("G10 E route lacks prefetch double-buffer proof")
    elif (
        prefetch_name != "none"
        or double_buffer_depth != 0
        or prefetch
    ):
        raise ValueError("G10 non-E route contains prefetch state")

    return {
        "schema_version": "varp.g10.route-proof.v1",
        "execution_case_id": execution_case["execution_case_id"],
        "structure": structure,
        "topology": topology,
        "link_count": link_count,
        "prefetch_policy": prefetch_name,
        "double_buffer_depth": double_buffer_depth,
        "request_count": len(routes),
        "routes": routes,
        "valid": True,
    }
